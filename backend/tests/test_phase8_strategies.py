import os
import sys
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import strategies


def _make_df(rows):
    idx = pd.date_range(end=datetime.utcnow(), periods=len(rows), freq="5min")
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=idx)


def test_all_seven_strategies_have_complete_specs():
    expected_ids = {
        "TREND_FOLLOWING",
        "MOMENTUM_BREAKOUT",
        "MEAN_REVERSION",
        "PULLBACK",
        "VWAP",
        "VOLATILITY_BREAKOUT",
        "MARKET_STRUCTURE",
        "SUPERTREND",
        "RSI_MACD",
        "CHART_PATTERN",
    }
    assert expected_ids.issubset(set(strategies.STRATEGY_SPECS.keys()))
    for sid, spec in strategies.STRATEGY_SPECS.items():
        assert spec["suitable_regimes"]
        assert spec["min_risk_reward"] >= 1.5
        assert spec["stop_method"] in ("ATR_TRAILING", "SWING", "SUPERTREND")
        assert spec["entry_conditions"] and spec["exit_conditions"]


def test_trend_following_and_momentum_breakout():
    rows = []
    # Uptrend phase for Trend Following
    for i in range(60):
        step = -0.8 if (i % 4 == 3) else 2.2
        prev_c = rows[-1][3] if rows else 1000.0
        c = prev_c + step
        rows.append([prev_c, max(prev_c, c) + 1.0, min(prev_c, c) - 1.0, c, 20000.0])
    df_trend = _make_df(rows)

    tf = strategies.run_trend_following(df_trend)
    assert tf["signal"] == "BUY"
    assert tf["risk_reward"] >= 1.8

    # Consolidation box (RSI ~ 50) followed by clean high-volume resistance breakout
    box_rows = [[1040.0 + ((i % 4) - 1.5) * 2.0, 1046.0, 1036.0, 1040.0 + ((i % 4) - 1.5) * 2.0, 18000.0] for i in range(35)]
    box_rows.append([1043.0, 1056.0, 1042.5, 1055.0, 45000.0])
    df_brk = _make_df(box_rows)

    mb = strategies.run_momentum_breakout(df_brk)
    assert mb["signal"] == "BUY"
    assert mb["risk_reward"] >= 2.0


def test_mean_reversion_and_vwap_reclaim():
    # Stable range then dip below lower BB followed by bullish bounce candle
    rows = [[1000.0, 1002.0, 998.0, 1000.0, 20000.0] for _ in range(30)]
    rows.append([999.0, 999.5, 988.0, 989.0, 22000.0])
    rows.append([988.0, 989.0, 980.0, 981.0, 25000.0])
    rows.append([980.5, 986.0, 979.5, 985.5, 28000.0])  # Bullish reversal inside/near lower BB
    df = _make_df(rows)

    mr = strategies.run_mean_reversion(df)
    assert mr["signal"] in ("BUY", "HOLD")

    # VWAP reclaim test
    rows_vw = [[1000.0, 1002.0, 998.0, 999.0, 15000.0] for _ in range(25)]
    rows_vw.append([998.0, 999.5, 997.0, 998.5, 16000.0])
    rows_vw.append([998.5, 1006.0, 998.0, 1005.5, 32000.0])  # Reclaims VWAP cleanly
    df_vw = _make_df(rows_vw)
    vw = strategies.run_vwap_strategy(df_vw)
    assert vw["signal"] == "BUY"


def test_regime_selection_and_contradiction_rejection(monkeypatch):
    rows = [[1000.0 + i * 1.5, 1002.0 + i * 1.5, 998.0 + i * 1.5, 1000.0 + i * 1.5, 20000.0] for i in range(60)]
    df = _make_df(rows)

    # Inject a contradictory pair of strategy outputs in the same regime -> must return NO TRADE
    monkeypatch.setitem(
        strategies.STRATEGY_RUNNERS,
        "TREND_FOLLOWING",
        lambda d, ind=None: strategies._build_result("TREND_FOLLOWING", "BUY", 1090.0, 1070.0, 1130.0, 78, ["mock buy"]),
    )
    monkeypatch.setitem(
        strategies.STRATEGY_RUNNERS,
        "VWAP",
        lambda d, ind=None: strategies._build_result("VWAP", "SELL", 1090.0, 1110.0, 1050.0, 74, ["mock sell"]),
    )

    out = strategies.select_and_evaluate_strategies(df)
    assert out["action"] == "NO TRADE"
    assert out["conflict_detected"] is True
    assert out["selected"] is None
