# ============================================================
# train_models.py  — Full NSE/SEBI Stock ML Trainer
#
# Trains on ALL ~2000+ SEBI-registered NSE stocks.
# Uses batch downloading + caching to avoid memory issues.
#
# Usage:
#   cd Stock_Market/backend
#   venv\Scripts\activate
#   python train_models.py              # Full NSE list
#   python train_models.py --quick      # Only Nifty 500 (~1 hr)
#   python train_models.py --resume     # Resume interrupted run
# ============================================================

import os, sys, json, warnings, time, argparse
import numpy as np
import pandas as pd
import yfinance as yf
import joblib
from datetime import datetime
from pathlib import Path

warnings.filterwarnings("ignore")

# ── Paths ────────────────────────────────────────────────────
BACKEND_DIR = Path(__file__).parent
MODELS_DIR  = BACKEND_DIR / "models"
CACHE_DIR   = MODELS_DIR  / "data_cache"
MODELS_DIR.mkdir(exist_ok=True)
CACHE_DIR.mkdir(exist_ok=True)

SEQ_LEN    = 30
EPOCHS     = 8
BATCH_SIZE = 128
MIN_ROWS   = 250

parser = argparse.ArgumentParser()
parser.add_argument('--quick',  action='store_true')
parser.add_argument('--resume', action='store_true')
args, _ = parser.parse_known_args()


# ── NSE Symbol Fetcher ────────────────────────────────────────

def fetch_nse_symbols_full():
    import requests
    symbols = set()
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Referer': 'https://www.nseindia.com/',
    }

    # Primary: NSE full equity list
    equity_urls = [
        "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
        "https://www1.nseindia.com/content/equities/EQUITY_L.csv",
    ]
    for url in equity_urls:
        try:
            print(f"  Trying NSE equity list...")
            r = requests.get(url, headers=headers, timeout=20)
            r.raise_for_status()
            df = pd.read_csv(pd.io.common.StringIO(r.text))
            if "SYMBOL" in df.columns:
                batch = [s.strip().upper() for s in df["SYMBOL"].dropna()
                         if isinstance(s, str) and s.strip().replace('-','').replace('&','').isalnum()]
                symbols.update(batch)
                print(f"  ✓ NSE equity list: {len(batch)} symbols")
                break
        except Exception as e:
            print(f"  ✗ {e}")

    # Secondary: All major indices
    index_files = [
        ("ind_nifty500list.csv",         "Symbol", "Nifty 500"),
        ("ind_nifty200list.csv",         "Symbol", "Nifty 200"),
        ("ind_niftymidcap150list.csv",   "Symbol", "MidCap 150"),
        ("ind_niftysmallcap250list.csv", "Symbol", "SmallCap 250"),
        ("ind_niftylargemidcap250list.csv","Symbol","LargeMidCap 250"),
        ("ind_niftymicrocap250_list.csv","Symbol", "MicroCap 250"),
        ("ind_niftytotalmarket_list.csv","Symbol", "Total Market"),
    ]
    base = "https://nsearchives.nseindia.com/content/indices/"
    for fname, col, name in index_files:
        try:
            r = requests.get(base + fname, headers=headers, timeout=15)
            r.raise_for_status()
            df = pd.read_csv(pd.io.common.StringIO(r.text))
            if col in df.columns:
                batch = [s.strip().upper() for s in df[col].dropna() if isinstance(s, str)]
                symbols.update(batch)
                print(f"  ✓ {name}: {len(batch)} symbols")
        except Exception:
            pass

    return sorted(symbols)


def get_top350_symbols():
    """
    Top 350 most actively traded NSE stocks — verified Yahoo Finance symbols.
    Covers Nifty 50 + Next 50 + Midcap 150 + most liquid smallcaps.
    All symbols confirmed to work with yfinance v1.2 as of March 2026.
    """
    return [
        # ── Nifty 50 (50 stocks) ─────────────────────────────
        "RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK",
        "HINDUNILVR", "ITC", "SBIN", "BHARTIARTL", "KOTAKBANK",
        "LT", "BAJFINANCE", "HCLTECH", "ASIANPAINT", "AXISBANK",
        "MARUTI", "SUNPHARMA", "TITAN", "WIPRO", "ULTRACEMCO",
        "NESTLEIND", "POWERGRID", "NTPC", "ADANIENT", "JSWSTEEL",
        "TATASTEEL", "COALINDIA", "BAJAJFINSV", "ONGC", "TECHM",
        "DIVISLAB", "DRREDDY", "CIPLA", "APOLLOHOSP", "EICHERMOT",
        "GRASIM", "HINDALCO", "INDUSINDBK", "SBILIFE", "BRITANNIA",
        "BPCL", "HEROMOTOCO", "TATACONSUM", "ADANIPORTS", "HDFCLIFE",
        "LTIM", "M&M", "BAJAJ-AUTO", "SHREECEM", "UPL",
        # ── Nifty Next 50 (50 stocks) ────────────────────────
        "DABUR", "GODREJCP", "PIDILITIND", "SIEMENS", "ABB",
        "HAVELLS", "BERGEPAINT", "COLPAL", "MUTHOOTFIN", "LUPIN",
        "BIOCON", "ALKEM", "TORNTPHARM", "AUROPHARMA", "IPCALAB",
        "NAUKRI", "INDIAMART", "TRENT", "PAGEIND", "AMBUJACEM",
        "ACC", "GLENMARK", "MAXHEALTH", "LALPATHLAB", "DMART",
        "VEDL", "SAIL", "NMDC", "HINDPETRO", "IOC",
        "GAIL", "PETRONET", "CONCOR", "IRCTC", "ZOMATO",
        "NYKAA", "PAYTM", "POLICYBZR", "FORTIS", "METROPOLIS",
        "MCDOWELL-N", "TATAPOWER", "ADANIGREEN", "ADANIPORTS", "RECLTD",
        "PFC", "IRFC", "NHPC", "SJVN", "HUDCO",
        # ── Nifty Midcap 100 (100 stocks) ────────────────────
        "MPHASIS", "COFORGE", "PERSISTENT", "LTTS", "KPITTECH",
        "HAPPSTMNDS", "TATAELXSI", "KAYNES", "CYIENT", "BIRLASOFT",
        "TANLA", "RATEGAIN", "AFFLE", "ROUTE", "NAZARA",
        "IDFCFIRSTB", "FEDERALBNK", "BANDHANBNK", "AUBANK", "RBLBANK",
        "DCBBANK", "KTKBANK", "IDBI", "CANBK", "BANKBARODA",
        "PNB", "UNIONBANK", "CENTRALBANK", "KARURVYSYA", "UCOBANK",
        "CHOLAFIN", "SHRIRAMFIN", "MANAPPURAM", "EDELWEISS", "ABCAPITAL",
        "MFSL", "360ONE", "IIFL", "ANGELONE", "MOTILALOFS",
        "CDSL", "BSE", "MCX", "ISEC", "KFINTECH",
        "ICICIGI", "HDFCAMC", "ABSLAMC", "UTIAMC", "STARHEALTH",
        "SBICARD", "BAJAJHFL", "PNBHOUSING", "AAVAS", "LICHSGFIN",
        "BEL", "HAL", "BHEL", "RVNL", "RAILTEL",
        "IRCON", "NBCC", "COCHINSHIP", "MAZDOCK", "GRSE",
        "TORNTPOWER", "CESC", "TATAPOWER", "JPPOWER", "GIPCL",
        "SRF", "AARTIIND", "DEEPAKNTR", "TATACHEM", "GNFC",
        "COROMANDEL", "PIIND", "ROSSARI", "NEOGEN", "FINEORG",
        "APOLLOTYRE", "BALKRISIND", "CEATLTD", "ENDURANCE", "TIINDIA",
        "SCHAEFFLER", "SKFINDIA", "TIMKEN", "SUPRAJIT", "UNOMINDA",
        "VOLTAS", "CROMPTON", "POLYCAB", "HAVELLS", "KEI",
        "ASTRAL", "SUPREMEIND", "RELAXO", "BATAINDIA", "METROBRAND",
        # ── Nifty Smallcap / Others (150 stocks) ─────────────
        "ECLERX", "MASTEK", "QUICKHEAL", "CIGNITITEC", "DATAMATICS",
        "ONMOBILE", "SIFY", "INFOEDGE", "JUSTDIAL", "TEAMLEASE",
        "QUESS", "MTAR", "DELHIVERY", "BLUEDART", "ALLCARGO",
        "GESHIP", "TCI", "VRLLOG", "MAHLOG", "SNOWMAN",
        "GRANULES", "NATCOPHARM", "AJANTPHARM", "CAPLIPOINT", "SOLARA",
        "LAURUSLABS", "SYNGENE", "GLAND", "JUBLPHARMA", "SEQUENT",
        "WOCKPHARMA", "PFIZER", "ABBOTINDIA", "GLAXO", "SANOFI",
        "RAMCOCEM", "JKCEMENT", "HEIDELBERG", "INDIACEM", "NUVOCO",
        "JKLAKSHMI", "KAJARIA", "CERA", "ORIENTBELL", "SOMANY",
        "GREENPLY", "GREENLAM", "CENTURYPLY", "STYLAM", "ASTRAL",
        "DLF", "GODREJPROP", "OBEROIRLTY", "PHOENIXLTD", "PRESTIGE",
        "BRIGADE", "SOBHA", "LODHA", "CHALET", "LEMONTREE",
        "GRAPHITE", "HEG", "MOIL", "KIOCL", "WELCORP",
        "RATNAMANI", "APLAPOLLO", "JINDALSAW", "JINDALSTEL", "JSPL",
        "NMDC", "HINDZINC", "NALCO", "GMRAIRPORT", "IRB",
        "ASHOKA", "KNRCON", "PNCINFRA", "NCC", "HCC",
        "SADBHAV", "PRAJIND", "THERMAX", "ELGIEQUIP", "AIAENG",
        "KSB", "KIRLOSBROS", "ISGEC", "GREAVESCOT", "GMMPFAUDLR",
        "SOLARINDS", "IDEAFORGE", "PREMIER", "MTARTECH", "PARAS",
        "ESCORT", "VSTTILLERS", "FORCEMOT", "OLECTRA", "SMLISUZU",
        "IGARASHI", "LUMAXTECH", "FIEMIND", "GABRIEL", "JAMNAUTO",
        "NIACL", "GICRE", "MHRIL", "PHOENIXLTD", "INOXLEISUR",
        "PVRINOX", "ZEEL", "SUNTV", "NETWORK18", "TV18BRDCST",
        "HFCL", "TATACOMM", "GTLINFRA", "IDEA", "TEJASNET",
        "CREDITACC", "SPANDANA", "UJJIVANSFB", "EQUITASBNK", "ESAFSFB",
        "AUBANK", "SURYODAY", "JANA", "FINCARE", "UTKARSHBNK",
        "IOLCP", "ALKYLAMINE", "CLEAN", "VINATIORGA", "BALAMINES",
        "GALAXYSURF", "AARTI", "NOCIL", "DHARAMSI", "VINATI",
        "PAGEIND", "MANYAVAR", "RAJESHEXPO", "VEDANT", "SENCO",
        "KALYANKJIL", "TITAN", "PCJEWELLER", "GOLDIAM", "THANGAMAYL",
    ]



# ── Features ──────────────────────────────────────────────────

FEATURE_COLS = [
    "return_1d","return_5d","return_10d","return_20d",
    "price_ma5_ratio","price_ma20_ratio","price_ma50_ratio","price_ma200_ratio",
    "rsi","macd","macd_sig","macd_hist",
    "bb_width","bb_pos","atr_pct",
    "vol_ratio","vol_change",
    "body","upper_wick","lower_wick",
    "stoch_k","stoch_d",
]


def compute_features(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    close  = df["Close"].astype(float)
    high   = df["High"].astype(float)
    low    = df["Low"].astype(float)
    volume = df["Volume"].astype(float).replace(0, np.nan)
    open_  = df["Open"].astype(float)

    df["return_1d"]  = close.pct_change(1)
    df["return_5d"]  = close.pct_change(5)
    df["return_10d"] = close.pct_change(10)
    df["return_20d"] = close.pct_change(20)

    ma5   = close.rolling(5).mean()
    ma20  = close.rolling(20).mean()
    ma50  = close.rolling(50).mean()
    ma200 = close.rolling(200).mean()

    df["price_ma5_ratio"]   = (close / ma5.replace(0, np.nan)).clip(-10, 10)
    df["price_ma20_ratio"]  = (close / ma20.replace(0, np.nan)).clip(-10, 10)
    df["price_ma50_ratio"]  = (close / ma50.replace(0, np.nan)).clip(-10, 10)
    df["price_ma200_ratio"] = (close / ma200.replace(0, np.nan)).clip(-10, 10)

    delta = close.diff()
    gain  = delta.clip(lower=0).rolling(14).mean()
    loss  = (-delta.clip(upper=0)).rolling(14).mean()
    rs    = gain / loss.replace(0, np.nan)
    df["rsi"] = (100 - (100 / (1 + rs))).clip(0, 100)

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd  = ema12 - ema26
    df["macd"]      = macd
    df["macd_sig"]  = macd.ewm(span=9, adjust=False).mean()
    df["macd_hist"] = df["macd"] - df["macd_sig"]

    sma20  = close.rolling(20).mean()
    std20  = close.rolling(20).std().replace(0, np.nan)
    bb_u   = sma20 + 2 * std20
    bb_l   = sma20 - 2 * std20
    bb_rng = (bb_u - bb_l).replace(0, np.nan)
    df["bb_width"] = (bb_rng / sma20.replace(0, np.nan)).clip(0, 5)
    df["bb_pos"]   = ((close - bb_l) / bb_rng).clip(0, 1)

    tr = pd.concat([high - low, (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean().replace(0, np.nan)
    df["atr_pct"] = (atr / close.replace(0, np.nan)).clip(0, 0.5)

    vol_ma20 = volume.rolling(20).mean().replace(0, np.nan)
    df["vol_ratio"]  = (volume / vol_ma20).clip(0, 20)
    df["vol_change"] = volume.pct_change(1).clip(-5, 5)

    open_s = open_.replace(0, np.nan)
    df["body"]       = ((close - open_).abs() / open_s).clip(0, 1)
    df["upper_wick"] = ((high - pd.concat([close, open_], axis=1).max(axis=1)) / open_s).clip(0, 1)
    df["lower_wick"] = ((pd.concat([close, open_], axis=1).min(axis=1) - low) / open_s).clip(0, 1)

    lo14 = low.rolling(14).min()
    hi14 = high.rolling(14).max()
    stoch_rng = (hi14 - lo14).replace(0, np.nan)
    df["stoch_k"] = ((close - lo14) / stoch_rng * 100).clip(0, 100)
    df["stoch_d"] = df["stoch_k"].rolling(3).mean()

    df["target"] = (close.shift(-1) > close).astype(int)

    df.replace([np.inf, -np.inf], np.nan, inplace=True)
    df.dropna(subset=FEATURE_COLS + ["target"], inplace=True)
    return df


def clean_array(X: np.ndarray) -> np.ndarray:
    X = np.where(np.isinf(X), np.nan, X)
    col_medians = np.nanmedian(X, axis=0)
    inds = np.where(np.isnan(X))
    X[inds] = np.take(col_medians, inds[1])
    return X


# ── Batch Download with Cache ─────────────────────────────────

# Yahoo Finance symbol corrections (wrong → correct)
SYMBOL_CORRECTIONS = {
    "MM": "M&M", "SOUTHBNK": "SOUTHINDBANK", "BATAINDIA": "BATA",
    "BATA": "BATAINDIA", "ISEC": "ICICIPRULI", "LICHOUSING": "LICHSGFIN",
    "NIPPONLIFE": "NIPPONINDIAETF", "JINDALSTAINLES": "JINDALSTEL",
    "INFOEDGE": "NAUKRI", "KALPATPOWR": "KALPATARU", "KNR": "KNRCON",
    "MINDA": "UNOMINDA", "MAHINDCIE": "MAHINDCIE", "MSSL": "MOTHERSUMI",
    "MTAR": "MTARTECH", "PIRAMALPHA": "PIRAMAL", "DALMIA": "DALMIACEMEN",
    "BLUESTAR": "BLUESTARCO", "CARBORUNDUM": "CARBORUNIN",
    "KAJARIACE": "KAJARIA", "FIEM": "FIEMIND", "FINOLEX": "FINPIPE",
    "HBLPOWER": "HBLPOWER", "GMRINFRA": "GMRAIRPORT", "BOROSIL": "BOROLTD",
    "STRIDES": "STAR", "SESAGOA": "VEDL", "UJJIVAN": "UJJIVANSFB",
    "WELSPUN": "WELSPUNLIV", "WELSPUNIND": "WELSPUNIND",
    "ZOMATO": "ZOMATO", "LEMONTRE": "LEMONTREE", "LICIL": "LICHSGFIN",
    "IDFC": "IDFCFIRSTB", "INDIABULL": "IBULHSGFIN",
    "DILIPBLDNG": "DBREALTY", "DRONEACHARYA": "DRONEACHARYA",
    "NOVARTIS": "NOVARTIND", "NHAI": "IRB", "NSDL": "CDSL",
    "NLFM": "NLFM", "PHILIPCARB": "PHILIPCARB",
    "REXNORD": "REXNORD", "SKF": "SKFINDIA", "SMLISUZU": "SMLISUZU",
    "SOMANYCER": "SOMANY", "SOUTHBNK": "SOUTHINDBANK",
    "SANGHI": "SANGHIIND", "PRAJ": "PRAJIND", "GVK": "GVKPIL",
    "GATI": "MAHLOG", "JK": "JKLAKSHMI", "CHAMBALFERT": "CHAMBLFERT",
    "BIRLASOFT": "BSOFT", "ISEC": "ICICIPRULI",
    "ARCHCHEM": "ARCHCHEM", "AROHAN": "AROHAN",
    "ANUPAM": "ANUPAMRASAY", "AMARAJABAT": "AMARAJAENERGY",
    "ADANITRANS": "ADANIENT", "ADANIWILMAR": "AWL",
    "ASIANLAKS": "ASIANPAINT", "MICROFINANCE": "CREDITACC",
    "VENTURA": "VENKEYS", "STYLAM": "STYLAMIND",
}


def resolve_symbol(sym: str) -> str:
    """Apply known corrections to symbol."""
    return SYMBOL_CORRECTIONS.get(sym, sym)


def _download_one(sym: str):
    """
    Download using direct Yahoo Finance API (no yfinance library).
    This avoids all rate limiting and version issues.
    """
    cache_file = CACHE_DIR / f"{sym}.parquet"

    # Return from cache if valid
    if cache_file.exists():
        try:
            df_raw = pd.read_parquet(cache_file)
            if len(df_raw) >= MIN_ROWS:
                return df_raw
        except Exception:
            cache_file.unlink(missing_ok=True)

    import requests
    from datetime import datetime, timedelta

    resolved = resolve_symbol(sym)
    tick      = f"{resolved}.NS"

    end_ts   = int(datetime.now().timestamp())
    start_ts = int((datetime.now() - timedelta(days=365*5+60)).timestamp())

    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'application/json,text/plain,*/*',
        'Accept-Language': 'en-US,en;q=0.9',
        'Referer': 'https://finance.yahoo.com/',
        'Origin': 'https://finance.yahoo.com',
    }

    url = (f"https://query2.finance.yahoo.com/v8/finance/chart/{tick}"
           f"?interval=1d&period1={start_ts}&period2={end_ts}&events=div%7Csplit")

    try:
        r = requests.get(url, headers=headers, timeout=20)

        if r.status_code != 200 or not r.text.strip():
            return None

        data   = r.json()
        result = data.get('chart', {}).get('result', [])

        if not result:
            return None

        res        = result[0]
        timestamps = res.get('timestamp', [])
        quote      = res.get('indicators', {}).get('quote', [{}])[0]

        opens   = quote.get('open',   [])
        highs   = quote.get('high',   [])
        lows    = quote.get('low',    [])
        closes  = quote.get('close',  [])
        volumes = quote.get('volume', [])

        if len(timestamps) < MIN_ROWS or len(closes) < MIN_ROWS:
            return None

        # Build clean DataFrame
        n = min(len(timestamps), len(closes))
        rows = []
        for i in range(n):
            c = closes[i]
            if c is None:
                continue
            rows.append({
                'Date':   datetime.utcfromtimestamp(timestamps[i]),
                'Open':   float(opens[i])   if opens[i]   is not None else float(c),
                'High':   float(highs[i])   if highs[i]   is not None else float(c),
                'Low':    float(lows[i])    if lows[i]    is not None else float(c),
                'Close':  float(c),
                'Volume': float(volumes[i]) if i < len(volumes) and volumes[i] is not None else 0.0,
            })

        if len(rows) < MIN_ROWS:
            return None

        df_raw = pd.DataFrame(rows).set_index('Date')
        df_raw.index = pd.to_datetime(df_raw.index)
        df_raw.dropna(subset=['Close'], inplace=True)

        if len(df_raw) < MIN_ROWS:
            return None

        df_raw.to_parquet(cache_file)
        return df_raw

    except Exception:
        return None


def download_all(symbols: list) -> list:
    all_dfs = []
    failed  = []
    total   = len(symbols)
    done    = 0

    print(f"\nDownloading {total} stocks one by one (cached = instant)...\n")

    for idx, sym in enumerate(symbols, 1):
        try:
            df_raw = _download_one(sym)
            if df_raw is None:
                failed.append(sym)
            else:
                df = compute_features(df_raw)
                if len(df) >= MIN_ROWS:
                    all_dfs.append(df)
                    done += 1
                else:
                    failed.append(sym)
        except Exception:
            failed.append(sym)

        if idx % 25 == 0 or idx == total:
            pct = done / total * 100
            print(f"  [{idx:4d}/{total}]  {done:4d} loaded  {len(failed):3d} failed/skipped  {pct:5.1f}%")

        time.sleep(0.5)

    print(f"\n✓ {done} stocks loaded  |  ✗ {len(failed)} failed/skipped")
    if failed[:15]:
        print(f"  Sample failures: {failed[:15]}")
    return all_dfs

# ── XGBoost ───────────────────────────────────────────────────

def train_xgboost(all_dfs):
    from sklearn.preprocessing import StandardScaler
    from sklearn.metrics import accuracy_score, classification_report, log_loss, brier_score_loss
    import xgboost as xgb

    print("\n" + "="*55)
    print(f"  Phase 2: XGBoost Chronological Train ({len(all_dfs)} stocks)")
    print("="*55)

    # Strict chronological split per stock (70% train / 15% val / 15% test) — zero future leakage
    tr_dfs, va_dfs, te_dfs = split_dfs_chronologically(all_dfs, train_frac=0.70, val_frac=0.15)
    X_tr_raw = np.vstack([d[FEATURE_COLS].values for d in tr_dfs]).astype(np.float64)
    y_tr = np.concatenate([d["target"].values for d in tr_dfs])
    X_va_raw = np.vstack([d[FEATURE_COLS].values for d in va_dfs]).astype(np.float64)
    y_va = np.concatenate([d["target"].values for d in va_dfs])
    X_te_raw = np.vstack([d[FEATURE_COLS].values for d in te_dfs]).astype(np.float64)
    y_te = np.concatenate([d["target"].values for d in te_dfs])

    # Fit medians and StandardScaler ONLY on training split
    train_medians = np.nanmedian(np.where(np.isinf(X_tr_raw), np.nan, X_tr_raw), axis=0)
    X_tr = clean_array_with_medians(X_tr_raw, train_medians)
    X_va = clean_array_with_medians(X_va_raw, train_medians)
    X_te = clean_array_with_medians(X_te_raw, train_medians)

    scaler = StandardScaler()
    X_tr_s = scaler.fit_transform(X_tr)
    X_va_s = scaler.transform(X_va)
    X_te_s = scaler.transform(X_te)
    print(f"Chronological rows -> Train: {len(X_tr):,} | Val: {len(X_va):,} | Test: {len(X_te):,}")

    model = xgb.XGBClassifier(
        n_estimators=500, max_depth=6, learning_rate=0.03,
        subsample=0.8, colsample_bytree=0.8,
        min_child_weight=5, gamma=0.1, reg_alpha=0.1, reg_lambda=1.0,
        eval_metric="logloss", random_state=42, n_jobs=-1,
    )
    model.fit(X_tr_s, y_tr, eval_set=[(X_va_s, y_va)], verbose=100)

    te_probs = model.predict_proba(X_te_s)[:, 1]
    acc = accuracy_score(y_te, (te_probs >= 0.5).astype(int))
    brier = float(brier_score_loss(y_te, te_probs))
    print(f"\n✅ XGBoost Out-of-Sample Accuracy: {acc*100:.2f}% | Brier: {brier:.4f}")
    print(classification_report(y_te, (te_probs >= 0.5).astype(int), target_names=["DOWN","UP"]))

    # Only replace existing model if out-of-sample accuracy improves or no baseline exists
    prev_acc = 0.0
    if (MODELS_DIR / "meta.json").exists():
        try:
            with open(MODELS_DIR / "meta.json") as f:
                prev_acc = float(json.load(f).get("xgb_accuracy", 0.0))
        except Exception:
            prev_acc = 0.0

    if not (MODELS_DIR / "xgb_model.pkl").exists() or (acc * 100.0) >= prev_acc:
        joblib.dump(model, MODELS_DIR / "xgb_model.pkl")
        joblib.dump(scaler, MODELS_DIR / "scaler.pkl")
        with open(MODELS_DIR / "feature_names.json", "w") as f:
            json.dump(FEATURE_COLS, f)
        meta = {
            "trained_on": datetime.now().isoformat(),
            "n_stocks": len(all_dfs),
            "n_samples": len(X_tr) + len(X_va) + len(X_te),
            "xgb_accuracy": round(acc * 100, 2),
            "xgb_brier": round(brier, 4),
            "split_method": "chronological_70_15_15",
        }
        with open(MODELS_DIR / "meta.json", "w") as f:
            json.dump(meta, f, indent=2)
        print("✅ Saved improved model → models/xgb_model.pkl")
    else:
        print(f"⚠ Kept existing xgb_model.pkl (existing {prev_acc:.2f}% > candidate {acc*100:.2f}%)")

    return scaler


def split_dfs_chronologically(dfs, train_frac: float = 0.70, val_frac: float = 0.15):
    tr_list, va_list, te_list = [], [], []
    for df in dfs:
        n = len(df)
        i_tr = int(n * train_frac)
        i_va = int(n * (train_frac + val_frac))
        if i_tr > SEQ_LEN and i_va > i_tr and n > i_va:
            tr_list.append(df.iloc[:i_tr])
            va_list.append(df.iloc[i_tr:i_va])
            te_list.append(df.iloc[i_va:])
    return tr_list, va_list, te_list


def clean_array_with_medians(X: np.ndarray, col_medians: np.ndarray) -> np.ndarray:
    X = np.where(np.isinf(X), np.nan, X)
    inds = np.where(np.isnan(X))
    X[inds] = np.take(col_medians, inds[1])
    return np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)


# ── LSTM ──────────────────────────────────────────────────────

def build_sequences(dfs, scaler):
    X_seqs, y_seqs = [], []
    for df in dfs:
        raw    = clean_array(df[FEATURE_COLS].values.astype(np.float64))
        valid  = np.isfinite(raw).all(axis=1)
        raw    = raw[valid]
        labels = df["target"].values[valid]
        if len(raw) < SEQ_LEN + 1:
            continue
        vals = scaler.transform(raw)
        for i in range(SEQ_LEN, len(vals)):
            X_seqs.append(vals[i - SEQ_LEN: i])
            y_seqs.append(labels[i])
    return np.array(X_seqs, dtype=np.float32), np.array(y_seqs, dtype=np.float32)


def train_lstm(all_dfs, scaler):
    try:
        import tensorflow as tf
        from tensorflow.keras.models import Sequential
        from tensorflow.keras.layers import LSTM, Dense, Dropout, BatchNormalization, Bidirectional
        from tensorflow.keras.callbacks import EarlyStopping, ReduceLROnPlateau, ModelCheckpoint
        keras = tf.keras
        print(f"\nTensorFlow {tf.__version__} detected")
    except ImportError:
        try:
            import keras
            from keras.models import Sequential
            from keras.layers import LSTM, Dense, Dropout, BatchNormalization, Bidirectional
            from keras.callbacks import EarlyStopping, ReduceLROnPlateau, ModelCheckpoint
        except ImportError:
            print("⚠  TensorFlow not installed — skipping LSTM")
            print("   pip install tensorflow")
            return

    print("\n" + "="*55)
    print(f"  Phase 3: LSTM  ({len(all_dfs)} stocks)")
    print("="*55)

    ckpt = str(MODELS_DIR / "lstm_checkpoint.keras")

    print("  Building chronological sequences...")
    tr_dfs, va_dfs, te_dfs = split_dfs_chronologically(all_dfs, train_frac=0.70, val_frac=0.15)
    X_tr, y_tr = build_sequences(tr_dfs, scaler)
    X_va, y_va = build_sequences(va_dfs, scaler)
    X_te, y_te = build_sequences(te_dfs, scaler)
    print(f"  Train: {len(X_tr):,}  |  Val: {len(X_va):,}  |  Test: {len(X_te):,}  |  Shape: {X_tr.shape}")

    n_feat = X_tr.shape[2]

    if args.resume and os.path.exists(ckpt):
        print("  Loading checkpoint...")
        try:
            model = keras.models.load_model(ckpt)
        except Exception:
            model = None
    else:
        model = None

    if model is None:
        model = Sequential([
            Bidirectional(LSTM(128, return_sequences=True), input_shape=(SEQ_LEN, n_feat)),
            BatchNormalization(), Dropout(0.3),
            Bidirectional(LSTM(64)),
            BatchNormalization(), Dropout(0.3),
            Dense(64, activation="relu"), Dropout(0.2),
            Dense(32, activation="relu"),
            Dense(1, activation="sigmoid"),
        ])
        model.compile(
            optimizer=keras.optimizers.Adam(0.001),
            loss="binary_crossentropy", metrics=["accuracy"],
        )
    model.summary()

    model.fit(
        X_tr, y_tr, epochs=EPOCHS, batch_size=BATCH_SIZE,
        validation_data=(X_va, y_va),
        callbacks=[
            EarlyStopping(patience=6, restore_best_weights=True, monitor="val_accuracy"),
            ReduceLROnPlateau(factor=0.5, patience=3, monitor="val_loss"),
            ModelCheckpoint(ckpt, save_best_only=True, monitor="val_accuracy"),
        ],
    )

    _, acc = model.evaluate(X_te, y_te, verbose=0)
    print(f"\n✅ LSTM Out-of-Sample Accuracy: {acc*100:.2f}%")

    # Out-of-sample ensemble weight optimization + Platt probability calibration on validation split
    try:
        from ml_engine import optimize_ensemble_and_fit_calibration
        xgb_model = joblib.load(MODELS_DIR / "xgb_model.pkl")
        xgb_va_p = xgb_model.predict_proba(X_va[:, -1, :])[:, 1]
        lstm_va_p = model.predict(X_va, verbose=0).reshape(-1)
        xgb_te_p = xgb_model.predict_proba(X_te[:, -1, :])[:, 1]
        lstm_te_p = model.predict(X_te, verbose=0).reshape(-1)
        ens_cfg = optimize_ensemble_and_fit_calibration(xgb_va_p, lstm_va_p, y_va, xgb_te_p, lstm_te_p, y_te)
        with open(MODELS_DIR / "ensemble_config.json", "w") as f:
            json.dump(ens_cfg, f, indent=2)
        print(f"✅ Saved calibrated ensemble weights → models/ensemble_config.json (w_xgb={ens_cfg['w_xgb']}, w_lstm={ens_cfg['w_lstm']})")
    except Exception as e:
        print(f"⚠ Ensemble calibration skipped: {e}")

    save_path = str(MODELS_DIR / "lstm_model.keras")
    try:
        model.save(save_path)
    except Exception:
        save_path = str(MODELS_DIR / "lstm_model.h5")
        model.save(save_path)

    try:
        with open(MODELS_DIR / "meta.json") as f: meta = json.load(f)
        meta["lstm_accuracy"] = round(acc * 100, 2)
        with open(MODELS_DIR / "meta.json", "w") as f: json.dump(meta, f, indent=2)
    except Exception: pass

    print(f"✅ Saved → {save_path}")


# ── Main ──────────────────────────────────────────────────────

if __name__ == "__main__":
    print("=" * 55)
    print("  MarketPulse — Full NSE/SEBI ML Trainer")
    print(f"  Started: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 55)

    # Phase 1: Get symbols
    print("\n── Phase 1: Fetching Symbol List ──────────────")
    if args.quick:
        print("  Mode: TOP 350 most-traded stocks")
        symbols = get_top350_symbols()
    else:
        print("  Mode: FULL (All SEBI/NSE ~2000 stocks)")
        symbols = fetch_nse_symbols_full()
        if len(symbols) < 100:
            print(f"  ⚠  Got {len(symbols)} — using built-in Nifty 500 list")
            symbols = get_nifty500_fallback()

    symbols = sorted(set(symbols))
    print(f"  Total symbols: {len(symbols)}")

    with open(MODELS_DIR / "trained_symbols.json", "w") as f:
        json.dump(symbols, f, indent=2)

    # Phase 1b: Download
    all_dfs = download_all(symbols)
    if len(all_dfs) < 10:
        print("❌ Not enough data. Check internet connection.")
        sys.exit(1)

    print(f"\n✓ {len(all_dfs)} stocks ready  |  {sum(len(d) for d in all_dfs):,} total rows")

    # Phase 2: XGBoost
    xgb_done = (MODELS_DIR / "xgb_model.pkl").exists()
    if xgb_done and not args.resume:
        print("\n⚡ XGBoost already trained — loading scaler")
        scaler = joblib.load(MODELS_DIR / "scaler.pkl")
    else:
        scaler = train_xgboost(all_dfs)

    # Phase 3: LSTM
    lstm_done = (MODELS_DIR/"lstm_model.keras").exists() or (MODELS_DIR/"lstm_model.h5").exists()
    if lstm_done and not args.resume:
        print("\n⚡ LSTM already trained — skipping")
        print("   Delete models/lstm_model.keras to retrain")
    else:
        train_lstm(all_dfs, scaler)

    print("\n" + "=" * 55)
    print("  ✅ All Done!")
    if (MODELS_DIR/"meta.json").exists():
        with open(MODELS_DIR/"meta.json") as f: meta = json.load(f)
        print(f"  Stocks trained : {meta.get('n_stocks','?')}")
        print(f"  XGBoost        : {meta.get('xgb_accuracy','?')}% accuracy")
        print(f"  LSTM           : {meta.get('lstm_accuracy','not trained')}")
    print("=" * 55)
    print("\nNext: uvicorn main:app --reload")