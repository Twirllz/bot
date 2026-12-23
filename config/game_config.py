from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from enum import Enum


class Race(str, Enum):
    # Legacy value retained only so existing characters remain loadable.
    HUMAN = "Human"
    ELF = "Elf"
    DRAGON = "Dragon"
    CRYSTALLINE = "Crystalline"
    CYPHRA = "Syphra"
    PHANTALIS = "Phantalis"


class Specialization(str, Enum):
    UNASSIGNED = "Unassigned"
    THINKER = "Thinker"
    TECHNO_CONSTRUCTOR = "Techno-Constructor"
    WARRIOR = "Warrior"
    HEALER = "Healer"


TYPE_LABELS = {
    Specialization.UNASSIGNED: "تعیین‌نشده",
    Specialization.THINKER: "متفکر",
    Specialization.TECHNO_CONSTRUCTOR: "سازندهٔ فناور",
    Specialization.WARRIOR: "جنگجو",
    Specialization.HEALER: "درمانگر",
}


def type_labels(types) -> str:
    """Persian, comma-separated display text for a list of types / type ids."""
    labels = [TYPE_LABELS[Specialization(t)] for t in types if t != Specialization.UNASSIGNED]
    return "، ".join(labels) or TYPE_LABELS[Specialization.UNASSIGNED]


class CombatRank(str, Enum):
    D = "D"
    C = "C"
    B = "B"
    A = "A"
    S = "S"
    SS = "SS"


class BossTier(str, Enum):
    ELITE = "Elite"
    WORLD = "World"
    EPIC = "Epic"


RANK_ORDER = [CombatRank.D, CombatRank.C, CombatRank.B, CombatRank.A, CombatRank.S, CombatRank.SS]
RANK_LABELS = {
    CombatRank.D: "ضعیف",
    CombatRank.C: "عادی",
    CombatRank.B: "حرفه‌ای",
    CombatRank.A: "نخبه",
    CombatRank.S: "هیولا",
    CombatRank.SS: "غیرانسانی",
}

BOSS_TIER_LABELS = {
    BossTier.ELITE: "نخبه",
    BossTier.WORLD: "جهانی",
    BossTier.EPIC: "حماسی",
}
BOSS_TIER_ORDER = [BossTier.ELITE, BossTier.WORLD, BossTier.EPIC]


@dataclass
class StatConfig:
    name: str
    description: str
    icon: str


STATS_CONFIG: Dict[str, StatConfig] = {
    "strength": StatConfig("Strength", "قدرت فیزیکی و Damage نزدیک", "💪"),
    "dexterity": StatConfig("Dexterity", "سرعت، دقت، جاخالی، حرکات سریع", "🏃"),
    "vigor": StatConfig("Vigor", "HP، مقاومت بدنی، دوام", "❤️"),
    "stamina": StatConfig("Stamina", "انرژی واقعی مبارزه", "⚡"),
    "intelligence": StatConfig("Intelligence", "تحلیل، مهندسی، تاکتیک، دانش", "🧠"),
    "mana": StatConfig("Mana", "کنترل جادو، انرژی، ابیلیتی‌ها", "🔮"),
    "faith": StatConfig("Faith", "پایداری ذهن، قدرت مقدس، مقاومت‌ها", "✨"),
    "luck": StatConfig("Luck", "رخدادهای تصادفی، شانس، Critical", "🍀"),
}


@dataclass
class RaceAttributes:
    stat_modifiers: Dict[str, int] = field(default_factory=dict)
    resistances: Dict[str, int] = field(default_factory=dict)
    abilities: List[str] = field(default_factory=list)
    nexus_interaction: Dict[str, float] = field(default_factory=dict)
    description: str = ""


RACE_ATTRIBUTES: Dict[Race, RaceAttributes] = {
    Race.ELF: RaceAttributes(
        stat_modifiers={"strength": -1, "dexterity": 2, "vigor": -1, "stamina": 1, "intelligence": 1, "mana": 2, "faith": 1, "luck": 0},
        resistances={"magic": 10, "mental": 15},
        abilities=["Keen Senses", "Magic Affinity", "Nexus Sensitivity"],
        nexus_interaction={"corruption_resistance": 0.15, "evolution_potential": 1.1},
        description="نژاد کهنه با ارتباط عمیق به جادو و طبیعت",
    ),
    Race.DRAGON: RaceAttributes(
        stat_modifiers={"strength": 3, "dexterity": 1, "vigor": 2, "stamina": 1, "intelligence": 0, "mana": 1, "faith": 0, "luck": -1},
        resistances={"fire": 25, "physical": 10, "fear": 20},
        abilities=["Dragon Scales", "Breath Weapon", "Intimidating Presence"],
        nexus_interaction={"corruption_resistance": 0.2, "evolution_potential": 1.3},
        description="قدرت خام و باستانی، مقاومت بالا در برابر انرژی‌های تخریبی",
    ),
    Race.CRYSTALLINE: RaceAttributes(
        stat_modifiers={"strength": 1, "dexterity": 0, "vigor": 1, "stamina": 2, "intelligence": 1, "mana": 1, "faith": 1, "luck": 0},
        resistances={"physical": 15, "energy": 20, "corruption": 10},
        abilities=["Crystal Body", "Energy Absorption", "Refract"],
        nexus_interaction={"corruption_resistance": 0.3, "evolution_potential": 1.2},
        description="موجودات cristalین با بدن قدرتمند و مقاومت انرژی",
    ),
    Race.CYPHRA: RaceAttributes(
        stat_modifiers={"strength": 0, "dexterity": 2, "vigor": 0, "stamina": 1, "intelligence": 2, "mana": 1, "faith": 0, "luck": 1},
        resistances={"mental": 20, "tech": 15, "corruption": 5},
        abilities=["Data Interface", "Technopathy", "Analytical Mind"],
        nexus_interaction={"corruption_resistance": 0.05, "evolution_potential": 1.4},
        description="نژاد تکنولوژیک-ارگانیک، мастер داده‌ها و ماشین‌ها",
    ),
    Race.PHANTALIS: RaceAttributes(
        stat_modifiers={"strength": -1, "dexterity": 1, "vigor": -1, "stamina": 0, "intelligence": 1, "mana": 3, "faith": 2, "luck": 2},
        resistances={"mental": 25, "corruption": 15, "physical": -10},
        abilities=["Phase Shift", "Fentalis Channeling", "Ethereal Form"],
        nexus_interaction={"corruption_resistance": 0.25, "evolution_potential": 1.5},
        description="موجودات فنتالیس، maîtresse انرژی Primefire",
    ),
}


@dataclass
class SpecializationAttributes:
    primary_stats: List[str]
    secondary_stats: List[str]
    combat_role: str
    description: str
    starting_skills: List[str] = field(default_factory=list)


SPECIALIZATION_ATTRIBUTES: Dict[Specialization, SpecializationAttributes] = {
    Specialization.UNASSIGNED: SpecializationAttributes(
        primary_stats=[], secondary_stats=[], combat_role="Unassigned",
        description="تیپ هنوز توسط ادمین تعیین نشده", starting_skills=[],
    ),
    Specialization.THINKER: SpecializationAttributes(
        primary_stats=["intelligence", "mana"],
        secondary_stats=["faith", "luck"],
        combat_role="Support/Control",
        description="اندیشمندان - تحلیل، تحقیقات، دانش، Nexus Research",
        starting_skills=["Analyze", "Research", "Tactical Insight"],
    ),
    Specialization.TECHNO_CONSTRUCTOR: SpecializationAttributes(
        primary_stats=["intelligence", "dexterity"],
        secondary_stats=["strength", "mana"],
        combat_role="Engineering/Support",
        description="تکنوسازان - فناوری، مهندسی، ساخت تجهیزات",
        starting_skills=["Craft", "Repair", "Gadget Deploy"],
    ),
    Specialization.WARRIOR: SpecializationAttributes(
        primary_stats=["strength", "vigor"],
        secondary_stats=["dexterity", "stamina"],
        combat_role="Tank/DPS",
        description="جنگاوران - مبارزه، دفاع، سلاح، تاکتیک",
        starting_skills=["Power Strike", "Defensive Stance", "Battle Cry"],
    ),
    Specialization.HEALER: SpecializationAttributes(
        primary_stats=["faith", "mana"],
        secondary_stats=["intelligence", "vigor"],
        combat_role="Support/Healer",
        description="درمانگران - درمان، نجات، پشتیبانی، حفظ جان",
        starting_skills=["Heal", "Cleanse", "Protective Ward"],
    ),
}


@dataclass
class CombatConfig:
    # --- Derived stats (Derived Stats phase, Combat 2.0 harder) --------------
    # Level-1 baseline keeps backwards compatibility with the original linear
    # formulas; level multipliers make HP/STA/MANA grow at higher levels.
    hp_formula_base: int = 100
    hp_formula_vigor_multiplier: int = 10
    level_hp_multiplier: int = 8

    max_stamina: int = 100
    stamina_formula_stat_multiplier: int = 2
    level_stamina_multiplier: int = 3

    # Real mana formula (was aliasing the HP formula before): a mana base, a
    # strong mana-stat term and a small intelligence ("insight") contribution.
    mana_formula_base: int = 60
    mana_formula_mana_multiplier: int = 8
    mana_formula_int_multiplier: float = 2.0
    level_mana_multiplier: int = 5

    # Engine derivation coefficients (were hard-coded in combat.engine).
    initiative_dexterity_multiplier: int = 2
    initiative_intelligence_multiplier: int = 1
    initiative_roll_dice: int = 20

    defense_dexterity_multiplier: int = 1
    defense_vigor_multiplier: int = 1

    # --- Dice / damage ---------------------------------------------------------
    stamina_regen_per_turn: int = 10
    critical_threshold: int = 95
    critical_multiplier: float = 2.0
    luck_critical_bonus_per_point: float = 0.5
    dice_type: int = 100

    # Damage equations (Damage phase, Combat 2.0 harder). Damage on a hit is:
    #   base + stat * stat_multiplier + roll(1..dice)  [crit: * critical_multiplier]
    # minus target defense // defense_reduction_divisor, floored at damage_minimum.
    damage_light_base: int = 10
    damage_light_str_multiplier: float = 1.0
    damage_light_dice: int = 6
    damage_heavy_base: int = 25
    damage_heavy_str_multiplier: float = 2.0
    damage_heavy_dice: int = 10
    damage_magic_base: int = 10
    damage_magic_int_multiplier: float = 1.5
    damage_magic_dice: int = 6
    damage_skill_base: int = 0
    damage_skill_stat_multiplier: float = 1.0
    damage_skill_dice: int = 4
    defense_reduction_divisor: int = 2
    damage_minimum: int = 1

    stamina_costs: Dict[str, int] = field(default_factory=lambda: {
        "light_attack": 10,
        "heavy_attack": 25,
        "dodge": 15,
        "skill": 30,
        "full_defense": 20,
        "magic": 20,
        "item_use": 10,
    })

    magic_mana_cost: int = 20

    accuracy_penalty_no_stamina: int = -20
    damage_penalty_no_stamina: float = 0.5
    dodge_disabled_threshold: int = 0

    # --- Status effects (Status Effects phase, Combat 2.0 harder) ------------
    # Central registry: effect_id -> definition. The engine resolves all
    # semantics from here; skills/items only carry the effect_id (or a typed
    # payload when they want to override the default). Definitions carry:
    #   type  -> dot | hot | shield | stun | stat_mod | defense | evasion | accuracy
    #   per_turn  -> dot/hot amount applied every round tick
    #   block     -> shield absorption per impact (consumed on the hit)
    #   stat_mods -> {stat: delta} applied through effective_stat
    #   defense_bonus / evasion_bonus / accuracy_penalty -> roll/defense pools
    status_effect_definitions: Dict[str, Dict[str, Any]] = field(default_factory=lambda: {
        # Damage over time (dot)
        "bleed": {
            "name": "Bleed", "description": "خون‌ریزی — آسیب فیزیکی در هر نوبت",
            "type": "dot", "damage_type": "physical", "per_turn": 6, "duration": 3,
        },
        "poison": {
            "name": "Poison", "description": "زهر — آسیب زهر در هر نوبت",
            "type": "dot", "damage_type": "poison", "per_turn": 8, "duration": 3,
        },
        "burn": {
            "name": "Burn", "description": "سوختگی — آسیب آتش در هر نوبت",
            "type": "dot", "damage_type": "fire", "per_turn": 10, "duration": 2,
        },
        # Heal over time (hot)
        "regenerate": {
            "name": "Regenerate", "description": "بازسازی — درمان در هر نوبت",
            "type": "hot", "per_turn": 12, "duration": 3,
        },
        # Mitigation
        "shield": {
            "name": "Shield", "description": "سپر — تا سقف مشخصی آسیب ورودی را بی‌اثر می‌کند",
            "type": "shield", "block": 25, "duration": 1,
        },
        "armor_up": {
            "name": "Armor Up", "description": "زره‌پوشی — دفاع بیشتر",
            "type": "defense", "defense_bonus": 15, "duration": 3,
        },
        # Control
        "stun": {
            "name": "Stun", "description": "بیهوشی — نوبت بعدی از دست می‌رود",
            "type": "stun", "duration": 1,
        },
        "blind": {
            "name": "Blind", "description": "کوری — دقت کمتر",
            "type": "accuracy", "accuracy_penalty": -20, "duration": 2,
        },
        # Stat modifiers
        "weaken": {
            "name": "Weaken", "description": "تضعیف — قدرت کمتر",
            "type": "stat_mod", "stat_mods": {"strength": -4}, "duration": 2,
        },
        "power_up": {
            "name": "Power Up", "description": "قدرت‌افزایی — حمله قوی‌تر",
            "type": "stat_mod", "stat_mods": {"strength": 6}, "duration": 3,
        },
        "focus": {
            "name": "Focus", "description": "تمرکز — هوش بیشتر",
            "type": "stat_mod", "stat_mods": {"intelligence": 6}, "duration": 3,
        },
        # Legacy (original inline dodge / full_defense, now registry-driven)
        "dodge": {
            "name": "Dodge", "description": "جاخالی — شانس پرهیز بیشتر",
            "type": "evasion", "evasion_bonus": 20, "duration": 1,
        },
        "full_defense": {
            "name": "Full Defense", "description": "دفاع کامل — دفاع بیشتر",
            "type": "defense", "defense_bonus": 15, "duration": 1,
        },
        # Phase Shift control
        "invulnerable": {
            "name": "Invulnerable", "description": "غیرقابل‌نفوذ — تمام آسیب‌ها بی‌اثر",
            "type": "invulnerable", "duration": 1,
        },
    })


# ---------------------------------------------------------------------------
# Skills
#
# Single source of truth for the default skill catalog (Skills phase, Combat
# 2.0 harder). SkillService seeds the `skills` table from this list, and
# `rules_signature()` fingerprints it, so skill balance changes are versioned
# just like every other combat rule.
# ---------------------------------------------------------------------------

SKILL_ABILITIES: List[Dict[str, Any]] = [
    {
        "id": "analyze", "name": "Analyze", "description": "Analyze target's stats and weaknesses",
        "skill_type": "active", "specialization_id": None, "race_id": None,
        "stamina_cost": 10, "mana_cost": 0, "hp_cost": 0, "cooldown": 2,
        "required_level": 1, "required_stats": {}, "prerequisite_skills": [],
        "effects": {"reveal_stats": True, "reveal_weakness": True},
        "damage_formula": None, "scaling_stat": None, "scaling_multiplier": 1.0,
        "target_type": "enemy", "range": 2, "unlock_cost_sp": 0, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "tactical_retreat", "name": "Tactical Retreat", "description": "Disengage from combat safely",
        "skill_type": "active", "specialization_id": None, "race_id": None,
        "stamina_cost": 20, "mana_cost": 0, "hp_cost": 0, "cooldown": 3,
        "required_level": 5, "required_stats": {"dexterity": 10}, "prerequisite_skills": [],
        "effects": {"escape": True, "dodge_bonus": 30},
        "damage_formula": None, "scaling_stat": "dexterity", "scaling_multiplier": 0.5,
        "target_type": "self", "range": 1, "unlock_cost_sp": 1, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "research", "name": "Research", "description": "Gain insight into enemy or object",
        "skill_type": "active", "specialization_id": "Thinker", "race_id": None,
        "stamina_cost": 15, "mana_cost": 10, "hp_cost": 0, "cooldown": 3,
        "required_level": 3, "required_stats": {"intelligence": 12}, "prerequisite_skills": [],
        "effects": {"knowledge_gain": True, "xp_bonus": 50},
        "damage_formula": None, "scaling_stat": "intelligence", "scaling_multiplier": 1.0,
        "target_type": "enemy", "range": 3, "unlock_cost_sp": 1, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "tactical_insight", "name": "Tactical Insight", "description": "Grant allies bonus to hit",
        "skill_type": "active", "specialization_id": "Thinker", "race_id": None,
        "stamina_cost": 20, "mana_cost": 15, "hp_cost": 0, "cooldown": 4,
        "required_level": 5, "required_stats": {"intelligence": 15}, "prerequisite_skills": ["research"],
        "effects": {"ally_hit_bonus": 15, "duration": 3},
        "damage_formula": None, "scaling_stat": "intelligence", "scaling_multiplier": 1.2,
        "target_type": "all_allies", "range": 3, "unlock_cost_sp": 2, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "mind_over_matter", "name": "Mind Over Matter", "description": "Convert mana to HP",
        "skill_type": "active", "specialization_id": "Thinker", "race_id": None,
        "stamina_cost": 10, "mana_cost": 30, "hp_cost": 0, "cooldown": 4,
        "required_level": 8, "required_stats": {"intelligence": 18, "mana": 15},
        "prerequisite_skills": ["tactical_insight"],
        "effects": {"heal": 100, "mana_to_hp": 3},
        "damage_formula": None, "scaling_stat": "intelligence", "scaling_multiplier": 2.0,
        "target_type": "self", "range": 1, "unlock_cost_sp": 3, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "craft", "name": "Craft", "description": "Create items from materials",
        "skill_type": "active", "specialization_id": "Techno-Constructor", "race_id": None,
        "stamina_cost": 30, "mana_cost": 10, "hp_cost": 0, "cooldown": 0,
        "required_level": 1, "required_stats": {}, "prerequisite_skills": [],
        "effects": {"crafting": True},
        "damage_formula": None, "scaling_stat": "intelligence", "scaling_multiplier": 1.0,
        "target_type": "self", "range": 1, "unlock_cost_sp": 0, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "repair", "name": "Repair", "description": "Restore equipment durability",
        "skill_type": "active", "specialization_id": "Techno-Constructor", "race_id": None,
        "stamina_cost": 20, "mana_cost": 5, "hp_cost": 0, "cooldown": 2,
        "required_level": 3, "required_stats": {"intelligence": 12, "dexterity": 10},
        "prerequisite_skills": ["craft"],
        "effects": {"repair_durability": 50},
        "damage_formula": None, "scaling_stat": "intelligence", "scaling_multiplier": 1.5,
        "target_type": "ally", "range": 1, "unlock_cost_sp": 1, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "deploy_turret", "name": "Deploy Turret", "description": "Deploy an automated turret",
        "skill_type": "active", "specialization_id": "Techno-Constructor", "race_id": None,
        "stamina_cost": 30, "mana_cost": 20, "hp_cost": 0, "cooldown": 5,
        "required_level": 8, "required_stats": {"intelligence": 16, "dexterity": 14},
        "prerequisite_skills": ["repair"],
        "effects": {"summon": "turret", "duration": 5, "attack": 30},
        "damage_formula": None, "scaling_stat": "intelligence", "scaling_multiplier": 2.0,
        "target_type": "area", "range": 3, "unlock_cost_sp": 2, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "overclock", "name": "Overclock", "description": "Boost ally's weapon damage",
        "skill_type": "active", "specialization_id": "Techno-Constructor", "race_id": None,
        "stamina_cost": 25, "mana_cost": 15, "hp_cost": 0, "cooldown": 4,
        "required_level": 10, "required_stats": {"intelligence": 18, "dexterity": 15},
        "prerequisite_skills": ["deploy_turret"],
        "effects": {"status_effects": [{"effect_id": "focus", "duration": 3, "target": "self"}]},
        "damage_formula": None, "scaling_stat": "intelligence", "scaling_multiplier": 2.5,
        "target_type": "ally", "range": 2, "unlock_cost_sp": 3, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "power_strike", "name": "Power Strike", "description": "Heavy attack with bonus damage",
        "skill_type": "active", "specialization_id": "Warrior", "race_id": None,
        "stamina_cost": 25, "mana_cost": 0, "hp_cost": 0, "cooldown": 3,
        "required_level": 1, "required_stats": {"strength": 10}, "prerequisite_skills": [],
        "effects": {"damage": 40},
        "damage_formula": None, "scaling_stat": "strength", "scaling_multiplier": 2.0,
        "target_type": "enemy", "range": 1, "unlock_cost_sp": 0, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "defensive_stance", "name": "Defensive Stance", "description": "Increase defense for a turn",
        "skill_type": "active", "specialization_id": "Warrior", "race_id": None,
        "stamina_cost": 20, "mana_cost": 0, "hp_cost": 0, "cooldown": 2,
        "required_level": 3, "required_stats": {"vigor": 12}, "prerequisite_skills": [],
        "effects": {"status_effects": [{"effect_id": "armor_up", "duration": 2, "target": "self"}]},
        "damage_formula": None, "scaling_stat": "vigor", "scaling_multiplier": 1.5,
        "target_type": "self", "range": 1, "unlock_cost_sp": 1, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "battle_cry", "name": "Battle Cry", "description": "Boost allies' attack",
        "skill_type": "active", "specialization_id": "Warrior", "race_id": None,
        "stamina_cost": 30, "mana_cost": 10, "hp_cost": 0, "cooldown": 4,
        "required_level": 5, "required_stats": {"strength": 15, "faith": 10},
        "prerequisite_skills": ["defensive_stance"],
        "effects": {"status_effects": [{"effect_id": "power_up", "duration": 3, "target": "self"}]},
        "damage_formula": None, "scaling_stat": "strength", "scaling_multiplier": 1.5,
        "target_type": "all_allies", "range": 2, "unlock_cost_sp": 2, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "ravager", "name": "Ravager", "description": "Wound the target, causing bleeding",
        "skill_type": "active", "specialization_id": "Warrior", "race_id": None,
        "stamina_cost": 30, "mana_cost": 10, "hp_cost": 0, "cooldown": 4,
        "required_level": 6, "required_stats": {"strength": 16, "dexterity": 10},
        "prerequisite_skills": ["whirlwind"],
        "effects": {"damage": 25,
                   "status_effects": [{"effect_id": "bleed", "duration": 3, "target": "target"}]},
        "damage_formula": None, "scaling_stat": "strength", "scaling_multiplier": 1.8,
        "target_type": "enemy", "range": 1, "unlock_cost_sp": 2, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "whirlwind", "name": "Whirlwind", "description": "Attack all enemies around you",
        "skill_type": "active", "specialization_id": "Warrior", "race_id": None,
        "stamina_cost": 40, "mana_cost": 0, "hp_cost": 10, "cooldown": 5,
        "required_level": 10, "required_stats": {"strength": 20, "stamina": 15},
        "prerequisite_skills": ["battle_cry"],
        "effects": {"damage": 60, "aoe": True},
        "damage_formula": None, "scaling_stat": "strength", "scaling_multiplier": 2.5,
        "target_type": "all_enemies", "range": 1, "unlock_cost_sp": 3, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "heal", "name": "Heal", "description": "Restore HP to target",
        "skill_type": "active", "specialization_id": "Healer", "race_id": None,
        "stamina_cost": 15, "mana_cost": 20, "hp_cost": 0, "cooldown": 2,
        "required_level": 1, "required_stats": {"faith": 10}, "prerequisite_skills": [],
        "effects": {"heal": 80},
        "damage_formula": None, "scaling_stat": "faith", "scaling_multiplier": 2.0,
        "target_type": "ally", "range": 2, "unlock_cost_sp": 0, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "cleanse", "name": "Cleanse", "description": "Remove negative status effects",
        "skill_type": "active", "specialization_id": "Healer", "race_id": None,
        "stamina_cost": 20, "mana_cost": 15, "hp_cost": 0, "cooldown": 3,
        "required_level": 3, "required_stats": {"faith": 12, "intelligence": 10},
        "prerequisite_skills": ["heal"],
        "effects": {"cleanse": True, "remove_all_debuffs": True},
        "damage_formula": None, "scaling_stat": "faith", "scaling_multiplier": 1.0,
        "target_type": "ally", "range": 2, "unlock_cost_sp": 1, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "protective_ward", "name": "Protective Ward", "description": "Grant damage reduction to ally",
        "skill_type": "active", "specialization_id": "Healer", "race_id": None,
        "stamina_cost": 25, "mana_cost": 25, "hp_cost": 0, "cooldown": 4,
        "required_level": 5, "required_stats": {"faith": 15, "mana": 12},
        "prerequisite_skills": ["cleanse"],
        "effects": {"status_effects": [{"effect_id": "shield", "duration": 1, "target": "target"}]},
        "damage_formula": None, "scaling_stat": "faith", "scaling_multiplier": 1.5,
        "target_type": "ally", "range": 2, "unlock_cost_sp": 2, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "mass_heal", "name": "Mass Heal", "description": "Heal all allies",
        "skill_type": "active", "specialization_id": "Healer", "race_id": None,
        "stamina_cost": 40, "mana_cost": 50, "hp_cost": 0, "cooldown": 6,
        "required_level": 10, "required_stats": {"faith": 20, "mana": 18},
        "prerequisite_skills": ["protective_ward"],
        "effects": {"heal": 120, "aoe": True},
        "damage_formula": None, "scaling_stat": "faith", "scaling_multiplier": 3.0,
        "target_type": "all_allies", "range": 3, "unlock_cost_sp": 3, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "dragon_breath", "name": "Dragon Breath", "description": "Fire breath attack",
        "skill_type": "racial", "specialization_id": None, "race_id": "Dragon",
        "stamina_cost": 30, "mana_cost": 20, "hp_cost": 0, "cooldown": 4,
        "required_level": 5, "required_stats": {"strength": 15}, "prerequisite_skills": [],
        "effects": {"damage": 80, "damage_type": "fire",
                   "status_effects": [{"effect_id": "burn", "duration": 2, "target": "target"}]},
        "damage_formula": None, "scaling_stat": "strength", "scaling_multiplier": 2.0,
        "target_type": "enemy", "range": 2, "unlock_cost_sp": 0, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "elven_grace", "name": "Elven Grace", "description": "Increase dodge chance",
        "skill_type": "passive", "specialization_id": None, "race_id": "Elf",
        "stamina_cost": 0, "mana_cost": 0, "hp_cost": 0, "cooldown": 0,
        "required_level": 1, "required_stats": {}, "prerequisite_skills": [],
        "effects": {"dodge_chance": 15},
        "damage_formula": None, "scaling_stat": None, "scaling_multiplier": 0,
        "target_type": "self", "range": 0, "unlock_cost_sp": 0, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "crystal_skin", "name": "Crystal Skin", "description": "Damage reflection",
        "skill_type": "passive", "specialization_id": None, "race_id": "Crystalline",
        "stamina_cost": 0, "mana_cost": 0, "hp_cost": 0, "cooldown": 0,
        "required_level": 3, "required_stats": {"vigor": 12}, "prerequisite_skills": [],
        "effects": {"reflect_damage": 0.2},
        "damage_formula": None, "scaling_stat": None, "scaling_multiplier": 0,
        "target_type": "self", "range": 0, "unlock_cost_sp": 0, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "data_interface", "name": "Data Interface", "description": "Hack enemy systems",
        "skill_type": "active", "specialization_id": None, "race_id": "Syphra",
        "stamina_cost": 20, "mana_cost": 15, "hp_cost": 0, "cooldown": 3,
        "required_level": 5, "required_stats": {"intelligence": 16}, "prerequisite_skills": [],
        "effects": {"damage": 50, "damage_type": "tech",
                   "status_effects": [{"effect_id": "stun", "duration": 1, "target": "target"}]},
        "damage_formula": None, "scaling_stat": "intelligence", "scaling_multiplier": 2.0,
        "target_type": "enemy", "range": 3, "unlock_cost_sp": 1, "unlock_condition": {},
        "is_active": True,
    },
    {
        "id": "phase_shift", "name": "Phase Shift", "description": "Become ethereal, avoid all attacks",
        "skill_type": "active", "specialization_id": None, "race_id": "Phantalis",
        "stamina_cost": 30, "mana_cost": 40, "hp_cost": 0, "cooldown": 5,
        "required_level": 8, "required_stats": {"mana": 18, "faith": 15}, "prerequisite_skills": [],
        "effects": {"invulnerable": True, "duration": 1},
        "damage_formula": None, "scaling_stat": "mana", "scaling_multiplier": 1.0,
        "target_type": "self", "range": 1, "unlock_cost_sp": 2, "unlock_condition": {},
        "is_active": True,
    },
]


@dataclass
class EconomyConfig:
    starting_balance: int = 1000
    daily_salary_base: int = 500
    mission_reward_multiplier: Dict[str, float] = field(default_factory=lambda: {
        "D": 1.0,
        "C": 1.5,
        "B": 2.0,
        "A": 3.0,
        "S": 5.0,
        "SS": 10.0,
    })
    tax_rate: float = 0.05
    transfer_fee: float = 0.01
    loan_interest_rate: float = 0.1
    max_loan_multiplier: int = 10


@dataclass
class LevelConfig:
    xp_per_level_base: int = 100
    xp_per_level_multiplier: float = 1.5
    stat_points_per_level: int = 5
    skill_points_per_level: int = 1


@dataclass
class MissionConfig:
    # Reward ceilings per difficulty: cap = base * mission_reward_multiplier[diff]
    base_xel_reward_cap: int = 1000
    base_xp_reward_cap: int = 500
    # Mission lifetime by type (seconds); None means no auto-expiry.
    type_durations_seconds: Dict[str, Optional[int]] = field(default_factory=lambda: {
        "main": None,
        "side": 7 * 24 * 3600,
        "daily": 24 * 3600,
        "weekly": 7 * 24 * 3600,
        "event": None,
    })
    # Concurrent ACTIVE daily/weekly missions a character may hold.
    max_active_daily_per_character: int = 3
    max_active_weekly_per_character: int = 1
    # How many daily/weekly missions a character may complete per cycle
    # (a "cycle" = calendar day for daily, ISO week for weekly; resets fresh
    # each new cycle, so yesterday's completions do not block today's).
    daily_completions_per_cycle: int = 3
    weekly_completions_per_cycle: int = 1


@dataclass
class GameConfig:
    combat: CombatConfig = field(default_factory=CombatConfig)
    economy: EconomyConfig = field(default_factory=EconomyConfig)
    level: LevelConfig = field(default_factory=LevelConfig)
    mission: MissionConfig = field(default_factory=MissionConfig)
    stat_points_reward_per_point: int = 5


GAME_CONFIG = GameConfig()


# ---------------------------------------------------------------------------
# Combat rewards (Combat Rewards phase, Combat 2.0 harder)
#
# Amounts are per finished session. Trainer/training sessions never pay out.
# When an NPC template defines award_xp/award_gold those values win; otherwise
# the formula uses (winner level, average defeated level) to scale.
# ---------------------------------------------------------------------------

COMBAT_REWARDS: Dict[str, Any] = {
    "base_xp": 40,
    "base_gold": 25,
    "level_xp_multiplier": 25,    # +XP per (opponent_avg_level - own_level), min 0
    "level_gold_multiplier": 10,  # +XEL per (opponent_avg_level - own_level), min 0
    "win_xp_bonus": 25,
    "win_gold_bonus": 15,
    "loss_xp": 5,
    "loss_gold": 0,
    "draw_xp": 10,
    "draw_gold": 5,
    "participation_gold": 0,
    "max_opponent_level_delta": 10,  # cap the level-diff scaling
}


# ---------------------------------------------------------------------------
# NPC templates (NPC/PVE combat phase, Combat 2.0 harder)
#
# PVE sessions run against these config-driven NPCs. Each NPC backs a seeded
# `characters` row (synthetic telegram_id), so combat logging, FKs and the
# engine stat pipeline work unchanged. `rules_signature()` fingerprints the
# templates, so balance edits are versioned like every other rule.
# ---------------------------------------------------------------------------

NPC_TEMPLATES: Dict[str, Dict[str, Any]] = {
    "bandit_01": {
        "name": "راگد بندیت",
        "level": 3,
        "race_id": "Human",
        "specialization_id": "Warrior",
        "base_stats": {
            "strength": 12, "dexterity": 10, "vigor": 11,
            "intelligence": 5, "stamina": 10, "mana": 5,
            "faith": 5, "luck": 6,
        },
        "hp": 180, "stamina": 100, "mana": 50,
        "weapon_bonus": 4, "armor_bonus": 2,
        "resistances": {},
        "skills": ["power_strike", "defensive_stance"],
        "award_xp": 60, "award_gold": 30,
        "description": "A low-level bandit ambush",
    },
    "bandit_chief_01": {
        "name": "سردسته بندیت‌ها",
        "level": 6,
        "race_id": "Human",
        "specialization_id": "Warrior",
        "base_stats": {
            "strength": 18, "dexterity": 12, "vigor": 15,
            "intelligence": 8, "stamina": 14, "mana": 8,
            "faith": 7, "luck": 8,
        },
        "hp": 320, "stamina": 140, "mana": 70,
        "weapon_bonus": 8, "armor_bonus": 6,
        "resistances": {},
        "skills": ["power_strike", "battle_cry", "whirlwind"],
        "award_xp": 140, "award_gold": 80,
        "description": "Bandit chief, tougher and hits harder",
    },
    "scrap_golem": {
        "name": "اسکرب گلم",
        "level": 5,
        "race_id": "Crystalline",
        "specialization_id": "Techno-Constructor",
        "base_stats": {
            "strength": 16, "dexterity": 6, "vigor": 18,
            "intelligence": 5, "stamina": 12, "mana": 10,
            "faith": 6, "luck": 4,
        },
        "hp": 400, "stamina": 90, "mana": 60,
        "weapon_bonus": 2, "armor_bonus": 12,
        "resistances": {"physical": 20},
        "skills": ["defensive_stance"],
        "award_xp": 120, "award_gold": 55,
        "description": "A tough plating-heavy construct",
    },
    "turret": {
        "name": "ترت دفاعی",
        "level": 4,
        "race_id": "Human",
        "specialization_id": "Techno-Constructor",
        "base_stats": {
            "strength": 10, "dexterity": 8, "vigor": 8,
            "intelligence": 6, "stamina": 12, "mana": 10,
            "faith": 5, "luck": 5,
        },
        "hp": 140, "stamina": 120, "mana": 100,
        "weapon_bonus": 12, "armor_bonus": 4,
        "resistances": {},
        "skills": ["overclock"],
        "award_xp": 0, "award_gold": 0,
        "description": "Summoned turret (Deploy Turret skill)",
        "summon_only": True,
    },
}


# ---------------------------------------------------------------------------
# Boss catalog (Boss phase, advanced RP)
#
# A boss is an NPC_TEMPLATES entry carrying a `boss` metadata dict. The combat
# fight itself runs against the template's own stats (per-session hp); the
# `boss` dict defines the SHARED world-resource properties:
#   * tier            - BossTier (Elite / World / Epic)
#   * hp_pool         - total hp shared across every fight session; session
#                       damage is deducted from this pool until it reaches 0,
#                       at which point the boss is defeated and pays out.
#   * reward_pool_xel - XEL split among everyone who contributed damage
#   * reward_pool_xp  - XP split among the contributors
#   * loot_table      - per-item drops ({item_id, chance, min_qty, max_qty});
#                       rolled independently for every contributor on the kill
#   * cooldown_minutes - respawn delay after a kill (sweeper auto-revives)
# Each boss row is auto-registered on first access; a boss is fightable while
# status == active and current_hp > 0.
# ---------------------------------------------------------------------------

NPC_TEMPLATES["grumble_elite"] = {
    "name": "گرامبلِ کوبنده",
    "level": 8,
    "race_id": "Dragon",
    "specialization_id": "Warrior",
    "base_stats": {
        "strength": 26, "dexterity": 14, "vigor": 24,
        "intelligence": 8, "stamina": 20, "mana": 8,
        "faith": 10, "luck": 7,
    },
    "hp": 520, "stamina": 200, "mana": 60,
    "weapon_bonus": 16, "armor_bonus": 14,
    "resistances": {"physical": 20, "fear": 10},
    "skills": ["power_strike", "whirlwind", "battle_cry"],
    "award_xp": 0, "award_gold": 0,
    "description": "Grumble, first boss of the Nexus campaigns",
    "boss": {
        "tier": BossTier.ELITE.value,
        "hp_pool": 3000,
        "reward_pool_xel": 3000,
        "reward_pool_xp": 300,
        "cooldown_minutes": 10,
        "loot_table": [
            {"item_id": "iron_ore", "chance": 0.8, "min_qty": 3, "max_qty": 8},
            {"item_id": "crystal_shard", "chance": 0.4, "min_qty": 1, "max_qty": 3},
            {"item_id": "elite_heartstone", "chance": 0.15, "min_qty": 1, "max_qty": 1},
        ],
        "description": "یک نخبه‌کراسین که کافرکانه پا به قلمرو Nexus گذاشته.\nبرای نبرد گروهی سطح ۸+ طراحی شده.",
    },
}

NPC_TEMPLATES["storm_warden"] = {
    "name": "نگهبان طوفان",
    "level": 14,
    "race_id": "Elf",
    "specialization_id": "Healer",
    "base_stats": {
        "strength": 12, "dexterity": 20, "vigor": 20,
        "intelligence": 26, "stamina": 18, "mana": 30,
        "faith": 24, "luck": 10,
    },
    "hp": 1400, "stamina": 160, "mana": 260,
    "weapon_bonus": 10, "armor_bonus": 18,
    "resistances": {"magic": 30, "mental": 25},
    "skills": ["power_strike", "battle_cry", "overclock", "heal"],
    "award_xp": 0, "award_gold": 0,
    "description": "Storm Warden, guardian of the Storm Court",
    "boss": {
        "tier": BossTier.WORLD.value,
        "hp_pool": 12000,
        "reward_pool_xel": 12000,
        "reward_pool_xp": 1200,
        "cooldown_minutes": 1440,
        "loot_table": [
            {"item_id": "crystal_shard", "chance": 0.7, "min_qty": 3, "max_qty": 6},
            {"item_id": "fentalis_essence", "chance": 0.3, "min_qty": 1, "max_qty": 2},
            {"item_id": "storm_core", "chance": 0.25, "min_qty": 1, "max_qty": 1},
        ],
        "description": "نگهبان رسته طوفان؛ ایستادگی روی چند گروه را می‌طلبد.\nبرای نبرد گروهی سطح ۱۴+ طراحی شده.",
    },
}

NPC_TEMPLATES["ancient_corruptor"] = {
    "name": "فسادجوی کهن",
    "level": 22,
    "race_id": "Phantalis",
    "specialization_id": "Thinker",
    "base_stats": {
        "strength": 20, "dexterity": 22, "vigor": 26,
        "intelligence": 34, "stamina": 24, "mana": 40,
        "faith": 18, "luck": 12,
    },
    "hp": 3200, "stamina": 240, "mana": 340,
    "weapon_bonus": 18, "armor_bonus": 24,
    "resistances": {"corruption": 40, "mental": 20, "physical": 10},
    "skills": ["power_strike", "whirlwind", "overclock", "research"],
    "award_xp": 0, "award_gold": 0,
    "description": "Ancient Corruptor, a phased world boss",
    "boss": {
        "tier": BossTier.EPIC.value,
        "hp_pool": 60000,
        "reward_pool_xel": 60000,
        "reward_pool_xp": 6000,
        "cooldown_minutes": 10080,
        "loot_table": [
            {"item_id": "fentalis_essence", "chance": 0.9, "min_qty": 2, "max_qty": 5},
            {"item_id": "crystal_blade", "chance": 0.05, "min_qty": 1, "max_qty": 1},
            {"item_id": "corruption_core", "chance": 0.2, "min_qty": 1, "max_qty": 1},
        ],
        "description": "فسادجوی کهن؛ باس فازهای جهان که به هماهنگی کامل نیاز دارد.\nبرای نبرد گروهی سطح ۲۲+ طراحی شده.",
    },
}


# ---------------------------------------------------------------------------
# Regions (World/Nexus phase, region hub)
#
# REGION_CATALOG defines fixe regions of the Nexus realm. Each region is
# seeded into the `regions` table (id = region key) on first access — same
# lazy-registration pattern as bosses.
#
# Progression is a linear boss-gated chain:
#   * `order` 0 is always accessible ("the Nexus Outskirts").
#   * A region unlocks permanently when the *previous* region's boss has been
#     defeated at least once (bosses.kill_count >= 1).
#   * `boss_key` binds the region's gating boss (fight blocked while its
#     region is locked).
# ---------------------------------------------------------------------------

REGION_CATALOG: dict = {
    "nexus_outskirts": {
        "name": "حومه‌ی نکسوس",
        "description": "لبه‌ی دروازه‌های نکسوس؛ نخستین کمپین مکانی.",
        "order": 0,
        "boss_key": "grumble_elite",
        "nexus_activity": 25,
        "corruption_level": 15,
        "threat_level": "low",
        "controlling_faction": "Krasin",
        "population": 1200,
    },
    "storm_court": {
        "name": "دادگاه طوفان",
        "description": "مقر نگهبان طوفان؛ جایی که آسمان نفس نمی‌کشد.",
        "order": 1,
        "boss_key": "storm_warden",
        "nexus_activity": 60,
        "corruption_level": 40,
        "threat_level": "high",
        "controlling_faction": "Guardians",
        "population": 320,
    },
    "corrupted_depths": {
        "name": "ژرفاهای فساد",
        "description": "قلب فسادجوی کهن؛ شهری که زمانی پرجمعیت بود.",
        "order": 2,
        "boss_key": "ancient_corruptor",
        "nexus_activity": 90,
        "corruption_level": 85,
        "threat_level": "extreme",
        "controlling_faction": "Corruptor Horde",
        "population": 0,
    },
}


# ---------------------------------------------------------------------------
# Rifts (World/Nexus phase, physical flows)
#
# RIFT_CATALOG defines the *template* rifts that seed into each region on
# first access — same lazy-registration pattern as bosses / regions. Rifts
# are created per-region by the rift service; the catalog provides starting
# values for size, activity, corruption and nexarian spawn rate.
#
# Each region gets 1-3 rift templates, scaled to the region's nexus_activity.
# ---------------------------------------------------------------------------

RIFT_CATALOG: dict = {
    # --- nexus_outskirts (nexus_activity 25) ---
    "outskirts_crack": {
        "name": "ترک حومه",
        "description": "ترکی کوچک در سطح واقعیت؛ جریان ضعیف نکسوس از آن بیرون می‌زند.",
        "size": 1,
        "activity_level": 30,
        "corruption_output": 5,
        "nexarian_spawn_rate": 0.1,
        "region_key": "nexus_outskirts",
    },

    # --- storm_court (nexus_activity 60) ---
    "storm_fissure": {
        "name": "شکاف طوفان",
        "description": "شکاف عمیق در مقر نگهبان طوفان؛ بادهای فساد از آن بیرون می‌آید.",
        "size": 3,
        "activity_level": 65,
        "corruption_output": 20,
        "nexarian_spawn_rate": 0.25,
        "region_key": "storm_court",
    },
    "court_maw": {
        "name": "دهانه‌ی دادگاه",
        "description": "دهانه‌ای باریک که از زیر ساختمان اصلی دادگاه باز شده.",
        "size": 2,
        "activity_level": 50,
        "corruption_output": 15,
        "nexarian_spawn_rate": 0.2,
        "region_key": "storm_court",
    },

    # --- corrupted_depths (nexus_activity 90) ---
    "depths_maw": {
        "name": "دهانه‌ی ژرفنا",
        "description": "دهانه‌ی عظیمی که فساد را در مقیاس شهری پخش می‌کند.",
        "size": 5,
        "activity_level": 90,
        "corruption_output": 40,
        "nexarian_spawn_rate": 0.4,
        "region_key": "corrupted_depths",
    },
    "abyssal_rift": {
        "name": "شکاف مه집",
        "description": "شکافی عمیق که به قلب فساد می‌رسد؛ هر نزدیک‌شدن به آن خطرناک است.",
        "size": 7,
        "activity_level": 95,
        "corruption_output": 55,
        "nexarian_spawn_rate": 0.6,
        "region_key": "corrupted_depths",
    },
    "corruption_vent": {
        "name": "بازدم فساد",
        "description": "مجرای طبیعی فساد از اعماق زمین؛ ستونی از انرژی تاریک از آن برمی‌خیزد.",
        "size": 4,
        "activity_level": 80,
        "corruption_output": 35,
        "nexarian_spawn_rate": 0.3,
        "region_key": "corrupted_depths",
    },
}


# ---------------------------------------------------------------------------
# Nexarian species (World/Nexus phase)
#
# NEXARIAN_CATALOG defines species templates for corrupted creatures spawned
# from rifts. Every species has base stats, behaviour and abilities stored as
# JSON. The ``threat_rarity`` weight controls how common a species is
# (higher = rarer).
# ---------------------------------------------------------------------------

NEXARIAN_CATALOG: dict = {
    "corrupted_human": {
        "name": "انسان فاسد",
        "species": "Corrupted",
        "original_race": "Human",
        "threat_level": "C",
        "behavior": "aggressive",
        "threat_rarity": 5,
        "base_stats": {
            "hp": 120, "attack": 15, "defense": 8,
            "speed": 10, "corruption": 20,
        },
        "abilities": ["claw_swipe", "corruption_bolt"],
    },
    "rift_sprite": {
        "name": "پری شکاف",
        "species": "Riftborn",
        "original_race": "Elf",
        "threat_level": "D",
        "behavior": "passive",
        "threat_rarity": 8,
        "base_stats": {
            "hp": 60, "attack": 8, "defense": 4,
            "speed": 16, "corruption": 10,
        },
        "abilities": ["phase_shift", "spirit_drain"],
    },
    "crystal_stalker": {
        "name": "شکارچی کریستالی",
        "species": "Corrupted",
        "original_race": "Crystalline",
        "threat_level": "B",
        "behavior": "hunter",
        "threat_rarity": 3,
        "base_stats": {
            "hp": 200, "attack": 25, "defense": 18,
            "speed": 12, "corruption": 35,
        },
        "abilities": ["crystal_slash", "refract_shield"],
    },
    "nexian_horror": {
        "name": "هولناک نکسوس",
        "species": "Nexian",
        "original_race": "Phantalis",
        "threat_level": "A",
        "behavior": "territorial",
        "threat_rarity": 1,
        "base_stats": {
            "hp": 500, "attack": 45, "defense": 30,
            "speed": 8, "corruption": 70,
        },
        "abilities": ["corruption_wave", "mind_shatter", "void_grasp"],
    },
}


# ---------------------------------------------------------------------------
# Rules versioning
#
# Bump GAME_RULES_VERSION whenever you intentionally change gameplay balance.
# `rules_signature()` fingerprints every balance-critical value, so accidental
# edits without a version bump are detectable at runtime (see RULES_SERVICE).
# ---------------------------------------------------------------------------

GAME_RULES_VERSION: int = 12

_RULES_SIGNATURE_VERSION: str = "rules-v1"


def rules_signature() -> str:
    """Deterministic fingerprint of all balance-critical rule values."""
    import hashlib
    import json

    c = GAME_CONFIG.combat
    e = GAME_CONFIG.economy
    l = GAME_CONFIG.level
    m = GAME_CONFIG.mission
    canonical = {
        "combat": {
            "hp_formula_base": c.hp_formula_base,
            "hp_formula_vigor_multiplier": c.hp_formula_vigor_multiplier,
            "level_hp_multiplier": c.level_hp_multiplier,
            "max_stamina": c.max_stamina,
            "stamina_formula_stat_multiplier": c.stamina_formula_stat_multiplier,
            "level_stamina_multiplier": c.level_stamina_multiplier,
            "mana_formula_base": c.mana_formula_base,
            "mana_formula_mana_multiplier": c.mana_formula_mana_multiplier,
            "mana_formula_int_multiplier": c.mana_formula_int_multiplier,
            "level_mana_multiplier": c.level_mana_multiplier,
            "initiative_dexterity_multiplier": c.initiative_dexterity_multiplier,
            "initiative_intelligence_multiplier": c.initiative_intelligence_multiplier,
            "initiative_roll_dice": c.initiative_roll_dice,
            "defense_dexterity_multiplier": c.defense_dexterity_multiplier,
            "defense_vigor_multiplier": c.defense_vigor_multiplier,
            "stamina_regen_per_turn": c.stamina_regen_per_turn,
            "critical_threshold": c.critical_threshold,
            "critical_multiplier": c.critical_multiplier,
            "luck_critical_bonus_per_point": c.luck_critical_bonus_per_point,
            "dice_type": c.dice_type,
            "damage_light_base": c.damage_light_base,
            "damage_light_str_multiplier": c.damage_light_str_multiplier,
            "damage_light_dice": c.damage_light_dice,
            "damage_heavy_base": c.damage_heavy_base,
            "damage_heavy_str_multiplier": c.damage_heavy_str_multiplier,
            "damage_heavy_dice": c.damage_heavy_dice,
            "damage_magic_base": c.damage_magic_base,
            "damage_magic_int_multiplier": c.damage_magic_int_multiplier,
            "damage_magic_dice": c.damage_magic_dice,
            "damage_skill_base": c.damage_skill_base,
            "damage_skill_stat_multiplier": c.damage_skill_stat_multiplier,
            "damage_skill_dice": c.damage_skill_dice,
            "defense_reduction_divisor": c.defense_reduction_divisor,
            "damage_minimum": c.damage_minimum,
            "stamina_costs": c.stamina_costs,
            "accuracy_penalty_no_stamina": c.accuracy_penalty_no_stamina,
            "damage_penalty_no_stamina": c.damage_penalty_no_stamina,
            "dodge_disabled_threshold": c.dodge_disabled_threshold,
            "status_effect_definitions": c.status_effect_definitions,
        },
        "economy": {
            "starting_balance": e.starting_balance,
            "daily_salary_base": e.daily_salary_base,
            "mission_reward_multiplier": e.mission_reward_multiplier,
            "tax_rate": e.tax_rate,
            "transfer_fee": e.transfer_fee,
            "loan_interest_rate": e.loan_interest_rate,
            "max_loan_multiplier": e.max_loan_multiplier,
        },
        "level": {
            "xp_per_level_base": l.xp_per_level_base,
            "xp_per_level_multiplier": l.xp_per_level_multiplier,
            "stat_points_per_level": l.stat_points_per_level,
            "skill_points_per_level": l.skill_points_per_level,
        },
        "mission": {
            "base_xel_reward_cap": m.base_xel_reward_cap,
            "base_xp_reward_cap": m.base_xp_reward_cap,
            "type_durations_seconds": m.type_durations_seconds,
            "max_active_daily_per_character": m.max_active_daily_per_character,
            "max_active_weekly_per_character": m.max_active_weekly_per_character,
            "daily_completions_per_cycle": m.daily_completions_per_cycle,
            "weekly_completions_per_cycle": m.weekly_completions_per_cycle,
        },
        "stat_points_reward_per_point": GAME_CONFIG.stat_points_reward_per_point,
        "race_resistances": {
            race.value: dict(attrs.resistances)
            for race, attrs in sorted(RACE_ATTRIBUTES.items(), key=lambda kv: kv[0].value)
        },
        "skills": {
            "catalog": sorted(
                [
                    {
                        "id": s["id"],
                        "name": s["name"],
                        "skill_type": s["skill_type"],
                        "specialization_id": s["specialization_id"],
                        "race_id": s["race_id"],
                        "stamina_cost": s["stamina_cost"],
                        "mana_cost": s["mana_cost"],
                        "hp_cost": s["hp_cost"],
                        "cooldown": s["cooldown"],
                        "required_level": s["required_level"],
                        "required_stats": s["required_stats"],
                        "prerequisite_skills": s["prerequisite_skills"],
                        "effects": s["effects"],
                        "damage_formula": s["damage_formula"],
                        "scaling_stat": s["scaling_stat"],
                        "scaling_multiplier": s["scaling_multiplier"],
                        "target_type": s["target_type"],
                        "range": s["range"],
                        "unlock_cost_sp": s["unlock_cost_sp"],
                        "unlock_condition": s["unlock_condition"],
                        "is_active": s["is_active"],
                    }
                    for s in SKILL_ABILITIES
                ],
                key=lambda s: s["id"],
            ),
        },
        "combat_rewards": COMBAT_REWARDS,
        "npc_templates": {
            tid: {
                "name": t["name"],
                "level": t["level"],
                "race_id": t["race_id"],
                "specialization_id": t["specialization_id"],
                "base_stats": t["base_stats"],
                "hp": t["hp"],
                "stamina": t["stamina"],
                "mana": t["mana"],
                "weapon_bonus": t["weapon_bonus"],
                "armor_bonus": t["armor_bonus"],
                "resistances": t["resistances"],
                "skills": t["skills"],
                "award_xp": t["award_xp"],
                "award_gold": t["award_gold"],
                "summon_only": t.get("summon_only", False),
                "boss": t.get("boss"),
            }
            for tid, t in sorted(NPC_TEMPLATES.items())
        },
    }
    payload = json.dumps(canonical, sort_keys=True).encode("utf-8")
    return f"{_RULES_SIGNATURE_VERSION}:{hashlib.sha256(payload).hexdigest()[:16]}"