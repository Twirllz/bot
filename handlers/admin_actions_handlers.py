"""Admin Action Framework — Telegram wiring (Phase A).

Commands:
- /gitem <character_id> <item_id> <qty> <reason ...>  → award_item
- /grantxel <character_id> <amount> <reason ...>      → grant_xel
- /removeitem <character_id> <item_id> [qty] [--inv <id>] <reason ...>
                                                        → remove_item
- /revive <character_id> <reason ...>                 → revive_character
- /modifystats <character_id> <stat> <delta> <reason ...>
                                                        → modify_stats
- /bumprules <version> <reason ...>                   → bump_rules_version
- /setregion <region_id> [--ac <0-100>] [--cr <0-100>]
  [--th <safe|low|medium|high|extreme>] <reason ...>   → set_region_state
- /closerift <rift_id> <reason ...>                   → close_rift
- /sealrift <rift_id> <reason ...>                    → seal_rift
- /respawnboss <boss_key> <reason ...>                → respawn_boss
- /defeatboss <boss_key> <reason ...>                 → defeat_boss
- /createevent <event_type> <name> [--region <region_id>] <reason ...>
                                                        → create_world_event
- /cancelevent <event_id> <reason ...>                → cancel_world_event

Each prepares the action (validation + permission) and shows a two-step
confirmation preview. Destructive actions need a second confirmation press.
Only the actor who issued the command may confirm or cancel.

Callbacks: ``admin_action_confirm_{token}`` / ``admin_action_cancel_{token}``.
"""

import time

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ContextTypes,
    CommandHandler,
    CallbackQueryHandler,
)

from services.admin_actions import (
    ADMIN_ACTIONS,
    AdminActionError,
)
from handlers.main_handlers import handle_errors


def _auto_reference(action_id: str) -> str:
    return "admin:{0}:{1}:{2}".format(action_id, int(time.time() * 1000), id(action_id) & 0xFFFFFF)


def _confirm_keyboard(token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ تأیید", callback_data=f"admin_action_confirm_{token}"),
                InlineKeyboardButton("❌ لغو", callback_data=f"admin_action_cancel_{token}"),
            ]
        ]
    )


async def _send_action_preview(
    message, user_id: int, action_id: str,
    target_spec: dict, params: dict, reason: str,
):
    reference_id = _auto_reference(action_id)
    try:
        prepared = ADMIN_ACTIONS.prepare(
            viewer_id=user_id,
            action_id=action_id,
            target_spec=target_spec,
            params=params,
            reason=reason,
            reference_id=reference_id,
        )
    except AdminActionError as exc:
        await message.reply_text(f"⚠ [{exc.code}] {exc.message}")
        return

    token = prepared["token"]
    warn = (
        "⚠️ *عملیات مخرب و برگشت‌ناپذیر*\n\n"
        if prepared.get("destructive")
        else ""
    )
    text = (
        "📝 *پیش‌نمایش عملیات*\n"
        f"{warn}{prepared['preview']}\n"
        f"reference: `{prepared['reference_id']}`\n\n"
        "_برای اجرا تأیید کنید؛ در غیر این صورت لغو کنید._"
    )
    await message.reply_text(
        text,
        reply_markup=_confirm_keyboard(token),
        parse_mode="Markdown",
    )


@handle_errors
async def admin_grant_item_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 4:
        await update.message.reply_text(
            "استفاده: /gitem <character_id> <item_id> <qty> <دلیل...>"
        )
        return

    try:
        char_id = int(args[0])
        item_id = args[1]
        qty = int(args[2])
    except (TypeError, ValueError):
        await update.message.reply_text(
            "character_id و qty باید عدد باشند"
        )
        return

    reason = " ".join(args[3:]).strip()
    await _send_action_preview(
        update.message, user.id, "award_item",
        {"character_id": char_id},
        {"item_id": item_id, "quantity": qty},
        reason,
    )


@handle_errors
async def admin_grant_xel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 3:
        await update.message.reply_text(
            "استفاده: /grantxel <character_id> <amount> <دلیل...>"
        )
        return

    try:
        char_id = int(args[0])
        amount = int(args[1])
    except (TypeError, ValueError):
        await update.message.reply_text(
            "character_id و amount باید عدد باشند"
        )
        return

    reason = " ".join(args[2:]).strip()
    await _send_action_preview(
        update.message, user.id, "grant_xel",
        {"character_id": char_id},
        {"amount": amount},
        reason,
    )


@handle_errors
async def admin_remove_item_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 3:
        await update.message.reply_text(
            "استفاده: /removeitem <character_id> <item_id> [qty] [--inv <id>] <دلیل...>"
        )
        return

    try:
        char_id = int(args[0])
        item_id = args[1]
    except (TypeError, ValueError):
        await update.message.reply_text("character_id باید عدد باشد")
        return

    qty = 1
    inventory_id = None
    tokens = list(args[2:])

    if tokens and tokens[0].isdigit():
        qty = int(tokens.pop(0))

    if tokens and tokens[0] == "--inv":
        if len(tokens) < 2:
            await update.message.reply_text(
                "بعد از --inv شناسه instance را بنویسید"
            )
            return
        try:
            inventory_id = int(tokens[1])
        except (TypeError, ValueError):
            await update.message.reply_text("شناسه instance باید عدد باشد")
            return
        tokens = tokens[2:]

    reason = " ".join(tokens).strip()
    params = {"item_id": item_id, "quantity": qty}
    if inventory_id is not None:
        params["inventory_id"] = inventory_id

    await _send_action_preview(
        update.message, user.id, "remove_item",
        {"character_id": char_id},
        params,
        reason,
    )


@handle_errors
async def admin_revive_character_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "استفاده: /revive <character_id> <دلیل...>"
        )
        return

    try:
        char_id = int(args[0])
    except (TypeError, ValueError):
        await update.message.reply_text("character_id باید عدد باشد")
        return

    reason = " ".join(args[1:]).strip()
    await _send_action_preview(
        update.message, user.id, "revive_character",
        {"character_id": char_id},
        {},
        reason,
    )


@handle_errors
async def admin_modify_stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 4:
        await update.message.reply_text(
            "استفاده: /modifystats <character_id> <stat> <delta> <دلیل...>"
        )
        return

    try:
        char_id = int(args[0])
    except (TypeError, ValueError):
        await update.message.reply_text("character_id باید عدد باشد")
        return

    stat = args[1]
    try:
        delta = int(args[2])
    except (TypeError, ValueError):
        await update.message.reply_text("delta باید عدد صحیح باشد")
        return

    reason = " ".join(args[3:]).strip()
    await _send_action_preview(
        update.message, user.id, "modify_stats",
        {"character_id": char_id},
        {"stat": stat, "delta": delta},
        reason,
    )


@handle_errors
async def admin_bump_rules_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "استفاده: /bumprules <version> <دلیل...>"
        )
        return

    try:
        version = int(args[0])
    except (TypeError, ValueError):
        await update.message.reply_text("version باید عدد صحیح باشد")
        return

    reason = " ".join(args[1:]).strip()
    await _send_action_preview(
        update.message, user.id, "bump_rules_version",
        {},
        {"version": version},
        reason,
    )


@handle_errors
async def admin_set_region_state_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 3:
        await update.message.reply_text(
            "استفاده: /setregion <region_id> [--ac <0-100>] [--cr <0-100>] "
            "[--th <safe|low|medium|high|extreme>] <دلیل...>"
        )
        return

    region_id = args[0]
    fields = {"--ac": "nexus_activity", "--cr": "corruption_level", "--th": "threat_level"}
    params: dict = {}
    reason_tokens: list = []
    tokens = list(args[1:])
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in fields and i + 1 < len(tokens):
            params[fields[token]] = tokens[i + 1]
            i += 2
            continue
        reason_tokens.append(token)
        i += 1

    if not params:
        await update.message.reply_text(
            "حداقل یکی از --ac / --cr / --th را وارد کنید"
        )
        return

    reason = " ".join(reason_tokens).strip()
    await _send_action_preview(
        update.message, user.id, "set_region_state",
        {"region_id": region_id},
        params,
        reason,
    )


@handle_errors
async def admin_close_rift_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "استفاده: /closerift <rift_id> <دلیل...>"
        )
        return

    try:
        rift_id = int(args[0])
    except (TypeError, ValueError):
        await update.message.reply_text("rift_id باید عدد باشد")
        return

    reason = " ".join(args[1:]).strip()
    await _send_action_preview(
        update.message, user.id, "close_rift",
        {"rift_id": rift_id},
        {},
        reason,
    )


@handle_errors
async def admin_seal_rift_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "استفاده: /sealrift <rift_id> <دلیل...>"
        )
        return

    try:
        rift_id = int(args[0])
    except (TypeError, ValueError):
        await update.message.reply_text("rift_id باید عدد باشد")
        return

    reason = " ".join(args[1:]).strip()
    await _send_action_preview(
        update.message, user.id, "seal_rift",
        {"rift_id": rift_id},
        {},
        reason,
    )


@handle_errors
async def admin_respawn_boss_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "استفاده: /respawnboss <boss_key> <دلیل...>"
        )
        return

    boss_key = args[0]
    reason = " ".join(args[1:]).strip()
    await _send_action_preview(
        update.message, user.id, "respawn_boss",
        {"boss_key": boss_key},
        {},
        reason,
    )


@handle_errors
async def admin_defeat_boss_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "استفاده: /defeatboss <boss_key> <دلیل...>"
        )
        return

    boss_key = args[0]
    reason = " ".join(args[1:]).strip()
    await _send_action_preview(
        update.message, user.id, "defeat_boss",
        {"boss_key": boss_key},
        {},
        reason,
    )


@handle_errors
async def admin_create_world_event_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 3:
        await update.message.reply_text(
            "استفاده: /createevent <event_type> <name> [--region <region_id>] <دلیل...>"
        )
        return

    event_type = args[0]
    name = args[1]
    tokens = list(args[2:])
    region_id = None
    reason_tokens = []
    i = 0
    while i < len(tokens):
        if tokens[i] == "--region" and i + 1 < len(tokens):
            region_id = tokens[i + 1]
            i += 2
            continue
        reason_tokens.append(tokens[i])
        i += 1

    params = {"event_type": event_type, "name": name}
    if region_id is not None:
        params["region_id"] = region_id

    reason = " ".join(reason_tokens).strip()
    await _send_action_preview(
        update.message, user.id, "create_world_event",
        {},
        params,
        reason,
    )


@handle_errors
async def admin_cancel_world_event_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or update.message is None:
        return

    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "استفاده: /cancelevent <event_id> <دلیل...>"
        )
        return

    try:
        event_id = int(args[0])
    except (TypeError, ValueError):
        await update.message.reply_text("event_id باید عدد باشد")
        return

    reason = " ".join(args[1:]).strip()
    await _send_action_preview(
        update.message, user.id, "cancel_world_event",
        {"event_id": event_id},
        {},
        reason,
    )


@handle_errors
async def admin_action_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query is None:
        return
    await query.answer()
    user_id = query.from_user.id
    data = query.data or ""

    if data.startswith("admin_action_confirm_"):
        token = data[len("admin_action_confirm_"):]
        await _confirm(query, user_id, token)
        return

    if data.startswith("admin_action_cancel_"):
        token = data[len("admin_action_cancel_"):]
        await _cancel(query, user_id, token)
        return


async def _confirm(query, user_id: int, token: str):
    try:
        result = ADMIN_ACTIONS.apply(token, user_id)
    except AdminActionError as exc:
        await query.edit_message_text(f"⚠ [{exc.code}] {exc.message}")
        return

    if result["status"] == "needs_second_confirm":
        await query.edit_message_text(
            "⚠️ *عملیات مخرب* — برای تأیید نهایی دوباره دکمه زیر را بزنید\n"
            f"reference: `{result['reference_id']}`",
            reply_markup=_confirm_keyboard(token),
            parse_mode="Markdown",
        )
        return

    if result["status"] == "applied":
        await query.edit_message_text(
            f"✅ عملیات انجام شد\n\n{result['note']}\n"
            f"reference: `{result['reference_id']}`",
            parse_mode="Markdown",
        )
        return

    await query.edit_message_text(
        f"ℹ️ {result['message']}\nreference: `{result['reference_id']}`",
        parse_mode="Markdown",
    )


async def _cancel(query, user_id: int, token: str):
    try:
        result = ADMIN_ACTIONS.cancel(token, user_id)
    except AdminActionError as exc:
        await query.edit_message_text(f"⚠ [{exc.code}] {exc.message}")
        return
    await query.edit_message_text(
        f"❌ عملیات لغو شد\nreference: `{result['reference_id']}`",
        parse_mode="Markdown",
    )


def register_admin_action_handlers(app):
    """Attach /gitem, /grantxel, /removeitem, /revive, /modifystats,
    /bumprules, /setregion, /closerift, /sealrift, /respawnboss,
    /defeatboss, /createevent, /cancelevent
    + the admin_action_* confirm/cancel callbacks.

    The CallbackQueryHandler is pattern-scoped to ``admin_action_`` so it only
    captures confirmation buttons; every other callback falls through to the
    generic ``button_handler`` in main_handlers."""
    app.add_handler(CommandHandler("gitem", admin_grant_item_command))
    app.add_handler(CommandHandler("grantxel", admin_grant_xel_command))
    app.add_handler(CommandHandler("removeitem", admin_remove_item_command))
    app.add_handler(CommandHandler("revive", admin_revive_character_command))
    app.add_handler(CommandHandler("modifystats", admin_modify_stats_command))
    app.add_handler(CommandHandler("bumprules", admin_bump_rules_command))
    app.add_handler(CommandHandler("setregion", admin_set_region_state_command))
    app.add_handler(CommandHandler("closerift", admin_close_rift_command))
    app.add_handler(CommandHandler("sealrift", admin_seal_rift_command))
    app.add_handler(CommandHandler("respawnboss", admin_respawn_boss_command))
    app.add_handler(CommandHandler("defeatboss", admin_defeat_boss_command))
    app.add_handler(CommandHandler("createevent", admin_create_world_event_command))
    app.add_handler(CommandHandler("cancelevent", admin_cancel_world_event_command))
    app.add_handler(
        CallbackQueryHandler(admin_action_callback, pattern=r"^admin_action_")
    )
    return app