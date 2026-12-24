import os
import sys
import asyncio
from datetime import datetime

from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import broker
import auto_trader
import risk_manager
import indicators
import patterns
import strategies
from tests.test_phase12_security_e2e import E2EFakeDB


@pytest.fixture
def master_db(monkeypatch):
    db = E2EFakeDB()
    for mod in (broker, auto_trader, risk_manager):
        monkeypatch.setattr(mod, "get_db", lambda: db)
    return db


def test_broker_static_ip_compliance_and_operating_modes(master_db):
    uid = "user_m13"
    asyncio.run(
        master_db.broker_accounts.insert_one({
            "user_id": uid,
            "broker": "groww",
            "connected": True,
            "token_expired": False,
            "reconciliation_blocked": False,
            "encrypted_token": broker.encrypt_token("tok-m13"),
            "token_masked": "tok-...m13",
        })
    )

    # Without static IP / compliance ack, live_orders capability is False and mode="live" rejects
    st0 = asyncio.run(broker.broker_status(current_user={"_id": uid}))
    assert st0["capabilities"]["live_orders"] is False

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            auto_trader.set_operating_mode(
                auto_trader.OperatingModeRequest(operating_mode="live", confirm_live_trading=True),
                current_user={"_id": uid},
            )
        )
    assert exc.value.status_code == 400

    # Paper & Analysis modes stay strictly isolated without requiring Groww live approval
    res_paper = asyncio.run(
        auto_trader.set_operating_mode(
            auto_trader.OperatingModeRequest(operating_mode="paper"),
            current_user={"_id": uid},
        )
    )
    assert res_paper["operating_mode"] == "paper"
    assert res_paper["paper_enabled"] is True
    assert res_paper["live_enabled"] is False

    res_analysis = asyncio.run(
        auto_trader.set_operating_mode(
            auto_trader.OperatingModeRequest(operating_mode="analysis"),
            current_user={"_id": uid},
        )
    )
    assert res_analysis["operating_mode"] == "analysis"
    assert res_analysis["paper_enabled"] is False
    assert res_analysis["live_enabled"] is False

    # Recording verified static IP & compliance unlocks live_orders capability
    asyncio.run(
        broker.update_broker_compliance(
            broker.GrowwComplianceRequest(
                static_ip="203.0.113.10",
                static_ip_verified=True,
                algo_compliance_acknowledged=True,
            ),
            current_user={"_id": uid},
        )
    )
    st1 = asyncio.run(broker.broker_status(current_user={"_id": uid}))
    assert st1["capabilities"]["live_orders"] is True
    assert st1["groww"]["static_ip_masked"] != "203.0.113.10"  # masked


def test_weekly_loss_and_max_trades_per_day_risk_controls(master_db):
    uid = "user_m_risk"
    asyncio.run(
        master_db.broker_accounts.insert_one({
            "user_id": uid,
            "broker": "groww",
            "connected": True,
            "token_expired": False,
            "reconciliation_blocked": False,
            "encrypted_token": broker.encrypt_token("tok-r13"),
        })
    )
    asyncio.run(
        master_db.risk_configs.insert_one({
            **risk_manager.DEFAULT_RISK_CONFIG,
            "user_id": uid,
            "max_daily_loss_inr": 10000.0,
            "max_weekly_loss_inr": 1500.0,
            "max_trades_per_day": 2,
        })
    )
    now = datetime.utcnow()
    # Two closed profitable trades today -> hits max_trades_per_day = 2
    for _ in range(2):
        asyncio.run(
            master_db.auto_trades.insert_one({
                "user_id": uid,
                "mode": "live",
                "status": "CLOSED",
                "symbol": "INFY",
                "realized_pnl": 100.0,
                "closed_at": now,
            })
        )
    quote = {"symbol": "RELIANCE", "last_price": 1000.0, "volume": 50000, "bid_ask_spread_pct": 0.05, "timestamp": now.isoformat()}
    r_max_trades = asyncio.run(
        risk_manager.evaluate_trade_risk(
            uid, "RELIANCE", "BUY", 1000.0, 980.0, 1050.0, "MIS", quote, available_cash_override=100000.0
        )
    )
    assert r_max_trades["approved"] is False
    assert "max daily trades" in " ".join(r_max_trades["reasons"]).lower()

    # Large weekly loss triggers kill switch even if max_daily_loss_inr wasn't breached
    asyncio.run(
        master_db.auto_trades.insert_one({
            "user_id": uid,
            "mode": "live",
            "status": "CLOSED",
            "symbol": "TCS",
            "realized_pnl": -2000.0,
            "closed_at": now,
        })
    )
    r_weekly = asyncio.run(
        risk_manager.evaluate_trade_risk(
            uid, "RELIANCE", "BUY", 1000.0, 980.0, 1050.0, "MIS", quote, available_cash_override=100000.0
        )
    )
    assert r_weekly["approved"] is False
    assert r_weekly["event_type"] == "WEEKLY_LOSS_LIMIT"


def test_new_indicators_patterns_entry_zone_and_ten_strategies():
    idx = pd.date_range(end=datetime.utcnow(), periods=45, freq="5min")
    rows = []
    p = 100.0
    for i in range(45):
        p += 0.8 if i % 3 != 0 else -0.2
        rows.append([p - 0.3, p + 0.6, p - 0.5, p, 25000 + i * 200])
    df = pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=idx)

    ind = indicators.compute_all_indicators(df)
    for k in ("roc", "hist_volatility", "relative_volume", "support", "resistance"):
        assert k in ind

    # Verify entry zone chase rejection
    ez_ok = strategies.calculate_entry_zone(100.5, 100.0, atr_val=1.5, sl=98.0, target_1=105.0, side="BUY", max_deviation_pct=1.5)
    assert ez_ok["chase_rejected"] is False
    ez_chase = strategies.calculate_entry_zone(105.0, 100.0, atr_val=1.5, sl=98.0, target_1=110.0, side="BUY", max_deviation_pct=1.5)
    assert ez_chase["chase_rejected"] is True

    # Verify additional pattern types run cleanly without errors
    enriched = patterns.validate_and_enrich_patterns(
        [{"name": "Cup and Handle", "direction": "BULLISH", "breakout": float(df["Close"].iloc[-1]) + 10.0, "invalidation": 90.0, "raw_conf": 0.7}],
        df,
        timeframe="15m",
    )
    assert enriched[0]["confirmation_status"] in ("POTENTIAL", "FORMING")

    # Verify new strategy runners execute cleanly
    assert strategies.run_supertrend_strategy(df)["strategy_id"] == "SUPERTREND"
    assert strategies.run_rsi_macd_momentum(df)["strategy_id"] == "RSI_MACD"
    assert strategies.run_chart_pattern_trading(df)["strategy_id"] == "CHART_PATTERN"


def test_direct_groww_sell_holding_check_and_order_modify(master_db):
    uid = "user_direct_groww"
    asyncio.run(
        master_db.broker_accounts.insert_one({
            "user_id": uid,
            "broker": "groww",
            "connected": True,
            "token_expired": False,
            "reconciliation_blocked": False,
            "encrypted_token": broker.encrypt_token("tok-direct"),
        })
    )

    mock_client = MagicMock()
    mock_client.get_holdings_for_user.return_value = {
        "holdings": [{"trading_symbol": "TCS", "quantity": 5, "average_price": 3500.0}]
    }
    mock_client.get_positions_for_user.return_value = {"positions": []}

    # Selling more than held in Groww CNC must fail
    with pytest.raises(HTTPException) as exc:
        asyncio.run(broker.verify_sell_position_or_holding(uid, "TCS", 10, product="CNC", client_override=mock_client))
    assert exc.value.status_code == 400

    # Selling <= held succeeds
    res = asyncio.run(broker.verify_sell_position_or_holding(uid, "TCS", 5, product="CNC", client_override=mock_client))
    assert res["held_qty"] == 5

    # Modify broker order updates DB record
    asyncio.run(
        master_db.broker_orders.insert_one({
            "user_id": uid,
            "order_reference_id": "REF-MOD-1",
            "groww_order_id": "GRW-MOD-1",
            "symbol": "TCS",
            "quantity": 5,
            "state": broker.OrderState.OPEN,
            "status_history": [],
        })
    )
    mock_client.modify_order.return_value = {"groww_order_id": "GRW-MOD-1", "order_status": "OPEN"}
    mod = asyncio.run(
        broker.modify_broker_order(
            user_id=uid,
            groww_order_id="GRW-MOD-1",
            quantity=5,
            order_type="LIMIT",
            price=3550.0,
            client_override=mock_client,
        )
    )
    assert mod["requested_price"] == 3550.0
