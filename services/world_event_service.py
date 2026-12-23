"""World events system (World/Nexus phase).

``world_events`` rows are pure game-world set dressing tied to a region
(optional) or the whole realm. The service owns creation and cancellation:
creation always starts ``scheduled`` (a scheduler/activation flow is used to
flip it to ``active`` later); cancellation marks the row ``cancelled`` and is
rejected for already cancelled/completed events. Both mutations hold the
per-event lock and write a world log entry.
"""

import json
from typing import Any, Dict, List, Optional, Tuple

from database.database import DB
from services.locking import RESOURCE_LOCK
from services.logging_service import LOGGER
from services.region_service import REGION_SERVICE


EVENT_TYPES = {"nexus_surge", "rift_opening", "corruption_spread", "festival", "crisis"}


class WorldEventService:
    def _row(self, event_id: int) -> Optional[Dict[str, Any]]:
        row = DB.fetchone(
            "SELECT * FROM world_events WHERE id = ?", (event_id,)
        )
        return dict(row) if row else None

    def create_event(
        self,
        event_type: str,
        name: str,
        actor_id: int,
        reason: str = "",
        region_id: Optional[str] = None,
        description: Optional[str] = None,
        effects: Optional[Dict[str, Any]] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[int]]:
        """Create a scheduled world event. Returns (ok, message, event_id)."""
        event_type = (event_type or "").strip()
        name = (name or "").strip()
        if event_type not in EVENT_TYPES:
            return False, "نوع رویداد نامعتبر است", None
        if not name:
            return False, "نام رویداد الزامی است", None
        if region_id and not REGION_SERVICE.get_region(region_id):
            return False, "منطقه یافت نشد", None

        effects_json = json.dumps(effects or {}, ensure_ascii=False)
        with RESOURCE_LOCK.locked(("world_event", "new")):
            DB.execute(
                """
                INSERT INTO world_events
                    (event_type, name, description, region_id, start_time,
                     end_time, effects, status, created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'scheduled', ?)
                """,
                (
                    event_type,
                    name,
                    description,
                    region_id,
                    start_time or None,
                    end_time or None,
                    effects_json,
                    actor_id,
                ),
            )
            row = DB.fetchone(
                "SELECT id FROM world_events ORDER BY id DESC LIMIT 1"
            )
            event_id = row["id"] if row else None

        LOGGER.world(
            "World event created: {0} ({1})".format(name, event_type),
            actor_id=actor_id,
            metadata={
                "event_id": event_id,
                "event_type": event_type,
                "region": region_id,
                "reason": reason,
            },
        )
        return True, "رویداد «{0}» ثبت شد".format(name), event_id

    def cancel_event(self, event_id: int, actor_id: int, reason: str = "") -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Cancel a scheduled/active world event. Returns (ok, message, row)."""
        with RESOURCE_LOCK.locked(("world_event", event_id)):
            event = self._row(event_id)
            if not event:
                return False, "رویداد یافت نشد", None
            if event["status"] in ("cancelled", "completed"):
                return False, "رویداد از قبل لغو/تکمیل شده است", None
            DB.execute(
                """
                UPDATE world_events
                   SET status = 'cancelled',
                       end_time = datetime('now')
                 WHERE id = ?
                """,
                (event_id,),
            )
            updated = self._row(event_id)

        LOGGER.world(
            "World event cancelled: {0} ({1})".format(
                updated["name"], event["event_type"]
            ),
            actor_id=actor_id,
            metadata={"event_id": event_id, "reason": reason},
        )
        return True, "رویداد «{0}» لغو شد".format(updated["name"]), updated

    # ------------------------------------------------------------------
    # Lifecycle: activation
    # ------------------------------------------------------------------

    def activate_event(
        self, event_id: int, actor_id: int, reason: str = ""
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Flip a scheduled event to ``active``. Rejected for events that are
        already active, cancelled or completed. Holds the per-event lock and
        writes a world log entry. Returns (ok, message, row)."""
        with RESOURCE_LOCK.locked(("world_event", event_id)):
            event = self._row(event_id)
            if not event:
                return False, "رویداد یافت نشد", None
            if event["status"] != "scheduled":
                return False, "فقط رویدادهای زمان‌بندی‌شده قابل فعال‌سازی هستند", None
            DB.execute(
                """
                UPDATE world_events
                   SET status = 'active'
                 WHERE id = ?
                """,
                (event_id,),
            )
            updated = self._row(event_id)

        LOGGER.world(
            "World event activated: {0} ({1})".format(
                updated["name"], event["event_type"]
            ),
            actor_id=actor_id,
            metadata={
                "event_id": event_id,
                "event_type": event["event_type"],
                "reason": reason,
            },
        )
        return True, "رویداد «{0}» فعال شد".format(updated["name"]), updated

    # ------------------------------------------------------------------
    # Participation
    # ------------------------------------------------------------------

    def join_event(
        self, event_id: int, character_id: int, actor_id: int
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Register a character as a participant of an active event. Rejected
        when the event is not ``active`` or the character already joined
        (idempotent via the UNIQUE pair). Holds the per-event lock."""
        with RESOURCE_LOCK.locked(("world_event", event_id)):
            event = self._row(event_id)
            if not event:
                return False, "رویداد یافت نشد", None
            if event["status"] != "active":
                return False, "رویداد فعال نیست", None

            row = DB.fetchone(
                """
                SELECT id FROM world_event_participants
                 WHERE event_id = ? AND character_id = ?
                """,
                (event_id, character_id),
            )
            if row:
                return True, "قبلاً عضو این رویداد هستید", dict(self._participant_row(row["id"]) or {})

            DB.execute(
                """
                INSERT INTO world_event_participants
                    (event_id, character_id, contribution)
                VALUES (?, ?, 1)
                """,
                (event_id, character_id),
            )
            joined = dict(
                DB.fetchone(
                    """
                    SELECT * FROM world_event_participants
                     WHERE event_id = ? AND character_id = ?
                    """,
                    (event_id, character_id),
                )
            )

        LOGGER.world(
            "Character joined world event: {0} (event: {1})".format(
                joined["character_id"], event["name"]
            ),
            actor_id=actor_id,
            metadata={"event_id": event_id, "character_id": character_id},
        )
        return True, "به رویداد «{0}» پیوستید".format(event["name"]), joined

    def _participant_row(self, participant_id: int) -> Optional[Dict[str, Any]]:
        row = DB.fetchone(
            "SELECT * FROM world_event_participants WHERE id = ?", (participant_id,)
        )
        return dict(row) if row else None

    def list_participants(self, event_id: int) -> Optional[List[Dict[str, Any]]]:
        """Participants of an event ordered by contribution desc, used for the
        completion preview. Returns [] when event missing."""
        event = self._row(event_id)
        if not event:
            return None
        return [
            dict(r)
            for r in DB.fetchall(
                """
                SELECT * FROM world_event_participants
                 WHERE event_id = ?
                 ORDER BY contribution DESC
                """,
                (event_id,),
            )
        ]

    # ------------------------------------------------------------------
    # Completion + rewards
    # ------------------------------------------------------------------

    def complete_event(
        self,
        event_id: int,
        actor_id: int,
        prize_xel_pool: int = 0,
        prize_xp_pool: int = 0,
        reason: str = "",
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Complete an active world event: flips the row ``completed`` with
        end_time now. The event's treasury pool (XEL/XP, funded proportionally
        to contribution) is paid to every participant inside the SAME
        transaction that marks completion — mirroring boss ``_distribute_rewards``
        (world treasury house -> per-character share -> bank transfer + XP
        grant + reward_claimed flag). Returns (ok, message, summary)."""
        with RESOURCE_LOCK.locked(("world_event", event_id)):
            event = self._row(event_id)
            if not event:
                return False, "رویداد یافت نشد", None
            if event["status"] != "active":
                return False, "فقط رویدادهای فعال قابل تکمیل هستند", None

            parts = self.list_participants(event_id)
            total = sum(int(p["contribution"]) for p in (parts or [])) or 1

            summary = self._distribute_and_mark(
                event_id, event, parts or [], total, prize_xel_pool, prize_xp_pool
            )
            updated = self._row(event_id)

        LOGGER.world(
            "World event completed: {0} ({1})".format(
                updated["name"], event["event_type"]
            ),
            actor_id=actor_id,
            metadata={
                "event_id": event_id,
                "participants": len(parts or []),
                "reward_xel_paid": summary["xel_paid"],
                "reward_xp_paid": summary["xp_paid"],
                "reason": reason,
            },
        )
        return True, "رویداد «{0}» تکمیل شد".format(updated["name"]), summary

    def _distribute_and_mark(
        self,
        event_id: int,
        event: Dict[str, Any],
        parts: List[Dict[str, Any]],
        total: int,
        prize_xel_pool: int,
        prize_xp_pool: int,
    ) -> Dict[str, Any]:
        """Distribute the event treasury pool across participants in ONE
        transaction (treasury house -> proportional transfers + XP grants),
        then set reward_claimed on each row. Returns a summary dict."""
        from services.bank_service import BANK_SERVICE
        from services.economy_service import ECONOMY_SERVICE

        prize_xel = max(0, int(prize_xel_pool or 0))
        prize_xp = max(0, int(prize_xp_pool or 0))
        if prize_xel <= 0 and prize_xp <= 0:
            # Nothing to pay: just mark the event completed.
            with DB.transaction() as conn:
                cur = conn.cursor()
                cur.execute(
                    "UPDATE world_events SET status = 'completed', "
                    "end_time = datetime('now') WHERE id = ?",
                    (event_id,),
                )
                for p in parts:
                    cur.execute(
                        "UPDATE world_event_participants SET reward_claimed = 1 WHERE id = ?",
                        (p["id"],),
                    )
            return {"xel_paid": 0, "xp_paid": 0, "participants_paid": len(parts)}

        treasury = BANK_SERVICE.ensure_house(WORLD_EVENT_TREASURY)
        if not treasury:
            raise RuntimeError("world event treasury house not found")
        treasury_char_id = treasury["character_id"]
        payer_char_id = event["created_by"]

        xel_paid = 0
        xp_paid = 0
        participants_paid = 0

        with DB.transaction() as conn:
            cur = conn.cursor()

            # Fund the treasury pool exactly once, from the event creator.
            if prize_xel > 0:
                ok, msg, _ = ECONOMY_SERVICE.deposit(
                    conn=conn,
                    character_id=treasury_char_id,
                    amount=prize_xel,
                    reason="ثبت صندوق پاداش رویداد «{0}»".format(event["name"]),
                    reference_id="world_event:{0}:pool".format(event_id),
                    reference_type="WORLD_EVENT",
                )
                if not ok:
                    raise RuntimeError(msg)

            for p in parts:
                cid = p["character_id"]
                share = int(p["contribution"]) * prize_xel // total
                if share <= 0:
                    continue
                ok, msg = ECONOMY_SERVICE.transfer(
                    conn=conn,
                    from_character_id=treasury_char_id,
                    to_character_id=cid,
                    amount=share,
                    reason="پاداش رویداد «{0}»".format(event["name"]),
                    actor_id=None,
                    reference_id="world_event:{0}:{1}".format(event_id, cid),
                    apply_fee=False,
                )
                if not ok:
                    raise RuntimeError(msg)
                xel_paid += share
                if prize_xp > 0:
                    self._grant_xp_in_tx(cur, cid, prize_xp * p["contribution"] // total)
                cur.execute(
                    "UPDATE world_event_participants SET reward_claimed = 1, "
                    "reward_xel = ?, reward_xp = ? WHERE id = ?",
                    (share, prize_xp * p["contribution"] // total, p["id"]),
                )
                participants_paid += 1

            cur.execute(
                "UPDATE world_events SET status = 'completed', "
                "end_time = datetime('now') WHERE id = ?",
                (event_id,),
            )
            xp_paid = sum(prize_xp * int(p["contribution"]) // total for p in parts)

        return {
            "xel_paid": xel_paid,
            "xp_paid": xp_paid,
            "participants_paid": participants_paid,
        }

    @staticmethod
    def _grant_xp_in_tx(cur, character_id: int, amount: int):
        """Level-up XP grant mirroring boss_service._grant_xp_in_tx, on the
        caller's transaction cursor so XP + levels + points commit atomically
        with the payout."""
        from services.character_service import CHARACTER_SERVICE

        row = cur.execute(
            "SELECT level, xp, unallocated_stat_points, unallocated_skill_points "
            "FROM characters WHERE id = ?",
            (character_id,),
        ).fetchone()
        if not row:
            return
        level = row[0]
        xp = row[1] + amount
        stat_points = row[2]
        skill_points = row[3]
        while xp >= 200 * (level ** 2):
            xp -= int(200 * (level ** 2))
            level += 1
            stat_points += 漏
        cur.execute(
            "UPDATE characters SET level = ?, xp = ?, unallocated_stat_points = ?, "
            "unallocated_skill_points = ? WHERE id = ?",
            (level, xp, stat_points, skill_points, character_id),
        )


WORLD_EVENT_TREASURY = "world:events"
WORLD_EVENT_SERVICE = WorldEventService()


WORLD_EVENT_SERVICE = WorldEventService()