import asyncio
import html
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import urllib.parse
import zipfile
from datetime import datetime, timedelta, timezone

import qrcode
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaVideo,
    MessageEntity,
    Update,
)
from telegram.error import RetryAfter, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "8820458958:AAFaT44joY_q3HEuqyRhquFZifP_bdFRq7c")
ADMIN_ID = int(os.getenv("ADMIN_ID", "8346199447"))
ADMIN_IDS = {ADMIN_ID}
try:
    ADMIN_IDS.update(int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip())
except ValueError:
    pass

DB_FILE = os.getenv("DB_FILE", "nhext.sqlite")
EMOJI_FILE = "multi.txt"
ENABLE_PREMIUM_EMOJI = True
LIFETIME_DAYS = 36500
VERIFY_COOLDOWN_SEC = 20
DEFAULT_PURGE_DELAY_SEC = 60
QR_PURGE_DELAY_SEC = 600

DEFAULT_WELCOME = "💎 WELCOME TO PREMIUM 💎\n\n👇 Choose a plan below"
WELCOME_TEXT_DEFAULT = (
    "🔥 Welcome to CORN 🌽 STORE! 🔥\n\n"
    "👋 Hello KHARIDYE CHOOT KE VIDEOS 😘🤡\n\n"
    "🫦𝐏𝐑𝐄𝐌𝐈𝐔𝐌 𝐕𝐈𝐑𝐀𝐋 𝐂𝐎𝐋𝐋𝐄𝐂𝐓𝐈𝐎𝐍 𝐔𝐍𝐋𝐎𝐂𝐊𝐄𝐃🔥\n\n"
    "🤯 ALL IN ONE GROUP 💋💦\n"
    "🌚 Mom & Kid 🍼😍 -\n"
    "🥵 CH!LD  P@RN💀 -\n"
    "🧿 Viral LE@KS 🍼🛒\n"
    "🌝R@pe  🛒🤐 -\n"
    "👄 Indian desi 💦 -\n\n"
    "🚸INSTANT JOIN\n"
    "💯DIRECT VIDEOS AND TRUSTED 🥵\n\n"
    "⬇️ Choose a plan below:"
)
DEFAULT_PROOF_TEMPLATE = (
    "✅ Payment verified · Sale #{payment_id}\n\n"
    "🛍 PROOFS\n"
    "💰 ₹{amount} · ⏳ {validity_label}\n"
    "💳 UPI · ✅ Checked by admin\n"
    "👤 Buyer ID: {masked_user}\n"
    "🧾 UTR: {masked_utr}\n"
    "🆔 Order: {order_code}\n"
    "📅 {date_str}\n\n"
    "🤖 Official bot: {bot_mention}"
)
DEFAULT_PLAN_MSG = (
    "💎 {plan_name}\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "💰 Price: ₹{price}\n"
    "⏳ Validity: Lifetime\n"
    "🔒 Secure UPI payment\n"
    "━━━━━━━━━━━━━━━━━━━━\n"
    "🎯 Tap Pay Now"
)
DEFAULT_PAY_MSG = (
    "🔥 NEW OFFER\n"
    "🏷 MRP: <s>₹{mrp}</s> → ₹{price}  (You Save ₹{saved})\n"
    "━━━━━━━━━━━━━━━\n"
    "💳 Scan & Pay Securely ✨\n"
    "━━━━━━━━━━━━━━━\n"
    "🛍 Plan: {short_name}\n"
    "💰 Amount: ₹{price}\n"
    "💳 UPI: <code>{upi}</code>\n"
    "━━━━━━━━━━━━━━━\n\n"
    "📸 Ye QR code scan karke ₹{price} pay karein\n"
    "📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein"
)

PERMANENT_DEFAULTS = {
    "welcome_text": WELCOME_TEXT_DEFAULT,
    "welcome_image": "",
    "welcome_videos": "[]",
    "extra_admins": "",
    "upi_id": "paytm.s2zpx1w@pty",
    "support_id": "",
    "support_msg": "🆘 Need Help?\n━━━━━━━━━━━━━━━━━━━━\nOur support team is ready to help.\nTap below to reach out.",
    "howtobuy_msg": "📖 How to Buy\n\n1. Pick a plan\n2. Pay via UPI\n3. Send screenshot + UTR\n4. Instant access",
    "proof_msg": "🎯 Proof of Our Delivery\n━━━━━━━━━━━━━━━━━━━━\nAll deliveries verified.\nJoin our channel for live proof & updates.",
    "proof_template": DEFAULT_PROOF_TEMPLATE,
    "default_plan_msg": DEFAULT_PLAN_MSG,
    "default_pay_msg": DEFAULT_PAY_MSG,
    "proof_channel": "",
    "premium_channel": "",
    "plan_photo": "",
    "protect_content": "1",
    "purge_delay_sec": str(DEFAULT_PURGE_DELAY_SEC),
    "qr_purge_delay_sec": str(QR_PURGE_DELAY_SEC),
    "start_plan_style": "primary",
    "start_bottom_style": "success",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

_USER_LAST_ACTION: dict[int, float] = {}
_PURGE_TASKS: dict[tuple[int, str], asyncio.Task] = {}


def _load_emoji_map_from_file(path: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    if not os.path.exists(path):
        logger.warning("Emoji file not found: %s", path)
        return mapping
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith(("=", "PACK:", "TITLE:", "COUNT:")):
                    continue
                if ". " in line[:6]:
                    prefix, rest = line.split(".", 1)
                    if prefix.strip().isdigit():
                        line = rest.strip()
                parts = line.rsplit(None, 1)
                if len(parts) != 2:
                    continue
                emoji_part, emoji_id = parts[0].strip(), parts[1].strip()
                if emoji_part and emoji_id.isdigit() and emoji_part not in mapping:
                    mapping[emoji_part] = emoji_id
    except Exception as exc:
        logger.exception("Failed to load emoji file: %s", exc)
    return mapping


PREMIUM_EMOJI_IDS = _load_emoji_map_from_file(EMOJI_FILE)
_EMOJI_SORTED = sorted(PREMIUM_EMOJI_IDS.keys(), key=len, reverse=True)
logger.info("Loaded %d premium emojis from %s", len(PREMIUM_EMOJI_IDS), EMOJI_FILE)


def build_entities(text: str):
    if not text:
        return "", []
    tag_re = re.compile(r"<(code|s|b)>(.*?)</\1>", re.DOTALL)
    chunks: list[str] = []
    spans: list[tuple[str, int, int]] = []
    cursor = 0
    clean_len = 0

    for match in tag_re.finditer(text):
        before = text[cursor:match.start()]
        chunks.append(before)
        clean_len += len(before)

        tag_name = match.group(1)
        inner = match.group(2)
        start_idx = clean_len
        chunks.append(inner)
        clean_len += len(inner)
        spans.append((tag_name, start_idx, start_idx + len(inner)))
        cursor = match.end()

    chunks.append(text[cursor:])
    clean = "".join(chunks)

    u16_offsets = []
    total_u16 = 0
    for ch in clean:
        u16_offsets.append(total_u16)
        total_u16 += 2 if ord(ch) > 0xFFFF else 1
    u16_offsets.append(total_u16)

    entities: list[MessageEntity] = []
    if clean:
        entities.append(MessageEntity(type=MessageEntity.BOLD, offset=0, length=u16_offsets[-1]))

    for tag_name, s_idx, e_idx in spans:
        if s_idx < len(u16_offsets) and e_idx < len(u16_offsets):
            length = u16_offsets[e_idx] - u16_offsets[s_idx]
            if tag_name == "code":
                entities.append(MessageEntity(type=MessageEntity.CODE, offset=u16_offsets[s_idx], length=length))
            elif tag_name == "s":
                entities.append(MessageEntity(type=MessageEntity.STRIKETHROUGH, offset=u16_offsets[s_idx], length=length))
            elif tag_name == "b":
                entities.append(MessageEntity(type=MessageEntity.BOLD, offset=u16_offsets[s_idx], length=length))

    if ENABLE_PREMIUM_EMOJI and _EMOJI_SORTED:
        used_ids: set[str] = set()
        idx = 0
        total_chars = len(clean)
        while idx < total_chars:
            matched_emoji = None
            for candidate in _EMOJI_SORTED:
                if clean.startswith(candidate, idx):
                    matched_emoji = candidate
                    break
            if matched_emoji:
                emoji_id = PREMIUM_EMOJI_IDS[matched_emoji]
                if emoji_id not in used_ids and idx + len(matched_emoji) <= total_chars:
                    used_ids.add(emoji_id)
                    entities.append(
                        MessageEntity(
                            type=MessageEntity.CUSTOM_EMOJI,
                            offset=u16_offsets[idx],
                            length=u16_offsets[idx + len(matched_emoji)] - u16_offsets[idx],
                            custom_emoji_id=emoji_id,
                        )
                    )
                idx += len(matched_emoji)
            else:
                idx += 1

    entities.sort(key=lambda e: e.offset)
    return clean, entities


def db():
    con = sqlite3.connect(DB_FILE, timeout=60, check_same_thread=False, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=60000")
    con.execute("PRAGMA cache_size=-64000")
    con.execute("PRAGMA temp_store=MEMORY")
    return con


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def esc(value) -> str:
    return html.escape("" if value is None else str(value))


def mask_value(raw: str, keep_start: int = 2, keep_end: int = 3) -> str:
    val = (raw or "").strip()
    if not val:
        return "***"
    if len(val) <= keep_start + keep_end:
        return val[0] + "***" + val[-1]
    return f"{val[:keep_start]}{'*' * (len(val) - keep_start - keep_end)}{val[-keep_end:]}"


def get_setting(key: str, default=None):
    fallback = PERMANENT_DEFAULTS.get(key, default)
    try:
        con = db()
        try:
            row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            if row is None or row["value"] is None or str(row["value"]).strip() == "":
                return fallback
            return row["value"]
        finally:
            con.close()
    except sqlite3.Error:
        return fallback


def set_setting(key: str, value: str):
    con = db()
    try:
        con.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
    finally:
        con.close()


def is_protected() -> bool:
    return get_setting("protect_content", "1") == "1"


def get_purge_delay(kind: str = "normal") -> int:
    if kind == "qr":
        raw = (get_setting("qr_purge_delay_sec", str(QR_PURGE_DELAY_SEC)) or "").strip()
        fallback = QR_PURGE_DELAY_SEC
    else:
        raw = (get_setting("purge_delay_sec", str(DEFAULT_PURGE_DELAY_SEC)) or "").strip()
        fallback = DEFAULT_PURGE_DELAY_SEC
    try:
        return max(0, min(int(raw), 86400))
    except ValueError:
        return fallback


def get_style(key: str, default: str) -> str:
    val = (get_setting(key, default) or default).strip().lower()
    return val if val in {"primary", "success", "danger"} else default


def track_msg(context, sent_msg, is_start: bool = False):
    if not sent_msg or not context:
        return
    tracked: list[int] = context.user_data.setdefault("tracked_msg_ids", [])
    mid = int(sent_msg.message_id)
    if mid not in tracked:
        tracked.append(mid)
    if is_start:
        context.user_data["start_msg_id"] = mid


async def purge_previous_chat(bot, chat_id: int, context, keep_start_only: bool = False):
    if not context:
        return
    tracked: list[int] = context.user_data.get("tracked_msg_ids") or []
    start_id = context.user_data.get("start_msg_id")
    remaining: list[int] = []
    to_delete: list[int] = []

    for mid in tracked:
        if keep_start_only and start_id is not None and mid == start_id:
            remaining.append(mid)
        else:
            to_delete.append(mid)

    context.user_data["tracked_msg_ids"] = remaining
    if not keep_start_only:
        context.user_data.pop("start_msg_id", None)

    if to_delete:
        await asyncio.gather(*(bot.delete_message(chat_id, mid) for mid in to_delete), return_exceptions=True)


def schedule_purge(bot, chat_id: int, context, msg_ids: list[int], kind: str = "normal"):
    """Delete given message IDs after delay (1 min normal, 10 min QR/buying), keeping /start safe."""
    delay = get_purge_delay(kind)
    task_key = (chat_id, kind)
    old_task = _PURGE_TASKS.get(task_key)
    if old_task and not old_task.done():
        old_task.cancel()
    if delay <= 0 or not msg_ids:
        return

    start_id = context.user_data.get("start_msg_id") if context else None
    target_ids = [int(m) for m in msg_ids if start_id is None or int(m) != int(start_id)]
    if not target_ids:
        return

    async def _worker():
        try:
            await asyncio.sleep(delay)
            tracked: list[int] = context.user_data.get("tracked_msg_ids") or []
            context.user_data["tracked_msg_ids"] = [m for m in tracked if m not in set(target_ids)]
            await asyncio.gather(
                *(bot.delete_message(chat_id, mid) for mid in target_ids),
                return_exceptions=True,
            )
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("purge (%s) error: %s", kind, exc)

    _PURGE_TASKS[task_key] = asyncio.create_task(_worker())


def init_db():
    con = db()
    try:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                last_name TEXT,
                registered_at TEXT NOT NULL,
                premium_until TEXT,
                status TEXT DEFAULT 'active'
            );
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS plans(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                price REAL NOT NULL,
                validity_days INTEGER NOT NULL,
                premium_link TEXT,
                plan_message TEXT,
                pay_message TEXT,
                image_file_id TEXT,
                enabled INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS demo_media(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                media_type TEXT,
                file_id TEXT,
                sort_order INTEGER DEFAULT 0,
                plan_id INTEGER DEFAULT NULL
            );
            CREATE TABLE IF NOT EXISTS payments(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                plan_id INTEGER NOT NULL,
                plan_name TEXT,
                amount REAL,
                validity INTEGER,
                screenshot_file_id TEXT,
                utr TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                rejection_reason TEXT,
                created_at TEXT NOT NULL,
                approved_at TEXT
            );
            CREATE TABLE IF NOT EXISTS broadcasts(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content_type TEXT,
                file_id TEXT,
                text TEXT,
                target TEXT,
                created_at TEXT,
                total INTEGER,
                success INTEGER,
                failed INTEGER
            );
            CREATE TABLE IF NOT EXISTS logs(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event TEXT,
                details TEXT,
                created_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_payments_user ON payments(user_id);
            CREATE INDEX IF NOT EXISTS idx_payments_status ON payments(status);
            CREATE INDEX IF NOT EXISTS idx_users_status ON users(status);
            """
        )
        for key, val in PERMANENT_DEFAULTS.items():
            con.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (key, val))

        cur = con.execute("SELECT value FROM settings WHERE key='welcome_text'").fetchone()
        if cur and cur["value"] == DEFAULT_WELCOME:
            con.execute("UPDATE settings SET value=? WHERE key='welcome_text'", (WELCOME_TEXT_DEFAULT,))

        u_cols = {r["name"] for r in con.execute("PRAGMA table_info(users)").fetchall()}
        if "premium_until" not in u_cols:
            con.execute("ALTER TABLE users ADD COLUMN premium_until TEXT")
        if "status" not in u_cols:
            con.execute("ALTER TABLE users ADD COLUMN status TEXT DEFAULT 'active'")

        p_cols = {r["name"] for r in con.execute("PRAGMA table_info(plans)").fetchall()}
        for col in ("premium_link", "plan_message", "pay_message", "image_file_id"):
            if col not in p_cols:
                con.execute(f"ALTER TABLE plans ADD COLUMN {col} TEXT")
        if "enabled" not in p_cols:
            con.execute("ALTER TABLE plans ADD COLUMN enabled INTEGER DEFAULT 1")

        d_cols = {r["name"] for r in con.execute("PRAGMA table_info(demo_media)").fetchall()}
        if "plan_id" not in d_cols:
            con.execute("ALTER TABLE demo_media ADD COLUMN plan_id INTEGER DEFAULT NULL")

        pay_cols = {r["name"] for r in con.execute("PRAGMA table_info(payments)").fetchall()}
        for col in ("rejection_reason", "approved_at"):
            if col not in pay_cols:
                con.execute(f"ALTER TABLE payments ADD COLUMN {col} TEXT")

        plan_count = con.execute("SELECT COUNT(*) AS c FROM plans").fetchone()["c"]
        if plan_count == 0:
            seed_plans = [
                ("Mo0m&son🫦 — ₹40 🔥 75% OFF", 40.0, LIFETIME_DAYS, "https://t.me/+JAf5ASvtLrliYzhl", "━━━━━━━━━━━━━━━\n🔥 75% OFF\n🏷 MRP: <s>₹159</s> → ₹40\n💸 You Save: ₹119 (75% OFF)\n━━━━━━━━━━━━━━━\n\n✨ Mo0m&son🫦 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹40 (<s>₹159</s> 75% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 75% OFF\n🏷 MRP: <s>₹159</s> → ₹40  (You Save ₹119)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: Mo0m&son🫦\n💰 Amount: ₹40\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹40 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("Snapchat Leaks👻 — ₹50 🔥 90% OFF", 50.0, LIFETIME_DAYS, "https://t.me/+06Vq-5EdTQMzYjc1", "━━━━━━━━━━━━━━━\n🔥 90% OFF\n🏷 MRP: <s>₹499</s> → ₹50\n💸 You Save: ₹449 (90% OFF)\n━━━━━━━━━━━━━━━\n\n✨ Snapchat Leaks👻 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹50 (<s>₹499</s> 90% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 90% OFF\n🏷 MRP: <s>₹499</s> → ₹50  (You Save ₹449)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: Snapchat Leaks👻\n💰 Amount: ₹50\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹50 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("INDIAN DESI🥵 — ₹45", 45.0, LIFETIME_DAYS, "https://t.me/+7MOzaD6XpuVkYTk1", "🏷 MRP: <s>₹135</s> → ₹45\n━━━━━━━━━━━━━━━\n💰 Price: ₹45\n━━━━━━━━━━━━━━━\n\n✨ INDIAN DESI🥵 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹45\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 0% OFF\n🏷 MRP: <s>₹135</s> → ₹45  (You Save ₹90)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: INDIAN DESI🥵\n💰 Amount: ₹45\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹45 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("Desi Drama🥵 — ₹40 🔥 60% OFF", 40.0, LIFETIME_DAYS, "https://t.me/+ZM5_x0963I5kN2Fl", "━━━━━━━━━━━━━━━\n🔥 60% OFF\n🏷 MRP: <s>₹100</s> → ₹40\n💸 You Save: ₹60 (60% OFF)\n━━━━━━━━━━━━━━━\n\n✨ Desi Drama🥵 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹40 (<s>₹100</s> 60% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 60% OFF\n🏷 MRP: <s>₹100</s> → ₹40  (You Save ₹60)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: Desi Drama🥵\n💰 Amount: ₹40\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹40 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("BHA! B€HEN/bro& sis — ₹60 🔥 60% OFF", 60.0, LIFETIME_DAYS, "https://t.me/+So1J-Db3n55kMzM1", "━━━━━━━━━━━━━━━\n🔥 60% OFF\n🏷 MRP: <s>₹150</s> → ₹60\n💸 You Save: ₹90 (60% OFF)\n━━━━━━━━━━━━━━━\n\n✨ BHA! B€HEN/bro& sis ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹60 (<s>₹150</s> 60% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 60% OFF\n🏷 MRP: <s>₹150</s> → ₹60  (You Save ₹90)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: BHA! B€HEN/bro& sis\n💰 Amount: ₹60\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹60 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("Insta Models💃 — ₹149 🔥 70% OFF", 149.0, LIFETIME_DAYS, "https://t.me/+xIpfXZ8sFi02Zjhl", "━━━━━━━━━━━━━━━\n🔥 70% OFF\n🏷 MRP: <s>₹498</s> → ₹149\n💸 You Save: ₹349 (70% OFF)\n━━━━━━━━━━━━━━━\n\n✨ Insta Models💃 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹149 (<s>₹498</s> 70% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 70% OFF\n🏷 MRP: <s>₹498</s> → ₹149  (You Save ₹349)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: Insta Models💃\n💰 Amount: ₹149\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹149 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("All in one 👄 — ₹200 🔥 80% OFF", 200.0, LIFETIME_DAYS, "https://t.me/+JAf5ASvtLrliYzhl", "━━━━━━━━━━━━━━━\n🔥 80% OFF\n🏷 MRP: <s>₹1000</s> → ₹200\n💸 You Save: ₹800 (80% OFF)\n━━━━━━━━━━━━━━━\n\n✨ All in one 👄 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹200 (<s>₹1000</s> 80% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 80% OFF\n🏷 MRP: <s>₹1000</s> → ₹200  (You Save ₹800)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: All in one 👄\n💰 Amount: ₹200\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹200 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("🌚Special Lifetime 🥵 — ₹750 🔥 25% OFF", 750.0, LIFETIME_DAYS, "https://t.me/+06Vq-5EdTQMzYjc1", "━━━━━━━━━━━━━━━\n🔥 25% OFF\n🏷 MRP: <s>₹1000</s> → ₹750\n💸 You Save: ₹250 (25% OFF)\n━━━━━━━━━━━━━━━\n\n✨ 🌚Special Lifetime 🥵 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹750 (<s>₹1000</s> 25% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 25% OFF\n🏷 MRP: <s>₹1000</s> → ₹750  (You Save ₹250)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: 🌚Special Lifetime 🥵\n💰 Amount: ₹750\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹750 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
            ]
            for row in seed_plans:
                con.execute(
                    "INSERT INTO plans(name, price, validity_days, premium_link, plan_message, pay_message, enabled) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?)",
                    row,
                )
    finally:
        con.close()


def log_event(event: str, details: str = ""):
    try:
        con = db()
        try:
            con.execute("INSERT INTO logs(event, details, created_at) VALUES(?, ?, ?)", (event, details, now_iso()))
        finally:
            con.close()
    except Exception as exc:
        logger.warning("log_event failed: %s", exc)


def register_user(user):
    if not user:
        return
    con = db()
    try:
        con.execute(
            "INSERT INTO users(id, username, first_name, last_name, registered_at) VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET username=excluded.username, first_name=excluded.first_name, last_name=excluded.last_name",
            (user.id, user.username or "", user.first_name or "", user.last_name or "", now_iso()),
        )
    finally:
        con.close()


def current_admin_ids() -> set[int]:
    ids = set(ADMIN_IDS)
    extra = get_setting("extra_admins", "") or ""
    for item in extra.split(","):
        val = item.strip()
        if val.isdigit():
            ids.add(int(val))
    return ids


def admin_only(obj) -> bool:
    user = getattr(obj, "effective_user", None) or getattr(obj, "from_user", None)
    return bool(user and user.id in current_admin_ids())


def safe_name(user) -> str:
    if user.username:
        return "@" + user.username
    full = (user.first_name or "") + ((" " + user.last_name) if user.last_name else "")
    return full.strip() or str(user.id)


def is_user_blocked(uid: int) -> bool:
    con = db()
    try:
        row = con.execute("SELECT status FROM users WHERE id=?", (uid,)).fetchone()
        return bool(row and (row["status"] or "active") == "blocked")
    finally:
        con.close()


def check_rate_limit(uid: int) -> bool:
    now_ts = time.monotonic()
    prev = _USER_LAST_ACTION.get(uid, 0.0)
    if now_ts - prev < 1.2:
        return False
    _USER_LAST_ACTION[uid] = now_ts
    return True


async def answer(q, text=None, alert=False):
    try:
        if text:
            await q.answer(text, show_alert=alert)
        else:
            await q.answer()
    except TelegramError:
        pass


def btn(text: str, callback_data=None, url=None, style=None):
    kwargs = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if style not in {"primary", "success", "danger"}:
        return InlineKeyboardButton(**kwargs)
    try:
        return InlineKeyboardButton(**kwargs, style=style)
    except TypeError:
        try:
            return InlineKeyboardButton(**kwargs, api_kwargs={"style": style})
        except TypeError:
            return InlineKeyboardButton(**kwargs)


def back_kb(target: str = "admin:menu"):
    return InlineKeyboardMarkup([[btn("🔙 Back", target, style="primary")]])


def start_menu_keyboard(plans):
    top_style = get_style("start_plan_style", "primary")
    bottom_style = get_style("start_bottom_style", "success")
    rows = [[btn(f"💎 {p['name']}", f"plan:view:{p['id']}", style=top_style)] for p in plans]
    rows.append([
        btn("📖 How to Buy", "menu:howtobuy", style=bottom_style),
        btn("🆘 Support", "menu:support", style=bottom_style),
    ])
    rows.append([btn("🎯 Proof of Delivery", "menu:proof", style=bottom_style)])
    return InlineKeyboardMarkup(rows)


def admin_main_keyboard():
    return InlineKeyboardMarkup([
        [btn("📊 Dashboard", "admin:dashboard", style="success"), btn("💎 Plans", "admin:plans", style="success")],
        [btn("✏️ Edit Welcome Text", "admin:set:welcome_text", style="primary"), btn("✏️ Edit How to Buy", "admin:set:howtobuy_msg", style="primary")],
        [btn("✏️ Edit Support Text", "admin:set:support_msg", style="primary"), btn("✏️ Edit Proof Menu", "admin:set:proof_msg", style="primary")],
        [btn("🧾 Edit Proof Template", "admin:set:proof_template", style="primary"), btn("🏦 Edit UPI ID", "admin:set:upi_id", style="primary")],
        [btn("📝 Edit Plan Default", "admin:set:default_plan_msg", style="primary"), btn("💳 Edit Pay Default", "admin:set:default_pay_msg", style="primary")],
        [btn("📤 Forward Proof", "admin:proof:send", style="primary"), btn("📢 Broadcast", "admin:broadcast", style="primary")],
        [btn("🎨 Button Colours", "admin:colors", style="primary"), btn("⏱ Purge Delay (1m)", "admin:set:purge_delay_sec", style="primary")],
        [btn("💳 QR Purge (10m)", "admin:set:qr_purge_delay_sec", style="primary"), btn("⚙️ Bot Settings", "admin:settings", style="primary")],
        [btn("🖼️ Welcome Media", "admin:welcome", style="primary"), btn("🥵 Demo Videos", "admin:demo", style="danger")],
        [btn("🛡 Content Protection", "admin:protect", style="primary"), btn("🧬 Clone Bot", "admin:clone_bot", style="danger")],
        [btn("🏷 Change Bot Name", "admin:change_name", style="primary"), btn("🖼 Change Bot Photo", "admin:change_photo", style="primary")],
        [btn("📤 Export DB+Media", "admin:db:export", style="success"), btn("📥 Import DB+Media", "admin:db:import", style="danger")],
        [btn("💾 Backup SQLite", "admin:db:backup", style="primary")],
    ])


def fetch_enabled_plans():
    con = db()
    try:
        return con.execute("SELECT * FROM plans WHERE enabled=1 ORDER BY id ASC").fetchall()
    finally:
        con.close()


def fetch_all_plans():
    con = db()
    try:
        return con.execute("SELECT * FROM plans ORDER BY id ASC").fetchall()
    finally:
        con.close()


def fetch_plan(pid: int):
    con = db()
    try:
        return con.execute("SELECT * FROM plans WHERE id=?", (pid,)).fetchone()
    finally:
        con.close()


def fetch_payment(pid: int):
    con = db()
    try:
        return con.execute("SELECT * FROM payments WHERE id=?", (pid,)).fetchone()
    finally:
        con.close()


async def send_msg(bot, chat_id, text, reply_markup=None, context=None, is_start: bool = False):
    clean, ents = build_entities(text)
    protect = is_protected()
    sent = None
    for kwargs in (
        {"entities": ents, "reply_markup": reply_markup, "protect_content": protect},
        {"reply_markup": reply_markup, "protect_content": protect},
    ):
        try:
            sent = await bot.send_message(chat_id, clean, **kwargs)
            break
        except TelegramError as exc:
            logger.warning("send_msg fallback: %s", exc)
    if sent is None:
        plain = "".join(ch for ch in clean if ord(ch) < 0x1F000)
        sent = await bot.send_message(chat_id, plain, reply_markup=reply_markup, protect_content=protect)
    if context is not None:
        track_msg(context, sent, is_start=is_start)
    return sent


async def reply_msg(update, text, reply_markup=None, context=None):
    if not update.message:
        return None
    clean, ents = build_entities(text)
    protect = is_protected()
    sent = None
    for kwargs in (
        {"entities": ents, "reply_markup": reply_markup, "protect_content": protect},
        {"reply_markup": reply_markup, "protect_content": protect},
    ):
        try:
            sent = await update.message.reply_text(clean, **kwargs)
            break
        except TelegramError as exc:
            logger.warning("reply_msg fallback: %s", exc)
    if sent is None:
        plain = "".join(ch for ch in clean if ord(ch) < 0x1F000)
        sent = await update.message.reply_text(plain, reply_markup=reply_markup, protect_content=protect)
    if context is not None:
        track_msg(context, sent)
    return sent


async def reply_q(q, text, reply_markup=None, context=None):
    clean, ents = build_entities(text)
    protect = is_protected()
    sent = None
    for kwargs in (
        {"entities": ents, "reply_markup": reply_markup, "protect_content": protect},
        {"reply_markup": reply_markup, "protect_content": protect},
    ):
        try:
            sent = await q.message.reply_text(clean, **kwargs)
            break
        except TelegramError as exc:
            logger.warning("reply_q fallback: %s", exc)
    if sent is None:
        plain = "".join(ch for ch in clean if ord(ch) < 0x1F000)
        sent = await q.message.reply_text(plain, reply_markup=reply_markup, protect_content=protect)
    if context is not None:
        track_msg(context, sent)
    return sent


async def edit_msg(q, text, reply_markup=None):
    clean, ents = build_entities(text)
    for kwargs in (
        {"entities": ents, "reply_markup": reply_markup},
        {"reply_markup": reply_markup},
    ):
        try:
            return await q.edit_message_text(clean, **kwargs)
        except TelegramError as exc:
            logger.warning("edit_msg fallback: %s", exc)
    plain = "".join(ch for ch in clean if ord(ch) < 0x1F000)
    try:
        return await q.edit_message_text(plain, reply_markup=reply_markup)
    except TelegramError:
        return await reply_q(q, text, reply_markup)


async def send_html(bot, chat_id, text, reply_markup=None, context=None):
    protect = is_protected()
    try:
        sent = await bot.send_message(
            chat_id,
            text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            protect_content=protect,
            disable_web_page_preview=True,
        )
        if context is not None:
            track_msg(context, sent)
        return sent
    except TelegramError as exc:
        logger.warning("send_html failed: %s", exc)
        return None


async def send_photo_msg(bot, chat_id, photo, text, reply_markup=None, force_protect=None, context=None):
    clean, ents = build_entities(text)
    protect = is_protected() if force_protect is None else force_protect
    sent = None
    for kwargs in (
        {"caption": clean, "caption_entities": ents, "reply_markup": reply_markup, "protect_content": protect},
        {"caption": clean, "reply_markup": reply_markup, "protect_content": protect},
    ):
        try:
            sent = await bot.send_photo(chat_id, photo, **kwargs)
            break
        except TelegramError as exc:
            logger.warning("send_photo_msg fallback: %s", exc)
    if sent is None:
        plain = "".join(ch for ch in clean if ord(ch) < 0x1F000)
        sent = await bot.send_photo(chat_id, photo, caption=plain, reply_markup=reply_markup, protect_content=protect)
    if context is not None:
        track_msg(context, sent)
    return sent


async def send_start_screen(bot, chat_id: int, context):
    await purge_previous_chat(bot, chat_id, context, keep_start_only=False)
    welcome_image = get_setting("welcome_image", "") or ""
    welcome_videos_raw = get_setting("welcome_videos", "") or ""
    welcome_text = get_setting("welcome_text", WELCOME_TEXT_DEFAULT) or WELCOME_TEXT_DEFAULT
    plans = fetch_enabled_plans()
    protect = is_protected()
    current_ids: list[int] = []

    if welcome_image:
        try:
            img_msg = await bot.send_photo(chat_id, welcome_image, protect_content=protect, has_spoiler=True)
            track_msg(context, img_msg)
            current_ids.append(img_msg.message_id)
        except TelegramError as exc:
            logger.warning("welcome_image send failed: %s", exc)

    if welcome_videos_raw:
        try:
            vids = json.loads(welcome_videos_raw)
        except Exception:
            vids = []
        vids = [v for v in vids if v][:10]
        if vids:
            try:
                media = [InputMediaVideo(v, has_spoiler=True) for v in vids]
                vid_msgs = await bot.send_media_group(chat_id, media=media, protect_content=protect)
                for m in vid_msgs:
                    track_msg(context, m)
                    current_ids.append(m.message_id)
            except TelegramError as exc:
                logger.warning("welcome_videos send failed: %s", exc)

    kb = start_menu_keyboard(plans)
    main_msg = await send_msg(bot, chat_id, welcome_text, reply_markup=kb, context=context, is_start=True)
    if main_msg:
        current_ids.append(main_msg.message_id)
    extra_ids = [mid for mid in current_ids if main_msg is None or mid != main_msg.message_id]
    schedule_purge(bot, chat_id, context, extra_ids, kind="normal")
    return main_msg


def format_proof_caption(payment_id: int, plan_name: str, amount: float, validity_days: int, user_id: int, utr: str, bot_username: str) -> str:
    tpl = get_setting("proof_template", DEFAULT_PROOF_TEMPLATE) or DEFAULT_PROOF_TEMPLATE
    validity_label = "Lifetime" if int(validity_days or 0) >= LIFETIME_DAYS else f"{int(validity_days or 30)} days"
    date_str = datetime.now(timezone.utc).strftime("%d %b %Y · %I:%M %p UTC")
    order_code = f"ORD{payment_id:04d}"
    bot_mention = f"@{bot_username}" if bot_username else "Official Bot"
    return (
        tpl.replace("{payment_id}", str(payment_id))
        .replace("{plan_name}", plan_name or "Premium")
        .replace("{amount}", f"{float(amount or 0):g}")
        .replace("{validity_label}", validity_label)
        .replace("{masked_user}", mask_value(str(user_id), 2, 3))
        .replace("{masked_utr}", mask_value(str(utr or ""), 2, 3))
        .replace("{order_code}", mask_value(order_code, 3, 2))
        .replace("{date_str}", date_str)
        .replace("{bot_mention}", bot_mention)
    )


async def send_proof_to_channel(bot, proof_text: str, photo_file_id: str | None = None, reply_markup=None, source_chat_id=None, source_message_id=None):
    proof = (get_setting("proof_channel", "") or "").strip()
    if not proof:
        return False
    if proof.startswith(("https://t.me/", "t.me/")):
        slug = proof.rstrip("/").split("/")[-1]
        target_channel = slug if slug.startswith("+") else ("@" + slug)
    else:
        target_channel = proof

    try:
        if source_chat_id and source_message_id:
            await bot.forward_message(chat_id=target_channel, from_chat_id=source_chat_id, message_id=source_message_id)
        elif photo_file_id:
            await send_photo_msg(bot, target_channel, photo_file_id, proof_text or "✅ Verified Proof", reply_markup=reply_markup)
        else:
            await send_msg(bot, target_channel, proof_text or "✅ Verified Proof", reply_markup=reply_markup)
        return True
    except TelegramError as exc:
        logger.warning("proof channel send failed: %s", exc)
        return False


async def _broadcast_new_purchase(bot, plan_name, amount, payment_id, screenshot_file_id, user_id=0, utr="", validity_days=30):
    me = await bot.get_me()
    proof_text = format_proof_caption(
        payment_id=payment_id,
        plan_name=plan_name,
        amount=amount,
        validity_days=validity_days,
        user_id=user_id,
        utr=utr,
        bot_username=me.username or "",
    )
    kb = InlineKeyboardMarkup([
        [btn(f"🛒 Buy now — @{me.username}", url=f"https://t.me/{me.username}", style="success")] if me.username else [btn("💎 Buy Now", "menu:home", style="success")]
    ])

    await send_proof_to_channel(bot, proof_text=proof_text, photo_file_id=screenshot_file_id, reply_markup=kb)

    con = db()
    try:
        rows = con.execute("SELECT id FROM users WHERE status='active'").fetchall()
    finally:
        con.close()

    sem = asyncio.Semaphore(20)

    async def one(uid):
        async with sem:
            for _ in range(3):
                try:
                    if screenshot_file_id:
                        await send_photo_msg(bot, uid, screenshot_file_id, proof_text, reply_markup=kb)
                    else:
                        await send_msg(bot, uid, proof_text, reply_markup=kb)
                    return
                except RetryAfter as exc:
                    await asyncio.sleep(float(exc.retry_after) + 0.5)
                except TelegramError:
                    return

    await asyncio.gather(*(one(r["id"]) for r in rows))


async def _run_broadcast(bot, content: dict, target: str, admin_chat_id: int):
    con = db()
    try:
        if target == "premium":
            rows = con.execute(
                "SELECT id FROM users WHERE status='active' AND premium_until IS NOT NULL AND premium_until > ?",
                (now_iso(),),
            ).fetchall()
        elif target == "free":
            rows = con.execute(
                "SELECT id FROM users WHERE status='active' AND (premium_until IS NULL OR premium_until <= ?)",
                (now_iso(),),
            ).fetchall()
        else:
            rows = con.execute("SELECT id FROM users WHERE status='active'").fetchall()
    finally:
        con.close()

    ids = [r["id"] for r in rows]
    total = len(ids)
    success = 0
    failed = 0
    sem = asyncio.Semaphore(20)

    async def _send_one(uid: int):
        nonlocal success, failed
        async with sem:
            for _ in range(3):
                try:
                    ctype = content.get("type")
                    fid = content.get("file_id")
                    txt = content.get("text") or ""
                    if ctype == "photo":
                        await send_photo_msg(bot, uid, fid, txt)
                    elif ctype == "video":
                        clean, ents = build_entities(txt)
                        await bot.send_video(uid, fid, caption=clean, caption_entities=ents, protect_content=is_protected())
                    elif ctype == "animation":
                        clean, ents = build_entities(txt)
                        await bot.send_animation(uid, fid, caption=clean, caption_entities=ents, protect_content=is_protected())
                    elif ctype == "document":
                        clean, ents = build_entities(txt)
                        await bot.send_document(uid, fid, caption=clean, caption_entities=ents, protect_content=is_protected())
                    else:
                        await send_msg(bot, uid, txt)
                    success += 1
                    return
                except RetryAfter as exc:
                    await asyncio.sleep(float(exc.retry_after) + 0.5)
                except TelegramError:
                    failed += 1
                    return
            failed += 1

    await asyncio.gather(*(_send_one(uid) for uid in ids))
    try:
        con = db()
        try:
            con.execute(
                "INSERT INTO broadcasts(content_type, file_id, text, target, created_at, total, success, failed) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                (content.get("type", "text"), content.get("file_id", ""), content.get("text", ""), target, now_iso(), total, success, failed),
            )
        finally:
            con.close()
        await send_msg(bot, admin_chat_id, f"📢 Broadcast Complete\n\n👥 Total: {total}\n✅ Success: {success}\n❌ Failed: {failed}")
    except TelegramError:
        pass


async def send_plan_demo_batch(bot, chat_id: int, pid: int, context):
    con = db()
    try:
        rows = con.execute(
            "SELECT media_type, file_id FROM demo_media WHERE plan_id IS NULL OR plan_id=? ORDER BY sort_order ASC, id ASC",
            (pid,),
        ).fetchall()
    finally:
        con.close()

    protect = is_protected()
    photos = [r["file_id"] for r in rows if r["media_type"] == "photo" and r["file_id"]]
    videos = [r["file_id"] for r in rows if r["media_type"] == "video" and r["file_id"]]
    others = [(r["media_type"], r["file_id"]) for r in rows if r["media_type"] not in ("photo", "video") and r["file_id"]]
    current_ids: list[int] = []

    if photos:
        try:
            msgs = await bot.send_media_group(chat_id, media=[InputMediaPhoto(fid, has_spoiler=True) for fid in photos[:10]], protect_content=protect)
            for m in msgs:
                track_msg(context, m)
                current_ids.append(m.message_id)
        except TelegramError as exc:
            logger.warning("photo demo batch failed: %s", exc)

    if videos:
        try:
            msgs = await bot.send_media_group(chat_id, media=[InputMediaVideo(fid, has_spoiler=True) for fid in videos[:10]], protect_content=protect)
            for m in msgs:
                track_msg(context, m)
                current_ids.append(m.message_id)
        except TelegramError as exc:
            logger.warning("video demo batch failed: %s", exc)

    for kind, fid in others[:5]:
        try:
            if kind == "animation":
                sent = await bot.send_animation(chat_id, fid, has_spoiler=True, protect_content=protect)
            else:
                sent = await bot.send_document(chat_id, fid, protect_content=protect)
            track_msg(context, sent)
            current_ids.append(sent.message_id)
        except TelegramError as exc:
            logger.warning("%s demo failed: %s", kind, exc)

    plan = fetch_plan(pid)
    if not plan:
        return None
    price_num = int(round(float(plan["price"])))
    tpl = get_setting("default_plan_msg", DEFAULT_PLAN_MSG) or DEFAULT_PLAN_MSG
    default_msg = tpl.replace("{plan_name}", plan["name"]).replace("{price}", str(price_num))
    msg_text = plan["plan_message"] or default_msg
    kb = InlineKeyboardMarkup([
        [btn("💳 Pay Now (Secure UPI)", f"plan:pay:{pid}", style="danger")],
        [btn("🔙 Back to Plans", "menu:home", style="danger")],
    ])
    main = await send_html(bot, chat_id, msg_text, reply_markup=kb, context=context) or await send_msg(bot, chat_id, msg_text, reply_markup=kb, context=context)
    if main:
        current_ids.append(main.message_id)
    schedule_purge(bot, chat_id, context, current_ids, kind="qr")
    return main


async def menu_home(q, context):
    await answer(q)
    await send_start_screen(context.bot, q.message.chat_id, context)


async def menu_howtobuy(q, context):
    await answer(q)
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    msg = get_setting("howtobuy_msg", "") or "📖 How to Buy"
    sent = await send_msg(context.bot, q.message.chat_id, msg, reply_markup=back_kb("menu:home"), context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="normal")


async def menu_support(q, context):
    await answer(q)
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    msg = get_setting("support_msg", "") or "🆘 Need Help?"
    kb = InlineKeyboardMarkup([
        [btn("💬 Contact Support", "menu:support:contact", style="success")],
        [btn("🔙 Cancel", "menu:home", style="danger")],
    ])
    sent = await send_msg(context.bot, q.message.chat_id, msg, reply_markup=kb, context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="normal")


async def menu_support_contact(q, context):
    support = (get_setting("support_id", "") or "").strip()
    if not support:
        await answer(q, "⚠️ Support not configured", True)
        return
    await answer(q)
    url = support if support.startswith(("http", "tg://")) else f"https://t.me/{support.lstrip('@')}"
    msg = f"💬 Contact Support\n━━━━━━━━━━━━━━━━━━━━\n👤 Support: {support}\nTap below to open chat."
    kb = InlineKeyboardMarkup([
        [btn("💬 Open Support", url=url, style="success")],
        [btn("🔙 Back", "menu:support", style="primary")],
    ])
    await edit_msg(q, msg, reply_markup=kb)


async def menu_proof(q, context):
    await answer(q)
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    proof = (get_setting("proof_channel", "") or "").strip()
    rows = []
    if proof:
        url = proof if proof.startswith(("http", "tg://")) else f"https://t.me/{proof.lstrip('@')}"
        rows.append([btn("🏪 Join Our Channel", url=url, style="success")])
    rows.append([btn("🔙 Back", "menu:home", style="primary")])
    msg = get_setting("proof_msg", "") or "🎯 Proof of Our Delivery"
    sent = await send_msg(context.bot, q.message.chat_id, msg, reply_markup=InlineKeyboardMarkup(rows), context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="normal")


async def plan_view(q, context, pid: int):
    await answer(q)
    plan = fetch_plan(pid)
    if not plan or not plan["enabled"]:
        await reply_q(q, "❌ Plan not available", context=context)
        return
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    await send_plan_demo_batch(context.bot, q.message.chat_id, pid, context)


async def plan_pay(q, context, pid: int):
    await answer(q)
    plan = fetch_plan(pid)
    if not plan or not plan["enabled"]:
        await reply_q(q, "❌ Plan not available", context=context)
        return
    upi = (get_setting("upi_id", "") or "").strip()
    if not upi:
        await reply_q(q, "⚠️ UPI not configured", context=context)
        return
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)

    price = float(plan["price"])
    price_int = int(round(price))
    amount = f"{price:.2f}".rstrip("0").rstrip(".")
    uri = "upi://pay?" + urllib.parse.urlencode({"pa": upi, "pn": "Premium", "am": amount, "cu": "INR"})
    qr_buf = io.BytesIO()
    try:
        qrcode.make(uri).save(qr_buf, format="PNG")
    except Exception as exc:
        logger.exception("QR gen failed: %s", exc)
        await send_msg(context.bot, q.message.chat_id, "❌ Could not generate QR. Contact support.", context=context)
        return
    qr_buf.seek(0)

    mrp_val = int(round(price * 3))
    saved_val = max(0, mrp_val - price_int)
    short_name = plan["name"].split(" — ")[0].strip() if " — " in plan["name"] else plan["name"]
    pay_tpl = get_setting("default_pay_msg", DEFAULT_PAY_MSG) or DEFAULT_PAY_MSG
    default_msg = (
        pay_tpl.replace("{mrp}", str(mrp_val))
        .replace("{price}", str(price_int))
        .replace("{saved}", str(saved_val))
        .replace("{short_name}", short_name)
        .replace("{upi}", esc(upi))
    )
    msg_text = (plan["pay_message"] or default_msg).replace("{upi}", upi)
    kb = InlineKeyboardMarkup([
        [btn("✅ Verify Payment", f"plan:verify:{pid}", style="success")],
        [btn("🔙 Back to Plans", "menu:home", style="primary")],
    ])
    sent_qr = None
    try:
        sent_qr = await context.bot.send_photo(
            q.message.chat_id,
            qr_buf,
            caption=msg_text,
            parse_mode="HTML",
            reply_markup=kb,
            protect_content=is_protected(),
        )
        track_msg(context, sent_qr)
    except TelegramError as exc:
        logger.warning("HTML photo caption failed: %s", exc)
        sent_qr = await send_photo_msg(context.bot, q.message.chat_id, qr_buf, msg_text, reply_markup=kb, context=context)
    if sent_qr:
        schedule_purge(context.bot, q.message.chat_id, context, [sent_qr.message_id], kind="qr")


async def verify_start(q, context, pid: int):
    await answer(q)
    plan = fetch_plan(pid)
    if not plan:
        await reply_q(q, "❌ Plan not found", context=context)
        return
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    context.user_data["verify_plan_id"] = pid
    context.user_data["verify_state"] = "awaiting_screenshot"
    sent = await send_msg(
        context.bot,
        q.message.chat_id,
        "📱 Send your payment screenshot now\n\nMake sure the transaction ID is clearly visible.",
        reply_markup=back_kb("menu:home"),
        context=context,
    )
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="qr")


async def verify_handle_message(update: Update, context):
    state = context.user_data.get("verify_state")
    if not state or not update.message:
        return False
    msg = update.message
    uid = msg.from_user.id

    if state == "awaiting_screenshot":
        if not msg.photo:
            await reply_msg(update, "❌ Please send a photo", context=context)
            return True
        context.user_data["verify_screenshot"] = msg.photo[-1].file_id
        context.user_data["verify_state"] = "awaiting_utr"
        sent = await reply_msg(
            update,
            "✅ Payment screenshot prapt ho gaya!\n"
            "━━━━━━━━━━━━━━━\n"
            "🧾 Antim step — UTR / Transaction ID bhejein\n\n"
            "• Payment app se UTR / Txn ID copy karein.\n"
            "• Sirf numbers bhejein (minimum 6 digits/characters).\n\n"
            "⚠️ Valid UTR ke bina order forward nahi hoga.",
            context=context,
        )
        if sent:
            schedule_purge(context.bot, msg.chat_id, context, [sent.message_id], kind="qr")
        return True

    if state == "awaiting_utr":
        utr = (msg.text or "").strip()
        if len(utr) < 6 or not re.fullmatch(r"[A-Za-z0-9_-]{6,40}", utr):
            await reply_msg(update, "❌ Valid UTR / Transaction ID bhejein (6+ characters).", context=context)
            return True

        now_ts = time.monotonic()
        last_submit = context.user_data.get("last_utr_submit", 0.0)
        if now_ts - last_submit < VERIFY_COOLDOWN_SEC:
            await reply_msg(update, "⏳ Thoda ruk kar try karein.", context=context)
            return True

        pid = context.user_data.get("verify_plan_id")
        screenshot = context.user_data.get("verify_screenshot")
        plan = fetch_plan(pid) if pid else None
        if not plan:
            for k in ("verify_state", "verify_plan_id", "verify_screenshot"):
                context.user_data.pop(k, None)
            await reply_msg(update, "❌ Plan no longer exists", context=context)
            return True

        con = db()
        try:
            dup_utr = con.execute("SELECT id FROM payments WHERE utr=?", (utr,)).fetchone()
            if dup_utr:
                await reply_msg(update, "⚠️ Yeh UTR pehle hi use ho chuka hai.", context=context)
                return True
            pending_row = con.execute(
                "SELECT id FROM payments WHERE user_id=? AND status='pending'",
                (uid,),
            ).fetchone()
            if pending_row:
                await reply_msg(update, f"⏳ Aapka order #{pending_row['id']} pehle se pending hai.", context=context)
                return True

            con.execute(
                "INSERT INTO payments(user_id, username, plan_id, plan_name, amount, validity, screenshot_file_id, utr, status, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                (
                    uid,
                    msg.from_user.username or "",
                    pid,
                    plan["name"],
                    float(plan["price"]),
                    int(plan["validity_days"]),
                    screenshot,
                    utr,
                    now_iso(),
                ),
            )
            payment_id = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        finally:
            con.close()

        context.user_data["last_utr_submit"] = now_ts
        for k in ("verify_state", "verify_plan_id", "verify_screenshot"):
            context.user_data.pop(k, None)

        caption = (
            "💳 NEW PAYMENT REQUEST\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"💎 Plan: {esc(plan['name'])}\n"
            f"👤 User: {esc(safe_name(msg.from_user))}\n"
            f"🆔 ID: <code>{uid}</code>\n"
            f"💰 Amount: ₹{float(plan['price']):g}\n"
            f"🧾 UTR: <code>{esc(utr)}</code>\n"
            f"🧾 Payment ID: #{payment_id}"
        )
        kb = InlineKeyboardMarkup([[
            btn("✅ Approve", f"admin:pay:approve:{payment_id}", style="success"),
            btn("❌ Reject", f"admin:pay:reject:{payment_id}", style="danger"),
        ]])
        for admin_id in current_admin_ids():
            try:
                await send_photo_msg(context.bot, admin_id, screenshot, caption, reply_markup=kb, force_protect=False)
            except TelegramError as exc:
                logger.warning("admin notify %s failed: %s", admin_id, exc)

        sent = await reply_msg(update, "✅ Payment submitted!\n\n⏳ Waiting for admin approval...", context=context)
        if sent:
            schedule_purge(context.bot, msg.chat_id, context, [sent.message_id], kind="normal")
        return True

    return False


async def start(update: Update, context):
    if not update.message or not update.effective_user:
        return
    user = update.effective_user
    if not check_rate_limit(user.id):
        return
    con = db()
    try:
        existing = con.execute("SELECT id FROM users WHERE id=?", (user.id,)).fetchone()
    finally:
        con.close()
    register_user(user)
    if existing is None:
        for admin_id in current_admin_ids():
            try:
                await send_msg(
                    context.bot,
                    admin_id,
                    "🆕 NEW USER STARTED BOT\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    f"👤 Name: {esc(user.first_name or '')} {esc(user.last_name or '')}\n"
                    f"🔗 Username: @{esc(user.username or 'none')}\n"
                    f"🆔 ID: <code>{user.id}</code>",
                )
            except TelegramError:
                pass
    if is_user_blocked(user.id):
        await reply_msg(update, "⛔ You are blocked.", context=context)
        return
    await send_start_screen(context.bot, update.effective_chat.id, context)


async def help_cmd(update: Update, context):
    if not update.message:
        return
    msg = (
        "📌 Available Commands\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "/start — Main menu & plans\n"
        "/help — Command list"
    )
    if admin_only(update):
        msg += (
            "\n\n👑 Admin Commands\n"
            "/admin — Open admin panel\n"
            "/admins — View admin IDs & panel\n"
            "/done — Finish multi-step media upload"
        )
    sent = await reply_msg(update, msg, context=context)
    if sent:
        schedule_purge(context.bot, update.effective_chat.id, context, [sent.message_id], kind="normal")


async def admin_cmd(update: Update, context):
    if not update.message:
        return
    if not admin_only(update):
        await reply_msg(update, "⛔ Admin only", context=context)
        return
    await purge_previous_chat(context.bot, update.effective_chat.id, context, keep_start_only=False)
    await send_msg(
        context.bot,
        update.effective_chat.id,
        "👑 Admin Panel\nChoose an option below:",
        reply_markup=admin_main_keyboard(),
        context=context,
    )


async def admins_cmd(update: Update, context):
    if not update.message:
        return
    if not admin_only(update):
        await reply_msg(update, "⛔ Admin only", context=context)
        return
    ids = sorted(current_admin_ids())
    lines = ["👑 Bot Admins", "━━━━━━━━━━━━━━━━━━━━"] + [f"🆔 <code>{uid}</code>" for uid in ids]
    await send_msg(
        context.bot,
        update.effective_chat.id,
        "\n".join(lines),
        reply_markup=admin_main_keyboard(),
        context=context,
    )


async def done_cmd(update: Update, context):
    if not update.message:
        return
    state = context.user_data.get("_manual_state")
    if state == "welcome_videos":
        tmp = context.user_data.get("wv_tmp") or []
        set_setting("welcome_videos", json.dumps(tmp))
        context.user_data.pop("_manual_state", None)
        context.user_data.pop("wv_tmp", None)
        await reply_msg(update, f"✅ Saved {len(tmp)} welcome videos", context=context)
        return
    if state == "demo_add":
        count = context.user_data.get("demo_count") or 0
        context.user_data.pop("_manual_state", None)
        context.user_data.pop("demo_count", None)
        await reply_msg(update, f"✅ Added {count} demo media", context=context)
        return
    await reply_msg(update, "ℹ️ Nothing to finish", context=context)


async def admin_dashboard(q, context):
    await answer(q)
    con = db()
    try:
        users = con.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        today = datetime.now(timezone.utc).date().isoformat()
        new_today = con.execute("SELECT COUNT(*) AS c FROM users WHERE registered_at LIKE ?", (today + "%",)).fetchone()["c"]
        now_str = now_iso()
        premium = con.execute("SELECT COUNT(*) AS c FROM users WHERE premium_until IS NOT NULL AND premium_until > ?", (now_str,)).fetchone()["c"]
        pending = con.execute("SELECT COUNT(*) AS c FROM payments WHERE status='pending'").fetchone()["c"]
        approved = con.execute("SELECT COUNT(*) AS c FROM payments WHERE status='approved'").fetchone()["c"]
        rejected = con.execute("SELECT COUNT(*) AS c FROM payments WHERE status='rejected'").fetchone()["c"]
        revenue = con.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM payments WHERE status='approved'").fetchone()["s"]
        today_rev = con.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM payments WHERE status='approved' AND approved_at LIKE ?", (today + "%",)).fetchone()["s"]
        best = con.execute("SELECT plan_name, COUNT(*) AS c FROM payments WHERE status='approved' GROUP BY plan_name ORDER BY c DESC LIMIT 1").fetchone()
    finally:
        con.close()

    best_txt = f"{best['plan_name']} ({best['c']})" if best else "-"
    active_upi = esc(get_setting("upi_id"))
    purge_1m = get_purge_delay("normal")
    purge_10m = get_purge_delay("qr")
    top_style = esc(get_style("start_plan_style", "primary"))
    bot_style = esc(get_style("start_bottom_style", "success"))
    proof_ch = esc(get_setting("proof_channel") or "Not set")

    msg = (
        "📊 DASHBOARD\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 Users: {users}\n"
        f"🆓 Free: {users - premium}\n"
        f"👑 Premium: {premium}\n"
        f"📅 New Today: {new_today}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"⏳ Pending: {pending}\n"
        f"✅ Approved: {approved}\n"
        f"❌ Rejected: {rejected}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💰 Revenue: ₹{float(revenue):.2f}\n"
        f"📅 Today: ₹{float(today_rev):.2f}\n"
        f"🏆 Best Plan: {best_txt}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "⚙️ ACTIVE SETTINGS\n"
        f"🏦 UPI: <code>{active_upi}</code>\n"
        f"⏱ Purge (Normal): {'OFF' if purge_1m == 0 else f'{purge_1m}s'}\n"
        f"💳 Purge (QR/Buy): {'OFF' if purge_10m == 0 else f'{purge_10m}s'}\n"
        f"🎨 Top/Bottom: {top_style} / {bot_style}\n"
        f"🏪 Proof Channel: {proof_ch}"
    )
    kb = InlineKeyboardMarkup([
        [btn("🔄 Refresh", "admin:dashboard", style="primary")],
        [btn("🔙 Back", "admin:menu", style="primary")],
    ])
    await edit_msg(q, msg, reply_markup=kb)


async def admin_colors_menu(q):
    await answer(q)
    top_c = get_style("start_plan_style", "primary")
    bot_c = get_style("start_bottom_style", "success")
    kb = InlineKeyboardMarkup([
        [btn("🟦 Preset: Blue Top + Green 3", "admin:color:preset:blue_green", style="success")],
        [btn("🔵 Top Plans: Blue", "admin:color:top:primary", style="primary"), btn("🟢 Top Plans: Green", "admin:color:top:success", style="success")],
        [btn("🟢 Bottom 3: Green", "admin:color:bot:success", style="success"), btn("🔵 Bottom 3: Blue", "admin:color:bot:primary", style="primary")],
        [btn("🔙 Back", "admin:menu", style="primary")],
    ])
    await edit_msg(
        q,
        f"🎨 Start Menu Button Colours\n\nTop Plan Buttons: {top_c}\nBottom 3 Buttons: {bot_c}",
        reply_markup=kb,
    )


async def admin_pay_approve(q, context, pid: int):
    await answer(q)
    payment = fetch_payment(pid)
    if not payment:
        await answer(q, "Payment not found", True)
        return
    if payment["status"] != "pending":
        await answer(q, f"Already {payment['status']}", True)
        return

    uid = payment["user_id"]
    validity = int(payment["validity"] or LIFETIME_DAYS)
    con = db()
    try:
        row = con.execute("SELECT premium_until FROM users WHERE id=?", (uid,)).fetchone()
        base = datetime.now(timezone.utc)
        if row and row["premium_until"]:
            try:
                prev_dt = datetime.fromisoformat(row["premium_until"])
                if prev_dt > base:
                    base = prev_dt
            except Exception:
                pass
        new_until = (base + timedelta(days=validity)).isoformat()
        con.execute("UPDATE users SET premium_until=? WHERE id=?", (new_until, uid))
        con.execute("UPDATE payments SET status='approved', approved_at=? WHERE id=?", (now_iso(), pid))
    finally:
        con.close()

    plan = fetch_plan(payment["plan_id"])
    link = (plan["premium_link"] if plan and plan["premium_link"] else "") or (get_setting("premium_channel", "") or "")
    if link.startswith("@"):
        link = f"https://t.me/{link.lstrip('@')}"

    user_caption = (
        "🎉 Purchase Successful!\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"💎 Plan: {esc(payment['plan_name'])}\n"
        f"💰 Amount: ₹{float(payment['amount'] or 0):g}\n"
        f"🧾 Payment ID: #{pid}\n"
        f"🧾 UTR: <code>{esc(payment['utr'])}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "✅ Payment verified\n"
        "🔐 Premium access activated!"
    )
    user_kb = InlineKeyboardMarkup([[btn("🔓 Join Premium Now", url=link, style="success")]]) if link else None
    try:
        if payment["screenshot_file_id"]:
            await send_photo_msg(context.bot, uid, payment["screenshot_file_id"], user_caption, reply_markup=user_kb, force_protect=False)
        else:
            await send_msg(context.bot, uid, user_caption, reply_markup=user_kb)
    except TelegramError as exc:
        logger.warning("user notify failed: %s", exc)

    asyncio.create_task(
        _broadcast_new_purchase(
            context.bot,
            payment["plan_name"] or "",
            float(payment["amount"] or 0),
            pid,
            payment["screenshot_file_id"],
            user_id=uid,
            utr=payment["utr"] or "",
            validity_days=validity,
        )
    )
    await answer(q, "Approved ✅", True)
    try:
        await q.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup([[btn("✅ APPROVED", "noop", style="success")]]))
    except TelegramError:
        pass


async def backup_sqlite(q, context):
    await answer(q, "Backing up...")
    tmpdir = tempfile.mkdtemp(prefix="bbackup_")
    dest = os.path.join(tmpdir, "next.sqlite")
    src = db()
    out = sqlite3.connect(dest)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    try:
        with open(dest, "rb") as f:
            sent = await context.bot.send_document(q.message.chat_id, f, filename="next.sqlite", caption="💾 SQLite Backup")
            track_msg(context, sent)
    except TelegramError as exc:
        logger.exception("backup send failed: %s", exc)
        await answer(q, "❌ Backup failed", True)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def export_database(q, context):
    await answer(q, "Preparing...")
    tmp = tempfile.mkdtemp(prefix="bexport_")
    try:
        db_dest = os.path.join(tmp, "next.sqlite")
        src = db()
        out = sqlite3.connect(db_dest)
        try:
            src.backup(out)
        finally:
            out.close()
            src.close()

        media_dir = os.path.join(tmp, "media")
        os.makedirs(media_dir, exist_ok=True)
        refs = []
        con = db()
        try:
            for r in con.execute("SELECT id, media_type, file_id FROM demo_media"):
                if r["file_id"]:
                    refs.append(("demo", r["id"], r["file_id"], r["media_type"] or "doc"))
            for r in con.execute("SELECT id, screenshot_file_id FROM payments WHERE screenshot_file_id IS NOT NULL"):
                refs.append(("payment", r["id"], r["screenshot_file_id"], "photo"))
            for r in con.execute("SELECT id, image_file_id FROM plans WHERE image_file_id IS NOT NULL"):
                refs.append(("plan", r["id"], r["image_file_id"], "photo"))
            wi = con.execute("SELECT value FROM settings WHERE key='welcome_image'").fetchone()
            if wi and wi["value"]:
                refs.append(("setting", "welcome_image", wi["value"], "photo"))
            wv = con.execute("SELECT value FROM settings WHERE key='welcome_videos'").fetchone()
            if wv and wv["value"]:
                try:
                    arr = json.loads(wv["value"])
                except Exception:
                    arr = []
                for idx, fid in enumerate(arr):
                    if fid:
                        refs.append(("setting", f"welcome_videos:{idx}", fid, "video"))
        finally:
            con.close()

        manifest = []
        ok_count = 0
        fail_count = 0
        seen: set[str] = set()
        for kind, ref, fid, mtype in refs:
            if not fid or fid in seen:
                continue
            seen.add(fid)
            ext = {"photo": ".jpg", "video": ".mp4", "animation": ".mp4", "audio": ".mp3", "voice": ".ogg", "doc": ".bin"}.get(mtype, ".bin")
            fname = f"{kind}_{str(ref).replace(':', '_').replace('/', '_')}{ext}"
            out_path = os.path.join(media_dir, fname)
            try:
                tg_file = await context.bot.get_file(fid)
                await tg_file.download_to_drive(out_path)
                manifest.append({"file_id": fid, "kind": kind, "ref": ref, "path": os.path.join("media", fname), "type": mtype})
                ok_count += 1
            except Exception as exc:
                logger.warning("export media failed %s: %s", fid, exc)
                fail_count += 1

        with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f)

        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        zip_path = os.path.join(tempfile.gettempdir(), f"export_{ts}.zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for root, _dirs, files in os.walk(tmp):
                for fn in files:
                    full = os.path.join(root, fn)
                    zf.write(full, os.path.relpath(full, tmp))

        size_kb = os.path.getsize(zip_path) // 1024
        with open(zip_path, "rb") as f:
            sent = await context.bot.send_document(
                q.message.chat_id,
                f,
                filename=f"export_{ts}.zip",
                caption=f"📤 Export Complete\n\n✅ Media: {ok_count}\n❌ Failed: {fail_count}\n📦 Size: {size_kb} KB",
            )
            track_msg(context, sent)
        try:
            os.remove(zip_path)
        except OSError:
            pass
    except Exception as exc:
        logger.exception("export failed: %s", exc)
        await answer(q, "❌ Export failed", True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def import_from_zip(update: Update, context, document):
    msg = update.message
    tmp = tempfile.mkdtemp(prefix="bimport_")
    backup = DB_FILE + ".before_import"
    try:
        tg_file = await context.bot.get_file(document.file_id)
        local = os.path.join(tmp, document.file_name or "import.bin")
        await tg_file.download_to_drive(local)

        if zipfile.is_zipfile(local):
            with zipfile.ZipFile(local, "r") as zf:
                zf.extractall(tmp)
            candidates = []
            for root, _dirs, files in os.walk(tmp):
                for fn in files:
                    if fn.endswith(".sqlite"):
                        candidates.append(os.path.join(root, fn))
            if not candidates:
                await reply_msg(update, "❌ No SQLite file in ZIP", context=context)
                return
            new_db = candidates[0]
        else:
            new_db = local

        check_con = sqlite3.connect(new_db)
        try:
            res = check_con.execute("PRAGMA integrity_check").fetchone()
            if not res or res[0] != "ok":
                await reply_msg(update, "❌ DB integrity check failed", context=context)
                return
            tables = {r[0] for r in check_con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            required = {"users", "plans", "payments", "settings"}
            if not required.issubset(tables):
                await reply_msg(update, f"❌ Missing tables: {required - tables}", context=context)
                return
        finally:
            check_con.close()

        if os.path.exists(DB_FILE):
            shutil.copy2(DB_FILE, backup)
        shutil.copy2(new_db, DB_FILE)
        init_db()
        try:
            await msg.delete()
        except TelegramError:
            pass
        await reply_msg(update, "✅ Import complete", context=context)
        if os.path.exists(backup):
            os.remove(backup)
    except Exception as exc:
        logger.exception("import failed: %s", exc)
        if os.path.exists(backup):
            shutil.copy2(backup, DB_FILE)
            init_db()
        await reply_msg(update, f"❌ Import failed: {exc}", context=context)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def handle_admin_callback(q, context, data: str):
    if data == "admin:menu":
        await answer(q)
        await edit_msg(q, "👑 Admin Panel\nChoose an option below:", reply_markup=admin_main_keyboard())
        return
    if data == "admin:dashboard":
        await admin_dashboard(q, context)
        return
    if data == "admin:colors":
        await admin_colors_menu(q)
        return
    if data.startswith("admin:color:"):
        await answer(q, "Updated ✅", True)
        parts = data.split(":")
        if parts[2] == "preset" and parts[3] == "blue_green":
            set_setting("start_plan_style", "primary")
            set_setting("start_bottom_style", "success")
        elif parts[2] == "top":
            set_setting("start_plan_style", parts[3])
        elif parts[2] == "bot":
            set_setting("start_bottom_style", parts[3])
        await admin_colors_menu(q)
        return
    if data == "admin:proof:send":
        await answer(q)
        context.user_data["_manual_state"] = "proof_forward_input"
        await edit_msg(
            q,
            "📤 Forward / Send Proof\n\n"
            "Kisi proof message ko yahan forward karo ya photo + caption bhejo — "
            "bot use configured Proof Channel mein forward/send kar dega.",
            reply_markup=back_kb("admin:menu"),
        )
        return
    if data == "admin:broadcast":
        await answer(q)
        rows = [
            [btn("👥 All Users", "admin:broadcast:target:all", style="primary")],
            [btn("💎 Premium Only", "admin:broadcast:target:premium", style="success")],
            [btn("🆓 Free Only", "admin:broadcast:target:free", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ]
        await edit_msg(q, "📢 Broadcast\nChoose target audience:", reply_markup=InlineKeyboardMarkup(rows))
        return
    if data.startswith("admin:broadcast:target:"):
        await answer(q)
        context.user_data["bc_target"] = data.rsplit(":", 1)[1]
        context.user_data["_manual_state"] = "broadcast_content"
        await edit_msg(q, f"📢 Send broadcast content (target: {context.user_data['bc_target']}):", reply_markup=back_kb("admin:broadcast"))
        return
    if data == "admin:broadcast:send":
        await answer(q)
        content = context.user_data.pop("bc_content", None)
        target = context.user_data.pop("bc_target", "all")
        context.user_data.pop("_manual_state", None)
        if not content:
            await answer(q, "❌ No content", True)
            return
        asyncio.create_task(_run_broadcast(context.bot, content, target, q.message.chat_id))
        await edit_msg(q, "📢 Broadcast started in background...", reply_markup=back_kb("admin:menu"))
        return
    if data == "admin:broadcast:cancel":
        await answer(q)
        context.user_data.pop("bc_content", None)
        context.user_data.pop("_manual_state", None)
        await edit_msg(q, "❌ Broadcast cancelled", reply_markup=back_kb("admin:menu"))
        return
    if data == "admin:plans":
        await answer(q)
        kb = InlineKeyboardMarkup([
            [btn("➕ Add New Plan", "admin:plans:add", style="success")],
            [btn("📋 View / Edit Plans", "admin:plans:view", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        await edit_msg(q, "💎 Plans Management", reply_markup=kb)
        return
    if data == "admin:plans:view":
        await answer(q)
        plans = fetch_all_plans()
        rows = []
        for p in plans:
            rows.append([
                btn(f"{p['name']} • ₹{float(p['price']):g}", f"admin:plan:view:{p['id']}", style="primary"),
                btn("✏️", f"admin:plan:edit:{p['id']}", style="success"),
                btn("🗑️", f"admin:plan:delete:{p['id']}", style="danger"),
            ])
        rows.append([btn("🔙 Back", "admin:menu", style="primary")])
        await edit_msg(q, "📋 All Plans", reply_markup=InlineKeyboardMarkup(rows))
        return
    if data.startswith("admin:plan:view:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        p = fetch_plan(pid)
        if not p:
            await answer(q, "Not found", True)
            return
        msg = (
            f"💎 {esc(p['name'])}\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"💰 Price: ₹{float(p['price']):g}\n"
            f"🔗 Link: <code>{esc(p['premium_link'] or '-')}</code>\n"
            f"📝 Plan Msg: {esc(p['plan_message'] or 'Default')}\n"
            f"💳 Pay Msg: {esc(p['pay_message'] or 'Default')}"
        )
        kb = InlineKeyboardMarkup([
            [btn("✏️ Edit Plan", f"admin:plan:edit:{pid}", style="success")],
            [btn("🔙 Back", "admin:plans:view", style="primary")],
        ])
        await edit_msg(q, msg, reply_markup=kb)
        return
    if data == "admin:plans:add":
        await answer(q)
        context.user_data["_manual_state"] = "plan_name"
        await edit_msg(q, "📝 Step 1/5 — Send Plan Name:", reply_markup=back_kb("admin:plans"))
        return
    if data.startswith("admin:plan:edit:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        context.user_data["edit_plan_id"] = pid
        context.user_data["_manual_state"] = "edit_plan_name"
        await edit_msg(q, "📝 Send new Plan Name (or 'skip'):", reply_markup=back_kb("admin:plans:view"))
        return
    if data.startswith("admin:plan:delete:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        con = db()
        try:
            con.execute("DELETE FROM plans WHERE id=?", (pid,))
        finally:
            con.close()
        await answer(q, "Deleted", True)
        return
    if data == "admin:settings":
        await answer(q)
        cur_1m = get_purge_delay("normal")
        cur_10m = get_purge_delay("qr")
        rows = [
            [btn("🏦 UPI ID", "admin:set:upi_id", style="primary")],
            [btn(f"⏱ Purge 1m ({cur_1m}s)", "admin:set:purge_delay_sec", style="primary")],
            [btn(f"💳 QR Purge ({cur_10m}s)", "admin:set:qr_purge_delay_sec", style="primary")],
            [btn("🔓 Premium Fallback", "admin:set:premium_channel", style="primary")],
            [btn("🆘 Support Username/Link", "admin:set:support_id", style="primary")],
            [btn("🏪 Proof Channel", "admin:set:proof_channel", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ]
        await edit_msg(q, "⚙️ Bot Settings", reply_markup=InlineKeyboardMarkup(rows))
        return
    if data.startswith("admin:set:"):
        await answer(q)
        key = data.split(":", 2)[2]
        context.user_data["_manual_state"] = f"set:{key}"
        if key == "purge_delay_sec":
            cur = get_purge_delay("normal")
            await edit_msg(
                q,
                f"⏱ Current Normal Purge Delay: {cur} sec (default 60s = 1 min).\n"
                "Naya delay seconds mein bhejein (0 for OFF).",
                reply_markup=back_kb("admin:menu"),
            )
        elif key == "qr_purge_delay_sec":
            cur = get_purge_delay("qr")
            await edit_msg(
                q,
                f"💳 Current QR/Buying Purge Delay: {cur} sec (default 600s = 10 min).\n"
                "Naya delay seconds mein bhejein (0 for OFF).",
                reply_markup=back_kb("admin:menu"),
            )
        else:
            await edit_msg(q, f"📝 Send new text/value for {key}:", reply_markup=back_kb("admin:menu"))
        return
    if data == "admin:welcome":
        await answer(q)
        rows = [
            [btn("✏️ Welcome Text", "admin:set:welcome_text", style="primary")],
            [btn("🖼️ Welcome Image", "admin:welcome:image", style="primary")],
            [btn("🎥 Welcome Videos", "admin:welcome:videos", style="primary")],
            [btn("👁️ Preview", "admin:welcome:preview", style="success")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ]
        await edit_msg(q, "🖼️ Welcome Settings", reply_markup=InlineKeyboardMarkup(rows))
        return
    if data == "admin:welcome:image":
        await answer(q)
        context.user_data["_manual_state"] = "welcome_image"
        await edit_msg(q, "🖼️ Send welcome image:", reply_markup=back_kb("admin:welcome"))
        return
    if data == "admin:welcome:videos":
        await answer(q)
        context.user_data["_manual_state"] = "welcome_videos"
        context.user_data["wv_tmp"] = []
        await edit_msg(q, "🎥 Send up to 5 videos one by one. Send /done to finish.", reply_markup=back_kb("admin:welcome"))
        return
    if data == "admin:welcome:preview":
        await answer(q, "Sending preview...")
        await send_start_screen(context.bot, q.message.chat_id, context)
        return
    if data == "admin:demo":
        await answer(q)
        context.user_data["_manual_state"] = "demo_add"
        context.user_data["demo_count"] = 0
        await edit_msg(q, "📤 Send demo photo/video/GIF/doc. Send /done to finish.", reply_markup=back_kb("admin:menu"))
        return
    if data == "admin:protect":
        await answer(q)
        new_val = "0" if is_protected() else "1"
        set_setting("protect_content", new_val)
        status = "🟢 ON" if new_val == "1" else "🔴 OFF"
        kb = InlineKeyboardMarkup([
            [btn(f"🛡 Content Protection: {status}", "admin:protect", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        await edit_msg(q, f"🛡 CONTENT PROTECTION\nStatus: {status}", reply_markup=kb)
        return
    if data == "admin:change_name":
        await answer(q)
        context.user_data["_manual_state"] = "bot_name"
        await edit_msg(q, "🏷 Send new Bot Name:", reply_markup=back_kb("admin:menu"))
        return
    if data == "admin:change_photo":
        await answer(q)
        context.user_data["_manual_state"] = "bot_photo"
        await edit_msg(q, "🖼 Send new Bot Profile Photo:", reply_markup=back_kb("admin:menu"))
        return
    if data == "admin:clone_bot":
        await answer(q)
        context.user_data["_manual_state"] = "clone_token"
        await edit_msg(q, "🧬 Send NEW Bot Token from BotFather:", reply_markup=back_kb("admin:menu"))
        return
    if data == "admin:db:export":
        await export_database(q, context)
        return
    if data == "admin:db:import":
        await answer(q)
        context.user_data["_manual_state"] = "db_import"
        await edit_msg(q, "📥 Send ZIP or SQLite file to import:", reply_markup=back_kb("admin:menu"))
        return
    if data == "admin:db:backup":
        await backup_sqlite(q, context)
        return
    if data.startswith("admin:pay:approve:"):
        await admin_pay_approve(q, context, int(data.rsplit(":", 1)[1]))
        return
    if data.startswith("admin:pay:reject:"):
        await answer(q)
        context.user_data["reject_id"] = int(data.rsplit(":", 1)[1])
        context.user_data["_manual_state"] = "reject_reason"
        await send_msg(context.bot, q.message.chat_id, "📝 Send rejection reason:", reply_markup=back_kb("admin:menu"), context=context)
        return
    await answer(q, "Action updated", False)


async def callback(update: Update, context):
    q = update.callback_query
    if not q or not q.from_user:
        return
    data = q.data or ""
    if data.startswith("noop"):
        await answer(q)
        return
    if not data.startswith("admin:") and is_user_blocked(q.from_user.id):
        await answer(q, "⛔ Blocked", True)
        return

    try:
        if data == "menu:home":
            await menu_home(q, context)
        elif data == "menu:howtobuy":
            await menu_howtobuy(q, context)
        elif data == "menu:support":
            await menu_support(q, context)
        elif data == "menu:support:contact":
            await menu_support_contact(q, context)
        elif data == "menu:proof":
            await menu_proof(q, context)
        elif data.startswith("plan:view:"):
            await plan_view(q, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("plan:pay:"):
            await plan_pay(q, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("plan:verify:"):
            await verify_start(q, context, int(data.rsplit(":", 1)[1]))
        elif data.startswith("admin:"):
            if not admin_only(update):
                await answer(q, "⛔ Admin only", True)
                return
            await handle_admin_callback(q, context, data)
    except Exception as exc:
        logger.exception("callback error: %s", exc)
        log_event("callback error", str(exc))
        await answer(q, "❌ Error", True)


async def handle_admin_state(update: Update, context, state: str) -> bool:
    msg = update.message
    if not msg:
        return False
    text = (msg.text or "").strip()

    if state == "broadcast_content":
        content = {}
        if msg.photo:
            content = {"type": "photo", "file_id": msg.photo[-1].file_id, "text": msg.caption or ""}
        elif msg.video:
            content = {"type": "video", "file_id": msg.video.file_id, "text": msg.caption or ""}
        elif msg.animation:
            content = {"type": "animation", "file_id": msg.animation.file_id, "text": msg.caption or ""}
        elif msg.document:
            content = {"type": "document", "file_id": msg.document.file_id, "text": msg.caption or ""}
        elif text:
            content = {"type": "text", "text": text}
        else:
            await reply_msg(update, "❌ Unsupported content", context=context)
            return True
        context.user_data["bc_content"] = content
        kb = InlineKeyboardMarkup([
            [btn("📤 Send Now", "admin:broadcast:send", style="success")],
            [btn("❌ Cancel", "admin:broadcast:cancel", style="danger")],
        ])
        await send_msg(context.bot, update.effective_chat.id, "📢 Broadcast ready. Send now?", reply_markup=kb, context=context)
        return True

    if state == "proof_forward_input":
        context.user_data.pop("_manual_state", None)
        if msg.forward_origin:
            sent_ok = await send_proof_to_channel(context.bot, proof_text="", source_chat_id=msg.chat_id, source_message_id=msg.message_id)
            await reply_msg(update, "✅ Proof forwarded to Proof Channel." if sent_ok else "⚠️ Proof channel set/permission check karein.", context=context)
            return True
        if msg.photo:
            sent_ok = await send_proof_to_channel(
                context.bot,
                proof_text=msg.caption or "✅ Payment verified",
                photo_file_id=msg.photo[-1].file_id,
            )
            await reply_msg(update, "✅ Proof photo sent to Proof Channel." if sent_ok else "⚠️ Proof channel set/permission check karein.", context=context)
            return True
        if text:
            sent_ok = await send_proof_to_channel(context.bot, proof_text=text)
            await reply_msg(update, "✅ Proof message sent to Proof Channel." if sent_ok else "⚠️ Proof channel set/permission check karein.", context=context)
            return True
        await reply_msg(update, "❌ Forward a message or send photo/text.", context=context)
        return True

    if state.startswith("set:"):
        key = state.split(":", 1)[1]
        if key in {"purge_delay_sec", "qr_purge_delay_sec"}:
            if not text.isdigit():
                await reply_msg(update, "❌ Sirf seconds number bhejein (e.g. 60, 600, ya 0 for OFF).", context=context)
                return True
            val = max(0, min(int(text), 86400))
            set_setting(key, str(val))
            context.user_data.pop("_manual_state", None)
            status = "OFF" if val == 0 else f"{val} sec"
            await reply_msg(update, f"✅ {key} set to: {status}.", context=context)
            return True
        set_setting(key, text)
        context.user_data.pop("_manual_state", None)
        await reply_msg(update, f"✅ Updated {key}", context=context)
        return True

    if state == "clone_token":
        if ":" not in text:
            await reply_msg(update, "❌ Invalid token format.", context=context)
            return True
        context.user_data["clone_token"] = text
        context.user_data["_manual_state"] = "clone_admin"
        await reply_msg(update, "🧬 Send NEW Admin ID (User ID):", context=context)
        return True

    if state == "clone_admin":
        if not text.isdigit():
            await reply_msg(update, "❌ Invalid User ID.", context=context)
            return True
        token = context.user_data.pop("clone_token", "")
        context.user_data.pop("_manual_state", None)
        set_setting("last_clone_request", json.dumps({"token_prefix": token.split(":")[0], "admin_id": int(text), "at": now_iso()}))
        await reply_msg(
            update,
            "✅ Clone setup saved!\n\n"
            "Render par local `/root/cloner.py` access available nahi hota, isliye naye bot ke liye apni service/repo mein "
            f"`BOT_TOKEN` aur `ADMIN_ID={text}` set karke deploy karein.",
            context=context,
        )
        return True

    if state == "plan_name":
        context.user_data["new_plan_name"] = text
        context.user_data["_manual_state"] = "plan_price"
        await reply_msg(update, "💰 Step 2/5 — Send Price (₹):", context=context)
        return True

    if state == "plan_price":
        try:
            price = float(text)
        except ValueError:
            await reply_msg(update, "❌ Send a valid number", context=context)
            return True
        context.user_data["new_plan_price"] = price
        context.user_data["_manual_state"] = "plan_link"
        await reply_msg(update, "🔗 Step 3/5 — Send Premium Link (or 'skip'):", context=context)
        return True

    if state == "plan_link":
        context.user_data["new_plan_link"] = "" if text.lower() == "skip" else text
        context.user_data["_manual_state"] = "plan_msg"
        await reply_msg(update, "💎 Step 4/5 — Send Plan Detail message (or 'skip'):", context=context)
        return True

    if state == "plan_msg":
        context.user_data["new_plan_msg"] = "" if text.lower() == "skip" else text
        context.user_data["_manual_state"] = "plan_paymsg"
        await reply_msg(update, "💳 Step 5/5 — Send Pay Now message (or 'skip'):", context=context)
        return True

    if state == "plan_paymsg":
        paymsg = "" if text.lower() == "skip" else text
        name = context.user_data.pop("new_plan_name", "Plan")
        price = context.user_data.pop("new_plan_price", 0.0)
        link = context.user_data.pop("new_plan_link", "")
        pmsg = context.user_data.pop("new_plan_msg", "")
        context.user_data.pop("_manual_state", None)
        con = db()
        try:
            con.execute(
                "INSERT INTO plans(name, price, validity_days, premium_link, plan_message, pay_message, enabled) "
                "VALUES(?, ?, ?, ?, ?, ?, 1)",
                (name, price, LIFETIME_DAYS, link, pmsg, paymsg),
            )
        finally:
            con.close()
        await reply_msg(update, f"✅ Plan created: {name}", context=context)
        return True

    if state in {"edit_plan_name", "edit_plan_price", "edit_plan_link", "edit_plan_msg", "edit_plan_paymsg"}:
        pid = context.user_data.get("edit_plan_id")
        if text.lower() != "skip":
            con = db()
            try:
                if state == "edit_plan_name":
                    con.execute("UPDATE plans SET name=? WHERE id=?", (text, pid))
                elif state == "edit_plan_price":
                    try:
                        con.execute("UPDATE plans SET price=? WHERE id=?", (float(text), pid))
                    except ValueError:
                        await reply_msg(update, "❌ Invalid number", context=context)
                        return True
                elif state == "edit_plan_link":
                    con.execute("UPDATE plans SET premium_link=? WHERE id=?", (text, pid))
                elif state == "edit_plan_msg":
                    con.execute("UPDATE plans SET plan_message=? WHERE id=?", (text, pid))
                elif state == "edit_plan_paymsg":
                    con.execute("UPDATE plans SET pay_message=? WHERE id=?", (text, pid))
            finally:
                con.close()

        next_map = {
            "edit_plan_name": ("edit_plan_price", "💰 Send new Price (or 'skip'):"),
            "edit_plan_price": ("edit_plan_link", "🔗 Send new Premium Link (or 'skip'):"),
            "edit_plan_link": ("edit_plan_msg", "💎 Send new Plan Detail (or 'skip'):"),
            "edit_plan_msg": ("edit_plan_paymsg", "💳 Send new Pay message (or 'skip'):"),
        }
        if state in next_map:
            context.user_data["_manual_state"], prompt = next_map[state]
            await reply_msg(update, prompt, context=context)
        else:
            context.user_data.pop("_manual_state", None)
            context.user_data.pop("edit_plan_id", None)
            await reply_msg(update, "✅ Plan updated", context=context)
        return True

    if state == "welcome_image":
        if not msg.photo:
            await reply_msg(update, "❌ Send a photo", context=context)
            return True
        set_setting("welcome_image", msg.photo[-1].file_id)
        context.user_data.pop("_manual_state", None)
        await reply_msg(update, "✅ Welcome image saved", context=context)
        return True

    if state == "welcome_videos":
        tmp = context.user_data.get("wv_tmp") or []
        if len(tmp) >= 5:
            await reply_msg(update, "ℹ️ Max 5 videos. Send /done", context=context)
            return True
        if msg.video:
            tmp.append(msg.video.file_id)
            context.user_data["wv_tmp"] = tmp
            await reply_msg(update, f"✅ Added video {len(tmp)}/5. Send /done to finish.", context=context)
            return True
        await reply_msg(update, "❌ Send a video", context=context)
        return True

    if state == "demo_add":
        count = context.user_data.get("demo_count") or 0
        fid, mtype = None, None
        if msg.video:
            fid, mtype = msg.video.file_id, "video"
        elif msg.photo:
            fid, mtype = msg.photo[-1].file_id, "photo"
        elif msg.animation:
            fid, mtype = msg.animation.file_id, "animation"
        elif msg.document:
            fid, mtype = msg.document.file_id, "document"
        else:
            await reply_msg(update, "❌ Send photo, video, GIF, or document (or /done).", context=context)
            return True
        con = db()
        try:
            con.execute(
                "INSERT INTO demo_media(media_type, file_id, sort_order, plan_id) VALUES(?, ?, ?, NULL)",
                (mtype, fid, count),
            )
        finally:
            con.close()
        context.user_data["demo_count"] = count + 1
        await reply_msg(update, f"✅ Added #{count + 1}. Send more or /done.", context=context)
        return True

    if state == "bot_name":
        try:
            await context.bot.set_my_name(name=text[:64])
            await reply_msg(update, f"✅ Bot name changed to: {text[:64]}", context=context)
        except Exception as exc:
            await reply_msg(update, f"❌ Error: {exc}", context=context)
        context.user_data.pop("_manual_state", None)
        return True

    if state == "bot_photo":
        if not msg.photo:
            await reply_msg(update, "❌ Please send a photo.", context=context)
            return True
        try:
            from telegram import InputFile
            tg_file = await context.bot.get_file(msg.photo[-1].file_id)
            photo_bytes = bytes(await tg_file.download_as_bytearray())
            photo_file = InputFile(photo_bytes, filename="profile.jpg")
            await context.bot._post(
                "setMyProfilePhoto",
                data={"photo": json.dumps({"type": "static", "photo": "attach://profile.jpg"}), "profile.jpg": photo_file},
                read_timeout=60,
                write_timeout=60,
            )
            await reply_msg(update, "✅ Bot profile photo updated!", context=context)
        except Exception as exc:
            await reply_msg(update, f"❌ Error: {exc}", context=context)
        context.user_data.pop("_manual_state", None)
        return True

    if state == "db_import":
        if not msg.document:
            await reply_msg(update, "❌ Send a ZIP or SQLite file.", context=context)
            return True
        context.user_data.pop("_manual_state", None)
        await import_from_zip(update, context, msg.document)
        return True

    if state == "reject_reason":
        pid = context.user_data.pop("reject_id", None)
        context.user_data.pop("_manual_state", None)
        payment = fetch_payment(pid) if pid else None
        if payment and payment["status"] == "pending":
            con = db()
            try:
                con.execute("UPDATE payments SET status='rejected', rejection_reason=? WHERE id=?", (text or "Not verified", pid))
            finally:
                con.close()
            try:
                await send_msg(context.bot, payment["user_id"], f"❌ Payment Rejected\n\n🧾 Payment ID: #{pid}\n📝 Reason: {esc(text or 'Not verified')}")
            except TelegramError:
                pass
            await reply_msg(update, "✅ Rejected and user notified.", context=context)
        return True

    return False


async def message_router(update: Update, context):
    if not update.message or not update.effective_user:
        return
    uid = update.effective_user.id
    if not check_rate_limit(uid):
        return

    if context.user_data.get("verify_state"):
        if await verify_handle_message(update, context):
            return

    state = context.user_data.get("_manual_state")
    if admin_only(update) and state:
        if await handle_admin_state(update, context, state):
            return

    register_user(update.effective_user)


async def post_init(app: Application):
    init_db()
    log_event("Bot started")
    try:
        me = await app.bot.get_me()
        logger.info("Bot started as @%s (%s)", me.username, me.id)
    except TelegramError as exc:
        logger.warning("get_me failed: %s", exc)


def build_app() -> Application:
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .concurrent_updates(True)
        .connection_pool_size(256)
        .read_timeout(60.0)
        .write_timeout(60.0)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("admins", admins_cmd))
    app.add_handler(CommandHandler("done", done_cmd))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, message_router))
    return app


if __name__ == "__main__":
    init_db()
    from web import start_web_server
    threading.Thread(target=start_web_server, daemon=True).start()
    build_app().run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
        poll_interval=0.5,
        timeout=30,
    )
