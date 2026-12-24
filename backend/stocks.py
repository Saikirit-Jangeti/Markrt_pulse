from fastapi import APIRouter, HTTPException, Depends, Query, File, UploadFile, BackgroundTasks
from database import get_db
from auth import get_current_user
from ai_engine import fetch_and_analyze_stock, get_historical_data, get_historical_data_async, NSE_STOCKS
from pymongo import UpdateOne
from vision_engine import analyze_chart_image
from datetime import datetime, timedelta

# helper copied from admin.scheduler for market hours

def _is_market_open(now_utc: datetime = None) -> bool:
    now = now_utc or datetime.utcnow()
    ist = now + timedelta(hours=5, minutes=30)
    weekday = ist.weekday()
    ist_minutes = ist.hour * 60 + ist.minute
    market_open = 9 * 60 + 15
    market_close = 15 * 60 + 30
    return weekday < 5 and market_open <= ist_minutes <= market_close
import asyncio
import pandas as pd
import yfinance as yf
from pydantic import BaseModel
from typing import List
from difflib import get_close_matches

router = APIRouter()

@router.get("/stocks")
async def get_all_stocks(
    limit: int = Query(50, le=500),
    skip: int = 0,
    signal: str = None
):
    """Get all tracked stocks with signals"""
    db = get_db()
    
    query = {}
    if signal:
        query["signal"] = signal.upper()
    
    stocks = await db.stocks.find(query).skip(skip).limit(limit).to_list(limit)
    
    result = []
    for stock in stocks:
        stock["id"] = str(stock.pop("_id", None))
        if isinstance(stock.get("last_updated"), datetime):
            stock["last_updated"] = stock["last_updated"].isoformat()
        result.append(stock)
    
    return {
        "stocks": result,
        "total": await db.stocks.count_documents(query),
        "skip": skip,
        "limit": limit
    }

@router.get("/stocks/overview")
async def market_overview():
    """Get market overview - top gainers, losers, signals"""
    db = get_db()
    
    all_stocks = await db.stocks.find({}).to_list(100)
    
    for s in all_stocks:
        s["id"] = str(s.pop("_id", None))
        if isinstance(s.get("last_updated"), datetime):
            s["last_updated"] = s["last_updated"].isoformat()
    
    buy_signals = [s for s in all_stocks if s.get("signal") == "BUY"]
    sell_signals = [s for s in all_stocks if s.get("signal") == "SELL"]
    
    gainers = sorted(all_stocks, key=lambda x: x.get("price_change_pct", 0), reverse=True)[:5]
    losers = sorted(all_stocks, key=lambda x: x.get("price_change_pct", 0))[:5]
    
    return {
        "total_stocks": len(all_stocks),
        "buy_signals": len(buy_signals),
        "sell_signals": len(sell_signals),
        "hold_signals": len(all_stocks) - len(buy_signals) - len(sell_signals),
        "top_gainers": gainers,
        "top_losers": losers,
        "recent_buy_signals": sorted(buy_signals, key=lambda x: x.get("confidence", 0), reverse=True)[:5],
        "last_updated": datetime.utcnow().isoformat()
    }

async def _update_history_background(symbol: str, db):
    try:
        history_data = await get_historical_data_async(symbol, "1y")
        if history_data:
            operations = [
                UpdateOne({"symbol": symbol, "timestamp": record["date"]}, {"$set": record}, upsert=True)
                for record in history_data
            ]
            if operations:
                await db.price_history.bulk_write(operations)
    except Exception as e:
        print(f"Error background updating history for {symbol}: {e}")

@router.get("/stock/{symbol}")
async def get_stock(symbol: str, background_tasks: BackgroundTasks):
    """Get stock details"""
    db = get_db()
    symbol = symbol.upper()
    
    stock = await db.stocks.find_one({"symbol": symbol})
    
    last_updated_val = stock.get("last_updated") if stock else None
    if isinstance(last_updated_val, str):
        try:
            last_updated_dt = datetime.fromisoformat(last_updated_val.replace("Z", "+00:00"))
            # remove timezone info to compare with utcnow()
            last_updated_dt = last_updated_dt.replace(tzinfo=None)
        except ValueError:
            last_updated_dt = datetime.min
    else:
        last_updated_dt = last_updated_val if last_updated_val else datetime.min
        
    # If not in DB or stale, fetch fresh data
    if not stock or (datetime.utcnow() - last_updated_dt) > timedelta(minutes=1):
        fresh_data = await fetch_and_analyze_stock(symbol)
        if not fresh_data:
            # Provide helpful suggestions
            suggestions = get_close_matches(symbol, NSE_STOCKS, n=5, cutoff=0.6)
            error_detail = f"Stock '{symbol}' not found"
            if suggestions:
                error_detail += f". Did you mean: {', '.join(suggestions)}?"
            raise HTTPException(
                status_code=404, 
                detail=error_detail
            )
        
        
        # Dispatch background db update
        background_tasks.add_task(_update_history_background, symbol, db)
                
        await db.stocks.update_one(
            {"symbol": symbol},
            {"$set": fresh_data},
            upsert=True
        )
        fresh_data["id"] = str(fresh_data.pop("_id", None)) if "_id" in fresh_data else None
        return fresh_data
    
    stock["id"] = str(stock.pop("_id"))
    return stock

@router.get("/signal/{symbol}")
async def get_signal(symbol: str, background_tasks: BackgroundTasks):
    """Get AI signal for a stock"""
    db = get_db()
    symbol = symbol.upper()
    
    stock = await db.stocks.find_one({"symbol": symbol})
    
    last_updated_val = stock.get("last_updated") if stock else None
    if isinstance(last_updated_val, str):
        try:
            last_updated_dt = datetime.fromisoformat(last_updated_val.replace("Z", "+00:00"))
            last_updated_dt = last_updated_dt.replace(tzinfo=None)
        except ValueError:
            last_updated_dt = datetime.min
    else:
        last_updated_dt = last_updated_val if last_updated_val else datetime.min
        
    if not stock or (datetime.utcnow() - last_updated_dt) > timedelta(minutes=1):
        fresh_data = await fetch_and_analyze_stock(symbol)
        if not fresh_data:
            raise HTTPException(status_code=404, detail=f"Stock {symbol} not found or insufficient data")
        
        # Also refresh history data in background
        background_tasks.add_task(_update_history_background, symbol, db)
        
        await db.stocks.update_one(
            {"symbol": symbol},
            {"$set": fresh_data},
            upsert=True
        )
        
        return {
            "stock": symbol,
            "signal": fresh_data["signal"],
            "confidence": fresh_data["confidence"],
            "stop_loss": fresh_data["stop_loss"],
            "target": fresh_data["target"],
            "current_price": fresh_data["current_price"],
            "rsi": fresh_data["rsi"],
            "reasons": fresh_data["signal_reasons"],
            "last_updated": fresh_data["last_updated"]
        }
    
    return {
        "stock": symbol,
        "signal": stock["signal"],
        "confidence": stock["confidence"],
        "stop_loss": stock["stop_loss"],
        "target": stock["target"],
        "current_price": stock["current_price"],
        "rsi": stock["rsi"],
        "reasons": stock.get("signal_reasons", []),
        "last_updated": stock.get("last_updated")
    }

@router.get("/history/{symbol}")
async def get_stock_history(symbol: str, period: str = Query("3mo", regex="^(1d|5d|1mo|3mo|6mo|1y|2y)$")):
    """Get historical price data for charts"""
    data = await get_historical_data_async(symbol, period)
    if not data:
        raise HTTPException(status_code=404, detail=f"No history found for {symbol}")
    return {"symbol": symbol.upper(), "period": period, "data": data}

@router.post("/refresh/{symbol}")
async def refresh_stock(symbol: str, background_tasks: BackgroundTasks, current_user: dict = Depends(get_current_user)):
    """Force refresh stock data"""
    db = get_db()
    symbol = symbol.upper()
    
    fresh_data = await fetch_and_analyze_stock(symbol)
    if not fresh_data:
        raise HTTPException(status_code=404, detail=f"Could not fetch data for {symbol}")
    
    # Also refresh history in background
    background_tasks.add_task(_update_history_background, symbol, db)
            
    await db.stocks.update_one(
        {"symbol": symbol},
        {"$set": fresh_data},
        upsert=True
    )
    
    return {"message": f"Stock {symbol} refreshed successfully", "data": fresh_data}

@router.get("/search/stocks")
async def search_stocks(q: str = Query(..., min_length=1)):
    """Search stocks by symbol or name"""
    db = get_db()
    
    query = {
        "$or": [
            {"symbol": {"$regex": q.upper(), "$options": "i"}},
            {"name": {"$regex": q, "$options": "i"}}
        ]
    }
    
    stocks = await db.stocks.find(query).limit(10).to_list(10)
    for s in stocks:
        s["id"] = str(s.pop("_id"))
    
    # Also check if it matches NSE list
    nse_matches = [s for s in NSE_STOCKS if q.upper() in s]
    
    return {
        "results": stocks,
        "suggestions": nse_matches[:5]
    }

class LivePriceRequest(BaseModel):
    symbols: List[str]

@router.post("/stocks/live")
async def get_live_prices(req: LivePriceRequest):
    """Get live prices for a batch of stocks efficiently"""
    if not req.symbols:
        return {"prices": {}}

    # if market is closed we should always return cached values so that the
    # frontend does not see arbitrary numbers from yfinance (which tends to
    # return stale / pre‑market data when outside trading hours).
    if not _is_market_open():
        return await _get_cached_prices(req.symbols[:50])

    # Max batch size to prevent abuse
    symbols = req.symbols[:50]

    # Format for yfinance
    yf_symbols = [s if s.endswith('.NS') else f"{s}.NS" for s in symbols]

    try:
        # Fast bulk download of today's prices
        data = await asyncio.to_thread(
            yf.download,
            tickers=yf_symbols,
            period="2d",  # Need 2 days to calculate % change
            interval="1m",
            progress=False,
        )

        if data.empty:
            # Fallback to database data
            return await _get_cached_prices(symbols)

        prices = {}
        for s, original_symbol in zip(yf_symbols, symbols):
            if isinstance(data.columns, pd.MultiIndex):
                # Multiple symbols
                if s in data["Close"]:
                    close_series = data["Close"][s].dropna()
                    if not close_series.empty:
                        curr = round(float(close_series.iloc[-1]), 2)

                        # Get previous day close for change calculation
                        prev = curr
                        if (
                            len(close_series) > 1
                            and close_series.index[-1].date()
                            != close_series.index[0].date()
                        ):
                            # Find the last price from the previous day
                            prev_day_data = close_series[
                                close_series.index.date
                                < close_series.index[-1].date()
                            ]
                            if not prev_day_data.empty:
                                prev = round(float(prev_day_data.iloc[-1]), 2)

                        change = curr - prev
                        change_pct = (change / prev) * 100 if prev > 0 else 0

                        prices[original_symbol] = {
                            "current_price": curr,
                            "price_change": round(change, 2),
                            "price_change_pct": round(change_pct, 2),
                        }
            else:
                # Single symbol returned
                close_series = data["Close"].dropna()
                if not close_series.empty:
                    curr = round(float(close_series.iloc[-1]), 2)
                    prev = curr
                    if (
                        len(close_series) > 1
                        and close_series.index[-1].date()
                        != close_series.index[0].date()
                    ):
                        prev_day_data = close_series[
                            close_series.index.date
                            < close_series.index[-1].date()
                        ]
                        if not prev_day_data.empty:
                            prev = round(float(prev_day_data.iloc[-1]), 2)

                    change = curr - prev
                    change_pct = (change / prev) * 100 if prev > 0 else 0

                    prices[original_symbol] = {
                        "current_price": curr,
                        "price_change": round(change, 2),
                        "price_change_pct": round(change_pct, 2),
                    }

        return {"prices": prices}
    except Exception as e:
        print(f"Error fetching live prices: {e}")
        # Fallback to database data
        return await _get_cached_prices(symbols)

async def _get_cached_prices(symbols: List[str]):
    """Fallback function to get prices from database cache"""
    db = get_db()
    prices = {}
    
    for symbol in symbols:
        try:
            stock = await db.stocks.find_one({"symbol": symbol.upper()})
            if stock:
                prices[symbol] = {
                    "current_price": stock.get("current_price", 0),
                    "price_change": stock.get("price_change", 0),
                    "price_change_pct": stock.get("price_change_pct", 0)
                }
        except Exception as e:
            print(f"Error getting cached price for {symbol}: {e}")
            
    return {"prices": prices}