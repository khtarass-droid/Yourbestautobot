import os
import json
import re
import html
import asyncio
import logging
import threading

from io import BytesIO
from collections import Counter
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
    filters,
)

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)

logging.getLogger("httpx").setLevel(logging.WARNING)

log = logging.getLogger("YourBestAuto")


# =========================================================
# НАЛАШТУВАННЯ
# =========================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "")

CHANNEL_ID = os.getenv(
    "CHANNEL_ID",
    "@yourbestauto1",
)

HISTORY_CHAT_ID = os.getenv(
    "HISTORY_CHAT_ID",
    "@YourBestAuto_history",
)

HISTORY_USERNAME = os.getenv(
    "HISTORY_USERNAME",
    "YourBestAuto_history",
).lstrip("@")

PREP_CHANNEL_ID = os.getenv(
    "PREP_CHANNEL_ID",
    "@yourbestauto_prepare",
)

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

SALE_SCAN_LIMIT = 434
PREP_SCAN_LIMIT = 13

sessions = {}


# =========================================================
# КЛАВІАТУРА
# =========================================================

MAIN_KEYBOARD = ReplyKeyboardMarkup(
    [
        ["🚘 Нове оголошення"],
        ["🚧 Нове авто у підготовці"],
        ["📋 Авто у підготовці"],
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
# АДМІНІСТРАТОР
# =========================================================

def is_admin(update):
    return bool(
        update.effective_user
        and update.effective_chat
        and update.effective_chat.type == "private"
        and update.effective_user.id in ADMIN_IDS
    )


def inbox_admin():
    if INBOX_ADMIN_ID:
        recipient = int(INBOX_ADMIN_ID)

        if recipient in ADMIN_IDS:
            return recipient

        raise RuntimeError(
            "Перевір INBOX_ADMIN_ID."
        )

    if len(ADMIN_IDS) == 1:
        return next(iter(ADMIN_IDS))

    raise RuntimeError(
        "Налаштуй INBOX_ADMIN_ID у Render."
    )


# =========================================================
# БАЗА ДАНИХ
# =========================================================

async def load_preps(bot):
    if not DB_CHANNEL_ID:
        raise RuntimeError(
            "Перевір DB_CHANNEL_ID."
        )

    chat = await bot.get_chat(DB_CHANNEL_ID)

    pinned = chat.pinned_message

    if not pinned:
        raise RuntimeError(
            "База не закріплена."
        )

    if pinned.caption != DB_MARKER or not pinned.document:
        raise RuntimeError(
            "Неправильне повідомлення бази."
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
            "Помилка структури бази."
        )

    return data


async def save_preps(bot, data):
    chat = await bot.get_chat(DB_CHANNEL_ID)

    pinned = chat.pinned_message

    if not pinned or not pinned.document:
        raise RuntimeError(
            "База недоступна."
        )

    if pinned.caption != DB_MARKER:
        raise RuntimeError(
            "Збереження скасовано."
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
        read_timeout=30,
        write_timeout=30,
        connect_timeout=30,
    )


async def initdb(update, context):
    if not is_admin(update):
        return

    bot = context.bot

    try:
        chat = await bot.get_chat(DB_CHANNEL_ID)

        if chat.pinned_message:
            await load_preps(bot)

            await update.message.reply_text(
                "✅ База вже існує. Дані збережено."
            )
            return

        if context.args != ["NEW"]:
            await update.message.reply_text(
                "Для нової порожньої бази /initdb NEW"
            )
            return

        msg = await bot.send_document(
            DB_CHANNEL_ID,
            InputFile(
                BytesIO(b"{}"),
                filename="preparation.json",
            ),
            caption=DB_MARKER,
        )

        await bot.pin_chat_message(
            DB_CHANNEL_ID,
            msg.message_id,
            disable_notification=True,
        )

        await load_preps(bot)

        await update.message.reply_text(
            "✅ База створена."
        )

    except Exception as e:
        log.exception("Database error")

        await update.message.reply_text(
            f"❌ {e}"
        )


# =========================================================
# WEB SERVER RENDER
# =========================================================

class HealthHandler(BaseHTTPRequestHandler):

    def do_GET(self):
        self.send_response(200)

        self.send_header(
            "Content-type",
            "text/plain",
        )

        self.end_headers()

        self.wfile.write(
            b"Your Best Auto Bot is running"
        )

    def log_message(self, format, *args):
        return


def run_web_server():
    port = int(
        os.getenv("PORT", "10000")
    )

    server = HTTPServer(
        ("0.0.0.0", port),
        HealthHandler,
    )

    server.serve_forever()


# =========================================================
# ФОРМАТУВАННЯ ОГОЛОШЕНЬ
# =========================================================

def format_user_caption(caption):
    lines = []

    first = True

    for line in caption.splitlines():
        clean = line.strip()

        if not clean:
            lines.append("")
            continue

        escaped = html.escape(clean)

        if first or "$" in clean:
            lines.append(
                f"<b>{escaped}</b>"
            )
        else:
            lines.append(escaped)

        first = False

    return "\n".join(lines).strip()


def build_caption(caption):
    top = format_user_caption(caption)

    bottom = (
        f'📞 Тел. (Viber): '
        f'<a href="tel:{PHONE_LINK}">'
        f'<b>{PHONE}</b></a>'
        f' - <b>{SELLER_NAME}</b>\n\n'
        f'🏦 <a href="{CREDIT_URL}">КРЕДИТ</a>\n'
        f'📍 <a href="{LOCATION_URL}">'
        f'РОЗТАШУВАННЯ</a>\n'
        f'🎵 <a href="{TIKTOK_URL}">TIKTOK</a>\n\n'
        f'📸 Фото авто, відео, яким воно приїхало, '
        f'а також відео виявлення та усунення '
        f'несправностей — <b>кнопка нижче 👇</b>'
    )

    return top + "\n\n" + bottom


def make_topic_name(caption):
    lines = [
        x.strip()
        for x in caption.splitlines()
        if x.strip()
    ]

    if not lines:
        return "Автомобіль"

    return lines[0][:120]


# =========================================================
# ІСТОРІЯ АВТОМОБІЛЯ
# =========================================================

async def create_history_topic(context, caption):
    name = make_topic_name(caption)

    topic = await context.bot.create_forum_topic(
        chat_id=HISTORY_CHAT_ID,
        name=name,
    )

    topic_id = topic.message_thread_id

    return {
        "topic_id": topic_id,
        "topic_name": name,
        "history_url": (
            f"https://t.me/{HISTORY_USERNAME}/{topic_id}"
        ),
    }


async def send_single_media_to_topic(
    context,
    topic_id,
    media_item,
):
    kind, file_id = media_item

    if kind == "photo":
        await context.bot.send_photo(
            chat_id=HISTORY_CHAT_ID,
            photo=file_id,
            message_thread_id=topic_id,
        )

    elif kind == "video":
        await context.bot.send_video(
            chat_id=HISTORY_CHAT_ID,
            video=file_id,
            message_thread_id=topic_id,
        )


async def upload_media_to_topic(
    context,
    topic_id,
    media,
):
    index = 0

    while index < len(media):
        remaining = len(media) - index

        if remaining == 1:
            await send_single_media_to_topic(
                context,
                topic_id,
                media[index],
            )

            index += 1

            await asyncio.sleep(0.5)

            continue

        batch = media[
            index:index + min(10, remaining)
        ]

        group = []

        for kind, file_id in batch:
            if kind == "photo":
                group.append(
                    InputMediaPhoto(media=file_id)
                )

            elif kind == "video":
                group.append(
                    InputMediaVideo(media=file_id)
                )

        if group:
            await context.bot.send_media_group(
                chat_id=HISTORY_CHAT_ID,
                message_thread_id=topic_id,
                media=group,
                read_timeout=60,
                write_timeout=60,
            )

        index += len(batch)

        await asyncio.sleep(1)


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

    contact_url = (
        f"https://t.me/{me.username}?start={token}"
    )

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    HISTORY_BUTTON_TEXT,
                    url=history_url,
                )
            ],
            [
                InlineKeyboardButton(
                    CONTACT_BUTTON_TEXT,
                    url=contact_url,
                )
            ],
        ]
    )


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
    listings = data.setdefault(
        "_listings",
        {},
    )

    listings[token] = {
        "chat": posted.chat_id,
        "message": posted.message_id,
        "kind": kind,
        "file": file_id,
        "caption": caption,
        "parse_mode": parse_mode,
        "name": topic["topic_name"],
        "topic": topic["topic_id"],
    }


# =========================================================
# ПУБЛІКАЦІЯ
# =========================================================

async def publish_listing(context, session):
    bot = context.bot

    data = await load_preps(bot)

    mode = session["mode"]

    media = session["media"]

    caption = session["caption"]

    inbox_admin()

    if mode in ("sale", "add"):
        key = session["prep_key"]

        item = data.get(key)

        if not item or item.get("sold_post"):
            raise RuntimeError(
                "Авто вже не у підготовці."
            )

        topic = item["topic"]

        if mode == "add":
            await upload_media_to_topic(
                context,
                topic["topic_id"],
                media,
            )

            return "✅ Матеріали додано до історії."

    elif mode in ("prep", "new"):
        topic = None

    else:
        raise RuntimeError(
            "Невідомий режим."
        )

    if mode == "prep":
        final_caption = (
            "🚧 АВТО У ПІДГОТОВЦІ\n\n"
            + caption
        )

        target = PREP_CHANNEL_ID

        parse_mode = None

    else:
        final_caption = build_caption(caption)

        target = CHANNEL_ID

        parse_mode = "HTML"

    if len(final_caption) > 1024:
        raise RuntimeError(
            "Скороти опис автомобіля."
        )

    if topic is None:
        topic = await create_history_topic(
            context,
            caption,
        )

    topic_id = topic["topic_id"]

    await upload_media_to_topic(
        context,
        topic_id,
        media,
    )

    if mode == "prep":
        token = f"p_{topic_id}"
    else:
        token = f"s_{topic_id}"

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

    posted = await send(
        chat_id=target,
        **{kind: file_id},
        caption=final_caption,
        parse_mode=parse_mode,
        reply_markup=keyboard,
        read_timeout=60,
        write_timeout=60,
    )

    session["published"] = True

    register_listing(
        data,
        token,
        posted,
        kind,
        file_id,
        final_caption,
        parse_mode,
        topic,
    )

    if mode == "prep":
        key = str(topic_id)

        data[key] = {
            "name": topic["topic_name"],
            "topic": topic,
            "prep_chat": posted.chat_id,
            "prep_message": posted.message_id,
        }

        await save_preps(bot, data)

        return (
            "✅ Авто опубліковано в підготовці."
        )

    if mode == "new":
        await save_preps(bot, data)

        return (
            "✅ Оголошення опубліковано.\n"
            "✅ Історію створено."
        )

    item["sold_post"] = posted.message_id

    item["prep_delete_pending"] = True

    await save_preps(bot, data)

    try:
        await delete_preparation_post(
            bot,
            item,
        )

    except Exception:
        log.exception("Preparation deletion failed")

        return (
            "✅ Авто виставлено на продаж.\n"
            "⚠️ Старий допис не вдалося видалити.\n"
            "Для повторної спроби /retrydelete"
        )

    item["prep_delete_pending"] = False

    try:
        await save_preps(bot, data)

    except Exception:
        log.exception("Deletion status save failed")

        return (
            "✅ Авто опубліковано.\n"
            "✅ Старий допис видалено.\n"
            "⚠️ Помилка запису статусу."
        )

    return (
        "✅ Авто виставлено на продаж.\n"
        "✅ Старий допис видалено.\n"
        "✅ Історію автомобіля збережено."
    )


# =========================================================
# TELETHON
# =========================================================

def create_telethon_client():
    from telethon import TelegramClient

    from telethon.sessions import MemorySession

    if not TELEGRAM_API_ID or not TELEGRAM_API_HASH:
        raise RuntimeError(
            "Не налаштовано Telegram API."
        )

    return TelegramClient(
        MemorySession(),
        int(TELEGRAM_API_ID),
        TELEGRAM_API_HASH,
    )


# =========================================================
# АВТОМАТИЧНЕ ВИДАЛЕННЯ
# =========================================================

async def delete_preparation_post(bot, item):
    chat_id = int(item["prep_chat"])

    message_id = int(item["prep_message"])

    chat = await bot.get_chat(
        PREP_CHANNEL_ID
    )

    if chat.id != chat_id:
        raise RuntimeError(
            "Неправильний канал підготовки."
        )

    if chat.type != "channel":
        raise RuntimeError(
            "Неправильний тип каналу."
        )

    if not item.get("sold_post"):
        raise RuntimeError(
            "Продаж ще не опублікований."
        )

    try:
        deleted = await bot.delete_message(
            chat_id=chat_id,
            message_id=message_id,
            read_timeout=30,
        )

        if deleted:
            return

    except TelegramError:
        log.warning("Trying Telethon deletion")

    from telethon import utils

    from telethon.tl.functions.channels import (
        DeleteMessagesRequest,
    )

    if not chat.username:
        raise RuntimeError(
            "Канал не має username."
        )

    client = create_telethon_client()

    try:
        await client.start(
            bot_token=BOT_TOKEN
        )

        peer = await client.get_input_entity(
            "@" + chat.username
        )

        if utils.get_peer_id(peer) != chat_id:
            raise RuntimeError(
                "ID каналу не збігається."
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

        if remaining is not None:
            if getattr(
                remaining,
                "message",
                None,
            ) is not None:
                raise RuntimeError(
                    "Допис залишився в каналі."
                )

    finally:
        await client.disconnect()


async def retrydelete(update, context):
    if not is_admin(update):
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
                await delete_preparation_post(
                    context.bot,
                    item,
                )

                item["prep_delete_pending"] = False

                await save_preps(
                    context.bot,
                    data,
                )

                removed += 1

            except Exception:
                failed += 1

                log.exception("Retry failed")

        await update.message.reply_text(
            f"✅ Видалено: {removed}\n"
            f"❌ Не вдалося: {failed}"
        )

    except Exception as e:
        await update.message.reply_text(
            f"❌ {e}"
        )


# =========================================================
# ВІДНОВЛЕННЯ ОГОЛОШЕННЯ №434
# =========================================================

async def fix434(update, context):
    if not is_admin(update):
        return

    bot = context.bot

    msg = update.message

    await msg.reply_text(
        "⏳ Відновлюю оголошення №434..."
    )

    client = None

    try:
        from telethon import utils

        data = await load_preps(bot)

        client = create_telethon_client()

        await client.start(
            bot_token=BOT_TOKEN
        )

        peer = await client.get_input_entity(
            "@yourbestauto1"
        )

        chat = await bot.get_chat(
            CHANNEL_ID
        )

        if utils.get_peer_id(peer) != chat.id:
            raise RuntimeError(
                "Неправильний канал."
            )

        post = await client.get_messages(
            peer,
            ids=434,
        )

        if not post:
            raise RuntimeError(
                "Допис №434 відсутній."
            )

        token = None

        history_url = None

        me = await bot.get_me()

        for row in post.buttons or []:
            for button in row:
                url = button.url or ""

                match = re.fullmatch(
                    r"https://t\.me/"
                    + re.escape(me.username)
                    + r"\?start=(s_[0-9]+)",
                    url,
                    re.I,
                )

                if match:
                    token = match[1]

                if url.lower().startswith(
                    "https://t.me/"
                    + HISTORY_USERNAME.lower()
                    + "/"
                ):
                    history_url = url

        if not token or not history_url:
            raise RuntimeError(
                "Не знайдено потрібних кнопок."
            )

        topic_id = int(token[2:])

        history_id = history_url.rstrip("/").split("/")[-1]

        if history_id != str(topic_id):
            raise RuntimeError(
                "Ідентифікатори не збігаються."
            )

        listings = data.setdefault(
            "_listings",
            {},
        )

        old = listings.get(token)

        if old and (
            old.get("message") != 434
            or old.get("chat") != chat.id
        ):
            raise RuntimeError(
                "Цей ID належить іншому авто."
            )

        forwarded = await bot.forward_message(
            chat_id=update.effective_user.id,
            from_chat_id=chat.id,
            message_id=434,
            read_timeout=60,
            connect_timeout=30,
        )

        if forwarded.video:
            kind = "video"

            file_id = forwarded.video.file_id

        elif forwarded.photo:
            kind = "photo"

            file_id = forwarded.photo[-1].file_id

        else:
            raise RuntimeError(
                "Немає відео або фото."
            )

        record = {
            "chat": chat.id,
            "message": 434,
            "kind": kind,
            "file": file_id,
            "caption": forwarded.caption_html or "",
            "parse_mode": "HTML",
            "name": make_topic_name(
                forwarded.caption or ""
            ),
            "topic": topic_id,
        }

        if old != record:
            listings[token] = record

            await save_preps(
                bot,
                data,
            )

        check = await load_preps(bot)

        saved = check.get(
            "_listings",
            {},
        ).get(token)

        if saved != record:
            raise RuntimeError(
                "Запис не підтверджено."
            )

        await msg.reply_text(
            "✅ ОГОЛОШЕННЯ №434 ВІДНОВЛЕНО\n\n"
            f"🚘 {record['name']}\n"
            f"📂 ID історії: {topic_id}\n"
            f"🔗 ID прив'язки: {token}\n\n"
            "✅ Відео або фото знайдено.\n"
            "✅ Опис збережено.\n"
            "✅ Запис у базі перевірено."
        )

    except Exception as e:
        log.exception("Fix434 failed")

        await msg.reply_text(
            "❌ Помилка відновлення №434\n"
            f"{type(e).__name__}: {e}"
        )

    finally:
        if client is not None:
            await client.disconnect()


# =========================================================
# ПРИВАТНІ ЗВЕРНЕННЯ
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
                read_timeout=30,
            )

        return await bot.copy_message(
            chat_id=recipient,
            from_chat_id=record["chat"],
            message_id=record["message"],
            read_timeout=30,
        )

    except TelegramError:
        if not forward:
            raise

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
            read_timeout=30,
        )


async def start_customer(
    update,
    context,
    token,
):
    user = update.effective_user

    message = update.message

    try:
        inbox_admin()

        data = await load_preps(context.bot)

        listings = data.get(
            "_listings",
            {},
        )

        record = listings.get(token)

        if not record:
            await message.reply_text(
                "Оголошення не знайдено."
            )
            return

        if token.startswith("p_"):
            key = token[2:]

            item = data.get(key, {})

            if item.get("sold_post"):
                token = f"s_{key}"

                record = listings.get(token)

                if not record:
                    await message.reply_text(
                        "Авто вже переведено в продаж."
                    )
                    return

        await show_listing(
            context.bot,
            user.id,
            record,
            forward=False,
        )

        customers = data.setdefault(
            "_customers",
            {},
        )

        if customers.get(str(user.id)) != token:
            customers[str(user.id)] = token

            await save_preps(
                context.bot,
                data,
            )

        await message.reply_text(
            "Вітаємо у Your Best Auto! 🚘\n\n"
            "Напишіть своє запитання "
            "щодо цього автомобіля.",
            reply_markup=ReplyKeyboardRemove(),
        )

    except Exception:
        log.exception("Customer start failed")

        await message.reply_text(
            "Не вдалося відкрити звернення. "
            "Спробуйте пізніше."
        )


async def customer_message(update, context):
    user = update.effective_user

    message = update.message

    bot = context.bot

    try:
        data = await load_preps(bot)

        token = data.get(
            "_customers",
            {},
        ).get(str(user.id))

        record = data.get(
            "_listings",
            {},
        ).get(token)

        if not record:
            await message.reply_text(
                "Оберіть автомобіль у каналі "
                "та натисніть «💬 НАПИСАТИ НАМ»."
            )
            return

        recipient = inbox_admin()

        await show_listing(
            bot,
            recipient,
            record,
        )

        name = user.full_name

        if user.username:
            name += f" (@{user.username})"

        header = (
            "🔔 НОВЕ ЗВЕРНЕННЯ КЛІЄНТА\n\n"
            f"👤 {name}\n\n"
        )

        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "💬 ВІДПОВІСТИ КЛІЄНТУ",
                        callback_data=(
                            f"inbox:{user.id}:{token}"
                        ),
                    )
                ]
            ]
        )

        text = (
            header
            + "💬 "
            + (message.text or "")
        )

        if (
            message.text
            and len(text.encode("utf-16-le")) // 2
            <= 4096
        ):
            await bot.send_message(
                chat_id=recipient,
                text=text,
                reply_markup=keyboard,
            )

        else:
            await bot.send_message(
                chat_id=recipient,
                text=(
                    header
                    + "📎 Повідомлення нижче."
                ),
                reply_markup=keyboard,
            )

            await bot.copy_message(
                chat_id=recipient,
                from_chat_id=user.id,
                message_id=message.message_id,
            )

        await message.reply_text(
            "✅ Ваше повідомлення надіслано."
        )

    except Exception:
        log.exception("Customer message failed")

        await message.reply_text(
            "Не вдалося підтвердити надсилання."
        )


async def inbox_reply(update, context):
    q = update.callback_query

    if not is_admin(update):
        await q.answer(
            "Доступ обмежено",
            show_alert=True,
        )
        return

    _, customer, token = q.data.split(":")

    await q.answer()

    try:
        data = await load_preps(context.bot)

        record = data.get(
            "_listings",
            {},
        ).get(token)

        if not record:
            await q.message.reply_text(
                "Оголошення не знайдено."
            )
            return

        await q.message.reply_text(
            f"🚘 {record['name']}\n\n"
            "Напиши відповідь клієнту.\n\n"
            f"YBA_REPLY:{customer}:{token}",
            reply_markup=ForceReply(
                selective=True,
                input_field_placeholder=(
                    "Відповідь клієнту"
                ),
            ),
        )

    except Exception:
        log.exception("Reply opening failed")

        await q.message.reply_text(
            "Помилка відкриття відповіді."
        )


async def handle_admin_reply(update, context):
    message = update.message

    original = message.reply_to_message

    if not original or not original.from_user:
        return False

    if original.from_user.id != context.bot.id:
        return False

    match = re.fullmatch(
        r"🚘 [^\n]+\n\nНапиши відповідь клієнту\.\n\n"
        r"YBA_REPLY:([0-9]+):([ps]_[0-9]+)",
        original.text or "",
    )

    if not match:
        return False

    customer, token = match.groups()

    try:
        data = await load_preps(context.bot)

        record = data.get(
            "_listings",
            {},
        ).get(token)

        if not record:
            raise RuntimeError(
                "Оголошення відсутнє."
            )

        prefix = (
            f"🚘 Your Best Auto — "
            f"{record['name']}\n\n"
        )

        text = prefix + (message.text or "")

        if (
            message.text
            and len(text.encode("utf-16-le")) // 2
            <= 4096
        ):
            await context.bot.send_message(
                chat_id=int(customer),
                text=text,
            )

        else:
            await context.bot.send_message(
                chat_id=int(customer),
                text=prefix.strip(),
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
        log.exception("Admin reply failed")

        await message.reply_text(
            "❌ Не вдалося надіслати відповідь."
        )

    return True


# =========================================================
# АВТО У ПІДГОТОВЦІ
# =========================================================

async def reply_with_prep_card(
    message,
    bot,
    key,
    item,
):
    title = f"{item['name']} — №{key}"

    rows = [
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

    url = item.get("topic", {}).get(
        "history_url"
    )

    if url:
        rows.insert(
            0,
            [
                InlineKeyboardButton(
                    "📸 Фото та відео",
                    url=url,
                )
            ],
        )

    keyboard = InlineKeyboardMarkup(rows)

    try:
        await bot.copy_message(
            chat_id=message.chat_id,
            from_chat_id=item["prep_chat"],
            message_id=item["prep_message"],
            caption=title,
            reply_markup=keyboard,
            read_timeout=30,
        )

    except TelegramError:
        await message.reply_text(
            title,
            reply_markup=keyboard,
        )


async def prep_callback(update, context):
    q = update.callback_query

    if not is_admin(update):
        await q.answer(
            "Доступ обмежено",
            show_alert=True,
        )
        return

    _, mode, key = q.data.split(":")

    try:
        data = await load_preps(context.bot)

        item = data.get(key)

    except Exception:
        await q.answer(
            "База недоступна",
            show_alert=True,
        )
        return

    if not item or item.get("sold_post"):
        await q.answer(
            "Авто вже не у підготовці.",
            show_alert=True,
        )
        return

    await q.answer()

    sessions[q.from_user.id] = {
        "mode": mode,
        "prep_key": key,
        "media": [],
        "caption": "",
    }

    if mode == "sale":
        prompt = (
            "Надішли нове головне фото або відео "
            "з повним текстом продажу."
        )
    else:
        prompt = (
            "Надішли додаткові фото та відео."
        )

    await q.message.reply_text(
        f"{item['name']} — №{key}\n\n"
        f"{prompt}\n\n"
        "Потім натисни «🚀 Опублікувати».",
        reply_markup=CREATE_KEYBOARD,
    )


# =========================================================
# ПОШУК СТАРИХ ОГОЛОШЕНЬ
# =========================================================

def old_ad(m, tag, data):
    if not m:
        return

    if tag == "s" and m.id == 401:
        return

    if not (m.photo or m.video):
        return

    if not m.raw_text:
        return

    if m.fwd_from:
        return

    if re.search(
        r"продано|вже у продажу|вже в продажу",
        m.raw_text,
        re.I,
    ):
        return

    buttons = [
        button
        for row in (m.buttons or [])
        for button in row
    ]

    if len(buttons) != 1:
        return

    button = buttons[0]

    if "фото" not in button.text.lower():
        return

    if "відео" not in button.text.lower():
        return

    match = re.fullmatch(
        r"https://t\.me/"
        + re.escape(HISTORY_USERNAME)
        + r"/([1-9]\d*)/?",
        button.url or "",
        re.I,
    )

    if not match:
        return

    key = match[1]

    item = data.get(key, {})

    if tag == "p":
        if item.get("sold_post"):
            return

        if item.get("prep_message") != m.id:
            return

        if item.get("prep_chat") != m.chat_id:
            return

    token = tag + "_" + key

    old = data.get(
        "_listings",
        {},
    ).get(token)

    if old:
        if old["chat"] != m.chat_id:
            return

        if old["message"] != m.id:
            return

    return token, button.url


# =========================================================
# ОНОВЛЕННЯ КНОПОК
# =========================================================

async def updatebuttons(update, context):
    if not is_admin(update):
        return

    bot = context.bot

    message = update.message

    apply = context.args == ["apply"]

    if context.args and not apply:
        await message.reply_text(
            "Використай /updatebuttons"
        )
        return

    if apply and "buttons_preview" not in context.user_data:
        await message.reply_text(
            "Спочатку виконай /updatebuttons"
        )
        return

    await message.reply_text(
        "⏳ Перевіряю оголошення обох каналів..."
    )

    client = None

    try:
        from telethon import utils

        inbox_admin()

        data = await load_preps(bot)

        client = create_telethon_client()

        await client.start(
            bot_token=BOT_TOKEN
        )

        channels = [
            (
                "s",
                CHANNEL_ID,
                SALE_SCAN_LIMIT,
                "yourbestauto1",
            ),
            (
                "p",
                PREP_CHANNEL_ID,
                PREP_SCAN_LIMIT,
                "yourbestauto_prepare",
            ),
        ]

        found = []

        for tag, channel, limit, username in channels:
            chat = await bot.get_chat(channel)

            if (chat.username or "").lower() != username:
                raise RuntimeError(
                    "Неправильний канал."
                )

            peer = await client.get_input_entity(
                "@" + username
            )

            if utils.get_peer_id(peer) != chat.id:
                raise RuntimeError(
                    "Не збігається ID каналу."
                )

            for start_id in range(
                1,
                limit + 1,
                50,
            ):
                ids = list(
                    range(
                        start_id,
                        min(
                            start_id + 50,
                            limit + 1,
                        ),
                    )
                )

                messages = await client.get_messages(
                    peer,
                    ids=ids,
                )

                for m in messages:
                    result = old_ad(
                        m,
                        tag,
                        data,
                    )

                    if result:
                        token, url = result

                        found.append(
                            (
                                tag,
                                chat.id,
                                m.id,
                                token,
                                url,
                            )
                        )

                await asyncio.sleep(0.5)

        counts = Counter(
            x[3] for x in found
        )

        candidates = [
            x for x in found
            if counts[x[3]] == 1
        ]

        sale_count = sum(
            1
            for x in candidates
            if x[0] == "s"
        )

        prep_count = sum(
            1
            for x in candidates
            if x[0] == "p"
        )

        if not apply:
            context.user_data[
                "buttons_preview"
            ] = candidates

            report = (
                "📋 РЕЗУЛЬТАТ ПЕРЕВІРКИ\n\n"
                f"🚘 У продажу: {sale_count}\n"
                f"🚧 У підготовці: {prep_count}\n"
                f"Всього до оновлення: "
                f"{len(candidates)}\n"
                f"Пропущено неоднозначних: "
                f"{len(found) - len(candidates)}\n\n"
                "Жодних змін ще не внесено."
            )

            if candidates:
                report += (
                    "\n\nДля оновлення:\n"
                    "/updatebuttons apply"
                )

            await message.reply_text(report)

            return

        previous = context.user_data.pop(
            "buttons_preview",
            [],
        )

        if candidates != previous:
            await message.reply_text(
                "Список оголошень змінився. "
                "Повтори /updatebuttons"
            )
            return

        if not candidates:
            await message.reply_text(
                "Немає оголошень для оновлення."
            )
            return

        await message.reply_text(
            "⏳ Оновлюю кнопки оголошень..."
        )

        updated = 0

        errors = []

        for tag, chat_id, mid, token, url in candidates:
            try:
                keyboard = await listing_keyboard(
                    bot,
                    url,
                    token,
                )

                edited = await bot.edit_message_reply_markup(
                    chat_id=chat_id,
                    message_id=mid,
                    reply_markup=keyboard,
                    read_timeout=60,
                    write_timeout=30,
                    connect_timeout=30,
                )

            except TelegramError as e:
                errors.append(
                    f"{tag} №{mid}"
                )

                log.warning(
                    "Cannot edit post %s: %s",
                    mid,
                    e,
                )

                await asyncio.sleep(1.5)

                continue

            try:
                if edited.video:
                    kind = "video"

                    file_id = edited.video.file_id

                elif edited.photo:
                    kind = "photo"

                    file_id = edited.photo[-1].file_id

                else:
                    raise RuntimeError(
                        "Не вдалося отримати медіа."
                    )

                topic_id = int(token[2:])

                name = make_topic_name(
                    (edited.caption or "")
                    .replace(
                        "🚧 АВТО У ПІДГОТОВЦІ",
                        "",
                    )
                    .strip()
                )

                topic = {
                    "topic_name": name,
                    "topic_id": topic_id,
                    "history_url": url,
                }

                register_listing(
                    data,
                    token,
                    edited,
                    kind,
                    file_id,
                    edited.caption_html or "",
                    "HTML",
                    topic,
                )

                await save_preps(
                    bot,
                    data,
                )

                updated += 1

            except Exception:
                log.exception(
                    "Database update failed"
                )

                try:
                    await bot.edit_message_reply_markup(
                        chat_id=chat_id,
                        message_id=mid,
                        reply_markup=InlineKeyboardMarkup(
                            [
                                [
                                    InlineKeyboardButton(
                                        HISTORY_BUTTON_TEXT,
                                        url=url,
                                    )
                                ]
                            ]
                        ),
                        read_timeout=30,
                    )

                except TelegramError:
                    log.exception(
                        "Button rollback failed"
                    )

                await message.reply_text(
                    "⚠️ Помилка збереження бази.\n"
                    f"Перевір допис №{mid}.\n"
                    f"Оновлено: {updated}.\n"
                    "Оновлення зупинено."
                )

                return

            await asyncio.sleep(1.5)

        report = (
            "✅ ОНОВЛЕННЯ ЗАВЕРШЕНО\n\n"
            f"Оновлено: {updated}\n"
            f"Помилок: {len(errors)}"
        )

        if errors:
            report += (
                "\n" + ", ".join(errors[:30])
            )

        await message.reply_text(report)

    except Exception as e:
        log.exception("Update buttons failed")

        await message.reply_text(
            f"❌ Помилка перевірки: "
            f"{type(e).__name__}"
        )

    finally:
        if client is not None:
            await client.disconnect()


# =========================================================
# КОМАНДИ БОТА
# =========================================================

async def start(update, context):
    if not update.message:
        return

    if update.effective_chat.type != "private":
        return

    if is_admin(update):
        await update.message.reply_text(
            "🚘 Your Best Auto\n\nОберіть дію.",
            reply_markup=MAIN_KEYBOARD,
        )

        return

    if context.args and re.fullmatch(
        r"[ps]_[0-9]+",
        context.args[0],
    ):
        await start_customer(
            update,
            context,
            context.args[0],
        )

        return

    await update.message.reply_text(
        "🚘 Your Best Auto\n\n"
        "Оберіть автомобіль у каналі "
        "та натисніть «💬 НАПИСАТИ НАМ».",
        reply_markup=ReplyKeyboardRemove(),
    )


async def chatid(update, context):
    if update.message:
        await update.message.reply_text(
            f"Chat ID: {update.effective_chat.id}"
        )


async def updatepin(update, context):
    if not is_admin(update):
        return

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🚙 Готуємо до продажу",
                    url="https://t.me/yourbestauto_prepare",
                    api_kwargs={"style": "primary"},
                )
            ],
            [
                InlineKeyboardButton(
                    "🤝 Продані автомобілі",
                    url="https://t.me/YourBestAuto_SoldCars",
                    api_kwargs={"style": "success"},
                )
            ],
        ]
    )

    try:
        await context.bot.edit_message_reply_markup(
            chat_id="@yourbestauto1",
            message_id=401,
            reply_markup=keyboard,
            read_timeout=30,
        )

        await update.message.reply_text(
            "✅ Кнопки оновлено."
        )

    except Exception as e:
        await update.message.reply_text(
            f"❌ Помилка: {e}"
        )


# =========================================================
# ОБРОБКА ПОВІДОМЛЕНЬ
# =========================================================

async def message_handler(update, context):
    if not update.message:
        return

    if not update.effective_user:
        return

    if update.effective_chat.type != "private":
        return

    message = update.message

    user_id = update.effective_user.id

    if not is_admin(update):
        await customer_message(
            update,
            context,
        )

        return

    if await handle_admin_reply(
        update,
        context,
    ):
        return

    text = (
        message.text or ""
    ).strip()

    if text in (
        "🚘 Нове оголошення",
        "🚧 Нове авто у підготовці",
    ):
        mode = (
            "prep"
            if text == "🚧 Нове авто у підготовці"
            else "new"
        )

        sessions[user_id] = {
            "mode": mode,
            "media": [],
            "caption": "",
        }

        await message.reply_text(
            "📸 Надішли головне фото або відео "
            "одразу з текстом оголошення.\n\n"
            "Потім додай інші матеріали "
            "та натисни «🚀 Опублікувати».",
            reply_markup=CREATE_KEYBOARD,
        )

        return

    if text == "📋 Авто у підготовці":
        try:
            data = await load_preps(
                context.bot
            )

            active = [
                (k, v)
                for k, v in data.items()
                if k.isdigit()
                and not v.get("sold_post")
            ]

            if not active:
                await message.reply_text(
                    "Немає авто у підготовці."
                )

                return

            for key, item in active:
                await reply_with_prep_card(
                    message,
                    context.bot,
                    key,
                    item,
                )

        except Exception as e:
            await message.reply_text(
                f"❌ Помилка бази: {e}"
            )

        return

    if text == "❌ Скасувати":
        sessions.pop(
            user_id,
            None,
        )

        await message.reply_text(
            "❌ Операцію скасовано.",
            reply_markup=MAIN_KEYBOARD,
        )

        return

    session = sessions.get(user_id)

    if not session:
        await message.reply_text(
            "Оберіть дію.",
            reply_markup=MAIN_KEYBOARD,
        )

        return

    if text == "🚀 Опублікувати":
        if not session["media"]:
            await message.reply_text(
                "Спочатку надішли фото або відео."
            )

            return

        if (
            not session["caption"]
            and session["mode"] != "add"
        ):
            await message.reply_text(
                "Потрібен опис автомобіля."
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

            sessions.pop(
                user_id,
                None,
            )

            await message.reply_text(
                result,
                reply_markup=MAIN_KEYBOARD,
            )

        except Exception as e:
            log.exception("Publication failed")

            if session.get("published"):
                sessions.pop(
                    user_id,
                    None,
                )

                await message.reply_text(
                    "⚠️ Допис уже опубліковано, "
                    "але виникла помилка збереження бази. "
                    "Не публікуй повторно.\n"
                    f"{e}",
                    reply_markup=MAIN_KEYBOARD,
                )

            else:
                await message.reply_text(
                    f"❌ Помилка публікації:\n{e}",
                    reply_markup=CREATE_KEYBOARD,
                )

        return

    if message.photo:
        kind = "photo"

        file_id = message.photo[-1].file_id

    elif message.video:
        kind = "video"

        file_id = message.video.file_id

    else:
        await message.reply_text(
            "Надішли фото або відео з підписом."
        )

        return

    if len(session["media"]) >= MAX_MEDIA:
        await message.reply_text(
            f"⚠️ Максимум {MAX_MEDIA} матеріалів."
        )

        return

    if not session["media"]:
        caption = (
            message.caption or ""
        ).strip()

        if (
            not caption
            and session["mode"] != "add"
        ):
            await message.reply_text(
                "⚠️ До головного фото або відео "
                "потрібно додати опис."
            )

            return

        session["caption"] = caption

    session["media"].append(
        (kind, file_id)
    )

    count = len(session["media"])

    await message.reply_text(
        f"✅ Додано: {count}/{MAX_MEDIA}",
        reply_markup=CREATE_KEYBOARD,
    )


# =========================================================
# ЗАПУСК БОТА
# =========================================================

def main():
    if not BOT_TOKEN:
        raise RuntimeError(
            "BOT_TOKEN не встановлено."
        )

    if not ADMIN_IDS:
        raise RuntimeError(
            "ADMIN_IDS не встановлено."
        )

    threading.Thread(
        target=run_web_server,
        daemon=True,
    ).start()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .concurrent_updates(False)
        .read_timeout(30)
        .write_timeout(30)
        .connect_timeout(30)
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
        CommandHandler(
            "updatebuttons",
            updatebuttons,
        )
    )

    app.add_handler(
        CommandHandler(
            "fix434",
            fix434,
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
            filters.ChatType.PRIVATE
            & ~filters.COMMAND
            & (
                filters.TEXT
                | filters.PHOTO
                | filters.VIDEO
                | filters.VOICE
                | filters.VIDEO_NOTE
                | filters.Document.ALL
                | filters.AUDIO
                | filters.Sticker.ALL
            ),
            message_handler,
        )
    )

    log.info(
        "Your Best Auto Bot started - FIX434 VERSION"
    )

    app.run_polling(
        allowed_updates=Update.ALL_TYPES,
    )


if __name__ == "__main__":
    main()
