import sqlite3
import threading
from pathlib import Path
from contextlib import contextmanager
from typing import Optional, List, Dict, Any, Generator
from config.settings import CONFIG
from config.game_config import RACE_ATTRIBUTES, Race
from database.profile_schema import create_profile_tables, migrate_profile_schema


class Database:
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or CONFIG.DATABASE_PATH
        self._local = threading.local()
        self._init_database()

    def _init_database(self):
        with self._get_connection() as conn:
            cursor = conn.cursor()
            self._create_tables(cursor)
            self._migrate(cursor)
            conn.commit()

    def _migrate(self, cursor: sqlite3.Cursor):
        def has_column(table: str, column: str) -> bool:
            cols = cursor.execute(f"PRAGMA table_info({table})").fetchall()
            return any(c[1] == column for c in cols)

        if has_column("combat_participants", "has_acted") is False:
            cursor.execute("ALTER TABLE combat_participants ADD COLUMN has_acted INTEGER DEFAULT 0")

        if has_column("combat_logs", "reflect_damage") is False:
            cursor.execute("ALTER TABLE combat_logs ADD COLUMN reflect_damage INTEGER DEFAULT 0")
        if has_column("combat_logs", "invulnerable_blocked") is False:
            cursor.execute("ALTER TABLE combat_logs ADD COLUMN invulnerable_blocked INTEGER DEFAULT 0")

        if has_column("combat_participants", "entity_type") is False:
            cursor.execute("ALTER TABLE combat_participants ADD COLUMN entity_type TEXT NOT NULL DEFAULT 'player'")
        if has_column("combat_participants", "entity_key") is False:
            cursor.execute("ALTER TABLE combat_participants ADD COLUMN entity_key TEXT")

        if has_column("ledger_entries", "balance_before") is False:
            cursor.execute("ALTER TABLE ledger_entries ADD COLUMN balance_before INTEGER")
        if has_column("ledger_entries", "metadata") is False:
            cursor.execute("ALTER TABLE ledger_entries ADD COLUMN metadata TEXT")

        if has_column("combat_sessions", "rules_version") is False:
            cursor.execute("ALTER TABLE combat_sessions ADD COLUMN rules_version INTEGER")
        if has_column("combat_sessions", "rules_signature") is False:
            cursor.execute("ALTER TABLE combat_sessions ADD COLUMN rules_signature TEXT")

        if has_column("combat_sessions", "turn_deadline_at") is False:
            cursor.execute("ALTER TABLE combat_sessions ADD COLUMN turn_deadline_at TEXT")

        if has_column("missions", "ends_at") is False:
            cursor.execute("ALTER TABLE missions ADD COLUMN ends_at TIMESTAMP")

        if has_column("missions", "auto_complete") is False:
            cursor.execute("ALTER TABLE missions ADD COLUMN auto_complete INTEGER DEFAULT 0")
        if has_column("missions", "completion_rule") is False:
            cursor.execute("ALTER TABLE missions ADD COLUMN completion_rule TEXT DEFAULT 'all'")

        if has_column("nexarians", "rift_id") is False:
            cursor.execute("ALTER TABLE nexarians ADD COLUMN rift_id INTEGER")

        if has_column("audit_logs", "success") is False:
            cursor.execute("ALTER TABLE audit_logs ADD COLUMN success INTEGER DEFAULT 1")
        if has_column("audit_logs", "reference_id") is False:
            cursor.execute("ALTER TABLE audit_logs ADD COLUMN reference_id TEXT")

        # Race display-name migration (legacy Cyphra -> Syphra).
        cursor.execute("UPDATE skills SET race_id = 'Syphra' WHERE race_id = 'Cyphra'")

        self._migrate_character_types(cursor)
        self._migrate_constraints(cursor)
        self._migrate_race_base_stats(cursor)
        migrate_profile_schema(cursor)

    def _migrate_character_types(self, cursor: sqlite3.Cursor):
        """Many-to-many character <-> type, preserving the legacy single type.

        ``characters.specialization_id`` stays as the "primary type" mirror.
        The trigger covers every INSERT path; the backfill runs only once so a
        later removal is never undone by a restart."""
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS character_types (
                character_id INTEGER NOT NULL,
                type_id TEXT NOT NULL,
                assigned_by INTEGER,
                assigned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (character_id, type_id),
                FOREIGN KEY (character_id) REFERENCES characters(id) ON DELETE CASCADE,
                FOREIGN KEY (type_id) REFERENCES specializations(id)
            )
        """)
        cursor.execute("""
            CREATE TRIGGER IF NOT EXISTS trg_character_primary_type
            AFTER INSERT ON characters
            WHEN NEW.specialization_id != 'Unassigned'
            BEGIN
                INSERT OR IGNORE INTO character_types (character_id, type_id)
                VALUES (NEW.id, NEW.specialization_id);
            END
        """)
        key = "character_types_migrated"
        if cursor.execute("SELECT 1 FROM system_settings WHERE key = ?", (key,)).fetchone():
            return
        cursor.execute("""
            INSERT OR IGNORE INTO character_types (character_id, type_id)
            SELECT id, specialization_id FROM characters
            WHERE specialization_id != 'Unassigned'
        """)
        cursor.execute("INSERT INTO system_settings (key, value) VALUES (?, '1')", (key,))

    def _migrate_constraints(self, cursor: sqlite3.Cursor):
        """v3.1 (Phase 3/P11): the database is the last line of defense.

        SQLite cannot ``ALTER TABLE ... ADD CHECK``, so for legacy databases
        the same invariants are enforced with triggers, plus a UNIQUE index on
        (session_id, character_id). Fresh databases also carry the CHECK
        constraints directly in their CREATE TABLE statements."""
        marker = cursor.execute(
            "SELECT value FROM system_settings WHERE key = 'constraints_v3_migrated'"
        ).fetchone()
        if marker is not None:
            return

        # Repair legacy duplicates (keep the first joiner per session) before
        # the unique index can exist.
        cursor.execute("""
            DELETE FROM combat_participants
            WHERE id NOT IN (
                SELECT MIN(id) FROM combat_participants
                GROUP BY session_id, character_id
            )
        """)
        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS uq_combat_participants
            ON combat_participants (session_id, character_id)
        """)

        # accounts: balance / totals must never be negative.
        cursor.execute("""
            CREATE TRIGGER IF NOT EXISTS trg_balance_nonnegative_insert
            BEFORE INSERT ON accounts
            WHEN NEW.balance < 0 OR NEW.total_income < 0 OR NEW.total_expenses < 0
            BEGIN SELECT RAISE(ABORT, 'balance cannot be negative'); END;
        """)
        cursor.execute("""
            CREATE TRIGGER IF NOT EXISTS trg_balance_nonnegative_update
            BEFORE UPDATE OF balance, total_income, total_expenses ON accounts
            WHEN NEW.balance < 0 OR NEW.total_income < 0 OR NEW.total_expenses < 0
            BEGIN SELECT RAISE(ABORT, 'balance cannot be negative'); END;
        """)

        # inventories: quantity / durability must never be negative.
        cursor.execute("""
            CREATE TRIGGER IF NOT EXISTS trg_inventory_quantity_nonnegative_insert
            BEFORE INSERT ON inventories
            WHEN NEW.quantity < 0 OR NEW.durability < 0
            BEGIN SELECT RAISE(ABORT, 'quantity/durability cannot be negative'); END;
        """)
        cursor.execute("""
            CREATE TRIGGER IF NOT EXISTS trg_inventory_quantity_nonnegative_update
            BEFORE UPDATE OF quantity, durability ON inventories
            WHEN NEW.quantity < 0 OR NEW.durability < 0
            BEGIN SELECT RAISE(ABORT, 'quantity/durability cannot be negative'); END;
        """)

        # characters: level >= 1, xp >= 0, hp >= 0.
        for col, msg, cond in (
            ("level", "level must be >= 1", "NEW.level < 1"),
            ("xp", "xp cannot be negative", "NEW.xp < 0"),
            ("hp", "hp cannot be negative", "NEW.hp < 0"),
        ):
            cursor.execute(
                f"""
                CREATE TRIGGER IF NOT EXISTS trg_character_{col}_insert
                BEFORE INSERT ON characters
                WHEN {cond}
                BEGIN SELECT RAISE(ABORT, '{msg}'); END;
                """
            )
            cursor.execute(
                f"""
                CREATE TRIGGER IF NOT EXISTS trg_character_{col}_update
                BEFORE UPDATE OF {col} ON characters
                WHEN {cond}
                BEGIN SELECT RAISE(ABORT, '{msg}'); END;
                """
            )

        cursor.execute(
            "INSERT INTO system_settings (key, value, description) VALUES (?, ?, ?)",
            ("constraints_v3_migrated", "1",
             "CHECK-equivalents via triggers + unique session/character (v3.1)"),
        )

    def _migrate_race_base_stats(self, cursor: sqlite3.Cursor):
        """v3 (Phase 3/C2.1): base stats used to have the race modifier baked in
        at creation AND re-applied by get_stat_with_race_mod (double-counting).
        This one-time fix subtracts the baked modifier so stored values are the
        pure base and the effective stat = base + modifier exactly once."""
        marker = cursor.execute(
            "SELECT value FROM system_settings WHERE key = 'race_base_stats_migrated'"
        ).fetchone()
        if marker is not None:
            return

        stat_cols = ["strength", "dexterity", "vigor", "stamina", "intelligence", "mana", "faith", "luck"]
        rows = cursor.execute(
            "SELECT id, race_id, strength, dexterity, vigor, stamina, intelligence, mana, faith, luck "
            "FROM characters"
        ).fetchall()
        for row in rows:
            race = row["race_id"]
            try:
                race_attrs = RACE_ATTRIBUTES.get(Race(race))
                mods = race_attrs.stat_modifiers if race_attrs else {}
            except ValueError:
                mods = {}
            values = [max(1, int(row[col] or 5) - mods.get(col, 0)) for col in stat_cols]
            cursor.execute(
                "UPDATE characters SET strength=?, dexterity=?, vigor=?, stamina=?, "
                "intelligence=?, mana=?, faith=?, luck=? WHERE id=?",
                (*values, row["id"]),
            )

        cursor.execute(
            "INSERT INTO system_settings (key, value, description) VALUES (?, ?, ?)",
            ("race_base_stats_migrated", "1", "Base stats stored without race modifiers (v3)"),
        )

    @contextmanager
    def _get_connection(self) -> Generator[sqlite3.Connection, None, None]:
        state = getattr(self._local, "tx", None)
        if state is not None:
            yield state[0]
            return
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection, None, None]:
        """Write-transaction with BEGIN IMMEDIATE. All reads+writes must use
        this single connection to stay atomic and serialized.

        Reentrant: a nested `transaction()` joins the outer one on the same
        connection through a SAVEPOINT instead of opening a second connection
        (a second BEGIN IMMEDIATE would fail with "database is locked"). This
        lets a caller own the transaction boundary while domain services
        nested inside it still participate in the same atomic unit."""
        state = getattr(self._local, "tx", None)
        if state is not None:
            conn, depth = state
            savepoint = "sp_{0}".format(depth + 1)
            conn.execute("SAVEPOINT {0}".format(savepoint))
            self._local.tx = (conn, depth + 1)
            try:
                yield conn
            except Exception:
                self._local.tx = (conn, depth)
                conn.execute("ROLLBACK TO SAVEPOINT {0}".format(savepoint))
                conn.execute("RELEASE SAVEPOINT {0}".format(savepoint))
                raise
            else:
                self._local.tx = (conn, depth)
                conn.execute("RELEASE SAVEPOINT {0}".format(savepoint))
            return

        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        self._local.tx = (conn, 0)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            self._local.tx = None
            conn.close()

    def _create_tables(self, cursor: sqlite3.Cursor):
        # =========================
        # USERS & PERMISSIONS
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                telegram_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT NOT NULL,
                language TEXT DEFAULT 'fa',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_roles (
                telegram_id INTEGER PRIMARY KEY,
                role TEXT NOT NULL DEFAULT 'player',
                assigned_by INTEGER,
                assigned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (telegram_id) REFERENCES users(telegram_id),
                FOREIGN KEY (assigned_by) REFERENCES users(telegram_id)
            )
        """)

        # =========================
        # RACES & SPECIALIZATIONS (Data-driven)
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS races (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                description TEXT,
                stat_modifiers TEXT,  -- JSON
                resistances TEXT,     -- JSON
                abilities TEXT,       -- JSON array
                nexus_interaction TEXT, -- JSON
                is_playable INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS specializations (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                description TEXT,
                primary_stats TEXT,   -- JSON array
                secondary_stats TEXT, -- JSON array
                combat_role TEXT,
                starting_skills TEXT, -- JSON array
                is_active INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # =========================
        # CHARACTERS
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS characters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                race_id TEXT NOT NULL,
                sylvaris INTEGER DEFAULT 1,
                specialization_id TEXT NOT NULL,
                level INTEGER DEFAULT 1,
                xp INTEGER DEFAULT 0,
                combat_rank TEXT DEFAULT 'D',
                -- Base Stats
                strength INTEGER DEFAULT 5,
                dexterity INTEGER DEFAULT 5,
                vigor INTEGER DEFAULT 5,
                stamina INTEGER DEFAULT 5,
                intelligence INTEGER DEFAULT 5,
                mana INTEGER DEFAULT 5,
                faith INTEGER DEFAULT 5,
                luck INTEGER DEFAULT 5,
                -- Stat Points
                unallocated_stat_points INTEGER DEFAULT 0,
                unallocated_skill_points INTEGER DEFAULT 0,
                -- Combat
                hp INTEGER DEFAULT 100,
                max_hp INTEGER DEFAULT 100,
                current_stamina INTEGER DEFAULT 100,
                max_stamina INTEGER DEFAULT 100,
                current_mana INTEGER DEFAULT 100,
                max_mana INTEGER DEFAULT 100,
                -- Status
                is_active INTEGER DEFAULT 1,
                is_dead INTEGER DEFAULT 0,
                death_count INTEGER DEFAULT 0,
                -- Timestamps
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                CHECK (level >= 1),
                CHECK (xp >= 0),
                CHECK (hp >= 0),
                CHECK (max_hp >= 1),
                FOREIGN KEY (telegram_id) REFERENCES users(telegram_id),
                FOREIGN KEY (race_id) REFERENCES races(id),
                FOREIGN KEY (specialization_id) REFERENCES specializations(id)
            )
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_characters_telegram_id ON characters(telegram_id)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_characters_active ON characters(is_active, telegram_id)
        """)

        # =========================
        # CHARACTER STATS HISTORY
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS character_stat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                character_id INTEGER NOT NULL,
                stat_name TEXT NOT NULL,
                old_value INTEGER NOT NULL,
                new_value INTEGER NOT NULL,
                change_reason TEXT,
                changed_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (character_id) REFERENCES characters(id),
                FOREIGN KEY (changed_by) REFERENCES users(telegram_id)
            )
        """)

        # =========================
        # ECONOMY
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                character_id INTEGER NOT NULL UNIQUE,
                balance INTEGER DEFAULT 0,
                total_income INTEGER DEFAULT 0,
                total_expenses INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                CHECK (balance >= 0),
                CHECK (total_income >= 0),
                CHECK (total_expenses >= 0),
                FOREIGN KEY (character_id) REFERENCES characters(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                from_account_id INTEGER,
                to_account_id INTEGER,
                amount INTEGER NOT NULL,
                balance_after INTEGER NOT NULL,
                transaction_type TEXT NOT NULL,
                reason TEXT,
                reference_id TEXT,  -- mission_id, shop_id, etc.
                reference_type TEXT, -- MISSION, SHOP, TRANSFER, ADMIN, etc.
                admin_id INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (from_account_id) REFERENCES accounts(id),
                FOREIGN KEY (to_account_id) REFERENCES accounts(id),
                FOREIGN KEY (admin_id) REFERENCES users(telegram_id)
            )
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_character ON transactions(from_account_id, to_account_id)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_type ON transactions(transaction_type)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_transactions_created ON transactions(created_at)
        """)

        # Ledger entries: double-entry bookkeeping. Every money movement writes
        # one entry per involved account. transaction_id groups them together.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS ledger_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_id TEXT NOT NULL,
                account_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,        -- signed: +credit / -debit
                balance_before INTEGER,
                balance_after INTEGER NOT NULL,
                entry_type TEXT NOT NULL,
                reason TEXT,
                reference_id TEXT,
                reference_type TEXT,
                actor_id INTEGER,
                metadata TEXT,                  -- JSON
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (account_id) REFERENCES accounts(id),
                FOREIGN KEY (actor_id) REFERENCES users(telegram_id),
                UNIQUE(transaction_id, account_id, entry_type)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_ledger_entries_txn ON ledger_entries(transaction_id)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_ledger_entries_account ON ledger_entries(account_id, created_at)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_ledger_entries_ref ON ledger_entries(reference_id, reference_type)
        """)

        # Escrow holds (Economy 2.0): XEL carved out of liquid balance and parked
        # against a deterministic hold_id (casino buys, contested fees, deposits).
        # While 'held' the money is neither liquid nor payable: release returns it
        # to the holder, settle pays it out to another account. hold_id UNIQUE.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS account_holds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hold_id TEXT NOT NULL UNIQUE,
                account_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                reason TEXT,
                reference_id TEXT,
                reference_type TEXT,
                status TEXT NOT NULL DEFAULT 'held', -- held | released | settled | cancelled
                created_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                released_at TIMESTAMP,
                FOREIGN KEY (account_id) REFERENCES accounts(id),
                FOREIGN KEY (character_id) REFERENCES characters(id),
                FOREIGN KEY (created_by) REFERENCES users(telegram_id),
                CHECK (amount > 0)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_account_holds_status ON account_holds(character_id, status)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_account_holds_ref ON account_holds(reference_id, status)
        """)

        # Bank house accounts (Bank API): casino tables, event organizers, the
        # central bank itself settle into a house character (a non-playable
        # service account), so the casino never picks an arbitrary player as
        # "the house". house_id is the stable external handle external systems
        # use (e.g. "casino:poker", "nexus"), account_id the backing XEL account.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS bank_house_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                house_id TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                character_id INTEGER NOT NULL UNIQUE,
                account_id INTEGER NOT NULL UNIQUE,
                created_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (character_id) REFERENCES characters(id),
                FOREIGN KEY (account_id) REFERENCES accounts(id),
                FOREIGN KEY (created_by) REFERENCES users(telegram_id)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_bank_house_accounts_name ON bank_house_accounts(display_name)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_account_holds_ref ON account_holds(reference_id)
        """)

        # Boss world-state (Boss phase): one row per catalog boss, shared across
        # players. status flips active -> defeated on a kill and back to active
        # by the respawn sweeper. current_hp is the shared pool reduced by every
        # fight session's damage.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS bosses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                boss_key TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                tier TEXT NOT NULL,
                level INTEGER NOT NULL,
                max_hp INTEGER NOT NULL,
                current_hp INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'active', -- active | defeated
                spawned_at TIMESTAMP,
                defeated_at TIMESTAMP,
                respawn_at TIMESTAMP,
                kill_count INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_bosses_status ON bosses(status)
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS boss_participants (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                boss_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                damage INTEGER NOT NULL DEFAULT 0,
                reward_claimed INTEGER NOT NULL DEFAULT 0,
                reward_xel INTEGER NOT NULL DEFAULT 0,
                reward_xp INTEGER NOT NULL DEFAULT 0,
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (boss_id) REFERENCES bosses(id),
                FOREIGN KEY (character_id) REFERENCES characters(id),
                UNIQUE (boss_id, character_id)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_boss_participants_boss ON boss_participants(boss_id)
        """)

        # Real per-fight damage (Boss contribution phase): one row per
        # (boss, combat, character) aggregates every DAMAGE_DEALT event the
        # character actually landed on the boss during that fight. BossService
        # reads these numbers when a session ends instead of splitting the
        # session total equally. Only `damage_dealt` is authoritative today;
        # healing_done / kills / contribution_score are reserved for later.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS boss_contributions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                boss_id INTEGER NOT NULL,
                combat_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                damage_dealt INTEGER NOT NULL DEFAULT 0,
                healing_done INTEGER NOT NULL DEFAULT 0,
                kills INTEGER NOT NULL DEFAULT 0,
                contribution_score INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (boss_id) REFERENCES bosses(id),
                FOREIGN KEY (character_id) REFERENCES characters(id),
                UNIQUE (boss_id, combat_id, character_id)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_boss_contributions_combat ON boss_contributions(combat_id)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_boss_contributions_boss ON boss_contributions(boss_id)
        """)

        # Boss loot (Boss reward/loot phase): one row per successfully rolled
        # item granted to a contributor on a boss kill. reward_ref is unique per
        # (boss_key, kill_seq, character, item) so a repeated reward
        # distribution can never double-grant the same drop.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS boss_loot_grants (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                boss_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                item_id TEXT NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 0,
                reward_ref TEXT NOT NULL UNIQUE,
                granted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (boss_id) REFERENCES bosses(id),
                FOREIGN KEY (character_id) REFERENCES characters(id)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_boss_loot_grants_character ON boss_loot_grants(character_id)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_boss_loot_grants_boss ON boss_loot_grants(boss_id)
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS salaries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                character_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                frequency TEXT DEFAULT 'daily', -- daily, weekly, monthly
                last_paid TIMESTAMP,
                is_active INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (character_id) REFERENCES characters(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS loans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                character_id INTEGER NOT NULL,
                principal INTEGER NOT NULL,
                remaining INTEGER NOT NULL,
                interest_rate REAL NOT NULL,
                due_date TIMESTAMP,
                status TEXT DEFAULT 'active', -- active, paid, defaulted
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (character_id) REFERENCES characters(id)
            )
        """)

        # =========================
        # INVENTORY & ITEMS
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                item_type TEXT NOT NULL, -- weapon, armor, consumable, material, quest, etc.
                sub_type TEXT, -- sword, potion, ore, etc.
                rarity TEXT DEFAULT 'common', -- common, uncommon, rare, epic, legendary, mythic
                value INTEGER DEFAULT 0,
                weight REAL DEFAULT 0,
                stackable INTEGER DEFAULT 1,
                max_stack INTEGER DEFAULT 99,
                -- Combat stats
                attack_bonus INTEGER DEFAULT 0,
                defense_bonus INTEGER DEFAULT 0,
                hp_bonus INTEGER DEFAULT 0,
                stamina_bonus INTEGER DEFAULT 0,
                mana_bonus INTEGER DEFAULT 0,
                -- Effects
                effects TEXT, -- JSON
                -- Requirements
                required_level INTEGER DEFAULT 1,
                required_stats TEXT, -- JSON
                required_race TEXT, -- JSON array
                required_specialization TEXT, -- JSON array
                -- Metadata
                is_tradeable INTEGER DEFAULT 1,
                is_droppable INTEGER DEFAULT 1,
                is_destroyable INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS inventories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                character_id INTEGER NOT NULL,
                item_id TEXT NOT NULL,
                quantity INTEGER DEFAULT 1,
                slot INTEGER, -- for equipment slots
                is_equipped INTEGER DEFAULT 0,
                durability INTEGER DEFAULT 100,
                max_durability INTEGER DEFAULT 100,
                acquired_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                CHECK (quantity >= 0),
                CHECK (durability >= 0),
                FOREIGN KEY (character_id) REFERENCES characters(id),
                FOREIGN KEY (item_id) REFERENCES items(id),
                UNIQUE(character_id, item_id, slot)
            )
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_inventories_character ON inventories(character_id)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_inventories_equipped ON inventories(character_id, is_equipped)
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS equipment_slots (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                allowed_item_types TEXT, -- JSON array
                max_items INTEGER DEFAULT 1
            )
        """)

        # =========================
        # SHOPS
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS shops (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                shop_type TEXT, -- blacksmith, alchemist, general, etc.
                owner_id INTEGER, -- NPC or character
                location TEXT,
                is_active INTEGER DEFAULT 1,
                tax_rate REAL DEFAULT 0.0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS shop_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shop_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                price INTEGER NOT NULL,
                stock INTEGER DEFAULT -1, -- -1 = unlimited
                restock_time INTEGER DEFAULT 0, -- hours
                last_restock TIMESTAMP,
                is_available INTEGER DEFAULT 1,
                FOREIGN KEY (shop_id) REFERENCES shops(id),
                FOREIGN KEY (item_id) REFERENCES items(id),
                UNIQUE(shop_id, item_id)
            )
        """)

        # =========================
        # SKILLS
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS skills (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                skill_type TEXT NOT NULL, -- active, passive, ultimate, racial
                specialization_id TEXT, -- NULL = universal
                race_id TEXT, -- NULL = all races
                -- Costs
                stamina_cost INTEGER DEFAULT 0,
                mana_cost INTEGER DEFAULT 0,
                hp_cost INTEGER DEFAULT 0,
                cooldown INTEGER DEFAULT 0, -- turns
                -- Requirements
                required_level INTEGER DEFAULT 1,
                required_stats TEXT, -- JSON
                prerequisite_skills TEXT, -- JSON array
                -- Effects
                effects TEXT, -- JSON
                damage_formula TEXT,
                scaling_stat TEXT, -- strength, dexterity, intelligence, etc.
                scaling_multiplier REAL DEFAULT 1.0,
                -- Targeting
                target_type TEXT DEFAULT 'enemy', -- enemy, ally, self, area
                range INTEGER DEFAULT 1,
                -- Unlock
                unlock_cost_sp INTEGER DEFAULT 0, -- skill points
                unlock_condition TEXT, -- JSON
                -- Metadata
                is_active INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS character_skills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                character_id INTEGER NOT NULL,
                skill_id TEXT NOT NULL,
                current_cooldown INTEGER DEFAULT 0,
                proficiency INTEGER DEFAULT 0, -- 0-100
                unlocked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (character_id) REFERENCES characters(id),
                FOREIGN KEY (skill_id) REFERENCES skills(id),
                UNIQUE(character_id, skill_id)
            )
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_character_skills_character ON character_skills(character_id)
        """)

        # =========================
        # SKILL TREES
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS skill_trees (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                specialization_id TEXT,
                race_id TEXT,
                nodes TEXT, -- JSON tree structure
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS character_skill_trees (
                character_id INTEGER NOT NULL,
                skill_tree_id TEXT NOT NULL,
                unlocked_nodes TEXT, -- JSON array of node IDs
                spent_points INTEGER DEFAULT 0,
                PRIMARY KEY (character_id, skill_tree_id),
                FOREIGN KEY (character_id) REFERENCES characters(id),
                FOREIGN KEY (skill_tree_id) REFERENCES skill_trees(id)
            )
        """)

        # =========================
        # COMBAT
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS combat_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_type TEXT NOT NULL, -- pvp, pve, duel, tournament, training
                status TEXT DEFAULT 'waiting', -- waiting, active, paused, finished, cancelled
                initiator_id INTEGER,
                current_turn INTEGER DEFAULT 1,
                current_round INTEGER DEFAULT 1,
                max_rounds INTEGER DEFAULT 50,
                turn_timeout INTEGER DEFAULT 120, -- seconds
                turn_deadline_at TEXT, -- ISO timestamp for the current player's deadline
                settings TEXT, -- JSON
                winner_id INTEGER,
                started_at TIMESTAMP,
                finished_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS combat_participants (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                team_id INTEGER DEFAULT 0,
                position INTEGER DEFAULT 0,
                initiative INTEGER DEFAULT 0,
                current_hp INTEGER,
                max_hp INTEGER,
                current_stamina INTEGER,
                max_stamina INTEGER,
                current_mana INTEGER,
                max_mana INTEGER,
                status_effects TEXT, -- JSON
                is_active INTEGER DEFAULT 1,
                has_acted INTEGER DEFAULT 0,
                entity_type TEXT NOT NULL DEFAULT 'player', -- player | npc
                entity_key TEXT, -- NPC template id for NPC participants
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                CHECK (current_hp >= 0),
                FOREIGN KEY (session_id) REFERENCES combat_sessions(id),
                FOREIGN KEY (character_id) REFERENCES characters(id),
                UNIQUE (session_id, character_id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS combat_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                round_number INTEGER NOT NULL,
                turn_number INTEGER NOT NULL,
                actor_id INTEGER,
                action_type TEXT NOT NULL, -- attack, skill, defend, dodge, item, etc.
                action_data TEXT, -- JSON
                dice_roll INTEGER,
                dice_modifier INTEGER,
                final_roll INTEGER,
                target_id INTEGER,
                target_defense INTEGER,
                result TEXT, -- hit, miss, critical, blocked, dodged
                damage INTEGER DEFAULT 0,
                damage_type TEXT,
                hp_before INTEGER,
                hp_after INTEGER,
                stamina_before INTEGER,
                stamina_after INTEGER,
                mana_before INTEGER,
                mana_after INTEGER,
                reflect_damage INTEGER DEFAULT 0,
                invulnerable_blocked INTEGER DEFAULT 0,
                description TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (session_id) REFERENCES combat_sessions(id),
                FOREIGN KEY (actor_id) REFERENCES characters(id),
                FOREIGN KEY (target_id) REFERENCES characters(id)
            )
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_combat_logs_session ON combat_logs(session_id)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_combat_logs_round ON combat_logs(session_id, round_number)
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS combat_rounds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                round_number INTEGER NOT NULL,
                snapshot TEXT, -- JSON: participant states at round start
                winner_team_id INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(session_id, round_number),
                FOREIGN KEY (session_id) REFERENCES combat_sessions(id)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_combat_rounds_session ON combat_rounds(session_id, round_number)
        """)

        # Idempotent combat rewards (Combat Rewards phase, Combat 2.0 harder).
        # One row per (session, character); the reward grant is skipped when
        # the row already exists so a session can never pay twice.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS combat_rewards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                team_id INTEGER NOT NULL,
                xp INTEGER NOT NULL DEFAULT 0,
                gold INTEGER NOT NULL DEFAULT 0,
                outcome TEXT NOT NULL, -- victory | defeat | draw | participation
                granted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (session_id, character_id),
                FOREIGN KEY (session_id) REFERENCES combat_sessions(id),
                FOREIGN KEY (character_id) REFERENCES characters(id)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_combat_rewards_session ON combat_rewards(session_id)
        """)

        # Combat event bus log (Combat Event Bus phase, Combat 2.0 harder).
        # Emitted combat events land here once; event_id is UNIQUE so replaying
        # the same event (double dispatch, retry, audit) never runs handlers twice.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS combat_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                event_type TEXT NOT NULL, -- attack_resolved | damage_dealt | character_killed |
                                          -- skill_used | item_used | heal_performed | combat_ended
                combat_id INTEGER,
                payload TEXT NOT NULL, -- JSON: round, actor, target, subtype fields
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_combat_events_combat ON combat_events(combat_id)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_combat_events_type ON combat_events(event_type)
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS combat_status_effects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                effect_id TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT,
                duration INTEGER NOT NULL, -- remaining turns
                max_duration INTEGER NOT NULL,
                effect_data TEXT, -- JSON
                source_id INTEGER, -- skill/item that applied it
                applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (session_id) REFERENCES combat_sessions(id),
                FOREIGN KEY (character_id) REFERENCES characters(id),
                FOREIGN KEY (source_id) REFERENCES characters(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS rules_registry (
                version INTEGER PRIMARY KEY,
                signature TEXT NOT NULL,
                notes TEXT DEFAULT '',
                registered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # =========================
        # MISSIONS
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS missions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_code TEXT UNIQUE, -- e.g., "MIS-042"
                name TEXT NOT NULL,
                description TEXT,
                difficulty TEXT DEFAULT 'C', -- D, C, B, A, S, SS
                mission_type TEXT, -- main, side, daily, weekly, event
                recommended_level INTEGER DEFAULT 1,
                max_participants INTEGER DEFAULT 6,
                min_participants INTEGER DEFAULT 1,
                -- Rewards
                xel_reward INTEGER DEFAULT 0,
                xp_reward INTEGER DEFAULT 0,
                stat_points_reward INTEGER DEFAULT 0,
                skill_points_reward INTEGER DEFAULT 0,
                item_rewards TEXT, -- JSON array
                -- Requirements
                required_races TEXT, -- JSON array
                required_specializations TEXT, -- JSON array
                prerequisite_missions TEXT, -- JSON array
                -- Status
                status TEXT DEFAULT 'available', -- available, active, objectives_complete, pending_review, completed, failed, archived
                assigned_gm_id INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                started_at TIMESTAMP,
                completed_at TIMESTAMP,
                ends_at TIMESTAMP, -- deadline for daily/weekly/side missions (NULL = no expiry)
                auto_complete INTEGER DEFAULT 0, -- 0: objectives -> PENDING_REVIEW, 1: objectives -> done
                completion_rule TEXT DEFAULT 'all', -- all | any | threshold
                FOREIGN KEY (assigned_gm_id) REFERENCES users(telegram_id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS mission_participants (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                role TEXT DEFAULT 'member', -- leader, member, support
                status TEXT DEFAULT 'active', -- active, completed, failed, left
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                completed_at TIMESTAMP,
                contribution INTEGER DEFAULT 0,
                FOREIGN KEY (mission_id) REFERENCES missions(id),
                FOREIGN KEY (character_id) REFERENCES characters(id),
                UNIQUE(mission_id, character_id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS mission_objectives (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_id INTEGER NOT NULL,
                description TEXT NOT NULL,
                objective_type TEXT, -- kill, collect, explore, interact, survive
                target_data TEXT, -- JSON
                required_count INTEGER DEFAULT 1,
                current_count INTEGER DEFAULT 0,
                is_completed INTEGER DEFAULT 0,
                order_index INTEGER DEFAULT 0,
                FOREIGN KEY (mission_id) REFERENCES missions(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS mission_participant_objectives (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_id INTEGER NOT NULL,
                objective_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                current_count INTEGER DEFAULT 0,
                is_completed INTEGER DEFAULT 0,
                completed_at TIMESTAMP,
                UNIQUE(objective_id, character_id),
                FOREIGN KEY (objective_id) REFERENCES mission_objectives(id),
                FOREIGN KEY (character_id) REFERENCES characters(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS mission_rewards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                reward_type TEXT NOT NULL,
                amount INTEGER DEFAULT 0,
                reward_ref TEXT NOT NULL UNIQUE,
                granted_at TIMESTAMP,
                UNIQUE(mission_id, character_id, reward_type),
                FOREIGN KEY (mission_id) REFERENCES missions(id),
                FOREIGN KEY (character_id) REFERENCES characters(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS mission_cycle_completions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                character_id INTEGER NOT NULL,
                mission_type TEXT NOT NULL,
                mission_id INTEGER NOT NULL,
                cycle_key TEXT NOT NULL,
                completed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(character_id, mission_type, cycle_key, mission_id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS mission_contributions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mission_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                source TEXT NOT NULL,
                amount INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (mission_id) REFERENCES missions(id),
                FOREIGN KEY (character_id) REFERENCES characters(id)
            )
        """)

        # =========================
        # NEXUS & WORLD
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS regions (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                nexus_activity INTEGER DEFAULT 0, -- 0-100
                corruption_level INTEGER DEFAULT 0, -- 0-100
                threat_level TEXT DEFAULT 'safe', -- safe, low, medium, high, extreme
                environment_state TEXT, -- JSON
                population INTEGER DEFAULT 0,
                controlling_faction TEXT,
                resources TEXT, -- JSON
                is_accessible INTEGER DEFAULT 1,
                parent_region_id TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (parent_region_id) REFERENCES regions(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS rifts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                region_id TEXT NOT NULL,
                name TEXT,
                size INTEGER DEFAULT 1, -- 1-10
                activity_level INTEGER DEFAULT 50, -- 0-100
                corruption_output INTEGER DEFAULT 10,
                nexarian_spawn_rate REAL DEFAULT 0.1,
                status TEXT DEFAULT 'active', -- active, stabilizing, closed, sealed
                discovered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_activity TIMESTAMP,
                FOREIGN KEY (region_id) REFERENCES regions(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS nexarians (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                species TEXT, -- derived from original race
                original_race TEXT,
                corruption_level INTEGER DEFAULT 0, -- 0-100
                evolution_stage INTEGER DEFAULT 1,
                is_corrupted INTEGER DEFAULT 0,
                abilities TEXT, -- JSON
                stats TEXT, -- JSON
                behavior TEXT, -- aggressive, passive, territorial, hunter
                threat_level TEXT DEFAULT 'C',
                last_seen_region TEXT,
                rift_id INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (last_seen_region) REFERENCES regions(id),
                FOREIGN KEY (rift_id) REFERENCES rifts(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS world_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL, -- nexus_surge, rift_opening, corruption_spread, festival, crisis
                name TEXT NOT NULL,
                description TEXT,
                region_id TEXT,
                start_time TIMESTAMP,
                end_time TIMESTAMP,
                effects TEXT, -- JSON
                status TEXT DEFAULT 'scheduled', -- scheduled, active, completed, cancelled
                created_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (region_id) REFERENCES regions(id),
                FOREIGN KEY (created_by) REFERENCES users(telegram_id)
            )
        """)

        # Characters that join a scheduled/active world event. A character can
        # only participate once per event (unique pair). ``contribution`` tracks
        # effort (damage, tasks, contributions) proportional to which the
        # treasury pool is split on completion; ``reward_*`` columns are written
        # only when the event actually completes, and ``reward_claimed`` guards
        # the idempotent payout (same pattern as boss_participants).
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS world_event_participants (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                contribution INTEGER NOT NULL DEFAULT 0,
                reward_claimed INTEGER NOT NULL DEFAULT 0,
                reward_xel INTEGER NOT NULL DEFAULT 0,
                reward_xp INTEGER NOT NULL DEFAULT 0,
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (event_id) REFERENCES world_events(id),
                FOREIGN KEY (character_id) REFERENCES characters(id),
                UNIQUE (event_id, character_id)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_world_event_participants_event
                ON world_event_participants(event_id)
        """)

        # =========================
        # ORGANIZATIONS
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS organizations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                tag TEXT UNIQUE,
                description TEXT,
                org_type TEXT, -- guild, faction, company, order, clan
                leader_id INTEGER,
                treasury INTEGER DEFAULT 0,
                reputation INTEGER DEFAULT 0,
                max_members INTEGER DEFAULT 50,
                is_active INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (leader_id) REFERENCES characters(id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS organization_members (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                organization_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                rank TEXT DEFAULT 'member',
                permissions TEXT, -- JSON
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                contribution INTEGER DEFAULT 0,
                FOREIGN KEY (organization_id) REFERENCES organizations(id),
                FOREIGN KEY (character_id) REFERENCES characters(id),
                UNIQUE(organization_id, character_id)
            )
        """)

        # =========================
        # AUDIT LOGS
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor_id INTEGER NOT NULL,
                target_type TEXT, -- character, account, item, mission, combat, system
                target_id TEXT,
                action TEXT NOT NULL,
                success INTEGER DEFAULT 1, -- 1 = success, 0 = failure
                old_value TEXT,
                new_value TEXT,
                reason TEXT,
                reference_id TEXT,
                metadata TEXT, -- JSON
                ip_address TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (actor_id) REFERENCES users(telegram_id)
            )
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_audit_logs_actor ON audit_logs(actor_id)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_audit_logs_target ON audit_logs(target_type, target_id)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs(created_at)
        """)

        # =========================
        # SYSTEM SETTINGS
        # =========================
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS system_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                description TEXT,
                updated_by INTEGER,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (updated_by) REFERENCES users(telegram_id)
            )
        """)

        create_profile_tables(cursor)

    def execute(self, query: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(query, params)
            if getattr(self._local, "tx", None) is None:
                conn.commit()
            return cursor

    def fetchone(self, query: str, params: tuple = ()) -> Optional[sqlite3.Row]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(query, params)
            return cursor.fetchone()

    def fetchall(self, query: str, params: tuple = ()) -> List[sqlite3.Row]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(query, params)
            return cursor.fetchall()


DB = Database()