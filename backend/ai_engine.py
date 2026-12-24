import yfinance as yf
import pandas as pd
import numpy as np
from datetime import datetime
from typing import Optional, Dict, Any
import logging
import asyncio
import json
from indicators import rsi as _calc_rsi_series

logger = logging.getLogger(__name__)

import requests

# This will hold our dynamic list of stocks
NSE_STOCKS = []

def load_nse_symbols():
    """Download official NSE equity list and extract symbols"""
    global NSE_STOCKS
    url = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    }
    try:
        logger.info("Downloading official NSE equity list...")
        response = requests.get(url, headers=headers, timeout=15)
        response.raise_for_status()
        
        # Save temporary file
        with open("equity.csv", "wb") as f:
            f.write(response.content)
            
        df = pd.read_csv("equity.csv")
        symbols = df['SYMBOL'].tolist()
        
        # Filter out clearly invalid symbols if needed (e.g. ones with special characters that Yahoo Finance rejects)
        # For now, let's keep all standard alphabetic symbols
        NSE_STOCKS = [s for s in symbols if isinstance(s, str) and s.isalnum()]
        logger.info(f"Successfully loaded {len(NSE_STOCKS)} NSE symbols dynamically.")
    except Exception as e:
        logger.error(f"Failed to load dynamic NSE list: {e}")
        # Fallback to popular stocks if download fails
        NSE_STOCKS = [
            "RELIANCE", "TCS", "HDFCBANK", "INFY", "HINDUNILVR",
            "ICICIBANK", "KOTAKBANK", "SBIN", "BHARTIARTL", "ITC",
            "AXISBANK", "LT", "ASIANPAINT", "MARUTI", "BAJFINANCE",
            "TITAN", "SUNPHARMA", "WIPRO", "ULTRACEMCO", "NESTLEIND",
            "POWERGRID", "NTPC", "ADANIENT", "ADANIPORTS", "TATAMOTORS",
            "HCLTECH", "ONGC", "COALINDIA", "JSWSTEEL", "TATASTEEL"
        ]

# Load on startup
load_nse_symbols()

def get_nse_symbol(symbol: str) -> str:
    """Convert NSE symbol to yfinance format"""
    symbol = symbol.upper().strip()
    if not symbol.endswith(".NS"):
        symbol = f"{symbol}.NS"
    return symbol

def calculate_rsi(prices: pd.Series, period: int = 14) -> float:
    """Calculate RSI safely via shared indicators module."""
    if len(prices) <= period:
        return 50.0
    series = _calc_rsi_series(prices, period=period)
    val = series.iloc[-1]
    return round(float(val), 2) if not pd.isna(val) else 50.0

def calculate_macd(prices: pd.Series) -> Dict[str, float]:
    """Calculate MACD"""
    if len(prices) < 26:
        return {"macd": 0.0, "signal": 0.0, "histogram": 0.0}
    
    ema12 = prices.ewm(span=12, adjust=False).mean()
    ema26 = prices.ewm(span=26, adjust=False).mean()
    macd_line = ema12 - ema26
    signal_line = macd_line.ewm(span=9, adjust=False).mean()
    histogram = macd_line - signal_line
    
    return {
        "macd": round(float(macd_line.iloc[-1]), 4),
        "signal": round(float(signal_line.iloc[-1]), 4),
        "histogram": round(float(histogram.iloc[-1]), 4)
    }

def calculate_bollinger_bands(prices: pd.Series, period: int = 20) -> Dict[str, float]:
    """Calculate Bollinger Bands"""
    if len(prices) < period:
        current = float(prices.iloc[-1]) if not prices.empty else 0
        return {"upper": current, "middle": current, "lower": current}
        
    sma = prices.rolling(window=period).mean()
    std = prices.rolling(window=period).std()
    upper = sma + (std * 2)
    lower = sma - (std * 2)
    
    return {
        "upper": round(float(upper.iloc[-1]), 2),
        "middle": round(float(sma.iloc[-1]), 2),
        "lower": round(float(lower.iloc[-1]), 2)
    }

def detect_volume_breakout(volume: pd.Series) -> bool:
    """Detect volume breakout"""
    if len(volume) < 20:
        return False
        
    avg_volume = volume.rolling(20).mean().iloc[-1]
    current_volume = volume.iloc[-1]
    return bool(current_volume > avg_volume * 1.5)

def generate_signal(data: Dict) -> Dict[str, Any]:
    """Generate BUY/SELL/HOLD signal with confidence"""
    rsi = data["rsi"]
    current_price = data["current_price"]
    ma50 = data["moving_average_50"]
    ma200 = data["moving_average_200"]
    macd_data = data["macd_data"]
    bb = data["bollinger_bands"]
    volume_breakout = data["volume_breakout"]
    
    score = 0
    reasons = []
    
    # RSI Analysis
    if rsi < 30:
        score += 30
        reasons.append("RSI oversold (bullish)")
    elif rsi < 45:
        score += 15
        reasons.append("RSI approaching oversold")
    elif rsi > 70:
        score -= 30
        reasons.append("RSI overbought (bearish)")
    elif rsi > 55:
        score -= 15
        reasons.append("RSI approaching overbought")
    
    # Price vs MA50
    if current_price > ma50:
        score += 20
        reasons.append("Price above MA50 (bullish)")
    else:
        score -= 20
        reasons.append("Price below MA50 (bearish)")
    
    # Price vs MA200 (Golden/Death Cross zone)
    if current_price > ma200:
        score += 15
        reasons.append("Price above MA200 (long-term bullish)")
    else:
        score -= 15
        reasons.append("Price below MA200 (long-term bearish)")
    
    # MACD
    if macd_data["macd"] > macd_data["signal"]:
        score += 15
        reasons.append("MACD bullish crossover")
    else:
        score -= 15
        reasons.append("MACD bearish crossover")
    
    # Bollinger Bands
    if current_price < bb["lower"]:
        score += 10
        reasons.append("Price at lower Bollinger Band (potential reversal)")
    elif current_price > bb["upper"]:
        score -= 10
        reasons.append("Price at upper Bollinger Band (overbought)")
    
    # Volume breakout
    if volume_breakout:
        score += 10
        reasons.append("Volume breakout detected")
    
    # Determine signal
    if rsi < 30 and current_price > ma50:
        signal = "BUY"
        confidence = min(90, 60 + abs(score) // 2)
    elif rsi > 70 and current_price < ma50:
        signal = "SELL"
        confidence = min(90, 60 + abs(score) // 2)
    elif score > 25:
        signal = "BUY"
        confidence = min(75, 40 + score // 2)
    elif score < -25:
        signal = "SELL"
        confidence = min(75, 40 + abs(score) // 2)
    else:
        signal = "HOLD"
        confidence = 50
    
    # Calculate stop loss and target
    atr = (bb["upper"] - bb["lower"]) / 4  # Approximate ATR from BB
    if signal == "BUY":
        stop_loss = round(current_price - (atr * 1.5), 2)
        target = round(current_price + (atr * 3), 2)
    elif signal == "SELL":
        stop_loss = round(current_price + (atr * 1.5), 2)
        target = round(current_price - (atr * 3), 2)
    else:
        stop_loss = round(current_price * 0.95, 2)
        target = round(current_price * 1.05, 2)
    
    return {
        "signal": signal,
        "confidence": int(confidence),
        "score": score,
        "stop_loss": stop_loss,
        "target": target,
        "reasons": reasons
    }

def _fetch_and_analyze_stock_sync(symbol: str) -> Optional[Dict]:
    """Fetch stock data and generate analysis (Synchronous)"""
    try:
        ns_symbol = get_nse_symbol(symbol)
        
        # Try direct Yahoo Finance API call first
        url = f"https://query2.finance.yahoo.com/v8/finance/chart/{ns_symbol}?interval=1d&range=1y"
        headers = { 
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.5',
            'Accept-Encoding': 'gzip, deflate',
            'Connection': 'keep-alive',
            'Upgrade-Insecure-Requests': '1',
        }
        
        try:
            res = requests.get(url, headers=headers, timeout=15)
            res.raise_for_status()
            
            # Check if response is empty or not JSON
            if not res.text.strip():
                raise ValueError("Empty response from Yahoo Finance")
                
            data = res.json()
        except (requests.RequestException, ValueError, json.JSONDecodeError) as e:
            logger.warning(f"Yahoo Finance API failed for {symbol}: {e}. Trying yfinance library...")
            
            # Fallback to yfinance library
            try:
                ticker = yf.Ticker(ns_symbol)
                hist = ticker.history(period="1y")
                
                if hist.empty:
                    logger.warning(f"No data available for {symbol}")
                    return None
                    
                # Convert yfinance data to expected format
                prices = hist["Close"]
                volume = hist["Volume"]
                current_price = round(float(prices.iloc[-1]), 2)
                
                # Calculate indicators
                rsi = calculate_rsi(prices)
                macd_data = calculate_macd(prices)
                ma50 = round(float(prices.rolling(min(50, len(prices))).mean().iloc[-1]), 2) if len(prices) > 0 else 0
                ma200 = round(float(prices.rolling(min(200, len(prices))).mean().iloc[-1]), 2) if len(prices) > 0 else 0
                bb = calculate_bollinger_bands(prices)
                volume_breakout = detect_volume_breakout(volume)
                
                # Price change
                prev_price = float(prices.iloc[-2]) if len(prices) > 1 else current_price
                price_change = round(current_price - prev_price, 2)
                price_change_pct = round((price_change / prev_price) * 100, 2)
                
                # Get basic info
                info = ticker.info
                name = info.get("shortName", symbol)
                
                indicators = {
                    "rsi": rsi,
                    "current_price": current_price,
                    "moving_average_50": ma50,
                    "moving_average_200": ma200,
                    "macd_data": macd_data,
                    "bollinger_bands": bb,
                    "volume_breakout": volume_breakout
                }
                
                signal_data = generate_signal(indicators)
                
                return {
                    "symbol": symbol.upper(),
                    "name": name,
                    "current_price": current_price,
                    "price_change": price_change,
                    "price_change_pct": price_change_pct,
                    "volume": int(volume.iloc[-1]),
                    "market_cap": info.get("marketCap", 0),
                    "pe_ratio": info.get("trailingPE", None),
                    "fifty_two_week_high": float(hist['High'].max()) if not hist.empty else None,
                    "fifty_two_week_low": float(hist['Low'].min()) if not hist.empty else None,
                    "rsi": rsi,
                    "macd": macd_data["macd"],
                    "macd_signal": macd_data["signal"],
                    "macd_histogram": macd_data["histogram"],
                    "moving_average_50": ma50,
                    "moving_average_200": ma200,
                    "bollinger_upper": bb["upper"],
                    "bollinger_middle": bb["middle"],
                    "bollinger_lower": bb["lower"],
                    "volume_breakout": volume_breakout,
                    "signal": signal_data["signal"],
                    "confidence": signal_data["confidence"],
                    "stop_loss": signal_data["stop_loss"],
                    "target": signal_data["target"],
                    "signal_reasons": signal_data["reasons"],
                    "last_updated": datetime.utcnow().isoformat()
                }
                
            except Exception as yf_error:
                logger.error(f"Both Yahoo Finance API and yfinance failed for {symbol}: {yf_error}")
                return None
        
        if not data.get('chart', {}).get('result'):
            return None
            
        result = data['chart']['result'][0]
        timestamps = result.get('timestamp', [])
        quote = result['indicators']['quote'][0]
        
        # Data availability is dynamic, gracefully accept whatever is returned over 2 points
        if len(timestamps) < 2:
            logger.warning(f"Insufficient data for {symbol} (needs at least 2 data points)")
            return None
            
        # Build pandas structures expected by the rest of the engine
        dates = [datetime.fromtimestamp(t) for t in timestamps]
        hist = pd.DataFrame({
            'Open': quote.get('open', []),
            'High': quote.get('high', []),
            'Low': quote.get('low', []),
            'Close': quote.get('close', []),
            'Volume': quote.get('volume', [])
        }, index=dates)
        
        # Clean data
        hist.dropna(inplace=True)
        if hist.empty:
            return None
        
        prices = hist["Close"]
        volume = hist["Volume"]
        current_price = round(float(prices.iloc[-1]), 2)
        
        # Calculate indicators
        rsi = calculate_rsi(prices)
        macd_data = calculate_macd(prices)
        ma50 = round(float(prices.rolling(min(50, len(prices))).mean().iloc[-1]), 2) if len(prices) > 0 else 0
        ma200 = round(float(prices.rolling(min(200, len(prices))).mean().iloc[-1]), 2) if len(prices) > 0 else 0
        bb = calculate_bollinger_bands(prices)
        volume_breakout = detect_volume_breakout(volume)
        
        # Price change
        prev_price = float(prices.iloc[-2]) if len(prices) > 1 else current_price
        price_change = round(current_price - prev_price, 2)
        price_change_pct = round((price_change / prev_price) * 100, 2)
        
        indicators = {
            "rsi": rsi,
            "current_price": current_price,
            "moving_average_50": ma50,
            "moving_average_200": ma200,
            "macd_data": macd_data,
            "bollinger_bands": bb,
            "volume_breakout": volume_breakout
        }
        
        signal_data = generate_signal(indicators)
        
        # Get stock info directly from the data block
        meta = result.get('meta', {})
        current_price = meta.get('regularMarketPrice', hist["Close"].iloc[-1])
        
        return {
            "symbol": symbol.upper(),
            "name": meta.get("shortName", symbol),
            "current_price": current_price,
            "price_change": price_change,
            "price_change_pct": price_change_pct,
            "volume": int(volume.iloc[-1]),
            "market_cap": 0, # Cannot reliably fetch market cap without another API call
            "pe_ratio": None,
            "fifty_two_week_high": float(hist['High'].max()) if not hist.empty else None,
            "fifty_two_week_low": float(hist['Low'].min()) if not hist.empty else None,
            "rsi": rsi,
            "macd": macd_data["macd"],
            "macd_signal": macd_data["signal"],
            "macd_histogram": macd_data["histogram"],
            "moving_average_50": ma50,
            "moving_average_200": ma200,
            "bollinger_upper": bb["upper"],
            "bollinger_middle": bb["middle"],
            "bollinger_lower": bb["lower"],
            "volume_breakout": volume_breakout,
            "signal": signal_data["signal"],
            "confidence": signal_data["confidence"],
            "stop_loss": signal_data["stop_loss"],
            "target": signal_data["target"],
            "signal_reasons": signal_data["reasons"],
            "last_updated": datetime.utcnow().isoformat()
        }
    except Exception as e:
        logger.error(f"Error analyzing {symbol}: {e}")
        return None

async def fetch_and_analyze_stock(symbol: str) -> Optional[Dict]:
    """Fetch stock data and generate analysis asynchronously without blocking event loop"""
    return await asyncio.to_thread(_fetch_and_analyze_stock_sync, symbol)

async def get_historical_data_async(symbol: str, period: str = "3mo") -> Optional[list]:
    """Fetch historical OHLCV data asynchronously without blocking event loop"""
    return await asyncio.to_thread(get_historical_data, symbol, period)

def get_historical_data(symbol: str, period: str = "3mo") -> Optional[list]:
    """Get historical OHLCV data for charts"""
    try:
        ns_symbol = get_nse_symbol(symbol)
        
        interval = "1d"
        if period == "1d":
            interval = "1m"
        elif period == "5d":
            interval = "5m"
            
        data = []
        
        try:
            ticker = yf.Ticker(ns_symbol)
            hist = ticker.history(period=period, interval=interval)
            
            if not hist.empty:
                for date, row in hist.iterrows():
                    # For intraday data, include time. Otherwise just date.
                    dt_str = date.strftime("%Y-%m-%d %H:%M:%S") if interval in ["1m", "5m", "15m"] else date.strftime("%Y-%m-%d")
                    data.append({
                        "date": dt_str,
                        "open": round(float(row["Open"]), 2),
                        "high": round(float(row["High"]), 2),
                        "low": round(float(row["Low"]), 2),
                        "close": round(float(row["Close"]), 2),
                        "volume": int(row["Volume"])
                    })
                return data
        except Exception as e:
            logger.warning(f"yfinance failed for {symbol} history: {e}. Trying direct API...")
            
        # Fallback to direct Yahoo Finance API
        url = f"https://query2.finance.yahoo.com/v8/finance/chart/{ns_symbol}?interval={interval}&range={period}"
        headers = { 
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        }
        res = requests.get(url, headers=headers, timeout=15)
        res.raise_for_status()
        
        json_data = res.json()
        if not json_data.get('chart', {}).get('result'):
            return None
            
        result = json_data['chart']['result'][0]
        timestamps = result.get('timestamp', [])
        quote = result.get('indicators', {}).get('quote', [{}])[0]
        
        if not timestamps or not quote:
            return None
            
        for i, t in enumerate(timestamps):
            # Skip invalid entries
            if quote.get('close', [])[i] is None:
                continue
                
            dt = datetime.fromtimestamp(t)
            dt_str = dt.strftime("%Y-%m-%d %H:%M:%S") if interval in ["1m", "5m", "15m"] else dt.strftime("%Y-%m-%d")
            
            data.append({
                "date": dt_str,
                "open": round(float(quote['open'][i] or quote['close'][i]), 2),
                "high": round(float(quote['high'][i] or quote['close'][i]), 2),
                "low": round(float(quote['low'][i] or quote['close'][i]), 2),
                "close": round(float(quote['close'][i]), 2),
                "volume": int(quote.get('volume', [])[i] or 0)
            })
            
        return data if data else None
    except Exception as e:
        logger.error(f"Error fetching history for {symbol}: {e}")
        return None
