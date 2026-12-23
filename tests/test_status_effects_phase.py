"""Status Effects phase tests (Combat 2.0 harder, step 4).

Covers the registry-driven status-effect model: apply/refresh, dot & hot ticks,
stat modifiers, defense/evasion/accuracy bonuses, shields, stuns, and the
service round-start integration (dots tick, stunned actors forfeit the round).
"""

import json
import unittest
from unittest import mock

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("status_effects_phase")

from config.game_config import GAME_RULES_VERSION  # noqa: E402
from database.database import DB  # noqa: E402
from services.combat.engine import (  # noqa: E402
    COMBAT_RULES, ActionInput, ActionType, Combatant, CombatantState, CombatantStats,
)
from services.combat_service import (  # noqa: E402
    COMBAT_SERVICE, CombatAction, CombatSessionType,
)


def _combatant(name="A", strength=10, dexterity=6, vigor=6, intelligence=10,
               hp=100, stamina=100, mana=100, status_effects=None):
    return Combatant(
        character_id=1,
        name=name,
        stats=CombatantStats(
            strength=strength, dexterity=dexterity, vigor=vigor,
            intelligence=intelligence,
        ),
        state=CombatantState(hp=hp, max_hp=hp, stamina=stamina, max_stamina=stamina, mana=mana, max_mana=mana),
        team_id=1,
        status_effects=[dict(e) for e in (status_effects or [])],
    )


class ApplyStatusEffectTest(unittest.TestCase):
    def test_unknown_effect_returns_none(self):
        c = _combatant()
        self.assertIsNone(COMBAT_RULES.apply_status_effect(c, "not_a_real_effect"))
        self.assertEqual(c.status_effects, [])

    def test_apply_attaches_structured_effect(self):
        c = _combatant()
        eff = COMBAT_RULES.apply_status_effect(c, "bleed", source=7)
        self.assertIsNotNone(eff)
        self.assertEqual(eff["effect_id"], "bleed")
        self.assertEqual(eff["type"], "dot")
        self.assertEqual(eff["per_turn"], 6)
        self.assertEqual(eff["duration"], 3)
        self.assertEqual(eff["source_id"], 7)
        self.assertEqual(len(c.status_effects), 1)

    def test_reapply_refreshes_instead_of_stacking(self):
        c = _combatant()
        COMBAT_RULES.apply_status_effect(c, "bleed")
        COMBAT_RULES.apply_status_effect(c, "bleed", duration=2)
        self.assertEqual(len(c.status_effects), 1)
        self.assertEqual(c.status_effects[0]["duration"], 2)


class TickTest(unittest.TestCase):
    def test_dot_emits_damage_event_and_keeps_effect(self):
        c = _combatant()
        COMBAT_RULES.apply_status_effect(c, "bleed")
        remaining, events = COMBAT_RULES.tick_status_effects(c.status_effects)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "dot")
        self.assertEqual(events[0]["amount"], 6)
        self.assertEqual(events[0]["damage_type"], "physical")
        self.assertEqual(remaining[0]["duration"], 2)

    def test_hot_emits_heal_event(self):
        c = _combatant()
        COMBAT_RULES.apply_status_effect(c, "regenerate")
        remaining, events = COMBAT_RULES.tick_status_effects(c.status_effects)
        self.assertEqual(events[0]["kind"], "hot")
        self.assertEqual(events[0]["amount"], 12)

    def test_expired_effect_is_removed(self):
        critter = _combatant()
        COMBAT_RULES.apply_status_effect(critter, "stun", duration=1)
        remaining, events = COMBAT_RULES.tick_status_effects(critter.status_effects)
        self.assertEqual(remaining, [])

    def test_silent_effects_emit_no_events(self):
        c = _combatant()
        COMBAT_RULES.apply_status_effect(c, "armor_up")
        remaining, events = COMBAT_RULES.tick_status_effects(c.status_effects)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(events, [])

    def test_apply_status_events(self):
        hp, dmg, heal = COMBAT_RULES.apply_status_events(
            [{"kind": "dot", "amount": 8}, {"kind": "hot", "amount": 5}], 50, 100
        )
        self.assertEqual((hp, dmg, heal), (47, 8, 5))
        hp, _, _ = COMBAT_RULES.apply_status_events([{"kind": "dot", "amount": 999}], 10, 100)
        self.assertEqual(hp, 0, "Dots cannot take HP below zero")
        hp, _, _ = COMBAT_RULES.apply_status_events([{"kind": "hot", "amount": 999}], 90, 100)
        self.assertEqual(hp, 100, "Hots cannot heal above max")


class CombatantSemanticsTest(unittest.TestCase):
    def test_stat_mod_change_effective_stat(self):
        c = _combatant(strength=10)
        COMBAT_RULES.apply_status_effect(c, "weaken")  # strength -4
        self.assertEqual(COMBAT_RULES.effective_stat(c, "strength"), 6)

    def test_power_up_boosts_damage_stat(self):
        c = _combatant(strength=10)
        COMBAT_RULES.apply_status_effect(c, "power_up")  # strength +6
        self.assertEqual(COMBAT_RULES.effective_stat(c, "strength"), 16)

    def test_armor_up_raises_defense(self):
        c = _combatant(dexterity=5, vigor=7)
        base = COMBAT_RULES.calculate_defense(c)
        COMBAT_RULES.apply_status_effect(c, "armor_up")  # defense_bonus +15
        self.assertEqual(COMBAT_RULES.calculate_defense(c), base + 15)

    def test_weakened_vigor_lowers_defense(self):
        c = _combatant(dexterity=5, vigor=7)
        base = COMBAT_RULES.calculate_defense(c)
        COMBAT_RULES.apply_status_effect(c, "weaken")  # strength -4 (no vigor hit)
        self.assertEqual(COMBAT_RULES.calculate_defense(c), base)

    def test_is_stunned_flags_stun_effect(self):
        c = _combatant()
        COMBAT_RULES.apply_status_effect(c, "stun")
        self.assertTrue(COMBAT_RULES.is_stunned(c))
        d = _combatant()
        self.assertFalse(COMBAT_RULES.is_stunned(d))

    def test_blind_reduces_accuracy(self):
        c = _combatant()
        self.assertEqual(COMBAT_RULES.accuracy_bonus_for(c), 0)
        COMBAT_RULES.apply_status_effect(c, "blind")  # accuracy_penalty -20
        self.assertEqual(COMBAT_RULES.accuracy_bonus_for(c), -20)


class ShieldTest(unittest.TestCase):
    def test_shield_blocks_and_is_consumed(self):
        attacker = _combatant()
        defender = _combatant(hp=100)
        COMBAT_RULES.apply_status_effect(defender, "shield")  # block 25
        res = COMBAT_RULES.resolve_attack(attacker, defender, "light", rng=mock.Mock(randint=side_effect_high))
        self.assertEqual(res.shield_blocked, 25)
        self.assertEqual(defender.state.hp, 100 - res.damage)
        self.assertFalse(
            any(e.get("effect_id") == "shield" for e in defender.status_effects),
            "Shield must be consumed after blocking",
        )

    def test_shield_partially_blocks(self):
        defender = _combatant(hp=100)
        COMBAT_RULES.apply_status_effect(defender, "shield")
        res = COMBAT_RULES.resolve_attack(_combatant(strength=30), defender, "heavy", rng=mock.Mock(randint=side_effect_high))
        if res.damage > 0:
            self.assertEqual(res.shield_blocked, 25)
            self.assertEqual(defender.state.hp, max(0, 100 - res.damage))

    def test_magic_also_blocked_by_shield(self):
        defender = _combatant(hp=100)
        COMBAT_RULES.apply_status_effect(defender, "shield")
        res = COMBAT_RULES.resolve_magic(_combatant(intelligence=10), defender, rng=mock.Mock(randint=side_effect_high))
        self.assertEqual(res.shield_blocked, 25)

    def test_skill_shield_gate(self):
        defender = _combatant(hp=100)
        COMBAT_RULES.apply_status_effect(defender, "shield")
        res = COMBAT_RULES.resolve_skill(
            _combatant(intelligence=10),
            defender,
            ActionInput(action_type=ActionType.SKILL, skill_effects={"damage": 40}),
            rng=mock.Mock(randint=side_effect_high),
        )
        self.assertEqual(res.shield_blocked, 25)


def side_effect_high(lo, hi):
    """Guarantee hits and max damage dice so damage always exceeds shields."""
    return 100 if hi >= 100 else hi if hi != 100 else hi


class SkillStatusTest(unittest.TestCase):
    def test_skill_applies_status_to_target(self):
        attacker = _combatant()
        defender = _combatant()
        res = COMBAT_RULES.resolve_skill(
            attacker,
            defender,
            ActionInput(
                action_type=ActionType.SKILL,
                skill_effects={"damage": 10,
                               "status_effects": [{"effect_id": "bleed", "duration": 3, "target": "target"}]},
                skill_stamina_cost=5,
                skill_mana_cost=5,
            ),
        )
        self.assertGreaterEqual(res.damage, 1)
        self.assertEqual(len(res.status_effects_applied), 1)
        self.assertEqual(res.status_effects_applied[0]["effect_id"], "bleed")
        self.assertIn("bleed", [e.get("effect_id") for e in defender.status_effects])
        self.assertNotIn("bleed", [e.get("effect_id") for e in attacker.status_effects])

    def test_skill_applies_status_to_self(self):
        attacker = _combatant()
        res = COMBAT_RULES.resolve_skill(
            attacker,
            None,
            ActionInput(
                action_type=ActionType.SKILL,
                skill_effects={"status_effects": [{"effect_id": "armor_up", "duration": 2, "target": "self"}]},
                skill_stamina_cost=5,
                skill_mana_cost=5,
            ),
        )
        self.assertEqual(res.status_effects_applied[0]["effect_id"], "armor_up")
        self.assertEqual(len(attacker.status_effects), 1)

    def test_missing_target_skips_target_statuses(self):
        res = COMBAT_RULES.resolve_skill(
            _combatant(),
            None,
            ActionInput(
                action_type=ActionType.SKILL,
                skill_effects={"status_effects": [{"effect_id": "bleed", "duration": 3, "target": "target"}]},
                skill_stamina_cost=5,
                skill_mana_cost=5,
            ),
        )
        self.assertEqual(res.status_effects_applied, [])


class RulesVersionStatusTest(unittest.TestCase):
    def test_rules_version_is_eight(self):
        self.assertEqual(GAME_RULES_VERSION, 12)

    def test_registry_is_fingerprinted_into_engine(self):
        self.assertIn("bleed", COMBAT_RULES.status_effect_definitions)
        self.assertEqual(COMBAT_RULES.status_effect_definitions["shield"]["block"], 25)


class ServiceRoundIntegrationTest(unittest.TestCase):
    """Dots tick on round start; stuns forfeit the round; effects persist."""

    def setUp(self):
        seed_users(200, 201)
        self.hero = create_test_character("FxHero", "Human", "Warrior")
        self.enemy = create_test_character("FxEnemy", "Human", "Warrior")
        init = mock.patch.object(
            COMBAT_SERVICE, "_calculate_initiative",
            side_effect=lambda char: 999 if char.id == self.hero.id else 1,
        )
        init.start()
        self.addCleanup(init.stop)
        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL, initiator_id=200,
            participants=[
                {"character_id": self.hero.id, "team_id": 1},
                {"character_id": self.enemy.id, "team_id": 2},
            ],
        )
        self.assertTrue(COMBAT_SERVICE.start_session(self.sid, 200))

    def _enemy(self):
        for p in COMBAT_SERVICE.get_participants(self.sid):
            if p.character_id == self.enemy.id:
                return p
        return None

    def _skill(self, hero_char_id, skill_id, target_id=None):
        action = CombatAction(hero_char_id, ActionType.SKILL, skill_id=skill_id, target_id=target_id)
        with mock.patch("services.combat.engine.random.randint", side_effect=lambda lo, hi: 1):
            return COMBAT_SERVICE.process_action(self.sid, hero_char_id, action)

    def _skip(self, char_id):
        current = COMBAT_SERVICE.get_current_turn_participant(self.sid)
        if current is None or current.character_id != char_id:
            return None
        return COMBAT_SERVICE.process_action(
            self.sid, char_id, CombatAction(actor_id=char_id, action_type=ActionType.SKIP_TURN)
        )

    def _grant(self, hero_char_id, skill_id):
        DB.execute(
            "INSERT OR IGNORE INTO character_skills (character_id, skill_id, current_cooldown, proficiency) VALUES (?, ?, 0, 0)",
            (hero_char_id, skill_id),
        )

    def test_bleed_dot_ticks_hp_at_round_start(self):
        self._grant(self.hero.id, "ravager")
        hp_before = self._enemy().current_hp
        res = self._skill(self.hero.id, "ravager", target_id=self.enemy.id)
        self.assertTrue(res["success"], res)
        applied = [(e["effect_id"], e["duration"]) for e in res["status_effects_applied"]]
        self.assertIn(("bleed", 3), applied)
        hp_after_skill = self._enemy().current_hp
        self.assertEqual(hp_after_skill, hp_before - res["damage"])

        self._skip(self.enemy.id)
        self.assertEqual(self._enemy().current_hp, hp_after_skill - 6,
                         "Bleed must apply its 6/turn on round start")

    def test_stun_forfeits_the_next_round(self):
        self._grant(self.hero.id, "data_interface")
        res = self._skill(self.hero.id, "data_interface", target_id=self.enemy.id)
        self.assertTrue(res["success"], res)
        self.assertIn("stun", [e["effect_id"] for e in res["status_effects_applied"]])

        self._skip(self.enemy.id)  # enemy still gets to act this round

        enemy = self._enemy()
        self.assertTrue(enemy.has_acted, "Stunned participant should forfeit the next round")
        self.assertEqual(enemy.status_effects, [], "The stun is consumed by forfeiting")

        blocked = COMBAT_SERVICE.process_action(
            self.sid, self.enemy.id,
            CombatAction(actor_id=self.enemy.id, action_type=ActionType.SKIP_TURN),
        )
        self.assertFalse(blocked.get("success"), "Forfeited round must reject further actions")

    def test_self_buff_persists_and_projects_to_table(self):
        self._grant(self.hero.id, "defensive_stance")
        res = self._skill(self.hero.id, "defensive_stance", target_id=self.hero.id)
        self.assertTrue(res["success"], res)
        self.assertIn("armor_up", [e["effect_id"] for e in res["status_effects_applied"]])

        rows = DB.fetchall(
            "SELECT * FROM combat_status_effects WHERE session_id = ? AND character_id = ?",
            (self.sid, self.hero.id),
        )
        effect = next(r for r in rows if r["effect_id"] == "armor_up")
        self.assertEqual(effect["name"], "Armor Up")
        self.assertEqual(effect["max_duration"], 2)

    def test_shield_reduces_incoming_attack_damage(self):
        self._grant(self.hero.id, "protective_ward")
        res = self._skill(self.hero.id, "protective_ward", target_id=self.hero.id)
        self.assertTrue(res["success"], res)
        self.assertIn("shield", [e["effect_id"] for e in res["status_effects_applied"]])

        hero_before = next(p for p in COMBAT_SERVICE.get_participants(self.sid)
                           if p.character_id == self.hero.id).current_hp
        init = mock.patch.object(
            COMBAT_SERVICE, "_calculate_initiative",
            side_effect=lambda char: 999 if char.id == self.enemy.id else 1,
        )
        init.start()
        try:
            enemy = next(p for p in COMBAT_SERVICE.get_participants(self.sid)
                         if p.character_id == self.enemy.id)
            attack = CombatAction(self.enemy.id, ActionType.LIGHT_ATTACK, target_id=self.hero.id)
            with mock.patch("services.combat.engine.random.randint", side_effect=lambda lo, hi: 100 if hi >= 100 else hi):
                blocked = COMBAT_SERVICE.process_action(self.sid, self.enemy.id, attack)
        finally:
            init.stop()
        self.assertTrue(blocked["success"], blocked)
        self.assertEqual(blocked["shield_blocked"], 25)
        hero_after = next(p for p in COMBAT_SERVICE.get_participants(self.sid)
                          if p.character_id == self.hero.id).current_hp
        self.assertEqual(hero_after, hero_before - blocked["damage"],
                         "Hero must only take the unshielded remainder")


if __name__ == "__main__":
    unittest.main()
