"""Combat Event Bus -> Mission integration (Combat Event Bus phase, C.EB).

Lives in the missions domain so combat-only tests keep running on an empty
missions table (discover order invariant).

- CHARACTER_KILLED -> MissionEventHandler -> register_kill replaces the old
  direct CombatService -> MissionService call: a PVE kill completes the mission
  through the bus, never by a hard-coded service-to-service call
- attack surfaces ATTACK_RESOLVED / DAMAGE_DEALT / CHARACTER_KILLED; session
  end surfaces COMBAT_ENDED exactly once
- re-ending a finished session cannot double-emit COMBAT_ENDED nor double the
  kill credit
"""

import json
import unittest
from unittest import mock

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("missions_event_bus")

from services.combat_event_bus import CombatEventType  # noqa: E402
from services.combat_service import (  # noqa: E402
    COMBAT_SERVICE, CombatAction, ActionType,
)
from services.mission_service import (  # noqa: E402
    MISSION_SERVICE, MissionStatus, MissionDifficulty,
)
from database.database import DB  # noqa: E402


BUS_TID = 41001


def _boost(char_id, **fields):
    sets = ", ".join("{0} = ?".format(k) for k in fields)
    DB.execute(
        "UPDATE characters SET {0} WHERE id = ?".format(sets),
        (*fields.values(), char_id),
    )


class MissionKillIntegrationTest(unittest.TestCase):
    """A PVE kill completes a mission through the bus, not a direct call."""

    def setUp(self):
        seed_users(BUS_TID, 1)
        self.hero = create_test_character("BusHero")
        _boost(self.hero.id, strength=400, dexterity=300, vigor=100)

        # Kill objective: the bus handler must feed register_kill("npc",
        # "bandit_01") -> mission completes.
        self.mid = MISSION_SERVICE.create_mission(
            name="HuntBus", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=1, xel_reward=0, xp_reward=0,
            recommended_level=1, auto_complete=True, completion_rule="all",
        )
        self.assertTrue(MISSION_SERVICE.assign_mission(self.mid, [self.hero.id], gm_id=1))
        self.oid = MISSION_SERVICE.add_objective(
            self.mid, "Kill bandit", "kill", {"enemy": "bandit_01"}, 1, 0,
        )
        self.assertIsNotNone(self.oid)

        self.sid = COMBAT_SERVICE.create_pve_session(
            BUS_TID, "bandit_01", [self.hero.id], {"max_rounds": 20},
        )
        self.assertTrue(self.sid)
        self.assertTrue(COMBAT_SERVICE.start_session(self.sid, BUS_TID))

    def _npc_id(self):
        return next(
            p for p in COMBAT_SERVICE.get_participants(self.sid)
            if p.is_npc
        ).character_id

    def _kill_action(self):
        return CombatAction(
            actor_id=self.hero.id,
            action_type=ActionType.LIGHT_ATTACK,
            target_id=self._npc_id(),
        )

    def _events(self, event_type=None, combat_id=None):
        rows = DB.fetchall("SELECT event_type, combat_id, payload FROM combat_events")
        out = []
        for r in rows:
            if event_type and r["event_type"] != event_type.value:
                continue
            if combat_id is not None and r["combat_id"] != combat_id:
                continue
            out.append(json.loads(r["payload"]))
        return out

    def test_kill_completes_mission_via_bus_and_persists_events(self):
        with mock.patch("services.combat.engine.random.randint", return_value=100):
            res = COMBAT_SERVICE.process_action(self.sid, self.hero.id, self._kill_action())
        self.assertTrue(res.get("success"), res)
        self.assertEqual(
            MISSION_SERVICE.get_mission(self.mid).status, MissionStatus.COMPLETED,
            "CHARACTER_KILLED event must advance the kill objective",
        )
        po = {p.objective_id: p for p in
              MISSION_SERVICE.get_participant_objectives(self.mid, self.hero.id)}
        self.assertEqual(po[self.oid].current_count, 1)

        kills = self._events(CombatEventType.CHARACTER_KILLED, self.sid)
        self.assertEqual(len(kills), 1)
        self.assertEqual(kills[0]["victim_type"], "npc")
        self.assertEqual(kills[0]["victim_template_id"], "bandit_01")
        self.assertEqual(kills[0]["actor_character_id"], self.hero.id)

        self.assertTrue(
            self._events(CombatEventType.ATTACK_RESOLVED, self.sid),
            "attack must surface attack_resolved",
        )
        self.assertTrue(
            self._events(CombatEventType.DAMAGE_DEALT, self.sid),
            "attack must surface damage_dealt",
        )
        ended = self._events(CombatEventType.COMBAT_ENDED, self.sid)
        self.assertEqual(len(ended), 1, "a finished session ends exactly once")

    def test_re_end_session_does_not_double_dispatch(self):
        with mock.patch("services.combat.engine.random.randint", return_value=100):
            res = COMBAT_SERVICE.process_action(self.sid, self.hero.id, self._kill_action())
        self.assertTrue(res.get("success"), res)
        self.assertEqual(len(self._events(CombatEventType.COMBAT_ENDED, self.sid)), 1)
        po_before = {p.objective_id: p for p in
                     MISSION_SERVICE.get_participant_objectives(self.mid, self.hero.id)}
        kills_before = len(self._events(CombatEventType.CHARACTER_KILLED, self.sid))

        COMBAT_SERVICE._end_session(self.sid, 1)

        self.assertEqual(len(self._events(CombatEventType.COMBAT_ENDED, self.sid)), 1,
                         "re-ending must not produce a second combat_ended event")
        self.assertEqual(len(self._events(CombatEventType.CHARACTER_KILLED, self.sid)),
                         kills_before)
        po_after = {p.objective_id: p for p in
                    MISSION_SERVICE.get_participant_objectives(self.mid, self.hero.id)}
        self.assertEqual(po_after[self.oid].current_count,
                         po_before[self.oid].current_count,
                         "no double kill credit")


if __name__ == "__main__":
    unittest.main()