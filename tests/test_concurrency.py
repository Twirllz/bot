"""Phase 3 / C0.7 concurrency tests.

A burst of threads is fired at a single shared resource and the outcome must
be exactly the same as if the requests had been serialized:

* last shop stock -> exactly one buyer succeeds
* item stack -> exactly `quantity` removals succeed
* consumable -> consumed exactly once
* character creation -> exactly one character per Telegram user
* mission reward -> granted exactly once
* XP -> no lost updates
* transfers -> never overdrawn, deterministic success count
* combat double-click -> exactly one action executes

The assertion "exactly N succeeded" is the canary: without the per-resource
locks, check-then-act races let several requests pass the same guard and the
success count (or the DB quantity) drifts.
"""

import threading
import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character, reset_accounts

setup_isolated_db("concurrency")

from config.game_config import Race, Specialization  # noqa: E402
from services.combat_service import (  # noqa: E402
    COMBAT_SERVICE, CombatSessionType, CombatAction, ActionType,
)
from services.mission_service import (  # noqa: E402
    MISSION_SERVICE, MissionStatus, MissionDifficulty,
)
from services.shop_service import SHOP_SERVICE  # noqa: E402
from services.economy_service import ECONOMY_SERVICE, TransactionType  # noqa: E402
from services.inventory_service import INVENTORY_SERVICE  # noqa: E402
from services.character_service import CHARACTER_SERVICE  # noqa: E402
from database.database import DB  # noqa: E402


def run_concurrently(threads: int, fn) -> list:
    """Run `fn` on `threads` threads launched simultaneously (barrier)."""
    barrier = threading.Barrier(threads)
    results = [None] * threads
    errors = []

    def worker(i):
        try:
            barrier.wait(timeout=30)
            results[i] = fn()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    workers = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(threads)]
    for t in workers:
        t.start()
    for t in workers:
        t.join(timeout=90)
    if errors:
        raise errors[0]
    return results


class ShopConcurrencyTest(unittest.TestCase):
    SHOP = "general_store"
    ITEM = "iron_ore"
    PRICE = 25

    def setUp(self):
        self.char = create_test_character("Conc_Shop")
        self.cid = self.char.id
        ECONOMY_SERVICE.add_money(self.cid, 100000, TransactionType.ADMIN_ADD, "conc setup")
        DB.execute(
            """
            INSERT INTO shop_items (shop_id, item_id, price, stock, is_available)
            VALUES (?, ?, ?, 1, 1)
            ON CONFLICT(shop_id, item_id) DO UPDATE SET price = excluded.price, stock = excluded.stock
            """,
            (self.SHOP, self.ITEM, self.PRICE),
        )

    def item_id(self):
        return DB.fetchone(
            "SELECT id FROM shop_items WHERE shop_id = ? AND item_id = ?",
            (self.SHOP, self.ITEM),
        )["id"]

    def stock(self):
        return DB.fetchone(
            "SELECT stock FROM shop_items WHERE shop_id = ? AND item_id = ?",
            (self.SHOP, self.ITEM),
        )["stock"]

    def owned_qty(self):
        owned = [i for i in INVENTORY_SERVICE.get_inventory(self.cid) if i.item_id == self.ITEM]
        return sum(i.quantity for i in owned)

    def test_last_stock_goes_to_exactly_one_buyer(self):
        balance_before = ECONOMY_SERVICE.get_balance(self.cid)
        results = run_concurrently(16, lambda: SHOP_SERVICE.buy_item(self.cid, self.SHOP, self.item_id(), 1))
        successes = sum(1 for ok, _ in results if ok)

        self.assertEqual(successes, 1, [r for r in results if r[1]])
        self.assertEqual(self.stock(), 0)
        self.assertEqual(self.owned_qty(), 1)
        self.assertEqual(ECONOMY_SERVICE.get_balance(self.cid), balance_before - self.PRICE)


class InventoryConcurrencyTest(unittest.TestCase):
    ITEM = "iron_ore"

    def setUp(self):
        self.char = create_test_character("Conc_Inv")
        self.cid = self.char.id
        ok, _ = INVENTORY_SERVICE.add_item(self.cid, self.ITEM, 5)
        self.assertTrue(ok)

    def owned_qty(self):
        owned = [i for i in INVENTORY_SERVICE.get_inventory(self.cid) if i.item_id == self.ITEM]
        return sum(i.quantity for i in owned)

    def test_concurrent_removals_never_oversell(self):
        results = run_concurrently(20, lambda: INVENTORY_SERVICE.remove_item(self.cid, self.ITEM, 1))
        successes = sum(1 for ok, _ in results if ok)
        self.assertEqual(successes, 5)
        self.assertEqual(self.owned_qty(), 0)

    def test_consumable_used_exactly_once(self):
        ok, _ = INVENTORY_SERVICE.add_item(self.cid, "healing_potion_small", 1)
        self.assertTrue(ok)
        CHARACTER_SERVICE.modify_combat_state(self.cid, hp_delta=-40, reason="test")
        hp_after_damage = CHARACTER_SERVICE.get_character(self.cid).combat_state.hp
        inv_id = [i.id for i in INVENTORY_SERVICE.get_inventory(self.cid) if i.item_id == "healing_potion_small"][0]

        results = run_concurrently(16, lambda: INVENTORY_SERVICE.use_consumable(self.cid, inv_id))
        successes = sum(1 for ok, _ in results if ok)

        self.assertEqual(successes, 1, [r for r in results if r[1]])
        # Exactly one potion was consumed: HP rose by a single 50-point heal.
        # A double-use would hit 150 (clamped) instead of hp_after_damage + 50.
        self.assertEqual(CHARACTER_SERVICE.get_character(self.cid).combat_state.hp, hp_after_damage + 50)
        self.assertEqual(self.owned_potion_count(), 0)

    def owned_potion_count(self):
        owned = [i for i in INVENTORY_SERVICE.get_inventory(self.cid) if i.item_id == "healing_potion_small"]
        return sum(i.quantity for i in owned)


class CharacterConcurrencyTest(unittest.TestCase):
    def test_concurrent_create_yields_single_character(self):
        tid = 77001
        seed_users(tid)
        race = next(r for r in Race if r.value == "Human")
        spec = next(s for s in Specialization if s.value == "Warrior")

        results = run_concurrently(
            12,
            lambda: CHARACTER_SERVICE.create_character(tid, "OnlyOne", race, spec) is not None,
        )
        self.assertEqual(sum(1 for r in results if r), 1)
        count = DB.fetchone("SELECT COUNT(*) as cnt FROM characters WHERE telegram_id = ?", (tid,))
        self.assertEqual(count["cnt"], 1)
        self.assertIsNotNone(CHARACTER_SERVICE.get_active_character(tid))

    def test_concurrent_add_xp_no_lost_updates(self):
        self.char = create_test_character("Conc_XP")
        results = run_concurrently(20, lambda: CHARACTER_SERVICE.add_xp(self.char.id, 2, self.char.id))
        self.assertTrue(all(ok for ok, _, _ in results))
        updated = CHARACTER_SERVICE.get_character(self.char.id)
        self.assertEqual(updated.xp, 40)


class EconomyConcurrencyTest(unittest.TestCase):
    def test_concurrent_transfers_never_overdraw(self):
        sender = create_test_character("Conc_TxS")
        sender_tid = DB.fetchone(
            "SELECT telegram_id FROM characters WHERE id = ?", (sender.id,)
        )["telegram_id"]
        recipients = [create_test_character(f"Conc_TxR{i}") for i in range(10)]
        reset_accounts(sender.id, *[r.id for r in recipients])
        DB.execute("UPDATE accounts SET balance = 100 WHERE character_id = ?", (sender.id,))

        idx = [0]
        def fire():
            i = idx[0]
            idx[0] += 1
            return ECONOMY_SERVICE.transfer(
                sender.id, recipients[i % 10].id, 10, "conc test", actor_id=sender_tid
            )[0]

        results = run_concurrently(20, fire)
        successes = sum(1 for r in results if r)
        # 100 XEL / 10 XEL per transfer (fee int(10*0.01)=0) -> exactly 10.
        self.assertEqual(successes, 10)

        sender_balance = DB.fetchone(
            "SELECT balance FROM accounts WHERE character_id = ?", (sender.id,)
        )["balance"]
        self.assertEqual(sender_balance, 0)
        total_received = 0
        for r in recipients:
            row = DB.fetchone("SELECT balance FROM accounts WHERE character_id = ?", (r.id,))
            total_received += row["balance"]
        self.assertEqual(total_received, 100)


class MissionConcurrencyTest(unittest.TestCase):
    def setUp(self):
        seed_users(1, 2)
        self.char = create_test_character("Conc_Mis")
        self.cid = self.char.id

    def create_mission(self):
        return MISSION_SERVICE.create_mission(
            name="Conc Reward",
            description="Never double-pay",
            difficulty=MissionDifficulty.D,
            mission_type="combat",
            gm_id=1,
            xel_reward=0,
            xp_reward=50,
            stat_points_reward=1,
            skill_points_reward=1,
            recommended_level=1,
        )

    def test_reward_granted_exactly_once(self):
        mid = self.create_mission()
        ok, msg = MISSION_SERVICE.assign_mission(mid, [self.cid], gm_id=1)
        self.assertTrue(ok, msg)

        results = run_concurrently(12, lambda: MISSION_SERVICE.complete_mission(mid, 1))
        successes = sum(1 for ok, _ in results if ok)
        self.assertEqual(successes, 1, [r for r in results if r[1]])

        mission = MISSION_SERVICE.get_mission(mid)
        self.assertEqual(mission.status, MissionStatus.COMPLETED)
        char = CHARACTER_SERVICE.get_character(self.cid)
        self.assertEqual(char.xp, 0 + 50)
        self.assertEqual(char.unallocated_stat_points, 1)
        self.assertEqual(char.unallocated_skill_points, 1)


class CombatConcurrencyTest(unittest.TestCase):
    def setUp(self):
        seed_users(1, 2)
        self.c1 = create_test_character("Conc_CmbA", "Human", "Warrior")
        self.c2 = create_test_character("Conc_CmbB", "Human", "Warrior")
        # c1 always goes first.
        DB.execute("UPDATE characters SET dexterity = 60 WHERE id = ?", (self.c1.id,))
        self.sid = COMBAT_SERVICE.create_session(
            CombatSessionType.DUEL,
            initiator_id=1,
            participants=[
                {"character_id": self.c1.id, "team_id": 1},
                {"character_id": self.c2.id, "team_id": 2},
            ],
            settings={"max_rounds": 10},
        )
        COMBAT_SERVICE.start_session(self.sid, 1)

    def test_double_click_attack_executes_once(self):
        first = COMBAT_SERVICE.get_current_turn_participant(self.sid)
        self.assertEqual(first.character_id, self.c1.id)

        results = run_concurrently(
            8,
            lambda: COMBAT_SERVICE.process_action(
                self.sid,
                self.c1.id,
                CombatAction(actor_id=self.c1.id, action_type=ActionType.LIGHT_ATTACK, target_id=self.c2.id),
            ),
        )
        successes = sum(1 for r in results if r.get("success"))
        self.assertEqual(successes, 1, results)

        logged = DB.fetchone(
            "SELECT COUNT(*) as cnt FROM combat_logs WHERE session_id = ?",
            (self.sid,),
        )
        self.assertEqual(logged["cnt"], 1)


if __name__ == "__main__":
    unittest.main()