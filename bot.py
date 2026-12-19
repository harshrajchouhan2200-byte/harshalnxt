import asyncio
import html
import io
import json
import logging
import os
import re
import shutil
import signal
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "8346199447"))
ADMIN_IDS = {ADMIN_ID}
try:
    ADMIN_IDS.update(int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip())
except ValueError:
    pass

DB_FILE = os.getenv("DB_FILE", "nhext.sqlite")
PLANS_JSON_FILE = os.getenv("PLANS_JSON_FILE", "plans.json")
RENDER_DEPLOY_HOOK = os.getenv("RENDER_DEPLOY_HOOK", "").strip()
EMOJI_FILE = "multi.txt"
ENABLE_PREMIUM_EMOJI = True
LIFETIME_DAYS = 36500
VERIFY_COOLDOWN_SEC = 10
DEFAULT_PURGE_DELAY_SEC = 600
QR_PURGE_DELAY_SEC = 600
DEFAULT_UPI_ID = "harshal-bhaichouhan@fam"

WELCOME_TEXT_DEFAULT = (
    "🔥 Welcome to Store 🔥\n"
    "━━━━━━━━━━━━━━━\n"
    "Select a pack below to view details and pay.\n"
    "⬇️ Choose a plan below:"
)
DEFAULT_PROOF_TEMPLATE = (
    "✅ Payment verified · Sale #{payment_id}\n\n"
    "🛍 PROOFS\n"
    "📦 Pack: {plan_name}\n"
    "💰 ₹{amount} · ⏳ {validity_label}\n"
    "👤 Buyer ID: {masked_user}\n"
    "🧾 UTR: {masked_utr}\n"
    "🆔 Order: {order_code}\n"
    "📅 {date_str}\n\n"
    "🤖 Official bot: {bot_mention}"
)
DEFAULT_PLAN_MSG = (
    "✨ {plan_name} ✨\n"
    "━━━━━━━━━━━━━━━\n"
    "💰 Price: ₹{price}\n"
    "⏳ Validity: Lifetime\n"
    "━━━━━━━━━━━━━━━\n\n"
    "⬇️ Tap below to pay &amp; get instant access!"
)
DEFAULT_PAY_MSG = (
    "💳 Scan &amp; Pay Securely ✨\n"
    "💰 Amount: ₹{price}\n"
    "💳 UPI: <code>{upi}</code>\n\n"
    "📱 Scan this QR with any UPI app\n"
    "✔️ Amount ₹{price} fills automatically\n"
    "📱 After paying, tap Verify Payment &amp; send screenshot"
)

FORMAT_LABELS = {
    "welcome_text": "Welcome Message",
    "default_plan_msg": "Default Plan Card",
    "default_pay_msg": "Default QR / Pay Caption",
    "howtobuy_msg": "How to Buy",
    "support_msg": "Support",
    "proof_msg": "Proof Menu",
    "proof_template": "Proof Channel Template",
}

PLAIN_EDIT_TARGETS = {
    "welcome_text": ("setting", "welcome_text", "Welcome Text"),
    "howtobuy_msg": ("setting", "howtobuy_msg", "How to Buy"),
    "support_msg": ("setting", "support_msg", "Support Message"),
    "proof_msg": ("setting", "proof_msg", "Proof Menu"),
    "proof_template": ("setting", "proof_template", "Proof Template"),
    "upi_id": ("setting", "upi_id", "UPI ID"),
    "default_plan_msg": ("setting", "default_plan_msg", "Default Plan Message"),
    "default_pay_msg": ("setting", "default_pay_msg", "Default Pay Message"),
}

PERMANENT_DEFAULTS = {
    "welcome_text": WELCOME_TEXT_DEFAULT,
    "welcome_image": "",
    "welcome_videos": "[]",
    "extra_admins": "",
    "upi_id": DEFAULT_UPI_ID,
    "support_id": "",
    "support_msg": "🆘 Need Help?\n━━━━━━━━━━━━━━━━━━━━\nOur support team is ready to help.\nTap below to reach out.",
    "howtobuy_msg": "📖 How to Buy\n\n1. Pick a pack\n2. Pay via UPI\n3. Send screenshot OR UTR\n4. Instant access after approval",
    "proof_msg": "🎯 Proof of Delivery\n━━━━━━━━━━━━━━━━━━━━\nAll deliveries verified.\nJoin our channel for live proof & updates.",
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

BOT_START_TS = time.monotonic()
LAST_ERROR = ""
LAST_HEALTH_OK = 0.0
LAST_HOOK_TS = 0.0

_USER_LAST_ACTION: dict[int, float] = {}
_PURGE_TASKS: dict[tuple[int, int], asyncio.Task] = {}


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


def format_bold_except_upi(html_text: str) -> str:
    """Wrap HTML segments in <b>...</b> while keeping <code>...</code> (UPI) un-bolded."""
    if not html_text:
        return ""
    parts = re.split(r"(<code>.*?</code>)", html_text, flags=re.DOTALL)
    out: list[str] = []
    for part in parts:
        if not part:
            continue
        if part.startswith("<code>") and part.endswith("</code>"):
            out.append(part)
        else:
            cleaned = re.sub(r"</?b>", "", part)
            out.append(f"<b>{cleaned}</b>")
    return "".join(out)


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

    code_ranges: list[tuple[int, int]] = []
    entities: list[MessageEntity] = []

    for tag_name, s_idx, e_idx in spans:
        if s_idx < len(u16_offsets) and e_idx < len(u16_offsets):
            length = u16_offsets[e_idx] - u16_offsets[s_idx]
            if tag_name == "code":
                code_ranges.append((u16_offsets[s_idx], u16_offsets[e_idx]))
                entities.append(MessageEntity(type=MessageEntity.CODE, offset=u16_offsets[s_idx], length=length))
            elif tag_name == "s":
                entities.append(MessageEntity(type=MessageEntity.STRIKETHROUGH, offset=u16_offsets[s_idx], length=length))
            elif tag_name == "b":
                entities.append(MessageEntity(type=MessageEntity.BOLD, offset=u16_offsets[s_idx], length=length))

    active_upi = (get_setting("upi_id", DEFAULT_UPI_ID) or DEFAULT_UPI_ID).strip()
    if active_upi and active_upi in clean:
        start_pos = clean.find(active_upi)
        u16_s = len(clean[:start_pos].encode("utf-16-le")) // 2
        u16_e = u16_s + len(active_upi.encode("utf-16-le")) // 2
        code_ranges.append((u16_s, u16_e))
        entities.append(MessageEntity(type=MessageEntity.CODE, offset=u16_s, length=u16_e - u16_s))

    if clean:
        bounds = sorted({0, u16_offsets[-1]} | {pt for r in code_ranges for pt in r})
        for a, b in zip(bounds, bounds[1:]):
            if b > a and not any(cs <= a and b <= ce for cs, ce in code_ranges):
                entities.append(MessageEntity(type=MessageEntity.BOLD, offset=a, length=b - a))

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


def parse_int_tail(data: str) -> int | None:
    try:
        return int(data.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return None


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


def clear_admin_states(context):
    if not context:
        return
    for k in (
        "_manual_state",
        "edit_link_plan_id",
        "edit_plan_id",
        "new_plan_name",
        "reject_id",
        "reject_chat_id",
        "reject_msg_id",
        "bc_content",
        "bc_target",
        "wv_tmp",
        "demo_count",
        "verify_state",
        "verify_plan_id",
    ):
        context.user_data.pop(k, None)


def track_msg(context, sent_msg, is_start: bool = False):
    if not sent_msg:
        return
    chat_id = int(sent_msg.chat_id)
    mid = int(sent_msg.message_id)
    if context is not None:
        tracked: list[int] = context.user_data.setdefault("tracked_msg_ids", [])
        if mid not in tracked:
            tracked.append(mid)
        if is_start:
            context.user_data["start_msg_id"] = mid
    try:
        con = db()
        try:
            con.execute("INSERT OR IGNORE INTO chat_msg_log(chat_id, message_id) VALUES(?, ?)", (chat_id, mid))
        finally:
            con.close()
    except sqlite3.Error:
        pass


def _remove_logged_msgs(chat_id: int, msg_ids: list[int]):
    if not msg_ids:
        return
    try:
        con = db()
        try:
            con.executemany("DELETE FROM chat_msg_log WHERE chat_id=? AND message_id=?", [(chat_id, int(m)) for m in msg_ids])
        finally:
            con.close()
    except sqlite3.Error:
        pass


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
        _remove_logged_msgs(chat_id, to_delete)


def schedule_purge(bot, chat_id: int, context, msg_ids: list[int], kind: str = "menu"):
    delay = get_purge_delay(kind)
    if delay <= 0 or not msg_ids:
        return

    for raw_mid in msg_ids:
        mid = int(raw_mid)
        key = (chat_id, mid)
        old_task = _PURGE_TASKS.get(key)
        if old_task and not old_task.done():
            old_task.cancel()

        async def _worker(target_mid: int, task_key: tuple[int, int]):
            try:
                await asyncio.sleep(delay)
                if context is not None:
                    tracked: list[int] = context.user_data.get("tracked_msg_ids") or []
                    context.user_data["tracked_msg_ids"] = [m for m in tracked if m != target_mid]
                await bot.delete_message(chat_id, target_mid)
                _remove_logged_msgs(chat_id, [target_mid])
            except asyncio.CancelledError:
                pass
            except TelegramError:
                _remove_logged_msgs(chat_id, [target_mid])
            except Exception as exc:
                logger.warning("purge (%s) error: %s", kind, exc)
            finally:
                _PURGE_TASKS.pop(task_key, None)

        _PURGE_TASKS[key] = asyncio.create_task(_worker(mid, key))


def sync_plans_from_json(path: str = PLANS_JSON_FILE):
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            items = json.load(f)
        if not isinstance(items, list):
            return
        con = db()
        try:
            for item in items:
                if "id" in item:
                    con.execute(
                        """
                        INSERT INTO plans(id, name, price, validity_days, premium_link, plan_message, pay_message, enabled)
                        VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            name=excluded.name,
                            price=excluded.price,
                            validity_days=excluded.validity_days,
                            premium_link=COALESCE(NULLIF(excluded.premium_link, ''), plans.premium_link),
                            enabled=excluded.enabled
                        """,
                        (
                            int(item["id"]),
                            str(item["name"]),
                            float(item["price"]),
                            int(item.get("validity_days", LIFETIME_DAYS)),
                            str(item.get("premium_link", "")),
                            str(item.get("plan_message", "")),
                            str(item.get("pay_message", "")),
                            int(item.get("enabled", 1)),
                        ),
                    )
        finally:
            con.close()
    except Exception as exc:
        logger.warning("plans.json sync failed: %s", exc)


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
            CREATE TABLE IF NOT EXISTS chat_msg_log(
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                PRIMARY KEY(chat_id, message_id)
            );
            CREATE INDEX IF NOT EXISTS idx_payments_user ON payments(user_id);
            CREATE INDEX IF NOT EXISTS idx_payments_status ON payments(status);
            CREATE INDEX IF NOT EXISTS idx_users_status ON users(status);
            """
        )
        for key, val in PERMANENT_DEFAULTS.items():
            con.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (key, val))

        cur_upi = con.execute("SELECT value FROM settings WHERE key='upi_id'").fetchone()
        if not cur_upi or not (cur_upi["value"] or "").strip():
            con.execute(
                "INSERT INTO settings(key, value) VALUES('upi_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (DEFAULT_UPI_ID,),
            )

        if con.execute("SELECT COUNT(*) AS c FROM plans").fetchone()["c"] == 0:
            seed_plans = [
                ("Pack 1 — ₹49", 49.0, LIFETIME_DAYS, "", "", "", 1),
                ("Pack 2 — ₹199", 199.0, LIFETIME_DAYS, "", "", "", 1),
                ("Pack 3 — ₹35", 35.0, LIFETIME_DAYS, "", "", "", 1),
                ("Pack 4 — ₹79", 79.0, LIFETIME_DAYS, "", "", "", 1),
                ("Pack 5 — ₹59", 59.0, LIFETIME_DAYS, "", "", "", 1),
                ("Pack 6 — ₹99", 99.0, LIFETIME_DAYS, "", "", "", 1),
            ]
            for row in seed_plans:
                con.execute(
                    "INSERT INTO plans(name, price, validity_days, premium_link, plan_message, pay_message, enabled) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?)",
                    row,
                )
    finally:
        con.close()
    sync_plans_from_json()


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


def is_admin_id(user_id: int | None) -> bool:
    return bool(user_id and int(user_id) in current_admin_ids())


def admin_only(obj) -> bool:
    user = getattr(obj, "effective_user", None) or getattr(obj, "from_user", None)
    return is_admin_id(user.id if user else None)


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


def with_admin_edit_btn(kb: InlineKeyboardMarkup | None, fmt_key: str, user_id: int | None) -> InlineKeyboardMarkup | None:
    if not is_admin_id(user_id):
        return kb
    rows = [list(r) for r in kb.inline_keyboard] if kb else []
    rows.append([
        btn("✏️ Edit Format", f"admin:fmt:{fmt_key}", style="danger"),
        btn("📝 Plain Edit", f"admin:plain:{fmt_key}", style="primary"),
    ])
    return InlineKeyboardMarkup(rows)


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


def post_approval_plans_keyboard(plans, join_url: str = ""):
    rows = []
    if join_url:
        rows.append([btn("🔓 Join Pack Channel", url=join_url, style="success")])
    for p in plans:
        rows.append([btn(f"🛒 Buy {p['name']}", f"plan:view:{p['id']}", style="primary")])
    return InlineKeyboardMarkup(rows)


def admin_main_keyboard():
    return InlineKeyboardMarkup([
        [btn("📊 Dashboard", "admin:dashboard", style="success"), btn("💎 Plans", "admin:plans", style="success")],
        [btn("🔗 Plan Links", "admin:plans:links", style="primary"), btn("✏️ Edit / Delete Plans", "admin:plans:view", style="primary")],
        [btn("🤖 Bot Name", "admin:bot:name", style="primary"), btn("🧬 Bot Bio", "admin:bot:bio", style="primary")],
        [btn("🧹 Clear All Chats", "admin:chats:clear", style="danger"), btn("🧼 Clear State", "admin:state:clear", style="primary")],
        [btn("📝 Plain Text Edit", "admin:plain_menu", style="success"), btn("👥 All Users", "admin:users:0", style="primary")],
        [btn("📤 Forward Proof", "admin:proof:send", style="primary"), btn("🏦 Edit UPI ID", "admin:set:upi_id", style="primary")],
        [btn("✏️ Edit Welcome Text", "admin:set:welcome_text", style="primary"), btn("✏️ Edit How to Buy", "admin:set:howtobuy_msg", style="primary")],
        [btn("✏️ Edit Support Text", "admin:set:support_msg", style="primary"), btn("✏️ Edit Proof Menu", "admin:set:proof_msg", style="primary")],
        [btn("🧾 Edit Proof Template", "admin:set:proof_template", style="primary"), btn("💳 Edit Pay Default", "admin:set:default_pay_msg", style="primary")],
        [btn("📝 Edit Plan Default", "admin:set:default_plan_msg", style="primary"), btn("📢 Broadcast", "admin:broadcast", style="primary")],
        [btn("🎨 Button Colours", "admin:colors", style="primary"), btn("⏱ Purge Delay (10m)", "admin:set:purge_delay_sec", style="primary")],
        [btn("⚙️ Bot Settings", "admin:settings", style="primary"), btn("🖼️ Welcome Media", "admin:welcome", style="primary")],
        [btn("🎬 Demo Media", "admin:demo", style="danger"), btn("🛡 Content Protection", "admin:protect", style="primary")],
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


def render_pay_caption(plan, upi: str) -> str:
    price = float(plan["price"])
    price_int = int(round(price))
    clean_upi = (get_setting("upi_id", DEFAULT_UPI_ID) or upi or DEFAULT_UPI_ID).strip()
    tpl = get_setting("default_pay_msg", DEFAULT_PAY_MSG) or DEFAULT_PAY_MSG
    rendered = (
        tpl.replace("{price}", str(price_int))
        .replace("{upi}", esc(clean_upi))
    )
    rendered = re.sub(
        r"(💳\s*(?:<b>)?(?:𝙐𝙋𝙄|UPI):?(?:</b>)?\s*)([^\n<]+)",
        lambda m: f"{m.group(1)}<code>{esc(m.group(2).strip())}</code>",
        rendered,
    )
    return format_bold_except_upi(rendered)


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


async def send_html(bot, chat_id, text, reply_markup=None, context=None, is_start: bool = False):
    protect = is_protected()
    bold_html = format_bold_except_upi(text)
    try:
        sent = await bot.send_message(
            chat_id,
            bold_html,
            parse_mode="HTML",
            reply_markup=reply_markup,
            protect_content=protect,
            disable_web_page_preview=True,
        )
        track_msg(context, sent, is_start=is_start)
        return sent
    except TelegramError as exc:
        logger.warning("send_html failed: %s", exc)
        return None


async def send_photo_msg(bot, chat_id, photo, text, reply_markup=None, force_protect=None, context=None):
    protect = is_protected() if force_protect is None else force_protect
    bold_caption = format_bold_except_upi(text) if text else ""
    try:
        sent = await bot.send_photo(
            chat_id,
            photo,
            caption=bold_caption or None,
            parse_mode="HTML" if bold_caption else None,
            reply_markup=reply_markup,
            protect_content=protect,
        )
        track_msg(context, sent)
        return sent
    except TelegramError:
        clean, ents = build_entities(text)
        sent = await bot.send_photo(chat_id, photo, caption=clean, caption_entities=ents, reply_markup=reply_markup, protect_content=protect)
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
                vid_msgs = await bot.send_media_group(chat_id, media=[InputMediaVideo(v, has_spoiler=True) for v in vids], protect_content=protect)
                for m in vid_msgs:
                    track_msg(context, m)
                    current_ids.append(m.message_id)
            except TelegramError:
                pass

    kb = with_admin_edit_btn(start_menu_keyboard(plans), "welcome_text", chat_id)
    main_msg = await send_html(bot, chat_id, welcome_text, reply_markup=kb, context=context, is_start=True)
    if main_msg:
        current_ids.append(main_msg.message_id)
    schedule_purge(bot, chat_id, context, current_ids, kind="menu")
    return main_msg


async def send_proof_to_channel(bot, proof_text: str, photo_file_id: str | None = None, reply_markup=None, source_chat_id=None, source_message_id=None):
    proof = (get_setting("proof_channel", "") or "").strip()
    if not proof:
        return False
    if proof.startswith(("https://t.me/", "t.me/")):
        slug = proof.rstrip("/").split("/")[-1]
        target = slug if slug.startswith("+") else "@" + slug
    else:
        target = proof
    try:
        if source_chat_id and source_message_id:
            await bot.forward_message(chat_id=target, from_chat_id=source_chat_id, message_id=source_message_id)
        elif photo_file_id:
            await send_photo_msg(bot, target, photo_file_id, proof_text or "✅ Verified Proof", reply_markup=reply_markup)
        else:
            await send_msg(bot, target, proof_text or "✅ Verified Proof", reply_markup=reply_markup)
        return True
    except TelegramError as exc:
        logger.warning("proof channel send failed: %s", exc)
        return False


async def _run_broadcast(bot, content: dict, target: str, admin_chat_id: int):
    con = db()
    try:
        if target == "premium":
            rows = con.execute("SELECT id FROM users WHERE status='active' AND premium_until IS NOT NULL AND premium_until > ?", (now_iso(),)).fetchall()
        elif target == "free":
            rows = con.execute("SELECT id FROM users WHERE status='active' AND (premium_until IS NULL OR premium_until <= ?)", (now_iso(),)).fetchall()
        else:
            rows = con.execute("SELECT id FROM users WHERE status='active'").fetchall()
    finally:
        con.close()

    ids = [r["id"] for r in rows]
    total = success = failed = 0
    sem = asyncio.Semaphore(20)

    async def _one(uid: int):
        nonlocal total, success, failed
        total += 1
        async with sem:
            for _ in range(3):
                try:
                    ctype, fid, txt = content.get("type"), content.get("file_id"), content.get("text") or ""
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

    await asyncio.gather(*(_one(uid) for uid in ids))
    con = db()
    try:
        con.execute(
            "INSERT INTO broadcasts(content_type, file_id, text, target, created_at, total, success, failed) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (content.get("type", "text"), content.get("file_id", ""), content.get("text", ""), target, now_iso(), total, success, failed),
        )
    finally:
        con.close()
    await send_msg(bot, admin_chat_id, f"📢 Broadcast Complete\n👥 Total: {total}\n✅ Success: {success}\n❌ Failed: {failed}")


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
    current_ids: list[int] = []

    if photos:
        try:
            msgs = await bot.send_media_group(chat_id, media=[InputMediaPhoto(fid, has_spoiler=True) for fid in photos[:10]], protect_content=protect)
            for m in msgs:
                track_msg(context, m)
                current_ids.append(m.message_id)
        except TelegramError:
            pass
    if videos:
        try:
            msgs = await bot.send_media_group(chat_id, media=[InputMediaVideo(fid, has_spoiler=True) for fid in videos[:10]], protect_content=protect)
            for m in msgs:
                track_msg(context, m)
                current_ids.append(m.message_id)
        except TelegramError:
            pass

    plan = fetch_plan(pid)
    if not plan:
        return
    price_num = int(round(float(plan["price"])))
    tpl = get_setting("default_plan_msg", DEFAULT_PLAN_MSG) or DEFAULT_PLAN_MSG
    msg_text = format_bold_except_upi(
        (plan["plan_message"] or tpl).replace("{plan_name}", esc(plan["name"])).replace("{price}", str(price_num))
    )
    kb = InlineKeyboardMarkup([
        [btn("💳 Pay Now (Secure UPI)", f"plan:pay:{pid}", style="danger")],
        [btn("🔙 Back to Plans", "menu:home", style="primary")],
    ])
    kb = with_admin_edit_btn(kb, f"plan_msg:{pid}", chat_id)
    main = await send_html(bot, chat_id, msg_text, reply_markup=kb, context=context)
    if main:
        current_ids.append(main.message_id)
    schedule_purge(bot, chat_id, context, current_ids, kind="qr")


async def _clear_all_bot_chats(bot, admin_chat_id: int):
    con = db()
    try:
        rows = con.execute("SELECT chat_id, message_id FROM chat_msg_log").fetchall()
    finally:
        con.close()

    deleted = 0
    failed = 0
    sem = asyncio.Semaphore(15)

    async def _del(cid: int, mid: int):
        nonlocal deleted, failed
        async with sem:
            try:
                await bot.delete_message(cid, mid)
                deleted += 1
            except TelegramError:
                failed += 1

    await asyncio.gather(*(_del(int(r["chat_id"]), int(r["message_id"])) for r in rows))

    con = db()
    try:
        con.execute("DELETE FROM chat_msg_log")
    finally:
        con.close()

    await send_html(
        bot,
        admin_chat_id,
        f"🧹 Clear All Chats Complete\n✅ Deleted: {deleted}\n⚠️ Skipped/Old: {failed}",
    )


async def menu_home(q, context):
    await answer(q)
    await send_start_screen(context.bot, q.message.chat_id, context)


async def menu_membership(q, context):
    await answer(q)
    uid = q.from_user.id
    con = db()
    try:
        user = con.execute("SELECT premium_until FROM users WHERE id=?", (uid,)).fetchone()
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

    rows = []
    if last_pay and last_pay["status"] == "pending":
        rows.append([btn("✅ I have paid", f"plan:verify:{last_pay['plan_id']}", style="success")])
    rows.append([btn("💎 View plans", "menu:home", style="primary")])
    rows.append([btn("❌ Cancel", "menu:home", style="danger")])
    msg = (
        "🎟 My Membership\n"
        "━━━━━━━━━━━━━━━\n"
        f"Status: {'👑 Active Premium' if active else '🆓 Free Account'}\n"
        f"Validity: {expiry_txt}"
    )
    sent = await send_html(context.bot, q.message.chat_id, msg, reply_markup=InlineKeyboardMarkup(rows), context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="menu")


async def menu_howtobuy(q, context):
    await answer(q)
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    kb = with_admin_edit_btn(back_kb("menu:home"), "howtobuy_msg", q.from_user.id)
    sent = await send_msg(context.bot, q.message.chat_id, get_setting("howtobuy_msg", ""), reply_markup=kb, context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="menu")


async def menu_support(q, context):
    await answer(q)
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    kb = InlineKeyboardMarkup([
        [btn("💬 Contact Support", "menu:support:contact", style="success")],
        [btn("🔙 Cancel", "menu:home", style="danger")],
    ])
    kb = with_admin_edit_btn(kb, "support_msg", q.from_user.id)
    sent = await send_msg(context.bot, q.message.chat_id, get_setting("support_msg", ""), reply_markup=kb, context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="menu")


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
    kb = with_admin_edit_btn(InlineKeyboardMarkup(rows), "proof_msg", q.from_user.id)
    sent = await send_msg(context.bot, q.message.chat_id, get_setting("proof_msg", ""), reply_markup=kb, context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="menu")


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
    upi = (get_setting("upi_id", DEFAULT_UPI_ID) or DEFAULT_UPI_ID).strip()
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)

    price = float(plan["price"])
    amount = f"{price:.2f}".rstrip("0").rstrip(".")
    uri = "upi://pay?" + urllib.parse.urlencode({"pa": upi, "pn": "Store", "am": amount, "cu": "INR"})
    qr_buf = io.BytesIO()
    qrcode.make(uri).save(qr_buf, format="PNG")
    qr_buf.seek(0)

    caption = render_pay_caption(plan, upi)
    kb = InlineKeyboardMarkup([
        [btn("✅ Verify Payment", f"plan:verify:{pid}", style="success")],
        [btn("🔙 Back to Plans", "menu:home", style="primary")],
    ])
    kb = with_admin_edit_btn(kb, f"pay_msg:{pid}", q.from_user.id)
    sent_qr = await context.bot.send_photo(
        q.message.chat_id, qr_buf, caption=caption, parse_mode="HTML", reply_markup=kb, protect_content=is_protected()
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
    screenshot = msg.photo[-1].file_id if msg.photo else ""
    utr = (msg.caption or msg.text or "").strip()
    if not screenshot and (len(utr) < 6 or not re.fullmatch(r"[A-Za-z0-9_-]{6,40}", utr)):
        await reply_msg(update, "❌ Screenshot bhejein ya valid UTR (6+ chars) bhejein.", context=context)
        return True

    now_ts = time.monotonic()
    if now_ts - context.user_data.get("last_verify_submit", 0.0) < VERIFY_COOLDOWN_SEC:
        await reply_msg(update, "⏳ Thoda ruk kar try karein.", context=context)
        return True

    pid = context.user_data.pop("verify_plan_id", None)
    context.user_data.pop("verify_state", None)
    plan = fetch_plan(pid) if pid else None
    if not plan:
        return True

    con = db()
    try:
        con.execute(
            "INSERT INTO payments(user_id, username, plan_id, plan_name, amount, validity, screenshot_file_id, utr, status, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
            (user.id, user.username or "", pid, plan["name"], float(plan["price"]), int(plan["validity_days"]), screenshot, utr, now_iso()),
        )
        payment_id = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
    finally:
        con.close()

    context.user_data["last_verify_submit"] = now_ts
    mention = user_mention_html(user.id, user.username or "", user.first_name or "")
    caption = format_bold_except_upi(
        "💳 NEW PAYMENT REQUEST\n"
        "━━━━━━━━━━━━━━━\n"
        f"💎 Plan: {esc(plan['name'])}\n"
        f"👤 User: {mention}\n"
        f"🆔 ID: <code>{user.id}</code>\n"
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
    sent = await reply_msg(update, "✅ Payment submitted! Waiting for admin approval...", context=context)
    if sent:
        schedule_purge(context.bot, msg.chat_id, context, [sent.message_id], kind="menu")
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
                await send_html(context.bot, admin_id, f"🆕 NEW USER JOINED\n👤 {mention}\n🆔 <code>{user.id}</code>")
            except TelegramError:
                pass
    if is_user_blocked(user.id):
        await reply_msg(update, "⛔ You are permanently banned.", context=context)
        return
    await send_start_screen(context.bot, update.effective_chat.id, context)


async def help_cmd(update: Update, context):
    if not update.message:
        return
    txt = "/start — Main menu\n/help — Commands"
    if admin_only(update):
        txt += "\n/admin — Admin panel\n/admins — Admins list\n/done — Finish upload\n/cancel — Clear active state"
    sent = await reply_msg(update, txt, context=context)
    if sent:
        schedule_purge(context.bot, update.effective_chat.id, context, [sent.message_id], kind="menu")


async def cancel_cmd(update: Update, context):
    if not update.message or not update.effective_user:
        return
    clear_admin_states(context)
    await reply_msg(update, "🧹 Active state cleared.", context=context)


async def admin_cmd(update: Update, context):
    if not update.message or not update.effective_user:
        return
    uid = update.effective_user.id
    if not is_admin_id(uid):
        await update.message.reply_text(f"⛔ Access denied. Your ID: {uid}")
        return
    clear_admin_states(context)
    await purge_previous_chat(context.bot, update.effective_chat.id, context, keep_start_only=False)
    sent = await send_msg(context.bot, update.effective_chat.id, "👑 Admin Panel", reply_markup=admin_main_keyboard(), context=context)
    if sent:
        schedule_purge(context.bot, update.effective_chat.id, context, [sent.message_id], kind="menu")


async def admins_cmd(update: Update, context):
    if not update.message or not admin_only(update):
        return
    lines = ["👑 Bot Admins"] + [f"🆔 <code>{uid}</code>" for uid in sorted(current_admin_ids())]
    await send_html(context.bot, update.effective_chat.id, "\n".join(lines), reply_markup=admin_main_keyboard(), context=context)


async def done_cmd(update: Update, context):
    if not update.message or not admin_only(update):
        return
    state = context.user_data.pop("_manual_state", None)
    if state == "welcome_videos":
        tmp = context.user_data.pop("wv_tmp", [])
        set_setting("welcome_videos", json.dumps(tmp))
        await reply_msg(update, f"✅ Saved {len(tmp)} welcome videos", context=context)
    elif state == "demo_add":
        cnt = context.user_data.pop("demo_count", 0)
        await reply_msg(update, f"✅ Added {cnt} demo media", context=context)
    else:
        await reply_msg(update, "ℹ️ Nothing to finish", context=context)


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


def _plans_edit_rows():
    plans = fetch_all_plans()
    rows = [
        [
            btn(f"{p['name']} • ₹{float(p['price']):g}", f"admin:plan:view:{p['id']}", style="primary"),
            btn("✏️ Edit", f"admin:plan:edit:{p['id']}", style="success"),
            btn("🗑️", f"admin:plan:delete:{p['id']}", style="danger"),
        ]
        for p in plans
    ]
    rows.append([btn("🔙 Back", "admin:plans", style="primary")])
    return InlineKeyboardMarkup(rows)


async def _show_plan_card(q, pid: int):
    p = fetch_plan(pid)
    if not p:
        await answer(q, "Plan not found", True)
        return
    details_preview = (p["plan_message"] or "").strip() or "(using default plan template)"
    msg = (
        f"💎 Name: {esc(p['name'])}\n"
        f"📝 Plan Details:\n{esc(details_preview[:300])}\n"
        f"💰 Price: ₹{float(p['price']):g}\n"
        f"🔗 Link: <code>{esc(p['premium_link'] or '-')}</code>"
    )
    kb = InlineKeyboardMarkup([
        [
            btn("✏️ Edit All", f"admin:plan:edit:{pid}", style="success"),
            btn("🔗 Link Only", f"admin:plan:link:{pid}", style="primary"),
        ],
        [btn("🗑️ Delete Plan", f"admin:plan:delete:{pid}", style="danger")],
        [btn("🔙 Back", "admin:plans:view", style="primary")],
    ])
    await edit_msg(q, format_bold_except_upi(msg), reply_markup=kb)


async def admin_pay_approve(q, context, pid: int):
    await answer(q)
    payment = fetch_payment(pid)
    if not payment or payment["status"] != "pending":
        await answer(q, "Already processed", True)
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
    slip = (
        "🎉 Payment Approved!\n"
        f"📦 Pack: {esc(payment['plan_name'])}\n"
        f"💰 Amount: ₹{float(payment['amount'] or 0):g}\n"
        f"🧾 Order: #{pid}"
    )
    kb = post_approval_plans_keyboard(fetch_enabled_plans(), join_url=link)
    try:
        await send_html(context.bot, uid, slip, reply_markup=kb)
    except TelegramError:
        pass
    tpl = get_setting("proof_template", DEFAULT_PROOF_TEMPLATE) or DEFAULT_PROOF_TEMPLATE
    proof_txt = (
        tpl.replace("{payment_id}", str(pid))
        .replace("{plan_name}", payment["plan_name"] or "")
        .replace("{amount}", f"{float(payment['amount'] or 0):g}")
        .replace("{validity_label}", "Lifetime")
        .replace("{masked_user}", mask_value(str(uid)))
        .replace("{masked_utr}", mask_value(payment["utr"] or ""))
        .replace("{order_code}", f"ORD{pid:04d}")
        .replace("{date_str}", datetime.now(timezone.utc).strftime("%d %b %Y"))
        .replace("{bot_mention}", f"@{context.bot.username}" if context.bot.username else "Bot")
    )
    await send_proof_to_channel(context.bot, proof_txt, payment["screenshot_file_id"] or None)
    try:
        await q.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup([[btn("✅ APPROVED", "noop", style="success")]]))
    except TelegramError:
        pass
    await answer(q, "Approved ✅", True)


async def backup_sqlite(q, context):
    await answer(q, "Backing up...")
    tmp = tempfile.mkdtemp(prefix="bbackup_")
    dest = os.path.join(tmp, "next.sqlite")
    src, out = db(), sqlite3.connect(dest)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    try:
        with open(dest, "rb") as f:
            await context.bot.send_document(q.message.chat_id, f, filename="next.sqlite", caption="💾 SQLite Backup")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def export_database(q, context):
    await answer(q, "Preparing...")
    tmp = tempfile.mkdtemp(prefix="bexport_")
    try:
        db_dest = os.path.join(tmp, "next.sqlite")
        src, out = db(), sqlite3.connect(db_dest)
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

        manifest, ok_c, fail_c, seen = [], 0, 0, set()
        ext_map = {"photo": ".jpg", "video": ".mp4", "animation": ".mp4", "doc": ".bin"}
        for kind, ref, fid, mtype in refs:
            if not fid or fid in seen:
                continue
            seen.add(fid)
            fname = f"{kind}_{str(ref).replace(':', '_').replace('/', '_')}{ext_map.get(mtype, '.bin')}"
            try:
                tg_file = await context.bot.get_file(fid)
                await tg_file.download_to_drive(os.path.join(media_dir, fname))
                manifest.append({"file_id": fid, "kind": kind, "ref": ref, "path": f"media/{fname}", "type": mtype})
                ok_c += 1
            except Exception:
                fail_c += 1

        with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f)

        formats_dump = {"settings": {k: get_setting(k, "") for k in FORMAT_LABELS}, "plans": []}
        con = db()
        try:
            for r in con.execute("SELECT id, name, plan_message, pay_message FROM plans ORDER BY id ASC"):
                formats_dump["plans"].append(dict(r))
        finally:
            con.close()
        with open(os.path.join(tmp, "formats.json"), "w", encoding="utf-8") as f:
            json.dump(formats_dump, f, ensure_ascii=False, indent=2)

        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        zip_path = os.path.join(tempfile.gettempdir(), f"export_{ts}.zip")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for root, _, files in os.walk(tmp):
                for fn in files:
                    full = os.path.join(root, fn)
                    zf.write(full, os.path.relpath(full, tmp))
        size_kb = os.path.getsize(zip_path) // 1024
        with open(zip_path, "rb") as f:
            await context.bot.send_document(
                q.message.chat_id,
                f,
                filename=f"export_{ts}.zip",
                caption=f"📤 Export Complete\n✅ Media: {ok_c} · ❌ Failed: {fail_c}\n📦 Size: {size_kb} KB",
            )
        os.remove(zip_path)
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
            candidates = [os.path.join(r, fn) for r, _, fns in os.walk(tmp) for fn in fns if fn.endswith(".sqlite")]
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
            if not {"users", "plans", "payments", "settings"}.issubset(tables):
                await reply_msg(update, "❌ Missing required tables", context=context)
                return
        finally:
            check_con.close()

        if os.path.exists(DB_FILE):
            shutil.copy2(DB_FILE, backup)
        shutil.copy2(new_db, DB_FILE)
        init_db()

        fmt_path = os.path.join(tmp, "formats.json")
        if os.path.exists(fmt_path):
            with open(fmt_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for k, v in (data.get("settings") or {}).items():
                if k in FORMAT_LABELS and v is not None:
                    set_setting(k, str(v))
            con = db()
            try:
                for p in data.get("plans") or []:
                    con.execute(
                        "UPDATE plans SET plan_message=?, pay_message=? WHERE id=?",
                        (p.get("plan_message", ""), p.get("pay_message", ""), p.get("id")),
                    )
            finally:
                con.close()

        try:
            await msg.delete()
        except TelegramError:
            pass
        await reply_msg(update, "✅ Import complete", context=context)
        if os.path.exists(backup):
            os.remove(backup)
    except Exception as exc:
        if os.path.exists(backup):
            shutil.copy2(backup, DB_FILE)
            init_db()
        await reply_msg(update, f"❌ Import failed: {exc}", context=context)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def open_plain_editor(q, context, key: str):
    await answer(q)
    clear_admin_states(context)
    if key.startswith(("plan_msg:", "pay_msg:")):
        kind, pid_s = key.split(":", 1)
        if not pid_s.isdigit():
            await answer(q, "Invalid plan ID", True)
            return
        plan = fetch_plan(int(pid_s))
        if not plan:
            await answer(q, "Plan not found", True)
            return
        col = "plan_message" if kind == "plan_msg" else "pay_message"
        current = plan[col] or ""
        label = f"{plan['name']} ({'Plan' if kind == 'plan_msg' else 'Pay'})"
    else:
        meta = PLAIN_EDIT_TARGETS.get(key)
        if not meta:
            await answer(q, "Unknown field", True)
            return
        current = get_setting(meta[1], "") or ""
        label = meta[2]

    context.user_data["_manual_state"] = f"edit_plain:{key}"
    await q.message.reply_text(
        f"📝 Plain Edit: {label}\n\nCurrent:\n{current or '(empty)'}\n\nSend plain text (or 'reset', '/cancel').",
        reply_markup=InlineKeyboardMarkup([[btn("❌ Cancel", "admin:state:clear", style="danger")]]),
    )


async def handle_admin_callback(q, context, data: str):
    if data == "admin:bot:name":
        await answer(q)
        clear_admin_states(context)
        context.user_data["_manual_state"] = "set_bot_name"
        await edit_msg(q, "🤖 Send new Bot Profile Name (2–64 chars) or /cancel:", reply_markup=back_kb("admin:menu"))
    elif data == "admin:bot:bio":
        await answer(q)
        clear_admin_states(context)
        context.user_data["_manual_state"] = "set_bot_bio"
        await edit_msg(q, "🧬 Send new Bot Bio / Short Description (up to 120 chars) or /cancel:", reply_markup=back_kb("admin:menu"))
    elif data == "admin:chats:clear":
        await answer(q, "Clearing chats...")
        clear_admin_states(context)
        await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
        asyncio.create_task(_clear_all_bot_chats(context.bot, q.message.chat_id))
    elif data == "admin:state:clear":
        clear_admin_states(context)
        await answer(q, "State cleared")
        await edit_msg(q, "👑 Admin Panel", reply_markup=admin_main_keyboard())
    elif data == "admin:plain_menu":
        await answer(q)
        clear_admin_states(context)
        rows = [[btn(label, f"admin:plain:{k}", style="primary")] for k, (_, _, label) in PLAIN_EDIT_TARGETS.items()]
        rows.append([btn("🔙 Back", "admin:menu", style="primary")])
        await edit_msg(q, "📝 Select field for Plain Edit:", reply_markup=InlineKeyboardMarkup(rows))
    elif data.startswith("admin:plain:"):
        await open_plain_editor(q, context, data.split("admin:plain:", 1)[1])
    elif data == "admin:menu":
        await answer(q)
        clear_admin_states(context)
        await edit_msg(q, "👑 Admin Panel", reply_markup=admin_main_keyboard())
    elif data == "admin:dashboard":
        await answer(q)
        con = db()
        try:
            users = con.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            banned = con.execute("SELECT COUNT(*) AS c FROM users WHERE status='blocked'").fetchone()["c"]
            rev = con.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM payments WHERE status='approved'").fetchone()["s"]
        finally:
            con.close()
        await edit_msg(
            q,
            f"📊 Users: {users} (🚫 {banned})\n💰 Revenue: ₹{float(rev):.2f}\n🏦 UPI: <code>{esc(get_setting('upi_id'))}</code>",
            reply_markup=back_kb("admin:menu"),
        )
    elif data.startswith("admin:users:"):
        off = parse_int_tail(data)
        if off is not None:
            await admin_users_page(q, off)
    elif data.startswith("admin:user:"):
        parts = data.split(":")
        if len(parts) < 5:
            return
        _, _, action, uid_s, off_s = parts[:5]
        if uid_s.isdigit() and off_s.isdigit():
            set_user_ban(int(uid_s), action == "ban")
            await admin_users_page(q, int(off_s))
    elif data == "admin:plans":
        await answer(q)
        kb = InlineKeyboardMarkup([
            [btn("➕ Add Plan", "admin:plans:add", style="success")],
            [btn("🔗 Change Plan Links", "admin:plans:links", style="primary")],
            [btn("✏️ Edit / Delete Plans", "admin:plans:view", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        await edit_msg(q, "💎 Plans Management", reply_markup=kb)
    elif data == "admin:plans:links":
        await answer(q)
        plans = fetch_all_plans()
        rows = [[btn(f"🔗 {p['name']}", f"admin:plan:link:{p['id']}", style="primary")] for p in plans]
        rows.append([btn("🔙 Back", "admin:plans", style="primary")])
        await edit_msg(q, "🔗 Select a plan to update its buyer delivery link:", reply_markup=InlineKeyboardMarkup(rows))
    elif data == "admin:plans:view":
        await answer(q)
        await edit_msg(q, "📋 Edit or Delete Plans", reply_markup=_plans_edit_rows())
    elif data.startswith("admin:plan:view:"):
        pid = parse_int_tail(data)
        if pid is None:
            return
        await answer(q)
        await _show_plan_card(q, pid)
    elif data.startswith("admin:plan:link:"):
        pid = parse_int_tail(data)
        if pid is None:
            return
        await answer(q)
        clear_admin_states(context)
        p = fetch_plan(pid)
        context.user_data["edit_link_plan_id"] = pid
        context.user_data["_manual_state"] = "edit_plan_link_only"
        await edit_msg(q, f"🔗 Pack: {p['name'] if p else pid}\nSend new buyer link:", reply_markup=back_kb("admin:plans:links"))
    elif data.startswith("admin:plan:edit:"):
        pid = parse_int_tail(data)
        if pid is None:
            return
        await answer(q)
        clear_admin_states(context)
        p = fetch_plan(pid)
        if not p:
            await answer(q, "Plan not found", True)
            return
        context.user_data["edit_plan_id"] = pid
        context.user_data["_manual_state"] = "edit_plan_name"
        await edit_msg(
            q,
            format_bold_except_upi(
                f"✏️ Editing Plan #{pid}\n\n"
                f"1/4 Name (current: {esc(p['name'])})\n"
                "Send new Name, or type skip:"
            ),
            reply_markup=InlineKeyboardMarkup([[btn("❌ Cancel", "admin:state:clear", style="danger")]]),
        )
    elif data.startswith("admin:plan:delete:"):
        pid = parse_int_tail(data)
        if pid is None:
            return
        con = db()
        try:
            con.execute("DELETE FROM plans WHERE id=?", (pid,))
        finally:
            con.close()
        await answer(q, "Deleted", True)
        await edit_msg(q, "📋 Edit or Delete Plans", reply_markup=_plans_edit_rows())
    elif data == "admin:plans:add":
        await answer(q)
        clear_admin_states(context)
        context.user_data["_manual_state"] = "plan_name"
        await edit_msg(q, "📝 Send Plan Name:", reply_markup=back_kb("admin:plans"))
    elif data.startswith("admin:set:"):
        await answer(q)
        clear_admin_states(context)
        key = data.split(":", 2)[2]
        context.user_data["_manual_state"] = f"set:{key}"
        await edit_msg(q, f"📝 Send new value for {key}:", reply_markup=back_kb("admin:menu"))
    elif data == "admin:colors":
        await answer(q)
        kb = InlineKeyboardMarkup([
            [btn("Plan Blue", "admin:color:plan:primary", style="primary"), btn("Plan Green", "admin:color:plan:success", style="success")],
            [btn("Bot Green", "admin:color:bot:success", style="success"), btn("Bot Blue", "admin:color:bot:primary", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        await edit_msg(q, "🎨 Button Colours", reply_markup=kb)
    elif data.startswith("admin:color:"):
        parts = data.split(":")
        if len(parts) < 4:
            return
        _, _, grp, col = parts[:4]
        set_setting("start_plan_style" if grp == "plan" else "start_bottom_style", col)
        await answer(q, "Updated ✅", True)
    elif data == "admin:settings":
        await answer(q)
        kb = InlineKeyboardMarkup([
            [btn("Set Proof Channel", "admin:set:proof_channel", style="primary"), btn("Set Premium Channel", "admin:set:premium_channel", style="primary")],
            [btn("Set Support ID", "admin:set:support_id", style="primary"), btn("Add Extra Admins", "admin:set:extra_admins", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        await edit_msg(q, "⚙️ Bot Settings", reply_markup=kb)
    elif data == "admin:welcome":
        await answer(q)
        kb = InlineKeyboardMarkup([
            [btn("Set Welcome Image", "admin:set:welcome_image", style="primary")],
            [btn("Upload Welcome Videos (/done)", "admin:wv:start", style="success")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        await edit_msg(q, "🖼️ Welcome Media", reply_markup=kb)
    elif data == "admin:wv:start":
        await answer(q)
        clear_admin_states(context)
        context.user_data["wv_tmp"] = []
        context.user_data["_manual_state"] = "welcome_videos"
        await edit_msg(q, "Send videos one by one, then /done", reply_markup=back_kb("admin:welcome"))
    elif data == "admin:demo":
        await answer(q)
        clear_admin_states(context)
        context.user_data["demo_count"] = 0
        context.user_data["_manual_state"] = "demo_add"
        await edit_msg(q, "Send demo media one by one, then /done", reply_markup=back_kb("admin:menu"))
    elif data == "admin:broadcast":
        await answer(q)
        kb = InlineKeyboardMarkup([
            [btn("👥 All", "admin:broadcast:target:all", style="primary"), btn("💎 Premium", "admin:broadcast:target:premium", style="success"), btn("🆓 Free", "admin:broadcast:target:free", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        await edit_msg(q, "📢 Broadcast Target", reply_markup=kb)
    elif data.startswith("admin:broadcast:target:"):
        await answer(q)
        clear_admin_states(context)
        context.user_data["bc_target"] = data.rsplit(":", 1)[1]
        context.user_data["_manual_state"] = "broadcast_content"
        await edit_msg(q, "📢 Send broadcast content:", reply_markup=back_kb("admin:broadcast"))
    elif data == "admin:broadcast:send":
        await answer(q)
        content = context.user_data.get("bc_content")
        target = context.user_data.get("bc_target", "all")
        clear_admin_states(context)
        if content:
            asyncio.create_task(_run_broadcast(context.bot, content, target, q.message.chat_id))
            await edit_msg(q, "📢 Broadcast started...", reply_markup=back_kb("admin:menu"))
    elif data == "admin:proof:send":
        await answer(q)
        clear_admin_states(context)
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
        clear_admin_states(context)
        context.user_data["_manual_state"] = "db_import"
        await edit_msg(q, "📥 Send ZIP or SQLite file:", reply_markup=back_kb("admin:menu"))
    elif data == "admin:db:backup":
        await backup_sqlite(q, context)
    elif data.startswith("admin:fmt:"):
        fmt_key = data.split("admin:fmt:", 1)[1]
        clear_admin_states(context)
        context.user_data["_manual_state"] = f"edit_fmt:{fmt_key}"
        if fmt_key.startswith(("plan_msg:", "pay_msg:")):
            kind, pid_s = fmt_key.split(":", 1)
            if not pid_s.isdigit():
                await answer(q, "Invalid plan ID", True)
                return
            p = fetch_plan(int(pid_s))
            col = "plan_message" if kind == "plan_msg" else "pay_message"
            cur = (p[col] if p and p[col] else "") or get_setting("default_plan_msg" if kind == "plan_msg" else "default_pay_msg", "")
            title = f"{p['name'] if p else 'Plan'} ({kind})"
        else:
            cur = get_setting(fmt_key, "") or ""
            title = FORMAT_LABELS.get(fmt_key, fmt_key)
        await answer(q)
        await q.message.reply_text(
            format_bold_except_upi(f"✏️ Edit Format: {esc(title)}\n\n<pre>{esc(cur)}</pre>\n\nSend HTML text or reset:"),
            parse_mode="HTML",
            reply_markup=back_kb("admin:menu"),
        )
    elif data.startswith("admin:pay:approve:"):
        pid = parse_int_tail(data)
        if pid is not None:
            await admin_pay_approve(q, context, pid)
    elif data.startswith("admin:pay:reject:"):
        pid = parse_int_tail(data)
        if pid is None:
            return
        payment = fetch_payment(pid)
        if not payment or payment["status"] != "pending":
            await answer(q, "Already processed", True)
            return
        await answer(q)
        clear_admin_states(context)
        context.user_data["reject_id"] = pid
        context.user_data["reject_chat_id"] = q.message.chat_id
        context.user_data["reject_msg_id"] = q.message.message_id
        context.user_data["_manual_state"] = "reject_reason"
        await send_msg(context.bot, q.message.chat_id, f"📝 Order #{pid} reject karne ki reason bhejein:", reply_markup=back_kb("admin:menu"), context=context)
    else:
        await answer(q)


async def callback(update: Update, context):
    q = update.callback_query
    if not q or not q.from_user:
        return
    data = q.data or ""
    if data == "noop":
        await answer(q)
        return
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
        pid = parse_int_tail(data)
        if pid is not None:
            await plan_view(q, context, pid)
    elif data.startswith("plan:pay:"):
        pid = parse_int_tail(data)
        if pid is not None:
            await plan_pay(q, context, pid)
    elif data.startswith("plan:verify:"):
        pid = parse_int_tail(data)
        if pid is not None:
            await verify_start(q, context, pid)
    elif data.startswith("admin:") and is_admin_id(q.from_user.id):
        await handle_admin_callback(q, context, data)


async def message_router(update: Update, context):
    if not update.message or not update.effective_user:
        return
    msg = update.message
    state = context.user_data.get("_manual_state")

    if admin_only(update) and state:
        text = (msg.text or msg.caption or "").strip()
        if text == "/cancel":
            clear_admin_states(context)
            await reply_msg(update, "🧹 Active state cleared.", context=context)
            return
        if state == "set_bot_name":
            clear_admin_states(context)
            if len(text) < 2:
                await reply_msg(update, "❌ Name too short.", context=context)
                return
            await context.bot.set_my_name(name=text[:64])
            await reply_msg(update, f"✅ Bot name updated to: {esc(text[:64])}", context=context)
            return
        if state == "set_bot_bio":
            clear_admin_states(context)
            await context.bot.set_my_short_description(short_description=text[:120])
            await reply_msg(update, "✅ Bot bio updated.", context=context)
            return
        if state == "welcome_videos" and msg.video:
            context.user_data.setdefault("wv_tmp", []).append(msg.video.file_id)
            return
        if state == "demo_add" and (msg.video or msg.photo or msg.animation or msg.document):
            fid = msg.video.file_id if msg.video else (msg.photo[-1].file_id if msg.photo else (msg.animation.file_id if msg.animation else msg.document.file_id))
            mtype = "video" if msg.video else ("photo" if msg.photo else ("animation" if msg.animation else "doc"))
            con = db()
            try:
                con.execute("INSERT INTO demo_media(media_type, file_id) VALUES(?, ?)", (mtype, fid))
            finally:
                con.close()
            context.user_data["demo_count"] = context.user_data.get("demo_count", 0) + 1
            return
        if state == "broadcast_content":
            content = {"type": "text", "text": text}
            if msg.photo:
                content = {"type": "photo", "file_id": msg.photo[-1].file_id, "text": msg.caption or ""}
            elif msg.video:
                content = {"type": "video", "file_id": msg.video.file_id, "text": msg.caption or ""}
            elif msg.animation:
                content = {"type": "animation", "file_id": msg.animation.file_id, "text": msg.caption or ""}
            elif msg.document:
                content = {"type": "document", "file_id": msg.document.file_id, "text": msg.caption or ""}
            context.user_data["bc_content"] = content
            kb = InlineKeyboardMarkup([[btn("📤 Send Now", "admin:broadcast:send", style="success")], [btn("❌ Cancel", "admin:state:clear", style="danger")]])
            await send_msg(context.bot, update.effective_chat.id, "📢 Broadcast ready. Send now?", reply_markup=kb, context=context)
            return
        if state == "edit_plan_link_only":
            pid = context.user_data.pop("edit_link_plan_id", None)
            context.user_data.pop("_manual_state", None)
            con = db()
            try:
                con.execute("UPDATE plans SET premium_link=? WHERE id=?", ("" if text.lower() == "none" else text, pid))
            finally:
                con.close()
            await reply_msg(update, "✅ Buyer delivery link updated", context=context)
            return
        if state in {"edit_plan_name", "edit_plan_msg", "edit_plan_price", "edit_plan_link"}:
            pid = context.user_data.get("edit_plan_id")
            if not pid:
                clear_admin_states(context)
                await reply_msg(update, "⚠️ Plan session expired. Open /admin again.", context=context)
                return
            if text.lower() != "skip":
                con = db()
                try:
                    if state == "edit_plan_name":
                        con.execute("UPDATE plans SET name=? WHERE id=?", (text, pid))
                    elif state == "edit_plan_msg":
                        con.execute("UPDATE plans SET plan_message=? WHERE id=?", ("" if text.lower() == "reset" else text, pid))
                    elif state == "edit_plan_price":
                        try:
                            price_val = float(text)
                            if price_val <= 0:
                                raise ValueError("non-positive")
                            con.execute("UPDATE plans SET price=? WHERE id=?", (price_val, pid))
                        except ValueError:
                            await reply_msg(update, "❌ Invalid price. Send a number > 0 or 'skip':", context=context)
                            return
                    elif state == "edit_plan_link":
                        con.execute("UPDATE plans SET premium_link=? WHERE id=?", ("" if text.lower() == "none" else text, pid))
                finally:
                    con.close()
            p = fetch_plan(pid)
            nxt = {
                "edit_plan_name": (
                    "edit_plan_msg",
                    f"2/4 Plan Details (current: {esc((p['plan_message'] if p else '') or 'default')})\nSend new details, reset, or skip:",
                ),
                "edit_plan_msg": (
                    "edit_plan_price",
                    f"3/4 Price (current: ₹{float(p['price']):g})\n" if p else "3/4 Price\nSend new Price or skip:",
                ),
                "edit_plan_price": (
                    "edit_plan_link",
                    f"4/4 Link (current: {esc((p['premium_link'] if p else '') or '-')})\nSend buyer link, none, or skip:",
                ),
            }
            if state in nxt:
                context.user_data["_manual_state"], prompt = nxt[state]
                await reply_msg(update, prompt, context=context)
            else:
                clear_admin_states(context)
                updated = fetch_plan(pid)
                summary = (
                    "✅ Plan Updated\n\n"
                    f"💎 Name: {esc(updated['name'])}\n"
                    f"📝 Details: {esc((updated['plan_message'] or '').strip() or 'default')}\n"
                    f"💰 Price: ₹{float(updated['price']):g}\n"
                    f"🔗 Link: <code>{esc(updated['premium_link'] or '-')}</code>"
                ) if updated else "✅ Plan updated."
                await send_html(context.bot, update.effective_chat.id, summary, reply_markup=back_kb("admin:plans:view"))
            return
        if state == "plan_name":
            context.user_data["new_plan_name"] = text
            context.user_data["_manual_state"] = "plan_price"
            await reply_msg(update, "💰 Send Plan Price:", context=context)
            return
        if state == "plan_price":
            try:
                price_val = float(text)
                if price_val <= 0:
                    raise ValueError("non-positive")
            except ValueError:
                clear_admin_states(context)
                await reply_msg(update, "❌ Invalid price. State cleared.", context=context)
                return
            plan_name = context.user_data.get("new_plan_name", "Plan")
            clear_admin_states(context)
            con = db()
            try:
                con.execute(
                    "INSERT INTO plans(name, price, validity_days, premium_link, plan_message, pay_message, enabled) VALUES(?, ?, ?, '', '', '', 1)",
                    (plan_name, price_val, LIFETIME_DAYS),
                )
            finally:
                con.close()
            await reply_msg(update, "✅ Plan added", context=context)
            return
        if state == "reject_reason":
            pid = context.user_data.get("reject_id")
            r_chat = context.user_data.get("reject_chat_id")
            r_mid = context.user_data.get("reject_msg_id")
            clear_admin_states(context)
            reason = text or "Payment not verified"
            payment = fetch_payment(pid) if pid else None
            if payment and payment["status"] == "pending":
                con = db()
                try:
                    con.execute("UPDATE payments SET status='rejected', rejection_reason=? WHERE id=?", (reason, pid))
                finally:
                    con.close()
                try:
                    await send_html(context.bot, payment["user_id"], f"❌ Payment Rejected\n🧾 Order: #{pid}\n📝 Reason: {esc(reason)}")
                except TelegramError:
                    pass
                if r_chat and r_mid:
                    try:
                        await context.bot.edit_message_reply_markup(
                            r_chat, r_mid, reply_markup=InlineKeyboardMarkup([[btn("❌ REJECTED", "noop", style="danger")]])
                        )
                    except TelegramError:
                        pass
                await reply_msg(update, f"✅ Order #{pid} rejected with reason.", context=context)
            return
        if state.startswith("edit_plain:"):
            key = state.split("edit_plain:", 1)[1]
            clear_admin_states(context)
            raw_plain = msg.text or ""
            if key.startswith(("plan_msg:", "pay_msg:")):
                kind, pid_s = key.split(":", 1)
                if pid_s.isdigit():
                    col = "plan_message" if kind == "plan_msg" else "pay_message"
                    con = db()
                    try:
                        con.execute(f"UPDATE plans SET {col}=? WHERE id=?", ("" if text.lower() == "reset" else raw_plain, int(pid_s)))
                    finally:
                        con.close()
            else:
                meta = PLAIN_EDIT_TARGETS.get(key)
                if meta:
                    val = PERMANENT_DEFAULTS.get(meta[1], "") if text.lower() == "reset" else raw_plain
                    set_setting(meta[1], val)
            await reply_msg(update, f"✅ Plain text saved for {key}", context=context)
            return
        if state.startswith("edit_fmt:"):
            fmt_key = state.split("edit_fmt:", 1)[1]
            clear_admin_states(context)
            new_text = "" if (text.lower() == "reset" and fmt_key.startswith(("plan_msg:", "pay_msg:"))) else (PERMANENT_DEFAULTS.get(fmt_key, "") if text.lower() == "reset" else text)
            if fmt_key.startswith(("plan_msg:", "pay_msg:")):
                kind, pid_s = fmt_key.split(":", 1)
                if pid_s.isdigit():
                    col = "plan_message" if kind == "plan_msg" else "pay_message"
                    con = db()
                    try:
                        con.execute(f"UPDATE plans SET {col}=? WHERE id=?", (new_text, int(pid_s)))
                    finally:
                        con.close()
            else:
                set_setting(fmt_key, new_text)
            await send_html(context.bot, update.effective_chat.id, f"✅ Format updated for {esc(fmt_key)}")
            return
        if state == "db_import" and msg.document:
            clear_admin_states(context)
            await import_from_zip(update, context, msg.document)
            return
        if state == "proof_forward_input":
            clear_admin_states(context)
            photo = msg.photo[-1].file_id if msg.photo else None
            ok = await send_proof_to_channel(context.bot, text or "✅ Verified", photo)
            await reply_msg(update, "✅ Sent to proof channel" if ok else "⚠️ Check proof channel", context=context)
            return
        if state.startswith("set:"):
            key = state.split(":", 1)[1]
            clear_admin_states(context)
            val = msg.photo[-1].file_id if (key == "welcome_image" and msg.photo) else text.strip()
            set_setting(key, val)
            await reply_msg(update, f"✅ Updated {key}", context=context)
            return
        clear_admin_states(context)
        return

    if context.user_data.get("verify_state") == "awaiting_proof":
        if await verify_handle_message(update, context):
            return

    register_user(update.effective_user)


def _db_health_check() -> bool:
    try:
        con = db()
        try:
            row = con.execute("SELECT 1 AS ok").fetchone()
            return bool(row and row["ok"] == 1)
        finally:
            con.close()
    except Exception as exc:
        global LAST_ERROR
        LAST_ERROR = f"db: {exc}"
        return False


def start_health_server():
    port = int(os.getenv("PORT", "10000"))

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in ("/", "/health", "/healthz"):
                ok = _db_health_check()
                payload = json.dumps({
                    "status": "ok" if ok else "degraded",
                    "uptime_sec": int(time.monotonic() - BOT_START_TS),
                    "last_error": LAST_ERROR[-200:],
                }).encode("utf-8")
                self.send_response(200 if ok else 503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format, *args):
            return

    try:
        server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        logger.info("Health server listening on 0.0.0.0:%s", port)
    except Exception as exc:
        logger.warning("Health server failed to bind %s: %s", port, exc)


def maybe_trigger_deploy_hook():
    global LAST_HOOK_TS
    if not RENDER_DEPLOY_HOOK:
        return
    now_ts = time.monotonic()
    if now_ts - LAST_HOOK_TS < 900:
        return
    LAST_HOOK_TS = now_ts
    try:
        req = urllib.request.Request(RENDER_DEPLOY_HOOK, data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            logger.info("Render deploy hook triggered: HTTP %s", resp.status)
    except Exception as exc:
        logger.warning("Render deploy hook failed: %s", exc)


async def error_handler(update: object, context):
    global LAST_ERROR
    err = context.error
    LAST_ERROR = f"{type(err).__name__}: {err}" if err else "unknown"
    if isinstance(err, RetryAfter):
        logger.warning("Telegram RetryAfter: %s", err)
        return
    logger.exception("Unhandled bot error: %s", err)


async def post_init(app: Application):
    init_db()
    log_event("Bot started")
    me = await app.bot.get_me()
    logger.info("Bot started as @%s (%s)", me.username, me.id)


def build_app() -> Application:
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("cancel", cancel_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("admins", admins_cmd))
    app.add_handler(CommandHandler("done", done_cmd))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, message_router))
    app.add_error_handler(error_handler)
    return app


def run_supervisor():
    global LAST_ERROR, LAST_HEALTH_OK
    init_db()
    try:
        from web import start_web_server
        threading.Thread(target=start_web_server, daemon=True).start()
    except ImportError:
        start_health_server()

    stop_event = threading.Event()

    def _on_signal(signum, _frame):
        logger.info("Received signal %s, shutting down supervisor", signum)
        stop_event.set()
        sys.exit(0)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _on_signal)
        except ValueError:
            pass

    backoff = 3
    consecutive_crashes = 0
    while not stop_event.is_set():
        attempt_start = time.monotonic()
        try:
            if not BOT_TOKEN:
                LAST_ERROR = "BOT_TOKEN missing"
                logger.error("BOT_TOKEN is empty; sleeping before retry")
                time.sleep(30)
                continue
            init_db()
            application = build_app()
            application.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
            LAST_HEALTH_OK = time.monotonic()
            backoff = 3
            consecutive_crashes = 0
        except Exception as exc:
            consecutive_crashes += 1
            LAST_ERROR = f"{type(exc).__name__}: {exc}"
            logger.exception("Polling crashed (#%s), restarting in %ss: %s", consecutive_crashes, backoff, exc)
            if consecutive_crashes >= 5:
                maybe_trigger_deploy_hook()

        if time.monotonic() - attempt_start > 120:
            backoff = 3
            consecutive_crashes = 0
        time.sleep(backoff)
        backoff = min(backoff * 2, 60)


if __name__ == "__main__":
    run_supervisor()
