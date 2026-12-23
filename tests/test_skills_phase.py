"""Skills phase tests (Combat 2.0 harder, step 5).

Covers the config-driven skill catalog (single rule source, fingerprinted by
rules_signature) plus the two new engine effects: healing and cleansing.
"""

import unittest
from unittest import mock

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("skills_phase")

from config.game_config import GAME_RULES_VERSION, SKILL_ABILITIES, rules_signature  # noqa: E402
from database.database import DB  # noqa: E402
from services.combat.engine import (  # noqa: E402
    COMBAT_RULES, ActionInput, ActionType, Combatant, CombatantState, CombatantStats,
)
from services.combat_service import (  # noqa: E402
    COMBAT_SERVICE, CombatAction, CombatSessionType,
)
from services.skill_service import TargetType  # noqa: E402


def _combatant(name="Healer", character_id=1, strength=10, dexterity=6, vigor=6,
               intelligence=10, faith=20, hp=100, max_hp=None, stamina=100, mana=100,
               status_effects=None):
    if max_hp is None:
        max_hp = hp
    return Combatant(
        character_id=character_id,
        name=name,
        stats=CombatantStats(
            strength=strength, dexterity=dexterity, vigor=vigor,
            intelligence=intelligence, faith=faith,
        ),
        state=CombatantState(hp=hp, max_hp=max_hp, stamina=stamina, max_stamina=stamina, mana=mana, max_mana=mana),
        team_id=1,
        status_effects=[dict(e) for e in (status_effects or [])],
    )


def _heal_action(effects=None):
    return ActionInput(
        action_type=ActionType.SKILL,
        skill_id="heal",
        skill_effects=effects if effects is not None else {"heal": 80},
        skill_stamina_cost=15,
        skill_mana_cost=20,
        skill_scaling_stat="faith",
        skill_scaling_multiplier=2.0,
    )


class SkillCatalogTest(unittest.TestCase):
    def test_catalog_matches_seeded_skills(self):
        seeded = DB.fetchall("SELECT id FROM skills WHERE is_active = 1")
        self.assertEqual(
            sorted(r["id"] for r in seeded),
            sorted(s["id"] for s in SKILL_ABILITIES),
        )

    def test_catalog_is_fingerprinted(self):
        sig = rules_signature()
        self.assertTrue(sig.startswith("rules-v1"))
        self.assertGreaterEqual(len(SKILL_ABILITIES), 20)

    def test_catalog_ids_are_unique(self):
        ids = [s["id"] for s in SKILL_ABILITIES]
        self.assertEqual(len(ids), len(set(ids)))

    def test_all_catalog_target_types_are_valid_enum_values(self):
        valid = {t.value for t in TargetType}
        for s in SKILL_ABILITIES:
            self.assertIn(s["target_type"], valid, s["id"])

    def test_rules_version_is_nine(self):
        self.assertEqual(GAME_RULES_VERSION, 12)


class EngineHealTest(unittest.TestCase):
    def test_heal_restores_hp_within_max(self):
        cleric = _combatant(faith=20)
        cleric.state.hp = 30
        res = COMBAT_RULES.resolve_skill(cleric, cleric, _heal_action())
        self.assertTrue(res.success)
        self.assertEqual(res.healing, 120)  # 80 + 20*2
        self.assertEqual(cleric.state.hp, 100)

    def test_heal_is_capped_at_max_hp(self):
        cleric = _combatant(faith=20, hp=100)
        res = COMBAT_RULES.resolve_skill(cleric, cleric, _heal_action())
        self.assertEqual(res.healing, 120)
        self.assertEqual(cleric.state.hp, 100)

    def test_heal_on_ally_target(self):
        cleric = _combatant(character_id=1, faith=20)
        ally = _combatant(character_id=2, hp=80, max_hp=100)
        res = COMBAT_RULES.resolve_skill(
            cleric, ally,
            ActionInput(
                action_type=ActionType.SKILL,
                skill_id="heal",
                skill_effects={"heal": 5},
                skill_stamina_cost=15,
                skill_mana_cost=20,
                skill_scaling_stat=None,
                skill_scaling_multiplier=0,
            ),
        )
        self.assertTrue(res.success)
        self.assertEqual(res.healing, 5)
        self.assertEqual(ally.state.hp, 85)

    def test_heal_requires_stamina(self):
        cleric = _combatant(stamina=5)
        res = COMBAT_RULES.resolve_skill(cleric, cleric, _heal_action())
        self.assertFalse(res.success)


class EngineCleanseTest(unittest.TestCase):
    def test_cleanse_removes_dot_and_negative_stat_mod_keeps_buffs(self):
        pawn = _combatant(status_effects=[
            {"effect_id": "bleed", "type": "dot"},
            {"effect_id": "weaken", "type": "stat_mod", "stat_mods": {"strength": -4}},
            {"effect_id": "armor_up", "type": "defense", "defense_bonus": 15},
            {"effect_id": "power_up", "type": "stat_mod", "stat_mods": {"strength": 6}},
        ])
        res = COMBAT_RULES.resolve_skill(
            pawn, pawn,
            ActionInput(
                action_type=ActionType.SKILL,
                skill_id="cleanse",
                skill_effects={"cleanse": True, "remove_all_debuffs": True},
                skill_stamina_cost=20,
                skill_mana_cost=15,
                skill_scaling_stat=None,
                skill_scaling_multiplier=0,
            ),
        )
        self.assertTrue(res.success)
        self.assertCountEqual(res.cleansed_effects, ["bleed", "weaken"])
        remaining = [e["effect_id"] for e in pawn.status_effects]
        self.assertCountEqual(remaining, ["armor_up", "power_up"])

    def test_cleanse_keeps_shield_and_hot(self):
        pawn = _combatant(status_effects=[
            {"effect_id": "shield", "type": "shield", "block": 25},
            {"effect_id": "regenerate", "type": "hot"},
        ])
        COMBAT_RULES.resolve_skill(
            pawn, pawn,
            ActionInput(
                action_type=ActionType.SKILL,
                skill_id="cleanse",
                skill_effects={"cleanse": True},
                skill_stamina_cost=20,
                skill_mana_cost=15,
            ),
        )
        remaining = [e["effect_id"] for e in pawn.status_effects]
        self.assertCountEqual(remaining, ["shield", "regenerate"])


class ServiceSkillIntegrationTest(unittest.TestCase):
    """Heal/cleanse wired through a real session. Enemy acts first so the
    hero has something to heal by the time their turn comes."""

    def setUp(self):
        seed_users(300, 301, 302)
        self.hero = create_test_character("SkHero", "Human", "Healer")
        self.ally = create_test_character("SkAlly", "Human", "Warrior")
        self.enemy = create_test_character("SkEnemy", "Human", "Warrior")
        init = mock.patch.object(
            COMBAT_SERVICE, "_calculate_initiative",
            side_effect=lambda char: {
                self.hero.id: 998, self.ally.id: 1, self.enemy.id: 999,
            }.get(char.id, 500),
        )
        init.start()
        self.addCleanup(init.stop)
        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL, initiator_id=300,
            participants=[
                {"character_id": self.hero.id, "team_id": 1},
                {"character_id": self.ally.id, "team_id": 1},
                {"character_id": self.enemy.id, "team_id": 2},
            ],
        )
        self.assertTrue(COMBAT_SERVICE.start_session(self.sid, 300))

    def _participant(self, char_id):
        for p in COMBAT_SERVICE.get_participants(self.sid):
            if p.character_id == char_id:
                return p
        return None

    def _skill(self, char_id, skill_id, target_id=None):
        action = CombatAction(char_id, ActionType.SKILL, skill_id=skill_id, target_id=target_id)
        with mock.patch("services.combat.engine.random.randint", side_effect=lambda lo, hi: 1):
            return COMBAT_SERVICE.process_action(self.sid, char_id, action)

    def _attack(self, char_id, target_id, die=100):
        action = CombatAction(char_id, ActionType.LIGHT_ATTACK, target_id=target_id)
        with mock.patch("services.combat.engine.random.randint", side_effect=lambda lo, hi: die if hi >= 100 else hi):
            return COMBAT_SERVICE.process_action(self.sid, char_id, action)

    def _skip(self, char_id):
        cur = COMBAT_SERVICE.get_current_turn_participant(self.sid)
        if cur is None or cur.character_id != char_id:
            return None
        return COMBAT_SERVICE.process_action(
            self.sid, char_id, CombatAction(actor_id=char_id, action_type=ActionType.SKIP_TURN)
        )

    def _grant(self, char_id, skill_id):
        DB.execute(
            "INSERT OR IGNORE INTO character_skills (character_id, skill_id, current_cooldown, proficiency) VALUES (?, ?, 0, 0)",
            (char_id, skill_id),
        )

    def test_heal_enemy_is_rejected(self):
        self._grant(self.hero.id, "heal")
        self._skip(self.enemy.id)
        res = self._skill(self.hero.id, "heal", target_id=self.enemy.id)
        self.assertFalse(res["success"])
        self.assertIn("هم‌تیمی", res["error"])

    def test_heal_restores_ally_hp(self):
        self._grant(self.hero.id, "heal")
        ally_max = self._participant(self.ally.id).max_hp
        ally_before_attack = self._participant(self.ally.id).current_hp

        self._attack(self.enemy.id, self.ally.id)
        ally_after_attack = self._participant(self.ally.id).current_hp
        self.assertLess(ally_after_attack, ally_before_attack)

        res = self._skill(self.hero.id, "heal", target_id=self.ally.id)
        self.assertTrue(res["success"], res)
        self.assertGreater(res["healing"], 0)
        ally_after_heal = self._participant(self.ally.id).current_hp
        self.assertGreater(ally_after_heal, ally_after_attack)
        self.assertLessEqual(ally_after_heal, ally_max, "Heal must cap at target max HP")

    def test_heal_self_is_capped_at_max_hp(self):
        self._grant(self.hero.id, "heal")
        hp_max = self._participant(self.hero.id).max_hp
        before = self._participant(self.hero.id).current_hp
        self._skip(self.enemy.id)
        res = self._skill(self.hero.id, "heal", target_id=self.hero.id)
        self.assertTrue(res["success"], res)
        self.assertGreater(res["healing"], 0)
        after = self._participant(self.hero.id).current_hp
        self.assertGreaterEqual(after, before)
        self.assertLessEqual(after, hp_max, "Self-heal must never exceed max HP")

    def test_heal_then_removes_bleed_keeps_cooldown(self):
        self._grant(self.hero.id, "ravager")
        self._attack(self.enemy.id, self.ally.id)
        self._skill(self.hero.id, "ravager", target_id=self.enemy.id)
        self._skip(self.ally.id)

        # enemy is bleeding and now (cooldown permitting) cleanses itself
        self._grant(self.enemy.id, "cleanse")

        res = self._skill(self.enemy.id, "cleanse", target_id=self.enemy.id)
        self.assertTrue(res["success"], res)
        self.assertIn("bleed", res["cleansed_effects"])
        self.assertNotIn(
            "bleed",
            [e["effect_id"] for e in
             next(p for p in COMBAT_SERVICE.get_participants(self.sid)
                  if p.character_id == self.enemy.id).status_effects],
        )

        cooldown = DB.fetchone(
            "SELECT current_cooldown FROM character_skills WHERE character_id = ? AND skill_id = ?",
            (self.enemy.id, "cleanse"),
        )["current_cooldown"]
        self.assertEqual(cooldown, 3, "Cleanse cooldown must persist")


if __name__ == "__main__":
    unittest.main()
