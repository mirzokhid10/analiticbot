import logging
import re
from maxapi import Bot
from maxapi.types.attachments.buttons import CallbackButton, LinkButton
from maxapi.types.attachments import AttachmentButton
from maxapi.types.attachments.attachment import ButtonsPayload
from maxapi.enums.attachment import AttachmentType

from database import (
    get_admin_state, set_admin_state, clear_admin_state,
    get_all_campaigns, get_campaign_by_id, create_campaign,
    rename_campaign, delete_campaign, slug_exists,
    get_user_count, get_new_users_count,
    get_subscriber_count, get_new_subscribers_count,
    get_unsubscribers_count, get_subscription_sources
)

logger = logging.getLogger(__name__)

# ========================================
# FSM STATES
# ========================================
STATE_IDLE           = "IDLE"
STATE_CREATE_WAITING = "CREATE_WAITING_NAME"
STATE_RENAME_WAITING = "RENAME_WAITING_NAME"

# Set from bot.get_me() on startup
BOT_USERNAME = ""
CHANNEL_LINK = "https://max.ru/autoviborekb"


# ========================================
# HELPERS
# ========================================

def _keyboard(rows: list):
    built = []
    for row in rows:
        built.append([
            CallbackButton(text=text, payload=payload)
            for text, payload in row
        ])
    return AttachmentButton(
        type=AttachmentType.INLINE_KEYBOARD,
        payload=ButtonsPayload(buttons=built)
    )


TRANSLIT = {
    'а':'a','б':'b','в':'v','г':'g','д':'d','е':'e','ё':'yo',
    'ж':'zh','з':'z','и':'i','й':'y','к':'k','л':'l','м':'m',
    'н':'n','о':'o','п':'p','р':'r','с':'s','т':'t','у':'u',
    'ф':'f','х':'kh','ц':'ts','ч':'ch','ш':'sh','щ':'sch',
    'ъ':'','ы':'y','ь':'','э':'e','ю':'yu','я':'ya',
}

def make_slug(name: str) -> str:
    slug = name.lower()
    result = ""
    for ch in slug:
        result += TRANSLIT.get(ch, ch)
    result = re.sub(r'[^a-z0-9\s_]', '', result)
    result = re.sub(r'\s+', '_', result.strip())
    return result[:50]


def campaign_link(slug: str) -> str:
    return f"https://max.ru/{BOT_USERNAME}?start={slug}"


# ========================================
# ADMIN MENU
# ========================================

async def show_admin_menu(bot: Bot, chat_id: int, user_id: int):
    await clear_admin_state(user_id)
    kb = _keyboard([
        [("📎 Кампании",   "adm_campaigns")],
        [("📊 Статистика", "adm_stats")],
        [("❌ Закрыть",    "adm_close")],
    ])
    await bot.send_message(
        chat_id=chat_id,
        text="🔧 *Админ-панель — Аналитика*\n\nВыберите действие:",
        attachments=[kb]
    )


# ========================================
# CAMPAIGNS LIST
# ========================================

async def show_campaigns(bot: Bot, chat_id: int):
    campaigns = await get_all_campaigns()

    if not campaigns:
        kb = _keyboard([
            [("➕ Создать кампанию", "adm_create")],
            [("🔙 Назад",           "adm_menu")],
        ])
        await bot.send_message(
            chat_id=chat_id,
            text="📎 *Кампании*\n\nПока нет ни одной кампании. Создайте первую!",
            attachments=[kb]
        )
        return

    rows = []
    for c in campaigns:
        conv = round(c['subs'] / c['visits'] * 100) if c['visits'] > 0 else 0
        label = f"📎 {c['name']} — {c['visits']} / {c['subs']} подп. ({conv}%)"
        rows.append([(label, f"adm_camp_{c['id']}")])

    rows.append([("➕ Создать кампанию", "adm_create")])
    rows.append([("🔙 Назад",           "adm_menu")])

    kb = _keyboard(rows)
    await bot.send_message(
        chat_id=chat_id,
        text=(
            f"📎 *Кампании* ({len(campaigns)} шт.)\n\n"
            f"Формат: переходов / подписок (конверсия)\n\n"
            f"Выберите кампанию:"
        ),
        attachments=[kb]
    )


# ========================================
# CAMPAIGN DETAIL
# ========================================

async def show_campaign_detail(bot: Bot, chat_id: int, campaign_id: int):
    campaigns = await get_all_campaigns()
    c = next((x for x in campaigns if x['id'] == campaign_id), None)

    if not c:
        await bot.send_message(chat_id=chat_id, text="⚠️ Кампания не найдена.")
        return

    conv = round(c['subs'] / c['visits'] * 100) if c['visits'] > 0 else 0
    link = campaign_link(c['slug'])

    kb = _keyboard([
        [("✏️ Переименовать", f"adm_rename_{campaign_id}")],
        [("🗑 Удалить",       f"adm_delete_{campaign_id}")],
        [("🔙 К списку",      "adm_campaigns")],
    ])
    await bot.send_message(
        chat_id=chat_id,
        text=(
            f"📎 *{c['name']}*\n\n"
            f"🔗 Ссылка для рекламы:\n"
            f"`{link}`\n\n"
            f"📊 Результаты:\n"
            f"  Перешли в бот: {c['visits']}\n"
            f"  Подписались на канал: {c['subs']}\n"
            f"  Конверсия: {conv}%\n\n"
            f"_(ссылка не изменится при переименовании)_"
        ),
        attachments=[kb]
    )


# ========================================
# CREATE CAMPAIGN
# ========================================

async def show_create_prompt(bot: Bot, chat_id: int, user_id: int):
    await set_admin_state(user_id, STATE_CREATE_WAITING)
    kb = _keyboard([[("❌ Отмена", "adm_campaigns")]])
    await bot.send_message(
        chat_id=chat_id,
        text=(
            "➕ *Новая кампания*\n\n"
            "Отправьте название кампании:\n\n"
            "Примеры:\n"
            "• `Instagram июнь`\n"
            "• `Telegram баннер`\n"
            "• `Авито июль 2025`"
        ),
        attachments=[kb]
    )


async def handle_create_campaign(bot: Bot, chat_id: int, user_id: int, name: str):
    name = name.strip()
    if not name:
        await bot.send_message(chat_id=chat_id, text="⚠️ Название не может быть пустым. Попробуйте ещё раз:")
        return

    slug = make_slug(name)
    if not slug:
        await bot.send_message(chat_id=chat_id, text="⚠️ Не удалось создать ссылку. Попробуйте другое название:")
        return

    # Handle duplicate slugs
    base_slug = slug
    counter = 2
    while await slug_exists(slug):
        slug = f"{base_slug}_{counter}"
        counter += 1

    await create_campaign(name, slug, user_id)
    await clear_admin_state(user_id)

    link = campaign_link(slug)

    kb = _keyboard([
        [("📎 Все кампании", "adm_campaigns")],
        [("🔙 Главное меню", "adm_menu")],
    ])
    await bot.send_message(
        chat_id=chat_id,
        text=(
            f"✅ *Кампания создана!*\n\n"
            f"Название: *{name}*\n\n"
            f"🔗 Ссылка для рекламы:\n"
            f"`{link}`\n\n"
            f"Вставьте эту ссылку в рекламный кабинет.\n"
            f"Бот будет считать переходы и подписки автоматически."
        ),
        attachments=[kb]
    )
    logger.info(f"Admin {user_id} created campaign '{name}' → {slug}")


# ========================================
# RENAME CAMPAIGN
# ========================================

async def show_rename_prompt(bot: Bot, chat_id: int, user_id: int, campaign_id: int):
    c = await get_campaign_by_id(campaign_id)
    if not c:
        await bot.send_message(chat_id=chat_id, text="⚠️ Кампания не найдена.")
        return

    await set_admin_state(user_id, STATE_RENAME_WAITING, {"campaign_id": campaign_id})
    kb = _keyboard([[("❌ Отмена", f"adm_camp_{campaign_id}")]])
    await bot.send_message(
        chat_id=chat_id,
        text=(
            f"✏️ *Переименовать кампанию*\n\n"
            f"Текущее название: *{c['name']}*\n\n"
            f"⚠️ Ссылка для рекламы не изменится.\n\n"
            f"Отправьте новое название:"
        ),
        attachments=[kb]
    )


async def handle_rename_campaign(bot: Bot, chat_id: int, user_id: int, new_name: str):
    _, ctx = await get_admin_state(user_id)
    campaign_id = ctx.get("campaign_id")

    if not campaign_id:
        await bot.send_message(chat_id=chat_id, text="⚠️ Ошибка состояния. Попробуйте снова.")
        await clear_admin_state(user_id)
        return

    new_name = new_name.strip()
    if not new_name:
        await bot.send_message(chat_id=chat_id, text="⚠️ Название не может быть пустым. Попробуйте ещё раз:")
        return

    await rename_campaign(campaign_id, new_name)
    await clear_admin_state(user_id)

    c = await get_campaign_by_id(campaign_id)
    link = campaign_link(c['slug']) if c else "?"

    kb = _keyboard([
        [("📎 К кампании",   f"adm_camp_{campaign_id}")],
        [("🔙 Все кампании", "adm_campaigns")],
    ])
    await bot.send_message(
        chat_id=chat_id,
        text=(
            f"✅ *Переименовано!*\n\n"
            f"Новое название: *{new_name}*\n"
            f"Ссылка не изменилась:\n`{link}`"
        ),
        attachments=[kb]
    )
    logger.info(f"Admin {user_id} renamed campaign {campaign_id} → '{new_name}'")


# ========================================
# DELETE CAMPAIGN
# ========================================

async def show_delete_confirm(bot: Bot, chat_id: int, user_id: int, campaign_id: int):
    c = await get_campaign_by_id(campaign_id)
    if not c:
        await bot.send_message(chat_id=chat_id, text="⚠️ Кампания не найдена.")
        return

    kb = _keyboard([
        [("✅ Да, удалить", f"adm_confirm_delete_{campaign_id}")],
        [("❌ Отмена",      f"adm_camp_{campaign_id}")],
    ])
    await bot.send_message(
        chat_id=chat_id,
        text=(
            f"🗑 *Удалить кампанию?*\n\n"
            f"Название: *{c['name']}*\n\n"
            f"⚠️ Статистика по этой кампании будет потеряна."
        ),
        attachments=[kb]
    )


async def handle_delete_campaign(bot: Bot, chat_id: int, user_id: int, campaign_id: int):
    c = await get_campaign_by_id(campaign_id)
    name = c['name'] if c else "?"
    await delete_campaign(campaign_id)
    await clear_admin_state(user_id)

    kb = _keyboard([
        [("📎 Все кампании", "adm_campaigns")],
        [("🔙 Главное меню", "adm_menu")],
    ])
    await bot.send_message(
        chat_id=chat_id,
        text=f"✅ Кампания *{name}* удалена.",
        attachments=[kb]
    )
    logger.info(f"Admin {user_id} deleted campaign {campaign_id} '{name}'")


# ========================================
# STATISTICS
# ========================================

async def show_stats(bot: Bot, chat_id: int):
    # Bot users
    total_users  = await get_user_count()
    users_today  = await get_new_users_count(1)
    users_week   = await get_new_users_count(7)
    users_month  = await get_new_users_count(30)

    # Channel subscribers
    total_subs   = await get_subscriber_count()
    subs_today   = await get_new_subscribers_count(1)
    subs_week    = await get_new_subscribers_count(7)
    subs_month   = await get_new_subscribers_count(30)
    unsub_month  = await get_unsubscribers_count(30)
    net_month    = subs_month - unsub_month

    # Per-campaign breakdown
    sources = await get_subscription_sources()
    sources_text = ""
    for s in sources:
        conv_str = f"{s['conv']}%" if s['visits'] > 0 else "—"
        sources_text += (
            f"\n  *{s['label']}*\n"
            f"    Перешли в бот: {s['visits']}\n"
            f"    Подписались: {s['subs']} (конверсия {conv_str})\n"
        )
    if not sources_text:
        sources_text = "  Нет данных"

    kb = _keyboard([[("🔙 Главное меню", "adm_menu")]])
    await bot.send_message(
        chat_id=chat_id,
        text=(
            f"📊 *Статистика*\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🤖 *Пользователи бота*\n"
            f"  Всего: {total_users}\n"
            f"  Сегодня: +{users_today}\n"
            f"  За неделю: +{users_week}\n"
            f"  За месяц: +{users_month}\n\n"
            f"📢 *Подписчики канала*\n"
            f"  Сейчас: {total_subs}\n"
            f"  Новых сегодня: +{subs_today}\n"
            f"  Новых за неделю: +{subs_week}\n"
            f"  Новых за месяц: +{subs_month}\n"
            f"  Отписок за месяц: -{unsub_month}\n"
            f"  Рост за месяц: {'+' if net_month >= 0 else ''}{net_month}\n\n"
            f"📎 *По кампаниям*\n"
            f"{sources_text}"
        ),
        attachments=[kb]
    )


# ========================================
# CALLBACK ROUTER
# ========================================

async def handle_admin_callback(bot: Bot, chat_id: int, user_id: int, payload: str) -> bool:
    if not payload.startswith("adm_"):
        return False

    if payload == "adm_menu":
        await show_admin_menu(bot, chat_id, user_id)
    elif payload == "adm_campaigns":
        await show_campaigns(bot, chat_id)
    elif payload == "adm_create":
        await show_create_prompt(bot, chat_id, user_id)
    elif payload.startswith("adm_camp_"):
        campaign_id = int(payload.replace("adm_camp_", ""))
        await show_campaign_detail(bot, chat_id, campaign_id)
    elif payload.startswith("adm_rename_"):
        campaign_id = int(payload.replace("adm_rename_", ""))
        await show_rename_prompt(bot, chat_id, user_id, campaign_id)
    elif payload.startswith("adm_delete_"):
        campaign_id = int(payload.replace("adm_delete_", ""))
        await show_delete_confirm(bot, chat_id, user_id, campaign_id)
    elif payload.startswith("adm_confirm_delete_"):
        campaign_id = int(payload.replace("adm_confirm_delete_", ""))
        await handle_delete_campaign(bot, chat_id, user_id, campaign_id)
    elif payload == "adm_stats":
        await show_stats(bot, chat_id)
    elif payload == "adm_close":
        await clear_admin_state(user_id)
        await bot.send_message(chat_id=chat_id, text="✅ Панель закрыта.")

    return True


# ========================================
# MESSAGE ROUTER (FSM)
# ========================================

async def handle_admin_message(bot: Bot, chat_id: int, user_id: int, text: str) -> bool:
    state, ctx = await get_admin_state(user_id)

    if state == STATE_CREATE_WAITING:
        await handle_create_campaign(bot, chat_id, user_id, text)
        return True

    if state == STATE_RENAME_WAITING:
        await handle_rename_campaign(bot, chat_id, user_id, text)
        return True

    return False