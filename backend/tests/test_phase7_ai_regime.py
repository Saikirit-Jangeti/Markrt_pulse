import os
import sys
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import regime
import ml_engine
import train_models


def _make_trend_df(n=80, step=1.5):
    idx = pd.date_range(end=datetime.utcnow(), periods=n, freq="15min")
    closes = np.array([1000.0 + i * step for i in range(n)], dtype=float)
    return pd.DataFrame({
        "Open": closes - step * 0.4,
        "High": closes + 2.0,
        "Low": closes - 2.0,
        "Close": closes,
        "Volume": np.full(n, 25000.0),
    }, index=idx)


def _make_sideways_df(n=80):
    idx = pd.date_range(end=datetime.utcnow(), periods=n, freq="15min")
    closes = np.array([1000.0 + np.sin(i * 0.7) * 2.0 for i in range(n)], dtype=float)
    return pd.DataFrame({
        "Open": closes - 0.5,
        "High": closes + 1.5,
        "Low": closes - 1.5,
        "Close": closes,
        "Volume": np.full(n, 20000.0),
    }, index=idx)


def test_market_regime_classifier():
    up_reg = regime.classify_market_regime(_make_trend_df(80, step=2.0))
    assert up_reg["primary_regime"] == "TRENDING_UP"
    assert up_reg["trend_regime"] == "TRENDING"
    assert "TREND_FOLLOWING" in up_reg["suitable_strategies"]

    side_reg = regime.classify_market_regime(_make_sideways_df(80))
    assert side_reg["trend_regime"] == "SIDEWAYS"
    assert "MEAN_REVERSION" in side_reg["suitable_strategies"]

    high_vol_reg = regime.classify_market_regime(_make_sideways_df(80), india_vix=25.0)
    assert high_vol_reg["volatility_regime"] == "HIGH_VOLATILITY"
    assert high_vol_reg["primary_regime"] == "HIGH_VOLATILITY"


def test_chronological_split_has_zero_future_leakage():
    idx = pd.date_range("2024-01-01", periods=200, freq="1D")
    df = pd.DataFrame({"Close": np.arange(200, dtype=float), "target": np.arange(200) % 2}, index=idx)
    tr, va, te = train_models.split_dfs_chronologically([df], train_frac=0.70, val_frac=0.15)
    assert len(tr) == 1 and len(va) == 1 and len(te) == 1
    assert tr[0].index.max() < va[0].index.min()
    assert va[0].index.max() < te[0].index.min()


def test_ensemble_weight_optimization_and_platt_calibration():
    rng = np.random.default_rng(42)
    y_val = rng.integers(0, 2, size=200)
    # XGBoost is informative; LSTM is random noise
    xgb_val = np.where(y_val == 1, 0.72, 0.28) + rng.normal(0, 0.05, size=200)
    lstm_val = rng.uniform(0.45, 0.55, size=200)

    y_te = rng.integers(0, 2, size=100)
    xgb_te = np.where(y_te == 1, 0.72, 0.28)
    lstm_te = rng.uniform(0.45, 0.55, size=100)

    cfg = ml_engine.optimize_ensemble_and_fit_calibration(
        np.clip(xgb_val, 0.01, 0.99),
        lstm_val,
        y_val,
        xgb_te,
        lstm_te,
        y_te,
    )
    assert cfg["calibrated"] is True
    assert cfg["w_xgb"] >= 0.75
    assert cfg["oos_accuracy"] >= 80.0
    p_hi = ml_engine.calibrate_probability(0.8, cfg["calib_a"], cfg["calib_b"])
    p_lo = ml_engine.calibrate_probability(0.2, cfg["calib_a"], cfg["calib_b"])
    assert p_hi > p_lo


def test_synthesize_ai_decision_all_five_states():
    ind = {"price": 1000.0, "atr": 15.0, "volume": 50000, "volume_ratio": 1.8, "supertrend": 1}
    pats_bull = {"chart_patterns": [{"pattern_type": "Double Bottom", "direction": "BULLISH", "confirmation_status": "CONFIRMED"}], "candlestick_patterns": []}
    mtf_bull = {"higher_timeframe_trend": "BULLISH", "aligned": True, "conflict_detected": False, "conflicts": []}
    reg_up = {"primary_regime": "TRENDING_UP", "suitable_strategies": ["TREND_FOLLOWING"]}
    good_q = {"last_price": 1000.0, "volume": 50000, "bid_ask_spread_pct": 0.05}

    # 1. STRONG BUY CANDIDATE
    d1 = ml_engine.synthesize_ai_decision("RELIANCE", 0.68, ind, pats_bull, mtf_bull, reg_up, quote=good_q, calibrated=True)
    assert d1["decision"] == "STRONG BUY CANDIDATE"
    assert d1["requires_risk_manager_approval"] is True

    # 2. BUY CANDIDATE (aligned HTF & model, no confirmed pattern)
    d2 = ml_engine.synthesize_ai_decision("RELIANCE", 0.58, ind, {"chart_patterns": [], "candlestick_patterns": []}, mtf_bull, reg_up, quote=good_q)
    assert d2["decision"] == "BUY CANDIDATE"

    # 3. SELL CANDIDATE
    ind_bear = {"price": 1000.0, "atr": 15.0, "volume": 50000, "volume_ratio": 1.6, "supertrend": -1}
    mtf_bear = {"higher_timeframe_trend": "BEARISH", "aligned": True, "conflict_detected": False, "conflicts": []}
    d3 = ml_engine.synthesize_ai_decision("TCS", 0.34, ind_bear, {"chart_patterns": [], "candlestick_patterns": []}, mtf_bear, reg_up, quote=good_q)
    assert d3["decision"] == "SELL CANDIDATE"

    # 4. HOLD
    mtf_neu = {"higher_timeframe_trend": "NEUTRAL", "aligned": False, "conflict_detected": False, "conflicts": []}
    d4 = ml_engine.synthesize_ai_decision("INFY", 0.50, ind, {"chart_patterns": [], "candlestick_patterns": []}, mtf_neu, reg_up, quote=good_q)
    assert d4["decision"] == "HOLD"

    # 5. NO TRADE (exposure blocked or wide spread)
    d5 = ml_engine.synthesize_ai_decision("SBIN", 0.70, ind, pats_bull, mtf_bull, reg_up, quote={"last_price": 1000.0, "volume": 50000, "bid_ask_spread_pct": 0.9}, exposure_blocked=False)
    assert d5["decision"] == "NO TRADE"
    d6 = ml_engine.synthesize_ai_decision("SBIN", 0.70, ind, pats_bull, mtf_bull, reg_up, quote=good_q, exposure_blocked=True)
    assert d6["decision"] == "NO TRADE"
