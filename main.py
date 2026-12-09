import os
import sqlite3
import random
import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from html import escape

from aiogram import Bot, Dispatcher, Router, F
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, ChatMemberUpdated, FSInputFile, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from aiogram.enums import ChatMemberStatus, ParseMode
from aiogram.types import WebAppInfo
from aiohttp import web
import hmac, hashlib, json, time, urllib.parse, re

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# =========================
# НАСТРОЙКИ
# =========================
BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]
ADMIN_ID = int(os.environ["ADMIN_ID"])  # Старый администратор (твинк) сохраняется
OWNER_ID = int(os.getenv("OWNER_ID", str(ADMIN_ID)))  # Добавь ID основного аккаунта в Secrets
DISCUSSION_GROUP_ID = os.getenv("DISCUSSION_GROUP_ID")
GAME_CHAT_ID = None  # ID привязанной группы обсуждений, определяется при запуске
LEGACY_DB_NAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gift_chance.db")
if os.getenv("DB_PATH"):
    DB_NAME = os.environ["DB_PATH"]
elif os.path.isdir("/data"):
    DB_NAME = "/data/gift_chance.db"
else:
    DB_NAME = LEGACY_DB_NAME


def migrate_database_to_persistent_storage():
    """Copy the bundled legacy SQLite database once, without overwriting existing volume data."""
    if DB_NAME == LEGACY_DB_NAME or os.path.exists(DB_NAME):
        return
    os.makedirs(os.path.dirname(DB_NAME) or ".", exist_ok=True)
    if os.path.isfile(LEGACY_DB_NAME):
        with sqlite3.connect(LEGACY_DB_NAME, timeout=30) as source:
            with sqlite3.connect(DB_NAME, timeout=30) as destination:
                source.backup(destination)
        logger.info("SQLite database copied to persistent storage: %s", DB_NAME)
    else:
        logger.warning("No legacy SQLite database found at %s; a new database will be initialized", LEGACY_DB_NAME)


bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)

# =========================
# ПОДАРКИ
# Названия обновляются в базе при запуске, но настроенные веса сохраняются.
# =========================
GIFTS = [
    ("teddy", "🧸 Мишка", 80, False),
    ("heart", "❤️ Сердце", 80, False),
    ("rose", "🌹 Роза", 30, False),
    ("mystery", "🎁 Подарок", 30, False),
    ("cake", "🎂 Торт", 10, False),
    ("bottle", "🍾 Шампанское", 10, False),
    ("bouquet", "💐 Букет", 10, False),
    ("rocket", "🚀 Ракета", 10, False),
    ("ring", "💍 Кольцо", 2, True),
    ("diamond", "💎 Алмаз", 2, True),
    ("cup", "🏆 Кубок", 2, True),
    ("nft", "✨ NFT", 1, True),
]

GIFT_PROBABILITY = 0.20
MYSTERY_WIN_PROBABILITY = 0.01
BOOST_COMMON_PERCENT = 0.01
BOOST_RARE_PERCENT = 0.02
BOOST_NFT_PERCENT = 0.10
BOOST_HOURS = 48
LEGACY_BONUS_REFERENCE_PERCENT = 0.5
TEST_TICKET_ADMIN_ID = 8573534374

# =========================
# БАЗА ДАННЫХ
# =========================
def connect_db():
    return sqlite3.connect(DB_NAME, timeout=30)


def init_db():
    with connect_db() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                tickets INTEGER NOT NULL DEFAULT 0
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS invite_links (
                inviter_id INTEGER PRIMARY KEY,
                link TEXT UNIQUE NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS referrals (
                referred_id INTEGER PRIMARY KEY,
                inviter_id INTEGER NOT NULL,
                joined_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS gifts (
                gift_key TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                weight REAL NOT NULL,
                rare INTEGER NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS wins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                gift_key TEXT NOT NULL,
                gift_name TEXT NOT NULL,
                won_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Журнал действий и дополнительные администраторы; старые таблицы не меняются.
        db.execute("""
            CREATE TABLE IF NOT EXISTS activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor_id INTEGER,
                target_id INTEGER,
                action TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS bot_admins (
                user_id INTEGER PRIMARY KEY,
                granted_by INTEGER NOT NULL,
                granted_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS bot_moderators (
                user_id INTEGER PRIMARY KEY,
                granted_by INTEGER NOT NULL,
                granted_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS user_cases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                author_id INTEGER NOT NULL,
                author_username TEXT,
                target_id INTEGER,
                target_username TEXT,
                summary TEXT NOT NULL,
                evidence TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'new',
                created_at TEXT NOT NULL,
                reviewed_by INTEGER,
                review_note TEXT
            )
        """)
        # Анти-мультиаккаунт: отметки риска и ограничения сохраняются между перезапусками.
        db.execute("""
            CREATE TABLE IF NOT EXISTS security_profiles (
                user_id INTEGER PRIMARY KEY,
                risk_score INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'clear',
                reason TEXT,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_by INTEGER
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS security_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                points INTEGER NOT NULL DEFAULT 0,
                details TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Добавляем отсутствующие подарки и исправляем только их названия.
        # Вес каждого подарка и накопленные данные пользователей сохраняются.
        for key, name, weight, rare in GIFTS:
            db.execute("""
                INSERT OR IGNORE INTO gifts (gift_key, name, weight, rare)
                VALUES (?, ?, ?, ?)
            """, (key, name, weight, int(rare)))
            db.execute("UPDATE gifts SET name = ? WHERE gift_key = ?",
                       (name, key))

        db.execute("""
            INSERT OR IGNORE INTO settings (key, value)
            VALUES ('bonus_percent', '0.5')
        """)
        db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('gift_drops_enabled', '1')")
        # Применяем обновлённые базовые веса /gift один раз; дальше их можно менять через /setweight.
        defaults_applied = db.execute(
            "SELECT value FROM settings WHERE key = 'gift_weights_v3_applied'"
        ).fetchone()
        if not defaults_applied:
            for key, name, weight, rare in GIFTS:
                db.execute("UPDATE gifts SET weight = ? WHERE gift_key = ?", (weight, key))
            db.execute(
                "INSERT INTO settings (key, value) VALUES ('gift_weights_v3_applied', '1')"
            )
        # Таблицы нового обновления. Старые данные и таблицы не удаляются.
        db.executescript("""
            CREATE TABLE IF NOT EXISTS bot_events (event_key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS user_bonus_periods (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, source TEXT NOT NULL, gift_chance REAL NOT NULL DEFAULT 0, chat_chance REAL NOT NULL DEFAULT 0, starts_at TEXT NOT NULL, ends_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS seasons (id INTEGER PRIMARY KEY AUTOINCREMENT, starts_at TEXT NOT NULL, ends_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active');
            CREATE TABLE IF NOT EXISTS season_scores (season_id INTEGER NOT NULL, user_id INTEGER NOT NULL, score INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(season_id,user_id));
            CREATE TABLE IF NOT EXISTS season_rewards (season_id INTEGER NOT NULL, place INTEGER NOT NULL, user_id INTEGER, gift_name TEXT, status TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY(season_id,place));
            CREATE TABLE IF NOT EXISTS daily_quest_progress (user_id INTEGER NOT NULL, day TEXT NOT NULL, quest_key TEXT NOT NULL, progress INTEGER NOT NULL DEFAULT 0, claimed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id,day,quest_key));
            CREATE TABLE IF NOT EXISTS user_streaks (user_id INTEGER PRIMARY KEY, last_day TEXT, streak INTEGER NOT NULL DEFAULT 0, best_streak INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS streak_rewards (user_id INTEGER NOT NULL, milestone INTEGER NOT NULL, rewarded_at TEXT NOT NULL, PRIMARY KEY(user_id,milestone));
            CREATE TABLE IF NOT EXISTS mystery_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, day TEXT NOT NULL, source TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS mystery_wins (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, gift_key TEXT NOT NULL, gift_name TEXT NOT NULL, won_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tiktok_videos (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL UNIQUE, added_by INTEGER NOT NULL, added_at TEXT DEFAULT CURRENT_TIMESTAMP, active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS tiktok_likes (user_id INTEGER NOT NULL, video_id INTEGER NOT NULL, liked_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(user_id, video_id));
            CREATE TABLE IF NOT EXISTS tiktok_sessions (chat_id INTEGER PRIMARY KEY, video_id INTEGER NOT NULL, message_id INTEGER NOT NULL, opened_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS tiktok_votes (chat_id INTEGER NOT NULL, video_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY(chat_id, video_id, user_id));
            CREATE TABLE IF NOT EXISTS chat_activity (
                chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, username TEXT,
                day_key TEXT NOT NULL, day_count INTEGER NOT NULL DEFAULT 0,
                week_key TEXT NOT NULL, week_count INTEGER NOT NULL DEFAULT 0,
                month_key TEXT NOT NULL, month_count INTEGER NOT NULL DEFAULT 0,
                all_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(chat_id,user_id)
            );
            CREATE TABLE IF NOT EXISTS chat_invite_links (
                chat_id INTEGER NOT NULL, inviter_id INTEGER NOT NULL, link TEXT NOT NULL UNIQUE,
                PRIMARY KEY(chat_id,inviter_id)
            );
            CREATE TABLE IF NOT EXISTS chat_invites (
                id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL,
                inviter_id INTEGER NOT NULL, invited_id INTEGER NOT NULL,
                joined_at TEXT NOT NULL, UNIQUE(chat_id,invited_id)
            );
        """)
        db.execute("CREATE INDEX IF NOT EXISTS chat_activity_day ON chat_activity(chat_id,day_key,day_count)")
        db.execute("CREATE INDEX IF NOT EXISTS chat_activity_week ON chat_activity(chat_id,week_key,week_count)")
        db.execute("CREATE INDEX IF NOT EXISTS chat_activity_month ON chat_activity(chat_id,month_key,month_count)")


        db.execute("CREATE TABLE IF NOT EXISTS upgrader_inventory (user_id INTEGER NOT NULL, gift_key TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id, gift_key))")
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, source_key TEXT NOT NULL, target_key TEXT NOT NULL, chance REAL NOT NULL, won INTEGER NOT NULL, created_at TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_claims (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, gift_key TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO upgrader_settings(key,value) VALUES('enabled','1')")
        db.execute("INSERT OR IGNORE INTO upgrader_settings(key,value) VALUES('losses_only','0')")
        db.execute("""CREATE TABLE IF NOT EXISTS roulette_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            won INTEGER NOT NULL DEFAULT 0,
            gift_key TEXT,
            gift_name TEXT,
            created_at TEXT NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS roulette_attempts_user_recent ON roulette_attempts(user_id, id DESC)")

def register_user(user_id, username):
    with connect_db() as db:
        db.execute("""
            INSERT INTO users (user_id, username)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET username = excluded.username
        """, (user_id, username))


def get_referral_count(user_id):
    with connect_db() as db:
        return db.execute(
            "SELECT COUNT(*) FROM referrals WHERE inviter_id = ?", (user_id,)
        ).fetchone()[0]


def parse_referral_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def utc_timestamp_string(value=None):
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def credit_referral(db, referred_id, inviter_id, credited_at=None):
    if referred_id == inviter_id:
        return None
    cursor = db.execute("""
        INSERT OR IGNORE INTO referrals (referred_id, inviter_id, joined_at)
        VALUES (?, ?, ?)
    """, (referred_id, inviter_id, utc_timestamp_string(credited_at)))
    if cursor.rowcount == 0:
        return None
    db.execute("""
        INSERT OR IGNORE INTO users (user_id, tickets)
        VALUES (?, 0)
    """, (inviter_id,))
    event = db.execute("SELECT value FROM bot_events WHERE event_key='x2_tickets_end'").fetchone()
    multiplier = 2 if event and (parse_referral_timestamp(event[0]) or datetime.min.replace(tzinfo=timezone.utc)) > datetime.now(timezone.utc) else 1
    db.execute("UPDATE users SET tickets = tickets + ? WHERE user_id = ?", (multiplier, inviter_id))
    season = active_season(db)
    if season:
        db.execute("INSERT INTO season_scores(season_id,user_id,score) VALUES(?,?,1) ON CONFLICT(season_id,user_id) DO UPDATE SET score=score+1", (season[0], inviter_id))
    return db.execute(
        "SELECT COUNT(*) FROM referrals WHERE inviter_id = ?", (inviter_id,)
    ).fetchone()[0]


def get_active_referral_count(user_id, now=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    cutoff = now - timedelta(hours=BOOST_HOURS)
    with connect_db() as db:
        rows = db.execute(
            "SELECT joined_at FROM referrals WHERE inviter_id = ?", (user_id,)
        ).fetchall()
    active = 0
    for (raw_timestamp,) in rows:
        credited_at = parse_referral_timestamp(raw_timestamp)
        if credited_at is not None and cutoff < credited_at <= now:
            active += 1
    return active


def get_ticket_count(user_id):
    with connect_db() as db:
        row = db.execute("SELECT tickets FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return row[0] if row else 0


def get_bonus_percent():
    with connect_db() as db:
        row = db.execute("SELECT value FROM settings WHERE key = 'bonus_percent'").fetchone()
    return float(row[0]) if row else LEGACY_BONUS_REFERENCE_PERCENT


def get_bonus_multiplier():
    # Legacy database values remain for compatibility; percentage bonuses are disabled.
    return 1.0


def get_gift_boost_percent(gift_key, is_rare, active_referrals, bonus_multiplier=1.0):
    if gift_key == "nft":
        rate = BOOST_NFT_PERCENT
    elif is_rare:
        rate = BOOST_RARE_PERCENT
    else:
        rate = BOOST_COMMON_PERCENT
    # Referrals grant tickets only; they no longer improve gift odds.
    return 0.0


def gifts_enabled():
    with connect_db() as db:
        row = db.execute("SELECT value FROM settings WHERE key = 'gift_drops_enabled'").fetchone()
    return row is None or row[0] == '1'


def set_gifts_enabled(enabled, actor_id=None):
    with connect_db() as db:
        db.execute("INSERT INTO settings (key, value) VALUES ('gift_drops_enabled', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                   ('1' if enabled else '0',))
    log_action('Выпадение подарков включено' if enabled else 'Выпадение подарков отключено', actor_id=actor_id)


def should_award_gift(random_value):
    return random_value < GIFT_PROBABILITY and gifts_enabled()


def should_award_mystery(random_value):
    return random_value < MYSTERY_WIN_PROBABILITY and gifts_enabled()


def normalize_gift_weights(gifts):
    weights = [item[2] for item in gifts]
    if not weights or any(not math.isfinite(weight) or weight <= 0 for weight in weights):
        return []
    total_weight = math.fsum(weights)
    if not math.isfinite(total_weight) or total_weight <= 0:
        return []
    return [weight / total_weight for weight in weights]


def try_consume_ticket(user_id):
    with connect_db() as db:
        cursor = db.execute("""
            UPDATE users SET tickets = tickets - 1
            WHERE user_id = ? AND tickets > 0
        """, (user_id,))
    return cursor.rowcount == 1


def get_current_gift_weights(user_id, now=None):
    total_referrals = get_referral_count(user_id)
    active_referrals = get_active_referral_count(user_id, now=now)
    bonus_multiplier = get_bonus_multiplier()
    with connect_db() as db:
        rows = db.execute("""
            SELECT gift_key, name, weight, rare FROM gifts ORDER BY rowid
        """).fetchall()
    result = []
    for key, name, base_weight, rare in rows:
        base_weight = float(base_weight)
        if not math.isfinite(base_weight) or base_weight <= 0:
            logger.warning("Ignoring gift %s with non-positive weight", key)
            continue
        boost_percent = get_gift_boost_percent(key, bool(rare), active_referrals, bonus_multiplier)
        adjusted_weight = base_weight * (1 + boost_percent / 100)
        result.append((key, name, adjusted_weight, bool(rare), boost_percent))
    return total_referrals, active_referrals, result


def log_action(action, actor_id=None, target_id=None):
    try:
        with connect_db() as db:
            db.execute(
                "INSERT INTO activity_logs (actor_id, target_id, action) VALUES (?, ?, ?)",
                (actor_id, target_id, action[:500]),
            )
    except Exception:
        logger.exception("Не удалось записать действие в журнал")


def is_owner(user_id):
    return OWNER_ID != 0 and user_id == OWNER_ID


def is_admin(user_id):
    if is_owner(user_id) or (ADMIN_ID != 0 and user_id == ADMIN_ID):
        return True
    with connect_db() as db:
        return db.execute("SELECT 1 FROM bot_admins WHERE user_id = ?", (user_id,)).fetchone() is not None


def is_moderator(user_id):
    if is_admin(user_id):
        return True
    with connect_db() as db:
        return db.execute("SELECT 1 FROM bot_moderators WHERE user_id = ?", (user_id,)).fetchone() is not None


def format_gift_win_announcement(user, gift_name, is_rare):
    display_name = escape(user.full_name)
    if user.username:
        username_text = escape(user.username)
        username_href = escape(user.username, quote=True)
        player = f'{display_name} (<a href="https://t.me/{username_href}">@{username_text}</a>)'
    else:
        player = f'<a href="tg://user?id={int(user.id)}">{display_name}</a>'
    rarity = "Редкий подарок" if is_rare else "Обычный подарок"
    return (
        "🎉 <b>Новый выигрыш!</b>\n"
        f"👤 Участник: {player}\n"
        f"🎁 Подарок: {escape(gift_name)}\n"
        f"💎 Редкость: {rarity}"
    )


async def resolve_discussion_group_chat_id():
    try:
        channel = await bot.get_chat(CHANNEL_ID)
    except Exception:
        logger.warning("Не удалось проверить привязанный чат обсуждений; публикация пропущена.")
        return None
    linked_chat_id = channel.linked_chat_id
    if linked_chat_id is not None:
        if linked_chat_id == channel.id:
            logger.warning("Отказ от публикации выигрыша в основном канале.")
            return None
        return linked_chat_id
    if DISCUSSION_GROUP_ID:
        try:
            configured_chat_id = int(DISCUSSION_GROUP_ID.strip())
        except ValueError:
            logger.warning("DISCUSSION_GROUP_ID должен содержать числовой ID чата.")
            return None
        if configured_chat_id == channel.id:
            logger.warning("Отказ от публикации выигрыша в основном канале.")
            return None
        return configured_chat_id
    logger.warning("Чат обсуждений не найден. При необходимости укажите DISCUSSION_GROUP_ID в Secrets.")
    return None


async def publish_gift_win_announcement(user, gift_name, is_rare):
    discussion_chat_id = await resolve_discussion_group_chat_id()
    if discussion_chat_id is None:
        return
    announcement = format_gift_win_announcement(user, gift_name, is_rare)
    try:
        sent_message = await bot.send_message(
            chat_id=discussion_chat_id, text=announcement, parse_mode=ParseMode.HTML
        )
    except Exception:
        logger.warning("Не удалось опубликовать выигрыш в чате обсуждений.")
        return
    try:
        await bot.pin_chat_message(chat_id=discussion_chat_id, message_id=sent_message.message_id)
    except Exception:
        logger.warning("Не удалось закрепить сообщение о выигрыше в чате обсуждений.")


# =========================
# ЖАЛОБЫ И ОБЖАЛОВАНИЯ
# =========================
class CaseForm(StatesGroup):
    kind = State()
    target = State()
    summary = State()
    evidence = State()

CASE_TYPES = {
    "1": ("player", "Жалоба на участника"),
    "2": ("moderator", "Жалоба на модератора"),
    "3": ("appeal", "Обжалование наказания"),
}
CASE_LABELS = {value[0]: value[1] for value in CASE_TYPES.values()}


def case_user_label(user_id, username):
    username = (username or "").lstrip("@")
    if username:
        return f'<a href="https://t.me/{escape(username, quote=True)}">@{escape(username)}</a> (ID: <code>{user_id}</code>)'
    return f'<a href="tg://user?id={user_id}">ID: {user_id}</a>'


def resolve_case_target(raw):
    """Resolve a numeric ID or a username already known to the bot; never guess unknown IDs."""
    value = (raw or "").strip()
    if value.lower() in {"не знаю", "неизвестно", "нет"}:
        return None, None
    if value.startswith("@"):
        username = value[1:].strip().lower()
        if not username:
            return None, None
        with connect_db() as db:
            row = db.execute("SELECT user_id, username FROM users WHERE lower(username)=? LIMIT 1", (username,)).fetchone()
        if row:
            return row[0], row[1]
        return None, value.lstrip("@")
    if value.isdigit():
        uid = int(value)
        with connect_db() as db:
            row = db.execute("SELECT username FROM users WHERE user_id=?", (uid,)).fetchone()
        return uid, (row[0] if row else None)
    return None, value.lstrip("@") if value else None


async def notify_case_admins(text):
    recipients = {uid for uid in (ADMIN_ID, OWNER_ID) if uid}
    try:
        with connect_db() as db:
            recipients.update(row[0] for row in db.execute("SELECT user_id FROM bot_admins"))
    except Exception:
        logger.exception("Не удалось получить администраторов для уведомления по обращению")
    success = 0
    for uid in recipients:
        try:
            await bot.send_message(uid, text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
            success += 1
        except Exception:
            logger.warning("Не удалось отправить обращение администратору %s; возможно, бот не запускали в личке", uid)
    return success


async def notify_case_moderators(text):
    recipients = {uid for uid in (ADMIN_ID, OWNER_ID) if uid}
    try:
        with connect_db() as db:
            recipients.update(row[0] for row in db.execute("SELECT user_id FROM bot_admins"))
            recipients.update(row[0] for row in db.execute("SELECT user_id FROM bot_moderators"))
    except Exception:
        logger.exception("Не удалось получить модераторов для уведомления по жалобе")
    for uid in recipients:
        try:
            await bot.send_message(uid, text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        except Exception:
            logger.warning("Не удалось отправить жалобу модератору/администратору %s", uid)


@router.message(Command("case"))
@router.message(Command("report"))
@router.message(Command("appeal"))
@router.message(Command("жалоба"))
@router.message(Command("обжалование"))
async def case_start(message: Message, state: FSMContext):
    if not message.from_user or message.chat.type != "private":
        await message.answer("🔒 Для конфиденциальности открой личные сообщения с ботом и отправь /report.")
        return
    await state.clear()
    await state.set_state(CaseForm.kind)
    await message.answer(
        "📨 <b>Центр обращений</b>\n\n"
        "Выбери тип обращения, отправив цифру:\n"
        "1 — Жалоба на участника\n"
        "2 — Жалоба на модератора\n"
        "3 — Обжалование наказания\n\n"
        "Далее бот попросит указать участника, описать ситуацию и приложить доказательства.\n"
        "Отменить заполнение: /cancel", parse_mode=ParseMode.HTML)


@router.message(Command("cancel"))
async def case_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Заявление отменено. Чтобы начать заново, отправь /report.")


@router.message(CaseForm.kind, F.text)
async def case_kind(message: Message, state: FSMContext):
    choice = (message.text or "").strip()
    if choice not in CASE_TYPES:
        await message.answer("Отправь 1, 2 или 3. Для отмены — /cancel.")
        return
    kind, label = CASE_TYPES[choice]
    await state.update_data(kind=kind, label=label)
    await state.set_state(CaseForm.target)
    if kind == "player":
        prompt = "Укажи @username или Telegram ID участника, на которого жалуешься:"
    elif kind == "moderator":
        prompt = "Укажи @username или Telegram ID модератора:"
    else:
        prompt = "Укажи @username или Telegram ID того, кто выдал наказание. Если неизвестно, напиши «не знаю»:"
    await message.answer(prompt + "\n\nОтмена: /cancel")


@router.message(CaseForm.target, F.text)
async def case_target(message: Message, state: FSMContext):
    target = (message.text or "").strip()
    if len(target) < 2 or len(target) > 100:
        await message.answer("Укажи @username, Telegram ID или «не знаю». Для отмены — /cancel.")
        return
    target_id, target_username = resolve_case_target(target)
    await state.update_data(target=target, target_id=target_id, target_username=target_username)
    await state.set_state(CaseForm.summary)
    await message.answer("Опиши суть обращения: что произошло, когда и при каких обстоятельствах?\n\nОтмена: /cancel")


@router.message(CaseForm.summary, F.text)
async def case_summary(message: Message, state: FSMContext):
    summary = (message.text or "").strip()
    if len(summary) < 5 or len(summary) > 3000:
        await message.answer("Опиши ситуацию подробнее (от 5 до 3000 символов). Для отмены — /cancel.")
        return
    await state.update_data(summary=summary)
    await state.set_state(CaseForm.evidence)
    await message.answer("Пришли доказательства: текст, ссылку, фото или видео. Если доказательств нет, напиши «нет».\n\nОтмена: /cancel")


@router.message(CaseForm.evidence)
async def case_evidence(message: Message, state: FSMContext):
    data = await state.get_data()
    evidence = (message.text or message.caption or "Медиафайл приложен").strip()
    if message.photo:
        evidence = "Фото приложено" + (" — " + (message.caption or "") if message.caption else "")
    elif message.video:
        evidence = "Видео приложено" + (" — " + (message.caption or "") if message.caption else "")
    elif message.document:
        evidence = "Документ приложен" + (" — " + (message.caption or "") if message.caption else "")
    elif not (message.text or message.caption):
        await message.answer("Пришли текст, ссылку, фото или видео. Если доказательств нет, напиши «нет».")
        return
    evidence = evidence[:3000]
    user = message.from_user
    created = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    try:
        with connect_db() as db:
            cur = db.execute(
                "INSERT INTO user_cases (kind, author_id, author_username, target_id, target_username, summary, evidence, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (data["kind"], user.id, user.username, data.get("target_id"), data.get("target_username") or data.get("target"), data["summary"], evidence, created),
            )
            case_id = cur.lastrowid
    except Exception:
        logger.exception("Не удалось сохранить обращение")
        await message.answer("⚠️ Не удалось сохранить обращение из-за технической ошибки. Попробуй позже или сообщи администрации.")
        await state.clear()
        return

    await state.clear()
    await message.answer(f"✅ Обращение №{case_id} принято и сохранено. Его можно проверить у администрации.")
    author = case_user_label(user.id, user.username)
    target_id = data.get("target_id")
    target_username = data.get("target_username") or data.get("target")
    target_label = case_user_label(target_id, target_username) if target_id else escape("@" + target_username.lstrip("@") if target_username and target_username.lower() not in {"не знаю", "неизвестно", "нет"} else "Не указан")
    text = (
        f"📩 <b>Новое обращение №{case_id}</b>\n"
        f"Тип: {escape(data['label'])}\n"
        f"Автор: {author}\n"
        f"Вторая сторона: {target_label}\n"
        f"Суть: {escape(data['summary'])}\n"
        f"Доказательства: {escape(evidence)}\n"
        f"Время подачи: {escape(created)}\n\n"
        f"Открыть: <code>/case_view {case_id}</code>\n"
        f"Решить: <code>/case_resolve {case_id} комментарий</code>\n"
        f"Отклонить: <code>/case_reject {case_id} причина</code>"
    )
    if data["kind"] == "player":
        await notify_case_moderators(text)
    else:
        await notify_case_admins(text)


@router.message(Command("cases"))
async def cases_list(message: Message):
    if not message.from_user or not (is_admin(message.from_user.id) or is_moderator(message.from_user.id)):
        await message.answer("⛔ Нет доступа к обращениям.")
        return
    with connect_db() as db:
        if is_admin(message.from_user.id):
            rows = db.execute("SELECT id, kind, author_id, author_username, status, created_at FROM user_cases ORDER BY id DESC LIMIT 30").fetchall()
        else:
            rows = db.execute("SELECT id, kind, author_id, author_username, status, created_at FROM user_cases WHERE kind='player' ORDER BY id DESC LIMIT 30").fetchall()
    if not rows:
        await message.answer("📭 Обращений пока нет.")
        return
    lines = ["📂 <b>Обращения</b> (последние 30):"]
    for cid, kind, author_id, author_username, status, created in rows:
        lines.append(f"№{cid} — {escape(CASE_LABELS.get(kind, kind))} — {case_user_label(author_id, author_username)} — {escape(status)} — {escape(created)}")
    lines.append("\nОткрыть обращение: <code>/case_view ID</code>")
    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML, disable_web_page_preview=True)


@router.message(Command("case_view"))
async def case_view(message: Message):
    if not message.from_user or not (is_admin(message.from_user.id) or is_moderator(message.from_user.id)):
        await message.answer("⛔ Нет доступа к обращениям.")
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer("Формат: /case_view ID")
        return
    with connect_db() as db:
        row = db.execute("SELECT id, kind, author_id, author_username, target_id, target_username, summary, evidence, status, created_at, reviewed_by, review_note FROM user_cases WHERE id=?", (int(parts[1]),)).fetchone()
    if not row:
        await message.answer("Обращение не найдено.")
        return
    cid, kind, aid, aun, tid, tun, summary, evidence, status, created, reviewed_by, note = row
    if kind != "player" and not is_admin(message.from_user.id):
        await message.answer("🔒 Жалобы на модераторов и обжалования доступны только администраторам.")
        return
    target_label = case_user_label(tid, tun) if tid else escape("@" + tun.lstrip("@") if tun and tun.lower() not in {"не знаю", "неизвестно", "нет"} else "Не указан")
    text = (
        f"📄 <b>Обращение №{cid}</b>\nТип: {escape(CASE_LABELS.get(kind, kind))}\n"
        f"Автор: {case_user_label(aid, aun)}\nВторая сторона: {target_label}\n"
        f"Суть: {escape(summary)}\nДоказательства: {escape(evidence)}\n"
        f"Время подачи: {escape(created)}\nСтатус: {escape(status)}\n"
        f"Рассмотрел: {reviewed_by if reviewed_by else '—'}\nКомментарий: {escape(note or '—')}"
    )
    if is_admin(message.from_user.id):
        text += f"\n\n<code>/case_resolve {cid} комментарий</code>\n<code>/case_reject {cid} причина</code>"
    await message.answer(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


async def resolve_case(message: Message, accepted: bool):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Только администраторы могут закрывать обращения.")
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Укажи ID обращения и комментарий. Например: /case_resolve 12 Проверено")
        return
    bits = parts[1].split(maxsplit=1)
    if not bits[0].isdigit() or len(bits) < 2:
        await message.answer("Формат: /case_resolve ID комментарий или /case_reject ID причина")
        return
    cid, note = int(bits[0]), bits[1]
    status = "resolved" if accepted else "rejected"
    with connect_db() as db:
        row = db.execute("SELECT author_id FROM user_cases WHERE id=?", (cid,)).fetchone()
        if not row:
            await message.answer("Обращение не найдено.")
            return
        db.execute("UPDATE user_cases SET status=?, reviewed_by=?, review_note=? WHERE id=?", (status, message.from_user.id, note[:2000], cid))
    try:
        await bot.send_message(row[0], f"📨 По обращению №{cid} обновлён статус: {'рассмотрено' if accepted else 'отклонено'}.\nКомментарий администрации: {note[:2000]}")
    except Exception:
        logger.warning("Не удалось отправить автору уведомление по обращению №%s", cid)
    await message.answer(f"✅ Обращение №{cid} {'рассмотрено' if accepted else 'отклонено'}. Статус сохранён.")


@router.message(Command("case_resolve"))
async def case_resolve(message: Message):
    await resolve_case(message, True)


@router.message(Command("case_reject"))
async def case_reject(message: Message):
    await resolve_case(message, False)

START_TEXT = """🎁 <b>GIFT CHANCE BOT</b>

Добро пожаловать! Здесь можно получать билеты, участвовать в розыгрышах и выигрывать подарки.

🎟️ <b>Как получить билеты?</b>
Приглашай новых участников по своей ссылке /invite. За каждого нового участника начисляется билет. Во время X2 — два билета.

🎡 <b>Рулетка</b>
Одна прокрутка стоит один билет. Шанс получить подарок — 20%, шанс остаться без подарка — 80%.

🎁 <b>Mystery Box</b>
Одна бесплатная попытка каждый день. Шанс получить подарок — 1%.

🔥 <b>Стрики</b>
Сохраняй серию активности и следи за своим рекордом командой /streak.

👤 <b>Профиль и история</b>
/profile — твой профиль и статистика
/stats — билеты и приглашения
/invite — личная ссылка для друзей
/gifts — список подарков и их веса

📢 Выигрыши публикуются в привязанном чате обсуждений. Настоящие Telegram-подарки выдаются владельцем вручную.

Удачи! 🍀"""


@router.message(CommandStart())
async def start_command(message: Message):
    user = message.from_user
    register_user(user.id, user.username)
    if await security_block_notice(message):
        return
    rows = []
    base_url = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
    roulette_url = os.getenv("ROULETTE_WEBAPP_URL", "").strip() or (base_url + "/roulette" if base_url.startswith("https://") else "")
    if roulette_url.startswith("https://"):
        rows.append([InlineKeyboardButton(text="🎡 Открыть рулетку", web_app=WebAppInfo(url=roulette_url))])
    rows.append([InlineKeyboardButton(text="ℹ️ Возможности бота", callback_data="upcoming_update")])
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
    await message.answer(START_TEXT, parse_mode=ParseMode.HTML, disable_web_page_preview=True, reply_markup=keyboard)


# =========================
# ЛИЧНАЯ ССЫЛКА
# =========================
@router.message(Command("invite"))
async def invite_command(message: Message):
    user = message.from_user
    register_user(user.id, user.username)
    if await security_block_notice(message):
        return
    with connect_db() as db:
        row = db.execute("SELECT link FROM invite_links WHERE inviter_id = ?", (user.id,)).fetchone()
    if row:
        invite_url = row[0]
    else:
        try:
            invite = await bot.create_chat_invite_link(chat_id=CHANNEL_ID, name=f"ref-{user.id}")
        except Exception:
            await message.answer(
                "⚠️ <b>Не удалось создать ссылку.</b>\n\n"
                "Проверь, что бот назначен администратором канала и у него есть право приглашать пользователей.",
                parse_mode=ParseMode.HTML,
            )
            return
        invite_url = invite.invite_link
        with connect_db() as db:
            db.execute("INSERT OR REPLACE INTO invite_links (inviter_id, link) VALUES (?, ?)",
                       (user.id, invite_url))
    await message.answer(
        "🔗 <b>Твоя личная ссылка для приглашения:</b>\n\n"
        f"{escape(invite_url)}\n\n"
        "Отправь её другу. Когда новый участник вступит в канал по этой ссылке, ты получишь один билет для попытки в /gift.\n\n"
        "Важно: засчитываются только новые участники, а пригласить самого себя нельзя.",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


# =========================
# АНТИ-МУЛЬТИАККАУНТ / АНТИ-НАКРУТКА
# =========================
def security_profile(user_id):
    with connect_db() as db:
        row = db.execute("SELECT risk_score, status, reason, updated_at FROM security_profiles WHERE user_id=?", (user_id,)).fetchone()
    return row or (0, "clear", None, None)


def security_event(user_id, event_type, points, details):
    """Добавляет сигнал риска. Баллы — повод проверить, а не доказательство мультиаккаунта."""
    with connect_db() as db:
        db.execute("INSERT INTO security_events(user_id,event_type,points,details) VALUES(?,?,?,?)",
                   (user_id, event_type, points, str(details)[:500]))
        db.execute("""INSERT INTO security_profiles(user_id,risk_score,status,reason,updated_at)
                      VALUES(?,?, 'review', ?, CURRENT_TIMESTAMP)
                      ON CONFLICT(user_id) DO UPDATE SET
                      risk_score=MIN(100, security_profiles.risk_score + excluded.risk_score),
                      status=CASE WHEN security_profiles.status='blocked' THEN 'blocked' ELSE 'review' END,
                      reason=excluded.reason, updated_at=CURRENT_TIMESTAMP""",
                   (user_id, points, str(details)[:500]))
    log_action(f"Анти-мультиаккаунт: {event_type} (+{points}); {details}", target_id=user_id)


def security_blocked(user_id):
    return security_profile(user_id)[1] == "blocked"


async def security_block_notice(message):
    if security_blocked(message.from_user.id):
        await message.answer("⛔ Доступ к функциям бота временно ограничен администрацией. Если это ошибка, свяжись с поддержкой канала.")
        return True
    return False


# =========================
# ОТСЛЕЖИВАНИЕ ПРИГЛАШЕНИЙ
# =========================
def is_active_member(member):
    status = member.status
    if status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR):
        return True
    if status == ChatMemberStatus.RESTRICTED:
        return bool(getattr(member, "is_member", False))
    return False


def is_target_channel(chat):
    if CHANNEL_ID.startswith("@"):
        return chat.username == CHANNEL_ID[1:]
    return str(chat.id) == CHANNEL_ID


@router.chat_member()
async def track_member_join(event: ChatMemberUpdated):
    """Единая точка обработки вступлений: Telegram передаёт chat_member только одному обработчику."""
    if is_active_member(event.old_chat_member) or not is_active_member(event.new_chat_member):
        return
    joined = event.new_chat_member.user
    if joined.is_bot:
        return

    # Вступление в основной канал по личной ссылке /invite.
    if is_target_channel(event.chat):
        if not event.invite_link:
            return
        with connect_db() as db:
            row = db.execute(
                "SELECT inviter_id FROM invite_links WHERE link = ?",
                (event.invite_link.invite_link,),
            ).fetchone()
        if not row:
            return
        inviter_id = row[0]
        if inviter_id == joined.id:
            security_event(inviter_id, "self_referral_link", 25,
                           f"попытка засчитать собственную ссылку; user={joined.id}")
            return

        with connect_db() as db:
            cutoff = utc_timestamp_string(datetime.now(timezone.utc) - timedelta(minutes=10))
            recent = db.execute(
                "SELECT COUNT(*) FROM referrals WHERE inviter_id=? AND joined_at>=?",
                (inviter_id, cutoff),
            ).fetchone()[0]
            total = credit_referral(db, joined.id, inviter_id)
        if total is None:
            logger.info("Повторное/уже засчитанное приглашение: invited=%s inviter=%s",
                        joined.id, inviter_id)
            return
        await finish_referral_reward(joined, inviter_id, total, recent)
        # Уведомляем также привязанную группу обсуждений, если она настроена.
        if GAME_CHAT_ID is not None:
            await send_group_invite_notice(GAME_CHAT_ID, inviter_id, joined)
        return

    # Персональная ссылка /chatinvite в группе.
    if event.chat.type not in ("group", "supergroup"):
        return
    inviter_id = None
    if event.invite_link:
        with connect_db() as db:
            row = db.execute(
                "SELECT inviter_id FROM chat_invite_links WHERE chat_id=? AND link=?",
                (event.chat.id, event.invite_link.invite_link),
            ).fetchone()
        if row:
            inviter_id = row[0]
    elif event.from_user and event.from_user.id != joined.id and not event.from_user.is_bot:
        inviter_id = event.from_user.id
    if not inviter_id or inviter_id == joined.id:
        return

    with connect_db() as db:
        inserted = db.execute(
            "INSERT OR IGNORE INTO chat_invites(chat_id,inviter_id,invited_id,joined_at) VALUES(?,?,?,?)",
            (event.chat.id, inviter_id, joined.id, utc_timestamp_string()),
        ).rowcount
        cutoff = utc_timestamp_string(datetime.now(timezone.utc) - timedelta(minutes=10))
        recent = db.execute(
            "SELECT COUNT(*) FROM referrals WHERE inviter_id=? AND joined_at>=?",
            (inviter_id, cutoff),
        ).fetchone()[0]
        total = credit_referral(db, joined.id, inviter_id) if inserted else None
    if total is not None:
        await finish_referral_reward(joined, inviter_id, total, recent)
    if inserted:
        await send_group_invite_notice(event.chat.id, inviter_id, joined)


async def finish_referral_reward(joined_user, inviter_id, total, recent):
    referral_quest_done = False
    try:
        referral_quest_done = complete_daily_quest(inviter_id, "invite", 1)
    except Exception:
        logger.exception("Не удалось обновить задание за приглашение")
    log_action("Новый реферал; начислен билет", actor_id=joined_user.id, target_id=inviter_id)
    if recent >= 4:
        security_event(inviter_id, "referral_velocity", 20,
                       f"{recent + 1} рефералов за последние 10 минут")
    try:
        await bot.send_message(
            inviter_id,
            "🎉 <b>По твоей ссылке вступил новый участник!</b>\n\n"
            f"🎟️ Билет за приглашение начислен. Билетов сейчас: {get_ticket_count(inviter_id)}\n"
            + ("🎯 За задание /quests дополнительно начислено 2 билета!\n" if referral_quest_done else "")
            + f"👥 Всего приглашено: {total}\n"
            "Испытай удачу командой /gift.",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        logger.exception("Не удалось отправить личное уведомление о приглашении пользователю %s",
                         inviter_id)


async def send_group_invite_notice(chat_id, inviter_id, joined_user):
    inviter_name = None
    with connect_db() as db:
        row = db.execute("SELECT username FROM users WHERE user_id=?", (inviter_id,)).fetchone()
    if row and row[0]:
        inviter_name = "@" + row[0]
    inviter_label = escape(inviter_name or f"ID {inviter_id}")
    try:
        await bot.send_message(
            chat_id,
            f"🎉 {inviter_label} пригласил(а) {escape(joined_user.full_name)}! Добро пожаловать!",
        )
    except Exception:
        logger.exception("Не удалось опубликовать уведомление о приглашении в чате %s", chat_id)


@router.message(Command("chatinvite"))
async def chat_invite_command(message: Message):
    user=message.from_user
    if not user or message.chat.type not in ("group","supergroup"):
        await message.answer("Используй /chatinvite внутри группы."); return
    with connect_db() as db:
        row=db.execute("SELECT link FROM chat_invite_links WHERE chat_id=? AND inviter_id=?",(message.chat.id,user.id)).fetchone()
    if row: link=row[0]
    else:
        try: link=(await bot.create_chat_invite_link(chat_id=message.chat.id,name=f"ref-{user.id}")).invite_link
        except Exception:
            await message.answer("Не удалось создать ссылку. Проверь права бота на приглашение участников."); return
        with connect_db() as db:
            db.execute("INSERT OR REPLACE INTO chat_invite_links(chat_id,inviter_id,link) VALUES(?,?,?)",(message.chat.id,user.id,link))
    await message.answer(f"🔗 Твоя личная ссылка для этого чата:\n{escape(link)}")

@router.message()
async def last_comment_game_handler(message: Message):
    # Работает только в группе обсуждений, только на обычные сообщения людей.
    if message.chat.type not in ("group", "supergroup"):
        return
    user = message.from_user
    if not user or user.is_bot or (message.text or "").lstrip().startswith("/"):
        return
    try:
        record_chat_activity(message.chat.id,user.id,user.username)
    except Exception:
        logger.exception("Не удалось записать активность чата")
    if GAME_CHAT_ID is None or message.chat.id != GAME_CHAT_ID:
        return
    if not (message.text or message.caption):
        return
    user = message.from_user
    if not user or user.is_bot:
        return
    if not (message.text or message.caption):
        return
    if (message.text or "").lstrip().startswith("/"):
        return

    # Прогресс ежедневного задания считается независимо от того, включена ли игра последнего комментария.
    try:
        completed = complete_daily_quest(user.id, 'chat', 1)
        if completed:
            await message.answer(f"🎯 {user.mention_html()} выполнил задание за 20 сообщений и получил 2 билета + попытку /mystery!", parse_mode=ParseMode.HTML)
    except Exception:
        logger.exception("Не удалось обновить прогресс ежедневного задания чата")

    # За активность — отдельно от игры последнего комментария.
    if gifts_enabled() and chat_activity_enabled and random.random() < CHAT_ACTIVITY_CHANCE:
        gift_key, gift_name, _weight = random.choices(
            CHAT_ACTIVITY_GIFTS, weights=[item[2] for item in CHAT_ACTIVITY_GIFTS], k=1
        )[0]
        user_link = (f'<a href="https://t.me/{escape(user.username, quote=True)}">{escape(user.full_name)}</a>'
                     if user.username else f'<a href="tg://user?id={user.id}">{escape(user.full_name)}</a>')
        image_name = "Win_NFT" if gift_key == "nft" else ("Win_Rare" if gift_key in {"diamond", "ring"} else "Win_Chat")
        with connect_db() as db:
            db.execute("INSERT INTO wins(user_id,gift_key,gift_name) VALUES(?,?,?)",(user.id,gift_key,gift_name))
        activity_win_message = await answer_with_result_image(
            message, image_name,
            f"🎉 <b>Подарок за активность!</b>\n\n{user_link}, тебе выпал {gift_name} за общение в чате!",
        )
        if activity_win_message:
            try:
                await bot.pin_chat_message(chat_id=message.chat.id, message_id=activity_win_message.message_id, disable_notification=True)
            except Exception:
                logger.exception("Не удалось закрепить объявление о выигрыше за активность")

    username = (user.username or "").lower()
    if user.id in last_comment_excluded_ids or username in last_comment_excluded_usernames:
        return
    if not last_comment_game_enabled:
        return

    chat_id = message.chat.id
    lock = get_last_comment_lock(chat_id)
    async with lock:
        # Пока сообщение ждало блокировку, игра могла завершиться или выключиться.
        if not last_comment_game_enabled:
            return
        previous_notice_id = last_comment_bot_notice_ids.pop(chat_id, None)
        previous = last_comment_tasks.get(chat_id)
        if previous:
            previous[1].cancel()

        # Сохраняем новый активный комментарий до отправки подсказки.
        # Это не даёт двум одновременным обработчикам создать два таймера.
        task = asyncio.create_task(finish_last_comment(chat_id, message))
        last_comment_tasks[chat_id] = (message.message_id, task)

        # Удаление старой подсказки не должно блокировать перезапуск таймера.
        if previous_notice_id:
            asyncio.create_task(_delete_last_comment_notice(chat_id, previous_notice_id))
        try:
            notice = await message.reply(
                "⏳ 🔥 Игра «Последний комментарий»!\nУдержи свой комментарий 6 минут 7 секунд, чтобы победить.\nЕсли кто-то напишет раньше — отсчёт начнётся заново!"
            )
            # Не сохраняем устаревшую подсказку, если уже появился более новый комментарий.
            current = last_comment_tasks.get(chat_id)
            if current and current[0] == message.message_id:
                last_comment_bot_notice_ids[chat_id] = notice.message_id
            else:
                asyncio.create_task(_delete_last_comment_notice(chat_id, notice.message_id))
        except Exception:
            logger.exception("Не удалось отправить подсказку игры «Последний комментарий»")


async def _delete_last_comment_notice(chat_id: int, message_id: int):
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        logger.debug("Подсказка игры уже удалена или недоступна", exc_info=True)




# =========================
# ABUM UPGRADER MINI APP (отдельно от старых игр)
# =========================
# Цена — игровая стоимость в Stars, а не утверждение о рыночной цене.
# Существующий ключ "nft" сохранён для совместимости со старыми инвентарями.
UPGRADER_GIFTS = {
    "teddy": ("🧸", "Мишка", 15, 0.0),
    "heart": ("❤️", "Сердце", 15, 0.0),
    "rose": ("🌹", "Роза", 25, 0.0),
    "mystery": ("🎁", "Подарок", 25, 0.0),
    "cake": ("🎂", "Торт", 50, 0.0),
    "bottle": ("🍾", "Шампанское", 50, 0.0),
    "bouquet": ("💐", "Букет", 50, 0.0),
    "rocket": ("🚀", "Ракета", 50, 0.0),
    "ring": ("💍", "Кольцо", 100, 0.0),
    "diamond": ("💎", "Алмаз", 100, 0.0),
    "cup": ("🏆", "Кубок", 100, 0.0),
    "nft": ("✨", "NFT (старый предмет)", 520, 0.0),
}

UPGRADER_WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "upgrader_web")
NFT_CATALOG_PATH = os.path.join(UPGRADER_WEB_DIR, "nft_catalog.json")

def load_nft_catalog():
    """Load virtual collectible items; this does not claim these are real owned NFTs."""
    try:
        with open(NFT_CATALOG_PATH, "r", encoding="utf-8") as f:
            catalog = json.load(f)
        for item in catalog:
            key = str(item["key"])
            name = str(item["name"])
            emoji = str(item.get("emoji", "✨"))
            value = int(item["value"])
            if not key.startswith("nft_") or value < 520 or value > 4000:
                continue
            UPGRADER_GIFTS[key] = (emoji, name, value, 0.0)
    except (OSError, ValueError, TypeError, KeyError):
        logger.exception("Не удалось загрузить NFT-каталог; используется базовый список")

load_nft_catalog()

def upgrader_chance(source_key, target_key):
    """Chance is based on value increase. Kept server-side and mirrored in Mini App."""
    source = UPGRADER_GIFTS[source_key][2]
    target = UPGRADER_GIFTS[target_key][2]
    gap = target - source
    if gap <= 0:
        return 0.0
    if gap <= 10:
        return 0.65
    if gap <= 35:
        return 0.25
    if gap <= 100:
        return 0.10
    if gap <= 500:
        return 0.03
    return 0.005

def is_upgrader_nft(key):
    return key == "nft" or key.startswith("nft_")

def upgrader_target_allowed(source_key, target_key):
    if source_key not in UPGRADER_GIFTS or target_key not in UPGRADER_GIFTS:
        return False
    if source_key == target_key:
        return False
    source_value = UPGRADER_GIFTS[source_key][2]
    target_value = UPGRADER_GIFTS[target_key][2]
    if target_value <= source_value:
        return False
    # NFT-to-NFT: target must cost at least 100 Stars more.
    if is_upgrader_nft(source_key) and is_upgrader_nft(target_key):
        return target_value >= source_value + 100
    return True

def upgrader_setting(key, default="0"):
    with connect_db() as db:
        row = db.execute("SELECT value FROM upgrader_settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default

def verify_webapp_init_data(init_data):
    if not isinstance(init_data, str) or not init_data or not BOT_TOKEN:
        return None
    try:
        pairs = urllib.parse.parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        if len(pairs) != len({key for key, _value in pairs}):
            return None
        data = dict(pairs)
        received_hash = data.pop("hash", None)
        if not received_hash or not re.fullmatch(r"[0-9a-fA-F]{64}", received_hash):
            return None
        check_string = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        calculated = hmac.new(secret, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            return None
        auth_date = int(data["auth_date"])
        now = int(time.time())
        if auth_date > now + 60 or now - auth_date > 86400:
            return None
        user = json.loads(data["user"])
        if not isinstance(user, dict) or isinstance(user.get("id"), bool):
            return None
        user["id"] = int(user["id"])
        return user if user["id"] > 0 else None
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None

async def upgrader_index(request):
    return web.FileResponse(os.path.join(UPGRADER_WEB_DIR, "index.html"))

async def upgrader_api(request):
    user = verify_webapp_init_data(request.headers.get("X-Telegram-Init-Data", ""))
    if not user:
        return web.json_response({"error":"Открой мини-приложение через Telegram-бота."}, status=401)
    uid = int(user["id"])
    if request.path.endswith("/state"):
        with connect_db() as db:
            inv = db.execute("SELECT gift_key,quantity FROM upgrader_inventory WHERE user_id=? AND quantity>0", (uid,)).fetchall()
            attempts = db.execute("SELECT source_key,target_key,chance,won,created_at FROM upgrader_attempts WHERE user_id=? ORDER BY id DESC LIMIT 20", (uid,)).fetchall()
            claims = db.execute("SELECT id,gift_key,quantity,status,created_at FROM upgrader_claims WHERE user_id=? ORDER BY id DESC LIMIT 10", (uid,)).fetchall()
        inventory = [{"key":k,"quantity":q,"emoji":UPGRADER_GIFTS.get(k,("🎁",k,0,0))[0],"name":UPGRADER_GIFTS.get(k,("🎁",k,0,0))[1],"value":UPGRADER_GIFTS.get(k,("🎁",k,0,0))[2]} for k,q in inv]
        history = [{"source":a,"target":b,"chance":c,"won":bool(w),"date":d} for a,b,c,w,d in attempts]
        claim_list = [{"id":i,"key":k,"quantity":q,"status":s,"date":d} for i,k,q,s,d in claims]
        gifts = [{"key":k,"emoji":v[0],"name":v[1],"value":v[2],"baseChance":v[3],"isNft":k.startswith("nft_") or k == "nft"} for k,v in UPGRADER_GIFTS.items()]
        return web.json_response({"user":{"id":uid,"name":user.get("first_name","Игрок")},"inventory":inventory,"history":history,"claims":claim_list,"gifts":gifts,"enabled":upgrader_setting("enabled","1")=="1","lossesOnly":upgrader_setting("losses_only","0")=="1"})
    if request.path.endswith("/upgrade"):
        if not gifts_enabled():
            return web.json_response({"error":"Выдача подарков временно отключена."}, status=403)
        if upgrader_setting("enabled","1") != "1":
            return web.json_response({"error":"Апгрейдер временно отключён."}, status=403)
        try: body = await request.json(); source = str(body.get("source")); target = str(body.get("target"))
        except Exception: return web.json_response({"error":"Некорректный запрос."}, status=400)
        if source not in UPGRADER_GIFTS or target not in UPGRADER_GIFTS:
            return web.json_response({"error":"Такого предмета нет в каталоге."}, status=400)
        if not upgrader_target_allowed(source, target):
            if is_upgrader_nft(source) and is_upgrader_nft(target):
                msg = "Для NFT цель должна быть дороже минимум на 100 ⭐."
            else:
                msg = "Цель должна быть дороже предмета, который ты ставишь."
            return web.json_response({"error":msg}, status=400)
        with connect_db() as db:
            # Lock the write transaction to avoid two simultaneous clicks spending the same item.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT quantity FROM upgrader_inventory WHERE user_id=? AND gift_key=?",(uid,source)).fetchone()
            if not row or row[0] < 1:
                db.rollback()
                return web.json_response({"error":"Такого предмета нет в инвентаре."}, status=400)
            chance = upgrader_chance(source, target)
            losses_only = upgrader_setting("losses_only","0") == "1"
            won = (random.random() < chance) and not losses_only
            db.execute("UPDATE upgrader_inventory SET quantity=quantity-1 WHERE user_id=? AND gift_key=? AND quantity>0",(uid,source))
            if won:
                db.execute("INSERT INTO upgrader_inventory(user_id,gift_key,quantity) VALUES(?,?,1) ON CONFLICT(user_id,gift_key) DO UPDATE SET quantity=quantity+1",(uid,target))
            db.execute("INSERT INTO upgrader_attempts(user_id,source_key,target_key,chance,won,created_at) VALUES(?,?,?,?,?,?)",(uid,source,target,chance,int(won),utc_timestamp_string()))
            db.commit()
        return web.json_response({"won":won,"chance":(0 if losses_only else chance),"lossesOnly":losses_only,"source":source,"target":target,"result":("Поздравляем! Предмет улучшен." if won else ("Специальный режим: победы отключены." if losses_only else "Не повезло — предмет потерян."))})
    if request.path.endswith("/claim"):
        with connect_db() as db:
            inv = db.execute("SELECT gift_key,quantity FROM upgrader_inventory WHERE user_id=? AND quantity>0",(uid,)).fetchall()
            if not inv: return web.json_response({"error":"Инвентарь пуст."},status=400)
            for key, qty in inv:
                db.execute("INSERT INTO upgrader_claims(user_id,gift_key,quantity,status,created_at) VALUES(?,?,?,'pending',?)",(uid,key,qty,utc_timestamp_string()))
                db.execute("UPDATE upgrader_inventory SET quantity=0 WHERE user_id=? AND gift_key=?",(uid,key))
        return web.json_response({"ok":True,"message":"Заявка отправлена владельцу на ручную проверку."})
    return web.json_response({"error":"Неизвестный запрос."},status=404)

async def roulette_index(request):
    return web.FileResponse(os.path.join(ROULETTE_WEB_DIR, "index.html"))


async def roulette_api(request):
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    user = verify_webapp_init_data(init_data)
    if not user:
        return web.json_response({"error": "Открой рулетку через Telegram-бота."}, status=401)
    uid = int(user["id"])
    if security_blocked(uid):
        return web.json_response({"error": "Доступ к функциям бота временно ограничен."}, status=403)

    if request.path.endswith("/state"):
        with connect_db() as db:
            row = db.execute("SELECT tickets FROM users WHERE user_id=?", (uid,)).fetchone()
            tickets = row[0] if row else 0
            attempts = db.execute(
                "SELECT won,gift_name,created_at FROM roulette_attempts "
                "WHERE user_id=? ORDER BY id DESC LIMIT 15", (uid,)
            ).fetchall()
            gifts = db.execute(
                "SELECT gift_key,name,weight,rare FROM gifts ORDER BY rowid"
            ).fetchall()
        history = [
            {"won": bool(won), "giftName": gift_name or "Ничего", "date": created_at}
            for won, gift_name, created_at in attempts
        ]
        return web.json_response({
            "tickets": tickets,
            "winChance": int(GIFT_PROBABILITY * 100),
            "history": history,
            "gifts": [{"key": key, "name": name, "rare": bool(rare)} for key, name, weight, rare in gifts],
        })

    if request.path.endswith("/spin") and request.method == "POST":
        selected = None
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "UPDATE users SET tickets=tickets-1 WHERE user_id=? AND tickets>0",
                (uid,),
            )
            if cursor.rowcount != 1:
                db.rollback()
                return web.json_response({"error": "У тебя закончились билеты. Пригласи друзей, чтобы получить новые."}, status=400)

            won = gifts_enabled() and random.random() < GIFT_PROBABILITY
            if won:
                rows = db.execute(
                    "SELECT gift_key,name,weight,rare FROM gifts ORDER BY rowid"
                ).fetchall()
                valid = [row for row in rows if math.isfinite(float(row[2])) and float(row[2]) > 0]
                if valid:
                    selected = random.choices(valid, weights=[float(row[2]) for row in valid], k=1)[0]
                else:
                    won = False

            gift_key = selected[0] if selected else None
            gift_name = selected[1] if selected else None
            created_at = utc_timestamp_string()
            db.execute(
                "INSERT INTO roulette_attempts(user_id,won,gift_key,gift_name,created_at) VALUES(?,?,?,?,?)",
                (uid, int(won), gift_key, gift_name, created_at),
            )
            if won:
                db.execute(
                    "INSERT INTO wins(user_id,gift_key,gift_name) VALUES(?,?,?)",
                    (uid, gift_key, gift_name),
                )
            remaining = db.execute("SELECT tickets FROM users WHERE user_id=?", (uid,)).fetchone()[0]
            db.commit()

        if won:
            display_name = escape(str(user.get("first_name") or "Игрок"))
            username = user.get("username")
            if username:
                player = f'<a href="https://t.me/{escape(str(username), quote=True)}">{display_name}</a>'
            else:
                player = f'<a href="tg://user?id={uid}">{display_name}</a>'
            try:
                discussion_id = await resolve_discussion_group_chat_id()
                if discussion_id is not None:
                    rare_text = "Редкий подарок" if bool(selected[3]) else "Обычный подарок"
                    sent = await bot.send_message(
                        chat_id=discussion_id,
                        text=f"🎉 <b>Новый выигрыш в рулетке!</b>\n👤 Участник: {player}\n🎁 Подарок: {escape(gift_name)}\n💎 {rare_text}",
                        parse_mode=ParseMode.HTML,
                    )
                    await bot.pin_chat_message(
                        chat_id=discussion_id, message_id=sent.message_id, disable_notification=True
                    )
            except Exception:
                logger.exception("Не удалось опубликовать выигрыш из рулетки")
            log_action(f"Выигрыш в рулетке: {gift_name}; билет потрачен", actor_id=uid)

        return web.json_response({
            "won": bool(won),
            "giftKey": gift_key,
            "giftName": gift_name,
            "tickets": remaining,
            "wheelIndex": random.choice((0, 9)) if won else random.randint(1, 8),
            "message": f"Тебе выпало: {gift_name}" if won else "В этот раз ничего не выпало. Попробуй ещё раз!",
        })

    return web.json_response({"error": "Неизвестный запрос."}, status=404)


ROULETTE_WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "roulette_web")


async def start_upgrader_web_server():
    app = web.Application()
    app.router.add_get("/", upgrader_index)
    app.router.add_get("/roulette", roulette_index)
    app.router.add_get("/api/roulette/state", roulette_api)
    app.router.add_post("/api/roulette/spin", roulette_api)
    app.router.add_static("/roulette/assets/", ROULETTE_WEB_DIR, show_index=False)
    app.router.add_get("/api/state", upgrader_api)
    app.router.add_post("/api/upgrade", upgrader_api)
    app.router.add_post("/api/claim", upgrader_api)
    app.router.add_static("/", UPGRADER_WEB_DIR, show_index=False)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("ABUM Upgrader Mini App web server started on port %s", port)
    return runner

@router.message(Command("upgrader"))
async def upgrader_command(message: Message):
    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
    url = os.getenv("WEBAPP_URL", "").strip()
    if not url.startswith("https://"):
        await message.answer("⚠️ Mini App ещё не подключён: добавь публичный HTTPS-адрес Replit в Secrets как WEBAPP_URL.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⚡ Открыть ABUM Upgrader", web_app=WebAppInfo(url=url))]])
    await message.answer("⚡ <b>ABUM UPGRADER</b>\n\nВыбирай предмет, повышай его уровень и собирай коллекцию. Победы и поражения рассчитываются сервером.", parse_mode=ParseMode.HTML, reply_markup=keyboard)

@router.message(Command("upgrader_give"))
async def upgrader_give_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Только администратор может выдавать виртуальные предметы."); return
    parts=(message.text or "").split()
    if len(parts)!=4 or not parts[1].isdigit() or parts[2] not in UPGRADER_GIFTS or not parts[3].isdigit() or int(parts[3])<1 or int(parts[3])>10000:
        await message.answer("Формат: /upgrader_give USER_ID gift_key количество\nКлючи: "+", ".join(UPGRADER_GIFTS)); return
    uid,key,qty=int(parts[1]),parts[2],int(parts[3])
    with connect_db() as db:
        db.execute("INSERT INTO upgrader_inventory(user_id,gift_key,quantity) VALUES(?,?,?) ON CONFLICT(user_id,gift_key) DO UPDATE SET quantity=quantity+excluded.quantity",(uid,key,qty))
    await message.answer(f"✅ Начислено: {UPGRADER_GIFTS[key][0]} {UPGRADER_GIFTS[key][1]} × {qty}\nID игрока: {uid}")

@router.message(Command("upgrader_on"))
async def upgrader_on_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id): await message.answer("⛔ Нет доступа."); return
    with connect_db() as db: db.execute("INSERT INTO upgrader_settings(key,value) VALUES('enabled','1') ON CONFLICT(key) DO UPDATE SET value='1'")
    await message.answer("✅ ABUM Upgrader включён.")

@router.message(Command("upgrader_off"))
async def upgrader_off_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id): await message.answer("⛔ Нет доступа."); return
    with connect_db() as db: db.execute("INSERT INTO upgrader_settings(key,value) VALUES('enabled','0') ON CONFLICT(key) DO UPDATE SET value='0'")
    await message.answer("⛔ ABUM Upgrader отключён.")

@router.message(Command("upgrader_losses_only"))
async def upgrader_losses_only_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id): await message.answer("⛔ Нет доступа."); return
    with connect_db() as db: db.execute("INSERT INTO upgrader_settings(key,value) VALUES('losses_only','1') ON CONFLICT(key) DO UPDATE SET value='1'")
    await message.answer("⚠️ Режим только поражений включён. Если шанс отображается игроку, он должен быть предупреждён о специальном режиме.")

@router.message(Command("upgrader_fair"))
async def upgrader_fair_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id): await message.answer("⛔ Нет доступа."); return
    with connect_db() as db: db.execute("INSERT INTO upgrader_settings(key,value) VALUES('losses_only','0') ON CONFLICT(key) DO UPDATE SET value='0'")
    await message.answer("✅ Обычные шансы восстановлены.")


VILNIUS_TZ = ZoneInfo("Europe/Vilnius")


async def weekend_x2_scheduler():
    """Automatically enable ticket X2 from Saturday 00:00 until Monday 00:00 in Vilnius."""
    while True:
        now_utc = datetime.now(timezone.utc)
        local_now = now_utc.astimezone(VILNIUS_TZ)
        with connect_db() as db:
            marker = db.execute("SELECT value FROM bot_events WHERE event_key='x2_weekend_auto'").fetchone()
            marker_value = marker[0] if marker else "0"
            if local_now.weekday() in (5, 6):
                if marker_value not in ("1", "manual"):
                    days_to_monday = 7 - local_now.weekday()
                    monday = (local_now + timedelta(days=days_to_monday)).replace(
                        hour=0, minute=0, second=0, microsecond=0
                    )
                    end_utc = monday.astimezone(timezone.utc).isoformat()
                    db.execute(
                        "INSERT INTO bot_events(event_key,value) VALUES('x2_tickets_end',?) "
                        "ON CONFLICT(event_key) DO UPDATE SET value=excluded.value",
                        (end_utc,),
                    )
                    db.execute(
                        "INSERT INTO bot_events(event_key,value) VALUES('x2_weekend_auto','1') "
                        "ON CONFLICT(event_key) DO UPDATE SET value='1'"
                    )
                    logger.info("Автоматический X2 билетов включён до %s", end_utc)
            elif marker_value == "1":
                db.execute(
                    "INSERT INTO bot_events(event_key,value) VALUES('x2_tickets_end',?) "
                    "ON CONFLICT(event_key) DO UPDATE SET value=excluded.value",
                    (now_utc.isoformat(),),
                )
                db.execute("UPDATE bot_events SET value='0' WHERE event_key='x2_weekend_auto'")
                logger.info("Автоматический X2 билетов выключен")
            elif marker_value == "manual":
                # A manual X2 has its own end time; do not shorten it at Monday midnight.
                db.execute("UPDATE bot_events SET value='0' WHERE event_key='x2_weekend_auto'")
        await asyncio.sleep(60)


# =========================
# ЗАПУСК БОТА
# =========================
async def main():
    global GAME_CHAT_ID
    migrate_database_to_persistent_storage()
    init_db()
    GAME_CHAT_ID = await resolve_discussion_group_chat_id()
    logger.info("Бот запущен")
    try:
        from aiogram.types import BotCommand, BotCommandScopeChat
        public_commands = [
            BotCommand(command="start", description="Инструкция и правила"),
            BotCommand(command="profile", description="Мой профиль и статистика"),
            BotCommand(command="invite", description="Личная ссылка и билеты"),
            BotCommand(command="gift", description="Рулетка за билет"),
            BotCommand(command="streak", description="Серия активности"),
            BotCommand(command="mystery", description="Тайный подарок"),
            BotCommand(command="upgrader", description="ABUM Upgrader Mini App"),
            BotCommand(command="stats", description="Статистика"),
            BotCommand(command="top", description="Топ активности: day/week/month/all"),
            BotCommand(command="top_global", description="Общие рейтинги всех игроков"),
            BotCommand(command="chatinvite", description="Ссылка приглашения в группу"),
            BotCommand(command="gifts", description="Шансы подарков"),
            BotCommand(command="report", description="Жалоба или обжалование"),
            BotCommand(command="cancel", description="Отменить обращение"),
        ]
        await bot.set_my_commands(public_commands)
        admin_commands = public_commands + [
            BotCommand(command="admin", description="Панель управления"),
            BotCommand(command="admins", description="Команды управления и события"),
            BotCommand(command="top_global", description="Общие рейтинги всех игроков"),
            BotCommand(command="cases", description="Список обращений"),
            BotCommand(command="case_view", description="Открыть обращение по ID"),
            BotCommand(command="case_resolve", description="Ответить на обращение"),
            BotCommand(command="case_reject", description="Отклонить обращение"),
            BotCommand(command="user", description="Информация об участнике"),
            BotCommand(command="logs", description="Журнал действий"),
            BotCommand(command="give_ticket", description="Выдать билеты"),
            BotCommand(command="remove_ticket", description="Убрать билеты"),
            BotCommand(command="event_x2", description="Запустить X2 билетов"),
            BotCommand(command="random_interval", description="Интервал случайных подарков"),
        ]
        for manager_id in {ADMIN_ID, OWNER_ID}:
            try:
                await bot.set_my_commands(admin_commands, scope=BotCommandScopeChat(chat_id=manager_id))
            except Exception:
                logger.exception("Не удалось установить меню администратора для %s", manager_id)
        moderator_commands = public_commands + [
            BotCommand(command="admin", description="Панель модератора"),
            BotCommand(command="cases", description="Список жалоб на участников"),
            BotCommand(command="case_view", description="Открыть жалобу по ID"),
            BotCommand(command="case_resolve", description="Ответить на жалобу"),
            BotCommand(command="case_reject", description="Отклонить жалобу"),
            BotCommand(command="give_ticket", description="Выдать билеты"),
            BotCommand(command="remove_ticket", description="Убрать билеты"),
        ]
        with connect_db() as db:
            moderator_ids = {row[0] for row in db.execute("SELECT user_id FROM bot_moderators")}
        for moderator_id in moderator_ids - {ADMIN_ID, OWNER_ID}:
            try:
                await bot.set_my_commands(moderator_commands, scope=BotCommandScopeChat(chat_id=moderator_id))
            except Exception:
                logger.exception("Не удалось установить меню модератора для %s", moderator_id)
    except Exception:
        logger.exception("Не удалось обновить меню команд Telegram")
    web_runner = await start_upgrader_web_server()
    weekend_task = asyncio.create_task(weekend_x2_scheduler())
    try:
        await dp.start_polling(bot)
    finally:
        weekend_task.cancel()
        try:
            await weekend_task
        except asyncio.CancelledError:
            pass
        await web_runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
