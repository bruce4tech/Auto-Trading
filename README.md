# TradeAlertBot — Render Web Service (free)

This version runs as a **Render Web Service** (free tier) by starting a tiny HTTP server on `$PORT` (as Render requires) **and** running the scanner loop in the background.

## 1) What you need
- **Discord Webhook URL** for your `🚨-trade-alerts` channel
- **Polygon API key** (free tier): https://polygon.io

## 2) Deploy with Render (two options)

### Option A — Blueprints (recommended, 1-click)
1. Put these files in a **GitHub repo** (root): `trade_alert_bot.py`, `requirements.txt`, `render.yaml`.
2. In Render: **New → Blueprint** → select your repo (with `render.yaml`).
3. On the variables screen, set secrets:
   - `POLYGON_API_KEY`
   - `DISCORD_ALERT_WEBHOOK_URL`
   - (optional) `DISCORD_WATCHLIST_WEBHOOK_URL` if you want watchlist in a separate channel
4. Click **Apply**. Render will build & deploy on the **free** plan.

### Option B — Web Service (manual)
1. Create a new **Web Service** → connect your GitHub repo with these files.
2. Environment: **Python**.
3. **Build Command:** `pip install -r requirements.txt`
4. **Start Command:** `python trade_alert_bot.py`
5. **Environment Variables:** set the keys listed above.
6. Deploy on the **Free** plan.

## 3) What it does
- **08:00 ET** — Posts a 10‑ticker **watchlist** (top gainers filtered to $1–$15).
- **09:30–18:30 ET** — Scans watchlist every minute for **breakout**/**scalp** and posts:
  - `BUY: TICKR @ price | Stop | PT | 🚀/⚠️`
  - Occasional `HOLD … ⏳`
  - `SELL … ✅/❌` when target/stop is hit (basic management)

## 4) Tuning
Change via env vars (in Render dashboard or `render.yaml`): price band, ticker limit, cadence, hours, log level.

> Educational only. Markets are risky; manage position sizes and stops.
