"""Combat Event Bus (Combat Event Bus phase, C.EB): transport semantics.

1. the bus persists every emitted event once (UNIQUE event_id) and never runs
   handlers twice (idempotent delivery, default-id dedup scheme verified)
2. skill/item actions surface SKILL_USED / ITEM_USED / HEAL_PERFORMED from a
   real session (mission side of the integration lives in test_missions_event_bus)
"""

import json
import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("combat_event_bus")

from services.combat_event_bus import (  # noqa: E402
    CombatEventBus, CombatEventType,
)
from services.combat_service import (  # noqa: E402
    COMBAT_SERVICE, CombatSessionType, CombatAction, ActionType,
)
from services.character_service import CHARACTER_SERVICE  # noqa: E402
from services.inventory_service import INVENTORY_SERVICE  # noqa: E402
from database.database import DB  # noqa: E402


SKILL_TID = 41003
ITEM_TID = 41004


class BusUnitTest(unittest.TestCase):
    """The bus itself: subscribe/emit/round-trip persistence + idempotency."""

    def setUp(self):
        self.bus = CombatEventBus()

    def test_emit_dispatches_subscriber_and_persists_once(self):
        seen = []
        self.bus.subscribe(CombatEventType.ATTACK_RESOLVED, seen.append)

        first = self.bus.emit(
            101, CombatEventType.ATTACK_RESOLVED, round_number=2,
            actor_character_id=7, target_character_id=8,
            attack_type="light_attack", result="critical",
        )
        self.assertIsNotNone(first)
        self.assertEqual(seen, [first])
        self.assertEqual(first.combat_id, 101)
        self.assertEqual(first.round_number, 2)
        self.assertEqual(first.actor_character_id, 7)
        self.assertEqual(first.data["result"], "critical")

        duplicate = self.bus.emit(
            101, CombatEventType.ATTACK_RESOLVED, round_number=2,
            actor_character_id=7, target_character_id=8,
            attack_type="light_attack", result="critical",
        )
        self.assertIsNone(duplicate, "same event_id must be a silent no-op")
        self.assertEqual(seen, [first], "handler must not run twice")

        row = DB.fetchone(
            "SELECT COUNT(*) AS c FROM combat_events "
            "WHERE event_id = ?", (first.event_id,),
        )
        self.assertEqual(row["c"], 1, "event persisted exactly once")

    def test_distinct_events_are_all_delivered(self):
        seen = []
        self.bus.subscribe(CombatEventType.DAMAGE_DEALT, seen.append)
        for i in range(3):
            ev = self.bus.emit(
                101, CombatEventType.DAMAGE_DEALT, round_number=i + 1,
                actor_character_id=7, target_character_id=8,
                damage=10 + i, source="attack",
            )
            self.assertIsNotNone(ev)
        self.assertEqual(len(seen), 3,
                         "different rounds must be distinct event_ids")

    def test_default_event_id_dedupes_same_round_actor_target(self):
        seen = []
        self.bus.subscribe(CombatEventType.DAMAGE_DEALT, seen.append)
        first = self.bus.emit(
            102, CombatEventType.DAMAGE_DEALT, round_number=3,
            actor_character_id=9, target_character_id=10, damage=25,
        )
        second = self.bus.emit(
            102, CombatEventType.DAMAGE_DEALT, round_number=3,
            actor_character_id=9, target_character_id=10, damage=25,
        )
        self.assertIsNotNone(first)
        self.assertIsNone(second)

    def test_distinct_hits_same_pair_delivered_separately(self):
        """Two genuine hits from the same actor on the same target in one round
        must produce two distinct DAMAGE_DEALT events when the emitter provides
        occurrence-based event_ids (the correct pattern documented in the module
        docstring).  A future multi-hit skill or boss mechanic will rely on this
        contract."""
        seen = []
        self.bus.subscribe(CombatEventType.DAMAGE_DEALT, seen.append)
        hit1 = self.bus.emit(
            110, CombatEventType.DAMAGE_DEALT, round_number=1,
            event_id="damage_dealt:110:1:7:8:1",
            actor_character_id=7, target_character_id=8,
            damage=30, source="attack",
        )
        hit2 = self.bus.emit(
            110, CombatEventType.DAMAGE_DEALT, round_number=1,
            event_id="damage_dealt:110:1:7:8:2",
            actor_character_id=7, target_character_id=8,
            damage=25, source="attack",
        )
        self.assertIsNotNone(hit1)
        self.assertIsNotNone(hit2)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0].data["damage"], 30)
        self.assertEqual(seen[1].data["damage"], 25)
        self.assertNotEqual(hit1.event_id, hit2.event_id)

    def test_duplicate_event_id_runs_handler_once(self):
        """Re-emitting the same event_id (e.g. double-dispatch, retry, audit
        replay) must be a silent no-op: the handler is not called again and
        the database still contains exactly one row."""
        seen = []
        self.bus.subscribe(CombatEventType.DAMAGE_DEALT, seen.append)
        first = self.bus.emit(
            111, CombatEventType.DAMAGE_DEALT, round_number=1,
            event_id="damage_dealt:111:1:7:8:first_hit",
            actor_character_id=7, target_character_id=8,
            damage=40, source="attack",
        )
        retry = self.bus.emit(
            111, CombatEventType.DAMAGE_DEALT, round_number=1,
            event_id="damage_dealt:111:1:7:8:first_hit",
            actor_character_id=7, target_character_id=8,
            damage=40, source="attack",
        )
        self.assertIsNotNone(first)
        self.assertIsNone(retry)
        self.assertEqual(len(seen), 1)
        row = DB.fetchone(
            "SELECT COUNT(*) AS c FROM combat_events "
            "WHERE event_id = ?", (first.event_id,),
        )
        self.assertEqual(row["c"], 1)

    def test_explicit_event_id_wins(self):
        first = self.bus.emit(
            103, CombatEventType.COMBAT_ENDED, round_number=4,
            event_id="combat_ended:103", winner_team_id=1,
        )
        dup = self.bus.emit(
            103, CombatEventType.COMBAT_ENDED, round_number=5,
            event_id="combat_ended:103", winner_team_id=1,
        )
        self.assertIsNotNone(first)
        self.assertIsNone(dup, "explicit ids dedupe across different rounds")

    def test_round_is_looked_up_when_omitted(self):
        # No combat_sessions row for 999 -> must not blow up, defaults to 0.
        ev = self.bus.emit(
            999, CombatEventType.ATTACK_RESOLVED,
            actor_character_id=1, target_character_id=2,
        )
        self.assertIsNotNone(ev)
        self.assertEqual(ev.round_number, 0)


class SkillAndItemEventTest(unittest.TestCase):
    """SKILL_USED / HEAL_PERFORMED / ITEM_USED surface from real actions."""

    def _hero_enemy_duel(self, tid, name):
        seed_users(tid)
        hero = create_test_character(name)
        foe = create_test_character(name + "_foe")
        CHARACTER_SERVICE.modify_combat_state(
            hero.id, hp_delta=-50, reason="test_setup", actor_id=tid,
        )
        sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL, initiator_id=tid,
            participants=[
                {"character_id": hero.id, "team_id": 1},
                {"character_id": foe.id, "team_id": 2},
            ],
        )
        self.assertTrue(COMBAT_SERVICE.start_session(sid, tid))
        return hero, sid

    def _ensure_hero_turn(self, sid, hero_id):
        current = COMBAT_SERVICE.get_current_turn_participant(sid)
        if current and current.character_id != hero_id:
            res = COMBAT_SERVICE.process_action(
                sid, current.character_id,
                CombatAction(actor_id=current.character_id, action_type=ActionType.SKIP_TURN),
            )
            self.assertTrue(res.get("success"), res)

    def _payloads(self, event_type, combat_id=None):
        rows = DB.fetchall(
            "SELECT event_type, combat_id, payload FROM combat_events ORDER BY id",
        )
        out = []
        for r in rows:
            if r["event_type"] != event_type.value:
                continue
            if combat_id is not None and r["combat_id"] != combat_id:
                continue
            out.append(json.loads(r["payload"]))
        return out

    def test_heal_skill_emits_skill_used_and_heal_performed(self):
        hero, sid = self._hero_enemy_duel(SKILL_TID, "HealHero")
        DB.execute(
            "INSERT OR IGNORE INTO character_skills (character_id, skill_id, current_cooldown, proficiency) VALUES (?, 'heal', 0, 0)",
            (hero.id,),
        )
        self._ensure_hero_turn(sid, hero.id)
        res = COMBAT_SERVICE.process_action(
            sid, hero.id,
            CombatAction(actor_id=hero.id, action_type=ActionType.SKILL,
                         skill_id="heal", target_id=hero.id),
        )
        self.assertTrue(res.get("success"), res)
        self.assertGreater(res.get("healing", 0), 0)

        skill_used = self._payloads(CombatEventType.SKILL_USED, sid)
        self.assertEqual(len(skill_used), 1)
        self.assertEqual(skill_used[0]["skill_id"], "heal")
        self.assertEqual(skill_used[0]["actor_character_id"], hero.id)

        healed = self._payloads(CombatEventType.HEAL_PERFORMED, sid)
        self.assertEqual(len(healed), 1)
        self.assertEqual(healed[0]["healing"], res["healing"])
        self.assertEqual(healed[0]["target_character_id"], hero.id)

    def test_potion_emits_item_used_and_heal_performed(self):
        hero, sid = self._hero_enemy_duel(ITEM_TID, "PotionHero")
        INVENTORY_SERVICE.add_item(hero.id, "healing_potion_small", 1)
        self._ensure_hero_turn(sid, hero.id)
        res = COMBAT_SERVICE.process_action(
            sid, hero.id,
            CombatAction(actor_id=hero.id, action_type=ActionType.ITEM_USE,
                         item_id="healing_potion_small"),
        )
        self.assertTrue(res.get("success"), res)
        self.assertEqual(res["effects"].get("heal"), 50)

        items = self._payloads(CombatEventType.ITEM_USED, sid)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["item_id"], "healing_potion_small")
        self.assertEqual(items[0]["actor_character_id"], hero.id)

        healed = self._payloads(CombatEventType.HEAL_PERFORMED, sid)
        self.assertEqual(len(healed), 1)
        self.assertEqual(healed[0]["healing"], 50)


if __name__ == "__main__":
    unittest.main()