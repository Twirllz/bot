"""Mission lifecycle tests: create → assign → objective progress → complete,
plus mission_code monotonicity after deletes and enum importability (the
MissionStatus attribute bug that crashed the missions menu)."""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character, reset_accounts

setup_isolated_db("missions")

from services.mission_service import (  # noqa: E402
    MISSION_SERVICE, MissionStatus, MissionDifficulty,
)
from services.economy_service import ECONOMY_SERVICE  # noqa: E402
from database.database import DB  # noqa: E402


class MissionFlowTest(unittest.TestCase):
    def setUp(self):
        seed_users(1)
        self.char = create_test_character("MisA", "Human", "Thinker")
        self.cid = self.char.id

    def create_mission(self, name="Kill Wolves"):
        mid = MISSION_SERVICE.create_mission(
            name=name,
            description="Kill 3 wolves",
            difficulty=MissionDifficulty.D,
            mission_type="combat",
            gm_id=1,
            xel_reward=100,
            xp_reward=50,
            recommended_level=1,
        )
        self.assertIsNotNone(mid)
        return mid

    def assign(self, mission_id):
        ok, msg = MISSION_SERVICE.assign_mission(mission_id, [self.cid], gm_id=1)
        self.assertTrue(ok, msg)
        oid = MISSION_SERVICE.add_objective(
            mission_id, "Kill wolves", "kill", {"enemy": "wolf"}, 3, 0
        )
        self.assertIsNotNone(oid)
        return oid

    def test_full_flow_completes_and_rewards(self):
        mid = self.create_mission()
        oid = self.assign(mid)
        balance_before = ECONOMY_SERVICE.get_balance(self.cid)

        for _ in range(3):
            ok = MISSION_SERVICE.update_objective_progress(mid, oid, self.cid, 1)
            self.assertTrue(ok)

        mission = MISSION_SERVICE.get_mission(mid)
        self.assertEqual(mission.status, MissionStatus.PENDING_REVIEW,
                         "objective completion should require GM approval")

        ok, msg = MISSION_SERVICE.complete_mission(mid, 1)
        self.assertTrue(ok, msg)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.cid), balance_before + 100)

    def test_progress_clamps_and_then_completes(self):
        mid = self.create_mission()
        oid = self.assign(mid)
        for _ in range(5):
            MISSION_SERVICE.update_objective_progress(mid, oid, self.cid, 1)
        mission = MISSION_SERVICE.get_mission(mid)
        self.assertEqual(mission.status, MissionStatus.PENDING_REVIEW)
        ok, msg = MISSION_SERVICE.complete_mission(mid, 1)
        self.assertTrue(ok, msg)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED)

    def test_mission_code_does_not_collide_after_deletion(self):
        current_max = DB.fetchone(
            "SELECT MAX(CAST(SUBSTR(mission_code, 5) AS INTEGER)) as m FROM missions"
        )["m"] or 0

        decoy_ids = []
        for _ in range(3):
            decoy_ids.append(self.create_mission(name="Decoy"))

        DB.execute("DELETE FROM missions WHERE id IN (?, ?)", (decoy_ids[0], decoy_ids[2]))

        mid = self.create_mission("Coda")
        code = int(MISSION_SERVICE.get_mission(mid).mission_code[4:])
        self.assertEqual(code, current_max + 3)

    def test_mission_status_enum_accessible_from_service_module(self):
        self.assertEqual(MissionStatus.AVAILABLE.value, "available")
        self.assertEqual(MissionStatus.ACTIVE.value, "active")

    def test_list_missions_filters_by_status(self):
        mid = self.create_mission()
        available = MISSION_SERVICE.list_missions(status=MissionStatus.AVAILABLE)
        self.assertTrue(any(m.id == mid for m in available))
        completed_ids = [m.id for m in MISSION_SERVICE.list_missions(status=MissionStatus.COMPLETED)]
        self.assertNotIn(mid, completed_ids)


class MissionMultiParticipantRewardTest(unittest.TestCase):
    """Phase 3 / M5.4: XEL reward must reach every participant independently
    (per-character reference_id prevents idempotency collision)."""

    def setUp(self):
        seed_users(1)
        self.c1 = create_test_character("MP_A", "Human", "Thinker")
        self.c2 = create_test_character("MP_B", "Human", "Thinker")

    def create_mission(self, name="Co-op"):
        mid = MISSION_SERVICE.create_mission(
            name=name,
            description="Team hunt",
            difficulty=MissionDifficulty.D,
            mission_type="combat",
            gm_id=1,
            xel_reward=200,
            xp_reward=0,
            recommended_level=1,
        )
        return mid

    def test_both_participants_receive_reward(self):
        mid = self.create_mission()
        ok, msg = MISSION_SERVICE.assign_mission(mid, [self.c1.id, self.c2.id], gm_id=1)
        self.assertTrue(ok, msg)
        oid = MISSION_SERVICE.add_objective(
            mid, "Defeat boss", "kill", {"enemy": "boss"}, 3, 0
        )
        self.assertIsNotNone(oid)
        reset_accounts(self.c1.id, self.c2.id)

        # default rule ("all"): BOTH participants must finish their own copy
        # of the objective before the mission is eligible for review
        for cid in (self.c1.id, self.c2.id):
            for _ in range(3):
                MISSION_SERVICE.update_objective_progress(mid, oid, cid, 1)

        mission = MISSION_SERVICE.get_mission(mid)
        self.assertEqual(mission.status, MissionStatus.PENDING_REVIEW)
        ok, msg = MISSION_SERVICE.complete_mission(mid, 1)
        self.assertTrue(ok, msg)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 200)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c2.id), 200)


if __name__ == "__main__":
    unittest.main()