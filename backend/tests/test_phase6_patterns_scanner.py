import os
import sys
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import patterns
import scanner


def _df_from_ohlcv(rows):
    idx = pd.date_range(end=datetime.utcnow(), periods=len(rows), freq="5min")
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=idx)


def test_candlestick_and_validation_enrichment():
    # Build 20 bars ending with a strong Bullish Engulfing on high volume
    rows = [[100.0, 101.0, 99.0, 100.0, 10000.0] for _ in range(18)]
    rows.append([100.0, 100.5, 97.5, 98.0, 12000.0])       # Red candle
    rows.append([97.8, 102.5, 97.5, 102.5, 30000.0])        # Bullish engulfing closing at high on 2.8x vol
    df = _df_from_ohlcv(rows)

    res = patterns.analyze_patterns_on_df(df, timeframe="5m")
    names = [p["pattern_type"] for p in res["candlestick_patterns"]]
    assert "Bullish Engulfing" in names
    be = [p for p in res["candlestick_patterns"] if p["pattern_type"] == "Bullish Engulfing"][0]
    assert be["direction"] == "BULLISH"
    assert be["confirmation_status"] == "CONFIRMED"
    assert be["volume_confirmation"] is True
    assert be["requires_trend_and_risk_check"] is True
    assert len(be["target_levels"]) == 2


def test_chart_pattern_and_market_structure_detection():
    # Construct a clear Double Bottom + Bullish BOS + FVG sequence
    closes = [
        110, 108, 105, 102, 100, 103, 106, 108, 107, 104,
        101, 100.2, 102, 105, 107, 108, 109, 111, 113, 115,
        116, 118, 120, 121, 123, 125,
    ]
    rows = []
    for i, c in enumerate(closes):
        o = c - 0.6 if i > 11 else c + 0.5
        h = max(o, c) + 0.5
        l = min(o, c) - 0.5
        v = 35000 if i == len(closes) - 1 else 15000
        rows.append([o, h, l, c, v])
    # Inject a clean FVG on the last 3 bars
    rows[-3] = [120.0, 121.0, 119.5, 120.8, 18000]
    rows[-2] = [121.2, 123.5, 121.1, 123.2, 25000]
    rows[-1] = [123.3, 126.0, 122.5, 125.8, 40000]

    df = _df_from_ohlcv(rows)
    res = patterns.analyze_patterns_on_df(df, timeframe="15m")

    chart_names = [p["pattern_type"] for p in res["chart_patterns"]]
    assert any(n in chart_names for n in ("Double Bottom", "Support and Resistance Breakout", "Bull Flag"))
    ms = res["market_structure"]
    assert "interpretation_note" in ms
    assert len(ms["fair_value_gaps"]) >= 1


def test_scanner_returns_no_trade_when_illiquid_or_choppy():
    # Low liquidity must return NO TRADE
    rows_flat = [[100.0 + (i % 2) * 0.1, 100.3, 99.8, 100.0, 500.0] for i in range(40)]
    df_illiquid = _df_from_ohlcv(rows_flat)
    out_illiquid = scanner.scan_symbol_dataframe("LOWVOL", df_illiquid, min_liquidity_volume=10000)
    assert out_illiquid["action"] == "NO TRADE"

    # Liquid but completely choppy/flat range with no edge -> NO TRADE (never force trades)
    rows_chop = [[100.0 + ((i % 3) - 1) * 0.15, 100.4, 99.6, 100.0, 25000.0] for i in range(45)]
    df_chop = _df_from_ohlcv(rows_chop)
    out_chop = scanner.scan_symbol_dataframe("CHOPPY", df_chop, min_liquidity_volume=10000)
    assert out_chop["action"] == "NO TRADE"


def test_scanner_detects_strong_bullish_volume_breakout():
    # 50-bar uptrend culminating in high-volume resistance breakout
    rows = []
    for i in range(49):
        c = 100.0 + i * 0.4
        rows.append([c - 0.2, c + 0.4, c - 0.5, c, 20000.0])
    # Final breakout candle
    rows.append([119.5, 123.5, 119.4, 123.0, 60000.0])
    df = _df_from_ohlcv(rows)

    out = scanner.scan_symbol_dataframe(
        "RELIANCE",
        df,
        timeframe="5m",
        quote={"last_price": 123.0, "volume": 60000, "bid_ask_spread_pct": 0.05},
    )
    assert out["action"] == "BUY"
    assert out["risk_reward"] >= 1.5
    assert any(c in out["conditions"] for c in ("STRONG_BULLISH", "MOMENTUM_BREAKOUT", "UNUSUAL_VOLUME_EXPANSION"))
