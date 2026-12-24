import asyncio
import uuid
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from database import get_db
from auth import get_current_user
from indicators import compute_all_indicators
from market_data import fetch_candles, fetch_live_quote_with_depth
from notifications import emit_alert
from position_manager import compute_candidate_stop, check_partial_profit_eligible
from risk_manager import estimate_transaction_costs
from strategies import select_and_evaluate_strategies

router = APIRouter()

DEFAULT_PAPER_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "mode": "paper",                  # Strictly isolated from live Groww funds
    "initial_capital": 100000.0,
    "virtual_cash": 100000.0,
    "realized_pnl": 0.0,
    "slippage_bps": 5.0,
    "product": "MIS",
    "max_capital_per_trade": 15000.0,
    "max_open_positions": 3,
    "max_daily_loss": 3000.0,
    "min_confidence": 65,
    "watchlist": ["RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "SBIN"],
}


class PaperConfigUpdate(BaseModel):
    initial_capital: Optional[float] = Field(None, ge=5000, le=10000000)
    reset_capital: Optional[bool] = False
    slippage_bps: Optional[float] = Field(None, ge=0.0, le=50.0)
    product: Optional[str] = Field(None, pattern="^(MIS|CNC)$")
    max_capital_per_trade: Optional[float] = Field(None, ge=500, le=5000000)
    max_open_positions: Optional[int] = Field(None, ge=1, le=20)
    max_daily_loss: Optional[float] = Field(None, ge=100, le=1000000)
    min_confidence: Optional[int] = Field(None, ge=50, le=95)
    watchlist: Optional[List[str]] = None


class PaperOrderRequest(BaseModel):
    symbol: str
    side: str = Field(..., pattern="^(BUY|SELL)$")
    quantity: int = Field(..., ge=1, le=10000)
    product: str = Field("MIS", pattern="^(MIS|CNC)$")
    stop_loss: Optional[float] = None
    target: Optional[float] = None


def _apply_slippage(price: float, side: str, slippage_bps: float) -> float:
    slip = slippage_bps / 10000.0
    return round(price * (1.0 + slip) if side == "BUY" else price * (1.0 - slip), 2)


async def get_or_create_paper_config(user_id: str) -> Dict[str, Any]:
    db = get_db()
    cfg = await db.paper_configs.find_one({"user_id": user_id})
    if not cfg:
        cfg = {**DEFAULT_PAPER_CONFIG, "user_id": user_id, "created_at": datetime.utcnow(), "updated_at": datetime.utcnow()}
        await db.paper_configs.insert_one(cfg)
    return cfg


def _serialize_paper(doc: Dict[str, Any]) -> Dict[str, Any]:
    out = {**doc}
    if "_id" in out:
        out["id"] = str(out.pop("_id"))
    for k in ("created_at", "updated_at", "opened_at", "closed_at"):
        if isinstance(out.get(k), datetime):
            out[k] = out[k].isoformat()
    return out


async def _paper_live_price(symbol: str, user_id: str) -> Optional[Dict[str, Any]]:
    # Try live Groww quote first; fall back to latest live candle close if Groww token not set
    q = await fetch_live_quote_with_depth(symbol, user_id=user_id)
    if q and q.get("last_price"):
        return q
    df, meta = await fetch_candles(symbol, timeframe="5m", lookback_days=5, user_id=user_id, persist=False)
    if df is not None and not df.empty:
        return {
            "symbol": symbol.upper(),
            "last_price": round(float(df["Close"].iloc[-1]), 2),
            "volume": int(df["Volume"].iloc[-1]),
            "source": meta.get("source", "candle_live"),
            "timestamp": datetime.utcnow().isoformat(),
        }
    return None


async def open_paper_trade(
    user_id: str,
    symbol: str,
    side: str,
    quantity: int,
    market_price: float,
    stop_loss: float,
    target: float,
    product: str = "MIS",
    strategy: str = "Paper Manual",
    stop_method: str = "ATR_TRAILING",
    entry_atr: float = 0.0,
) -> Dict[str, Any]:
    db = get_db()
    cfg = await get_or_create_paper_config(user_id)
    sym = symbol.upper().strip()
    slippage_bps = float(cfg.get("slippage_bps", 5.0))
    fill_price = _apply_slippage(market_price, side, slippage_bps)

    costs = estimate_transaction_costs(fill_price, int(quantity), product=product, slippage_bps=0.0)
    entry_charges = round(costs["charges"] / 2.0, 2)
    required = round(fill_price * int(quantity) + entry_charges, 2)
    avail = float(cfg.get("virtual_cash", 0.0))
    if avail < required:
        raise HTTPException(400, f"Insufficient virtual paper cash (Available: ₹{avail:,.2f}, Required: ₹{required:,.2f})")

    now = datetime.utcnow()
    await db.paper_configs.update_one(
        {"user_id": user_id},
        {"$set": {"virtual_cash": round(avail - required, 2), "updated_at": now}},
    )

    doc = {
        "user_id": user_id,
        "paper_trade_id": f"PPR-{uuid.uuid4().hex[:10].upper()}",
        "mode": "paper",
        "symbol": sym,
        "side": side,
        "quantity": int(quantity),
        "remaining_quantity": int(quantity),
        "entry_price": fill_price,
        "current_price": fill_price,
        "highest_price_since_entry": fill_price,
        "lowest_price_since_entry": fill_price,
        "initial_stop_loss": round(stop_loss, 2),
        "stop_loss": round(stop_loss, 2),
        "target": round(target, 2),
        "product": product,
        "status": "OPEN",
        "stop_method": stop_method,
        "entry_atr": round(entry_atr or abs(fill_price - stop_loss), 2),
        "atr_multiplier": 2.0,
        "breakeven_done": False,
        "partial_exit_done": False,
        "capital_used": required,
        "charges_paid": entry_charges,
        "unrealized_pnl": 0.0,
        "realized_pnl": 0.0,
        "strategy": strategy,
        "opened_at": now,
        "closed_at": None,
        "updated_at": now,
    }
    res = await db.paper_trades.insert_one(doc)
    doc["_id"] = res.inserted_id
    await emit_alert(user_id, "ORDER_FILLED", f"Paper {side} {sym}", f"Simulated {side} {quantity} {sym} @ ₹{fill_price:.2f}")
    return _serialize_paper(doc)


async def close_paper_trade(trade: Dict[str, Any], market_price: float, reason: str = "Manual Close") -> Dict[str, Any]:
    db = get_db()
    user_id = trade["user_id"]
    cfg = await get_or_create_paper_config(user_id)
    side = trade["side"]
    exit_side = "SELL" if side == "BUY" else "BUY"
    fill_exit = _apply_slippage(market_price, exit_side, float(cfg.get("slippage_bps", 5.0)))

    rem_qty = int(trade.get("remaining_quantity") or trade["quantity"])
    entry = float(trade["entry_price"])
    gross = (fill_exit - entry) * rem_qty if side == "BUY" else (entry - fill_exit) * rem_qty
    exit_charges = round(
        estimate_transaction_costs(fill_exit, rem_qty, product=trade.get("product", "MIS"), slippage_bps=0.0)["charges"] / 2.0,
        2,
    )
    net_leg = round(gross - exit_charges, 2)
    total_realized = round(float(trade.get("realized_pnl", 0.0)) + net_leg, 2)

    now = datetime.utcnow()
    credit_cash = max(0.0, round(entry * rem_qty + gross - exit_charges, 2))
    await db.paper_configs.update_one(
        {"user_id": user_id},
        {
            "$set": {
                "virtual_cash": round(float(cfg.get("virtual_cash", 0.0)) + credit_cash, 2),
                "realized_pnl": round(float(cfg.get("realized_pnl", 0.0)) + net_leg, 2),
                "updated_at": now,
            }
        },
    )

    await db.paper_trades.update_one(
        {"_id": trade["_id"]},
        {
            "$set": {
                "status": "CLOSED",
                "exit_price": fill_exit,
                "current_price": fill_exit,
                "remaining_quantity": 0,
                "unrealized_pnl": 0.0,
                "realized_pnl": total_realized,
                "charges_paid": round(float(trade.get("charges_paid", 0.0)) + exit_charges, 2),
                "close_reason": reason,
                "closed_at": now,
                "updated_at": now,
            }
        },
    )
    updated = await db.paper_trades.find_one({"_id": trade["_id"]})
    await emit_alert(user_id, "POSITION_EXITED", f"Paper Exit {trade['symbol']}", f"{reason} @ ₹{fill_exit:.2f} | Net P&L: ₹{net_leg:+.2f}")
    return _serialize_paper(updated)


async def manage_paper_positions(
    user_id: str,
    quotes_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
    atr_by_symbol: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    db = get_db()
    now = datetime.utcnow()
    open_trades = await db.paper_trades.find({"user_id": user_id, "status": "OPEN"}).to_list(100)
    closed = []
    stops_updated = 0
    partial_exits = 0
    total_unrealized = 0.0

    for t in open_trades:
        sym = t["symbol"]
        q = (quotes_by_symbol or {}).get(sym) or await _paper_live_price(sym, user_id)
        if not q:
            continue
        ltp = float(q["last_price"])
        rem_qty = int(t.get("remaining_quantity") or t["quantity"])
        entry = float(t["entry_price"])
        side = t["side"]
        upnl = round((ltp - entry) * rem_qty if side == "BUY" else (entry - ltp) * rem_qty, 2)

        high_seen = max(float(t.get("highest_price_since_entry") or entry), ltp)
        low_seen = min(float(t.get("lowest_price_since_entry") or entry), ltp)
        await db.paper_trades.update_one(
            {"_id": t["_id"]},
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
        t["highest_price_since_entry"] = high_seen
        t["lowest_price_since_entry"] = low_seen

        sl = float(t["stop_loss"])
        tgt = float(t["target"])
        hit_sl = (ltp <= sl) if side == "BUY" else (ltp >= sl)
        hit_tgt = (ltp >= tgt) if side == "BUY" else (ltp <= tgt)

        if hit_sl or hit_tgt:
            closed.append(await close_paper_trade(t, ltp, reason="Target Hit" if hit_tgt else "Stop-Loss Hit"))
            continue

        # Partial profit booking
        partial = check_partial_profit_eligible(t, ltp)
        if partial:
            bq = partial["book_qty"]
            new_rem = partial["remaining_qty"]
            cfg = await get_or_create_paper_config(user_id)
            exit_side = "SELL" if side == "BUY" else "BUY"
            p_fill = _apply_slippage(ltp, exit_side, float(cfg.get("slippage_bps", 5.0)))
            gross = (p_fill - entry) * bq if side == "BUY" else (entry - p_fill) * bq
            charges = round(estimate_transaction_costs(p_fill, bq, product=t.get("product", "MIS"), slippage_bps=0.0)["charges"] / 2.0, 2)
            net_part = round(gross - charges, 2)
            credit = max(0.0, round(entry * bq + net_part, 2))

            await db.paper_configs.update_one(
                {"user_id": user_id},
                {
                    "$set": {
                        "virtual_cash": round(float(cfg.get("virtual_cash", 0.0)) + credit, 2),
                        "realized_pnl": round(float(cfg.get("realized_pnl", 0.0)) + net_part, 2),
                        "updated_at": now,
                    }
                },
            )
            await db.paper_trades.update_one(
                {"_id": t["_id"]},
                {
                    "$set": {
                        "remaining_quantity": new_rem,
                        "quantity": new_rem,
                        "realized_pnl": round(float(t.get("realized_pnl", 0.0)) + net_part, 2),
                        "partial_exit_done": True,
                        "updated_at": now,
                    }
                },
            )
            t["remaining_quantity"] = new_rem
            t["quantity"] = new_rem
            t["partial_exit_done"] = True
            partial_exits += 1
            await emit_alert(user_id, "PARTIAL_PROFIT_BOOKED", f"Paper Partial Exit {sym}", f"Booked {bq} qty @ ₹{p_fill:.2f}")

        # Trailing / Break-even SL update
        atr_v = (atr_by_symbol or {}).get(sym) or t.get("entry_atr")
        cand = compute_candidate_stop(t, ltp, atr=atr_v)
        if cand["changed"]:
            upd: Dict[str, Any] = {"stop_loss": cand["new_stop"], "updated_at": now}
            if cand["breakeven_reached"]:
                upd["breakeven_done"] = True
            await db.paper_trades.update_one({"_id": t["_id"]}, {"$set": upd})
            stops_updated += 1

        total_unrealized += upnl

    return {"closed": closed, "stops_updated": stops_updated, "partial_exits": partial_exits, "total_unrealized_pnl": round(total_unrealized, 2)}


async def run_paper_cycle(user_id: str, force: bool = False) -> Dict[str, Any]:
    db = get_db()
    cfg = await get_or_create_paper_config(user_id)
    if not force and not cfg.get("enabled"):
        return {"status": "skipped", "reason": "Paper trader stopped"}

    pos_res = await manage_paper_positions(user_id)
    open_docs = await db.paper_trades.find({"user_id": user_id, "status": "OPEN"}).to_list(100)
    open_syms = {d["symbol"] for d in open_docs}
    slots = max(0, int(cfg.get("max_open_positions", 3)) - len(open_docs))

    opened = []
    if slots > 0:
        min_conf = int(cfg.get("min_confidence", 65))
        max_cap = float(cfg.get("max_capital_per_trade", 15000.0))
        for sym in (cfg.get("watchlist") or [])[:10]:
            if slots <= 0 or sym in open_syms:
                continue
            df_5m, _ = await fetch_candles(sym, timeframe="5m", lookback_days=5, user_id=user_id, persist=False)
            if df_5m is None or len(df_5m) < 25:
                continue
            ind = compute_all_indicators(df_5m)
            ev = select_and_evaluate_strategies(df_5m)
            sel = ev.get("selected")
            if not sel or ev.get("action") not in ("BUY", "SELL") or sel["confidence"] < min_conf:
                continue
            q = await _paper_live_price(sym, user_id)
            price = float((q or {}).get("last_price") or sel["entry"])
            cfg = await get_or_create_paper_config(user_id)
            qty = int(min(max_cap, float(cfg.get("virtual_cash", 0.0))) // max(price, 1.0))
            if qty < 1:
                continue
            try:
                opened.append(
                    await open_paper_trade(
                        user_id=user_id,
                        symbol=sym,
                        side=sel["signal"],
                        quantity=qty,
                        market_price=price,
                        stop_loss=sel["stop_loss"],
                        target=sel["target"],
                        product=cfg.get("product", "MIS"),
                        strategy=sel["name"],
                        stop_method=sel.get("stop_method", "ATR_TRAILING"),
                        entry_atr=ind["atr"],
                    )
                )
                open_syms.add(sym)
                slots -= 1
            except Exception:
                continue

    return {"status": "completed", "opened": opened, **pos_res}


# ── API Endpoints ────────────────────────────────────────────────────────────

@router.get("/paper/status")
async def get_paper_status(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    cfg = await get_or_create_paper_config(user_id)
    open_docs = await db.paper_trades.find({"user_id": user_id, "status": "OPEN"}).to_list(100)
    locked = sum(float(d.get("capital_used", 0.0)) for d in open_docs)
    unrealized = sum(float(d.get("unrealized_pnl", 0.0)) for d in open_docs)
    return {
        "config": _serialize_paper(cfg),
        "locked_capital": round(locked, 2),
        "unrealized_pnl": round(unrealized, 2),
        "total_equity": round(float(cfg.get("virtual_cash", 0.0)) + locked + unrealized, 2),
        "open_count": len(open_docs),
        "isolated_from_groww": True,
    }


@router.put("/paper/config")
async def update_paper_config(req: PaperConfigUpdate, current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    await get_or_create_paper_config(user_id)
    updates = {k: v for k, v in req.dict().items() if v is not None and k != "reset_capital"}
    if "watchlist" in updates:
        updates["watchlist"] = [s.upper().strip().replace(".NS", "") for s in updates["watchlist"] if s.strip()]
    if req.reset_capital:
        cap = float(updates.get("initial_capital") or DEFAULT_PAPER_CONFIG["initial_capital"])
        updates["virtual_cash"] = cap
        updates["realized_pnl"] = 0.0
    updates["updated_at"] = datetime.utcnow()
    await db.paper_configs.update_one({"user_id": user_id}, {"$set": updates})
    return {"config": _serialize_paper(await get_or_create_paper_config(user_id))}


@router.post("/auto-trader/paper/start")
async def start_paper_trader(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    await get_or_create_paper_config(user_id)
    await db.paper_configs.update_one({"user_id": user_id}, {"$set": {"enabled": True, "updated_at": datetime.utcnow()}})
    return {"enabled": True, "mode": "paper"}


@router.post("/auto-trader/paper/stop")
async def stop_paper_trader(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    await get_or_create_paper_config(user_id)
    await db.paper_configs.update_one({"user_id": user_id}, {"$set": {"enabled": False, "updated_at": datetime.utcnow()}})
    return {"enabled": False, "mode": "paper"}


@router.post("/paper/run-cycle")
async def force_paper_cycle(current_user: dict = Depends(get_current_user)):
    return await run_paper_cycle(str(current_user["_id"]), force=True)


@router.post("/paper/order")
async def place_paper_order(req: PaperOrderRequest, current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    q = await _paper_live_price(req.symbol, user_id)
    if not q:
        raise HTTPException(404, f"Market price unavailable for {req.symbol.upper()}")
    price = float(q["last_price"])
    sl = req.stop_loss if req.stop_loss else round(price * (0.985 if req.side == "BUY" else 1.015), 2)
    tgt = req.target if req.target else round(price * (1.03 if req.side == "BUY" else 0.97), 2)
    trade = await open_paper_trade(user_id, req.symbol, req.side, req.quantity, price, sl, tgt, product=req.product)
    return {"trade": trade}


@router.post("/paper/close/{trade_id}")
async def close_paper_order_endpoint(trade_id: str, current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    try:
        oid = ObjectId(trade_id)
    except Exception:
        oid = trade_id
    t = await db.paper_trades.find_one({"_id": oid, "user_id": user_id, "status": "OPEN"})
    if not t:
        raise HTTPException(404, "Open paper trade not found")
    q = await _paper_live_price(t["symbol"], user_id)
    exit_p = float((q or {}).get("last_price") or t["current_price"] or t["entry_price"])
    return {"trade": await close_paper_trade(t, exit_p, reason="Manual Close")}


@router.get("/paper/positions")
async def get_paper_positions(current_user: dict = Depends(get_current_user)):
    db = get_db()
    docs = await db.paper_trades.find({"user_id": str(current_user["_id"]), "status": "OPEN"}).sort("opened_at", -1).to_list(100)
    return {"positions": [_serialize_paper(d) for d in docs]}


@router.get("/paper/history")
async def get_paper_history(current_user: dict = Depends(get_current_user)):
    db = get_db()
    docs = await db.paper_trades.find({"user_id": str(current_user["_id"]), "status": "CLOSED"}).sort("closed_at", -1).to_list(200)
    return {"history": [_serialize_paper(d) for d in docs]}


@router.get("/paper/performance")
async def get_paper_performance(current_user: dict = Depends(get_current_user)):
    db = get_db()
    closed = await db.paper_trades.find({"user_id": str(current_user["_id"]), "status": "CLOSED"}).to_list(500)
    by_strat: Dict[str, Dict[str, Any]] = {}
    for t in closed:
        s = t.get("strategy") or "Paper"
        rec = by_strat.setdefault(s, {"strategy": s, "trades": 0, "wins": 0, "net_pnl": 0.0})
        rec["trades"] += 1
        p = float(t.get("realized_pnl", 0.0))
        rec["net_pnl"] = round(rec["net_pnl"] + p, 2)
        if p > 0:
            rec["wins"] += 1
    for rec in by_strat.values():
        rec["win_rate"] = round((rec["wins"] / rec["trades"]) * 100.0, 1) if rec["trades"] else 0.0
    return {"total_closed": len(closed), "strategies": list(by_strat.values())}
