"""Resistance phase tests (Combat 2.0 harder, step 3).

Covers percent-based damage resistance in the engine (including immunity and
negative weakness), the damage floor, per-type application on attack/magic/
skill resolution, preview math, and race-resistance wiring into live duels.
"""

import unittest
from unittest import mock

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("resistance_phase")

from config.game_config import GAME_RULES_VERSION  # noqa: E402
from services.combat.engine import (  # noqa: E402
    COMBAT_RULES, ActionInput, ActionType, Combatant, CombatantStats, CombatantState,
)


def _combatant(name="A", resistances=None):
    return Combatant(
        character_id=1,
        name=name,
        stats=CombatantStats(
            strength=10, dexterity=6, vigor=6, intelligence=10,
            stamina_stat=10, mana_stat=10, faith=5, luck=20,
        ),
        state=CombatantState(hp=200, max_hp=200, stamina=100, max_stamina=100, mana=100, max_mana=100),
        team_id=1,
        weapon_bonus=0,
        armor_bonus=0,
        resistances=dict(resistances or {}),
    )


class _FixedRng:
    """randint values: [attack_roll, damage_roll]."""
    def __init__(self, damage_roll: int = 1, attack: int = 100):
        self._values = [attack, damage_roll]
        self._i = 0

    def randint(self, lo, hi):
        v = self._values[self._i % len(self._values)]
        self._i += 1
        return v


class ResistanceMathTest(unittest.TestCase):
    def test_percent_reduction(self):
        self.assertEqual(COMBAT_RULES._apply_resistance(40, 50), 20)
        self.assertEqual(COMBAT_RULES._apply_resistance(40, 25), 30)

    def test_immunity_at_100(self):
        self.assertEqual(COMBAT_RULES._apply_resistance(100, 100), 0)
        self.assertEqual(COMBAT_RULES._apply_resistance(100, 150), 0)

    def test_negative_resistance_increases_damage(self):
        self.assertEqual(COMBAT_RULES._apply_resistance(100, -20), 120)

    def test_floor_still_applies_below_immunity(self):
        self.assertEqual(COMBAT_RULES._apply_resistance(2, 50), 1)
        self.assertEqual(COMBAT_RULES._apply_resistance(1, 90), 1)

    def test_resistance_zero_is_identity(self):
        self.assertEqual(COMBAT_RULES._apply_resistance(37, 0), 37)


class ResistanceResolutionTest(unittest.TestCase):
    def test_physical_attack_respected(self):
        base = _combatant("base", resistances={"physical": 0})
        tanky = _combatant("tanky", resistances={"physical": 50})
        rng_a = _FixedRng()
        rng_b = _FixedRng()
        hit_a = COMBAT_RULES.resolve_attack(_combatant(), base, "light", rng=rng_a)
        hit_b = COMBAT_RULES.resolve_attack(_combatant(), tanky, "light", rng=rng_b)
        self.assertGreater(hit_a.damage, 0)
        self.assertEqual(hit_b.damage, int(hit_a.damage * 0.5))
        self.assertEqual(hit_b.resistance_applied, 50)

    def test_magic_uses_magic_resistance(self):
        dummy = _combatant("plain")
        elf = _combatant("elf", resistances={"magic": 10})
        hit_plain = COMBAT_RULES.resolve_magic(_combatant(), dummy, rng=_FixedRng())
        hit_elf = COMBAT_RULES.resolve_magic(_combatant(), elf, rng=_FixedRng())
        self.assertEqual(hit_elf.damage, int(hit_plain.damage * 0.9))
        self.assertEqual(hit_elf.damage_type, "magic")

    def test_skill_uses_its_damage_type(self):
        dragon = _combatant("dragon", resistances={"fire": 100})
        res = COMBAT_RULES.resolve_skill(
            _combatant(),
            dragon,
            ActionInput(
                action_type=ActionType.SKILL,
                skill_effects={"damage": 30, "damage_type": "fire"},
                skill_stamina_cost=5,
                skill_mana_cost=10,
            ),
            rng=_FixedRng(),
        )
        self.assertEqual(res.damage_type, "fire")
        self.assertEqual(res.damage, 0, "Fire immunity must negate the skill")
        self.assertEqual(res.resistance_applied, 100)

    def test_preview_honors_resistance_and_immunity(self):
        blank = COMBAT_RULES.damage_preview(_combatant(), "light", resistances={"physical": 0})
        half = COMBAT_RULES.damage_preview(_combatant(), "light", resistances={"physical": 50})
        immune = COMBAT_RULES.damage_preview(_combatant(), "light", resistances={"physical": 100})
        self.assertEqual(half["max_damage"], int(blank["max_damage"] * 0.5))
        self.assertEqual(immune["min_damage"], 0)
        self.assertEqual(immune["max_damage"], 0)

    def test_miss_reports_zero_resistance(self):
        class _MissRng:
            def randint(self, lo, hi):
                return 1

        res = COMBAT_RULES.resolve_attack(_combatant(), _combatant(), "light", rng=_MissRng())
        self.assertEqual(res.result.value, "miss")
        self.assertEqual(res.damage, 0)
        self.assertEqual(res.resistance_applied, 0)


class RaceResistanceWiringTest(unittest.TestCase):
    """Race resistances from RACE_ATTRIBUTES must reach the engine in a duel."""

    @staticmethod
    def _run_magic_duel(target):
        from services.combat_service import COMBAT_SERVICE, CombatSessionType, CombatAction, ActionType
        from services.character_service import CHARACTER_SERVICE

        mage = create_test_character("MageX", "Human", "Thinker")
        init = mock.patch.object(
            COMBAT_SERVICE, "_calculate_initiative",
            side_effect=lambda char: 999 if char.id == mage.id else 1,
        )
        init.start()
        try:
            sid = COMBAT_SERVICE.create_session(
                CombatSessionType.DUEL, initiator_id=mage.telegram_id,
                participants=[
                    {"character_id": mage.id, "team_id": 1},
                    {"character_id": target.id, "team_id": 2},
                ],
            )
            COMBAT_SERVICE.start_session(sid, mage.telegram_id)

            def _fake_randint(lo, hi):
                return 100 if hi >= 100 else 1

            with mock.patch("services.combat.engine.random.randint", side_effect=_fake_randint):
                res = COMBAT_SERVICE.process_action(
                    sid, mage.id,
                    CombatAction(actor_id=mage.id, action_type=ActionType.MAGIC,
                                 target_id=target.id),
                )
            self_true = res.get("success")
            participants = COMBAT_SERVICE.get_participants(sid)
        finally:
            init.stop()

        target_row = next(p for p in participants if p.character_id == target.id)
        return self_true, target_row.current_hp, res

    def test_elf_takes_less_magic_damage_than_human(self):
        seed_users(100, 101)
        human_target = create_test_character("ResHuman", "Human", "Warrior")
        elf_target = create_test_character("ResElf", "Elf", "Warrior")

        ok_h, hp_h, res_h = self._run_magic_duel(human_target)
        ok_e, hp_e, res_e = self._run_magic_duel(elf_target)
        self.assertTrue(ok_h)
        self.assertTrue(ok_e)
        self.assertEqual(res_h.get("damage_type"), "magic")
        self.assertEqual(res_e.get("resistance_applied"), 10, "Elf has 10% magic resistance")
        self.assertEqual(res_h.get("resistance_applied"), 0)
        self.assertGreater(hp_e, hp_h, "Elf must lose less HP to the same magic attack")


class RulesVersionResistanceTest(unittest.TestCase):
    def test_rules_version_is_eight(self):
        self.assertEqual(GAME_RULES_VERSION, 12)


if __name__ == "__main__":
    unittest.main()
