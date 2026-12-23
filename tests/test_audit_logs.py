"""Admin Audit Logs — the authoritative "who changed what, when" trail.

The audit log is distinct from the economy ledger (financial truth) and the
combat event bus (in-game events): it records management/system operations.
Covers the admin panel contract: permission gate, success/failure recording,
actor/target/reference/timestamp/metadata fidelity, pagination, result caps,
secret redaction and the absence of any tampering path in the service API.
"""

import unittest

from tests.helpers import setup_isolated_db, seed_users

setup_isolated_db("audit_logs")

from database.database import DB  # noqa: E402
from services.logging_service import LOGGER, format_audit_panel  # noqa: E402
from services.permissions import PERMISSION_SERVICE, Role  # noqa: E402


OWNER_TID = 1
ADMIN_TID = 70003
ACTOR_TID = 80001
ACTOR_TID2 = 80002


def _wipe_audit():
    DB.execute("DELETE FROM audit_logs")


def _record(action, actor_id=ACTOR_TID, target=("character", "42"),
            success=True, reference_id="casino:poker:99", **metadata):
    LOGGER.audit(
        action, actor_id, target[0], target[1],
        success=success, reference_id=reference_id, **metadata,
    )


class AuditRecordingTest(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID, ADMIN_TID, ACTOR_TID, ACTOR_TID2)
        PERMISSION_SERVICE._user_roles[ADMIN_TID] = Role.ADMIN
        _wipe_audit()

    def test_successful_action_recorded(self):
        _record("character.death_override", success=True,
                old_value={"hp": 5}, new_value={"hp": 0},
                reason="کرش GM")
        row = LOGGER.get_audit_logs(limit=50)[0]
        self.assertEqual(row["action"], "character.death_override")
        self.assertTrue(row["success"])
        self.assertEqual(row["actor_id"], ACTOR_TID)
        self.assertEqual(row["target_type"], "character")
        self.assertEqual(row["target_id"], "42")
        self.assertEqual(row["reference_id"], "casino:poker:99")
        self.assertEqual(row["old_value"], {"hp": 5})
        self.assertEqual(row["new_value"], {"hp": 0})
        self.assertIsNotNone(row["created_at"])

    def test_failed_action_recorded(self):
        _record("economy.withdraw", success=False, reason="موجودی ناکافی")
        rows = LOGGER.get_audit_logs(success=False)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["success"])
        self.assertEqual(LOGGER.get_audit_logs(success=True), [])

    def test_actor_filter_and_name(self):
        _record("character.created")
        _record("skill.unlock", actor_id=ACTOR_TID2, target=("character", "7"))
        panel = LOGGER.get_audit_panel(viewer_id=ADMIN_TID, actor_id=ACTOR_TID)
        self.assertEqual(len(panel["entries"]), 1)
        self.assertEqual(panel["entries"][0]["action"], "character.created")
        self.assertEqual(panel["entries"][0]["actor_name"], f"User{ACTOR_TID}")

    def test_target_and_reference_id_filters(self):
        _record("bank.withdraw", target=("account", "5"), reference_id="tx:abc")
        _record("bank.withdraw", target=("account", "9"), reference_id="tx:xyz")
        rows = LOGGER.get_audit_logs(target_type="account", target_id="5")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reference_id"], "tx:abc")
        rows = LOGGER.get_audit_logs(reference_id="tx:xyz")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["target_id"], "9")

    def test_timestamp_and_metadata_recorded(self):
        _record("bank.settle", reference_id=None,
                amount=1500, currency="XEL", extra_flag=True)
        row = LOGGER.get_audit_logs(limit=50)[0]
        self.assertIsInstance(row["created_at"], str)
        self.assertTrue(row["created_at"], "timestamp must be present")
        meta = row["metadata"]
        self.assertEqual(meta["amount"], 1500)
        self.assertEqual(meta["currency"], "XEL")
        self.assertTrue(meta["extra_flag"])


class AuditPaginationTest(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID, ADMIN_TID, ACTOR_TID)
        PERMISSION_SERVICE._user_roles[ADMIN_TID] = Role.ADMIN
        _wipe_audit()
        for i in range(25):
            LOGGER.audit(
                f"op.{i}", ACTOR_TID, "system", str(i),
                reference_id=f"ref:{i}",
            )

    def test_paging_shape(self):
        admin_ok = LOGGER.get_audit_panel(viewer_id=ADMIN_TID, page=1, page_size=10)
        self.assertEqual(admin_ok["total"], 25)
        self.assertEqual(admin_ok["total_pages"], 3)
        self.assertEqual(len(admin_ok["entries"]), 10)
        p2 = LOGGER.get_audit_panel(viewer_id=ADMIN_TID, page=2, page_size=10)
        self.assertEqual(len(p2["entries"]), 10)
        p3 = LOGGER.get_audit_panel(viewer_id=ADMIN_TID, page=3, page_size=10)
        self.assertEqual(len(p3["entries"]), 5)

    def test_newest_first(self):
        panel = LOGGER.get_audit_panel(viewer_id=ADMIN_TID, page=1, page_size=5)
        actions = [e["action"] for e in panel["entries"]]
        self.assertEqual(actions, ["op.24", "op.23", "op.22", "op.21", "op.20"])

    def test_out_of_range_page_is_empty(self):
        panel = LOGGER.get_audit_panel(viewer_id=ADMIN_TID, page=99, page_size=10)
        self.assertEqual(panel["entries"], [])

    def test_result_count_cap(self):
        panel = LOGGER.get_audit_panel(viewer_id=ADMIN_TID, page=1, page_size=999)
        self.assertEqual(panel["page_size"], 20)
        self.assertEqual(len(panel["entries"]), 20)
        many = LOGGER.get_audit_logs(limit=10_000)
        self.assertLessEqual(len(many), 500)


class AuditPermissionGateTest(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID, ADMIN_TID, ACTOR_TID)
        _wipe_audit()
        _record("bank.withdraw")

    def test_player_cannot_view_audit(self):
        PERMISSION_SERVICE._user_roles[ACTOR_TID] = Role.PLAYER
        self.assertIsNone(
            LOGGER.get_audit_panel(viewer_id=ACTOR_TID)
        )

    def test_admin_can_view_audit(self):
        PERMISSION_SERVICE._user_roles[ADMIN_TID] = Role.ADMIN
        panel = LOGGER.get_audit_panel(viewer_id=ADMIN_TID)
        self.assertIsNotNone(panel)
        self.assertEqual(len(panel["entries"]), 1)

    def test_gm_cannot_view_audit(self):
        PERMISSION_SERVICE._user_roles[ACTOR_TID] = Role.GM
        self.assertIsNone(
            LOGGER.get_audit_panel(viewer_id=ACTOR_TID)
        )


class AuditFormatterTest(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID, ADMIN_TID, ACTOR_TID)
        PERMISSION_SERVICE._user_roles[ADMIN_TID] = Role.ADMIN
        _wipe_audit()
        _record(
            "bank.settle", success=True,
            reference_id="casino:poker:wager-1",
            api_token="SUPER-SECRET-TOKEN-VALUE",
            nested={"credentials": {"api_key": "nds-ak-42"}},
            amount=9000,
        )

    def test_renders_panel(self):
        text = format_audit_panel(LOGGER.get_audit_panel(viewer_id=ADMIN_TID))
        self.assertIn("bank.settle", text)
        self.assertIn("casino:poker:wager-1", text)
        self.assertIn("character:42", text)
        self.assertIn("✅", text)

    def test_secrets_redacted_in_display(self):
        text = format_audit_panel(LOGGER.get_audit_panel(viewer_id=ADMIN_TID))
        self.assertNotIn("SUPER-SECRET-TOKEN-VALUE", text)
        self.assertNotIn("nds-ak-42", text)


class AuditTamperResistanceTest(unittest.TestCase):
    def setUp(self):
        seed_users(OWNER_TID, ADMIN_TID, ACTOR_TID)
        PERMISSION_SERVICE._user_roles[ADMIN_TID] = Role.ADMIN
        _wipe_audit()
        _record("bank.withdraw")

    def test_no_delete_or_edit_method_on_service(self):
        for forbidden in ("delete_audit", "clear_audit", "wipe_audit",
                          "edit_audit", "update_audit", "purge_audit"):
            self.assertFalse(
                hasattr(LOGGER, forbidden),
                f"LoggingService must not expose {forbidden}",
            )

    def test_admin_read_path_is_read_only(self):
        before = LOGGER.get_audit_panel(viewer_id=ADMIN_TID)
        # A second read, plus filtered reads, must not mutate the trail.
        LOGGER.get_audit_panel(viewer_id=ADMIN_TID, success=False)
        LOGGER.get_audit_logs(target_type="character")
        after = LOGGER.get_audit_panel(viewer_id=ADMIN_TID)
        self.assertEqual(before["total"], after["total"])
        self.assertEqual(
            len(LOGGER.get_audit_logs()),
            1,
        )


if __name__ == "__main__":
    unittest.main()