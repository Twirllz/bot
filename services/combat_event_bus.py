"""Combat Event Bus (Combat Event Bus phase, Combat 2.0 harder).

Domain-level combat events flow here instead of services calling each other
directly. CombatService emits; subscribers (mission progression, later XP/Loot/
Achivements) react. Delivery is at-most-once: every event is first persisted to
combat_events with a UNIQUE event_id, and re-emitting the same event_id (double
dispatch, retry, audit replay) is a silent no-op that never runs handlers.

Event-id idempotency contract:
    * Occurrence events (DAMAGE_DEALT, SKILL_USED, ITEM_USED, ATTACK_RESOLVED,
      HEAL_PERFORMED, CHARACTER_KILLED) are fundamentally *facts that can repeat*:
      one actor may legitimately produce several valid events for the same
      target in one round. Their event_id is occurrence-based and the emitter
      MUST extend it (e.g. per-occurrence sequence, distinct target/round) so
      every real occurrence gets its own independent id. The default
      ``{type}:{combat}:{round}:{actor}:{target}`` key must never be reused to
      mask two genuine occurrences.
    * Singleton events (COMBAT_ENDED) are inherently one-per-combat and PIN an
      explicit deterministic id such as ``combat_ended:{combat_id}``.
    * Rule: never emit an event whose event_id was already persisted for a NEW
      occurrence; dedupe is protection against double-dispatch, not a way to
      collapse distinct facts.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from database.database import DB


class CombatEventType(str, Enum):
    ATTACK_RESOLVED = "attack_resolved"
    DAMAGE_DEALT = "damage_dealt"
    CHARACTER_KILLED = "character_killed"
    SKILL_USED = "skill_used"
    ITEM_USED = "item_used"
    HEAL_PERFORMED = "heal_performed"
    COMBAT_ENDED = "combat_ended"
    BOSS_DEFEATED = "boss_defeated"
    BOSS_REWARDED = "boss_rewarded"


@dataclass(frozen=True)
class CombatEvent:
    event_id: str
    event_type: CombatEventType
    combat_id: int
    round_number: int
    actor_character_id: Optional[int]
    target_character_id: Optional[int]
    timestamp: str
    data: Dict[str, Any] = field(default_factory=dict)


class CombatEventBus:
    """Thin domain event bus backed by the combats_events table.

    subscription + serialization + idempotent delivery; no business logic lives
    here. Handlers run synchronously after the event row is committed to DB.
    """

    def __init__(self) -> None:
        self._handlers: Dict[CombatEventType, List[Callable[[CombatEvent], None]]] = {}

    def subscribe(
        self,
        event_type: CombatEventType,
        handler: Callable[[CombatEvent], None],
    ) -> None:
        self._handlers.setdefault(event_type, []).append(handler)

    def emit(
        self,
        combat_id: int,
        event_type: CombatEventType,
        *,
        event_id: Optional[str] = None,
        round_number: Optional[int] = None,
        actor_character_id: Optional[int] = None,
        target_character_id: Optional[int] = None,
        **data: Any,
    ) -> Optional[CombatEvent]:
        """Persist an event once and dispatch it to subscribers.

        Returns the emitted event on first delivery or None on a duplicate
        event_id (already seen -> handlers are not run again).
        """
        if round_number is None:
            row = DB.fetchone(
                "SELECT current_round FROM combat_sessions WHERE id = ?",
                (combat_id,),
            )
            round_number = int(row["current_round"]) if row else 0

        if event_id is None:
            event_id = "{0}:{1}:{2}:{3}:{4}".format(
                event_type.value,
                combat_id,
                round_number,
                actor_character_id or "",
                target_character_id or "",
            )

        payload: Dict[str, Any] = {
            "round_number": round_number,
            "actor_character_id": actor_character_id,
            "target_character_id": target_character_id,
            **data,
        }

        cursor = DB.execute(
            """
            INSERT OR IGNORE INTO combat_events (event_id, event_type, combat_id, payload)
            VALUES (?, ?, ?, ?)
            """,
            (
                event_id,
                event_type.value,
                combat_id,
                json.dumps(payload, ensure_ascii=False, default=str),
            ),
        )
        if cursor.rowcount == 0:
            return None

        event = CombatEvent(
            event_id=event_id,
            event_type=event_type,
            combat_id=combat_id,
            round_number=round_number,
            actor_character_id=actor_character_id,
            target_character_id=target_character_id,
            timestamp=datetime.now(timezone.utc).isoformat(),
            data=payload,
        )
        for handler in tuple(self._handlers.get(event_type, ())):
            handler(event)
        return event


COMBAT_EVENT_BUS = CombatEventBus()