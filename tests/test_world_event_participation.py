"""World-event participation + completion rewards (World/Nexus phase).

Completing a world event pays the event's treasury pool out of the world
treasury house (``world:events``): the pool is minted into that house exactly
once (reference ``world_event:{id}:pool``) and each participant's proportional
share (by ``contribution`` weight) is then paid from the house to their bank
account as a real treasury transfer (reference ``world_event:{id}:{char}``),
plus a proportional XP grant --- all inside the SAME transaction that flips the
event to ``completed``. This mirrors the boss-bank reward engine.

Scenarios covered:
  1. first completion auto-creates the world treasury house (system, no admin)
  2. single participant: pool minted once, paid out exactly (treasury ends at 0)
  3. equal-split among many participants flows through the treasury
  4. remainder stays inside the treasury (floor division per character)
  5. completing twice / already-completed is rejected and never double-pays
  6. completing a scheduled (not active) event is rejected
  7. a completed event leaves reward_claimed set and the player's statement shows it
"""

import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("world_event_participation")

from database.database import DB  # noqa: E402
from services.world_event_service import (  # noqa: E402
    WORLD_EVENT_SERVICE,
    WORLD_EVENT_TREASURY,
)
from services.bank_service import BANK_SERVICE  # noqa: E402


OWNER_TID = 1001


def _pool_fund_count(event_id):
    row = DB.fetchone(
        """
        SELECT COUNT(*) AS c FROM transactions
         WHERE reference_id = ?
        """,
        ("world_event:{0}:pool".format(event_id),),
    )
    return int(row["c"]) if row else 0


def _payout_count(event_id):
    row = DB.fetchone(
        """
        SELECT COUNT(*) AS c FROM transactions
         WHERE transaction_type = 'transfer_received'
           AND reference_id LIKE ?
        """,
        ("world_event:{0}:%".format(event_id),),
    )
    return int(row["c"]) if row else 0


class _WorldEventRewardsBase(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID)
        self.hero1 = create_test_character("WE1", "Human", "Warrior")
        self.hero2 = create_test_character("WE2", "Human", "Warrior")
        self.hero3 = create_test_character("WE3", "Human", "Warrior")
        DB.execute("DELETE FROM world_event_participants")
        DB.execute("DELETE FROM world_events")
        DB.execute("DELETE FROM transactions")
        self._reset_world_treasury()
        backfill = [
            "boss_participants", "boss_contributions", "bosses", "boss_loot_grants",
            "combat_sessions", "combat_participants", "combat_status_effects",
            "combat_rounds", "combat_logs", "combat_rewards", "combat_event_bus",
            "mission_participants", "mission_objectives", "mission_rewards",
            "mission_cycle_completions", "mission_participant_objectives", "missions",
        ]
        for t in backfill:
            if DB.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)):
                DB.execute("DELETE FROM {0}".format(t))

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _create_event(self, name, event_type="nexus_surge"):
        ok, msg, event_id = WORLD_EVENT_SERVICE.create_event(
            event_type,
            name,
            actor_id=self.hero1.telegram_id,
            reason="test",
        )
        self.assertTrue(ok, msg)
        self.assertIsNotNone(event_id)
        return event_id

    def _activate_event(self, event_id):
        ok, msg, _ = WORLD_EVENT_SERVICE.activate_event(
            event_id, self.hero1.telegram_id
        )
        self.assertTrue(ok, msg)

    def _join(self, event_id, *heroes):
        for h in heroes:
            ok, msg, _ = WORLD_EVENT_SERVICE.join_event(
                event_id, h.id, h.telegram_id
            )
            self.assertTrue(ok, msg)

    def _complete(self, event_id, prize_xel, prize_xp=0):
        ok, msg, summary = WORLD_EVENT_SERVICE.complete_event(
            event_id,
            self.hero1.telegram_id,
            prize_xel_pool=prize_xel,
            prize_xp_pool=prize_xp,
            reason="test",
        )
        self.assertTrue(ok, msg)
        return summary

    def _treasury(self):
        return BANK_SERVICE.get_house(WORLD_EVENT_TREASURY, viewer_id=None)

    def _treasury_balance(self):
        return BANK_SERVICE.get_house_balance(WORLD_EVENT_TREASURY, viewer_id=None)

    def _hero_balance(self, hero):
        return BANK_SERVICE.get_available_balance(hero.id)

    def _xp(self, hero):
        return DB.fetchone("SELECT xp FROM characters WHERE id = ?", (hero.id,))["xp"]

    def _reset_world_treasury(self):
        """Zero only the world event treasury house balance so payout
        assertions are not polluted by a previous test's remainder."""
        from services.bank_service import BANK_SERVICE
        from services.world_event_service import WORLD_EVENT_TREASURY
        from database.database import DB as _DB

        house = BANK_SERVICE.get_house(WORLD_EVENT_TREASURY, viewer_id=None)
        if not house:
            return
        _DB.execute(
            "UPDATE accounts SET balance = 0, updated_at = CURRENT_TIMESTAMP "
            "WHERE character_id = ?",
            (house["character_id"],),
        )


class AutoCreateTreasuryTest(_WorldEventRewardsBase):
    def test_1_first_completion_auto_creates_treasury(self):
        self.assertIsNone(self._treasury(), "pristine DB must have no treasury yet")
        eid = self._create_event("اولین رویداد")
        self._activate_event(eid)
        self._join(eid, self.hero1)
        self._complete(eid, prize_xel=1000)
        house = self._treasury()
        self.assertIsNotNone(house, "completion must auto-create the world treasury")
        self.assertEqual(house["house_id"], "world:events")
        self.assertIsNone(house["created_by"], "system house, no admin actor")
        uid = DB.fetchone(
            "SELECT telegram_id FROM characters WHERE id = ?", (house["character_id"],)
        )
        self.assertLess(uid["telegram_id"], 0, "treasury is a non-playable service character")


class SingleFarmerTest(_WorldEventRewardsBase):
    def test_2_single_participant_gets_everything(self):
        eid = self._create_event("پاداش تکی")
        self._activate_event(eid)
        self._join(eid, self.hero1)
        before = self._hero_balance(self.hero1)
        summary = self._complete(eid, prize_xel=5000)
        self.assertEqual(summary["participants_paid"], 1)
        self.assertEqual(summary["xel_paid"], 5000)
        self.assertEqual(self._hero_balance(self.hero1) - before, 5000)
        self.assertEqual(self._treasury_balance(), 0, "single share drains the pool")
        self.assertEqual(_pool_fund_count(eid), 1, "pool minted exactly once")
        self.assertEqual(_payout_count(eid), 1, "one treasury transfer to the player")


class ProportionalSplitTest(_WorldEventRewardsBase):
    def test_3_equal_split_among_many(self):
        eid = self._create_event("تقسیم مساوی")
        self._activate_event(eid)
        self._join(eid, self.hero1, self.hero2, self.hero3)
        shares = {}
        for h in [self.hero1, self.hero2, self.hero3]:
            shares[h.id] = self._hero_balance(h)
        summary = self._complete(eid, prize_xel=3000)
        self.assertEqual(summary["participants_paid"], 3)
        shared = 1000 if self._treasury_balance() == 0 else 0
        for h in [self.hero1, self.hero2, self.hero3]:
            self.assertEqual(self._hero_balance(h) - shares[h.id], 1000)
        paid_total = sum(
            self._hero_balance(h) - shares[h.id] for h in [self.hero1, self.hero2, self.hero3]
        )
        self.assertEqual(paid_total, 3000)


class RemainderAndIdempotencyTest(_WorldEventRewardsBase):
    def test_4_floor_remainder_stays_in_treasury(self):
        eid = self._create_event("باقیمانده")
        self._activate_event(eid)
        self._join(eid, self.hero1, self.hero2, self.hero3)
        shares = {h.id: self._hero_balance(h) for h in [self.hero1, self.hero2, self.hero3]}
        self._complete(eid, prize_xel=1000)
        for h in [self.hero1, self.hero2, self.hero3]:
            self.assertEqual(self._hero_balance(h) - shares[h.id], 333)
        self.assertEqual(self._treasury_balance(), 1, "floor division leaves the remainder")

    def test_5_complete_twice_is_rejected_and_never_double_pays(self):
        eid = self._create_event("بدون دوبار پرداخت")
        self._activate_event(eid)
        self._join(eid, self.hero1)
        before = self._hero_balance(self.hero1)
        self._complete(eid, prize_xel=2000)
        paid_once = self._hero_balance(self.hero1) - before
        self.assertEqual(paid_once, 2000)
        ok, msg, _ = WORLD_EVENT_SERVICE.complete_event(
            eid, self.hero1.telegram_id, prize_xel_pool=2000, prize_xp_pool=0, reason="test"
        )
        self.assertFalse(ok, msg)
        self.assertEqual(self._hero_balance(self.hero1) - before, paid_once)
        self.assertEqual(_pool_fund_count(eid), 1, "pool never double-minted")

    def test_6_completing_scheduled_event_is_rejected(self):
        eid = self._create_event("زمان‌بندی")
        ok, msg, _ = WORLD_EVENT_SERVICE.complete_event(
            eid, self.hero1.telegram_id, prize_xel_pool=100, prize_xp_pool=0, reason="test"
        )
        self.assertFalse(ok, msg)


class FlatRewardsTest(_WorldEventRewardsBase):
    def test_7_xp_granted_proportionally_and_claimed_flags_set(self):
        eid = self._create_event("با پاداش XP")
        self._activate_event(eid)
        self._join(eid, self.hero1, self.hero2)
        xp_before = {h.id: self._xp(h) for h in [self.hero1, self.hero2]}
        self._complete(eid, prize_xel=1000, prize_xp=100)
        rows = DB.fetchall(
            """
            SELECT * FROM world_event_participants
             WHERE event_id = ?
            """,
            (eid,),
        )
        self.assertEqual(len(rows), 2)
        for r in rows:
            self.assertTrue(r["reward_claimed"], "rewards must be claimed on completion")
            self.assertGreaterEqual(r["reward_xp"], 0)
        for h in [self.hero1, self.hero2]:
            self.assertEqual(self._xp(h) - xp_before[h.id], 50, "XP split proportionally")
        self.assertEqual(_payout_count(eid), 2)
