import os
import sqlite3
import random
import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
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
import hmac, hashlib, json, time, urllib.parse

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
DB_NAME = "gift_chance.db"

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

GIFT_PROBABILITY = 0.25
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
            db.execute("UPDATE gifts SET name = ?, rare = ? WHERE gift_key = ?",
                       (name, int(rare), key))

        db.execute("""
            INSERT OR IGNORE INTO settings (key, value)
            VALUES ('bonus_percent', '0.5')
        """)
        # Отдельный баланс самого бота. Значение задаётся только при первом запуске.
        db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('bot_balance_stars', '88536')")
        db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('gift_drops_enabled', '1')")
        # Реферальные ссылки временно выключены по умолчанию для защиты от накрутки.
        db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('referrals_enabled', '0')")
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
            CREATE TABLE IF NOT EXISTS pending_star_gifts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                target_id INTEGER,
                target_username TEXT NOT NULL,
                amount INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                completed_at TEXT
            );
        """)


        db.execute("CREATE TABLE IF NOT EXISTS upgrader_inventory (user_id INTEGER NOT NULL, gift_key TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id, gift_key))")
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, source_key TEXT NOT NULL, target_key TEXT NOT NULL, chance REAL NOT NULL, won INTEGER NOT NULL, created_at TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_claims (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, gift_key TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS roulette_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            selected_cells TEXT NOT NULL,
            result_cell INTEGER NOT NULL,
            won INTEGER NOT NULL,
            gift_key TEXT,            created_at TEXT NOT NULL,
            first_name TEXT NOT NULL DEFAULT 'Игрок',
            announced INTEGER NOT NULL DEFAULT 0
        )""")
        roulette_columns = {row[1] for row in db.execute("PRAGMA table_info(roulette_attempts)").fetchall()}
        if "first_name" not in roulette_columns:
            db.execute("ALTER TABLE roulette_attempts ADD COLUMN first_name TEXT NOT NULL DEFAULT 'Игрок'")
        if "announced" not in roulette_columns:
            db.execute("ALTER TABLE roulette_attempts ADD COLUMN announced INTEGER NOT NULL DEFAULT 0")
        db.execute("INSERT OR IGNORE INTO upgrader_settings(key,value) VALUES('enabled','1')")
        db.execute("INSERT OR IGNORE INTO upgrader_settings(key,value) VALUES('losses_only','0')")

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
    return get_bonus_percent() / LEGACY_BONUS_REFERENCE_PERCENT


def get_gift_boost_percent(gift_key, is_rare, active_referrals, bonus_multiplier=1.0):
    if gift_key == "nft":
        rate = BOOST_NFT_PERCENT
    elif is_rare:
        rate = BOOST_RARE_PERCENT
    else:
        rate = BOOST_COMMON_PERCENT
    return active_referrals * rate * bonus_multiplier


def gifts_enabled():
    with connect_db() as db:
        row = db.execute("SELECT value FROM settings WHERE key = 'gift_drops_enabled'").fetchone()
    return row is None or row[0] == '1'


def referrals_enabled():
    with connect_db() as db:
        row = db.execute("SELECT value FROM settings WHERE key = 'referrals_enabled'").fetchone()
    return row is not None and row[0] == '1'


def set_gifts_enabled(enabled, actor_id=None):
    with connect_db() as db:
        db.execute("INSERT INTO settings (key, value) VALUES ('gift_drops_enabled', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                   ('1' if enabled else '0',))
    log_action('Выпадение подарков включено' if enabled else 'Выпадение подарков отключено', actor_id=actor_id)


def should_award_gift(random_value):
    return gifts_enabled() and random_value < GIFT_PROBABILITY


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


async def publish_gift_win_announcement(user, gift_name, is_rare):    discussion_chat_id = await resolve_discussion_group_chat_id()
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

async def publish_roulette_result(user_id, first_name, username, won, gift_name=None, is_rare=False, gift_key=None):
    """Публикует результат рулетки: победу закрепляет, проигрыш — нет."""
    discussion_chat_id = await resolve_discussion_group_chat_id()
    if discussion_chat_id is None:
        return
    display_name = escape(first_name or "Игрок")
    if username:
        safe_username = escape(username)
        safe_href = escape(username, quote=True)
        player = f'{display_name} (<a href="https://t.me/{safe_href}">@{safe_username}</a>)'
    else:
        player = f'<a href="tg://user?id={int(user_id)}">{display_name}</a>'
    base_dir = os.path.dirname(os.path.abspath(__file__))
    if won:
        image_name = "Win_NFT.jpg" if gift_key == "nft" else (
            "Win_Rare.jpg" if gift_key in {"diamond", "ring"} else "Win.jpg"
        )
        rarity = "💎 Редкий подарок" if is_rare else "🎁 Обычный подарок"
        caption = (
            "🎉 <b>НОВЫЙ ВЫИГРЫШ В РУЛЕТКЕ!</b>\n"
            f"👤 Победитель: {player}\n"
            f"🎁 Подарок: <b>{escape(gift_name or 'Подарок')}</b>\n"
            f"{rarity}\n\n"
            "Поздравляем с победой! 🍀"
        )
    else:
        image_name = "Lose.jpg"
        caption = (
            "😿 <b>В этот раз рулетка не принесла подарок.</b>\n"
            f"👤 Участник: {player}\n\n"
            "Не расстраивайся — впереди новые попытки. Удачи в следующий раз! 🍀"
        )
    image_path = os.path.join(base_dir, image_name)
    try:
        if os.path.isfile(image_path):
            sent_message = await bot.send_photo(
                chat_id=discussion_chat_id, photo=FSInputFile(image_path),
                caption=caption, parse_mode=ParseMode.HTML,
            )
        else:
            sent_message = await bot.send_message(
                chat_id=discussion_chat_id, text=caption, parse_mode=ParseMode.HTML
            )
    except Exception:
        logger.exception("Не удалось опубликовать результат рулетки в чате обсуждений")
        return
    if won:
        try:
            await bot.pin_chat_message(chat_id=discussion_chat_id, message_id=sent_message.message_id)
        except Exception:
            logger.warning("Не удалось закрепить выигрыш рулетки в чате обсуждений")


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
    target_label = case_user_label(target_id, target_username) if target_id else escape("@" + target_username.lstrip("@") if target_username and target_username.lower() not in {"не знаю", "неизвестно", "нет"} else "Не указан")    text = (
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

START_TEXT = """🎁 <b>GIFT CHANCE BOT — РОЗЫГРЫШ ПОДАРКОВ</b>

Добро пожаловать! Здесь ты можешь испытать удачу и выиграть Telegram-подарок. Перед участием прочитай инструкцию — в ней объяснены правила, билеты и бонусы.

🎲 <b>Как работает розыгрыш?</b>
Каждая попытка в рулетке расходует один билет. Команда /gift также открывает рулетку.

• <b>75%</b> — в этот раз ничего не выпадет.
• <b>25%</b> — ты выиграешь один из подарков из списка.

Реферальные бонусы не меняют эти 75% и 25%. Они немного увеличивают относительный вес подарков только внутри розыгрыша, когда подарок уже выпал.

🎟️ <b>Как получить билет?</b>
Пригласи нового участника по своей личной ссылке из команды /invite. Когда новый человек вступит в наш канал именно по твоей ссылке, ты получишь один билет. Повторные вступления не дают дополнительные билеты, а самому себе приглашение засчитать нельзя.

🎁 <b>Какие подарки бывают?</b>
🧸 Мишка
❤️ Сердце
🌹 Роза
🎁 Сюрприз
💍 Золотое кольцо
💎 Бриллиант
💐 Букет цветов
🎂 Торт
✨ NFT-подарок

У разных подарков разные базовые веса, поэтому шанс каждого подарка отличается. Посмотреть актуальные шансы с учётом своих бонусов можно командой /gifts.

👥 <b>Реферальные бонусы</b>
За каждого приглашённого участника начисляется временный бонус к весам подарков:
• обычные подарки: +0,01% за активного приглашённого;
• редкие подарки: +0,02% за активного приглашённого;
• NFT-подарок: +0,10% за активного приглашённого.

Бонус от каждого приглашённого действует <b>48 часов</b> с момента начисления. После этого он перестаёт учитываться в бонусе, но сам приглашённый остаётся в общей статистике. Бонусы не означают прибавку в процентных пунктах к общему шансу выиграть любой подарок.

📢 <b>Где появляются выигрыши?</b>
Сообщения о выигрышах бот отправляет в привязанный к каналу чат обсуждений и пытается закрепить их там. В основной канал сообщения о выигрышах не публикуются. Если чат обсуждений не настроен или у бота нет нужных прав, публикация может не состояться.

📋 <b>Команды участника</b>
/start — открыть эту инструкцию
/invite — получить личную ссылку и приглашать друзей
/roulette — открыть мини-приложение с рулеткой
/stats — посмотреть свои билеты, приглашения и бонусы
/gifts — посмотреть актуальные шансы выпадения подарков

🚀 <b>Большое обновление уже доступно</b>

🏆 /season_top — топ сезона на 30 дней
🎯 /quests — ежедневные задания и награды
🔥 /streak — серия активности и награды за 3, 7, 14 и 30 дней
🎁 /mystery — тайный подарок (одна бесплатная попытка в день)
👤 /profile — твой профиль, билеты, приглашения и статистика
✨ /mybonus — активные бонусы за топ дня и недели
🏆 /top_day и /top_week — лидеры по приглашениям

🏅 <b>Как попасть в топ-1, топ-2 и топ-3?</b>
• <b>Топ дня</b> — приглашай новых людей по своей ссылке /invite. Учитываются подтверждённые приглашения за текущий день. Посмотреть таблицу: /top_day.
• <b>Топ недели</b> — те же подтверждённые приглашения за последние 7 дней. Таблица: /top_week.
• <b>Топ сезона</b> — отдельная таблица сезона длительностью 30 дней. Проверить место: /season_top. Сезонные очки учитываются отдельно; если сезон ещё не запущен, таблица появится после старта.
• Чем больше новых участников действительно вступило по твоей ссылке, тем выше ты поднимаешься в реферальных топах. Нельзя накручивать себя или повторно засчитывать одного человека.
• Победители топов могут получать временные бонусы к шансам — проверить свои активные бонусы можно через /mybonus. Призы топ-3 сезона объявляются отдельно и выдаются владельцем вручную.

🎟️ <b>Важно для новичков</b>
1. Нажми /invite и отправь личную ссылку другу.
2. Когда новый участник вступит в канал по ссылке, тебе начислится билет (во время X2 — два).
3. Используй /roulette: шанс получить подарок остаётся прежним — 25%, шанс ничего не получить — 75%.
4. Выполняй /quests каждый день, чтобы получать билеты и дополнительные попытки /mystery.
5. Для сохранения серии выполняй хотя бы одно ежедневное задание каждый день.

📌 Призы сезона — настоящие Telegram-подарки, их победителям вручает владелец вручную. Результаты случайных розыгрышей не гарантируют редкие подарки.

🍀 Начни с /invite, затем проверь /quests и /profile!"""


@router.message(CommandStart())
async def start_command(message: Message):
    user = message.from_user
    register_user(user.id, user.username)
    if await security_block_notice(message):
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🚀 Что нового готовится?", callback_data="upcoming_update")]])
    await message.answer(START_TEXT, parse_mode=ParseMode.HTML, disable_web_page_preview=True, reply_markup=keyboard)


# =========================
# УПРАВЛЕНИЕ ПРИГЛАШЕНИЯМИ
# =========================
@router.message(Command("invite_off"))
async def invite_off_command(message: Message):
    if not message.from_user or not is_owner(message.from_user.id):
        await message.answer("⛔ Команда доступна только владельцу бота.")
        return
    with connect_db() as db:
        links = db.execute("SELECT link FROM invite_links").fetchall()
        db.execute("UPDATE settings SET value='0' WHERE key='referrals_enabled'")
    revoked = 0
    failed = 0
    for (link,) in links:
        try:
            await bot.revoke_chat_invite_link(chat_id=CHANNEL_ID, invite_link=link)
            revoked += 1
        except Exception:
            failed += 1
            logger.exception("Не удалось отозвать реферальную ссылку")
    with connect_db() as db:
        db.execute("DELETE FROM invite_links")
    await message.answer(
        "⛔ <b>Приглашения отключены.</b>\n"
        "Команда /invite больше не выдаёт ссылки, а начисление билетов за новые вступления остановлено.\n"
        f"Отозвано старых ссылок: {revoked}. Ошибок отзыва: {failed}.",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("invite_on"))
async def invite_on_command(message: Message):
    if not message.from_user or not is_owner(message.from_user.id):
        await message.answer("⛔ Команда доступна только владельцу бота.")
        return
    with connect_db() as db:
        db.execute("UPDATE settings SET value='1' WHERE key='referrals_enabled'")
    await message.answer("✅ Приглашения снова включены. Команда /invite выдаёт новые личные ссылки.")


# =========================
# ЛИЧНАЯ ССЫЛКА
# =========================
@router.message(Command("invite"))
async def invite_command(message: Message):
    if not referrals_enabled():
        await message.answer("⛔ Приглашения временно отключены администрацией. Попробуй позже.")
        return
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
            invite = await bot.create_chat_invite_link(
                chat_id=CHANNEL_ID, name=f"ref-{user.id}", creates_join_request=False            )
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
        "Отправь её другу. Когда новый участник вступит в канал по этой ссылке, ты получишь один билет для попытки в рулетке.\n\n"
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
async def track_referral(event: ChatMemberUpdated):
    if not referrals_enabled():
        return
    if not is_target_channel(event.chat):
        return
    if is_active_member(event.old_chat_member) or not is_active_member(event.new_chat_member):
        return
    invited_user = event.new_chat_member.user
    if invited_user.is_bot:
        return
    if not event.invite_link:
        logger.warning(
            "Новый участник %s вступил в канал без invite_link; реферал не может быть определён. "
            "Проверь права бота на приглашение участников и способ вступления.",
            invited_user.id,
        )
        return
    used_link = event.invite_link.invite_link
    with connect_db() as db:
        row = db.execute("SELECT inviter_id FROM invite_links WHERE link = ?", (used_link,)).fetchone()
        # Резервный поиск по имени ссылки ref-USER_ID на случай, если URL в старой
        # записи базы отличается от URL, который Telegram вернул в обновлении.
        if not row and event.invite_link.name:
            link_name = event.invite_link.name.strip()
            if link_name.startswith("ref-") and link_name[4:].isdigit():
                row = (int(link_name[4:]),)
        if not row:
            logger.warning("Не найдена реферальная ссылка для вступления: %s", used_link)
            return
        inviter_id = row[0]
        if inviter_id == invited_user.id:
            security_event(inviter_id, "self_referral_link", 25, f"попытка засчитать собственную ссылку; user={invited_user.id}")
            return
        # Реферал засчитывается как обычно, но аномальная скорость отмечается для ручной проверки.
        cutoff = utc_timestamp_string(datetime.now(timezone.utc) - timedelta(minutes=10))
        recent = db.execute("SELECT COUNT(*) FROM referrals WHERE inviter_id=? AND joined_at>=?", (inviter_id, cutoff)).fetchone()[0]
        total = credit_referral(db, invited_user.id, inviter_id)
        if total is None:
            return
    referral_quest_done = False
    try:
        referral_quest_done = complete_daily_quest(inviter_id, 'invite', 1)
    except Exception:
        logger.exception("Не удалось обновить задание за приглашение")
    log_action("Новый реферал; начислены билеты", actor_id=invited_user.id, target_id=inviter_id)
    if recent >= 4:
        security_event(inviter_id, "referral_velocity", 20, f"{recent + 1} рефералов за последние 10 минут")
    # Один и тот же пригласивший, получающий необычно много быстрых вступлений,
    # отмечается для проверки; автоматического бана по одному сигналу нет.
    try:
        await bot.send_message(
            inviter_id,
            "🎉 <b>По твоей ссылке вступил новый участник!</b>\n\n"
            f"🎟️ Билет за приглашение начислен. Билетов сейчас: {get_ticket_count(inviter_id)}\n"
            + ("🎯 За задание /quests дополнительно начислено 2 билета!\n" if referral_quest_done else "")
            + f"👥 Всего приглашено: {total}\n"
            f"🎫 Билетов сейчас: {get_ticket_count(inviter_id)}\n\n"
            "Испытай удачу в рулетке командой /roulette.",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        logger.info("Не удалось отправить уведомление о реферале пользователю %s", inviter_id)

    # Дополнительно сообщаем о новом приглашении в привязанную группу обсуждений.
    try:
        discussion_chat_id = await resolve_discussion_group_chat_id()
        if discussion_chat_id is not None:
            invited_name = escape(invited_user.full_name)
            if invited_user.username:
                invited_link = f'<a href="https://t.me/{escape(invited_user.username, quote=True)}">{invited_name}</a>'
            else:
                invited_link = f'<a href="tg://user?id={invited_user.id}">{invited_name}</a>'
            inviter_link = f'<a href="tg://user?id={inviter_id}">пригласившему участнику</a>'
            await bot.send_message(
                discussion_chat_id,
                "👥 <b>Новый участник по приглашению!</b>\n"
                f"Участник: {invited_link}\n"
                f"Пригласил: {inviter_link}\n"
                "🎟️ Билет за приглашение начислен.",
                parse_mode=ParseMode.HTML,
            )
    except Exception:
        logger.exception("Не удалось опубликовать приглашение в группе обсуждений")


# =========================
# ОТПРАВКА РЕЗУЛЬТАТА С ИЗОБРАЖЕНИЕМ
# =========================
async def answer_with_result_image(message: Message, image_name: str, caption: str):
    """Отправляет картинку рядом с main.py; понимает имя как с расширением, так и без."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [image_name]
    if not os.path.splitext(image_name)[1]:
        candidates.extend(image_name + ext for ext in (".jpg", ".jpeg", ".png", ".webp"))
    image_path = next((os.path.join(base_dir, name) for name in candidates
                       if os.path.isfile(os.path.join(base_dir, name))), None)
    if image_path:
        try:
            return await message.answer_photo(
                photo=FSInputFile(image_path),
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            logger.exception("Не удалось отправить изображение %s; отправляю текст", image_path)
    else:
        logger.warning("Изображение %s не найдено рядом с main.py; отправляю текст", image_name)
    return await message.answer(caption, parse_mode=ParseMode.HTML)


# =========================
# ПОПЫТКА / ПОДАРОК
# =========================
@router.message(Command("gift", "roulette", "nftroulette"))
async def gift_command(message: Message):
    user = message.from_user
    register_user(user.id, user.username)
    if await security_block_notice(message):
        return
    url = os.getenv("WEBAPP_URL", "").strip()
    if not url.startswith("https://"):
        await message.answer("⚠️ Рулетка пока не подключена: проверь HTTPS-адрес WEBAPP_URL в настройках запуска.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎰 Открыть рулетку", web_app=WebAppInfo(url=url))
    ]])
    await message.answer(
        "🎰 <b>ABUM РУЛЕТКА</b>\n\n"
        "Один билет — одна попытка. Выбери две зелёные клетки и запусти рулетку. "
        "Подарки и шансы остались прежними.",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


@router.message(Command("nft50"))
async def nft50_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    url = os.getenv("WEBAPP_URL", "").strip()
    if not url.startswith("https://"):
        await message.answer("⚠️ Mini App не подключён: проверь HTTPS-адрес WEBAPP_URL.")
        return
    app_url = url.rstrip("/") + "/nft50"
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎰 Открыть NFT 50/50", web_app=WebAppInfo(url=app_url))
    ]])
    await message.answer(
        "🎰 <b>NFT ROULETTE 50/50</b>\n\n"
        "Введи @username или Telegram ID игрока и запусти рулетку.\n"
        "🟢 50% — NFT\n🔴 50% — ничего",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


# =========================
# НОВЫЕ ФУНКЦИИ ОБНОВЛЕНИЯ
# =========================
def utc_now():
    return datetime.now(timezone.utc)

def today_utc():
    return utc_now().date().isoformat()

def active_season(db):
    now = utc_timestamp_string()
    return db.execute("SELECT id, starts_at, ends_at FROM seasons WHERE status='active' AND starts_at<=? AND ends_at>? ORDER BY id DESC LIMIT 1", (now, now)).fetchone()


def update_streak_for_quest(db, user_id, day):
    row = db.execute("SELECT last_day,streak,best_streak FROM user_streaks WHERE user_id=?", (user_id,)).fetchone()
    last, streak, best = row or (None, 0, 0)
    if last == day:
        return
    yesterday = (datetime.fromisoformat(day).date() - timedelta(days=1)).isoformat()
    streak = streak + 1 if last == yesterday else 1
    best = max(best, streak)
    db.execute("INSERT INTO user_streaks(user_id,last_day,streak,best_streak) VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET last_day=excluded.last_day,streak=excluded.streak,best_streak=excluded.best_streak", (user_id,day,streak,best))
    rewards = {3:1, 7:3, 14:5, 30:10}
    for milestone, tickets in rewards.items():
        if streak >= milestone:
            cur = db.execute("INSERT OR IGNORE INTO streak_rewards(user_id,milestone,rewarded_at) VALUES(?,?,?)", (user_id,milestone,utc_timestamp_string()))
            if cur.rowcount:
                db.execute("UPDATE users SET tickets=tickets+? WHERE user_id=?", (tickets,user_id))
                db.execute("INSERT INTO activity_logs(actor_id,target_id,action) VALUES(NULL,?,?)", (user_id, f"Награда серии {milestone} дней: +{tickets} билетов"))


def complete_daily_quest(user_id, quest_key, amount=1):
    day = today_utc()
    rewards = {'gift': (1, 1), 'chat': (20, 2), 'invite': (1, 2)}
    target, tickets = rewards[quest_key]
    with connect_db() as db:
        db.execute("INSERT OR IGNORE INTO daily_quest_progress(user_id,day,quest_key,progress,claimed) VALUES(?,?,?,0,0)", (user_id,day,quest_key))
        row = db.execute("SELECT progress,claimed FROM daily_quest_progress WHERE user_id=? AND day=? AND quest_key=?", (user_id,day,quest_key)).fetchone()        progress, claimed = row
        if claimed:
            return False
        progress = min(target, progress + amount)
        db.execute("UPDATE daily_quest_progress SET progress=? WHERE user_id=? AND day=? AND quest_key=?", (progress,user_id,day,quest_key))
        if progress >= target:
            db.execute("UPDATE daily_quest_progress SET claimed=1 WHERE user_id=? AND day=? AND quest_key=?", (user_id,day,quest_key))
            db.execute("UPDATE users SET tickets=tickets+? WHERE user_id=?", (tickets,user_id))
            if quest_key == 'chat':
                db.execute("INSERT INTO mystery_attempts(user_id,day,source,used) VALUES(?,?,'quest',0)", (user_id,day))
            update_streak_for_quest(db,user_id,day)
            db.execute("INSERT INTO activity_logs(actor_id,target_id,action) VALUES(NULL,?,?)", (user_id, f"Ежедневное задание {quest_key}: награда +{tickets} билетов"))
            return True
    return False

@router.callback_query(F.data == "upcoming_update")
async def upcoming_update_callback(query: CallbackQuery):
    text = ("🚀 <b>Что готовится к обновлению?</b>\n\n"
            "🏆 Сезоны на 30 дней и таблица лидеров\n"
            "🎯 Ежедневные задания за активность\n"
            "🔥 Серии активности и награды за достижения\n"
            "🎁 Тайный подарок: бесплатная попытка каждый день и дополнительные попытки за задания\n"
            "👤 Профиль и статистика участника\n\n"
            "Призы сезона — настоящие Telegram-подарки, которые владелец будет вручать победителям вручную.\n\n"
            "Команды уже доступны: /quests, /streak, /mystery, /profile, /season_top. Следите за новостями о новых сезонах и призах!")
    if query.message:
        await query.message.answer(text, parse_mode=ParseMode.HTML)
    await query.answer()

@router.message(Command("quests"))
async def quests_command(message: Message):
    uid = message.from_user.id
    register_user(uid, message.from_user.username)
    day = today_utc()
    with connect_db() as db:
        rows = db.execute("SELECT quest_key, progress, claimed FROM daily_quest_progress WHERE user_id=? AND day=? ORDER BY quest_key", (uid, day)).fetchall()
        mystery_extra = db.execute("SELECT COUNT(*) FROM mystery_attempts WHERE user_id=? AND day=? AND source='quest' AND used=0", (uid, day)).fetchone()[0]
    labels = {'gift':'Запустить рулетку один раз — 1 билет', 'chat':'Написать 20 сообщений в чате — 2 билета', 'invite':'Пригласить нового участника — 2 билета'}
    progress = {r[0]:r[1:] for r in rows}
    lines = ["🎯 <b>Ежедневные задания</b>", "Задания обновляются каждый день (UTC)."]
    for key, label in labels.items():
        p, claimed = progress.get(key, (0,0))
        lines.append(f"{'✅' if claimed else '▫️'} {label} — прогресс: {p}")
    lines.append(f"\n🎁 Дополнительных попыток /mystery: {mystery_extra}")
    lines.append("\nНаграды за выполненные задания начисляются автоматически. Серия обновляется при выполнении первого задания за день.")
    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)

@router.message(Command("streak"))
async def streak_command(message: Message):
    uid = message.from_user.id
    register_user(uid, message.from_user.username)
    with connect_db() as db:
        row = db.execute("SELECT last_day, streak, best_streak FROM user_streaks WHERE user_id=?", (uid,)).fetchone()
    last, streak, best = row or (None, 0, 0)
    await message.answer(f"🔥 <b>Серия активности</b>\nТекущая серия: {streak} дн.\nРекорд: {best} дн.\nПоследний зачтённый день: {last or 'пока нет'}\n\nДля сохранения серии выполняй хотя бы одно ежедневное задание каждый день.", parse_mode=ParseMode.HTML)

@router.message(Command("mystery"))
async def mystery_command(message: Message):
    uid = message.from_user.id
    register_user(uid, message.from_user.username)
    day = today_utc()
    with connect_db() as db:
        free_used = db.execute("SELECT COUNT(*) FROM mystery_attempts WHERE user_id=? AND day=? AND source='daily' AND used=1", (uid, day)).fetchone()[0]
        extra = db.execute("SELECT id FROM mystery_attempts WHERE user_id=? AND day=? AND source='quest' AND used=0 ORDER BY id LIMIT 1", (uid, day)).fetchone()
        if not free_used:
            db.execute("INSERT INTO mystery_attempts(user_id,day,source,used) VALUES(?,?, 'daily',1)", (uid,day))
        elif extra:
            db.execute("UPDATE mystery_attempts SET used=1 WHERE id=?", (extra[0],))
        else:
            await message.answer("🎁 Ежедневная попытка уже использована. Выполняй задания в /quests, чтобы получать дополнительные попытки.")
            return
    # 90% — ничего. Только оставшиеся 10% запускают отдельный взвешенный пул подарков.
    if random.random() >= 0.10:
        await message.answer(
            "🎁 <b>Тайный подарок</b>\n\n"
            "В этот раз ничего не выпало 😔\n"
            "Попробуй снова завтра или выполни задания в /quests, чтобы получить дополнительную попытку!",
            parse_mode=ParseMode.HTML,
        )
        return

    # Внутри 10% шанса обычные подарки выпадают чаще, редкие — значительно реже.
    # NFT специально оставлен почти недостижимым относительно обычных подарков.
    pool = [
        ("teddy", "🧸 Мишка", 100),
        ("heart", "❤️ Сердце", 100),
        ("rose", "🌹 Роза", 35),
        ("mystery", "🎁 Подарок", 30),
        ("cake", "🎂 Торт", 12),
        ("bottle", "🍾 Шампанское", 10),
        ("bouquet", "💐 Букет", 10),
        ("rocket", "🚀 Ракета", 8),
        ("ring", "💍 Кольцо", 2),
        ("diamond", "💎 Алмаз", 2),
        ("cup", "🏆 Кубок", 1),
        ("nft", "✨ NFT", 0.01),
    ]
    key, name, weight = random.choices(pool, weights=[x[2] for x in pool], k=1)[0]
    with connect_db() as db:
        db.execute("INSERT INTO mystery_wins(user_id,gift_key,gift_name,won_at) VALUES(?,?,?,?)", (uid,key,name,utc_timestamp_string()))
    win_text = (
        f"🎁 <b>Тайный подарок</b>\n\nТебе выпало: {name}\n\n"
        "Шанс получить подарок в /mystery — 10%. Мишка и сердце встречаются чаще, "
        "а редкие подарки и NFT имеют очень низкий шанс."
    )
    await message.answer(win_text, parse_mode=ParseMode.HTML)

    # Публикуем выигрыш в привязанном чате обсуждений и закрепляем его.
    # Изображение mystery_win.png нужно положить рядом с main.py в Replit.
    discussion_chat_id = await resolve_discussion_group_chat_id()
    if discussion_chat_id is not None:
        winner = message.from_user
        winner_name = escape(winner.full_name)
        if winner.username:
            winner_link = f'<a href="https://t.me/{escape(winner.username, quote=True)}">{winner_name}</a>'
        else:
            winner_link = f'<a href="tg://user?id={winner.id}">{winner_name}</a>'
        public_text = f"🎉 <b>Выигрыш в /mystery!</b>\nПобедитель: {winner_link}\nПодарок: {name}"
        try:
            image_path = os.path.join(os.path.dirname(__file__), "mystery_win.png")
            if os.path.exists(image_path):
                sent = await bot.send_photo(
                    chat_id=discussion_chat_id,
                    photo=FSInputFile(image_path),
                    caption=public_text,
                    parse_mode=ParseMode.HTML,
                )
            else:
                sent = await bot.send_message(
                    chat_id=discussion_chat_id, text=public_text, parse_mode=ParseMode.HTML
                )
            await bot.pin_chat_message(
                chat_id=discussion_chat_id, message_id=sent.message_id, disable_notification=True
            )
        except Exception:
            logger.exception("Не удалось опубликовать или закрепить выигрыш /mystery")

@router.message(Command("profile"))
async def profile_command(message: Message):
    uid = message.from_user.id
    register_user(uid, message.from_user.username)
    with connect_db() as db:
        refs = db.execute("SELECT COUNT(*) FROM referrals WHERE inviter_id=?", (uid,)).fetchone()[0]
        wins = db.execute("SELECT COUNT(*) FROM wins WHERE user_id=?", (uid,)).fetchone()[0]
        mystery_wins = db.execute("SELECT COUNT(*) FROM mystery_wins WHERE user_id=?", (uid,)).fetchone()[0]
        season = active_season(db)
        place = "сезон не запущен"
        if season:
            rank = db.execute("SELECT COUNT(*)+1 FROM season_scores WHERE season_id=? AND score>(SELECT COALESCE(score,0) FROM season_scores WHERE season_id=? AND user_id=?)", (season[0],season[0],uid)).fetchone()[0]
            score = db.execute("SELECT score FROM season_scores WHERE season_id=? AND user_id=?", (season[0],uid)).fetchone()
            place = f"#{rank}, очков: {score[0] if score else 0}"
        streak = db.execute("SELECT streak,best_streak FROM user_streaks WHERE user_id=?", (uid,)).fetchone() or (0,0)
    await message.answer(
        "👤 <b>Твой профиль</b>\n\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"🎟️ Билеты: <b>{get_ticket_count(uid)}</b>\n"
        f"👥 Приглашено: <b>{refs}</b>\n"
        f"🎁 Выигрыши в рулетке: <b>{wins}</b>\n"
        f"🎲 Выигрыши /mystery: <b>{mystery_wins}</b>\n"
        f"🔥 Серия: <b>{streak[0]}</b> дн. (рекорд: {streak[1]})\n"
        f"🏆 Место в сезоне: <b>{escape(place)}</b>\n\n"
        "Полезное: /invite · /roulette · /quests · /streak · /mystery · /season_top",
        parse_mode=ParseMode.HTML)


@router.message(Command("mybonus"))
async def mybonus_command(message: Message):
    uid = message.from_user.id
    now = utc_timestamp_string()
    with connect_db() as db:
        rows = db.execute("SELECT source,gift_chance,chat_chance,ends_at FROM user_bonus_periods WHERE user_id=? AND starts_at<=? AND ends_at>? ORDER BY gift_chance DESC, chat_chance DESC", (uid,now,now)).fetchall()
    if not rows:
        await message.answer("✨ Сейчас активных бонусов за топ дня/недели нет.")
        return
    best = max(rows, key=lambda r:(r[1],r[2]))
    await message.answer(f"✨ <b>Твой бонус</b>\nИсточник: {escape(best[0])}\nК шансу /gift: +{best[1]:g} п.п.\nК активности в чате: +{best[2]:g} п.п.\nДействует до: {escape(best[3])}\n\nБонусы топа не складываются: применяется только самый высокий активный.", parse_mode=ParseMode.HTML)

@router.message(Command("top_day"))
async def top_day_command(message: Message):
    day = today_utc()
    with connect_db() as db:
        rows = db.execute("SELECT u.user_id,u.username,COUNT(r.referred_id) n FROM users u LEFT JOIN referrals r ON r.inviter_id=u.user_id AND substr(r.joined_at,1,10)=? GROUP BY u.user_id ORDER BY n DESC LIMIT 10", (day,)).fetchall()
    lines=["🏆 <b>Топ дня по приглашениям</b>"]
    lines += [f"{i}. {('@'+escape(u)) if u else f'ID {uid}'} — {n}" for i,(uid,u,n) in enumerate(rows,1)]
    await message.answer("\n".join(lines),parse_mode=ParseMode.HTML)

@router.message(Command("top_week"))
async def top_week_command(message: Message):
    since=(utc_now()-timedelta(days=7)).date().isoformat()
    with connect_db() as db:
        rows=db.execute("SELECT u.user_id,u.username,COUNT(r.referred_id) n FROM users u LEFT JOIN referrals r ON r.inviter_id=u.user_id AND r.joined_at>=? GROUP BY u.user_id ORDER BY n DESC LIMIT 10",(since,)).fetchall()
    lines=["🏆 <b>Топ недели по приглашениям</b>"]
    lines += [f"{i}. {('@'+escape(u)) if u else f'ID {uid}'} — {n}" for i,(uid,u,n) in enumerate(rows,1)]
    await message.answer("\n".join(lines),parse_mode=ParseMode.HTML)

@router.message(Command("season_top"))
async def season_top_command(message: Message):
    with connect_db() as db:
        season=active_season(db)
        if not season:
            await message.answer("🏆 Сезоны пока не запущены. Следите за новостями!")
            return
        rows=db.execute("SELECT s.user_id,u.username,s.score FROM season_scores s LEFT JOIN users u ON u.user_id=s.user_id WHERE s.season_id=? ORDER BY s.score DESC LIMIT 10",(season[0],)).fetchall()
    lines=["🏆 <b>Топ сезона</b>"]
    lines += [f"{i}. {('@'+escape(u)) if u else f'ID {uid}'} — {score}" for i,(uid,u,score) in enumerate(rows,1)]
    await message.answer("\n".join(lines),parse_mode=ParseMode.HTML)

@router.message(Command("event_x2"))
async def event_x2_command(message: Message):
    if not is_owner(message.from_user.id):
        await message.answer("⛔ Команда доступна только владельцу.")
        return
    parts=(message.text or '').split()
    if len(parts)!=2 or not parts[1].isdigit() or not 1<=int(parts[1])<=720:
        await message.answer("Формат: /event_x2 48 (длительность в часах, максимум 720)")
        return
    end=utc_timestamp_string(utc_now()+timedelta(hours=int(parts[1])))
    with connect_db() as db:
        db.execute("INSERT INTO bot_events(event_key,value) VALUES('x2_tickets_end',?) ON CONFLICT(event_key) DO UPDATE SET value=excluded.value",(end,))
    log_action(f"Запущено событие X2 билетов на {parts[1]} ч.",actor_id=message.from_user.id)
    await message.answer(f"✅ Событие X2 билетов включено до {escape(end)} UTC.")

@router.message(Command("season_start"))
async def season_start_command(message: Message):
    if not is_owner(message.from_user.id):
        await message.answer("⛔ Команда доступна только владельцу.")
        return
    now=utc_now(); end=now+timedelta(days=30)
    with connect_db() as db:
        db.execute("UPDATE seasons SET status='closed' WHERE status='active'")
        cur=db.execute("INSERT INTO seasons(starts_at,ends_at,status) VALUES(?,?, 'active')",(utc_timestamp_string(now),utc_timestamp_string(end)))
    await message.answer(f"🏆 Сезон #{cur.lastrowid} запущен на 30 дней. Завершение: {end.isoformat()}\nПризы топ-3 нужно вручить вручную и отметить в журнале.")

# =========================
# СТАТИСТИКА
# =========================
@router.message(Command("stats"))
async def stats_command(message: Message):
    user_id = message.from_user.id
    register_user(user_id, message.from_user.username)
    referrals = get_referral_count(user_id)
    active_referrals = get_active_referral_count(user_id)
    bonus_multiplier = get_bonus_multiplier()
    tickets = get_ticket_count(user_id)
    with connect_db() as db:
        wins_count = db.execute("SELECT COUNT(*) FROM wins WHERE user_id = ?", (user_id,)).fetchone()[0]
    await message.answer(
        "📊 <b>Твоя статистика</b>\n\n"
        f"👥 Всего приглашено: {referrals}\n"
        f"⚡ Приглашений, дающих бонус сейчас: {active_referrals}\n"        f"🎟️ Билетов доступно: {tickets}\n"
        f"🎁 Выигрышей записано: {wins_count}\n\n"
        "📈 <b>Текущие бонусы к весам подарков</b>\n"
        f"Обычные подарки: +{active_referrals * BOOST_COMMON_PERCENT * bonus_multiplier:.2f}%\n"
        f"Редкие подарки: +{active_referrals * BOOST_RARE_PERCENT * bonus_multiplier:.2f}%\n"
        f"NFT-подарок: +{active_referrals * BOOST_NFT_PERCENT * bonus_multiplier:.2f}%\n\n"
        "Каждый бонус действует 48 часов после начисления. Эти значения влияют на относительные веса подарков, а не прибавляются напрямую к общему шансу 25%.\n\n"
        "Твоя ссылка: /invite\nАктуальные шансы: /gifts",
        parse_mode=ParseMode.HTML,
    )


# =========================
# ШАНСЫ ПОДАРКОВ
# =========================
@router.message(Command("gifts"))
async def gifts_command(message: Message):
    user_id = message.from_user.id
    register_user(user_id, message.from_user.username)
    total_referrals, active_referrals, gifts = get_current_gift_weights(user_id)
    total_weight = math.fsum(item[2] for item in gifts)
    if total_weight <= 0:
        await message.answer("⚠️ Сейчас не удалось рассчитать шансы подарков. Сообщи администратору.")
        return

    lines = [
        "🎟️ <b>Рулетка /roulette</b>",
        "Шанс получить любой подарок: <b>25%</b>",
        "Шанс ничего не получить: <b>75%</b>",
    ]
    for _key, name, weight, _is_rare, _boost in gifts:
        actual_chance = GIFT_PROBABILITY * weight / total_weight * 100
        lines.append(f"{escape(name)} — <b>{actual_chance:.4f}%</b> на одну попытку")

    random_total = math.fsum(item[2] for item in RANDOM_DROP_GIFTS)
    lines.extend(["", "🎁 <b>Случайный подарок в чате</b>",
                  "Шансы ниже — среди всех возможных случайных подарков:"])
    for _key, name, weight in RANDOM_DROP_GIFTS:
        lines.append(f"{escape(name)} — <b>{weight / random_total * 100:.4f}%</b>")

    activity_total = math.fsum(item[2] for item in CHAT_ACTIVITY_GIFTS)
    lines.extend(["", "💬 <b>Подарок за активность в чате</b>",
                  f"Общий шанс срабатывания на обычное сообщение: <b>{CHAT_ACTIVITY_CHANCE * 100:.2f}%</b>",
                  "Шанс конкретного подарка при срабатывании:"])
    for _key, name, weight in CHAT_ACTIVITY_GIFTS:
        conditional = weight / activity_total * 100
        per_message = CHAT_ACTIVITY_CHANCE * conditional
        lines.append(f"{escape(name)} — <b>{conditional:.5f}%</b> при срабатывании (≈ {per_message:.5f}% на сообщение)")

    lines.extend([
        "", "🎮 <b>Игра «Последний комментарий»</b>",
        "Побеждает автор последнего комментария, если его не перебьют в течение <b>3 минуты</b>.",
        "", f"👥 Всего приглашено: {total_referrals}",
        f"⚡ Активных приглашений для бонуса: {active_referrals}",
        "Бонусы за приглашения действуют 48 часов. Шансы рулетки учитывают общий шанс выпадения подарка 25%."
    ])
    await message.answer("🍀 <b>Шансы всех событий</b>\n\n" + "\n".join(lines), parse_mode=ParseMode.HTML)


# =========================
# АДМИНИСТРАТОР
# =========================
@router.message(Command("admin", "admins"))
async def admin_command(message: Message):
    # Модератор, который не является админом, видит только свою панель.
    # Админская панель и команды настроек доступны исключительно администраторам.
    if not is_admin(message.from_user.id):
        if is_moderator(message.from_user.id):
            await message.answer(
                "🛡️ <b>Панель модератора</b>\n\n"
                "🎟️ Выдать билеты: <code>/give_ticket ID/@username 5</code>\n"
                "➖ Снять билеты: <code>/remove_ticket ID/@username 1</code>\n\n"
                "📨 Жалобы: /cases · открыть обращение: /case_view ID\n"
                "Ответить на жалобу: /case_resolve ID текст\nОтклонить: /case_reject ID причина\n"
                "Другие административные функции вам недоступны.",
                parse_mode=ParseMode.HTML,
            )
        else:
            await message.answer("⛔ Эта команда доступна только команде управления ботом.")
        return
    owner_note = "\n👑 Владелец: /giveadmin и /removeadmin" if is_owner(message.from_user.id) else ""
    enabled = gifts_enabled()
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔴 Отключить подарки", callback_data="gift_toggle_off"),
        InlineKeyboardButton(text="🟢 Включить подарки", callback_data="gift_toggle_on"),
    ]])
    await message.answer(
        "🛠️ <b>Панель администратора</b>\n\n"
        + ("🟢 Выпадение подарков: включено" if enabled else "🔴 Выпадение подарков: отключено") + "\n\n"
        "/cases — список жалоб и обращений\n"
        "/case_view ID — открыть обращение\n"
        "/case_resolve ID ответ — ответить/закрыть обращение\n"
        "/case_reject ID причина — отклонить обращение\n"
        "/logs [ID/@username] — журнал действий с перелистыванием\n"
        "/logs_user ID/@username — ссылки, приглашённые аккаунты и история действий\n"
        "/user ID/@username — карточка участника\n"
        "/user_reset ID/@username — сброс билетов/выигрышей/аккаунта\n"
        "/suspects — список подозрительных аккаунтов\n"
        "/security ID — профиль риска и события\n"
        "/security_block ID причина — ограничить функции бота\n"
        "/security_clear ID — снять ограничение и очистить риск\n"
        "/give_ticket ID/@username 5 — выдать 5 билетов\n"
        "/remove_ticket ID/@username 1 — убрать билеты (по умолчанию 1)\n"
        "/addmod ID/@username — назначить модератора (только админы)\n"
        "/removemod ID/@username — снять модератора (только админы)\n"
        "/testticket — выдать себе тестовый билет (только админы)\n"
        "🏆 <b>Топы и сезоны</b>\n"
        "/top_day — топ приглашений за день\n"
        "/top_week — топ приглашений за 7 дней\n"
        "/season_top — топ текущего сезона\n"
        "/season_start — запустить новый сезон на 30 дней (владелец)\n"
        "🎉 <b>События</b>\n"
        "/event_x2 48 — включить X2 билетов за приглашения на 48 часов (владелец)\n"
        "📊 /mybonus — проверить активный бонус за топ\n"
        "/play_game — включить игру «Последний комментарий»\n"
        "/gamechat_notplay @username или ID — исключить из перебива\n"
        "/stop_game — выключить игру и таймер\n"
        "/random_play — включить случайные выпадения подарков\n"
        "/random_stop — выключить случайные выпадения подарков\n"
        "/random_now — немедленно вызвать случайный подарок\n"
        "/Start_Chat — включить мишку за активность (1%)\n"
        "/Stop_Chat — выключить мишку за активность\n"
        "/stats — личная статистика\n"
        "/setweight nft 1 — изменить вес подарка\n"
        "/setbonus 0.5 — изменить множитель бонусов\n\n"
        "<b>Ключи подарков:</b> teddy, heart, rose, mystery, ring, diamond, bouquet, cake, nft"
        + owner_note,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )


@router.callback_query(lambda query: query.data in {"gift_toggle_off", "gift_toggle_on"})
async def gift_toggle_callback(query: CallbackQuery):
    if not query.from_user or not is_admin(query.from_user.id):
        await query.answer("⛔ Нет доступа.", show_alert=True)
        return
    enabled = query.data == "gift_toggle_on"
    set_gifts_enabled(enabled, actor_id=query.from_user.id)
    state = "🟢 Выпадение подарков включено. Обычные шансы восстановлены." if enabled else "🔴 Выпадение подарков отключено. Сейчас всегда выпадает ничего."
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔴 Отключить подарки", callback_data="gift_toggle_off"),
        InlineKeyboardButton(text="🟢 Включить подарки", callback_data="gift_toggle_on"),
    ]])
    await query.answer("Настройка сохранена")
    if query.message:
        await query.message.edit_reply_markup(reply_markup=keyboard)
        await query.message.answer(state)


def build_logs_page(page: int, page_size: int = 10, target_id=None):
    page = max(0, page)
    where = "WHERE target_id = ? OR actor_id = ?" if target_id is not None else ""
    params = (target_id, target_id, page_size, page * page_size) if target_id is not None else (page_size, page * page_size)
    with connect_db() as db:
        rows = db.execute(
            f"SELECT id, actor_id, target_id, action, created_at FROM activity_logs {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            params,
        ).fetchall()
        count_query = f"SELECT COUNT(*) FROM activity_logs {where}"
        count_params = (target_id, target_id) if target_id is not None else ()
        total = db.execute(count_query, count_params).fetchone()[0]
    return rows, total


def logs_keyboard(page: int, total: int, page_size: int = 10, target_id=None):
    last_page = max(0, (total - 1) // page_size)
    prefix = f"logs:{target_id if target_id is not None else 'all'}"
    buttons = []
    if page > 0:
        buttons.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"{prefix}:{page-1}"))
    buttons.append(InlineKeyboardButton(text=f"{page+1}/{last_page+1}", callback_data="logs:noop:0"))
    if page < last_page:
        buttons.append(InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"{prefix}:{page+1}"))
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


def format_logs_page(rows, page, total, page_size=10, target_id=None):
    title = "📋 <b>Журнал действий</b>"
    if target_id is not None:
        title += f"\nФильтр по ID: <code>{target_id}</code>"
    lines = [title, f"Записей: {total}"]
    for _id, actor_id, target, action, created_at in rows:
        who = f"ID {actor_id}" if actor_id else "Система"
        target_text = f" → ID {target}" if target else ""
        lines.append(f"\n<code>#{_id} · {escape(str(created_at))}</code>\n{escape(who + target_text)}: {escape(action)}")
    return "\n".join(lines)


@router.message(Command("logs"))
async def logs_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администратору.")
        return
    parts = (message.text or "").split()
    target_id = None
    if len(parts) > 2:
        await message.answer("Формат: /logs [ID/@username]\nПримеры: /logs 123456789 или /logs @username")
        return
    if len(parts) == 2:
        target = resolve_ticket_target(parts[1])
        if not target:
            await message.answer("Пользователь не найден. Формат: /logs [ID/@username]")
            return
        target_id = target[0]
    rows, total = build_logs_page(0, target_id=target_id)
    if not rows:
        await message.answer("📭 Записей не найдено.")
        return
    await message.answer(
        format_logs_page(rows, 0, total, target_id=target_id),
        parse_mode=ParseMode.HTML,
        reply_markup=logs_keyboard(0, total, target_id=target_id),
    )


@router.callback_query(lambda q: q.data and q.data.startswith("logs:"))
async def logs_page_callback(query: CallbackQuery):
    if not query.from_user or not is_admin(query.from_user.id):
        await query.answer("⛔ Нет доступа.", show_alert=True)
        return
    parts = query.data.split(":")
    if len(parts) != 3:
        await query.answer()
        return
    if parts[1] == "noop":
        await query.answer()
        return
    try:
        target_id = None if parts[1] == "all" else int(parts[1])
        page = max(0, int(parts[2]))
    except ValueError:
        await query.answer("Некорректная страница.")
        return
    rows, total = build_logs_page(page, target_id=target_id)
    if not rows and page > 0:
        page = max(0, (total - 1) // 10)
        rows, total = build_logs_page(page, target_id=target_id)
    if query.message:
        await query.message.edit_text(
            format_logs_page(rows, page, total, target_id=target_id),
            parse_mode=ParseMode.HTML,
            reply_markup=logs_keyboard(page, total, target_id=target_id) if rows else None,
        )
    await query.answer()


@router.message(Command("suspects"))
async def suspects_command(message: Message):
    if not is_admin(message.from_user.id):        await message.answer("⛔ Только для администраторов.")
        return
    with connect_db() as db:
        rows = db.execute("""SELECT s.user_id, u.username, s.risk_score, s.status, s.reason, s.updated_at
                            FROM security_profiles s LEFT JOIN users u ON u.user_id=s.user_id
                            WHERE s.status!='clear' ORDER BY CASE s.status WHEN 'blocked' THEN 0 ELSE 1 END, s.risk_score DESC, s.updated_at DESC LIMIT 30""").fetchall()
    if not rows:
        await message.answer("✅ Подозрительных профилей пока нет.")
        return
    lines=["🛡 <b>Анти-мультиаккаунт: очередь проверки</b>", "Баллы — сигнал для проверки, не доказательство."]
    for uid, username, score, status, reason, updated in rows:
        lines.append(f"\n• <code>{uid}</code> @{escape(username or 'нет_username')} — <b>{score}/100</b> · {escape(status)}\n  {escape((reason or 'Без причины')[:120])}")
    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)


@router.message(Command("security"))
async def security_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Только для администраторов.")
        return
    parts=(message.text or "").split()
    if len(parts)!=2 or not parts[1].lstrip('-').isdigit():
        await message.answer("Формат: /security ID")
        return
    uid=int(parts[1]); score,status,reason,updated=security_profile(uid)
    with connect_db() as db:
        events=db.execute("SELECT event_type,points,details,created_at FROM security_events WHERE user_id=? ORDER BY id DESC LIMIT 10",(uid,)).fetchall()
        refs=db.execute("SELECT COUNT(*) FROM referrals WHERE inviter_id=?",(uid,)).fetchone()[0]
        tickets=db.execute("SELECT tickets FROM users WHERE user_id=?",(uid,)).fetchone()
    lines=[f"🛡 <b>Профиль безопасности</b>\nID: <code>{uid}</code>\nРиск: <b>{score}/100</b>\nСтатус: <b>{escape(status)}</b>\nПричина: {escape(reason or '—')}\nРефералов: {refs} · Билетов: {tickets[0] if tickets else 0}","\n<b>Последние события:</b>"]
    lines += [f"• {escape(t)} (+{pts}) — {escape(d or '')} · {escape(dt)}" for t,pts,d,dt in events]
    if not events: lines.append("Событий нет.")
    lines.append("\nКоманды: /security_block ID причина · /security_clear ID")
    await message.answer("\n".join(lines),parse_mode=ParseMode.HTML)


@router.message(Command("security_block"))
async def security_block_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Только для администраторов."); return
    parts=(message.text or "").split(maxsplit=2)
    if len(parts)<2 or not parts[1].lstrip('-').isdigit():
        await message.answer("Формат: /security_block ID причина"); return
    uid=int(parts[1]); reason=parts[2] if len(parts)>2 else "Ручное ограничение: требуется проверка"
    with connect_db() as db:
        db.execute("""INSERT INTO security_profiles(user_id,risk_score,status,reason,updated_at,updated_by)
                      VALUES(?,100,'blocked',?,CURRENT_TIMESTAMP,?)
                      ON CONFLICT(user_id) DO UPDATE SET status='blocked',risk_score=MAX(100,security_profiles.risk_score),reason=excluded.reason,updated_at=CURRENT_TIMESTAMP,updated_by=excluded.updated_by""",(uid,reason,message.from_user.id))
    log_action(f"Анти-мультиаккаунт: ограничен доступ; причина: {reason}",actor_id=message.from_user.id,target_id=uid)
    await message.answer(f"⛔ Для ID <code>{uid}</code> отключены /start, /invite и /roulette. Это ограничение только внутри бота; Telegram-аккаунт или канал оно не блокирует.",parse_mode=ParseMode.HTML)


@router.message(Command("security_clear"))
async def security_clear_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Только для администраторов."); return
    parts=(message.text or "").split()
    if len(parts)!=2 or not parts[1].lstrip('-').isdigit():
        await message.answer("Формат: /security_clear ID"); return
    uid=int(parts[1])
    with connect_db() as db:
        db.execute("""INSERT INTO security_profiles(user_id,risk_score,status,reason,updated_at,updated_by)
                      VALUES(?,0,'clear',NULL,CURRENT_TIMESTAMP,?)
                      ON CONFLICT(user_id) DO UPDATE SET risk_score=0,status='clear',reason=NULL,updated_at=CURRENT_TIMESTAMP,updated_by=excluded.updated_by""",(uid,message.from_user.id))
    log_action("Анти-мультиаккаунт: ограничение снято",actor_id=message.from_user.id,target_id=uid)
    await message.answer(f"✅ Ограничение для ID <code>{uid}</code> снято. История событий сохранена.",parse_mode=ParseMode.HTML)


@router.message(Command("logs_user"))
async def logs_user_command(message: Message):
    """Admin report: user's invite link, everyone credited through it, and related action/security logs."""
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администратору.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("Формат: /logs_user ID или /logs_user @username")
        return
    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Пользователь не найден в базе бота. Попробуй указать Telegram ID.")
        return
    uid, username = target
    with connect_db() as db:
        invite_row = db.execute("SELECT link FROM invite_links WHERE inviter_id=?", (uid,)).fetchone()
        referral_rows = db.execute(
            "SELECT r.referred_id, r.joined_at, u.username, u.tickets FROM referrals r "
            "LEFT JOIN users u ON u.user_id=r.referred_id WHERE r.inviter_id=? ORDER BY r.joined_at DESC LIMIT 50",
            (uid,),
        ).fetchall()
        logs = db.execute(
            "SELECT id, actor_id, target_id, action, created_at FROM activity_logs "
            "WHERE actor_id=? OR target_id=? ORDER BY id DESC LIMIT 15", (uid, uid)
        ).fetchall()
        security = db.execute(
            "SELECT event_type, points, details, created_at FROM security_events WHERE user_id=? ORDER BY id DESC LIMIT 10",
            (uid,),
        ).fetchall()
        all_referrals = db.execute("SELECT COUNT(*) FROM referrals WHERE inviter_id=?", (uid,)).fetchone()[0]
    link = invite_row[0] if invite_row else None
    name = f"@{escape(username)}" if username else "не указан"
    lines = [
        "🧾 <b>История пользователя и реферальных ссылок</b>",
        f"👤 Пользователь: {name}", f"🆔 ID: <code>{uid}</code>",
        f"🔗 Личная ссылка: {('<code>' + escape(link) + '</code>') if link else 'не найдена в базе'}",
        f"👥 Всего засчитано приглашений: <b>{all_referrals}</b>",
        "\n<b>Кто заходил по ссылке</b> (последние 50):"
    ]
    if referral_rows:
        for rid, joined, ref_username, tickets in referral_rows:
            ref_name = f"@{escape(ref_username)}" if ref_username else "username не сохранён"
            lines.append(f"• <code>{rid}</code> ({ref_name}) — {escape(str(joined))}; билетов сейчас: {tickets if tickets is not None else 0}")
    else:
        lines.append("Пока нет засчитанных рефералов.")
    lines.append("\n<b>Последние действия</b> (до 15):")
    if logs:
        for lid, actor, target_id, action, created in logs:
            lines.append(f"• #{lid} · {escape(str(created))}: {escape('ID ' + str(actor) if actor else 'Система')}{(' → ID ' + str(target_id)) if target_id else ''} — {escape(action)}")
    else:
        lines.append("Записей действий нет.")
    lines.append("\n<b>Анти-мультиаккаунт события</b> (до 10):")
    if security:
        for event, points, details, created in security:
            lines.append(f"• {escape(str(created))} — {escape(event)} (+{points}): {escape(details or '')}")
    else:
        lines.append("Подозрительных событий нет.")
    lines.append("\nВажно: здесь показаны только аккаунты, чьи приглашения бот засчитал. Telegram не сообщает IP или владельца аккаунта.")
    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML, disable_web_page_preview=True)


@router.message(Command("user"))
async def user_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администратору.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("Формат: /user ID или /user @username")
        return
    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Пользователь не найден. Для поиска по @username он должен быть зарегистрирован в боте.")
        return
    target_id, resolved_username = target
    with connect_db() as db:
        user = db.execute("SELECT username, tickets FROM users WHERE user_id = ?", (target_id,)).fetchone()
        referrals = db.execute("SELECT COUNT(*) FROM referrals WHERE inviter_id = ?", (target_id,)).fetchone()[0]
        active_referrals = get_active_referral_count(target_id)
        wins = db.execute("SELECT COUNT(*) FROM wins WHERE user_id = ?", (target_id,)).fetchone()[0]
        recent = db.execute("SELECT gift_name, won_at FROM wins WHERE user_id = ? ORDER BY id DESC LIMIT 5", (target_id,)).fetchall()
        referral_rows = db.execute("SELECT referred_id, joined_at FROM referrals WHERE inviter_id = ? ORDER BY joined_at DESC LIMIT 5", (target_id,)).fetchall()
        logs_count = db.execute("SELECT COUNT(*) FROM activity_logs WHERE target_id = ? OR actor_id = ?", (target_id, target_id)).fetchone()[0]
        invite = db.execute("SELECT link FROM invite_links WHERE inviter_id = ?", (target_id,)).fetchone()
        moderator = db.execute("SELECT 1 FROM bot_moderators WHERE user_id = ?", (target_id,)).fetchone() is not None
        admin = is_admin(target_id)
    if not user:
        await message.answer("Пользователь ещё не зарегистрирован в боте.")
        return
    username, tickets = user
    recent_text = "\n".join(f"• {escape(name)} — {escape(str(when))}" for name, when in recent) or "Побед пока нет"
    referrals_text = "\n".join(f"• <code>{rid}</code> — {escape(str(when))}" for rid, when in referral_rows) or "Приглашений пока нет"
    role = "👑 Администратор" if admin else ("🛡️ Модератор" if moderator else "Участник")
    await message.answer(
        f"👤 <b>Карточка пользователя</b>\n"
        f"🆔 ID: <code>{target_id}</code>\n"
        f"🔗 Username: {('@' + escape(username)) if username else 'не указан'}\n"
        f"🎭 Роль: {role}\n"
        f"🎟️ Билетов: <b>{tickets}</b>\n"
        f"👥 Приглашено всего: {referrals}\n"
        f"⚡ Активных рефералов (48 ч): {active_referrals}\n"
        f"🎁 Выигрышей: {wins}\n"
        f"📋 Записей в журнале с участием ID: {logs_count}\n"
        f"🔗 Личная ссылка: {'есть' if invite else 'нет'}\n\n"
        f"<b>Последние выигрыши</b>\n{recent_text}\n\n"
        f"<b>Последние приглашения</b>\n{referrals_text}",
        parse_mode=ParseMode.HTML,
    )


def user_reset_keyboard(target_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎁 Удалить историю подарков", callback_data=f"ureset:{target_id}:wins")],
        [InlineKeyboardButton(text="🎟️ Обнулить билеты", callback_data=f"ureset:{target_id}:tickets")],
        [InlineKeyboardButton(text="🧹 Полный сброс аккаунта", callback_data=f"ureset:{target_id}:full")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="ureset:cancel:cancel")],
    ])


@router.message(Command("user_reset"))
async def user_reset_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("Формат: /user_reset ID или /user_reset @username")
        return
    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Пользователь не найден.")
        return
    target_id, username = target
    if target_id in {OWNER_ID, ADMIN_ID}:
        await message.answer("⛔ Нельзя сбрасывать владельца или основного администратора.")
        return
    await message.answer(
        f"⚠️ <b>Управление данными пользователя</b>\nID: <code>{target_id}</code>\n"
        f"Username: {('@' + escape(username)) if username else 'не указан'}\n\nВыбери действие:",
        parse_mode=ParseMode.HTML,
        reply_markup=user_reset_keyboard(target_id),
    )


@router.callback_query(lambda q: q.data and q.data.startswith("ureset:"))
async def user_reset_callback(query: CallbackQuery):
    if not query.from_user or not is_admin(query.from_user.id):
        await query.answer("⛔ Нет доступа.", show_alert=True)
        return
    parts = query.data.split(":")
    if len(parts) != 3:
        await query.answer()
        return
    if parts[1] == "cancel":
        if query.message:
            await query.message.edit_text("❌ Действие отменено.")
        await query.answer()
        return
    try:
        target_id = int(parts[1])
    except ValueError:
        await query.answer("Некорректный ID.")
        return
    action = parts[2]
    if target_id in {OWNER_ID, ADMIN_ID}:
        await query.answer("Нельзя сбрасывать защищённый аккаунт.", show_alert=True)
        return
    if action in {"wins", "tickets", "full"}:
        labels = {
            "wins": "удалить всю историю выигрышей",
            "tickets": "обнулить все билеты",
            "full": "полностью сбросить аккаунт (билеты, выигрыши и личную ссылку)",
        }
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Да, подтвердить", callback_data=f"ureset_confirm:{target_id}:{action}"),
            InlineKeyboardButton(text="❌ Нет", callback_data=f"ureset:cancel:cancel"),
        ]])
        if query.message:
            await query.message.edit_text(
                f"⚠️ <b>Подтверди действие</b>\nID: <code>{target_id}</code>\n\nТы собираешься {labels[action]}. Это нельзя автоматически отменить.",
                parse_mode=ParseMode.HTML, reply_markup=keyboard,            )
        await query.answer()
        return
    await query.answer("Неизвестное действие.")


@router.callback_query(lambda q: q.data and q.data.startswith("ureset_confirm:"))
async def user_reset_confirm_callback(query: CallbackQuery):
    if not query.from_user or not is_admin(query.from_user.id):
        await query.answer("⛔ Нет доступа.", show_alert=True)
        return
    parts = query.data.split(":")
    try:
        target_id, action = int(parts[1]), parts[2]
    except (ValueError, IndexError):
        await query.answer("Некорректные данные.")
        return
    if target_id in {OWNER_ID, ADMIN_ID}:
        await query.answer("Нельзя сбрасывать защищённый аккаунт.", show_alert=True)
        return
    with connect_db() as db:
        exists = db.execute("SELECT 1 FROM users WHERE user_id = ?", (target_id,)).fetchone()
        if not exists:
            await query.answer("Пользователь не найден.", show_alert=True)
            return
        if action == "wins":
            db.execute("DELETE FROM wins WHERE user_id = ?", (target_id,))
            log_action("Удалена история выигрышей", actor_id=query.from_user.id, target_id=target_id)
            result = "История выигрышей удалена."
        elif action == "tickets":
            db.execute("UPDATE users SET tickets = 0 WHERE user_id = ?", (target_id,))
            log_action("Обнулены билеты", actor_id=query.from_user.id, target_id=target_id)
            result = "Все билеты обнулены."
        elif action == "full":
            db.execute("UPDATE users SET tickets = 0 WHERE user_id = ?", (target_id,))
            db.execute("DELETE FROM wins WHERE user_id = ?", (target_id,))
            db.execute("DELETE FROM invite_links WHERE inviter_id = ?", (target_id,))
            # Сохраняем referrals как антиабуз-реестр: повторный вход не позволит начислить билет за того же человека.
            log_action("Полный сброс аккаунта: билеты, выигрыши, личная ссылка", actor_id=query.from_user.id, target_id=target_id)
            result = "Аккаунт сброшен: билеты обнулены, выигрыши и личная ссылка удалены. История рефералов сохранена для защиты от повторного начисления билетов."
        else:
            await query.answer("Неизвестное действие.")
            return
    if query.message:
        await query.message.edit_text(f"✅ {escape(result)}\nID пользователя: <code>{target_id}</code>", parse_mode=ParseMode.HTML)
    await query.answer("Готово")


def resolve_ticket_target(identifier):
    """Находит зарегистрированного участника по Telegram ID или @username."""
    identifier = identifier.strip()
    if identifier.startswith("@"):  # username
        username = identifier[1:].lstrip("@").casefold()
        if not username:
            return None
        with connect_db() as db:
            row = db.execute(
                "SELECT user_id, username FROM users WHERE lower(username) = ? LIMIT 1",
                (username,),
            ).fetchone()
        return row
    if identifier.lstrip("-").isdigit():
        target_id = int(identifier)
        with connect_db() as db:
            row = db.execute(
                "SELECT user_id, username FROM users WHERE user_id = ? LIMIT 1",
                (target_id,),
            ).fetchone()
        return row or (target_id, None)
    # Разрешаем username и без @ для удобства.
    username = identifier.lstrip("@").casefold()
    with connect_db() as db:
        return db.execute(
            "SELECT user_id, username FROM users WHERE lower(username) = ? LIMIT 1",
            (username,),
        ).fetchone()


@router.message(Command("give_ticket"))
async def give_ticket_command(message: Message):
    if not is_moderator(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только модераторам и администраторам.")
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[2].isdigit():
        await message.answer("Формат: /give_ticket ID/@username 5")
        return
    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Не нашёл пользователя с таким username. Он должен быть зарегистрирован в боте.")
        return
    target_id, username = target
    amount = int(parts[2])
    if amount < 1 or amount > 1000:
        await message.answer("Можно выдать от 1 до 1000 билетов за раз.")
        return
    with connect_db() as db:
        db.execute("INSERT OR IGNORE INTO users (user_id, username, tickets) VALUES (?, ?, 0)", (target_id, username))
        db.execute("UPDATE users SET tickets = tickets + ? WHERE user_id = ?", (amount, target_id))
    log_action(f"Выдано билетов: {amount}", actor_id=message.from_user.id, target_id=target_id)
    target_label = f"@{escape(username)}" if username else str(target_id)
    await message.answer(f"✅ Пользователю {target_label} (<code>{target_id}</code>) выдано {amount} билетов. Теперь у него: {get_ticket_count(target_id)}.", parse_mode=ParseMode.HTML)


@router.message(Command("remove_ticket"))
async def remove_ticket_command(message: Message):
    if not is_moderator(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только модераторам и администраторам.")
        return
    parts = (message.text or "").split()
    if len(parts) not in (2, 3) or (len(parts) == 3 and not parts[2].isdigit()):
        await message.answer("Формат: /remove_ticket ID/@username [количество]\nНапример: /remove_ticket @username 1")
        return
    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Не нашёл пользователя с таким username. Он должен быть зарегистрирован в боте.")
        return
    target_id, username = target
    amount = int(parts[2]) if len(parts) == 3 else 1
    if amount < 1 or amount > 1000:
        await message.answer("Можно убрать от 1 до 1000 билетов за раз.")
        return
    with connect_db() as db:
        row = db.execute("SELECT tickets FROM users WHERE user_id = ?", (target_id,)).fetchone()
        if not row:
            await message.answer("❌ Пользователь ещё не зарегистрирован в боте.")
            return
        current = max(0, int(row[0] or 0))
        removed = min(current, amount)
        db.execute("UPDATE users SET tickets = ? WHERE user_id = ?", (current - removed, target_id))
    log_action(f"Убрано билетов: {removed} (запрошено {amount})", actor_id=message.from_user.id, target_id=target_id)
    target_label = f"@{escape(username)}" if username else str(target_id)
    await message.answer(
        f"✅ У пользователя {target_label} (<code>{target_id}</code>) убрано {removed} билетов. Осталось: {get_ticket_count(target_id)}.",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("addmod"))
async def addmod_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Назначать модераторов могут только администраторы.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("Формат: /addmod ID/@username")
        return
    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Не нашёл пользователя. Для поиска по нику он должен быть зарегистрирован в боте.")
        return
    target_id, username = target
    if is_admin(target_id):
        await message.answer("Этот пользователь уже администратор.")
        return
    with connect_db() as db:
        db.execute("INSERT OR IGNORE INTO bot_moderators (user_id, granted_by) VALUES (?, ?)",
                   (target_id, message.from_user.id))
    log_action("Назначен модератор", actor_id=message.from_user.id, target_id=target_id)
    label = f"@{escape(username)}" if username else str(target_id)
    await message.answer(f"✅ {label} назначен модератором. Он может выдавать и снимать билеты, но не управлять настройками бота.")


@router.message(Command("removemod"))
async def removemod_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Снимать модераторов могут только администраторы.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("Формат: /removemod ID/@username")
        return
    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Не нашёл пользователя. Для поиска по нику он должен быть зарегистрирован в боте.")
        return
    target_id, username = target
    with connect_db() as db:
        cursor = db.execute("DELETE FROM bot_moderators WHERE user_id = ?", (target_id,))
    if cursor.rowcount:
        log_action("Снят модератор", actor_id=message.from_user.id, target_id=target_id)
        label = f"@{escape(username)}" if username else str(target_id)
        await message.answer(f"✅ У {label} сняты права модератора.")
    else:
        await message.answer("У этого пользователя нет прав модератора.")


@router.message(Command("giveadmin"))
async def giveadmin_command(message: Message):
    if not is_owner(message.from_user.id):
        await message.answer("⛔ Выдавать права администратора может только владелец.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].lstrip("-").isdigit():
        await message.answer("Формат: /giveadmin ID")
        return
    target_id = int(parts[1])
    if target_id == OWNER_ID:
        await message.answer("Этот аккаунт уже владелец бота.")
        return
    with connect_db() as db:
        db.execute("INSERT OR IGNORE INTO bot_admins (user_id, granted_by) VALUES (?, ?)", (target_id, message.from_user.id))
    log_action("Выданы права администратора", actor_id=message.from_user.id, target_id=target_id)
    await message.answer(f"✅ Пользователю <code>{target_id}</code> выданы права администратора.", parse_mode=ParseMode.HTML)


@router.message(Command("removeadmin"))
async def removeadmin_command(message: Message):
    if not is_owner(message.from_user.id):
        await message.answer("⛔ Забрать права администратора может только владелец.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].lstrip("-").isdigit():
        await message.answer("Формат: /removeadmin ID")
        return
    target_id = int(parts[1])
    if target_id in (OWNER_ID, ADMIN_ID):
        await message.answer("⛔ Нельзя снять права владельца или основного администратора из Secrets.")
        return
    with connect_db() as db:
        cursor = db.execute("DELETE FROM bot_admins WHERE user_id = ?", (target_id,))
    if cursor.rowcount:
        log_action("Отозваны права администратора", actor_id=message.from_user.id, target_id=target_id)
        await message.answer(f"✅ Права администратора у <code>{target_id}</code> отозваны.", parse_mode=ParseMode.HTML)
    else:
        await message.answer("У этого пользователя нет дополнительных прав администратора.")


@router.message(Command("testticket"))
async def testticket_command(message: Message):
    user = message.from_user
    if not is_admin(user.id):
        await message.answer("⛔ Эта команда доступна только администратору.")
        return
    with connect_db() as db:
        db.execute("""
            INSERT INTO users (user_id, username, tickets)
            VALUES (?, ?, 1)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                tickets = users.tickets + 1
        """, (user.id, user.username))
    log_action("Выдан тестовый билет", actor_id=user.id, target_id=user.id)
    await message.answer(f"✅ Добавлен 1 тестовый билет. Сейчас у тебя билетов: {get_ticket_count(user.id)}.")


@router.message(Command("setweight"))
async def setweight_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администратору.")        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("Формат команды: /setweight nft 1\nПоследнее число — новый вес подарка.")
        return
    key = parts[1].lower()
    try:
        weight = float(parts[2])
    except ValueError:
        await message.answer("⚠️ Вес подарка должен быть числом.")
        return
    if not (weight > 0 and math.isfinite(weight)):
        await message.answer("⚠️ Вес должен быть конечным числом больше нуля.")
        return
    with connect_db() as db:
        cursor = db.execute("UPDATE gifts SET weight = ? WHERE gift_key = ?", (weight, key))
    if cursor.rowcount == 0:
        await message.answer("⚠️ Такой подарок не найден. Посмотри ключи в команде /admin.")
        return
    gift_name = next((name for gift_key, name, _, _ in GIFTS if gift_key == key), key)
    log_action(f"Изменён вес подарка {key}: {weight:g}", actor_id=message.from_user.id)
    await message.answer(f"✅ Базовый вес подарка «{gift_name}» теперь равен {weight:g}.")


@router.message(Command("setbonus"))
async def setbonus_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администратору.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("Формат команды: /setbonus 0.5\nЗначение 0.5 сохраняет стандартные бонусы.")
        return
    try:
        bonus_percent = float(parts[1])
    except ValueError:
        await message.answer("⚠️ Множитель бонусов должен быть числом.")
        return
    if not math.isfinite(bonus_percent) or not 0 <= bonus_percent <= 100:
        await message.answer("⚠️ Укажи значение от 0 до 100.")
        return
    with connect_db() as db:
        db.execute("""
            INSERT INTO settings (key, value) VALUES ('bonus_percent', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """, (str(bonus_percent),))
    multiplier = bonus_percent / LEGACY_BONUS_REFERENCE_PERCENT
    log_action(f"Изменён множитель бонусов: {bonus_percent:g}", actor_id=message.from_user.id)
    await message.answer(
        f"✅ Множитель бонусов установлен: {bonus_percent:g}.\n"
        f"Текущий множитель относительно стандартных значений: {multiplier:g}×.\n"
        "При значении 0.5 используются стандартные бонусы: 0,01% / 0,02% / 0,10% за активного приглашённого."
    )


# =========================
# ИГРА «ПОСЛЕДНИЙ КОММЕНТАРИЙ»
# =========================
LAST_COMMENT_SECONDS = 3 * 60
last_comment_tasks = {}  # chat_id -> (message_id, task)
last_comment_game_enabled = False  # игра выключена после запуска, включается админом
last_comment_excluded_ids = set()  # ID участников, не участвующих в перебиве
last_comment_excluded_usernames = set()  # username участников, не участвующих в перебиве
last_comment_bot_notice_ids = {}  # chat_id -> message_id последней подсказки бота
last_comment_locks = {}  # chat_id -> asyncio.Lock, защищает от гонок при одновременных сообщениях

def get_last_comment_lock(chat_id: int):
    lock = last_comment_locks.get(chat_id)
    if lock is None:
        lock = asyncio.Lock()
        last_comment_locks[chat_id] = lock
    return lock


@router.message(Command("gamechat_notplay"))
async def gamechat_notplay_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("Формат: /gamechat_notplay @username или /gamechat_notplay ID")
        return
    target = parts[1].strip().split()[0]
    if target.startswith("@"): 
        username = target[1:].lower()
        if not username:
            await message.answer("Укажи username после @.")
            return
        last_comment_excluded_usernames.add(username)
        await message.answer(f"✅ @{escape(username)} исключён из игры «Последний комментарий». Он может писать в чате, но его сообщения не будут перебивать таймер.")
    elif target.isdigit():
        user_id = int(target)
        last_comment_excluded_ids.add(user_id)
        await message.answer(f"✅ ID {user_id} исключён из игры «Последний комментарий». Его сообщения не будут перебивать таймер.")
    else:
        await message.answer("Формат: /gamechat_notplay @username или /gamechat_notplay ID")


@router.message(Command("play_game"))
async def play_game_command(message: Message):
    global last_comment_game_enabled
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    last_comment_game_enabled = True
    await message.answer("🟢 Игра «Последний комментарий» включена!\nТеперь в группе обсуждений действует таймер 3 минуты.\nЧтобы победить, удержи последний комментарий без новых сообщений все 3 минуты!")


@router.message(Command("stop_game"))
async def stop_game_command(message: Message):
    global last_comment_game_enabled
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    last_comment_game_enabled = False
    if GAME_CHAT_ID is not None:
        current = last_comment_tasks.pop(GAME_CHAT_ID, None)
        if current:
            current[1].cancel()
    await message.answer("🔴 Игра «Последний комментарий» выключена. Таймер остановлен.")


async def finish_last_comment(chat_id: int, message: Message):
    global last_comment_game_enabled
    try:
        await asyncio.sleep(LAST_COMMENT_SECONDS)
        lock = get_last_comment_lock(chat_id)
        async with lock:
            current = last_comment_tasks.get(chat_id)
            # Проверяем, что это всё ещё самый последний комментарий и игра активна.
            if not last_comment_game_enabled or not current or current[0] != message.message_id:
                return
            # Убираем таймер до отправки объявления, чтобы другой таймер не объявил победителя.
            last_comment_tasks.pop(chat_id, None)
            player = message.from_user
            if player:
                if player.username:
                    player_link = f'<a href="https://t.me/{escape(player.username, quote=True)}">{escape(player.full_name)}</a>'
                else:
                    player_link = f'<a href="tg://user?id={player.id}">{escape(player.full_name)}</a>'
                try:
                    winner_notice = await bot.send_message(
                        chat_id=chat_id,
                        text=(
                            f"🏆 Поздравляем, {player_link}! Ты победил!\n"
                            "Твой комментарий никто не перебил за 3 минуты!"
                        ),
                        parse_mode=ParseMode.HTML,
                        reply_to_message_id=message.message_id,
                        allow_sending_without_reply=True,
                    )
                    try:
                        await bot.pin_chat_message(
                            chat_id=chat_id,
                            message_id=winner_notice.message_id,
                            disable_notification=True,
                        )
                    except Exception:
                        logger.exception("Не удалось закрепить объявление о победителе игры")
                except Exception:
                    logger.exception("Не удалось объявить победителя игры «Последний комментарий»")
            last_comment_game_enabled = False
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.exception("Ошибка таймера игры «Последний комментарий»")


# =========================
# МИШКА ЗА АКТИВНОСТЬ В ЧАТЕ
# =========================
chat_activity_enabled = False  # после перезапуска выключено
CHAT_ACTIVITY_CHANCE = 0.01  # 1% на каждое обычное сообщение
# Веса подарков, которые разыгрываются после срабатывания 1% активности.
# Это относительные веса, как и у случайных розыгрышей.
CHAT_ACTIVITY_GIFTS = [
    ("teddy", "🧸 Мишка", 99),
    ("heart", "❤️ Сердце", 99),
    ("rose", "🌹 Роза", 6),
    ("mystery", "🎁 Подарок", 6),
    ("cake", "🎂 Торт", 1),
    ("bottle", "🍾 Шампанское", 1),
    ("bouquet", "💐 Букет", 1),
    ("rocket", "🚀 Ракета", 1),
    ("ring", "💍 Кольцо", 0.1),
    ("cup", "🏆 Кубок", 0.1),
    ("diamond", "💎 Алмаз", 0.1),
    ("nft", "✨ NFT", 0.0001),
]


@router.message(Command("Start_Chat", ignore_case=True))
async def start_chat_activity_command(message: Message):
    global chat_activity_enabled
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    if GAME_CHAT_ID is None:
        await message.answer("⚠️ Не удалось определить группу обсуждений. Проверь DISCUSSION_GROUP_ID.")
        return
    chat_activity_enabled = True
    await message.answer("🟢 Мишка за активность включён! У каждого обычного сообщения в группе обсуждений шанс получить мишку — 1%.")


@router.message(Command("Stop_Chat", ignore_case=True))
async def stop_chat_activity_command(message: Message):
    global chat_activity_enabled
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    chat_activity_enabled = False
    await message.answer("🔴 Мишка за активность выключен.")


@router.message(Command("send_gift"))
async def send_gift_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    if message.chat.type not in ("group", "supergroup") or GAME_CHAT_ID is None or message.chat.id != GAME_CHAT_ID:
        await message.answer("⚠️ Используй эту команду в группе обсуждений.")
        return

    parts = (message.text or "").split()
    replied_user = message.reply_to_message.from_user if message.reply_to_message else None
    target_id = None
    target_username = None

    if replied_user and not replied_user.is_bot:
        target_id = replied_user.id
        target_username = (replied_user.username or "").lower()
        if not target_username:
            target_username = f"id{target_id}"
    elif len(parts) == 2 and parts[1].startswith("@"):
        target_username = parts[1][1:].strip().lower()
        if not target_username:
            await message.answer("Формат: /send_gift @username")
            return
        with connect_db() as db:
            row = db.execute(
                "SELECT user_id FROM users WHERE lower(username) = ?",
                (target_username,)
            ).fetchone()
            if row:
                target_id = row[0]
    else:
        await message.answer("Формат: /send_gift @username\nИли ответь этой командой на сообщение пользователя.")
        return
    if target_id == message.from_user.id:
        await message.answer("Нельзя назначить приз самому себе.")
        return

    amount = random.SystemRandom().randint(100, 1000)
    with connect_db() as db:
        # Для одного участника оставляем только последнее назначение, чтобы не было двух ожидающих призов.
        if target_id is not None:
            db.execute(
                "UPDATE pending_star_gifts SET status='replaced' WHERE chat_id=? AND target_id=? AND status='pending'",
                (message.chat.id, target_id)
            )
        elif target_username:
            db.execute(
                "UPDATE pending_star_gifts SET status='replaced' WHERE chat_id=? AND lower(target_username)=? AND status='pending'",
                (message.chat.id, target_username)
            )
        db.execute(
            "INSERT INTO pending_star_gifts(chat_id,target_id,target_username,amount,status,created_at) VALUES(?,?,?,?, 'pending', ?)",
            (message.chat.id, target_id, target_username, amount, utc_timestamp_string())
        )

    if target_id is not None:
        target_label = replied_user.mention_html() if replied_user else f"@{escape(target_username)}"
    else:
        target_label = f"@{escape(target_username)}"
    await message.answer(
        f"🎁 {target_label}, тебе назначен приз — <b>{amount} ⭐</b>!\n"
        "Чтобы подтвердить выигрыш, напиши любое обычное сообщение в этом чате. "
        "После этого бот объявит о выигрыше, а звёзды тебе вручную выдаст администратор.",
        parse_mode=ParseMode.HTML
    )


# =========================
# СЛУЧАЙНЫЕ ПАДЕНИЯ ПОДАРКОВ В ЧАТЕ
# =========================
random_drop_enabled = False  # после перезапуска выключено
random_drop_task = None
random_drop_message_id = None
random_drop_claimed = False
random_drop_lock = asyncio.Lock()
RANDOM_DROP_MIN_SECONDS = 30 * 60       # от 30 минут
RANDOM_DROP_MAX_SECONDS = 5 * 60 * 60   # до 5 часов


@router.message(Command("random_play"))
async def random_play_command(message: Message):
    global random_drop_enabled, random_drop_task
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    if GAME_CHAT_ID is None:
        await message.answer("⚠️ Не удалось определить группу обсуждений. Проверь DISCUSSION_GROUP_ID.")
        return
    random_drop_enabled = True
    if random_drop_task is None or random_drop_task.done():
        random_drop_task = asyncio.create_task(random_drop_scheduler())
    await message.answer("🎁 Случайные выпадения подарков включены! Следующий подарок появится в случайное время — от 30 минут до 5 часов.")


@router.message(Command("random_stop"))
async def random_stop_command(message: Message):
    global random_drop_enabled, random_drop_task
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    random_drop_enabled = False
    if random_drop_task and not random_drop_task.done():
        random_drop_task.cancel()
    random_drop_task = None
    await message.answer("🛑 Случайные выпадения подарков выключены.")


async def random_drop_scheduler():
    global random_drop_message_id, random_drop_claimed
    try:
        while random_drop_enabled:
            await asyncio.sleep(random.randint(RANDOM_DROP_MIN_SECONDS, RANDOM_DROP_MAX_SECONDS))
            if not random_drop_enabled or GAME_CHAT_ID is None:
                break
            # Не запускаем второй дроп, если предыдущий ещё не забрали.
            if random_drop_message_id is not None and not random_drop_claimed:
                continue
            await post_random_drop()
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.exception("Ошибка планировщика случайных подарков")




# Отдельные веса только для случайных розыгрышей (/random_play и /random_now).
# Это именно веса для random.choices, а не проценты с суммой 100.
# Список намеренно отделён от GIFTS, чтобы не менять вероятности команды /gift.
RANDOM_DROP_GIFTS = [
    ("teddy", "🧸 Мишка", 90),
    ("heart", "❤️ Сердце", 90),
    ("rose", "🌹 Роза", 20),
    ("mystery", "🎁 Подарок", 20),
    ("cake", "🎂 Торт", 5),
    ("bottle", "🍾 Шампанское", 5),
    ("bouquet", "💐 Букет", 5),
    ("rocket", "🚀 Ракета", 5),
    ("ring", "💍 Кольцо", 1),
    ("diamond", "💎 Алмаз", 1),
    ("cup", "🏆 Кубок", 1),
    ("nft", "✨ NFT", 0.05),
]


async def post_random_drop():
    """Немедленно публикует случайный подарок и делает его доступным для первого нажавшего."""
    global random_drop_message_id, random_drop_claimed
    if GAME_CHAT_ID is None:
        raise RuntimeError("Не определена группа обсуждений")
    gift_key, gift_name, _ = random.choices(
        RANDOM_DROP_GIFTS,
        weights=[item[2] for item in RANDOM_DROP_GIFTS],
        k=1,
    )[0]
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎁 Забрать", callback_data=f"random_claim:{gift_key}")
    ]])
    posted = await bot.send_message(
        chat_id=GAME_CHAT_ID,
        text=f"🎁 <b>Выпал: {escape(gift_name)}!</b>\n\nНажми на «Забрать», чтобы его забрать. Кто первый нажмёт — тот и получит подарок!",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )
    random_drop_message_id = posted.message_id
    random_drop_claimed = False
    return posted


@router.message(Command("random_now"))
async def random_now_command(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    if GAME_CHAT_ID is None:
        await message.answer("⚠️ Не удалось определить группу обсуждений. Проверь DISCUSSION_GROUP_ID.")
        return
    if random_drop_message_id is not None and not random_drop_claimed:
        await message.answer("⚠️ Предыдущий подарок ещё никто не забрал. Дождись победителя, чтобы не было двух активных подарков.")
        return
    try:
        posted = await post_random_drop()
        await message.answer(f"✅ Случайный подарок сразу опубликован в группе (сообщение {posted.message_id}).")
    except Exception:
        logger.exception("Не удалось вручную опубликовать случайный подарок")
        await message.answer("❌ Не получилось опубликовать подарок. Проверь права бота в группе.")


@router.callback_query(lambda query: bool(query.data) and query.data.startswith("random_claim:"))
async def random_drop_claim_callback(query: CallbackQuery):
    global random_drop_claimed
    if not query.from_user or not query.message:
        await query.answer("Не удалось определить участника.", show_alert=True)
        return
    async with random_drop_lock:
        if query.message.chat.id != GAME_CHAT_ID or query.message.message_id != random_drop_message_id:
            await query.answer("Этот подарок уже неактуален.", show_alert=True)
            return
        if random_drop_claimed:
            await query.answer("Подарок уже забрали!", show_alert=True)
            return
        random_drop_claimed = True
        gift_key = (query.data or "").split(":", 1)[1]
        gift = next((item for item in RANDOM_DROP_GIFTS if item[0] == gift_key), None)
        gift_name = gift[1] if gift else "подарок"
        user = query.from_user
        if user.username:
            user_link = f'<a href="https://t.me/{escape(user.username, quote=True)}">{escape(user.full_name)}</a>'
        else:
            user_link = f'<a href="tg://user?id={user.id}">{escape(user.full_name)}</a>'
        await query.message.edit_text(
            f"🎁 <b>{escape(gift_name)} забрал(а):</b> {user_link}\n\n📌 Администратор, выдай подарок этому участнику вручную.",
            parse_mode=ParseMode.HTML,
        )
        try:
            await bot.pin_chat_message(
                chat_id=query.message.chat.id,
                message_id=query.message.message_id,
                disable_notification=True,
            )
        except Exception:
            logger.exception("Не удалось закрепить сообщение о победителе случайного подарка")
        await query.answer("🎉 Подарок твой! Сообщение закреплено для администратора.")




# =========================
# TIKTOK: ролики по ссылкам
# =========================
def tiktok_keyboard(video_id: int, chat_id: int, likes: int, votes: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"❤️ Лайкнуть ({likes})", callback_data=f"tt_like:{video_id}"),
         InlineKeyboardButton(text=f"⏭ Листнуть ({votes}/3)", callback_data=f"tt_skip:{chat_id}:{video_id}")]
    ])


def valid_video_url(url: str) -> bool:
    from urllib.parse import urlparse
    try:
        parsed = urlparse(url)
        host = (parsed.netloc or "").lower().split(":")[0]
        return parsed.scheme in ("http", "https") and (host == "tiktok.com" or host.endswith(".tiktok.com") or host in ("vm.tiktok.com", "vt.tiktok.com"))
    except Exception:
        return False


async def send_tiktok_video(chat_id: int, exclude_id=None):
    with connect_db() as db:
        rows = db.execute("SELECT id, url FROM tiktok_videos WHERE active=1").fetchall()
        if not rows:
            return None
        choices = [r for r in rows if r[0] != exclude_id] or rows
        video_id, url = random.choice(choices)
        likes = db.execute("SELECT COUNT(*) FROM tiktok_likes WHERE video_id=?", (video_id,)).fetchone()[0]
        db.execute("DELETE FROM tiktok_votes WHERE chat_id=?", (chat_id,))

    caption = "🎬 <b>TikTok • случайный ролик</b>\n\n❤️ Лайки сохраняются в /tiktoklike.\n⏭ Для смены видео нужно 3 голоса."
    keyboard = tiktok_keyboard(video_id, chat_id, likes, 0)
    sent = None
    temp_path = None
    # Пытаемся скачать настоящий MP4 через yt-dlp. Если TikTok не отдаёт файл,
    # превышен лимит размера или пакет не установлен — отправляем рабочую ссылку.
    try:
        import tempfile
        from pathlib import Path
        import yt_dlp
        temp_dir = tempfile.mkdtemp(prefix="tiktok_")
        temp_path = os.path.join(temp_dir, "video.%(ext)s")
        options = {
            "outtmpl": temp_path,
            "format": "best[ext=mp4][filesize<48000000]/best[filesize<48000000]/best",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "socket_timeout": 15,
            "retries": 1,
        }
        def download_video():
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=True)
                return ydl.prepare_filename(info)
        downloaded = await asyncio.wait_for(asyncio.to_thread(download_video), timeout=45)        if downloaded and os.path.isfile(downloaded) and os.path.getsize(downloaded) < 49_000_000:
            sent = await bot.send_video(chat_id, FSInputFile(downloaded), caption=caption,
                                        parse_mode=ParseMode.HTML, reply_markup=keyboard)
    except Exception as exc:
        logger.warning("Не удалось скачать TikTok-видео, отправляю ссылку: %s", exc)
    finally:
        if temp_path:
            try:
                import glob, shutil
                for item in glob.glob(os.path.join(os.path.dirname(temp_path), "*")):
                    try: os.remove(item)
                    except OSError: pass
                shutil.rmtree(os.path.dirname(temp_path), ignore_errors=True)
            except Exception:
                pass

    if sent is None:
        text = f"{caption}\n\n{escape(url)}\n\n<i>Если видео не загрузилось прямо в Telegram, нажми на ссылку.</i>"
        sent = await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML,
                                      reply_markup=keyboard,
                                      link_preview_options=__import__('aiogram.types', fromlist=['LinkPreviewOptions']).LinkPreviewOptions(is_disabled=False))
    with connect_db() as db:
        db.execute("INSERT INTO tiktok_sessions(chat_id, video_id, message_id, opened_at) VALUES(?,?,?,CURRENT_TIMESTAMP) ON CONFLICT(chat_id) DO UPDATE SET video_id=excluded.video_id, message_id=excluded.message_id, opened_at=CURRENT_TIMESTAMP",
                   (chat_id, video_id, sent.message_id))
    return video_id

@router.message(Command("tiktokadd"))
async def tiktok_add_command(message: Message):
    if not is_moderator(message.from_user.id):
        await message.answer("⛔ Добавлять ролики могут только администраторы и модераторы.")
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not valid_video_url(parts[1].strip()):
        await message.answer("Пришли ссылку на TikTok так:\n/tiktokadd https://www.tiktok.com/@user/video/123")
        return
    url = parts[1].strip()
    with connect_db() as db:
        try:
            db.execute("INSERT INTO tiktok_videos(url, added_by) VALUES(?,?)", (url, message.from_user.id))
        except sqlite3.IntegrityError:
            await message.answer("Эта ссылка уже есть в коллекции.")
            return
        count = db.execute("SELECT COUNT(*) FROM tiktok_videos WHERE active=1").fetchone()[0]
    await message.answer(f"✅ Ролик добавлен в коллекцию! Всего роликов: {count}.")


@router.message(Command("tiktok"))
async def tiktok_command(message: Message):
    with connect_db() as db:
        count = db.execute("SELECT COUNT(*) FROM tiktok_videos WHERE active=1").fetchone()[0]
    if not count:
        await message.answer("🎬 Коллекция TikTok пока пуста. Администратор или модератор может добавить ролик командой:\n/tiktokadd ссылка")
        return
    try:
        await send_tiktok_video(message.chat.id)
    except Exception:
        logger.exception("Ошибка отправки TikTok-ссылки")
        await message.answer("Не удалось отправить ролик. Попробуйте ещё раз.")


@router.callback_query(lambda q: q.data and q.data.startswith("tt_like:"))
async def tiktok_like_callback(query: CallbackQuery):
    try:
        video_id = int(query.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await query.answer("Некорректный ролик.", show_alert=True); return
    with connect_db() as db:
        exists = db.execute("SELECT 1 FROM tiktok_videos WHERE id=? AND active=1", (video_id,)).fetchone()
        if not exists:
            await query.answer("Ролик больше недоступен.", show_alert=True); return
        before = db.total_changes
        db.execute("INSERT OR IGNORE INTO tiktok_likes(user_id, video_id) VALUES(?,?)", (query.from_user.id, video_id))
        added = db.total_changes > before
        likes = db.execute("SELECT COUNT(*) FROM tiktok_likes WHERE video_id=?", (video_id,)).fetchone()[0]
        session = db.execute("SELECT chat_id, message_id FROM tiktok_sessions WHERE video_id=? ORDER BY opened_at DESC LIMIT 1", (video_id,)).fetchone()
    if added and session and query.message:
        try:
            await query.message.edit_reply_markup(reply_markup=tiktok_keyboard(video_id, session[0], likes, 0))
        except Exception:
            pass
    await query.answer("❤️ Добавлено в избранное!" if added else "Ты уже лайкнул этот ролик.", show_alert=False)


@router.callback_query(lambda q: q.data and q.data.startswith("tt_skip:"))
async def tiktok_skip_callback(query: CallbackQuery):
    try:
        _, chat_raw, video_raw = query.data.split(":")
        chat_id, video_id = int(chat_raw), int(video_raw)
    except (ValueError, IndexError):
        await query.answer("Некорректные данные."); return
    if not query.message or query.message.chat.id != chat_id:
        await query.answer("Эта кнопка не для этого чата.", show_alert=True); return
    with connect_db() as db:
        session = db.execute("SELECT video_id, message_id FROM tiktok_sessions WHERE chat_id=?", (chat_id,)).fetchone()
        if not session or session[0] != video_id or session[1] != query.message.message_id:
            await query.answer("Это видео уже сменилось.", show_alert=True); return
        before = db.total_changes
        db.execute("INSERT OR IGNORE INTO tiktok_votes(chat_id, video_id, user_id) VALUES(?,?,?)", (chat_id, video_id, query.from_user.id))
        added = db.total_changes > before
        votes = db.execute("SELECT COUNT(*) FROM tiktok_votes WHERE chat_id=? AND video_id=?", (chat_id, video_id)).fetchone()[0]
        likes = db.execute("SELECT COUNT(*) FROM tiktok_likes WHERE video_id=?", (video_id,)).fetchone()[0]
    if not added:
        await query.answer("Ты уже голосовал за это видео."); return
    if votes < 3:
        try:
            await query.message.edit_reply_markup(reply_markup=tiktok_keyboard(video_id, chat_id, likes, votes))
        except Exception:
            pass
        await query.answer(f"Голос принят: {votes}/3")
        return
    await query.answer("Набрано 3 голоса! Загружаю следующее видео.")
    try:
        await bot.delete_message(chat_id=chat_id, message_id=query.message.message_id)
    except Exception:
        pass
    try:
        await send_tiktok_video(chat_id, exclude_id=video_id)
    except Exception:
        logger.exception("Не удалось переключить TikTok-видео")
        await bot.send_message(chat_id, "Не удалось загрузить следующий ролик. Попробуйте /tiktok.")


@router.message(Command("tiktoklike"))
async def tiktok_likes_command(message: Message):
    with connect_db() as db:
        rows = db.execute("SELECT v.url, l.liked_at FROM tiktok_likes l JOIN tiktok_videos v ON v.id=l.video_id WHERE l.user_id=? ORDER BY l.liked_at DESC LIMIT 20", (message.from_user.id,)).fetchall()
    if not rows:
        await message.answer("❤️ У тебя пока нет сохранённых роликов. Лайкни видео в /tiktok!")
        return
    lines = ["❤️ <b>Твои лайкнутые TikTok-видео</b>", ""]
    lines.extend(f"{i}. {escape(url)}" for i, (url, _) in enumerate(rows, 1))
    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML, disable_web_page_preview=True)


@router.message()
async def last_comment_game_handler(message: Message):
    # Работает только в группе обсуждений, только на обычные сообщения людей.
    if message.chat.type not in ("group", "supergroup"):
        return
    if GAME_CHAT_ID is None or message.chat.id != GAME_CHAT_ID:
        return
    user = message.from_user
    if not user or user.is_bot:
        return
    if not (message.text or message.caption):
        return
    if (message.text or "").lstrip().startswith("/"):
        return

    # Регистрируем username участника, чтобы администратор мог назначить ему приз по @username.
    register_user(user.id, user.username)

    # Персональный приз из /send_gift подтверждается только сообщением самого назначенного участника.
    pending_reward = None
    with connect_db() as db:
        pending_reward = db.execute(
            "SELECT id, amount FROM pending_star_gifts "
            "WHERE chat_id=? AND status='pending' AND "
            "(target_id=? OR (target_id IS NULL AND lower(target_username)=?)) "
            "ORDER BY id DESC LIMIT 1",
            (message.chat.id, user.id, (user.username or "").lower())
        ).fetchone()
        if pending_reward:
            db.execute(
                "UPDATE pending_star_gifts SET target_id=?, status='completed', completed_at=? "
                "WHERE id=? AND status='pending'",
                (user.id, utc_timestamp_string(), pending_reward[0])
            )

    if pending_reward:
        amount = pending_reward[1]
        user_link = user.mention_html()
        await message.answer(
            f"🎉 <b>Поздравляем!</b>\n\n{user_link}, ты выиграл <b>{amount} ⭐</b> "
            "за активность в чате! Администратор выдаст звёзды вручную.",
            parse_mode=ParseMode.HTML
        )

    # Прогресс ежедневного задания считается независимо от того, включена ли игра последнего комментария.
    try:
        completed = complete_daily_quest(user.id, 'chat', 1)
        if completed:
            await message.answer(f"🎯 {user.mention_html()} выполнил задание за 20 сообщений и получил 2 билета + попытку /mystery!", parse_mode=ParseMode.HTML)
    except Exception:
        logger.exception("Не удалось обновить прогресс ежедневного задания чата")

    # За активность — отдельно от игры последнего комментария.
    if chat_activity_enabled and random.random() < CHAT_ACTIVITY_CHANCE:
        gift_key, gift_name, _weight = random.choices(
            CHAT_ACTIVITY_GIFTS, weights=[item[2] for item in CHAT_ACTIVITY_GIFTS], k=1
        )[0]
        user_link = (f'<a href="https://t.me/{escape(user.username, quote=True)}">{escape(user.full_name)}</a>'
                     if user.username else f'<a href="tg://user?id={user.id}">{escape(user.full_name)}</a>')
        image_name = "Win_NFT" if gift_key == "nft" else ("Win_Rare" if gift_key in {"diamond", "ring"} else "Win_Chat")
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
                "⏳ 🔥 Игра «Последний комментарий»!\nУдержи свой комментарий 3 минуты, чтобы победить.\nЕсли кто-то напишет раньше — отсчёт начнётся заново!"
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
    if not init_data or not BOT_TOKEN:
        return None
    try:
        data = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
        received_hash = data.pop("hash", None)
        if not received_hash:
            return None
        check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calculated = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            return None
        if int(time.time()) - int(data.get("auth_date", "0")) > 86400:
            return None
        return json.loads(data["user"])
    except Exception:
        return None

async def upgrader_index(request):
    return web.FileResponse(os.path.join(UPGRADER_WEB_DIR, "index.html"))


async def nft50_index(request):
    return web.FileResponse(os.path.join(UPGRADER_WEB_DIR, "nft50.html"))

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
        return web.json_response({
            "user": {"id": uid, "name": user.get("first_name", "Игрок")},
            "tickets": get_ticket_count(uid),
            "market": [{"key":k,"emoji":v[0],"name":v[1],"value":v[2]} for k,v in UPGRADER_GIFTS.items() if not is_upgrader_nft(k)],
            "referrals": get_referral_count(uid),
            "activeReferrals": get_active_referral_count(uid),
            "winChance": GIFT_PROBABILITY if gifts_enabled() else 0,
            "enabled": gifts_enabled(),
            "inventory": inventory,
            "history": history,
            "claims": claim_list,
            "gifts": gifts,
        })
    if request.path.endswith("/nft50/spin"):
        if not is_admin(uid):
            return web.json_response({"error": "Доступ только для администратора."}, status=403)
        try:
            body = await request.json()
            raw_target = str(body.get("target", "")).strip()
        except Exception:
            return web.json_response({"error": "Некорректный запрос."}, status=400)
        if not raw_target or len(raw_target) > 64:
            return web.json_response({"error": "Введи @username или Telegram ID игрока."}, status=400)
        target_id, target_username = resolve_case_target(raw_target)
        if not target_id:
            return web.json_response({
                "error": "Игрок не найден. Он должен хотя бы раз запустить бота через /start."
            }, status=404)
        with connect_db() as db:
            row = db.execute("SELECT username FROM users WHERE user_id=?", (target_id,)).fetchone()
        if row and row[0]:
            target_username = row[0]
        won = random.SystemRandom().random() < 0.5
        log_action(
            f"Админская NFT-рулетка 50/50: {'NFT' if won else 'ничего'}",
            actor_id=uid,
            target_id=target_id,
        )
        return web.json_response({
            "won": won,
            "targetId": target_id,
            "target": ("@" + target_username) if target_username else str(target_id),
            "message": "NFT выпала!" if won else "NFT не выпала."
        })
    if request.path.endswith("/spin"):
        try:
            body = await request.json()
            selected_cells = body.get("green_cells")
        except Exception:
            return web.json_response({"error": "Некорректный запрос."}, status=400)
        if (
            not isinstance(selected_cells, list)
            or len(selected_cells) != 1
            or type(selected_cells[0]) is not int
            or selected_cells[0] < 0
            or selected_cells[0] > 9
        ):
            return web.json_response({"error": "Передвинь зелёный указатель на одну позицию."}, status=400)
        if not try_consume_ticket(uid):
            return web.json_response({"error": "У тебя закончились билеты. Пригласи участника через /invite."}, status=400)

        try:
            quest_completed = complete_daily_quest(uid, "gift")
        except Exception:
            logger.exception("Не удалось обновить ежедневное задание за рулетку")
            quest_completed = False

        secure_random = random.SystemRandom()
        won = should_award_gift(secure_random.random())
        selected_gift = None
        total_referrals = get_referral_count(uid)
        active_referrals = get_active_referral_count(uid)

        if won:
            total_referrals, active_referrals, gifts = get_current_gift_weights(uid)
            normalized_weights = normalize_gift_weights(gifts)
            if not gifts or not normalized_weights:
                with connect_db() as db:
                    db.execute("UPDATE users SET tickets=tickets+1 WHERE user_id=?", (uid,))
                return web.json_response({"error": "Список подарков временно недоступен. Билет возвращён."}, status=503)
            selected_gift = secure_random.choices(gifts, weights=normalized_weights, k=1)[0]
            gift_key, gift_name, _weight, is_rare, _boost = selected_gift
            with connect_db() as db:
                db.execute(
                    "INSERT INTO wins (user_id, gift_key, gift_name) VALUES (?, ?, ?)",
                    (uid, gift_key, gift_name),
                )
            log_action(f"Победа в рулетке: {gift_name}; билет потрачен", actor_id=uid)
            result_cell = selected_cells[0]
            # Публикация результата откладывается до завершения анимации в Mini App.
        else:
            gift_key = None
            gift_name = None
            is_rare = False
            losing_cells = [cell for cell in range(10) if cell != selected_cells[0]]
            result_cell = secure_random.choice(losing_cells)
            log_action("Поражение в рулетке; билет потрачен", actor_id=uid)
            # Публикация результата откладывается до завершения анимации в Mini App.

        with connect_db() as db:
            db.execute(
                "INSERT INTO roulette_attempts(user_id,selected_cells,result_cell,won,gift_key,created_at,first_name,announced) VALUES(?,?,?,?,?,?,?,0)",
                (uid, json.dumps(selected_cells), result_cell, int(won), gift_key, utc_timestamp_string(), user.get("first_name", "Игрок")),
            )
        return web.json_response({
            "won": won,
            "cell": result_cell,
            "gift": gift_name,
            "isRare": is_rare,
            "tickets": get_ticket_count(uid),
            "referrals": total_referrals,
            "activeReferrals": active_referrals,
            "questCompleted": quest_completed,
            "message": ("Поздравляем! Тебе выпал подарок: " + gift_name) if won else "В этот раз без подарка. Попробуй удачу снова!",
        })
    if request.path.endswith("/mystery"):
        day = today_utc()
        # Одна бесплатная попытка в день плюс дополнительные попытки за задания.
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            free_used = db.execute(
                "SELECT COUNT(*) FROM mystery_attempts WHERE user_id=? AND day=? AND source='daily' AND used=1",
                (uid, day),
            ).fetchone()[0]
            extra = db.execute(
                "SELECT id FROM mystery_attempts WHERE user_id=? AND day=? AND source='quest' AND used=0 ORDER BY id LIMIT 1",
                (uid, day),
            ).fetchone()
            if not free_used:
                db.execute(
                    "INSERT INTO mystery_attempts(user_id,day,source,used) VALUES(?,?,'daily',1)",
                    (uid, day),
                )
            elif extra:
                db.execute("UPDATE mystery_attempts SET used=1 WHERE id=?", (extra[0],))
            else:
                db.rollback()
                return web.json_response({
                    "error": "Ежедневная попытка уже использована. Выполняй задания в /quests, чтобы получить дополнительную.",
                    "available": False,
                }, status=400)
            db.commit()

        secure_random = random.SystemRandom()
        won = secure_random.random() < 0.005 and gifts_enabled()
        gift_key = None
        gift_name = None
        is_rare = False
        if won:
            total_referrals, active_referrals, gifts = get_current_gift_weights(uid)
            normalized_weights = normalize_gift_weights(gifts)
            if gifts and normalized_weights:
                selected_gift = secure_random.choices(gifts, weights=normalized_weights, k=1)[0]
                gift_key, gift_name, _weight, is_rare, _boost = selected_gift
                with connect_db() as db:
                    db.execute(
                        "INSERT INTO mystery_wins(user_id,gift_key,gift_name,won_at) VALUES(?,?,?,?)",
                        (uid, gift_key, gift_name, utc_timestamp_string()),
                    )
                    db.execute(
                        "INSERT INTO wins(user_id,gift_key,gift_name) VALUES(?,?,?)",
                        (uid, gift_key, gift_name),
                    )
                log_action(f"Победа в Mystery Box: {gift_name}", actor_id=uid)
                try:
                    await bot.send_message(
                        uid,
                        f"🎉 Поздравляем! В Mystery Box тебе выпало: {gift_name}",                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    logger.info("Не удалось отправить личное уведомление о выигрыше Mystery Box пользователю %s", uid)
            else:
                won = False
        return web.json_response({
            "won": won,
            "gift": gift_name,
            "available": True,
            "tickets": get_ticket_count(uid),
            "message": f"🎉 Тебе выпало: {gift_name}" if won else "😿 В этот раз кейс оказался пустым.",
        })
    if request.path.endswith("/announce"):
        with connect_db() as db:
            row = db.execute(
                "SELECT id,won,gift_key,first_name,announced FROM roulette_attempts WHERE user_id=? ORDER BY id DESC LIMIT 1",
                (uid,),
            ).fetchone()
            if not row or row[4]:
                return web.json_response({"announced": False, "message": "Результат уже опубликован."})
            attempt_id, won, gift_key, first_name, _announced = row
            changed = db.execute(
                "UPDATE roulette_attempts SET announced=1 WHERE id=? AND announced=0",
                (attempt_id,),
            ).rowcount
            if not changed:
                return web.json_response({"announced": False, "message": "Результат уже опубликован."})
            gift_row = db.execute("SELECT name,rare FROM gifts WHERE gift_key=?", (gift_key,)).fetchone() if gift_key else None
            username_row = db.execute("SELECT username FROM users WHERE user_id=?", (uid,)).fetchone()
        gift_name = gift_row[0] if gift_row else None
        is_rare = bool(gift_row[1]) if gift_row else False
        username = username_row[0] if username_row else None
        await publish_roulette_result(
            uid, first_name, username, bool(won), gift_name, is_rare, gift_key
        )
        return web.json_response({"announced": True})

    if request.path.endswith("/upgrade"):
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
    if request.path.endswith("/wheel"):
        try:
            body = await request.json()
            stake = int(body.get("stake", 0))
        except Exception:
            return web.json_response({"error":"Некорректная ставка."}, status=400)
        if stake < 1 or stake > 100000:
            return web.json_response({"error":"Ставка должна быть от 1 до 100000 ✦."}, status=400)
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            debit = db.execute("UPDATE users SET tickets=tickets-? WHERE user_id=? AND tickets>=?", (stake, uid, stake))
            if debit.rowcount != 1:
                db.rollback()
                return web.json_response({"error":"Недостаточно ✦."}, status=400)
            won = random.SystemRandom().random() < 0.5
            payout = stake * 2 if won else 0
            if payout:
                db.execute("UPDATE users SET tickets=tickets+? WHERE user_id=?", (payout, uid))
            db.commit()
        return web.json_response({"won":won,"stake":stake,"payout":payout,"tickets":get_ticket_count(uid)})
    if request.path.endswith("/market/buy"):
        try:
            body = await request.json()
            key = str(body.get("key", ""))
            quantity = int(body.get("quantity", 1))
        except Exception:
            return web.json_response({"error":"Некорректная покупка."}, status=400)
        if key not in UPGRADER_GIFTS or is_upgrader_nft(key) or quantity < 1 or quantity > 100:
            return web.json_response({"error":"Этот товар недоступен."}, status=400)
        price = int(UPGRADER_GIFTS[key][2])
        total = price * quantity
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            debit = db.execute("UPDATE users SET tickets=tickets-? WHERE user_id=? AND tickets>=?", (total, uid, total))
            if debit.rowcount != 1:
                db.rollback()
                return web.json_response({"error":"Недостаточно ✦."}, status=400)
            db.execute("INSERT INTO upgrader_inventory(user_id,gift_key,quantity) VALUES(?,?,?) ON CONFLICT(user_id,gift_key) DO UPDATE SET quantity=quantity+excluded.quantity", (uid,key,quantity))
            db.commit()
        return web.json_response({"ok":True,"key":key,"quantity":quantity,"spent":total,"tickets":get_ticket_count(uid)})
    if request.path.endswith("/claim"):
        with connect_db() as db:
            inv = db.execute("SELECT gift_key,quantity FROM upgrader_inventory WHERE user_id=? AND quantity>0",(uid,)).fetchall()
            if not inv: return web.json_response({"error":"Инвентарь пуст."},status=400)
            for key, qty in inv:
                db.execute("INSERT INTO upgrader_claims(user_id,gift_key,quantity,status,created_at) VALUES(?,?,?,'pending',?)",(uid,key,qty,utc_timestamp_string()))
                db.execute("UPDATE upgrader_inventory SET quantity=0 WHERE user_id=? AND gift_key=?",(uid,key))
        return web.json_response({"ok":True,"message":"Заявка отправлена владельцу на ручную проверку."})
    return web.json_response({"error":"Неизвестный запрос."},status=404)

async def start_upgrader_web_server():
    app = web.Application()
    app.router.add_get("/", upgrader_index)
    app.router.add_get("/nft50", nft50_index)
    app.router.add_get("/api/state", upgrader_api)
    app.router.add_post("/api/spin", upgrader_api)
    app.router.add_post("/api/nft50/spin", upgrader_api)
    app.router.add_post("/api/mystery", upgrader_api)
    app.router.add_post("/api/announce", upgrader_api)
    app.router.add_post("/api/upgrade", upgrader_api)
    app.router.add_post("/api/wheel", upgrader_api)
    app.router.add_post("/api/market/buy", upgrader_api)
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
        await message.answer("⚠️ Mini App ещё не подключён: укажи публичный HTTPS-адрес Mini App в переменной WEBAPP_URL.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="👹 Открыть SUKUNA UPGRADER", web_app=WebAppInfo(url=url))]])
    await message.answer("👹 <b>SUKUNA UPGRADER</b>\n\nОткрывай проклятые кейсы, проходи Дорогу Сукуны и улучшай коллекционные подарки.", parse_mode=ParseMode.HTML, reply_markup=keyboard)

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


# =========================
# БАЛАНС САМОГО БОТА
# =========================
@router.message(Command("balance_bot"))
async def balance_bot_command(message: Message):
    with connect_db() as db:
        row = db.execute(
            "SELECT value FROM settings WHERE key = 'bot_balance_stars'"
        ).fetchone()
        balance = int(row[0]) if row else 88536
    await message.answer(f"⭐ Баланс бота: <b>{balance:,}</b> звёзд".replace(",", " "))


@router.message(Command("bot_minus"))
async def bot_minus_command(message: Message):
    if not message.from_user or not is_owner(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только владельцу бота.")
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
        await message.answer("Использование: /bot_minus количество\nНапример: /bot_minus 100")
        return

    amount = int(parts[1])
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT value FROM settings WHERE key = 'bot_balance_stars'"
        ).fetchone()
        balance = int(row[0]) if row else 88536
        if amount > balance:
            db.rollback()
            await message.answer(f"⛔ Недостаточно звёзд. Текущий баланс: {balance:,} ⭐".replace(",", " "))
            return
        new_balance = balance - amount
        db.execute(
            "INSERT INTO settings (key, value) VALUES ('bot_balance_stars', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(new_balance),),
        )
        db.commit()

    log_action(f"Баланс бота уменьшен на {amount}; остаток {new_balance}", actor_id=message.from_user.id)
    await message.answer(
        f"✅ Списано: <b>{amount:,}</b> ⭐\n"
        f"💰 Новый баланс бота: <b>{new_balance:,}</b> ⭐".replace(",", " ")
    )


# =========================
# ЗАПУСК БОТА
# =========================
@router.message(Command("fakecontest"))
async def fakecontest_command(message: Message):
    """Запускает бесконечный фальшивый отсчёт в одном редактируемом сообщении."""
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return

    status = await message.answer(
        "🎉 <b>ВНИМАНИЕ!</b>\n\n"
        "Скоро начнётся конкурс!\n"
        "Подготовьтесь к участию.\n\n"
        "⏳ До начала конкурса: <b>10</b>",
        parse_mode=ParseMode.HTML,
    )

    while True:
        try:
            for number in range(9, 0, -1):
                await asyncio.sleep(1)
                await status.edit_text(
                    "🎉 <b>ВНИМАНИЕ!</b>\n\n"
                    "Скоро начнётся конкурс!\n"
                    "Подготовьтесь к участию.\n\n"
                    f"⏳ До начала конкурса: <b>{number}</b>",
                    parse_mode=ParseMode.HTML,
                )

            await asyncio.sleep(1)
            await status.edit_text(
                "⚠️ <b>Произошла ошибка!</b>\n"
                "Не удалось запустить конкурс.\n"
                "Отчёт начинается заново...",
                parse_mode=ParseMode.HTML,
            )
            await asyncio.sleep(1)
            await status.edit_text(
                "🎉 <b>ВНИМАНИЕ!</b>\n\n"
                "Скоро начнётся конкурс!\n"
                "Подготовьтесь к участию.\n\n"
                "⏳ До начала конкурса: <b>10</b>",
                parse_mode=ParseMode.HTML,
            )
        except Exception as exc:
            # Если сообщение удалили вручную, Telegram больше не даст его редактировать.
            logger.info("Фейковый отсчёт остановлен (сообщение недоступно): %s", exc)
            break


async def main():
    global GAME_CHAT_ID
    init_db()
    GAME_CHAT_ID = await resolve_discussion_group_chat_id()
    logger.info("Бот запущен")
    try:
        from aiogram.types import BotCommand, BotCommandScopeChat
        public_commands = [
            BotCommand(command="start", description="Инструкция и правила"),
            BotCommand(command="profile", description="Мой профиль и статистика"),
            BotCommand(command="gift", description="Открыть рулетку"),
            BotCommand(command="quests", description="Ежедневные задания"),
            BotCommand(command="streak", description="Серия активности"),
            BotCommand(command="mystery", description="Тайный подарок"),
            BotCommand(command="roulette", description="Открыть ABUM Рулетку"),
            BotCommand(command="nftroulette", description="Рулетка с шансом на NFT"),

            BotCommand(command="upgrader", description="Sukuna Upgrader"),
            BotCommand(command="stats", description="Статистика"),
            BotCommand(command="gifts", description="Шансы подарков"),
            BotCommand(command="top_day", description="Топ приглашений за день"),
            BotCommand(command="top_week", description="Топ приглашений за неделю"),
            BotCommand(command="season_top", description="Топ сезона"),
            BotCommand(command="mybonus", description="Мои бонусы"),
            BotCommand(command="report", description="Жалоба или обжалование"),
            BotCommand(command="cancel", description="Отменить обращение"),
            BotCommand(command="tiktok", description="Случайный TikTok-ролик"),
            BotCommand(command="tiktoklike", description="Мои лайкнутые ролики"),
        ]
        await bot.set_my_commands(public_commands)
        admin_commands = public_commands + [
            BotCommand(command="nft50", description="NFT-рулетка 50/50"),
            BotCommand(command="invite_on", description="Включить приглашения"),
            BotCommand(command="invite_off", description="Отключить приглашения и отозвать ссылки"),
            BotCommand(command="admin", description="Панель управления"),
            BotCommand(command="admins", description="Команды управления, топы и события"),
            BotCommand(command="cases", description="Список обращений"),
            BotCommand(command="case_view", description="Открыть обращение по ID"),
            BotCommand(command="case_resolve", description="Ответить на обращение"),
            BotCommand(command="case_reject", description="Отклонить обращение"),
            BotCommand(command="user", description="Информация об участнике"),
            BotCommand(command="logs", description="Журнал действий"),
            BotCommand(command="balance_bot", description="Баланс самого бота"),
            BotCommand(command="bot_minus", description="Списать звёзды с баланса бота"),
            BotCommand(command="give_ticket", description="Выдать билеты"),
            BotCommand(command="remove_ticket", description="Убрать билеты"),
            BotCommand(command="send_gift", description="Назначить приз 100–1000 ⭐"),
            BotCommand(command="event_x2", description="Запустить X2 билетов"),
            BotCommand(command="season_start", description="Запустить сезон на 30 дней"),
            BotCommand(command="top_day", description="Посмотреть топ приглашений за день"),
            BotCommand(command="top_week", description="Посмотреть топ приглашений за неделю"),
            BotCommand(command="season_top", description="Посмотреть топ сезона"),
            BotCommand(command="mybonus", description="Проверить бонусы за топ"),
            BotCommand(command="tiktokadd", description="Добавить TikTok-ссылку"),
        ]
        with connect_db() as db:
            database_admin_ids = {row[0] for row in db.execute("SELECT user_id FROM bot_admins")}
        manager_ids = ({ADMIN_ID, OWNER_ID} | database_admin_ids) - {0}
        for manager_id in manager_ids:
            try:
                await bot.set_my_commands(admin_commands, scope=BotCommandScopeChat(chat_id=manager_id))
            except Exception:
                logger.exception("Не удалось установить меню администратора для %s", manager_id)
        # В группе обсуждений показываем команды управления только администраторам.
        if GAME_CHAT_ID is not None:
            from aiogram.types import BotCommandScopeChatMember
            for manager_id in manager_ids:
                try:
                    await bot.set_my_commands(
                        [BotCommand(command="send_gift", description="Назначить приз 100–1000 ⭐"),
                        BotCommand(command="nft50", description="NFT-рулетка 50/50")],
                        scope=BotCommandScopeChatMember(chat_id=GAME_CHAT_ID, user_id=manager_id),
                    )
                except Exception:
                    logger.exception("Не удалось установить /send_gift в меню группы для %s", manager_id)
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
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await web_runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())