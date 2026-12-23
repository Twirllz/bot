"""Read-only admin Users & Characters panel (v1).

Everything the admin-panel Users/Characters tab shows is read-only: search,
filters, pagination and user/character detail snapshots. No mutations exist
in this module — admin mutations are deliberately deferred to a separate
"Admin Actions" phase where each operation will be audit-logged.

Access control: every entry point re-checks the caller's permission
(ADMIN_USERS_VIEW / ADMIN_CHARACTERS_VIEW). A character/user id received from
a Telegram callback is never trusted on its own; the viewer authorization is
always re-validated inside the service before any data is returned.
"""

import math
from typing import Any, Dict, Optional

from config.game_config import type_labels
from database.database import DB
from services.permissions import PERMISSION_SERVICE, Permission

_OPEN_COMBAT_STATUSES = ("waiting", "active", "paused")
_ACTIVE_MISSION_STATUSES = ("active", "objectives_complete")

STAT_KEYS = (
    "strength", "dexterity", "vigor", "stamina",
    "intelligence", "mana", "faith", "luck",
)


class AdminUserService:
    """Read-only queries for the admin Users/Characters tab."""

    # ------------------------------ helpers -------------------------------
    @staticmethod
    def _can(viewer_id: Optional[int], permission: Permission) -> bool:
        if viewer_id is None:
            return False
        return PERMISSION_SERVICE.has_permission(viewer_id, permission)

    @staticmethod
    def _page_args(page: int, page_size: int, cap: int = 20):
        return max(1, int(page)), max(1, min(int(page_size), cap))

    @staticmethod
    def _role_of(telegram_id: int) -> str:
        role = PERMISSION_SERVICE._user_roles.get(telegram_id)
        if role is not None:
            return role.value
        row = DB.fetchone(
            "SELECT role FROM user_roles WHERE telegram_id = ?", (telegram_id,)
        )
        return row["role"] if row else "player"

    # -------------------------------- users -------------------------------
    def list_users(
        self,
        viewer_id: Optional[int],
        page: int = 1,
        page_size: int = 10,
        search: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Paginated user list, optionally filtered by telegram_id or name."""
        if not self._can(viewer_id, Permission.ADMIN_USERS_VIEW):
            return None
        page, page_size = self._page_args(page, page_size)
        where, params = ["1=1"], []
        if search:
            if str(search).isdigit():
                where.append("u.telegram_id = ?")
                params.append(int(search))
            else:
                where.append("(u.username LIKE ? OR u.first_name LIKE ?)")
                params += ["%{0}%".format(search), "%{0}%".format(search)]
        clause = " AND ".join(where)

        total = DB.fetchone(
            "SELECT COUNT(*) AS n FROM users u WHERE {0}".format(clause),
            tuple(params),
        )["n"]
        total_pages = max(1, math.ceil(total / page_size)) if total else 1

        rows = DB.fetchall(
            """
            SELECT u.telegram_id, u.username, u.first_name,
                   u.created_at, u.updated_at,
                   (SELECT COUNT(*) FROM characters c
                     WHERE c.telegram_id = u.telegram_id) AS character_count
              FROM users u
             WHERE {0}
             ORDER BY u.updated_at DESC, u.telegram_id ASC
             LIMIT ? OFFSET ?
            """.format(clause),
            tuple(params + [page_size, (page - 1) * page_size]),
        )
        entries = [
            {
                "telegram_id": r["telegram_id"],
                "username": r["username"],
                "first_name": r["first_name"],
                "role": self._role_of(r["telegram_id"]),
                "character_count": r["character_count"],
                "created_at": r["created_at"],
                "last_activity": r["updated_at"],
            }
            for r in rows
        ]
        return {
            "entries": entries,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }

    def get_user_detail(
        self, viewer_id: Optional[int], telegram_id: int
    ) -> Optional[Dict[str, Any]]:
        """Single-user snapshot: identity, role, activity, account state."""
        if not self._can(viewer_id, Permission.ADMIN_USERS_VIEW):
            return None
        row = DB.fetchone(
            """
            SELECT u.telegram_id, u.username, u.first_name, u.language,
                   u.created_at, u.updated_at,
                   (SELECT COUNT(*) FROM characters c
                     WHERE c.telegram_id = u.telegram_id
                       AND c.is_active = 1 AND c.is_dead = 0) AS active_characters,
                   (SELECT COUNT(*) FROM characters c
                     WHERE c.telegram_id = u.telegram_id
                       AND c.is_dead = 1) AS dead_characters,
                   (SELECT COALESCE(SUM(a.balance), 0) FROM accounts a
                      JOIN characters c ON c.id = a.character_id
                     WHERE c.telegram_id = u.telegram_id) AS total_balance_xel
              FROM users u
             WHERE u.telegram_id = ?
            """,
            (telegram_id,),
        )
        if not row:
            return None
        detail = dict(row)
        detail["role"] = self._role_of(telegram_id)
        return detail

    # ----------------------------- characters -----------------------------
    def list_characters(
        self,
        viewer_id: Optional[int],
        page: int = 1,
        page_size: int = 10,
        status: Optional[str] = None,
        owner: Optional[int] = None,
        search: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Paginated character list with status/owner/name|id filters."""
        if not self._can(viewer_id, Permission.ADMIN_CHARACTERS_VIEW):
            return None
        page, page_size = self._page_args(page, page_size)
        where, params = ["1=1"], []
        if status in ("active", "dead", "inactive"):
            if status == "active":
                where.append("c.is_dead = 0 AND c.is_active = 1")
            elif status == "dead":
                where.append("c.is_dead = 1")
            else:
                where.append("c.is_active = 0")
        if owner is not None:
            where.append("c.telegram_id = ?")
            params.append(owner)
        if search:
            if str(search).isdigit():
                where.append("c.id = ?")
                params.append(int(search))
            else:
                where.append("c.name LIKE ?")
                params.append("%{0}%".format(search))
        clause = " AND ".join(where)

        total = DB.fetchone(
            "SELECT COUNT(*) AS n FROM characters c WHERE {0}".format(clause),
            tuple(params),
        )["n"]
        total_pages = max(1, math.ceil(total / page_size)) if total else 1

        rows = DB.fetchall(
            """
            SELECT c.id, c.name, c.telegram_id, c.race_id,
                   (SELECT GROUP_CONCAT(type_id) FROM character_types t
                     WHERE t.character_id = c.id) AS type_ids,
                   c.level, c.combat_rank, c.is_active, c.is_dead,
                   COALESCE(a.balance, 0) AS balance_xel
              FROM characters c
              LEFT JOIN accounts a ON a.character_id = c.id
             WHERE {0}
             ORDER BY c.updated_at DESC, c.id DESC
             LIMIT ? OFFSET ?
            """.format(clause),
            tuple(params + [page_size, (page - 1) * page_size]),
        )
        entries = [
            {
                "id": r["id"],
                "name": r["name"],
                "owner_id": r["telegram_id"],
                "race": r["race_id"],
                "specialization": type_labels((r["type_ids"] or "").split(",") if r["type_ids"] else []),
                "level": r["level"],
                "rank": r["combat_rank"],
                "is_dead": bool(r["is_dead"]),
                "is_active": bool(r["is_active"]),
                "balance_xel": r["balance_xel"],
            }
            for r in rows
        ]
        return {
            "entries": entries,
            "total": total,
            "status": status,
            "owner": owner,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }

    def get_character_detail(
        self, viewer_id: Optional[int], character_id: int
    ) -> Optional[Dict[str, Any]]:
        """Single-character snapshot: profile, stats, economy, inventory,
        missions and open combat sessions."""
        if not self._can(viewer_id, Permission.ADMIN_CHARACTERS_VIEW):
            return None
        row = DB.fetchone(
            """
            SELECT c.*, u.username, u.first_name
              FROM characters c
              LEFT JOIN users u ON u.telegram_id = c.telegram_id
             WHERE c.id = ?
            """,
            (character_id,),
        )
        if not row:
            return None
        detail = dict(row)

        account = DB.fetchone(
            "SELECT balance FROM accounts WHERE character_id = ?", (character_id,)
        )
        detail["balance_xel"] = account["balance"] if account else 0

        inv = DB.fetchone(
            """
            SELECT COUNT(DISTINCT item_id) AS kinds,
                   COALESCE(SUM(quantity), 0) AS total,
                   COALESCE(SUM(CASE WHEN is_equipped = 1 THEN quantity ELSE 0 END), 0)
                       AS equipped
              FROM inventories WHERE character_id = ?
            """,
            (character_id,),
        )
        detail["inventory"] = {
            "kinds": inv["kinds"],
            "total": inv["total"],
            "equipped": inv["equipped"],
        }

        detail["active_missions"] = DB.fetchall(
            """
            SELECT m.id, m.mission_code, m.name, m.difficulty, m.status
              FROM missions m
              JOIN mission_participants p ON p.mission_id = m.id
             WHERE p.character_id = ? AND p.status = 'active'
               AND m.status IN (?, ?)
             ORDER BY m.id
            """,
            (character_id,) + _ACTIVE_MISSION_STATUSES,
        )
        detail["open_combats"] = DB.fetchall(
            """
            SELECT s.id, s.session_type, s.status
              FROM combat_sessions s
              JOIN combat_participants p ON p.session_id = s.id
             WHERE p.character_id = ? AND p.is_active = 1
               AND s.status IN (?, ?, ?)
             ORDER BY s.id
            """,
            (character_id,) + _OPEN_COMBAT_STATUSES,
        )
        return detail


ADMIN_USERS = AdminUserService()


# ================================ FORMATTERS ================================
def format_admin_users_panel(panel: Dict[str, Any]) -> str:
    lines = [
        "👥 **Users (Read-only)**",
        "",
        "{0:,} کاربر | صفحه {1}/{2}".format(
            panel["total"], panel["page"], panel["total_pages"]
        ),
        "",
    ]
    if not panel["entries"]:
        lines.append("(کاربری یافت نشد)")
    for u in panel["entries"]:
        lines.append(
            "`{0}` — {1} ({2}) · کاراکترها: {3}".format(
                u["telegram_id"], u["first_name"] or "-", u["role"],
                u["character_count"],
            )
        )
    return "\n".join(lines)


def format_admin_user_detail(detail: Dict[str, Any]) -> str:
    return (
        "👥 **User Detail**\n\n"
        "🆔 **Telegram ID:** `{0}`\n"
        "👤 نام: {1}\n"
        "🧑‍💻 نام کاربری: {2}\n"
        "🎖 نقش: {3}\n"
        "📖 زبان: {4}\n\n"
        "👤 کاراکترهای فعال: {5}\n"
        "💀 کاراکترهای مرده: {6}\n"
        "💰 موجودی کل: {7:,} XEL\n\n"
        "📅 ساخته‌شده: {8}\n"
        "🕓 آخرین فعالیت: {9}".format(
            detail["telegram_id"],
            detail["first_name"] or "-",
            detail["username"] or "-",
            detail["role"],
            detail["language"] or "fa",
            detail["active_characters"],
            detail["dead_characters"],
            int(detail["total_balance_xel"]),
            detail["created_at"],
            detail["updated_at"],
        )
    )


def format_admin_chars_panel(panel: Dict[str, Any]) -> str:
    status_label = {
        None: "همه",
        "active": "فعال (زنده)",
        "dead": "مرده",
        "inactive": "غیرفعال",
    }.get(panel["status"], "همه")
    lines = [
        "👤 **Characters (Read-only)**",
        "",
        "فیلتر: {0} | {1:,} کاراکتر | صفحه {2}/{3}".format(
            status_label, panel["total"], panel["page"], panel["total_pages"]
        ),
        "",
    ]
    if not panel["entries"]:
        lines.append("(کاراکتری یافت نشد)")
    for c in panel["entries"]:
        state = "💀" if c["is_dead"] else "✅"
        lines.append(
            "`{0}` {1} **{2}** — Lv {3} {4} · {5}, {6} XEL".format(
                c["id"], state, c["name"], c["level"],
                c["rank"] or "-", c["race"] or "-", "{:,}".format(int(c["balance_xel"])),
            )
        )
    return "\n".join(lines)


def format_admin_character_detail(detail: Dict[str, Any]) -> str:
    owner = detail["first_name"] or "?"
    if detail.get("username"):
        owner += " (@{0})".format(detail["username"])
    state = "مرده 💀" if detail["is_dead"] else ("فعال ✅" if detail["is_active"] else "غیرفعال ⚠️")

    stats = " | ".join(
        "{0}: {1}".format(k, detail[k]) for k in STAT_KEYS
    )

    lines = [
        "👤 **Character Detail**\n",
        "`{0}` — **{1}**\n".format(detail["id"], detail["name"]),
        "🪪 مالک: {0}\n".format(owner),
        "🧬 نژاد: {0} | تیپ‌ها: {1} | رتبه: {2}".format(
            detail["race_id"] or "-",
            type_labels(r["type_id"] for r in DB.fetchall(
                "SELECT type_id FROM character_types WHERE character_id = ? ORDER BY assigned_at, rowid",
                (detail["id"],))), detail["combat_rank"] or "-",
        ),
        "🎖 سطح: {0} (XP {1:,}) | وضعیت: {2}".format(
            detail["level"], detail["xp"], state,
        ),
        "🩸 HP: {0}/{1} | ⚡ استقامت: {2}/{3} | 💠 مانا: {4}/{5}".format(
            detail["hp"], detail["max_hp"],
            detail["current_stamina"], detail["max_stamina"],
            detail["current_mana"], detail["max_mana"],
        ),
        "📊 آمار: {0}\n".format(stats),
        "💀 تعداد مرگ: {0}\n".format(detail["death_count"]),
        "💰 XEL: {0:,}\n".format(int(detail["balance_xel"])),
        "🎒 موجودی: {0} قلم ({1} عدد، {2} مجهز)\n".format(
            detail["inventory"]["kinds"],
            detail["inventory"]["total"],
            detail["inventory"]["equipped"],
        ),
    ]

    missions = detail["active_missions"]
    lines.append("📜 **ماموریت‌های فعال ({0}):**".format(len(missions)))
    if not missions:
        lines.append("   (ندارد)")
    for m in missions:
        lines.append(
            "   • {0} `{1}` — دشواری {2} ({3})".format(
                m["name"], m["mission_code"] or ("#" + str(m["id"])),
                m["difficulty"] or "-", m["status"],
            )
        )

    combats = detail["open_combats"]
    lines.append("⚔️ **نبردهای باز ({0}):**".format(len(combats)))
    if not combats:
        lines.append("   (در نبردی نیست)")
    for s in combats:
        lines.append("   • Session #{0} ({1}) — {2}".format(s["id"], s["session_type"], s["status"]))

    return "\n".join(lines)