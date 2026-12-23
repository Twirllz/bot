"""Rifts + Nexarians system tests (World/Nexus phase).

Covers:
  1. Rift catalog seeds per region (lazy, correct counts)
  2. Seeding is idempotent (no duplicate rows)
  3. Nexarian spawning produces correct species count
  4. Nexarian spawn blocked on closed rift
  5. Deterministic spawn via seedable RNG
  6. Regional corruption sum (active rifts only)
  7. Corruption drops when rift is closed
  8. Regional nexarian population count
  9. Rift lifecycle: close → seal
 10. Seal rejects already-sealed rift
 11. get_rifts / get_rift queries
 12. Rift and nexarian status text render
"""

import random
import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("rifts")

from config.game_config import RIFT_CATALOG, NEXARIAN_CATALOG  # noqa: E402
from database.database import DB  # noqa: E402
from services.rift_service import RIFT_SERVICE  # noqa: E402

OWNER_TID = 1
OUTSKIRTS = "nexus_outskirts"
STORM = "storm_court"
DEPTHS = "corrupted_depths"


class _RiftTestBase(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID)
        self.hero = create_test_character("Hero", "Human", "Warrior")
        DB.execute("DELETE FROM nexarians")
        DB.execute("DELETE FROM rifts")
        DB.execute("DELETE FROM regions")


def _seeded_rng(seed=42):
    return random.Random(seed)


class RiftsNexariansTest(_RiftTestBase):
    def test_01_catalog_seeds_correct_rift_counts_per_region(self):
        self.assertEqual(len(RIFT_SERVICE.seed_rifts(OUTSKIRTS)), 1)
        self.assertEqual(len(RIFT_SERVICE.seed_rifts(STORM)), 2)
        self.assertEqual(len(RIFT_SERVICE.seed_rifts(DEPTHS)), 3)

    def test_02_seed_is_idempotent(self):
        self.assertEqual(len(RIFT_SERVICE.seed_rifts(STORM)), 2)
        self.assertEqual(len(RIFT_SERVICE.seed_rifts(STORM)), 2)
        rows = DB.fetchall("SELECT * FROM rifts WHERE region_id = ?", (STORM,))
        self.assertEqual(len(rows), 2)

    def test_03_unseeded_region_returns_empty(self):
        self.assertEqual(RIFT_SERVICE.get_rifts(OUTSKIRTS), [])
        self.assertEqual(RIFT_SERVICE.get_rifts("nowhere"), [])

    def test_04_nexarian_spawning_creates_correct_count(self):
        rifts = RIFT_SERVICE.seed_rifts(DEPTHS)
        rift_id = rifts[0]["id"]
        spawned = RIFT_SERVICE.spawn_nexarians(rift_id, count=5, rng=_seeded_rng())
        self.assertEqual(len(spawned), 5)
        for n in spawned:
            self.assertIn("name", n)
            self.assertIn(n["species"], {v["species"] for v in NEXARIAN_CATALOG.values()})

    def test_05_spawn_blocked_on_closed_rift(self):
        rifts = RIFT_SERVICE.seed_rifts(STORM)
        rift_id = rifts[0]["id"]
        RIFT_SERVICE.close_rift(rift_id)
        spawned = RIFT_SERVICE.spawn_nexarians(rift_id, count=3, rng=_seeded_rng())
        self.assertEqual(len(spawned), 0)

    def test_06_deterministic_spawn_with_seed(self):
        rifts = RIFT_SERVICE.seed_rifts(DEPTHS)
        rift_id = rifts[0]["id"]
        batch_a = RIFT_SERVICE.spawn_nexarians(rift_id, count=3, rng=_seeded_rng(100))
        names_a = [n["name"] for n in batch_a]
        species_a = [n["species"] for n in batch_a]
        DB.execute("DELETE FROM nexarians")
        batch_b = RIFT_SERVICE.spawn_nexarians(rift_id, count=3, rng=_seeded_rng(100))
        names_b = [n["name"] for n in batch_b]
        species_b = [n["species"] for n in batch_b]
        self.assertEqual(names_a, names_b)
        self.assertEqual(species_a, species_b)

    def test_07_region_corruption_sum(self):
        self.assertEqual(RIFT_SERVICE.region_corruption(DEPTHS), 0)
        RIFT_SERVICE.seed_rifts(DEPTHS)
        expected = sum(
            t["corruption_output"]
            for t in RIFT_CATALOG.values()
            if t["region_key"] == DEPTHS
        )
        self.assertEqual(RIFT_SERVICE.region_corruption(DEPTHS), expected)

    def test_08_corruption_drops_when_rift_closed(self):
        RIFT_SERVICE.seed_rifts(STORM)
        before = RIFT_SERVICE.region_corruption(STORM)
        self.assertGreater(before, 0)
        rifts = RIFT_SERVICE.get_rifts(STORM)
        RIFT_SERVICE.close_rift(rifts[0]["id"])
        after = RIFT_SERVICE.region_corruption(STORM)
        self.assertLess(after, before)

    def test_09_region_nexarian_count(self):
        rifts = RIFT_SERVICE.seed_rifts(DEPTHS)
        self.assertEqual(RIFT_SERVICE.region_nexarian_count(DEPTHS), 0)
        RIFT_SERVICE.spawn_nexarians(rifts[0]["id"], count=2, rng=_seeded_rng())
        RIFT_SERVICE.spawn_nexarians(rifts[1]["id"], count=3, rng=_seeded_rng())
        self.assertEqual(RIFT_SERVICE.region_nexarian_count(DEPTHS), 5)

    def test_10_close_then_seal_lifecycle(self):
        rifts = RIFT_SERVICE.seed_rifts(STORM)
        rift_id = rifts[0]["id"]
        ok, msg = RIFT_SERVICE.close_rift(rift_id)
        self.assertTrue(ok)
        self.assertIn("بسته شد", msg)
        self.assertEqual(RIFT_SERVICE.get_rift(rift_id)["status"], "closed")
        ok, msg = RIFT_SERVICE.seal_rift(rift_id)
        self.assertTrue(ok)
        self.assertIn("مهر شد", msg)
        self.assertEqual(RIFT_SERVICE.get_rift(rift_id)["status"], "sealed")

    def test_11_seal_rejects_already_sealed(self):
        rifts = RIFT_SERVICE.seed_rifts(STORM)
        rift_id = rifts[0]["id"]
        RIFT_SERVICE.seal_rift(rift_id)
        ok, msg = RIFT_SERVICE.seal_rift(rift_id)
        self.assertFalse(ok)
        self.assertIn("مهر", msg)

    def test_12_status_texts_render(self):
        RIFT_SERVICE.seed_rifts(DEPTHS)
        text = RIFT_SERVICE.get_rifts_status_text(DEPTHS)
        self.assertIn("شکاف", text)
        overview = RIFT_SERVICE.get_rift_overview_text()
        self.assertIn("نمای کلی شکاف", overview)
        self.assertIn("ژرفاهای فساد", overview)


if __name__ == "__main__":
    unittest.main()