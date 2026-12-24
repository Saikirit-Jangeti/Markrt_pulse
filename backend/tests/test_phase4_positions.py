import os
import sys
import asyncio
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import broker
import auto_trader
import risk_manager
import position_manager
from tests.test_phase3_risk import RiskFakeDB


@pytest.fixture
def pos_db(monkeypatch):
    db = RiskFakeDB()
    monkeypatch.setattr(broker, "get_db", lambda: db)
    monkeypatch.setattr(auto_trader, "get_db", lambda: db)
    monkeypatch.setattr(risk_manager, "get_db", lambda: db)
    monkeypatch.setattr(position_manager, "get_db", lambda: db)
    return db


def _seed_user(db, user_id="user_p"):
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


def test_atr_trailing_stop_never_widens_risk():
    # Long: entry 1000, prev_stop 980, highest 1060, atr 10, mult 2.0 -> 1060 - 20 = 1040 (> 980)
    s_long = position_manager.compute_atr_trailing_stop("BUY", 980.0, 1060.0, 995.0, atr=10.0, multiplier=2.0)
    assert s_long == 1040.0
    # If price dips / ATR expands so candidate = 1010 < prev_stop 1040 -> keeps 1040
    s_long_hold = position_manager.compute_atr_trailing_stop("BUY", 1040.0, 1060.0, 995.0, atr=25.0, multiplier=2.0)
    assert s_long_hold == 1040.0

    # Short: entry 1000, prev_stop 1020, lowest 940, atr 10, mult 2.0 -> 940 + 20 = 960 (< 1020)
    s_short = position_manager.compute_atr_trailing_stop("SELL", 1020.0, 1005.0, 940.0, atr=10.0, multiplier=2.0)
    assert s_short == 960.0
    # Never widens above prev_stop 960
    s_short_hold = position_manager.compute_atr_trailing_stop("SELL", 960.0, 1005.0, 940.0, atr=25.0, multiplier=2.0)
    assert s_short_hold == 960.0


def test_breakeven_and_candidate_stop_progression():
    trade = {
        "side": "BUY",
        "entry_price": 1000.0,
        "initial_stop_loss": 980.0,
        "stop_loss": 980.0,
        "highest_price_since_entry": 1000.0,
        "lowest_price_since_entry": 1000.0,
        "stop_method": "ATR_TRAILING",
        "atr_multiplier": 2.0,
        "breakeven_done": False,
    }
    # At 1020 (+1.0R), break-even triggers (~1000.50)
    c1 = position_manager.compute_candidate_stop(trade, ltp=1020.0, atr=10.0)
    assert c1["changed"] is True
    assert c1["breakeven_reached"] is True
    assert c1["new_stop"] == 1000.5

    # At 1050 (+2.5R), ATR trailing (1050 - 20 = 1030) overtakes break-even
    trade["stop_loss"] = 1000.5
    trade["breakeven_done"] = True
    c2 = position_manager.compute_candidate_stop(trade, ltp=1050.0, atr=10.0)
    assert c2["changed"] is True
    assert c2["new_stop"] == 1030.0


def test_entry_places_protective_sl_and_rejection_blocks_entries(pos_db):
    _seed_user(pos_db, "user_p")

    # Case 1: Successful entry + SL_M placement
    client_ok = MagicMock()
    client_ok.place_order.side_effect = [
        {"groww_order_id": "ENT-1", "order_status": "OPEN"},
        {"groww_order_id": "PSL-1", "order_status": "OPEN"},
    ]
    client_ok.get_order_detail.side_effect = [
        {"groww_order_id": "ENT-1", "order_status": "EXECUTED", "filled_quantity": 4, "average_fill_price": 500.0, "quantity": 4},
        {"groww_order_id": "PSL-1", "order_status": "TRIGGER_PENDING", "filled_quantity": 0, "quantity": 4},
    ]

    trade = asyncio.run(
        auto_trader._execute_live_trade(
            user_id="user_p",
            symbol="SBIN",
            side="BUY",
            quantity=4,
            price=500.0,
            product="MIS",
            stop_loss=490.0,
            target=520.0,
            client_override=client_ok,
            entry_atr=5.0,
        )
    )
    assert trade["protective_order_id"] == "PSL-1"
    assert len(pos_db.stop_loss_history.docs) == 1
    assert pos_db.stop_loss_history.docs[0]["method"] == "INITIAL"

    # Case 2: Protective SL rejected -> blocks entries & logs PROTECTIVE_STOP_MISSING
    client_bad_sl = MagicMock()
    client_bad_sl.place_order.side_effect = [
        {"groww_order_id": "ENT-2", "order_status": "OPEN"},
        {"groww_order_id": "PSL-2", "order_status": "OPEN"},
    ]
    client_bad_sl.get_order_detail.side_effect = [
        {"groww_order_id": "ENT-2", "order_status": "EXECUTED", "filled_quantity": 4, "average_fill_price": 500.0, "quantity": 4},
        {"groww_order_id": "PSL-2", "order_status": "REJECTED", "filled_quantity": 0, "remark": "Invalid trigger", "quantity": 4},
    ]

    trade2 = asyncio.run(
        auto_trader._execute_live_trade(
            user_id="user_p",
            symbol="ITC",
            side="BUY",
            quantity=4,
            price=500.0,
            product="MIS",
            stop_loss=490.0,
            target=520.0,
            client_override=client_bad_sl,
        )
    )
    assert trade2["protective_order_state"] == "MISSING"
    rcfg = asyncio.run(pos_db.risk_configs.find_one({"user_id": "user_p"}))
    assert rcfg["entries_paused"] is True
    assert any(e["event_type"] == "PROTECTIVE_STOP_MISSING" for e in pos_db.risk_events.docs)


def test_partial_profit_and_trailing_stop_modify_and_sl_fill_dedup(pos_db):
    _seed_user(pos_db, "user_p")
    asyncio.run(
        pos_db.auto_trades.insert_one({
            "_id": "T-1",
            "user_id": "user_p",
            "internal_trade_id": "TRD-1",
            "symbol": "INFY",
            "side": "BUY",
            "quantity": 4,
            "remaining_quantity": 4,
            "entry_price": 1000.0,
            "current_price": 1000.0,
            "highest_price_since_entry": 1000.0,
            "lowest_price_since_entry": 1000.0,
            "stop_loss": 980.0,
            "initial_stop_loss": 980.0,
            "target": 1060.0,
            "product": "CNC",
            "mode": "live",
            "status": "OPEN",
            "protective_order_id": "PSL-INFY",
            "protective_order_state": "OPEN",
            "stop_method": "ATR_TRAILING",
            "entry_atr": 10.0,
            "atr_multiplier": 2.0,
            "breakeven_done": False,
            "partial_exit_done": False,
            "realized_pnl": 0.0,
            "opened_at": datetime.utcnow(),
        })
    )

    # Price jumps to 1035 (+1.75R): triggers partial exit (2 of 4 shares) + SL qty resize + ATR trailing SL update (1035 - 20 = 1015)
    client = MagicMock()
    client.get_order_detail.return_value = {"groww_order_id": "PSL-INFY", "order_status": "OPEN", "filled_quantity": 0, "quantity": 4}
    client.place_order.return_value = {"groww_order_id": "PART-EXIT-1", "order_status": "EXECUTED", "filled_quantity": 2, "average_fill_price": 1035.0, "quantity": 2}
    client.modify_order.return_value = {"groww_order_id": "PSL-INFY", "order_status": "OPEN"}

    res = asyncio.run(
        position_manager.manage_open_positions(
            "user_p",
            quotes_by_symbol={"INFY": {"last_price": 1035.0}},
            atr_by_symbol={"INFY": 10.0},
            client_override=client,
        )
    )
    assert res["partial_exits"] == 1
    assert res["stops_updated"] == 1

    updated = asyncio.run(pos_db.auto_trades.find_one({"_id": "T-1"}))
    assert updated["remaining_quantity"] == 2
    assert updated["partial_exit_done"] is True
    assert updated["stop_loss"] == 1015.0
    assert updated["realized_pnl"] == 70.0  # (1035 - 1000) * 2
    assert len(pos_db.stop_loss_history.docs) >= 2

    # Next cycle: Broker protective SL order itself already FILLED at 1015 -> must close trade WITHOUT placing duplicate market exit order
    client2 = MagicMock()
    client2.get_order_detail.return_value = {
        "groww_order_id": "PSL-INFY",
        "order_status": "EXECUTED",
        "filled_quantity": 2,
        "average_fill_price": 1015.0,
        "quantity": 2,
    }
    res2 = asyncio.run(
        position_manager.manage_open_positions(
            "user_p",
            quotes_by_symbol={"INFY": {"last_price": 1014.0}},
            client_override=client2,
        )
    )
    assert len(res2["closed"]) == 1
    assert client2.place_order.call_count == 0
    final_t = asyncio.run(pos_db.auto_trades.find_one({"_id": "T-1"}))
    assert final_t["status"] == "CLOSED"
    assert final_t["realized_pnl"] == 100.0  # 70 + (1015 - 1000) * 2
