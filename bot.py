
import os
import logging
import secrets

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

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("voltnest-bot")

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
OPENAI_KEY = os.environ["OPENAI_API_KEY"]
MODEL = os.environ["OPENAI_MODEL"]
BASE_URL = os.environ["WEBHOOK_BASE_URL"].rstrip("/")
WEBHOOK_SECRET = os.environ["WEBHOOK_SECRET"]
ALLOWED_IDS = {
    x.strip() for x in os.getenv("ALLOWED_CHAT_IDS", "").split(",")
    if x.strip()
}

if not secrets.compare_digest(WEBHOOK_SECRET, WEBHOOK_SECRET):
    raise RuntimeError("Invalid webhook configuration")

telegram_app = Application.builder().token(BOT_TOKEN).build()
ai = AsyncOpenAI(api_key=OPENAI_KEY, timeout=30.0)
app = FastAPI()


def allowed(update: Update) -> bool:
    chat = update.effective_chat
    return bool(chat and (not ALLOWED_IDS or str(chat.id) in ALLOWED_IDS))


async def answer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not allowed(update):
        return

    message = update.effective_message
    if not message or not message.text:
        return

    question = message.text.strip()
    if question.startswith("/ask"):
        question = question[4:].strip()

    if not question:
        await message.reply_text("Please write a question after /ask.")
        return

    status = await message.reply_text("Thinking...")

    try:
        result = await ai.responses.create(
            model=MODEL,
            input=question,
        )
        response = result.output_text.strip() or "I couldn't generate an answer."
        for start in range(0, len(response), 4000):
            await message.reply_text(response[start:start + 4000])
    except Exception:
        logger.exception("AI request failed")
        await message.reply_text("Sorry, I couldn't process that. Please try again.")
    finally:
        try:
            await status.delete()
        except Exception:
            pass


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if allowed(update):
        await update.effective_message.reply_text(
            "Hello! I'm an unofficial AI assistant built for the VoltNest team. "
            "Send /ask followed by your question."
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if allowed(update):
        await update.effective_message.reply_text(
            "Commands:\n/start - Start the bot\n/help - Show help\n"
            "/ask your question - Ask the AI"
        )


async def private_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await answer(update, context)


telegram_app.add_handler(CommandHandler("start", start))
telegram_app.add_handler(CommandHandler("help", help_command))
telegram_app.add_handler(CommandHandler("ask", answer))
telegram_app.add_handler(
    MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE,
                   private_text)
)


@app.get("/")
async def health():
    return {"status": "ok", "service": "VoltNest Telegram AI bot"}


@app.on_event("startup")
async def startup():
    await telegram_app.initialize()
    await telegram_app.start()
    await telegram_app.bot.set_webhook(
        url=f"{BASE_URL}/telegram",
        secret_token=WEBHOOK_SECRET,
    )


@app.on_event("shutdown")
async def shutdown():
    await telegram_app.bot.delete_webhook()
    await telegram_app.stop()
    await telegram_app.shutdown()
    await ai.close()


@app.post("/telegram")
async def telegram_webhook(request: Request):
    supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not secrets.compare_digest(supplied, WEBHOOK_SECRET):
        raise HTTPException(status_code=403, detail="Forbidden")

    data = await request.json()
    update = Update.de_json(data, telegram_app.bot)
    await telegram_app.process_update(update)
    return {"ok": True}
