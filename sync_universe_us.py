#!/usr/bin/env python3
"""Free US full-market daily (1d) universe sync using NASDAQ Trader + Alpaca SIP batch API.

Writes split-adjusted (`adjustment=all`) daily bars partitioned across 26 Parquet shards
(`universe/us_1d/A.parquet`..`Z.parquet`) plus `universe/us_catalog.json` inside R2 prefix.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Tuple

import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s
import universe_catalog as ucat

ALPACA_BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
NASDAQ_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"

_SKIP_NAME_RE = re.compile(
    r"(?:\bwarrant\b|\bwarrants\b|\bright\b|\brights\b|\bunit\b|\bunits\b|\bpreferred\b|\bnotes?\b|\bdebenture|\bdepositary\s+share)",
    re.IGNORECASE,
)


def _clean_symbol_ok(sym: str, name: str, is_etf: bool) -> bool:
    if not sym or not sym.isalpha() or not sym.isupper():
        return False
    if len(sym) > 5:
        return False
    # Filter common 5-char NASDAQ SPAC suffixes (W/U/R/P)
    if not is_etf and len(sym) == 5 and sym[-1] in ("W", "U", "R", "P"):
        return False
    if not is_etf and _SKIP_NAME_RE.search(name or ""):
        return False
    return True


def _short_name(raw_name: str, sym: str) -> str:
    s = str(raw_name or sym).strip()
    for sep in (" - Common Stock", " - Ordinary Shares", " Common Stock", " - Class A", " Class A"):
        if s.endswith(sep):
            s = s[: -len(sep)].strip()
    return s[:72] or sym


def fetch_us_listing(max_symbols: int, r2: r2s.R2LakeClient) -> List[Dict[str, str]]:
    """Fetch official NASDAQ Trader ticker directories and return clean regular US stocks & ETFs."""
    items: Dict[str, Dict[str, str]] = {}

    # Always include core US watchlist symbols first
    wl, _ = r2.get_json("meta/watch_list.json", os.path.join(SCRIPT_DIR, "watch_list.json"))
    priority_syms: List[str] = []
    if isinstance(wl, dict):
        for s in (wl.get("stocks") or []) + (wl.get("etfs") or []):
            su = str(s).strip().upper()
            if su and su.isalpha():
                priority_syms.append(su)
                m = "us_etf" if s in (wl.get("etfs") or []) else "us_stock"
                items[su] = {"s": su, "n": su, "m": m, "ex": "US"}

    headers = {"User-Agent": "StockDataSave/1.0"}
    ex_map = {"A": "AMEX", "N": "NYSE", "P": "ARCA", "Z": "BATS", "V": "IEX"}

    for url, is_nasdaq in ((NASDAQ_LISTED_URL, True), (OTHER_LISTED_URL, False)):
        resp = requests.get(url, headers=headers, timeout=30)
        resp.raise_for_status()
        lines = resp.text.splitlines()
        if not lines:
            continue
        for line in lines[1:]:
            if not line or line.startswith("File Creation Time"):
                continue
            parts = line.split("|")
            if is_nasdaq:
                if len(parts) < 7:
                    continue
                sym, name, _mkt, test_issue, _fin, _lot, etf_flag = parts[:7]
                ex = "NASDAQ"
            else:
                if len(parts) < 8:
                    continue
                sym, name, ex_code, _cqs, etf_flag, _lot, test_issue, _nas = parts[:8]
                ex = ex_map.get(ex_code, "NYSE")
            if test_issue.strip().upper() == "Y":
                continue
            su = sym.strip().upper()
            is_etf = etf_flag.strip().upper() == "Y"
            if su not in items and not _clean_symbol_ok(su, name, is_etf):
                continue
            items[su] = {
                "s": su,
                "n": _short_name(name, su),
                "m": "us_etf" if is_etf else "us_stock",
                "ex": ex,
            }

    # Put core symbols first, then ETFs, then alphabetical stocks (up to max_symbols)
    all_list = list(items.values())
    pset = set(priority_syms)
    all_list.sort(key=lambda x: (0 if x["s"] in pset else (1 if x["m"] == "us_etf" else 2), x["s"]))
    return all_list[: max(100, int(max_symbols))]


def fetch_alpaca_batch(
    symbols: List[str],
    start_iso: str,
    end_iso: str,
    api_key: str,
    secret_key: str,
    feed: str = "sip",
) -> Dict[str, List[Dict[str, Any]]]:
    """Fetch 1Day split-adjusted bars for up to 100 symbols with pagination and retry."""
    headers = {
        "APCA-API-KEY-ID": api_key,
        "APCA-API-SECRET-KEY": secret_key,
    }
    out: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    page_token: str | None = None

    while True:
        params: Dict[str, Any] = {
            "symbols": ",".join(symbols),
            "timeframe": "1Day",
            "start": start_iso,
            "end": end_iso,
            "adjustment": "all",
            "feed": feed,
            "limit": 10000,
        }
        if page_token:
            params["page_token"] = page_token

        data = None
        for attempt in range(4):
            try:
                resp = requests.get(ALPACA_BARS_URL, params=params, headers=headers, timeout=30)
                if resp.status_code == 200:
                    data = resp.json()
                    break
                if resp.status_code in (429, 500, 502, 503, 504):
                    time.sleep(1.5 * (2 ** attempt))
                    continue
                if resp.status_code == 403 and feed == "sip":
                    print("  [WARN] Alpaca SIP returned 403; falling back to IEX for this batch.", flush=True)
                    params["feed"] = "iex"
                    feed = "iex"
                    continue
                print(f"  [WARN] Alpaca HTTP {resp.status_code}: {resp.text[:180]}", flush=True)
                return out
            except Exception as exc:
                time.sleep(1.5 * (2 ** attempt))
                if attempt == 3:
                    print(f"  [WARN] Alpaca batch failed: {exc}", flush=True)
                    return out

        if not data:
            break
        bars_map = data.get("bars") or {}
        for sym, rows in bars_map.items():
            su = str(sym).upper()
            for r in rows or []:
                dt_str = str(r.get("t") or "")[:10]
                if len(dt_str) != 10:
                    continue
                ts = int(datetime.strptime(dt_str, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
                out[su].append(
                    {
                        "date": dt_str,
                        "time": ts,
                        "open": float(r["o"]),
                        "high": float(r["h"]),
                        "low": float(r["l"]),
                        "close": float(r["c"]),
                        "volume": float(r.get("v", 0.0)),
                    }
                )
        page_token = data.get("next_page_token")
        if not page_token:
            break
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["backfill", "incremental"], default="incremental")
    ap.add_argument("--start", default="2024-01-02")
    ap.add_argument("--max-symbols", type=int, default=4500)
    ap.add_argument("--batch-size", type=int, default=100)
    ap.add_argument("--feed", default=os.environ.get("ALPACA_DATA_FEED", "sip"))
    args = ap.parse_args()

    r2s.load_dotenv_file(os.path.join(SCRIPT_DIR, ".env"))
    api_key = (os.environ.get("ALPACA_API_KEY") or os.environ.get("APCA_API_KEY_ID") or "").strip()
    secret_key = (os.environ.get("ALPACA_SECRET_KEY") or os.environ.get("APCA_API_SECRET_KEY") or "").strip()
    if not api_key or not secret_key:
        print("ALPACA_API_KEY / ALPACA_SECRET_KEY missing; skipping US universe sync.")
        return 1

    r2 = r2s.get_r2_client(SCRIPT_DIR)
    if not r2.is_configured():
        print("R2 not configured; cannot upload US universe shards.")
        return 1

    now_utc = datetime.now(timezone.utc)
    # Use end date 20 minutes ago so Alpaca free Basic tier SIP historical bars are allowed
    end_dt = (now_utc - timedelta(minutes=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
    if args.mode == "incremental":
        start_dt = (now_utc - timedelta(days=10)).strftime("%Y-%m-%dT00:00:00Z")
    else:
        start_dt = f"{args.start[:10]}T00:00:00Z"

    print(f"[US Universe] mode={args.mode} start={start_dt} end={end_dt} max={args.max_symbols} feed={args.feed}", flush=True)
    listing = fetch_us_listing(args.max_symbols, r2)
    print(f"[US Universe] Listing candidates: {len(listing)}", flush=True)

    meta_by_sym = {x["s"]: x for x in listing}
    shard_bars: Dict[str, Dict[str, List[Dict[str, Any]]]] = defaultdict(dict)
    catalog_out: List[Dict[str, Any]] = []
    fetched_syms = 0
    total_bars = 0

    bsz = max(10, min(100, args.batch_size))
    symbols_all = [x["s"] for x in listing]
    # Group batches by first letter so we can flush each shard incrementally and keep memory tiny
    by_letter: Dict[str, List[str]] = defaultdict(list)
    for s in symbols_all:
        ch = s[0] if s and "A" <= s[0] <= "Z" else "OTHER"
        by_letter[ch].append(s)

    existing_cat_list, _ = r2.get_json("universe/us_catalog.json")
    existing_cat = {str(x.get("s") or "").upper(): x for x in (existing_cat_list or [])} if isinstance(existing_cat_list, list) else {}

    for ch in sorted(by_letter.keys()):
        letter_syms = by_letter[ch]
        letter_data: Dict[str, List[Dict[str, Any]]] = {}
        for i in range(0, len(letter_syms), bsz):
            batch = letter_syms[i : i + bsz]
            got = fetch_alpaca_batch(batch, start_dt, end_dt, api_key, secret_key, feed=args.feed)
            for sym, rows in got.items():
                if not rows:
                    continue
                rows.sort(key=lambda r: r["time"])
                letter_data[sym] = rows
                fetched_syms += 1
                total_bars += len(rows)
                m = meta_by_sym.get(sym) or existing_cat.get(sym) or {"s": sym, "n": sym, "m": "us_stock", "ex": "US"}
                existing_cat[sym] = {
                    "s": sym,
                    "n": m.get("n") or sym,
                    "m": m.get("m") or "us_stock",
                    "ex": m.get("ex") or "US",
                    "c": round(float(rows[-1]["close"]), 4),
                    "dt": str(rows[-1]["date"])[:10],
                }
            time.sleep(0.15)

        if not letter_data:
            continue

        rel_key = f"universe/us_1d/{ch}.parquet"
        existing_tbl = r2.get_parquet_table(rel_key) if args.mode == "incremental" else None
        merged_tbl = ucat.merge_shard_bars(existing_tbl, letter_data)
        nbytes = r2.put_parquet_table(rel_key, merged_tbl)
        print(f"  Shard {ch}: {len(letter_data)} syms updated, {merged_tbl.num_rows:,} total rows ({nbytes/1024:.1f} KB)", flush=True)

    catalog_out = sorted(existing_cat.values(), key=lambda x: x["s"])
    r2.put_json("universe/us_catalog.json", catalog_out)
    stats = ucat.rebuild_unified_catalog(r2)
    print(f"[US Universe] Done. fetched_syms={fetched_syms}, new_bars={total_bars:,}, catalog={len(catalog_out)}", flush=True)
    print(json.dumps(stats, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
