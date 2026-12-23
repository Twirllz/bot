from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from config.game_config import Race, Specialization
from services.permissions import PERMISSION_SERVICE, Role


def main_menu_keyboard(user_id: int):
    keyboard = [
        [
            InlineKeyboardButton("👤 پروفایل", callback_data="profile"),
            InlineKeyboardButton("⚔️ Combat", callback_data="combat_menu"),
        ],
        [
            InlineKeyboardButton("🎒 Inventory", callback_data="inventory"),
            InlineKeyboardButton("🏦 Bank", callback_data="bank"),
        ],
        [
            InlineKeyboardButton("🌳 Skills", callback_data="skills_menu"),
            InlineKeyboardButton("📜 Missions", callback_data="missions"),
        ],
        [
            InlineKeyboardButton("🛒 Shops", callback_data="shops"),
            InlineKeyboardButton("🌍 World", callback_data="world"),
        ],
    ]

    role = PERMISSION_SERVICE.get_role(user_id)
    if role in (Role.GM, Role.ADMIN, Role.OWNER):
        keyboard.append([
            InlineKeyboardButton("⚙️ GM Panel", callback_data="gm_panel"),
        ])

    if role in (Role.ADMIN, Role.OWNER):
        keyboard.append([
            InlineKeyboardButton("🔧 Admin Panel", callback_data="admin_panel"),
        ])

    return InlineKeyboardMarkup(keyboard)


def profile_keyboard(character_id: int, user_id: int):
    keyboard = [
        [
            InlineKeyboardButton("📊 Stats", callback_data=f"stats_{character_id}"),
            InlineKeyboardButton("⚔️ Combat", callback_data=f"combat_profile_{character_id}"),
        ],
        [
            InlineKeyboardButton("🎒 Inventory", callback_data=f"inventory_{character_id}"),
            InlineKeyboardButton("🌳 Skills", callback_data=f"skills_{character_id}"),
        ],
        [
            InlineKeyboardButton("📜 Missions", callback_data=f"missions_{character_id}"),
            InlineKeyboardButton("🏆 Achievements", callback_data=f"achievements_{character_id}"),
        ],
        [
            InlineKeyboardButton("🧩 Extended Profile", callback_data=f"prof_main_{character_id}"),
        ],
        [
            InlineKeyboardButton("🔙 Back", callback_data="main_menu"),
        ],
    ]

    role = PERMISSION_SERVICE.get_role(user_id)
    if role in (Role.ADMIN, Role.OWNER):
        keyboard.insert(-1, [
            InlineKeyboardButton("🔧 Edit Character", callback_data=f"admin_edit_char_{character_id}"),
        ])

    return InlineKeyboardMarkup(keyboard)


def character_creation_keyboard():
    keyboard = []

    race_rows = []
    for race in Race:
        if race == Race.HUMAN:  # removed from new character creation; legacy data remains supported
            continue
        race_rows.append(InlineKeyboardButton(race.value, callback_data=f"create_race_{race.value}"))
        if len(race_rows) == 2:
            keyboard.append(race_rows)
            race_rows = []
    if race_rows:
        keyboard.append(race_rows)

    keyboard.append([InlineKeyboardButton("🔙 Back", callback_data="main_menu")])
    return InlineKeyboardMarkup(keyboard)


def specialization_keyboard(race: str):
    keyboard = []
    for spec in Specialization:
        keyboard.append([InlineKeyboardButton(spec.value, callback_data=f"create_spec_{race}_{spec.value}")])
    keyboard.append([InlineKeyboardButton("🔙 Back", callback_data="create_character")])
    return InlineKeyboardMarkup(keyboard)


def combat_menu_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🥊 Duel", callback_data="combat_duel"),
            InlineKeyboardButton("👥 Group Combat", callback_data="combat_group"),
        ],
        [
            InlineKeyboardButton("🏆 Tournament", callback_data="combat_tournament"),
            InlineKeyboardButton("🐲 Boss", callback_data="boss_menu"),
        ],
        [
            InlineKeyboardButton("📋 Combat Logs", callback_data="combat_logs"),
            InlineKeyboardButton("🔙 Back", callback_data="main_menu"),
        ],
    ])


def boss_menu_keyboard(statuses: list):
    """Fight buttons per ACTIVE boss, then the management entry for GMs."""
    from services.boss_service import boss_catalog

    catalog = boss_catalog()
    keyboard = []
    for boss_key in sorted(catalog.keys()):
        row = next((s for s in statuses if s["boss_key"] == boss_key), None)
        fightable = row and row["status"] == "active" and row["current_hp"] > 0
        locked = bool(row and row.get("region_locked"))
        if locked:
            label = "🔒 {0}".format(catalog[boss_key]["name"])
        elif fightable:
            label = "⚔️ {0}".format(catalog[boss_key]["name"])
        else:
            label = "💤 {0}".format(catalog[boss_key]["name"])
        keyboard.append([InlineKeyboardButton(label, callback_data="boss_fight_%s" % boss_key)])
    keyboard.append([InlineKeyboardButton("🛠 مدیریت باس", callback_data="gm_npcs")])
    keyboard.append([InlineKeyboardButton("🔙 Back", callback_data="combat_menu")])
    return InlineKeyboardMarkup(keyboard)


def boss_action_keyboard(session_id: int):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("⚔️ Light Attack", callback_data=f"boss_act_{session_id}_light"),
            InlineKeyboardButton("💥 Heavy Attack", callback_data=f"boss_act_{session_id}_heavy"),
        ],
        [
            InlineKeyboardButton("🛡 Dodge", callback_data=f"boss_act_{session_id}_dodge"),
            InlineKeyboardButton("🔄 Status", callback_data=f"boss_act_{session_id}_status"),
        ],
        [InlineKeyboardButton("🔙 Leave", callback_data="boss_menu")],
    ])


def combat_logs_keyboard(sessions: list):
    keyboard = []
    for s in sessions:
        label = f"#{s['id']} — {s['session_type'].upper()} ({s['status']})"
        keyboard.append([InlineKeyboardButton(label, callback_data=f"combat_log_{s['id']}")])
    keyboard.append([InlineKeyboardButton("🔙 Back", callback_data="combat_menu")])
    return InlineKeyboardMarkup(keyboard)


def bank_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💰 Balance", callback_data="bank_balance"),
            InlineKeyboardButton("📜 Transactions", callback_data="bank_transactions"),
        ],
        [
            InlineKeyboardButton("💸 Transfer", callback_data="bank_transfer"),
            InlineKeyboardButton("💼 Salary", callback_data="bank_salary"),
        ],
        [
            InlineKeyboardButton("🔙 Back", callback_data="main_menu"),
        ],
    ])


def inventory_keyboard(character_id: int):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🎒 Backpack", callback_data=f"inv_backpack_{character_id}"),
            InlineKeyboardButton("🛡 Equipped", callback_data=f"inv_equipped_{character_id}"),
        ],
        [
            InlineKeyboardButton("⚖️ Weight", callback_data=f"inv_weight_{character_id}"),
            InlineKeyboardButton("🔧 Use/Equip", callback_data=f"inv_action_{character_id}"),
        ],
        [
            InlineKeyboardButton("🔙 Back", callback_data=f"profile_{character_id}"),
        ],
    ])


def skills_keyboard(character_id: int):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔓 My Skills", callback_data=f"skills_list_{character_id}"),
            InlineKeyboardButton("🌳 Skill Tree", callback_data=f"skills_tree_{character_id}"),
        ],
        [
            InlineKeyboardButton("🔓 Unlock Skill", callback_data=f"skills_unlock_{character_id}"),
            InlineKeyboardButton("⚡ Cooldowns", callback_data=f"skills_cd_{character_id}"),
        ],
        [
            InlineKeyboardButton("🔙 Back", callback_data=f"profile_{character_id}"),
        ],
    ])


def missions_keyboard(character_id: int = None, user_id: int = None):
    keyboard = [
        [
            InlineKeyboardButton("📜 Available", callback_data="missions_available"),
            InlineKeyboardButton("📋 My Missions", callback_data=f"missions_mine_{character_id}" if character_id else "missions_mine"),
        ],
        [
            InlineKeyboardButton("🏆 Completed", callback_data=f"missions_done_{character_id}" if character_id else "missions_done"),
        ],
    ]

    role = PERMISSION_SERVICE.get_role(user_id) if user_id else Role.PLAYER
    if role in (Role.GM, Role.ADMIN, Role.OWNER):
        keyboard.append([
            InlineKeyboardButton("➕ Create Mission", callback_data="mission_create"),
            InlineKeyboardButton("📋 Manage Missions", callback_data="mission_manage"),
        ])

    keyboard.append([InlineKeyboardButton("🔙 Back", callback_data="main_menu")])
    return InlineKeyboardMarkup(keyboard)


def shops_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🏪 Browse Shops", callback_data="shops_browse"),
            InlineKeyboardButton("💰 Sell Items", callback_data="shops_sell"),
        ],
        [
            InlineKeyboardButton("🔙 Back", callback_data="main_menu"),
        ],
    ])


def shop_keyboard(shop_id: str):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🛒 Buy", callback_data=f"shop_buy_{shop_id}"),
            InlineKeyboardButton("💸 Sell", callback_data=f"shop_sell_{shop_id}"),
        ],
        [
            InlineKeyboardButton("🔙 Shops", callback_data="shops"),
        ],
    ])


def shop_buy_keyboard(shop_id: str, items: list):
    keyboard = []
    for item in items[:10]:
        keyboard.append([
            InlineKeyboardButton(
                f"{item['name']} - {item['price']} XEL",
                callback_data=f"shop_buyitem_{shop_id}_{item['id']}"
            )
        ])
    keyboard.append([InlineKeyboardButton("🔙 Back", callback_data=f"shop_{shop_id}")])
    return InlineKeyboardMarkup(keyboard)


def world_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🗺 Regions", callback_data="world_regions"),
            InlineKeyboardButton("🌌 Nexus", callback_data="world_nexus"),
        ],
        [
            InlineKeyboardButton("📅 Events", callback_data="world_events"),
            InlineKeyboardButton("🏛 Organizations", callback_data="world_orgs"),
        ],
        [
            InlineKeyboardButton("🔙 Back", callback_data="main_menu"),
        ],
    ])


def gm_panel_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("⚔️ Create Combat", callback_data="gm_create_combat"),
            InlineKeyboardButton("📜 Manage Missions", callback_data="gm_missions"),
        ],
        [
            InlineKeyboardButton("👥 NPC Management", callback_data="gm_npcs"),
            InlineKeyboardButton("🌍 World Events", callback_data="gm_events"),
        ],
        [
            InlineKeyboardButton("🎁 Approve Rewards", callback_data="gm_rewards"),
            InlineKeyboardButton("📊 Server Stats", callback_data="gm_stats"),
        ],
        [
            InlineKeyboardButton("🔙 Back", callback_data="main_menu"),
        ],
    ])


def admin_panel_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👥 Users", callback_data="admin_users"),
            InlineKeyboardButton("👤 Characters", callback_data="admin_chars"),
        ],
        [
            InlineKeyboardButton("💰 Economy", callback_data="admin_economy"),
            InlineKeyboardButton("🏛 World Treasury", callback_data="admin_world_treasury"),
        ],
        [
            InlineKeyboardButton("📦 Items", callback_data="admin_items"),
            InlineKeyboardButton("🗄 Database", callback_data="admin_db"),
        ],
        [
            InlineKeyboardButton("📋 Audit Logs", callback_data="admin_audit"),
            InlineKeyboardButton("⚙️ Config", callback_data="admin_config"),
        ],
        [
            InlineKeyboardButton("🔧 System", callback_data="admin_system"),
            InlineKeyboardButton("🔙 Back", callback_data="main_menu"),
        ],
    ])


def confirm_keyboard(action: str, target_id: str):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Confirm", callback_data=f"confirm_{action}_{target_id}"),
            InlineKeyboardButton("❌ Cancel", callback_data=f"cancel_{action}_{target_id}"),
        ],
    ])


def pagination_keyboard(base_callback: str, page: int, total_pages: int, extra_data: str = ""):
    keyboard = []
    nav_row = []

    if page > 1:
        nav_row.append(InlineKeyboardButton("◀️ Prev", callback_data=f"{base_callback}_{page-1}{extra_data}"))

    nav_row.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data="noop"))

    if page < total_pages:
        nav_row.append(InlineKeyboardButton("Next ▶️", callback_data=f"{base_callback}_{page+1}{extra_data}"))

    if nav_row:
        keyboard.append(nav_row)

    keyboard.append([InlineKeyboardButton("🔙 Back", callback_data="main_menu")])
    return InlineKeyboardMarkup(keyboard)


def audit_panel_keyboard(page: int, total_pages: int):
    """Audit Logs page keyboard: prev/next cycle plus return to the admin panel."""
    nav_row = []
    if page > 1:
        nav_row.append(InlineKeyboardButton("◀️ Prev", callback_data=f"admin_audit_{page-1}"))
    nav_row.append(InlineKeyboardButton(f"{page}/{total_pages}", callback_data="noop"))
    if page < total_pages:
        nav_row.append(InlineKeyboardButton("Next ▶️", callback_data=f"admin_audit_{page+1}"))

    rows = [nav_row] if nav_row else []
    rows.append([InlineKeyboardButton("🔙 Admin Panel", callback_data="admin_panel")])
    return InlineKeyboardMarkup(rows)


def admin_users_keyboard(panel: dict):
    """Read-only Users list: one button per user plus pagination."""
    rows = []
    for u in panel["entries"]:
        rows.append([
            InlineKeyboardButton(
                f"👤 {u['telegram_id']} — {u['first_name'] or u['username'] or '?'}",
                callback_data=f"admin_user_{u['telegram_id']}",
            )
        ])
    nav_row = []
    if panel["page"] > 1:
        nav_row.append(InlineKeyboardButton("◀️ Prev", callback_data=f"admin_users_p_{panel['page']-1}"))
    nav_row.append(InlineKeyboardButton(f"{panel['page']}/{panel['total_pages']}", callback_data="noop"))
    if panel["page"] < panel["total_pages"]:
        nav_row.append(InlineKeyboardButton("Next ▶️", callback_data=f"admin_users_p_{panel['page']+1}"))
    if nav_row:
        rows.append(nav_row)
    rows.append([InlineKeyboardButton("🔙 Admin Panel", callback_data="admin_panel")])
    return InlineKeyboardMarkup(rows)


def admin_user_detail_keyboard(telegram_id: int):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👤 گراکترهای کاربر", callback_data=f"admin_chars_t_{telegram_id}_1"),
        ],
        [InlineKeyboardButton("🔙 Users", callback_data="admin_users")],
    ])


def admin_chars_keyboard(panel: dict):
    """Read-only Characters list: status filter, one button per character."""
    filter_labels = {"all": "همه", "active": "فعال", "dead": "مرده", "inactive": "غیرفعال"}
    current = panel.get("status") or "all"
    cycle = {"all": "active", "active": "dead", "dead": "inactive", "inactive": "all"}
    rows = [[
        InlineKeyboardButton(
            f"فیلتر: {filter_labels[current]} 🔄",
            callback_data=f"admin_chars_status_{cycle[current]}",
        )
    ]]
    for c in panel["entries"]:
        tag = "💀" if c["is_dead"] else "✅"
        rows.append([
            InlineKeyboardButton(
                f"{tag} {c['name']} (Lv {c['level']}, {c['rank'] or '-'})",
                callback_data=f"admin_char_{c['id']}",
            )
        ])
    nav_row = []
    if panel["page"] > 1:
        nav_row.append(InlineKeyboardButton("◀️ Prev", callback_data=f"admin_chars_p_{current}_{panel['page']-1}"))
    nav_row.append(InlineKeyboardButton(f"{panel['page']}/{panel['total_pages']}", callback_data="noop"))
    if panel["page"] < panel["total_pages"]:
        nav_row.append(InlineKeyboardButton("Next ▶️", callback_data=f"admin_chars_p_{current}_{panel['page']+1}"))
    if nav_row:
        rows.append(nav_row)
    rows.append([InlineKeyboardButton("🔙 Admin Panel", callback_data="admin_panel")])
    return InlineKeyboardMarkup(rows)


def admin_char_detail_keyboard(character_id: int):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🧩 Assign Type", callback_data=f"admin_assign_type_{character_id}")],
        [InlineKeyboardButton("🔙 Characters", callback_data="admin_chars")],
    ])


def admin_type_keyboard(character_id: int):
    rows = [[InlineKeyboardButton(spec.value, callback_data=f"admin_set_type_{character_id}_{spec.value}")]
            for spec in Specialization if spec != Specialization.UNASSIGNED]
    rows.append([InlineKeyboardButton("🔙 Back", callback_data=f"admin_char_{character_id}")])
    return InlineKeyboardMarkup(rows)


def admin_items_keyboard(panel: dict):
    """Read-only Items list: one button per item plus pagination."""
    rows = []
    for it in panel["entries"]:
        rows.append([
            InlineKeyboardButton(
                f"📦 {it['name']} ({it['id']})",
                callback_data=f"admin_item_{it['id']}",
            )
        ])
    nav_row = []
    if panel["page"] > 1:
        nav_row.append(InlineKeyboardButton("◀️ Prev", callback_data=f"admin_items_p_{panel['page']-1}"))
    nav_row.append(InlineKeyboardButton(f"{panel['page']}/{panel['total_pages']}", callback_data="noop"))
    if panel["page"] < panel["total_pages"]:
        nav_row.append(InlineKeyboardButton("Next ▶️", callback_data=f"admin_items_p_{panel['page']+1}"))
    if nav_row:
        rows.append(nav_row)
    rows.append([InlineKeyboardButton("🔙 Admin Panel", callback_data="admin_panel")])
    return InlineKeyboardMarkup(rows)


def admin_item_detail_keyboard(item_id: str):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👥 دارندگان", callback_data=f"admin_item_owners_{item_id}"),
        ],
        [InlineKeyboardButton("🔙 Items", callback_data="admin_items")],
    ])


def admin_item_owners_keyboard(item_id: str):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔙 Item", callback_data=f"admin_item_{item_id}")],
    ])