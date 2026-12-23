"""World Boss system (Boss phase, advanced RP).

A boss is an entry in ``NPC_TEMPLATES`` that carries a ``boss`` metadata dict
(see config/game_config.py). Every boss fight runs as a normal template-driven
PVE combat session; the combat event bus forwards every real ``DAMAGE_DEALT``
event to the boss contribution service, and finishing a session credits each
character with the damage they actually dealt (never an equal split) in the
SHARED world state (``bosses`` table). When the shared pool hits zero the boss
is defeated and pays its XEL/XP reward pool out, split proportionally to the
contributed damage across however many attempts, together with chance-based
item loot (see services/boss_loot.py) granted per contributor inside the same
atomic transaction.

Idempotency: one ``bosses`` row per catalog key; one ``boss_participants`` row
per (boss, character). XEL is minted into the ``world:bosses`` treasury once
per kill (reference ``boss:{key}:{kill_seq}:fund``) and each contributor is
then paid from it via a bankhouse transfer with the deterministic reference
``boss:{key}:{kill_seq}:{char}``; loot goes through ``boss_loot_grants`` with
``BOSS:{key}:KILL:{seq}:CHAR:{cid}:ITEM:{item_id}``, so double-paying a reward
is impossible.
"""

from typing import Any, Dict, List, Optional, Tuple

from database.database import DB
from config.game_config import (
    NPC_TEMPLATES,
    BossTier,
    BOSS_TIER_LABELS,
    BOSS_TIER_ORDER,
)
from services.logging_service import LOGGER
from services.locking import RESOURCE_LOCK
from services.combat_event_bus import COMBAT_EVENT_BUS, CombatEventType
from services.region_service import REGION_SERVICE
from services.bank_service import WORLD_BOSS_TREASURY


def boss_catalog() -> Dict[str, Dict[str, Any]]:
    """Template entries flagged with ``boss`` metadata, keyed by template id."""
    return {
        tid: dict(t)
        for tid, t in NPC_TEMPLATES.items()
        if isinstance(t, dict) and t.get("boss")
    }


class BossService:
    def _template(self, boss_key: str) -> Optional[Dict[str, Any]]:
        return boss_catalog().get(boss_key)

    def _ensure_registered(self, boss_key: str) -> Optional[Dict[str, Any]]:
        """Create the shared world row on first access (never via GM only)."""
        template = self._template(boss_key)
        if not template:
            return None
        boss_meta = template["boss"]
        DB.execute(
            """
            INSERT OR IGNORE INTO bosses
                (boss_key, name, tier, level, max_hp, current_hp, status, spawned_at)
            VALUES (?, ?, ?, ?, ?, ?, 'active', datetime('now'))
            """,
            (
                boss_key,
                template["name"],
                boss_meta["tier"],
                template["level"],
                int(boss_meta["hp_pool"]),
                int(boss_meta["hp_pool"]),
            ),
        )
        row = DB.fetchone("SELECT * FROM bosses WHERE boss_key = ?", (boss_key,))
        return dict(row) if row else None

    def get_boss(self, boss_key: str) -> Optional[Dict[str, Any]]:
        return self._ensure_registered(boss_key)

    def list_bosses(self) -> List[Dict[str, Any]]:
        """Every catalog boss joined with its current world state (auto-seeded)."""
        bosses = []
        ordered = sorted(
            boss_catalog().items(),
            key=lambda kv: BOSS_TIER_ORDER.index(kv[1]["boss"]["tier"]),
        )
        for boss_key, template in ordered:
            row = self._ensure_registered(boss_key)
            if row:
                info = dict(row)
                info["template"] = template
                info["region_locked"] = REGION_SERVICE.boss_locked(boss_key)
                bosses.append(info)
        return bosses

    def is_active(self, boss_key: str) -> bool:
        row = self.get_boss(boss_key)
        return bool(row and row["status"] == "active" and row["current_hp"] > 0)

    # ------------------------------------------------------------------
    # Spawning / GM control
    # ------------------------------------------------------------------
    @staticmethod
    def _reset_participant_claims(boss_id: int):
        """A fresh boss life means fresh rewards: wipe the per-kill claimed flag
        so a repeat kill after respawn pays XEL/XP/loot again (the economy
        ledger stays safe because reward references include kill_seq)."""
        DB.execute(
            """
            UPDATE boss_participants
               SET reward_claimed = 0, reward_xel = 0, reward_xp = 0
             WHERE boss_id = ?
            """,
            (boss_id,),
        )

    def spawn(self, boss_key: str, actor_id: int) -> Tuple[bool, str]:
        """GM: force-respawn a boss at full hp (active immediately)."""
        template = self._template(boss_key)
        if not template:
            return False, "باس یافت نشد"
        row = self.get_boss(boss_key)
        boss_meta = template["boss"]
        with RESOURCE_LOCK.locked(("boss", boss_key)):
            DB.execute(
                """
                UPDATE bosses
                   SET max_hp = ?, current_hp = ?, status = 'active',
                       spawned_at = datetime('now'), respawn_at = NULL
                 WHERE boss_key = ?
                """,
                (int(boss_meta["hp_pool"]), int(boss_meta["hp_pool"]), boss_key),
            )
            self._reset_participant_claims(row["id"])
        LOGGER.system(
            f"Boss {boss_key} spawned by {actor_id} (kill #{row['kill_count'] + 1})",
            level="INFO",
        )
        return True, "باس با سلامتی کامل ظاهر شد"

    def force_kill(self, boss_key: str, actor_id: int) -> Tuple[bool, str]:
        """GM: defeat a boss without distributing rewards (test/triage tool)."""
        row = self.get_boss(boss_key)
        if not row:
            return False, "باس یافت نشد"
        with RESOURCE_LOCK.locked(("boss", boss_key)):
            self._do_defeat(row["id"], distribute=False)
        return True, "باس (بدون پاداش) شکست خورد"

    def respawn_due_sweep(self) -> int:
        """Sweeper: activate every defeated boss whose respawn timer expired."""
        rows = DB.fetchall(
            """
            SELECT * FROM bosses
             WHERE status = 'defeated' AND respawn_at IS NOT NULL
               AND respawn_at <= datetime('now')
            """
        )
        for row in rows:
            with RESOURCE_LOCK.locked(("boss", row["boss_key"])):
                fresh = DB.fetchone(
                    "SELECT * FROM bosses WHERE id = ?", (row["id"],)
                )
                if not fresh or fresh["status"] != "defeated":
                    continue
                DB.execute(
                    """
                    UPDATE bosses
                       SET status = 'active', current_hp = max_hp,
                           spawned_at = datetime('now'), respawn_at = NULL
                     WHERE id = ?
                    """,
                    (row["id"],),
                )
                self._reset_participant_claims(row["id"])
            LOGGER.system(f"Boss {row['boss_key']} has respawned", level="INFO")
        return len(rows)

    # ------------------------------------------------------------------
    # Fights
    # ------------------------------------------------------------------
    def fight_in_progress(self, boss_key: str) -> int:
        """Number of living PVE sessions currently fighting this boss."""
        row = DB.fetchone(
            """
            SELECT COUNT(*) AS c
              FROM combat_sessions cs
             WHERE cs.session_type = 'pve' AND cs.status = 'active'
               AND EXISTS (
                    SELECT 1 FROM combat_participants cp
                     WHERE cp.session_id = cs.id AND cp.entity_type = 'npc'
                       AND cp.entity_key = ?
               )
            """,
            (boss_key,),
        )
        return row["c"] if row else 0

    def create_boss_fight(
        self,
        party_character_ids: List[int],
        boss_key: str,
        initiator_id: Optional[int] = None,
    ) -> Tuple[Optional[int], str]:
        """Open a PVE session vs the boss. One boss fight at a time per boss."""
        row = self.get_boss(boss_key)
        if not row:
            return None, "باس یافت نشد"
        ok, gate_msg = REGION_SERVICE.can_fight_boss(boss_key)
        if not ok:
            return None, gate_msg
        if row["status"] != "active":
            return None, "این باس در حال بازسازی است (defeated)"
        if row["current_hp"] <= 0:
            return None, "این باس در حال بازسازی است"
        if self.fight_in_progress(boss_key) > 0:
            return None, "نبردی با این باس از قبل در جریان است"

        from services.combat_service import COMBAT_SERVICE

        session_id = COMBAT_SERVICE.create_pve_session(
            initiator_id or (party_character_ids[0] if party_character_ids else 0),
            boss_key,
            list(party_character_ids),
        )
        if not session_id:
            return None, "ساخت نبرد باس ناموفق بود"
        return session_id, ""

    def record_finished_session(self, session_id: int) -> Optional[Dict[str, Any]]:
        """Called when a PVE session ends. Deducts the session's damage from the
        shared pool and defeats the boss (paying out) if the pool hits zero.

        Damage credit comes from boss_contributions (real, per-character DAMAGE_
        DEALT events), NOT an equal split of the session total. The pool is
        decremented by the sum of what contributors actually dealt, capped at
        what is left."""
        info = self._session_damage_info(session_id)
        if not info:
            return None
        boss_key = info["boss_key"]
        with RESOURCE_LOCK.locked(("boss", boss_key)):
            boss = DB.fetchone(
                "SELECT * FROM bosses WHERE boss_key = ?", (boss_key,)
            )
            if not boss or boss["status"] != "active" or boss["current_hp"] <= 0:
                return None

            from services.boss_contribution_service import BOSS_CONTRIBUTION_SERVICE

            contribs = BOSS_CONTRIBUTION_SERVICE.session_contributions(session_id)
            if not contribs:
                return {"damage": 0, "boss_key": boss_key}

            weights = {r["character_id"]: int(r["damage_dealt"]) for r in contribs}
            total = sum(weights.values())
            if total <= 0:
                return {"damage": 0, "boss_key": boss_key}

            credited = min(int(boss["current_hp"]), total)
            for char_id, dealt in self._split_contribution(weights, credited):
                if dealt <= 0:
                    continue
                DB.execute(
                    """
                    INSERT INTO boss_participants (boss_id, character_id, damage)
                    VALUES (?, ?, ?)
                    ON CONFLICT(boss_id, character_id)
                    DO UPDATE SET damage = damage + excluded.damage
                    """,
                    (boss["id"], char_id, int(dealt)),
                )
            if credited <= 0:
                return {"damage": 0, "boss_key": boss_key}

            new_hp = int(boss["current_hp"]) - credited
            DB.execute(
                "UPDATE bosses SET current_hp = ? WHERE id = ?",
                (max(0, new_hp), boss["id"]),
            )
            if new_hp <= 0:
                self._do_defeat(boss["id"], distribute=True)
            return {"damage": credited, "boss_key": boss_key}

    @staticmethod
    def _split_contribution(
        weights: Dict[int, int], total: int
    ) -> List[Tuple[int, int]]:
        """Allocate ``total`` credit across contributors proportionally to the
        damage they actually dealt (largest-remainder rounding so the shares sum
        exactly to ``total``)."""
        if total <= 0:
            return []
        chars = sorted(weights.keys())
        values = [max(0, int(weights[c])) for c in chars]
        wsum = sum(values)
        if wsum <= 0:
            return []
        shares = [total * v // wsum for v in values]
        remainder = total - sum(shares)
        for i in sorted(
            range(len(chars)),
            key=lambda i: (total * values[i]) % wsum,
            reverse=True,
        )[:remainder]:
            shares[i] += 1
        return [(c, s) for c, s in zip(chars, shares) if s > 0]

    def _session_damage_info(self, session_id: int) -> Optional[Dict[str, Any]]:
        participants = DB.fetchall(
            "SELECT * FROM combat_participants WHERE session_id = ? ORDER BY id",
            (session_id,),
        )
        if not participants:
            return None
        npc = None
        for p in participants:
            if (p["entity_type"] or "player") != "player":
                npc = p
                break
        if not npc or not npc["entity_key"]:
            return None
        template = self._template(npc["entity_key"])
        if not template:
            return None
        return {
            "boss_key": npc["entity_key"],
            "damage": max(0, int(npc["max_hp"])) - max(0, int(npc["current_hp"])),
            "participants": [
                {
                    "character_id": p["character_id"],
                    "is_npc": (p["entity_type"] or "player") != "player",
                    "is_active": bool(p["is_active"]),
                    "team_id": p["team_id"],
                }
                for p in participants
            ],
        }

    # ------------------------------------------------------------------
    # Defeat + rewards
    # ------------------------------------------------------------------
    def _do_defeat(self, boss_id: int, distribute: bool):
        """Mark a boss defeated, schedule respawn and pay out the reward pool.
        Caller must hold the RESOURCE_LOCK for this boss."""
        boss = DB.fetchone("SELECT * FROM bosses WHERE id = ?", (boss_id,))
        if not boss:
            return
        template = self._template(boss["boss_key"])
        boss_meta = template["boss"] if template else {}
        cooldown_minutes = int(boss_meta.get("cooldown_minutes", 0) or 0)
        DB.execute(
            """
            UPDATE bosses
               SET status = 'defeated',
                   current_hp = 0,
                   defeated_at = datetime('now'),
                   respawn_at = {0},
                   kill_count = kill_count + 1
             WHERE id = ?
            """.format("datetime('now', '+' || ? || ' minutes')" if cooldown_minutes else "NULL"),
            ([cooldown_minutes] if cooldown_minutes else []) + [boss_id],
        )

        if distribute:
            self._distribute_rewards(boss_id, boss, boss_meta)

        COMBAT_EVENT_BUS.emit(
            combat_id=0,
            event_type=CombatEventType.BOSS_DEFEATED,
            event_id="boss_defeated:{0}:{1}".format(
                boss["boss_key"], boss["kill_count"] + 1
            ),
            boss_key=boss["boss_key"],
            boss_name=template["name"] if template else boss["name"],
            kill_count=boss["kill_count"] + 1,
            contributors=[r[0] for r in DB.fetchall(
                "SELECT character_id FROM boss_participants WHERE boss_id = ?",
                (boss_id,),
            )],
        )

    def _distribute_rewards(self, boss_id: int, boss: Dict[str, Any], boss_meta: Dict[str, Any]):
        """Pay the boss reward pool (XEL + XP + rolled loot) to every
        contributor, proportionally to damage for the currency, chance-based for
        loot.  Runs inside ONE database transaction: the XEL pool is minted into
        the world treasury house (``world:bosses``) and each share is paid from
        it as a bankhouse transfer (``apply_fee=False``), alongside the XP grant,
        item drops and flag updates — they either all commit together or all
        roll back, so a crash mid-payout can never pay some contributors and not
        others."""
        from services.economy_service import ECONOMY_SERVICE, TransactionType
        from services.boss_loot import BOSS_LOOT_SERVICE, loot_reward_ref

        prize_xel = int(boss_meta.get("reward_pool_xel", 0) or 0)
        prize_xp = int(boss_meta.get("reward_pool_xp", 0) or 0)
        loot_table = boss_meta.get("loot_table") or []
        if prize_xel <= 0 and prize_xp <= 0 and not loot_table:
            return

        rows = DB.fetchall(
            "SELECT * FROM boss_participants WHERE boss_id = ? ORDER BY damage DESC",
            (boss_id,),
        )
        total = sum(int(r["damage"]) for r in rows) or 1
        kill_seq = boss["kill_count"] + 1
        contributor_ids = []

        # Bank phase: the kill's whole reward pool is minted into the world
        # treasury house and each contributor is paid from it via a real bank
        # transfer (apply_fee=False so the payout is exact). No player or admin
        # actor exists at this point, hence the permission-free ensure_house.
        treasury_char_id = None
        if prize_xel > 0:
            from services.bank_service import BANK_SERVICE
            treasury = BANK_SERVICE.ensure_house(WORLD_BOSS_TREASURY, "خزانه پاداش باس")
            if not treasury:
                LOGGER.system(
                    "Boss reward distribution failed (boss_id={0}): world treasury missing".format(boss_id),
                    level="ERROR",
                )
                return
            treasury_char_id = treasury["character_id"]

        try:
            with DB.transaction() as conn:
                cur = conn.cursor()
                funded = False
                for r in rows:
                    if r["reward_claimed"]:
                        continue
                    char_id = r["character_id"]
                    xel = prize_xel * int(r["damage"]) // total
                    xp = prize_xp * int(r["damage"]) // total

                    if xel > 0:
                        if not funded:
                            ok, msg, _bal = ECONOMY_SERVICE.deposit(
                                conn=conn,
                                character_id=treasury_char_id,
                                amount=prize_xel,
                                transaction_type=TransactionType.BOSS_REWARD,
                                reason="ثبت صندوق پاداش باس {0}".format(boss["name"]),
                                reference_id="boss:{0}:{1}:{2}:fund".format(
                                    boss["boss_key"], kill_seq, boss_id
                                ),
                                reference_type="BOSS",
                                admin_id=None,
                                metadata={"boss_key": boss["boss_key"], "kill_count": kill_seq},
                            )
                            if not ok:
                                raise RuntimeError(msg)
                            funded = True
                        ok, msg = ECONOMY_SERVICE.transfer(
                            conn=conn,
                            from_character_id=treasury_char_id,
                            to_character_id=char_id,
                            amount=xel,
                            reason="پاداش پیروزی بر باس {0}".format(boss["name"]),
                            actor_id=None,
                            reference_id="boss:{0}:{1}:{2}".format(
                                boss["boss_key"], kill_seq, char_id
                            ),
                            apply_fee=False,
                            metadata={"boss_key": boss["boss_key"], "kill_count": kill_seq},
                        )
                        if not ok:
                            raise RuntimeError(msg)

                    if xp > 0:
                        self._grant_xp_in_tx(cur, char_id, xp)

                    for item_id, quantity in BOSS_LOOT_SERVICE.roll_drops(loot_table):
                        BOSS_LOOT_SERVICE.grant_in_tx(
                            cur,
                            boss_id,
                            char_id,
                            item_id,
                            quantity,
                            loot_reward_ref(boss["boss_key"], kill_seq, char_id, item_id),
                        )

                    cur.execute(
                        """
                        UPDATE boss_participants
                           SET reward_claimed = 1, reward_xel = ?, reward_xp = ?
                         WHERE id = ?
                        """,
                        (int(xel), int(xp), r["id"]),
                    )
                    contributor_ids.append(char_id)
        except Exception as e:
            LOGGER.system(
                "Boss reward distribution failed (boss_id={0}): {1}".format(boss_id, e),
                level="ERROR",
            )
            return

        if contributor_ids:
            COMBAT_EVENT_BUS.emit(
                combat_id=0,
                event_type=CombatEventType.BOSS_REWARDED,
                event_id="boss_rewarded:{0}:{1}".format(
                    boss["boss_key"], kill_seq
                ),
                boss_key=boss["boss_key"],
                kill_count=kill_seq,
                contributors=contributor_ids,
            )

    @staticmethod
    def _grant_xp_in_tx(cur, character_id: int, amount: int):
        """Level-up replica of CHARACTER_SERVICE.add_xp on the caller's
        transaction cursor so XP, levels and points commit atomically with the
        rest of the boss payout.  Keep in sync with Character.can_level_up()."""
        from config.game_config import GAME_CONFIG

        cur.execute(
            "SELECT level, xp, unallocated_stat_points, unallocated_skill_points "
            "FROM characters WHERE id = ?",
            (character_id,),
        )
        row = cur.fetchone()
        if not row:
            raise RuntimeError("character {0} not found".format(character_id))

        level = row["level"]
        xp = row["xp"] + amount
        stat_points = row["unallocated_stat_points"]
        skill_points = row["unallocated_skill_points"]

        while xp >= GAME_CONFIG.level.xp_per_level_base * (
            level ** GAME_CONFIG.level.xp_per_level_multiplier
        ):
            xp -= int(GAME_CONFIG.level.xp_per_level_base * (
                level ** GAME_CONFIG.level.xp_per_level_multiplier
            ))
            level += 1
            stat_points += GAME_CONFIG.level.stat_points_per_level
            skill_points += GAME_CONFIG.level.skill_points_per_level

        cur.execute(
            "UPDATE characters SET level = ?, xp = ?, unallocated_stat_points = ?, "
            "unallocated_skill_points = ? WHERE id = ?",
            (level, xp, stat_points, skill_points, character_id),
        )

    # ------------------------------------------------------------------
    # Presentation
    # ------------------------------------------------------------------
    def get_bosses_status_text(self) -> str:
        lines = ["🐲 **باس‌های جهان**", ""]
        bosses = self.list_bosses()
        if not bosses:
            return "🐲 هنوز باس‌ی تعریف نشده است."
        for row in bosses:
            tier = row["tier"]
            try:
                tier_label = BOSS_TIER_LABELS.get(BossTier(tier), tier)
            except ValueError:
                tier_label = tier
            hp = row["current_hp"]
            max_hp = row["max_hp"]
            filled = int((hp / max_hp) * 10) if max_hp > 0 else 0
            bar = "▰" * filled + "▱" * (10 - filled)
            status = "⚔️ فعال" if row["status"] == "active" and hp > 0 else "💤 در حال بازسازی"
            respawn = f" (بازسازی تا {row['respawn_at']})" if row["respawn_at"] else ""
            lock_mark = " 🔒" if row.get("region_locked") else ""
            lines.append(
                "[{0}] **{1}** (سطح {2}){3}\n"
                "   HP: {4} {5}/{6}\n"
                "   {7}{8}".format(
                    tier_label, row["name"], row["level"], lock_mark,
                    bar, hp, max_hp, status, respawn,
                )
            )
            lines.append("")
        return "\n".join(lines)


BOSS_SERVICE = BossService()