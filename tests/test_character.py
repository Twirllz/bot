"""Centralized character combat-state mutation tests."""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("character")

from services.character_service import CHARACTER_SERVICE  # noqa: E402
from database.database import DB  # noqa: E402


class ModifyCombatStateTest(unittest.TestCase):
    def setUp(self):
        self.char = create_test_character("CharA", "Human", "Warrior")
        self.cid = self.char.id

    def fresh(self):
        return CHARACTER_SERVICE.get_character(self.cid)

    def test_damage_floors_at_zero_and_counts_death(self):
        ok, _ = CHARACTER_SERVICE.modify_combat_state(self.cid, hp_delta=-1000, reason="damage")
        self.assertTrue(ok)
        c = self.fresh()
        self.assertEqual(c.combat_state.hp, 0)
        self.assertTrue(c.combat_state.is_dead)
        self.assertEqual(c.combat_state.death_count, 1)

    def test_damage_does_not_double_count_death(self):
        CHARACTER_SERVICE.modify_combat_state(self.cid, hp_delta=-1000, reason="damage")
        CHARACTER_SERVICE.modify_combat_state(self.cid, hp_delta=-5, reason="damage")
        c = self.fresh()
        self.assertEqual(c.combat_state.death_count, 1)

    def test_heal_clamps_to_max_and_revives(self):
        CHARACTER_SERVICE.modify_combat_state(self.cid, hp_delta=-1000, reason="damage")
        ok, detail = CHARACTER_SERVICE.modify_combat_state(self.cid, hp_delta=50, reason="heal")
        self.assertTrue(ok)
        c = self.fresh()
        self.assertFalse(c.combat_state.is_dead)
        self.assertGreater(c.combat_state.hp, 0)

    def test_heal_above_max_is_clamped(self):
        ok, detail = CHARACTER_SERVICE.modify_combat_state(self.cid, hp_delta=99999, reason="boost")
        self.assertTrue(ok)
        c = self.fresh()
        self.assertEqual(c.combat_state.hp, c.combat_state.max_hp)
        self.assertEqual(detail["hp"], c.combat_state.max_hp - self.char.combat_state.hp)

    def test_multi_delta_applies_all(self):
        ok, detail = CHARACTER_SERVICE.modify_combat_state(
            self.cid, stamina_delta=-10, mana_delta=-5, reason="cost"
        )
        self.assertTrue(ok)
        c = self.fresh()
        self.assertEqual(c.combat_state.current_stamina, self.char.combat_state.current_stamina - 10)
        self.assertEqual(c.combat_state.current_mana, self.char.combat_state.current_mana - 5)

    def test_history_written_with_reason(self):
        CHARACTER_SERVICE.modify_combat_state(self.cid, hp_delta=-30, reason="test_hit")
        rows = DB.fetchall(
            "SELECT stat_name, old_value, new_value, change_reason FROM character_stat_history WHERE character_id = ?",
            (self.cid,),
        )
        hp_rows = [dict(r) for r in rows if r["stat_name"] == "hp"]
        self.assertGreaterEqual(len(hp_rows), 1)
        self.assertEqual(hp_rows[-1]["change_reason"], "test_hit")

    def test_damage_character_helper(self):
        self.assertTrue(CHARACTER_SERVICE.damage_character(self.cid, 40))
        c = self.fresh()
        self.assertEqual(c.combat_state.hp, self.char.combat_state.hp - 40)

    def test_heal_character_helper(self):
        CHARACTER_SERVICE.damage_character(self.cid, 40)
        self.assertTrue(CHARACTER_SERVICE.heal_character(self.cid, hp_amount=20))
        c = self.fresh()
        self.assertEqual(c.combat_state.hp, self.char.combat_state.hp - 20)


class RaceStatTest(unittest.TestCase):
    """Phase 3 / C2.1: race modifier must be applied exactly once.

    Stored DB stats are the pure base; get_stat_with_race_mod() adds the
    modifier on top (base 5 => Elf dexterity 7, total modifier applied once).
    """

    def test_elf_stored_base_ignores_race(self):
        elf = create_test_character("RaceElf", "Elf", "Warrior")
        row = DB.fetchone(
            "SELECT dexterity, mana, strength, vigor, luck FROM characters WHERE id = ?",
            (elf.id,),
        )
        self.assertEqual(row["dexterity"], 5)
        self.assertEqual(row["mana"], 5)
        self.assertEqual(row["strength"], 5)
        self.assertEqual(row["vigor"], 5)
        self.assertEqual(row["luck"], 5)

    def test_elf_effective_applies_modifier_once(self):
        elf = create_test_character("RaceElf2", "Elf", "Warrior")
        self.assertEqual(elf.get_stat_with_race_mod("dexterity"), 7)
        self.assertEqual(elf.get_stat_with_race_mod("mana"), 7)
        self.assertEqual(elf.get_stat_with_race_mod("strength"), 4)
        self.assertEqual(elf.get_stat_with_race_mod("luck"), 5)

    def test_effective_matches_stored_minus_nothing(self):
        """Effective stat == stored base + one race modifier."""
        elf = create_test_character("RaceElf3", "Elf", "Warrior")
        all_mods = elf.get_all_stats_with_mods()
        row = DB.fetchone("SELECT * FROM characters WHERE id = ?", (elf.id,))
        for stat, effective in all_mods.items():
            self.assertEqual(effective, row[stat] + (
                2 if stat == "dexterity" else
                2 if stat == "mana" else
                -1 if stat == "strength" else
                -1 if stat == "vigor" else
                1 if stat == "stamina" else
                1 if stat == "intelligence" else
                1 if stat == "faith" else 0
            ))


if __name__ == "__main__":
    unittest.main()