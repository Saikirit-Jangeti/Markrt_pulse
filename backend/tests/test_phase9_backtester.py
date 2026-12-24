import os
import sys
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import backtester
import strategies


def _make_df(rows, start=None):
    base = start or (datetime.utcnow() - timedelta(minutes=15 * len(rows)))
    idx = [base + timedelta(minutes=15 * i) for i in range(len(rows))]
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=pd.to_datetime(idx))


def test_backtest_gap_through_stop_fills_at_gap_open_with_costs(monkeypatch):
    # 40 stable bars + 1 signal bar + 1 entry bar + 1 gap-down bar below stop
    rows = [[100.0, 101.0, 99.0, 100.0, 20000.0] for _ in range(40)]
    # Bar 40: signal bar
    rows.append([100.0, 101.0, 99.0, 100.5, 25000.0])
    # Bar 41: entry bar Open = 102.0 (strictly next bar!)
    rows.append([102.0, 103.0, 101.0, 102.5, 25000.0])
    # Bar 42: huge overnight gap down Open = 90.0 (well below SL ~ 97.0)
    rows.append([90.0, 92.0, 89.0, 91.0, 30000.0])
    df = _make_df(rows)

    call_count = {"n": 0}

    def _mock_strat(hist_df, ind=None):
        call_count["n"] += 1
        # Trigger BUY strictly at bar 40 (len == 41)
        if len(hist_df) == 41:
            return strategies._build_result("TREND_FOLLOWING", "BUY", 100.5, 95.5, 112.0, 80, ["test"])
        return strategies._build_result("TREND_FOLLOWING", "HOLD", 100.0, 95.0, 110.0, 40, ["hold"])

    monkeypatch.setitem(strategies.STRATEGY_RUNNERS, "TREND_FOLLOWING", _mock_strat)

    res = backtester.simulate_backtest_on_slice(
        df,
        strategy_id="TREND_FOLLOWING",
        initial_capital=100000.0,
        slippage_bps=5.0,
        spread_bps=4.0,
        warmup=35,
    )
    assert len(res["trades"]) == 1
    t = res["trades"][0]
    assert t["entry_price"] > 102.0  # Filled at bar 41 Open (102) + spread/slippage, NOT bar 40 Close
    assert t["exit_reason"] == "Gap Stop-Loss Fill"
    assert t["exit_price"] < 90.0     # Filled at gap open (90) - spread/slippage, NOT SL 97
    assert t["costs"] > 0
    assert t["net_pnl"] < 0


def test_metrics_computation_and_regime_breakdown():
    trades = [
        {"net_pnl": 500.0, "costs": 30.0, "r_multiple": 2.0, "regime": "TRENDING_UP"},
        {"net_pnl": -200.0, "costs": 25.0, "r_multiple": -1.0, "regime": "SIDEWAYS"},
        {"net_pnl": 400.0, "costs": 28.0, "r_multiple": 1.6, "regime": "TRENDING_UP"},
    ]
    eq = [100000.0, 100500.0, 100300.0, 100700.0]
    m = backtester.compute_backtest_metrics(trades, 100000.0, eq)
    assert m["number_of_trades"] == 3
    assert m["net_profit"] == 700.0
    assert m["win_rate"] == 66.67
    assert m["profit_factor"] == 4.5
    assert m["max_drawdown_inr"] == 200.0
    assert m["max_consecutive_losses"] == 1
    assert m["performance_by_regime"]["TRENDING_UP"]["trades"] == 2
    assert m["performance_by_regime"]["SIDEWAYS"]["net_pnl"] == -200.0


def test_walk_forward_backtest_chronological_folds():
    rows = []
    for i in range(180):
        step = -0.8 if (i % 5 == 4) else 1.8
        prev = rows[-1][3] if rows else 1000.0
        c = prev + step
        rows.append([prev, max(prev, c) + 1.5, min(prev, c) - 1.5, c, 25000.0])
    df = _make_df(rows)

    wf = backtester.run_walk_forward_backtest(df, strategy_id="AUTO_REGIME", folds=3)
    assert len(wf["folds"]) == 3
    # Strictly chronological disjoint OOS folds
    assert wf["folds"][0]["end"] < wf["folds"][1]["start"]
    assert wf["folds"][1]["end"] < wf["folds"][2]["start"]
    assert "sharpe_ratio" in wf["metrics"]
    assert "sortino_ratio" in wf["metrics"]
    assert "eligible_for_paper_trading" in wf
