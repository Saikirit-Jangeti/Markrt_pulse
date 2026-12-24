from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List
import asyncio

from fastapi import APIRouter, Depends, HTTPException
from growwapi import GrowwAPI

from database import get_db
from auth import get_current_user
from broker import (
    OrderState,
    TERMINAL_ORDER_STATES,
    get_user_groww_client,
    get_live_quote,
    submit_broker_order,
    modify_broker_order,
    cancel_broker_order,
    map_groww_order_status,
    _extract_order_fields,
)
from risk_manager import log_risk_event, trigger_kill_switch_internal

router = APIRouter()


# ── Pure Stop-Loss Calculation Helpers (Testable without DB/Broker) ──────────

def compute_atr_trailing_stop(
    side: str,
    previous_stop: float,
    highest_since_entry: float,
    lowest_since_entry: float,
    atr: float,
    multiplier: float = 2.0,
) -> float:
    """
    Long:  max(prev_stop, highest_since_entry - atr * multiplier)
    Short: min(prev_stop, lowest_since_entry + atr * multiplier)
    Never widens risk beyond previous_stop.
    """
    if atr <= 0 or multiplier <= 0:
        return round(previous_stop, 2)
    if side == "BUY":
        candidate = round(highest_since_entry - atr * multiplier, 2)
        return round(max(previous_stop, candidate), 2)
    else:
        candidate = round(lowest_since_entry + atr * multiplier, 2)
        return round(min(previous_stop, candidate), 2)


def compute_breakeven_stop(
    side: str,
    entry_price: float,
    current_price: float,
    previous_stop: float,
    initial_stop: float,
    trigger_r: float = 1.0,
    fee_buffer_pct: float = 0.05,
) -> Optional[float]:
    """Move stop to entry (+ small fee buffer) once favorable move reaches trigger_r * initial_risk."""
    risk = abs(entry_price - initial_stop)
    if risk <= 0:
        return None
    buf = entry_price * (fee_buffer_pct / 100.0)
    if side == "BUY":
        if current_price >= entry_price + risk * trigger_r:
            be = round(entry_price + buf, 2)
            if be > previous_stop and be < current_price:
                return be
    else:
        if current_price <= entry_price - risk * trigger_r:
            be = round(entry_price - buf, 2)
            if be < previous_stop and be > current_price:
                return be
    return None


def compute_candidate_stop(
    trade: Dict[str, Any],
    ltp: float,
    atr: Optional[float] = None,
    swing_level: Optional[float] = None,
    supertrend_level: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Determine the next valid stop-loss using ONLY the method configured on the trade/strategy.
    Guarantees stop never moves in a direction that increases risk.
    """
    side = trade["side"]
    entry = float(trade["entry_price"])
    prev_stop = float(trade.get("stop_loss") or trade.get("initial_stop_loss") or entry)
    init_stop = float(trade.get("initial_stop_loss") or prev_stop)
    high_seen = max(float(trade.get("highest_price_since_entry") or entry), ltp)
    low_seen = min(float(trade.get("lowest_price_since_entry") or entry), ltp)
    method = (trade.get("stop_method") or "ATR_TRAILING").upper()

    best_stop = prev_stop
    reason = None

    # 1. Optional Break-Even check first
    be_trigger_r = float(trade.get("breakeven_trigger_r", 1.0))
    if not trade.get("breakeven_done"):
        be = compute_breakeven_stop(side, entry, ltp, prev_stop, init_stop, trigger_r=be_trigger_r)
        if be is not None:
            best_stop = be
            reason = "Break-even stop activated"

    # 2. Trailing stop activation threshold (default 1.2R favorable move)
    risk = abs(entry - init_stop)
    trail_r = float(trade.get("trailing_activation_r", 1.2))
    favorable = (ltp - entry) if side == "BUY" else (entry - ltp)
    trailing_eligible = risk > 0 and favorable >= risk * trail_r

    if trailing_eligible:
        if method == "ATR_TRAILING" and atr and atr > 0:
            mult = float(trade.get("atr_multiplier", 2.0))
            cand = compute_atr_trailing_stop(side, best_stop, high_seen, low_seen, atr, mult)
            if (side == "BUY" and cand > best_stop and cand < ltp) or (side == "SELL" and cand < best_stop and cand > ltp):
                best_stop = cand
                reason = f"ATR trailing stop ({mult}x ATR)"
        elif method == "SWING" and swing_level and swing_level > 0:
            cand = round(float(swing_level), 2)
            if (side == "BUY" and cand > best_stop and cand < ltp) or (side == "SELL" and cand < best_stop and cand > ltp):
                best_stop = cand
                reason = "Swing level trailing stop"
        elif method == "SUPERTREND" and supertrend_level and supertrend_level > 0:
            cand = round(float(supertrend_level), 2)
            if (side == "BUY" and cand > best_stop and cand < ltp) or (side == "SELL" and cand < best_stop and cand > ltp):
                best_stop = cand
                reason = "Supertrend trailing stop"

    changed = (side == "BUY" and best_stop > prev_stop and best_stop < ltp) or (
        side == "SELL" and best_stop < prev_stop and best_stop > ltp
    )
    return {
        "changed": changed,
        "previous_stop": prev_stop,
        "new_stop": round(best_stop, 2) if changed else prev_stop,
        "reason": reason,
        "breakeven_reached": bool(reason and "Break-even" in reason) or bool(trade.get("breakeven_done")),
        "highest_price_since_entry": round(high_seen, 2),
        "lowest_price_since_entry": round(low_seen, 2),
    }


def check_partial_profit_eligible(trade: Dict[str, Any], ltp: float) -> Optional[Dict[str, Any]]:
    if trade.get("partial_exit_done"):
        return None
    rem_qty = int(trade.get("remaining_quantity") or trade.get("quantity") or 0)
    if rem_qty < 2:
        return None
    partial_r = float(trade.get("partial_profit_r", 1.5))
    partial_frac = float(trade.get("partial_exit_fraction", 0.5))
    entry = float(trade["entry_price"])
    init_stop = float(trade.get("initial_stop_loss") or trade["stop_loss"])
    risk = abs(entry - init_stop)
    if risk <= 0:
        return None
    favorable = (ltp - entry) if trade["side"] == "BUY" else (entry - ltp)
    if favorable >= risk * partial_r:
        book_qty = max(1, int(rem_qty * partial_frac))
        if book_qty >= rem_qty:
            book_qty = rem_qty - 1
        if book_qty >= 1:
            return {"book_qty": book_qty, "remaining_qty": rem_qty - book_qty, "r_multiple": round(favorable / risk, 2)}
    return None


# ── DB History Helper ────────────────────────────────────────────────────────

async def _record_stop_history(
    user_id: str,
    trade_id: str,
    symbol: str,
    previous_stop: Optional[float],
    new_stop: float,
    method: str,
    protective_order_id: Optional[str],
    broker_confirmed: bool,
    note: str = "",
):
    db = get_db()
    await db.stop_loss_history.insert_one({
        "user_id": user_id,
        "trade_id": str(trade_id),
        "symbol": symbol,
        "previous_stop": previous_stop,
        "new_stop": new_stop,
        "method": method,
        "protective_order_id": protective_order_id,
        "broker_confirmed": broker_confirmed,
        "note": note,
        "created_at": datetime.utcnow(),
    })


async def _handle_missing_protective_stop(user_id: str, trade: Dict[str, Any], reason: str, client_override: Optional[Any] = None):
    """
    If a protective stop order is rejected or missing:
    block additional entries, log CRITICAL event, and trigger emergency risk procedure.
    """
    db = get_db()
    now = datetime.utcnow()
    await db.risk_configs.update_one(
        {"user_id": user_id},
        {"$set": {"entries_paused": True, "updated_at": now}},
        upsert=True,
    )
    await log_risk_event(
        user_id,
        "PROTECTIVE_STOP_MISSING",
        "CRITICAL",
        f"{trade['symbol']}: Protective stop missing or rejected ({reason}). Blocking new entries.",
        {"trade_id": str(trade.get("_id")), "symbol": trade["symbol"]},
    )
    await db.auto_trades.update_one(
        {"_id": trade["_id"]},
        {"$set": {"protective_order_state": "MISSING", "updated_at": now}},
    )
    if not client_override:
        await trigger_kill_switch_internal(user_id, reason=f"Protective stop missing for {trade['symbol']}: {reason}", square_off=True)


# ── Broker-Side Protective Stop Placement & Modification ─────────────────────

async def place_protective_stop_order(
    trade: Dict[str, Any],
    client_override: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """
    Places a broker-held SL_M protective order on Groww for an open position.
    If rejected/failed, pauses new entries and triggers emergency procedure.
    """
    db = get_db()
    user_id = trade["user_id"]
    sym = trade["symbol"]
    qty = int(trade.get("remaining_quantity") or trade["quantity"])
    exit_side = "SELL" if trade["side"] == "BUY" else "BUY"
    stop_price = float(trade["stop_loss"])
    product = trade.get("product", "MIS")

    try:
        sl_order = await submit_broker_order(
            user_id=user_id,
            symbol=sym,
            side=exit_side,
            quantity=qty,
            product=product,
            order_type=GrowwAPI.ORDER_TYPE_STOP_LOSS_MARKET,
            trigger_price=stop_price,
            price=0.0,
            internal_trade_id=trade.get("internal_trade_id"),
            idempotency_key=f"PSL-{trade['_id']}-{qty}",
            purpose="PROTECTIVE_SL",
            client_override=client_override,
            confirm_polls=1,
        )
    except Exception as exc:
        await _handle_missing_protective_stop(user_id, trade, str(exc), client_override=client_override)
        return None

    state = sl_order.get("state")
    gid = sl_order.get("groww_order_id")
    if state in (OrderState.REJECTED, OrderState.CANCELLED, OrderState.ERROR) or not gid:
        reason = sl_order.get("rejection_reason") or f"State={state}"
        await _handle_missing_protective_stop(user_id, trade, reason, client_override=client_override)
        return None

    now = datetime.utcnow()
    await db.auto_trades.update_one(
        {"_id": trade["_id"]},
        {
            "$set": {
                "protective_order_id": gid,
                "protective_order_state": state,
                "previous_stop_loss": stop_price,
                "updated_at": now,
            }
        },
    )
    await _record_stop_history(
        user_id=user_id,
        trade_id=str(trade["_id"]),
        symbol=sym,
        previous_stop=None,
        new_stop=stop_price,
        method="INITIAL",
        protective_order_id=gid,
        broker_confirmed=True,
        note="Initial broker-held SL_M placed",
    )
    return sl_order


async def update_protective_stop_order(
    trade: Dict[str, Any],
    new_stop: float,
    new_qty: Optional[int] = None,
    method: str = "ATR_TRAILING",
    note: str = "",
    breakeven_reached: bool = False,
    client_override: Optional[Any] = None,
) -> bool:
    """
    Safe broker-first stop-loss modification:
    1. Validate new stop does not widen risk.
    2. Confirm existing protective order is still open/valid on Groww.
    3. Modify broker order (or controlled cancel-and-replace).
    4. Update MongoDB only after confirmed broker response.
    """
    db = get_db()
    user_id = trade["user_id"]
    sym = trade["symbol"]
    side = trade["side"]
    prev_stop = float(trade["stop_loss"])
    qty = int(new_qty or trade.get("remaining_quantity") or trade["quantity"])
    gid = trade.get("protective_order_id")

    # 1. Validate direction
    if new_qty is None:
        if (side == "BUY" and new_stop <= prev_stop) or (side == "SELL" and new_stop >= prev_stop):
            return False

    client = client_override or await get_user_groww_client(user_id)
    if not client:
        return False

    if not gid:
        await _handle_missing_protective_stop(user_id, trade, "Missing protective_order_id", client_override=client_override)
        return False

    # 2. Verify existing order state on Groww
    try:
        detail = await asyncio.to_thread(
            client.get_order_detail,
            segment=GrowwAPI.SEGMENT_CASH,
            groww_order_id=gid,
            timeout=8,
        )
        parsed = _extract_order_fields(detail, fallback_qty=qty)
        cur_state = map_groww_order_status(parsed["raw_status"], parsed["filled_quantity"], qty)
        if cur_state in (OrderState.FILLED, OrderState.CANCELLED, OrderState.REJECTED):
            await db.auto_trades.update_one(
                {"_id": trade["_id"]},
                {"$set": {"protective_order_state": cur_state, "updated_at": datetime.utcnow()}},
            )
            return False
    except Exception:
        return False

    # 3. Modify existing protective SL_M order on Groww
    confirmed = False
    active_gid = gid
    try:
        await modify_broker_order(
            user_id=user_id,
            groww_order_id=gid,
            quantity=qty,
            order_type=GrowwAPI.ORDER_TYPE_STOP_LOSS_MARKET,
            price=None,
            trigger_price=float(new_stop),
            client_override=client,
        )
        confirmed = True
    except Exception:
        # Controlled cancel-and-replace fallback if broker modify fails
        try:
            await cancel_broker_order(user_id, gid, client_override=client)
            exit_side = "SELL" if side == "BUY" else "BUY"
            rep = await submit_broker_order(
                user_id=user_id,
                symbol=sym,
                side=exit_side,
                quantity=qty,
                product=trade.get("product", "MIS"),
                order_type=GrowwAPI.ORDER_TYPE_STOP_LOSS_MARKET,
                trigger_price=float(new_stop),
                internal_trade_id=trade.get("internal_trade_id"),
                idempotency_key=f"PSL-REP-{trade['_id']}-{int(round(new_stop * 100))}-{qty}",
                purpose="PROTECTIVE_SL",
                client_override=client,
                confirm_polls=1,
            )
            if rep.get("state") not in (OrderState.REJECTED, OrderState.CANCELLED, OrderState.ERROR) and rep.get("groww_order_id"):
                active_gid = rep["groww_order_id"]
                confirmed = True
        except Exception as rep_exc:
            await _handle_missing_protective_stop(user_id, trade, f"Modify & replace failed: {rep_exc}", client_override=client_override)
            return False

    if not confirmed:
        return False

    # 4. Update MongoDB ONLY after confirmed broker modification
    now = datetime.utcnow()
    update_fields: Dict[str, Any] = {
        "previous_stop_loss": prev_stop,
        "stop_loss": round(float(new_stop), 2),
        "protective_order_id": active_gid,
        "protective_order_state": OrderState.OPEN,
        "updated_at": now,
    }
    if breakeven_reached:
        update_fields["breakeven_done"] = True

    await db.auto_trades.update_one({"_id": trade["_id"]}, {"$set": update_fields})
    await _record_stop_history(
        user_id=user_id,
        trade_id=str(trade["_id"]),
        symbol=sym,
        previous_stop=prev_stop,
        new_stop=round(float(new_stop), 2),
        method=method,
        protective_order_id=active_gid,
        broker_confirmed=True,
        note=note,
    )
    return True


async def cancel_protective_stop_if_open(
    trade: Dict[str, Any],
    client_override: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Before placing a manual/target/time exit order, check protective stop:
    - If protective SL already FILLED on broker, return {"already_filled_on_sl": True, "fill_price": ...}
      so caller does NOT place a duplicate exit order.
    - Otherwise cancel it on Groww before exiting.
    """
    gid = trade.get("protective_order_id")
    if not gid:
        return {"already_filled_on_sl": False}

    user_id = trade["user_id"]
    client = client_override or await get_user_groww_client(user_id)
    if not client:
        return {"already_filled_on_sl": False}

    try:
        detail = await asyncio.to_thread(
            client.get_order_detail,
            segment=GrowwAPI.SEGMENT_CASH,
            groww_order_id=gid,
            timeout=8,
        )
        parsed = _extract_order_fields(detail, fallback_qty=int(trade.get("remaining_quantity") or trade["quantity"]))
        state = map_groww_order_status(parsed["raw_status"], parsed["filled_quantity"], int(trade.get("remaining_quantity") or trade["quantity"]))
        if state == OrderState.FILLED:
            return {"already_filled_on_sl": True, "fill_price": parsed["average_fill_price"] or float(trade["stop_loss"])}
        if state not in TERMINAL_ORDER_STATES:
            await cancel_broker_order(user_id, gid, client_override=client)
    except Exception:
        pass
    return {"already_filled_on_sl": False}


# ── Continuous Position Management Cycle ─────────────────────────────────────

async def manage_open_positions(
    user_id: str,
    quotes_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
    atr_by_symbol: Optional[Dict[str, float]] = None,
    client_override: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Continuously monitors all OPEN live trades:
    1. Verifies broker protective order is not already triggered or missing.
    2. Updates trailing / break-even stops on broker + DB.
    3. Executes partial profit booking if eligible and shrinks protective SL qty.
    4. Executes Target, Time-based, or Thesis-Invalidation exits safely.
    """
    from auto_trader import _close_live_trade

    db = get_db()
    now = datetime.utcnow()
    ist_now = now + timedelta(hours=5, minutes=30)
    open_trades = await db.auto_trades.find(
        {"user_id": user_id, "mode": "live", "status": "OPEN"}
    ).to_list(100)

    closed_list = []
    stops_updated = 0
    partial_exits = 0
    total_unrealized = 0.0

    for trade in open_trades:
        sym = trade["symbol"]
        q = (quotes_by_symbol or {}).get(sym) or await get_live_quote(sym, user_id=user_id)
        if not q:
            total_unrealized += float(trade.get("unrealized_pnl", 0))
            continue

        ltp = float(q["last_price"])
        rem_qty = int(trade.get("remaining_quantity") or trade["quantity"])
        entry = float(trade["entry_price"])
        side = trade["side"]
        upnl = round((ltp - entry) * rem_qty if side == "BUY" else (entry - ltp) * rem_qty, 2)

        # Check if broker-held protective stop already executed on Groww
        sl_check = await cancel_protective_stop_if_open_readonly(trade, client_override=client_override)
        if sl_check.get("already_filled_on_sl"):
            fill_p = float(sl_check.get("fill_price") or trade["stop_loss"])
            pnl = round((fill_p - entry) * rem_qty if side == "BUY" else (entry - fill_p) * rem_qty, 2)
            realized_total = round(float(trade.get("realized_pnl", 0)) + pnl, 2)
            await db.auto_trades.update_one(
                {"_id": trade["_id"]},
                {
                    "$set": {
                        "status": "CLOSED",
                        "exit_price": round(fill_p, 2),
                        "current_price": round(fill_p, 2),
                        "remaining_quantity": 0,
                        "unrealized_pnl": 0.0,
                        "realized_pnl": realized_total,
                        "protective_order_state": OrderState.FILLED,
                        "close_reason": "Broker Protective SL Triggered",
                        "closed_at": now,
                        "updated_at": now,
                    }
                },
            )
            closed_doc = await db.auto_trades.find_one({"_id": trade["_id"]})
            closed_list.append({**closed_doc, "id": str(closed_doc.pop("_id"))})
            continue

        # Update tracking high/low watermark
        high_seen = max(float(trade.get("highest_price_since_entry") or entry), ltp)
        low_seen = min(float(trade.get("lowest_price_since_entry") or entry), ltp)
        await db.auto_trades.update_one(
            {"_id": trade["_id"]},
            {
                "$set": {
                    "current_price": ltp,
                    "unrealized_pnl": upnl,
                    "highest_price_since_entry": round(high_seen, 2),
                    "lowest_price_since_entry": round(low_seen, 2),
                    "updated_at": now,
                }
            },
        )
        trade["highest_price_since_entry"] = high_seen
        trade["lowest_price_since_entry"] = low_seen

        # Exit conditions: Target, Local Stop breach (fallback), Time exit, Thesis invalidation
        sl = float(trade["stop_loss"])
        tgt = float(trade["target"])
        hit_sl = (ltp <= sl) if side == "BUY" else (ltp >= sl)
        hit_tgt = (ltp >= tgt) if side == "BUY" else (ltp <= tgt)

        max_hold_mins = trade.get("max_hold_minutes")
        opened_at = trade.get("opened_at")
        hit_time_exit = False
        if max_hold_mins and isinstance(opened_at, datetime):
            if (now - opened_at).total_seconds() >= float(max_hold_mins) * 60:
                hit_time_exit = True
        if trade.get("product") == "MIS" and (ist_now.hour > 15 or (ist_now.hour == 15 and ist_now.minute >= 10)):
            hit_time_exit = True

        hit_invalidation = bool(trade.get("thesis_invalidated"))

        if hit_sl or hit_tgt or hit_time_exit or hit_invalidation:
            reason = (
                "Target Hit" if hit_tgt
                else ("Stop-Loss Hit" if hit_sl else ("Time-Based Exit" if hit_time_exit else "Thesis Invalidated"))
            )
            try:
                closed = await _close_live_trade(trade, ltp, reason=reason, client_override=client_override)
                closed_list.append(closed)
            except Exception:
                pass
            continue

        # Partial profit booking
        partial = check_partial_profit_eligible(trade, ltp)
        if partial:
            book_qty = partial["book_qty"]
            new_rem = partial["remaining_qty"]
            exit_side = "SELL" if side == "BUY" else "BUY"
            try:
                part_order = await submit_broker_order(
                    user_id=user_id,
                    symbol=sym,
                    side=exit_side,
                    quantity=book_qty,
                    product=trade.get("product", "MIS"),
                    order_type=GrowwAPI.ORDER_TYPE_MARKET,
                    internal_trade_id=trade.get("internal_trade_id"),
                    idempotency_key=f"PARTIAL-{trade['_id']}",
                    purpose="PARTIAL_EXIT",
                    client_override=client_override,
                    confirm_polls=1,
                )
                if part_order.get("state") in (OrderState.FILLED, OrderState.PARTIALLY_FILLED):
                    part_fill = float(part_order.get("average_fill_price") or ltp)
                    part_pnl = round((part_fill - entry) * book_qty if side == "BUY" else (entry - part_fill) * book_qty, 2)
                    new_realized = round(float(trade.get("realized_pnl", 0)) + part_pnl, 2)
                    await db.auto_trades.update_one(
                        {"_id": trade["_id"]},
                        {
                            "$set": {
                                "remaining_quantity": new_rem,
                                "quantity": new_rem,
                                "realized_pnl": new_realized,
                                "partial_exit_done": True,
                                "updated_at": now,
                            }
                        },
                    )
                    trade["remaining_quantity"] = new_rem
                    trade["quantity"] = new_rem
                    trade["partial_exit_done"] = True
                    # Shrink broker protective SL quantity to remaining quantity
                    await update_protective_stop_order(
                        trade,
                        new_stop=float(trade["stop_loss"]),
                        new_qty=new_rem,
                        method="PARTIAL_EXIT_RESIZE",
                        note=f"Resized SL to {new_rem} after booking {book_qty}",
                        client_override=client_override,
                    )
                    partial_exits += 1
            except Exception:
                pass

        # Dynamic trailing / break-even stop update
        atr_val = (atr_by_symbol or {}).get(sym) or trade.get("entry_atr")
        cand = compute_candidate_stop(trade, ltp, atr=atr_val)
        if cand["changed"]:
            ok = await update_protective_stop_order(
                trade,
                new_stop=cand["new_stop"],
                method=trade.get("stop_method", "ATR_TRAILING"),
                note=cand["reason"] or "Trailing SL",
                breakeven_reached=cand["breakeven_reached"],
                client_override=client_override,
            )
            if ok:
                stops_updated += 1

        total_unrealized += upnl

    return {
        "closed": closed_list,
        "stops_updated": stops_updated,
        "partial_exits": partial_exits,
        "total_unrealized_pnl": round(total_unrealized, 2),
    }


async def cancel_protective_stop_if_open_readonly(
    trade: Dict[str, Any],
    client_override: Optional[Any] = None,
) -> Dict[str, Any]:
    """Read-only check whether the broker protective SL order already filled."""
    gid = trade.get("protective_order_id")
    if not gid:
        return {"already_filled_on_sl": False}
    client = client_override or await get_user_groww_client(trade["user_id"])
    if not client:
        return {"already_filled_on_sl": False}
    try:
        detail = await asyncio.to_thread(
            client.get_order_detail,
            segment=GrowwAPI.SEGMENT_CASH,
            groww_order_id=gid,
            timeout=8,
        )
        qty = int(trade.get("remaining_quantity") or trade["quantity"])
        parsed = _extract_order_fields(detail, fallback_qty=qty)
        state = map_groww_order_status(parsed["raw_status"], parsed["filled_quantity"], qty)
        if state == OrderState.FILLED:
            return {"already_filled_on_sl": True, "fill_price": parsed["average_fill_price"] or float(trade["stop_loss"])}
    except Exception:
        pass
    return {"already_filled_on_sl": False}


# ── API Endpoints ────────────────────────────────────────────────────────────

@router.get("/auto-trader/positions")
async def get_managed_positions(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    docs = await db.auto_trades.find(
        {"user_id": user_id, "mode": "live", "status": {"$in": ["OPEN", "ENTRY_PENDING", "EXIT_PENDING"]}}
    ).sort("opened_at", -1).to_list(100)

    out = []
    for d in docs:
        item = {**d, "id": str(d.pop("_id"))}
        for k in ("opened_at", "closed_at", "updated_at"):
            if isinstance(item.get(k), datetime):
                item[k] = item[k].isoformat()
        out.append(item)
    return {"positions": out}


@router.get("/auto-trader/stop-loss-history")
async def get_stop_loss_history(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    docs = await db.stop_loss_history.find({"user_id": user_id}).sort("created_at", -1).to_list(100)
    out = []
    for d in docs:
        c = d.get("created_at")
        out.append({
            "id": str(d.get("_id")),
            "trade_id": d.get("trade_id"),
            "symbol": d.get("symbol"),
            "previous_stop": d.get("previous_stop"),
            "new_stop": d.get("new_stop"),
            "method": d.get("method"),
            "protective_order_id": d.get("protective_order_id"),
            "broker_confirmed": bool(d.get("broker_confirmed")),
            "note": d.get("note", ""),
            "created_at": c.isoformat() if isinstance(c, datetime) else c,
        })
    return {"history": out}
