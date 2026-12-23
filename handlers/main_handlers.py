import functools
import traceback
from typing import Optional

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    ContextTypes, MessageHandler, filters
)

from config.settings import CONFIG
from database.database import DB
from services.permissions import PERMISSION_SERVICE, Permission
from services.logging_service import LOGGER, format_audit_panel
from services.admin_user_service import (
    ADMIN_USERS,
    format_admin_users_panel,
    format_admin_user_detail,
    format_admin_chars_panel,
    format_admin_character_detail,
)
from services.admin_item_service import (
    ADMIN_ITEMS,
    format_admin_items_panel,
    format_admin_item_definition,
    format_admin_item_owners,
)
from services.character_service import CHARACTER_SERVICE
from services.bank_service import (
    BANK_SERVICE,
    format_admin_economy_overview,
    format_world_treasury_panel,
)
from services.system_stats import SYSTEM_STATS, format_system_stats
from services.inventory_service import INVENTORY_SERVICE
from services.combat_service import COMBAT_SERVICE
from services.mission_service import MISSION_SERVICE, MissionStatus
from services.shop_service import SHOP_SERVICE
from services.skill_service import SKILL_SERVICE
from services.region_service import REGION_SERVICE
from handlers.security import authorize_character, can_view_session
from handlers.keyboards import (
    main_menu_keyboard, profile_keyboard, character_creation_keyboard,
    combat_menu_keyboard, combat_logs_keyboard, bank_keyboard,
    inventory_keyboard, skills_keyboard, missions_keyboard, shops_keyboard,
    shop_keyboard, shop_buy_keyboard, world_keyboard, gm_panel_keyboard,
    admin_panel_keyboard, audit_panel_keyboard, confirm_keyboard, pagination_keyboard,
    admin_users_keyboard, admin_user_detail_keyboard,
    admin_chars_keyboard, admin_char_detail_keyboard, admin_type_keyboard,
    admin_items_keyboard, admin_item_detail_keyboard, admin_item_owners_keyboard
)
from config.game_config import Race, Specialization, STATS_CONFIG, type_labels


def handle_errors(func):
    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        try:
            return await func(update, context)
        except Exception as e:
            traceback.print_exc()
            LOGGER.system(f"Handler error in {func.__name__}: {e}", level="ERROR")
            try:
                if update.callback_query:
                    await update.callback_query.answer("❌ خطای داخلی رخ داد", show_alert=True)
                elif update.effective_message:
                    await update.effective_message.reply_text("❌ خطای داخلی رخ داد. لطفاً دوباره تلاش کنید.")
            except Exception:
                pass
            return None
    return wrapper


def require_permission(permission: Permission):
    def decorator(func):
        @functools.wraps(func)
        async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
            user_id = update.effective_user.id
            if not PERMISSION_SERVICE.has_permission(user_id, permission):
                if update.callback_query:
                    await update.callback_query.answer("⛔ شما اجازه این عملیات را ندارید", show_alert=True)
                elif update.effective_message:
                    await update.effective_message.reply_text("⛔ شما اجازه این عملیات را ندارید")
                return
            return await func(update, context)
        return wrapper
    return decorator


@handle_errors
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    print("🔥 START HANDLER TRIGGERED!")

    user = update.effective_user

    DB.execute(
        """
        INSERT OR IGNORE INTO users (telegram_id, username, first_name)
        VALUES (?, ?, ?)
        """,
        (user.id, user.username, user.first_name)
    )

    char = CHARACTER_SERVICE.get_active_character(user.id)
    if char:
        await update.message.reply_text(
            f"🌟 **Exelia Core**\n\n"
            f"خوش آمدی {user.first_name}!\n\n"
            f"کاراکتر فعال: **{char.name}** ({char.race.value} | {type_labels(char.types)})\n"
            f"Level: {char.level} | Rank: {char.combat_rank.value}\n\n"
            f"از منوی زیر انتخاب کن:",
            reply_markup=main_menu_keyboard(user.id),
            parse_mode="Markdown"
        )
    else:
        await update.message.reply_text(
            f"🌟 **Exelia Core**\n\n"
            f"خوش آمدی {user.first_name}!\n\n"
            f"شما هنوز کاراکتری ندارید. یکی بسازید:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("➕ Create Character", callback_data="create_character")],
                [InlineKeyboardButton("🔙 Main Menu", callback_data="main_menu")],
            ]),
            parse_mode="Markdown"
        )


async def deny_character_access(query):
    await query.answer("⛔ این کاراکتر متعلق به شما نیست", show_alert=True)


@handle_errors
async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id
    data = query.data

    if data == "main_menu":
        await show_main_menu(query, user_id)
        return

    if data == "create_character":
        await show_character_creation(query)
        return

    if data.startswith("create_race_"):
        race_str = data.replace("create_race_", "", 1)
        await create_character(query, user_id, race_str)
        return

    if data.startswith("admin_assign_type_"):
        if not PERMISSION_SERVICE.is_admin_or_above(user_id):
            await query.answer("⛔ فقط ادمین‌ها و Owner", show_alert=True)
            return
        await show_admin_type_menu(query, int(data.rsplit("_", 1)[-1]))
        return

    if data.startswith("admin_type_"):
        try:
            _, _, action, char_id_str, spec_str = data.split("_", 4)
            char_id = int(char_id_str)
            spec = Specialization(spec_str)
            change = {"add": CHARACTER_SERVICE.add_type, "del": CHARACTER_SERVICE.remove_type}[action]
        except (ValueError, KeyError):
            await query.answer("اطلاعات نامعتبر", show_alert=True)
            return
        ok, message = change(char_id, spec, user_id)
        if not ok:
            await query.answer(message, show_alert=True)
            return
        await show_admin_type_menu(query, char_id, message)
        return

    if data == "profile":
        await show_profile(query, user_id)
        return

    if data.startswith("profile_"):
        char_id = int(data.split("_")[1])
        if not authorize_character(user_id, char_id):
            await deny_character_access(query)
            return
        await show_character_profile(query, user_id, char_id)
        return

    if data == "combat_menu":
        await show_combat_menu(query)
        return

    if data == "combat_logs":
        await show_combat_logs(query, user_id)
        return

    if data.startswith("combat_log_"):
        session_id = int(data.split("_")[2])
        if not can_view_session(user_id, session_id):
            await query.answer("⛔ شما به این مبارزه دسترسی ندارید", show_alert=True)
            return
        await show_combat_replay(query, session_id)
        return

    if data in ("combat_duel", "combat_group", "combat_tournament"):
        await query.edit_message_text(
            "🚧 **در حال توسعه**\n\nاین بخش هنوز فعال نشده است.",
            reply_markup=combat_menu_keyboard(),
            parse_mode="Markdown"
        )
        return

    if data == "bank":
        await show_bank(query, user_id)
        return

    if data == "bank_balance":
        await show_bank_balance(query, user_id)
        return

    if data == "bank_transactions":
        await show_transactions(query, user_id)
        return

    if data == "inventory":
        await show_inventory(query, user_id)
        return

    if data.startswith("inv_backpack_"):
        char_id = int(data.split("_")[2])
        if not authorize_character(user_id, char_id):
            await deny_character_access(query)
            return
        await show_backpack(query, char_id)
        return

    if data.startswith("inv_equipped_"):
        char_id = int(data.split("_")[2])
        if not authorize_character(user_id, char_id):
            await deny_character_access(query)
            return
        await show_equipped(query, char_id)
        return

    if data == "skills_menu":
        await show_skills_menu(query, user_id)
        return

    if data.startswith("skills_list_"):
        char_id = int(data.split("_")[2])
        if not authorize_character(user_id, char_id):
            await deny_character_access(query)
            return
        await show_character_skills(query, char_id)
        return

    if data.startswith("skills_tree_"):
        char_id = int(data.split("_")[2])
        if not authorize_character(user_id, char_id):
            await deny_character_access(query)
            return
        await show_skill_tree(query, char_id)
        return

    if data == "missions":
        await show_missions(query, user_id)
        return

    if data == "missions_available":
        await show_available_missions(query)
        return

    if data.startswith("missions_mine"):
        char_id = int(data.split("_")[2]) if "_" in data and len(data.split("_")) > 2 else None
        if char_id and not authorize_character(user_id, char_id):
            await deny_character_access(query)
            return
        if not char_id:
            char = CHARACTER_SERVICE.get_active_character(user_id)
            char_id = char.id if char else None
        if char_id:
            await show_my_missions(query, char_id)
        return

    if data == "shops":
        await show_shops(query)
        return

    if data == "shops_browse":
        await show_shop_list(query)
        return

    if data.startswith("shop_buyitem_"):
        parts = data.replace("shop_buyitem_", "").split("_", 1)
        shop_id, item_id = parts[0], int(parts[1])
        await buy_item_from_shop(query, user_id, shop_id, item_id)
        return

    if data.startswith("shop_buy_"):
        shop_id = data.replace("shop_buy_", "")
        await show_shop_buy(query, shop_id)
        return

    if data.startswith("shop_sell_"):
        shop_id = data.replace("shop_sell_", "")
        await query.edit_message_text(
            "🚧 فروش آیتم هنوز در دست توسعه است.",
            reply_markup=shop_keyboard(shop_id),
            parse_mode="Markdown"
        )
        return

    if data.startswith("shop_"):
        shop_id = data.replace("shop_", "")
        await show_shop(query, shop_id)
        return

    if data == "world":
        await show_world(query)
        return

    if data == "world_regions":
        await show_world_regions(query)
        return

    if data == "world_nexus":
        await show_world_nexus(query)
        return

    if data == "gm_panel":
        await show_gm_panel(query, user_id)
        return

    if data == "admin_panel":
        await show_admin_panel(query, user_id)
        return

    if data == "admin_world_treasury":
        await show_world_treasury(query, user_id)
        return

    if data == "admin_economy":
        await show_admin_economy(query, user_id)
        return

    if data == "admin_audit":
        await show_audit_logs(query, user_id, page=1)
        return

    if data.startswith("admin_audit_"):
        try:
            page = int(data.split("_")[-1])
        except ValueError:
            page = 1
        await show_audit_logs(query, user_id, page=page)
        return

    if data == "admin_system":
        await show_system_stats(query, user_id)
        return

    if data == "admin_users":
        await show_admin_users(query, user_id, page=1)
        return

    if data.startswith("admin_users_p_"):
        try:
            page = int(data.split("_")[-1])
        except ValueError:
            page = 1
        await show_admin_users(query, user_id, page=page)
        return

    if data.startswith("admin_user_"):
        try:
            tid = int(data.split("_")[-1])
        except ValueError:
            await query.answer("شناسه نامعتبر", show_alert=True)
            return
        await show_admin_user_detail(query, user_id, tid)
        return

    if data == "admin_chars":
        await show_admin_chars(query, user_id, page=1)
        return

    if data.startswith("admin_chars_t_"):
        parts = data.split("_")
        try:
            tid = int(parts[-2])
            page = int(parts[-1])
        except (ValueError, IndexError):
            await query.answer("شناسه نامعتبر", show_alert=True)
            return
        await show_admin_chars(query, user_id, page=page, owner=tid)
        return

    if data.startswith("admin_chars_p_"):
        parts = data.split("_")
        filter_tag = parts[-2] if len(parts) >= 4 else "all"
        try:
            page = int(parts[-1])
        except ValueError:
            page = 1
        status = None if filter_tag == "all" else filter_tag
        await show_admin_chars(query, user_id, page=page, status=status)
        return

    if data.startswith("admin_chars_status_"):
        status_token = data.split("_")[-1]
        status = None if status_token == "all" else status_token
        await show_admin_chars(query, user_id, page=1, status=status)
        return

    if data.startswith("admin_char_"):
        try:
            char_id = int(data.split("_")[-1])
        except ValueError:
            await query.answer("شناسه نامعتبر", show_alert=True)
            return
        await show_admin_character_detail(query, user_id, char_id)
        return

    if data == "admin_items":
        await show_admin_items(query, user_id, page=1)
        return

    if data.startswith("admin_items_p_"):
        try:
            page = int(data.split("_")[-1])
        except ValueError:
            page = 1
        await show_admin_items(query, user_id, page=page)
        return

    if data.startswith("admin_item_owners_"):
        item_id = data[len("admin_item_owners_"):]
        if not item_id:
            await query.answer("شناسه نامعتبر", show_alert=True)
            return
        await show_admin_item_owners(query, user_id, item_id)
        return

    if data.startswith("admin_item_"):
        item_id = data[len("admin_item_"):]
        if not item_id:
            await query.answer("شناسه نامعتبر", show_alert=True)
            return
        await show_admin_item_detail(query, user_id, item_id)
        return

    if data.startswith("stats_"):
        char_id = int(data.split("_")[1])
        if not authorize_character(user_id, char_id):
            await deny_character_access(query)
            return
        await show_stats(query, char_id)
        return

    if data == "noop":
        return

    await query.answer("🚧 این بخش هنوز در دست توسعه است.", show_alert=True)


async def show_main_menu(query, user_id: int):
    await query.edit_message_text(
        "🌟 **Exelia Core**\n\n"
        "سیستم مرکزی دیجیتال RP اکسلیا\n\n"
        "از منوی زیر انتخاب کن:",
        reply_markup=main_menu_keyboard(user_id),
        parse_mode="Markdown"
    )


async def show_admin_type_menu(query, character_id: int, notice: str = ""):
    char = CHARACTER_SERVICE.get_character(character_id)
    if not char:
        await query.edit_message_text("کاراکتر یافت نشد")
        return
    types = char.types
    prefix = f"✔️ {notice}\n\n" if notice else ""
    await query.edit_message_text(
        f"{prefix}تیپ‌های {char.name}: {type_labels(types)}\n"
        "برای افزودن یا حذف، روی هر تیپ بزن:",
        reply_markup=admin_type_keyboard(character_id, types),
    )


async def show_character_creation(query):
    await query.edit_message_text(
        "👤 **Create Character**\n\n"
        "نژاد کاراکتر را انتخاب کن:",
        reply_markup=character_creation_keyboard(),
        parse_mode="Markdown"
    )


async def create_character(query, user_id: int, race: str):
    try:
        race_enum = Race(race)
        if race_enum == Race.HUMAN:
            raise ValueError("removed race")
        spec_enum = Specialization.UNASSIGNED
    except ValueError:
        await query.answer("ورودی نامعتبر", show_alert=True)
        return

    char = CHARACTER_SERVICE.create_character(user_id, query.from_user.first_name, race_enum, spec_enum)
    if not char:
        await query.answer("❌ ایجاد کاراکتر ناموفق (شاید قبلاً کاراکتر دارید)", show_alert=True)
        return

    await query.edit_message_text(
        f"✅ **Character Created!**\n\n"
        f"Name: **{char.name}**\n"
        f"Race: **{char.race.value}** (Sylvaris: Yes)\n"
        f"تیپ: **{type_labels(char.types)}**\n"
        f"Level: {char.level}\n"
        f"Combat Rank: {char.combat_rank.value}\n\n"
        f"Stats:\n"
        f"💪 STR: {char.stats.strength} | 🏃 DEX: {char.stats.dexterity} | ❤️ VIG: {char.stats.vigor}\n"
        f"⚡ STA: {char.stats.stamina} | 🧠 INT: {char.stats.intelligence} | 🔮 MAN: {char.stats.mana}\n"
        f"✨ FAI: {char.stats.faith} | 🍀 LUK: {char.stats.luck}\n\n"
        f"HP: {char.combat_state.hp}/{char.combat_state.max_hp}\n"
        f"Stamina: {char.combat_state.current_stamina}/{char.combat_state.max_stamina}\n"
        f"Mana: {char.combat_state.current_mana}/{char.combat_state.max_mana}",
        reply_markup=profile_keyboard(char.id, user_id),
        parse_mode="Markdown"
    )


async def show_profile(query, user_id: int):
    char = CHARACTER_SERVICE.get_active_character(user_id)
    if not char:
        await query.edit_message_text(
            "❌ کاراکتری یافت نشد",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("➕ Create", callback_data="create_character")]])
        )
        return

    await show_character_profile(query, user_id, char.id)


async def show_character_profile(query, user_id: int, character_id: int):
    char = CHARACTER_SERVICE.get_character(character_id)
    if not char:
        await query.answer("کاراکتر یافت نشد", show_alert=True)
        return

    if not authorize_character(user_id, character_id):
        await query.answer("⛔ این کاراکتر متعلق به شما نیست", show_alert=True)
        return

    profile = char.to_profile_dict()

    stats_text = ""
    for stat_name, stat_data in profile["stats"].items():
        stats_text += f"{STATS_CONFIG[stat_name].icon} {stat_name.capitalize()}: {stat_data['base']} ({stat_data['modified']})\n"

    text = (
        f"👤 **{profile['name']}**\n"
        f"Race: {profile['race']} | Sylvaris: {'Yes' if profile['sylvaris'] else 'No'}\n"
        f"تیپ‌ها: {type_labels(profile['types'])}\n\n"
        f"Level: {profile['level']} | XP: {profile['xp']}/{profile['xp_to_next']}\n"
        f"Combat Rank: {profile['combat_rank']} ({profile['combat_rank_label']})\n\n"
        f"{stats_text}\n"
        f"❤️ HP: {profile['hp']}\n"
        f"⚡ Stamina: {profile['stamina']}\n"
        f"🔮 Mana: {profile['mana']}\n\n"
        f"📊 Unallocated Stat Points: {profile['unallocated_stat_points']}\n"
        f"🌳 Unallocated Skill Points: {profile['unallocated_skill_points']}"
    )

    await query.edit_message_text(
        text,
        reply_markup=profile_keyboard(character_id, user_id),
        parse_mode="Markdown"
    )


async def show_combat_menu(query):
    await query.edit_message_text(
        "⚔️ **Combat System**\n\n"
        "نوع مبارزه را انتخاب کن:",
        reply_markup=combat_menu_keyboard(),
        parse_mode="Markdown"
    )


async def show_combat_logs(query, user_id: int):
    char = CHARACTER_SERVICE.get_active_character(user_id)
    if not char:
        await query.edit_message_text("❌ کاراکتری ندارید", reply_markup=main_menu_keyboard(user_id))
        return

    sessions = COMBAT_SERVICE.get_character_combat_sessions(char.id)
    if not sessions:
        await query.edit_message_text(
            "📋 **Combat Logs**\n\nهنوز جنگی ثبت نشده است.",
            reply_markup=combat_menu_keyboard(),
            parse_mode="Markdown"
        )
        return

    text = f"📋 **Combat Logs** ({len(sessions)})\n\n"
    for s in sessions:
        status_icon = "✅" if s["status"] == "finished" else "⏳"
        text += f"{status_icon} #{s['id']} — {s['session_type'].upper()}\n"
        text += f"   Status: {s['status']} | Rounds: {s['round_count']}\n\n"

    await query.edit_message_text(
        text,
        reply_markup=combat_logs_keyboard(sessions),
        parse_mode="Markdown"
    )


async def show_combat_replay(query, session_id: int):
    back = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="combat_logs")]])
    replay = COMBAT_SERVICE.get_combat_replay(session_id)

    def fit(text: str) -> str:
        return text if len(text) <= 4096 else "-".join(text.split("\n")[:80])[:4090] + "..."

    try:
        await query.edit_message_text(fit(replay), reply_markup=back, parse_mode="Markdown")
    except Exception:
        await query.edit_message_text(fit(replay), reply_markup=back)


async def show_bank(query, user_id: int):
    char = CHARACTER_SERVICE.get_active_character(user_id)
    if not char:
        await query.edit_message_text("❌ کاراکتری ندارید", reply_markup=main_menu_keyboard(user_id))
        return

    balance = BANK_SERVICE.get_balance(char.id, viewer_id=user_id)
    held = BANK_SERVICE.get_held_balance(char.id, viewer_id=user_id)
    await query.edit_message_text(
        f"🏦 **Exelia Central Bank**\n\n"
        f"Account: #{char.id:06d}\n"
        f"Owner: {char.name}\n\n"
        f"Balance: **{balance:,} XEL**\n"
        f"🔒 Held (escrow): {held:,} XEL\n\n"
        f"Currency: XEL (Exelian Credit)",
        reply_markup=bank_keyboard(),
        parse_mode="Markdown"
    )


async def show_bank_balance(query, user_id: int):
    char = CHARACTER_SERVICE.get_active_character(user_id)
    if not char:
        return

    balance = BANK_SERVICE.get_balance(char.id, viewer_id=user_id)
    account = BANK_SERVICE.get_account(char.id, viewer_id=user_id)

    text = (
        f"🏦 **Account Details**\n\n"
        f"Account: #{char.id:06d}\n"
        f"Owner: {char.name}\n\n"
        f"💰 Balance: **{balance:,} XEL**\n"
        f"📈 Total Income: {account.total_income:,} XEL\n"
        f"📉 Total Expenses: {account.total_expenses:,} XEL\n"
    )

    await query.edit_message_text(text, reply_markup=bank_keyboard(), parse_mode="Markdown")


async def show_transactions(query, user_id: int):
    char = CHARACTER_SERVICE.get_active_character(user_id)
    if not char:
        return

    transactions = BANK_SERVICE.get_transaction_history(char.id, viewer_id=user_id, limit=10)

    text = f"📜 **Recent Transactions**\n\n"
    for tx in transactions:
        sign = "+" if tx["amount"] > 0 else ""
        text += f"{sign}{tx['amount']:,} XEL | {tx['transaction_type']} | {tx['reason']}\n"

    await query.edit_message_text(text, reply_markup=bank_keyboard(), parse_mode="Markdown")


async def show_inventory(query, user_id: int):
    char = CHARACTER_SERVICE.get_active_character(user_id)
    if not char:
        await query.edit_message_text("❌ کاراکتری ندارید", reply_markup=main_menu_keyboard(user_id))
        return

    await query.edit_message_text(
        f"🎒 **{char.name}'s Inventory**\n\n"
        f"Select an option:",
        reply_markup=inventory_keyboard(char.id),
        parse_mode="Markdown"
    )


async def show_backpack(query, character_id: int):
    char = CHARACTER_SERVICE.get_character(character_id)
    if not char:
        return

    items = INVENTORY_SERVICE.get_inventory(character_id)
    backpack = [i for i in items if not i.is_equipped]

    if not backpack:
        text = "🎒 **Backpack**\n\n(Empty)"
    else:
        text = f"🎒 **Backpack** ({len(backpack)} items)\n\n"
        for inv_item in backpack:
            item = inv_item.item
            rarity_icon = {"common": "⚪", "uncommon": "🟢", "rare": "🔵", "epic": "🟣", "legendary": "🟠", "mythic": "🔴"}.get(item.rarity.value, "⚪")
            text += f"{rarity_icon} **{item.name}** x{inv_item.quantity}\n"
            text += f"   {item.description}\n"
            if item.attack_bonus:
                text += f"   ⚔️ ATK +{item.attack_bonus}\n"
            if item.defense_bonus:
                text += f"   🛡 DEF +{item.defense_bonus}\n"
            text += f"   💰 Value: {item.value} XEL\n\n"

    await query.edit_message_text(text, reply_markup=inventory_keyboard(character_id), parse_mode="Markdown")


async def show_equipped(query, character_id: int):
    char = CHARACTER_SERVICE.get_character(character_id)
    if not char:
        return

    equipped = INVENTORY_SERVICE.get_equipped_items(character_id)

    if not equipped:
        text = "🛡 **Equipped Items**\n\n(No items equipped)"
    else:
        text = f"🛡 **Equipped Items**\n\n"
        for inv_item in equipped:
            item = inv_item.item
            slot_name = inv_item.slot or "Unknown"
            text += f"**{slot_name}**: {item.name}\n"
            if item.attack_bonus:
                text += f"  ⚔️ ATK +{item.attack_bonus}\n"
            if item.defense_bonus:
                text += f"  🛡 DEF +{item.defense_bonus}\n"
            if item.hp_bonus:
                text += f"  ❤️ HP +{item.hp_bonus}\n"
            text += "\n"

    await query.edit_message_text(text, reply_markup=inventory_keyboard(character_id), parse_mode="Markdown")


async def show_skills_menu(query, user_id: int):
    char = CHARACTER_SERVICE.get_active_character(user_id)
    if not char:
        await query.edit_message_text("❌ کاراکتری ندارید", reply_markup=main_menu_keyboard(user_id))
        return

    await query.edit_message_text(
        f"🌳 **Skills - {char.name}**\n\n"
        f"Skill Points: {char.unallocated_skill_points}\n\n"
        f"Select an option:",
        reply_markup=skills_keyboard(char.id),
        parse_mode="Markdown"
    )


async def show_character_skills(query, character_id: int):
    char = CHARACTER_SERVICE.get_character(character_id)
    if not char:
        return

    skills = SKILL_SERVICE.get_character_skills(character_id)

    if not skills:
        text = "🌳 **My Skills**\n\n(No skills unlocked)"
    else:
        text = f"🌳 **My Skills** ({len(skills)} unlocked)\n\n"
        for cs in skills:
            skill = cs.skill
            cd = f" (CD: {cs.current_cooldown})" if cs.current_cooldown > 0 else ""
            text += f"🔹 **{skill.name}**{cd}\n"
            text += f"   {skill.description}\n"
            text += f"   Cost: ⚡{skill.stamina_cost} 🔮{skill.mana_cost} | CD: {skill.cooldown}턴\n\n"

    await query.edit_message_text(text, reply_markup=skills_keyboard(character_id), parse_mode="Markdown")


async def show_skill_tree(query, character_id: int):
    char = CHARACTER_SERVICE.get_character(character_id)
    if not char:
        return

    tree = SKILL_SERVICE.get_skill_tree(char.types, char.race)

    text = f"🌳 **درخت مهارت - {type_labels(char.types)}**\n\n"
    for category, skills in tree.items():
        text += f"**{category}**\n"
        for skill in skills:
            text += f"  🔹 {skill['name']} (Lv.{skill['required_level']}, {skill['unlock_cost_sp']} SP)\n"
        text += "\n"

    await query.edit_message_text(text, reply_markup=skills_keyboard(character_id), parse_mode="Markdown")


async def show_missions(query, user_id: int):
    char = CHARACTER_SERVICE.get_active_character(user_id)
    await query.edit_message_text(
        "📜 **Mission Board**\n\n"
        "Select an option:",
        reply_markup=missions_keyboard(char.id if char else None, user_id),
        parse_mode="Markdown"
    )


async def show_available_missions(query):
    missions = MISSION_SERVICE.list_missions(status=MissionStatus.AVAILABLE)

    if not missions:
        text = "📜 **Available Missions**\n\n(No missions available)"
    else:
        text = "📜 **Available Missions**\n\n"
        for m in missions[:10]:
            diff_icon = {"D": "⚪", "C": "🟢", "B": "🔵", "A": "🟣", "S": "🟠", "SS": "🔴"}.get(m.difficulty.value, "⚪")
            text += f"{diff_icon} **{m.mission_code}**: {m.name}\n"
            text += f"   Difficulty: {m.difficulty.value} | Type: {m.mission_type}\n"
            text += f"   Reward: {m.xel_reward:,} XEL + {m.xp_reward} XP\n\n"

    await query.edit_message_text(text, reply_markup=missions_keyboard(), parse_mode="Markdown")


async def show_my_missions(query, character_id: int):
    missions = MISSION_SERVICE.get_character_missions(character_id, MissionStatus.ACTIVE)

    if not missions:
        text = "📋 **My Active Missions**\n\n(No active missions)"
    else:
        text = "📋 **My Active Missions**\n\n"
        for m in missions:
            text += f"**{m.mission_code}**: {m.name}\n"
            text += f"   Status: {m.status.value}\n"
            obj = MISSION_SERVICE.get_objectives(m.id, character_id)
            for o in obj:
                status = "✅" if o.is_completed else "⬜"
                text += f"   {status} {o.description} ({o.current_count}/{o.required_count})\n"
            text += "\n"

    await query.edit_message_text(text, reply_markup=missions_keyboard(character_id), parse_mode="Markdown")


async def show_shops(query):
    await query.edit_message_text(
        "🛒 **Shops**\n\n"
        "Select an option:",
        reply_markup=shops_keyboard(),
        parse_mode="Markdown"
    )


async def show_shop_list(query):
    shops = SHOP_SERVICE.list_shops()

    text = "🏪 **Available Shops**\n\n"
    for shop in shops:
        text += f"**{shop.name}** ({shop.shop_type})\n"
        text += f"  📍 {shop.location}\n"
        text += f"  💰 Tax: {int(shop.tax_rate * 100)}%\n\n"

    keyboard = []
    for shop in shops:
        keyboard.append([InlineKeyboardButton(shop.name, callback_data=f"shop_{shop.id}")])
    keyboard.append([InlineKeyboardButton("🔙 Back", callback_data="shops")])

    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")


async def show_shop(query, shop_id: str):
    display = SHOP_SERVICE.get_shop_display(shop_id)
    await query.edit_message_text(display, reply_markup=shop_keyboard(shop_id), parse_mode="Markdown")


async def show_shop_buy(query, shop_id: str):
    items = SHOP_SERVICE.get_shop_items(shop_id)
    payload = [
        {"name": i.item.name, "price": i.price, "id": i.id}
        for i in items
    ]
    await query.edit_message_text(
        "🛒 **Buy Items**\n\n"
        "آیتم مورد نظر را انتخاب کن:",
        reply_markup=shop_buy_keyboard(shop_id, payload),
        parse_mode="Markdown"
    )


async def buy_item_from_shop(query, user_id: int, shop_id: str, shop_item_id: int):
    char = CHARACTER_SERVICE.get_active_character(user_id)
    if not char:
        await query.answer("❌ کاراکتری ندارید", show_alert=True)
        return

    success, msg = SHOP_SERVICE.buy_item(char.id, shop_id, shop_item_id, 1)

    if success:
        await query.answer("✅ خرید موفق", show_alert=True)
        await show_shop_buy(query, shop_id)
    else:
        await query.answer(f"❌ {msg}", show_alert=True)


async def show_world(query):
    await query.edit_message_text(
        "🌍 **World of Exelia**\n\n"
        "Explore the world:",
        reply_markup=world_keyboard(),
        parse_mode="Markdown"
    )


async def show_world_regions(query):
    await query.edit_message_text(
        REGION_SERVICE.get_regions_status_text(),
        reply_markup=world_keyboard(),
        parse_mode="Markdown",
    )


async def show_world_nexus(query):
    from services.rift_service import RIFT_SERVICE

    await query.edit_message_text(
        RIFT_SERVICE.get_rift_overview_text(),
        reply_markup=world_keyboard(),
        parse_mode="Markdown",
    )


async def show_gm_panel(query, user_id: int):
    if not PERMISSION_SERVICE.is_gm_or_above(user_id):
        await query.answer("⛔ فقط GMها", show_alert=True)
        return

    await query.edit_message_text(
        "⚙️ **GM Panel**\n\n"
        "Game Master tools:",
        reply_markup=gm_panel_keyboard(),
        parse_mode="Markdown"
    )


async def show_admin_panel(query, user_id: int):
    if not PERMISSION_SERVICE.is_admin_or_above(user_id):
        await query.answer("⛔ فقط ادمین‌ها", show_alert=True)
        return

    await query.edit_message_text(
        "🔧 **Admin Panel**\n\n"
        "System administration:",
        reply_markup=admin_panel_keyboard(),
        parse_mode="Markdown"
    )


async def show_world_treasury(query, user_id: int):
    if not PERMISSION_SERVICE.is_admin_or_above(user_id):
        await query.answer("⛔ فقط ادمین‌ها", show_alert=True)
        return

    panel = BANK_SERVICE.get_world_treasury_panel(viewer_id=user_id)
    if not panel:
        await query.edit_message_text(
            "🏛 خزانه پاداش باس هنوز صندوقی ندارد.\n\n"
            "بعد از اولین پیروزی بر یک باس، اینجا پر می‌شود.",
            reply_markup=admin_panel_keyboard(),
            parse_mode="Markdown"
        )
        return

    await query.edit_message_text(
        format_world_treasury_panel(panel),
        reply_markup=admin_panel_keyboard(),
        parse_mode="Markdown"
    )


async def show_system_stats(query, user_id: int):
    if not PERMISSION_SERVICE.is_admin_or_above(user_id):
        await query.answer("⛔ فقط ادمین‌ها", show_alert=True)
        return

    await query.edit_message_text(
        format_system_stats(SYSTEM_STATS.get_system_stats()),
        reply_markup=admin_panel_keyboard(),
        parse_mode="Markdown"
    )


async def show_admin_economy(query, user_id: int):
    if not PERMISSION_SERVICE.is_admin_or_above(user_id):
        await query.answer("⛔ فقط ادمین‌ها", show_alert=True)
        return

    overview = BANK_SERVICE.get_admin_economy_overview(viewer_id=user_id)
    if overview is None:
        await query.answer("⛔ دسترسی به آمار بانک ندارید", show_alert=True)
        return

    await query.edit_message_text(
        format_admin_economy_overview(overview),
        reply_markup=admin_panel_keyboard(),
        parse_mode="Markdown"
    )


async def show_audit_logs(query, user_id: int, page: int = 1):
    if not PERMISSION_SERVICE.is_admin_or_above(user_id):
        await query.answer("⛔ فقط ادمین‌ها", show_alert=True)
        return

    panel = LOGGER.get_audit_panel(viewer_id=user_id, page=page)
    if panel is None:
        await query.answer("⛔ دسترسی به لاگ ممیزی ندارید", show_alert=True)
        return

    await query.edit_message_text(
        format_audit_panel(panel),
        reply_markup=audit_panel_keyboard(
            panel["page"], panel["total_pages"]
        ),
        parse_mode="Markdown",
    )


async def show_admin_users(query, user_id: int, page: int = 1):
    if not PERMISSION_SERVICE.is_admin_or_above(user_id):
        await query.answer("⛔ فقط ادمین‌ها", show_alert=True)
        return

    panel = ADMIN_USERS.list_users(viewer_id=user_id, page=page)
    if panel is None:
        await query.answer("⛔ دسترسی به فهرست کاربران ندارید", show_alert=True)
        return

    await query.edit_message_text(
        format_admin_users_panel(panel),
        reply_markup=admin_users_keyboard(panel),
        parse_mode="Markdown",
    )


async def show_admin_user_detail(query, user_id: int, telegram_id: int):
    if not PERMISSION_SERVICE.is_admin_or_above(user_id):
        await query.answer("⛔ فقط ادمین‌ها", show_alert=True)
        return

    detail = ADMIN_USERS.get_user_detail(viewer_id=user_id, telegram_id=telegram_id)
    if detail is None:
        await query.answer("⛔ دسترسی یا کاربر یافت نشد", show_alert=True)
        return

    await query.edit_message_text(
        format_admin_user_detail(detail),
        reply_markup=admin_user_detail_keyboard(telegram_id),
        parse_mode="Markdown",
    )


async def show_admin_chars(query, user_id: int, page: int = 1,
                           status: Optional[str] = None, owner: Optional[int] = None):
    if not PERMISSION_SERVICE.is_admin_or_above(user_id):
        await query.answer("⛔ فقط ادمین‌ها", show_alert=True)
        return

    panel = ADMIN_USERS.list_characters(
        viewer_id=user_id, page=page, status=status, owner=owner,
    )
    if panel is None:
        await query.answer("⛔ دسترسی به فهرست کاراکترها ندارید", show_alert=True)
        return

    await query.edit_message_text(
        format_admin_chars_panel(panel),
        reply_markup=admin_chars_keyboard(panel),
        parse_mode="Markdown",
    )


async def show_admin_character_detail(query, user_id: int, character_id: int):
    if not PERMISSION_SERVICE.is_admin_or_above(user_id):
        await query.answer("⛔ فقط ادمین‌ها", show_alert=True)
        return

    detail = ADMIN_USERS.get_character_detail(
        viewer_id=user_id, character_id=character_id,
    )
    if detail is None:
        await query.answer("⛔ دسترسی یا کاراکتر یافت نشد", show_alert=True)
        return

    await query.edit_message_text(
        format_admin_character_detail(detail),
        reply_markup=admin_char_detail_keyboard(character_id),
        parse_mode="Markdown",
    )


async def show_admin_items(query, user_id: int, page: int = 1):
    if not PERMISSION_SERVICE.is_admin_or_above(user_id):
        await query.answer("⛔ فقط ادمین‌ها", show_alert=True)
        return

    panel = ADMIN_ITEMS.list_items(viewer_id=user_id, page=page)
    if panel is None:
        await query.answer("⛔ دسترسی به فهرست آیتم‌ها ندارید", show_alert=True)
        return

    await query.edit_message_text(
        format_admin_items_panel(panel),
        reply_markup=admin_items_keyboard(panel),
        parse_mode="Markdown",
    )


async def show_admin_item_detail(query, user_id: int, item_id: str):
    if not PERMISSION_SERVICE.is_admin_or_above(user_id):
        await query.answer("⛔ فقط ادمین‌ها", show_alert=True)
        return

    detail = ADMIN_ITEMS.get_item_definition(viewer_id=user_id, item_id=item_id)
    if detail is None:
        await query.answer("⛔ دسترسی یا آیتم یافت نشد", show_alert=True)
        return

    await query.edit_message_text(
        format_admin_item_definition(detail),
        reply_markup=admin_item_detail_keyboard(item_id),
        parse_mode="Markdown",
    )


async def show_admin_item_owners(query, user_id: int, item_id: str):
    if not PERMISSION_SERVICE.is_admin_or_above(user_id):
        await query.answer("⛔ فقط ادمین‌ها", show_alert=True)
        return

    data = ADMIN_ITEMS.get_item_owners(viewer_id=user_id, item_id=item_id)
    if data is None:
        await query.answer("⛔ دسترسی یا آیتم یافت نشد", show_alert=True)
        return

    await query.edit_message_text(
        format_admin_item_owners(data),
        reply_markup=admin_item_owners_keyboard(item_id),
        parse_mode="Markdown",
    )


async def show_stats(query, character_id: int):
    char = CHARACTER_SERVICE.get_character(character_id)
    if not char:
        return

    profile = char.to_profile_dict()

    text = f"📊 **Full Stats - {char.name}**\n\n"
    for stat_name, stat_data in profile["stats"].items():
        config = STATS_CONFIG[stat_name]
        text += f"{config.icon} **{config.name}**: {stat_data['base']} → {stat_data['modified']}\n"
        text += f"   {config.description}\n\n"

    await query.edit_message_text(text, reply_markup=profile_keyboard(character_id, char.telegram_id), parse_mode="Markdown")