"""Combat 2.0 tests: item use in combat, MAGIC action, turn timeouts,
status-effects table sync, and training-session persistence policies."""

import random
import unittest
from datetime import datetime, timedelta
from unittest import mock

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("combat_v2")

from database.database import DB  # noqa: E402
from services.combat_service import (  # noqa: E402
    COMBAT_SERVICE, CombatSessionType, CombatSessionStatus,
    CombatAction, ActionType,
)
from services.combat.engine import COMBAT_RULES, ActionInput, Combatant, CombatantStats, CombatantState  # noqa: E402
from services.character_service import CHARACTER_SERVICE  # noqa: E402
from services.inventory_service import INVENTORY_SERVICE  # noqa: E402


def _combatant(cid: int, name: str, intelligence: int = 10, mana: int = 100, stamina: int = 100) -> Combatant:
    return Combatant(
        character_id=cid,
        name=name,
        stats=CombatantStats(
            strength=20, dexterity=20, vigor=20, intelligence=intelligence,
            stamina_stat=20, mana_stat=20, faith=10, luck=5,
        ),
        state=CombatantState(hp=100, max_hp=100, stamina=stamina, max_stamina=100, mana=mana, max_mana=100),
        team_id=1,
        weapon_bonus=15,
        armor_bonus=0,
    )


class EngineMagicTest(unittest.TestCase):
    def test_magic_costs_stamina_and_mana(self):
        attacker = _combatant(1, "MageA", intelligence=10)
        defender = _combatant(2, "MageB")
        res = COMBAT_RULES.resolve_magic(attacker, defender, rng=random.Random(7))
        self.assertTrue(res.success)
        self.assertEqual(res.action_type.value, "magic")
        self.assertEqual(res.damage_type, "magic")
        self.assertEqual(attacker.state.stamina, 100 - COMBAT_RULES.stamina_costs["magic"])
        self.assertEqual(attacker.state.mana, 100 - COMBAT_RULES.magic_mana_cost)

    def test_magic_rejects_low_mana(self):
        attacker = _combatant(1, "MageA", mana=5)
        defender = _combatant(2, "MageB")
        res = COMBAT_RULES.resolve_magic(attacker, defender, rng=random.Random(1))
        self.assertFalse(res.success)
        self.assertIsNotNone(res.error)

    def test_magic_critical_scales(self):
        class FixedRng:
            def randint(self, lo, hi):
                return 100

        attacker = _combatant(1, "MageA", intelligence=10)
        defender = _combatant(2, "MageB")
        res = COMBAT_RULES.resolve_magic(attacker, defender, rng=FixedRng())
        self.assertTrue(res.success)
        self.assertEqual(res.result.value, "critical")
        self.assertGreater(res.damage, 0)
        self.assertLess(defender.state.hp, 100)


class EngineItemUseTest(unittest.TestCase):
    def test_item_use_heals_clamped(self):
        combatant = _combatant(1, "PotionA", stamina=100)
        combatant.state.hp = 40
        res = COMBAT_RULES.resolve_item_use(
            combatant, ActionInput(action_type=ActionType.ITEM_USE, item_heal=50)
        )
        self.assertTrue(res.success)
        self.assertEqual(combatant.state.hp, 90)
        self.assertEqual(combatant.state.stamina, 100 - COMBAT_RULES.stamina_costs["item_use"])

    def test_item_use_full_heal_clamps_at_max(self):
        combatant = _combatant(1, "PotionB")
        combatant.state.hp = 90
        res = COMBAT_RULES.resolve_item_use(
            combatant, ActionInput(action_type=ActionType.ITEM_USE, item_heal=500)
        )
        self.assertTrue(res.success)
        self.assertEqual(combatant.state.hp, combatant.state.max_hp)

    def test_item_use_rejects_no_effect(self):
        combatant = _combatant(1, "PotionC")
        res = COMBAT_RULES.resolve_item_use(
            combatant, ActionInput(action_type=ActionType.ITEM_USE)
        )
        self.assertFalse(res.success)

    def test_item_use_rejects_low_stamina(self):
        combatant = _combatant(1, "PotionD", stamina=0)
        res = COMBAT_RULES.resolve_item_use(
            combatant, ActionInput(action_type=ActionType.ITEM_USE, item_heal=50)
        )
        self.assertFalse(res.success)


class CombatItemUseServiceTest(unittest.TestCase):
    """End-to-end: heal with a potion from the backpack inside a real session."""

    def setUp(self):
        seed_users(1, 2)
        self.hero = create_test_character("ItemHero", "Human", "Warrior")
        self.enemy = create_test_character("ItemFoe", "Human", "Warrior")
        # Pre-damage the hero so the potion actually heals something.
        CHARACTER_SERVICE.modify_combat_state(
            self.hero.id, hp_delta=-50, reason="test_setup", actor_id=1,
        )
        INVENTORY_SERVICE.add_item(self.hero.id, "healing_potion_small", 2)
        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL, initiator_id=1,
            participants=[
                {"character_id": self.hero.id, "team_id": 1},
                {"character_id": self.enemy.id, "team_id": 2},
            ],
        )
        self.assertTrue(COMBAT_SERVICE.start_session(self.sid, 1))

    def _ensure_hero_turn(self):
        current = COMBAT_SERVICE.get_current_turn_participant(self.sid)
        if current and current.character_id != self.hero.id:
            res = COMBAT_SERVICE.process_action(
                self.sid, current.character_id,
                CombatAction(actor_id=current.character_id, action_type=ActionType.SKIP_TURN),
            )
            self.assertTrue(res.get("success"), res)

    def test_consume_potion_restores_hp_and_uses_stock(self):
        self._ensure_hero_turn()
        res = COMBAT_SERVICE.process_action(
            self.sid, self.hero.id,
            CombatAction(actor_id=self.hero.id, action_type=ActionType.ITEM_USE,
                         item_id="healing_potion_small"),
        )
        self.assertTrue(res.get("success"), res)
        self.assertEqual(res.get("result"), "item_use")
        self.assertEqual(res["effects"].get("heal"), 50)
        self.assertEqual(res["hp"], 100, "Potion should have restored HP to max")

        pb = COMBAT_SERVICE.get_participants(self.sid)
        hero = next(p for p in pb if p.character_id == self.hero.id)
        self.assertEqual(hero.current_hp, 100)
        # Item use costs 10 stamina; finishing both turns triggers the round
        # regen (+10), so the survivor can read either 90 or 100.
        self.assertIn(hero.current_stamina, (90, 100))

        stock = {i.item_id: i.quantity for i in INVENTORY_SERVICE.get_inventory(self.hero.id)}
        self.assertEqual(stock.get("healing_potion_small"), 1, "One potion consumed")

    def test_not_your_turn_item_use_rejected(self):
        current = COMBAT_SERVICE.get_current_turn_participant(self.sid)
        res = COMBAT_SERVICE.process_action(
            self.sid, self.enemy.id,
            CombatAction(actor_id=self.enemy.id, action_type=ActionType.ITEM_USE,
                         item_id="healing_potion_small"),
        )
        self.assertFalse(res.get("success"), res)
        # Either "not your turn" or "not in inventory" is a valid rejection;
        # the action must never be allowed when it cannot be applied.
        if current and current.character_id != self.enemy.id:
            self.assertIn("نوبت", res.get("error", ""))

    def test_magic_action_damages_enemy(self):
        self._ensure_hero_turn()
        # Force a crit on the attack roll (dice_type=100) but keep the damage
        # dice at its roll of 1 so the enemy survives (not a one-shot overkill).
        def _fake_randint(lo, hi):
            return 100 if hi >= 100 else 1

        with mock.patch("services.combat.engine.random.randint", side_effect=_fake_randint):
            res = COMBAT_SERVICE.process_action(
                self.sid, self.hero.id,
                CombatAction(actor_id=self.hero.id, action_type=ActionType.MAGIC,
                             target_id=self.enemy.id),
            )
        self.assertTrue(res.get("success"), res)
        self.assertEqual(res.get("damage_type"), "magic")
        self.assertGreater(res.get("damage", 0), 0)

        pb = COMBAT_SERVICE.get_participants(self.sid)
        enemy = next(p for p in pb if p.character_id == self.enemy.id)
        self.assertLess(enemy.current_hp, 100)
        hero = next(p for p in pb if p.character_id == self.hero.id)
        self.assertLess(hero.current_mana, 100, "Magic should consume mana")
        self.assertLess(hero.current_stamina, 100, "Magic should consume stamina")


class TurnTimeoutTest(unittest.TestCase):
    def setUp(self):
        seed_users(3, 4)
        self.c1 = create_test_character("TimeA", "Human", "Warrior")
        self.c2 = create_test_character("TimeB", "Human", "Warrior")
        init = mock.patch.object(
            COMBAT_SERVICE, "_calculate_initiative",
            side_effect=lambda char: 999 if char.id == self.c1.id else 1,
        )
        init.start()
        self.addCleanup(init.stop)
        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL, initiator_id=3,
            participants=[
                {"character_id": self.c1.id, "team_id": 1},
                {"character_id": self.c2.id, "team_id": 2},
            ],
            settings={"turn_timeout": 30},
        )
        self.assertTrue(COMBAT_SERVICE.start_session(self.sid, 3))

    def test_no_expired_turns_when_fresh(self):
        self.assertEqual(COMBAT_SERVICE.expire_timed_out_turns(now=datetime(2000, 1, 1)), 0)

    def test_expired_turn_forfeits_and_moves_on(self):
        # Initiative is rolled per session, so detect who was first dynamically.
        first = COMBAT_SERVICE.get_current_turn_participant(self.sid)
        other = self.c2.id if first.character_id == self.c1.id else self.c1.id

        # Reset the deadline for every leftover session (this module shares one
        # isolated DB), then let the sweeper run.
        DB.execute("UPDATE combat_sessions SET turn_deadline_at = ?",
                   (datetime(2000, 1, 1).isoformat(),))
        expired = COMBAT_SERVICE.expire_timed_out_turns(now=datetime.utcnow() + timedelta(minutes=5))
        self.assertGreaterEqual(expired, 1)

        session = COMBAT_SERVICE.get_session(self.sid)
        self.assertEqual(session["status"], CombatSessionStatus.ACTIVE.value)
        current = COMBAT_SERVICE.get_current_turn_participant(self.sid)
        self.assertEqual(current.character_id, other, "Turn should move to the other participant")
        self.assertGreater(session["turn_deadline_at"], datetime.utcnow().isoformat(),
                           "Deadline should be refreshed for the new player")

    def test_deadline_refreshed_after_action(self):
        DB.execute("UPDATE combat_sessions SET turn_deadline_at = ? WHERE id = ?",
                   (datetime(2000, 1, 1).isoformat(), self.sid))
        COMBAT_SERVICE.process_action(
            self.sid, self.c1.id,
            CombatAction(actor_id=self.c1.id, action_type=ActionType.SKIP_TURN),
        )
        after = COMBAT_SERVICE.get_session(self.sid)["turn_deadline_at"]
        self.assertGreater(after, datetime(2000, 1, 1).isoformat(),
                           "Acting should refresh the turn deadline")


class StatusEffectsSyncTest(unittest.TestCase):
    """Live effects stay queryable in combat_status_effects until they expire."""

    def setUp(self):
        seed_users(5, 6)
        self.c1 = create_test_character("FxA", "Human", "Warrior")
        self.c2 = create_test_character("FxB", "Human", "Warrior")
        init = mock.patch.object(
            COMBAT_SERVICE, "_calculate_initiative",
            side_effect=lambda char: 999 if char.id == self.c1.id else 1,
        )
        init.start()
        self.addCleanup(init.stop)
        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL, initiator_id=5,
            participants=[
                {"character_id": self.c1.id, "team_id": 1},
                {"character_id": self.c2.id, "team_id": 2},
            ],
        )
        self.assertTrue(COMBAT_SERVICE.start_session(self.sid, 5))

        if COMBAT_SERVICE.get_current_turn_participant(self.sid).character_id != self.c1.id:
            raise AssertionError("c1 should always act first")

    def _effect_rows(self, character_id):
        return DB.fetchall(
            "SELECT * FROM combat_status_effects WHERE session_id = ? AND character_id = ?",
            (self.sid, character_id),
        )

    def test_dodge_effect_project_to_table(self):
        res = COMBAT_SERVICE.process_action(
            self.sid, self.c1.id,
            CombatAction(actor_id=self.c1.id, action_type=ActionType.DODGE),
        )
        self.assertTrue(res.get("success"), res)
        rows = self._effect_rows(self.c1.id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["effect_id"], "dodge")
        self.assertEqual(rows[0]["duration"], 1)

    def test_effect_removed_after_round_tick(self):
        res = COMBAT_SERVICE.process_action(
            self.sid, self.c1.id,
            CombatAction(actor_id=self.c1.id, action_type=ActionType.DODGE),
        )
        self.assertTrue(res.get("success"), res)
        self.assertEqual(len(self._effect_rows(self.c1.id)), 1)
        # c2 acts → round completes → the dodge effect ticks to 0; both the
        # live JSON and the projected table rows must be re-synced to empty.
        COMBAT_SERVICE.process_action(
            self.sid, self.c2.id,
            CombatAction(actor_id=self.c2.id, action_type=ActionType.SKIP_TURN),
        )
        self.assertEqual(len(self._effect_rows(self.c1.id)), 0, "Expired dodge effect should be gone")

        rows = DB.fetchall(
            "SELECT status_effects FROM combat_participants WHERE session_id = ? AND character_id = ?",
            (self.sid, self.c1.id),
        )
        self.assertEqual(rows[0]["status_effects"], "[]")


class TrainingPolicyTest(unittest.TestCase):
    """TRAINING sessions simulate combat: no persistent death, no lasting damage."""

    def setUp(self):
        seed_users(7, 8)
        self.hero = create_test_character("SparHero", "Human", "Warrior")
        self.enemy = create_test_character("SparFoe", "Human", "Warrior")
        INVENTORY_SERVICE.add_item(self.hero.id, "iron_sword", 1)
        inv = {i.item_id: i for i in INVENTORY_SERVICE.get_inventory(self.hero.id)}
        self.assertTrue(INVENTORY_SERVICE.equip_item(self.hero.id, inv["iron_sword"].id)[0])

    def test_training_kill_does_not_persist_to_character(self):
        sid = COMBAT_SERVICE.create_session(
            CombatSessionType.TRAINING, initiator_id=7,
            participants=[
                {"character_id": self.hero.id, "team_id": 1},
                {"character_id": self.enemy.id, "team_id": 2},
            ],
            settings={"max_rounds": 30},
        )
        COMBAT_SERVICE.start_session(sid, 7)

        with mock.patch("services.combat.engine.random.randint", return_value=100):
            guard = 0
            while CHARACTER_SERVICE.get_character(self.enemy.id).combat_state.hp > 0 and guard < 30:
                guard += 1
                session = COMBAT_SERVICE.get_session(sid)
                if session["status"] != CombatSessionStatus.ACTIVE.value:
                    break
                current = COMBAT_SERVICE.get_current_turn_participant(sid)
                if current is None:
                    break
                target = self.enemy.id if current.character_id == self.hero.id else self.hero.id
                res = COMBAT_SERVICE.process_action(
                    sid, current.character_id,
                    CombatAction(actor_id=current.character_id,
                                 action_type=ActionType.LIGHT_ATTACK,
                                 target_id=target),
                )
                self.assertTrue(res.get("success"), res)

        self.assertEqual(COMBAT_SERVICE.get_session(sid)["status"], CombatSessionStatus.FINISHED.value)
        # Training: the character must be untouched even though it "died" in combat.
        self.assertEqual(CHARACTER_SERVICE.get_character(self.enemy.id).combat_state.hp, 100)
        hero = CHARACTER_SERVICE.get_character(self.hero.id)
        self.assertEqual(hero.combat_state.hp, 100, "Training damage must not persist either")


if __name__ == "__main__":
    unittest.main()