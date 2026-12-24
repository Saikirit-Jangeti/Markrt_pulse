import asyncio
from datetime import datetime
from typing import Dict, Any, List, Optional
import numpy as np
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query

from database import get_db
from auth import get_current_user
from indicators import compute_all_indicators, analyze_multi_timeframe, atr as calc_atr, bollinger_bands
from market_data import fetch_candles
from patterns import detect_market_structure, analyze_patterns_on_df
from regime import classify_market_regime
from risk_manager import estimate_transaction_costs

router = APIRouter()


# ── Strategy Registry & Specs ────────────────────────────────────────────────

STRATEGY_SPECS: Dict[str, Dict[str, Any]] = {
    "TREND_FOLLOWING": {
        "name": "Trend Following",
        "suitable_regimes": ["TRENDING_UP", "TRENDING_DOWN"],
        "entry_conditions": "EMA 9 > EMA 20 > EMA 50 (or inverse), price aligned with VWAP, ADX >= 20, volume >= 1.1x",
        "exit_conditions": "Supertrend flip, trailing ATR stop hit, or target hit",
        "stop_method": "ATR_TRAILING",
        "min_risk_reward": 1.8,
        "max_exposure_pct": 25.0,
        "cost_bps": 10.0,
    },
    "MOMENTUM_BREAKOUT": {
        "name": "Momentum Breakout",
        "suitable_regimes": ["TRENDING_UP", "TRENDING_DOWN", "HIGH_VOLATILITY"],
        "entry_conditions": "Breakout beyond 20-bar high/low with volume >= 1.5x and MACD/RSI momentum",
        "exit_conditions": "False-breakout invalidation inside range, trailing ATR stop, or target hit",
        "stop_method": "ATR_TRAILING",
        "min_risk_reward": 2.0,
        "max_exposure_pct": 20.0,
        "cost_bps": 10.0,
    },
    "MEAN_REVERSION": {
        "name": "Mean Reversion",
        "suitable_regimes": ["SIDEWAYS", "LOW_VOLATILITY", "HIGH_VOLATILITY"],
        "entry_conditions": "Bollinger Band extreme (%B <= 0.12 or >= 0.88), RSI <= 32 or >= 68, reversal candle",
        "exit_conditions": "Return to Bollinger middle / VWAP or fixed ATR stop",
        "stop_method": "ATR_TRAILING",
        "min_risk_reward": 1.6,
        "max_exposure_pct": 15.0,
        "cost_bps": 10.0,
    },
    "PULLBACK": {
        "name": "Pullback Trading",
        "suitable_regimes": ["TRENDING_UP", "TRENDING_DOWN"],
        "entry_conditions": "Higher-timeframe trend confirmed + pullback to EMA20/VWAP/Fib 38.2%-61.8% with bounce",
        "exit_conditions": "Break of pullback swing low/high or ATR trailing stop",
        "stop_method": "SWING",
        "min_risk_reward": 2.0,
        "max_exposure_pct": 20.0,
        "cost_bps": 10.0,
    },
    "VWAP": {
        "name": "VWAP Reclaim & Rejection",
        "suitable_regimes": ["TRENDING_UP", "TRENDING_DOWN", "SIDEWAYS"],
        "entry_conditions": "Price reclaims VWAP from below (BUY) or rejects below VWAP (SELL) with EMA9 & volume",
        "exit_conditions": "Close back across VWAP, MIS EOD square-off, or ATR trailing stop",
        "stop_method": "SUPERTREND",
        "min_risk_reward": 1.6,
        "max_exposure_pct": 20.0,
        "cost_bps": 10.0,
    },
    "VOLATILITY_BREAKOUT": {
        "name": "Volatility Breakout",
        "suitable_regimes": ["LOW_VOLATILITY", "HIGH_VOLATILITY", "SIDEWAYS"],
        "entry_conditions": "Bollinger squeeze expansion + ATR expansion >= 1.25x + volume surge >= 1.5x",
        "exit_conditions": "ATR trailing stop or squeeze failure re-entry",
        "stop_method": "ATR_TRAILING",
        "min_risk_reward": 2.0,
        "max_exposure_pct": 15.0,
        "cost_bps": 12.0,
    },
    "MARKET_STRUCTURE": {
        "name": "Market Structure (BOS / CHoCH)",
        "suitable_regimes": ["TRENDING_UP", "TRENDING_DOWN"],
        "entry_conditions": "Confirmed Break of Structure (BOS) / CHoCH or Breakout & Retest aligned with trend",
        "exit_conditions": "Structure invalidation beyond opposite swing or trailing swing stop",
        "stop_method": "SWING",
        "min_risk_reward": 1.8,
        "max_exposure_pct": 20.0,
        "cost_bps": 10.0,
    },
    "SUPERTREND": {
        "name": "Supertrend Strategy",
        "suitable_regimes": ["TRENDING_UP", "TRENDING_DOWN"],
        "entry_conditions": "Supertrend direction flip or alignment with EMA 20 and ADX >= 18",
        "exit_conditions": "Supertrend reversal against position or trailing stop",
        "stop_method": "SUPERTREND",
        "min_risk_reward": 1.8,
        "max_exposure_pct": 20.0,
        "cost_bps": 10.0,
    },
    "RSI_MACD": {
        "name": "RSI / MACD Momentum",
        "suitable_regimes": ["TRENDING_UP", "TRENDING_DOWN", "SIDEWAYS"],
        "entry_conditions": "MACD histogram crossover confirmed by RSI directional momentum zone & volume",
        "exit_conditions": "MACD histogram reversal or trailing ATR stop",
        "stop_method": "ATR_TRAILING",
        "min_risk_reward": 1.7,
        "max_exposure_pct": 20.0,
        "cost_bps": 10.0,
    },
    "CHART_PATTERN": {
        "name": "Chart Pattern Trading",
        "suitable_regimes": ["TRENDING_UP", "TRENDING_DOWN"],
        "entry_conditions": "Confirmed chart pattern breakout with >= 1.25x volume and defined invalidation level",
        "exit_conditions": "Pattern invalidation level breached or target zone hit",
        "stop_method": "SWING",
        "min_risk_reward": 1.8,
        "max_exposure_pct": 20.0,
        "cost_bps": 10.0,
    },
}


def calculate_entry_zone(
    price: float,
    anchor_price: float,
    atr_val: float,
    sl: float,
    target_1: float,
    side: str = "BUY",
    max_deviation_pct: float = 1.5,
) -> Dict[str, Any]:
    """
    Advanced entry price & deviation guard: prevents chasing extended breakouts.
    """
    if price <= 0 or anchor_price <= 0:
        return {"chase_rejected": True, "reason": "Invalid price/anchor"}

    band = max(atr_val * 0.35, price * 0.002)
    entry_low = round(anchor_price - band, 2)
    entry_high = round(anchor_price + band, 2)
    deviation_pct = abs(price - anchor_price) / max(anchor_price, 1e-6) * 100.0
    chase_rejected = deviation_pct > max_deviation_pct and (
        (side == "BUY" and price > entry_high) or (side == "SELL" and price < entry_low)
    )
    risk = abs(price - sl)
    target_2 = round(price + risk * 3.0, 2) if side == "BUY" else round(price - risk * 3.0, 2)
    invalidation = f"Close {'below' if side == 'BUY' else 'above'} ₹{sl:.2f}"
    return {
        "entry_low": entry_low,
        "entry_high": entry_high,
        "deviation_pct": round(deviation_pct, 3),
        "max_deviation_pct": max_deviation_pct,
        "chase_rejected": chase_rejected,
        "target_1": round(target_1, 2),
        "target_2": target_2,
        "invalidation_condition": invalidation,
    }


def _build_result(
    strategy_id: str,
    signal: str,
    price: float,
    sl: float,
    target: float,
    confidence: int,
    reasons: List[str],
    product: str = "MIS",
) -> Dict[str, Any]:
    spec = STRATEGY_SPECS[strategy_id]
    risk = abs(price - sl)
    reward = abs(target - price)
    rr = round(reward / risk, 2) if risk > 0 else 0.0
    costs = estimate_transaction_costs(price, max(1, int(10000 // max(price, 1.0))), product=product)
    entry_zone = calculate_entry_zone(price, price, max(risk * 0.5, price * 0.005), sl, target, side=signal if signal in ("BUY", "SELL") else "BUY")

    if signal in ("BUY", "SELL") and rr < spec["min_risk_reward"]:
        return {
            "strategy_id": strategy_id,
            "name": spec["name"],
            "signal": "HOLD",
            "confidence": 0,
            "entry": round(price, 2),
            "stop_loss": round(sl, 2),
            "target": round(target, 2),
            "target_2": entry_zone["target_2"],
            "entry_zone": entry_zone,
            "risk_reward": rr,
            "stop_method": spec["stop_method"],
            "suitable_regimes": spec["suitable_regimes"],
            "max_exposure_pct": spec["max_exposure_pct"],
            "estimated_cost_inr": costs["total_cost"],
            "reasons": reasons + [f"Rejected: R:R 1:{rr} < min 1:{spec['min_risk_reward']}"],
        }

    return {
        "strategy_id": strategy_id,
        "name": spec["name"],
        "signal": signal,
        "confidence": int(confidence),
        "entry": round(price, 2),
        "stop_loss": round(sl, 2),
        "target": round(target, 2),
        "target_2": entry_zone["target_2"],
        "entry_zone": entry_zone,
        "risk_reward": rr,
        "stop_method": spec["stop_method"],
        "suitable_regimes": spec["suitable_regimes"],
        "max_exposure_pct": spec["max_exposure_pct"],
        "estimated_cost_inr": costs["total_cost"],
        "reasons": reasons,
    }


# ── 7 Independently Testable Strategy Functions ──────────────────────────────

def run_trend_following(df: pd.DataFrame, ind: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ind = ind or compute_all_indicators(df)
    p = ind["price"]
    atr_v = max(ind["atr"], p * 0.005)
    if ind["ema_9"] > ind["ema_20"] > ind["ema_50"] and p > ind["vwap"] and ind["adx"] >= 20 and ind["volume_ratio"] >= 1.0:
        return _build_result("TREND_FOLLOWING", "BUY", p, p - atr_v * 1.5, p + atr_v * 3.0, 78, ["EMA 9>20>50, above VWAP, ADX>=20"])
    if ind["ema_9"] < ind["ema_20"] < ind["ema_50"] and p < ind["vwap"] and ind["adx"] >= 20 and ind["volume_ratio"] >= 1.0:
        return _build_result("TREND_FOLLOWING", "SELL", p, p + atr_v * 1.5, p - atr_v * 3.0, 78, ["EMA 9<20<50, below VWAP, ADX>=20"])
    return _build_result("TREND_FOLLOWING", "HOLD", p, p - atr_v * 1.5, p + atr_v * 2.5, 40, ["No aligned trend setup"])


def run_momentum_breakout(df: pd.DataFrame, ind: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ind = ind or compute_all_indicators(df)
    p = ind["price"]
    atr_v = max(ind["atr"], p * 0.005)
    prior_hi = float(df["High"].iloc[-21:-1].max())
    prior_lo = float(df["Low"].iloc[-21:-1].min())
    if p > prior_hi and ind["volume_ratio"] >= 1.5 and ind["macd_hist"] > 0 and ind["rsi"] < 80:
        sl = min(prior_hi, p - atr_v * 1.4)
        risk = max(abs(p - sl), atr_v)
        return _build_result("MOMENTUM_BREAKOUT", "BUY", p, sl, p + max(atr_v * 3.2, risk * 2.2), 80, [f"Breakout above ₹{prior_hi:.2f} on {ind['volume_ratio']}x vol"])
    if p < prior_lo and ind["volume_ratio"] >= 1.5 and ind["macd_hist"] < 0 and ind["rsi"] > 20:
        sl = max(prior_lo, p + atr_v * 1.4)
        risk = max(abs(sl - p), atr_v)
        return _build_result("MOMENTUM_BREAKOUT", "SELL", p, sl, p - max(atr_v * 3.2, risk * 2.2), 80, [f"Breakdown below ₹{prior_lo:.2f} on {ind['volume_ratio']}x vol"])
    return _build_result("MOMENTUM_BREAKOUT", "HOLD", p, p - atr_v * 1.5, p + atr_v * 3.0, 40, ["No volume-confirmed breakout"])


def run_mean_reversion(df: pd.DataFrame, ind: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ind = ind or compute_all_indicators(df)
    p = ind["price"]
    atr_v = max(ind["atr"], p * 0.005)
    bull_rev = float(df["Close"].iloc[-1]) > float(df["Open"].iloc[-1])
    bear_rev = float(df["Close"].iloc[-1]) < float(df["Open"].iloc[-1])
    if ind["bb_pct_b"] <= 0.15 and ind["rsi"] <= 34 and bull_rev:
        tgt = max(ind["bb_middle"], p + atr_v * 2.4)
        return _build_result("MEAN_REVERSION", "BUY", p, p - atr_v * 1.3, tgt, 75, [f"Oversold reversal (RSI {ind['rsi']}, %B {ind['bb_pct_b']})"])
    if ind["bb_pct_b"] >= 0.85 and ind["rsi"] >= 66 and bear_rev:
        tgt = min(ind["bb_middle"], p - atr_v * 2.4)
        return _build_result("MEAN_REVERSION", "SELL", p, p + atr_v * 1.3, tgt, 75, [f"Overbought reversal (RSI {ind['rsi']}, %B {ind['bb_pct_b']})"])
    return _build_result("MEAN_REVERSION", "HOLD", p, p - atr_v * 1.5, p + atr_v * 2.5, 40, ["Price not at mean-reversion extremes"])


def run_pullback(df: pd.DataFrame, ind: Optional[Dict[str, Any]] = None, htf_trend: str = "NEUTRAL") -> Dict[str, Any]:
    ind = ind or compute_all_indicators(df)
    p = ind["price"]
    atr_v = max(ind["atr"], p * 0.005)
    fib = ind["fibonacci"]
    bull_bounce = float(df["Close"].iloc[-1]) > float(df["Open"].iloc[-1])
    bear_bounce = float(df["Close"].iloc[-1]) < float(df["Open"].iloc[-1])
    near_ema_or_fib_bull = (abs(p - ind["ema_20"]) <= atr_v * 1.1) or (fib["0.618"] <= p <= fib["0.382"])
    near_ema_or_fib_bear = (abs(p - ind["ema_20"]) <= atr_v * 1.1) or (fib["0.382"] <= p <= fib["0.618"])

    if (htf_trend == "BULLISH" or ind["ema_20"] > ind["ema_50"]) and near_ema_or_fib_bull and bull_bounce and 35 <= ind["rsi"] <= 60:
        return _build_result("PULLBACK", "BUY", p, p - atr_v * 1.3, p + atr_v * 2.8, 76, ["Uptrend pullback bounce near EMA20/Fib"])
    if (htf_trend == "BEARISH" or ind["ema_20"] < ind["ema_50"]) and near_ema_or_fib_bear and bear_bounce and 40 <= ind["rsi"] <= 65:
        return _build_result("PULLBACK", "SELL", p, p + atr_v * 1.3, p - atr_v * 2.8, 76, ["Downtrend pullback rejection near EMA20/Fib"])
    return _build_result("PULLBACK", "HOLD", p, p - atr_v * 1.5, p + atr_v * 3.0, 40, ["No pullback setup"])


def run_vwap_strategy(df: pd.DataFrame, ind: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ind = ind or compute_all_indicators(df)
    p = ind["price"]
    vw = ind["vwap"]
    atr_v = max(ind["atr"], p * 0.005)
    prev_c = float(df["Close"].iloc[-2])
    if prev_c <= vw < p and ind["ema_9"] >= vw * 0.998 and ind["volume_ratio"] >= 1.1:
        sl = min(vw - atr_v * 0.6, p - atr_v * 1.3)
        risk = max(abs(p - sl), atr_v)
        return _build_result("VWAP", "BUY", p, sl, p + max(atr_v * 2.4, risk * 1.8), 74, [f"VWAP reclaim above ₹{vw:.2f}"])
    if float(df["High"].iloc[-1]) >= vw and p < vw and prev_c <= vw and ind["volume_ratio"] >= 1.1:
        sl = max(vw + atr_v * 0.6, p + atr_v * 1.3)
        risk = max(abs(sl - p), atr_v)
        return _build_result("VWAP", "SELL", p, sl, p - max(atr_v * 2.4, risk * 1.8), 74, [f"VWAP rejection below ₹{vw:.2f}"])
    return _build_result("VWAP", "HOLD", p, p - atr_v * 1.5, p + atr_v * 2.5, 40, ["No VWAP reclaim/rejection"])


def run_volatility_breakout(df: pd.DataFrame, ind: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ind = ind or compute_all_indicators(df)
    p = ind["price"]
    atr_v = max(ind["atr"], p * 0.005)
    bb_d = bollinger_bands(df["Close"].astype(float), 20, 2.0)
    w_hist = bb_d["width"].dropna()
    prev_squeeze = len(w_hist) >= 20 and float(w_hist.iloc[-2]) <= float(w_hist.iloc[-20:].quantile(0.30))
    atr_s = calc_atr(df, 14).dropna()
    atr_expanding = len(atr_s) >= 20 and atr_v >= float(atr_s.iloc[-20:-1].mean()) * 1.15
    if prev_squeeze and atr_expanding and ind["volume_ratio"] >= 1.3:
        if p > ind["bb_upper"]:
            return _build_result("VOLATILITY_BREAKOUT", "BUY", p, p - atr_v * 1.4, p + atr_v * 3.0, 77, ["Bollinger squeeze upside expansion"])
        if p < ind["bb_lower"]:
            return _build_result("VOLATILITY_BREAKOUT", "SELL", p, p + atr_v * 1.4, p - atr_v * 3.0, 77, ["Bollinger squeeze downside expansion"])
    return _build_result("VOLATILITY_BREAKOUT", "HOLD", p, p - atr_v * 1.5, p + atr_v * 3.0, 40, ["No volatility squeeze breakout"])


def run_market_structure(df: pd.DataFrame, ind: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ind = ind or compute_all_indicators(df)
    p = ind["price"]
    atr_v = max(ind["atr"], p * 0.005)
    ms = detect_market_structure(df)
    bos = ms.get("break_of_structure")
    choch = ms.get("change_of_character")
    retest = ms.get("breakout_retest")
    if bos == "BULLISH_BOS" or choch == "BULLISH_CHOCH" or retest == "BULLISH_BREAKOUT_RETEST":
        sl = min(float(ms.get("support_zone") or p - atr_v * 1.5), p - atr_v * 1.2)
        return _build_result("MARKET_STRUCTURE", "BUY", p, sl, p + abs(p - sl) * 2.0, 76, [f"Structure trigger: {bos or choch or retest}"])
    if bos == "BEARISH_BOS" or choch == "BEARISH_CHOCH" or retest == "BEARISH_BREAKOUT_RETEST":
        sl = max(float(ms.get("resistance_zone") or p + atr_v * 1.5), p + atr_v * 1.2)
        return _build_result("MARKET_STRUCTURE", "SELL", p, sl, p - abs(sl - p) * 2.0, 76, [f"Structure trigger: {bos or choch or retest}"])
    return _build_result("MARKET_STRUCTURE", "HOLD", p, p - atr_v * 1.5, p + atr_v * 2.8, 40, ["No BOS/CHoCH/retest signal"])


def run_supertrend_strategy(df: pd.DataFrame, ind: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ind = ind or compute_all_indicators(df)
    p = ind["price"]
    atr_v = max(ind["atr"], p * 0.005)
    st_dir = ind["supertrend"]
    st_line = ind["supertrend_line"]
    if st_dir == 1 and p > st_line and p >= ind["ema_20"] and ind["adx"] >= 18:
        sl = min(st_line, p - atr_v * 1.4)
        risk = max(abs(p - sl), atr_v)
        return _build_result("SUPERTREND", "BUY", p, sl, p + risk * 2.0, 75, [f"Supertrend bullish above ₹{st_line:.2f}"])
    if st_dir == -1 and p < st_line and p <= ind["ema_20"] and ind["adx"] >= 18:
        sl = max(st_line, p + atr_v * 1.4)
        risk = max(abs(sl - p), atr_v)
        return _build_result("SUPERTREND", "SELL", p, sl, p - risk * 2.0, 75, [f"Supertrend bearish below ₹{st_line:.2f}"])
    return _build_result("SUPERTREND", "HOLD", p, p - atr_v * 1.5, p + atr_v * 2.8, 40, ["No aligned Supertrend setup"])


def run_rsi_macd_momentum(df: pd.DataFrame, ind: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ind = ind or compute_all_indicators(df)
    p = ind["price"]
    atr_v = max(ind["atr"], p * 0.005)
    mh = ind["macd_hist"]
    mhp = ind["macd_hist_prev"]
    if mh > 0 and mh >= mhp and 48 <= ind["rsi"] <= 72 and ind["volume_ratio"] >= 1.1:
        return _build_result("RSI_MACD", "BUY", p, p - atr_v * 1.4, p + atr_v * 2.6, 74, [f"MACD hist rising + RSI {ind['rsi']}"])
    if mh < 0 and mh <= mhp and 28 <= ind["rsi"] <= 52 and ind["volume_ratio"] >= 1.1:
        return _build_result("RSI_MACD", "SELL", p, p + atr_v * 1.4, p - atr_v * 2.6, 74, [f"MACD hist falling + RSI {ind['rsi']}"])
    return _build_result("RSI_MACD", "HOLD", p, p - atr_v * 1.5, p + atr_v * 2.5, 40, ["No RSI/MACD momentum trigger"])


def run_chart_pattern_trading(df: pd.DataFrame, ind: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ind = ind or compute_all_indicators(df)
    p = ind["price"]
    atr_v = max(ind["atr"], p * 0.005)
    pats = analyze_patterns_on_df(df, timeframe="5m")
    confirmed = [c for c in pats.get("chart_patterns", []) if c.get("confirmation_status") == "CONFIRMED"]
    if confirmed:
        top = confirmed[0]
        direction = top.get("direction")
        sl = float(top.get("stop_loss_candidate") or (p - atr_v * 1.4 if direction == "BULLISH" else p + atr_v * 1.4))
        tgt = float((top.get("target_levels") or [p + atr_v * 2.6])[0])
        if direction == "BULLISH":
            return _build_result("CHART_PATTERN", "BUY", p, sl, tgt, int(top.get("confidence_calibrated", 75)), [f"Confirmed {top['pattern_type']}"])
        if direction == "BEARISH":
            return _build_result("CHART_PATTERN", "SELL", p, sl, tgt, int(top.get("confidence_calibrated", 75)), [f"Confirmed {top['pattern_type']}"])
    return _build_result("CHART_PATTERN", "HOLD", p, p - atr_v * 1.5, p + atr_v * 2.8, 40, ["No confirmed chart pattern"])


STRATEGY_RUNNERS = {
    "TREND_FOLLOWING": run_trend_following,
    "MOMENTUM_BREAKOUT": run_momentum_breakout,
    "MEAN_REVERSION": run_mean_reversion,
    "PULLBACK": run_pullback,
    "VWAP": run_vwap_strategy,
    "VOLATILITY_BREAKOUT": run_volatility_breakout,
    "MARKET_STRUCTURE": run_market_structure,
    "SUPERTREND": run_supertrend_strategy,
    "RSI_MACD": run_rsi_macd_momentum,
    "CHART_PATTERN": run_chart_pattern_trading,
}


# ── Regime-Based Selection & Contradiction Check ─────────────────────────────

def select_and_evaluate_strategies(
    df: pd.DataFrame,
    mtf_frames: Optional[Dict[str, pd.DataFrame]] = None,
) -> Dict[str, Any]:
    """
    1. Classifies current market regime.
    2. Runs ONLY regime-appropriate strategies.
    3. Rejects contradictory signals (BUY vs SELL conflict -> NO TRADE).
    4. Selects best non-contradictory signal ranked by R:R & confidence.
    """
    if df is None or len(df) < 25:
        return {"selected": None, "action": "NO TRADE", "reasons": ["Insufficient candles"], "regime": None}

    ind = compute_all_indicators(df)
    reg = classify_market_regime(df)
    htf = analyze_multi_timeframe(mtf_frames).get("higher_timeframe_trend", "NEUTRAL") if mtf_frames else "NEUTRAL"

    suitable_ids = reg.get("suitable_strategies", ["MEAN_REVERSION"])
    evaluations: List[Dict[str, Any]] = []

    for sid in suitable_ids:
        runner = STRATEGY_RUNNERS.get(sid)
        if not runner:
            continue
        if sid == "PULLBACK":
            res = runner(df, ind=ind, htf_trend=htf)
        else:
            res = runner(df, ind=ind)
        evaluations.append(res)

    buys = [e for e in evaluations if e["signal"] == "BUY"]
    sells = [e for e in evaluations if e["signal"] == "SELL"]

    # Contradiction / correlation check: never take opposing signals blindly
    if buys and sells:
        return {
            "action": "NO TRADE",
            "conflict_detected": True,
            "regime": reg,
            "suitable_strategies": suitable_ids,
            "evaluations": evaluations,
            "selected": None,
            "reasons": [
                f"Contradictory regime signals: BUY ({[b['strategy_id'] for b in buys]}) vs SELL ({[s['strategy_id'] for s in sells]})"
            ],
        }

    candidates = buys or sells
    if not candidates:
        return {
            "action": "NO TRADE",
            "conflict_detected": False,
            "regime": reg,
            "suitable_strategies": suitable_ids,
            "evaluations": evaluations,
            "selected": None,
            "reasons": ["No suitable strategy triggered an entry in current regime"],
        }

    best = sorted(candidates, key=lambda x: (x["confidence"], x["risk_reward"]), reverse=True)[0]
    return {
        "action": best["signal"],
        "conflict_detected": False,
        "regime": reg,
        "suitable_strategies": suitable_ids,
        "agreeing_strategies": [c["strategy_id"] for c in candidates],
        "evaluations": evaluations,
        "selected": best,
        "reasons": best["reasons"],
    }


# ── API Endpoints ────────────────────────────────────────────────────────────

@router.get("/strategies")
async def list_strategies():
    return {"strategies": [{"id": k, **v} for k, v in STRATEGY_SPECS.items()]}


@router.get("/strategies/evaluate/{symbol}")
async def evaluate_strategies_endpoint(
    symbol: str,
    timeframe: str = Query("5m", pattern="^(1m|3m|5m|15m|30m|1h|1d)$"),
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    sym = symbol.upper().strip()
    lookback = 365 if timeframe == "1d" else (30 if timeframe == "1h" else 5)
    (df_main, meta), (df_1h, _), (df_1d, _) = await asyncio.gather(
        fetch_candles(sym, timeframe=timeframe, lookback_days=lookback, user_id=user_id, persist=False),
        fetch_candles(sym, timeframe="1h", lookback_days=30, user_id=user_id, persist=False),
        fetch_candles(sym, timeframe="1d", lookback_days=180, user_id=user_id, persist=False),
    )
    if df_main is None or len(df_main) < 25:
        raise HTTPException(status_code=404, detail=f"Insufficient candle data for {sym} ({timeframe})")

    result = select_and_evaluate_strategies(df_main, mtf_frames={timeframe: df_main, "1h": df_1h, "1d": df_1d})
    try:
        db = get_db()
        await db.strategy_signals.insert_one({
            "user_id": user_id,
            "symbol": sym,
            "timeframe": timeframe,
            "action": result["action"],
            "selected_strategy": (result.get("selected") or {}).get("strategy_id"),
            "regime": (result.get("regime") or {}).get("primary_regime"),
            "conflict_detected": result.get("conflict_detected", False),
            "reasons": result.get("reasons", []),
            "created_at": datetime.utcnow(),
        })
    except Exception:
        pass

    return {"symbol": sym, "timeframe": timeframe, "source": meta.get("source"), **result}


@router.get("/strategies/performance")
async def get_strategies_performance(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    backtest_docs = await db.strategy_performance.find({}).sort("created_at", -1).to_list(100)
    for d in backtest_docs:
        d["id"] = str(d.pop("_id"))
        if isinstance(d.get("created_at"), datetime):
            d["created_at"] = d["created_at"].isoformat()

    live_closed = await db.auto_trades.find(
        {"user_id": user_id, "mode": "live", "status": "CLOSED"}
    ).to_list(500)
    live_by_strat: Dict[str, Dict[str, Any]] = {}
    for t in live_closed:
        s = t.get("strategy") or "Unknown"
        rec = live_by_strat.setdefault(s, {"strategy": s, "trades": 0, "wins": 0, "net_pnl": 0.0})
        rec["trades"] += 1
        pnl = float(t.get("realized_pnl", 0))
        rec["net_pnl"] = round(rec["net_pnl"] + pnl, 2)
        if pnl > 0:
            rec["wins"] += 1
    for rec in live_by_strat.values():
        rec["win_rate"] = round((rec["wins"] / rec["trades"]) * 100.0, 1) if rec["trades"] else 0.0

    return {"backtest_performance": backtest_docs, "live_performance": list(live_by_strat.values())}
