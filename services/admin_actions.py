"""Admin Action Framework (Phase A) + built-in actions.

Invariant:

    Telegram Handler
         ↓
    AdminActionService
         ↓
    Permission + Validation + Confirmation
         ↓
    Domain Service (owns its transaction / RESOURCE_LOCK)
         ↓
    Audit Log (success + failure)

Rules:
- Actions never touch the DB directly for writes; the mutation is always
  delegated to the owning domain service (inventory/economy/character).
- Every action carries its own independent Permission.
- Every action requires a non-empty ``reason``.
- Every action requires a unique ``reference_id``; apply() is idempotent on
  the (action, reference_id) pair recorded in audit_logs.
- Confirmation: prepare() only validates; the Telegram layer shows a preview
  and apply(token) performs the mutation. Pending confirmations expire.
- Failures are machine-readable: AdminActionError(code, message).
- The action serializes on the target resource with RESOURCE_LOCK before
  applying, so no read-check-then-write race.
"""

import secrets
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from database.database import DB
from services.locking import RESOURCE_LOCK
from services.logging_service import LOGGER
from services.permissions import PERMISSION_SERVICE, Permission
from config.game_config import STATS_CONFIG


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class AdminActionError(Exception):
    """Machine-readable error for admin actions."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Pending confirmation
# ---------------------------------------------------------------------------

PENDING_TTL_SECONDS = 900  # 15 minutes


@dataclass
class PendingAction:
    token: str
    action_id: str
    actor_id: int
    target: Dict[str, Any]
    params: Dict[str, Any]
    reason: str
    reference_id: str
    created_at: float = field(default_factory=time.time)
    confirm_count: int = 0


# ---------------------------------------------------------------------------
# Action base class
# ---------------------------------------------------------------------------

class AdminActionBase(ABC):
    """Every concrete admin action subclasses this."""

    action_id: str = ""
    label: str = ""
    permission: Optional[Permission] = None
    target_type: str = ""  # "character" / "user" / "item" ...
    requires_confirmation: bool = True
    destructive: bool = False  # irreversible → double confirmation

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        """Validate / normalise target_spec → canonical dict.

        Raises AdminActionError on invalid targets.
        """
        raise AdminActionError("TARGET_INVALID", "هدف نامعتبر است")

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Validate / normalise action params → canonical dict.

        ``target`` (already validated) lets params be checked against the
        resolved entity. Raises AdminActionError on invalid params.
        """
        raise AdminActionError("PARAMS_INVALID", "پارامتر نامعتبر است")

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Read-only snapshot of the current state before (or after) apply."""
        return None

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        """Human-readable preview for Telegram confirmation."""
        return f"{self.label} → {target}"

    @abstractmethod
    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Call the owning domain service.

        Returns a dict with at least ``{"note": "..."}``.
        Raises AdminActionError on domain-level rejection.
        """


# ---------------------------------------------------------------------------
# Action: Grant Item
# ---------------------------------------------------------------------------

def _resolve_character_target(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Shared target validation: character must exist."""
    from services.character_service import CHARACTER_SERVICE

    raw = spec.get("character_id")
    if raw is None:
        raise AdminActionError("TARGET_INVALID", "character_id الزامی است")
    try:
        cid = int(raw)
    except (TypeError, ValueError):
        raise AdminActionError("TARGET_INVALID", "character_id نامعتبر است")
    char = CHARACTER_SERVICE.get_character(cid)
    if char is None:
        raise AdminActionError("TARGET_NOT_FOUND", "کاراکتر یافت نشد")
    return {"character_id": char.id, "character_name": char.name}


class AwardItemAction(AdminActionBase):
    """Give an item to a character via INVENTORY_SERVICE.add_item."""

    action_id = "award_item"
    label = "افزودن آیتم"
    permission = Permission.ADMIN_ITEM_GRANT
    target_type = "character"
    requires_confirmation = True

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        return _resolve_character_target(spec)

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        from services.inventory_service import INVENTORY_SERVICE

        item_id = str(params.get("item_id") or "").strip()
        if not item_id:
            raise AdminActionError("ITEM_REQUIRED", "item_id الزامی است")
        item = INVENTORY_SERVICE.get_item(item_id)
        if item is None:
            raise AdminActionError("ITEM_NOT_FOUND", "آیتم یافت نشد")

        raw_qty = params.get("quantity", 1)
        try:
            qty = int(raw_qty)
        except (TypeError, ValueError):
            raise AdminActionError("QUANTITY_INVALID", "تعداد نامعتبر است")
        if qty < 1 or qty > 1_000_000:
            raise AdminActionError("QUANTITY_INVALID", "تعداد باید بین ۱ تا ۱۰۰۰۰۰۰ باشد")

        if not item.stackable:
            if qty > 1:
                raise AdminActionError(
                    "QUANTITY_LIMIT",
                    "این آیتم انباشت‌پذیر نیست؛ حداکثر ۱ عدد",
                )
        else:
            if qty > item.max_stack:
                raise AdminActionError(
                    "QUANTITY_EXCEEDS_MAX_STACK",
                    f"حداکثر انباشت این آیتم {item.max_stack} است",
                )

        return {"item_id": item_id, "quantity": qty, "item_name": item.name}

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        cid = target["character_id"]
        item_id = params["item_id"]
        row = DB.fetchone(
            "SELECT COALESCE(SUM(quantity), 0) AS total "
            "FROM inventories WHERE character_id = ? AND item_id = ?",
            (cid, item_id),
        )
        return {"total_quantity": row["total"]}

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        return (
            f"🎁 افزودن آیتم\n"
            f"کاراکتر: {target['character_name']} ({target['character_id']})\n"
            f"آیتم: {params['item_name']} ({params['item_id']})\n"
            f"تعداد: {params['quantity']}\n"
            f"دلیل: {reason}"
        )

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.inventory_service import INVENTORY_SERVICE

        cid = target["character_id"]
        item_id = params["item_id"]
        qty = params["quantity"]

        ok, msg = INVENTORY_SERVICE.add_item(cid, item_id, qty)
        if not ok:
            raise AdminActionError("ACTION_REJECTED", msg)

        after = self.snapshot(target, params)
        return {"note": msg, "new_value": after}


# ---------------------------------------------------------------------------
# Action: Remove Item
# ---------------------------------------------------------------------------

class RemoveItemAction(AdminActionBase):
    """Remove an item from a character via INVENTORY_SERVICE.

    Precise targeting: an optional ``inventory_id`` names the exact instance
    (stack); without it the first unequipped stack is used. Equipped instances
    are never removed. Destructive (irreversible) → double confirmation.
    """

    action_id = "remove_item"
    label = "حذف آیتم"
    permission = Permission.ADMIN_ITEM_REMOVE
    target_type = "character"
    requires_confirmation = True
    destructive = True

    MAX_REMOVE = 1_000_000

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        return _resolve_character_target(spec)

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        from services.inventory_service import INVENTORY_SERVICE

        item_id = str(params.get("item_id") or "").strip()
        if not item_id:
            raise AdminActionError("ITEM_REQUIRED", "item_id الزامی است")
        item = INVENTORY_SERVICE.get_item(item_id)
        if item is None:
            raise AdminActionError("ITEM_NOT_FOUND", "آیتم یافت نشد")

        raw_qty = params.get("quantity", 1)
        try:
            qty = int(raw_qty)
        except (TypeError, ValueError):
            raise AdminActionError("QUANTITY_INVALID", "تعداد نامعتبر است")
        if qty < 1 or qty > self.MAX_REMOVE:
            raise AdminActionError(
                "QUANTITY_INVALID",
                f"تعداد باید بین ۱ تا {self.MAX_REMOVE:,.0f} باشد",
            )

        inventory_id = params.get("inventory_id")
        inv_id = None
        if inventory_id not in (None, ""):
            try:
                inv_id = int(inventory_id)
            except (TypeError, ValueError):
                raise AdminActionError(
                    "INVENTORY_INSTANCE_INVALID", "شناسه instance نامعتبر است"
                )
            row = DB.fetchone(
                "SELECT * FROM inventories WHERE id = ?",
                (inv_id,),
            )
            if row is None:
                raise AdminActionError(
                    "INVENTORY_INSTANCE_NOT_FOUND",
                    "این instance در انبار یافت نشد",
                )
            if row["character_id"] != target["character_id"]:
                raise AdminActionError(
                    "INVENTORY_INSTANCE_WRONG_OWNER",
                    "این instance متعلق به این کاراکتر نیست",
                )
            if row["item_id"] != item_id:
                raise AdminActionError(
                    "INVENTORY_INSTANCE_ITEM_MISMATCH",
                    "آیتم مشخص‌شده با این instance مغایرت دارد",
                )
            if row["is_equipped"]:
                raise AdminActionError(
                    "INVENTORY_INSTANCE_EQUIPPED",
                    "این آیتم مجهز است؛ ابتدا جدا کنید",
                )
            if qty > row["quantity"]:
                raise AdminActionError(
                    "QUANTITY_EXCEEDS_OWNED",
                    f"تعداد کافی نیست (دارید: {row['quantity']})",
                )
        else:
            total_row = DB.fetchone(
                "SELECT COALESCE(SUM(quantity), 0) AS total "
                "FROM inventories WHERE character_id = ? AND item_id = ? "
                "AND is_equipped = 0",
                (target["character_id"], item_id),
            )
            total = total_row["total"] if total_row else 0
            if total <= 0:
                raise AdminActionError(
                    "INSUFFICIENT_INVENTORY",
                    "کاراکتر این آیتم را در انبار ندارد",
                )
            if qty > total:
                raise AdminActionError(
                    "QUANTITY_EXCEEDS_OWNED",
                    f"تعداد کافی نیست (دارید: {total})",
                )

        return {
            "item_id": item_id,
            "quantity": qty,
            "item_name": item.name,
            "inventory_id": inv_id,
        }

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        row = DB.fetchone(
            "SELECT COALESCE(SUM(quantity), 0) AS total "
            "FROM inventories WHERE character_id = ? AND item_id = ?",
            (target["character_id"], params["item_id"]),
        )
        return {"total_quantity": row["total"]}

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        instance = (
            f"\ninstance: {params['inventory_id']}"
            if params.get("inventory_id")
            else "\ninstance: اولین استک نامجهز"
        )
        return (
            f"🗑 حذف آیتم (برگشت‌ناپذیر)\n"
            f"کاراکتر: {target['character_name']} ({target['character_id']})\n"
            f"آیتم: {params['item_name']} ({params['item_id']})\n"
            f"تعداد: {params['quantity']}"
            f"{instance}\n"
            f"دلیل: {reason}"
        )

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.inventory_service import INVENTORY_SERVICE

        cid = target["character_id"]
        qty = params["quantity"]

        if params.get("inventory_id"):
            ok, msg = INVENTORY_SERVICE.remove_item_from_instance(
                cid, params["inventory_id"], qty
            )
        else:
            ok, msg = INVENTORY_SERVICE.remove_item(
                cid, params["item_id"], qty
            )
        if not ok:
            raise AdminActionError("ACTION_REJECTED", msg)

        return {"note": msg, "new_value": self.snapshot(target, params)}


# ---------------------------------------------------------------------------
# Action: Grant XEL
# ---------------------------------------------------------------------------

class GrantXelAction(AdminActionBase):
    """Credit XEL to a character via BANK_SERVICE.deposit (Economy 2.0).

    The mutation goes through the domain credit API only — the admin layer
    never directly mutates accounts or the ledger.
    """

    action_id = "grant_xel"
    label = "افزودن XEL"
    permission = Permission.ADMIN_XEL_GRANT
    target_type = "character"
    requires_confirmation = True

    MAX_GRANT = 1_000_000_000

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        return _resolve_character_target(spec)

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        raw_amount = params.get("amount")
        try:
            amount = int(raw_amount)
        except (TypeError, ValueError):
            raise AdminActionError("AMOUNT_INVALID", "مبلغ نامعتبر است")
        if amount < 1 or amount > self.MAX_GRANT:
            raise AdminActionError(
                "AMOUNT_INVALID",
                f"مبلغ باید بین ۱ تا {self.MAX_GRANT:,.0f} XEL باشد",
            )
        return {"amount": amount}

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        from services.economy_service import ECONOMY_SERVICE

        return {"balance": ECONOMY_SERVICE.get_balance(target["character_id"])}

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        return (
            f"💰 افزودن XEL\n"
            f"کاراکتر: {target['character_name']} ({target['character_id']})\n"
            f"مبلغ: {params['amount']:,} XEL\n"
            f"دلیل: {reason}"
        )

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.bank_service import BANK_SERVICE
        from services.economy_service import TransactionType

        cid = target["character_id"]
        amount = params["amount"]

        ok, msg, balance = BANK_SERVICE.deposit(
            cid,
            amount,
            reason,
            reference_id,
            actor_id=actor_id,
            transaction_type=TransactionType.ADMIN_ADD,
            reference_type="ADMIN_GRANT",
        )
        if not ok:
            raise AdminActionError("ACTION_REJECTED", msg)

        return {"note": msg, "new_value": {"balance": balance}}


# ---------------------------------------------------------------------------
# Action: Revive Character
# ---------------------------------------------------------------------------

class ReviveCharacterAction(AdminActionBase):
    """Restore a dead character to full HP/Stamina/Mana via CHARACTER_SERVICE.

    Only dead characters may be revived; death_count is a lifetime counter and
    is preserved. Restorative (not destructive) → single confirmation.
    """

    action_id = "revive_character"
    label = "احیا کاراکتر"
    permission = Permission.ADMIN_CHARACTER_REVIVE
    target_type = "character"
    requires_confirmation = True

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        from services.character_service import CHARACTER_SERVICE

        target = _resolve_character_target(spec)
        char = CHARACTER_SERVICE.get_character(target["character_id"])
        if char is None or not char.combat_state.is_dead:
            raise AdminActionError(
                "CHARACTER_NOT_DEAD",
                "فقط کاراکتر مرده قابل احیا است",
            )
        return target

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        return {}

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        from services.character_service import CHARACTER_SERVICE

        char = CHARACTER_SERVICE.get_character(target["character_id"])
        if char is None:
            return None
        cs = char.combat_state
        return {
            "is_dead": cs.is_dead,
            "hp": cs.hp,
            "max_hp": cs.max_hp,
            "current_stamina": cs.current_stamina,
            "current_mana": cs.current_mana,
            "death_count": cs.death_count,
        }

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        return (
            f"🕊️ احیای کاراکتر\n"
            f"کاراکتر: {target['character_name']} ({target['character_id']})\n"
            f"این کاراکتر کشته شده است و به حالت کامل بازگردانده می‌شود\n"
            f"دلیل: {reason}"
        )

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.character_service import CHARACTER_SERVICE

        cid = target["character_id"]

        # Defense-in-depth: state may change between preview and confirm.
        char = CHARACTER_SERVICE.get_character(cid)
        if char is None:
            raise AdminActionError("TARGET_NOT_FOUND", "کاراکتر یافت نشد")
        if not char.combat_state.is_dead:
            raise AdminActionError(
                "CHARACTER_NOT_DEAD",
                "فقط کاراکتر مرده قابل احیا است",
            )

        try:
            result = CHARACTER_SERVICE.revive_character(cid)
        except ValueError as exc:
            raise AdminActionError("ACTION_REJECTED", str(exc))

        return {
            "note": "کاراکتر احیا شد و به حالت کامل بازگشت",
            "new_value": result["after"],
        }


# ---------------------------------------------------------------------------
# Action: Modify Stats
# ---------------------------------------------------------------------------

class ModifyStatsAction(AdminActionBase):
    """Bounded change to a single character stat via CHARACTER_SERVICE.

    Delta must be a non-zero integer within [-100, 100]; the resulting value
    clamps at 0. Destructive (permanently changes power stats) → double
    confirmation. Full before/after stat block is captured for the audit.
    """

    action_id = "modify_stats"
    label = "تغییر استت"
    permission = Permission.ADMIN_STATS_MODIFY
    target_type = "character"
    requires_confirmation = True
    destructive = True

    MAX_DELTA = 100

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        return _resolve_character_target(spec)

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        stat = str(params.get("stat") or "").strip()
        if stat not in STATS_CONFIG:
            raise AdminActionError(
                "STAT_INVALID", "استت نامعتبر است",
            )

        raw_delta = params.get("delta")
        try:
            delta = int(raw_delta)
        except (TypeError, ValueError):
            raise AdminActionError("DELTA_INVALID", "مقدار تغییر نامعتبر است")
        if delta == 0 or abs(delta) > self.MAX_DELTA:
            raise AdminActionError(
                "DELTA_INVALID",
                f"مقدار تغییر باید بین -{self.MAX_DELTA} و {self.MAX_DELTA} باشد (به‌جز صفر)",
            )

        return {"stat": stat, "delta": delta}

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        from services.character_service import CHARACTER_SERVICE

        char = CHARACTER_SERVICE.get_character(target["character_id"])
        if char is None:
            return None
        return {
            "stats": char.stats.to_dict(),
            "hp": char.combat_state.hp,
            "max_hp": char.combat_state.max_hp,
        }

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        from services.character_service import CHARACTER_SERVICE

        stat = params["stat"]
        delta = params["delta"]
        char = CHARACTER_SERVICE.get_character(target["character_id"])
        current = char.stats.get(stat) if char else 0
        target_value = max(0, current + delta)
        return (
            f"📊 تغییر استت\n"
            f"کاراکتر: {target['character_name']} ({target['character_id']})\n"
            f"استت: {STATS_CONFIG[stat].name} ({stat})\n"
            f"مقدار: {current} → {target_value} ({delta:+d})\n"
            f"دلیل: {reason}"
        )

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.character_service import CHARACTER_SERVICE

        cid = target["character_id"]
        ok, msg, detail = CHARACTER_SERVICE.modify_character_stat(
            cid, params["stat"], params["delta"], actor_id, reason,
        )
        if not ok:
            raise AdminActionError("ACTION_REJECTED", msg)

        return {"note": msg, "new_value": detail}


# ---------------------------------------------------------------------------
# Action: Bump Rules Version
# ---------------------------------------------------------------------------

class BumpRulesVersionAction(AdminActionBase):
    """Declare a rules version bump in the rules registry.

    The mutation goes through RULES_SERVICE.register_version, which records
    the version under the signature of the code currently running. Re-declaring
    an existing version overwrites its recorded signature/notes (the registry
    mirrors reality) → destructive (double confirmation). Mandatory notes come
    from the action ``reason``.
    """

    action_id = "bump_rules_version"
    label = "ثبت نسخه قوانین"
    permission = Permission.ADMIN_CONFIG
    target_type = "system"
    requires_confirmation = True
    destructive = True

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        return {"resource": "rules_registry"}

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        raw_version = params.get("version")
        try:
            version = int(raw_version)
        except (TypeError, ValueError):
            raise AdminActionError("VERSION_INVALID", "نسخه نامعتبر است")
        if version < 1:
            raise AdminActionError(
                "VERSION_INVALID", "نسخه باید عدد صحیح مثبت باشد"
            )
        return {"version": version}

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        version = params["version"]
        row = DB.fetchone(
            "SELECT version, signature, notes FROM rules_registry WHERE version = ?",
            (version,),
        )
        if row is None:
            return {"version": version, "present": False}
        return {
            "version": version,
            "present": True,
            "signature": row["signature"],
            "notes": row["notes"],
        }

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        from config.game_config import rules_signature

        return (
            f"📜 ثبت نسخه قوانین\n"
            f"نسخه: {params['version']}\n"
            f"امضا (کد در حال اجرا): {rules_signature()}\n"
            f"یادداشت: {reason}"
        )

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.rules_service import RULES_SERVICE

        result = RULES_SERVICE.register_version(
            params["version"], notes=reason, actor_id=actor_id
        )
        return {
            "note": (
                f"قوانین v{result['version']} ثبت شد "
                f"(created={result['created']}, "
                f"signature_changed={result['signature_changed']})"
            ),
            "new_value": result,
        }


# ---------------------------------------------------------------------------
# Action: Set Region Nexus State
# ---------------------------------------------------------------------------

class SetRegionNexusStateAction(AdminActionBase):
    """Adjust a region's world/Nexus state (nexus activity, corruption level,
    threat level).

    The mutation runs through REGION_SERVICE.set_region_nexus_state, which
    owns the per-region lock and the world log entry. Only the fields provided
    in params change; every field is bounded (0-100 ints, catalog threat
    names). The change is a mutable world-state edit — readable, reversible,
    non-destructive, so it needs a single confirmation.
    """

    action_id = "set_region_state"
    label = "تغییر وضعیت نکسوس منطقه"
    permission = Permission.WORLD_REGION_MANAGE
    target_type = "region"
    requires_confirmation = True
    destructive = False

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        from services.region_service import REGION_SERVICE

        region_key = spec.get("region_id")
        region = REGION_SERVICE.get_region(region_key) if region_key else None
        if not region:
            raise AdminActionError("REGION_NOT_FOUND", "منطقه یافت نشد")
        return {"region_id": region_key, "region_name": region["name"]}

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        from services.region_service import THREAT_LEVELS

        cleaned: Dict[str, Any] = {}

        activity = params.get("nexus_activity")
        if activity is not None:
            try:
                activity = int(activity)
            except (TypeError, ValueError):
                raise AdminActionError(
                    "NEXUS_ACTIVITY_INVALID", "فعالیت نکسوس نامعتبر است"
                )
            if not (0 <= activity <= 100):
                raise AdminActionError(
                    "NEXUS_ACTIVITY_INVALID",
                    "فعالیت نکسوس باید بین ۰ تا ۱۰۰ باشد",
                )
            cleaned["nexus_activity"] = activity

        corruption = params.get("corruption_level")
        if corruption is not None:
            try:
                corruption = int(corruption)
            except (TypeError, ValueError):
                raise AdminActionError(
                    "CORRUPTION_INVALID", "سطح فساد نامعتبر است"
                )
            if not (0 <= corruption <= 100):
                raise AdminActionError(
                    "CORRUPTION_INVALID", "سطح فساد باید بین ۰ تا ۱۰۰ باشد"
                )
            cleaned["corruption_level"] = corruption

        threat = params.get("threat_level")
        if threat is not None:
            if threat not in THREAT_LEVELS:
                raise AdminActionError(
                    "THREAT_INVALID", "سطح تهدید نامعتبر است"
                )
            cleaned["threat_level"] = threat

        if not cleaned:
            raise AdminActionError(
                "NEXUS_STATE_REQUIRED",
                "حداقل یکی از فیلدها (فعالیت/فساد/تهدید) لازم است",
            )
        return cleaned

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        from services.region_service import REGION_SERVICE

        region = REGION_SERVICE.get_region(target["region_id"])
        if not region:
            return None
        return {
            "region_id": target["region_id"],
            "nexus_activity": int(region["nexus_activity"] or 0),
            "corruption_level": int(region["corruption_level"] or 0),
            "threat_level": region["threat_level"] or "safe",
        }

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        from services.region_service import REGION_SERVICE

        region = REGION_SERVICE.get_region(target["region_id"])
        current = {
            "nexus_activity": int(region["nexus_activity"] or 0),
            "corruption_level": int(region["corruption_level"] or 0),
            "threat_level": region["threat_level"] or "safe",
        }
        lines = [
            "🌌 تغییر وضعیت نکسوس منطقه",
            "منطقه: {0} ({1})".format(
                target["region_name"], target["region_id"]
            ),
        ]
        for fld, label in (
            ("nexus_activity", "فعالیت نکسوس"),
            ("corruption_level", "فساد"),
            ("threat_level", "تهدید"),
        ):
            if fld in params:
                lines.append(
                    "{0}: {1} → {2}".format(
                        label, current[fld], params[fld]
                    )
                )
        lines.append("دلیل: {0}".format(reason))
        return "\n".join(lines)

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.region_service import REGION_SERVICE

        ok, msg, detail = REGION_SERVICE.set_region_nexus_state(
            target["region_id"],
            actor_id=actor_id,
            reason=reason,
            **params,
        )
        if not ok:
            raise AdminActionError("ACTION_REJECTED", msg)
        return {"note": msg, "new_value": detail}


# ---------------------------------------------------------------------------
# Action: Close Rift
# ---------------------------------------------------------------------------

class CloseRiftAction(AdminActionBase):
    """Close an active rift, halting nexarian spawns and corruption output.

    Goes through RIFT_SERVICE.close_rift, which rejects closed/sealed rifts.
    Non-destructive (single confirmation): a closed rift could theoretically
    be re-opened by a future domain method, so it doesn't require the double
    confirm gate.
    """

    action_id = "close_rift"
    label = "بستن شکاف"
    permission = Permission.WORLD_NEXUS_MANAGE
    target_type = "rift"
    requires_confirmation = True
    destructive = False

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        from services.rift_service import RIFT_SERVICE

        rift_id_raw = spec.get("rift_id")
        try:
            rift_id = int(rift_id_raw)
        except (TypeError, ValueError):
            raise AdminActionError("RIFT_ID_INVALID", "شناسه شکاف نامعتبر است")
        rift = RIFT_SERVICE.get_rift(rift_id)
        if not rift:
            raise AdminActionError("RIFT_NOT_FOUND", "شکاف یافت نشد")
        if rift["status"] in ("closed", "sealed"):
            raise AdminActionError(
                "RIFT_NOT_CLOSABLE", "شکاف از قبل بسته/مهر شده"
            )
        return {"rift_id": rift_id, "rift_name": rift["name"]}

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        return {}

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        from services.rift_service import RIFT_SERVICE

        rift = RIFT_SERVICE.get_rift(target["rift_id"])
        if not rift:
            return None
        return {
            "rift_id": target["rift_id"],
            "status": rift["status"],
            "region_id": rift["region_id"],
            "name": rift["name"],
        }

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        from services.rift_service import RIFT_SERVICE

        rift = RIFT_SERVICE.get_rift(target["rift_id"])
        status = rift["status"] if rift else "?"
        return (
            f"🌀 بستن شکاف\n"
            f"شکاف: {target['rift_name']} (#{target['rift_id']})\n"
            f"منطقه: {rift['region_id'] if rift else '?'}\n"
            f"وضعیت فعلی: {status} → closed\n"
            f"دلیل: {reason}"
        )

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.rift_service import RIFT_SERVICE

        ok, msg = RIFT_SERVICE.close_rift(target["rift_id"])
        if not ok:
            raise AdminActionError("ACTION_REJECTED", msg)
        return {"note": msg}


# ---------------------------------------------------------------------------
# Action: Seal Rift
# ---------------------------------------------------------------------------

class SealRiftAction(AdminActionBase):
    """Permanently seal a rift.  A sealed rift cannot be re-opened; this is
    the terminal state of the rift lifecycle and as such is marked destructive
    (double confirmation).

    Accepts active *or* closed rifts (any non-sealed status), since the domain
    method already allows sealing from closed.
    """

    action_id = "seal_rift"
    label = "مهر کردن شکاف"
    permission = Permission.WORLD_NEXUS_MANAGE
    target_type = "rift"
    requires_confirmation = True
    destructive = True

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        from services.rift_service import RIFT_SERVICE

        rift_id_raw = spec.get("rift_id")
        try:
            rift_id = int(rift_id_raw)
        except (TypeError, ValueError):
            raise AdminActionError("RIFT_ID_INVALID", "شناسه شکاف نامعتبر است")
        rift = RIFT_SERVICE.get_rift(rift_id)
        if not rift:
            raise AdminActionError("RIFT_NOT_FOUND", "شکاف یافت نشد")
        if rift["status"] == "sealed":
            raise AdminActionError(
                "RIFT_ALREADY_SEALED", "شکاف از قبل مهر شده"
            )
        return {"rift_id": rift_id, "rift_name": rift["name"]}

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        return {}

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        from services.rift_service import RIFT_SERVICE

        rift = RIFT_SERVICE.get_rift(target["rift_id"])
        if not rift:
            return None
        return {
            "rift_id": target["rift_id"],
            "status": rift["status"],
            "region_id": rift["region_id"],
            "name": rift["name"],
        }

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        from services.rift_service import RIFT_SERVICE

        rift = RIFT_SERVICE.get_rift(target["rift_id"])
        status = rift["status"] if rift else "?"
        return (
            f"🔒 مهر کردن شکاف\n"
            f"شکاف: {target['rift_name']} (#{target['rift_id']})\n"
            f"منطقه: {rift['region_id'] if rift else '?'}\n"
            f"وضعیت فعلی: {status} → sealed\n"
            f"دلیل: {reason}"
        )

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.rift_service import RIFT_SERVICE

        ok, msg = RIFT_SERVICE.seal_rift(target["rift_id"])
        if not ok:
            raise AdminActionError("ACTION_REJECTED", msg)
        return {"note": msg}


# ---------------------------------------------------------------------------
# Action: Respawn Boss
# ---------------------------------------------------------------------------

class RespawnBossAction(AdminActionBase):
    """Force-respawn a catalog boss at full HP (active immediately).

    Delegates to BOSS_SERVICE.spawn, which holds the per-boss lock and resets
    participant reward claims so kills after the respawn pay out again — the
    same mechanic the sweeper uses. Non-destructive (single confirmation).
    """

    action_id = "respawn_boss"
    label = "بازظهور باس"
    permission = Permission.WORLD_NEXUS_MANAGE
    target_type = "boss"
    requires_confirmation = True
    destructive = False

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        from services.boss_service import BOSS_SERVICE

        boss_key = spec.get("boss_key")
        boss = BOSS_SERVICE.get_boss(boss_key) if boss_key else None
        if not boss:
            raise AdminActionError("BOSS_NOT_FOUND", "باس یافت نشد")
        return {"boss_key": boss_key, "boss_name": boss["name"]}

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        return {}

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        from services.boss_service import BOSS_SERVICE

        boss = BOSS_SERVICE.get_boss(target["boss_key"])
        if not boss:
            return None
        return {
            "boss_key": target["boss_key"],
            "status": boss["status"],
            "current_hp": boss["current_hp"],
            "max_hp": boss["max_hp"],
        }

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        return (
            f"🌀 بازظهور باس\n"
            f"باس: {target['boss_name']} ({target['boss_key']})\n"
            f"نتیجه: فعال با سلامتی کامل\n"
            f"دلیل: {reason}"
        )

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.boss_service import BOSS_SERVICE

        ok, msg = BOSS_SERVICE.spawn(target["boss_key"], actor_id)
        if not ok:
            raise AdminActionError("ACTION_REJECTED", msg)
        return {"note": msg}


# ---------------------------------------------------------------------------
# Action: Defeat Boss (no reward)
# ---------------------------------------------------------------------------

class DefeatBossAction(AdminActionBase):
    """Defeat a boss without distributing rewards (triage/test tool).

    Delegates to BOSS_SERVICE.force_kill → _do_defeat(distribute=False). This
    advances world state: the boss is marked defeated, its respawn timer is
    scheduled and its permanent kill count increments (which can unlock the
    next region for progression), so it is destructive (double confirmation).
    Only an *active* boss may be defeated this way.
    """

    action_id = "defeat_boss"
    label = "شکست باس (بدون پاداش)"
    permission = Permission.WORLD_NEXUS_MANAGE
    target_type = "boss"
    requires_confirmation = True
    destructive = True

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        from services.boss_service import BOSS_SERVICE

        boss_key = spec.get("boss_key")
        boss = BOSS_SERVICE.get_boss(boss_key) if boss_key else None
        if not boss:
            raise AdminActionError("BOSS_NOT_FOUND", "باس یافت نشد")
        if boss["status"] != "active" or int(boss["current_hp"] or 0) <= 0:
            raise AdminActionError("BOSS_NOT_ACTIVE", "باس در حال حاضر فعال نیست")
        return {"boss_key": boss_key, "boss_name": boss["name"]}

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        return {}

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        from services.boss_service import BOSS_SERVICE

        boss = BOSS_SERVICE.get_boss(target["boss_key"])
        if not boss:
            return None
        return {
            "boss_key": target["boss_key"],
            "status": boss["status"],
            "current_hp": boss["current_hp"],
            "max_hp": boss["max_hp"],
            "kill_count": boss["kill_count"],
        }

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        return (
            f"💀 شکست باس (بدون پاداش)\n"
            f"باس: {target['boss_name']} ({target['boss_key']})\n"
            f"نتیجه: defeated — بدون توزیع پاداش\n"
            f"دلیل: {reason}"
        )

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.boss_service import BOSS_SERVICE

        ok, msg = BOSS_SERVICE.force_kill(target["boss_key"], actor_id)
        if not ok:
            raise AdminActionError("ACTION_REJECTED", msg)
        return {"note": msg}


# ---------------------------------------------------------------------------
# Action: Create World Event
# ---------------------------------------------------------------------------

class CreateWorldEventAction(AdminActionBase):
    """Register a new world/nation event (nexus_surge, rift_opening,
    corruption_spread, festival, crisis).  The row is created in the
    ``scheduled`` status through WORLD_EVENT_SERVICE.create_event.
    Non-destructive (single confirmation).
    """

    action_id = "create_world_event"
    label = "ثبت رویداد دنیا"
    permission = Permission.WORLD_EVENT_CREATE
    target_type = "world_event"
    requires_confirmation = True
    destructive = False

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        return {"resource": "world_events"}

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        from services.world_event_service import EVENT_TYPES
        from services.region_service import REGION_SERVICE

        event_type = (params.get("event_type") or "").strip()
        if event_type not in EVENT_TYPES:
            raise AdminActionError(
                "EVENT_TYPE_INVALID", "نوع رویداد نامعتبر است"
            )

        name = (params.get("name") or "").strip()
        if not name:
            raise AdminActionError(
                "EVENT_NAME_REQUIRED", "نام رویداد الزامی است"
            )

        cleaned: Dict[str, Any] = {
            "event_type": event_type,
            "name": name,
        }

        region_id = params.get("region_id")
        if region_id is not None:
            region = REGION_SERVICE.get_region(str(region_id))
            if not region:
                raise AdminActionError(
                    "EVENT_REGION_NOT_FOUND", "منطقه یافت نشد"
                )
            cleaned["region_id"] = str(region_id)

        description = params.get("description")
        if description is not None:
            cleaned["description"] = str(description)

        effects = params.get("effects")
        if effects is not None:
            if not isinstance(effects, dict):
                raise AdminActionError(
                    "EVENT_EFFECTS_INVALID", "اثرات باید یک شیء JSON باشند"
                )
            cleaned["effects"] = effects

        for key in ("start_time", "end_time"):
            value = params.get(key)
            if value is not None:
                cleaned[key] = str(value).strip() or None

        return cleaned

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        row = DB.fetchone(
            "SELECT id, event_type, name, region_id, status, start_time, "
            "end_time FROM world_events "
            "WHERE event_type = ? AND name = ? ORDER BY id DESC LIMIT 1",
            (params["event_type"], params["name"]),
        )
        if row is None:
            return {"present": False}
        return dict(row) | {"present": True}

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        region = params.get("region_id", "سراسری")
        lines = [
            "📅 ثبت رویداد دنیا",
            "نوع: {0}".format(params["event_type"]),
            "نام: {0}".format(params["name"]),
            "منطقه: {0}".format(region),
        ]
        if params.get("description"):
            lines.append("توضیح: {0}".format(params["description"]))
        if params.get("start_time") or params.get("end_time"):
            lines.append(
                "بازه: {0} → {1}".format(
                    params.get("start_time") or "—",
                    params.get("end_time") or "—",
                )
            )
        lines.append("دلیل: {0}".format(reason))
        return "\n".join(lines)

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.world_event_service import WORLD_EVENT_SERVICE

        ok, msg, event_id = WORLD_EVENT_SERVICE.create_event(
            params["event_type"],
            params["name"],
            actor_id,
            reason=reason,
            region_id=params.get("region_id"),
            description=params.get("description"),
            effects=params.get("effects"),
            start_time=params.get("start_time"),
            end_time=params.get("end_time"),
        )
        if not ok:
            raise AdminActionError("ACTION_REJECTED", msg)
        return {"note": msg, "new_value": {"event_id": event_id}}


# ---------------------------------------------------------------------------
# Action: Cancel World Event
# ---------------------------------------------------------------------------

class CancelWorldEventAction(AdminActionBase):
    """Cancel a scheduled/active world event.  A cancelled event is a soft
    state change (a replacement can be created), so it is non-destructive and
    needs a single confirmation.
    """

    action_id = "cancel_world_event"
    label = "لغو رویداد دنیا"
    permission = Permission.WORLD_EVENT_CREATE
    target_type = "world_event"
    requires_confirmation = True
    destructive = False

    def validate_target(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        from services.world_event_service import WORLD_EVENT_SERVICE

        event_id_raw = spec.get("event_id")
        try:
            event_id = int(event_id_raw)
        except (TypeError, ValueError):
            raise AdminActionError(
                "EVENT_ID_INVALID", "شناسه رویداد نامعتبر است"
            )
        event = WORLD_EVENT_SERVICE._row(event_id)
        if not event:
            raise AdminActionError("EVENT_NOT_FOUND", "رویداد یافت نشد")
        if event["status"] in ("cancelled", "completed"):
            raise AdminActionError(
                "EVENT_NOT_CANCELLABLE", "رویداد از قبل لغو/تکمیل شده است"
            )
        return {"event_id": event_id, "event_name": event["name"]}

    def validate_params(
        self, params: Dict[str, Any], target: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        return {}

    def snapshot(
        self, target: Dict[str, Any], params: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        from services.world_event_service import WORLD_EVENT_SERVICE

        event = WORLD_EVENT_SERVICE._row(target["event_id"])
        if not event:
            return None
        return {
            "event_id": target["event_id"],
            "event_type": event["event_type"],
            "name": event["name"],
            "region_id": event["region_id"],
            "status": event["status"],
        }

    def preview(
        self, target: Dict[str, Any], params: Dict[str, Any], reason: str
    ) -> str:
        from services.world_event_service import WORLD_EVENT_SERVICE

        event = WORLD_EVENT_SERVICE._row(target["event_id"])
        status = event["status"] if event else "?"
        return (
            f"🚫 لغو رویداد دنیا\n"
            f"رویداد: {target['event_name']} (#{target['event_id']})\n"
            f"نوع: {event['event_type'] if event else '?'}\n"
            f"وضعیت فعلی: {status} → cancelled\n"
            f"دلیل: {reason}"
        )

    def apply(
        self,
        actor_id: int,
        target: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        from services.world_event_service import WORLD_EVENT_SERVICE

        ok, msg, updated = WORLD_EVENT_SERVICE.cancel_event(
            target["event_id"], actor_id, reason=reason
        )
        if not ok:
            raise AdminActionError("ACTION_REJECTED", msg)
        return {
            "note": msg,
            "new_value": {
                "status": updated["status"] if updated else "cancelled",
            },
        }


# ---------------------------------------------------------------------------
# Action registry
# ---------------------------------------------------------------------------

ACTION_REGISTRY: Dict[str, AdminActionBase] = {}


def register_action(action: AdminActionBase) -> None:
    ACTION_REGISTRY[action.action_id] = action


def get_action(action_id: str) -> Optional[AdminActionBase]:
    return ACTION_REGISTRY.get(action_id)


# Register the built-in actions.
register_action(AwardItemAction())
register_action(GrantXelAction())
register_action(RemoveItemAction())
register_action(ReviveCharacterAction())
register_action(ModifyStatsAction())
register_action(BumpRulesVersionAction())
register_action(SetRegionNexusStateAction())
register_action(CloseRiftAction())
register_action(SealRiftAction())
register_action(RespawnBossAction())
register_action(DefeatBossAction())
register_action(CreateWorldEventAction())
register_action(CancelWorldEventAction())


# ---------------------------------------------------------------------------
# AdminActionService — prepare / apply / cancel
# ---------------------------------------------------------------------------

class AdminActionService:
    """Central coordinator for admin mutations."""

    def __init__(self):
        self._pending: Dict[str, PendingAction] = {}

    # -- permission check ---------------------------------------------------

    @staticmethod
    def _target_id(target: Dict[str, Any]) -> str:
        """Stable audit/lock id for a prepared action target."""
        return str(
            target.get("character_id")
            or target.get("telegram_id")
            or target.get("item_id")
            or target.get("region_id")
            or target.get("rift_id")
            or target.get("boss_key")
            or ""
        )

    @staticmethod
    def _check_permission(viewer_id: int, action: AdminActionBase) -> None:
        if action.permission is None:
            return
        if not PERMISSION_SERVICE.has_permission(viewer_id, action.permission):
            raise AdminActionError(
                "ACTION_PERMISSION_DENIED",
                "دسترسی لازم برای این عملیات را ندارید",
            )

    # -- prepare (validate + store pending) ---------------------------------

    def prepare(
        self,
        viewer_id: int,
        action_id: str,
        target_spec: Dict[str, Any],
        params: Dict[str, Any],
        reason: str,
        reference_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Validate everything, store a pending confirmation, return preview."""

        action = get_action(action_id)
        if action is None:
            raise AdminActionError(
                "ACTION_NOT_FOUND", "عملیات یافت نشد"
            )

        self._check_permission(viewer_id, action)

        if not reason or not str(reason).strip():
            raise AdminActionError(
                "REASON_REQUIRED", "دلیل اجرای عملیات الزامی است"
            )

        ref = str(reference_id or "").strip()
        if not ref:
            raise AdminActionError(
                "REFERENCE_REQUIRED", "reference_id الزامی است"
            )

        target = action.validate_target(target_spec)
        nparams = action.validate_params(params, target)

        if action.requires_confirmation:
            token = secrets.token_hex(8)
            pending = PendingAction(
                token=token,
                action_id=action.action_id,
                actor_id=viewer_id,
                target=target,
                params=nparams,
                reason=str(reason).strip(),
                reference_id=ref,
            )
            self._pending[token] = pending
            return {
                "status": "pending",
                "token": token,
                "action_id": action.action_id,
                "label": action.label,
                "destructive": bool(action.destructive),
                "target": target,
                "params": nparams,
                "reason": pending.reason,
                "reference_id": ref,
                "preview": action.preview(target, nparams, pending.reason),
            }

        return {
            "status": "ready",
            "action_id": action.action_id,
            "label": action.label,
            "target": target,
            "params": nparams,
        }

    # -- apply (execute the mutation) ---------------------------------------

    def apply(
        self, token: str, viewer_id: int
    ) -> Dict[str, Any]:
        """Execute a previously prepared and confirmed action."""

        pending = self._pending.get(token)
        if pending is None:
            raise AdminActionError(
                "CONFIRMATION_NOT_FOUND", "تأییدیه یافت نشد یا منقضی شده است"
            )

        if time.time() - pending.created_at > PENDING_TTL_SECONDS:
            self._pending.pop(token, None)
            raise AdminActionError(
                "CONFIRMATION_EXPIRED", "تأییدیه منقضی شده است"
            )

        if pending.actor_id != viewer_id:
            raise AdminActionError(
                "CONFIRMATION_ACTOR_MISMATCH",
                "فقط شخص درخواست‌دهنده می‌تواند تأیید کند",
            )

        action = get_action(pending.action_id)
        if action is None:
            raise AdminActionError(
                "ACTION_NOT_FOUND", "عملیات یافت نشد"
            )

        self._check_permission(viewer_id, action)

        # Idempotency short-circuit: a success row for this action+reference
        # means the mutation already ran — never re-apply, whatever the press.
        if self._already_applied(action.action_id, pending.reference_id):
            return {
                "status": "duplicate",
                "reference_id": pending.reference_id,
                "message": (
                    "این عملیات قبلاً با همین reference_id ثبت شده است"
                ),
            }

        # Destructive actions need two confirmation presses.
        if action.destructive and pending.confirm_count < 1:
            pending.confirm_count += 1
            return {
                "status": "needs_second_confirm",
                "reference_id": pending.reference_id,
                "message": "برای تأیید نهایی دوباره دکمه تأیید را بزنید",
            }

        # Consume the pending confirmation exactly once.
        self._pending.pop(token, None)

        return self._run(action, pending, viewer_id)

    @staticmethod
    def _already_applied(action_id: str, reference_id: str) -> bool:
        prev = DB.fetchone(
            "SELECT success FROM audit_logs "
            "WHERE action = ? AND reference_id = ? AND success = 1 LIMIT 1",
            (f"admin.{action_id}", reference_id),
        )
        return prev is not None

    def _run(
        self,
        action: AdminActionBase,
        pending: PendingAction,
        viewer_id: int,
    ) -> Dict[str, Any]:
        """Idempotency check → lock → snapshot → apply → audit."""

        # Idempotency: has a *success* audit row for this action+reference?
        if self._already_applied(action.action_id, pending.reference_id):
            return {
                "status": "duplicate",
                "reference_id": pending.reference_id,
                "message": (
                    "این عملیات قبلاً با همین reference_id ثبت شده است"
                ),
            }

        target = pending.target
        params = pending.params
        lock_key = (
            "admin",
            f"{action.action_id}:{action.target_type}:{self._target_id(target)}",
        )

        with RESOURCE_LOCK.locked(lock_key):
            before = action.snapshot(target, params)

            try:
                with DB.transaction():
                    result = action.apply(
                        viewer_id, target, params, pending.reason,
                        pending.reference_id,
                    )
            except AdminActionError as exc:
                self._audit_failure(
                    action, pending, viewer_id, exc.code, exc.message
                )
                raise
            except Exception as exc:
                code = "ACTION_EXECUTION_FAILED"
                msg = str(exc)
                self._audit_failure(action, pending, viewer_id, code, msg)
                raise AdminActionError(code, f"اجرای اکشن ناموفق بود: {msg}")

            after = action.snapshot(target, params)
            self._audit_success(action, pending, viewer_id, before, after)

        return {
            "status": "applied",
            "note": result.get("note", ""),
            "reference_id": pending.reference_id,
            "target": target,
            "before": before,
            "after": after,
        }

    # -- cancel -------------------------------------------------------------

    def cancel(self, token: str, viewer_id: int) -> Dict[str, Any]:
        pending = self._pending.pop(token, None)
        if pending is None:
            raise AdminActionError(
                "CONFIRMATION_NOT_FOUND", "تأییدیه یافت نشد یا قبلاً لغو شده است"
            )
        if pending.actor_id != viewer_id:
            raise AdminActionError(
                "CONFIRMATION_ACTOR_MISMATCH",
                "فقط شخص درخواست‌دهنده می‌تواند لغو کند",
            )
        return {"status": "cancelled", "reference_id": pending.reference_id}

    # -- audit helpers ------------------------------------------------------

    @staticmethod
    def _audit_success(
        action: AdminActionBase,
        pending: PendingAction,
        viewer_id: int,
        before: Optional[Dict[str, Any]],
        after: Optional[Dict[str, Any]],
    ) -> None:
        target_id = AdminActionService._target_id(pending.target)
        LOGGER.audit(
            action=f"admin.{action.action_id}",
            actor_id=viewer_id,
            target_type=action.target_type,
            target_id=target_id,
            old_value=before,
            new_value=after,
            reason=pending.reason,
            reference_id=pending.reference_id,
            success=True,
            params=pending.params,
        )

    @staticmethod
    def _audit_failure(
        action: AdminActionBase,
        pending: PendingAction,
        viewer_id: int,
        code: str,
        message: str,
    ) -> None:
        target_id = AdminActionService._target_id(pending.target)
        LOGGER.audit(
            action=f"admin.{action.action_id}",
            actor_id=viewer_id,
            target_type=action.target_type,
            target_id=target_id,
            reason=pending.reason,
            reference_id=pending.reference_id,
            success=False,
            params=pending.params,
            error_code=code,
            error_message=message,
        )


ADMIN_ACTIONS = AdminActionService()
