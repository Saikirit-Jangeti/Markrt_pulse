# chart_ai.py — Groq powered (Free, Fast)
# pip install groq

import os, json, re, base64
from fastapi import APIRouter, UploadFile, File, HTTPException, Depends
from datetime import datetime
from auth import get_current_user

router     = APIRouter()
GROQ_KEY   = os.getenv("GROQ_API_KEY", "")

ANALYSIS_PROMPT = """You are an expert technical analyst and professional stock market chart pattern recognition system.
Analyze the uploaded stock chart image and identify all visible technical patterns, indicators, and trading opportunities.

Perform the following analysis:
1. Chart Pattern Detection: Ascending Triangle, Descending Triangle, Symmetrical Triangle, Bull Flag, Bear Flag, Pennant, Rising Wedge, Falling Wedge, Double Top, Double Bottom, Triple Top, Triple Bottom, Head and Shoulders, Inverse Head and Shoulders, Cup and Handle, Rectangle Pattern, Channel Pattern, Broadening Formation
2. Candlestick Pattern Detection: Doji, Hammer, Inverted Hammer, Shooting Star, Hanging Man, Bullish Engulfing, Bearish Engulfing, Morning Star, Evening Star, Three White Soldiers, Three Black Crows, Harami, Marubozu, Spinning Top
3. Trend Analysis: Strong Uptrend / Weak Uptrend / Sideways / Weak Downtrend / Strong Downtrend, Trend Strength Score (0-100)
4. Support & Resistance Analysis: Major support levels (exact prices), resistance levels, breakout zones, breakdown zones
5. Volume Analysis: confirmation, divergence, unusual spikes, accumulation, distribution
6. Indicator Analysis: RSI, MACD, Moving Averages, Bollinger Bands, VWAP, ATR, ADX
7. Smart Money Analysis: Liquidity Zones, Order Blocks, Break of Structure (BOS), Change of Character (CHOCH), Fair Value Gaps (FVG), Demand Zones, Supply Zones
8. Pattern Confidence: For every pattern: confidence %, signal, entry, stopLoss, target1, target2, riskReward
9. Trading Recommendation: Strong Buy / Buy / Hold / Sell / Strong Sell
10. AI Summary: Market Sentiment Score (0-100), probability up/down, key risks, key opportunities

STRICT RULES:
- Only report patterns clearly visible in the chart
- Do not hallucinate patterns
- Be precise with price levels if visible
- Provide realistic risk/reward ratios

Return ONLY valid JSON (no markdown, no text outside JSON):
{
  "trend": "Strong Uptrend/Weak Uptrend/Sideways/Weak Downtrend/Strong Downtrend",
  "trendStrength": 0,
  "patterns": [
    {
      "name": "pattern name",
      "confidence": 0,
      "signal": "Bullish/Bearish/Neutral",
      "entry": "price or description",
      "stopLoss": "price or description",
      "target1": "price or description",
      "target2": "price or description",
      "riskReward": "1:2"
    }
  ],
  "candlestickPatterns": [
    {
      "name": "pattern name",
      "signal": "Bullish/Bearish/Neutral",
      "confidence": 0,
      "description": "brief description"
    }
  ],
  "supportLevels": [],
  "resistanceLevels": [],
  "breakoutZones": [],
  "breakdownZones": [],
  "volumeAnalysis": {
    "trend": "Increasing/Decreasing/Neutral",
    "confirmation": true,
    "divergence": false,
    "unusualSpikes": false,
    "signal": "Accumulation/Distribution/Neutral",
    "description": ""
  },
  "indicators": {
    "rsi": {"value": null, "signal": "Oversold/Neutral/Overbought", "description": ""},
    "macd": {"signal": "Bullish/Bearish/Neutral", "histogram": "Positive/Negative", "description": ""},
    "movingAverages": {"signal": "Above/Below", "description": ""},
    "bollingerBands": {"position": "Upper/Middle/Lower", "squeeze": false, "description": ""},
    "vwap": {"priceRelation": "Above/Below", "description": ""},
    "adx": {"value": null, "trend": "Strong/Weak", "description": ""}
  },
  "smartMoneyConcepts": {
    "orderBlocks": [],
    "fairValueGaps": [],
    "liquidityZones": [],
    "breakOfStructure": false,
    "changeOfCharacter": false,
    "demandZones": [],
    "supplyZones": []
  },
  "recommendation": "Strong Buy/Buy/Hold/Sell/Strong Sell",
  "marketSentiment": 0,
  "probabilityUp": 0,
  "probabilityDown": 0,
  "keyRisks": [],
  "keyOpportunities": [],
  "summary": "3-4 sentence professional summary"
}"""


def _parse(text: str) -> dict:
    text = re.sub(r"```(?:json)?", "", text).strip().strip("`")
    s = text.find("{"); e = text.rfind("}") + 1
    if s == -1:
        raise ValueError("No JSON found")
    return json.loads(text[s:e])


def _call_groq_vision(image_bytes: bytes, mime: str) -> str:
    """Use Groq's vision model (meta-llama/llama-4-scout-17b-16e-instruct supports vision)"""
    import requests
    b64 = base64.b64encode(image_bytes).decode("utf-8")
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {GROQ_KEY}",
        "Content-Type": "application/json"
    }
    payload = {
        "model": "meta-llama/llama-4-scout-17b-16e-instruct",
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{mime};base64,{b64}"
                        }
                    },
                    {
                        "type": "text",
                        "text": ANALYSIS_PROMPT
                    }
                ]
            }
        ],
        "max_tokens": 4000,
        "temperature": 0.1,
    }
    r = requests.post(url, headers=headers, json=payload, timeout=60)
    if r.status_code != 200:
        raise HTTPException(500, f"Groq API error: {r.status_code} — {r.text[:300]}")
    data = r.json()
    return data["choices"][0]["message"]["content"].strip()


@router.post("/analyze-chart")
async def analyze_chart(file: UploadFile = File(...), current_user: dict = Depends(get_current_user)):
    if not GROQ_KEY:
        raise HTTPException(500, "GROQ_API_KEY not set in backend/.env")
    if not file.content_type.startswith("image/"):
        raise HTTPException(400, "Images only (PNG/JPG/WebP)")

    data = await file.read()
    mime = file.content_type or "image/jpeg"

    try:
        raw = _call_groq_vision(data, mime)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Groq API error: {str(e)}")

    if not raw:
        raise HTTPException(500, "Groq returned empty response")

    try:
        result = _parse(raw)
    except Exception:
        return {
            "trend": "Unknown", "trendStrength": 0,
            "patterns": [], "recommendation": "Hold",
            "marketSentiment": 50, "summary": raw[:500],
            "analyzed_at": datetime.utcnow().isoformat()
        }

    result["analyzed_at"] = datetime.utcnow().isoformat()
    return result