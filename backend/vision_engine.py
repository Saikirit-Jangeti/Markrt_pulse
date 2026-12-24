import google.generativeai as genai
import os
import json
import logging
from typing import Dict, Any

logger = logging.getLogger(__name__)

def configure_gemini():
    """Configure the Gemini API with the secret key from the environment"""
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        logger.warning("GEMINI_API_KEY is missing from environment variables. Vision features will be disabled.")
        return False
    genai.configure(api_key=api_key)
    return True

async def analyze_chart_image(image_bytes: bytes, mime_type: str = "image/jpeg") -> Dict[str, Any]:
    """
    Pass the image bytes to Google Gemini Pro Vision to analyze the chart
    and return a structured JSON response containing Buy/Sell indicators.
    """
    if not configure_gemini():
        return {
            "error": "Backend is missing GEMINI_API_KEY", 
            "message": "AI Vision is disabled because the API key is not configured in backend/.env"
        }
        
    try:
        # We use the fast flash model which has excellent vision capabilities
        model = genai.GenerativeModel('gemini-2.0-flash')
        
        # Prepare the binary image blob for Gemini
        image_part = {
            "mime_type": mime_type,
            "data": image_bytes
        }
        
        prompt = """
        You are an expert stock market technical analyst. 
        I am giving you a screenshot of a trading chart. Please analyze the candlesticks, 
        trends (bullish/bearish), support/resistance levels, and any visible technical indicators.
        
        You must ONLY return a raw JSON object (without markdown codeblocks) matching exactly this structure:
        {
            "signal": "BUY", // or "SELL", or "HOLD"
            "confidence": 85, // integer 0-100 indicating how strong the setup is
            "key_observations": [
                "The price is breaking out above a major resistance level.",
                "There is a visible bullish engulfing candlestick pattern."
            ],
            "analysis": "A detailed 2-paragraph explanation of what the chart is doing and why this signal was given."
        }
        """
        
        response = await model.generate_content_async([prompt, image_part])
        
        # Clean the response just in case the LLM wrapped it in markdown json block
        text = response.text.replace("```json", "").replace("```", "").strip()
        data = json.loads(text)
        
        # Validate structure
        return {
            "signal": data.get("signal", "HOLD").upper(),
            "confidence": int(data.get("confidence", 50)),
            "key_observations": data.get("key_observations", []),
            "analysis": data.get("analysis", "No detailed analysis provided."),
            "success": True
        }
        
    except Exception as e:
        logger.error(f"Failed to analyze chart with Gemini: {e}")
        return {
            "error": "Vision API Error",
            "message": str(e),
            "success": False
        }
