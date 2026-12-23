"""Admin Users/Characters tab (read-only v1).

Covers the contract the user specified: admins can search (telegram_id /
character_id / name), filter (active/dead/inactive, owner) and paginate
through users and characters, and inspect full user/character detail
snapshots — with the property that this phase introduces NO mutations at all.
Enforces that a character/user id coming from a Telegram button is never
trusted by itself: the viewer permission is re-checked on every entry point.

Tests are delta/search-scoped: the suite shares one SQLite file per process,
so every assertion is constrained to ids/prefixes this module owns.
"""

import itertools
import os
import unittest

from tests.helpers import setup_isolated_db, seed_users, create_test_character, create_character

setup_isolated_db("admin_users")

from database.database import DB  # noqa: E402
from services.admin_user_service import (  # noqa: E402
    ADMIN_USERS,
    format_admin_users_panel,
    format_admin_user_detail,
    format_admin_chars_panel,
    format_admin_character_detail,
)
from services.permissions import PERMISSION_SERVICE, Role  # noqa: E402
from services.bank_service import BANK_SERVICE  # noqa: E402


OWNER_TID = 1
ADMIN_TID = 70004

# Each setUp must own fresh ids/names: character creation is capped at one
# active character per user, so per-test owners are minted from this counter.
SEQ = itertools.count(1)


def _seed_admin():
    seed_users(OWNER_TID, ADMIN_TID)
    PERMISSION_SERVICE.set_role(ADMIN_TID, Role.ADMIN, assigned_by=OWNER_TID)
    return ADMIN_TID


class AdminUsersPermissionGateTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("UPG1", "Human", "Warrior")

    def test_player_sees_nothing(self):
        viewer = self.hero.telegram_id
        self.assertIsNone(ADMIN_USERS.list_users(viewer_id=viewer))
        self.assertIsNone(
            ADMIN_USERS.get_user_detail(viewer_id=viewer, telegram_id=viewer)
        )
        self.assertIsNone(ADMIN_USERS.list_characters(viewer_id=viewer))
        self.assertIsNone(
            ADMIN_USERS.get_character_detail(viewer_id=viewer, character_id=self.hero.id)
        )

    def test_gm_has_no_admin_view_permissions(self):
        gm = 90077
        seed_users(gm)
        PERMISSION_SERVICE.set_role(gm, Role.GM, assigned_by=OWNER_TID)
        self.assertIsNone(ADMIN_USERS.list_users(viewer_id=gm))
        self.assertIsNone(ADMIN_USERS.list_characters(viewer_id=gm))

    def test_admin_can_list_but_separate_gates(self):
        users = ADMIN_USERS.list_users(viewer_id=self.admin, search=str(ADMIN_TID))
        self.assertIsNotNone(users)
        self.assertEqual(users["total"], 1)
        self.assertEqual(users["entries"][0]["telegram_id"], ADMIN_TID)
        chars = ADMIN_USERS.list_characters(viewer_id=self.admin, search="UPG")
        self.assertIsNotNone(chars)
        self.assertEqual(chars["total"], 1)

    def test_callback_id_never_trusted_alone(self):
        # A player knows a valid character_id and user telegram_id, but the
        # service re-checks the viewer's permissions regardless.
        self.assertIsNone(
            ADMIN_USERS.get_character_detail(
                viewer_id=self.hero.telegram_id, character_id=self.hero.id,
            )
        )
        self.assertIsNone(
            ADMIN_USERS.get_user_detail(
                viewer_id=self.hero.telegram_id, telegram_id=self.hero.telegram_id,
            )
        )


class AdminUserSearchPaginationTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.tids = [99101, 99102, 99103, 99104, 99105]
        self.extra = list(range(99200, 99220))
        for i, tid in enumerate(self.tids + self.extra):
            seed_users(tid)
            DB.execute(
                "UPDATE users SET first_name = ?, username = ? WHERE telegram_id = ?",
                (f"ScopeUser{i:03d}", f"scope{i:03d}", tid),
            )
            DB.execute(
                "UPDATE users SET updated_at = datetime('2026-01-01 00:00:00', '+' || ? || ' minutes') "
                "WHERE telegram_id = ?",
                (i, tid),
            )

    def test_search_by_telegram_id(self):
        panel = ADMIN_USERS.list_users(
            viewer_id=self.admin, search=str(self.tids[2])
        )
        self.assertEqual(panel["total"], 1)
        self.assertEqual(panel["entries"][0]["telegram_id"], self.tids[2])

    def test_search_by_name_substring(self):
        first = ADMIN_USERS.list_users(viewer_id=self.admin, search="ScopeUser004")
        self.assertEqual(first["total"], 1)
        # Non-numeric search hits usernames/first names via LIKE:
        all_scope = ADMIN_USERS.list_users(viewer_id=self.admin, search="ScopeUser")
        self.assertEqual(all_scope["total"], 25)

    def test_numeric_search_is_an_exact_telegram_lookup(self):
        panel = ADMIN_USERS.list_users(viewer_id=self.admin, search="988987")
        self.assertEqual(panel["total"], 0)  # no telegram_id equals this exactly

    def test_pagination_shape_and_cap(self):
        panel = ADMIN_USERS.list_users(
            viewer_id=self.admin, page=1, page_size=10, search="ScopeUser"
        )
        self.assertEqual(panel["page_size"], 10)
        self.assertEqual(panel["total"], 25)
        self.assertEqual(len(panel["entries"]), 10)
        self.assertEqual(panel["total_pages"], 3)
        last = ADMIN_USERS.list_users(
            viewer_id=self.admin, page=3, page_size=10, search="ScopeUser"
        )
        self.assertEqual(len(last["entries"]), 5)
        cap = ADMIN_USERS.list_users(
            viewer_id=self.admin, page=1, page_size=999, search="ScopeUser"
        )
        self.assertEqual(cap["page_size"], 20)

    def test_users_newest_first(self):
        # updated_at is set by creation index; the returned entries must be
        # sorted newest-first (timestamp DESC), with equal stamps tie-broken
        # by telegram_id ASC — checked relatively so shared-DB residue cannot
        # affect the assertion.
        panel = ADMIN_USERS.list_users(
            viewer_id=self.admin, page=1, page_size=25, search="ScopeUser"
        )
        stamps = [e["last_activity"] for e in panel["entries"]]
        self.assertEqual(stamps, sorted(stamps, reverse=True))


class AdminUserDetailTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.owner = 99300 + next(SEQ)
        seed_users(self.owner)
        self.char = create_character(self.owner, "AUD1", "Human", "Warrior")
        # The service enforces one active character per user, so the dead
        # sibling is inserted directly for the account-state snapshot.
        DB.execute(
            "INSERT INTO characters (telegram_id, name, race_id, specialization_id, is_active, is_dead) "
            "VALUES (?, ?, 'Human', 'Warrior', 1, 1)",
            (self.owner, "AUD-DEAD"),
        )
        ok, err, _ = BANK_SERVICE.deposit(
            self.char.id, 777, "user detail deposit", f"aud:dep:{next(SEQ)}",
            actor_id=OWNER_TID,
        )
        self.assertTrue(ok, err)

    def test_user_detail_fields(self):
        d = ADMIN_USERS.get_user_detail(viewer_id=self.admin, telegram_id=self.owner)
        self.assertIsNotNone(d)
        self.assertEqual(d["telegram_id"], self.owner)
        self.assertEqual(d["active_characters"], 1)
        self.assertEqual(d["dead_characters"], 1)
        expected_balance = DB.fetchone(
            "SELECT COALESCE(SUM(a.balance), 0) AS b FROM accounts a "
            "JOIN characters c ON c.id = a.character_id WHERE c.telegram_id = ?",
            (self.owner,),
        )["b"]
        self.assertEqual(int(d["total_balance_xel"]), int(expected_balance))
        self.assertIn("role", d)
        self.assertIn("created_at", d)
        self.assertIn("updated_at", d)

    def test_user_detail_missing_user(self):
        self.assertIsNone(
            ADMIN_USERS.get_user_detail(viewer_id=self.admin, telegram_id=999_999)
        )


class AdminCharacterListFilterTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.nb = next(SEQ)
        self.prefix = f"ACL{self.nb}"
        self.alive = create_test_character(self.prefix + "1", "Human", "Warrior")
        self.dead = create_test_character(self.prefix + "2", "Elf", "Healer")
        self.inactive = create_test_character(self.prefix + "3", "Dragon", "Thinker")
        DB.execute("UPDATE characters SET is_dead = 1 WHERE id = ?", (self.dead.id,))
        DB.execute("UPDATE characters SET is_active = 0 WHERE id = ?", (self.inactive.id,))
        DB.execute(
            "UPDATE characters SET level = 11, combat_rank = 'S' WHERE id = ?",
            (self.alive.id,),
        )

    def _scoped(self, **kwargs):
        return ADMIN_USERS.list_characters(
            viewer_id=self.admin, search=self.prefix, **kwargs
        )

    def test_status_filters(self):
        all_panel = self._scoped()
        self.assertEqual(all_panel["total"], 3)
        dead = self._scoped(status="dead")
        self.assertEqual(dead["total"], 1)
        self.assertEqual(dead["entries"][0]["id"], self.dead.id)
        active = self._scoped(status="active")
        self.assertEqual(active["total"], 1)
        inactive = self._scoped(status="inactive")
        self.assertEqual(inactive["total"], 1)

    def test_search_by_character_id_and_name(self):
        by_id = ADMIN_USERS.list_characters(
            viewer_id=self.admin, search=str(self.alive.id)
        )
        self.assertEqual(by_id["total"], 1)
        self.assertEqual(by_id["entries"][0]["name"], self.alive.name)
        by_name = ADMIN_USERS.list_characters(
            viewer_id=self.admin, search=self.prefix + "3"
        )
        self.assertEqual(by_name["entries"][0]["id"], self.inactive.id)

    def test_owner_filter(self):
        owner_panel = ADMIN_USERS.list_characters(
            viewer_id=self.admin, owner=self.inactive.telegram_id
        )
        self.assertEqual(owner_panel["total"], 1)
        self.assertEqual(owner_panel["entries"][0]["id"], self.inactive.id)

    def test_level_and_rank_surface(self):
        panel = self._scoped(status="active")
        entry = panel["entries"][0]
        self.assertEqual(entry["level"], 11)
        self.assertEqual(entry["rank"], "S")

    def test_character_pagination(self):
        for i in range(20):
            create_test_character(f"{self.prefix}{i:03d}", "Human", "Warrior")
        panel = ADMIN_USERS.list_characters(
            viewer_id=self.admin, page=1, page_size=10, search=self.prefix
        )
        self.assertEqual(panel["total"], 23)
        self.assertEqual(len(panel["entries"]), 10)
        self.assertEqual(panel["total_pages"], 3)


class AdminCharacterDetailTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        owner = 99400 + next(SEQ)
        seed_users(owner)
        self.char = create_character(owner, "ACD1", "Human", "Warrior")
        ok, err, _ = BANK_SERVICE.deposit(
            self.char.id, 5000, "detail deposit", f"acd:dep:{next(SEQ)}",
            actor_id=OWNER_TID,
        )
        self.assertTrue(ok, err)
        DB.execute(
            "INSERT OR IGNORE INTO items (id, name, item_type) VALUES ('test_sword', 'Test Sword', 'weapon')"
        )
        DB.execute(
            "INSERT INTO inventories (character_id, item_id, quantity, is_equipped) VALUES (?, ?, 2, 1)",
            (self.char.id, "test_sword"),
        )
        self.mission_code = f"MIS-{1000 + next(SEQ)}"
        DB.execute(
            "INSERT INTO missions (mission_code, name, difficulty, status) VALUES (?, 'Save the Nexus', 'A', 'active')",
            (self.mission_code,),
        )
        mission_id = DB.fetchone(
            "SELECT id FROM missions WHERE mission_code = ?", (self.mission_code,)
        )["id"]
        DB.execute(
            "INSERT INTO mission_participants (mission_id, character_id, status) VALUES (?, ?, 'active')",
            (mission_id, self.char.id),
        )
        DB.execute(
            "INSERT INTO combat_sessions (session_type, status) VALUES ('pve', 'active')"
        )
        session_id = DB.fetchone(
            "SELECT id FROM combat_sessions ORDER BY id DESC LIMIT 1"
        )["id"]
        DB.execute(
            "INSERT INTO combat_participants (session_id, character_id, is_active) VALUES (?, ?, 1)",
            (session_id, self.char.id),
        )

    def test_character_detail_fields(self):
        d = ADMIN_USERS.get_character_detail(
            viewer_id=self.admin, character_id=self.char.id
        )
        self.assertIsNotNone(d)
        self.assertEqual(d["id"], self.char.id)
        self.assertEqual(d["name"], "ACD1")
        self.assertEqual(d["race_id"], "Human")
        self.assertEqual(d["specialization_id"], "Warrior")
        self.assertEqual(d["level"], 1)
        self.assertIn("combat_rank", d)
        self.assertIn("death_count", d)
        for k in ("hp", "max_hp", "current_stamina", "max_stamina", "current_mana", "max_mana"):
            self.assertIn(k, d)
        expected = DB.fetchone(
            "SELECT balance FROM accounts WHERE character_id = ?", (self.char.id,)
        )["balance"]
        self.assertEqual(int(d["balance_xel"]), expected)
        self.assertEqual(d["inventory"]["kinds"], 1)
        self.assertEqual(d["inventory"]["total"], 2)
        self.assertEqual(d["inventory"]["equipped"], 2)
        self.assertEqual(len(d["active_missions"]), 1)
        self.assertEqual(d["active_missions"][0]["mission_code"], self.mission_code)
        self.assertEqual(len(d["open_combats"]), 1)
        self.assertEqual(d["open_combats"][0]["session_type"], "pve")

    def test_character_detail_balance_zero_when_no_account(self):
        plain = create_test_character("ACD2", "Elf", "Healer")
        DB.execute("DELETE FROM accounts WHERE character_id = ?", (plain.id,))
        d = ADMIN_USERS.get_character_detail(
            viewer_id=self.admin, character_id=plain.id
        )
        self.assertEqual(int(d["balance_xel"]), 0)


class AdminUserReadOnlyTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        self.hero = create_test_character("ARO1", "Human", "Warrior")

    def test_service_source_contains_no_writes(self):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "services", "admin_user_service.py",
        )
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        for token in ("INSERT INTO", "UPDATE ", "DELETE FROM", "DROP TABLE"):
            self.assertNotIn(token, source, f"read-only contract broken: {token}")

    def test_no_mutator_methods_exposed(self):
        for name in dir(ADMIN_USERS):
            if name.startswith("_"):
                continue
            for banned in ("set", "delete", "update", "revive", "grant", "modify", "create"):
                self.assertNotIn(
                    banned, name.lower(),
                    f"mutator-like method found: {name}",
                )

    def test_repeated_reads_do_not_mutate(self):
        before = ADMIN_USERS.list_characters(viewer_id=self.admin, search="ARO")
        self.assertGreater(before["total"], 0)
        ADMIN_USERS.get_character_detail(
            viewer_id=self.admin, character_id=before["entries"][0]["id"],
        )
        ADMIN_USERS.get_user_detail(
            viewer_id=self.admin, telegram_id=before["entries"][0]["owner_id"],
        )
        after = ADMIN_USERS.list_characters(viewer_id=self.admin, search="ARO")
        self.assertEqual(before["total"], after["total"])


class AdminUserFormatterTest(unittest.TestCase):
    def setUp(self):
        self.admin = _seed_admin()
        create_test_character("AFM1", "Human", "Warrior")

    def test_panel_and_detail_formatters_render(self):
        users = ADMIN_USERS.list_users(viewer_id=self.admin, search=str(ADMIN_TID))
        self.assertIn("Users", format_admin_users_panel(users))
        chars = ADMIN_USERS.list_characters(viewer_id=self.admin, search="AFM")
        self.assertIn("Characters", format_admin_chars_panel(chars))
        cid = chars["entries"][0]["id"]
        detail = ADMIN_USERS.get_character_detail(viewer_id=self.admin, character_id=cid)
        text = format_admin_character_detail(detail)
        self.assertIn(detail["name"], text)
        self.assertIn("Character Detail", text)
        user_detail = ADMIN_USERS.get_user_detail(
            viewer_id=self.admin, telegram_id=detail["telegram_id"],
        )
        self.assertIn("User Detail", format_admin_user_detail(user_detail))


if __name__ == "__main__":
    unittest.main()