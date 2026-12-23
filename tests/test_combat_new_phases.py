"""Tests for the Combat 2.0 new phases: engine passives (dodge/reflect),
invulnerable, mana_to_hp conversion, AoE skills, Combat Rewards idempotency
and the NPC/PVE battle loop (auto-resolved NPC turns + summoned turrets)."""

import json
import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("combat_new_phases")

from config.game_config import NPC_TEMPLATES  # noqa: E402
from database.database import DB  # noqa: E402
from services.combat.engine import (  # noqa: E402
    CombatRules, Combatant, CombatantStats, CombatantState,
    ActionInput, ActionType as EngineActionType, ActionResult,
)
from services.combat_service import (  # noqa: E402
    COMBAT_SERVICE, CombatSessionType, CombatAction, ActionType,
)
from services.economy_service import ECONOMY_SERVICE  # noqa: E402
from services.character_service import CHARACTER_SERVICE  # noqa: E402

PLAYER_TID = 30001
PVE_TID = 30002
SUMMON_TID = 30003
REFLECT_TID = 30004
NPC_RESPAWN_TID = 30005
SUMMON_LIFE_TID = 30006
REFLECT_DEATH_TID = 30007


def _stats(**over):
    base = dict(strength=5, dexterity=5, vigor=5, intelligence=5,
                stamina_stat=20, mana_stat=20, faith=5, luck=5)
    base.update(over)
    return CombatantStats(**base)


def _combatant(cid, name, hp=200, max_hp=200, mana=100, **stats):
    return Combatant(
        character_id=cid, name=name,
        stats=_stats(**stats),
        state=CombatantState(
            hp=hp, max_hp=max_hp,
            stamina=100, max_stamina=100, mana=mana, max_mana=200,
        ),
    )


def _boost(char_id, **fields):
    sets = ", ".join(f"{k} = ?" for k in fields)
    DB.execute(
        f"UPDATE characters SET {sets} WHERE id = ?",
        (*fields.values(), char_id),
    )


def _boost_stats(char_id, **stats):
    """Combat capacity is derived from the stat columns (hp=vigor, stamina,
    mana), so raw hp/max_* columns do not survive a `get_character` reload.
    Setting hp astronomically high makes the reload clamp current hp to the
    newly derived maximum (recalc only clamps down)."""
    _boost(char_id, **stats, hp=10_000_000)


class EngineNewPhasesTest(unittest.TestCase):
    """Pure-engine regression tests for the new combat semantics."""

    def test_dodge_chance_passive_adds_defense(self):
        rules = CombatRules()
        defender = _combatant(2, "gem", dexterity=10, vigor=10)
        defender.armor_bonus = 2
        self.assertEqual(rules.calculate_defense(defender), 22)
        defender.passive_effects["dodge_chance"] = 15
        self.assertEqual(rules.calculate_defense(defender), 37)

    def test_reflect_damage_hits_attacker(self):
        rules = CombatRules()
        attacker = _combatant(1, "hero", strength=25, dexterity=30)
        defender = _combatant(2, "crystal", hp=1000, max_hp=1000,
                              dexterity=0, vigor=0)
        defender.passive_effects["reflect_damage"] = 0.5
        hp_before = attacker.state.hp
        res = rules.resolve_attack(attacker, defender, "light")
        self.assertTrue(res.success)
        self.assertGreater(res.damage, 0)
        self.assertGreater(res.reflect_damage, 0)
        self.assertEqual(defender.state.hp, defender.state.max_hp - res.damage)
        self.assertEqual(attacker.state.hp, hp_before - res.reflect_damage)

    def test_invulnerable_blocks_damage(self):
        rules = CombatRules()
        attacker = _combatant(1, "hero", strength=25, dexterity=30)
        defender = _combatant(2, "ghost", dexterity=0, vigor=0)
        defender.status_effects = [
            {"effect_id": "invulnerable", "type": "invulnerable", "duration": 1}
        ]
        hp_before = defender.state.hp
        res = rules.resolve_attack(attacker, defender, "light")
        self.assertTrue(res.success)
        self.assertEqual(res.damage, 0)
        self.assertEqual(res.result, ActionResult.BLOCKED)
        self.assertTrue(res.invulnerable_blocked)
        self.assertEqual(defender.state.hp, hp_before)

    def test_mana_to_hp_converts_mana_in_heal(self):
        rules = CombatRules()
        caster = _combatant(1, "sage", max_hp=500, mana=60, intelligence=5)
        caster.state.hp = 100
        res = rules.resolve_skill(caster, None, ActionInput(
            action_type=EngineActionType.SKILL,
            skill_id="mind_over_matter",
            skill_effects={"heal": 100, "mana_to_hp": 3},
        ))
        self.assertTrue(res.success)
        # base 100 + (60 // 3) mana conversion, capped at max_hp.
        self.assertEqual(caster.state.hp, 220)
        self.assertEqual(caster.state.mana, 0)

    def test_skill_invulnerable_blocks_like_attack(self):
        """Skills must report invulnerable the same way attack/magic do:
        damage 0, result BLOCKED, invulnerable_blocked True."""
        rules = CombatRules()
        caster = _combatant(1, "mage", intelligence=30, mana=200)
        defender = _combatant(2, "ghost", dexterity=0, vigor=0)
        defender.status_effects = [
            {"effect_id": "invulnerable", "type": "invulnerable", "duration": 1}
        ]
        hp_before = defender.state.hp
        res = rules.resolve_skill(caster, defender, ActionInput(
            action_type=EngineActionType.SKILL,
            skill_id="bolt",
            skill_effects={"damage": 60, "damage_type": "magic"},
            skill_mana_cost=10,
        ))
        self.assertTrue(res.success)
        self.assertEqual(res.damage, 0)
        self.assertEqual(res.result, ActionResult.BLOCKED)
        self.assertTrue(res.invulnerable_blocked)
        self.assertEqual(defender.state.hp, hp_before)

    def test_skill_reflect_damages_caster(self):
        """Crystal-skin reflection must hit the caster for skills too."""
        rules = CombatRules()
        caster = _combatant(1, "caster", intelligence=30, mana=200,
                            strength=0, dexterity=0)
        defender = _combatant(2, "crystal", hp=1000, max_hp=1000,
                              dexterity=0, vigor=0)
        defender.passive_effects["reflect_damage"] = 0.5
        hp_before = caster.state.hp
        res = rules.resolve_skill(caster, defender, ActionInput(
            action_type=EngineActionType.SKILL,
            skill_id="bolt",
            skill_effects={"damage": 60, "damage_type": "magic"},
            skill_mana_cost=10,
        ))
        self.assertTrue(res.success)
        self.assertGreater(res.damage, 0)
        self.assertGreater(res.reflect_damage, 0)
        self.assertEqual(caster.state.hp, hp_before - res.reflect_damage)


class CombatRewardsTest(unittest.TestCase):
    """Step 6: XP + XEL on victory; double pay-out is impossible."""

    def setUp(self):
        seed_users(PLAYER_TID)
        self.hero = CHARACTER_SERVICE.create_character(
            PLAYER_TID, "Auryn", _race("Human"), _spec("Warrior"),
        )
        _boost(self.hero.id, strength=80, stamina=100, max_stamina=100,
               hp=500, max_hp=500)
        self.goon = create_test_character("Goon")
        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=PLAYER_TID,
            participants=[
                {"character_id": self.hero.id, "team_id": 1},
                {"character_id": self.goon.id, "team_id": 2},
            ],
            settings={"max_rounds": 30},
        )
        self.assertTrue(COMBAT_SERVICE.start_session(self.sid, PLAYER_TID))

    def test_victory_grants_once_and_is_idempotent(self):
        # Initiative order is recalculated at start, so act whoever's turn it is.
        win = False
        for _ in range(10):
            session = COMBAT_SERVICE.get_session(self.sid)
            if session["status"] != "active":
                break
            current = COMBAT_SERVICE.get_current_turn_participant(self.sid)
            if current is None:
                break
            if current.character_id == self.hero.id:
                res = COMBAT_SERVICE.process_action(
                    self.sid, self.hero.id,
                    CombatAction(actor_id=self.hero.id, action_type=ActionType.SKILL,
                                 target_id=self.goon.id, skill_id="power_strike"),
                )
                self.assertTrue(res.get("success"), res)
                win = True
            else:
                COMBAT_SERVICE.process_action(
                    self.sid, current.character_id,
                    CombatAction(current.character_id, ActionType.SKIP_TURN),
                )
        self.assertTrue(win, "Hero never got a turn")
        self.assertEqual(
            COMBAT_SERVICE.get_session(self.sid)["status"], "finished",
        )

        rows = DB.fetchall(
            "SELECT * FROM combat_rewards WHERE session_id = ?", (self.sid,)
        )
        self.assertEqual(len(rows), 2, "both participants get a reward row")
        hero_row = next(r for r in rows if r["character_id"] == self.hero.id)
        self.assertEqual(hero_row["outcome"], "victory")
        # base 40 XP + win bonus 25; base 25 gold + win bonus 15 (level delta 0).
        self.assertEqual(hero_row["xp"], 65)
        self.assertEqual(hero_row["gold"], 40)

        balance = ECONOMY_SERVICE.get_balance(self.hero.id)
        hero_xp = CHARACTER_SERVICE.get_character(self.hero.id).xp

        # Re-ending the session must not double-pay.
        COMBAT_SERVICE._end_session(self.sid, 1)
        rows = DB.fetchall(
            "SELECT * FROM combat_rewards WHERE session_id = ?", (self.sid,)
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.hero.id), balance)
        self.assertEqual(
            CHARACTER_SERVICE.get_character(self.hero.id).xp, hero_xp,
        )


class PveAiFlowTest(unittest.TestCase):
    """Step 8: PVE sessions resolve every NPC turn automatically."""

    def setUp(self):
        seed_users(PVE_TID)
        self.hero = CHARACTER_SERVICE.create_character(
            PVE_TID, "Yasmin", _race("Human"), _spec("Warrior"),
        )
        _boost_stats(self.hero.id, strength=30, dexterity=10, vigor=3000,
               stamina=200, mana=200)

    def test_npc_ai_fights_then_rewards_pay_out(self):
        sid = COMBAT_SERVICE.create_pve_session(
            PVE_TID, "bandit_01", [self.hero.id], {"max_rounds": 30},
        )
        self.assertIsNotNone(sid)
        self.assertTrue(COMBAT_SERVICE.start_session(sid, PVE_TID))

        npc = DB.fetchone(
            "SELECT id FROM characters WHERE telegram_id = ?",
            (COMBAT_SERVICE._npc_telegram_id("bandit_01"),),
        )
        npc_char_id = npc["id"]

        # The NPC fights from its template block, not the formula-derived
        # maxima of its synthetic character row.
        npc_participant = next(
            p for p in COMBAT_SERVICE.get_participants(sid)
            if p.is_npc and p.entity_key == "bandit_01"
        )
        self.assertEqual(npc_participant.max_hp, NPC_TEMPLATES["bandit_01"]["hp"])
        self.assertEqual(npc_participant.current_hp, NPC_TEMPLATES["bandit_01"]["hp"])
        self.assertEqual(npc_participant.max_stamina, NPC_TEMPLATES["bandit_01"]["stamina"])
        self.assertEqual(npc_participant.max_mana, NPC_TEMPLATES["bandit_01"]["mana"])

        used_strike = False
        for _ in range(40):
            session = COMBAT_SERVICE.get_session(sid)
            if session["status"] != "active":
                break
            current = COMBAT_SERVICE.get_current_turn_participant(sid)
            if current is None:
                break
            if current.character_id == self.hero.id:
                if not used_strike:
                    action = CombatAction(
                        actor_id=self.hero.id, action_type=ActionType.SKILL,
                        target_id=npc_char_id, skill_id="power_strike",
                    )
                    used_strike = True
                else:
                    action = CombatAction(
                        actor_id=self.hero.id, action_type=ActionType.LIGHT_ATTACK,
                        target_id=npc_char_id,
                    )
                res = COMBAT_SERVICE.process_action(sid, self.hero.id, action)
                self.assertTrue(res.get("success"), res)
            else:
                # Non-player turn should have been auto-resolved already.
                COMBAT_SERVICE.process_action(
                    sid, current.character_id,
                    CombatAction(current.character_id, ActionType.SKIP_TURN),
                )

        # The NPC actually took turns through the AI loop.
        logs = COMBAT_SERVICE.get_combat_logs(sid)
        self.assertTrue(
            any(r["actor_id"] == npc_char_id for r in logs),
            "NPC never auto-acted",
        )

        session = COMBAT_SERVICE.get_session(sid)
        self.assertEqual(session["status"], "finished")
        self.assertEqual(session["winner_id"], 0, "party team 0 must win PVE")

        rows = DB.fetchall(
            "SELECT * FROM combat_rewards WHERE session_id = ?", (sid,)
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["outcome"], "victory")
        self.assertEqual(rows[0]["xp"], NPC_TEMPLATES["bandit_01"]["award_xp"])
        self.assertEqual(rows[0]["gold"], NPC_TEMPLATES["bandit_01"]["award_gold"])
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.hero.id), 1000 + 30,
        )


class ReflectPersistenceTest(unittest.TestCase):
    """Crystal-skin reflection must persist to the attacker's HP in combat,
    not stay trapped inside the discarded engine copy."""

    def setUp(self):
        seed_users(REFLECT_TID)
        self.hero = CHARACTER_SERVICE.create_character(
            REFLECT_TID, "Kaine", _race("Human"), _spec("Warrior"),
        )
        _boost_stats(self.hero.id, strength=40, dexterity=200, vigor=3000,
               stamina=100, mana=100)
        self.crystal = create_test_character("Crystal")
        DB.execute(
            "INSERT OR IGNORE INTO character_skills (character_id, skill_id, current_cooldown, proficiency) VALUES (?, 'crystal_skin', 0, 0)",
            (self.crystal.id,),
        )

    def test_reflection_persists_on_attacker(self):
        sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=REFLECT_TID,
            participants=[
                {"character_id": self.hero.id, "team_id": 1},
                {"character_id": self.crystal.id, "team_id": 2},
            ],
            settings={"max_rounds": 30},
        )
        self.assertTrue(COMBAT_SERVICE.start_session(sid, REFLECT_TID))
        participants = COMBAT_SERVICE.get_participants(sid)
        hero = next(p for p in participants if p.character_id == self.hero.id)
        hp_before = hero.current_hp

        for _ in range(4):
            current = COMBAT_SERVICE.get_current_turn_participant(sid)
            if current is None:
                break
            if current.character_id != self.hero.id:
                COMBAT_SERVICE.process_action(
                    sid, current.character_id,
                    CombatAction(current.character_id, ActionType.SKIP_TURN),
                )
                continue
            res = COMBAT_SERVICE.process_action(
                sid, self.hero.id,
                CombatAction(actor_id=self.hero.id, action_type=ActionType.LIGHT_ATTACK,
                             target_id=self.crystal.id),
            )
            self.assertTrue(res.get("success"), res)
            self.assertGreater(res.get("reflect_damage", 0), 0, res)
            break
        else:
            self.fail("Hero never got a turn")

        row = DB.fetchone(
            "SELECT current_hp FROM combat_participants WHERE session_id = ? AND character_id = ?",
            (sid, self.hero.id),
        )
        self.assertLess(row["current_hp"], hp_before,
                        "reflection must be written back to the attacker")

        # The reflection is part of the combat event/log, not only UI sugar.
        log = DB.fetchone(
            """
            SELECT reflect_damage, invulnerable_blocked
            FROM combat_logs
            WHERE session_id = ? AND actor_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (sid, self.hero.id),
        )
        self.assertIsNotNone(log, "attack log missing")
        self.assertGreater(log["reflect_damage"], 0,
                           "reflect_damage must be recorded in the combat log")
        self.assertEqual(log["invulnerable_blocked"], 0)


class SummonTurretTest(unittest.TestCase):
    """Deploy Turret: an NPC summon that drives itself and expires."""

    def setUp(self):
        seed_users(SUMMON_TID)
        self.hero = CHARACTER_SERVICE.create_character(
            SUMMON_TID, "Micah", _race("Human"), _spec("Warrior"),
        )
        _boost_stats(self.hero.id, strength=5, dexterity=10, vigor=3000,
               stamina=200, mana=300)
        DB.execute(
            "INSERT OR IGNORE INTO character_skills (character_id, skill_id, current_cooldown, proficiency) VALUES (?, 'deploy_turret', 0, 0)",
            (self.hero.id,),
        )
        self.dummy = create_test_character("Dummy")
        _boost_stats(self.dummy.id, vigor=3000)

        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=SUMMON_TID,
            participants=[
                {"character_id": self.hero.id, "team_id": 1},
                {"character_id": self.dummy.id, "team_id": 2},
            ],
            settings={"max_rounds": 15},
        )
        self.assertTrue(COMBAT_SERVICE.start_session(self.sid, SUMMON_TID))

    def test_summon_is_ai_driven_and_expires(self):
        deployed = False
        checked_summon = False
        turret_char_id = None
        for _ in range(40):
            session = COMBAT_SERVICE.get_session(self.sid)
            if session["status"] != "active" or session["current_round"] >= 7:
                break
            current = COMBAT_SERVICE.get_current_turn_participant(self.sid)
            if current is None:
                break
            if current.character_id == self.hero.id and not deployed:
                res = COMBAT_SERVICE.process_action(
                    self.sid, self.hero.id,
                    CombatAction(actor_id=self.hero.id, action_type=ActionType.SKILL,
                                 skill_id="deploy_turret"),
                )
                self.assertTrue(res.get("success"), res)
                self.assertIsNotNone(res.get("special", {}).get("summoned"))
                deployed = True

                turret_row = DB.fetchone(
                    """
                    SELECT cp.character_id, cp.status_effects
                    FROM combat_participants cp
                    WHERE cp.session_id = ? AND cp.entity_type = 'npc' AND cp.entity_key = 'turret'
                    """,
                    (self.sid,),
                )
                self.assertIsNotNone(turret_row, "Turret was never summoned")
                effects = json.loads(turret_row["status_effects"])
                self.assertTrue(
                    any((e.get("effect_id") or e.get("type")) == "summon" for e in effects)
                )
                turret_char_id = turret_row["character_id"]
                checked_summon = True
            else:
                COMBAT_SERVICE.process_action(
                    self.sid, current.character_id,
                    CombatAction(current.character_id, ActionType.SKIP_TURN),
                )
        self.assertTrue(deployed, "Hero never deployed the turret")
        self.assertTrue(checked_summon, "Summon timer effect never verified")

        for _ in range(40):
            session = COMBAT_SERVICE.get_session(self.sid)
            if session["status"] != "active" or session["current_round"] >= 7:
                break
            current = COMBAT_SERVICE.get_current_turn_participant(self.sid)
            if current is None:
                break
            COMBAT_SERVICE.process_action(
                self.sid, current.character_id,
                CombatAction(current.character_id, ActionType.SKIP_TURN),
            )

        # The turret fought on its own.
        logs = COMBAT_SERVICE.get_combat_logs(self.sid)
        self.assertTrue(
            any(r["actor_id"] == turret_char_id for r in logs),
            "Summoned turret never took an AI turn",
        )
        # And expired once its summon timer ran out.
        active = COMBAT_SERVICE.get_participants(self.sid)
        self.assertFalse(
            any(p.is_npc and p.entity_key == "turret" for p in active),
            "Turret should have expired",
        )


class NpcStatelessTemplateTest(unittest.TestCase):
    """NPCs are stateless templates + runtime participant state: damage taken in
    one combat must never leak into the next session using the same template."""

    def setUp(self):
        seed_users(NPC_RESPAWN_TID)
        self.hero = CHARACTER_SERVICE.create_character(
            NPC_RESPAWN_TID, "Ronan", _race("Human"), _spec("Warrior"),
        )
        _boost_stats(self.hero.id, strength=60, dexterity=60, vigor=3000,
               stamina=200, mana=200)

    def _run_fight(self, sid):
        npc_char_id = DB.fetchone(
            "SELECT id FROM characters WHERE telegram_id = ?",
            (COMBAT_SERVICE._npc_telegram_id("bandit_01"),),
        )["id"]
        used_strike = False
        for _ in range(40):
            session = COMBAT_SERVICE.get_session(sid)
            if session["status"] != "active":
                break
            current = COMBAT_SERVICE.get_current_turn_participant(sid)
            if current is None:
                break
            if current.character_id == self.hero.id:
                if not used_strike:
                    action = CombatAction(
                        actor_id=self.hero.id, action_type=ActionType.SKILL,
                        target_id=npc_char_id, skill_id="power_strike",
                    )
                    used_strike = True
                else:
                    action = CombatAction(
                        actor_id=self.hero.id, action_type=ActionType.LIGHT_ATTACK,
                        target_id=npc_char_id,
                    )
                res = COMBAT_SERVICE.process_action(sid, self.hero.id, action)
                self.assertTrue(res.get("success"), res)
            else:
                COMBAT_SERVICE.process_action(
                    sid, current.character_id,
                    CombatAction(current.character_id, ActionType.SKIP_TURN),
                )
        self.assertEqual(COMBAT_SERVICE.get_session(sid)["status"], "finished")

    def test_template_state_does_not_leak_between_sessions(self):
        # First combat: bandit fights and dies at full-fight pace.
        s1 = COMBAT_SERVICE.create_pve_session(
            NPC_RESPAWN_TID, "bandit_01", [self.hero.id], {"max_rounds": 30},
        )
        self.assertTrue(COMBAT_SERVICE.start_session(s1, NPC_RESPAWN_TID))
        self._run_fight(s1)
        self.assertEqual(
            COMBAT_SERVICE.get_session(s1)["winner_id"], 0,
            "party team 0 must win PVE",
        )

        # Its template character row must NOT have been zeroed by the defeat.
        bandit_char_id = DB.fetchone(
            "SELECT id FROM characters WHERE telegram_id = ?",
            (COMBAT_SERVICE._npc_telegram_id("bandit_01"),),
        )["id"]
        row = DB.fetchone("SELECT hp FROM characters WHERE id = ?", (bandit_char_id,))
        self.assertEqual(row["hp"], NPC_TEMPLATES["bandit_01"]["hp"],
                         "NPC defeat must not dirty the shared template row")

        # Second combat with the same template: full template state again.
        s2 = COMBAT_SERVICE.create_pve_session(
            NPC_RESPAWN_TID, "bandit_01", [self.hero.id], {"max_rounds": 30},
        )
        self.assertTrue(COMBAT_SERVICE.start_session(s2, NPC_RESPAWN_TID))
        npc = next(
            p for p in COMBAT_SERVICE.get_participants(s2)
            if p.is_npc and p.entity_key == "bandit_01"
        )
        self.assertTrue(npc.is_active)
        self.assertEqual(npc.max_hp, NPC_TEMPLATES["bandit_01"]["hp"])
        self.assertEqual(npc.current_hp, NPC_TEMPLATES["bandit_01"]["hp"],
                         "respawned NPC must read from the template, not the "
                         "previous session's leftover state")
        self.assertEqual(npc.max_stamina, NPC_TEMPLATES["bandit_01"]["stamina"])
        self.assertEqual(npc.max_mana, NPC_TEMPLATES["bandit_01"]["mana"])


class ReflectSelfKillTest(unittest.TestCase):
    """A reflection lethal to the attacker must run the defeat handler with
    killer=None: no mission kill/death credit, clean participant state."""

    def setUp(self):
        seed_users(REFLECT_DEATH_TID)
        self.hero = CHARACTER_SERVICE.create_character(
            REFLECT_DEATH_TID, "Zephyr", _race("Human"), _spec("Warrior"),
        )
        _boost_stats(self.hero.id, strength=80, dexterity=300, vigor=3000,
               stamina=100, mana=100)
        self.crystal = create_test_character("Crystal")
        # ~1300 hp, defense 125: the hero's crits land and deal ~135-290 but
        # the crystal survives every time (reflect-in-a-box on the attacker).
        _boost_stats(self.crystal.id, vigor=120)
        DB.execute(
            "INSERT OR IGNORE INTO character_skills (character_id, skill_id, current_cooldown, proficiency) VALUES (?, 'crystal_skin', 0, 0)",
            (self.crystal.id,),
        )
        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=REFLECT_DEATH_TID,
            participants=[
                {"character_id": self.hero.id, "team_id": 1},
                {"character_id": self.crystal.id, "team_id": 2},
            ],
            settings={"max_rounds": 30},
        )
        self.assertTrue(COMBAT_SERVICE.start_session(self.sid, REFLECT_DEATH_TID))
        # Bring the hero's current hp down so the reflect is lethal.
        DB.execute(
            "UPDATE combat_participants SET current_hp = 10 WHERE session_id = ? AND character_id = ?",
            (self.sid, self.hero.id),
        )

    def test_reflect_self_kill_runs_defeat_without_mission_kill(self):
        hero_refl = 0
        for _ in range(6):
            current = COMBAT_SERVICE.get_current_turn_participant(self.sid)
            if current is None:
                break
            if current.character_id != self.hero.id:
                COMBAT_SERVICE.process_action(
                    self.sid, current.character_id,
                    CombatAction(current.character_id, ActionType.SKIP_TURN),
                )
                continue
            res = COMBAT_SERVICE.process_action(
                self.sid, self.hero.id,
                CombatAction(actor_id=self.hero.id, action_type=ActionType.LIGHT_ATTACK,
                             target_id=self.crystal.id),
            )
            self.assertTrue(res.get("success"), res)
            hero_refl = res.get("reflect_damage", 0)
            break
        else:
            self.fail("Hero never got a turn")

        hero_part = DB.fetchone(
            "SELECT current_hp, is_active FROM combat_participants WHERE session_id = ? AND character_id = ?",
            (self.sid, self.hero.id),
        )
        self.assertEqual(hero_part["current_hp"], 0,
                         "reflect-lethal attacker must be at 0 hp")
        self.assertEqual(hero_part["is_active"], 0,
                         "reflect-lethal attacker must be marked defeated")

        # The defender did not kill anyone: no mission rows may exist at all.
        self.assertEqual(DB.fetchone("SELECT COUNT(*) FROM missions")["COUNT(*)"], 0)

        # The log still recorded the reflection.
        log = DB.fetchone(
            """
            SELECT reflect_damage FROM combat_logs
            WHERE session_id = ? AND actor_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (self.sid, self.hero.id),
        )
        self.assertGreater(log["reflect_damage"], 0)
        self.assertGreater(hero_refl, 0)

        # The session stays resolvable and the crystal is unscathed.
        self.assertEqual(DB.fetchone(
            "SELECT is_active FROM combat_participants WHERE session_id = ? AND character_id = ?",
            (self.sid, self.crystal.id),
        )["is_active"], 1)


class SummonLifecycleTest(unittest.TestCase):
    """Precise summon lifecycle: timer meaning, round-boundary expiry and
    robustness to malformed durations."""

    def setUp(self):
        seed_users(SUMMON_LIFE_TID)
        self.hero = CHARACTER_SERVICE.get_active_character(SUMMON_LIFE_TID)
        if not self.hero:
            self.hero = CHARACTER_SERVICE.create_character(
                SUMMON_LIFE_TID, "Vesper", _race("Human"), _spec("Warrior"),
            )
        _boost_stats(self.hero.id, strength=5, dexterity=10, vigor=3000,
               stamina=200, mana=300)
        DB.execute(
            "INSERT OR IGNORE INTO character_skills (character_id, skill_id, current_cooldown, proficiency) VALUES (?, 'deploy_turret', 0, 0)",
            (self.hero.id,),
        )
        self.dummy = create_test_character("Dummy")
        # Tank dummy: 5000 vigor means the turret's rolls can never land.
        _boost_stats(self.dummy.id, vigor=5000)

        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=SUMMON_LIFE_TID,
            participants=[
                {"character_id": self.hero.id, "team_id": 1},
                {"character_id": self.dummy.id, "team_id": 2},
            ],
            settings={"max_rounds": 30},
        )
        self.assertTrue(COMBAT_SERVICE.start_session(self.sid, SUMMON_LIFE_TID))

    def _hero_participant(self):
        return next(p for p in COMBAT_SERVICE.get_participants(self.sid)
                    if p.character_id == self.hero.id)

    def _turret(self):
        return next(
            (p for p in COMBAT_SERVICE.get_participants(self.sid)
             if p.is_npc and p.entity_key == "turret"),
            None,
        )

    def _spawn(self, duration):
        return COMBAT_SERVICE._summon_ally(
            self.sid, self._hero_participant(), "turret", duration=duration,
        )

    def _drive_to_round(self, target_round):
        for _ in range(200):
            session = COMBAT_SERVICE.get_session(self.sid)
            if session["status"] != "active":
                return session
            if session["current_round"] >= target_round:
                return session
            current = COMBAT_SERVICE.get_current_turn_participant(self.sid)
            if current is None:
                return session
            COMBAT_SERVICE.process_action(
                self.sid, current.character_id,
                CombatAction(current.character_id, ActionType.SKIP_TURN),
            )
        return COMBAT_SERVICE.get_session(self.sid)

    def test_duration_one_survives_its_round_then_expires(self):
        self._spawn(1)
        self.assertIsNotNone(self._turret())

        # Round-boundary expiry: while round 1 is still in progress the summon
        # must stay alive before every action; it may only disappear once the
        # round rolls over to 2.
        for _ in range(6):
            session = COMBAT_SERVICE.get_session(self.sid)
            if session["status"] != "active" or session["current_round"] >= 2:
                break
            self.assertIsNotNone(
                self._turret(),
                "duration=1 summon must stay active inside its own round",
            )
            current = COMBAT_SERVICE.get_current_turn_participant(self.sid)
            if current is None:
                break
            COMBAT_SERVICE.process_action(
                self.sid, current.character_id,
                CombatAction(current.character_id, ActionType.SKIP_TURN),
            )

        self.assertEqual(
            COMBAT_SERVICE.get_session(self.sid)["current_round"], 2,
        )
        self.assertIsNone(self._turret(), "duration=1 summon must expire at round 2")

    def test_duration_three_expires_at_round_four(self):
        self._spawn(3)
        self.assertIsNotNone(self._turret())
        self._drive_to_round(3)
        self.assertIsNotNone(self._turret(),
                             "duration=3 summon must survive through round 3")
        self._drive_to_round(4)
        self.assertIsNone(self._turret(), "duration=3 summon must expire at round 4")

    def test_default_duration_five_expires_at_round_six(self):
        self._spawn(None)
        self.assertIsNotNone(self._turret())
        self._drive_to_round(5)
        self.assertIsNotNone(self._turret(),
                             "default summon must survive through round 5")
        self._drive_to_round(6)
        self.assertIsNone(self._turret(), "default summon must expire at round 6")

    def test_missing_and_invalid_duration_fall_back_or_clamp(self):
        self.assertEqual(COMBAT_SERVICE._summon_duration({}), 5)
        self.assertEqual(COMBAT_SERVICE._summon_duration({"duration": None}), 5)
        self.assertEqual(COMBAT_SERVICE._summon_duration({"duration": "abc"}), 5)
        self.assertEqual(COMBAT_SERVICE._summon_duration({"duration": 0}), 1)
        self.assertEqual(COMBAT_SERVICE._summon_duration({"duration": -4}), 1)
        self.assertEqual(COMBAT_SERVICE._summon_duration({"duration": 2}), 2)

        # Integration: the deploy path survives malformed data and clamps.
        for effects, expected_duration in (
            ({"summon": "turret"}, 5),
            ({"summon": "turret", "duration": "nope"}, 5),
            ({"summon": "turret", "duration": 0}, 1),
        ):
            special = COMBAT_SERVICE._apply_skill_special_effects(
                self.sid, self._hero_participant(), None, effects,
            )
            self.assertIsNotNone(special.get("summoned"), effects)
            row = DB.fetchone(
                """
                SELECT status_effects FROM combat_participants
                WHERE id = ?
                """,
                (special["summoned"],),
            )
            fx = next(e for e in json.loads(row["status_effects"])
                      if (e.get("effect_id") or e.get("type")) == "summon")
            self.assertEqual(fx["duration"], expected_duration, effects)

    def test_summon_killed_before_expiration(self):
        _boost_stats(self.hero.id, strength=300, dexterity=400, vigor=3000)
        res = self._spawn(5)
        self.assertIsNotNone(res)
        turret_char_id = res["character_id"]
        self.assertIsNotNone(self._turret())

        killed = False
        for _ in range(10):
            current = COMBAT_SERVICE.get_current_turn_participant(self.sid)
            if current is None:
                break
            if current.character_id != self.hero.id:
                COMBAT_SERVICE.process_action(
                    self.sid, current.character_id,
                    CombatAction(current.character_id, ActionType.SKIP_TURN),
                )
                continue
            attack = COMBAT_SERVICE.process_action(
                self.sid, self.hero.id,
                CombatAction(actor_id=self.hero.id, action_type=ActionType.LIGHT_ATTACK,
                             target_id=turret_char_id),
            )
            self.assertTrue(attack.get("success"), attack)
            killed = True
            break
        else:
            self.fail("Hero never got a turn")
        self.assertTrue(killed)

        turret_part = DB.fetchone(
            "SELECT current_hp, is_active FROM combat_participants WHERE session_id = ? AND character_id = ?",
            (self.sid, turret_char_id),
        )
        self.assertEqual(turret_part["current_hp"], 0)
        self.assertEqual(turret_part["is_active"], 0,
                         "killed summon must be defeated, not left half-alive")

        # Driving on must not re-process the dead summon or double-expire it.
        self._drive_to_round(6)
        self.assertIsNone(self._turret())


def _race(name):
    from config.game_config import Race
    return next(r for r in Race if r.value == name)


def _spec(name):
    from config.game_config import Specialization
    return next(s for s in Specialization if s.value == name)


if __name__ == "__main__":
    unittest.main()