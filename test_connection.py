import asyncio
from telegram import Bot
from config import BOT_TOKEN  # اگر اسم فایل تنظیماتت config نیست، تغییرش بده

async def main():
    bot = Bot(BOT_TOKEN)

    print("BOT INFO:")
    print(await bot.get_me())

    print("\nWEBHOOK INFO:")
    print(await bot.get_webhook_info())

asyncio.run(main())