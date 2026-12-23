"""
Pure combat engine for Exelia. No database, no Telegram — only rules math.

The engine is intentionally framework-agnostic so it can be reused by the
Telegram bot, a future web panel, Discord integration, or automated tests.
"""

import random
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Any

from config.game_config import GAME_CONFIG, GAME_RULES_VERSION


class ActionType(str, Enum):
    LIGHT_ATTACK = "light_attack"
    HEAVY_ATTACK = "heavy_attack"
    DODGE = "dodge"
    FULL_DEFENSE = "full_defense"
    SKILL = "skill"
    MAGIC = "magic"
    ITEM_USE = "item_use"
    SKIP_TURN = "skip_turn"


class ActionResult(str, Enum):
    HIT = "hit"
    MISS = "miss"
    CRITICAL = "critical"
    BLOCKED = "blocked"
    DODGED = "dodged"
    PARRIED = "parried"


class DamageType(str, Enum):
    PHYSICAL = "physical"
    MAGIC = "magic"
    FIRE = "fire"
    ICE = "ice"
    LIGHTNING = "lightning"
    ENERGY = "energy"
    MENTAL = "mental"
    POISON = "poison"
    CORRUPTION = "corruption"
    TECH = "tech"
    FEAR = "fear"


@dataclass
class CombatantStats:
    strength: int
    dexterity: int
    vigor: int
    intelligence: int
    stamina_stat: int = 5
    mana_stat: int = 5
    faith: int = 5
    luck: int = 5

    def get(self, name: str) -> int:
        return getattr(self, name, 0)


@dataclass
class CombatantState:
    hp: int
    max_hp: int
    stamina: int
    max_stamina: int
    mana: int
    max_mana: int


@dataclass
class Combatant:
    character_id: int
    name: str
    stats: CombatantStats
    state: CombatantState
    team_id: int = 0
    weapon_bonus: int = 0
    armor_bonus: int = 0
    status_effects: List[Dict] = field(default_factory=list)
    # DamageType -> percent resistance (0..100; >100 => immune, negative => weak).
    resistances: Dict[str, int] = field(default_factory=dict)
    # Merged passive-skill effects (elven_grace dodge_chance, crystal_skin
    # reflect_damage, ...). Applied by the service when adapting a combatant.
    passive_effects: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ActionInput:
    action_type: ActionType
    target_id: Optional[int] = None
    skill_id: Optional[str] = None
    skill_effects: Dict[str, Any] = field(default_factory=dict)
    skill_stamina_cost: int = 0
    skill_mana_cost: int = 0
    skill_scaling_stat: Optional[str] = None
    skill_scaling_multiplier: float = 1.0
    item_heal: int = 0
    item_stamina: int = 0
    item_mana: int = 0


@dataclass
class AttackDamage:
    """Damage equation for one attack type.

    On a hit: ``base + stat * stat_multiplier + roll(1..dice)``, then a crit
    multiplies by ``critical_multiplier``, then physical attacks subtract
    ``defense // defense_reduction_divisor`` and the result is floored at
    ``damage_minimum``.
    """
    base: int
    stat_multiplier: float
    dice: int


@dataclass
class ActionResultData:
    success: bool
    action_type: ActionType
    roll: int = 0
    modifier: int = 0
    final_roll: int = 0
    target_defense: int = 0
    result: Optional[ActionResult] = None
    damage: int = 0
    damage_type: str = "physical"
    is_critical: bool = False
    damage_roll: int = 0
    base_damage: int = 0
    damage_reduction: int = 0
    resistance_applied: int = 0
    min_damage: int = 0
    max_damage: int = 0
    shield_blocked: int = 0
    stamina_cost: int = 0
    mana_cost: int = 0
    healing: int = 0
    cleansed_effects: List[str] = field(default_factory=list)
    reflect_damage: int = 0
    invulnerable_blocked: bool = False
    effects_applied: List[Dict] = field(default_factory=list)
    status_effects_applied: List[Dict] = field(default_factory=list)
    message: str = ""
    error: Optional[str] = None


class CombatRules:
    def __init__(
        self,
        dice_type: int = 100,
        critical_threshold: int = 95,
        critical_multiplier: float = 1.5,
        stamina_costs: Optional[Dict[str, int]] = None,
        stamina_regen: int = 10,
        magic_mana_cost: int = 20,
        damage_equations: Optional[Dict[str, AttackDamage]] = None,
        defense_reduction_divisor: int = 2,
        damage_minimum: int = 1,
        initiative_dexterity_multiplier: int = 2,
        initiative_intelligence_multiplier: int = 1,
        initiative_roll_dice: int = 20,
        defense_dexterity_multiplier: int = 1,
        defense_vigor_multiplier: int = 1,
        luck_critical_bonus_per_point: float = 0.5,
        status_effect_definitions: Optional[Dict[str, Dict]] = None,
        version: str = "combat-v1",
    ):
        self.dice_type = dice_type
        self.critical_threshold = critical_threshold
        self.critical_multiplier = critical_multiplier
        self.stamina_costs = {
            "light_attack": 10,
            "heavy_attack": 20,
            "dodge": 15,
            "full_defense": 20,
            ** (stamina_costs or {}),
        }
        self.stamina_regen = stamina_regen
        self.magic_mana_cost = magic_mana_cost
        self.damage_equations = {
            "light": AttackDamage(base=10, stat_multiplier=1.0, dice=6),
            "heavy": AttackDamage(base=25, stat_multiplier=2.0, dice=10),
            "magic": AttackDamage(base=10, stat_multiplier=1.5, dice=6),
            "skill": AttackDamage(base=0, stat_multiplier=1.0, dice=4),
            ** (damage_equations or {}),
        }
        self.defense_reduction_divisor = defense_reduction_divisor
        self.damage_minimum = damage_minimum
        self.initiative_dexterity_multiplier = initiative_dexterity_multiplier
        self.initiative_intelligence_multiplier = initiative_intelligence_multiplier
        self.initiative_roll_dice = initiative_roll_dice
        self.defense_dexterity_multiplier = defense_dexterity_multiplier
        self.defense_vigor_multiplier = defense_vigor_multiplier
        self.luck_critical_bonus_per_point = luck_critical_bonus_per_point
        self.status_effect_definitions = status_effect_definitions or {}
        self.version = version
        # Backwards-compat aliases for code/tests that read these directly.
        self.magic_damage_base = self.damage_equations["magic"].base
        self.magic_damage_int_multiplier = self.damage_equations["magic"].stat_multiplier

    def roll_dice(self, rng: Optional[random.Random] = None) -> int:
        if rng is not None:
            return rng.randint(1, self.dice_type)
        return random.randint(1, self.dice_type)

    def roll_damage_dice(self, sides: int, rng: Optional[random.Random] = None) -> int:
        if sides <= 0:
            return 0
        if rng is not None:
            return rng.randint(1, sides)
        return random.randint(1, sides)

    def _apply_resistance(self, value: int, resistance: int) -> int:
        """Percent resistance reduces damage. >=100 => immune (0). Otherwise the
        damage floor still applies (a grazed blow always chips HP)."""
        if resistance >= 100:
            return 0
        if resistance:
            value = max(self.damage_minimum, int(value * (100 - resistance) / 100))
        return value

    def _effect_definition(self, effect: Dict) -> Dict:
        """Resolve an effect's semantic definition by effect_id (or legacy type)."""
        definitions = self.status_effect_definitions or {}
        return (
            definitions.get(effect.get("effect_id"))
            or definitions.get(effect.get("type"))
            or {}
        )

    def _effect_value(self, effect: Dict, key: str, default: Any = 0) -> Any:
        """Prefer the effect's own payload, then fall back to the definition."""
        if key in effect:
            return effect[key]
        return self._effect_definition(effect).get(key, default)

    def _effect_type(self, effect: Dict) -> str:
        definition = self._effect_definition(effect)
        return definition.get("type") or effect.get("type") or "custom"

    def is_invulnerable(self, combatant: Combatant) -> bool:
        """Phase Shift: while invulnerable, all incoming damage is absorbed."""
        return any(
            self._effect_type(e) == "invulnerable"
            for e in combatant.status_effects
        ) or bool(combatant.passive_effects.get("invulnerable"))

    def apply_reflection(self, attacker: Combatant, defender: Combatant, damage: int) -> int:
        """Crystal Skin: reflect a fraction of absorbed damage back at the
        attacker (min 1). Returns the amount actually dealt back."""
        ratio = float(defender.passive_effects.get("reflect_damage", 0) or 0)
        if ratio <= 0 or damage <= 0 or self.is_invulnerable(attacker):
            return 0
        reflected = max(1, int(damage * ratio))
        attacker.state.hp = max(0, attacker.state.hp - reflected)
        return reflected

    def _is_harmful_effect(self, effect: Dict) -> bool:
        """Cleanse removes harmful effects: damage-over-time, stun, accuracy
        penalties and negative stat modifications. Buffs (positive stat_mods),
        shields and heal-over-time are kept."""
        etype = self._effect_type(effect)
        if etype in ("dot", "stun", "accuracy"):
            return True
        if etype == "stat_mod":
            mods = self._effect_value(effect, "stat_mods", {})
            return any(v < 0 for v in mods.values())
        return False

    def apply_status_effect(
        self,
        combatant: Combatant,
        effect_id: str,
        duration: Optional[int] = None,
        source: Optional[int] = None,
    ) -> Optional[Dict]:
        """Attach (or refresh) a registry-defined status effect on a combatant.
        Re-applying the same effect refreshes its duration instead of stacking."""
        definition = (self.status_effect_definitions or {}).get(effect_id)
        if not definition:
            return None
        duration = duration if duration is not None else definition.get("duration", 1)
        effect = {
            "effect_id": effect_id,
            "type": definition.get("type", "custom"),
            "name": definition.get("name", effect_id),
            "description": definition.get("description", ""),
            "duration": duration,
            "max_duration": duration,
        }
        for key, value in definition.items():
            if key not in ("name", "description", "type", "duration"):
                effect[key] = value
        if source is not None:
            effect["source_id"] = source
        combatant.status_effects = [
            e for e in combatant.status_effects
            if (e.get("effect_id") or e.get("type")) != effect_id
        ] + [effect]
        return effect

    def tick_status_effects(self, effects: List[Dict]):
        """Decrement every effect's remaining duration.

        Returns ``(remaining, events)`` where each event describes one
        dot/hot tick (``kind``, ``damage_type``, ``amount``) that must be
        folded into the participant's HP this round.
        """
        remaining = []
        events = []
        for effect in effects:
            effect["duration"] = effect.get("duration", 0) - 1
            etype = self._effect_type(effect)
            if etype in ("dot", "hot"):
                amount = self._effect_value(effect, "per_turn", 0)
                if amount:
                    events.append({
                        "effect_id": effect.get("effect_id"),
                        "type": etype,
                        "kind": etype,
                        "damage_type": self._effect_value(effect, "damage_type", "physical"),
                        "amount": amount,
                    })
            if effect["duration"] > 0:
                remaining.append(effect)
        return remaining, events

    @staticmethod
    def apply_status_events(events: List[Dict], hp: int, max_hp: int):
        """Fold dot/hot tick events into an HP value; returns (hp, damage, heal)."""
        damage = sum(ev["amount"] for ev in events if ev["kind"] == "dot")
        heal = sum(ev["amount"] for ev in events if ev["kind"] == "hot")
        hp = max(0, hp - damage)
        if heal:
            hp = min(max_hp, hp + heal)
        return hp, damage, heal

    def is_stunned(self, combatant: Combatant) -> bool:
        return any(self._effect_type(e) == "stun" for e in combatant.status_effects)

    def shield_block_for(self, combatant: Combatant) -> int:
        total = 0
        for e in combatant.status_effects:
            if self._effect_type(e) == "shield":
                total += int(self._effect_value(e, "block", 0))
        return total

    def _consume_shields(self, combatant: Combatant):
        combatant.status_effects = [
            e for e in combatant.status_effects if self._effect_type(e) != "shield"
        ]

    def accuracy_bonus_for(self, combatant: Combatant) -> int:
        bonus = 0
        for e in combatant.status_effects:
            if self._effect_type(e) == "accuracy":
                bonus += int(self._effect_value(e, "accuracy_penalty", 0))
        return bonus

    def effective_stat(self, combatant: Combatant, stat: str) -> int:
        """Base stat plus any active stat_mod status effects."""
        value = combatant.stats.get(stat)
        mods = 0
        for e in combatant.status_effects:
            if self._effect_type(e) != "stat_mod":
                continue
            stat_mods = self._effect_value(e, "stat_mods", {})
            mods += stat_mods.get(stat, 0)
        return value + mods

    def _stats_for_attack(self, attacker: Combatant, attack_type: str) -> int:
        if attack_type in ("magic", "skill"):
            return self.effective_stat(attacker, "intelligence")
        return self.effective_stat(attacker, "strength")

    def _compute_damage(
        self,
        attacker: Combatant,
        attack_type: str,
        is_critical: bool,
        defense: int,
        rng: Optional[random.Random] = None,
        resistances: Optional[Dict[str, int]] = None,
        damage_type: str = "physical",
    ) -> Dict[str, int]:
        """One config-driven damage roll. Returns a breakdown dict."""
        equation = self.damage_equations.get(attack_type, self.damage_equations["light"])
        stat = self._stats_for_attack(attacker, attack_type)
        damage_roll = self.roll_damage_dice(equation.dice, rng)
        raw = equation.base + stat * equation.stat_multiplier
        if attack_type in ("light", "heavy"):
            raw += attacker.weapon_bonus
        base = int(raw) + damage_roll
        if is_critical:
            base = int(base * self.critical_multiplier)
        reduction = defense // self.defense_reduction_divisor if attack_type in ("light", "heavy") else 0
        value = max(self.damage_minimum, base - reduction)
        resistance = (resistances or {}).get(damage_type, 0)
        damage = self._apply_resistance(value, resistance)
        return {
            "damage": damage,
            "damage_roll": damage_roll,
            "base_damage": base,
            "damage_reduction": reduction,
            "resistance_applied": resistance,
        }

    def damage_preview(
        self,
        attacker: Combatant,
        attack_type: str,
        defense: int = 0,
        is_critical: bool = False,
        resistances: Optional[Dict[str, int]] = None,
        damage_type: str = "physical",
    ) -> Dict[str, int]:
        """Min/max raw damage range for one attack type (no RNG needed)."""
        equation = self.damage_equations.get(attack_type, self.damage_equations["light"])
        stat = self._stats_for_attack(attacker, attack_type)
        raw = equation.base + stat * equation.stat_multiplier
        if attack_type in ("light", "heavy"):
            raw += attacker.weapon_bonus
        lo = int(raw) + (1 if equation.dice else 0)
        hi = int(raw) + equation.dice
        if is_critical:
            lo = int(lo * self.critical_multiplier)
            hi = int(hi * self.critical_multiplier)
        reduction = defense // self.defense_reduction_divisor if attack_type in ("light", "heavy") else 0
        resistance = (resistances or {}).get(damage_type, 0)
        lo = self._apply_resistance(max(self.damage_minimum, lo - reduction), resistance)
        hi = self._apply_resistance(max(self.damage_minimum, hi - reduction), resistance)
        return {
            "min_damage": lo,
            "max_damage": hi,
        }

    def critical_threshold_for(self, stats: CombatantStats) -> int:
        """Effective crit threshold: a lucky attacker crits sooner."""
        luck_bonus = int(stats.get("luck") * self.luck_critical_bonus_per_point)
        return max(1, self.critical_threshold - luck_bonus)

    def calculate_initiative(self, stats: CombatantStats, rng: Optional[random.Random] = None) -> int:
        base = (
            stats.get("dexterity") * self.initiative_dexterity_multiplier
            + stats.get("intelligence") * self.initiative_intelligence_multiplier
        )
        if rng is not None:
            return base + rng.randint(1, self.initiative_roll_dice)
        return base + random.randint(1, self.initiative_roll_dice)

    def calculate_defense(self, combatant: Combatant) -> int:
        base = (
            self.effective_stat(combatant, "dexterity") * self.defense_dexterity_multiplier
            + self.effective_stat(combatant, "vigor") * self.defense_vigor_multiplier
        )
        defense = base + combatant.armor_bonus
        for effect in combatant.status_effects:
            if self._effect_type(effect) in ("defense", "full_defense"):
                defense += int(self._effect_value(effect, "defense_bonus", 0))
            elif self._effect_type(effect) in ("evasion", "dodge"):
                defense += int(self._effect_value(effect, "evasion_bonus", 0))
        defense += int(combatant.passive_effects.get("dodge_chance", 0) or 0)
        return defense

    def calculate_damage(
        self,
        attacker: Combatant,
        attack_type: str,
        is_critical: bool,
        defense: int,
        rng: Optional[random.Random] = None,
    ) -> int:
        return self._compute_damage(attacker, attack_type, is_critical, defense, rng)["damage"]

    def resolve_attack(
        self,
        attacker: Combatant,
        defender: Combatant,
        attack_type: str,
        rng: Optional[random.Random] = None,
    ) -> ActionResultData:
        action_map = {
            "light": ActionType.LIGHT_ATTACK,
            "heavy": ActionType.HEAVY_ATTACK,
        }
        if attack_type not in action_map:
            return ActionResultData(
                success=False,
                action_type=ActionType(attack_type) if attack_type in {e.value for e in ActionType} else ActionType.LIGHT_ATTACK,
                error="نوع حمله نامعتبر",
            )
        action_type = action_map[attack_type]
        cost = self.stamina_costs.get(action_type.value, 10)
        if attacker.state.stamina < cost:
            return ActionResultData(
                success=False,
                action_type=action_type,
                error="استامینا کافی نیست",
                stamina_cost=cost,
            )

        attacker.state.stamina -= cost

        dex_mod = attacker.stats.get("dexterity")
        modifier = dex_mod + attacker.weapon_bonus + self.accuracy_bonus_for(attacker)
        dice = self.roll_dice(rng)
        final_roll = dice + modifier

        defense = self.calculate_defense(defender)
        is_critical = final_roll >= self.critical_threshold_for(attacker.stats)

        shield_blocked = 0
        reflect_damage = 0
        invulnerable_blocked = False
        if final_roll > defense:
            result = ActionResult.CRITICAL if is_critical else ActionResult.HIT
            breakdown = self._compute_damage(
                attacker, attack_type, is_critical, defense, rng,
                resistances=defender.resistances, damage_type="physical",
            )
            damage = breakdown["damage"]
            if self.is_invulnerable(defender):
                damage = 0
                result = ActionResult.BLOCKED
                invulnerable_blocked = True
            if damage:
                shield = self.shield_block_for(defender)
                if shield:
                    shield_blocked = min(shield, damage)
                    damage -= shield_blocked
                    self._consume_shields(defender)
                new_hp = max(0, defender.state.hp - damage)
                defender.state.hp = new_hp
                reflect_damage = self.apply_reflection(attacker, defender, damage)
        else:
            result = ActionResult.MISS
            damage = 0
            breakdown = {"damage": 0, "damage_roll": 0, "base_damage": 0, "damage_reduction": 0, "resistance_applied": 0}

        preview = self.damage_preview(
            attacker, attack_type, defense=defense, is_critical=is_critical,
            resistances=defender.resistances, damage_type="physical",
        )
        return ActionResultData(
            success=True,
            action_type=action_type,
            roll=dice,
            modifier=modifier,
            final_roll=final_roll,
            target_defense=defense,
            result=result,
            damage=damage,
            is_critical=is_critical,
            damage_roll=breakdown["damage_roll"],
            base_damage=breakdown["base_damage"],
            damage_reduction=breakdown["damage_reduction"],
            resistance_applied=breakdown["resistance_applied"],
            min_damage=preview["min_damage"],
            max_damage=preview["max_damage"],
            shield_blocked=shield_blocked,
            reflect_damage=reflect_damage,
            invulnerable_blocked=invulnerable_blocked,
            stamina_cost=cost,
        )

    def resolve_dodge(self, combatant: Combatant) -> ActionResultData:
        cost = self.stamina_costs.get("dodge", 15)
        if combatant.state.stamina < cost:
            return ActionResultData(
                success=False,
                action_type=ActionType.DODGE,
                error="استامینا کافی نیست",
                stamina_cost=cost,
            )
        combatant.state.stamina -= cost
        effect = self.apply_status_effect(combatant, "dodge")
        return ActionResultData(
            success=True,
            action_type=ActionType.DODGE,
            stamina_cost=cost,
            effects_applied=[effect] if effect else [],
        )

    def resolve_full_defense(self, combatant: Combatant) -> ActionResultData:
        cost = self.stamina_costs.get("full_defense", 20)
        if combatant.state.stamina < cost:
            return ActionResultData(
                success=False,
                action_type=ActionType.FULL_DEFENSE,
                error="استامینا کافی نیست",
                stamina_cost=cost,
            )
        combatant.state.stamina -= cost
        effect = self.apply_status_effect(combatant, "full_defense")
        return ActionResultData(
            success=True,
            action_type=ActionType.FULL_DEFENSE,
            stamina_cost=cost,
            effects_applied=[effect] if effect else [],
        )

    def resolve_skip_turn(self, combatant: Combatant) -> ActionResultData:
        combatant.state.stamina = min(combatant.state.max_stamina, combatant.state.stamina + self.stamina_regen)
        return ActionResultData(
            success=True,
            action_type=ActionType.SKIP_TURN,
            stamina_cost=0,
        )

    def resolve_skill(
        self,
        attacker: Combatant,
        defender: Optional[Combatant],
        action: ActionInput,
        rng: Optional[random.Random] = None,
    ) -> ActionResultData:
        cost = action.skill_stamina_cost or 0
        mana_cost = action.skill_mana_cost or 0
        if attacker.state.stamina < cost:
            return ActionResultData(success=False, action_type=ActionType.SKILL, error="استامینا کافی نیست", stamina_cost=cost)
        if attacker.state.mana < mana_cost:
            return ActionResultData(success=False, action_type=ActionType.SKILL, error="منای کافی نیست", stamina_cost=cost, mana_cost=mana_cost)

        attacker.state.stamina -= cost
        attacker.state.mana -= mana_cost

        return self._resolve_skill_targeted(attacker, defender, action, rng)

    def resolve_skill_multi(
        self,
        attacker: Combatant,
        targets: List[Optional[Combatant]],
        action: ActionInput,
        rng: Optional[random.Random] = None,
    ) -> List[ActionResultData]:
        """Area-of-effect skill (whirlwind, battle_cry, mass_heal): resolve once
        per target, deducting stamina/mana a single time. Buff/status entries
        are applied to each target (not the caster)."""
        cost = action.skill_stamina_cost or 0
        mana_cost = action.skill_mana_cost or 0
        if attacker.state.stamina < cost:
            return [
                ActionResultData(
                    success=False, action_type=ActionType.SKILL,
                    error="استامینا کافی نیست", stamina_cost=cost,
                )
            ]
        if attacker.state.mana < mana_cost:
            return [
                ActionResultData(
                    success=False, action_type=ActionType.SKILL,
                    error="منای کافی نیست", stamina_cost=cost, mana_cost=mana_cost,
                )
            ]

        attacker.state.stamina -= cost
        attacker.state.mana -= mana_cost

        results = []
        for target in targets:
            results.append(
                self._resolve_skill_targeted(
                    attacker, target, action, rng, apply_buff_to_target=True,
                )
            )
        return results

    def _resolve_skill_targeted(
        self,
        attacker: Combatant,
        defender: Optional[Combatant],
        action: ActionInput,
        rng: Optional[random.Random] = None,
        apply_buff_to_target: bool = False,
    ) -> ActionResultData:
        cost = action.skill_stamina_cost or 0
        mana_cost = action.skill_mana_cost or 0

        damage = 0
        damage_roll = 0
        base_damage = 0
        min_damage = 0
        max_damage = 0
        resistance_applied = 0
        shield_blocked = 0
        reflect_damage = 0
        invulnerable_blocked = False
        damage_type = str(action.skill_effects.get("damage_type", "physical") or "physical")
        if "damage" in action.skill_effects:
            equation = self.damage_equations.get("skill", AttackDamage(base=0, stat_multiplier=1.0, dice=4))
            base_dmg = int(action.skill_effects["damage"]) if action.skill_effects["damage"] else equation.base
            stat_val = attacker.stats.get(action.skill_scaling_stat) if action.skill_scaling_stat else 0
            scaling = action.skill_scaling_multiplier if action.skill_scaling_stat else equation.stat_multiplier
            damage_roll = self.roll_damage_dice(equation.dice, rng)
            raw = int(base_dmg + stat_val * scaling)
            actual = raw + damage_roll
            damage = max(self.damage_minimum, actual)
            if defender is not None:
                resistance_applied = defender.resistances.get(damage_type, 0)
                damage = self._apply_resistance(damage, resistance_applied)
                if self.is_invulnerable(defender):
                    damage = 0
                    invulnerable_blocked = True
            min_raw = max(self.damage_minimum, raw + (1 if equation.dice else 0))
            max_raw = max(self.damage_minimum, raw + equation.dice)
            if defender is not None:
                min_raw = self._apply_resistance(min_raw, resistance_applied)
                max_raw = self._apply_resistance(max_raw, resistance_applied)
            min_damage = min_raw
            max_damage = max_raw
            base_damage = actual
            if defender is not None and damage:
                shield = self.shield_block_for(defender)
                if shield:
                    shield_blocked = min(shield, damage)
                    damage -= shield_blocked
                    self._consume_shields(defender)
                defender.state.hp = max(0, defender.state.hp - damage)
                reflect_damage = self.apply_reflection(attacker, defender, damage)

        status_effects_applied = []
        for se in action.skill_effects.get("status_effects", []):
            effect_id = se.get("effect_id") or se.get("type")
            if not effect_id:
                continue
            is_self_effect = se.get("target") == "self"
            if apply_buff_to_target and defender is not None and is_self_effect:
                target_fx = defender
            else:
                target_fx = attacker if is_self_effect else defender
            if target_fx is None:
                continue
            applied = self.apply_status_effect(
                target_fx,
                effect_id,
                duration=se.get("duration"),
                source=attacker.character_id,
            )
            if applied:
                status_effects_applied.append(applied)

        if action.skill_effects.get("invulnerable"):
            applied = self.apply_status_effect(
                attacker,
                "invulnerable",
                duration=int(action.skill_effects.get("duration") or 1),
                source=attacker.character_id,
            )
            if applied:
                status_effects_applied.append(applied)

        healing = 0
        if action.skill_effects.get("heal"):
            heal_target = attacker if (
                action.skill_effects.get("target") == "self" or defender is None
            ) else defender
            base_heal = int(action.skill_effects.get("heal") or 0)
            stat_val = attacker.stats.get(action.skill_scaling_stat) if action.skill_scaling_stat else 0
            scaling = action.skill_scaling_multiplier if action.skill_scaling_stat else 0
            healing = int(base_heal + stat_val * scaling)
            mana_to_hp = int(action.skill_effects.get("mana_to_hp") or 0)
            if mana_to_hp >= 1:
                converted = attacker.state.mana // mana_to_hp
                healing += converted
                attacker.state.mana -= converted * mana_to_hp
            heal_target.state.hp = min(
                heal_target.state.max_hp, heal_target.state.hp + healing
            )

        cleansed_effects = []
        if action.skill_effects.get("cleanse"):
            cleanse_target = attacker if (
                action.skill_effects.get("target") == "self" or defender is None
            ) else defender
            kept = []
            for fx in list(cleanse_target.status_effects):
                if self._is_harmful_effect(fx):
                    cleansed_effects.append(fx.get("effect_id") or fx.get("type"))
                else:
                    kept.append(fx)
            cleanse_target.status_effects = kept

        special_effects = any(
            action.skill_effects.get(k)
            for k in ("escape", "summon", "repair_durability", "crafting",
                      "knowledge_gain", "reveal_stats", "reveal_weakness")
        )
        if invulnerable_blocked and not (
            status_effects_applied or healing or cleansed_effects or special_effects
        ):
            result = ActionResult.BLOCKED
        elif damage or status_effects_applied or healing or cleansed_effects or special_effects:
            result = ActionResult.HIT
        else:
            result = None
        return ActionResultData(
            success=True,
            action_type=ActionType.SKILL,
            damage=damage,
            damage_type=damage_type,
            damage_roll=damage_roll,
            base_damage=base_damage,
            resistance_applied=resistance_applied,
            min_damage=min_damage,
            max_damage=max_damage,
            shield_blocked=shield_blocked,
            reflect_damage=reflect_damage,
            invulnerable_blocked=invulnerable_blocked,
            stamina_cost=cost,
            mana_cost=mana_cost,
            healing=healing,
            cleansed_effects=cleansed_effects,
            status_effects_applied=status_effects_applied,
            result=result,
        )

    def resolve_magic(
        self,
        attacker: Combatant,
        defender: Combatant,
        rng: Optional[random.Random] = None,
    ) -> ActionResultData:
        """Ranged/intelligence spell attack: costs stamina + mana, hits against
        defense, scales with intelligence."""
        cost = self.stamina_costs.get("magic", 20)
        mana_cost = self.magic_mana_cost
        if attacker.state.stamina < cost:
            return ActionResultData(
                success=False,
                action_type=ActionType.MAGIC,
                error="استامینا کافی نیست",
                stamina_cost=cost,
            )
        if attacker.state.mana < mana_cost:
            return ActionResultData(
                success=False,
                action_type=ActionType.MAGIC,
                error="منای کافی نیست",
                stamina_cost=cost,
                mana_cost=mana_cost,
            )

        attacker.state.stamina -= cost
        attacker.state.mana -= mana_cost

        modifier = attacker.stats.get("intelligence") + self.accuracy_bonus_for(attacker)
        dice = self.roll_dice(rng)
        final_roll = dice + modifier

        defense = self.calculate_defense(defender)
        is_critical = final_roll >= self.critical_threshold_for(attacker.stats)

        shield_blocked = 0
        reflect_damage = 0
        invulnerable_blocked = False
        if final_roll > defense:
            result = ActionResult.CRITICAL if is_critical else ActionResult.HIT
            breakdown = self._compute_damage(
                attacker, "magic", is_critical, defense, rng,
                resistances=defender.resistances, damage_type="magic",
            )
            damage = breakdown["damage"]
            if self.is_invulnerable(defender):
                damage = 0
                result = ActionResult.BLOCKED
                invulnerable_blocked = True
            if damage:
                shield = self.shield_block_for(defender)
                if shield:
                    shield_blocked = min(shield, damage)
                    damage -= shield_blocked
                    self._consume_shields(defender)
                defender.state.hp = max(0, defender.state.hp - damage)
                reflect_damage = self.apply_reflection(attacker, defender, damage)
        else:
            result = ActionResult.MISS
            damage = 0
            breakdown = {"damage": 0, "damage_roll": 0, "base_damage": 0, "damage_reduction": 0, "resistance_applied": 0}

        preview = self.damage_preview(
            attacker, "magic", defense=defense, is_critical=is_critical,
            resistances=defender.resistances, damage_type="magic",
        )
        return ActionResultData(
            success=True,
            action_type=ActionType.MAGIC,
            roll=dice,
            modifier=modifier,
            final_roll=final_roll,
            target_defense=defense,
            result=result,
            damage=damage,
            damage_type="magic",
            is_critical=is_critical,
            damage_roll=breakdown["damage_roll"],
            base_damage=breakdown["base_damage"],
            damage_reduction=breakdown["damage_reduction"],
            resistance_applied=breakdown["resistance_applied"],
            min_damage=preview["min_damage"],
            max_damage=preview["max_damage"],
            shield_blocked=shield_blocked,
            reflect_damage=reflect_damage,
            invulnerable_blocked=invulnerable_blocked,
            stamina_cost=cost,
            mana_cost=mana_cost,
        )

    def resolve_item_use(self, combatant: Combatant, action: ActionInput) -> ActionResultData:
        """Consume one inventory item during combat (heal / stamina / mana)."""
        cost = self.stamina_costs.get("item_use", 10)
        if combatant.state.stamina < cost:
            return ActionResultData(
                success=False,
                action_type=ActionType.ITEM_USE,
                error="استامینا کافی نیست",
                stamina_cost=cost,
            )

        heal = action.item_heal or 0
        stam = action.item_stamina or 0
        mana = action.item_mana or 0
        if heal <= 0 and stam <= 0 and mana <= 0:
            return ActionResultData(
                success=False,
                action_type=ActionType.ITEM_USE,
                error="آیتم اثر قابل استفاده ندارد",
            )

        combatant.state.stamina -= cost

        effects = {}
        if heal:
            combatant.state.hp = min(combatant.state.max_hp, combatant.state.hp + heal)
            effects["heal"] = heal
        if stam:
            combatant.state.stamina = min(combatant.state.max_stamina, combatant.state.stamina + stam)
            effects["stamina"] = stam
        if mana:
            combatant.state.mana = min(combatant.state.max_mana, combatant.state.mana + mana)
            effects["mana"] = mana

        return ActionResultData(
            success=True,
            action_type=ActionType.ITEM_USE,
            stamina_cost=cost,
            effects_applied=[{"type": "item_use", **effects}],
        )


def build_combat_rules_from_config() -> "CombatRules":
    """Build CombatRules from the single source of truth (GAME_CONFIG).

    Every balance-critical value read by the engine is fed in here so the
    engine can never drift from game_config (Phase 3 / single rule source).
    """
    c = GAME_CONFIG.combat
    return CombatRules(
        dice_type=c.dice_type,
        critical_threshold=c.critical_threshold,
        critical_multiplier=c.critical_multiplier,
        stamina_costs=dict(c.stamina_costs),
        stamina_regen=c.stamina_regen_per_turn,
        magic_mana_cost=c.magic_mana_cost,
        damage_equations={
            "light": AttackDamage(base=c.damage_light_base, stat_multiplier=c.damage_light_str_multiplier, dice=c.damage_light_dice),
            "heavy": AttackDamage(base=c.damage_heavy_base, stat_multiplier=c.damage_heavy_str_multiplier, dice=c.damage_heavy_dice),
            "magic": AttackDamage(base=c.damage_magic_base, stat_multiplier=c.damage_magic_int_multiplier, dice=c.damage_magic_dice),
            "skill": AttackDamage(base=c.damage_skill_base, stat_multiplier=c.damage_skill_stat_multiplier, dice=c.damage_skill_dice),
        },
        defense_reduction_divisor=c.defense_reduction_divisor,
        damage_minimum=c.damage_minimum,
        initiative_dexterity_multiplier=c.initiative_dexterity_multiplier,
        initiative_intelligence_multiplier=c.initiative_intelligence_multiplier,
        initiative_roll_dice=c.initiative_roll_dice,
        defense_dexterity_multiplier=c.defense_dexterity_multiplier,
        defense_vigor_multiplier=c.defense_vigor_multiplier,
        luck_critical_bonus_per_point=c.luck_critical_bonus_per_point,
        status_effect_definitions=dict(c.status_effect_definitions),
        version=f"combat-v{GAME_RULES_VERSION}",
    )


COMBAT_RULES = build_combat_rules_from_config()