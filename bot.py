import asyncio
import logging
import os
from dotenv import load_dotenv

from maxapi import Bot, Dispatcher
from maxapi.types import BotStarted, MessageCreated, Command, MessageCallback
from maxapi.types.attachments.buttons import CallbackButton, LinkButton
from maxapi.types.attachments import AttachmentButton
from maxapi.types.attachments.attachment import ButtonsPayload
from maxapi.enums.attachment import AttachmentType

from database import (
    init_db_pool, close_db_pool,
    upsert_user, is_admin,
    get_campaign_by_slug, get_user_source,
    is_subscribed,
    add_channel_subscriber, remove_channel_subscriber,
    populate_initial_members, sync_members_task
)
from admin import (
    show_admin_menu, handle_admin_callback,
    handle_admin_message
)
import admin as admin_module

# ========================================
# LOGGING
# ========================================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# ========================================
# ENV + BOT
# ========================================
load_dotenv()
BOT_TOKEN    = os.getenv("BOT_TOKEN")
CHANNEL_LINK = os.getenv("CHANNEL_LINK", "https://max.ru/join/A_FpVRP8HVzlSkqBUvgAxhZwQ3aS_JNeS69-FJou_Bs")
# Max channels always use negative IDs — normalize regardless of what's in .env
CHANNEL_ID   = -abs(int(os.getenv("CHANNEL_ID", "76045014123971")))

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN не найден в .env!")

bot = Bot(BOT_TOKEN)
dp  = Dispatcher()


# ========================================
# KEYBOARDS
# ========================================

def subscribe_keyboard():
    """Subscribe button + 'I subscribed' check button."""
    return AttachmentButton(
        type=AttachmentType.INLINE_KEYBOARD,
        payload=ButtonsPayload(buttons=[
            [LinkButton(text="📢 Подписаться на канал", url=CHANNEL_LINK)],
            [CallbackButton(text="✅ Я подписался", payload="check_subscription")],
        ])
    )


# ========================================
# MESSAGES
# ========================================

async def send_subscribe_prompt(chat_id: int, user_name: str):
    """Ask user to subscribe to channel."""
    await bot.send_message(
        chat_id=chat_id,
        text=(
            f"👋 Привет, {user_name}!\n\n"
            f"Добро пожаловать в *Автовыбор*!\n\n"
            f"Мы помогаем выгодно привозить автомобили из Азии и Европы под ключ.\n\n"
            f"📢 Для продолжения подпишитесь на наш канал 👇\n"
            f"После подписки нажмите кнопку *«Я подписался»*"
            f"https://max.ru/join/A_FpVRP8HVzlSkqBUvgAxhZwQ3aS_JNeS69-FJou_Bs"
        ),
        attachments=[subscribe_keyboard()]
    )


async def send_welcome(chat_id: int, user_name: str):
    """Welcome message after subscription confirmed."""
    await bot.send_message(
        chat_id=chat_id,
        text=(
            f"✅ Отлично, {user_name}! Подписка подтверждена!\n\n"
            f"🚗 Мы помогаем выгодно и безопасно привозить автомобили "
            f"из Азии и Европы под ключ.\n\n"
            f"✅ Честные цены\n"
            f"✅ Проверенные авто\n"
            f"✅ Полное сопровождение сделки\n\n"
            f"Напишите нам — поможем подобрать идеальный автомобиль!"
            f"https://max.ru/join/A_FpVRP8HVzlSkqBUvgAxhZwQ3aS_JNeS69-FJou_Bs"
        )
    )


# ========================================
# HELPERS
# ========================================

def get_user_info(event):
    if hasattr(event, "user") and event.user:
        name = getattr(event.user, "first_name", None) or getattr(event.user, "name", None) or "пользователь"
        return event.user.user_id, name
    if hasattr(event, "message") and hasattr(event.message, "sender") and event.message.sender:
        sender = event.message.sender
        name = getattr(sender, "first_name", None) or getattr(sender, "name", None) or "пользователь"
        return sender.user_id, name
    raise Exception("Не удалось получить user info")


def parse_start_source(text: str) -> str | None:
    parts = text.strip().split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else None


# ========================================
# HANDLERS
# ========================================

@dp.bot_started()
async def bot_started_handler(event: BotStarted):
    user_id, user_name = get_user_info(event)

    # Deep-link campaign payload arrives here (not in MessageCreated) on a
    # user's very first contact with the bot — e.g. max.ru/<bot>?start=yandex_direct
    source = (event.payload or "").strip() or None
    logger.info(f"🆕 Bot started: {user_name} (ID: {user_id}) source='{source}'")

    if source:
        campaign = await get_campaign_by_slug(source)
        if not campaign:
            logger.info(f"  Unknown slug '{source}' — treating as direct")
            source = None

    await upsert_user(user_id=user_id, first_name=user_name, source=source)

    if not await is_subscribed(user_id):
        await send_subscribe_prompt(event.chat_id, user_name)
    else:
        await send_welcome(event.chat_id, user_name)


@dp.message_created(Command("start"))
async def start_handler(event: MessageCreated):
    user_id, user_name = get_user_info(event)
    chat_id = event.message.recipient.chat_id
    text    = event.message.body.text or ""

    # Parse and validate campaign source slug
    source = parse_start_source(text)
    logger.info(f"▶️ /start from {user_name} (ID: {user_id}) source='{source}'")

    if source:
        campaign = await get_campaign_by_slug(source)
        if not campaign:
            logger.info(f"  Unknown slug '{source}' — treating as direct")
            source = None

    await upsert_user(user_id=user_id, first_name=user_name, source=source)

    if not await is_subscribed(user_id):
        await send_subscribe_prompt(chat_id, user_name)
    else:
        await send_welcome(chat_id, user_name)


@dp.message_created(Command("admin"))
async def admin_command_handler(event: MessageCreated):
    user_id, user_name = get_user_info(event)
    chat_id = event.message.recipient.chat_id
    logger.info(f"🔐 /admin from {user_name} (ID: {user_id})")
    await upsert_user(user_id=user_id, first_name=user_name)

    if not await is_admin(user_id):
        await bot.send_message(chat_id=chat_id, text="⛔ У вас нет доступа к админ-панели.")
        return

    await show_admin_menu(bot, chat_id, user_id)


@dp.message_callback()
async def callback_handler(event: MessageCallback):
    user_id   = event.callback.user.user_id
    user_name = getattr(event.callback.user, "first_name", None) or "пользователь"
    chat_id   = event.message.recipient.chat_id
    payload   = event.callback.payload

    logger.info(f"🔘 Callback: '{payload}' from {user_name} (ID: {user_id})")
    await upsert_user(user_id=user_id, first_name=user_name)

    # ── Subscription check ────────────────────────────────────────────────
    if payload == "check_subscription":
        logger.info(f"🔄 Checking subscription for {user_id}...")
        # Small delay — give Max time to process the subscription event
        await asyncio.sleep(2)

        if await is_subscribed(user_id):
            await send_welcome(chat_id, user_name)
        else:
            await bot.send_message(
                chat_id=chat_id,
                text=(
                    "❌ Вы ещё не подписаны на канал.\n\n"
                    "Пожалуйста:\n"
                    "1. Нажмите кнопку *«Подписаться на канал»*\n"
                    "2. Подтвердите подписку\n"
                    "3. Вернитесь и нажмите *«Я подписался»*"
                ),
                attachments=[subscribe_keyboard()]
            )
        return

    # ── Admin callbacks ───────────────────────────────────────────────────
    if await is_admin(user_id):
        handled = await handle_admin_callback(bot, chat_id, user_id, payload)
        if handled:
            return

    await bot.send_message(chat_id=chat_id, text="⚠️ Неизвестная команда.")


@dp.message_created()
async def message_handler(event: MessageCreated):
    if not event.message.sender:
        return

    user_id, user_name = get_user_info(event)
    chat_id = event.message.recipient.chat_id
    text    = event.message.body.text or ""

    logger.info(f"💬 Message: '{text}' from {user_name} (ID: {user_id})")
    await upsert_user(user_id=user_id, first_name=user_name)

    # Admin FSM first
    if await is_admin(user_id):
        handled = await handle_admin_message(bot, chat_id, user_id, text)
        if handled:
            return

    # Check subscription — keep reminding until subscribed
    if not await is_subscribed(user_id):
        await send_subscribe_prompt(chat_id, user_name)
        return

    await send_welcome(chat_id, user_name)


# ========================================
# CHANNEL EVENTS
# ========================================

@dp.user_added()
async def user_added_handler(event):
    """Fires when user subscribes to the channel."""
    try:
        if not hasattr(event, "user") or not event.user:
            return

        # Only track our channel
        if hasattr(event, "chat_id"):
            if event.chat_id != CHANNEL_ID:
                logger.info(f"  Ignoring user_added for chat_id={event.chat_id} (not our channel {CHANNEL_ID})")
                return

        user_id    = event.user.user_id
        user_name  = getattr(event.user, "first_name", None) or ""
        source     = await get_user_source(user_id)

        logger.info(f"📢 Channel subscribe: {user_name} ({user_id}) source={source}")
        await add_channel_subscriber(user_id=user_id, first_name=user_name, source=source)

    except Exception as e:
        logger.error(f"❌ user_added_handler error: {e}", exc_info=True)


@dp.user_removed()
async def user_removed_handler(event):
    """Fires when user unsubscribes from the channel."""
    try:
        if not hasattr(event, "user") or not event.user:
            return

        if hasattr(event, "chat_id"):
            if event.chat_id != CHANNEL_ID:
                logger.info(f"  Ignoring user_removed for chat_id={event.chat_id} (not our channel {CHANNEL_ID})")
                return

        user_id   = event.user.user_id
        user_name = getattr(event.user, "first_name", None) or ""

        logger.info(f"❌ Channel unsubscribe: {user_name} ({user_id})")
        await remove_channel_subscriber(user_id=user_id)

    except Exception as e:
        logger.error(f"❌ user_removed_handler error: {e}", exc_info=True)


# ========================================
# MAIN
# ========================================

async def main():
    logger.info("=" * 55)
    logger.info("🚀 АВТОВЫБОР АНАЛИТИК БОТ ЗАПУСКАЕТСЯ")
    logger.info("=" * 55)

    await init_db_pool()
    await bot.delete_webhook()
    logger.info("✅ Webhook удалён")

    me = await bot.get_me()
    logger.info(f"✅ Бот: @{me.username} (ID: {me.user_id})")
    logger.info(f"✅ Channel: {CHANNEL_LINK} (ID: {CHANNEL_ID})")  # will always be negative

    # Set bot username for campaign links
    admin_module.BOT_USERNAME = "id662707047837_1_bot"
    logger.info(f"✅ Campaign links: max.ru/{admin_module.BOT_USERNAME}?start=...")

    # Load existing channel subscribers on first run
    await populate_initial_members()

    # Start background sync every 6 hours
    asyncio.create_task(sync_members_task())
    logger.info("✅ Background sync task started (every 6 hours)")

    logger.info("✅ Polling started — ожидаю сообщения...\n")
    await dp.start_polling(bot)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("🛑 Бот остановлен")
    finally:
        pass