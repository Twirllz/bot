"""Economy service tests: atomicity, double-entry ledger, idempotency."""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character, reset_accounts

setup_isolated_db("economy")

from services.economy_service import ECONOMY_SERVICE, TransactionType  # noqa: E402
from database.database import DB  # noqa: E402


class EconomyServiceTest(unittest.TestCase):
    def setUp(self):
        seed_users(1, 2)
        self.c1 = create_test_character("EconA", "Human", "Thinker")
        self.c2 = create_test_character("EconB", "Human", "Thinker")
        reset_accounts(self.c1.id, self.c2.id)

    def test_add_money(self):
        ok, msg, bal = ECONOMY_SERVICE.add_money(self.c1.id, 1000, TransactionType.ADMIN_ADD, "seed", reference_id="t1")
        self.assertTrue(ok, msg)
        self.assertEqual(bal, 1000)

    def test_duplicate_reference_is_rejected(self):
        ECONOMY_SERVICE.add_money(self.c1.id, 1000, TransactionType.ADMIN_ADD, "seed", reference_id="t1")
        ok, msg, bal = ECONOMY_SERVICE.add_money(self.c1.id, 1000, TransactionType.ADMIN_ADD, "seed", reference_id="t1")
        self.assertFalse(ok)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 1000)

    def test_remove_money_insufficient_funds_rejected(self):
        ECONOMY_SERVICE.add_money(self.c1.id, 1000, TransactionType.ADMIN_ADD, "seed", reference_id="t1")
        ok, msg, bal = ECONOMY_SERVICE.remove_money(self.c1.id, 99999, TransactionType.ADMIN_REMOVE, "fine")
        self.assertFalse(ok)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 1000)

    def test_transfer_with_fee(self):
        ECONOMY_SERVICE.add_money(self.c1.id, 1000, TransactionType.ADMIN_ADD, "seed", reference_id="t1")
        ok, msg = ECONOMY_SERVICE.transfer(self.c1.id, self.c2.id, 300, "gift", actor_id=1)
        self.assertTrue(ok, msg)
        fee = int(300 * 0.01)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 1000 - (300 + fee))
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c2.id), 300)

    def test_self_transfer_rejected(self):
        ECONOMY_SERVICE.add_money(self.c1.id, 1000, TransactionType.ADMIN_ADD, "seed", reference_id="t1")
        ok, _ = ECONOMY_SERVICE.transfer(self.c1.id, self.c1.id, 100, "selfish", actor_id=1)
        self.assertFalse(ok)

    def test_ledger_entries_recorded(self):
        ECONOMY_SERVICE.add_money(self.c1.id, 1000, TransactionType.ADMIN_ADD, "seed", reference_id="t1")
        ECONOMY_SERVICE.transfer(self.c1.id, self.c2.id, 300, "gift", actor_id=1)
        entries = DB.fetchall("SELECT account_id, entry_type, balance_after FROM ledger_entries ORDER BY id")
        self.assertGreaterEqual(len(entries), 2)
        self.assertIn(TransactionType.ADMIN_ADD.value, [e["entry_type"] for e in entries])
        self.assertIn("transfer_sent", [e["entry_type"] for e in entries])

    def test_transaction_history(self):
        ECONOMY_SERVICE.add_money(self.c1.id, 500, TransactionType.ADMIN_ADD, "boost")
        hist = ECONOMY_SERVICE.get_transactions(self.c1.id, limit=10)
        self.assertGreaterEqual(len(hist), 1)


if __name__ == "__main__":
    unittest.main()