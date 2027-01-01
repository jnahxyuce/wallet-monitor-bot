import os
import asyncio
import re
import sqlite3
import hashlib
import logging
import json
import html
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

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
OKX_C2C_API = "https://www.okx.com/v3/c2c/tradingOrders/books"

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
        "/uu - 查询欧易 C2C 买入 USDT 最低价前10档"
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


def fetch_okx_ads():
    """Fetch public OKX C2C sell ads (the seller's sell = our USDT buy)."""
    params = {
        "t": str(int(datetime.now().timestamp() * 1000)),
        "quoteCurrency": "CNY",
        "baseCurrency": "USDT",
        "side": "sell",
        # paymentMethod intentionally omitted: do not restrict payment methods.
        "userType": "all",
        "showTrade": "false",
        "showFollow": "false",
        "showAlreadyTraded": "false",
        "isAbleFilter": "false",
        "receivingAds": "false",
        "urlId": "0",
    }
    url = OKX_C2C_API + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/132.0.0.0 Safari/537.36"
            ),
            "Referer": "https://www.okx.com/zh-hans/p2p-markets/cny/buy-usdt",
            "X-Locale": "zh_CN",
            "Platform": "web",
        },
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))

    if str(payload.get("code")) != "0":
        raise RuntimeError(
            f"OKX接口返回异常：code={payload.get('code')}，"
            f"msg={payload.get('msg', '')}"
        )

    data = payload.get("data") or {}
    ads = data.get("sell") if isinstance(data, dict) else data
    if not isinstance(ads, list):
        raise RuntimeError("OKX接口返回格式与预期不符，未找到卖单列表。")

    rows = []
    for ad in ads:
        try:
            price = float(ad.get("price"))
            merchant = str(ad.get("nickName") or ad.get("merchantName") or "未提供商家名")
            if price > 0:
                rows.append((price, merchant))
        except (TypeError, ValueError):
            continue

    rows.sort(key=lambda item: item[0])
    return rows[:10]


async def okx_c2c(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return

    try:
        rows = await asyncio.to_thread(fetch_okx_ads)
        if not rows:
            await message.reply_text("欧易接口暂时没有返回可展示的商家报价。")
            return

        beijing_time = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
        def display_width(value):
            return sum(
                2 if unicodedata.east_asian_width(char) in ("F", "W", "A") else 1
                for char in value
            )

        def fit_merchant(value, width=16):
            value = str(value)
            result = ""
            used = 0
            for char in value:
                char_width = 2 if unicodedata.east_asian_width(char) in ("F", "W", "A") else 1
                if used + char_width > width:
                    break
                result += char
                used += char_width
            return result + " " * (width - used)

        table_lines = [
            f"{'排名':<4} {'商家':<16} {'单价':>9}",
            "-" * 33,
        ]
        for index, (price, merchant) in enumerate(rows, start=1):
            safe_merchant = fit_merchant(merchant)
            table_lines.append(f"{index:<4} {safe_merchant} ¥{price:>8.2f}")

        header = (
            f"🕒 北京时间：{beijing_time}\n"
            "🟢 欧易 OKX C2C｜买入 USDT\n"
            "法币：CNY｜支付方式：不限\n"
            "按单价从低到高排列（前10档）"
        )
        await message.reply_text(
            header + "\n<pre>" + html.escape("\n".join(table_lines)) + "</pre>",
            parse_mode="HTML",
        )
    except Exception as exc:
        logger.exception("获取 OKX C2C 报价失败")
        await message.reply_text(
            "❌ 本次获取欧易报价失败，未使用旧数据代替。\n"
            f"原因：{str(exc)[:300]}"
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
