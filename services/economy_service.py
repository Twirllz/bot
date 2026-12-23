"""Exelia Core Economy (Economy 2.0 phase).

Central money layer: every XEL movement enters a double-entry ledger and the
accounts with the API below. Nothing outside this service touches the balance.

Casino / Bank contract (Economy 2.0 -> Casino/Poker):
    XEL belongs exclusively to Core Economy. The poker/casino bot never reads
    or writes ``accounts``; it talks only to this service:

    * buy tokens            -> ``hold()``   (XEL carved out of the player's
                                             liquid balance, parked against a
                                             deterministic hold_id)
    * refund tokens         -> ``release_hold()`` (XEL returns to the player)
    * winnings/table rake   -> ``settle_hold()``  (held XEL pays out to the
                                                   house/table account)
    * player transfers      -> ``transfer()``

    RP tokens themselves are imaginary in-game currency (no real liquidity), so
    the only XEL-side facts are hold / release / settle movements on the
    player's account.

Idempotency contract:
    deposit/withdraw/transfer/hold/release/settle/refund are keyed by a caller
    supplied ``reference_id``. The deterministic ledger ``transaction_id`` is
    ``{transaction_type}:{reference_id}``, so retries and double-dispatch can
    never credit or debit the same XEL twice. ``transfer`` without a reference
    keeps the legacy random-id behaviour (a new transfer every call).
"""

import json
import uuid
from dataclasses import dataclass
from typing import Optional, List, Dict, Any
from enum import Enum
from datetime import datetime

from database.database import DB
from config.game_config import GAME_CONFIG
from config.settings import CONFIG
from services.logging_service import LOGGER
from services.permissions import PERMISSION_SERVICE, Permission


class TransactionType(str, Enum):
    SALARY = "salary"
    MISSION_REWARD = "mission_reward"
    SHOP_PURCHASE = "shop_purchase"
    SHOP_SALE = "shop_sale"
    TRANSFER_SENT = "transfer_sent"
    TRANSFER_RECEIVED = "transfer_received"
    TRANSFER_FEE = "transfer_fee"
    ADMIN_ADD = "admin_add"
    ADMIN_REMOVE = "admin_remove"
    DAILY_BONUS = "daily_bonus"
    COMBAT_REWARD = "combat_reward"
    BOSS_REWARD = "boss_reward"
    TOURNAMENT_PRIZE = "tournament_prize"
    TOURNAMENT_ENTRY = "tournament_entry"
    LOAN_DISBURSEMENT = "loan_disbursement"
    LOAN_REPAYMENT = "loan_repayment"
    LOAN_INTEREST = "loan_interest"
    FINE = "fine"
    TAX = "tax"
    REFUND = "refund"
    SYSTEM_ADJUST = "system_adjust"
    # Economy 2.0 escrow holds (bank/casino).
    HOLD = "hold"
    HOLD_RELEASE = "hold_release"
    HOLD_SETTLE = "hold_settle"
    HOLD_SETTLE_INCOME = "hold_settle_income"
    OTHER = "other"


@dataclass
class Account:
    id: int
    character_id: int
    balance: int
    total_income: int
    total_expenses: int


@dataclass
class Transaction:
    id: int
    from_account_id: Optional[int]
    to_account_id: Optional[int]
    amount: int
    balance_after: int
    transaction_type: TransactionType
    reason: str
    reference_id: Optional[str]
    reference_type: Optional[str]
    admin_id: Optional[int]
    created_at: datetime


@dataclass
class Hold:
    id: int
    hold_id: str
    account_id: int
    character_id: int
    amount: int
    reason: Optional[str]
    reference_id: Optional[str]
    reference_type: Optional[str]
    status: str
    created_by: Optional[int]
    created_at: datetime
    released_at: Optional[datetime]


class EconomyService:
    def __init__(self):
        pass

    # ------------------------------------------------------------------ #
    # Accounts
    # ------------------------------------------------------------------ #

    def get_account(self, character_id: int) -> Optional[Account]:
        row = DB.fetchone(
            "SELECT * FROM accounts WHERE character_id = ?",
            (character_id,)
        )
        if not row:
            return None
        return Account(
            id=row["id"],
            character_id=row["character_id"],
            balance=row["balance"],
            total_income=row["total_income"],
            total_expenses=row["total_expenses"],
        )

    def get_balance(self, character_id: int) -> int:
        """Liquid (immediately spendable) balance. Held XEL is not liquid."""
        account = self.get_account(character_id)
        return account.balance if account else 0

    def get_available_balance(self, character_id: int) -> int:
        return self.get_balance(character_id)

    def get_held_balance(self, character_id: int) -> int:
        row = DB.fetchone(
            "SELECT COALESCE(SUM(amount), 0) AS held FROM account_holds "
            "WHERE character_id = ? AND status = 'held'",
            (character_id,)
        )
        return int(row["held"] if row else 0)

    def get_or_create_account(self, character_id: int, conn=None) -> Optional[int]:
        """Return account id for a character, creating it on demand.
        Safe to call inside an open DB.transaction() (uses that conn) or on its own."""
        if conn is not None:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO accounts (character_id, balance) VALUES (?, 0) "
                "ON CONFLICT(character_id) DO NOTHING",
                (character_id,)
            )
            cur.execute("SELECT id FROM accounts WHERE character_id = ?", (character_id,))
            row = cur.fetchone()
            return row["id"] if row else None

        with DB.transaction() as conn:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO accounts (character_id, balance) VALUES (?, 0) "
                "ON CONFLICT(character_id) DO NOTHING",
                (character_id,)
            )
            cur.execute("SELECT id FROM accounts WHERE character_id = ?", (character_id,))
            row = cur.fetchone()
            return row["id"] if row else None

    def _get_account_id(self, character_id: int) -> Optional[int]:
        row = DB.fetchone("SELECT id FROM accounts WHERE character_id = ?", (character_id,))
        return row["id"] if row else None

    # ------------------------------------------------------------------ #
    # Ledger plumbing
    # ------------------------------------------------------------------ #

    def _txn_id(self, tx_type: TransactionType, reference_id: str = None) -> str:
        """Deterministic transaction id for idempotency: same reference =>
        same transaction, so retries can't double-apply."""
        if reference_id:
            return f"{tx_type.value}:{reference_id}"
        return f"{tx_type.value}:{uuid.uuid4().hex}"

    @staticmethod
    def _meta_json(metadata: Optional[Dict[str, Any]] = None) -> Optional[str]:
        if not metadata:
            return None
        return json.dumps(metadata, ensure_ascii=False, default=str)

    def _reference_already_processed(self, conn, tx_id: str) -> bool:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM ledger_entries WHERE transaction_id = ? LIMIT 1", (tx_id,))
        return cur.fetchone() is not None

    def _insert_ledger(
        self,
        cur,
        *,
        tx_id: str,
        account_id: int,
        amount: int,
        balance_before: int,
        balance_after: int,
        entry_type: str,
        reason: str,
        reference_id: Optional[str] = None,
        reference_type: Optional[str] = None,
        actor_id: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        cur.execute(
            """
            INSERT OR IGNORE INTO ledger_entries (
                transaction_id, account_id, amount, balance_before, balance_after,
                entry_type, reason, reference_id, reference_type, actor_id, metadata
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (tx_id, account_id, amount, balance_before, balance_after,
             entry_type, reason, reference_id, reference_type, actor_id,
             self._meta_json(metadata))
        )

    def _credit_in_tx(
        self,
        conn,
        character_id: int,
        amount: int,
        tx_type: TransactionType,
        reason: str,
        reference_id: str = None,
        reference_type: str = None,
        admin_id: int = None,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        """Idempotent credit executed inside the caller's transaction conn.

        Single source of truth used by ``deposit`` and the mission reward
        engine, so an XEL reward commits atomically with the surrounding
        transaction. Deterministic ``transaction_id`` -> retries can't double-pay."""
        if amount <= 0:
            return False, "مبلغ باید مثبت باشد", 0

        tx_id = self._txn_id(tx_type, reference_id)

        if self._reference_already_processed(conn, tx_id):
            return False, "این تراکنش قبلاً ثبت شده است", self.get_balance(character_id)

        account_id = self.get_or_create_account(character_id, conn)
        if not account_id:
            return False, "حساب یافت نشد", 0

        cur = conn.cursor()
        cur.execute("SELECT balance FROM accounts WHERE id = ?", (account_id,))
        row = cur.fetchone()
        current_balance = row["balance"] if row else 0
        new_balance = current_balance + amount
        result_balance = new_balance

        cur.execute(
            "UPDATE accounts SET balance = ?, total_income = total_income + ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (new_balance, amount, account_id)
        )
        self._insert_ledger(
            cur, tx_id=tx_id, account_id=account_id, amount=amount,
            balance_before=current_balance, balance_after=new_balance,
            entry_type=tx_type.value, reason=reason,
            reference_id=reference_id, reference_type=reference_type,
            actor_id=admin_id, metadata=metadata,
        )
        cur.execute(
            """
            INSERT INTO transactions (
                to_account_id, amount, balance_after, transaction_type, reason,
                reference_id, reference_type, admin_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (account_id, amount, new_balance, tx_type.value, reason,
             reference_id, reference_type, admin_id)
        )

        return True, "موجودی با موفقیت افزایش یافت", result_balance

    def deposit(
        self,
        character_id: int,
        amount: int,
        transaction_type: TransactionType = TransactionType.OTHER,
        reason: str = "",
        reference_id: str = None,
        reference_type: str = None,
        admin_id: int = None,
        metadata: Dict[str, Any] = None,
        conn=None,
    ) -> tuple[bool, str, int]:
        """Canonical credit API (Economy 2.0). Idempotent on reference_id.

        ``conn`` lets a caller join an outer DB.transaction() (mission rewards
        commit atomically with mission completion). Without it, this method owns
        its own atomic write transaction."""
        try:
            if conn is not None:
                return self._credit_in_tx(
                    conn, character_id, amount, transaction_type, reason,
                    reference_id=reference_id, reference_type=reference_type,
                    admin_id=admin_id, metadata=metadata,
                )
            with DB.transaction() as tx_conn:
                ok, msg, balance = self._credit_in_tx(
                    tx_conn, character_id, amount, transaction_type, reason,
                    reference_id=reference_id, reference_type=reference_type,
                    admin_id=admin_id, metadata=metadata,
                )
                return ok, msg, balance
        except Exception as e:
            LOGGER.system(f"Economy deposit error: {e}", level="ERROR")
            return False, f"خطای دیتابیس: {e}", 0

    # Deprecated alias kept for existing callers (shop sells, salary, admin).
    def add_money(
        self,
        character_id: int,
        amount: int,
        tx_type: TransactionType,
        reason: str,
        reference_id: str = None,
        reference_type: str = None,
        admin_id: int = None,
    ) -> tuple[bool, str, int]:
        ok, msg, balance = self.deposit(
            character_id, amount, tx_type, reason,
            reference_id=reference_id, reference_type=reference_type,
            admin_id=admin_id,
        )
        if ok:
            LOGGER.economy(
                f"Money added: {amount} XEL to character {character_id}",
                actor_id=admin_id,
                target_type="account",
                target_id=str(character_id),
                metadata={"amount": amount, "type": tx_type.value, "reason": reason, "new_balance": balance}
            )
        return ok, msg, balance

    def apply_money_in_tx(self, conn, character_id: int, amount: int, tx_type: TransactionType,
                          reason: str, reference_id: str = None, reference_type: str = None,
                          admin_id: int = None) -> tuple[bool, str, int]:
        """Legacy in-transaction credit alias (mission reward engine)."""
        return self._credit_in_tx(
            conn, character_id, amount, tx_type, reason,
            reference_id=reference_id, reference_type=reference_type,
            admin_id=admin_id,
        )

    def _debit_in_tx(
        self,
        conn,
        character_id: int,
        amount: int,
        tx_type: TransactionType,
        reason: str,
        reference_id: str = None,
        reference_type: str = None,
        admin_id: int = None,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        """Idempotent debit executed inside the caller's transaction conn."""
        if amount <= 0:
            return False, "مبلغ باید مثبت باشد", 0

        tx_id = self._txn_id(tx_type, reference_id)

        if self._reference_already_processed(conn, tx_id):
            return False, "این تراکنش قبلاً ثبت شده است", self.get_balance(character_id)

        account_id = self.get_or_create_account(character_id, conn)
        if not account_id:
            return False, "حساب یافت نشد", 0

        cur = conn.cursor()
        cur.execute("SELECT balance FROM accounts WHERE id = ?", (account_id,))
        row = cur.fetchone()
        current_balance = row["balance"] if row else 0

        if current_balance < amount:
            return False, "موجودی کافی نیست", current_balance

        new_balance = current_balance - amount
        result_balance = new_balance

        cur.execute(
            "UPDATE accounts SET balance = ?, total_expenses = total_expenses + ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (new_balance, amount, account_id)
        )
        self._insert_ledger(
            cur, tx_id=tx_id, account_id=account_id, amount=-amount,
            balance_before=current_balance, balance_after=new_balance,
            entry_type=tx_type.value, reason=reason,
            reference_id=reference_id, reference_type=reference_type,
            actor_id=admin_id, metadata=metadata,
        )
        cur.execute(
            """
            INSERT INTO transactions (
                from_account_id, amount, balance_after, transaction_type, reason,
                reference_id, reference_type, admin_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (account_id, -amount, new_balance, tx_type.value, reason,
             reference_id, reference_type, admin_id)
        )

        return True, "مبلغ از موجودی کسر شد", result_balance

    def withdraw(
        self,
        character_id: int,
        amount: int,
        transaction_type: TransactionType = TransactionType.OTHER,
        reason: str = "",
        reference_id: str = None,
        reference_type: str = None,
        admin_id: int = None,
        metadata: Dict[str, Any] = None,
        conn=None,
    ) -> tuple[bool, str, int]:
        """Canonical debit API (Economy 2.0). Idempotent on reference_id."""
        try:
            if conn is not None:
                return self._debit_in_tx(
                    conn, character_id, amount, transaction_type, reason,
                    reference_id=reference_id, reference_type=reference_type,
                    admin_id=admin_id, metadata=metadata,
                )
            with DB.transaction() as tx_conn:
                return self._debit_in_tx(
                    tx_conn, character_id, amount, transaction_type, reason,
                    reference_id=reference_id, reference_type=reference_type,
                    admin_id=admin_id, metadata=metadata,
                )
        except Exception as e:
            LOGGER.system(f"Economy withdraw error: {e}", level="ERROR")
            return False, f"خطای دیتابیس: {e}", 0

    # Deprecated alias kept for existing callers.
    def remove_money(
        self,
        character_id: int,
        amount: int,
        tx_type: TransactionType,
        reason: str,
        reference_id: str = None,
        reference_type: str = None,
        admin_id: int = None,
    ) -> tuple[bool, str, int]:
        ok, msg, balance = self.withdraw(
            character_id, amount, tx_type, reason,
            reference_id=reference_id, reference_type=reference_type,
            admin_id=admin_id,
        )
        if ok:
            LOGGER.economy(
                f"Money removed: {amount} XEL from character {character_id}",
                actor_id=admin_id,
                target_type="account",
                target_id=str(character_id),
                metadata={"amount": amount, "type": tx_type.value, "reason": reason, "new_balance": balance}
            )
        return ok, msg, balance

    def transfer(
        self,
        from_character_id: int,
        to_character_id: int,
        amount: int,
        reason: str,
        actor_id: int,
        reference_id: str = None,
        metadata: Dict[str, Any] = None,
        apply_fee: bool = True,
        conn=None,
    ) -> tuple[bool, str]:
        """Atomic A -> B transfer (+ optional transfer fee), all within a single
        BEGIN IMMEDIATE transaction. When ``reference_id`` is given the whole
        movement is idempotent: a retry with the same reference is a no-op.

        ``apply_fee=False`` is reserved for house payouts (winnings), where the
        house-to-player movement must be exact.

        ``conn`` lets a caller join an outer DB.transaction() (boss payouts pay
        contributors from the world treasury atomically with the kill). Without
        it, this method owns its own atomic write transaction."""
        if from_character_id == to_character_id:
            return False, "نمی‌توانید به خودتان انتقال دهید"
        if amount <= 0:
            return False, "مبلغ باید مثبت باشد"

        fee = int(amount * GAME_CONFIG.economy.transfer_fee) if apply_fee else 0
        total_cost = amount + fee
        tx_id = self._txn_id(TransactionType.TRANSFER_SENT, reference_id)

        try:
            if conn is not None:
                if reference_id and self._reference_already_processed(conn, tx_id):
                    return False, "این تراکنش قبلاً ثبت شده است"
                ok, message = self._transfer_in_tx(
                    conn, from_character_id, to_character_id,
                    amount, total_cost, reason, reference_id, actor_id, metadata,
                )
                if ok:
                    self._log_transfer(amount, fee, from_character_id, to_character_id, reason, actor_id)
                return ok, message

            with DB.transaction() as tx_conn:
                if reference_id and self._reference_already_processed(tx_conn, tx_id):
                    return False, "این تراکنش قبلاً ثبت شده است"
                ok, message = self._transfer_in_tx(
                    tx_conn, from_character_id, to_character_id,
                    amount, total_cost, reason, reference_id, actor_id, metadata,
                )
            if ok:
                self._log_transfer(amount, fee, from_character_id, to_character_id, reason, actor_id)
            return ok, message
        except Exception as e:
            LOGGER.system(f"Economy transfer error: {e}", level="ERROR")
            return False, f"خطای دیتابیس: {e}"

    def _transfer_in_tx(
        self,
        conn,
        from_character_id: int,
        to_character_id: int,
        amount: int,
        total_cost: int,
        reason: str,
        reference_id: str,
        actor_id: int,
        metadata: Dict[str, Any],
    ) -> tuple[bool, str]:
        """The body of transfer on the caller's transaction connection. Caller
        owns the transaction (must raise to roll back on failure)."""
        from_account_id = self.get_or_create_account(from_character_id, conn)
        to_account_id = self.get_or_create_account(to_character_id, conn)
        if not from_account_id or not to_account_id:
            return False, "حساب فرستنده یا گیرنده یافت نشد"

        cur = conn.cursor()
        cur.execute("SELECT balance FROM accounts WHERE id = ?", (from_account_id,))
        from_row = cur.fetchone()
        from_balance = from_row["balance"] if from_row else 0

        if from_balance < total_cost:
            fee = total_cost - amount
            return False, f"موجودی کافی نیست (مبلغ: {amount} + کارمزد: {fee} = {total_cost})"

        from_balance_after = from_balance - total_cost

        cur.execute("SELECT balance FROM accounts WHERE id = ?", (to_account_id,))
        to_row = cur.fetchone()
        to_balance = to_row["balance"] if to_row else 0
        to_balance_after = to_balance + amount

        cur.execute(
            "UPDATE accounts SET balance = ?, total_expenses = total_expenses + ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (from_balance_after, total_cost, from_account_id)
        )
        cur.execute(
            "UPDATE accounts SET balance = ?, total_income = total_income + ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (to_balance_after, amount, to_account_id)
        )

        tx_id = self._txn_id(TransactionType.TRANSFER_SENT, reference_id)

        # Ledger: debit sender, credit receiver, fee as separate entry.
        self._insert_ledger(
            cur, tx_id=tx_id, account_id=from_account_id, amount=-total_cost,
            balance_before=from_balance, balance_after=from_balance_after,
            entry_type=TransactionType.TRANSFER_SENT.value, reason=reason,
            reference_id=reference_id, reference_type="TRANSFER",
            actor_id=actor_id, metadata=metadata,
        )
        self._insert_ledger(
            cur, tx_id=tx_id, account_id=to_account_id, amount=amount,
            balance_before=to_balance, balance_after=to_balance_after,
            entry_type=TransactionType.TRANSFER_RECEIVED.value, reason=reason,
            reference_id=reference_id, reference_type="TRANSFER",
            actor_id=actor_id, metadata=metadata,
        )
        fee = total_cost - amount
        if fee > 0:
            self._insert_ledger(
                cur, tx_id=tx_id, account_id=from_account_id, amount=-fee,
                balance_before=from_balance, balance_after=from_balance_after,
                entry_type=TransactionType.TRANSFER_FEE.value, reason=reason,
                reference_id=reference_id, reference_type="TRANSFER",
                actor_id=actor_id, metadata=metadata,
            )

        cur.execute(
            """
            INSERT INTO transactions (
                from_account_id, to_account_id, amount, balance_after,
                transaction_type, reason, reference_id, reference_type, admin_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (from_account_id, to_account_id, -total_cost, from_balance_after,
             TransactionType.TRANSFER_SENT.value, reason, reference_id, "TRANSFER", actor_id)
        )
        cur.execute(
            """
            INSERT INTO transactions (
                from_account_id, to_account_id, amount, balance_after,
                transaction_type, reason, reference_id, reference_type, admin_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (from_account_id, to_account_id, amount, to_balance_after,
             TransactionType.TRANSFER_RECEIVED.value, reason, reference_id, "TRANSFER", actor_id)
        )
        return True, f"انتقال {amount} XEL با موفقیت انجام شد (کارمزد: {fee} XEL)"

    @staticmethod
    def _log_transfer(amount: int, fee: int, from_character_id: int, to_character_id: int,
                      reason: str, actor_id: int):
        LOGGER.economy(
            f"Transfer: {amount} XEL from {from_character_id} to {to_character_id}",
            actor_id=actor_id,
            target_type="transfer",
            target_id=f"{from_character_id}->{to_character_id}",
            metadata={"amount": amount, "fee": fee, "reason": reason}
        )

    # ------------------------------------------------------------------ #
    # Escrow holds (bank / casino contract)
    # ------------------------------------------------------------------ #

    def hold(
        self,
        character_id: int,
        amount: int,
        reference_id: str,
        reason: str = "",
        actor_id: int = None,
        reference_type: str = None,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        """Carve ``amount`` out of the player's liquid balance and park it
        against the deterministic ``hold_id`` (escrow).

        Casino contract: buying RP tokens holds XEL; the escrow is the ONLY
        link between XEL and imaginary tokens. Idempotent: a repeated hold with
        the same ``reference_id`` never reserves XEL twice."""
        if amount <= 0:
            return False, "مبلغ باید مثبت باشد", 0
        if not reference_id:
            return False, "برای مسدودی باید reference تعیین شود", 0

        hold_id = f"hold:{reference_id}"

        try:
            with DB.transaction() as conn:
                cur = conn.cursor()
                cur.execute("SELECT id, status FROM account_holds WHERE hold_id = ?", (hold_id,))
                if cur.fetchone() is not None:
                    return False, "این reference قبلاً پردازش شده است", 0

                account_id = self.get_or_create_account(character_id, conn)
                if not account_id:
                    return False, "حساب یافت نشد", 0

                cur.execute("SELECT balance FROM accounts WHERE id = ?", (account_id,))
                row = cur.fetchone()
                balance = row["balance"] if row else 0
                if balance < amount:
                    return False, "موجودی کافی نیست", balance

                new_balance = balance - amount
                cur.execute(
                    "UPDATE accounts SET balance = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (new_balance, account_id)
                )
                cur.execute(
                    """
                    INSERT INTO account_holds
                        (hold_id, account_id, character_id, amount, reason, reference_id, reference_type, status, created_by)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'held', ?)
                    """,
                    (hold_id, account_id, character_id, amount, reason,
                     reference_id, reference_type, actor_id)
                )
                self._insert_ledger(
                    cur, tx_id=hold_id, account_id=account_id, amount=-amount,
                    balance_before=balance, balance_after=new_balance,
                    entry_type=TransactionType.HOLD.value,
                    reason=reason or "hold", reference_id=reference_id,
                    reference_type=reference_type, actor_id=actor_id,
                    metadata={"hold_id": hold_id, **(metadata or {})},
                )
        except Exception as e:
            LOGGER.system(f"Economy hold error: {e}", level="ERROR")
            return False, f"خطای دیتابیس: {e}", 0

        LOGGER.economy(
            f"Held {amount} XEL for character {character_id} (hold:{reference_id})",
            actor_id=actor_id, target_type="account", target_id=str(character_id),
        )
        return True, f"{amount} XEL مسدود شد", amount

    def get_holds(self, character_id: int, status: str = "held") -> List[Dict[str, Any]]:
        rows = DB.fetchall(
            "SELECT * FROM account_holds WHERE character_id = ? AND status = ? ORDER BY id",
            (character_id, status)
        )
        return [dict(r) for r in rows]

    def release_hold(
        self,
        reference_id: str,
        amount: int = None,
        actor_id: int = None,
        reason: str = "hold_release",
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        """Return an escrow to its owner's liquid balance (idempotent).

        ``amount`` limits the release to a part of the hold; when omitted (or
        >= remaining) the whole hold is released and finalized. A partial
        release keeps the hold open at its reduced remaining amount."""
        if not reference_id:
            return False, "reference یافت نشد", 0
        hold_id = f"hold:{reference_id}"

        try:
            with DB.transaction() as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT id, account_id, character_id, amount FROM account_holds WHERE hold_id = ?",
                    (hold_id,)
                )
                row = cur.fetchone()
                if not row:
                    return False, "مسدودی یافت نشد", 0
                if row["amount"] <= 0:
                    return False, "مسدودی نامعتبر است", 0
                cur.execute("SELECT status FROM account_holds WHERE id = ?", (row["id"],))
                if cur.fetchone()["status"] != "held":
                    return True, "این مسدودی قبلاً آزاد شده است", 0

                remaining = row["amount"]
                release = remaining if amount is None else amount
                if release <= 0:
                    return False, "مبلغ باید مثبت باشد", 0
                if release > remaining:
                    return False, "مبلغ بیش از مسدودی است", 0

                account_id = row["account_id"]
                character_id = row["character_id"]
                partial = release < remaining

                if partial:
                    cur.execute(
                        "UPDATE account_holds SET amount = amount - ? WHERE id = ?",
                        (release, row["id"]),
                    )
                else:
                    cur.execute(
                        "UPDATE account_holds SET status = 'released', released_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (row["id"],)
                    )
                cur.execute("SELECT balance FROM accounts WHERE id = ?", (account_id,))
                balance = cur.fetchone()["balance"] or 0
                new_balance = balance + release
                cur.execute(
                    "UPDATE accounts SET balance = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (new_balance, account_id)
                )
                tx_id = hold_id if not partial else f"{hold_id}:release:{release}"
                self._insert_ledger(
                    cur, tx_id=tx_id, account_id=account_id, amount=release,
                    balance_before=balance, balance_after=new_balance,
                    entry_type=TransactionType.HOLD_RELEASE.value, reason=reason,
                    reference_id=reference_id, reference_type="HOLD",
                    actor_id=actor_id,
                    metadata={"hold_id": hold_id, "partial": partial, **(metadata or {})},
                )
        except Exception as e:
            LOGGER.system(f"Economy release_hold error: {e}", level="ERROR")
            return False, f"خطای دیتابیس: {e}", 0

        LOGGER.economy(
            f"Released {release} XEL from hold:{reference_id}", actor_id=actor_id,
            target_type="account", target_id=str(character_id),
        )
        return True, f"{release} XEL آزاد شد", release

    def settle_hold(
        self,
        reference_id: str,
        to_character_id: int,
        amount: int = None,
        reason: str = "hold_settle",
        actor_id: int = None,
        reference_type: str = None,
    ) -> tuple[bool, str, int]:
        """Pay an escrow out to another account (casino house/table).

        The XEL was already removed from the holder's liquid balance at hold
        time; settling credits the receiving account. ``amount`` limits the
        payment to a part of the hold (partial settle keeps the hold open at
        its reduced remaining amount); when omitted the whole hold is paid."""
        if not reference_id:
            return False, "reference یافت نشد", 0
        hold_id = f"hold:{reference_id}"

        try:
            with DB.transaction() as conn:
                cur = conn.cursor()
                cur.execute(
                    "SELECT id, account_id, character_id, amount FROM account_holds WHERE hold_id = ?",
                    (hold_id,)
                )
                row = cur.fetchone()
                if not row:
                    return False, "مسدودی یافت نشد", 0
                cur.execute("SELECT status FROM account_holds WHERE id = ?", (row["id"],))
                if cur.fetchone()["status"] != "held":
                    return True, "این مسدودی قبلاً تسویه شده است", 0

                remaining = row["amount"]
                settle = remaining if amount is None else amount
                if settle <= 0:
                    return False, "مبلغ باید مثبت باشد", 0
                if settle > remaining:
                    return False, "مبلغ بیش از مسدودی است", 0

                to_account_id = self.get_or_create_account(to_character_id, conn)
                if not to_account_id:
                    return False, "حساب گیرنده یافت نشد", 0

                partial = settle < remaining
                cur.execute("SELECT balance FROM accounts WHERE id = ?", (to_account_id,))
                to_balance = cur.fetchone()["balance"] or 0
                to_balance_after = to_balance + settle
                cur.execute(
                    "UPDATE accounts SET balance = ?, total_income = total_income + ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (to_balance_after, settle, to_account_id)
                )
                if partial:
                    cur.execute(
                        "UPDATE account_holds SET amount = amount - ? WHERE id = ?",
                        (settle, row["id"]),
                    )
                else:
                    cur.execute(
                        "UPDATE account_holds SET status = 'settled', released_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (row["id"],)
                    )
                tx_id = hold_id if not partial else f"{hold_id}:settle:{settle}"
                self._insert_ledger(
                    cur, tx_id=tx_id, account_id=to_account_id, amount=settle,
                    balance_before=to_balance, balance_after=to_balance_after,
                    entry_type=TransactionType.HOLD_SETTLE_INCOME.value,
                    reason=reason, reference_id=reference_id,
                    reference_type=reference_type or "HOLD", actor_id=actor_id,
                    metadata={"hold_id": hold_id, "partial": partial, "settled_from": row["character_id"]},
                )
                cur.execute("SELECT balance FROM accounts WHERE id = ?", (row["account_id"],))
                holder_balance = cur.fetchone()["balance"] or 0
                self._insert_ledger(
                    cur, tx_id=tx_id, account_id=row["account_id"], amount=-settle,
                    balance_before=holder_balance,
                    balance_after=holder_balance,
                    entry_type=TransactionType.HOLD_SETTLE.value,
                    reason=reason, reference_id=reference_id,
                    reference_type=reference_type or "HOLD", actor_id=actor_id,
                    metadata={"hold_id": hold_id, "partial": partial, "settled_to": to_character_id},
                )
        except Exception as e:
            LOGGER.system(f"Economy settle_hold error: {e}", level="ERROR")
            return False, f"خطای دیتابیس: {e}", 0

        LOGGER.economy(
            f"Settled {settle} XEL from hold:{reference_id} to character {to_character_id}",
            actor_id=actor_id, target_type="account", target_id=str(to_character_id),
        )
        return True, f"{settle} XEL تسویه شد", settle

    # ------------------------------------------------------------------ #
    # Refund / rewards / admin
    # ------------------------------------------------------------------ #

    def refund(
        self,
        character_id: int,
        amount: int,
        reason: str,
        reference_id: str,
        admin_id: int = None,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        """Idempotent refund credited to a character. Requires ECONOMY_REFUND."""
        if not PERMISSION_SERVICE.has_permission(admin_id, Permission.ECONOMY_REFUND):
            return False, "شما اجازه بازپرداخت را ندارید", 0
        return self.deposit(
            character_id, amount, TransactionType.REFUND,
            reason=reason,
            reference_id=f"refund:{reference_id}",
            reference_type="REFUND",
            admin_id=admin_id,
            metadata=metadata,
        )

    def grant_reward(
        self,
        character_id: int,
        amount: int,
        reason: str,
        gm_id: int,
        reference_id: str = None,
        reference_type: str = "REWARD",
        transaction_type: TransactionType = TransactionType.ADMIN_ADD,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        """Grant an XEL reward. Requires ECONOMY_REWARD (GM and above)."""
        if not PERMISSION_SERVICE.has_permission(gm_id, Permission.ECONOMY_REWARD):
            return False, "شما اجازه اعطای پاداش را ندارید", 0
        return self.deposit(
            character_id, amount, transaction_type,
            reason=reason,
            reference_id=reference_id,
            reference_type=reference_type,
            admin_id=gm_id,
            metadata=metadata,
        )

    def admin_add_money(
        self,
        target_character_id: int,
        amount: int,
        reason: str,
        admin_id: int,
    ) -> tuple[bool, str]:
        if not PERMISSION_SERVICE.has_permission(admin_id, Permission.ECONOMY_ADMIN):
            return False, "شما اجازه مدیریت اقتصاد را ندارید"

        return self.deposit(
            target_character_id, amount,
            TransactionType.ADMIN_ADD, reason,
            admin_id=admin_id
        )[:2]

    def admin_remove_money(
        self,
        target_character_id: int,
        amount: int,
        reason: str,
        admin_id: int,
    ) -> tuple[bool, str]:
        if not PERMISSION_SERVICE.has_permission(admin_id, Permission.ECONOMY_ADMIN):
            return False, "شما اجازه مدیریت اقتصاد را ندارید"

        return self.withdraw(
            target_character_id, amount,
            TransactionType.ADMIN_REMOVE, reason,
            admin_id=admin_id
        )[:2]

    def pay_salary(self, character_id: int, admin_id: int = None) -> tuple[bool, str, int]:
        char_service = __import__('services.character_service', fromlist=['CHARACTER_SERVICE']).CHARACTER_SERVICE
        char = char_service.get_character(character_id)
        if not char:
            return False, "کاراکتر یافت نشد", 0

        base_salary = GAME_CONFIG.economy.daily_salary_base
        level_bonus = char.level * 50
        rank_bonus = {"D": 0, "C": 100, "B": 300, "A": 600, "S": 1000, "SS": 2000}.get(char.combat_rank.value, 0)

        total = base_salary + level_bonus + rank_bonus

        success, msg, new_balance = self.add_money(
            character_id, total,
            TransactionType.SALARY,
            f"Salary: Base {base_salary} + Level {level_bonus} + Rank {rank_bonus}",
            reference_type="SALARY",
            admin_id=admin_id
        )

        if success:
            LOGGER.economy(
                f"Salary paid: {total} XEL to {character_id}",
                actor_id=admin_id,
                target_type="account",
                target_id=str(self._get_account_id(character_id)),
                metadata={"base": base_salary, "level_bonus": level_bonus, "rank_bonus": rank_bonus}
            )

        return success, msg, new_balance

    # ------------------------------------------------------------------ #
    # History / stats
    # ------------------------------------------------------------------ #

    def get_transactions(
        self,
        character_id: int,
        limit: int = 20,
        tx_type: TransactionType = None
    ) -> List[Dict]:
        account_id = self._get_account_id(character_id)
        if not account_id:
            return []

        query = """
            SELECT t.*, 
                   ca.name as from_name, cb.name as to_name
            FROM transactions t
            LEFT JOIN accounts aa ON t.from_account_id = aa.id
            LEFT JOIN characters ca ON aa.character_id = ca.id
            LEFT JOIN accounts ab ON t.to_account_id = ab.id
            LEFT JOIN characters cb ON ab.character_id = cb.id
            WHERE t.from_account_id = ? OR t.to_account_id = ?
        """
        params = [account_id, account_id]

        if tx_type:
            query += " AND t.transaction_type = ?"
            params.append(tx_type.value)

        query += " ORDER BY t.created_at DESC LIMIT ?"
        params.append(limit)

        rows = DB.fetchall(query, tuple(params))
        return [dict(row) for row in rows]

    def get_transaction_history(self, character_id: int, limit: int = 50) -> List[Dict]:
        return self.get_transactions(character_id, limit)

    def get_ledger(self, character_id: int, limit: int = 50) -> List[Dict]:
        account_id = self._get_account_id(character_id)
        if not account_id:
            return []
        rows = DB.fetchall(
            """
            SELECT * FROM ledger_entries
            WHERE account_id = ?
            ORDER BY id DESC LIMIT ?
            """,
            (account_id, limit)
        )
        return [dict(r) for r in rows]

    def get_economy_stats(self) -> Dict[str, Any]:
        total_balance_row = DB.fetchone("SELECT SUM(balance) as total FROM accounts")
        total_circulation = total_balance_row["total"] or 0
        total_held_row = DB.fetchone(
            "SELECT COALESCE(SUM(amount), 0) AS held FROM account_holds WHERE status = 'held'"
        )

        richest_row = DB.fetchone(
            """
            SELECT c.name, a.balance
            FROM accounts a
            JOIN characters c ON a.character_id = c.id
            ORDER BY a.balance DESC LIMIT 1
            """
        )

        return {
            "total_circulation": total_circulation,
            "total_held": int(total_held_row["held"] if total_held_row else 0),
            "richest_character": richest_row["name"] if richest_row else None,
            "richest_balance": richest_row["balance"] if richest_row else 0,
            "currency": CONFIG.CURRENCY_NAME,
        }


ECONOMY_SERVICE = EconomyService()