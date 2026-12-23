"""Admin Action Framework: atomicity + audit-redaction guarantees.

Covers the two gaps closed in "fix: make admin actions atomic and audit-safe":

1. Atomicity — ``AdminActionService._run`` owns the transaction boundary, so a
   failure part-way through an action leaves the database at the exact
   pre-action snapshot. Proven three ways: a synthetic ``FailingTestAction``
   (m1 succeeds, m2 raises, m3 must never run) plus the real
   ``remove_item`` and ``revive_character`` actions driven into a mid-way
   failure. Also asserts the failure is audited and the confirmation token
   cannot be replayed.

2. Audit redaction — ``LOGGER.audit`` redacts *before* persistence, so the
   ``audit_logs`` table itself never holds secrets, for nested dicts, lists
   and tuples alike.

Delta-scoped: owns its own id prefixes to avoid cross-module collisions.
"""

import itertools
import json
import unittest
from unittest import mock

from tests.helpers import setup_isolated_db, seed_users, create_test_character

setup_isolated_db("admin_actions_atomicity")

from database.database import DB  # noqa: E402
from services.admin_actions import (  # noqa: E402
    AdminActionBase,
    AdminActionError,
    ADMIN_ACTIONS,
    ACTION_REGISTRY,
    register_action,
)
from services.character_service import CHARACTER_SERVICE  # noqa: E402
from services.inventory_service import INVENTORY_SERVICE  # noqa: E402
from services.logging_service import LOGGER  # noqa: E402
from services.permissions import PERMISSION_SERVICE, Role, Permission  # noqa: E402


OWNER_TID = 1
ADMIN_TID = 80110
SEQ = itertools.count(1)


def _seed_admin():
    seed_users(OWNER_TID, ADMIN_TID)
    PERMISSION_SERVICE.set_role(ADMIN_TID, Role.ADMIN, assigned_by=OWNER_TID)
    return ADMIN_TID


def _insert_item(item_id, name):
    DB.execute(
        """
        INSERT INTO items (id, name, item_type, sub_type, rarity, value,
                           stackable, max_stack, effects)
        VALUES (?, ?, 'weapon', 'sword', 'common', 100, 1, 99, '{}')
        """,
        (item_id, name),
    )


def _give(character_id, item_id, quantity):
    DB.execute(
        "INSERT INTO inventories (character_id, item_id, quantity, is_equipped) "
        "VALUES (?, ?, ?, 0)",
        (character_id, item_id, quantity),
    )


def _inventory_total(character_id, item_id):
    row = DB.fetchone(
        "SELECT COALESCE(SUM(quantity), 0) AS total FROM inventories "
        "WHERE character_id = ? AND item_id = ?",
        (character_id, item_id),
    )
    return row["total"]


def _audit_rows(reference_id):
    rows = DB.fetchall(
        "SELECT action, success, reference_id, target_type, target_id "
        "FROM audit_logs WHERE reference_id = ? ORDER BY id",
        (reference_id,),
    )
    return [dict(r) for r in rows]


# -----------------------------------------------------------------------
# 1. Generic proof: the framework, not the action, owns the boundary
# -----------------------------------------------------------------------

PROBE_TABLE = "_atomicity_probe"


class FailingTestAction(AdminActionBase):
    """Deliberately does m1 → raise → m3 and records how far it got.

    Registered only for the duration of the tests below.
    """

    action_id = "failing_test_action"
    label = "Failing Test Action"
    permission = Permission.ADMIN_ITEM_GRANT
    target_type = "character"
    requires_confirmation = True
    destructive = False

    def validate_target(self, spec):
        return {"character_id": int(spec["character_id"]), "character_name": "probe"}

    def validate_params(self, params, target=None):
        return {}

    def apply(self, actor_id, target, params, reason, reference_id=None):
        # mutation #1 — must be rolled back
        DB.execute(
            "INSERT INTO {0} (character_id, step) VALUES (?, 'm1')".format(PROBE_TABLE),
            (target["character_id"],),
        )
        # mutation #2 — blows up after m1 is already written
        DB.execute(
            "INSERT INTO {0} (character_id, step) VALUES (?, 'm2_partial')".format(
                PROBE_TABLE
            ),
            (target["character_id"],),
        )
        raise AdminActionError("DOMAIN_REJECTED", "boom after m1")
        # mutation #3 — must never run
        DB.execute(
            "INSERT INTO {0} (character_id, step) VALUES (?, 'm3')".format(PROBE_TABLE),
            (target["character_id"],),
        )

    def snapshot(self, target, params):
        row = DB.fetchone(
            "SELECT COUNT(*) AS n FROM {0} WHERE character_id = ?".format(PROBE_TABLE),
            (target["character_id"],),
        )
        return {"steps": row["n"]}


def _create_probe_table():
    DB.execute(
        "CREATE TABLE IF NOT EXISTS {0} ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, character_id INTEGER, step TEXT)".format(
            PROBE_TABLE
        )
    )


def _probe_steps(character_id):
    return [
        r["step"]
        for r in DB.fetchall(
            "SELECT step FROM {0} WHERE character_id = ? ORDER BY id".format(PROBE_TABLE),
            (character_id,),
        )
    ]


class FrameworkAtomicityTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("AFA1", "Human", "Warrior")
        _create_probe_table()
        DB.execute("DELETE FROM {0}".format(PROBE_TABLE))
        register_action(FailingTestAction())
        self.addCleanup(ACTION_REGISTRY.pop, FailingTestAction.action_id, None)

    def test_partial_failure_rolls_back_every_mutation(self):
        ref = f"atomic_{next(SEQ)}"
        r = ADMIN_ACTIONS.prepare(
            self.admin,
            FailingTestAction.action_id,
            {"character_id": self.hero.id},
            {},
            "atomicity probe",
            reference_id=ref,
        )
        token = r["token"]

        with self.assertRaises(AdminActionError):
            ADMIN_ACTIONS.apply(token, self.admin)

        # m1 and m2 were both written before the failure, m3 never ran, and the
        # framework rolled the whole thing back.
        self.assertEqual(_probe_steps(self.hero.id), [])

    def test_failure_is_audited(self):
        ref = f"atomic_{next(SEQ)}"
        r = ADMIN_ACTIONS.prepare(
            self.admin,
            FailingTestAction.action_id,
            {"character_id": self.hero.id},
            {},
            "atomicity probe",
            reference_id=ref,
        )
        with self.assertRaises(AdminActionError):
            ADMIN_ACTIONS.apply(r["token"], self.admin)

        rows = _audit_rows(ref)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["success"], 0)
        self.assertEqual(rows[0]["target_type"], "character")
        self.assertEqual(rows[0]["target_id"], str(self.hero.id))

    def test_token_cannot_be_replayed_after_failure(self):
        ref = f"atomic_{next(SEQ)}"
        r = ADMIN_ACTIONS.prepare(
            self.admin,
            FailingTestAction.action_id,
            {"character_id": self.hero.id},
            {},
            "atomicity probe",
            reference_id=ref,
        )
        token = r["token"]
        with self.assertRaises(AdminActionError):
            ADMIN_ACTIONS.apply(token, self.admin)

        # The pending confirmation was consumed by the first attempt.
        with self.assertRaises(AdminActionError) as ctx:
            ADMIN_ACTIONS.apply(token, self.admin)
        self.assertEqual(ctx.exception.code, "CONFIRMATION_NOT_FOUND")
        self.assertEqual(_probe_steps(self.hero.id), [])


# -----------------------------------------------------------------------
# 2. Real actions driven into a mid-way failure
# -----------------------------------------------------------------------

class RealActionAtomicityTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("AFA2", "Human", "Warrior")

    def test_remove_item_rolls_back_partial_domain_write(self):
        item_id = f"aar_{next(SEQ)}"
        _insert_item(item_id, "Atomic Sword")
        _give(self.hero.id, item_id, 5)
        before = _inventory_total(self.hero.id, item_id)
        self.assertEqual(before, 5)

        def remove_then_fail(*args, **kwargs):
            # Simulates a domain service that performs its first write and
            # then hits an error before finishing the operation.
            DB.execute(
                "UPDATE inventories SET quantity = quantity - 1 "
                "WHERE character_id = ? AND item_id = ?",
                (self.hero.id, item_id),
            )
            raise ValueError("domain blew up mid-operation")

        ref = f"rmatomic_{next(SEQ)}"
        r = ADMIN_ACTIONS.prepare(
            self.admin,
            "remove_item",
            {"character_id": self.hero.id},
            {"item_id": item_id, "quantity": 1},
            "atomicity probe",
            reference_id=ref,
        )
        # remove_item is destructive → two confirmation presses.
        first = ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(first["status"], "needs_second_confirm")

        with mock.patch.object(
            INVENTORY_SERVICE, "remove_item", side_effect=remove_then_fail
        ):
            with self.assertRaises(AdminActionError):
                ADMIN_ACTIONS.apply(r["token"], self.admin)

        # The partial decrement from the domain service was rolled back.
        self.assertEqual(_inventory_total(self.hero.id, item_id), before)

        rows = _audit_rows(ref)
        self.assertTrue(any(row["success"] == 0 for row in rows))

    def test_revive_character_rolls_back_partial_domain_write(self):
        char = self.hero
        ok, _ = CHARACTER_SERVICE.modify_combat_state(
            char.id, hp_delta=-999999, reason="atomicity_kill"
        )
        self.assertTrue(ok)
        self.assertTrue(
            CHARACTER_SERVICE.get_character(char.id).combat_state.is_dead
        )

        def revive_then_fail(*args, **kwargs):
            # First write of the revive lands, then the operation fails.
            DB.execute("UPDATE characters SET hp = 1 WHERE id = ?", (char.id,))
            raise ValueError("domain blew up mid-operation")

        ref = f"revatomic_{next(SEQ)}"
        r = ADMIN_ACTIONS.prepare(
            self.admin,
            "revive_character",
            {"character_id": char.id},
            {},
            "atomicity probe",
            reference_id=ref,
        )

        with mock.patch.object(
            CHARACTER_SERVICE, "revive_character", side_effect=revive_then_fail
        ):
            with self.assertRaises(AdminActionError) as ctx:
                ADMIN_ACTIONS.apply(r["token"], self.admin)
        self.assertEqual(ctx.exception.code, "ACTION_REJECTED")

        after = CHARACTER_SERVICE.get_character(char.id)
        # Still dead, and the partial hp write was rolled back.
        self.assertTrue(after.combat_state.is_dead)
        row = DB.fetchone("SELECT hp FROM characters WHERE id = ?", (char.id,))
        self.assertNotEqual(row["hp"], 1)

        rows = _audit_rows(ref)
        self.assertTrue(any(row["success"] == 0 for row in rows))


# -----------------------------------------------------------------------
# 3. Audit redaction happens before persistence
# -----------------------------------------------------------------------

class AuditRedactionPersistenceTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.ref = f"redact_{next(SEQ)}"

    def _stored_metadata(self):
        row = DB.fetchone(
            "SELECT metadata, old_value, new_value FROM audit_logs "
            "WHERE reference_id = ? ORDER BY id DESC LIMIT 1",
            (self.ref,),
        )
        return row

    def test_secret_is_redacted_in_the_database(self):
        LOGGER.audit(
            action="test.redact",
            actor_id=self.admin,
            target_type="character",
            target_id="1",
            reason="redaction test",
            reference_id=self.ref,
            success=True,
            token="SUPER_SECRET",
            nested={"api_key": "ABC123"},
        )
        row = self._stored_metadata()
        self.assertIsNotNone(row)
        raw = row["metadata"]
        self.assertNotIn("SUPER_SECRET", raw)
        self.assertNotIn("ABC123", raw)

        stored = json.loads(raw)
        self.assertEqual(stored["token"], "[REDACTED]")
        self.assertEqual(stored["nested"]["api_key"], "[REDACTED]")

    def test_secrets_inside_lists_and_tuples_are_redacted(self):
        LOGGER.audit(
            action="test.redact.nested",
            actor_id=self.admin,
            target_type="character",
            target_id="1",
            reason="redaction test",
            reference_id=self.ref,
            success=True,
            accounts=[
                {"password": "hunter2"},
                {"nested_deep": [{"secret": "s3cr3t"}]},
            ],
            pair=({"bearer": "tok_live"},),
        )
        row = self._stored_metadata()
        raw = row["metadata"]
        self.assertNotIn("hunter2", raw)
        self.assertNotIn("s3cr3t", raw)
        self.assertNotIn("tok_live", raw)

        stored = json.loads(raw)
        self.assertEqual(stored["accounts"][0]["password"], "[REDACTED]")
        self.assertEqual(
            stored["accounts"][1]["nested_deep"][0]["secret"], "[REDACTED]"
        )
        self.assertEqual(stored["pair"][0]["bearer"], "[REDACTED]")

    def test_old_and_new_value_columns_are_redacted_too(self):
        LOGGER.audit(
            action="test.redact.values",
            actor_id=self.admin,
            target_type="character",
            target_id="1",
            old_value={"api_key": "OLD_SECRET"},
            new_value={"token": "NEW_SECRET"},
            reason="redaction test",
            reference_id=self.ref,
            success=True,
        )
        row = self._stored_metadata()
        self.assertNotIn("OLD_SECRET", row["old_value"])
        self.assertNotIn("NEW_SECRET", row["new_value"])
        self.assertEqual(json.loads(row["old_value"])["api_key"], "[REDACTED]")
        self.assertEqual(json.loads(row["new_value"])["token"], "[REDACTED]")


if __name__ == "__main__":
    unittest.main()
