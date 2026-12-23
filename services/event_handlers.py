"""Combat event subscriber wiring (Combat Event Bus phase).

Handlers subscribed here are the only place mission progression hears about
combat. CombatService therefore never calls MissionService.register_kill
directly anymore; it emits CHARACTER_KILLED and this module translates it.
"""

from typing import Any

from services.combat_event_bus import COMBAT_EVENT_BUS, CombatEvent, CombatEventType


def _on_character_killed(event: CombatEvent) -> None:
    """Advance kill/defeat objectives when a participant dies with a killer.

    Reflect/environmental deaths carry no killer and never grant kill credit
    (matches the pre-bus behaviour where _handle_defeat with killer=None did not
    call register_kill).
    """
    killer = event.actor_character_id
    if not killer:
        return

    victim_type: Any = event.data.get("victim_type") or "player"
    victim_key: Any = (
        event.data.get("victim_template_id") or event.target_character_id or ""
    )
    if not victim_key:
        return

    from services.mission_service import MISSION_SERVICE

    MISSION_SERVICE.register_kill(killer, victim_type, str(victim_key))


def _on_boss_defeated(event: CombatEvent) -> None:
    """Advance 'defeat_boss' objectives for everyone who damaged the boss."""
    contributors: list = event.data.get("contributors") or []
    boss_key: str = event.data.get("boss_key") or ""
    if not contributors or not boss_key:
        return

    from services.mission_service import MISSION_SERVICE

    MISSION_SERVICE.register_defeat_boss([int(c) for c in contributors], boss_key)


def _on_damage_dealt(event: CombatEvent) -> None:
    """Track real boss damage for contribution-based rewards.

    Only events that land a player-dealt hit on an active catalog boss are
    recorded; reflection, blocked/zero damage, non-boss combats and NPC actors
    are filtered inside the contribution service. Idempotency is inherited from
    the bus: a re-emitted event_id never reaches this handler twice.
    """
    actor = event.actor_character_id
    damage = event.data.get("damage")
    if not actor or not damage:
        return

    from services.boss_contribution_service import BOSS_CONTRIBUTION_SERVICE

    BOSS_CONTRIBUTION_SERVICE.record_damage(
        combat_id=event.combat_id,
        character_id=actor,
        damage=damage,
        is_reflect=bool(event.data.get("is_reflect")),
    )


def register_combat_event_handlers(bus: Any = COMBAT_EVENT_BUS) -> Any:
    """Attach all combat event subscribers (no-op if this module already did)."""
    if getattr(bus, "_registered", False):
        return bus
    bus.subscribe(CombatEventType.CHARACTER_KILLED, _on_character_killed)
    bus.subscribe(CombatEventType.BOSS_DEFEATED, _on_boss_defeated)
    bus.subscribe(CombatEventType.DAMAGE_DEALT, _on_damage_dealt)
    setattr(bus, "_registered", True)
    return bus


register_combat_event_handlers()