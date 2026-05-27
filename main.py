import os
import re
import json
import base64
import logging
import numpy as np
import requests
import imagehash
import psycopg2
from psycopg2 import pool
from io import BytesIO
from PIL import Image
from sklearn.linear_model import SGDClassifier
import joblib

from telegram import Update
from telegram.ext import Application, MessageHandler, CommandHandler, filters, ContextTypes

# =========================
# LOGGING
# =========================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# =========================
# CONFIG
# =========================
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
OPENROUTER_KEY = os.getenv("OPENROUTER_API_KEY")
DATABASE_URL = os.getenv("DATABASE_URL")
MODEL_FILE = "model.pkl"

# Whitelist: comma-separated Telegram user IDs in env var
# e.g. ALLOWED_USERS=123456789,987654321
# Leave empty to allow everyone (not recommended)
_raw = os.getenv("ALLOWED_USERS", "")
ALLOWED_USERS = set(int(x.strip()) for x in _raw.split(",") if x.strip()) if _raw else set()


def is_allowed(update: Update) -> bool:
    if not ALLOWED_USERS:
        return True
    return update.effective_user.id in ALLOWED_USERS


# =========================
# PROMPT
# =========================
ELITE_PROMPT = """
SYSTEM MODE: ⚡ ELITE GOALS ENGINE V15 (SINGLE-LAST-MATCH ULTRA PRECISION)

INPUT TYPE: Screenshot (Fixtures + League Table + ONLY 1 Last Match per team)

━━━━━━━━━━━━━━━━━━━

🎯 CORE OBJECTIVE:
Select ONLY ONE ULTRA ELITE MATCH with highest probability of:
- BTTS (Both Teams To Score)
AND
- Over 2.5 or Over 3.5 Goals

━━━━━━━━━━━━━━━━━━━

🔍 STEP 1 — STRICT LEAGUE FILTER (HARD RULE)

ONLY consider matches where:
- Teams are within EXACTLY 2 league positions
- Points difference ≤ 5

If NO match qualifies → OUTPUT: NO PICK

━━━━━━━━━━━━━━━━━━━

📊 STEP 2 — SINGLE LAST MATCH ANALYSIS (CRITICAL LOGIC)

For EACH team, analyze ONLY ONE most recent match:

Evaluate:

1. SCORING SIGNAL
- Did team score? (YES = strong BTTS support)
- Did team concede? (YES = BTTS boost)

2. MATCH INTENSITY
- Total goals in last match:
  - 0–1 = weak
  - 2–3 = medium
  - 4+ = strong over signal

3. BALANCE INDICATOR
- If both teams scored → HIGH BTTS probability
- If both conceded → HIGH over probability

━━━━━━━━━━━━━━━━━━━

⚖️ STEP 3 — COMBINED MATCH ENGINE

For the fixture:

- Both teams must have scored in last match → BTTS STRONG
- At least one team conceded → OVER SUPPORT
- Combined last-match goals ≥ 3 → OVER 2.5 VALID
- Combined last-match goals ≥ 4 → OVER 3.5 CONSIDERED

━━━━━━━━━━━━━━━━━━━

🚨 STEP 4 — TRAP FILTER (VERY IMPORTANT)

REJECT MATCH IF:
- Either team won 1–0 with clean sheet
- Either team lost 0–1 or 0–0
- Defensive dominance shown in last match
- One-sided scoring pattern

━━━━━━━━━━━━━━━━━━━

📈 STEP 5 — MARKET DECISION

- If BOTH teams scored + conceded → BTTS + Over 2.5
- If last match total goals ≥ 4 → upgrade to Over 3.5
- Otherwise → reject match

━━━━━━━━━━━━━━━━━━━

🏆 FINAL SELECTION RULE

Choose ONLY ONE MATCH with:
- Strongest single-match attacking signals
- Mutual scoring involvement
- Highest combined goal intensity
- No defensive dominance

━━━━━━━━━━━━━━━━━━━

📤 OUTPUT FORMAT (STRICT — NO EXPLANATION)

🔥 ULTRA ELITE GOALS PICK 🔥

Match: [Team A vs Team B]
Market: [BTTS + Over 2.5 / Over 3.5]
Confidence: [95–100%]
"""

# Prompt used when the user sends a result screenshot to extract
# whether the selected pick actually won or lost.
RESULT_PARSE_PROMPT = """
You are a football results parser.

The user will send a screenshot of match results.

Your job: look at the final scores and determine if a BTTS + Over 2.5 or Over 3.5 bet would have WON or LOST based on the goals shown.

Rules:
- BTTS = both teams scored at least 1 goal each
- Over 2.5 = total goals in match > 2
- Over 3.5 = total goals in match > 3

Respond ONLY with one of these two words (nothing else):
WIN
LOSS
"""


# =========================
# DB CONNECTION POOL
# =========================
_db_pool = None


def get_pool():
    global _db_pool
    if _db_pool is None:
        _db_pool = pool.SimpleConnectionPool(1, 5, DATABASE_URL)
    return _db_pool


def get_conn():
    return get_pool().getconn()


def release_conn(conn):
    get_pool().putconn(conn)


def init_db():
    conn = get_conn()
    try:
        with conn:
            cur = conn.cursor()
            cur.execute("""
            CREATE TABLE IF NOT EXISTS predictions (
                id SERIAL PRIMARY KEY,
                image_hash TEXT UNIQUE,
                prediction TEXT,
                features TEXT,
                ml_score FLOAT,
                final_score FLOAT,
                result INT,
                created_at TIMESTAMP DEFAULT NOW()
            )
            """)
    finally:
        release_conn(conn)


def save_pred(h, text, feat, ml, final):
    conn = get_conn()
    try:
        with conn:
            cur = conn.cursor()
            cur.execute("""
            INSERT INTO predictions (image_hash, prediction, features, ml_score, final_score)
            VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT (image_hash) DO NOTHING
            """, (h, text, json.dumps(feat.tolist()), ml, final))
    finally:
        release_conn(conn)


def fetch_pending():
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("""
        SELECT id, prediction, features
        FROM predictions
        WHERE result IS NULL
        ORDER BY id DESC
        """)
        return cur.fetchall()
    finally:
        release_conn(conn)


def update_result(pid, result):
    conn = get_conn()
    try:
        with conn:
            cur = conn.cursor()
            cur.execute("""
            UPDATE predictions SET result=%s WHERE id=%s
            """, (result, pid))
    finally:
        release_conn(conn)


def fetch_stats():
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("""
        SELECT
            COUNT(*) AS total,
            COUNT(result) AS graded,
            SUM(CASE WHEN result=1 THEN 1 ELSE 0 END) AS wins,
            SUM(CASE WHEN result=0 THEN 1 ELSE 0 END) AS losses
        FROM predictions
        """)
        return cur.fetchone()
    finally:
        release_conn(conn)


# =========================
# ML
# =========================
model = SGDClassifier(loss="log_loss")
trained = False

if os.path.exists(MODEL_FILE):
    model = joblib.load(MODEL_FILE)
    trained = True


def save_model():
    joblib.dump(model, MODEL_FILE)


def ml_predict(x):
    if not trained:
        return 0.5
    return float(model.predict_proba(x)[0][1])


def train_model(x, y):
    global trained
    if not trained:
        model.partial_fit(x, y, classes=np.array([0, 1]))
        trained = True
    else:
        model.partial_fit(x, y)
    save_model()


# =========================
# VISION
# =========================
def analyze(image_bytes: bytes, system_prompt: str = ELITE_PROMPT) -> str:
    b64 = base64.b64encode(image_bytes).decode()
    try:
        r = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {OPENROUTER_KEY}",
                "Content-Type": "application/json"
            },
            json={
                "model": "openai/gpt-4o-mini",
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": [
                        {"type": "text", "text": "Analyze this screenshot."},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
                    ]}
                ]
            },
            timeout=30
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    except requests.exceptions.Timeout:
        logger.error("OpenRouter timeout")
        return "❌ Analysis timed out. Please try again."
    except requests.exceptions.HTTPError as e:
        logger.error(f"OpenRouter HTTP error: {e}")
        return f"❌ API error ({r.status_code}). Please try again."
    except Exception as e:
        logger.error(f"OpenRouter unknown error: {e}")
        return "❌ Analysis failed. Please try again."


# =========================
# FEATURES
# =========================
def extract_features(text: str) -> np.ndarray:
    t = text.lower()
    btts = 1 if "btts" in t else 0
    over = 1 if "over" in t else 0
    no_pick = 1 if "no pick" in t else 0

    # Target the confidence number specifically, not the first digit found
    conf_match = re.search(r"[Cc]onfidence[:\s]+(\d+)", text)
    conf = int(conf_match.group(1)) / 100 if conf_match else 0.6

    return np.array([[conf, btts, over, no_pick]])


# =========================
# HASH
# =========================
def img_hash(img: Image.Image) -> str:
    return str(imagehash.phash(img))


# =========================
# HANDLERS
# =========================

# FIX: specific handler (result) registered BEFORE generic (photo)
async def handle_results(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        return

    await update.message.reply_text("📊 Processing results screenshot...")

    file = await context.bot.get_file(update.message.photo[-1].file_id)
    img_bytes = bytes(await file.download_as_bytearray())

    # Ask the AI to parse the result screenshot
    verdict = analyze(img_bytes, system_prompt=RESULT_PARSE_PROMPT).strip().upper()
    reward = 1 if "WIN" in verdict else 0

    rows = fetch_pending()
    updated = 0

    for pid, pred, feat_json in rows:
        try:
            feat_list = json.loads(feat_json)   # FIX: safe JSON, not eval()
            x = np.array(feat_list)
            train_model(x, np.array([reward]))
            update_result(pid, reward)
            updated += 1
        except Exception as e:
            logger.error(f"RL update error for pred {pid}: {e}")

    label = "✅ WIN" if reward == 1 else "❌ LOSS"
    await update.message.reply_text(
        f"Result detected: {label}\n📊 RL Updated: {updated} prediction(s)"
    )


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        await update.message.reply_text("⛔ Unauthorized.")
        return

    # Acknowledge immediately so user knows bot is working
    thinking = await update.message.reply_text("⚡ Analyzing fixtures...")

    file = await context.bot.get_file(update.message.photo[-1].file_id)
    img_bytes = bytes(await file.download_as_bytearray())   # FIX: cast to bytes

    img = Image.open(BytesIO(img_bytes))
    h = img_hash(img)

    text = analyze(img_bytes)
    x = extract_features(text)    # FIX: smarter feature extraction

    ml = ml_predict(x)
    final = (0.6 * x[0][0]) + (0.4 * ml)

    save_pred(h, text, x, ml, final)

    await thinking.delete()
    await update.message.reply_text(
        f"{text}\n\n🧠 ML Score: {ml:.2f}\n⚡ Final Score: {final:.2f}"
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "⚡ *ELITE GOALS ENGINE V15 ACTIVE*\n\n"
        "📸 Send a fixture screenshot → get a pick\n"
        "📸 Send a results screenshot with caption `result` → train the engine\n\n"
        "Commands:\n"
        "/start — show this message\n"
        "/stats — win rate & performance\n"
        "/help — usage guide",
        parse_mode="Markdown"
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📖 *HOW TO USE*\n\n"
        "1️⃣ Screenshot your BetPawa fixture page (must show league table + last match)\n"
        "2️⃣ Send it here — engine will pick the best BTTS/Over match\n\n"
        "3️⃣ After the match, screenshot the results page\n"
        "4️⃣ Send it with caption: `result`\n"
        "   → Engine learns from actual outcome\n\n"
        "📊 Use /stats to track performance over time",
        parse_mode="Markdown"
    )


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_allowed(update):
        return
    try:
        total, graded, wins, losses = fetch_stats()
        wins = wins or 0
        losses = losses or 0
        pending = total - graded
        rate = (wins / graded * 100) if graded else 0

        await update.message.reply_text(
            f"📊 *ENGINE PERFORMANCE*\n\n"
            f"Total Picks: {total}\n"
            f"Graded: {graded}\n"
            f"✅ Wins: {wins}\n"
            f"❌ Losses: {losses}\n"
            f"⏳ Pending: {pending}\n"
            f"🎯 Win Rate: {rate:.1f}%",
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.error(f"Stats error: {e}")
        await update.message.reply_text("❌ Could not fetch stats.")


# =========================
# MAIN
# =========================
def main():
    init_db()

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("stats", stats_cmd))

    # FIX: specific handler FIRST — result captions handled before generic photo
    app.add_handler(MessageHandler(
        filters.PHOTO & filters.CaptionRegex(re.compile(r"result", re.IGNORECASE)),
        handle_results
    ))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))

    logger.info("Bot started.")
    app.run_polling()


if __name__ == "__main__":
    main()
