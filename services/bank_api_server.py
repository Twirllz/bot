"""Local HTTP JSON Bank API (Bank API -> Casino/Poker phase).

A stdlib-only ``ThreadingHTTPServer`` in the Core process that serves the Bank
API to sibling processes on the loopback interface - exelia-casino first, later
World/Nexus. Protocol:

    POST /v1/bank
    {
      "token": "<shared secret>",
      "method": "buy_tokens",
      "params": {"character_id": 42, ...}
    }

Security model (scoped service identity, NOT owner):

    EXELIA_BANK_API_TOKEN        ->  transport auth only (constant-time compare)
    EXELIA_BANK_API_OPERATOR
        _TELEGRAM_ID             ->  service account running every call
                                    (Role.CASINO with ECONOMY_VIEW_ALL + ECONOMY_HOLD)
    EXELIA_BANK_API_SCOPES       ->  the ONLY methods the token may invoke
    EXELIA_BANK_API_HOUSE_ID     ->  the only house the operator may settle into

A leaked token therefore performs the casino's identity with casino-scoped
permissions - it can never transfer XEL between players, withdraw balances,
register houses or read the market as if it were the owner.

Machine-readable errors:

    {"ok": false, "code": "INSUFFICIENT_BALANCE", "message": "...", "data": null}

with the appropriate HTTP status (400/401/403/404/409/413/415/422/500).

Hardening: body capped at 64 KiB, Content-Type must be application/json,
per-request socket timeout, loopback-only binding (127.0.0.1).
"""

import hmac
import json
import threading
from enum import Enum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Set

from config.settings import CONFIG
from services.bank_service import BANK_SERVICE
from services.character_service import CHARACTER_SERVICE
from services.logging_service import LOGGER

MAX_REQUEST_BODY = 64 * 1024  # 64 KiB
REQUEST_TIMEOUT_SECONDS = 15.0
ALLOWED_CONTENT_TYPE = "application/json"


# --------------------------------------------------------------------------- #
# Scopes
# --------------------------------------------------------------------------- #

class Scope(str, Enum):
    """API scopes. A token only reaches methods mapped to a granted scope."""
    RESOLVE = "resolve"
    BALANCE = "balance"
    HELD = "held"
    LIST_HOLDS = "list_holds"
    BUY = "buy"
    REFUND = "refund"
    SETTLE = "settle"
    HOUSE_BALANCE = "house_balance"
    # Administrative operations - NOT granted to the casino service token.
    TRANSFER = "transfer"
    REGISTER_HOUSE = "register_house"
    HOUSES = "houses"
    MARKET = "market"
    PAYOUT = "payout"


METHOD_SCOPE: Dict[str, Scope] = {
    "resolve_character": Scope.RESOLVE,
    "balance": Scope.BALANCE,
    "held": Scope.HELD,
    "list_holds": Scope.LIST_HOLDS,
    "buy_tokens": Scope.BUY,
    "refund_tokens": Scope.REFUND,
    "settle_tokens": Scope.SETTLE,
    "house_balance": Scope.HOUSE_BALANCE,
    "payout_tokens": Scope.PAYOUT,
    "transfer": Scope.TRANSFER,
    "register_house": Scope.REGISTER_HOUSE,
    "houses": Scope.HOUSES,
    "market": Scope.MARKET,
}

ALL_SCOPES: Set[Scope] = set(Scope)

# Default token scope: the casino operator contract. Anything not listed here
# (transfer, register_house, market, ...) is UNREACHABLE with a default token.
DEFAULT_SCOPES: Set[Scope] = {
    Scope.RESOLVE,
    Scope.BALANCE,
    Scope.HELD,
    Scope.LIST_HOLDS,
    Scope.BUY,
    Scope.REFUND,
    Scope.SETTLE,
    Scope.HOUSE_BALANCE,
    Scope.PAYOUT,
}


def parse_scopes(raw: str) -> Set[Scope]:
    """Parse a comma-separated scope list. Empty/absent -> DEFAULT_SCOPES;
    any 'all' member -> every scope (local admin tooling)."""
    raw = (raw or "").strip()
    if not raw:
        return set(DEFAULT_SCOPES)
    requested: Set[Scope] = set()
    for part in raw.split(","):
        part = part.strip().lower()
        if not part:
            continue
        if part == "all":
            return set(ALL_SCOPES)
        requested.add(Scope(part))
    return requested


def _scope_for(method: str) -> Optional[Scope]:
    return METHOD_SCOPE.get(method)


# --------------------------------------------------------------------------- #
# Error contract
# --------------------------------------------------------------------------- #

class ErrorCode(str, Enum):
    OK = "OK"
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    CHARACTER_NOT_FOUND = "CHARACTER_NOT_FOUND"
    HOUSE_NOT_FOUND = "HOUSE_NOT_FOUND"
    HOLD_NOT_FOUND = "HOLD_NOT_FOUND"
    DUPLICATE_REFERENCE = "DUPLICATE_REFERENCE"
    HOLD_ALREADY_SETTLED = "HOLD_ALREADY_SETTLED"
    HOLD_ALREADY_RELEASED = "HOLD_ALREADY_RELEASED"
    INSUFFICIENT_BALANCE = "INSUFFICIENT_BALANCE"
    INVALID_AMOUNT = "INVALID_AMOUNT"
    INVALID_JSON = "INVALID_JSON"
    MISSING_PARAMETER = "MISSING_PARAMETER"
    INVALID_PARAMETER = "INVALID_PARAMETER"
    METHOD_NOT_FOUND = "METHOD_NOT_FOUND"
    REQUEST_TOO_LARGE = "REQUEST_TOO_LARGE"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    CANNOT_SETTLE_HOUSE = "CANNOT_SETTLE_HOUSE"
    UNEXPECTED_ERROR = "UNEXPECTED_ERROR"


ERROR_STATUS: Dict[ErrorCode, int] = {
    ErrorCode.OK: 200,
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.CANNOT_SETTLE_HOUSE: 403,
    ErrorCode.CHARACTER_NOT_FOUND: 404,
    ErrorCode.HOUSE_NOT_FOUND: 404,
    ErrorCode.HOLD_NOT_FOUND: 404,
    ErrorCode.METHOD_NOT_FOUND: 404,
    ErrorCode.DUPLICATE_REFERENCE: 409,
    ErrorCode.HOLD_ALREADY_SETTLED: 409,
    ErrorCode.HOLD_ALREADY_RELEASED: 409,
    ErrorCode.INVALID_JSON: 400,
    ErrorCode.MISSING_PARAMETER: 400,
    ErrorCode.INVALID_PARAMETER: 400,
    ErrorCode.INVALID_AMOUNT: 400,
    ErrorCode.REQUEST_TOO_LARGE: 413,
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: 415,
    ErrorCode.INSUFFICIENT_BALANCE: 422,
    ErrorCode.UNEXPECTED_ERROR: 500,
}


def _ok(data: Any = None, message: str = "ok") -> Dict[str, Any]:
    return {"ok": True, "code": None, "message": message, "data": data}


def _err(code: ErrorCode, message: str, data: Any = None) -> Dict[str, Any]:
    return {"ok": False, "code": code.value, "message": message, "data": data}


# --------------------------------------------------------------------------- #
# Transport auth
# --------------------------------------------------------------------------- #

def is_authorized(provided_token: str) -> bool:
    """Constant-time compare against the configured transport token."""
    expected = CONFIG.BANK_API_TOKEN
    if not expected:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), str(provided_token or "").encode("utf-8"))


def _operator() -> Optional[int]:
    return CONFIG.BANK_API_OPERATOR_TELEGRAM_ID


def _has_hold_permission() -> bool:
    """The service identity must actually hold ECONOMY_HOLD to mutate escrows.
    Read-only scopes (balance/held/... ) work without a configured operator."""
    from services.permissions import PERMISSION_SERVICE, Permission
    op = _operator()
    return op is not None and PERMISSION_SERVICE.has_permission(op, Permission.ECONOMY_HOLD)


# --------------------------------------------------------------------------- #
# DB helpers used to produce deterministic machine-readable error codes before
# calling the bank service (the bank service itself stays the source of truth).
# --------------------------------------------------------------------------- #

def _find_hold(reference_id: str):
    from database.database import DB
    return DB.fetchone(
        "SELECT id, character_id, amount, status, reference_id FROM account_holds "
        "WHERE reference_id = ?", (reference_id,),
    )


def _reference_used(reference_id: str) -> bool:
    """A reference is spent once ANY hold row uses it (held/released/settled)."""
    from database.database import DB
    row = DB.fetchone(
        "SELECT 1 FROM account_holds WHERE reference_id = ? LIMIT 1",
        (reference_id,),
    )
    return bool(row)


def _reference_in_ledger(reference_id: str) -> bool:
    """Transfer references live in the ledger, not the holds table."""
    from database.database import DB
    row = DB.fetchone(
        "SELECT 1 FROM ledger_entries WHERE reference_id = ? LIMIT 1",
        (reference_id,),
    )
    return bool(row)


def _resolved_char(params: Dict[str, Any]):
    """Resolve the operation target: character_id wins (the API contract after
    resolve_character); telegram_id is kept for convenience/back-compat."""
    cid = params.get("character_id")
    if cid is not None:
        try:
            cid = int(cid)
        except (TypeError, ValueError):
            return None, _err(ErrorCode.INVALID_PARAMETER, "character_id باید عدد باشد")
        char = CHARACTER_SERVICE.get_character(cid)
        if not char:
            return None, _err(ErrorCode.CHARACTER_NOT_FOUND, "کاراکتر یافت نشد")
        return char, None
    tg = params.get("telegram_id")
    if tg is not None:
        try:
            tg = int(tg)
        except (TypeError, ValueError):
            return None, _err(ErrorCode.INVALID_PARAMETER, "telegram_id باید عدد باشد")
        char = CHARACTER_SERVICE.get_active_character(tg)
        if not char:
            return None, _err(
                ErrorCode.CHARACTER_NOT_FOUND,
                "کاراکتر فعالی برای این کاربر یافت نشد",
            )
        return char, None
    return None, _err(
        ErrorCode.MISSING_PARAMETER,
        "missing parameter: character_id یا telegram_id",
    )


def _require_hold_permission() -> Optional[Dict[str, Any]]:
    if not _has_hold_permission():
        return _err(
            ErrorCode.FORBIDDEN,
            "اپراتور بانک اجازه مدیریت مسدودی ندارد",
        )
    return None


def _check_buy_precondition(reference_id: str, amount: int, available: int):
    if amount <= 0:
        return _err(ErrorCode.INVALID_AMOUNT, "مبلغ باید مثبت باشد")
    if _reference_used(reference_id):
        return _err(ErrorCode.DUPLICATE_REFERENCE, "این reference قبلاً پردازش شده است")
    if available < amount:
        return _err(ErrorCode.INSUFFICIENT_BALANCE, "موجودی کافی نیست")
    return None


def _optional_amount(params: Dict[str, Any]):
    """Parse an optional ``amount``. Returns None when absent, the int value
    when valid, or an error dictionary when present-but-invalid."""
    raw = params.get("amount")
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return _err(ErrorCode.INVALID_PARAMETER, "amount باید عدد باشد")


def _is_error(value) -> bool:
    return isinstance(value, dict) and not value.get("ok", True)


def _check_refund_precondition(reference_id: str, amount=None):
    hold = _find_hold(reference_id)
    if not hold:
        return _err(ErrorCode.HOLD_NOT_FOUND, "مسدودی یافت نشد"), None
    if hold["status"] == "settled":
        return _err(ErrorCode.HOLD_ALREADY_SETTLED, "این مسدودی قبلاً تسویه شده است"), None
    if hold["status"] == "released":
        return _err(ErrorCode.HOLD_ALREADY_RELEASED, "این مسدودی قبلاً آزاد شده است"), None
    if amount is not None:
        if amount <= 0:
            return _err(ErrorCode.INVALID_AMOUNT, "مبلغ باید مثبت باشد"), None
        if amount > hold["amount"]:
            return _err(
                ErrorCode.INVALID_AMOUNT,
                f"مبلغ بیش از باقی‌مانده مسدودی ({hold['amount']}) است",
            ), None
    return None, hold


def _check_settle_precondition(reference_id: str, house_id: str, amount=None):
    if house_id != CONFIG.BANK_API_HOUSE_ID:
        return _err(
            ErrorCode.CANNOT_SETTLE_HOUSE,
            f"تسویه فقط به حساب سازمانی '{CONFIG.BANK_API_HOUSE_ID}' مجاز است",
        ), None
    return _check_refund_precondition(reference_id, amount)


# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #

def dispatch(
    method: str,
    params: Dict[str, Any] = None,
    scopes: Set[Scope] = None,
) -> Dict[str, Any]:
    """Pure dispatch (testable without sockets).

    Authorization is *scoped*: the token may only call methods mapped to a
    granted scope, and escrow mutations additionally require the configured
    service account to hold ECONOMY_HOLD. No call ever runs as the owner.
    """
    params = params or {}
    if scopes is None:
        scopes = parse_scopes(CONFIG.BANK_API_SCOPES)

    scope = _scope_for(method)
    if scope is None:
        return _err(ErrorCode.METHOD_NOT_FOUND, f"method not found: {method}")
    if scope not in scopes:
        return _err(
            ErrorCode.FORBIDDEN,
            f"scope '{scope.value}' not granted to this token",
        )

    op = _operator()

    try:
        # --- Player-facing reads -------------------------------------------
        if method == "resolve_character":
            char, err = _resolved_char(params)
            if err:
                return err
            return _ok({
                "character_id": char.id,
                "name": char.name,
                "balance": BANK_SERVICE.get_balance(char.id, viewer_id=op),
                "held": BANK_SERVICE.get_held_balance(char.id, viewer_id=op),
                "available": BANK_SERVICE.get_available_balance(char.id, viewer_id=op),
            })

        if method == "balance":
            char, err = _resolved_char(params)
            if err:
                return err
            return _ok(BANK_SERVICE.get_balance(char.id, viewer_id=op))

        if method == "held":
            char, err = _resolved_char(params)
            if err:
                return err
            return _ok(BANK_SERVICE.get_held_balance(char.id, viewer_id=op))

        if method == "list_holds":
            char, err = _resolved_char(params)
            if err:
                return err
            return _ok(BANK_SERVICE.list_player_holds(char.id, viewer_id=op))

        # --- Casino operator mutators --------------------------------------
        if method == "buy_tokens":
            err = _require_hold_permission()
            if err:
                return err
            char, err = _resolved_char(params)
            if err:
                return err
            try:
                amount = int(params["amount"])
            except KeyError:
                return _err(ErrorCode.MISSING_PARAMETER, "missing parameter: amount")
            except (TypeError, ValueError):
                return _err(ErrorCode.INVALID_PARAMETER, "amount باید عدد باشد")
            reference_id = str(params.get("reference_id") or "")
            if not reference_id:
                return _err(ErrorCode.MISSING_PARAMETER, "missing parameter: reference_id")
            pre = _check_buy_precondition(
                reference_id, amount,
                BANK_SERVICE.get_balance(char.id, viewer_id=op),
            )
            if pre:
                return pre
            ok, message, held = BANK_SERVICE.buy_rp_tokens(
                char.id, amount, reference_id, actor_id=op,
                metadata={"source": "casino"},
            )
            if not ok:
                return _err(
                    ErrorCode.FORBIDDEN if "اجازه" in message else ErrorCode.UNEXPECTED_ERROR,
                    message,
                )
            return _ok({"held": held}, message)

        if method == "refund_tokens":
            err = _require_hold_permission()
            if err:
                return err
            reference_id = str(params.get("reference_id") or "")
            if not reference_id:
                return _err(ErrorCode.MISSING_PARAMETER, "missing parameter: reference_id")
            amount = _optional_amount(params)
            if _is_error(amount):
                return amount
            pre, _hold = _check_refund_precondition(reference_id, amount)
            if pre:
                return pre
            ok, message, amount = BANK_SERVICE.refund_rp_tokens(
                reference_id, amount=amount, actor_id=op, metadata={"source": "casino"},
            )
            if not ok:
                return _err(
                    ErrorCode.FORBIDDEN if "اجازه" in message else ErrorCode.UNEXPECTED_ERROR,
                    message,
                )
            return _ok({"refunded": amount}, message)

        if method == "settle_tokens":
            err = _require_hold_permission()
            if err:
                return err
            reference_id = str(params.get("reference_id") or "")
            house_id = str(params.get("house_id") or "")
            if not reference_id:
                return _err(ErrorCode.MISSING_PARAMETER, "missing parameter: reference_id")
            if not house_id:
                return _err(ErrorCode.MISSING_PARAMETER, "missing parameter: house_id")
            amount = _optional_amount(params)
            if _is_error(amount):
                return amount
            pre, _hold = _check_settle_precondition(reference_id, house_id, amount)
            if pre:
                return pre
            ok, message, amount = BANK_SERVICE.settle_rp_tokens(
                reference_id, house_id, amount=amount, actor_id=op,
                metadata={"source": "casino"},
            )
            if not ok:
                return _err(
                    ErrorCode.CANNOT_SETTLE_HOUSE if "حساب سازمانی" in message
                    else (ErrorCode.FORBIDDEN if "اجازه" in message else ErrorCode.UNEXPECTED_ERROR),
                    message,
                )
            return _ok({"settled": amount}, message)

        if method == "house_balance":
            house_id = str(params.get("house_id") or "")
            if house_id != CONFIG.BANK_API_HOUSE_ID:
                return _err(
                    ErrorCode.CANNOT_SETTLE_HOUSE,
                    f"دسترسی فقط به حساب سازمانی '{CONFIG.BANK_API_HOUSE_ID}' مجاز است",
                )
            house = BANK_SERVICE.get_house(house_id, viewer_id=op)
            if not house:
                return _err(ErrorCode.HOUSE_NOT_FOUND, "حساب سازمانی یافت نشد")
            return _ok(house["balance"])

        if method == "payout_tokens":
            err = _require_hold_permission()
            if err:
                return err
            char, err = _resolved_char(params)
            if err:
                return err
            house_id = str(params.get("house_id") or "")
            reference_id = str(params.get("reference_id") or "")
            if not house_id:
                return _err(ErrorCode.MISSING_PARAMETER, "missing parameter: house_id")
            if not reference_id:
                return _err(ErrorCode.MISSING_PARAMETER, "missing parameter: reference_id")
            amount = _optional_amount(params)
            if _is_error(amount):
                return amount
            if amount is None:
                return _err(ErrorCode.MISSING_PARAMETER, "missing parameter: amount")
            if amount <= 0:
                return _err(ErrorCode.INVALID_AMOUNT, "مبلغ باید مثبت باشد")
            if house_id != CONFIG.BANK_API_HOUSE_ID:
                return _err(
                    ErrorCode.CANNOT_SETTLE_HOUSE,
                    f"پرداخت فقط از حساب سازمانی '{CONFIG.BANK_API_HOUSE_ID}' مجاز است",
                )
            house = BANK_SERVICE.get_house(house_id, viewer_id=op)
            if not house:
                return _err(ErrorCode.HOUSE_NOT_FOUND, "حساب سازمانی یافت نشد")
            if house["balance"] < amount:
                return _err(ErrorCode.INSUFFICIENT_BALANCE, "موجودی خانه کافی نیست")
            ok, message, paid = BANK_SERVICE.payout_rp_tokens(
                house_id, char.id, amount, reference_id, actor_id=op,
                metadata={"source": "casino"},
            )
            if not ok:
                return _err(
                    ErrorCode.DUPLICATE_REFERENCE if "قبلاً" in message
                    else (ErrorCode.FORBIDDEN if "اجازه" in message else ErrorCode.UNEXPECTED_ERROR),
                    message,
                )
            return _ok({"paid": paid}, message)

        # --- Administrative operations (require an explicit admin scope) ---
        if method == "transfer":
            from_char, err = _resolved_char({
                "character_id": params.get("from_character_id"),
                "telegram_id": params.get("from_telegram_id"),
            })
            if err:
                return err
            to_char, err = _resolved_char({
                "character_id": params.get("to_character_id"),
                "telegram_id": params.get("to_telegram_id"),
            })
            if err:
                return err
            try:
                amount = int(params["amount"])
            except KeyError:
                return _err(ErrorCode.MISSING_PARAMETER, "missing parameter: amount")
            except (TypeError, ValueError):
                return _err(ErrorCode.INVALID_PARAMETER, "amount باید عدد باشد")
            reference_id = params.get("reference_id") or None
            if reference_id and _reference_in_ledger(reference_id):
                return _err(ErrorCode.DUPLICATE_REFERENCE, "این reference قبلاً پردازش شده است")
            ok, message = BANK_SERVICE.transfer(
                from_char.id, to_char.id, amount, str(params.get("reason", "")),
                reference_id=reference_id, actor_id=op,
            )
            if not ok:
                return _err(
                    ErrorCode.DUPLICATE_REFERENCE if "قبلاً" in message else
                    (ErrorCode.INSUFFICIENT_BALANCE if "موجودی کافی نیست" in message else
                     ErrorCode.FORBIDDEN if "اجازه" in message else ErrorCode.UNEXPECTED_ERROR),
                    message,
                )
            return _ok(None, message)

        if method == "register_house":
            ok, message, house = BANK_SERVICE.register_house(
                str(params.get("house_id") or ""), actor_id=op,
                display_name=params.get("display_name"),
            )
            if not ok:
                return _err(
                    ErrorCode.FORBIDDEN if "اجازه" in message else ErrorCode.UNEXPECTED_ERROR,
                    message,
                )
            return _ok(house, message)

        if method == "houses":
            return _ok(BANK_SERVICE.list_houses(viewer_id=op))

        if method == "market":
            data = BANK_SERVICE.get_market_stats(viewer_id=op)
            if data is None:
                return _err(ErrorCode.FORBIDDEN, "دسترسی ندارید")
            return _ok(data)

        return _err(ErrorCode.METHOD_NOT_FOUND, f"method not found: {method}")
    except KeyError as e:
        return _err(ErrorCode.MISSING_PARAMETER, f"missing parameter: {e}")
    except (TypeError, ValueError) as e:
        return _err(ErrorCode.INVALID_PARAMETER, f"invalid parameter: {e}")
    except Exception as e:  # pragma: no cover - defensive
        LOGGER.system(f"Bank API dispatch error: {e}", level="ERROR")
        return _err(ErrorCode.UNEXPECTED_ERROR, f"internal error: {e}")


# --------------------------------------------------------------------------- #
# HTTP transport
# --------------------------------------------------------------------------- #

class BankApiHandler(BaseHTTPRequestHandler):
    server_version = "ExeliaBankAPI/1.0"

    def do_GET(self):  # noqa: N802 (stdlib naming override)
        self._send(405, ErrorCode.FORBIDDEN, "method not allowed")

    def do_POST(self):  # noqa: N802
        self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)
        try:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._drain_available()
                self._send(400, ErrorCode.INVALID_PARAMETER, "invalid Content-Length")
                return

            if self.path.rstrip("/") != "/v1/bank":
                self._drain(length)
                self._send(404, ErrorCode.METHOD_NOT_FOUND, "not found")
                return

            content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if content_type != ALLOWED_CONTENT_TYPE:
                self._drain(length)
                self._send(
                    415, ErrorCode.UNSUPPORTED_MEDIA_TYPE,
                    "Content-Type must be application/json",
                )
                return

            if length <= 0:
                self._send(400, ErrorCode.INVALID_JSON, "empty body")
                return
            if length > MAX_REQUEST_BODY:
                self._drain(length)
                self._send(413, ErrorCode.REQUEST_TOO_LARGE, "request too large")
                return

            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8")) if raw else {}

            if not is_authorized(payload.get("token")):
                self._send(401, ErrorCode.UNAUTHORIZED, "unauthorized")
                return

            result = dispatch(str(payload.get("method", "")), payload.get("params") or {})
            if result.get("ok"):
                self._send(200, None, result["message"], result.get("data"))
            else:
                status = ERROR_STATUS.get(ErrorCode(result.get("code")), 500)
                self._send(status, result.get("code"), result["message"], result.get("data"))
        except json.JSONDecodeError:
            self._send(400, ErrorCode.INVALID_JSON, "invalid JSON")
        except Exception as e:  # pragma: no cover - defensive
            LOGGER.system(f"Bank API HTTP error: {e}", level="ERROR")
            self._send(500, ErrorCode.UNEXPECTED_ERROR, f"internal error: {e}")

    def _drain_available(self) -> None:
        """Best-effort discard of an unread request body when Content-Length
        could not be trusted (invalid). Bounded by a short socket timeout so a
        peer that is still sending cannot hold the worker thread."""
        try:
            self.connection.settimeout(0.25)
            for _ in range(16):
                chunk = self.rfile.read(4096)
                if not chunk:
                    break
            self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)
        except Exception:  # pragma: no cover - peer vanished; ignore
            pass

    def _drain(self, declared_length: int) -> None:
        """Discard any unread request body before closing the connection.

        Bounded by a 1s socket timeout and MAX_REQUEST_BODY so a peer that
        declares a huge body but sends nothing cannot hang the drain."""
        try:
            self.connection.settimeout(1.0)
            remaining = min(declared_length, MAX_REQUEST_BODY)
            while remaining > 0:
                chunk = self.rfile.read(min(4096, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)
        except Exception:  # pragma: no cover - peer vanished; ignore
            pass

    def _send(self, status: int, code: Optional[str], message: str, data: Any = None):
        body = json.dumps(
            {"ok": status >= 200 and status < 300, "code": code, "message": message, "data": data},
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # noqa: A003 - silence per-request logging
        pass


class BankApiServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _ensure_service_user() -> None:
    """The service account used as the operator must exist as a user row
    (ledger/hold FKs point at users.telegram_id). Auto-provision it so a fresh
    install "just works" while still refusing to fall back to the owner."""
    op = CONFIG.BANK_API_OPERATOR_TELEGRAM_ID
    if not op:
        LOGGER.system(
            "Bank API server has no operator identity (EXELIA_BANK_API_"
            "OPERATOR_TELEGRAM_ID); escrow mutations will be rejected."
        )
        return
    from database.database import DB
    DB.execute(
        "INSERT OR IGNORE INTO users (telegram_id, first_name) VALUES (?, ?)",
        (op, "BankApiService"),
    )


def start_bank_api_server() -> Optional[BankApiServer]:
    """Start the loopback server on a background daemon thread (no-op if no
    transport token is configured). Returns the server handle for shutdown."""
    # The CONFIG/PermissionService singletons may have been imported by another
    # module before .env was fully loaded - re-bind them so identity and scope
    # decisions always reflect the live environment.
    from config.settings import reload_config
    from services.permissions import PERMISSION_SERVICE

    reload_config()
    PERMISSION_SERVICE.refresh_roles_from_config()
    if not CONFIG.BANK_API_TOKEN:
        LOGGER.system("Bank API server disabled (EXELIA_BANK_API_TOKEN not set)")
        return None
    _ensure_service_user()
    server = BankApiServer((CONFIG.BANK_API_HOST, CONFIG.BANK_API_PORT), BankApiHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="bank-api")
    thread.start()
    LOGGER.system(
        f"Bank API server listening on http://{CONFIG.BANK_API_HOST}:{CONFIG.BANK_API_PORT}"
        f" (scopes: {','.join(sorted(s.value for s in parse_scopes(CONFIG.BANK_API_SCOPES)))})"
    )
    return server