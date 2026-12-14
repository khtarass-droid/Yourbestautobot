import os
import json
from io import BytesIO
import re
import html
import asyncio
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from dotenv import load_dotenv

from telegram import (
    Update,
    ReplyKeyboardMarkup,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    InputMediaDocument,
    InputFile,
    InputMediaVideo,
)
from telegram.error import BadRequest, Forbidden, TelegramError

from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)


# =========================================================
# НАЛАШТУВАННЯ
# =========================================================

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)

log = logging.getLogger("yourbestautobot")

BOT_TOKEN = os.getenv("BOT_TOKEN", "")

CHANNEL_ID = os.getenv(
    "CHANNEL_ID",
    "@yourbestauto1"
)

HISTORY_CHAT_ID = os.getenv(
    "HISTORY_CHAT_ID",
    "@YourBestAuto_history"
)

HISTORY_USERNAME = os.getenv(
    "HISTORY_USERNAME",
    "YourBestAuto_history"
).lstrip("@")


# =========================================================
# ПОСТІЙНІ ДАНІ
# =========================================================

PHONE = "0676755121"
PHONE_LINK = "+380676755121"

SELLER_NAME = "Тарас"

CREDIT_URL = "https://ref.best/Your_best_autoLV"

LOCATION_URL = "https://maps.google.com/?q=49.22654,23.81327"

TIKTOK_URL = "https://www.tiktok.com/@yourbestauto"

HISTORY_BUTTON_TEXT = "📸 ФОТО ТА ВІДЕО АВТОМОБІЛЯ"

MAX_MEDIA = 80
PREP_CHANNEL_ID = os.getenv("PREP_CHANNEL_ID", "")
DB_CHANNEL_ID = int(os.getenv("DB_CHANNEL_ID", "0"))
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
DB_MARKER = "YourBestAuto_DB:v1 — не видаляти і не відкріплювати"

async def load_preps(bot):
    if not DB_CHANNEL_ID:
        raise RuntimeError("Налаштуй DB_CHANNEL_ID у Render.")
    chat = await bot.get_chat(DB_CHANNEL_ID)
    pinned = chat.pinned_message
    if pinned is None:
        raise RuntimeError("База не ініціалізована або відкріплена. Використай /initdb лише для нової порожньої бази.")
    if pinned.caption != DB_MARKER or not pinned.document:
        raise RuntimeError("Неправильне закріплене повідомлення бази. Не перезаписую дані.")
    file = await bot.get_file(pinned.document.file_id)
    data = json.loads(bytes(await file.download_as_bytearray()).decode("utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError("Некоректна база даних.")
    return data

async def save_preps(bot, data):
    chat = await bot.get_chat(DB_CHANNEL_ID)
    pinned = chat.pinned_message
    if not pinned or pinned.caption != DB_MARKER or not pinned.document:
        raise RuntimeError("База недоступна; збереження скасовано.")
    payload = BytesIO(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    await bot.edit_message_media(chat_id=DB_CHANNEL_ID, message_id=pinned.message_id,
        media=InputMediaDocument(media=InputFile(payload, filename="preparation.json" , attach=True),
caption=DB_MARKER))

def telegram_post_url(chat_id, message_id):
    if not message_id:
        return None
    chat_id = str(chat_id)
    if chat_id.startswith("@"):
        return f"https://t.me/{chat_id[1:]}/{message_id}"
    if chat_id.startswith("-100") and chat_id[4:].isdigit():
        return f"https://t.me/c/{chat_id[4:]}/{message_id}"
    return None


async def reply_with_prep_card(message, bot, key, item):
    title = f"{item['name']} — №{key}"
    rows = [
        [InlineKeyboardButton("➕ Додати матеріали", callback_data=f"prep:add:{key}")],
        [InlineKeyboardButton("✅ Виставити на продаж", callback_data=f"prep:sale:{key}")],
    ]
    history_url = item.get("topic", {}).get("history_url")
    prep_chat, prep_message = item.get("prep_chat"), item.get("prep_message")
    if history_url:
        rows.insert(0, [InlineKeyboardButton("📸 Фото та відео", url=history_url)])
    if prep_chat and prep_message:
        try:
            await bot.copy_message(
                chat_id=message.chat_id,
                from_chat_id=prep_chat,
                message_id=prep_message,
                caption=title,
                reply_markup=InlineKeyboardMarkup(rows),
            )
            return
        except TelegramError:
            log.warning("Could not copy preparation preview for %s", key, exc_info=True)
    prep_url = telegram_post_url(prep_chat, prep_message)
    if prep_url:
        rows.insert(0, [InlineKeyboardButton("🔎 Відкрити допис", url=prep_url)])
    await message.reply_text(title, reply_markup=InlineKeyboardMarkup(rows))


async def initdb(update, context):
    if not update.effective_user or update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != "private":
        return
    try:
        chat = await context.bot.get_chat(DB_CHANNEL_ID)
        if chat.pinned_message:
            await load_preps(context.bot)
            await update.message.reply_text("✅ База вже існує. Дані не змінено.")
            return
        if context.args != ["NEW"]:
            await update.message.reply_text("Для першого запуску порожньої бази: /initdb NEW. Якщо база вже існувала, спочатку віднови її закріплення.")
            return
        msg = await context.bot.send_document(DB_CHANNEL_ID, InputFile(BytesIO(b"{}"), filename="preparation.json"), caption=DB_MARKER)
        await context.bot.pin_chat_message(DB_CHANNEL_ID, msg.message_id, disable_notification=True)
        await load_preps(context.bot)
        await update.message.reply_text("✅ База створена та перевірена.")
    except Exception as e:
        log.exception("Database initialization failed")
        await update.message.reply_text(f"❌ Помилка бази: {e}")


# =========================================================
# СЕСІЇ
# =========================================================

sessions = {}

CHANNEL_NUMERIC_ID = None
HISTORY_NUMERIC_ID = None


def new_session(user_id):

    sessions[user_id] = {
        "media": [],
        "caption": "",
    }


def cancel_session(user_id):

    sessions.pop(
        user_id,
        None
    )


# =========================================================
# WEB SERVER ДЛЯ RENDER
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

    def log_message(
        self,
        format,
        *args
    ):
        return


def run_web_server():

    port = int(
        os.environ.get(
            "PORT",
            10000
        )
    )

    server = HTTPServer(
        ("0.0.0.0", port),
        HealthHandler
    )

    log.info(
        "Web server started on port %s",
        port
    )

    server.serve_forever()


# =========================================================
# КНОПКИ БОТА
# =========================================================

MAIN_KEYBOARD = ReplyKeyboardMarkup(
    [
        ["🚘 Нове оголошення"],
        ["🚧 Нове авто у підготовці"],
        ["📋 Авто у підготовці"]
    ],
    resize_keyboard=True
)

CREATE_KEYBOARD = ReplyKeyboardMarkup(
    [
        ["🚀 Опублікувати"],
        ["❌ Скасувати"],
    ],
    resize_keyboard=True
)


# =========================================================
# ФОРМАТУВАННЯ ВЕРХНЬОГО ТЕКСТУ
# =========================================================

def format_user_caption(user_caption):

    if not user_caption:
        return ""

    result_lines = []

    first_text_line = True

    for line in user_caption.splitlines():

        clean_line = line.strip()

        if not clean_line:
            result_lines.append("")
            continue

        escaped_line = html.escape(
            clean_line
        )

        # Перший непорожній рядок:
        # назва автомобіля = жирний
        #
        # Будь-який рядок із $:
        # ціна = жирна

        if first_text_line or "$" in clean_line:

            result_lines.append(
                f"<b>{escaped_line}</b>"
            )

        else:

            result_lines.append(
                escaped_line
            )

        first_text_line = False

    return "\n".join(
        result_lines
    ).strip()


# =========================================================
# ФОРМУВАННЯ ГОТОВОГО ОГОЛОШЕННЯ
# =========================================================

def build_caption(user_caption):

    top_text = format_user_caption(
        user_caption
    )

    phone = html.escape(
        PHONE
    )

    seller = html.escape(
        SELLER_NAME
    )

    # Телефон активний через tel:
    fixed_bottom = (
        f'📞 Тел. (Viber): '
        f'<a href="tel:{PHONE_LINK}"><b>{phone}</b></a>'
        f' - <b>{seller}</b>\n'
        f'\n'
        f'🏦 <a href="{CREDIT_URL}">КРЕДИТ</a>\n'
        f'📍 <a href="{LOCATION_URL}">РОЗТАШУВАННЯ</a>\n'
        f'🎵 <a href="{TIKTOK_URL}">TIKTOK</a>\n'
        f'\n'
        f'📸 Фото авто, відео, яким воно приїхало, '
        f'а також відео виявлення та усунення '
        f'несправностей — <b>кнопка нижче 👇</b>'
    )

    if top_text:

        return (
            top_text
            + "\n\n"
            + fixed_bottom
        )

    return fixed_bottom


# =========================================================
# НАЗВА ГІЛКИ
# =========================================================

def make_topic_name(caption):

    if not caption:
        return "Автомобіль"

    clean = re.sub(
        r"<[^>]+>",
        "",
        caption
    )

    clean = html.unescape(
        clean
    )

    lines = [
        line.strip()
        for line in clean.splitlines()
        if line.strip()
    ]

    if lines:
        name = lines[0]
    else:
        name = "Автомобіль"

    name = re.sub(
        r"\s+",
        " ",
        name
    ).strip()

    if len(name) > 120:

        name = (
            name[:120]
            .rstrip()
        )

    return (
        name
        or "Автомобіль"
    )


# =========================================================
# ПЕРЕВІРКА КАНАЛУ ТА ГРУПИ
# =========================================================

async def post_init(
    application: Application
):

    global CHANNEL_NUMERIC_ID
    global HISTORY_NUMERIC_ID

    # -----------------------------------------------------
    # ОСНОВНИЙ КАНАЛ
    # -----------------------------------------------------

    try:

        channel = await application.bot.get_chat(
            CHANNEL_ID
        )

        CHANNEL_NUMERIC_ID = (
            channel.id
        )

        log.info(
            "Main channel: %s (%s)",
            CHANNEL_ID,
            CHANNEL_NUMERIC_ID
        )

    except Exception as e:

        log.exception(
            "Не вдалося отримати "
            "основний канал: %s",
            e
        )

    # -----------------------------------------------------
    # ГРУПА ІСТОРІЇ
    # -----------------------------------------------------

    try:

        history_chat = (
            await application.bot.get_chat(
                HISTORY_CHAT_ID
            )
        )

        HISTORY_NUMERIC_ID = (
            history_chat.id
        )

        log.info(
            "History chat: %s (%s)",
            HISTORY_CHAT_ID,
            HISTORY_NUMERIC_ID
        )

        is_forum = getattr(
            history_chat,
            "is_forum",
            False
        )

        if not is_forum:

            log.warning(
                "Група історії не має "
                "увімкнених гілок."
            )

    except Exception as e:

        log.exception(
            "Не вдалося отримати "
            "групу історії: %s",
            e
        )


# =========================================================
# /START
# =========================================================

async def start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if not update.effective_chat:
        return

    if update.effective_chat.type != "private":
        return

    if not update.message:
        return

    await update.message.reply_text(
        "🚘 Your Best Auto\n\n"
        "Натисни «🚘 Нове оголошення».",
        reply_markup=MAIN_KEYBOARD,
    )


# =========================================================
# /CHATID
# =========================================================

async def chatid(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if not update.effective_chat:
        return

    if not update.message:
        return

    await update.message.reply_text(
        f"Chat ID: "
        f"{update.effective_chat.id}"
    )


# =========================================================
# ТЕКСТ / КНОПКИ
# =========================================================

async def text_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if not update.effective_chat:
        return

    if update.effective_chat.type != "private":
        return

    if not update.message:
        return

    if not update.effective_user:
        return

    user_id = (
        update.effective_user.id
    )

    if not ADMIN_IDS or user_id not in ADMIN_IDS:
        await update.message.reply_text("Доступ обмежено. Налаштуй ADMIN_IDS.")
        return

    text = (
        update.message.text
        or ""
    ).strip()

    # -----------------------------------------------------
    # НОВЕ ОГОЛОШЕННЯ
    # -----------------------------------------------------

    if text == "🚧 Нове авто у підготовці":
        if not PREP_CHANNEL_ID:
            await update.message.reply_text("Налаштуй PREP_CHANNEL_ID у Render.")
            return
        new_session(user_id)
        sessions[user_id]["mode"] = "prep"
        await update.message.reply_text("Надішли головне фото/відео з назвою авто та описом підготовки, потім додаткові матеріали. Натисни «🚀 Опублікувати».", reply_markup=CREATE_KEYBOARD)
        return

    if text == "📋 Авто у підготовці":
        try:
            data = await load_preps(context.bot)
        except Exception as e:
            await update.message.reply_text(f"❌ Помилка бази: {e}")
            return
        active = [(k, v) for k, v in data.items() if not v.get("sold_post")]
        if not active:
            await update.message.reply_text("Немає авто у підготовці.")
            return
        for k, v in active:
            await reply_with_prep_card(update.message, context.bot, k, v)
        return

    if text == "🚘 Нове оголошення":

        new_session(
            user_id
        )

        await update.message.reply_text(
            "📸 Надішли головне фото або відео "
            "ОДРАЗУ разом із верхньою частиною "
            "оголошення.\n\n"
            "Верхній текст пиши як хочеш.\n\n"
            "✅ Перший рядок бот автоматично "
            "зробить жирним.\n"
            "✅ Рядок із ціною, де є $, "
            "теж буде жирним.\n\n"
            "Телефон, Viber, КРЕДИТ, "
            "РОЗТАШУВАННЯ, TIKTOK та текст "
            "про фото/відео бот додасть сам.",
            reply_markup=CREATE_KEYBOARD,
        )

        return

    # -----------------------------------------------------
    # СКАСУВАТИ
    # -----------------------------------------------------

    if text == "❌ Скасувати":

        cancel_session(
            user_id
        )

        await update.message.reply_text(
            "❌ Оголошення скасовано.",
            reply_markup=MAIN_KEYBOARD,
        )

        return

    # -----------------------------------------------------
    # ОПУБЛІКУВАТИ
    # -----------------------------------------------------

    if text == "🚀 Опублікувати":

        session = sessions.get(
            user_id
        )

        if not session:

            await update.message.reply_text(
                "Спочатку натисни "
                "«🚘 Нове оголошення».",
                reply_markup=MAIN_KEYBOARD,
            )

            return

        if not session["media"]:

            await update.message.reply_text(
                "Спочатку надішли "
                "головне фото або відео."
            )

            return

        if not session["caption"] and session.get("mode") != "add":

            await update.message.reply_text(
                "До головного фото або відео "
                "потрібно додати текст оголошення."
            )

            return

        await update.message.reply_text(
            "⏳ Створюю історію автомобіля "
            "та публікую оголошення..."
        )

        try:

            if session.get("mode") in ("prep", "add", "sale"):
                result = await publish_preparation(context, session)
                cancel_session(user_id)
                await update.message.reply_text(result, reply_markup=MAIN_KEYBOARD)
                return
            result = await publish_post(context, session)

            cancel_session(
                user_id
            )

            await update.message.reply_text(
                "✅ Оголошення опубліковано.\n\n"
                "📂 Створено окрему гілку "
                "для автомобіля.\n"
                "📸 Фото та відео додані "
                "в історію автомобіля.",
                reply_markup=MAIN_KEYBOARD,
            )

            log.info(
                "Published. History URL: %s",
                result["history_url"]
            )

        except Exception as e:

            log.exception(
                "Publish error: %s",
                e
            )

            await update.message.reply_text(
                "❌ Помилка публікації:\n\n"
                f"{e}",
                reply_markup=CREATE_KEYBOARD,
            )

        return

    # -----------------------------------------------------
    # ІНШИЙ ТЕКСТ
    # -----------------------------------------------------

    if user_id in sessions:

        await update.message.reply_text(
            "Текст оголошення потрібно "
            "додати в підпис до "
            "головного фото або відео.",
            reply_markup=CREATE_KEYBOARD,
        )

    else:

        await update.message.reply_text(
            "Натисни "
            "«🚘 Нове оголошення».",
            reply_markup=MAIN_KEYBOARD,
        )


# =========================================================
# ПРИЙОМ ФОТО / ВІДЕО
# =========================================================

async def media_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if not update.effective_chat:
        return

    if update.effective_chat.type != "private":
        return

    if not update.message:
        return

    if not update.effective_user:
        return

    if getattr(
        update.message,
        "is_automatic_forward",
        False
    ):
        return

    user_id = (
        update.effective_user.id
    )

    if user_id not in ADMIN_IDS:
        return

    session = sessions.get(
        user_id
    )

    if not session:

        await update.message.reply_text(
            "Спочатку натисни "
            "«🚘 Нове оголошення».",
            reply_markup=MAIN_KEYBOARD,
        )

        return

    if len(session["media"]) >= MAX_MEDIA:

        await update.message.reply_text(
            f"⚠️ Максимум "
            f"{MAX_MEDIA} фото/відео."
        )

        return

    media_type = None
    file_id = None

    # -----------------------------------------------------
    # ФОТО
    # -----------------------------------------------------

    if update.message.photo:

        media_type = "photo"

        file_id = (
            update.message
            .photo[-1]
            .file_id
        )

    # -----------------------------------------------------
    # ВІДЕО
    # -----------------------------------------------------

    elif update.message.video:

        media_type = "video"

        file_id = (
            update.message
            .video
            .file_id
        )

    else:

        return

    # -----------------------------------------------------
    # ГОЛОВНЕ ФОТО / ВІДЕО
    # -----------------------------------------------------

    if len(session["media"]) == 0:

        caption = (
            update.message.caption
            or ""
        )

        if not caption.strip() and session.get("mode") != "add":

            await update.message.reply_text(
                "⚠️ До головного фото "
                "або відео потрібно додати "
                "верхню частину оголошення.",
                reply_markup=CREATE_KEYBOARD,
            )

            return

        session["media"].append(
            (
                media_type,
                file_id
            )
        )

        session["caption"] = (
            caption
        )

        await update.message.reply_text(
            "✅ Головне фото/відео "
            "та текст оголошення додані.\n\n"
            "Тепер надсилай додаткові "
            "фото та відео.\n\n"
            "Коли все готово — натисни "
            "«🚀 Опублікувати».",
            reply_markup=CREATE_KEYBOARD,
        )

        return

    # -----------------------------------------------------
    # ДОДАТКОВІ ФОТО / ВІДЕО
    # -----------------------------------------------------

    session["media"].append(
        (
            media_type,
            file_id
        )
    )

    count = len(
        session["media"]
    )

    await update.message.reply_text(
        f"✅ Додано: "
        f"{count}/{MAX_MEDIA}",
        reply_markup=CREATE_KEYBOARD,
    )


# =========================================================
# ОДИН ФАЙЛ У ГІЛКУ
# =========================================================

async def send_single_media_to_topic(
    context: ContextTypes.DEFAULT_TYPE,
    topic_id,
    media_item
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


# =========================================================
# ЗАВАНТАЖЕННЯ ФОТО / ВІДЕО В ГІЛКУ
# =========================================================

async def upload_media_to_topic(
    context: ContextTypes.DEFAULT_TYPE,
    topic_id,
    media
):

    if not media:
        return

    index = 0

    while index < len(media):

        remaining_count = (
            len(media) - index
        )

        # Один файл
        if remaining_count == 1:

            await send_single_media_to_topic(
                context,
                topic_id,
                media[index]
            )

            index += 1

            await asyncio.sleep(
                0.5
            )

            continue

        # Telegram дозволяє до 10 файлів в альбомі
        batch_size = min(
            10,
            remaining_count
        )

        batch = media[
            index:index + batch_size
        ]

        group = []

        for kind, file_id in batch:

            if kind == "photo":

                group.append(
                    InputMediaPhoto(
                        media=file_id
                    )
                )

            elif kind == "video":

                group.append(
                    InputMediaVideo(
                        media=file_id
                    )
                )

        if group:

            await context.bot.send_media_group(
                chat_id=HISTORY_CHAT_ID,
                message_thread_id=topic_id,
                media=group,
            )

        index += len(batch)

        await asyncio.sleep(
            1
        )


# =========================================================
# СТВОРЕННЯ ГІЛКИ ІСТОРІЇ
# =========================================================

async def create_history_topic(
    context: ContextTypes.DEFAULT_TYPE,
    caption
):

    topic_name = make_topic_name(
        caption
    )

    log.info(
        "Creating history topic: %s",
        topic_name
    )

    topic = (
        await context.bot.create_forum_topic(
            chat_id=HISTORY_CHAT_ID,
            name=topic_name,
        )
    )

    topic_id = (
        topic.message_thread_id
    )

    if not topic_id:

        raise RuntimeError(
            "Telegram створив гілку, "
            "але не повернув її ID."
        )

    history_url = (
        f"https://t.me/"
        f"{HISTORY_USERNAME}/"
        f"{topic_id}"
    )

    log.info(
        "Topic created: id=%s url=%s",
        topic_id,
        history_url
    )

    return {
        "topic_id": topic_id,
        "topic_name": topic_name,
        "history_url": history_url,
    }


# =========================================================
# ПУБЛІКАЦІЯ ОГОЛОШЕННЯ
# =========================================================

async def publish_post(
    context: ContextTypes.DEFAULT_TYPE,
    session
):

    media = session["media"]

    user_caption = session["caption"]

    if not media:

        raise RuntimeError(
            "Немає фото або відео."
        )

    if not user_caption:

        raise RuntimeError(
            "Немає тексту оголошення."
        )

    caption = build_caption(
        user_caption
    )

    if len(caption) > 1024:

        raise RuntimeError(
            "Опис перевищує ліміт Telegram. "
            "Трохи скороти верхній текст."
        )

    # -----------------------------------------------------
    # 1. СТВОРЮЄМО ГІЛКУ
    # -----------------------------------------------------

    topic_info = session.get("existing_topic") or await create_history_topic(context, user_caption)

    topic_id = (
        topic_info["topic_id"]
    )

    history_url = (
        topic_info["history_url"]
    )

    # -----------------------------------------------------
    # 2. ЗАВАНТАЖУЄМО ФОТО / ВІДЕО В ІСТОРІЮ
    # -----------------------------------------------------

    await upload_media_to_topic(
        context,
        topic_id,
        media
    )

    # -----------------------------------------------------
    # 3. КНОПКА ФОТО ТА ВІДЕО
    # -----------------------------------------------------

    history_keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    HISTORY_BUTTON_TEXT,
                    url=history_url,
                )
            ]
        ]
    )

    # -----------------------------------------------------
    # 4. ПУБЛІКУЄМО ГОЛОВНЕ ОГОЛОШЕННЯ
    # -----------------------------------------------------

    first_type, first_file = (
        media[0]
    )

    if first_type == "photo":

        posted = await context.bot.send_photo(
            chat_id=CHANNEL_ID,
            photo=first_file,
            caption=caption,
            parse_mode="HTML",
            reply_markup=history_keyboard,
        )

    elif first_type == "video":

        posted = await context.bot.send_video(
            chat_id=CHANNEL_ID,
            video=first_file,
            caption=caption,
            parse_mode="HTML",
            reply_markup=history_keyboard,
        )

    else:

        raise RuntimeError(
            "Невідомий тип "
            "головного медіафайлу."
        )

    log.info(
        "Main post published: %s",
        posted.message_id
    )

    return {
        "channel_message_id": (
            posted.message_id
        ),
        "channel_url": posted.link or telegram_post_url(CHANNEL_ID, posted.message_id),
        "topic_id": topic_id,
        "history_url": history_url,
    }


async def prep_callback(update, context):
    q = update.callback_query
    if q.from_user.id not in ADMIN_IDS or q.message.chat.type != "private":
        await q.answer("Доступ обмежено", show_alert=True)
        return
    _, mode, key = q.data.split(":")
    try:
        item = (await load_preps(context.bot)).get(key)
    except Exception:
        log.exception("Database read failed")
        await q.answer("База недоступна", show_alert=True)
        return
    if not item or item.get("sold_post"):
        await q.answer("Авто вже не у підготовці", show_alert=True)
        return
    await q.answer()
    new_session(q.from_user.id)
    sessions[q.from_user.id].update(mode=mode, prep_key=key)
    prompt = ("Надішли нове головне фото/відео з повним текстом продажу, потім додаткові матеріали." if mode == "sale" else "Надішли додаткові фото/відео підготовки.")
    await q.message.reply_text(
        f"{item['name']} — №{key}\n\n{prompt} Потім натисни «🚀 Опублікувати».",
        reply_markup=CREATE_KEYBOARD,
    )


async def publish_preparation(context, session):
    data = await load_preps(context.bot)
    mode = session["mode"]
    if mode == "prep":
        if len("🚧 АВТО У ПІДГОТОВЦІ\n\n" + session["caption"]) > 1024:
            raise RuntimeError("Скороти опис до 1024 символів разом із заголовком.")
        topic = await create_history_topic(context, session["caption"])
        await upload_media_to_topic(context, topic["topic_id"], session["media"])
        kind, file_id = session["media"][0]
        send = context.bot.send_photo if kind == "photo" else context.bot.send_video
        post = await send(chat_id=PREP_CHANNEL_ID, **{kind: file_id}, caption="🚧 АВТО У ПІДГОТОВЦІ\n\n" + session["caption"], reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(HISTORY_BUTTON_TEXT, url=topic["history_url"])]]))
        key = str(topic["topic_id"])
        data[key] = {"name": topic["topic_name"], "topic": topic, "prep_chat": post.chat_id, "prep_message": post.message_id}
        await save_preps(context.bot, data)
        return "✅ Авто опубліковано в каналі підготовки. Історія створена."
    key = session["prep_key"]
    item = data.get(key)
    if not item or item.get("sold_post"):
        raise RuntimeError("Авто вже не у підготовці.")
    if mode == "add":
        await upload_media_to_topic(context, item["topic"]["topic_id"], session["media"])
        return "✅ Матеріали додано до наявної історії авто."
    session["existing_topic"] = item["topic"]
    result = await publish_post(context, session)
    item["sold_post"] = result["channel_message_id"]
    await save_preps(context.bot, data)
    try:
        await context.bot.delete_message(chat_id=item["prep_chat"], message_id=item["prep_message"])
    except (BadRequest, Forbidden) as error:
        if isinstance(error, BadRequest) and "message to delete not found" in str(error).lower():
            return "✅ Авто виставлено на продаж. Старого допису вже немає, історію збережено."
        log.warning("Could not remove preparation post: %s", error)
        rows = []
        if result["channel_url"]:
            rows.append([InlineKeyboardButton("🚘 Оголошення про продаж", url=result["channel_url"])])
        rows.append([InlineKeyboardButton(HISTORY_BUTTON_TEXT, url=item["topic"]["history_url"])])
        try:
            await context.bot.edit_message_caption(
                chat_id=item["prep_chat"],
                message_id=item["prep_message"],
                caption=f"✅ ВЖЕ У ПРОДАЖУ\n\n{item['name']}",
                reply_markup=InlineKeyboardMarkup(rows),
            )
            return "✅ Авто виставлено на продаж. Старий допис позначено «Вже у продажу», історію збережено."
        except TelegramError:
            log.exception("Could not update preparation post")
    except TelegramError:
        log.exception("Could not verify removal of preparation post")
    else:
        return "✅ Авто виставлено на продаж із новим головним відео/фото. Історію збережено, старий допис видалено."
    return "✅ Авто виставлено на продаж. Перевір старий допис у каналі підготовки: бот не зміг підтвердити його видалення або оновлення."


# =========================================================
# MAIN
# =========================================================

def main():

    if not BOT_TOKEN:

        raise RuntimeError(
            "BOT_TOKEN is empty"
        )

    if not CHANNEL_ID:

        raise RuntimeError(
            "CHANNEL_ID is empty"
        )

    if not HISTORY_CHAT_ID:

        raise RuntimeError(
            "HISTORY_CHAT_ID is empty"
        )

    if not HISTORY_USERNAME:

        raise RuntimeError(
            "HISTORY_USERNAME is empty"
        )

    threading.Thread(
        target=run_web_server,
        daemon=True
    ).start()

    app = (
        Application
        .builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    app.add_handler(
        CommandHandler(
            "start",
            start
        )
    )

    app.add_handler(
        CommandHandler(
            "chatid",
            chatid
        )
    )

    app.add_handler(CommandHandler("initdb", initdb))
    app.add_handler(CommandHandler("updatepin", updatepin))

    app.add_handler(CallbackQueryHandler(prep_callback, pattern=r"^prep:(add|sale):[0-9]+$"))

    app.add_handler(
        MessageHandler(
            filters.PHOTO
            | filters.VIDEO,
            media_handler
        ),
        group=0
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT
            & ~filters.COMMAND,
            text_handler
        ),
        group=0
    )

    log.info(
        "Your Best Auto Bot started"
    )

    app.run_polling(
        allowed_updates=Update.ALL_TYPES
    )

async def updatepin(update, context):
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != "private":
        return
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(
            "🚙 Готуємо до продажу",
            url="https://t.me/yourbestauto_prepare",
            api_kwargs={"style": "primary"},
        )],
        [InlineKeyboardButton(
            "🤝 Продані автомобілі",
            url="https://t.me/YourBestAuto_SoldCars",
            api_kwargs={"style": "success"},
        )],
    ])
    try:
        await context.bot.edit_message_reply_markup(
            chat_id="@yourbestauto1",
            message_id=401,
            reply_markup=keyboard,
        )
        await update.message.reply_text("✅ Кнопки оновлено.")
    except Exception as e:
        await update.message.reply_text(f"❌ Помилка: {e}")


if __name__ == "__main__":
    main()
