"""Server-owned ABUM Upgrader catalog, quotes, inventory, and API."""

from contextlib import contextmanager
import hashlib
import hmac
import json
import math
import random
import re
import secrets
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web


RARITY_DEFAULTS = {
    "common": 1.0,
    "rare": 0.8,
    "epic": 0.6,
    "legendary": 0.4,
    "nft": 0.25,
}
DEFAULT_BASE_FACTOR = 0.90
MAX_CHANCE = 0.95
QUOTE_TTL_SECONDS = 300
KEY_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")


class UpgraderError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def calculate_upgrade_chance(source_value, target_value, base_factor, rarity_multiplier):
    values = (source_value, target_value, base_factor, rarity_multiplier)
    try:
        source_value, target_value, base_factor, rarity_multiplier = map(float, values)
    except (TypeError, ValueError):
        raise UpgraderError("Не настроены значения предметов или параметры шанса.")
    if not all(math.isfinite(value) for value in (
        source_value, target_value, base_factor, rarity_multiplier
    )):
        raise UpgraderError("Не настроены значения предметов или параметры шанса.")
    if source_value <= 0 or target_value <= source_value:
        raise UpgraderError("Цель должна стоить больше исходного предмета.")
    if base_factor < 0 or rarity_multiplier < 0:
        raise UpgraderError("Множители шанса не могут быть отрицательными.")
    chance = (source_value / target_value) * base_factor * rarity_multiplier
    return min(MAX_CHANCE, max(0.0, chance))


def format_chance_percent(chance):
    return f"{float(chance) * 100:.8f}".rstrip("0").rstrip(".") + "%"


def verify_webapp_init_data(init_data, bot_token, now=None, max_age_seconds=86400):
    """Validate Telegram Web App initData without logging its contents."""
    if not isinstance(init_data, str) or not init_data or not bot_token:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        if len(pairs) != len({key for key, _ in pairs}):
            return None
        data = dict(pairs)
        received_hash = data.pop("hash", None)
        if not received_hash or not re.fullmatch(r"[0-9a-fA-F]{64}", received_hash):
            return None
        check_string = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
        secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
        expected_hash = hmac.new(secret, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_hash, received_hash):
            return None
        auth_date = int(data["auth_date"])
        now = int(time.time()) if now is None else int(now)
        if auth_date > now + 60 or now - auth_date > max_age_seconds:
            return None
        user = json.loads(data["user"])
        if not isinstance(user, dict) or isinstance(user.get("id"), bool):
            return None
        if int(user["id"]) <= 0:
            return None
        user["id"] = int(user["id"])
        return user
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def initialize_upgrader_schema(db, gift_defaults=()):
    """Additive, repeatable Upgrader schema setup; existing rows are never reset."""
    statements = (
        """CREATE TABLE IF NOT EXISTS upgrader_inventory (
            user_id INTEGER NOT NULL,
            gift_key TEXT NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, gift_key)
        )""",
        """CREATE TABLE IF NOT EXISTS upgrader_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            source_key TEXT NOT NULL,
            target_key TEXT NOT NULL,
            chance REAL NOT NULL,
            won INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS upgrader_claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            gift_key TEXT NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS upgrader_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS upgrader_catalog (
            gift_key TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            emoji TEXT NOT NULL DEFAULT '',
            image_url TEXT NOT NULL DEFAULT '',
            value_stars REAL,
            rarity TEXT,
            enabled INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS upgrader_quotes (
            quote_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            source_key TEXT NOT NULL,
            target_key TEXT NOT NULL,
            source_value REAL NOT NULL,
            target_value REAL NOT NULL,
            target_rarity TEXT NOT NULL,
            rarity_multiplier REAL NOT NULL,
            base_factor REAL NOT NULL,
            chance REAL NOT NULL,
            created_at REAL NOT NULL,
            used_request_id TEXT
        )""",
        """CREATE TABLE IF NOT EXISTS upgrader_idempotency (
            request_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            response_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
    )
    for statement in statements:
        db.execute(statement)

    db.execute(
        "CREATE INDEX IF NOT EXISTS upgrader_attempts_user_recent "
        "ON upgrader_attempts(user_id, id DESC)"
    )

    # Copy legacy feature flags only when the dedicated Upgrader setting is absent.
    for old_key, new_key in (
        ("upgrader_enabled", "enabled"),
        ("upgrader_losses_only", "losses_only"),
    ):
        try:
            old = db.execute(
                "SELECT value FROM settings WHERE key=?", (old_key,)
            ).fetchone()
        except sqlite3.OperationalError:
            old = None
        if old:
            db.execute(
                "INSERT OR IGNORE INTO upgrader_settings(key, value) VALUES (?, ?)",
                (new_key, old[0]),
            )

    defaults = {"enabled": "0", "losses_only": "0", "chance_base_factor": "0.90"}
    defaults.update({
        f"rarity_multiplier_{rarity}": str(value)
        for rarity, value in RARITY_DEFAULTS.items()
    })
    for key, value in defaults.items():
        db.execute(
            "INSERT OR IGNORE INTO upgrader_settings(key, value) VALUES (?, ?)",
            (key, value),
        )

    # Seed legacy display metadata only. Prices are deliberately left unset and
    # targets disabled until an administrator configures them.
    for gift_key, gift_name, _weight, is_rare in gift_defaults:
        emoji, separator, display_name = str(gift_name).partition(" ")
        if not separator:
            emoji, display_name = "", str(gift_name)
        rarity = "nft" if gift_key == "nft" else ("rare" if is_rare else "common")
        db.execute(
            """INSERT OR IGNORE INTO upgrader_catalog
               (gift_key, name, emoji, value_stars, rarity, enabled)
               VALUES (?, ?, ?, NULL, ?, 0)""",
            (gift_key, display_name, emoji, rarity),
        )


class UpgraderService:
    def __init__(self, db_path, bot_token, random_func=None):
        self.db_path = str(db_path)
        self.bot_token = bot_token
        self.random_func = random_func or random.random

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _setting(db, key, default):
        row = db.execute(
            "SELECT value FROM upgrader_settings WHERE key=?", (key,)
        ).fetchone()
        return row["value"] if row else default

    def _base_factor(self, db):
        return self._nonnegative_setting(db, "chance_base_factor", DEFAULT_BASE_FACTOR)

    def _rarity_multiplier(self, db, rarity):
        default = RARITY_DEFAULTS.get(rarity)
        if default is None:
            raise UpgraderError("У предмета не настроена допустимая редкость.")
        return self._nonnegative_setting(
            db, f"rarity_multiplier_{rarity}", default
        )

    def _nonnegative_setting(self, db, key, default):
        raw = self._setting(db, key, str(default))
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise UpgraderError("Некорректная настройка шанса.", 500)
        if not math.isfinite(value) or value < 0:
            raise UpgraderError("Некорректная настройка шанса.", 500)
        return value

    @staticmethod
    def _catalog_row(db, key):
        row = db.execute(
            "SELECT gift_key,name,emoji,image_url,value_stars,rarity,enabled "
            "FROM upgrader_catalog WHERE gift_key=?",
            (key,),
        ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _valid_item(item):
        if not item or item["rarity"] not in RARITY_DEFAULTS:
            return False
        try:
            value = float(item["value_stars"])
        except (TypeError, ValueError):
            return False
        return math.isfinite(value) and value > 0

    def state(self, user):
        user_id = int(user["id"])
        with self._db() as db:
            inventory_rows = db.execute(
                """SELECT i.gift_key, i.quantity, c.name, c.emoji, c.image_url,
                          c.value_stars, c.rarity
                   FROM upgrader_inventory i
                   LEFT JOIN upgrader_catalog c ON c.gift_key=i.gift_key
                   WHERE i.user_id=? AND i.quantity>0
                   ORDER BY COALESCE(c.name, i.gift_key), i.gift_key""",
                (user_id,),
            ).fetchall()
            catalog_rows = db.execute(
                """SELECT gift_key,name,emoji,image_url,value_stars,rarity,enabled
                   FROM upgrader_catalog ORDER BY name, gift_key"""
            ).fetchall()
            history_rows = db.execute(
                """SELECT a.source_key,a.target_key,a.chance,a.won,a.created_at,
                          s.name AS source_name,t.name AS target_name
                   FROM upgrader_attempts a
                   LEFT JOIN upgrader_catalog s ON s.gift_key=a.source_key
                   LEFT JOIN upgrader_catalog t ON t.gift_key=a.target_key
                   WHERE a.user_id=? ORDER BY a.id DESC LIMIT 30""",
                (user_id,),
            ).fetchall()
            claims = db.execute(
                """SELECT id,gift_key,quantity,status,created_at
                   FROM upgrader_claims WHERE user_id=?
                   ORDER BY id DESC LIMIT 10""",
                (user_id,),
            ).fetchall()
            enabled = self._setting(db, "enabled", "0") == "1"
            base_factor = self._base_factor(db)
            multipliers = {
                rarity: self._rarity_multiplier(db, rarity)
                for rarity in RARITY_DEFAULTS
            }

        catalog = [dict(row) for row in catalog_rows]
        inventory = [
            {
                "key": row["gift_key"],
                "quantity": row["quantity"],
                "name": row["name"] or row["gift_key"],
                "emoji": row["emoji"] or "🎁",
                "image": row["image_url"] or "",
                "value": row["value_stars"],
                "rarity": row["rarity"],
            }
            for row in inventory_rows
        ]
        history = [
            {
                "source": row["source_key"],
                "target": row["target_key"],
                "sourceName": row["source_name"] or row["source_key"],
                "targetName": row["target_name"] or row["target_key"],
                "chance": row["chance"],
                "chancePercent": format_chance_percent(row["chance"]),
                "won": bool(row["won"]),
                "date": row["created_at"],
            }
            for row in history_rows
        ]
        return {
            "user": {
                "id": user_id,
                "name": " ".join(
                    part for part in (user.get("first_name"), user.get("last_name"))
                    if part
                ) or user.get("username") or "Игрок",
            },
            "enabled": enabled,
            "catalog": catalog,
            "inventory": inventory,
            "history": history,
            "claims": [dict(row) for row in claims],
            "baseFactor": base_factor,
            "rarityMultipliers": multipliers,
        }

    def create_quote(self, user_id, source_key, target_key):
        if not KEY_PATTERN.fullmatch(str(source_key)) or not KEY_PATTERN.fullmatch(str(target_key)):
            raise UpgraderError("Выбери предметы из каталога.")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if self._setting(db, "enabled", "0") != "1":
                raise UpgraderError("Апгрейдер временно отключён.", 403)
            source = self._catalog_row(db, source_key)
            target = self._catalog_row(db, target_key)
            if not self._valid_item(source):
                raise UpgraderError("Исходный предмет ещё не настроен.")
            if not self._valid_item(target) or int(target["enabled"]) != 1:
                raise UpgraderError("Эта цель недоступна или ещё не настроена.")
            source_value = float(source["value_stars"])
            target_value = float(target["value_stars"])
            if target_value <= source_value:
                raise UpgraderError("Цель должна стоить больше исходного предмета.")
            inventory = db.execute(
                "SELECT quantity FROM upgrader_inventory WHERE user_id=? AND gift_key=?",
                (user_id, source_key),
            ).fetchone()
            if not inventory or inventory["quantity"] < 1:
                raise UpgraderError("Недостаточно предметов в инвентаре.", 409)
            base_factor = self._base_factor(db)
            rarity_multiplier = self._rarity_multiplier(db, target["rarity"])
            chance = calculate_upgrade_chance(
                source_value, target_value, base_factor, rarity_multiplier
            )
            quote_id = secrets.token_urlsafe(24)
            now = time.time()
            db.execute(
                """INSERT INTO upgrader_quotes
                   (quote_id,user_id,source_key,target_key,source_value,target_value,
                    target_rarity,rarity_multiplier,base_factor,chance,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    quote_id, user_id, source_key, target_key, source_value,
                    target_value, target["rarity"], rarity_multiplier, base_factor,
                    chance, now,
                ),
            )
        return {
            "quoteId": quote_id,
            "source": {"key": source_key, "name": source["name"], "value": source_value},
            "target": {
                "key": target_key,
                "name": target["name"],
                "value": target_value,
                "rarity": target["rarity"],
            },
            "chance": chance,
            "chancePercent": format_chance_percent(chance),
            "expiresIn": QUOTE_TTL_SECONDS,
        }

    def upgrade(self, user_id, quote_id, request_id):
        if not isinstance(request_id, str) or not 8 <= len(request_id) <= 128:
            raise UpgraderError("Некорректный идентификатор попытки.")
        if not isinstance(quote_id, str) or not 20 <= len(quote_id) <= 128:
            raise UpgraderError("Обнови шанс перед запуском апгрейда.")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT user_id,response_json FROM upgrader_idempotency WHERE request_id=?",
                (request_id,),
            ).fetchone()
            if prior:
                if prior["user_id"] != user_id:
                    raise UpgraderError("Идентификатор попытки уже использован.", 409)
                return json.loads(prior["response_json"])

            quote = db.execute(
                "SELECT * FROM upgrader_quotes WHERE quote_id=? AND user_id=?",
                (quote_id, user_id),
            ).fetchone()
            if not quote:
                raise UpgraderError("Шанс устарел. Обнови выбор и попробуй снова.", 409)
            if quote["used_request_id"]:
                raise UpgraderError("Этот расчёт уже использован. Обнови шанс.", 409)
            if time.time() - quote["created_at"] > QUOTE_TTL_SECONDS:
                raise UpgraderError("Шанс устарел. Обнови выбор и попробуй снова.", 409)
            if self._setting(db, "enabled", "0") != "1":
                raise UpgraderError("Апгрейдер временно отключён.", 403)

            source = self._catalog_row(db, quote["source_key"])
            target = self._catalog_row(db, quote["target_key"])
            if (
                not self._valid_item(source)
                or not self._valid_item(target)
                or int(target["enabled"]) != 1
            ):
                raise UpgraderError("Каталог изменился. Обнови выбор.", 409)
            base_factor = self._base_factor(db)
            multiplier = self._rarity_multiplier(db, target["rarity"])
            if (
                float(source["value_stars"]) != quote["source_value"]
                or float(target["value_stars"]) != quote["target_value"]
                or target["rarity"] != quote["target_rarity"]
                or multiplier != quote["rarity_multiplier"]
                or base_factor != quote["base_factor"]
            ):
                raise UpgraderError("Настройки изменились. Проверь новый шанс.", 409)
            chance = calculate_upgrade_chance(
                source["value_stars"], target["value_stars"], base_factor, multiplier
            )
            if chance != quote["chance"]:
                raise UpgraderError("Настройки изменились. Проверь новый шанс.", 409)

            consumed = db.execute(
                """UPDATE upgrader_inventory SET quantity=quantity-1
                   WHERE user_id=? AND gift_key=? AND quantity>0""",
                (user_id, quote["source_key"]),
            )
            if consumed.rowcount != 1:
                raise UpgraderError("Недостаточно предметов в инвентаре.", 409)

            won = self.random_func() < chance
            if won:
                db.execute(
                    """INSERT INTO upgrader_inventory(user_id,gift_key,quantity)
                       VALUES(?,?,1)
                       ON CONFLICT(user_id,gift_key)
                       DO UPDATE SET quantity=upgrader_inventory.quantity+1""",
                    (user_id, quote["target_key"]),
                )
            db.execute(
                """INSERT INTO upgrader_attempts
                   (user_id,source_key,target_key,chance,won,created_at)
                   VALUES(?,?,?,?,?,CURRENT_TIMESTAMP)""",
                (user_id, quote["source_key"], quote["target_key"], chance, int(won)),
            )
            source_after = db.execute(
                "SELECT quantity FROM upgrader_inventory WHERE user_id=? AND gift_key=?",
                (user_id, quote["source_key"]),
            ).fetchone()
            target_after = db.execute(
                "SELECT quantity FROM upgrader_inventory WHERE user_id=? AND gift_key=?",
                (user_id, quote["target_key"]),
            ).fetchone()
            response = {
                "won": won,
                "chance": chance,
                "chancePercent": format_chance_percent(chance),
                "source": quote["source_key"],
                "sourceName": source["name"],
                "target": quote["target_key"],
                "targetName": target["name"],
                "sourceConsumed": True,
                "targetAwarded": 1 if won else 0,
                "sourceRemaining": source_after["quantity"] if source_after else 0,
                "targetQuantity": target_after["quantity"] if target_after else 0,
                "result": (
                    "Успех: исходный предмет списан, целевой предмет начислен."
                    if won else
                    "Неудача: исходный предмет списан, целевой предмет не начислен."
                ),
            }
            db.execute(
                "UPDATE upgrader_quotes SET used_request_id=? WHERE quote_id=?",
                (request_id, quote_id),
            )
            db.execute(
                """INSERT INTO upgrader_idempotency(request_id,user_id,response_json)
                   VALUES(?,?,?)""",
                (request_id, user_id, json.dumps(response, ensure_ascii=False)),
            )
        return response

    def claim_inventory(self, user_id):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT id FROM upgrader_claims WHERE user_id=? AND status='pending' LIMIT 1",
                (user_id,),
            ).fetchone()
            if existing:
                raise UpgraderError("У тебя уже есть заявка на проверке.", 409)
            inventory = db.execute(
                "SELECT gift_key,quantity FROM upgrader_inventory "
                "WHERE user_id=? AND quantity>0",
                (user_id,),
            ).fetchall()
            if not inventory:
                raise UpgraderError("Инвентарь пуст.", 400)
            for item in inventory:
                db.execute(
                    """INSERT INTO upgrader_claims
                       (user_id,gift_key,quantity,status,created_at)
                       VALUES(?,?,?,'pending',CURRENT_TIMESTAMP)""",
                    (user_id, item["gift_key"], item["quantity"]),
                )
                db.execute(
                    "UPDATE upgrader_inventory SET quantity=0 WHERE user_id=? AND gift_key=?",
                    (user_id, item["gift_key"]),
                )
        return {"ok": True, "message": "Заявка отправлена владельцу на ручную проверку."}


def create_upgrader_app(db_path, bot_token, static_dir, random_func=None):
    service = UpgraderService(db_path, bot_token, random_func=random_func)
    static_dir = Path(static_dir)
    app = web.Application(client_max_size=16 * 1024)
    app["upgrader_service"] = service

    async def index(_request):
        return web.FileResponse(static_dir / "index.html")

    async def static_file(request):
        filename = request.match_info["filename"]
        if filename not in {"app.js", "style.css"}:
            raise web.HTTPNotFound()
        return web.FileResponse(static_dir / filename)

    def authenticated_user(request):
        user = verify_webapp_init_data(
            request.headers.get("X-Telegram-Init-Data", ""),
            service.bot_token,
        )
        if not user:
            raise UpgraderError("Открой мини-приложение через Telegram-бота.", 401)
        return user

    async def get_state(request):
        try:
            return web.json_response(service.state(authenticated_user(request)))
        except UpgraderError as exc:
            return web.json_response({"error": str(exc)}, status=exc.status)

    async def post_quote(request):
        try:
            user = authenticated_user(request)
            payload = await request.json()
            quote = service.create_quote(
                user["id"], payload.get("source"), payload.get("target")
            )
            return web.json_response(quote)
        except UpgraderError as exc:
            return web.json_response({"error": str(exc)}, status=exc.status)
        except (json.JSONDecodeError, AttributeError, TypeError):
            return web.json_response({"error": "Некорректный запрос."}, status=400)

    async def post_upgrade(request):
        try:
            user = authenticated_user(request)
            payload = await request.json()
            result = service.upgrade(
                user["id"], payload.get("quoteId"), payload.get("requestId")
            )
            return web.json_response(result)
        except UpgraderError as exc:
            return web.json_response({"error": str(exc)}, status=exc.status)
        except (json.JSONDecodeError, AttributeError, TypeError):
            return web.json_response({"error": "Некорректный запрос."}, status=400)

    async def post_claim(request):
        try:
            user = authenticated_user(request)
            return web.json_response(service.claim_inventory(user["id"]))
        except UpgraderError as exc:
            return web.json_response({"error": str(exc)}, status=exc.status)

    app.router.add_get("/", index)
    app.router.add_get("/style.css", static_file)
    app.router.add_get("/app.js", static_file)
    app.router.add_get("/api/state", get_state)
    app.router.add_post("/api/quote", post_quote)
    app.router.add_post("/api/upgrade", post_upgrade)
    app.router.add_post("/api/claim", post_claim)
    return app


async def start_upgrader_web_server(db_path, bot_token, static_dir):
    app = create_upgrader_app(db_path, bot_token, static_dir)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(__import__("os").getenv("PORT", "8080"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    return runner
