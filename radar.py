import os
import requests
import numpy as np
import pandas as pd
import yfinance as yf
from datetime import datetime, timezone

BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
CHAT_ID = os.environ["CHAT_ID"].strip()
FORCE_REPORT = os.environ.get("FORCE_REPORT", "false").lower() == "true"

ALERT_READY = True
ALERT_WARN = True
USE_SESSION_LOCK = True   # فقط ۱۱:۰۰ تا ۲۲:۰۰ ایران (لندن + نیویورک)
BLOCK_WEEKEND = True      # سکوت کامل شنبه و یکشنبه (قانون SGB)

ASSETS = [
    {"name": "XAUUSD",  "type": "fx",     "yf": "GC=F"},
    {"name": "EURUSD",  "type": "fx",     "yf": "EURUSD=X"},
    {"name": "GBPUSD",  "type": "fx",     "yf": "GBPUSD=X"},
    {"name": "USDCAD",  "type": "fx",     "yf": "USDCAD=X"},
    {"name": "BTCUSDT", "type": "crypto", "binance": "BTCUSDT", "yf": "BTC-USD"},
    {"name": "ETHUSDT", "type": "crypto", "binance": "ETHUSDT", "yf": "ETH-USD"},
    {"name": "SOLUSDT", "type": "crypto", "binance": "SOLUSDT", "yf": "SOL-USD"},
    {"name": "XRPUSDT", "type": "crypto", "binance": "XRPUSDT", "yf": "XRP-USD"},
]


def send_telegram(text: str):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    r = requests.post(url, json={"chat_id": CHAT_ID, "text": text}, timeout=20)
    r.raise_for_status()


def fmt_price(v: float) -> str:
    if v is None or np.isnan(v):
        return "—"
    if v >= 1000:
        return f"{v:.2f}"
    if v >= 10:
        return f"{v:.3f}"
    return f"{v:.5f}"


def fetch_binance(symbol: str, interval: str, limit: int = 400) -> pd.DataFrame:
    url = "https://data-api.binance.vision/api/v3/klines"
    r = requests.get(url, params={"symbol": symbol, "interval": interval, "limit": limit}, timeout=15)
    r.raise_for_status()
    raw = r.json()
    df = pd.DataFrame(raw, columns=[
        "open_time", "Open", "High", "Low", "Close", "Volume",
        "close_time", "qav", "trades", "tbb", "tbq", "ign"
    ])
    df["Time"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
    return df.set_index("Time")[["Open", "High", "Low", "Close"]].astype(float)


def fetch_yf(ticker: str, period: str, interval: str) -> pd.DataFrame:
    df = yf.Ticker(ticker).history(period=period, interval=interval, auto_adjust=False)
    if df is None or df.empty:
        return pd.DataFrame()
    df = df[["Open", "High", "Low", "Close"]].dropna().astype(float)
    df.index = df.index.tz_localize("UTC") if df.index.tz is None else df.index.tz_convert("UTC")
    return df


def get_data(asset: dict):
    if asset["type"] == "crypto" and "binance" in asset:
        try:
            df15 = fetch_binance(asset["binance"], "15m", 300)
            df1h = fetch_binance(asset["binance"], "1h", 400)
            if len(df15) >= 100 and len(df1h) >= 200:
                df4h = df1h.resample("4h").agg({
                    "Open": "first", "High": "max", "Low": "min", "Close": "last"
                }).dropna()
                return df15, df1h, df4h
        except Exception:
            pass

    df15 = fetch_yf(asset["yf"], period="10d", interval="15m")
    df1h = fetch_yf(asset["yf"], period="60d", interval="1h")
    if df15.empty or df1h.empty:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    df4h = df1h.resample("4h").agg({
        "Open": "first", "High": "max", "Low": "min", "Close": "last"
    }).dropna()
    return df15, df1h, df4h


def calc_atr(df: pd.DataFrame, length: int = 14) -> pd.Series:
    h, l, c = df["High"], df["Low"], df["Close"]
    pc = c.shift(1)
    tr = pd.concat([(h - l), (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / length, adjust=False).mean()


def get_session_status(close_ts: pd.Timestamp):
    if BLOCK_WEEKEND and close_ts.weekday() >= 5:
        return False, "🚫 WKND"
    if not USE_SESSION_LOCK:
        return True, ""
    mins = close_ts.hour * 60 + close_ts.minute
    # 07:30 تا 18:30 UTC معادل 11:00 تا 22:00 به وقت زمستانی ایران
    if 7 * 60 + 30 <= mins <= 18 * 60 + 30:
        return True, ""
    return False, "🌙 OFF-HRS"


def get_4h_zones(df4h: pd.DataFrame):
    df = df4h.iloc[:-1].copy()
    atr = calc_atr(df, 14).values
    opens, highs, lows, closes = df["Open"].values, df["High"].values, df["Low"].values, df["Close"].values
    zones = []
    for i in range(15, len(df)):
        kept = []
        for is_sup, top_p, bot_p, tch, in_z in zones:
            broken = (closes[i] > top_p) if is_sup else (closes[i] < bot_p)
            if broken:
                continue
            tapped = (highs[i] >= bot_p) if is_sup else (lows[i] <= top_p)
            if tapped and not in_z:
                tch += 1
                in_z = True
                if tch >= 3:
                    continue
            elif not tapped:
                in_z = False
            kept.append([is_sup, top_p, bot_p, tch, in_z])
        zones = kept

        body = closes[i] - opens[i]
        rng = max(highs[i] - lows[i], 1e-9)
        if atr[i] <= 0:
            continue
        bull_imp = body > 1.05 * atr[i] and (body / rng) > 0.55
        bear_imp = (-body) > 1.05 * atr[i] and (abs(body) / rng) > 0.55
        b_low = min(lows[i - 1], lows[i])
        b_high = max(highs[i - 1], highs[i])
        d_top = max(opens[i - 1], closes[i - 1]) if (highs[i - 1] - lows[i - 1]) > 1.1 * atr[i] else highs[i - 1]
        s_bot = min(opens[i - 1], closes[i - 1]) if (highs[i - 1] - lows[i - 1]) > 1.1 * atr[i] else lows[i - 1]

        if bull_imp and d_top > b_low and closes[i] > d_top + 0.25 * atr[i]:
            zones.append([False, float(d_top), float(b_low), 0, False])
        if bear_imp and b_high > s_bot and closes[i] < s_bot - 0.25 * atr[i]:
            zones.append([True, float(b_high), float(s_bot), 0, False])
        if len(zones) > 25:
            zones = zones[-25:]
    return [z for z in zones if z[3] <= 1]


def analyze_asset(asset: dict):
    df15, df1h, df4h = get_data(asset)
    if len(df15) < 80 or len(df1h) < 60 or len(df4h) < 55:
        return {"name": asset["name"], "bias": "—", "status": "⚠️ NO DATA", "alert": ""}

    ema1h = df1h["Close"].ewm(span=50, adjust=False).mean()
    ema4h = df4h["Close"].ewm(span=50, adjust=False).mean()
    h1_bull = bool(df1h["Close"].iloc[-2] > ema1h.iloc[-2])
    h4_bull = bool(df4h["Close"].iloc[-2] > ema4h.iloc[-2])
    aligned_bull = h4_bull and h1_bull
    aligned_bear = (not h4_bull) and (not h1_bull)
    bias_txt = ("🟢" if h4_bull else "🔴") + ("🟢" if h1_bull else "🔴")

    df = df15.iloc[:-1].copy()
    last_ts = df.index[-1]
    if (datetime.now(timezone.utc) - last_ts).total_seconds() > 3600:
        return {"name": asset["name"], "bias": bias_txt, "status": "💤 CLOSED", "alert": ""}

    # قفل سشن و آخر هفته
    close_ts = last_ts + pd.Timedelta(minutes=15)
    session_ok, off_label = get_session_status(close_ts)
    if not session_ok:
        return {"name": asset["name"], "bias": bias_txt, "status": off_label, "alert": ""}

    zones_4h = get_4h_zones(df4h)
    dem_zones = [z for z in zones_4h if not z[0]]
    sup_zones = [z for z in zones_4h if z[0]]

    atr = calc_atr(df, 14).values
    highs, lows, closes = df["High"].values, df["Low"].values, df["Close"].values
    times = df.index
    n = len(df)

    days = times.floor("D")
    u_days = days.unique()
    pdh = pdl = np.nan
    if len(u_days) >= 2:
        prev_d = df[days == u_days[-2]]
        if not prev_d.empty:
            pdh, pdl = float(prev_d["High"].max()), float(prev_d["Low"].min())

    cur_d = df[days == u_days[-1]]
    asia_d = cur_d[(cur_d.index.hour >= 0) & (cur_d.index.hour < 7)]
    asia_h = float(asia_d["High"].max()) if not asia_d.empty else np.nan
    asia_l = float(asia_d["Low"].min()) if not asia_d.empty else np.nan

    piv = 6
    last_h = last_l = np.nan
    h_brk = l_brk = False
    s_dir = 0
    last_bull_brk = last_bear_brk = -999
    last_bull_poi = last_bear_poi = -999
    warn_l_now = warn_s_now = False

    for i in range(25, n):
        c_idx = i - piv
        if c_idx >= piv:
            if highs[c_idx] == np.max(highs[c_idx - piv: c_idx + piv + 1]):
                last_h, h_brk = highs[c_idx], False
            if lows[c_idx] == np.min(lows[c_idx - piv: c_idx + piv + 1]):
                last_l, l_brk = lows[c_idx], False

        if not np.isnan(last_h) and not h_brk and closes[i] > last_h:
            s_dir, last_bull_brk, h_brk = 1, i, True
        if not np.isnan(last_l) and not l_brk and closes[i] < last_l:
            s_dir, last_bear_brk, l_brk = -1, i, True

        in_asia = 0 <= times[i].hour < 7
        lo24, hi24 = np.min(lows[i - 24: i]), np.max(highs[i - 24: i])

        hit_dem = any(lows[i] <= z[1] and highs[i] >= z[2] for z in dem_zones)
        hit_sup = any(highs[i] >= z[2] and lows[i] <= z[1] for z in sup_zones)
        hit_pdl = (not np.isnan(pdl)) and lows[i] <= pdl and closes[i] >= pdl - 0.5 * atr[i]
        hit_pdh = (not np.isnan(pdh)) and highs[i] >= pdh and closes[i] <= pdh + 0.5 * atr[i]
        hit_asl = (not in_asia) and (not np.isnan(asia_l)) and lows[i] <= asia_l and closes[i] >= asia_l - 0.5 * atr[i]
        hit_ash = (not in_asia) and (not np.isnan(asia_h)) and highs[i] >= asia_h and closes[i] <= asia_h + 0.5 * atr[i]
        swp_lo = lows[i] < lo24 and closes[i] > lo24
        swp_hi = highs[i] > hi24 and closes[i] < hi24

        if hit_dem or hit_pdl or hit_asl or swp_lo:
            last_bull_poi = i
        if hit_sup or hit_pdh or hit_ash or swp_hi:
            last_bear_poi = i

        if i == n - 1:
            warn_l_now = hit_dem or hit_pdl or hit_asl
            warn_s_now = hit_sup or hit_pdh or hit_ash

    i = n - 1
    bull_ctx_ok = (i - last_bull_poi) <= 24
    bear_ctx_ok = (i - last_bear_poi) <= 24
    bull_struct_ok = (s_dir == 1) and ((i - last_bull_brk) <= 12) and (last_bull_brk >= last_bull_poi - 2)
    bear_struct_ok = (s_dir == -1) and ((i - last_bear_brk) <= 12) and (last_bear_brk >= last_bear_poi - 2)

    bull_fvg = lows[i] > highs[i - 2] and (lows[i] - highs[i - 2]) > 0.3 * atr[i]
    bear_fvg = highs[i] < lows[i - 2] and (lows[i - 2] - highs[i]) > 0.3 * atr[i]

    lo8, hi8 = float(np.min(lows[i - 7: i + 1])), float(np.max(highs[i - 7: i + 1]))

    e_l = float(lows[i])
    s_l = min(lo8, float(highs[i - 2])) - 0.15 * atr[i]
    rk_l = e_l - s_l
    sl_ok_l = (0.25 * atr[i]) < rk_l <= (3.5 * atr[i])

    e_s = float(highs[i])
    s_s = max(hi8, float(lows[i - 2])) + 0.15 * atr[i]
    rk_s = s_s - e_s
    sl_ok_s = (0.25 * atr[i]) < rk_s <= (3.5 * atr[i])

    # قفل مکان (Premium / Discount): خرید فقط در نیمه پایینی، فروش فقط در نیمه بالایی
    lo_win = float(np.min(lows[max(0, i - 95): i + 1]))
    hi_win = float(np.max(highs[max(0, i - 95): i + 1]))
    rng_hi = max(x for x in [hi_win, pdh, asia_h] if not np.isnan(x))
    rng_lo = min(x for x in [lo_win, pdl, asia_l] if not np.isnan(x))
    rng_span = max(rng_hi - rng_lo, 1e-9)
    rng_mid = (rng_hi + rng_lo) / 2.0

    price_now = float(closes[i])
    pos_l = int(round(((e_l - rng_lo) / rng_span) * 100))
    pos_s = int(round(((e_s - rng_lo) / rng_span) * 100))
    pos_now = (price_now - rng_lo) / rng_span

    loc_ok_l = (e_l <= rng_mid) and ((rng_hi - e_l) >= 0.8 * atr[i])
    loc_ok_s = (e_s >= rng_mid) and ((e_s - rng_lo) >= 0.8 * atr[i])

    ready_long = aligned_bull and bull_ctx_ok and bull_struct_ok and bull_fvg and sl_ok_l and loc_ok_l
    ready_short = aligned_bear and bear_ctx_ok and bear_struct_ok and bear_fvg and sl_ok_s and loc_ok_s

    status = "💤 WAIT"
    alert = ""

    if ready_long:
        tp1, tp2 = e_l + rk_l * 2.0, e_l + rk_l * 3.0
        status = "🔥 LONG"
        if ALERT_READY:
            alert = (
                f"🔥 READY LONG | {asset['name']}\n"
                f"• ENT: {fmt_price(e_l)} | SL: {fmt_price(s_l)}\n"
                f"• TP1: {fmt_price(tp1)} | TP2: {fmt_price(tp2)}\n"
                f"• 📍 Discount ({pos_l}% رنج)"
            )
    elif ready_short:
        tp1, tp2 = e_s - rk_s * 2.0, e_s - rk_s * 3.0
        status = "🔥 SHORT"
        if ALERT_READY:
            alert = (
                f"🔥 READY SHORT | {asset['name']}\n"
                f"• ENT: {fmt_price(e_s)} | SL: {fmt_price(s_s)}\n"
                f"• TP1: {fmt_price(tp1)} | TP2: {fmt_price(tp2)}\n"
                f"• 📍 Premium ({pos_s}% رنج)"
            )
    elif aligned_bull and warn_l_now and pos_now <= 0.50:
        status = "👀 LONG"
        if ALERT_WARN:
            alert = f"👀 WARN LONG (کمین‌گاه) | {asset['name']} @ {fmt_price(price_now)}"
    elif aligned_bear and warn_s_now and pos_now >= 0.50:
        status = "👀 SHORT"
        if ALERT_WARN:
            alert = f"👀 WARN SHORT (کمین‌گاه) | {asset['name']} @ {fmt_price(price_now)}"

    return {"name": asset["name"], "bias": bias_txt, "status": status, "alert": alert}


def main():
    results, alerts = [], []
    for asset in ASSETS:
        try:
            res = analyze_asset(asset)
        except Exception:
            res = {"name": asset["name"], "bias": "—", "status": "⚠️ ERR", "alert": ""}
        results.append(res)
        if res["alert"]:
            alerts.append(res["alert"])

    if alerts:
        msg = "🎯 Sniper Radar (15M):\n\n" + "\n\n".join(alerts)
        msg += "\n\n⚠️ خبر قرمز و دیوار 🧱 رو روی V3.2 چک کن!"
        send_telegram(msg)
    if FORCE_REPORT:
        lines = [f"{r['name']:<8} | {r['bias']} | {r['status']}" for r in results]
        msg = "📡 وضعیت فعلی ۸ بازار (Radar 8x):\n\n" + "\n".join(lines)
        send_telegram(msg)


if __name__ == "__main__":
    main()
