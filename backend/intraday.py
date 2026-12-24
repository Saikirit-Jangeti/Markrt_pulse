# intraday.py — AI-powered intraday engine with Gemini analysis

import os, json, re, asyncio, time, warnings
import numpy as np
import pandas as pd
import requests
import pytz
from fastapi import APIRouter, HTTPException, Depends
from datetime import datetime
from auth import get_current_user
from market_data import is_nse_market_open as _is_market_open

warnings.filterwarnings("ignore")

router      = APIRouter()
IST         = pytz.timezone("Asia/Kolkata")
GROQ_KEY    = os.getenv("GROQ_API_KEY", "")

# ── Persistent session (avoids rate limits) ───────────────────
session = requests.Session()
session.headers.update({
    "User-Agent":  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept":      "application/json",
    "Referer":     "https://finance.yahoo.com/",
})

# ── Symbol map ────────────────────────────────────────────────
SYMBOL_MAP = {
    "NIFTY":      "^NSEI",
    "NIFTY50":    "^NSEI",
    "BANKNIFTY":  "^NSEBANK",
    "SENSEX":     "^BSESN",
    "NIFTYIT":    "^CNXIT",
    "HDFC":       "HDFCBANK.NS",
    "TATA":       "TATAMOTORS.NS",
}

def _nse(symbol: str) -> str:
    s = symbol.upper().strip()
    if s in SYMBOL_MAP:
        return SYMBOL_MAP[s]
    if s.startswith("^"):
        return s
    return s.replace(".NS", "") + ".NS"

# ── Fetch OHLCV via direct Yahoo v8 API ──────────────────────
def _fetch_ohlcv(ticker: str, interval: str = "5m") -> pd.DataFrame:
    range_map = {"1m": "1d", "2m": "1d", "5m": "5d",
                 "15m": "5d", "30m": "5d", "60m": "30d"}
    rng = range_map.get(interval, "5d")

    # Try direct API first
    url = (f"https://query2.finance.yahoo.com/v8/finance/chart/{ticker}"
           f"?interval={interval}&range={rng}")
    for attempt in range(3):
        try:
            r    = session.get(url, timeout=15)
            if r.status_code != 200 or not r.text.strip():
                time.sleep(1.5)
                continue
            data = r.json()
            res  = data.get("chart", {}).get("result", [])
            if not res:
                break
            ts = res[0].get("timestamp", [])
            q  = res[0]["indicators"]["quote"][0]
            if len(ts) < 5:
                break
            rows = []
            for i, t in enumerate(ts):
                c = q.get("close", [])[i] if i < len(q.get("close", [])) else None
                if c is None:
                    continue
                rows.append({
                    "Date":   datetime.utcfromtimestamp(t),
                    "Open":   float(q.get("open",   [])[i] or c),
                    "High":   float(q.get("high",   [])[i] or c),
                    "Low":    float(q.get("low",    [])[i] or c),
                    "Close":  float(c),
                    "Volume": float(q.get("volume", [])[i] or 0),
                })
            if len(rows) < 5:
                break
            df = pd.DataFrame(rows).set_index("Date")
            df.index = pd.to_datetime(df.index)
            return df.dropna()
        except Exception as e:
            print(f"[Intraday] Attempt {attempt+1} failed: {e}")
            time.sleep(1.5)

    # Fallback: yfinance
    try:
        import yfinance as yf
        t   = yf.Ticker(ticker, session=session)
        df  = t.history(period="5d", interval=interval, auto_adjust=True)
        if df is not None and not df.empty and len(df) >= 5:
            df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
            if hasattr(df.index, "tz") and df.index.tz is not None:
                df.index = df.index.tz_convert(None)
            return df.dropna()
    except Exception as e:
        print(f"[Intraday] yfinance fallback failed: {e}")

    return None

# ── Indicators ────────────────────────────────────────────────
def _ema(s: pd.Series, p: int) -> pd.Series:
    return s.ewm(span=p, adjust=False).mean()

def _rsi(close: pd.Series, p=14) -> pd.Series:
    d    = close.diff()
    gain = d.clip(lower=0).rolling(p).mean()
    loss = (-d.clip(upper=0)).rolling(p).mean()
    return 100 - (100 / (1 + gain / loss.replace(0, np.nan)))

def _vwap(df: pd.DataFrame) -> pd.Series:
    tp    = (df["High"] + df["Low"] + df["Close"]) / 3
    dates = df.index.date
    return (tp * df["Volume"]).groupby(dates).cumsum() / df["Volume"].groupby(dates).cumsum()

def _macd(close: pd.Series):
    m = _ema(close, 12) - _ema(close, 26)
    s = _ema(m, 9)
    return m, s, m - s

def _supertrend(df: pd.DataFrame, p=10, mult=3.0):
    hl2 = (df["High"] + df["Low"]) / 2
    tr  = pd.concat([df["High"]-df["Low"],
                     (df["High"]-df["Close"].shift()).abs(),
                     (df["Low"] -df["Close"].shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(p).mean()
    up  = hl2 + mult * atr
    dn  = hl2 - mult * atr
    st_dir = pd.Series(0, index=df.index)
    for i in range(1, len(df)):
        if   df["Close"].iloc[i] > up.iloc[i-1]: st_dir.iloc[i] =  1
        elif df["Close"].iloc[i] < dn.iloc[i-1]: st_dir.iloc[i] = -1
        else:                                     st_dir.iloc[i] = st_dir.iloc[i-1]
    return st_dir

# ── Gemini AI signal analysis ─────────────────────────────────
GEMINI_PROMPT = """You are an advanced stock market intraday trading assistant specialized in Indian markets (NSE).
Analyze the given stock data and provide a high-confidence trading decision.

Input Data:
{data}

Your Task:
1. Identify current market trend (Bullish / Bearish / Sideways)
2. Detect momentum using RSI and MACD
3. Check price position relative to VWAP
4. Identify breakout or breakdown conditions
5. Analyze volume confirmation
6. Detect candlestick strength

Strict Rules:
- Avoid false signals in sideways markets
- Prefer breakout + volume confirmation trades
- Avoid overbought BUY (RSI > 70) unless strong breakout
- Avoid oversold SELL (RSI < 30) unless breakdown
- Keep response actionable and trader-focused

Respond ONLY in this exact JSON format (no markdown):
{{
  "signal": "BUY or SELL or HOLD",
  "confidence": number between 0-100,
  "entry": number,
  "target": number,
  "stop_loss": number,
  "risk_reward": number,
  "trend": "Bullish or Bearish or Sideways",
  "reason": ["reason 1", "reason 2", "reason 3"]
}}"""

def _gemini_analyze(indicator_data: dict) -> dict | None:
    """Uses Groq (Llama 3.1) — free and fast"""
    if not GROQ_KEY:
        return None
    import requests as req
    prompt = GEMINI_PROMPT.format(data=json.dumps(indicator_data, indent=2))
    try:
        r = req.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {GROQ_KEY}", "Content-Type": "application/json"},
            json={
                "model": "llama-3.1-8b-instant",
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 1000,
                "temperature": 0.1,
            },
            timeout=30,
        )
        if r.status_code != 200:
            print(f"[Groq] error {r.status_code}: {r.text[:200]}")
            return None
        raw = r.json()["choices"][0]["message"]["content"].strip()
        raw = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
        s   = raw.find("{"); e = raw.rfind("}") + 1
        return json.loads(raw[s:e]) if s != -1 else None
    except Exception as e:
        print(f"[Groq] error: {e}")
        return None

# ── Core analysis ─────────────────────────────────────────────
def _analyze(symbol: str, interval: str = "5m", use_ai: bool = True) -> dict:
    ticker = _nse(symbol)
    df     = _fetch_ohlcv(ticker, interval)
    if df is None or len(df) < 10:
        raise ValueError(f"Not enough intraday data for {symbol}. Market may be closed.")

    close  = df["Close"]
    high   = df["High"]
    low    = df["Low"]
    volume = df["Volume"]

    # ── Compute all indicators ────────────────────────────────
    ema9   = _ema(close, 9)
    ema21  = _ema(close, 21)
    ema50  = _ema(close, 50)
    rsi    = _rsi(close)
    vwap   = _vwap(df)
    macd_l, macd_s, macd_h = _macd(close)
    sma20  = close.rolling(20).mean()
    std20  = close.rolling(20).std()
    bb_u   = sma20 + 2 * std20
    bb_l   = sma20 - 2 * std20
    tr     = pd.concat([high-low, (high-close.shift()).abs(), (low-close.shift()).abs()], axis=1).max(axis=1)
    atr    = tr.rolling(14).mean()
    st_dir = _supertrend(df)
    avg_vol = volume.rolling(20).mean()

    # ── Latest values ─────────────────────────────────────────
    p      = float(close.iloc[-1])
    p_e9   = float(ema9.iloc[-1]);   p_e9p  = float(ema9.iloc[-2])
    p_e21  = float(ema21.iloc[-1]);  p_e21p = float(ema21.iloc[-2])
    p_rsi  = float(rsi.iloc[-1])
    p_vwap = float(vwap.iloc[-1])
    p_mh   = float(macd_h.iloc[-1]); p_mhp  = float(macd_h.iloc[-2])
    p_bbu  = float(bb_u.iloc[-1]);   p_bbl  = float(bb_l.iloc[-1])
    p_atr  = float(atr.iloc[-1])
    p_st   = int(st_dir.iloc[-1])
    p_vol  = float(volume.iloc[-1]); p_avgv = float(avg_vol.iloc[-1])
    vol_surge = p_vol > p_avgv * 1.5 if p_avgv > 0 else False

    day_high = float(high.max())
    day_low  = float(low.min())
    open_p   = float(df["Open"].iloc[0])

    # ── Classic scoring (fallback if no AI) ───────────────────
    buy_s = sell_s = 0
    reasons_classic = []

    if p_e9p <= p_e21p and p_e9 > p_e21:
        buy_s += 3; reasons_classic.append("🟢 EMA 9 crossed above EMA 21 — bullish crossover")
    elif p_e9p >= p_e21p and p_e9 < p_e21:
        sell_s += 3; reasons_classic.append("🔴 EMA 9 crossed below EMA 21 — bearish crossover")
    elif p_e9 > p_e21:
        buy_s += 1; reasons_classic.append("🟢 EMA 9 above EMA 21 — uptrend alignment")
    else:
        sell_s += 1; reasons_classic.append("🔴 EMA 9 below EMA 21 — downtrend alignment")

    if p > p_vwap:
        buy_s += 2; reasons_classic.append(f"🟢 Price ₹{p:.2f} above VWAP ₹{p_vwap:.2f}")
    else:
        sell_s += 2; reasons_classic.append(f"🔴 Price ₹{p:.2f} below VWAP ₹{p_vwap:.2f}")

    if p_rsi < 30:
        buy_s += 3; reasons_classic.append(f"🟢 RSI oversold at {p_rsi:.1f}")
    elif p_rsi > 70:
        sell_s += 3; reasons_classic.append(f"🔴 RSI overbought at {p_rsi:.1f}")

    if p_mhp < 0 and p_mh > 0:
        buy_s += 2; reasons_classic.append("🟢 MACD histogram turned positive")
    elif p_mhp > 0 and p_mh < 0:
        sell_s += 2; reasons_classic.append("🔴 MACD histogram turned negative")
    elif p_mh > 0:
        buy_s += 1
    else:
        sell_s += 1

    if p_st == 1:
        buy_s += 2; reasons_classic.append("🟢 Supertrend bullish")
    elif p_st == -1:
        sell_s += 2; reasons_classic.append("🔴 Supertrend bearish")

    if p <= p_bbl:
        buy_s += 2; reasons_classic.append(f"🟢 Price at lower Bollinger Band ₹{p_bbl:.2f}")
    elif p >= p_bbu:
        sell_s += 2; reasons_classic.append(f"🔴 Price at upper Bollinger Band ₹{p_bbu:.2f}")

    if vol_surge:
        reasons_classic.append(f"⚡ Volume surge {p_vol/p_avgv:.1f}x average — confirms move")
        if buy_s > sell_s: buy_s += 1
        else:               sell_s += 1

    total   = buy_s + sell_s or 1
    c_signal = "BUY" if buy_s > sell_s else ("SELL" if sell_s > buy_s else "NEUTRAL")
    c_conf   = int(min(95, (max(buy_s, sell_s) / total) * 100))

    # ATR targets
    entry = round(p, 2)
    if c_signal == "BUY":
        sl  = round(max(p_vwap - p_atr * 0.5, entry - p_atr * 1.5), 2)
        t1  = round(entry + p_atr * 2, 2)
        t2  = round(entry + p_atr * 3.5, 2)
    elif c_signal == "SELL":
        sl  = round(min(p_vwap + p_atr * 0.5, entry + p_atr * 1.5), 2)
        t1  = round(entry - p_atr * 2, 2)
        t2  = round(entry - p_atr * 3.5, 2)
    else:
        sl = t1 = t2 = entry

    risk   = abs(entry - sl)
    reward = abs(t1 - entry)
    rr     = round(reward / risk, 2) if risk > 0 else 0

    # ── Build indicator snapshot for Gemini ──────────────────
    indicator_snapshot = {
        "symbol":         symbol.upper(),
        "interval":       interval,
        "current_price":  round(p, 2),
        "open":           round(open_p, 2),
        "day_high":       round(day_high, 2),
        "day_low":        round(day_low, 2),
        "vwap":           round(p_vwap, 2),
        "ema9":           round(p_e9, 2),
        "ema21":          round(p_e21, 2),
        "ema50":          round(float(ema50.iloc[-1]), 2),
        "rsi":            round(p_rsi, 2),
        "macd_histogram": round(p_mh, 4),
        "supertrend":     "Bullish" if p_st == 1 else ("Bearish" if p_st == -1 else "Neutral"),
        "bb_upper":       round(p_bbu, 2),
        "bb_lower":       round(p_bbl, 2),
        "atr":            round(p_atr, 2),
        "volume":         int(p_vol),
        "avg_volume":     int(p_avgv),
        "volume_surge":   vol_surge,
        "classic_signal": c_signal,
        "classic_conf":   c_conf,
        "entry":          entry,
        "classic_target": t1,
        "classic_sl":     sl,
    }

    # ── Try Gemini AI analysis ────────────────────────────────
    ai_result = None
    if use_ai and GROQ_KEY:
        try:
            ai_result = _gemini_analyze(indicator_snapshot)
        except Exception as e:
            print(f"[Gemini] skipped: {e}")

    # ── Merge AI result with classic ─────────────────────────
    if ai_result and "signal" in ai_result:
        signal     = ai_result.get("signal", c_signal)
        confidence = int(ai_result.get("confidence", c_conf))
        ai_entry   = float(ai_result.get("entry",     entry))
        ai_target  = float(ai_result.get("target",    t1))
        ai_sl      = float(ai_result.get("stop_loss", sl))
        ai_rr      = float(ai_result.get("risk_reward", rr))
        trend      = ai_result.get("trend", "Sideways")
        reasons    = ai_result.get("reason", reasons_classic[:3])
        source     = "Gemini AI + Indicators"
        # Format reasons nicely
        reasons = [f"🤖 {r}" if not r.startswith(("🟢","🔴","⚡","🤖")) else r for r in reasons]
    else:
        signal     = c_signal
        confidence = c_conf
        ai_entry   = entry
        ai_target  = t1
        ai_sl      = sl
        ai_rr      = rr
        trend      = ("Bullish" if buy_s > sell_s else ("Bearish" if sell_s > buy_s else "Sideways"))
        reasons    = reasons_classic[:5]
        source     = "Technical Indicators"

    return {
        "symbol":        symbol.upper(),
        "ticker":        ticker,
        "interval":      interval,
        "signal":        signal,
        "confidence":    confidence,
        "trend":         trend,
        "source":        source,
        "current_price": round(p, 2),
        "entry":         round(ai_entry, 2),
        "stop_loss":     round(ai_sl, 2),
        "target1":       round(ai_target, 2),
        "target2":       round(t2, 2),
        "risk_reward":   ai_rr,
        "indicators": {
            "rsi":        round(p_rsi, 2),
            "vwap":       round(p_vwap, 2),
            "ema9":       round(p_e9, 2),
            "ema21":      round(p_e21, 2),
            "macd_hist":  round(p_mh, 4),
            "supertrend": p_st,
            "bb_upper":   round(p_bbu, 2),
            "bb_lower":   round(p_bbl, 2),
            "vol_surge":  vol_surge,
            "avg_volume": int(p_avgv),
            "cur_volume": int(p_vol),
            "atr":        round(p_atr, 2),
        },
        "day_stats": {
            "open":       round(open_p, 2),
            "high":       round(day_high, 2),
            "low":        round(day_low, 2),
            "change":     round(p - open_p, 2),
            "change_pct": round((p - open_p) / open_p * 100, 2) if open_p > 0 else 0,
        },
        "reasons":      reasons,
        "market_open":  _is_market_open(),
        "timestamp":    datetime.now(IST).isoformat(),
    }

# ── API routes ────────────────────────────────────────────────
@router.get("/intraday/{symbol}")
async def get_intraday(symbol: str, interval: str = "5m", ai: bool = True, current_user: dict = Depends(get_current_user)):
    if interval not in ["1m","2m","5m","15m","30m","60m"]:
        raise HTTPException(400, "interval must be: 1m, 2m, 5m, 15m, 30m, 60m")
    try:
        loop   = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, _analyze, symbol, interval, ai)
        return result
    except ValueError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))


@router.post("/intraday/batch")
async def batch_intraday(payload: dict, current_user: dict = Depends(get_current_user)):
    symbols  = payload.get("symbols", [])[:10]
    interval = payload.get("interval", "5m")
    ai       = payload.get("ai", False)   # AI off for batch (speed)
    loop     = asyncio.get_event_loop()
    results  = await asyncio.gather(
        *[loop.run_in_executor(None, _analyze, s, interval, ai) for s in symbols],
        return_exceptions=True
    )
    return {"signals": [
        {"symbol": s.upper(), "error": str(r)} if isinstance(r, Exception) else r
        for s, r in zip(symbols, results)
    ]}


@router.get("/intraday/{symbol}/options")
async def get_options(symbol: str, current_user: dict = Depends(get_current_user)):
    try:
        loop   = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, _analyze, symbol, "15m", True)
        direction = result["signal"]
        spot      = result["current_price"]
        interval  = 100 if any(x in symbol.upper() for x in ["NIFTY","SENSEX"]) else 50
        atm       = round(spot / interval) * interval
        ce_strike = atm if direction == "BUY"  else atm + interval
        pe_strike = atm if direction == "SELL" else atm - interval
        premium   = round(spot * 0.008, 0)
        return {
            "symbol":      symbol.upper(),
            "spot":        round(spot, 2),
            "direction":   direction,
            "confidence":  result["confidence"],
            "action":      f"BUY CE" if direction == "BUY" else ("BUY PE" if direction == "SELL" else "WAIT"),
            "ce_strike":   ce_strike,
            "pe_strike":   pe_strike,
            "atm":         atm,
            "premium_est": premium,
            "target_prem": round(premium * 1.5, 0),
            "sl_prem":     round(premium * 0.4, 0),
            "reasons":     result["reasons"][:3],
            "timestamp":   datetime.now(IST).isoformat(),
        }
    except ValueError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))