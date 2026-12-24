import os
import sys
import uuid
import asyncio
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import broker
import auto_trader
import risk_manager
from tests.test_phase2_broker import FakeCollection, FakeDB


class RiskFakeDB(FakeDB):
    def __init__(self):
        super().__init__()
        self.risk_configs = FakeCollection()


@pytest.fixture
def risk_db(monkeypatch):
    db = RiskFakeDB()
    monkeypatch.setattr(broker, "get_db", lambda: db)
    monkeypatch.setattr(auto_trader, "get_db", lambda: db)
    monkeypatch.setattr(risk_manager, "get_db", lambda: db)
    return db


def _seed_user(db, user_id="user_1"):
    asyncio.run(
        db.broker_accounts.insert_one({
            "user_id": user_id,
            "broker": "groww",
            "connected": True,
            "token_expired": False,
            "reconciliation_blocked": False,
            "encrypted_token": broker.encrypt_token(f"tok-{user_id}"),
        })
    )


def _fresh_quote(price=1000.0, volume=50000, spread_pct=0.05):
    return {
        "symbol": "RELIANCE",
        "last_price": price,
        "volume": volume,
        "bid_ask_spread_pct": spread_pct,
        "timestamp": datetime.utcnow().isoformat(),
    }


def test_position_sizing_with_costs_and_caps():
    cfg = {
        **risk_manager.DEFAULT_RISK_CONFIG,
        "max_risk_per_trade_inr": 500.0,
        "max_risk_per_trade_pct": 5.0,
        "max_order_value_inr": 25000.0,
        "max_total_capital_deployed_inr": 50000.0,
        "max_symbol_exposure_pct": 50.0,
        "max_sector_exposure_pct": 60.0,
    }
    metrics = {
        "deployed_capital": 0.0,
        "symbol_exposure": {},
        "sector_exposure": {},
    }
    # Entry 1000, SL 980 -> stop distance = 20.
    # Pure 500 / 20 = 25 shares, but round-trip charges/slippage (~Rs 20+/share? no, ~Rs 2.50/share) reduces qty slightly <= 25
    sizing = risk_manager.calculate_position_size(
        entry_price=1000.0,
        stop_loss=980.0,
        available_cash=50000.0,
        risk_cfg=cfg,
        metrics=metrics,
        symbol="RELIANCE",
        product="MIS",
        lot_size=1,
    )
    assert 1 <= sizing["quantity"] < 25
    assert sizing["estimated_risk_inr"] <= 500.0
    assert sizing["estimated_costs"]["total_cost"] > 0

    # Lot size rounding check (lot_size = 5)
    sizing_lot = risk_manager.calculate_position_size(
        entry_price=1000.0,
        stop_loss=980.0,
        available_cash=50000.0,
        risk_cfg=cfg,
        metrics=metrics,
        symbol="RELIANCE",
        product="MIS",
        lot_size=5,
    )
    assert sizing_lot["quantity"] % 5 == 0
    assert sizing_lot["quantity"] >= 5


def test_rejects_stale_quote_low_rr_low_liquidity_and_wide_spread(risk_db):
    _seed_user(risk_db, "user_1")

    # 1. Stale quote (120 seconds old > 30s default)
    stale_q = {
        "last_price": 1000.0,
        "volume": 50000,
        "timestamp": (datetime.utcnow() - timedelta(seconds=120)).isoformat(),
    }
    res_stale = asyncio.run(
        risk_manager.evaluate_trade_risk(
            "user_1", "RELIANCE", "BUY", 1000.0, 985.0, 1030.0, "MIS", stale_q, available_cash_override=50000.0
        )
    )
    assert res_stale["approved"] is False
    assert res_stale["event_type"] == "STALE_MARKET_DATA"

    # 2. Low R:R (risk 20, reward 10 -> 1:0.5 < 1.5), low liquidity (100 < 10000), wide spread (1.2% > 0.5%)
    bad_q = _fresh_quote(price=1000.0, volume=100, spread_pct=1.2)
    res_bad = asyncio.run(
        risk_manager.evaluate_trade_risk(
            "user_1", "RELIANCE", "BUY", 1000.0, 980.0, 1010.0, "MIS", bad_q, available_cash_override=50000.0
        )
    )
    assert res_bad["approved"] is False
    joined = " ".join(res_bad["reasons"])
    assert "liquidity" in joined.lower()
    assert "spread" in joined.lower()
    assert "risk/reward" in joined.lower()


def test_rejects_consecutive_losses_and_drawdown(risk_db):
    _seed_user(risk_db, "user_1")
    now = datetime.utcnow()
    # Seed 3 consecutive losing trades (default max_consecutive_losses = 3)
    for i in range(3):
        asyncio.run(
            risk_db.auto_trades.insert_one({
                "user_id": "user_1",
                "mode": "live",
                "status": "CLOSED",
                "symbol": "TCS",
                "realized_pnl": -400.0,
                "closed_at": now - timedelta(minutes=10 - i),
            })
        )

    res = asyncio.run(
        risk_manager.evaluate_trade_risk(
            "user_1", "INFY", "BUY", 1000.0, 980.0, 1040.0, "MIS", _fresh_quote(), available_cash_override=50000.0
        )
    )
    assert res["approved"] is False
    assert "consecutive losses" in res["reasons"][0].lower()


def test_daily_loss_triggers_kill_switch_and_blocks_restart_without_auth(risk_db):
    _seed_user(risk_db, "user_1")
    asyncio.run(risk_db.auto_trader_configs.insert_one({"user_id": "user_1", "enabled": True, "mode": "live"}))
    now = datetime.utcnow()
    # Seed today's realized loss = -2500 (exceeds -2000 limit)
    asyncio.run(
        risk_db.auto_trades.insert_one({
            "user_id": "user_1",
            "mode": "live",
            "status": "CLOSED",
            "symbol": "SBIN",
            "realized_pnl": -2500.0,
            "closed_at": now,
        })
    )

    res = asyncio.run(
        risk_manager.evaluate_trade_risk(
            "user_1", "RELIANCE", "BUY", 1000.0, 980.0, 1040.0, "MIS", _fresh_quote(), available_cash_override=50000.0
        )
    )
    assert res["approved"] is False
    assert res["event_type"] == "DAILY_LOSS_LIMIT"

    rcfg = asyncio.run(risk_db.risk_configs.find_one({"user_id": "user_1"}))
    acfg = asyncio.run(risk_db.auto_trader_configs.find_one({"user_id": "user_1"}))
    assert rcfg["kill_switch_active"] is True
    assert rcfg["entries_paused"] is True
    assert acfg["enabled"] is False

    # Cannot resume without explicit authorization
    with pytest.raises(HTTPException) as exc:
        asyncio.run(risk_manager.resume_entries(current_user={"_id": "user_1"}))
    assert exc.value.status_code == 409

    # Cannot toggle auto_trader back on until kill switch is explicitly reset
    with pytest.raises(HTTPException) as exc2:
        asyncio.run(auto_trader.toggle_auto_trader(auto_trader.ToggleRequest(enabled=True), current_user={"_id": "user_1"}))
    assert exc2.value.status_code == 409

    # Explicit reset clears lock
    reset_res = asyncio.run(
        risk_manager.reset_kill_switch(
            risk_manager.ResetKillSwitchRequest(authorize_restart=True),
            current_user={"_id": "user_1"},
        )
    )
    assert reset_res["kill_switch_active"] is False


def test_sector_cap_and_user_isolation(risk_db):
    _seed_user(risk_db, "user_a")
    _seed_user(risk_db, "user_b")

    # User A already has Rs 20,000 in BANKING (HDFCBANK); default max_sector_exposure_pct = 40% of 50,000 = 20,000
    asyncio.run(
        risk_db.auto_trades.insert_one({
            "user_id": "user_a",
            "mode": "live",
            "status": "OPEN",
            "symbol": "HDFCBANK",
            "capital_used": 20000.0,
            "unrealized_pnl": 0.0,
        })
    )

    # Another BANKING stock (ICICIBANK) for User A should be rejected due to sector exposure cap
    # Total equity = 30,000 cash + 20,000 deployed = 50,000 -> 40% sector cap = 20,000 (0 remaining)
    res_a = asyncio.run(
        risk_manager.evaluate_trade_risk(
            "user_a", "ICICIBANK", "BUY", 1000.0, 980.0, 1040.0, "MIS", _fresh_quote(), available_cash_override=30000.0
        )
    )
    assert res_a["approved"] is False
    assert res_a["event_type"] == "SIZING_REJECTED"

    # User B is completely isolated and should be approved for ICICIBANK
    res_b = asyncio.run(
        risk_manager.evaluate_trade_risk(
            "user_b", "ICICIBANK", "BUY", 1000.0, 980.0, 1040.0, "MIS", _fresh_quote(), available_cash_override=50000.0
        )
    )
    assert res_b["approved"] is True
    assert res_b["quantity"] >= 1
