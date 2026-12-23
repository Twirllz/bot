"""Service layer for the normalized extended character profile.

Handlers only pass a Telegram user id, a character id, a section code and
validated payloads. All authorization, DB access, transactions and audit
logging live here. Existing gameplay services (character/economy/inventory/
skill/combat/mission) remain the source of truth for their own data.
"""

import json
from typing import Any, Dict, List, Optional, Tuple

from config.game_config import STATS_CONFIG, type_labels
from database.database import DB
from services.character_service import CHARACTER_SERVICE
from services.economy_service import ECONOMY_SERVICE
from services.permissions import PERMISSION_SERVICE, Permission
from services.locking import RESOURCE_LOCK
from services.logging_service import LOGGER
from services.profile.definitions import SECTIONS, FieldSpec, SectionSpec

NEGATIVE_ALLOWED = {
    "modifier_value", "reputation", "professional_reputation", "loyalty",
    "resistance_value", "resistance_penetration", "resistance_cap",
}
MISSING = "—"


class ProfileError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class ProfileValidationError(ProfileError):
    def __init__(self, message: str):
        super().__init__("invalid_input", message)


class ProfilePermissionError(ProfileError):
    def __init__(self, message: str = "⛔ اجازهٔ لازم را ندارید"):
        super().__init__("permission_denied", message)


def _coerce(value: Any, spec: FieldSpec) -> Any:
    if value is None or value == "":
        if spec.required:
            raise ProfileValidationError(f"{spec.display_label()} الزامی است")
        return spec.default

    if spec.kind == "text":
        text = str(value).strip()
        if len(text) > spec.max_length:
            raise ProfileValidationError(
                f"{spec.display_label()} حداکثر {spec.max_length} کاراکتر مجاز است"
            )
        if spec.choices and text not in spec.choices:
            raise ProfileValidationError(
                f"{spec.display_label()} باید یکی از {', '.join(spec.choices)} باشد"
            )
        return text

    if spec.kind in ("int", "float"):
        try:
            number = int(value) if spec.kind == "int" else float(value)
        except (TypeError, ValueError):
            raise ProfileValidationError(f"{spec.display_label()} باید عدد باشد")
        if number != number or number in (float("inf"), float("-inf")):
            raise ProfileValidationError(f"{spec.display_label()} عدد معتبری نیست")
        if number < 0 and spec.key not in NEGATIVE_ALLOWED:
            raise ProfileValidationError(f"{spec.display_label()} نمیتواند منفی باشد")
        return number

    if spec.kind == "bool":
        if isinstance(value, bool):
            return int(value)
        if str(value).lower() in ("1", "true", "yes", "on"):
            return 1
        if str(value).lower() in ("0", "false", "no", "off"):
            return 0
        raise ProfileValidationError(f"{spec.display_label()} باید true/false باشد")

    if spec.kind == "json":
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        try:
            json.loads(str(value))
        except (TypeError, ValueError):
            raise ProfileValidationError(f"{spec.display_label()} باید JSON معتبر باشد")
        return str(value)

    raise ProfileValidationError(f"نوع فیلد ناشناخته: {spec.kind}")


def _format_value(value: Any) -> str:
    if value is None or value == "":
        return MISSING
    if isinstance(value, bool):
        return "✅" if value else "❌"
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    return text.replace("`", "'")[:1200]


class CharacterProfileService:
    PAGE_SIZE = 8
    MAX_PAGE_SIZE = 20

    # ------------------------------------------------------------------ auth
    def get_character(self, character_id: int):
        try:
            character_id = int(character_id)
        except (TypeError, ValueError):
            raise ProfileValidationError("شناسهٔ کاراکتر نامعتبر است")
        char = CHARACTER_SERVICE.get_character(character_id)
        if char is None:
            raise ProfileError("not_found", "کاراکتر یافت نشد")
        return char

    def _is_owner(self, actor_id: int, char) -> bool:
        return int(actor_id) == int(char.telegram_id)

    def require_view(self, actor_id: int, character_id: int, section_code: Optional[str] = None):
        char = self.get_character(character_id)
        if self._is_owner(actor_id, char):
            if not PERMISSION_SERVICE.has_permission(actor_id, Permission.CHARACTER_VIEW_OWN):
                raise ProfilePermissionError()
        elif not PERMISSION_SERVICE.has_permission(actor_id, Permission.CHARACTER_VIEW_ALL):
            raise ProfilePermissionError()
        return char

    def require_write(self, actor_id: int, character_id: int, section_code: Optional[str] = None):
        char = self.get_character(character_id)
        if self._is_owner(actor_id, char):
            base = Permission.CHARACTER_EDIT_OWN
        else:
            base = Permission.CHARACTER_EDIT_ALL
        if not PERMISSION_SERVICE.has_permission(actor_id, base):
            raise ProfilePermissionError()

        section = SECTIONS.get(section_code or "")
        if section and section.extra_permission:
            if not PERMISSION_SERVICE.has_permission(actor_id, section.extra_permission):
                raise ProfilePermissionError()
        return char

    def can_view(self, actor_id: int, character_id: int) -> bool:
        try:
            self.require_view(actor_id, character_id)
            return True
        except ProfileError:
            return False

    # --------------------------------------------------------------- reading
    def _page_args(self, page: Any, page_size: Any = None) -> Tuple[int, int]:
        try:
            page = max(1, int(page))
        except (TypeError, ValueError):
            page = 1
        try:
            size = int(page_size) if page_size else self.PAGE_SIZE
        except (TypeError, ValueError):
            size = self.PAGE_SIZE
        return page, max(1, min(size, self.MAX_PAGE_SIZE))

    def _paged(self, records: List[Dict], page: int, page_size: int, **extra) -> Dict[str, Any]:
        total = len(records)
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, total_pages)
        start = (page - 1) * page_size
        result = {
            "records": records[start:start + page_size],
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
        }
        result.update(extra)
        return result

    def section_data(
        self,
        actor_id: int,
        character_id: int,
        section_code: str,
        page: Any = 1,
        page_size: Any = None,
    ) -> Dict[str, Any]:
        self.require_view(actor_id, character_id, section_code)
        char = self.get_character(character_id)
        section = SECTIONS.get(section_code)
        if section is None:
            raise ProfileError("unknown_section", "بخش نامعتبر است")
        page, size = self._page_args(page, page_size)
        base = {
            "code": section.code,
            "title": section.title,
            "description": section.description,
            "mode": section.mode,
            "character_id": int(character_id),
            "labels": {spec.key: spec.display_label() for spec in section.fields},
        }

        if section.mode == "integration":
            result = self._integration_data(section_code, character_id)
            result.update(base)
            return self._paged(
                result.pop("records", []), page, size,
                fields=result.pop("fields", ()),
                **result,
            )

        if section.table is None:
            raise ProfileError("invalid_section", "تعریف جدول بخش یافت نشد")

        if section.mode == "single":
            row = DB.fetchone(
                f"SELECT * FROM {section.table} WHERE character_id = ?",
                (character_id,),
            )
            values = dict(row) if row else {}
            values.pop("character_id", None)
            values.pop("updated_at", None)
            if section_code == "attributes":
                records = self._attribute_records(character_id)
                base.update(mode="collection", fields=(
                    "attr_code", "base_value", "modified_value", "source"
                ))
                base["labels"].update({
                    "attr_code": "Attribute", "base_value": "Base",
                    "modified_value": "Modified", "source": "Source",
                })
                return self._paged(records, page, size, **base)
            if section_code == "basic":
                injected = {
                    "id": char.id,
                    "name": char.name,
                    "race": char.race.value,
                    "specialization": type_labels(char.types),
                }
                values = {**injected, **values}
                base["labels"].update({
                    "id": "Character ID", "name": "Character Name",
                    "race": "Race / Species", "specialization": "تیپ‌ها",
                })
                base["readonly"] = ("id", "name", "race", "specialization")
            if section_code == "progression":
                xp_next = char.get_xp_to_next_level()
                values = {
                    "level": char.level,
                    "xp": char.xp,
                    "xp_to_next": xp_next,
                    "xp_remaining": max(0, xp_next - char.xp),
                    "combat_rank": char.combat_rank.value,
                    **values,
                }
                base["labels"].update({
                    "level": "Current Level", "xp": "Current EXP",
                    "xp_to_next": "Required EXP for Next Level",
                    "xp_remaining": "EXP Remaining", "combat_rank": "Character Rank",
                })
                base["readonly"] = ("level", "xp", "xp_to_next", "xp_remaining", "combat_rank")
            if section_code == "combat":
                values = self._combat_values(character_id, values)
                base["labels"].update({
                    "hp": "HP", "sp": "SP", "mp": "MP",
                    "physical_defense": "Physical Defense (derived)",
                    "critical_threshold": "Critical Threshold (derived)",
                    "initiative_floor": "Initiative Floor (derived)",
                })
                base["readonly"] = ("hp", "sp", "mp", "physical_defense",
                                    "critical_threshold", "initiative_floor")
            base["values"] = values
            return base

        rows = DB.fetchall(
            f"SELECT * FROM {section.table} WHERE character_id = ? ORDER BY id",
            (character_id,),
        )
        records = [dict(row) for row in rows]
        if section_code == "weapons" and records:
            equipment = {
                row["id"]: dict(row) for row in DB.fetchall(
                    "SELECT id, name, weapon_type, rarity, tier FROM character_equipment WHERE character_id = ?",
                    (character_id,),
                )
            }
            for record in records:
                linked = equipment.get(record.get("equipment_id"))
                if linked:
                    record["name"] = linked["name"]
                    record["detail"] = " / ".join(
                        str(v) for v in (linked.get("weapon_type"), linked.get("tier"), linked.get("rarity")) if v
                    )
        return self._paged(records, page, size, fields=section.fields, **base)

    def _attribute_records(self, character_id: int) -> List[Dict[str, Any]]:
        char = self.get_character(character_id)
        records = []
        for key, config in STATS_CONFIG.items():
            records.append({
                "attr_code": key.upper(),
                "base_value": char.stats.get(key),
                "modified_value": char.get_stat_with_race_mod(key),
                "source": "characters",
            })
        for row in DB.fetchall(
            "SELECT attr_code, base_value, modifier_value, source FROM character_attribute_values "
            "WHERE character_id = ? ORDER BY attr_code",
            (character_id,),
        ):
            records.append({
                "attr_code": row["attr_code"],
                "base_value": row["base_value"],
                "modified_value": row["base_value"] + row["modifier_value"],
                "source": row["source"] or "profile",
            })
        return records

    def _combat_values(self, character_id: int, overrides: Dict[str, Any]) -> Dict[str, Any]:
        char = self.get_character(character_id)
        derived = char.compute_derived_stats()
        values: Dict[str, Any] = {
            "hp": f"{char.combat_state.hp} / {char.combat_state.max_hp}",
            "sp": f"{char.combat_state.current_stamina} / {char.combat_state.max_stamina}",
            "mp": f"{char.combat_state.current_mana} / {char.combat_state.max_mana}",
            "physical_defense": derived.physical_defense,
            "critical_threshold": derived.critical_threshold,
            "initiative_floor": derived.initiative_floor,
        }
        for key, value in overrides.items():
            if key not in ("character_id", "updated_at"):
                values[key] = value
        return values

    def _integration_data(self, section_code: str, character_id: int) -> Dict[str, Any]:
        char = self.get_character(character_id)
        records: List[Dict[str, Any]] = []
        fields: Tuple[Any, ...] = ()

        if section_code == "inventory":
            rows = DB.fetchall(
                "SELECT i.id, it.name, it.item_type, i.quantity, it.rarity, i.is_equipped, "
                "i.durability, it.weight, it.value, i.slot "
                "FROM inventories i JOIN items it ON it.id = i.item_id "
                "WHERE i.character_id = ? ORDER BY i.is_equipped DESC, i.id",
                (character_id,),
            )
            records = [{
                "name": r["name"],
                "category": r["item_type"],
                "quantity": r["quantity"],
                "rarity": r["rarity"],
                "equipped": bool(r["is_equipped"]),
                "durability": r["durability"],
                "slot": r["slot"] if r["is_equipped"] else MISSING,
            } for r in rows]
            fields = (
                "name", "category", "quantity", "rarity", "equipped", "durability", "slot"
            )
        elif section_code == "economy":
            account = ECONOMY_SERVICE.get_account(character_id)
            held = ECONOMY_SERVICE.get_held_balance(character_id)
            bank = DB.fetchone(
                "SELECT COALESCE(SUM(a.balance), 0) AS balance FROM bank_house_accounts b "
                "JOIN accounts a ON a.id = b.account_id WHERE b.character_id = ?",
                (character_id,),
            )["balance"]
            property_value = DB.fetchone(
                "SELECT COALESCE(SUM(value), 0) AS value FROM character_properties WHERE character_id = ?",
                (character_id,),
            )["value"]
            debt = DB.fetchone(
                "SELECT COALESCE(SUM(remaining), 0) AS debt FROM loans WHERE character_id = ? AND status = 'active'",
                (character_id,),
            )["debt"]
            balance = account.balance if account else 0
            currencies = {
                row["currency_code"]: row["amount"] for row in DB.fetchall(
                    "SELECT currency_code, amount FROM character_currencies WHERE character_id = ?",
                    (character_id,),
                )
            }
            records = [{
                "name": "XEL (main currency)",
                "balance": balance,
                "held": held,
                "gold": currencies.get("gold", MISSING),
                "silver": currencies.get("silver", MISSING),
                "copper": currencies.get("copper", MISSING),
                "other_currencies": ", ".join(
                    f"{key}: {value}" for key, value in currencies.items()
                    if key not in ("gold", "silver", "copper")
                ) or MISSING,
                "bank_balance": bank,
                "personal_property_value": property_value,
                "total_asset_value": balance + bank + property_value,
                "debt": debt,
                "income": account.total_income if account else 0,
                "expenses": account.total_expenses if account else 0,
            }]
            fields = tuple(records[0].keys())
        elif section_code == "skills":
            from services.skill_service import SKILL_SERVICE

            rows = SKILL_SERVICE.get_character_skills(character_id)
            details = {
                (r["character_id"], r["skill_id"]): dict(r) for r in DB.fetchall(
                    "SELECT * FROM character_skill_details WHERE character_id = ?", (character_id,)
                )
            }
            records = []
            for row in rows:
                detail = details.get((character_id, row["id"]), {})
                records.append({
                    "name": row.get("name", row["id"]),
                    "category": detail.get("category") or row.get("skill_type"),
                    "level": detail.get("level", MISSING),
                    "proficiency": row.get("proficiency", 0),
                    "skill_xp": detail.get("skill_xp", 0),
                    "xp_to_next": detail.get("xp_to_next", 0),
                    "mastery_percentage": detail.get("mastery_percentage", 0),
                    "status": detail.get("skill_status") or "active",
                    "acquisition_method": detail.get("acquisition_method") or MISSING,
                })
            fields = (
                "name", "category", "level", "proficiency", "skill_xp",
                "xp_to_next", "mastery_percentage", "status", "acquisition_method",
            )
        elif section_code == "system":
            profile = DB.fetchone(
                "SELECT data_version, notes, special_restrictions, created_at, updated_at "
                "FROM character_profiles WHERE character_id = ?", (character_id,),
            )
            records = [{
                "database_record_id": char.id,
                "public_character_id": char.id,
                "owner_telegram_id": char.telegram_id,
                "character_status": char.is_active,
                "created_at": str(char.created_at or MISSING),
                "updated_at": (profile["updated_at"] if profile else None) or str(char.updated_at or MISSING),
                "data_version": profile["data_version"] if profile else 1,
                "notes": profile["notes"] if profile else MISSING,
                "special_restrictions": profile["special_restrictions"] if profile else MISSING,
            }]
            fields = tuple(records[0].keys())
        elif section_code == "progression":
            records = [{
                "level": char.level,
                "xp": char.xp,
                "xp_to_next": char.get_xp_to_next_level(),
                "xp_remaining": max(0, char.get_xp_to_next_level() - char.xp),
                "total_lifetime_xp": DB.fetchone(
                    "SELECT total_lifetime_xp FROM character_progression WHERE character_id = ?",
                    (character_id,),
                ) or MISSING,
            }]
            fields = tuple(records[0].keys())
        return {"records": records, "fields": fields}

    # ---------------------------------------------------------------- writes
    def create(self, actor_id: int, character_id: int, section_code: str,
               payload: Dict[str, Any]) -> Dict[str, Any]:
        char = self.require_write(actor_id, character_id, section_code)
        section = SECTIONS.get(section_code)
        if section is None or section.mode == "integration" or not section.table:
            raise ProfileError("not_writable", "این بخش قابل ویرایش نیست")
        if section_code in ("progression", "combat", "personality", "body", "potential", "basic"):
            return self.upsert_single(actor_id, character_id, section_code, payload)
        values = self._validated(section, payload, creating=True)
        if section_code == "profession":
            self._validate_profession_slot(character_id, values)
        with RESOURCE_LOCK.locked(("profile", f"{character_id}:{section_code}")):
            with DB.transaction() as conn:
                if section_code == "weapons":
                    count = conn.execute(
                        "SELECT COUNT(*) AS n FROM character_equipped_weapons WHERE character_id = ?",
                        (character_id,),
                    ).fetchone()["n"]
                    if count >= 3:
                        raise ProfileValidationError("یک کاراکتر حداکثر سه سلاح مجهز میتواند داشته باشد")
                    slot_index = int(values.get("slot_index", 0))
                    self._validate_weapon_slot(conn, character_id, slot_index, -1)
                    if values.get("is_primary"):
                        existing = conn.execute(
                            "SELECT id FROM character_equipped_weapons WHERE character_id = ? AND is_primary = 1",
                            (character_id,),
                        ).fetchone()
                        if existing:
                            raise ProfileValidationError("فقط یک سلاح میتواند اصلی باشد")
                columns = ["character_id", *values.keys()]
                placeholders = ["?"] * len(columns)
                cursor = conn.execute(
                    f"INSERT INTO {section.table} ({', '.join(columns)}) "
                    f"VALUES ({', '.join(placeholders)})",
                    (character_id, *values.values()),
                )
                record_id = cursor.lastrowid
                self._audit(conn, actor_id, char, section, "create", record_id, None, values)
        return {"id": record_id, **values}

    def upsert_single(self, actor_id: int, character_id: int, section_code: str,
                      payload: Dict[str, Any]) -> Dict[str, Any]:
        char = self.require_write(actor_id, character_id, section_code)
        section = SECTIONS.get(section_code)
        if section is None or section.mode != "single" or not section.table:
            raise ProfileError("not_writable", "این بخش قابل ویرایش نیست")
        values = self._validated(section, payload, creating=False)
        with RESOURCE_LOCK.locked(("profile", f"{character_id}:{section_code}")):
            with DB.transaction() as conn:
                old_row = conn.execute(
                    f"SELECT * FROM {section.table} WHERE character_id = ?", (character_id,)
                ).fetchone()
                old = dict(old_row) if old_row else None
                if old is None:
                    columns = ["character_id", *values.keys()]
                    conn.execute(
                        f"INSERT INTO {section.table} ({', '.join(columns)}) "
                        f"VALUES ({', '.join(['?'] * len(columns))})",
                        (character_id, *values.values()),
                    )
                else:
                    if values:
                        assignments = ", ".join(f"{key} = ?" for key in values)
                        conn.execute(
                            f"UPDATE {section.table} SET {assignments}, updated_at = CURRENT_TIMESTAMP "
                            "WHERE character_id = ?",
                            (*values.values(), character_id),
                        )
                self._audit(conn, actor_id, char, section, "upsert", character_id, old, values)
        return {"character_id": character_id, **values}

    def update(self, actor_id: int, character_id: int, section_code: str,
               record_id: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
        char = self.require_write(actor_id, character_id, section_code)
        section = SECTIONS.get(section_code)
        if section is None or section.mode == "integration" or not section.table:
            raise ProfileError("not_writable", "این بخش قابل ویرایش نیست")
        values = self._validated(section, payload, creating=False)
        if not values:
            raise ProfileValidationError("فیلدی برای بهروزرسانی ارائه نشد")

        if section.mode == "single":
            return self.upsert_single(actor_id, character_id, section_code, payload)

        try:
            record_id = int(record_id)
        except (TypeError, ValueError):
            raise ProfileValidationError("شناسهٔ رکورد نامعتبر است")
        with RESOURCE_LOCK.locked(("profile", f"{character_id}:{section_code}")):
            with DB.transaction() as conn:
                row = conn.execute(
                    f"SELECT * FROM {section.table} WHERE id = ? AND character_id = ?",
                    (record_id, character_id),
                ).fetchone()
                if row is None:
                    raise ProfileError("not_found", "رکورد یافت نشد")
                if section_code == "weapons" and "slot_index" in values:
                    self._validate_weapon_slot(conn, character_id, values["slot_index"], record_id)
                if section_code == "profession" and "slot" in values:
                    self._validate_profession_slot(character_id, values, exclude_id=record_id)
                assignments = ", ".join(f"{key} = ?" for key in values)
                conn.execute(
                    f"UPDATE {section.table} SET {assignments}, updated_at = CURRENT_TIMESTAMP "
                    "WHERE id = ? AND character_id = ?",
                    (*values.values(), record_id, character_id),
                )
                self._audit(conn, actor_id, char, section, "update", record_id, dict(row), values)
        return {"id": record_id, **values}

    def delete(self, actor_id: int, character_id: int, section_code: str, record_id: Any) -> bool:
        char = self.require_write(actor_id, character_id, section_code)
        section = SECTIONS.get(section_code)
        if section is None or section.mode != "collection" or not section.table:
            raise ProfileError("not_writable", "این رکورد قابل حذف نیست")
        try:
            record_id = int(record_id)
        except (TypeError, ValueError):
            raise ProfileValidationError("شناسهٔ رکورد نامعتبر است")
        with RESOURCE_LOCK.locked(("profile", f"{character_id}:{section_code}")):
            with DB.transaction() as conn:
                row = conn.execute(
                    f"SELECT * FROM {section.table} WHERE id = ? AND character_id = ?",
                    (record_id, character_id),
                ).fetchone()
                if row is None:
                    raise ProfileError("not_found", "رکورد یافت نشد")
                conn.execute(
                    f"DELETE FROM {section.table} WHERE id = ? AND character_id = ?",
                    (record_id, character_id),
                )
                self._audit(conn, actor_id, char, section, "delete", record_id, dict(row), None)
        return True

    def delete_all(self, actor_id: int, character_id: int, section_code: str) -> int:
        """Authorized reset of one section for exactly one character."""
        char = self.require_write(actor_id, character_id, section_code)
        section = SECTIONS.get(section_code)
        if not section or not section.table or section.mode == "integration":
            raise ProfileError("not_writable", "این بخش قابل بازنشانی نیست")
        with RESOURCE_LOCK.locked(("profile", f"{character_id}:{section_code}:all")):
            with DB.transaction() as conn:
                rows = conn.execute(
                    f"SELECT * FROM {section.table} WHERE character_id = ?", (character_id,)
                ).fetchall()
                conn.execute(
                    f"DELETE FROM {section.table} WHERE character_id = ?", (character_id,)
                )
                self._audit(conn, actor_id, char, section, "reset", character_id,
                            [dict(row) for row in rows], None)
        return len(rows)

    # ------------------------------------------------------------- helpers
    def _validated(self, section: SectionSpec, payload: Dict[str, Any], creating: bool) -> Dict[str, Any]:
        allowed = {spec.key: spec for spec in section.fields}
        values: Dict[str, Any] = {}
        for key, raw in (payload or {}).items():
            if key not in allowed:
                raise ProfileValidationError(f"فیلد مجاز نیست: {key}")
            values[key] = _coerce(raw, allowed[key])
        if creating:
            for spec in section.fields:
                if spec.required and values.get(spec.key) in (None, ""):
                    raise ProfileValidationError(f"{spec.display_label()} الزامی است")
        if section.code == "resistance" and "immunity" in values:
            values["immunity"] = 1 if values["immunity"] else 0
        return values

    def _validate_weapon_slot(self, conn, character_id: int, slot_index: int, exclude_id: int) -> None:
        if slot_index not in (1, 2, 3):
            raise ProfileValidationError("اسلات سلاح باید ۱، ۲ یا ۳ باشد")
        row = conn.execute(
            "SELECT id FROM character_equipped_weapons WHERE character_id = ? AND slot_index = ? AND id <> ?",
            (character_id, slot_index, exclude_id),
        ).fetchone()
        if row:
            raise ProfileValidationError("این اسلات سلاح پر است")

    def _validate_profession_slot(self, character_id: int, values: Dict[str, Any],
                                  exclude_id: Optional[int] = None) -> None:
        slot = values.get("slot")
        if slot not in ("primary", "secondary", "additional"):
            raise ProfileValidationError("نوع شغل نامعتبر است")
        query = "SELECT id FROM character_professions WHERE character_id = ? AND slot = ?"
        params: List[Any] = [character_id, slot]
        if exclude_id is not None:
            query += " AND id <> ?"
            params.append(exclude_id)
        if DB.fetchone(query, tuple(params)):
            raise ProfileValidationError("این اسلات شغل قبلاً پر شده است")

    def _audit(self, conn, actor_id: int, char, section: SectionSpec,
               action: str, record_id: Any, old: Any, new: Any) -> None:
        LOGGER.audit(
            f"profile.{section.code}.{action}",
            actor_id=int(actor_id),
            target_type="character",
            target_id=str(char.id),
            old_value=old,
            new_value=new,
            reason=f"extended profile {action}",
            reference_id=f"profile:{char.id}:{section.code}:{record_id}",
            section=section.code,
            record_id=str(record_id),
        )

    # --------------------------------------------- profession custom data
    def set_profession_data(self, actor_id: int, character_id: int, profession_id: int,
                            data_key: str, data_value: Any) -> Dict[str, Any]:
        char = self.require_write(actor_id, character_id, "profession")
        if not data_key or len(data_key) > 64:
            raise ProfileValidationError("کلید داده نامعتبر است")
        with RESOURCE_LOCK.locked(("profile", f"{character_id}:profession_data")):
            with DB.transaction() as conn:
                owned = conn.execute(
                    "SELECT id FROM character_professions WHERE id = ? AND character_id = ?",
                    (profession_id, character_id),
                ).fetchone()
                if not owned:
                    raise ProfileError("not_found", "رکورد شغل یافت نشد")
                conn.execute(
                    "INSERT INTO character_profession_data "
                    "(character_id, profession_id, data_key, data_value, updated_at) "
                    "VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP) "
                    "ON CONFLICT(profession_id, data_key) DO UPDATE SET "
                    "data_value = excluded.data_value, updated_at = CURRENT_TIMESTAMP",
                    (character_id, profession_id, data_key, _format_value(data_value)),
                )
                self._audit(conn, actor_id, char, SECTIONS["profession"], "data",
                            profession_id, None, {data_key: _format_value(data_value)})
        return {"profession_id": profession_id, "data_key": data_key, "data_value": _format_value(data_value)}

    def get_profession_data(self, actor_id: int, character_id: int, profession_id: int) -> Dict[str, str]:
        self.require_view(actor_id, character_id, "profession")
        owned = DB.fetchone(
            "SELECT id FROM character_professions WHERE id = ? AND character_id = ?",
            (profession_id, character_id),
        )
        if not owned:
            raise ProfileError("not_found", "رکورد شغل یافت نشد")
        rows = DB.fetchall(
            "SELECT data_key, data_value FROM character_profession_data WHERE profession_id = ? ORDER BY data_key",
            (profession_id,),
        )
        return {row["data_key"]: row["data_value"] for row in rows}

    def record_owner(self, section_code: str, record_id: int) -> Optional[int]:
        """Resolve a record's character id so callbacks can never cross profiles."""
        section = SECTIONS.get(section_code)
        if not section or not section.table or section.mode != "collection":
            return None
        row = DB.fetchone(
            f"SELECT character_id FROM {section.table} WHERE id = ?", (record_id,)
        )
        return row["character_id"] if row else None


CHARACTER_PROFILE_SERVICE = CharacterProfileService()
