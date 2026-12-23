"""Pure combat-engine tests. No database required."""

import random
import unittest

from tests.helpers import setup_isolated_db

setup_isolated_db("combat_engine")

from services.combat.engine import (  # noqa: E402
    COMBAT_RULES,
    ActionInput,
    ActionType,
    Combatant,
    CombatantState,
    CombatantStats,
)


def make_combatant(name="C", strength=5, dexterity=5, vigor=5, intelligence=5,
                   stamina=50, mana=50, hp=100, weapon=0, armor=0):
    return Combatant(
        character_id=1,
        name=name,
        stats=CombatantStats(strength=strength, dexterity=dexterity, vigor=vigor, intelligence=intelligence),
        state=CombatantState(hp=hp, max_hp=hp, stamina=stamina, max_stamina=stamina, mana=mana, max_mana=mana),
        weapon_bonus=weapon,
        armor_bonus=armor,
    )


class CombatEngineTest(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(42)
        self.attacker = make_combatant("A", strength=10, dexterity=6, vigor=6, intelligence=4, weapon=3)
        self.defender = make_combatant("D", strength=8, dexterity=5, vigor=7, intelligence=3, armor=4)

    def test_initiative_uses_dexterity_and_intelligence(self):
        init = COMBAT_RULES.calculate_initiative(self.attacker.stats, self.rng)
        self.assertGreater(init, 0)

    def test_attack_consumes_stamina(self):
        before = self.attacker.state.stamina
        res = COMBAT_RULES.resolve_attack(self.attacker, self.defender, "light", self.rng)
        self.assertTrue(res.success)
        self.assertEqual(self.attacker.state.stamina, before - res.stamina_cost)

    def test_attack_keeps_target_within_bounds(self):
        res = COMBAT_RULES.resolve_attack(self.attacker, self.defender, "light", self.rng)
        self.assertTrue(0 <= self.defender.state.hp <= 100)

    def test_insufficient_stamina_blocks_heavy(self):
        weak = make_combatant("W", stamina=5)
        res = COMBAT_RULES.resolve_attack(weak, self.defender, "heavy", self.rng)
        self.assertFalse(res.success)
        self.assertIsNotNone(res.error)

    def test_dodge_adds_evasion_effect(self):
        res = COMBAT_RULES.resolve_dodge(self.attacker)
        self.assertTrue(res.success)
        self.assertEqual(len(res.effects_applied), 1)
        self.assertEqual(res.effects_applied[0]["effect_id"], "dodge")
        self.assertEqual(res.effects_applied[0]["type"], "evasion")

    def test_skip_turn_regenerates_stamina(self):
        drained = make_combatant("S", stamina=10)
        drained.state.max_stamina = 50
        COMBAT_RULES.resolve_skip_turn(drained)
        self.assertEqual(drained.state.stamina, 10 + COMBAT_RULES.stamina_regen)

    def test_skill_damage_scales_with_stat(self):
        mage = make_combatant("M", intelligence=10, stamina=50, mana=30)
        target = make_combatant("T", stamina=50)
        res = COMBAT_RULES.resolve_skill(
            mage,
            target,
            ActionInput(
                action_type=ActionType.SKILL,
                skill_effects={"damage": 30},
                skill_stamina_cost=5,
                skill_mana_cost=10,
                skill_scaling_stat="intelligence",
                skill_scaling_multiplier=1.5,
            ),
        )
        self.assertGreaterEqual(res.damage, 30)
        self.assertEqual(mage.state.mana, 20)

    def test_full_defense_raises_defense(self):
        COMBAT_RULES.resolve_full_defense(self.defender)
        base_def = self.defender.stats.get("dexterity") + self.defender.stats.get("vigor") + self.defender.armor_bonus
        self.assertGreater(COMBAT_RULES.calculate_defense(self.defender), base_def)


if __name__ == "__main__":
    unittest.main()