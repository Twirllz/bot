import asyncio
from telegram import Bot
from config.settings import CONFIG

async def main():
    bot = Bot(CONFIG.BOT_TOKEN)

    me = await bot.get_me()
    webhook = await bot.get_webhook_info()

    print("Bot username:", me.username)
    print("Bot ID:", me.id)
    print("Webhook URL:", webhook.url)
    print("Pending updates:", webhook.pending_update_count)

    await bot.shutdown()

asyncio.run(main())