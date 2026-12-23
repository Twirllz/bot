"""Rift and Nexarian system (World/Nexus phase, physical flows).

Rifts are physical tears in reality tied to specific regions; nexarians are
corrupted creatures spawned from those rifts. Both are catalog-driven and
lazy-seeded — rift templates (RIFT_CATALOG) are inserted into the ``rifts``
table on first access (INSERT OR IGNORE with composite idempotency), and
nexarian species (NEXARIAN_CATALOG) are spawned dynamically by the rift
service when players examine a region.

Regional corruption accumulates from rift activity and influences the
nexarian threat level. Rifts carry a lifecycle: active → stabilizing → closed
→ sealed; the status is managed by the service (close/seal commands) and
can be used to gate region-specific events or quests.
"""

import json
import random
from typing import Any, Dict, List, Optional, Tuple

from database.database import DB
from config.game_config import RIFT_CATALOG, NEXARIAN_CATALOG
from services.region_service import REGION_SERVICE


class RiftService:
    def _template(self, rift_key: str) -> Optional[Dict[str, Any]]:
        return RIFT_CATALOG.get(rift_key)

    # ------------------------------------------------------------------
    # Rift registration
    # ------------------------------------------------------------------
    def _region_has_rifts(self, region_key: str) -> bool:
        row = DB.fetchone(
            "SELECT COUNT(*) AS c FROM rifts WHERE region_id = ?",
            (region_key,),
        )
        return bool(row and row["c"] > 0)

    def seed_rifts(self, region_key: str) -> List[Dict[str, Any]]:
        """Seed this region's catalog rifts (no-op if already seeded)."""
        if not REGION_SERVICE.get_region(region_key):
            return []
        if self._region_has_rifts(region_key):
            return self.get_rifts(region_key)
        templates = [
            (key, tmpl) for key, tmpl in RIFT_CATALOG.items()
            if tmpl.get("region_key") == region_key
        ]
        for rift_key, tmpl in templates:
            DB.execute(
                """
                INSERT OR IGNORE INTO rifts
                    (region_id, name, size, activity_level,
                     corruption_output, nexarian_spawn_rate, status)
                VALUES (?, ?, ?, ?, ?, ?, 'active')
                """,
                (
                    region_key,
                    tmpl["name"],
                    int(tmpl.get("size", 1)),
                    int(tmpl.get("activity_level", 50)),
                    int(tmpl.get("corruption_output", 10)),
                    float(tmpl.get("nexarian_spawn_rate", 0.1)),
                ),
            )
        return self.get_rifts(region_key)

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------
    def get_rifts(self, region_key: str) -> List[Dict[str, Any]]:
        rows = DB.fetchall(
            "SELECT * FROM rifts WHERE region_id = ? ORDER BY id",
            (region_key,),
        )
        return [dict(r) for r in rows]

    def get_rift(self, rift_id: int) -> Optional[Dict[str, Any]]:
        row = DB.fetchone("SELECT * FROM rifts WHERE id = ?", (rift_id,))
        return dict(row) if row else None

    def get_nexarians(self, rift_id: int) -> List[Dict[str, Any]]:
        rows = DB.fetchall(
            "SELECT * FROM nexarians WHERE rift_id = ? ORDER BY id",
            (rift_id,),
        )
        return [dict(r) for r in rows]

    def get_nexarian(self, nexarian_id: int) -> Optional[Dict[str, Any]]:
        row = DB.fetchone(
            "SELECT * FROM nexarians WHERE id = ?", (nexarian_id,)
        )
        return dict(row) if row else None

    # ------------------------------------------------------------------
    # Nexarian spawning
    # ------------------------------------------------------------------
    def spawn_nexarians(
        self,
        rift_id: int,
        count: int = 1,
        rng: Optional[random.Random] = None,
    ) -> List[Dict[str, Any]]:
        """Spawn nexarian creatures from a rift. Returns newly created rows."""
        rift = self.get_rift(rift_id)
        if not rift or rift["status"] != "active":
            return []

        rng = rng or random.Random()
        pool = list(NEXARIAN_CATALOG.items())
        weights = [t.get("threat_rarity", 1) for _, t in pool]
        spawned = []

        for _ in range(max(0, count)):
            species_key, tmpl = rng.choices(pool, weights=weights, k=1)[0]
            corruption = max(0, min(100, int(rng.gauss(
                tmpl["base_stats"]["corruption"], 10
            ))))
            is_corrupted = 1 if corruption > 40 else 0
            stage = 1 + (corruption // 30)

            DB.execute(
                """
                INSERT INTO nexarians
                    (name, species, original_race, corruption_level,
                     evolution_stage, is_corrupted, abilities, stats,
                     behavior, threat_level, last_seen_region, rift_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tmpl["name"],
                    tmpl["species"],
                    tmpl["original_race"],
                    corruption,
                    stage,
                    is_corrupted,
                    json.dumps(tmpl["abilities"]),
                    json.dumps(tmpl["base_stats"]),
                    tmpl["behavior"],
                    tmpl["threat_level"],
                    rift["region_id"],
                    rift_id,
                ),
            )
            row = DB.fetchone("SELECT * FROM nexarians ORDER BY id DESC LIMIT 1")
            if row:
                spawned.append(dict(row))

        DB.execute(
            """
            UPDATE rifts
               SET last_activity = datetime('now')
             WHERE id = ?
            """,
            (rift_id,),
        )
        return spawned

    # ------------------------------------------------------------------
    # Regional corruption
    # ------------------------------------------------------------------
    def region_corruption(self, region_key: str) -> int:
        """Sum of corruption_output across all active rifts in a region."""
        row = DB.fetchone(
            """
            SELECT COALESCE(SUM(corruption_output), 0) AS total
              FROM rifts
             WHERE region_id = ? AND status = 'active'
            """,
            (region_key,),
        )
        return int(row["total"]) if row else 0

    def region_nexarian_count(self, region_key: str) -> int:
        """Total nexarian population in this region (all rifts)."""
        row = DB.fetchone(
            """
            SELECT COUNT(*) AS c
              FROM nexarians n
              JOIN rifts r ON r.id = n.rift_id
             WHERE r.region_id = ?
            """,
            (region_key,),
        )
        return int(row["c"]) if row else 0

    # ------------------------------------------------------------------
    # Rift lifecycle
    # ------------------------------------------------------------------
    def close_rift(self, rift_id: int) -> Tuple[bool, str]:
        rift = self.get_rift(rift_id)
        if not rift:
            return False, "شکاف یافت نشد"
        if rift["status"] in ("closed", "sealed"):
            return False, "شکاف از قبل بسته/مهر شده"
        DB.execute(
            """
            UPDATE rifts
               SET status = 'closed', last_activity = datetime('now')
             WHERE id = ?
            """,
            (rift_id,),
        )
        return True, "شکاف {0} بسته شد".format(rift["name"])

    def seal_rift(self, rift_id: int) -> Tuple[bool, str]:
        rift = self.get_rift(rift_id)
        if not rift:
            return False, "شکاف یافت نشد"
        if rift["status"] == "sealed":
            return False, "شکاف از قبل مهر شده"
        DB.execute(
            """
            UPDATE rifts
               SET status = 'sealed', last_activity = datetime('now')
             WHERE id = ?
            """,
            (rift_id,),
        )
        return True, "شکاف {0} مهر شد".format(rift["name"])

    # ------------------------------------------------------------------
    # Presentation
    # ------------------------------------------------------------------
    def _rift_status_icon(self, status: str) -> str:
        return {"active": "🌀", "stabilizing": "〰️", "closed": "⚫", "sealed": "🔒"}.get(status, "❓")

    def get_rifts_status_text(self, region_key: str) -> str:
        rifts = self.get_rifts(region_key)
        if not rifts:
            return "🌀 شکافی در این منطقه وجود ندارد."
        lines = ["🌀 **شکاف‌های {0}**".format(region_key), ""]
        for rift in rifts:
            icon = self._rift_status_icon(rift["status"])
            lines.append(
                "{0} **{1}** (اندازه {2})\n"
                "   فعالیت: {3}/100 · فساد خروجی: {4} · وضعیت: {5}".format(
                    icon, rift["name"], rift["size"],
                    rift["activity_level"], rift["corruption_output"],
                    rift["status"],
                )
            )
            lines.append("")
        corruption = self.region_corruption(region_key)
        nex_count = self.region_nexarian_count(region_key)
        lines.append("فساد کل: {0} · نکسارین‌ها: {1}".format(corruption, nex_count))
        return "\n".join(lines)

    def get_rift_overview_text(self) -> str:
        """Global overview of all rifts across all regions."""
        from config.game_config import REGION_CATALOG

        lines = ["🌀 **نمای کلی شکاف‌ها و نکسارین‌ها**", ""]
        for region_key in sorted(REGION_CATALOG.keys()):
            self.seed_rifts(region_key)
            rifts = self.get_rifts(region_key)
            if not rifts:
                continue
            active = sum(1 for r in rifts if r["status"] == "active")
            corruption = self.region_corruption(region_key)
            nex_count = self.region_nexarian_count(region_key)
            lines.append(
                "**{0}** — شکاف‌ها: {1}/{2} · فساد: {3} · نکسارین: {4}".format(
                    REGION_CATALOG[region_key]["name"],
                    active, len(rifts), corruption, nex_count,
                )
            )
            for rift in rifts:
                icon = self._rift_status_icon(rift["status"])
                lines.append(
                    "  {0} {1} (فعالیت {2}/100)".format(
                        icon, rift["name"], rift["activity_level"]
                    )
                )
            lines.append("")
        return "\n".join(lines)


RIFT_SERVICE = RiftService()