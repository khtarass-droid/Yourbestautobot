import os
import json
import re
import html
import asyncio
import logging
import threading

from io import BytesIO
from http.server import BaseHTTPRequestHandler, HTTPServer

from dotenv import load_dotenv

from telegram import (
    Update,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaVideo,
    InputMediaDocument,
    InputFile,
    ForceReply,
)

from telegram.error import TelegramError

from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)

logging.getLogger("httpx").setLevel(logging.WARNING)

log = logging.getLogger("YourBestAuto")


# =========================================================
# НАЛАШТУВАННЯ
# =========================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

CHANNEL_ID = os.getenv(
    "CHANNEL_ID",
    "@yourbestauto1"
)

PREP_CHANNEL_ID = os.getenv(
    "PREP_CHANNEL_ID",
    "@yourbestauto_prepare"
)

SOLD_CHANNEL_ID = os.getenv(
    "SOLD_CHANNEL_ID",
    "@YourBestAuto_SoldCars"
)

HISTORY_CHAT_ID = os.getenv(
    "HISTORY_CHAT_ID",
    "@YourBestAuto_history"
)

HISTORY_USERNAME = os.getenv(
    "HISTORY_USERNAME",
    "YourBestAuto_history"
).lstrip("@")

DB_CHANNEL_ID = int(
    os.getenv("DB_CHANNEL_ID", "0")
)

ADMIN_IDS = {
    int(x.strip())
    for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip()
}

INBOX_ADMIN_ID = os.getenv(
    "INBOX_ADMIN_ID", ""
).strip()

TELEGRAM_API_ID = os.getenv(
    "TELEGRAM_API_ID", ""
).strip()

TELEGRAM_API_HASH = os.getenv(
    "TELEGRAM_API_HASH", ""
).strip()

DB_MARKER = (
    "YourBestAuto_DB:v1 — не видаляти і не відкріплювати"
)

PHONE = "0676755121"
PHONE_LINK = "+380676755121"
SELLER_NAME = "Тарас"

CREDIT_URL = "https://ref.best/Your_best_autoLV"

LOCATION_URL = (
    "https://maps.google.com/?q=49.22654,23.81327"
)

TIKTOK_URL = "https://www.tiktok.com/@yourbestauto"

HISTORY_BUTTON_TEXT = "📸 ФОТО ТА ВІДЕО АВТОМОБІЛЯ"
CONTACT_BUTTON_TEXT = "💬 НАПИСАТИ НАМ"

MAX_MEDIA = 80

sessions = {}


# =========================================================
# ГОЛОВНЕ МЕНЮ
# =========================================================

MAIN_KEYBOARD = ReplyKeyboardMarkup(
    [
        ["🚘 Нове оголошення"],
        ["🚧 Нове авто у підготовці"],
        ["📋 Авто у підготовці"],
        ["✅ Перенести у продані"],
    ],
    resize_keyboard=True,
)

CREATE_KEYBOARD = ReplyKeyboardMarkup(
    [
        ["🚀 Опублікувати"],
        ["❌ Скасувати"],
    ],
    resize_keyboard=True,
)


# =========================================================
# СЕРВЕР RENDER
# =========================================================

class HealthHandler(BaseHTTPRequestHandler):

    def do_GET(self):
        self.send_response(200)
        self.send_header(
            "Content-type",
            "text/plain"
        )
        self.end_headers()
        self.wfile.write(
            b"Your Best Auto Bot is running"
        )

    def log_message(self, format, *args):
        return


def run_web_server():
    port = int(os.environ.get("PORT", 10000))

    server = HTTPServer(
        ("0.0.0.0", port),
        HealthHandler,
    )

    server.serve_forever()


# =========================================================
# БАЗА ДАНИХ
# =========================================================

async def load_preps(bot):

    if not DB_CHANNEL_ID:
        raise RuntimeError(
            "Налаштуй DB_CHANNEL_ID у Render."
        )

    chat = await bot.get_chat(DB_CHANNEL_ID)
    pinned = chat.pinned_message

    if not pinned:
        raise RuntimeError(
            "Не знайдено закріплену базу даних."
        )

    if (
        pinned.caption != DB_MARKER
        or not pinned.document
    ):
        raise RuntimeError(
            "Неправильне повідомлення бази. "
            "Дані не перезаписано."
        )

    file = await bot.get_file(
        pinned.document.file_id
    )

    raw = await file.download_as_bytearray()

    data = json.loads(
        bytes(raw).decode("utf-8")
    )

    if not isinstance(data, dict):
        raise RuntimeError(
            "Некоректна база даних."
        )

    return data


async def save_preps(bot, data):

    chat = await bot.get_chat(DB_CHANNEL_ID)
    pinned = chat.pinned_message

    if (
        not pinned
        or pinned.caption != DB_MARKER
        or not pinned.document
    ):
        raise RuntimeError(
            "База недоступна."
        )

    payload = BytesIO(
        json.dumps(
            data,
            ensure_ascii=False,
        ).encode("utf-8")
    )

    await bot.edit_message_media(
        chat_id=DB_CHANNEL_ID,
        message_id=pinned.message_id,
        media=InputMediaDocument(
            media=InputFile(
                payload,
                filename="preparation.json",
                attach=True,
            ),
            caption=DB_MARKER,
        ),
    )


def listing_records(data):
    return data.setdefault("_listings", {})


def customer_records(data):
    return data.setdefault("_customers", {})


async def initdb(update, context):

    if (
        update.effective_user.id not in ADMIN_IDS
        or update.effective_chat.type != "private"
    ):
        return

    try:
        chat = await context.bot.get_chat(
            DB_CHANNEL_ID
        )

        if chat.pinned_message:
            await load_preps(context.bot)

            await update.message.reply_text(
                "✅ База вже існує. Дані збережено."
            )
            return

        if context.args != ["NEW"]:
            await update.message.reply_text(
                "Для створення нової порожньої бази "
                "використай /initdb NEW.\n\n"
                "Якщо база вже існувала, віднови "
                "її закріплення."
            )
            return

        msg = await context.bot.send_document(
            chat_id=DB_CHANNEL_ID,
            document=InputFile(
                BytesIO(b"{}"),
                filename="preparation.json",
            ),
            caption=DB_MARKER,
        )

        await context.bot.pin_chat_message(
            chat_id=DB_CHANNEL_ID,
            message_id=msg.message_id,
            disable_notification=True,
        )

        await load_preps(context.bot)

        await update.message.reply_text(
            "✅ База створена."
        )

    except Exception as e:
        await update.message.reply_text(
            f"❌ Помилка бази: {e}"
        )


# =========================================================
# ДОПОМІЖНІ ФУНКЦІЇ
# =========================================================

def new_session(user_id, mode="new"):

    sessions[user_id] = {
        "mode": mode,
        "media": [],
        "caption": "",
    }


def cancel_session(user_id):
    sessions.pop(user_id, None)


def telegram_post_url(chat_id, message_id):

    if not chat_id or not message_id:
        return None

    chat_id = str(chat_id)

    if chat_id.startswith("@"):
        return (
            f"https://t.me/{chat_id[1:]}/{message_id}"
        )

    if chat_id.startswith("-100"):
        return (
            f"https://t.me/c/{chat_id[4:]}/{message_id}"
        )

    return None


def inbox_admin():

    if INBOX_ADMIN_ID:
        recipient = int(INBOX_ADMIN_ID)

        if recipient not in ADMIN_IDS:
            raise RuntimeError(
                "INBOX_ADMIN_ID має бути серед ADMIN_IDS."
            )

        return recipient

    if len(ADMIN_IDS) == 1:
        return next(iter(ADMIN_IDS))

    raise RuntimeError(
        "Налаштуй INBOX_ADMIN_ID."
    )


def make_topic_name(caption):

    clean = re.sub(
        r"<[^>]+>",
        "",
        caption or "",
    )

    clean = html.unescape(clean)

    lines = [
        line.strip()
        for line in clean.splitlines()
        if line.strip()
    ]

    name = lines[0] if lines else "Автомобіль"

    return re.sub(
        r"\s+",
        " ",
        name,
    ).strip()[:120]


# =========================================================
# ФОРМАТУВАННЯ ОГОЛОШЕННЯ
# =========================================================

def format_user_caption(user_caption):

    result = []
    first = True

    for line in user_caption.splitlines():

        line = line.strip()

        if not line:
            result.append("")
            continue

        escaped = html.escape(line)

        if first or "$" in line:
            result.append(
                f"<b>{escaped}</b>"
            )
        else:
            result.append(escaped)

        first = False

    return "\n".join(result).strip()


def build_caption(user_caption):

    top = format_user_caption(
        user_caption
    )

    bottom = (
        f'📞 Тел. (Viber): '
        f'<a href="tel:{PHONE_LINK}">'
        f'<b>{PHONE}</b></a> - '
        f'<b>{SELLER_NAME}</b>\n\n'

        f'🏦 <a href="{CREDIT_URL}">'
        f'КРЕДИТ</a>\n'

        f'📍 <a href="{LOCATION_URL}">'
        f'РОЗТАШУВАННЯ</a>\n'

        f'🎵 <a href="{TIKTOK_URL}">'
        f'TIKTOK</a>\n\n'

        f'📸 Фото авто, відео, яким воно приїхало, '
        f'а також відео виявлення та усунення '
        f'несправностей — '
        f'<b>кнопка нижче 👇</b>'
    )

    if top:
        return top + "\n\n" + bottom

    return bottom


# =========================================================
# КНОПКИ ОГОЛОШЕННЯ
# =========================================================

async def listing_keyboard(
    bot,
    history_url,
    token,
):

    inbox_admin()

    me = await bot.get_me()

    if not me.username:
        raise RuntimeError(
            "Не знайдено username бота."
        )

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                HISTORY_BUTTON_TEXT,
                url=history_url,
            )
        ],
        [
            InlineKeyboardButton(
                CONTACT_BUTTON_TEXT,
                url=(
                    f"https://t.me/{me.username}"
                    f"?start={token}"
                ),
            )
        ],
    ])


def sold_keyboard(history_url):

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                HISTORY_BUTTON_TEXT,
                url=history_url,
            )
        ],
    ])


def register_listing(
    data,
    token,
    posted,
    kind,
    file_id,
    caption,
    parse_mode,
    topic,
):

    listing_records(data)[token] = {
        "chat": posted.chat_id,
        "message": posted.message_id,
        "kind": kind,
        "file": file_id,
        "caption": caption,
        "parse_mode": parse_mode,
        "name": topic["topic_name"],
        "topic": topic["topic_id"],
        "history_url": topic["history_url"],
    }


# =========================================================
# СТВОРЕННЯ ІСТОРІЇ АВТОМОБІЛЯ
# =========================================================

async def create_history_topic(
    context,
    caption,
):

    name = make_topic_name(caption)

    topic = await context.bot.create_forum_topic(
        chat_id=HISTORY_CHAT_ID,
        name=name,
    )

    topic_id = topic.message_thread_id

    if not topic_id:
        raise RuntimeError(
            "Не вдалося створити історію."
        )

    return {
        "topic_id": topic_id,
        "topic_name": name,
        "history_url": (
            f"https://t.me/"
            f"{HISTORY_USERNAME}/{topic_id}"
        ),
    }


async def upload_media_to_topic(
    context,
    topic_id,
    media,
):

    for index in range(0, len(media), 10):

        batch = media[index:index + 10]

        if len(batch) == 1:

            kind, file_id = batch[0]

            send = (
                context.bot.send_photo
                if kind == "photo"
                else context.bot.send_video
            )

            await send(
                chat_id=HISTORY_CHAT_ID,
                message_thread_id=topic_id,
                **{kind: file_id},
            )

        else:

            group = []

            for kind, file_id in batch:

                if kind == "photo":
                    group.append(
                        InputMediaPhoto(
                            media=file_id
                        )
                    )
                else:
                    group.append(
                        InputMediaVideo(
                            media=file_id
                        )
                    )

            await context.bot.send_media_group(
                chat_id=HISTORY_CHAT_ID,
                message_thread_id=topic_id,
                media=group,
            )

        await asyncio.sleep(0.5)


# =========================================================
# ВИДАЛЕННЯ СТАРИХ ДОПИСІВ
# =========================================================

async def delete_channel_post(
    bot,
    channel,
    chat_id,
    message_id,
):

    chat = await bot.get_chat(channel)

    if (
        chat.id != int(chat_id)
        or chat.type != "channel"
    ):
        raise RuntimeError(
            "Канал не відповідає оригіналу."
        )

    message_id = int(message_id)

    try:

        deleted = await bot.delete_message(
            chat_id=chat.id,
            message_id=message_id,
        )

        if deleted:
            return

    except TelegramError as e:

        if "message to delete not found" in str(e).lower():
            return

        log.warning(
            "Звичайне видалення недоступне."
        )

    if not TELEGRAM_API_ID or not TELEGRAM_API_HASH:
        raise RuntimeError(
            "Для видалення старих дописів потрібні "
            "TELEGRAM_API_ID та TELEGRAM_API_HASH."
        )

    if not chat.username:
        raise RuntimeError(
            "Потрібен публічний username каналу."
        )

    from telethon import TelegramClient, utils
    from telethon.sessions import MemorySession
    from telethon.tl.functions.channels import (
        DeleteMessagesRequest,
    )

    client = TelegramClient(
        MemorySession(),
        int(TELEGRAM_API_ID),
        TELEGRAM_API_HASH,
    )

    try:

        await client.start(
            bot_token=BOT_TOKEN
        )

        peer = await client.get_input_entity(
            "@" + chat.username
        )

        if utils.get_peer_id(peer) != chat.id:
            raise RuntimeError(
                "Неправильний ID каналу."
            )

        await client(
            DeleteMessagesRequest(
                channel=peer,
                id=[message_id],
            )
        )

        remaining = await client.get_messages(
            peer,
            ids=message_id,
        )

        if (
            remaining is not None
            and getattr(
                remaining,
                "message",
                None,
            ) is not None
        ):
            raise RuntimeError(
                "Видалення не підтверджено."
            )

    finally:
        await client.disconnect()


# =========================================================
# ПУБЛІКАЦІЯ АВТОМОБІЛЯ
# =========================================================

async def publish_listing(context, session):

    bot = context.bot
    data = await load_preps(bot)

    mode = session["mode"]
    media = session["media"]
    user_caption = session["caption"]

    if not media:
        raise RuntimeError(
            "Додай фото або відео."
        )

    item = None

    if mode in ("add", "sale"):

        key = session["prep_key"]
        item = data.get(key)

        if not item or item.get("sold_post"):
            raise RuntimeError(
                "Авто вже не у підготовці."
            )

        topic = item["topic"]

    else:

        if not user_caption:
            raise RuntimeError(
                "Додай опис автомобіля."
            )

        topic = None

    if mode == "add":

        await upload_media_to_topic(
            context,
            topic["topic_id"],
            media,
        )

        return (
            "✅ Матеріали додано до історії авто."
        )

    if mode == "prep":

        caption = (
            "🚧 АВТО У ПІДГОТОВЦІ\n\n"
            + user_caption
        )

        parse_mode = None
        target = PREP_CHANNEL_ID

    else:

        caption = build_caption(user_caption)
        parse_mode = "HTML"
        target = CHANNEL_ID

    if len(caption) > 1024:
        raise RuntimeError(
            "Опис занадто довгий. Скороти текст."
        )

    inbox_admin()

    if topic is None:

        topic = session.get("created_topic")

        if topic is None:
            topic = await create_history_topic(
                context,
                user_caption,
            )

            session["created_topic"] = topic

    topic_id = topic["topic_id"]

    if not session.get("history_uploaded"):

        await upload_media_to_topic(
            context,
            topic_id,
            media,
        )

        session["history_uploaded"] = True

    token = (
        f"p_{topic_id}"
        if mode == "prep"
        else f"s_{topic_id}"
    )

    keyboard = await listing_keyboard(
        bot,
        topic["history_url"],
        token,
    )

    kind, file_id = media[0]

    send = (
        bot.send_photo
        if kind == "photo"
        else bot.send_video
    )

    posted = session.get("published_post")

    if posted is None:

        posted = await send(
            chat_id=target,
            **{kind: file_id},
            caption=caption,
            parse_mode=parse_mode,
            reply_markup=keyboard,
        )

        session["published_post"] = posted

    register_listing(
        data,
        token,
        posted,
        kind,
        file_id,
        caption,
        parse_mode,
        topic,
    )

    if mode == "prep":

        data[str(topic_id)] = {
            "name": topic["topic_name"],
            "topic": topic,
            "prep_chat": posted.chat_id,
            "prep_message": posted.message_id,
        }

        await save_preps(bot, data)

        return (
            "✅ Авто опубліковано у підготовці."
        )

    if mode == "sale":

        item["sold_post"] = posted.message_id
        item["prep_delete_pending"] = True

        await save_preps(bot, data)

        try:

            await delete_channel_post(
                bot,
                PREP_CHANNEL_ID,
                item["prep_chat"],
                item["prep_message"],
            )

        except Exception:

            log.exception(
                "Не вдалося видалити підготовку."
            )

            return (
                "✅ Авто виставлено на продаж.\n"
                "⚠️ Старий допис залишився.\n"
                "Використай /retrydelete."
            )

        item["prep_delete_pending"] = False

        try:
            await save_preps(bot, data)
        except Exception:
            log.exception(
                "Не записано статус видалення."
            )

        return (
            "✅ Авто виставлено на продаж.\n"
            "✅ Історія збережена.\n"
            "✅ Допис із підготовки видалено."
        )

    await save_preps(bot, data)

    return (
        "✅ Оголошення опубліковано.\n"
        "📸 Історію автомобіля створено."
    )


# =========================================================
# АВТО У ПІДГОТОВЦІ
# =========================================================

async def show_preparation(message, bot):

    data = await load_preps(bot)

    active = [
        (key, item)
        for key, item in data.items()
        if key.isdigit()
        and not item.get("sold_post")
    ]

    if not active:

        await message.reply_text(
            "Немає автомобілів у підготовці."
        )
        return

    for key, item in active:

        rows = [
            [
                InlineKeyboardButton(
                    "📸 Фото та відео",
                    url=item["topic"]["history_url"],
                )
            ],
            [
                InlineKeyboardButton(
                    "➕ Додати матеріали",
                    callback_data=f"prep:add:{key}",
                )
            ],
            [
                InlineKeyboardButton(
                    "✅ Виставити на продаж",
                    callback_data=f"prep:sale:{key}",
                )
            ],
        ]

        keyboard = InlineKeyboardMarkup(rows)

        title = f"{item['name']} — №{key}"

        try:

            await bot.copy_message(
                chat_id=message.chat_id,
                from_chat_id=item["prep_chat"],
                message_id=item["prep_message"],
                caption=title,
                reply_markup=keyboard,
            )

        except TelegramError:

            await message.reply_text(
                title,
                reply_markup=keyboard,
            )


async def prep_callback(update, context):

    q = update.callback_query

    if (
        q.from_user.id not in ADMIN_IDS
        or update.effective_chat.type != "private"
    ):
        await q.answer("Немає доступу.")
        return

    await q.answer()

    _, mode, key = q.data.split(":")

    try:

        data = await load_preps(context.bot)
        item = data.get(key)

        if not item or item.get("sold_post"):

            await q.message.reply_text(
                "Авто вже не у підготовці."
            )
            return

        new_session(q.from_user.id, mode)

        sessions[q.from_user.id]["prep_key"] = key

        if mode == "sale":

            prompt = (
                "Надішли нове головне фото або відео "
                "з повним текстом оголошення та ціною."
            )

        else:

            prompt = (
                "Надішли додаткові фото та відео."
            )

        await q.message.reply_text(
            f"🚘 {item['name']}\n\n"
            f"{prompt}\n\n"
            "Потім натисни «🚀 Опублікувати».",
            reply_markup=CREATE_KEYBOARD,
        )

    except Exception as e:

        await q.message.reply_text(
            f"❌ Помилка: {e}"
        )


# =========================================================
# ВИДАЛЕННЯ ЦІНИ
# =========================================================

AMOUNT = (
    r"(?:\d{1,3}"
    r"(?:[ .,'’\u00a0\u202f]\d{3})+"
    r"|\d+)"
    r"(?:[.,]\d{1,2})?"
)

CURRENCY = (
    r"(?:USD|EUR|UAH|грн\.?|"
    r"дол(?:ар(?:ів|и)?)?\.?|"
    r"євро|[$€₴])"
)

PRICE_LABEL = (
    r"(?:ціна|вартість|price)"
    r"(?:\s+(?:авто(?:мобіля)?|продажу))?"
    r"\s*[:=—–-]?\s*"
)

PRICE_PATTERN = re.compile(
    rf"(?:[💰💵💲🤑🏷🔥️]+\s*)?"
    rf"(?:{PRICE_LABEL})?"
    rf"(?:{CURRENCY}\s*{AMOUNT}"
    rf"(?:\s*{CURRENCY})?"
    rf"|{AMOUNT}\s*{CURRENCY})"
    rf"|(?:[💰💵💲🏷️]+\s*"
    rf"|{PRICE_LABEL}){AMOUNT}",
    re.IGNORECASE,
)


def remove_price(caption):

    head, marker, tail = caption.partition(
        "📞 Тел. (Viber)"
    )

    result = []

    for line in head.splitlines():

        bold = (
            line.startswith("<b>")
            and line.endswith("</b>")
        )

        raw = line[3:-4] if bold else line

        raw = re.sub(
            r"\b((?:19|20)\d{2})\s+"
            r"([$€₴])(?=\s*\d)",
            r"\1 | \2",
            raw,
        )

        if not PRICE_PATTERN.search(raw):
            result.append(line)
            continue

        clean = PRICE_PATTERN.sub(
            "",
            raw,
        ).strip(" \t|•:–—-,💰💵💲️")

        clean = re.sub(
            r"^(?:ціна|вартість|price)"
            r"\s*[:=—–-]?\s*$",
            "",
            clean,
            flags=re.IGNORECASE,
        )

        if not clean:
            continue

        if re.fullmatch(
            r"[\W_]*(?:торг|договірна)?[\W_]*",
            clean,
            re.IGNORECASE,
        ):
            continue

        if bold:
            result.append(f"<b>{clean}</b>")
        else:
            result.append(clean)

    top = re.sub(
        r"\n{3,}",
        "\n\n",
        "\n".join(result).strip(),
    )

    if marker:

        return (
            top
            + ("\n\n" if top else "")
            + marker
            + tail
        ).strip()

    return top


# =========================================================
# ПЕРЕНЕСЕННЯ У ПРОДАНІ
# =========================================================

def archive_history(record):

    url = record.get("history_url")

    if not url:

        url = (
            f"https://t.me/"
            f"{HISTORY_USERNAME}/"
            f"{record['topic']}"
        )

    return sold_keyboard(url)


def archive_keys(rows):

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                label,
                callback_data="archive:" + action,
            )
        ]
        for label, action in rows
    ])


async def archive_menu(
    message,
    bot,
    page=0,
):

    data = await load_preps(bot)

    items = [
        (key, record)
        for key, record in listing_records(data).items()
        if re.fullmatch(r"s_\d+", key)
        and not record.get("archive_done")
    ]

    items.sort(
        key=lambda pair: pair[1]["message"],
        reverse=True,
    )

    page = max(
        0,
        min(page, (len(items) - 1) // 10),
    )

    rows = []

    for key, record in items[
        page * 10:page * 10 + 10
    ]:

        if record.get("archive_id"):
            prefix = "🔄 Видалити оригінал"
        else:
            prefix = "🚘"

        name = record["name"][:38]

        rows.append((
            f"{prefix} {name} №{record['message']}",
            f"view:{key}",
        ))

    if page > 0:
        rows.append((
            "⬅️ Назад",
            f"page:{page - 1}",
        ))

    if len(items) > (page + 1) * 10:
        rows.append((
            "Далі ➡️",
            f"page:{page + 1}",
        ))

    rows.append((
        "❌ Скасувати",
        "cancel",
    ))

    await message.reply_text(
        "🚘 Обери проданий автомобіль.\n\n"
        "Якщо автомобіля немає у списку, "
        "перешли сюди його оголошення "
        "з основного каналу, "
        "не приховуючи автора.",
        reply_markup=archive_keys(rows),
    )


async def archive_preview(
    message,
    bot,
    key,
    record,
):

    if record.get("archive_id"):

        await message.reply_text(
            "Авто вже опубліковане у проданих.\n\n"
            "Повторити видалення оригіналу?",
            reply_markup=archive_keys([
                (
                    "✅ Видалити оригінал",
                    f"go:{key}",
                ),
                (
                    "❌ Скасувати",
                    "cancel",
                ),
            ]),
        )
        return

    caption = remove_price(
        record["caption"]
    )

    if not caption:
        raise RuntimeError(
            "Порожній опис автомобіля."
        )

    kind = record["kind"]

    send = (
        bot.send_video
        if kind == "video"
        else bot.send_photo
    )

    await send(
        chat_id=message.chat_id,
        **{kind: record["file"]},
        caption=caption,
        parse_mode="HTML",
        reply_markup=archive_history(record),
    )

    link = telegram_post_url(
        CHANNEL_ID,
        record["message"],
    )

    await message.reply_text(
        "👆 Так виглядатиме оголошення "
        "у проданих.\n\n"
        "Перевір, чи прибрано ціну.\n\n"
        "Перенести автомобіль у продані "
        "та видалити оригінал?\n\n"
        f"{link or ''}",
        reply_markup=archive_keys([
            (
                "✅ Так, перенести",
                f"go:{key}:{record['message']}",
            ),
            (
                "❌ Скасувати",
                "cancel",
            ),
        ]),
    )


async def archive_move(bot, data, record):

    source = await bot.get_chat(CHANNEL_ID)

    target = await bot.get_chat(
        SOLD_CHANNEL_ID
    )

    if (
        source.type != "channel"
        or target.type != "channel"
        or source.id != record["chat"]
        or source.id == target.id
    ):
        return (
            "⚠️ Неправильні налаштування каналів."
        )

    if record.get("archive_done"):
        return "Авто вже перенесено."

    if not record.get("archive_id"):

        caption = remove_price(
            record["caption"]
        )

        if not caption:
            return "Опис порожній. Перенесення зупинено."

        kind = record["kind"]

        send = (
            bot.send_video
            if kind == "video"
            else bot.send_photo
        )

        posted = await send(
            chat_id=target.id,
            **{kind: record["file"]},
            caption=caption,
            parse_mode="HTML",
            reply_markup=archive_history(record),
        )

        record["archive_id"] = posted.message_id
        record["archive_chat"] = target.id

        try:

            await save_preps(bot, data)

        except Exception:

            log.exception(
                "Помилка запису перенесення."
            )

            return (
                "⚠️ Авто опубліковане у проданих, "
                "але база не підтвердила запис.\n\n"
                "Оригінал залишився. "
                "Перевір обидва канали перед повтором."
            )

    if record.get("archive_chat") != target.id:

        return (
            "⚠️ Канал проданих змінився. "
            "Оригінал збережено."
        )

    try:

        await delete_channel_post(
            bot,
            CHANNEL_ID,
            record["chat"],
            record["message"],
        )

    except Exception:

        log.exception(
            "Помилка видалення оригіналу."
        )

        return (
            "✅ Авто опубліковане у проданих.\n\n"
            "⚠️ Не вдалося видалити оригінал.\n"
            "Повтори через меню перенесення. "
            "Дублікат створюватися не буде."
        )

    record["archive_done"] = True

    try:
        await save_preps(bot, data)

    except Exception:
        return (
            "✅ Авто перенесено.\n"
            "⚠️ Статус видалення не записано в базу."
        )

    return (
        "✅ Автомобіль перенесено у продані.\n\n"
        "✅ Оригінал видалено.\n"
        "✅ Історія автомобіля збережена."
    )


async def archive_callback(update, context):

    q = update.callback_query

    if (
        q.from_user.id not in ADMIN_IDS
        or update.effective_chat.type != "private"
    ):
        await q.answer("Немає доступу.")
        return

    await q.answer()

    parts = q.data.split(":")

    try:

        action = parts[1]

        if action == "cancel":

            await q.edit_message_text(
                "❌ Перенесення скасовано."
            )
            return

        if action == "page":

            await archive_menu(
                q.message,
                context.bot,
                int(parts[2]),
            )
            return

        data = await load_preps(context.bot)

        key = parts[2]

        record = listing_records(data).get(key)

        if not record or record.get("archive_done"):

            await q.message.reply_text(
                "Автомобіль уже неактивний."
            )
            return

        if action == "view":

            await archive_preview(
                q.message,
                context.bot,
                key,
                record,
            )
            return

        if action == "go":

            if (
                not record.get("archive_id")
                and parts[3:] != [
                    str(record["message"])
                ]
            ):
                await q.message.reply_text(
                    "Відкрий оголошення повторно."
                )
                return

            await q.edit_message_text(
                "⏳ Переношу автомобіль у продані..."
            )

            result = await archive_move(
                context.bot,
                data,
                record,
            )

            await q.message.reply_text(
                result,
                reply_markup=MAIN_KEYBOARD,
            )

    except Exception as e:

        log.exception(
            "Помилка перенесення."
        )

        await q.message.reply_text(
            f"❌ Помилка: {e}\n\n"
            "Перед повтором перевір обидва канали.",
            reply_markup=MAIN_KEYBOARD,
        )


# =========================================================
# ПЕРЕНЕСЕННЯ СТАРИХ ОГОЛОШЕНЬ
# =========================================================

async def archive_forward(message, bot):

    origin = getattr(
        message,
        "forward_origin",
        None,
    )

    chat = (
        getattr(origin, "chat", None)
        or getattr(
            message,
            "forward_from_chat",
            None,
        )
    )

    mid = (
        getattr(origin, "message_id", None)
        or getattr(
            message,
            "forward_from_message_id",
            None,
        )
    )

    if not chat or not mid:
        return False

    source = await bot.get_chat(CHANNEL_ID)

    if chat.id != source.id:
        return False

    data = await load_preps(bot)
    records = listing_records(data)

    for key, record in records.items():

        if (
            key.startswith("s_")
            and record["chat"] == chat.id
            and record["message"] == mid
        ):

            if record.get("archive_done"):

                await message.reply_text(
                    "Це авто вже у проданих."
                )

            else:

                await archive_preview(
                    message,
                    bot,
                    key,
                    record,
                )

            return True

    buttons = (
        message.reply_markup.inline_keyboard
        if message.reply_markup
        else []
    )

    match = None

    for row in buttons:

        for button in row:

            match = re.fullmatch(
                rf"https://t\.me/"
                rf"{re.escape(HISTORY_USERNAME)}"
                rf"/(\d+)/?",
                button.url or "",
                re.IGNORECASE,
            )

            if match:
                break

        if match:
            break

    if not match or not message.caption:

        await message.reply_text(
            "Не вдалося знайти опис або "
            "кнопку історії.\n"
            "Нічого не перенесено."
        )
        return True

    topic_id = int(match.group(1))
    key = f"s_{topic_id}"

    if key in records:

        await message.reply_text(
            "Історія вже прив'язана "
            "до іншого оголошення."
        )
        return True

    if message.video:

        kind = "video"
        file_id = message.video.file_id

    else:

        kind = "photo"
        file_id = message.photo[-1].file_id

    record = {
        "chat": chat.id,
        "message": mid,
        "kind": kind,
        "file": file_id,
        "caption": message.caption_html,
        "parse_mode": "HTML",
        "name": make_topic_name(message.caption),
        "topic": topic_id,
        "history_url": (
            f"https://t.me/"
            f"{HISTORY_USERNAME}/{topic_id}"
        ),
    }

    records[key] = record

    await save_preps(bot, data)

    await archive_preview(
        message,
        bot,
        key,
        record,
    )

    return True


# =========================================================
# ПРИВАТНІ ПОВІДОМЛЕННЯ КЛІЄНТІВ
# =========================================================

async def show_listing(
    bot,
    recipient,
    record,
    forward=True,
):

    try:

        if forward:

            return await bot.forward_message(
                chat_id=recipient,
                from_chat_id=record["chat"],
                message_id=record["message"],
            )

        return await bot.copy_message(
            chat_id=recipient,
            from_chat_id=record["chat"],
            message_id=record["message"],
        )

    except TelegramError:

        kind = record["kind"]

        send = (
            bot.send_video
            if kind == "video"
            else bot.send_photo
        )

        return await send(
            chat_id=recipient,
            **{kind: record["file"]},
            caption=record["caption"],
            parse_mode=record.get("parse_mode"),
        )


async def start_customer(
    update,
    context,
    token,
):

    user = update.effective_user

    if user.id in ADMIN_IDS:

        await update.message.reply_text(
            "Для перевірки листування "
            "використай інший Telegram-акаунт.",
            reply_markup=MAIN_KEYBOARD,
        )
        return

    try:

        inbox_admin()

        data = await load_preps(context.bot)

        record = listing_records(data).get(token)

        if not record or record.get("archive_id"):

            await update.message.reply_text(
                "Це оголошення вже неактивне."
            )
            return

        customer_records(data)[str(user.id)] = token

        await save_preps(context.bot, data)

        await show_listing(
            context.bot,
            user.id,
            record,
            forward=False,
        )

        await update.message.reply_text(
            "Вітаємо! Напишіть своє запитання "
            "щодо цього автомобіля.",
            reply_markup=ReplyKeyboardRemove(),
        )

    except Exception:

        log.exception(
            "Помилка відкриття звернення."
        )

        await update.message.reply_text(
            "Не вдалося відкрити звернення. "
            "Спробуйте пізніше."
        )


async def customer_message(update, context):

    user = update.effective_user
    message = update.message

    try:

        data = await load_preps(context.bot)

        token = customer_records(data).get(
            str(user.id)
        )

        record = listing_records(data).get(token)

        if not record:

            await message.reply_text(
                "Виберіть автомобіль у каналі "
                "та натисніть «💬 НАПИСАТИ НАМ»."
            )
            return

        recipient = inbox_admin()

        await show_listing(
            context.bot,
            recipient,
            record,
        )

        name = user.full_name

        if user.username:
            name += f" (@{user.username})"

        header = (
            "🔔 НОВЕ ЗВЕРНЕННЯ КЛІЄНТА\n\n"
            f"👤 {name}\n"
        )

        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(
                    "💬 ВІДПОВІСТИ КЛІЄНТУ",
                    callback_data=(
                        f"inbox:{user.id}:{token}"
                    ),
                )
            ]
        ])

        if (
            message.text
            and len(
                (header + "\n💬 " + message.text)
                .encode("utf-16-le")
            ) // 2 <= 4096
        ):

            await context.bot.send_message(
                chat_id=recipient,
                text=header + "\n💬 " + message.text,
                reply_markup=keyboard,
            )

        else:

            await context.bot.send_message(
                chat_id=recipient,
                text=(
                    header
                    + "\n📎 Повідомлення клієнта нижче."
                ),
                reply_markup=keyboard,
            )

            await context.bot.copy_message(
                chat_id=recipient,
                from_chat_id=user.id,
                message_id=message.message_id,
            )

        await message.reply_text(
            "✅ Ваше повідомлення надіслано."
        )

    except Exception:

        log.exception(
            "Помилка звернення клієнта."
        )

        await message.reply_text(
            "Не вдалося підтвердити надсилання. "
            "Спробуйте пізніше."
        )


async def inbox_reply(update, context):

    q = update.callback_query

    if (
        q.from_user.id not in ADMIN_IDS
        or update.effective_chat.type != "private"
    ):
        await q.answer("Немає доступу.")
        return

    await q.answer()

    _, customer, token = q.data.split(":")

    try:

        data = await load_preps(context.bot)
        record = listing_records(data).get(token)

        if not record:

            await q.message.reply_text(
                "Оголошення не знайдено."
            )
            return

        await q.message.reply_text(
            f"Відповідь щодо {record['name']}.\n"
            "Напиши відповідь на це повідомлення.\n\n"
            f"YBA_REPLY:{customer}:{token}",
            reply_markup=ForceReply(
                selective=True,
                input_field_placeholder=(
                    "Напиши відповідь клієнту"
                ),
            ),
        )

    except Exception:

        await q.message.reply_text(
            "Не вдалося відкрити відповідь."
        )


async def handle_admin_reply(update, context):

    message = update.message
    original = message.reply_to_message

    if (
        not original
        or not original.from_user
        or original.from_user.id != context.bot.id
    ):
        return False

    match = re.search(
        r"\nYBA_REPLY:([0-9]+):([ps]_[0-9]+)$",
        original.text or "",
    )

    if not match:
        return False

    customer, token = match.groups()

    try:

        data = await load_preps(context.bot)
        record = listing_records(data).get(token)

        if not record:
            raise RuntimeError(
                "Оголошення не знайдено."
            )

        prefix = (
            f"🚘 Your Best Auto — "
            f"{record['name']}\n\n"
        )

        if (
            message.text
            and len(
                (prefix + message.text)
                .encode("utf-16-le")
            ) // 2 <= 4096
        ):

            await context.bot.send_message(
                chat_id=int(customer),
                text=prefix + message.text,
            )

        else:

            await context.bot.send_message(
                chat_id=int(customer),
                text=prefix.rstrip(),
            )

            await context.bot.copy_message(
                chat_id=int(customer),
                from_chat_id=message.chat_id,
                message_id=message.message_id,
            )

        await message.reply_text(
            "✅ Відповідь надіслано клієнту.",
            reply_markup=MAIN_KEYBOARD,
        )

    except Exception:

        log.exception(
            "Помилка відповіді клієнту."
        )

        await message.reply_text(
            "❌ Не вдалося надіслати відповідь."
        )

    return True


# =========================================================
# КОМАНДА START
# =========================================================

async def start(update, context):

    if update.effective_chat.type != "private":
        return

    if (
        context.args
        and re.fullmatch(
            r"[ps]_[0-9]+",
            context.args[0],
        )
    ):

        await start_customer(
            update,
            context,
            context.args[0],
        )
        return

    user_id = update.effective_user.id

    if user_id not in ADMIN_IDS:

        await update.message.reply_text(
            "🚘 Your Best Auto\n\n"
            "Виберіть автомобіль у каналі "
            "та натисніть «💬 НАПИСАТИ НАМ».",
            reply_markup=ReplyKeyboardRemove(),
        )
        return

    cancel_session(user_id)

    await update.message.reply_text(
        "🚘 Your Best Auto\n\n"
        "Оберіть потрібну дію 👇",
        reply_markup=MAIN_KEYBOARD,
    )


# =========================================================
# ОБРОБКА ТЕКСТУ
# =========================================================

async def text_handler(update, context):

    if (
        not update.message
        or not update.effective_user
        or update.effective_chat.type != "private"
    ):
        return

    user_id = update.effective_user.id
    message = update.message

    if user_id not in ADMIN_IDS:

        await customer_message(update, context)
        return

    if await handle_admin_reply(update, context):
        return

    text = (message.text or "").strip()

    if text == "✅ Перенести у продані":

        cancel_session(user_id)

        try:

            await archive_menu(
                message,
                context.bot,
            )

        except Exception as e:

            await message.reply_text(
                f"❌ Помилка завантаження авто: {e}"
            )

        return

    if text == "📋 Авто у підготовці":

        try:

            await show_preparation(
                message,
                context.bot,
            )

        except Exception as e:

            await message.reply_text(
                f"❌ Помилка: {e}"
            )

        return

    if text == "🚧 Нове авто у підготовці":

        new_session(user_id, "prep")

        await message.reply_text(
            "🚧 Надішли головне фото або відео "
            "з описом підготовки автомобіля.\n\n"
            "Потім додай інші матеріали.",
            reply_markup=CREATE_KEYBOARD,
        )
        return

    if text == "🚘 Нове оголошення":

        new_session(user_id)

        await message.reply_text(
            "📸 Надішли головне фото або відео "
            "разом із текстом оголошення.\n\n"
            "Перший рядок і рядок із ціною "
            "будуть жирними.\n\n"
            "Телефон, кредит, розташування, "
            "TikTok і кнопки бот додасть сам.",
            reply_markup=CREATE_KEYBOARD,
        )
        return

    if text == "❌ Скасувати":

        cancel_session(user_id)

        await message.reply_text(
            "❌ Скасовано.",
            reply_markup=MAIN_KEYBOARD,
        )
        return

    if text == "🚀 Опублікувати":

        session = sessions.get(user_id)

        if not session:

            await message.reply_text(
                "Спочатку створи оголошення.",
                reply_markup=MAIN_KEYBOARD,
            )
            return

        if not session["media"]:

            await message.reply_text(
                "Спочатку додай фото або відео."
            )
            return

        if (
            not session["caption"]
            and session["mode"] != "add"
        ):

            await message.reply_text(
                "Додай опис до головного медіафайлу."
            )
            return

        await message.reply_text(
            "⏳ Публікую матеріали..."
        )

        try:

            result = await publish_listing(
                context,
                session,
            )

            cancel_session(user_id)

            await message.reply_text(
                result,
                reply_markup=MAIN_KEYBOARD,
            )

        except Exception as e:

            log.exception(
                "Помилка публікації."
            )

            await message.reply_text(
                f"❌ Помилка публікації:\n{e}\n\n"
                "Перед повтором перевір канал.",
                reply_markup=CREATE_KEYBOARD,
            )

        return

    if user_id in sessions:

        await message.reply_text(
            "Текст потрібно додати в підпис "
            "до головного фото або відео.",
            reply_markup=CREATE_KEYBOARD,
        )

    else:

        await message.reply_text(
            "Обери потрібну дію.",
            reply_markup=MAIN_KEYBOARD,
        )


# =========================================================
# ОБРОБКА ФОТО ТА ВІДЕО
# =========================================================

async def media_handler(update, context):

    if (
        not update.message
        or not update.effective_user
        or update.effective_chat.type != "private"
    ):
        return

    message = update.message
    user_id = update.effective_user.id

    if user_id not in ADMIN_IDS:

        await customer_message(update, context)
        return

    if await handle_admin_reply(update, context):
        return

    session = sessions.get(user_id)

    if not session:

        try:

            if await archive_forward(
                message,
                context.bot,
            ):
                return

        except Exception as e:

            await message.reply_text(
                f"❌ Помилка перенесення: {e}"
            )
            return

        await message.reply_text(
            "Спочатку обери потрібну дію.",
            reply_markup=MAIN_KEYBOARD,
        )
        return

    if session.get("history_uploaded"):

        await message.reply_text(
            "Завантаження вже завершене. "
            "Перевір публікацію."
        )
        return

    if len(session["media"]) >= MAX_MEDIA:

        await message.reply_text(
            f"⚠️ Максимум {MAX_MEDIA} файлів."
        )
        return

    if message.photo:

        kind = "photo"
        file_id = message.photo[-1].file_id

    elif message.video:

        kind = "video"
        file_id = message.video.file_id

    else:
        return

    if not session["media"]:

        caption = message.caption or ""

        if (
            not caption.strip()
            and session["mode"] != "add"
        ):

            await message.reply_text(
                "⚠️ До головного фото або відео "
                "потрібно додати опис.",
                reply_markup=CREATE_KEYBOARD,
            )
            return

        session["caption"] = caption
        session["media"].append((kind, file_id))

        await message.reply_text(
            "✅ Головний матеріал додано.\n\n"
            "Тепер надсилай додаткові фото та відео.\n\n"
            "Коли все готово, натисни "
            "«🚀 Опублікувати».",
            reply_markup=CREATE_KEYBOARD,
        )
        return

    session["media"].append((kind, file_id))

    count = len(session["media"])

    await message.reply_text(
        f"✅ Додано {count}/{MAX_MEDIA}",
        reply_markup=CREATE_KEYBOARD,
    )


async def other_message(update, context):

    if (
        not update.message
        or not update.effective_user
        or update.effective_chat.type != "private"
    ):
        return

    if update.effective_user.id in ADMIN_IDS:

        await handle_admin_reply(
            update,
            context,
        )

    else:

        await customer_message(
            update,
            context,
        )


# =========================================================
# ПОВТОРНЕ ВИДАЛЕННЯ
# =========================================================

async def retrydelete(update, context):

    if (
        update.effective_user.id not in ADMIN_IDS
        or update.effective_chat.type != "private"
    ):
        return

    try:

        data = await load_preps(context.bot)

        removed = 0
        failed = 0

        for key, item in data.items():

            if not key.isdigit():
                continue

            if not item.get("sold_post"):
                continue

            if not item.get("prep_delete_pending"):
                continue

            try:

                await delete_channel_post(
                    context.bot,
                    PREP_CHANNEL_ID,
                    item["prep_chat"],
                    item["prep_message"],
                )

                item["prep_delete_pending"] = False

                await save_preps(
                    context.bot,
                    data,
                )

                removed += 1

            except Exception:

                failed += 1

                log.exception(
                    "Помилка повторного видалення."
                )

        await update.message.reply_text(
            f"✅ Видалено: {removed}\n"
            f"❌ Не вдалося: {failed}"
        )

    except Exception as e:

        await update.message.reply_text(
            f"❌ Помилка: {e}"
        )


# =========================================================
# ЗАКРІПЛЕНІ КНОПКИ
# =========================================================

async def updatepin(update, context):

    if (
        update.effective_user.id not in ADMIN_IDS
        or update.effective_chat.type != "private"
    ):
        return

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "🚙 Готуємо до продажу",
                url="https://t.me/yourbestauto_prepare",
                api_kwargs={
                    "style": "primary"
                },
            )
        ],
        [
            InlineKeyboardButton(
                "🤝 Продані автомобілі",
                url="https://t.me/YourBestAuto_SoldCars",
                api_kwargs={
                    "style": "success"
                },
            )
        ],
    ])

    try:

        await context.bot.edit_message_reply_markup(
            chat_id="@yourbestauto1",
            message_id=401,
            reply_markup=keyboard,
        )

        await update.message.reply_text(
            "✅ Кнопки оновлено."
        )

    except Exception as e:

        await update.message.reply_text(
            f"❌ Помилка: {e}"
        )


async def chatid(update, context):

    if update.message:

        await update.message.reply_text(
            f"Chat ID: {update.effective_chat.id}"
        )


# =========================================================
# ЗАПУСК БОТА
# =========================================================

def main():

    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN is empty"
        )

    threading.Thread(
        target=run_web_server,
        daemon=True,
    ).start()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .concurrent_updates(False)
        .build()
    )

    app.add_handler(
        CommandHandler(
            "start",
            start,
        )
    )

    app.add_handler(
        CommandHandler(
            "chatid",
            chatid,
        )
    )

    app.add_handler(
        CommandHandler(
            "initdb",
            initdb,
        )
    )

    app.add_handler(
        CommandHandler(
            "updatepin",
            updatepin,
        )
    )

    app.add_handler(
        CommandHandler(
            "retrydelete",
            retrydelete,
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            archive_callback,
            pattern=r"^archive:",
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            prep_callback,
            pattern=r"^prep:(add|sale):[0-9]+$",
        )
    )

    app.add_handler(
        CallbackQueryHandler(
            inbox_reply,
            pattern=r"^inbox:[0-9]+:[ps]_[0-9]+$",
        )
    )

    app.add_handler(
        MessageHandler(
            filters.PHOTO
            | filters.VIDEO,
            media_handler,
        )
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT
            & ~filters.COMMAND,
            text_handler,
        )
    )

    app.add_handler(
        MessageHandler(
            (
                filters.VOICE
                | filters.VIDEO_NOTE
                | filters.Document.ALL
                | filters.AUDIO
                | filters.Sticker.ALL
            )
            & ~filters.COMMAND,
            other_message,
        )
    )

    log.info(
        "Your Best Auto Bot started"
    )

    app.run_polling(
        allowed_updates=Update.ALL_TYPES
    )


if __name__ == "__main__":
    main()
