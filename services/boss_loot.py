"""Boss loot drops (Boss reward/loot phase).

Each catalog boss carries an optional ``loot_table`` inside its ``boss``
metadata (see config/game_config.py): a list of
``{"item_id", "chance", "min_qty", "max_qty"}`` entries. When a boss is
defeated, every contributor who dealt damage gets an independent roll per loot
entry; a successful roll grants ``randint(min_qty, max_qty)`` of that item with
a seedable RNG (injected as ``rng``, a ``random.Random``).

Every grant is recorded in ``boss_loot_grants`` with the deterministic
reference ``BOSS:<key>:KILL:<seq>:CHAR:<cid>:ITEM:<item_id>`` — inserted on the
same transaction cursor as the XEL/XP shares — so the whole payout is atomic
and a repeated distribution can never double-grant a drop.
"""

import random
from typing import Any, Dict, List, Optional, Tuple

from database.database import DB
from services.logging_service import LOGGER


def loot_reward_ref(boss_key: str, kill_seq: int, character_id: int, item_id: str) -> str:
    return "BOSS:{0}:KILL:{1}:CHAR:{2}:ITEM:{3}".format(
        boss_key, kill_seq, character_id, item_id
    )


class BossLootService:
    def __init__(self, rng: Optional[random.Random] = None):
        self._rng = rng if rng is not None else random.Random()

    def roll_drops(self, loot_table: List[Dict[str, Any]]) -> List[Tuple[str, int]]:
        """Roll every loot entry once, independently. Returns [(item_id, qty)].
        Entries with no item, a non-positive chance or non-positive max quantity
        are skipped; a roll below chance yields nothing."""
        drops: List[Tuple[str, int]] = []
        for entry in loot_table:
            item_id = entry.get("item_id")
            if not item_id:
                continue
            chance = float(entry.get("chance", 1.0) or 0.0)
            if chance <= 0:
                continue
            if self._rng.random() >= chance:
                continue
            max_qty = int(entry.get("max_qty", 1) or 0)
            if max_qty <= 0:
                continue
            min_qty = max(1, int(entry.get("min_qty", 1) or 0))
            quantity = self._rng.randint(min_qty, max_qty)
            if quantity <= 0:
                continue
            drops.append((item_id, quantity))
        return drops

    def grant_in_tx(
        self,
        cur,
        boss_id: int,
        character_id: int,
        item_id: str,
        quantity: int,
        reward_ref: str,
    ) -> int:
        """Grant one rolled drop on the caller's transaction cursor (mirrors
        mission_service stacking semantics) and record it in boss_loot_grants.
        Returns the quantity actually added to the inventory (0 when the drop
        was already recorded for this (boss kill, character, item))."""
        cur.execute("SELECT 1 FROM boss_loot_grants WHERE reward_ref = ?", (reward_ref,))
        if cur.fetchone():
            return 0
        cur.execute("SELECT stackable, max_stack FROM items WHERE id = ?", (item_id,))
        item = cur.fetchone()
        if not item:
            raise RuntimeError(f"item {item_id} not found")
        stackable = bool(item["stackable"])
        if not stackable:
            quantity = 1

        cur.execute(
            """
            SELECT * FROM inventories
             WHERE character_id = ? AND item_id = ? AND is_equipped = 0 AND slot IS NULL
            """,
            (character_id, item_id),
        )
        existing = cur.fetchone()

        if existing and stackable:
            new_qty = min(existing["quantity"] + quantity, item["max_stack"])
            cur.execute(
                "UPDATE inventories SET quantity = ? WHERE id = ?",
                (new_qty, existing["id"]),
            )
            granted = new_qty - existing["quantity"]
        else:
            if existing and not stackable:
                raise RuntimeError(f"non-stackable item {item_id} already owned")
            cur.execute(
                """
                INSERT INTO inventories
                    (character_id, item_id, quantity, slot, is_equipped, durability, max_durability)
                VALUES (?, ?, ?, NULL, 0, ?, ?)
                """,
                (character_id, item_id, quantity,
                 item["max_stack"] if stackable else 100, 100),
            )
            granted = quantity

        cur.execute(
            """
            INSERT INTO boss_loot_grants
                (boss_id, character_id, item_id, quantity, reward_ref, granted_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (boss_id, character_id, item_id, granted, reward_ref),
        )
        LOGGER.inventory(
            "Boss loot granted: {0} x{1}".format(item_id, granted),
            actor_id=character_id,
            target_type="inventory",
            target_id=str(character_id),
            metadata={"boss_id": boss_id, "item_id": item_id,
                      "quantity": granted, "reward_ref": reward_ref},
        )
        return granted

    def character_loot(self, character_id: int) -> List[Dict[str, Any]]:
        return [dict(r) for r in DB.fetchall(
            """
            SELECT g.*, b.boss_key, b.name AS boss_name, i.name AS item_name
              FROM boss_loot_grants g
              JOIN bosses b ON b.id = g.boss_id
              JOIN items i ON i.id = g.item_id
             WHERE g.character_id = ?
             ORDER BY g.granted_at DESC
            """,
            (character_id,),
        )]

    def boss_loot_history(self, boss_key: str) -> List[Dict[str, Any]]:
        row = DB.fetchone("SELECT * FROM bosses WHERE boss_key = ?", (boss_key,))
        if not row:
            return []
        return [dict(r) for r in DB.fetchall(
            """
            SELECT g.*, c.name AS character_name, i.name AS item_name
              FROM boss_loot_grants g
              JOIN characters c ON c.id = g.character_id
              JOIN items i ON i.id = g.item_id
             WHERE g.boss_id = ?
             ORDER BY g.granted_at DESC
            """,
            (row["id"],),
        )]


BOSS_LOOT_SERVICE = BossLootService()