"""Boss commands and callbacks (Boss phase, advanced RP).

/boss shows the world boss status board with per-boss fight buttons. Fights run
as PVE combat sessions; this module wires the characters + session actions, the
boost survives across sessions and is paid out by services/boss_service.py.
GM management (gm_npcs) shares the same callbacks via Permission.MISSION_NPC_MANAGE
/ COMBAT_MANAGE.
"""

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes,
    CommandHandler,
    CallbackQueryHandler,
)

from services.character_service import CHARACTER_SERVICE
from services.boss_service import BOSS_SERVICE
from services.permissions import PERMISSION_SERVICE, Permission
from handlers.keyboards import boss_menu_keyboard, boss_action_keyboard
from handlers.main_handlers import handle_errors
from services.combat_service import (
    COMBAT_SERVICE,
    CombatAction,
    ActionType as CombatActionType,
)


def _active_character_or_none(user_id: int):
    try:
        return CHARACTER_SERVICE.get_active_character(user_id)
    except Exception:
        return None


def _gm_allowed(user_id: int) -> bool:
    return PERMISSION_SERVICE.has_permission(
        user_id, Permission.MISSION_NPC_MANAGE
    ) or PERMISSION_SERVICE.has_permission(user_id, Permission.COMBAT_MANAGE)


@handle_errors
async def boss_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        BOSS_SERVICE.get_bosses_status_text(),
        reply_markup=boss_menu_keyboard(BOSS_SERVICE.list_bosses()),
        parse_mode="Markdown",
    )


@handle_errors
async def boss_button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    data = query.data or ""

    if data == "boss_menu":
        await _render_boss_menu(query, user_id)
        return

    if data.startswith("boss_fight_"):
        boss_key = data.replace("boss_fight_", "")
        await _start_fight(query, user_id, boss_key)
        return

    if data.startswith("boss_act_"):
        await _fight_action(update, context, user_id)
        return

    if data == "gm_npcs":
        await _render_gm_panel(query, user_id)
        return

    if data.startswith("gm_boss_spawn_"):
        if not _gm_allowed(user_id):
            await query.answer("⛔ دسترسی مدیریتی ندارید", show_alert=True)
            return
        boss_key = data.replace("gm_boss_spawn_", "")
        ok, msg = BOSS_SERVICE.spawn(boss_key, user_id)
        await query.answer(msg, show_alert=True)
        await _render_gm_panel(query, user_id)
        return

    if data.startswith("gm_boss_kill_"):
        if not _gm_allowed(user_id):
            await query.answer("⛔ دسترسی مدیریتی ندارید", show_alert=True)
            return
        boss_key = data.replace("gm_boss_kill_", "")
        ok, msg = BOSS_SERVICE.force_kill(boss_key, user_id)
        await query.answer(msg, show_alert=True)
        await _render_gm_panel(query, user_id)
        return

    await query.answer("🚧 در حال توسعه", show_alert=True)


# ---------------------------------------------------------------------------
# Menu rendering
# ---------------------------------------------------------------------------

async def _render_boss_menu(query, user_id: int):
    text = BOSS_SERVICE.get_bosses_status_text()
    await query.edit_message_text(
        text,
        reply_markup=boss_menu_keyboard(BOSS_SERVICE.list_bosses()),
        parse_mode="Markdown",
    )


async def _render_gm_panel(query, user_id: int):
    if not _gm_allowed(user_id):
        await query.answer("⛔ دسترسی مدیریتی ندارید", show_alert=True)
        return
    from services.boss_service import boss_catalog

    lines = ["🛠 **مدیریت باس‌ها (GM)**", ""]
    keyboard = []
    for boss_key, template in sorted(boss_catalog().items()):
        row = BOSS_SERVICE.get_boss(boss_key)
        status = "⚔️" if row and row["status"] == "active" else "💤"
        lines.append("{0} **{1}** — {2}/{3}".format(
            status, template["name"], row["current_hp"] if row else 0,
            row["max_hp"] if row else 0,
        ))
        keyboard.append([
            InlineKeyboardButton("✨ Spawn " + template["name"], callback_data="gm_boss_spawn_%s" % boss_key),
            InlineKeyboardButton("💀 Kill " + template["name"], callback_data="gm_boss_kill_%s" % boss_key),
        ])
    keyboard.append([InlineKeyboardButton("🔙 Back", callback_data="boss_menu")])
    await query.edit_message_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown",
    )


# ---------------------------------------------------------------------------
# Fight flow
# ---------------------------------------------------------------------------

async def _start_fight(query, user_id: int, boss_key: str):
    char = _active_character_or_none(user_id)
    if not char:
        await query.answer("شما کاراکتر فعالی ندارید", show_alert=True)
        return

    session_id, err = BOSS_SERVICE.create_boss_fight([char.id], boss_key, initiator_id=user_id)
    if not session_id:
        await query.answer(err or "ساخت نبرد ناموفق بود", show_alert=True)
        await _render_boss_menu(query, user_id)
        return

    if not COMBAT_SERVICE.start_session(session_id, user_id):
        await query.answer("شروع نبرد ناموفق بود", show_alert=True)
        return

    text = (
        "⚔️ **نبرد باس آغاز شد**\n\n"
        + COMBAT_SERVICE.get_session_display(session_id)
    )
    await query.edit_message_text(
        text,
        reply_markup=boss_action_keyboard(session_id),
        parse_mode="Markdown",
    )


async def _fight_action(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int):
    query = update.callback_query
    parts = (query.data or "").replace("boss_act_", "").split("_", 1)
    try:
        session_id = int(parts[0])
    except (IndexError, ValueError):
        await query.answer("نبرد نامعتبر است", show_alert=True)
        return
    action_name = parts[1] if len(parts) > 1 else "status"

    if action_name == "status":
        await query.edit_message_text(
            "⚔️ **وضعیت نبرد**\n\n" + COMBAT_SERVICE.get_session_display(session_id),
            reply_markup=boss_action_keyboard(session_id),
            parse_mode="Markdown",
        )
        return

    action_map = {
        "light": CombatActionType.LIGHT_ATTACK,
        "heavy": CombatActionType.HEAVY_ATTACK,
        "dodge": CombatActionType.DODGE,
    }
    action_type = action_map.get(action_name)
    if action_type is None:
        await query.answer("اقدام نامعتبر است", show_alert=True)
        return

    char = _active_character_or_none(user_id)
    if not char:
        await query.answer("کاراکتر فعالی ندارید", show_alert=True)
        return

    current = COMBAT_SERVICE.get_current_turn_participant(session_id)
    if not current or current.character_id != char.id:
        await query.answer("⏳ نوبت شما نیست", show_alert=True)
        return

    npc = next(
        (p for p in COMBAT_SERVICE.get_participants(session_id) if p.is_npc),
        None,
    )
    if not npc:
        await query.answer("هدف معتبر نیست", show_alert=True)
        return

    result = COMBAT_SERVICE.process_action(
        session_id, char.id,
        CombatAction(
            actor_id=char.id,
            action_type=action_type,
            target_id=npc.character_id,
        ),
    )

    if not result.get("success", True):
        await query.answer(str(result.get("error") or "اقدام ناموفق بود"), show_alert=True)
        await query.edit_message_text(
            COMBAT_SERVICE.get_session_display(session_id),
            reply_markup=boss_action_keyboard(session_id),
            parse_mode="Markdown",
        )
        return

    session = COMBAT_SERVICE.get_session(session_id)
    if session and session["status"] == "finished":
        text = "🏁 **نبرد پایان یافت**\n\n" + BOSS_SERVICE.get_bosses_status_text()
        await query.edit_message_text(
            text,
            reply_markup=boss_menu_keyboard(BOSS_SERVICE.list_bosses()),
            parse_mode="Markdown",
        )
        return

    text = "✅ {0}\n\n{1}".format(
        result.get("message") or "اقدام انجام شد",
        COMBAT_SERVICE.get_session_display(session_id),
    )
    await query.edit_message_text(
        text,
        reply_markup=boss_action_keyboard(session_id),
        parse_mode="Markdown",
    )


def register_boss_handlers(app, priority: bool = True):
    """Attach /boss + boss callbacks. Priority callbacks capture boss_* before
    the generic button_handler runs."""
    app.add_handler(CommandHandler("boss", boss_command))
    team = CallbackQueryHandler(boss_button_handler, pattern="^(boss_|gm_boss_|gm_npcs)")
    if priority:
        app.add_handler(team)
    else:
        app.add_handler(team, group=1)
    return app