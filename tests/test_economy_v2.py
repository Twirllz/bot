"""Economy 2.0 tests: canonical deposit/withdraw, ledger completeness,
atomic+idempotent transfers, escrow holds, refunds/rewards and permissions.

Covers the bank/casino contract: a hold is the only link between XEL and
imaginary RP tokens; settle pays the house; release returns the escrow.
"""

import json
import unittest

from tests.helpers import (
    setup_isolated_db, seed_users, create_test_character, reset_accounts,
)

setup_isolated_db("economy_v2")

import sqlite3  # noqa: E402

from services.economy_service import ECONOMY_SERVICE, TransactionType  # noqa: E402
from database.database import DB  # noqa: E402


class EconomyV2DepositWithdrawTest(unittest.TestCase):
    def setUp(self):
        seed_users(1, 2)
        self.c1 = create_test_character("EV2A", "Human", "Thinker")
        self.c2 = create_test_character("EV2B", "Human", "Thinker")
        reset_accounts(self.c1.id, self.c2.id)

    def test_deposit_creates_account_on_demand(self):
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 0)
        ok, msg, bal = ECONOMY_SERVICE.deposit(
            self.c1.id, 1000, TransactionType.ADMIN_ADD, "seed"
        )
        self.assertTrue(ok, msg)
        self.assertEqual(bal, 1000)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 1000)

    def test_deposit_idempotent_by_reference(self):
        ok, _, _ = ECONOMY_SERVICE.deposit(
            self.c1.id, 1000, TransactionType.COMBAT_REWARD, "r",
            reference_id="dep1", reference_type="COMBAT",
            metadata={"session_id": 99, "outcome": "victory"},
        )
        self.assertTrue(ok)
        ok, msg, bal = ECONOMY_SERVICE.deposit(
            self.c1.id, 1000, TransactionType.COMBAT_REWARD, "r",
            reference_id="dep1", reference_type="COMBAT",
            metadata={"session_id": 99, "outcome": "victory"},
        )
        self.assertFalse(ok, "retry with same reference must be rejected")
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 1000)

    def test_withdraw_idempotent_by_reference(self):
        ECONOMY_SERVICE.deposit(self.c1.id, 1000, TransactionType.ADMIN_ADD, "seed")
        ok, _, _ = ECONOMY_SERVICE.withdraw(
            self.c1.id, 300, TransactionType.ADMIN_REMOVE, "fine",
            reference_id="wd1",
        )
        self.assertTrue(ok)
        ok, _, _ = ECONOMY_SERVICE.withdraw(
            self.c1.id, 300, TransactionType.ADMIN_REMOVE, "fine",
            reference_id="wd1",
        )
        self.assertFalse(ok)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 700)

    def test_withdraw_insufficient_rejected(self):
        ECONOMY_SERVICE.deposit(self.c1.id, 100, TransactionType.ADMIN_ADD, "seed")
        ok, _, bal = ECONOMY_SERVICE.withdraw(
            self.c1.id, 999, TransactionType.ADMIN_REMOVE, "fine"
        )
        self.assertFalse(ok)
        self.assertEqual(bal, 100)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 100)

    def test_deposit_with_conn_commits(self):
        conn = sqlite3.connect(DB.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            ok, msg, _ = ECONOMY_SERVICE.deposit(
                self.c1.id, 750, TransactionType.MISSION_REWARD,
                "mission complete", conn=conn, reference_id="outer1",
                reference_type="MISSION",
                metadata={"mission_id": 42},
            )
            self.assertTrue(ok, msg)
            conn.rollback()
        finally:
            conn.close()
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 0)

    def test_deposit_with_conn_rolls_back(self):
        conn = sqlite3.connect(DB.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            ok, msg, _ = ECONOMY_SERVICE.deposit(
                self.c1.id, 750, TransactionType.MISSION_REWARD,
                "mission complete", conn=conn, reference_id="outer2",
                reference_type="MISSION",
            )
            self.assertTrue(ok, msg)
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 750)

    def test_ledger_records_balance_before_after_and_metadata(self):
        ECONOMY_SERVICE.deposit(
            self.c1.id, 500, TransactionType.DAILY_BONUS, "daily",
            reference_id="led1", reference_type="DAILY",
            metadata={"day": 3},
        )
        entries = ECONOMY_SERVICE.get_ledger(self.c1.id, limit=10)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["balance_before"], 0)
        self.assertEqual(entry["balance_after"], 500)
        self.assertEqual(entry["amount"], 500)
        self.assertEqual(entry["entry_type"], TransactionType.DAILY_BONUS.value)
        self.assertEqual(entry["reference_id"], "led1")
        meta = json.loads(entry["metadata"])
        self.assertEqual(meta["day"], 3)


class EconomyV2TransferTest(unittest.TestCase):
    def setUp(self):
        seed_users(1, 2)
        self.c1 = create_test_character("EV2T1", "Human", "Thinker")
        self.c2 = create_test_character("EV2T2", "Human", "Thinker")
        reset_accounts(self.c1.id, self.c2.id)

    def test_transfer_atomic_and_idempotent_with_reference(self):
        ECONOMY_SERVICE.deposit(self.c1.id, 1000, TransactionType.ADMIN_ADD, "seed")
        ok, msg = ECONOMY_SERVICE.transfer(
            self.c1.id, self.c2.id, 400, "gift", actor_id=1,
            reference_id="tr1",
        )
        self.assertTrue(ok, msg)
        fee = int(400 * 0.01)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 1000 - 400 - fee)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c2.id), 400)

        # Retry of the same transfer reference must not move anything.
        before = (ECONOMY_SERVICE.get_balance(self.c1.id),
                  ECONOMY_SERVICE.get_balance(self.c2.id))
        ok, msg = ECONOMY_SERVICE.transfer(
            self.c1.id, self.c2.id, 400, "gift", actor_id=1,
            reference_id="tr1",
        )
        self.assertFalse(ok, msg)
        self.assertEqual(
            (ECONOMY_SERVICE.get_balance(self.c1.id),
             ECONOMY_SERVICE.get_balance(self.c2.id)),
            before,
        )

    def test_transfer_insufficient_leaves_no_partial_movement(self):
        ECONOMY_SERVICE.deposit(self.c1.id, 100, TransactionType.ADMIN_ADD, "seed")
        ok, msg = ECONOMY_SERVICE.transfer(
            self.c1.id, self.c2.id, 500, "big", actor_id=1,
            reference_id="tr2",
        )
        self.assertFalse(ok)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 100)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c2.id), 0)
        rows = DB.fetchall(
            "SELECT transaction_id FROM ledger_entries WHERE transaction_id LIKE 'transfer_sent:tr2%'"
        )
        self.assertEqual(len(rows), 0, "no ledger rows for a failed transfer")

    def test_transfer_self_rejected(self):
        ECONOMY_SERVICE.deposit(self.c1.id, 1000, TransactionType.ADMIN_ADD, "seed")
        ok, _ = ECONOMY_SERVICE.transfer(
            self.c1.id, self.c1.id, 100, "selfish", actor_id=1, reference_id="tr3"
        )
        self.assertFalse(ok)


class EconomyV2HoldTest(unittest.TestCase):
    def setUp(self):
        seed_users(1, 2)
        self.c1 = create_test_character("EV2H1", "Human", "Thinker")
        self.c2 = create_test_character("EV2H2", "Human", "Thinker")
        self.c3 = create_test_character("EV2H3", "Human", "Thinker")
        reset_accounts(self.c1.id, self.c2.id, self.c3.id)
        DB.execute("DELETE FROM account_holds")
        ECONOMY_SERVICE.deposit(self.c1.id, 1000, TransactionType.ADMIN_ADD, "seed")

    def test_hold_carves_liquid_balance_and_tracks_held(self):
        ok, msg, _ = ECONOMY_SERVICE.hold(
            self.c1.id, 300, "buy-tokens", reason="casino buy", actor_id=1,
            reference_type="CASINO",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 700)
        self.assertEqual(ECONOMY_SERVICE.get_held_balance(self.c1.id), 300)
        self.assertEqual(ECONOMY_SERVICE.get_available_balance(self.c1.id), 700)
        holds = ECONOMY_SERVICE.get_holds(self.c1.id, status="held")
        self.assertEqual(len(holds), 1)
        self.assertEqual(holds[0]["amount"], 300)
        self.assertEqual(holds[0]["status"], "held")

    def test_hold_duplicate_reference_rejected(self):
        ok, _, _ = ECONOMY_SERVICE.hold(self.c1.id, 300, "buy-tokens")
        self.assertTrue(ok)
        ok, _, _ = ECONOMY_SERVICE.hold(self.c1.id, 300, "buy-tokens")
        self.assertFalse(ok)
        self.assertEqual(ECONOMY_SERVICE.get_held_balance(self.c1.id), 300)

    def test_hold_cannot_double_spend_held_funds(self):
        ECONOMY_SERVICE.hold(self.c1.id, 700, "buy-tokens-a")
        ok, _, _ = ECONOMY_SERVICE.hold(self.c1.id, 500, "buy-tokens-b")
        self.assertFalse(ok)
        self.assertEqual(ECONOMY_SERVICE.get_held_balance(self.c1.id), 700)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 300)

    def test_release_hold_returns_escrow_and_is_idempotent(self):
        ECONOMY_SERVICE.hold(self.c1.id, 300, "buy-tokens", actor_id=1)
        ok, msg, amount = ECONOMY_SERVICE.release_hold("buy-tokens", actor_id=1)
        self.assertTrue(ok, msg)
        self.assertEqual(amount, 300)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 1000)
        self.assertEqual(ECONOMY_SERVICE.get_held_balance(self.c1.id), 0)
        holds = ECONOMY_SERVICE.get_holds(self.c1.id, status="held")
        self.assertEqual(len(holds), 0)
        self.assertEqual(
            len(ECONOMY_SERVICE.get_holds(self.c1.id, status="released")), 1
        )

        ok, msg, amount = ECONOMY_SERVICE.release_hold("buy-tokens", actor_id=1)
        self.assertTrue(ok, "double release must be a safe no-op")
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 1000)

    def test_settle_hold_pays_out_to_house_and_is_idempotent(self):
        ECONOMY_SERVICE.hold(self.c1.id, 300, "wager-1", actor_id=1)
        ok, msg, _ = ECONOMY_SERVICE.settle_hold(
            "wager-1", self.c2.id, actor_id=1, reference_type="CASINO",
        )
        self.assertTrue(ok, msg)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 700)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c2.id), 300)
        self.assertEqual(ECONOMY_SERVICE.get_held_balance(self.c1.id), 0)
        self.assertEqual(
            len(ECONOMY_SERVICE.get_holds(self.c1.id, status="settled")), 1
        )

        # Settling again must not double-pay the house.
        ok, msg, _ = ECONOMY_SERVICE.settle_hold("wager-1", self.c2.id, actor_id=1)
        self.assertTrue(ok, msg)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c2.id), 300)

    def test_settle_hold_full_cycle_via_ledger(self):
        ECONOMY_SERVICE.hold(self.c1.id, 300, "cycle-1", actor_id=1)
        ECONOMY_SERVICE.settle_hold("cycle-1", self.c2.id, actor_id=1)
        entries = ECONOMY_SERVICE.get_ledger(self.c2.id, limit=10)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["entry_type"], TransactionType.HOLD_SETTLE_INCOME.value)
        self.assertEqual(entries[0]["balance_after"], 300)

    def test_economy_stats_include_total_held(self):
        ECONOMY_SERVICE.hold(self.c1.id, 300, "stats-1", actor_id=1)
        stats = ECONOMY_SERVICE.get_economy_stats()
        self.assertEqual(stats["total_held"], 300)
        self.assertEqual(stats["currency"], "XEL")


class EconomyV2RefundRewardPermissionTest(unittest.TestCase):
    def setUp(self):
        seed_users(1, 2)
        self.c1 = create_test_character("EV2R1", "Human", "Thinker")
        reset_accounts(self.c1.id)

    def _player_id(self):
        # Owner of a fresh character is a PLAYER-role user (owner counter 9001+).
        from database.database import DB as _DB
        row = _DB.fetchone("SELECT telegram_id FROM characters WHERE id = ?", (self.c1.id,))
        return row["telegram_id"]

    def test_grant_reward_requires_permission(self):
        ok, msg, _ = ECONOMY_SERVICE.grant_reward(
            self.c1.id, 1000, "boss kill", gm_id=1, reference_id="gr1"
        )
        self.assertTrue(ok, msg)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 1000)

        pc = self._player_id()
        ok, msg, _ = ECONOMY_SERVICE.grant_reward(
            self.c1.id, 500, "sneaky", gm_id=pc, reference_id="gr2"
        )
        self.assertFalse(ok, msg)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 1000)

    def test_refund_requires_permission(self):
        ok, msg, _ = ECONOMY_SERVICE.refund(
            self.c1.id, 200, "item return", "rf1", admin_id=1
        )
        self.assertTrue(ok, msg)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 200)

        pc = self._player_id()
        ok, msg, _ = ECONOMY_SERVICE.refund(
            self.c1.id, 200, "item return", "rf2", admin_id=pc
        )
        self.assertFalse(ok, msg)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 200)

    def test_refund_idempotent_by_reference(self):
        ECONOMY_SERVICE.refund(self.c1.id, 200, "item return", "rf3", admin_id=1)
        ok, msg, _ = ECONOMY_SERVICE.refund(
            self.c1.id, 200, "item return", "rf3", admin_id=1
        )
        self.assertFalse(ok, msg)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.c1.id), 200)


if __name__ == "__main__":
    unittest.main()