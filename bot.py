import os
import json
import time
import sqlite3
import asyncio
import threading
import logging
import signal
from typing import Dict, Any, Optional, List, Tuple
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests
from telegram import (
    Update,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# ==============================================================================
# CONFIGURATION & STYLING
# ==============================================================================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("NameCloneBot")

MAIN_BOT_TOKEN = os.getenv("BOT_TOKEN", "9197463504:AAHZhBy0Vma-jvWnkavsam4NIEY2hwr2G8I").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "7276206449"))
DB_PATH = os.getenv("DB_PATH", "bot_database.sqlite")
PORT = int(os.getenv("PORT", "10000"))

API_BASE_URL = os.getenv("API_BASE_URL", "https://dev.gajarbotol.site/api/tg_to_num/index.php").strip()
API_KEY = os.getenv("API_KEY", "BMTOWN_87325bc550968d731762a6f05b3a9dcd").strip()
DEFAULT_DEVELOPER = "@Unknown_BMT"
DAILY_REWARD_COOLDOWN_SECONDS = 24 * 3600

# Custom premium emoji IDs provided by user
EMOJI_IDS: Dict[str, str] = {
    "welcome": "6100639476441161711",
    "search": "6337010179783007229",
    "points": "6336894825551371014",
    "protect": "6336816932024491505",
    "refer": "6336608037700115865",
    "daily": "6336862179504954500",
    "support": "6334678278829252492",
    "clone": "6336857218817728795",
    "admin": "6334681658968513467",
    "clone_admin": "6336866435817545002",
    "users": "6336878444546105899",
    "stats": "6336750437340816001",
    "broadcast": "6336698133229082903",
    "ban": "6337055242579876765",
    "unban": "6336861449360514102",
    "maint": "6336813951317187443",
    "channel": "6336781331040577785",
    "logs": "6336580455420141312",
    "dev": "6336861037043654967",
    "success": "6336910583786383660",
    "error": "6337033209397649451",
    "loading": "6336580975111184057",
    "globe": "6336662472115626382",
    "id": "6336886055228153516",
    "name": "6336856849450540332",
}

# Valid single emoji fallback required by <tg-emoji> and non-premium clone bots
EMOJI_FALLBACK: Dict[str, str] = {
    "welcome": "✨",
    "search": "🔍",
    "points": "💎",
    "protect": "🛡️",
    "refer": "🎁",
    "daily": "🌟",
    "support": "🎧",
    "clone": "🤖",
    "admin": "👑",
    "clone_admin": "⚙️",
    "users": "👥",
    "stats": "📊",
    "broadcast": "📢",
    "ban": "🚫",
    "unban": "✅",
    "maint": "🛠️",
    "channel": "📡",
    "logs": "🗂️",
    "dev": "👨‍💻",
    "success": "⚡",
    "error": "❌",
    "loading": "⏳",
    "globe": "🌐",
    "id": "🆔",
    "name": "🪪",
}

RUNNING_APPS: Dict[str, Application] = {}
BOT_HAS_PREMIUM: Dict[str, bool] = {}
_CLONE_START_LOCK = threading.Lock()
_SHUTDOWN_EVENT: Optional[asyncio.Event] = None
_MAIN_LOOP: Optional[asyncio.AbstractEventLoop] = None


def escape_html(val: Any) -> str:
    """Safely escape HTML characters for Telegram HTML parse mode."""
    s = str(val if val is not None else "")
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _uses_custom_emoji(bot_id: str) -> bool:
    """
    Main bot uses custom premium emojis.
    Clone bots use custom premium emojis only if premium/owner condition holds;
    otherwise normal emoji fallback is used smoothly.
    """
    if bot_id == "MAIN":
        return True
    return BOT_HAS_PREMIUM.get(bot_id, False)


def p_emoji(key: str, bot_id: str = "MAIN") -> str:
    """Return custom <tg-emoji> for premium/main bot or normal emoji fallback for non-premium clone."""
    fb = EMOJI_FALLBACK.get(key, "✨")
    if not _uses_custom_emoji(bot_id):
        return fb
    eid = EMOJI_IDS.get(key, "")
    if eid and eid.isdigit():
        return f'<tg-emoji emoji-id="{eid}">{fb}</tg-emoji>'
    return fb


def make_key_btn(label: str, key: str, style: str = "primary", bot_id: str = "MAIN") -> KeyboardButton:
    """Create a Reply KeyboardButton with custom emoji on premium/main bot or normal emoji on non-premium clone."""
    fb = EMOJI_FALLBACK.get(key, "✨")
    use_custom = _uses_custom_emoji(bot_id)
    btn_text = label if use_custom else f"{fb} {label}"
    eid = EMOJI_IDS.get(key, "")
    extra_api: Dict[str, Any] = {}
    if style in ("primary", "success", "danger"):
        extra_api["style"] = style
    if use_custom and eid and eid.isdigit():
        extra_api["icon_custom_emoji_id"] = eid
    if extra_api:
        try:
            return KeyboardButton(text=btn_text, api_kwargs=extra_api)
        except TypeError:
            pass
    return KeyboardButton(text=btn_text)


def make_inline_btn(
    label: str,
    key: str,
    style: str = "primary",
    url: Optional[str] = None,
    callback_data: Optional[str] = None,
    bot_id: str = "MAIN",
) -> InlineKeyboardButton:
    """Create an InlineKeyboardButton with custom emoji on premium/main bot or normal emoji on non-premium clone."""
    fb = EMOJI_FALLBACK.get(key, "✨")
    use_custom = _uses_custom_emoji(bot_id)
    btn_text = label if use_custom else f"{fb} {label}"
    eid = EMOJI_IDS.get(key, "")
    extra_api: Dict[str, Any] = {}
    if style in ("primary", "success", "danger"):
        extra_api["style"] = style
    if use_custom and eid and eid.isdigit():
        extra_api["icon_custom_emoji_id"] = eid

    kwargs: Dict[str, Any] = {"text": btn_text}
    if url:
        kwargs["url"] = url
    if callback_data:
        kwargs["callback_data"] = callback_data
    if extra_api:
        kwargs["api_kwargs"] = extra_api

    try:
        return InlineKeyboardButton(**kwargs)
    except TypeError:
        clean: Dict[str, Any] = {"text": btn_text}
        if url:
            clean["url"] = url
        if callback_data:
            clean["callback_data"] = callback_data
        return InlineKeyboardButton(**clean)


# ==============================================================================
# RENDER HEALTH SERVER
# ==============================================================================
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        pass


class ReusableHTTPServer(HTTPServer):
    allow_reuse_address = True


def start_health_server():
    try:
        server = ReusableHTTPServer(("0.0.0.0", PORT), HealthHandler)
    except OSError as e:
        logger.warning(f"Health server port {PORT} busy or unavailable ({e}); continuing bot startup.")
        return

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info(f"Health server listening on port {PORT}")


# ==============================================================================
# DATABASE LAYER (SQLITE)
# ==============================================================================
class Database:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.Lock()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self.lock, self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER NOT NULL,
                    bot_id TEXT NOT NULL DEFAULT 'MAIN',
                    username TEXT,
                    first_name TEXT,
                    points INTEGER NOT NULL DEFAULT 0,
                    referred_by INTEGER,
                    is_banned INTEGER NOT NULL DEFAULT 0,
                    last_daily_claim INTEGER NOT NULL DEFAULT 0,
                    joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, bot_id)
                );

                CREATE TABLE IF NOT EXISTS protected_ids (
                    chat_id TEXT PRIMARY KEY,
                    owner_user_id INTEGER NOT NULL,
                    bot_id TEXT NOT NULL DEFAULT 'MAIN',
                    protected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS admins (
                    user_id INTEGER PRIMARY KEY,
                    added_by INTEGER,
                    added_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS force_channels (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel_ref TEXT NOT NULL,
                    invite_link TEXT NOT NULL DEFAULT '',
                    scope TEXT NOT NULL DEFAULT 'MAIN',
                    UNIQUE(channel_ref, scope)
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS clones (
                    bot_id TEXT PRIMARY KEY,
                    bot_token TEXT NOT NULL UNIQUE,
                    bot_username TEXT NOT NULL,
                    owner_id INTEGER NOT NULL,
                    owner_username TEXT,
                    support_link TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );

                CREATE INDEX IF NOT EXISTS idx_users_bot_id ON users(bot_id);
                CREATE INDEX IF NOT EXISTS idx_users_banned ON users(user_id, is_banned);
                CREATE INDEX IF NOT EXISTS idx_force_channels_scope ON force_channels(scope);
                """
            )

            # Safe migrations for legacy SQLite files
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
            if "last_daily_claim" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN last_daily_claim INTEGER NOT NULL DEFAULT 0")

            p_cols = [r["name"] for r in conn.execute("PRAGMA table_info(protected_ids)").fetchall()]
            if "chat_id" not in p_cols:
                conn.execute("DROP TABLE IF EXISTS protected_ids")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS protected_ids (
                        chat_id TEXT PRIMARY KEY,
                        owner_user_id INTEGER NOT NULL,
                        bot_id TEXT NOT NULL DEFAULT 'MAIN',
                        protected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_protected_chat ON protected_ids(chat_id)")

            f_cols = [r["name"] for r in conn.execute("PRAGMA table_info(force_channels)").fetchall()]
            if "invite_link" not in f_cols:
                conn.execute("ALTER TABLE force_channels ADD COLUMN invite_link TEXT NOT NULL DEFAULT ''")

            defaults = {
                "search_cost": "1",
                "protect_cost": "10",
                "refer_points": "1",
                "daily_reward_points": "1",
                "maintenance": "0",
                "logs_channel": "",
                "support_link": f"https://t.me/{DEFAULT_DEVELOPER.lstrip('@')}",
                "clone_perm_users": "1",
                "clone_perm_stats": "1",
                "clone_perm_broadcast": "0",
                "clone_perm_points": "0",
                "clone_perm_ban": "0",
                "clone_perm_channel": "1",
                "clone_perm_support": "1",
            }
            for k, v in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (k, v),
                )
            conn.execute(
                "INSERT OR IGNORE INTO admins (user_id, added_by) VALUES (?, ?)",
                (OWNER_ID, OWNER_ID),
            )

    def get_setting(self, key: str, default: str = "") -> str:
        with self.lock, self._conn() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str):
        with self.lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def is_admin(self, user_id: int) -> bool:
        if user_id == OWNER_ID:
            return True
        with self.lock, self._conn() as conn:
            row = conn.execute("SELECT 1 FROM admins WHERE user_id = ?", (user_id,)).fetchone()
            return row is not None

    def add_admin(self, user_id: int, added_by: int):
        with self.lock, self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO admins (user_id, added_by) VALUES (?, ?)",
                (user_id, added_by),
            )

    def ensure_user(
        self,
        user_id: int,
        bot_id: str,
        username: Optional[str],
        first_name: Optional[str],
        referred_by: Optional[int] = None,
    ) -> bool:
        is_new = False
        with self.lock, self._conn() as conn:
            existing = conn.execute(
                "SELECT user_id FROM users WHERE user_id = ? AND bot_id = ?",
                (user_id, bot_id),
            ).fetchone()
            if not existing:
                is_new = True
                ref = referred_by if (referred_by and referred_by != user_id) else None
                conn.execute(
                    "INSERT INTO users (user_id, bot_id, username, first_name, points, referred_by) "
                    "VALUES (?, ?, ?, ?, 0, ?)",
                    (user_id, bot_id, username or "", first_name or "", ref),
                )
            else:
                conn.execute(
                    "UPDATE users SET username = ?, first_name = ? WHERE user_id = ? AND bot_id = ?",
                    (username or "", first_name or "", user_id, bot_id),
                )
        return is_new

    def get_user(self, user_id: int, bot_id: str) -> Optional[sqlite3.Row]:
        with self.lock, self._conn() as conn:
            return conn.execute(
                "SELECT * FROM users WHERE user_id = ? AND bot_id = ?",
                (user_id, bot_id),
            ).fetchone()

    def get_points(self, user_id: int, bot_id: str) -> int:
        row = self.get_user(user_id, bot_id)
        return int(row["points"]) if row else 0

    def add_points(self, user_id: int, bot_id: str, delta: int):
        with self.lock, self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO users (user_id, bot_id, points) VALUES (?, ?, 0)",
                (user_id, bot_id),
            )
            conn.execute(
                "UPDATE users SET points = MAX(0, points + ?) WHERE user_id = ? AND bot_id = ?",
                (delta, user_id, bot_id),
            )

    def claim_daily_reward(self, user_id: int, bot_id: str, reward_points: int) -> Tuple[bool, int]:
        now = int(time.time())
        with self.lock, self._conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO users (user_id, bot_id, points, last_daily_claim) VALUES (?, ?, 0, 0)",
                (user_id, bot_id),
            )
            row = conn.execute(
                "SELECT last_daily_claim FROM users WHERE user_id = ? AND bot_id = ?",
                (user_id, bot_id),
            ).fetchone()
            last_claim = int(row["last_daily_claim"]) if row and row["last_daily_claim"] else 0
            elapsed = now - last_claim
            if last_claim > 0 and elapsed < DAILY_REWARD_COOLDOWN_SECONDS:
                return False, DAILY_REWARD_COOLDOWN_SECONDS - elapsed

            conn.execute(
                "UPDATE users SET points = MAX(0, points + ?), last_daily_claim = ? "
                "WHERE user_id = ? AND bot_id = ?",
                (reward_points, now, user_id, bot_id),
            )
            return True, 0

    def set_ban(self, user_id: int, banned: bool):
        with self.lock, self._conn() as conn:
            val = 1 if banned else 0
            conn.execute(
                "INSERT OR IGNORE INTO users (user_id, bot_id, points, is_banned) VALUES (?, 'MAIN', 0, ?)",
                (user_id, val),
            )
            conn.execute("UPDATE users SET is_banned = ? WHERE user_id = ?", (val, user_id))

    def is_banned(self, user_id: int) -> bool:
        with self.lock, self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM users WHERE user_id = ? AND is_banned = 1 LIMIT 1",
                (user_id,),
            ).fetchone()
            return row is not None

    def is_protected(self, chat_id: str) -> bool:
        with self.lock, self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM protected_ids WHERE chat_id = ?",
                (chat_id.strip(),),
            ).fetchone()
            return row is not None

    def protect_chat_id(self, chat_id: str, owner_user_id: int, bot_id: str):
        with self.lock, self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO protected_ids (chat_id, owner_user_id, bot_id) VALUES (?, ?, ?)",
                (chat_id.strip(), owner_user_id, bot_id),
            )

    def add_force_channel(self, channel_ref: str, scope: str = "MAIN", invite_link: str = ""):
        clean = channel_ref.strip()
        clean_link = invite_link.strip()
        if not clean:
            return
        with self.lock, self._conn() as conn:
            if scope != "MAIN":
                conn.execute("DELETE FROM force_channels WHERE scope = ?", (scope,))
            conn.execute(
                "INSERT INTO force_channels (channel_ref, invite_link, scope) VALUES (?, ?, ?) "
                "ON CONFLICT(channel_ref, scope) DO UPDATE SET "
                "invite_link = CASE WHEN excluded.invite_link != '' THEN excluded.invite_link ELSE force_channels.invite_link END",
                (clean, clean_link, scope),
            )

    def remove_force_channel(self, channel_ref: str, scope: str = "MAIN"):
        with self.lock, self._conn() as conn:
            conn.execute(
                "DELETE FROM force_channels WHERE channel_ref = ? AND scope = ?",
                (channel_ref.strip(), scope),
            )

    def get_force_channels(self, scope: str = "MAIN") -> List[Tuple[str, str]]:
        with self.lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT channel_ref, invite_link FROM force_channels WHERE scope = ?",
                (scope,),
            ).fetchall()
            return [(str(r["channel_ref"]), str(r["invite_link"] or "")) for r in rows]

    def add_clone(
        self,
        bot_id: str,
        bot_token: str,
        bot_username: str,
        owner_id: int,
        owner_username: Optional[str],
    ):
        with self.lock, self._conn() as conn:
            existing = conn.execute("SELECT owner_id, support_link FROM clones WHERE bot_id = ?", (bot_id,)).fetchone()
            if existing and existing["owner_id"] != owner_id:
                raise ValueError("This clone bot already belongs to another user.")
            preserved_support = existing["support_link"] if existing else None
            conn.execute(
                "INSERT INTO clones (bot_id, bot_token, bot_username, owner_id, owner_username, support_link) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(bot_id) DO UPDATE SET "
                "bot_token = excluded.bot_token, "
                "bot_username = excluded.bot_username, "
                "owner_username = excluded.owner_username",
                (bot_id, bot_token, bot_username, owner_id, owner_username or "", preserved_support),
            )

    def set_clone_support_link(self, bot_id: str, link: str):
        with self.lock, self._conn() as conn:
            conn.execute(
                "UPDATE clones SET support_link = ? WHERE bot_id = ?",
                (link.strip(), bot_id),
            )

    def get_support_link(self, bot_id: str) -> str:
        default_link = self.get_setting("support_link", f"https://t.me/{DEFAULT_DEVELOPER.lstrip('@')}")
        if bot_id == "MAIN":
            return default_link
        clone = self.get_clone(bot_id)
        if clone and clone["support_link"]:
            return str(clone["support_link"]).strip()
        return default_link

    def get_clone(self, bot_id: str) -> Optional[sqlite3.Row]:
        with self.lock, self._conn() as conn:
            return conn.execute("SELECT * FROM clones WHERE bot_id = ?", (bot_id,)).fetchone()

    def get_all_clones(self) -> List[sqlite3.Row]:
        with self.lock, self._conn() as conn:
            return conn.execute("SELECT * FROM clones ORDER BY created_at DESC").fetchall()

    def count_bot_users(self, bot_id: str) -> int:
        with self.lock, self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM users WHERE bot_id = ?",
                (bot_id,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def get_bot_user_counts(self) -> List[sqlite3.Row]:
        with self.lock, self._conn() as conn:
            return conn.execute(
                "SELECT bot_id, COUNT(*) AS cnt FROM users GROUP BY bot_id ORDER BY bot_id ASC"
            ).fetchall()

    def get_users_by_bot(self, bot_id: str, limit: int = 30) -> List[sqlite3.Row]:
        with self.lock, self._conn() as conn:
            return conn.execute(
                "SELECT user_id, username, first_name, points, is_banned "
                "FROM users WHERE bot_id = ? ORDER BY joined_at DESC LIMIT ?",
                (bot_id, limit),
            ).fetchall()

    def get_all_recipients(self) -> List[Tuple[str, int]]:
        with self.lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT DISTINCT bot_id, user_id FROM users WHERE is_banned = 0"
            ).fetchall()
            return [(str(r["bot_id"]), int(r["user_id"])) for r in rows]

    def get_stats(self) -> Dict[str, int]:
        with self.lock, self._conn() as conn:
            total_users = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            main_users = conn.execute("SELECT COUNT(*) AS c FROM users WHERE bot_id = 'MAIN'").fetchone()["c"]
            clone_users = conn.execute("SELECT COUNT(*) AS c FROM users WHERE bot_id != 'MAIN'").fetchone()["c"]
            total_clones = conn.execute("SELECT COUNT(*) AS c FROM clones").fetchone()["c"]
            total_protected = conn.execute("SELECT COUNT(*) AS c FROM protected_ids").fetchone()["c"]
            return {
                "total_users": int(total_users or 0),
                "main_users": int(main_users or 0),
                "clone_users": int(clone_users or 0),
                "total_clones": int(total_clones or 0),
                "total_protected": int(total_protected or 0),
            }


db = Database(DB_PATH)


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


# ==============================================================================
# API CLIENT & DEMO RESPONSE PARSER (CHAT ID ONLY)
# ==============================================================================
def query_name_api(chat_id_query: str) -> Dict[str, Any]:
    params = {
        "key": API_KEY,
        "q": chat_id_query.strip(),
    }
    resp = requests.get(API_BASE_URL, params=params, timeout=20)
    resp.raise_for_status()
    try:
        parsed = resp.json()
        return parsed if isinstance(parsed, dict) else {"data": {"number": str(parsed)}}
    except ValueError:
        text_val = resp.text.strip()
        return {"data": {"number": text_val}} if text_val else {}


def extract_clean_result(
    api_data: Dict[str, Any],
    fallback_chat_id: str,
) -> Tuple[Optional[str], str, Optional[str], Optional[str]]:
    """
    Extracts (number_or_name, chat_id, country, country_code) from API response.
    Supports the demo API response structure:
    {"success": true, "data": {"user_id": "...", "number": "...", "country_code": "...", "country": "..."}}
    """
    if not isinstance(api_data, dict):
        return None, fallback_chat_id, None, None

    payload = api_data.get("data")
    if not isinstance(payload, dict):
        payload = api_data.get("result") if isinstance(api_data.get("result"), dict) else api_data

    found_val = None
    for key in ("number", "name", "phone", "full_name", "first_name"):
        v = payload.get(key)
        if v is not None and str(v).strip() != "":
            found_val = str(v).strip()
            break

    found_id = fallback_chat_id
    for id_key in ("user_id", "id", "chat_id"):
        iv = payload.get(id_key)
        if iv is not None and str(iv).strip() != "":
            found_id = str(iv).strip()
            break

    found_country = None
    for c_key in ("country", "location"):
        cv = payload.get(c_key)
        if cv is not None and str(cv).strip() != "":
            found_country = str(cv).strip()
            break

    found_cc = None
    for cc_key in ("country_code", "country_short"):
        ccv = payload.get(cc_key)
        if ccv is not None and str(ccv).strip() != "":
            found_cc = str(ccv).strip()
            break

    return found_val, found_id, found_country, found_cc


# ==============================================================================
# KEYBOARDS (ALL OPTIONS IN BOTTOM KEYBOARD)
# ==============================================================================
MENU_LABELS = {
    "search": "Sᴇᴀʀᴄʜ ID",
    "points": "Pᴏɪɴᴛs",
    "protect": "Pʀᴏᴛᴇᴄᴛ ID",
    "refer": "Rᴇꜰᴇʀ",
    "daily": "Dᴀɪʟʏ Rᴇᴡᴀʀᴅ",
    "support": "Sᴜᴘᴘᴏʀᴛ",
    "clone": "Cʟᴏɴᴇ Bᴏᴛ",
    "admin": "Aᴅᴍɪɴ Pᴀɴᴇʟ",
    "clone_admin": "Cʟᴏɴᴇ Aᴅᴍɪɴ",
    "back": "Bᴀᴄᴋ ᴛᴏ Mᴇɴᴜ",
    # Main Admin buttons
    "adm_users": "Usᴇʀ Vɪᴇᴡ (All Bots)",
    "adm_stats": "Sᴛᴀᴛs",
    "adm_broadcast": "Bʀᴏᴀᴅᴄᴀsᴛ",
    "adm_points": "Aᴅᴅ/Rᴇᴍ Pᴏɪɴᴛs",
    "adm_ban": "Bᴀɴ Usᴇʀ",
    "adm_unban": "Uɴʙᴀɴ Usᴇʀ",
    "adm_add_fsub": "+Fᴏʀᴄᴇ Jᴏɪɴ",
    "adm_rem_fsub": "-Fᴏʀᴄᴇ Jᴏɪɴ",
    "adm_logs": "Lᴏɢs Cʜᴀɴɴᴇʟ",
    "adm_refer": "Rᴇꜰᴇʀ Pᴛs",
    "adm_support": "Sᴜᴘᴘᴏʀᴛ Lɪɴᴋ",
    "adm_add_admin": "Aᴅᴅ Aᴅᴍɪɴ",
    "adm_maint": "Mᴀɪɴᴛᴇɴᴀɴᴄᴇ",
    "adm_cperms": "Cʟᴏɴᴇ Pᴇʀᴍs",
    # Clone Admin buttons
    "cln_users": "Mʏ Bᴏᴛ Usᴇʀs",
    "cln_stats": "Cʟᴏɴᴇ Sᴛᴀᴛs",
    "cln_broadcast": "Cʟᴏɴᴇ Bʀᴏᴀᴅᴄᴀsᴛ",
    "cln_points": "Cʟᴏɴᴇ Pᴏɪɴᴛs",
    "cln_ban": "Cʟᴏɴᴇ Bᴀɴ",
    "cln_channel": "Fᴏʀᴄᴇ Cʜᴀɴɴᴇʟ (100+)",
    "cln_support": "Cʟᴏɴᴇ Sᴜᴘᴘᴏʀᴛ Lɪɴᴋ",
}

ALL_KNOWN_BUTTON_TEXTS = set(MENU_LABELS.values()) | {
    f"{EMOJI_FALLBACK.get(k, '')} {v}".strip() for k, v in MENU_LABELS.items()
}


def main_menu_keyboard(user_id: int, bot_id: str) -> ReplyKeyboardMarkup:
    rows = [
        [make_key_btn(MENU_LABELS["search"], "search", "primary", bot_id), make_key_btn(MENU_LABELS["points"], "points", "success", bot_id)],
        [make_key_btn(MENU_LABELS["protect"], "protect", "danger", bot_id), make_key_btn(MENU_LABELS["refer"], "refer", "success", bot_id)],
        [make_key_btn(MENU_LABELS["daily"], "daily", "success", bot_id), make_key_btn(MENU_LABELS["support"], "support", "primary", bot_id)],
    ]
    if bot_id == "MAIN":
        if db.is_admin(user_id):
            rows.append([make_key_btn(MENU_LABELS["clone"], "clone", "primary", bot_id), make_key_btn(MENU_LABELS["admin"], "admin", "danger", bot_id)])
        else:
            rows.append([make_key_btn(MENU_LABELS["clone"], "clone", "primary", bot_id)])
    else:
        clone = db.get_clone(bot_id)
        if clone and clone["owner_id"] == user_id:
            rows.append([make_key_btn(MENU_LABELS["clone_admin"], "clone_admin", "primary", bot_id)])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def main_admin_keyboard() -> ReplyKeyboardMarkup:
    rows = [
        [make_key_btn(MENU_LABELS["adm_users"], "users", "primary", "MAIN"), make_key_btn(MENU_LABELS["adm_stats"], "stats", "primary", "MAIN")],
        [make_key_btn(MENU_LABELS["adm_broadcast"], "broadcast", "success", "MAIN"), make_key_btn(MENU_LABELS["adm_points"], "points", "success", "MAIN")],
        [make_key_btn(MENU_LABELS["adm_ban"], "ban", "danger", "MAIN"), make_key_btn(MENU_LABELS["adm_unban"], "unban", "success", "MAIN")],
        [make_key_btn(MENU_LABELS["adm_add_fsub"], "channel", "primary", "MAIN"), make_key_btn(MENU_LABELS["adm_rem_fsub"], "error", "danger", "MAIN")],
        [make_key_btn(MENU_LABELS["adm_logs"], "logs", "primary", "MAIN"), make_key_btn(MENU_LABELS["adm_refer"], "refer", "success", "MAIN")],
        [make_key_btn(MENU_LABELS["adm_support"], "support", "primary", "MAIN"), make_key_btn(MENU_LABELS["adm_add_admin"], "admin", "success", "MAIN")],
        [make_key_btn(MENU_LABELS["adm_maint"], "maint", "danger", "MAIN"), make_key_btn(MENU_LABELS["adm_cperms"], "clone_admin", "primary", "MAIN")],
        [make_key_btn(MENU_LABELS["back"], "loading", "danger", "MAIN")],
    ]
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def clone_admin_keyboard(bot_id: str) -> ReplyKeyboardMarkup:
    rows = []
    if db.get_setting("clone_perm_users") == "1":
        rows.append([make_key_btn(MENU_LABELS["cln_users"], "users", "primary", bot_id)])
    if db.get_setting("clone_perm_stats") == "1":
        rows.append([make_key_btn(MENU_LABELS["cln_stats"], "stats", "primary", bot_id)])
    if db.get_setting("clone_perm_broadcast") == "1":
        rows.append([make_key_btn(MENU_LABELS["cln_broadcast"], "broadcast", "success", bot_id)])
    if db.get_setting("clone_perm_points") == "1":
        rows.append([make_key_btn(MENU_LABELS["cln_points"], "points", "success", bot_id)])
    if db.get_setting("clone_perm_ban") == "1":
        rows.append([make_key_btn(MENU_LABELS["cln_ban"], "ban", "danger", bot_id)])
    if db.get_setting("clone_perm_channel") == "1":
        rows.append([make_key_btn(MENU_LABELS["cln_channel"], "channel", "primary", bot_id)])
    if db.get_setting("clone_perm_support", "1") == "1":
        rows.append([make_key_btn(MENU_LABELS["cln_support"], "support", "primary", bot_id)])
    rows.append([make_key_btn(MENU_LABELS["back"], "loading", "danger", bot_id)])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


# ==============================================================================
# HELPERS (FORCE JOIN, LOGS, DEVELOPER CREDIT)
# ==============================================================================
def get_developer_credit(bot_id: str) -> str:
    if bot_id == "MAIN":
        return f"<code>{DEFAULT_DEVELOPER}</code>"
    clone = db.get_clone(bot_id)
    if clone:
        uname = (clone["owner_username"] or "").strip()
        if uname:
            return f"<code>@{uname.lstrip('@')}</code>"
        return f"<code>User {clone['owner_id']}</code>"
    return f"<code>{DEFAULT_DEVELOPER}</code>"


def _resolve_channel_url(ch_ref: str, saved_link: str) -> Optional[str]:
    link = (saved_link or "").strip()
    if link.startswith(("https://t.me/", "http://t.me/", "https://telegram.me/", "http://telegram.me/")):
        return link
    if ch_ref.startswith("@"):
        return f"https://t.me/{ch_ref.lstrip('@')}"
    return None


async def _check_single_channel(bot, ch_ref: str, user_id: int) -> bool:
    """Returns True if user is an active member, False if not joined or check failed."""
    try:
        chat_target: Any = int(ch_ref) if ch_ref.lstrip("-").isdigit() else ch_ref
        member = await bot.get_chat_member(chat_id=chat_target, user_id=user_id)
        return member.status not in ("left", "kicked")
    except Exception as e:
        logger.warning(f"Force join check failed for {ch_ref} / {user_id}: {e}")
        return False


async def check_force_join(bot, user_id: int, bot_id: str) -> List[Tuple[str, str]]:
    """
    Returns list of (channel_ref, invite_or_public_url) that user still needs to join.
    - Main force channels are always verified using MAIN bot (since clone bots may not be admin there).
    - Clone's own force channel (at 100+ users) is verified using the clone bot itself.
    """
    missing: List[Tuple[str, str]] = []
    main_app = RUNNING_APPS.get("MAIN")
    checker_for_main = main_app.bot if (main_app and main_app.bot) else bot

    for ch_ref, inv_link in db.get_force_channels("MAIN"):
        joined = await _check_single_channel(checker_for_main, ch_ref, user_id)
        if not joined:
            url = _resolve_channel_url(ch_ref, inv_link) or ""
            missing.append((ch_ref, url))

    if bot_id != "MAIN" and db.count_bot_users(bot_id) >= 100:
        for ch_ref, inv_link in db.get_force_channels(bot_id):
            joined = await _check_single_channel(bot, ch_ref, user_id)
            if not joined:
                url = _resolve_channel_url(ch_ref, inv_link) or ""
                missing.append((ch_ref, url))

    return missing


async def notify_user_points_change(bot, target_bot_id: str, user_id: int, delta: int):
    """Notifies the user in their bot when their points are added or removed."""
    new_pts = db.get_points(user_id, target_bot_id)
    target_app = RUNNING_APPS.get(target_bot_id)
    notifier_bot = target_app.bot if (target_app and target_app.bot) else bot
    try:
        await notifier_bot.send_message(
            chat_id=user_id,
            text=(
                f"{p_emoji('points', target_bot_id)} <b>Pᴏɪɴᴛs Uᴘᴅᴀᴛᴇ!</b>\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"Cʜᴀɴɢᴇ: <code>{delta:+d}</code> Pᴏɪɴᴛ(s)\n"
                f"Cᴜʀʀᴇɴᴛ Bᴀʟᴀɴᴄᴇ: <code>{new_pts}</code> Pᴏɪɴᴛ(s)"
            ),
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:
        logger.info(f"Could not notify user {user_id} on {target_bot_id} about points: {e}")


async def send_log(bot, bot_id: str, searcher_id: int, searcher_name: str, query_val: str, summary: str):
    log_ch = db.get_setting("logs_channel", "").strip()
    if not log_ch:
        return
    try:
        chat_id_val: Any = int(log_ch) if log_ch.lstrip("-").isdigit() else log_ch
        bot_label = "MAIN BOT" if bot_id == "MAIN" else f"CLONE ({bot_id})"
        msg = (
            f"{p_emoji('logs', bot_id)} <b>Sᴇᴀʀᴄʜ Lᴏɢs</b> {p_emoji('logs', bot_id)}\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"{p_emoji('clone', bot_id)} <b>Bᴏᴛ:</b> <code>{bot_label}</code>\n"
            f"{p_emoji('users', bot_id)} <b>Usᴇʀ:</b> <code>{escape_html(searcher_name)}</code> (<code>{searcher_id}</code>)\n"
            f"{p_emoji('id', bot_id)} <b>Cʜᴀᴛ ID:</b> <code>{escape_html(query_val)}</code>\n"
            f"{p_emoji('stats', bot_id)} <b>Rᴇsᴜʟᴛ:</b> {escape_html(summary)}"
        )
        await bot.send_message(chat_id=chat_id_val, text=msg, parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Failed to send log: {e}")


async def guard_user(update: Update, context: ContextTypes.DEFAULT_TYPE, bot_id: str) -> bool:
    user = update.effective_user
    if not user:
        return False

    if db.is_banned(user.id):
        if update.message:
            await update.message.reply_text(
                f"{p_emoji('ban', bot_id)} <b>Yᴏᴜ ᴀʀᴇ ʙᴀɴɴᴇᴅ ꜰʀᴏᴍ ᴜsɪɴɢ ᴛʜɪs ʙᴏᴛ.</b>",
                parse_mode=ParseMode.HTML,
            )
        elif update.callback_query:
            await update.callback_query.answer("You are banned from using this bot!", show_alert=True)
        return False

    if db.get_setting("maintenance", "0") == "1" and not db.is_admin(user.id):
        if update.message:
            await update.message.reply_text(
                f"{p_emoji('maint', bot_id)} <b>Bᴏᴛ ɪs ᴜɴᴅᴇʀ ᴍᴀɪɴᴛᴇɴᴀɴᴄᴇ.</b>\nᴘʟᴇᴀsᴇ ᴛʀʏ ᴀɢᴀɪɴ ʟᴀᴛᴇʀ.",
                parse_mode=ParseMode.HTML,
            )
        return False

    missing = await check_force_join(context.bot, user.id, bot_id)
    if missing:
        buttons = []
        fallback_links = []
        for idx, (ch_ref, ch_url) in enumerate(missing, start=1):
            if ch_url:
                label = f"Jᴏɪɴ Cʜᴀɴɴᴇʟ {idx}" if ch_ref.lstrip("-").isdigit() else f"Jᴏɪɴ {ch_ref}"
                buttons.append([make_inline_btn(label, "channel", "primary", url=ch_url, bot_id=bot_id)])
            else:
                fallback_links.append(f"• Channel ID: <code>{escape_html(ch_ref)}</code>")

        buttons.append([make_inline_btn("I Hᴀᴠᴇ Jᴏɪɴᴇᴅ", "unban", "success", callback_data="check_join", bot_id=bot_id)])

        extra_note = ""
        if fallback_links:
            extra_note = "\n\n" + "\n".join(fallback_links) + "\n<i>(Ask admin to attach invite link for private channel)</i>"

        text = (
            f"{p_emoji('welcome', bot_id)} <b>𝚆𝙴𝙻𝙲𝙾𝙼𝙴</b> {p_emoji('welcome', bot_id)}\n\n"
            f"{p_emoji('protect', bot_id)} ᴛᴏ ᴜsᴇ ᴛʜɪs ʙᴏᴛ, ʏᴏᴜ ᴍᴜsᴛ ᴊᴏɪɴ ᴏᴜʀ ᴄʜᴀɴɴᴇʟ(s) ꜰɪʀsᴛ!\n"
            f"ᴀꜰᴛᴇʀ ᴊᴏɪɴɪɴɢ, ᴛᴀᴘ <b>I Hᴀᴠᴇ Jᴏɪɴᴇᴅ</b> ʙᴇʟᴏᴡ.{extra_note}"
        )
        if update.message:
            await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.HTML)
        elif update.callback_query:
            await update.callback_query.answer("You haven't joined all required channels yet!", show_alert=True)
        return False

    return True


# ==============================================================================
# BOT APPLICATION BUILDER
# ==============================================================================
def build_application(token: str, bot_id: str) -> Application:
    app = Application.builder().token(token).build()

    async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not user or not update.message:
            return

        context.user_data.pop("awaiting", None)

        ref_id: Optional[int] = None
        if context.args:
            arg = context.args[0].strip()
            if arg.startswith("ref_") and arg[4:].isdigit():
                ref_id = int(arg[4:])

        is_new = db.ensure_user(user.id, bot_id, user.username, user.first_name, referred_by=ref_id)
        if is_new and ref_id and ref_id != user.id:
            ref_pts = int(db.get_setting("refer_points", "1"))
            db.add_points(ref_id, bot_id, ref_pts)
            await notify_user_points_change(context.bot, bot_id, ref_id, ref_pts)

        if not await guard_user(update, context, bot_id):
            return

        pts = db.get_points(user.id, bot_id)
        dev = get_developer_credit(bot_id)
        welcome = (
            f"{p_emoji('welcome', bot_id)} <b>𝚆𝙴𝙻𝙲𝙾𝙼𝙴 {escape_html(user.first_name)}</b> {p_emoji('welcome', bot_id)}\n\n"
            f"{p_emoji('search', bot_id)} <b>Tᴇʟᴇɢʀᴀᴍ Nᴀᴍᴇ Tᴏᴏʟ</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"{p_emoji('points', bot_id)} <b>Pᴏɪɴᴛs:</b> <code>{pts}</code>\n"
            f"{p_emoji('id', bot_id)} <b>Sᴇᴀʀᴄʜ Cᴏsᴛ:</b> <code>{db.get_setting('search_cost', '1')}</code> Pᴏɪɴᴛ\n"
            f"{p_emoji('dev', bot_id)} <b>Dᴇᴠᴇʟᴏᴘᴇʀ:</b> {dev}\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"{p_emoji('loading', bot_id)} ᴄʜᴏᴏsᴇ ᴀɴ ᴏᴘᴛɪᴏɴ ꜰʀᴏᴍ ᴛʜᴇ ᴋᴇʏʙᴏᴀʀᴅ ʙᴇʟᴏᴡ."
        )
        await update.message.reply_text(
            welcome,
            reply_markup=main_menu_keyboard(user.id, bot_id),
            parse_mode=ParseMode.HTML,
        )

    async def show_clone_perm_menu(msg, edit=False):
        perms = [
            ("clone_perm_users", "User View (Own Bot)", "users"),
            ("clone_perm_stats", "Stats", "stats"),
            ("clone_perm_broadcast", "Broadcast", "broadcast"),
            ("clone_perm_points", "Add/Remove Points", "points"),
            ("clone_perm_ban", "Ban/Unban", "ban"),
            ("clone_perm_channel", "Channel (100+ Users)", "channel"),
            ("clone_perm_support", "Support Link Change", "support"),
        ]
        kb = []
        for key, label, ekey in perms:
            val = db.get_setting(key, "0")
            st = "success" if val == "1" else "danger"
            tag = "ON" if val == "1" else "OFF"
            kb.append([make_inline_btn(f"[{tag}] {label}", ekey, st, callback_data=f"toggle_cperm_{key}", bot_id="MAIN")])
        text = f"{p_emoji('clone_admin', 'MAIN')} <b>Cʟᴏɴᴇ Aᴅᴍɪɴ Pᴇʀᴍɪssɪᴏɴs</b>\nᴛᴀᴘ ᴛᴏ ᴇɴᴀʙʟᴇ / ᴅɪsᴀʙʟᴇ:"
        if edit:
            try:
                await msg.edit_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
                return
            except Exception:
                pass
        await msg.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)

    async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        if not query or not query.from_user:
            return
        user_id = query.from_user.id
        data = query.data or ""

        if db.is_banned(user_id):
            await query.answer("You are banned from using this bot!", show_alert=True)
            return

        if data == "check_join":
            missing = await check_force_join(context.bot, user_id, bot_id)
            if missing:
                await query.answer("You haven't joined all required channels yet!", show_alert=True)
            else:
                await query.answer("Verified! Welcome!", show_alert=False)
                try:
                    await query.message.delete()
                except Exception:
                    pass
                await query.message.reply_text(
                    f"{p_emoji('unban', bot_id)} <b>Vᴇʀɪꜰɪᴇᴅ!</b> ʏᴏᴜ ᴄᴀɴ ɴᴏᴡ ᴜsᴇ ᴛʜᴇ ʙᴏᴛ.",
                    reply_markup=main_menu_keyboard(user_id, bot_id),
                    parse_mode=ParseMode.HTML,
                )
            return

        if data.startswith("toggle_cperm_") and bot_id == "MAIN" and db.is_admin(user_id):
            perm_key = data.replace("toggle_cperm_", "", 1)
            cur = db.get_setting(perm_key, "0")
            db.set_setting(perm_key, "0" if cur == "1" else "1")
            await query.answer("Updated!")
            await show_clone_perm_menu(query.message, edit=True)
            return

        if data.startswith("view_bot_users_") and bot_id == "MAIN" and db.is_admin(user_id):
            target_bot_id = data.replace("view_bot_users_", "", 1)
            rows = db.get_users_by_bot(target_bot_id, limit=25)
            total_cnt = db.count_bot_users(target_bot_id)
            bot_title = "MAIN BOT" if target_bot_id == "MAIN" else target_bot_id
            clone_meta = db.get_clone(target_bot_id)
            if clone_meta:
                bot_title = f"@{clone_meta['bot_username']} ({target_bot_id})"

            lines = [
                f"{p_emoji('users', 'MAIN')} <b>Usᴇʀ Vɪᴇᴡ</b> {p_emoji('users', 'MAIN')}",
                "━━━━━━━━━━━━━━━━━━━━━━",
                f"{p_emoji('clone', 'MAIN')} <b>Bᴏᴛ:</b> <code>{escape_html(bot_title)}</code>",
                f"{p_emoji('stats', 'MAIN')} <b>Tᴏᴛᴀʟ:</b> <code>{total_cnt}</code> | <b>Sʜᴏᴡɴ:</b> <code>{len(rows)}</code>",
                "━━━━━━━━━━━━━━━━━━━━━━",
            ]
            if not rows:
                lines.append(f"{p_emoji('error', 'MAIN')} <i>No users found for this bot yet.</i>")
            else:
                for idx, r in enumerate(rows, start=1):
                    uname = f"@{r['username']}" if r["username"] else "<i>No Username</i>"
                    fname = escape_html(r["first_name"] or "User")
                    is_u_banned = db.is_banned(int(r["user_id"]))
                    status_badge = f"{p_emoji('ban', 'MAIN')} <b>BANNED</b>" if is_u_banned else f"{p_emoji('unban', 'MAIN')} <b>ACTIVE</b>"
                    lines.append(
                        f"<b>{idx}.</b> {fname} ({uname})\n"
                        f"    {p_emoji('id', 'MAIN')} <code>{r['user_id']}</code> | "
                        f"{p_emoji('points', 'MAIN')} <code>{r['points']}</code> pts | {status_badge}"
                    )
            await query.answer()
            await query.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
            return

    async def handle_pending_input(update: Update, context: ContextTypes.DEFAULT_TYPE, awaiting: str, text: str):
        user = update.effective_user
        msg = update.message
        if not user or not msg:
            return

        if awaiting == "search_id":
            chat_id_val = text.strip()
            if not chat_id_val.lstrip("-").isdigit():
                await msg.reply_text(
                    f"{p_emoji('error', bot_id)} <b>Iɴᴠᴀʟɪᴅ Cʜᴀᴛ ID!</b>\n"
                    "শুধু সংখ্যার Chat ID পাঠান।",
                    reply_markup=main_menu_keyboard(user.id, bot_id),
                    parse_mode=ParseMode.HTML,
                )
                return

            cost = int(db.get_setting("search_cost", "1"))
            pts = db.get_points(user.id, bot_id)
            if pts < cost:
                await msg.reply_text(
                    f"{p_emoji('error', bot_id)} <b>Iɴsᴜꜰꜰɪᴄɪᴇɴᴛ Pᴏɪɴᴛs!</b>\n"
                    f"ʏᴏᴜ ɴᴇᴇᴅ <code>{cost}</code> Pᴏɪɴᴛ, ʙᴜᴛ ʏᴏᴜ ʜᴀᴠᴇ <code>{pts}</code>.",
                    reply_markup=main_menu_keyboard(user.id, bot_id),
                    parse_mode=ParseMode.HTML,
                )
                return

            if db.is_protected(chat_id_val):
                await msg.reply_text(
                    f"{p_emoji('protect', bot_id)} <b>Pʀᴏᴛᴇᴄᴛᴇᴅ Cʜᴀᴛ ID!</b>\n"
                    f"Cʜᴀᴛ ID <code>{chat_id_val}</code> ɪs ᴘʀᴏᴛᴇᴄᴛᴇᴅ ᴀɴᴅ ᴄᴀɴɴᴏᴛ ʙᴇ sᴇᴀʀᴄʜᴇᴅ.\n"
                    f"<i>(No points were deducted.)</i>",
                    reply_markup=main_menu_keyboard(user.id, bot_id),
                    parse_mode=ParseMode.HTML,
                )
                await send_log(context.bot, bot_id, user.id, user.first_name or "", chat_id_val, "Protected ID blocked")
                return

            anim_msg = await msg.reply_text(
                f"{p_emoji('loading', bot_id)} <b>Sᴇᴀʀᴄʜɪɴɢ <code>{chat_id_val}</code>...</b>",
                parse_mode=ParseMode.HTML,
            )

            try:
                api_data = await asyncio.to_thread(query_name_api, chat_id_val)
            except Exception as e:
                logger.error(f"API error: {e}")
                try:
                    await anim_msg.edit_text(
                        f"{p_emoji('error', bot_id)} <b>API Eʀʀᴏʀ!</b> ᴘʟᴇᴀsᴇ ᴛʀʏ ᴀɢᴀɪɴ ʟᴀᴛᴇʀ.",
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass
                return

            found_val, found_id, found_country, found_cc = extract_clean_result(api_data, chat_id_val)

            if not found_val:
                try:
                    await anim_msg.edit_text(
                        f"{p_emoji('error', bot_id)} <b>Nᴏ Rᴇsᴜʟᴛ Fᴏᴜɴᴅ</b>\n"
                        f"{p_emoji('id', bot_id)} <b>Cʜᴀᴛ ID:</b> <code>{escape_html(chat_id_val)}</code>",
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass
                await send_log(context.bot, bot_id, user.id, user.first_name or "", chat_id_val, "No result found")
                return

            db.add_points(user.id, bot_id, -cost)
            rem_pts = db.get_points(user.id, bot_id)

            lines = [
                f"{p_emoji('success', bot_id)} <b>Sᴇᴀʀᴄʜ Rᴇsᴜʟᴛ</b> {p_emoji('success', bot_id)}",
                "━━━━━━━━━━━━━━━━━━",
                f"{p_emoji('id', bot_id)} <b>Chat ID:</b> <code>{escape_html(found_id)}</code>",
                f"{p_emoji('name', bot_id)} <b>Name:</b> <code>{escape_html(found_val)}</code>",
            ]
            if found_country:
                lines.append(f"{p_emoji('globe', bot_id)} <b>Country:</b> <code>{escape_html(found_country)}</code>")
            if found_cc:
                lines.append(f"{p_emoji('globe', bot_id)} <b>Code:</b> <code>{escape_html(found_cc)}</code>")
            lines.append("━━━━━━━━━━━━━━━━━━")
            lines.append(f"{p_emoji('points', bot_id)} <b>Remaining Points:</b> <code>{rem_pts}</code>")

            result_text = "\n".join(lines)
            try:
                await anim_msg.edit_text(result_text, parse_mode=ParseMode.HTML)
            except Exception:
                await msg.reply_text(result_text, parse_mode=ParseMode.HTML)

            await send_log(
                context.bot,
                bot_id,
                user.id,
                user.first_name or "",
                chat_id_val,
                f"Name: {found_val}"
                + (f" | Country: {found_country}" if found_country else "")
                + (f" ({found_cc})" if found_cc else ""),
            )
            return

        elif awaiting == "protect_id":
            chat_id_val = text.strip()
            if not chat_id_val.lstrip("-").isdigit():
                await msg.reply_text(
                    f"{p_emoji('error', bot_id)} <b>Iɴᴠᴀʟɪᴅ Cʜᴀᴛ ID!</b>\n"
                    "শুধু সংখ্যার Chat ID পাঠান।",
                    reply_markup=main_menu_keyboard(user.id, bot_id),
                    parse_mode=ParseMode.HTML,
                )
                return

            cost = int(db.get_setting("protect_cost", "10"))
            pts = db.get_points(user.id, bot_id)
            if pts < cost:
                await msg.reply_text(
                    f"{p_emoji('error', bot_id)} <b>Nᴏᴛ Eɴᴏᴜɢʜ Pᴏɪɴᴛs!</b>\n"
                    f"Pʀᴏᴛᴇᴄᴛɪɴɢ ᴀ Cʜᴀᴛ ID ᴄᴏsᴛs <code>{cost}</code> Pᴏɪɴᴛs. ʏᴏᴜ ʜᴀᴠᴇ <code>{pts}</code>.",
                    reply_markup=main_menu_keyboard(user.id, bot_id),
                    parse_mode=ParseMode.HTML,
                )
                return

            db.add_points(user.id, bot_id, -cost)
            db.protect_chat_id(chat_id_val, user.id, bot_id)
            await msg.reply_text(
                f"{p_emoji('protect', bot_id)} <b>Cʜᴀᴛ ID Pʀᴏᴛᴇᴄᴛᴇᴅ!</b>\n"
                f"{p_emoji('id', bot_id)} <b>Saved Chat ID:</b> <code>{chat_id_val}</code>\n"
                f"{p_emoji('points', bot_id)} <b>Remaining Points:</b> <code>{db.get_points(user.id, bot_id)}</code>",
                reply_markup=main_menu_keyboard(user.id, bot_id),
                parse_mode=ParseMode.HTML,
            )
            return

        elif awaiting == "create_clone" and bot_id == "MAIN":
            new_token = text.strip()
            wait_m = await msg.reply_text(
                f"{p_emoji('loading', 'MAIN')} <b>Vᴇʀɪꜰʏɪɴɢ Bᴏᴛ Tᴏᴋᴇɴ...</b>",
                parse_mode=ParseMode.HTML,
            )
            try:
                r = requests.get(f"https://api.telegram.org/bot{new_token}/getMe", timeout=15)
                info = r.json()
                if not info.get("ok"):
                    await wait_m.edit_text(f"{p_emoji('error', 'MAIN')} <b>Iɴᴠᴀʟɪᴅ Bᴏᴛ Tᴏᴋᴇɴ!</b>", parse_mode=ParseMode.HTML)
                    return
                c_uname = info["result"].get("username", "clone_bot")
                c_id = f"clone_{info['result']['id']}"
                db.add_clone(c_id, new_token, c_uname, user.id, user.username)
                await start_clone_bot(c_id, new_token)
                await wait_m.edit_text(
                    f"{p_emoji('success', 'MAIN')} <b>Cʟᴏɴᴇ Bᴏᴛ Cʀᴇᴀᴛᴇᴅ!</b>\n"
                    f"{p_emoji('clone', 'MAIN')} <b>Bᴏᴛ:</b> @{c_uname}\n"
                    f"{p_emoji('dev', 'MAIN')} <b>Dᴇᴠᴇʟᴏᴘᴇʀ:</b> @{user.username or user.id}",
                    parse_mode=ParseMode.HTML,
                )
            except ValueError as ve:
                await wait_m.edit_text(f"{p_emoji('error', 'MAIN')} <b>{escape_html(ve)}</b>", parse_mode=ParseMode.HTML)
            except Exception as e:
                logger.error(f"Clone creation failed: {e}")
                await wait_m.edit_text(f"{p_emoji('error', 'MAIN')} <b>Fᴀɪʟᴇᴅ ᴛᴏ sᴛᴀʀᴛ Cʟᴏɴᴇ Bᴏᴛ.</b>", parse_mode=ParseMode.HTML)
            return

        elif awaiting == "admin_add_points":
            parts = text.split()
            if len(parts) == 2 and parts[0].lstrip("-").isdigit() and parts[1].lstrip("-").isdigit():
                uid, delta = int(parts[0]), int(parts[1])
                target_b = "MAIN" if bot_id == "MAIN" else bot_id
                db.add_points(uid, target_b, delta)
                await notify_user_points_change(context.bot, target_b, uid, delta)
                await msg.reply_text(
                    f"{p_emoji('unban', bot_id)} <b>Pᴏɪɴᴛs Uᴘᴅᴀᴛᴇᴅ!</b> <code>{uid}</code> ({delta:+d})",
                    parse_mode=ParseMode.HTML,
                )
            else:
                await msg.reply_text(
                    f"{p_emoji('error', bot_id)} Format: <code>USER_ID +10</code> or <code>USER_ID -5</code>",
                    parse_mode=ParseMode.HTML,
                )
            return

        elif awaiting == "admin_ban":
            if text.lstrip("-").isdigit():
                db.set_ban(int(text), True)
                await msg.reply_text(f"{p_emoji('ban', bot_id)} User <code>{text}</code> banned globally.", parse_mode=ParseMode.HTML)
            return

        elif awaiting == "admin_unban":
            if text.lstrip("-").isdigit():
                db.set_ban(int(text), False)
                await msg.reply_text(f"{p_emoji('unban', bot_id)} User <code>{text}</code> unbanned globally.", parse_mode=ParseMode.HTML)
            return

        elif awaiting == "admin_add_fsub" and bot_id == "MAIN" and db.is_admin(user.id):
            parts = text.strip().split(maxsplit=1)
            ch_ref = parts[0].strip()
            inv_link = parts[1].strip() if len(parts) > 1 else ""
            if ch_ref.lstrip("-").isdigit() and not inv_link:
                await msg.reply_text(
                    f"{p_emoji('error', 'MAIN')} <b>Private Channel Invite Link Required!</b>\n"
                    "Private channel ID এর সাথে invite link পাঠান:\n"
                    "<code>-1001234567890 https://t.me/+AbCdEfGhIjK</code>",
                    parse_mode=ParseMode.HTML,
                )
                return
            db.add_force_channel(ch_ref, "MAIN", invite_link=inv_link)
            link_info = f"\nLink: <code>{escape_html(inv_link)}</code>" if inv_link else ""
            await msg.reply_text(
                f"{p_emoji('unban', 'MAIN')} Added force join channel: <code>{escape_html(ch_ref)}</code>{link_info}",
                parse_mode=ParseMode.HTML,
            )
            return

        elif awaiting == "admin_rem_fsub" and bot_id == "MAIN" and db.is_admin(user.id):
            db.remove_force_channel(text, "MAIN")
            await msg.reply_text(f"{p_emoji('unban', 'MAIN')} Removed force join channel: <code>{escape_html(text)}</code>", parse_mode=ParseMode.HTML)
            return

        elif awaiting == "clone_set_fsub" and bot_id != "MAIN":
            if db.count_bot_users(bot_id) < 100:
                await msg.reply_text(f"{p_emoji('error', bot_id)} <b>Lᴏᴄᴋᴇᴅ!</b> 100+ users required.", parse_mode=ParseMode.HTML)
            else:
                parts = text.strip().split(maxsplit=1)
                ch_ref = parts[0].strip()
                inv_link = parts[1].strip() if len(parts) > 1 else ""
                if ch_ref.lstrip("-").isdigit() and not inv_link:
                    await msg.reply_text(
                        f"{p_emoji('error', bot_id)} <b>Private Channel Invite Link Required!</b>\n"
                        "Private channel ID এর সাথে invite link পাঠান:\n"
                        "<code>-1001234567890 https://t.me/+AbCdEfGhIjK</code>",
                        parse_mode=ParseMode.HTML,
                    )
                    return
                db.add_force_channel(ch_ref, bot_id, invite_link=inv_link)
                link_info = f"\nLink: <code>{escape_html(inv_link)}</code>" if inv_link else ""
                await msg.reply_text(
                    f"{p_emoji('unban', bot_id)} Clone force channel set to <code>{escape_html(ch_ref)}</code>{link_info}",
                    parse_mode=ParseMode.HTML,
                )
            return

        elif awaiting == "clone_set_support" and bot_id != "MAIN":
            clone = db.get_clone(bot_id)
            if clone and clone["owner_id"] == user.id and db.get_setting("clone_perm_support", "1") == "1":
                db.set_clone_support_link(bot_id, text.strip())
                await msg.reply_text(
                    f"{p_emoji('unban', bot_id)} <b>Cʟᴏɴᴇ Sᴜᴘᴘᴏʀᴛ Lɪɴᴋ Uᴘᴅᴀᴛᴇᴅ!</b>\n<code>{escape_html(text.strip())}</code>",
                    parse_mode=ParseMode.HTML,
                )
            return

        elif awaiting == "admin_set_logs" and bot_id == "MAIN" and db.is_admin(user.id):
            db.set_setting("logs_channel", text.strip())
            await msg.reply_text(f"{p_emoji('unban', 'MAIN')} Logs channel set to <code>{escape_html(text.strip())}</code>", parse_mode=ParseMode.HTML)
            return

        elif awaiting == "admin_set_refer" and bot_id == "MAIN" and db.is_admin(user.id):
            if text.isdigit():
                db.set_setting("refer_points", text)
                await msg.reply_text(f"{p_emoji('unban', 'MAIN')} Refer points set to <code>{text}</code>", parse_mode=ParseMode.HTML)
            return

        elif awaiting == "admin_set_support" and bot_id == "MAIN" and db.is_admin(user.id):
            db.set_setting("support_link", text.strip())
            await msg.reply_text(f"{p_emoji('unban', 'MAIN')} Support link updated to <code>{escape_html(text.strip())}</code>", parse_mode=ParseMode.HTML)
            return

        elif awaiting == "admin_add_admin" and bot_id == "MAIN" and db.is_admin(user.id):
            if text.lstrip("-").isdigit():
                db.add_admin(int(text), user.id)
                await msg.reply_text(f"{p_emoji('admin', 'MAIN')} New Admin added: <code>{text}</code>", parse_mode=ParseMode.HTML)
            return

        elif awaiting == "admin_broadcast":
            if bot_id == "MAIN" and db.is_admin(user.id):
                recipients = db.get_all_recipients()
            elif bot_id != "MAIN":
                clone = db.get_clone(bot_id)
                if not (clone and clone["owner_id"] == user.id and db.get_setting("clone_perm_broadcast") == "1"):
                    await msg.reply_text(f"{p_emoji('error', bot_id)} <b>Pᴇʀᴍɪssɪᴏɴ Dᴇɴɪᴇᴅ!</b>", parse_mode=ParseMode.HTML)
                    return
                recipients = [(bot_id, int(r["user_id"])) for r in db.get_users_by_bot(bot_id, limit=100000) if not db.is_banned(int(r["user_id"]))]
            else:
                await msg.reply_text(f"{p_emoji('error', bot_id)} <b>Pᴇʀᴍɪssɪᴏɴ Dᴇɴɪᴇᴅ!</b>", parse_mode=ParseMode.HTML)
                return

            status_m = await msg.reply_text(f"{p_emoji('broadcast', bot_id)} <b>Bʀᴏᴀᴅᴄᴀsᴛɪɴɢ...</b>", parse_mode=ParseMode.HTML)
            sent = 0
            failed = 0

            for idx, (r_bot_id, r_uid) in enumerate(recipients, start=1):
                target_app = RUNNING_APPS.get(r_bot_id)
                if not target_app:
                    continue
                try:
                    await target_app.bot.send_message(
                        chat_id=r_uid,
                        text=f"{p_emoji('broadcast', r_bot_id)} <b>Bʀᴏᴀᴅᴄᴀsᴛ</b>\n\n{escape_html(text)}",
                        parse_mode=ParseMode.HTML,
                    )
                    sent += 1
                except Exception:
                    failed += 1
                if idx % 25 == 0:
                    await asyncio.sleep(0.3)
            try:
                await status_m.edit_text(
                    f"{p_emoji('unban', bot_id)} <b>Bʀᴏᴀᴅᴄᴀsᴛ Cᴏᴍᴘʟᴇᴛᴇ!</b>\n"
                    f"Sᴇɴᴛ: <code>{sent}</code> | Fᴀɪʟᴇᴅ: <code>{failed}</code>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
            return

    async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not user or not update.message or not update.message.text:
            return

        db.ensure_user(user.id, bot_id, user.username, user.first_name)
        if not await guard_user(update, context, bot_id):
            return

        text = update.message.text.strip()
        prev_awaiting = context.user_data.pop("awaiting", None)

        if prev_awaiting and text not in ALL_KNOWN_BUTTON_TEXTS:
            await handle_pending_input(update, context, prev_awaiting, text)
            return

        # Normalize button text in case non-premium clone bot prepended fallback emoji
        clean_text = text
        for fb in EMOJI_FALLBACK.values():
            prefix = f"{fb} "
            if clean_text.startswith(prefix):
                clean_text = clean_text[len(prefix):].strip()
                break

        if clean_text == MENU_LABELS["search"]:
            context.user_data["awaiting"] = "search_id"
            await update.message.reply_text(
                f"{p_emoji('search', bot_id)} <b>Sᴇɴᴅ Cʜᴀᴛ ID</b>\n"
                "শুধু সংখ্যার Chat ID পাঠান।\n"
                f"Cᴏsᴛ: <code>{db.get_setting('search_cost', '1')}</code> Pᴏɪɴᴛ ᴘᴇʀ sᴇᴀʀᴄʜ.",
                parse_mode=ParseMode.HTML,
            )

        elif clean_text == MENU_LABELS["points"]:
            pts = db.get_points(user.id, bot_id)
            await update.message.reply_text(
                f"{p_emoji('points', bot_id)} <b>Yᴏᴜʀ Pᴏɪɴᴛs:</b> <code>{pts}</code>\n"
                f"{p_emoji('search', bot_id)} Sᴇᴀʀᴄʜ Cᴏsᴛ: <code>{db.get_setting('search_cost', '1')}</code> Pᴏɪɴᴛ\n"
                f"{p_emoji('protect', bot_id)} Pʀᴏᴛᴇᴄᴛ Cᴏsᴛ: <code>{db.get_setting('protect_cost', '10')}</code> Pᴏɪɴᴛs\n"
                f"{p_emoji('daily', bot_id)} Dᴀɪʟʏ Rᴇᴡᴀʀᴅ: <code>{db.get_setting('daily_reward_points', '1')}</code> Pᴏɪɴᴛ (24h)\n"
                f"{p_emoji('refer', bot_id)} Rᴇꜰᴇʀ Rᴇᴡᴀʀᴅ: <code>{db.get_setting('refer_points', '1')}</code> Pᴏɪɴᴛ",
                parse_mode=ParseMode.HTML,
            )

        elif clean_text == MENU_LABELS["daily"]:
            reward_pts = int(db.get_setting("daily_reward_points", "1"))
            claimed, rem_sec = db.claim_daily_reward(user.id, bot_id, reward_pts)
            if claimed:
                new_pts = db.get_points(user.id, bot_id)
                await update.message.reply_text(
                    f"{p_emoji('daily', bot_id)} <b>Dᴀɪʟʏ Rᴇᴡᴀʀᴅ Cʟᴀɪᴍᴇᴅ!</b>\n"
                    f"ʏᴏᴜ ʀᴇᴄᴇɪᴠᴇᴅ <code>+{reward_pts}</code> Pᴏɪɴᴛ(s).\n"
                    f"{p_emoji('points', bot_id)} <b>Tᴏᴛᴀʟ Pᴏɪɴᴛs:</b> <code>{new_pts}</code>\n"
                    f"<i>Come back after 24 hours for your next daily reward.</i>",
                    parse_mode=ParseMode.HTML,
                )
            else:
                await update.message.reply_text(
                    f"{p_emoji('loading', bot_id)} <b>Dᴀɪʟʏ Rᴇᴡᴀʀᴅ Aʟʀᴇᴀᴅʏ Cʟᴀɪᴍᴇᴅ!</b>\n"
                    f"ɴᴇxᴛ ᴄʟᴀɪᴍ ᴀᴠᴀɪʟᴀʙʟᴇ ɪɴ <code>{format_duration(rem_sec)}</code>.",
                    parse_mode=ParseMode.HTML,
                )

        elif clean_text == MENU_LABELS["protect"]:
            cost = db.get_setting("protect_cost", "10")
            context.user_data["awaiting"] = "protect_id"
            await update.message.reply_text(
                f"{p_emoji('protect', bot_id)} <b>Pʀᴏᴛᴇᴄᴛ Cʜᴀᴛ ID</b>\n"
                "শুধু সংখ্যার Chat ID পাঠান।\n"
                f"Cᴏsᴛ: <code>{cost}</code> Pᴏɪɴᴛs.",
                parse_mode=ParseMode.HTML,
            )

        elif clean_text == MENU_LABELS["refer"]:
            bot_uname = (await context.bot.get_me()).username
            ref_link = f"https://t.me/{bot_uname}?start=ref_{user.id}"
            ref_pts = db.get_setting("refer_points", "1")
            await update.message.reply_text(
                f"{p_emoji('refer', bot_id)} <b>Rᴇꜰᴇʀ & Eᴀʀɴ</b>\n"
                f"sʜᴀʀᴇ ʏᴏᴜʀ ʀᴇꜰᴇʀʀᴀʟ ʟɪɴᴋ ᴀɴᴅ ᴇᴀʀɴ <code>{ref_pts}</code> Pᴏɪɴᴛ ᴘᴇʀ ᴜsᴇʀ:\n"
                f"<code>{ref_link}</code>",
                parse_mode=ParseMode.HTML,
            )

        elif clean_text == MENU_LABELS["support"]:
            link = db.get_support_link(bot_id)
            kb = [[make_inline_btn("Cᴏɴᴛᴀᴄᴛ Sᴜᴘᴘᴏʀᴛ", "support", "primary", url=link, bot_id=bot_id)]]
            await update.message.reply_text(
                f"{p_emoji('support', bot_id)} <b>Nᴇᴇᴅ Hᴇʟᴘ?</b>\nᴛᴀᴘ ᴛʜᴇ ʙᴜᴛᴛᴏɴ ʙᴇʟᴏᴡ ᴛᴏ ᴄᴏɴᴛᴀᴄᴛ sᴜᴘᴘᴏʀᴛ.",
                reply_markup=InlineKeyboardMarkup(kb),
                parse_mode=ParseMode.HTML,
            )

        elif clean_text == MENU_LABELS["clone"] and bot_id == "MAIN":
            context.user_data["awaiting"] = "create_clone"
            await update.message.reply_text(
                f"{p_emoji('clone', 'MAIN')} <b>Cʀᴇᴀᴛᴇ Yᴏᴜʀ Cʟᴏɴᴇ Bᴏᴛ</b>\n"
                "sᴇɴᴅ ʏᴏᴜʀ Bᴏᴛ Tᴏᴋᴇɴ ꜰʀᴏᴍ @BotFather.\n"
                f"{p_emoji('channel', 'MAIN')} ʏᴏᴜʀ ᴜsᴇʀs ᴍᴜsᴛ ᴊᴏɪɴ ᴍᴀɪɴ ᴄʜᴀɴɴᴇʟs.\n"
                f"{p_emoji('users', 'MAIN')} Aᴛ <b>100+ ᴜsᴇʀs</b>, ʏᴏᴜ ᴄᴀɴ sᴇᴛ 1 ꜰᴏʀᴄᴇ ᴄʜᴀɴɴᴇʟ.\n"
                f"{p_emoji('dev', 'MAIN')} Dᴇᴠᴇʟᴏᴘᴇʀ ᴄʀᴇᴅɪᴛ ᴡɪʟʟ sʜᴏᴡ <b>ʏᴏᴜ</b>.",
                parse_mode=ParseMode.HTML,
            )

        elif clean_text == MENU_LABELS["back"]:
            await update.message.reply_text(
                f"{p_emoji('welcome', bot_id)} <b>Mᴀɪɴ Mᴇɴᴜ</b>",
                reply_markup=main_menu_keyboard(user.id, bot_id),
                parse_mode=ParseMode.HTML,
            )

        # MAIN ADMIN PANEL
        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["admin"]:
            await update.message.reply_text(
                f"{p_emoji('admin', 'MAIN')} <b>Mᴀɪɴ Aᴅᴍɪɴ Pᴀɴᴇʟ</b>",
                reply_markup=main_admin_keyboard(),
                parse_mode=ParseMode.HTML,
            )

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_users"]:
            counts = db.get_bot_user_counts()
            kb = []
            for row in counts:
                b_id = row["bot_id"]
                cnt = row["cnt"]
                if b_id == "MAIN":
                    kb.append([make_inline_btn(f"MAIN BOT ({cnt} users)", "welcome", "primary", callback_data="view_bot_users_MAIN", bot_id="MAIN")])
                else:
                    c = db.get_clone(b_id)
                    cname = f"@{c['bot_username']}" if c else b_id
                    kb.append([make_inline_btn(f"{cname} ({cnt} users)", "clone", "success", callback_data=f"view_bot_users_{b_id}", bot_id="MAIN")])
            await update.message.reply_text(
                f"{p_emoji('users', 'MAIN')} <b>Sᴇʟᴇᴄᴛ Bᴏᴛ ᴛᴏ Vɪᴇᴡ Usᴇʀs</b>",
                reply_markup=InlineKeyboardMarkup(kb) if kb else None,
                parse_mode=ParseMode.HTML,
            )

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_stats"]:
            st = db.get_stats()
            await update.message.reply_text(
                f"{p_emoji('stats', 'MAIN')} <b>Bᴏᴛ Sᴛᴀᴛɪsᴛɪᴄs</b>\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"{p_emoji('users', 'MAIN')} <b>Tᴏᴛᴀʟ Usᴇʀs:</b> <code>{st['total_users']}</code>\n"
                f"  • Mᴀɪɴ Bᴏᴛ: <code>{st['main_users']}</code>\n"
                f"  • Cʟᴏɴᴇ Bᴏᴛs: <code>{st['clone_users']}</code>\n"
                f"{p_emoji('clone', 'MAIN')} <b>Tᴏᴛᴀʟ Cʟᴏɴᴇs:</b> <code>{st['total_clones']}</code>\n"
                f"{p_emoji('protect', 'MAIN')} <b>Pʀᴏᴛᴇᴄᴛᴇᴅ IDs:</b> <code>{st['total_protected']}</code>",
                parse_mode=ParseMode.HTML,
            )

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_broadcast"]:
            context.user_data["awaiting"] = "admin_broadcast"
            await update.message.reply_text(
                f"{p_emoji('broadcast', 'MAIN')} <b>Sᴇɴᴅ Bʀᴏᴀᴅᴄᴀsᴛ Mᴇssᴀɢᴇ</b>",
                parse_mode=ParseMode.HTML,
            )

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_points"]:
            context.user_data["awaiting"] = "admin_add_points"
            await update.message.reply_text(
                f"{p_emoji('points', 'MAIN')} Send: <code>USER_ID +10</code> or <code>USER_ID -5</code>",
                parse_mode=ParseMode.HTML,
            )

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_ban"]:
            context.user_data["awaiting"] = "admin_ban"
            await update.message.reply_text(f"{p_emoji('ban', 'MAIN')} Send User ID to ban:", parse_mode=ParseMode.HTML)

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_unban"]:
            context.user_data["awaiting"] = "admin_unban"
            await update.message.reply_text(f"{p_emoji('unban', 'MAIN')} Send User ID to unban:", parse_mode=ParseMode.HTML)

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_add_fsub"]:
            context.user_data["awaiting"] = "admin_add_fsub"
            await update.message.reply_text(
                f"{p_emoji('channel', 'MAIN')} Send <code>@channelusername</code>\n"
                "অথবা Private channel এর ক্ষেত্রে:\n"
                "<code>-1001234567890 https://t.me/+InviteLink</code>",
                parse_mode=ParseMode.HTML,
            )

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_rem_fsub"]:
            chs = [ref for ref, _ in db.get_force_channels("MAIN")]
            if not chs:
                await update.message.reply_text(f"{p_emoji('error', 'MAIN')} No force join channels set.", parse_mode=ParseMode.HTML)
            else:
                context.user_data["awaiting"] = "admin_rem_fsub"
                await update.message.reply_text(
                    f"{p_emoji('channel', 'MAIN')} Current: <code>{', '.join(chs)}</code>\nSend channel ref to remove:",
                    parse_mode=ParseMode.HTML,
                )

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_logs"]:
            context.user_data["awaiting"] = "admin_set_logs"
            await update.message.reply_text(
                f"{p_emoji('logs', 'MAIN')} Current: <code>{db.get_setting('logs_channel') or 'Not set'}</code>\nSend new Logs Channel:",
                parse_mode=ParseMode.HTML,
            )

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_refer"]:
            context.user_data["awaiting"] = "admin_set_refer"
            await update.message.reply_text(
                f"{p_emoji('refer', 'MAIN')} Current Refer Points: <code>{db.get_setting('refer_points', '1')}</code>\nSend new number:",
                parse_mode=ParseMode.HTML,
            )

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_support"]:
            context.user_data["awaiting"] = "admin_set_support"
            await update.message.reply_text(
                f"{p_emoji('support', 'MAIN')} Current: <code>{db.get_setting('support_link')}</code>\nSend new Support URL:",
                parse_mode=ParseMode.HTML,
            )

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_add_admin"]:
            context.user_data["awaiting"] = "admin_add_admin"
            await update.message.reply_text(f"{p_emoji('admin', 'MAIN')} Send User ID to add as Admin:", parse_mode=ParseMode.HTML)

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_maint"]:
            cur = db.get_setting("maintenance", "0")
            new_val = "0" if cur == "1" else "1"
            db.set_setting("maintenance", new_val)
            await update.message.reply_text(
                f"{p_emoji('maint', 'MAIN')} <b>Mᴀɪɴᴛᴇɴᴀɴᴄᴇ Mᴏᴅᴇ:</b> <code>{'ON' if new_val == '1' else 'OFF'}</code>",
                parse_mode=ParseMode.HTML,
            )

        elif bot_id == "MAIN" and db.is_admin(user.id) and clean_text == MENU_LABELS["adm_cperms"]:
            await show_clone_perm_menu(update.message, edit=False)

        # CLONE ADMIN PANEL
        elif bot_id != "MAIN" and clean_text == MENU_LABELS["clone_admin"]:
            clone = db.get_clone(bot_id)
            if clone and clone["owner_id"] == user.id:
                await update.message.reply_text(
                    f"{p_emoji('clone_admin', bot_id)} <b>Cʟᴏɴᴇ Aᴅᴍɪɴ Pᴀɴᴇʟ</b>",
                    reply_markup=clone_admin_keyboard(bot_id),
                    parse_mode=ParseMode.HTML,
                )

        elif bot_id != "MAIN" and clean_text == MENU_LABELS["cln_users"] and db.get_setting("clone_perm_users") == "1":
            clone = db.get_clone(bot_id)
            if clone and clone["owner_id"] == user.id:
                rows = db.get_users_by_bot(bot_id, limit=25)
                total_cnt = db.count_bot_users(bot_id)
                lines = [
                    f"{p_emoji('users', bot_id)} <b>Cʟᴏɴᴇ Usᴇʀ Vɪᴇᴡ</b>",
                    "━━━━━━━━━━━━━━━━━━━━━━",
                    f"{p_emoji('stats', bot_id)} <b>Tᴏᴛᴀʟ:</b> <code>{total_cnt}</code> | <b>Sʜᴏᴡɴ:</b> <code>{len(rows)}</code>",
                    "━━━━━━━━━━━━━━━━━━━━━━",
                ]
                for idx, r in enumerate(rows, start=1):
                    uname = f"@{r['username']}" if r["username"] else "<i>No Username</i>"
                    fname = escape_html(r["first_name"] or "User")
                    lines.append(
                        f"<b>{idx}.</b> {fname} ({uname})\n"
                        f"    {p_emoji('id', bot_id)} <code>{r['user_id']}</code> | {p_emoji('points', bot_id)} <code>{r['points']}</code> pts"
                    )
                await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

        elif bot_id != "MAIN" and clean_text == MENU_LABELS["cln_stats"] and db.get_setting("clone_perm_stats") == "1":
            cnt = db.count_bot_users(bot_id)
            await update.message.reply_text(f"{p_emoji('stats', bot_id)} <b>Cʟᴏɴᴇ Bᴏᴛ Usᴇʀs:</b> <code>{cnt}</code>", parse_mode=ParseMode.HTML)

        elif bot_id != "MAIN" and clean_text == MENU_LABELS["cln_broadcast"] and db.get_setting("clone_perm_broadcast") == "1":
            context.user_data["awaiting"] = "admin_broadcast"
            await update.message.reply_text(f"{p_emoji('broadcast', bot_id)} Send broadcast message:", parse_mode=ParseMode.HTML)

        elif bot_id != "MAIN" and clean_text == MENU_LABELS["cln_points"] and db.get_setting("clone_perm_points") == "1":
            context.user_data["awaiting"] = "admin_add_points"
            await update.message.reply_text(f"{p_emoji('points', bot_id)} Send: <code>USER_ID +10</code> or <code>USER_ID -5</code>", parse_mode=ParseMode.HTML)

        elif bot_id != "MAIN" and clean_text == MENU_LABELS["cln_ban"] and db.get_setting("clone_perm_ban") == "1":
            context.user_data["awaiting"] = "admin_ban"
            await update.message.reply_text(f"{p_emoji('ban', bot_id)} Send User ID to ban:", parse_mode=ParseMode.HTML)

        elif bot_id != "MAIN" and clean_text == MENU_LABELS["cln_channel"] and db.get_setting("clone_perm_channel") == "1":
            cnt = db.count_bot_users(bot_id)
            if cnt < 100:
                await update.message.reply_text(
                    f"{p_emoji('error', bot_id)} <b>100+ Usᴇʀs Rᴇǫᴜɪʀᴇᴅ!</b> ({cnt}/100)",
                    parse_mode=ParseMode.HTML,
                )
            else:
                context.user_data["awaiting"] = "clone_set_fsub"
                await update.message.reply_text(
                    f"{p_emoji('channel', bot_id)} Send <code>@channelusername</code>\n"
                    "অথবা Private channel এর ক্ষেত্রে:\n"
                    "<code>-1001234567890 https://t.me/+InviteLink</code>",
                    parse_mode=ParseMode.HTML,
                )

        elif bot_id != "MAIN" and clean_text == MENU_LABELS["cln_support"] and db.get_setting("clone_perm_support", "1") == "1":
            clone = db.get_clone(bot_id)
            if clone and clone["owner_id"] == user.id:
                context.user_data["awaiting"] = "clone_set_support"
                await update.message.reply_text(
                    f"{p_emoji('support', bot_id)} Current: <code>{db.get_support_link(bot_id)}</code>\nSend new Support URL:",
                    parse_mode=ParseMode.HTML,
                )

        else:
            await update.message.reply_text(
                f"{p_emoji('welcome', bot_id)} ᴘʟᴇᴀsᴇ ᴜsᴇ ᴛʜᴇ ᴋᴇʏʙᴏᴀʀᴅ ʙᴜᴛᴛᴏɴs ʙᴇʟᴏᴡ.",
                reply_markup=main_menu_keyboard(user.id, bot_id),
                parse_mode=ParseMode.HTML,
            )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    return app


# ==============================================================================
# CLONE BOT RUNNER
# ==============================================================================
async def _detect_bot_premium(bot_id: str, bot_obj) -> bool:
    """Checks if bot/owner supports custom/premium emojis smoothly."""
    if bot_id == "MAIN":
        return True
    try:
        me = await bot_obj.get_me()
        if getattr(me, "has_custom_emoji_status", False) or getattr(me, "is_premium", False):
            return True
    except Exception:
        pass
    clone = db.get_clone(bot_id)
    if clone and int(clone["owner_id"]) == OWNER_ID:
        return True
    return False


async def start_clone_bot(bot_id: str, token: str):
    if MAIN_BOT_TOKEN and token.strip() == MAIN_BOT_TOKEN.strip():
        logger.warning(f"Skipping clone {bot_id} because its token matches MAIN_BOT_TOKEN.")
        return

    with _CLONE_START_LOCK:
        if bot_id in RUNNING_APPS:
            return
        RUNNING_APPS[bot_id] = None  # type: ignore

    try:
        c_app = build_application(token, bot_id)
        await c_app.initialize()
        BOT_HAS_PREMIUM[bot_id] = await _detect_bot_premium(bot_id, c_app.bot)
        await c_app.start()
        await c_app.updater.start_polling(drop_pending_updates=True)
        RUNNING_APPS[bot_id] = c_app
        logger.info(f"Started clone bot {bot_id} (custom_emoji={BOT_HAS_PREMIUM[bot_id]})")
    except Exception as e:
        logger.error(f"Could not start clone bot {bot_id}: {e}")
        BOT_HAS_PREMIUM.pop(bot_id, None)
        with _CLONE_START_LOCK:
            RUNNING_APPS.pop(bot_id, None)


# ==============================================================================
# MAIN ENTRYPOINT
# ==============================================================================
async def run_all():
    global _SHUTDOWN_EVENT, _MAIN_LOOP
    _MAIN_LOOP = asyncio.get_running_loop()
    _SHUTDOWN_EVENT = asyncio.Event()

    start_health_server()
    main_app = build_application(MAIN_BOT_TOKEN, "MAIN")
    RUNNING_APPS["MAIN"] = main_app
    BOT_HAS_PREMIUM["MAIN"] = True

    await main_app.initialize()
    await main_app.start()
    await main_app.updater.start_polling(drop_pending_updates=True)
    logger.info("Main bot started.")

    for clone in db.get_all_clones():
        await start_clone_bot(clone["bot_id"], clone["bot_token"])

    await _SHUTDOWN_EVENT.wait()

    logger.info("Shutting down all bots...")
    for b_id, r_app in list(RUNNING_APPS.items()):
        if r_app is None:
            continue
        try:
            await r_app.updater.stop()
            await r_app.stop()
            await r_app.shutdown()
        except Exception as e:
            logger.warning(f"Error shutting down {b_id}: {e}")
    logger.info("All bots stopped.")


def _signal_handler(signum, frame):
    logger.info(f"Received signal {signum}, initiating shutdown...")
    if _MAIN_LOOP and _SHUTDOWN_EVENT and not _MAIN_LOOP.is_closed():
        try:
            _MAIN_LOOP.call_soon_threadsafe(_SHUTDOWN_EVENT.set)
            return
        except RuntimeError:
            pass
    if _SHUTDOWN_EVENT:
        _SHUTDOWN_EVENT.set()


def main():
    if not MAIN_BOT_TOKEN or MAIN_BOT_TOKEN == "YOUR_MAIN_BOT_TOKEN_HERE":
        logger.warning("BOT_TOKEN is not set; starting health server only.")
        start_health_server()
        threading.Event().wait()
        return

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    try:
        asyncio.run(run_all())
    except KeyboardInterrupt:
        logger.info("Interrupted by user.")


if __name__ == "__main__":
    main()
