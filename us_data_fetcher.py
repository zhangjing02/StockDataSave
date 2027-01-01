import io
import json
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
import yfinance as yf

# Force UTF-8 encoding for stdout on Windows to prevent UnicodeEncodeError
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")


def safe_print(*args, **kwargs):
    """Print with explicit flush to ensure logs appear in real-time."""
    kwargs["flush"] = True
    print(*args, **kwargs)


USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/115.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:109.0) Gecko/20100101 Firefox/115.0",
]

yf_session = requests.Session()
yf_session.headers.update({"User-Agent": random.choice(USER_AGENTS)})

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
WATCHLIST_PATH = os.path.join(SCRIPT_DIR, "watch_list.json")
DATA_DIR = os.path.join(SCRIPT_DIR, "data")
MARKET_INFO_PATH = os.path.join(DATA_DIR, "market_info.json")
os.makedirs(DATA_DIR, exist_ok=True)

# Raw intervals fetched directly; 1wk and 1mo are resampled locally from merged 1d.
TIMEFRAMES = [
    ("1m", "7d"),
    ("5m", "60d"),
    ("1d", "5y"),
]

# Rolling retention caps (days) for high-frequency CSVs so data-sync stays lean.
RETENTION_DAYS = {
    "1m": 60,
    "5m": 365,
}

INTRADAY_INTERVALS = {"1m", "5m"}
CANONICAL_COLS = ["Open", "High", "Low", "Close", "Volume"]

# Tiingo keys (comma separated)
env_keys = os.getenv("TIINGO_API_KEY", "")
TIINGO_API_KEYS = [k.strip() for k in env_keys.split(",") if k.strip()] if env_keys else []

# Alpaca keys (free Basic tier supports historical SIP bars older than 15 minutes)
ALPACA_API_KEY = os.getenv("ALPACA_API_KEY") or os.getenv("APCA_API_KEY_ID") or ""
ALPACA_SECRET_KEY = os.getenv("ALPACA_SECRET_KEY") or os.getenv("APCA_API_SECRET_KEY") or ""
ALPACA_DATA_FEED = os.getenv("ALPACA_DATA_FEED", "sip")


class TiingoClient:
    def __init__(self, api_keys):
        self.api_keys = [k for k in api_keys if k]
        self.current_key_idx = 0
        self.stats = {
            key: {
                "success": 0,
                "429": 0,
                "403": 0,
                "timeout": 0,
                "error": 0,
                "latencies": [],
            }
            for key in self.api_keys
        }

    def get_current_key(self):
        if not self.api_keys:
            return None
        return self.api_keys[self.current_key_idx]

    def switch_to_next_key(self):
        if len(self.api_keys) <= 1:
            return False
        old_key = self.get_current_key()
        self.current_key_idx = (self.current_key_idx + 1) % len(self.api_keys)
        new_key = self.get_current_key()
        safe_print(
            f"      [Tiingo] Rate limit hit for key ...{old_key[-8:]}. "
            f"Switching to key ...{new_key[-8:]}"
        )
        return True

    def request(self, url, params, max_retries=3):
        retries = 0
        rotated_in_round = 0
        wait_time = 60

        while retries < max_retries:
            key = self.get_current_key()
            if not key:
                return None

            params["token"] = key
            start_time = time.time()
            try:
                response = requests.get(url, params=params, timeout=15)
                elapsed = time.time() - start_time
                self.stats[key]["latencies"].append(elapsed)

                safe_print(
                    f"      [AUDIT] Key: ...{key[-8:]} | Status: {response.status_code} | "
                    f"Time: {elapsed:.2f}s"
                )

                if response.status_code == 200:
                    self.stats[key]["success"] += 1
                    return response.json()

                if response.status_code == 429:
                    self.stats[key]["429"] += 1
                    safe_print(f"      [Tiingo] 429 Too Many Requests for key ...{key[-8:]}")
                    if len(self.api_keys) > 1 and rotated_in_round + 1 < len(self.api_keys):
                        self.switch_to_next_key()
                        rotated_in_round += 1
                        continue
                    safe_print(f"      [Tiingo] All keys limited. Sleeping for {wait_time}s...")
                    time.sleep(wait_time)
                    wait_time *= 2
                    retries += 1
                    rotated_in_round = 0
                    if len(self.api_keys) > 1:
                        self.switch_to_next_key()
                    continue

                if response.status_code == 403 or (
                    response.status_code == 400 and "Invalid token" in response.text
                ):
                    self.stats[key]["403"] += 1
                    safe_print(
                        f"      [Tiingo] 403 Invalid Token: ...{key[-8:]}. Marking as inactive."
                    )
                    if key in self.api_keys:
                        self.api_keys.pop(self.current_key_idx)
                    if not self.api_keys:
                        safe_print("      [Tiingo] No valid API keys remaining!")
                        return None
                    self.current_key_idx %= len(self.api_keys)
                    rotated_in_round = 0
                    continue

                self.stats[key]["error"] += 1
                safe_print(f"      [Tiingo] API Error: {response.status_code} - {response.text}")
                return None
            except requests.exceptions.Timeout:
                self.stats[key]["timeout"] += 1
                safe_print(f"      [Tiingo] Read Timeout for key ...{key[-8:]}")
                retries += 1
                rotated_in_round = 0
                time.sleep(5)
            except Exception as e:
                self.stats[key]["error"] += 1
                safe_print(f"      [Tiingo] Connection Error: {e}")
                retries += 1
                rotated_in_round = 0
                time.sleep(5)

        return None

    def print_audit_report(self):
        safe_print("\n" + "=" * 50)
        safe_print("TIINGO TOKEN FINAL AUDIT REPORT")
        safe_print("=" * 50)
        for key, s in self.stats.items():
            avg_lat = sum(s["latencies"]) / len(s["latencies"]) if s["latencies"] else 0
            safe_print(f"Key ...{key[-8:]}:")
            safe_print(f"  - [PASS] Success: {s['success']}")
            safe_print(f"  - [LIMIT] 429 Limit: {s['429']}")
            safe_print(f"  - [FAIL] 403 Invalid: {s['403']}")
            safe_print(f"  - [TIME] Timeouts: {s['timeout']}")
            safe_print(f"  - [AVG] Latency: {avg_lat:.2f}s")
        safe_print("=" * 50 + "\n")


tiingo_client = TiingoClient(TIINGO_API_KEYS)


def is_cn_ticker(ticker):
    return str(ticker).upper().endswith((".SS", ".SZ"))


def cn_to_tencent_code(ticker):
    t = str(ticker).upper().strip()
    if t.endswith(".SS"):
        return "sh" + t[:-3]
    if t.endswith(".SZ"):
        return "sz" + t[:-3]
    return t.lower()


def cn_to_eastmoney_secid(ticker):
    t = str(ticker).upper().strip()
    if t.endswith(".SS"):
        return "1." + t[:-3]
    if t.endswith(".SZ"):
        return "0." + t[:-3]
    return t


def load_watchlist():
    try:
        if not os.path.exists(WATCHLIST_PATH):
            return ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "TSLA"]
        with open(WATCHLIST_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            tickers = []
            if isinstance(data, list):
                for category in data:
                    for item in category.get("items", []):
                        tickers.append(item["symbol"])
            elif isinstance(data, dict):
                tickers = (
                    data.get("stocks", [])
                    + data.get("cn_stocks", [])
                    + data.get("etfs", [])
                    + data.get("crypto", [])
                )

        # Include extra sector benchmark ETFs/indices so CI refreshes them automatically.
        sector_map_path = os.path.join(SCRIPT_DIR, "sector_map.json")
        if os.path.exists(sector_map_path):
            try:
                with open(sector_map_path, "r", encoding="utf-8") as sf:
                    smap = json.load(sf)
                    tickers.extend(list((smap.get("benchmarks") or {}).keys()))
            except Exception as se:
                safe_print(f"Warning loading sector_map.json benchmarks: {se}")

        seen = set()
        return [x for x in tickers if not (x in seen or seen.add(x))]
    except Exception as e:
        safe_print(f"Error loading watchlist: {e}")
        return ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "TSLA"]


def fetch_via_tencent_cn(ticker, interval, start_dt=None):
    """Fetch A-share/CN ETF bars from Tencent Finance (no key, qfq adjusted)."""
    if not is_cn_ticker(ticker) or interval not in {"1d", "5m", "1m"}:
        return None

    code = cn_to_tencent_code(ticker)
    headers = {"User-Agent": random.choice(USER_AGENTS), "Referer": "https://gu.qq.com/"}

    try:
        if interval == "1d":
            now_dt = datetime.now()
            end_str = (now_dt + timedelta(days=1)).strftime("%Y-%m-%d")
            if start_dt is not None and (now_dt - start_dt).days < 700:
                windows = [((start_dt - timedelta(days=10)).strftime("%Y-%m-%d"), end_str)]
            else:
                mid_dt = now_dt - timedelta(days=920)
                windows = [
                    ((now_dt - timedelta(days=1860)).strftime("%Y-%m-%d"), (mid_dt + timedelta(days=15)).strftime("%Y-%m-%d")),
                    (mid_dt.strftime("%Y-%m-%d"), end_str),
                ]

            rows = []
            for s_str, e_str in windows:
                url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
                resp = requests.get(url, params={"param": f"{code},day,{s_str},{e_str},640,qfq"}, headers=headers, timeout=15)
                if resp.status_code != 200:
                    continue
                payload = (resp.json().get("data") or {}).get(code) or {}
                batch = payload.get("qfqday") or payload.get("day") or []
                rows.extend(batch)
                time.sleep(0.15)

            if not rows:
                return None

            records = []
            for r in rows:
                if len(r) < 6:
                    continue
                records.append(
                    {
                        "Date": pd.to_datetime(str(r[0])[:10]),
                        "Open": float(r[1]),
                        "Close": float(r[2]),
                        "High": float(r[3]),
                        "Low": float(r[4]),
                        "Volume": float(r[5]) * 100.0,  # 手 -> 股
                    }
                )
            return pd.DataFrame(records).set_index("Date") if records else None

        # Intraday 1m / 5m via Tencent mkline (up to 320 bars)
        tf_key = "m1" if interval == "1m" else "m5"
        url = "https://ifzq.gtimg.cn/appstock/app/kline/mkline"
        resp = requests.get(url, params={"param": f"{code},{tf_key},,320"}, headers=headers, timeout=15)
        if resp.status_code != 200:
            return None
        payload = (resp.json().get("data") or {}).get(code) or {}
        rows = payload.get(tf_key) or []
        if not rows:
            return None

        records = []
        for r in rows:
            if len(r) < 6:
                continue
            dt_raw = str(r[0]).strip()
            records.append(
                {
                    "Date": pd.to_datetime(dt_raw, format="%Y%m%d%H%M"),
                    "Open": float(r[1]),
                    "Close": float(r[2]),
                    "High": float(r[3]),
                    "Low": float(r[4]),
                    "Volume": float(r[5]) * 100.0,
                }
            )
        return pd.DataFrame(records).set_index("Date") if records else None
    except Exception as e:
        safe_print(f"    [Tencent CN] Error for {ticker} ({interval}): {e}")
        return None


def fetch_via_eastmoney_cn(ticker, interval):
    """Fallback A-share/CN ETF bars from Eastmoney push2his (qfq adjusted)."""
    if not is_cn_ticker(ticker):
        return None
    klt_map = {"1d": "101", "5m": "5", "1m": "1"}
    if interval not in klt_map:
        return None

    secid = cn_to_eastmoney_secid(ticker)
    url = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    params = {
        "secid": secid,
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56",
        "klt": klt_map[interval],
        "fqt": "1",
        "end": "20500101",
        "lmt": "1500",
    }
    headers = {"User-Agent": random.choice(USER_AGENTS)}
    try:
        resp = requests.get(url, params=params, headers=headers, timeout=12)
        if resp.status_code != 200:
            return None
        klines = ((resp.json().get("data") or {}).get("klines")) or []
        if not klines:
            return None
        records = []
        for line in klines:
            parts = str(line).split(",")
            if len(parts) < 6:
                continue
            records.append(
                {
                    "Date": pd.to_datetime(parts[0]),
                    "Open": float(parts[1]),
                    "Close": float(parts[2]),
                    "High": float(parts[3]),
                    "Low": float(parts[4]),
                    "Volume": float(parts[5]) * 100.0,
                }
            )
        return pd.DataFrame(records).set_index("Date") if records else None
    except Exception as e:
        safe_print(f"    [Eastmoney CN] Error for {ticker} ({interval}): {e}")
        return None


def fetch_via_binance(ticker, interval, start_dt=None):
    """Fetch crypto OHLCV from Binance Vision public API (no key, US-IP accessible)."""
    interval_map = {"1m": "1m", "5m": "5m", "1d": "1d"}
    if "-" not in ticker or interval not in interval_map:
        return None

    symbol = ticker.upper().replace("-USD", "USDT")
    url = "https://data-api.binance.vision/api/v3/klines"
    default_days = {"1m": 7, "5m": 30, "1d": 1825}
    max_pages = {"1m": 10, "5m": 10, "1d": 3}

    now_utc = datetime.now(timezone.utc)
    if start_dt is not None:
        cursor_dt = start_dt - timedelta(days=2 if interval == "1d" else 1)
        if cursor_dt.tzinfo is None:
            cursor_dt = cursor_dt.replace(tzinfo=timezone.utc)
        floor_dt = now_utc - timedelta(days=default_days[interval])
        if interval in INTRADAY_INTERVALS and cursor_dt < floor_dt:
            cursor_dt = floor_dt
    else:
        cursor_dt = now_utc - timedelta(days=default_days[interval])

    start_ms = int(cursor_dt.timestamp() * 1000)
    rows = []

    try:
        for _ in range(max_pages[interval]):
            params = {
                "symbol": symbol,
                "interval": interval_map[interval],
                "startTime": start_ms,
                "limit": 1000,
            }
            resp = requests.get(url, params=params, timeout=15)
            if resp.status_code != 200:
                safe_print(f"    [Binance] {symbol} {interval} HTTP {resp.status_code}")
                break
            batch = resp.json()
            if not batch or not isinstance(batch, list):
                break
            rows.extend(batch)
            if len(batch) < 1000:
                break
            next_start = int(batch[-1][0]) + 1
            if next_start <= start_ms:
                break
            start_ms = next_start
            time.sleep(0.1)

        if not rows:
            return None

        records = [
            {
                "Date": pd.to_datetime(int(r[0]), unit="ms", utc=True).tz_localize(None),
                "Open": float(r[1]),
                "High": float(r[2]),
                "Low": float(r[3]),
                "Close": float(r[4]),
                "Volume": float(r[5]),
            }
            for r in rows
        ]
        df = pd.DataFrame(records).set_index("Date")
        return df
    except Exception as e:
        safe_print(f"    [Binance] Error for {ticker} ({interval}): {e}")
        return None


def fetch_via_alpaca(ticker, interval, start_dt=None):
    """Fetch US equity/ETF bars from Alpaca Market Data API (SIP feed, >15m delayed)."""
    if not ALPACA_API_KEY or not ALPACA_SECRET_KEY or "-" in ticker:
        return None

    tf_map = {"1m": "1Min", "5m": "5Min", "1d": "1Day"}
    if interval not in tf_map:
        return None

    default_days = {"1m": 7, "5m": 60, "1d": 1825}
    now_utc = datetime.now(timezone.utc)
    # Free Basic tier rejects SIP requests within the trailing 15 minutes.
    end_utc = now_utc - timedelta(minutes=16)

    if start_dt is not None:
        start_utc = start_dt - timedelta(days=2)
        if start_utc.tzinfo is None:
            start_utc = start_utc.replace(tzinfo=timezone.utc)
        floor_utc = now_utc - timedelta(days=default_days[interval])
        if interval in INTRADAY_INTERVALS and start_utc < floor_utc:
            start_utc = floor_utc
    else:
        start_utc = now_utc - timedelta(days=default_days[interval])

    if start_utc >= end_utc:
        start_utc = end_utc - timedelta(days=1)

    url = "https://data.alpaca.markets/v2/stocks/bars"
    headers = {
        "APCA-API-KEY-ID": ALPACA_API_KEY,
        "APCA-API-SECRET-KEY": ALPACA_SECRET_KEY,
    }
    params = {
        "symbols": ticker.upper(),
        "timeframe": tf_map[interval],
        "start": start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end": end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "adjustment": "all",
        "feed": ALPACA_DATA_FEED,
        "limit": 10000,
    }

    all_bars = []
    page_token = None
    try:
        for _ in range(10):
            if page_token:
                params["page_token"] = page_token
            else:
                params.pop("page_token", None)

            data = None
            for attempt in range(3):
                resp = requests.get(url, headers=headers, params=params, timeout=20)
                if resp.status_code == 200:
                    data = resp.json()
                    break
                if resp.status_code == 429 and attempt < 2:
                    wait_s = 10 * (attempt + 1)
                    safe_print(f"    [Alpaca] 429 for {ticker} ({interval}), sleeping {wait_s}s...")
                    time.sleep(wait_s)
                    continue
                safe_print(f"    [Alpaca] {ticker} {interval} HTTP {resp.status_code}: {resp.text[:160]}")
                return None

            if not data:
                break
            bars = (data.get("bars") or {}).get(ticker.upper()) or []
            all_bars.extend(bars)
            page_token = data.get("next_page_token")
            if not page_token:
                break

        if not all_bars:
            return None

        records = [
            {
                "Date": pd.to_datetime(b["t"], utc=True).tz_localize(None),
                "Open": float(b["o"]),
                "High": float(b["h"]),
                "Low": float(b["l"]),
                "Close": float(b["c"]),
                "Volume": float(b["v"]),
            }
            for b in all_bars
        ]
        return pd.DataFrame(records).set_index("Date")
    except Exception as e:
        safe_print(f"    [Alpaca] Error for {ticker} ({interval}): {e}")
        return None


def fetch_via_tiingo(ticker, interval, period):
    """Fallback fetcher via Tiingo API with bounded key rotation."""
    if not tiingo_client.api_keys:
        return None

    try:
        freq_map = {"1m": "1min", "5m": "5min", "1d": "1day", "1wk": "1week", "1mo": "1month"}
        if interval not in freq_map:
            return None

        is_crypto = "-" in ticker
        tiingo_ticker = ticker.replace("-", "").lower() if is_crypto else ticker.upper()

        if is_crypto:
            url = "https://api.tiingo.com/tiingo/crypto/prices"
        elif interval in INTRADAY_INTERVALS:
            url = f"https://api.tiingo.com/iex/{tiingo_ticker}/prices"
        else:
            url = f"https://api.tiingo.com/tiingo/daily/{tiingo_ticker}/prices"

        days = 7 if interval in INTRADAY_INTERVALS else 730
        start_date = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")

        params = {
            "startDate": start_date,
            "format": "json",
        }

        if is_crypto:
            params["resampleFreq"] = freq_map[interval]
            params["tickers"] = tiingo_ticker
        elif interval in INTRADAY_INTERVALS:
            params["resampleFreq"] = freq_map[interval]
            params["columns"] = "open,high,low,close,volume"

        data = tiingo_client.request(url, params)
        if not data:
            return None

        if is_crypto and isinstance(data, list) and len(data) > 0:
            data = data[0].get("priceData", [])

        df = pd.DataFrame(data)
        if df.empty:
            return None

        df["date"] = pd.to_datetime(df["date"], utc=True).dt.tz_localize(None)
        df.set_index("date", inplace=True)
        df.columns = [str(c).lower() for c in df.columns]
        return df
    except Exception as e:
        safe_print(f"    [Tiingo] Error: {e}")
        return None


def standardize_df(df, ticker, interval="1d"):
    """Normalize columns, handle MultiIndex, and enforce UTC-naive Date index."""
    if df is None or df.empty:
        return df

    df = df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        if ticker in df.columns.get_level_values(1):
            df = df.xs(ticker, level=1, axis=1)
        else:
            df.columns = df.columns.get_level_values(0)

    mapping = {
        "adjclose": "AdjClose",
        "adjhigh": "AdjHigh",
        "adjlow": "AdjLow",
        "adjopen": "AdjOpen",
        "adjvolume": "AdjVolume",
        "adj close": "AdjClose",
        "adj high": "AdjHigh",
        "adj low": "AdjLow",
        "adj open": "AdjOpen",
        "adj volume": "AdjVolume",
    }
    orig_cols = {str(c).strip().lower(): c for c in df.columns}
    rename_cols = {}
    for lower_name, target in mapping.items():
        if lower_name in orig_cols:
            rename_cols[orig_cols[lower_name]] = target
    for lower_name in ["open", "high", "low", "close", "volume"]:
        if lower_name in orig_cols:
            rename_cols[orig_cols[lower_name]] = lower_name.capitalize()

    df = df.rename(columns=rename_cols)

    # Keep only canonical columns plus AdjClose if available.
    keep_cols = [c for c in ["AdjClose"] + CANONICAL_COLS if c in df.columns]
    df = df[keep_cols].copy()

    if "Volume" not in df.columns:
        df["Volume"] = 0.0

    for col in CANONICAL_COLS:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    if "AdjClose" in df.columns:
        df["AdjClose"] = pd.to_numeric(df["AdjClose"], errors="coerce")

    df = df.dropna(subset=["Open", "High", "Low", "Close"], how="any")
    df["Volume"] = df["Volume"].fillna(0.0)

    idx = pd.to_datetime(df.index, errors="coerce", utc=True)
    valid_mask = ~idx.isna()
    df = df.loc[valid_mask].copy()
    idx = idx[valid_mask].tz_localize(None)
    if interval not in INTRADAY_INTERVALS:
        idx = idx.normalize()
    df.index = idx
    df.index.name = "Date"

    df = df[~df.index.duplicated(keep="last")]
    df = df.sort_index()
    return df


def load_existing_csv(filename, interval):
    """Load and standardize an existing CSV for incremental merging."""
    if not os.path.exists(filename):
        return None
    try:
        raw = pd.read_csv(filename)
        if raw.empty:
            return None
        col_map = {str(c).strip().lower(): c for c in raw.columns}
        date_col = None
        for key in ("date", "datetime", "dt", "timestamp", "unnamed: 0"):
            if key in col_map:
                date_col = col_map[key]
                break
        if date_col is None:
            date_col = raw.columns[0]
        raw = raw.set_index(date_col)
        return standardize_df(raw, "", interval=interval)
    except Exception as e:
        safe_print(f"    [Merge] Could not read existing {filename}: {e}")
        return None


def merge_incremental_df(existing_df, new_df, interval):
    """Merge existing and newly fetched bars idempotently with optional retention."""
    frames = [f for f in (existing_df, new_df) if f is not None and not f.empty]
    if not frames:
        return pd.DataFrame()
    merged = pd.concat(frames, axis=0)
    merged = merged[~merged.index.duplicated(keep="last")]
    merged = merged.sort_index()
    merged.index.name = "Date"

    # Prefer rows that carry AdjClose column intact when present; enforce canonical order.
    cols = [c for c in ["AdjClose"] + CANONICAL_COLS if c in merged.columns]
    merged = merged[cols]

    keep_days = RETENTION_DAYS.get(interval)
    if keep_days is not None and not merged.empty:
        cutoff = merged.index.max() - timedelta(days=keep_days)
        merged = merged.loc[merged.index >= cutoff]

    return merged


def write_csv_atomic(df, filename):
    """Write CSV atomically via a temporary file and os.replace()."""
    tmp_path = f"{filename}.tmp"
    df.to_csv(tmp_path)
    os.replace(tmp_path, filename)


def resample_ohlcv(df, rule):
    """Resample OHLCV bars from higher frequency data."""
    if df is None or df.empty:
        return df

    agg_map = {
        "Open": "first",
        "High": "max",
        "Low": "min",
        "Close": "last",
        "Volume": "sum",
    }
    if "AdjClose" in df.columns:
        agg_map["AdjClose"] = "last"
    available = {k: v for k, v in agg_map.items() if k in df.columns}
    if not available:
        return df

    if rule == "W-MON":
        resampled = df.resample("W-MON", label="left", closed="left").agg(available)
    elif rule == "MS":
        resampled = df.resample("MS").agg(available)
    else:
        resampled = df.resample(rule).agg(available)
    resampled = resampled.dropna(subset=["Open", "High", "Low", "Close"], how="any")
    resampled.index = pd.to_datetime(resampled.index, utc=True).tz_localize(None).normalize()
    resampled.index.name = "Date"
    return resampled


def _normalize_period_index(df, interval):
    """Snap existing weekly/monthly indices to period start to avoid duplicate bars."""
    if df is None or df.empty:
        return df
    out = df.copy()
    idx = pd.to_datetime(out.index, utc=True).tz_localize(None).normalize()
    if interval == "1wk":
        idx = idx - pd.to_timedelta(idx.weekday, unit="D")
    elif interval == "1mo":
        idx = idx.to_period("M").to_timestamp()
    out.index = idx
    out.index.name = "Date"
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out


def ensure_interval_granularity(df, ticker, interval):
    """Detect and fix wrong bar granularity (e.g. daily bars saved as weekly/monthly)."""
    if df is None or df.empty or interval not in {"1wk", "1mo"} or len(df.index) < 3:
        return df

    idx = pd.to_datetime(df.index).sort_values()
    gaps = idx.to_series().diff().dropna().dt.total_seconds() / 86400
    if gaps.empty:
        return df

    median_gap_days = float(gaps.median())
    min_expected = 3.0 if interval == "1wk" else 10.0
    if median_gap_days >= min_expected:
        return df

    rule = "W-MON" if interval == "1wk" else "MS"
    safe_print(
        f"    [Granularity Fix] {ticker} {interval} median gap {median_gap_days:.2f}d "
        f"is too small. Resampling with {rule}."
    )
    return resample_ohlcv(df, rule)


def validate_data(df, ticker, interval):
    """Basic sanity check for fetched data."""
    if df is None or df.empty:
        safe_print(f"    [Validation] Empty data for {ticker} ({interval})")
        return False

    if len(df.columns) > 15:
        safe_print(f"    [Validation] Too many columns ({len(df.columns)}) for {ticker}")
        return False

    if all(c in df.columns for c in ["Open", "Close"]):
        zero_rows = (df[["Open", "Close"]] == 0).any(axis=1).sum()
        if zero_rows > len(df) * 0.2:
            safe_print(f"    [Validation] High zero-count ({zero_rows}/{len(df)}) for {ticker}")

    return True


def _fetch_from_yfinance(ticker, interval, period):
    try:
        df = yf.download(
            ticker,
            period=period,
            interval=interval,
            progress=False,
            auto_adjust=False,
        )
        if df is None or df.empty:
            return None
        return df
    except Exception as e:
        safe_print(f"    [yfinance] Exception for {ticker} ({interval}): {e}")
        return None


def update_resampled_timeframes(ticker, daily_df, replace_existing=False):
    """Derive 1wk and 1mo locally from merged 1d bars while preserving deeper history."""
    if daily_df is None or daily_df.empty:
        return

    for tf, rule in (("1wk", "W-MON"), ("1mo", "MS")):
        target_path = os.path.join(DATA_DIR, f"{ticker}_{tf}.csv")
        existing = None if replace_existing else _normalize_period_index(load_existing_csv(target_path, tf), tf)
        derived = resample_ohlcv(daily_df, rule)
        if derived is None or derived.empty:
            continue
        derived = standardize_df(derived, ticker, interval=tf)
        derived = _normalize_period_index(derived, tf)
        merged = merge_incremental_df(existing, derived, tf)
        merged = ensure_interval_granularity(merged, ticker, tf)
        if validate_data(merged, ticker, tf):
            write_csv_atomic(merged, target_path)
            safe_print(f"  Resampled {len(merged)} rows to {target_path}")


def fetch_data(ticker, interval, period, force=False):
    safe_print(f"Fetching {ticker} ({interval})...")
    filename = os.path.join(DATA_DIR, f"{ticker}_{interval}.csv")

    if not force and os.path.exists(filename):
        mod_time = datetime.fromtimestamp(os.path.getmtime(filename))
        if datetime.now() - mod_time < timedelta(hours=4):
            safe_print(f"  Skipping {ticker} ({interval}) - updated within 4 hours.")
            return True

    existing_df = load_existing_csv(filename, interval)
    start_dt = existing_df.index.max().to_pydatetime() if existing_df is not None and not existing_df.empty else None
    is_crypto = "-" in ticker

    try:
        time.sleep(0.3)
        df = None
        source = ""

        if is_crypto:
            df = fetch_via_binance(ticker, interval, start_dt=start_dt)
            if df is not None and not df.empty:
                source = "Binance Vision"
            if df is None or df.empty:
                df = fetch_via_tiingo(ticker, interval, period)
                if df is not None and not df.empty:
                    source = "Tiingo"
            if df is None or df.empty:
                df = _fetch_from_yfinance(ticker, interval, period)
                if df is not None and not df.empty:
                    source = "yfinance"
        elif is_cn_ticker(ticker):
            df = fetch_via_tencent_cn(ticker, interval, start_dt=start_dt)
            if df is not None and not df.empty:
                source = "Tencent CN"
            if df is None or df.empty:
                df = fetch_via_eastmoney_cn(ticker, interval)
                if df is not None and not df.empty:
                    source = "Eastmoney CN"
            if df is None or df.empty:
                df = _fetch_from_yfinance(ticker, interval, period)
                if df is not None and not df.empty:
                    source = "yfinance"
        else:
            df = fetch_via_alpaca(ticker, interval, start_dt=start_dt)
            if df is not None and not df.empty:
                source = f"Alpaca ({ALPACA_DATA_FEED})"

            if df is None or df.empty:
                yf_period = period
                if interval == "1d" and existing_df is not None and len(existing_df) >= 50:
                    age_days = (datetime.now(timezone.utc).replace(tzinfo=None) - start_dt).days
                    if age_days <= 14:
                        yf_period = "1mo"
                df = _fetch_from_yfinance(ticker, interval, yf_period)
                if df is not None and not df.empty:
                    source = f"yfinance ({yf_period})"

            if df is None or df.empty:
                df = fetch_via_tiingo(ticker, interval, period)
                if df is not None and not df.empty:
                    source = "Tiingo"

        if df is None or df.empty:
            if existing_df is not None and not existing_df.empty:
                safe_print(f"  No new rows for {ticker} ({interval}); keeping {len(existing_df)} existing rows.")
                return True
            safe_print(f"  Failed to fetch {ticker} ({interval}) from all sources.")
            return False

        new_df = standardize_df(df, ticker, interval=interval)
        replaced_legacy = False

        if is_crypto and source == "Binance Vision" and existing_df is not None and not existing_df.empty:
            zero_vol_ratio = float((existing_df["Volume"] == 0).mean()) if interval in INTRADAY_INTERVALS else 0.0
            old_vol_med = float(existing_df["Volume"].median())
            new_vol_med = float(new_df["Volume"].median())
            scale_cliff = old_vol_med > max(new_vol_med, 1e-9) * 100
            if zero_vol_ratio > 0.2 or scale_cliff:
                safe_print(
                    f"    [Binance] Replacing incompatible legacy yfinance history for {ticker} ({interval}) "
                    f"(zero_vol_ratio={zero_vol_ratio:.2f}, old_vol_med={old_vol_med:.2f}, new_vol_med={new_vol_med:.2f})"
                )
                full_df = fetch_via_binance(ticker, interval, start_dt=None)
                if full_df is not None and not full_df.empty:
                    new_df = standardize_df(full_df, ticker, interval=interval)
                existing_df = None
                replaced_legacy = True

        merged_df = merge_incremental_df(existing_df, new_df, interval)
        merged_df = ensure_interval_granularity(merged_df, ticker, interval)

        if not validate_data(merged_df, ticker, interval):
            safe_print(f"  Validation failed for {ticker} ({interval})")
            return False

        write_csv_atomic(merged_df, filename)
        safe_print(
            f"  [{source}] Merged {len(new_df)} new -> {len(merged_df)} total rows in {filename}"
        )

        if interval == "1d":
            update_resampled_timeframes(ticker, merged_df, replace_existing=replaced_legacy)

        return True
    except Exception as e:
        safe_print(f"  Error fetching {ticker} ({interval}): {e}")
        return False


def fetch_market_info(tickers):
    """Fetch metadata like floatShares for each ticker."""
    safe_print(f"\nFetching market info for {len(tickers)} tickers...")
    market_info = {}

    if os.path.exists(MARKET_INFO_PATH):
        try:
            with open(MARKET_INFO_PATH, "r", encoding="utf-8") as f:
                market_info = json.load(f)
        except Exception:
            pass

    for ticker in tickers:
        if "-" in ticker:
            market_info[ticker] = {"floatShares": None, "type": "crypto"}
            continue

        if is_cn_ticker(ticker):
            try:
                code = cn_to_tencent_code(ticker)
                resp = requests.get(f"https://qt.gtimg.cn/q={code}", timeout=10)
                text = resp.content.decode("gbk", errors="ignore")
                parts = text.split("~")
                if len(parts) > 45:
                    price = float(parts[3]) if parts[3] else 0.0
                    circ_mcap_yi = float(parts[44]) if parts[44] else 0.0
                    total_mcap_yi = float(parts[45]) if parts[45] else 0.0
                    float_shares = int((circ_mcap_yi * 1e8) / price) if price > 0 and circ_mcap_yi > 0 else None
                    total_shares = int((total_mcap_yi * 1e8) / price) if price > 0 and total_mcap_yi > 0 else None
                    is_cn_etf = ticker.startswith(("51", "56", "58", "15", "000"))
                    market_info[ticker] = {
                        "floatShares": float_shares,
                        "totalShares": total_shares,
                        "shortName": parts[1],
                        "type": "cn_etf" if is_cn_etf else "cn_stock",
                        "currency": "CNY",
                        "last_update": datetime.now().strftime("%Y-%m-%d"),
                    }
                    safe_print(f"  [Tencent CN] Info for {ticker}: {parts[1]} floatShares={float_shares}")
                    continue
            except Exception as e:
                safe_print(f"  [Tencent CN] Error fetching info for {ticker}: {e}")
            if ticker not in market_info:
                market_info[ticker] = {
                    "floatShares": None,
                    "type": "cn_stock",
                    "currency": "CNY",
                    "last_update": datetime.now().strftime("%Y-%m-%d"),
                }
            continue

        if ticker in market_info and "last_update" in market_info[ticker]:
            last_upd = datetime.strptime(market_info[ticker]["last_update"], "%Y-%m-%d")
            if (datetime.now() - last_upd).days < 7:
                safe_print(f"  Skipping market info for {ticker} (Recent Enough)")
                continue

        try:
            safe_print(f"  Fetching info for {ticker}...")
            t = yf.Ticker(ticker)
            info = t.info
            market_info[ticker] = {
                "floatShares": info.get("floatShares"),
                "totalShares": info.get("sharesOutstanding"),
                "shortName": info.get("shortName"),
                "type": "stock",
                "last_update": datetime.now().strftime("%Y-%m-%d"),
            }
            time.sleep(0.5)
        except Exception as e:
            safe_print(f"  Error fetching info for {ticker}: {e}")
            if ticker not in market_info:
                market_info[ticker] = {
                    "floatShares": None,
                    "last_update": datetime.now().strftime("%Y-%m-%d"),
                }

    tmp_path = f"{MARKET_INFO_PATH}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(market_info, f, indent=2)
    os.replace(tmp_path, MARKET_INFO_PATH)
    safe_print(f"  Market info saved to {MARKET_INFO_PATH}")


def main():
    watchlist = load_watchlist()
    if not ALPACA_API_KEY or not ALPACA_SECRET_KEY:
        safe_print(
            "Info: ALPACA_API_KEY/ALPACA_SECRET_KEY not set. "
            "Alpaca SIP source skipped; falling back to yfinance/Tiingo."
        )
    if not TIINGO_API_KEYS:
        safe_print("Warning: TIINGO_API_KEY is empty. Tiingo fallback will be unavailable.")

    args = sys.argv[1:]
    force_all = "--force" in args
    if os.getenv("GITHUB_ACTIONS", "").lower() == "true" and "--no-force" not in args:
        force_all = True

    if "--tickers" in args:
        idx = args.index("--tickers")
        if idx + 1 < len(args):
            raw = args[idx + 1].split(",")
            tickers = [t.strip().upper() for t in raw if t.strip()]
            safe_print(f"Targeted Fetch: {tickers}")
        else:
            tickers = watchlist
    else:
        tickers = watchlist

    safe_print(f"Total tickers to process: {len(tickers)}")

    stats = {"success": 0, "failed": 0}

    if "--skip-info" not in args:
        fetch_market_info(tickers)
    else:
        safe_print("Skipping market info fetch as requested.")

    for ticker in tickers:
        for interval, period in TIMEFRAMES:
            success = fetch_data(ticker, interval, period, force=force_all)
            if success:
                stats["success"] += 1
            else:
                stats["failed"] += 1
            time.sleep(0.5)

    tiingo_client.print_audit_report()
    safe_print(f"\nFetch complete! Success: {stats['success']} | Failed: {stats['failed']}")


if __name__ == "__main__":
    main()
