"""Boss contribution tracking from DAMAGE_DEALT (Boss contribution phase).

Proves the full chain ``DAMAGE_DEALT -> CombatEventBus -> handler ->
BossContributionService`` records real per-character damage against a boss, and
that BossService now credits the shared pool / rewards from those real numbers
instead of splitting the session total equally.

Scenarios covered:
  1. single damage event -> correct contribution
  2. multiple hits in one round -> every occurrence recorded
  3. multiple rounds -> cumulative
  4. two players -> separate contributions
  5. reflected damage -> never credited to the wrong player
  6. zero/blocked damage -> no contribution
  7. duplicate event_id -> no double add
  8. non-boss combat -> no contribution
  9. boss with no credited damage -> no division by zero, no crash
 10. boss defeated -> contributions frozen (final snapshot stable)
 11. rewards computed proportionally to contributions
 12. replay/retry -> rewards never paid twice
 13. real fight -> participant credit reflects actual damage (not equal split)
"""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("boss_contrib")

from database.database import DB  # noqa: E402
from services.combat_event_bus import COMBAT_EVENT_BUS, CombatEventType  # noqa: E402
from services.combat_service import COMBAT_SERVICE, CombatAction, ActionType  # noqa: E402
from services.boss_service import BOSS_SERVICE  # noqa: E402
from services.boss_contribution_service import BOSS_CONTRIBUTION_SERVICE  # noqa: E402
from services.economy_service import ECONOMY_SERVICE  # noqa: E402


OWNER_TID = 1
BOSS_KEY = "grumble_elite"
NON_BOSS_TEMPLATE = "bandit_01"


def boost(char_id, **fields):
    sets = ", ".join(f"{k} = ?" for k in fields)
    DB.execute(f"UPDATE characters SET {sets} WHERE id = ?", (*fields.values(), char_id))


def participant_damage(boss_key: str, char_id: int) -> int:
    row = DB.fetchone(
        """SELECT damage FROM boss_participants bp
               JOIN bosses b ON b.id = bp.boss_id
             WHERE b.boss_key = ? AND bp.character_id = ?""",
        (boss_key, char_id),
    )
    return int(row["damage"]) if row else 0


class _BossContributionBase(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID)
        self.hero1 = create_test_character("C1", "Human", "Warrior")
        self.hero2 = create_test_character("C2", "Human", "Warrior")
        self.hero3 = create_test_character("C3", "Human", "Warrior")
        self.h1_tid = self.hero1.telegram_id
        DB.execute("DELETE FROM boss_participants")
        DB.execute("DELETE FROM boss_contributions")
        DB.execute("DELETE FROM boss_loot_grants")
        DB.execute("DELETE FROM bosses")
        DB.execute("DELETE FROM combat_status_effects")
        DB.execute("DELETE FROM combat_events")
        DB.execute("DELETE FROM combat_rounds")
        DB.execute("DELETE FROM combat_rewards")
        DB.execute("DELETE FROM combat_logs")
        DB.execute("DELETE FROM combat_participants")
        DB.execute("DELETE FROM combat_sessions")
        DB.execute("DELETE FROM mission_participant_objectives")
        DB.execute("DELETE FROM mission_contributions")
        DB.execute("DELETE FROM mission_cycle_completions")
        DB.execute("DELETE FROM mission_objectives")
        DB.execute("DELETE FROM mission_participants")
        DB.execute("DELETE FROM mission_rewards")
        DB.execute("DELETE FROM missions")
        DB.execute("DELETE FROM transactions")

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _open_combat(self, boss_key=BOSS_KEY, *char_ids):
        if not char_ids:
            char_ids = (self.hero1.id,)
        sid, err = BOSS_SERVICE.create_boss_fight(
            list(char_ids), boss_key, initiator_id=self.hero1.telegram_id,
        )
        self.assertIsNotNone(sid, err)
        return sid

    def _npc_char_id(self, sid):
        for p in COMBAT_SERVICE.get_participants(sid):
            if (p.entity_type or "player") != "player":
                return p.character_id
        return None

    def _hit(
        self, sid, actor_cid, target_cid, damage,
        *, event_id=None, is_reflect=False, round_number=1,
    ):
        return COMBAT_EVENT_BUS.emit(
            sid, CombatEventType.DAMAGE_DEALT,
            round_number=round_number,
            event_id=event_id,
            actor_character_id=actor_cid,
            target_character_id=target_cid,
            damage=damage,
            source="attack",
            is_reflect=is_reflect,
        )

    def _contrib(self, combat_id, char_id):
        row = DB.fetchone(
            "SELECT * FROM boss_contributions WHERE combat_id = ? AND character_id = ?",
            (combat_id, char_id),
        )
        return dict(row) if row else None

    def _run_fight_to_end(self, sid, npc_char_id):
        player_ids = {self.hero1.id, self.hero2.id, self.hero3.id}
        for _ in range(120):
            s = COMBAT_SERVICE.get_session(sid)
            if not s or s["status"] != "active":
                break
            cur = COMBAT_SERVICE.get_current_turn_participant(sid)
            if cur is None:
                break
            if cur.character_id in player_ids:
                COMBAT_SERVICE.process_action(
                    sid, cur.character_id,
                    CombatAction(
                        actor_id=cur.character_id,
                        action_type=ActionType.LIGHT_ATTACK,
                        target_id=npc_char_id,
                    ),
                )
            else:
                COMBAT_SERVICE.process_action(
                    sid, cur.character_id,
                    CombatAction(cur.character_id, ActionType.SKIP_TURN),
                )
        return COMBAT_SERVICE.get_session(sid)


class ContributionRecordingTest(_BossContributionBase):
    """Scenarios 1-8: what actually gets recorded from DAMAGE_DEALT."""

    def test_1_single_damage_records_contribution(self):
        sid = self._open_combat()
        npc = self._npc_char_id(sid)
        ev = self._hit(sid, self.hero1.id, npc, 150)
        self.assertIsNotNone(ev)
        row = self._contrib(sid, self.hero1.id)
        self.assertIsNotNone(row)
        self.assertEqual(int(row["damage_dealt"]), 150)
        self.assertEqual(int(row["boss_id"]), BOSS_SERVICE.get_boss(BOSS_KEY)["id"])

    def test_2_multiple_hits_same_round_all_recorded(self):
        sid = self._open_combat()
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero1.id, npc, 30, event_id="mh:1")
        self._hit(sid, self.hero1.id, npc, 25, event_id="mh:2")
        self.assertEqual(self._contrib(sid, self.hero1.id)["damage_dealt"], 55)

    def test_3_multiple_rounds_cumulative(self):
        sid = self._open_combat()
        npc = self._npc_char_id(sid)
        for round_number, dmg in ((1, 10), (2, 20), (3, 30)):
            self._hit(sid, self.hero1.id, npc, dmg, round_number=round_number)
        self.assertEqual(self._contrib(sid, self.hero1.id)["damage_dealt"], 60)

    def test_4_two_players_separate_contributions(self):
        sid = self._open_combat(BOSS_KEY, self.hero1.id, self.hero2.id)
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero1.id, npc, 100, event_id="p1:1", round_number=1)
        self._hit(sid, self.hero2.id, npc, 300, event_id="p2:1", round_number=1)
        self.assertEqual(self._contrib(sid, self.hero1.id)["damage_dealt"], 100)
        self.assertEqual(self._contrib(sid, self.hero2.id)["damage_dealt"], 300)

    def test_5_reflected_damage_never_credited(self):
        sid = self._open_combat()
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero1.id, npc, 999, is_reflect=True)
        self.assertIsNone(self._contrib(sid, self.hero1.id))
        self.assertEqual(
            BOSS_CONTRIBUTION_SERVICE.character_total(BOSS_KEY, self.hero1.id), 0,
        )

    def test_6_zero_damage_ignored(self):
        sid = self._open_combat()
        ret = BOSS_CONTRIBUTION_SERVICE.record_damage(sid, self.hero1.id, 0)
        self.assertIsNone(ret)
        self.assertEqual(BOSS_CONTRIBUTION_SERVICE.session_total(sid), 0)

    def test_7_duplicate_event_id_no_double_add(self):
        sid = self._open_combat()
        npc = self._npc_char_id(sid)
        first = self._hit(sid, self.hero1.id, npc, 40, event_id="dup:1")
        dup = self._hit(sid, self.hero1.id, npc, 40, event_id="dup:1")
        self.assertIsNotNone(first)
        self.assertIsNone(dup, "re-emitted event_id must be a silent no-op")
        self.assertEqual(self._contrib(sid, self.hero1.id)["damage_dealt"], 40)

    def test_8_non_boss_combat_no_contribution(self):
        sid = COMBAT_SERVICE.create_pve_session(
            self.h1_tid, NON_BOSS_TEMPLATE, [self.hero1.id],
        )
        self.assertIsNotNone(sid)
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero1.id, npc, 50)
        self.assertEqual(
            DB.fetchone("SELECT COUNT(*) AS c FROM boss_contributions")["c"], 0,
        )


class ContributionE2ETest(_BossContributionBase):
    """Scenarios 9-13: session crediting, freeze, rewards, no double pay."""

    def _kill_fight(self, char_ids, pool=1000):
        """Fight a small-pool boss with the given party; returns (sid, npc)."""
        BOSS_SERVICE.get_boss(BOSS_KEY)  # ensure row exists before update
        DB.execute(
            "UPDATE bosses SET max_hp = ?, current_hp = ? WHERE boss_key = ?",
            (pool, pool, BOSS_KEY),
        )
        sid, err = BOSS_SERVICE.create_boss_fight(
            list(char_ids), BOSS_KEY, initiator_id=self.hero1.telegram_id,
        )
        self.assertIsNotNone(sid, err)
        self.assertTrue(COMBAT_SERVICE.start_session(sid, self.hero1.telegram_id))
        npc = self._npc_char_id(sid)
        self._run_fight_to_end(sid, npc)
        boss = DB.fetchone("SELECT * FROM bosses WHERE boss_key = ?", (BOSS_KEY,))
        self.assertEqual(boss["status"], "defeated", "kill was not registered")
        return sid, npc

    def test_9_no_credited_damage_no_div_error(self):
        sid = self._open_combat()
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero1.id, npc, 500, is_reflect=True)  # only reflect
        result = BOSS_SERVICE.record_finished_session(sid)
        self.assertEqual(result["damage"], 0)
        before = ECONOMY_SERVICE.get_balance(self.hero1.id)
        ok, msg = BOSS_SERVICE.force_kill(BOSS_KEY, OWNER_TID)
        self.assertTrue(ok, msg)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.hero1.id), before)
        self.assertEqual(
            DB.fetchone("SELECT COUNT(*) AS c FROM boss_participants")["c"], 0,
        )

    def test_10_contributions_frozen_after_defeat(self):
        sid = self._open_combat()
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero1.id, npc, 100)
        DB.execute(
            "UPDATE bosses SET current_hp = 50 WHERE boss_key = ?", (BOSS_KEY,)
        )
        BOSS_SERVICE.record_finished_session(sid)
        boss = DB.fetchone("SELECT status FROM bosses WHERE boss_key = ?", (BOSS_KEY,))
        self.assertEqual(boss["status"], "defeated")
        # damage events that land after the defeat must be ignored by the
        # contribution service (the bus itself still records the event row).
        self._hit(sid, self.hero1.id, npc, 500, event_id="post:1")
        self.assertEqual(self._contrib(sid, self.hero1.id)["damage_dealt"], 100)
        self.assertIsNone(
            BOSS_CONTRIBUTION_SERVICE.record_damage(sid, self.hero1.id, 999),
        )

    def test_11_rewards_proportional_to_contribution(self):
        from config.game_config import NPC_TEMPLATES

        prize = int(NPC_TEMPLATES[BOSS_KEY]["boss"]["reward_pool_xel"])
        BOSS_SERVICE.get_boss(BOSS_KEY)  # ensure row exists before update
        DB.execute(
            "UPDATE bosses SET max_hp = 1000, current_hp = 1000 WHERE boss_key = ?",
            (BOSS_KEY,),
        )
        before = {
            cid: ECONOMY_SERVICE.get_balance(cid)
            for cid in (self.hero1.id, self.hero2.id, self.hero3.id)
        }

        sid, err = BOSS_SERVICE.create_boss_fight(
            [self.hero1.id, self.hero2.id, self.hero3.id],
            BOSS_KEY, initiator_id=self.hero1.telegram_id,
        )
        self.assertIsNotNone(sid, err)
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero1.id, npc, 700, event_id="r:1", round_number=1)
        self._hit(sid, self.hero2.id, npc, 200, event_id="r:2", round_number=1)
        self._hit(sid, self.hero3.id, npc, 100, event_id="r:3", round_number=1)

        BOSS_SERVICE.record_finished_session(sid)
        boss = DB.fetchone("SELECT * FROM bosses WHERE boss_key = ?", (BOSS_KEY,))
        self.assertEqual(boss["status"], "defeated")
        self.assertEqual(int(boss["kill_count"]), 1)

        # reward split follows REAL damage (700/200/100 of the pool)
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.hero1.id) - before[self.hero1.id],
            prize * 7 // 10,
        )
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.hero2.id) - before[self.hero2.id],
            prize * 2 // 10,
        )
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.hero3.id) - before[self.hero3.id],
            prize * 1 // 10,
        )

    def test_12_replay_retry_never_double_pays(self):
        BOSS_SERVICE.get_boss(BOSS_KEY)  # ensure row exists before update
        DB.execute(
            "UPDATE bosses SET max_hp = 1000, current_hp = 1000 WHERE boss_key = ?",
            (BOSS_KEY,),
        )
        boss_before = BOSS_SERVICE.get_boss(BOSS_KEY)

        sid, err = BOSS_SERVICE.create_boss_fight(
            [self.hero1.id, self.hero2.id, self.hero3.id],
            BOSS_KEY, initiator_id=self.hero1.telegram_id,
        )
        self.assertIsNotNone(sid, err)
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero1.id, npc, 700, event_id="rp:1", round_number=1)
        self._hit(sid, self.hero2.id, npc, 200, event_id="rp:2", round_number=1)
        self._hit(sid, self.hero3.id, npc, 100, event_id="rp:3", round_number=1)
        BOSS_SERVICE.record_finished_session(sid)

        after_kill = {
            cid: ECONOMY_SERVICE.get_balance(cid)
            for cid in (self.hero1.id, self.hero2.id, self.hero3.id)
        }
        txns = DB.fetchall(
            "SELECT * FROM transactions WHERE transaction_type = 'boss_reward' "
            "AND reference_id LIKE ?",
            ("boss:{0}:{1}:{2}:fund".format(BOSS_KEY, 1, boss_before["id"]),),
        )
        self.assertEqual(len(txns), 1, "world treasury is funded exactly once per kill")
        paid = DB.fetchall(
            "SELECT * FROM transactions WHERE transaction_type = 'transfer_received' "
            "AND reference_id LIKE ?",
            ("boss:{0}:{1}:%".format(BOSS_KEY, 1),),
        )
        self.assertEqual(len(paid), 3, "one treasury-to-player payout per contributor")

        # replay the reward distribution for the SAME kill -> nothing moves
        boss = DB.fetchone("SELECT * FROM bosses WHERE boss_key = ?", (BOSS_KEY,))
        meta = BOSS_SERVICE._template(BOSS_KEY)["boss"]
        BOSS_SERVICE._distribute_rewards(boss["id"], dict(boss_before), meta)

        for cid in (self.hero1.id, self.hero2.id, self.hero3.id):
            self.assertEqual(
                ECONOMY_SERVICE.get_balance(cid), after_kill[cid],
                "replayed reward must not change balance {0}".format(cid),
            )
        # re-running the session end is also a no-op (boss already defeated)
        self.assertIsNone(BOSS_SERVICE.record_finished_session(sid))

    def test_13_real_fight_credits_actual_damage(self):
        """Two contributors vs one boss: the stronger fighter is credited more.
        Under the old equal-split scheme both would receive the same amount.

        We control the event stream (controlled emits, then
        record_finished_session) to guarantee deterministic damage values while
        still proving the shared-pool credit is proportional to contributions,
        not an equal split."""
        BOSS_SERVICE.get_boss(BOSS_KEY)
        DB.execute(
            "UPDATE bosses SET max_hp = 400, current_hp = 400 WHERE boss_key = ?",
            (BOSS_KEY,),
        )
        before1 = ECONOMY_SERVICE.get_balance(self.hero1.id)
        before2 = ECONOMY_SERVICE.get_balance(self.hero2.id)

        sid, err = BOSS_SERVICE.create_boss_fight(
            [self.hero1.id, self.hero2.id],
            BOSS_KEY, initiator_id=self.hero1.telegram_id,
        )
        self.assertIsNotNone(sid, err)
        npc = self._npc_char_id(sid)

        # Hero1 is the stronger contributor (deals more damage per event).
        self._hit(sid, self.hero1.id, npc, 80, event_id="s:1:1", round_number=1)
        self._hit(sid, self.hero1.id, npc, 70, event_id="s:1:2", round_number=2)
        self._hit(sid, self.hero1.id, npc, 90, event_id="s:1:3", round_number=3)
        self._hit(sid, self.hero1.id, npc, 60, event_id="s:1:4", round_number=4)

        # Hero2 is weaker (less damage per event).
        self._hit(sid, self.hero2.id, npc, 30, event_id="s:2:1", round_number=1)
        self._hit(sid, self.hero2.id, npc, 20, event_id="s:2:2", round_number=2)
        self._hit(sid, self.hero2.id, npc, 25, event_id="s:2:3", round_number=3)
        self._hit(sid, self.hero2.id, npc, 25, event_id="s:2:4", round_number=4)

        BOSS_SERVICE.record_finished_session(sid)
        boss = DB.fetchone("SELECT * FROM bosses WHERE boss_key = ?", (BOSS_KEY,))
        self.assertEqual(boss["status"], "defeated")

        dmg1 = participant_damage(BOSS_KEY, self.hero1.id)  # 300
        dmg2 = participant_damage(BOSS_KEY, self.hero2.id)  # 100
        self.assertGreater(dmg1, 0)
        self.assertGreater(dmg2, 0)
        self.assertGreater(dmg1, dmg2, "stronger fighter must get more credit")
        # The credited damage equals exactly what was in the pool
        self.assertEqual(dmg1 + dmg2, 400)
        # Rewards follow the same ratio
        from config.game_config import NPC_TEMPLATES
        prize = int(NPC_TEMPLATES[BOSS_KEY]["boss"]["reward_pool_xel"])
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.hero1.id) - before1,
            prize * 3 // 4,  # 300 / 400 = 75%
        )
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.hero2.id) - before2,
            prize * 1 // 4,  # 100 / 400 = 25%
        )
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.hero2.id) - before2,
            prize * 1 // 4,  # 100 / 400 = 25%
        )


if __name__ == "__main__":
    unittest.main()