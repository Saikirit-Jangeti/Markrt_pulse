# ml_engine.py — Fixed: feature names match train_models.py exactly

import os, json, asyncio, warnings
import numpy as np
import pandas as pd
import requests
from fastapi import APIRouter, HTTPException
from datetime import datetime, timedelta
import pytz

warnings.filterwarnings("ignore")

router     = APIRouter()
IST        = pytz.timezone("Asia/Kolkata")
MODELS_DIR = os.path.join(os.path.dirname(__file__), "models")
SEQ_LEN    = 30

_xgb_model    = None
_lstm_model   = None
_scaler       = None
_feature_cols = None
_models_loaded = False

# ── Correct NSE symbol lookup ─────────────────────────────────
# Maps common short names / wrong names to real NSE symbols
SYMBOL_MAP = {
    "TATA":        "TATAMOTORS",
    "TATAMOTOR":   "TATAMOTORS",
    "TATASTL":     "TATASTEEL",
    "TATACONS":    "TATACONSUM",
    "NIFTY":       "NIFTY50",
    "NIFTY50":     "^NSEI",
    "BANKNIFTY":   "^NSEBANK",
    "SENSEX":      "^BSESN",
    "BATA":        "BATAINDIA",
    "INFOEDGE":    "NAUKRI",
    "ESCORT":      "ESCORTS",
    "M&M":         "M&M",
    "BAJAJ-AUTO":  "BAJAJ-AUTO",
}

def _resolve(symbol: str) -> str:
    s = symbol.upper().strip()
    if s in SYMBOL_MAP:
        s = SYMBOL_MAP[s]
    return s


# ── Load models ───────────────────────────────────────────────
def _load_models():
    global _xgb_model, _lstm_model, _scaler, _feature_cols, _models_loaded
    if _models_loaded:
        return True
    try:
        import joblib
        xgb_path = os.path.join(MODELS_DIR, "xgb_model.pkl")
        if not os.path.exists(xgb_path):
            return False
        _xgb_model = joblib.load(xgb_path)
        _scaler    = joblib.load(os.path.join(MODELS_DIR, "scaler.pkl"))
        with open(os.path.join(MODELS_DIR, "feature_names.json")) as f:
            _feature_cols = json.load(f)
        for p in [os.path.join(MODELS_DIR, "lstm_model.keras"),
                  os.path.join(MODELS_DIR, "lstm_model.h5")]:
            if os.path.exists(p):
                try:
                    import tensorflow as tf
                    _lstm_model = tf.keras.models.load_model(p)
                except:
                    pass
                break
        _models_loaded = True
        print(f"[ML] Models loaded — {len(_feature_cols)} features: {_feature_cols}")
        return True
    except Exception as e:
        print("Model load error:", e)
        return False


# ── Download stock data ───────────────────────────────────────
def _download_stock(symbol: str):
    s = _resolve(symbol)
    if s.startswith("^"):
        tick = s
    else:
        tick = s.replace(".NS", "") + ".NS"

    end_ts   = int(datetime.now().timestamp())
    start_ts = int((datetime.now() - timedelta(days=365*3)).timestamp())
    url      = (f"https://query2.finance.yahoo.com/v8/finance/chart/{tick}"
                f"?interval=1d&period1={start_ts}&period2={end_ts}")
    headers  = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

    try:
        r    = requests.get(url, headers=headers, timeout=20)
        if r.status_code != 200:
            return None
        data = r.json()
        res  = data.get("chart", {}).get("result", [])
        if not res:
            return None
        ts = res[0]["timestamp"]
        q  = res[0]["indicators"]["quote"][0]
        rows = []
        for i in range(len(ts)):
            c = q.get("close", [])[i] if i < len(q.get("close", [])) else None
            if c is None:
                continue
            rows.append({
                "Date":   datetime.utcfromtimestamp(ts[i]),
                "Open":   float(q.get("open",   [])[i] or c),
                "High":   float(q.get("high",   [])[i] or c),
                "Low":    float(q.get("low",    [])[i] or c),
                "Close":  float(c),
                "Volume": float(q.get("volume", [])[i] or 0),
            })
        if len(rows) < 120:
            return None
        df = pd.DataFrame(rows).set_index("Date")
        df.index = pd.to_datetime(df.index)
        if hasattr(df.index, "tz") and df.index.tz is not None:
            df.index = df.index.tz_convert(None)
        return df.dropna()
    except Exception as e:
        print(f"Download error {tick}: {e}")
        return None


# ── Feature engineering — matches train_models.py EXACTLY ────
def _compute_features(df: pd.DataFrame) -> pd.DataFrame:
    df    = df.copy()
    close  = df["Close"].astype(float)
    high   = df["High"].astype(float)
    low    = df["Low"].astype(float)
    volume = df["Volume"].astype(float)
    open_  = df["Open"].astype(float)

    # Returns — same names as train_models.py
    df["return_1d"]  = close.pct_change(1)
    df["return_5d"]  = close.pct_change(5)
    df["return_10d"] = close.pct_change(10)
    df["return_20d"] = close.pct_change(20)

    # MA ratios — same names as train_models.py
    df["price_ma5_ratio"]   = close / close.rolling(5).mean()
    df["price_ma20_ratio"]  = close / close.rolling(20).mean()
    df["price_ma50_ratio"]  = close / close.rolling(50).mean()
    df["price_ma200_ratio"] = close / close.rolling(200).mean()

    # RSI
    delta = close.diff()
    gain  = delta.clip(lower=0).rolling(14).mean()
    loss  = (-delta.clip(upper=0)).rolling(14).mean()
    df["rsi"] = 100 - (100 / (1 + gain / loss.replace(0, np.nan)))

    # MACD
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd  = ema12 - ema26
    df["macd"]      = macd
    df["macd_sig"]  = macd.ewm(span=9, adjust=False).mean()
    df["macd_hist"] = df["macd"] - df["macd_sig"]

    # Bollinger Bands
    sma20 = close.rolling(20).mean()
    std20 = close.rolling(20).std()
    bb_u  = sma20 + 2 * std20
    bb_l  = sma20 - 2 * std20
    df["bb_width"] = (bb_u - bb_l) / sma20
    df["bb_pos"]   = (close - bb_l) / (bb_u - bb_l).replace(0, np.nan)

    # ATR
    tr = pd.concat([
        high - low,
        (high - close.shift()).abs(),
        (low  - close.shift()).abs()
    ], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()
    df["atr_pct"] = atr / close

    # Volume
    vol_ma20 = volume.rolling(20).mean()
    df["vol_ratio"]  = volume / vol_ma20.replace(0, np.nan)
    df["vol_change"] = volume.pct_change()

    # Candlestick
    df["body"]       = (close - open_).abs() / open_.replace(0, np.nan)
    df["upper_wick"] = (high - np.maximum(close, open_)) / open_.replace(0, np.nan)
    df["lower_wick"] = (np.minimum(close, open_) - low)  / open_.replace(0, np.nan)

    # Stochastic
    lo14 = low.rolling(14).min()
    hi14 = high.rolling(14).max()
    stoch = 100 * (close - lo14) / (hi14 - lo14).replace(0, np.nan)
    df["stoch_k"] = stoch
    df["stoch_d"] = stoch.rolling(3).mean()

    df.dropna(inplace=True)
    return df


# ── Core prediction ───────────────────────────────────────────
def _predict_sync(symbol: str) -> dict:
    if not _load_models():
        raise ValueError("Models not trained. Run: python train_models.py --quick")

    resolved = _resolve(symbol)
    df = _download_stock(symbol)
    if df is None:
        # Give helpful error with correct symbol
        hint = f"Try full NSE symbol e.g. TATAMOTORS, TATASTEEL, TATACONSUM instead of '{symbol}'"
        raise ValueError(f"No data for '{symbol}'. {hint}")

    df = _compute_features(df)
    if len(df) < SEQ_LEN + 5:
        raise ValueError(f"Not enough rows for {symbol} after feature engineering ({len(df)} rows).")

    # Get only the columns the model was trained on
    missing = [c for c in _feature_cols if c not in df.columns]
    if missing:
        print(f"[ML] Missing features: {missing} — filling with 0")
        for c in missing:
            df[c] = 0.0

    X = df[_feature_cols].values.astype(np.float64)

    # Clean inf/NaN
    X = np.where(np.isinf(X), np.nan, X)
    med = np.nanmedian(X, axis=0)
    idx = np.where(np.isnan(X))
    X[idx] = np.take(med, idx[1])
    X = np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)

    # XGBoost
    latest   = _scaler.transform(X[-1].reshape(1, -1))
    xgb_prob = float(_xgb_model.predict_proba(latest)[0][1])

    # LSTM
    lstm_prob = None
    if _lstm_model is not None and len(X) >= SEQ_LEN:
        try:
            seq       = _scaler.transform(X[-SEQ_LEN:])
            seq       = seq.reshape(1, SEQ_LEN, len(_feature_cols)).astype(np.float32)
            lstm_prob = float(_lstm_model.predict(seq, verbose=0)[0][0])
        except Exception as e:
            print(f"[ML] LSTM error: {e}")

    # Ensemble
    prob = (0.45 * xgb_prob + 0.55 * lstm_prob) if lstm_prob is not None else xgb_prob

    prob_up    = round(prob * 100, 2)
    prob_down  = round(100 - prob_up, 2)
    signal     = "BUY" if prob >= 0.6 else ("SELL" if prob <= 0.4 else "HOLD")
    confidence = int(min(95, abs(prob - 0.5) * 200))

    price = float(df["Close"].iloc[-1])
    prev  = float(df["Close"].iloc[-2])
    atr   = float(df["atr_pct"].iloc[-1]) * price

    if signal == "SELL":
        target    = round(price - atr * 2.0, 2)
        target2   = round(price - atr * 3.5, 2)
        stop_loss = round(price + atr * 1.5, 2)
    else:
        target    = round(price + atr * 2.0, 2)
        target2   = round(price + atr * 3.5, 2)
        stop_loss = round(price - atr * 1.5, 2)

    risk   = abs(price - stop_loss)
    reward = abs(target - price)
    rr     = round(reward / risk, 2) if risk > 0 else 0

    rsi_val = float(df["rsi"].iloc[-1])
    bb_pos  = float(df["bb_pos"].iloc[-1])
    vol_r   = float(df["vol_ratio"].iloc[-1])

    reasons = []
    if rsi_val < 35:   reasons.append(f"🟢 RSI oversold at {rsi_val:.1f} — reversal likely")
    elif rsi_val > 65: reasons.append(f"🔴 RSI overbought at {rsi_val:.1f} — pullback expected")
    else:              reasons.append(f"⚪ RSI neutral at {rsi_val:.1f}")
    if float(df["macd_hist"].iloc[-1]) > 0: reasons.append("🟢 MACD histogram positive — bullish momentum")
    else:                                    reasons.append("🔴 MACD histogram negative — bearish momentum")
    if float(df["price_ma50_ratio"].iloc[-1]) > 1: reasons.append("🟢 Price above MA50 — uptrend")
    else:                                           reasons.append("🔴 Price below MA50 — downtrend")
    if vol_r > 1.5: reasons.append(f"⚡ Volume surge {vol_r:.1f}x avg — move confirmed")
    if bb_pos < 0.2:   reasons.append("🟢 Near lower Bollinger Band — oversold")
    elif bb_pos > 0.8: reasons.append("🔴 Near upper Bollinger Band — overbought")

    return {
        "symbol":           resolved,
        "signal":           signal,
        "confidence":       confidence,
        "probability":      {"up": prob_up, "down": prob_down},
        "model_used":       "XGBoost + LSTM Hybrid" if lstm_prob is not None else "XGBoost",
        "xgb_prob_up":      round(xgb_prob * 100, 2),
        "lstm_prob_up":     round(lstm_prob * 100, 2) if lstm_prob is not None else None,
        "current_price":    round(price, 2),
        "price_change":     round(price - prev, 2),
        "price_change_pct": round((price - prev) / prev * 100, 2),
        "entry":            round(price, 2),
        "target":           target,
        "target2":          target2,
        "stop_loss":        stop_loss,
        "risk_reward":      rr,
        "indicators": {
            "rsi":       round(rsi_val, 2),
            "macd_hist": round(float(df["macd_hist"].iloc[-1]), 4),
            "ma50":      round(float(df["price_ma50_ratio"].iloc[-1]), 4),
            "ma200":     round(float(df["price_ma200_ratio"].iloc[-1]), 4),
            "bb_pos":    round(bb_pos, 4),
            "vol_ratio": round(vol_r, 2),
            "atr":       round(atr, 2),
        },
        "reasons":    reasons,
        "timestamp":  datetime.now(IST).isoformat(),
    }


# ── API routes ────────────────────────────────────────────────
@router.get("/ml/predict/{symbol}")
async def ml_predict(symbol: str):
    try:
        loop   = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, _predict_sync, symbol)
        return result
    except ValueError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, f"Prediction error: {e}")


@router.post("/ml/predict/batch")
async def ml_predict_batch(payload: dict):
    symbols = payload.get("symbols", [])
    if not symbols:
        raise HTTPException(400, "Provide at least one symbol")
    if len(symbols) > 10:
        raise HTTPException(400, "Max 10 symbols per batch")
    loop    = asyncio.get_event_loop()
    results = await asyncio.gather(
        *[loop.run_in_executor(None, _predict_sync, s) for s in symbols],
        return_exceptions=True
    )
    return {"predictions": [
        {"symbol": s.upper(), "error": str(r)} if isinstance(r, Exception) else r
        for s, r in zip(symbols, results)
    ]}


@router.get("/ml/status")
async def ml_status():
    loaded = _load_models()
    meta   = {}
    try:
        mp = os.path.join(MODELS_DIR, "meta.json")
        if os.path.exists(mp):
            with open(mp) as f:
                meta = json.load(f)
    except:
        pass
    return {
        "models_trained": loaded,
        "xgb_loaded":     _xgb_model is not None,
        "lstm_loaded":    _lstm_model is not None,
        "feature_count":  len(_feature_cols) if _feature_cols else 0,
        "message":        "Models ready ✅" if loaded else "Run: python train_models.py --quick",
        **meta
    }