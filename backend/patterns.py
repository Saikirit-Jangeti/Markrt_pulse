from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple
import numpy as np
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query

from database import get_db
from auth import get_current_user
from indicators import atr as calc_atr, sma as calc_sma
from market_data import fetch_candles

router = APIRouter()


# ── Swing Points & Trendline Helpers ─────────────────────────────────────────

def find_swing_points(df: pd.DataFrame, window: int = 3) -> Dict[str, List[Tuple[int, float]]]:
    highs = df["High"].values
    lows = df["Low"].values
    n = len(df)
    swing_highs: List[Tuple[int, float]] = []
    swing_lows: List[Tuple[int, float]] = []

    for i in range(window, n - window):
        h_slice = highs[i - window : i + window + 1]
        l_slice = lows[i - window : i + window + 1]
        if highs[i] == np.max(h_slice) and np.sum(h_slice == highs[i]) >= 1:
            swing_highs.append((i, float(highs[i])))
        if lows[i] == np.min(l_slice) and np.sum(l_slice == lows[i]) >= 1:
            swing_lows.append((i, float(lows[i])))

    return {"swing_highs": swing_highs, "swing_lows": swing_lows}


def _slope(pts: List[Tuple[int, float]]) -> float:
    if len(pts) < 2:
        return 0.0
    xs = np.array([p[0] for p in pts], dtype=float)
    ys = np.array([p[1] for p in pts], dtype=float)
    if np.ptp(xs) == 0:
        return 0.0
    return float(np.polyfit(xs, ys, 1)[0])


def _near(a: float, b: float, tol_pct: float = 0.008) -> bool:
    if b == 0:
        return False
    return abs(a - b) / abs(b) <= tol_pct


# ── Candlestick Pattern Recognition (11 Patterns) ────────────────────────────

def detect_candlestick_patterns(df: pd.DataFrame) -> List[Dict[str, Any]]:
    if df is None or len(df) < 5:
        return []
    out: List[Dict[str, Any]] = []

    o = df["Open"].values.astype(float)
    h = df["High"].values.astype(float)
    l = df["Low"].values.astype(float)
    c = df["Close"].values.astype(float)
    i = len(df) - 1

    body = abs(c[i] - o[i])
    rng = max(h[i] - l[i], 1e-6)
    upper_wick = h[i] - max(o[i], c[i])
    lower_wick = min(o[i], c[i]) - l[i]

    prev_body = abs(c[i - 1] - o[i - 1])

    # 1. Doji variants (Doji, Dragonfly Doji, Gravestone Doji)
    if body / rng <= 0.12:
        if lower_wick >= rng * 0.6 and upper_wick <= rng * 0.15:
            out.append({"name": "Dragonfly Doji", "direction": "BULLISH", "breakout": h[i], "invalidation": l[i], "raw_conf": 0.65})
        elif upper_wick >= rng * 0.6 and lower_wick <= rng * 0.15:
            out.append({"name": "Gravestone Doji", "direction": "BEARISH", "breakout": l[i], "invalidation": h[i], "raw_conf": 0.65})
        else:
            out.append({"name": "Doji", "direction": "NEUTRAL", "breakout": h[i], "invalidation": l[i], "raw_conf": 0.55})

    # 2. Hammer & Hanging Man
    if lower_wick >= 2.0 * max(body, rng * 0.05) and upper_wick <= body * 0.6:
        if c[i - 1] < o[i - 1]:
            out.append({"name": "Hammer", "direction": "BULLISH", "breakout": h[i], "invalidation": l[i], "raw_conf": 0.68})
        elif c[i - 1] > o[i - 1]:
            out.append({"name": "Hanging Man", "direction": "BEARISH", "breakout": l[i], "invalidation": h[i], "raw_conf": 0.65})

    # 3. Shooting Star & Inverted Hammer
    if upper_wick >= 2.0 * max(body, rng * 0.05) and lower_wick <= body * 0.6:
        if c[i - 1] > o[i - 1]:
            out.append({"name": "Shooting Star", "direction": "BEARISH", "breakout": l[i], "invalidation": h[i], "raw_conf": 0.68})
        elif c[i - 1] < o[i - 1]:
            out.append({"name": "Inverted Hammer", "direction": "BULLISH", "breakout": h[i], "invalidation": l[i], "raw_conf": 0.65})

    # 4b. Bullish & Bearish Harami
    if c[i - 1] < o[i - 1] and c[i] > o[i] and o[i] >= c[i - 1] and c[i] <= o[i - 1] and body < prev_body:
        out.append({"name": "Bullish Harami", "direction": "BULLISH", "breakout": o[i - 1], "invalidation": l[i - 1], "raw_conf": 0.64})
    if c[i - 1] > o[i - 1] and c[i] < o[i] and o[i] <= c[i - 1] and c[i] >= o[i - 1] and body < prev_body:
        out.append({"name": "Bearish Harami", "direction": "BEARISH", "breakout": o[i - 1], "invalidation": h[i - 1], "raw_conf": 0.64})

    # 4. Bullish Engulfing
    if c[i - 1] < o[i - 1] and c[i] > o[i] and o[i] <= c[i - 1] and c[i] >= o[i - 1] and body > prev_body:
        out.append({"name": "Bullish Engulfing", "direction": "BULLISH", "breakout": h[i], "invalidation": min(l[i], l[i - 1]), "raw_conf": 0.72})

    # 5. Bearish Engulfing
    if c[i - 1] > o[i - 1] and c[i] < o[i] and o[i] >= c[i - 1] and c[i] <= o[i - 1] and body > prev_body:
        out.append({"name": "Bearish Engulfing", "direction": "BEARISH", "breakout": l[i], "invalidation": max(h[i], h[i - 1]), "raw_conf": 0.72})

    # 6. Piercing Pattern
    mid_prev = (o[i - 1] + c[i - 1]) / 2.0
    if c[i - 1] < o[i - 1] and c[i] > o[i] and o[i] < l[i - 1] and c[i] > mid_prev and c[i] < o[i - 1]:
        out.append({"name": "Piercing Pattern", "direction": "BULLISH", "breakout": o[i - 1], "invalidation": l[i], "raw_conf": 0.67})

    # 7. Dark Cloud Cover
    if c[i - 1] > o[i - 1] and c[i] < o[i] and o[i] > h[i - 1] and c[i] < mid_prev and c[i] > o[i - 1]:
        out.append({"name": "Dark Cloud Cover", "direction": "BEARISH", "breakout": o[i - 1], "invalidation": h[i], "raw_conf": 0.67})

    # 8. Morning Star (3-candle)
    if (
        c[i - 2] < o[i - 2]
        and abs(c[i - 1] - o[i - 1]) < abs(c[i - 2] - o[i - 2]) * 0.45
        and c[i] > o[i]
        and c[i] > (o[i - 2] + c[i - 2]) / 2.0
    ):
        out.append({"name": "Morning Star", "direction": "BULLISH", "breakout": h[i], "invalidation": min(l[i - 1], l[i]), "raw_conf": 0.74})

    # 9. Evening Star (3-candle)
    if (
        c[i - 2] > o[i - 2]
        and abs(c[i - 1] - o[i - 1]) < abs(c[i - 2] - o[i - 2]) * 0.45
        and c[i] < o[i]
        and c[i] < (o[i - 2] + c[i - 2]) / 2.0
    ):
        out.append({"name": "Evening Star", "direction": "BEARISH", "breakout": l[i], "invalidation": max(h[i - 1], h[i]), "raw_conf": 0.74})

    # 10. Three White Soldiers
    if (
        c[i - 2] > o[i - 2] and c[i - 1] > o[i - 1] and c[i] > o[i]
        and c[i] > c[i - 1] > c[i - 2]
        and o[i] >= o[i - 1] and o[i - 1] >= o[i - 2]
    ):
        out.append({"name": "Three White Soldiers", "direction": "BULLISH", "breakout": h[i], "invalidation": l[i - 2], "raw_conf": 0.73})

    # 11. Three Black Crows
    if (
        c[i - 2] < o[i - 2] and c[i - 1] < o[i - 1] and c[i] < o[i]
        and c[i] < c[i - 1] < c[i - 2]
        and o[i] <= o[i - 1] and o[i - 1] <= o[i - 2]
    ):
        out.append({"name": "Three Black Crows", "direction": "BEARISH", "breakout": l[i], "invalidation": h[i - 2], "raw_conf": 0.73})

    return out


# ── Classical Chart Patterns (17 Patterns) ───────────────────────────────────

def detect_chart_patterns(df: pd.DataFrame) -> List[Dict[str, Any]]:
    if df is None or len(df) < 25:
        return []

    out: List[Dict[str, Any]] = []
    swings = find_swing_points(df, window=2)
    sh = swings["swing_highs"]
    sl = swings["swing_lows"]
    price = float(df["Close"].iloc[-1])

    # 1-5: Triangles & Wedges from recent 3 swing highs and 3 swing lows
    if len(sh) >= 2 and len(sl) >= 2:
        last_sh = sh[-3:] if len(sh) >= 3 else sh[-2:]
        last_sl = sl[-3:] if len(sl) >= 3 else sl[-2:]
        h_slope = _slope(last_sh)
        l_slope = _slope(last_sl)
        res_lvl = float(np.mean([p[1] for p in last_sh]))
        sup_lvl = float(np.mean([p[1] for p in last_sl]))
        flat_tol = price * 0.0008

        if abs(h_slope) <= flat_tol and l_slope > flat_tol:
            out.append({"name": "Ascending Triangle", "direction": "BULLISH", "breakout": res_lvl, "invalidation": last_sl[-1][1], "raw_conf": 0.71})
        elif abs(l_slope) <= flat_tol and h_slope < -flat_tol:
            out.append({"name": "Descending Triangle", "direction": "BEARISH", "breakout": sup_lvl, "invalidation": last_sh[-1][1], "raw_conf": 0.71})
        elif h_slope < -flat_tol and l_slope > flat_tol:
            out.append({"name": "Symmetrical Triangle", "direction": "BULLISH" if price >= (res_lvl + sup_lvl) / 2 else "BEARISH", "breakout": res_lvl if price >= (res_lvl + sup_lvl) / 2 else sup_lvl, "invalidation": sup_lvl if price >= (res_lvl + sup_lvl) / 2 else res_lvl, "raw_conf": 0.65})
        elif h_slope > flat_tol and l_slope > h_slope * 1.15:
            out.append({"name": "Rising Wedge", "direction": "BEARISH", "breakout": last_sl[-1][1], "invalidation": last_sh[-1][1], "raw_conf": 0.68})
        elif l_slope < -flat_tol and h_slope < l_slope * 1.15:
            out.append({"name": "Falling Wedge", "direction": "BULLISH", "breakout": last_sh[-1][1], "invalidation": last_sl[-1][1], "raw_conf": 0.68})

    # 6-9: Double / Triple Tops & Bottoms
    if len(sh) >= 2 and _near(sh[-1][1], sh[-2][1], 0.01) and (sh[-1][0] - sh[-2][0]) >= 3:
        neckline = float(df["Low"].iloc[sh[-2][0] : sh[-1][0] + 1].min())
        if len(sh) >= 3 and _near(sh[-2][1], sh[-3][1], 0.012):
            out.append({"name": "Triple Top", "direction": "BEARISH", "breakout": neckline, "invalidation": max(sh[-1][1], sh[-2][1], sh[-3][1]), "raw_conf": 0.74})
        else:
            out.append({"name": "Double Top", "direction": "BEARISH", "breakout": neckline, "invalidation": max(sh[-1][1], sh[-2][1]), "raw_conf": 0.70})

    if len(sl) >= 2 and _near(sl[-1][1], sl[-2][1], 0.01) and (sl[-1][0] - sl[-2][0]) >= 3:
        neckline = float(df["High"].iloc[sl[-2][0] : sl[-1][0] + 1].max())
        if len(sl) >= 3 and _near(sl[-2][1], sl[-3][1], 0.012):
            out.append({"name": "Triple Bottom", "direction": "BULLISH", "breakout": neckline, "invalidation": min(sl[-1][1], sl[-2][1], sl[-3][1]), "raw_conf": 0.74})
        else:
            out.append({"name": "Double Bottom", "direction": "BULLISH", "breakout": neckline, "invalidation": min(sl[-1][1], sl[-2][1]), "raw_conf": 0.70})

    # 10-11: Head & Shoulders / Inverse Head & Shoulders
    if len(sh) >= 3:
        ls, hd, rs = sh[-3][1], sh[-2][1], sh[-1][1]
        if hd > ls * 1.01 and hd > rs * 1.01 and _near(ls, rs, 0.025):
            neck = float(df["Low"].iloc[sh[-3][0] : sh[-1][0] + 1].min())
            out.append({"name": "Head and Shoulders", "direction": "BEARISH", "breakout": neck, "invalidation": hd, "raw_conf": 0.75})

    if len(sl) >= 3:
        ls, hd, rs = sl[-3][1], sl[-2][1], sl[-1][1]
        if hd < ls * 0.99 and hd < rs * 0.99 and _near(ls, rs, 0.025):
            neck = float(df["High"].iloc[sl[-3][0] : sl[-1][0] + 1].max())
            out.append({"name": "Inverse Head and Shoulders", "direction": "BULLISH", "breakout": neck, "invalidation": hd, "raw_conf": 0.75})

    # 12-15: Bull/Bear Flags & Pennants (strong impulse pole followed by tight consolidation)
    if len(df) >= 20:
        pole_start = float(df["Close"].iloc[-18])
        pole_mid = float(df["Close"].iloc[-8])
        cons_hi = float(df["High"].iloc[-8:-1].max())
        cons_lo = float(df["Low"].iloc[-8:-1].min())
        pole_ret = (pole_mid - pole_start) / max(pole_start, 1e-6)
        cons_range = (cons_hi - cons_lo) / max(pole_mid, 1e-6)

        if pole_ret >= 0.025 and cons_range <= 0.025:
            first_half = float(df["High"].iloc[-8:-4].max() - df["Low"].iloc[-8:-4].min())
            second_half = float(df["High"].iloc[-4:].max() - df["Low"].iloc[-4:].min())
            if second_half < first_half * 0.85:
                out.append({"name": "Bull Pennant", "direction": "BULLISH", "breakout": cons_hi, "invalidation": cons_lo, "raw_conf": 0.72})
            else:
                out.append({"name": "Bull Flag", "direction": "BULLISH", "breakout": cons_hi, "invalidation": cons_lo, "raw_conf": 0.72})
        elif pole_ret <= -0.025 and cons_range <= 0.025:
            first_half = float(df["High"].iloc[-8:-4].max() - df["Low"].iloc[-8:-4].min())
            second_half = float(df["High"].iloc[-4:].max() - df["Low"].iloc[-4:].min())
            if second_half < first_half * 0.85:
                out.append({"name": "Bear Pennant", "direction": "BEARISH", "breakout": cons_lo, "invalidation": cons_hi, "raw_conf": 0.72})
            else:
                out.append({"name": "Bear Flag", "direction": "BEARISH", "breakout": cons_lo, "invalidation": cons_hi, "raw_conf": 0.72})

    # 16-17: Rectangle Breakout & Support/Resistance Breakout
    box_hi = float(df["High"].iloc[-21:-1].max())
    box_lo = float(df["Low"].iloc[-21:-1].min())
    box_pct = (box_hi - box_lo) / max(box_lo, 1e-6)
    if box_pct <= 0.04 and price > box_hi:
        out.append({"name": "Rectangle Breakout", "direction": "BULLISH", "breakout": box_hi, "invalidation": box_lo, "raw_conf": 0.70})
    elif box_pct <= 0.04 and price < box_lo:
        out.append({"name": "Rectangle Breakout", "direction": "BEARISH", "breakout": box_lo, "invalidation": box_hi, "raw_conf": 0.70})
    elif price > box_hi:
        out.append({"name": "Support and Resistance Breakout", "direction": "BULLISH", "breakout": box_hi, "invalidation": (box_hi + box_lo) / 2.0, "raw_conf": 0.69})
    elif price < box_lo:
        out.append({"name": "Support and Resistance Breakout", "direction": "BEARISH", "breakout": box_lo, "invalidation": (box_hi + box_lo) / 2.0, "raw_conf": 0.69})

    # 18-20: Cup and Handle, Rounding Bottom, Channel Breakout
    if len(df) >= 35:
        cup_left = float(df["High"].iloc[-35:-25].max())
        cup_mid_min = float(df["Low"].iloc[-25:-10].min())
        cup_right = float(df["High"].iloc[-10:-3].max())
        handle_low = float(df["Low"].iloc[-5:].min())
        cup_depth = (cup_left - cup_mid_min) / max(cup_left, 1e-6)
        if cup_depth >= 0.04 and _near(cup_left, cup_right, 0.025) and handle_low > (cup_mid_min + cup_left) / 2.0:
            rim = max(cup_left, cup_right)
            out.append({"name": "Cup and Handle", "direction": "BULLISH", "breakout": rim, "invalidation": handle_low, "raw_conf": 0.72})

        r_first = float(df["Close"].iloc[-30:-20].mean())
        r_mid = float(df["Close"].iloc[-20:-10].mean())
        r_last = float(df["Close"].iloc[-10:].mean())
        if r_mid < r_first * 0.985 and r_last > r_mid * 1.015 and price >= r_last:
            out.append({"name": "Rounding Bottom", "direction": "BULLISH", "breakout": max(r_first, float(df["High"].iloc[-15:].max())), "invalidation": float(df["Low"].iloc[-20:-5].min()), "raw_conf": 0.69})

    if len(sh) >= 3 and len(sl) >= 3:
        hs = _slope(sh[-3:])
        ls = _slope(sl[-3:])
        if abs(hs) > price * 0.0003 and abs(ls) > price * 0.0003 and (hs * ls > 0) and abs(hs - ls) <= price * 0.0015:
            ch_hi = float(df["High"].iloc[-15:-1].max())
            ch_lo = float(df["Low"].iloc[-15:-1].min())
            if price > ch_hi:
                out.append({"name": "Channel Breakout", "direction": "BULLISH", "breakout": ch_hi, "invalidation": ch_lo, "raw_conf": 0.70})
            elif price < ch_lo:
                out.append({"name": "Channel Breakout", "direction": "BEARISH", "breakout": ch_lo, "invalidation": ch_hi, "raw_conf": 0.70})

    return out


# ── Price-Action Market Structure / SMC Interpretation ───────────────────────

def detect_market_structure(df: pd.DataFrame) -> Dict[str, Any]:
    """
    Price-action interpretations of market structure (BOS, CHoCH, FVGs, order-block
    candidates, liquidity sweeps, equal highs/lows, S/R zones, breakout/retest).
    Note: These are technical price-action structures, not proof of institutional intent.
    """
    if df is None or len(df) < 15:
        return {}

    swings = find_swing_points(df, window=2)
    sh = swings["swing_highs"]
    sl = swings["swing_lows"]
    close = df["Close"].values.astype(float)
    high = df["High"].values.astype(float)
    low = df["Low"].values.astype(float)
    open_ = df["Open"].values.astype(float)
    last_close = float(close[-1])

    last_sh = sh[-1][1] if sh else float(np.max(high[:-1]))
    last_sl = sl[-1][1] if sl else float(np.min(low[:-1]))

    bos = None
    choch = None
    if len(sh) >= 2 and last_close > sh[-1][1]:
        bos = "BULLISH_BOS" if sh[-1][1] >= sh[-2][1] else "BULLISH_CHOCH"
        if bos == "BULLISH_CHOCH":
            choch = "BULLISH_CHOCH"
            bos = None
    elif len(sl) >= 2 and last_close < sl[-1][1]:
        bos = "BEARISH_BOS" if sl[-1][1] <= sl[-2][1] else "BEARISH_CHOCH"
        if bos == "BEARISH_CHOCH":
            choch = "BEARISH_CHOCH"
            bos = None

    # Equal Highs / Equal Lows
    equal_highs = [round(sh[k][1], 2) for k in range(1, len(sh)) if _near(sh[k][1], sh[k - 1][1], 0.004)]
    equal_lows = [round(sl[k][1], 2) for k in range(1, len(sl)) if _near(sl[k][1], sl[k - 1][1], 0.004)]

    # Fair Value Gaps (last 20 bars)
    fvgs: List[Dict[str, Any]] = []
    start_idx = max(2, len(df) - 20)
    for k in range(start_idx, len(df)):
        if low[k] > high[k - 2]:
            fvgs.append({"type": "BULLISH_FVG", "low": round(float(high[k - 2]), 2), "high": round(float(low[k]), 2)})
        elif high[k] < low[k - 2]:
            fvgs.append({"type": "BEARISH_FVG", "low": round(float(high[k]), 2), "high": round(float(low[k - 2]), 2)})

    # Order-Block Candidates (last opposing candle before >= 1.5*ATR impulse)
    atr_s = calc_atr(df, 14).fillna(0.0).values
    ob_candidates: List[Dict[str, Any]] = []
    for k in range(max(1, len(df) - 20), len(df) - 1):
        move = close[k + 1] - open_[k + 1]
        if atr_s[k + 1] > 0 and move > atr_s[k + 1] * 1.4 and close[k] < open_[k]:
            ob_candidates.append({"type": "BULLISH_OB_CANDIDATE", "low": round(float(low[k]), 2), "high": round(float(high[k]), 2)})
        elif atr_s[k + 1] > 0 and move < -atr_s[k + 1] * 1.4 and close[k] > open_[k]:
            ob_candidates.append({"type": "BEARISH_OB_CANDIDATE", "low": round(float(low[k]), 2), "high": round(float(high[k]), 2)})

    # Liquidity Sweeps on latest bar
    liquidity_sweep = None
    if high[-1] > last_sh and last_close < last_sh:
        liquidity_sweep = "BEARISH_SWEEP_ABOVE_HIGH"
    elif low[-1] < last_sl and last_close > last_sl:
        liquidity_sweep = "BULLISH_SWEEP_BELOW_LOW"

    # Breakout & Retest structure
    retest = None
    if len(df) >= 5:
        if close[-3] > last_sh and low[-1] <= last_sh * 1.003 and last_close > last_sh:
            retest = "BULLISH_BREAKOUT_RETEST"
        elif close[-3] < last_sl and high[-1] >= last_sl * 0.997 and last_close < last_sl:
            retest = "BEARISH_BREAKOUT_RETEST"

    return {
        "swing_highs": [round(p[1], 2) for p in sh[-5:]],
        "swing_lows": [round(p[1], 2) for p in sl[-5:]],
        "break_of_structure": bos,
        "change_of_character": choch,
        "equal_highs": equal_highs[-3:],
        "equal_lows": equal_lows[-3:],
        "fair_value_gaps": fvgs[-4:],
        "order_block_candidates": ob_candidates[-4:],
        "liquidity_sweep": liquidity_sweep,
        "breakout_retest": retest,
        "support_zone": round(last_sl, 2),
        "resistance_zone": round(last_sh, 2),
        "interpretation_note": "Price-action structure interpretation only; not proof of institutional orders.",
    }


# ── Pattern Validation & Historical Comparable Calibration ───────────────────

def _measure_historical_breakout_rate(df: pd.DataFrame, direction: str, horizon: int = 8) -> Tuple[Optional[float], int]:
    """Empirical win rate on comparable prior bars in the series (strictly non-overlapping past data)."""
    if len(df) < 40 or direction not in ("BULLISH", "BEARISH"):
        return None, 0
    close = df["Close"].values.astype(float)
    wins = 0
    samples = 0
    step = max(3, horizon // 2)
    for k in range(20, len(df) - horizon - 1, step):
        prior_hi = float(np.max(df["High"].iloc[k - 15 : k]))
        prior_lo = float(np.min(df["Low"].iloc[k - 15 : k]))
        if direction == "BULLISH" and close[k] > prior_hi:
            samples += 1
            if float(np.max(close[k + 1 : k + horizon + 1])) > close[k] * 1.005:
                wins += 1
        elif direction == "BEARISH" and close[k] < prior_lo:
            samples += 1
            if float(np.min(close[k + 1 : k + horizon + 1])) < close[k] * 0.995:
                wins += 1
    if samples == 0:
        return None, 0
    return round((wins / samples) * 100.0, 1), samples


def validate_and_enrich_patterns(
    raw_patterns: List[Dict[str, Any]],
    df: pd.DataFrame,
    timeframe: str,
) -> List[Dict[str, Any]]:
    if not raw_patterns or df is None or df.empty:
        return []

    price = float(df["Close"].iloc[-1])
    vol = float(df["Volume"].iloc[-1])
    avg_vol = float(calc_sma(df["Volume"], 20).iloc[-1] or vol or 1.0)
    vol_ratio = round(vol / avg_vol, 2) if avg_vol > 0 else 1.0
    vol_confirmed = vol_ratio >= 1.25
    atr_val = float(calc_atr(df, 14).iloc[-1] or price * 0.01)

    enriched: List[Dict[str, Any]] = []
    for p in raw_patterns:
        direction = p["direction"]
        brk = round(float(p["breakout"]), 2)
        inv = round(float(p["invalidation"]), 2)

        if direction == "BULLISH":
            confirmed = price >= brk and vol_confirmed
            invalidated = price <= inv
            near_brk = (brk - price) <= atr_val * 1.5
            status = "INVALIDATED" if invalidated else ("CONFIRMED" if confirmed else ("FORMING" if near_brk else "POTENTIAL"))
            entry = round(max(price, brk), 2)
            sl = round(min(inv, entry - atr_val * 1.2), 2)
            risk = max(entry - sl, atr_val * 0.5)
            targets = [round(entry + risk * 1.8, 2), round(entry + risk * 3.0, 2)]
        elif direction == "BEARISH":
            confirmed = price <= brk and vol_confirmed
            invalidated = price >= inv
            near_brk = (price - brk) <= atr_val * 1.5
            status = "INVALIDATED" if invalidated else ("CONFIRMED" if confirmed else ("FORMING" if near_brk else "POTENTIAL"))
            entry = round(min(price, brk), 2)
            sl = round(max(inv, entry + atr_val * 1.2), 2)
            risk = max(sl - entry, atr_val * 0.5)
            targets = [round(entry - risk * 1.8, 2), round(entry - risk * 3.0, 2)]
        else:
            status = "FORMING"
            entry = round(price, 2)
            sl = round(inv, 2)
            targets = [round(brk, 2)]

        hist_rate, hist_samples = _measure_historical_breakout_rate(df, direction)
        raw_conf = float(p.get("raw_conf", 0.6))
        if status == "CONFIRMED":
            cal_conf = min(0.88, raw_conf + 0.08)
        elif status == "INVALIDATED":
            cal_conf = 0.10
        else:
            cal_conf = max(0.35, raw_conf - 0.12)

        if hist_rate is not None and hist_samples >= 5:
            cal_conf = round(0.6 * cal_conf + 0.4 * (hist_rate / 100.0), 3)

        uncertainty = "LOW" if (status == "CONFIRMED" and hist_samples >= 5) else ("HIGH" if status != "CONFIRMED" else "MEDIUM")

        enriched.append({
            "pattern_type": p["name"],
            "direction": direction,
            "timeframe": timeframe,
            "confirmation_status": status,
            "breakout_level": brk,
            "invalidation_level": inv,
            "volume_confirmation": vol_confirmed,
            "volume_ratio": vol_ratio,
            "entry_candidate": entry,
            "stop_loss_candidate": sl,
            "target_levels": targets,
            "historical_win_rate": hist_rate,
            "historical_samples": hist_samples,
            "confidence_calibrated": round(cal_conf * 100.0, 1),
            "uncertainty": uncertainty,
            "requires_trend_and_risk_check": True,
        })

    return enriched


def analyze_patterns_on_df(df: pd.DataFrame, timeframe: str = "5m") -> Dict[str, Any]:
    chart_raw = detect_chart_patterns(df)
    candle_raw = detect_candlestick_patterns(df)
    structure = detect_market_structure(df)

    chart_patterns = validate_and_enrich_patterns(chart_raw, df, timeframe)
    candle_patterns = validate_and_enrich_patterns(candle_raw, df, timeframe)

    return {
        "timeframe": timeframe,
        "chart_patterns": chart_patterns,
        "candlestick_patterns": candle_patterns,
        "market_structure": structure,
        "confirmed_count": sum(1 for p in chart_patterns + candle_patterns if p["confirmation_status"] == "CONFIRMED"),
        "detected_at": datetime.utcnow().isoformat(),
    }


async def persist_pattern_detections(symbol: str, analysis: Dict[str, Any]):
    try:
        db = get_db()
        await db.pattern_detections.insert_one({
            "symbol": symbol.upper(),
            "timeframe": analysis["timeframe"],
            "chart_patterns": analysis["chart_patterns"],
            "candlestick_patterns": analysis["candlestick_patterns"],
            "market_structure": analysis["market_structure"],
            "confirmed_count": analysis["confirmed_count"],
            "detected_at": datetime.utcnow(),
        })
    except Exception:
        pass


@router.get("/patterns/{symbol}")
async def get_symbol_patterns(
    symbol: str,
    timeframe: str = Query("5m", pattern="^(1m|3m|5m|15m|30m|1h|1d)$"),
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    lookback = 365 if timeframe == "1d" else (30 if timeframe == "1h" else 5)
    df, meta = await fetch_candles(symbol, timeframe=timeframe, lookback_days=lookback, user_id=user_id)
    if df is None or len(df) < 15:
        raise HTTPException(status_code=404, detail=f"Insufficient candle data for {symbol.upper()} ({timeframe})")
    analysis = analyze_patterns_on_df(df, timeframe=timeframe)
    await persist_pattern_detections(symbol.upper(), analysis)
    return {"symbol": symbol.upper(), "source": meta.get("source"), **analysis}
