from datetime import datetime
from typing import Dict, Any, List
import numpy as np
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query

from auth import get_current_user
from indicators import compute_all_indicators, atr as calc_atr, bollinger_bands
from market_data import fetch_candles

router = APIRouter()


def classify_market_regime(df: pd.DataFrame, india_vix: float = None) -> Dict[str, Any]:
    """
    Classify market conditions into:
    - primary_regime: TRENDING_UP | TRENDING_DOWN | SIDEWAYS | HIGH_VOLATILITY | LOW_VOLATILITY
    - trend_regime: TRENDING | SIDEWAYS
    - volatility_regime: HIGH_VOLATILITY | NORMAL_VOLATILITY | LOW_VOLATILITY
    - suitable_strategies: recommended strategy identifiers for the regime
    """
    if df is None or len(df) < 30:
        return {
            "primary_regime": "SIDEWAYS",
            "trend_regime": "SIDEWAYS",
            "volatility_regime": "NORMAL_VOLATILITY",
            "suitable_strategies": ["MEAN_REVERSION"],
            "reasons": ["Insufficient history; defaulting to conservative SIDEWAYS regime"],
        }

    ind = compute_all_indicators(df)
    close = df["Close"].astype(float)
    atr_s = (calc_atr(df, 14) / close.replace(0, np.nan)) * 100.0
    bb_d = bollinger_bands(close, 20, 2.0)

    atr_pct = float(ind["atr_pct"])
    atr_baseline = float(atr_s.iloc[-30:].mean()) if len(atr_s.dropna()) >= 20 else atr_pct
    bb_width = float(ind["bb_width"])
    bb_w_hist = bb_d["width"].dropna()
    bb_q20 = float(bb_w_hist.iloc[-30:].quantile(0.20)) if len(bb_w_hist) >= 20 else bb_width
    bb_q80 = float(bb_w_hist.iloc[-30:].quantile(0.80)) if len(bb_w_hist) >= 20 else bb_width

    adx_val = float(ind["adx"])
    plus_di = float(ind["plus_di"])
    minus_di = float(ind["minus_di"])
    reasons: List[str] = []

    # Volatility regime
    if (atr_pct >= atr_baseline * 1.4 and atr_pct >= 1.5) or bb_width > bb_q80 * 1.25 or (india_vix is not None and india_vix >= 22.0):
        vol_regime = "HIGH_VOLATILITY"
        reasons.append(f"Elevated volatility (ATR {atr_pct:.2f}% vs baseline {atr_baseline:.2f}%, BB width {bb_width:.4f})")
    elif bb_width <= bb_q20 or atr_pct <= atr_baseline * 0.7:
        vol_regime = "LOW_VOLATILITY"
        reasons.append(f"Compressed volatility / squeeze (ATR {atr_pct:.2f}%, BB width {bb_width:.4f})")
    else:
        vol_regime = "NORMAL_VOLATILITY"

    # Trend regime
    if adx_val >= 22.0:
        trend_regime = "TRENDING"
        if ind["price"] > ind["ema_20"] >= ind["ema_50"] or plus_di > minus_di + 4:
            direction = "TRENDING_UP"
            reasons.append(f"Bullish trend (ADX {adx_val:.1f}, +DI {plus_di:.1f} > -DI {minus_di:.1f})")
        else:
            direction = "TRENDING_DOWN"
            reasons.append(f"Bearish trend (ADX {adx_val:.1f}, -DI {minus_di:.1f} > +DI {plus_di:.1f})")
    else:
        trend_regime = "SIDEWAYS"
        direction = "SIDEWAYS"
        reasons.append(f"Range-bound / sideways (ADX {adx_val:.1f} < 22)")

    # Primary regime & strategy mapping
    if vol_regime == "HIGH_VOLATILITY" and trend_regime == "SIDEWAYS":
        primary = "HIGH_VOLATILITY"
        suitable = ["VOLATILITY_BREAKOUT", "MEAN_REVERSION"]
    elif vol_regime == "LOW_VOLATILITY" and trend_regime == "SIDEWAYS":
        primary = "LOW_VOLATILITY"
        suitable = ["VOLATILITY_BREAKOUT", "MEAN_REVERSION"]
    elif direction == "TRENDING_UP":
        primary = "TRENDING_UP"
        suitable = [
            "TREND_FOLLOWING",
            "PULLBACK",
            "MOMENTUM_BREAKOUT",
            "SUPERTREND",
            "RSI_MACD",
            "CHART_PATTERN",
            "VWAP",
            "MARKET_STRUCTURE",
        ]
    elif direction == "TRENDING_DOWN":
        primary = "TRENDING_DOWN"
        suitable = [
            "TREND_FOLLOWING",
            "PULLBACK",
            "MOMENTUM_BREAKOUT",
            "SUPERTREND",
            "RSI_MACD",
            "CHART_PATTERN",
            "VWAP",
            "MARKET_STRUCTURE",
        ]
    else:
        primary = "SIDEWAYS"
        suitable = ["MEAN_REVERSION", "VWAP", "VOLATILITY_BREAKOUT", "RSI_MACD"]

    strength_label = primary
    if primary == "TRENDING_UP":
        strength_label = "Strong Bullish" if adx_val >= 30.0 else "Bullish"
    elif primary == "TRENDING_DOWN":
        strength_label = "Strong Bearish" if adx_val >= 30.0 else "Bearish"
    elif primary == "SIDEWAYS":
        strength_label = "Sideways"

    return {
        "primary_regime": primary,
        "regime_label": strength_label,
        "trend_regime": trend_regime,
        "volatility_regime": vol_regime,
        "adx": round(adx_val, 2),
        "atr_pct": round(atr_pct, 2),
        "bb_width": round(bb_width, 4),
        "suitable_strategies": suitable,
        "reasons": reasons,
        "classified_at": datetime.utcnow().isoformat(),
    }


@router.get("/market-regime/{symbol}")
async def get_market_regime(
    symbol: str,
    timeframe: str = Query("15m", pattern="^(1m|3m|5m|15m|30m|1h|1d)$"),
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    lookback = 365 if timeframe == "1d" else (30 if timeframe == "1h" else 10)
    df, meta = await fetch_candles(symbol, timeframe=timeframe, lookback_days=lookback, user_id=user_id)
    if df is None or len(df) < 30:
        raise HTTPException(status_code=404, detail=f"Insufficient candle data for {symbol.upper()} ({timeframe})")
    reg = classify_market_regime(df)
    return {"symbol": symbol.upper(), "timeframe": timeframe, "source": meta.get("source"), **reg}
