"""Combat session history tests: round snapshots, actions, replay, winner."""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("combat")

from services.combat_service import (  # noqa: E402
    COMBAT_SERVICE,
    CombatSessionType,
    CombatAction,
    ActionType,
    CombatSessionStatus,
)
from database.database import DB  # noqa: E402


class CombatHistoryTest(unittest.TestCase):
    def setUp(self):
        seed_users(1, 2)
        self.c1 = create_test_character("HistA", "Human", "Warrior")
        self.c2 = create_test_character("HistB", "Human", "Warrior")
        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=1,
            participants=[
                {"character_id": self.c1.id, "team_id": 1},
                {"character_id": self.c2.id, "team_id": 2},
            ],
            settings={"max_rounds": 5},
        )
        self.assertTrue(self.sid)

    def test_start_session_records_round_one(self):
        self.assertTrue(COMBAT_SERVICE.start_session(self.sid, 1))
        history = COMBAT_SERVICE.get_combat_history(self.sid)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["round_number"], 1)
        self.assertNotEqual(history[0]["snapshot"], [])

    def test_new_round_records_snapshot(self):
        COMBAT_SERVICE.start_session(self.sid, 1)
        COMBAT_SERVICE._start_new_round(self.sid)
        history = COMBAT_SERVICE.get_combat_history(self.sid)
        self.assertEqual(len(history), 2)
        self.assertEqual(history[-1]["round_number"], 2)

    def test_actions_grouped_under_round(self):
        COMBAT_SERVICE.start_session(self.sid, 1)
        DB.execute(
            """INSERT INTO combat_logs (session_id, round_number, turn_number, actor_id, action_type,
               dice_roll, dice_modifier, final_roll, target_id, result, damage, description)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (self.sid, 1, 1, self.c1.id, "light_attack", 90, 9, 99, self.c2.id, "critical", 25, "HistA critical hit!"),
        )
        history = COMBAT_SERVICE.get_combat_history(self.sid)
        self.assertEqual(len(history[0]["actions"]), 1)

    def test_end_session_records_winner_and_writes_back_state(self):
        COMBAT_SERVICE.start_session(self.sid, 1)
        COMBAT_SERVICE._end_session(self.sid, 1)
        history = COMBAT_SERVICE.get_combat_history(self.sid)
        self.assertEqual(history[-1]["winner_team_id"], 1)
        replay = COMBAT_SERVICE.get_combat_replay(self.sid)
        self.assertIn("ROUND", replay)

    def test_character_session_listing(self):
        COMBAT_SERVICE.start_session(self.sid, 1)
        sessions = COMBAT_SERVICE.get_character_combat_sessions(self.c1.id)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["id"], self.sid)


if __name__ == "__main__":
    unittest.main()


class TurnProgressionTest(unittest.TestCase):
    """Phase 3 / C0.1-C0.2: turn must advance after a successful action,
    and failed actions must not consume the turn."""

    def setUp(self):
        seed_users(1, 2)
        self.c1 = create_test_character("TP_A", "Human", "Warrior")
        self.c2 = create_test_character("TP_B", "Human", "Warrior")
        # Make c1's initiative higher so c1 is always position 0.
        DB.execute("UPDATE characters SET dexterity = 60 WHERE id = ?", (self.c1.id,))
        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=1,
            participants=[
                {"character_id": self.c1.id, "team_id": 1},
                {"character_id": self.c2.id, "team_id": 2},
            ],
            settings={"max_rounds": 10},
        )
        COMBAT_SERVICE.start_session(self.sid, 1)

    def test_turn_advances_after_successful_action(self):
        first = COMBAT_SERVICE.get_current_turn_participant(self.sid)
        self.assertEqual(first.character_id, self.c1.id)
        res = COMBAT_SERVICE.process_action(
            self.sid,
            self.c1.id,
            CombatAction(actor_id=self.c1.id, action_type=ActionType.LIGHT_ATTACK, target_id=self.c2.id),
        )
        self.assertTrue(res.get("success"), res)
        second = COMBAT_SERVICE.get_current_turn_participant(self.sid)
        self.assertEqual(second.character_id, self.c2.id)

    def test_failed_action_does_not_consume_turn(self):
        # Drain c1's stamina so light_attack fails (insufficient stamina).
        DB.execute(
            "UPDATE combat_participants SET current_stamina = 0 WHERE session_id = ? AND character_id = ?",
            (self.sid, self.c1.id),
        )
        res = COMBAT_SERVICE.process_action(
            self.sid,
            self.c1.id,
            CombatAction(actor_id=self.c1.id, action_type=ActionType.LIGHT_ATTACK, target_id=self.c2.id),
        )
        self.assertFalse(res.get("success"), res)
        self.assertIn("error", res)
        # Turn should NOT have moved — same participant is still current.
        still_first = COMBAT_SERVICE.get_current_turn_participant(self.sid)
        self.assertEqual(still_first.character_id, self.c1.id)

    def test_session_ends_when_all_opponents_dead(self):
        # Set c2 hp=1, give c1 guaranteed hit (high dex already set).
        DB.execute(
            "UPDATE combat_participants SET current_hp = 1 WHERE session_id = ? AND character_id = ?",
            (self.sid, self.c2.id),
        )
        res = COMBAT_SERVICE.process_action(
            self.sid,
            self.c1.id,
            CombatAction(actor_id=self.c1.id, action_type=ActionType.LIGHT_ATTACK, target_id=self.c2.id),
        )
        self.assertTrue(res.get("success"))
        session = COMBAT_SERVICE.get_session(self.sid)
        self.assertEqual(session["status"], CombatSessionStatus.FINISHED.value)
        self.assertEqual(session["winner_id"], 1)

    def test_dead_character_marked_is_dead(self):
        DB.execute(
            "UPDATE combat_participants SET current_hp = 1 WHERE session_id = ? AND character_id = ?",
            (self.sid, self.c2.id),
        )
        COMBAT_SERVICE.process_action(
            self.sid,
            self.c1.id,
            CombatAction(actor_id=self.c1.id, action_type=ActionType.LIGHT_ATTACK, target_id=self.c2.id),
        )
        from services.character_service import CHARACTER_SERVICE
        char2 = CHARACTER_SERVICE.get_character(self.c2.id)
        self.assertTrue(char2.combat_state.is_dead)
        self.assertEqual(char2.combat_state.hp, 0)
        self.assertEqual(char2.combat_state.death_count, 1)


class MaxRoundsDrawTest(unittest.TestCase):
    """Phase 3 / C0.5: combat ends in a draw when max_rounds is reached."""

    def setUp(self):
        seed_users(1, 2)
        self.c1 = create_test_character("Draw_A", "Human", "Warrior")
        self.c2 = create_test_character("Draw_B", "Human", "Warrior")
        DB.execute("UPDATE characters SET dexterity = 60 WHERE id = ?", (self.c1.id,))
        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=1,
            participants=[
                {"character_id": self.c1.id, "team_id": 1},
                {"character_id": self.c2.id, "team_id": 2},
            ],
            settings={"max_rounds": 1},
        )
        COMBAT_SERVICE.start_session(self.sid, 1)

    def test_draw_when_max_rounds_reached(self):
        # c1 attacks (guaranteed hit). Damage ~ 10 (low str=5, c2 hp ~150), no kill.
        COMBAT_SERVICE.process_action(
            self.sid,
            self.c1.id,
            CombatAction(actor_id=self.c1.id, action_type=ActionType.LIGHT_ATTACK, target_id=self.c2.id),
        )
        # c2 attacks back.
        COMBAT_SERVICE.process_action(
            self.sid,
            self.c2.id,
            CombatAction(actor_id=self.c2.id, action_type=ActionType.LIGHT_ATTACK, target_id=self.c1.id),
        )
        session = COMBAT_SERVICE.get_session(self.sid)
        self.assertEqual(session["status"], CombatSessionStatus.FINISHED.value)
        # Draws use the -1 sentinel (0 is a valid winning team for PVE parties).
        self.assertEqual(session["winner_id"], -1)