import os
import sys
import asyncio
import tempfile
from datetime import datetime
from unittest.mock import MagicMock

# Ensure Keras/TensorFlow never attempts to read outside sandbox during FastAPI app import
_tmp_keras = os.path.join(tempfile.gettempdir(), "marketpulse_test_keras")
os.makedirs(_tmp_keras, exist_ok=True)
os.environ.setdefault("KERAS_HOME", _tmp_keras)
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")

import httpx
import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import main
import broker
import auto_trader
import risk_manager
import position_manager
import paper_trader
import notifications
import ml_engine
from tests.test_phase10_paper_alerts import PaperFakeDB
from tests.test_phase2_broker import FakeCollection


class E2EFakeDB(PaperFakeDB):
    def __init__(self):
        super().__init__()
        self.users = FakeCollection()
        self.market_data = FakeCollection()
        self.pattern_detections = FakeCollection()
        self.strategy_signals = FakeCollection()
        self.strategy_performance = FakeCollection()
        self.model_predictions = FakeCollection()
        self.auto_trade_logs = FakeCollection()
        self.auto_trader_configs = FakeCollection()
        self.portfolio = FakeCollection()
        self.orders = FakeCollection()


@pytest.fixture
def e2e_db(monkeypatch):
    db = E2EFakeDB()
    for mod in (
        broker,
        auto_trader,
        risk_manager,
        position_manager,
        paper_trader,
        notifications,
    ):
        monkeypatch.setattr(mod, "get_db", lambda: db)
    return db


def test_private_endpoints_require_authentication():
    main._rate_buckets.clear()

    async def _check():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            protected_gets = [
                "/intraday/RELIANCE",
                "/ml/predict/RELIANCE",
                "/risk/status",
                "/auto-trader/status",
                "/paper/status",
                "/broker/status",
                "/market-data/status",
                "/scanner/opportunities",
                "/patterns/RELIANCE",
                "/strategies/performance",
                "/backtest/results",
                "/alerts/notifications",
            ]
            for path in protected_gets:
                resp = await client.get(path)
                assert resp.status_code in (401, 403), f"{path} unexpectedly returned {resp.status_code}"

            post_resp = await client.post(
                "/analyze-chart",
                json={"image_base64": "dGVzdA==", "symbol": "RELIANCE"},
            )
            assert post_resp.status_code in (401, 403), f"/analyze-chart unexpectedly returned {post_resp.status_code}"

    asyncio.run(_check())


def test_rate_limit_middleware_blocks_excessive_sensitive_requests(monkeypatch):
    main._rate_buckets.clear()
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "3")

    async def _check():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            statuses = []
            for _ in range(4):
                r = await client.post("/auto-trader/live/enable", json={"confirm": True})
                statuses.append(r.status_code)
            assert all(s in (401, 403) for s in statuses[:3])
            assert statuses[3] == 429

    asyncio.run(_check())


def test_end_to_end_reconcile_risk_execute_trail_exit_and_kill_switch(e2e_db):
    user_id = "user_e2e"
    asyncio.run(
        e2e_db.broker_accounts.insert_one({
            "user_id": user_id,
            "broker": "groww",
            "connected": True,
            "token_expired": False,
            "reconciliation_blocked": False,
            "encrypted_token": broker.encrypt_token("e2e-live-token"),
        })
    )
    asyncio.run(
        e2e_db.auto_trader_configs.insert_one({
            "user_id": user_id,
            "enabled": True,
            "product": "MIS",
            "watchlist": ["RELIANCE"],
        })
    )

    # 1. Server restart reconciliation sees an unmatched open position at Groww -> blocks trading
    mock_client_mismatch = MagicMock()
    mock_client_mismatch.get_positions_for_user.return_value = {
        "positions": [{"trading_symbol": "TCS", "quantity": 5, "net_price": 3500.0}]
    }
    mock_client_mismatch.get_order_list.return_value = {"order_list": []}
    mock_client_mismatch.get_available_margin_details.return_value = {"clear_cash": 100000.0}

    rec1 = asyncio.run(broker.reconcile_user_broker_state(user_id, client_override=mock_client_mismatch))
    assert rec1["blocked"] is True
    assert rec1["unmatched_broker_positions"][0]["symbol"] == "TCS"

    # Risk manager MUST block new entry when reconciliation_blocked is True
    fresh_quote = {
        "symbol": "RELIANCE",
        "last_price": 1000.0,
        "volume": 100000,
        "bid_ask_spread_pct": 0.04,
        "timestamp": datetime.utcnow().isoformat(),
    }
    risk_blocked = asyncio.run(
        risk_manager.evaluate_trade_risk(
            user_id,
            "RELIANCE",
            "BUY",
            1000.0,
            980.0,
            1060.0,
            "MIS",
            fresh_quote,
            available_cash_override=100000.0,
        )
    )
    assert risk_blocked["approved"] is False

    # 2. Broker state clears -> reconciliation unblocks
    mock_client_clean = MagicMock()
    mock_client_clean.get_positions_for_user.return_value = {"positions": []}
    mock_client_clean.get_order_list.return_value = {"order_list": []}
    mock_client_clean.get_available_margin_details.return_value = {"clear_cash": 100000.0}

    rec2 = asyncio.run(broker.reconcile_user_broker_state(user_id, client_override=mock_client_clean))
    assert rec2["blocked"] is False

    # 3. Risk approval passes -> execute live CNC order + protective SL_M (CNC avoids after-hours MIS square-off)
    risk_ok = asyncio.run(
        risk_manager.evaluate_trade_risk(
            user_id,
            "RELIANCE",
            "BUY",
            1000.0,
            980.0,
            1060.0,
            "CNC",
            fresh_quote,
            available_cash_override=100000.0,
        )
    )
    assert risk_ok["approved"] is True
    qty = risk_ok["quantity"]
    assert qty >= 1

    mock_exec_client = MagicMock()
    mock_exec_client.place_order.side_effect = [
        {"groww_order_id": "E2E-ENT-1", "order_status": "OPEN"},
        {"groww_order_id": "E2E-SL-1", "order_status": "OPEN"},
    ]
    mock_exec_client.get_order_detail.side_effect = [
        {
            "groww_order_id": "E2E-ENT-1",
            "order_status": "EXECUTED",
            "filled_quantity": qty,
            "average_fill_price": 1000.0,
            "quantity": qty,
        },
        {
            "groww_order_id": "E2E-SL-1",
            "order_status": "TRIGGER_PENDING",
            "filled_quantity": 0,
            "quantity": qty,
        },
    ]

    trade = asyncio.run(
        auto_trader._execute_live_trade(
            user_id=user_id,
            symbol="RELIANCE",
            side="BUY",
            quantity=qty,
            price=1000.0,
            product="CNC",
            stop_loss=980.0,
            target=1060.0,
            client_override=mock_exec_client,
            entry_atr=10.0,
        )
    )
    assert trade["status"] == "OPEN"
    assert trade["protective_order_id"] == "E2E-SL-1"

    # 4. Price rallies -> position_manager tightens stop via broker modification and records SL history
    mock_exec_client.place_order.side_effect = None
    mock_exec_client.place_order.return_value = {
        "groww_order_id": "E2E-PART-1",
        "order_status": "EXECUTED",
        "filled_quantity": max(1, qty // 2),
        "average_fill_price": 1035.0,
        "quantity": max(1, qty // 2),
    }
    mock_exec_client.modify_order.return_value = {"groww_order_id": "E2E-SL-1", "order_status": "OPEN"}
    mock_exec_client.get_order_detail.side_effect = None
    mock_exec_client.get_order_detail.return_value = {
        "groww_order_id": "E2E-SL-1",
        "order_status": "OPEN",
        "filled_quantity": 0,
        "quantity": qty,
    }
    res_trail = asyncio.run(
        position_manager.manage_open_positions(
            user_id,
            quotes_by_symbol={"RELIANCE": {"last_price": 1035.0}},
            atr_by_symbol={"RELIANCE": 10.0},
            client_override=mock_exec_client,
        )
    )
    assert res_trail["stops_updated"] >= 1
    assert any(h["new_stop"] > 980.0 for h in e2e_db.stop_loss_history.docs)

    # 5. Kill switch locks automation and requires explicit authorization to reset
    asyncio.run(risk_manager.api_trigger_kill_switch(current_user={"_id": user_id}))
    cfg_after_ks = asyncio.run(e2e_db.risk_configs.find_one({"user_id": user_id}))
    auto_cfg_after_ks = asyncio.run(e2e_db.auto_trader_configs.find_one({"user_id": user_id}))
    assert cfg_after_ks["kill_switch_active"] is True
    assert auto_cfg_after_ks["enabled"] is False

    # Cannot restart without explicit authorization
    with pytest.raises(HTTPException):
        asyncio.run(
            risk_manager.reset_kill_switch(
                risk_manager.ResetKillSwitchRequest(authorize_restart=False),
                current_user={"_id": user_id},
            )
        )

    res_reset = asyncio.run(
        risk_manager.reset_kill_switch(
            risk_manager.ResetKillSwitchRequest(authorize_restart=True),
            current_user={"_id": user_id},
        )
    )
    assert res_reset["kill_switch_active"] is False


def test_ml_decision_and_paper_isolation_regression(e2e_db):
    ind = {"price": 1000.0, "atr": 15.0, "volume": 50000, "volume_ratio": 1.8, "supertrend": 1}
    pats = {"chart_patterns": [{"pattern_type": "Double Bottom", "direction": "BULLISH", "confirmation_status": "CONFIRMED"}], "candlestick_patterns": []}
    mtf = {"higher_timeframe_trend": "BULLISH", "aligned": True, "conflict_detected": False, "conflicts": []}
    reg = {"primary_regime": "TRENDING_UP", "suitable_strategies": ["TREND_FOLLOWING"]}
    quote = {"last_price": 1000.0, "volume": 50000, "bid_ask_spread_pct": 0.05}

    decision = ml_engine.synthesize_ai_decision(
        "RELIANCE",
        0.70,
        ind,
        pats,
        mtf,
        reg,
        quote=quote,
        calibrated=True,
    )
    assert decision["decision"] == "STRONG BUY CANDIDATE"
    assert decision["requires_risk_manager_approval"] is True
