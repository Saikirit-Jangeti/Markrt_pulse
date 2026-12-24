import asyncio
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple
import numpy as np
import pandas as pd
from fastapi import APIRouter, Depends, Query

from auth import get_current_user
from indicators import compute_all_indicators, analyze_multi_timeframe, rsi as calc_rsi_series, atr as calc_atr_series
from market_data import fetch_candles, fetch_live_quote_with_depth
from patterns import analyze_patterns_on_df, find_swing_points
from risk_manager import estimate_transaction_costs

router = APIRouter()

DEFAULT_SCANNER_UNIVERSE: List[str] = [
    "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK",
    "SBIN", "ITC", "LT", "AXISBANK", "BAJFINANCE",
    "BHARTIARTL", "WIPRO", "SUNPHARMA", "MARUTI", "HCLTECH",
]


def _detect_rsi_divergence(df: pd.DataFrame) -> Optional[str]:
    if len(df) < 30:
        return None
    rsi_s = calc_rsi_series(df["Close"], 14)
    swings = find_swing_points(df, window=2)
    sl = swings["swing_lows"]
    sh = swings["swing_highs"]
    if len(sl) >= 2:
        i1, p1 = sl[-2]
        i2, p2 = sl[-1]
        if p2 < p1 and float(rsi_s.iloc[i2]) > float(rsi_s.iloc[i1]) + 2.0:
            return "BULLISH_RSI_DIVERGENCE"
    if len(sh) >= 2:
        i1, p1 = sh[-2]
        i2, p2 = sh[-1]
        if p2 > p1 and float(rsi_s.iloc[i2]) < float(rsi_s.iloc[i1]) - 2.0:
            return "BEARISH_RSI_DIVERGENCE"
    return None


def scan_symbol_dataframe(
    symbol: str,
    df: pd.DataFrame,
    timeframe: str = "5m",
    benchmark_df: Optional[pd.DataFrame] = None,
    mtf_frames: Optional[Dict[str, pd.DataFrame]] = None,
    quote: Optional[Dict[str, Any]] = None,
    min_liquidity_volume: int = 10000,
    min_rr: float = 1.5,
) -> Dict[str, Any]:
    """
    Evaluate a single stock across all 15 scanner conditions.
    Returns NO TRADE when quality, liquidity, or risk/reward criteria are not met.
    """
    sym = symbol.upper().strip()
    if df is None or len(df) < 25:
        return {"symbol": sym, "action": "NO TRADE", "reasons": ["Insufficient candle data"], "score": 0.0}

    bench_close = benchmark_df["Close"] if (benchmark_df is not None and not benchmark_df.empty) else None
    ind = compute_all_indicators(df, benchmark_close=bench_close)
    pat = analyze_patterns_on_df(df, timeframe=timeframe)
    mtf = analyze_multi_timeframe(mtf_frames or {timeframe: df})

    price = float((quote or {}).get("last_price") or ind["price"])
    vol = int((quote or {}).get("volume") or ind["volume"])
    spread_pct = (quote or {}).get("bid_ask_spread_pct")

    if price <= 0 or (min_liquidity_volume > 0 and vol < min_liquidity_volume):
        return {
            "symbol": sym,
            "action": "NO TRADE",
            "current_price": round(price, 2),
            "volume": vol,
            "reasons": [f"Below liquidity floor ({vol} < {min_liquidity_volume})"],
            "score": 0.0,
        }

    # Evaluate 15 Scanner Signals & Conditions
    conditions: List[str] = []
    reasons: List[str] = []
    bull_pts = 0.0
    bear_pts = 0.0

    # 1 & 2: Strong Bullish / Bearish trend alignment
    if ind["price"] > ind["ema_20"] > ind["ema_50"] and ind["supertrend"] == 1 and ind["adx"] >= 22:
        conditions.append("STRONG_BULLISH")
        bull_pts += 25
        reasons.append(f"Strong bullish alignment (EMA20>EMA50, Supertrend+1, ADX {ind['adx']})")
    elif ind["price"] < ind["ema_20"] < ind["ema_50"] and ind["supertrend"] == -1 and ind["adx"] >= 22:
        conditions.append("STRONG_BEARISH")
        bear_pts += 25
        reasons.append(f"Strong bearish alignment (EMA20<EMA50, Supertrend-1, ADX {ind['adx']})")

    # 3 & 4: Volume Breakout & Unusual Volume Expansion
    if ind["volume_ratio"] >= 2.2:
        conditions.append("UNUSUAL_VOLUME_EXPANSION")
        reasons.append(f"Unusual volume expansion {ind['volume_ratio']}x average")
        if df["Close"].iloc[-1] > df["Open"].iloc[-1]:
            bull_pts += 15
        else:
            bear_pts += 15
    elif ind["volume_ratio"] >= 1.8:
        conditions.append("VOLUME_BREAKOUT")
        reasons.append(f"Volume breakout {ind['volume_ratio']}x average")
        if df["Close"].iloc[-1] > df["Open"].iloc[-1]:
            bull_pts += 10
        else:
            bear_pts += 10

    # 5: Trend Reversal (MACD flip + CHoCH)
    choch = pat["market_structure"].get("change_of_character")
    if ind["macd_hist_prev"] < 0 < ind["macd_hist"] or choch == "BULLISH_CHOCH":
        conditions.append("TREND_REVERSAL_BULLISH")
        bull_pts += 14
        reasons.append("Bullish momentum/structure reversal (MACD flip / CHoCH)")
    elif ind["macd_hist_prev"] > 0 > ind["macd_hist"] or choch == "BEARISH_CHOCH":
        conditions.append("TREND_REVERSAL_BEARISH")
        bear_pts += 14
        reasons.append("Bearish momentum/structure reversal (MACD flip / CHoCH)")

    # 6 & 10: Momentum & Support/Resistance Breakouts
    prior_high = float(df["High"].iloc[-21:-1].max())
    prior_low = float(df["Low"].iloc[-21:-1].min())
    if price > prior_high and ind["volume_ratio"] >= 1.3 and ind["adx"] >= 18:
        conditions.extend(["MOMENTUM_BREAKOUT", "SR_BREAKOUT"])
        bull_pts += 18
        reasons.append(f"Breakout above 20-bar resistance ₹{prior_high:.2f}")
    elif price < prior_low and ind["volume_ratio"] >= 1.3 and ind["adx"] >= 18:
        conditions.extend(["MOMENTUM_BREAKOUT", "SR_BREAKOUT"])
        bear_pts += 18
        reasons.append(f"Breakdown below 20-bar support ₹{prior_low:.2f}")

    # 7: RSI Divergence
    div = _detect_rsi_divergence(df)
    if div == "BULLISH_RSI_DIVERGENCE":
        conditions.append(div)
        bull_pts += 15
        reasons.append("Bullish RSI divergence detected")
    elif div == "BEARISH_RSI_DIVERGENCE":
        conditions.append(div)
        bear_pts += 15
        reasons.append("Bearish RSI divergence detected")

    # 8: VWAP Breakouts & Rejections
    prev_c = float(df["Close"].iloc[-2])
    if prev_c <= ind["vwap"] < price:
        conditions.append("VWAP_BREAKOUT")
        bull_pts += 12
        reasons.append(f"VWAP breakout above ₹{ind['vwap']:.2f}")
    elif float(df["High"].iloc[-1]) >= ind["vwap"] and price < ind["vwap"] and prev_c < ind["vwap"]:
        conditions.append("VWAP_REJECTION")
        bear_pts += 12
        reasons.append(f"VWAP rejection below ₹{ind['vwap']:.2f}")

    # 9: Bollinger Band Squeeze
    close_s = df["Close"].astype(float)
    bb_mid = close_s.rolling(20).mean()
    bb_std = close_s.rolling(20).std()
    hist_width = ((bb_mid + 2 * bb_std) - (bb_mid - 2 * bb_std)) / bb_mid.replace(0, np.nan)
    if len(hist_width.dropna()) >= 20 and ind["bb_width"] <= float(hist_width.dropna().quantile(0.15)):
        conditions.append("BOLLINGER_SQUEEZE")
        reasons.append("Bollinger Band volatility squeeze")

    # 11: Pullback Opportunities
    fib = ind["fibonacci"]
    if ind["ema_20"] > ind["ema_50"] and fib["0.618"] <= price <= fib["0.382"] and ind["rsi"] < 55:
        conditions.append("PULLBACK_OPPORTUNITY")
        bull_pts += 14
        reasons.append("Uptrend pullback into 38.2%-61.8% Fibonacci zone")
    elif ind["ema_20"] < ind["ema_50"] and fib["0.382"] <= price <= fib["0.618"] and ind["rsi"] > 45:
        conditions.append("PULLBACK_OPPORTUNITY")
        bear_pts += 14
        reasons.append("Downtrend pullback into 38.2%-61.8% Fibonacci zone")

    # 12: Relative-Strength Leaders & Laggards
    rs = ind["relative_strength"]
    if rs >= 1.03:
        conditions.append("RS_LEADER")
        bull_pts += 10
        reasons.append(f"Relative strength leader vs NIFTY ({rs})")
    elif rs <= 0.97:
        conditions.append("RS_LAGGARD")
        bear_pts += 10
        reasons.append(f"Relative strength laggard vs NIFTY ({rs})")

    # 13: Unusual Volatility (ATR expansion)
    atr_s = calc_atr_series(df, 14).dropna()
    if len(atr_s) >= 20 and ind["atr"] >= float(atr_s.iloc[-20:].mean()) * 1.4:
        conditions.append("UNUSUAL_VOLATILITY")
        reasons.append(f"ATR expanded to ₹{ind['atr']:.2f} ({ind['atr_pct']}%)")

    # 14: Potential False Breakouts (wick through S/R, close back inside, weak volume)
    sweep = pat["market_structure"].get("liquidity_sweep")
    if sweep == "BEARISH_SWEEP_ABOVE_HIGH" and ind["volume_ratio"] < 1.3:
        conditions.append("POTENTIAL_FALSE_BREAKOUT")
        bear_pts += 12
        bull_pts = max(0.0, bull_pts - 15)
        reasons.append("Potential false upside breakout (wick rejection)")
    elif sweep == "BULLISH_SWEEP_BELOW_LOW" and ind["volume_ratio"] < 1.3:
        conditions.append("POTENTIAL_FALSE_BREAKOUT")
        bull_pts += 12
        bear_pts = max(0.0, bear_pts - 15)
        reasons.append("Potential false downside breakdown (wick recovery)")

    # 15: Range-Bound Opportunities
    if ind["adx"] < 20:
        if ind["bb_pct_b"] <= 0.15 and ind["rsi"] <= 35:
            conditions.append("RANGE_BOUND_OPPORTUNITY")
            bull_pts += 12
            reasons.append("Range-bound support mean reversion (ADX<20, low %B)")
        elif ind["bb_pct_b"] >= 0.85 and ind["rsi"] >= 65:
            conditions.append("RANGE_BOUND_OPPORTUNITY")
            bear_pts += 12
            reasons.append("Range-bound resistance mean reversion (ADX<20, high %B)")

    # Confirmed chart/candlestick pattern bonus
    confirmed_pats = [p for p in pat["chart_patterns"] + pat["candlestick_patterns"] if p["confirmation_status"] == "CONFIRMED"]
    for cp in confirmed_pats:
        if cp["direction"] == "BULLISH":
            bull_pts += 15
        elif cp["direction"] == "BEARISH":
            bear_pts += 15

    # MTF alignment & conflict penalty
    if mtf["conflict_detected"]:
        bull_pts *= 0.7
        bear_pts *= 0.7
        reasons.extend(mtf["conflicts"][:1])
    elif mtf["aligned"]:
        if mtf["higher_timeframe_trend"] == "BULLISH":
            bull_pts += 12
        elif mtf["higher_timeframe_trend"] == "BEARISH":
            bear_pts += 12

    net_score = bull_pts - bear_pts
    best_pts = max(bull_pts, bear_pts)

    # Return NO TRADE when edge is weak or ambiguous
    if best_pts < 25 or abs(net_score) < 12:
        return {
            "symbol": sym,
            "action": "NO TRADE",
            "direction": "NEUTRAL",
            "current_price": round(price, 2),
            "conditions": sorted(set(conditions)),
            "reasons": reasons or ["No validated high-conviction setup"],
            "score": round(best_pts, 1),
            "mtf_aligned": mtf["aligned"],
        }

    direction = "BUY" if net_score > 0 else "SELL"
    atr_val = max(ind["atr"], price * 0.005)
    if direction == "BUY":
        sl = round(price - atr_val * 1.5, 2)
        target = round(price + atr_val * 3.0, 2)
    else:
        sl = round(price + atr_val * 1.5, 2)
        target = round(price - atr_val * 3.0, 2)

    risk = abs(price - sl)
    reward = abs(target - price)
    rr = round(reward / risk, 2) if risk > 0 else 0.0

    # Transaction cost drag check (must exceed cost hurdle + min R:R)
    costs = estimate_transaction_costs(price, max(1, int(10000 // price)), product="MIS")
    expected_gross = reward * max(1, int(10000 // price))
    if rr < min_rr or expected_gross <= costs["total_cost"] * 2.0:
        return {
            "symbol": sym,
            "action": "NO TRADE",
            "direction": direction,
            "current_price": round(price, 2),
            "conditions": sorted(set(conditions)),
            "reasons": ["Insufficient Risk/Reward after transaction cost hurdle"],
            "score": 0.0,
        }

    spread_penalty = float(spread_pct) * 15.0 if spread_pct is not None else 0.0
    rank_score = round(max(0.0, best_pts + rr * 10.0 - spread_penalty), 2)
    confidence = int(min(92, 45 + best_pts * 0.6))

    return {
        "symbol": sym,
        "action": direction,
        "direction": direction,
        "timeframe": timeframe,
        "current_price": round(price, 2),
        "entry": round(price, 2),
        "stop_loss": sl,
        "target": target,
        "risk_reward": rr,
        "confidence": confidence,
        "score": rank_score,
        "conditions": sorted(set(conditions)),
        "detected_patterns": [p["pattern_type"] for p in confirmed_pats] or [p["pattern_type"] for p in pat["chart_patterns"][:2]],
        "volume": vol,
        "volume_ratio": ind["volume_ratio"],
        "rsi": ind["rsi"],
        "adx": ind["adx"],
        "bid_ask_spread_pct": spread_pct,
        "estimated_cost_inr": costs["total_cost"],
        "mtf_aligned": mtf["aligned"],
        "mtf_conflicts": mtf["conflicts"],
        "reasons": reasons[:5],
        "scanned_at": datetime.utcnow().isoformat(),
    }


_SCANNER_CACHE: Dict[tuple, Tuple[float, Dict[str, Any]]] = {}


@router.get("/scanner/opportunities")
async def get_scanner_opportunities(
    timeframe: str = Query("5m", pattern="^(1m|3m|5m|15m|30m|1h|1d)$"),
    symbols: Optional[str] = Query(None, description="Comma-separated NSE symbols"),
    current_user: dict = Depends(get_current_user),
):
    import time
    user_id = str(current_user["_id"])
    cache_key = (user_id, timeframe, (symbols or "").upper().strip())
    cached = _SCANNER_CACHE.get(cache_key)
    if cached and (time.monotonic() - cached[0]) < 30.0:
        return cached[1]

    universe = (
        [s.strip().upper().replace(".NS", "") for s in symbols.split(",") if s.strip()]
        if symbols
        else DEFAULT_SCANNER_UNIVERSE
    )

    bench_df, _ = await fetch_candles("^NSEI", timeframe=timeframe, lookback_days=30 if timeframe != "1d" else 365, user_id=None, persist=False)
    sem = asyncio.Semaphore(6)

    async def _eval(sym: str):
        async with sem:
            lookback = 365 if timeframe == "1d" else (30 if timeframe == "1h" else 5)
            (df_main, _), (df_1h, _), (df_1d, _), quote = await asyncio.gather(
                fetch_candles(sym, timeframe=timeframe, lookback_days=lookback, user_id=user_id, persist=False),
                fetch_candles(sym, timeframe="1h", lookback_days=30, user_id=user_id, persist=False),
                fetch_candles(sym, timeframe="1d", lookback_days=180, user_id=user_id, persist=False),
                fetch_live_quote_with_depth(sym, user_id=user_id),
            )
            return await asyncio.to_thread(
                scan_symbol_dataframe,
                sym,
                df=df_main,
                timeframe=timeframe,
                benchmark_df=bench_df,
                mtf_frames={timeframe: df_main, "1h": df_1h, "1d": df_1d},
                quote=quote,
            )

    all_results = await asyncio.gather(*[_eval(s) for s in universe[:20]])
    actionable = [r for r in all_results if r.get("action") in ("BUY", "SELL")]
    actionable.sort(key=lambda x: x.get("score", 0.0), reverse=True)

    payload = {
        "status": "OPPORTUNITIES_FOUND" if actionable else "NO TRADE",
        "timeframe": timeframe,
        "actionable_count": len(actionable),
        "opportunities": actionable,
        "no_trade_symbols": [r["symbol"] for r in all_results if r.get("action") == "NO TRADE"],
        "scanned_at": datetime.utcnow().isoformat(),
    }
    _SCANNER_CACHE[cache_key] = (time.monotonic(), payload)
    return payload
