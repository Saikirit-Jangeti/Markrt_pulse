import os
import sys
import uuid
import asyncio
from datetime import datetime
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from growwapi.groww.exceptions import GrowwAPIAuthenticationException, GrowwAPITimeoutException

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import broker
import auto_trader


# ── Lightweight In-Memory Async MongoDB Mock ────────────────────────────────

class _InsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class _UpdateResult:
    def __init__(self, matched_count, modified_count):
        self.matched_count = matched_count
        self.modified_count = modified_count


def _match_query(doc, query):
    for k, v in query.items():
        val = doc.get(k)
        if isinstance(v, dict):
            if "$nin" in v and val in v["$nin"]:
                return False
            if "$in" in v and val not in v["$in"]:
                return False
            if "$gte" in v and (val is None or val < v["$gte"]):
                return False
        else:
            if val != v:
                return False
    return True


class _FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, field, direction):
        self._docs.sort(key=lambda d: d.get(field) or datetime.min, reverse=(direction < 0))
        return self

    async def to_list(self, limit):
        return [dict(d) for d in self._docs[:limit]]


class FakeCollection:
    def __init__(self):
        self.docs = []

    async def find_one(self, query):
        for d in self.docs:
            if _match_query(d, query):
                return dict(d)
        return None

    def find(self, query):
        matched = [dict(d) for d in self.docs if _match_query(d, query)]
        return _FakeCursor(matched)

    async def insert_one(self, doc):
        copy = dict(doc)
        if "_id" not in copy:
            copy["_id"] = uuid.uuid4().hex
        self.docs.append(copy)
        return _InsertResult(copy["_id"])

    async def update_one(self, query, update, upsert=False):
        for d in self.docs:
            if _match_query(d, query):
                if "$set" in update:
                    for k, v in update["$set"].items():
                        d[k] = v
                if "$push" in update:
                    for k, v in update["$push"].items():
                        d.setdefault(k, []).append(v)
                return _UpdateResult(1, 1)
        if upsert:
            new_doc = dict(query)
            if "$set" in update:
                new_doc.update(update["$set"])
            new_doc["_id"] = uuid.uuid4().hex
            self.docs.append(new_doc)
            return _UpdateResult(1, 1)
        return _UpdateResult(0, 0)


class FakeDB:
    def __init__(self):
        self.broker_accounts = FakeCollection()
        self.broker_orders = FakeCollection()
        self.auto_trades = FakeCollection()
        self.auto_trade_logs = FakeCollection()
        self.auto_trader_configs = FakeCollection()
        self.risk_events = FakeCollection()
        self.stop_loss_history = FakeCollection()


@pytest.fixture
def fake_db(monkeypatch):
    db = FakeDB()
    monkeypatch.setattr(broker, "get_db", lambda: db)
    monkeypatch.setattr(auto_trader, "get_db", lambda: db)
    return db


def _seed_connected_user(db, user_id="user_a"):
    tok = broker.encrypt_token(f"token-{user_id}")
    asyncio.run(
        db.broker_accounts.insert_one({
            "user_id": user_id,
            "broker": "groww",
            "connected": True,
            "token_expired": False,
            "reconciliation_blocked": False,
            "encrypted_token": tok,
            "token_masked": "toke...er_a",
        })
    )


def test_order_state_machine_filled_and_idempotency(fake_db):
    _seed_connected_user(fake_db, "user_a")

    client = MagicMock()
    client.place_order.return_value = {"groww_order_id": "GRW-1001", "order_status": "OPEN"}
    client.get_order_detail.return_value = {
        "groww_order_id": "GRW-1001",
        "order_status": "EXECUTED",
        "filled_quantity": 5,
        "average_fill_price": 2500.5,
        "quantity": 5,
    }

    order1 = asyncio.run(
        broker.submit_broker_order(
            user_id="user_a",
            symbol="RELIANCE",
            side="BUY",
            quantity=5,
            product="MIS",
            idempotency_key="IDEM-KEY-1",
            client_override=client,
            confirm_polls=1,
        )
    )
    assert order1["state"] == broker.OrderState.FILLED
    assert order1["filled_quantity"] == 5
    assert order1["average_fill_price"] == 2500.5
    assert order1["groww_order_id"] == "GRW-1001"
    assert order1["latency_ms"] is not None

    # Duplicate submission with same idempotency_key must NOT call place_order again
    order2 = asyncio.run(
        broker.submit_broker_order(
            user_id="user_a",
            symbol="RELIANCE",
            side="BUY",
            quantity=5,
            product="MIS",
            idempotency_key="IDEM-KEY-1",
            client_override=client,
            confirm_polls=1,
        )
    )
    assert order2["order_reference_id"] == order1["order_reference_id"]
    assert client.place_order.call_count == 1


def test_timeout_reconciles_by_reference_without_duplicate_place(fake_db):
    _seed_connected_user(fake_db, "user_a")

    client = MagicMock()
    client.place_order.side_effect = GrowwAPITimeoutException()
    client.get_order_status_by_reference.return_value = {
        "groww_order_id": "GRW-TIMEOUT-1",
        "order_status": "COMPLETED",
        "filled_quantity": 2,
        "average_fill_price": 1500.0,
        "quantity": 2,
    }

    order = asyncio.run(
        broker.submit_broker_order(
            user_id="user_a",
            symbol="INFY",
            side="BUY",
            quantity=2,
            product="CNC",
            client_override=client,
            confirm_polls=0,
        )
    )
    assert client.place_order.call_count == 1
    assert client.get_order_status_by_reference.call_count == 1
    assert order["state"] == broker.OrderState.FILLED
    assert order["groww_order_id"] == "GRW-TIMEOUT-1"


def test_rejected_order_never_creates_open_trade(fake_db):
    _seed_connected_user(fake_db, "user_a")

    client = MagicMock()
    client.place_order.return_value = {"groww_order_id": "GRW-REJ-1", "order_status": "OPEN"}
    client.get_order_detail.return_value = {
        "groww_order_id": "GRW-REJ-1",
        "order_status": "REJECTED",
        "filled_quantity": 0,
        "remark": "Insufficient margin at exchange",
        "quantity": 3,
    }

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            auto_trader._execute_live_trade(
                user_id="user_a",
                symbol="TCS",
                side="BUY",
                quantity=3,
                price=3800.0,
                product="MIS",
                stop_loss=3740.0,
                target=3920.0,
                client_override=client,
            )
        )
    assert exc.value.status_code == 502
    assert len(fake_db.auto_trades.docs) == 0


def test_expired_token_disables_automation_and_records_risk_event(fake_db):
    _seed_connected_user(fake_db, "user_a")
    asyncio.run(fake_db.auto_trader_configs.insert_one({"user_id": "user_a", "enabled": True, "mode": "live"}))

    client = MagicMock()
    client.place_order.side_effect = GrowwAPIAuthenticationException()

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            broker.submit_broker_order(
                user_id="user_a",
                symbol="SBIN",
                side="BUY",
                quantity=1,
                product="MIS",
                client_override=client,
            )
        )
    assert exc.value.status_code == 401
    acct = asyncio.run(fake_db.broker_accounts.find_one({"user_id": "user_a"}))
    cfg = asyncio.run(fake_db.auto_trader_configs.find_one({"user_id": "user_a"}))
    assert acct["token_expired"] is True
    assert acct["reconciliation_blocked"] is True
    assert cfg["enabled"] is False
    assert any(e["event_type"] == "BROKER_AUTH_EXPIRED" for e in fake_db.risk_events.docs)


def test_startup_reconciliation_updates_orders_and_blocks_on_unmatched_positions(fake_db):
    _seed_connected_user(fake_db, "user_a")
    asyncio.run(
        fake_db.broker_orders.insert_one({
            "user_id": "user_a",
            "order_reference_id": "REF-REC-1",
            "groww_order_id": "GRW-REC-1",
            "symbol": "HDFCBANK",
            "quantity": 4,
            "filled_quantity": 0,
            "state": broker.OrderState.OPEN,
            "status_history": [],
        })
    )

    client = MagicMock()
    client.get_available_margin_details.return_value = {"clear_cash": 50000.0}
    client.get_order_list.return_value = {
        "order_list": [
            {
                "groww_order_id": "GRW-REC-1",
                "order_reference_id": "REF-REC-1",
                "order_status": "EXECUTED",
                "filled_quantity": 4,
                "average_fill_price": 1650.0,
                "quantity": 4,
            }
        ]
    }
    # Groww has an unmatched live position (DB has 0 OPEN trades for HDFCBANK)
    client.get_positions_for_user.return_value = {
        "positions": [{"trading_symbol": "HDFCBANK", "quantity": 4}]
    }

    rec = asyncio.run(broker.reconcile_user_broker_state("user_a", client_override=client))
    assert rec["orders_updated"] == 1
    assert rec["blocked"] is True
    assert rec["unmatched_broker_positions"][0]["symbol"] == "HDFCBANK"

    reconciled_order = asyncio.run(fake_db.broker_orders.find_one({"groww_order_id": "GRW-REC-1"}))
    assert reconciled_order["state"] == broker.OrderState.FILLED

    # New ENTRY order must now be blocked (HTTP 409)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            broker.submit_broker_order(
                user_id="user_a",
                symbol="ITC",
                side="BUY",
                quantity=1,
                product="MIS",
                purpose="ENTRY",
            )
        )
    assert exc.value.status_code == 409


def test_cancel_order_and_user_isolation(fake_db):
    _seed_connected_user(fake_db, "user_a")
    _seed_connected_user(fake_db, "user_b")

    client_a = MagicMock()
    client_a.place_order.return_value = {"groww_order_id": "GRW-A1", "order_status": "OPEN"}
    client_a.get_order_detail.return_value = {"groww_order_id": "GRW-A1", "order_status": "OPEN", "filled_quantity": 0, "quantity": 2}
    client_a.cancel_order.return_value = {"groww_order_id": "GRW-A1", "order_status": "CANCELLED"}

    order_a = asyncio.run(
        broker.submit_broker_order(
            user_id="user_a",
            symbol="AXISBANK",
            side="BUY",
            quantity=2,
            product="MIS",
            client_override=client_a,
            confirm_polls=1,
        )
    )
    assert order_a["state"] == broker.OrderState.OPEN

    cancelled = asyncio.run(broker.cancel_broker_order("user_a", "GRW-A1", client_override=client_a))
    assert cancelled["state"] == broker.OrderState.CANCELLED

    # User B must not see User A's orders
    user_b_orders = asyncio.run(broker.list_broker_orders(current_user={"_id": "user_b"}))
    assert user_b_orders["orders"] == []


def test_partial_fill_and_modify_order(fake_db):
    _seed_connected_user(fake_db, "user_a")

    client = MagicMock()
    client.place_order.return_value = {"groww_order_id": "GRW-PART-1", "order_status": "OPEN"}
    client.get_order_detail.return_value = {
        "groww_order_id": "GRW-PART-1",
        "order_status": "PARTIALLY_FILLED",
        "filled_quantity": 3,
        "average_fill_price": 1200.0,
        "quantity": 10,
    }
    client.modify_order.return_value = {"groww_order_id": "GRW-PART-1", "order_status": "OPEN"}

    order = asyncio.run(
        broker.submit_broker_order(
            user_id="user_a",
            symbol="WIPRO",
            side="BUY",
            quantity=10,
            product="CNC",
            client_override=client,
            confirm_polls=1,
        )
    )
    assert order["state"] == broker.OrderState.PARTIALLY_FILLED
    assert order["filled_quantity"] == 3
    assert order["remaining_quantity"] == 7

    modified = asyncio.run(
        broker.modify_broker_order(
            user_id="user_a",
            groww_order_id="GRW-PART-1",
            quantity=10,
            order_type="SL_M",
            trigger_price=1185.0,
            client_override=client,
        )
    )
    assert modified["trigger_price"] == 1185.0
    assert client.modify_order.call_count == 1
