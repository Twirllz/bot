import json
from dataclasses import dataclass
from typing import Optional, List, Dict, Any
from enum import Enum

from database.database import DB
from config.game_config import SKILL_ABILITIES, Specialization, Race
from services.logging_service import LOGGER, LogCategory
from services.permissions import PERMISSION_SERVICE, Permission
from services.character_service import CHARACTER_SERVICE


class SkillType(str, Enum):
    ACTIVE = "active"
    PASSIVE = "passive"
    ULTIMATE = "ultimate"
    RACIAL = "racial"


class TargetType(str, Enum):
    ENEMY = "enemy"
    ALLY = "ally"
    SELF = "self"
    AREA = "area"
    ALL_ENEMIES = "all_enemies"
    ALL_ALLIES = "all_allies"


@dataclass
class Skill:
    id: str
    name: str
    description: str
    skill_type: SkillType
    specialization_id: Optional[str]
    race_id: Optional[str]
    stamina_cost: int
    mana_cost: int
    hp_cost: int
    cooldown: int
    required_level: int
    required_stats: Dict[str, int]
    prerequisite_skills: List[str]
    effects: Dict[str, Any]
    damage_formula: Optional[str]
    scaling_stat: Optional[str]
    scaling_multiplier: float
    target_type: TargetType
    range: int
    unlock_cost_sp: int
    unlock_condition: Dict[str, Any]
    is_active: bool


@dataclass
class CharacterSkill:
    id: int
    character_id: int
    skill_id: str
    skill: Skill
    current_cooldown: int
    proficiency: int
    unlocked_at: str


class SkillService:
    def __init__(self):
        self._init_default_skills()

    def _init_default_skills(self):
        for data in SKILL_ABILITIES:
            skill = self._skill_from_config(data)
            self._insert_skill(skill)

    def _skill_from_config(self, data: Dict[str, Any]) -> Skill:
        return Skill(
            id=data["id"],
            name=data["name"],
            description=data["description"],
            skill_type=SkillType(data["skill_type"]),
            specialization_id=data["specialization_id"],
            race_id=data["race_id"],
            stamina_cost=data["stamina_cost"],
            mana_cost=data["mana_cost"],
            hp_cost=data["hp_cost"],
            cooldown=data["cooldown"],
            required_level=data["required_level"],
            required_stats=dict(data.get("required_stats") or {}),
            prerequisite_skills=list(data.get("prerequisite_skills") or []),
            effects=dict(data.get("effects") or {}),
            damage_formula=data["damage_formula"],
            scaling_stat=data["scaling_stat"],
            scaling_multiplier=data["scaling_multiplier"],
            target_type=TargetType(data["target_type"]),
            range=data["range"],
            unlock_cost_sp=data["unlock_cost_sp"],
            unlock_condition=dict(data.get("unlock_condition") or {}),
            is_active=bool(data.get("is_active", True)),
        )

    def _insert_skill(self, skill: Skill):
        DB.execute(
                """
                INSERT OR REPLACE INTO skills (
                    id, name, description, skill_type, specialization_id, race_id,
                    stamina_cost, mana_cost, hp_cost, cooldown, required_level,
                    required_stats, prerequisite_skills, effects, damage_formula,
                    scaling_stat, scaling_multiplier, target_type, range,
                    unlock_cost_sp, unlock_condition, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    skill.id, skill.name, skill.description, skill.skill_type.value,
                    skill.specialization_id, skill.race_id,
                    skill.stamina_cost, skill.mana_cost, skill.hp_cost, skill.cooldown,
                    skill.required_level, json.dumps(skill.required_stats),
                    json.dumps(skill.prerequisite_skills), json.dumps(skill.effects),
                    skill.damage_formula, skill.scaling_stat, skill.scaling_multiplier,
                    skill.target_type.value, skill.range, skill.unlock_cost_sp,
                    json.dumps(skill.unlock_condition), int(skill.is_active)
                )
            )

    def get_skill(self, skill_id: str) -> Optional[Skill]:
        row = DB.fetchone("SELECT * FROM skills WHERE id = ?", (skill_id,))
        if not row:
            return None
        return self._row_to_skill(row)

    def _row_to_skill(self, row: Dict) -> Skill:
        return Skill(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            skill_type=SkillType(row["skill_type"]),
            specialization_id=row["specialization_id"],
            race_id=row["race_id"],
            stamina_cost=row["stamina_cost"],
            mana_cost=row["mana_cost"],
            hp_cost=row["hp_cost"],
            cooldown=row["cooldown"],
            required_level=row["required_level"],
            required_stats=json.loads(row["required_stats"]) if row["required_stats"] else {},
            prerequisite_skills=json.loads(row["prerequisite_skills"]) if row["prerequisite_skills"] else [],
            effects=json.loads(row["effects"]) if row["effects"] else {},
            damage_formula=row["damage_formula"],
            scaling_stat=row["scaling_stat"],
            scaling_multiplier=row["scaling_multiplier"],
            target_type=TargetType(row["target_type"]),
            range=row["range"],
            unlock_cost_sp=row["unlock_cost_sp"],
            unlock_condition=json.loads(row["unlock_condition"]) if row["unlock_condition"] else {},
            is_active=bool(row["is_active"]),
        )

    def get_character_skills(self, character_id: int) -> List[CharacterSkill]:
        rows = DB.fetchall(
            """
            SELECT cs.*, s.name, s.description, s.skill_type, s.specialization_id, s.race_id,
                   s.stamina_cost, s.mana_cost, s.hp_cost, s.cooldown, s.required_level,
                   s.required_stats, s.prerequisite_skills, s.effects, s.damage_formula,
                   s.scaling_stat, s.scaling_multiplier, s.target_type, s.range,
                   s.unlock_cost_sp, s.unlock_condition
            FROM character_skills cs
            JOIN skills s ON cs.skill_id = s.id
            WHERE cs.character_id = ?
            """,
            (character_id,)
        )

        result = []
        for row in rows:
            skill = Skill(
                id=row["skill_id"],
                name=row["name"],
                description=row["description"],
                skill_type=SkillType(row["skill_type"]),
                specialization_id=row["specialization_id"],
                race_id=row["race_id"],
                stamina_cost=row["stamina_cost"],
                mana_cost=row["mana_cost"],
                hp_cost=row["hp_cost"],
                cooldown=row["cooldown"],
                required_level=row["required_level"],
                required_stats=json.loads(row["required_stats"]) if row["required_stats"] else {},
                prerequisite_skills=json.loads(row["prerequisite_skills"]) if row["prerequisite_skills"] else [],
                effects=json.loads(row["effects"]) if row["effects"] else {},
                damage_formula=row["damage_formula"],
                scaling_stat=row["scaling_stat"],
                scaling_multiplier=row["scaling_multiplier"],
                target_type=TargetType(row["target_type"]),
                range=row["range"],
                unlock_cost_sp=row["unlock_cost_sp"],
                unlock_condition=json.loads(row["unlock_condition"]) if row["unlock_condition"] else {},
                is_active=True,
            )
            result.append(CharacterSkill(
                id=row["id"],
                character_id=row["character_id"],
                skill_id=row["skill_id"],
                skill=skill,
                current_cooldown=row["current_cooldown"],
                proficiency=row["proficiency"],
                unlocked_at=row["unlocked_at"],
            ))
        return result

    def get_available_skills(self, character_id: int) -> List[Skill]:
        char = CHARACTER_SERVICE.get_character(character_id)
        if not char:
            return []

        owned_ids = {cs.skill_id for cs in self.get_character_skills(character_id)}

        rows = DB.fetchall(
            """
            SELECT * FROM skills
            WHERE is_active = 1
            AND (specialization_id IS NULL OR specialization_id IN
                 (SELECT type_id FROM character_types WHERE character_id = ?))
            AND (race_id IS NULL OR race_id = ?)
            AND required_level <= ?
            """,
            (char.id, char.race.value, char.level)
        )

        available = []
        for row in rows:
            if row["id"] in owned_ids:
                continue

            skill = self._row_to_skill(row)
            if self._check_prerequisites(character_id, skill):
                available.append(skill)

        return available

    def _check_prerequisites(self, character_id: int, skill: Skill) -> bool:
        if skill.required_stats:
            char = CHARACTER_SERVICE.get_character(character_id)
            if not char:
                return False
            for stat, req in skill.required_stats.items():
                if char.get_stat_with_race_mod(stat) < req:
                    return False

        if skill.prerequisite_skills:
            owned = {cs.skill_id for cs in self.get_character_skills(character_id)}
            for prereq in skill.prerequisite_skills:
                if prereq not in owned:
                    return False

        return True

    def unlock_skill(self, character_id: int, skill_id: str, actor_id: int) -> tuple[bool, str]:
        char = CHARACTER_SERVICE.get_character(character_id)
        if not char:
            return False, "کاراکتر یافت نشد"

        if char.telegram_id != actor_id and not PERMISSION_SERVICE.has_permission(actor_id, Permission.SKILL_ADMIN):
            return False, "شما اجازه باز کردن این اسکیل را ندارید"

        skill = self.get_skill(skill_id)
        if not skill:
            return False, "اسکیل یافت نشد"

        existing = DB.fetchone(
            "SELECT 1 FROM character_skills WHERE character_id = ? AND skill_id = ?",
            (character_id, skill_id)
        )
        if existing:
            return False, "شما قبلاً این اسکیل را دارید"

        if char.level < skill.required_level:
            return False, f"لول {skill.required_level} مورد نیاز است"

        if char.unallocated_skill_points < skill.unlock_cost_sp:
            return False, f"نیاز به {skill.unlock_cost_sp} Skill Point دارید (دارید: {char.unallocated_skill_points})"

        if not self._check_prerequisites(character_id, skill):
            return False, "پیش‌نیازهای اسکیل برآورده نشده"

        char.unallocated_skill_points -= skill.unlock_cost_sp
        CHARACTER_SERVICE.update_character(char)

        DB.execute(
            """
            INSERT INTO character_skills (character_id, skill_id, current_cooldown, proficiency)
            VALUES (?, ?, 0, 0)
            """,
            (character_id, skill_id)
        )

        LOGGER.skill(
            f"Skill unlocked: {skill.name} for character {character_id}",
            actor_id=actor_id,
            target_type="character",
            target_id=str(character_id),
            metadata={"skill_id": skill_id, "cost_sp": skill.unlock_cost_sp}
        )

        return True, f"اسکیل {skill.name} باز شد! ({skill.unlock_cost_sp} SP خرج شد)"

    def reduce_cooldowns(self, character_id: int):
        DB.execute(
            """
            UPDATE character_skills
            SET current_cooldown = MAX(0, current_cooldown - 1)
            WHERE character_id = ? AND current_cooldown > 0
            """,
            (character_id,)
        )

    def get_skill_tree(self, types: Optional[List[Specialization]] = None, race: Race = None) -> Dict[str, Any]:
        query = "SELECT * FROM skills WHERE is_active = 1"
        params = []

        if types is not None:
            marks = ",".join("?" * len(types))
            query += f" AND (specialization_id IS NULL OR specialization_id IN ({marks}))"
            params.extend(t.value for t in types)

        if race:
            query += " AND (race_id = ? OR race_id IS NULL)"
            params.append(race.value)

        rows = DB.fetchall(query, tuple(params))

        tree = {}
        for row in rows:
            skill = self._row_to_skill(row)
            key = skill.specialization_id or skill.race_id or "universal"
            if key not in tree:
                tree[key] = []
            tree[key].append({
                "id": skill.id,
                "name": skill.name,
                "description": skill.description,
                "type": skill.skill_type.value,
                "costs": {"stamina": skill.stamina_cost, "mana": skill.mana_cost, "hp": skill.hp_cost},
                "cooldown": skill.cooldown,
                "required_level": skill.required_level,
                "prerequisites": skill.prerequisite_skills,
                "effects": skill.effects,
                "target_type": skill.target_type.value,
                "range": skill.range,
                "unlock_cost_sp": skill.unlock_cost_sp,
            })

        return tree


SKILL_SERVICE = SkillService()