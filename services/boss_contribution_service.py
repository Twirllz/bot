"""Boss contribution tracking (Boss phase, real damage).

Every ``DAMAGE_DEALT`` event that lands a real, player-dealt hit on an active
boss is accumulated here, keyed by (boss, combat session, character), in the
``boss_contributions`` table.  When a fight session ends, ``BossService`` reads
these numbers so shared-pool credit and rewards are proportional to the damage
each character *actually* dealt — never an equal split of the session total.

Eligibility rules (defense in depth):

    * The combat must be a PVE session whose NPC participant is a catalog boss.
    * The actor must be a *player* participant of that session (never the boss
      NPC itself, never an environment entity).
    * Reflected damage (``is_reflect``, e.g. crystal skin) is NEVER attributed
      to anyone — the reflecting target did not actively deal it and the
      attacker is an NPC, so crediting either would pollute contributions.
    * Zero / blocked damage (``damage <= 0``) is never recorded.
    * A defeated boss is *frozen*: as soon as ``status != 'active'`` further
      events are ignored, so the final kill snapshot stays stable for rewards.

This service is only ever invoked through the combat event bus (`event_handlers`
subscribes the bus to it); BossService never polls the bus and never parses raw
combat log rows for contribution purposes.
"""

from typing import Dict, List, Optional, Tuple

from database.database import DB
from services.boss_service import boss_catalog


class BossContributionService:
    # ------------------------------------------------------------------
    # Context resolution
    # ------------------------------------------------------------------
    def _boss_context(self, combat_id: int) -> Optional[Tuple[int, str, int]]:
        """Return ``(boss_id, boss_key, npc_character_id)`` when the combat is a
        PVE session against a catalog boss, else ``None``."""
        if not combat_id:
            return None
        npc = DB.fetchone(
            """
            SELECT entity_key, character_id AS npc_character_id
              FROM combat_participants
             WHERE session_id = ? AND entity_type = 'npc'
             LIMIT 1
            """,
            (combat_id,),
        )
        if not npc or not npc["entity_key"] or npc["entity_key"] not in boss_catalog():
            return None
        boss = DB.fetchone("SELECT id FROM bosses WHERE boss_key = ?", (npc["entity_key"],))
        if not boss:
            return None
        return (boss["id"], npc["entity_key"], npc["npc_character_id"])

    def _is_player_participant(self, combat_id: int, character_id: int) -> bool:
        row = DB.fetchone(
            """
            SELECT 1 AS x FROM combat_participants
             WHERE session_id = ? AND character_id = ?
               AND (entity_type IS NULL OR entity_type = 'player')
            """,
            (combat_id, character_id),
        )
        return bool(row)

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------
    def record_damage(
        self,
        combat_id: int,
        character_id: int,
        damage: int,
        is_reflect: bool = False,
    ) -> Optional[int]:
        """Accumulate one real damage event against an active boss.

        Returns the credited damage on success, ``None`` when the event is
        filtered out (reflection, zero/blocked, non-boss combat, NPC actor,
        finished session, defeated boss).
        """
        if not character_id or not damage or int(damage) <= 0:
            return None
        if is_reflect:
            return None

        ctx = self._boss_context(combat_id)
        if not ctx:
            return None
        boss_id, boss_key, npc_character_id = ctx

        # The boss NPC must not credit itself and only real players earn credit.
        if character_id == npc_character_id:
            return None
        if not self._is_player_participant(combat_id, character_id):
            return None

        boss = DB.fetchone(
            "SELECT status, current_hp FROM bosses WHERE id = ?", (boss_id,)
        )
        if not boss or boss["status"] != "active" or boss["current_hp"] <= 0:
            return None  # frozen after defeat / respawn window

        damage = int(damage)
        DB.execute(
            """
            INSERT INTO boss_contributions
                (boss_id, combat_id, character_id, damage_dealt,
                 healing_done, kills, contribution_score, updated_at)
            VALUES (?, ?, ?, ?, 0, 0, ?, datetime('now'))
            ON CONFLICT(boss_id, combat_id, character_id) DO UPDATE SET
                damage_dealt = damage_dealt + excluded.damage_dealt,
                contribution_score = contribution_score + excluded.damage_dealt,
                updated_at = datetime('now')
            """,
            (boss_id, combat_id, character_id, damage, damage),
        )
        return damage

    # ------------------------------------------------------------------
    # Reading (used by BossService + presentation)
    # ------------------------------------------------------------------
    def session_contributions(self, combat_id: int) -> List[Dict]:
        """Per-character real damage of one fight session."""
        rows = DB.fetchall(
            """
            SELECT character_id, damage_dealt
              FROM boss_contributions
             WHERE combat_id = ?
             ORDER BY character_id
            """,
            (combat_id,),
        )
        return [dict(r) for r in rows]

    def session_total(self, combat_id: int) -> int:
        return sum(int(r["damage_dealt"]) for r in self.session_contributions(combat_id))

    def boss_totals(self, boss_id: int) -> List[Dict]:
        """Aggregated real damage across every fight vs a boss, desc by damage."""
        rows = DB.fetchall(
            """
            SELECT character_id, SUM(damage_dealt) AS damage
              FROM boss_contributions
             WHERE boss_id = ?
             GROUP BY character_id
             ORDER BY damage DESC, character_id
            """,
            (boss_id,),
        )
        return [dict(r) for r in rows]

    def character_total(self, boss_key: str, character_id: int) -> int:
        row = DB.fetchone(
            """
            SELECT b.id, SUM(bc.damage_dealt) AS damage
              FROM bosses b
              JOIN boss_contributions bc ON bc.boss_id = b.id
             WHERE b.boss_key = ? AND bc.character_id = ?
            """,
            (boss_key, character_id),
        )
        return int(row["damage"]) if row and row["damage"] else 0


BOSS_CONTRIBUTION_SERVICE = BossContributionService()