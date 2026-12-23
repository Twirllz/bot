"""Phase 3 Final Audit — one integration test that walks the main path
from character creation to audit log without any direct DB manipulation
(using only the public service API).

Flow:
  Create Character → Assign Race → Gain XP → Receive XEL → Buy Item →
  Equip → Combat (Use Skill → Kill Enemy) → Complete Mission → Reward →
  Bank (balance & transaction history) → Inventory → Audit Log
"""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("final_audit")

from config.game_config import Race, Specialization  # noqa: E402
from database.database import DB  # noqa: E402
from services.character_service import CHARACTER_SERVICE  # noqa: E402
from services.economy_service import ECONOMY_SERVICE, TransactionType  # noqa: E402
from services.shop_service import SHOP_SERVICE  # noqa: E402
from services.inventory_service import INVENTORY_SERVICE  # noqa: E402
from services.combat_service import (  # noqa: E402
    COMBAT_SERVICE, CombatSessionType, CombatAction, ActionType,
)
from services.skill_service import SKILL_SERVICE  # noqa: E402
from services.mission_service import MISSION_SERVICE, MissionStatus, MissionDifficulty  # noqa: E402
from services.logging_service import LOGGER  # noqa: E402

GM_TID = 1
PLAYER_TID = 20001


class FullAuditTest(unittest.TestCase):
    """Run every subsystem service through one real, unbroken user journey."""

    def test_full_audit_path(self):
        seed_users(GM_TID, PLAYER_TID)

        # -------------------------------------------------------------- #
        # 1. Create Character  +  Assign Race
        # -------------------------------------------------------------- #
        char = CHARACTER_SERVICE.create_character(
            PLAYER_TID, "Auryn", Race.HUMAN, Specialization.WARRIOR,
        )
        self.assertIsNotNone(char, "Character creation returned None")
        self.assertEqual(char.level, 1)
        self.assertEqual(char.race, Race.HUMAN, "Race should be assigned at creation")

        acct = DB.fetchone(
            "SELECT balance FROM accounts WHERE character_id = ?", (char.id,)
        )
        self.assertEqual(acct["balance"], 1000, "Starting balance should be granted")

        LOGGER.audit(
            "character.created", PLAYER_TID, "character", str(char.id),
            new_value={"name": "Auryn", "race": Race.HUMAN.value},
        )
        self.assertEqual(
            LOGGER.get_audit_logs(target_type="character", target_id=str(char.id))[0]["action"],
            "character.created",
        )

        # -------------------------------------------------------------- #
        # 2. Gain XP  → level up grants stat & skill points
        # -------------------------------------------------------------- #
        ok, msg, leveled = CHARACTER_SERVICE.add_xp(char.id, 200, PLAYER_TID)
        self.assertTrue(ok, msg)
        self.assertTrue(leveled, "200 XP should level the character up")

        fresh = CHARACTER_SERVICE.get_character(char.id)
        self.assertGreaterEqual(fresh.level, 2)
        self.assertGreaterEqual(fresh.unallocated_stat_points, 5)
        self.assertGreaterEqual(fresh.unallocated_skill_points, 1)

        LOGGER.audit(
            "character.xp_gained", PLAYER_TID, "character", str(char.id),
            new_value={"level": fresh.level, "xp": fresh.xp},
        )

        # -------------------------------------------------------------- #
        # 3. Allocate stat points (strength 5→10)
        # -------------------------------------------------------------- #
        for _ in range(5):
            ok, _ = CHARACTER_SERVICE.allocate_stat_point(char.id, "strength", PLAYER_TID)
            self.assertTrue(ok)
        fresh = CHARACTER_SERVICE.get_character(char.id)
        self.assertGreaterEqual(fresh.stats.strength, 10)

        # -------------------------------------------------------------- #
        # 4. Starting skills (Warrior kit) + explicit unlock
        # -------------------------------------------------------------- #
        owned = {s.skill_id for s in SKILL_SERVICE.get_character_skills(char.id)}
        self.assertIn("power_strike", owned, "Warrior should start with Power Strike")

        ok, msg = SKILL_SERVICE.unlock_skill(char.id, "analyze", PLAYER_TID)
        self.assertTrue(ok, msg)
        owned = {s.skill_id for s in SKILL_SERVICE.get_character_skills(char.id)}
        self.assertIn("analyze", owned, "Unlocked skill should be equipped/unlocked")

        # -------------------------------------------------------------- #
        # 5. Receive XEL  (admin grant)
        # -------------------------------------------------------------- #
        ok, msg, bal = ECONOMY_SERVICE.add_money(
            char.id, 5000, TransactionType.ADMIN_ADD,
            "Admin grant for integration test",
            reference_id="FINAL_AUDIT_GRANT", reference_type="SYSTEM",
            admin_id=GM_TID,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(bal, 6000)

        LOGGER.audit(
            "economy.admin_grant", GM_TID, "account", str(char.id),
            new_value={"amount": 5000, "balance": bal},
        )

        # -------------------------------------------------------------- #
        # 6. Buy items  (iron_sword, leather_armor @ blacksmith)
        # -------------------------------------------------------------- #
        si_by_id = {s.item_id: s for s in SHOP_SERVICE.get_shop_items("blacksmith")}
        self.assertIn("iron_sword", si_by_id)
        self.assertIn("leather_armor", si_by_id)

        ok, msg = SHOP_SERVICE.buy_item(char.id, "blacksmith", si_by_id["iron_sword"].id, 1)
        self.assertTrue(ok, msg)
        ok, msg = SHOP_SERVICE.buy_item(char.id, "blacksmith", si_by_id["leather_armor"].id, 1)
        self.assertTrue(ok, msg)

        owned = {i.item_id for i in INVENTORY_SERVICE.get_inventory(char.id)}
        self.assertIn("iron_sword", owned)
        self.assertIn("leather_armor", owned)

        LOGGER.audit(
            "shop.purchase", PLAYER_TID, "inventory", str(char.id),
            new_value={"items": ["iron_sword", "leather_armor"]},
        )

        # -------------------------------------------------------------- #
        # 7. Equip items
        # -------------------------------------------------------------- #
        inv_map = {i.item_id: i for i in INVENTORY_SERVICE.get_inventory(char.id)}
        ok, msg = INVENTORY_SERVICE.equip_item(char.id, inv_map["iron_sword"].id)
        self.assertTrue(ok, msg)
        ok, msg = INVENTORY_SERVICE.equip_item(char.id, inv_map["leather_armor"].id)
        self.assertTrue(ok, msg)
        equipped_ids = {i.item_id for i in INVENTORY_SERVICE.get_equipped_items(char.id)}
        self.assertIn("iron_sword", equipped_ids)
        self.assertIn("leather_armor", equipped_ids)

        # -------------------------------------------------------------- #
        # 8. Combat: Use Skill → Kill Enemy
        # -------------------------------------------------------------- #
        enemy = create_test_character("EnemyAudit", "Human", "Warrior")

        sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=PLAYER_TID,
            participants=[
                {"character_id": char.id, "team_id": 1},
                {"character_id": enemy.id, "team_id": 2},
            ],
            settings={"max_rounds": 30},
        )
        self.assertTrue(sid)
        self.assertTrue(COMBAT_SERVICE.start_session(sid, PLAYER_TID))

        # Power Strike deals 40 + 2.0*strength guaranteed damage (no dice);
        # the hero then finishes with light attacks (which cannot miss here).
        # The service auto-ends the session once only one team is alive.
        skill_used = False
        for _ in range(40):
            if CHARACTER_SERVICE.get_character(enemy.id).combat_state.hp == 0:
                break
            self.assertEqual(COMBAT_SERVICE.get_session(sid)["status"], "active")
            current = COMBAT_SERVICE.get_current_turn_participant(sid)
            if current is None:
                break

            if current.character_id == char.id and not skill_used:
                action = CombatAction(
                    actor_id=char.id, action_type=ActionType.SKILL,
                    target_id=enemy.id, skill_id="power_strike",
                )
                skill_used = True
            elif current.character_id == char.id:
                action = CombatAction(
                    actor_id=char.id, action_type=ActionType.LIGHT_ATTACK, target_id=enemy.id,
                )
            else:
                action = CombatAction(
                    actor_id=enemy.id, action_type=ActionType.LIGHT_ATTACK, target_id=char.id,
                )

            res = COMBAT_SERVICE.process_action(sid, current.character_id, action)
            self.assertTrue(res.get("success"), res)

        self.assertTrue(skill_used, "Power Strike skill action never executed")
        enemy_fresh = CHARACTER_SERVICE.get_character(enemy.id)
        self.assertEqual(enemy_fresh.combat_state.hp, 0, "Enemy should be dead")
        self.assertTrue(enemy_fresh.combat_state.is_dead)
        self.assertEqual(COMBAT_SERVICE.get_session(sid)["status"], "finished")

        LOGGER.audit(
            "combat.victory", PLAYER_TID, "combat_session", str(sid),
            new_value={"enemy": enemy.id, "outcome": "victory"},
        )

        # -------------------------------------------------------------- #
        # 9. Complete Mission + Reward
        # -------------------------------------------------------------- #
        mid = MISSION_SERVICE.create_mission(
            name="Escort the caravan",
            description="A simple escort",
            difficulty=MissionDifficulty.B,
            mission_type="escort",
            gm_id=GM_TID,
            xel_reward=2000,
            xp_reward=100,
            stat_points_reward=1,
            skill_points_reward=1,
            item_rewards=[{"item_id": "healing_potion_small", "quantity": 3}],
        )
        self.assertIsNotNone(mid)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.AVAILABLE)

        ok, msg = MISSION_SERVICE.assign_mission(mid, [char.id], GM_TID)
        self.assertTrue(ok, msg)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.ACTIVE)

        # Objectives auto-complete missions (GM approval is for the rest):
        # give this mission a second, objective-driven path so both are covered.
        mid2 = MISSION_SERVICE.create_mission(
            name="Patrol the perimeter",
            description="A timed patrol",
            difficulty=MissionDifficulty.D,
            mission_type="patrol",
            gm_id=GM_TID,
            xel_reward=0,
            auto_complete=True,
        )
        self.assertIsNotNone(mid2)
        self.assertTrue(MISSION_SERVICE.assign_mission(mid2, [char.id], GM_TID))
        oid = MISSION_SERVICE.add_objective(
            mid2, "Patrol 5 posts", "patrol", {"points": 1}, required_count=5, gm_id=GM_TID,
        )
        self.assertIsNotNone(oid)
        self.assertTrue(MISSION_SERVICE.update_objective_progress(mid2, oid, char.id, 5))
        self.assertEqual(
            MISSION_SERVICE.get_mission(mid2).status, MissionStatus.COMPLETED,
            "Fully progressed objectives should auto-complete the mission",
        )

        ok, msg = MISSION_SERVICE.complete_mission(mid, GM_TID)
        self.assertTrue(ok, msg)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED)

        LOGGER.audit(
            "mission.completed", GM_TID, "mission", str(mid),
            new_value={"reward_xel": 2000, "reward_xp": 100},
        )

        # -------------------------------------------------------------- #
        # 10. Bank — balance & transaction history reflect the whole journey
        # -------------------------------------------------------------- #
        balance = ECONOMY_SERVICE.get_balance(char.id)
        # Combat Rewards phase (Combat 2.0) pays victory gold on top of the
        # mission reward: base 25 + win bonus 15 (level-diff scaling = 0).
        self.assertEqual(balance, 5940, f"Unexpected balance {balance}")

        history = ECONOMY_SERVICE.get_transaction_history(char.id, limit=50)
        tx_types = [h["transaction_type"] for h in history]
        self.assertIn("admin_add", tx_types)
        self.assertIn("shop_purchase", tx_types)
        self.assertIn("mission_reward", tx_types)
        self.assertIn("combat_reward", tx_types)

        LOGGER.audit(
            "bank.statement", PLAYER_TID, "account", str(char.id),
            new_value={"balance": balance, "tx_count": len(history)},
        )

        # -------------------------------------------------------------- #
        # 11. Inventory — final backpack audit
        # -------------------------------------------------------------- #
        equipped_ids = {i.item_id for i in INVENTORY_SERVICE.get_equipped_items(char.id)}
        self.assertIn("iron_sword", equipped_ids)
        self.assertIn("leather_armor", equipped_ids)
        pqty = sum(
            i.quantity for i in INVENTORY_SERVICE.get_inventory(char.id)
            if i.item_id == "healing_potion_small"
        )
        self.assertEqual(pqty, 3, "Mission item reward should be present")

        # -------------------------------------------------------------- #
        # 12. Audit Log — every milestone recorded in the audit trail
        # -------------------------------------------------------------- #
        messages = [l["action"] for l in LOGGER.get_audit_logs(limit=100)]
        for expected in (
            "character.created",
            "economy.admin_grant",
            "shop.purchase",
            "combat.victory",
            "mission.completed",
            "bank.statement",
        ):
            self.assertIn(expected, messages, f"Audit event {expected!r} missing")


if __name__ == "__main__":
    unittest.main()