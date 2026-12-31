import os
import time
import sqlite3
import asyncio
import logging
import threading
import requests

from flask import Flask
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import TelegramError
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ChatJoinRequestHandler,
    ContextTypes,
)

# ================= CONFIG =================

TOKEN = os.getenv("BOT_TOKEN")

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")

ADMIN_USER_IDS = {8751639413}

GROUP_LINK = os.getenv(
    "GROUP_INVITE_LINK",
    "https://t.me/+moEllIMPptg0MDY1"
)

DB_FILE = "bot_data.db"

CHANNEL_1_LINK = "https://t.me/+dZh6hQxZXkxhZTE1"
CHANNEL_2_LINK = "https://t.me/+3XFwhQkfJOM1MjE9"
FINAL_BUTTON_LINK = "https://t.me/+kMgi2DapdGswNjc1"

SHARE_CHANNEL_LINK = "https://t.me/+N1Vh2XFTsf9hYmZl"

VIP_DELETE_SECONDS = 5 * 60 * 60
VIP_COOLDOWN_SECONDS = 5 * 60 * 60

START_DELETE_SECONDS = 10 * 60

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

logger = logging.getLogger(__name__)

web = Flask(__name__)
VIP_TASK = None


# ================= WEB SERVER =================

@web.route("/")
def home():
    return "Create VT Bot is Running ✅"


@web.route("/health")
def health():
    return "OK", 200


def start_web_server():
    port = int(os.getenv("PORT", "10000"))

    web.run(
        host="0.0.0.0",
        port=port,
        threaded=True,
        use_reloader=False
    )


# ================= SUPABASE DATABASE =================

def supabase_request(method, table, params=None, data=None):

    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError(
            "SUPABASE_URL ಅಥವಾ SUPABASE_SERVICE_ROLE_KEY Render Environmentನಲ್ಲಿ ಇಲ್ಲ."
        )

    url = f"{SUPABASE_URL}/rest/v1/{table}"

    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=minimal"
    }

    response = requests.request(
        method,
        url,
        headers=headers,
        params=params,
        json=data,
        timeout=30
    )

    response.raise_for_status()

    if response.text:
        return response.json()

    return None


def init_db():

    supabase_request(
        "GET",
        "users",
        params={"select": "user_id", "limit": "1"}
    )

    logger.info("SUPABASE DATABASE CONNECTED SUCCESSFULLY")


# ================= OLD SQLITE DATA MIGRATION =================

def migrate_old_sqlite_data():

    if not os.path.exists(DB_FILE):
        logger.info("OLD SQLITE DATABASE NOT FOUND. SKIPPING MIGRATION.")
        return

    try:
        con = sqlite3.connect(DB_FILE)

        tables = [
            "users",
            "vip_messages",
            "vip_user_limits",
            "start_messages"
        ]

        conflict_keys = {
            "users": "user_id",
            "vip_user_limits": "user_id",
            "start_messages": "chat_id",
            "vip_messages": "chat_id"
        }

        for table in tables:

            try:
                rows = con.execute(
                    f"SELECT * FROM {table}"
                ).fetchall()

                if not rows:
                    continue

                columns = [
                    item[1]
                    for item in con.execute(
                        f"PRAGMA table_info({table})"
                    ).fetchall()
                ]

                records = [
                    dict(zip(columns, row))
                    for row in rows
                ]

                # One record per user/chat
                if table in ("start_messages", "vip_messages"):

                    unique_records = {}

                    for record in records:
                        chat_id = record["chat_id"]

                        old = unique_records.get(chat_id)

                        if (
                            old is None
                            or record["delete_at"] >= old["delete_at"]
                        ):
                            unique_records[chat_id] = record

                    records = list(unique_records.values())

                supabase_request(
                    "POST",
                    table,
                    params={
                        "on_conflict": conflict_keys[table]
                    },
                    data=records
                )

                logger.info(
                    "OLD SQLITE DATA MIGRATED: %s | %s records",
                    table,
                    len(records)
                )

            except Exception:
                logger.exception(
                    "SQLITE MIGRATION FAILED: %s",
                    table
                )
                raise

        con.close()

        logger.info("OLD SQLITE DATA MIGRATION COMPLETED")

    except Exception:
        logger.exception("OLD SQLITE DATA MIGRATION ERROR")
        raise


# ================= USER DATABASE =================

def save_user(user):

    if not user or user.is_bot:
        return

    supabase_request(
        "POST",
        "users",
        params={"on_conflict": "user_id"},
        data={
            "user_id": user.id,
            "first_name": user.first_name or ""
        }
    )


def get_user_ids():

    rows = supabase_request(
        "GET",
        "users",
        params={"select": "user_id"}
    )

    return [row["user_id"] for row in rows]


def user_count():

    rows = supabase_request(
        "GET",
        "users",
        params={"select": "user_id"}
    )

    return len(rows)


# ================= EXISTING MESSAGE LOOKUP =================

def get_existing_message(table, chat_id):

    rows = supabase_request(
        "GET",
        table,
        params={
            "select": "chat_id,message_id",
            "chat_id": f"eq.{chat_id}",
            "limit": "1"
        }
    )

    if rows:
        return rows[0]["message_id"]

    return None


async def delete_previous_message(
    bot,
    table,
    chat_id,
    remove_function,
    message_type
):

    old_message_id = get_existing_message(
        table,
        chat_id
    )

    if old_message_id is None:
        return

    try:
        await bot.delete_message(
            chat_id=chat_id,
            message_id=old_message_id
        )

        logger.info(
            "PREVIOUS %s MESSAGE DELETED: %s | %s",
            message_type,
            chat_id,
            old_message_id
        )

    except TelegramError:
        logger.warning(
            "PREVIOUS %s MESSAGE DELETE FAILED: %s | %s",
            message_type,
            chat_id,
            old_message_id
        )

    remove_function(
        chat_id,
        old_message_id
    )


# ================= START MESSAGE DELETE =================

def save_start_message(chat_id, message_id):

    delete_at = int(time.time()) + START_DELETE_SECONDS

    supabase_request(
        "POST",
        "start_messages",
        params={"on_conflict": "chat_id"},
        data={
            "chat_id": chat_id,
            "message_id": message_id,
            "delete_at": delete_at
        }
    )


def get_due_start_messages():

    rows = supabase_request(
        "GET",
        "start_messages",
        params={
            "select": "chat_id,message_id",
            "delete_at": f"lte.{int(time.time())}"
        }
    )

    return [
        (row["chat_id"], row["message_id"])
        for row in rows
    ]


def remove_start_message(chat_id, message_id):

    supabase_request(
        "DELETE",
        "start_messages",
        params={
            "chat_id": f"eq.{chat_id}",
            "message_id": f"eq.{message_id}"
        }
    )


# ================= VIP 5 HOUR LIMIT =================

def claim_vip_slot(user_id):

    now = int(time.time())

    result = supabase_request(
        "POST",
        "rpc/claim_vip_slot",
        data={
            "p_user_id": user_id,
            "p_now": now,
            "p_cooldown": VIP_COOLDOWN_SECONDS
        }
    )

    if result is None:
        return None

    return int(result)


def release_vip_slot(user_id, claim_time):

    supabase_request(
        "DELETE",
        "vip_user_limits",
        params={
            "user_id": f"eq.{user_id}",
            "last_sent_at": f"eq.{claim_time}"
        }
    )


# ================= VIP MESSAGE DELETE =================

def save_vip_message(chat_id, message_id):

    delete_at = int(time.time()) + VIP_DELETE_SECONDS

    supabase_request(
        "POST",
        "vip_messages",
        params={"on_conflict": "chat_id"},
        data={
            "chat_id": chat_id,
            "message_id": message_id,
            "delete_at": delete_at
        }
    )


def get_due_vip_messages():

    rows = supabase_request(
        "GET",
        "vip_messages",
        params={
            "select": "chat_id,message_id",
            "delete_at": f"lte.{int(time.time())}"
        }
    )

    return [
        (row["chat_id"], row["message_id"])
        for row in rows
    ]


def remove_vip_message(chat_id, message_id):

    supabase_request(
        "DELETE",
        "vip_messages",
        params={
            "chat_id": f"eq.{chat_id}",
            "message_id": f"eq.{message_id}"
        }
    )


# ================= DELETE WORKER =================

async def vip_delete_worker(application):

    logger.info("MESSAGE DELETE WORKER STARTED")

    while True:

        try:
            due_start_messages = get_due_start_messages()

            for chat_id, message_id in due_start_messages:

                try:
                    await application.bot.delete_message(
                        chat_id=chat_id,
                        message_id=message_id
                    )

                    remove_start_message(
                        chat_id,
                        message_id
                    )

                    logger.info(
                        "START MESSAGE DELETED: %s | %s",
                        chat_id,
                        message_id
                    )

                except asyncio.CancelledError:
                    raise

                except TelegramError:
                    logger.exception(
                        "START MESSAGE DELETE FAILED: %s | %s",
                        chat_id,
                        message_id
                    )

            due_vip_messages = get_due_vip_messages()

            for chat_id, message_id in due_vip_messages:

                try:
                    await application.bot.delete_message(
                        chat_id=chat_id,
                        message_id=message_id
                    )

                    remove_vip_message(
                        chat_id,
                        message_id
                    )

                    logger.info(
                        "VIP PERSONAL MESSAGE DELETED: %s | %s",
                        chat_id,
                        message_id
                    )

                except asyncio.CancelledError:
                    raise

                except TelegramError:
                    logger.exception(
                        "VIP DELETE FAILED: %s | %s",
                        chat_id,
                        message_id
                    )

        except asyncio.CancelledError:
            raise

        except Exception:
            logger.exception("MESSAGE DELETE WORKER ERROR")

        await asyncio.sleep(30)


# ================= WORKER LIFECYCLE =================

async def post_init(application):

    global VIP_TASK

    VIP_TASK = asyncio.create_task(
        vip_delete_worker(application)
    )

    logger.info("BOT INITIALIZED SUCCESSFULLY")


async def post_stop(application):

    global VIP_TASK

    if VIP_TASK:
        VIP_TASK.cancel()

        try:
            await VIP_TASK
        except asyncio.CancelledError:
            pass

        VIP_TASK = None

    logger.info("BOT STOPPED CLEANLY")


# ================= ERROR HANDLER =================

async def error_handler(update, context):

    error = context.error

    logger.error(
        "TELEGRAM HANDLER ERROR: %s",
        error,
        exc_info=(
            type(error),
            error,
            error.__traceback__
        ) if error else None
    )


# ================= ADMIN CHECK =================

async def is_admin(update, context):

    user = update.effective_user
    chat = update.effective_chat

    if not user:
        return False

    if user.id in ADMIN_USER_IDS:
        return True

    if chat and chat.type in ("group", "supergroup"):

        try:
            member = await context.bot.get_chat_member(
                chat.id,
                user.id
            )

            return member.status in ("administrator", "creator")

        except TelegramError:
            return False

    return False


# ================= COMMANDS =================

COMMAND_TEXT = """
🤖 CREATE VT BOT hi

/hi

"""


# ================= START COMMAND =================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):

    user = update.effective_user

    if not user:
        return

    save_user(user)

    logger.info(
        "START COMMAND RECEIVED: User %s",
        user.id
    )

    try:

        # Delete previous tracked start message
        await delete_previous_message(
            context.bot,
            "start_messages",
            user.id,
            remove_start_message,
            "START"
        )

        sent = await context.bot.send_message(
            chat_id=user.id,
            text=(
                "Join 🎥join 👇👇\n\n"
                "https://t.me/+1CW6-1PxufcyZTZl\n"
                "https://t.me/+1CW6-1PxufcyZTZl"
            ),
            disable_web_page_preview=True
        )

        save_start_message(
            sent.chat_id,
            sent.message_id
        )

        logger.info(
            "START MESSAGE SENT SUCCESSFULLY: User %s",
            user.id
        )

    except TelegramError:
        logger.exception(
            "START MESSAGE SEND FAILED: User %s",
            user.id
        )


async def commands(update: Update, context: ContextTypes.DEFAULT_TYPE):

    await update.message.reply_text(COMMAND_TEXT)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):

    await update.message.reply_text(COMMAND_TEXT)


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not await is_admin(update, context):
        return

    await update.message.reply_text(
        "🤖 Bot Status: Running ✅\n"
        f"👥 Total Bot Users: {user_count()}\n"
        "📢 All Admin Channels: Auto Accept Enabled ✅"
    )


async def users(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not await is_admin(update, context):
        return

    await update.message.reply_text(
        f"👥 Total Bot Users: {user_count()}"
    )


async def members(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not await is_admin(update, context):
        return

    try:
        count = await context.bot.get_chat_member_count(
            update.effective_chat.id
        )

        await update.message.reply_text(
            f"👥 Group Members: {count}"
        )

    except TelegramError:
        await update.message.reply_text(
            "❌ Members count ಪಡೆಯಲು ಆಗಲಿಲ್ಲ."
        )


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not await is_admin(update, context):
        return

    text = (
        "📊 BOT STATISTICS\n\n"
        f"👥 Total Bot Users: {user_count()}\n"
        "📢 All Admin Channels: Auto Accept Enabled ✅"
    )

    try:
        count = await context.bot.get_chat_member_count(
            update.effective_chat.id
        )

        text += f"\n👨‍👩‍👧‍👦 Group Members: {count}"

    except TelegramError:
        pass

    await update.message.reply_text(text)


# ================= ALL PRIVATE CHANNELS AUTO ACCEPT =================

async def join_request(update: Update, context: ContextTypes.DEFAULT_TYPE):

    request = update.chat_join_request

    if not request:
        return

    user = request.from_user
    channel = request.chat

    # ================= VIP 5 HOUR CHECK =================

    claim_time = claim_vip_slot(user.id)

    if claim_time is not None:

        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(
                    "🔵First Link Next Button Click🔵🔓",
                    url=FINAL_BUTTON_LINK
                )
            ]
        ])

        first_name = user.first_name or "Friend"

        vip_message = (
            f"🎉 Hello {first_name}! 👋\n\n"
            " WELCOME TO OUR CHANNEL FAMILY 🌟\n"
            "🔵━━━━━━━━━━━━━━━━━━━━🔵\n\n"
            "Join Two Channel Link And Next Click Button\n\n"
            "you 👉👉Click /start button👈👈\n\n"
            "ಎರಡು ಚಾನೆಲ್ ಗೆ ಫಸ್ಟ್ ಜಾಯಿನ್ ಆಗಿ ಆಮೇಲೆ ಬಟನ್ ಕ್ಲಿಕ್ ಮಾಡಿ\n\n"
            "📢 CHANNEL 1\n"
            f"{CHANNEL_1_LINK}\n"
            f"{CHANNEL_1_LINK}\n\n"
            "📢 CHANNEL 2\n"
            f"{CHANNEL_2_LINK}\n"
            f"{CHANNEL_2_LINK}\n\n"
            "🔵━━━━━━━━━━━━━━━━━━━━🔵\n\n"
        )

        try:

            # Delete previous tracked VIP message
            await delete_previous_message(
                context.bot,
                "vip_messages",
                request.user_chat_id,
                remove_vip_message,
                "VIP"
            )

            sent_vip = await context.bot.send_message(
                chat_id=request.user_chat_id,
                text=vip_message,
                reply_markup=keyboard,
                disable_web_page_preview=True
            )

            save_vip_message(
                sent_vip.chat_id,
                sent_vip.message_id
            )

            logger.info(
                "VIP PERSONAL MESSAGE SENT: User %s | Channel %s | "
                "One message per 5 hours | Delete after 5 hours",
                user.id,
                channel.id
            )

        except TelegramError:

            release_vip_slot(
                user.id,
                claim_time
            )

            logger.warning(
                "Approved user %s, but personal message failed. "
                "VIP limit released.",
                user.id
            )

    else:

        logger.info(
            "VIP MESSAGE SKIPPED: User %s already received VIP message "
            "within the last 5 hours.",
            user.id
        )

    # ================= AUTO APPROVE =================

    try:

        await context.bot.approve_chat_join_request(
            chat_id=channel.id,
            user_id=user.id
        )

        logger.info(
            "AUTO APPROVED: User %s | Channel %s (%s)",
            user.id,
            channel.title,
            channel.id
        )

    except TelegramError:

        logger.exception(
            "Auto approval failed: Channel %s",
            channel.id
        )


# ================= BROADCAST =================

async def broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):

    if not await is_admin(update, context):

        await update.message.reply_text(
            "❌ Admin ಮಾತ್ರ Broadcast ಮಾಡಬಹುದು."
        )

        return

    message_text = " ".join(context.args).strip()

    if not message_text:

        await update.message.reply_text(
            "ಮೆಸೇಜ್ ಕಳುಹಿಸುವ ವಿಧಾನ:\n\n"
            "/broadcast ನಮಸ್ಕಾರ ಎಲ್ಲರಿಗೂ ❤️"
        )

        return

    ids = get_user_ids()

    if not ids:

        await update.message.reply_text(
            "❌ Bot Users ಯಾರೂ ಇಲ್ಲ. ಮೊದಲು /start ಮಾಡಬೇಕು."
        )

        return

    sent_count = 0
    failed_count = 0

    progress = await update.message.reply_text(
        f"📢 Broadcast ಪ್ರಾರಂಭವಾಗಿದೆ...\n"
        f"👥 Total: {len(ids)}"
    )

    for user_id in ids:

        try:

            await context.bot.send_message(
                chat_id=user_id,
                text=message_text
            )

            sent_count += 1

        except TelegramError:

            failed_count += 1

        await asyncio.sleep(0.05)

    await progress.edit_text(
        "✅ BROADCAST COMPLETED\n\n"
        f"👥 Total Users: {len(ids)}\n"
        f"✅ Successfully Sent: {sent_count}\n"
        f"❌ Failed: {failed_count}"
    )


# ================= MAIN BOT =================

def main():

    if not TOKEN:
        raise RuntimeError(
            "BOT_TOKEN Render Environmentನಲ್ಲಿ ಹಾಕಿ."
        )

    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError(
            "SUPABASE_URL ಮತ್ತು SUPABASE_SERVICE_ROLE_KEY "
            "Render Environmentನಲ್ಲಿ ಹಾಕಿ."
        )

    init_db()

    migrate_old_sqlite_data()

    web_thread = threading.Thread(
        target=start_web_server,
        daemon=True,
        name="flask-web-thread"
    )

    web_thread.start()

    application = (
        ApplicationBuilder()
        .token(TOKEN)
        .post_init(post_init)
        .post_stop(post_stop)
        .build()
    )

    application.add_error_handler(error_handler)

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("hi", start))

    application.add_handler(CommandHandler("commands", commands))
    application.add_handler(CommandHandler("command", commands))
    application.add_handler(CommandHandler("help", help_command))

    application.add_handler(CommandHandler("status", status))
    application.add_handler(CommandHandler("users", users))
    application.add_handler(CommandHandler("members", members))
    application.add_handler(CommandHandler("stats", stats))

    application.add_handler(
        CommandHandler("broadcast", broadcast)
    )

    application.add_handler(
        ChatJoinRequestHandler(join_request)
    )

    logger.info("STARTING TELEGRAM BOT...")

    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=False,
        poll_interval=1.0,
        timeout=30,
        bootstrap_retries=-1,
        close_loop=True
    )


if __name__ == "__main__":
    main()
