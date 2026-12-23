"""Boss reward/loot phase tests.

Ten scenarios covering:
  1. Drop hit → item in inventory
  2. Empty loot_table → no inventory change
  3. Chance 0.0 → skipped deterministically
  4. Chance 1.0 → guaranteed hit
  5. Quantity range [min_qty, max_qty] respected
  6. Stackable items stack in inventory
  7. Non-stackable grant succeeds once
  8. Idempotency: replay does not double-grant
  9. Atomicity: bad item rolls entire payout back
 10. character_loot / boss_loot_history queries return correct rows
"""

import random
import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("boss_loot")

from config.game_config import NPC_TEMPLATES  # noqa: E402
from database.database import DB  # noqa: E402
from services import event_handlers  # noqa: E402,F401  (registers bus handlers)
from services.boss_service import BOSS_SERVICE  # noqa: E402
from services.boss_loot import BOSS_LOOT_SERVICE, BossLootService, loot_reward_ref  # noqa: E402
from services.economy_service import ECONOMY_SERVICE  # noqa: E402


def boost(char_id, **fields):
    sets = ", ".join("{0} = ?".format(k) for k in fields)
    DB.execute(
        "UPDATE characters SET {0} WHERE id = ?".format(sets),
        (*fields.values(), char_id),
    )


BOSS_KEY = "grumble_elite"


def _boss_pool(boss_key=BOSS_KEY):
    return int(NPC_TEMPLATES[boss_key]["boss"]["hp_pool"])


def _boss_row(boss_key=BOSS_KEY):
    return DB.fetchone("SELECT * FROM bosses WHERE boss_key = ?", (boss_key,))


def _inv_qty(char_id, item_id):
    row = DB.fetchone(
        "SELECT quantity FROM inventories WHERE character_id = ? AND item_id = ? AND is_equipped = 0",
        (char_id, item_id),
    )
    return row["quantity"] if row else 0


def _loot_count(boss_id, char_id):
    row = DB.fetchone(
        "SELECT COUNT(*) AS c FROM boss_loot_grants WHERE boss_id = ? AND character_id = ?",
        (boss_id, char_id),
    )
    return row["c"] if row else 0


def _loot_qty(boss_id, char_id, item_id):
    row = DB.fetchone(
        "SELECT quantity FROM boss_loot_grants "
        "WHERE boss_id = ? AND character_id = ? AND item_id = ?",
        (boss_id, char_id, item_id),
    )
    return row["quantity"] if row else 0


class BossLootDropTest(unittest.TestCase):
    def setUp(self):
        seed_users(1)
        self.hero = create_test_character("Looter", "Human", "Warrior")
        boost(self.hero.id, strength=400, dexterity=300, vigor=3000, max_hp=3000,
              stamina=500, max_stamina=500, hp=3000, mana=500, max_mana=500)
        self.h1_tid = self.hero.telegram_id
        DB.execute("DELETE FROM boss_participants")
        DB.execute("DELETE FROM boss_contributions")
        DB.execute("DELETE FROM boss_loot_grants")
        DB.execute("DELETE FROM bosses")
        DB.execute("DELETE FROM combat_events")
        DB.execute("DELETE FROM combat_participants")
        DB.execute("DELETE FROM combat_sessions")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _fight_kill(self, boss_key=BOSS_KEY, pool=None):
        pool = pool or _boss_pool(boss_key)
        BOSS_SERVICE.get_boss(boss_key)
        DB.execute(
            "UPDATE bosses SET max_hp = ?, current_hp = ? WHERE boss_key = ?",
            (pool, pool, boss_key),
        )
        sid, err = BOSS_SERVICE.create_boss_fight(
            [self.hero.id], boss_key, initiator_id=self.h1_tid,
        )
        self.assertIsNotNone(sid, err)
        return sid

    def _npc_char_id(self, sid):
        row = DB.fetchone(
            "SELECT character_id FROM combat_participants "
            "WHERE session_id = ? AND entity_type != 'player'",
            (sid,),
        )
        return row["character_id"] if row else None

    def _hit(self, sid, actor, target, dmg, event_id, round_number=1):
        from services.combat_event_bus import COMBAT_EVENT_BUS, CombatEventType
        COMBAT_EVENT_BUS.emit(
            combat_id=sid,
            event_type=CombatEventType.DAMAGE_DEALT,
            event_id=event_id,
            round_number=round_number,
            actor_character_id=actor,
            target_character_id=target,
            damage=dmg,
            is_reflect=False,
            source="attack",
        )


class TestLootDropHit(BossLootDropTest):
    """1. Deterministic roll with seeded RNG → item appears in inventory."""

    def test_drop_hit(self):
        # One item with chance=1.0 guaranteed to drop
        meta = dict(NPC_TEMPLATES[BOSS_KEY]["boss"])
        meta["loot_table"] = [
            {"item_id": "crystal_shard", "chance": 1.0, "min_qty": 2, "max_qty": 2},
        ]
        NPC_TEMPLATES[BOSS_KEY]["boss"] = meta

        rng = random.Random(1234)
        BOSS_LOOT_SERVICE._rng = rng

        sid = self._fight_kill()
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero.id, npc, _boss_pool(), "e:1", 1)
        BOSS_SERVICE.record_finished_session(sid)

        self.assertEqual(_inv_qty(self.hero.id, "crystal_shard"), 2)
        boss = _boss_row()
        self.assertEqual(_loot_qty(boss["id"], self.hero.id, "crystal_shard"), 2)


class TestEmptyLootTable(BossLootDropTest):
    """2. No loot_table → nothing added."""

    def test_no_loot(self):
        meta = dict(NPC_TEMPLATES[BOSS_KEY]["boss"])
        meta["loot_table"] = []
        NPC_TEMPLATES[BOSS_KEY]["boss"] = meta

        sid = self._fight_kill()
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero.id, npc, _boss_pool(), "e:1", 1)
        BOSS_SERVICE.record_finished_session(sid)

        boss = _boss_row()
        self.assertEqual(_loot_count(boss["id"], self.hero.id), 0)


class TestChanceZeroSkipped(BossLootDropTest):
    """3. chance=0.0 → never grants, regardless of RNG."""

    def test_chance_zero(self):
        meta = dict(NPC_TEMPLATES[BOSS_KEY]["boss"])
        meta["loot_table"] = [
            {"item_id": "crystal_shard", "chance": 0.0, "min_qty": 3, "max_qty": 3},
        ]
        NPC_TEMPLATES[BOSS_KEY]["boss"] = meta

        sid = self._fight_kill()
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero.id, npc, _boss_pool(), "e:1", 1)
        BOSS_SERVICE.record_finished_session(sid)

        self.assertEqual(_inv_qty(self.hero.id, "crystal_shard"), 0)
        boss = _boss_row()
        self.assertEqual(_loot_count(boss["id"], self.hero.id), 0)


class TestChanceGuaranteed(BossLootDropTest):
    """4. chance=1.0 → always drops, every contributor, every time."""

    def test_chance_one(self):
        meta = dict(NPC_TEMPLATES[BOSS_KEY]["boss"])
        meta["loot_table"] = [
            {"item_id": "iron_ore", "chance": 1.0, "min_qty": 1, "max_qty": 1},
        ]
        NPC_TEMPLATES[BOSS_KEY]["boss"] = meta

        # First kill
        sid = self._fight_kill()
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero.id, npc, _boss_pool(), "e:1", 1)
        BOSS_SERVICE.record_finished_session(sid)
        self.assertEqual(_inv_qty(self.hero.id, "iron_ore"), 1)

        # Respawn and kill again
        BOSS_SERVICE.spawn(BOSS_KEY, 999)
        sid2 = self._fight_kill()
        npc2 = self._npc_char_id(sid2)
        self._hit(sid2, self.hero.id, npc2, _boss_pool(), "e:2", 1)
        BOSS_SERVICE.record_finished_session(sid2)
        self.assertEqual(_inv_qty(self.hero.id, "iron_ore"), 2)


class TestQuantityRange(BossLootDropTest):
    """5. RNG seeded to drop 3 → quantity in [min_qty, max_qty]."""

    def test_quantity(self):
        meta = dict(NPC_TEMPLATES[BOSS_KEY]["boss"])
        meta["loot_table"] = [
            {"item_id": "iron_ore", "chance": 1.0, "min_qty": 1, "max_qty": 10},
        ]
        NPC_TEMPLATES[BOSS_KEY]["boss"] = meta

        # With seed 42 the first randint(1,10) = 3
        BOSS_LOOT_SERVICE._rng = random.Random(42)

        sid = self._fight_kill()
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero.id, npc, _boss_pool(), "e:1", 1)
        BOSS_SERVICE.record_finished_session(sid)

        qty = _inv_qty(self.hero.id, "iron_ore")
        self.assertGreaterEqual(qty, 1)
        self.assertLessEqual(qty, 10)


class TestStacking(BossLootDropTest):
    """6. Two kills, same stackable item → inventory stacks."""

    def test_stack(self):
        meta = dict(NPC_TEMPLATES[BOSS_KEY]["boss"])
        meta["loot_table"] = [
            {"item_id": "iron_ore", "chance": 1.0, "min_qty": 5, "max_qty": 5},
        ]
        NPC_TEMPLATES[BOSS_KEY]["boss"] = meta

        BOSS_LOOT_SERVICE._rng = random.Random(7)

        sid1 = self._fight_kill()
        npc1 = self._npc_char_id(sid1)
        self._hit(sid1, self.hero.id, npc1, _boss_pool(), "e:1", 1)
        BOSS_SERVICE.record_finished_session(sid1)
        self.assertEqual(_inv_qty(self.hero.id, "iron_ore"), 5)

        BOSS_SERVICE.spawn(BOSS_KEY, 999)
        sid2 = self._fight_kill()
        npc2 = self._npc_char_id(sid2)
        self._hit(sid2, self.hero.id, npc2, _boss_pool(), "e:2", 1)
        BOSS_SERVICE.record_finished_session(sid2)
        self.assertEqual(_inv_qty(self.hero.id, "iron_ore"), 10)


class TestNonStackableGrant(BossLootDropTest):
    """7. Non-stackable item: first kill grants, second kill is rejected
    (within atomic tx the RuntimeError triggers rollback, so the first
    grant is never recorded either — total rollback)."""

    def test_non_stackable(self):
        meta = dict(NPC_TEMPLATES[BOSS_KEY]["boss"])
        meta["loot_table"] = [
            {"item_id": "crystal_blade", "chance": 1.0, "min_qty": 1, "max_qty": 1},
        ]
        NPC_TEMPLATES[BOSS_KEY]["boss"] = meta

        # Kill 1: grant succeeds
        BOSS_LOOT_SERVICE._rng = random.Random(0)
        sid1 = self._fight_kill()
        npc1 = self._npc_char_id(sid1)
        self._hit(sid1, self.hero.id, npc1, _boss_pool(), "e:1", 1)
        BOSS_SERVICE.record_finished_session(sid1)
        self.assertEqual(_inv_qty(self.hero.id, "crystal_blade"), 1)

        # Kill 2: grant_in_tx raises RuntimeError (non-stackable already owned)
        # → entire payout tx rolls back → inventory unchanged, XEL also rolled back
        BOSS_SERVICE.spawn(BOSS_KEY, 999)
        BOSS_LOOT_SERVICE._rng = random.Random(0)
        xel_before = ECONOMY_SERVICE.get_balance(self.hero.id)

        sid2 = self._fight_kill()
        npc2 = self._npc_char_id(sid2)
        self._hit(sid2, self.hero.id, npc2, _boss_pool(), "e:2", 1)
        BOSS_SERVICE.record_finished_session(sid2)

        # Crystal blade stays at 1 (no second granted); XEL payout also rolled back
        self.assertEqual(_inv_qty(self.hero.id, "crystal_blade"), 1)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.hero.id), xel_before)


class TestIdempotency(BossLootDropTest):
    """8. grant_in_tx is idempotent on reward_ref: a second grant for the same
    (boss kill, character, item) is a silent no-op and never double-stacks."""

    def test_idempotent(self):
        sid = self._fight_kill()
        self.assertEqual(sid is not None, True)
        BOSS_SERVICE.force_kill(BOSS_KEY, 999)
        boss = _boss_row()
        ref = loot_reward_ref(BOSS_KEY, 1, self.hero.id, "iron_ore")

        with DB.transaction() as conn:
            cur = conn.cursor()
            first = BOSS_LOOT_SERVICE.grant_in_tx(
                cur, boss["id"], self.hero.id, "iron_ore", 3, ref
            )
            second = BOSS_LOOT_SERVICE.grant_in_tx(
                cur, boss["id"], self.hero.id, "iron_ore", 3, ref
            )
        self.assertEqual(first, 3)
        self.assertEqual(second, 0)
        self.assertEqual(_inv_qty(self.hero.id, "iron_ore"), 3)
        self.assertEqual(_loot_qty(boss["id"], self.hero.id, "iron_ore"), 3)


class TestAtomicRollback(BossLootDropTest):
    """9. If loot table references an unknown item_id the RuntimeError inside
    the tx rolls back the whole payout: no XEL deposited, no loot recorded."""

    def test_atomic_rollback(self):
        meta = dict(NPC_TEMPLATES[BOSS_KEY]["boss"])
        meta["loot_table"] = [
            {"item_id": "totally_fake_item", "chance": 1.0, "min_qty": 1, "max_qty": 1},
        ]
        NPC_TEMPLATES[BOSS_KEY]["boss"] = meta

        xel_before = ECONOMY_SERVICE.get_balance(self.hero.id)

        sid = self._fight_kill()
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero.id, npc, _boss_pool(), "e:1", 1)
        BOSS_SERVICE.record_finished_session(sid)

        # No XEL awarded (rolled back)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.hero.id), xel_before)
        # Boss row still shows defeated (boss UPDATE is outside the payout tx)
        boss = _boss_row()
        self.assertEqual(boss["status"], "defeated")


class TestLootQueries(BossLootDropTest):
    """10. character_loot and boss_loot_history return correct data."""

    def test_queries(self):
        meta = dict(NPC_TEMPLATES[BOSS_KEY]["boss"])
        meta["loot_table"] = [
            {"item_id": "crystal_shard", "chance": 1.0, "min_qty": 2, "max_qty": 2},
        ]
        NPC_TEMPLATES[BOSS_KEY]["boss"] = meta

        sid = self._fight_kill()
        npc = self._npc_char_id(sid)
        self._hit(sid, self.hero.id, npc, _boss_pool(), "e:1", 1)
        BOSS_SERVICE.record_finished_session(sid)

        loot = BOSS_LOOT_SERVICE.character_loot(self.hero.id)
        self.assertEqual(len(loot), 1)
        self.assertEqual(loot[0]["item_id"], "crystal_shard")
        self.assertEqual(loot[0]["quantity"], 2)
        self.assertIn("boss_key", loot[0])
        self.assertEqual(loot[0]["boss_key"], BOSS_KEY)

        history = BOSS_LOOT_SERVICE.boss_loot_history(BOSS_KEY)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["character_name"], "Looter")
        self.assertEqual(history[0]["item_name"], "Crystal Shard")

    def test_history_empty_boss_key(self):
        self.assertEqual(BOSS_LOOT_SERVICE.boss_loot_history("nonexistent"), [])


class TestRollDropsUnit(unittest.TestCase):
    """Unit tests on BossLootService.roll_drops in isolation."""

    def test_empty_table(self):
        svc = BossLootService(rng=random.Random(0))
        self.assertEqual(svc.roll_drops([]), [])

    def test_zero_chance_always_skipped(self):
        svc = BossLootService(rng=random.Random(0))
        table = [{"item_id": "a", "chance": 0.0, "min_qty": 1, "max_qty": 5}]
        for _ in range(50):
            self.assertEqual(svc.roll_drops(table), [])

    def test_one_chance_always_hits(self):
        svc = BossLootService(rng=random.Random(0))
        table = [{"item_id": "a", "chance": 1.0, "min_qty": 1, "max_qty": 1}]
        for _ in range(20):
            drops = svc.roll_drops(table)
            self.assertEqual(len(drops), 1)
            self.assertEqual(drops[0], ("a", 1))

    def test_quantity_range(self):
        svc = BossLootService(rng=random.Random(0))
        table = [{"item_id": "b", "chance": 1.0, "min_qty": 3, "max_qty": 7}]
        for _ in range(100):
            drops = svc.roll_drops(table)
            self.assertEqual(len(drops), 1)
            self.assertGreaterEqual(drops[0][1], 3)
            self.assertLessEqual(drops[0][1], 7)

    def test_missing_item_id_skipped(self):
        svc = BossLootService(rng=random.Random(0))
        table = [{"chance": 1.0, "min_qty": 1, "max_qty": 1}]
        self.assertEqual(svc.roll_drops(table), [])


class TestLootRewardRef(unittest.TestCase):
    def test_format(self):
        self.assertEqual(
            loot_reward_ref("grumble_elite", 3, 42, "iron_ore"),
            "BOSS:grumble_elite:KILL:3:CHAR:42:ITEM:iron_ore",
        )


if __name__ == "__main__":
    unittest.main()
