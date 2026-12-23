"""Local Bank HTTP API tests (Casino/Poker phase).

Covers the scoped security model (token != owner), machine-readable error
codes, character_id-after-resolve contract, per-house settle binding and the
transport hardening rules.
"""

import os
import unittest

from tests.helpers import (
    setup_isolated_db, seed_users, create_test_character, reset_accounts,
)

setup_isolated_db("bank_http")
# The Bank API operator is a CASINO service account - explicitly NOT an owner.
os.environ["EXELIA_CASINO_SERVICE_IDS"] = "90000001"
os.environ["EXELIA_BANK_API_OPERATOR_TELEGRAM_ID"] = "90000001"

from config.settings import CONFIG, reload_config  # noqa: E402
from services.bank_api_server import (  # noqa: E402
    dispatch, is_authorized, parse_scopes, Scope, ALL_SCOPES,
)
from services.permissions import PERMISSION_SERVICE, Role  # noqa: E402
from services.bank_service import BANK_SERVICE  # noqa: E402
from services.economy_service import TransactionType  # noqa: E402
from database.database import DB  # noqa: E402

SVC_TID = 90000001
ALLOWED_HOUSE = "casino:poker"

# The suite re-uses one process: CONFIG/PermissionService may already be
# imported by another module. Re-bind them to THIS module's env now.
reload_config()
PERMISSION_SERVICE.refresh_roles_from_config()


class BankHttpAuthTest(unittest.TestCase):
    def test_auth_requires_configured_token(self):
        saved = CONFIG.BANK_API_TOKEN
        try:
            CONFIG.BANK_API_TOKEN = ""
            self.assertFalse(is_authorized("anything"))
            CONFIG.BANK_API_TOKEN = "sekrit"
            self.assertFalse(is_authorized("sekrit2"))
            self.assertTrue(is_authorized("sekrit"))
        finally:
            CONFIG.BANK_API_TOKEN = saved

    def test_operator_is_casino_service_not_owner(self):
        self.assertEqual(PERMISSION_SERVICE.get_role(SVC_TID), Role.CASINO)
        self.assertNotEqual(PERMISSION_SERVICE.get_role(SVC_TID), Role.OWNER)

    def test_parse_scopes(self):
        self.assertIn(Scope.BUY, parse_scopes(""))
        self.assertNotIn(Scope.TRANSFER, parse_scopes(""))
        self.assertIn(Scope.TRANSFER, parse_scopes("all"))
        self.assertEqual(parse_scopes("buy,refund"), {Scope.BUY, Scope.REFUND})


class BankHttpCasinoFlowTest(unittest.TestCase):
    """The casino token contract: resolve tennis -> character_id, then all
    financial operations key on that character_id - never on telegram_id."""

    def setUp(self):
        seed_users(1, SVC_TID)
        self.p1 = create_test_character("BHP1", "Human", "Thinker")
        self.p2 = create_test_character("BHP2", "Human", "Thinker")
        reset_accounts(self.p1.id, self.p2.id)
        self.t1 = self._owner(self.p1.id)
        self._reset_held_state()
        self._op_was = CONFIG.BANK_API_OPERATOR_TELEGRAM_ID
        # Register the allowed house with an admin/owner override, then drop the
        # identity back to the casino service account for every player op.
        CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = 1
        dispatch("register_house", {"house_id": ALLOWED_HOUSE, "display_name": "Poker"},
                 scopes=ALL_SCOPES)
        CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = SVC_TID

    def tearDown(self):
        CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = self._op_was

    def _owner(self, char_id):
        row = DB.fetchone("SELECT telegram_id FROM characters WHERE id = ?", (char_id,))
        return row["telegram_id"]

    def _reset_held_state(self):
        DB.execute("DELETE FROM account_holds")
        DB.execute("DELETE FROM bank_house_accounts")

    def _deposit(self, char_id, amount, ref):
        ok, msg, _ = BANK_SERVICE.deposit(
            char_id, amount, "seed", ref, actor_id=1,
            transaction_type=TransactionType.ADMIN_ADD,
        )
        self.assertTrue(ok, msg)

    def test_resolve_returns_character_id(self):
        res = dispatch("resolve_character", {"telegram_id": self.t1})
        self.assertTrue(res["ok"], res["message"])
        self.assertEqual(res["data"]["character_id"], self.p1.id)
        self.assertEqual(res["data"]["balance"], 0)

    def test_resolve_missing_player(self):
        res = dispatch("resolve_character", {"telegram_id": 999999})
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "CHARACTER_NOT_FOUND")

    def test_buy_refund_flow_by_character_id(self):
        self._deposit(self.p1.id, 1000, "hh1")
        res = dispatch("buy_tokens", {
            "character_id": self.p1.id, "amount": 300, "reference_id": "w1:1",
        })
        self.assertTrue(res["ok"], res["message"])
        self.assertEqual(res["data"]["held"], 300)
        self.assertEqual(
            dispatch("held", {"character_id": self.p1.id})["data"], 300,
        )
        holds = dispatch("list_holds", {"character_id": self.p1.id})
        self.assertTrue(holds["ok"])
        self.assertEqual(len(holds["data"]), 1)
        self.assertEqual(holds["data"][0]["amount"], 300)

        res = dispatch("refund_tokens", {"reference_id": "w1:1"})
        self.assertTrue(res["ok"], res["message"])
        self.assertEqual(res["data"]["refunded"], 300)
        self.assertEqual(BANK_SERVICE.get_balance(self.p1.id), 1000)

        again = dispatch("refund_tokens", {"reference_id": "w1:1"})
        self.assertFalse(again["ok"])
        self.assertEqual(again["code"], "HOLD_ALREADY_RELEASED")

    def test_buy_insufficient_balance(self):
        self._deposit(self.p1.id, 100, "hh2")
        res = dispatch("buy_tokens", {
            "character_id": self.p1.id, "amount": 50000, "reference_id": "w2:1",
        })
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "INSUFFICIENT_BALANCE")

    def test_buy_duplicate_reference(self):
        self._deposit(self.p1.id, 1000, "hh2b")
        first = dispatch("buy_tokens", {
            "character_id": self.p1.id, "amount": 100, "reference_id": "w2:b",
        })
        self.assertTrue(first["ok"], first["message"])
        second = dispatch("buy_tokens", {
            "character_id": self.p1.id, "amount": 100, "reference_id": "w2:b",
        })
        self.assertFalse(second["ok"])
        self.assertEqual(second["code"], "DUPLICATE_REFERENCE")

    def test_settle_to_allowed_house_only(self):
        self._deposit(self.p1.id, 1000, "hh3")
        dispatch("register_house", {"house_id": ALLOWED_HOUSE, "display_name": "Poker"},
                 scopes=ALL_SCOPES)

        dispatch("buy_tokens", {
            "character_id": self.p1.id, "amount": 300, "reference_id": "w3:1",
        })
        res = dispatch("settle_tokens", {
            "reference_id": "w3:1", "house_id": ALLOWED_HOUSE,
        })
        self.assertTrue(res["ok"], res["message"])
        self.assertEqual(res["data"]["settled"], 300)

        house = dispatch("house_balance", {"house_id": ALLOWED_HOUSE})
        self.assertTrue(house["ok"])
        self.assertEqual(house["data"], 300)

        again = dispatch("settle_tokens", {
            "reference_id": "w3:1", "house_id": ALLOWED_HOUSE,
        })
        self.assertFalse(again["ok"])
        self.assertEqual(again["code"], "HOLD_ALREADY_SETTLED")

    def test_settle_to_foreign_house_forbidden(self):
        self._deposit(self.p1.id, 1000, "hh3b")
        dispatch("buy_tokens", {
            "character_id": self.p1.id, "amount": 100, "reference_id": "w3:b",
        })
        res = dispatch("settle_tokens", {
            "reference_id": "w3:b", "house_id": "casino:roulette",
        })
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "CANNOT_SETTLE_HOUSE")
        self.assertEqual(
            dispatch("held", {"character_id": self.p1.id})["data"], 100,
            "foreign settle must leave the hold intact",
        )

    def test_house_balance_other_house_forbidden(self):
        res = dispatch("house_balance", {"house_id": "casino:roulette"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "CANNOT_SETTLE_HOUSE")

    def test_no_operator_cannot_mutate_escrows(self):
        saved = CONFIG.BANK_API_OPERATOR_TELEGRAM_ID
        try:
            CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = None
            res = dispatch("buy_tokens", {
                "character_id": self.p1.id, "amount": 1, "reference_id": "w9:1",
            })
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "FORBIDDEN")
        finally:
            CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = saved


class BankHttpPartialEconTest(unittest.TestCase):
    """Complete casino economy over the escrow: partial settle (losses to the
    house), partial refund (remaining stake back) and house payouts (winnings
    out of the house). All through the casino-default scopes."""

    def setUp(self):
        seed_users(1, SVC_TID)
        self.p1 = create_test_character("BHP1", "Human", "Thinker")
        self.p2 = create_test_character("BHP2", "Human", "Thinker")
        reset_accounts(self.p1.id, self.p2.id)
        self.t1 = self._owner(self.p1.id)
        self._reset_held_state()
        self._op_was = CONFIG.BANK_API_OPERATOR_TELEGRAM_ID
        CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = 1
        dispatch("register_house", {"house_id": ALLOWED_HOUSE, "display_name": "Poker"},
                 scopes=ALL_SCOPES)
        CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = SVC_TID

    def tearDown(self):
        CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = self._op_was

    def _owner(self, char_id):
        row = DB.fetchone("SELECT telegram_id FROM characters WHERE id = ?", (char_id,))
        return row["telegram_id"]

    def _reset_held_state(self):
        DB.execute("DELETE FROM account_holds")
        DB.execute("DELETE FROM bank_house_accounts")

    def _deposit(self, char_id, amount, ref):
        ok, msg, _ = BANK_SERVICE.deposit(
            char_id, amount, "seed", ref, actor_id=1,
            transaction_type=TransactionType.ADMIN_ADD,
        )
        self.assertTrue(ok, msg)

    def _buy(self, char_id, amount, ref):
        res = dispatch("buy_tokens", {
            "character_id": char_id, "amount": amount, "reference_id": ref,
        })
        self.assertTrue(res["ok"], res["message"])
        return res

    def _refund(self, ref, amount=None):
        params = {"reference_id": ref}
        if amount is not None:
            params["amount"] = amount
        return dispatch("refund_tokens", params)

    def _settle(self, ref, amount=None):
        params = {"reference_id": ref, "house_id": ALLOWED_HOUSE}
        if amount is not None:
            params["amount"] = amount
        return dispatch("settle_tokens", params)

    def test_partial_refund_keeps_hold_open(self):
        self._deposit(self.p1.id, 1000, "pe:1")
        self._buy(self.p1.id, 1000, "peh:1")
        res = self._refund("peh:1", amount=400)
        self.assertTrue(res["ok"], res["message"])
        self.assertEqual(res["data"]["refunded"], 400)
        # 400 back in liquid XEL, 600 still escrowed.
        self.assertEqual(BANK_SERVICE.get_balance(self.p1.id), 400)
        self.assertEqual(BANK_SERVICE.get_held_balance(self.p1.id), 600)

        # Finish the hold with the remaining 600.
        res = self._refund("peh:1", amount=600)
        self.assertTrue(res["ok"], res["message"])
        self.assertEqual(BANK_SERVICE.get_balance(self.p1.id), 1000)
        self.assertEqual(BANK_SERVICE.get_held_balance(self.p1.id), 0)

        # Now the whole hold is finalized.
        again = self._refund("peh:1")
        self.assertEqual(again["code"], "HOLD_ALREADY_RELEASED")

    def test_partial_refund_amount_too_large(self):
        self._deposit(self.p1.id, 1000, "pe:2")
        self._buy(self.p1.id, 1000, "peh:2")
        res = self._refund("peh:2", amount=1500)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "INVALID_AMOUNT")

    def test_partial_settle_loses_portion_to_house(self):
        self._deposit(self.p1.id, 1000, "pe:3")
        self._buy(self.p1.id, 1000, "peh:3")
        res = self._settle("peh:3", amount=400)
        self.assertTrue(res["ok"], res["message"])
        self.assertEqual(res["data"]["settled"], 400)
        # The house got the lost 400; the player still holds 600 escrow.
        self.assertEqual(
            dispatch("house_balance", {"house_id": ALLOWED_HOUSE})["data"], 400,
        )
        self.assertEqual(BANK_SERVICE.get_held_balance(self.p1.id), 600)

        # Winner's remaining stake is refunded in full.
        res = self._refund("peh:3")
        self.assertTrue(res["ok"], res["message"])
        self.assertEqual(BANK_SERVICE.get_balance(self.p1.id), 600)
        self.assertEqual(BANK_SERVICE.get_held_balance(self.p1.id), 0)

    def test_payout_winnings_from_house_to_player(self):
        # Give the house money: settle a (small) deposit from p2 in full.
        self._deposit(self.p2.id, 1000, "pe:4")
        self._buy(self.p2.id, 1000, "peh:4")
        res = self._settle("peh:4")
        self.assertTrue(res["ok"], res["message"])
        house_after = dispatch("house_balance", {"house_id": ALLOWED_HOUSE})["data"]

        # p1 wins 300 out of the house float.
        res = dispatch("payout_tokens", {
            "character_id": self.p1.id, "amount": 300,
            "reference_id": "pepo:1", "house_id": ALLOWED_HOUSE,
        })
        self.assertTrue(res["ok"], res["message"])
        self.assertEqual(res["data"]["paid"], 300)
        self.assertEqual(BANK_SERVICE.get_balance(self.p1.id), 300)
        self.assertEqual(
            dispatch("house_balance", {"house_id": ALLOWED_HOUSE})["data"],
            house_after - 300,
        )

        # Idempotency: the same payout reference never double-pays.
        dup = dispatch("payout_tokens", {
            "character_id": self.p1.id, "amount": 300,
            "reference_id": "pepo:1", "house_id": ALLOWED_HOUSE,
        })
        self.assertFalse(dup["ok"])
        self.assertEqual(dup["code"], "DUPLICATE_REFERENCE")

    def test_payout_insufficient_house_balance(self):
        # Empty house cannot cover a payout.
        res = dispatch("payout_tokens", {
            "character_id": self.p1.id, "amount": 5000,
            "reference_id": "pepo:2", "house_id": ALLOWED_HOUSE,
        })
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "INSUFFICIENT_BALANCE")

    def test_payout_foreign_house_forbidden(self):
        self._deposit(self.p2.id, 1000, "pe:5")
        self._buy(self.p2.id, 1000, "peh:5")
        self._settle("peh:5")
        res = dispatch("payout_tokens", {
            "character_id": self.p1.id, "amount": 100,
            "reference_id": "pepo:3", "house_id": "casino:roulette",
        })
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "CANNOT_SETTLE_HOUSE")

    def test_payout_unknown_house_returns_not_found(self):
        saved = CONFIG.BANK_API_HOUSE_ID
        try:
            CONFIG.BANK_API_HOUSE_ID = "casino:unknown"
            res = dispatch("payout_tokens", {
                "character_id": self.p1.id, "amount": 100,
                "reference_id": "pepo:4", "house_id": "casino:unknown",
            })
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "HOUSE_NOT_FOUND")
        finally:
            CONFIG.BANK_API_HOUSE_ID = saved

    def test_payout_scope_gate_default_token(self):
        # payout is casino-scoped, so a default token CAN use it, while transfer
        # (admin-only) still cannot. Registers against the admin gate.
        saved = CONFIG.BANK_API_OPERATOR_TELEGRAM_ID
        try:
            CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = 1
            self._deposit(self.p2.id, 1000, "pe:6")
            self._buy(self.p2.id, 1000, "peh:6")
            self._settle("peh:6")
            CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = SVC_TID
            res = dispatch("payout_tokens", {
                "character_id": self.p1.id, "amount": 50,
                "reference_id": "pepo:5", "house_id": ALLOWED_HOUSE,
            })
            self.assertTrue(res["ok"], res["message"])
        finally:
            CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = saved


class BankHttpScopeGateTest(unittest.TestCase):
    """The casino token can never reach admin operations."""

    def setUp(self):
        seed_users(1)
        self.p1 = create_test_character("BHP1", "Human", "Thinker")
        self.p2 = create_test_character("BHP2", "Human", "Thinker")
        reset_accounts(self.p1.id, self.p2.id)
        self.t1 = self._owner(self.p1.id)
        self._op_was = CONFIG.BANK_API_OPERATOR_TELEGRAM_ID
        CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = SVC_TID

    def tearDown(self):
        CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = self._op_was

    def _owner(self, char_id):
        row = DB.fetchone("SELECT telegram_id FROM characters WHERE id = ?", (char_id,))
        return row["telegram_id"]

    def test_transfer_rejected_with_default_scopes(self):
        res = dispatch("transfer", {
            "from_character_id": self.p1.id, "to_character_id": self.p2.id,
            "amount": 10,
        })
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "FORBIDDEN")

    def test_register_house_rejected_with_default_scopes(self):
        res = dispatch("register_house", {"house_id": "casino:poker"})
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "FORBIDDEN")


class BankHttpAdminOverrideTest(unittest.TestCase):
    """An explicit all-scope token + admin operator can still do transfers
    (local admin tooling) - proving the scope gate is the closing boundary."""

    def setUp(self):
        seed_users(1)
        self.p1 = create_test_character("BHP1", "Human", "Thinker")
        self.p2 = create_test_character("BHP2", "Human", "Thinker")
        reset_accounts(self.p1.id, self.p2.id)
        self.t1 = self._owner(self.p1.id)
        self._op_was = CONFIG.BANK_API_OPERATOR_TELEGRAM_ID
        CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = 1  # owner: local admin override

    def tearDown(self):
        CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = self._op_was

    def _owner(self, char_id):
        row = DB.fetchone("SELECT telegram_id FROM characters WHERE id = ?", (char_id,))
        return row["telegram_id"]

    def _deposit(self, char_id, amount, ref):
        ok, msg, _ = BANK_SERVICE.deposit(
            char_id, amount, "seed", ref, actor_id=1,
            transaction_type=TransactionType.ADMIN_ADD,
        )
        self.assertTrue(ok, msg)

    def test_transfer_works_with_all_scopes(self):
        self._deposit(self.p1.id, 1000, "hh4")
        res = dispatch("transfer", {
            "from_character_id": self.p1.id, "to_character_id": self.p2.id,
            "amount": 200, "reason": "pay", "reference_id": "x:1",
        }, scopes=ALL_SCOPES)
        self.assertTrue(res["ok"], res["message"])
        fee = int(200 * 0.01)
        self.assertEqual(BANK_SERVICE.get_balance(self.p1.id), 1000 - 200 - fee)
        self.assertEqual(BANK_SERVICE.get_balance(self.p2.id), 200)

    def test_transfer_duplicate_reference(self):
        self._deposit(self.p1.id, 1000, "hh5")
        first = dispatch("transfer", {
            "from_character_id": self.p1.id, "to_character_id": self.p2.id,
            "amount": 200, "reason": "pay", "reference_id": "x:2",
        }, scopes=ALL_SCOPES)
        self.assertTrue(first["ok"])
        second = dispatch("transfer", {
            "from_character_id": self.p1.id, "to_character_id": self.p2.id,
            "amount": 200, "reason": "pay", "reference_id": "x:2",
        }, scopes=ALL_SCOPES)
        self.assertFalse(second["ok"])
        self.assertEqual(second["code"], "DUPLICATE_REFERENCE")


class BankHttpValidationTest(unittest.TestCase):
    def test_missing_parameter_returns_code(self):
        res = dispatch("buy_tokens", {"amount": 100})
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "MISSING_PARAMETER")

    def test_unknown_method(self):
        res = dispatch("nope", {})
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "METHOD_NOT_FOUND")

    def test_invalid_amount_code(self):
        res = dispatch("buy_tokens", {
            "character_id": 1, "amount": 0, "reference_id": "w:1",
        })
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "INVALID_AMOUNT")


if __name__ == "__main__":
    unittest.main()