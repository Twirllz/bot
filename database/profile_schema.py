"""Normalized extended character-profile schema.

This module is intentionally separate from ``database.database`` so the core
schema file stays readable. Every table references ``characters(id)`` and is
created with ``CREATE TABLE IF NOT EXISTS``; ``migrate_profile_schema`` only
adds missing tables/indexes and never deletes or rewrites existing data.

Design rules:
* Existing gameplay tables (characters, inventories, accounts, skills,
  missions, combat_*) remain the single source of truth. This schema stores
  only data that does not already exist.
* Collections get their own rows; JSON is used only for genuinely open-ended
  structures (bonuses, effects, requirements, history).
* Optional display fields are NULL until an authorized actor sets them, so an
  untouched character keeps the exact behaviour it had before this module.
"""

from typing import Iterable


STATEMENTS: Iterable[str] = (
    # 01 Basic information -------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_profiles (
        character_id INTEGER PRIMARY KEY,
        alias TEXT,
        image_ref TEXT,
        portrait_ref TEXT,
        gender TEXT,
        age INTEGER CHECK (age IS NULL OR age >= 0),
        date_of_birth TEXT,
        race_name TEXT,
        nationality TEXT,
        birthplace TEXT,
        current_location TEXT,
        height REAL CHECK (height IS NULL OR height >= 0),
        weight REAL CHECK (weight IS NULL OR weight >= 0),
        body_type TEXT,
        appearance_description TEXT,
        personality_description TEXT,
        biography TEXT,
        character_status TEXT,
        faction TEXT,
        data_version INTEGER NOT NULL DEFAULT 1,
        notes TEXT,
        special_restrictions TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    # 02 Progression -------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_progression (
        character_id INTEGER PRIMARY KEY,
        total_lifetime_xp INTEGER NOT NULL DEFAULT 0 CHECK (total_lifetime_xp >= 0),
        highest_level INTEGER NOT NULL DEFAULT 1 CHECK (highest_level >= 1),
        character_tier TEXT,
        progression_status TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    # 03 Attributes (only the non-core attributes; core 8 live in characters)
    """
    CREATE TABLE IF NOT EXISTS character_attribute_values (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        attr_code TEXT NOT NULL,
        base_value INTEGER NOT NULL DEFAULT 5 CHECK (base_value >= 0),
        modifier_value INTEGER NOT NULL DEFAULT 0,
        source TEXT DEFAULT 'manual',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
        UNIQUE (character_id, attr_code)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_attributes_char "
    "ON character_attribute_values(character_id)",
    # 04 Combat statistics (display-only overrides; no gameplay rule change)
    """
    CREATE TABLE IF NOT EXISTS character_combat_overrides (
        character_id INTEGER PRIMARY KEY,
        physical_attack INTEGER CHECK (physical_attack IS NULL OR physical_attack >= 0),
        magical_attack INTEGER CHECK (magical_attack IS NULL OR magical_attack >= 0),
        physical_defense INTEGER CHECK (physical_defense IS NULL OR physical_defense >= 0),
        magical_defense INTEGER CHECK (magical_defense IS NULL OR magical_defense >= 0),
        movement_speed REAL CHECK (movement_speed IS NULL OR movement_speed >= 0),
        attack_speed REAL CHECK (attack_speed IS NULL OR attack_speed >= 0),
        critical_rate REAL CHECK (critical_rate IS NULL OR critical_rate >= 0),
        critical_damage REAL CHECK (critical_damage IS NULL OR critical_damage >= 0),
        accuracy REAL CHECK (accuracy IS NULL OR accuracy >= 0),
        evasion REAL CHECK (evasion IS NULL OR evasion >= 0),
        elemental_resistance REAL,
        status_effect_resistance REAL,
        recovery_rate REAL CHECK (recovery_rate IS NULL OR recovery_rate >= 0),
        regeneration_rate REAL CHECK (regeneration_rate IS NULL OR regeneration_rate >= 0),
        carrying_capacity REAL CHECK (carrying_capacity IS NULL OR carrying_capacity >= 0),
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    # 05 Abilities ---------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_abilities (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        ability_type TEXT,
        category TEXT,
        description TEXT,
        level INTEGER NOT NULL DEFAULT 1 CHECK (level >= 1),
        rank TEXT,
        mastery REAL NOT NULL DEFAULT 0 CHECK (mastery >= 0),
        activation_type TEXT,
        mana_cost INTEGER NOT NULL DEFAULT 0 CHECK (mana_cost >= 0),
        stamina_cost INTEGER NOT NULL DEFAULT 0 CHECK (stamina_cost >= 0),
        cooldown INTEGER NOT NULL DEFAULT 0 CHECK (cooldown >= 0),
        range REAL CHECK (range IS NULL OR range >= 0),
        duration TEXT,
        effect TEXT,
        limitations TEXT,
        unlock_requirements TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_abilities_char "
    "ON character_abilities(character_id)",
    # 06 Skills: extended metadata only, progression stays in character_skills
    """
    CREATE TABLE IF NOT EXISTS character_skill_details (
        character_id INTEGER NOT NULL,
        skill_id TEXT NOT NULL,
        category TEXT,
        description TEXT,
        skill_xp INTEGER NOT NULL DEFAULT 0 CHECK (skill_xp >= 0),
        xp_to_next INTEGER NOT NULL DEFAULT 0 CHECK (xp_to_next >= 0),
        mastery_percentage REAL NOT NULL DEFAULT 0 CHECK (mastery_percentage >= 0),
        rank TEXT,
        skill_status TEXT,
        acquisition_method TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (character_id, skill_id),
        FOREIGN KEY (character_id, skill_id)
            REFERENCES character_skills(character_id, skill_id) ON DELETE CASCADE
    )
    """,
    # 07 Profession --------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_professions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        slot TEXT NOT NULL CHECK (slot IN ('primary', 'secondary', 'additional')),
        profession_key TEXT NOT NULL,
        level INTEGER NOT NULL DEFAULT 1 CHECK (level >= 1),
        xp INTEGER NOT NULL DEFAULT 0 CHECK (xp >= 0),
        rank TEXT,
        mastery REAL NOT NULL DEFAULT 0 CHECK (mastery >= 0),
        years_experience REAL NOT NULL DEFAULT 0 CHECK (years_experience >= 0),
        professional_reputation INTEGER NOT NULL DEFAULT 0,
        certification TEXT,
        workplace TEXT,
        employment_status TEXT,
        specialization TEXT,
        professional_skills TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
        UNIQUE (character_id, slot)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS character_profession_data (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        profession_id INTEGER NOT NULL,
        data_key TEXT NOT NULL,
        data_value TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (profession_id) REFERENCES character_professions(id) ON DELETE CASCADE,
        UNIQUE (profession_id, data_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_professions_char "
    "ON character_professions(character_id)",
    # 19 Talents -----------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_talents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        category TEXT,
        talent_type TEXT,
        description TEXT,
        rarity TEXT,
        rank TEXT,
        level INTEGER NOT NULL DEFAULT 1 CHECK (level >= 1),
        grade TEXT,
        potential INTEGER NOT NULL DEFAULT 0 CHECK (potential >= 0),
        mastery REAL NOT NULL DEFAULT 0 CHECK (mastery >= 0),
        effects TEXT,
        passive_bonuses TEXT,
        activation_conditions TEXT,
        unlock_requirements TEXT,
        upgrade_requirements TEXT,
        evolution_status TEXT,
        limitations TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_talents_char "
    "ON character_talents(character_id)",
    # 20 Traits / tactics / personality ------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_traits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        category TEXT,
        trait_type TEXT,
        description TEXT,
        rarity TEXT,
        polarity TEXT CHECK (polarity IS NULL OR polarity IN ('positive', 'negative', 'neutral')),
        passive_effects TEXT,
        active_effects TEXT,
        conditions TEXT,
        limitations TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_traits_char "
    "ON character_traits(character_id)",
    """
    CREATE TABLE IF NOT EXISTS character_tactics (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        category TEXT,
        combat_strategy TEXT,
        preferred_range TEXT,
        offensive_behavior TEXT,
        defensive_behavior TEXT,
        team_role TEXT,
        formation_preference TEXT,
        target_priority TEXT,
        retreat_conditions TEXT,
        tactical_intelligence INTEGER NOT NULL DEFAULT 0 CHECK (tactical_intelligence >= 0),
        tactical_experience INTEGER NOT NULL DEFAULT 0 CHECK (tactical_experience >= 0),
        tactical_mastery REAL NOT NULL DEFAULT 0 CHECK (tactical_mastery >= 0),
        special_strategies TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_tactics_char "
    "ON character_tactics(character_id)",
    """
    CREATE TABLE IF NOT EXISTS character_personality (
        character_id INTEGER PRIMARY KEY,
        personality_type TEXT,
        temperament TEXT,
        behavior TEXT,
        aggression INTEGER CHECK (aggression IS NULL OR aggression BETWEEN 0 AND 100),
        patience INTEGER CHECK (patience IS NULL OR patience BETWEEN 0 AND 100),
        confidence INTEGER CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 100),
        discipline INTEGER CHECK (discipline IS NULL OR discipline BETWEEN 0 AND 100),
        loyalty INTEGER CHECK (loyalty IS NULL OR loyalty BETWEEN 0 AND 100),
        courage INTEGER CHECK (courage IS NULL OR courage BETWEEN 0 AND 100),
        curiosity INTEGER CHECK (curiosity IS NULL OR curiosity BETWEEN 0 AND 100),
        leadership INTEGER CHECK (leadership IS NULL OR leadership BETWEEN 0 AND 100),
        decision_making TEXT,
        social_behavior TEXT,
        fears TEXT,
        motivations TEXT,
        personal_goals TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    # 08-09 Equipment, weapons, proficiency --------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_equipment (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        inventory_id INTEGER,
        name TEXT NOT NULL,
        equipment_type TEXT,
        slot TEXT,
        tier TEXT,
        star INTEGER NOT NULL DEFAULT 0 CHECK (star BETWEEN 0 AND 10),
        rarity TEXT,
        level INTEGER NOT NULL DEFAULT 1 CHECK (level >= 1),
        durability REAL NOT NULL DEFAULT 100 CHECK (durability >= 0),
        condition TEXT,
        bonuses TEXT,
        effects TEXT,
        is_equipped INTEGER NOT NULL DEFAULT 0 CHECK (is_equipped IN (0, 1)),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
        FOREIGN KEY (inventory_id) REFERENCES inventories(id) ON DELETE SET NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_equipment_char_slot "
    "ON character_equipment(character_id, slot)",
    """
    CREATE TABLE IF NOT EXISTS character_equipped_weapons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        equipment_id INTEGER,
        slot_index INTEGER NOT NULL CHECK (slot_index BETWEEN 1 AND 3),
        is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0, 1)),
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
        FOREIGN KEY (equipment_id) REFERENCES character_equipment(id) ON DELETE SET NULL,
        UNIQUE (character_id, slot_index)
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_profile_primary_weapon "
    "ON character_equipped_weapons(character_id) WHERE is_primary = 1",
    """
    CREATE TABLE IF NOT EXISTS character_weapon_proficiencies (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        weapon_type TEXT NOT NULL,
        mastery REAL NOT NULL DEFAULT 0 CHECK (mastery >= 0),
        proficiency INTEGER NOT NULL DEFAULT 0 CHECK (proficiency >= 0),
        weapon_xp INTEGER NOT NULL DEFAULT 0 CHECK (weapon_xp >= 0),
        weapon_skill TEXT,
        rank TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
        UNIQUE (character_id, weapon_type)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_weapon_prof_char "
    "ON character_weapon_proficiencies(character_id)",
    # 10 Clothing ----------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_outfits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        outfit_type TEXT,
        clothing_description TEXT,
        clothing_color TEXT,
        clothing_material TEXT,
        headwear TEXT,
        upper_clothing TEXT,
        lower_clothing TEXT,
        footwear TEXT,
        gloves TEXT,
        accessories TEXT,
        jewelry TEXT,
        appearance_modifiers TEXT,
        visual_effects TEXT,
        is_current INTEGER NOT NULL DEFAULT 0 CHECK (is_current IN (0, 1)),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_outfits_char "
    "ON character_outfits(character_id)",
    # 12 Supplementary currencies (XEL itself stays in accounts) ----------
    """
    CREATE TABLE IF NOT EXISTS character_currencies (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        currency_code TEXT NOT NULL,
        amount INTEGER NOT NULL DEFAULT 0,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
        UNIQUE (character_id, currency_code)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_currencies_char "
    "ON character_currencies(character_id)",
    # 13 Physical condition ------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_conditions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        condition_type TEXT NOT NULL,
        name TEXT NOT NULL,
        severity INTEGER CHECK (severity IS NULL OR severity BETWEEN 0 AND 100),
        duration TEXT,
        source TEXT,
        effect_data TEXT,
        is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
        applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        expires_at TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_conditions_char "
    "ON character_conditions(character_id, is_active)",
    # 14 Relationships -----------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_relationships (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        relation_type TEXT NOT NULL,
        target_character_id INTEGER,
        target_name TEXT,
        relationship_status TEXT,
        reputation INTEGER NOT NULL DEFAULT 0,
        note TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
        FOREIGN KEY (target_character_id) REFERENCES characters(id) ON DELETE SET NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_profile_relationship "
    "ON character_relationships(character_id, relation_type, "
    "IFNULL(target_character_id, -1), IFNULL(target_name, ''))",
    "CREATE INDEX IF NOT EXISTS idx_profile_relationships_char "
    "ON character_relationships(character_id)",
    # 15 Achievements ------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_achievements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        achievement_key TEXT NOT NULL,
        title TEXT,
        category TEXT,
        status TEXT NOT NULL DEFAULT 'active'
            CHECK (status IN ('active', 'completed', 'failed')),
        progress INTEGER NOT NULL DEFAULT 0 CHECK (progress >= 0),
        reward TEXT,
        source_ref TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
        UNIQUE (character_id, achievement_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_achievements_char "
    "ON character_achievements(character_id)",
    # 16 Knowledge ---------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_knowledge (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        category TEXT NOT NULL,
        subject TEXT NOT NULL,
        level INTEGER NOT NULL DEFAULT 0 CHECK (level >= 0),
        proficiency REAL NOT NULL DEFAULT 0 CHECK (proficiency >= 0),
        progress INTEGER NOT NULL DEFAULT 0 CHECK (progress >= 0),
        notes TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
        UNIQUE (character_id, category, subject)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_knowledge_char "
    "ON character_knowledge(character_id)",
    # 17 Potential ---------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_potential (
        character_id INTEGER PRIMARY KEY,
        overall_potential INTEGER CHECK (overall_potential IS NULL OR overall_potential >= 0),
        growth_rate REAL,
        strength_potential INTEGER,
        intelligence_potential INTEGER,
        agility_potential INTEGER,
        magic_potential INTEGER,
        combat_potential INTEGER,
        skill_learning_rate REAL,
        talent_capacity INTEGER,
        unlocked_talents INTEGER NOT NULL DEFAULT 0 CHECK (unlocked_talents >= 0),
        locked_talents INTEGER NOT NULL DEFAULT 0 CHECK (locked_talents >= 0),
        evolution_status TEXT,
        advancement_requirements TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    # 21 Body --------------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_body_info (
        character_id INTEGER PRIMARY KEY,
        body_type TEXT,
        height REAL CHECK (height IS NULL OR height >= 0),
        weight REAL CHECK (weight IS NULL OR weight >= 0),
        body_build TEXT,
        muscle_mass REAL,
        body_fat REAL,
        physical_structure TEXT,
        skin_type TEXT,
        hair_type TEXT,
        eye_color TEXT,
        hair_color TEXT,
        distinguishing_marks TEXT,
        physical_strength INTEGER,
        running_speed REAL,
        sprint_speed REAL,
        jump_height REAL,
        jump_distance REAL,
        swimming_ability TEXT,
        climbing_ability TEXT,
        balance INTEGER,
        flexibility INTEGER,
        coordination INTEGER,
        reflexes INTEGER,
        physical_endurance INTEGER,
        recovery_capacity INTEGER,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS character_body_parts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        part_code TEXT NOT NULL,
        condition TEXT,
        function TEXT,
        injury TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
        UNIQUE (character_id, part_code)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_body_parts_char "
    "ON character_body_parts(character_id)",
    # 22 Resistances -------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_resistances (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        resistance_type TEXT NOT NULL,
        resistance_value REAL NOT NULL DEFAULT 0,
        immunity INTEGER NOT NULL DEFAULT 0 CHECK (immunity IN (0, 1)),
        resistance_source TEXT,
        resistance_penetration REAL NOT NULL DEFAULT 0,
        immunity_source TEXT,
        immunity_duration TEXT,
        immunity_conditions TEXT,
        weaknesses TEXT,
        vulnerabilities TEXT,
        resistance_cap REAL,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
        UNIQUE (character_id, resistance_type)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_resistances_char "
    "ON character_resistances(character_id)",
    # 23 Crafting ----------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_crafting (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        production_category TEXT NOT NULL,
        crafting_profession TEXT,
        level INTEGER NOT NULL DEFAULT 1 CHECK (level >= 1),
        xp INTEGER NOT NULL DEFAULT 0 CHECK (xp >= 0),
        mastery REAL NOT NULL DEFAULT 0 CHECK (mastery >= 0),
        rank TEXT,
        specialization TEXT,
        production_speed REAL,
        production_quality REAL,
        success_rate REAL,
        critical_success_rate REAL,
        material_knowledge TEXT,
        recipe_knowledge TEXT,
        production_capacity INTEGER,
        required_tools TEXT,
        required_materials TEXT,
        production_cost INTEGER NOT NULL DEFAULT 0 CHECK (production_cost >= 0),
        products_created INTEGER NOT NULL DEFAULT 0 CHECK (products_created >= 0),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
        UNIQUE (character_id, production_category, crafting_profession)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_crafting_char "
    "ON character_crafting(character_id)",
    # 24 Property ----------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_properties (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        property_type TEXT,
        ownership_type TEXT,
        location TEXT,
        size TEXT,
        level INTEGER NOT NULL DEFAULT 1 CHECK (level >= 1),
        tier TEXT,
        value INTEGER NOT NULL DEFAULT 0 CHECK (value >= 0),
        condition TEXT,
        security_level INTEGER,
        storage_capacity INTEGER,
        production_capacity INTEGER,
        maintenance_cost INTEGER NOT NULL DEFAULT 0 CHECK (maintenance_cost >= 0),
        employees TEXT,
        facilities TEXT,
        upgrades TEXT,
        ownership_status TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_properties_char "
    "ON character_properties(character_id)",
    # 25 Companions --------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_companions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        companion_type TEXT,
        species TEXT,
        level INTEGER NOT NULL DEFAULT 1 CHECK (level >= 1),
        xp INTEGER NOT NULL DEFAULT 0 CHECK (xp >= 0),
        rank TEXT,
        rarity TEXT,
        hp INTEGER NOT NULL DEFAULT 0 CHECK (hp >= 0),
        attack INTEGER NOT NULL DEFAULT 0 CHECK (attack >= 0),
        defense INTEGER NOT NULL DEFAULT 0 CHECK (defense >= 0),
        speed INTEGER NOT NULL DEFAULT 0 CHECK (speed >= 0),
        abilities TEXT,
        skills TEXT,
        loyalty INTEGER NOT NULL DEFAULT 0,
        bond_level INTEGER NOT NULL DEFAULT 0 CHECK (bond_level >= 0),
        bond_xp INTEGER NOT NULL DEFAULT 0 CHECK (bond_xp >= 0),
        training_level INTEGER NOT NULL DEFAULT 0 CHECK (training_level >= 0),
        equipment TEXT,
        status TEXT,
        acquisition_method TEXT,
        ownership_status TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_companions_char "
    "ON character_companions(character_id)",
    # 26 Reputation --------------------------------------------------------
    """
    CREATE TABLE IF NOT EXISTS character_reputation (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        character_id INTEGER NOT NULL,
        reputation_type TEXT NOT NULL,
        organization TEXT,
        region TEXT,
        reputation INTEGER NOT NULL DEFAULT 0,
        reputation_level TEXT,
        fame_points INTEGER NOT NULL DEFAULT 0 CHECK (fame_points >= 0),
        infamy_points INTEGER NOT NULL DEFAULT 0 CHECK (infamy_points >= 0),
        social_standing TEXT,
        public_recognition TEXT,
        titles_earned TEXT,
        reputation_source TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_profile_reputation "
    "ON character_reputation(character_id, reputation_type, "
    "IFNULL(organization, ''), IFNULL(region, ''))",
    "CREATE INDEX IF NOT EXISTS idx_profile_reputation_char "
    "ON character_reputation(character_id)",
    """
    CREATE TABLE IF NOT EXISTS character_reputation_changes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        reputation_id INTEGER NOT NULL,
        delta INTEGER NOT NULL,
        reason TEXT,
        source TEXT,
        actor_id INTEGER,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (reputation_id) REFERENCES character_reputation(id) ON DELETE CASCADE,
        FOREIGN KEY (actor_id) REFERENCES users(telegram_id) ON DELETE SET NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_profile_reputation_changes_ref "
    "ON character_reputation_changes(reputation_id)",
)


def create_profile_tables(cursor) -> None:
    """Create all extended-profile tables and indexes if they are missing."""
    for statement in STATEMENTS:
        cursor.execute(statement)


def migrate_profile_schema(cursor) -> None:
    """Idempotent additive migration hook for the existing database system.

    ``create_profile_tables`` is already idempotent (IF NOT EXISTS), so this
    marker only records that the profile schema has been applied. A database
    created before this module gets exactly the same tables/indexes as a fresh
    one, with all pre-existing rows untouched.
    """
    create_profile_tables(cursor)
    row = cursor.execute(
        "SELECT value FROM system_settings WHERE key = 'profile_schema_v1_migrated'"
    ).fetchone()
    if row is None:
        cursor.execute(
            "INSERT INTO system_settings (key, value, description) VALUES (?, ?, ?)",
            (
                "profile_schema_v1_migrated",
                "1",
                "Normalized extended character profile schema (additive only)",
            ),
        )
