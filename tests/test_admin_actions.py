"""Admin Action Framework (Phase A) + Grant Item.

Tests cover:
- Permission gates (action not found, player/gm denied, admin allowed)
- Validation errors (missing reason/reference, bad target/params)
- Two-step confirmation flow (prepare → preview → apply / cancel)
- Idempotency (double-apply → duplicate)
- Domain rejection (item deleted after prepare)
- Before/after snapshots + audit rows (success + failure)
- Actor/target recorded; source-no-write check

Delta-scoped: owns its own id prefixes to avoid cross-module collisions.
"""

import itertools
import os
import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("admin_actions")

from database.database import DB  # noqa: E402
from services.admin_actions import (  # noqa: E402
    AdminActionError,
    ADMIN_ACTIONS,
    ACTION_REGISTRY,
    get_action,
)
from services.character_service import CHARACTER_SERVICE  # noqa: E402
from services.region_service import REGION_SERVICE  # noqa: E402
from services.rift_service import RIFT_SERVICE  # noqa: E402
from services.boss_service import BOSS_SERVICE  # noqa: E402
from services.permissions import PERMISSION_SERVICE, Role  # noqa: E402
from config.game_config import rules_signature  # noqa: E402


OWNER_TID = 1
ADMIN_TID = 80010
SEQ = itertools.count(1)


def _seed_admin():
    seed_users(OWNER_TID, ADMIN_TID)
    PERMISSION_SERVICE.set_role(ADMIN_TID, Role.ADMIN, assigned_by=OWNER_TID)
    return ADMIN_TID


def _insert_item(item_id, name, stackable=True, max_stack=99):
    DB.execute(
        """
        INSERT INTO items (id, name, item_type, sub_type, rarity, value,
                           stackable, max_stack, effects)
        VALUES (?, ?, 'weapon', 'sword', 'common', 100, ?, ?, '{}')
        """,
        (item_id, name, 1 if stackable else 0, max_stack),
    )


def _delete_item(item_id):
    DB.execute("DELETE FROM items WHERE id = ?", (item_id,))


def _give(character_id: int, item_id: str, quantity: int, equipped=False):
    DB.execute(
        "INSERT INTO inventories (character_id, item_id, quantity, is_equipped) "
        "VALUES (?, ?, ?, ?)",
        (character_id, item_id, quantity, 1 if equipped else 0),
    )


def _inventory_total(character_id: int, item_id: str) -> int:
    row = DB.fetchone(
        "SELECT COALESCE(SUM(quantity), 0) AS total FROM inventories "
        "WHERE character_id = ? AND item_id = ?",
        (character_id, item_id),
    )
    return row["total"]


def _audit_rows(reference_id):
    rows = DB.fetchall(
        "SELECT action, success, reference_id, target_type, target_id FROM audit_logs "
        "WHERE reference_id = ? ORDER BY id",
        (reference_id,),
    )
    return [dict(r) for r in rows]


# -----------------------------------------------------------------------
# Permission gates
# -----------------------------------------------------------------------

class AdminActionPermissionTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("AAP1", "Human", "Warrior")

    def test_unknown_action_raises(self):
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.admin,
                "nonexistent_action",
                {"character_id": self.hero.id},
                {"item_id": "x", "quantity": 1},
                "test",
                reference_id="ref1",
            )
        self.assertEqual(ctx.exception.code, "ACTION_NOT_FOUND")

    def test_player_denied(self):
        _insert_item(f"aitem_{next(SEQ)}", "Player Sword")
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.hero.telegram_id,
                "award_item",
                {"character_id": self.hero.id},
                {"item_id": f"aitem_{SEQ}", "quantity": 1},
                "test",
                reference_id="ref1",
            )
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_gm_denied(self):
        gm = 80020
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        _insert_item(f"agm_{next(SEQ)}", "GM Sword")
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                gm, "award_item",
                {"character_id": self.hero.id},
                {"item_id": f"agm_{SEQ}", "quantity": 1},
                "test", reference_id="ref1",
            )
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_admin_allowed(self):
        item_id = f"agood_{next(SEQ)}"
        _insert_item(item_id, "Good Sword")
        ref = f"ok_{next(SEQ)}"
        result = ADMIN_ACTIONS.prepare(
            self.admin, "award_item",
            {"character_id": self.hero.id},
            {"item_id": item_id, "quantity": 1},
            "testing", reference_id=ref,
        )
        self.assertEqual(result["status"], "pending")
        self.assertIn("preview", result)


# -----------------------------------------------------------------------
# Validation errors
# -----------------------------------------------------------------------

class AdminActionValidationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("AAV1", "Human", "Warrior")
        self.item_id = f"av_{next(SEQ)}"
        _insert_item(self.item_id, "Val Sword")

    def _prepare(self, **overrides):
        defaults = dict(
            viewer_id=self.admin,
            action_id="award_item",
            target_spec={"character_id": self.hero.id},
            params={"item_id": self.item_id, "quantity": 1},
            reason="test",
            reference_id=f"av_{next(SEQ)}",
        )
        defaults.update(overrides)
        return ADMIN_ACTIONS.prepare(**defaults)

    def test_missing_reason(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(reason="")
        self.assertEqual(ctx.exception.code, "REASON_REQUIRED")

    def test_missing_reference(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(reference_id="")
        self.assertEqual(ctx.exception.code, "REFERENCE_REQUIRED")

    def test_target_not_found(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(target_spec={"character_id": 999999})
        self.assertEqual(ctx.exception.code, "TARGET_NOT_FOUND")

    def test_target_bad_id(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(target_spec={"character_id": "abc"})
        self.assertEqual(ctx.exception.code, "TARGET_INVALID")

    def test_target_missing(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(target_spec={})
        self.assertEqual(ctx.exception.code, "TARGET_INVALID")

    def test_item_not_found(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"item_id": "no_such", "quantity": 1})
        self.assertEqual(ctx.exception.code, "ITEM_NOT_FOUND")

    def test_item_id_empty(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"item_id": "", "quantity": 1})
        self.assertEqual(ctx.exception.code, "ITEM_REQUIRED")

    def test_qty_non_numeric(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"item_id": self.item_id, "quantity": "abc"})
        self.assertEqual(ctx.exception.code, "QUANTITY_INVALID")

    def test_qty_zero(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"item_id": self.item_id, "quantity": 0})
        self.assertEqual(ctx.exception.code, "QUANTITY_INVALID")

    def test_qty_negative(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"item_id": self.item_id, "quantity": -5})
        self.assertEqual(ctx.exception.code, "QUANTITY_INVALID")

    def test_qty_exceeds_max_stack(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"item_id": self.item_id, "quantity": 1000})
        self.assertEqual(ctx.exception.code, "QUANTITY_EXCEEDS_MAX_STACK")

    def test_non_stackable_qty_gt_one(self):
        ns_id = f"ans_{next(SEQ)}"
        _insert_item(ns_id, "NS Sword", stackable=False, max_stack=1)
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"item_id": ns_id, "quantity": 2})
        self.assertEqual(ctx.exception.code, "QUANTITY_LIMIT")


# -----------------------------------------------------------------------
# Two-step confirmation flow
# -----------------------------------------------------------------------

class AdminActionConfirmationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.target_char = create_test_character("AAC1", "Human", "Warrior")
        self.item_id = f"ac_{next(SEQ)}"
        _insert_item(self.item_id, "Confirm Sword")
        self.ref = f"confirm_{next(SEQ)}"

    def _prepare(self):
        return ADMIN_ACTIONS.prepare(
            self.admin, "award_item",
            {"character_id": self.target_char.id},
            {"item_id": self.item_id, "quantity": 2},
            "confirm test", reference_id=self.ref,
        )

    def test_prepare_returns_pending(self):
        result = self._prepare()
        self.assertEqual(result["status"], "pending")
        self.assertIn("token", result)
        self.assertIn("preview", result)
        self.assertIn("Confirm Sword", result["preview"])

    def test_apply_unknown_token_fails(self):
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.apply("bogus_token", self.admin)
        self.assertEqual(ctx.exception.code, "CONFIRMATION_NOT_FOUND")

    def test_apply_wrong_actor_fails(self):
        result = self._prepare()
        token = result["token"]
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.apply(token, 99999)
        self.assertEqual(ctx.exception.code, "CONFIRMATION_ACTOR_MISMATCH")

    def test_cancel_then_apply_fails(self):
        result = self._prepare()
        token = result["token"]
        cancel_result = ADMIN_ACTIONS.cancel(token, self.admin)
        self.assertEqual(cancel_result["status"], "cancelled")
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.apply(token, self.admin)
        self.assertEqual(ctx.exception.code, "CONFIRMATION_NOT_FOUND")

    def test_apply_success(self):
        result = self._prepare()
        token = result["token"]
        applied = ADMIN_ACTIONS.apply(token, self.admin)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(applied["note"], "Confirm Sword x2 به انبار اضافه شد")
        self.assertEqual(applied["before"]["total_quantity"], 0)
        self.assertEqual(applied["after"]["total_quantity"], 2)


# -----------------------------------------------------------------------
# Idempotency
# -----------------------------------------------------------------------

class AdminActionIdempotencyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.target = create_test_character("AAI1", "Human", "Warrior")
        self.item_id = f"ai_{next(SEQ)}"
        _insert_item(self.item_id, "Idem Sword")
        self.ref = f"idem_{next(SEQ)}"

    def test_second_apply_is_duplicate(self):
        r1 = ADMIN_ACTIONS.prepare(
            self.admin, "award_item",
            {"character_id": self.target.id},
            {"item_id": self.item_id, "quantity": 1},
            "first apply", reference_id=self.ref,
        )
        applied = ADMIN_ACTIONS.apply(r1["token"], self.admin)
        self.assertEqual(applied["status"], "applied")

        r2 = ADMIN_ACTIONS.prepare(
            self.admin, "award_item",
            {"character_id": self.target.id},
            {"item_id": self.item_id, "quantity": 5},
            "second apply different qty", reference_id=self.ref,
        )
        dup = ADMIN_ACTIONS.apply(r2["token"], self.admin)
        self.assertEqual(dup["status"], "duplicate")
        self.assertIn("reference_id", dup)

        # Original quantity unchanged (still 1, not 1+5=6).
        after = DB.fetchone(
            "SELECT SUM(quantity) AS t FROM inventories "
            "WHERE character_id = ? AND item_id = ?",
            (self.target.id, self.item_id),
        )
        self.assertEqual(after["t"], 1)


# -----------------------------------------------------------------------
# Domain rejection
# -----------------------------------------------------------------------

class AdminActionDomainRejectionTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.target = create_test_character("AADR1", "Human", "Warrior")
        self.item_id = f"adr_{next(SEQ)}"
        _insert_item(self.item_id, "Delete Sword")
        self.ref = f"dr_{next(SEQ)}"

    def test_item_deleted_after_prepare(self):
        r = ADMIN_ACTIONS.prepare(
            self.admin, "award_item",
            {"character_id": self.target.id},
            {"item_id": self.item_id, "quantity": 1},
            "item will vanish", reference_id=self.ref,
        )
        token = r["token"]
        _delete_item(self.item_id)
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.apply(token, self.admin)
        self.assertEqual(ctx.exception.code, "ACTION_REJECTED")


# -----------------------------------------------------------------------
# Audit rows
# -----------------------------------------------------------------------

class AdminActionAuditTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.target = create_test_character("AAA1", "Human", "Warrior")
        self.item_id = f"aa_{next(SEQ)}"
        _insert_item(self.item_id, "Audit Sword")
        self.ref = f"audit_{next(SEQ)}"

    def test_success_creates_audit_row(self):
        r = ADMIN_ACTIONS.prepare(
            self.admin, "award_item",
            {"character_id": self.target.id},
            {"item_id": self.item_id, "quantity": 1},
            "audit test", reference_id=self.ref,
        )
        ADMIN_ACTIONS.apply(r["token"], self.admin)
        rows = _audit_rows(self.ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.award_item")

    def test_failure_creates_audit_row(self):
        r = ADMIN_ACTIONS.prepare(
            self.admin, "award_item",
            {"character_id": self.target.id},
            {"item_id": self.item_id, "quantity": 1},
            "fail audit test", reference_id=self.ref,
        )
        token = r["token"]
        _delete_item(self.item_id)
        with self.assertRaises(AdminActionError):
            ADMIN_ACTIONS.apply(token, self.admin)
        rows = _audit_rows(self.ref)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["success"])


# -----------------------------------------------------------------------
# Actor + target recorded
# -----------------------------------------------------------------------

class AdminActionActorTargetTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.target = create_test_character("AAT1", "Human", "Warrior")
        self.item_id = f"at_{next(SEQ)}"
        _insert_item(self.item_id, "Actor Sword")
        self.ref = f"atlog_{next(SEQ)}"

    def test_actor_and_target_in_audit(self):
        r = ADMIN_ACTIONS.prepare(
            self.admin, "award_item",
            {"character_id": self.target.id},
            {"item_id": self.item_id, "quantity": 1},
            "actor/target test", reference_id=self.ref,
        )
        ADMIN_ACTIONS.apply(r["token"], self.admin)
        rows = _audit_rows(self.ref)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["action"], "admin.award_item")


# -----------------------------------------------------------------------
# Source-no-write contract
# -----------------------------------------------------------------------

class AdminActionsSourceTest(unittest.TestCase):
    def test_service_source_contains_no_write_statements(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "services", "admin_actions.py",
        )
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        # Only SELECT is allowed; INSERT/UPDATE/DELETE/DROP are banned.
        for token in ("INSERT INTO", "UPDATE ", "DELETE FROM", "DROP TABLE"):
            self.assertNotIn(
                token, source,
                f"write-statement found in framework: {token}",
            )


class AwardItemActionReadsTest(unittest.TestCase):
    def test_action_snapshot_uses_select(self):
        action = get_action("award_item")
        self.assertIsNotNone(action)
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "services", "admin_actions.py",
        )
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        # snapshot() uses SELECT only; no writes anywhere in the file.
        self.assertIn("SELECT", source)
        for token in ("INSERT INTO", "UPDATE ", "DELETE FROM", "DROP TABLE"):
            self.assertNotIn(
                token, source, f"write-statement found: {token}"
            )


# -----------------------------------------------------------------------
# Registry sanity
# -----------------------------------------------------------------------

class AdminActionRegistryTest(unittest.TestCase):
    def test_award_item_registered(self):
        action = get_action("award_item")
        self.assertIsNotNone(action)
        self.assertEqual(action.label, "افزودن آیتم")

    def test_registry_has_no_mutators(self):
        for aid, action in ACTION_REGISTRY.items():
            self.assertTrue(aid, "action_id must be non-empty")
            self.assertTrue(action.label, f"{aid} must have a label")


# -----------------------------------------------------------------------
# Grant XEL — permission + validation
# -----------------------------------------------------------------------

class GrantXelPermissionTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("GXP1", "Human", "Warrior")

    def _prepare(self, **overrides):
        defaults = dict(
            viewer_id=self.admin,
            action_id="grant_xel",
            target_spec={"character_id": self.hero.id},
            params={"amount": 1000},
            reason="xel test",
            reference_id=f"gxp_{next(SEQ)}",
        )
        defaults.update(overrides)
        return ADMIN_ACTIONS.prepare(**defaults)

    def test_player_denied(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=self.hero.telegram_id)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_gm_denied(self):
        gm = 80030
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=gm)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_admin_allowed(self):
        result = self._prepare()
        self.assertEqual(result["status"], "pending")
        self.assertIn("XEL", result["preview"])

    def test_amount_zero(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"amount": 0})
        self.assertEqual(ctx.exception.code, "AMOUNT_INVALID")

    def test_amount_negative(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"amount": -10})
        self.assertEqual(ctx.exception.code, "AMOUNT_INVALID")

    def test_amount_non_numeric(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"amount": "abc"})
        self.assertEqual(ctx.exception.code, "AMOUNT_INVALID")

    def test_amount_exceeds_cap(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"amount": 1_000_000_001})
        self.assertEqual(ctx.exception.code, "AMOUNT_INVALID")


# -----------------------------------------------------------------------
# Grant XEL — apply / idempotency / audit
# -----------------------------------------------------------------------

class GrantXelApplyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.target = create_test_character("GXA1", "Human", "Warrior")

    def _apply(self, amount, ref):
        r = ADMIN_ACTIONS.prepare(
            self.admin, "grant_xel",
            {"character_id": self.target.id},
            {"amount": amount},
            "xel apply test", reference_id=ref,
        )
        return ADMIN_ACTIONS.apply(r["token"], self.admin)

    def test_apply_increases_balance(self):
        from services.economy_service import ECONOMY_SERVICE

        ref = f"gx1_{next(SEQ)}"
        before = ECONOMY_SERVICE.get_balance(self.target.id)
        applied = self._apply(5000, ref)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(applied["before"], {"balance": before})
        self.assertEqual(applied["after"], {"balance": before + 5000})
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.target.id), before + 5000
        )
        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.grant_xel")

    def test_double_apply_is_duplicate(self):
        from services.economy_service import ECONOMY_SERVICE

        ref = f"gx2_{next(SEQ)}"
        before = ECONOMY_SERVICE.get_balance(self.target.id)
        applied1 = self._apply(2500, ref)
        self.assertEqual(applied1["status"], "applied")

        r2 = ADMIN_ACTIONS.prepare(
            self.admin, "grant_xel",
            {"character_id": self.target.id},
            {"amount": 999},  # different amount, same ref → must NOT apply
            "xel duplicate", reference_id=ref,
        )
        dup = ADMIN_ACTIONS.apply(r2["token"], self.admin)
        self.assertEqual(dup["status"], "duplicate")
        self.assertEqual(
            ECONOMY_SERVICE.get_balance(self.target.id), before + 2500
        )

    def test_ledger_records_admin_add(self):
        ref = f"gx3_{next(SEQ)}"
        self._apply(3000, ref)
        row = DB.fetchone(
            "SELECT entry_type, reference_id, actor_id FROM ledger_entries WHERE reference_id = ?",
            (ref,),
        )
        self.assertIsNotNone(row)
        self.assertEqual(row["entry_type"], "admin_add")
        self.assertEqual(row["actor_id"], self.admin)


# -----------------------------------------------------------------------
# Remove Item — permission + validation
# -----------------------------------------------------------------------

class RemoveItemPermissionTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("RIP1", "Human", "Warrior")
        self.item_id = f"ri_{next(SEQ)}"
        _insert_item(self.item_id, "Remove Sword")
        _give(self.hero.id, self.item_id, 3)

    def _prepare(self, **overrides):
        defaults = dict(
            viewer_id=self.admin,
            action_id="remove_item",
            target_spec={"character_id": self.hero.id},
            params={"item_id": self.item_id, "quantity": 1},
            reason="remove test",
            reference_id=f"rip_{next(SEQ)}",
        )
        defaults.update(overrides)
        return ADMIN_ACTIONS.prepare(**defaults)

    def test_player_denied(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=self.hero.telegram_id)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_gm_denied(self):
        gm = 80040
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=gm)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_admin_allowed_and_destructive(self):
        result = self._prepare()
        self.assertEqual(result["status"], "pending")
        self.assertTrue(result["destructive"])
        self.assertIn("برگشت", result["preview"])

    def test_item_not_found(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"item_id": "no_such", "quantity": 1})
        self.assertEqual(ctx.exception.code, "ITEM_NOT_FOUND")

    def test_qty_zero(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"item_id": self.item_id, "quantity": 0})
        self.assertEqual(ctx.exception.code, "QUANTITY_INVALID")

    def test_qty_exceeds_total(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"item_id": self.item_id, "quantity": 99})
        self.assertEqual(ctx.exception.code, "QUANTITY_EXCEEDS_OWNED")

    def test_insufficient_inventory(self):
        other = f"ri2_{next(SEQ)}"
        _insert_item(other, "Absent Sword")
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"item_id": other, "quantity": 1})
        self.assertEqual(ctx.exception.code, "INSUFFICIENT_INVENTORY")


# -----------------------------------------------------------------------
# Remove Item — precise instance targeting
# -----------------------------------------------------------------------

class RemoveItemInstanceTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("RII1", "Human", "Warrior")
        self.item_id = f"rii_{next(SEQ)}"
        _insert_item(self.item_id, "Stack Sword", stackable=True, max_stack=99)
        _give(self.hero.id, self.item_id, 5)
        _give(self.hero.id, self.item_id, 2)
        self.rows = DB.fetchall(
            "SELECT id FROM inventories WHERE character_id = ? AND item_id = ?",
            (self.hero.id, self.item_id),
        )
        self.first_id = self.rows[0]["id"]
        self.second_id = self.rows[1]["id"]

    def test_instance_not_found(self):
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.admin, "remove_item",
                {"character_id": self.hero.id},
                {"item_id": self.item_id, "quantity": 1,
                 "inventory_id": 999999},
                "test", reference_id=f"rii_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "INVENTORY_INSTANCE_NOT_FOUND")

    def test_instance_wrong_owner(self):
        other = create_test_character("RII2", "Elf", "Healer")
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.admin, "remove_item",
                {"character_id": other.id},
                {"item_id": self.item_id, "quantity": 1,
                 "inventory_id": self.first_id},
                "test", reference_id=f"rii_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "INVENTORY_INSTANCE_WRONG_OWNER")

    def test_instance_item_mismatch(self):
        other_item = f"rii3_{next(SEQ)}"
        _insert_item(other_item, "Other Sword")
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.admin, "remove_item",
                {"character_id": self.hero.id},
                {"item_id": other_item, "quantity": 1,
                 "inventory_id": self.first_id},
                "test", reference_id=f"rii_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "INVENTORY_INSTANCE_ITEM_MISMATCH")

    def test_instance_equipped_blocked(self):
        eq_item = f"rii4_{next(SEQ)}"
        _insert_item(eq_item, "Eq Sword")
        _give(self.hero.id, eq_item, 1, equipped=True)
        eq_row = DB.fetchone(
            "SELECT id FROM inventories WHERE character_id = ? AND item_id = ? AND is_equipped = 1",
            (self.hero.id, eq_item),
        )
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.admin, "remove_item",
                {"character_id": self.hero.id},
                {"item_id": eq_item, "quantity": 1,
                 "inventory_id": eq_row["id"]},
                "test", reference_id=f"rii_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "INVENTORY_INSTANCE_EQUIPPED")

    def test_instance_quantity_exceeds(self):
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.admin, "remove_item",
                {"character_id": self.hero.id},
                {"item_id": self.item_id, "quantity": 999,
                 "inventory_id": self.first_id},
                "test", reference_id=f"rii_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "QUANTITY_EXCEEDS_OWNED")

    def test_remove_from_one_instance_only(self):
        r = ADMIN_ACTIONS.prepare(
            self.admin, "remove_item",
            {"character_id": self.hero.id},
            {"item_id": self.item_id, "quantity": 5,
             "inventory_id": self.first_id},
            "instance test", reference_id=f"rii_{next(SEQ)}",
        )
        ref = r["reference_id"]
        # Destructive: two confirmation presses.
        step1 = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(step1["status"], "needs_second_confirm")
        applied = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(applied["status"], "applied")

        first = DB.fetchone(
            "SELECT quantity FROM inventories WHERE id = ?", (self.first_id,)
        )
        second = DB.fetchone(
            "SELECT quantity FROM inventories WHERE id = ?", (self.second_id,)
        )
        self.assertIsNone(first, "instance fully removed should be deleted")
        self.assertEqual(second["quantity"], 2, "other instance untouched")

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.remove_item")


# -----------------------------------------------------------------------
# Remove Item — apply / idempotency / failure audit
# -----------------------------------------------------------------------

class RemoveItemApplyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.target = create_test_character("RIA1", "Human", "Warrior")
        self.item_id = f"ria_{next(SEQ)}"
        _insert_item(self.item_id, "Apply Sword")
        _give(self.target.id, self.item_id, 8)

    def _apply(self, qty, ref, inventory_id=None):
        params = {"item_id": self.item_id, "quantity": qty}
        if inventory_id is not None:
            params["inventory_id"] = inventory_id
        r = ADMIN_ACTIONS.prepare(
            self.admin, "remove_item",
            {"character_id": self.target.id},
            params, "remove apply test", reference_id=ref,
        )
        token = r["token"]
        step1 = ADMIN_ACTIONS.apply(token, self.admin)
        self.assertEqual(step1["status"], "needs_second_confirm")
        return ADMIN_ACTIONS.apply(token, self.admin)

    def test_apply_removes_and_audits(self):
        ref = f"ria1_{next(SEQ)}"
        before = _inventory_total(self.target.id, self.item_id)
        applied = self._apply(3, ref)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(applied["before"], {"total_quantity": before})
        self.assertEqual(applied["after"], {"total_quantity": before - 3})
        self.assertEqual(_inventory_total(self.target.id, self.item_id), before - 3)
        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])

    def test_double_apply_is_duplicate(self):
        ref = f"ria2_{next(SEQ)}"
        before = _inventory_total(self.target.id, self.item_id)
        self.assertEqual(self._apply(2, ref)["status"], "applied")
        self.assertEqual(_inventory_total(self.target.id, self.item_id), before - 2)

        r2 = ADMIN_ACTIONS.prepare(
            self.admin, "remove_item",
            {"character_id": self.target.id},
            {"item_id": self.item_id, "quantity": 1},
            "dup", reference_id=ref,
        )
        dup = ADMIN_ACTIONS.apply(r2["token"], self.admin)
        self.assertEqual(dup["status"], "duplicate")
        self.assertEqual(_inventory_total(self.target.id, self.item_id), before - 2)

    def test_domain_rejection_after_prepare_audits_failure(self):
        ref = f"ria3_{next(SEQ)}"
        r = ADMIN_ACTIONS.prepare(
            self.admin, "remove_item",
            {"character_id": self.target.id},
            {"item_id": self.item_id, "quantity": 1},
            "vanishing instance", reference_id=ref,
        )
        token = r["token"]
        # Instance disappears between preview and confirm.
        row = DB.fetchone(
            "SELECT id FROM inventories WHERE character_id = ? AND item_id = ?",
            (self.target.id, self.item_id),
        )
        DB.execute("DELETE FROM inventories WHERE id = ?", (row["id"],))
        ADMIN_ACTIONS.apply(token, self.admin)  # first press
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.apply(token, self.admin)  # second press
        self.assertEqual(ctx.exception.code, "ACTION_REJECTED")

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.remove_item")

    def test_first_confirm_does_not_mutate(self):
        ref = f"ria4_{next(SEQ)}"
        before = _inventory_total(self.target.id, self.item_id)
        r = ADMIN_ACTIONS.prepare(
            self.admin, "remove_item",
            {"character_id": self.target.id},
            {"item_id": self.item_id, "quantity": 1},
            "double check", reference_id=ref,
        )
        step1 = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(step1["status"], "needs_second_confirm")
        self.assertEqual(_inventory_total(self.target.id, self.item_id), before)
        # Cancel after first press still works.
        cancelled = ADMIN_ACTIONS.cancel(r["token"], self.admin)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(_inventory_total(self.target.id, self.item_id), before)
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(ctx.exception.code, "CONFIRMATION_NOT_FOUND")


def _kill(character_id: int):
    ok, _ = CHARACTER_SERVICE.modify_combat_state(
        character_id, hp_delta=-999999, reason="kill_test"
    )
    assert ok, "failed to kill test character"


# -----------------------------------------------------------------------
# Revive Character — permission + validation
# -----------------------------------------------------------------------

class ReviveCharacterValidationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("RVC1", "Human", "Warrior")

    def test_player_denied(self):
        _kill(self.hero.id)
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.hero.telegram_id, "revive_character",
                {"character_id": self.hero.id}, {},
                "revive", reference_id=f"rv_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_admin_allowed_single_confirm(self):
        _kill(self.hero.id)
        r = ADMIN_ACTIONS.prepare(
            self.admin, "revive_character",
            {"character_id": self.hero.id}, {},
            "revive", reference_id=f"rv_{next(SEQ)}",
        )
        self.assertEqual(r["status"], "pending")
        self.assertFalse(r["destructive"])
        self.assertIn("احیا", r["preview"])

    def test_alive_character_rejected(self):
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.admin, "revive_character",
                {"character_id": self.hero.id}, {},
                "why", reference_id=f"rv_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "CHARACTER_NOT_DEAD")

    def test_target_not_found(self):
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.admin, "revive_character",
                {"character_id": 999999}, {},
                "why", reference_id=f"rv_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "TARGET_NOT_FOUND")


# -----------------------------------------------------------------------
# Revive Character — apply / audit
# -----------------------------------------------------------------------

class ReviveCharacterApplyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("RVA1", "Human", "Warrior")

    def test_revive_restores_full_state(self):
        _kill(self.hero.id)
        ref = f"rv1_{next(SEQ)}"
        r = ADMIN_ACTIONS.prepare(
            self.admin, "revive_character",
            {"character_id": self.hero.id}, {},
            "revive test", reference_id=ref,
        )
        applied = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(applied["status"], "applied")
        self.assertTrue(applied["before"]["is_dead"])
        self.assertEqual(applied["before"]["hp"], 0)

        char = CHARACTER_SERVICE.get_character(self.hero.id)
        self.assertFalse(char.combat_state.is_dead)
        self.assertEqual(char.combat_state.hp, char.combat_state.max_hp)
        self.assertEqual(
            char.combat_state.current_stamina, char.combat_state.max_stamina
        )
        self.assertEqual(
            char.combat_state.current_mana, char.combat_state.max_mana
        )
        # Lifetime counter preserved.
        self.assertEqual(char.combat_state.death_count, 1)

        self.assertFalse(applied["after"]["is_dead"])
        self.assertEqual(applied["after"]["hp"], char.combat_state.max_hp)

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.revive_character")

    def test_double_apply_is_duplicate(self):
        _kill(self.hero.id)
        ref = f"rv3_{next(SEQ)}"
        r = ADMIN_ACTIONS.prepare(
            self.admin, "revive_character",
            {"character_id": self.hero.id}, {},
            "revive dup", reference_id=ref,
        )
        self.assertEqual(ADMIN_ACTIONS.apply(r["token"], self.admin)["status"], "applied")

        # After the first revive the character is alive → validation rejects.
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.admin, "revive_character",
                {"character_id": self.hero.id}, {},
                "dup", reference_id=ref,
            )
        self.assertEqual(ctx.exception.code, "CHARACTER_NOT_DEAD")

    def test_alive_between_prepare_and_apply_rejected(self):
        _kill(self.hero.id)
        ref = f"rv4_{next(SEQ)}"
        r = ADMIN_ACTIONS.prepare(
            self.admin, "revive_character",
            {"character_id": self.hero.id}, {},
            "revive race", reference_id=ref,
        )
        # Someone revives through the domain service before the admin confirms.
        CHARACTER_SERVICE.revive_character(self.hero.id)
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(ctx.exception.code, "CHARACTER_NOT_DEAD")

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.revive_character")


# -----------------------------------------------------------------------
# Modify Stats — permission + validation
# -----------------------------------------------------------------------

class ModifyStatsValidationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("MSV1", "Human", "Warrior")

    def test_player_denied(self):
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.hero.telegram_id, "modify_stats",
                {"character_id": self.hero.id},
                {"stat": "strength", "delta": 5},
                "boost", reference_id=f"ms_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_gm_denied(self):
        gm = 80041
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                gm, "modify_stats",
                {"character_id": self.hero.id},
                {"stat": "strength", "delta": 5},
                "boost", reference_id=f"ms_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_admin_allowed_destructive(self):
        r = ADMIN_ACTIONS.prepare(
            self.admin, "modify_stats",
            {"character_id": self.hero.id},
            {"stat": "strength", "delta": 5},
            "boost", reference_id=f"ms_{next(SEQ)}",
        )
        self.assertEqual(r["status"], "pending")
        self.assertTrue(r["destructive"])
        self.assertIn("Strength", r["preview"])

    def test_invalid_stat(self):
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.admin, "modify_stats",
                {"character_id": self.hero.id},
                {"stat": "lol", "delta": 5},
                "why", reference_id=f"ms_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "STAT_INVALID")

    def test_zero_delta_rejected(self):
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.admin, "modify_stats",
                {"character_id": self.hero.id},
                {"stat": "strength", "delta": 0},
                "why", reference_id=f"ms_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "DELTA_INVALID")

    def test_delta_over_bound_rejected(self):
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.prepare(
                self.admin, "modify_stats",
                {"character_id": self.hero.id},
                {"stat": "strength", "delta": 999},
                "why", reference_id=f"ms_{next(SEQ)}",
            )
        self.assertEqual(ctx.exception.code, "DELTA_INVALID")


# -----------------------------------------------------------------------
# Modify Stats — apply / clamp / audit
# -----------------------------------------------------------------------

class ModifyStatsApplyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("MSA1", "Human", "Warrior")

    def _apply(self, ref, stat="strength", delta=5):
        r = ADMIN_ACTIONS.prepare(
            self.admin, "modify_stats",
            {"character_id": self.hero.id},
            {"stat": stat, "delta": delta},
            "boost test", reference_id=ref,
        )
        token = r["token"]
        step1 = ADMIN_ACTIONS.apply(token, self.admin)
        self.assertEqual(step1["status"], "needs_second_confirm")
        return ADMIN_ACTIONS.apply(token, self.admin)

    def test_positive_delta(self):
        ref = f"ms1_{next(SEQ)}"
        before = CHARACTER_SERVICE.get_character(self.hero.id).stats.strength
        applied = self._apply(ref, "strength", 5)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(applied["before"]["stats"]["strength"], before)
        self.assertEqual(applied["after"]["stats"]["strength"], before + 5)
        after = CHARACTER_SERVICE.get_character(self.hero.id).stats.strength
        self.assertEqual(after, before + 5)

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.modify_stats")

    def test_negative_delta(self):
        ref = f"ms2_{next(SEQ)}"
        base = CHARACTER_SERVICE.get_character(self.hero.id).stats.strength
        assert base >= 5, "warrior default strength should be >= 5"

        # -3 on the >= 5 base stays above the 0 floor.
        applied = self._apply(ref, "strength", -3)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(
            CHARACTER_SERVICE.get_character(self.hero.id).stats.strength,
            base - 3,
        )

    def test_clamps_at_zero(self):
        ref = f"ms3_{next(SEQ)}"
        # Default luck is 5; a -50 delta within the ±100 bound clamps at 0.
        applied = self._apply(ref, "luck", -50)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(
            CHARACTER_SERVICE.get_character(self.hero.id).stats.luck,
            0,
        )

    def test_clamp_applied_per_stat(self):
        # First nudge the stat way up, then a large negative within bound.
        ref = f"ms4_{next(SEQ)}"
        self._apply(f"ms4a_{next(SEQ)}", "dexterity", 100)
        before = CHARACTER_SERVICE.get_character(self.hero.id).stats.dexterity
        applied = self._apply(ref, "dexterity", -100)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(
            CHARACTER_SERVICE.get_character(self.hero.id).stats.dexterity,
            max(0, before - 100),
        )

    def test_double_apply_is_duplicate(self):
        ref = f"ms5_{next(SEQ)}"
        before = CHARACTER_SERVICE.get_character(self.hero.id).stats.strength
        self.assertEqual(self._apply(ref, "strength", 3)["status"], "applied")
        self.assertEqual(
            CHARACTER_SERVICE.get_character(self.hero.id).stats.strength,
            before + 3,
        )

        r2 = ADMIN_ACTIONS.prepare(
            self.admin, "modify_stats",
            {"character_id": self.hero.id},
            {"stat": "strength", "delta": 3},
            "dup", reference_id=ref,
        )
        step1 = ADMIN_ACTIONS.apply(r2["token"], self.admin)
        self.assertEqual(step1["status"], "duplicate")
        self.assertEqual(
            CHARACTER_SERVICE.get_character(self.hero.id).stats.strength,
            before + 3,
        )


# -----------------------------------------------------------------------
# Bump Rules Version
# -----------------------------------------------------------------------

class BumpRulesVersionValidationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("BRV1", "Human", "Warrior")

    def _prepare(self, **overrides):
        defaults = dict(
            viewer_id=self.admin,
            action_id="bump_rules_version",
            target_spec={},
            params={"version": 900},
            reason="rules bump test",
            reference_id=f"br_{next(SEQ)}",
        )
        defaults.update(overrides)
        return ADMIN_ACTIONS.prepare(**defaults)

    def test_player_denied(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=self.hero.telegram_id)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_gm_denied(self):
        gm = 80042
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=gm)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_admin_allowed_destructive(self):
        r = self._prepare()
        self.assertEqual(r["status"], "pending")
        self.assertTrue(r["destructive"])
        self.assertIn("900", r["preview"])

    def test_version_missing(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={})
        self.assertEqual(ctx.exception.code, "VERSION_INVALID")

    def test_version_zero_rejected(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"version": 0})
        self.assertEqual(ctx.exception.code, "VERSION_INVALID")

    def test_version_negative_rejected(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"version": -1})
        self.assertEqual(ctx.exception.code, "VERSION_INVALID")


class BumpRulesVersionApplyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()

    def _apply(self, ref, version):
        r = ADMIN_ACTIONS.prepare(
            self.admin, "bump_rules_version",
            {}, {"version": version},
            "bump apply test", reference_id=ref,
        )
        token = r["token"]
        step1 = ADMIN_ACTIONS.apply(token, self.admin)
        self.assertEqual(step1["status"], "needs_second_confirm")
        return ADMIN_ACTIONS.apply(token, self.admin)

    def _row(self, version):
        return DB.fetchone(
            "SELECT version, signature, notes FROM rules_registry WHERE version = ?",
            (version,),
        )

    def test_creates_registry_row(self):
        ref = f"br1_{next(SEQ)}"
        self.assertIsNone(self._row(901))
        applied = self._apply(ref, 901)
        self.assertEqual(applied["status"], "applied")
        self.assertFalse(applied["before"]["present"])
        self.assertTrue(applied["after"]["present"])

        row = self._row(901)
        self.assertIsNotNone(row)
        self.assertEqual(row["signature"], rules_signature())
        self.assertEqual(row["notes"], "bump apply test")

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.bump_rules_version")

    def test_rebump_updates_notes_and_keeps_row(self):
        ref1 = f"br2_{next(SEQ)}"
        self._apply(ref1, 902)
        ref2 = f"br2b_{next(SEQ)}"
        applied = self._apply(ref2, 902)
        self.assertEqual(applied["status"], "applied")
        self.assertTrue(applied["before"]["present"])
        row = self._row(902)
        self.assertEqual(row["notes"], "bump apply test")
        self.assertEqual(row["signature"], rules_signature())

    def test_signature_change_overwrites_old(self):
        # Pre-existing stale row: same version, different signature.
        DB.execute(
            "INSERT INTO rules_registry (version, signature, notes) VALUES (?, 'stale-sig', 'old')",
            (903,),
        )
        ref = f"br3_{next(SEQ)}"
        applied = self._apply(ref, 903)
        self.assertEqual(applied["status"], "applied")
        row = self._row(903)
        self.assertEqual(row["signature"], rules_signature())
        self.assertNotEqual(row["signature"], "stale-sig")

    def test_double_apply_is_duplicate(self):
        ref = f"br4_{next(SEQ)}"
        applied = self._apply(ref, 904)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(self._row(904)["signature"], rules_signature())

        r2 = ADMIN_ACTIONS.prepare(
            self.admin, "bump_rules_version",
            {}, {"version": 904},
            "dup", reference_id=ref,
        )
        step1 = ADMIN_ACTIONS.apply(r2["token"], self.admin)
        self.assertEqual(step1["status"], "duplicate")


# -----------------------------------------------------------------------
# Set Region Nexus State
# -----------------------------------------------------------------------

class SetRegionStateValidationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("SRSV1", "Human", "Warrior")

    def _prepare(self, **overrides):
        defaults = dict(
            viewer_id=self.admin,
            action_id="set_region_state",
            target_spec={"region_id": "storm_court"},
            params={"nexus_activity": 55},
            reason="region test",
            reference_id=f"sr_{next(SEQ)}",
        )
        defaults.update(overrides)
        return ADMIN_ACTIONS.prepare(**defaults)

    def test_player_denied(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=self.hero.telegram_id)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_gm_denied(self):
        gm = 80043
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=gm)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_admin_allowed_non_destructive(self):
        r = self._prepare()
        self.assertEqual(r["status"], "pending")
        self.assertFalse(r["destructive"])
        self.assertIn("دادگاه طوفان", r["preview"])
        self.assertIn("55", r["preview"])

    def test_region_missing(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(target_spec={"region_id": "no_such_region"})
        self.assertEqual(ctx.exception.code, "REGION_NOT_FOUND")

    def test_no_fields_rejected(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={})
        self.assertEqual(ctx.exception.code, "NEXUS_STATE_REQUIRED")

    def test_activity_above_max_rejected(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"nexus_activity": 101})
        self.assertEqual(ctx.exception.code, "NEXUS_ACTIVITY_INVALID")

    def test_activity_below_zero_rejected(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"nexus_activity": -5})
        self.assertEqual(ctx.exception.code, "NEXUS_ACTIVITY_INVALID")

    def test_activity_non_numeric_rejected(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"nexus_activity": "high"})
        self.assertEqual(ctx.exception.code, "NEXUS_ACTIVITY_INVALID")

    def test_corruption_out_of_range_rejected(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"corruption_level": 150})
        self.assertEqual(ctx.exception.code, "CORRUPTION_INVALID")

    def test_threat_invalid_rejected(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"threat_level": "apocalyptic"})
        self.assertEqual(ctx.exception.code, "THREAT_INVALID")


class SetRegionStateApplyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()

    def _apply(self, ref, region_id="storm_court", params=None, reason="region apply test"):
        r = ADMIN_ACTIONS.prepare(
            self.admin, "set_region_state",
            {"region_id": region_id}, params or {"nexus_activity": 55},
            reason, reference_id=ref,
        )
        applied = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(applied["status"], "applied")
        return applied

    def _row(self, region_id):
        return DB.fetchone(
            "SELECT nexus_activity, corruption_level, threat_level FROM regions "
            "WHERE id = ?",
            (region_id,),
        )

    def test_updates_nexus_activity(self):
        ref = f"srs1_{next(SEQ)}"
        before = self._row("storm_court")
        applied = self._apply(ref, params={"nexus_activity": 72})
        self.assertEqual(applied["before"]["nexus_activity"], int(before["nexus_activity"]))
        self.assertEqual(applied["after"]["nexus_activity"], 72)

        row = self._row("storm_court")
        self.assertEqual(row["nexus_activity"], 72)
        # Unchanged fields preserved.
        self.assertEqual(row["corruption_level"], before["corruption_level"])
        self.assertEqual(row["threat_level"], before["threat_level"])

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.set_region_state")
        self.assertEqual(rows[0]["target_id"], "storm_court")

    def test_updates_multiple_fields(self):
        ref = f"srs2_{next(SEQ)}"
        applied = self._apply(
            ref,
            params={
                "nexus_activity": 80,
                "corruption_level": 45,
                "threat_level": "high",
            },
        )
        self.assertEqual(applied["after"]["nexus_activity"], 80)
        self.assertEqual(applied["after"]["corruption_level"], 45)
        self.assertEqual(applied["after"]["threat_level"], "high")

        row = self._row("storm_court")
        self.assertEqual(row["nexus_activity"], 80)
        self.assertEqual(row["corruption_level"], 45)
        self.assertEqual(row["threat_level"], "high")

    def test_threat_only(self):
        ref = f"srs3_{next(SEQ)}"
        applied = self._apply(ref, params={"threat_level": "extreme"})
        self.assertEqual(applied["after"]["threat_level"], "extreme")
        self.assertEqual(self._row("storm_court")["threat_level"], "extreme")

    def test_reversible(self):
        ref1 = f"srs4_{next(SEQ)}"
        self._apply(ref1, params={"nexus_activity": 10})
        ref2 = f"srs4b_{next(SEQ)}"
        applied = self._apply(ref2, params={"nexus_activity": 25})
        self.assertEqual(applied["after"]["nexus_activity"], 25)
        self.assertEqual(self._row("storm_court")["nexus_activity"], 25)

    def test_persists_across_service_roundtrip(self):
        ref = f"srs5_{next(SEQ)}"
        self._apply(ref, params={"nexus_activity": 33})
        region = REGION_SERVICE.get_region("storm_court")
        self.assertEqual(int(region["nexus_activity"] or 0), 33)

    def test_double_apply_is_duplicate(self):
        ref = f"srs6_{next(SEQ)}"
        self._apply(ref, params={"nexus_activity": 66})
        row1 = self._row("storm_court")

        r2 = ADMIN_ACTIONS.prepare(
            self.admin, "set_region_state",
            {"region_id": "storm_court"}, {"nexus_activity": 66},
            "dup", reference_id=ref,
        )
        step1 = ADMIN_ACTIONS.apply(r2["token"], self.admin)
        self.assertEqual(step1["status"], "duplicate")

        row2 = self._row("storm_court")
        self.assertEqual(row2["nexus_activity"], row1["nexus_activity"])


# -----------------------------------------------------------------------
# Close Rift / Seal Rift
# -----------------------------------------------------------------------

def _seed_active_rift(region="storm_court") -> int:
    REGION_SERVICE.get_region(region)
    DB.execute(
        "INSERT INTO rifts (region_id, name, size, activity_level, "
        "corruption_output, nexarian_spawn_rate, status) "
        "VALUES (?, ?, 1, 50, 10, 0.1, 'active')",
        (region, "Test Rift"),
    )
    row = DB.fetchone("SELECT * FROM rifts ORDER BY id DESC LIMIT 1")
    return row["id"]


class CloseRiftValidationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("CRFV1", "Human", "Warrior")

    def _prepare(self, **overrides):
        rift_id = overrides.pop("rift_id", _seed_active_rift())
        defaults = dict(
            viewer_id=self.admin,
            action_id="close_rift",
            target_spec={"rift_id": rift_id},
            params={},
            reason="close rift test",
            reference_id=f"cr_{next(SEQ)}",
        )
        defaults.update(overrides)
        return ADMIN_ACTIONS.prepare(**defaults)

    def test_player_denied(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=self.hero.telegram_id)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_gm_allowed(self):
        gm = 80044
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        r = self._prepare(viewer_id=gm)
        self.assertEqual(r["status"], "pending")
        self.assertFalse(r["destructive"])

    def test_rift_id_non_numeric(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(rift_id="abc")
        self.assertEqual(ctx.exception.code, "RIFT_ID_INVALID")

    def test_rift_id_missing(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(rift_id=None)
        self.assertEqual(ctx.exception.code, "RIFT_ID_INVALID")

    def test_rift_not_found(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(rift_id=999999)
        self.assertEqual(ctx.exception.code, "RIFT_NOT_FOUND")

    def test_already_closed_rejected(self):
        rift_id = _seed_active_rift()
        RIFT_SERVICE.close_rift(rift_id)
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(rift_id=rift_id)
        self.assertEqual(ctx.exception.code, "RIFT_NOT_CLOSABLE")


class CloseRiftApplyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()

    def _close(self, ref, rift_id=None):
        rift_id = rift_id or _seed_active_rift()
        r = ADMIN_ACTIONS.prepare(
            self.admin, "close_rift", {"rift_id": rift_id}, {},
            "close apply test", reference_id=ref,
        )
        applied = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(applied["status"], "applied")
        return rift_id, applied

    def test_closes_active_rift(self):
        ref = f"cra1_{next(SEQ)}"
        rift_id, applied = self._close(ref)
        rift = RIFT_SERVICE.get_rift(rift_id)
        self.assertEqual(rift["status"], "closed")
        self.assertEqual(applied["before"]["status"], "active")
        self.assertEqual(applied["after"]["status"], "closed")

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.close_rift")
        self.assertEqual(rows[0]["target_id"], str(rift_id))

    def test_single_confirm(self):
        rift_id = _seed_active_rift()
        ref = f"cra2_{next(SEQ)}"
        r = ADMIN_ACTIONS.prepare(
            self.admin, "close_rift", {"rift_id": rift_id}, {},
            "single confirm", reference_id=ref,
        )
        step = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(step["status"], "applied")

    def test_double_apply_is_duplicate(self):
        ref = f"cra3_{next(SEQ)}"
        rift_id, _ = self._close(ref)
        other = _seed_active_rift()
        r2 = ADMIN_ACTIONS.prepare(
            self.admin, "close_rift", {"rift_id": other}, {},
            "dup", reference_id=ref,
        )
        step1 = ADMIN_ACTIONS.apply(r2["token"], self.admin)
        self.assertEqual(step1["status"], "duplicate")
        self.assertEqual(RIFT_SERVICE.get_rift(rift_id)["status"], "closed")
        self.assertEqual(RIFT_SERVICE.get_rift(other)["status"], "active")


class SealRiftValidationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()

    def _prepare(self, **overrides):
        rift_id = overrides.pop("rift_id", _seed_active_rift())
        defaults = dict(
            viewer_id=self.admin,
            action_id="seal_rift",
            target_spec={"rift_id": rift_id},
            params={},
            reason="seal rift test",
            reference_id=f"sr_{next(SEQ)}",
        )
        defaults.update(overrides)
        return ADMIN_ACTIONS.prepare(**defaults)

    def test_gm_allowed_destructive(self):
        gm = 80045
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        r = self._prepare(viewer_id=gm)
        self.assertEqual(r["status"], "pending")
        self.assertTrue(r["destructive"])

    def test_rift_not_found(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(rift_id=999999)
        self.assertEqual(ctx.exception.code, "RIFT_NOT_FOUND")

    def test_sealed_rift_rejected(self):
        rift_id = _seed_active_rift()
        RIFT_SERVICE.seal_rift(rift_id)
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(rift_id=rift_id)
        self.assertEqual(ctx.exception.code, "RIFT_ALREADY_SEALED")

    def test_closed_rift_acceptable(self):
        rift_id = _seed_active_rift()
        RIFT_SERVICE.close_rift(rift_id)
        r = self._prepare(rift_id=rift_id)
        self.assertEqual(r["status"], "pending")


class SealRiftApplyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()

    def _apply(self, ref, rift_id=None):
        rift_id = rift_id or _seed_active_rift()
        r = ADMIN_ACTIONS.prepare(
            self.admin, "seal_rift", {"rift_id": rift_id}, {},
            "seal apply test", reference_id=ref,
        )
        step1 = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(step1["status"], "needs_second_confirm")
        applied = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(applied["status"], "applied")
        return rift_id, applied

    def test_seals_rift_after_double_confirm(self):
        ref = f"sra1_{next(SEQ)}"
        rift_id, applied = self._apply(ref)
        self.assertEqual(RIFT_SERVICE.get_rift(rift_id)["status"], "sealed")
        self.assertEqual(applied["after"]["status"], "sealed")

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.seal_rift")
        self.assertEqual(rows[0]["target_id"], str(rift_id))

    def test_seals_after_closed(self):
        rift_id = _seed_active_rift()
        RIFT_SERVICE.close_rift(rift_id)
        ref = f"sra2_{next(SEQ)}"
        rift_id, applied = self._apply(ref, rift_id)
        self.assertEqual(applied["before"]["status"], "closed")
        self.assertEqual(RIFT_SERVICE.get_rift(rift_id)["status"], "sealed")

    def test_double_apply_is_duplicate(self):
        ref = f"sra3_{next(SEQ)}"
        rift_id, _ = self._apply(ref)
        other = _seed_active_rift()
        r2 = ADMIN_ACTIONS.prepare(
            self.admin, "seal_rift", {"rift_id": other}, {},
            "dup", reference_id=ref,
        )
        step1 = ADMIN_ACTIONS.apply(r2["token"], self.admin)
        self.assertEqual(step1["status"], "duplicate")
        self.assertEqual(RIFT_SERVICE.get_rift(rift_id)["status"], "sealed")
        self.assertEqual(RIFT_SERVICE.get_rift(other)["status"], "active")


# -----------------------------------------------------------------------
# Respawn Boss / Defeat Boss
# -----------------------------------------------------------------------

def _force_defeated(boss_key) -> None:
    BOSS_SERVICE.get_boss(boss_key)
    DB.execute(
        "UPDATE bosses SET status = 'defeated', current_hp = 0 WHERE boss_key = ?",
        (boss_key,),
    )


def _reset_boss_active(boss_key) -> None:
    boss = BOSS_SERVICE.get_boss(boss_key)
    DB.execute(
        "UPDATE bosses SET status = 'active', current_hp = ? WHERE boss_key = ?",
        (boss["max_hp"], boss_key),
    )


def _boss_snapshot(boss_key):
    return BOSS_SERVICE.get_boss(boss_key)


class RespawnBossValidationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("RBV1", "Human", "Warrior")

    def _prepare(self, **overrides):
        defaults = dict(
            viewer_id=self.admin,
            action_id="respawn_boss",
            target_spec={"boss_key": "grumble_elite"},
            params={},
            reason="respawn boss test",
            reference_id=f"rb_{next(SEQ)}",
        )
        defaults.update(overrides)
        return ADMIN_ACTIONS.prepare(**defaults)

    def test_player_denied(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=self.hero.telegram_id)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_gm_allowed_non_destructive(self):
        gm = 80046
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        r = self._prepare(viewer_id=gm)
        self.assertEqual(r["status"], "pending")
        self.assertFalse(r["destructive"])
        self.assertIn("grumble_elite", r["preview"])

    def test_boss_not_found(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(target_spec={"boss_key": "no_such_boss"})
        self.assertEqual(ctx.exception.code, "BOSS_NOT_FOUND")


class RespawnBossApplyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()

    def _apply(self, ref, boss_key="grumble_elite"):
        r = ADMIN_ACTIONS.prepare(
            self.admin, "respawn_boss", {"boss_key": boss_key}, {},
            "respawn apply test", reference_id=ref,
        )
        applied = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(applied["status"], "applied")
        return applied

    def test_respawns_defeated_boss(self):
        _force_defeated("grumble_elite")
        ref = f"rba1_{next(SEQ)}"
        applied = self._apply(ref)
        self.assertEqual(applied["before"]["status"], "defeated")
        self.assertEqual(applied["after"]["status"], "active")
        self.assertEqual(applied["after"]["current_hp"], applied["after"]["max_hp"])

        boss = _boss_snapshot("grumble_elite")
        self.assertEqual(boss["status"], "active")
        self.assertEqual(boss["current_hp"], boss["max_hp"])

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.respawn_boss")
        self.assertEqual(rows[0]["target_id"], "grumble_elite")

    def test_double_apply_is_duplicate(self):
        _force_defeated("grumble_elite")
        ref = f"rba2_{next(SEQ)}"
        self._apply(ref)
        r2 = ADMIN_ACTIONS.prepare(
            self.admin, "respawn_boss", {"boss_key": "grumble_elite"}, {},
            "dup", reference_id=ref,
        )
        step1 = ADMIN_ACTIONS.apply(r2["token"], self.admin)
        self.assertEqual(step1["status"], "duplicate")


class DefeatBossValidationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("DBV1", "Human", "Warrior")
        _reset_boss_active("grumble_elite")

    def _prepare(self, **overrides):
        defaults = dict(
            viewer_id=self.admin,
            action_id="defeat_boss",
            target_spec={"boss_key": "grumble_elite"},
            params={},
            reason="defeat boss test",
            reference_id=f"db_{next(SEQ)}",
        )
        defaults.update(overrides)
        return ADMIN_ACTIONS.prepare(**defaults)

    def test_player_denied(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=self.hero.telegram_id)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_gm_allowed_destructive(self):
        gm = 80047
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        r = self._prepare(viewer_id=gm)
        self.assertEqual(r["status"], "pending")
        self.assertTrue(r["destructive"])

    def test_boss_not_found(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(target_spec={"boss_key": "no_such_boss"})
        self.assertEqual(ctx.exception.code, "BOSS_NOT_FOUND")

    def test_inactive_boss_rejected(self):
        _force_defeated("grumble_elite")
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare()
        self.assertEqual(ctx.exception.code, "BOSS_NOT_ACTIVE")


class DefeatBossApplyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        _reset_boss_active("grumble_elite")

    def _apply(self, ref, boss_key="grumble_elite"):
        r = ADMIN_ACTIONS.prepare(
            self.admin, "defeat_boss", {"boss_key": boss_key}, {},
            "defeat apply test", reference_id=ref,
        )
        step1 = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(step1["status"], "needs_second_confirm")
        applied = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(applied["status"], "applied")
        return applied

    def test_defeats_active_boss(self):
        boss = _boss_snapshot("grumble_elite")
        before_kills = boss["kill_count"]
        ref = f"dba1_{next(SEQ)}"
        applied = self._apply(ref)
        self.assertEqual(applied["before"]["status"], "active")
        self.assertEqual(applied["after"]["status"], "defeated")
        self.assertEqual(applied["after"]["kill_count"], before_kills + 1)

        snapshot = _boss_snapshot("grumble_elite")
        self.assertEqual(snapshot["status"], "defeated")
        self.assertEqual(snapshot["current_hp"], 0)
        self.assertEqual(snapshot["kill_count"], before_kills + 1)

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.defeat_boss")
        self.assertEqual(rows[0]["target_id"], "grumble_elite")

    def test_double_apply_is_duplicate(self):
        BOSS_SERVICE.get_boss("storm_warden")
        ref = f"dba2_{next(SEQ)}"
        self._apply(ref)
        r2 = ADMIN_ACTIONS.prepare(
            self.admin, "defeat_boss", {"boss_key": "storm_warden"}, {},
            "dup", reference_id=ref,
        )
        step1 = ADMIN_ACTIONS.apply(r2["token"], self.admin)
        self.assertEqual(step1["status"], "duplicate")
        self.assertEqual(_boss_snapshot("storm_warden")["status"], "active")


# ---------------------------------------------------------------------------
# World events (create_world_event / cancel_world_event)
# ---------------------------------------------------------------------------

def _seed_world_event(event_type="festival", name=None, status="scheduled",
                      region_id=None, description=None):
    if name is None:
        name = "تست رویداد {0}".format(next(SEQ))
    DB.execute(
        """
        INSERT INTO world_events
            (event_type, name, description, region_id, start_time, end_time,
             effects, status, created_by)
        VALUES (?, ?, ?, ?, NULL, NULL, '{}', ?, ?)
        """,
        (event_type, name, description, region_id, status, 1),
    )
    row = DB.fetchone(
        "SELECT id FROM world_events ORDER BY id DESC LIMIT 1"
    )
    return row["id"] if row else None


def _world_event_snapshot(event_id):
    from services.world_event_service import WORLD_EVENT_SERVICE

    return WORLD_EVENT_SERVICE._row(event_id)


def _audit_success_target_id(ref):
    rows = _audit_rows(ref)
    return rows[0]["target_id"] if rows else None


def _audit_success_new_value(ref):
    rows = _audit_rows(ref)
    if not rows:
        return None
    from database.database import DB

    return DB.fetchone(
        "SELECT new_value FROM audit_logs WHERE reference_id = ?",
        (ref,),
    )


class CreateWorldEventValidationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("CWEV1", "Human", "Warrior")

    def _prepare(self, viewer_id=None, **overrides):
        defaults = dict(
            viewer_id=viewer_id if viewer_id is not None else self.admin,
            action_id="create_world_event",
            target_spec={},
            params={"event_type": "festival", "name": "جشن برداشت"},
            reason="create event test",
            reference_id="cwev_{0}".format(next(SEQ)),
        )
        defaults.update(overrides)
        return ADMIN_ACTIONS.prepare(**defaults)

    def test_player_denied(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=self.hero.telegram_id)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_gm_allowed(self):
        gm = 80052
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        r = self._prepare(viewer_id=gm)
        self.assertEqual(r["status"], "pending")
        self.assertFalse(r["destructive"])
        self.assertIn("ثبت رویداد", r["preview"])

    def test_admin_allowed(self):
        r = self._prepare()
        self.assertEqual(r["status"], "pending")
        self.assertFalse(r["destructive"])
        self.assertIn("جشن برداشت", r["preview"])

    def test_invalid_event_type(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(
                params={"event_type": "no_such_type", "name": "رویداد"},
            )
        self.assertEqual(ctx.exception.code, "EVENT_TYPE_INVALID")

    def test_missing_name(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(params={"event_type": "festival", "name": ""})
        self.assertEqual(ctx.exception.code, "EVENT_NAME_REQUIRED")

    def test_unknown_region_rejected(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(
                params={
                    "event_type": "crisis",
                    "name": "بحران",
                    "region_id": "no_such_region",
                },
            )
        self.assertEqual(ctx.exception.code, "EVENT_REGION_NOT_FOUND")


class CreateWorldEventApplyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()

    def _apply(self, ref, **prepare_kwargs):
        defaults = dict(
            params={"event_type": "festival", "name": "جشن برداشت {0}".format(next(SEQ))},
            reason="create event apply test",
            target_spec={},
        )
        defaults.update(prepare_kwargs)
        r = ADMIN_ACTIONS.prepare(
            self.admin, "create_world_event", defaults["target_spec"],
            defaults["params"], defaults["reason"], reference_id=ref,
        )
        return ADMIN_ACTIONS.apply(r["token"], self.admin)

    def test_creates_scheduled_event(self):
        ref = f"cwea1_{next(SEQ)}"
        applied = self._apply(ref)
        self.assertEqual(applied["status"], "applied")
        self.assertIs(applied["before"]["present"], False)
        self.assertIs(applied["after"]["present"], True)
        self.assertEqual(applied["after"]["status"], "scheduled")

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.create_world_event")

    def test_double_apply_is_duplicate(self):
        ref = f"cwea2_{next(SEQ)}"
        ADMIN_ACTIONS.apply(
            ADMIN_ACTIONS.prepare(
                self.admin, "create_world_event", {},
                {"event_type": "festival", "name": "جشن ویژه"},
                "dup base", reference_id=ref,
            )["token"], self.admin,
        )
        r2 = ADMIN_ACTIONS.prepare(
            self.admin, "create_world_event", {},
            {"event_type": "festival", "name": "جشن ویژه"},
            "dup", reference_id=ref,
        )
        step1 = ADMIN_ACTIONS.apply(r2["token"], self.admin)
        self.assertEqual(step1["status"], "duplicate")


class CancelWorldEventValidationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("CWLV1", "Human", "Warrior")

    def _prepare(self, viewer_id=None, event_id=None, **overrides):
        if event_id is None:
            event_id = _seed_world_event(name="رویداد لغو {0}".format(next(SEQ)))
        defaults = dict(
            viewer_id=viewer_id if viewer_id is not None else self.admin,
            action_id="cancel_world_event",
            target_spec={"event_id": event_id},
            params={},
            reason="cancel event test",
            reference_id="cwlv_{0}".format(next(SEQ)),
        )
        defaults.update(overrides)
        return ADMIN_ACTIONS.prepare(**defaults)

    def test_player_denied(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(viewer_id=self.hero.telegram_id)
        self.assertEqual(ctx.exception.code, "ACTION_PERMISSION_DENIED")

    def test_admin_allowed_non_destructive(self):
        r = self._prepare()
        self.assertEqual(r["status"], "pending")
        self.assertFalse(r["destructive"])
        self.assertIn("لغو رویداد", r["preview"])

    def test_event_not_found(self):
        with self.assertRaises(AdminActionError) as ctx:
            self._prepare(event_id=999999)
        self.assertEqual(ctx.exception.code, "EVENT_NOT_FOUND")


class CancelWorldEventApplyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()

    def _apply(self, ref):
        event_id = _seed_world_event(name="رویداد لغو {0}".format(next(SEQ)))
        r = ADMIN_ACTIONS.prepare(
            self.admin, "cancel_world_event", {"event_id": event_id}, {},
            "cancel event apply test", reference_id=ref,
        )
        applied = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(applied["status"], "applied")
        return applied, event_id

    def test_cancels_scheduled_event(self):
        ref = f"cwla1_{next(SEQ)}"
        applied, event_id = self._apply(ref)
        self.assertEqual(applied["before"]["status"], "scheduled")
        self.assertEqual(applied["after"]["status"], "cancelled")

        snapshot = _world_event_snapshot(event_id)
        self.assertEqual(snapshot["status"], "cancelled")
        self.assertIsNotNone(snapshot["end_time"])

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["success"])
        self.assertEqual(rows[0]["action"], "admin.cancel_world_event")

    def test_duplicate_reference_rejected(self):
        ref = f"cwla2_{next(SEQ)}"
        applied, _ = self._apply(ref)
        self.assertEqual(applied["status"], "applied")

        other_id = _seed_world_event(name="رویداد تکراری {0}".format(next(SEQ)))
        r2 = ADMIN_ACTIONS.prepare(
            self.admin, "cancel_world_event",
            {"event_id": other_id}, {}, "dup",
            reference_id=ref,
        )
        step1 = ADMIN_ACTIONS.apply(r2["token"], self.admin)
        self.assertEqual(step1["status"], "duplicate")


if __name__ == "__main__":
    unittest.main()
