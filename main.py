
import os
import re
import sqlite3
import hashlib
import logging
import base58

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
DB_FILE = "wallet_monitor.db"

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

ADDRESS_PATTERN = re.compile(
    r"T[1-9A-HJ-NP-Za-km-z]{33}"
)


def valid_tron_address(address):
    try:
        decoded = base58.b58decode(address)

        if len(decoded) != 25:
            return False

        payload = decoded[:21]
        checksum = decoded[21:]

        expected = hashlib.sha256(
            hashlib.sha256(payload).digest()
        ).digest()[:4]

        return payload[0] == 0x41 and checksum == expected

    except Exception:
        return False


def init_db():
    with sqlite3.connect(DB_FILE) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS addresses (
                group_id INTEGER,
                address TEXT,
                count INTEGER DEFAULT 0,
                first_seen TEXT,
                last_seen TEXT,
                PRIMARY KEY (group_id, address)
            )
        """)


def record_address(group_id, address):
    with sqlite3.connect(DB_FILE) as db:
        row = db.execute(
            "SELECT count FROM addresses "
            "WHERE group_id=? AND address=?",
            (group_id, address)
        ).fetchone()

        if row:
            count = row[0] + 1
            db.execute(
                "UPDATE addresses SET count=?, "
                "last_seen=CURRENT_TIMESTAMP "
                "WHERE group_id=? AND address=?",
                (count, group_id, address)
            )
            return count, False

        db.execute(
            "INSERT INTO addresses "
            "(group_id, address, count, first_seen, last_seen) "
            "VALUES (?, ?, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
            (group_id, address)
        )
        return 1, True


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "钱包地址监控机器人已启动。\n\n"
        "自动检测群组内 TRON 地址。\n"
        "发送 /stats 查看本群地址统计。"
    )


async def scan_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    chat = update.effective_chat

    if not message or chat.type not in ("group", "supergroup"):
        return

    content = message.text or message.caption or ""
    addresses = set(ADDRESS_PATTERN.findall(content))

    for address in addresses:
        if not valid_tron_address(address):
            continue

        count, is_first = record_address(chat.id, address)

        if is_first:
            status = "🆕 首次发现该地址！"
        else:
            status = "⚠️ 该地址以前出现过！"

        sender = update.effective_user
        sender_name = sender.full_name if sender else "未知成员"

        await message.reply_text(
            f"{status}\n\n"
            f"📍 TRON 地址：\n{address}\n\n"
            f"👤 本次发送者：{sender_name}\n"
            f"🔢 本群累计出现：{count} 次"
        )


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat

    if chat.type not in ("group", "supergroup"):
        await update.message.reply_text("请在群组中使用此指令。")
        return

    with sqlite3.connect(DB_FILE) as db:
        rows = db.execute(
            "SELECT address, count FROM addresses "
            "WHERE group_id=? ORDER BY count DESC LIMIT 20",
            (chat.id,)
        ).fetchall()

    if not rows:
        await update.message.reply_text("本群暂时没有地址记录。")
        return

    result = ["📊 本群地址统计："]

    for address, count in rows:
        result.append(f"\n{address}\n出现次数：{count}")

    await update.message.reply_text("\n".join(result))


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN 未配置")

    init_db()

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("stats", stats))

    app.add_handler(
        MessageHandler(
            (filters.TEXT | filters.CAPTION) & ~filters.COMMAND,
            scan_message
        )
    )

    print("TRON 群组地址监控机器人启动成功！")
    app.run_polling()


if __name__ == "__main__":
    main()
