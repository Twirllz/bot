"""HTTP transport integration tests for the Bank API.

Exercises the real ``BankApiServer`` over loopback with ``http.client``,
validating the hardening rules that the layer in front of ``dispatch()``
enforces: path gate, Content-Type gate, body-size cap, auth (transport token),
scope enforcement and the error-code -> HTTP-status mapping.

The casio contract is exercised end-to-end: resolve to character_id, buy
(escrow of XEL), refund, settle into the bound house, and the refusal paths
(foreign house, duplicate reference, insufficient balance).
"""

import http.client
import json
import os
import threading
import unittest

from tests.helpers import (
    setup_isolated_db, seed_users, create_test_character, reset_accounts,
)

setup_isolated_db("bank_http_transport")
os.environ["EXELIA_CASINO_SERVICE_IDS"] = "90000001"
os.environ["EXELIA_BANK_API_OPERATOR_TELEGRAM_ID"] = "90000001"
os.environ["EXELIA_BANK_API_TOKEN"] = "test-secret-token"

from config.settings import CONFIG, reload_config  # noqa: E402
reload_config()
from services.bank_api_server import BankApiServer, BankApiHandler  # noqa: E402
from services.permissions import PERMISSION_SERVICE  # noqa: E402
PERMISSION_SERVICE.refresh_roles_from_config()
from database.database import DB  # noqa: E402

SVC_TID = 90000001
TOKEN = "test-secret-token"
HOUSE = "casino:poker"


def _seed_deposit(char_id, amount, ref):
    from services.bank_service import BANK_SERVICE
    from services.economy_service import TransactionType

    ok, msg, _ = BANK_SERVICE.deposit(
        char_id, amount, "http-seed", ref, actor_id=1,
        transaction_type=TransactionType.ADMIN_ADD,
    )
    return ok, msg


class _HttpTestBase(unittest.TestCase):
    _server = None
    _port = 0

    @classmethod
    def setUpClass(cls):
        DB.execute(
            "INSERT OR IGNORE INTO users (telegram_id, first_name) VALUES (?, ?)",
            (SVC_TID, "BankApiService"),
        )
        CONFIG.BANK_API_TOKEN = TOKEN
        CONFIG.BANK_API_SCOPES = (
            "resolve,balance,held,list_holds,buy,refund,settle,house_balance,payout"
        )
        CONFIG.BANK_API_HOUSE_ID = HOUSE
        CONFIG.BANK_API_OPERATOR_TELEGRAM_ID = SVC_TID
        cls._server = BankApiServer(("127.0.0.1", 0), BankApiHandler)
        cls._port = cls._server.server_address[1]
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls):
        if cls._server:
            cls._server.shutdown()
            cls._server.server_close()
            cls._server = None

    def _post(self, payload, path="/v1/bank", headers=None, raw_body=None):
        body = raw_body if raw_body is not None else json.dumps(payload).encode("utf-8")
        hdrs = {"Content-Type": "application/json"}
        if headers:
            hdrs.update(headers)
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=5)
        conn.request("POST", path, body=body, headers=hdrs)
        resp = conn.getresponse()
        resp_body = json.loads(resp.read().decode("utf-8"))
        conn.close()
        return resp.status, resp_body

    def _get(self, path="/v1/bank"):
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=5)
        conn.request("GET", path)
        resp = conn.getresponse()
        resp_body = json.loads(resp.read().decode("utf-8"))
        conn.close()
        return resp.status, resp_body


class TransportValidationTest(_HttpTestBase):
    """Hardening enforced at the HTTP boundary, before dispatch runs."""

    def test_wrong_path_returns_404(self):
        status, body = self._post(
            {"token": TOKEN, "method": "resolve_character"}, path="/v1/bankk",
        )
        self.assertEqual(status, 404)
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "METHOD_NOT_FOUND")

    def test_get_returns_405(self):
        status, body = self._get()
        self.assertEqual(status, 405)

    def test_wrong_content_type_returns_415(self):
        status, body = self._post(
            {"token": TOKEN, "method": "resolve_character"},
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(status, 415)
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "UNSUPPORTED_MEDIA_TYPE")

    def test_content_type_with_charset_accepted(self):
        # A charset suffix must not trip the Content-Type gate (415). The
        # request flows through to dispatch, which answers CHARACTER_NOT_FOUND
        # for an unknown character.
        status, body = self._post(
            {"token": TOKEN, "method": "resolve_character",
             "params": {"telegram_id": 999999}},
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "CHARACTER_NOT_FOUND")

    def test_bad_json_returns_400(self):
        status, body = self._post(None, raw_body=b"this is not json")
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "INVALID_JSON")

    def test_bad_token_returns_401(self):
        status, body = self._post({"token": "wrong", "method": "resolve_character"})
        self.assertEqual(status, 401)
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "UNAUTHORIZED")

    def test_empty_body_returns_400(self):
        status, body = self._post(None, raw_body=b"")
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_JSON")

    def test_body_too_large_returns_413(self):
        # Declared Content-Length above the 64 KiB cap -> 413 before reading body.
        status, body = self._post(
            None, raw_body=b"x", headers={"Content-Length": "100000"},
        )
        self.assertEqual(status, 413)
        self.assertEqual(body["code"], "REQUEST_TOO_LARGE")

    def test_bad_content_length_returns_400(self):
        status, body = self._post(
            None, raw_body=b"x", headers={"Content-Length": "abc"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "INVALID_PARAMETER")

    def test_unknown_method_returns_404(self):
        status, body = self._post({"token": TOKEN, "method": "nope"})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "METHOD_NOT_FOUND")


class ScopeGateTest(_HttpTestBase):
    """The casino token can never reach admin operations over the wire."""

    def test_transfer_rejected_403(self):
        status, body = self._post(
            {"token": TOKEN, "method": "transfer",
             "params": {"from_character_id": 1, "to_character_id": 2, "amount": 10}},
        )
        self.assertEqual(status, 403)
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "FORBIDDEN")

    def test_register_house_rejected_403(self):
        status, body = self._post(
            {"token": TOKEN, "method": "register_house",
             "params": {"house_id": "casino:poker"}},
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "FORBIDDEN")


class HappyPathTest(_HttpTestBase):
    """The casino contract over the wire: resolve -> buy -> hold -> refund/settle."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        seed_users(1)
        cls._p1 = create_test_character("HPT1", "Human", "Thinker")
        cls._p2 = create_test_character("HPT2", "Human", "Thinker")
        reset_accounts(cls._p1.id, cls._p2.id)
        cls._char_id = cls._p1.id
        cls._p1_tg = DB.fetchone(
            "SELECT telegram_id FROM characters WHERE id = ?", (cls._p1.id,)
        )["telegram_id"]
        from services.bank_service import BANK_SERVICE

        BANK_SERVICE.register_house(HOUSE, actor_id=1, display_name="Poker")
        ok, msg = _seed_deposit(cls._p1.id, 50000, "http-seed-root")
        assert ok, msg

    def setUp(self):
        # Isolate every method from the previous one: a fresh escrow state and
        # newly-seeded balance for p1 each time.
        from services.bank_service import BANK_SERVICE

        reset_accounts(self._p1.id, self._p2.id)
        DB.execute("DELETE FROM account_holds")
        DB.execute("DELETE FROM bank_house_accounts")
        BANK_SERVICE.register_house(HOUSE, actor_id=1, display_name="Poker")
        ok, msg = _seed_deposit(self._p1.id, 50000, "http-seed-root")
        assert ok, msg

    def test_resolve_and_buy_refund_flow(self):
        status, body = self._post(
            {"token": TOKEN, "method": "resolve_character",
             "params": {"telegram_id": self._p1_tg}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["character_id"], self._char_id)

        status, body = self._post(
            {"token": TOKEN, "method": "buy_tokens",
             "params": {"character_id": self._char_id, "amount": 500,
                        "reference_id": "ht:1"}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["held"], 500)

        status, body = self._post(
            {"token": TOKEN, "method": "held",
             "params": {"character_id": self._char_id}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"], 500)

        status, body = self._post(
            {"token": TOKEN, "method": "refund_tokens",
             "params": {"reference_id": "ht:1"}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["refunded"], 500)

        status, body = self._post(
            {"token": TOKEN, "method": "refund_tokens",
             "params": {"reference_id": "ht:1"}},
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "HOLD_ALREADY_RELEASED")

    def test_settle_to_allowed_house(self):
        _seed_deposit(self._p1.id, 1000, "http-seed2-ref")
        status, body = self._post(
            {"token": TOKEN, "method": "buy_tokens",
             "params": {"character_id": self._char_id, "amount": 300,
                        "reference_id": "ht:s1"}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

        status, body = self._post(
            {"token": TOKEN, "method": "settle_tokens",
             "params": {"reference_id": "ht:s1", "house_id": HOUSE}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["settled"], 300)

    def test_settle_foreign_house_returns_403(self):
        _seed_deposit(self._p1.id, 1000, "http-seed3-ref")
        status, body = self._post(
            {"token": TOKEN, "method": "buy_tokens",
             "params": {"character_id": self._char_id, "amount": 100,
                        "reference_id": "ht:f1"}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

        status, body = self._post(
            {"token": TOKEN, "method": "settle_tokens",
             "params": {"reference_id": "ht:f1", "house_id": "casino:roulette"}},
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["code"], "CANNOT_SETTLE_HOUSE")

    def test_partial_settle_over_http(self):
        _seed_deposit(self._p1.id, 1000, "http-seed-partial")
        status, body = self._post(
            {"token": TOKEN, "method": "buy_tokens",
             "params": {"character_id": self._char_id, "amount": 1000,
                        "reference_id": "ht:part"}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

        status, body = self._post(
            {"token": TOKEN, "method": "settle_tokens",
             "params": {"reference_id": "ht:part", "house_id": HOUSE,
                        "amount": 700}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["settled"], 700)

        # Partial refund of the remaining 300 wins it back.
        status, body = self._post(
            {"token": TOKEN, "method": "refund_tokens",
             "params": {"reference_id": "ht:part", "amount": 300}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["refunded"], 300)

        # The hold is now drained (settled portion + refunded portion).
        status, body = self._post(
            {"token": TOKEN, "method": "held",
             "params": {"character_id": self._char_id}},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["data"], 0)

    def test_payout_over_http(self):
        # Fund the house via a full settle, then pay a winner out over the wire.
        _seed_deposit(self._p1.id, 1000, "http-seed-pout")
        status, body = self._post(
            {"token": TOKEN, "method": "buy_tokens",
             "params": {"character_id": self._char_id, "amount": 500,
                        "reference_id": "ht:po1"}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

        status, body = self._post(
            {"token": TOKEN, "method": "settle_tokens",
             "params": {"reference_id": "ht:po1", "house_id": HOUSE}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

        status, body = self._post(
            {"token": TOKEN, "method": "payout_tokens",
             "params": {"character_id": self._char_id, "amount": 200,
                        "reference_id": "ht:pop1", "house_id": HOUSE}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["data"]["paid"], 200)
        from services.bank_service import BANK_SERVICE

        self.assertEqual(
            BANK_SERVICE.get_house(HOUSE, viewer_id=1)["balance"], 300,
        )

    def test_payout_insufficient_over_http(self):
        status, body = self._post(
            {"token": TOKEN, "method": "payout_tokens",
             "params": {"character_id": self._char_id, "amount": 5000,
                        "reference_id": "ht:pop2", "house_id": HOUSE}},
        )
        self.assertEqual(status, 422)
        self.assertEqual(body["code"], "INSUFFICIENT_BALANCE")

    def test_duplicate_reference_returns_409(self):
        _seed_deposit(self._p1.id, 500, "http-seed4-ref")
        status, body = self._post(
            {"token": TOKEN, "method": "buy_tokens",
             "params": {"character_id": self._char_id, "amount": 100,
                        "reference_id": "ht:dup"}},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

        status, body = self._post(
            {"token": TOKEN, "method": "buy_tokens",
             "params": {"character_id": self._char_id, "amount": 100,
                        "reference_id": "ht:dup"}},
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "DUPLICATE_REFERENCE")

    def test_insufficient_balance_returns_422(self):
        status, body = self._post(
            {"token": TOKEN, "method": "buy_tokens",
             "params": {"character_id": self._char_id, "amount": 9999999,
                        "reference_id": "ht:ins"}},
        )
        self.assertEqual(status, 422)
        self.assertEqual(body["code"], "INSUFFICIENT_BALANCE")


if __name__ == "__main__":
    unittest.main()