"""Declarative catalogue of extended character-profile sections.

The catalogue is the contract shared by the CRUD service, the Telegram
renderer and the tests. It deliberately mirrors the column names in
``database/profile_schema.py``; tests verify that every declared field exists
in the real table, so the two files cannot drift silently.

Sections whose ``table`` is None are *integration* sections: their data comes
from an existing subsystem (inventory, economy, skills, combat, missions).
"""

from dataclasses import dataclass
from typing import Any, Dict, Tuple

from services.permissions import Permission


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str = ""
    kind: str = "text"          # text | int | float | bool | json | choice
    default: Any = None
    required: bool = False
    max_length: int = 2000
    choices: Tuple[str, ...] = ()

    def display_label(self) -> str:
        return self.label or self.key.replace("_", " ").title()


def F(key: str, label: str = "", kind: str = "text", **kwargs) -> FieldSpec:
    return FieldSpec(key=key, label=label, kind=kind, **kwargs)


@dataclass(frozen=True)
class SectionSpec:
    code: str
    title: str
    table: str | None
    mode: str                  # single | collection | integration
    fields: Tuple[FieldSpec, ...] = ()
    key_field: str = "id"
    extra_permission: Permission | None = None
    description: str = ""


SECTIONS: Dict[str, SectionSpec] = {}
SECTION_ORDER: Tuple[str, ...] = ()


def _section(spec: SectionSpec) -> SectionSpec:
    SECTIONS[spec.code] = spec
    return spec


def _build() -> None:
    global SECTION_ORDER

    _section(SectionSpec(
        "basic", "🪪 Basic Information", "character_profiles", "single",
        (
            F("alias", "Nickname / Alias"),
            F("image_ref", "Character Image"),
            F("portrait_ref", "Character Portrait"),
            F("gender", "Gender", "choice", choices=("male", "female", "other", "unknown")),
            F("age", "Age", "int"),
            F("date_of_birth", "Date of Birth"),
            F("race_name", "Race / Species"),
            F("nationality", "Nationality"),
            F("birthplace", "Origin / Birthplace"),
            F("current_location", "Current Location"),
            F("height", "Height", "float"),
            F("weight", "Weight", "float"),
            F("body_type", "Body Type"),
            F("appearance_description", "Appearance Description", max_length=4000),
            F("personality_description", "Personality", max_length=4000),
            F("biography", "Background / Biography", max_length=4000),
            F("character_status", "Character Status"),
            F("faction", "Faction / Organization"),
            F("notes", "Notes", max_length=4000),
            F("special_restrictions", "Special Restrictions", max_length=4000),
        ),
        description="Identity, appearance and biography. Image fields hold file IDs or references, never binaries.",
    ))
    _section(SectionSpec(
        "progression", "⭐ Level & Experience", "character_progression", "single",
        (
            F("total_lifetime_xp", "Total Lifetime EXP", "int"),
            F("highest_level", "Highest Level Achieved", "int"),
            F("character_tier", "Character Tier"),
            F("progression_status", "Progression Status"),
        ),
        description="Current/required/remaining EXP come from the existing leveling service; not a second leveling system.",
    ))
    _section(SectionSpec(
        "attributes", "💪 Character Attributes", "character_attribute_values", "collection",
        (
            F("attr_code", "Attribute", "choice", required=True,
              choices=("VIT", "WIS", "AGI", "PER", "CHA", "LCK", "WIL", "END")),
            F("base_value", "Base Value", "int", default=5),
            F("modifier_value", "Modifier", "int", default=0),
            F("source", "Source"),
        ),
        description="STR/DEX/INT/LCK are read from characters; the remaining attributes live here. Combat formulas are unchanged.",
    ))
    _section(SectionSpec(
        "combat", "🛡️ Combat Statistics", "character_combat_overrides", "single",
        (
            F("physical_attack", "Physical Attack", "int"),
            F("magical_attack", "Magical Attack", "int"),
            F("physical_defense", "Physical Defense (override)", "int"),
            F("magical_defense", "Magical Defense", "int"),
            F("movement_speed", "Movement Speed", "float"),
            F("attack_speed", "Attack Speed", "float"),
            F("critical_rate", "Critical Rate", "float"),
            F("critical_damage", "Critical Damage", "float"),
            F("accuracy", "Accuracy", "float"),
            F("evasion", "Evasion", "float"),
            F("elemental_resistance", "Elemental Resistance", "float"),
            F("status_effect_resistance", "Status Effect Resistance", "float"),
            F("recovery_rate", "Recovery Rate", "float"),
            F("regeneration_rate", "Regeneration Rate", "float"),
            F("carrying_capacity", "Carrying Capacity", "float"),
        ),
        description="HP/MP/SP and physical defense are derived from the existing combat config; overrides are display-only metadata.",
    ))
    _section(SectionSpec(
        "abilities", "✨ Abilities & Powers", "character_abilities", "collection",
        (
            F("name", "Ability Name", required=True),
            F("ability_type", "Ability Type", "choice",
              choices=("passive", "active", "innate", "acquired", "special")),
            F("category", "Ability Category"),
            F("description", "Description", max_length=4000),
            F("level", "Ability Level", "int", default=1),
            F("rank", "Ability Rank"),
            F("mastery", "Ability Mastery", "float", default=0),
            F("activation_type", "Activation Type"),
            F("mana_cost", "Mana Cost", "int", default=0),
            F("stamina_cost", "Stamina Cost", "int", default=0),
            F("cooldown", "Cooldown", "int", default=0),
            F("range", "Range", "float"),
            F("duration", "Duration"),
            F("effect", "Effect", max_length=4000),
            F("limitations", "Limitations", max_length=4000),
            F("unlock_requirements", "Unlock Requirements", max_length=4000),
        ),
    ))
    _section(SectionSpec(
        "skills", "🌳 Skills & Proficiency", None, "integration",
        description="Reads skills/character_skills from the existing skill system; extended metadata is stored in character_skill_details.",
    ))
    _section(SectionSpec(
        "profession", "🧑‍🍳 Profession & Occupation", "character_professions", "collection",
        (
            F("slot", "Slot", "choice", required=True,
              choices=("primary", "secondary", "additional")),
            F("profession_key", "Profession", required=True),
            F("level", "Profession Level", "int", default=1),
            F("xp", "Profession EXP", "int", default=0),
            F("rank", "Profession Rank"),
            F("mastery", "Profession Mastery", "float", default=0),
            F("years_experience", "Years of Experience", "float", default=0),
            F("professional_reputation", "Professional Reputation", "int", default=0),
            F("certification", "Certification"),
            F("workplace", "Current Workplace"),
            F("employment_status", "Employment Status"),
            F("specialization", "Specialization"),
            F("professional_skills", "Professional Skills", "json"),
        ),
        description="Profession-specific expandable data is stored as key/value rows in character_profession_data.",
    ))
    _section(SectionSpec(
        "equipment", "🎽 Equipment & Armor", "character_equipment", "collection",
        (
            F("inventory_id", "Inventory Item ID", "int"),
            F("name", "Equipment Name", required=True),
            F("equipment_type", "Equipment Type"),
            F("slot", "Equipment Slot", "choice",
              choices=("head", "chest", "shoulders", "hands", "legs", "feet",
                       "belt", "accessory_1", "accessory_2", "accessory_3", "other")),
            F("tier", "Equipment Tier"),
            F("star", "Equipment Star", "int", default=0),
            F("rarity", "Equipment Rarity"),
            F("level", "Equipment Level", "int", default=1),
            F("durability", "Durability", "float", default=100),
            F("condition", "Equipment Condition"),
            F("bonuses", "Equipment Bonuses", "json"),
            F("effects", "Equipment Effects", "json"),
            F("is_equipped", "Equipped", "bool", default=False),
        ),
        extra_permission=Permission.INVENTORY_ADMIN,
        description="Metadata layer over the existing inventories.is_equipped system; it never replaces inventory rows.",
    ))
    _section(SectionSpec(
        "weapons", "⚔️ Weapons & Mastery", "character_equipped_weapons", "collection",
        (
            F("equipment_id", "Equipment ID", "int"),
            F("slot_index", "Slot (1-3)", "int", required=True),
            F("is_primary", "Primary Weapon", "bool", default=False),
        ),
        extra_permission=Permission.INVENTORY_ADMIN,
        description="A maximum of three equipped weapons; proficiency is tracked separately and is independent of equipment.",
    ))
    _section(SectionSpec(
        "proficiency", "🎯 Weapon Proficiency", "character_weapon_proficiencies", "collection",
        (
            F("weapon_type", "Weapon Type", required=True),
            F("mastery", "Mastery", "float", default=0),
            F("proficiency", "Proficiency", "int", default=0),
            F("weapon_xp", "Weapon EXP", "int", default=0),
            F("weapon_skill", "Weapon Skill"),
            F("rank", "Rank"),
        ),
        description="Expandable catalogue: new weapon types are new rows, never a schema change.",
    ))
    _section(SectionSpec(
        "clothing", "👕 Clothing & Appearance", "character_outfits", "collection",
        (
            F("name", "Outfit Name", required=True),
            F("outfit_type", "Outfit Type"),
            F("clothing_description", "Clothing Description", max_length=4000),
            F("clothing_color", "Clothing Color"),
            F("clothing_material", "Clothing Material"),
            F("headwear", "Headwear"),
            F("upper_clothing", "Upper Clothing"),
            F("lower_clothing", "Lower Clothing"),
            F("footwear", "Footwear"),
            F("gloves", "Gloves"),
            F("accessories", "Accessories"),
            F("jewelry", "Jewelry"),
            F("appearance_modifiers", "Appearance Modifiers", "json"),
            F("visual_effects", "Visual Effects", "json"),
            F("is_current", "Current Outfit", "bool", default=False),
        ),
        description="Cosmetic only; clothing grants no combat bonus unless explicitly configured elsewhere.",
    ))
    _section(SectionSpec(
        "inventory", "🎒 Inventory & Possessions", None, "integration",
        description="Live view of the existing inventories/items tables, including equipped state.",
    ))
    _section(SectionSpec(
        "economy", "💰 Resources & Economy", None, "integration",
        description="Balances are read through EconomyService; this section never mutates money directly.",
    ))
    _section(SectionSpec(
        "currencies", "🪙 Supplementary Currencies", "character_currencies", "collection",
        (
            F("currency_code", "Currency Code", "choice", required=True,
              choices=("gold", "silver", "copper", "other")),
            F("amount", "Amount", "int", default=0),
        ),
        extra_permission=Permission.ECONOMY_ADMIN,
        description="Metadata currencies only. XEL balances and every financial operation stay in EconomyService.",
    ))
    _section(SectionSpec(
        "condition", "🩺 Physical Condition", "character_conditions", "collection",
        (
            F("condition_type", "Condition Type", "choice", required=True,
              choices=("health", "injury", "disease", "fatigue", "hunger", "thirst",
                       "sleep", "poison", "buff", "debuff", "status_effect",
                       "mental", "recovery")),
            F("name", "Name", required=True),
            F("severity", "Severity", "int"),
            F("duration", "Duration"),
            F("source", "Source"),
            F("effect_data", "Effect Data", "json"),
            F("is_active", "Active", "bool", default=True),
            F("expires_at", "Expires At"),
        ),
        description="Multiple simultaneous injuries and effects; combat status effects are shown separately as integration data.",
    ))
    _section(SectionSpec(
        "relationships", "🤝 Relationships", "character_relationships", "collection",
        (
            F("relation_type", "Relationship Type", "choice", required=True,
              choices=("family", "friend", "enemy", "ally", "rival", "employer",
                       "employee", "guild", "faction")),
            F("target_character_id", "Character ID", "int"),
            F("target_name", "Name"),
            F("relationship_status", "Status"),
            F("reputation", "Reputation", "int", default=0),
            F("note", "Note", max_length=4000),
        ),
        description="Relationships may reference another real character or store an external name.",
    ))
    _section(SectionSpec(
        "achievements", "🏆 Achievements", "character_achievements", "collection",
        (
            F("achievement_key", "Achievement Key", required=True),
            F("title", "Title"),
            F("category", "Category"),
            F("status", "Status", "choice", default="active",
              choices=("active", "completed", "failed")),
            F("progress", "Progress", "int", default=0),
            F("reward", "Reward", "json"),
            F("source_ref", "Source Reference"),
        ),
        description="Quest/mission history stays in mission_service; this table tracks titles, awards and milestones.",
    ))
    _section(SectionSpec(
        "knowledge", "📚 Knowledge & Experience", "character_knowledge", "collection",
        (
            F("category", "Category", "choice", required=True,
              choices=("language", "academic", "history", "geography", "science",
                       "magic", "monster", "weapon", "crafting", "recipe",
                       "book", "research")),
            F("subject", "Subject", required=True),
            F("level", "Level", "int", default=0),
            F("proficiency", "Proficiency", "float", default=0),
            F("progress", "Progress", "int", default=0),
            F("notes", "Notes", max_length=4000),
        ),
    ))
    _section(SectionSpec(
        "potential", "🌱 Development & Potential", "character_potential", "single",
        (
            F("overall_potential", "Character Potential", "int"),
            F("growth_rate", "Growth Rate", "float"),
            F("strength_potential", "Strength Potential", "int"),
            F("intelligence_potential", "Intelligence Potential", "int"),
            F("agility_potential", "Agility Potential", "int"),
            F("magic_potential", "Magic Potential", "int"),
            F("combat_potential", "Combat Potential", "int"),
            F("skill_learning_rate", "Skill Learning Rate", "float"),
            F("talent_capacity", "Talent Capacity", "int"),
            F("unlocked_talents", "Unlocked Talents", "int", default=0),
            F("locked_talents", "Locked Talents", "int", default=0),
            F("evolution_status", "Evolution Status"),
            F("advancement_requirements", "Advancement Requirements", max_length=4000),
        ),
        description="Long-term growth capacity; intentionally separate from current attributes and skill levels.",
    ))
    _section(SectionSpec(
        "system", "🗄️ System Records", None, "integration",
        description="Creation/update timestamps, owner, database record ID, data version and restrictions.",
    ))
    _section(SectionSpec(
        "talents", "🌟 Talents", "character_talents", "collection",
        (
            F("name", "Talent Name", required=True),
            F("category", "Talent Category", "choice",
              choices=("combat", "physical", "magical", "intellectual",
                       "professional", "crafting", "social", "survival",
                       "special", "innate")),
            F("talent_type", "Talent Type"),
            F("description", "Description", max_length=4000),
            F("rarity", "Rarity"),
            F("rank", "Rank"),
            F("level", "Level", "int", default=1),
            F("grade", "Grade"),
            F("potential", "Talent Potential", "int", default=0),
            F("mastery", "Talent Mastery", "float", default=0),
            F("effects", "Effects", "json"),
            F("passive_bonuses", "Passive Bonuses", "json"),
            F("activation_conditions", "Activation Conditions", max_length=4000),
            F("unlock_requirements", "Unlock Requirements", max_length=4000),
            F("upgrade_requirements", "Upgrade Requirements", max_length=4000),
            F("evolution_status", "Evolution Status"),
            F("limitations", "Limitations", max_length=4000),
        ),
        description="Innate capacities; not the same concept as learned skills.",
    ))
    _section(SectionSpec(
        "personality", "🧠 Personality", "character_personality", "single",
        (
            F("personality_type", "Personality Type"),
            F("temperament", "Temperament"),
            F("behavior", "Behavior", max_length=4000),
            F("aggression", "Aggression", "int"),
            F("patience", "Patience", "int"),
            F("confidence", "Confidence", "int"),
            F("discipline", "Discipline", "int"),
            F("loyalty", "Loyalty", "int"),
            F("courage", "Courage", "int"),
            F("curiosity", "Curiosity", "int"),
            F("leadership", "Leadership", "int"),
            F("decision_making", "Decision Making"),
            F("social_behavior", "Social Behavior"),
            F("fears", "Fears", max_length=4000),
            F("motivations", "Motivations", max_length=4000),
            F("personal_goals", "Personal Goals", max_length=4000),
        ),
    ))
    _section(SectionSpec(
        "traits", "🔹 Traits", "character_traits", "collection",
        (
            F("name", "Trait Name", required=True),
            F("category", "Trait Category"),
            F("trait_type", "Trait Type"),
            F("description", "Description", max_length=4000),
            F("rarity", "Rarity"),
            F("polarity", "Positive / Negative", "choice",
              choices=("positive", "negative", "neutral")),
            F("passive_effects", "Passive Effects", "json"),
            F("active_effects", "Active Effects", "json"),
            F("conditions", "Conditions", max_length=4000),
            F("limitations", "Limitations", max_length=4000),
        ),
    ))
    _section(SectionSpec(
        "tactics", "🎖️ Tactics", "character_tactics", "collection",
        (
            F("name", "Tactical Name", required=True),
            F("category", "Tactical Category"),
            F("combat_strategy", "Combat Strategy", max_length=4000),
            F("preferred_range", "Preferred Combat Range"),
            F("offensive_behavior", "Offensive Behavior"),
            F("defensive_behavior", "Defensive Behavior"),
            F("team_role", "Team Role"),
            F("formation_preference", "Formation Preference"),
            F("target_priority", "Target Priority"),
            F("retreat_conditions", "Retreat Conditions"),
            F("tactical_intelligence", "Tactical Intelligence", "int", default=0),
            F("tactical_experience", "Tactical Experience", "int", default=0),
            F("tactical_mastery", "Tactical Mastery", "float", default=0),
            F("special_strategies", "Special Strategies", max_length=4000),
        ),
    ))
    _section(SectionSpec(
        "body", "🦴 Body Details", "character_body_info", "single",
        (
            F("body_type", "Body Type"),
            F("height", "Height", "float"),
            F("weight", "Weight", "float"),
            F("body_build", "Body Build"),
            F("muscle_mass", "Muscle Mass", "float"),
            F("body_fat", "Body Fat", "float"),
            F("physical_structure", "Physical Structure"),
            F("skin_type", "Skin Type"),
            F("hair_type", "Hair Type"),
            F("eye_color", "Eye Color"),
            F("hair_color", "Hair Color"),
            F("distinguishing_marks", "Distinguishing Marks"),
            F("physical_strength", "Physical Strength", "int"),
            F("running_speed", "Running Speed", "float"),
            F("sprint_speed", "Sprint Speed", "float"),
            F("jump_height", "Jump Height", "float"),
            F("jump_distance", "Jump Distance", "float"),
            F("swimming_ability", "Swimming Ability"),
            F("climbing_ability", "Climbing Ability"),
            F("balance", "Balance", "int"),
            F("flexibility", "Flexibility", "int"),
            F("coordination", "Coordination", "int"),
            F("reflexes", "Reflexes", "int"),
            F("physical_endurance", "Physical Endurance", "int"),
            F("recovery_capacity", "Recovery Capacity", "int"),
        ),
        description="Body-part records are a separate sub-section; non-human species may define any structure.",
    ))
    _section(SectionSpec(
        "body_parts", "🩻 Body Parts", "character_body_parts", "collection",
        (
            F("part_code", "Body Part", required=True),
            F("condition", "Condition"),
            F("function", "Function"),
            F("injury", "Injury"),
        ),
    ))
    _section(SectionSpec(
        "resistance", "🛡️ Resistance & Immunity", "character_resistances", "collection",
        (
            F("resistance_type", "Resistance Type", required=True),
            F("resistance_value", "Resistance Value", "float", default=0),
            F("immunity", "Immunity", "bool", default=False),
            F("resistance_source", "Resistance Source"),
            F("resistance_penetration", "Resistance Penetration", "float", default=0),
            F("immunity_source", "Immunity Source"),
            F("immunity_duration", "Immunity Duration"),
            F("immunity_conditions", "Immunity Conditions"),
            F("weaknesses", "Weaknesses", max_length=4000),
            F("vulnerabilities", "Vulnerabilities", max_length=4000),
            F("resistance_cap", "Resistance Cap", "float"),
        ),
        description="Profile records are metadata; combat still uses the existing engine's resistance rules.",
    ))
    _section(SectionSpec(
        "crafting", "⚒️ Crafting & Production", "character_crafting", "collection",
        (
            F("production_category", "Production Category", required=True),
            F("crafting_profession", "Crafting Profession"),
            F("level", "Crafting Level", "int", default=1),
            F("xp", "Crafting EXP", "int", default=0),
            F("mastery", "Crafting Mastery", "float", default=0),
            F("rank", "Crafting Rank"),
            F("specialization", "Specialization"),
            F("production_speed", "Production Speed", "float"),
            F("production_quality", "Production Quality", "float"),
            F("success_rate", "Success Rate", "float"),
            F("critical_success_rate", "Critical Success Rate", "float"),
            F("material_knowledge", "Material Knowledge", "json"),
            F("recipe_knowledge", "Recipe Knowledge", "json"),
            F("production_capacity", "Production Capacity", "int"),
            F("required_tools", "Required Tools", "json"),
            F("required_materials", "Required Materials", "json"),
            F("production_cost", "Production Cost", "int", default=0),
            F("products_created", "Products Created", "int", default=0),
        ),
        description="Multiple crafting professions per character; no production rules are invented.",
    ))
    _section(SectionSpec(
        "housing", "🏠 Housing & Property", "character_properties", "collection",
        (
            F("name", "Property Name", required=True),
            F("property_type", "Property Type", "choice",
              choices=("house", "apartment", "estate", "mansion", "castle", "land",
                       "farm", "shop", "restaurant", "workshop", "factory",
                       "warehouse", "laboratory", "other")),
            F("ownership_type", "Ownership Type"),
            F("location", "Location"),
            F("size", "Property Size"),
            F("level", "Property Level", "int", default=1),
            F("tier", "Property Tier"),
            F("value", "Property Value", "int", default=0),
            F("condition", "Current Condition"),
            F("security_level", "Security Level", "int"),
            F("storage_capacity", "Storage Capacity", "int"),
            F("production_capacity", "Production Capacity", "int"),
            F("maintenance_cost", "Maintenance Cost", "int", default=0),
            F("employees", "Employees", "json"),
            F("facilities", "Facilities", "json"),
            F("upgrades", "Upgrades", "json"),
            F("ownership_status", "Ownership Status"),
        ),
    ))
    _section(SectionSpec(
        "companions", "🐾 Pets & Companions", "character_companions", "collection",
        (
            F("name", "Companion Name", required=True),
            F("companion_type", "Companion Type", "choice",
              choices=("pet", "combat", "mount", "summoned", "familiar",
                       "tamed", "mechanical", "human", "other")),
            F("species", "Species"),
            F("level", "Level", "int", default=1),
            F("xp", "EXP", "int", default=0),
            F("rank", "Rank"),
            F("rarity", "Rarity"),
            F("hp", "HP", "int", default=0),
            F("attack", "Attack", "int", default=0),
            F("defense", "Defense", "int", default=0),
            F("speed", "Speed", "int", default=0),
            F("abilities", "Abilities", "json"),
            F("skills", "Skills", "json"),
            F("loyalty", "Loyalty", "int", default=0),
            F("bond_level", "Bond Level", "int", default=0),
            F("bond_xp", "Bond EXP", "int", default=0),
            F("training_level", "Training Level", "int", default=0),
            F("equipment", "Equipment", "json"),
            F("status", "Current Status"),
            F("acquisition_method", "Acquisition Method"),
            F("ownership_status", "Ownership Status"),
        ),
    ))
    _section(SectionSpec(
        "reputation", "🏅 Reputation & Fame", "character_reputation", "collection",
        (
            F("reputation_type", "Reputation Type", "choice", required=True,
              choices=("public", "regional", "guild", "faction", "professional",
                       "combat", "criminal", "royal", "merchant", "personal")),
            F("organization", "Faction / Organization"),
            F("region", "Region"),
            F("reputation", "Current Reputation", "int", default=0),
            F("reputation_level", "Reputation Level"),
            F("fame_points", "Fame Points", "int", default=0),
            F("infamy_points", "Infamy Points", "int", default=0),
            F("social_standing", "Social Standing"),
            F("public_recognition", "Public Recognition"),
            F("titles_earned", "Titles Earned", "json"),
            F("reputation_source", "Reputation Source"),
        ),
        description="Each (type, organization, region) is independent; changes are stored in character_reputation_changes.",
    ))

    SECTION_ORDER = tuple(SECTIONS.keys())


_build()
