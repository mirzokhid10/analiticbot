import aiomysql
import os
import json
import logging
import aiohttp
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)

MYSQL_CONFIG = {
    'host': os.getenv("DB_HOST", "localhost"),
    'port': int(os.getenv("DB_PORT", 3306)),
    'user': os.getenv("DB_USER", "root"),
    'password': os.getenv("DB_PASSWORD", "1234"),
    'db': os.getenv("DB_NAME", "analiticbot"),
    'charset': 'utf8mb4',
    'autocommit': True
}

BOT_TOKEN  = os.getenv("BOT_TOKEN")
CHANNEL_ID = int(os.getenv("CHANNEL_ID", "0"))

db_pool = None


# ========================================
# INIT
# ========================================

async def init_db_pool():
    global db_pool
    db_pool = await aiomysql.create_pool(
        host=MYSQL_CONFIG['host'],
        port=MYSQL_CONFIG['port'],
        user=MYSQL_CONFIG['user'],
        password=MYSQL_CONFIG['password'],
        db=MYSQL_CONFIG['db'],
        charset=MYSQL_CONFIG['charset'],
        autocommit=MYSQL_CONFIG['autocommit'],
        minsize=1,
        maxsize=10
    )
    logger.info("✅ MySQL pool created")
    await create_tables()
    await seed_first_admin()


async def close_db_pool():
    global db_pool
    if db_pool:
        db_pool.close()
        await db_pool.wait_closed()
        logger.info("✅ MySQL pool closed")


# ========================================
# CREATE TABLES
# ========================================

async def create_tables():
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:

            # Users — everyone who started the bot
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id         BIGINT PRIMARY KEY,
                    first_name VARCHAR(255),
                    source     VARCHAR(100) DEFAULT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    last_seen  TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                ) CHARACTER SET utf8mb4
            """)

            # Admins
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS admins (
                    id         INT AUTO_INCREMENT PRIMARY KEY,
                    user_id    BIGINT UNIQUE NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                ) CHARACTER SET utf8mb4
            """)

            # Campaigns
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS campaigns (
                    id         INT AUTO_INCREMENT PRIMARY KEY,
                    name       VARCHAR(255) NOT NULL,
                    slug       VARCHAR(100) UNIQUE NOT NULL,
                    created_by BIGINT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                ) CHARACTER SET utf8mb4
            """)

            # Channel subscribers — current state
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS channel_subscribers (
                    id            INT AUTO_INCREMENT PRIMARY KEY,
                    user_id       BIGINT NOT NULL,
                    first_name    VARCHAR(255),
                    source        VARCHAR(100) DEFAULT NULL,
                    subscribed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE KEY unique_user (user_id)
                ) CHARACTER SET utf8mb4
            """)
            # Migration: add first_name and source if table existed without them
            for col, definition in [
                ("first_name", "VARCHAR(255)"),
                ("source",     "VARCHAR(100) DEFAULT NULL"),
            ]:
                try:
                    await cur.execute(
                        f"ALTER TABLE channel_subscribers ADD COLUMN {col} {definition}"
                    )
                    logger.info(f"✅ Migration: column '{col}' added to channel_subscribers")
                except Exception:
                    pass  # Column already exists

            # Subscription events — full history
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS subscription_events (
                    id         INT AUTO_INCREMENT PRIMARY KEY,
                    user_id    BIGINT NOT NULL,
                    event      VARCHAR(20) NOT NULL,
                    source     VARCHAR(100) DEFAULT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                ) CHARACTER SET utf8mb4
            """)

            # Admin FSM states
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS admin_states (
                    user_id    BIGINT PRIMARY KEY,
                    state      VARCHAR(100) NOT NULL DEFAULT 'IDLE',
                    context    JSON,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                ) CHARACTER SET utf8mb4
            """)

    logger.info("✅ All tables ready")


# ========================================
# SEED FIRST ADMIN
# ========================================

async def seed_first_admin():
    admin_id = os.getenv("ADMIN_ID", '92139604')
    if not admin_id:
        return
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT COUNT(*) FROM admins")
            (count,) = await cur.fetchone()
            if count == 0:
                await cur.execute(
                    "INSERT IGNORE INTO admins (user_id) VALUES (%s)",
                    (int(admin_id),)
                )
                logger.info(f"✅ First admin seeded: {admin_id}")


# ========================================
# USERS
# ========================================

async def upsert_user(user_id: int, first_name: str = None, source: str = None):
    """Insert new user or update last_seen. Source only saved on first visit."""
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT id FROM users WHERE id = %s", (user_id,))
            exists = await cur.fetchone()
            if exists is None:
                await cur.execute("""
                    INSERT INTO users (id, first_name, source)
                    VALUES (%s, %s, %s)
                """, (user_id, first_name, source))
            else:
                await cur.execute("""
                    UPDATE users SET first_name = %s, last_seen = CURRENT_TIMESTAMP
                    WHERE id = %s
                """, (first_name, user_id))


async def get_user_source(user_id: int) -> str | None:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT source FROM users WHERE id = %s", (user_id,))
            row = await cur.fetchone()
            return row[0] if row else None


async def get_user_count() -> int:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT COUNT(*) FROM users")
            (count,) = await cur.fetchone()
            return count


async def get_new_users_count(days: int) -> int:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""
                SELECT COUNT(*) FROM users
                WHERE created_at >= NOW() - INTERVAL %s DAY
            """, (days,))
            (count,) = await cur.fetchone()
            return count


# ========================================
# CHANNEL SUBSCRIBERS
# ========================================

async def is_subscribed(user_id: int) -> bool:
    """Check if user is a current channel subscriber (via DB — fast)."""
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT user_id FROM channel_subscribers WHERE user_id = %s",
                (user_id,)
            )
            return await cur.fetchone() is not None


async def add_channel_subscriber(user_id: int, first_name: str = None, source: str = None):
    """Add subscriber to DB and log the event."""
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""
                INSERT INTO channel_subscribers (user_id, first_name, source)
                VALUES (%s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    first_name = VALUES(first_name),
                    subscribed_at = CURRENT_TIMESTAMP
            """, (user_id, first_name, source))

            await cur.execute("""
                INSERT INTO subscription_events (user_id, event, source)
                VALUES (%s, 'subscribed', %s)
            """, (user_id, source))
    logger.info(f"✅ Subscriber added: {user_id} source={source}")


async def remove_channel_subscriber(user_id: int):
    """Remove subscriber from DB and log the event."""
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            # Get source before deleting
            await cur.execute(
                "SELECT source FROM channel_subscribers WHERE user_id = %s",
                (user_id,)
            )
            row = await cur.fetchone()
            source = row[0] if row else None

            await cur.execute(
                "DELETE FROM channel_subscribers WHERE user_id = %s",
                (user_id,)
            )
            await cur.execute("""
                INSERT INTO subscription_events (user_id, event, source)
                VALUES (%s, 'unsubscribed', %s)
            """, (user_id, source))
    logger.info(f"❌ Subscriber removed: {user_id}")


async def get_all_subscriber_ids() -> set:
    """Return all current subscriber user_ids (for sync diff)."""
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT user_id FROM channel_subscribers")
            rows = await cur.fetchall()
            return {row[0] for row in rows}


async def get_subscriber_count() -> int:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT COUNT(*) FROM channel_subscribers")
            (count,) = await cur.fetchone()
            return count


async def get_new_subscribers_count(days: int) -> int:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""
                SELECT COUNT(*) FROM subscription_events
                WHERE event = 'subscribed'
                AND created_at >= NOW() - INTERVAL %s DAY
            """, (days,))
            (count,) = await cur.fetchone()
            return count


async def get_unsubscribers_count(days: int) -> int:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""
                SELECT COUNT(*) FROM subscription_events
                WHERE event = 'unsubscribed'
                AND created_at >= NOW() - INTERVAL %s DAY
            """, (days,))
            (count,) = await cur.fetchone()
            return count


async def get_subscription_sources() -> list:
    """Per-campaign: bot visits + channel subs + conversion rate."""
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""
                SELECT
                    COALESCE(c.name, '🔗 Прямой переход') AS label,
                    COUNT(DISTINCT u.id)                   AS bot_visits,
                    COUNT(DISTINCT cs.user_id)             AS channel_subs
                FROM users u
                LEFT JOIN campaigns c  ON u.source = c.slug
                LEFT JOIN channel_subscribers cs ON cs.user_id = u.id
                GROUP BY u.source
                ORDER BY bot_visits DESC
            """)
            rows = await cur.fetchall()
            result = []
            for label, visits, subs in rows:
                conv = round(subs / visits * 100) if visits > 0 else 0
                result.append({"label": label, "visits": visits, "subs": subs, "conv": conv})
            return result


# ========================================
# INITIAL POPULATION (from reference bot)
# ========================================

async def populate_initial_members():
    """
    On first startup — fetch all existing channel members via API
    and save them to channel_subscribers table.
    Runs only when channel_subscribers table is empty.
    """
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT COUNT(*) FROM channel_subscribers")
            (count,) = await cur.fetchone()
            if count > 0:
                logger.info(f"ℹ️ channel_subscribers already has {count} rows — skipping population")
                return 0

    logger.info("🔄 Starting initial channel member population...")

    total_added = 0
    # Channels in Max always use NEGATIVE IDs — try negative first, then positive
    channel_ids = [-abs(CHANNEL_ID), CHANNEL_ID]

    async with aiohttp.ClientSession() as session:
        headers = {"Authorization": BOT_TOKEN}

        for channel_id in channel_ids:
            offset = 0
            limit = 100
            found = 0
            logger.info(f"  Trying channel_id={channel_id}...")

            while offset < 50000:
                url = f"https://platform-api.max.ru/chats/{channel_id}/members?offset={offset}&limit={limit}"
                try:
                    async with session.get(url, headers=headers) as resp:
                        if resp.status != 200:
                            body = await resp.text()
                            logger.warning(f"⚠️ API {resp.status} for channel_id={channel_id}: {body[:200]}")
                            break

                        data = await resp.json()
                        members = data.get("members", [])

                        if not members:
                            logger.info(f"  No more members at offset={offset}")
                            break

                        for member in members:
                            uid = member.get("user_id")
                            fname = member.get("first_name", "")
                            if uid:
                                await add_channel_subscriber(uid, fname, source=None)
                                total_added += 1
                                found += 1

                        logger.info(f"  Processed {len(members)} members (offset={offset}, added={total_added})")

                        if len(members) < limit:
                            break

                        offset += limit
                        import asyncio
                        await asyncio.sleep(0.3)

                except Exception as e:
                    logger.error(f"❌ Error at offset {offset}: {e}")
                    break

            if found > 0:
                logger.info(f"✅ Population done with channel_id={channel_id}: {total_added} added")
                return total_added

    logger.warning("⚠️ No members found — check CHANNEL_ID in .env and make sure bot is channel admin")
    return 0


# ========================================
# BACKGROUND SYNC (from reference bot)
# ========================================

async def sync_members_task():
    """
    Every 6 hours: diff channel API vs DB.
    Catches any missed subscribe/unsubscribe events.
    """
    import asyncio
    while True:
        try:
            await asyncio.sleep(6 * 60 * 60)
            logger.info("🔄 Starting periodic member sync...")

            api_members = set()
            channel_ids = [-abs(CHANNEL_ID), CHANNEL_ID]  # negative first for channels

            async with aiohttp.ClientSession() as session:
                headers = {"Authorization": BOT_TOKEN}

                for channel_id in channel_ids:
                    offset = 0
                    limit = 100

                    while offset < 50000:
                        url = f"https://platform-api.max.ru/chats/{channel_id}/members?offset={offset}&limit={limit}"
                        try:
                            async with session.get(url, headers=headers) as resp:
                                if resp.status != 200:
                                    break
                                data = await resp.json()
                                members = data.get("members", [])
                                if not members:
                                    break
                                for m in members:
                                    uid = m.get("user_id")
                                    if uid:
                                        api_members.add(uid)
                                if len(members) < limit:
                                    break
                                offset += limit
                                await asyncio.sleep(0.3)
                        except Exception as e:
                            logger.error(f"❌ Sync fetch error: {e}")
                            break

                    if api_members:
                        break

            db_members = await get_all_subscriber_ids()
            to_add    = api_members - db_members
            to_remove = db_members - api_members

            added = removed = 0
            for uid in to_add:
                await add_channel_subscriber(uid, source=None)
                added += 1
            for uid in to_remove:
                await remove_channel_subscriber(uid)
                removed += 1

            logger.info(f"✅ Sync done: +{added} added, -{removed} removed")

        except Exception as e:
            logger.error(f"❌ sync_members_task error: {e}", exc_info=True)


# ========================================
# ADMINS
# ========================================

async def is_admin(user_id: int) -> bool:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT user_id FROM admins WHERE user_id = %s", (user_id,)
            )
            return await cur.fetchone() is not None


# ========================================
# CAMPAIGNS
# ========================================

async def create_campaign(name: str, slug: str, created_by: int) -> int:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""
                INSERT INTO campaigns (name, slug, created_by)
                VALUES (%s, %s, %s)
            """, (name, slug, created_by))
            return cur.lastrowid


async def get_campaign_by_slug(slug: str) -> dict | None:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id, name, slug FROM campaigns WHERE slug = %s", (slug,)
            )
            row = await cur.fetchone()
            return {"id": row[0], "name": row[1], "slug": row[2]} if row else None


async def get_campaign_by_id(campaign_id: int) -> dict | None:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id, name, slug FROM campaigns WHERE id = %s", (campaign_id,)
            )
            row = await cur.fetchone()
            return {"id": row[0], "name": row[1], "slug": row[2]} if row else None


async def get_all_campaigns() -> list:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""
                SELECT
                    c.id, c.name, c.slug,
                    COUNT(DISTINCT u.id)       AS bot_visits,
                    COUNT(DISTINCT cs.user_id) AS channel_subs
                FROM campaigns c
                LEFT JOIN users u              ON u.source = c.slug
                LEFT JOIN channel_subscribers cs ON cs.user_id = u.id
                GROUP BY c.id
                ORDER BY c.created_at DESC
            """)
            rows = await cur.fetchall()
            return [
                {"id": r[0], "name": r[1], "slug": r[2], "visits": r[3], "subs": r[4]}
                for r in rows
            ]


async def rename_campaign(campaign_id: int, new_name: str):
    """Only name changes — slug stays fixed so links never break."""
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE campaigns SET name = %s WHERE id = %s",
                (new_name, campaign_id)
            )


async def delete_campaign(campaign_id: int):
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM campaigns WHERE id = %s", (campaign_id,)
            )


async def slug_exists(slug: str) -> bool:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id FROM campaigns WHERE slug = %s", (slug,)
            )
            return await cur.fetchone() is not None


# ========================================
# ADMIN FSM STATES
# ========================================

async def get_admin_state(user_id: int) -> tuple:
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT state, context FROM admin_states WHERE user_id = %s",
                (user_id,)
            )
            row = await cur.fetchone()
            if not row:
                return ("IDLE", {})
            state, ctx = row
            return (state, json.loads(ctx) if ctx else {})


async def set_admin_state(user_id: int, state: str, context: dict = None):
    ctx_json = json.dumps(context or {})
    async with db_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("""
                INSERT INTO admin_states (user_id, state, context)
                VALUES (%s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    state = VALUES(state),
                    context = VALUES(context),
                    updated_at = CURRENT_TIMESTAMP
            """, (user_id, state, ctx_json))


async def clear_admin_state(user_id: int):
    await set_admin_state(user_id, "IDLE", {})