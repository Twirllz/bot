"""Mission 2.0 architectural regression tests (M2.10).

Covers the ten items raised against Mission 2.0 v1:

1. kill wiring uses a real defeated-entity key (entity_type/entity_key)
2. per-participant objective progress (mission_participant_objectives)
3. configurable completion policy (all | any | threshold)
4. review flow OBJECTIVES_COMPLETE -> PENDING_REVIEW -> GM approve (+auto_complete)
5. atomic / idempotent reward engine with unique per-reward references
6. daily/weekly cycle tracking (cycle_key) with per-cycle completion caps
7. background sweeper (services.scheduler) mission expiry integration
8. objective-type validation (Enum) + target_data rules
9. contribution tracking architecture (mission_contributions)
10. handlers.security stays telegram-free (lazy handlers package)
"""

import asyncio
import sys
import unittest
from datetime import datetime, timedelta

from tests.helpers import setup_isolated_db, seed_users, create_test_character, reset_accounts

setup_isolated_db("missions_v3")

from services.mission_service import (  # noqa: E402
    MISSION_SERVICE, MissionStatus, MissionDifficulty, ParticipantStatus,
    ObjectiveType, CompletionRule,
)
from services.economy_service import ECONOMY_SERVICE  # noqa: E402
from services.inventory_service import INVENTORY_SERVICE  # noqa: E402
from services.character_service import CHARACTER_SERVICE  # noqa: E402
from config.game_config import GAME_CONFIG  # noqa: E402
from database.database import DB  # noqa: E402


class M2KillEntityTest(unittest.TestCase):
    def setUp(self):
        seed_users(1)
        self.char = create_test_character("K3_A", "Human", "Warrior")
        self.cid = self.char.id

    def make_hunt(self, enemy=None, required=1, auto_complete=True, rule="all"):
        mid = MISSION_SERVICE.create_mission(
            name="Hunt3", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=1, xel_reward=0, xp_reward=0,
            recommended_level=1, auto_complete=auto_complete, completion_rule=rule,
        )
        self.assertIsNotNone(mid)
        self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1))
        target = {"enemy": enemy} if enemy is not None else {}
        oid = MISSION_SERVICE.add_objective(mid, "Kill", "kill", target, required, 0)
        self.assertIsNotNone(oid)
        return mid

    def test_kill_requires_entity_key_match(self):
        mid = self.make_hunt(enemy="wolf", required=1)
        self.assertEqual(MISSION_SERVICE.register_kill(self.cid, "enemy", "boar"), 0)
        self.assertEqual(MISSION_SERVICE.register_kill(self.cid, "enemy", "wolf"), 1)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED)

    def test_kill_with_no_enemy_matches_any_entity(self):
        mid = self.make_hunt(enemy=None, required=1)
        self.assertEqual(MISSION_SERVICE.register_kill(self.cid, "npc", "bandit_01"), 1)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED)

    def test_kill_player_tag_matches_player_entity_type(self):
        mid = self.make_hunt(enemy="player", required=1)
        self.assertEqual(MISSION_SERVICE.register_kill(self.cid, "npc", "ghost"), 0)
        self.assertEqual(MISSION_SERVICE.register_kill(self.cid, "player", "25"), 1)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED)

    def test_combat_defeat_passes_structured_entity(self):
        seed_users(7, 8)
        foe = create_test_character("K3_F", "Human", "Warrior")
        # target the defeated character's id as entity key -> proves the combat
        # wiring reports the actual defeated participant, not a hard-coded tag.
        mid = self.make_hunt(enemy=str(foe.id), required=1)

        from unittest import mock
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
        DB.execute("UPDATE combat_participants SET current_hp = 1 "
                   "WHERE session_id = ? AND character_id = ?", (sid, foe.id))

        with mock.patch("services.combat.engine.random.randint", return_value=100):
            res = COMBAT_SERVICE.process_action(
                sid, self.cid,
                CombatAction(actor_id=self.cid, target_id=foe.id, action_type=ActionType.LIGHT_ATTACK),
            )
        self.assertTrue(res.get("success"), res)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED,
                         "combat defeat should advance the structured kill objective")


class M2PerParticipantObjectiveTest(unittest.TestCase):
    """Item 2/3: progress is tracked per character; completion honours the rule."""

    def setUp(self):
        seed_users(1)
        self.c1 = create_test_character("PO_A", "Human", "Thinker")
        self.c2 = create_test_character("PO_B", "Human", "Thinker")

    def make(self, rule="all", auto_complete=False):
        mid = MISSION_SERVICE.create_mission(
            name="Po", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=1, xel_reward=0, xp_reward=0,
            recommended_level=1, completion_rule=rule, auto_complete=auto_complete,
        )
        self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.c1.id, self.c2.id], gm_id=1))
        oid = MISSION_SERVICE.add_objective(mid, "Kill wolves", "kill", {"enemy": "wolf"}, 3, 0)
        self.assertIsNotNone(oid)
        return mid, oid

    def test_progress_is_personal(self):
        mid, oid = self.make()
        MISSION_SERVICE.update_objective_progress(mid, oid, self.c1.id, 2)

        po1 = {p.objective_id: p for p in MISSION_SERVICE.get_participant_objectives(mid, self.c1.id)}
        po2 = {p.objective_id: p for p in MISSION_SERVICE.get_participant_objectives(mid, self.c2.id)}
        self.assertEqual(po1[oid].current_count, 2)
        self.assertFalse(po1[oid].is_completed)
        self.assertEqual(po2[oid].current_count, 0, "c2 must not inherit c1's progress")
        self.assertFalse(po2[oid].is_completed)
        # mission must still be active under the "all" rule
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.ACTIVE)

        MISSION_SERVICE.update_objective_progress(mid, oid, self.c2.id, 1)
        self.assertEqual(
            MISSION_SERVICE.get_participant_objectives(mid, self.c2.id)[0].current_count, 1)

    def test_all_rule_requires_every_participant(self):
        mid, oid = self.make(rule="all")
        for _ in range(3):
            MISSION_SERVICE.update_objective_progress(mid, oid, self.c1.id, 1)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.ACTIVE,
                         "one finished participant is not enough under rule=all")
        for _ in range(3):
            MISSION_SERVICE.update_objective_progress(mid, oid, self.c2.id, 1)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.PENDING_REVIEW)

    def test_any_rule_completes_on_first_ready(self):
        mid, oid = self.make(rule="any", auto_complete=True)
        for _ in range(3):
            MISSION_SERVICE.update_objective_progress(mid, oid, self.c1.id, 1)
        mission = MISSION_SERVICE.get_mission(mid)
        self.assertEqual(mission.status, MissionStatus.COMPLETED,
                         "any rule completes when the first participant finishes")
        statuses = {p.character_id: p.status for p in MISSION_SERVICE.get_participants(mid)}
        self.assertEqual(statuses[self.c1.id], ParticipantStatus.COMPLETED)

    def test_threshold_rule_uses_min_participants(self):
        mid, oid = self.make(rule="threshold")
        # raise the bar so a single finished participant is not enough
        DB.execute("UPDATE missions SET min_participants = 2 WHERE id = ?", (mid,))
        for _ in range(3):
            MISSION_SERVICE.update_objective_progress(mid, oid, self.c1.id, 1)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.ACTIVE,
                         "threshold(2) not satisfied with just one finished participant")
        for _ in range(3):
            MISSION_SERVICE.update_objective_progress(mid, oid, self.c2.id, 1)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.PENDING_REVIEW)


class M2ReviewFlowTest(unittest.TestCase):
    """Item 4: OBJECTIVES_COMPLETE -> PENDING_REVIEW -> GM approve (or auto)."""

    def setUp(self):
        seed_users(1, 2)
        self.cid = create_test_character("RV_A", "Human", "Thinker").id

    def make(self, auto_complete=False):
        mid = MISSION_SERVICE.create_mission(
            name="Rv", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=1, xel_reward=100, xp_reward=0,
            recommended_level=1, auto_complete=auto_complete,
        )
        self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1))
        oid = MISSION_SERVICE.add_objective(mid, "Hunt", "kill", {}, 1, 0)
        return mid, oid

    def test_objectives_then_review_then_approve(self):
        mid, oid = self.make()
        MISSION_SERVICE.update_objective_progress(mid, oid, self.cid, 1)
        mission = MISSION_SERVICE.get_mission(mid)
        self.assertEqual(mission.status, MissionStatus.PENDING_REVIEW,
                         "completed objectives with auto_complete=False must wait for a GM")
        # no rewards before approval
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.cid), 1000 + 0)

        # plain player (gm_id=2, no MISSION_REWARD_APPROVE) cannot approve
        ok, _ = MISSION_SERVICE.approve_mission(mid, 2)
        self.assertFalse(ok, "non-staff must not approve rewards")

        balance_before = ECONOMY_SERVICE.get_balance(self.cid)
        ok, msg = MISSION_SERVICE.approve_mission(mid, 1)
        self.assertTrue(ok, msg)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.cid), balance_before + 100)

    def test_auto_complete_distributes_immediately(self):
        mid, oid = self.make(auto_complete=True)
        balance_before = ECONOMY_SERVICE.get_balance(self.cid)
        MISSION_SERVICE.update_objective_progress(mid, oid, self.cid, 1)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.COMPLETED)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.cid), balance_before + 100)

    def test_approve_rejected_for_non_review_mission(self):
        mid, oid = self.make()
        ok, _ = MISSION_SERVICE.approve_mission(mid, 1)
        self.assertFalse(ok, "ACTIVE missions cannot be approved directly")


class M2RewardEngineTest(unittest.TestCase):
    """Item 5: atomic, idempotent, per-reward referenced grants."""

    def setUp(self):
        seed_users(1)
        self.cid = create_test_character("RW_A", "Human", "Thinker").id

    def make(self):
        mid = MISSION_SERVICE.create_mission(
            name="Rw", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=1, xel_reward=500, xp_reward=50,
            stat_points_reward=1, skill_points_reward=1,
            item_rewards=[{"item_id": "healing_potion_small", "quantity": 2}],
            recommended_level=1,
        )
        self.assertIsNotNone(mid)
        self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1))
        return mid

    def test_single_grant_records_ledger_rows(self):
        mid = self.make()
        self.assertTrue(MISSION_SERVICE.complete_mission(mid, 1))

        rewards = DB.fetchall(
            "SELECT reward_type, amount, reward_ref FROM mission_rewards WHERE mission_id = ?",
            (mid,))
        by_type = {r["reward_type"]: r for r in rewards}
        self.assertIn("xel", by_type)
        self.assertIn("xp", by_type)
        self.assertIn("stat_points", by_type)
        self.assertIn("skill_points", by_type)
        self.assertIn("item:healing_potion_small", by_type)
        self.assertEqual(by_type["item:healing_potion_small"]["amount"], 2)
        refs = [r["reward_ref"] for r in rewards]
        self.assertEqual(len(refs), len(set(refs)), "reward_ref must be unique per grant")

        char = CHARACTER_SERVICE.get_character(self.cid)
        self.assertEqual(char.xp, 50)
        self.assertEqual(char.unallocated_stat_points, 1)
        self.assertEqual(char.unallocated_skill_points, 1)
        qty = sum(i.quantity for i in INVENTORY_SERVICE.get_inventory(self.cid)
                  if i.item_id == "healing_potion_small")
        self.assertEqual(qty, 2)
        balance = ECONOMY_SERVICE.get_balance(self.cid)
        self.assertEqual(balance, 1000 + 500)

    def test_second_complete_is_rejected_no_double_pay(self):
        mid = self.make()
        self.assertTrue(MISSION_SERVICE.complete_mission(mid, 1))
        ok, _ = MISSION_SERVICE.complete_mission(mid, 1)
        self.assertFalse(ok, "second complete must be rejected")
        self.assertEqual(CHARACTER_SERVICE.get_character(self.cid).xp, 50)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.cid), 1500)


class M2CycleTrackingTest(unittest.TestCase):
    """Item 6: real daily/weekly cycles with per-cycle completion caps."""

    def setUp(self):
        seed_users(1)
        self.cid = create_test_character("CY_A", "Human", "Thinker").id

    def create_daily(self):
        return MISSION_SERVICE.create_mission(
            name="CyD", description="d", difficulty=MissionDifficulty.D,
            mission_type="daily", gm_id=1, xel_reward=10, xp_reward=0, recommended_level=1,
        )

    def test_completion_records_cycle_row(self):
        mid = self.create_daily()
        self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1))
        self.assertTrue(MISSION_SERVICE.complete_mission(mid, 1))

        key = datetime.utcnow().strftime("%Y-%m-%d")
        row = DB.fetchone(
            "SELECT * FROM mission_cycle_completions WHERE character_id = ? AND mission_type = ?",
            (self.cid, "daily"))
        self.assertIsNotNone(row)
        self.assertEqual(row["cycle_key"], key)
        self.assertEqual(row["mission_id"], mid)

    def test_per_cycle_cap_blocks_assignment(self):
        cap = GAME_CONFIG.mission.daily_completions_per_cycle
        today = datetime.utcnow().strftime("%Y-%m-%d")
        for i in range(cap):
            DB.execute(
                "INSERT INTO mission_cycle_completions (character_id, mission_type, mission_id, cycle_key) "
                "VALUES (?, 'daily', ?, ?)",
                (self.cid, 9000 + i, today))

        fresh = self.create_daily()
        ok, msg = MISSION_SERVICE.assign_mission(fresh, [self.cid], gm_id=1)
        self.assertFalse(ok)
        self.assertIn("چرخه", msg)

    def test_cycle_key_rolls(self):
        # completion under a previous cycle_key must not count against today
        yesterday = (datetime.utcnow() - timedelta(days=1)).strftime("%Y-%m-%d")
        cap = GAME_CONFIG.mission.daily_completions_per_cycle
        for i in range(cap):
            DB.execute(
                "INSERT INTO mission_cycle_completions (character_id, mission_type, mission_id, cycle_key) "
                "VALUES (?, 'daily', ?, ?)",
                (self.cid, 7000 + i, yesterday))

        mid = self.create_daily()
        ok, msg = MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1)
        self.assertTrue(ok, msg)


class M2SchedulerTest(unittest.TestCase):
    """Item 7: services.scheduler sweeper exists, is telegram-free, and the
    review-stage missions are swept to FAILED after their deadline."""

    def setUp(self):
        seed_users(1)
        self.cid = create_test_character("SC_A", "Human", "Thinker").id

    def test_scheduler_imports_without_telegram(self):
        # guard: importing the scheduler must not drag in the telegram SDK
        self.assertNotIn("telegram", sys.modules)
        import handlers.security  # noqa: F401
        import services.scheduler  # noqa: F401
        self.assertNotIn("telegram", sys.modules,
                         "importing handlers.security + scheduler must stay telegram-free")

    def test_sweeper_run_loop_stops_cleanly(self):
        import services.scheduler as scheduler

        async def go():
            stop = asyncio.Event()
            stop.set()
            await scheduler.run_sweepers(stop, interval_seconds=3600)

        asyncio.run(go())

    def test_review_mission_expires_to_failed(self):
        mid = MISSION_SERVICE.create_mission(
            name="Sc", description="d", difficulty=MissionDifficulty.D,
            mission_type="main", gm_id=1, xel_reward=0, xp_reward=0,
            recommended_level=1, ends_at=datetime.utcnow() + timedelta(minutes=30),
        )
        self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1))
        oid = MISSION_SERVICE.add_objective(mid, "Hunt", "kill", {}, 1, 0)
        MISSION_SERVICE.update_objective_progress(mid, oid, self.cid, 1)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.PENDING_REVIEW)

        DB.execute("UPDATE missions SET ends_at = ? WHERE id = ?",
                   ((datetime.utcnow() - timedelta(minutes=5)).isoformat(), mid))
        self.assertEqual(MISSION_SERVICE.expire_missions(), 1)
        self.assertEqual(MISSION_SERVICE.get_mission(mid).status, MissionStatus.FAILED)


class M2ObjectiveValidationTest(unittest.TestCase):
    """Item 8: objective types + target_data validation."""

    def setUp(self):
        seed_users(1)
        self.cid = create_test_character("OV_A", "Human", "Thinker").id

    def test_enum_values(self):
        values = {t.value for t in ObjectiveType}
        for expected in ("kill", "collect", "deliver", "explore", "interact", "survive",
                         "reach_location", "use_skill", "complete_combat", "defeat_boss",
                         "escort", "patrol"):
            self.assertIn(expected, values)
        self.assertIn(CompletionRule.ALL.value, "all")
        self.assertEqual(CompletionRule.ANY.value, "any")
        self.assertEqual(CompletionRule.THRESHOLD.value, "threshold")

    def _make_mission(self):
        mid = MISSION_SERVICE.create_mission(
            name="Ov", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=1, xel_reward=0, xp_reward=0, recommended_level=1,
        )
        return mid

    def test_unknown_objective_type_rejected(self):
        mid = self._make_mission()
        self.assertIsNone(MISSION_SERVICE.add_objective(mid, "bad", "teleport", {}, 1, 0))
        self.assertIsNone(MISSION_SERVICE.add_objective(mid, "bad", "nonsense", {}, 1, 0))

    def test_required_target_keys_enforced(self):
        mid = self._make_mission()
        self.assertIsNone(MISSION_SERVICE.add_objective(mid, "c", "collect", {}, 1, 0),
                          "collect requires item_id")
        self.assertIsNotNone(MISSION_SERVICE.add_objective(mid, "c", "collect", {"item_id": "ore"}, 1, 0))
        self.assertIsNone(MISSION_SERVICE.add_objective(mid, "d", "deliver", {"item_id": "ore"}, 1, 0),
                          "deliver requires a target")
        self.assertIsNotNone(MISSION_SERVICE.add_objective(
            mid, "d", "deliver", {"item_id": "ore", "target": "village"}, 1, 0))
        self.assertIsNone(MISSION_SERVICE.add_objective(mid, "e", "explore", {}, 1, 0))
        self.assertIsNotNone(MISSION_SERVICE.add_objective(mid, "e", "explore", {"location": "north"}, 1, 0))
        self.assertIsNone(MISSION_SERVICE.add_objective(mid, "s", "use_skill", {}, 1, 0))
        self.assertIsNotNone(MISSION_SERVICE.add_objective(mid, "s", "use_skill", {"skill_id": "analyze"}, 1, 0))
        self.assertIsNone(MISSION_SERVICE.add_objective(mid, "r", "reach_location", {}, 1, 0))

    def test_invalid_completion_rule_rejected(self):
        mid = MISSION_SERVICE.create_mission(
            name="Ov", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=1, xel_reward=0, xp_reward=0,
            recommended_level=1, completion_rule="sometimes",
        )
        self.assertIsNone(mid)


class M2ContributionTest(unittest.TestCase):
    """Item 9: contribution tracking via mission_contributions is open-ended."""

    def setUp(self):
        seed_users(1)
        self.cid = create_test_character("CO_A", "Human", "Thinker").id

    def test_objective_updates_record_contributions(self):
        mid = MISSION_SERVICE.create_mission(
            name="Co", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=1, xel_reward=0, xp_reward=0, recommended_level=1,
        )
        self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1))
        oid = MISSION_SERVICE.add_objective(mid, "Hunt", "kill", {}, 2, 0)
        MISSION_SERVICE.update_objective_progress(mid, oid, self.cid, 1)
        MISSION_SERVICE.update_objective_progress(mid, oid, self.cid, 1)

        rows = MISSION_SERVICE.get_contributions(mid, self.cid)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["source"] == "objective" for r in rows))

        participants = MISSION_SERVICE.get_participants(mid)
        self.assertEqual(participants[0].contribution, 2)

    def test_arbitrary_source_contributions(self):
        mid = MISSION_SERVICE.create_mission(
            name="Co", description="d", difficulty=MissionDifficulty.D,
            mission_type="combat", gm_id=1, xel_reward=0, xp_reward=0, recommended_level=1,
        )
        self.assertTrue(MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1))
        self.assertTrue(MISSION_SERVICE.add_contribution(mid, self.cid, "damage", 350))
        self.assertTrue(MISSION_SERVICE.add_contribution(mid, self.cid, "healing", 40))

        rows = MISSION_SERVICE.get_contributions(mid, self.cid)
        by_source = {r["source"]: r["amount"] for r in rows}
        self.assertEqual(by_source.get("damage"), 350)
        self.assertEqual(by_source.get("healing"), 40)
        self.assertEqual(MISSION_SERVICE.get_participants(mid)[0].contribution, 390)


if __name__ == "__main__":
    unittest.main()