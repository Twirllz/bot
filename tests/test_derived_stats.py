"""Derived Stats phase tests (Combat 2.0 harder, step 1).

Covers the central derived-stat computation: level scaling, the real mana
formula (was aliasing HP), race mods feeding maxima, config-driven
initiative/defense coefficients, luck lowering the engine crit threshold, and
clamping on recalc.
"""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("derived_stats")

from config.game_config import GAME_CONFIG, GAME_RULES_VERSION, RACE_ATTRIBUTES  # noqa: E402
from database.database import DB  # noqa: E402
from services.character_service import CHARACTER_SERVICE, Character, Race  # noqa: E402
from services.combat.engine import CombatRules, COMBAT_RULES, Combatant, CombatantStats, CombatantState  # noqa: E402


def _combatant(luck: int = 5) -> Combatant:
    return Combatant(
        character_id=1,
        name="A",
        stats=CombatantStats(
            strength=5, dexterity=5, vigor=5, intelligence=5,
            stamina_stat=5, mana_stat=5, faith=5, luck=luck,
        ),
        state=CombatantState(hp=100, max_hp=100, stamina=100, max_stamina=100, mana=100, max_mana=100),
        team_id=1,
    )


class ManaFormulaTest(unittest.TestCase):
    def setUp(self):
        seed_users(1)
        self.char = create_test_character("DerivedHuman", "Human", "Warrior")

    def test_mana_no_longer_aliases_hp_formula(self):
        """Regression: max_mana used to reuse hp_formula_base + mana*10."""
        c = GAME_CONFIG.combat
        expected = (
            c.mana_formula_base
            + self.char.get_stat_with_race_mod("mana") * c.mana_formula_mana_multiplier
            + int(self.char.get_stat_with_race_mod("intelligence") * c.mana_formula_int_multiplier)
        )
        self.assertEqual(self.char.get_max_mana(), expected)
        self.assertNotEqual(self.char.get_max_mana(), self.char.get_max_hp(),
                            "Mana must not be the HP formula anymore")

    def test_level_1_human_defaults_stable(self):
        self.assertEqual(self.char.get_max_hp(), 150)
        self.assertEqual(self.char.get_max_stamina(), 110)
        self.assertEqual(self.char.get_max_mana(), 110)

    def test_mana_grows_with_mana_and_intelligence(self):
        self.char.stats.mana += 1
        self.char.stats.intelligence += 1
        CHARACTER_SERVICE.update_character(self.char)
        fresh = CHARACTER_SERVICE.get_character(self.char.id)
        c = GAME_CONFIG.combat
        expected = (
            c.mana_formula_base
            + fresh.get_stat_with_race_mod("mana") * c.mana_formula_mana_multiplier
            + int(fresh.get_stat_with_race_mod("intelligence") * c.mana_formula_int_multiplier)
        )
        self.assertEqual(fresh.get_max_mana(), expected)


class LevelScalingTest(unittest.TestCase):
    def setUp(self):
        seed_users(2)
        self.char = create_test_character("Leveler", "Human", "Warrior")

    def test_level_growth_uses_config_multipliers(self):
        c = GAME_CONFIG.combat
        ok, msg, leveled = CHARACTER_SERVICE.add_xp(self.char.id, 200, 2)
        self.assertTrue(ok, msg)
        self.assertTrue(leveled, "200 XP should level up")
        fresh = CHARACTER_SERVICE.get_character(self.char.id)
        self.assertGreaterEqual(fresh.level, 2)
        delta = (fresh.level - 1)
        self.assertEqual(fresh.get_max_hp(), 100 + fresh.get_stat_with_race_mod("vigor") * c.hp_formula_vigor_multiplier + delta * c.level_hp_multiplier)
        self.assertEqual(fresh.get_max_stamina(), c.max_stamina + fresh.get_stat_with_race_mod("stamina") * c.stamina_formula_stat_multiplier + delta * c.level_stamina_multiplier)
        self.assertEqual(fresh.get_max_mana(), c.mana_formula_base + fresh.get_stat_with_race_mod("mana") * c.mana_formula_mana_multiplier + int(fresh.get_stat_with_race_mod("intelligence") * c.mana_formula_int_multiplier) + delta * c.level_mana_multiplier)

    def test_recalc_clamps_current_to_new_max(self):
        c = GAME_CONFIG.combat
        # Bloat current mana above the would-be max, then level up: the clamp
        # (not a heal) must bring it back to max.
        self.char.combat_state.current_mana = 99999
        CHARACTER_SERVICE.update_character(self.char)
        fresh = CHARACTER_SERVICE.get_character(self.char.id)
        self.assertLessEqual(fresh.combat_state.current_mana, fresh.combat_state.max_mana)


class RaceModderivedTest(unittest.TestCase):
    def test_race_mods_feed_derived_stats(self):
        seed_users(3)
        elf = create_test_character("DerivedElf", "Elf", "Warrior")
        mods = RACE_ATTRIBUTES[elf.race].stat_modifiers
        c = GAME_CONFIG.combat
        expected_mana = (
            c.mana_formula_base
            + (elf.stats.mana + mods.get("mana", 0)) * c.mana_formula_mana_multiplier
            + int((elf.stats.intelligence + mods.get("intelligence", 0)) * c.mana_formula_int_multiplier)
        )
        self.assertEqual(elf.get_max_mana(), expected_mana)
        self.assertEqual(
            elf.compute_derived_stats().physical_defense,
            (elf.stats.dexterity + mods.get("dexterity", 0)) * c.defense_dexterity_multiplier
            + (elf.stats.vigor + mods.get("vigor", 0)) * c.defense_vigor_multiplier,
        )


class CriticalThresholdTest(unittest.TestCase):
    def test_luck_lowers_crit_threshold_in_engine(self):
        self.assertEqual(COMBAT_RULES.critical_threshold_for(_combatant(luck=5).stats), 95 - int(5 * 0.5))
        self.assertEqual(COMBAT_RULES.critical_threshold_for(_combatant(luck=20).stats), max(1, 95 - int(20 * 0.5)))
        self.assertGreater(
            COMBAT_RULES.critical_threshold_for(_combatant(luck=20).stats),
            COMBAT_RULES.critical_threshold_for(_combatant(luck=50).stats),
        )

    def test_luck_makes_crit_deterministic_via_config(self):
        class FixedRng:
            def randint(self, lo, hi):
                return 90

        # dex 5 → modifier 5; roll 90 → final 95. Base threshold 95, but luck
        # 20 (bonus 0.5/point → -10) makes 95 >= 85 → critical.
        attacker = _combatant(luck=20)
        defender = _combatant()
        res = COMBAT_RULES.resolve_attack(attacker, defender, "light", rng=FixedRng())
        self.assertTrue(res.success)
        self.assertEqual(res.result.value, "critical")

    def test_character_critical_threshold_matches_engine(self):
        seed_users(4)
        char = create_test_character("CritHuman", "Human", "Warrior")
        derived = char.compute_derived_stats()
        engine_stats = CombatantStats(
            strength=char.stats.strength, dexterity=char.stats.dexterity,
            vigor=char.stats.vigor, intelligence=char.stats.intelligence,
            stamina_stat=char.stats.stamina, mana_stat=char.stats.mana,
            faith=char.stats.faith, luck=char.get_stat_with_race_mod("luck"),
        )
        self.assertEqual(derived.critical_threshold, COMBAT_RULES.critical_threshold_for(engine_stats))


class CoefficientsTest(unittest.TestCase):
    def test_initiative_uses_config_coefficients(self):
        c = GAME_CONFIG.combat
        draft = _combatant()
        base = (
            draft.stats.dexterity * c.initiative_dexterity_multiplier
            + draft.stats.intelligence * c.initiative_intelligence_multiplier
        )
        self.assertEqual(COMBAT_RULES.calculate_initiative(draft.stats, rng=_FixedMin()), base + 1)

    def test_defense_uses_config_coefficients(self):
        c = GAME_CONFIG.combat
        draft = _combatant()
        expected = (
            draft.stats.dexterity * c.defense_dexterity_multiplier
            + draft.stats.vigor * c.defense_vigor_multiplier
        )
        self.assertEqual(COMBAT_RULES.calculate_defense(draft), expected)


class _FixedMin:
    def randint(self, lo, hi):
        return lo


class RulesVersionTest(unittest.TestCase):
    def test_rules_version_bumped(self):
        self.assertEqual(GAME_RULES_VERSION, 12)
        self.assertTrue(str(GAME_RULES_VERSION) in COMBAT_RULES.version)


if __name__ == "__main__":
    unittest.main()
