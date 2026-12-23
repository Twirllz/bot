import logging
import json
import math
from datetime import datetime
from typing import Optional, Dict, Any, List
from dataclasses import dataclass, field
from enum import Enum
from database.database import DB
from config.settings import CONFIG
from services.permissions import PERMISSION_SERVICE, Permission


class LogCategory(str, Enum):
    COMBAT = "combat"
    ECONOMY = "economy"
    CHARACTER = "character"
    MISSION = "mission"
    INVENTORY = "inventory"
    SKILL = "skill"
    WORLD = "world"
    ADMIN = "admin"
    RULES = "rules"
    SYSTEM = "system"
    AUDIT = "audit"


class LogLevel(str, Enum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


@dataclass
class LogEntry:
    category: LogCategory
    level: LogLevel
    message: str
    actor_id: Optional[int] = None
    target_type: Optional[str] = None
    target_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=datetime.now)
    success: bool = True
    reference_id: Optional[str] = None


class LoggingService:
    def __init__(self):
        self._setup_logger()
        self._log_buffer: List[LogEntry] = []
        self._buffer_size = 100

    def _setup_logger(self):
        self.logger = logging.getLogger("exelia_core")
        self.logger.setLevel(getattr(logging, CONFIG.LOG_LEVEL))

        if not self.logger.handlers:
            handler = logging.StreamHandler()
            formatter = logging.Formatter(
                "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
                datefmt="%H:%M:%S"
            )
            handler.setFormatter(formatter)
            self.logger.addHandler(handler)

    def log(
        self,
        category: LogCategory,
        level: LogLevel,
        message: str,
        actor_id: Optional[int] = None,
        target_type: Optional[str] = None,
        target_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        success: bool = True,
        reference_id: Optional[str] = None,
    ):
        entry = LogEntry(
            category=category,
            level=level,
            message=message,
            actor_id=actor_id,
            target_type=target_type,
            target_id=target_id,
            metadata=metadata or {},
            success=success,
            reference_id=reference_id,
        )

        self._log_buffer.append(entry)
        if len(self._log_buffer) > self._buffer_size:
            self._log_buffer.pop(0)

        log_level = getattr(logging, level.value)
        self.logger.log(log_level, f"[{category.value}] {message}")

        if category == LogCategory.AUDIT or level in (LogLevel.ERROR, LogLevel.CRITICAL):
            self._write_audit_log(entry)

    def _write_audit_log(self, entry: LogEntry):
        try:
            actor_id = entry.actor_id
            if actor_id is None or actor_id == 0:
                actor_id = -1
            # Single redaction choke point for persistence. Every row that
            # reaches audit_logs passes through here, so the ERROR/CRITICAL
            # path (which reaches this via `log()`) cannot store secrets
            # either. Idempotent: rows already redacted by `audit()` are
            # unaffected.
            metadata = (
                _redact(entry.metadata) if entry.metadata else {}
            )
            DB.execute(
                """
                INSERT INTO audit_logs (
                    actor_id, target_type, target_id, action,
                    success, old_value, new_value, reason, reference_id, metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    actor_id,
                    entry.target_type,
                    entry.target_id,
                    entry.message,
                    1 if entry.success else 0,
                    json.dumps(metadata.get("old_value")) if metadata.get("old_value") else None,
                    json.dumps(metadata.get("new_value")) if metadata.get("new_value") else None,
                    metadata.get("reason"),
                    entry.reference_id,
                    json.dumps(metadata) if metadata else None,
                )
            )
        except Exception as e:
            self.logger.error(f"Failed to write audit log: {e}")

    def combat(self, message: str, actor_id: Optional[int] = None, **metadata):
        self.log(LogCategory.COMBAT, LogLevel.INFO, message, actor_id, metadata=metadata)

    def combat_debug(self, message: str, actor_id: Optional[int] = None, **metadata):
        self.log(LogCategory.COMBAT, LogLevel.DEBUG, message, actor_id, metadata=metadata)

    def economy(self, message: str, actor_id: Optional[int] = None, **metadata):
        self.log(LogCategory.ECONOMY, LogLevel.INFO, message, actor_id, metadata=metadata)

    def economy_warning(self, message: str, actor_id: Optional[int] = None, **metadata):
        self.log(LogCategory.ECONOMY, LogLevel.WARNING, message, actor_id, metadata=metadata)

    def character(self, message: str, actor_id: Optional[int] = None, **metadata):
        self.log(LogCategory.CHARACTER, LogLevel.INFO, message, actor_id, metadata=metadata)

    def mission(self, message: str, actor_id: Optional[int] = None, **metadata):
        self.log(LogCategory.MISSION, LogLevel.INFO, message, actor_id, metadata=metadata)

    def inventory(self, message: str, actor_id: Optional[int] = None, **metadata):
        self.log(LogCategory.INVENTORY, LogLevel.INFO, message, actor_id, metadata=metadata)

    def skill(self, message: str, actor_id: Optional[int] = None, **metadata):
        self.log(LogCategory.SKILL, LogLevel.INFO, message, actor_id, metadata=metadata)

    def world(self, message: str, actor_id: Optional[int] = None, **metadata):
        self.log(LogCategory.WORLD, LogLevel.INFO, message, actor_id, metadata=metadata)

    def rules(self, message: str, actor_id: Optional[int] = None, **metadata):
        self.log(LogCategory.RULES, LogLevel.INFO, message, actor_id, metadata=metadata)

    def rules_warning(self, message: str, actor_id: Optional[int] = None, **metadata):
        self.log(LogCategory.RULES, LogLevel.WARNING, message, actor_id, metadata=metadata)

    def admin(self, message: str, actor_id: Optional[int] = None, **metadata):
        self.log(LogCategory.ADMIN, LogLevel.INFO, message, actor_id, metadata=metadata)

    def system(self, message: str, level: LogLevel = LogLevel.INFO, **metadata):
        if isinstance(level, str):
            try:
                level = LogLevel(level)
            except ValueError:
                level = LogLevel.INFO
        self.log(LogCategory.SYSTEM, level, message, metadata=metadata)

    def audit(
        self,
        action: str,
        actor_id: int,
        target_type: str,
        target_id: str,
        old_value: Any = None,
        new_value: Any = None,
        reason: str = None,
        success: bool = True,
        reference_id: str = None,
        **metadata
    ):
        self.log(
            LogCategory.AUDIT,
            LogLevel.INFO,
            action,
            actor_id=actor_id,
            target_type=target_type,
            target_id=target_id,
            success=success,
            reference_id=reference_id,
            metadata=_redact({
                "old_value": old_value,
                "new_value": new_value,
                "reason": reason,
                **metadata
            })
        )

    def get_recent_logs(self, count: int = 50) -> List[LogEntry]:
        return self._log_buffer[-count:]

    def get_audit_logs(
        self,
        actor_id: Optional[int] = None,
        target_type: Optional[str] = None,
        target_id: Optional[str] = None,
        success: Optional[bool] = None,
        reference_id: Optional[str] = None,
        limit: int = 100
    ) -> List[Dict]:
        limit = max(1, min(int(limit), 500))
        query = "SELECT * FROM audit_logs WHERE 1=1"
        params = []

        if actor_id:
            query += " AND actor_id = ?"
            params.append(actor_id)
        if target_type:
            query += " AND target_type = ?"
            params.append(target_type)
        if target_id:
            query += " AND target_id = ?"
            params.append(target_id)
        if success is not None:
            query += " AND success = ?"
            params.append(1 if success else 0)
        if reference_id:
            query += " AND reference_id = ?"
            params.append(reference_id)

        query += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(limit)

        rows = DB.fetchall(query, tuple(params))
        return [self._decode_audit_row(row) for row in rows]

    @staticmethod
    def _decode_audit_row(row) -> Dict:
        entry = dict(row)
        for key in ("metadata", "old_value", "new_value"):
            raw = entry.get(key)
            if isinstance(raw, str):
                try:
                    entry[key] = json.loads(raw)
                except (ValueError, TypeError):
                    entry[key] = raw
            else:
                entry[key] = raw
        entry["success"] = bool(entry.get("success"))
        return entry

    def get_audit_panel(
        self,
        viewer_id: int,
        page: int = 1,
        page_size: int = 10,
        actor_id: Optional[int] = None,
        target_type: Optional[str] = None,
        target_id: Optional[str] = None,
        success: Optional[bool] = None,
        reference_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Admin audit-view page, gated on ADMIN_AUDIT_LOG. Returns a dict with
        a page of entries (actors resolved), total count and paging metadata."""
        if not PERMISSION_SERVICE.has_permission(viewer_id, Permission.ADMIN_AUDIT_LOG):
            return None

        page = max(1, int(page))
        page_size = max(1, min(int(page_size), 20))
        where, params = ["1=1"], []

        if actor_id:
            where.append("a.actor_id = ?")
            params.append(actor_id)
        if target_type:
            where.append("a.target_type = ?")
            params.append(target_type)
        if target_id:
            where.append("a.target_id = ?")
            params.append(target_id)
        if success is not None:
            where.append("a.success = ?")
            params.append(1 if success else 0)
        if reference_id:
            where.append("a.reference_id = ?")
            params.append(reference_id)

        clause = " AND ".join(where)
        total_row = DB.fetchone(
            f"SELECT COUNT(*) AS n FROM audit_logs a WHERE {clause}", tuple(params)
        )
        total = total_row["n"] if total_row else 0
        total_pages = max(1, math.ceil(total / page_size))

        rows = DB.fetchall(
            f"""
            SELECT a.*, u.first_name, u.username
              FROM audit_logs a
              LEFT JOIN users u ON u.telegram_id = a.actor_id
             WHERE {clause}
             ORDER BY a.created_at DESC, a.id DESC
             LIMIT ? OFFSET ?
            """,
            tuple(params + [page_size, (page - 1) * page_size]),
        )

        entries = []
        for row in rows:
            entry = self._decode_audit_row(row)
            name = entry.pop("first_name", None) or entry.pop("username", None)
            entry["actor_name"] = name
            entries.append(entry)

        return {
            "entries": entries,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }


LOGGER = LoggingService()


_SENSITIVE_KEY_HINTS = (
    "token", "secret", "password", "passwd", "api_key", "apikey",
    "authorization", "bearer", "cookie",
)


def _redact(value: Any, depth: int = 0) -> Any:
    """Mask sensitive values (API tokens, secrets, passwords) recursively."""
    if depth > 4:
        return "[…]"
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(hint in lowered for hint in _SENSITIVE_KEY_HINTS):
                redacted[key] = "[REDACTED]"
            else:
                redacted[key] = _redact(item, depth + 1)
        return redacted
    if isinstance(value, (list, tuple)):
        return [_redact(item, depth + 1) for item in value]
    if isinstance(value, str) and len(value) > 150:
        return value[:150] + "…"
    return value


def format_audit_panel(panel: Dict[str, Any]) -> str:
    """Markdown text for the admin Audit Logs page (secrets redacted)."""
    lines = [
        "📋 **Audit Log**",
        "",
        "سابقه‌ی عملیات مدیریتی (Newest first)",
        "صفحه {0} از {1} | {2:,} رکورد".format(
            panel["page"], panel["total_pages"], panel["total"]
        ),
        "",
    ]
    entries = panel["entries"]
    if not entries:
        lines.append("(رکوردی یافت نشد)")
    for entry in entries:
        actor = entry.get("actor_name") or f"#{entry['actor_id']}"
        stamp = str(entry.get("created_at") or "")[:19]
        outcome = "✅" if entry.get("success") else "❌"
        lines.append(
            "`{0}` {1} — **{2}** — 👤 {3}".format(
                stamp, outcome, entry["action"], actor
            )
        )
        target = entry.get("target_type") or "-"
        target_id = entry.get("target_id") or "-"
        parts = ["🎯 {0}:{1}".format(target, target_id)]
        if entry.get("reference_id"):
            parts.append("🪪 {0}".format(entry["reference_id"]))
        lines.append("   " + " | ".join(parts))
        meta = _redact(entry.get("metadata") or {})
        if meta:
            lines.append("   📄 {0}".format(json.dumps(meta, ensure_ascii=False)[:220]))
        lines.append("")

    return "\n".join(lines).rstrip()


LOGGER = LoggingService()