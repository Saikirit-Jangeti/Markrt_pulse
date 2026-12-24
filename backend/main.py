import os
import time
import traceback
import asyncio
from collections import defaultdict, deque
from datetime import datetime
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from dotenv import load_dotenv
load_dotenv()

# ─────────────────────────────────────────────
# IMPORTS
# ─────────────────────────────────────────────
from database import connect_db, close_db
from auth import router as auth_router
from stocks import router as stocks_router
from portfolio import router as portfolio_router
from admin import router as admin_router
from scheduler import start_scheduler
from indices import router as indices_router
from intraday import router as intraday_router
from chart_ai import router as chart_ai_router
from ml_engine import router as ml_router
from broker import router as broker_router, reconcile_all_connected_brokers
from auto_trader import router as auto_trader_router, start_auto_trader_loop
from risk_manager import router as risk_router
from position_manager import router as position_router
from market_data import router as market_data_router
from patterns import router as patterns_router
from scanner import router as scanner_router
from regime import router as regime_router
from strategies import router as strategies_router
from backtester import router as backtester_router
from paper_trader import router as paper_router
from notifications import router as notifications_router


# ─────────────────────────────────────────────
# LIFESPAN (FIXED)
# ─────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    print("\nStarting MarketPulse API...\n")

    try:
        await connect_db()
        print("Database connected")

        # Reconcile any connected Groww broker accounts before resuming automation
        try:
            await reconcile_all_connected_brokers()
            print("Broker reconciliation complete")
        except Exception as rec_err:
            print("Broker reconciliation warning:", rec_err)

        # Run scheduler safely
        asyncio.create_task(start_scheduler())
        asyncio.create_task(start_auto_trader_loop())
        print("Scheduler & Auto-Trader loop started")

    except Exception as e:
        print("Database unavailable - continuing with public API routes:", e)

    yield

    print("\nShutting down...")

    await close_db()
    print("Database disconnected")


# ─────────────────────────────────────────────
# APP INIT
# ─────────────────────────────────────────────
app = FastAPI(
    title="MarketPulse API",
    description="AI-Powered Indian Stock Market Advisor",
    version="3.0.0",
    lifespan=lifespan
)


# ─────────────────────────────────────────────
# CORS & RATE LIMITING
# ─────────────────────────────────────────────
_allowed_origins_env = os.getenv(
    "ALLOWED_ORIGINS",
    "http://localhost:3000,http://127.0.0.1:3000,http://localhost:5173,http://127.0.0.1:5173",
)
ALLOWED_ORIGINS = [o.strip() for o in _allowed_origins_env.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

_rate_buckets: dict = defaultdict(deque)
RATE_LIMIT_PREFIXES = ("/login", "/register", "/broker/groww/connect", "/auto-trader/live/enable", "/auto-trader/manual-order")


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    path = request.url.path
    if request.method != "OPTIONS" and any(path.startswith(p) for p in RATE_LIMIT_PREFIXES):
        client_ip = request.client.host if request.client else "unknown"
        key = f"{client_ip}:{path}"
        now = time.time()
        q = _rate_buckets[key]
        while q and (now - q[0]) > 60.0:
            q.popleft()
        limit = int(os.getenv("RATE_LIMIT_PER_MINUTE", "30"))
        if len(q) >= limit:
            return JSONResponse(status_code=429, content={"detail": "Rate limit exceeded. Please retry in a minute."})
        q.append(now)
    return await call_next(request)


# ─────────────────────────────────────────────
# ROUTES
# ─────────────────────────────────────────────
app.include_router(auth_router,      tags=["Authentication"])
app.include_router(stocks_router,    tags=["Stocks"])
app.include_router(portfolio_router, tags=["Portfolio"])
app.include_router(admin_router,     tags=["Admin"])
app.include_router(indices_router,   tags=["Indices"])
app.include_router(intraday_router,  tags=["Intraday"])
app.include_router(chart_ai_router,  tags=["Chart AI"])
app.include_router(ml_router,        tags=["ML Predictions"])
app.include_router(broker_router,    tags=["Broker & Wallet"])
app.include_router(auto_trader_router, tags=["Auto Trader"])
app.include_router(risk_router,      tags=["Risk Management"])
app.include_router(position_router,  tags=["Position Management"])
app.include_router(market_data_router, tags=["Market Data"])
app.include_router(patterns_router,    tags=["Patterns"])
app.include_router(scanner_router,     tags=["Scanner"])
app.include_router(regime_router,      tags=["Market Regime"])
app.include_router(strategies_router,  tags=["Strategies"])
app.include_router(backtester_router,  tags=["Backtesting"])
app.include_router(paper_router,       tags=["Paper Trading"])
app.include_router(notifications_router, tags=["Alerts & Notifications"])


# ─────────────────────────────────────────────
# GLOBAL ERROR HANDLER (FIXED)
# ─────────────────────────────────────────────
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    with open("server_error.log", "a") as f:   # ← append instead of overwrite
        f.write(f"\n\n[{datetime.utcnow()}] ERROR:\n")
        traceback.print_exc(file=f)

    return JSONResponse(
        status_code=500,
        content={"detail": "Internal Server Error. Check server_error.log"}
    )


# ─────────────────────────────────────────────
# BASIC ROUTES
# ─────────────────────────────────────────────
@app.get("/")
async def root():
    return {
        "message": "MarketPulse API",
        "version": "3.0.0",
        "status": "running",
        "timestamp": datetime.utcnow().isoformat()
    }


@app.get("/health")
async def health():
    from database import get_db
    db_ok = False
    try:
        db = get_db()
        await db.client.admin.command("ping")
        db_ok = True
    except Exception:
        db_ok = False
    return {
        "status": "healthy" if db_ok else "degraded",
        "database": "connected" if db_ok else "disconnected",
        "timestamp": datetime.utcnow().isoformat(),
    }