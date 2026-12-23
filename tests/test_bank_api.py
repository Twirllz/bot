"""Bank API tests: the top-down facade over Economy 2.0.

Permission map, house accounts (casino table/operator accounts), read-side view
gating, and the full casino RP-token contract (hold -> refund | settle) with
idempotency through reference ids.
"""

import unittest

from tests.helpers import (
    setup_isolated_db, seed_users, create_test_character, reset_accounts,
)

setup_isolated_db("bank_api")

from services.bank_service import BANK_SERVICE  # noqa: E402
from services.permissions import PERMISSION_SERVICE, Role  # noqa: E402
from services.economy_service import TransactionType  # noqa: E402
from database.database import DB  # noqa: E402


class BankApiBase(unittest.TestCase):
    def setUp(self):
        seed_users(1, 2, 3)
        self.c1 = create_test_character("BKA1", "Human", "Thinker")
        self.c2 = create_test_character("BKA2", "Human", "Thinker")
        reset_accounts(self.c1.id, self.c2.id)
        self._saved_roles = {tid: PERMISSION_SERVICE.get_role(tid) for tid in (2, 3)}
        PERMISSION_SERVICE.set_role(2, Role.GM, assigned_by=1)
        PERMISSION_SERVICE.set_role(3, Role.ADMIN, assigned_by=1)
        self.gm = 2
        self.admin = 3
        self._reset_house_state()

    def tearDown(self):
        # Restore the shared role singleton so later modules still see users
        # 2/3 as plain players (test_missions_v3 relies on user 2 = player).
        for tid, role in self._saved_roles.items():
            PERMISSION_SERVICE._user_roles[tid] = role

    def _reset_house_state(self):
        """House accounts + holds persist across tests in the shared module DB."""
        house_account_ids = [
            r["id"] for r in DB.fetchall(
                "SELECT a.id FROM accounts a JOIN characters c ON c.id = a.character_id "
                "WHERE c.telegram_id < 0"
            )
        ]
        if not house_account_ids:
            return
        ids = ",".join(str(i) for i in house_account_ids)
        DB.execute(f"DELETE FROM ledger_entries WHERE account_id IN ({ids})")
        DB.execute(f"DELETE FROM transactions WHERE from_account_id IN ({ids}) OR to_account_id IN ({ids})")
        DB.execute(f"DELETE FROM account_holds WHERE account_id IN ({ids})")
        DB.execute("DELETE FROM bank_house_accounts")
        DB.execute(f"DELETE FROM accounts WHERE id IN ({ids})")
        DB.execute("DELETE FROM characters WHERE telegram_id < 0")
        DB.execute("DELETE FROM users WHERE telegram_id < 0")

    def _owner(self, character):
        row = DB.fetchone(
            "SELECT telegram_id FROM characters WHERE id = ?", (character.id,)
        )
        return row["telegram_id"]

    def _seed_balance(self, amount=1000):
        ok, msg, _ = BANK_SERVICE.deposit(
            self.c1.id, amount, "test seed", "seed1",
            actor_id=self.gm, transaction_type=TransactionType.ADMIN_ADD,
        )
        self.assertTrue(ok, msg)


class BankApiReadTest(BankApiBase):
    def test_player_reads_own_balance(self):
        self.assertEqual(BANK_SERVICE.get_balance(self.c1.id, viewer_id=self._owner(self.c1)), 0)

    def test_player_cannot_read_other_balance(self):
        self.assertEqual(BANK_SERVICE.get_balance(self.c1.id, viewer_id=self._owner(self.c2)), 0)
        self.assertEqual(BANK_SERVICE.get_statement(self.c1.id, viewer_id=self._owner(self.c2)), [])

    def test_owner_sees_any_account(self):
        self.assertEqual(BANK_SERVICE.get_balance(self.c2.id, viewer_id=1), 0)
        self.assertEqual(BANK_SERVICE.get_balance(self.c2.id, viewer_id=self.admin), 0)

    def test_statement_gated_for_viewer(self):
        self._seed_balance(500)
        stmt = BANK_SERVICE.get_statement(self.c1.id, viewer_id=self._owner(self.c1))
        self.assertEqual(len(stmt), 1)
        self.assertEqual(stmt[0]["balance_after"], 500)


class BankApiMovementTest(BankApiBase):
    def test_player_cannot_deposit(self):
        ok, _, _ = BANK_SERVICE.deposit(
            self.c1.id, 500, "sneaky", "dep1", actor_id=self._owner(self.c1)
        )
        self.assertFalse(ok)

    def test_gm_deposit_allowed(self):
        ok, msg, bal = BANK_SERVICE.deposit(
            self.c1.id, 500, "gm deposit", "dep2", actor_id=self.gm,
            transaction_type=TransactionType.ADMIN_ADD,
        )
        self.assertTrue(ok, msg)
        self.assertEqual(bal, 500)

    def test_player_cannot_withdraw(self):
        self._seed_balance()
        ok, _, _ = BANK_SERVICE.withdraw(
            self.c1.id, 100, "fine", "wd1", actor_id=self._owner(self.c1)
        )
        self.assertFalse(ok)

    def test_admin_withdraw_allowed(self):
        self._seed_balance()
        ok, msg, bal = BANK_SERVICE.withdraw(
            self.c1.id, 100, "fine", "wd2", actor_id=self.admin
        )
        self.assertTrue(ok, msg)
        self.assertEqual(bal, 900)

    def test_transfer_self_service(self):
        self._seed_balance()
        ok, msg = BANK_SERVICE.transfer(
            self.c1.id, self.c2.id, 300, "gift", "tr1", actor_id=self._owner(self.c1)
        )
        self.assertTrue(ok, msg)
        self.assertEqual(BANK_SERVICE.get_balance(self.c2.id), 300)

    def test_transfer_denied_for_non_owner(self):
        self._seed_balance()
        ok, _ = BANK_SERVICE.transfer(
            self.c1.id, self.c2.id, 300, "steal", "tr2", actor_id=self._owner(self.c2)
        )
        self.assertFalse(ok)

    def test_deposit_idempotent_by_reference(self):
        ok, _, _ = BANK_SERVICE.deposit(
            self.c1.id, 500, "double", "idem1", actor_id=self.gm
        )
        self.assertTrue(ok)
        ok, _, _ = BANK_SERVICE.deposit(
            self.c1.id, 500, "double", "idem1", actor_id=self.gm
        )
        self.assertFalse(ok)
        self.assertEqual(BANK_SERVICE.get_balance(self.c1.id), 500)


class BankApiRewardVoidTest(BankApiBase):
    def test_gm_reward_allowed(self):
        ok, msg, bal = BANK_SERVICE.reward(
            self.c1.id, 700, "boss kill", "rw1", gm_id=self.gm
        )
        self.assertTrue(ok, msg)
        self.assertEqual(bal, 700)

    def test_player_reward_denied(self):
        ok, _, _ = BANK_SERVICE.reward(
            self.c1.id, 700, "sneaky", "rw2", gm_id=self._owner(self.c1)
        )
        self.assertFalse(ok)

    def test_void_transaction_admin_only(self):
        ok, _, _ = BANK_SERVICE.void_transaction(
            self.c1.id, 200, "return", "orig1", admin_id=self.admin
        )
        self.assertTrue(ok)
        ok, _, _ = BANK_SERVICE.void_transaction(
            self.c1.id, 200, "return", "orig1", admin_id=self._owner(self.c1)
        )
        self.assertFalse(ok)

    def test_void_transaction_idempotent(self):
        BANK_SERVICE.void_transaction(self.c1.id, 200, "return", "orig2", admin_id=self.admin)
        ok, _, _ = BANK_SERVICE.void_transaction(
            self.c1.id, 200, "return", "orig2", admin_id=self.admin
        )
        self.assertFalse(ok)
        self.assertEqual(BANK_SERVICE.get_balance(self.c1.id), 200)


class BankApiHouseTest(BankApiBase):
    def test_register_house_admin_only(self):
        ok, _, _ = BANK_SERVICE.register_house(
            "casino:poker", actor_id=self._owner(self.c1), display_name="Poker House"
        )
        self.assertFalse(ok)

        ok, msg, house = BANK_SERVICE.register_house(
            "casino:poker", actor_id=self.admin, display_name="Poker House"
        )
        self.assertTrue(ok, msg)
        self.assertIsNotNone(house)
        self.assertEqual(house["balance"], 0)

        ok, msg, _ = BANK_SERVICE.register_house(
            "casino:poker", actor_id=self.admin, display_name="Poker House"
        )
        self.assertFalse(ok, "duplicate house_id must be rejected")

    def test_house_listing_and_balance(self):
        BANK_SERVICE.register_house("casino:poker", actor_id=self.admin, display_name="Poker House")
        BANK_SERVICE.register_house("nexus:arena", actor_id=self.admin, display_name="Arena House")
        houses = BANK_SERVICE.list_houses(viewer_id=self.admin)
        self.assertEqual(len(houses), 2)
        ids = {h["house_id"] for h in houses}
        self.assertEqual(ids, {"casino:poker", "nexus:arena"})

    def test_house_invisible_to_players(self):
        BANK_SERVICE.register_house("casino:poker", actor_id=self.admin)
        self.assertIsNone(BANK_SERVICE.get_house("casino:poker", viewer_id=self._owner(self.c1)))
        self.assertEqual(BANK_SERVICE.get_house_balance("casino:poker", viewer_id=self._owner(self.c1)), 0)


class BankApiCasinoTokenContractTest(BankApiBase):
    def setUp(self):
        super().setUp()
        self._seed_balance()
        BANK_SERVICE.register_house("casino:poker", actor_id=self.admin, display_name="Poker House")

    def test_buy_hold_and_refund_flow(self):
        player = self._owner(self.c1)
        ok, msg, _ = BANK_SERVICE.buy_rp_tokens(self.c1.id, 300, "tok1", actor_id=player)
        self.assertTrue(ok, msg)
        self.assertEqual(BANK_SERVICE.get_balance(self.c1.id, viewer_id=player), 700)
        self.assertEqual(BANK_SERVICE.get_held_balance(self.c1.id, viewer_id=player), 300)

        ok, _, _ = BANK_SERVICE.buy_rp_tokens(self.c1.id, 300, "tok1", actor_id=player)
        self.assertFalse(ok, "repeated buy with the same reference must not double-hold")
        self.assertEqual(BANK_SERVICE.get_held_balance(self.c1.id, viewer_id=player), 300)

        ok, msg, amount = BANK_SERVICE.refund_rp_tokens("tok1", actor_id=player)
        self.assertTrue(ok, msg)
        self.assertEqual(amount, 300)
        self.assertEqual(BANK_SERVICE.get_balance(self.c1.id, viewer_id=player), 1000)
        self.assertEqual(BANK_SERVICE.get_held_balance(self.c1.id, viewer_id=player), 0)

        ok, _, _ = BANK_SERVICE.refund_rp_tokens("tok1", actor_id=player)
        self.assertTrue(ok, "double refund must be a safe no-op")
        self.assertEqual(BANK_SERVICE.get_balance(self.c1.id, viewer_id=player), 1000)

    def test_buy_insufficient_liquid_rejected(self):
        ok, _, _ = BANK_SERVICE.buy_rp_tokens(self.c1.id, 50000, "tok2", actor_id=self._owner(self.c1))
        self.assertFalse(ok)

    def test_foreign_hold_not_releasable_by_other_player(self):
        ok, _, _ = BANK_SERVICE.buy_rp_tokens(self.c1.id, 300, "tok3", actor_id=self._owner(self.c1))
        self.assertTrue(ok)
        ok, _, _ = BANK_SERVICE.refund_rp_tokens("tok3", actor_id=self._owner(self.c2))
        self.assertFalse(ok)

    def test_settle_pays_the_house(self):
        ok, msg, _ = BANK_SERVICE.buy_rp_tokens(self.c1.id, 300, "tok4", actor_id=self._owner(self.c1))
        self.assertTrue(ok, msg)

        ok, msg, _ = BANK_SERVICE.settle_rp_tokens("tok4", "casino:poker", actor_id=self.admin)
        self.assertTrue(ok, msg)
        self.assertEqual(BANK_SERVICE.get_house_balance("casino:poker", viewer_id=self.admin), 300)
        self.assertEqual(BANK_SERVICE.get_balance(self.c1.id), 700)
        self.assertEqual(BANK_SERVICE.get_held_balance(self.c1.id), 0)

        ok, msg, _ = BANK_SERVICE.settle_rp_tokens("tok4", "casino:poker", actor_id=self.admin)
        self.assertTrue(ok, "double settle must be a safe no-op")
        self.assertEqual(BANK_SERVICE.get_house_balance("casino:poker", viewer_id=self.admin), 300)

    def test_settle_requires_operator(self):
        ok, _, _ = BANK_SERVICE.buy_rp_tokens(self.c1.id, 300, "tok5", actor_id=self._owner(self.c1))
        self.assertTrue(ok)
        ok, msg, _ = BANK_SERVICE.settle_rp_tokens("tok5", "casino:poker", actor_id=self._owner(self.c1))
        self.assertFalse(ok, msg)

    def test_house_cashout_transfer_from_house(self):
        # After a settle, an operator may transfer out of the house account.
        BANK_SERVICE.buy_rp_tokens(self.c1.id, 300, "tok6", actor_id=self._owner(self.c1))
        BANK_SERVICE.settle_rp_tokens("tok6", "casino:poker", actor_id=self.admin)
        house = BANK_SERVICE.get_house("casino:poker", viewer_id=self.admin)
        ok, msg = BANK_SERVICE.transfer(
            house["character_id"], self.c2.id, 100, "house payout", "hp1",
            actor_id=self.admin,
        )
        self.assertTrue(ok, msg)
        # transfer carries a 1% fee, borne by the house balance (300 - 100 - 1)
        self.assertEqual(BANK_SERVICE.get_house_balance("casino:poker", viewer_id=self.admin), 199)
        self.assertEqual(BANK_SERVICE.get_balance(self.c2.id), 100)

    def test_market_stats_count_houses(self):
        stats = BANK_SERVICE.get_market_stats(viewer_id=self.admin)
        self.assertIn("casino:poker", stats["houses"])
        self.assertIn("currency", stats)


if __name__ == "__main__":
    unittest.main()