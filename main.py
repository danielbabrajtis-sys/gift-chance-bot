import os
import io
import gzip
import sqlite3
import random
import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from html import escape

from aiogram import Bot, Dispatcher, Router, F, BaseMiddleware
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, ChatMemberUpdated, ChatJoinRequest, FSInputFile, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, LabeledPrice, PreCheckoutQuery
from types import SimpleNamespace
from aiogram.enums import ChatMemberStatus, ParseMode
from aiogram.exceptions import TelegramRetryAfter, TelegramBadRequest
from aiogram.types import WebAppInfo
import aiohttp
from aiohttp import web
from ai_assistant import init_ii_abum_db, handle_ii_abum_message
import hmac, hashlib, json, time, urllib.parse, re, uuid
from PIL import Image, ImageDraw, ImageFont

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

class KnownGroupChatsMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        chat = getattr(event, "chat", None)
        if chat and chat.type in ("group", "supergroup"):
            try:
                with connect_db() as db:
                    db.execute(
                        "INSERT INTO known_group_chats(chat_id,title,username,last_seen_at) "
                        "VALUES(?,?,?,CURRENT_TIMESTAMP) "
                        "ON CONFLICT(chat_id) DO UPDATE SET "
                        "title=excluded.title, username=excluded.username, last_seen_at=CURRENT_TIMESTAMP",
                        (chat.id, chat.title, chat.username),
                    )
            except Exception:
                logger.exception("Не удалось сохранить группу для реферальных объявлений")
        return await handler(event, data)

router.message.middleware(KnownGroupChatsMiddleware())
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
MYSTERY_WIN_PROBABILITY = 0.005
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
            CREATE TABLE IF NOT EXISTS invite_link_history (
                link TEXT PRIMARY KEY, inviter_id INTEGER NOT NULL
            )
        """)
        db.execute("""
            INSERT OR IGNORE INTO invite_link_history(link, inviter_id)
            SELECT link, inviter_id FROM invite_links
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS referrals (
                referred_id INTEGER PRIMARY KEY,
                inviter_id INTEGER NOT NULL,
                joined_at TEXT DEFAULT CURRENT_TIMESTAMP,
                is_member INTEGER NOT NULL DEFAULT 1
            )
        """)
        referral_columns = {row[1] for row in db.execute("PRAGMA table_info(referrals)").fetchall()}
        if "is_member" not in referral_columns:
            db.execute("ALTER TABLE referrals ADD COLUMN is_member INTEGER NOT NULL DEFAULT 1")
        db.execute("""
            CREATE TABLE IF NOT EXISTS weekly_invite_adjustments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                inviter_id INTEGER NOT NULL,
                period_start TEXT NOT NULL,
                amount INTEGER NOT NULL,
                actor_id INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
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
        db.execute("""
            CREATE TABLE IF NOT EXISTS star_wins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                source TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                fulfilled_at TEXT,
                returned_amount INTEGER NOT NULL DEFAULT 0
            )
        """)
        star_win_columns = {row[1] for row in db.execute("PRAGMA table_info(star_wins)").fetchall()}
        if "returned_amount" not in star_win_columns:
            db.execute("ALTER TABLE star_wins ADD COLUMN returned_amount INTEGER NOT NULL DEFAULT 0")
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
        # Отдельный баланс самого бота. Значение задаётся только при первом запуске.
        db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('bot_balance_stars', '88536')")
        db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('gift_drops_enabled', '1')")
        db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('roulette_enabled', '1')")
        db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('contest_subscription_enabled', '1')")
        db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('contest_captcha_enabled', '1')")
        db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('contest_recheck_5m_enabled', '0')")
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
            CREATE TABLE IF NOT EXISTS pending_channel_join_requests (
                user_id INTEGER PRIMARY KEY,
                inviter_id INTEGER,
                invite_link TEXT,
                username TEXT,
                first_name TEXT,
                last_name TEXT,
                is_premium INTEGER NOT NULL DEFAULT 0,
                risk_score INTEGER NOT NULL DEFAULT 0,
                risk_reasons TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS known_group_chats (
                chat_id INTEGER PRIMARY KEY,
                title TEXT,
                username TEXT,
                last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS bot_events (event_key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS user_bonus_periods (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, source TEXT NOT NULL, gift_chance REAL NOT NULL DEFAULT 0, chat_chance REAL NOT NULL DEFAULT 0, starts_at TEXT NOT NULL, ends_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS seasons (id INTEGER PRIMARY KEY AUTOINCREMENT, starts_at TEXT NOT NULL, ends_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active');
            CREATE TABLE IF NOT EXISTS season_scores (season_id INTEGER NOT NULL, user_id INTEGER NOT NULL, score INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(season_id,user_id));
            CREATE TABLE IF NOT EXISTS season_rewards (season_id INTEGER NOT NULL, place INTEGER NOT NULL, user_id INTEGER, gift_name TEXT, status TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY(season_id,place));
            CREATE TABLE IF NOT EXISTS daily_quest_progress (user_id INTEGER NOT NULL, day TEXT NOT NULL, quest_key TEXT NOT NULL, progress INTEGER NOT NULL DEFAULT 0, claimed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id,day,quest_key));
            CREATE TABLE IF NOT EXISTS user_streaks (user_id INTEGER PRIMARY KEY, last_day TEXT, streak INTEGER NOT NULL DEFAULT 0, best_streak INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS streak_rewards (user_id INTEGER NOT NULL, milestone INTEGER NOT NULL, rewarded_at TEXT NOT NULL, PRIMARY KEY(user_id,milestone));
            CREATE TABLE IF NOT EXISTS mystery_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, day TEXT NOT NULL, source TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS mystery_attempt_balances (
                user_id INTEGER PRIMARY KEY,
                attempts INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS mystery_quest_progress (
                user_id INTEGER NOT NULL,
                quest_key TEXT NOT NULL,
                progress INTEGER NOT NULL DEFAULT 0,
                claimed INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(user_id, quest_key)
            );
            CREATE TABLE IF NOT EXISTS mystery_wins (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, gift_key TEXT NOT NULL, gift_name TEXT NOT NULL, won_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tiktok_videos (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL UNIQUE, added_by INTEGER NOT NULL, added_at TEXT DEFAULT CURRENT_TIMESTAMP, active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS tiktok_likes (user_id INTEGER NOT NULL, video_id INTEGER NOT NULL, liked_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(user_id, video_id));
            CREATE TABLE IF NOT EXISTS tiktok_sessions (chat_id INTEGER PRIMARY KEY, video_id INTEGER NOT NULL, message_id INTEGER NOT NULL, opened_at TEXT DEFAULT CURRENT_TIMESTAMP);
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
            CREATE TABLE IF NOT EXISTS pending_nft_activity_wins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                completed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS pending_roulette_nft_wins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                completed_at TEXT
            );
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
            CREATE TABLE IF NOT EXISTS chat_invite_link_history (
                chat_id INTEGER NOT NULL, inviter_id INTEGER NOT NULL, link TEXT NOT NULL UNIQUE,
                PRIMARY KEY(chat_id, link)
            );
            INSERT OR IGNORE INTO chat_invite_link_history(chat_id,inviter_id,link)
                SELECT chat_id,inviter_id,link FROM chat_invite_links;
            CREATE TABLE IF NOT EXISTS chat_invites (
                id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL,
                inviter_id INTEGER NOT NULL, invited_id INTEGER NOT NULL,
                joined_at TEXT NOT NULL, UNIQUE(chat_id,invited_id)
            );
        """)
        db.execute("CREATE INDEX IF NOT EXISTS chat_activity_day ON chat_activity(chat_id,day_key,day_count)")
        db.execute("CREATE INDEX IF NOT EXISTS chat_activity_week ON chat_activity(chat_id,week_key,week_count)")
        db.execute("CREATE INDEX IF NOT EXISTS chat_activity_month ON chat_activity(chat_id,month_key,month_count)")

        db.executescript("""
            CREATE TABLE IF NOT EXISTS contests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                photo_file_id TEXT NOT NULL,
                post_text TEXT NOT NULL,
                required_channels TEXT NOT NULL DEFAULT '[]',
                subscription_enabled INTEGER NOT NULL DEFAULT 1,
                captcha_enabled INTEGER NOT NULL DEFAULT 1,
                recheck_5m_enabled INTEGER NOT NULL DEFAULT 0,
                publish_at TEXT NOT NULL,
                finish_at TEXT,
                target_count INTEGER,
                claim_minutes INTEGER NOT NULL DEFAULT 10,
                guaranteed_username TEXT,
                status TEXT NOT NULL DEFAULT 'scheduled',
                post_message_id INTEGER,
                winner_id INTEGER,
                winner_username TEXT,
                claim_deadline TEXT,
                winners_history TEXT NOT NULL DEFAULT '[]',
                created_by INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS contest_participants (
                contest_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT,
                full_name TEXT NOT NULL DEFAULT '',
                joined_at TEXT NOT NULL,
                proof_file_id TEXT,
                proof_status TEXT NOT NULL DEFAULT 'pending',
                PRIMARY KEY(contest_id,user_id)
            );
            CREATE TABLE IF NOT EXISTS contest_proof_requests (
                contest_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                requested_at TEXT NOT NULL,
                PRIMARY KEY(contest_id,user_id)
            );
            CREATE TABLE IF NOT EXISTS contest_captcha_requests (
                contest_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                answer INTEGER NOT NULL,
                expires_at TEXT NOT NULL,
                PRIMARY KEY(contest_id,user_id)
            );
            CREATE TABLE IF NOT EXISTS contest_rechecks (
                contest_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                check_at TEXT NOT NULL,
                PRIMARY KEY(contest_id,user_id)
            );
        """)



        contest_columns = {row[1] for row in db.execute("PRAGMA table_info(contests)").fetchall()}
        if "conditions_text" not in contest_columns:
            db.execute("ALTER TABLE contests ADD COLUMN conditions_text TEXT NOT NULL DEFAULT ''")
        if "screenshot_required" not in contest_columns:
            db.execute("ALTER TABLE contests ADD COLUMN screenshot_required INTEGER NOT NULL DEFAULT 1")
        if "subscription_enabled" not in contest_columns:
            db.execute("ALTER TABLE contests ADD COLUMN subscription_enabled INTEGER NOT NULL DEFAULT 1")
        if "captcha_enabled" not in contest_columns:
            db.execute("ALTER TABLE contests ADD COLUMN captcha_enabled INTEGER NOT NULL DEFAULT 1")
        if "recheck_5m_enabled" not in contest_columns:
            db.execute("ALTER TABLE contests ADD COLUMN recheck_5m_enabled INTEGER NOT NULL DEFAULT 0")
        participant_columns = {row[1] for row in db.execute("PRAGMA table_info(contest_participants)").fetchall()}
        if "proof_file_id" not in participant_columns:
            db.execute("ALTER TABLE contest_participants ADD COLUMN proof_file_id TEXT")
        if "proof_status" not in participant_columns:
            db.execute("ALTER TABLE contest_participants ADD COLUMN proof_status TEXT NOT NULL DEFAULT 'pending'")

        db.execute("CREATE TABLE IF NOT EXISTS upgrader_inventory (user_id INTEGER NOT NULL, gift_key TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id, gift_key))")
        db.execute("""CREATE TABLE IF NOT EXISTS upgrader_withdrawals (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, amount INTEGER NOT NULL,
            fee INTEGER NOT NULL DEFAULT 25, status TEXT NOT NULL DEFAULT 'pending', gift_key TEXT,
            gift_name TEXT, gift_value INTEGER, created_at TEXT NOT NULL, reviewed_by INTEGER,
            reviewed_at TEXT, review_note TEXT
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS upgrader_withdrawals_user ON upgrader_withdrawals(user_id,id DESC)")
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_wallets (user_id INTEGER PRIMARY KEY, balance INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_wallet_ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, amount INTEGER NOT NULL, reason TEXT NOT NULL, balance_after INTEGER NOT NULL, created_at TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS upgrader_admins (user_id INTEGER PRIMARY KEY, granted_by INTEGER NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        db.execute("""CREATE TABLE IF NOT EXISTS upgrader_profiles (user_id INTEGER PRIMARY KEY, nickname TEXT NOT NULL, updated_by INTEGER NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        db.execute("""CREATE TABLE IF NOT EXISTS upgrader_promos (code TEXT PRIMARY KEY, amount INTEGER NOT NULL, max_uses INTEGER NOT NULL, uses INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, created_by INTEGER NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        promo_columns = {row[1] for row in db.execute("PRAGMA table_info(upgrader_promos)").fetchall()}
        if "min_amount" not in promo_columns:
            db.execute("ALTER TABLE upgrader_promos ADD COLUMN min_amount INTEGER NOT NULL DEFAULT 0")
        if "max_amount" not in promo_columns:
            db.execute("ALTER TABLE upgrader_promos ADD COLUMN max_amount INTEGER NOT NULL DEFAULT 0")
        if "nft_chance" not in promo_columns:
            db.execute("ALTER TABLE upgrader_promos ADD COLUMN nft_chance REAL NOT NULL DEFAULT 0")
        db.execute("UPDATE upgrader_promos SET min_amount=amount WHERE min_amount<=0")
        db.execute("UPDATE upgrader_promos SET max_amount=amount WHERE max_amount<=0")
        db.execute("""CREATE TABLE IF NOT EXISTS upgrader_promo_uses (code TEXT NOT NULL, user_id INTEGER NOT NULL, used_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(code,user_id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS upgrader_price_overrides (gift_key TEXT PRIMARY KEY, price_stars INTEGER NOT NULL, updated_by INTEGER NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        db.execute("DELETE FROM upgrader_price_overrides WHERE gift_key LIKE 'tg_%'")
        db.execute("""CREATE TABLE IF NOT EXISTS upgrader_price_history (gift_key TEXT NOT NULL, day_key TEXT NOT NULL, price_stars INTEGER NOT NULL, currency TEXT NOT NULL, market_price REAL, captured_at TEXT NOT NULL, PRIMARY KEY(gift_key,day_key))""")
        db.execute("""CREATE TABLE IF NOT EXISTS upgrader_admin_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER NOT NULL, action TEXT NOT NULL, target_id INTEGER, details TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        for _admin_id in {OWNER_ID, ADMIN_ID}:
            if _admin_id:
                db.execute("INSERT OR IGNORE INTO upgrader_admins(user_id,granted_by) VALUES(?,?)", (_admin_id, _admin_id))
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_star_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, stake INTEGER NOT NULL, target_key TEXT NOT NULL, chance REAL NOT NULL, won INTEGER NOT NULL, created_at TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, source_key TEXT NOT NULL, target_key TEXT NOT NULL, chance REAL NOT NULL, won INTEGER NOT NULL, created_at TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_claims (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, gift_key TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_free_cases (user_id INTEGER PRIMARY KEY, opened_at REAL NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS upgrader_moderator_cases (user_id INTEGER PRIMARY KEY, opened_at REAL NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS upgrader_star_payments (payload TEXT PRIMARY KEY, user_id INTEGER NOT NULL, amount INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending', telegram_charge_id TEXT UNIQUE, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, paid_at TEXT)""")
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
        roulette_columns = {row[1] for row in db.execute("PRAGMA table_info(roulette_attempts)")}
        if "selected_cells" not in roulette_columns:
            db.execute("ALTER TABLE roulette_attempts ADD COLUMN selected_cells TEXT")
        if "result_cell" not in roulette_columns:
            db.execute("ALTER TABLE roulette_attempts ADD COLUMN result_cell INTEGER")
        if "announced" not in roulette_columns:
            db.execute("ALTER TABLE roulette_attempts ADD COLUMN announced INTEGER NOT NULL DEFAULT 0")

def format_stars(amount):
    return f"{int(amount):,}".replace(",", " ")


def get_bot_balance():
    with connect_db() as db:
        row = db.execute(
            "SELECT value FROM settings WHERE key='bot_balance_stars'"
        ).fetchone()
    return int(row[0]) if row else 88536


def record_star_win(user_id, amount, source):
    """Atomically deduct a won star prize and record it for manual fulfillment."""
    amount = int(amount)
    if amount <= 0:
        return None
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT value FROM settings WHERE key='bot_balance_stars'"
        ).fetchone()
        balance = int(row[0]) if row else 88536
        if amount > balance:
            db.rollback()
            return None
        new_balance = balance - amount
        db.execute(
            "INSERT INTO settings(key,value) VALUES('bot_balance_stars',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(new_balance),),
        )
        cursor = db.execute(
            "INSERT INTO star_wins(user_id,amount,source,status,created_at) "
            "VALUES(?,?,?,'pending',?)",
            (int(user_id), amount, str(source), utc_timestamp_string()),
        )
        win_id = cursor.lastrowid
        db.commit()
    return win_id, new_balance


def register_user(user_id, username):
    with connect_db() as db:
        db.execute("""
            INSERT INTO users (user_id, username)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET username = excluded.username
        """, (user_id, username))
        # A normal daily visit/activity keeps the streak alive; no quests are required.
        update_streak_for_activity(db, user_id, today_utc())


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
    # Каждый новый подписчик канала приносит пригласившему ровно один билет.
    db.execute("UPDATE users SET tickets = tickets + 1 WHERE user_id = ?", (inviter_id,))
    update_streak_for_activity(db, inviter_id, today_utc())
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

async def publish_roulette_result(user_id, first_name, username, won, gift_name=None, is_rare=False, gift_key=None):
    """Публикует картинку результата рулетки; закрепляет только выигрыш."""
    discussion_chat_id = await resolve_discussion_group_chat_id()
    if discussion_chat_id is None:
        return

    display_name = escape(str(first_name or "Игрок"))
    if username:
        safe_username = escape(str(username))
        safe_href = escape(str(username), quote=True)
        player = f'{display_name} (<a href="https://t.me/{safe_href}">@{safe_username}</a>)'
    else:
        player = f'<a href="tg://user?id={int(user_id)}">{display_name}</a>'

    if won:
        image_name = "Win_NFT.jpg" if gift_key == "nft" else (
            "Win_Rare.jpg" if gift_key in {"diamond", "ring"} else "Win.jpg"
        )
        rarity = "💎 Редкий подарок" if is_rare else "🎁 Обычный подарок"
        caption = (
            "🎉 <b>НОВЫЙ ВЫИГРЫШ В РУЛЕТКЕ!</b>\n"
            f"👤 Победитель: {player}\n"
            f"🎁 Подарок: <b>{escape(str(gift_name or 'Подарок'))}</b>\n"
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

    image_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), image_name)
    try:
        if os.path.isfile(image_path):
            sent = await bot.send_photo(
                chat_id=discussion_chat_id,
                photo=FSInputFile(image_path),
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
        else:
            logger.warning("Изображение результата рулетки не найдено: %s", image_name)
            sent = await bot.send_message(
                chat_id=discussion_chat_id,
                text=caption,
                parse_mode=ParseMode.HTML,
            )
    except Exception:
        logger.exception("Не удалось опубликовать результат рулетки")
        return

    if won:
        try:
            await bot.pin_chat_message(
                chat_id=discussion_chat_id,
                message_id=sent.message_id,
                disable_notification=True,
            )
        except Exception:
            logger.exception("Не удалось закрепить выигрыш рулетки")


# =========================
# ЖАЛОБЫ И ОБЖАЛОВАНИЯ
# =========================
class CaseForm(StatesGroup):
    kind = State()
    target = State()
    summary = State()
    evidence = State()

class ContestForm(StatesGroup):
    text = State()
    subscription_enabled = State()
    captcha_enabled = State()
    recheck_5m_enabled = State()
    conditions = State()
    channels = State()
    screenshot_required = State()
    publish_at = State()
    finish_mode = State()
    finish_value = State()
    claim_minutes = State()
    guaranteed = State()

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



# =========================
# КОНКУРСЫ / GIVEAWAYS
# =========================
def contest_parse_local_datetime(raw):
    value = (raw or "").strip()
    parsed = datetime.strptime(value, "%d.%m.%Y %H:%M")
    return parsed.replace(tzinfo=VILNIUS_TZ).astimezone(timezone.utc)


def contest_channels_from_text(raw):
    value = (raw or "").strip()
    if value.lower() in {"нет", "-", "не нужно", "без условий"}:
        return []
    items = [x.strip().rstrip("/") for x in re.split(r"[\s,;]+", value) if x.strip()]
    result = []
    for item in items:
        item = item.replace("https://t.me/", "").replace("http://t.me/", "")
        if item.startswith("t.me/"):
            item = item[5:]
        if not item.startswith("@") and not item.lstrip("-").isdigit():
            item = "@" + item
        result.append(item)
    return list(dict.fromkeys(result))


def contest_local_time(iso_value):
    return datetime.fromisoformat(iso_value).astimezone(VILNIUS_TZ).strftime("%d.%m.%Y в %H:%M")


async def contest_membership_ok(user_id, channels):
    for channel in channels:
        try:
            member = await bot.get_chat_member(chat_id=channel, user_id=user_id)
            if member.status in {ChatMemberStatus.LEFT, ChatMemberStatus.KICKED} or (
                member.status == ChatMemberStatus.RESTRICTED and not getattr(member, "is_member", False)
            ):
                return False, channel
        except Exception:
            logger.exception("Не удалось проверить подписку участника %s на %s", user_id, channel)
            return None, channel
    return True, None


def contest_get_participants(contest_id):
    with connect_db() as db:
        return db.execute(
            "SELECT user_id,username,full_name FROM contest_participants WHERE contest_id=? ORDER BY joined_at",
            (contest_id,),
        ).fetchall()


async def contest_publish(contest_id):
    with connect_db() as db:
        row = db.execute(
            "SELECT photo_file_id,post_text,status,conditions_text,required_channels,screenshot_required,subscription_enabled FROM contests WHERE id=?",
            (contest_id,),
        ).fetchone()
    if not row or row[2] not in {"scheduled", "countdown"}:
        return
    bot_username = (await bot.get_me()).username
    if not bot_username:
        raise RuntimeError("У бота не задан username для ссылки участия")
    join_url = f"https://t.me/{bot_username}?start=contest_{contest_id}"
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎉 Участвовать · 0", url=join_url)
    ]])
    try:
        caption = row[1] or ""
        conditions = row[3] or ""
        required_channels = json.loads(row[4] or "[]") if bool(row[6]) else []
        if conditions:
            caption += "\n\n📋 <b>Дополнительные условия:</b>\n" + escape(conditions)
        if required_channels:
            caption += "\n\n📢 <b>Обязательная подписка:</b> " + ", ".join(escape(ch) for ch in required_channels)
        caption += "\n\n📸 <b>Подтверждение:</b> " + ("нужен скриншот" if row[5] else "скриншот не требуется")
        if len(caption) <= 1024:
            sent = await bot.send_photo(
                chat_id=CHANNEL_ID,
                photo=row[0],
                caption=caption,
                reply_markup=keyboard,
                parse_mode=ParseMode.HTML,
            )
        else:
            sent = await bot.send_photo(
                chat_id=CHANNEL_ID,
                photo=row[0],
                reply_markup=keyboard,
            )
            await bot.send_message(
                chat_id=CHANNEL_ID,
                text=caption,
                parse_mode=ParseMode.HTML,
                reply_to_message_id=sent.message_id,
                disable_web_page_preview=True,
            )
        with connect_db() as db:
            db.execute(
                "UPDATE contests SET status='open',post_message_id=? WHERE id=? AND status IN ('scheduled','countdown')",
                (sent.message_id, contest_id),
            )
        log_action(f"Опубликован конкурс #{contest_id}")
    except Exception:
        logger.exception("Не удалось опубликовать конкурс #%s", contest_id)
        with connect_db() as db:
            db.execute(
                "UPDATE contests SET status='scheduled' WHERE id=? AND status='countdown'",
                (contest_id,),
            )


# Отсчёт перед публикацией. Статус countdown защищает от повторного запуска планировщиком.
contest_countdown_tasks = {}


async def contest_countdown(contest_id):
    try:
        with connect_db() as db:
            row = db.execute(
                "SELECT publish_at,status FROM contests WHERE id=?",
                (contest_id,),
            ).fetchone()
        if not row or row[1] != "countdown":
            return

        publish_at = datetime.fromisoformat(row[0])
        remaining = max(0.0, (publish_at - datetime.now(timezone.utc)).total_seconds())
        # Даже при публикации «сейчас» показываем полный 10-секундный отсчёт.
        # Для запланированного конкурса отсчёт начинается за 10 секунд до времени публикации.
        seconds_left = max(10, int(remaining + 0.999))

        if seconds_left:
            announcement = await bot.send_message(
                chat_id=CHANNEL_ID,
                text="🎉 <b>Внимание!</b> Через 10 секунд начинается новый конкурс!",
                parse_mode=ParseMode.HTML,
            )
            for second in range(seconds_left, 0, -1):
                try:
                    await bot.edit_message_text(
                        chat_id=CHANNEL_ID,
                        message_id=announcement.message_id,
                        text=f"🎉 <b>До начала конкурса:</b> <code>{second}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    logger.exception("Не удалось обновить отсчёт конкурса #%s", contest_id)
                await asyncio.sleep(1)

            try:
                await bot.edit_message_text(
                    chat_id=CHANNEL_ID,
                    message_id=announcement.message_id,
                    text="🚀 <b>Конкурс начинается! Участвуйте в публикации ниже 👇</b>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                logger.exception("Не удалось завершить отсчёт конкурса #%s", contest_id)

        await contest_publish(contest_id)
    except Exception:
        logger.exception("Ошибка обратного отсчёта конкурса #%s", contest_id)
        with connect_db() as db:
            db.execute(
                "UPDATE contests SET status='scheduled' WHERE id=? AND status='countdown'",
                (contest_id,),
            )
    finally:
        contest_countdown_tasks.pop(contest_id, None)


async def contest_draw(contest_id, reason="Итоги конкурса"):
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT required_channels,claim_minutes,guaranteed_username,winners_history,post_message_id,screenshot_required,subscription_enabled "
            "FROM contests WHERE id=? AND status='open'",
            (contest_id,),
        ).fetchone()
        if not row:
            db.rollback()
            return
        db.execute("UPDATE contests SET status='drawing' WHERE id=? AND status='open'", (contest_id,))
        db.commit()
        channels = json.loads(row[0] or "[]") if bool(row[6]) else []
        claim_minutes = int(row[1] or 10)
        guaranteed = (row[2] or "").lstrip("@").lower()
        history = json.loads(row[3] or "[]")
        post_message_id = row[4]
        screenshot_required = bool(row[5])
        participants = db.execute(
            "SELECT user_id,username,full_name FROM contest_participants "
            "WHERE contest_id=? AND proof_status!='pending_recheck' AND (?=0 OR proof_file_id IS NOT NULL)",
            (contest_id, int(screenshot_required)),
        ).fetchall()

    eligible = []
    for uid, username, full_name in participants:
        if uid in history:
            continue
        ok, _channel = await contest_membership_ok(uid, channels)
        if ok:
            eligible.append((uid, username, full_name))

    chosen = None
    if guaranteed and not history:
        chosen = next((p for p in eligible if (p[1] or "").lower() == guaranteed), None)
    if chosen is None and eligible:
        chosen = random.SystemRandom().choice(eligible)

    if chosen is None:
        with connect_db() as db:
            db.execute("UPDATE contests SET status='finished' WHERE id=? AND status='drawing'", (contest_id,))
        try:
            await bot.send_message(
                chat_id=CHANNEL_ID,
                text=f"🏁 <b>Конкурс #{contest_id} завершён.</b>\nПодходящих участников не нашлось.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            logger.exception("Не удалось опубликовать пустые итоги конкурса #%s", contest_id)
        return

    uid, username, full_name = chosen
    deadline = (datetime.now(timezone.utc) + timedelta(minutes=claim_minutes)).isoformat()
    with connect_db() as db:
        db.execute(
            "UPDATE contests SET winner_id=?,winner_username=?,claim_deadline=?,status='awaiting_claim' WHERE id=? AND status='drawing'",
            (uid, username, deadline, contest_id),
        )
    player = f"@{escape(username)}" if username else f'<a href="tg://user?id={uid}">{escape(full_name or str(uid))}</a>'
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎁 Подтвердить получение приза", callback_data=f"contest_claim:{contest_id}")
    ]])
    try:
        await bot.send_message(
            chat_id=CHANNEL_ID,
            text=(
                f"🏆 <b>Итоги конкурса #{contest_id}</b>\n"
                f"👤 Победитель: {player}\n\n"
                f"У тебя есть <b>{claim_minutes} мин.</b>, чтобы подтвердить получение приза."
            ),
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML,
            reply_to_message_id=post_message_id,
        )
    except Exception:
        logger.exception("Не удалось опубликовать победителя конкурса #%s", contest_id)


@router.message(Command("contest"))
async def contest_start(message: Message, state: FSMContext):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Создавать конкурсы могут только администраторы.")
        return
    if message.chat.type != "private":
        await message.answer("Открой личные сообщения с ботом и ответь командой /contest на фото конкурса.")
        return
    source = message.reply_to_message
    if not source or not source.photo:
        await message.answer("📸 Сначала отправь фото, затем ответь на него командой /contest.")
        return
    await state.clear()
    await state.update_data(photo_file_id=source.photo[-1].file_id)
    if source.caption:
        await state.update_data(post_text=source.caption)
        await state.set_state(ContestForm.subscription_enabled)
        await message.answer(
            "📝 Текст конкурса взял из подписи к фото.\n\n"
            "📢 Нужна ли обязательная подписка на каналы, указанные далее? Ответь «да» или «нет»."
        )
    else:
        await state.set_state(ContestForm.text)
        await message.answer("Напиши текст конкурса. Он будет опубликован вместе с фото.")


@router.message(ContestForm.text, F.text)
async def contest_text_step(message: Message, state: FSMContext):
    await state.update_data(post_text=message.text)
    await state.set_state(ContestForm.subscription_enabled)
    await message.answer("📢 Нужна ли обязательная подписка на каналы, указанные далее? Ответь «да» или «нет».")


@router.message(ContestForm.subscription_enabled, F.text)
async def contest_subscription_setting_step(message: Message, state: FSMContext):
    value = message.text.strip().lower()
    if value not in {"да", "нет", "1", "0", "включить", "выключить"}:
        await message.answer("Ответь «да» или «нет»: нужна ли обязательная подписка?")
        return
    await state.update_data(subscription_enabled=value in {"да", "1", "включить"})
    await state.set_state(ContestForm.captcha_enabled)
    await message.answer("🧩 Включить капчу перед участием? Ответь «да» или «нет».")


@router.message(ContestForm.captcha_enabled, F.text)
async def contest_captcha_setting_step(message: Message, state: FSMContext):
    value = message.text.strip().lower()
    if value not in {"да", "нет", "1", "0", "включить", "выключить"}:
        await message.answer("Ответь «да» или «нет»: включить капчу?")
        return
    await state.update_data(captcha_enabled=value in {"да", "1", "включить"})
    await state.set_state(ContestForm.recheck_5m_enabled)
    await message.answer("⏱ Проверять подписку повторно через 5 минут после участия? Ответь «да» или «нет».")


@router.message(ContestForm.recheck_5m_enabled, F.text)
async def contest_recheck_setting_step(message: Message, state: FSMContext):
    value = message.text.strip().lower()
    if value not in {"да", "нет", "1", "0", "включить", "выключить"}:
        await message.answer("Ответь «да» или «нет»: нужна повторная проверка через 5 минут?")
        return
    await state.update_data(recheck_5m_enabled=value in {"да", "1", "включить"})
    await state.set_state(ContestForm.conditions)
    await message.answer(
        "Напиши дополнительные условия: реакция, уведомления, комментарии и т.п. "
        "Они будут показаны в посте конкурса. Нужен ли скриншот для подтверждения — выберешь на следующем шаге. Если условий нет — напиши «нет»."
    )


@router.message(ContestForm.conditions, F.text)
async def contest_conditions_step(message: Message, state: FSMContext):
    value = message.text.strip()
    if value.lower() in {"нет", "-", "не нужно", "без условий"}:
        value = ""
    await state.update_data(conditions_text=value)
    await state.set_state(ContestForm.channels)
    await message.answer(
        "📌 Укажи каналы или чаты для проверки подписки через пробел/запятую (например: @channel1 @group1). "
        "Бот должен быть администратором в них. Если не нужна проверка — напиши «нет»."
    )


@router.message(ContestForm.channels, F.text)
async def contest_channels_step(message: Message, state: FSMContext):
    channels = contest_channels_from_text(message.text)
    await state.update_data(required_channels=channels)
    await state.set_state(ContestForm.screenshot_required)
    await message.answer(
        "📸 Нужны ли скриншоты для участия?\n"
        "Напиши «да» — участник отправляет скриншот в личные сообщения боту.\n"
        "Напиши «нет» — достаточно нажать «Участвовать», и он сразу попадёт в список."
    )


@router.message(ContestForm.screenshot_required, F.text)
async def contest_screenshot_required_step(message: Message, state: FSMContext):
    value = message.text.strip().lower()
    if value not in {"да", "нет", "нужны", "не нужны", "1", "0"}:
        await message.answer("Ответь «да» или «нет»: нужны ли скриншоты для участия?")
        return
    required = value in {"да", "нужны", "1"}
    await state.update_data(screenshot_required=required)
    await state.set_state(ContestForm.publish_at)
    await message.answer(
        "🕒 Когда опубликовать конкурс?\n"
        "Напиши «сейчас» или дату и время по Вильнюсу в формате <code>20.12.2026 18:30</code>.",
        parse_mode=ParseMode.HTML,
    )


@router.message(ContestForm.publish_at, F.text)
async def contest_publish_step(message: Message, state: FSMContext):
    raw = message.text.strip().lower()
    if raw in {"сейчас", "немедленно", "сразу"}:
        publish_at = datetime.now(timezone.utc)
    else:
        try:
            publish_at = contest_parse_local_datetime(message.text)
        except ValueError:
            await message.answer("❌ Не понял дату. Пример: <code>20.12.2026 18:30</code> или «сейчас».", parse_mode=ParseMode.HTML)
            return
    if publish_at < datetime.now(timezone.utc) - timedelta(seconds=30):
        await message.answer("❌ Время публикации уже прошло. Укажи будущее время или «сейчас».")
        return
    await state.update_data(publish_at=publish_at.isoformat())
    await state.set_state(ContestForm.finish_mode)
    await message.answer(
        "🏁 Как определять окончание конкурса?\n"
        "Напиши <b>время</b> — итоги в заданную дату.\n"
        "Или <b>участники</b> — итоги при достижении нужного количества.",
        parse_mode=ParseMode.HTML,
    )


@router.message(ContestForm.finish_mode, F.text)
async def contest_finish_mode_step(message: Message, state: FSMContext):
    mode = message.text.strip().lower()
    if mode not in {"время", "участники"}:
        await message.answer("Напиши только «время» или «участники».")
        return
    await state.update_data(finish_mode=mode)
    await state.set_state(ContestForm.finish_value)
    if mode == "время":
        await message.answer("Укажи дату и время подведения итогов по Вильнюсу: <code>21.12.2026 20:00</code>.", parse_mode=ParseMode.HTML)
    else:
        await message.answer("Сколько участников нужно набрать для подведения итогов? Напиши число, например <code>100</code>.", parse_mode=ParseMode.HTML)


@router.message(ContestForm.finish_value, F.text)
async def contest_finish_value_step(message: Message, state: FSMContext):
    data = await state.get_data()
    if data["finish_mode"] == "время":
        try:
            finish_at = contest_parse_local_datetime(message.text)
        except ValueError:
            await message.answer("❌ Неверная дата. Пример: <code>21.12.2026 20:00</code>.", parse_mode=ParseMode.HTML)
            return
        publish_at = datetime.fromisoformat(data["publish_at"])
        if finish_at <= publish_at:
            await message.answer("❌ Итоги должны быть позже публикации конкурса.")
            return
        await state.update_data(finish_at=finish_at.isoformat(), target_count=None)
    else:
        raw = message.text.strip()
        if not raw.isdigit() or int(raw) < 1:
            await message.answer("Укажи целое число участников больше нуля.")
            return
        await state.update_data(finish_at=None, target_count=int(raw))
    await state.set_state(ContestForm.claim_minutes)
    await message.answer("⏳ Сколько минут дать победителю на подтверждение приза? Напиши число от 1 до 1440.")


@router.message(ContestForm.claim_minutes, F.text)
async def contest_claim_minutes_step(message: Message, state: FSMContext):
    raw = message.text.strip()
    if not raw.isdigit() or not 1 <= int(raw) <= 1440:
        await message.answer("Укажи число от 1 до 1440 минут.")
        return
    await state.update_data(claim_minutes=int(raw))
    await state.set_state(ContestForm.guaranteed)
    await message.answer("🎯 Гарантированный победитель: отправь @username или напиши «нет». Он должен быть участником конкурса.")


@router.message(ContestForm.guaranteed, F.text)
async def contest_guaranteed_step(message: Message, state: FSMContext):
    guaranteed = message.text.strip()
    if guaranteed.lower() in {"нет", "-", "без", "не нужен"}:
        guaranteed = None
    else:
        if not guaranteed.startswith("@") or len(guaranteed) < 3:
            await message.answer("Укажи @username или напиши «нет».")
            return
        username = guaranteed[1:].lower()
        with connect_db() as db:
            known = db.execute("SELECT 1 FROM users WHERE lower(username)=? LIMIT 1", (username,)).fetchone()
        if not known:
            await message.answer("❌ Этого пользователя бот ещё не знает. Пусть он запустит бота и зарегистрируется, затем укажи его снова.")
            return
        guaranteed = "@" + username
    data = await state.get_data()
    with connect_db() as db:
        cur = db.execute(
            "INSERT INTO contests(photo_file_id,post_text,required_channels,subscription_enabled,captcha_enabled,recheck_5m_enabled,publish_at,finish_at,target_count,claim_minutes,guaranteed_username,created_by,created_at,conditions_text,screenshot_required) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                data["photo_file_id"], data["post_text"], json.dumps(data.get("required_channels", []), ensure_ascii=False),
                int(data.get("subscription_enabled", True)), int(data.get("captcha_enabled", True)),
                int(data.get("recheck_5m_enabled", False)),
                data["publish_at"], data.get("finish_at"), data.get("target_count"), data["claim_minutes"],
                guaranteed, message.from_user.id, datetime.now(timezone.utc).isoformat(), data.get("conditions_text", ""),
                int(data.get("screenshot_required", True)),
            ),
        )
        contest_id = cur.lastrowid
    await state.clear()
    mode_text = contest_local_time(data["finish_at"]) if data.get("finish_at") else f'{data.get("target_count")} участников'
    channel_text = ", ".join(data.get("required_channels", [])) or "нет"
    await message.answer(
        f"✅ <b>Конкурс #{contest_id} создан!</b>\n\n"
        f"📢 Публикация: {contest_local_time(data['publish_at'])}\n"
        f"📌 Каналы: {escape(channel_text)}\n"
        f"🔔 Обязательная подписка: {'да' if data.get('subscription_enabled', True) else 'нет'}\n"
        f"🧩 Капча: {'да' if data.get('captcha_enabled', True) else 'нет'}\n"
        f"⏱ Проверка через 5 минут: {'да' if data.get('recheck_5m_enabled', False) else 'нет'}\n"
        f"📝 Доп. условия: {escape(data.get('conditions_text') or 'нет')}\n"
        f"📸 Скриншот: {'нужен' if data.get('screenshot_required', True) else 'не нужен'}\n"
        f"🏁 Итоги: {escape(mode_text)}\n"
        f"⏳ Подтверждение победителя: {data['claim_minutes']} мин.\n"
        f"🎯 Гарантированный победитель: {escape(guaranteed or 'нет')}\n\n"
        f"Управление: /contests, /contest_cancel {contest_id}, /contest_reroll {contest_id}",
        parse_mode=ParseMode.HTML,
    )
    log_action(f"Создан конкурс #{contest_id}", actor_id=message.from_user.id)


@router.message(Command("contests"))
async def contests_list_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        return
    with connect_db() as db:
        rows = db.execute(
            "SELECT c.id,c.status,c.publish_at,c.finish_at,c.target_count,c.winner_username,"
            "(SELECT COUNT(*) FROM contest_participants p WHERE p.contest_id=c.id) "
            "FROM contests c ORDER BY c.id DESC LIMIT 15"
        ).fetchall()
    if not rows:
        await message.answer("Конкурсов пока нет.")
        return
    labels = {"scheduled":"запланирован", "countdown":"обратный отсчёт", "open":"идёт", "awaiting_claim":"ожидает подтверждения", "drawing":"подводим итоги", "finished":"завершён", "cancelled":"отменён"}
    lines = ["📋 <b>Последние конкурсы</b>"]
    for cid, status, pub, finish, target, winner, count in rows:
        ending = contest_local_time(finish) if finish else f"{target} участников"
        lines.append(f"#{cid} — {labels.get(status,status)} | 👥 {count} участников | старт {contest_local_time(pub)} | итог: {ending}" + (f" | победитель @{escape(winner)}" if winner else ""))
    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)



@router.message(Command("contest_finish"))
async def contest_finish_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: /contest_finish ID")
        return
    cid = int(parts[1])
    with connect_db() as db:
        row = db.execute("SELECT status FROM contests WHERE id=?", (cid,)).fetchone()
    if not row or row[0] != "open":
        await message.answer("❌ Конкурс должен быть опубликован и идти.")
        return
    await contest_draw(cid, "Администратор завершил конкурс вручную")
    await message.answer(f"🏁 Запустил итоги конкурса #{cid}.")


@router.message(Command("contest_check"))
async def contest_check_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3 or not parts[1].isdigit():
        await message.answer("Формат: /contest_check ID @username")
        return
    cid = int(parts[1])
    username = parts[2].lstrip("@").lower()
    with connect_db() as db:
        row = db.execute(
            "SELECT user_id,username,full_name,proof_file_id,proof_status FROM contest_participants "
            "WHERE contest_id=? AND lower(username)=?",
            (cid, username),
        ).fetchone()
    if not row:
        await message.answer("Участник с таким username не найден в этом конкурсе.")
        return
    if not row[3]:
        await message.answer("У участника нет скриншота.")
        return
    await bot.send_photo(
        chat_id=message.chat.id, photo=row[3],
        caption=f"📸 Доказательство конкурса #{cid}\nУчастник: @{escape(row[1] or username)}\nСтатус: {escape(row[4] or 'pending')}",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("contest_cancel"))
async def contest_cancel_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: /contest_cancel ID")
        return
    with connect_db() as db:
        cur = db.execute(
            "UPDATE contests SET status='cancelled' WHERE id=? AND status IN ('scheduled','countdown','open','drawing','awaiting_claim')",
            (int(parts[1]),),
        )
    await message.answer("✅ Конкурс отменён." if cur.rowcount else "Активный конкурс с таким ID не найден.")


@router.message(Command("contest_reroll"))
async def contest_reroll_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: /contest_reroll ID")
        return
    cid = int(parts[1])
    with connect_db() as db:
        row = db.execute("SELECT winner_id,status,winners_history FROM contests WHERE id=?", (cid,)).fetchone()
        if not row or row[1] not in {"open","awaiting_claim"}:
            await message.answer("Этот конкурс нельзя перевыбрать.")
            return
        history = json.loads(row[2] or "[]")
        if row[0] and row[0] not in history:
            history.append(row[0])
        db.execute("UPDATE contests SET status='open',winner_id=NULL,winner_username=NULL,claim_deadline=NULL,winners_history=? WHERE id=?", (json.dumps(history),cid))
    await contest_draw(cid, "Ручной перевыбор")
    await message.answer("🔄 Победитель выбран заново.")


def contest_setting(key, default="0"):
    with connect_db() as db:
        row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return (row[0] if row else default) == "1"


def set_contest_setting(key, enabled):
    with connect_db() as db:
        db.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, "1" if enabled else "0"),
        )


@router.message(Command("contest_settings"))
async def contest_settings_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        return
    sub = contest_setting("contest_subscription_enabled", "1")
    captcha = contest_setting("contest_captcha_enabled", "1")
    recheck = contest_setting("contest_recheck_5m_enabled", "0")
    await message.answer(
        "⚙️ <b>Настройки конкурсов</b>\n\n"
        "Теперь параметры задаются отдельно при создании каждого конкурса. "
        "После отправки фото и текста бот спросит про обязательную подписку, капчу и повторную проверку через 5 минут.\n\n"
        "Эти параметры не влияют на уже созданные конкурсы.",
        parse_mode=ParseMode.HTML,
    )


async def contest_toggle_command(message: Message, key, enabled, title):
    if not message.from_user or not is_admin(message.from_user.id):
        return
    set_contest_setting(key, enabled)
    await message.answer(f"✅ {title}: {'включена' if enabled else 'выключена'}.")


@router.message(Command("contest_sub_on"))
async def contest_sub_on(message: Message):
    await contest_toggle_command(message, "contest_subscription_enabled", True, "Обязательная подписка")


@router.message(Command("contest_sub_off"))
async def contest_sub_off(message: Message):
    await contest_toggle_command(message, "contest_subscription_enabled", False, "Обязательная подписка")


@router.message(Command("contest_captcha_on"))
async def contest_captcha_on(message: Message):
    await contest_toggle_command(message, "contest_captcha_enabled", True, "Капча")


@router.message(Command("contest_captcha_off"))
async def contest_captcha_off(message: Message):
    await contest_toggle_command(message, "contest_captcha_enabled", False, "Капча")


@router.message(Command("contest_recheck5_on"))
async def contest_recheck5_on(message: Message):
    await contest_toggle_command(message, "contest_recheck_5m_enabled", True, "Повторная проверка подписки через 5 минут")


@router.message(Command("contest_recheck5_off"))
async def contest_recheck5_off(message: Message):
    await contest_toggle_command(message, "contest_recheck_5m_enabled", False, "Повторная проверка подписки через 5 минут")


async def contest_register_participant(contest_id, user, proof_file_id=None):
    now = datetime.now(timezone.utc)
    with connect_db() as db:
        option = db.execute("SELECT recheck_5m_enabled FROM contests WHERE id=?", (contest_id,)).fetchone()
    delayed = bool(option and option[0])
    status = "pending_recheck" if delayed else ("pending" if proof_file_id else "approved")
    with connect_db() as db:
        db.execute(
            "INSERT INTO contest_participants(contest_id,user_id,username,full_name,joined_at,proof_file_id,proof_status) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(contest_id,user_id) DO UPDATE SET "
            "username=excluded.username,full_name=excluded.full_name,joined_at=excluded.joined_at,"
            "proof_file_id=COALESCE(excluded.proof_file_id,contest_participants.proof_file_id),proof_status=excluded.proof_status",
            (contest_id,user.id,user.username,user.full_name,now.isoformat(),proof_file_id,status),
        )
        if delayed:
            db.execute(
                "INSERT INTO contest_rechecks(contest_id,user_id,check_at) VALUES(?,?,?) "
                "ON CONFLICT(contest_id,user_id) DO UPDATE SET check_at=excluded.check_at",
                (contest_id,user.id,(now+timedelta(minutes=5)).isoformat()),
            )
        count = db.execute(
            "SELECT COUNT(*) FROM contest_participants WHERE contest_id=? AND proof_status!='pending_recheck'",
            (contest_id,),
        ).fetchone()[0]
        target = db.execute("SELECT target_count,post_message_id FROM contests WHERE id=?", (contest_id,)).fetchone()
    if target and target[1]:
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=f"🎉 Участвовать · {count}", url=f"https://t.me/{(await bot.get_me()).username}?start=contest_{contest_id}")
        ]])
        try:
            await bot.edit_message_reply_markup(chat_id=CHANNEL_ID,message_id=target[1],reply_markup=keyboard)
        except Exception:
            logger.exception("Не удалось обновить счётчик конкурса #%s",contest_id)
    if target and target[0] and count >= target[0]:
        asyncio.create_task(contest_draw(contest_id, "Набрано нужное количество участников"))
    return count, delayed


def create_contest_shape_captcha():
    """Generate a very simple captcha with exactly three or four squares."""
    image = Image.new("RGB", (640, 420), "#f7f8fc")
    draw = ImageDraw.Draw(image)
    try:
        title_font = ImageFont.truetype("DejaVuSans-Bold.ttf", 30)
        small_font = ImageFont.truetype("DejaVuSans.ttf", 22)
    except OSError:
        title_font = ImageFont.load_default()
        small_font = ImageFont.load_default()

    correct = random.choice([3, 4])
    draw.rounded_rectangle((14, 14, 626, 406), radius=24, fill="white", outline="#d9deea", width=3)
    draw.text((34, 30), "ПРОВЕРКА УЧАСТИЯ", fill="#20283a", font=title_font)
    draw.text((36, 82), "Сколько квадратов на картинке?", fill="#596579", font=small_font)

    positions = [(190, 205), (450, 205), (190, 330), (450, 330)]
    random.shuffle(positions)
    palette = ["#3978d6", "#e05b55", "#28a879", "#a05acb"]
    for index, (cx, cy) in enumerate(positions[:correct]):
        size = random.randint(34, 42)
        color = random.choice(palette)
        draw.rectangle(
            (cx - size, cy - size, cx + size, cy + size),
            fill=color,
            outline="#263247",
            width=4,
        )

    draw.text((36, 365), "Выбери правильное количество", fill="#7a8496", font=small_font)
    output = io.BytesIO()
    image.save(output, format="PNG")
    output.seek(0)
    return output, correct, "квадратов"

@router.callback_query(lambda q: q.data and q.data.startswith("contest_captcha:"))
async def contest_captcha_callback(query: CallbackQuery):
    user = query.from_user
    if not user:
        await query.answer("Не удалось определить участника.", show_alert=True)
        return
    try:
        _, cid_raw, answer_raw = query.data.split(":")
        cid, answer = int(cid_raw), int(answer_raw)
    except Exception:
        await query.answer("Капча устарела. Нажми «Участвовать» ещё раз.", show_alert=True)
        return
    with connect_db() as db:
        row = db.execute(
            "SELECT answer,expires_at FROM contest_captcha_requests WHERE contest_id=? AND user_id=?",
            (cid,user.id),
        ).fetchone()
    if not row or datetime.fromisoformat(row[1]) < datetime.now(timezone.utc):
        await query.answer("Время капчи истекло. Нажми «Участвовать» ещё раз.", show_alert=True)
        return
    if answer != row[0]:
        await query.answer("❌ Неверно. Попробуй ещё раз.", show_alert=True)
        return
    with connect_db() as db:
        db.execute("DELETE FROM contest_captcha_requests WHERE contest_id=? AND user_id=?", (cid,user.id))
        contest = db.execute(
            "SELECT required_channels,conditions_text,status,screenshot_required,subscription_enabled FROM contests WHERE id=?", (cid,)
        ).fetchone()
    if not contest or contest[2] != "open":
        await query.answer("Конкурс уже завершён.", show_alert=True)
        return
    channels = json.loads(contest[0] or "[]") if bool(contest[4]) else []
    ok, missing = await contest_membership_ok(user.id, channels)
    if ok is not True:
        await query.answer(f"Подписка не подтверждена: {missing or 'попробуй позже'}.", show_alert=True)
        return
    if contest[3]:
        with connect_db() as db:
            db.execute(
                "INSERT INTO contest_proof_requests(contest_id,user_id,requested_at) VALUES(?,?,?) "
                "ON CONFLICT(contest_id,user_id) DO UPDATE SET requested_at=excluded.requested_at",
                (cid,user.id,datetime.now(timezone.utc).isoformat()),
            )
        await bot.send_message(
            user.id,
            f"✅ Капча пройдена!\n\n📋 Условия: {escape(contest[1] or 'Выполни условия конкурса.')}\n\nОтправь скриншот сюда.",
            parse_mode=ParseMode.HTML,
        )
        await query.answer("✅ Капча пройдена! Отправь скриншот боту.", show_alert=True)
        return
    count, delayed = await contest_register_participant(cid, user)
    await query.answer(
        "✅ Капча пройдена! Ты участвуешь." + (" Подписка будет повторно проверена через 5 минут." if delayed else ""),
        show_alert=True,
    )


async def contest_begin_for_user(cid, user):
    """Begin contest participation from either the channel button or a bot deep link."""
    with connect_db() as db:
        row = db.execute(
            "SELECT required_channels,conditions_text,status,screenshot_required,subscription_enabled,captcha_enabled FROM contests WHERE id=?",
            (cid,),
        ).fetchone()
        existing = db.execute(
            "SELECT proof_file_id,proof_status FROM contest_participants WHERE contest_id=? AND user_id=?",
            (cid,user.id),
        ).fetchone()
    if not row or row[2] != "open":
        return "❌ Конкурс уже недоступен."
    if existing and existing[1] != "pending_recheck":
        return "✅ Ты уже участвуешь в этом конкурсе!"
    channels = json.loads(row[0] or "[]") if bool(row[4]) else []
    ok, missing = await contest_membership_ok(user.id, channels)
    if ok is None:
        return f"⚠️ Не удалось проверить подписку на {missing}. Сообщи администратору."
    if not ok:
        return f"📢 Сначала подпишись на {missing}, затем снова нажми «Участвовать»."

    if bool(row[5]):
        captcha_image, correct, shape_label = create_contest_shape_captcha()
        options = [3, 4]
        random.shuffle(options)
        expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        with connect_db() as db:
            db.execute(
                "INSERT INTO contest_captcha_requests(contest_id,user_id,answer,expires_at) VALUES(?,?,?,?) "
                "ON CONFLICT(contest_id,user_id) DO UPDATE SET answer=excluded.answer,expires_at=excluded.expires_at",
                (cid,user.id,correct,expires),
            )
        from aiogram.types import BufferedInputFile
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=str(value), callback_data=f"contest_captcha:{cid}:{value}") for value in options
        ]])
        await bot.send_photo(
            user.id,
            photo=BufferedInputFile(captcha_image.getvalue(), filename="contest_captcha.png"),
            caption=f"🧩 <b>Проверка перед участием в конкурсе #{cid}</b>\n\nПосчитай, сколько <b>{shape_label}</b> на картинке.\nВыбери правильный ответ в течение 5 минут.",
            reply_markup=keyboard,
            parse_mode=ParseMode.HTML,
        )
        return "🧩 Проверка открыта в личных сообщениях. Реши капчу, и бот автоматически добавит тебя в конкурс."

    if row[3]:
        with connect_db() as db:
            db.execute(
                "INSERT INTO contest_proof_requests(contest_id,user_id,requested_at) VALUES(?,?,?) "
                "ON CONFLICT(contest_id,user_id) DO UPDATE SET requested_at=excluded.requested_at",
                (cid,user.id,datetime.now(timezone.utc).isoformat()),
            )
        await bot.send_message(
            user.id,
            f"🎉 <b>Ты почти участвуешь в конкурсе #{cid}!</b>\n\n📋 <b>Условия:</b>\n{escape(row[1] or 'Выполни условия конкурса.')}\n\nОтправь сюда скриншот выполнения условий.",
            parse_mode=ParseMode.HTML,
        )
        return "📸 Отправил условия в личные сообщения. Пришли скриншот, чтобы завершить участие."

    count, delayed = await contest_register_participant(cid, user)
    return "✅ Ты участвуешь в конкурсе!" + (f" Подписка будет повторно проверена через 5 минут. Сейчас участников: {count}." if delayed else f" Сейчас участников: {count}.")


@router.callback_query(lambda q: q.data and q.data.startswith("contest_join:"))
async def contest_join_callback(query: CallbackQuery):
    user = query.from_user
    if not user:
        await query.answer("Не удалось определить участника.", show_alert=True)
        return
    try:
        cid = int(query.data.split(":",1)[1])
        result = await contest_begin_for_user(cid, user)
    except Exception:
        logger.exception("Ошибка запуска участия в конкурсе из кнопки")
        result = "⚠️ Не получилось начать участие. Попробуй ещё раз или сообщи администратору."
    await query.answer(result, show_alert=True)


@router.message(F.photo, F.chat.type == "private")
async def contest_proof_photo_handler(message: Message):
    if not message.from_user:
        return
    with connect_db() as db:
        pending = db.execute(
            "SELECT r.contest_id,c.status,c.required_channels,c.subscription_enabled FROM contest_proof_requests r "
            "JOIN contests c ON c.id=r.contest_id WHERE r.user_id=? ORDER BY r.requested_at DESC LIMIT 1",
            (message.from_user.id,),
        ).fetchone()
    if not pending:
        return
    cid, status, channels_raw = pending[:3]
    if status != "open":
        with connect_db() as db:
            db.execute("DELETE FROM contest_proof_requests WHERE contest_id=? AND user_id=?", (cid,message.from_user.id))
        await message.answer("Этот конкурс уже завершён или закрыт. Скриншот не принят.")
        return
    channels = json.loads(channels_raw or "[]") if bool(pending[3]) else []
    ok, missing = await contest_membership_ok(message.from_user.id, channels)
    if ok is None:
        await message.answer(f"Не получилось проверить подписку на {missing}. Попробуй позже.")
        return
    if not ok:
        await message.answer(f"Ты отписался от {missing}. Подпишись и отправь скриншот ещё раз.")
        return
    proof_file_id = message.photo[-1].file_id
    with connect_db() as db:
        db.execute("DELETE FROM contest_proof_requests WHERE contest_id=? AND user_id=?", (cid,message.from_user.id))
    count, delayed = await contest_register_participant(cid, message.from_user, proof_file_id)
    await message.answer(
        f"✅ Скриншот принят! Ты " + ("попал в список ожидания проверки подписки на 5 минут." if delayed else "участвуешь в конкурсе!") +
        f"\n👥 Сейчас участников: {count}."
    )



@router.callback_query(lambda q: q.data and q.data.startswith("contest_claim:"))
async def contest_claim_callback(query: CallbackQuery):
    cid = int(query.data.split(":",1)[1])
    with connect_db() as db:
        row = db.execute("SELECT winner_id,status,claim_deadline FROM contests WHERE id=?", (cid,)).fetchone()
        if not row or row[1] != "awaiting_claim":
            await query.answer("Подтверждение уже недоступно.", show_alert=True)
            return
        if row[2] and datetime.fromisoformat(row[2]) <= datetime.now(timezone.utc):
            await query.answer("Время подтверждения уже истекло.", show_alert=True)
            return
        if row[0] != query.from_user.id:
            await query.answer("Эта кнопка предназначена победителю.", show_alert=True)
            return
        db.execute("UPDATE contests SET status='finished',claim_deadline=NULL WHERE id=?", (cid,))
    await query.answer("🎉 Победа подтверждена!")
    try:
        await query.message.reply(
            f"✅ Победитель конкурса #{cid} подтвердил получение приза. Администратор свяжется с ним."
        )
    except Exception:
        pass
    log_action(f"Победитель подтвердил конкурс #{cid}", actor_id=query.from_user.id)


async def contest_scheduler():
    while True:
        try:
            now = datetime.now(timezone.utc)
            with connect_db() as db:
                scheduled = db.execute(
                    "SELECT id FROM contests WHERE status='scheduled' AND publish_at<=?",
                    ((now + timedelta(seconds=10)).isoformat(),),
                ).fetchall()
                open_due = db.execute(
                    "SELECT id FROM contests WHERE status='open' AND finish_at IS NOT NULL AND finish_at<=?",
                    (now.isoformat(),),
                ).fetchall()
                expired = db.execute(
                    "SELECT id,winner_id,winners_history FROM contests WHERE status='awaiting_claim' AND claim_deadline<=?",
                    (now.isoformat(),),
                ).fetchall()
                rechecks = db.execute(
                    "SELECT r.contest_id,r.user_id,c.required_channels,c.target_count,c.post_message_id,c.subscription_enabled "
                    "FROM contest_rechecks r JOIN contests c ON c.id=r.contest_id "
                    "WHERE r.check_at<=? AND c.status='open'",
                    (now.isoformat(),),
                ).fetchall()
                for (cid,) in scheduled:
                    db.execute(
                        "UPDATE contests SET status='countdown' WHERE id=? AND status='scheduled'",
                        (cid,),
                    )
                countdowns = db.execute(
                    "SELECT id FROM contests WHERE status='countdown'"
                ).fetchall()
            for (cid,) in countdowns:
                if cid not in contest_countdown_tasks:
                    task = asyncio.create_task(contest_countdown(cid))
                    contest_countdown_tasks[cid] = task
            for cid, uid, channels_raw, target_count, post_message_id, subscription_enabled in rechecks:
                channels = json.loads(channels_raw or "[]") if bool(subscription_enabled) else []
                ok, missing = await contest_membership_ok(uid, channels)
                if ok is None:
                    with connect_db() as db:
                        db.execute(
                            "UPDATE contest_rechecks SET check_at=? WHERE contest_id=? AND user_id=?",
                            ((now+timedelta(minutes=2)).isoformat(),cid,uid),
                        )
                    continue
                with connect_db() as db:
                    db.execute("DELETE FROM contest_rechecks WHERE contest_id=? AND user_id=?", (cid,uid))
                    if ok:
                        db.execute(
                            "UPDATE contest_participants SET proof_status=CASE WHEN proof_file_id IS NULL THEN 'approved' ELSE 'pending' END "
                            "WHERE contest_id=? AND user_id=? AND proof_status='pending_recheck'",
                            (cid,uid),
                        )
                    else:
                        db.execute("DELETE FROM contest_participants WHERE contest_id=? AND user_id=? AND proof_status='pending_recheck'", (cid,uid))
                    count = db.execute(
                        "SELECT COUNT(*) FROM contest_participants WHERE contest_id=? AND proof_status!='pending_recheck'",
                        (cid,),
                    ).fetchone()[0]
                try:
                    await bot.send_message(
                        uid,
                        f"✅ Подписка повторно проверена через 5 минут. {'Ты остаёшься участником конкурса #' + str(cid) + '!' if ok else 'Ты отписался от обязательного канала, поэтому участие в конкурсе #' + str(cid) + ' отменено.'}",
                    )
                except Exception:
                    pass
                if post_message_id:
                    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text=f"🎉 Участвовать · {count}", callback_data=f"contest_join:{cid}")
                    ]])
                    try:
                        await bot.edit_message_reply_markup(chat_id=CHANNEL_ID,message_id=post_message_id,reply_markup=keyboard)
                    except Exception:
                        logger.exception("Не удалось обновить счётчик конкурса #%s после проверки подписки",cid)
                if ok and target_count and count >= target_count:
                    asyncio.create_task(contest_draw(cid, "Набрано нужное количество участников"))
            for (cid,) in open_due:
                await contest_draw(cid, "Наступило время итогов")
            for cid, winner_id, history_raw in expired:
                history = json.loads(history_raw or "[]")
                if winner_id and winner_id not in history:
                    history.append(winner_id)
                with connect_db() as db:
                    db.execute(
                        "UPDATE contests SET status='open',winner_id=NULL,winner_username=NULL,claim_deadline=NULL,winners_history=? WHERE id=? AND status='awaiting_claim'",
                        (json.dumps(history),cid),
                    )
                await contest_draw(cid, "Победитель не подтвердил получение")
        except Exception:
            logger.exception("Ошибка планировщика конкурсов")
        await asyncio.sleep(1)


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
Одна бесплатная попытка каждый день. Шанс получить подарок — 0,5%.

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

    # Deep link from the group opens the admin-only NFT 50/50 Mini App in private chat.
    start_parts = (message.text or "").split(maxsplit=1)
    payload = start_parts[1].strip() if len(start_parts) > 1 else ""
    if payload == "upgrader":
        base_url = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
        if not base_url.startswith("https://"):
            await message.answer("⚠️ Mini App не подключён: проверь WEBAPP_URL.")
            return
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="🎁 Открыть апгрейдер",
                web_app=WebAppInfo(url=base_url + "/upgrader?build=den-upgrader-assets-20261230-4"),
            )
        ]])
        await message.answer(
            "🎁 <b>GIFTCHANGE UPGRADER</b>\n\nНажми кнопку ниже, чтобы открыть апгрейдер.",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
        return
    if payload == "nft50":
        if not is_admin(user.id):
            await message.answer("⛔ Эта рулетка доступна только администраторам.")
            return
        base_url = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
        if not base_url.startswith("https://"):
            await message.answer("⚠️ Mini App не подключён: проверь WEBAPP_URL.")
            return
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🎰 Открыть NFT 50/50", web_app=WebAppInfo(url=base_url + "/nft50"))
        ]])
        await message.answer(
            "🎰 <b>NFT ROULETTE 50/50</b>\n\nВведи @username или Telegram ID игрока и запусти рулетку.\n🟢 50% — NFT\n🔴 50% — ничего",
            parse_mode=ParseMode.HTML, reply_markup=keyboard,
        )
        return
    if payload.startswith("contest_") and payload[8:].isdigit():
        contest_id = int(payload[8:])
        try:
            result = await contest_begin_for_user(contest_id, user)
            await message.answer(result, parse_mode=ParseMode.HTML)
        except Exception:
            logger.exception("Ошибка автоматического участия по deep link в конкурсе #%s", contest_id)
            await message.answer("⚠️ Не получилось начать участие. Попробуй нажать кнопку конкурса ещё раз или сообщи администратору.")
        return

    rows = []
    base_url = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
    is_upgrader = (message.text or "").split()[0].split("@")[0].lower() == "/upgrader"
    roulette_url = ((base_url + "/upgrader?build=den-upgrader-assets-20261230-4") if is_upgrader else (base_url + "/roulette-v9?build=20261224-2")) if base_url.startswith("https://") else ""
    if roulette_url.startswith("https://"):
        rows.append([InlineKeyboardButton(text=("🎁 Открыть апгрейдер" if is_upgrader else "🎡 Открыть рулетку"), web_app=WebAppInfo(url=roulette_url))])
    rows.append([InlineKeyboardButton(text="ℹ️ Возможности бота", callback_data="upcoming_update")])
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
    await message.answer(START_TEXT, parse_mode=ParseMode.HTML, disable_web_page_preview=True, reply_markup=keyboard)


# =========================
# УПРАВЛЕНИЕ РЕФЕРАЛЬНЫМИ ПРИГЛАШЕНИЯМИ
# =========================
@router.message(Command("invite_off"))
async def invite_off_command(message: Message):
    if not message.from_user or not is_owner(message.from_user.id):
        await message.answer("⛔ Команда доступна только владельцу бота.")
        return
    with connect_db() as db:
        db.execute("UPDATE settings SET value='0' WHERE key='referrals_enabled'")
        rows = db.execute("SELECT link FROM invite_link_history UNION SELECT link FROM invite_links").fetchall()
    revoked = failed = 0
    for (link,) in rows:
        try:
            await bot.revoke_chat_invite_link(chat_id=CHANNEL_ID, invite_link=link)
            revoked += 1
        except Exception:
            failed += 1
            logger.exception("Не удалось отозвать реферальную ссылку")
    await message.answer(f"⛔ <b>Приглашения отключены.</b>\nКоманда /invite заблокирована, начисление билетов остановлено.\nОтозвано ссылок: {revoked}; ошибок: {failed}.", parse_mode=ParseMode.HTML)


@router.message(Command("invite_on"))
async def invite_on_command(message: Message):
    if not message.from_user or not is_owner(message.from_user.id):
        await message.answer("⛔ Команда доступна только владельцу бота.")
        return
    with connect_db() as db:
        db.execute("UPDATE settings SET value='1' WHERE key='referrals_enabled'")
    await message.answer("✅ Приглашения снова включены. Команда /invite работает.")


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
    # Выдаём свежую ссылку, но сохраняем историю старых ссылок:
    # приглашения по ранее отправленным ссылкам тоже должны засчитываться.
    try:
        invite = await bot.create_chat_invite_link(
            chat_id=CHANNEL_ID,
            name=f"ref-{user.id}",
            creates_join_request=True,
        )
    except Exception:
        logger.exception("Не удалось создать личную ссылку приглашения для %s", user.id)
        await message.answer(
            "⚠️ <b>Не удалось создать ссылку.</b>\n\n"
            "Проверь, что бот — администратор канала и имеет право приглашать пользователей.",
            parse_mode=ParseMode.HTML,
        )
        return
    invite_url = invite.invite_link
    with connect_db() as db:
        db.execute(
            "INSERT OR IGNORE INTO invite_link_history(link, inviter_id) VALUES(?, ?)",
            (invite_url, user.id),
        )
        db.execute(
            "INSERT INTO invite_links(inviter_id, link) VALUES(?, ?) "
            "ON CONFLICT(inviter_id) DO UPDATE SET link=excluded.link",
            (user.id, invite_url),
        )
    await message.answer(
        "🔗 <b>Твоя личная ссылка для приглашения:</b>\n\n"
        f"{escape(invite_url)}\n\n"
        "Отправь её другу. Когда новый участник вступит в канал по этой ссылке, ты получишь один билет для рулетки.\n\n"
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
        return (chat.username or "").lower() == CHANNEL_ID[1:].lower()
    return str(chat.id) == CHANNEL_ID


@router.my_chat_member()
async def remember_group_when_bot_added(event):
    """Сохраняет группы сразу при добавлении бота, даже до первого сообщения."""
    chat = event.chat
    if chat.type not in ("group", "supergroup"):
        return
    try:
        with connect_db() as db:
            if event.new_chat_member.status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR):
                db.execute(
                    "INSERT INTO known_group_chats(chat_id,title,username,last_seen_at) VALUES(?,?,?,CURRENT_TIMESTAMP) "
                    "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title,username=excluded.username,last_seen_at=CURRENT_TIMESTAMP",
                    (chat.id, chat.title, chat.username),
                )
            elif event.new_chat_member.status in (ChatMemberStatus.LEFT, ChatMemberStatus.KICKED):
                db.execute("DELETE FROM known_group_chats WHERE chat_id=?", (chat.id,))
    except Exception:
        logger.exception("Не удалось обновить список групп при изменении статуса бота")


def update_mystery_quest_progress(db, user_id, quest_key, increment=1):
    """Update a one-time Mystery Box quest and credit one bonus opening when completed."""
    targets = {"invite_3": 3, "messages_500": 500}
    target = targets.get(quest_key)
    if target is None or increment <= 0:
        return False
    db.execute(
        "INSERT OR IGNORE INTO mystery_quest_progress(user_id,quest_key,progress,claimed) VALUES(?,?,0,0)",
        (user_id, quest_key),
    )
    row = db.execute(
        "SELECT progress,claimed FROM mystery_quest_progress WHERE user_id=? AND quest_key=?",
        (user_id, quest_key),
    ).fetchone()
    progress, claimed = row
    if claimed:
        return False
    progress = min(target, progress + int(increment))
    completed = progress >= target
    db.execute(
        "UPDATE mystery_quest_progress SET progress=?,claimed=?,updated_at=CURRENT_TIMESTAMP WHERE user_id=? AND quest_key=?",
        (progress, int(completed), user_id, quest_key),
    )
    if completed:
        db.execute(
            "INSERT INTO mystery_attempt_balances(user_id,attempts) VALUES(?,1) "
            "ON CONFLICT(user_id) DO UPDATE SET attempts=attempts+1",
            (user_id,),
        )
        return True
    return False


def inviter_for_link(invite_link):
    if not invite_link:
        return None
    with connect_db() as db:
        row = db.execute(
            "SELECT inviter_id FROM invite_link_history WHERE link=? "
            "UNION ALL SELECT inviter_id FROM invite_links WHERE link=? LIMIT 1",
            (invite_link, invite_link),
        ).fetchone()
    return row[0] if row else None


async def score_channel_join_request(user):
    """Проверяет только признаки, доступные Bot API; баллы не доказывают, что аккаунт фейковый."""
    if user.is_bot:
        return 100, ["Telegram пометил аккаунт как бота"], False
    score = 0
    reasons = []
    username = user.username or ""
    if not username:
        score += 2
        reasons.append("нет username")
    else:
        digits = sum(ch.isdigit() for ch in username)
        if re.fullmatch(r"[A-Za-z]{1,3}[0-9]{5,}", username):
            score += 3
            reasons.append("username похож на случайный набор с цифрами")
        elif digits >= 4 and digits / max(1, len(username)) >= 0.4:
            score += 2
            reasons.append("много цифр в username")
    has_photo = None
    try:
        photos = await bot.get_user_profile_photos(user_id=user.id, limit=1)
        has_photo = photos.total_count > 0
        if not has_photo:
            score += 2
            reasons.append("нет фотографии профиля")
    except Exception:
        logger.info("Не удалось проверить фото профиля заявки %s", user.id)
    if not (user.first_name or "").strip():
        score += 1
        reasons.append("пустое имя")
    return score, reasons, has_photo


async def process_approved_referral(user_id, username, inviter_id):
    if not referrals_enabled() or not inviter_id:
        return
    if inviter_id == user_id:
        security_event(inviter_id, "self_referral_link", 25,
                       f"попытка засчитать собственную ссылку; user={user_id}")
        return
    joined = SimpleNamespace(id=user_id, username=username)
    with connect_db() as db:
        cutoff = utc_timestamp_string(datetime.now(timezone.utc) - timedelta(minutes=10))
        recent = db.execute(
            "SELECT COUNT(*) FROM referrals WHERE inviter_id=? AND joined_at>=?",
            (inviter_id, cutoff),
        ).fetchone()[0]
        total = credit_referral(db, user_id, inviter_id)
        if total is not None:
            update_mystery_quest_progress(db, inviter_id, "invite_3", 1)
    if total is None:
        logger.info("Повторное приглашение: invited=%s inviter=%s", user_id, inviter_id)
        return
    await finish_referral_reward(joined, inviter_id, total, recent)
    await send_group_invite_notice(inviter_id, joined)


async def approve_channel_request(user_id, inviter_id=None, username=None):
    await bot.approve_chat_join_request(chat_id=CHANNEL_ID, user_id=user_id)
    with connect_db() as db:
        db.execute(
            "UPDATE pending_channel_join_requests SET status='approved' WHERE user_id=?",
            (user_id,),
        )
    await process_approved_referral(user_id, username, inviter_id)


@router.chat_join_request()
async def moderate_channel_join_request(event: ChatJoinRequest):
    if not is_target_channel(event.chat):
        return
    user = event.from_user
    invite_url = event.invite_link.invite_link if event.invite_link else None
    inviter_id = inviter_for_link(invite_url)
    score, reasons, has_photo = await score_channel_join_request(user)

    if user.is_bot:
        try:
            await bot.decline_chat_join_request(chat_id=event.chat.id, user_id=user.id)
            logger.info("Заявка Telegram-бота отклонена: %s", user.id)
        except Exception:
            logger.exception("Не удалось отклонить заявку бота %s", user.id)
        return

    with connect_db() as db:
        db.execute(
            "INSERT INTO pending_channel_join_requests "
            "(user_id,inviter_id,invite_link,username,first_name,last_name,is_premium,risk_score,risk_reasons,status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,'pending',CURRENT_TIMESTAMP) "
            "ON CONFLICT(user_id) DO UPDATE SET inviter_id=excluded.inviter_id,invite_link=excluded.invite_link,"
            "username=excluded.username,first_name=excluded.first_name,last_name=excluded.last_name,"
            "is_premium=excluded.is_premium,risk_score=excluded.risk_score,risk_reasons=excluded.risk_reasons,"
            "status='pending',created_at=CURRENT_TIMESTAMP",
            (user.id, inviter_id, invite_url, user.username, user.first_name, user.last_name,
             int(bool(user.is_premium)), score, "; ".join(reasons)),
        )

    # A clear profile is accepted automatically. Several weak signals send it to a human.
    if score < 4:
        try:
            await approve_channel_request(user.id, inviter_id, user.username)
            logger.info("Обычная заявка автоматически принята: user=%s score=%s", user.id, score)
        except Exception:
            logger.exception("Не удалось автоматически принять заявку %s", user.id)
        return

    details = [
        "⚠️ <b>Подозрительная заявка в канал</b>",
        f"👤 Имя: {escape(user.first_name or '—')}",
        f"🔗 Username: {('@' + escape(user.username)) if user.username else 'нет'}",
        f"🆔 ID: <code>{user.id}</code>",
        f"🖼️ Фото профиля: {'есть' if has_photo else ('нет' if has_photo is False else 'не удалось проверить')}",
        f"⭐ Premium: {'есть' if user.is_premium else 'нет'}",
        f"📊 Баллы подозрительных признаков: <b>{score}</b>",
        "Причины: " + (escape(", ".join(reasons)) if reasons else "неизвестны"),
        "",
        "Выбери, что сделать с заявкой:",
    ]
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Принять", callback_data=f"joinreq:approve:{user.id}"),
        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"joinreq:reject:{user.id}"),
    ]])
    sent = False
    for admin_id in {OWNER_ID, ADMIN_ID}:
        try:
            await bot.send_message(admin_id, "\n".join(details), parse_mode=ParseMode.HTML, reply_markup=keyboard)
            sent = True
        except Exception:
            logger.info("Не удалось отправить заявку на модерацию администратору %s", admin_id)
    if not sent:
        logger.warning("Подозрительная заявка %s сохранена, но уведомление администратору не доставлено", user.id)


@router.callback_query(lambda q: q.data and q.data.startswith("joinreq:"))
async def review_channel_join_request(query: CallbackQuery):
    if not query.from_user or not is_admin(query.from_user.id):
        await query.answer("⛔ Нет доступа.", show_alert=True)
        return
    try:
        _, action, raw_user_id = query.data.split(":")
        user_id = int(raw_user_id)
    except (ValueError, AttributeError):
        await query.answer("Некорректная заявка.")
        return
    with connect_db() as db:
        row = db.execute(
            "SELECT inviter_id,username,status FROM pending_channel_join_requests WHERE user_id=?",
            (user_id,),
        ).fetchone()
    if not row or row[2] != "pending":
        await query.answer("Заявка уже обработана или не найдена.", show_alert=True)
        return
    inviter_id, username, _status = row
    try:
        if action == "approve":
            await approve_channel_request(user_id, inviter_id, username)
            result = "✅ Заявка принята."
        elif action == "reject":
            await bot.decline_chat_join_request(chat_id=CHANNEL_ID, user_id=user_id)
            with connect_db() as db:
                db.execute(
                    "UPDATE pending_channel_join_requests SET status='rejected' WHERE user_id=?",
                    (user_id,),
                )
            result = "❌ Заявка отклонена."
        else:
            await query.answer("Неизвестное действие.")
            return
        if query.message:
            await query.message.edit_text(result + f"\nID: <code>{user_id}</code>", parse_mode=ParseMode.HTML)
        await query.answer("Готово")
    except Exception:
        logger.exception("Ошибка обработки join request %s", user_id)
        await query.answer("Не удалось обработать заявку. Проверь права бота в канале.", show_alert=True)


@router.chat_member()
async def track_referral(event: ChatMemberUpdated):
    """Отмечает выходы/возвраты и сохраняет реферальную связь без повторной выдачи билета."""
    if not is_target_channel(event.chat):
        return
    joined = event.new_chat_member.user
    was_member = is_active_member(event.old_chat_member)
    is_member = is_active_member(event.new_chat_member)

    if was_member and not is_member:
        with connect_db() as db:
            db.execute("UPDATE referrals SET is_member=0 WHERE referred_id=?", (joined.id,))
        logger.info("Реферал покинул канал: user=%s", joined.id)
        return

    if not is_member:
        return

    with connect_db() as db:
        db.execute("UPDATE referrals SET is_member=1 WHERE referred_id=?", (joined.id,))
        existing = db.execute(
            "SELECT inviter_id FROM referrals WHERE referred_id=?",
            (joined.id,),
        ).fetchone()
        pending = db.execute(
            "SELECT inviter_id FROM pending_channel_join_requests WHERE user_id=?",
            (joined.id,),
        ).fetchone()
    if existing:
        return
    if not referrals_enabled() or joined.is_bot:
        return

    invite_url = event.invite_link.invite_link if event.invite_link else None
    inviter_id = inviter_for_link(invite_url) if invite_url else None
    if not inviter_id and pending:
        inviter_id = pending[0]
    if inviter_id:
        await process_approved_referral(joined.id, joined.username, inviter_id)



async def finish_referral_reward(joined_user, inviter_id, total, recent):
    log_action("Новый реферал; начислен билет", actor_id=joined_user.id, target_id=inviter_id)
    if recent >= 4:
        security_event(inviter_id, "referral_velocity", 20,
                       f"{recent + 1} рефералов за последние 10 минут")
    try:
        await bot.send_message(
            inviter_id,
            "🎉 <b>По твоей ссылке вступил новый участник!</b>\n\n"
            f"🎟️ Билет за приглашение начислен. Билетов сейчас: {get_ticket_count(inviter_id)}\n"
            f"👥 Всего приглашено: {total}\n"
            "Испытай удачу в рулетке командой /gift.",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        logger.exception("Не удалось отправить личное уведомление о приглашении пользователю %s",
                         inviter_id)


async def send_group_invite_notice(inviter_id, joined_user):
    """Рассылает объявление о реферале во все известные группы, где бот присутствует."""
    with connect_db() as db:
        row = db.execute("SELECT username FROM users WHERE user_id=?", (inviter_id,)).fetchone()
        chat_rows = db.execute("SELECT chat_id FROM known_group_chats").fetchall()

    inviter_username = row[0] if row and row[0] else None
    if inviter_username:
        inviter_label = f'<a href="https://t.me/{escape(inviter_username, quote=True)}">@{escape(inviter_username)}</a>'
    else:
        inviter_label = f'<a href="tg://user?id={inviter_id}">ID {inviter_id}</a>'
    joined_label = f'<a href="tg://user?id={joined_user.id}">{escape(joined_user.full_name)}</a>'
    notice = (
        "🎉 <b>Новое приглашение в канал!</b>\n\n"
        f"👤 {inviter_label} пригласил(а) {joined_label}.\n"
        "🎟️ За приглашение начислен 1 билет!\n\n"
        "Хочешь тоже получить бесплатный билет? Введи /invite и приглашай друзей в наш канал."
    )
    for (chat_id,) in chat_rows:
        try:
            await bot.send_message(chat_id, notice, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        except Exception:
            logger.exception("Не удалось опубликовать реферальное уведомление в чате %s", chat_id)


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
@router.message(Command("gift", "roulette", "upgrader"))
async def gift_command(message: Message):
    user = message.from_user
    register_user(user.id, user.username)
    if await security_block_notice(message):
        return
    base_url = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
    is_upgrader = (message.text or "").split()[0].split("@")[0].lower() == "/upgrader"
    # Separate versioned URL for the gift upgrader; keep the classic roulette unchanged.
    roulette_url = ((base_url + "/upgrader?build=den-upgrader-assets-20261230-4") if is_upgrader else (base_url + "/roulette-v9?build=20261224-2")) if base_url.startswith("https://") else ""
    if not roulette_url.startswith("https://"):
        await message.answer(
            "🎡 Рулетка пока не подключена. Попробуй немного позже.",
            parse_mode=ParseMode.HTML,
        )
        return
    # Telegram разрешает Web App-кнопки только в личном чате с ботом.
    # В группах используем обычную URL-кнопку, чтобы не получать BUTTON_TYPE_INVALID.
    if message.chat.type == "private":
        roulette_button = InlineKeyboardButton(
            text=("🎁 Открыть апгрейдер" if is_upgrader else "🎡 Открыть рулетку"),
            web_app=WebAppInfo(url=roulette_url),
        )
    else:
        if is_upgrader:
            me = await bot.get_me()
            private_url = f"https://t.me/{me.username}?start=upgrader"
            roulette_button = InlineKeyboardButton(
                text="🎁 Открыть апгрейдер",
                url=private_url,
            )
        else:
            roulette_button = InlineKeyboardButton(
                text="🎡 Открыть рулетку",
                url=roulette_url,
            )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[roulette_button]])
    if is_upgrader:
        await message.answer(
            "🎁 <b>АПГРЕЙДЕР ПОДАРКОВ</b>\n\nВыбирай подарок из своего инвентаря или ставку звёздами, затем подбирай NFT-цель по актуальной рыночной цене.",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
    else:
        await message.answer(
            f"🎟️ У тебя {get_ticket_count(user.id)} билетов. Одна прокрутка стоит 1 билет.\n"
            "Шанс выигрыша — 20%.",
            reply_markup=keyboard,
        )


@router.message(Command("nft50"))
async def nft50_command(message: Message):
    user = message.from_user
    if not user or not is_admin(user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    base_url = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
    if not base_url.startswith("https://"):
        await message.answer("⚠️ Mini App не подключён: проверь WEBAPP_URL.")
        return
    if message.chat.type == "private":
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🎰 Открыть NFT 50/50", web_app=WebAppInfo(url=base_url + "/nft50"))
        ]])
        await message.answer(
            "🎰 <b>NFT ROULETTE 50/50</b>\n\nВведи @username или Telegram ID игрока.\n🟢 50% — NFT\n🔴 50% — ничего",
            parse_mode=ParseMode.HTML, reply_markup=keyboard,
        )
    else:
        me = await bot.get_me()
        link = f"https://t.me/{me.username}?start=nft50"
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🔐 Открыть в личном чате", url=link)
        ]])
        await message.answer(
            "🎰 <b>NFT ROULETTE 50/50</b>\n\nДля запуска админской Mini App открой личный чат с ботом по кнопке ниже.",
            parse_mode=ParseMode.HTML, reply_markup=keyboard,
        )


@router.message(Command("admin_roulette", "nft_roulette"))
async def admin_roulette_command(message: Message):
    user = message.from_user
    if not user or not is_admin(user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    base_url = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
    if not base_url.startswith("https://"):
        await message.answer("⚠️ WEBAPP_URL не настроен. Админская рулетка пока недоступна.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="🎰 Открыть NFT-рулетку",
            web_app=WebAppInfo(url=base_url + "/admin-roulette?build=20261227-2"),
        )
    ]])
    await message.answer(
        "🎰 <b>Администраторская рулетка</b>\n"
        "Введи username игрока и запусти прокрутку.\n"
        "😿 Ничего — 70%\n"
        "🧸 Мишка — 20%\n"
        "💎 NFT — 10%\n\n"
        "Результат только визуальный: призы, билеты и баланс не затрагиваются.",
        reply_markup=keyboard,
        parse_mode=ParseMode.HTML,
    )


# =========================
# НОВЫЕ ФУНКЦИИ ОБНОВЛЕНИЯ
# =========================
def utc_now():
    return datetime.now(timezone.utc)

def today_utc():
    return utc_now().date().isoformat()

def update_streak_for_activity(db, user_id, day):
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


@router.callback_query(F.data == "upcoming_update")
async def upcoming_update_callback(query: CallbackQuery):
    text = (
        "🎁 <b>Возможности Gift Chance</b>\n\n"
        "🎡 Рулетка — одна прокрутка за один билет, шанс выигрыша 20%.\n"
        "🎁 Mystery Box — одна бесплатная попытка каждый день, шанс подарка 0,5%.\n"
        "🔥 Стрики — награды за последовательную активность.\n"
        "👤 Профиль — билеты, приглашения и история выигрышей.\n\n"
        "Приглашай друзей командой /invite и получай билеты."
    )
    if query.message:
        await query.message.answer(text, parse_mode=ParseMode.HTML)
    await query.answer()



@router.message(Command("streak"))
async def streak_command(message: Message):
    uid = message.from_user.id
    register_user(uid, message.from_user.username)
    with connect_db() as db:
        row = db.execute("SELECT last_day, streak, best_streak FROM user_streaks WHERE user_id=?", (uid,)).fetchone()
    last, streak, best = row or (None, 0, 0)
    await message.answer(f"🔥 <b>Серия активности</b>\nТекущая серия: {streak} дн.\nРекорд: {best} дн.\nПоследний активный день: {last or 'пока нет'}\n\nСерия обновляется, когда ты пользуешься ботом или общаешься в чате каждый день.", parse_mode=ParseMode.HTML)

@router.message(Command("mystery"))
async def mystery_command(message: Message):
    # Старый отдельный запуск заменён вкладкой Mystery Box внутри Mini App.
    if message.chat.type != "private":
        await message.answer("🎁 Mystery Box теперь находится во второй вкладке мини-приложения. Открой бота в личных сообщениях и нажми /gift.")
        return
    base_url = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
    mystery_url = base_url + "/roulette-v9?build=20261224-2&tab=mystery" if base_url.startswith("https://") else ""
    if not mystery_url:
        await message.answer("🎁 Mystery Box теперь находится во второй вкладке рулетки. Открой /gift.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎁 Открыть Mystery Box", web_app=WebAppInfo(url=mystery_url))
    ]])
    await message.answer("🎁 <b>Mystery Box</b> теперь внутри рулетки. Нажми кнопку ниже, чтобы открыть кейс.", parse_mode=ParseMode.HTML, reply_markup=keyboard)


@router.message(Command("mystery_add"))
async def mystery_add_command(message: Message):
    if not message.from_user or not is_owner(message.from_user.id):
        await message.answer("⛔ Дополнительные попытки Mystery Box может выдавать только владелец бота.")
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("Формат: /mystery_add @username количество\nМожно также указать Telegram ID.")
        return
    target_text = parts[1].strip()
    try:
        amount = int(parts[2])
    except ValueError:
        await message.answer("⛔ Количество попыток должно быть целым числом.")
        return
    if amount < 1 or amount > 10000:
        await message.answer("⛔ Можно выдать от 1 до 10000 попыток за команду.")
        return
    with connect_db() as db:
        if target_text.lstrip("-").isdigit():
            target_id = int(target_text)
        else:
            username = target_text.lstrip("@").lower()
            row = db.execute("SELECT user_id FROM users WHERE lower(username)=?", (username,)).fetchone()
            target_id = row[0] if row else None
        if not target_id:
            await message.answer("⛔ Пользователь не найден. Он должен хотя бы один раз запустить бота.")
            return
        db.execute(
            "INSERT INTO mystery_attempt_balances(user_id,attempts) VALUES(?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET attempts=attempts+excluded.attempts",
            (target_id, amount),
        )
        balance = db.execute("SELECT attempts FROM mystery_attempt_balances WHERE user_id=?", (target_id,)).fetchone()[0]
    log_action(f"Выдано {amount} дополнительных попыток Mystery Box", actor_id=message.from_user.id, target_id=target_id)
    await message.answer(
        f"✅ Выдано <b>{amount}</b> дополнительных попыток Mystery Box.\n"
        f"🆔 Игрок: <code>{target_id}</code>\n🎁 Дополнительных попыток теперь: <b>{balance}</b>.",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("profile"))
async def profile_command(message: Message):
    uid = message.from_user.id
    register_user(uid, message.from_user.username)
    with connect_db() as db:
        refs = db.execute("SELECT COUNT(*) FROM referrals WHERE inviter_id=?", (uid,)).fetchone()[0]
        wins = db.execute("SELECT COUNT(*) FROM wins WHERE user_id=?", (uid,)).fetchone()[0]
        mystery_wins = db.execute("SELECT COUNT(*) FROM mystery_wins WHERE user_id=?", (uid,)).fetchone()[0]
        roulette_count = db.execute("SELECT COUNT(*) FROM roulette_attempts WHERE user_id=?", (uid,)).fetchone()[0]
        star_total, star_count, star_pending = db.execute(
            "SELECT COALESCE(SUM(amount),0), COUNT(*), "
            "COALESCE(SUM(CASE WHEN status='pending' THEN amount-returned_amount ELSE 0 END),0) "
            "FROM star_wins WHERE user_id=?", (uid,)
        ).fetchone()
        streak = db.execute("SELECT streak,best_streak FROM user_streaks WHERE user_id=?", (uid,)).fetchone() or (0,0)
    await message.answer(
        "👤 <b>Твой профиль</b>\n\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"🎟️ Билеты: <b>{get_ticket_count(uid)}</b>\n"
        f"👥 Приглашено: <b>{refs}</b>\n"
        f"🎡 Прокруток рулетки: <b>{roulette_count}</b>\n"
        f"🎁 Выигрышей: <b>{wins}</b>\n"
        f"⭐ Выиграно звёзд: <b>{format_stars(star_total)}</b> ({star_count} приз.)\n"
        f"⏳ Ожидает выдачи: <b>{format_stars(star_pending)} ⭐</b>\n"
        f"🎲 Выигрышей Mystery Box: <b>{mystery_wins}</b>\n"
        f"🔥 Серия: <b>{streak[0]}</b> дн. (рекорд: {streak[1]})\n\n"
        "Полезное: /invite · /gift · /streak · /mystery",
        parse_mode=ParseMode.HTML)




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
        db.execute("INSERT INTO bot_events(event_key,value) VALUES('x2_weekend_auto','manual') ON CONFLICT(event_key) DO UPDATE SET value='manual'")
    log_action(f"Запущено событие X2 билетов на {parts[1]} ч.",actor_id=message.from_user.id)
    await message.answer(f"✅ Событие X2 билетов включено до {escape(end)} UTC.")

WEEKLY_INVITE_PRIZES = [
    ("nft", "✨ NFT"),
    ("diamond", "💎 Алмаз"),
    ("cake", "🎂 Торт"),
    ("rose", "🌹 Роза"),
    ("teddy", "🧸 Мишка"),
]


def weekly_invite_period():
    with connect_db() as db:
        rows = dict(db.execute(
            "SELECT key,value FROM settings WHERE key IN "
            "('weekly_invites_status','weekly_invites_start','weekly_invites_end')"
        ).fetchall())
    return rows


def weekly_invite_leaders(start_at, limit=10):
    with connect_db() as db:
        rows = db.execute(
            "SELECT r.inviter_id, COALESCE(u.username,''), "
            "MAX(0, COUNT(*) - COALESCE(MAX(a.amount), 0)) AS invited "
            "FROM referrals r LEFT JOIN users u ON u.user_id=r.inviter_id "
            "LEFT JOIN (SELECT inviter_id, SUM(amount) AS amount "
            "FROM weekly_invite_adjustments WHERE period_start=? GROUP BY inviter_id) a "
            "ON a.inviter_id=r.inviter_id "
            "WHERE r.joined_at >= ? AND r.is_member=1 GROUP BY r.inviter_id "
            "HAVING MAX(0, COUNT(*) - COALESCE(MAX(a.amount), 0)) > 0 "
            "ORDER BY invited DESC, MIN(r.joined_at) ASC LIMIT ?",
            (start_at, start_at, limit),
        ).fetchall()
    return rows


def weekly_invite_board_text():
    period = weekly_invite_period()
    if period.get("weekly_invites_status") != "active":
        return "🏆 <b>Еженедельный рейтинг приглашений сейчас не запущен.</b>\n\nСледи за объявлениями — скоро старт!"
    leaders = weekly_invite_leaders(period.get("weekly_invites_start", ""), 10)
    end_at = parse_referral_timestamp(period.get("weekly_invites_end", ""))
    end_text = end_at.astimezone(VILNIUS_TZ).strftime("%d.%m.%Y %H:%M") if end_at else "—"
    lines = ["🏆 <b>ЕЖЕНЕДЕЛЬНЫЙ РЕЙТИНГ ПРИГЛАШЕНИЙ</b>",
             f"⏳ Завершение: <b>{end_text} (Вильнюс)</b>", "",
             "Приглашай новых участников по своей ссылке /invite и поднимайся в топ!"]
    if leaders:
        for place, (user_id, username, invited) in enumerate(leaders, 1):
            label = f"@{escape(username)}" if username else f'<a href="tg://user?id={user_id}">Участник</a>'
            prize = f" — {WEEKLY_INVITE_PRIZES[place-1][1]}" if place <= len(WEEKLY_INVITE_PRIZES) else ""
            lines.append(f"{place}. {label} — <b>{invited}</b> приглаш. {prize}")
    else:
        lines.append("\nПока никто не набрал приглашений. Стань первым!")
    lines.extend(["", "🎁 <b>Призы:</b>",
                  "🥇 1 место — ✨ NFT",
                  "🥈 2 место — 💎 Алмаз",
                  "🥉 3 место — 🎂 Торт",
                  "4 место — 🌹 Роза",
                  "5 место — 🧸 Мишка",
                  "", "Награждаются пять лучших участников. Учитываются только новые вступления в канал по личной ссылке."])
    return "\n".join(lines)


@router.message(Command("remove_invites"))
async def remove_invites_command(message: Message):
    """Корректирует только текущий недельный рейтинг, не удаляя историю приглашений."""
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[2].isdigit() or int(parts[2]) <= 0:
        await message.answer(
            "Использование: <code>/remove_invites @username количество</code>\n"
            "Например: <code>/remove_invites @abumcountry 190</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("⚠️ Пользователь не найден. Он должен быть зарегистрирован в боте.")
        return
    target_id, username = target
    amount = int(parts[2])
    period = weekly_invite_period()
    if period.get("weekly_invites_status") != "active" or not period.get("weekly_invites_start"):
        await message.answer("⚠️ Сначала запусти еженедельный рейтинг приглашений.")
        return
    period_start = period["weekly_invites_start"]
    with connect_db() as db:
        current = db.execute(
            "SELECT COUNT(*) FROM referrals WHERE inviter_id=? AND joined_at>=? AND is_member=1",
            (target_id, period_start),
        ).fetchone()[0]
        already = db.execute(
            "SELECT COALESCE(SUM(amount),0) FROM weekly_invite_adjustments "
            "WHERE inviter_id=? AND period_start=?",
            (target_id, period_start),
        ).fetchone()[0]
        remaining = max(0, current - already)
        removed = min(amount, remaining)
        if removed:
            db.execute(
                "INSERT INTO weekly_invite_adjustments(inviter_id,period_start,amount,actor_id) "
                "VALUES(?,?,?,?)",
                (target_id, period_start, removed, message.from_user.id),
            )
    if not removed:
        await message.answer("ℹ️ У этого участника в текущем рейтинге нечего убирать.")
        return
    label = f"@{escape(username)}" if username else f"<code>{target_id}</code>"
    log_action(
        f"Корректировка недельного топа приглашений: -{removed}",
        actor_id=message.from_user.id,
        target_id=target_id,
    )
    await message.answer(
        f"✅ Из текущего недельного топа у {label} убрано <b>{removed}</b> приглашений.\n"
        f"Было в рейтинге: {current - already}; осталось: {remaining - removed}.\n"
        "История приглашений и уже выданные билеты не удалялись.",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("weekly_invites"))
async def weekly_invites_command(message: Message):
    await message.answer(weekly_invite_board_text(), parse_mode=ParseMode.HTML, disable_web_page_preview=True)


@router.message(Command("weekly_invites_start"))
async def weekly_invites_start_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Запустить рейтинг могут только администраторы.")
        return
    now = datetime.now(timezone.utc)
    end = now + timedelta(days=7)
    with connect_db() as db:
        current = db.execute(
            "SELECT value FROM settings WHERE key='weekly_invites_status'"
        ).fetchone()
        if current and current[0] == "active":
            await message.answer("⚠️ Еженедельный рейтинг уже запущен. Посмотреть: /weekly_invites")
            return
        values = {
            "weekly_invites_status": "active",
            "weekly_invites_start": utc_timestamp_string(now),
            "weekly_invites_end": utc_timestamp_string(end),
        }
        for key, value in values.items():
            db.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
    log_action("Запущен еженедельный рейтинг приглашений на 7 дней", actor_id=message.from_user.id)
    announcement = (
        "🚀 <b>ЕЖЕНЕДЕЛЬНЫЙ РЕЙТИНГ ПРИГЛАШЕНИЙ ЗАПУЩЕН!</b>\n\n"
        "У тебя есть 7 дней, чтобы попасть в топ приглашений!\n"
        "🥇 1 место — ✨ NFT\n🥈 2 место — 💎 Алмаз\n🥉 3 место — 🎂 Торт\n"
        "4 место — 🌹 Роза\n5 место — 🧸 Мишка\n\n"
        "Приглашай новых участников по ссылке /invite.\n"
        "Посмотреть рейтинг: /weekly_invites"
    )
    await message.answer(announcement, parse_mode=ParseMode.HTML)
    try:
        discussion_chat_id = await resolve_discussion_group_chat_id()
        if discussion_chat_id:
            await bot.send_message(discussion_chat_id, announcement, parse_mode=ParseMode.HTML)
    except Exception:
        logger.exception("Не удалось объявить старт еженедельного рейтинга")


async def refresh_weekly_referral_membership(start_at):
    """Финально перепроверяет подписку каждого реферала перед определением победителей."""
    with connect_db() as db:
        rows = db.execute(
            "SELECT referred_id FROM referrals WHERE joined_at>=?",
            (start_at,),
        ).fetchall()
    checked = 0
    for (user_id,) in rows:
        try:
            member = await bot.get_chat_member(chat_id=CHANNEL_ID, user_id=user_id)
            with connect_db() as db:
                db.execute(
                    "UPDATE referrals SET is_member=? WHERE referred_id=?",
                    (int(is_active_member(member)), user_id),
                )
            checked += 1
        except TelegramRetryAfter as exc:
            await asyncio.sleep(float(exc.retry_after) + 1)
            try:
                member = await bot.get_chat_member(chat_id=CHANNEL_ID, user_id=user_id)
                with connect_db() as db:
                    db.execute(
                        "UPDATE referrals SET is_member=? WHERE referred_id=?",
                        (int(is_active_member(member)), user_id),
                    )
                checked += 1
            except Exception:
                logger.exception("Не удалось повторно проверить подписку реферала %s", user_id)
        except Exception:
            # При временной ошибке не исключаем человека автоматически; сохраняем последний известный статус.
            logger.exception("Не удалось проверить подписку реферала %s", user_id)
        await asyncio.sleep(0.05)
    logger.info("Финальная проверка подписок еженедельного рейтинга: %s из %s", checked, len(rows))


async def finish_weekly_invites():
    period = weekly_invite_period()
    if period.get("weekly_invites_status") != "active":
        return False
    await refresh_weekly_referral_membership(period.get("weekly_invites_start", ""))
    leaders = weekly_invite_leaders(period.get("weekly_invites_start", ""), 5)
    with connect_db() as db:
        # Mark finished before sending messages, preventing duplicate rewards after restart.
        db.execute(
            "UPDATE settings SET value='finished' WHERE key='weekly_invites_status' AND value='active'"
        )
        for place, (user_id, username, invited) in enumerate(leaders, 1):
            gift_key, gift_name = WEEKLY_INVITE_PRIZES[place-1]
            db.execute(
                "INSERT INTO wins(user_id,gift_key,gift_name) VALUES(?,?,?)",
                (user_id, gift_key, f"Еженедельный рейтинг — {gift_name}"),
            )
    lines = ["🏆 <b>ИТОГИ ЕЖЕНЕДЕЛЬНОГО РЕЙТИНГА</b>", ""]
    if not leaders:
        lines.append("На этой неделе приглашений не было.")
    for place, (user_id, username, invited) in enumerate(leaders, 1):
        gift_name = WEEKLY_INVITE_PRIZES[place-1][1]
        label = f"@{escape(username)}" if username else f'<a href="tg://user?id={user_id}">Участник</a>'
        lines.append(f"{place}. {label} — {invited} приглаш. · {gift_name}")
    lines.extend(["", "🎁 Победители записаны в журнал выигрышей. Администратор выдаст призы вручную."])
    try:
        chat_id = await resolve_discussion_group_chat_id()
        if chat_id:
            await bot.send_message(chat_id, "\n".join(lines), parse_mode=ParseMode.HTML)
    except Exception:
        logger.exception("Не удалось опубликовать итоги еженедельного рейтинга")
    return True


async def weekly_invites_scheduler():
    while True:
        try:
            period = weekly_invite_period()
            end_at = parse_referral_timestamp(period.get("weekly_invites_end", ""))
            if period.get("weekly_invites_status") == "active" and end_at and datetime.now(timezone.utc) >= end_at:
                await finish_weekly_invites()
        except Exception:
            logger.exception("Ошибка еженедельного рейтинга приглашений")
        await asyncio.sleep(30)


@router.message(Command("stats"))
async def stats_command(message: Message):
    user_id = message.from_user.id
    register_user(user_id, message.from_user.username)
    referrals = get_referral_count(user_id)
    tickets = get_ticket_count(user_id)
    with connect_db() as db:
        wins_count = db.execute("SELECT COUNT(*) FROM wins WHERE user_id = ?", (user_id,)).fetchone()[0]
        roulette_count = db.execute("SELECT COUNT(*) FROM roulette_attempts WHERE user_id = ?", (user_id,)).fetchone()[0]
    await message.answer(
        "📊 <b>Твоя статистика</b>\n\n"
        f"👥 Всего приглашено: {referrals}\n"
        f"🎟️ Билетов доступно: {tickets}\n"
        f"🎡 Прокруток рулетки: {roulette_count}\n"
        f"🎁 Выигрышей записано: {wins_count}\n\n"
        "Приглашения дают билеты. Процентных бонусов к шансам больше нет.\n\n"
        "Твоя ссылка: /invite",
        parse_mode=ParseMode.HTML,
    )




# =========================
# ШАНСЫ ПОДАРКОВ
# =========================
@router.message(Command("gifts"))
async def gifts_command(message: Message):
    user_id = message.from_user.id
    register_user(user_id, message.from_user.username)
    total_referrals, _active_referrals, gifts = get_current_gift_weights(user_id)
    total_weight = math.fsum(item[2] for item in gifts)
    if total_weight <= 0:
        await message.answer("⚠️ Сейчас не удалось рассчитать шансы подарков. Сообщи администратору.")
        return

    lines = [
        "🎡 <b>Рулетка</b>",
        "Шанс получить любой подарок: <b>20%</b>",
        "Шанс ничего не получить: <b>80%</b>",
    ]
    for _key, name, weight, _is_rare, _boost in gifts:
        actual_chance = GIFT_PROBABILITY * weight / total_weight * 100
        lines.append(f"{escape(name)} — <b>{actual_chance:.4f}%</b> на одну прокрутку")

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
        "", "🎁 <b>Mystery Box</b>",
        "Шанс получить подарок: <b>1%</b>",
        "", f"👥 Всего приглашено: {total_referrals}",
        "За новых участников начисляются билеты. Дополнительных процентных бонусов нет."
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
                "🛡️ Доступ к кейсу модерации в апгрейдере выдаётся автоматически вместе с ролью модератора.\n"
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
        "🛡️ Роль модератора автоматически открывает кейс модерации в апгрейдере.\n"
        "/testticket — выдать себе тестовый билет (только админы)\n"
        "🎉 <b>События</b>\n"
        "/event_x2 48 — включить X2 билетов за приглашения на 48 часов (владелец)\n"
        "/play_game — включить игру «Последний комментарий»\n"
        "/gamechat_notplay @username или ID — исключить из перебива\n"
        "/stop_game — выключить игру и таймер\n"
        "/random_play — включить случайные выпадения подарков\n"
        "/random_stop — выключить случайные выпадения подарков\n"
        "/random_now — немедленно вызвать случайный подарок\n"
        "/random_interval 0 24 — установить интервал случайных подарков в часах\n"
        "/Start_Chat — включить мишку за активность (1%)\n"
        "/Stop_Chat — выключить мишку за активность\n"
        "/stats — личная статистика\n"
        "/weekly_invites — текущий рейтинг приглашений\n"
        "/remove_invites @username 190 — убрать приглашения из текущего недельного топа\n"
        "/weekly_invites_start — запустить рейтинг на 7 дней\n"
        "/setweight nft 1 — изменить вес подарка\n"
        "\n"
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
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Только для администраторов.")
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
    await message.answer(f"⛔ Для ID <code>{uid}</code> отключены /start, /invite и /gift. Это ограничение только внутри бота; Telegram-аккаунт или канал оно не блокирует.",parse_mode=ParseMode.HTML)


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
        star_total, star_count = db.execute(
            "SELECT COALESCE(SUM(amount),0), COUNT(*) FROM star_wins WHERE user_id=?",
            (target_id,),
        ).fetchone()
        star_pending = db.execute(
            "SELECT COALESCE(SUM(amount-returned_amount),0) FROM star_wins "
            "WHERE user_id=? AND status='pending'", (target_id,)
        ).fetchone()[0]
        star_fulfilled = db.execute(
            "SELECT COALESCE(SUM(amount-returned_amount),0) FROM star_wins "
            "WHERE user_id=? AND status='fulfilled'", (target_id,)
        ).fetchone()[0]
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
        f"⭐ Всего выбито: <b>{format_stars(star_total)} ⭐</b> ({star_count} приз.)\n"
        f"⏳ Ожидает выдачи: <b>{format_stars(star_pending)} ⭐</b>\n"
        f"✅ Уже отмечено выданным: <b>{format_stars(star_fulfilled)} ⭐</b>\n"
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
                parse_mode=ParseMode.HTML, reply_markup=keyboard,
            )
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


@router.message(Command("send_gifts"))
async def send_gifts_command(message: Message):
    """Публикует шуточное объявление о невероятном выигрыше «ничего»."""
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    if message.chat.type != "private":
        await message.answer("Напиши эту команду мне в личные сообщения.")
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].startswith("@"):
        await message.answer("Формат: /send_gifts @username")
        return

    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Не нашёл игрока. Он должен быть зарегистрирован в боте.")
        return

    target_id, username = target
    try:
        target_chat = await bot.get_chat(target_id)
        first_name = target_chat.full_name or username or "Игрок"
        username = target_chat.username or username
    except Exception:
        first_name = username or "Игрок"

    discussion_chat_id = await resolve_discussion_group_chat_id()
    if discussion_chat_id is None:
        await message.answer("⚠️ Не удалось найти чат обсуждений. Проверь привязку канала и группы.")
        return

    display_name = escape(str(first_name))
    if username:
        safe_username = escape(str(username))
        safe_href = escape(str(username), quote=True)
        player = f'{display_name} (<a href="https://t.me/{safe_href}">@{safe_username}</a>)'
    else:
        player = f'<a href="tg://user?id={int(target_id)}">{display_name}</a>'

    caption = (
        "🎉 <b>ПОЗДРАВЛЯЕМ С НЕВЕРОЯТНЫМ ВЫИГРЫШЕМ!</b>\n"
        f"👤 Победитель: {player}\n"
        "🎁 Тебе выпало... <b>НИЧЕГО!</b>\n\n"
        "Такой шанс на самом деле — <b>0,0001%!</b> 😱"
    )
    image_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Win.jpg")
    try:
        if os.path.isfile(image_path):
            await bot.send_photo(
                chat_id=discussion_chat_id,
                photo=FSInputFile(image_path),
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
        else:
            await bot.send_message(
                chat_id=discussion_chat_id,
                text=caption,
                parse_mode=ParseMode.HTML,
            )
    except Exception:
        logger.exception("Не удалось опубликовать шуточный выигрыш")
        await message.answer("❌ Не получилось отправить объявление. Проверь права бота в чате.")
        return

    log_action(
        "Шуточное объявление: выигрыш ничего (0,0001%)",
        actor_id=message.from_user.id,
        target_id=target_id,
    )
    await message.answer("✅ Шуточное объявление отправлено в чат обсуждений.")


@router.message(Command("send_giftss"))
async def send_giftss_command(message: Message):
    """Публикует шуточное объявление о выигрыше одной звезды; реальная выдача не производится."""
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    if message.chat.type != "private":
        await message.answer("Напиши эту команду мне в личные сообщения.")
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].startswith("@"):
        await message.answer("Формат: /send_giftss @username")
        return

    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Не нашёл игрока. Он должен быть зарегистрирован в боте.")
        return

    target_id, username = target
    try:
        target_chat = await bot.get_chat(target_id)
        first_name = target_chat.full_name or username or "Игрок"
        username = target_chat.username or username
    except Exception:
        first_name = username or "Игрок"

    discussion_chat_id = await resolve_discussion_group_chat_id()
    if discussion_chat_id is None:
        await message.answer("⚠️ Не удалось найти чат обсуждений. Проверь привязку канала и группы.")
        return

    display_name = escape(str(first_name))
    if username:
        safe_username = escape(str(username))
        safe_href = escape(str(username), quote=True)
        player = f'{display_name} (<a href="https://t.me/{safe_href}">@{safe_username}</a>)'
    else:
        player = f'<a href="tg://user?id={int(target_id)}">{display_name}</a>'

    if get_bot_balance() < 1:
        await message.answer("⛔ На балансе бота недостаточно звёзд для этого выигрыша.")
        return
    caption = (
        "🎉 <b>ПОЗДРАВЛЯЕМ С ВЫИГРЫШЕМ!</b>\n"
        f"👤 Победитель: {player}\n"
        "⭐ Ты выиграл <b>1 звезду!</b>\n"
        "🍀 Шанс такого выигрыша — <b>2%!</b>"
    )
    image_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Win.jpg")
    try:
        if os.path.isfile(image_path):
            await bot.send_photo(
                chat_id=discussion_chat_id,
                photo=FSInputFile(image_path),
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
        else:
            await bot.send_message(
                chat_id=discussion_chat_id,
                text=caption,
                parse_mode=ParseMode.HTML,
            )
    except Exception:
        logger.exception("Не удалось опубликовать объявление о выигрыше одной звезды")
        await message.answer("❌ Не получилось отправить объявление. Проверь права бота в чате.")
        return

    recorded = record_star_win(target_id, 1, "send_giftss")
    if recorded is None:
        await message.answer("⚠️ Объявление отправлено, но не удалось списать звезду. Проверь баланс вручную.")
        return
    log_action(
        "Объявление о выигрыше 1 звезды; записано к ручной выдаче",
        actor_id=message.from_user.id,
        target_id=target_id,
    )
    await message.answer(f"✅ Объявление отправлено. 1 ⭐ записана игроку к выдаче. Баланс: {format_stars(recorded[1])} ⭐")


@router.message(Command("send_giftsss"))
async def send_giftsss_command(message: Message):
    """Публикует шуточное объявление о выигрыше уникальной мишки; реальная выдача не производится."""
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    if message.chat.type != "private":
        await message.answer("Напиши эту команду мне в личные сообщения.")
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].startswith("@"):
        await message.answer("Формат: /send_giftsss @username")
        return

    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Не нашёл игрока. Он должен быть зарегистрирован в боте.")
        return

    target_id, username = target
    try:
        target_chat = await bot.get_chat(target_id)
        first_name = target_chat.full_name or username or "Игрок"
        username = target_chat.username or username
    except Exception:
        first_name = username or "Игрок"

    discussion_chat_id = await resolve_discussion_group_chat_id()
    if discussion_chat_id is None:
        await message.answer("⚠️ Не удалось найти чат обсуждений. Проверь привязку канала и группы.")
        return

    display_name = escape(str(first_name))
    if username:
        safe_username = escape(str(username))
        safe_href = escape(str(username), quote=True)
        player = f'{display_name} (<a href="https://t.me/{safe_href}">@{safe_username}</a>)'
    else:
        player = f'<a href="tg://user?id={int(target_id)}">{display_name}</a>'

    caption = (
        "🧸 <b>ПОЗДРАВЛЯЕМ С ПОБЕДОЙ!</b>\n"
        f"👤 Победитель: {player}\n"
        "🎁 Ты выиграл <b>уникальную мишку</b> с надписью, которую сам захочешь!\n"
        "💝 От: <b>@abumcountry</b>\n"
        "🍀 Шанс такого выигрыша — <b>0,01%!</b>"
    )
    image_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Win.jpg")
    try:
        if os.path.isfile(image_path):
            await bot.send_photo(
                chat_id=discussion_chat_id,
                photo=FSInputFile(image_path),
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
        else:
            await bot.send_message(
                chat_id=discussion_chat_id,
                text=caption,
                parse_mode=ParseMode.HTML,
            )
    except Exception:
        logger.exception("Не удалось опубликовать объявление о выигрыше уникальной мишки")
        await message.answer("❌ Не получилось отправить объявление. Проверь права бота в чате.")
        return

    log_action(
        "Шуточное объявление: уникальная мишка (шанс 0,01%, без фактической выдачи)",
        actor_id=message.from_user.id,
        target_id=target_id,
    )
    await message.answer("✅ Объявление об уникальной мишке отправлено в чат обсуждений. Фактическая выдача не производилась.")


@router.message(Command("sendd_gift"))
async def sendd_gift_command(message: Message):
    """Публикует анимацию рулетки и результат для указанного участника."""
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    if message.chat.type != "private":
        await message.answer("Напиши эту команду мне в личные сообщения.")
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].startswith("@"):
        await message.answer("Формат: /sendd_gift @username")
        return

    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Не нашёл игрока. Участник должен быть зарегистрирован в боте.")
        return

    target_id, username = target
    try:
        target_chat = await bot.get_chat(target_id)
        first_name = target_chat.full_name or username or "Игрок"
        username = target_chat.username or username
    except Exception:
        first_name = username or "Игрок"

    discussion_chat_id = await resolve_discussion_group_chat_id()
    if discussion_chat_id is None:
        await message.answer("⚠️ Не удалось найти чат обсуждений. Проверь привязку канала и группы.")
        return

    display_name = escape(str(first_name))
    if username:
        safe_username = escape(str(username))
        safe_href = escape(str(username), quote=True)
        player = f'{display_name} (<a href="https://t.me/{safe_href}">@{safe_username}</a>)'
    else:
        player = f'<a href="tg://user?id={int(target_id)}">{display_name}</a>'

    rng = random.SystemRandom()
    jackpot = rng.random() < 0.00002  # 0,002%
    prize = rng.randint(0, 10000) if jackpot else rng.randint(0, 3)
    if prize > get_bot_balance():
        await message.answer("⛔ На балансе бота недостаточно звёзд для этого выигрыша.")
        return

    frames = [
        "🎰 <b>РУЛЕТКА ЗАПУЩЕНА!</b>\n\n▫️▫️▫️▫️▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n🟩▫️▫️▫️▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n▫️🟩▫️▫️▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n▫️▫️🟩▫️▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n▫️▫️▫️🟩▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n▫️▫️▫️▫️🟩",
    ]
    try:
        sent = await bot.send_message(
            chat_id=discussion_chat_id,
            text=(
                f"🎰 <b>РУЛЕТКА ЗАПУЩЕНА!</b>\n"
                f"👤 Участник: {player}\n\n"
                "Крутим рулетку..."
            ),
            parse_mode=ParseMode.HTML,
        )
        for frame in frames:
            await sent.edit_text(
                f"👤 Участник: {player}\n\n{frame}",
                parse_mode=ParseMode.HTML,
            )
            await asyncio.sleep(0.65)

        if jackpot:
            result_text = f"🎉 <b>ДЖЕКПОТ! Выпало {prize:,} ⭐!</b>".replace(",", " ")
        else:
            result_text = f"🎁 Выпало <b>{prize} ⭐</b>!"
        await sent.edit_text(
            f"🎰 <b>РУЛЕТКА ОСТАНОВЛЕНА!</b>\n"
            f"👤 Участник: {player}\n\n"
            f"{result_text}",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        logger.exception("Не удалось провести анимацию шуточной рулетки")
        await message.answer("❌ Не получилось опубликовать рулетку. Проверь права бота в чате.")
        return

    recorded = record_star_win(target_id, prize, "sendd_gift") if prize > 0 else None
    if prize > 0 and recorded is None:
        await message.answer("⚠️ Рулетка опубликована, но баланс изменился и не хватило звёзд для учёта. Проверь баланс вручную.")
        return
    log_action(
        f"Рулетка: выигрыш {prize} звёзд; джекпот={'да' if jackpot else 'нет'}",
        actor_id=message.from_user.id,
        target_id=target_id,
    )
    await message.answer("✅ Рулетка опубликована в чате обсуждений.")


@router.message(Command("sendd_gift500"))
async def sendd_gift500_command(message: Message):
    """Публикует анимацию рулетки и результат для указанного участника."""
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    if message.chat.type != "private":
        await message.answer("Напиши эту команду мне в личные сообщения.")
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].startswith("@"):
        await message.answer("Формат: /sendd_gift500 @username")
        return

    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Не нашёл игрока. Участник должен быть зарегистрирован в боте.")
        return

    target_id, username = target
    try:
        target_chat = await bot.get_chat(target_id)
        first_name = target_chat.full_name or username or "Игрок"
        username = target_chat.username or username
    except Exception:
        first_name = username or "Игрок"

    discussion_chat_id = await resolve_discussion_group_chat_id()
    if discussion_chat_id is None:
        await message.answer("⚠️ Не удалось найти чат обсуждений. Проверь привязку канала и группы.")
        return

    display_name = escape(str(first_name))
    if username:
        safe_username = escape(str(username))
        safe_href = escape(str(username), quote=True)
        player = f'{display_name} (<a href="https://t.me/{safe_href}">@{safe_username}</a>)'
    else:
        player = f'<a href="tg://user?id={int(target_id)}">{display_name}</a>'

    rng = random.SystemRandom()
    prize = rng.randint(100, 500)
    if prize > get_bot_balance():
        await message.answer("⛔ На балансе бота недостаточно звёзд для этого выигрыша.")
        return

    frames = [
        "🎰 <b>РУЛЕТКА ЗАПУЩЕНА!</b>\n\n▫️▫️▫️▫️▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n🟩▫️▫️▫️▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n▫️🟩▫️▫️▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n▫️▫️🟩▫️▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n▫️▫️▫️🟩▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n▫️▫️▫️▫️🟩",
    ]
    try:
        sent = await bot.send_message(
            chat_id=discussion_chat_id,
            text=(
                f"🎰 <b>РУЛЕТКА ЗАПУЩЕНА!</b>\n"
                f"👤 Участник: {player}\n\n"
                "Крутим рулетку..."
            ),
            parse_mode=ParseMode.HTML,
        )
        for frame in frames:
            await sent.edit_text(
                f"👤 Участник: {player}\n\n{frame}",
                parse_mode=ParseMode.HTML,
            )
            await asyncio.sleep(0.65)

        result_text = f"🎁 Выпало <b>{prize} ⭐</b>!"
        await sent.edit_text(
            f"🎰 <b>РУЛЕТКА ОСТАНОВЛЕНА!</b>\n"
            f"👤 Участник: {player}\n\n"
            f"{result_text}",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        logger.exception("Не удалось провести анимацию рулетки 100–500 звёзд")
        await message.answer("❌ Не получилось опубликовать рулетку. Проверь права бота в чате.")
        return

    recorded = record_star_win(target_id, prize, "sendd_gift500")
    if recorded is None:
        await message.answer("⚠️ Рулетка опубликована, но не удалось списать приз. Проверь баланс вручную.")
        return
    log_action(
        f"Рулетка 100–500 звёзд: результат {prize} звёзд",
        actor_id=message.from_user.id,
        target_id=target_id,
    )
    await message.answer("✅ Рулетка опубликована в чате обсуждений.")


@router.message(Command("sendd_gift10000"))
async def sendd_gift10000_command(message: Message):
    """Публикует анимацию рулетки и результат для указанного участника."""
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    if message.chat.type != "private":
        await message.answer("Напиши эту команду мне в личные сообщения.")
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].startswith("@"):
        await message.answer("Формат: /sendd_gift10000 @username")
        return

    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Не нашёл игрока. Участник должен быть зарегистрирован в боте.")
        return

    target_id, username = target
    try:
        target_chat = await bot.get_chat(target_id)
        first_name = target_chat.full_name or username or "Игрок"
        username = target_chat.username or username
    except Exception:
        first_name = username or "Игрок"

    discussion_chat_id = await resolve_discussion_group_chat_id()
    if discussion_chat_id is None:
        await message.answer("⚠️ Не удалось найти чат обсуждений. Проверь привязку канала и группы.")
        return

    display_name = escape(str(first_name))
    if username:
        safe_username = escape(str(username))
        safe_href = escape(str(username), quote=True)
        player = f'{display_name} (<a href="https://t.me/{safe_href}">@{safe_username}</a>)'
    else:
        player = f'<a href="tg://user?id={int(target_id)}">{display_name}</a>'

    rng = random.SystemRandom()
    prize = rng.randint(5000, 10000)
    if prize > get_bot_balance():
        await message.answer("⛔ На балансе бота недостаточно звёзд для этого выигрыша.")
        return

    frames = [
        "🎰 <b>РУЛЕТКА ЗАПУЩЕНА!</b>\n\n▫️▫️▫️▫️▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n🟩▫️▫️▫️▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n▫️🟩▫️▫️▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n▫️▫️🟩▫️▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n▫️▫️▫️🟩▫️",
        "🎰 <b>Крутим рулетку...</b>\n\n▫️▫️▫️▫️🟩",
    ]
    try:
        sent = await bot.send_message(
            chat_id=discussion_chat_id,
            text=(
                f"🎰 <b>РУЛЕТКА ЗАПУЩЕНА!</b>\n"
                f"👤 Участник: {player}\n\n"
                "Крутим рулетку..."
            ),
            parse_mode=ParseMode.HTML,
        )
        for frame in frames:
            await sent.edit_text(
                f"👤 Участник: {player}\n\n{frame}",
                parse_mode=ParseMode.HTML,
            )
            await asyncio.sleep(0.65)

        result_text = f"🎁 Выпало <b>{prize} ⭐</b>!"
        await sent.edit_text(
            f"🎰 <b>РУЛЕТКА ОСТАНОВЛЕНА!</b>\n"
            f"👤 Участник: {player}\n\n"
            f"{result_text}",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        logger.exception("Не удалось провести анимацию рулетки 5 000–10 000 звёзд")
        await message.answer("❌ Не получилось опубликовать рулетку. Проверь права бота в чате.")
        return

    recorded = record_star_win(target_id, prize, "sendd_gift10000")
    if recorded is None:
        await message.answer("⚠️ Рулетка опубликована, но не удалось списать приз. Проверь баланс вручную.")
        return
    log_action(
        f"Рулетка 5 000–10 000 звёзд: результат {prize} звёзд",
        actor_id=message.from_user.id,
        target_id=target_id,
    )
    await message.answer("✅ Рулетка опубликована в чате обсуждений.")


@router.message(Command("gift_win"))
async def gift_win_command(message: Message):
    """Назначает NFT за активность; объявление появится после следующего сообщения участника в группе."""
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    if message.chat.type != "private":
        await message.answer("Напиши эту команду мне в личные сообщения.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].startswith("@"):
        await message.answer("Формат: /gift_win @username")
        return
    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Не нашёл игрока. Он должен быть зарегистрирован в боте.")
        return
    target_id, username = target
    if GAME_CHAT_ID is None:
        await message.answer("⚠️ Не удалось определить группу обсуждений. Проверь DISCUSSION_GROUP_ID.")
        return
    with connect_db() as db:
        db.execute(
            "UPDATE pending_nft_activity_wins SET status='replaced' WHERE chat_id=? AND status='pending'",
            (GAME_CHAT_ID,),
        )
        db.execute(
            "INSERT INTO pending_nft_activity_wins(chat_id,target_id,status,created_at) VALUES(?,?,'pending',?)",
            (GAME_CHAT_ID,target_id,utc_timestamp_string()),
        )
    log_action("NFT за активность назначен участнику через /gift_win",actor_id=message.from_user.id,target_id=target_id)
    await message.answer(
        f"✅ NFT за активность назначен для @{escape(username)}.\n"
        "Он появится после следующего обычного сообщения участника в группе обсуждений."
    )


@router.message(Command("nftroulette"))
async def nft_roulette_command(message: Message):
    """Гарантирует NFT в следующей прокрутке /gift выбранного участника."""
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    if message.chat.type != "private":
        await message.answer("Напиши эту команду мне в личные сообщения.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].startswith("@"):
        await message.answer("Формат: /nftroulette @username")
        return
    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Не нашёл игрока. Он должен быть зарегистрирован в боте.")
        return
    target_id, username = target
    with connect_db() as db:
        db.execute(
            "UPDATE pending_roulette_nft_wins SET status='replaced' WHERE user_id=? AND status='pending'",
            (target_id,),
        )
        db.execute(
            "INSERT INTO pending_roulette_nft_wins(user_id,status,created_at) VALUES(?,'pending',?)",
            (target_id, utc_timestamp_string()),
        )
    log_action("Гарантированный NFT назначен на следующую прокрутку /gift",actor_id=message.from_user.id,target_id=target_id)
    await message.answer(
        f"🎡 Для @{escape(username)} назначен гарантированный NFT.\n"
        "Он выпадет при следующей прокрутке /gift этим участником. Один билет спишется как обычно."
    )


@router.message(Command("set_nft_image"))
async def set_nft_activity_image_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    photo_message = message.reply_to_message
    if message.chat.type != "private" or not photo_message or not photo_message.photo:
        await message.answer("Отправь картинку боту в личные сообщения, затем ответь на неё командой /set_nft_image.")
        return
    file_id = photo_message.photo[-1].file_id
    with connect_db() as db:
        db.execute(
            "INSERT INTO settings(key,value) VALUES('nft_activity_image_file_id',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (file_id,),
        )
    await message.answer("✅ Картинка для поздравления с NFT сохранена." )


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
    await message.answer(f"✅ {label} назначен модератором. Ему также автоматически открыт кейс модерации в апгрейдере. Он может выдавать и снимать билеты, но не управлять настройками бота.")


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
        await message.answer(f"✅ У {label} сняты права модератора. Доступ к кейсу модерации в апгрейдере также закрыт.")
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
        await message.answer("⛔ Эта команда доступна только администратору.")
        return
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
    await message.answer(
        "ℹ️ Процентные бонусы за приглашения отключены. "
        "Реферальная система продолжает начислять билеты за новых участников."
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
    await message.answer("🟢 Игра «Последний комментарий» включена!\nТеперь в группе обсуждений действует таймер ровно 3 минуты.\nЧтобы победить, удержи последний комментарий без новых сообщений все 3 минуты!")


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
    if GAME_CHAT_ID is None:
        await message.answer("⚠️ Не удалось определить группу обсуждений. Проверь DISCUSSION_GROUP_ID.")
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
        await message.answer("Формат: /send_gift @username\nУкажи username участника, зарегистрированного в боте.")
        return

    if target_id == message.from_user.id:
        await message.answer("Нельзя назначить приз самому себе.")
        return

    amount = random.SystemRandom().randint(100, 1000)
    if amount > get_bot_balance():
        await message.answer("⛔ На балансе бота недостаточно звёзд для такого приза.")
        return
    # Команду администратор запускает в личном чате с ботом, а подтверждение
    # победителя по-прежнему происходит обычным сообщением в группе обсуждений.
    reward_chat_id = GAME_CHAT_ID
    with connect_db() as db:
        if target_id is not None:
            db.execute(
                "UPDATE pending_star_gifts SET status='replaced' WHERE chat_id=? AND target_id=? AND status='pending'",
                (reward_chat_id, target_id)
            )
        elif target_username:
            db.execute(
                "UPDATE pending_star_gifts SET status='replaced' WHERE chat_id=? AND lower(target_username)=? AND status='pending'",
                (reward_chat_id, target_username)
            )
        db.execute(
            "INSERT INTO pending_star_gifts(chat_id,target_id,target_username,amount,status,created_at) VALUES(?,?,?,?, 'pending', ?)",
            (reward_chat_id, target_id, target_username, amount, utc_timestamp_string())
        )

    if target_id is not None:
        target_label = replied_user.mention_html() if replied_user else f"@{escape(target_username)}"
    else:
        target_label = f"@{escape(target_username)}"
    await message.answer(
        f"✅ Приз назначен для {target_label}: <b>{amount} ⭐</b>.\n"
        "Теперь участник должен написать любое обычное сообщение в группе обсуждений. "
        "После этого бот объявит о выигрыше, а звёзды ему вручную выдаст администратор.",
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
RANDOM_DROP_MIN_SECONDS = 30 * 60       # default: 30 minutes
RANDOM_DROP_MAX_SECONDS = 5 * 60 * 60   # default: 5 hours


def get_random_drop_interval_hours():
    with connect_db() as db:
        rows = dict(db.execute(
            "SELECT key, value FROM settings WHERE key IN ('random_drop_min_hours','random_drop_max_hours')"
        ).fetchall())
    minimum = max(0.0, min(24.0, float(rows.get("random_drop_min_hours", "0.5"))))
    maximum = max(minimum, min(24.0, float(rows.get("random_drop_max_hours", "5"))))
    return minimum, maximum


@router.message(Command("random_interval"))
async def random_interval_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("Формат: /random_interval 0 24\nУкажи минимум и максимум в часах (от 0 до 24).")
        return
    try:
        minimum, maximum = float(parts[1]), float(parts[2])
    except ValueError:
        await message.answer("⛔ Укажи два числа. Например: /random_interval 0 24")
        return
    if not (0 <= minimum <= maximum <= 24):
        await message.answer("⛔ Минимум не может быть меньше 0, максимум — больше 24, минимум не может превышать максимум.")
        return
    with connect_db() as db:
        db.execute("INSERT INTO settings(key,value) VALUES('random_drop_min_hours',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(minimum),))
        db.execute("INSERT INTO settings(key,value) VALUES('random_drop_max_hours',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(maximum),))
    log_action(f"Интервал случайных подарков установлен: {minimum:g}–{maximum:g} ч.", actor_id=message.from_user.id)
    await message.answer(f"✅ Интервал случайных подарков установлен: от {minimum:g} до {maximum:g} часов.")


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
    minimum, maximum = get_random_drop_interval_hours()
    await message.answer(f"🎁 Случайные выпадения включены! Интервал: от {minimum:g} до {maximum:g} часов.")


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
            minimum, maximum = get_random_drop_interval_hours()
            low, high = int(minimum * 3600), int(maximum * 3600)
            await asyncio.sleep(random.randint(max(1, low), max(1, high)))
            if not random_drop_enabled or GAME_CHAT_ID is None:
                break
            if not gifts_enabled():
                continue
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
    if not gifts_enabled():
        raise RuntimeError("Выдача подарков временно отключена")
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
    if not gifts_enabled():
        await message.answer("Глобальная выдача подарков сейчас отключена.")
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
        if not gifts_enabled():
            await query.answer("Подарки временно недоступны.", show_alert=True)
            return
        random_drop_claimed = True
        gift_key = (query.data or "").split(":", 1)[1]
        gift = next((item for item in RANDOM_DROP_GIFTS if item[0] == gift_key), None)
        gift_name = gift[1] if gift else "подарок"
        user = query.from_user
        with connect_db() as db:
            db.execute("INSERT INTO wins(user_id,gift_key,gift_name) VALUES(?,?,?)",(user.id,gift_key,gift_name))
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




@router.message(Command("roulette_on"))
async def roulette_on_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    with connect_db() as db:
        db.execute(
            "INSERT INTO settings(key,value) VALUES('roulette_enabled','1') "
            "ON CONFLICT(key) DO UPDATE SET value='1'"
        )
    log_action("Рулетка включена", actor_id=message.from_user.id)
    await message.answer("✅ Рулетка снова включена. Игроки могут прокручивать её.")


@router.message(Command("roulette_off"))
async def roulette_off_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    with connect_db() as db:
        db.execute(
            "INSERT INTO settings(key,value) VALUES('roulette_enabled','0') "
            "ON CONFLICT(key) DO UPDATE SET value='0'"
        )
    log_action("Рулетка выключена", actor_id=message.from_user.id)
    await message.answer("⛔ Рулетка отключена. Билеты за прокрутки не списываются.")


# =========================
# БАЛАНС САМОГО БОТА
# =========================
@router.message(Command("balance_bot"))
async def balance_bot_command(message: Message):
    balance = get_bot_balance()
    await message.answer(
        "╭━━━ ⭐ <b>БАЛАНС БОТА</b> ━━━╮\n"
        "┃\n"
        f"┃  💎 <b>{format_stars(balance)} ⭐</b>\n"
        "┃  <i>Доступно для новых выигрышей</i>\n"
        "┃\n"
        "╰━━━━━━━━━━━━━━━━━━╯",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("stars_paid"))
async def stars_paid_command(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Команда доступна только администраторам.")
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("Формат: /stars_paid @username")
        return
    target = resolve_ticket_target(parts[1])
    if not target:
        await message.answer("❌ Игрок не найден. Он должен быть зарегистрирован в боте.")
        return
    target_id, _username = target
    with connect_db() as db:
        rows = db.execute(
            "SELECT id,amount FROM star_wins WHERE user_id=? AND status='pending' ORDER BY id",
            (target_id,),
        ).fetchall()
        if not rows:
            await message.answer("У этого игрока нет ожидающих выдачи звёзд.")
            return
        db.execute(
            "UPDATE star_wins SET status='fulfilled', fulfilled_at=? "
            "WHERE user_id=? AND status='pending'",
            (utc_timestamp_string(), target_id),
        )
        total = sum(int(row[1]) for row in rows)
    log_action(f"Отмечена выдача {total} звёзд; призов: {len(rows)}", actor_id=message.from_user.id, target_id=target_id)
    await message.answer(
        f"✅ Отмечено как выданное: <b>{format_stars(total)} ⭐</b> ({len(rows)} приз.)",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("delete_stars"))
async def delete_stars_command(message: Message):
    if not message.from_user or not is_owner(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только владельцу бота.")
        return
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].isdigit() or int(parts[1]) <= 0:
        await message.answer(
            "Формат: <code>/delete_stars 500 @username</code>\n"
            "Списывает звёзды из ожидающих выдачи призов и возвращает их на баланс бота.",
            parse_mode=ParseMode.HTML,
        )
        return
    amount = int(parts[1])
    target = resolve_ticket_target(parts[2])
    if not target:
        await message.answer("❌ Игрок не найден. Он должен быть зарегистрирован в боте.")
        return
    target_id, username = target
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute(
            "SELECT id, amount, returned_amount FROM star_wins "
            "WHERE user_id=? AND status='pending' AND amount>returned_amount ORDER BY id DESC",
            (target_id,),
        ).fetchall()
        available = sum(int(row[1]) - int(row[2]) for row in rows)
        if amount > available:
            db.rollback()
            await message.answer(
                f"❌ У игрока ожидает выдачи только <b>{format_stars(available)} ⭐</b>. "
                "Уже выданные призы этой командой не отзываются.",
                parse_mode=ParseMode.HTML,
            )
            return
        left = amount
        for win_id, original_amount, returned_amount in rows:
            if left <= 0:
                break
            remaining = int(original_amount) - int(returned_amount)
            take = min(left, remaining)
            new_returned = int(returned_amount) + take
            new_status = "cancelled" if new_returned >= int(original_amount) else "pending"
            db.execute(
                "UPDATE star_wins SET returned_amount=?, status=? WHERE id=? AND status='pending'",
                (new_returned, new_status, win_id),
            )
            left -= take
        balance_row = db.execute(
            "SELECT value FROM settings WHERE key='bot_balance_stars'"
        ).fetchone()
        new_balance = (int(balance_row[0]) if balance_row else 88536) + amount
        db.execute(
            "INSERT INTO settings(key,value) VALUES('bot_balance_stars',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(new_balance),),
        )
        db.commit()
    log_action(
        f"Возврат {amount} звёзд из ожидающего выигрыша на баланс бота",
        actor_id=message.from_user.id, target_id=target_id,
    )
    await message.answer(
        "↩️ <b>ЗВЁЗДЫ ВОЗВРАЩЕНЫ</b>\n\n"
        f"👤 Игрок: <b>{('@' + escape(username)) if username else str(target_id)}</b>\n"
        f"➖ Списано у игрока: <b>{format_stars(amount)} ⭐</b>\n"
        f"➕ Возвращено в баланс бота: <b>{format_stars(amount)} ⭐</b>\n"
        f"💎 Новый баланс: <b>{format_stars(new_balance)} ⭐</b>",
        parse_mode=ParseMode.HTML,
    )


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

@router.message(Command("fakecontest"))
async def fakecontest_command(message: Message):
    """Публикует бесконечный фальшивый отсчёт в канале одним редактируемым сообщением."""
    logger.info("Команда /fakecontest получена от user_id=%s", message.from_user.id if message.from_user else None)
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer("⛔ Эта команда доступна только администраторам.")
        return
    try:
        status = await bot.send_message(
            chat_id=CHANNEL_ID,
            text=(
                "🎉 <b>ВНИМАНИЕ!</b>\n\n"
                "Скоро начнётся конкурс!\n"
                "Подготовьтесь к участию.\n\n"
                "⏳ До начала конкурса: <b>10</b>"
            ),
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        logger.exception("Не удалось опубликовать фейковый отсчёт в канале %s", CHANNEL_ID)
        await message.answer("❌ Не удалось опубликовать сообщение в канале. Проверьте права бота.")
        return
    await message.answer("✅ Отсчёт опубликован в Telegram-канале. При ограничении Telegram цифры могут задерживаться; удалите пост в канале, чтобы остановить цикл.")

    async def edit_countdown(text: str) -> bool:
        while True:
            try:
                await status.edit_text(text, parse_mode=ParseMode.HTML)
                return True
            except TelegramRetryAfter as exc:
                delay = max(1, int(exc.retry_after)) + 1
                logger.warning("Telegram ограничил редактирование отсчёта. Повтор через %s сек.", delay)
                await asyncio.sleep(delay)
            except TelegramBadRequest as exc:
                error_text = str(exc).lower()
                if "message is not modified" in error_text:
                    return True
                logger.info("Фейковый отсчёт остановлен: сообщение удалено или недоступно: %s", exc)
                return False
            except Exception:
                logger.exception("Ошибка редактирования фейкового отсчёта")
                await asyncio.sleep(3)

    while True:
        for number in range(9, 0, -1):
            await asyncio.sleep(1)
            if not await edit_countdown(
                "🎉 <b>ВНИМАНИЕ!</b>\n\n"
                "Скоро начнётся конкурс!\n"
                "Подготовьтесь к участию.\n\n"
                f"⏳ До начала конкурса: <b>{number}</b>"
            ):
                return
        await asyncio.sleep(1)
        if not await edit_countdown(
            "⚠️ <b>Произошла ошибка!</b>\n"
            "Не удалось запустить конкурс.\n"
            "Отчёт начинается заново..."
        ):
            return
        await asyncio.sleep(1)
        if not await edit_countdown(
            "🎉 <b>ВНИМАНИЕ!</b>\n\n"
            "Скоро начнётся конкурс!\n"
            "Подготовьтесь к участию.\n\n"
            "⏳ До начала конкурса: <b>10</b>"
        ):
            return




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

UPGRADER_PAYOUT_FACTOR = 0.96  # 4% site commission; x2 target gives exactly 48% win chance.


def upgrader_chance_for_values(source_value, target_value):
    """Shared 4%-commission formula for gift and Stars upgrades."""
    source = int(source_value or 0)
    target = int(target_value or 0)
    if source <= 0 or target <= source:
        return 0.0
    return min(0.95, UPGRADER_PAYOUT_FACTOR * source / target)


def upgrader_wheel_angle(chance, won):
    """Return a pointer angle that always lands inside the server-selected sector."""
    rng = random.SystemRandom()
    half_win = max(0.0, min(180.0, float(chance or 0) * 180.0))
    if won and half_win > 0:
        return rng.uniform(-half_win, half_win)
    gray_span = max(0.0, 360.0 - 2.0 * half_win)
    return (half_win + rng.uniform(0.0, gray_span)) % 360.0 if gray_span else 0.0


def upgrader_chance(source_key, target_key):
    source = UPGRADER_GIFTS[source_key][2]
    target = UPGRADER_GIFTS[target_key][2]
    return upgrader_chance_for_values(source, target)

def is_upgrader_nft(key):
    return key == "nft" or key.startswith("nft_")

def upgrader_target_allowed(source_key, target_key):
    if source_key not in UPGRADER_GIFTS or target_key not in UPGRADER_GIFTS:
        return False
    if source_key == target_key:
        return False
    source_value = UPGRADER_GIFTS[source_key][2]
    target_value = UPGRADER_GIFTS[target_key][2]
    if target_value < source_value * 1.2:
        return False
    # NFT targets must have at least a 1% displayed win probability.
    if is_upgrader_nft(target_key) and upgrader_chance_for_values(source_value, target_value) < 0.01:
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
        logger.warning("Mini App auth rejected: initData missing (length=%s)", len(init_data) if isinstance(init_data, str) else -1)
        return None
    try:
        pairs = urllib.parse.parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        if len(pairs) != len({key for key, _value in pairs}):
            logger.warning("Mini App auth rejected: duplicate fields")
            return None
        data = dict(pairs)
        received_hash = data.pop("hash", None)
        if not received_hash or not re.fullmatch(r"[0-9a-fA-F]{64}", received_hash):
            logger.warning("Mini App auth rejected: missing/invalid hash")
            return None
        check_string = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        calculated = hmac.new(secret, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            logger.warning("Mini App auth rejected: signature mismatch (fields=%s)", ",".join(sorted(data.keys())))
            return None
        auth_date = int(data["auth_date"])
        now = int(time.time())
        if auth_date > now + 60 or now - auth_date > 86400:
            logger.warning("Mini App auth rejected: auth_date outside allowed window")
            return None
        user = json.loads(data["user"])
        if not isinstance(user, dict) or isinstance(user.get("id"), bool):
            logger.warning("Mini App auth rejected: invalid user payload")
            return None
        user["id"] = int(user["id"])
        return user if user["id"] > 0 else None
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        logger.exception("Mini App auth rejected: malformed initData")
        return None

UPGRADER_MARKET_CACHE_TTL = 900  # StarPrice refreshes Telegram marketplace prices about every 15 minutes.
_UPGRADER_MARKET_CACHE = {"at": 0, "data": None}
_UPGRADER_MARKET_REFRESH_TASK = None
_TELEGRAM_GIFT_FILE_IDS = {}


STARPRICE_SECRET_FILE = os.path.join(os.path.dirname(DB_NAME) or ".", ".starprice.env")


def _load_starprice_api_key():
    env_key = os.getenv("STARPRICE_API_KEY", "").strip()
    if env_key:
        return env_key
    try:
        with open(STARPRICE_SECRET_FILE, "r", encoding="utf-8") as secret_file:
            for line in secret_file:
                if line.startswith("STARPRICE_API_KEY="):
                    return line.partition("=")[2].strip()
    except FileNotFoundError:
        pass
    except Exception:
        logger.warning("Не удалось прочитать локальный файл ключа StarPrice")
    return ""


def _store_starprice_api_key(api_key):
    if not isinstance(api_key, str) or not api_key.startswith("spg_") or any(ch in api_key for ch in "\r\n"):
        raise ValueError("Invalid StarPrice project key")
    directory = os.path.dirname(STARPRICE_SECRET_FILE) or "."
    os.makedirs(directory, exist_ok=True)
    temp_path = STARPRICE_SECRET_FILE + ".tmp"
    fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as secret_file:
            secret_file.write("STARPRICE_API_KEY=" + api_key + "\n")
            secret_file.flush()
            os.fsync(secret_file.fileno())
        os.replace(temp_path, STARPRICE_SECRET_FILE)
        os.chmod(STARPRICE_SECRET_FILE, 0o600)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


async def ensure_starprice_api_key():
    """Load an existing project key or create one from an owner-provided temporary setup token."""
    existing_key = _load_starprice_api_key()
    if existing_key:
        return existing_key
    setup_token = os.getenv("STARPRICE_SETUP_TOKEN", "").strip()
    if not setup_token:
        return ""
    setup_url = "https://starprice.me/api/v1/setup/gifts"
    headers = {"Authorization": "Bearer " + setup_token, "Accept": "application/json"}
    timeout = aiohttp.ClientTimeout(total=15, connect=4, sock_read=10)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(setup_url, headers=headers, allow_redirects=False) as response:
                if response.status != 200:
                    logger.warning("StarPrice setup check failed with HTTP %s; no key was created", response.status)
                    return ""
                setup_state = await response.json(content_type=None)
            if not isinstance(setup_state, dict) or "project" not in setup_state:
                logger.warning("StarPrice setup check returned an unexpected response; no key was created")
                return ""
            if setup_state.get("project"):
                logger.warning("StarPrice setup token is already linked to a project; refusing to create another key")
                return ""
            async with session.post(
                setup_url,
                headers={**headers, "Content-Type": "application/json"},
                json={"project": "Gift Chance Bot"},
                allow_redirects=False,
            ) as response:
                if response.status != 201:
                    logger.warning("StarPrice project key issuance failed with HTTP %s; no automatic retry", response.status)
                    return ""
                setup_result = await response.json(content_type=None)
        api_key = setup_result.get("api_key") if isinstance(setup_result, dict) else None
        if not isinstance(api_key, str) or not api_key.startswith("spg_"):
            logger.warning("StarPrice setup response did not contain a valid project key; secret was not persisted")
            return ""
        try:
            _store_starprice_api_key(api_key)
        except Exception:
            logger.exception("Could not securely persist the StarPrice project key; temporary setup access was not closed")
            return ""
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.delete(setup_url, headers=headers, allow_redirects=False) as response:
                    if response.status not in (200, 204):
                        logger.warning("StarPrice temporary setup access could not be closed (HTTP %s)", response.status)
        except Exception:
            logger.warning("StarPrice temporary setup access could not be closed; remove STARPRICE_SETUP_TOKEN from Railway variables")
        os.environ.pop("STARPRICE_SETUP_TOKEN", None)
        logger.info("StarPrice project key stored securely; temporary setup access closed")
        return api_key
    except Exception:
        logger.warning("StarPrice delegated setup failed; no credentials were logged", exc_info=True)
        return ""


def upgrader_catalog_response(data, request):
    """Return compact JSON and use gzip when the client supports it."""
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    headers = {"Cache-Control": "no-store", "Vary": "Accept-Encoding"}
    if "gzip" in str(request.headers.get("Accept-Encoding", "")).lower():
        body = gzip.compress(body, compresslevel=5)
        headers["Content-Encoding"] = "gzip"
    return web.Response(body=body, headers=headers, content_type="application/json")


async def _refresh_upgrader_catalog():
    """Fetch and cache the Telegram gift and NFT market catalogue."""
    now = time.time()
    cached = _UPGRADER_MARKET_CACHE.get("data")
    if cached and now - _UPGRADER_MARKET_CACHE.get("at", 0) < UPGRADER_MARKET_CACHE_TTL:
        for key in [key for key in UPGRADER_GIFTS if key.startswith("tg_")]:
            UPGRADER_GIFTS.pop(key, None)
        for item in cached.get("gifts", []):
            if item.get("type") == "regular" and str(item.get("key") or "").startswith("tg_"):
                UPGRADER_GIFTS[item["key"]] = (item.get("emoji") or "🎁", item.get("name") or "Подарок Telegram", int(item.get("valueStars") or 0), 0.0)
        return cached
    regular, collectibles = [], []
    telegram_updated = datetime.now(timezone.utc).isoformat()
    timeout = aiohttp.ClientTimeout(total=8, connect=3, sock_read=5)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"https://api.telegram.org/bot{BOT_TOKEN}/getAvailableGifts", headers={"Accept":"application/json"}) as response:
                if response.status != 200:
                    raise RuntimeError(f"Telegram getAvailableGifts HTTP {response.status}")
                telegram_data = await response.json(content_type=None)
        if not telegram_data.get("ok"):
            raise RuntimeError("Telegram did not return available gifts")
        for key in [key for key in UPGRADER_GIFTS if key.startswith("tg_")]:
            UPGRADER_GIFTS.pop(key, None)
        for row in telegram_data.get("result", {}).get("gifts", []):
            if not isinstance(row, dict):
                continue
            gift_id = str(row.get("id") or "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", gift_id):
                continue
            sticker = row.get("sticker") if isinstance(row.get("sticker"), dict) else {}
            thumb = sticker.get("thumbnail") if isinstance(sticker.get("thumbnail"), dict) else {}
            file_id = thumb.get("file_id") or sticker.get("file_id")
            if file_id:
                _TELEGRAM_GIFT_FILE_IDS[gift_id] = file_id
            stars = int(row.get("star_count") or 0)
            if stars <= 0:
                continue
            emoji = str(sticker.get("emoji") or "🎁")
            key = "tg_" + gift_id
            gift_names = {"🧸":"Мишка","🏆":"Кубок","❤️":"Сердце","🌹":"Роза","🎂":"Торт","🍾":"Шампанское","💐":"Букет","🚀":"Ракета","💍":"Кольцо","💎":"Алмаз"}
            name = ("Сердечко Telegram" if emoji in ("❤️", "❤", "💗", "💖") else gift_names.get(emoji, "Подарок") + " Telegram")
            UPGRADER_GIFTS[key] = (emoji, name, stars, 0.0)
            regular.append({"key":key,"name":name,"emoji":emoji,
                "image":f"/api/upgrader/gift-image/{gift_id}" if file_id else "",
                "valueStars":stars,"type":"regular"})
    except Exception as exc:
        logger.warning("Не удалось получить официальные Telegram gifts: %s", exc)
        if cached:
            regular = [item for item in cached.get("gifts", []) if item.get("type") == "regular"]
            for item in regular:
                key = str(item.get("key") or "")
                if key.startswith("tg_"):
                    UPGRADER_GIFTS[key] = (item.get("emoji") or "🎁", item.get("name") or "Подарок Telegram", int(item.get("valueStars") or 0), 0.0)

    collectibles, nft_updated = [], None
    starprice_key = await ensure_starprice_api_key()
    starprice_headers = {"Accept":"application/json","User-Agent":"GiftChanceUpgrader/2.3"}
    starprice_base = "https://starprice.me" if starprice_key else "https://starprice.net"
    if starprice_key:
        # Never send project credentials to the legacy host or through a redirect.
        starprice_headers["X-API-Key"] = starprice_key
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(starprice_base + "/api/v1/gifts", headers=starprice_headers) as response:
                if response.status != 200:
                    raise RuntimeError(f"StarPrice HTTP {response.status}")
                raw = await response.json(content_type=None)
        rows = raw if isinstance(raw, list) else raw.get("gifts", raw.get("collections", []))
        nft_updated = raw.get("updated_at") if isinstance(raw, dict) else None
        # StarPrice project keys are limited to 60 requests per minute.
        # Space collection requests so a complete 126-collection refresh stays within quota.
        starprice_rate_lock = asyncio.Lock()
        starprice_last_request = [time.monotonic()]
        # The list endpoint may contain collection summaries only. Hydrate each
        # collection once so individual models (e.g. Lunar Snake variants) have
        # their own Telegram-Stars floor instead of one shared collection price.
        if rows and not any(isinstance(row, dict) and isinstance(row.get("models"), list) for row in rows):
            semaphore = asyncio.Semaphore(12)
            connector = aiohttp.TCPConnector(limit=16, ttl_dns_cache=300)
            async with aiohttp.ClientSession(timeout=timeout, connector=connector) as detail_session:
                async def fetch_collection_details(row):
                    if not isinstance(row, dict):
                        return row
                    slug = str(row.get("slug") or "")
                    if not slug:
                        return row
                    try:
                        async with semaphore:
                            if starprice_key:
                                async with starprice_rate_lock:
                                    delay = 1.05 - (time.monotonic() - starprice_last_request[0])
                                    if delay > 0:
                                        await asyncio.sleep(delay)
                                    starprice_last_request[0] = time.monotonic()
                            async with detail_session.get(starprice_base + "/api/v1/gifts/" + urllib.parse.quote(slug, safe=""), headers=starprice_headers) as detail_response:
                                if detail_response.status != 200:
                                    logger.debug("StarPrice collection %s returned HTTP %s", slug, detail_response.status)
                                    return row
                                detail = await detail_response.json(content_type=None)
                        if isinstance(detail, dict):
                            return detail.get("gift") if isinstance(detail.get("gift"), dict) and isinstance(detail.get("model"), dict) else detail
                    except Exception as detail_exc:
                        logger.debug("Не удалось загрузить модели StarPrice для %s: %s", slug, detail_exc)
                    return row
                rows = await asyncio.gather(*(fetch_collection_details(row) for row in rows))
        for row in rows:
            if not isinstance(row, dict):
                continue
            def market_star_value(offers, floor):
                # The upgrader uses only the Telegram in-app marketplace floor,
                # denominated in Stars. Never convert or fall back to GRAM/TON/fiat.
                candidates = list(offers) if isinstance(offers, list) else []
                if isinstance(floor, dict):
                    candidates.append(floor)
                values = []
                for offer in candidates:
                    if not isinstance(offer, dict):
                        continue
                    market = str(offer.get("market") or offer.get("source") or offer.get("marketplace") or "").lower()
                    currency = str(offer.get("currency") or "").upper()
                    price = offer.get("price")
                    if market in ("telegram", "t.me", "telegram marketplace") and currency == "STARS" and isinstance(price, (int, float)) and price > 0:
                        values.append(int(round(price)))
                return min(values) if values else 0
            slug, gift_name = str(row.get("slug") or ""), str(row.get("name") or row.get("slug") or "Telegram collectible")
            fragment_image_name = re.sub(r"[^A-Za-z0-9]", "", gift_name) or slug.replace("-", "")
            cdn_image_name = re.sub(r"[^a-z0-9]+", "_", gift_name.lower()).strip("_")
            models = row.get("models") if isinstance(row.get("models"),list) else []
            priced_models = 0
            for model in models:
                if not isinstance(model,dict): continue
                mf=model.get("floor") if isinstance(model.get("floor"),dict) else {}
                value=market_star_value(model.get("offers",[]),mf)
                model_slug=str(model.get("slug") or "")
                if not model_slug: continue
                key="nft_market_"+slug+"_"+model_slug
                model_name=str(model.get("name") or model_slug)
                image=model.get("image") or f"https://fragment.com/file/gifts/{urllib.parse.quote(fragment_image_name, safe='')}/thumb.webp"
                UPGRADER_GIFTS[key]=("💎",gift_name+" · "+model_name,value,0.0)
                collectibles.append({"key":key,
                    "name":gift_name+" · "+model_name,"image":image,
                    "imageFallback":f"https://cdn.jsdelivr.net/gh/ssamy2/TG_Photos@main/webp/by_name/{urllib.parse.quote(cdn_image_name, safe='')}.webp",
                    "valueStars":value,"type":"nft"})
                if value > 0: priced_models += 1
            if not priced_models:
                floor=row.get("floor") if isinstance(row.get("floor"),dict) else {}
                value=market_star_value(row.get("offers",[]),floor)
                if slug and value>0:
                    key="nft_market_"+slug
                    UPGRADER_GIFTS[key]=("💎",gift_name,value,0.0)
                    collectibles.append({"key":key,"name":gift_name,
                        "image":row.get("image") or f"https://fragment.com/file/gifts/{urllib.parse.quote(fragment_image_name, safe='')}/thumb.webp",
                        "imageFallback":f"https://cdn.jsdelivr.net/gh/ssamy2/TG_Photos@main/webp/by_name/{urllib.parse.quote(cdn_image_name, safe='')}.webp",
                        "valueStars":value,"type":"nft"})
    except Exception as exc:
        logger.warning("Не удалось получить рыночные Telegram NFT: %s", exc)
        if cached:
            collectibles=[item for item in cached.get("gifts",[]) if item.get("type")=="nft"]

    gifts=regular+collectibles
    try:
        with connect_db() as db:
            overrides=db.execute("SELECT gift_key,price_stars FROM upgrader_price_overrides").fetchall()
            for key,price in overrides:
                if key.startswith("tg_"):
                    continue
                if key in UPGRADER_GIFTS:
                    old=UPGRADER_GIFTS[key]; UPGRADER_GIFTS[key]=(old[0],old[1],int(price),old[3])
                    for item in gifts:
                        if item.get("key")==key:
                            item["valueStars"]=int(price)
                            if item.get("type")=="regular": item["priceStars"]=int(price)
            day=datetime.now(timezone.utc).strftime("%Y-%m-%d")
            captured=datetime.now(timezone.utc).isoformat()
            for item in gifts:
                if int(item.get("valueStars") or 0)>0:
                    db.execute("""INSERT INTO upgrader_price_history
                        (gift_key,day_key,price_stars,currency,market_price,captured_at)
                        VALUES(?,?,?,?,?,?) ON CONFLICT(gift_key,day_key) DO UPDATE SET
                        price_stars=excluded.price_stars,currency=excluded.currency,
                        market_price=excluded.market_price,captured_at=excluded.captured_at""",
                        (item["key"],day,int(item["valueStars"]), "STARS",
                         float(item["valueStars"]) if item.get("type") == "nft" else None,captured))
    except Exception:
        logger.exception("Не удалось сохранить историю цен каталога")
    data={"gifts":gifts,"updatedAt":datetime.now(timezone.utc).isoformat(),
        "telegramUpdatedAt":telegram_updated,"nftUpdatedAt":nft_updated,
        "source":"Telegram + StarPrice","sourceUrl":"https://starprice.me/gifts",
        "regularCount":len(regular),"nftCount":len(collectibles)}
    _UPGRADER_MARKET_CACHE.update({"at":time.time(),"data":data})
    return data


def _log_upgrader_market_refresh(task):
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.exception("Фоновое обновление NFT-каталога завершилось ошибкой")


def _start_upgrader_market_refresh():
    global _UPGRADER_MARKET_REFRESH_TASK
    if _UPGRADER_MARKET_REFRESH_TASK is not None and not _UPGRADER_MARKET_REFRESH_TASK.done():
        return _UPGRADER_MARKET_REFRESH_TASK
    _UPGRADER_MARKET_REFRESH_TASK = asyncio.create_task(_refresh_upgrader_catalog())
    _UPGRADER_MARKET_REFRESH_TASK.add_done_callback(_log_upgrader_market_refresh)
    return _UPGRADER_MARKET_REFRESH_TASK


async def upgrader_catalog_api(request):
    """Serve the last catalogue immediately and refresh stale data in the background."""
    cached = _UPGRADER_MARKET_CACHE.get("data")
    task = _UPGRADER_MARKET_REFRESH_TASK
    refreshing = task is not None and not task.done()
    if not cached or time.time() - _UPGRADER_MARKET_CACHE.get("at", 0) >= UPGRADER_MARKET_CACHE_TTL:
        task = _start_upgrader_market_refresh()
        refreshing = not task.done()
    if cached:
        data = dict(cached)
    else:
        data = {
            "gifts": [],
            "updatedAt": None,
            "telegramUpdatedAt": None,
            "nftUpdatedAt": None,
            "source": "Telegram + StarPrice",
            "sourceUrl": "https://starprice.me/gifts",
            "regularCount": 0,
            "nftCount": 0,
        }
    data["refreshing"] = refreshing
    return upgrader_catalog_response(data, request)


async def upgrader_gift_image_api(request):
    gift_id=request.match_info.get("gift_id","")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",gift_id): return web.Response(status=404)
    file_id=_TELEGRAM_GIFT_FILE_IDS.get(gift_id)
    if not file_id:
        await upgrader_catalog_api(request)
        file_id=_TELEGRAM_GIFT_FILE_IDS.get(gift_id)
    if not file_id: return web.Response(status=404)
    timeout=aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"https://api.telegram.org/bot{BOT_TOKEN}/getFile",params={"file_id":file_id}) as response:
                meta=await response.json(content_type=None)
            if not meta.get("ok") or not meta.get("result",{}).get("file_path"): return web.Response(status=502)
            file_path=meta["result"]["file_path"]
            async with session.get(f"https://api.telegram.org/file/bot{BOT_TOKEN}/{file_path}") as response:
                if response.status!=200: return web.Response(status=502)
                body=await response.read()
                content_type=response.headers.get("Content-Type","image/webp").split(";")[0]
        return web.Response(body=body,content_type=content_type,headers={"Cache-Control":"public, max-age=86400"})
    except Exception:
        logger.exception("Не удалось отдать изображение Telegram gift %s",gift_id)
        return web.Response(status=502)


async def upgrader_catalog_detail_api(request):
    slug = request.match_info.get("slug", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", slug):
        return web.json_response({"error": "Некорректная коллекция."}, status=400)
    url = "https://starprice.net/api/v1/gifts/" + urllib.parse.quote(slug, safe="")
    try:
        timeout = aiohttp.ClientTimeout(total=12)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, headers={"Accept": "application/json", "User-Agent": "SukunaUpgrader/1.0"}) as response:
                if response.status != 200:
                    return web.json_response({"error": "Данные коллекции пока недоступны."}, status=502)
                data = await response.json(content_type=None)
        if not isinstance(data, dict):
            return web.json_response({"error": "Некорректный ответ каталога."}, status=502)
        rates = data.get("rates") if isinstance(data.get("rates"), dict) else {}
        star_rub = rates.get("star_rub")
        def to_market_stars(offers, floor):
            values = []
            for offer in offers if isinstance(offers, list) else []:
                if not isinstance(offer, dict):
                    continue
                rub = offer.get("rub")
                if isinstance(rub, (int, float)) and rub > 0 and isinstance(star_rub, (int, float)) and star_rub > 0:
                    values.append(float(rub) / float(star_rub))
                elif str(offer.get("currency", "")).upper() == "STARS" and isinstance(offer.get("price"), (int, float)) and offer.get("price") > 0:
                    values.append(float(offer["price"]))
            if not values and isinstance(floor, dict):
                rub = floor.get("rub")
                if isinstance(rub, (int, float)) and rub > 0 and isinstance(star_rub, (int, float)) and star_rub > 0:
                    values.append(float(rub) / float(star_rub))
                elif str(floor.get("currency", "")).upper() == "STARS" and isinstance(floor.get("price"), (int, float)):
                    values.append(float(floor["price"]))
            return max(1, int(round(min(values)))) if values else 0
        gift = data.get("gift") if isinstance(data.get("gift"), dict) else {}
        collection_floor = data.get("floor") if isinstance(data.get("floor"), dict) else {}
        collection_value = to_market_stars(data.get("offers"), collection_floor)
        collection_key = "nft_market_" + str(gift.get("slug") or slug)
        if collection_value > 0:
            UPGRADER_GIFTS[collection_key] = ("✨", str(gift.get("name") or slug), collection_value, 0.0)
        for model in data.get("models", []) if isinstance(data.get("models"), list) else []:
            if not isinstance(model, dict):
                continue
            model_floor = model.get("floor") if isinstance(model.get("floor"), dict) else {}
            model_offers = model.get("offers") if isinstance(model.get("offers"), list) else []
            model_value = to_market_stars(model_offers, model_floor)
            priced_offers = [offer for offer in model_offers if isinstance(offer, dict) and isinstance(offer.get("rub"), (int, float)) and offer.get("rub") > 0]
            best_offer = min(priced_offers, key=lambda offer: float(offer.get("rub"))) if priced_offers else None
            if best_offer:
                model["market"] = best_offer.get("market")
                model["marketUpdatedAt"] = best_offer.get("updated_at")
            model_slug = str(model.get("slug") or "")
            if model_slug and model_value > 0:
                model_key = collection_key + "_" + model_slug
                model["key"] = model_key
                model["valueStars"] = model_value
                UPGRADER_GIFTS[model_key] = ("✨", str(gift.get("name") or slug) + " · " + str(model.get("name") or model_slug), model_value, 0.0)
        data["key"] = collection_key if collection_value > 0 else None
        data["valueStars"] = collection_value
        return web.json_response(data, headers={"Cache-Control": "public, max-age=120"})
    except Exception:
        logger.exception("Не удалось загрузить NFT-коллекцию %s", slug)
        return web.json_response({"error": "Не удалось загрузить модели этой коллекции."}, status=502)

async def upgrader_index(request):
    response = web.FileResponse(os.path.join(UPGRADER_WEB_DIR, "index.html"))
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response

# Both Telegram accounts supplied by the owner are allowed to manage the upgrader.
# This is separate from the main bot's admin/moderator permissions.
UPGRADER_OWNER_IDS = {8573534374, 8027490639}


def is_upgrader_admin(user_id):
    """The owner accounts and explicitly registered upgrader admins can manage the Mini App."""
    try:
        uid = int(user_id)
        if uid in UPGRADER_OWNER_IDS:
            return True
        with connect_db() as db:
            return db.execute("SELECT 1 FROM upgrader_admins WHERE user_id=? LIMIT 1", (uid,)).fetchone() is not None
    except (TypeError, ValueError, sqlite3.Error):
        return False


def resolve_upgrader_admin_target(raw_target):
    """Resolve @username only from users already known to the bot; numeric IDs are accepted."""
    value = str(raw_target or "").strip()
    if value.startswith("@"):
        username = value[1:].strip().lower()
        if not re.fullmatch(r"[a-z0-9_]{5,32}", username):
            raise ValueError
        with connect_db() as db:
            row = db.execute(
                "SELECT user_id, username FROM users WHERE lower(username)=? LIMIT 1",
                (username,),
            ).fetchone()
        if not row:
            raise ValueError
        return int(row[0]), row[1]
    target = int(value or 0)
    if target <= 0:
        raise ValueError
    return target, None

def grant_upgrader_stars_once(username, amount, grant_key):
    """Apply a specifically requested one-time wallet grant, idempotently."""
    with connect_db() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS upgrader_oneoff_grants (
                grant_key TEXT PRIMARY KEY,
                target_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )"""
        )
        row = db.execute(
            "SELECT user_id, username FROM users WHERE lower(replace(username,'@',''))=? LIMIT 1",
            (str(username).strip().lstrip("@").lower(),),
        ).fetchone()
        if not row:
            logger.warning("One-off upgrader grant %s not applied: username @%s is not in users table", grant_key, username)
            return False
        target_id = int(row[0])
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM upgrader_oneoff_grants WHERE grant_key=?", (grant_key,)).fetchone():
            logger.info("One-off upgrader grant %s was already applied", grant_key)
            return True
        now = utc_timestamp_string()
        db.execute("INSERT OR IGNORE INTO upgrader_wallets(user_id,balance) VALUES(?,0)", (target_id,))
        db.execute(
            "UPDATE upgrader_wallets SET balance=balance+?,updated_at=? WHERE user_id=?",
            (int(amount), now, target_id),
        )
        balance = int(db.execute(
            "SELECT balance FROM upgrader_wallets WHERE user_id=?", (target_id,)
        ).fetchone()[0])
        db.execute(
            "INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)",
            (target_id, int(amount), f"upgrader_admin_oneoff:{grant_key}", balance, now),
        )
        db.execute(
            "INSERT INTO upgrader_oneoff_grants(grant_key,target_id,amount,created_at) VALUES(?,?,?,?)",
            (grant_key, target_id, int(amount), now),
        )
        db.execute(
            "INSERT INTO upgrader_admin_logs(actor_id,action,target_id,details) VALUES(?,?,?,?)",
            (0, "grant_stars_oneoff", target_id, f"{grant_key}:{int(amount)}"),
        )
        logger.info("One-off upgrader grant %s applied: user_id=%s amount=%s balance=%s", grant_key, target_id, amount, balance)
        return True

async def upgrader_admin_api(request):
    user=verify_webapp_init_data(request.headers.get("X-Telegram-Init-Data",""))
    if not user: return web.json_response({"error":"Открой мини-приложение через Telegram-бота."},status=401)
    actor=int(user["id"])
    if not is_upgrader_admin(actor): return web.json_response({"error":"Нет доступа к панели управления апгрейдером."},status=403)
    if request.method=="GET":
        if not any(key.startswith("nft_market_") and int(value[2] or 0)>0 for key,value in UPGRADER_GIFTS.items()):
            _UPGRADER_MARKET_CACHE["at"] = 0
            await upgrader_catalog_api(request)
        with connect_db() as db:
            admins=db.execute("SELECT user_id,granted_by,created_at FROM upgrader_admins ORDER BY created_at").fetchall()
            promos=db.execute("SELECT code,min_amount,max_amount,nft_chance,max_uses,uses,active,created_at FROM upgrader_promos ORDER BY created_at DESC LIMIT 50").fetchall()
            history=db.execute("SELECT gift_key,day_key,price_stars,currency,market_price,captured_at FROM upgrader_price_history ORDER BY captured_at DESC LIMIT 30").fetchall()
            withdrawals=db.execute("SELECT id,user_id,amount,fee,status,gift_key,gift_name,gift_value,created_at FROM upgrader_withdrawals WHERE status IN ('pending','processing') ORDER BY id ASC LIMIT 100").fetchall()
        candidates=[{"key":k,"name":v[1],"valueStars":int(v[2])} for k,v in UPGRADER_GIFTS.items() if k.startswith("nft_market_") and int(v[2] or 0)>0]
        return web.json_response({"admin":True,"isOwner":is_owner(actor),
            "admins":[dict(zip(("user_id","granted_by","created_at"),row)) for row in admins],
            "promos":[dict(zip(("code","min_amount","max_amount","nft_chance","max_uses","uses","active","created_at"),row)) for row in promos],
            "priceHistory":[dict(zip(("gift_key","day_key","price_stars","currency","market_price","captured_at"),row)) for row in history],
            "withdrawals":[{"id":w[0],"userId":w[1],"amount":w[2],"fee":w[3],"status":w[4],"giftKey":w[5],"giftName":w[6],"giftValue":w[7],"createdAt":w[8]} for w in withdrawals],
            "nftCandidates":candidates})
    try:
        body=await request.json(); action=str(body.get("action") or "")
        if action=="withdraw_complete":
            withdrawal_id=int(body.get("id") or 0)
            key=str(body.get("giftKey") or "")
            if key not in UPGRADER_GIFTS or not key.startswith("nft_market_"):
                raise ValueError
            gift_name=UPGRADER_GIFTS[key][1]
            gift_value=int(UPGRADER_GIFTS[key][2])
            with connect_db() as db:
                db.execute("BEGIN IMMEDIATE")
                row=db.execute("SELECT amount,status FROM upgrader_withdrawals WHERE id=?",(withdrawal_id,)).fetchone()
                if not row or row[1] not in ("pending","processing") or gift_value>int(row[0]):
                    db.rollback()
                    return web.json_response({"error":"NFT не подходит по стоимости или заявка уже обработана."},status=400)
                db.execute("UPDATE upgrader_withdrawals SET status='completed',gift_key=?,gift_name=?,gift_value=?,reviewed_by=?,reviewed_at=? WHERE id=?",
                           (key,gift_name,gift_value,actor,utc_timestamp_string(),withdrawal_id))
                db.execute("INSERT INTO upgrader_admin_logs(actor_id,action,details) VALUES(?,?,?)",
                           (actor,action,f"withdrawal:{withdrawal_id}:{key}:{gift_value}"))
                db.commit()
            return web.json_response({"ok":True})
        if action=="withdraw_reject":
            withdrawal_id=int(body.get("id") or 0)
            with connect_db() as db:
                db.execute("BEGIN IMMEDIATE")
                row=db.execute("SELECT user_id,amount,fee,status FROM upgrader_withdrawals WHERE id=?",(withdrawal_id,)).fetchone()
                if not row or row[3] not in ("pending","processing"):
                    db.rollback()
                    return web.json_response({"error":"Заявка уже обработана."},status=400)
                target=int(row[0]); refund=int(row[1])+int(row[2])
                wallet=db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?",(target,)).fetchone()
                balance=(int(wallet[0]) if wallet else 0)+refund
                db.execute("INSERT INTO upgrader_wallets(user_id,balance,updated_at) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET balance=excluded.balance,updated_at=excluded.updated_at",
                           (target,balance,utc_timestamp_string()))
                db.execute("UPDATE upgrader_withdrawals SET status='rejected',reviewed_by=?,reviewed_at=?,review_note='Отклонено администратором' WHERE id=?",
                           (actor,utc_timestamp_string(),withdrawal_id))
                db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)",
                           (target,refund,"withdrawal_admin_refund",balance,utc_timestamp_string()))
                db.execute("INSERT INTO upgrader_admin_logs(actor_id,action,target_id,details) VALUES(?,?,?,?)",
                           (actor,action,target,f"withdrawal:{withdrawal_id}"))
                db.commit()
            return web.json_response({"ok":True,"refunded":refund})
        if action=="grant_stars":
            target, _target_username = resolve_upgrader_admin_target(body.get("userId"))
            amount=int(body.get("amount") or 0)
            if not 1<=amount<=10000000: raise ValueError
            with connect_db() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("INSERT OR IGNORE INTO upgrader_wallets(user_id,balance) VALUES(?,0)",(target,))
                db.execute("UPDATE upgrader_wallets SET balance=balance+?,updated_at=? WHERE user_id=?",(amount,utc_timestamp_string(),target))
                balance=int(db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?",(target,)).fetchone()[0])
                db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)",(target,amount,f"upgrader_admin:{actor}",balance,utc_timestamp_string()))
                db.execute("INSERT INTO upgrader_admin_logs(actor_id,action,target_id,details) VALUES(?,?,?,?)",(actor,action,target,str(amount)))
            return web.json_response({"ok":True,"balance":balance})
        if action=="grant_gift":
            target, _target_username = resolve_upgrader_admin_target(body.get("userId"))
            key = str(body.get("key") or "")
            quantity = int(body.get("quantity") or 1)
            if key not in UPGRADER_GIFTS or is_upgrader_nft(key) or not 1 <= quantity <= 100:
                raise ValueError
            with connect_db() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    """INSERT INTO upgrader_inventory(user_id,gift_key,quantity)
                       VALUES(?,?,?) ON CONFLICT(user_id,gift_key)
                       DO UPDATE SET quantity=quantity+excluded.quantity""",
                    (target, key, quantity),
                )
                db.execute(
                    "INSERT INTO upgrader_admin_logs(actor_id,action,target_id,details) VALUES(?,?,?,?)",
                    (actor, action, target, f"{key}:{quantity}"),
                )
            return web.json_response({"ok":True,"targetId":target,"key":key,"quantity":quantity})
        if action=="test_spin":
            source = str(body.get("source") or "")
            target = str(body.get("target") or "")
            if (
                source not in UPGRADER_GIFTS or target not in UPGRADER_GIFTS
                or is_upgrader_nft(source) or is_upgrader_nft(target)
                or not upgrader_target_allowed(source, target)
            ):
                raise ValueError
            chance = upgrader_chance(source, target)
            won = random.SystemRandom().random() < chance
            with connect_db() as db:
                db.execute(
                    "INSERT INTO upgrader_admin_logs(actor_id,action,details) VALUES(?,?,?)",
                    (actor, action, f"{source}->{target}:{int(won)}:{chance:.8f}"),
                )
            return web.json_response({
                "ok":True,"won":won,"chance":chance,
                "source":UPGRADER_GIFTS[source][1],
                "target":UPGRADER_GIFTS[target][1],
                "message":"ТЕСТОВАЯ ПОБЕДА" if won else "ТЕСТОВЫЙ ПРОИГРЫШ",
            })
        if action=="set_nickname":
            target=int(body.get("userId") or 0); nickname=str(body.get("nickname") or "").strip()
            if target<=0 or not 2<=len(nickname)<=32 or any(ord(ch)<32 for ch in nickname): raise ValueError
            with connect_db() as db:
                db.execute("""INSERT INTO upgrader_profiles(user_id,nickname,updated_by) VALUES(?,?,?)
                    ON CONFLICT(user_id) DO UPDATE SET nickname=excluded.nickname,updated_by=excluded.updated_by,updated_at=CURRENT_TIMESTAMP""",(target,nickname,actor))
                db.execute("INSERT INTO upgrader_admin_logs(actor_id,action,target_id,details) VALUES(?,?,?,?)",(actor,action,target,nickname))
            return web.json_response({"ok":True})
        if action=="create_promo":
            code=str(body.get("code") or "").strip().upper()
            minimum=int(body.get("minAmount") or body.get("amount") or 0)
            maximum=int(body.get("maxAmount") or minimum)
            limit=int(body.get("maxUses") or 0)
            nft_chance=float(body.get("nftChance", 1.0))
            if not re.fullmatch(r"[A-Z0-9_-]{3,24}",code) or not 1<=minimum<=10000000 or not minimum<=maximum<=10000000 or not 1<=limit<=1000000 or not 0<=nft_chance<=100: raise ValueError
            with connect_db() as db:
                db.execute("INSERT INTO upgrader_promos(code,amount,min_amount,max_amount,nft_chance,max_uses,created_by) VALUES(?,?,?,?,?,?,?)",(code,minimum,minimum,maximum,nft_chance,limit,actor))
                db.execute("INSERT INTO upgrader_admin_logs(actor_id,action,details) VALUES(?,?,?)",(actor,action,f"{code}:{minimum}-{maximum}:{limit}:nft={nft_chance}"))
            return web.json_response({"ok":True,"code":code})
        if action=="set_price":
            key=str(body.get("key") or ""); price=int(body.get("priceStars") or 0)
            if key.startswith("tg_") or key not in UPGRADER_GIFTS or not 1<=price<=100000000: raise ValueError
            old_item=UPGRADER_GIFTS[key]
            UPGRADER_GIFTS[key]=(old_item[0],old_item[1],price,old_item[3])
            cached_catalog=_UPGRADER_MARKET_CACHE.get("data")
            if cached_catalog:
                for catalog_item in cached_catalog.get("gifts",[]):
                    if catalog_item.get("key")==key:
                        catalog_item["valueStars"]=price
                        if catalog_item.get("type")=="regular": catalog_item["priceStars"]=price
            with connect_db() as db:
                db.execute("""INSERT INTO upgrader_price_overrides(gift_key,price_stars,updated_by) VALUES(?,?,?)
                    ON CONFLICT(gift_key) DO UPDATE SET price_stars=excluded.price_stars,updated_by=excluded.updated_by,updated_at=CURRENT_TIMESTAMP""",(key,price,actor))
                db.execute("INSERT INTO upgrader_admin_logs(actor_id,action,details) VALUES(?,?,?)",(actor,action,f"{key}:{price}"))
            return web.json_response({"ok":True})
        if action in ("add_admin","remove_admin"):
            if not is_owner(actor): return web.json_response({"error":"Назначать администраторов может только владелец."},status=403)
            target=int(body.get("userId") or 0)
            if target<=0 or target==OWNER_ID: raise ValueError
            with connect_db() as db:
                if action=="add_admin": db.execute("INSERT OR IGNORE INTO upgrader_admins(user_id,granted_by) VALUES(?,?)",(target,actor))
                else: db.execute("DELETE FROM upgrader_admins WHERE user_id=? AND user_id<>?",(target,OWNER_ID))
                db.execute("INSERT INTO upgrader_admin_logs(actor_id,action,target_id) VALUES(?,?,?)",(actor,action,target))
            return web.json_response({"ok":True})
        raise ValueError
    except sqlite3.IntegrityError:
        return web.json_response({"error":"Такой промокод уже существует."},status=409)
    except (ValueError,TypeError,json.JSONDecodeError):
        return web.json_response({"error":"Проверь ID, сумму, никнейм или промокод."},status=400)


# Owner-only chat commands for the upgrader. These are intentionally separate
# from the regular bot admin commands and do not expose an in-app admin panel.
def _upgrader_command_owner(message):
    actor = message.from_user
    return bool(actor and is_upgrader_admin(actor.id))


def _upgrader_command_denied():
    return "⛔ Эта команда доступна только владельцу апгрейдера."


@router.message(Command("upadmin"))
async def upgrader_admin_help_command(message: Message):
    if not _upgrader_command_owner(message):
        await message.answer(_upgrader_command_denied())
        return
    await message.answer(
        "<b>🛠 Команды управления апгрейдером</b>\n\n"
        "/upstars ID|@username сумма — выдать игровые звёзды\n"
        "/upgift ID|@username ключ [количество] — выдать подарок\n"
        "/upgifts — список ключей подарков\n"
        "/uppromo КОД минимум максимум лимит [шанс_NFT%] — создать промокод\n"
        "/upclaims — список заявок на выдачу NFT\n"
        "/upclaim_done ID — отметить NFT выданной\n"
        "/upclaim_reject ID — отклонить заявку и вернуть NFT\n"
        "/uppromos — список промокодов и активаций\n"
        "/upprice ключ цена — изменить цену NFT (цены обычных подарков берутся из Telegram)\n"
        "/upadmin — показать эту справку",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("upstars"))
async def upgrader_grant_stars_command(message: Message):
    if not _upgrader_command_owner(message):
        await message.answer(_upgrader_command_denied())
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("Формат: /upstars @username 1000 или /upstars 123456789 1000")
        return
    try:
        target, username = resolve_upgrader_admin_target(parts[1])
        amount = int(parts[2])
        if not 1 <= amount <= 10000000:
            raise ValueError
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO upgrader_wallets(user_id,balance) VALUES(?,0)", (target,))
            db.execute("UPDATE upgrader_wallets SET balance=balance+?,updated_at=? WHERE user_id=?", (amount, utc_timestamp_string(), target))
            balance = int(db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?", (target,)).fetchone()[0])
            db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)", (target, amount, f"upgrader_admin:{message.from_user.id}", balance, utc_timestamp_string()))
            db.execute("INSERT INTO upgrader_admin_logs(actor_id,action,target_id,details) VALUES(?,?,?,?)", (message.from_user.id, "grant_stars_command", target, str(amount)))
        who = "@" + username if username else str(target)
        await message.answer(f"✅ Выдано <b>{amount:,} ⭐</b> пользователю <code>{who}</code>.\nБаланс апгрейдера: <b>{balance:,} ⭐</b>", parse_mode=ParseMode.HTML)
    except (ValueError, TypeError):
        await message.answer("Не удалось найти пользователя или сумму. Username должен быть известен боту; можно указать Telegram ID.")


@router.message(Command("upgift"))
async def upgrader_grant_gift_command(message: Message):
    if not _upgrader_command_owner(message):
        await message.answer(_upgrader_command_denied())
        return
    parts = (message.text or "").split()
    if len(parts) not in (3, 4):
        await message.answer("Формат: /upgift @username diamond 1")
        return
    try:
        target, username = resolve_upgrader_admin_target(parts[1])
        key = parts[2].strip()
        quantity = int(parts[3]) if len(parts) == 4 else 1
        if key not in UPGRADER_GIFTS or is_upgrader_nft(key) or key == "nft" or not 1 <= quantity <= 100:
            raise ValueError
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO upgrader_inventory(user_id,gift_key,quantity) VALUES(?,?,?) ON CONFLICT(user_id,gift_key) DO UPDATE SET quantity=quantity+excluded.quantity", (target, key, quantity))
            db.execute("INSERT INTO upgrader_admin_logs(actor_id,action,target_id,details) VALUES(?,?,?,?)", (message.from_user.id, "grant_gift_command", target, f"{key}:{quantity}"))
        who = "@" + username if username else str(target)
        await message.answer(f"✅ Выдано <b>{quantity} × {UPGRADER_GIFTS[key][1]}</b> пользователю <code>{who}</code>.", parse_mode=ParseMode.HTML)
    except (ValueError, TypeError):
        await message.answer("Проверь пользователя, ключ подарка и количество. Список ключей: /upgifts")


@router.message(Command("upgifts"))
async def upgrader_gifts_list_command(message: Message):
    if not _upgrader_command_owner(message):
        await message.answer(_upgrader_command_denied())
        return
    rows = [(key, data[1], int(data[2])) for key, data in UPGRADER_GIFTS.items() if not is_upgrader_nft(key) and key != "nft"]
    rows.sort(key=lambda item: item[0])
    body = "\n".join(f"<code>{key}</code> — {escape(name)} · {price:,} ⭐" for key, name, price in rows)
    await message.answer("<b>🎁 Подарки для /upgift</b>\n" + (body or "Список пока пуст."), parse_mode=ParseMode.HTML)


@router.message(Command("upclaims"))
async def upgrader_claims_list_command(message: Message):
    if not _upgrader_command_owner(message):
        await message.answer(_upgrader_command_denied())
        return
    with connect_db() as db:
        rows = db.execute(
            "SELECT id,user_id,gift_key,quantity,created_at FROM upgrader_claims "
            "WHERE status='pending' ORDER BY id ASC LIMIT 50"
        ).fetchall()
    if not rows:
        await message.answer("📭 Ожидающих заявок на выдачу NFT нет.")
        return
    lines = []
    for claim_id, user_id, key, quantity, created_at in rows:
        name = UPGRADER_GIFTS.get(key, ("🎁", key, 0, 0))[1]
        lines.append(
            f"№<code>{claim_id}</code> · <code>{user_id}</code> · "
            f"{escape(name)} ×{int(quantity)} · {escape(str(created_at))}\n"
            f"Выдать: <code>/upclaim_done {claim_id}</code> · "
            f"Отклонить: <code>/upclaim_reject {claim_id}</code>"
        )
    await message.answer("<b>📦 Заявки на выдачу NFT</b>\n\n" + "\n\n".join(lines), parse_mode=ParseMode.HTML)


@router.message(Command("upclaim_done"))
async def upgrader_claim_done_command(message: Message):
    if not _upgrader_command_owner(message):
        await message.answer(_upgrader_command_denied())
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: /upclaim_done ID")
        return
    claim_id = int(parts[1])
    with connect_db() as db:
        cur = db.execute(
            "UPDATE upgrader_claims SET status='completed' WHERE id=? AND status='pending'",
            (claim_id,),
        )
    if cur.rowcount:
        await message.answer(f"✅ Заявка №{claim_id} отмечена как выданная.")
    else:
        await message.answer("Заявка не найдена или уже обработана.")


@router.message(Command("upclaim_reject"))
async def upgrader_claim_reject_command(message: Message):
    if not _upgrader_command_owner(message):
        await message.answer(_upgrader_command_denied())
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Формат: /upclaim_reject ID")
        return
    claim_id = int(parts[1])
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT user_id,gift_key,quantity FROM upgrader_claims WHERE id=? AND status='pending'",
            (claim_id,),
        ).fetchone()
        if not row:
            db.rollback()
            await message.answer("Заявка не найдена или уже обработана.")
            return
        user_id, key, quantity = int(row[0]), str(row[1]), int(row[2])
        db.execute(
            "INSERT INTO upgrader_inventory(user_id,gift_key,quantity) VALUES(?,?,?) "
            "ON CONFLICT(user_id,gift_key) DO UPDATE SET quantity=quantity+excluded.quantity",
            (user_id, key, quantity),
        )
        db.execute("UPDATE upgrader_claims SET status='rejected' WHERE id=? AND status='pending'", (claim_id,))
    await message.answer(f"↩️ Заявка №{claim_id} отклонена. {escape(UPGRADER_GIFTS.get(key, ('🎁', key, 0, 0))[1])} возвращён в инвентарь игрока.")


@router.message(Command("uppromo"))
async def upgrader_create_promo_command(message: Message):
    if not _upgrader_command_owner(message):
        await message.answer(_upgrader_command_denied())
        return
    parts = (message.text or "").split()
    if len(parts) not in (4, 5, 6):
        await message.answer("Формат: /uppromo CODE 5 10 10 [1] — случайно 5–10 ⭐, 10 активаций, шанс NFT 1%.")
        return
    code = parts[1].strip().upper()
    try:
        if len(parts) == 4:
            minimum = maximum = int(parts[2])
            limit = int(parts[3])
            nft_chance = 0.0
        else:
            minimum, maximum, limit = int(parts[2]), int(parts[3]), int(parts[4])
            nft_chance = float(parts[5]) if len(parts) == 6 else 1.0
        if not re.fullmatch(r"[A-Z0-9_-]{3,24}", code) or not 1 <= minimum <= maximum <= 10000000 or not 1 <= limit <= 1000000 or not 0 <= nft_chance <= 100:
            raise ValueError
        with connect_db() as db:
            db.execute("INSERT INTO upgrader_promos(code,amount,min_amount,max_amount,nft_chance,max_uses,created_by) VALUES(?,?,?,?,?,?,?)",
                       (code, minimum, minimum, maximum, nft_chance, limit, message.from_user.id))
            db.execute("INSERT INTO upgrader_admin_logs(actor_id,action,details) VALUES(?,?,?)",
                       (message.from_user.id, "create_promo_command", f"{code}:{minimum}-{maximum}:{limit}:nft={nft_chance}"))
        await message.answer(
            f"✅ Промокод <code>{code}</code> создан. Награда: <b>{minimum:,}–{maximum:,} ⭐</b> "
            f"или NFT с шансом <b>{nft_chance:g}%</b>. Лимит: <b>{limit}</b> активаций.",
            parse_mode=ParseMode.HTML,
        )
    except sqlite3.IntegrityError:
        await message.answer("Такой промокод уже существует.")
    except (ValueError, TypeError):
        await message.answer("Проверь формат. Пример: /uppromo WELCOME 5 10 10 1")


@router.message(Command("uppromos"))
async def upgrader_list_promos_command(message: Message):
    if not _upgrader_command_owner(message):
        await message.answer(_upgrader_command_denied())
        return
    with connect_db() as db:
        rows = db.execute("SELECT code,min_amount,max_amount,nft_chance,max_uses,uses,active FROM upgrader_promos ORDER BY created_at DESC LIMIT 50").fetchall()
    if not rows:
        await message.answer("Промокодов пока нет.")
        return
    text_rows = [f"<code>{escape(row[0])}</code> — {int(row[1]):,}–{int(row[2]):,} ⭐ · NFT {float(row[3]):g}% · {int(row[5])}/{int(row[4])} активаций · {'включён' if row[6] else 'выключен'}" for row in rows]
    await message.answer("<b>🎟 Промокоды апгрейдера</b>\n" + "\n".join(text_rows), parse_mode=ParseMode.HTML)


@router.message(Command("upprice"))
async def upgrader_set_price_command(message: Message):
    if not _upgrader_command_owner(message):
        await message.answer(_upgrader_command_denied())
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("Формат: /upprice diamond 150")
        return
    key = parts[1].strip()
    try:
        price = int(parts[2])
        if key.startswith("tg_") or key not in UPGRADER_GIFTS or not 1 <= price <= 100000000:
            raise ValueError
        old = UPGRADER_GIFTS[key]
        UPGRADER_GIFTS[key] = (old[0], old[1], price, old[3])
        cached = _UPGRADER_MARKET_CACHE.get("data")
        if cached:
            for item in cached.get("gifts", []):
                if item.get("key") == key:
                    item["valueStars"] = price
                    if item.get("type") == "regular":
                        item["priceStars"] = price
        with connect_db() as db:
            db.execute("INSERT INTO upgrader_price_overrides(gift_key,price_stars,updated_by) VALUES(?,?,?) ON CONFLICT(gift_key) DO UPDATE SET price_stars=excluded.price_stars,updated_by=excluded.updated_by,updated_at=CURRENT_TIMESTAMP", (key, price, message.from_user.id))
            db.execute("INSERT INTO upgrader_admin_logs(actor_id,action,details) VALUES(?,?,?)", (message.from_user.id, "set_price_command", f"{key}:{price}"))
        await message.answer(f"✅ Цена <code>{key}</code> изменена на <b>{price:,} ⭐</b>.", parse_mode=ParseMode.HTML)
    except (ValueError, TypeError):
        await message.answer("Проверь ключ и цену. Список ключей: /upgifts")


async def upgrader_topup_invoice_api(request):
    user = verify_webapp_init_data(request.headers.get("X-Telegram-Init-Data", ""))
    if not user:
        return web.json_response({"error":"Открой мини-приложение через Telegram-бота."}, status=401)
    try:
        body = await request.json()
        amount = int(body.get("amount") or 0)
        if not 10 <= amount <= 10000:
            raise ValueError
    except (ValueError, TypeError, json.JSONDecodeError):
        return web.json_response({"error":"Сумма пополнения должна быть от 10 до 10 000 ⭐."}, status=400)
    uid = int(user["id"])
    payload = f"upgrader-stars:{uid}:{uuid.uuid4().hex}"
    try:
        invoice_url = await bot.create_invoice_link(
            title=f"Пополнение баланса на {amount} ⭐",
            description=f"Пополнение внутреннего баланса Gift Chance Upgrader на {amount} ⭐.",
            payload=payload,
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice(label=f"{amount} Telegram Stars", amount=amount)],
        )
        with connect_db() as db:
            db.execute(
                "INSERT INTO upgrader_star_payments(payload,user_id,amount,status) VALUES(?,?,?,'pending')",
                (payload, uid, amount),
            )
        return web.json_response({"ok":True,"invoiceUrl":invoice_url,"amount":amount})
    except Exception:
        logger.exception("Не удалось создать счёт Telegram Stars для upgrader user %s", uid)
        return web.json_response({"error":"Telegram не смог создать счёт. Попробуй немного позже."}, status=502)


@router.pre_checkout_query()
async def upgrader_pre_checkout(query: PreCheckoutQuery):
    with connect_db() as db:
        payment = db.execute(
            "SELECT user_id,amount,status FROM upgrader_star_payments WHERE payload=?",
            (query.invoice_payload,),
        ).fetchone()
    valid = bool(
        payment
        and int(payment[0]) == query.from_user.id
        and int(payment[1]) == int(query.total_amount)
        and query.currency == "XTR"
        and payment[2] == "pending"
    )
    if valid:
        await query.answer(ok=True)
    else:
        await query.answer(ok=False, error_message="Счёт недействителен или уже использован. Создай новый счёт.")


@router.message(F.successful_payment)
async def upgrader_successful_payment(message: Message):
    payment = message.successful_payment
    user = message.from_user
    if not payment or not user or payment.currency != "XTR":
        return
    amount = int(payment.total_amount)
    payload = str(payment.invoice_payload or "")
    charge_id = str(payment.telegram_payment_charge_id or "")
    credited = False
    balance = 0
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT user_id,amount,status FROM upgrader_star_payments WHERE payload=?",
            (payload,),
        ).fetchone()
        if not row or int(row[0]) != user.id or int(row[1]) != amount or row[2] == "paid":
            db.rollback()
            return
        try:
            db.execute(
                "UPDATE upgrader_star_payments SET status='paid',telegram_charge_id=?,paid_at=? WHERE payload=? AND status='pending'",
                (charge_id, utc_timestamp_string(), payload),
            )
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                db.rollback()
                return
            db.execute("INSERT OR IGNORE INTO upgrader_wallets(user_id,balance) VALUES(?,0)", (user.id,))
            db.execute(
                "UPDATE upgrader_wallets SET balance=balance+?,updated_at=? WHERE user_id=?",
                (amount, utc_timestamp_string(), user.id),
            )
            balance = int(db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?", (user.id,)).fetchone()[0])
            db.execute(
                "INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)",
                (user.id, amount, "telegram_stars_payment:" + charge_id, balance, utc_timestamp_string()),
            )
            credited = True
        except sqlite3.IntegrityError:
            db.rollback()
            logger.warning("Повторная обработка Telegram Stars payment charge %s", charge_id)
            return
    if credited:
        await message.answer(
            f"✅ Оплата получена! На баланс апгрейдера начислено <b>{amount:,} ⭐</b>.\n"
            f"Текущий баланс: <b>{balance:,} ⭐</b>.",
            parse_mode=ParseMode.HTML,
        )
        if OWNER_ID and OWNER_ID != user.id:
            try:
                await bot.send_message(
                    OWNER_ID,
                    f"💳 <b>Новое пополнение Gift Chance</b>\n"
                    f"Игрок: <code>{user.id}</code>\n"
                    f"Оплата: <b>{amount:,} Telegram Stars</b>\n"
                    f"Внутренний баланс начислен: <b>{amount:,} ⭐</b>.",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                logger.warning("Не удалось отправить владельцу уведомление о пополнении")

async def upgrader_promo_redeem_api(request):
    user=verify_webapp_init_data(request.headers.get("X-Telegram-Init-Data",""))
    if not user: return web.json_response({"error":"Открой мини-приложение через Telegram-бота."},status=401)
    uid=int(user["id"])
    try:
        body=await request.json(); code=str(body.get("code") or "").strip().upper()
        if not re.fullmatch(r"[A-Z0-9_-]{3,24}",code): raise ValueError
    except (ValueError,TypeError,json.JSONDecodeError):
        return web.json_response({"error":"Укажи корректный промокод."},status=400)
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        promo=db.execute("SELECT min_amount,max_amount,nft_chance,max_uses,uses,active FROM upgrader_promos WHERE code=?",(code,)).fetchone()
        if not promo or not promo[5] or promo[4]>=promo[3]:
            db.rollback(); return web.json_response({"error":"Промокод не найден или лимит активаций исчерпан."},status=404)
        try: db.execute("INSERT INTO upgrader_promo_uses(code,user_id) VALUES(?,?)",(code,uid))
        except sqlite3.IntegrityError:
            db.rollback(); return web.json_response({"error":"Ты уже активировал этот промокод."},status=409)
        db.execute("UPDATE upgrader_promos SET uses=uses+1 WHERE code=?",(code,))
        nft_items=[(key,value) for key,value in UPGRADER_GIFTS.items() if is_upgrader_nft(key) and int(value[2] or 0)>0]
        rng=random.SystemRandom()
        if nft_items and rng.random() < max(0.0,min(100.0,float(promo[2])))/100.0:
            key,value=rng.choice(nft_items)
            db.execute("INSERT INTO upgrader_inventory(user_id,gift_key,quantity) VALUES(?,?,1) ON CONFLICT(user_id,gift_key) DO UPDATE SET quantity=quantity+1",(uid,key))
            balance_row=db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?",(uid,)).fetchone()
            balance=int(balance_row[0]) if balance_row else 0
            prize={"type":"nft","giftName":value[1],"key":key,"amount":0,"balance":balance}
        else:
            amount=rng.randint(int(promo[0]),int(promo[1]))
            db.execute("INSERT OR IGNORE INTO upgrader_wallets(user_id,balance) VALUES(?,0)",(uid,))
            db.execute("UPDATE upgrader_wallets SET balance=balance+?,updated_at=? WHERE user_id=?",(amount,utc_timestamp_string(),uid))
            balance=int(db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?",(uid,)).fetchone()[0])
            db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)",(uid,amount,"promo:"+code,balance,utc_timestamp_string()))
            prize={"type":"stars","amount":amount,"balance":balance}
    return web.json_response({"ok":True,**prize})

@router.message(Command("addstars", "upgrader_addstars"))
async def add_upgrader_stars_command(message: Message):
    actor = message.from_user
    if not actor or not is_upgrader_admin(actor.id):
        await message.answer("⛔ Команда доступна только владельцу апгрейдера.")
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer("Формат: /addstars @username 1000 или /addstars 123456789 1000")
        return
    target, raw_amount = parts[1], parts[2]
    try:
        amount = int(raw_amount)
        if amount <= 0 or amount > 10000000:
            raise ValueError
    except ValueError:
        await message.answer("Укажи целое число от 1 до 10 000 000.")
        return
    with connect_db() as db:
        if target.startswith("@"):
            username = target[1:].strip().lstrip("@").lower()
            if not username:
                await message.answer("Укажи username или Telegram ID.")
                return
            rows = db.execute("SELECT user_id, username FROM users WHERE lower(username)=?", (username,)).fetchall()
            if len(rows) != 1:
                await message.answer("Пользователь не найден или username неоднозначен. Попроси его написать боту /start либо используй Telegram ID.")
                return
            target_id, saved_username = int(rows[0][0]), rows[0][1]
        else:
            try:
                target_id = int(target)
                if target_id <= 0:
                    raise ValueError
            except ValueError:
                await message.answer("Укажи корректный @username или числовой Telegram ID.")
                return
            saved_username = None
        db.execute("INSERT OR IGNORE INTO upgrader_wallets(user_id,balance) VALUES(?,0)", (target_id,))
        db.execute("UPDATE upgrader_wallets SET balance=balance+?, updated_at=CURRENT_TIMESTAMP WHERE user_id=?", (amount, target_id))
        new_balance = int(db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?", (target_id,)).fetchone()[0])
        db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)",
                   (target_id, amount, f"admin_grant:{actor.id}", new_balance, utc_timestamp_string()))
    log_action(f"Выдано {amount} тестовых звёзд апгрейдера", actor_id=actor.id, target_id=target_id)
    who = f"@{escape(saved_username)}" if saved_username else str(target_id)
    await message.answer(f"✅ Выдано <b>{amount:,}</b> ⭐ пользователю {who}.\\nБаланс апгрейдера: <b>{new_balance:,}</b> ⭐", parse_mode=ParseMode.HTML)


async def upgrader_api(request):
    user = verify_webapp_init_data(request.headers.get("X-Telegram-Init-Data", ""))
    if not user:
        return web.json_response({"error":"Открой мини-приложение через Telegram-бота."}, status=401)
    uid = int(user["id"])
    if request.path.endswith("/withdraw/create"):
        try:
            body = await request.json()
            amount = int(body.get("amount") or 0)
        except (ValueError, TypeError):
            return web.json_response({"error":"Укажи корректную сумму вывода."}, status=400)
        fee = 25
        if amount < 1 or amount > 10000000:
            return web.json_response({"error":"Сумма вывода должна быть больше нуля."}, status=400)
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?", (uid,)).fetchone()
            balance = int(row[0]) if row else 0
            total = amount + fee
            if balance < total:
                db.rollback()
                return web.json_response({"error":f"Недостаточно звёзд. Нужно {format_stars(total)} ⭐: сумма вывода + комиссия 25 ⭐. Баланс: {format_stars(balance)} ⭐."}, status=400)
            new_balance = balance - total
            now = utc_timestamp_string()
            db.execute("UPDATE upgrader_wallets SET balance=?,updated_at=? WHERE user_id=?", (new_balance,now,uid))
            db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)",
                       (uid,-total,"withdrawal_hold",new_balance,now))
            cur = db.execute("INSERT INTO upgrader_withdrawals(user_id,amount,fee,status,created_at) VALUES(?,?,?,'pending',?)",
                             (uid,amount,fee,now))
            withdrawal_id = cur.lastrowid
            db.commit()
        return web.json_response({"ok":True,"id":withdrawal_id,"amount":amount,"fee":fee,"starBalance":new_balance})
    if request.path.endswith("/withdraw/cancel"):
        try:
            body = await request.json()
            withdrawal_id = int(body.get("id") or 0)
        except (ValueError, TypeError):
            return web.json_response({"error":"Некорректная заявка."}, status=400)
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT amount,fee,status FROM upgrader_withdrawals WHERE id=? AND user_id=?", (withdrawal_id,uid)).fetchone()
            if not row or row[2] != "pending":
                db.rollback()
                return web.json_response({"error":"Эту заявку уже нельзя отменить."}, status=400)
            refund = int(row[0]) + int(row[1])
            wallet = db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?", (uid,)).fetchone()
            new_balance = (int(wallet[0]) if wallet else 0) + refund
            db.execute("INSERT INTO upgrader_wallets(user_id,balance,updated_at) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET balance=excluded.balance,updated_at=excluded.updated_at",
                       (uid,new_balance,utc_timestamp_string()))
            db.execute("UPDATE upgrader_withdrawals SET status='cancelled',reviewed_at=?,review_note='Отменено пользователем' WHERE id=?",
                       (utc_timestamp_string(),withdrawal_id))
            db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)",
                       (uid,refund,"withdrawal_refund",new_balance,utc_timestamp_string()))
            db.commit()
        return web.json_response({"ok":True,"refunded":refund,"starBalance":new_balance})
    if request.path.endswith("/state"):
        with connect_db() as db:
            inv = db.execute("SELECT gift_key,quantity FROM upgrader_inventory WHERE user_id=? AND quantity>0", (uid,)).fetchall()
            attempts = db.execute("SELECT source_key,target_key,chance,won,created_at FROM upgrader_attempts WHERE user_id=? ORDER BY id DESC LIMIT 20", (uid,)).fetchall()
            claims = db.execute("SELECT id,gift_key,quantity,status,created_at FROM upgrader_claims WHERE user_id=? ORDER BY id DESC LIMIT 10", (uid,)).fetchall()
            withdrawals = db.execute("SELECT id,amount,fee,status,gift_name,gift_value,created_at FROM upgrader_withdrawals WHERE user_id=? ORDER BY id DESC LIMIT 10", (uid,)).fetchall()
            free_case_row = db.execute("SELECT opened_at FROM upgrader_free_cases WHERE user_id=?", (uid,)).fetchone()
            moderator_case_row = db.execute("SELECT opened_at FROM upgrader_moderator_cases WHERE user_id=?", (uid,)).fetchone()
            wallet = db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?", (uid,)).fetchone()
            star_attempts = db.execute("SELECT stake,target_key,chance,won,created_at FROM upgrader_star_attempts WHERE user_id=? ORDER BY id DESC LIMIT 20", (uid,)).fetchall()
            gift_totals = db.execute("SELECT source_key,COUNT(*) AS rounds,SUM(won) AS wins FROM upgrader_attempts WHERE user_id=? GROUP BY source_key", (uid,)).fetchall()
            gift_rounds = db.execute("SELECT COUNT(*),COALESCE(SUM(won),0) FROM upgrader_attempts WHERE user_id=?", (uid,)).fetchone()
            star_totals = db.execute("SELECT COUNT(*),COALESCE(SUM(won),0),COALESCE(SUM(stake),0) FROM upgrader_star_attempts WHERE user_id=?", (uid,)).fetchone()
            best_gift = db.execute("SELECT target_key FROM upgrader_attempts WHERE user_id=? AND won=1", (uid,)).fetchall()
            best_star = db.execute("SELECT target_key FROM upgrader_star_attempts WHERE user_id=? AND won=1", (uid,)).fetchall()
        balance = int(wallet[0]) if wallet else 0
        gift_turnover = sum(int(row[1]) * int(UPGRADER_GIFTS.get(row[0], ("🎁", "", 0, 0))[2]) for row in gift_totals)
        rounds = int(gift_rounds[0] or 0) + int(star_totals[0] or 0)
        wins = int(gift_rounds[1] or 0) + int(star_totals[1] or 0)
        turnover = gift_turnover + int(star_totals[2] or 0)
        won_values = []
        for (target_key,) in best_gift:
            if target_key in UPGRADER_GIFTS:
                won_values.append(int(UPGRADER_GIFTS[target_key][2]))
        for (target_key,) in best_star:
            if str(target_key).startswith("stars_") and str(target_key).split("_", 1)[1].isdigit():
                won_values.append(int(str(target_key).split("_", 1)[1]))
            elif target_key in UPGRADER_GIFTS:
                won_values.append(int(UPGRADER_GIFTS[target_key][2]))
        favorite_game = "Апгрейд за ⭐" if int(star_totals[0] or 0) > int(gift_rounds[0] or 0) else ("Апгрейд за подарки" if int(gift_rounds[0] or 0) else "Пока нет данных")
        stats = {
            "rounds": rounds,
            "wins": wins,
            "winRate": round((wins / rounds) * 100, 1) if rounds else 0,
            "turnover": turnover,
            "biggestWin": max(won_values, default=0),
            "favoriteGame": favorite_game,
        }
        inventory = [{"key":k,"quantity":q,"emoji":UPGRADER_GIFTS.get(k,("🎁",k,0,0))[0],"name":UPGRADER_GIFTS.get(k,("🎁",k,0,0))[1],"value":UPGRADER_GIFTS.get(k,("🎁",k,0,0))[2]} for k,q in inv]
        history = [{"source":a,"target":b,"chance":c,"won":bool(w),"date":d,"type":"gift"} for a,b,c,w,d in attempts]
        history.extend([{"source":f"Ставка {format_stars(stake)} ⭐","target":(f"Звёзды · {format_stars(int(key.split('_',1)[1]))} ⭐" if str(key).startswith("stars_") and str(key).split("_",1)[1].isdigit() else UPGRADER_GIFTS.get(key,("🎁",key,0,0))[1]),"chance":chance,"won":bool(won),"date":created,"type":"stars"} for stake,key,chance,won,created in star_attempts])
        history.sort(key=lambda x: x.get("date") or "", reverse=True)
        history = history[:20]
        claim_list = [{"id":i,"key":k,"quantity":q,"status":s,"date":d} for i,k,q,s,d in claims]
        # Keep only metadata needed by this user's inventory and recent history.
        # The full live NFT catalogue is served separately by /api/upgrader/catalog.
        needed_gift_keys = {str(row[0]) for row in inv}
        for source_key, target_key, *_rest in attempts:
            needed_gift_keys.add(str(source_key))
            needed_gift_keys.add(str(target_key))
        for _claim_id, gift_key, *_rest in claims:
            needed_gift_keys.add(str(gift_key))
        gifts = [
            {"key": key, "emoji": UPGRADER_GIFTS[key][0], "name": UPGRADER_GIFTS[key][1],
             "value": UPGRADER_GIFTS[key][2], "baseChance": UPGRADER_GIFTS[key][3],
             "isNft": key.startswith("nft_") or key == "nft"}
            for key in needed_gift_keys if key in UPGRADER_GIFTS
        ]
        with connect_db() as db:
            custom = db.execute("SELECT nickname FROM upgrader_profiles WHERE user_id=?", (uid,)).fetchone()
        display_name = custom[0] if custom else user.get("first_name","Игрок")
        logger.info(
            "Upgrader state: user_id=%s username=%s db=%s star_balance=%s",
            uid, user.get("username", ""), DB_NAME, balance,
        )
        return web.json_response(
            {"user":{"id":uid,"name":display_name,"username":user.get("username","")},"inventory":inventory,"history":history,"claims":claim_list,"gifts":gifts,"stats":stats,"enabled":upgrader_setting("enabled","1")=="1","lossesOnly":upgrader_setting("losses_only","0")=="1","starBalance":balance,"freeCaseAvailableAt":(float(free_case_row[0])+86400 if free_case_row else 0),"isModerator":is_moderator(uid),"isUpgraderAdmin":is_upgrader_admin(uid),"withdrawals":[{"id":w[0],"amount":w[1],"fee":w[2],"status":w[3],"giftName":w[4],"giftValue":w[5],"createdAt":w[6]} for w in withdrawals],"moderatorCaseAvailableAt":(float(moderator_case_row[0])+86400 if moderator_case_row else 0),"market":[{"key":k,"emoji":v[0],"name":v[1],"value":v[2]} for k,v in UPGRADER_GIFTS.items() if k != "nft" and not k.startswith("nft_")]},
            headers={"Cache-Control":"no-store, no-cache, must-revalidate, max-age=0","Pragma":"no-cache","Expires":"0"},
        )
    if request.path.endswith("/mod-case/open"):
        if not is_moderator(uid):
            return web.json_response({"error":"Кейс доступен только модераторам и администраторам."}, status=403)
        _UPGRADER_MARKET_CACHE["at"] = 0
        await upgrader_catalog_api(request)
        regular = [(key, value) for key, value in UPGRADER_GIFTS.items()
                   if key.startswith("tg_") and int(value[2] or 0) > 0]
        nft = [(key, value) for key, value in UPGRADER_GIFTS.items()
               if is_upgrader_nft(key) and int(value[2] or 0) > 0]
        gifts_data = (_UPGRADER_MARKET_CACHE.get("data") or {}).get("gifts", [])
        rng = random.SystemRandom()
        roll = rng.random()
        if roll < 0.0001 and nft:
            key, value = rng.choice(nft)
            prize = {"type":"nft","key":key,"name":value[1],"emoji":value[0],
                     "image":next((g.get("image") for g in gifts_data if g.get("key")==key), ""),
                     "value":int(value[2])}
        elif roll < 0.01 and regular:
            key, value = rng.choice(regular)
            prize = {"type":"gift","key":key,"name":value[1],"emoji":value[0],
                     "image":next((g.get("image") for g in gifts_data if g.get("key")==key), ""),
                     "value":int(value[2])}
        else:
            amount = rng.choices([5,6,7,8,9,14,19,24],
                                 weights=[35,25,18,10,7,3,1.5,0.5], k=1)[0]
            prize = {"type":"stars","name":f"{amount} ⭐","emoji":"⭐",
                     "amount":int(amount),"value":int(amount)}
        now = time.time()
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT opened_at FROM upgrader_moderator_cases WHERE user_id=?", (uid,)).fetchone()
            if row and now - float(row[0]) < 86400:
                remaining = max(1, int(86400 - (now - float(row[0]))))
                db.rollback()
                return web.json_response({"error":"Кейс модерации уже открыт. Следующий будет доступен через "
                    + str(remaining//3600) + " ч " + str((remaining%3600)//60) + " мин.",
                    "remainingSeconds":remaining}, status=429)
            db.execute("INSERT INTO upgrader_moderator_cases(user_id,opened_at) VALUES(?,?) "
                       "ON CONFLICT(user_id) DO UPDATE SET opened_at=excluded.opened_at", (uid, now))
            if prize["type"] == "stars":
                db.execute("INSERT OR IGNORE INTO upgrader_wallets(user_id,balance) VALUES(?,0)", (uid,))
                db.execute("UPDATE upgrader_wallets SET balance=balance+?,updated_at=? WHERE user_id=?",
                           (int(prize["amount"]), utc_timestamp_string(), uid))
                balance = int(db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?", (uid,)).fetchone()[0])
                db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)",
                           (uid,int(prize["amount"]),"moderator_case_reward",balance,utc_timestamp_string()))
            else:
                db.execute("INSERT INTO upgrader_inventory(user_id,gift_key,quantity) VALUES(?,?,1) "
                           "ON CONFLICT(user_id,gift_key) DO UPDATE SET quantity=quantity+1", (uid,prize["key"]))
        return web.json_response({"ok":True,"prize":prize,"nextAvailableAt":now+86400})
    if request.path.endswith("/case/open"):
        # Refresh the local registry: cached catalog JSON alone does not populate this worker's gift dictionary.
        _UPGRADER_MARKET_CACHE["at"] = 0
        await upgrader_catalog_api(request)
        regular = [(key, value) for key, value in UPGRADER_GIFTS.items()
                   if key.startswith("tg_") and int(value[2] or 0) > 0]
        nft = [(key, value) for key, value in UPGRADER_GIFTS.items()
               if is_upgrader_nft(key) and int(value[2] or 0) > 0]
        cheapest_nft = min(nft, key=lambda pair: int(pair[1][2])) if nft else None
        roll = random.SystemRandom().random()
        gifts_data = (_UPGRADER_MARKET_CACHE.get("data") or {}).get("gifts", [])
        if roll < 0.0001 and cheapest_nft:
            key, value = cheapest_nft
            prize = {"type":"nft","key":key,"name":value[1],"emoji":value[0],
                     "image":next((g.get("image") for g in gifts_data if g.get("key")==key), ""),
                     "value":int(value[2])}
        elif roll < 0.01 and regular:
            key, value = random.SystemRandom().choice(regular)
            prize = {"type":"gift","key":key,"name":value[1],"emoji":value[0],
                     "image":next((g.get("image") for g in gifts_data if g.get("key")==key), ""),
                     "value":int(value[2])}
        else:
            amount = random.SystemRandom().choices([1,2,3,4,5,10,15,20],
                                                   weights=[35,25,18,10,7,3,1.5,0.5], k=1)[0]
            prize = {"type":"stars","name":f"{amount} ⭐","emoji":"⭐",
                     "amount":int(amount),"value":int(amount)}
        now = time.time()
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT opened_at FROM upgrader_free_cases WHERE user_id=?", (uid,)).fetchone()
            if row and now - float(row[0]) < 86400:
                remaining = max(1, int(86400 - (now - float(row[0]))))
                db.rollback()
                return web.json_response({"error":"Бесплатный кейс уже открыт. Следующий будет доступен через "
                    + str(remaining//3600) + " ч " + str((remaining%3600)//60) + " мин.",
                    "remainingSeconds":remaining}, status=429)
            db.execute("INSERT INTO upgrader_free_cases(user_id,opened_at) VALUES(?,?) "
                       "ON CONFLICT(user_id) DO UPDATE SET opened_at=excluded.opened_at", (uid, now))
            if prize["type"] == "stars":
                row = db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?", (uid,)).fetchone()
                balance = int(row[0]) if row else 0
                new_balance = balance + int(prize["amount"])
                db.execute("INSERT INTO upgrader_wallets(user_id,balance,updated_at) VALUES(?,?,?) "
                           "ON CONFLICT(user_id) DO UPDATE SET balance=excluded.balance,updated_at=excluded.updated_at",
                           (uid,new_balance,utc_timestamp_string()))
                db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) "
                           "VALUES(?,?,?,?,?)", (uid,int(prize["amount"]),"free_case_reward",new_balance,utc_timestamp_string()))
            else:
                db.execute("INSERT INTO upgrader_inventory(user_id,gift_key,quantity) VALUES(?,?,1) "
                           "ON CONFLICT(user_id,gift_key) DO UPDATE SET quantity=quantity+1", (uid,prize["key"]))
            db.commit()
        return web.json_response({"ok":True,"prize":prize,"nextAvailableAt":now+86400})
    if request.path.endswith("/wheel"):
        try:
            body = await request.json()
            stake = int(body.get("stake") or 0)
        except Exception:
            return web.json_response({"error":"Укажи корректную ставку."}, status=400)
        if stake < 1 or stake > 1000000:
            return web.json_response({"error":"Ставка должна быть от 1 до 1 000 000 ⭐."}, status=400)
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?", (uid,)).fetchone()
            balance = int(row[0]) if row else 0
            if balance < stake:
                db.rollback()
                return web.json_response({"error":"Недостаточно игровых ⭐."}, status=400)
            won = random.SystemRandom().random() < 0.5
            new_balance = balance + stake if won else balance - stake
            db.execute("INSERT INTO upgrader_wallets(user_id,balance,updated_at) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET balance=excluded.balance,updated_at=excluded.updated_at", (uid,new_balance,utc_timestamp_string()))
            delta = stake if won else -stake
            db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)", (uid,delta,"wheel_win" if won else "wheel_loss",new_balance,utc_timestamp_string()))
            db.commit()
        return web.json_response({"won":won,"stake":stake,"balance":new_balance,"payout":stake*2 if won else 0})
    if request.path.endswith("/market/buy"):
        try:
            body = await request.json()
            raw_items = body.get("items")
            if raw_items is None:
                raw_items = [{"key": body.get("key"), "quantity": body.get("quantity", 1)}]
            if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= 100:
                raise ValueError
            # Refresh the in-memory catalog when purchase lands on a cold worker.
            requested_keys = [str(entry.get("key") or "") for entry in raw_items if isinstance(entry, dict)]
            if any(key and key not in UPGRADER_GIFTS for key in requested_keys):
                _UPGRADER_MARKET_CACHE["at"] = 0
                await upgrader_catalog_api(request)
            basket = {}
            for entry in raw_items:
                if not isinstance(entry, dict):
                    raise ValueError
                key = str(entry.get("key") or "")
                quantity = int(entry.get("quantity") or 1)
                if key not in UPGRADER_GIFTS or is_upgrader_nft(key) or not 1 <= quantity <= 100:
                    raise ValueError
                basket[key] = basket.get(key, 0) + quantity
            if not basket or any(q > 100 for q in basket.values()):
                raise ValueError
        except (ValueError, TypeError):
            return web.json_response({"error":"Подарок недоступен для покупки. Обнови каталог и попробуй снова."}, status=400)
        price = sum(int(UPGRADER_GIFTS[key][2]) * quantity for key, quantity in basket.items())
        if price <= 0:
            return web.json_response({"error":"Цена товара пока недоступна."}, status=400)
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?", (uid,)).fetchone()
            balance = int(row[0]) if row else 0
            if balance < price:
                db.rollback()
                return web.json_response({"error":"Недостаточно игровых ⭐."}, status=400)
            new_balance = balance - price
            db.execute("INSERT INTO upgrader_wallets(user_id,balance,updated_at) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET balance=excluded.balance,updated_at=excluded.updated_at", (uid,new_balance,utc_timestamp_string()))
            db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)", (uid,-price,"market_purchase:"+",".join(sorted(basket)),new_balance,utc_timestamp_string()))
            for key, quantity in basket.items():
                db.execute("INSERT INTO upgrader_inventory(user_id,gift_key,quantity) VALUES(?,?,?) ON CONFLICT(user_id,gift_key) DO UPDATE SET quantity=quantity+excluded.quantity", (uid,key,quantity))
            db.commit()
        return web.json_response({"ok":True,"items":[{"key":k,"quantity":q} for k,q in basket.items()],"price":price,"starBalance":new_balance})
    if request.path.endswith("/upgrade"):
        # The standalone upgrader has its own switch and must not depend on
        # the main bot's gift-drop setting.
        if upgrader_setting("enabled","1") != "1":
            return web.json_response({"error":"Апгрейдер временно отключён."}, status=403)
        try: body = await request.json(); source = str(body.get("source") or ""); target = str(body.get("target") or ""); stake_stars = int(body.get("stakeStars") or 0)
        except Exception: return web.json_response({"error":"Некорректный запрос."}, status=400)
        # Dynamic Telegram/NFT catalog entries are loaded into this process
        # by the catalog endpoint. Refresh locally if this request landed on
        # another worker that has not populated its in-memory gift registry.
        if (stake_stars > 0 and target != "stars" and target not in UPGRADER_GIFTS) or (stake_stars <= 0 and (source not in UPGRADER_GIFTS or target not in UPGRADER_GIFTS)):
            await upgrader_catalog_api(request)
        if stake_stars > 0:
            if stake_stars > 1000000:
                return web.json_response({"error":"Максимальная ставка — 1 000 000 ⭐."}, status=400)
            target_is_stars = target == "stars"
            target_multiplier = 0.0
            if target_is_stars:
                try:
                    target_multiplier = round(float(body.get("targetMultiplier") or 0), 2)
                except (TypeError, ValueError):
                    target_multiplier = 0.0
                if not 1.2 <= target_multiplier <= 1000:
                    return web.json_response({"error":"Минимальный множитель — ×1,2."}, status=400)
                target_value = int(math.ceil(stake_stars * target_multiplier))
                target_key = "stars_" + str(target_value)
                target_name = f"Звёзды ×{target_multiplier:g} ({format_stars(target_value)} ⭐)"
            else:
                if target not in UPGRADER_GIFTS:
                    return web.json_response({"error":"Выбери цель из каталога."}, status=400)
                target_value = int(UPGRADER_GIFTS[target][2])
                target_key = target
                target_name = UPGRADER_GIFTS[target][1]
            if target_value < stake_stars * 1.2:
                return web.json_response({"error":"Минимальная цель — ×1,2 от ставки."}, status=400)
            chance = upgrader_chance_for_values(stake_stars, target_value)
            if not target_is_stars and is_upgrader_nft(target_key) and chance < 0.01:
                return web.json_response({"error":"Для этой NFT нужен шанс не ниже 1%. Увеличь ставку или выбери NFT дешевле."}, status=400)
            with connect_db() as db:
                db.execute("BEGIN IMMEDIATE")
                wallet = db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?", (uid,)).fetchone()
                balance = int(wallet[0]) if wallet else 0
                if balance < stake_stars:
                    db.rollback()
                    return web.json_response({"error":"Недостаточно игровых ⭐ на балансе."}, status=400)
                losses_only = upgrader_setting("losses_only","0") == "1"
                won = (random.SystemRandom().random() < chance) and not losses_only
                wheel_angle = upgrader_wheel_angle(chance, won)
                new_balance = balance - stake_stars
                db.execute("INSERT INTO upgrader_wallets(user_id,balance,updated_at) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET balance=excluded.balance,updated_at=excluded.updated_at", (uid,new_balance,utc_timestamp_string()))
                db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)", (uid,-stake_stars,"upgrade_bet",new_balance,utc_timestamp_string()))
                if won and target_is_stars:
                    new_balance += target_value
                    db.execute("UPDATE upgrader_wallets SET balance=?,updated_at=? WHERE user_id=?", (new_balance,utc_timestamp_string(),uid))
                    db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)", (uid,target_value,"upgrade_star_prize",new_balance,utc_timestamp_string()))
                elif won:
                    db.execute("INSERT INTO upgrader_inventory(user_id,gift_key,quantity) VALUES(?,?,1) ON CONFLICT(user_id,gift_key) DO UPDATE SET quantity=quantity+1", (uid,target))
                db.execute("INSERT INTO upgrader_star_attempts(user_id,stake,target_key,chance,won,created_at) VALUES(?,?,?,?,?,?)", (uid,stake_stars,target_key,chance,int(won),utc_timestamp_string()))
                db.commit()
            return web.json_response({"won":won,"chance":(0 if losses_only else chance),"lossesOnly":losses_only,"source":f"Ставка {format_stars(stake_stars)} ⭐","target":target_name,"targetValue":target_value,"starBalance":new_balance,"wheelAngle":wheel_angle,"result":(("Выигрыш: "+format_stars(target_value)+" ⭐ начислены на баланс.") if won and target_is_stars else ("Поздравляем! Предмет добавлен в инвентарь." if won else ("Специальный режим: победы отключены." if losses_only else "Не повезло — игровые звёзды потеряны.")) )})
        raw_sources = body.get("sourceKeys")
        if isinstance(raw_sources, list):
            source_keys = [str(x) for x in raw_sources]
            if not 1 <= len(source_keys) <= 5 or any(not x for x in source_keys):
                return web.json_response({"error":"Можно выбрать от 1 до 5 подарков."}, status=400)
            if target not in UPGRADER_GIFTS or any(k not in UPGRADER_GIFTS for k in source_keys):
                await upgrader_catalog_api(request)
            if target not in UPGRADER_GIFTS or any(k not in UPGRADER_GIFTS for k in source_keys):
                return web.json_response({"error":"Подарок не найден в каталоге."}, status=400)
            source_total = sum(int(UPGRADER_GIFTS[k][2]) for k in source_keys)
            target_value = int(UPGRADER_GIFTS[target][2])
            if source_total <= 0 or target_value < source_total * 1.2:
                return web.json_response({"error":"Цель должна быть дороже общей ставки минимум в 1,2 раза."}, status=400)
            if any(not upgrader_target_allowed(k, target) for k in source_keys):
                return web.json_response({"error":"Выбери цель, подходящую для всех подарков."}, status=400)
            chance = upgrader_chance_for_values(source_total, target_value)
            if is_upgrader_nft(target) and chance < 0.01:
                return web.json_response({"error":"Для этой NFT нужен шанс не ниже 1%."}, status=400)
            with connect_db() as db:
                db.execute("BEGIN IMMEDIATE")
                source_counts = {}
                for key in source_keys:
                    source_counts[key] = source_counts.get(key, 0) + 1
                for key, needed in source_counts.items():
                    row = db.execute("SELECT quantity FROM upgrader_inventory WHERE user_id=? AND gift_key=?", (uid,key)).fetchone()
                    if not row or int(row[0]) < needed:
                        db.rollback()
                        return web.json_response({"error":"Недостаточно одинаковых подарков в инвентаре."}, status=409)
                losses_only = upgrader_setting("losses_only","0") == "1"
                won = random.SystemRandom().random() < chance and not losses_only
                wheel_angle = upgrader_wheel_angle(chance, won)
                for key, needed in source_counts.items():
                    db.execute("UPDATE upgrader_inventory SET quantity=quantity-? WHERE user_id=? AND gift_key=? AND quantity>=?", (needed,uid,key,needed))
                if won:
                    db.execute("INSERT INTO upgrader_inventory(user_id,gift_key,quantity) VALUES(?,?,1) ON CONFLICT(user_id,gift_key) DO UPDATE SET quantity=quantity+1", (uid,target))
                db.execute("INSERT INTO upgrader_attempts(user_id,source_key,target_key,chance,won,created_at) VALUES(?,?,?,?,?,?)", (uid,"bundle:"+",".join(source_keys),target,chance,int(won),utc_timestamp_string()))
                db.commit()
            return web.json_response({"won":won,"chance":0 if losses_only else chance,"wheelAngle":wheel_angle,"lossesOnly":losses_only,"sourceKeys":source_keys,"source":"Объединённая ставка · "+str(len(source_keys))+" подарков","target":target,"result":"Поздравляем! Предмет добавлен в инвентарь." if won else ("Специальный режим: победы отключены." if losses_only else "Не повезло — подарки потеряны.")})
        if source not in UPGRADER_GIFTS or target not in UPGRADER_GIFTS:
            return web.json_response({"error":"Такого предмета нет в каталоге."}, status=400)
        if not upgrader_target_allowed(source, target):
            source_value = int(UPGRADER_GIFTS[source][2])
            target_value = int(UPGRADER_GIFTS[target][2])
            if is_upgrader_nft(target) and upgrader_chance_for_values(source_value, target_value) < 0.01:
                msg = "Для этой NFT нужен шанс не ниже 1%. Увеличь ставку или выбери NFT дешевле."
            elif is_upgrader_nft(source) and is_upgrader_nft(target):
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
            won = (random.SystemRandom().random() < chance) and not losses_only
            wheel_angle = upgrader_wheel_angle(chance, won)
            db.execute("UPDATE upgrader_inventory SET quantity=quantity-1 WHERE user_id=? AND gift_key=? AND quantity>0",(uid,source))
            if won:
                db.execute("INSERT INTO upgrader_inventory(user_id,gift_key,quantity) VALUES(?,?,1) ON CONFLICT(user_id,gift_key) DO UPDATE SET quantity=quantity+1",(uid,target))
            db.execute("INSERT INTO upgrader_attempts(user_id,source_key,target_key,chance,won,created_at) VALUES(?,?,?,?,?,?)",(uid,source,target,chance,int(won),utc_timestamp_string()))
            db.commit()
        return web.json_response({"won":won,"chance":(0 if losses_only else chance),"wheelAngle":wheel_angle,"lossesOnly":losses_only,"source":source,"target":target,"result":("Поздравляем! Предмет улучшен." if won else ("Специальный режим: победы отключены." if losses_only else "Не повезло — предмет потерян."))})
    if request.path.endswith("/inventory/sell"):
        try:
            body = await request.json()
            key = str(body.get("key") or "")
        except Exception:
            return web.json_response({"error":"Некорректный запрос."}, status=400)
        if key not in UPGRADER_GIFTS:
            await upgrader_catalog_api(request)
        if key not in UPGRADER_GIFTS:
            return web.json_response({"error":"Предмет не найден в каталоге."}, status=404)
        # NFT and regular gifts can both be sold back at their current catalog value.
        amount = int(UPGRADER_GIFTS[key][2])
        if amount <= 0:
            return web.json_response({"error":"Для этого предмета пока нет цены продажи."}, status=400)
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT quantity FROM upgrader_inventory WHERE user_id=? AND gift_key=?",(uid,key)).fetchone()
            if not row or int(row[0]) < 1:
                db.rollback()
                return web.json_response({"error":"Этого подарка уже нет в инвентаре."}, status=400)
            db.execute("UPDATE upgrader_inventory SET quantity=quantity-1 WHERE user_id=? AND gift_key=? AND quantity>0",(uid,key))
            db.execute("INSERT INTO upgrader_wallets(user_id,balance,updated_at) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET balance=balance+excluded.balance,updated_at=excluded.updated_at",(uid,amount,utc_timestamp_string()))
            balance = int(db.execute("SELECT balance FROM upgrader_wallets WHERE user_id=?",(uid,)).fetchone()[0])
            db.execute("INSERT INTO upgrader_wallet_ledger(user_id,amount,reason,balance_after,created_at) VALUES(?,?,?,?,?)",(uid,amount,"inventory_sale:"+key,balance,utc_timestamp_string()))
            db.commit()
        return web.json_response({"ok":True,"key":key,"amount":amount,"starBalance":balance})
    if request.path.endswith("/claim"):
        try:
            claim_body = await request.json()
            selected_key = str(claim_body.get("key") or "")
        except Exception:
            selected_key = ""
        with connect_db() as db:
            inv = db.execute("SELECT gift_key,quantity FROM upgrader_inventory WHERE user_id=? AND quantity>0",(uid,)).fetchall()
            nfts = [(key,qty) for key,qty in inv if is_upgrader_nft(key) and (not selected_key or key == selected_key)]
            if not nfts: return web.json_response({"error":"Выбери NFT из инвентаря."},status=400)
            for key, qty in nfts:
                claim_qty = 1 if selected_key else qty
                db.execute("INSERT INTO upgrader_claims(user_id,gift_key,quantity,status,created_at) VALUES(?,?,?,'pending',?)",(uid,key,claim_qty,utc_timestamp_string()))
                db.execute("UPDATE upgrader_inventory SET quantity=quantity-? WHERE user_id=? AND gift_key=?",(claim_qty,uid,key))
        return web.json_response({"ok":True,"message":"Заявка на выдачу NFT отправлена владельцу."})
    return web.json_response({"error":"Неизвестный запрос."},status=404)

async def admin_roulette_index(request):
    return web.FileResponse(
        os.path.join(ROULETTE_WEB_DIR, "admin_roulette.html"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


async def nft50_index(request):
    return web.FileResponse(
        os.path.join(ROULETTE_WEB_DIR, "nft50.html"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


async def nft50_spin(request):
    user = verify_webapp_init_data(request.headers.get("X-Telegram-Init-Data", ""))
    if not user:
        return web.json_response({"error": "Открой рулетку через личный чат с ботом."}, status=401)
    admin_id = int(user["id"])
    if not is_admin(admin_id):
        return web.json_response({"error": "Эта рулетка доступна только администраторам."}, status=403)
    try:
        body = await request.json()
        raw_target = str(body.get("target", "")).strip()
    except Exception:
        return web.json_response({"error": "Некорректный запрос."}, status=400)
    if not raw_target or len(raw_target) > 64:
        return web.json_response({"error": "Введи @username или Telegram ID игрока."}, status=400)
    target_id, target_username = resolve_case_target(raw_target)
    if not target_id:
        return web.json_response({"error": "Игрок не найден. Он должен хотя бы раз запустить бота через /start."}, status=404)
    with connect_db() as db:
        row = db.execute("SELECT username FROM users WHERE user_id=?", (target_id,)).fetchone()
    if row and row[0]:
        target_username = row[0]
    won = random.SystemRandom().random() < 0.5
    log_action(
        "Админская NFT-рулетка 50/50: " + ("NFT" if won else "ничего"),
        actor_id=admin_id,
        target_id=target_id,
    )
    return web.json_response({
        "won": won,
        "targetId": target_id,
        "target": ("@" + target_username) if target_username else str(target_id),
        "message": "NFT выпала!" if won else "NFT не выпала.",
    })


async def admin_roulette_spin(request):
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    user = verify_webapp_init_data(init_data)
    if not user:
        return web.json_response({"error": "Открой рулетку через Telegram-бота."}, status=401)
    admin_id = int(user["id"])
    if not is_admin(admin_id):
        return web.json_response({"error": "Эта рулетка доступна только администраторам."}, status=403)
    try:
        body = await request.json()
        raw_username = body.get("username", "")
    except (TypeError, ValueError, json.JSONDecodeError):
        return web.json_response({"error": "Некорректный запрос."}, status=400)

    username = str(raw_username).strip().lstrip("@").strip()
    if not username or len(username) > 64 or not re.fullmatch(r"[A-Za-z0-9_]{1,64}", username):
        return web.json_response({"error": "Введи корректный username игрока."}, status=400)

    # Серверный случайный результат: 70% ничего, 20% мишка, 10% NFT.
    outcome = random.SystemRandom().choices(
        ["NOTHING", "TEDDY", "NFT"], weights=[70, 20, 10], k=1
    )[0]
    prizes = {
        "NOTHING": {"name": "Ничего", "emoji": "😿"},
        "TEDDY": {"name": "Мишка", "emoji": "🧸"},
        "NFT": {"name": "NFT", "emoji": "💎"},
    }
    prize = prizes[outcome]
    log_action(
        "Админская рулетка 70/20/10: @" + username + " — " + outcome,
        actor_id=admin_id,
    )
    return web.json_response({
        "ok": True,
        "username": "@" + username,
        "won": outcome != "NOTHING",
        "result": outcome,
        "prize": prize["name"],
        "emoji": prize["emoji"],
        "chances": {"NOTHING": 70, "TEDDY": 20, "NFT": 10},
    })


async def roulette_index(request):
    return web.FileResponse(
        os.path.join(ROULETTE_WEB_DIR, "index.html"),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )

_roulette_bot_avatar_cache = None

async def roulette_bot_avatar(request):
    global _roulette_bot_avatar_cache
    if _roulette_bot_avatar_cache is None:
        try:
            me = await bot.get_me()
            photos = await bot.get_user_profile_photos(me.id, limit=1)
            if photos.total_count and photos.photos:
                photo = photos.photos[0][-1]
                telegram_file = await bot.get_file(photo.file_id)
                buffer = io.BytesIO()
                await bot.download_file(telegram_file.file_path, destination=buffer)
                _roulette_bot_avatar_cache = buffer.getvalue()
        except Exception:
            logger.exception("Не удалось загрузить аватарку бота для рулетки")
    if not _roulette_bot_avatar_cache:
        raise web.HTTPNotFound()
    return web.Response(
        body=_roulette_bot_avatar_cache,
        content_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=3600"},
    )


async def roulette_asset(request):
    filename = request.match_info.get("filename", "")
    if filename not in {"app.js", "style.css"}:
        raise web.HTTPNotFound()
    return web.FileResponse(
        os.path.join(ROULETTE_WEB_DIR, filename),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


def normalize_roulette_cells(body):
    """Accept the documented JSON payload plus older Mini App field aliases."""
    if isinstance(body, (list, str)):
        raw_cells = body
    elif isinstance(body, dict):
        raw_cells = None
        for key in ("green_cells", "selected_cells", "selectedCells", "cells"):
            if key in body:
                raw_cells = body[key]
                break
    else:
        return None

    if isinstance(raw_cells, str):
        try:
            raw_cells = json.loads(raw_cells)
            if type(raw_cells) is int:
                raw_cells = [raw_cells]
        except (TypeError, ValueError, json.JSONDecodeError):
            raw_cells = re.split(r"[,;\s]+", raw_cells.strip())

    if not isinstance(raw_cells, list):
        return None

    cells = []
    for value in raw_cells:
        if type(value) is int:
            cells.append(value)
        elif isinstance(value, str) and value.strip().isdigit():
            cells.append(int(value.strip()))
        else:
            return None
    return cells


async def roulette_api(request):
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    user = verify_webapp_init_data(init_data)
    if not user:
        return web.json_response({"error": "Открой рулетку через Telegram-бота."}, status=401)
    uid = int(user["id"])
    if security_blocked(uid):
        return web.json_response({"error": "Доступ к функциям бота временно ограничен."}, status=403)

    if request.path.endswith("/announce") and request.method == "POST":
        try:
            body = await request.json()
            attempt_id = int(body.get("attemptId", 0))
        except (TypeError, ValueError, json.JSONDecodeError):
            return web.json_response({"error": "Некорректный запрос."}, status=400)
        if attempt_id <= 0:
            return web.json_response({"error": "Не найдена попытка рулетки."}, status=400)
        with connect_db() as db:
            row = db.execute(
                "SELECT won,gift_key,gift_name FROM roulette_attempts "
                "WHERE id=? AND user_id=? AND announced=0",
                (attempt_id, uid),
            ).fetchone()
            if not row:
                return web.json_response({"ok": True, "alreadyAnnounced": True})
            won, gift_key, gift_name = row
            rare_row = db.execute(
                "SELECT rare FROM gifts WHERE gift_key=? LIMIT 1", (gift_key,)
            ).fetchone() if gift_key else None
            is_rare = bool(rare_row[0]) if rare_row else False
            db.execute(
                "UPDATE roulette_attempts SET announced=1 WHERE id=? AND user_id=? AND announced=0",
                (attempt_id, uid),
            )
            db.commit()
        await publish_roulette_result(
            uid, user.get("first_name", "Игрок"), user.get("username"),
            bool(won), gift_name, is_rare, gift_key
        )
        return web.json_response({"ok": True})

    if request.path.endswith("/state"):
        with connect_db() as db:
            row = db.execute("SELECT tickets FROM users WHERE user_id=?", (uid,)).fetchone()
            tickets = row[0] if row else 0
            attempts = db.execute(
                "SELECT won,gift_name,created_at,result_cell FROM roulette_attempts "
                "WHERE user_id=? ORDER BY id DESC LIMIT 15", (uid,)
            ).fetchall()
            gifts = db.execute(
                "SELECT gift_key,name,weight,rare FROM gifts ORDER BY rowid"
            ).fetchall()
            gift_switch = db.execute(
                "SELECT value FROM settings WHERE key='gift_drops_enabled'"
            ).fetchone()
            gift_drops_enabled = gift_switch is None or gift_switch[0] == '1'
            roulette_switch = db.execute(
                "SELECT value FROM settings WHERE key='roulette_enabled'"
            ).fetchone()
            roulette_enabled = roulette_switch is None or roulette_switch[0] == '1'
            mystery_used = db.execute(
                "SELECT 1 FROM mystery_attempts WHERE user_id=? AND day=? AND source='daily' AND used=1 LIMIT 1",
                (uid, today_utc()),
            ).fetchone()
            mystery_bonus_row = db.execute(
                "SELECT attempts FROM mystery_attempt_balances WHERE user_id=?", (uid,)
            ).fetchone()
            mystery_bonus = mystery_bonus_row[0] if mystery_bonus_row else 0
            quest_rows = {
                key: (progress, claimed)
                for key, progress, claimed in db.execute(
                    "SELECT quest_key,progress,claimed FROM mystery_quest_progress WHERE user_id=?",
                    (uid,),
                ).fetchall()
            }
        history = [
            {"won": bool(won), "giftName": gift_name or "Ничего", "date": created_at,
             "cell": result_cell}
            for won, gift_name, created_at, result_cell in attempts
        ]
        return web.json_response({
            "tickets": tickets,
            "winChance": int(GIFT_PROBABILITY * 100),
            "giftsEnabled": gift_drops_enabled,
            "rouletteEnabled": roulette_enabled,
            "mysteryAvailable": (not bool(mystery_used)) or mystery_bonus > 0,
            "mysteryDailyFree": not bool(mystery_used),
            "mysteryBonusAttempts": mystery_bonus,
            "mysteryQuests": [
                {"key":"invite_3","title":"Пригласи 3 новых участников в канал","progress":quest_rows.get("invite_3",(0,0))[0],"target":3,"claimed":bool(quest_rows.get("invite_3",(0,0))[1]),"reward":1},
                {"key":"messages_500","title":"Напиши 500 сообщений в чате","progress":quest_rows.get("messages_500",(0,0))[0],"target":500,"claimed":bool(quest_rows.get("messages_500",(0,0))[1]),"reward":1},
            ],
            "history": history,
            "gifts": [{"key": key, "name": name, "rare": bool(rare)} for key, name, weight, rare in gifts],
        })

    if request.path.endswith("/mystery") and request.method == "POST":
        day = today_utc()
        # Одна бесплатная попытка в день, как в существующей команде /mystery.
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            free_used = db.execute(
                "SELECT 1 FROM mystery_attempts WHERE user_id=? AND day=? AND source='daily' AND used=1 LIMIT 1",
                (uid, day),
            ).fetchone()
            source = "daily"
            if free_used:
                bonus_row = db.execute(
                    "SELECT attempts FROM mystery_attempt_balances WHERE user_id=?", (uid,)
                ).fetchone()
                bonus_count = bonus_row[0] if bonus_row else 0
                if bonus_count < 1:
                    db.rollback()
                    return web.json_response({
                        "error": "Попытки закончились. Выполни квесты или получи дополнительную попытку от владельца.",
                        "available": False,
                    }, status=400)
                db.execute(
                    "UPDATE mystery_attempt_balances SET attempts=attempts-1 WHERE user_id=? AND attempts>0",
                    (uid,),
                )
                source = "bonus"
            db.execute(
                "INSERT INTO mystery_attempts(user_id,day,source,used) VALUES(?,?,?,1)",
                (uid, day, source),
            )
            update_streak_for_activity(db, uid, day)
            db.commit()

        secure_random = random.SystemRandom()
        won = should_award_mystery(secure_random.random())
        gift_key = None
        gift_name = None
        if won:
            pool = [
                ("teddy", "🧸 Мишка", 100), ("heart", "❤️ Сердце", 100),
                ("rose", "🌹 Роза", 35), ("mystery", "🎁 Подарок", 30),
                ("cake", "🎂 Торт", 12), ("bottle", "🍾 Шампанское", 10),
                ("bouquet", "💐 Букет", 10), ("rocket", "🚀 Ракета", 8),
                ("ring", "💍 Кольцо", 2), ("diamond", "💎 Алмаз", 2),
                ("cup", "🏆 Кубок", 1), ("nft", "✨ NFT", 0.01),
            ]
            gift_key, gift_name, _weight = secure_random.choices(
                pool, weights=[item[2] for item in pool], k=1
            )[0]
            with connect_db() as db:
                db.execute(
                    "INSERT INTO mystery_wins(user_id,gift_key,gift_name,won_at) VALUES(?,?,?,?)",
                    (uid, gift_key, gift_name, utc_timestamp_string()),
                )
            log_action(f"Выигрыш в Mystery Box: {gift_name}", actor_id=uid)
            try:
                await bot.send_message(
                    uid,
                    f"🎉 Поздравляем! В Mystery Box тебе выпало: {gift_name}",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                logger.info("Не удалось отправить личное уведомление Mystery Box пользователю %s", uid)
            announcement_chat_id = await resolve_discussion_group_chat_id()
            if announcement_chat_id is not None:
                winner_name = escape(user.get("first_name", "Игрок"))
                username = user.get("username")
                winner_link = (
                    f'<a href="https://t.me/{escape(username, quote=True)}">{winner_name}</a>'
                    if username else f'<a href="tg://user?id={uid}">{winner_name}</a>'
                )
                try:
                    sent = await bot.send_message(
                        chat_id=announcement_chat_id,
                        text=f"🎉 <b>Выигрыш в Mystery Box!</b>\nПобедитель: {winner_link}\nПодарок: {gift_name}",
                        parse_mode=ParseMode.HTML,
                    )
                    await bot.pin_chat_message(
                        chat_id=announcement_chat_id,
                        message_id=sent.message_id,
                        disable_notification=True,
                    )
                except Exception:
                    logger.exception("Не удалось опубликовать выигрыш Mystery Box")
        return web.json_response({
            "won": bool(won),
            "giftKey": gift_key,
            "giftName": gift_name,
            "message": f"Тебе выпало: {gift_name}" if won else "Кейс пустой. Попробуй завтра!",
        })

    if request.path.startswith("/api/roulette/spin") and request.method == "POST":
        # Telegram Android WebView has been observed sending this POST with an
        # empty body despite fetch() receiving a JSON object. Prefer the
        # query-string selection, which is not dependent on request body transport.
        # Prefer cell IDs embedded in the path. This avoids both POST-body
        # loss and query-string handling quirks in Telegram's Android WebView.
        path_cells = getattr(request, "match_info", {}).get("cells")
        selected_cells = normalize_roulette_cells(path_cells) if path_cells is not None else None
        if selected_cells is None:
            selected_cells = normalize_roulette_cells(getattr(request, "query", {}).get("green_cells"))
        if selected_cells is None:
            try:
                try:
                    body = await request.json(content_type=None)
                except TypeError:
                    body = await request.json()
                selected_cells = normalize_roulette_cells(body)
            except Exception as error:
                logger.warning(
                    "Rejected unreadable roulette payload: content_type=%s content_length=%s error=%s",
                    getattr(request, "content_type", "unknown"),
                    getattr(request, "content_length", "unknown"),
                    type(error).__name__,
                )
                return web.json_response(
                    {"error": "Не удалось прочитать выбор клеток. Обнови мини-приложение и попробуй снова."},
                    status=400,
                )

        if (
            not isinstance(selected_cells, list)
            or len(selected_cells) != 1
            or type(selected_cells[0]) is not int
            or selected_cells[0] < 0
            or selected_cells[0] > 9
        ):
            return web.json_response({"error": "Выбери один сектор зелёным указателем."}, status=400)

        secure_random = random.SystemRandom()
        selected = None
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            roulette_switch = db.execute(
                "SELECT value FROM settings WHERE key='roulette_enabled'"
            ).fetchone()
            roulette_enabled = roulette_switch is None or roulette_switch[0] == '1'
            if not roulette_enabled:
                db.rollback()
                return web.json_response(
                    {"error": "Рулетка временно отключена администрацией. Попробуй позже."},
                    status=403,
                )
            cursor = db.execute(
                "UPDATE users SET tickets=tickets-1 WHERE user_id=? AND tickets>0",
                (uid,),
            )
            if cursor.rowcount != 1:
                db.rollback()
                return web.json_response(
                    {"error": "У тебя закончились билеты. Пригласи друзей, чтобы получить новые."},
                    status=400,
                )

            gift_switch = db.execute(
                "SELECT value FROM settings WHERE key='gift_drops_enabled'"
            ).fetchone()
            gift_drops_enabled = gift_switch is None or gift_switch[0] == '1'

            # Администратор может назначить конкретному игроку NFT на следующую
            # обычную прокрутку /gift. Выигрыш обрабатывается в той же рулетке.
            forced_nft = db.execute(
                "SELECT id FROM pending_roulette_nft_wins "
                "WHERE user_id=? AND status='pending' ORDER BY id LIMIT 1",
                (uid,),
            ).fetchone() if gift_drops_enabled else None

            won = False
            if forced_nft:
                nft_row = db.execute(
                    "SELECT gift_key,name,weight,rare FROM gifts WHERE gift_key='nft' LIMIT 1"
                ).fetchone()
                if nft_row:
                    selected = nft_row
                    won = True
                    db.execute(
                        "UPDATE pending_roulette_nft_wins SET status='completed',completed_at=? "
                        "WHERE id=? AND status='pending'",
                        (utc_timestamp_string(), forced_nft[0]),
                    )
            if not won and gift_drops_enabled:
                won = secure_random.random() < GIFT_PROBABILITY
                if won:
                    rows = db.execute(
                        "SELECT gift_key,name,weight,rare FROM gifts ORDER BY rowid"
                    ).fetchall()
                    valid = [
                        row for row in rows
                        if math.isfinite(float(row[2])) and float(row[2]) > 0
                    ]
                    if valid:
                        selected = secure_random.choices(
                            valid, weights=[float(row[2]) for row in valid], k=1
                        )[0]
                    else:
                        won = False

            gift_key = selected[0] if selected else None
            gift_name = selected[1] if selected else None
            is_rare = bool(selected[3]) if selected else False
            if won:
                result_cell = secure_random.choice(selected_cells)
            else:
                result_cell = secure_random.choice(
                    [cell for cell in range(10) if cell not in selected_cells]
                )

            created_at = utc_timestamp_string()
            attempt_cursor = db.execute(
                "INSERT INTO roulette_attempts(user_id,won,gift_key,gift_name,created_at,selected_cells,result_cell) "
                "VALUES(?,?,?,?,?,?,?)",
                (uid, int(won), gift_key, gift_name, created_at,
                 json.dumps(selected_cells), result_cell),
            )
            attempt_id = attempt_cursor.lastrowid
            if won:
                db.execute(
                    "INSERT INTO wins(user_id,gift_key,gift_name) VALUES(?,?,?)",
                    (uid, gift_key, gift_name),
                )
            db.commit()

        log_action(
            f"Выигрыш в рулетке: {gift_name}; билет потрачен" if won
            else "Проигрыш в рулетке; билет потрачен",
            actor_id=uid,
        )
        return web.json_response({
            "attemptId": attempt_id,
            "won": bool(won),
            "giftKey": gift_key,
            "giftName": gift_name,
            "tickets": get_ticket_count(uid),
            "giftsEnabled": gift_drops_enabled,
            "cell": result_cell,
            "wheelIndex": result_cell,
            "selectedCells": selected_cells,
            "message": f"Тебе выпало: {gift_name}" if won else "В этот раз ничего не выпало. Попробуй ещё раз!",
        })

    return web.json_response({"error": "Неизвестный запрос."}, status=404)

ROULETTE_WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "roulette_web")


async def start_upgrader_web_server():
    app = web.Application()
    # The roulette is now the primary Mini App at both the root URL and /roulette.
    app.router.add_get("/upgrader", upgrader_index)
    app.router.add_get("/api/upgrader/state", upgrader_api)
    app.router.add_get("/api/upgrader/catalog", upgrader_catalog_api)
    app.router.add_get("/api/upgrader/catalog/{slug}", upgrader_catalog_detail_api)
    app.router.add_get("/api/upgrader/gift-image/{gift_id}", upgrader_gift_image_api)
    app.router.add_get("/api/upgrader/admin/state", upgrader_admin_api)
    app.router.add_post("/api/upgrader/admin/action", upgrader_admin_api)
    app.router.add_post("/api/upgrader/promo/redeem", upgrader_promo_redeem_api)
    app.router.add_post("/api/upgrader/topup/invoice", upgrader_topup_invoice_api)
    app.router.add_post("/api/upgrader/upgrade", upgrader_api)
    app.router.add_post("/api/upgrader/wheel", upgrader_api)
    app.router.add_post("/api/upgrader/case/open", upgrader_api)
    app.router.add_post("/api/upgrader/mod-case/open", upgrader_api)
    app.router.add_post("/api/upgrader/market/buy", upgrader_api)
    app.router.add_post("/api/upgrader/withdraw/create", upgrader_api)
    app.router.add_post("/api/upgrader/withdraw/cancel", upgrader_api)
    app.router.add_post("/api/upgrader/inventory/sell", upgrader_api)
    app.router.add_post("/api/upgrader/claim", upgrader_api)
    async def upgrader_static_asset(request):
        filename = request.match_info["filename"]
        if filename not in {"app.js", "style.css", "sukuna-cat.svg", "sukuna-finger.png"}:
            raise web.HTTPNotFound()
        response = web.FileResponse(os.path.join(UPGRADER_WEB_DIR, filename))
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response

    app.router.add_get("/upgrader/assets/{filename}", upgrader_static_asset)
    app.router.add_get("/", roulette_index)
    app.router.add_get("/index.html", roulette_index)
    app.router.add_get("/roulette", roulette_index)
    app.router.add_get("/roulette-v7", roulette_index)
    app.router.add_get("/roulette-v8", roulette_index)
    app.router.add_get("/roulette-v9", roulette_index)
    app.router.add_get("/api/roulette/state", roulette_api)
    app.router.add_post("/api/roulette/spin", roulette_api)
    app.router.add_post("/api/roulette/mystery", roulette_api)
    app.router.add_post("/api/roulette/announce", roulette_api)
    app.router.add_post("/api/roulette/spin/{cells}", roulette_api)
    app.router.add_get("/roulette/assets/{filename}", roulette_asset)
    app.router.add_get("/roulette/bot-avatar", roulette_bot_avatar)
    app.router.add_get("/admin-roulette", admin_roulette_index)
    app.router.add_post("/api/admin-roulette/spin", admin_roulette_spin)
    app.router.add_get("/nft50", nft50_index)
    app.router.add_post("/api/nft50/spin", nft50_spin)
    app.router.add_static("/roulette/assets/", ROULETTE_WEB_DIR, show_index=False)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logger.info("Gift Chance roulette Mini App web server started on port %s", port)
    return runner

# Legacy ABUM Upgrader commands are retired; /upgrader now opens the roulette via gift_command.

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




@router.message()
async def last_comment_game_handler(message: Message):
    # Сначала обрабатываем команды и диалог с II-Abum, не затрагивая игровые механики.
    if await handle_ii_abum_message(message, bot, connect_db, is_admin):
        return
    # Игра работает только в группе обсуждений.
    if message.chat.type not in ("group", "supergroup"):
        return
    user = message.from_user
    if not user or user.is_bot or (message.text or "").lstrip().startswith("/"):
        return
    try:
        with connect_db() as db:
            update_streak_for_activity(db, user.id, today_utc())
    except Exception:
        logger.exception("Не удалось обновить серию активности")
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

    # Считаем обычные сообщения в группе обсуждений для Mystery Box-квеста.
    with connect_db() as db:
        update_mystery_quest_progress(db, user.id, "messages_500", 1)

    # Регистрируем username участника и проверяем персональные призы.
    register_user(user.id, user.username)

    # Администратор может назначить NFT конкретному игроку; объявление с фото
    # публикуется только после его следующего обычного сообщения в группе.
    pending_nft = None
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        pending_nft = db.execute(
            "SELECT id FROM pending_nft_activity_wins "
            "WHERE chat_id=? AND target_id=? AND status='pending' ORDER BY id DESC LIMIT 1",
            (message.chat.id,user.id),
        ).fetchone()
        if pending_nft:
            cur = db.execute(
                "UPDATE pending_nft_activity_wins SET status='completed',completed_at=? "
                "WHERE id=? AND status='pending'",
                (utc_timestamp_string(),pending_nft[0]),
            )
            if cur.rowcount != 1:
                pending_nft = None
        db.commit()

    if pending_nft:
        player = user.mention_html()
        caption = (
            "🎉 <b>ПОЗДРАВЛЯЕМ С ПОБЕДОЙ!</b>\\n\\n"
            f"👤 {player}\\n"
            "✨ Ты выиграл NFT за активность в чате!\\n"
            "🎲 Шанс выпадения — <b>0,5%</b>.\\n\\n"
            "⏳ Ожидай выдачу в течение <b>12 часов</b>."
        )
        image_file_id = None
        with connect_db() as db:
            row = db.execute(
                "SELECT value FROM settings WHERE key='nft_activity_image_file_id'"
            ).fetchone()
            image_file_id = row[0] if row else None
        try:
            if image_file_id:
                sent_nft = await bot.send_photo(
                    chat_id=message.chat.id, photo=image_file_id,
                    caption=caption, parse_mode=ParseMode.HTML,
                )
            else:
                sent_nft = await bot.send_photo(
                    chat_id=message.chat.id,
                    photo=FSInputFile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "Win_NFT.jpg")),
                    caption=caption, parse_mode=ParseMode.HTML,
                )
            await bot.pin_chat_message(
                chat_id=message.chat.id, message_id=sent_nft.message_id,
                disable_notification=True,
            )
            log_action("Опубликовано и закреплено объявление NFT за активность",target_id=user.id)
        except Exception:
            logger.exception("Не удалось опубликовать объявление NFT за активность")
            await message.answer("⚠️ Не удалось опубликовать объявление о NFT. Администратор проверит ситуацию.")

    pending_reward = None
    balance_shortfall = False
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        pending_reward = db.execute(
            "SELECT id, amount FROM pending_star_gifts "
            "WHERE chat_id=? AND status='pending' AND "
            "(target_id=? OR (target_id IS NULL AND lower(target_username)=?)) "
            "ORDER BY id DESC LIMIT 1",
            (message.chat.id, user.id, (user.username or "").lower())
        ).fetchone()
        if pending_reward:
            balance_row = db.execute(
                "SELECT value FROM settings WHERE key='bot_balance_stars'"
            ).fetchone()
            balance = int(balance_row[0]) if balance_row else 88536
            amount = int(pending_reward[1])
            if amount <= balance:
                cursor = db.execute(
                    "UPDATE pending_star_gifts SET target_id=?, status='completed', completed_at=? "
                    "WHERE id=? AND status='pending'",
                    (user.id, utc_timestamp_string(), pending_reward[0])
                )
                if cursor.rowcount == 1:
                    new_balance = balance - amount
                    db.execute(
                        "UPDATE settings SET value=? WHERE key='bot_balance_stars'",
                        (str(new_balance),),
                    )
                    db.execute(
                        "INSERT INTO star_wins(user_id,amount,source,status,created_at) "
                        "VALUES(?,?, 'send_gift','pending',?)",
                        (user.id, amount, utc_timestamp_string()),
                    )
                    db.commit()
                else:
                    db.rollback()
                    pending_reward = None
            else:
                db.rollback()
                pending_reward = None
                balance_shortfall = True
        else:
            db.rollback()
    if balance_shortfall:
        await message.answer("⚠️ Приз назначен, но на балансе бота сейчас недостаточно звёзд. Администратор проверит выдачу.")
    if pending_reward:
        await message.answer(
            f"🎉 <b>Поздравляем!</b>\\n\\n{user.mention_html()}, ты выиграл "
            f"<b>{pending_reward[1]} ⭐</b> за активность в чате! Приз записан, администратор выдаст звёзды вручную.",
            parse_mode=ParseMode.HTML
        )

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
                "⏳ 🔥 Игра «Последний комментарий»!\nУдержи свой комментарий ровно 3 минуты, чтобы победить.\nЕсли кто-то напишет раньше — отсчёт начнётся заново!"
            )
            # Не сохраняем устаревшую подсказку, если уже появился более новый комментарий.
            current = last_comment_tasks.get(chat_id)
            if current and current[0] == message.message_id:
                last_comment_bot_notice_ids[chat_id] = notice.message_id
            else:
                asyncio.create_task(_delete_last_comment_notice(chat_id, notice.message_id))
        except Exception:
            logger.exception("Не удалось отправить подсказку игры «Последний комментарий»")

async def main():
    global GAME_CHAT_ID
    migrate_database_to_persistent_storage()
    init_db()
    # One-time wallet grant explicitly requested by the owner; protected against duplicate deploys.
    grant_upgrader_stars_once("den_history", 10000, "den-history-10000-20261230")
    # Разовое продление активного еженедельного рейтинга до 29.12.2026 15:00 по Вильнюсу.
    # Не сбрасывает участников и не сокращает срок, если он уже установлен позже.
    target_weekly_end = datetime(2026, 12, 29, 15, 0, tzinfo=VILNIUS_TZ).astimezone(timezone.utc)
    with connect_db() as db:
        weekly_settings = dict(db.execute(
            "SELECT key,value FROM settings WHERE key IN "
            "('weekly_invites_status','weekly_invites_end')"
        ).fetchall())
        current_weekly_end = parse_referral_timestamp(weekly_settings.get("weekly_invites_end", ""))
        if (
            weekly_settings.get("weekly_invites_status") == "active"
            and current_weekly_end
            and current_weekly_end < target_weekly_end
        ):
            db.execute(
                "UPDATE settings SET value=? WHERE key='weekly_invites_end'",
                (target_weekly_end.isoformat(),),
            )
            logger.info("Еженедельный рейтинг приглашений продлён до %s (Вильнюс)", target_weekly_end)
    init_ii_abum_db(connect_db)
    GAME_CHAT_ID = await resolve_discussion_group_chat_id()
    if GAME_CHAT_ID is not None:
        with connect_db() as db:
            db.execute(
                "INSERT INTO known_group_chats(chat_id,last_seen_at) VALUES(?,CURRENT_TIMESTAMP) "
                "ON CONFLICT(chat_id) DO UPDATE SET last_seen_at=CURRENT_TIMESTAMP",
                (GAME_CHAT_ID,),
            )
    logger.info("Бот запущен")
    try:
        from aiogram.types import BotCommand, BotCommandScopeChat
        public_commands = [
            BotCommand(command="start", description="Инструкция и правила"),
            BotCommand(command="profile", description="Мой профиль и статистика"),
            BotCommand(command="invite", description="Личная ссылка и билеты"),
            BotCommand(command="weekly_invites", description="Еженедельный рейтинг приглашений"),
            BotCommand(command="remove_invites", description="Корректировка недельного топа (админ)"),
            BotCommand(command="gift", description="Рулетка за билет"),
            BotCommand(command="streak", description="Серия активности"),
            BotCommand(command="roulette", description="Открыть рулетку подарков"),
            BotCommand(command="stats", description="Статистика"),
            BotCommand(command="gifts", description="Шансы подарков"),
            BotCommand(command="report", description="Жалоба или обжалование"),
            BotCommand(command="cancel", description="Отменить обращение"),
        ]
        await bot.set_my_commands(public_commands)
        admin_commands = public_commands + [
            BotCommand(command="invite_on", description="Включить приглашения"),
            BotCommand(command="invite_off", description="Отключить приглашения и отозвать ссылки"),
            BotCommand(command="admin", description="Панель управления"),
            BotCommand(command="admins", description="Команды управления и события"),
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
            BotCommand(command="addmod", description="Назначить модератора"),
            BotCommand(command="removemod", description="Снять модератора"),
            BotCommand(command="send_gift", description="Назначить приз 100–1000 ⭐"),
            BotCommand(command="gift_win", description="Назначить NFT за активность"),
            BotCommand(command="nftroulette", description="NFT в следующей прокрутке /gift"),
            BotCommand(command="admin_roulette", description="Админская рулетка 70/20/10"),
            BotCommand(command="nft50", description="Админская NFT-рулетка 50/50"),
            BotCommand(command="nft_roulette", description="Рулетка участников за NFT"),
            BotCommand(command="roulette_on", description="Включить рулетку"),
            BotCommand(command="roulette_off", description="Выключить рулетку"),
            BotCommand(command="mystery_add", description="Выдать попытки Mystery Box (владелец)"),
            BotCommand(command="set_nft_image", description="Установить картинку NFT"),
            BotCommand(command="send_gifts", description="Шуточный выигрыш ничего"),
            BotCommand(command="send_giftss", description="Шуточный выигрыш 1 звезды"),
            BotCommand(command="send_giftsss", description="Шуточный выигрыш уникальной мишки"),
            BotCommand(command="sendd_gift", description="Запустить рулетку звёзд"),
            BotCommand(command="sendd_gift500", description="Рулетка 100–500 звёзд"),
            BotCommand(command="sendd_gift10000", description="Рулетка 5 000–10 000 звёзд"),
            BotCommand(command="stars_paid", description="Отметить звёзды как выданные"),
            BotCommand(command="event_x2", description="Запустить X2 билетов"),
            BotCommand(command="weekly_invites_start", description="Запустить рейтинг приглашений на 7 дней"),
            BotCommand(command="random_interval", description="Интервал случайных подарков"),
            BotCommand(command="fakecontest", description="Фейковый бесконечный отсчёт конкурса"),
            BotCommand(command="contest", description="Создать конкурс по фото"),
            BotCommand(command="contests", description="Список конкурсов"),
            BotCommand(command="contest_cancel", description="Отменить конкурс"),
            BotCommand(command="contest_reroll", description="Перевыбрать победителя"),
            BotCommand(command="contest_finish", description="Завершить конкурс сейчас"),
            BotCommand(command="contest_check", description="Посмотреть скриншот участника"),
            BotCommand(command="contest_settings", description="Настройки конкурсов"),
            BotCommand(command="contest_sub_on", description="Включить обязательную подписку"),
            BotCommand(command="contest_sub_off", description="Выключить обязательную подписку"),
            BotCommand(command="contest_captcha_on", description="Включить капчу"),
            BotCommand(command="contest_captcha_off", description="Выключить капчу"),
            BotCommand(command="contest_recheck5_on", description="Проверять подписку через 5 минут"),
            BotCommand(command="contest_recheck5_off", description="Отключить проверку через 5 минут"),
        ]
        for manager_id in {ADMIN_ID, OWNER_ID}:
            try:
                await bot.set_my_commands(admin_commands, scope=BotCommandScopeChat(chat_id=manager_id))
            except Exception:
                logger.exception("Не удалось установить меню администратора для %s", manager_id)
        owner_admin_commands = admin_commands + [
            BotCommand(command="upadmin", description="Команды управления апгрейдером"),
            BotCommand(command="upstars", description="Выдать звёзды апгрейдера"),
            BotCommand(command="upgift", description="Выдать подарок апгрейдера"),
            BotCommand(command="upgifts", description="Список подарков апгрейдера"),
            BotCommand(command="uppromo", description="Создать промокод апгрейдера"),
            BotCommand(command="uppromos", description="Список промокодов апгрейдера"),
            BotCommand(command="upclaims", description="Заявки на выдачу NFT"),
            BotCommand(command="upclaim_done", description="Отметить NFT выданной"),
            BotCommand(command="upclaim_reject", description="Отклонить и вернуть NFT"),
            BotCommand(command="upprice", description="Изменить цену NFT апгрейдера"),
        ]
        for owner_id in UPGRADER_OWNER_IDS:
            try:
                await bot.set_my_commands(owner_admin_commands, scope=BotCommandScopeChat(chat_id=owner_id))
            except Exception:
                logger.exception("Не удалось установить меню апгрейдера для владельца %s", owner_id)
        if GAME_CHAT_ID is not None:
            from aiogram.types import BotCommandScopeChatMember
            for manager_id in {ADMIN_ID, OWNER_ID}:
                try:
                    await bot.set_my_commands(
                        public_commands + [
                            BotCommand(command="nft50", description="Админская NFT-рулетка 50/50"),
                            BotCommand(command="admin_roulette", description="Админская рулетка 70/20/10"),
                        ],
                        scope=BotCommandScopeChatMember(chat_id=GAME_CHAT_ID, user_id=manager_id),
                    )
                except Exception:
                    logger.exception("Не удалось установить меню NFT-рулетки в группе для %s", manager_id)
            # The upgrader owner accounts also need their private admin command menu
            # inside the game group; never publish these commands to all members.
            for owner_id in UPGRADER_OWNER_IDS:
                try:
                    await bot.set_my_commands(
                        owner_admin_commands,
                        scope=BotCommandScopeChatMember(chat_id=GAME_CHAT_ID, user_id=owner_id),
                    )
                    logger.info("Меню команд апгрейдера установлено в игровом чате для владельца %s", owner_id)
                except Exception:
                    logger.exception("Не удалось установить меню апгрейдера в группе для владельца %s", owner_id)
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
    contest_task = asyncio.create_task(contest_scheduler())
    weekly_invites_task = asyncio.create_task(weekly_invites_scheduler())
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        weekend_task.cancel()
        try:
            await weekend_task
        except asyncio.CancelledError:
            pass
        contest_task.cancel()
        try:
            await contest_task
        except asyncio.CancelledError:
            pass
        weekly_invites_task.cancel()
        try:
            await weekly_invites_task
        except asyncio.CancelledError:
            pass
        await web_runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())