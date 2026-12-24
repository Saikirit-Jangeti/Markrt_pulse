from fastapi import APIRouter, HTTPException, Depends
from database import get_db
from auth import get_admin_user, get_current_user
from ai_engine import fetch_and_analyze_stock, NSE_STOCKS
from bson import ObjectId
from datetime import datetime, timedelta
import asyncio
import logging
import yfinance as yf
import pandas as pd

router = APIRouter()
logger = logging.getLogger(__name__)

system_logs = []


def add_log(level: str, message: str):
    system_logs.append({
        "level": level,
        "message": message,
        "timestamp": datetime.utcnow().isoformat()
    })
    if len(system_logs) > 1000:
        system_logs.pop(0)
    if level == "ERROR":
        logger.error(message)
    else:
        logger.info(message)


from market_data import is_nse_market_open as _is_market_open


# ─── Core stock update function ──────────────────────────────────────────────

# Top 50 most liquid NSE stocks — always kept fresh
CORE_STOCKS = [
    "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK",
    "HINDUNILVR", "SBIN", "BHARTIARTL", "KOTAKBANK", "ITC",
    "LT", "AXISBANK", "ASIANPAINT", "MARUTI", "BAJFINANCE",
    "TITAN", "SUNPHARMA", "WIPRO", "ULTRACEMCO", "NESTLEIND",
    "POWERGRID", "NTPC", "ADANIENT", "ADANIPORTS", "TATAMOTORS",
    "HCLTECH", "ONGC", "COALINDIA", "JSWSTEEL", "TATASTEEL",
    "BAJAJFINSV", "DIVISLAB", "DRREDDY", "EICHERMOT", "GRASIM",
    "HEROMOTOCO", "HINDALCO", "INDUSINDBK", "M&M", "BRITANNIA",
    "CIPLA", "TECHM", "TATACONSUM", "APOLLOHOSP", "BPCL",
    "HDFCLIFE", "SBILIFE", "UPL", "VEDL", "PIDILITIND"
]


async def update_all_stocks():
    """
    Update stock data in MongoDB.
    During market hours  → fast bulk price update via yfinance.download
    Outside market hours → full technical analysis via fetch_and_analyze_stock
    so the database is always populated with real data.
    """
    db = get_db()

    # Get symbols already in DB + always include core stocks
    cursor = db.stocks.find({}, {"symbol": 1})
    db_stocks = await cursor.to_list(10000)
    db_symbols = [s["symbol"] for s in db_stocks if s.get("symbol")]

    # Merge: core stocks first, then any extras already in DB
    all_symbols = list(dict.fromkeys(CORE_STOCKS + db_symbols))

    add_log("INFO", f"Starting update for {len(all_symbols)} stocks (market open: {_is_market_open()})")

    if _is_market_open():
        await _fast_price_update(all_symbols, db)
    else:
        # Outside hours: do full analysis so DB is always populated
        await _full_analysis_update(all_symbols[:50], db)


async def _full_analysis_update(symbols, db):
    """Full RSI/MACD/signal analysis — used outside market hours to seed DB."""
    success = 0
    failed = 0
    BATCH = 5

    for i in range(0, len(symbols), BATCH):
        chunk = symbols[i:i + BATCH]
        tasks = [fetch_and_analyze_stock(s) for s in chunk]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for symbol, result in zip(chunk, results):
            if isinstance(result, Exception) or result is None:
                failed += 1
            else:
                try:
                    await db.stocks.update_one(
                        {"symbol": symbol},
                        {"$set": result},
                        upsert=True
                    )
                    success += 1
                except Exception as e:
                    add_log("ERROR", f"DB write failed for {symbol}: {e}")
                    failed += 1

        await asyncio.sleep(0.5)

    add_log("INFO", f"Full analysis done. Success: {success}, Failed: {failed}")


async def _fast_price_update(symbols, db):
    """Bulk price update during market hours using yfinance.download."""
    success = 0
    failed = 0
    CHUNK = 50

    for i in range(0, len(symbols), CHUNK):
        chunk = symbols[i:i + CHUNK]
        yf_syms = [s if s.endswith(".NS") else f"{s}.NS" for s in chunk]

        try:
            data = await asyncio.to_thread(
                yf.download,
                tickers=yf_syms,
                period="2d",
                interval="1m",
                progress=False,
            )

            if data.empty:
                failed += len(chunk)
                continue

            for sym, orig in zip(yf_syms, chunk):
                try:
                    update_data = _extract_price(data, sym)
                    if update_data:
                        update_data["last_updated"] = datetime.utcnow().isoformat()
                        await db.stocks.update_one(
                            {"symbol": orig},
                            {"$set": update_data},
                            upsert=True
                        )
                        success += 1
                    else:
                        failed += 1
                except Exception as e:
                    failed += 1
                    logger.error(f"Price update failed {orig}: {e}")

        except Exception as e:
            failed += len(chunk)
            add_log("ERROR", f"Bulk download failed: {e}")

        await asyncio.sleep(1)

    add_log("INFO", f"Fast price update done. Success: {success}, Failed: {failed}")


def _extract_price(data, yf_symbol: str):
    """Extract current price and change from yfinance bulk download."""
    try:
        if isinstance(data.columns, pd.MultiIndex):
            if yf_symbol not in data["Close"].columns:
                return None
            series = data["Close"][yf_symbol].dropna()
        else:
            series = data["Close"].dropna()

        if series.empty:
            return None

        curr = round(float(series.iloc[-1]), 2)
        prev = curr

        if len(series) > 1 and series.index[-1].date() != series.index[0].date():
            prev_day = series[series.index.date < series.index[-1].date()]
            if not prev_day.empty:
                prev = round(float(prev_day.iloc[-1]), 2)

        change = round(curr - prev, 2)
        change_pct = round((change / prev) * 100, 2) if prev > 0 else 0

        return {
            "current_price": curr,
            "price_change": change,
            "price_change_pct": change_pct,
        }
    except Exception:
        return None


# ─── Admin routes ─────────────────────────────────────────────────────────────

@router.get("/admin/stats")
async def get_stats(admin=Depends(get_admin_user)):
    db = get_db()
    return {
        "total_users": await db.users.count_documents({}),
        "total_stocks": await db.stocks.count_documents({}),
        "total_portfolio": await db.portfolio.count_documents({}),
        "buy_signals": await db.stocks.count_documents({"signal": "BUY"}),
        "sell_signals": await db.stocks.count_documents({"signal": "SELL"}),
        "hold_signals": await db.stocks.count_documents({"signal": "HOLD"}),
        "market_open": _is_market_open(),
        "timestamp": datetime.utcnow().isoformat()
    }


@router.get("/admin/users")
async def get_all_users(admin=Depends(get_admin_user)):
    db = get_db()
    users = await db.users.find({}, {"hashed_password": 0}).to_list(1000)
    for u in users:
        u["id"] = str(u.pop("_id"))
        if isinstance(u.get("created_at"), datetime):
            u["created_at"] = u["created_at"].isoformat()
    return {"users": users, "total": len(users)}


@router.delete("/admin/users/{user_id}")
async def delete_user(user_id: str, admin=Depends(get_admin_user)):
    db = get_db()
    if user_id == str(admin["_id"]):
        raise HTTPException(400, "Cannot delete your own account")
    result = await db.users.delete_one({"_id": ObjectId(user_id)})
    if result.deleted_count == 0:
        raise HTTPException(404, "User not found")
    await db.portfolio.delete_many({"user_id": user_id})
    return {"message": "User deleted"}


@router.post("/admin/update-stocks")
async def trigger_update(admin=Depends(get_admin_user)):
    add_log("INFO", f"Manual update triggered by {admin['email']}")
    asyncio.create_task(update_all_stocks())
    return {"message": "Stock update started in background"}


@router.get("/admin/stocks/signals")
async def signal_summary(admin=Depends(get_admin_user)):
    db = get_db()
    stocks = await db.stocks.find({}).to_list(1000)
    result = []
    for s in stocks:
        lu = s.get("last_updated")
        if isinstance(lu, datetime):
            lu = lu.isoformat()
        result.append({
            "symbol": s.get("symbol"),
            "signal": s.get("signal"),
            "confidence": s.get("confidence"),
            "current_price": s.get("current_price"),
            "rsi": s.get("rsi"),
            "last_updated": lu
        })
    return {"signals": result, "total": len(result)}


@router.get("/admin/logs")
async def get_logs(limit: int = 100, admin=Depends(get_admin_user)):
    return {"logs": system_logs[-limit:], "total": len(system_logs)}



































































































































