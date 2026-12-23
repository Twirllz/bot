"""Bank-reward integration for world bosses (Bank phase).

Every boss kill pays its XEL pool OUT OF the world treasury house
(``world:bosses``): the full ``reward_pool_xel`` is minted into that house once
per kill (reference ``boss:{key}:{kill_seq}:{boss_id}:fund``, BOSS_REWARD) and
each contributor's proportional share is then paid from the house to their
account as a real bankhouse transfer (``apply_fee=False``, reference
``boss:{key}:{kill_seq}:{char}``) — all inside the same atomic payout
transaction.

Scenarios covered:
  1. first kill auto-creates the world treasury house (system, no admin)
  2. single contributor: pool minted once, paid out exactly (treasury ends at 0)
  3. proportional splits flow through the treasury as fee-less transfers
  4. rounded shares leave the leftover inside the treasury
  5. replay/retry never double-mints or double-pays
  6. a kill without an XEL pool does not touch the treasury at all
  7. the boss reward shows up in the player's bank statement
"""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("boss_bank")

from config.game_config import NPC_TEMPLATES  # noqa: E402
from database.database import DB  # noqa: E402
from services.combat_event_bus import COMBAT_EVENT_BUS, CombatEventType  # noqa: E402
from services.combat_service import COMBAT_SERVICE  # noqa: E402
from services.boss_service import BOSS_SERVICE, WORLD_BOSS_TREASURY  # noqa: E402
from services.bank_service import BANK_SERVICE  # noqa: E402
from services.economy_service import ECONOMY_SERVICE  # noqa: E402


OWNER_TID = 1
BOSS_KEY = "grumble_elite"
PRIZE_XEL = int(NPC_TEMPLATES[BOSS_KEY]["boss"]["reward_pool_xel"])


class _BossBankBase(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID)
        self.hero1 = create_test_character("BB1", "Human", "Warrior")
        self.hero2 = create_test_character("BB2", "Human", "Warrior")
        self.hero3 = create_test_character("BB3", "Human", "Warrior")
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
    def _seeded_boss(self, max_hp=1000):
        BOSS_SERVICE.get_boss(BOSS_KEY)  # ensure the row exists
        DB.execute(
            "UPDATE bosses SET max_hp = ?, current_hp = ? WHERE boss_key = ?",
            (max_hp, max_hp, BOSS_KEY),
        )
        return BOSS_SERVICE.get_boss(BOSS_KEY)

    def _open_fight(self, *char_ids):
        cids = list(char_ids) or [self.hero1.id]
        sid, err = BOSS_SERVICE.create_boss_fight(
            cids, BOSS_KEY, initiator_id=self.hero1.telegram_id,
        )
        self.assertIsNotNone(sid, err)
        return sid

    def _npc_char_id(self, sid):
        for p in COMBAT_SERVICE.get_participants(sid):
            if (p.entity_type or "player") != "player":
                return p.character_id
        return None

    def _hit(self, sid, actor_cid, target_cid, damage, event_id, round_number=1):
        COMBAT_EVENT_BUS.emit(
            sid, CombatEventType.DAMAGE_DEALT,
            round_number=round_number,
            event_id=event_id,
            actor_character_id=actor_cid,
            target_character_id=target_cid,
            damage=damage,
            source="attack",
        )

    def _kill_single(self, max_hp=1000):
        boss = self._seeded_boss(max_hp)
        sid = self._open_fight(self.hero1.id)
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero1.id, npc, max_hp, event_id="k:1")
        BOSS_SERVICE.record_finished_session(sid)
        return boss

    def _kill_shared(self, damages):
        self._seeded_boss(sum(dmg for _, dmg in damages))
        sid = self._open_fight(self.hero1.id, self.hero2.id, self.hero3.id)
        npc = self._npc_char_id(sid)
        for i, (cid, dmg) in enumerate(damages):
            self._hit(sid, cid, npc, dmg, event_id="s:{0}".format(i))
        BOSS_SERVICE.record_finished_session(sid)

    def _treasury(self):
        return BANK_SERVICE.get_house(WORLD_BOSS_TREASURY, viewer_id=None)

    def _treasury_balance(self):
        return BANK_SERVICE.get_house_balance(WORLD_BOSS_TREASURY, viewer_id=None)

    def _funding_count(self, boss_id):
        return DB.fetchone(
            "SELECT COUNT(*) AS c FROM transactions WHERE transaction_type = 'boss_reward' "
            "AND reference_id LIKE ?",
            ("boss:{0}:1:{1}:fund".format(BOSS_KEY, boss_id),),
        )["c"]

    def _payout_count(self):
        return DB.fetchone(
            "SELECT COUNT(*) AS c FROM transactions WHERE transaction_type = 'transfer_received' "
            "AND reference_id LIKE ?",
            ("boss:{0}:1:%".format(BOSS_KEY),),
        )["c"]


class AutoCreateTest(_BossBankBase):
    """Runs first in the module: the DB has no treasury yet, so this proves the
    very first boss kill creates the world treasury house on its own."""

    def test_1_first_kill_auto_creates_treasury(self):
        self.assertIsNone(self._treasury(), "pristine DB must have no treasury yet")
        self._kill_single()
        house = self._treasury()
        self.assertIsNotNone(house, "boss kill must auto-create the world treasury")
        self.assertEqual(house["house_id"], "world:bosses")
        self.assertIsNone(house["created_by"], "system house, no admin actor")
        uid = DB.fetchone(
            "SELECT telegram_id FROM characters WHERE id = ?", (house["character_id"],)
        )
        self.assertLess(uid["telegram_id"], 0, "treasury is a non-playable service character")

    def test_2_single_contributor_full_payout(self):
        treasure_before = self._treasury_balance()
        xel_before = ECONOMY_SERVICE.get_balance(self.hero1.id)
        self._kill_single()
        boss = DB.fetchone("SELECT * FROM bosses WHERE boss_key = ?", (BOSS_KEY,))
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.hero1.id) - xel_before,
            PRIZE_XEL, "single contributor receives the whole pool",
        )
        self.assertEqual(
            self._treasury_balance() - treasure_before,
            0, "pool is paid out in full, treasury ends at zero",
        )
        self.assertEqual(self._funding_count(boss["id"]), 1, "pool minted exactly once")
        self.assertEqual(self._payout_count(), 1, "one house transfer to the player")


class NoPoolNoTreasuryTest(_BossBankBase):
    def test_1_zero_pool_never_touches_treasury(self):
        boss_before = self._seeded_boss(1000)
        sid = self._open_fight(self.hero1.id)
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero1.id, npc, 500, event_id="z:1")
        boss_row = DB.fetchone("SELECT * FROM bosses WHERE boss_key = ?", (BOSS_KEY,))
        funding_before = self._funding_count(boss_row["id"])
        treasure_before = self._treasury_balance()

        zero_meta = {"reward_pool_xel": 0, "reward_pool_xp": 0, "loot_table": []}
        BOSS_SERVICE._distribute_rewards(boss_row["id"], dict(boss_before), zero_meta)

        self.assertEqual(self._funding_count(boss_row["id"]), funding_before)
        self.assertEqual(self._treasury_balance(), treasure_before)
        self.assertEqual(len(DB.fetchall("SELECT * FROM boss_participants WHERE reward_claimed = 1")), 0,
                         "nothing claimed for a pool-less kill")


class ProportionalSplitTest(_BossBankBase):
    def test_1_shares_flow_through_treasury(self):
        treasure_before = self._treasury_balance()
        before = {
            cid: ECONOMY_SERVICE.get_balance(cid)
            for cid in (self.hero1.id, self.hero2.id, self.hero3.id)
        }
        self._kill_shared([(self.hero1.id, 700), (self.hero2.id, 200), (self.hero3.id, 100)])
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.hero1.id) - before[self.hero1.id],
            PRIZE_XEL * 7 // 10,
        )
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.hero2.id) - before[self.hero2.id],
            PRIZE_XEL * 2 // 10,
        )
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.hero3.id) - before[self.hero3.id],
            PRIZE_XEL * 1 // 10,
        )
        self.assertEqual(self._treasury_balance() - treasure_before, 0)
        self.assertEqual(self._payout_count(), 3)


class ReplayIdempotencyTest(_BossBankBase):
    def test_1_replay_never_double_mints_or_pays(self):
        boss_before = BOSS_SERVICE.get_boss(BOSS_KEY)
        self._kill_single()
        boss = DB.fetchone("SELECT * FROM bosses WHERE boss_key = ?", (BOSS_KEY,))
        after_kill = {cid: ECONOMY_SERVICE.get_balance(cid) for cid in (self.hero1.id, self.hero2.id, self.hero3.id)}
        funding_before = self._funding_count(boss["id"])
        payout_before = self._payout_count()
        treasure_before = self._treasury_balance()

        meta = BOSS_SERVICE._template(BOSS_KEY)["boss"]
        BOSS_SERVICE._distribute_rewards(boss["id"], dict(boss_before), meta)

        for cid in (self.hero1.id, self.hero2.id, self.hero3.id):
            self.assertEqual(
                ECONOMY_SERVICE.get_balance(cid), after_kill[cid],
                "replayed reward must not change balance {0}".format(cid),
            )
        self.assertEqual(self._funding_count(boss["id"]), funding_before)
        self.assertEqual(self._payout_count(), payout_before)
        self.assertEqual(self._treasury_balance(), treasure_before)


class RoundingLeftoverTest(_BossBankBase):
    def test_1_rounding_leftover_stays_in_treasury(self):
        treasure_before = self._treasury_balance()
        # 3000 XEL across 2000 HP: 1498 + 1000 + 501 = 2999, so 1 XEL stays.
        self._kill_shared([(self.hero1.id, 999), (self.hero2.id, 667), (self.hero3.id, 334)])
        self.assertGreater(self._treasury_balance() - treasure_before, 0)
        self.assertEqual(self._treasury_balance() - treasure_before, 1)


class BankStatementTest(_BossBankBase):
    def test_1_reward_visible_in_player_statement(self):
        self._kill_single()
        stmt = BANK_SERVICE.get_statement(self.hero1.id, viewer_id=self.h1_tid)
        refs = [r["reference_id"] or "" for r in stmt]
        self.assertTrue(
            any(ref.startswith("boss:{0}:1:".format(BOSS_KEY)) for ref in refs),
            "bank statement must expose the boss payout reference",
        )
        self.assertTrue(
            any("باس" in (r.get("reason") or "") for r in stmt),
            "bank statement reason names the boss reward",
        )
        history = BANK_SERVICE.get_transaction_history(self.hero1.id, viewer_id=self.h1_tid)
        refs2 = [r["reference_id"] or "" for r in history]
        self.assertTrue(
            any(ref.startswith("boss:{0}:1:".format(BOSS_KEY)) for ref in refs2),
            "transaction history shows the boss house transfer",
        )


if __name__ == "__main__":
    unittest.main()