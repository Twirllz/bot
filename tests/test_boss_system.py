"""Boss / Advanced RP system tests (Boss phase).

Covers:
  1. Catalog + auto-registration (get_boss spawns row)
  2. Fight isolation (one active fight per boss at a time)
  3. Pool accounting (session damage deducted, no kill)
  4. Kill payout + idempotency (rewards split, economy deduped)
  5. GM spawn reset + force_kill (no rewards)
  6. Respawn sweeper (cooldown expiration)
  7. Mission DEFEAT_BOSS objective progression
"""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("boss_sys")

from config.game_config import NPC_TEMPLATES  # noqa: E402
from database.database import DB  # noqa: E402
from services.combat_service import (  # noqa: E402
    COMBAT_SERVICE, CombatAction, ActionType,
)
from services.boss_service import BOSS_SERVICE  # noqa: E402
from services.character_service import CHARACTER_SERVICE  # noqa: E402
from services.economy_service import ECONOMY_SERVICE  # noqa: E402
from services.mission_service import (  # noqa: E402
    MISSION_SERVICE, MissionStatus, MissionDifficulty,
)


OWNER_TID = 1
BOSS_KEY = "grumble_elite"


class _BossTestBase(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID)
        self.hero = create_test_character("Hero", "Human", "Warrior")
        self.hero2 = create_test_character("Hero2", "Human", "Warrior")
        _boost(
            self.hero.id,
            strength=60, dexterity=60, vigor=1200, max_hp=220,
            stamina=60, max_stamina=100, hp=220,
            mana=60, max_mana=100,
        )
        self.hero_tid = self.hero.telegram_id
        self.hero2_tid = self.hero2.telegram_id
        DB.execute("DELETE FROM boss_participants")
        DB.execute("DELETE FROM boss_contributions")
        DB.execute("DELETE FROM boss_loot_grants")
        DB.execute("DELETE FROM bosses")
        DB.execute("DELETE FROM combat_status_effects")
        DB.execute("DELETE FROM combat_events")
        DB.execute("DELETE FROM combat_rounds")
        DB.execute("DELETE FROM combat_rewards")
        DB.execute("DELETE FROM combat_logs")
        DB.execute("DELETE FROM combat_participants")
        DB.execute("DELETE FROM combat_sessions")
        DB.execute("DELETE FROM mission_participant_objectives")
        DB.execute("DELETE FROM mission_contributions")
        DB.execute("DELETE FROM mission_cycle_completions")
        DB.execute("DELETE FROM mission_objectives")
        DB.execute("DELETE FROM mission_participants")
        DB.execute("DELETE FROM mission_rewards")
        DB.execute("DELETE FROM missions")


def _boost(char_id, **fields):
    sets = ", ".join(f"{k} = ?" for k in fields)
    DB.execute(f"UPDATE characters SET {sets} WHERE id = ?", (*fields.values(), char_id))


def _boss_participant_damage(boss_key: str, char_id: int) -> int:
    row = DB.fetchone(
        """SELECT damage FROM boss_participants bp
               JOIN bosses b ON b.id = bp.boss_id
             WHERE b.boss_key = ? AND bp.character_id = ?""",
        (boss_key, char_id),
    )
    return int(row["damage"]) if row else 0


def _boss_status(boss_key: str):
    row = DB.fetchone("SELECT * FROM bosses WHERE boss_key = ?", (boss_key,))
    return dict(row) if row else None


def _run_fight_to_end(sid, player_char, npc_char_id):
    for _ in range(80):
        s = COMBAT_SERVICE.get_session(sid)
        if not s or s["status"] != "active":
            break
        cur = COMBAT_SERVICE.get_current_turn_participant(sid)
        if cur is None:
            break
        if cur.character_id == player_char.id:
            COMBAT_SERVICE.process_action(
                sid, player_char.id,
                CombatAction(
                    actor_id=player_char.id,
                    action_type=ActionType.LIGHT_ATTACK,
                    target_id=npc_char_id,
                ),
            )
        else:
            COMBAT_SERVICE.process_action(
                sid, cur.character_id,
                CombatAction(cur.character_id, ActionType.SKIP_TURN),
            )
    return COMBAT_SERVICE.get_session(sid)


def _npc_char_id(sid):
    participants = COMBAT_SERVICE.get_participants(sid)
    for p in participants:
        if (p.entity_type or "player") != "player":
            return p.character_id
    return None


class BossCatalogTest(_BossTestBase):
    def test_catalog_and_lifecycle(self):
        boss = BOSS_SERVICE.get_boss(BOSS_KEY)
        self.assertIsNotNone(boss)
        self.assertEqual(boss["boss_key"], BOSS_KEY)
        self.assertEqual(boss["tier"], "Elite")
        self.assertEqual(boss["max_hp"], 3000)
        self.assertEqual(boss["current_hp"], 3000)
        self.assertEqual(boss["status"], "active")
        self.assertTrue(BOSS_SERVICE.is_active(BOSS_KEY))

    def test_list_bosses_returns_all_tiers(self):
        bosses = BOSS_SERVICE.list_bosses()
        tiers = {b["tier"] for b in bosses}
        self.assertIn("Elite", tiers)
        self.assertIn("World", tiers)
        self.assertIn("Epic", tiers)


class BossFightIsolationTest(_BossTestBase):
    def test_second_fight_rejected_while_first_active(self):
        sid1, err1 = BOSS_SERVICE.create_boss_fight(
            [self.hero.id], BOSS_KEY, initiator_id=self.hero_tid,
        )
        self.assertIsNotNone(sid1)
        self.assertTrue(COMBAT_SERVICE.start_session(sid1, self.hero_tid))
        sid2, err2 = BOSS_SERVICE.create_boss_fight(
            [self.hero.id], BOSS_KEY, initiator_id=self.hero_tid,
        )
        self.assertIsNone(sid2)
        self.assertIn("در جریان", err2)


class BossDamageAccountingTest(_BossTestBase):
    def test_partial_damage_deducts_pool(self):
        boss = BOSS_SERVICE.get_boss(BOSS_KEY)
        sid, _ = BOSS_SERVICE.create_boss_fight(
            [self.hero.id], BOSS_KEY, initiator_id=self.hero_tid,
        )
        self.assertTrue(COMBAT_SERVICE.start_session(sid, self.hero_tid))
        npc_id = _npc_char_id(sid)
        _run_fight_to_end(sid, self.hero, npc_id)

        session = COMBAT_SERVICE.get_session(sid)
        self.assertEqual(session["status"], "finished")
        boss = _boss_status(BOSS_KEY)
        dmg = _boss_participant_damage(BOSS_KEY, self.hero.id)
        self.assertGreater(dmg, 0)
        self.assertEqual(boss["current_hp"], boss["max_hp"] - dmg)
        self.assertEqual(boss["status"], "active", "damage did not kill boss")
        self.assertEqual(boss["kill_count"], 0)


class BossKillTest(_BossTestBase):
    def test_kill_distributes_rewards_and_is_idempotent(self):
        boss = BOSS_SERVICE.get_boss(BOSS_KEY)
        pool_xel = int(NPC_TEMPLATES[BOSS_KEY]["boss"]["reward_pool_xel"])
        pool_xp = int(NPC_TEMPLATES[BOSS_KEY]["boss"]["reward_pool_xp"])

        _boost(
            self.hero.id,
            strength=400, dexterity=300, vigor=3000, max_hp=3000,
            stamina=500, max_stamina=500, hp=3000,
            mana=500, max_mana=500,
        )
        DB.execute(
            "UPDATE bosses SET max_hp = 200, current_hp = 200 WHERE boss_key = ?",
            (BOSS_KEY,),
        )

        start_xel = ECONOMY_SERVICE.get_balance(self.hero.id)
        start_xp = CHARACTER_SERVICE.get_character(self.hero.id).xp
        start_level = CHARACTER_SERVICE.get_character(self.hero.id).level

        sid, _ = BOSS_SERVICE.create_boss_fight(
            [self.hero.id], BOSS_KEY, initiator_id=self.hero_tid,
        )
        self.assertTrue(COMBAT_SERVICE.start_session(sid, self.hero_tid))
        npc_id = _npc_char_id(sid)
        _run_fight_to_end(sid, self.hero, npc_id)

        boss = _boss_status(BOSS_KEY)
        self.assertEqual(boss["status"], "defeated")
        self.assertEqual(boss["kill_count"], 1)
        self.assertIsNotNone(boss["respawn_at"])

        xel = ECONOMY_SERVICE.get_balance(self.hero.id)
        self.assertEqual(xel - start_xel, pool_xel, "single contributor takes the pool")
        # Bank integration: the pool is minted into the world treasury once...
        funding = DB.fetchall(
            """SELECT * FROM transactions
                  WHERE reference_id LIKE ? AND transaction_type = 'boss_reward'""",
            ("boss:{0}:{1}:{2}:fund".format(BOSS_KEY, 1, boss["id"]),),
        )
        self.assertEqual(len(funding), 1)
        # ...then paid to the hero as a fee-less house transfer.
        paid = DB.fetchall(
            """SELECT * FROM transactions
                  WHERE reference_id LIKE ? AND transaction_type = 'transfer_received'""",
            ("boss:{0}:{1}:{2}".format(BOSS_KEY, 1, self.hero.id),),
        )
        self.assertEqual(len(paid), 1)

        xp = CHARACTER_SERVICE.get_character(self.hero.id).xp
        level = CHARACTER_SERVICE.get_character(self.hero.id).level
        self.assertTrue(xp > start_xp or level > start_level, "boss XP was granted")
        claimed = DB.fetchone(
            "SELECT reward_xp FROM boss_participants WHERE character_id = ?",
            (self.hero.id,),
        )
        self.assertEqual(int(claimed["reward_xp"]), pool_xp)

        COMBAT_SERVICE._end_session(sid, 1)
        boss2 = _boss_status(BOSS_KEY)
        self.assertEqual(boss2["kill_count"], 1, "no double kill")
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.hero.id), xel)
        self.assertEqual(CHARACTER_SERVICE.get_character(self.hero.id).xp, xp)


class BossGMTest(_BossTestBase):
    def _fight_to_partial(self):
        sid, _ = BOSS_SERVICE.create_boss_fight(
            [self.hero.id], BOSS_KEY, initiator_id=self.hero_tid,
        )
        self.assertTrue(COMBAT_SERVICE.start_session(sid, self.hero_tid))
        npc_id = _npc_char_id(sid)
        _run_fight_to_end(sid, self.hero, npc_id)
        boss = _boss_status(BOSS_KEY)
        self.assertLess(boss["current_hp"], boss["max_hp"])

    def test_spawn_resets_hp(self):
        self._fight_to_partial()
        ok, msg = BOSS_SERVICE.spawn(BOSS_KEY, OWNER_TID)
        self.assertTrue(ok, msg)
        boss = _boss_status(BOSS_KEY)
        self.assertEqual(boss["current_hp"], boss["max_hp"])
        self.assertEqual(boss["status"], "active")

    def test_force_kill_skips_rewards(self):
        self._fight_to_partial()
        xel_before = ECONOMY_SERVICE.get_balance(self.hero.id)
        ok, msg = BOSS_SERVICE.force_kill(BOSS_KEY, OWNER_TID)
        self.assertTrue(ok, msg)
        boss = _boss_status(BOSS_KEY)
        self.assertEqual(boss["status"], "defeated")
        self.assertEqual(boss["kill_count"], 1)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.hero.id), xel_before)


class BossRespawnTest(_BossTestBase):
    def test_respawn_before_expiry_does_nothing(self):
        BOSS_SERVICE.force_kill(BOSS_KEY, OWNER_TID)
        respawned = BOSS_SERVICE.respawn_due_sweep()
        self.assertEqual(respawned, 0)
        self.assertEqual(_boss_status(BOSS_KEY)["status"], "defeated")

    def test_respawn_after_expiry(self):
        BOSS_SERVICE.force_kill(BOSS_KEY, OWNER_TID)
        DB.execute(
            "UPDATE bosses SET respawn_at = datetime('now') WHERE boss_key = ?",
            (BOSS_KEY,),
        )
        respawned = BOSS_SERVICE.respawn_due_sweep()
        self.assertEqual(respawned, 1)
        boss = _boss_status(BOSS_KEY)
        self.assertEqual(boss["status"], "active")
        self.assertEqual(boss["current_hp"], boss["max_hp"])
        self.assertIsNone(boss["respawn_at"])


class BossMissionTest(_BossTestBase):
    def test_defeat_boss_advances_objective(self):
        mid = MISSION_SERVICE.create_mission(
            name="Boss Hunt", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=OWNER_TID,
            xel_reward=0, xp_reward=0, recommended_level=1,
            auto_complete=True, completion_rule="all",
        )
        self.assertTrue(
            MISSION_SERVICE.assign_mission(mid, [self.hero.id], gm_id=OWNER_TID)
        )
        oid = MISSION_SERVICE.add_objective(
            mid, "Defeat Grumble", "defeat_boss",
            {"enemy": BOSS_KEY}, 1, 0,
        )
        self.assertIsNotNone(oid)
        self.assertEqual(
            MISSION_SERVICE.get_mission(mid).status, MissionStatus.ACTIVE,
        )
        MISSION_SERVICE.register_defeat_boss([self.hero.id], BOSS_KEY)
        self.assertEqual(
            MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED,
        )

    def test_boss_key_mismatch_does_not_advance(self):
        mid = MISSION_SERVICE.create_mission(
            name="Boss Hunt 2", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=OWNER_TID,
            xel_reward=0, xp_reward=0, recommended_level=1,
            auto_complete=True, completion_rule="all",
        )
        self.assertTrue(
            MISSION_SERVICE.assign_mission(mid, [self.hero.id], gm_id=OWNER_TID)
        )
        MISSION_SERVICE.add_objective(
            mid, "Defeat", "defeat_boss",
            {"enemy": BOSS_KEY}, 1, 0,
        )
        MISSION_SERVICE.register_defeat_boss([self.hero.id], "storm_warden")
        self.assertEqual(
            MISSION_SERVICE.get_mission(mid).status, MissionStatus.ACTIVE,
        )


if __name__ == "__main__":
    unittest.main()
