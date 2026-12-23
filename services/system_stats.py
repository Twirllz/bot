"""Admin system/ops overview (Combat 2.0 / economy world state).

A read-only aggregate snapshot for the admin-panel "System" tab: user/role
counts, character population, economy totals, houses, boss kill progress and
open (unfinished) combats/missions. Access control is enforced by the caller
(handlers gate on is_admin_or_above); these are system-wide aggregates, not
account disclosures.
"""

from collections import Counter
from typing import Dict

from config.game_config import GAME_RULES_VERSION
from database.database import DB
from services.permissions import PERMISSION_SERVICE

_OPEN_COMBAT_STATUSES = ("waiting", "active", "paused")
_CLOSED_MISSION_STATUSES = ("completed", "failed", "archived")


class SystemStatsService:
    def get_system_stats(self) -> Dict[str, object]:
        users_total = DB.fetchone("SELECT COUNT(*) AS n FROM users")["n"]

        user_tids = {
            row["telegram_id"]
            for row in DB.fetchall("SELECT telegram_id FROM users")
        }
        roles = Counter(
            role.value
            for tid, role in PERMISSION_SERVICE._user_roles.items()
            if tid in user_tids
        )
        roles["player"] += users_total - sum(roles.values())

        chars = DB.fetchone(
            "SELECT COUNT(*) AS n, "
            "SUM(CASE WHEN is_active = 1 THEN 1 ELSE 0 END) AS active "
            "FROM characters"
        )
        accounts = DB.fetchone(
            "SELECT COUNT(*) AS n, COALESCE(SUM(balance), 0) AS balance, "
            "COALESCE(SUM(total_income), 0) AS income, "
            "COALESCE(SUM(total_expenses), 0) AS expenses "
            "FROM accounts"
        )
        houses = DB.fetchone("SELECT COUNT(*) AS n FROM bank_house_accounts")["n"]
        bosses = DB.fetchone(
            "SELECT COUNT(*) AS n, COALESCE(SUM(kill_count), 0) AS kills "
            "FROM bosses"
        )
        combats = DB.fetchone(
            "SELECT COUNT(*) AS n, "
            "SUM(CASE WHEN status IN (?, ?, ?) THEN 1 ELSE 0 END) AS open "
            "FROM combat_sessions",
            _OPEN_COMBAT_STATUSES,
        )
        missions = DB.fetchone(
            "SELECT COUNT(*) AS n, "
            "SUM(CASE WHEN status NOT IN (?, ?, ?) THEN 1 ELSE 0 END) AS open "
            "FROM missions",
            _CLOSED_MISSION_STATUSES,
        )
        transactions_total = DB.fetchone(
            "SELECT COUNT(*) AS n FROM transactions"
        )["n"]

        return {
            "rules_version": GAME_RULES_VERSION,
            "users_total": users_total,
            "roles": roles,
            "characters_total": chars["n"],
            "characters_active": chars["active"] or 0,
            "accounts_total": accounts["n"],
            "liquid_xel": accounts["balance"],
            "total_income_xel": accounts["income"],
            "total_expenses_xel": accounts["expenses"],
            "houses_total": houses,
            "bosses_total": bosses["n"],
            "bosses_kills": bosses["kills"],
            "combats_total": combats["n"],
            "combats_open": combats["open"] or 0,
            "missions_total": missions["n"],
            "missions_open": missions["open"] or 0,
            "transactions_total": transactions_total,
        }


SYSTEM_STATS = SystemStatsService()


def format_system_stats(stats: Dict[str, object]) -> str:
    roles = stats["roles"]
    role_text = ", ".join(
        "{0}: {1:,}".format(name.upper(), count)
        for name, count in sorted(roles.items())
    )
    return (
        "📊 **آمار سیستم**\n\n"
        "**قوانین بازی:** v{0}\n\n"
        "👥 **کاربران:** {1:,}\n"
        "   نقش‌ها: {2}\n"
        "👤 **کاراکترها:** {3:,} (فعال: {4:,})\n\n"
        "💰 **اقتصاد:**\n"
        "   نقدینگی: {5:,} XEL\n"
        "   درآمد کل: {6:,} XEL\n"
        "   هزینه کل: {7:,} XEL\n"
        "   حساب‌ها: {8:,} | صندوق‌ها: {9:,} | تراکنش‌ها: {10:,}\n\n"
        "🏰 **باس‌ها:** {11:,} موجود (کشتارهای ثبت‌شده: {12:,})\n"
        "⚔️ **نبردها:** {13:,} ثبت‌شده (باز: {14:,})\n"
        "📜 **ماموریت‌ها:** {15:,} ثبت‌شده (باز: {16:,})".format(
            stats["rules_version"],
            stats["users_total"],
            role_text,
            stats["characters_total"],
            stats["characters_active"],
            stats["liquid_xel"],
            stats["total_income_xel"],
            stats["total_expenses_xel"],
            stats["accounts_total"],
            stats["houses_total"],
            stats["transactions_total"],
            stats["bosses_total"],
            stats["bosses_kills"],
            stats["combats_total"],
            stats["combats_open"],
            stats["missions_total"],
            stats["missions_open"],
        )
    )