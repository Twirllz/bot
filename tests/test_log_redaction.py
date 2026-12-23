"""Error/Critical log path must not persist secrets either.

`LoggingService.log()` writes to `audit_logs` for two reasons: the AUDIT
category and the ERROR/CRITICAL levels. Previously only `audit()` redacted,
so an exception logged at ERROR level (e.g. an auth failure carrying a
token) stored its metadata raw.

Redaction now lives in `_write_audit_log`, the single choke point every
persisted row passes through.

Delta-scoped: owns its own id prefixes to avoid cross-module collisions.
"""

import json
import unittest

from tests.helpers import setup_isolated_db, seed_users

setup_isolated_db("log_redaction")

from database.database import DB  # noqa: E402
from services.logging_service import LOGGER, LogCategory, LogLevel  # noqa: E402
from services.permissions import PERMISSION_SERVICE, Role  # noqa: E402


ACTOR_TID = 80210


def _seed_actor():
    seed_users(1, ACTOR_TID)
    PERMISSION_SERVICE.set_role(ACTOR_TID, Role.ADMIN, assigned_by=1)
    return ACTOR_TID


def _last_row(action):
    row = DB.fetchone(
        "SELECT metadata, old_value, new_value, reason FROM audit_logs "
        "WHERE action = ? ORDER BY id DESC LIMIT 1",
        (action,),
    )
    return row


class ErrorPathRedactionTest(unittest.TestCase):
    def setUp(self):
        self.actor = _seed_actor()

    def test_error_level_metadata_is_redacted_in_the_database(self):
        LOGGER.log(
            LogCategory.SYSTEM,
            LogLevel.ERROR,
            "auth.failed",
            actor_id=self.actor,
            metadata={
                "token": "secret_abc",
                "api_key": "xyz",
                "user": "someone",
            },
        )
        row = _last_row("auth.failed")
        self.assertIsNotNone(row)
        raw = row["metadata"]
        self.assertNotIn("secret_abc", raw)
        self.assertNotIn("xyz", raw)

        stored = json.loads(raw)
        self.assertEqual(stored["token"], "[REDACTED]")
        self.assertEqual(stored["api_key"], "[REDACTED]")
        # Non-sensitive keys survive so the log stays useful.
        self.assertEqual(stored["user"], "someone")

    def test_critical_level_metadata_is_redacted(self):
        LOGGER.log(
            LogCategory.SYSTEM,
            LogLevel.CRITICAL,
            "auth.critical",
            actor_id=self.actor,
            metadata={"secret": "s3cr3t", "nested": [{"password": "hunter2"}]},
        )
        row = _last_row("auth.critical")
        raw = row["metadata"]
        self.assertNotIn("s3cr3t", raw)
        self.assertNotIn("hunter2", raw)

        stored = json.loads(raw)
        self.assertEqual(stored["secret"], "[REDACTED]")
        self.assertEqual(stored["nested"][0]["password"], "[REDACTED]")

    def test_error_reason_and_value_columns_are_redacted(self):
        LOGGER.log(
            LogCategory.SYSTEM,
            LogLevel.ERROR,
            "auth.with_values",
            actor_id=self.actor,
            metadata={
                "reason": "rejected",
                "old_value": {"api_key": "OLD"},
                "new_value": {"token": "NEW"},
            },
        )
        row = _last_row("auth.with_values")
        self.assertNotIn("OLD", row["old_value"])
        self.assertNotIn("NEW", row["new_value"])
        self.assertEqual(json.loads(row["old_value"])["api_key"], "[REDACTED]")
        self.assertEqual(json.loads(row["new_value"])["token"], "[REDACTED]")

    def test_audit_path_stays_redacted(self):
        LOGGER.audit(
            action="auth.audit",
            actor_id=self.actor,
            target_type="user",
            target_id=str(self.actor),
            reason="audit path",
            reference_id="reftoken1",
            token="secret_audit",
        )
        row = _last_row("auth.audit")
        self.assertNotIn("secret_audit", row["metadata"])
        self.assertEqual(json.loads(row["metadata"])["token"], "[REDACTED]")

    def test_non_persisted_levels_are_unaffected(self):
        # DEBUG/INFO on a non-audit category writes no audit row at all.
        before = DB.fetchone("SELECT COUNT(*) AS n FROM audit_logs")["n"]
        LOGGER.log(
            LogCategory.COMBAT,
            LogLevel.DEBUG,
            "combat.debug_marker",
            actor_id=self.actor,
            metadata={"token": "not_persisted"},
        )
        after = DB.fetchone("SELECT COUNT(*) AS n FROM audit_logs")["n"]
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
