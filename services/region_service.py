"""Region system (World/Nexus phase, region hub).

Regions are pure game-world set dressing bound to the boss progression: every
catalog region (config/game_config.py -> REGION_CATALOG) is lazily seeded into
the ``regions`` table on first access — the same auto-registration pattern as
bosses — and carries its own ``boss_key`` gating boss.

Progress is a linear, boss-gated chain:

  * order 0 is always accessible ("the Nexus Outskirts");
  * a region unlocks *permanently* when the previous region's boss has been
    defeated at least once (``bosses.kill_count >= 1``);
  * a boss whose region is locked cannot be fought (services/boss_service.py
    refuses the fight).

Accessibility is derived from boss defeat state, never stored as truth; the
``is_accessible`` column is kept in sync only as a materialized cache so direct
DB reads stay consistent. Nothing here mutates boss state, so RegionService has
no dependency on the boss/combat services (BossService may import this one).
"""

from typing import Any, Dict, List, Optional, Tuple

from database.database import DB
from config.game_config import REGION_CATALOG, NPC_TEMPLATES
from services.locking import RESOURCE_LOCK
from services.logging_service import LOGGER


THREAT_LEVELS = {"safe", "low", "medium", "high", "extreme"}


class RegionService:
    def _template(self, region_key: str) -> Optional[Dict[str, Any]]:
        return REGION_CATALOG.get(region_key)

    # ------------------------------------------------------------------
    # Registration / queries
    # ------------------------------------------------------------------
    def _ensure_registered(self, region_key: str) -> Optional[Dict[str, Any]]:
        """Create the shared world row on first access (never via GM only)."""
        template = self._template(region_key)
        if not template:
            return None
        DB.execute(
            """
            INSERT OR IGNORE INTO regions
                (id, name, description, nexus_activity, corruption_level,
                 threat_level, population, controlling_faction, is_accessible)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (
                region_key,
                template["name"],
                template.get("description"),
                int(template.get("nexus_activity", 0)),
                int(template.get("corruption_level", 0)),
                template.get("threat_level", "safe"),
                int(template.get("population", 0)),
                template.get("controlling_faction"),
            ),
        )
        row = DB.fetchone("SELECT * FROM regions WHERE id = ?", (region_key,))
        return dict(row) if row else None

    def get_region(self, region_key: str) -> Optional[Dict[str, Any]]:
        return self._ensure_registered(region_key)

    def ordered_catalog(self) -> List[Tuple[str, Dict[str, Any]]]:
        return sorted(
            REGION_CATALOG.items(),
            key=lambda kv: int(kv[1].get("order", 0)),
        )

    def list_regions(self) -> List[Dict[str, Any]]:
        """Every catalog region joined with its current world state, ordered by
        progression chain (``order``)."""
        regions = []
        for region_key, template in self.ordered_catalog():
            row = self._ensure_registered(region_key)
            if not row:
                continue
            info = dict(row)
            info["template"] = template
            info["order"] = int(template.get("order", 0))
            info["is_accessible"] = 1 if self.is_region_accessible(region_key) else 0
            regions.append(info)
        return regions

    def region_key_for_boss(self, boss_key: str) -> Optional[str]:
        """The catalog region whose gating boss is ``boss_key`` (if any)."""
        for key, template in REGION_CATALOG.items():
            if template.get("boss_key") == boss_key:
                return key
        return None

    # ------------------------------------------------------------------
    # Progression gate
    # ------------------------------------------------------------------
    def _region_by_order(self, order: int) -> Optional[Dict[str, Any]]:
        for _key, template in self.ordered_catalog():
            if int(template.get("order", 0)) == order:
                return dict(template)
        return None

    def gating_boss_key(self, region_key: str) -> Optional[str]:
        """The boss whose defeat unlocks THIS region: the boss of the previous
        chain link. order 0 has no gating boss (always accessible)."""
        template = self._template(region_key)
        if not template:
            return None
        order = int(template.get("order", 0))
        if order <= 0:
            return None
        prev = self._region_by_order(order - 1)
        return prev.get("boss_key") if prev else None

    def _boss_kill_count(self, boss_key: str) -> int:
        if not boss_key:
            return 0
        row = DB.fetchone(
            "SELECT kill_count FROM bosses WHERE boss_key = ?", (boss_key,)
        )
        return int(row["kill_count"]) if row else 0

    def _materialize_access(self, region_key: str, accessible: bool):
        DB.execute(
            """
            UPDATE regions
               SET is_accessible = ?, updated_at = datetime('now')
             WHERE id = ?
            """,
            (1 if accessible else 0, region_key),
        )

    def set_region_nexus_state(
        self,
        region_key: str,
        actor_id: int = None,
        nexus_activity: Optional[int] = None,
        corruption_level: Optional[int] = None,
        threat_level: Optional[str] = None,
        reason: str = "",
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Update a region's world/Nexus state. Only the provided fields change.

        nexus_activity / corruption_level must be ints in [0, 100]; threat_level
        must be one of ``THREAT_LEVELS``. Returns (ok, message, detail) where
        detail carries the full before/after region state.
        """
        with RESOURCE_LOCK.locked(("region", region_key)):
            return self._set_region_nexus_state_locked(
                region_key, actor_id, nexus_activity,
                corruption_level, threat_level, reason,
            )

    def _set_region_nexus_state_locked(
        self,
        region_key: str,
        actor_id: int,
        nexus_activity: Optional[int],
        corruption_level: Optional[int],
        threat_level: Optional[str],
        reason: str,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        region = self.get_region(region_key)
        if not region:
            return False, "منطقه یافت نشد", {}

        if nexus_activity is not None:
            try:
                nexus_activity = int(nexus_activity)
            except (TypeError, ValueError):
                return False, "فعالیت نکسوس نامعتبر است", {}
            if not (0 <= nexus_activity <= 100):
                return False, "فعالیت نکسوس باید بین ۰ تا ۱۰۰ باشد", {}

        if corruption_level is not None:
            try:
                corruption_level = int(corruption_level)
            except (TypeError, ValueError):
                return False, "سطح فساد نامعتبر است", {}
            if not (0 <= corruption_level <= 100):
                return False, "سطح فساد باید بین ۰ تا ۱۰۰ باشد", {}

        if threat_level is not None:
            if threat_level not in THREAT_LEVELS:
                return False, "سطح تهدید نامعتبر است", {}

        before = {
            "nexus_activity": int(region["nexus_activity"] or 0),
            "corruption_level": int(region["corruption_level"] or 0),
            "threat_level": region["threat_level"] or "safe",
        }

        if nexus_activity is not None or corruption_level is not None or threat_level is not None:
            set_parts = []
            values = []
            if nexus_activity is not None:
                set_parts.append("nexus_activity = ?")
                values.append(nexus_activity)
            if corruption_level is not None:
                set_parts.append("corruption_level = ?")
                values.append(corruption_level)
            if threat_level is not None:
                set_parts.append("threat_level = ?")
                values.append(threat_level)
            values.append(region_key)
            DB.execute(
                "UPDATE regions SET {0}, updated_at = datetime('now') WHERE id = ?".format(
                    ", ".join(set_parts)
                ),
                tuple(values),
            )

        updated = self.get_region(region_key)
        after = {
            "nexus_activity": int(updated["nexus_activity"] or 0),
            "corruption_level": int(updated["corruption_level"] or 0),
            "threat_level": updated["threat_level"] or "safe",
        }

        LOGGER.world(
            "Region {0} Nexus state -> {1}".format(region_key, after),
            actor_id=actor_id,
            metadata={
                "region": region_key,
                "before": before,
                "after": after,
                "reason": reason,
            },
        )

        return True, "وضعیت نکسوس {0} به‌روزرسانی شد".format(
            updated["name"] or region_key
        ), {"before": before, "after": after}

    def is_region_accessible(self, region_key: str) -> bool:
        """Chain rule: order 0 is free; any later region unlocks permanently
        once the previous region's boss was defeated at least once. Unknown
        regions are never accessible."""
        if not self._template(region_key):
            return False
        self._ensure_registered(region_key)
        gating = self.gating_boss_key(region_key)
        accessible = gating is None or self._boss_kill_count(gating) >= 1
        self._materialize_access(region_key, accessible)
        return accessible

    def can_fight_boss(self, boss_key: str) -> Tuple[bool, str]:
        """May a player open a fight vs ``boss_key``? A boss bound to a locked
        region is refused with a Persian reason; unbound bosses stay fightable."""
        region_key = self.region_key_for_boss(boss_key)
        if not region_key:
            return True, ""
        if not self.is_region_accessible(region_key):
            gating = self.gating_boss_key(region_key)
            prev_name = NPC_TEMPLATES.get(gating, {}).get("name") if gating else "باس پیشین"
            return False, "🔒 باس در منطقه‌ای قفل است؛ ابتدا «{0}» را شکست بده".format(prev_name)
        return True, ""

    def boss_locked(self, boss_key: str) -> bool:
        region_key = self.region_key_for_boss(boss_key)
        return bool(region_key) and not self.is_region_accessible(region_key)

    # ------------------------------------------------------------------
    # Presentation
    # ------------------------------------------------------------------
    def _boss_snapshot(self, boss_key: str) -> Optional[Dict[str, Any]]:
        if not boss_key:
            return None
        return DB.fetchone(
            """
            SELECT boss_key, name, status, current_hp, max_hp
              FROM bosses WHERE boss_key = ?
            """,
            (boss_key,),
        )

    def _boss_name(self, boss_key: str) -> str:
        if not boss_key:
            return "—"
        template = NPC_TEMPLATES.get(boss_key)
        if template and isinstance(template, dict):
            return template.get("name", boss_key)
        row = self._boss_snapshot(boss_key)
        return row["name"] if row else boss_key

    def get_regions_status_text(self) -> str:
        lines = ["🗺 **مناطق جهان (World)**", ""]
        for region in self.list_regions():
            boss_key = region["template"].get("boss_key")
            accessible = bool(region["is_accessible"])
            lock_mark = "" if accessible else " 🔒"
            lines.append(
                "**{0}**{1} (منطقه‌ی {2})".format(
                    region["name"], lock_mark, int(region["order"]) + 1
                )
            )
            desc = (region["description"] or "").replace("\n", " ")
            if desc:
                lines.append("   {0}".format(desc))
            lines.append(
                "   اختیار: {0} · تهدید: {1} · فساد {2}/100".format(
                    region["controlling_faction"] or "—",
                    region["threat_level"],
                    region["corruption_level"],
                )
            )
            boss_name = self._boss_name(boss_key)
            if not accessible:
                gating = self.gating_boss_key(region["id"])
                prev_name = self._boss_name(gating)
                lines.append(
                    "   ⚔️ باس: {0} — برای باز شدن، «{1}» را شکست بده".format(
                        boss_name, prev_name
                    )
                )
            else:
                snap = self._boss_snapshot(boss_key)
                if snap and snap["status"] == "active" and snap["current_hp"] > 0:
                    lines.append(
                        "   ⚔️ باس: {0} ({1}/{2})".format(
                            boss_name, snap["current_hp"], snap["max_hp"]
                        )
                    )
                else:
                    lines.append("   ⚔️ باس: {0} — در حال بازسازی".format(boss_name))
            lines.append("")
        return "\n".join(lines)

    def get_nexus_status_text(self) -> str:
        lines = [
            "🌌 **مقاومت نکسوس**",
            "",
            "هر منطقه با شکست باسش، منطقه‌ی بعدی را باز می‌کند؛ فعالیت نکسوس",
            "خشم این عالم را در هر منطقه نشان می‌دهد.",
            "",
        ]
        for region in self.list_regions():
            activity = int(region["nexus_activity"] or 0)
            filled = int(activity / 10)
            bar = "▰" * filled + "▱" * (10 - filled)
            icon = "🟢" if region["is_accessible"] else "🔒"
            lines.append(
                "{0} {1} — فعالیت نکسوس: {2} {3}%".format(
                    icon, region["name"], bar, activity
                )
            )
        lines.append("")
        lines.append("برای جزییات و نبرد باس‌ها: /boss")
        return "\n".join(lines)


REGION_SERVICE = RegionService()