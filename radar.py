import os
import requests
import numpy as np
import pandas as pd
import yfinance as yf
from datetime import datetime, timezone, timedelta

BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
CHAT_ID = os.environ["CHAT_ID"].strip()
FORCE_REPORT = os.environ.get("FORCE_REPORT", "false").lower() == "true"
RADAR_CMD = os.environ.get("RADAR_CMD", "").strip()

ALERT_READY = True
ALERT_WARN = True
USE_SESSION_LOCK = True          # فقط ۱۱:۰۰ تا ۲۲:۰۰ ایران (لندن + نیویورک)
BLOCK_FRIDAY = True              # جمعه‌ها ترید جدید ممنوع (فقط دوشنبه تا پنج‌شنبه)
BLOCK_WEEKEND = True             # سکوت کامل شنبه و یکشنبه (قانون SGB)

# قفل حداقل استاپ روی تایم ۵ دقیقه برای جلوگیری از خوردن استاپ با اسپرد .x
MIN_SL_XAU = 2.0                 # حداقل ۲ دلار روی طلا
MIN_SL_FX = 0.0007               # حداقل ۷ پیپ روی یورو و پوند
MIN_SL_JPY = 0.07                # حداقل ۷ پیپ روی جفت‌های ین
MIN_SL_BTC = 50.0                # حداقل ۵۰ دلار روی بیت‌کوین

ACCOUNT_BALANCE = 1000.0         # بالانس حساب ($)
RISK_HALF_PCT = 0.5              # ریسک استاندارد نیم درصد ($5)
RISK_FULL_PCT = 1.0              # ریسک یک درصد ($10)

# واچ‌لیست قفل‌شده‌ی ۷تایی (V4.2 5M Auto: fast=True ➔ STD | fast=False ➔ SYNC)
ASSETS = [
    {"name": "XAUUSD",  "type": "fx",     "fast": True,  "yf": "GC=F"},
    {"name": "EURUSD",  "type": "fx",     "fast": False, "yf": "EURUSD=X"},
    {"name": "GBPUSD",  "type": "fx",     "fast": False, "yf": "GBPUSD=X"},
    {"name": "USDJPY",  "type": "fx",     "fast": False, "yf": "USDJPY=X"},
    {"name": "GBPJPY",  "type": "fx",     "fast": False, "yf": "GBPJPY=X"},
    {"name": "EURJPY",  "type": "fx",     "fast": False, "yf": "EURJPY=X"},
    {"name": "BTCUSDT", "type": "crypto", "fast": True,  "binance": "BTCUSDT", "yf": "BTC-USD"},
]

KEYBOARD = {
    "keyboard": [
        ["📡 آمار کل ۷ بازار"],
        ["🥇 طلا", "💶 یورو", "💷 پوند", "₿ بیت"],
        ["💴 ین", "🇬🇧 پوندین", "🇪🇺 یوروین"],
    ],
    "resize_keyboard": True,
    "is_persistent": False,
}

_USDJPY_CACHE = None


def send_telegram(text: str):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    chunks = []
    cur = ""
    for block in text.split("\n\n"):
        if len(cur) + len(block) + 2 > 3900:
            if cur:
                chunks.append(cur)
            cur = block
        else:
            cur = f"{cur}\n\n{block}" if cur else block
    if cur:
        chunks.append(cur)
    for idx, part in enumerate(chunks):
        payload = {"chat_id": CHAT_ID, "text": part, "parse_mode": "HTML"}
        if idx == len(chunks) - 1:
            payload["reply_markup"] = KEYBOARD
        r = requests.post(url, json=payload, timeout=20)
        r.raise_for_status()


def delete_telegram(msg_id: str):
    if not msg_id or not str(msg_id).isdigit():
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/deleteMessage",
            json={"chat_id": CHAT_ID, "message_id": int(msg_id)},
            timeout=10,
        )
    except Exception:
        pass


def fmt_price(v) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "—"
    if v >= 1000:
        return f"{v:.2f}"
    if v >= 10:
        return f"{v:.3f}"
    return f"{v:.5f}"


def fmt_usd(v: float) -> str:
    return f"{int(v)}" if float(v).is_integer() else f"{v:.2f}".rstrip("0").rstrip(".")


def min_sl_distance(asset: dict) -> float:
    name = asset["name"]
    if asset["type"] == "crypto":
        return MIN_SL_BTC
    if name == "XAUUSD":
        return MIN_SL_XAU
    if name.endswith("JPY"):
        return MIN_SL_JPY
    return MIN_SL_FX


def fmt_sl_dist(asset: dict, rk: float) -> str:
    name = asset["name"]
    if asset["type"] == "crypto":
        return f"${rk:.0f}"
    if name == "XAUUSD":
        return f"${rk:.2f}"
    if name.endswith("JPY"):
        return f"{rk * 100:.1f}p"
    return f"{rk * 10000:.1f}p"


def get_usdjpy_rate() -> float:
    global _USDJPY_CACHE
    if _USDJPY_CACHE and _USDJPY_CACHE > 0:
        return _USDJPY_CACHE
    try:
        df = fetch_biquote("USDJPY", "5m", 5)
        if not df.empty:
            _USDJPY_CACHE = float(df["Close"].iloc[-1])
            return _USDJPY_CACHE
    except Exception:
        pass
    try:
        df = fetch_yf("USDJPY=X", period="5d", interval="1h")
        if not df.empty:
            _USDJPY_CACHE = float(df["Close"].iloc[-1])
            return _USDJPY_CACHE
    except Exception:
        pass
    return 155.0


def calc_size(asset: dict, entry: float, sl: float, risk_pct: float) -> str:
    risk_usd = ACCOUNT_BALANCE * (risk_pct / 100.0)
    rk = abs(entry - sl)
    if rk <= 0 or entry <= 0:
        return "—"
    if asset["type"] == "crypto":
        units = risk_usd / rk
        coin = asset["name"].replace("USDT", "")
        if units >= 100:
            return f"{units:.1f} {coin}"
        if units >= 1:
            return f"{units:.2f} {coin}"
        return f"{units:.4f} {coin}"

    name = asset["name"]
    if name == "XAUUSD":
        usd_per_lot = rk * 100.0
    elif name == "USDJPY":
        usd_per_lot = (rk / entry) * 100000.0
    elif name.endswith("JPY"):
        jpy_rate = get_usdjpy_rate()
        usd_per_lot = (rk / jpy_rate) * 100000.0
    else:
        usd_per_lot = rk * 100000.0

    lots = risk_usd / usd_per_lot
    if lots < 0.01:
        min_risk = 0.01 * usd_per_lot
        return f"0.01 Lot (min ≈ ${min_risk:.1f})"
    return f"{lots:.2f} Lot"


def fetch_binance(symbol: str, interval: str, limit: int = 800) -> pd.DataFrame:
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


def fetch_biquote(symbol: str, interval: str, limit: int = 500) -> pd.DataFrame:
    url = f"https://biquote.io/api/{symbol}/ohlc"
    r = requests.get(url, params={"interval": interval, "limit": limit}, timeout=15)
    r.raise_for_status()
    raw = r.json()
    bars = raw.get("bars", raw) if isinstance(raw, dict) else raw
    if not bars:
        return pd.DataFrame()
    df = pd.DataFrame(bars)
    cols = {c.lower(): c for c in df.columns}
    t_col = cols.get("opentime") or cols.get("time") or cols.get("timestamp")
    if not t_col or not all(k in cols for k in ("open", "high", "low", "close")):
        return pd.DataFrame()
    if pd.api.types.is_numeric_dtype(df[t_col]):
        unit = "ms" if float(df[t_col].iloc[0]) > 1e11 else "s"
        df["Time"] = pd.to_datetime(df[t_col], unit=unit, utc=True)
    else:
        df["Time"] = pd.to_datetime(df[t_col], utc=True)
    df = df.rename(columns={
        cols["open"]: "Open",
        cols["high"]: "High",
        cols["low"]: "Low",
        cols["close"]: "Close",
    })
    df = df.set_index("Time")[["Open", "High", "Low", "Close"]].astype(float)
    return df[~df.index.duplicated(keep="last")].sort_index()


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
            df5 = fetch_binance(asset["binance"], "5m", 800)
            df1h = fetch_binance(asset["binance"], "1h", 400)
            if len(df5) >= 350 and len(df1h) >= 200:
                df4h = df1h.resample("4h").agg({
                    "Open": "first", "High": "max", "Low": "min", "Close": "last"
                }).dropna()
                return df5, df1h, df4h
        except Exception:
            pass

    if asset["type"] == "fx":
        try:
            df5 = pd.DataFrame()
            for lim in (750, 500):
                try:
                    df5 = fetch_biquote(asset["name"], "5m", lim)
                    if len(df5) >= 350:
                        break
                except Exception:
                    continue
            df1h = fetch_biquote(asset["name"], "1h", 500)
            df4h = fetch_biquote(asset["name"], "4h", 250)
            if len(df4h) < 60 and len(df1h) >= 240:
                df4h = df1h.resample("4h").agg({
                    "Open": "first", "High": "max", "Low": "min", "Close": "last"
                }).dropna()
            if len(df5) >= 350 and len(df1h) >= 100 and len(df4h) >= 55:
                return df5, df1h, df4h
        except Exception:
            pass

    df5 = fetch_yf(asset["yf"], period="7d", interval="5m")
    df1h = fetch_yf(asset["yf"], period="60d", interval="1h")
    if df5.empty or df1h.empty:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    df4h = df1h.resample("4h").agg({
        "Open": "first", "High": "max", "Low": "min", "Close": "last"
    }).dropna()
    return df5, df1h, df4h


def calc_atr(df: pd.DataFrame, length: int = 14) -> pd.Series:
    h, l, c = df["High"], df["Low"], df["Close"]
    pc = c.shift(1)
    tr = pd.concat([(h - l), (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / length, adjust=False).mean()


def get_session_status(close_ts: pd.Timestamp):
    if BLOCK_FRIDAY and close_ts.weekday() == 4:
        return False, "🚫 FRIDAY"
    if BLOCK_WEEKEND and close_ts.weekday() >= 5:
        return False, "🚫 WKND"
    if not USE_SESSION_LOCK:
        return True, ""
    mins = close_ts.hour * 60 + close_ts.minute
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

    # تمام زون‌های فعال (تا ۲ تاچ؛ مطابق V4.2)
    return [[z[0], z[1], z[2], z[3]] for z in zones]


def nearest_zone_str(zones, price: float, is_sup: bool) -> str:
    cands = [z for z in zones if (z[1] >= price if is_sup else z[2] <= price)]
    if not cands:
        return "—"
    z = min(cands, key=lambda item: abs((item[2] if is_sup else item[1]) - price))
    tag = "F" if z[3] == 0 else f"{z[3]}x"
    return f"{fmt_price(z[2])}-{fmt_price(z[1])} ({tag})"


def in_opp_wall(is_long: bool, ep: float, sup_zones: list, dem_zones: list) -> bool:
    opp = sup_zones if is_long else dem_zones
    return any(z[2] <= ep <= z[1] for z in opp)


def has_opp_wall(is_long: bool, ep: float, rk: float, sup_zones: list, dem_zones: list) -> bool:
    min_clean = rk * 1.5
    if is_long:
        return any(z[2] > ep and (z[2] - ep) < min_clean for z in sup_zones)
    return any(z[1] < ep and (ep - z[1]) < min_clean for z in dem_zones)


def analyze_asset(asset: dict, report_only: bool = False):
    global _USDJPY_CACHE
    df5, df1h, df4h = get_data(asset)
    if len(df5) < 120 or len(df1h) < 60 or len(df4h) < 55:
        return {"name": asset["name"], "type": asset["type"], "bias": "—", "status": "⚠️ NO DATA", "alert": "", "info": None}

    # تنظیمات خودکار V4.2 5M Auto
    is_fast = bool(asset.get("fast", False))
    mode_tag = "STD" if is_fast else "SYNC"
    ctx_bars = 24 if is_fast else 72       # 2h (Fast) vs 6h (Forex)
    struct_bars = 12 if is_fast else 36    # 1h (Fast) vs 3h (Forex)
    tol_bars = 2 if is_fast else 6
    expiry_mins = 40 if is_fast else 120   # 8 bars (40m) vs 24 bars (2h)
    expiry_txt = "40m (8 کندل 5M)" if is_fast else "2h (24 کندل 5M)"

    ema1h = df1h["Close"].ewm(span=50, adjust=False).mean()
    ema4h = df4h["Close"].ewm(span=50, adjust=False).mean()
    h1_bull = bool(df1h["Close"].iloc[-2] > ema1h.iloc[-2])
    h4_bull = bool(df4h["Close"].iloc[-2] > ema4h.iloc[-2])
    aligned_bull = h4_bull and h1_bull
    aligned_bear = (not h4_bull) and (not h1_bull)
    b4 = "🟢" if h4_bull else "🔴"
    b1 = "🟢" if h1_bull else "🔴"
    bias_txt = b4 + b1

    df = df5.iloc[:-1].copy()
    last_ts = df.index[-1]
    stale = (datetime.now(timezone.utc) - last_ts).total_seconds() > 3600
    close_ts = last_ts + pd.Timedelta(minutes=5)
    session_ok, off_label = get_session_status(close_ts)

    if asset["name"] == "USDJPY" and not df.empty:
        _USDJPY_CACHE = float(df["Close"].iloc[-1])

    if not report_only:
        if stale:
            return {"name": asset["name"], "type": asset["type"], "bias": bias_txt, "status": "💤 CLOSED", "alert": "", "info": None}
        if not session_ok:
            return {"name": asset["name"], "type": asset["type"], "bias": bias_txt, "status": off_label, "alert": "", "info": None}

    zones_4h = get_4h_zones(df4h)
    all_dem_zones = [z for z in zones_4h if not z[0]]
    all_sup_zones = [z for z in zones_4h if z[0]]
    # برخورد به زون 4H برای POI فقط برای زون‌های تازه یا 1x (مطابق V4.2)
    poi_dem_zones = [z for z in all_dem_zones if z[3] <= 1]
    poi_sup_zones = [z for z in all_sup_zones if z[3] <= 1]

    atr = calc_atr(df, 14).values
    highs, lows, closes = df["High"].values, df["Low"].values, df["Close"].values
    times = df.index
    n = len(df)

    # انتخاب آخرین روز معاملاتیِ کامل (حداقل ۶۰ کندل ۵م = ۵ ساعت، برای رد کردن یکشنبه‌شب)
    days = times.floor("D")
    u_days = days.unique()
    pdh = pdl = np.nan
    for d in reversed(u_days[:-1]):
        cand = df[days == d]
        if len(cand) >= 60:
            pdh, pdl = float(cand["High"].max()), float(cand["Low"].min())
            break

    cur_d = df[days == u_days[-1]]
    asia_d = cur_d[(cur_d.index.hour >= 0) & (cur_d.index.hour < 7)]
    asia_h = float(asia_d["High"].max()) if not asia_d.empty else np.nan
    asia_l = float(asia_d["Low"].min()) if not asia_d.empty else np.nan

    piv = 2
    last_h = last_l = np.nan
    h_brk = l_brk = False
    s_dir = 0
    last_bull_brk = last_bear_brk = -9999
    last_bull_poi = last_bear_poi = -9999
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

        hit_dem = any(lows[i] <= z[1] and highs[i] >= z[2] for z in poi_dem_zones)
        hit_sup = any(highs[i] >= z[2] and lows[i] <= z[1] for z in poi_sup_zones)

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
    bull_ctx_ok = (i - last_bull_poi) <= ctx_bars
    bear_ctx_ok = (i - last_bear_poi) <= ctx_bars

    # فقط ستاپ خالص STD (هم‌جهت بودن کامل 4H و 1H)
    bias_ok_long = aligned_bull
    bias_ok_short = aligned_bear

    bull_struct_ok = (s_dir == 1) and ((i - last_bull_brk) <= struct_bars) and (last_bull_brk >= last_bull_poi - tol_bars)
    bear_struct_ok = (s_dir == -1) and ((i - last_bear_brk) <= struct_bars) and (last_bear_brk >= last_bear_poi - tol_bars)

    bull_fvg = lows[i] > highs[i - 2] and (lows[i] - highs[i - 2]) > 0.3 * atr[i]
    bear_fvg = highs[i] < lows[i - 2] and (lows[i - 2] - highs[i]) > 0.3 * atr[i]

    lo8, hi8 = float(np.min(lows[i - 7: i + 1])), float(np.max(highs[i - 7: i + 1]))
    min_sl = min_sl_distance(asset)

    e_l = float(lows[i])
    s_l = min(lo8, float(highs[i - 2])) - 0.15 * atr[i]
    rk_l = e_l - s_l
    sl_ok_l = (0.25 * atr[i]) < rk_l <= (3.5 * atr[i]) and (rk_l >= min_sl)

    e_s = float(highs[i])
    s_s = max(hi8, float(lows[i - 2])) + 0.15 * atr[i]
    rk_s = s_s - e_s
    sl_ok_s = (0.25 * atr[i]) < rk_s <= (3.5 * atr[i]) and (rk_s >= min_sl)

    # رنج ۲۴ ساعته روی تایم ۵ دقیقه = ۲۸۸ کندل
    lo_win = float(np.min(lows[max(0, i - 287): i + 1]))
    hi_win = float(np.max(highs[max(0, i - 287): i + 1]))
    rng_hi = max(x for x in [hi_win, pdh, asia_h] if not np.isnan(x))
    rng_lo = min(x for x in [lo_win, pdl, asia_l] if not np.isnan(x))
    rng_span = max(rng_hi - rng_lo, 1e-9)
    rng_mid = (rng_hi + rng_lo) / 2.0

    price_now = float(closes[i])
    pos_l = int(round(((e_l - rng_lo) / rng_span) * 100))
    pos_s = int(round(((e_s - rng_lo) / rng_span) * 100))
    pos_now = (price_now - rng_lo) / rng_span
    pos_pct = int(round(pos_now * 100))
    loc_label = f"Premium ({pos_pct}%)" if pos_pct >= 50 else f"Discount ({pos_pct}%)"
    loc_short = f"Prem {pos_pct}%" if pos_pct >= 50 else f"Disc {pos_pct}%"

    sup_str = nearest_zone_str(all_sup_zones, price_now, True)
    dem_str = nearest_zone_str(all_dem_zones, price_now, False)

    bal_txt = fmt_usd(ACCOUNT_BALANCE)
    risk_half_usd = fmt_usd(ACCOUNT_BALANCE * (RISK_HALF_PCT / 100.0))
    risk_full_usd = fmt_usd(ACCOUNT_BALANCE * (RISK_FULL_PCT / 100.0))
    exp_ir = (close_ts + pd.Timedelta(minutes=expiry_mins) + pd.Timedelta(hours=3, minutes=30)).strftime("%H:%M IRST")

    loc_ok_l = (e_l <= rng_mid) and ((rng_hi - e_l) >= 0.8 * atr[i])
    loc_ok_s = (e_s >= rng_mid) and ((e_s - rng_lo) >= 0.8 * atr[i])

    # قفل سخت دیوار مخالف 4H (ورود داخل شکم زون مخالف ممنوع)
    not_in_wall_l = not in_opp_wall(True, e_l, all_sup_zones, all_dem_zones)
    not_in_wall_s = not in_opp_wall(False, e_s, all_sup_zones, all_dem_zones)

    can_trade = (not stale) and session_ok
    ready_long = can_trade and bias_ok_long and bull_ctx_ok and bull_struct_ok and bull_fvg and sl_ok_l and loc_ok_l and not_in_wall_l
    ready_short = can_trade and bias_ok_short and bear_ctx_ok and bear_struct_ok and bear_fvg and sl_ok_s and loc_ok_s and not_in_wall_s

    watch_long = can_trade and aligned_bull and warn_l_now and pos_now <= 0.50
    watch_short = can_trade and aligned_bear and warn_s_now and pos_now >= 0.50

    status = "💤 CLOSED" if stale else (off_label if not session_ok else "💤 WAIT")
    alert = ""

    if ready_long:
        tp1, tp2 = e_l + rk_l * 2.0, e_l + rk_l * 3.0
        size_half = calc_size(asset, e_l, s_l, RISK_HALF_PCT)
        size_full = calc_size(asset, e_l, s_l, RISK_FULL_PCT)
        sl_atr = rk_l / atr[i]
        sl_dist = fmt_sl_dist(asset, rk_l)
        wall_flag = has_opp_wall(True, e_l, rk_l, all_sup_zones, all_dem_zones)
        wall_tag = " 🧱" if wall_flag else ""
        status = f"🔥 LONG{wall_tag}"
        if ALERT_READY:
            alert = (
                f"🚀 <b>{asset['name']}</b> [{mode_tag}]{wall_tag}\n"
                f"🟢 <b>Long</b> 🔼\n"
                f"📍 Entry: <code>{fmt_price(e_l)}</code> (Limit)\n"
                f"⛔ Stop-Loss: <code>{fmt_price(s_l)}</code> ({sl_dist} • {sl_atr:.1f} ATR)\n"
                f"⏱ Expiry: <b>{expiry_txt} — تا {exp_ir}</b>\n\n"
                f"💰 <b>SIZE (Balance ${bal_txt}):</b>\n"
                f"• {RISK_HALF_PCT:g}% (${risk_half_usd}) ➔ <b>{size_half}</b>\n"
                f"• {RISK_FULL_PCT:g}% (${risk_full_usd}) ➔ <b>{size_full}</b>\n\n"
                f"<b>TARGETS:</b>\n"
                f"🎯 TP1 (2R): <code>{fmt_price(tp1)}</code>{wall_tag}\n"
                f"🎯 TP2 (3R): <code>{fmt_price(tp2)}</code>\n\n"
                f"📊 <b>DETAILS (5M Sniper V4.2 {mode_tag}):</b>\n"
                f"• Bias: 4H{b4} 1H{b1} | Discount ({pos_l}%)\n"
                f"• Cancel: تا <code>{exp_ir}</code> یا تاچ TP1 قبل از ورود\n"
                f"• Asia: <code>{fmt_price(asia_h)}</code> / <code>{fmt_price(asia_l)}</code>\n"
                f"• PDH/L: <code>{fmt_price(pdh)}</code> / <code>{fmt_price(pdl)}</code>\n"
                f"• 4H Sup: {sup_str}\n"
                f"• 4H Dem: {dem_str}"
            )
    elif ready_short:
        tp1, tp2 = e_s - rk_s * 2.0, e_s - rk_s * 3.0
        size_half = calc_size(asset, e_s, s_s, RISK_HALF_PCT)
        size_full = calc_size(asset, e_s, s_s, RISK_FULL_PCT)
        sl_atr = rk_s / atr[i]
        sl_dist = fmt_sl_dist(asset, rk_s)
        wall_flag = has_opp_wall(False, e_s, rk_s, all_sup_zones, all_dem_zones)
        wall_tag = " 🧱" if wall_flag else ""
        status = f"🔥 SHORT{wall_tag}"
        if ALERT_READY:
            alert = (
                f"🚀 <b>{asset['name']}</b> [{mode_tag}]{wall_tag}\n"
                f"🔴 <b>Short</b> 🔽\n"
                f"📍 Entry: <code>{fmt_price(e_s)}</code> (Limit)\n"
                f"⛔ Stop-Loss: <code>{fmt_price(s_s)}</code> ({sl_dist} • {sl_atr:.1f} ATR + اسپرد Ask)\n"
                f"⏱ Expiry: <b>{expiry_txt} — تا {exp_ir}</b>\n\n"
                f"💰 <b>SIZE (Balance ${bal_txt}):</b>\n"
                f"• {RISK_HALF_PCT:g}% (${risk_half_usd}) ➔ <b>{size_half}</b>\n"
                f"• {RISK_FULL_PCT:g}% (${risk_full_usd}) ➔ <b>{size_full}</b>\n\n"
                f"<b>TARGETS:</b>\n"
                f"🎯 TP1 (2R): <code>{fmt_price(tp1)}</code>{wall_tag}\n"
                f"🎯 TP2 (3R): <code>{fmt_price(tp2)}</code>\n\n"
                f"📊 <b>DETAILS (5M Sniper V4.2 {mode_tag}):</b>\n"
                f"• Bias: 4H{b4} 1H{b1} | Premium ({pos_s}%)\n"
                f"• Cancel: تا <code>{exp_ir}</code> یا تاچ TP1 قبل از ورود\n"
                f"• Asia: <code>{fmt_price(asia_h)}</code> / <code>{fmt_price(asia_l)}</code>\n"
                f"• PDH/L: <code>{fmt_price(pdh)}</code> / <code>{fmt_price(pdl)}</code>\n"
                f"• 4H Sup: {sup_str}\n"
                f"• 4H Dem: {dem_str}"
            )
    elif watch_long:
        status = "👀 LONG"
        if ALERT_WARN:
            alert = (
                f"👀 <b>{asset['name']}</b> [{mode_tag}] (کمین‌گاه)\n"
                f"🟢 <b>Watch Long</b> 🔼\n"
                f"📍 Price: <code>{fmt_price(price_now)}</code>\n"
                f"📊 4H{b4} 1H{b1} | {loc_label}\n"
                f"• Asia: {fmt_price(asia_h)} / {fmt_price(asia_l)}\n"
                f"• PDH/L: {fmt_price(pdh)} / {fmt_price(pdl)}"
            )
    elif watch_short:
        status = "👀 SHORT"
        if ALERT_WARN:
            alert = (
                f"👀 <b>{asset['name']}</b> [{mode_tag}] (کمین‌گاه)\n"
                f"🔴 <b>Watch Short</b> 🔽\n"
                f"📍 Price: <code>{fmt_price(price_now)}</code>\n"
                f"📊 4H{b4} 1H{b1} | {loc_label}\n"
                f"• Asia: {fmt_price(asia_h)} / {fmt_price(asia_l)}\n"
                f"• PDH/L: {fmt_price(pdh)} / {fmt_price(pdl)}"
            )

    info = {
        "price": fmt_price(price_now),
        "b4": b4,
        "b1": b1,
        "mode": mode_tag,
        "asia": f"{fmt_price(asia_h)} / {fmt_price(asia_l)}",
        "pd": f"{fmt_price(pdh)} / {fmt_price(pdl)}",
        "sup": sup_str,
        "dem": dem_str,
        "loc": loc_label,
        "loc_short": loc_short,
        "atr": fmt_price(float(atr[i])),
        "session_ok": session_ok,
    }
    return {"name": asset["name"], "type": asset["type"], "bias": bias_txt, "status": status, "alert": alert, "info": info}


def irst_now_str() -> str:
    now_ir = datetime.now(timezone.utc) + timedelta(hours=3, minutes=30)
    return now_ir.strftime("%H:%M IRST")


def _fmt_row(r: dict) -> str:
    inf = r.get("info")
    if not inf:
        return f"• <b>{r['name']}</b>  |  {r['bias']}  •  {r['status']}"
    return (
        f"• <b>{r['name']}</b> [{inf['mode']}]  |  <code>{inf['price']}</code>\n"
        f"  4H{inf['b4']} 1H{inf['b1']} • {inf['loc_short']} • {r['status']}"
    )


def format_all_report(results: list) -> str:
    fx_rows = [_fmt_row(r) for r in results if r.get("type") == "fx"]
    cr_rows = [_fmt_row(r) for r in results if r.get("type") == "crypto"]

    return (
        f"📡 <b>SNIPER RADAR (7 Assets | 5M Auto)</b>  |  {irst_now_str()}\n"
        f"━━━━━━━━━━━━━━━\n"
        f"🏛 <b>FOREX &amp; GOLD</b>\n\n"
        + "\n\n".join(fx_rows)
        + "\n\n━━━━━━━━━━━━━━━\n"
        f"🪙 <b>CRYPTO</b>\n\n"
        + "\n\n".join(cr_rows)
        + "\n\n━━━━━━━━━━━━━━━\n"
        f"💡 برای جزئیات و سطوح دقیق هر ارز، دکمه‌شو پایین بزن 👇"
    )


def format_single_report(r: dict) -> str:
    inf = r.get("info")
    if not inf:
        return f"⚠️ دیتای <b>{r['name']}</b> الان در دسترس نیست ({r['status']})."
    msg = (
        f"🔎 <b>{r['name']}</b> [{inf['mode']}]  |  {irst_now_str()}\n"
        f"━━━━━━━━━━━━━━━\n"
        f"💵 Price: <code>{inf['price']}</code>\n"
        f"📊 Bias: 4H{inf['b4']}  1H{inf['b1']}\n"
        f"🚦 Status: <b>{r['status']}</b>\n"
        f"📍 Range: {inf['loc']}\n"
        f"📏 5M ATR: <code>{inf['atr']}</code>\n\n"
        f"🧭 <b>KEY LEVELS:</b>\n"
        f"• Asia H/L: <code>{inf['asia']}</code>\n"
        f"• PDH / PDL: <code>{inf['pd']}</code>\n"
        f"• 4H Sup: {inf['sup']}\n"
        f"• 4H Dem: {inf['dem']}"
    )
    if r["alert"]:
        msg += f"\n\n━━━━━━━━━━━━━━━\n{r['alert']}\n\n⚠️ خبر قرمز و دیوار 🧱 رو روی V4.2 چک کن!"
    return msg


def main():
    if RADAR_CMD:
        parts = RADAR_CMD.split(":", 1)
        cmd_up = parts[0].strip().upper()
        wait_msg_id = parts[1].strip() if len(parts) > 1 else ""
        try:
            if cmd_up == "ALL":
                results = []
                for asset in ASSETS:
                    try:
                        results.append(analyze_asset(asset, report_only=True))
                    except Exception:
                        results.append({"name": asset["name"], "type": asset["type"], "bias": "—", "status": "⚠️ ERR", "alert": "", "info": None})
                send_telegram(format_all_report(results))
                return

            target = next((a for a in ASSETS if a["name"].upper() == cmd_up), None)
            if target:
                try:
                    res = analyze_asset(target, report_only=True)
                    send_telegram(format_single_report(res))
                except Exception:
                    send_telegram(f"⚠️ خطا در دریافت دیتای <b>{target['name']}</b>")
            else:
                send_telegram("❓ ارز درخواستی تو لیست ۷ تایی رادار نیست.")
        finally:
            delete_telegram(wait_msg_id)
        return

    now_utc = datetime.now(timezone.utc)
    if not FORCE_REPORT:
        if BLOCK_FRIDAY and now_utc.weekday() == 4:
            print("🚫 Friday Lock active — skipping scheduled scan.")
            return
        if BLOCK_WEEKEND and now_utc.weekday() >= 5:
            print("🚫 Weekend Lock active — skipping scheduled scan.")
            return

    results, alerts = [], []
    for asset in ASSETS:
        try:
            res = analyze_asset(asset, report_only=False)
        except Exception:
            res = {"name": asset["name"], "type": asset["type"], "bias": "—", "status": "⚠️ ERR", "alert": "", "info": None}
        results.append(res)
        if res["alert"]:
            alerts.append(res["alert"])

    if alerts:
        msg = "\n\n━━━━━━━━━━━━━━━\n\n".join(alerts)
        msg += "\n\n⚠️ خبر قرمز و دیوار 🧱 رو روی V4.2 چک کن!"
        send_telegram(msg)
    if FORCE_REPORT:
        send_telegram(format_all_report(results))


if __name__ == "__main__":
    main()
