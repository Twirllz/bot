"""Exelia Bank API (Bank API phase).

Top-down public API over Economy 2.0. Every layer that moves XEL - Telegram
handlers, the Casino bot, Nexus events, tournaments - goes through BANK_SERVICE.
Nothing outside ``economy_service`` touches the accounts/ledger/hold tables; the
facade is where permissions live and the token contract is exposed.

Permission map (who may do what):
    read own account       -> account owner (ECONOMY_VIEW_OWN)
    read any account       -> ECONOMY_VIEW_ALL
    create account         -> ECONOMY_ACCOUNT_CREATE
    deposit / give reward  -> ECONOMY_REWARD or ECONOMY_ADMIN (GM+)
    withdraw / edit balance-> ECONOMY_ADMIN
    transfer (self)        -> ECONOMY_TRANSFER + owns sender
    transfer (on behalf)   -> ECONOMY_ADMIN
    hold / release / settle-> ECONOMY_HOLD (casino operator), or the character owner
    void / refund          -> ECONOMY_REFUND
    register house account -> ECONOMY_ADMIN
    system (actor_id=None) -> allowed for server-driven flows (scheduler, bots)

Casino / RP-token contract (the ONLY bridge between XEL and imaginary tokens):
    buy tokens    -> buy_rp_tokens()  = economy hold()      (XEL -> escrow)
    refund tokens -> refund_rp_tokens()= economy release_hold()  (escrow -> player)
    winnings/rake -> settle_rp_tokens()= economy settle_hold()   (escrow -> house)
    pay winnings  -> payout_rp_tokens()= economy transfer(apply_fee=False)
                                    (house -> player, inverse of settle)

All money-mutating calls are idempotent through their ``reference_id`` (the
deterministic ledger transaction_id rule from Economy 2.0). House accounts are
backed by a non-playable service character, so external systems never pick an
arbitrary player as "the house".
"""

from typing import Optional, List, Dict, Any

from database.database import DB
from services.permissions import PERMISSION_SERVICE, Permission
from services.economy_service import ECONOMY_SERVICE, TransactionType

# Stable handle of the world boss reward treasury. Every boss kill mints its
# reward pool into this house and pays contributors from it (see BossService).
WORLD_BOSS_TREASURY = "world:bosses"


class BankService:
    def __init__(self):
        pass

    # ------------------------------------------------------------------ #
    # Permission helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _owns(actor_id: int, character_id: int) -> bool:
        row = DB.fetchone(
            "SELECT telegram_id FROM characters WHERE id = ?", (character_id,)
        )
        return bool(row and row["telegram_id"] == actor_id)

    @staticmethod
    def _has(actor_id: int, permission: Permission) -> bool:
        return PERMISSION_SERVICE.has_permission(actor_id, permission)

    def _can_view(self, character_id: int, viewer_id: Optional[int]) -> bool:
        if viewer_id is None:
            return True  # system/internal read
        if self._owns(viewer_id, character_id):
            return True
        return self._has(viewer_id, Permission.ECONOMY_VIEW_ALL)

    def _can_hold(self, character_id: int, actor_id: Optional[int]) -> bool:
        """Casino hold/settle may be executed by the operator (ECONOMY_HOLD)
        or by the account owner themselves (wager on own balance)."""
        if actor_id is None:
            return False
        if self._has(actor_id, Permission.ECONOMY_HOLD):
            return True
        return self._owns(actor_id, character_id)

    # ------------------------------------------------------------------ #
    # Read side
    # ------------------------------------------------------------------ #

    def get_account(self, character_id: int, viewer_id: Optional[int] = None) -> Optional[Any]:
        if not self._can_view(character_id, viewer_id):
            return None
        return ECONOMY_SERVICE.get_account(character_id)

    def get_balance(self, character_id: int, viewer_id: Optional[int] = None) -> int:
        if not self._can_view(character_id, viewer_id):
            return 0
        return ECONOMY_SERVICE.get_balance(character_id)

    def get_held_balance(self, character_id: int, viewer_id: Optional[int] = None) -> int:
        if not self._can_view(character_id, viewer_id):
            return 0
        return ECONOMY_SERVICE.get_held_balance(character_id)

    def get_available_balance(self, character_id: int, viewer_id: Optional[int] = None) -> int:
        if not self._can_view(character_id, viewer_id):
            return 0
        return ECONOMY_SERVICE.get_available_balance(character_id)

    def get_statement(
        self, character_id: int, viewer_id: Optional[int] = None, limit: int = 50,
    ) -> List[Dict[str, Any]]:
        if not self._can_view(character_id, viewer_id):
            return []
        return ECONOMY_SERVICE.get_ledger(character_id, limit)

    def get_transaction_history(
        self, character_id: int, viewer_id: Optional[int] = None, limit: int = 10,
    ) -> List[Dict[str, Any]]:
        if not self._can_view(character_id, viewer_id):
            return []
        return ECONOMY_SERVICE.get_transactions(character_id, min(limit, 50))

    def describe_hold(self, reference_id: str, viewer_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        row = DB.fetchone(
            "SELECT * FROM account_holds WHERE hold_id = ?", (f"hold:{reference_id}",)
        )
        if not row:
            return None
        if viewer_id is not None and not self._has(viewer_id, Permission.ECONOMY_HOLD):
            if not self._owns(viewer_id, row["character_id"]):
                return None
        return dict(row)

    def list_player_holds(
        self, character_id: int, viewer_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Open escrows for a character (casino cash-out enumeration). Only the
        account owner or an ECONOMY_VIEW_ALL holder may list."""
        if not self._can_view(character_id, viewer_id):
            return []
        rows = ECONOMY_SERVICE.get_holds(character_id, status="held")
        return [
            {
                "reference_id": r["reference_id"] or r["hold_id"],
                "amount": r["amount"],
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]

    # ------------------------------------------------------------------ #
    # Account management
    # ------------------------------------------------------------------ #

    def create_account(self, character_id: int, actor_id: int) -> tuple[bool, str, Optional[int]]:
        if not self._has(actor_id, Permission.ECONOMY_ACCOUNT_CREATE):
            return False, "شما اجازه ایجاد حساب بانکی را ندارید", None
        account_id = ECONOMY_SERVICE.get_or_create_account(character_id)
        if not account_id:
            return False, "حساب یافت نشد", None
        return True, "حساب بانکی آماده است", account_id

    # ------------------------------------------------------------------ #
    # Money movement (rewards / admin / transfers)
    # ------------------------------------------------------------------ #

    def deposit(
        self,
        character_id: int,
        amount: int,
        reason: str,
        reference_id: str,
        actor_id: Optional[int] = None,
        transaction_type: TransactionType = TransactionType.OTHER,
        reference_type: str = None,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        """Credit XEL to an account. GM/ADMIN rewards and server-driven flows;
        ``actor_id=None`` marks a system deposit (scheduler, bot payouts)."""
        if actor_id is not None:
            if not (self._has(actor_id, Permission.ECONOMY_REWARD)
                    or self._has(actor_id, Permission.ECONOMY_ADMIN)):
                return False, "شما اجازه واریز وجوه را ندارید", 0
        return ECONOMY_SERVICE.deposit(
            character_id, amount, transaction_type, reason,
            reference_id=reference_id, reference_type=reference_type,
            admin_id=actor_id, metadata=metadata,
        )

    def withdraw(
        self,
        character_id: int,
        amount: int,
        reason: str,
        reference_id: str,
        actor_id: int,
        reference_type: str = None,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        if not self._has(actor_id, Permission.ECONOMY_ADMIN):
            return False, "شما اجازه برداشت از حساب را ندارید", 0
        return ECONOMY_SERVICE.withdraw(
            character_id, amount, TransactionType.ADMIN_REMOVE, reason,
            reference_id=reference_id, reference_type=reference_type,
            admin_id=actor_id, metadata=metadata,
        )

    def transfer(
        self,
        from_character_id: int,
        to_character_id: int,
        amount: int,
        reason: str,
        reference_id: str,
        actor_id: int,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str]:
        """Self-service transfer (sender owns the account) or an admin transfer."""
        if self._has(actor_id, Permission.ECONOMY_TRANSFER) and self._owns(actor_id, from_character_id):
            pass
        elif self._has(actor_id, Permission.ECONOMY_ADMIN):
            pass
        else:
            return False, "شما اجازه انتقال وجه را ندارید"
        return ECONOMY_SERVICE.transfer(
            from_character_id, to_character_id, amount, reason,
            actor_id=actor_id, reference_id=reference_id, metadata=metadata,
        )

    def reward(
        self,
        character_id: int,
        amount: int,
        reason: str,
        reference_id: str,
        gm_id: int,
        reference_type: str = "REWARD",
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        return ECONOMY_SERVICE.grant_reward(
            character_id, amount, reason, gm_id,
            reference_id=reference_id, reference_type=reference_type,
            metadata=metadata,
        )

    def void_transaction(
        self,
        character_id: int,
        amount: int,
        reason: str,
        original_reference: str,
        admin_id: int,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        """Void/reverse an earlier movement: credits an idempotent REFUND entry
        keyed ``refund:{original_reference}`` so a double void never pays twice."""
        return ECONOMY_SERVICE.refund(
            character_id, amount, reason, original_reference,
            admin_id=admin_id, metadata=metadata,
        )

    # ------------------------------------------------------------------ #
    # House accounts (casino tables, event organizers, central bank)
    # ------------------------------------------------------------------ #

    def register_house(
        self, house_id: str, actor_id: int, display_name: str = None,
    ) -> tuple[bool, str, Optional[Dict[str, Any]]]:
        """Create a house account backed by a non-playable service character.
        ``house_id`` is the stable external handle (e.g. 'casino:poker')."""
        if not self._has(actor_id, Permission.ECONOMY_ADMIN):
            return False, "شما اجازه افتتاح حساب سازمانی را ندارید", None
        if not house_id:
            return False, "شناسه‌ی خانه یافت نشد", None

        house = self.get_house(house_id, viewer_id=actor_id)
        if house is not None:
            return False, "این حساب سازمانی قبلاً افتتاح شده است", house

        house = self._register_house_impl(house_id, display_name, actor_id)
        if not house:
            return False, "حساب سازمانی یافت نشد", None
        return True, f"حساب سازمانی {house['display_name']} افتتاح شد", house

    def ensure_house(
        self, house_id: str, display_name: str = None,
    ) -> Optional[Dict[str, Any]]:
        """Idempotent, permission-free house registration for server-driven
        flows (boss payouts fund the world treasury house, so no player/admin
        actor exists at that point). Returns the existing house if present."""
        if not house_id:
            return None
        existing = self.get_house(house_id, viewer_id=None)
        if existing is not None:
            return existing
        return self._register_house_impl(house_id, display_name, None)

    def _register_house_impl(
        self, house_id: str, display_name: str, actor_id: Optional[int],
    ) -> Optional[Dict[str, Any]]:
        """House creation body shared by the admin and the system paths."""
        display_name = display_name or house_id
        with DB.transaction() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT 1 FROM bank_house_accounts WHERE house_id = ?", (house_id,)
            )
            if cur.fetchone() is not None:
                return None

            seq = cur.execute("SELECT COUNT(*) AS c FROM bank_house_accounts").fetchone()["c"]
            sys_uid = -(20000 + int(seq))
            cur.execute(
                "INSERT OR IGNORE INTO users (telegram_id, first_name, username) VALUES (?, ?, ?)",
                (sys_uid, f"BANK::{display_name}", f"house_{house_id}"),
            )
            cur.execute(
                "INSERT INTO characters (telegram_id, name, race_id, specialization_id, is_active) "
                "VALUES (?, ?, 'Human', 'Warrior', 0)",
                (sys_uid, f"H-{house_id}"),
            )
            char_id = cur.lastrowid
            account_id = ECONOMY_SERVICE.get_or_create_account(char_id, conn)
            if not account_id:
                return None

            cur.execute(
                "INSERT INTO bank_house_accounts (house_id, display_name, character_id, account_id, created_by) "
                "VALUES (?, ?, ?, ?, ?)",
                (house_id, display_name, char_id, account_id, actor_id),
            )

        return self.get_house(house_id, viewer_id=actor_id)

    def get_house(self, house_id: str, viewer_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        if viewer_id is not None and not self._has(viewer_id, Permission.ECONOMY_VIEW_ALL):
            return None
        row = DB.fetchone(
            """
            SELECT h.*, a.balance, a.total_income, a.total_expenses
            FROM bank_house_accounts h
            JOIN accounts a ON a.id = h.account_id
            WHERE h.house_id = ?
            """,
            (house_id,),
        )
        return dict(row) if row else None

    def get_house_balance(self, house_id: str, viewer_id: Optional[int] = None) -> int:
        house = self.get_house(house_id, viewer_id=viewer_id)
        return house["balance"] if house else 0

    def list_houses(self, viewer_id: Optional[int] = None) -> List[Dict[str, Any]]:
        if viewer_id is not None and not self._has(viewer_id, Permission.ECONOMY_VIEW_ALL):
            return []
        rows = DB.fetchall(
            """
            SELECT h.house_id, h.display_name, a.balance, a.total_income, a.total_expenses
            FROM bank_house_accounts h
            JOIN accounts a ON a.id = h.account_id
            ORDER BY h.id
            """
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ #
    # World treasury (boss reward house)
    # ------------------------------------------------------------------ #

    def get_world_treasury_panel(
        self, viewer_id: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """Admin-facing overview of the ``world:bosses`` reward house: house
        totals, per-boss funding vs payouts and the latest ledger flows.
        Returns None when the house has never been funded or the viewer lacks
        ECONOMY_VIEW_ALL."""
        house = self.get_house(WORLD_BOSS_TREASURY, viewer_id=viewer_id)
        if not house:
            return None
        account_id = house["account_id"]

        fundings = DB.fetchall(
            """
            SELECT amount, reason, reference_id, created_at
            FROM transactions
            WHERE to_account_id = ? AND transaction_type = 'boss_reward'
            ORDER BY id DESC
            """,
            (account_id,),
        )
        payouts = DB.fetchall(
            """
            SELECT t.amount, t.reference_id, t.created_at, c.name AS receiver
            FROM transactions t
            JOIN accounts a ON a.id = t.to_account_id
            JOIN characters c ON c.id = a.character_id
            WHERE t.from_account_id = ? AND t.transaction_type = 'transfer_sent'
            ORDER BY t.id DESC
            """,
            (account_id,),
        )

        by_boss = {}
        for row in fundings:
            key = self._boss_key_from_ref(row["reference_id"])
            if not key:
                continue
            bucket = by_boss.setdefault(
                key, {"boss_key": key, "kills": 0, "funded": 0, "paid_out": 0}
            )
            bucket["kills"] += 1
            bucket["funded"] += int(row["amount"])
        for row in payouts:
            key = self._boss_key_from_ref(row["reference_id"])
            if not key:
                continue
            bucket = by_boss.get(key)
            if bucket is not None:
                bucket["paid_out"] += abs(int(row["amount"]))

        return {
            "house": house,
            "by_boss": sorted(by_boss.values(), key=lambda b: -b["funded"]),
            "funding": [dict(r) for r in fundings],
            "payouts": [dict(r) for r in payouts],
        }

    @staticmethod
    def _boss_key_from_ref(reference_id: Optional[str]) -> Optional[str]:
        """Extract the boss key from a reward/fund reference ``boss:{key}:...``."""
        if not reference_id:
            return None
        parts = reference_id.split(":")
        if len(parts) >= 2 and parts[0] == "boss":
            return parts[1]
        return None

    # ------------------------------------------------------------------ #
    # Casino RP-token contract
    # ------------------------------------------------------------------ #

    def buy_rp_tokens(
        self,
        character_id: int,
        xel_amount: int,
        reference_id: str,
        actor_id: Optional[int] = None,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        """Buy imaginary RP tokens: XEL is carved out of liquid balance into a
        deterministic escrow (hold). The token credit itself is the casino's
        bookkeeping; the bank only ever records the XEL hold."""
        if not self._can_hold(character_id, actor_id):
            return False, "شما اجازه مسدودسازی وجه را ندارید", 0
        return ECONOMY_SERVICE.hold(
            character_id, xel_amount, reference_id,
            reason="casino:buy_rp_tokens", actor_id=actor_id,
            reference_type="CASINO",
            metadata={"op": "buy_rp_tokens", **(metadata or {})},
        )

    def refund_rp_tokens(
        self,
        reference_id: str,
        amount: int = None,
        actor_id: Optional[int] = None,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        """Refund tokens: return the escrowed XEL to the player (release_hold).
        ``amount`` may limit the release to a partial refund (hold stays open)."""
        holder = self.describe_hold(reference_id, viewer_id=actor_id)
        if not holder:
            return False, "مسدودی یافت نشد", 0
        if actor_id is None or not (self._has(actor_id, Permission.ECONOMY_HOLD)
                                    or self._owns(actor_id, holder["character_id"])):
            return False, "شما اجازه آزادسازی این مسدودی را ندارید", 0
        return ECONOMY_SERVICE.release_hold(
            reference_id, amount=amount, actor_id=actor_id,
            reason="casino:refund_rp_tokens",
            metadata={"op": "refund_rp_tokens", "partial": amount is not None,
                      **(metadata or {})},
        )

    def settle_rp_tokens(
        self,
        reference_id: str,
        house_id: str,
        amount: int = None,
        actor_id: Optional[int] = None,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        """Settle a wager to the house: escrowed XEL pays the casino house
        account (winnings/table rake fund). ``amount`` may limit the payment to
        a partial settle; only an operator may settle."""
        house = self.get_house(house_id, viewer_id=actor_id)
        if not house:
            return False, "حساب سازمانی یافت نشد", 0
        holder = self.describe_hold(reference_id, viewer_id=actor_id)
        if not holder:
            return False, "مسدودی یافت نشد", 0
        if actor_id is None or not self._has(actor_id, Permission.ECONOMY_HOLD):
            return False, "شما اجازه تسویه مسدودی را ندارید", 0
        return ECONOMY_SERVICE.settle_hold(
            reference_id, house["character_id"], amount=amount,
            reason="casino:settle_rp_tokens",
            actor_id=actor_id, reference_type="CASINO",
        )

    def payout_rp_tokens(
        self,
        house_id: str,
        character_id: int,
        amount: int,
        reference_id: str,
        actor_id: Optional[int] = None,
        metadata: Dict[str, Any] = None,
    ) -> tuple[bool, str, int]:
        """Pay winnings OUT of the house account into a player's character
        (the inverse of settle). Idempotent through ``reference_id``; only an
        ECONOMY_HOLD operator may move house funds, and only an existing house
        with sufficient balance can pay."""
        house = self.get_house(house_id, viewer_id=actor_id)
        if not house:
            return False, "حساب سازمانی یافت نشد", 0
        if actor_id is None or not self._has(actor_id, Permission.ECONOMY_HOLD):
            return False, "شما اجازه پرداخت از خانه را ندارید", 0
        if amount <= 0:
            return False, "مبلغ باید مثبت باشد", 0
        if house["balance"] < amount:
            return False, "موجودی خانه کافی نیست", 0
        ok, message = ECONOMY_SERVICE.transfer(
            house["character_id"], character_id, amount,
            reason="casino:payout_rp_tokens", actor_id=actor_id,
            reference_id=reference_id,
            metadata={"op": "payout_rp_tokens", **(metadata or {})},
            apply_fee=False,
        )
        return ok, message, amount

    # ------------------------------------------------------------------ #
    # Market / stats
    # ------------------------------------------------------------------ #

    def get_market_stats(self, viewer_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        if viewer_id is not None and not self._has(viewer_id, Permission.ECONOMY_VIEW_ALL):
            return None
        stats = ECONOMY_SERVICE.get_economy_stats()
        stats["houses"] = [h["house_id"] for h in self.list_houses(viewer_id=viewer_id)]
        return stats

    def get_admin_economy_overview(
        self, viewer_id: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """Admin-facing bank/market overview: economy circulation plus every
        house account with its current balance."""
        if viewer_id is not None and not self._has(viewer_id, Permission.ECONOMY_VIEW_ALL):
            return None
        market = ECONOMY_SERVICE.get_economy_stats()
        houses = self.list_houses(viewer_id=viewer_id)
        return {"market": market, "houses": houses}


BANK_SERVICE = BankService()


def format_admin_economy_overview(data: Dict[str, Any]) -> str:
    """Markdown text for the admin bank/market overview."""
    market = data["market"]
    houses = data["houses"]
    lines = [
        "💰 **نمای کلی بانک**",
        "",
        "**محیط نقدی:**",
        "   در گردش: {0:,} XEL".format(int(market["total_circulation"])),
        "   مسدود (escrow): {0:,} XEL".format(int(market["total_held"])),
    ]
    if market.get("richest_character"):
        lines.append(
            "   ثروتمندترین: {0} ({1:,} XEL)".format(
                market["richest_character"], int(market["richest_balance"])
            )
        )
    lines += [
        "",
        "**صندوق‌های سازمانی ({0}):**".format(len(houses)),
    ]
    if not houses:
        lines.append("   (صندوقی ثبت نشده)")
    shown = houses[:12]
    for h in shown:
        lines.append(
            "   • `{0}` — {1:,} XEL".format(h["house_id"], int(h["balance"]))
        )
    if len(houses) > len(shown):
        lines.append("   …و {0} صندوق دیگر".format(len(houses) - len(shown)))
    return "\n".join(lines)


def format_world_treasury_panel(panel: Dict[str, Any]) -> str:
    """Markdown text for the admin world-treasury view."""
    house = panel["house"]
    lines = [
        "🏛 **خزانه پاداش باس**",
        "",
        "• شناسه سرویس: `{0}`".format(house["house_id"]),
        "• موجودی: **{0:,} XEL**".format(int(house["balance"])),
        "• درآمد کل: {0:,} XEL".format(int(house["total_income"])),
        "• هزینه کل: {0:,} XEL".format(int(house["total_expenses"])),
        "",
        "**پرونده هر باس:**",
    ]
    if not panel["by_boss"]:
        lines.append("• (هنوز صندوقی ثبت نشده)")
    for bucket in panel["by_boss"]:
        lines.append(
            "• کد {0}: {1} کشتار | صندوق {2:,} | پرداخت {3:,}".format(
                bucket["boss_key"],
                bucket["kills"],
                int(bucket["funded"]),
                int(bucket["paid_out"]),
            )
        )

    inflow = panel["funding"][:6]
    if inflow:
        lines += ["", "**آخرین ورودی صندوق:**"]
        for row in inflow:
            lines.append(
                "+ {0:,} XEL ({1})".format(int(row["amount"]), row["reference_id"] or "-")
            )
    outflow = panel["payouts"][:6]
    if outflow:
        lines += ["", "**آخرین پرداخت‌ها:**"]
        for row in outflow:
            lines.append(
                "- {0:,} XEL ← {1} ({2})".format(
                    abs(int(row["amount"])), row["receiver"], row["reference_id"] or "-"
                )
            )
    return "\n".join(lines)