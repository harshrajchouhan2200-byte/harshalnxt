import asyncio
import sqlite3
import zipfile
import tempfile
import shutil
import json
import html
import os
import io
import urllib.parse
import logging
from datetime import datetime, timezone, timedelta

import qrcode
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity,
    InputMediaVideo,
)
from telegram.error import TelegramError, RetryAfter
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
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
DEFAULT_WELCOME = "💎 WELCOME TO PREMIUM 💎\n\n👇 Choose a plan below"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def _load_emoji_map_from_file(path):
    m = {}
    if not os.path.exists(path):
        logger.warning(f"Emoji file not found: {path}")
        return m
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                if line.startswith("=") or line.startswith("PACK:") or line.startswith("TITLE:") or line.startswith("COUNT:"):
                    continue
                if ". " in line[:6]:
                    parts = line.split(".", 1)
                    if len(parts) == 2 and parts[0].strip().isdigit():
                        line = parts[1].strip()
                bits = line.rsplit(None, 1)
                if len(bits) != 2:
                    continue
                emoji_part, id_part = bits[0].strip(), bits[1].strip()
                if not id_part.isdigit() or not emoji_part:
                    continue
                if emoji_part not in m:
                    m[emoji_part] = id_part
    except Exception as e:
        logger.exception(f"Failed to load emoji file: {e}")
    return m


PREMIUM_EMOJI_IDS = _load_emoji_map_from_file(EMOJI_FILE)
_EMOJI_SORTED = sorted(PREMIUM_EMOJI_IDS.keys(), key=len, reverse=True)
logger.info(f"Loaded {len(PREMIUM_EMOJI_IDS)} premium emojis from {EMOJI_FILE}")


def build_entities(text):
    if not text:
        return "", []

    import re
    pattern = re.compile(r'<(code|s|b)>(.*?)</\1>', re.DOTALL)

    out = []
    entities_data = []
    last_end = 0
    clean_len = 0

    for match in pattern.finditer(text):
        normal_text = text[last_end:match.start()]
        out.append(normal_text)
        clean_len += len(normal_text)

        tag_type = match.group(1)
        inner_text = match.group(2)
        start_clean = clean_len
        out.append(inner_text)
        clean_len += len(inner_text)

        entities_data.append((tag_type, start_clean, start_clean + len(inner_text)))
        last_end = match.end()

    out.append(text[last_end:])
    clean = "".join(out)

    u16 = []
    total = 0
    for ch in clean:
        u16.append(total)
        total += 2 if ord(ch) > 0xFFFF else 1
    u16.append(total)

    entities = []
    if clean:
        entities.append(MessageEntity(type=MessageEntity.BOLD, offset=0, length=u16[-1]))

    for tag_type, s, e in entities_data:
        if s < len(u16) and e < len(u16):
            length = u16[e] - u16[s]
            if tag_type == "code":
                entities.append(MessageEntity(type=MessageEntity.CODE, offset=u16[s], length=length))
            elif tag_type == "s":
                entities.append(MessageEntity(type=MessageEntity.STRIKETHROUGH, offset=u16[s], length=length))
            elif tag_type == "b":
                entities.append(MessageEntity(type=MessageEntity.BOLD, offset=u16[s], length=length))

    if ENABLE_PREMIUM_EMOJI and _EMOJI_SORTED:
        used = set()
        i = 0
        n = len(clean)
        while i < n:
            hit = None
            for k in _EMOJI_SORTED:
                if clean.startswith(k, i):
                    hit = k
                    break
            if hit:
                cid = PREMIUM_EMOJI_IDS[hit]
                if cid not in used and i + len(hit) <= n:
                    used.add(cid)
                    entities.append(MessageEntity(
                        type=MessageEntity.CUSTOM_EMOJI,
                        offset=u16[i],
                        length=u16[i + len(hit)] - u16[i],
                        custom_emoji_id=cid,
                    ))
                i += len(hit)
            else:
                i += 1

    entities.sort(key=lambda e: e.offset)
    return clean, entities


async def send_msg(bot, chat_id, text, reply_markup=None):
    clean, ents = build_entities(text)
    protect = get_setting("protect_content", "0") == "1"
    try:
        return await bot.send_message(chat_id, clean, entities=ents, reply_markup=reply_markup, protect_content=protect)
    except TelegramError as e1:
        logger.warning(f"send_msg entities failed: {e1}")
    try:
        return await bot.send_message(chat_id, clean, reply_markup=reply_markup, protect_content=protect)
    except TelegramError as e2:
        logger.warning(f"send_msg plain failed: {e2}")
    plain = "".join(c for c in clean if ord(c) < 0x1F000)
    return await bot.send_message(chat_id, plain, reply_markup=reply_markup, protect_content=protect)


async def reply_msg(update, text, reply_markup=None):
    if not update.message:
        return None
    clean, ents = build_entities(text)
    protect = get_setting("protect_content", "0") == "1"
    try:
        return await update.message.reply_text(clean, entities=ents, reply_markup=reply_markup, protect_content=protect)
    except TelegramError as e1:
        logger.warning(f"reply_msg entities failed: {e1}")
    try:
        return await update.message.reply_text(clean, reply_markup=reply_markup, protect_content=protect)
    except TelegramError as e2:
        logger.warning(f"reply_msg plain failed: {e2}")
    plain = "".join(c for c in clean if ord(c) < 0x1F000)
    return await update.message.reply_text(plain, reply_markup=reply_markup, protect_content=protect)


async def reply_q(q, text, reply_markup=None):
    clean, ents = build_entities(text)
    protect = get_setting("protect_content", "0") == "1"
    try:
        return await q.message.reply_text(clean, entities=ents, reply_markup=reply_markup, protect_content=protect)
    except TelegramError as e1:
        logger.warning(f"reply_q entities failed: {e1}")
    try:
        return await q.message.reply_text(clean, reply_markup=reply_markup, protect_content=protect)
    except TelegramError as e2:
        logger.warning(f"reply_q plain failed: {e2}")
    plain = "".join(c for c in clean if ord(c) < 0x1F000)
    return await q.message.reply_text(plain, reply_markup=reply_markup, protect_content=protect)


async def edit_msg(q, text, reply_markup=None):
    clean, ents = build_entities(text)
    try:
        return await q.edit_message_text(clean, entities=ents, reply_markup=reply_markup)
    except TelegramError as e1:
        logger.warning(f"edit_msg entities failed: {e1}")
    try:
        return await q.edit_message_text(clean, reply_markup=reply_markup)
    except TelegramError as e2:
        logger.warning(f"edit_msg plain failed: {e2}")
    plain = "".join(c for c in clean if ord(c) < 0x1F000)
    try:
        return await q.edit_message_text(plain, reply_markup=reply_markup)
    except TelegramError:
        return await reply_q(q, text, reply_markup)


async def send_html(bot, chat_id, text, reply_markup=None):
    protect = get_setting("protect_content", "0") == "1"
    try:
        return await bot.send_message(
            chat_id, text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            protect_content=protect,
            disable_web_page_preview=True,
        )
    except TelegramError as e:
        logger.warning(f"send_html failed: {e}")
        return None


async def send_photo_msg(bot, chat_id, photo, text, reply_markup=None, force_protect=None):
    clean, ents = build_entities(text)
    protect = (get_setting("protect_content", "0") == "1") if force_protect is None else force_protect
    try:
        return await bot.send_photo(chat_id, photo, caption=clean, caption_entities=ents, reply_markup=reply_markup, protect_content=protect)
    except TelegramError as e1:
        logger.warning(f"send_photo_msg entities failed: {e1}")
    try:
        return await bot.send_photo(chat_id, photo, caption=clean, reply_markup=reply_markup, protect_content=protect)
    except TelegramError as e2:
        logger.warning(f"send_photo_msg plain failed: {e2}")
    plain = "".join(c for c in clean if ord(c) < 0x1F000)
    return await bot.send_photo(chat_id, photo, caption=plain, reply_markup=reply_markup, protect_content=protect)


def db():
    con = sqlite3.connect(DB_FILE, timeout=60, check_same_thread=False, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA busy_timeout=60000")
    con.execute("PRAGMA cache_size=-64000")
    con.execute("PRAGMA temp_store=MEMORY")
    return con


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def esc(v):
    return html.escape("" if v is None else str(v))


WELCOME_TEXT_DEFAULT = (
    "🔥 Welcome to CORN 🌽 STORE! 🔥\n\n👋 Hello KHARIDYE CHOOT KE VIDEOS 😘🤡\n\n🫦𝐏𝐑𝐄𝐌𝐈𝐔𝐌 𝐕𝐈𝐑𝐀𝐋 𝐂𝐎𝐋𝐋𝐄𝐂𝐓𝐈𝐎𝐍 𝐔𝐍𝐋𝐎𝐂𝐊𝐄𝐃🔥\n\n🤯 ALL IN ONE GROUP 💋💦 \n🌚 Mom & Kid 🍼😍 -\n🥵 CH!LD  P@RN💀 - \n🧿 Viral LE@KS 🍼🛒 \n🌝R@pe  🛒🤐 -\n👄 Indian desi 💦 - \n\n🚸INSTANT JOIN \n💯DIRECT VIDEOS AND TRUSTED 🥵\n\n⬇️ Choose a plan below:"
)


def init_db():
    con = db()
    try:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY, username TEXT, first_name TEXT, last_name TEXT,
            registered_at TEXT NOT NULL, premium_until TEXT, status TEXT DEFAULT 'active'
        );
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS plans(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, price REAL NOT NULL,
            validity_days INTEGER NOT NULL, premium_link TEXT, plan_message TEXT,
            pay_message TEXT, image_file_id TEXT, enabled INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS demo_media(
            id INTEGER PRIMARY KEY AUTOINCREMENT, media_type TEXT, file_id TEXT, sort_order INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS payments(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, username TEXT,
            plan_id INTEGER NOT NULL, plan_name TEXT, amount REAL, validity INTEGER,
            screenshot_file_id TEXT, utr TEXT, status TEXT NOT NULL DEFAULT 'pending',
            rejection_reason TEXT, created_at TEXT NOT NULL, approved_at TEXT
        );
        CREATE TABLE IF NOT EXISTS broadcasts(
            id INTEGER PRIMARY KEY AUTOINCREMENT, content_type TEXT, file_id TEXT, text TEXT,
            target TEXT, created_at TEXT, total INTEGER, success INTEGER, failed INTEGER
        );
        CREATE TABLE IF NOT EXISTS logs(
            id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT, details TEXT, created_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_payments_user ON payments(user_id);
        CREATE INDEX IF NOT EXISTS idx_payments_status ON payments(status);
        CREATE INDEX IF NOT EXISTS idx_users_status ON users(status);
        """)
        defaults = {
            "welcome_text": WELCOME_TEXT_DEFAULT,
            "welcome_image": "",
            "welcome_videos": "[\"BAACAgUAAxkBAAMWatxbyRKTDYhd0aBu4BT04LTg0RkAAhMgAAL1BUBWeJTdds-cryM9BA\", \"BAACAgUAAxkBAAMXatxbyTKEBG1xeBaBEw5wuu6ALW8AAhQgAAL1BUBW-ZBK2G_mOmY9BA\", \"BAACAgUAAxkBAAMYatxbyUhJT6I71OgSpbzdd2WGUc8AAhUgAAL1BUBWbDGKrUBPnNk9BA\", \"BAACAgUAAxkBAAMZatxbyf0urbnUwLK4ukXp2Ae6lJ0AAhYgAAL1BUBWBRKj6cU_diY9BA\"]",
            "extra_admins": "",
            "upi_id": "paytm.s2zpx1w@pty",
            "support_id": "",
            "howtobuy_msg": "📖 How to Buy\n\n1. Pick a plan\n2. Pay via UPI\n3. Send screenshot + UTR\n4. Instant access",
            "proof_channel": "",
            "premium_channel": "",
            "plan_photo": "",
            "protect_content": "1",
        }
        for k, v in defaults.items():
            con.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (k, v))
        cur = con.execute("SELECT value FROM settings WHERE key='welcome_text'").fetchone()
        if cur and cur["value"] == DEFAULT_WELCOME:
            con.execute("UPDATE settings SET value=? WHERE key='welcome_text'", (WELCOME_TEXT_DEFAULT,))
        cols = {r["name"] for r in con.execute("PRAGMA table_info(users)").fetchall()}
        if "premium_until" not in cols:
            con.execute("ALTER TABLE users ADD COLUMN premium_until TEXT")
        if "status" not in cols:
            con.execute("ALTER TABLE users ADD COLUMN status TEXT DEFAULT 'active'")
        pcols = {r["name"] for r in con.execute("PRAGMA table_info(plans)").fetchall()}
        for c in ("premium_link", "plan_message", "pay_message", "image_file_id"):
            if c not in pcols:
                con.execute(f"ALTER TABLE plans ADD COLUMN {c} TEXT")
        if "enabled" not in pcols:
            con.execute("ALTER TABLE plans ADD COLUMN enabled INTEGER DEFAULT 1")
        dcols = {r["name"] for r in con.execute("PRAGMA table_info(demo_media)").fetchall()}
        if "plan_id" not in dcols:
            con.execute("ALTER TABLE demo_media ADD COLUMN plan_id INTEGER DEFAULT NULL")
        paycols = {r["name"] for r in con.execute("PRAGMA table_info(payments)").fetchall()}
        for c in ("rejection_reason", "approved_at"):
            if c not in paycols:
                con.execute(f"ALTER TABLE payments ADD COLUMN {c} TEXT")
        _count = con.execute("SELECT COUNT(*) c FROM plans").fetchone()["c"]
        if _count == 0:
            _seed_plans = [
                ("Mo0m&son🫦 — ₹40 🔥 75% OFF", 40.0, 36500, "https://t.me/+JAf5ASvtLrliYzhl", "━━━━━━━━━━━━━━━\n🔥 75% OFF\n🏷 MRP: <s>₹159</s> → ₹40\n💸 You Save: ₹119 (75% OFF)\n━━━━━━━━━━━━━━━\n\n✨ Mo0m&son🫦 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹40 (<s>₹159</s> 75% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 75% OFF\n🏷 MRP: <s>₹159</s> → ₹40  (You Save ₹119)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: Mo0m&son🫦\n💰 Amount: ₹40\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹40 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("Snapchat Leaks👻 — ₹50 🔥 90% OFF", 50.0, 36500, "https://t.me/+06Vq-5EdTQMzYjc1", "━━━━━━━━━━━━━━━\n🔥 90% OFF\n🏷 MRP: <s>₹499</s> → ₹50\n💸 You Save: ₹449 (90% OFF)\n━━━━━━━━━━━━━━━\n\n✨ Snapchat Leaks👻 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹50 (<s>₹499</s> 90% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 90% OFF\n🏷 MRP: <s>₹499</s> → ₹50  (You Save ₹449)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: Snapchat Leaks👻\n💰 Amount: ₹50\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹50 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("INDIAN DESI🥵 — ₹45", 45.0, 36500, "https://t.me/+7MOzaD6XpuVkYTk1", "🏷 MRP: <s>₹135</s> → ₹45\n━━━━━━━━━━━━━━━\n💰 Price: ₹45\n━━━━━━━━━━━━━━━\n\n✨ INDIAN DESI🥵 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹45\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 0% OFF\n🏷 MRP: <s>₹135</s> → ₹45  (You Save ₹90)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: INDIAN DESI🥵\n💰 Amount: ₹45\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹45 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("Desi Drama🥵 — ₹40 🔥 60% OFF", 40.0, 36500, "https://t.me/+ZM5_x0963I5kN2Fl", "━━━━━━━━━━━━━━━\n🔥 60% OFF\n🏷 MRP: <s>₹100</s> → ₹40\n💸 You Save: ₹60 (60% OFF)\n━━━━━━━━━━━━━━━\n\n✨ Desi Drama🥵 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹40 (<s>₹100</s> 60% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 60% OFF\n🏷 MRP: <s>₹100</s> → ₹40  (You Save ₹60)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: Desi Drama🥵\n💰 Amount: ₹40\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹40 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("BHA! B€HEN/bro& sis — ₹60 🔥 60% OFF", 60.0, 36500, "https://t.me/+So1J-Db3n55kMzM1", "━━━━━━━━━━━━━━━\n🔥 60% OFF\n🏷 MRP: <s>₹150</s> → ₹60\n💸 You Save: ₹90 (60% OFF)\n━━━━━━━━━━━━━━━\n\n✨ BHA! B€HEN/bro& sis ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹60 (<s>₹150</s> 60% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 60% OFF\n🏷 MRP: <s>₹150</s> → ₹60  (You Save ₹90)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: BHA! B€HEN/bro& sis\n💰 Amount: ₹60\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹60 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("Insta Models💃 — ₹149 🔥 70% OFF", 149.0, 36500, "https://t.me/+xIpfXZ8sFi02Zjhl", "━━━━━━━━━━━━━━━\n🔥 70% OFF\n🏷 MRP: <s>₹498</s> → ₹149\n💸 You Save: ₹349 (70% OFF)\n━━━━━━━━━━━━━━━\n\n✨ Insta Models💃 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹149 (<s>₹498</s> 70% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 70% OFF\n🏷 MRP: <s>₹498</s> → ₹149  (You Save ₹349)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: Insta Models💃\n💰 Amount: ₹149\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹149 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("All in one 👄 — ₹200 🔥 80% OFF", 200.0, 36500, "https://t.me/+JAf5ASvtLrliYzhl", "━━━━━━━━━━━━━━━\n🔥 80% OFF\n🏷 MRP: <s>₹1000</s> → ₹200\n💸 You Save: ₹800 (80% OFF)\n━━━━━━━━━━━━━━━\n\n✨ All in one 👄 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹200 (<s>₹1000</s> 80% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 80% OFF\n🏷 MRP: <s>₹1000</s> → ₹200  (You Save ₹800)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: All in one 👄\n💰 Amount: ₹200\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹200 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
                ("🌚Special Lifetime 🥵 — ₹750 🔥 25% OFF", 750.0, 36500, "https://t.me/+06Vq-5EdTQMzYjc1", "━━━━━━━━━━━━━━━\n🔥 25% OFF\n🏷 MRP: <s>₹1000</s> → ₹750\n💸 You Save: ₹250 (25% OFF)\n━━━━━━━━━━━━━━━\n\n✨ 🌚Special Lifetime 🥵 ✨\n━━━━━━━━━━━━━━━\n📌 All new direct\n💰 Price: ₹750 (<s>₹1000</s> 25% OFF)\n━━━━━━━━━━━━━━━\n\n⬇️ Tap below to pay & get your ID instantly!", "🔥 25% OFF\n🏷 MRP: <s>₹1000</s> → ₹750  (You Save ₹250)\n━━━━━━━━━━━━━━━\n💳 Scan & Pay Securely ✨\n━━━━━━━━━━━━━━━\n🛍 Plan: 🌚Special Lifetime 🥵\n💰 Amount: ₹750\n💳 UPI: {upi}\n━━━━━━━━━━━━━━━\n\n📸 Ye QR code scan karke ₹750 pay karein\n📱 Payment ke baad Verify Payment par tap karein aur screenshot bhejein", 1),
            ]
            for _row in _seed_plans:
                con.execute(
                    "INSERT INTO plans(name, price, validity_days, premium_link, plan_message, pay_message, enabled) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?)",
                    _row,
                )
            logger.info(f"Seeded {len(_seed_plans)} default plans from DB snapshot")
    finally:
        con.close()


def get_setting(key, default=None):
    con = db()
    try:
        r = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if r is None or r["value"] is None:
            return default
        return r["value"]
    finally:
        con.close()


def set_setting(key, value):
    con = db()
    try:
        con.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
    finally:
        con.close()


def log_event(event, details=""):
    try:
        con = db()
        try:
            con.execute("INSERT INTO logs(event, details, created_at) VALUES(?, ?, ?)", (event, details, now_iso()))
        finally:
            con.close()
    except Exception as e:
        logger.warning(f"log_event failed: {e}")


def register_user(user):
    con = db()
    try:
        con.execute(
            "INSERT INTO users(id, username, first_name, last_name, registered_at) VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET username=excluded.username, first_name=excluded.first_name, last_name=excluded.last_name",
            (user.id, user.username or "", user.first_name or "", user.last_name or "", now_iso()),
        )
    finally:
        con.close()


def current_admin_ids():
    ids = set(ADMIN_IDS)
    extra = get_setting("extra_admins", "") or ""
    for x in extra.split(","):
        x = x.strip()
        if x:
            try:
                ids.add(int(x))
            except ValueError:
                continue
    return ids


def admin_only(obj):
    user = None
    if hasattr(obj, "effective_user") and obj.effective_user is not None:
        user = obj.effective_user
    elif hasattr(obj, "from_user") and obj.from_user is not None:
        user = obj.from_user
    if user is None:
        return False
    return user.id in current_admin_ids()


def safe_name(user):
    if user.username:
        return "@" + user.username
    name = (user.first_name or "") + ((" " + user.last_name) if user.last_name else "")
    return name.strip() or str(user.id)


async def answer(q, text=None, alert=False):
    try:
        if text:
            await q.answer(text, show_alert=alert)
        else:
            await q.answer()
    except TelegramError:
        return


def btn(text, callback_data=None, url=None, style=None):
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


def back_kb(target="admin:menu"):
    return InlineKeyboardMarkup([[btn("🔙 Back", target, style="primary")]])


def start_menu_keyboard(plans):
    rows = []
    for p in plans:
        rows.append([btn(f"💎 {p['name']}", f"plan:view:{p['id']}", style="danger")])
    rows.append([btn("📖 How to Buy", "menu:howtobuy", style="success"), btn("🆘 Support", "menu:support", style="danger")])
    rows.append([btn("🎯 Proof of Delivery", "menu:proof", style="success")])
    return InlineKeyboardMarkup(rows)


def admin_main_keyboard():
    return InlineKeyboardMarkup([
        [btn("📊 Dashboard", "admin:dashboard", style="success"), btn("💎 Plans", "admin:plans", style="success")],
        [btn("👥 Users", "admin:users", style="primary"), btn("💳 Payments", "admin:payments", style="primary")],
        [btn("⚙️ Bot Settings", "admin:settings", style="primary")],
        [btn("🖼️ Welcome Settings", "admin:welcome", style="primary")],
        [btn("🥵 Demo Videos", "admin:demo", style="danger")],
        [btn("📢 Broadcast", "admin:broadcast", style="primary")],
        [btn("🛡 Content Protection", "admin:protect", style="primary")],
        [btn("👑 Admin Management", "admin:security", style="primary")],
        [btn("🏷 Change Bot Name", "admin:change_name", style="primary")],
        [btn("🖼 Change Bot Photo", "admin:change_photo", style="primary")],
        [btn("🧬 Clone Bot", "admin:clone_bot", style="danger")],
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


def fetch_plan(pid):
    con = db()
    try:
        return con.execute("SELECT * FROM plans WHERE id=?", (pid,)).fetchone()
    finally:
        con.close()


def fetch_payment(pid):
    con = db()
    try:
        return con.execute("SELECT * FROM payments WHERE id=?", (pid,)).fetchone()
    finally:
        con.close()


def is_user_blocked(uid):
    con = db()
    try:
        r = con.execute("SELECT status FROM users WHERE id=?", (uid,)).fetchone()
        if r is None:
            return False
        return (r["status"] or "active") == "blocked"
    finally:
        con.close()


async def _delete_welcome_media(bot, chat_id):
    try:
        prev = get_setting(f"last_welcome_{chat_id}", "") or ""
        if not prev:
            return
        set_setting(f"last_welcome_{chat_id}", "")
        tasks = []
        for mid in prev.split(","):
            if mid.strip():
                tasks.append(bot.delete_message(chat_id, int(mid.strip())))
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
    except Exception as e:
        logger.warning(f"delete welcome failed: {e}")


async def send_start_screen(bot, chat_id):
    welcome_image = get_setting("welcome_image", "") or ""
    welcome_videos_raw = get_setting("welcome_videos", "") or ""
    welcome_text = get_setting("welcome_text", WELCOME_TEXT_DEFAULT) or WELCOME_TEXT_DEFAULT
    plans = fetch_enabled_plans()
    await _delete_welcome_media(bot, chat_id)
    sent_ids = []
    if welcome_image:
        try:
            msg = await bot.send_photo(chat_id, welcome_image, protect_content=True, has_spoiler=True)
            sent_ids.append(str(msg.message_id))
        except TelegramError as e:
            logger.warning(f"welcome_image send failed: {e}")
    if welcome_videos_raw:
        try:
            vids = json.loads(welcome_videos_raw)
        except Exception:
            vids = []
        vids = [v for v in vids if v]
        if vids:
            media = [InputMediaVideo(v, has_spoiler=True) for v in vids[:10]]
            try:
                msgs = await bot.send_media_group(chat_id, media=media, protect_content=True)
                for m in msgs:
                    sent_ids.append(str(m.message_id))
            except TelegramError as e:
                logger.warning(f"welcome_videos send failed: {e}")
    kb = start_menu_keyboard(plans)
    main_msg = await send_msg(bot, chat_id, welcome_text, reply_markup=kb)
    try:
        if sent_ids and main_msg:
            set_setting(f"last_welcome_{chat_id}", ",".join(sent_ids))
    except Exception as e:
        logger.warning(f"save welcome ids failed: {e}")


async def _notify_admin_new_user(bot, user):
    txt = (
        "🆕 NEW USER STARTED BOT\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Name: {esc(user.first_name or '')} {esc(user.last_name or '')}\n"
        f"🔗 Username: @{esc(user.username or 'none')}\n"
        f"🆔 ID: <code>{user.id}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📅 {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
    )
    for admin_id in current_admin_ids():
        try:
            await send_msg(bot, admin_id, txt)
        except TelegramError as e:
            logger.warning(f"new user notify {admin_id} failed: {e}")


async def _broadcast_new_purchase(bot, plan_name, amount, payment_id, screenshot_file_id):
    caption = (
        "👎 NEW PURCHASE SUCCESS! 👎\n"
        "\n"
        f"Someone just bought <s>{plan_name}</s> and got instant access! ⚡\n"
        "\n"
        "<b>Buy Now to get your access:</b>"
    )
    plans = fetch_enabled_plans()
    kb = start_menu_keyboard(plans)

    proof = get_setting("proof_channel", "") or ""
    if proof:
        pc = proof
        if proof.startswith("https://t.me/"):
            pc = "@" + proof.rstrip("/").split("/")[-1]
        elif proof.startswith("t.me/"):
            pc = "@" + proof.rstrip("/").split("/")[-1]
        try:
            if screenshot_file_id:
                await send_photo_msg(bot, pc, screenshot_file_id, caption, reply_markup=kb)
            else:
                await send_msg(bot, pc, caption, reply_markup=kb)
        except TelegramError as e:
            logger.warning(f"proof send failed: {e}")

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
                        await send_photo_msg(bot, uid, screenshot_file_id, caption, reply_markup=kb)
                    else:
                        await send_msg(bot, uid, caption, reply_markup=kb)
                    return
                except RetryAfter as e:
                    await asyncio.sleep(float(e.retry_after) + 0.5)
                except TelegramError:
                    return

    await asyncio.gather(*(one(r["id"]) for r in rows))


async def send_plan_demo_batch(bot, chat_id, pid, context):
    from telegram import InputMediaPhoto
    con = db()
    try:
        rows = con.execute(
            "SELECT media_type, file_id FROM demo_media WHERE plan_id IS NULL OR plan_id=? ORDER BY sort_order ASC, id ASC",
            (pid,),
        ).fetchall()
    finally:
        con.close()

    protect = get_setting("protect_content", "0") == "1"
    photos = []
    videos = []
    others = []

    for r in rows:
        mt, fid = r["media_type"], r["file_id"]
        if not fid:
            continue
        if mt == "video":
            videos.append(fid)
        elif mt == "photo":
            photos.append(fid)
        elif mt == "animation":
            others.append(("animation", fid))
        else:
            others.append(("doc", fid))

    sent_msgs = []

    if photos:
        try:
            media = [InputMediaPhoto(fid, has_spoiler=True) for fid in photos[:10]]
            msgs = await bot.send_media_group(chat_id, media=media, protect_content=protect)
            sent_msgs.extend(msgs)
        except TelegramError as e:
            logger.warning(f"photo demo batch failed: {e}")

    if videos:
        try:
            media = [InputMediaVideo(fid, has_spoiler=True) for fid in videos[:10]]
            msgs = await bot.send_media_group(chat_id, media=media, protect_content=protect)
            sent_msgs.extend(msgs)
        except TelegramError as e:
            logger
