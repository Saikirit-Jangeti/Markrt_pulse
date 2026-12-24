from datetime import datetime
from typing import Dict, Any, Optional
import asyncio
import requests
from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from database import get_db
from auth import get_current_user

router = APIRouter()

ALERT_TYPES = {
    "NEW_TRADE_CANDIDATE",
    "TRADE_APPROVED",
    "ORDER_SUBMITTED",
    "ORDER_FILLED",
    "ORDER_REJECTED",
    "STOP_LOSS_MODIFIED",
    "BREAK_EVEN_REACHED",
    "PARTIAL_PROFIT_BOOKED",
    "TARGET_REACHED",
    "POSITION_EXITED",
    "DAILY_LOSS_LIMIT_REACHED",
    "BROKER_DISCONNECTED",
    "MARKET_DATA_STALE",
    "PROTECTIVE_STOP_MISSING",
    "RECONCILIATION_FAILURE",
    "EMERGENCY_SHUTDOWN",
}


class AlertConfigUpdate(BaseModel):
    in_app_enabled: Optional[bool] = True
    webhook_url: Optional[str] = None
    min_severity: Optional[str] = "INFO"


async def emit_alert(
    user_id: str,
    alert_type: str,
    title: str,
    message: str,
    severity: str = "INFO",
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    db = get_db()
    now = datetime.utcnow()
    doc = {
        "user_id": user_id,
        "alert_type": alert_type,
        "severity": severity,
        "title": title,
        "message": message,
        "details": details or {},
        "read": False,
        "created_at": now,
    }
    res = await db.alerts_history.insert_one(doc)
    doc["id"] = str(res.inserted_id)

    # Optional configurable webhook channel
    try:
        cfg = await db.alert_configs.find_one({"user_id": user_id})
        webhook = (cfg or {}).get("webhook_url")
        if webhook and webhook.startswith("http"):
            await asyncio.to_thread(
                requests.post,
                webhook,
                json={"alert_type": alert_type, "severity": severity, "title": title, "message": message},
                timeout=4,
            )
    except Exception:
        pass

    return {**{k: v for k, v in doc.items() if k != "_id"}, "created_at": now.isoformat()}


@router.get("/alerts/notifications")
async def get_notifications(limit: int = 50, current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    docs = await db.alerts_history.find({"user_id": user_id}).sort("created_at", -1).to_list(limit)
    out = []
    for d in docs:
        c = d.get("created_at")
        out.append({
            "id": str(d.get("_id")),
            "alert_type": d.get("alert_type"),
            "severity": d.get("severity", "INFO"),
            "title": d.get("title", ""),
            "message": d.get("message", ""),
            "details": d.get("details", {}),
            "read": bool(d.get("read", False)),
            "created_at": c.isoformat() if isinstance(c, datetime) else c,
        })
    unread = sum(1 for a in out if not a["read"])
    return {"alerts": out, "unread_count": unread}


@router.post("/alerts/read/{alert_id}")
async def mark_alert_read(alert_id: str, current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    try:
        oid = ObjectId(alert_id)
    except Exception:
        oid = alert_id
    res = await db.alerts_history.update_one(
        {"_id": oid, "user_id": user_id},
        {"$set": {"read": True}},
    )
    if res.matched_count == 0:
        raise HTTPException(404, "Alert not found")
    return {"read": True}


@router.put("/alerts/config")
async def update_alert_config(req: AlertConfigUpdate, current_user: dict = Depends(get_current_user)):
    db = get_db()
    user_id = str(current_user["_id"])
    updates = {k: v for k, v in req.dict().items() if v is not None}
    updates["user_id"] = user_id
    updates["updated_at"] = datetime.utcnow()
    await db.alert_configs.update_one({"user_id": user_id}, {"$set": updates}, upsert=True)
    return {"message": "Alert preferences saved", "config": updates}
