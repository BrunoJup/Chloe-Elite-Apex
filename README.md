# ⚡ ELITE GOALS ENGINE V15

## What Was Fixed
- Handler order bug (results never fired) → FIXED
- `eval()` security hole → replaced with `json.loads()`
- `analyze()` crashes on API errors → wrapped with try/except + timeout
- Broken reward logic (was reusing prediction text) → now AI parses actual result screenshot
- DB connections leaking → using connection pool with context managers
- `conf` regex grabbing wrong number → now targets "Confidence:" label
- `img_bytes` type mismatch → cast to `bytes` before PIL
- Added: `/stats` command, `/help` command, user whitelist, "thinking..." message

---

## Free Hosting: Render.com (Best Option)

### Why Render?
- Free worker service (no sleep timeout for background workers)
- Free PostgreSQL database (90 days, then $7/mo — but see Supabase below)
- GitHub deploy: push code → auto redeploy
- No credit card required

### Step 1 — Free Postgres Database (Supabase — forever free)
1. Go to https://supabase.com → create account
2. New project → copy the **Connection String** (URI format)
3. That's your `DATABASE_URL`

### Step 2 — Deploy Bot on Render
1. Push this folder to a GitHub repo
2. Go to https://render.com → New → Background Worker
3. Connect your GitHub repo
4. Set environment variables:
   - `TELEGRAM_BOT_TOKEN` — from @BotFather
   - `OPENROUTER_API_KEY` — from openrouter.ai
   - `DATABASE_URL` — from Supabase
   - `ALLOWED_USERS` — your Telegram numeric user ID (get from @userinfobot)
5. Build command: `pip install -r requirements.txt`
6. Start command: `python main.py`
7. Click Deploy

### Step 3 — Keep It Alive
Render free workers stay running 24/7 (unlike web services which sleep).
No extra setup needed.

---

## Alternative Free Hosts

| Platform | Notes |
|----------|-------|
| **Railway** | $5 free credit/month, very easy GitHub deploy |
| **Fly.io** | Free tier, needs Docker knowledge |
| **Koyeb** | Free worker, good for bots |
| **Termux (Android)** | Your phone = server, use `nohup python main.py &` — free forever but phone must stay on |

---

## Local / Termux Run

```bash
pip install -r requirements.txt

export TELEGRAM_BOT_TOKEN=your_token
export OPENROUTER_API_KEY=your_key
export DATABASE_URL=your_supabase_url
export ALLOWED_USERS=your_telegram_id

python main.py
```

To keep running after closing Termux:
```bash
nohup python main.py > bot.log 2>&1 &
```
