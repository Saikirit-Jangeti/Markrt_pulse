import os
import time
import uuid
import asyncio
import base64
import hashlib
from datetime import datetime
from typing import Optional, Dict, Any, List

import requests
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from cryptography.fernet import Fernet
from growwapi import GrowwAPI
from growwapi.groww.exceptions import (
    GrowwAPIAuthenticationException,
    GrowwAPIAuthorisationException,
    GrowwAPIRateLimitException,
    GrowwAPITimeoutException,
    GrowwAPIException,
)

from database import get_db
from auth import get_current_user

router = APIRouter()

SECRET_KEY = os.getenv("SECRET_KEY") or "marketpulse-dev-ephemeral-secret-change-in-env"


# ── Explicit Order State Machine ─────────────────────────────────────────────

class OrderState:
    PENDING = "PENDING"
    SUBMITTED = "SUBMITTED"
    OPEN = "OPEN"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCEL_PENDING = "CANCEL_PENDING"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    EXIT_PENDING = "EXIT_PENDING"
    EXITED = "EXITED"
    ERROR = "ERROR"


TERMINAL_ORDER_STATES = {
    OrderState.FILLED,
    OrderState.CANCELLED,
    OrderState.REJECTED,
    OrderState.EXITED,
    OrderState.ERROR,
}

ACTIVE_ORDER_STATES = {
    OrderState.PENDING,
    OrderState.SUBMITTED,
    OrderState.OPEN,
    OrderState.PARTIALLY_FILLED,
    OrderState.CANCEL_PENDING,
    OrderState.EXIT_PENDING,
}


def map_groww_order_status(raw_status: Optional[str], filled_qty: int = 0, total_qty: int = 0) -> str:
    s = (raw_status or "").upper().strip()
    if s in ("COMPLETE", "COMPLETED", "EXECUTED", "FILLED", "TRADED"):
        if total_qty > 0 and 0 < filled_qty < total_qty:
            return OrderState.PARTIALLY_FILLED
        return OrderState.FILLED
    if s in ("PARTIAL", "PARTIALLY_FILLED", "PARTIAL_FILLED"):
        return OrderState.PARTIALLY_FILLED
    if s in ("REJECTED", "FAILED"):
        return OrderState.REJECTED
    if s in ("CANCELLED", "CANCELED", "EXPIRED"):
        return OrderState.CANCELLED
    if s in ("CANCEL_PENDING",):
        return OrderState.CANCEL_PENDING
    if s in ("OPEN", "PENDING", "TRIGGER_PENDING", "AFTER_MARKET_ORDER_REQ_RECEIVED", "ACK"):
        if total_qty > 0 and 0 < filled_qty < total_qty:
            return OrderState.PARTIALLY_FILLED
        return OrderState.OPEN
    if s in ("NEW", "SUBMITTED", "CREATED"):
        return OrderState.SUBMITTED
    return OrderState.OPEN if s else OrderState.SUBMITTED


# ── Credential Encryption ────────────────────────────────────────────────────

def _get_fernet() -> Fernet:
    digest = hashlib.sha256(SECRET_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_token(raw: str) -> str:
    return _get_fernet().encrypt(raw.encode("utf-8")).decode("utf-8")


def decrypt_token(enc: str) -> str:
    return _get_fernet().decrypt(enc.encode("utf-8")).decode("utf-8")


def mask_secret(val: str) -> str:
    if not val or len(val) <= 8:
        return "****"
    return f"{val[:4]}...{val[-4:]}"


# ── Pydantic Models ──────────────────────────────────────────────────────────

class GrowwConnectRequest(BaseModel):
    access_token: Optional[str] = None
    api_key: Optional[str] = None
    api_secret: Optional[str] = None
    totp: Optional[str] = None
    static_ip: Optional[str] = None
    static_ip_verified: bool = False
    algo_compliance_acknowledged: bool = False


class GrowwComplianceRequest(BaseModel):
    static_ip: Optional[str] = None
    static_ip_verified: bool = False
    algo_compliance_acknowledged: bool = False


class ModifyBrokerOrderRequest(BaseModel):
    quantity: int = Field(..., ge=1, le=100000)
    order_type: str = Field("LIMIT", pattern="^(MARKET|LIMIT|SL|SL_M)$")
    price: Optional[float] = None
    trigger_price: Optional[float] = None


class SellBrokerPositionRequest(BaseModel):
    symbol: str
    quantity: int = Field(..., ge=1, le=100000)
    product: str = Field("CNC", pattern="^(CNC|MIS)$")
    order_type: str = Field("MARKET", pattern="^(MARKET|LIMIT)$")
    price: Optional[float] = None


def apply_groww_proxy_if_configured() -> bool:
    """Configure HTTP(S)_PROXY from GROWW_PROXY_URL env var for static IP routing without logging secrets."""
    proxy = (os.getenv("GROWW_PROXY_URL") or "").strip()
    if proxy:
        os.environ.setdefault("HTTP_PROXY", proxy)
        os.environ.setdefault("HTTPS_PROXY", proxy)
        return True
    return False


# ── Account & Audit Helpers ──────────────────────────────────────────────────

async def _record_risk_event(user_id: str, event_type: str, severity: str, message: str, details: Optional[Dict[str, Any]] = None):
    db = get_db()
    await db.risk_events.insert_one({
        "user_id": user_id,
        "event_type": event_type,
        "severity": severity,
        "message": message,
        "details": details or {},
        "created_at": datetime.utcnow(),
    })


async def _mark_token_expired(user_id: str, reason: str):
    db = get_db()
    now = datetime.utcnow()
    await db.broker_accounts.update_one(
        {"user_id": user_id, "broker": "groww"},
        {"$set": {"token_expired": True, "reconciliation_blocked": True, "last_error": reason, "updated_at": now}},
    )
    await db.auto_trader_configs.update_one(
        {"user_id": user_id},
        {"$set": {"enabled": False, "updated_at": now}},
    )
    await _record_risk_event(user_id, "BROKER_AUTH_EXPIRED", "CRITICAL", f"Groww credentials expired or rejected: {reason}")


async def get_user_groww_account(user_id: str) -> Optional[Dict[str, Any]]:
    db = get_db()
    return await db.broker_accounts.find_one({"user_id": user_id, "broker": "groww"})


_GROWW_CLIENT_CACHE: Dict[tuple, Any] = {}


async def get_user_groww_client(user_id: str, client_factory=GrowwAPI) -> Optional[GrowwAPI]:
    acct = await get_user_groww_account(user_id)
    if not acct or not acct.get("connected") or not acct.get("encrypted_token") or acct.get("token_expired"):
        return None
    enc = acct["encrypted_token"]
    if client_factory is GrowwAPI:
        cached = _GROWW_CLIENT_CACHE.get((user_id, enc))
        if cached is not None:
            return cached
    try:
        token = decrypt_token(enc)
        client = await asyncio.to_thread(client_factory, token)
        if client_factory is GrowwAPI:
            _GROWW_CLIENT_CACHE[(user_id, enc)] = client
        return client
    except Exception:
        return None


def _is_auth_error(exc: Exception) -> bool:
    if isinstance(exc, (GrowwAPIAuthenticationException, GrowwAPIAuthorisationException)):
        return True
    msg = str(exc).lower()
    return "401" in msg or "403" in msg or "unauthori" in msg or "token" in msg and "expir" in msg


def _is_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, (GrowwAPITimeoutException, requests.exceptions.Timeout, TimeoutError, asyncio.TimeoutError)):
        return True
    msg = str(exc).lower()
    return "timed out" in msg or "timeout" in msg or "504" in msg


def _is_rate_limit_error(exc: Exception) -> bool:
    if isinstance(exc, GrowwAPIRateLimitException):
        return True
    return "429" in str(exc) or "rate limit" in str(exc).lower()


async def _call_groww_with_safety(user_id: str, fn, *args, retries: int = 1, **kwargs):
    attempt = 0
    while True:
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except Exception as exc:
            if _is_auth_error(exc):
                await _mark_token_expired(user_id, str(exc))
                raise HTTPException(status_code=401, detail=f"Groww authentication expired: {exc}")
            if _is_rate_limit_error(exc) and attempt < retries:
                attempt += 1
                await asyncio.sleep(0.8 * attempt)
                continue
            raise


# ── Market Data & Margin Helpers ─────────────────────────────────────────────

def _fetch_groww_snapshot(client: GrowwAPI) -> Dict[str, Any]:
    profile = {}
    try:
        profile = client.get_user_profile(timeout=10)
    except Exception:
        profile = {}

    margins = client.get_available_margin_details(timeout=10)

    try:
        holdings = client.get_holdings_for_user(timeout=10)
    except Exception:
        holdings = {}

    try:
        positions = client.get_positions_for_user(segment=GrowwAPI.SEGMENT_CASH, timeout=10)
    except Exception:
        positions = {}

    try:
        orders = client.get_order_list(page=0, page_size=50, segment=GrowwAPI.SEGMENT_CASH, timeout=10)
    except Exception:
        orders = {}

    return {
        "profile": profile,
        "margins": margins,
        "holdings": holdings,
        "positions": positions,
        "orders": orders,
    }


async def get_live_quote(symbol: str, user_id: str) -> Optional[Dict[str, Any]]:
    sym = symbol.upper().strip().replace(".NS", "")
    client = await get_user_groww_client(user_id)
    if not client:
        return None

    try:
        q = await _call_groww_with_safety(
            user_id,
            client.get_quote,
            trading_symbol=sym,
            exchange=GrowwAPI.EXCHANGE_NSE,
            segment=GrowwAPI.SEGMENT_CASH,
            timeout=8,
        )
        ltp = q.get("last_price") or q.get("ltp")
        if ltp is None:
            return None
        ohlc = q.get("ohlc") or {}
        prev_close = ohlc.get("close") or ltp
        return {
            "symbol": sym,
            "source": "groww_live",
            "last_price": round(float(ltp), 2),
            "prev_close": round(float(prev_close), 2),
            "change": round(float(q.get("day_change") or 0), 2),
            "change_pct": round(float(q.get("day_change_perc") or 0), 2),
            "day_high": round(float(ohlc.get("high") or ltp), 2),
            "day_low": round(float(ohlc.get("low") or ltp), 2),
            "volume": int(q.get("volume") or 0),
            "timestamp": datetime.utcnow().isoformat(),
            "raw": q,
        }
    except HTTPException:
        return None
    except Exception:
        return None


async def fetch_live_groww_cash(user_id: str, product: str = "MIS") -> float:
    client = await get_user_groww_client(user_id)
    if not client:
        return 0.0
    try:
        margins = await _call_groww_with_safety(user_id, client.get_available_margin_details, timeout=10)
        eq = margins.get("equity_margin_details") or {}
        if product == "CNC":
            val = eq.get("cnc_balance_available")
        elif product == "MIS":
            val = eq.get("mis_balance_available")
        else:
            val = margins.get("clear_cash")
        if val is None:
            val = margins.get("clear_cash") or 0.0
        return round(float(val), 2)
    except Exception:
        return 0.0


# ── Order Execution Engine (State Machine + Idempotency + Reconciliation) ────

def _extract_order_fields(resp: Dict[str, Any], fallback_qty: int = 0) -> Dict[str, Any]:
    if not isinstance(resp, dict):
        return {"groww_order_id": None, "raw_status": "UNKNOWN", "filled_quantity": 0, "average_fill_price": None}
    gid = resp.get("groww_order_id") or resp.get("order_id")
    raw_status = resp.get("order_status") or resp.get("status")
    filled_qty = int(resp.get("filled_quantity") or resp.get("traded_quantity") or 0)
    avg_price = resp.get("average_fill_price") or resp.get("average_price") or resp.get("price")
    avg_price = round(float(avg_price), 2) if avg_price not in (None, 0, 0.0) else None
    remaining = resp.get("remaining_quantity")
    if remaining is None and total_or_fallback(resp, fallback_qty) > 0:
        remaining = max(0, total_or_fallback(resp, fallback_qty) - filled_qty)
    return {
        "groww_order_id": gid,
        "raw_status": raw_status,
        "filled_quantity": filled_qty,
        "remaining_quantity": int(remaining or 0),
        "average_fill_price": avg_price,
    }


def total_or_fallback(resp: Dict[str, Any], fallback: int) -> int:
    try:
        return int(resp.get("quantity") or fallback)
    except Exception:
        return fallback


def _serialize_order(doc: Dict[str, Any]) -> Dict[str, Any]:
    out = {**doc, "id": str(doc.pop("_id"))}
    for k in ("created_at", "submitted_at", "filled_at", "updated_at"):
        if isinstance(out.get(k), datetime):
            out[k] = out[k].isoformat()
    return out


async def submit_broker_order(
    user_id: str,
    symbol: str,
    side: str,
    quantity: int,
    product: str,
    order_type: str = GrowwAPI.ORDER_TYPE_MARKET,
    exchange: str = GrowwAPI.EXCHANGE_NSE,
    segment: str = GrowwAPI.SEGMENT_CASH,
    validity: str = GrowwAPI.VALIDITY_DAY,
    price: float = 0.0,
    trigger_price: Optional[float] = None,
    internal_trade_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    purpose: str = "ENTRY",
    client_override: Optional[Any] = None,
    confirm_polls: int = 2,
) -> Dict[str, Any]:
    """
    Validated, idempotent, state-machine-backed Groww order submission.
    Never retries blindly on timeout — reconciles via get_order_status_by_reference first.
    """
    db = get_db()
    sym = symbol.upper().strip().replace(".NS", "")
    side_u = side.upper().strip()
    prod_u = product.upper().strip()

    if not sym:
        raise HTTPException(status_code=400, detail="Symbol is required.")
    if side_u not in ("BUY", "SELL"):
        raise HTTPException(status_code=400, detail="Side must be BUY or SELL.")
    if prod_u not in ("MIS", "CNC"):
        raise HTTPException(status_code=400, detail="Product must be MIS or CNC.")
    if int(quantity) < 1:
        raise HTTPException(status_code=400, detail="Quantity must be at least 1.")
    if order_type in (GrowwAPI.ORDER_TYPE_STOP_LOSS, GrowwAPI.ORDER_TYPE_STOP_LOSS_MARKET) and not trigger_price:
        raise HTTPException(status_code=400, detail="Stop-loss orders require trigger_price.")

    acct = await get_user_groww_account(user_id)
    if not client_override:
        if not acct or not acct.get("connected") or acct.get("token_expired"):
            raise HTTPException(status_code=400, detail="Groww account is disconnected or token expired.")
        if acct.get("reconciliation_blocked") and purpose == "ENTRY":
            raise HTTPException(
                status_code=409,
                detail="New entries are blocked until Groww broker reconciliation succeeds (/broker/reconcile).",
            )

    client = client_override or await get_user_groww_client(user_id)
    if not client:
        raise HTTPException(status_code=400, detail="Groww client unavailable.")

    # Duplicate-order prevention via idempotency_key
    if idempotency_key:
        existing = await db.broker_orders.find_one({
            "user_id": user_id,
            "idempotency_key": idempotency_key,
            "state": {"$nin": [OrderState.REJECTED, OrderState.CANCELLED, OrderState.ERROR]},
        })
        if existing:
            return _serialize_order(existing)

    now = datetime.utcnow()
    order_ref = f"MP{uuid.uuid4().hex[:14].upper()}"
    trade_id = internal_trade_id or f"TRD-{uuid.uuid4().hex[:12].upper()}"

    order_doc: Dict[str, Any] = {
        "user_id": user_id,
        "internal_trade_id": trade_id,
        "idempotency_key": idempotency_key,
        "order_reference_id": order_ref,
        "groww_order_id": None,
        "purpose": purpose,
        "symbol": sym,
        "exchange": exchange,
        "segment": segment,
        "product": prod_u,
        "side": side_u,
        "order_type": order_type,
        "validity": validity,
        "quantity": int(quantity),
        "filled_quantity": 0,
        "remaining_quantity": int(quantity),
        "requested_price": round(float(price or 0.0), 2),
        "trigger_price": round(float(trigger_price), 2) if trigger_price is not None else None,
        "average_fill_price": None,
        "state": OrderState.PENDING,
        "broker_raw_status": None,
        "rejection_reason": None,
        "latency_ms": None,
        "broker_response": None,
        "status_history": [{"state": OrderState.PENDING, "at": now.isoformat(), "note": "Order created"}],
        "created_at": now,
        "submitted_at": None,
        "filled_at": None,
        "updated_at": now,
    }
    ins = await db.broker_orders.insert_one(order_doc)
    order_oid = ins.inserted_id

    groww_product = GrowwAPI.PRODUCT_CNC if prod_u == "CNC" else GrowwAPI.PRODUCT_MIS
    groww_side = GrowwAPI.TRANSACTION_TYPE_BUY if side_u == "BUY" else GrowwAPI.TRANSACTION_TYPE_SELL

    t0 = time.perf_counter()
    raw_resp = None
    timed_out = False

    try:
        raw_resp = await _call_groww_with_safety(
            user_id,
            client.place_order,
            validity=validity,
            exchange=exchange,
            order_type=order_type,
            product=groww_product,
            quantity=int(quantity),
            segment=segment,
            trading_symbol=sym,
            transaction_type=groww_side,
            order_reference_id=order_ref,
            price=float(price or 0.0),
            trigger_price=float(trigger_price) if trigger_price is not None else None,
            timeout=15,
        )
    except HTTPException as he:
        await db.broker_orders.update_one(
            {"_id": order_oid},
            {
                "$set": {
                    "state": OrderState.ERROR,
                    "rejection_reason": he.detail,
                    "updated_at": datetime.utcnow(),
                },
                "$push": {"status_history": {"state": OrderState.ERROR, "at": datetime.utcnow().isoformat(), "note": he.detail}},
            },
        )
        raise
    except Exception as exc:
        if _is_timeout_error(exc):
            timed_out = True
        else:
            err_msg = str(exc)
            await db.broker_orders.update_one(
                {"_id": order_oid},
                {
                    "$set": {
                        "state": OrderState.REJECTED if isinstance(exc, GrowwAPIException) else OrderState.ERROR,
                        "rejection_reason": err_msg,
                        "updated_at": datetime.utcnow(),
                    },
                    "$push": {"status_history": {"state": OrderState.REJECTED, "at": datetime.utcnow().isoformat(), "note": err_msg}},
                },
            )
            raise HTTPException(status_code=502, detail=f"Groww order failed: {err_msg}")

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    # Timeout Reconciliation: NEVER retry blindly — query by reference ID
    if timed_out:
        try:
            ref_resp = await asyncio.to_thread(
                client.get_order_status_by_reference,
                segment=segment,
                order_reference_id=order_ref,
                timeout=10,
            )
            raw_resp = ref_resp
        except Exception as rec_exc:
            err_msg = f"Order timed out and reference reconciliation failed: {rec_exc}"
            await db.broker_orders.update_one(
                {"_id": order_oid},
                {
                    "$set": {
                        "state": OrderState.ERROR,
                        "rejection_reason": err_msg,
                        "latency_ms": latency_ms,
                        "updated_at": datetime.utcnow(),
                    },
                    "$push": {"status_history": {"state": OrderState.ERROR, "at": datetime.utcnow().isoformat(), "note": err_msg}},
                },
            )
            await _record_risk_event(user_id, "ORDER_TIMEOUT_RECONCILE_FAILED", "HIGH", err_msg, {"order_reference_id": order_ref})
            raise HTTPException(status_code=504, detail=err_msg)

    parsed = _extract_order_fields(raw_resp, fallback_qty=int(quantity))
    groww_order_id = parsed["groww_order_id"]
    state = map_groww_order_status(parsed["raw_status"], parsed["filled_quantity"], int(quantity))
    if not parsed["raw_status"] and groww_order_id:
        state = OrderState.SUBMITTED

    submit_time = datetime.utcnow()
    await db.broker_orders.update_one(
        {"_id": order_oid},
        {
            "$set": {
                "groww_order_id": groww_order_id,
                "state": state,
                "broker_raw_status": parsed["raw_status"],
                "filled_quantity": parsed["filled_quantity"],
                "remaining_quantity": parsed["remaining_quantity"],
                "average_fill_price": parsed["average_fill_price"],
                "latency_ms": latency_ms,
                "broker_response": raw_resp,
                "submitted_at": submit_time,
                "updated_at": submit_time,
            },
            "$push": {
                "status_history": {
                    "state": state,
                    "at": submit_time.isoformat(),
                    "note": f"Submitted ({parsed['raw_status'] or 'ACK'})",
                }
            },
        },
    )

    # Confirm execution state via get_order_detail for MARKET orders (or when not yet terminal)
    if groww_order_id and state not in TERMINAL_ORDER_STATES and confirm_polls > 0:
        for _ in range(confirm_polls):
            await asyncio.sleep(0.35)
            try:
                detail = await asyncio.to_thread(
                    client.get_order_detail,
                    segment=segment,
                    groww_order_id=groww_order_id,
                    timeout=8,
                )
                d_parsed = _extract_order_fields(detail, fallback_qty=int(quantity))
                new_state = map_groww_order_status(
                    d_parsed["raw_status"], d_parsed["filled_quantity"], int(quantity)
                )
                now_poll = datetime.utcnow()
                update_fields: Dict[str, Any] = {
                    "state": new_state,
                    "broker_raw_status": d_parsed["raw_status"],
                    "filled_quantity": d_parsed["filled_quantity"],
                    "remaining_quantity": d_parsed["remaining_quantity"],
                    "average_fill_price": d_parsed["average_fill_price"],
                    "rejection_reason": detail.get("remark") or detail.get("rejection_reason"),
                    "broker_response": detail,
                    "updated_at": now_poll,
                }
                if new_state == OrderState.FILLED:
                    update_fields["filled_at"] = now_poll
                await db.broker_orders.update_one(
                    {"_id": order_oid},
                    {
                        "$set": update_fields,
                        "$push": {"status_history": {"state": new_state, "at": now_poll.isoformat(), "note": "Detail poll"}},
                    },
                )
                state = new_state
                if new_state in TERMINAL_ORDER_STATES:
                    break
            except Exception:
                break

    final_doc = await db.broker_orders.find_one({"_id": order_oid})
    return _serialize_order(final_doc)


async def cancel_broker_order(user_id: str, groww_order_id: str, segment: str = GrowwAPI.SEGMENT_CASH, client_override: Optional[Any] = None) -> Dict[str, Any]:
    db = get_db()
    client = client_override or await get_user_groww_client(user_id)
    if not client:
        raise HTTPException(status_code=400, detail="Groww client unavailable.")

    order_doc = await db.broker_orders.find_one({"user_id": user_id, "groww_order_id": groww_order_id})
    now = datetime.utcnow()
    if order_doc:
        await db.broker_orders.update_one(
            {"_id": order_doc["_id"]},
            {
                "$set": {"state": OrderState.CANCEL_PENDING, "updated_at": now},
                "$push": {"status_history": {"state": OrderState.CANCEL_PENDING, "at": now.isoformat(), "note": "Cancel requested"}},
            },
        )

    try:
        resp = await _call_groww_with_safety(
            user_id,
            client.cancel_order,
            groww_order_id=groww_order_id,
            segment=segment,
            timeout=10,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Cancel failed: {exc}")

    parsed = _extract_order_fields(resp)
    new_state = map_groww_order_status(parsed["raw_status"] or "CANCELLED")
    if order_doc:
        await db.broker_orders.update_one(
            {"_id": order_doc["_id"]},
            {
                "$set": {"state": new_state, "broker_raw_status": parsed["raw_status"], "broker_response": resp, "updated_at": datetime.utcnow()},
                "$push": {"status_history": {"state": new_state, "at": datetime.utcnow().isoformat(), "note": "Broker confirmed cancel"}},
            },
        )
        updated = await db.broker_orders.find_one({"_id": order_doc["_id"]})
        return _serialize_order(updated)
    return {"groww_order_id": groww_order_id, "state": new_state, "broker_response": resp}


async def modify_broker_order(
    user_id: str,
    groww_order_id: str,
    quantity: int,
    order_type: str,
    price: Optional[float] = None,
    trigger_price: Optional[float] = None,
    segment: str = GrowwAPI.SEGMENT_CASH,
    client_override: Optional[Any] = None,
) -> Dict[str, Any]:
    db = get_db()
    client = client_override or await get_user_groww_client(user_id)
    if not client:
        raise HTTPException(status_code=400, detail="Groww client unavailable.")

    try:
        resp = await _call_groww_with_safety(
            user_id,
            client.modify_order,
            order_type=order_type,
            segment=segment,
            groww_order_id=groww_order_id,
            quantity=int(quantity),
            price=price,
            trigger_price=trigger_price,
            timeout=10,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Order modification failed: {exc}")

    now = datetime.utcnow()
    order_doc = await db.broker_orders.find_one({"user_id": user_id, "groww_order_id": groww_order_id})
    if order_doc:
        await db.broker_orders.update_one(
            {"_id": order_doc["_id"]},
            {
                "$set": {
                    "quantity": int(quantity),
                    "requested_price": round(float(price), 2) if price is not None else order_doc.get("requested_price"),
                    "trigger_price": round(float(trigger_price), 2) if trigger_price is not None else order_doc.get("trigger_price"),
                    "broker_response": resp,
                    "updated_at": now,
                },
                "$push": {"status_history": {"state": order_doc.get("state", OrderState.OPEN), "at": now.isoformat(), "note": f"Modified trigger={trigger_price}"}},
            },
        )
        updated = await db.broker_orders.find_one({"_id": order_doc["_id"]})
        return _serialize_order(updated)
    return {"groww_order_id": groww_order_id, "modified": True, "broker_response": resp}


# ── Startup & On-Demand Broker Reconciliation ────────────────────────────────

async def reconcile_user_broker_state(user_id: str, client_override: Optional[Any] = None) -> Dict[str, Any]:
    """
    Reconcile MongoDB orders and open trades against Groww's authoritative state.
    If mismatches or connection failures occur, blocks new entries until resolved.
    """
    db = get_db()
    now = datetime.utcnow()
    acct = await get_user_groww_account(user_id)
    if not client_override and (not acct or not acct.get("connected") or not acct.get("encrypted_token")):
        return {"reconciled": True, "connected": False, "blocked": False}

    client = client_override or await get_user_groww_client(user_id)
    if not client:
        await db.broker_accounts.update_one(
            {"user_id": user_id, "broker": "groww"},
            {"$set": {"reconciliation_blocked": True, "last_reconciled_at": now, "updated_at": now}},
        )
        return {"reconciled": False, "connected": True, "blocked": True, "reason": "Token expired or missing"}

    try:
        margins = await _call_groww_with_safety(user_id, client.get_available_margin_details, timeout=10)
        pos_resp = await _call_groww_with_safety(user_id, client.get_positions_for_user, segment=GrowwAPI.SEGMENT_CASH, timeout=10)
        ord_resp = await _call_groww_with_safety(user_id, client.get_order_list, page=0, page_size=50, segment=GrowwAPI.SEGMENT_CASH, timeout=10)
    except Exception as exc:
        reason = f"Broker reconciliation failed: {exc}"
        await db.broker_accounts.update_one(
            {"user_id": user_id, "broker": "groww"},
            {"$set": {"reconciliation_blocked": True, "last_error": reason, "last_reconciled_at": now, "updated_at": now}},
        )
        await _record_risk_event(user_id, "RECONCILIATION_FAILURE", "CRITICAL", reason)
        return {"reconciled": False, "blocked": True, "reason": reason}

    broker_orders_list = ord_resp.get("order_list") if isinstance(ord_resp, dict) else (ord_resp or [])
    broker_positions_list = pos_resp.get("positions") if isinstance(pos_resp, dict) else (pos_resp or [])

    # 1. Reconcile tracked orders with Groww order list
    broker_by_id = {o.get("groww_order_id"): o for o in broker_orders_list if isinstance(o, dict) and o.get("groww_order_id")}
    broker_by_ref = {o.get("order_reference_id"): o for o in broker_orders_list if isinstance(o, dict) and o.get("order_reference_id")}

    db_active_orders = await db.broker_orders.find(
        {"user_id": user_id, "state": {"$in": list(ACTIVE_ORDER_STATES)}}
    ).to_list(100)

    orders_updated = 0
    for dbo in db_active_orders:
        bo = broker_by_id.get(dbo.get("groww_order_id")) or broker_by_ref.get(dbo.get("order_reference_id"))
        if bo:
            parsed = _extract_order_fields(bo, fallback_qty=int(dbo.get("quantity", 0)))
            new_state = map_groww_order_status(parsed["raw_status"], parsed["filled_quantity"], int(dbo.get("quantity", 0)))
            if new_state != dbo.get("state") or parsed["filled_quantity"] != dbo.get("filled_quantity"):
                await db.broker_orders.update_one(
                    {"_id": dbo["_id"]},
                    {
                        "$set": {
                            "groww_order_id": parsed["groww_order_id"] or dbo.get("groww_order_id"),
                            "state": new_state,
                            "broker_raw_status": parsed["raw_status"],
                            "filled_quantity": parsed["filled_quantity"],
                            "remaining_quantity": parsed["remaining_quantity"],
                            "average_fill_price": parsed["average_fill_price"],
                            "updated_at": now,
                        },
                        "$push": {"status_history": {"state": new_state, "at": now.isoformat(), "note": "Startup/manual reconciliation"}},
                    },
                )
                orders_updated += 1

    # 2. Compare net non-zero Groww positions against DB OPEN live auto_trades
    broker_net_qty: Dict[str, int] = {}
    for p in broker_positions_list:
        if not isinstance(p, dict):
            continue
        sym = (p.get("trading_symbol") or "").upper()
        qty = int(p.get("quantity") or 0)
        if sym and qty != 0:
            broker_net_qty[sym] = broker_net_qty.get(sym, 0) + qty

    db_open_trades = await db.auto_trades.find(
        {"user_id": user_id, "mode": "live", "status": "OPEN"}
    ).to_list(100)
    db_net_qty: Dict[str, int] = {}
    for t in db_open_trades:
        sym = (t.get("symbol") or "").upper()
        q = int(t.get("quantity") or 0)
        signed = q if t.get("side") == "BUY" else -q
        db_net_qty[sym] = db_net_qty.get(sym, 0) + signed

    unmatched_broker_positions = []
    for sym, b_qty in broker_net_qty.items():
        if db_net_qty.get(sym, 0) != b_qty:
            unmatched_broker_positions.append({"symbol": sym, "broker_qty": b_qty, "db_qty": db_net_qty.get(sym, 0)})

    stale_db_positions = []
    for t in db_open_trades:
        sym = (t.get("symbol") or "").upper()
        if broker_net_qty.get(sym, 0) == 0:
            stale_db_positions.append(sym)
            await db.auto_trades.update_one(
                {"_id": t["_id"]},
                {"$set": {"status": "RECONCILED_CLOSED", "close_reason": "Closed externally on broker", "closed_at": now, "updated_at": now}},
            )

    blocked = len(unmatched_broker_positions) > 0
    if blocked:
        await _record_risk_event(
            user_id,
            "POSITION_MISMATCH",
            "HIGH",
            f"Unmatched live Groww positions detected: {unmatched_broker_positions}",
            {"unmatched": unmatched_broker_positions},
        )

    await db.broker_accounts.update_one(
        {"user_id": user_id, "broker": "groww"},
        {
            "$set": {
                "margins": margins,
                "token_expired": False,
                "reconciliation_blocked": blocked,
                "unmatched_positions": unmatched_broker_positions,
                "last_reconciled_at": now,
                "last_synced": now,
                "updated_at": now,
            }
        },
    )

    return {
        "reconciled": not blocked,
        "blocked": blocked,
        "orders_updated": orders_updated,
        "unmatched_broker_positions": unmatched_broker_positions,
        "stale_db_positions_closed": stale_db_positions,
        "synced_at": now.isoformat(),
    }


async def reconcile_all_connected_brokers():
    db = get_db()
    accounts = await db.broker_accounts.find({"broker": "groww", "connected": True}).to_list(200)
    for acct in accounts:
        try:
            await reconcile_user_broker_state(acct["user_id"])
        except Exception:
            pass


# ── Broker & Real Groww Wallet Endpoints ─────────────────────────────────────

@router.get("/broker/status")
async def broker_status(current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    acct = await get_user_groww_account(user_id)

    groww_info: Dict[str, Any] = {
        "connected": False,
        "token_masked": None,
        "token_expired": False,
        "reconciliation_blocked": False,
        "unmatched_positions": [],
        "profile": None,
        "margins": None,
        "last_synced": None,
        "last_reconciled_at": None,
    }

    if acct and acct.get("connected") and acct.get("encrypted_token"):
        groww_info["connected"] = True
        groww_info["token_masked"] = acct.get("token_masked")
        groww_info["token_expired"] = bool(acct.get("token_expired", False))
        groww_info["reconciliation_blocked"] = bool(acct.get("reconciliation_blocked", False))
        groww_info["unmatched_positions"] = acct.get("unmatched_positions") or []
        groww_info["static_ip_verified"] = bool(acct.get("static_ip_verified", False))
        groww_info["static_ip_masked"] = mask_secret(acct.get("static_ip") or "") if acct.get("static_ip") else None
        groww_info["algo_compliance_acknowledged"] = bool(acct.get("algo_compliance_acknowledged", False))
        groww_info["proxy_configured"] = bool((os.getenv("GROWW_PROXY_URL") or "").strip())
        groww_info["profile"] = acct.get("profile")
        groww_info["margins"] = acct.get("margins")
        for k in ("last_synced", "last_reconciled_at"):
            val = acct.get(k)
            groww_info[k] = val.isoformat() if isinstance(val, datetime) else val

    return {
        "groww": groww_info,
        "capabilities": {
            "live_orders": (
                groww_info["connected"]
                and not groww_info["token_expired"]
                and groww_info.get("static_ip_verified", False)
                and groww_info.get("algo_compliance_acknowledged", False)
            ),
            "live_quotes": groww_info["connected"] and not groww_info["token_expired"],
            "paper_mode_enabled": False,
            "deposit_url": "https://groww.in/user/balance",
        },
    }


@router.get("/broker/compliance")
async def get_broker_compliance(current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    acct = await get_user_groww_account(user_id)
    return {
        "static_ip_verified": bool(acct and acct.get("static_ip_verified", False)),
        "static_ip_masked": mask_secret(acct.get("static_ip") or "") if (acct and acct.get("static_ip")) else None,
        "algo_compliance_acknowledged": bool(acct and acct.get("algo_compliance_acknowledged", False)),
        "proxy_configured": bool((os.getenv("GROWW_PROXY_URL") or "").strip()),
        "notes": [
            "Groww Trading API requires a registered Static IPv4 address for order placement (SEBI retail algo mandate).",
            "Configure GROWW_PROXY_URL on the backend host if running behind a static egress proxy.",
        ],
    }


@router.post("/broker/compliance")
async def update_broker_compliance(req: GrowwComplianceRequest, current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    now = datetime.utcnow()
    update_doc: Dict[str, Any] = {
        "static_ip_verified": bool(req.static_ip_verified),
        "algo_compliance_acknowledged": bool(req.algo_compliance_acknowledged),
        "updated_at": now,
    }
    if req.static_ip:
        update_doc["static_ip"] = req.static_ip.strip()
    await db.broker_accounts.update_one(
        {"user_id": user_id, "broker": "groww"},
        {"$set": update_doc},
        upsert=True,
    )
    return {
        "message": "Groww compliance metadata updated",
        "static_ip_verified": bool(req.static_ip_verified),
        "algo_compliance_acknowledged": bool(req.algo_compliance_acknowledged),
    }


@router.post("/broker/groww/connect")
async def connect_groww(req: GrowwConnectRequest, current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    token = (req.access_token or "").strip()

    if not token:
        if req.api_key and (req.api_secret or req.totp):
            try:
                auth_resp = await asyncio.to_thread(
                    GrowwAPI.get_access_token,
                    api_key=req.api_key.strip(),
                    totp=req.totp.strip() if req.totp else None,
                    secret=req.api_secret.strip() if req.api_secret else None,
                )
                if isinstance(auth_resp, dict):
                    token = auth_resp.get("token") or auth_resp.get("access_token") or ""
                elif isinstance(auth_resp, str):
                    token = auth_resp.strip()
                else:
                    token = ""
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Groww authentication failed: {e}")
        else:
            raise HTTPException(
                status_code=400,
                detail="Provide a Groww Access Token or API Key with Secret/TOTP.",
            )

    if not token:
        raise HTTPException(status_code=400, detail="Could not obtain a valid Groww access token.")

    try:
        client = GrowwAPI(token)
        snapshot = await asyncio.to_thread(_fetch_groww_snapshot, client)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to verify Groww token: {e}")

    apply_groww_proxy_if_configured()
    now = datetime.utcnow()
    update_fields: Dict[str, Any] = {
        "user_id": user_id,
        "broker": "groww",
        "connected": True,
        "token_expired": False,
        "reconciliation_blocked": False,
        "last_error": None,
        "encrypted_token": encrypt_token(token),
        "token_masked": mask_secret(token),
        "profile": snapshot["profile"],
        "margins": snapshot["margins"],
        "last_synced": now,
        "updated_at": now,
    }
    if req.static_ip:
        update_fields["static_ip"] = req.static_ip.strip()
    if req.static_ip_verified:
        update_fields["static_ip_verified"] = True
    if req.algo_compliance_acknowledged:
        update_fields["algo_compliance_acknowledged"] = True
    await db.broker_accounts.update_one(
        {"user_id": user_id, "broker": "groww"},
        {"$set": update_fields},
        upsert=True,
    )

    reconciliation = await reconcile_user_broker_state(user_id, client_override=client)

    return {
        "message": "Groww account connected successfully",
        "connected": True,
        "token_masked": mask_secret(token),
        "profile": snapshot["profile"],
        "margins": snapshot["margins"],
        "reconciliation": reconciliation,
    }


@router.post("/broker/groww/disconnect")
async def disconnect_groww(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    await db.broker_accounts.update_one(
        {"user_id": user_id, "broker": "groww"},
        {"$set": {"connected": False, "encrypted_token": None, "token_expired": False, "updated_at": datetime.utcnow()}},
    )
    await db.auto_trader_configs.update_one(
        {"user_id": user_id},
        {"$set": {"enabled": False, "updated_at": datetime.utcnow()}},
    )
    return {"message": "Groww disconnected and Autonomous Trader stopped."}


@router.get("/broker/groww/sync")
async def sync_groww_account(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    client = await get_user_groww_client(user_id)
    if not client:
        raise HTTPException(status_code=400, detail="Groww account is not connected or token expired.")

    try:
        snapshot = await _call_groww_with_safety(user_id, _fetch_groww_snapshot, client)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Groww sync failed (token may have expired): {e}")

    now = datetime.utcnow()
    await db.broker_accounts.update_one(
        {"user_id": user_id, "broker": "groww"},
        {
            "$set": {
                "profile": snapshot["profile"],
                "margins": snapshot["margins"],
                "last_synced": now,
                "updated_at": now,
            }
        },
    )
    return {"synced_at": now.isoformat(), **snapshot}


@router.post("/broker/reconcile")
async def trigger_reconcile(current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    return await reconcile_user_broker_state(user_id)


@router.get("/broker/orders")
async def list_broker_orders(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    docs = await db.broker_orders.find({"user_id": user_id}).sort("created_at", -1).to_list(100)
    return {"orders": [_serialize_order(d) for d in docs]}


async def verify_sell_position_or_holding(
    user_id: str,
    symbol: str,
    quantity: int,
    product: str = "CNC",
    client_override: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Ensure CNC SELL orders operate on actual Groww holdings or open long positions,
    preventing unintended naked CNC short rejections or phantom sells.
    """
    sym = symbol.upper().strip().replace(".NS", "")
    client = client_override or await get_user_groww_client(user_id)
    if not client:
        raise HTTPException(status_code=400, detail="Groww account is not connected or token expired.")

    held_qty = 0
    pos_qty = 0
    try:
        h_resp = await _call_groww_with_safety(user_id, client.get_holdings_for_user, timeout=10)
        h_list = h_resp.get("holdings") if isinstance(h_resp, dict) else (h_resp or [])
        for h in h_list:
            if (h.get("trading_symbol") or "").upper().strip() == sym:
                held_qty += int(float(h.get("quantity") or 0))
    except HTTPException:
        raise
    except Exception:
        pass

    try:
        p_resp = await _call_groww_with_safety(user_id, client.get_positions_for_user, segment=GrowwAPI.SEGMENT_CASH, timeout=10)
        p_list = p_resp.get("positions") if isinstance(p_resp, dict) else (p_resp or [])
        for p in p_list:
            if (p.get("trading_symbol") or "").upper().strip() == sym:
                pos_qty += max(0, int(float(p.get("quantity") or 0)))
    except HTTPException:
        raise
    except Exception:
        pass

    available = max(held_qty, pos_qty) if product == "CNC" else pos_qty
    if product == "CNC" and available < quantity:
        raise HTTPException(
            status_code=400,
            detail=f"Insufficient actual Groww CNC holdings/positions for {sym} SELL: available {available}, requested {quantity}.",
        )
    return {"symbol": sym, "held_qty": held_qty, "position_qty": pos_qty, "available": available}


@router.post("/broker/orders/{groww_order_id}/cancel")
async def cancel_order_endpoint(groww_order_id: str, current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    return await cancel_broker_order(user_id, groww_order_id)


@router.post("/broker/orders/{groww_order_id}/modify")
async def modify_order_endpoint(
    groww_order_id: str,
    req: ModifyBrokerOrderRequest,
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    return await modify_broker_order(
        user_id=user_id,
        groww_order_id=groww_order_id,
        quantity=req.quantity,
        order_type=req.order_type,
        price=req.price,
        trigger_price=req.trigger_price,
    )


@router.post("/broker/positions/sell")
async def sell_groww_position_endpoint(
    req: SellBrokerPositionRequest,
    current_user: dict = Depends(get_current_user),
):
    """Execute a real SELL order directly against an existing Groww holding or open position."""
    user_id = str(current_user["_id"])
    sym = req.symbol.upper().strip().replace(".NS", "")
    await verify_sell_position_or_holding(user_id, sym, req.quantity, product=req.product)
    order_type = GrowwAPI.ORDER_TYPE_LIMIT if req.order_type == "LIMIT" else GrowwAPI.ORDER_TYPE_MARKET
    if order_type == GrowwAPI.ORDER_TYPE_LIMIT and (not req.price or req.price <= 0):
        raise HTTPException(status_code=400, detail="Valid limit price required for LIMIT SELL order.")

    order = await submit_broker_order(
        user_id=user_id,
        symbol=sym,
        side="SELL",
        quantity=req.quantity,
        product=req.product,
        order_type=order_type,
        price=req.price,
        purpose="EXIT",
    )
    if order.get("state") in (OrderState.REJECTED, OrderState.CANCELLED, OrderState.ERROR):
        raise HTTPException(
            status_code=502,
            detail=f"Groww SELL order {order.get('state')}: {order.get('rejection_reason') or order.get('error_message')}",
        )
    return {"message": f"Real Groww SELL order submitted for {sym}", "order": order}


@router.get("/wallet")
async def get_real_groww_wallet(current_user: dict = Depends(get_current_user)):
    """Returns real-time Groww Wallet balance, margins, holdings, positions, and orders."""
    db = get_db()
    user_id = str(current_user["_id"])
    acct = await get_user_groww_account(user_id)

    if not acct or not acct.get("connected") or not acct.get("encrypted_token"):
        return {
            "connected": False,
            "token_expired": False,
            "wallet": None,
            "holdings": [],
            "positions": [],
            "orders": [],
            "deposit_url": "https://groww.in/user/balance",
        }

    client = await get_user_groww_client(user_id)
    if not client:
        return {
            "connected": True,
            "token_expired": bool(acct.get("token_expired", True)),
            "wallet": None,
            "holdings": [],
            "positions": [],
            "orders": [],
            "deposit_url": "https://groww.in/user/balance",
        }

    try:
        snapshot = await _call_groww_with_safety(user_id, _fetch_groww_snapshot, client)
        now = datetime.utcnow()
        await db.broker_accounts.update_one(
            {"user_id": user_id, "broker": "groww"},
            {"$set": {"margins": snapshot["margins"], "last_synced": now, "updated_at": now}},
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Unable to fetch live Groww wallet (token may have expired): {e}")

    margins = snapshot["margins"] or {}
    eq = margins.get("equity_margin_details") or {}
    fno = margins.get("fno_margin_details") or {}

    holdings_raw = snapshot["holdings"] or {}
    positions_raw = snapshot["positions"] or {}
    orders_raw = snapshot["orders"] or {}

    holdings = holdings_raw.get("holdings") if isinstance(holdings_raw, dict) else holdings_raw
    positions = positions_raw.get("positions") if isinstance(positions_raw, dict) else positions_raw
    orders = orders_raw.get("order_list") if isinstance(orders_raw, dict) else orders_raw

    return {
        "connected": True,
        "token_expired": False,
        "reconciliation_blocked": bool(acct.get("reconciliation_blocked", False)),
        "synced_at": datetime.utcnow().isoformat(),
        "token_masked": acct.get("token_masked"),
        "profile": snapshot["profile"],
        "wallet": {
            "clear_cash": round(float(margins.get("clear_cash") or 0), 2),
            "net_margin_used": round(float(margins.get("net_margin_used") or 0), 2),
            "cnc_balance_available": round(float(eq.get("cnc_balance_available") or margins.get("clear_cash") or 0), 2),
            "mis_balance_available": round(float(eq.get("mis_balance_available") or margins.get("clear_cash") or 0), 2),
            "collateral_available": round(float(margins.get("collateral_available") or 0), 2),
            "brokerage_and_charges": round(float(margins.get("brokerage_and_charges") or 0), 2),
            "fno_available": round(float(fno.get("option_buy_balance_available") or 0), 2),
        },
        "holdings": holdings or [],
        "positions": positions or [],
        "orders": orders or [],
        "deposit_url": "https://groww.in/user/balance",
    }


@router.get("/broker/quote/{symbol}")
async def broker_quote(symbol: str, current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    quote = await get_live_quote(symbol, user_id=user_id)
    if not quote:
        raise HTTPException(
            status_code=400,
            detail=f"Live Groww quote unavailable for {symbol.upper()}. Ensure Groww is connected.",
        )
    return quote
