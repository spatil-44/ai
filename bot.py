
import os
import logging
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, HTTPException
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)
from openai import AsyncOpenAI

# ---------------- CONFIGURATION ----------------

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("voltnest_bot")


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing environment variable: {name}")
    return value


BOT_TOKEN = required_env("TELEGRAM_BOT_TOKEN")
OPENAI_KEY = required_env("OPENAI_API_KEY")
MODEL = required_env("OPENAI_MODEL")
BASE_URL = required_env("WEBHOOK_BASE_URL").rstrip("/")
WEBHOOK_SECRET = required_env("WEBHOOK_SECRET")

if not BASE_URL.startswith("https://"):
    raise RuntimeError("Webhook URL must use HTTPS")

ALLOWED_IDS = {
    item.strip()
    for item in os.getenv("ALLOWED_CHAT_IDS", "").split(",")
    if item.strip()
}

telegram_app = Application.builder().token(BOT_TOKEN).build()
ai = AsyncOpenAI(api_key=OPENAI_KEY, timeout=30.0)


# ---------------- ACCESS CONTROL ----------------

def is_allowed(update: Update) -> bool:
    chat = update.effective_chat
    return bool(
        chat
        and ALLOWED_IDS
        and str(chat.id) in ALLOWED_IDS
    )


# ---------------- MESSAGE HANDLING ----------------

async def send_long_message(message, text: str):
    text = text or "I couldn't generate an answer."

    for start in range(0, len(text), 4000):
        await message.reply_text(text[start:start + 4000])


async def ask_ai(update: Update, question: str):
    if not is_allowed(update):
        return

    message = update.effective_message

    if not message:
        return

    if not question.strip():
        await message.reply_text(
            "Please write a question after /ask."
        )
        return

    status = await message.reply_text("Thinking...")

    try:
        result = await ai.responses.create(
            model=MODEL,
            input=question.strip(),
        )

        await send_long_message(
            message,
            result.output_text.strip(),
        )

    except Exception as exc:
        logger.error(
            "AI request failed: %s",
            type(exc).__name__,
        )

        await message.reply_text(
            "Sorry, I couldn't process that request. "
            "Please try again."
        )

    finally:
        try:
            await status.delete()
        except Exception:
            pass


# ---------------- BOT COMMANDS ----------------

async def chatid_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    chat = update.effective_chat
    message = update.effective_message

    if chat and message:
        await message.reply_text(
            f"This chat ID is: {chat.id}\n\n"
            "Send this ID to the administrator "
            "to configure approved access."
        )


async def start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not is_allowed(update):
        return

    await update.effective_message.reply_text(
        "Hello! I'm an unofficial AI assistant "
        "built for the VoltNest team.\n\n"
        "Use /ask followed by your question.\n"
        "Use /help to see available commands."
    )


async def help_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    if not is_allowed(update):
        return

    await update.effective_message.reply_text(
        "VoltNest AI Assistant\n\n"
        "/start - Start the bot\n"
        "/help - Show commands\n"
        "/chatid - Show this chat ID\n"
        "/ask your question - Ask AI\n\n"
        "In private chat, you can also send "
        "a normal text question."
    )


async def ask_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    question = " ".join(context.args).strip()
    await ask_ai(update, question)


async def private_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    message = update.effective_message

    if message and message.text:
        await ask_ai(update, message.text)


async def group_reply(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    message = update.effective_message

    if not message or not message.text:
        return

    replied = message.reply_to_message

    if (
        replied
        and replied.from_user
        and replied.from_user.id == context.bot.id
    ):
        await ask_ai(update, message.text)


# ---------------- REGISTER HANDLERS ----------------

telegram_app.add_handler(
    CommandHandler("chatid", chatid_command)
)

telegram_app.add_handler(
    CommandHandler("start", start)
)

telegram_app.add_handler(
    CommandHandler("help", help_command)
)

telegram_app.add_handler(
    CommandHandler("ask", ask_command)
)

telegram_app.add_handler(
    MessageHandler(
        filters.TEXT
        & ~filters.COMMAND
        & filters.ChatType.PRIVATE,
        private_message,
    )
)

telegram_app.add_handler(
    MessageHandler(
        filters.TEXT
        & ~filters.COMMAND
        & filters.ChatType.GROUPS,
        group_reply,
    )
)


# ---------------- WEBHOOK LIFECYCLE ----------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    await telegram_app.initialize()
    await telegram_app.start()

    await telegram_app.bot.set_webhook(
        url=f"{BASE_URL}/telegram",
        secret_token=WEBHOOK_SECRET,
        allowed_updates=["message"],
    )

    logger.info("VoltNest bot started")

    try:
        yield
    finally:
        try:
            await telegram_app.bot.delete_webhook()
        finally:
            await telegram_app.stop()
            await telegram_app.shutdown()
            await ai.close()


# ---------------- FASTAPI APPLICATION ----------------

app = FastAPI(
    title="VoltNest Telegram AI",
    lifespan=lifespan,
)


@app.get("/")
async def health():
    return {
        "status": "ok",
        "service": "VoltNest Telegram AI",
    }


@app.post("/telegram")
async def telegram_webhook(request: Request):

    supplied = request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token",
        "",
    )

    if not secrets.compare_digest(
        supplied,
        WEBHOOK_SECRET,
    ):
        raise HTTPException(
            status_code=403,
            detail="Forbidden",
        )

    try:
        data = await request.json()

        update = Update.de_json(
            data,
            telegram_app.bot,
        )

        await telegram_app.process_update(update)

    except Exception as exc:
        logger.error(
            "Webhook processing failed: %s",
            type(exc).__name__,
        )

        raise HTTPException(
            status_code=400,
            detail="Invalid update",
        )

    return {"ok": True}
