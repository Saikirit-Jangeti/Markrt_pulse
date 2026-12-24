import traceback
import asyncio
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


# ─────────────────────────────────────────────
# LIFESPAN (FIXED)
# ─────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    print("\nStarting MarketPulse API...\n")

    try:
        await connect_db()
        print("Database connected")

        # Run scheduler safely
        asyncio.create_task(start_scheduler())
        print("Scheduler started")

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
# CORS
# ─────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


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
    return {
        "status": "healthy",
        "timestamp": datetime.utcnow().isoformat()
    }