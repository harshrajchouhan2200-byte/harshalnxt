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
VERIFY_COOLDOWN_SEC = 10
DEFAULT_PURGE_DELAY_SEC = 60
QR_PURGE_DELAY_SEC = 600
DEFAULT_UPI_ID = "harshal-bhaichouhan@fam"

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
    "✨ <b>{plan_name}</b> ✨\n"
    "━━━━━━━━━━━━━━━\n"
    "📌\n"
    "💰 <b>Price: ₹{price}</b>\n"
    "━━━━━━━━━━━━━━━\n\n"
    "⬇️ <b>Tap below to pay &amp; get your p@rn videos 🥵instantly!</b>"
)
DEFAULT_PAY_MSG = (
    "💳 <b>Scan &amp; Pay Securely ✨</b>\n"
    "━━━━━━━━━━━━━━━\n"
    "💰 <b>Amount: ₹{price}</b>\n"
    "💳 <b>UPI:</b> <code>{upi}</code>\n"
    "━━━━━━━━━━━━━━━\n\n"
    "📱 <b>Scan this QR with any UPI app</b>\n"
    "✔️ <b>Amount ₹{price} fills automatically</b>\n"
    "📱 <b>After paying, tap Verify Payment &amp; send screenshot</b>"
)

PERMANENT_DEFAULTS = {
    "welcome_text": WELCOME_TEXT_DEFAULT,
    "welcome_image": "",
    "welcome_videos": "[]",
    "extra_admins": "",
    "upi_id": DEFAULT_UPI_ID,
    "support_id": "",
    "support_msg": "🆘 Need Help?\n━━━━━━━━━━━━━━━━━━━━\nOur support team is ready to help.\nTap below to reach out.",
    "howtobuy_msg": "📖 How to Buy\n\n1. Pick a plan\n2. Pay via UPI\n3. Send screenshot or UTR\n4. Instant access",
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


def user_mention_html(user_id: int, username: str = "", first_name: str = "") -> str:
    label = (first_name or "").strip() or (f"@{username.lstrip('@')}" if username else f"User {user_id}")
    return f'<a href="tg://user?id={int(user_id)}">{esc(label)}</a>'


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
    key = "qr_purge_delay_sec" if kind == "qr" else "purge_delay_sec"
    fallback = QR_PURGE_DELAY_SEC if kind == "qr" else DEFAULT_PURGE_DELAY_SEC
    raw = (get_setting(key, str(fallback)) or "").strip()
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

        plan_count = con.execute("SELECT COUNT(*) AS c FROM plans").fetchone()["c"]
        if plan_count == 0:
            seed_plans = [
                ("Mo0m&son🫦 — ₹40 🔥 75% OFF", 40.0, LIFETIME_DAYS, "https://t.me/+JAf5ASvtLrliYzhl", "", "", 1),
                ("Snapchat Leaks👻 — ₹50 🔥 90% OFF", 50.0, LIFETIME_DAYS, "https://t.me/+06Vq-5EdTQMzYjc1", "", "", 1),
                ("INDIAN DESI🥵 — ₹45", 45.0, LIFETIME_DAYS, "https://t.me/+7MOzaD6XpuVkYTk1", "", "", 1),
                ("Desi Drama🥵 — ₹40 🔥 60% OFF", 40.0, LIFETIME_DAYS, "https://t.me/+ZM5_x0963I5kN2Fl", "", "", 1),
                ("BHA! B€HEN/bro& sis — ₹60 🔥 60% OFF", 60.0, LIFETIME_DAYS, "https://t.me/+So1J-Db3n55kMzM1", "", "", 1),
                ("Insta Models💃 — ₹149 🔥 70% OFF", 149.0, LIFETIME_DAYS, "https://t.me/+xIpfXZ8sFi02Zjhl", "", "", 1),
                ("All in one 👄 — ₹200 🔥 80% OFF", 200.0, LIFETIME_DAYS, "https://t.me/+JAf5ASvtLrliYzhl", "", "", 1),
                ("🌚Special Lifetime 🥵 — ₹750 🔥 25% OFF", 750.0, LIFETIME_DAYS, "https://t.me/+06Vq-5EdTQMzYjc1", "", "", 1),
                ("💀~DEMO~💀", 0.0, LIFETIME_DAYS, "", "", "", 1),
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


def is_user_blocked(uid: int) -> bool:
    con = db()
    try:
        row = con.execute("SELECT status FROM users WHERE id=?", (uid,)).fetchone()
        return bool(row and (row["status"] or "active") == "blocked")
    finally:
        con.close()


def set_user_ban(uid: int, banned: bool):
    con = db()
    try:
        con.execute("UPDATE users SET status=? WHERE id=?", ("blocked" if banned else "active", uid))
    finally:
        con.close()


def check_rate_limit(uid: int) -> bool:
    now_ts = time.monotonic()
    prev = _USER_LAST_ACTION.get(uid, 0.0)
    if now_ts - prev < 1.0:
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
        [btn("📊 Dashboard", "admin:dashboard", style="success"), btn("💎 Plans & Links", "admin:plans", style="success")],
        [btn("👥 All Users", "admin:users:0", style="primary"), btn("📤 Forward Proof", "admin:proof:send", style="primary")],
        [btn("✏️ Edit Welcome Text", "admin:set:welcome_text", style="primary"), btn("✏️ Edit How to Buy", "admin:set:howtobuy_msg", style="primary")],
        [btn("✏️ Edit Support Text", "admin:set:support_msg", style="primary"), btn("✏️ Edit Proof Menu", "admin:set:proof_msg", style="primary")],
        [btn("🧾 Edit Proof Template", "admin:set:proof_template", style="primary"), btn("🏦 Edit UPI ID", "admin:set:upi_id", style="primary")],
        [btn("📝 Edit Plan Default", "admin:set:default_plan_msg", style="primary"), btn("💳 Edit Pay Default", "admin:set:default_pay_msg", style="primary")],
        [btn("📢 Broadcast", "admin:broadcast", style="primary"), btn("🎨 Button Colours", "admin:colors", style="primary")],
        [btn("⏱ Purge Delay (1m)", "admin:set:purge_delay_sec", style="primary"), btn("💳 QR Purge (10m)", "admin:set:qr_purge_delay_sec", style="primary")],
        [btn("⚙️ Bot Settings", "admin:settings", style="primary"), btn("🖼️ Welcome Media", "admin:welcome", style="primary")],
        [btn("🥵 Demo Videos", "admin:demo", style="danger"), btn("🛡 Content Protection", "admin:protect", style="primary")],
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
        except TelegramError:
            pass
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
        except TelegramError:
            pass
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
        except TelegramError:
            pass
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
        except TelegramError:
            pass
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
        except TelegramError:
            pass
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
        except TelegramError:
            pass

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
            except TelegramError:
                pass

    kb = start_menu_keyboard(plans)
    main_msg = await send_msg(bot, chat_id, welcome_text, reply_markup=kb, context=context, is_start=True)
    if main_msg:
        current_ids.append(main_msg.message_id)
    extra_ids = [mid for mid in current_ids if main_msg is None or mid != main_msg.message_id]
    schedule_purge(bot, chat_id, context, extra_ids, kind="normal")
    return main_msg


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


async def menu_home(q, context):
    await answer(q)
    await send_start_screen(context.bot, q.message.chat_id, context)


async def menu_membership(q, context):
    await answer(q)
    uid = q.from_user.id
    con = db()
    try:
        user = con.execute("SELECT premium_until, status FROM users WHERE id=?", (uid,)).fetchone()
        last_pay = con.execute("SELECT * FROM payments WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
    finally:
        con.close()

    active = False
    expiry_txt = "Not active"
    if user and user["premium_until"]:
        try:
            dt = datetime.fromisoformat(user["premium_until"])
            if dt > datetime.now(timezone.utc):
                active = True
                expiry_txt = "Lifetime" if (dt - datetime.now(timezone.utc)).days > 3000 else dt.strftime("%d %b %Y")
        except Exception:
            pass

    status_line = "👑 Active Premium" if active else "🆓 Free Account"
    order_line = "No orders yet"
    if last_pay:
        order_line = f"#{last_pay['id']} · {esc(last_pay['plan_name'])} · <b>{esc(last_pay['status'].upper())}</b>"

    msg = (
        "🎟 <b>My Membership</b>\n"
        "━━━━━━━━━━━━━━━\n"
        f"Status: <b>{status_line}</b>\n"
        f"Validity: <b>{expiry_txt}</b>\n"
        f"Last Order: {order_line}"
    )
    rows = []
    if last_pay and last_pay["status"] == "pending":
        rows.append([btn("✅ I have paid", f"plan:verify:{last_pay['plan_id']}", style="success")])
    rows.append([btn("💎 View plans", "menu:home", style="primary")])
    rows.append([btn("❌ Cancel", "menu:home", style="danger")])
    sent = await send_html(context.bot, q.message.chat_id, msg, reply_markup=InlineKeyboardMarkup(rows), context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="normal")


async def menu_howtobuy(q, context):
    await answer(q)
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    sent = await send_msg(context.bot, q.message.chat_id, get_setting("howtobuy_msg", ""), reply_markup=back_kb("menu:home"), context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="normal")


async def menu_support(q, context):
    await answer(q)
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    kb = InlineKeyboardMarkup([
        [btn("💬 Contact Support", "menu:support:contact", style="success")],
        [btn("🔙 Cancel", "menu:home", style="danger")],
    ])
    sent = await send_msg(context.bot, q.message.chat_id, get_setting("support_msg", ""), reply_markup=kb, context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="normal")


async def menu_support_contact(q, context):
    support = (get_setting("support_id", "") or "").strip()
    if not support:
        await answer(q, "⚠️ Support not configured", True)
        return
    await answer(q)
    url = support if support.startswith(("http", "tg://")) else f"https://t.me/{support.lstrip('@')}"
    kb = InlineKeyboardMarkup([[btn("💬 Open Support", url=url, style="success")], [btn("🔙 Back", "menu:support", style="primary")]])
    await edit_msg(q, f"💬 Contact Support\n👤 {support}", reply_markup=kb)


async def menu_proof(q, context):
    await answer(q)
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    proof = (get_setting("proof_channel", "") or "").strip()
    rows = []
    if proof:
        url = proof if proof.startswith(("http", "tg://")) else f"https://t.me/{proof.lstrip('@')}"
        rows.append([btn("🏪 Join Our Channel", url=url, style="success")])
    rows.append([btn("🔙 Back", "menu:home", style="primary")])
    sent = await send_msg(context.bot, q.message.chat_id, get_setting("proof_msg", ""), reply_markup=InlineKeyboardMarkup(rows), context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="normal")


async def plan_view(q, context, pid: int):
    await answer(q)
    plan = fetch_plan(pid)
    if not plan or not plan["enabled"]:
        await reply_q(q, "❌ Plan not available", context=context)
        return
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    price_num = int(round(float(plan["price"])))
    tpl = get_setting("default_plan_msg", DEFAULT_PLAN_MSG) or DEFAULT_PLAN_MSG
    msg_text = (plan["plan_message"] or tpl).replace("{plan_name}", esc(plan["name"])).replace("{price}", str(price_num))
    kb = InlineKeyboardMarkup([
        [btn("💳 Pay Now (Secure UPI)", f"plan:pay:{pid}", style="danger")],
        [btn("🔙 Back to Plans", "menu:home", style="danger")],
    ])
    sent = await send_html(context.bot, q.message.chat_id, msg_text, reply_markup=kb, context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="qr")


async def plan_pay(q, context, pid: int):
    await answer(q)
    plan = fetch_plan(pid)
    if not plan or not plan["enabled"]:
        await reply_q(q, "❌ Plan not available", context=context)
        return
    upi = (get_setting("upi_id", DEFAULT_UPI_ID) or DEFAULT_UPI_ID).strip()
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)

    price = float(plan["price"])
    price_int = int(round(price))
    amount = f"{price:.2f}".rstrip("0").rstrip(".")
    uri = "upi://pay?" + urllib.parse.urlencode({"pa": upi, "pn": "Premium", "am": amount, "cu": "INR"})
    qr_buf = io.BytesIO()
    qrcode.make(uri).save(qr_buf, format="PNG")
    qr_buf.seek(0)

    tpl = get_setting("default_pay_msg", DEFAULT_PAY_MSG) or DEFAULT_PAY_MSG
    caption = (plan["pay_message"] or tpl).replace("{price}", str(price_int)).replace("{upi}", esc(upi))
    kb = InlineKeyboardMarkup([
        [btn("✅ Verify Payment", f"plan:verify:{pid}", style="success")],
        [btn("🔙 Back to Plans", "menu:home", style="primary")],
    ])
    sent_qr = await context.bot.send_photo(
        q.message.chat_id,
        qr_buf,
        caption=caption,
        parse_mode="HTML",
        reply_markup=kb,
        protect_content=is_protected(),
    )
    track_msg(context, sent_qr)
    schedule_purge(context.bot, q.message.chat_id, context, [sent_qr.message_id], kind="qr")


async def verify_start(q, context, pid: int):
    await answer(q)
    plan = fetch_plan(pid)
    if not plan:
        await reply_q(q, "❌ Plan not found", context=context)
        return
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    context.user_data["verify_plan_id"] = pid
    context.user_data["verify_state"] = "awaiting_proof"
    sent = await send_msg(
        context.bot,
        q.message.chat_id,
        "📱 Payment screenshot OR UTR / Transaction ID bhejein (dono mein se koi ek kaafi hai).",
        reply_markup=back_kb("menu:home"),
        context=context,
    )
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="qr")


async def verify_handle_message(update: Update, context):
    if context.user_data.get("verify_state") != "awaiting_proof" or not update.message:
        return False
    msg = update.message
    user = msg.from_user
    uid = user.id

    screenshot = msg.photo[-1].file_id if msg.photo else ""
    utr = (msg.caption or msg.text or "").strip()
    if not screenshot and (len(utr) < 6 or not re.fullmatch(r"[A-Za-z0-9_-]{6,40}", utr)):
        await reply_msg(update, "❌ Screenshot bhejein ya valid UTR (6+ chars) bhejein.", context=context)
        return True

    pid = context.user_data.get("verify_plan_id")
    plan = fetch_plan(pid) if pid else None
    context.user_data.pop("verify_state", None)
    context.user_data.pop("verify_plan_id", None)
    if not plan:
        await reply_msg(update, "❌ Plan no longer exists", context=context)
        return True

    con = db()
    try:
        con.execute(
            "INSERT INTO payments(user_id, username, plan_id, plan_name, amount, validity, screenshot_file_id, utr, status, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
            (uid, user.username or "", pid, plan["name"], float(plan["price"]), int(plan["validity_days"]), screenshot, utr, now_iso()),
        )
        payment_id = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
    finally:
        con.close()

    mention = user_mention_html(uid, user.username or "", user.first_name or "")
    caption = (
        "💳 <b>NEW PAYMENT REQUEST</b>\n"
        "━━━━━━━━━━━━━━━\n"
        f"💎 Plan: <b>{esc(plan['name'])}</b>\n"
        f"👤 User: {mention}\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"💰 Amount: ₹{float(plan['price']):g}\n"
        f"🧾 UTR: <code>{esc(utr or 'Screenshot only')}</code>\n"
        f"🧾 Payment ID: #{payment_id}"
    )
    kb = InlineKeyboardMarkup([[
        btn("✅ Approve", f"admin:pay:approve:{payment_id}", style="success"),
        btn("❌ Reject", f"admin:pay:reject:{payment_id}", style="danger"),
    ]])
    for admin_id in current_admin_ids():
        try:
            if screenshot:
                await context.bot.send_photo(admin_id, screenshot, caption=caption, parse_mode="HTML", reply_markup=kb)
            else:
                await send_html(context.bot, admin_id, caption, reply_markup=kb)
        except TelegramError as exc:
            logger.warning("admin notify %s failed: %s", admin_id, exc)

    sent = await reply_msg(update, "✅ Payment verification submitted!\n⏳ Waiting for admin approval...", context=context)
    if sent:
        schedule_purge(context.bot, msg.chat_id, context, [sent.message_id], kind="normal")
    return True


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
        mention = user_mention_html(user.id, user.username or "", user.first_name or "")
        for admin_id in current_admin_ids():
            try:
                await send_html(
                    context.bot,
                    admin_id,
                    f"🆕 <b>NEW USER JOINED</b>\n👤 {mention}\n🆔 <code>{user.id}</code>",
                )
            except TelegramError:
                pass
    if is_user_blocked(user.id):
        await reply_msg(update, "⛔ You are permanently banned.", context=context)
        return
    await send_start_screen(context.bot, update.effective_chat.id, context)


async def help_cmd(update: Update, context):
    if not update.message:
        return
    msg = "/start — Main menu\n/help — Commands"
    if admin_only(update):
        msg += "\n/admin — Admin panel\n/admins — Admins list\n/done — Finish upload"
    sent = await reply_msg(update, msg, context=context)
    if sent:
        schedule_purge(context.bot, update.effective_chat.id, context, [sent.message_id], kind="normal")


async def admin_cmd(update: Update, context):
    if not update.message or not admin_only(update):
        return
    await purge_previous_chat(context.bot, update.effective_chat.id, context, keep_start_only=False)
    await send_msg(context.bot, update.effective_chat.id, "👑 Admin Panel", reply_markup=admin_main_keyboard(), context=context)


async def admins_cmd(update: Update, context):
    if not update.message or not admin_only(update):
        return
    lines = ["👑 Bot Admins"] + [f"🆔 <code>{uid}</code>" for uid in sorted(current_admin_ids())]
    await send_msg(context.bot, update.effective_chat.id, "\n".join(lines), reply_markup=admin_main_keyboard(), context=context)


async def done_cmd(update: Update, context):
    if not update.message:
        return
    state = context.user_data.get("_manual_state")
    if state == "welcome_videos":
        tmp = context.user_data.pop("wv_tmp", [])
        set_setting("welcome_videos", json.dumps(tmp))
        context.user_data.pop("_manual_state", None)
        await reply_msg(update, f"✅ Saved {len(tmp)} welcome videos", context=context)
    elif state == "demo_add":
        count = context.user_data.pop("demo_count", 0)
        context.user_data.pop("_manual_state", None)
        await reply_msg(update, f"✅ Added {count} demo media", context=context)


async def admin_dashboard(q, context):
    await answer(q)
    con = db()
    try:
        users = con.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        banned = con.execute("SELECT COUNT(*) AS c FROM users WHERE status='blocked'").fetchone()["c"]
        revenue = con.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM payments WHERE status='approved'").fetchone()["s"]
    finally:
        con.close()
    msg = (
        "📊 DASHBOARD\n"
        f"👥 Users: {users} (🚫 Banned: {banned})\n"
        f"💰 Revenue: ₹{float(revenue):.2f}\n"
        f"🏦 UPI: <code>{esc(get_setting('upi_id'))}</code>\n"
        f"⏱ Purge: {get_purge_delay('normal')}s / QR: {get_purge_delay('qr')}s\n"
        f"🏪 Proof Channel: {esc(get_setting('proof_channel') or 'Not set')}"
    )
    await edit_msg(q, msg, reply_markup=back_kb("admin:menu"))


async def admin_users_page(q, offset: int):
    await answer(q)
    con = db()
    try:
        rows = con.execute("SELECT id, username, first_name, status FROM users ORDER BY id DESC LIMIT 8 OFFSET ?", (offset,)).fetchall()
        total = con.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    finally:
        con.close()
    kb_rows = []
    for r in rows:
        is_ban = (r["status"] or "active") == "blocked"
        lbl = f"{'Unban' if is_ban else 'Ban'} {r['id']} ({r['first_name'] or r['username'] or 'User'})"
        kb_rows.append([btn(lbl[:60], f"admin:user:{'unban' if is_ban else 'ban'}:{r['id']}:{offset}", style="danger" if not is_ban else "success")])
    nav = []
    if offset > 0:
        nav.append(btn("⬅️ Prev", f"admin:users:{max(0, offset - 8)}", style="primary"))
    if offset + 8 < total:
        nav.append(btn("Next ➡️", f"admin:users:{offset + 8}", style="primary"))
    if nav:
        kb_rows.append(nav)
    kb_rows.append([btn("🔙 Back", "admin:menu", style="primary")])
    await edit_msg(q, f"👥 All Users ({offset + 1}-{min(offset + 8, total)} / {total})", reply_markup=InlineKeyboardMarkup(kb_rows))


async def admin_pay_approve(q, context, pid: int):
    await answer(q)
    payment = fetch_payment(pid)
    if not payment or payment["status"] != "pending":
        return
    uid = payment["user_id"]
    con = db()
    try:
        new_until = (datetime.now(timezone.utc) + timedelta(days=int(payment["validity"] or LIFETIME_DAYS))).isoformat()
        con.execute("UPDATE users SET premium_until=? WHERE id=?", (new_until, uid))
        con.execute("UPDATE payments SET status='approved', approved_at=? WHERE id=?", (now_iso(), pid))
    finally:
        con.close()

    plan = fetch_plan(payment["plan_id"])
    link = (plan["premium_link"] if plan and plan["premium_link"] else "") or (get_setting("premium_channel", "") or "")
    if link.startswith("@"):
        link = f"https://t.me/{link.lstrip('@')}"
    kb = InlineKeyboardMarkup([[btn("🔓 Join Premium Now", url=link, style="success")]]) if link else None
    msg = f"🎉 <b>Purchase Approved!</b>\n💎 Pack: <b>{esc(payment['plan_name'])}</b>\n💰 Amount: ₹{float(payment['amount'] or 0):g}"
    try:
        await send_html(context.bot, uid, msg, reply_markup=kb)
    except TelegramError:
        pass
    await send_proof_to_channel(context.bot, proof_text=f"✅ Verified · Pack: {payment['plan_name']} · ₹{float(payment['amount'] or 0):g}", photo_file_id=payment["screenshot_file_id"] or None)
    await answer(q, "Approved ✅", True)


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
        seen = set()
        ext_map = {
            "photo": ".jpg",
            "video": ".mp4",
            "animation": ".mp4",
            "audio": ".mp3",
            "voice": ".ogg",
            "doc": ".bin",
        }
        for kind, ref, fid, mtype in refs:
            if not fid or fid in seen:
                continue
            seen.add(fid)
            ext = ext_map.get(mtype, ".bin")
            fname = f"{kind}_{str(ref).replace(':', '_').replace('/', '_')}{ext}"
            out_path = os.path.join(media_dir, fname)
            try:
                tg_file = await context.bot.get_file(fid)
                await tg_file.download_to_drive(out_path)
                manifest.append({
                    "file_id": fid,
                    "kind": kind,
                    "ref": ref,
                    "path": os.path.join("media", fname),
                    "type": mtype,
                })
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
                caption=(
                    f"📤 Export Complete\n\n"
                    f"✅ Media: {ok_count}\n"
                    f"❌ Failed: {fail_count}\n"
                    f"📦 Size: {size_kb} KB"
                ),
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
    tmp = tempfile.mkdtemp(prefix="bimport_")
    try:
        tg_file = await context.bot.get_file(document.file_id)
        local = os.path.join(tmp, document.file_name or "import.bin")
        await tg_file.download_to_drive(local)
        if zipfile.is_zipfile(local):
            with zipfile.ZipFile(local, "r") as zf:
                zf.extractall(tmp)
            candidates = [os.path.join(r, fn) for r, _, fns in os.walk(tmp) for fn in fns if fn.endswith(".sqlite")]
            if not candidates:
                await reply_msg(update, "❌ No SQLite file in ZIP", context=context)
                return
            new_db = candidates[0]
        else:
            new_db = local
        shutil.copy2(new_db, DB_FILE)
        init_db()
        await reply_msg(update, "✅ Import complete", context=context)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def handle_admin_callback(q, context, data: str):
    if data == "admin:menu":
        await answer(q)
        await edit_msg(q, "👑 Admin Panel", reply_markup=admin_main_keyboard())
    elif data == "admin:dashboard":
        await admin_dashboard(q, context)
    elif data.startswith("admin:users:"):
        await admin_users_page(q, int(data.rsplit(":", 1)[1]))
    elif data.startswith("admin:user:"):
        _, _, action, uid_s, off_s = data.split(":")
        set_user_ban(int(uid_s), action == "ban")
        await admin_users_page(q, int(off_s))
    elif data == "admin:plans":
        await answer(q)
        plans = fetch_all_plans()
        rows = [[btn(f"{p['name']} — Link", f"admin:plan:link:{p['id']}", style="primary")] for p in plans]
        rows.append([btn("🔙 Back", "admin:menu", style="primary")])
        await edit_msg(q, "💎 Plans & Delivery Links (tap to edit)", reply_markup=InlineKeyboardMarkup(rows))
    elif data.startswith("admin:plan:link:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        p = fetch_plan(pid)
        context.user_data["edit_link_plan_id"] = pid
        context.user_data["_manual_state"] = "edit_plan_link_only"
        await edit_msg(q, f"🔗 Pack: {p['name']}\nCurrent: {p['premium_link'] or '-'}\nSend new link:", reply_markup=back_kb("admin:plans"))
    elif data.startswith("admin:set:"):
        await answer(q)
        key = data.split(":", 2)[2]
        context.user_data["_manual_state"] = f"set:{key}"
        await edit_msg(q, f"📝 Send new value for {key}:", reply_markup=back_kb("admin:menu"))
    elif data == "admin:proof:send":
        await answer(q)
        context.user_data["_manual_state"] = "proof_forward_input"
        await edit_msg(q, "📤 Forward proof or send photo/text:", reply_markup=back_kb("admin:menu"))
    elif data == "admin:protect":
        await answer(q)
        set_setting("protect_content", "0" if is_protected() else "1")
        await edit_msg(q, f"🛡 Content Protection: {'ON' if is_protected() else 'OFF'}", reply_markup=back_kb("admin:menu"))
    elif data == "admin:db:export":
        await export_database(q, context)
    elif data == "admin:db:import":
        await answer(q)
        context.user_data["_manual_state"] = "db_import"
        await edit_msg(q, "📥 Send ZIP or SQLite file:", reply_markup=back_kb("admin:menu"))
    elif data == "admin:db:backup":
        await backup_sqlite(q, context)
    elif data.startswith("admin:pay:approve:"):
        await admin_pay_approve(q, context, int(data.rsplit(":", 1)[1]))
    elif data.startswith("admin:pay:reject:"):
        await answer(q)
        pid = int(data.rsplit(":", 1)[1])
        con = db()
        try:
            con.execute("UPDATE payments SET status='rejected' WHERE id=?", (pid,))
        finally:
            con.close()
        await answer(q, "Rejected", True)
    else:
        await answer(q)


async def callback(update: Update, context):
    q = update.callback_query
    if not q or not q.from_user:
        return
    data = q.data or ""
    if not data.startswith("admin:") and is_user_blocked(q.from_user.id):
        await answer(q, "⛔ Permanently banned", True)
        return
    if data == "menu:home":
        await menu_home(q, context)
    elif data == "menu:membership":
        await menu_membership(q, context)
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
    elif data.startswith("admin:") and admin_only(update):
        await handle_admin_callback(q, context, data)


async def message_router(update: Update, context):
    if not update.message or not update.effective_user:
        return
    msg = update.message
    if context.user_data.get("verify_state") == "awaiting_proof":
        if await verify_handle_message(update, context):
            return

    state = context.user_data.get("_manual_state")
    if admin_only(update) and state:
        text = (msg.text or "").strip()
        context.user_data.pop("_manual_state", None)
        if state == "edit_plan_link_only":
            pid = context.user_data.pop("edit_link_plan_id", None)
            con = db()
            try:
                con.execute("UPDATE plans SET premium_link=? WHERE id=?", (text, pid))
            finally:
                con.close()
            await reply_msg(update, "✅ Pack link updated", context=context)
        elif state.startswith("set:"):
            key = state.split(":", 1)[1]
            set_setting(key, text)
            await reply_msg(update, f"✅ Updated {key}", context=context)
        elif state == "db_import" and msg.document:
            await import_from_zip(update, context, msg.document)
        elif state == "proof_forward_input":
            ok = await send_proof_to_channel(context.bot, proof_text=text or "✅ Verified", photo_file_id=msg.photo[-1].file_id if msg.photo else None)
            await reply_msg(update, "✅ Sent to proof channel" if ok else "⚠️ Check proof channel", context=context)
        return

    register_user(update.effective_user)


async def post_init(app: Application):
    init_db()
    me = await app.bot.get_me()
    logger.info("Bot started as @%s (%s)", me.username, me.id)


def build_app() -> Application:
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).concurrent_updates(True).build()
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
    build_app().run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
