"""Mission 2.0: reward caps, deadline sweeps, participant leave, daily/weekly
assignment limits, and combat kill -> objective wiring."""

import unittest
from datetime import datetime, timedelta
from unittest import mock

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("missions_v2")

from services.mission_service import (  # noqa: E402
    MISSION_SERVICE, MissionStatus, MissionDifficulty, ParticipantStatus,
)
from services.economy_service import ECONOMY_SERVICE  # noqa: E402
from config.game_config import GAME_CONFIG  # noqa: E402


class RewardCapTest(unittest.TestCase):
    def setUp(self):
        seed_users(1)
        self.char = create_test_character("RC_A", "Human", "Thinker")
        self.cid = self.char.id

    def create(self, difficulty, **kw):
        return MISSION_SERVICE.create_mission(
            name="Cap", description="d", difficulty=difficulty,
            mission_type="combat", gm_id=1, recommended_level=1, **kw,
        )

    def test_xel_reward_over_difficulty_cap_rejected(self):
        cap = int(GAME_CONFIG.mission.base_xel_reward_cap
                  * GAME_CONFIG.economy.mission_reward_multiplier["D"])
        self.assertIsNone(self.create(MissionDifficulty.D, xel_reward=cap + 1))
        self.assertIsNotNone(self.create(MissionDifficulty.D, xel_reward=cap))

    def test_xp_reward_over_cap_rejected(self):
        cap = int(GAME_CONFIG.mission.base_xp_reward_cap
                  * GAME_CONFIG.economy.mission_reward_multiplier["D"])
        self.assertIsNone(self.create(MissionDifficulty.D, xel_reward=10, xp_reward=cap + 1))
        self.assertIsNotNone(self.create(MissionDifficulty.D, xel_reward=10, xp_reward=cap))

    def test_reward_cap_scales_with_difficulty(self):
        # SS multiplier is 10.0 -> cap 10000, while the D cap is only 1000.
        d = int(GAME_CONFIG.mission.base_xel_reward_cap
                * GAME_CONFIG.economy.mission_reward_multiplier["D"])
        ss = int(GAME_CONFIG.mission.base_xel_reward_cap
                 * GAME_CONFIG.economy.mission_reward_multiplier["SS"])
        self.assertIsNotNone(self.create(MissionDifficulty.SS, xel_reward=ss))
        if ss > d:
            self.assertIsNone(self.create(MissionDifficulty.D, xel_reward=ss))


class AssignLimitTest(unittest.TestCase):
    def setUp(self):
        seed_users(1)
        self.char = create_test_character("AL_A", "Human", "Thinker")
        self.cid = self.char.id

    def create(self, mission_type):
        mid = MISSION_SERVICE.create_mission(
            name="Limit", description="d", difficulty=MissionDifficulty.D,
            mission_type=mission_type, gm_id=1, xel_reward=50,
            xp_reward=0, recommended_level=1,
        )
        self.assertIsNotNone(mid)
        return mid

    def test_daily_assignment_enforces_concurrent_limit(self):
        limit = GAME_CONFIG.mission.max_active_daily_per_character
        ids = [self.create("daily") for _ in range(limit + 1)]
        for mid in ids[:limit]:
            self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1))
        ok, msg = MISSION_SERVICE.assign_mission(ids[limit], [self.cid], gm_id=1)
        self.assertFalse(ok)
        self.assertIn("limit" if "limit" in msg.lower() else "سقف", msg)

    def test_weekly_assignment_enforces_concurrent_limit(self):
        limit = GAME_CONFIG.mission.max_active_weekly_per_character
        ids = [self.create("weekly") for _ in range(limit + 1)]
        for mid in ids[:limit]:
            self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1))
        ok, msg = MISSION_SERVICE.assign_mission(ids[limit], [self.cid], gm_id=1)
        self.assertFalse(ok)

    def test_assign_rejects_expired_mission(self):
        mid = self.create("weekly")
        from database.database import DB
        DB.execute("UPDATE missions SET ends_at = ? WHERE id = ?",
                   (datetime(2000, 1, 1).isoformat(), mid))
        ok, msg = MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1)
        self.assertFalse(ok)
        self.assertIn("منقضی", msg)


class ExpiryTest(unittest.TestCase):
    def setUp(self):
        from database.database import DB
        # Other tests in this module leave missions behind in the shared DB;
        # neutralise their deadlines so the sweep only sees what we create.
        DB.execute("UPDATE missions SET ends_at = NULL WHERE ends_at IS NOT NULL")
        seed_users(1)
        self.char = create_test_character("EX_A", "Human", "Thinker")
        self.cid = self.char.id
        self.future = datetime.utcnow() + timedelta(minutes=30)
        self.past = datetime.utcnow() - timedelta(minutes=30)

    def create(self, ends_at):
        mid = MISSION_SERVICE.create_mission(
            name="Expire", description="d", difficulty=MissionDifficulty.D,
            mission_type="main", gm_id=1, xel_reward=50, xp_reward=0,
            recommended_level=1, ends_at=ends_at,
        )
        self.assertIsNotNone(mid)
        return mid

    def test_available_mission_past_deadline_archived(self):
        mid = self.create(self.past)
        self.assertEqual(MISSION_SERVICE.expire_missions(now=datetime.utcnow()), 1)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.ARCHIVED)

    def test_active_mission_past_deadline_auto_fails(self):
        mid = self.create(self.future)
        self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1))
        from database.database import DB
        DB.execute("UPDATE missions SET ends_at = ? WHERE id = ?",
                   (self.past.isoformat(), mid))
        self.assertEqual(MISSION_SERVICE.expire_missions(now=datetime.utcnow()), 1)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.FAILED)
        rows = MISSION_SERVICE.get_participants(mid)
        self.assertEqual(rows[0].status, ParticipantStatus.FAILED)

    def test_fresh_missions_and_second_sweep_are_noops(self):
        mid = self.create(self.future)
        self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1))
        self.assertEqual(MISSION_SERVICE.expire_missions(now=datetime.utcnow() - timedelta(hours=1)), 0)
        self.assertEqual(MISSION_SERVICE.expire_missions(now=datetime.utcnow() - timedelta(hours=1)), 0)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.ACTIVE)

    def test_daily_and_weekly_get_default_deadlines(self):
        daily = MISSION_SERVICE.create_mission(
            name="D", description="d", difficulty=MissionDifficulty.D,
            mission_type="daily", gm_id=1, xel_reward=10, xp_reward=0, recommended_level=1,
        )
        self.assertIsNotNone(daily)
        self.assertIsNotNone(MISSION_SERVICE.get_mission(daily).ends_at,
                             "daily missions should get a default deadline")
        main = self.create(None)
        self.assertIsNone(MISSION_SERVICE.get_mission(main).ends_at,
                          "main missions have no auto-expiry")


class LeaveMissionTest(unittest.TestCase):
    def setUp(self):
        seed_users(1)
        self.c1 = create_test_character("LV_A", "Human", "Thinker")
        self.c2 = create_test_character("LV_B", "Human", "Thinker")

    def create_and_assign(self, participants, min_participants=1):
        mid = MISSION_SERVICE.create_mission(
            name="Leave", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=1, xel_reward=50, xp_reward=0,
            recommended_level=1, min_participants=min_participants,
        )
        self.assertIsNotNone(mid)
        ok, msg = MISSION_SERVICE.assign_mission(
            mid, [p.id for p in participants], gm_id=1)
        self.assertTrue(ok, msg)
        return mid

    def test_leave_keeps_mission_when_enough_remain(self):
        mid = self.create_and_assign([self.c1, self.c2], min_participants=1)
        ok, msg = MISSION_SERVICE.leave_mission(mid, self.c1.id)
        self.assertTrue(ok, msg)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.ACTIVE)
        statuses = {p.character_id: p.status for p in MISSION_SERVICE.get_participants(mid)}
        self.assertEqual(statuses[self.c1.id], ParticipantStatus.LEFT)
        self.assertEqual(statuses[self.c2.id], ParticipantStatus.ACTIVE)

    def test_leave_below_minimum_auto_fails(self):
        mid = self.create_and_assign([self.c1, self.c2], min_participants=2)
        ok, _ = MISSION_SERVICE.leave_mission(mid, self.c1.id)
        self.assertTrue(ok)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.FAILED)
        statuses = {p.character_id: p.status for p in MISSION_SERVICE.get_participants(mid)}
        self.assertEqual(statuses[self.c1.id], ParticipantStatus.LEFT)
        self.assertEqual(statuses[self.c2.id], ParticipantStatus.FAILED)

    def test_leave_when_not_participant_rejected(self):
        mid = self.create_and_assign([self.c1])
        ok, _ = MISSION_SERVICE.leave_mission(mid, self.c2.id)
        self.assertFalse(ok)

    def test_cannot_leave_after_completion(self):
        mid = self.create_and_assign([self.c1])
        MISSION_SERVICE.complete_mission(mid, 1)
        ok, _ = MISSION_SERVICE.leave_mission(mid, self.c1.id)
        self.assertFalse(ok)


class KillWiringTest(unittest.TestCase):
    def setUp(self):
        seed_users(1)
        self.char = create_test_character("KW_A", "Human", "Warrior")
        self.cid = self.char.id

    def make_hunt(self, enemy=None, required=1, auto_complete=True):
        mid = MISSION_SERVICE.create_mission(
            name="Hunt", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=1, xel_reward=200, xp_reward=0,
            recommended_level=1, auto_complete=auto_complete,
        )
        self.assertIsNotNone(mid)
        self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1))
        target = {"enemy": enemy} if enemy is not None else {}
        oid = MISSION_SERVICE.add_objective(mid, "Kill", "kill", target, required, 0)
        self.assertIsNotNone(oid)
        return mid

    def test_register_kill_matches_enemy_key_only(self):
        mid = self.make_hunt(enemy="wolf", required=3)
        balance_before = ECONOMY_SERVICE.get_balance(self.cid)
        self.assertEqual(MISSION_SERVICE.register_kill(self.cid, "enemy", "boar"), 0)
        self.assertEqual(MISSION_SERVICE.register_kill(self.cid, "enemy", "wolf"), 1)
        self.assertEqual(MISSION_SERVICE.register_kill(self.cid, "enemy", "wolf"), 1)
        self.assertEqual(MISSION_SERVICE.register_kill(self.cid, "enemy", "wolf"), 1)
        self.assertEqual(MISSION_SERVICE.register_kill(self.cid, "enemy", "wolf"), 0,
                         "completed objective should not advance again")
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.cid), balance_before + 200)

    def test_register_kill_with_no_enemy_matches_any(self):
        mid = self.make_hunt(enemy=None, required=1)
        self.assertTrue(MISSION_SERVICE.register_kill(self.cid, "enemy", "wolf"))
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED)

    def test_combat_defeat_feeds_kill_objective(self):
        seed_users(7, 8)
        foe = create_test_character("KW_F", "Human", "Warrior")
        mid = self.make_hunt(enemy=None, required=1)

        from services.combat_service import (
            COMBAT_SERVICE, CombatSessionType, CombatAction, ActionType,
        )

        init = mock.patch.object(
            COMBAT_SERVICE, "_calculate_initiative",
            side_effect=lambda char: 999 if char.id == self.cid else 1,
        )
        init.start()
        self.addCleanup(init.stop)

        sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL, initiator_id=7,
            participants=[
                {"character_id": self.cid, "team_id": 1},
                {"character_id": foe.id, "team_id": 2},
            ],
        )
        self.assertTrue(COMBAT_SERVICE.start_session(sid, 7))
        from database.database import DB
        DB.execute("UPDATE combat_participants SET current_hp = 1 "
                   "WHERE session_id = ? AND character_id = ?", (sid, foe.id))

        with mock.patch("services.combat.engine.random.randint", return_value=100):
            res = COMBAT_SERVICE.process_action(
                sid, self.cid,
                CombatAction(actor_id=self.cid, target_id=foe.id, action_type=ActionType.LIGHT_ATTACK),
            )
        self.assertTrue(res.get("success"), res)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED,
                         "killing a foe in combat should complete the kill objective")


if __name__ == "__main__":
    unittest.main()