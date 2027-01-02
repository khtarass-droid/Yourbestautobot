import os
import json
from io import BytesIO
import re
import html
import asyncio
import logging
import threading
import time
import uuid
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
    ForceReply,
    ReplyKeyboardRemove,
)
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    TypeHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

load_dotenv()
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("yourbestautobot")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHANNEL_ID = os.getenv("CHANNEL_ID", "@yourbestauto1")
HISTORY_CHAT_ID = os.getenv("HISTORY_CHAT_ID", "@YourBestAuto_history")
HISTORY_USERNAME = os.getenv("HISTORY_USERNAME", "YourBestAuto_history").lstrip("@")
PHONE = "0676755121"
PHONE_LINK = "+380676755121"
SELLER_NAME = "Тарас"
CREDIT_URL = "https://ref.best/Your_best_autoLV"
LOCATION_URL = "https://maps.google.com/?q=49.22654,23.81327"
TIKTOK_URL = "https://www.tiktok.com/@yourbestauto"
HISTORY_BUTTON_TEXT = "📸 ФОТО ТА ВІДЕО АВТОМОБІЛЯ"
MAX_MEDIA = 80
PREP_CHANNEL_ID = os.getenv("PREP_CHANNEL_ID", "@yourbestauto_prepare")
DB_CHANNEL_ID = int(os.getenv("DB_CHANNEL_ID", "0"))
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
DB_MARKER = "YourBestAuto_DB:v1 — не видаляти і не відкріплювати"


async def load_preps(bot):
    if not DB_CHANNEL_ID:
        raise RuntimeError("Налаштуй DB_CHANNEL_ID у Render.")
    chat = await bot.get_chat(DB_CHANNEL_ID)
    pinned = chat.pinned_message
    if pinned is None:
        raise RuntimeError(
            "База не ініціалізована або відкріплена. Використай /initdb лише для нової порожньої бази."
        )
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
    if not pinned or pinned.caption != DB_MARKER or (not pinned.document):
        raise RuntimeError("База недоступна; збереження скасовано.")
    payload = BytesIO(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    await bot.edit_message_media(
        chat_id=DB_CHANNEL_ID,
        message_id=pinned.message_id,
        media=InputMediaDocument(
            media=InputFile(payload, filename="preparation.json", attach=True), caption=DB_MARKER
        ),
    )


def telegram_post_url(chat_id, message_id):
    if not message_id or not chat_id:
        return None
    chat_id = str(chat_id)
    if chat_id.startswith("@"):
        return f"https://t.me/{chat_id[1:]}/{message_id}"
    if chat_id.startswith("-100") and chat_id[4:].isdigit():
        return f"https://t.me/c/{chat_id[4:]}/{message_id}"
    return None


async def reply_with_prep_card(message, bot, key, item, record=None):
    title = f"{item['name']} — №{key}"
    rows = [
        [InlineKeyboardButton("➕ Додати матеріали", callback_data=f"prep:add:{key}")],
        [InlineKeyboardButton("✅ Виставити на продаж", callback_data=f"prep:sale:{key}")],
    ]
    if stage(item) == "road":
        rows[-1] = [
            InlineKeyboardButton("🚧 Перенести у підготовку", callback_data=f"prep:move:{key}")
        ]
    rows.extend(
        [
            [InlineKeyboardButton("✏️ Редагувати опис", callback_data=f"prep:edit:{key}")],
            [
                InlineKeyboardButton(
                    f"🔔 Підписники: {len(item.get('watch', {}))}",
                    callback_data=f"prep:count:{key}",
                )
            ],
            [
                InlineKeyboardButton(
                    "🗑 Видалити оголошення", callback_data=f"withdraw:{stage(item)}:{key}"
                )
            ],
        ]
    )
    history_url = item.get("topic", {}).get("history_url")
    prep_chat, prep_message = (item.get("prep_chat"), item.get("prep_message"))
    if history_url:
        rows.insert(0, [InlineKeyboardButton("📸 Фото та відео", url=history_url)])
    if prep_chat and prep_message:
        try:
            await bot.copy_message(
                chat_id=message.chat_id,
                from_chat_id=prep_chat,
                message_id=prep_message,
                reply_markup=InlineKeyboardMarkup(rows),
            )
            return
        except TelegramError:
            log.warning("Could not copy preparation preview for %s", key, exc_info=True)
    if (
        record
        and record.get("caption")
        and (record.get("chat") == prep_chat)
        and (record.get("message") == prep_message)
    ):
        title = record["caption"]
        kind = record.get("kind")
        if kind in ("photo", "video") and record.get("file"):
            send = bot.send_video if kind == "video" else bot.send_photo
            try:
                await send(
                    chat_id=message.chat_id,
                    **{kind: record["file"]},
                    caption=title,
                    parse_mode=record.get("parse_mode"),
                    reply_markup=InlineKeyboardMarkup(rows),
                )
                return
            except TelegramError:
                log.warning("Could not send saved preparation media for %s", key)
    prep_url = telegram_post_url(prep_chat, prep_message)
    if prep_url:
        rows.insert(0, [InlineKeyboardButton("🔎 Відкрити допис", url=prep_url)])
    await message.reply_text(title, reply_markup=InlineKeyboardMarkup(rows))


async def initdb(update, context):
    if (
        not update.effective_user
        or update.effective_user.id not in ADMIN_IDS
        or update.effective_chat.type != "private"
    ):
        return
    try:
        chat = await context.bot.get_chat(DB_CHANNEL_ID)
        if chat.pinned_message:
            await load_preps(context.bot)
            await update.message.reply_text("✅ База вже існує. Дані не змінено.")
            return
        if context.args != ["NEW"]:
            await update.message.reply_text(
                "Для першого запуску порожньої бази: /initdb NEW. Якщо база вже існувала, спочатку віднови її закріплення."
            )
            return
        msg = await context.bot.send_document(
            DB_CHANNEL_ID, InputFile(BytesIO(b"{}"), filename="preparation.json"), caption=DB_MARKER
        )
        await context.bot.pin_chat_message(DB_CHANNEL_ID, msg.message_id, disable_notification=True)
        await load_preps(context.bot)
        await update.message.reply_text("✅ База створена та перевірена.")
    except Exception as e:
        log.exception("Database initialization failed")
        await update.message.reply_text(f"❌ Помилка бази: {e}")


sessions = {}
CHANNEL_NUMERIC_ID = None
HISTORY_NUMERIC_ID = None


def new_session(user_id):
    sessions[user_id] = {"media": [], "caption": ""}


def cancel_session(user_id):
    sessions.pop(user_id, None)


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"Your Best Auto Bot is running")

    def log_message(self, format, *args):
        return


def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    log.info("Web server started on port %s", port)
    server.serve_forever()


ROAD_NEW = "🚢 Нове авто в дорозі"
ROAD_LIST = "📋 Авто в дорозі"
ROAD_TITLE = "🚢 АВТОМОБІЛЬ У ДОРОЗІ"
ROAD_CHANNEL_ID = os.getenv("ROAD_CHANNEL_ID", "").strip()
REPLACE = "🖼 Змінити головне фото/відео"
WATCH = {
    "arrive": "🇺🇦 Повідомити про прибуття",
    "sale": "🚘 Повідомити про початок продажу",
    "all": "🔔 Усі етапи до продажу",
    "off": "🔕 Припинити стежити",
}


def road_channel():
    if not re.fullmatch("@[a-zA-Z][a-zA-Z0-9_]{4,31}", ROAD_CHANNEL_ID):
        raise ValueError("У Render вкажи ROAD_CHANNEL_ID у форматі @назва_каналу.")
    if ROAD_CHANNEL_ID.lower() in {
        str(x).lower() for x in (CHANNEL_ID, PREP_CHANNEL_ID, SOLD_CHANNEL_ID, HISTORY_CHAT_ID)
    }:
        raise ValueError("Для авто в дорозі потрібен окремий канал.")
    return ROAD_CHANNEL_ID


def stage(item):
    if item.get("withdrawn"):
        return "withdrawn"
    return "sale" if item.get("sold_post") else item.get("stage", "prep")


def current_token(key, item):
    return {"road": "r_", "prep": "p_", "sale": "s_"}[stage(item)] + key


def watch_menu(key, item, uid):
    if uid not in item.get("watch", {}):
        return None
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(WATCH["off"], callback_data=f"watch:{key}:off")]]
    )


async def channel_invites(bot, user_id):
    channels = [
        (CHANNEL_ID, "🚘 АВТО В ПРОДАЖУ"),
        (PREP_CHANNEL_ID, "🚧 АВТО У ПІДГОТОВЦІ"),
        (ROAD_CHANNEL_ID, "🚢 АВТО В ДОРОЗІ"),
    ]

    async def check(channel, title):
        if not channel:
            return None
        try:
            chat_id = int(channel) if re.fullmatch("-?\\d+", str(channel)) else channel
            member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
            if member.status != "left":
                return None
            username = (
                channel[1:]
                if str(channel).startswith("@")
                else (await bot.get_chat(chat_id)).username
            )
            if username and re.fullmatch("[A-Za-z][A-Za-z0-9_]{4,31}", username):
                return InlineKeyboardButton(title, url=f"https://t.me/{username}")
        except Exception as exc:
            log.warning("Channel check skipped for %s (%s)", channel, type(exc).__name__)
        return None

    results = await asyncio.gather(
        *(asyncio.wait_for(check(channel, title), timeout=3) for channel, title in channels),
        return_exceptions=True,
    )
    rows = []
    seen = set()
    for button in results:
        if isinstance(button, InlineKeyboardButton) and button.url.lower() not in seen:
            rows.append([button])
            seen.add(button.url.lower())
    return rows


async def watch_start(update, context, key):
    msg = update.message
    try:
        data = await load_preps(context.bot)
        item = data.get(key)
        if not item or item.get("withdrawn"):
            return await msg.reply_text("Авто не знайдено.")
        uid = str(update.effective_user.id)
        if stage(item) == "sale":
            rec = listing_records(data).get("s_" + key, {})
            if rec.get("archive_id"):
                return await msg.reply_text("Це авто вже продано.")
            # Old road/prep links can still start/continue tracking until sold.
            subs = item.setdefault("watch", {})
            if subs.get(uid) != "sold":
                subs[uid] = "sold"
                await save_preps(context.bot, data)
            return await msg.reply_text(
                "Авто вже в продажу! " + sale_link(item) + "\nПовідомимо про нові матеріали та коли авто буде продано.",
                reply_markup=watch_menu(key, item, uid),
            )
        road = stage(item) == "road"
        preference = "all" if road else "sale"
        subs = item.setdefault("watch", {})
        if subs.get(uid) != preference:
            subs[uid] = preference
            await save_preps(context.bot, data)
        note = (
            "Повідомимо про нові фото та відео, прибуття авто в Україну, початок продажу та коли його буде продано."
            if road
            else "Повідомимо про нові фото та відео, початок продажу та коли авто буде продано."
        )
        rows = await channel_invites(context.bot, update.effective_user.id)
        if rows:
            note += (
                "\n\nЩоб бачити й інші автомобілі, підпишіться на канал нижче."
                if len(rows) == 1
                else "\n\nЩоб бачити й інші автомобілі, підпишіться на наші канали."
            )
        rows.extend(watch_menu(key, item, uid).inline_keyboard)
        await msg.reply_text(
            f"✅ Ви стежите за автомобілем!\n\n{item['name']}\n\n{note}",
            reply_markup=InlineKeyboardMarkup(rows),
        )
    except Exception:
        log.exception("Watch start")
        await msg.reply_text("Не вдалося перевірити підписку. Спробуй ще раз.")


async def watch_post_overlay(bot, q, follow_url):
    """Bot API 10.4+ supports a private, temporary replacement of a channel post.
    The public post is never edited. Raw API response avoids parsing newer
    ephemeral Message fields with the pinned python-telegram-bot 21.6.
    """
    original = q.message
    rows = []
    for row in original.reply_markup.inline_keyboard:
        rows.append([
            InlineKeyboardButton("✅ ВИ СТЕЖИТЕ ЗА АВТО", url=follow_url)
            if button.callback_data == q.data else button
            for button in row
        ])
    payload = {
        "ephemeral_message_parameters": {
            "callback_query_id": q.id,
            "replace_callback_query_message": True,
        },
        "reply_markup": InlineKeyboardMarkup(rows).to_dict(),
    }
    if original.photo or original.video:
        kind = "photo" if original.photo else "video"
        payload[kind] = original.photo[-1].file_id if original.photo else original.video.file_id
        payload["caption"] = original.caption or ""
        if original.caption_entities:
            payload["caption_entities"] = [e.to_dict() for e in original.caption_entities]
        if getattr(original, "show_caption_above_media", False):
            payload["show_caption_above_media"] = True
        method = "sendPhoto" if kind == "photo" else "sendVideo"
    else:
        payload["text"] = original.text or "✅ Ви стежите за авто."
        if original.entities:
            payload["entities"] = [e.to_dict() for e in original.entities]
        method = "sendMessage"
    await asyncio.wait_for(bot._post(method, data=payload), timeout=5)


async def watch_post_callback(update, context):
    q = update.callback_query
    if not q.message or q.message.chat.type != "channel":
        return await q.answer()
    key = q.data.split(":")[1]
    bot, uid = context.bot, str(q.from_user.id)
    try:
        data = await load_preps(bot)
        item = data.get(key)
        if not item or item.get("withdrawn"):
            return await q.answer("Авто більше недоступне.", show_alert=True)
        rec = listing_records(data).get("s_" + key, {})
        if rec.get("archive_id") or rec.get("archive_done"):
            return await q.answer("Це авто вже продано.", show_alert=True)
        me = await bot.get_me()
        follow_url = f"https://t.me/{me.username}?start=w_{key}"
        # Stale posts must not display a fake current status; the existing
        # /start flow still works for a car that has moved to the next stage.
        if (stage(item) not in ("road", "prep")
                or str(item.get("prep_chat")) != str(q.message.chat.id)
                or item.get("prep_message") != q.message.message_id):
            return await q.answer(url=follow_url, cache_time=0)
        subs = item.setdefault("watch", {})
        if uid not in subs:
            # Bots cannot start a private conversation with a new user.
            # Keep the previous deep link as the onboarding/failure fallback.
            try:
                chat = await asyncio.wait_for(bot.get_chat(int(uid)), timeout=3)
                if chat.type != "private":
                    return await q.answer(url=follow_url, cache_time=0)
            except (TelegramError, asyncio.TimeoutError):
                return await q.answer(url=follow_url, cache_time=0)
            subs[uid] = "all" if stage(item) == "road" else "sale"
            await save_preps(bot, data)
            try:
                await asyncio.wait_for(bot.send_message(
                    chat_id=int(uid),
                    text=f"✅ Ви стежите за автомобілем!\n\n{item['name']}\n\n"
                         "Повідомимо про нові матеріали, зміну статусу та продаж.",
                    reply_markup=watch_menu(key, item, uid),
                ), timeout=4)
            except (TelegramError, asyncio.TimeoutError):
                # Don't claim a successful subscription when the bot cannot
                # deliver even the confirmation. Use the established /start flow.
                subs.pop(uid, None)
                await save_preps(bot, data)
                return await q.answer(url=follow_url, cache_time=0)
        try:
            await watch_post_overlay(bot, q, follow_url)
        except Exception:
            # Older clients/servers may not display the new overlay; the
            # ordinary callback confirmation remains private and accurate.
            log.warning("Personal watch display unavailable for %s", key, exc_info=True)
        return await q.answer("✅ Ви стежите за цим авто", cache_time=0)
    except Exception:
        log.exception("Channel watch callback failed")
        try:
            await q.answer("Не вдалося перевірити підписку. Спробуйте ще раз.", show_alert=True)
        except TelegramError:
            pass


async def watch_callback(update, context):
    q = update.callback_query
    if not q.message or q.message.chat.type != "private":
        return await q.answer()
    await q.answer()
    _, key, opt = q.data.split(":")
    uid = str(q.from_user.id)
    try:
        data = await load_preps(context.bot)
        item = data.get(key)
        if not item or item.get("withdrawn"):
            return await q.message.reply_text("Авто не знайдено.")
        subs = item.setdefault("watch", {})
        if opt == "off":
            subs.pop(uid, None)
            item.get("pending", {}).pop(uid, None)
            item.get("sold_pending", {}).pop(uid, None)
            note = "🔕 Сповіщення скасовано."
        elif stage(item) == "sale":
            rec = listing_records(data).get("s_" + key, {})
            if rec.get("archive_id"):
                return await q.message.reply_text("Авто вже продано.")
            subs[uid] = "sold"
            note = "✅ Повідомимо про нові матеріали та фактичний продаж авто."
        elif stage(item) == "prep" and opt != "sale":
            return await q.message.reply_text(
                "Авто вже у підготовці.", reply_markup=watch_menu(key, item, uid)
            )
        else:
            subs[uid] = opt
            note = "✅ Сповіщення активовано\n" + WATCH[opt]
        await save_preps(context.bot, data)
        keyboard = watch_menu(key, item, uid)
        confirmation = item["name"] + "\n" + note
        if getattr(q.message, "photo", None) or getattr(q.message, "video", None):
            await q.edit_message_caption(caption=confirmation, reply_markup=keyboard)
        else:
            await q.edit_message_text(confirmation, reply_markup=keyboard)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            await q.message.reply_text("Перевір підписку через кнопку під оголошенням.")
    except Exception:
        log.exception("Subscription change")
        await q.message.reply_text("Не вдалося підтвердити зміну. Спробуй ще раз.")


def sale_link(item):
    return item.get("sale_url") or telegram_post_url(CHANNEL_ID, item["sold_post"])


def enqueue(item):
    pending = item["pending"] = {}
    for uid, opt in list(item.get("watch", {}).items()):
        if stage(item) == "sale" or opt in ("arrive", "all"):
            pending[uid] = stage(item)
        if stage(item) == "sale":
            item["watch"][uid] = "sold"
        elif opt == "arrive":
            del item["watch"][uid]
        elif opt == "all":
            item["watch"][uid] = "sale"


async def notify(bot, data, key):
    item = data[key]
    pending = item.get("pending", {})
    if not pending:
        return ""
    rec = listing_records(data)[current_token(key, item)]
    if rec.get("archive_id"):
        pending.clear()
        await save_preps(bot, data)
        return "Продано. Чергу закрито."
    sale = stage(item) == "sale"
    url = sale_link(item) if sale else item["prep_url"]
    heading = "🔥 Автомобіль уже в продажу!" if sale else "🇺🇦 Автомобіль прибув в Україну!"
    heading += "\n\n" + item["name"]
    if sale:
        text = html.unescape(re.sub("<[^>]+>", "", rec["caption"]))
        price = next(
            (
                line.strip()
                for line in text.splitlines()[1:]
                if re.search("(?i)(?:[$€₴]|грн|USD|EUR)", line) and re.search("\\d", line)
            ),
            "",
        )
        if price and len(price) < 120:
            heading += "\n" + price
    markup = await listing_keyboard(bot, rec["history_url"], current_token(key, item))
    rows = [
        [
            InlineKeyboardButton(
                "🚘 Переглянути оголошення" if sale else "🚧 Переглянути авто", url=url
            )
        ]
    ]
    rows.append([InlineKeyboardButton("📸 Переглянути фото та відео", url=rec["history_url"])])
    rows.extend((row for row in markup.inline_keyboard if row[0].text == CONTACT_BUTTON_TEXT))
    sent = blocked = 0
    for uid in list(pending):
        buttons = list(rows)
        caption = heading
        if not sale:
            caption += "\n\nАвтомобіль уже готуємо до продажу."
        if uid in item.get("watch", {}):
            caption += (
                "\n\nПовідомимо вас, коли автомобіль буде продано."
                if sale else " Повідомимо вас про нові матеріали, початок продажу та продаж авто."
            )
            buttons.append([InlineKeyboardButton(WATCH["off"], callback_data=f"watch:{key}:off")])
        kind = rec["kind"]
        send = bot.send_photo if kind == "photo" else bot.send_video
        try:
            await send(
                chat_id=int(uid),
                **{kind: rec["file"]},
                caption=caption,
                reply_markup=InlineKeyboardMarkup(buttons),
            )
            sent += 1
        except Forbidden:
            blocked += 1
            item.get("watch", {}).pop(uid, None)
        except TelegramError as e:
            if hasattr(e, "retry_after"):
                break
            continue
        del pending[uid]
        if (sent + blocked) % 10 == 0:
            await save_preps(bot, data)
        await asyncio.sleep(0.09)
    await save_preps(bot, data)
    return f"🔔 Надіслано: {sent}. Заблоковано: {blocked}. Залишилось: {len(pending)}." + (
        " /retrynotify" if pending else ""
    )



MEDIA_NOTICE_DELAY = 10 * 60
MEDIA_NOTICE_RETRY = 60

class MediaNoticeDue:
    def __init__(self, key):
        self.key = str(key)

def schedule_media_notice(application, key, due):
    tasks = application.bot_data.setdefault("_media_notice_tasks", {})
    old = tasks.pop(str(key), None)
    if old and not old.done():
        old.cancel()

    async def wait_and_enqueue():
        try:
            await asyncio.sleep(max(0, due - time.time()))
            # Process through the application's normal sequential update queue.
            # A background task never writes the JSON database directly.
            await application.update_queue.put(MediaNoticeDue(key))
        except asyncio.CancelledError:
            return
        finally:
            if tasks.get(str(key)) is asyncio.current_task():
                tasks.pop(str(key), None)
    tasks[str(key)] = asyncio.create_task(wait_and_enqueue())

def add_media_notice(item, event, count, now=None):
    if not count or stage(item) not in ("road", "prep", "sale") or not item.get("watch"):
        return False
    now = time.time() if now is None else now
    notice = item.setdefault("media_notice", {"events": {}, "due_at": 0})
    events = notice.setdefault("events", {})
    if event in events:
        return True
    events[event] = int(count)
    notice["due_at"] = now + MEDIA_NOTICE_DELAY
    # A new publication begins a fresh combined notification, including any
    # pending events. Recipients are resolved at delivery time (opt-outs honored).
    notice.pop("recipients", None)
    notice.pop("attempts", None)
    return True

async def record_media_notice(application, data, key, event, count):
    item = data.get(key)
    if not item or not add_media_notice(item, event, count):
        return False
    await save_preps(application.bot, data)
    schedule_media_notice(application, key, item["media_notice"]["due_at"])
    return True

def history_media_message(update):
    msg = update.message
    chat = update.effective_chat
    if not msg or not chat or not HISTORY_NUMERIC_ID or chat.id != HISTORY_NUMERIC_ID:
        return None
    if getattr(msg, "is_automatic_forward", False):
        return None
    if not getattr(msg, "message_thread_id", None):
        return None
    # Accept direct posts by the owner or an anonymous admin posting as
    # the history group itself. Do not count bot-generated history uploads.
    sender_chat = getattr(msg, "sender_chat", None)
    user = update.effective_user
    official_channels = {str(x).lower().lstrip("@") for x in (CHANNEL_ID, PREP_CHANNEL_ID, ROAD_CHANNEL_ID) if x}
    official_sender = sender_chat and (
        sender_chat.id in (HISTORY_NUMERIC_ID, CHANNEL_NUMERIC_ID)
        or str(getattr(sender_chat, "username", "") or "").lower() in official_channels
    )
    if not official_sender and (not user or user.id not in ADMIN_IDS or user.is_bot):
        return None
    doc = getattr(msg, "document", None)
    mime = (getattr(doc, "mime_type", "") or "").lower()
    if not (
        getattr(msg, "photo", None) or getattr(msg, "video", None)
        or getattr(msg, "video_note", None) or getattr(msg, "animation", None)
        or mime.startswith(("image/", "video/"))
    ):
        return None
    return msg

async def direct_history_media(update, context):
    msg = history_media_message(update)
    if not msg:
        return
    key = str(msg.message_thread_id)
    try:
        data = await load_preps(context.bot)
        item = data.get(key)
        if not item or stage(item) not in ("road", "prep", "sale") or not item.get("watch"):
            return
        rec = listing_records(data).get(current_token(key, item))
        if not rec or rec.get("archive_id") or rec.get("archive_done"):
            return
        # Message IDs are unique in this group, including individual album items.
        await record_media_notice(context.application, data, key, "direct:" + str(msg.message_id), 1)
    except Exception:
        log.exception("Could not record direct history media for topic %s", key)

async def deliver_media_notice(event, context):
    app, bot, key = context.application, context.bot, event.key
    try:
        data = await load_preps(bot)
        item = data.get(key)
        if not item or not item.get("media_notice"):
            return
        notice = item["media_notice"]
        if stage(item) not in ("road", "prep", "sale") or not item.get("watch"):
            item.pop("media_notice", None)
            await save_preps(bot, data)
            return
        due = float(notice.get("due_at", 0))
        if due > time.time():
            schedule_media_notice(app, key, due)
            return
        rec = listing_records(data).get(current_token(key, item))
        if not rec or rec.get("archive_id") or rec.get("archive_done"):
            item.pop("media_notice", None)
            await save_preps(bot, data)
            return
        url = rec.get("history_url") or item.get("topic", {}).get("history_url")
        if not url:
            log.warning("History URL missing for media notification %s", key)
            return
        count = sum(int(n) for n in notice.get("events", {}).values())
        if not count:
            item.pop("media_notice", None)
            await save_preps(bot, data)
            return
        recipients = notice.get("recipients")
        if recipients is None:
            recipients = notice["recipients"] = list(item["watch"])
            await save_preps(bot, data)
        rows = [
            [InlineKeyboardButton("📸 Переглянути фото та відео", url=url)],
            [InlineKeyboardButton(WATCH["off"], callback_data=f"watch:{key}:off")],
        ]
        keyboard = InlineKeyboardMarkup(rows)
        text = f"📸 Нові матеріали автомобіля!\n\n{item['name']}\n\nДодано нові матеріали: {count}."
        retries = notice.setdefault("attempts", {})
        retry_after = MEDIA_NOTICE_RETRY
        finished = 0
        for uid in list(recipients):
            if uid not in item.get("watch", {}):
                recipients.remove(uid)
                continue
            try:
                await bot.send_message(chat_id=int(uid), text=text, reply_markup=keyboard)
                recipients.remove(uid)
                retries.pop(uid, None)
                finished += 1
            except Forbidden:
                recipients.remove(uid)
                retries.pop(uid, None)
                item["watch"].pop(uid, None)
                finished += 1
            except TelegramError as exc:
                wait = getattr(exc, "retry_after", None)
                if wait is not None:
                    retry_after = max(retry_after, (wait.total_seconds() if hasattr(wait, "total_seconds") else wait)+1)
                    break
                retries[uid] = retries.get(uid, 0) + 1
                if retries[uid] >= 3:
                    recipients.remove(uid)
                    retries.pop(uid, None)
                    log.warning("Media notification could not be sent to %s", uid)
            if finished and finished % 10 == 0:
                await save_preps(bot, data)
            await asyncio.sleep(0.09)
        if recipients:
            notice["due_at"] = time.time() + retry_after
            await save_preps(bot, data)
            schedule_media_notice(app, key, notice["due_at"])
        else:
            item.pop("media_notice", None)
            await save_preps(bot, data)
    except Exception:
        log.exception("Media notification failed for topic %s", key)
        schedule_media_notice(app, key, time.time() + MEDIA_NOTICE_RETRY)

class SoldNoticeDue:
    def __init__(self, key):
        self.key = str(key)

def schedule_sold_notice(application, key, due):
    tasks = application.bot_data.setdefault("_sold_notice_tasks", {})
    old = tasks.pop(str(key), None)
    if old and not old.done():
        old.cancel()
    async def wait_and_enqueue():
        try:
            await asyncio.sleep(max(0, due-time.time()))
            await application.update_queue.put(SoldNoticeDue(key))
        except asyncio.CancelledError:
            return
        finally:
            if tasks.get(str(key)) is asyncio.current_task():
                tasks.pop(str(key), None)
    tasks[str(key)] = asyncio.create_task(wait_and_enqueue())

def enqueue_sold(item):
    # Keep recipients until the original listing has actually been archived.
    item.setdefault("sold_pending", {uid: True for uid in item.get("watch", {})})
    item["pending"] = {}
    item.pop("media_notice", None)

async def notify_sold(bot, data, key, application=None):
    item = data.get(key)
    if not item or not item.get("sold_pending"):
        return ""
    rec = listing_records(data).get("s_" + key)
    if not rec or not rec.get("archive_done"):
        return ""
    pending = item["sold_pending"]
    attempts = item.setdefault("sold_attempts", {})
    url = telegram_post_url(SOLD_CHANNEL_ID, rec.get("archive_id"))
    rows = [[InlineKeyboardButton("Переглянути проданий автомобіль", url=url)]] if url else []
    text = "✅ ПРОДАНО\n\n" + item["name"] + "\n\nСповіщення щодо цього автомобіля завершено."
    sent = blocked = 0
    delay = 60
    for uid in list(pending):
        if uid not in item.get("watch", {}):
            pending.pop(uid, None)
            continue
        try:
            await bot.send_message(chat_id=int(uid), text=text, reply_markup=InlineKeyboardMarkup(rows) if rows else None)
            sent += 1
        except Forbidden:
            blocked += 1
        except TelegramError as exc:
            wait = getattr(exc, "retry_after", None)
            if wait is not None:
                delay = max(delay, (wait.total_seconds() if hasattr(wait, "total_seconds") else wait)+1)
                break
            attempts[uid] = attempts.get(uid, 0) + 1
            if attempts[uid] < 3:
                continue
            log.warning("Sold notice not deliverable to %s",uid)
        pending.pop(uid, None)
        attempts.pop(uid, None)
        item.get("watch", {}).pop(uid, None)
        if (sent+blocked) % 10 == 0:
            await save_preps(bot, data)
        await asyncio.sleep(0.09)
    if not pending:
        item.pop("sold_pending", None)
        item.pop("sold_attempts", None)
        item["watch"] = {}
    await save_preps(bot, data)
    if pending and application:
        schedule_sold_notice(application, key, time.time()+delay)
    return f"🔔 Про продаж повідомлено: {sent}. Заблоковано: {blocked}. Залишилось: {len(pending)}."

async def deliver_sold_notice(event, context):
    try:
        data = await load_preps(context.bot)
        await notify_sold(context.bot, data, event.key, context.application)
    except Exception:
        log.exception("Sold notification retry failed for %s", event.key)
        schedule_sold_notice(context.application, event.key, time.time()+60)

async def restore_media_notices(application):
    try:
        data = await load_preps(application.bot)
        for key, item in data.items():
            if not key.isdigit():
                continue
            if item.get("media_notice"):
                schedule_media_notice(application, key, float(item["media_notice"].get("due_at", 0)))
            if item.get("sold_pending"):
                schedule_sold_notice(application, key, time.time())
    except Exception:
        log.exception("Could not restore pending media notifications")


def move_keyboard():
    return ReplyKeyboardMarkup(
        [[REPLACE], ["🚀 Опублікувати", "❌ Скасувати"]], resize_keyboard=True
    )


FOLLOWERS_PAGE_SIZE = 12


async def prep_followers(q, bot, key, item, page=0, edit=False):
    """Read the active watchers of this specific car; never message them."""
    subscribers = list(item.get("watch", {}).keys())
    total = len(subscribers)
    pages = max(1, (total + FOLLOWERS_PAGE_SIZE - 1) // FOLLOWERS_PAGE_SIZE)
    page = min(max(0, page), pages - 1)
    offset = page * FOLLOWERS_PAGE_SIZE

    async def profile(uid):
        try:
            user_id = int(uid)
            chat = await asyncio.wait_for(bot.get_chat(user_id), timeout=4)
            # A person who started the bot has a private chat; don't resolve groups.
            if getattr(chat, "type", None) != "private":
                raise ValueError("Not a private chat")
            name = " ".join(
                part for part in (getattr(chat, "first_name", None),
                                  getattr(chat, "last_name", None)) if part
            ).strip()
            username = getattr(chat, "username", None)
            safe_name = html.escape(name[:140] or "Користувач")
            if username and re.fullmatch(r"[A-Za-z0-9_]{1,64}", username):
                return f'<a href="https://t.me/{username}">{safe_name}</a> (@{username})'
            return f'<a href="tg://user?id={user_id}">{safe_name}</a> (ID {user_id})'
        except (TelegramError, asyncio.TimeoutError, ValueError, TypeError):
            return f"Профіль недоступний (ID {html.escape(str(uid))})"

    start = offset
    lines = [
        "🔔 <b>ПІДПИСНИКИ АВТОМОБІЛЯ</b>",
        f"{html.escape(str(item.get('name', 'Автомобіль'))[:200])} · №{key}",
        f"Усього: <b>{total}</b>",
        "",
    ]
    if not total:
        lines.append("Поки ніхто не стежить за автомобілем.")
    else:
        profiles = await asyncio.gather(
            *(profile(uid) for uid in subscribers[start:start + FOLLOWERS_PAGE_SIZE])
        )
        lines.extend(f"{start + i}. {record}" for i, record in enumerate(profiles, 1))
    buttons = []
    if pages > 1:
        lines.extend(["", f"Сторінка {page + 1}/{pages}"])
        if page:
            buttons.append(InlineKeyboardButton("⬅️ Попередня", callback_data=f"prep:countpage:{key}:{page - 1}"))
        if page + 1 < pages:
            buttons.append(InlineKeyboardButton("Наступна ➡️", callback_data=f"prep:countpage:{key}:{page + 1}"))
    markup = InlineKeyboardMarkup([buttons]) if buttons else None
    options = dict(parse_mode="HTML", reply_markup=markup, disable_web_page_preview=True)
    if edit:
        try:
            return await q.edit_message_text("\n".join(lines), **options)
        except BadRequest as exc:
            if "not modified" not in str(exc).lower():
                raise
            return
    return await q.message.reply_text("\n".join(lines), **options)


async def prep_callback(update, context):
    q = update.callback_query
    if q.from_user.id not in ADMIN_IDS or not q.message or q.message.chat.type != "private":
        return await q.answer("Доступ обмежено", show_alert=True)
    _, mode, key, *extra = q.data.split(":")
    await q.answer()
    try:
        data = await load_preps(context.bot)
    except Exception:
        return await q.message.reply_text("База недоступна. Спробуй ще раз.")
    item = data.get(key)
    if (
        not item
        or stage(item) not in ("road", "prep")
        or (mode == "move" and stage(item) != "road")
        or (mode == "sale" and stage(item) != "prep")
    ):
        return await q.message.reply_text("Етап змінився. Відкрий список повторно.")
    if mode in ("count", "countpage"):
        page = int(extra[0]) if mode == "countpage" else 0
        return await prep_followers(q, context.bot, key, item, page, edit=mode == "countpage")
    uid = q.from_user.id
    new_session(uid)
    s = sessions[uid]
    s.update(
        mode=mode,
        prep_key=key,
        source=item["prep_message"],
        origin=stage(item),
        revision=item.get("revision", 0),
    )
    if mode == "add":
        return await q.message.reply_text(
            "Надішли матеріали для історії й натисни «🚀 Опублікувати».",
            reply_markup=CREATE_KEYBOARD,
        )
    rec = listing_records(data).get(current_token(key, item))
    if rec:
        s["media"] = [(rec["kind"], rec["file"])]
        s["reuse"] = True
        raw = rec["caption"]
        s["caption"] = (
            raw.partition("\n")[2].strip()
            if raw.split("\n")[0] in (ROAD_TITLE, PREP_TITLE)
            else raw
        )
    if mode == "edit":
        if not rec:
            cancel_session(uid)
            return await q.message.reply_text(
                "Старий допис без збереженого опису. Зміни його в каналі."
            )
        return await q.message.reply_text(
            "Надішли новий опис без заголовка етапу й натисни «🚀 Опублікувати».\n\n"
            + s["caption"],
            reply_markup=CREATE_KEYBOARD,
        )
    prompt = (
        "Залишаю головне фото/відео. Для заміни натисни кнопку нижче. Інші файли додам в історію."
        if rec
        else "Надішли головне фото або відео з описом."
    )
    if mode == "sale":
        s["requires_text"] = True
        prompt += "\nНадішли текст продажу з ціною без контактного блоку."
    else:
        prompt += "\nПеревір опис і дату прибуття. Для зміни надішли новий текст."
    await q.message.reply_text(
        prompt + "\nПідтвердь кнопкою «🚀 Опублікувати».\n\n" + s["caption"],
        reply_markup=move_keyboard(),
    )


ROAD_PHOTO_CAPTION = "🇺🇸 Фото авто в Америці"


async def upload_new(context, s, topic):
    road = s.get("mode") == "road" or (
        s.get("mode") == "add" and s.get("origin") == "road"
    )
    start = s.get("uploaded", int(bool(s.get("reuse"))))
    while start < len(s["media"]):
        chunk = s["media"][start : start + 10]
        await upload_media_to_topic(context, topic["topic_id"], chunk, ROAD_PHOTO_CAPTION if road else None)
        start += len(chunk)
        s["uploaded"] = start


async def cleanup(bot, data, key):
    item = data[key]
    jobs = item.setdefault("remove", [])
    if item.get("prep_delete_pending"):
        jobs.append(
            dict(
                prep_chat=item["prep_chat"],
                prep_message=item["prep_message"],
                channel=PREP_CHANNEL_ID,
            )
        )
        item["prep_delete_pending"] = False
    for job in jobs[:]:
        try:
            await delete_preparation_post(bot, job, job["channel"])
            jobs.remove(job)
        except Exception:
            log.exception("Old post %s", key)
    await save_preps(bot, data)
    return "⚠️ Залишився старий допис. /retrydelete" if jobs else ""


async def publish_preparation(context, session):
    s, bot = (session, context.bot)
    data = await load_preps(bot)
    mode = s["mode"]
    key = s.get("prep_key")
    if key:
        item = data.get(key)
        if (
            not item
            or stage(item) != s["origin"]
            or item["prep_message"] != s["source"]
            or (item.get("revision", 0) != s["revision"])
        ):
            return "Етап або опис змінився. Відкрий список повторно."
        topic = item["topic"]
        if mode == "add":
            await upload_new(context, s, topic)
            # One publication is one event, even if Telegram splits an album.
            event = s.setdefault("media_notice_id", "bot:" + uuid.uuid4().hex)
            queued = await record_media_notice(context.application, data, key, event, len(s["media"]))
            return "✅ Матеріали додано до історії." + (
                "\n🔔 Підписники отримають одне сповіщення через 10 хвилин після останніх матеріалів."
                if queued else ""
            )
        if mode == "edit":
            rec = listing_records(data)[current_token(key, item)]
            header = ROAD_TITLE if stage(item) == "road" else PREP_TITLE
            caption = header + "\n\n" + s["caption"]
            if rec["caption"] == caption:
                return "Опис не змінився."
            await bot.edit_message_caption(
                chat_id=item["prep_chat"],
                message_id=item["prep_message"],
                caption=caption,
                reply_markup=await listing_keyboard(
                    bot, topic["history_url"], current_token(key, item)
                ),
            )
            rec.update(caption=caption, name=make_topic_name(s["caption"]))
            item.update(name=rec["name"], revision=s["revision"] + 1)
            await save_preps(bot, data)
            return "✅ Опис оновлено."
        if (stage(item), mode) not in (("road", "move"), ("prep", "sale")):
            return "Перехід недоступний."
        old = dict(
            prep_chat=item["prep_chat"],
            prep_message=item["prep_message"],
            channel=road_channel() if mode == "move" else PREP_CHANNEL_ID,
        )
        if (await bot.get_chat(old["channel"])).id != old["prep_chat"]:
            raise ValueError("Канал джерела змінився. Перевір налаштування.")
    else:
        item = {}
    dest = road_channel() if mode == "road" else CHANNEL_ID if mode == "sale" else PREP_CHANNEL_ID
    target = await bot.get_chat(dest)
    if target.type != "channel" or target.id in (DB_CHANNEL_ID, item.get("prep_chat")):
        raise ValueError("Перевір канал призначення.")
    if mode == "sale":
        s["existing_topic"] = topic
        result = await publish_post(context, s, data)
        item.update(
            sold_post=result["channel_message_id"], sale_url=result["channel_url"], stage="sale"
        )
    else:
        caption = (ROAD_TITLE if mode == "road" else PREP_TITLE) + "\n\n" + s["caption"]
        if len(caption) > 1024:
            raise ValueError("Скороти опис разом із заголовком до 1024 символів.")
        if not key:
            if not s.get("topic"):
                s["topic"] = await create_history_topic(context, s["caption"])
            topic = s["topic"]
            key = str(topic["topic_id"])
            if key in data:
                return "Це авто вже записане в базі."
        await upload_new(context, s, topic)
        kind, fid = s["media"][0]
        token = ("r_" if mode == "road" else "p_") + key
        send = bot.send_photo if kind == "photo" else bot.send_video
        post = await send(
            chat_id=target.id,
            **{kind: fid},
            caption=caption,
            reply_markup=await listing_keyboard(bot, topic["history_url"], token),
        )
        register_listing(data, token, post, kind, fid, caption, None, topic)
        if "vin" in s:
            store_vin(data, token, s["vin"])
        item.update(
            topic=topic,
            stage="road" if mode == "road" else "prep",
            prep_chat=post.chat_id,
            prep_message=post.message_id,
            prep_url=post.link or telegram_post_url(dest, post.message_id),
        )
        data[key] = item
    item["name"] = make_topic_name(s["caption"])
    listing_records(data)[current_token(key, item)]["name"] = item["name"]
    if s.get("prep_key"):
        item.setdefault("remove", []).append(old)
        enqueue(item)
    try:
        await save_preps(bot, data)
    except Exception:
        log.exception("Publication checkpoint")
        return "⚠️ Допис опубліковано, запис у базі не підтверджено. Старий допис не видалявся. Перевір канали й базу перед повтором."
    lines = ["✅ Опубліковано. Історію збережено."]
    if s.get("prep_key"):
        for fn, cmd in ((cleanup, "/retrydelete"), (notify, "/retrynotify")):
            try:
                lines.append(await fn(bot, data, key))
            except Exception:
                log.exception("Post publication")
                lines.append("⚠️ Перевір стан через " + cmd)
    return "\n".join(filter(None, lines))


async def withdraw(update, context):
    q = update.callback_query
    if not q.message or q.message.chat.type != "private" or q.from_user.id not in ADMIN_IDS:
        return await q.answer("Доступ обмежено", show_alert=True)
    await q.answer()
    action, origin, key = q.data.split(":")
    if action == "keep":
        return await q.edit_message_text("Скасовано.")
    data = await load_preps(context.bot)
    item = data.get(key)
    if not item or stage(item) != origin:
        return await q.message.reply_text("Етап уже змінився.")
    if action == "withdraw":
        return await q.message.reply_text(
            "Видалити оголошення «" + item["name"] + "» і скасувати підписки? Історія залишиться.",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(title, callback_data=f"{code}:{origin}:{key}")
                        for title, code in [("Видалити", "confirmdrop"), ("Скасувати", "keep")]
                    ]
                ]
            ),
        )
    item.setdefault("remove", []).append(
        dict(
            prep_chat=item["prep_chat"],
            prep_message=item["prep_message"],
            channel=road_channel() if origin == "road" else PREP_CHANNEL_ID,
        )
    )
    item.update(withdrawn=True, watch={}, pending={})
    await save_preps(context.bot, data)
    note = await cleanup(context.bot, data, key)
    await q.edit_message_text(note or "Оголошення видалено. Історію збережено.")


async def maintenance(update, context):
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != "private":
        return
    msg, bot = (update.message, context.bot)
    cmd = msg.text.split("@")[0].split()[0]
    try:
        if cmd == "/checkroad":
            chat = await bot.get_chat(road_channel())
            member = await bot.get_chat_member(chat.id, bot.id)
            if chat.type != "channel" or not all(
                (
                    getattr(member, "can_" + x + "_messages", False)
                    for x in ("post", "edit", "delete")
                )
            ):
                raise ValueError("Дай боту права публікації, редагування та видалення в каналі.")
            return await msg.reply_text("✅ Канал підключено: " + chat.title)
        data = await load_preps(bot)
        done = 0
        for key, item in list(data.items()):
            if not key.isdigit():
                continue
            note = ""
            if cmd == "/retrydelete" and (item.get("remove") or item.get("prep_delete_pending")):
                note = await cleanup(bot, data, key)
            elif cmd == "/retrynotify" and (item.get("pending") or item.get("sold_pending")):
                notes = []
                if item.get("pending"):
                    notes.append(await notify(bot, data, key))
                if item.get("sold_pending"):
                    notes.append(await notify_sold(bot, data, key, context.application))
                note = " ".join(filter(None, notes))
            elif cmd == "/watchbuttons" and stage(item) in ("road", "prep"):
                try:
                    await bot.edit_message_reply_markup(
                        chat_id=item["prep_chat"],
                        message_id=item["prep_message"],
                        reply_markup=await listing_keyboard(
                            bot, item["topic"]["history_url"], current_token(key, item)
                        ),
                    )
                except BadRequest as e:
                    if "not modified" not in str(e).lower():
                        note = str(e)
                await asyncio.sleep(0.5)
            else:
                continue
            done += 1
            if note:
                await msg.reply_text(item["name"] + " — " + note)
        await msg.reply_text(f"Опрацьовано: {done}.")
    except Exception as e:
        await msg.reply_text(f"⚠️ {e}")


MAIN_KEYBOARD = ReplyKeyboardMarkup(
    [
        ["🚘 Нове оголошення"],
        [ROAD_NEW],
        [ROAD_LIST],
        ["🚧 Нове авто у підготовці"],
        ["📋 Авто у підготовці"],
        ["✅ Перенести у продані"],
        ["🔐 VIN автомобілів"],
    ],
    resize_keyboard=True,
)
CREATE_KEYBOARD = ReplyKeyboardMarkup([["🚀 Опублікувати"], ["❌ Скасувати"]], resize_keyboard=True)
VIN_MENU = "🔐 VIN автомобілів"
VIN_SKIP = "Пропустити VIN"
VIN_CLEAR = "Видалити VIN"
VIN_CANCEL = "Скасувати VIN"

def normalize_vin(text):
    value = (text or "").strip().upper()
    return value if re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", value) and any(c.isdigit() for c in value) else None

def vehicle_vin(data, token):
    return normalize_vin(data.get("_vehicle_vins", {}).get(token.split("_", 1)[1], ""))

def store_vin(data, token, value):
    records = data.setdefault("_vehicle_vins", {})
    key = token.split("_", 1)[1]
    if value:
        records[key] = value
    else:
        records.pop(key, None)

def is_active_listing(data, token, record):
    if not record or record.get("archive_id") or record.get("archive_done"):
        return False
    key = token.split("_", 1)[1]
    item = data.get(key)
    if item:
        return stage(item) in ("road", "prep", "sale") and current_token(key, item) == token
    return token.startswith("s_")

def active_vin_listings(data):
    return sorted(
        ((token, rec) for token, rec in listing_records(data).items()
         if re.fullmatch(r"[rps]_\d+", token) and is_active_listing(data, token, rec)),
        key=lambda pair: pair[1].get("message", 0), reverse=True,
    )

def vin_requested(text):
    if not text:
        return False
    import unicodedata
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"[–—‑−]", "-", text.replace("’", "'").replace("ʼ", "'"))
    text = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text)
    # Explicit identifiers are recognized anywhere in a longer message.
    # The alphabet variants also cover a mixed Latin/Cyrillic keyboard.
    latin = r"(?:[vw][iіи][nн]|в[iіи]n)"
    cyr = r"в[іиiеэ][нn]"
    typo = r"(?:в[іиi]к|вінк|винк)"
    suffix = r"(?:[кk][оo][дd](?:а|у|і|ы|ом|е)?|code|kod|номер|number)"
    sep = r"[\s._/-]*"
    explicit = r"(?:" + latin + r"(?:" + sep + suffix + r")?|(?:" + cyr + "|" + typo + r")" + sep + suffix + r"|номер(?:а|у|ом)?\s+(?:кузов[ау]|шас[іи])|кузовн(?:ий|ой|ого|ому)\s+номер|vehicle\s+identification\s+number|chassis\s+number)"
    bare = r"(?:в[іиiеэ]н|в[іиi]к|вінк|винк)"
    identifier = r"(?:" + explicit + "|" + bare + r")"
    # Do not volunteer the code when the customer explicitly says not to send it.
    if re.search(r"\b(?:не\s+(?:скин\w*|скидай\w*|скид\w*|надсила\w*|над[іи]шл\w*|відправ\w*|отправ\w*|присыла\w*|пришл\w*|да[йт]\w*|треба|потрібно|потрібен|нужен|нужно|надо|хочу)|без\s+" + identifier + r")\b", text):
        return False
    if re.search(r"\b" + identifier + r"\s+не\s+(?:треба|потрібен|потрібно|нужен|нужно|надо)\b", text):
        return False
    if re.search(r"\b(?:don[' ]?t|do not|no need to)\s+(?:send|share|provide)\s+(?:the\s+)?" + identifier + r"\b", text):
        return False
    if re.search(r"\b" + explicit + r"\b", text):
        return True
    # Single word requests including the owner's reported spelling errors.
    if re.fullmatch(r"[\s!?.,:;]*(?:" + bare + r")[\s!?.,:;]*", text):
        return True
    # Russian 'вин' / 'вен' does not have the Ukrainian pronoun meaning.
    if re.search(r"\bв[иеэ]н\b", text):
        return True
    # Ukrainian 'він' is a common pronoun; require request context, rather
    # than sending a VIN to 'він на ходу?' or 'він заводиться?'.
    car = r"(?:(?:цього|даного|даної|цієї|того|тої|этого|данного|этой|данной)\s+)?(?:автомобіля|автомобиля|авто|машини|машины|транспортного\s+засобу)"
    if re.search(r"\bв[іиi]н\s+" + car + r"\b", text):
        return True
    send = r"(?:скин\w*|скін\w*|скида\w*|над[іи]шл\w*|надсила\w*|відправ\w*|отправ\w*|пришл\w*|присыла\w*|напиш\w*|да[йт]\w*|покаж\w*|підкаж\w*|скаж\w*|отрима\w*|дізна\w*|узна\w*|получ\w*|можна|можно|цікавить|интересует|send|share|provide)"
    filler = r"[\s,.:;]*(?:(?:будь[ -]ласка|пожалуйста|мені|мне|нам|ваш|його|его|цей|этот|прошу|please|the|me|a)[\s,.:;]+)*"
    trailing = r"(?:[\s!?.,:;]*$|[\s,]+(?:будь[ -]ласка|пожалуйста|please)\b|[\s,]+(?:і|й|та|и|and|а також)\s+(?:яка\s+)?(?:цін[ауи]|вартість|стоимость|пробіг|пробег|фото)\b)"
    if re.search(r"\b" + send + filler + r"\b" + bare + trailing, text):
        return True
    reverse = r"(?:скинь(?:те)?|скинути|скинуть|над[іи]шли(?:те)?|надіслати|надсилайте|відправ(?:те|ити|ляйте)|отправьте|отправить|пришлите|напишіть|напишите|дайте|покажіть|покажите|скажіть|скажите|можна|можно|цікавить|интересует)"
    if re.search(r"\b" + bare + filler + r"\b(?:прошу\s+|будь[ -]ласка\s+|пожалуйста\s+)?" + reverse + r"\b", text):
        return True
    if re.search(r"\b" + bare + r"[\s,]+(?:будь[ -]ласка|пожалуйста|please)(?:[\s!?.,:;]*$|[\s,]+(?:і|й|та|и|and)\s+(?:цін[ауи]|вартість|стоимость|пробіг|пробег|фото)\b)", text):
        return True
    # Greeting followed by a short VIN request.
    return bool(re.fullmatch(r"(?:доброго\s+дня|добрий\s+день|добрый\s+день|здравствуйте|вітаю|привіт|привет|hello|hi)[\s,.!]+" + bare + r"[\s!?.,:;]*", text))

def vin_listing_keyboard(data, token, rec):
    rows = []
    vin = vehicle_vin(data, token)
    if vin:
        rows.append([InlineKeyboardButton(
            f"✅ VIN: {vin}", api_kwargs={"copy_text": {"text": vin}}
        )])
    rows.append([InlineKeyboardButton(
        "✏️ Змінити / видалити VIN" if vin else "➕ VIN не внесено — внести",
        callback_data=f"vin:edit:{token}"
    )])
    url = telegram_post_url(rec.get("chat"), rec.get("message"))
    if url:
        rows.append([InlineKeyboardButton("🔗 Відкрити оголошення", url=url)])
    if rec.get("history_url"):
        rows.append([InlineKeyboardButton("📸 Фото та відео", url=rec["history_url"])])
    return InlineKeyboardMarkup(rows)

async def send_vin_listing_card(message, bot, data, token, rec):
    from telegram.error import RetryAfter
    keyboard = vin_listing_keyboard(data, token, rec)
    for attempt in range(3):
        try:
            try:
                # Omit caption override to retain current channel text and formatting.
                await bot.copy_message(
                    chat_id=message.chat_id,
                    from_chat_id=rec["chat"],
                    message_id=rec["message"],
                    reply_markup=keyboard,
                )
                return
            except RetryAfter:
                raise
            except TelegramError:
                log.warning("VIN card live copy failed for %s", token)
                kind = rec.get("kind")
                if kind in ("photo", "video") and rec.get("file"):
                    send = bot.send_video if kind == "video" else bot.send_photo
                    await send(
                        chat_id=message.chat_id,
                        **{kind: rec["file"]},
                        caption=rec.get("caption", ""),
                        parse_mode=rec.get("parse_mode"),
                        reply_markup=keyboard,
                    )
                    return
                break
        except RetryAfter as exc:
            if attempt == 2:
                raise
            wait = exc.retry_after
            await asyncio.sleep((wait.total_seconds() if hasattr(wait, "total_seconds") else wait) + 1)
        except TelegramError:
            log.warning("VIN card saved media failed for %s", token)
            break
    # If neither copy nor cached media works, retain the unique listing link
    # and private VIN controls, with saved details instead of a title-only list.
    await message.reply_text(
        rec.get("caption") or rec.get("name", token),
        parse_mode=rec.get("parse_mode"),
        reply_markup=keyboard,
    )

async def vin_menu(message, bot, page=0):
    data = await load_preps(bot)
    items = active_vin_listings(data)
    size = 12
    page = max(0, min(page, max(0, (len(items)-1)//size)))
    if not items:
        return await message.reply_text("🔐 VIN автомобілів. Немає активних авто.")
    pages = (len(items)+size-1)//size
    await message.reply_text(
        f"🔐 VIN автомобілів ({len(items)}) • сторінка {page+1}/{pages}. "
        "Натисни на рядок з VIN, щоб скопіювати код. Ці картки бачиш тільки ти."
    )
    batch = items[page*size:(page+1)*size]
    for index, (token, rec) in enumerate(batch):
        await send_vin_listing_card(message, bot, data, token, rec)
        if index+1 < len(batch):
            await asyncio.sleep(1.1)
    nav = []
    if page:
        nav.append(InlineKeyboardButton("⬅️ Попередня", callback_data=f"vin:page:{page-1}"))
    if (page+1)*size < len(items):
        nav.append(InlineKeyboardButton("Наступна ➡️", callback_data=f"vin:page:{page+1}"))
    if nav:
        await message.reply_text(
            f"Сторінка {page+1}/{pages}", reply_markup=InlineKeyboardMarkup([nav])
        )

async def vin_card(message, data, token):
    rec = listing_records(data).get(token)
    if not is_active_listing(data, token, rec):
        return await message.reply_text("Оголошення вже не актуальне. Відкрий список VIN ще раз.")
    vin = vehicle_vin(data, token)
    rows = []
    if vin:
        # Telegram Bot API copy_text button; PTB 21.6 passes it through api_kwargs.
        rows.append([InlineKeyboardButton("📋 Скопіювати VIN", api_kwargs={"copy_text": {"text": vin}})])
    url = telegram_post_url(rec.get("chat"), rec.get("message"))
    if url:
        rows.append([InlineKeyboardButton("🔗 Відкрити оголошення", url=url)])
    rows.append([InlineKeyboardButton("✏️ Змінити / видалити VIN" if vin else "➕ VIN не внесено — внести", callback_data=f"vin:edit:{token}")])
    rows.append([InlineKeyboardButton("⬅️ До списку VIN", callback_data="vin:page:0")])
    name = html.escape(rec.get("name", "Автомобіль"))
    text = f"🚘 <b>{name}</b>\nVIN: <code>{vin}</code>" if vin else f"🚘 <b>{name}</b>\nVIN: не внесений"
    await message.reply_text(text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))

async def vin_callback(update, context):
    q = update.callback_query
    if q.from_user.id not in ADMIN_IDS or not q.message or q.message.chat.type != "private":
        return await q.answer("Доступ обмежено", show_alert=True)
    await q.answer()
    _, action, token = q.data.split(":")
    context.user_data.pop("vin_target", None)
    context.user_data.pop("vin_edit_origin", None)
    try:
        if action == "page":
            return await vin_menu(q.message, context.bot, int(token))
        data = await load_preps(context.bot)
        if action == "view":
            return await vin_card(q.message, data, token)
        rec = listing_records(data).get(token)
        if not is_active_listing(data, token, rec):
            return await q.message.reply_text("Оголошення вже не актуальне.")
        context.user_data["vin_target"] = token
        # Refresh this exact private card on open and after the database save.
        # Old messages may display stale buttons until the owner selects them.
        context.user_data["vin_edit_origin"] = (q.message.chat.id, q.message.message_id)
        try:
            await q.edit_message_reply_markup(reply_markup=vin_listing_keyboard(data, token, rec))
        except TelegramError:
            log.debug("VIN card already current or unavailable for edit", exc_info=True)
        current = vehicle_vin(data, token)
        name = html.escape(rec.get("name", "Автомобіль"))
        status = f"✅ Поточний VIN: <code>{current}</code>" if current else "➕ VIN ще не внесено"
        actions = [[VIN_CLEAR], [VIN_CANCEL]] if current else [[VIN_CANCEL]]
        await q.message.reply_text(
            f"🚘 <b>{name}</b>\n{status}\n\n"
            "Введи VIN (17 символів). Він не потрапить у публічний опис.",
            parse_mode="HTML",
            reply_markup=ReplyKeyboardMarkup(actions, resize_keyboard=True),
        )
    except Exception:
        log.exception("VIN menu failed")
        await q.message.reply_text("Не вдалося відкрити VIN. Спробуй ще раз.")

async def handle_admin_vin(update, context, text):
    msg = update.message
    uid = update.effective_user.id
    if uid not in ADMIN_IDS or update.effective_chat.type != "private":
        return False
    if text == VIN_MENU:
        context.user_data.pop("vin_target", None)
        context.user_data.pop("vin_edit_origin", None)
        await vin_menu(msg, context.bot)
        return True
    target = context.user_data.get("vin_target")
    if target:
        if text in (VIN_CANCEL, "❌ Скасувати"):
            context.user_data.pop("vin_target", None)
            context.user_data.pop("vin_edit_origin", None)
            await msg.reply_text("Скасовано.", reply_markup=MAIN_KEYBOARD)
            return True
        value = normalize_vin(text)
        if not value and text != VIN_CLEAR:
            await msg.reply_text("Введи 17 символів VIN або натисни «Скасувати VIN».")
            return True
        try:
            data = await load_preps(context.bot)
            rec = listing_records(data).get(target)
            if not is_active_listing(data, target, rec):
                context.user_data.pop("vin_target", None)
                context.user_data.pop("vin_edit_origin", None)
                await msg.reply_text("Оголошення вже не актуальне.", reply_markup=MAIN_KEYBOARD)
                return True
            store_vin(data, target, value)
            await save_preps(context.bot, data)
            context.user_data.pop("vin_target", None)
            origin = context.user_data.pop("vin_edit_origin", None)
            # Only modify a card in the same verified private admin chat.
            if origin and origin[0] == msg.chat_id:
                try:
                    await context.bot.edit_message_reply_markup(
                        chat_id=origin[0],
                        message_id=origin[1],
                        reply_markup=vin_listing_keyboard(data, target, rec),
                    )
                except TelegramError:
                    log.warning("VIN saved but old card could not be refreshed", exc_info=True)
            await msg.reply_text("✅ VIN збережено приватно." if value else "✅ VIN видалено.", reply_markup=MAIN_KEYBOARD)
            await vin_card(msg, data, target)
        except Exception:
            log.exception("VIN save failed")
            await msg.reply_text("Не підтверджено збереження VIN. Спробуй ще раз.")
        return True
    session = sessions.get(uid)
    if session and session.get("awaiting_vin"):
        if text == "❌ Скасувати":
            return False
        value = normalize_vin(text)
        if not value and text != VIN_SKIP:
            await msg.reply_text("Введи VIN із 17 символів або натисни «Пропустити VIN».")
            return True
        session["vin"] = value
        session["awaiting_vin"] = False
        await msg.reply_text(
            "✅ VIN буде збережено приватно. Натисни «🚀 Опублікувати»." if value else
            "VIN пропущено. Натисни «🚀 Опублікувати».",
            reply_markup=CREATE_KEYBOARD,
        )
        return True
    return False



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
        escaped_line = html.escape(clean_line)
        if first_text_line or "$" in clean_line:
            result_lines.append(f"<b>{escaped_line}</b>")
        else:
            result_lines.append(escaped_line)
        first_text_line = False
    return "\n".join(result_lines).strip()


def build_caption(user_caption):
    top_text = format_user_caption(user_caption)
    phone = html.escape(PHONE)
    seller = html.escape(SELLER_NAME)
    fixed_bottom = f'📞 Тел. (Viber): <a href="tel:{PHONE_LINK}"><b>{phone}</b></a> - <b>{seller}</b>\n\n🏦 <a href="{CREDIT_URL}">КРЕДИТ</a>\n📍 <a href="{LOCATION_URL}">РОЗТАШУВАННЯ</a>\n🎵 <a href="{TIKTOK_URL}">TIKTOK</a>\n\n📸 Фото авто, відео, яким воно приїхало, а також відео виявлення та усунення несправностей — <b>кнопка нижче 👇</b>'
    if top_text:
        return top_text + "\n\n" + fixed_bottom
    return fixed_bottom


def make_topic_name(caption):
    if not caption:
        return "Автомобіль"
    clean = re.sub("<[^>]+>", "", caption)
    clean = html.unescape(clean)
    lines = [line.strip() for line in clean.splitlines() if line.strip()]
    if lines:
        name = lines[0]
    else:
        name = "Автомобіль"
    name = re.sub("\\s+", " ", name).strip()
    if len(name) > 120:
        name = name[:120].rstrip()
    return name or "Автомобіль"


async def post_init(application: Application):
    global CHANNEL_NUMERIC_ID
    global HISTORY_NUMERIC_ID
    try:
        channel = await application.bot.get_chat(CHANNEL_ID)
        CHANNEL_NUMERIC_ID = channel.id
        log.info("Main channel: %s (%s)", CHANNEL_ID, CHANNEL_NUMERIC_ID)
    except Exception as e:
        log.exception("Не вдалося отримати основний канал: %s", e)
    try:
        history_chat = await application.bot.get_chat(HISTORY_CHAT_ID)
        HISTORY_NUMERIC_ID = history_chat.id
        log.info("History chat: %s (%s)", HISTORY_CHAT_ID, HISTORY_NUMERIC_ID)
        is_forum = getattr(history_chat, "is_forum", False)
        if not is_forum:
            log.warning("Група історії не має увімкнених гілок.")
    except Exception as e:
        log.exception("Не вдалося отримати групу історії: %s", e)
    await restore_media_notices(application)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_chat:
        return
    if update.effective_chat.type != "private":
        return
    if not update.message:
        return
    if not update.effective_user:
        return
    if context.args and re.fullmatch("w_[0-9]+", context.args[0]):
        return await watch_start(update, context, context.args[0][2:])
    if context.args and re.fullmatch("[rps]_[0-9]+", context.args[0]):
        await start_customer(update, context, context.args[0])
        return
    if update.effective_user.id not in ADMIN_IDS:
        await update.message.reply_text(
            "🚘 Your Best Auto. Вибери автомобіль у каналі й натисни «💬 НАПИСАТИ НАМ».",
            reply_markup=ReplyKeyboardRemove(),
        )
        return
    await update.message.reply_text(
        "🚘 Your Best Auto\n\nНатисни «🚘 Нове оголошення».", reply_markup=MAIN_KEYBOARD
    )


async def chatid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_chat:
        return
    if not update.message:
        return
    await update.message.reply_text(f"Chat ID: {update.effective_chat.id}")


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_chat:
        return
    if update.effective_chat.type != "private":
        return
    if not update.message:
        return
    if not update.effective_user:
        return
    user_id = update.effective_user.id
    if user_id not in ADMIN_IDS:
        await customer_message(update, context)
        return
    if await handle_admin_reply(update, context):
        return
    text = (update.message.text or "").strip()
    try:
        if await handle_admin_vin(update, context, text):
            return
    except Exception:
        log.exception("VIN admin action failed")
        return await update.message.reply_text("Не вдалося виконати дію з VIN. Спробуй ще раз.")
    if text == ROAD_NEW:
        try:
            road_channel()
        except ValueError as e:
            return await update.message.reply_text(str(e))
        new_session(user_id)
        sessions[user_id]["mode"] = "road"
        return await update.message.reply_text(
            "Надішли фото або відео з назвою авто, описом і очікуваною датою прибуття. Додай решту матеріалів і натисни «🚀 Опублікувати».",
            reply_markup=CREATE_KEYBOARD,
        )
    if text == SOLD_MENU:
        try:
            await archive_menu(update.message, context.bot)
        except Exception:
            log.exception("Archive menu failed")
            await update.message.reply_text("Не вдалося завантажити список авто.")
        return
    if text == "🚧 Нове авто у підготовці":
        if not PREP_CHANNEL_ID:
            await update.message.reply_text("Налаштуй PREP_CHANNEL_ID у Render.")
            return
        new_session(user_id)
        sessions[user_id]["mode"] = "prep"
        await update.message.reply_text(
            "Надішли головне фото/відео з назвою авто та описом підготовки, потім додаткові матеріали. Натисни «🚀 Опублікувати».",
            reply_markup=CREATE_KEYBOARD,
        )
        return
    if text in ("📋 Авто у підготовці", ROAD_LIST):
        try:
            data = await load_preps(context.bot)
        except Exception as e:
            await update.message.reply_text(f"❌ Помилка бази: {e}")
            return
        active = [
            (k, v)
            for k, v in data.items()
            if k.isdigit() and stage(v) == ("road" if text == ROAD_LIST else "prep")
        ]
        if not active:
            await update.message.reply_text(
                "Немає авто в дорозі." if text == ROAD_LIST else "Немає авто у підготовці."
            )
            return
        for k, v in active:
            await reply_with_prep_card(
                update.message, context.bot, k, v, listing_records(data).get(current_token(k, v))
            )
        return
    if text == "🚘 Нове оголошення":
        new_session(user_id)
        await update.message.reply_text(
            "📸 Надішли головне фото або відео ОДРАЗУ разом із верхньою частиною оголошення.\n\nВерхній текст пиши як хочеш.\n\n✅ Перший рядок бот автоматично зробить жирним.\n✅ Рядок із ціною, де є $, теж буде жирним.\n\nТелефон, Viber, КРЕДИТ, РОЗТАШУВАННЯ, TIKTOK та текст про фото/відео бот додасть сам.",
            reply_markup=CREATE_KEYBOARD,
        )
        return
    if text == "❌ Скасувати":
        cancel_session(user_id)
        await update.message.reply_text("❌ Оголошення скасовано.", reply_markup=MAIN_KEYBOARD)
        return
    if text == "🚀 Опублікувати":
        session = sessions.get(user_id)
        if not session:
            await update.message.reply_text(
                "Спочатку натисни «🚘 Нове оголошення».", reply_markup=MAIN_KEYBOARD
            )
            return
        if session.get("requires_text") or (
            session.get("mode") == "edit" and (not session.get("changed"))
        ):
            return await update.message.reply_text("Спочатку надішли новий текст оголошення.")
        if session.get("replace"):
            return await update.message.reply_text("Надішли нове головне фото або відео.")
        if not session["media"]:
            await update.message.reply_text("Спочатку надішли головне фото або відео.")
            return
        if not session["caption"] and session.get("mode") != "add":
            await update.message.reply_text(
                "До головного фото або відео потрібно додати текст оголошення."
            )
            return
        if session.get("mode") in (None, "road", "prep") and "vin" not in session:
            session["awaiting_vin"] = True
            return await update.message.reply_text(
                "Введи VIN автомобіля (17 символів). Його бачитимеш лише ти. Клієнту бот надішле VIN лише на прохання.",
                reply_markup=ReplyKeyboardMarkup([[VIN_SKIP], ["❌ Скасувати"]], resize_keyboard=True),
            )
        await update.message.reply_text("⏳ Створюю історію автомобіля та публікую оголошення...")
        try:
            if session.get("mode") in ("prep", "add", "sale", "road", "move", "edit"):
                result = await publish_preparation(context, session)
                cancel_session(user_id)
                await update.message.reply_text(result, reply_markup=MAIN_KEYBOARD)
                return
            result = await publish_post(context, session)
            cancel_session(user_id)
            await update.message.reply_text(
                "✅ Оголошення опубліковано.\n\n📂 Створено окрему гілку для автомобіля.\n📸 Фото та відео додані в історію автомобіля.",
                reply_markup=MAIN_KEYBOARD,
            )
            log.info("Published. History URL: %s", result["history_url"])
        except Exception as e:
            log.exception("Publish error: %s", e)
            await update.message.reply_text(
                f"❌ Помилка публікації:\n\n{e}", reply_markup=CREATE_KEYBOARD
            )
        return
    draft = sessions.get(user_id, {})
    if draft.get("mode") in ("edit", "move", "sale") and text:
        if text == REPLACE and draft["mode"] != "edit":
            if draft.get("uploaded"):
                return await update.message.reply_text(
                    "Матеріали вже в історії. Скасуй і почни перенесення знову."
                )
            draft["replace"] = True
            return await update.message.reply_text("Надішли нове головне фото або відео.")
        draft.update(caption=text, changed=True, requires_text=False)
        return await update.message.reply_text(
            "✅ Новий опис у чернетці. Для підтвердження натисни «🚀 Опублікувати»."
        )
    if user_id in sessions:
        await update.message.reply_text(
            "Текст оголошення потрібно додати в підпис до головного фото або відео.",
            reply_markup=CREATE_KEYBOARD,
        )
    else:
        await update.message.reply_text("Натисни «🚘 Нове оголошення».", reply_markup=MAIN_KEYBOARD)


async def media_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_chat:
        return
    if update.effective_chat.type != "private":
        return
    if not update.message:
        return
    if not update.effective_user:
        return
    if getattr(update.message, "is_automatic_forward", False):
        return
    user_id = update.effective_user.id
    if user_id not in ADMIN_IDS:
        await customer_message(update, context)
        return
    if await handle_admin_reply(update, context):
        return
    session = sessions.get(user_id)
    if not session:
        try:
            if await archive_forward(update.message, context.bot):
                return
        except Exception:
            log.exception("Archive import failed")
            await update.message.reply_text(
                "Не вдалося підготувати попередній перегляд. Перенесення скасовано."
            )
            return
    if not session:
        await update.message.reply_text(
            "Спочатку натисни «🚘 Нове оголошення».", reply_markup=MAIN_KEYBOARD
        )
        return
    if session.get("mode") == "edit":
        return await update.message.reply_text("Для редагування надішли текст.")
    if len(session["media"]) >= MAX_MEDIA and (not session.get("replace")):
        await update.message.reply_text(f"⚠️ Максимум {MAX_MEDIA} фото/відео.")
        return
    media_type = None
    file_id = None
    if update.message.photo:
        media_type = "photo"
        file_id = update.message.photo[-1].file_id
    elif update.message.video:
        media_type = "video"
        file_id = update.message.video.file_id
    else:
        return
    if session.get("mode") in ("move", "sale"):
        cap = (update.message.caption or "").strip()
        if (
            session.pop("replace", False)
            or not session["media"]
            or (
                cap
                and session.get("requires_text")
                and session.get("reuse")
                and (len(session["media"]) == 1)
                and (not session.get("uploaded"))
            )
        ):
            session["media"][:1] = [(media_type, file_id)]
            session["reuse"] = False
            if cap:
                session.update(caption=cap, requires_text=False)
            return await update.message.reply_text(
                "✅ Головне фото/відео змінено.", reply_markup=move_keyboard()
            )
        session["media"].append((media_type, file_id))
        return await update.message.reply_text(
            "✅ Додано до чернетки історії.", reply_markup=move_keyboard()
        )
    if len(session["media"]) == 0:
        caption = update.message.caption or ""
        if not caption.strip() and session.get("mode") != "add":
            await update.message.reply_text(
                "⚠️ До головного фото або відео потрібно додати верхню частину оголошення.",
                reply_markup=CREATE_KEYBOARD,
            )
            return
        session["media"].append((media_type, file_id))
        session["caption"] = caption
        await update.message.reply_text(
            "✅ Головне фото/відео та текст оголошення додані.\n\nТепер надсилай додаткові фото та відео.\n\nКоли все готово — натисни «🚀 Опублікувати».",
            reply_markup=CREATE_KEYBOARD,
        )
        return
    session["media"].append((media_type, file_id))
    count = len(session["media"])
    await update.message.reply_text(f"✅ Додано: {count}/{MAX_MEDIA}", reply_markup=CREATE_KEYBOARD)


async def send_single_media_to_topic(context: ContextTypes.DEFAULT_TYPE, topic_id, media_item, photo_caption=None):
    kind, file_id = media_item
    if kind == "photo":
        await context.bot.send_photo(
            chat_id=HISTORY_CHAT_ID, photo=file_id, caption=photo_caption, message_thread_id=topic_id
        )
    elif kind == "video":
        await context.bot.send_video(
            chat_id=HISTORY_CHAT_ID, video=file_id, message_thread_id=topic_id
        )


async def upload_media_to_topic(context: ContextTypes.DEFAULT_TYPE, topic_id, media, photo_caption=None):
    if not media:
        return
    index = 0
    while index < len(media):
        remaining_count = len(media) - index
        if remaining_count == 1:
            await send_single_media_to_topic(context, topic_id, media[index], photo_caption)
            index += 1
            await asyncio.sleep(0.5)
            continue
        batch_size = min(10, remaining_count)
        batch = media[index : index + batch_size]
        group = []
        caption = photo_caption
        for kind, file_id in batch:
            if kind == "photo":
                group.append(InputMediaPhoto(media=file_id, caption=caption))
                caption = None
            elif kind == "video":
                group.append(InputMediaVideo(media=file_id))
        if group:
            await context.bot.send_media_group(
                chat_id=HISTORY_CHAT_ID, message_thread_id=topic_id, media=group
            )
        index += len(batch)
        await asyncio.sleep(1)


async def create_history_topic(context: ContextTypes.DEFAULT_TYPE, caption):
    topic_name = make_topic_name(caption)
    log.info("Creating history topic: %s", topic_name)
    topic = await context.bot.create_forum_topic(chat_id=HISTORY_CHAT_ID, name=topic_name)
    topic_id = topic.message_thread_id
    if not topic_id:
        raise RuntimeError("Telegram створив гілку, але не повернув її ID.")
    history_url = f"https://t.me/{HISTORY_USERNAME}/{topic_id}"
    log.info("Topic created: id=%s url=%s", topic_id, history_url)
    return {"topic_id": topic_id, "topic_name": topic_name, "history_url": history_url}


async def publish_post(context: ContextTypes.DEFAULT_TYPE, session, data=None):
    if data is None:
        data = await load_preps(context.bot)
    media = session["media"]
    user_caption = session["caption"]
    if not media:
        raise RuntimeError("Немає фото або відео.")
    if not user_caption:
        raise RuntimeError("Немає тексту оголошення.")
    caption = build_caption(user_caption)
    if len(caption) > 1024:
        raise RuntimeError("Опис перевищує ліміт Telegram. Трохи скороти верхній текст.")
    topic_info = session.get("existing_topic") or await create_history_topic(context, user_caption)
    session["existing_topic"] = topic_info
    topic_id = topic_info["topic_id"]
    history_url = topic_info["history_url"]
    await upload_new(context, session, topic_info)
    token = f"s_{topic_id}"
    history_keyboard = await listing_keyboard(context.bot, history_url, token)
    first_type, first_file = media[0]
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
        raise RuntimeError("Невідомий тип головного медіафайлу.")
    register_listing(data, token, posted, first_type, first_file, caption, "HTML", topic_info)
    if "vin" in session:
        store_vin(data, token, session["vin"])
    if session.get("mode") != "sale":
        await save_preps(context.bot, data)
    log.info("Main post published: %s", posted.message_id)
    return {
        "channel_message_id": posted.message_id,
        "topic_id": topic_id,
        "channel_url": posted.link or telegram_post_url(CHANNEL_ID, posted.message_id),
        "history_url": history_url,
    }


PREP_TITLE = "⏳ У ПРОЦЕСІ ПІДГОТОВКИ"
OLD_PREP_TITLE = re.compile(
    "^[ \\t]*(?:🚧|⏳|⌛|🛠|⚙|🔧)?\\ufe0f?[ \\t]*(?:АВТО|АВТОМОБІЛЬ)[ \\t]+[УВ][ \\t]+(?:ПРОЦЕСІ[ \\t]+)?ПІДГОТОВ(?:ЦІ|КИ)[ \\t]*$",
    re.I,
)


def prep_title_edit(text, entities):
    from copy import copy

    old, sep, rest = text.partition("\n")
    if old == PREP_TITLE or not OLD_PREP_TITLE.fullmatch(old):
        return None
    new = PREP_TITLE + sep + rest
    if len(new) > 1024:
        raise ValueError("підпис перевищить 1024 символи")
    old_len = len(old.encode("utf-16-le")) // 2
    delta = len(PREP_TITLE.encode("utf-16-le")) // 2 - old_len
    result = []
    for entity in entities or []:
        part = copy(entity)
        if part.offset >= old_len:
            part.offset += delta
        elif part.offset == 0 and part.length >= old_len:
            part.length += delta
        elif part.offset + part.length > old_len:
            raise ValueError("нестандартне форматування заголовка")
        else:
            continue
        result.append(part)
    return (new, result)


async def updateprep(update, context):
    if (
        not update.message
        or update.effective_chat.type != "private"
        or update.effective_user.id not in ADMIN_IDS
    ):
        return
    msg, bot = (update.message, context.bot)
    client = None
    changed, skipped, failed = ([], 0, [])
    dirty = False
    try:
        chat = await bot.get_chat(PREP_CHANNEL_ID)
        if (
            chat.type != "channel"
            or chat.id == (await bot.get_chat(CHANNEL_ID)).id
            or chat.id == (await bot.get_chat(SOLD_CHANNEL_ID)).id
        ):
            raise ValueError("Перевір PREP_CHANNEL_ID.")
        data = await load_preps(bot)
        records = {}
        ids = set()
        for key, item in data.items():
            if key.isdigit() and item.get("prep_chat") == chat.id and item.get("prep_message"):
                ids.add(int(item["prep_message"]))
        for key, rec in listing_records(data).items():
            if key.startswith("p_") and rec.get("chat") == chat.id and rec.get("message"):
                mid = int(rec["message"])
                ids.add(mid)
                records[mid] = rec
        if context.args:
            ids = set()
            for arg in context.args:
                match = re.fullmatch("https://t\\.me/([\\w]+)/([1-9]\\d*)/?", arg, re.I)
                if not match or match[1].lower() != (chat.username or "").lower():
                    raise ValueError("Надішли /updateprep і посилання саме з каналу підготовки.")
                ids.add(int(match[2]))
        if not ids:
            await msg.reply_text("У базі немає дописів. Надішли /updateprep і посилання на допис.")
            return
        if TELEGRAM_API_ID and TELEGRAM_API_HASH and chat.username:
            try:
                from telethon import TelegramClient, utils
                from telethon.sessions import MemorySession
                from telethon.tl.functions.messages import EditMessageRequest

                client = TelegramClient(MemorySession(), int(TELEGRAM_API_ID), TELEGRAM_API_HASH)
                await client.start(bot_token=BOT_TOKEN)
                peer = await client.get_input_entity("@" + chat.username)
                if utils.get_peer_id(peer) != chat.id:
                    raise ValueError("Канал не збігається.")
            except Exception:
                log.warning("Using private preview for heading refresh", exc_info=True)
                if client:
                    await client.disconnect()
                client = None
        await msg.reply_text(
            f"Перевіряю дописи у підготовці ({len(ids)})."
            + (
                ""
                if client
                else " Для читання актуальних підписів тимчасово пересилатиму дописи сюди."
            )
        )
        for mid in sorted(ids):
            temp = None
            rec = records.get(mid)
            try:
                if client:
                    live = await client.get_messages(peer, ids=mid)
                    if not live or not (live.video or live.photo):
                        skipped += 1
                        continue
                    text = live.message or ""
                    edit = prep_title_edit(text, live.entities)
                    if edit:
                        new, entities = edit
                        await client(
                            EditMessageRequest(
                                peer=peer,
                                id=mid,
                                message=new,
                                entities=entities,
                                reply_markup=live.reply_markup,
                                invert_media=getattr(live, "invert_media", None),
                            )
                        )
                else:
                    temp = await bot.forward_message(
                        chat_id=msg.chat_id,
                        from_chat_id=chat.id,
                        message_id=mid,
                        disable_notification=True,
                    )
                    text = temp.caption or ""
                    edit = prep_title_edit(text, [])
                    if edit:
                        from types import SimpleNamespace
                        from telegram import MessageEntity

                        new, parts = prep_title_edit(
                            text,
                            [SimpleNamespace(**e.to_dict()) for e in temp.caption_entities or []],
                        )
                        if not temp.reply_markup:
                            raise ValueError("не вдалося перевірити кнопки")
                        kwargs = {}
                        if getattr(temp, "show_caption_above_media", False):
                            kwargs["show_caption_above_media"] = True
                        await bot.edit_message_caption(
                            chat_id=chat.id,
                            message_id=mid,
                            caption=new,
                            caption_entities=[MessageEntity.de_json(vars(p), bot) for p in parts],
                            reply_markup=temp.reply_markup,
                            **kwargs,
                        )
                if edit:
                    changed.append(mid)
                    text = edit[0]
                else:
                    skipped += 1
                if rec and text.partition("\n")[0] == PREP_TITLE and (rec.get("caption") != text):
                    rec.update(caption=text, parse_mode=None)
                    dirty = True
            except Exception as exc:
                if "message to forward not found" in str(exc).lower():
                    skipped += 1
                else:
                    failed.append(str(mid))
                    log.exception("Preparation heading failed for %s", mid)
            finally:
                if temp:
                    try:
                        await bot.delete_message(chat_id=msg.chat_id, message_id=temp.message_id)
                    except TelegramError:
                        log.warning("Temporary private preview retained")
                await asyncio.sleep(0.45 if client else 1.15)
        report = f"Оновлено {len(changed)}. Пропущено {skipped}."
        if failed:
            report += "\nНе оновлено дописи № " + ", ".join(failed)[:2800]
        if dirty:
            try:
                await save_preps(bot, data)
            except Exception:
                report += "\nНе вдалося синхронізувати базу. Повтори команду."
        await msg.reply_text(report)
    except Exception as exc:
        log.exception("Preparation heading update failed")
        await msg.reply_text(f"Оновлено {len(changed)}. Помилка: {exc}")
    finally:
        if client:
            await client.disconnect()


INBOX_ADMIN_ID = os.getenv("INBOX_ADMIN_ID", "").strip()
TELEGRAM_API_ID = os.getenv("TELEGRAM_API_ID", "").strip()
TELEGRAM_API_HASH = os.getenv("TELEGRAM_API_HASH", "").strip()
CONTACT_BUTTON_TEXT = "💬 НАПИСАТИ НАМ"


def inbox_admin():
    if INBOX_ADMIN_ID:
        recipient = int(INBOX_ADMIN_ID)
        if recipient in ADMIN_IDS:
            return recipient
        raise RuntimeError("INBOX_ADMIN_ID має бути серед ADMIN_IDS.")
    if len(ADMIN_IDS) == 1:
        return next(iter(ADMIN_IDS))
    raise RuntimeError("Налаштуй INBOX_ADMIN_ID у Render.")


def listing_records(data):
    return data.setdefault("_listings", {})


def customer_records(data):
    return data.setdefault("_customers", {})


async def listing_keyboard(bot, history_url, token):
    inbox_admin()
    me = await bot.get_me()
    if not me.username:
        raise RuntimeError("Не вдалося отримати username бота.")
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(HISTORY_BUTTON_TEXT, url=history_url)],
            *(
                [
                    [
                        InlineKeyboardButton(
                            "🔔 СТЕЖИТИ ЗА АВТО",
                            callback_data=f"watchpost:{token[2:]}",
                        )
                    ]
                ]
                if token.startswith(("r_", "p_"))
                else []
            ),
            [
                InlineKeyboardButton(
                    CONTACT_BUTTON_TEXT, url=f"https://t.me/{me.username}?start={token}"
                )
            ],
        ]
    )


def register_listing(data, token, posted, kind, file_id, caption, parse_mode, topic):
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


async def show_listing(bot, recipient, record, forward=True):
    try:
        if forward:
            return await bot.forward_message(
                chat_id=recipient, from_chat_id=record["chat"], message_id=record["message"]
            )
        return await bot.copy_message(
            chat_id=recipient, from_chat_id=record["chat"], message_id=record["message"]
        )
    except TelegramError:
        kind = record["kind"]
        send = bot.send_video if kind == "video" else bot.send_photo
        args = {"chat_id": recipient, kind: record["file"], "caption": record["caption"]}
        if record.get("parse_mode"):
            args["parse_mode"] = record["parse_mode"]
        return await send(**args)


async def start_customer(update, context, token):
    user = update.effective_user
    if user.id in ADMIN_IDS:
        await update.message.reply_text(
            "Для перевірки кнопки «Написати нам» використай інший Telegram-акаунт, який не є адміністратором бота.",
            reply_markup=MAIN_KEYBOARD,
        )
        return
    try:
        inbox_admin()
        data = await load_preps(context.bot)
        record = listing_records(data).get(token)
        if not record:
            await update.message.reply_text(
                "Оголошення не знайдено. Перейди до каналу й натисни «Написати нам» під актуальним авто."
            )
            return
        customer_records(data)[str(user.id)] = token
        await save_preps(context.bot, data)
        await show_listing(context.bot, user.id, record, forward=False)
        await update.message.reply_text(
            "Вітаємо! Напишіть своє запитання щодо цього автомобіля.",
            reply_markup=ReplyKeyboardRemove(),
        )
    except Exception:
        log.exception("Could not start customer inquiry")
        await update.message.reply_text("Не вдалося відкрити звернення. Спробуйте пізніше.")


async def customer_message(update, context):
    user = update.effective_user
    message = update.message
    auto_vin = None
    try:
        data = await load_preps(context.bot)
        token = customer_records(data).get(str(user.id))
        record = listing_records(data).get(token)
        if not record:
            await message.reply_text(
                "Виберіть конкретний автомобіль у каналі та натисніть «💬 НАПИСАТИ НАМ»."
            )
            return
        recipient = inbox_admin()
        requested = is_active_listing(data, token, record) and vin_requested(message.text)
        needs_approval = requested and token.startswith(("r_", "p_"))
        if requested and token.startswith("s_"):
            value = vehicle_vin(data, token)
            if value:
                await message.reply_text(f"VIN автомобіля:\n<code>{value}</code>", parse_mode="HTML")
                auto_vin = value
        await show_listing(context.bot, recipient, record)
        name = user.full_name
        if user.username:
            name += f" (@{user.username})"
        header = f"🔔 НОВЕ ЗВЕРНЕННЯ КЛІЄНТА\n\n👤 {name}\n"
        if auto_vin:
            header += f"✅ Автоматична відповідь бота:\nVIN автомобіля: {auto_vin}\n"
        rows = [[InlineKeyboardButton(
            "💬 ВІДПОВІСТИ КЛІЄНТУ", callback_data=f"inbox:{user.id}:{token}"
        )]]
        if needs_approval:
            header += "🔐 Клієнт запросив VIN. Потрібне твоє підтвердження.\n"
            rows.insert(0, [InlineKeyboardButton(
                "✅ НАДАТИ VIN", callback_data=f"vinshare:{user.id}:{token}:{message.message_id}"
            )])
        keyboard = InlineKeyboardMarkup(rows)
        if message.text and len((header + "\n💬 " + message.text).encode("utf-16-le")) // 2 <= 4096:
            await context.bot.send_message(
                recipient, header + "\n💬 " + message.text, reply_markup=keyboard
            )
        else:
            await context.bot.send_message(
                recipient, header + "\n📎 Повідомлення клієнта нижче.", reply_markup=keyboard
            )
            await context.bot.copy_message(recipient, user.id, message.message_id)
        if not auto_vin:
            await message.reply_text("✅ Ваше повідомлення надіслано.")
    except Exception:
        log.exception("Customer inquiry failed")
        await message.reply_text(
            "VIN надіслано. Не вдалося передати звернення продавцю. Спробуйте пізніше."
            if auto_vin else "Не вдалося підтвердити надсилання. Спробуйте пізніше."
        )


async def approve_customer_vin(update, context):
    q = update.callback_query
    if q.from_user.id not in ADMIN_IDS or not q.message or q.message.chat.type != "private":
        return await q.answer("Доступ обмежено", show_alert=True)
    _, customer, token, request_id = q.data.split(":")
    # Each approval is tied to one exact customer, listing and inbound message.
    receipt = f"{customer}:{token}:{request_id}"
    try:
        data = await load_preps(context.bot)
        record = listing_records(data).get(token)
        if (
            not token.startswith(("r_", "p_"))
            or not is_active_listing(data, token, record)
            or customer_records(data).get(customer) != token
        ):
            return await q.answer("Авто або звернення змінилося. Відповідай вручну.", show_alert=True)
        confirmed = data.get("_vin_share_receipts", {})
        recently_sent = context.bot_data.setdefault("_vin_recent_shares", set())
        if receipt in confirmed or receipt in recently_sent:
            return await q.answer("VIN уже надіслано.", show_alert=True)
        value = vehicle_vin(data, token)
        if not value:
            await q.answer("VIN ще не внесено.", show_alert=True)
            return await q.message.reply_text(
                "Спочатку внеси VIN автомобіля. Після збереження натисни «НАДАТИ VIN» у зверненні ще раз.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(
                    "✏️ Внести VIN", callback_data=f"vin:edit:{token}"
                )]]),
            )
        await q.answer()
        await context.bot.send_message(
            int(customer), f"VIN автомобіля:\n<code>{value}</code>", parse_mode="HTML"
        )
        recently_sent.add(receipt)
        data.setdefault("_vin_share_receipts", {})[receipt] = True
        try:
            await save_preps(context.bot, data)
        except Exception:
            log.exception("VIN approval receipt save failed")
        try:
            await q.edit_message_reply_markup(reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("💬 ВІДПОВІСТИ КЛІЄНТУ", callback_data=f"inbox:{customer}:{token}")]
            ]))
        except TelegramError:
            log.warning("Could not remove VIN approval button", exc_info=True)
        await q.message.reply_text(
            f"✅ VIN надіслано клієнту.\n{record.get('name', '')}\nVIN: {value}"
        )
    except Exception:
        log.exception("VIN approval failed")
        await q.message.reply_text("Не вдалося підтвердити надсилання VIN. Перевір звернення.")

async def inbox_reply(update, context):
    q = update.callback_query
    if q.from_user.id not in ADMIN_IDS or not q.message or q.message.chat.type != "private":
        await q.answer("Доступ обмежено", show_alert=True)
        return
    _, customer, token = q.data.split(":")
    try:
        data = await load_preps(context.bot)
        record = listing_records(data).get(token)
        if not record:
            await q.answer("Оголошення не знайдено", show_alert=True)
            return
        await q.answer()
        await q.message.reply_text(
            f"Відповідь щодо {record['name']}.\nНапиши відповідь на це повідомлення.\n\nYBA_REPLY:{customer}:{token}",
            reply_markup=ForceReply(
                selective=True, input_field_placeholder="Напиши відповідь клієнту"
            ),
        )
    except Exception:
        log.exception("Could not start admin reply")
        await q.message.reply_text("Не вдалося відкрити відповідь.")


async def handle_admin_reply(update, context):
    message = update.message
    original = message.reply_to_message
    if not original or not original.from_user or original.from_user.id != context.bot.id:
        return False
    match = re.search("\\nYBA_REPLY:([0-9]+):([rps]_[0-9]+)$", original.text or "")
    if not match:
        return False
    customer, token = match.groups()
    try:
        data = await load_preps(context.bot)
        record = listing_records(data).get(token)
        if not record:
            raise RuntimeError("Оголошення не знайдено.")
        prefix = f"🚘 Your Best Auto — {record['name']}\n\n"
        if message.text and len((prefix + message.text).encode("utf-16-le")) // 2 <= 4096:
            await context.bot.send_message(int(customer), prefix + message.text)
        else:
            await context.bot.send_message(int(customer), prefix.rstrip())
            await context.bot.copy_message(int(customer), message.chat_id, message.message_id)
        await message.reply_text("✅ Відповідь надіслано клієнту.", reply_markup=MAIN_KEYBOARD)
    except Exception:
        log.exception("Admin reply failed")
        await message.reply_text(
            "❌ Не вдалося надіслати відповідь. Можливо, клієнт заблокував бота або виникла помилка зв'язку."
        )
    return True


async def other_message(update, context):
    if (
        not update.effective_user
        or not update.effective_chat
        or update.effective_chat.type != "private"
        or (not update.message)
    ):
        return
    if update.effective_user.id in ADMIN_IDS:
        await handle_admin_reply(update, context)
    else:
        await customer_message(update, context)


async def delete_preparation_post(bot, item, channel=PREP_CHANNEL_ID):
    chat_id = int(item["prep_chat"])
    message_id = int(item["prep_message"])
    chat = await bot.get_chat(channel)
    if chat.id != chat_id or chat.type != "channel":
        raise RuntimeError("Видалення зупинено: допис не належить очікуваному каналу.")
    try:
        if await bot.delete_message(chat_id=chat_id, message_id=message_id):
            return
    except TelegramError as exc:
        if "message to delete not found" in str(exc).lower():
            return
        log.warning("Bot API deletion failed; trying MTProto.")
    if not TELEGRAM_API_ID or not TELEGRAM_API_HASH:
        raise RuntimeError("Для старих дописів потрібні TELEGRAM_API_ID та TELEGRAM_API_HASH.")
    from telethon import TelegramClient, utils
    from telethon.sessions import MemorySession
    from telethon.tl.functions.channels import DeleteMessagesRequest

    if not chat.username:
        raise RuntimeError("Для MTProto потрібне публічне ім'я каналу.")
    client = TelegramClient(MemorySession(), int(TELEGRAM_API_ID), TELEGRAM_API_HASH)
    try:
        await client.start(bot_token=BOT_TOKEN)
        peer = await client.get_input_entity("@" + chat.username)
        if utils.get_peer_id(peer) != chat_id:
            raise RuntimeError("MTProto: ідентифікатор каналу не збігається.")
        await client(DeleteMessagesRequest(channel=peer, id=[message_id]))
        remaining = await client.get_messages(peer, ids=message_id)
        if remaining is not None and getattr(remaining, "message", None) is not None:
            raise RuntimeError("MTProto не підтвердив видалення допису.")
    finally:
        await client.disconnect()


SOLD_CHANNEL_ID = os.getenv("SOLD_CHANNEL_ID") or "@YourBestAuto_SoldCars"
SOLD_MENU = "✅ Перенести у продані"
_AMOUNT = "(?:\\d{1,3}(?:[ .,'’\\u00a0\\u202f]\\d{3})+|\\d+)(?:[.,]\\d{1,2})?"
_CURRENCY = "(?:USD|EUR|UAH|грн\\.?|дол(?:ар(?:ів|и)?)?\\.?|євро|[$€₴])"
_LABEL = "(?:ціна|вартість|price)(?:\\s+(?:авто(?:мобіля)?|продажу))?\\s*[:=—–-]?\\s*"
_MONEY = re.compile(
    f"(?:[💰💵💲🤑🏷🔥]+️?\\s*)?(?:{_LABEL})?(?:{_CURRENCY}\\s*{_AMOUNT}(?:\\s*{_CURRENCY})?|{_AMOUNT}\\s*{_CURRENCY})|(?:[💰💵💲🏷]+️?\\s*|{_LABEL}){_AMOUNT}",
    re.I,
)



SOLD_TITLE = "✅ ПРОДАНО"

def sold_status_line(text):
    normalized = re.sub(r"^[\W_]+|[\W_]+$", "", text.strip().casefold()).strip()
    noun = r"(?:авто|автомобіль|автомобиль|машина)"
    sold = r"(?:продано|проданий|продане|продана|продан|проданный|проданное|sold)"
    return bool(re.fullmatch(r"(?:" + sold + r"|" + noun + r"\s+" + sold + r"|" + sold + r"\s+" + noun + r")", normalized))

def sold_caption_plan(text):
    """Prepend one canonical title; remove old standalone titles or title suffixes."""
    cuts = []
    position = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        if sold_status_line(body):
            cuts.append((position, position+len(line)))
        else:
            # Preserve the actual vehicle name if the old status was attached
            # to it by a separator (e.g. Ford Edge — Продано).
            for m in re.finditer(r"(?:\s*[—–|•:]\s*|\s+-\s+|\s+✅\s*)", body):
                if sold_status_line(body[m.end():]):
                    cuts.append((position+m.start(), position+len(body)))
                    break
                if sold_status_line(body[:m.start()]):
                    cuts.append((position, position+m.end()))
                    break
        position += len(line)
    chunks, cursor = [], 0
    for start, end in cuts:
        chunks.append(text[cursor:start])
        cursor = end
    chunks.append(text[cursor:])
    remaining = "".join(chunks)
    body = remaining.lstrip("\r\n")
    trimmed = len(remaining)-len(body)
    prefix = SOLD_TITLE+"\n\n"
    new = prefix+body
    if len(new.encode("utf-16-le"))//2 > 1024:
        raise ValueError("підпис перевищить 1024 символи; потрібно трохи скоротити опис")
    if new == text:
        return None
    ranges = [(len(text[:a].encode("utf-16-le"))//2,len(text[:b].encode("utf-16-le"))//2) for a,b in cuts]
    shift = len(prefix.encode("utf-16-le"))//2
    def map_offset(offset):
        removed = sum(max(0,min(offset,b)-a) for a,b in ranges if offset>a)
        return shift+max(0,offset-removed-trimmed)
    return new, map_offset

def sold_caption_edit(text, entities):
    from copy import copy
    plan = sold_caption_plan(text)
    if not plan:
        return None
    new, map_offset = plan
    result = []
    for entity in entities or []:
        a, b = map_offset(entity.offset), map_offset(entity.offset+entity.length)
        if b>a:
            part=copy(entity)
            part.offset,part.length=a,b-a
            result.append(part)
    return new,result

async def updatesold(update, context):
    """Owner-only explicit bulk maintenance, restricted to the sold channel."""
    if not update.message or update.effective_chat.type != "private" or update.effective_user.id not in ADMIN_IDS:
        return
    msg,bot=update.message,context.bot
    client=None
    changed=already=skipped=0
    failed=[]
    try:
        chat=await bot.get_chat(SOLD_CHANNEL_ID)
        if chat.type!="channel" or chat.id in (DB_CHANNEL_ID,(await bot.get_chat(CHANNEL_ID)).id,(await bot.get_chat(PREP_CHANNEL_ID)).id):
            raise ValueError("Перевір SOLD_CHANNEL_ID. Канал проданих має бути окремим.")
        data=await load_preps(bot)
        known={int(r["archive_id"]):r for r in listing_records(data).values()
               if r.get("archive_id") and r.get("archive_chat")==chat.id}
        args=list(context.args)
        scan_all=not args or args[0].lower()=="all"
        if args and args[0].lower()=="all":
            args.pop(0)
        explicit=set()
        for arg in args:
            m=re.fullmatch(r"https://t\.me/([\w]+)/([1-9]\d*)/?",arg,re.I)
            if not m or m[1].lower()!=(chat.username or "").lower():
                raise ValueError("Надішли посилання саме з каналу проданих автомобілів.")
            explicit.add(int(m[2]))
        limit=max(set(known)|explicit,default=0)
        if not limit:
            return await msg.reply_text("Надішли /updatesold all і посилання на найновіший проданий автомобіль.")
        if TELEGRAM_API_ID and TELEGRAM_API_HASH and chat.username:
            try:
                from telethon import TelegramClient, utils
                from telethon.sessions import MemorySession
                from telethon.tl.functions.messages import EditMessageRequest
                from telethon.tl.types import MessageEntityBold
                client=TelegramClient(MemorySession(),int(TELEGRAM_API_ID),TELEGRAM_API_HASH)
                await client.start(bot_token=BOT_TOKEN)
                peer=await client.get_input_entity("@"+chat.username)
                if utils.get_peer_id(peer)!=chat.id:
                    raise ValueError("Канал не збігається.")
            except Exception:
                log.warning("Sold title refresh: using private previews",exc_info=True)
                if client:
                    await client.disconnect()
                client=None
        if scan_all and limit>2000:
            return await msg.reply_text("Понад 2000 номерів дописів. Надішли /updatesold і посилання на вибрані оголошення.")
        scan_range=scan_all and (client or limit<=150)
        ids=sorted(set(range(1,limit+1)) if scan_range else ((set(known)|explicit) if scan_all else explicit))
        if not ids:
            return await msg.reply_text("Немає підтверджених дописів. Надішли /updatesold і посилання.")
        await msg.reply_text(f"Перевіряю старі оголошення (до {len(ids)} номерів). Зміню лише заголовок.")
        if client:
            for start in range(0,len(ids),50):
                batch=ids[start:start+50]
                live_posts=await client.get_messages(peer,ids=batch)
                for mid,live in zip(batch,live_posts):
                    if not live or not (live.photo or live.video) or not live.message:
                        skipped+=1
                        continue
                    # Unrecorded old posts must look like car listings (history
                    # button or existing sold heading); don't edit unrelated posts.
                    history_button=any(
                        HISTORY_USERNAME.casefold() in str(getattr(b,"url","")).casefold()
                        for row in (getattr(getattr(live,"reply_markup",None),"rows",None) or [])
                        for b in row.buttons
                    )
                    if mid not in known and mid not in explicit and not history_button and not any(sold_status_line(x) for x in live.message.splitlines()):
                        skipped+=1
                        continue
                    try:
                        edit=sold_caption_edit(live.message,live.entities)
                        if not edit:
                            already+=1
                            continue
                        new,entities=edit
                        entities.insert(0,MessageEntityBold(0,len(SOLD_TITLE.encode("utf-16-le"))//2))
                        await client(EditMessageRequest(peer=peer,id=mid,message=new,entities=entities,reply_markup=live.reply_markup,invert_media=getattr(live,"invert_media",None)))
                        changed+=1
                    except Exception:
                        log.exception("Sold heading failed for %s",mid)
                        failed.append(mid)
                    await asyncio.sleep(0.45)
        else:
            from types import SimpleNamespace
            from telegram import MessageEntity
            for mid in ids:
                temp=None
                try:
                    temp=await bot.forward_message(chat_id=msg.chat_id,from_chat_id=chat.id,message_id=mid,disable_notification=True)
                    if not (temp.photo or temp.video) or not temp.caption:
                        skipped+=1
                        continue
                    history_button=any(
                        HISTORY_USERNAME.casefold() in str(getattr(b,"url","")).casefold()
                        for row in (temp.reply_markup.inline_keyboard if temp.reply_markup else [])
                        for b in row
                    )
                    if mid not in known and mid not in explicit and not history_button and not any(sold_status_line(x) for x in temp.caption.splitlines()):
                        skipped+=1
                        continue
                    edit=sold_caption_edit(temp.caption,[SimpleNamespace(**e.to_dict()) for e in temp.caption_entities or []])
                    if not edit:
                        already+=1
                        continue
                    new,entities=edit
                    entities.insert(0,SimpleNamespace(type="bold",offset=0,length=len(SOLD_TITLE.encode("utf-16-le"))//2))
                    # Never strip history buttons if the forward didn't expose them.
                    markup=temp.reply_markup
                    if not markup and mid in known and known[mid].get("history_url"):
                        markup=archive_history(known[mid])
                    if not markup:
                        raise ValueError("не вдалося підтвердити кнопки старого допису")
                    kwargs={}
                    if getattr(temp,"show_caption_above_media",False):
                        kwargs["show_caption_above_media"]=True
                    await bot.edit_message_caption(chat_id=chat.id,message_id=mid,caption=new,caption_entities=[MessageEntity.de_json(vars(e),bot) for e in entities],reply_markup=markup,**kwargs)
                    changed+=1
                except Exception as exc:
                    if "message to forward not found" in str(exc).lower():
                        skipped+=1
                    else:
                        log.exception("Sold heading failed for %s",mid)
                        failed.append(mid)
                finally:
                    if temp:
                        try:
                            await bot.delete_message(chat_id=msg.chat_id,message_id=temp.message_id)
                        except TelegramError:
                            pass
                    await asyncio.sleep(1.15)
        report=f"✅ Оновлено: {changed}. Уже з потрібним заголовком: {already}. Пропущено: {skipped}."
        if failed:
            report+="\nНе оновлено № "+", ".join(map(str,failed))[:2500]
        if scan_all and not client:
            report+="\nБез MTProto старі дописи, кнопки яких не вдалося підтвердити, залишено без змін. Для інших надішли /updatesold і посилання."
        await msg.reply_text(report)
    except Exception as e:
        log.exception("Updatesold failed")
        await msg.reply_text(f"Оновлено {changed}. Помилка: {e}")
    finally:
        if client:
            await client.disconnect()

def archive_caption(caption):
    head, marker, tail = caption.partition("📞 Тел. (Viber)")
    clean = []
    for line in head.splitlines():
        bold = line.startswith("<b>") and line.endswith("</b>")
        raw = line[3:-4] if bold else line
        visible = html.unescape(re.sub("<[^>]*>", "", raw))
        visible = re.sub("[\\u200b-\\u200f\\ufeff\\ufe0f]", "", visible)
        if sold_status_line(visible):
            continue
        if re.match("^\\s*[💰💵💲🤑]\\s*", visible) and (
            _MONEY.search(visible) or re.search("під\\s+завдатком|[$€₴]", visible, re.I)
        ):
            continue
        if re.search("\\bпід\\s+завдатком\\b", visible, re.I):
            raw = re.sub("\\bпід\\s+завдатком\\b", "", visible, flags=re.I)
            raw = raw.strip(" \t|•:–—-,💰💵💲️🔒✅❗")
            if not raw or re.fullmatch("[\\W_]*(?:USD|UAH|EUR|грн)?[\\W_]*", raw, re.I):
                continue
            raw = html.escape(raw)
            if not _MONEY.search(raw):
                raw = raw.strip(" \t|•:–—-,💰💵💲️$€₴")
                clean.append(f"<b>{raw}</b>" if bold else raw)
                continue
        raw = re.sub("\\b((?:19|20)\\d{2})\\s+([$€₴])(?=\\s*\\d)", "\\1 | \\2", raw)
        if not _MONEY.search(raw):
            clean.append(line)
            continue
        body = _MONEY.sub("", raw).strip(" \t|•:–—-,💰💵💲️")
        body = re.sub("^(?:ціна|вартість|price)\\s*[:=—–-]?\\s*$", "", body, flags=re.I)
        if not body or re.fullmatch("[\\W_]*(?:торг|договірна)?[\\W_]*", body, re.I):
            continue
        clean.append(f"<b>{body}</b>" if bold else body)
    top = re.sub("\\n{3,}", "\n\n", "\n".join(clean).strip())
    body = (top + ("\n\n" if top and marker else "") + marker + tail).strip()
    if not body:
        return ""
    return f"<b>{SOLD_TITLE}</b>\n\n{body}"


def archive_keys(rows):
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(label, callback_data="archive:" + action)] for label, action in rows]
    )


async def archive_menu(message, bot, page=0):
    from telegram.error import RetryAfter

    data = await load_preps(bot)
    items = [
        (k, r)
        for k, r in listing_records(data).items()
        if re.fullmatch("s_\\d+", k) and (not r.get("archive_done"))
    ]
    items.sort(key=lambda pair: pair[1]["message"], reverse=True)
    await message.reply_text(
        f"🚘 Оголошень у базі: {len(items)}. Обери авто під відео або фото.\nЯкщо авто немає, перешли сюди допис з основного каналу, не приховуючи автора."
    )
    for key, rec in items:
        url = rec.get("history_url") or f"https://t.me/{HISTORY_USERNAME}/{rec['topic']}"
        label = "🔄 ВИДАЛИТИ ОРИГІНАЛ" if rec.get("archive_id") else "✅ ПЕРЕНЕСТИ У ПРОДАНІ"
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(HISTORY_BUTTON_TEXT, url=url)],
                [
                    InlineKeyboardButton(
                        label, callback_data="archive:view:" + key, api_kwargs={"style": "success"}
                    )
                ],
            ]
        )
        for attempt in range(3):
            try:
                try:
                    await bot.copy_message(
                        chat_id=message.chat_id,
                        from_chat_id=rec["chat"],
                        message_id=rec["message"],
                        reply_markup=kb,
                    )
                except (BadRequest, Forbidden):
                    kind = rec["kind"]
                    send = bot.send_video if kind == "video" else bot.send_photo
                    await send(
                        chat_id=message.chat_id,
                        **{kind: rec["file"]},
                        caption=rec["caption"],
                        parse_mode=rec.get("parse_mode"),
                        reply_markup=kb,
                    )
                break
            except RetryAfter as exc:
                if attempt == 2:
                    raise
                wait = exc.retry_after
                await asyncio.sleep(
                    (wait.total_seconds() if hasattr(wait, "total_seconds") else wait) + 1
                )
            except TelegramError:
                await message.reply_text(
                    f"⚠️ {rec['name']} — не вдалося показати медіа.", reply_markup=kb
                )
                break
        await asyncio.sleep(1.1)


async def archive_preview(message, bot, key, rec):
    if rec.get("archive_id"):
        await message.reply_text(
            "Копія вже у проданих. Повторити видалення з основного каналу?",
            reply_markup=archive_keys(
                [("✅ Видалити оригінал", "go:" + key), ("❌ Скасувати", "cancel")]
            ),
        )
        return
    caption = archive_caption(rec["caption"])
    if not caption:
        raise ValueError("Порожній опис")
    kind = rec["kind"]
    send = bot.send_video if kind == "video" else bot.send_photo
    await send(
        chat_id=message.chat_id,
        **{kind: rec["file"]},
        caption=caption,
        parse_mode="HTML",
        reply_markup=archive_history(rec),
    )
    await message.reply_text(
        "Перенести оголошення з відео або фото вище у «Продані авто» й видалити оригінал?",
        reply_markup=archive_keys(
            [("✅ Перенести", f"go:{key}:{rec['message']}"), ("❌ Скасувати", "cancel")]
        ),
    )


def archive_history(rec):
    url = rec.get("history_url") or f"https://t.me/{HISTORY_USERNAME}/{rec['topic']}"
    return InlineKeyboardMarkup([[InlineKeyboardButton(HISTORY_BUTTON_TEXT, url=url)]])


async def archive_forward(message, bot):
    origin = getattr(message, "forward_origin", None)
    chat = getattr(origin, "chat", None) or getattr(message, "forward_from_chat", None)
    mid = getattr(origin, "message_id", None) or getattr(message, "forward_from_message_id", None)
    if not chat or not mid or chat.id != (await bot.get_chat(CHANNEL_ID)).id:
        return False
    data = await load_preps(bot)
    records = listing_records(data)
    for key, rec in records.items():
        if key.startswith("s_") and rec["chat"] == chat.id and (rec["message"] == mid):
            if rec.get("archive_done"):
                await message.reply_text("Це авто вже у проданих.")
            else:
                await archive_preview(message, bot, key, rec)
            return True
    buttons = message.reply_markup.inline_keyboard if message.reply_markup else []
    match = next(
        (
            m
            for row in buttons
            for b in row
            if (
                m := re.fullmatch(
                    f"https://t\\.me/{re.escape(HISTORY_USERNAME)}/(\\d+)/?", b.url or "", re.I
                )
            )
        ),
        None,
    )
    if not match or not message.caption:
        await message.reply_text("Не вдалося знайти опис або кнопку історії. Нічого не перенесено.")
        return True
    key = "s_" + match[1]
    if key in records:
        await message.reply_text(
            "Історія вже прив’язана до іншого оголошення. Перевір список авто."
        )
        return True
    kind = "video" if message.video else "photo"
    rec = dict(
        chat=chat.id,
        message=mid,
        kind=kind,
        file=(message.video or message.photo[-1]).file_id,
        name=make_topic_name(message.caption),
        topic=int(match[1]),
        parse_mode="HTML",
        caption=message.caption_html,
    )
    records[key] = rec
    await save_preps(bot, data)
    await archive_preview(message, bot, key, rec)
    return True


async def archive_move(bot, data, rec, application=None):
    source = await bot.get_chat(CHANNEL_ID)
    target = await bot.get_chat(SOLD_CHANNEL_ID)
    if (
        source.type != "channel"
        or target.type != "channel"
        or source.id != rec["chat"]
        or (source.id == target.id)
    ):
        return "⚠️ Перевір канали. Перенесення зупинено."
    if not rec.get("archive_id"):
        caption = archive_caption(rec["caption"])
        if not caption:
            return "Опис порожній. Перенесення зупинено."
        kind = rec["kind"]
        send = bot.send_video if kind == "video" else bot.send_photo
        posted = await send(
            chat_id=target.id,
            **{kind: rec["file"]},
            caption=caption,
            parse_mode="HTML",
            reply_markup=archive_history(rec),
        )
        rec.update(archive_id=posted.message_id, archive_chat=target.id)
        try:
            await save_preps(bot, data)
        except Exception:
            log.exception("Archive checkpoint failed")
            return "⚠️ Копію опубліковано, запис у базі не підтверджено. Оригінал залишився. Перевір обидва канали перед повтором."
    if rec.get("archive_chat") != target.id:
        return "Канал проданих змінився. Оригінал збережено."
    try:
        await delete_preparation_post(
            bot, dict(prep_chat=source.id, prep_message=rec["message"]), CHANNEL_ID
        )
    except Exception:
        log.exception("Archive cleanup failed")
        return "⚠️ Копія у проданих. Не підтверджено видалення оригіналу. Перевір права та повтори через меню без повторної публікації."
    rec["archive_done"] = True
    key = str(rec.get("topic", ""))
    item = data.get(key)
    if item and stage(item) == "sale" and listing_records(data).get("s_" + key) is rec:
        enqueue_sold(item)
    try:
        await save_preps(bot, data)
    except Exception:
        return "Авто перенесено, але статус видалення не записано в базу."
    result = "✅ Авто перенесено. Оригінал видалено."
    if item and item.get("sold_pending"):
        try:
            result += "\n" + await notify_sold(bot, data, key, application)
        except Exception:
            log.exception("Sold notification after archive failed")
            if application:
                schedule_sold_notice(application, key, time.time()+60)
            result += "\n⚠️ Сповіщення про продаж залишено в черзі."
    return result


async def archive_callback(update, context):
    q = update.callback_query
    if q.from_user.id not in ADMIN_IDS or update.effective_chat.type != "private":
        await q.answer("Немає доступу.")
        return
    await q.answer()
    parts = q.data.split(":")
    try:
        if parts[1] == "cancel":
            await q.edit_message_text("Скасовано.")
            return
        if parts[1] == "page":
            await archive_menu(q.message, context.bot, int(parts[2]))
            return
        data = await load_preps(context.bot)
        key = parts[2]
        rec = listing_records(data).get(key)
        if not rec or rec.get("archive_done"):
            await q.message.reply_text("Оголошення вже неактивне.")
        elif parts[1] == "view":
            await archive_preview(q.message, context.bot, key, rec)
        elif parts[1] == "go" and (rec.get("archive_id") or parts[3:] == [str(rec["message"])]):
            await q.edit_message_text("Переношу…")
            result = await archive_move(context.bot, data, rec, context.application)
            await q.message.reply_text(result, reply_markup=MAIN_KEYBOARD)
    except Exception:
        log.exception("Archive action failed")
        await q.message.reply_text(
            "⚠️ Не вдалося завершити дію. Перевір обидва канали та права бота перед повтором."
        )


async def usa_caption(update, context):
    msg = update.message
    if not msg or not update.effective_user or update.effective_user.id not in ADMIN_IDS:
        return
    if msg.chat_id != HISTORY_NUMERIC_ID:
        if msg.chat.type == "private":
            await msg.reply_text("У гілці історії відповідай командою /usa на перше фото альбому.")
        return
    photo = msg.reply_to_message
    if (not photo or not photo.photo or photo.chat_id != msg.chat_id
            or photo.message_thread_id != msg.message_thread_id
            or not photo.from_user or photo.from_user.id != context.bot.id):
        await msg.reply_text("Вибери перше фото, яке опублікував бот, і відповідай на нього /usa.")
        return
    album = photo.media_group_id or str(photo.message_id)
    done = context.bot_data.setdefault("usa_albums", set())
    old_captions = {
        "🇺🇸 Фото авто США", "🇺🇸 Фото авто з США",
        "🇺🇸 Фотографії авто в США", "🇺🇸 Американські фото автомобіля",
    }
    if photo.caption not in old_captions and (photo.caption or album in done):
        await msg.reply_text("Підпис уже є. Змін не внесено.")
        return
    try:
        await context.bot.edit_message_caption(
            chat_id=msg.chat_id, message_id=photo.message_id, caption=ROAD_PHOTO_CAPTION
        )
    except Exception:
        log.exception("Не вдалося підписати фото")
        await msg.reply_text("Не вдалося додати підпис. Перевір фото й права бота.")
        return
    done.add(album)
    try:
        await msg.delete()
    except Exception:
        log.info("Підпис додано, команда залишилась у гілці.")


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is empty")
    if not CHANNEL_ID:
        raise RuntimeError("CHANNEL_ID is empty")
    if not HISTORY_CHAT_ID:
        raise RuntimeError("HISTORY_CHAT_ID is empty")
    if not HISTORY_USERNAME:
        raise RuntimeError("HISTORY_USERNAME is empty")
    threading.Thread(target=run_web_server, daemon=True).start()
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).concurrent_updates(False).build()
    app.add_handler(TypeHandler(MediaNoticeDue, deliver_media_notice))
    app.add_handler(TypeHandler(SoldNoticeDue, deliver_sold_notice))
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("usa", usa_caption))
    app.add_handler(CommandHandler("chatid", chatid))
    app.add_handler(CommandHandler("initdb", initdb))
    app.add_handler(CommandHandler("updateprep", updateprep))
    app.add_handler(CommandHandler("updatesold", updatesold))
    app.add_handler(CommandHandler("updatepin", updatepin))
    app.add_handler(
        CommandHandler(["retrydelete", "retrynotify", "watchbuttons", "checkroad"], maintenance)
    )
    app.add_handler(
        CallbackQueryHandler(watch_callback, pattern="^watch:[0-9]+:(arrive|all|sale|off)$")
    )
    app.add_handler(CallbackQueryHandler(watch_post_callback, pattern=r"^watchpost:[0-9]+$"))
    app.add_handler(
        CallbackQueryHandler(withdraw, pattern="^(withdraw|confirmdrop|keep):(road|prep):[0-9]+$")
    )
    app.add_handler(CallbackQueryHandler(archive_callback, pattern="^archive:"))
    app.add_handler(CallbackQueryHandler(vin_callback, pattern=r"^vin:(?:(?:view|edit):[rps]_\d+|page:\d+)$"))
    app.add_handler(CallbackQueryHandler(inbox_reply, pattern="^inbox:[0-9]+:[rps]_[0-9]+$"))
    app.add_handler(CallbackQueryHandler(
        approve_customer_vin, pattern=r"^vinshare:[0-9]+:[rp]_[0-9]+:[0-9]+$"
    ))
    app.add_handler(
        CallbackQueryHandler(prep_callback, pattern=r"^prep:(?:(?:add|sale|edit|move|count):[0-9]+|countpage:[0-9]+:[0-9]+)$")
    )
    app.add_handler(MessageHandler(
        filters.ChatType.SUPERGROUP & (filters.PHOTO | filters.VIDEO | filters.VIDEO_NOTE | filters.ANIMATION | filters.Document.ALL),
        direct_history_media,
    ), group=0)
    app.add_handler(MessageHandler(filters.PHOTO | filters.VIDEO, media_handler), group=0)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler), group=0)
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
        ),
        group=0,
    )
    log.info("Your Best Auto Bot started")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


async def updatepin(update, context):
    if update.effective_user.id not in ADMIN_IDS or update.effective_chat.type != "private":
        return
    try:
        road = road_channel()
        chat = await context.bot.get_chat(road)
        if chat.type != "channel":
            raise ValueError("Перевір канал.")
    except Exception as e:
        return await update.message.reply_text(str(e))
    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🚢 Авто в дорозі", url="https://t.me/" + road[1:])],
            [
                InlineKeyboardButton(
                    "🔧 Готуємо до продажу",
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
            chat_id="@yourbestauto1", message_id=401, reply_markup=keyboard
        )
        await update.message.reply_text("✅ Кнопки оновлено.")
    except Exception as e:
        await update.message.reply_text(f"❌ Помилка: {e}")


if __name__ == "__main__":
    main()
