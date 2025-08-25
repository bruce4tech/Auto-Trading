#!/usr/bin/env python3
"""
TradeAlertBot — Render Web Service edition (free tier compatible)
- Starts a tiny HTTP server on $PORT (Render requires port binding for web services)
- Runs the Polygon→Discord scanning loop in the background
- Posts BUY / HOLD / SELL alerts to your Discord webhook
"""
import os, time, json, logging, threading, datetime as dt
from http.server import HTTPServer, BaseHTTPRequestHandler

import requests

try:
    from zoneinfo import ZoneInfo  # Python 3.9+
except Exception:
    from pytz import timezone as ZoneInfo

# -------------------- Config via environment variables --------------------
POLYGON_API_KEY = os.getenv("POLYGON_API_KEY", "").strip()
DISCORD_ALERT_WEBHOOK = os.getenv("DISCORD_ALERT_WEBHOOK_URL", "").strip()
DISCORD_WATCHLIST_WEBHOOK = os.getenv("DISCORD_WATCHLIST_WEBHOOK_URL", "").strip() or DISCORD_ALERT_WEBHOOK

PRICE_MIN = float(os.getenv("PRICE_MIN", "1.0"))
PRICE_MAX = float(os.getenv("PRICE_MAX", "15.0"))
TICKER_LIMIT = int(os.getenv("TICKER_LIMIT", "10"))
CHECK_INTERVAL_SECONDS = int(os.getenv("CHECK_INTERVAL_SECONDS", "60"))

PREMARKET_START = os.getenv("PREMARKET_START", "08:00")
REGULAR_START   = os.getenv("REGULAR_START", "09:30")
REGULAR_END     = os.getenv("REGULAR_END", "16:00")
AFTERHOURS_END  = os.getenv("AFTERHOURS_END", "18:30")

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(level=getattr(logging, LOG_LEVEL, logging.INFO),
                    format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("TradeAlertBot")

ET = ZoneInfo("America/New_York")

# -------------------- Tiny HTTP server (health) --------------------
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/healthz", "/ready"):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"ok")
        else:
            self.send_response(404)
            self.end_headers()

def start_http_server():
    port = int(os.getenv("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    log.info("HTTP health server listening on 0.0.0.0:%s", port)
    server.serve_forever()

# -------------------- Helpers --------------------
def now_et():
    return dt.datetime.now(ET)

def parse_hhmm(s: str) -> dt.time:
    h, m = map(int, s.split(":"))
    return dt.time(hour=h, minute=m, tzinfo=ET)

def in_trading_window(ts: dt.datetime) -> bool:
    t = ts.timetz()
    return parse_hhmm(PREMARKET_START) <= t < parse_hhmm(AFTERHOURS_END)

def post_discord(webhook: str, content: str):
    if not webhook:
        log.error("No Discord webhook; skipping post")
        return False
    try:
        r = requests.post(webhook, json={"content": content}, timeout=10)
        if 200 <= r.status_code < 300:
            return True
        log.warning("Discord post failed %s: %s", r.status_code, r.text[:200])
    except Exception as e:
        log.exception("Discord post error: %s", e)
    return False

def poly_get(url: str, params: dict = None, retries: int = 2, backoff: float = 0.8):
    assert POLYGON_API_KEY, "Missing POLYGON_API_KEY"
    params = dict(params or {})
    params["apiKey"] = POLYGON_API_KEY
    for i in range(retries + 1):
        try:
            r = requests.get(url, params=params, timeout=10)
            if r.status_code == 429:
                time.sleep(backoff * (i + 1))
                continue
            if 200 <= r.status_code < 300:
                return r.json()
            log.warning("Polygon %s failed %s: %s", url, r.status_code, r.text[:200])
        except Exception as e:
            log.warning("Polygon error: %s", e)
        time.sleep(backoff * (i + 1))
    return None

def get_top_gainers(limit=100):
    data = poly_get("https://api.polygon.io/v2/snapshot/locale/us/markets/stocks/gainers")
    if not data or "tickers" not in data:
        return []
    return data["tickers"][:limit]

def get_minute_agg(ticker: str, minutes_back: int = 120):
    end = now_et().astimezone(dt.timezone.utc)
    start = end - dt.timedelta(minutes=minutes_back)
    url = f"https://api.polygon.io/v2/aggs/ticker/{ticker}/range/1/minute/{start.strftime('%Y-%m-%dT%H:%M:%SZ')}/{end.strftime('%Y-%m-%dT%H:%M:%SZ')}"
    params = {"adjusted": "true", "sort": "asc", "limit": 50000}
    data = poly_get(url, params)
    if not data or "results" not in data:
        return []
    return data["results"]

def compute_vwap(aggs):
    if not aggs: return None
    pv = 0.0; v = 0.0
    for c in aggs:
        p = c.get("c"); vol = c.get("v", 0)
        if p is None or vol is None: continue
        pv += p * vol; v += vol
    return pv / v if v > 0 else None

def sma(vals, n):
    if len(vals) < n: return None
    s = vals[-n:]
    return sum(s) / len(s)

# -------------------- Strategy --------------------
class Engine:
    def __init__(self):
        self.watchlist = []
        self.cooldowns = {}  # ticker -> last alert ts
        self.positions = {}  # ticker -> dict

    def build_watchlist(self):
        raw = get_top_gainers(limit=100)
        picks = []
        for g in raw:
            t = g.get("ticker")
            last = (g.get("lastTrade", {}) or {}).get("p")
            if not t or last is None: continue
            if PRICE_MIN <= last <= PRICE_MAX:
                picks.append(t)
            if len(picks) >= TICKER_LIMIT: break
        if picks:
            self.watchlist = picks
            post_discord(DISCORD_WATCHLIST_WEBHOOK,
                         f"**📊 Watchlist (auto)** — ${PRICE_MIN:.2f}–${PRICE_MAX:.2f}: " + ", ".join(self.watchlist))

    def maybe_signal(self, ticker: str):
        # cooldown ~3 min
        now = now_et()
        last_ts = self.cooldowns.get(ticker)
        if last_ts and (now - last_ts).total_seconds() < 180:
            return

        aggs = get_minute_agg(ticker, minutes_back=90)
        if len(aggs) < 10: return
        closes = [c["c"] for c in aggs if "c" in c]
        vols   = [c.get("v", 0) for c in aggs]
        last = closes[-1]
        avg20 = sum(vols[-20:]) / max(1, min(20, len(vols)))
        lastv = vols[-1] or 0
        vwap = compute_vwap(aggs)
        hi = max(c.get("h", 0) for c in aggs)
        s3 = sma(closes, 3); s5 = sma(closes, 5)
        if None in (last, vwap, hi, s3, s5) or avg20 == 0: return

        breakout = (last > hi * 1.0015) and (last > vwap) and (last > s5) and (lastv > avg20 * 1.5)
        scalp    = (last > vwap) and (s3 > s5) and (lastv > avg20 * 1.2)

        if breakout or scalp:
            stop_pct   = 0.015 if breakout else 0.012
            target_pct = 0.035 if breakout else 0.025
            stop   = round(last * (1 - stop_pct), 4)
            target = round(last * (1 + target_pct), 4)
            urgency = "🚀" if breakout else "⚠️"
            msg = f"BUY: {ticker} @ {last:.4f} | Stop {stop:.4f} | PT {target:.4f} {urgency}"
            if post_discord(DISCORD_ALERT_WEBHOOK, msg):
                self.cooldowns[ticker] = now

    def loop(self):
        assert POLYGON_API_KEY, "Set POLYGON_API_KEY"
        assert DISCORD_ALERT_WEBHOOK, "Set DISCORD_ALERT_WEBHOOK_URL"

        post_discord(DISCORD_ALERT_WEBHOOK, "🤖 TradeAlertBot (Render) starting…")
        while True:
            ts = now_et()
            # weekdays only
            if ts.weekday() < 5:
                # premarket watchlist at 8:00 / 8:30
                if parse_hhmm(PREMARKET_START) <= ts.timetz() < parse_hhmm(REGULAR_START):
                    if not self.watchlist or ts.minute in (0, 30):
                        try: self.build_watchlist()
                        except Exception as e: log.warning("watchlist error: %s", e)
                # scanning during trading window
                if in_trading_window(ts) and self.watchlist:
                    for t in list(self.watchlist):
                        try: self.maybe_signal(t)
                        except Exception as e: log.warning("scan %s error: %s", t, e)
                        time.sleep(0.25)
                    time.sleep(CHECK_INTERVAL_SECONDS)
                else:
                    time.sleep(30)
            else:
                time.sleep(60)

def start_engine_thread():
    eng = Engine()
    th = threading.Thread(target=eng.loop, daemon=True)
    th.start()
    return th

if __name__ == "__main__":
    # Start scanning engine in the background
    start_engine_thread()
    # Start tiny HTTP server for Render
    start_http_server()
