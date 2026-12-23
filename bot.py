#!/usr/bin/env python3
"""
Exelia Core - Telegram Bot Entry Point
The digital nervous system of Exelia RP world.
"""

import asyncio
import signal
import sys
from pathlib import Path

# Add project root to Python path (handles /app vs /app/exelia-core)
PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))

from telegram.ext import Application, CommandHandler, CallbackQueryHandler

from config.settings import CONFIG
from database.database import DB
from handlers.main_handlers import start, button_handler
from services.logging_service import LOGGER, LogCategory, LogLevel
from services.rules_service import RULES_SERVICE
from services.scheduler import run_sweepers
from services.bank_api_server import start_bank_api_server


class ExeliaBot:
    def __init__(self):
        self.application: Application = None
        self._shutdown_event = asyncio.Event()
        self._sweeper_task: asyncio.Task = None
        self._bank_server = None

    async def initialize(self):
        print("🌟 Initializing Exelia Core...")

        rules = RULES_SERVICE.register_current(notes="boot")
        if rules["drift"]:
            LOGGER.rules_warning(
                f"Rules drift detected at boot: v{rules['version']} signature "
                f"changed without a version bump"
            )

        self.application = (
            Application.builder()
            .token(CONFIG.BOT_TOKEN)
            .concurrent_updates(True)
            .build()
        )

        self.application.add_handler(CommandHandler("start", start))
        from handlers.boss_handlers import register_boss_handlers
        register_boss_handlers(self.application, priority=True)
        from handlers.admin_actions_handlers import register_admin_action_handlers
        register_admin_action_handlers(self.application)
        from handlers.profile_handlers import register_profile_handlers
        register_profile_handlers(self.application)
        self.application.add_handler(CallbackQueryHandler(button_handler))

        await self.application.initialize()
        await self.application.start()

        self._sweeper_task = asyncio.create_task(
            run_sweepers(self._shutdown_event, interval_seconds=30)
        )

        self._bank_server = start_bank_api_server()

        print("✅ Exelia Core initialized successfully")
        print(f"🤖 Bot: @{(await self.application.bot.get_me()).username}")
        print(f"💾 Database: {CONFIG.DATABASE_PATH}")
        print(f"👑 Owners: {CONFIG.OWNER_IDS}")

    async def run(self):
        await self.application.updater.start_polling(
            allowed_updates=["message", "callback_query"],
            drop_pending_updates=True,
        )

        print("🔄 Bot is running... Press Ctrl+C to stop")

        try:
            await self._shutdown_event.wait()
        except asyncio.CancelledError:
            pass

    async def shutdown(self):
        print("\n🛑 Shutting down Exelia Core...")
        if self._bank_server is not None:
            self._bank_server.shutdown()
            self._bank_server.server_close()
        await self.application.updater.stop()
        await self.application.stop()
        await self.application.shutdown()
        print("✅ Shutdown complete")


async def main():
    bot = ExeliaBot()

    def signal_handler():
        bot._shutdown_event.set()

    if sys.platform != "win32":
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, signal_handler)
    else:
        signal.signal(signal.SIGINT, lambda s, f: bot._shutdown_event.set())
        signal.signal(signal.SIGTERM, lambda s, f: bot._shutdown_event.set())

    try:
        await bot.initialize()
        await bot.run()
    except Exception as e:
        LOGGER.system(f"Fatal error: {e}", level="CRITICAL")
        raise
    finally:
        await bot.shutdown()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n👋 Goodbye!")
    except Exception as e:
        print(f"❌ Fatal error: {e}")
        sys.exit(1)