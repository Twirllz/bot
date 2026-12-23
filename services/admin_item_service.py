"""Read-only admin Items tab (v1).

Separates the two concepts an admin needs to distinguish:

* **Item Definition** — what the item *is*: id/key, name, type, rarity,
  value, stack limits, combat bonuses, effects and requirements.
* **Item Instance / Inventory** — who holds how many of it and how much is
  equipped, across characters.

Everything here is read-only (no grant/remove/edit — those are deferred to
Admin Actions v2). Every entry point re-checks the caller's permission
(ADMIN_ITEMS_VIEW); an item id from a Telegram callback is never trusted by
itself.
"""

import json
import math
from typing import Any, Dict, Optional

from database.database import DB
from services.permissions import PERMISSION_SERVICE, Permission

_JSON_COLUMNS = ("effects", "required_stats", "required_race", "required_specialization")


class AdminItemService:
    """Read-only queries for the admin Items tab."""

    @staticmethod
    def _can(viewer_id: Optional[int], permission: Permission) -> bool:
        if viewer_id is None:
            return False
        return PERMISSION_SERVICE.has_permission(viewer_id, permission)

    @staticmethod
    def _page_args(page: int, page_size: int, cap: int = 20):
        return max(1, int(page)), max(1, min(int(page_size), cap))

    @staticmethod
    def _decode_item_row(row: Dict[str, Any]) -> Dict[str, Any]:
        item = dict(row)
        for col in _JSON_COLUMNS:
            raw = item.get(col)
            if raw:
                try:
                    item[col] = json.loads(raw)
                except (ValueError, TypeError):
                    item[col] = raw
        return item

    def list_items(
        self,
        viewer_id: Optional[int],
        page: int = 1,
        page_size: int = 10,
        search: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Paginated item definitions with live inventory aggregates."""
        if not self._can(viewer_id, Permission.ADMIN_ITEMS_VIEW):
            return None
        page, page_size = self._page_args(page, page_size)

        where, params = ["1=1"], []
        if search:
            stripped = str(search).strip()
            if stripped:
                exact = DB.fetchone(
                    "SELECT 1 FROM items WHERE id = ?", (stripped,)
                )
                if exact:
                    where.append("it.id = ?")
                    params.append(stripped)
                else:
                    where.append("(it.name LIKE ? OR it.id LIKE ?)")
                    params += ["%{0}%".format(stripped), "%{0}%".format(stripped)]
        clause = " AND ".join(where)

        total = DB.fetchone(
            "SELECT COUNT(*) AS n FROM items it WHERE {0}".format(clause),
            tuple(params),
        )["n"]
        total_pages = max(1, math.ceil(total / page_size)) if total else 1

        rows = DB.fetchall(
            """
            SELECT it.id, it.name, it.item_type, it.sub_type, it.rarity,
                   it.value, it.stackable, it.max_stack,
                   (SELECT COALESCE(SUM(i.quantity), 0) FROM inventories i
                     WHERE i.item_id = it.id) AS total_quantity,
                   (SELECT COALESCE(SUM(i.quantity), 0) FROM inventories i
                     WHERE i.item_id = it.id AND i.is_equipped = 1) AS equipped_quantity,
                   (SELECT COUNT(DISTINCT i.character_id) FROM inventories i
                     WHERE i.item_id = it.id) AS holder_count
              FROM items it
             WHERE {0}
             ORDER BY it.name COLLATE NOCASE, it.id
             LIMIT ? OFFSET ?
            """.format(clause),
            tuple(params + [page_size, (page - 1) * page_size]),
        )
        entries = [
            {
                "id": r["id"],
                "name": r["name"],
                "item_type": r["item_type"],
                "sub_type": r["sub_type"],
                "rarity": r["rarity"],
                "value": r["value"],
                "stackable": bool(r["stackable"]),
                "max_stack": r["max_stack"],
                "total_quantity": r["total_quantity"],
                "equipped_quantity": r["equipped_quantity"],
                "holder_count": r["holder_count"],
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

    def get_item_definition(
        self, viewer_id: Optional[int], item_id: str
    ) -> Optional[Dict[str, Any]]:
        """Item Definition snapshot plus world-wide inventory aggregates."""
        if not self._can(viewer_id, Permission.ADMIN_ITEMS_VIEW):
            return None
        row = DB.fetchone("SELECT * FROM items WHERE id = ?", (item_id,))
        if not row:
            return None
        detail = self._decode_item_row(row)

        agg = DB.fetchone(
            """
            SELECT COUNT(DISTINCT character_id) AS holders,
                   COALESCE(SUM(quantity), 0) AS total_quantity,
                   COALESCE(SUM(CASE WHEN is_equipped = 1 THEN quantity ELSE 0 END), 0)
                       AS equipped_quantity
              FROM inventories WHERE item_id = ?
            """,
            (item_id,),
        )
        detail["inventory"] = {
            "holders": agg["holders"],
            "total_quantity": agg["total_quantity"],
            "equipped_quantity": agg["equipped_quantity"],
        }
        return detail

    def get_item_owners(
        self, viewer_id: Optional[int], item_id: str, limit: int = 50
    ) -> Optional[Dict[str, Any]]:
        """Item Instance view: every character holding the item, with counts."""
        if not self._can(viewer_id, Permission.ADMIN_ITEMS_VIEW):
            return None
        exists = DB.fetchone("SELECT 1 FROM items WHERE id = ?", (item_id,))
        if not exists:
            return None
        rows = DB.fetchall(
            """
            SELECT c.id AS character_id, c.name AS character_name,
                   c.telegram_id AS owner_id, i.quantity, i.is_equipped
              FROM inventories i
              JOIN characters c ON c.id = i.character_id
             WHERE i.item_id = ?
             ORDER BY c.name COLLATE NOCASE, c.id
             LIMIT ?
            """,
            (item_id, max(1, int(limit))),
        )
        total_quantity = sum(int(r["quantity"]) for r in rows)
        equipped_quantity = sum(
            int(r["quantity"]) for r in rows if r["is_equipped"]
        )
        owners = [
            {
                "character_id": r["character_id"],
                "character_name": r["character_name"],
                "owner_id": r["owner_id"],
                "quantity": r["quantity"],
                "equipped": bool(r["is_equipped"]),
            }
            for r in rows
        ]
        return {
            "item_id": item_id,
            "holders": len({o["character_id"] for o in owners}),
            "total_quantity": total_quantity,
            "equipped_quantity": equipped_quantity,
            "owners": owners,
        }


ADMIN_ITEMS = AdminItemService()


# ================================ FORMATTERS ================================
_RARITY_ICONS = {
    "common": "⚪", "uncommon": "🟢", "rare": "🔵", "epic": "🟣",
    "legendary": "🟠", "mythic": "🔴",
}


def _rarity_icon(rarity: Optional[str]) -> str:
    return _RARITY_ICONS.get((rarity or "common").lower(), "⚪")


def format_admin_items_panel(panel: Dict[str, Any]) -> str:
    lines = [
        "📦 **Items (Read-only)**",
        "",
        "{0:,} آیتم | صفحه {1}/{2}".format(
            panel["total"], panel["page"], panel["total_pages"]
        ),
        "",
    ]
    if not panel["entries"]:
        lines.append("(آیتمی یافت نشد)")
    for it in panel["entries"]:
        lines.append(
            "{0} `{1}` — **{2}** ({3})\n"
            "   rarity {4} | ارزش {5:,} XEL | سقف استک {6}\n"
            "   موجودی دنیا: {7:,} (مجهز {8:,}) | دارندگان: {9}".format(
                _rarity_icon(it["rarity"]), it["id"], it["name"],
                it["item_type"] or "-",
                it["rarity"] or "-", int(it["value"]),
                it["max_stack"] if it["stackable"] else "مقدار ۱",
                int(it["total_quantity"]), int(it["equipped_quantity"]),
                it["holder_count"],
            )
        )
    return "\n".join(lines)


def format_admin_item_definition(detail: Dict[str, Any]) -> str:
    inv = detail["inventory"]
    effects = detail.get("effects") or {}
    effect_text = json.dumps(effects, ensure_ascii=False)[:160] if effects else "-"

    lines = [
        "📦 **Item Definition**\n",
        "🔑 **key:** `{0}`".format(detail["id"]),
        "🏷 نام: **{0}**".format(detail["name"]),
        "🗂 نوع: {0} | زیرنوع: {1}".format(
            detail["item_type"] or "-", detail["sub_type"] or "-",
        ),
        "{0} ندرت: {1} | ارزش: {2:,} XEL | وزن: {3}".format(
            _rarity_icon(detail["rarity"]), detail["rarity"] or "-",
            int(detail["value"]), detail["weight"] or 0,
        ),
        "📚 استکپذیر: {0} | سقف: {1}".format(
            "بله" if detail.get("stackable") else "خیر", detail.get("max_stack") or 1,
        ),
        "⚔️ حمله: {0} | دفاع: {1} | HP: {2} | استقامت: {3} | مانا: {4}".format(
            detail.get("attack_bonus") or 0, detail.get("defense_bonus") or 0,
            detail.get("hp_bonus") or 0, detail.get("stamina_bonus") or 0,
            detail.get("mana_bonus") or 0,
        ),
        "📝 افکتها: {0}".format(effect_text),
        "🔒 سطح لازم: {0}".format(detail.get("required_level") or 1),
        "",
        "🌍 **In-Stock:** {0:,} عدد در {1} کاراکتر (مجهز: {2:,})".format(
            int(inv["total_quantity"]), inv["holders"], int(inv["equipped_quantity"]),
        ),
    ]
    return "\n".join(lines)


def format_admin_item_owners(data: Dict[str, Any]) -> str:
    lines = [
        "📦 **Item Instances — `{0}`**".format(data["item_id"]),
        "",
        "{0:,} عدد نزد {1} کاراکتر (مجهز {2:,})".format(
            int(data["total_quantity"]), data["holders"],
            int(data["equipped_quantity"]),
        ),
        "",
    ]
    if not data["owners"]:
        lines.append("(کسی این آیتم را ندارد)")
    for o in data["owners"]:
        equipped = "🔒" if o["equipped"] else "🎒"
        lines.append(
            "{0} `{1}` **{2}** (👤 {3}) × {4}".format(
                equipped, o["character_id"], o["character_name"],
                o["owner_id"], o["quantity"],
            )
        )
    return "\n".join(lines)