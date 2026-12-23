import json
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any
from datetime import datetime

from config.game_config import (
    Race, Specialization, CombatRank,
    RACE_ATTRIBUTES, SPECIALIZATION_ATTRIBUTES, TYPE_LABELS,
    STATS_CONFIG, GAME_CONFIG, RANK_LABELS
)
from database.database import DB
from services.logging_service import LOGGER
from services.permissions import PERMISSION_SERVICE, Permission
from services.locking import RESOURCE_LOCK

MAX_STAT_DELTA = 100


@dataclass
class CharacterStats:
    strength: int = 5
    dexterity: int = 5
    vigor: int = 5
    stamina: int = 5
    intelligence: int = 5
    mana: int = 5
    faith: int = 5
    luck: int = 5

    def to_dict(self) -> Dict[str, int]:
        return {
            "strength": self.strength,
            "dexterity": self.dexterity,
            "vigor": self.vigor,
            "stamina": self.stamina,
            "intelligence": self.intelligence,
            "mana": self.mana,
            "faith": self.faith,
            "luck": self.luck,
        }

    def get(self, stat: str) -> int:
        return getattr(self, stat, 0)

    def add(self, stat: str, value: int):
        current = getattr(self, stat, 0)
        setattr(self, stat, current + value)

    def total(self) -> int:
        return sum(self.to_dict().values())


@dataclass
class CharacterCombatState:
    hp: int = 100
    max_hp: int = 100
    current_stamina: int = 100
    max_stamina: int = 100
    current_mana: int = 100
    max_mana: int = 100
    is_dead: bool = False
    death_count: int = 0


@dataclass
class DerivedStats:
    """Central derived-combat-stat computation (Derived Stats phase).

    All formulas are config-driven (``GameConfig.combat``), fed by race-modified
    raw stats and scaled by level. Kept on :class:`Character` as the single
    source of truth; ``CombatantState`` in the engine just carries the results.
    """
    max_hp: int
    max_stamina: int
    max_mana: int
    physical_defense: int
    initiative_floor: int
    critical_threshold: int

    def to_dict(self) -> Dict[str, int]:
        return {
            "max_hp": self.max_hp,
            "max_stamina": self.max_stamina,
            "max_mana": self.max_mana,
            "physical_defense": self.physical_defense,
            "initiative_floor": self.initiative_floor,
            "critical_threshold": self.critical_threshold,
        }


@dataclass
class Character:
    id: int
    telegram_id: int
    name: str
    race: Race
    sylvaris: bool
    specialization: Specialization
    level: int = 1
    xp: int = 0
    combat_rank: CombatRank = CombatRank.D
    stats: CharacterStats = field(default_factory=CharacterStats)
    unallocated_stat_points: int = 0
    unallocated_skill_points: int = 0
    combat_state: CharacterCombatState = field(default_factory=CharacterCombatState)
    is_active: bool = True
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    def get_max_hp(self) -> int:
        c = GAME_CONFIG.combat
        return (
            c.hp_formula_base
            + self.get_stat_with_race_mod("vigor") * c.hp_formula_vigor_multiplier
            + (self.level - 1) * c.level_hp_multiplier
        )

    def get_max_stamina(self) -> int:
        c = GAME_CONFIG.combat
        return (
            c.max_stamina
            + self.get_stat_with_race_mod("stamina") * c.stamina_formula_stat_multiplier
            + (self.level - 1) * c.level_stamina_multiplier
        )

    def get_max_mana(self) -> int:
        c = GAME_CONFIG.combat
        return (
            c.mana_formula_base
            + self.get_stat_with_race_mod("mana") * c.mana_formula_mana_multiplier
            + int(self.get_stat_with_race_mod("intelligence") * c.mana_formula_int_multiplier)
            + (self.level - 1) * c.level_mana_multiplier
        )

    def compute_derived_stats(self) -> DerivedStats:
        c = GAME_CONFIG.combat
        luck_mod = int(self.get_stat_with_race_mod("luck") * c.luck_critical_bonus_per_point)
        return DerivedStats(
            max_hp=self.get_max_hp(),
            max_stamina=self.get_max_stamina(),
            max_mana=self.get_max_mana(),
            physical_defense=(
                self.get_stat_with_race_mod("dexterity") * c.defense_dexterity_multiplier
                + self.get_stat_with_race_mod("vigor") * c.defense_vigor_multiplier
            ),
            initiative_floor=(
                self.get_stat_with_race_mod("dexterity") * c.initiative_dexterity_multiplier
                + self.get_stat_with_race_mod("intelligence") * c.initiative_intelligence_multiplier
            ),
            critical_threshold=max(1, c.critical_threshold - luck_mod),
        )

    def recalculate_derived_stats(self):
        derived = self.compute_derived_stats()
        self.combat_state.max_hp = derived.max_hp
        self.combat_state.max_stamina = derived.max_stamina
        self.combat_state.max_mana = derived.max_mana

        if self.combat_state.hp > self.combat_state.max_hp:
            self.combat_state.hp = self.combat_state.max_hp
        if self.combat_state.current_stamina > self.combat_state.max_stamina:
            self.combat_state.current_stamina = self.combat_state.max_stamina
        if self.combat_state.current_mana > self.combat_state.max_mana:
            self.combat_state.current_mana = self.combat_state.max_mana

    @property
    def types(self) -> List[Specialization]:
        """All types of this character, oldest assignment first."""
        rows = DB.fetchall(
            "SELECT type_id FROM character_types WHERE character_id = ? "
            "ORDER BY assigned_at, rowid",
            (self.id,),
        )
        return [Specialization(r["type_id"]) for r in rows]

    def get_stat_with_race_mod(self, stat: str) -> int:
        base = self.stats.get(stat)
        race_attrs = RACE_ATTRIBUTES.get(self.race)
        race_mod = race_attrs.stat_modifiers.get(stat, 0) if race_attrs else 0
        return base + race_mod

    def get_all_stats_with_mods(self) -> Dict[str, int]:
        result = {}
        for stat in STATS_CONFIG.keys():
            result[stat] = self.get_stat_with_race_mod(stat)
        return result

    def to_profile_dict(self) -> Dict[str, Any]:
        stats_with_mods = self.get_all_stats_with_mods()
        return {
            "id": self.id,
            "name": self.name,
            "race": self.race.value,
            "sylvaris": self.sylvaris,
            "specialization": self.specialization.value,
            "types": [t.value for t in self.types],
            "level": self.level,
            "xp": self.xp,
            "xp_to_next": self.get_xp_to_next_level(),
            "combat_rank": self.combat_rank.value,
            "combat_rank_label": RANK_LABELS.get(self.combat_rank, ""),
            "stats": {
                k: {"base": self.stats.get(k), "modified": v}
                for k, v in stats_with_mods.items()
            },
            "hp": f"{self.combat_state.hp} / {self.combat_state.max_hp}",
            "stamina": f"{self.combat_state.current_stamina} / {self.combat_state.max_stamina}",
            "mana": f"{self.combat_state.current_mana} / {self.combat_state.max_mana}",
            "unallocated_stat_points": self.unallocated_stat_points,
            "unallocated_skill_points": self.unallocated_skill_points,
            "is_dead": self.combat_state.is_dead,
            "death_count": self.combat_state.death_count,
        }

    def get_xp_to_next_level(self) -> int:
        return GAME_CONFIG.level.xp_per_level_base * (self.level ** GAME_CONFIG.level.xp_per_level_multiplier)

    def can_level_up(self) -> bool:
        return self.xp >= self.get_xp_to_next_level()


class CharacterService:
    def __init__(self):
        self._init_races_and_specializations()

    def _init_races_and_specializations(self):
        for race in Race:
            attrs = RACE_ATTRIBUTES.get(race)
            if attrs:
                DB.execute(
                    """
                    INSERT OR REPLACE INTO races (id, name, description, stat_modifiers, resistances, abilities, nexus_interaction)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        race.value,
                        race.value,
                        attrs.description,
                        json.dumps(attrs.stat_modifiers),
                        json.dumps(attrs.resistances),
                        json.dumps(attrs.abilities),
                        json.dumps(attrs.nexus_interaction),
                    )
                )

        for spec in Specialization:
            attrs = SPECIALIZATION_ATTRIBUTES.get(spec)
            if attrs:
                DB.execute(
                    """
                    INSERT OR REPLACE INTO specializations (id, name, description, primary_stats, secondary_stats, combat_role, starting_skills)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        spec.value,
                        spec.value,
                        attrs.description,
                        json.dumps(attrs.primary_stats),
                        json.dumps(attrs.secondary_stats),
                        attrs.combat_role,
                        json.dumps(attrs.starting_skills),
                    )
                )

        # Keep the removed Human value in the database only for legacy records
        # and automated fixtures; it is deliberately absent from the creation UI.
        DB.execute(
            "INSERT OR IGNORE INTO races (id, name, description, stat_modifiers, resistances, abilities, nexus_interaction) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("Human", "Human", "Legacy race (not selectable)", "{}", "{}", "[]", "{}"),
        )

        # Migrate persisted legacy race IDs without losing existing characters.
        DB.execute("UPDATE characters SET race_id = ? WHERE race_id = ?", (Race.CYPHRA.value, "Cyphra"))
        DB.execute("DELETE FROM races WHERE id = ?", ("Cyphra",))

    def create_character(
        self,
        telegram_id: int,
        name: str,
        race: Race,
        specialization: Specialization = Specialization.UNASSIGNED,
    ) -> Optional[Character]:
        # Phase 3 / C0.7: only one character may be created per Telegram user
        # at a time (double-submit protection for the creation flow).
        with RESOURCE_LOCK.locked(("char_owner", telegram_id)):
            return self._create_character_locked(telegram_id, name, race, specialization)

    def _create_character_locked(
        self,
        telegram_id: int,
        name: str,
        race: Race,
        specialization: Specialization = Specialization.UNASSIGNED,
    ) -> Optional[Character]:
        existing = self.get_active_character(telegram_id)
        if existing:
            return None

        char_count = DB.fetchone("SELECT COUNT(*) as cnt FROM characters WHERE telegram_id = ?", (telegram_id,))
        if char_count and char_count["cnt"] >= 3:
            return None

        stats = CharacterStats()

        char = Character(
            id=0,
            telegram_id=telegram_id,
            name=name,
            race=race,
            sylvaris=True,
            specialization=specialization,
            stats=stats,
        )
        char.recalculate_derived_stats()

        cursor = DB.execute(
            """
            INSERT INTO characters (
                telegram_id, name, race_id, sylvaris, specialization_id,
                level, xp, combat_rank,
                strength, dexterity, vigor, stamina, intelligence, mana, faith, luck,
                hp, max_hp, current_stamina, max_stamina, current_mana, max_mana,
                unallocated_stat_points, unallocated_skill_points
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                telegram_id, name, race.value, 1, specialization.value,
                1, 0, CombatRank.D.value,
                stats.strength, stats.dexterity, stats.vigor, stats.stamina,
                stats.intelligence, stats.mana, stats.faith, stats.luck,
                char.combat_state.hp, char.combat_state.max_hp,
                char.combat_state.current_stamina, char.combat_state.max_stamina,
                char.combat_state.current_mana, char.combat_state.max_mana,
                0, 0,
            )
        )

        char_id = cursor.lastrowid
        char.id = char_id

        self._create_account(char_id)
        self._unlock_starting_skills(char_id, specialization)

        LOGGER.character(
            f"Character created: {name} ({race.value} {specialization.value})",
            actor_id=telegram_id,
            target_type="character",
            target_id=str(char_id),
        )

        return char

    def _create_account(self, character_id: int):
        DB.execute(
            "INSERT OR IGNORE INTO accounts (character_id, balance) VALUES (?, ?)",
            (character_id, GAME_CONFIG.economy.starting_balance)
        )

    def _unlock_starting_skills(self, character_id: int, specialization: Specialization):
        attrs = SPECIALIZATION_ATTRIBUTES.get(specialization)
        if not attrs or not attrs.starting_skills:
            return

        # starting_skills are display names; resolve them to real skill ids
        # so the FK on character_skills.skill_id is not violated (skills are
        # stored with snake_case ids). Unknown names are skipped, not fatal.
        names = list(attrs.starting_skills)
        placeholders = ",".join("?" * len(names))
        rows = DB.fetchall(
            f"SELECT id, name FROM skills WHERE name IN ({placeholders})",
            tuple(names),
        )
        resolved = {row["name"]: row["id"] for row in rows}

        for name in names:
            skill_id = resolved.get(name)
            if skill_id is None:
                LOGGER.system(
                    f"Starting skill {name!r} not found; skipping for character {character_id}", level="WARNING"
                )
                continue
            DB.execute(
                """
                INSERT OR IGNORE INTO character_skills (character_id, skill_id)
                VALUES (?, ?)
                """,
                (character_id, skill_id)
            )

    def get_character(self, character_id: int) -> Optional[Character]:
        row = DB.fetchone("SELECT * FROM characters WHERE id = ?", (character_id,))
        if not row:
            return None
        return self._row_to_character(row)

    def get_active_character(self, telegram_id: int) -> Optional[Character]:
        row = DB.fetchone(
            "SELECT * FROM characters WHERE telegram_id = ? AND is_active = 1",
            (telegram_id,)
        )
        if not row:
            return None
        return self._row_to_character(row)

    def get_all_characters(self, telegram_id: int) -> List[Character]:
        rows = DB.fetchall(
            "SELECT * FROM characters WHERE telegram_id = ? AND is_active = 1",
            (telegram_id,)
        )
        return [self._row_to_character(row) for row in rows]

    def _row_to_character(self, row: Dict) -> Character:
        stats = CharacterStats(
            strength=row["strength"],
            dexterity=row["dexterity"],
            vigor=row["vigor"],
            stamina=row["stamina"],
            intelligence=row["intelligence"],
            mana=row["mana"],
            faith=row["faith"],
            luck=row["luck"],
        )

        combat_state = CharacterCombatState(
            hp=row["hp"],
            max_hp=row["max_hp"],
            current_stamina=row["current_stamina"],
            max_stamina=row["max_stamina"],
            current_mana=row["current_mana"],
            max_mana=row["max_mana"],
            is_dead=bool(row["is_dead"]),
            death_count=row["death_count"],
        )

        char = Character(
            id=row["id"],
            telegram_id=row["telegram_id"],
            name=row["name"],
            race=Race(row["race_id"]),
            sylvaris=bool(row["sylvaris"]),
            specialization=Specialization(row["specialization_id"]),
            level=row["level"],
            xp=row["xp"],
            combat_rank=CombatRank(row["combat_rank"]),
            stats=stats,
            unallocated_stat_points=row["unallocated_stat_points"],
            unallocated_skill_points=row["unallocated_skill_points"],
            combat_state=combat_state,
            is_active=bool(row["is_active"]),
            created_at=datetime.fromisoformat(row["created_at"]) if row["created_at"] else None,
            updated_at=datetime.fromisoformat(row["updated_at"]) if row["updated_at"] else None,
        )
        # Derived Stats phase: maxima are derived (formula-led) rather than
        # stored-led, so refresh them in memory on every load. Current values
        # are preserved (only clamped); the DB row is fixed on the next write.
        char.recalculate_derived_stats()
        return char

    def update_character(self, character: Character) -> bool:
        # C0.7: serialize full-object writes per character to prevent
        # lost updates from two concurrent readers writing back stale state.
        # Calls from already-locked methods are re-entrant (RLock).
        with RESOURCE_LOCK.locked(("char", character.id)):
            character.recalculate_derived_stats()
            result = DB.execute(
                """
                UPDATE characters SET
                    name = ?, race_id = ?, sylvaris = ?,
                    level = ?, xp = ?, combat_rank = ?,
                    strength = ?, dexterity = ?, vigor = ?, stamina = ?,
                    intelligence = ?, mana = ?, faith = ?, luck = ?,
                    hp = ?, max_hp = ?, current_stamina = ?, max_stamina = ?,
                    current_mana = ?, max_mana = ?,
                    unallocated_stat_points = ?, unallocated_skill_points = ?,
                    is_dead = ?, death_count = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    character.name, character.race.value, int(character.sylvaris),
                    character.level, character.xp, character.combat_rank.value,
                    character.stats.strength, character.stats.dexterity, character.stats.vigor, character.stats.stamina,
                    character.stats.intelligence, character.stats.mana, character.stats.faith, character.stats.luck,
                    character.combat_state.hp, character.combat_state.max_hp,
                    character.combat_state.current_stamina, character.combat_state.max_stamina,
                    character.combat_state.current_mana, character.combat_state.max_mana,
                    character.unallocated_stat_points, character.unallocated_skill_points,
                    int(character.combat_state.is_dead), character.combat_state.death_count,
                    character.id,
                )
            )
            return result.rowcount > 0

    def allocate_stat_point(self, character_id: int, stat: str, actor_id: int) -> tuple[bool, str]:
        with RESOURCE_LOCK.locked(("char", character_id)):
            return self._allocate_stat_point_locked(character_id, stat, actor_id)

    def _allocate_stat_point_locked(self, character_id: int, stat: str, actor_id: int) -> tuple[bool, str]:
        if not PERMISSION_SERVICE.has_permission(actor_id, Permission.CHARACTER_STATS_MODIFY):
            char = self.get_character(character_id)
            if not char or char.telegram_id != actor_id:
                return False, "شما اجازه تغییر این کاراکتر را ندارید"

        char = self.get_character(character_id)
        if not char:
            return False, "کاراکتر یافت نشد"

        if char.unallocated_stat_points <= 0:
            return False, "поینت آزاد وجود ندارد"

        if stat not in STATS_CONFIG:
            return False, "استت نامعتبر"

        old_value = char.stats.get(stat)
        char.stats.add(stat, GAME_CONFIG.stat_points_reward_per_point)
        char.unallocated_stat_points -= 1
        char.recalculate_derived_stats()

        self.update_character(char)

        DB.execute(
            """
            INSERT INTO character_stat_history (character_id, stat_name, old_value, new_value, change_reason, changed_by)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (character_id, stat, old_value, char.stats.get(stat), "stat_point_allocation", actor_id)
        )

        LOGGER.character(
            f"Stat allocated: {stat} {old_value} -> {char.stats.get(stat)}",
            actor_id=actor_id,
            target_type="character",
            target_id=str(character_id),
            metadata={"stat": stat, "old": old_value, "new": char.stats.get(stat)}
        )

        return True, f"{STATS_CONFIG[stat].name} به {char.stats.get(stat)} افزایش یافت"

    def modify_character_stat(
        self,
        character_id: int,
        stat: str,
        delta: int,
        actor_id: int,
        reason: str = "",
    ) -> tuple[bool, str, Dict[str, Any]]:
        """Direct, bounded stat modification (admin/GM path).

        Clamps to a floor of 0, writes a stat-history record and logs. Returns
        (ok, message, detail) where detail carries before/after stat values.
        """
        with RESOURCE_LOCK.locked(("char", character_id)):
            return self._modify_character_stat_locked(
                character_id, stat, delta, actor_id, reason
            )

    def _modify_character_stat_locked(
        self,
        character_id: int,
        stat: str,
        delta: int,
        actor_id: int,
        reason: str = "",
    ) -> tuple[bool, str, Dict[str, Any]]:
        char = self.get_character(character_id)
        if not char:
            return False, "کاراکتر یافت نشد", {}

        if stat not in STATS_CONFIG:
            return False, "استت نامعتبر", {}

        if delta == 0 or abs(delta) > MAX_STAT_DELTA:
            return (
                False,
                f"تغییر باید بین {MAX_STAT_DELTA} و {MAX_STAT_DELTA} باشد (به‌جز صفر)",
                {},
            )

        old_value = char.stats.get(stat)
        new_value = max(0, old_value + delta)
        char.stats.add(stat, new_value - old_value)
        char.recalculate_derived_stats()

        self.update_character(char)

        DB.execute(
            """
            INSERT INTO character_stat_history (character_id, stat_name, old_value, new_value, change_reason, changed_by)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (character_id, stat, old_value, char.stats.get(stat), reason or "admin_stat_modify", actor_id)
        )

        LOGGER.character(
            f"Admin stat mod: {stat} {old_value} -> {char.stats.get(stat)} (by {actor_id})",
            actor_id=actor_id,
            target_type="character",
            target_id=str(character_id),
            metadata={"stat": stat, "old": old_value, "new": char.stats.get(stat), "reason": reason}
        )

        return True, (
            f"{STATS_CONFIG[stat].name} از {old_value} به {char.stats.get(stat)} تغییر کرد"
        ), {"stat": stat, "before": old_value, "after": char.stats.get(stat)}

    def add_xp(self, character_id: int, amount: int, actor_id: int) -> tuple[bool, str, bool]:
        with RESOURCE_LOCK.locked(("char", character_id)):
            return self._add_xp_locked(character_id, amount, actor_id)

    def _add_xp_locked(self, character_id: int, amount: int, actor_id: int) -> tuple[bool, str, bool]:
        char = self.get_character(character_id)
        if not char:
            return False, "کاراکتر یافت نشد", False

        old_level = char.level
        char.xp += amount
        leveled_up = False

        while char.can_level_up():
            char.xp -= char.get_xp_to_next_level()
            char.level += 1
            char.unallocated_stat_points += GAME_CONFIG.level.stat_points_per_level
            char.unallocated_skill_points += GAME_CONFIG.level.skill_points_per_level
            leveled_up = True

        self.update_character(char)

        LOGGER.character(
            f"XP added: {amount}, Level: {old_level} -> {char.level}",
            actor_id=actor_id,
            target_type="character",
            target_id=str(character_id),
            metadata={"xp_added": amount, "old_level": old_level, "new_level": char.level}
        )

        msg = f"+{amount} XP"
        if leveled_up:
            msg += f"\n⭐ Level Up! {old_level} → {char.level}"
            msg += f"\n+{GAME_CONFIG.level.stat_points_per_level} Stat Points"
            msg += f"\n+{GAME_CONFIG.level.skill_points_per_level} Skill Points"

        return True, msg, leveled_up

    def add_type(self, character_id: int, specialization: Specialization, actor_id: int) -> tuple[bool, str]:
        return self._change_type(character_id, specialization, actor_id, add=True)

    def remove_type(self, character_id: int, specialization: Specialization, actor_id: int) -> tuple[bool, str]:
        return self._change_type(character_id, specialization, actor_id, add=False)

    def _change_type(self, character_id: int, specialization: Specialization,
                     actor_id: int, add: bool) -> tuple[bool, str]:
        if not PERMISSION_SERVICE.is_admin_or_above(actor_id):
            return False, "فقط ادمین و Owner مجاز به تغییر تیپ هستند"
        if specialization == Specialization.UNASSIGNED:
            return False, "تیپ نامعتبر است"
        label = TYPE_LABELS[specialization]
        with RESOURCE_LOCK.locked(("char", character_id)):
            char = self.get_character(character_id)
            if not char:
                return False, "کاراکتر یافت نشد"
            before = [t.value for t in char.types]
            if add == (specialization.value in before):
                return False, (f"{char.name} از قبل تیپ {label} را دارد" if add
                               else f"{char.name} تیپ {label} را ندارد")
            if add:
                DB.execute(
                    "INSERT INTO character_types (character_id, type_id, assigned_by) VALUES (?, ?, ?)",
                    (character_id, specialization.value, actor_id),
                )
            else:
                DB.execute(
                    "DELETE FROM character_types WHERE character_id = ? AND type_id = ?",
                    (character_id, specialization.value),
                )
            after = [t.value for t in char.types]
            DB.execute(
                "UPDATE characters SET specialization_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (after[0] if after else Specialization.UNASSIGNED.value, character_id),
            )
            if add:
                self._unlock_starting_skills(character_id, specialization)
        LOGGER.character(
            f"Character type {'added' if add else 'removed'}: {specialization.value}",
            actor_id=actor_id, target_type="character", target_id=str(character_id),
            metadata={"before": before, "after": after},
        )
        verb = "اضافه شد" if add else "حذف شد"
        return True, f"تیپ {label} برای {char.name} {verb}"

    def update_combat_rank(self, character_id: int, new_rank: CombatRank, actor_id: int) -> bool:
        with RESOURCE_LOCK.locked(("char", character_id)):
            return self._update_combat_rank_locked(character_id, new_rank, actor_id)

    def _update_combat_rank_locked(self, character_id: int, new_rank: CombatRank, actor_id: int) -> bool:
        if not PERMISSION_SERVICE.has_permission(actor_id, Permission.CHARACTER_STATS_MODIFY):
            return False

        char = self.get_character(character_id)
        if not char:
            return False

        old_rank = char.combat_rank
        char.combat_rank = new_rank
        self.update_character(char)

        LOGGER.audit(
            "combat_rank_changed",
            actor_id,
            "character",
            str(character_id),
            old_value=old_rank.value,
            new_value=new_rank.value,
            reason="GM/Admin rank update"
        )
        return True

    def heal_character(self, character_id: int, hp_amount: int = None, stamina_amount: int = None, mana_amount: int = None) -> bool:
        ok, _ = self.modify_combat_state(
            character_id,
            hp_delta=hp_amount or 0,
            stamina_delta=stamina_amount or 0,
            mana_delta=mana_amount or 0,
            reason="heal",
        )
        return ok

    def damage_character(self, character_id: int, damage: int) -> bool:
        ok, _ = self.modify_combat_state(
            character_id,
            hp_delta=-damage if damage and damage > 0 else 0,
            reason="damage",
        )
        return ok

    def modify_combat_state(
        self,
        character_id: int,
        hp_delta: int = 0,
        stamina_delta: int = 0,
        mana_delta: int = 0,
        reason: str = "",
        actor_id: Optional[int] = None,
    ) -> tuple[bool, Dict]:
        with RESOURCE_LOCK.locked(("char", character_id)):
            return self._modify_combat_state_locked(
                character_id, hp_delta, stamina_delta, mana_delta, reason, actor_id
            )

    def _modify_combat_state_locked(
        self,
        character_id: int,
        hp_delta: int = 0,
        stamina_delta: int = 0,
        mana_delta: int = 0,
        reason: str = "",
        actor_id: Optional[int] = None,
    ) -> tuple[bool, Dict]:
        """Central, validated point for changing a character's combat state.

        Everything that alters HP / stamina / mana must go through here so the
        change is clamped, death is tracked, and a history record is written.
        Returns (success, detail) where detail holds actual applied deltas.
        """
        char = self.get_character(character_id)
        if not char:
            return False, {"error": "کاراکتر یافت نشد"}

        changed: Dict[str, tuple] = {}
        detail: Dict[str, Any] = {"hp": 0, "stamina": 0, "mana": 0, "died": False}

        if hp_delta:
            hp_before = char.combat_state.hp
            char.combat_state.hp = max(0, min(char.combat_state.max_hp, hp_before + hp_delta))
            detail["hp"] = char.combat_state.hp - hp_before
            if hp_before > 0 and char.combat_state.hp <= 0:
                char.combat_state.death_count += 1
                detail["died"] = True
            char.combat_state.is_dead = char.combat_state.hp <= 0
            changed["hp"] = (hp_before, char.combat_state.hp)

        if stamina_delta:
            sta_before = char.combat_state.current_stamina
            char.combat_state.current_stamina = max(0, min(char.combat_state.max_stamina, sta_before + stamina_delta))
            detail["stamina"] = char.combat_state.current_stamina - sta_before
            changed["stamina"] = (sta_before, char.combat_state.current_stamina)

        if mana_delta:
            mana_before = char.combat_state.current_mana
            char.combat_state.current_mana = max(0, min(char.combat_state.max_mana, mana_before + mana_delta))
            detail["mana"] = char.combat_state.current_mana - mana_before
            changed["mana"] = (mana_before, char.combat_state.current_mana)

        if not changed:
            return True, detail

        self.update_character(char)

        changed_by = None
        if actor_id is not None and actor_id > 0:
            actor_exists = DB.fetchone(
                "SELECT 1 FROM users WHERE telegram_id = ?", (actor_id,)
            )
            if actor_exists:
                changed_by = actor_id

        for stat_field, (old, new) in changed.items():
            DB.execute(
                """
                INSERT INTO character_stat_history (character_id, stat_name, old_value, new_value, change_reason, changed_by)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (character_id, stat_field, old, new, reason or "combat_state_modify", changed_by)
            )

        LOGGER.character(
            f"Combat state changed for #{character_id}: {[f'{k} {v[0]}->{v[1]}' for k, v in changed.items()]} ({reason})",
            actor_id=actor_id if actor_id is not None else character_id,
            target_type="character",
            target_id=str(character_id),
            metadata={"reason": reason, "changes": {k: {"old": v[0], "new": v[1]} for k, v in changed.items()}, "died": detail["died"]}
        )

        return True, detail

    def get_character_skills(self, character_id: int) -> List[Dict]:
        rows = DB.fetchall(
            """
            SELECT cs.*, s.name, s.description, s.skill_type, s.stamina_cost, s.mana_cost,
                   s.cooldown, s.target_type, s.range, s.damage_formula, s.scaling_stat,
                   s.scaling_multiplier, cs.proficiency
            FROM character_skills cs
            JOIN skills s ON cs.skill_id = s.id
            WHERE cs.character_id = ?
            """,
            (character_id,)
        )
        return [dict(row) for row in rows]


    def revive_character(self, character_id: int) -> Dict[str, Any]:
        """Revive a dead character: restore full HP/Stamina/Mana and clear is_dead.

        Returns {"before": {...}, "after": {...}} with snapshot dicts.
        Caller must validate character exists and is_dead before calling.
        """
        with RESOURCE_LOCK.locked(("char", character_id)):
            return self._revive_character_locked(character_id)

    def _revive_character_locked(self, character_id: int) -> Dict[str, Any]:
        char = self.get_character(character_id)
        if not char:
            raise ValueError("کاراکتر یافت نشد")

        before = {
            "is_dead": char.combat_state.is_dead,
            "hp": char.combat_state.hp,
            "max_hp": char.combat_state.max_hp,
            "current_stamina": char.combat_state.current_stamina,
            "current_mana": char.combat_state.current_mana,
            "death_count": char.combat_state.death_count,
        }

        char.combat_state.is_dead = False
        char.combat_state.hp = char.combat_state.max_hp
        char.combat_state.current_stamina = char.combat_state.max_stamina
        char.combat_state.current_mana = char.combat_state.max_mana

        self.update_character(char)

        after = {
            "is_dead": char.combat_state.is_dead,
            "hp": char.combat_state.hp,
            "max_hp": char.combat_state.max_hp,
            "current_stamina": char.combat_state.current_stamina,
            "current_mana": char.combat_state.current_mana,
            "death_count": char.combat_state.death_count,
        }

        LOGGER.character(
            f"Character revived: #{character_id} ({char.name})",
            actor_id=char.telegram_id,
            target_type="character",
            target_id=str(character_id),
            metadata={"before": before, "after": after},
        )

        return {"before": before, "after": after}


CHARACTER_SERVICE = CharacterService()