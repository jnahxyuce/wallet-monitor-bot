import os
import asyncio
import re
import sqlite3
import hashlib
import logging
from datetime import datetime, timezone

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
OKX_C2C_URL = "https://www.okx.com/zh-hans/p2p-markets/cny/buy-usdt"

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# TRON mainnet Base58Check addresses are 34 characters and begin with T.
ADDRESS_PATTERN = re.compile(
    r"(?<![1-9A-HJ-NP-Za-km-z])T[1-9A-HJ-NP-Za-km-z]{33}(?![1-9A-HJ-NP-Za-km-z])"
)


def valid_tron_address(address: str) -> bool:
    """Validate a TRON Base58Check address, including its checksum."""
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


def init_db() -> None:
    """Create tables while preserving existing address-count data."""
    with sqlite3.connect(DB_FILE) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS addresses (
                group_id INTEGER NOT NULL,
                address TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                first_seen TEXT,
                last_seen TEXT,
                PRIMARY KEY (group_id, address)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS address_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                group_title TEXT,
                address TEXT NOT NULL,
                sender_id INTEGER,
                sender_name TEXT,
                message_id INTEGER,
                seen_at TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE INDEX IF NOT EXISTS idx_address_events_group_address
            ON address_events (group_id, address)
        """)


def record_address(
    group_id: int,
    group_title: str,
    address: str,
    sender_id,
    sender_name: str,
    message_id,
):
    """Increment the per-group count and save the details of this occurrence."""
    with sqlite3.connect(DB_FILE) as db:
        row = db.execute(
            "SELECT count FROM addresses WHERE group_id=? AND address=?",
            (group_id, address),
        ).fetchone()

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        if row:
            count = row[0] + 1
            db.execute(
                "UPDATE addresses SET count=?, last_seen=? "
                "WHERE group_id=? AND address=?",
                (count, now, group_id, address),
            )
            is_first = False
        else:
            count = 1
            db.execute(
                "INSERT INTO addresses "
                "(group_id, address, count, first_seen, last_seen) "
                "VALUES (?, ?, 1, ?, ?)",
                (group_id, address, now, now),
            )
            is_first = True

        db.execute(
            "INSERT INTO address_events "
            "(group_id, group_title, address, sender_id, sender_name, "
            "message_id, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                group_id,
                group_title,
                address,
                sender_id,
                sender_name,
                message_id,
                now,
            ),
        )

    return count, is_first


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return

    await update.effective_message.reply_text(
        "钱包地址监控机器人已启动。\n\n"
        "自动检测群组消息中的 TRON 地址。\n"
        "/stats - 查看本群地址统计\n"
        "uu - 打开欧易 C2C 人民币购买 USDT 页面"
    )


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat

    if not message or not chat:
        return

    if chat.type not in ("group", "supergroup"):
        await message.reply_text("请在群组中使用此指令。")
        return

    with sqlite3.connect(DB_FILE) as db:
        totals = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(count), 0) "
            "FROM addresses WHERE group_id=?",
            (chat.id,),
        ).fetchone()
        rows = db.execute(
            "SELECT address, count, last_seen FROM addresses "
            "WHERE group_id=? ORDER BY count DESC, last_seen DESC LIMIT 20",
            (chat.id,),
        ).fetchall()

    if not rows:
        await message.reply_text("本群暂时没有地址记录。")
        return

    lines = [
        "📊 本群 TRON 地址统计",
        f"不同地址：{totals[0]} 个",
        f"累计出现：{totals[1]} 次",
        "",
        "出现次数排名（最多显示 20 个）：",
    ]

    for index, (address, count, last_seen) in enumerate(rows, start=1):
        lines.append(f"{index}. {address}\n   出现 {count} 次｜最近：{last_seen}")

    await message.reply_text("\n".join(lines))


async def okx_c2c(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return

    await message.reply_text(
        "欧易 OKX C2C｜人民币购买 USDT\n"
        "请点击官方页面查看实时商家报价：\n"
        f"{OKX_C2C_URL}\n\n"
        "当前机器人没有接入经授权的实时报价接口，因此不会编造商家名称或价格。"
    )


async def scan_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    message = update.effective_message
    chat = update.effective_chat

    if not message or not chat or chat.type not in ("group", "supergroup"):
        return

    content = message.text or message.caption or ""
    addresses = set(ADDRESS_PATTERN.findall(content))
    if not addresses:
        return

    sender = update.effective_user
    sender_id = sender.id if sender else None
    sender_name = sender.full_name if sender else "未知成员"
    group_title = chat.title or str(chat.id)

    for address in sorted(addresses):
        if not valid_tron_address(address):
            continue

        count, is_first = record_address(
            chat.id,
            group_title,
            address,
            sender_id,
            sender_name,
            message.message_id,
        )

        status = "🆕 首次发现该地址！" if is_first else "⚠️ 该地址以前出现过！"

        await message.reply_text(
            f"{status}\n\n"
            f"📍 TRON 地址：\n{address}\n\n"
            f"👥 群组：{group_title}\n"
            f"👤 本次发送者：{sender_name}\n"
            f"🔢 本群累计出现：{count} 次"
        )


async def scan_plain_uu(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    message = update.effective_message
    if not message:
        return

    if (message.text or "").strip().lower() == "uu":
        await okx_c2c(update, context)


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN 未配置，请在 .env 中设置 BOT_TOKEN。")

    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("uu", okx_c2c))

    # Plain-text "uu" is supported in groups; other text is scanned for addresses.
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            scan_plain_uu,
        )
    )
    app.add_handler(
        MessageHandler(
            (filters.TEXT | filters.CAPTION) & ~filters.COMMAND,
            scan_message,
        ),
        group=1,
    )

    print("TRON 群组地址监控机器人启动成功！")
    # Python 3.14 no longer creates a default event loop automatically.
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())
    app.run_polling()


if __name__ == "__main__":
    main()
