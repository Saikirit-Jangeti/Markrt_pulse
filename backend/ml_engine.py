# ml_engine.py — Fixed: feature names match train_models.py exactly

import os, json, asyncio, warnings
import numpy as np
import pandas as pd
import requests
from fastapi import APIRouter, HTTPException, Depends, Query
from datetime import datetime, timedelta
import pytz
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss, brier_score_loss

from database import get_db
from auth import get_current_user
from market_data import fetch_candles, fetch_live_quote_with_depth
from indicators import analyze_multi_timeframe, compute_all_indicators
from patterns import analyze_patterns_on_df
from regime import classify_market_regime
from risk_manager import estimate_transaction_costs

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


def load_ensemble_config() -> dict:
    path = os.path.join(MODELS_DIR, "ensemble_config.json")
    if os.path.exists(path):
        try:
            with open(path) as f:
                return json.load(f)
        except Exception:
            pass
    return {
        "w_xgb": 0.5,
        "w_lstm": 0.5,
        "calibrated": False,
        "calib_a": 1.0,
        "calib_b": 0.0,
        "source": "default_uncalibrated",
    }


def calibrate_probability(raw_prob: float, calib_a: float = 1.0, calib_b: float = 0.0) -> float:
    p = float(np.clip(raw_prob, 1e-6, 1.0 - 1e-6))
    logit = np.log(p / (1.0 - p))
    z = float(calib_a) * logit + float(calib_b)
    return float(1.0 / (1.0 + np.exp(-np.clip(z, -20.0, 20.0))))


def optimize_ensemble_and_fit_calibration(
    xgb_val_probs: np.ndarray,
    lstm_val_probs: np.ndarray,
    y_val: np.ndarray,
    xgb_test_probs: np.ndarray = None,
    lstm_test_probs: np.ndarray = None,
    y_test: np.ndarray = None,
) -> dict:
    """
    Finds optimal out-of-sample weights on chronological validation data minimizing log-loss,
    then fits Platt logistic calibration on validation probabilities.
    """
    best_w = 0.5
    best_loss = float("inf")
    for w in np.linspace(0.0, 1.0, 21):
        blend = np.clip(w * xgb_val_probs + (1.0 - w) * lstm_val_probs, 1e-6, 1.0 - 1e-6)
        ll = float(log_loss(y_val, blend, labels=[0, 1]))
        if ll < best_loss:
            best_loss = ll
            best_w = float(round(w, 2))

    val_blend = np.clip(best_w * xgb_val_probs + (1.0 - best_w) * lstm_val_probs, 1e-6, 1.0 - 1e-6)
    val_logits = np.log(val_blend / (1.0 - val_blend)).reshape(-1, 1)

    calib_a, calib_b = 1.0, 0.0
    if len(np.unique(y_val)) == 2:
        lr = LogisticRegression(C=1.0, max_iter=500)
        lr.fit(val_logits, y_val)
        calib_a = float(round(float(lr.coef_[0][0]), 6))
        calib_b = float(round(float(lr.intercept_[0]), 6))

    out = {
        "w_xgb": best_w,
        "w_lstm": round(1.0 - best_w, 2),
        "calibrated": True,
        "calib_a": calib_a,
        "calib_b": calib_b,
        "val_log_loss": round(best_loss, 4),
        "calibrated_on": datetime.utcnow().isoformat(),
    }
    if xgb_test_probs is not None and lstm_test_probs is not None and y_test is not None and len(y_test) > 0:
        te_blend = np.clip(best_w * xgb_test_probs + (1.0 - best_w) * lstm_test_probs, 1e-6, 1.0 - 1e-6)
        te_cal = np.array([calibrate_probability(p, calib_a, calib_b) for p in te_blend])
        out["oos_brier"] = round(float(brier_score_loss(y_test, te_cal)), 4)
        out["oos_accuracy"] = round(float(np.mean((te_cal >= 0.5) == y_test)) * 100.0, 2)
    return out


# ── Ensemble Decision Synthesizer (5-State Output) ───────────
def synthesize_ai_decision(
    symbol: str,
    model_prob_up: float,
    ind: dict,
    pattern_summary: dict,
    mtf_summary: dict,
    regime_summary: dict,
    quote: dict = None,
    exposure_blocked: bool = False,
    calibrated: bool = False,
) -> dict:
    """
    Combines model probabilities, pattern confirmation, higher-timeframe trend,
    volume, regime, spread/liquidity, transaction costs, R:R, and portfolio exposure
    into: STRONG BUY CANDIDATE | BUY CANDIDATE | SELL CANDIDATE | HOLD | NO TRADE.
    Never grants AI permission to bypass the independent risk engine.
    """
    price = float((quote or {}).get("last_price") or ind.get("price") or 0)
    vol = int((quote or {}).get("volume") or ind.get("volume") or 0)
    spread = (quote or {}).get("bid_ask_spread_pct")
    atr_val = max(float(ind.get("atr") or price * 0.01), price * 0.004)
    vol_ratio = float(ind.get("volume_ratio") or 1.0)
    htf = mtf_summary.get("higher_timeframe_trend", "NEUTRAL")
    conflicts = mtf_summary.get("conflicts", [])

    no_trade_reasons = []
    if exposure_blocked:
        no_trade_reasons.append("Portfolio exposure or risk cap reached")
    if spread is not None and spread > 0.5:
        no_trade_reasons.append(f"Bid-ask spread too wide ({spread}% > 0.5%)")
    if vol < 5000:
        no_trade_reasons.append(f"Insufficient liquidity (volume {vol})")

    confirmed_pats = [
        p for p in (pattern_summary.get("chart_patterns", []) + pattern_summary.get("candlestick_patterns", []))
        if p.get("confirmation_status") == "CONFIRMED"
    ]
    bull_pats = sum(1 for p in confirmed_pats if p.get("direction") == "BULLISH")
    bear_pats = sum(1 for p in confirmed_pats if p.get("direction") == "BEARISH")

    bull_score = 0
    bear_score = 0
    if model_prob_up >= 0.62:
        bull_score += 2
    elif model_prob_up >= 0.54:
        bull_score += 1
    elif model_prob_up <= 0.38:
        bear_score += 2
    elif model_prob_up <= 0.46:
        bear_score += 1

    if htf == "BULLISH":
        bull_score += 2
    elif htf == "BEARISH":
        bear_score += 2

    if bull_pats > bear_pats:
        bull_score += 1
    elif bear_pats > bull_pats:
        bear_score += 1

    if vol_ratio >= 1.3 and ind.get("supertrend") == 1:
        bull_score += 1
    elif vol_ratio >= 1.3 and ind.get("supertrend") == -1:
        bear_score += 1

    if bull_score >= bear_score and bull_score >= 2:
        direction = "BUY"
        sl = round(price - atr_val * 1.5, 2)
        target = round(price + atr_val * 3.0, 2)
    elif bear_score > bull_score and bear_score >= 2:
        direction = "SELL"
        sl = round(price + atr_val * 1.5, 2)
        target = round(price - atr_val * 3.0, 2)
    else:
        direction = "NEUTRAL"
        sl = round(price - atr_val * 1.5, 2)
        target = round(price + atr_val * 2.0, 2)

    risk = abs(price - sl)
    reward = abs(target - price)
    rr = round(reward / risk, 2) if risk > 0 else 0.0
    costs = estimate_transaction_costs(price, max(1, int(10000 // max(price, 1.0))), product="MIS")

    if rr < 1.5 and direction != "NEUTRAL":
        no_trade_reasons.append(f"R:R 1:{rr} below 1:1.5")
    if mtf_summary.get("conflict_detected") and abs(bull_score - bear_score) < 2:
        no_trade_reasons.append("Conflicting timeframes without clear directional edge")

    if no_trade_reasons:
        decision = "NO TRADE"
    elif direction == "BUY":
        if bull_score >= 5 and mtf_summary.get("aligned") and bull_pats >= 1 and model_prob_up >= 0.60:
            decision = "STRONG BUY CANDIDATE"
        else:
            decision = "BUY CANDIDATE"
    elif direction == "SELL":
        decision = "SELL CANDIDATE"
    else:
        decision = "HOLD"

    cal_conf = round(min(88.0, 45.0 + abs(model_prob_up - 0.5) * 80.0 + abs(bull_score - bear_score) * 4.0), 1)
    if decision in ("HOLD", "NO TRADE"):
        cal_conf = round(min(cal_conf, 55.0), 1)

    return {
        "symbol": symbol.upper(),
        "decision": decision,
        "direction": direction,
        "calibrated_confidence": cal_conf,
        "is_calibrated": calibrated,
        "uncertainty_note": "Calibrated confidence estimate only — not a guaranteed probability of profit.",
        "model_prob_up": round(model_prob_up * 100.0, 2),
        "regime": regime_summary.get("primary_regime"),
        "suitable_strategies": regime_summary.get("suitable_strategies", []),
        "htf_trend": htf,
        "mtf_aligned": mtf_summary.get("aligned", False),
        "mtf_conflicts": conflicts,
        "confirmed_patterns": [p["pattern_type"] for p in confirmed_pats],
        "entry": round(price, 2),
        "stop_loss": sl,
        "target": target,
        "risk_reward": rr,
        "estimated_cost_inr": costs["total_cost"],
        "reasons": no_trade_reasons if no_trade_reasons else [
            f"Model P(UP): {model_prob_up*100:.1f}%",
            f"Regime: {regime_summary.get('primary_regime')}",
            f"HTF Trend: {htf}",
        ],
        "requires_risk_manager_approval": True,
        "predicted_at": datetime.utcnow().isoformat(),
    }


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

    # Ensemble using validated out-of-sample config when available
    ens_cfg = load_ensemble_config()
    w_xgb = float(ens_cfg.get("w_xgb", 0.5))
    w_lstm = float(ens_cfg.get("w_lstm", 0.5))
    raw_prob = (w_xgb * xgb_prob + w_lstm * lstm_prob) if lstm_prob is not None else xgb_prob
    prob = calibrate_probability(raw_prob, ens_cfg.get("calib_a", 1.0), ens_cfg.get("calib_b", 0.0)) if ens_cfg.get("calibrated") else raw_prob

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
async def ml_predict(symbol: str, current_user: dict = Depends(get_current_user)):
    try:
        loop   = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, _predict_sync, symbol)
        return result
    except ValueError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, f"Prediction error: {e}")


@router.post("/ml/predict/batch")
async def ml_predict_batch(payload: dict, current_user: dict = Depends(get_current_user)):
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
        "ensemble":       load_ensemble_config(),
        "message":        "Models ready ✅" if loaded else "Run: python train_models.py --quick",
        **meta
    }


@router.get("/ml/decision/{symbol}")
async def ml_decision(
    symbol: str,
    timeframe: str = Query("15m", pattern="^(1m|3m|5m|15m|30m|1h|1d)$"),
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    sym = symbol.upper().strip()

    try:
        ml_res = await asyncio.get_event_loop().run_in_executor(None, _predict_sync, sym)
        model_prob_up = float(ml_res["probability"]["up"]) / 100.0
    except Exception:
        model_prob_up = 0.5

    (df_main, _), (df_1h, _), (df_1d, _), quote = await asyncio.gather(
        fetch_candles(sym, timeframe=timeframe, lookback_days=10 if timeframe != "1d" else 365, user_id=user_id, persist=False),
        fetch_candles(sym, timeframe="1h", lookback_days=30, user_id=user_id, persist=False),
        fetch_candles(sym, timeframe="1d", lookback_days=180, user_id=user_id, persist=False),
        fetch_live_quote_with_depth(sym, user_id=user_id),
    )
    if df_main is None or len(df_main) < 25:
        raise HTTPException(404, f"Insufficient market data for {sym}")

    ind = compute_all_indicators(df_main)
    pats = analyze_patterns_on_df(df_main, timeframe=timeframe)
    mtf = analyze_multi_timeframe({timeframe: df_main, "1h": df_1h, "1d": df_1d})
    reg = classify_market_regime(df_main)
    ens_cfg = load_ensemble_config()

    decision = synthesize_ai_decision(
        symbol=sym,
        model_prob_up=model_prob_up,
        ind=ind,
        pattern_summary=pats,
        mtf_summary=mtf,
        regime_summary=reg,
        quote=quote,
        calibrated=bool(ens_cfg.get("calibrated", False)),
    )

    try:
        db = get_db()
        await db.model_predictions.insert_one({
            **decision,
            "user_id": user_id,
            "timeframe": timeframe,
            "model_version": ens_cfg.get("calibrated_on", "baseline"),
            "predicted_at": datetime.utcnow(),
        })
    except Exception:
        pass

    return decision