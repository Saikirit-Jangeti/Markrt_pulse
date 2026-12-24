from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List, Tuple
import math

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from database import get_db
from auth import get_current_user
from broker import (
    get_user_groww_account,
    fetch_live_groww_cash,
    reconcile_user_broker_state,
)

router = APIRouter()

# NSE Sector Lookup for Sector Exposure Control
SECTOR_MAP: Dict[str, str] = {
    "RELIANCE": "ENERGY", "ONGC": "ENERGY", "BPCL": "ENERGY", "NTPC": "UTILITIES", "POWERGRID": "UTILITIES",
    "TCS": "IT", "INFY": "IT", "WIPRO": "IT", "HCLTECH": "IT", "TECHM": "IT",
    "HDFCBANK": "BANKING", "ICICIBANK": "BANKING", "SBIN": "BANKING", "KOTAKBANK": "BANKING",
    "AXISBANK": "BANKING", "INDUSINDBK": "BANKING", "BAJFINANCE": "FINANCIALS", "BAJAJFINSV": "FINANCIALS",
    "HDFCLIFE": "FINANCIALS", "SBILIFE": "FINANCIALS",
    "ITC": "FMCG", "HINDUNILVR": "FMCG", "NESTLEIND": "FMCG", "BRITANNIA": "FMCG", "TATACONSUM": "FMCG",
    "LT": "INFRA", "ADANIENT": "INFRA", "ADANIPORTS": "INFRA", "ULTRACEMCO": "MATERIALS",
    "TATASTEEL": "METALS", "JSWSTEEL": "METALS", "HINDALCO": "METALS", "COALINDIA": "METALS", "VEDL": "METALS",
    "MARUTI": "AUTO", "M&M": "AUTO", "EICHERMOT": "AUTO", "HEROMOTOCO": "AUTO", "TATAMOTORS": "AUTO",
    "SUNPHARMA": "PHARMA", "DRREDDY": "PHARMA", "CIPLA": "PHARMA", "DIVISLAB": "PHARMA", "APOLLOHOSP": "PHARMA",
    "BHARTIARTL": "TELECOM", "ASIANPAINT": "CONSUMER", "TITAN": "CONSUMER", "PIDILITIND": "MATERIALS",
}

DEFAULT_RISK_CONFIG: Dict[str, Any] = {
    "max_risk_per_trade_inr": 500.0,         # 1. Max risk per trade (INR)
    "max_risk_per_trade_pct": 1.0,           #    and % of account equity
    "max_daily_loss_inr": 2000.0,            # 2. Max daily realised + unrealised loss
    "max_weekly_loss_inr": 5000.0,           # 2b. Max weekly realised + unrealised loss
    "max_open_positions": 3,                 # 3. Max concurrent open positions
    "max_trades_per_day": 10,                # 3b. Max live trades per day
    "max_total_capital_deployed_inr": 50000.0,  # 4. Max total deployed capital
    "max_symbol_exposure_pct": 25.0,         # 5. Max % of capital in a single symbol
    "max_sector_exposure_pct": 40.0,         # 6. Max % of capital in a single sector
    "max_order_value_inr": 25000.0,          # 7. Max single order notional value
    "max_leverage": 1.0,                     # 8. Max allowed leverage (1.0 = no leverage)
    "min_liquidity_volume": 10000,           # 9. Minimum bar/session volume
    "max_bid_ask_spread_pct": 0.5,           # 10. Max allowed bid-ask spread %
    "min_risk_reward": 1.5,                  # 11. Minimum acceptable R:R
    "max_consecutive_losses": 3,             # 12. Max consecutive losing trades
    "max_drawdown_pct": 10.0,                # 13. Max account drawdown %
    "max_quote_age_seconds": 30,             # 14. Market data freshness SLA
    "slippage_bps": 5.0,                     # Expected execution slippage (0.05%)
    "brokerage_flat_per_order": 20.0,        # Groww equity order cap (INR 20)
    "entries_paused": False,                 # Kill switch tier 1
    "kill_switch_active": False,             # Kill switch tier 3
    "kill_switch_reason": None,
    "emergency_policy": "SQUARE_OFF_ALL",    # SQUARE_OFF_ALL | PROTECTIVE_HOLD
}


# ── Pydantic Models ──────────────────────────────────────────────────────────

class RiskConfigUpdate(BaseModel):
    max_risk_per_trade_inr: Optional[float] = Field(None, ge=50, le=500000)
    max_risk_per_trade_pct: Optional[float] = Field(None, ge=0.1, le=10.0)
    max_daily_loss_inr: Optional[float] = Field(None, ge=100, le=1000000)
    max_weekly_loss_inr: Optional[float] = Field(None, ge=200, le=5000000)
    max_open_positions: Optional[int] = Field(None, ge=1, le=20)
    max_trades_per_day: Optional[int] = Field(None, ge=1, le=100)
    max_total_capital_deployed_inr: Optional[float] = Field(None, ge=500, le=10000000)
    max_symbol_exposure_pct: Optional[float] = Field(None, ge=5.0, le=100.0)
    max_sector_exposure_pct: Optional[float] = Field(None, ge=10.0, le=100.0)
    max_order_value_inr: Optional[float] = Field(None, ge=500, le=5000000)
    max_leverage: Optional[float] = Field(None, ge=1.0, le=5.0)
    min_liquidity_volume: Optional[int] = Field(None, ge=0, le=10000000)
    max_bid_ask_spread_pct: Optional[float] = Field(None, ge=0.05, le=5.0)
    min_risk_reward: Optional[float] = Field(None, ge=1.0, le=10.0)
    max_consecutive_losses: Optional[int] = Field(None, ge=1, le=20)
    max_drawdown_pct: Optional[float] = Field(None, ge=1.0, le=50.0)
    max_quote_age_seconds: Optional[int] = Field(None, ge=5, le=300)
    slippage_bps: Optional[float] = Field(None, ge=0.0, le=100.0)
    emergency_policy: Optional[str] = Field(None, pattern="^(SQUARE_OFF_ALL|PROTECTIVE_HOLD)$")


class ResetKillSwitchRequest(BaseModel):
    authorize_restart: bool


# ── Helpers ──────────────────────────────────────────────────────────────────

def get_symbol_sector(symbol: str) -> str:
    return SECTOR_MAP.get(symbol.upper().strip().replace(".NS", ""), "OTHER")


def estimate_transaction_costs(
    entry_price: float,
    quantity: int,
    product: str = "MIS",
    slippage_bps: float = 5.0,
    brokerage_per_order: float = 20.0,
) -> Dict[str, float]:
    """
    Estimate round-trip Indian NSE equity charges (brokerage, STT, exchange fees,
    SEBI fee, stamp duty, GST, and estimated slippage).
    """
    notional = entry_price * quantity
    if notional <= 0 or quantity <= 0:
        return {"total_cost": 0.0, "per_share_cost": 0.0, "slippage": 0.0, "charges": 0.0}

    # Brokerage: min(20, 0.05% of order) per leg (conservative Groww equity cap)
    leg_brokerage = min(brokerage_per_order, notional * 0.0005)
    brokerage = leg_brokerage * 2

    # STT: 0.025% on sell side for MIS; 0.1% both sides for CNC
    stt = (notional * 0.00025) if product == "MIS" else (notional * 0.001 * 2)
    # NSE txn charge ~0.00325% each side + SEBI 0.0001% each side + stamp 0.003%/0.015% buy
    exchange_sebi = notional * 0.0000335 * 2
    stamp = notional * (0.00003 if product == "MIS" else 0.00015)
    gst = 0.18 * (brokerage + exchange_sebi)
    charges = round(brokerage + stt + exchange_sebi + stamp + gst, 2)

    slippage = round(notional * (slippage_bps / 10000.0) * 2, 2)
    total_cost = round(charges + slippage, 2)
    per_share = round(total_cost / quantity, 4)

    return {
        "total_cost": total_cost,
        "per_share_cost": per_share,
        "slippage": slippage,
        "charges": charges,
    }


async def log_risk_event(
    user_id: str,
    event_type: str,
    severity: str,
    message: str,
    details: Optional[Dict[str, Any]] = None,
):
    db = get_db()
    await db.risk_events.insert_one({
        "user_id": user_id,
        "event_type": event_type,
        "severity": severity,
        "message": message,
        "details": details or {},
        "created_at": datetime.utcnow(),
    })


async def get_or_create_risk_config(user_id: str) -> Dict[str, Any]:
    db = get_db()
    cfg = await db.risk_configs.find_one({"user_id": user_id})
    if not cfg:
        cfg = {**DEFAULT_RISK_CONFIG, "user_id": user_id, "created_at": datetime.utcnow(), "updated_at": datetime.utcnow()}
        await db.risk_configs.insert_one(cfg)
    return cfg


def _serialize_risk_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in cfg.items() if k != "_id"}
    for k in ("created_at", "updated_at", "kill_switch_at"):
        if isinstance(out.get(k), datetime):
            out[k] = out[k].isoformat()
    return out


async def compute_portfolio_risk_metrics(user_id: str, available_cash: Optional[float] = None) -> Dict[str, Any]:
    db = get_db()
    now = datetime.utcnow()
    ist_now = now + timedelta(hours=5, minutes=30)
    ist_start = datetime(ist_now.year, ist_now.month, ist_now.day) - timedelta(hours=5, minutes=30)
    ist_week_start = ist_start - timedelta(days=ist_now.weekday())

    open_trades = await db.auto_trades.find(
        {"user_id": user_id, "mode": "live", "status": "OPEN"}
    ).to_list(100)
    closed_trades = await db.auto_trades.find(
        {"user_id": user_id, "mode": "live", "status": "CLOSED"}
    ).sort("closed_at", -1).to_list(500)

    deployed_capital = sum(float(t.get("capital_used", 0)) for t in open_trades)
    unrealized_pnl = sum(float(t.get("unrealized_pnl", 0)) for t in open_trades)

    todays_realized = 0.0
    weekly_realized = 0.0
    todays_closed_count = 0
    for t in closed_trades:
        ca = t.get("closed_at")
        if isinstance(ca, datetime):
            if ca >= ist_start:
                todays_realized += float(t.get("realized_pnl", 0))
                todays_closed_count += 1
            if ca >= ist_week_start:
                weekly_realized += float(t.get("realized_pnl", 0))

    todays_open_count = sum(
        1 for t in open_trades if isinstance(t.get("opened_at"), datetime) and t["opened_at"] >= ist_start
    )
    todays_trade_count = todays_closed_count + todays_open_count

    daily_pnl = round(todays_realized + unrealized_pnl, 2)
    weekly_pnl = round(weekly_realized + unrealized_pnl, 2)

    # Consecutive losses (newest first)
    consecutive_losses = 0
    for t in closed_trades:
        if float(t.get("realized_pnl", 0)) < 0:
            consecutive_losses += 1
        else:
            break

    # Realized equity curve & max drawdown %
    chronological = list(reversed(closed_trades))
    base_equity = max(float(available_cash or 0.0) + deployed_capital, 1.0)
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for t in chronological:
        cum += float(t.get("realized_pnl", 0))
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd
    current_dd_inr = round(max(0.0, peak - cum) + max(0.0, -unrealized_pnl), 2)
    current_dd_pct = round((current_dd_inr / max(base_equity + peak, 1.0)) * 100.0, 2)

    symbol_exposure: Dict[str, float] = {}
    sector_exposure: Dict[str, float] = {}
    for t in open_trades:
        sym = (t.get("symbol") or "").upper()
        cap = float(t.get("capital_used", 0))
        sec = get_symbol_sector(sym)
        symbol_exposure[sym] = round(symbol_exposure.get(sym, 0.0) + cap, 2)
        sector_exposure[sec] = round(sector_exposure.get(sec, 0.0) + cap, 2)

    return {
        "open_positions_count": len(open_trades),
        "deployed_capital": round(deployed_capital, 2),
        "todays_realized_pnl": round(todays_realized, 2),
        "unrealized_pnl": round(unrealized_pnl, 2),
        "daily_pnl": daily_pnl,
        "weekly_realized_pnl": round(weekly_realized, 2),
        "weekly_pnl": weekly_pnl,
        "todays_trade_count": todays_trade_count,
        "consecutive_losses": consecutive_losses,
        "current_drawdown_inr": current_dd_inr,
        "current_drawdown_pct": current_dd_pct,
        "symbol_exposure": symbol_exposure,
        "sector_exposure": sector_exposure,
    }


def _extract_quote_spread_pct(quote: Dict[str, Any]) -> Optional[float]:
    raw = quote.get("raw") if isinstance(quote.get("raw"), dict) else {}
    depth = raw.get("depth") if isinstance(raw.get("depth"), dict) else {}
    buys = depth.get("buy") or []
    sells = depth.get("sell") or []
    try:
        best_bid = float(buys[0].get("price") or 0) if buys else 0.0
        best_ask = float(sells[0].get("price") or 0) if sells else 0.0
        if best_bid > 0 and best_ask > 0 and best_ask >= best_bid:
            mid = (best_bid + best_ask) / 2.0
            return round(((best_ask - best_bid) / mid) * 100.0, 4)
    except Exception:
        pass
    if quote.get("bid_ask_spread_pct") is not None:
        return float(quote["bid_ask_spread_pct"])
    return None


def _is_quote_fresh(quote: Optional[Dict[str, Any]], max_age_seconds: int) -> Tuple[bool, str]:
    if not quote or not quote.get("last_price"):
        return False, "Missing market quote"
    ts = quote.get("timestamp")
    if not ts:
        return True, "OK"
    try:
        if isinstance(ts, str):
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).replace(tzinfo=None)
        elif isinstance(ts, datetime):
            dt = ts
        else:
            return True, "OK"
        age = (datetime.utcnow() - dt).total_seconds()
        if age > max_age_seconds:
            return False, f"Stale market quote ({int(age)}s > {max_age_seconds}s)"
    except Exception:
        return True, "OK"
    return True, "OK"


# ── Core Position Sizing & Trade Risk Approval ───────────────────────────────

def calculate_position_size(
    entry_price: float,
    stop_loss: float,
    available_cash: float,
    risk_cfg: Dict[str, Any],
    metrics: Dict[str, Any],
    symbol: str,
    product: str = "MIS",
    lot_size: int = 1,
    total_equity: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Quantity = Allowed monetary risk / (|entry - stop_loss| + per-share cost/slippage),
    then clamped by available cash, order value cap, total deployed cap,
    symbol exposure cap, sector exposure cap, leverage, and lot size.
    """
    if entry_price <= 0 or stop_loss <= 0:
        return {"quantity": 0, "reason": "Invalid entry or stop-loss price"}

    stop_dist = abs(entry_price - stop_loss)
    if stop_dist <= 0:
        return {"quantity": 0, "reason": "Stop-loss equals entry price (zero stop distance)"}

    equity = float(total_equity or (available_cash + metrics.get("deployed_capital", 0.0)))
    allowed_risk_inr = float(risk_cfg.get("max_risk_per_trade_inr", 500.0))
    pct_cap = equity * (float(risk_cfg.get("max_risk_per_trade_pct", 1.0)) / 100.0)
    if equity > 0 and pct_cap > 0:
        allowed_risk_inr = min(allowed_risk_inr, pct_cap)

    slippage_bps = float(risk_cfg.get("slippage_bps", 5.0))
    brokerage_flat = float(risk_cfg.get("brokerage_flat_per_order", 20.0))

    # Iterative cost-adjusted sizing (2 passes converges cleanly)
    raw_qty = int(allowed_risk_inr // stop_dist)
    if raw_qty < lot_size:
        return {"quantity": 0, "reason": f"Allowed risk ₹{allowed_risk_inr:.2f} too small for stop distance ₹{stop_dist:.2f}"}

    costs = estimate_transaction_costs(entry_price, raw_qty, product, slippage_bps, brokerage_flat)
    eff_risk_per_share = stop_dist + costs["per_share_cost"]
    qty = int(allowed_risk_inr // eff_risk_per_share)

    # Apply caps in INR
    leverage = float(risk_cfg.get("max_leverage", 1.0)) if product == "MIS" else 1.0
    max_cash_order = available_cash * leverage
    max_order_val = float(risk_cfg.get("max_order_value_inr", 25000.0))
    max_deployed = float(risk_cfg.get("max_total_capital_deployed_inr", 50000.0))
    remaining_deployable = max(0.0, max_deployed - float(metrics.get("deployed_capital", 0.0)))

    sym = symbol.upper().strip()
    sec = get_symbol_sector(sym)
    base_cap = min(equity, max_deployed) if equity > 0 else max_deployed
    max_sym_inr = base_cap * (float(risk_cfg.get("max_symbol_exposure_pct", 25.0)) / 100.0)
    rem_sym_inr = max(0.0, max_sym_inr - float(metrics.get("symbol_exposure", {}).get(sym, 0.0)))

    max_sec_inr = base_cap * (float(risk_cfg.get("max_sector_exposure_pct", 40.0)) / 100.0)
    rem_sec_inr = max(0.0, max_sec_inr - float(metrics.get("sector_exposure", {}).get(sec, 0.0)))

    max_notional = min(max_cash_order, max_order_val, remaining_deployable, rem_sym_inr, rem_sec_inr)
    qty_by_cap = int(max_notional // entry_price)
    qty = min(qty, qty_by_cap)

    if lot_size > 1:
        qty = (qty // lot_size) * lot_size

    if qty < lot_size:
        return {
            "quantity": 0,
            "reason": f"Position cap reached (max notional ₹{max_notional:,.2f} < 1 lot @ ₹{entry_price:.2f})",
        }

    final_costs = estimate_transaction_costs(entry_price, qty, product, slippage_bps, brokerage_flat)
    est_risk = round(qty * stop_dist + final_costs["total_cost"], 2)

    return {
        "quantity": qty,
        "notional_value": round(qty * entry_price, 2),
        "allowed_risk_inr": round(allowed_risk_inr, 2),
        "estimated_risk_inr": est_risk,
        "estimated_costs": final_costs,
        "sector": sec,
        "reason": "Approved",
    }


async def evaluate_trade_risk(
    user_id: str,
    symbol: str,
    side: str,
    entry_price: float,
    stop_loss: float,
    target: float,
    product: str,
    quote: Optional[Dict[str, Any]],
    requested_quantity: Optional[int] = None,
    lot_size: int = 1,
    skip_broker_check: bool = False,
    available_cash_override: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Independent gatekeeper: evaluates all 15 risk controls.
    Returns {"approved": bool, "quantity": int, "reasons": [...], "sizing": {...}, "metrics": {...}}.
    """
    cfg = await get_or_create_risk_config(user_id)
    reasons: List[str] = []

    # 15. Broker connection & reconciliation check
    if not skip_broker_check:
        acct = await get_user_groww_account(user_id)
        if not acct or not acct.get("connected"):
            return await _reject(user_id, symbol, "BROKER_DISCONNECTED", "Groww broker is not connected.")
        if acct.get("token_expired"):
            return await _reject(user_id, symbol, "TOKEN_EXPIRED", "Groww access token is expired.")
        if acct.get("reconciliation_blocked"):
            return await _reject(user_id, symbol, "RECONCILIATION_BLOCKED", "Broker reconciliation blocked new entries.")

    # Kill switch & pause gates
    if cfg.get("kill_switch_active"):
        return await _reject(user_id, symbol, "KILL_SWITCH_ACTIVE", "Kill switch active — explicit authorization required.")
    if cfg.get("entries_paused"):
        return await _reject(user_id, symbol, "ENTRIES_PAUSED", "New entries are currently paused.")

    # 14. Market data freshness
    fresh, fresh_msg = _is_quote_fresh(quote, int(cfg.get("max_quote_age_seconds", 30)))
    if not fresh:
        return await _reject(user_id, symbol, "STALE_MARKET_DATA", fresh_msg)

    # 9. Minimum liquidity
    min_vol = int(cfg.get("min_liquidity_volume", 10000))
    vol = int((quote or {}).get("volume") or 0)
    if min_vol > 0 and vol < min_vol:
        reasons.append(f"Insufficient liquidity: volume {vol} < {min_vol}")

    # 10. Maximum bid-ask spread
    spread = _extract_quote_spread_pct(quote or {})
    max_spread = float(cfg.get("max_bid_ask_spread_pct", 0.5))
    if spread is not None and spread > max_spread:
        reasons.append(f"Bid-ask spread {spread}% exceeds max {max_spread}%")

    # 11. Minimum acceptable R:R
    risk_dist = abs(entry_price - stop_loss)
    reward_dist = abs(target - entry_price)
    if risk_dist <= 0 or (side == "BUY" and stop_loss >= entry_price) or (side == "SELL" and stop_loss <= entry_price):
        reasons.append("Invalid stop-loss placement relative to entry price")
    else:
        rr = reward_dist / risk_dist
        min_rr = float(cfg.get("min_risk_reward", 1.5))
        if rr < min_rr:
            reasons.append(f"Risk/Reward 1:{rr:.2f} below minimum 1:{min_rr:.2f}")

    available_cash = (
        float(available_cash_override)
        if available_cash_override is not None
        else await fetch_live_groww_cash(user_id, product=product)
    )
    metrics = await compute_portfolio_risk_metrics(user_id, available_cash=available_cash)

    # 2. Daily loss limit
    max_daily = float(cfg.get("max_daily_loss_inr", 2000.0))
    if metrics["daily_pnl"] <= -abs(max_daily):
        await trigger_kill_switch_internal(
            user_id,
            reason=f"Daily loss ₹{metrics['daily_pnl']:.2f} breached -₹{max_daily:.2f}",
            square_off=False,
        )
        return await _reject(user_id, symbol, "DAILY_LOSS_LIMIT", f"Daily loss limit -₹{max_daily:.2f} breached.")

    # 2b. Weekly loss limit
    max_weekly = float(cfg.get("max_weekly_loss_inr", 5000.0))
    if metrics.get("weekly_pnl", 0.0) <= -abs(max_weekly):
        await trigger_kill_switch_internal(
            user_id,
            reason=f"Weekly loss ₹{metrics['weekly_pnl']:.2f} breached -₹{max_weekly:.2f}",
            square_off=False,
        )
        return await _reject(user_id, symbol, "WEEKLY_LOSS_LIMIT", f"Weekly loss limit -₹{max_weekly:.2f} breached.")

    # 3. Max open positions & max trades per day
    if metrics["open_positions_count"] >= int(cfg.get("max_open_positions", 3)):
        reasons.append(f"Max open positions ({cfg['max_open_positions']}) reached")
    max_tpd = int(cfg.get("max_trades_per_day", 10))
    if metrics.get("todays_trade_count", 0) >= max_tpd:
        reasons.append(f"Max daily trades ({max_tpd}) reached")

    # 12. Max consecutive losses
    max_consec = int(cfg.get("max_consecutive_losses", 3))
    if metrics["consecutive_losses"] >= max_consec:
        reasons.append(f"Consecutive losses ({metrics['consecutive_losses']}) reached limit ({max_consec})")

    # 13. Max account drawdown
    max_dd = float(cfg.get("max_drawdown_pct", 10.0))
    if metrics["current_drawdown_pct"] >= max_dd:
        reasons.append(f"Account drawdown {metrics['current_drawdown_pct']}% >= limit {max_dd}%")

    if reasons:
        return await _reject(user_id, symbol, "RISK_RULE_VIOLATION", "; ".join(reasons), {"reasons": reasons})

    # Sizing & exposure checks (1, 4, 5, 6, 7, 8)
    sizing = calculate_position_size(
        entry_price=entry_price,
        stop_loss=stop_loss,
        available_cash=available_cash,
        risk_cfg=cfg,
        metrics=metrics,
        symbol=symbol,
        product=product,
        lot_size=lot_size,
    )
    if sizing["quantity"] < 1:
        return await _reject(user_id, symbol, "SIZING_REJECTED", sizing["reason"], {"sizing": sizing})

    final_qty = sizing["quantity"]
    if requested_quantity is not None:
        if requested_quantity > final_qty:
            return await _reject(
                user_id,
                symbol,
                "QUANTITY_EXCEEDS_RISK",
                f"Requested qty {requested_quantity} exceeds risk-approved max {final_qty}",
                {"sizing": sizing},
            )
        final_qty = requested_quantity

    return {
        "approved": True,
        "quantity": final_qty,
        "sizing": sizing,
        "metrics": metrics,
        "reasons": [],
    }


async def _reject(
    user_id: str,
    symbol: str,
    event_type: str,
    message: str,
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    await log_risk_event(user_id, event_type, "WARN", f"{symbol}: {message}", details)
    return {
        "approved": False,
        "quantity": 0,
        "reasons": [message],
        "event_type": event_type,
    }


# ── Kill Switch Tiers ────────────────────────────────────────────────────────

async def trigger_kill_switch_internal(
    user_id: str,
    reason: str,
    square_off: bool = True,
) -> Dict[str, Any]:
    db = get_db()
    now = datetime.utcnow()

    # Tier 1 + Tier 2 + Tier 3 state persistence
    await db.risk_configs.update_one(
        {"user_id": user_id},
        {
            "$set": {
                "entries_paused": True,
                "kill_switch_active": True,
                "kill_switch_reason": reason,
                "kill_switch_at": now,
                "updated_at": now,
            }
        },
        upsert=True,
    )
    await db.auto_trader_configs.update_one(
        {"user_id": user_id},
        {"$set": {"enabled": False, "kill_switch_triggered": True, "updated_at": now}},
    )
    await log_risk_event(user_id, "KILL_SWITCH_TRIGGERED", "CRITICAL", reason)

    reconciliation = None
    try:
        reconciliation = await reconcile_user_broker_state(user_id)
    except Exception:
        reconciliation = {"reconciled": False}

    closed = []
    if square_off:
        from auto_trader import _close_live_trade
        from broker import get_live_quote
        open_trades = await db.auto_trades.find(
            {"user_id": user_id, "mode": "live", "status": "OPEN"}
        ).to_list(100)
        for t in open_trades:
            q = await get_live_quote(t["symbol"], user_id=user_id)
            exit_p = float((q or {}).get("last_price") or t.get("current_price") or t.get("entry_price"))
            try:
                closed.append(await _close_live_trade(t, exit_p, reason=f"Kill Switch: {reason}"))
            except Exception:
                pass

    return {
        "kill_switch_active": True,
        "entries_paused": True,
        "auto_trading_disabled": True,
        "reason": reason,
        "reconciliation": reconciliation,
        "closed_positions": closed,
    }


# ── API Endpoints ────────────────────────────────────────────────────────────

@router.get("/risk/config")
@router.get("/risk/settings")
async def get_risk_config(current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    cfg = await get_or_create_risk_config(user_id)
    return {"config": _serialize_risk_config(cfg)}


@router.put("/risk/config")
@router.put("/risk/settings")
async def update_risk_config(req: RiskConfigUpdate, current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    await get_or_create_risk_config(user_id)

    updates = {k: v for k, v in req.dict().items() if v is not None}
    if not updates:
        raise HTTPException(status_code=400, detail="No fields supplied")
    updates["updated_at"] = datetime.utcnow()

    await db.risk_configs.update_one({"user_id": user_id}, {"$set": updates})
    await log_risk_event(user_id, "RISK_CONFIG_UPDATED", "INFO", "Risk configuration updated", updates)
    cfg = await db.risk_configs.find_one({"user_id": user_id})
    return {"message": "Risk configuration saved", "config": _serialize_risk_config(cfg)}


@router.get("/risk/status")
async def get_risk_status(current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    cfg = await get_or_create_risk_config(user_id)
    acct = await get_user_groww_account(user_id)
    cash = await fetch_live_groww_cash(user_id, product="MIS") if (acct and acct.get("connected")) else 0.0
    metrics = await compute_portfolio_risk_metrics(user_id, available_cash=cash)
    max_daily = float(cfg.get("max_daily_loss_inr", 2000.0))
    remaining_loss_budget = round(max(0.0, max_daily + min(0.0, metrics["daily_pnl"])), 2)

    return {
        "config": _serialize_risk_config(cfg),
        "metrics": {
            **metrics,
            "available_cash": cash,
            "remaining_daily_risk_budget": remaining_loss_budget,
        },
        "broker_health": {
            "connected": bool(acct and acct.get("connected")),
            "token_expired": bool(acct and acct.get("token_expired")),
            "reconciliation_blocked": bool(acct and acct.get("reconciliation_blocked")),
        },
    }


@router.post("/risk/pause")
async def pause_entries(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    await get_or_create_risk_config(user_id)
    await db.risk_configs.update_one(
        {"user_id": user_id},
        {"$set": {"entries_paused": True, "updated_at": datetime.utcnow()}},
    )
    await log_risk_event(user_id, "ENTRIES_PAUSED", "INFO", "New trade entries paused by user")
    return {"entries_paused": True}


@router.post("/risk/resume")
async def resume_entries(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    cfg = await get_or_create_risk_config(user_id)
    if cfg.get("kill_switch_active"):
        raise HTTPException(
            status_code=409,
            detail="Kill switch is active. Use /risk/reset-kill-switch with explicit authorization first.",
        )
    await db.risk_configs.update_one(
        {"user_id": user_id},
        {"$set": {"entries_paused": False, "updated_at": datetime.utcnow()}},
    )
    await log_risk_event(user_id, "ENTRIES_RESUMED", "INFO", "New trade entries resumed by user")
    return {"entries_paused": False}


@router.post("/risk/kill-switch")
async def api_trigger_kill_switch(current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    cfg = await get_or_create_risk_config(user_id)
    square_off = cfg.get("emergency_policy", "SQUARE_OFF_ALL") == "SQUARE_OFF_ALL"
    return await trigger_kill_switch_internal(user_id, reason="Manual emergency kill switch", square_off=square_off)


@router.post("/risk/reset-kill-switch")
async def reset_kill_switch(req: ResetKillSwitchRequest, current_user: dict = Depends(get_current_user)):
    if not req.authorize_restart:
        raise HTTPException(status_code=400, detail="Explicit authorize_restart=true is required to clear kill switch.")
    db = get_db()
    user_id = str(current_user["_id"])
    now = datetime.utcnow()
    await db.risk_configs.update_one(
        {"user_id": user_id},
        {"$set": {"kill_switch_active": False, "entries_paused": False, "kill_switch_reason": None, "updated_at": now}},
    )
    await db.auto_trader_configs.update_one(
        {"user_id": user_id},
        {"$set": {"kill_switch_triggered": False, "updated_at": now}},
    )
    await log_risk_event(user_id, "KILL_SWITCH_AUTHORIZED_RESET", "WARN", "Kill switch explicitly reset by user")
    return {"kill_switch_active": False, "entries_paused": False, "message": "Kill switch cleared. You may re-enable automation manually."}


@router.get("/risk/events")
async def list_risk_events(current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    docs = await db.risk_events.find({"user_id": user_id}).sort("created_at", -1).to_list(100)
    out = []
    for d in docs:
        c = d.get("created_at")
        out.append({
            "id": str(d.get("_id")),
            "event_type": d.get("event_type"),
            "severity": d.get("severity"),
            "message": d.get("message"),
            "details": d.get("details", {}),
            "created_at": c.isoformat() if isinstance(c, datetime) else c,
        })
    return {"events": out}
