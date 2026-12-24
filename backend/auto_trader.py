import asyncio
import uuid
from datetime import datetime, timedelta
from typing import Optional, List, Dict, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from bson import ObjectId
from growwapi import GrowwAPI

from database import get_db
from auth import get_current_user
from broker import (
    get_user_groww_account,
    get_user_groww_client,
    get_live_quote,
    fetch_live_groww_cash,
    submit_broker_order,
    reconcile_user_broker_state,
    OrderState,
)
from risk_manager import (
    evaluate_trade_risk,
    get_or_create_risk_config,
    trigger_kill_switch_internal,
)
from position_manager import (
    place_protective_stop_order,
    cancel_protective_stop_if_open,
    manage_open_positions,
)
from market_data import is_nse_market_open, fetch_candles, fetch_live_quote_with_depth
from indicators import compute_all_indicators, analyze_multi_timeframe
from strategies import select_and_evaluate_strategies

router = APIRouter()

DEFAULT_WATCHLIST = [
    "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK",
    "SBIN", "ITC", "LT", "AXISBANK", "BAJFINANCE",
]

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "mode": "live",
    "operating_mode": "analysis",     # "analysis" | "paper" | "live"
    "product_type": "BOTH",           # "MIS" | "CNC" | "BOTH"
    "watchlist": DEFAULT_WATCHLIST,
    "max_capital_per_trade": 10000.0,
    "max_open_positions": 3,
    "max_daily_loss": 2000.0,
    "min_confidence": 70,
    "default_sl_pct": 1.5,
    "default_target_pct": 3.0,
    "scan_interval_seconds": 45,
    "enforce_market_hours": True,
    "kill_switch_triggered": False,
}


# ── Pydantic Schemas ─────────────────────────────────────────────────────────

class AutoTraderConfigUpdate(BaseModel):
    product_type: Optional[str] = Field(None, pattern="^(MIS|CNC|BOTH)$")
    watchlist: Optional[List[str]] = None
    max_capital_per_trade: Optional[float] = Field(None, ge=100, le=5000000)
    max_open_positions: Optional[int] = Field(None, ge=1, le=20)
    max_daily_loss: Optional[float] = Field(None, ge=100, le=1000000)
    min_confidence: Optional[int] = Field(None, ge=50, le=95)
    default_sl_pct: Optional[float] = Field(None, ge=0.2, le=15.0)
    default_target_pct: Optional[float] = Field(None, ge=0.4, le=30.0)
    scan_interval_seconds: Optional[int] = Field(None, ge=15, le=600)
    enforce_market_hours: Optional[bool] = None


class ToggleRequest(BaseModel):
    enabled: bool


class LiveEnableRequest(BaseModel):
    confirm_live_trading: bool = False


class OperatingModeRequest(BaseModel):
    operating_mode: str = Field(..., pattern="^(analysis|paper|live)$")
    confirm_live_trading: bool = False


class ManualOrderRequest(BaseModel):
    symbol: str
    side: str = Field(..., pattern="^(BUY|SELL)$")
    quantity: int = Field(..., ge=1, le=10000)
    product: str = Field("MIS", pattern="^(MIS|CNC)$")
    order_type: str = Field("MARKET", pattern="^(MARKET|LIMIT)$")
    limit_price: Optional[float] = None
    stop_loss: Optional[float] = None
    target: Optional[float] = None


# ── Helpers ──────────────────────────────────────────────────────────────────

async def _log_event(user_id: str, level: str, event: str, details: Optional[Dict[str, Any]] = None):
    db = get_db()
    await db.auto_trade_logs.insert_one({
        "user_id": user_id,
        "level": level,
        "event": event,
        "details": details or {},
        "created_at": datetime.utcnow(),
    })


async def get_or_create_config(user_id: str) -> Dict[str, Any]:
    db = get_db()
    cfg = await db.auto_trader_configs.find_one({"user_id": user_id})
    if not cfg:
        cfg = {**DEFAULT_CONFIG, "user_id": user_id, "created_at": datetime.utcnow(), "updated_at": datetime.utcnow()}
        await db.auto_trader_configs.insert_one(cfg)
    elif cfg.get("mode") != "live":
        await db.auto_trader_configs.update_one(
            {"user_id": user_id},
            {"$set": {"mode": "live", "enabled": False, "updated_at": datetime.utcnow()}},
        )
        cfg["mode"] = "live"
        cfg["enabled"] = False
    return cfg


def _serialize_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in cfg.items() if k != "_id"}
    out["mode"] = "live"
    for k in ("created_at", "updated_at", "last_cycle_at"):
        if isinstance(out.get(k), datetime):
            out[k] = out[k].isoformat()
    return out


def _serialize_trade(t: Dict[str, Any]) -> Dict[str, Any]:
    out = {**t, "id": str(t.pop("_id"))}
    for k in ("opened_at", "closed_at", "updated_at"):
        if isinstance(out.get(k), datetime):
            out[k] = out[k].isoformat()
    return out


async def _check_cross_exchange_spread(user_id: str, symbol: str) -> Optional[Dict[str, Any]]:
    client = await get_user_groww_client(user_id)
    if not client:
        return None
    try:
        nse_q, bse_q = await asyncio.gather(
            asyncio.to_thread(client.get_quote, trading_symbol=symbol, exchange=GrowwAPI.EXCHANGE_NSE, segment=GrowwAPI.SEGMENT_CASH, timeout=5),
            asyncio.to_thread(client.get_quote, trading_symbol=symbol, exchange=GrowwAPI.EXCHANGE_BSE, segment=GrowwAPI.SEGMENT_CASH, timeout=5),
            return_exceptions=True,
        )
        if isinstance(nse_q, Exception) or isinstance(bse_q, Exception):
            return None
        nse_p = float(nse_q.get("last_price") or 0)
        bse_p = float(bse_q.get("last_price") or 0)
        if nse_p > 0 and bse_p > 0:
            diff_pct = abs(nse_p - bse_p) / min(nse_p, bse_p) * 100
            return {
                "nse_price": round(nse_p, 2),
                "bse_price": round(bse_p, 2),
                "spread_pct": round(diff_pct, 3),
                "cheaper_exchange": "NSE" if nse_p < bse_p else "BSE",
            }
    except Exception:
        return None
    return None


async def evaluate_symbol(symbol: str, user_id: str, cfg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    sym = symbol.upper().strip().replace(".NS", "")
    db = get_db()

    try:
        (df_5m, meta_5m), (df_1h, _), (df_1d, _), live_q, daily_doc, spread = await asyncio.gather(
            fetch_candles(sym, timeframe="5m", lookback_days=5, user_id=user_id, allow_fallback=True, persist=False),
            fetch_candles(sym, timeframe="1h", lookback_days=30, user_id=user_id, allow_fallback=True, persist=False),
            fetch_candles(sym, timeframe="1d", lookback_days=180, user_id=user_id, allow_fallback=True, persist=False),
            fetch_live_quote_with_depth(sym, user_id=user_id),
            db.stocks.find_one({"symbol": sym}),
            _check_cross_exchange_spread(user_id, sym),
        )
    except Exception:
        return None

    if df_5m is None or len(df_5m) < 20:
        return None

    def _compute_signals():
        ind_local = compute_all_indicators(df_5m)
        mtf_local = analyze_multi_timeframe({"5m": df_5m, "1h": df_1h, "1d": df_1d})
        strat_local = select_and_evaluate_strategies(df_5m, mtf_frames={"5m": df_5m, "1h": df_1h, "1d": df_1d})
        return ind_local, mtf_local, strat_local

    ind, mtf, strat_eval = await asyncio.to_thread(_compute_signals)

    price = float((live_q or {}).get("last_price") or ind.get("price") or 0)
    if price <= 0:
        return None

    rsi_val = float(ind.get("rsi") or 50.0)
    vwap_val = float(ind.get("vwap") or price)
    atr_val = float(ind.get("atr") or price * 0.01)
    vol_ratio = float(ind.get("volume_ratio") or 1.0)

    selected_strat = strat_eval.get("selected")
    if selected_strat and strat_eval.get("action") in ("BUY", "SELL"):
        signal = selected_strat["signal"]
        confidence = int(selected_strat["confidence"])
        strategy = selected_strat["name"]
        stop_method = selected_strat.get("stop_method", "ATR_TRAILING")
        entry_zone = selected_strat.get("entry_zone") or {}
        reasons = list(selected_strat.get("reasons", []))
    else:
        signal = "NEUTRAL"
        confidence = 40
        strategy = "No Active Strategy"
        stop_method = "ATR_TRAILING"
        entry_zone = {}
        reasons = list(strat_eval.get("reasons", []))

    # Penalize or flag multi-timeframe conflicts
    if mtf.get("conflict_detected"):
        confidence = max(40, confidence - 12)
        reasons.extend(mtf.get("conflicts", [])[:1])
    elif mtf.get("aligned"):
        confidence = min(96, confidence + 6)
        reasons.append(f"Multi-timeframe aligned ({mtf.get('higher_timeframe_trend')})")

    daily_signal = (daily_doc or {}).get("signal")
    spread_pct = 0.0
    if spread and spread.get("spread_pct", 0) >= 0.25:
        spread_pct = spread["spread_pct"]
        confidence = min(98, confidence + 5)
        strategy = "NSE/BSE Spread Edge"
        reasons.insert(
            0,
            f"Cross-exchange spread {spread_pct}% (NSE ₹{spread['nse_price']} vs BSE ₹{spread['bse_price']})",
        )

    sl_pct = float(cfg.get("default_sl_pct", 1.5)) / 100.0
    tgt_pct = float(cfg.get("default_target_pct", 3.0)) / 100.0

    if signal == "BUY":
        sl = round(max(price * (1 - sl_pct), price - atr_val * 1.5), 2)
        if sl >= price:
            sl = round(price * (1 - sl_pct), 2)
        target = round(max(price * (1 + tgt_pct), price + atr_val * 3.0), 2)
    elif signal == "SELL":
        sl = round(min(price * (1 + sl_pct), price + atr_val * 1.5), 2)
        if sl <= price:
            sl = round(price * (1 + sl_pct), 2)
        target = round(min(price * (1 - tgt_pct), price - atr_val * 3.0), 2)
    else:
        sl = round(price * (1 - sl_pct), 2)
        target = round(price * (1 + tgt_pct), 2)

    risk = abs(price - sl)
    reward = abs(target - price)
    rr = round(reward / risk, 2) if risk > 0 else 0.0

    pref = cfg.get("product_type", "BOTH")
    if pref == "CNC":
        product = "CNC"
    elif pref == "MIS":
        product = "MIS"
    else:
        product = "CNC" if (signal == "BUY" and daily_signal == "BUY") else "MIS"

    return {
        "symbol": sym,
        "signal": signal,
        "strategy": strategy,
        "stop_method": stop_method,
        "regime": (strat_eval.get("regime") or {}).get("primary_regime"),
        "product": product,
        "confidence": confidence,
        "current_price": round(price, 2),
        "entry": round(price, 2),
        "entry_zone": entry_zone,
        "chase_rejected": bool(entry_zone.get("chase_rejected", False)),
        "stop_loss": sl,
        "target": target,
        "risk_reward": rr,
        "rsi": round(rsi_val, 2),
        "vwap": round(vwap_val, 2),
        "atr": round(atr_val, 2),
        "adx": ind.get("adx"),
        "volume_ratio": vol_ratio,
        "spread_pct": spread_pct,
        "mtf_aligned": mtf.get("aligned"),
        "mtf_conflicts": mtf.get("conflicts", []),
        "data_quality": meta_5m.get("quality"),
        "source": (live_q or {}).get("source", meta_5m.get("source", "unavailable")),
        "reasons": reasons[:4],
        "scanned_at": datetime.utcnow().isoformat(),
    }


async def _execute_live_trade(
    user_id: str,
    symbol: str,
    side: str,
    quantity: int,
    price: float,
    product: str,
    stop_loss: float,
    target: float,
    strategy: str = "Manual Order",
    confidence: int = 100,
    reasons: Optional[List[str]] = None,
    autonomous: bool = False,
    idempotency_key: Optional[str] = None,
    client_override: Optional[Any] = None,
    entry_atr: Optional[float] = None,
    stop_method: str = "ATR_TRAILING",
    order_type: str = GrowwAPI.ORDER_TYPE_MARKET,
    limit_price: Optional[float] = None,
) -> Dict[str, Any]:
    db = get_db()
    sym = symbol.upper().strip()

    if not client_override:
        if side == "SELL" and product == "CNC":
            from broker import verify_sell_position_or_holding
            await verify_sell_position_or_holding(user_id, sym, int(quantity), product="CNC")
        else:
            avail_cash = await fetch_live_groww_cash(user_id, product=product)
            required_capital = round((limit_price or price) * quantity, 2)
            if avail_cash < required_capital:
                raise HTTPException(
                    status_code=400,
                    detail=f"Insufficient Groww Wallet balance (Available: ₹{avail_cash:,.2f}, Required: ₹{required_capital:,.2f}).",
                )

    now = datetime.utcnow()
    internal_trade_id = f"TRD-{uuid.uuid4().hex[:12].upper()}"
    idem = idempotency_key or (f"AUTO-{user_id}-{sym}-{now.strftime('%Y%m%d%H%M')}" if autonomous else None)

    order = await submit_broker_order(
        user_id=user_id,
        symbol=sym,
        side=side,
        quantity=int(quantity),
        product=product,
        order_type=order_type,
        price=limit_price if order_type == GrowwAPI.ORDER_TYPE_LIMIT else None,
        internal_trade_id=internal_trade_id,
        idempotency_key=idem,
        purpose="ENTRY",
        client_override=client_override,
    )

    state = order.get("state")
    if state in (OrderState.REJECTED, OrderState.CANCELLED, OrderState.ERROR):
        reason = order.get("rejection_reason") or f"Order ended in state {state}"
        await _log_event(user_id, "ERROR", f"Groww {side} {sym} {state}: {reason}", {"order_id": order.get("groww_order_id")})
        raise HTTPException(status_code=502, detail=f"Groww order {state}: {reason}")

    filled_qty = int(order.get("filled_quantity") or 0)
    fill_price = float(order.get("average_fill_price") or price)
    trade_status = "OPEN" if state in (OrderState.FILLED, OrderState.PARTIALLY_FILLED) else "ENTRY_PENDING"
    effective_qty = filled_qty if filled_qty > 0 else int(quantity)
    capital_used = round(fill_price * effective_qty, 2)

    trade_doc = {
        "user_id": user_id,
        "internal_trade_id": internal_trade_id,
        "symbol": sym,
        "side": side,
        "quantity": effective_qty,
        "remaining_quantity": effective_qty,
        "requested_quantity": int(quantity),
        "entry_price": round(fill_price, 2),
        "current_price": round(fill_price, 2),
        "highest_price_since_entry": round(fill_price, 2),
        "lowest_price_since_entry": round(fill_price, 2),
        "exit_price": None,
        "capital_used": capital_used,
        "product": product,
        "mode": "live",
        "status": trade_status,
        "order_state": state,
        "stop_loss": round(stop_loss, 2),
        "initial_stop_loss": round(stop_loss, 2),
        "previous_stop_loss": round(stop_loss, 2),
        "target": round(target, 2),
        "protective_order_id": None,
        "protective_order_state": None,
        "stop_method": stop_method,
        "entry_atr": round(float(entry_atr), 2) if entry_atr else round(abs(fill_price - stop_loss), 2),
        "atr_multiplier": 2.0,
        "breakeven_done": False,
        "partial_exit_done": False,
        "unrealized_pnl": 0.0,
        "realized_pnl": 0.0,
        "strategy": strategy,
        "confidence": confidence,
        "reasons": reasons or [],
        "autonomous": autonomous,
        "order_ref": order.get("order_reference_id"),
        "groww_order_id": order.get("groww_order_id"),
        "entry_latency_ms": order.get("latency_ms"),
        "close_reason": None,
        "opened_at": now,
        "closed_at": None,
        "updated_at": now,
    }
    res = await db.auto_trades.insert_one(trade_doc)
    trade_doc["_id"] = res.inserted_id

    if trade_status == "OPEN":
        await place_protective_stop_order(trade_doc, client_override=client_override)
        refreshed = await db.auto_trades.find_one({"_id": res.inserted_id})
        if refreshed:
            trade_doc = refreshed

    await _log_event(
        user_id,
        "TRADE",
        f"{'AUTO' if autonomous else 'MANUAL'} LIVE {side} {effective_qty} {sym} @ ₹{fill_price:.2f} [{state}] (Groww ID: {order.get('groww_order_id')})",
        {"strategy": strategy, "sl": stop_loss, "target": target, "product": product, "order_state": state, "protective_order_id": trade_doc.get("protective_order_id")},
    )
    return _serialize_trade(trade_doc)


async def _close_live_trade(
    trade: Dict[str, Any],
    exit_price: float,
    reason: str = "Manual Close",
    client_override: Optional[Any] = None,
) -> Dict[str, Any]:
    db = get_db()
    user_id = trade["user_id"]
    sym = trade["symbol"]
    qty = int(trade.get("remaining_quantity") or trade["quantity"])
    entry = float(trade["entry_price"])
    side = trade["side"]
    product = trade["product"]
    now = datetime.utcnow()

    # Check/cancel broker-held protective SL order first so we never double-exit
    sl_info = await cancel_protective_stop_if_open(trade, client_override=client_override)
    if sl_info.get("already_filled_on_sl"):
        fill_p = float(sl_info.get("fill_price") or exit_price)
        leg_pnl = round((fill_p - entry) * qty if side == "BUY" else (entry - fill_p) * qty, 2)
        total_realized = round(float(trade.get("realized_pnl", 0)) + leg_pnl, 2)
        await db.auto_trades.update_one(
            {"_id": trade["_id"]},
            {
                "$set": {
                    "status": "CLOSED",
                    "order_state": OrderState.FILLED,
                    "exit_price": round(fill_p, 2),
                    "current_price": round(fill_p, 2),
                    "remaining_quantity": 0,
                    "unrealized_pnl": 0.0,
                    "realized_pnl": total_realized,
                    "protective_order_state": OrderState.FILLED,
                    "close_reason": "Broker Protective SL Triggered",
                    "closed_at": now,
                    "updated_at": now,
                }
            },
        )
        updated = await db.auto_trades.find_one({"_id": trade["_id"]})
        return _serialize_trade(updated)

    exit_side = "SELL" if side == "BUY" else "BUY"
    order = await submit_broker_order(
        user_id=user_id,
        symbol=sym,
        side=exit_side,
        quantity=qty,
        product=product,
        order_type=GrowwAPI.ORDER_TYPE_MARKET,
        internal_trade_id=trade.get("internal_trade_id"),
        idempotency_key=f"EXIT-{trade['_id']}-{qty}",
        purpose="EXIT",
        client_override=client_override,
    )

    state = order.get("state")
    if state in (OrderState.REJECTED, OrderState.CANCELLED, OrderState.ERROR):
        err = order.get("rejection_reason") or state
        await _log_event(user_id, "ERROR", f"Live Groww exit {state} for {sym}: {err}")
        raise HTTPException(status_code=502, detail=f"Groww exit order {state}: {err}")

    confirmed_exit = float(order.get("average_fill_price") or exit_price)
    leg_pnl = round((confirmed_exit - entry) * qty if side == "BUY" else (entry - confirmed_exit) * qty, 2)
    total_realized = round(float(trade.get("realized_pnl", 0)) + leg_pnl, 2)
    exit_order_id = order.get("groww_order_id") or order.get("order_reference_id")
    final_status = "CLOSED" if state in (OrderState.FILLED, OrderState.PARTIALLY_FILLED) else "EXIT_PENDING"

    await db.auto_trades.update_one(
        {"_id": trade["_id"]},
        {
            "$set": {
                "status": final_status,
                "order_state": state,
                "exit_price": round(confirmed_exit, 2),
                "current_price": round(confirmed_exit, 2),
                "remaining_quantity": 0 if final_status == "CLOSED" else qty,
                "unrealized_pnl": 0.0,
                "realized_pnl": total_realized if final_status == "CLOSED" else float(trade.get("realized_pnl", 0)),
                "close_reason": reason,
                "exit_order_id": exit_order_id,
                "closed_at": now if final_status == "CLOSED" else None,
                "updated_at": now,
            }
        },
    )

    await _log_event(
        user_id,
        "TRADE",
        f"{final_status} LIVE {sym} ({reason}) @ ₹{confirmed_exit:.2f} [{state}] | P&L: ₹{leg_pnl:+.2f}",
        {"symbol": sym, "pnl": leg_pnl, "reason": reason, "exit_order_id": exit_order_id, "order_state": state},
    )
    updated = await db.auto_trades.find_one({"_id": trade["_id"]})
    return _serialize_trade(updated)


async def run_user_cycle(user_id: str, force: bool = False) -> Dict[str, Any]:
    db = get_db()
    cfg = await get_or_create_config(user_id)
    now = datetime.utcnow()

    if not force and not cfg.get("enabled"):
        return {"status": "skipped", "reason": "Agent disabled"}

    risk_cfg = await get_or_create_risk_config(user_id)
    if risk_cfg.get("kill_switch_active") or (cfg.get("kill_switch_triggered") and not force):
        return {"status": "halted", "reason": "Kill switch active — explicit user authorization required"}

    acct = await get_user_groww_account(user_id)
    client = await get_user_groww_client(user_id)
    if not client or not acct or acct.get("token_expired"):
        await db.auto_trader_configs.update_one({"user_id": user_id}, {"$set": {"enabled": False, "updated_at": now}})
        raise HTTPException(status_code=400, detail="Groww account is not connected or token expired.")

    if acct.get("reconciliation_blocked"):
        return {"status": "blocked", "reason": "Broker reconciliation mismatch — run /broker/reconcile first."}

    if not force and cfg.get("enforce_market_hours") and not is_nse_market_open(now):
        return {"status": "waiting", "reason": "Outside NSE market hours (09:15 - 15:30 IST)"}

    # 1. Manage open live trades via position_manager (broker SL, trailing stops, partial exits, target/time exits)
    pos_res = await manage_open_positions(user_id)
    closed_this_cycle = pos_res.get("closed", [])
    total_unrealized = float(pos_res.get("total_unrealized_pnl", 0.0))

    # 2. Check Daily Loss Kill Switch
    ist_now = now + timedelta(hours=5, minutes=30)
    ist_start = datetime(ist_now.year, ist_now.month, ist_now.day) - timedelta(hours=5, minutes=30)
    todays_closed = await db.auto_trades.find(
        {"user_id": user_id, "mode": "live", "status": "CLOSED", "closed_at": {"$gte": ist_start}}
    ).to_list(200)
    todays_realized = sum(float(t.get("realized_pnl", 0)) for t in todays_closed)
    daily_pnl = todays_realized + total_unrealized
    max_daily_loss = float(risk_cfg.get("max_daily_loss_inr", cfg.get("max_daily_loss", 2000.0)))

    if daily_pnl <= -abs(max_daily_loss):
        ks_res = await trigger_kill_switch_internal(
            user_id,
            reason=f"Daily P&L ₹{daily_pnl:.2f} breached -₹{max_daily_loss:.2f}",
            square_off=(risk_cfg.get("emergency_policy", "SQUARE_OFF_ALL") == "SQUARE_OFF_ALL"),
        )
        await _log_event(
            user_id,
            "ALERT",
            f"KILL SWITCH TRIGGERED: Daily P&L ₹{daily_pnl:.2f} breached -₹{max_daily_loss:.2f}",
            {"daily_pnl": daily_pnl},
        )
        return {"status": "kill_switch", "daily_pnl": round(daily_pnl, 2), "closed": closed_this_cycle + ks_res.get("closed_positions", [])}

    # 3. Scan watchlist & place live Groww trades using actual Groww Wallet cash
    remaining_open = await db.auto_trades.find({"user_id": user_id, "mode": "live", "status": "OPEN"}).to_list(50)
    open_symbols = {t["symbol"] for t in remaining_open}
    max_pos = int(cfg.get("max_open_positions", 3))
    slots = max(0, max_pos - len(remaining_open))

    watchlist = cfg.get("watchlist") or DEFAULT_WATCHLIST
    sem = asyncio.Semaphore(4)

    async def _scan(sym: str):
        async with sem:
            return await evaluate_symbol(sym, user_id, cfg)

    opps = [o for o in await asyncio.gather(*[_scan(s) for s in watchlist[:15]]) if o]
    opps.sort(key=lambda x: x["confidence"], reverse=True)

    opened_this_cycle = []
    op_mode = cfg.get("operating_mode", "live" if cfg.get("enabled") else "analysis")
    if (cfg.get("enabled") or force) and op_mode != "analysis" and slots > 0 and not risk_cfg.get("entries_paused"):
        min_conf = int(cfg.get("min_confidence", 70))

        for opp in opps:
            if slots <= 0:
                break
            if opp["symbol"] in open_symbols:
                continue
            if opp["signal"] not in ("BUY", "SELL"):
                continue
            if opp.get("chase_rejected"):
                await _log_event(user_id, "INFO", f"Entry chase guard rejected {opp['symbol']} beyond max deviation")
                continue
            if opp["confidence"] < min_conf:
                continue
            if opp["product"] == "CNC" and opp["signal"] == "SELL":
                continue

            fresh_quote = await get_live_quote(opp["symbol"], user_id=user_id)
            risk_check = await evaluate_trade_risk(
                user_id=user_id,
                symbol=opp["symbol"],
                side=opp["signal"],
                entry_price=opp["entry"],
                stop_loss=opp["stop_loss"],
                target=opp["target"],
                product=opp["product"],
                quote=fresh_quote,
            )
            if not risk_check.get("approved"):
                await _log_event(
                    user_id,
                    "INFO",
                    f"Risk rejected {opp['symbol']} {opp['signal']}: {'; '.join(risk_check.get('reasons', []))}",
                )
                continue

            qty = int(risk_check["quantity"])
            try:
                opened = await _execute_live_trade(
                    user_id=user_id,
                    symbol=opp["symbol"],
                    side=opp["signal"],
                    quantity=qty,
                    price=opp["entry"],
                    product=opp["product"],
                    stop_loss=opp["stop_loss"],
                    target=opp["target"],
                    strategy=opp["strategy"],
                    confidence=opp["confidence"],
                    reasons=opp["reasons"],
                    autonomous=True,
                    entry_atr=opp.get("atr"),
                    stop_method=opp.get("stop_method", "ATR_TRAILING"),
                )
                opened_this_cycle.append(opened)
                open_symbols.add(opp["symbol"])
                slots -= 1
            except Exception:
                continue

    await db.auto_trader_configs.update_one(
        {"user_id": user_id},
        {"$set": {"last_cycle_at": now, "updated_at": now}},
    )

    return {
        "status": "completed",
        "scanned": len(opps),
        "opened": opened_this_cycle,
        "closed": closed_this_cycle,
        "opportunities": opps,
        "daily_pnl": round(daily_pnl, 2),
    }


async def start_auto_trader_loop():
    await asyncio.sleep(8)
    while True:
        try:
            db = get_db()
            active_configs = await db.auto_trader_configs.find({"enabled": True}).to_list(100)
            for cfg in active_configs:
                try:
                    await run_user_cycle(cfg["user_id"], force=False)
                except Exception as e:
                    await _log_event(cfg["user_id"], "ERROR", f"Cycle error: {e}")

            from paper_trader import run_paper_cycle
            paper_configs = await db.paper_configs.find({"enabled": True}).to_list(100)
            for pcfg in paper_configs:
                try:
                    await run_paper_cycle(pcfg["user_id"], force=False)
                except Exception:
                    pass
        except asyncio.CancelledError:
            break
        except Exception:
            pass
        await asyncio.sleep(30)


# ── API Routes ───────────────────────────────────────────────────────────────

@router.get("/auto-trader/config")
async def get_auto_trader_config(current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    cfg = await get_or_create_config(user_id)
    return {
        "config": _serialize_config(cfg),
        "market_open": is_nse_market_open(),
    }


@router.put("/auto-trader/config")
async def update_auto_trader_config(req: AutoTraderConfigUpdate, current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    await get_or_create_config(user_id)

    updates: Dict[str, Any] = {k: v for k, v in req.dict().items() if v is not None}
    if "watchlist" in updates:
        updates["watchlist"] = [s.upper().strip().replace(".NS", "") for s in updates["watchlist"] if s.strip()]

    updates["mode"] = "live"
    updates["updated_at"] = datetime.utcnow()
    await db.auto_trader_configs.update_one({"user_id": user_id}, {"$set": updates})
    cfg = await db.auto_trader_configs.find_one({"user_id": user_id})
    return {"message": "Live Groww Auto-Trader rules saved", "config": _serialize_config(cfg)}


@router.post("/auto-trader/toggle")
async def toggle_auto_trader(req: ToggleRequest, current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    await get_or_create_config(user_id)

    if req.enabled:
        risk_cfg = await get_or_create_risk_config(user_id)
        if risk_cfg.get("kill_switch_active"):
            raise HTTPException(
                status_code=409,
                detail="Kill switch is active. Explicitly authorize reset via /risk/reset-kill-switch first.",
            )
        acct = await get_user_groww_account(user_id)
        client = await get_user_groww_client(user_id)
        if not client or not acct or acct.get("token_expired"):
            raise HTTPException(status_code=400, detail="Connect a valid Groww Wallet first before starting Autonomous Trading.")
        rec = await reconcile_user_broker_state(user_id, client_override=client)
        if rec.get("blocked"):
            raise HTTPException(status_code=409, detail=f"Broker reconciliation mismatch: {rec.get('unmatched_broker_positions')}")
        cash = await fetch_live_groww_cash(user_id, product="MIS")
        if cash <= 0:
            raise HTTPException(status_code=400, detail="Your Groww Wallet clear cash is ₹0.00. Add funds in Groww first.")

    updates = {"enabled": req.enabled, "mode": "live", "updated_at": datetime.utcnow()}
    if req.enabled:
        updates["kill_switch_triggered"] = False

    await db.auto_trader_configs.update_one({"user_id": user_id}, {"$set": updates})
    await _log_event(user_id, "INFO", f"Live Groww Autonomous Agent {'STARTED' if req.enabled else 'STOPPED'}")
    cfg = await db.auto_trader_configs.find_one({"user_id": user_id})
    return {"config": _serialize_config(cfg)}


@router.post("/auto-trader/mode")
async def set_operating_mode(req: OperatingModeRequest, current_user: dict = Depends(get_current_user)):
    """Switch strictly between 'analysis', 'paper', and 'live' without ever mixing Paper and Live funds."""
    db = get_db()
    user_id = str(current_user["_id"])
    await get_or_create_config(user_id)
    now = datetime.utcnow()

    if req.operating_mode == "analysis":
        await db.auto_trader_configs.update_one(
            {"user_id": user_id},
            {"$set": {"operating_mode": "analysis", "enabled": False, "updated_at": now}},
        )
        await db.paper_configs.update_one(
            {"user_id": user_id},
            {"$set": {"enabled": False, "updated_at": now}},
            upsert=True,
        )
        return {"operating_mode": "analysis", "live_enabled": False, "paper_enabled": False}

    if req.operating_mode == "paper":
        await db.auto_trader_configs.update_one(
            {"user_id": user_id},
            {"$set": {"operating_mode": "paper", "enabled": False, "updated_at": now}},
        )
        await db.paper_configs.update_one(
            {"user_id": user_id},
            {"$set": {"enabled": True, "updated_at": now}},
            upsert=True,
        )
        return {"operating_mode": "paper", "live_enabled": False, "paper_enabled": True}

    if not req.confirm_live_trading:
        raise HTTPException(status_code=400, detail="Explicit confirmation required to switch to live trading mode.")

    acct = await get_user_groww_account(user_id)
    if not acct or not acct.get("static_ip_verified") or not acct.get("algo_compliance_acknowledged"):
        raise HTTPException(
            status_code=400,
            detail="Static IP whitelisting and Groww/SEBI algo compliance must be verified in Settings / Wallet first.",
        )

    await db.paper_configs.update_one(
        {"user_id": user_id},
        {"$set": {"enabled": False, "updated_at": now}},
        upsert=True,
    )
    res = await toggle_auto_trader(ToggleRequest(enabled=True), current_user=current_user)
    await db.auto_trader_configs.update_one(
        {"user_id": user_id},
        {"$set": {"operating_mode": "live", "updated_at": now}},
    )
    return {"operating_mode": "live", "live_enabled": True, "paper_enabled": False, **res}


@router.post("/auto-trader/kill-switch")
async def trigger_kill_switch(current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    cfg = await get_or_create_risk_config(user_id)
    square_off = cfg.get("emergency_policy", "SQUARE_OFF_ALL") == "SQUARE_OFF_ALL"
    res = await trigger_kill_switch_internal(user_id, reason="Manual emergency kill switch", square_off=square_off)
    closed = res.get("closed_positions", [])
    await _log_event(user_id, "ALERT", f"Emergency Kill Switch activated — closed {len(closed)} live positions")
    return {"message": f"Kill switch activated. Closed {len(closed)} live Groww positions.", "closed": closed}


@router.get("/auto-trader/status")
async def get_auto_trader_status(current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    cfg = await get_or_create_config(user_id)
    risk_cfg = await get_or_create_risk_config(user_id)
    acct = await get_user_groww_account(user_id)
    return {
        "operating_mode": cfg.get("operating_mode", "live" if cfg.get("enabled") else "analysis"),
        "live_enabled": bool(cfg.get("enabled")),
        "entries_paused": bool(risk_cfg.get("entries_paused")),
        "kill_switch_active": bool(risk_cfg.get("kill_switch_active")),
        "market_open": is_nse_market_open(),
        "broker_connected": bool(acct and acct.get("connected") and not acct.get("token_expired")),
        "static_ip_verified": bool(acct and acct.get("static_ip_verified", False)),
        "reconciliation_blocked": bool(acct and acct.get("reconciliation_blocked")),
    }


@router.post("/auto-trader/live/enable")
async def enable_live_trading(req: LiveEnableRequest, current_user: dict = Depends(get_current_user)):
    if not req.confirm_live_trading:
        raise HTTPException(
            status_code=400,
            detail="Explicit confirmation (confirm_live_trading=true) is required before enabling live real-money trading.",
        )
    return await toggle_auto_trader(ToggleRequest(enabled=True), current_user=current_user)


@router.post("/auto-trader/live/disable")
async def disable_live_trading(current_user: dict = Depends(get_current_user)):
    return await toggle_auto_trader(ToggleRequest(enabled=False), current_user=current_user)


@router.post("/auto-trader/pause")
async def pause_auto_trader(current_user: dict = Depends(get_current_user)):
    from risk_manager import pause_entries
    return await pause_entries(current_user=current_user)


@router.post("/auto-trader/resume")
async def resume_auto_trader(current_user: dict = Depends(get_current_user)):
    from risk_manager import resume_entries
    return await resume_entries(current_user=current_user)


@router.post("/auto-trader/emergency")
async def emergency_auto_trader(current_user: dict = Depends(get_current_user)):
    return await trigger_kill_switch(current_user=current_user)


@router.get("/auto-trader/orders")
async def get_auto_trader_orders(current_user: dict = Depends(get_current_user)):
    from broker import list_broker_orders
    return await list_broker_orders(current_user=current_user)


@router.get("/auto-trader/trade-history")
async def get_auto_trader_trade_history(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    docs = await db.auto_trades.find(
        {"user_id": user_id, "mode": "live", "status": {"$in": ["CLOSED", "RECONCILED_CLOSED"]}}
    ).sort("closed_at", -1).to_list(200)
    return {"trades": [_serialize_trade(d) for d in docs]}


@router.get("/auto-trader/opportunities")
async def scan_opportunities(current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    cfg = await get_or_create_config(user_id)
    watchlist = cfg.get("watchlist") or DEFAULT_WATCHLIST
    sem = asyncio.Semaphore(4)

    async def _scan(sym: str):
        async with sem:
            return await evaluate_symbol(sym, user_id, cfg)

    results = [r for r in await asyncio.gather(*[_scan(s) for s in watchlist[:15]]) if r]
    results.sort(key=lambda x: (x["signal"] != "NEUTRAL", x["confidence"]), reverse=True)
    return {"opportunities": results, "scanned_at": datetime.utcnow().isoformat()}


@router.post("/auto-trader/run-cycle")
async def force_run_cycle(current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    return await run_user_cycle(user_id, force=True)


@router.get("/auto-trader/trades")
async def get_auto_trades(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])

    open_docs = await db.auto_trades.find(
        {"user_id": user_id, "mode": "live", "status": "OPEN"}
    ).sort("opened_at", -1).to_list(100)
    closed_docs = await db.auto_trades.find(
        {"user_id": user_id, "mode": "live", "status": "CLOSED"}
    ).sort("closed_at", -1).to_list(100)

    for t in open_docs:
        q = await get_live_quote(t["symbol"], user_id=user_id)
        if q:
            ltp = float(q["last_price"])
            qty = int(t["quantity"])
            entry = float(t["entry_price"])
            upnl = round((ltp - entry) * qty if t["side"] == "BUY" else (entry - ltp) * qty, 2)
            t["current_price"] = ltp
            t["unrealized_pnl"] = upnl

    open_trades = [_serialize_trade(t) for t in open_docs]
    closed_trades = [_serialize_trade(t) for t in closed_docs]

    wins = sum(1 for t in closed_trades if float(t.get("realized_pnl", 0)) > 0)
    total_closed = len(closed_trades)
    win_rate = round((wins / total_closed) * 100, 1) if total_closed else 0.0
    total_realized = round(sum(float(t.get("realized_pnl", 0)) for t in closed_trades), 2)
    total_unrealized = round(sum(float(t.get("unrealized_pnl", 0)) for t in open_trades), 2)

    return {
        "open_trades": open_trades,
        "closed_trades": closed_trades,
        "summary": {
            "open_count": len(open_trades),
            "closed_count": total_closed,
            "win_rate": win_rate,
            "total_realized_pnl": total_realized,
            "total_unrealized_pnl": total_unrealized,
        },
    }


@router.get("/auto-trader/logs")
async def get_auto_trader_logs(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    logs = await db.auto_trade_logs.find({"user_id": user_id}).sort("created_at", -1).to_list(80)
    out = []
    for l in logs:
        created = l.get("created_at")
        out.append({
            "id": str(l.get("_id")),
            "level": l.get("level", "INFO"),
            "event": l.get("event", ""),
            "details": l.get("details", {}),
            "created_at": created.isoformat() if isinstance(created, datetime) else created,
        })
    return {"logs": out}


@router.post("/auto-trader/manual-order")
async def place_manual_order(req: ManualOrderRequest, current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    cfg = await get_or_create_config(user_id)
    q = await get_live_quote(req.symbol, user_id=user_id)
    if not q:
        raise HTTPException(
            status_code=400,
            detail=f"Live Groww quote unavailable for {req.symbol.upper()}. Ensure Groww is connected.",
        )

    price = float(req.limit_price) if (req.order_type == "LIMIT" and req.limit_price) else float(q["last_price"])
    sl_pct = float(cfg.get("default_sl_pct", 1.5)) / 100.0
    tgt_pct = float(cfg.get("default_target_pct", 3.0)) / 100.0

    sl = req.stop_loss if req.stop_loss else round(
        price * (1 - sl_pct) if req.side == "BUY" else price * (1 + sl_pct), 2
    )
    tgt = req.target if req.target else round(
        price * (1 + tgt_pct) if req.side == "BUY" else price * (1 - tgt_pct), 2
    )

    if not (req.side == "SELL" and req.product == "CNC"):
        risk_check = await evaluate_trade_risk(
            user_id=user_id,
            symbol=req.symbol,
            side=req.side,
            entry_price=price,
            stop_loss=sl,
            target=tgt,
            product=req.product,
            quote=q,
            requested_quantity=req.quantity,
        )
        if not risk_check.get("approved"):
            raise HTTPException(status_code=400, detail=f"Risk rejected order: {'; '.join(risk_check.get('reasons', []))}")

    groww_otype = GrowwAPI.ORDER_TYPE_LIMIT if req.order_type == "LIMIT" else GrowwAPI.ORDER_TYPE_MARKET
    trade = await _execute_live_trade(
        user_id=user_id,
        symbol=req.symbol,
        side=req.side,
        quantity=req.quantity,
        price=price,
        product=req.product,
        stop_loss=sl,
        target=tgt,
        strategy="Manual Live Order",
        confidence=100,
        reasons=[f"Manual LIVE {req.side} ({req.order_type}) order on Groww"],
        autonomous=False,
        order_type=groww_otype,
        limit_price=req.limit_price if req.order_type == "LIMIT" else None,
    )
    return {"message": "Live Groww order placed", "trade": trade}


@router.post("/auto-trader/close/{trade_id}")
async def close_trade_endpoint(trade_id: str, current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    try:
        oid = ObjectId(trade_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid trade ID")

    trade = await db.auto_trades.find_one({"_id": oid, "user_id": user_id, "mode": "live", "status": "OPEN"})
    if not trade:
        raise HTTPException(status_code=404, detail="Open live trade not found")

    q = await get_live_quote(trade["symbol"], user_id=user_id)
    exit_p = float((q or {}).get("last_price") or trade["current_price"] or trade["entry_price"])
    closed = await _close_live_trade(trade, exit_p, reason="Manual Close")
    return {"message": "Live position closed on Groww", "trade": closed}
