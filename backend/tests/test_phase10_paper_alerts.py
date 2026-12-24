import os
import sys
import asyncio

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import paper_trader
import notifications
import auto_trader
from tests.test_phase3_risk import RiskFakeDB
from tests.test_phase2_broker import FakeCollection


class PaperFakeDB(RiskFakeDB):
    def __init__(self):
        super().__init__()
        self.paper_configs = FakeCollection()
        self.paper_trades = FakeCollection()
        self.alerts_history = FakeCollection()
        self.alert_configs = FakeCollection()


@pytest.fixture
def paper_db(monkeypatch):
    db = PaperFakeDB()
    monkeypatch.setattr(paper_trader, "get_db", lambda: db)
    monkeypatch.setattr(notifications, "get_db", lambda: db)
    monkeypatch.setattr(auto_trader, "get_db", lambda: db)
    return db


def test_paper_trading_isolation_slippage_trailing_partial_and_alerts(paper_db):
    # Open a paper trade with zero Groww connection -> completely isolated from live broker_orders/auto_trades
    trade = asyncio.run(
        paper_trader.open_paper_trade(
            user_id="u_paper",
            symbol="RELIANCE",
            side="BUY",
            quantity=10,
            market_price=1000.0,
            stop_loss=980.0,
            target=1080.0,
            product="MIS",
            strategy="Trend Following",
            entry_atr=10.0,
        )
    )
    assert trade["entry_price"] > 1000.0  # Slippage applied
    assert trade["charges_paid"] > 0
    assert len(paper_db.broker_orders.docs) == 0
    assert len(paper_db.auto_trades.docs) == 0

    # Price moves to 1035 (+1.75R): triggers partial exit (5 shares) + ATR trailing SL update
    m_res = asyncio.run(
        paper_trader.manage_paper_positions(
            "u_paper",
            quotes_by_symbol={"RELIANCE": {"last_price": 1035.0}},
            atr_by_symbol={"RELIANCE": 10.0},
        )
    )
    assert m_res["partial_exits"] == 1
    assert m_res["stops_updated"] == 1
    t_mid = asyncio.run(paper_db.paper_trades.find_one({"_id": trade["id"]}))
    assert t_mid["remaining_quantity"] == 5
    assert t_mid["stop_loss"] > 980.0

    # Price hits target 1085 -> closes remaining 5 shares
    m_res2 = asyncio.run(
        paper_trader.manage_paper_positions(
            "u_paper",
            quotes_by_symbol={"RELIANCE": {"last_price": 1085.0}},
            atr_by_symbol={"RELIANCE": 10.0},
        )
    )
    assert len(m_res2["closed"]) == 1
    t_end = asyncio.run(paper_db.paper_trades.find_one({"_id": trade["id"]}))
    assert t_end["status"] == "CLOSED"
    assert t_end["realized_pnl"] > 0

    # Alerts recorded & isolated per user
    alerts_u1 = asyncio.run(notifications.get_notifications(current_user={"_id": "u_paper"}))
    alerts_u2 = asyncio.run(notifications.get_notifications(current_user={"_id": "u_other"}))
    assert len(alerts_u1["alerts"]) >= 3
    assert alerts_u2["alerts"] == []


def test_live_enable_requires_explicit_confirmation(paper_db):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            auto_trader.enable_live_trading(
                auto_trader.LiveEnableRequest(confirm_live_trading=False),
                current_user={"_id": "u_paper"},
            )
        )
    assert exc.value.status_code == 400
