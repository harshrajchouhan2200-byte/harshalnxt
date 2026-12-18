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
    InputMediaVideo,
    Update,
)
from telegram.error import TelegramError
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
LIFETIME_DAYS = 36500
DEFAULT_PURGE_DELAY_SEC = 60
QR_PURGE_DELAY_SEC = 600
DEFAULT_UPI_ID = "harshal-bhaichouhan@fam"

WELCOME_TEXT_DEFAULT = (
    "🔥 <b>Welcome to Store</b> 🔥\n"
    "━━━━━━━━━━━━━━━\n"
    "Select a pack below to view details and pay.\n"
    "⬇️ <b>Choose a plan below:</b>"
)
DEFAULT_PLAN_MSG = (
    "✨ <b>{plan_name}</b> ✨\n"
    "━━━━━━━━━━━━━━━\n"
    "💰 <b>Price: ₹{price}</b>\n"
    "━━━━━━━━━━━━━━━\n"
    "⬇️ <b>Tap below to pay &amp; get instant access!</b>"
)
DEFAULT_PAY_MSG = (
    "💳 <b>Scan &amp; Pay Securely ✨</b>\n"
    "━━━━━━━━━━━━━━━\n"
    "💰 <b>Amount: ₹{price}</b>\n"
    "💳 <b>UPI:</b> <code>{upi}</code>\n"
    "━━━━━━━━━━━━━━━\n"
    "📱 <b>Scan this QR with any UPI app</b>\n"
    "✔️ <b>Amount ₹{price} fills automatically</b>\n"
    "📱 <b>After paying, tap Verify Payment &amp; send screenshot or UTR</b>"
)
DEFAULT_PROOF_TEMPLATE = (
    "✅ Payment verified · Sale #{payment_id}\n"
    "📦 Pack: {plan_name}\n"
    "💰 ₹{amount} · ⏳ {validity_label}\n"
    "🧾 UTR: {masked_utr}\n"
    "🤖 Bot: {bot_mention}"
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

PERMANENT_DEFAULTS = {
    "welcome_text": WELCOME_TEXT_DEFAULT,
    "welcome_image": "",
    "welcome_videos": "[]",
    "extra_admins": "",
    "upi_id": DEFAULT_UPI_ID,
    "support_id": "",
    "support_msg": "🆘 Need Help?\nTap below to contact support.",
    "howtobuy_msg": "📖 How to Buy\n1. Pick a pack\n2. Pay via UPI\n3. Send screenshot OR UTR\n4. Get access after approval",
    "proof_msg": "🎯 Proof of Delivery\nJoin our channel for verified updates.",
    "proof_template": DEFAULT_PROOF_TEMPLATE,
    "default_plan_msg": DEFAULT_PLAN_MSG,
    "default_pay_msg": DEFAULT_PAY_MSG,
    "proof_channel": "",
    "premium_channel": "",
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


def db():
    con = sqlite3.connect(DB_FILE, timeout=60, check_same_thread=False, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=60000")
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
            if not row or row["value"] is None or str(row["value"]).strip() == "":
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
            CREATE INDEX IF NOT EXISTS idx_payments_user ON payments(user_id);
            CREATE INDEX IF NOT EXISTS idx_payments_status ON payments(status);
            CREATE INDEX IF NOT EXISTS idx_users_status ON users(status);
            """
        )
        for key, val in PERMANENT_DEFAULTS.items():
            con.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (key, val))

        if con.execute("SELECT COUNT(*) AS c FROM plans").fetchone()["c"] == 0:
            seed_plans = [
                ("Pack A — ₹49", 49.0, LIFETIME_DAYS, "", "", "", 1),
                ("Pack B — ₹199", 199.0, LIFETIME_DAYS, "", "", "", 1),
                ("Pack C — ₹35", 35.0, LIFETIME_DAYS, "", "", "", 1),
                ("Pack D — ₹79", 79.0, LIFETIME_DAYS, "", "", "", 1),
                ("Pack E — ₹59", 59.0, LIFETIME_DAYS, "", "", "", 1),
                ("Pack F — ₹99", 99.0, LIFETIME_DAYS, "", "", "", 1),
                ("Demo", 0.0, LIFETIME_DAYS, "", "", "", 1),
            ]
            for row in seed_plans:
                con.execute(
                    "INSERT INTO plans(name, price, validity_days, premium_link, plan_message, pay_message, enabled) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?)",
                    row,
                )
    finally:
        con.close()


def current_admin_ids() -> set[int]:
    ids = set(ADMIN_IDS)
    extra = get_setting("extra_admins", "") or ""
    for item in extra.split(","):
        if item.strip().isdigit():
            ids.add(int(item.strip()))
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


def check_rate_limit(uid: int) -> bool:
    now_ts = time.monotonic()
    prev = _USER_LAST_ACTION.get(uid, 0.0)
    if now_ts - prev < 1.0:
        return False
    _USER_LAST_ACTION[uid] = now_ts
    return True


def btn(text: str, callback_data=None, url=None, style=None):
    kwargs = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if style in {"primary", "success", "danger"}:
        try:
            return InlineKeyboardButton(**kwargs, style=style)
        except TypeError:
            pass
    return InlineKeyboardButton(**kwargs)


def back_kb(target: str = "admin:menu"):
    return InlineKeyboardMarkup([[btn("🔙 Back", target, style="primary")]])


def with_admin_edit_btn(kb: InlineKeyboardMarkup | None, fmt_key: str, user_id: int | None) -> InlineKeyboardMarkup | None:
    if not is_admin_id(user_id):
        return kb
    rows = [list(r) for r in kb.inline_keyboard] if kb else []
    rows.append([btn("✏️ Edit Format (Admin)", f"admin:fmt:{fmt_key}", style="danger")])
    return InlineKeyboardMarkup(rows)


def start_menu_keyboard(plans):
    top_style = get_style("start_plan_style", "primary")
    bot_style = get_style("start_bottom_style", "success")
    rows = [[btn(f"💎 {p['name']}", f"plan:view:{p['id']}", style=top_style)] for p in plans]
    rows.append([
        btn("📖 How to Buy", "menu:howtobuy", style=bot_style),
        btn("🆘 Support", "menu:support", style=bot_style),
    ])
    rows.append([btn("🎯 Proof of Delivery", "menu:proof", style=bot_style)])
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
        [btn("🎬 Demo Media", "admin:demo", style="danger"), btn("🛡 Content Protection", "admin:protect", style="primary")],
        [btn("📤 Export DB+Media", "admin:db:export", style="success"), btn("📥 Import DB+Media", "admin:db:import", style="danger")],
        [btn("💾 Backup SQLite", "admin:db:backup", style="primary")],
    ])


def post_approval_plans_keyboard(plans, join_url: str = ""):
    rows = []
    if join_url:
        rows.append([btn("🔓 Join Pack Channel", url=join_url, style="success")])
    for p in plans:
        rows.append([btn(f"🛒 Buy {p['name']}", f"plan:view:{p['id']}", style="primary")])
    return InlineKeyboardMarkup(rows)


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


def track_msg(context, sent_msg, is_start: bool = False):
    if not sent_msg or not context:
        return
    tracked = context.user_data.setdefault("tracked_msg_ids", [])
    mid = int(sent_msg.message_id)
    if mid not in tracked:
        tracked.append(mid)
    if is_start:
        context.user_data["start_msg_id"] = mid


async def purge_previous_chat(bot, chat_id: int, context, keep_start_only: bool = False):
    if not context:
        return
    tracked = context.user_data.get("tracked_msg_ids") or []
    start_id = context.user_data.get("start_msg_id")
    remaining, to_delete = [], []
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
    key = (chat_id, kind)
    old = _PURGE_TASKS.get(key)
    if old and not old.done():
        old.cancel()
    if delay <= 0 or not msg_ids:
        return
    start_id = context.user_data.get("start_msg_id") if context else None
    targets = [int(m) for m in msg_ids if start_id is None or int(m) != int(start_id)]
    if not targets:
        return

    async def _worker():
        try:
            await asyncio.sleep(delay)
            tracked = context.user_data.get("tracked_msg_ids") or []
            context.user_data["tracked_msg_ids"] = [m for m in tracked if m not in set(targets)]
            await asyncio.gather(*(bot.delete_message(chat_id, mid) for mid in targets), return_exceptions=True)
        except asyncio.CancelledError:
            pass
        except TelegramError as exc:
            logger.warning("purge error: %s", exc)

    _PURGE_TASKS[key] = asyncio.create_task(_worker())


async def send_html(bot, chat_id, text, reply_markup=None, context=None, is_start: bool = False):
    sent = await bot.send_message(
        chat_id,
        text,
        parse_mode="HTML",
        reply_markup=reply_markup,
        protect_content=is_protected(),
        disable_web_page_preview=True,
    )
    if context is not None:
        track_msg(context, sent, is_start=is_start)
    return sent


async def send_start_screen(bot, chat_id: int, context):
    await purge_previous_chat(bot, chat_id, context, keep_start_only=False)
    plans = fetch_enabled_plans()
    text = get_setting("welcome_text", WELCOME_TEXT_DEFAULT) or WELCOME_TEXT_DEFAULT
    protect = is_protected()
    current_ids: list[int] = []

    welcome_image = (get_setting("welcome_image", "") or "").strip()
    if welcome_image:
        try:
            img_msg = await bot.send_photo(chat_id, welcome_image, protect_content=protect, has_spoiler=True)
            track_msg(context, img_msg)
            current_ids.append(img_msg.message_id)
        except TelegramError:
            pass

    welcome_videos_raw = get_setting("welcome_videos", "[]") or "[]"
    try:
        vids = [v for v in json.loads(welcome_videos_raw) if v][:10]
    except Exception:
        vids = []
    if vids:
        try:
            vid_msgs = await bot.send_media_group(chat_id, media=[InputMediaVideo(v, has_spoiler=True) for v in vids], protect_content=protect)
            for m in vid_msgs:
                track_msg(context, m)
                current_ids.append(m.message_id)
        except TelegramError:
            pass

    kb = with_admin_edit_btn(start_menu_keyboard(plans), "welcome_text", chat_id)
    main_msg = await send_html(bot, chat_id, text, reply_markup=kb, context=context, is_start=True)
    if main_msg:
        current_ids.append(main_msg.message_id)
    extra_ids = [mid for mid in current_ids if main_msg is None or mid != main_msg.message_id]
    schedule_purge(bot, chat_id, context, extra_ids, kind="normal")
    return main_msg


async def send_proof_to_channel(bot, proof_text: str, photo_file_id: str | None = None):
    proof = (get_setting("proof_channel", "") or "").strip()
    if not proof:
        return False
    target = proof
    if proof.startswith(("https://t.me/", "t.me/")):
        slug = proof.rstrip("/").split("/")[-1]
        target = slug if slug.startswith("+") else "@" + slug
    try:
        if photo_file_id:
            await bot.send_photo(target, photo_file_id, caption=proof_text, parse_mode="HTML")
        else:
            await bot.send_message(target, proof_text, parse_mode="HTML", disable_web_page_preview=True)
        return True
    except TelegramError as exc:
        logger.warning("proof channel send failed: %s", exc)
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
        mention = user_mention_html(user.id, user.username or "", user.first_name or "")
        for admin_id in current_admin_ids():
            try:
                await send_html(context.bot, admin_id, f"🆕 <b>NEW USER JOINED</b>\n👤 {mention}\n🆔 <code>{user.id}</code>")
            except TelegramError:
                pass
    if is_user_blocked(user.id):
        await send_html(context.bot, update.effective_chat.id, "⛔ You are permanently banned.", context=context)
        return
    await send_start_screen(context.bot, update.effective_chat.id, context)


async def help_cmd(update: Update, context):
    if not update.message:
        return
    txt = "/start — Main menu\n/help — Commands"
    if admin_only(update):
        txt += "\n/admin — Admin panel\n/admins — Admins list\n/done — Finish upload"
    sent = await send_html(context.bot, update.effective_chat.id, esc(txt), context=context)
    if sent:
        schedule_purge(context.bot, update.effective_chat.id, context, [sent.message_id], kind="normal")


async def admins_cmd(update: Update, context):
    if not update.message or not admin_only(update):
        return
    lines = ["👑 <b>Bot Admins</b>"] + [f"🆔 <code>{uid}</code>" for uid in sorted(current_admin_ids())]
    await send_html(context.bot, update.effective_chat.id, "\n".join(lines), reply_markup=back_kb("admin:menu"), context=context)


async def done_cmd(update: Update, context):
    if not update.message or not admin_only(update):
        return
    state = context.user_data.pop("_manual_state", None)
    if state == "welcome_videos":
        vids = context.user_data.pop("wv_tmp", [])
        set_setting("welcome_videos", json.dumps(vids))
        await send_html(context.bot, update.effective_chat.id, f"✅ Saved {len(vids)} welcome videos")
    elif state == "demo_add":
        cnt = context.user_data.pop("demo_count", 0)
        await send_html(context.bot, update.effective_chat.id, f"✅ Added {cnt} demo items")


async def admin_cmd(update: Update, context):
    if not update.message or not update.effective_user:
        return
    uid = update.effective_user.id
    if not is_admin_id(uid):
        await update.message.reply_text(f"⛔ Access denied. Your ID: {uid}")
        return
    await purge_previous_chat(context.bot, update.effective_chat.id, context, keep_start_only=False)
    await send_html(context.bot, update.effective_chat.id, "👑 <b>Admin Panel</b>", reply_markup=admin_main_keyboard(), context=context)


async def menu_membership(q, context):
    await q.answer()
    uid = q.from_user.id
    con = db()
    try:
        user = con.execute("SELECT premium_until FROM users WHERE id=?", (uid,)).fetchone()
        last_pay = con.execute("SELECT * FROM payments WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
    finally:
        con.close()
    active = False
    if user and user["premium_until"]:
        try:
            active = datetime.fromisoformat(user["premium_until"]) > datetime.now(timezone.utc)
        except Exception:
            pass
    rows = []
    if last_pay and last_pay["status"] == "pending":
        rows.append([btn("✅ I have paid", f"plan:verify:{last_pay['plan_id']}", style="success")])
    rows.append([btn("💎 View plans", "menu:home", style="primary")])
    rows.append([btn("❌ Cancel", "menu:home", style="danger")])
    sent = await send_html(
        context.bot,
        q.message.chat_id,
        f"🎟 <b>My Membership</b>\nStatus: <b>{'👑 Active' if active else '🆓 Free'}</b>",
        reply_markup=InlineKeyboardMarkup(rows),
        context=context,
    )
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="normal")


async def plan_view(q, context, pid: int):
    await q.answer()
    plan = fetch_plan(pid)
    if not plan or not plan["enabled"]:
        return
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    price = int(round(float(plan["price"])))
    tpl = get_setting("default_plan_msg", DEFAULT_PLAN_MSG) or DEFAULT_PLAN_MSG
    msg = (plan["plan_message"] or tpl).replace("{plan_name}", esc(plan["name"])).replace("{price}", str(price))
    kb = InlineKeyboardMarkup([
        [btn("💳 Pay Now", f"plan:pay:{pid}", style="danger")],
        [btn("🔙 Back", "menu:home", style="primary")],
    ])
    kb = with_admin_edit_btn(kb, f"plan_msg:{pid}", q.from_user.id)
    sent = await send_html(context.bot, q.message.chat_id, msg, reply_markup=kb, context=context)
    if sent:
        schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="qr")


async def plan_pay(q, context, pid: int):
    await q.answer()
    plan = fetch_plan(pid)
    if not plan or not plan["enabled"]:
        return
    upi = (get_setting("upi_id", DEFAULT_UPI_ID) or DEFAULT_UPI_ID).strip()
    await purge_previous_chat(context.bot, q.message.chat_id, context, keep_start_only=False)
    price = float(plan["price"])
    price_int = int(round(price))
    uri = "upi://pay?" + urllib.parse.urlencode({"pa": upi, "pn": "Store", "am": f"{price:g}", "cu": "INR"})
    qr_buf = io.BytesIO()
    qrcode.make(uri).save(qr_buf, format="PNG")
    qr_buf.seek(0)
    tpl = get_setting("default_pay_msg", DEFAULT_PAY_MSG) or DEFAULT_PAY_MSG
    caption = (plan["pay_message"] or tpl).replace("{price}", str(price_int)).replace("{upi}", esc(upi))
    kb = InlineKeyboardMarkup([
        [btn("✅ Verify Payment", f"plan:verify:{pid}", style="success")],
        [btn("🔙 Back", "menu:home", style="primary")],
    ])
    kb = with_admin_edit_btn(kb, f"pay_msg:{pid}", q.from_user.id)
    sent_qr = await context.bot.send_photo(
        q.message.chat_id, qr_buf, caption=caption, parse_mode="HTML", reply_markup=kb, protect_content=is_protected()
    )
    track_msg(context, sent_qr)
    schedule_purge(context.bot, q.message.chat_id, context, [sent_qr.message_id], kind="qr")


async def verify_start(q, context, pid: int):
    await q.answer()
    context.user_data["verify_plan_id"] = pid
    context.user_data["verify_state"] = "awaiting_proof"
    sent = await send_html(
        context.bot,
        q.message.chat_id,
        "📱 Payment <b>screenshot</b> OR <b>UTR</b> bhejein (dono mein se koi ek kaafi hai).",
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
        await send_html(context.bot, msg.chat_id, "❌ Screenshot bhejein ya valid UTR bhejein.", context=context)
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
    mention = user_mention_html(user.id, user.username or "", user.first_name or "")
    caption = (
        "💳 <b>NEW PAYMENT REQUEST</b>\n"
        f"💎 Pack: <b>{esc(plan['name'])}</b>\n"
        f"👤 User: {mention}\n"
        f"🆔 ID: <code>{user.id}</code>\n"
        f"💰 ₹{float(plan['price']):g} · 🧾 <code>{esc(utr or 'Screenshot only')}</code>\n"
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
            logger.warning("admin notify failed: %s", exc)
    sent = await send_html(context.bot, msg.chat_id, "✅ Submitted for admin approval.", context=context)
    if sent:
        schedule_purge(context.bot, msg.chat_id, context, [sent.message_id], kind="normal")
    return True


async def admin_pay_approve(q, context, pid: int):
    await q.answer()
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
    slip = (
        "🎉 <b>Payment Approved!</b>\n"
        f"📦 Pack: <b>{esc(payment['plan_name'])}</b>\n"
        f"💰 Amount: ₹{float(payment['amount'] or 0):g}\n"
        f"🧾 Order: #{pid}"
    )
    kb = post_approval_plans_keyboard(fetch_enabled_plans(), join_url=link)
    try:
        await send_html(context.bot, uid, slip, reply_markup=kb)
    except TelegramError:
        pass
    tpl = get_setting("proof_template", DEFAULT_PROOF_TEMPLATE) or DEFAULT_PROOF_TEMPLATE
    proof_txt = tpl.format(
        payment_id=pid,
        plan_name=esc(payment["plan_name"]),
        amount=f"{float(payment['amount'] or 0):g}",
        validity_label="Lifetime",
        masked_user=mask_value(str(uid)),
        masked_utr=mask_value(payment["utr"] or ""),
        order_code=f"ORD{pid}",
        date_str=datetime.now(timezone.utc).strftime("%d %b %Y"),
        bot_mention=f"@{context.bot.username}" if context.bot.username else "Bot",
    )
    await send_proof_to_channel(context.bot, esc(proof_txt), payment["screenshot_file_id"] or None)
    await q.answer("Approved ✅", show_alert=True)


async def backup_sqlite(q, context):
    await q.answer("Backing up...")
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
    await q.answer("Preparing...")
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

        manifest, ok_count, fail_count, seen = [], 0, 0, set()
        ext_map = {"photo": ".jpg", "video": ".mp4", "animation": ".mp4", "doc": ".bin"}
        for kind, ref, fid, mtype in refs:
            if not fid or fid in seen:
                continue
            seen.add(fid)
            fname = f"{kind}_{str(ref).replace(':', '_')}{ext_map.get(mtype, '.bin')}"
            out_path = os.path.join(media_dir, fname)
            try:
                tg_file = await context.bot.get_file(fid)
                await tg_file.download_to_drive(out_path)
                manifest.append({"file_id": fid, "kind": kind, "ref": ref, "path": os.path.join("media", fname), "type": mtype})
                ok_count += 1
            except Exception:
                fail_count += 1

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
                caption=f"📤 Export Complete\n✅ Media: {ok_count}\n❌ Failed: {fail_count}\n📦 Size: {size_kb} KB",
            )
        os.remove(zip_path)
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
                await send_html(context.bot, update.effective_chat.id, "❌ No SQLite file in ZIP")
                return
            shutil.copy2(candidates[0], DB_FILE)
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
                        con.execute("UPDATE plans SET plan_message=?, pay_message=? WHERE id=?", (p.get("plan_message", ""), p.get("pay_message", ""), p.get("id")))
                finally:
                    con.close()
        else:
            shutil.copy2(local, DB_FILE)
            init_db()
        await send_html(context.bot, update.effective_chat.id, "✅ Import complete")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def admin_users_page(q, offset: int):
    await q.answer()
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
    await q.edit_message_text(f"👥 All Users ({offset + 1}-{min(offset + 8, total)} / {total})", reply_markup=InlineKeyboardMarkup(kb_rows))


async def handle_admin_callback(q, context, data: str):
    if data == "admin:menu":
        await q.answer()
        await q.edit_message_text("👑 Admin Panel", reply_markup=admin_main_keyboard())
    elif data == "admin:dashboard":
        await q.answer()
        con = db()
        try:
            users = con.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
            banned = con.execute("SELECT COUNT(*) AS c FROM users WHERE status='blocked'").fetchone()["c"]
            rev = con.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM payments WHERE status='approved'").fetchone()["s"]
        finally:
            con.close()
        txt = (
            f"📊 DASHBOARD\nUsers: {users} (🚫 Banned: {banned})\nRevenue: ₹{float(rev):.2f}\n"
            f"UPI: {get_setting('upi_id')}\nPurge: {get_purge_delay('normal')}s / QR: {get_purge_delay('qr')}s\n"
            f"Proof Channel: {get_setting('proof_channel') or 'Not set'}"
        )
        await q.edit_message_text(txt, reply_markup=back_kb("admin:menu"))
    elif data.startswith("admin:users:"):
        await admin_users_page(q, int(data.rsplit(":", 1)[1]))
    elif data.startswith("admin:user:"):
        _, _, action, uid_s, off_s = data.split(":")
        set_user_ban(int(uid_s), action == "ban")
        await admin_users_page(q, int(off_s))
    elif data == "admin:plans":
        await q.answer()
        plans = fetch_all_plans()
        rows = [[btn(f"{p['name']} — Link", f"admin:plan:link:{p['id']}", style="primary")] for p in plans]
        rows.append([btn("🔙 Back", "admin:menu", style="primary")])
        await q.edit_message_text("💎 Plans & Delivery Links", reply_markup=InlineKeyboardMarkup(rows))
    elif data.startswith("admin:plan:link:"):
        await q.answer()
        pid = int(data.rsplit(":", 1)[1])
        p = fetch_plan(pid)
        context.user_data["edit_link_plan_id"] = pid
        context.user_data["_manual_state"] = "edit_plan_link_only"
        await q.edit_message_text(f"🔗 Pack: {p['name']}\nCurrent: {p['premium_link'] or '-'}\nSend new link:", reply_markup=back_kb("admin:plans"))
    elif data.startswith("admin:set:"):
        await q.answer()
        key = data.split(":", 2)[2]
        context.user_data["_manual_state"] = f"set:{key}"
        await q.edit_message_text(f"📝 Send new value for {key}:", reply_markup=back_kb("admin:menu"))
    elif data == "admin:colors":
        await q.answer()
        kb = InlineKeyboardMarkup([
            [btn("Plan Blue", "admin:color:plan:primary", style="primary"), btn("Plan Green", "admin:color:plan:success", style="success"), btn("Plan Red", "admin:color:plan:danger", style="danger")],
            [btn("Bot Green", "admin:color:bot:success", style="success"), btn("Bot Blue", "admin:color:bot:primary", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        await q.edit_message_text("🎨 Button Colours", reply_markup=kb)
    elif data.startswith("admin:color:"):
        _, _, grp, col = data.split(":")
        set_setting("start_plan_style" if grp == "plan" else "start_bottom_style", col)
        await q.answer("Updated", show_alert=True)
    elif data == "admin:settings":
        await q.answer()
        kb = InlineKeyboardMarkup([
            [btn("Set Proof Channel", "admin:set:proof_channel", style="primary"), btn("Set Premium Channel", "admin:set:premium_channel", style="primary")],
            [btn("Set Support ID", "admin:set:support_id", style="primary"), btn("Add Extra Admins", "admin:set:extra_admins", style="primary")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        await q.edit_message_text("⚙️ Bot Settings", reply_markup=kb)
    elif data == "admin:welcome":
        await q.answer()
        kb = InlineKeyboardMarkup([
            [btn("Set Welcome Image", "admin:set:welcome_image", style="primary")],
            [btn("Upload Welcome Videos (/done)", "admin:wv:start", style="success")],
            [btn("🔙 Back", "admin:menu", style="primary")],
        ])
        await q.edit_message_text("🖼️ Welcome Media", reply_markup=kb)
    elif data == "admin:wv:start":
        await q.answer()
        context.user_data["wv_tmp"] = []
        context.user_data["_manual_state"] = "welcome_videos"
        await q.edit_message_text("Send videos one by one, then /done", reply_markup=back_kb("admin:welcome"))
    elif data == "admin:demo":
        await q.answer()
        context.user_data["demo_count"] = 0
        context.user_data["_manual_state"] = "demo_add"
        await q.edit_message_text("Send demo media one by one, then /done", reply_markup=back_kb("admin:menu"))
    elif data == "admin:broadcast":
        await q.answer()
        context.user_data["_manual_state"] = "broadcast_text"
        await q.edit_message_text("📢 Send broadcast text:", reply_markup=back_kb("admin:menu"))
    elif data == "admin:proof:send":
        await q.answer()
        context.user_data["_manual_state"] = "proof_forward_input"
        await q.edit_message_text("📤 Send proof text or photo:", reply_markup=back_kb("admin:menu"))
    elif data == "admin:protect":
        await q.answer()
        set_setting("protect_content", "0" if is_protected() else "1")
        await q.edit_message_text(f"🛡 Content Protection: {'ON' if is_protected() else 'OFF'}", reply_markup=back_kb("admin:menu"))
    elif data == "admin:db:export":
        await export_database(q, context)
    elif data == "admin:db:import":
        await q.answer()
        context.user_data["_manual_state"] = "db_import"
        await q.edit_message_text("📥 Send ZIP or SQLite file:", reply_markup=back_kb("admin:menu"))
    elif data == "admin:db:backup":
        await backup_sqlite(q, context)
    elif data.startswith("admin:fmt:"):
        fmt_key = data.split("admin:fmt:", 1)[1]
        context.user_data["_manual_state"] = f"edit_fmt:{fmt_key}"
        if fmt_key.startswith(("plan_msg:", "pay_msg:")):
            kind, pid_s = fmt_key.split(":", 1)
            p = fetch_plan(int(pid_s))
            col = "plan_message" if kind == "plan_msg" else "pay_message"
            cur = (p[col] if p and p[col] else "") or get_setting("default_plan_msg" if kind == "plan_msg" else "default_pay_msg", "")
            title = f"{p['name'] if p else 'Plan'} ({kind})"
        else:
            cur = get_setting(fmt_key, "") or ""
            title = FORMAT_LABELS.get(fmt_key, fmt_key)
        await q.answer()
        await q.message.reply_text(
            f"✏️ <b>Edit Format: {esc(title)}</b>\n\n<pre>{esc(cur)}</pre>\n\nSend HTML text or <code>reset</code>:",
            parse_mode="HTML",
            reply_markup=back_kb("admin:menu"),
        )
    elif data.startswith("admin:pay:approve:"):
        await admin_pay_approve(q, context, int(data.rsplit(":", 1)[1]))
    elif data.startswith("admin:pay:reject:"):
        pid = int(data.rsplit(":", 1)[1])
        con = db()
        try:
            con.execute("UPDATE payments SET status='rejected' WHERE id=?", (pid,))
        finally:
            con.close()
        await q.answer("Rejected", show_alert=True)
    else:
        await q.answer()


async def callback(update: Update, context):
    q = update.callback_query
    if not q or not q.from_user:
        return
    data = q.data or ""
    if not data.startswith("admin:") and is_user_blocked(q.from_user.id):
        await q.answer("⛔ Permanently banned", show_alert=True)
        return
    if data == "menu:home":
        await q.answer()
        await send_start_screen(context.bot, q.message.chat_id, context)
    elif data == "menu:membership":
        await menu_membership(q, context)
    elif data in {"menu:howtobuy", "menu:support", "menu:proof"}:
        await q.answer()
        key_map = {"menu:howtobuy": "howtobuy_msg", "menu:support": "support_msg", "menu:proof": "proof_msg"}
        kb = with_admin_edit_btn(back_kb("menu:home"), key_map[data], q.from_user.id)
        sent = await send_html(context.bot, q.message.chat_id, esc(get_setting(key_map[data], "")), reply_markup=kb, context=context)
        if sent:
            schedule_purge(context.bot, q.message.chat_id, context, [sent.message_id], kind="normal")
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
    state = context.user_data.get("_manual_state") or ""
    if admin_only(update) and state:
        if state == "welcome_videos" and msg.video:
            context.user_data.setdefault("wv_tmp", []).append(msg.video.file_id)
            return
        if state == "demo_add" and (msg.video or msg.photo or msg.document):
            fid = msg.video.file_id if msg.video else (msg.photo[-1].file_id if msg.photo else msg.document.file_id)
            mtype = "video" if msg.video else ("photo" if msg.photo else "doc")
            con = db()
            try:
                con.execute("INSERT INTO demo_media(media_type, file_id) VALUES(?, ?)", (mtype, fid))
            finally:
                con.close()
            context.user_data["demo_count"] = context.user_data.get("demo_count", 0) + 1
            return

        context.user_data.pop("_manual_state", None)
        text = (msg.text or msg.caption or "").strip()
        if state == "edit_plan_link_only":
            pid = context.user_data.pop("edit_link_plan_id", None)
            con = db()
            try:
                con.execute("UPDATE plans SET premium_link=? WHERE id=?", (text, pid))
            finally:
                con.close()
            await send_html(context.bot, update.effective_chat.id, "✅ Pack link updated")
        elif state.startswith("set:"):
            key = state.split(":", 1)[1]
            val = msg.photo[-1].file_id if (key == "welcome_image" and msg.photo) else text
            set_setting(key, val)
            await send_html(context.bot, update.effective_chat.id, f"✅ Updated <b>{esc(key)}</b>")
        elif state.startswith("edit_fmt:"):
            fmt_key = state.split("edit_fmt:", 1)[1]
            new_text = "" if (text.lower() == "reset" and fmt_key.startswith(("plan_msg:", "pay_msg:"))) else (PERMANENT_DEFAULTS.get(fmt_key, "") if text.lower() == "reset" else text)
            if fmt_key.startswith(("plan_msg:", "pay_msg:")):
                kind, pid_s = fmt_key.split(":", 1)
                col = "plan_message" if kind == "plan_msg" else "pay_message"
                con = db()
                try:
                    con.execute(f"UPDATE plans SET {col}=? WHERE id=?", (new_text, int(pid_s)))
                finally:
                    con.close()
            else:
                set_setting(fmt_key, new_text)
            await send_html(context.bot, update.effective_chat.id, f"✅ Format updated for <b>{esc(fmt_key)}</b>")
        elif state == "db_import" and msg.document:
            await import_from_zip(update, context, msg.document)
        elif state == "proof_forward_input":
            photo = msg.photo[-1].file_id if msg.photo else None
            ok = await send_proof_to_channel(context.bot, esc(text or "✅ Verified"), photo)
            await send_html(context.bot, update.effective_chat.id, "✅ Sent to proof channel" if ok else "⚠️ Set proof channel first")
        elif state == "broadcast_text" and text:
            con = db()
            try:
                uids = [r["id"] for r in con.execute("SELECT id FROM users WHERE status!='blocked'").fetchall()]
            finally:
                con.close()
            ok_c = fail_c = 0
            for uid in uids:
                try:
                    await send_html(context.bot, uid, esc(text))
                    ok_c += 1
                except TelegramError:
                    fail_c += 1
            await send_html(context.bot, update.effective_chat.id, f"📢 Sent: {ok_c} · Failed: {fail_c}")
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
    try:
        from web import start_web_server
        threading.Thread(target=start_web_server, daemon=True).start()
    except ImportError:
        pass
    build_app().run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
