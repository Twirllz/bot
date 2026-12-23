"""Damage phase tests (Combat 2.0 harder, step 2).

Covers config-driven damage equations, dice variance, defense reduction, the
damage floor, crit multiplication, magic bypassing physical defense, the
weapon-bonus contribution, resolve() breakdown fields, `damage_preview` and the
service-level preview endpoint.
"""

import random
import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("damage_phase")

from config.game_config import GAME_RULES_VERSION  # noqa: E402
from services.combat.engine import (  # noqa: E402
    COMBAT_RULES, ActionInput, ActionType, Combatant, CombatantStats, CombatantState,
)


def _combatant(strength=10, intelligence=10, weapon=0, armor=0, name="A"):
    return Combatant(
        character_id=1,
        name=name,
        stats=CombatantStats(
            strength=strength, dexterity=6, vigor=6, intelligence=intelligence,
            stamina_stat=10, mana_stat=10, faith=5, luck=20,
        ),
        state=CombatantState(hp=200, max_hp=200, stamina=100, max_stamina=100, mana=100, max_mana=100),
        team_id=1,
        weapon_bonus=weapon,
        armor_bonus=armor,
    )


class _FixedRng:
    """Sequential randint values: first call is the attack roll, the rest are
    damage dice. `attack` controls whether the swing lands."""
    def __init__(self, damage_roll: int, attack: int = 100):
        self._values = [attack, damage_roll]
        self._i = 0

    def randint(self, lo, hi):
        v = self._values[self._i % len(self._values)]
        self._i += 1
        return v


class DamageEquationTest(unittest.TestCase):
    def test_light_damage_within_preview_range(self):
        attacker = _combatant(strength=10, weapon=5)
        defender = _combatant(armor=4)
        for _ in range(50):
            attacker.state.stamina = 100
            res = COMBAT_RULES.resolve_attack(attacker, defender, "light", rng=random.Random())
            if res.success and res.result in (res.result.HIT, res.result.CRITICAL):
                self.assertGreaterEqual(res.damage, res.min_damage)
                self.assertLessEqual(res.damage, res.max_damage)
                self.assertGreaterEqual(res.damage, 1)

    def test_min_and_max_dice_hit_bounds(self):
        attacker = _combatant(strength=10, weapon=0)
        eq = COMBAT_RULES.damage_equations["light"]
        res_min = COMBAT_RULES.resolve_attack(attacker, _combatant(), "light", rng=_FixedRng(damage_roll=1))
        res_max = COMBAT_RULES.resolve_attack(attacker, _combatant(), "light", rng=_FixedRng(damage_roll=eq.dice))
        self.assertEqual(res_min.damage, res_min.min_damage)
        self.assertEqual(res_max.damage, res_max.max_damage)

    def test_heavy_scales_more_with_strength(self):
        light = COMBAT_RULES.damage_preview(_combatant(strength=20), "light")
        heavy = COMBAT_RULES.damage_preview(_combatant(strength=20), "heavy")
        self.assertGreater(heavy["min_damage"], light["max_damage"], "Heavy must outdamage light")

    def test_defense_reduction_uses_config_divisor(self):
        attacker = _combatant(strength=10)
        no_def = COMBAT_RULES.damage_preview(attacker, "light", defense=0)
        high_def = COMBAT_RULES.damage_preview(attacker, "light", defense=10)
        div = COMBAT_RULES.defense_reduction_divisor
        self.assertEqual(high_def["max_damage"], no_def["max_damage"] - 10 // div)
        self.assertEqual(high_def["min_damage"], no_def["min_damage"] - 10 // div)

    def test_damage_floor_kicks_in(self):
        attacker = _combatant(strength=1)
        preview = COMBAT_RULES.damage_preview(attacker, "light", defense=999)
        self.assertEqual(preview["min_damage"], COMBAT_RULES.damage_minimum)
        self.assertEqual(preview["max_damage"], COMBAT_RULES.damage_minimum)

    def test_critical_multiplies(self):
        crit = COMBAT_RULES.damage_preview(_combatant(strength=10), "light", is_critical=True)
        norm = COMBAT_RULES.damage_preview(_combatant(strength=10), "light")
        self.assertEqual(crit["min_damage"], int(norm["min_damage"] * COMBAT_RULES.critical_multiplier))
        self.assertEqual(crit["max_damage"], int(norm["max_damage"] * COMBAT_RULES.critical_multiplier))

    def test_magic_damage_bypasses_physical_defense(self):
        attacker = _combatant(intelligence=10)
        low = COMBAT_RULES.resolve_magic(attacker, _combatant(armor=0), rng=_FixedRng(damage_roll=6))
        attacker2 = _combatant(intelligence=10)
        high = COMBAT_RULES.resolve_magic(attacker2, _combatant(armor=40), rng=_FixedRng(damage_roll=6))
        self.assertEqual(low.damage, high.damage, "Magic must not be reduced by physical defense")
        self.assertEqual(COMBAT_RULES.magic_damage_base,
                         COMBAT_RULES.damage_equations["magic"].base)

    def test_skill_damage_includes_dice(self):
        mage = _combatant(intelligence=10)
        target = _combatant()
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
            rng=_FixedRng(damage_roll=4, attack=4),
        )
        self.assertGreaterEqual(res.damage, 30)
        self.assertGreaterEqual(res.damage, res.min_damage)
        self.assertLessEqual(res.damage, res.max_damage)

    def test_resolve_attack_reports_breakdown(self):
        res = COMBAT_RULES.resolve_attack(_combatant(), _combatant(), "light", rng=_FixedRng(damage_roll=1))
        self.assertEqual(res.damage_roll, 1)
        self.assertGreater(res.base_damage, 0)
        self.assertGreaterEqual(res.max_damage, res.min_damage)
        self.assertIsInstance(res.is_critical, bool)
        self.assertEqual(res.damage_reduction, res.target_defense // COMBAT_RULES.defense_reduction_divisor)


class RulesVersionDamageTest(unittest.TestCase):
    def test_rules_version_is_eight(self):
        self.assertEqual(GAME_RULES_VERSION, 12)


class ServiceDamagePreviewTest(unittest.TestCase):
    def setUp(self):
        seed_users(1)
        from services.character_service import CHARACTER_SERVICE
        from services.inventory_service import INVENTORY_SERVICE
        self.char = create_test_character("DmgHero", "Human", "Warrior")
        CHARACTER_SERVICE.modify_combat_state(self.char.id, hp_delta=-20, reason="setup")
        INVENTORY_SERVICE.add_item(self.char.id, "iron_sword", 1)
        inv = {i.item_id: i for i in INVENTORY_SERVICE.get_inventory(self.char.id)}
        INVENTORY_SERVICE.equip_item(self.char.id, inv["iron_sword"].id)

    def test_preview_for_light_and_heavy(self):
        from services.combat_service import COMBAT_SERVICE
        light = COMBAT_SERVICE.get_attack_damage_preview(self.char.id, "light")
        heavy = COMBAT_SERVICE.get_attack_damage_preview(self.char.id, "heavy")
        self.assertIsNotNone(light)
        self.assertGreaterEqual(light["max_damage"], light["min_damage"])
        self.assertGreater(heavy["min_damage"], light["min_damage"])
        self.assertGreaterEqual(light["min_damage"], 1)


if __name__ == "__main__":
    unittest.main()
