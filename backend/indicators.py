from typing import Dict, Any, Optional, List
import numpy as np
import pandas as pd


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def sma(series: pd.Series, period: int) -> pd.Series:
    return series.rolling(window=period).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1.0 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1.0 / period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    out = 100.0 - (100.0 / (1.0 + rs))
    return out.fillna(100.0).where(loss == 0, out).fillna(50.0)


def macd(series: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> Dict[str, pd.Series]:
    macd_line = ema(series, fast) - ema(series, slow)
    signal_line = ema(macd_line, signal)
    histogram = macd_line - signal_line
    return {"macd": macd_line, "signal": signal_line, "histogram": histogram}


def vwap(df: pd.DataFrame) -> pd.Series:
    tp = (df["High"] + df["Low"] + df["Close"]) / 3.0
    vol = df["Volume"].replace(0, np.nan)
    if isinstance(df.index, pd.DatetimeIndex):
        dates = df.index.date
        cum_tp_v = (tp * df["Volume"]).groupby(dates).cumsum()
        cum_v = df["Volume"].groupby(dates).cumsum().replace(0, np.nan)
        return (cum_tp_v / cum_v).fillna(df["Close"])
    cum_tp_v = (tp * df["Volume"]).cumsum()
    cum_v = vol.cumsum()
    return (cum_tp_v / cum_v).fillna(df["Close"])


def bollinger_bands(series: pd.Series, period: int = 20, std_mult: float = 2.0) -> Dict[str, pd.Series]:
    mid = sma(series, period)
    std = series.rolling(window=period).std()
    upper = mid + std_mult * std
    lower = mid - std_mult * std
    width = ((upper - lower) / mid.replace(0, np.nan)).fillna(0.0)
    pct_b = ((series - lower) / (upper - lower).replace(0, np.nan)).fillna(0.5)
    return {"upper": upper, "middle": mid, "lower": lower, "width": width, "pct_b": pct_b}


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high, low, close = df["High"], df["Low"], df["Close"]
    tr = pd.concat(
        [high - low, (high - close.shift()).abs(), (low - close.shift()).abs()],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False).mean()


def supertrend(df: pd.DataFrame, period: int = 10, multiplier: float = 3.0) -> Dict[str, pd.Series]:
    hl2 = (df["High"] + df["Low"]) / 2.0
    atr_s = atr(df, period).fillna(0.0)
    upper = hl2 + multiplier * atr_s
    lower = hl2 - multiplier * atr_s

    final_upper = upper.copy()
    final_lower = lower.copy()
    direction = pd.Series(1, index=df.index, dtype=int)
    st_line = pd.Series(0.0, index=df.index, dtype=float)

    close = df["Close"]
    for i in range(1, len(df)):
        if upper.iloc[i] < final_upper.iloc[i - 1] or close.iloc[i - 1] > final_upper.iloc[i - 1]:
            final_upper.iloc[i] = upper.iloc[i]
        else:
            final_upper.iloc[i] = final_upper.iloc[i - 1]

        if lower.iloc[i] > final_lower.iloc[i - 1] or close.iloc[i - 1] < final_lower.iloc[i - 1]:
            final_lower.iloc[i] = lower.iloc[i]
        else:
            final_lower.iloc[i] = final_lower.iloc[i - 1]

        prev_dir = direction.iloc[i - 1]
        if prev_dir == 1:
            direction.iloc[i] = -1 if close.iloc[i] < final_lower.iloc[i] else 1
        else:
            direction.iloc[i] = 1 if close.iloc[i] > final_upper.iloc[i] else -1

        st_line.iloc[i] = final_lower.iloc[i] if direction.iloc[i] == 1 else final_upper.iloc[i]

    if len(df) > 0:
        st_line.iloc[0] = final_lower.iloc[0] if direction.iloc[0] == 1 else final_upper.iloc[0]

    return {"direction": direction, "line": st_line}


def adx(df: pd.DataFrame, period: int = 14) -> Dict[str, pd.Series]:
    high, low, close = df["High"], df["Low"], df["Close"]
    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)

    atr_s = atr(df, period).replace(0, np.nan)
    plus_di = 100.0 * (plus_dm.ewm(alpha=1.0 / period, adjust=False).mean() / atr_s)
    minus_di = 100.0 * (minus_dm.ewm(alpha=1.0 / period, adjust=False).mean() / atr_s)

    dx = 100.0 * ((plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan))
    adx_s = dx.ewm(alpha=1.0 / period, adjust=False).mean()
    return {
        "adx": adx_s.fillna(0.0),
        "plus_di": plus_di.fillna(0.0),
        "minus_di": minus_di.fillna(0.0),
    }


def stochastic_rsi(
    series: pd.Series,
    rsi_period: int = 14,
    stoch_period: int = 14,
    k_smooth: int = 3,
    d_smooth: int = 3,
) -> Dict[str, pd.Series]:
    r = rsi(series, rsi_period)
    lo = r.rolling(stoch_period).min()
    hi = r.rolling(stoch_period).max()
    raw = ((r - lo) / (hi - lo).replace(0, np.nan)) * 100.0
    k = raw.rolling(k_smooth).mean().fillna(50.0)
    d = k.rolling(d_smooth).mean().fillna(50.0)
    return {"k": k, "d": d}


def obv(df: pd.DataFrame) -> pd.Series:
    direction = np.sign(df["Close"].diff().fillna(0.0))
    return (direction * df["Volume"]).cumsum()


def mfi(df: pd.DataFrame, period: int = 14) -> pd.Series:
    tp = (df["High"] + df["Low"] + df["Close"]) / 3.0
    mf = tp * df["Volume"]
    delta = tp.diff()
    pos_mf = mf.where(delta > 0, 0.0).rolling(period).sum()
    neg_mf = mf.where(delta < 0, 0.0).rolling(period).sum()
    mfr = pos_mf / neg_mf.replace(0, np.nan)
    out = 100.0 - (100.0 / (1.0 + mfr))
    return out.fillna(50.0)


def cci(df: pd.DataFrame, period: int = 20) -> pd.Series:
    tp = (df["High"] + df["Low"] + df["Close"]) / 3.0
    tp_sma = tp.rolling(period).mean()
    mad = (tp - tp_sma).abs().rolling(period).mean().replace(0, np.nan)
    return ((tp - tp_sma) / (0.015 * mad)).fillna(0.0)


def rate_of_change(series: pd.Series, period: int = 12) -> pd.Series:
    prev = series.shift(period).replace(0, np.nan)
    return (((series - prev) / prev) * 100.0).fillna(0.0)


def historical_volatility(series: pd.Series, period: int = 20, annualize: int = 252) -> pd.Series:
    log_ret = np.log(series / series.shift(1).replace(0, np.nan))
    hv = log_ret.rolling(window=period).std() * np.sqrt(annualize) * 100.0
    return hv.fillna(0.0)


def relative_strength(asset_close: pd.Series, benchmark_close: Optional[pd.Series], period: int = 20) -> float:
    if benchmark_close is None or len(asset_close) < period + 1 or len(benchmark_close) < period + 1:
        return 1.0
    a_ret = float(asset_close.iloc[-1] / asset_close.iloc[-period - 1]) if asset_close.iloc[-period - 1] > 0 else 1.0
    b_ret = float(benchmark_close.iloc[-1] / benchmark_close.iloc[-period - 1]) if benchmark_close.iloc[-period - 1] > 0 else 1.0
    return round(a_ret / max(b_ret, 1e-6), 4)


def fibonacci_levels(high_price: float, low_price: float, trend: str = "UP") -> Dict[str, float]:
    diff = max(0.0, high_price - low_price)
    if trend == "UP":
        return {
            "0.236": round(high_price - 0.236 * diff, 2),
            "0.382": round(high_price - 0.382 * diff, 2),
            "0.500": round(high_price - 0.500 * diff, 2),
            "0.618": round(high_price - 0.618 * diff, 2),
            "0.786": round(high_price - 0.786 * diff, 2),
            "ext_1.272": round(high_price + 0.272 * diff, 2),
            "ext_1.618": round(high_price + 0.618 * diff, 2),
        }
    return {
        "0.236": round(low_price + 0.236 * diff, 2),
        "0.382": round(low_price + 0.382 * diff, 2),
        "0.500": round(low_price + 0.500 * diff, 2),
        "0.618": round(low_price + 0.618 * diff, 2),
        "0.786": round(low_price + 0.786 * diff, 2),
        "ext_1.272": round(low_price - 0.272 * diff, 2),
        "ext_1.618": round(low_price - 0.618 * diff, 2),
    }


def _safe_last(series: pd.Series, default: float = 0.0) -> float:
    if series is None or len(series) == 0:
        return default
    val = series.iloc[-1]
    return float(val) if pd.notna(val) else default


def compute_all_indicators(df: pd.DataFrame, benchmark_close: Optional[pd.Series] = None) -> Dict[str, Any]:
    """Single-pass calculation of all Phase 4 technical indicators."""
    if df is None or len(df) < 5:
        raise ValueError("Insufficient candles to compute technical indicators")

    close = df["Close"].astype(float)
    volume = df["Volume"].astype(float)

    ema_vals = {f"ema_{p}": round(_safe_last(ema(close, p), float(close.iloc[-1])), 2) for p in (9, 20, 21, 50, 100, 200)}
    sma_vals = {f"sma_{p}": round(_safe_last(sma(close, p), float(close.iloc[-1])), 2) for p in (20, 50, 100, 200)}

    rsi_s = rsi(close, 14)
    macd_d = macd(close)
    vwap_s = vwap(df)
    bb_d = bollinger_bands(close)
    atr_s = atr(df, 14)
    st_d = supertrend(df, 10, 3.0)
    adx_d = adx(df, 14)
    srsi_d = stochastic_rsi(close)
    obv_s = obv(df)
    obv_ema = ema(obv_s, 10)
    mfi_s = mfi(df, 14)
    cci_s = cci(df, 20)
    roc_s = rate_of_change(close, 12)
    hv_s = historical_volatility(close, 20)
    vol_sma20 = sma(volume, 20)

    price = round(float(close.iloc[-1]), 2)
    cur_vol = float(volume.iloc[-1])
    avg_vol = _safe_last(vol_sma20, cur_vol or 1.0)
    vol_ratio = round(cur_vol / avg_vol, 2) if avg_vol > 0 else 1.0

    lookback = min(len(df), 50)
    swing_high = float(df["High"].iloc[-lookback:].max())
    swing_low = float(df["Low"].iloc[-lookback:].min())
    sr_lb = min(len(df), 20)
    support_lvl = float(df["Low"].iloc[-sr_lb:].min())
    resistance_lvl = float(df["High"].iloc[-sr_lb:].max())
    fib_trend = "UP" if price >= ema_vals["ema_50"] else "DOWN"

    return {
        "price": price,
        **ema_vals,
        **sma_vals,
        "rsi": round(_safe_last(rsi_s, 50.0), 2),
        "macd": round(_safe_last(macd_d["macd"]), 4),
        "macd_signal": round(_safe_last(macd_d["signal"]), 4),
        "macd_hist": round(_safe_last(macd_d["histogram"]), 4),
        "macd_hist_prev": round(float(macd_d["histogram"].iloc[-2]), 4) if len(df) > 1 else 0.0,
        "roc": round(_safe_last(roc_s, 0.0), 2),
        "vwap": round(_safe_last(vwap_s, price), 2),
        "bb_upper": round(_safe_last(bb_d["upper"], price), 2),
        "bb_middle": round(_safe_last(bb_d["middle"], price), 2),
        "bb_lower": round(_safe_last(bb_d["lower"], price), 2),
        "bb_width": round(_safe_last(bb_d["width"], 0.0), 4),
        "bb_pct_b": round(_safe_last(bb_d["pct_b"], 0.5), 4),
        "atr": round(_safe_last(atr_s, price * 0.01), 2),
        "atr_pct": round((_safe_last(atr_s, 0.0) / price) * 100.0, 2) if price > 0 else 0.0,
        "hist_volatility": round(_safe_last(hv_s, 0.0), 2),
        "supertrend": int(_safe_last(st_d["direction"], 0)),
        "supertrend_line": round(_safe_last(st_d["line"], price), 2),
        "adx": round(_safe_last(adx_d["adx"], 0.0), 2),
        "plus_di": round(_safe_last(adx_d["plus_di"], 0.0), 2),
        "minus_di": round(_safe_last(adx_d["minus_di"], 0.0), 2),
        "stoch_rsi_k": round(_safe_last(srsi_d["k"], 50.0), 2),
        "stoch_rsi_d": round(_safe_last(srsi_d["d"], 50.0), 2),
        "obv": round(_safe_last(obv_s, 0.0), 2),
        "obv_rising": bool(_safe_last(obv_s) > _safe_last(obv_ema)),
        "mfi": round(_safe_last(mfi_s, 50.0), 2),
        "cci": round(_safe_last(cci_s, 0.0), 2),
        "volume": int(cur_vol),
        "avg_volume_20": int(avg_vol),
        "volume_ratio": vol_ratio,
        "relative_volume": vol_ratio,
        "support": round(support_lvl, 2),
        "resistance": round(resistance_lvl, 2),
        "relative_strength": relative_strength(close, benchmark_close),
        "fibonacci": fibonacci_levels(swing_high, swing_low, trend=fib_trend),
        "swing_high": round(swing_high, 2),
        "swing_low": round(swing_low, 2),
    }


def _classify_tf_bias(ind: Dict[str, Any]) -> str:
    bull = 0
    bear = 0
    if ind["price"] > ind["ema_20"]:
        bull += 1
    else:
        bear += 1
    if ind["ema_20"] > ind["ema_50"]:
        bull += 1
    else:
        bear += 1
    if ind["supertrend"] == 1:
        bull += 1
    elif ind["supertrend"] == -1:
        bear += 1
    if ind["macd_hist"] > 0:
        bull += 1
    else:
        bear += 1
    if bull >= 3:
        return "BULLISH"
    if bear >= 3:
        return "BEARISH"
    return "NEUTRAL"


def analyze_multi_timeframe(frames: Dict[str, pd.DataFrame]) -> Dict[str, Any]:
    """
    Analyze 1m, 5m, 15m, 30m, 1h, 1d candles.
    Higher timeframes (1d, 1h, 30m) govern overall trend; lower timeframes (15m, 5m, 1m) govern entry timing.
    Explicitly detects and explains conflicts instead of blending opposing timeframes blindly.
    """
    tf_order = ["1m", "5m", "15m", "30m", "1h", "1d"]
    per_tf: Dict[str, Any] = {}

    for tf in tf_order:
        df = frames.get(tf)
        if df is not None and len(df) >= 20:
            ind = compute_all_indicators(df)
            per_tf[tf] = {"bias": _classify_tf_bias(ind), "indicators": ind}

    higher_tfs = [per_tf[t]["bias"] for t in ("1d", "1h", "30m") if t in per_tf]
    lower_tfs = [per_tf[t]["bias"] for t in ("15m", "5m", "1m") if t in per_tf]

    def _majority(biases: List[str]) -> str:
        if not biases:
            return "NEUTRAL"
        b = biases.count("BULLISH")
        s = biases.count("BEARISH")
        if b > s and b >= (len(biases) + 1) // 2:
            return "BULLISH"
        if s > b and s >= (len(biases) + 1) // 2:
            return "BEARISH"
        return "NEUTRAL"

    htf_trend = _majority(higher_tfs)
    ltf_entry = _majority(lower_tfs)

    conflicts: List[str] = []
    if htf_trend in ("BULLISH", "BEARISH") and ltf_entry in ("BULLISH", "BEARISH") and htf_trend != ltf_entry:
        conflicts.append(
            f"CONFLICT: Higher timeframes (30m/1h/1d) are {htf_trend} while lower timeframes (1m/5m/15m) show {ltf_entry} counter-move."
        )
    if "1d" in per_tf and "1h" in per_tf and per_tf["1d"]["bias"] != per_tf["1h"]["bias"]:
        if per_tf["1d"]["bias"] != "NEUTRAL" and per_tf["1h"]["bias"] != "NEUTRAL":
            conflicts.append(
                f"CONFLICT: Daily trend ({per_tf['1d']['bias']}) diverges from 1h trend ({per_tf['1h']['bias']})."
            )

    aligned = (htf_trend == ltf_entry and htf_trend != "NEUTRAL" and len(conflicts) == 0)
    return {
        "timeframes": per_tf,
        "higher_timeframe_trend": htf_trend,
        "lower_timeframe_entry": ltf_entry,
        "aligned": aligned,
        "conflict_detected": len(conflicts) > 0,
        "conflicts": conflicts,
    }
