import os
import sys
import asyncio
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import indicators
import market_data


def _make_ohlcv(n=120, start_price=1000.0, trend=1.5, freq="5min"):
    idx = pd.date_range(end=datetime.utcnow(), periods=n, freq=freq)
    closes = np.array([start_price + i * trend + np.sin(i / 4.0) * 3.0 for i in range(n)], dtype=float)
    opens = closes - trend * 0.5
    highs = np.maximum(opens, closes) + 2.0
    lows = np.minimum(opens, closes) - 2.0
    vols = np.array([25000 + (i % 7) * 2000 for i in range(n)], dtype=float)
    return pd.DataFrame({"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": vols}, index=idx)


def test_all_indicators_and_zero_loss_rsi_safety():
    df = _make_ohlcv(n=210, trend=1.0, freq="1D")
    bench = _make_ohlcv(n=210, trend=0.5, freq="1D")["Close"]
    res = indicators.compute_all_indicators(df, benchmark_close=bench)

    for key in (
        "ema_9", "ema_20", "ema_21", "ema_50", "ema_100", "ema_200",
        "sma_20", "sma_50", "sma_100", "sma_200",
        "rsi", "macd", "macd_signal", "macd_hist", "vwap",
        "bb_upper", "bb_middle", "bb_lower", "bb_width", "bb_pct_b",
        "atr", "atr_pct", "supertrend", "supertrend_line",
        "adx", "plus_di", "minus_di", "stoch_rsi_k", "stoch_rsi_d",
        "obv", "mfi", "cci", "volume_ratio", "relative_strength", "fibonacci",
    ):
        assert key in res

    assert 0.0 <= res["rsi"] <= 100.0
    assert 0.0 <= res["mfi"] <= 100.0
    assert res["relative_strength"] > 1.0  # Asset outperformed benchmark
    assert "0.618" in res["fibonacci"] and "ext_1.618" in res["fibonacci"]

    # Monotonically rising series (zero losses) must not produce NaN or inf
    flat_up = pd.Series([100.0 + i for i in range(30)])
    rsi_up = indicators.rsi(flat_up, 14)
    assert not rsi_up.isna().any()
    assert float(rsi_up.iloc[-1]) == 100.0


def test_multi_timeframe_conflict_detection():
    # Higher timeframes uptrend, lower timeframes downtrend -> conflict must be flagged
    df_1d = _make_ohlcv(n=80, start_price=1000.0, trend=3.0, freq="1D")
    df_1h = _make_ohlcv(n=80, start_price=1100.0, trend=2.0, freq="1h")
    df_5m = _make_ohlcv(n=80, start_price=1250.0, trend=-2.5, freq="5min")
    df_1m = _make_ohlcv(n=80, start_price=1200.0, trend=-2.0, freq="1min")

    mtf = indicators.analyze_multi_timeframe({"1d": df_1d, "1h": df_1h, "5m": df_5m, "1m": df_1m})
    assert mtf["higher_timeframe_trend"] == "BULLISH"
    assert mtf["lower_timeframe_entry"] == "BEARISH"
    assert mtf["conflict_detected"] is True
    assert mtf["aligned"] is False
    assert any("CONFLICT" in c for c in mtf["conflicts"])


def test_data_quality_cleans_duplicates_out_of_order_and_detects_gaps_and_staleness():
    base = datetime.utcnow() - timedelta(minutes=20)
    # Deliberately out of order, duplicate timestamp, invalid High < Low, and missing 1 bar gap
    rows = [
        {"Date": base + timedelta(minutes=15), "Open": 103, "High": 105, "Low": 102, "Close": 104, "Volume": 1000},
        {"Date": base, "Open": 100, "High": 101, "Low": 99, "Close": 100.5, "Volume": 500},
        {"Date": base + timedelta(minutes=5), "Open": 101, "High": 102, "Low": 100, "Close": 101.5, "Volume": 600},
        {"Date": base + timedelta(minutes=5), "Open": 101, "High": 102.5, "Low": 100, "Close": 102.0, "Volume": 700},  # dup
        {"Date": base + timedelta(minutes=10), "Open": 102, "High": 99, "Low": 105, "Close": 101, "Volume": 400},    # invalid High<Low
    ]
    df = pd.DataFrame(rows).set_index("Date")
    clean, report = market_data.validate_candles_df(df, timeframe="5m", max_age_seconds=10)
    assert clean is not None
    assert report["out_of_order_fixed"] is True
    assert report["duplicates_removed"] == 1
    assert report["invalid_rows_dropped"] == 1
    assert report["missing_bars"] >= 1
    assert report["stale"] is True
    assert report["valid"] is False
    assert clean.index.is_monotonic_increasing


def test_tick_candle_builder_and_groww_candles_fetch(monkeypatch):
    builder = market_data.TickCandleBuilder()
    t0 = datetime(2026, 12, 13, 10, 0, 5)
    builder.on_tick("RELIANCE", 2500.0, 100, timestamp=t0, timeframe="1m")
    builder.on_tick("RELIANCE", 2510.0, 50, timestamp=t0 + timedelta(seconds=20), timeframe="1m")
    builder.on_tick("RELIANCE", 2495.0, 25, timestamp=t0 + timedelta(seconds=40), timeframe="1m")
    # Late out-of-order tick for previous bucket ignored
    builder.on_tick("RELIANCE", 2400.0, 10, timestamp=t0 - timedelta(minutes=2), timeframe="1m")

    df_tick = builder.get_dataframe("RELIANCE", "1m")
    assert len(df_tick) == 1
    assert float(df_tick["Open"].iloc[0]) == 2500.0
    assert float(df_tick["High"].iloc[0]) == 2510.0
    assert float(df_tick["Low"].iloc[0]) == 2495.0
    assert float(df_tick["Close"].iloc[0]) == 2495.0
    assert float(df_tick["Volume"].iloc[0]) == 175.0

    # Mock GrowwAPI.get_historical_candles
    mock_client = MagicMock()
    now_ts = int(datetime.utcnow().timestamp())
    mock_client.get_historical_candles.return_value = {
        "candles": [
            [now_ts - 600, 100.0, 102.0, 99.0, 101.0, 12000],
            [now_ts - 300, 101.0, 103.0, 100.5, 102.5, 15000],
        ]
    }
    monkeypatch.setattr(market_data, "get_user_groww_client", lambda uid: asyncio.sleep(0, result=mock_client))

    df_out, meta = asyncio.run(
        market_data.fetch_candles("RELIANCE", timeframe="5m", user_id="u1", allow_fallback=False, persist=False)
    )
    assert df_out is not None
    assert len(df_out) == 2
    assert meta["source"] == "groww_historical"
    assert meta["quality"]["valid"] is True


def test_streaming_feed_auto_reconnect(monkeypatch):
    mgr = market_data.StreamingFeedManager()
    calls = {"n": 0}

    class FakeFeed:
        def __init__(self, client):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ConnectionError("Transient NATS drop")

        def subscribe_ltp(self, instruments):
            return {"ok": True}

    monkeypatch.setattr(market_data, "GrowwFeed", FakeFeed)
    ok = asyncio.run(mgr.connect_and_subscribe(MagicMock(), [{"exchange": "NSE", "trading_symbol": "TCS"}], max_retries=3))
    assert ok is True
    assert mgr.connected is True
    assert mgr.reconnect_attempts == 1
