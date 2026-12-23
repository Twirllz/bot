"""Admin bank/market overview (World Treasury neighbouring phase).

The admin Economy tab shows live market circulation plus every house account
with its balance. The overview is permission-gated on ECONOMY_VIEW_ALL and the
tests are delta-based so shared-process modules don't interfere.
"""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("admin_economy")

from services.bank_service import (  # noqa: E402
    BANK_SERVICE, format_admin_economy_overview,
)
from services.permissions import PERMISSION_SERVICE, Role  # noqa: E402


OWNER_TID = 1
ADMIN_TID = 70002


class AdminEconomyOverviewTest(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID, ADMIN_TID)
        PERMISSION_SERVICE.set_role(ADMIN_TID, Role.ADMIN, assigned_by=OWNER_TID)
        self.hero = create_test_character("AEO1", "Human", "Warrior")

    def _overview(self, viewer=None):
        return BANK_SERVICE.get_admin_economy_overview(viewer_id=viewer or ADMIN_TID)

    def test_permission_gate(self):
        self.assertIsNone(BANK_SERVICE.get_admin_economy_overview(viewer_id=self.hero.telegram_id))

    def test_overview_shape(self):
        overview = self._overview()
        self.assertIsNotNone(overview)
        self.assertIn("market", overview)
        self.assertIn("houses", overview)
        for key in ("total_circulation", "total_held"):
            self.assertIn(key, overview["market"])
        self.assertIsInstance(int(overview["market"]["total_circulation"]), int)

    def test_deposit_moves_circulation(self):
        before = self._overview()
        ok, err, _ = BANK_SERVICE.deposit(
            self.hero.id, 12345, "test deposit", "aeo:dep:1",
            actor_id=OWNER_TID,
        )
        self.assertTrue(ok, err)
        after = self._overview()
        self.assertEqual(
            int(after["market"]["total_circulation"])
            - int(before["market"]["total_circulation"]),
            12345,
        )

    def test_richest_character_tracks_top_account(self):
        other = create_test_character("AEO2", "Human", "Warrior")
        BANK_SERVICE.deposit(other.id, 10 ** 9, "test", "aeo:r:1", actor_id=OWNER_TID)
        overview = self._overview()
        self.assertEqual(overview["market"]["richest_character"], other.name)
        self.assertGreaterEqual(int(overview["market"]["richest_balance"]), 10 ** 9)

    def test_house_appears_in_overview(self):
        ok, err, _ = BANK_SERVICE.register_house(
            "aeo:test_house", ADMIN_TID, "AEO Test House",
        )
        self.assertTrue(ok, err)
        overview = self._overview()
        self.assertIn(
            "aeo:test_house", [h["house_id"] for h in overview["houses"]]
        )

    def test_formatter_renders(self):
        text = format_admin_economy_overview(self._overview())
        self.assertIn("XEL", text)
        self.assertIn("صندوق", text)
        self.assertIn("در گردش", text)


if __name__ == "__main__":
    unittest.main()