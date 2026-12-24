import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List, Tuple

import pandas as pd
import pytz
import requests
from fastapi import APIRouter, Depends, HTTPException, Query
from pymongo import UpdateOne
from growwapi import GrowwAPI, GrowwFeed

from database import get_db
from auth import get_current_user
from broker import get_user_groww_client, get_user_groww_account

logger = logging.getLogger(__name__)
router = APIRouter()
IST = pytz.timezone("Asia/Kolkata")

TIMEFRAME_SECONDS: Dict[str, int] = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "1d": 86400,
}

GROWW_INTERVAL_MAP: Dict[str, str] = {
    "1m": GrowwAPI.CANDLE_INTERVAL_MIN_1,
    "3m": GrowwAPI.CANDLE_INTERVAL_MIN_3,
    "5m": GrowwAPI.CANDLE_INTERVAL_MIN_5,
    "15m": GrowwAPI.CANDLE_INTERVAL_MIN_15,
    "30m": GrowwAPI.CANDLE_INTERVAL_MIN_30,
    "1h": GrowwAPI.CANDLE_INTERVAL_HOUR_1,
    "1d": GrowwAPI.CANDLE_INTERVAL_DAY,
}

INDEX_UNIVERSE = [
    {"name": "NIFTY 50", "symbol": "^NSEI", "category": "Broad Market"},
    {"name": "BANKNIFTY", "symbol": "^NSEBANK", "category": "Sectoral"},
    {"name": "SENSEX", "symbol": "^BSESN", "category": "Broad Market"},
    {"name": "INDIA VIX", "symbol": "^INDIAVIX", "category": "Volatility"},
    {"name": "NIFTY IT", "symbol": "^CNXIT", "category": "Sectoral"},
    {"name": "NIFTY AUTO", "symbol": "^CNXAUTO", "category": "Sectoral"},
    {"name": "NIFTY PHARMA", "symbol": "^CNXPHARMA", "category": "Sectoral"},
    {"name": "NIFTY FMCG", "symbol": "^CNXFMCG", "category": "Sectoral"},
    {"name": "NIFTY METAL", "symbol": "^CNXMETAL", "category": "Sectoral"},
]

_yf_session = requests.Session()
_yf_session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
})


def is_nse_market_open(now_utc: Optional[datetime] = None) -> bool:
    now = now_utc or datetime.utcnow()
    if now.tzinfo is None:
        ist = now + timedelta(hours=5, minutes=30)
    else:
        ist = now.astimezone(IST)
    if ist.weekday() >= 5:
        return False
    mins = ist.hour * 60 + ist.minute
    return (9 * 60 + 15) <= mins <= (15 * 60 + 30)


# ── Data Quality & Anomaly Checks ────────────────────────────────────────────

def validate_candles_df(
    df: Optional[pd.DataFrame],
    timeframe: str = "5m",
    max_age_seconds: Optional[int] = None,
) -> Tuple[Optional[pd.DataFrame], Dict[str, Any]]:
    """
    Detects and cleans:
    - missing / empty frames
    - duplicate timestamps
    - out-of-order timestamps
    - NaN or non-positive OHLC prices, High < Low
    - stale latest candle (when max_age_seconds is provided)
    """
    report: Dict[str, Any] = {
        "valid": False,
        "stale": False,
        "duplicates_removed": 0,
        "out_of_order_fixed": False,
        "invalid_rows_dropped": 0,
        "missing_bars": 0,
        "rows": 0,
        "issues": [],
    }
    if df is None or df.empty:
        report["issues"].append("Empty candle series")
        return None, report

    clean = df.copy()
    req_cols = ["Open", "High", "Low", "Close", "Volume"]
    for col in req_cols:
        if col not in clean.columns:
            report["issues"].append(f"Missing column {col}")
            return None, report

    if not isinstance(clean.index, pd.DatetimeIndex):
        clean.index = pd.to_datetime(clean.index, errors="coerce")
        clean = clean[clean.index.notna()]

    if clean.index.tz is not None:
        clean.index = clean.index.tz_convert(None)

    # Check out-of-order before sorting
    if not clean.index.is_monotonic_increasing:
        report["out_of_order_fixed"] = True
        report["issues"].append("Out-of-order timestamps sorted chronologically")
        clean = clean.sort_index()

    # Check duplicates
    dup_count = int(clean.index.duplicated(keep="last").sum())
    if dup_count > 0:
        report["duplicates_removed"] = dup_count
        report["issues"].append(f"Removed {dup_count} duplicate timestamp(s)")
        clean = clean[~clean.index.duplicated(keep="last")]

    # Drop invalid OHLC rows
    before = len(clean)
    clean = clean.dropna(subset=["Open", "High", "Low", "Close"])
    clean = clean[
        (clean["Open"] > 0)
        & (clean["High"] > 0)
        & (clean["Low"] > 0)
        & (clean["Close"] > 0)
        & (clean["High"] >= clean["Low"])
    ]
    clean["Volume"] = clean["Volume"].fillna(0).clip(lower=0)
    dropped = before - len(clean)
    if dropped > 0:
        report["invalid_rows_dropped"] = dropped
        report["issues"].append(f"Dropped {dropped} invalid OHLC row(s)")

    if clean.empty:
        report["issues"].append("No valid candles remain after cleaning")
        return None, report

    # Estimate missing bars within the same trading session for intraday timeframes
    tf_sec = TIMEFRAME_SECONDS.get(timeframe, 300)
    if tf_sec < 86400 and len(clean) > 2:
        diffs = clean.index.to_series().diff().dt.total_seconds().dropna()
        # Ignore overnight/session gaps (> 3 hours)
        intraday_gaps = diffs[(diffs > tf_sec * 1.5) & (diffs < 3 * 3600)]
        missing_bars = int(sum(max(0, int(round(g / tf_sec)) - 1) for g in intraday_gaps))
        if missing_bars > 0:
            report["missing_bars"] = missing_bars
            report["issues"].append(f"Detected {missing_bars} missing intraday bar(s)")

    if max_age_seconds is not None:
        last_ts = clean.index[-1].to_pydatetime()
        age = (datetime.utcnow() - last_ts).total_seconds()
        if age > max_age_seconds:
            report["stale"] = True
            report["issues"].append(f"Latest candle is stale ({int(age)}s > {max_age_seconds}s)")

    report["rows"] = len(clean)
    report["valid"] = len(clean) > 0 and not report["stale"]
    return clean, report


def validate_quote(quote: Optional[Dict[str, Any]], max_age_seconds: int = 30) -> Tuple[bool, str]:
    if not quote or not quote.get("last_price") or float(quote["last_price"]) <= 0:
        return False, "Missing or invalid quote price"
    ts = quote.get("timestamp")
    if ts:
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).replace(tzinfo=None)
            age = (datetime.utcnow() - dt).total_seconds()
            if age > max_age_seconds:
                return False, f"Stale quote ({int(age)}s > {max_age_seconds}s)"
        except Exception:
            pass
    return True, "OK"


# ── Tick-to-Candle Aggregator & Streaming Feed Manager ───────────────────────

class TickCandleBuilder:
    """Aggregates streaming real-time ticks into OHLCV candles per timeframe."""

    def __init__(self, max_bars_per_series: int = 500):
        self.max_bars = max_bars_per_series
        self._bars: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}

    def on_tick(
        self,
        symbol: str,
        price: float,
        volume: float = 0.0,
        timestamp: Optional[datetime] = None,
        timeframe: str = "1m",
    ) -> Optional[Dict[str, Any]]:
        if price <= 0 or timeframe not in TIMEFRAME_SECONDS:
            return None
        sym = symbol.upper().strip()
        ts = (timestamp or datetime.utcnow()).replace(tzinfo=None)
        tf_sec = TIMEFRAME_SECONDS[timeframe]
        bucket_epoch = int(ts.timestamp() // tf_sec) * tf_sec
        bucket_dt = datetime.utcfromtimestamp(bucket_epoch)

        key = (sym, timeframe)
        series = self._bars.setdefault(key, [])

        if series and series[-1]["Date"] == bucket_dt:
            bar = series[-1]
            bar["High"] = max(bar["High"], float(price))
            bar["Low"] = min(bar["Low"], float(price))
            bar["Close"] = float(price)
            bar["Volume"] += max(0.0, float(volume))
        elif series and bucket_dt < series[-1]["Date"]:
            # Ignore out-of-order late tick from older bucket
            return None
        else:
            bar = {
                "Date": bucket_dt,
                "Open": float(price),
                "High": float(price),
                "Low": float(price),
                "Close": float(price),
                "Volume": max(0.0, float(volume)),
            }
            series.append(bar)
            if len(series) > self.max_bars:
                del series[: len(series) - self.max_bars]
        return bar

    def get_dataframe(self, symbol: str, timeframe: str = "1m") -> Optional[pd.DataFrame]:
        series = self._bars.get((symbol.upper().strip(), timeframe))
        if not series:
            return None
        df = pd.DataFrame(series).set_index("Date")
        df.index = pd.to_datetime(df.index)
        return df


class StreamingFeedManager:
    """Manages GrowwFeed live subscriptions with automatic reconnect."""

    def __init__(self):
        self.tick_builder = TickCandleBuilder()
        self.connected = False
        self.reconnect_attempts = 0
        self.last_tick_at: Optional[datetime] = None
        self.last_error: Optional[str] = None
        self.subscribed_symbols: List[str] = []
        self._feed: Optional[GrowwFeed] = None

    def ingest_feed_snapshot(self, ltp_map: Dict[str, Any], timeframes: Tuple[str, ...] = ("1m", "5m")):
        now = datetime.utcnow()
        for sym, val in (ltp_map or {}).items():
            price = float(val.get("ltp") or val.get("last_price") or 0) if isinstance(val, dict) else float(val or 0)
            vol = float(val.get("volume") or 0) if isinstance(val, dict) else 0.0
            if price > 0:
                self.last_tick_at = now
                for tf in timeframes:
                    self.tick_builder.on_tick(sym, price, volume=vol, timestamp=now, timeframe=tf)

    async def connect_and_subscribe(self, client: GrowwAPI, instruments: List[Dict[str, Any]], max_retries: int = 3) -> bool:
        for attempt in range(1, max_retries + 1):
            try:
                def _sub():
                    feed = GrowwFeed(client)
                    feed.subscribe_ltp(instruments)
                    return feed

                self._feed = await asyncio.to_thread(_sub)
                self.connected = True
                self.last_error = None
                self.subscribed_symbols = [i.get("trading_symbol", i.get("exchange_token", "")) for i in instruments]
                return True
            except Exception as exc:
                self.connected = False
                self.reconnect_attempts += 1
                self.last_error = str(exc)
                await asyncio.sleep(min(5.0, 0.5 * (2 ** (attempt - 1))))
        return False

    def status(self) -> Dict[str, Any]:
        return {
            "streaming_connected": self.connected,
            "reconnect_attempts": self.reconnect_attempts,
            "subscribed_symbols": self.subscribed_symbols,
            "last_tick_at": self.last_tick_at.isoformat() if self.last_tick_at else None,
            "last_error": self.last_error,
        }


feed_manager = StreamingFeedManager()


# ── Groww Live Quotes, Candles & Persistence ─────────────────────────────────

async def fetch_live_quote_with_depth(
    symbol: str,
    user_id: str,
    exchange: str = "NSE",
) -> Optional[Dict[str, Any]]:
    sym = symbol.upper().strip().replace(".NS", "")
    client = await get_user_groww_client(user_id)
    if not client:
        return None
    exch = GrowwAPI.EXCHANGE_BSE if exchange.upper() == "BSE" else GrowwAPI.EXCHANGE_NSE
    try:
        q = await asyncio.to_thread(
            client.get_quote,
            trading_symbol=sym,
            exchange=exch,
            segment=GrowwAPI.SEGMENT_CASH,
            timeout=8,
        )
        ltp = q.get("last_price") or q.get("ltp")
        if ltp is None:
            return None
        ohlc = q.get("ohlc") or {}
        depth = q.get("depth") or {}
        buys = depth.get("buy") or []
        sells = depth.get("sell") or []
        best_bid = float(buys[0].get("price") or 0) if buys else 0.0
        best_ask = float(sells[0].get("price") or 0) if sells else 0.0
        spread_pct = round(((best_ask - best_bid) / ((best_ask + best_bid) / 2)) * 100, 4) if (best_bid > 0 and best_ask >= best_bid) else None

        return {
            "symbol": sym,
            "exchange": exchange.upper(),
            "source": "groww_live",
            "last_price": round(float(ltp), 2),
            "prev_close": round(float(ohlc.get("close") or ltp), 2),
            "change": round(float(q.get("day_change") or 0), 2),
            "change_pct": round(float(q.get("day_change_perc") or 0), 2),
            "day_high": round(float(ohlc.get("high") or ltp), 2),
            "day_low": round(float(ohlc.get("low") or ltp), 2),
            "volume": int(q.get("volume") or 0),
            "turnover": float(q.get("value") or q.get("turnover") or 0.0),
            "best_bid": best_bid,
            "best_ask": best_ask,
            "bid_ask_spread_pct": spread_pct,
            "timestamp": datetime.utcnow().isoformat(),
            "raw": q,
        }
    except Exception:
        return None


def _parse_groww_candles(resp: Dict[str, Any]) -> Optional[pd.DataFrame]:
    candles = resp.get("candles") if isinstance(resp, dict) else None
    if not candles:
        return None
    rows = []
    for c in candles:
        if isinstance(c, (list, tuple)) and len(c) >= 6:
            ts_raw = c[0]
            dt = datetime.utcfromtimestamp(ts_raw) if isinstance(ts_raw, (int, float)) else pd.to_datetime(ts_raw).to_pydatetime()
            rows.append({
                "Date": dt,
                "Open": float(c[1]),
                "High": float(c[2]),
                "Low": float(c[3]),
                "Close": float(c[4]),
                "Volume": float(c[5]),
            })
        elif isinstance(c, dict):
            ts_raw = c.get("timestamp") or c.get("time") or c.get("date")
            dt = datetime.utcfromtimestamp(ts_raw) if isinstance(ts_raw, (int, float)) else pd.to_datetime(ts_raw).to_pydatetime()
            rows.append({
                "Date": dt,
                "Open": float(c["open"]),
                "High": float(c["high"]),
                "Low": float(c["low"]),
                "Close": float(c["close"]),
                "Volume": float(c.get("volume", 0)),
            })
    if not rows:
        return None
    df = pd.DataFrame(rows).set_index("Date")
    df.index = pd.to_datetime(df.index)
    return df


_CANDLE_CACHE: Dict[tuple, Tuple[float, pd.DataFrame]] = {}
_INDEX_CACHE: Dict[str, Any] = {"ts": 0.0, "data": []}


def _fetch_fallback_candles(symbol: str, timeframe: str, lookback_days: int) -> Optional[pd.DataFrame]:
    import time
    cache_key = (symbol.upper().strip(), timeframe, int(lookback_days))
    cached = _CANDLE_CACHE.get(cache_key)
    if cached and (time.monotonic() - cached[0]) < 25.0:
        return cached[1].copy()

    sym = symbol.upper().strip().replace(".NS", "")
    tick = sym if sym.startswith("^") else f"{sym}.NS"
    yf_interval = "1m" if timeframe == "3m" else timeframe
    rng_map = {"1m": "1d", "3m": "1d", "5m": "5d", "15m": "5d", "30m": "1mo", "1h": "3mo", "1d": f"{max(1, lookback_days // 365)}y" if lookback_days >= 365 else "1y"}
    rng = rng_map.get(timeframe, "5d")

    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{tick}?interval={yf_interval}&range={rng}"
    try:
        r = _yf_session.get(url, timeout=8)
        if r.status_code != 200:
            return None
        res = r.json().get("chart", {}).get("result", [])
        if not res:
            return None
        ts = res[0].get("timestamp", [])
        q = res[0]["indicators"]["quote"][0]
        rows = []
        for i, t in enumerate(ts):
            c = q.get("close", [])[i] if i < len(q.get("close", [])) else None
            if c is None:
                continue
            rows.append({
                "Date": datetime.utcfromtimestamp(t),
                "Open": float(q.get("open", [])[i] or c),
                "High": float(q.get("high", [])[i] or c),
                "Low": float(q.get("low", [])[i] or c),
                "Close": float(c),
                "Volume": float(q.get("volume", [])[i] or 0),
            })
        if not rows:
            return None
        df = pd.DataFrame(rows).set_index("Date")
        df.index = pd.to_datetime(df.index)
        if timeframe == "3m":
            df = df.resample("3min").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}).dropna()
        _CANDLE_CACHE[cache_key] = (time.monotonic(), df)
        return df.copy()
    except Exception:
        return None


async def persist_candles(symbol: str, timeframe: str, df: pd.DataFrame, source: str):
    if df is None or df.empty:
        return
    try:
        db = get_db()
        sym = symbol.upper().strip()
        ops = []
        for dt, row in df.tail(300).iterrows():
            ops.append(
                UpdateOne(
                    {"symbol": sym, "timeframe": timeframe, "timestamp": dt.to_pydatetime()},
                    {
                        "$set": {
                            "symbol": sym,
                            "timeframe": timeframe,
                            "timestamp": dt.to_pydatetime(),
                            "open": round(float(row["Open"]), 2),
                            "high": round(float(row["High"]), 2),
                            "low": round(float(row["Low"]), 2),
                            "close": round(float(row["Close"]), 2),
                            "volume": int(row["Volume"]),
                            "source": source,
                        }
                    },
                    upsert=True,
                )
            )
        if ops:
            await db.market_data.bulk_write(ops, ordered=False)
    except Exception:
        pass


async def fetch_candles(
    symbol: str,
    timeframe: str = "5m",
    lookback_days: int = 5,
    user_id: Optional[str] = None,
    exchange: str = "NSE",
    allow_fallback: bool = True,
    persist: bool = True,
) -> Tuple[Optional[pd.DataFrame], Dict[str, Any]]:
    """
    Retrieves OHLCV candles from:
    1. GrowwAPI.get_historical_candles (primary when connected)
    2. Live streaming TickCandleBuilder (merged if newer)
    3. Fallback historical source (only when allow_fallback=True)
    Returns (cleaned_df, metadata_with_quality_report).
    """
    if timeframe not in GROWW_INTERVAL_MAP:
        raise ValueError(f"Unsupported timeframe: {timeframe}")

    sym = symbol.upper().strip().replace(".NS", "")
    df = None
    source = None

    if user_id:
        client = await get_user_groww_client(user_id)
        if client:
            try:
                end_dt = datetime.utcnow() + timedelta(hours=5, minutes=30)
                start_dt = end_dt - timedelta(days=lookback_days)
                groww_sym = f"{exchange.upper()}-{sym}"
                resp = await asyncio.to_thread(
                    client.get_historical_candles,
                    exchange=GrowwAPI.EXCHANGE_BSE if exchange.upper() == "BSE" else GrowwAPI.EXCHANGE_NSE,
                    segment=GrowwAPI.SEGMENT_CASH,
                    groww_symbol=groww_sym,
                    start_time=start_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    end_time=end_dt.strftime("%Y-%m-%d %H:%M:%S"),
                    candle_interval=GROWW_INTERVAL_MAP[timeframe],
                    timeout=10,
                )
                df = _parse_groww_candles(resp)
                if df is not None and not df.empty:
                    source = "groww_historical"
            except Exception:
                df = None

    # Merge any newer streaming bars from TickCandleBuilder
    tick_df = feed_manager.tick_builder.get_dataframe(sym, timeframe)
    if tick_df is not None and not tick_df.empty:
        if df is None or df.empty:
            df = tick_df
            source = "groww_stream"
        else:
            df = pd.concat([df, tick_df])

    if (df is None or df.empty) and allow_fallback:
        df = await asyncio.to_thread(_fetch_fallback_candles, sym, timeframe, lookback_days)
        if df is not None and not df.empty:
            source = "fallback_historical"

    clean_df, quality = validate_candles_df(df, timeframe=timeframe)
    if clean_df is not None and persist and source:
        await persist_candles(sym, timeframe, clean_df, source=source)

    return clean_df, {"symbol": sym, "timeframe": timeframe, "source": source or "unavailable", "quality": quality}


def _fetch_single_index(item: Dict[str, str]) -> Optional[Dict[str, Any]]:
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{item['symbol']}?interval=1d&range=5d"
    try:
        r = _yf_session.get(url, timeout=8)
        res = r.json().get("chart", {}).get("result", [])
        if not res:
            return None
        meta = res[0].get("meta", {})
        price = float(meta.get("regularMarketPrice") or 0)
        prev = float(meta.get("chartPreviousClose") or meta.get("previousClose") or price)
        chg = round(price - prev, 2)
        pct = round((chg / prev) * 100, 2) if prev else 0.0
        return {
            "name": item["name"],
            "symbol": item["symbol"],
            "category": item["category"],
            "last": round(price, 2),
            "change": chg,
            "change_pct": pct,
            "is_up": chg >= 0,
        }
    except Exception:
        return None


async def fetch_market_indices() -> List[Dict[str, Any]]:
    import time
    now_m = time.monotonic()
    if _INDEX_CACHE["data"] and (now_m - _INDEX_CACHE["ts"]) < 25.0:
        return _INDEX_CACHE["data"]
    results = await asyncio.gather(*[asyncio.to_thread(_fetch_single_index, item) for item in INDEX_UNIVERSE])
    cleaned = [r for r in results if r]
    if cleaned:
        _INDEX_CACHE["ts"] = now_m
        _INDEX_CACHE["data"] = cleaned
    return cleaned


# ── API Endpoints ────────────────────────────────────────────────────────────

@router.get("/market-data/status")
async def market_data_status(current_user: dict = Depends(get_current_user)):
    user_id = str(current_user["_id"])
    acct = await get_user_groww_account(user_id)
    return {
        "market_open": is_nse_market_open(),
        "supported_timeframes": list(GROWW_INTERVAL_MAP.keys()),
        "broker_feed_ready": bool(acct and acct.get("connected") and not acct.get("token_expired")),
        "streaming": feed_manager.status(),
        "timestamp": datetime.utcnow().isoformat(),
    }


@router.get("/market-data/candles/{symbol}")
async def get_candles_endpoint(
    symbol: str,
    timeframe: str = Query("5m", pattern="^(1m|3m|5m|15m|30m|1h|1d)$"),
    lookback_days: int = Query(5, ge=1, le=1095),
    current_user: dict = Depends(get_current_user),
):
    user_id = str(current_user["_id"])
    df, meta = await fetch_candles(symbol, timeframe=timeframe, lookback_days=lookback_days, user_id=user_id)
    if df is None or df.empty:
        raise HTTPException(status_code=404, detail=f"No candle data available for {symbol.upper()} ({timeframe})")
    records = [
        {
            "timestamp": dt.isoformat(),
            "open": round(float(r["Open"]), 2),
            "high": round(float(r["High"]), 2),
            "low": round(float(r["Low"]), 2),
            "close": round(float(r["Close"]), 2),
            "volume": int(r["Volume"]),
        }
        for dt, r in df.tail(200).iterrows()
    ]
    return {**meta, "candles": records}


@router.get("/market-data/indices")
async def get_market_indices():
    indices = await fetch_market_indices()
    return {
        "indices": indices,
        "market_open": is_nse_market_open(),
        "timestamp": datetime.utcnow().isoformat(),
    }
