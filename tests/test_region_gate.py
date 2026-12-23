"""Region hub + boss gating tests (World/Nexus phase).

Covers:
  1. REGION_CATALOG auto-seeding into `regions` on first access
  2. order-0 region always accessible
  3. Gating boss chain (prev region boss must be defeated to unlock)
  4. Locked regions report inaccessible (service + materialized column)
  5. create_boss_fight refuses locked-region bosses with a Persian reason
  6. Unknown regions / bosses unbound to regions stay fightable
  7. Defeating the gating boss unlocks the next region live
  8. Chain is transitive (two-gate progression)
  9. Unlock is permanent across boss respawn
 10. list_regions ordering + accessibility flags
 11. Boss board (status text + keyboard data) reflects locks
 12. Regions / Nexus status texts render
"""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("region_gate")

from config.game_config import REGION_CATALOG  # noqa: E402
from database.database import DB  # noqa: E402
from services.region_service import REGION_SERVICE  # noqa: E402
from services.boss_service import BOSS_SERVICE  # noqa: E402

OWNER_TID = 1


class _RegionTestBase(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID)
        self.hero = create_test_character("Hero", "Human", "Warrior")
        DB.execute("DELETE FROM boss_participants")
        DB.execute("DELETE FROM boss_contributions")
        DB.execute("DELETE FROM boss_loot_grants")
        DB.execute("DELETE FROM bosses")
        DB.execute("DELETE FROM combat_events")
        DB.execute("DELETE FROM combat_rounds")
        DB.execute("DELETE FROM combat_rewards")
        DB.execute("DELETE FROM combat_logs")
        DB.execute("DELETE FROM combat_status_effects")
        DB.execute("DELETE FROM combat_participants")
        DB.execute("DELETE FROM combat_sessions")
        DB.execute("DELETE FROM mission_participant_objectives")
        DB.execute("DELETE FROM mission_contributions")
        DB.execute("DELETE FROM mission_cycle_completions")
        DB.execute("DELETE FROM mission_objectives")
        DB.execute("DELETE FROM mission_participants")
        DB.execute("DELETE FROM mission_rewards")
        DB.execute("DELETE FROM missions")
        DB.execute("DELETE FROM nexarians")
        DB.execute("DELETE FROM rifts")
        DB.execute("DELETE FROM world_events")
        DB.execute("DELETE FROM regions")


def _defeat(boss_key: str):
    """GM defeat: increments kill_count (the gate reads it), no rewards."""
    ok, _msg = BOSS_SERVICE.force_kill(boss_key, OWNER_TID)
    return ok


def _region_flag(region_key: str) -> int:
    row = DB.fetchone("SELECT is_accessible FROM regions WHERE id = ?", (region_key,))
    return row["is_accessible"] if row else None


class RegionGateTest(_RegionTestBase):
    def test_01_catalog_seeds_regions_on_first_access(self):
        row = REGION_SERVICE.get_region("nexus_outskirts")
        self.assertIsNotNone(row)
        self.assertEqual(row["id"], "nexus_outskirts")
        rows = DB.fetchall("SELECT * FROM regions ORDER BY id")
        self.assertEqual(sorted(r["id"] for r in rows), ["nexus_outskirts"])
        regions = REGION_SERVICE.list_regions()
        self.assertEqual(sorted(r["id"] for r in regions), sorted(REGION_CATALOG.keys()))
        rows = DB.fetchall("SELECT * FROM regions ORDER BY id")
        self.assertEqual(sorted(r["id"] for r in rows), sorted(REGION_CATALOG.keys()))

    def test_02_first_region_always_accessible(self):
        self.assertTrue(REGION_SERVICE.is_region_accessible("nexus_outskirts"))
        self.assertEqual(_region_flag("nexus_outskirts"), 1)

    def test_03_gating_boss_key_chain(self):
        self.assertIsNone(REGION_SERVICE.gating_boss_key("nexus_outskirts"))
        self.assertEqual(REGION_SERVICE.gating_boss_key("storm_court"), "grumble_elite")
        self.assertEqual(REGION_SERVICE.gating_boss_key("corrupted_depths"), "storm_warden")

    def test_04_locked_regions_report_inaccessible(self):
        self.assertFalse(REGION_SERVICE.is_region_accessible("storm_court"))
        self.assertFalse(REGION_SERVICE.is_region_accessible("corrupted_depths"))
        self.assertEqual(_region_flag("storm_court"), 0)
        self.assertEqual(_region_flag("corrupted_depths"), 0)

    def test_05_locked_boss_fight_refused(self):
        for boss_key in ("storm_warden", "ancient_corruptor"):
            session_id, msg = BOSS_SERVICE.create_boss_fight(
                [self.hero.id], boss_key, initiator_id=OWNER_TID
            )
            self.assertIsNone(session_id)
            self.assertIn("قفل", msg)

    def test_06_unknown_region_and_unbound_boss(self):
        self.assertIsNone(REGION_SERVICE.get_region("nowhere"))
        self.assertFalse(REGION_SERVICE.is_region_accessible("nowhere"))
        ok, msg = REGION_SERVICE.can_fight_boss("not_a_bound_boss")
        self.assertTrue(ok)
        self.assertEqual(msg, "")

    def test_07_defeating_gating_boss_unlocks_next_region(self):
        self.assertFalse(REGION_SERVICE.is_region_accessible("storm_court"))
        self.assertTrue(_defeat("grumble_elite"))
        self.assertTrue(REGION_SERVICE.is_region_accessible("storm_court"))
        self.assertEqual(_region_flag("storm_court"), 1)
        ok, msg = REGION_SERVICE.can_fight_boss("storm_warden")
        self.assertTrue(ok)
        self.assertEqual(msg, "")
        session_id, err = BOSS_SERVICE.create_boss_fight(
            [self.hero.id], "storm_warden", initiator_id=OWNER_TID
        )
        self.assertIsNotNone(session_id)
        self.assertEqual(err, "")

    def test_08_chain_is_transitive_two_gates(self):
        self.assertTrue(_defeat("grumble_elite"))
        self.assertTrue(REGION_SERVICE.is_region_accessible("storm_court"))
        self.assertFalse(REGION_SERVICE.is_region_accessible("corrupted_depths"))
        self.assertTrue(_defeat("storm_warden"))
        self.assertTrue(REGION_SERVICE.is_region_accessible("corrupted_depths"))
        ok, msg = REGION_SERVICE.can_fight_boss("ancient_corruptor")
        self.assertTrue(ok)
        self.assertEqual(msg, "")

    def test_09_unlock_is_permanent_across_respawn(self):
        self.assertTrue(_defeat("grumble_elite"))
        ok, _msg = BOSS_SERVICE.spawn("grumble_elite", OWNER_TID)
        self.assertTrue(ok)
        self.assertTrue(REGION_SERVICE.is_region_accessible("storm_court"))
        ok, msg = REGION_SERVICE.can_fight_boss("grumble_elite")
        self.assertTrue(ok)
        self.assertEqual(msg, "")

    def test_10_list_regions_order_and_flags(self):
        regions = REGION_SERVICE.list_regions()
        self.assertEqual([r["order"] for r in regions], [0, 1, 2])
        self.assertEqual([r["id"] for r in regions], [
            "nexus_outskirts", "storm_court", "corrupted_depths",
        ])
        self.assertEqual([bool(r["is_accessible"]) for r in regions], [True, False, False])
        self.assertTrue(_defeat("grumble_elite"))
        regions = REGION_SERVICE.list_regions()
        self.assertEqual([bool(r["is_accessible"]) for r in regions], [True, True, False])

    def test_11_boss_board_reflects_locks(self):
        by_key = {r["boss_key"]: r for r in BOSS_SERVICE.list_bosses()}
        self.assertFalse(by_key["grumble_elite"]["region_locked"])
        self.assertTrue(by_key["storm_warden"]["region_locked"])
        self.assertTrue(by_key["ancient_corruptor"]["region_locked"])
        self.assertIn("🔒", BOSS_SERVICE.get_bosses_status_text())
        self.assertTrue(_defeat("grumble_elite"))
        by_key = {r["boss_key"]: r for r in BOSS_SERVICE.list_bosses()}
        self.assertFalse(by_key["storm_warden"]["region_locked"])
        self.assertTrue(by_key["ancient_corruptor"]["region_locked"])

    def test_12_status_texts_render(self):
        regions_text = REGION_SERVICE.get_regions_status_text()
        nexus_text = REGION_SERVICE.get_nexus_status_text()
        self.assertIn("حومه‌ی نکسوس", regions_text)
        self.assertIn("دادگاه طوفان", regions_text)
        self.assertIn("🔒", regions_text)
        self.assertIn("مقاومت نکسوس", nexus_text)


if __name__ == "__main__":
    unittest.main()