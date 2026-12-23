"""Helpers for the Exelia automated test suite.

Every test module must call ``setup_isolated_db(label)`` at the very top,
BEFORE importing any ``services.*`` / ``config.*`` module, so the database
path is resolved from the environment at import time.
"""

import os
import shutil
import tempfile


def setup_isolated_db(label: str) -> str:
    """Point every Exelia module at a fresh, empty SQLite DB for one test module."""
    test_dir = os.path.join(tempfile.gettempdir(), f"exelia_tests_{label}")
    shutil.rmtree(test_dir, ignore_errors=True)
    os.makedirs(test_dir, exist_ok=True)
    os.environ["EXELIA_DATABASE_PATH"] = os.path.join(test_dir, "test.db")
    os.environ["EXELIA_BOT_TOKEN"] = "test"
    os.environ["EXELIA_OWNER_IDS"] = "1"
    return test_dir


def seed_users(*telegram_ids: int):
    from database.database import DB

    for tid in telegram_ids:
        DB.execute(
            "INSERT OR IGNORE INTO users (telegram_id, first_name) VALUES (?, ?)",
            (tid, f"User{tid}"),
        )


def seed_skills(*skill_ids: str):
    """Ensure each starting-skill (given by display name) exists in `skills`.

    The default catalog seeds real snake_case ids (e.g. ``power_strike``), so a
    name is only inserted as a stub row when it does not resolve to a seed."""
    from database.database import DB

    for sid in skill_ids:
        resolved = DB.fetchone("SELECT id FROM skills WHERE name = ?", (sid,))
        if resolved:
            continue
        DB.execute(
            "INSERT OR IGNORE INTO skills (id, name, skill_type, target_type) VALUES (?, ?, 'active', 'enemy')",
            (sid, sid),
        )


def create_character(owner_id: int, name: str, race="Human", spec="Warrior"):
    """Create a character through the service, seeding FK prerequisites."""
    from config.game_config import Race, Specialization

    race_enum = next(r for r in Race if r.value == race)
    spec_enum = next(s for s in Specialization if s.value == spec)
    seed_skills(*_starting_skills(spec))
    from services.character_service import CHARACTER_SERVICE

    return CHARACTER_SERVICE.create_character(owner_id, name, race_enum, spec_enum)


_owner_counter = [9000]


def create_test_character(name: str, race="Human", spec="Warrior"):
    """Create a character with a unique owner so tests never hit per-user limits."""
    _owner_counter[0] += 1
    seed_users(_owner_counter[0])
    return create_character(_owner_counter[0], name, race, spec)


def reset_accounts(*character_ids: int):
    """Zero out balances for these characters. The idempotency map is global
    (transaction_id is unique across the whole ledger), so wipe all entries."""
    from database.database import DB

    DB.execute("DELETE FROM ledger_entries")
    for cid in character_ids:
        DB.execute("UPDATE accounts SET balance = 0, total_income = 0, total_expenses = 0 WHERE character_id = ?", (cid,))


def _starting_skills(spec: str):
    from config.game_config import SPECIALIZATION_ATTRIBUTES, Specialization

    spec_enum = next(s for s in Specialization if s.value == spec)
    return SPECIALIZATION_ATTRIBUTES[spec_enum].starting_skills