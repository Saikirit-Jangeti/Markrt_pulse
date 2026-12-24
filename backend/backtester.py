from datetime import datetime
from typing import Dict, Any, List, Optional
import math
import numpy as np
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from database import get_db
from auth import get_current_user
from indicators import compute_all_indicators
from market_data import fetch_candles
from position_manager import compute_candidate_stop, check_partial_profit_eligible
from regime import classify_market_regime
from risk_manager import estimate_transaction_costs
from strategies import STRATEGY_RUNNERS, select_and_evaluate_strategies

router = APIRouter()


class BacktestRunRequest(BaseModel):
    symbol: str
    timeframe: str = Field("15m", pattern="^(1m|3m|5m|15m|30m|1h|1d)$")
    strategy_id: str = Field("AUTO_REGIME")
    lookback_days: int = Field(60, ge=5, le=1095)
    initial_capital: float = Field(100000.0, ge=5000, le=10000000)
    risk_per_trade_pct: float = Field(1.0, ge=0.1, le=5.0)
    slippage_bps: float = Field(5.0, ge=0.0, le=50.0)
    spread_bps: float = Field(4.0, ge=0.0, le=50.0)
    product: str = Field("MIS", pattern="^(MIS|CNC)$")
    walk_forward_folds: int = Field(3, ge=1, le=10)


def _apply_slippage_and_spread(price: float, side: str, slippage_bps: float, spread_bps: float) -> float:
    half_spread = (spread_bps / 2.0) / 10000.0
    slip = slippage_bps / 10000.0
    adj = half_spread + slip
    if side == "BUY":
        return round(price * (1.0 + adj), 2)
    return round(price * (1.0 - adj), 2)


def compute_backtest_metrics(
    trades: List[Dict[str, Any]],
    initial_capital: float,
    equity_curve: List[float],
) -> Dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {
            "total_return_pct": 0.0,
            "net_profit": 0.0,
            "gross_profit": 0.0,
            "gross_loss": 0.0,
            "total_costs": 0.0,
            "win_rate": 0.0,
            "average_profit": 0.0,
            "average_loss": 0.0,
            "profit_factor": 0.0,
            "max_drawdown_inr": 0.0,
            "max_drawdown_pct": 0.0,
            "sharpe_ratio": 0.0,
            "sortino_ratio": 0.0,
            "expectancy": 0.0,
            "avg_risk_reward": 0.0,
            "number_of_trades": 0,
            "max_consecutive_losses": 0,
            "performance_by_regime": {},
        }

    pnls = [float(t["net_pnl"]) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    total_costs = round(sum(float(t.get("costs", 0.0)) for t in trades), 2)
    gross_profit = round(sum(wins), 2)
    gross_loss = round(abs(sum(losses)), 2)
    net_profit = round(sum(pnls), 2)
    total_return_pct = round((net_profit / initial_capital) * 100.0, 2) if initial_capital > 0 else 0.0
    win_rate = round((len(wins) / n) * 100.0, 2)
    avg_profit = round(float(np.mean(wins)), 2) if wins else 0.0
    avg_loss = round(float(np.mean([abs(x) for x in losses])), 2) if losses else 0.0
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)
    expectancy = round(float(np.mean(pnls)), 2)
    avg_rr = round(float(np.mean([float(t.get("r_multiple", 0.0)) for t in trades])), 2)

    # Max consecutive losses
    max_consec = 0
    cur_consec = 0
    for p in pnls:
        if p < 0:
            cur_consec += 1
            max_consec = max(max_consec, cur_consec)
        else:
            cur_consec = 0

    # Max drawdown from equity curve
    eq = np.array(equity_curve or [initial_capital], dtype=float)
    peaks = np.maximum.accumulate(eq)
    dds = peaks - eq
    max_dd_inr = round(float(np.max(dds)), 2) if len(dds) else 0.0
    peak_at_dd = float(peaks[int(np.argmax(dds))]) if len(dds) else initial_capital
    max_dd_pct = round((max_dd_inr / max(peak_at_dd, 1.0)) * 100.0, 2)

    # Trade-return Sharpe & Sortino (per-trade returns normalized)
    ret_series = np.array([p / max(initial_capital, 1.0) for p in pnls], dtype=float)
    std_all = float(np.std(ret_series, ddof=1)) if len(ret_series) > 1 else 0.0
    downside = ret_series[ret_series < 0]
    std_down = float(np.std(downside, ddof=1)) if len(downside) > 1 else 0.0
    sharpe = round(float(np.mean(ret_series) / std_all * math.sqrt(n)), 2) if std_all > 0 else 0.0
    sortino = round(float(np.mean(ret_series) / std_down * math.sqrt(n)), 2) if std_down > 0 else 0.0

    # Regime breakdown
    by_regime: Dict[str, Dict[str, Any]] = {}
    for t in trades:
        r = t.get("regime") or "UNKNOWN"
        rec = by_regime.setdefault(r, {"trades": 0, "wins": 0, "net_pnl": 0.0})
        rec["trades"] += 1
        rec["net_pnl"] = round(rec["net_pnl"] + float(t["net_pnl"]), 2)
        if float(t["net_pnl"]) > 0:
            rec["wins"] += 1
    for rec in by_regime.values():
        rec["win_rate"] = round((rec["wins"] / rec["trades"]) * 100.0, 1) if rec["trades"] else 0.0

    return {
        "total_return_pct": total_return_pct,
        "net_profit": net_profit,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "total_costs": total_costs,
        "win_rate": win_rate,
        "average_profit": avg_profit,
        "average_loss": avg_loss,
        "profit_factor": profit_factor,
        "max_drawdown_inr": max_dd_inr,
        "max_drawdown_pct": max_dd_pct,
        "sharpe_ratio": sharpe,
        "sortino_ratio": sortino,
        "expectancy": expectancy,
        "avg_risk_reward": avg_rr,
        "number_of_trades": n,
        "max_consecutive_losses": max_consec,
        "performance_by_regime": by_regime,
    }


def simulate_backtest_on_slice(
    df: pd.DataFrame,
    strategy_id: str = "AUTO_REGIME",
    initial_capital: float = 100000.0,
    risk_per_trade_pct: float = 1.0,
    slippage_bps: float = 5.0,
    spread_bps: float = 4.0,
    product: str = "MIS",
    warmup: int = 35,
    min_volume: int = 1000,
) -> Dict[str, Any]:
    """
    Bar-by-bar zero-lookahead simulation:
    - Evaluates signal strictly on df.iloc[:i+1]
    - Enters on bar i+1 Open + spread + slippage
    - Handles gaps beyond stop-loss honestly (fills at gap open)
    - Simulates partial profit booking and ATR trailing stop
    """
    if df is None or len(df) < warmup + 5:
        return {"trades": [], "equity_curve": [initial_capital], "metrics": compute_backtest_metrics([], initial_capital, [initial_capital])}

    capital = float(initial_capital)
    equity_curve = [capital]
    trades: List[Dict[str, Any]] = []
    active_trade: Optional[Dict[str, Any]] = None
    pending_signal: Optional[Dict[str, Any]] = None
    rejected_entries = 0

    for i in range(warmup, len(df)):
        bar = df.iloc[i]
        o_p = float(bar["Open"])
        h_p = float(bar["High"])
        l_p = float(bar["Low"])
        c_p = float(bar["Close"])
        vol = float(bar["Volume"])
        ts_str = df.index[i].isoformat()

        # 1. Execute pending signal at THIS bar's Open (strictly next bar after signal!)
        if pending_signal is not None and active_trade is None:
            if vol < min_volume:
                rejected_entries += 1
                pending_signal = None
            else:
                side = pending_signal["signal"]
                fill_entry = _apply_slippage_and_spread(o_p, side, slippage_bps, spread_bps)
                sig_entry = float(pending_signal["entry"])
                stop_dist = max(abs(sig_entry - float(pending_signal["stop_loss"])), fill_entry * 0.004)
                tgt_dist = max(abs(float(pending_signal["target"]) - sig_entry), stop_dist * 1.6)
                sl = round(fill_entry - stop_dist if side == "BUY" else fill_entry + stop_dist, 2)
                tgt = round(fill_entry + tgt_dist if side == "BUY" else fill_entry - tgt_dist, 2)

                allowed_risk = capital * (risk_per_trade_pct / 100.0)
                qty = int(min(allowed_risk // max(stop_dist, 0.01), (capital * 0.9) // max(fill_entry, 1.0)))
                if qty >= 1:
                    active_trade = {
                        "side": side,
                        "entry_price": fill_entry,
                        "quantity": qty,
                        "remaining_quantity": qty,
                        "initial_stop_loss": sl,
                        "stop_loss": sl,
                        "target": tgt,
                        "highest_price_since_entry": fill_entry,
                        "lowest_price_since_entry": fill_entry,
                        "stop_method": pending_signal.get("stop_method", "ATR_TRAILING"),
                        "atr_multiplier": 2.0,
                        "breakeven_done": False,
                        "partial_exit_done": False,
                        "realized_gross": 0.0,
                        "strategy": pending_signal.get("strategy_id", strategy_id),
                        "regime": pending_signal.get("regime", "UNKNOWN"),
                        "entry_time": ts_str,
                        "atr": float(pending_signal.get("atr", stop_dist)),
                    }
                else:
                    rejected_entries += 1
                pending_signal = None

        # 2. Manage open trade on this bar (gap checks -> SL/Target -> partial -> trail)
        if active_trade is not None:
            side = active_trade["side"]
            sl = active_trade["stop_loss"]
            tgt = active_trade["target"]
            rem_q = active_trade["remaining_quantity"]
            entry_p = active_trade["entry_price"]
            exit_side = "SELL" if side == "BUY" else "BUY"

            exit_fill = None
            exit_reason = None

            # Gap check at bar Open (honest gap-fill slippage)
            if (side == "BUY" and o_p <= sl) or (side == "SELL" and o_p >= sl):
                exit_fill = _apply_slippage_and_spread(o_p, exit_side, slippage_bps, spread_bps)
                exit_reason = "Gap Stop-Loss Fill"
            elif (side == "BUY" and o_p >= tgt) or (side == "SELL" and o_p <= tgt):
                exit_fill = _apply_slippage_and_spread(o_p, exit_side, slippage_bps, spread_bps)
                exit_reason = "Gap Target Fill"
            # Intra-bar SL check (conservative: check stop before target if both in same bar)
            elif (side == "BUY" and l_p <= sl) or (side == "SELL" and h_p >= sl):
                exit_fill = _apply_slippage_and_spread(sl, exit_side, slippage_bps, spread_bps)
                exit_reason = "Stop-Loss Hit"
            elif (side == "BUY" and h_p >= tgt) or (side == "SELL" and l_p <= tgt):
                exit_fill = _apply_slippage_and_spread(tgt, exit_side, slippage_bps, spread_bps)
                exit_reason = "Target Hit"

            if exit_fill is not None:
                gross_leg = (exit_fill - entry_p) * rem_q if side == "BUY" else (entry_p - exit_fill) * rem_q
                total_gross = active_trade["realized_gross"] + gross_leg
                costs = estimate_transaction_costs(entry_p, active_trade["quantity"], product=product, slippage_bps=0.0)["charges"]
                net_pnl = round(total_gross - costs, 2)
                capital = round(capital + net_pnl, 2)
                equity_curve.append(capital)

                init_risk = abs(entry_p - active_trade["initial_stop_loss"]) * active_trade["quantity"]
                r_mult = round(net_pnl / init_risk, 2) if init_risk > 0 else 0.0
                trades.append({
                    "side": side,
                    "strategy": active_trade["strategy"],
                    "regime": active_trade["regime"],
                    "quantity": active_trade["quantity"],
                    "entry_price": entry_p,
                    "exit_price": exit_fill,
                    "entry_time": active_trade["entry_time"],
                    "exit_time": ts_str,
                    "exit_reason": exit_reason,
                    "costs": round(costs, 2),
                    "net_pnl": net_pnl,
                    "r_multiple": r_mult,
                })
                active_trade = None
            else:
                # Partial exit check on close
                partial = check_partial_profit_eligible(active_trade, c_p)
                if partial:
                    bq = partial["book_qty"]
                    p_fill = _apply_slippage_and_spread(c_p, exit_side, slippage_bps, spread_bps)
                    gross_part = (p_fill - entry_p) * bq if side == "BUY" else (entry_p - p_fill) * bq
                    active_trade["realized_gross"] += gross_part
                    active_trade["remaining_quantity"] = partial["remaining_qty"]
                    active_trade["partial_exit_done"] = True

                # Update watermarks & trailing stop
                active_trade["highest_price_since_entry"] = max(active_trade["highest_price_since_entry"], h_p)
                active_trade["lowest_price_since_entry"] = min(active_trade["lowest_price_since_entry"], l_p)
                cand = compute_candidate_stop(active_trade, c_p, atr=active_trade["atr"])
                if cand["changed"]:
                    active_trade["stop_loss"] = cand["new_stop"]
                    if cand["breakeven_reached"]:
                        active_trade["breakeven_done"] = True

        # 3. Generate signal at bar i close (strictly past/current bars [:i+1]) for next bar i+1
        if active_trade is None and i < len(df) - 1:
            hist_slice = df.iloc[: i + 1]
            ind = compute_all_indicators(hist_slice)
            reg = classify_market_regime(hist_slice)
            if strategy_id == "AUTO_REGIME":
                ev = select_and_evaluate_strategies(hist_slice)
                sel = ev.get("selected")
                if sel and ev.get("action") in ("BUY", "SELL"):
                    pending_signal = {**sel, "regime": reg["primary_regime"], "atr": ind["atr"]}
            else:
                runner = STRATEGY_RUNNERS.get(strategy_id)
                if runner:
                    res = runner(hist_slice, ind=ind)
                    if res.get("signal") in ("BUY", "SELL"):
                        pending_signal = {**res, "regime": reg["primary_regime"], "atr": ind["atr"]}

    metrics = compute_backtest_metrics(trades, initial_capital, equity_curve)
    return {
        "trades": trades,
        "equity_curve": equity_curve,
        "rejected_entries": rejected_entries,
        "metrics": metrics,
    }


def run_walk_forward_backtest(
    df: pd.DataFrame,
    strategy_id: str = "AUTO_REGIME",
    initial_capital: float = 100000.0,
    risk_per_trade_pct: float = 1.0,
    slippage_bps: float = 5.0,
    spread_bps: float = 4.0,
    product: str = "MIS",
    folds: int = 3,
) -> Dict[str, Any]:
    """
    Chronological out-of-sample walk-forward evaluation across `folds` disjoint
    contiguous future segments (each fold gets prior warmup bars without future leakage).
    """
    warmup = 35
    if df is None or len(df) < warmup + 20:
        raise ValueError("Insufficient historical bars for walk-forward backtesting")

    usable = len(df) - warmup
    fold_size = max(15, usable // max(1, folds))
    all_oos_trades: List[Dict[str, Any]] = []
    fold_summaries: List[Dict[str, Any]] = []
    eq_curve = [initial_capital]
    running_cap = initial_capital

    for f in range(folds):
        oos_start = warmup + f * fold_size
        oos_end = len(df) if f == folds - 1 else min(len(df), oos_start + fold_size)
        if oos_end - oos_start < 10:
            break
        # Provide strictly past warmup slice immediately preceding OOS fold
        slice_start = max(0, oos_start - warmup)
        fold_df = df.iloc[slice_start:oos_end]
        sim = simulate_backtest_on_slice(
            fold_df,
            strategy_id=strategy_id,
            initial_capital=running_cap,
            risk_per_trade_pct=risk_per_trade_pct,
            slippage_bps=slippage_bps,
            spread_bps=spread_bps,
            product=product,
            warmup=oos_start - slice_start,
        )
        all_oos_trades.extend(sim["trades"])
        if len(sim["equity_curve"]) > 1:
            eq_curve.extend(sim["equity_curve"][1:])
            running_cap = sim["equity_curve"][-1]

        fold_summaries.append({
            "fold": f + 1,
            "start": df.index[oos_start].isoformat(),
            "end": df.index[oos_end - 1].isoformat(),
            "metrics": sim["metrics"],
        })

    agg_metrics = compute_backtest_metrics(all_oos_trades, initial_capital, eq_curve)
    eligible = (
        agg_metrics["number_of_trades"] >= 5
        and agg_metrics["profit_factor"] >= 1.1
        and agg_metrics["max_drawdown_pct"] <= 15.0
    )

    return {
        "strategy_id": strategy_id,
        "folds": fold_summaries,
        "metrics": agg_metrics,
        "eligible_for_paper_trading": eligible,
        "trades_sample": all_oos_trades[-50:],
        "evaluated_at": datetime.utcnow().isoformat(),
    }


@router.post("/backtest/run")
async def run_backtest_endpoint(req: BacktestRunRequest, current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    sym = req.symbol.upper().strip()
    df, meta = await fetch_candles(sym, timeframe=req.timeframe, lookback_days=req.lookback_days, user_id=user_id)
    if df is None or len(df) < 60:
        raise HTTPException(status_code=404, detail=f"Insufficient historical data for {sym} ({req.timeframe})")

    result = run_walk_forward_backtest(
        df=df,
        strategy_id=req.strategy_id,
        initial_capital=req.initial_capital,
        risk_per_trade_pct=req.risk_per_trade_pct,
        slippage_bps=req.slippage_bps,
        spread_bps=req.spread_bps,
        product=req.product,
        folds=req.walk_forward_folds,
    )

    try:
        db = get_db()
        await db.strategy_performance.insert_one({
            "user_id": user_id,
            "symbol": sym,
            "timeframe": req.timeframe,
            "strategy_id": req.strategy_id,
            "source": meta.get("source"),
            "metrics": result["metrics"],
            "eligible_for_paper_trading": result["eligible_for_paper_trading"],
            "created_at": datetime.utcnow(),
        })
    except Exception:
        pass

    return {"symbol": sym, "timeframe": req.timeframe, "source": meta.get("source"), **result}


@router.get("/backtest/results")
async def get_backtest_results(
    symbol: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    db = get_db()
    query: Dict[str, Any] = {"user_id": str(current_user["_id"])}
    if symbol:
        query["symbol"] = symbol.upper().strip()
    docs = await db.strategy_performance.find(query).sort("created_at", -1).to_list(100)
    for d in docs:
        d["id"] = str(d.pop("_id"))
        if isinstance(d.get("created_at"), datetime):
            d["created_at"] = d["created_at"].isoformat()
    return {"results": docs}
