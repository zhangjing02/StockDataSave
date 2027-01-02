#!/usr/bin/env python3
"""Free A-share liquid daily (1d) universe sync via Eastmoney listing + Tencent qfq K-lines.

Writes forward-adjusted (`qfq`) daily bars partitioned across 10 Parquet shards
(`universe/cn_1d/0.parquet`..`9.parquet`) plus `universe/cn_catalog.json` inside R2 prefix.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s
import universe_catalog as ucat

CORE_CN_SEEDS: List[Tuple[str, str, str]] = [
    ("600570.SS", "恒生电子", "cn_stock"),
    ("600111.SS", "北方稀土", "cn_stock"),
    ("000300.SS", "沪深300", "cn_etf"),
    ("600519.SS", "贵州茅台", "cn_stock"),
    ("300750.SZ", "宁德时代", "cn_stock"),
    ("000858.SZ", "五粮液", "cn_stock"),
    ("601318.SS", "中国平安", "cn_stock"),
    ("600036.SS", "招商银行", "cn_stock"),
    ("002594.SZ", "比亚迪", "cn_stock"),
    ("510300.SS", "沪深300ETF", "cn_etf"),
    ("510500.SS", "中证500ETF", "cn_etf"),
    ("159915.SZ", "创业板ETF", "cn_etf"),
]


def _to_tencent_code(sym: str) -> str:
    su = str(sym).upper().strip()
    if su.endswith(".SS"):
        return "sh" + su[:-3]
    if su.endswith(".SZ"):
        return "sz" + su[:-3]
    return su.lower()


def fetch_cn_listing(max_symbols: int, r2: r2s.R2LakeClient) -> List[Dict[str, str]]:
    items: Dict[str, Dict[str, str]] = {}
    for sym, name, mkt in CORE_CN_SEEDS:
        items[sym] = {"s": sym, "n": name, "m": mkt, "ex": "SSE" if sym.endswith(".SS") else "SZSE"}

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://finance.sina.com.cn/",
    }
    pages = max(1, (int(max_symbols) + 99) // 100)

    # Source 1: Sina Finance hs_a sorted by turnover (fast, high uptime, zero key)
    try:
        for pn in range(1, pages + 1):
            resp = requests.get(
                "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
                params={"page": pn, "num": 100, "sort": "amount", "asc": 0, "node": "hs_a"},
                headers=headers,
                timeout=12,
            )
            if resp.status_code != 200:
                break
            rows = resp.json()
            if not isinstance(rows, list) or not rows:
                break
            for row in rows:
                raw_s = str(row.get("symbol") or "").lower().strip()
                name = str(row.get("name") or raw_s).strip()
                if len(raw_s) != 8 or raw_s[:2] not in ("sh", "sz"):
                    continue
                if "ST" in name.upper():
                    continue
                suffix = ".SS" if raw_s.startswith("sh") else ".SZ"
                sym = raw_s[2:] + suffix
                if sym not in items:
                    items[sym] = {
                        "s": sym,
                        "n": name[:40],
                        "m": "cn_stock",
                        "ex": "SSE" if suffix == ".SS" else "SZSE",
                    }
            if len(items) >= max_symbols:
                break
            time.sleep(0.15)
    except Exception as exc:
        print(f"  [WARN] Sina hs_a listing failed: {exc}", flush=True)

    # Source 2: Eastmoney push2delay/push2 fallback
    if len(items) < min(200, max_symbols):
        em_headers = {"User-Agent": headers["User-Agent"], "Referer": "https://quote.eastmoney.com/"}
        for em_url in ("https://push2delay.eastmoney.com/api/qt/clist/get", "https://push2.eastmoney.com/api/qt/clist/get"):
            try:
                for pn in range(1, pages + 1):
                    resp = requests.get(
                        em_url,
                        params={
                            "pn": pn,
                            "pz": 100,
                            "po": 1,
                            "np": 1,
                            "fltt": 2,
                            "invt": 2,
                            "fid": "f6",
                            "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23",
                            "fields": "f12,f13,f14,f2,f6",
                        },
                        headers=em_headers,
                        timeout=12,
                    )
                    if resp.status_code != 200:
                        break
                    diff = ((resp.json().get("data") or {}).get("diff")) or []
                    if not diff:
                        break
                    for row in diff:
                        code = str(row.get("f12") or "").strip()
                        mkt_id = row.get("f13")
                        name = str(row.get("f14") or code).strip()
                        if len(code) != 6 or not code.isdigit() or "ST" in name.upper():
                            continue
                        suffix = ".SS" if str(mkt_id) == "1" else ".SZ"
                        sym = code + suffix
                        if sym not in items:
                            items[sym] = {
                                "s": sym,
                                "n": name[:40],
                                "m": "cn_stock",
                                "ex": "SSE" if suffix == ".SS" else "SZSE",
                            }
                    if len(items) >= max_symbols:
                        break
                    time.sleep(0.15)
                if len(items) >= min(200, max_symbols):
                    break
            except Exception as exc:
                print(f"  [WARN] Eastmoney fallback ({em_url}) failed: {exc}", flush=True)

    # Source 3: Existing R2 CN catalog fallback
    if len(items) <= len(CORE_CN_SEEDS):
        prev, _ = r2.get_json("universe/cn_catalog.json")
        if isinstance(prev, list):
            for x in prev:
                su = str(x.get("s") or "").upper()
                if su and su not in items:
                    items[su] = {
                        "s": su,
                        "n": str(x.get("n") or su),
                        "m": str(x.get("m") or "cn_stock"),
                        "ex": str(x.get("ex") or ("SSE" if su.endswith(".SS") else "SZSE")),
                    }

    return list(items.values())[: max(20, int(max_symbols))]


def fetch_tencent_daily(sym: str, start_date: str, end_date: str, limit: int) -> Tuple[str, List[Dict[str, Any]]]:
    code = _to_tencent_code(sym)
    headers = {"User-Agent": "Mozilla/5.0"}
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    for attempt in range(2):
        try:
            resp = requests.get(
                url,
                params={"param": f"{code},day,{start_date},{end_date},{limit},qfq"},
                headers=headers,
                timeout=12,
            )
            if resp.status_code != 200:
                time.sleep(0.4)
                continue
            payload = (resp.json().get("data") or {}).get(code) or {}
            raw_rows = payload.get("qfqday") or payload.get("day") or []
            bars: List[Dict[str, Any]] = []
            for r in raw_rows:
                if len(r) < 6:
                    continue
                dt_str = str(r[0])[:10]
                if len(dt_str) != 10:
                    continue
                ts = int(datetime.strptime(dt_str, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
                bars.append(
                    {
                        "date": dt_str,
                        "time": ts,
                        "open": float(r[1]),
                        "close": float(r[2]),
                        "high": float(r[3]),
                        "low": float(r[4]),
                        "volume": float(r[5]) * 100.0,  # 手 -> 股
                    }
                )
            bars.sort(key=lambda b: b["time"])
            return sym, bars
        except Exception:
            time.sleep(0.4 * (attempt + 1))
    return sym, []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["backfill", "incremental"], default="incremental")
    ap.add_argument("--start", default="2024-01-02")
    ap.add_argument("--max-symbols", type=int, default=900)
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()

    r2s.load_dotenv_file(os.path.join(SCRIPT_DIR, ".env"))
    r2 = r2s.get_r2_client(SCRIPT_DIR)
    if not r2.is_configured():
        print("R2 not configured; cannot upload CN universe shards.")
        return 1

    now_utc = datetime.now(timezone.utc)
    end_date = now_utc.strftime("%Y-%m-%d")
    if args.mode == "incremental":
        start_date = (now_utc.replace(hour=0, minute=0, second=0, microsecond=0)).strftime("%Y-%m-%d")
        # Fetch trailing 20 trading days to cleanly absorb holidays/adjustments
        from datetime import timedelta
        start_date = (now_utc - timedelta(days=25)).strftime("%Y-%m-%d")
        limit = 30
    else:
        start_date = args.start[:10]
        limit = 800

    print(f"[CN Universe] mode={args.mode} start={start_date} end={end_date} max={args.max_symbols} workers={args.workers}", flush=True)
    listing = fetch_cn_listing(args.max_symbols, r2)
    print(f"[CN Universe] Listing candidates: {len(listing)}", flush=True)

    meta_by_sym = {x["s"]: x for x in listing}
    existing_cat_list, _ = r2.get_json("universe/cn_catalog.json")
    existing_cat = {str(x.get("s") or "").upper(): x for x in (existing_cat_list or [])} if isinstance(existing_cat_list, list) else {}

    by_digit: Dict[str, Dict[str, List[Dict[str, Any]]]] = defaultdict(dict)
    ok_syms = 0
    total_bars = 0

    with ThreadPoolExecutor(max_workers=max(2, min(20, args.workers))) as pool:
        futs = [pool.submit(fetch_tencent_daily, x["s"], start_date, end_date, limit) for x in listing]
        for idx, fut in enumerate(as_completed(futs), 1):
            sym, bars = fut.result()
            if bars:
                code = sym.split(".", 1)[0]
                digit = code[-1] if code and code[-1].isdigit() else "0"
                by_digit[digit][sym] = bars
                ok_syms += 1
                total_bars += len(bars)
                m = meta_by_sym.get(sym) or existing_cat.get(sym) or {"s": sym, "n": sym, "m": "cn_stock", "ex": "CN"}
                existing_cat[sym] = {
                    "s": sym,
                    "n": m.get("n") or sym,
                    "m": m.get("m") or "cn_stock",
                    "ex": m.get("ex") or "CN",
                    "c": round(float(bars[-1]["close"]), 4),
                    "dt": str(bars[-1]["date"])[:10],
                }
            if idx % 200 == 0 or idx == len(listing):
                print(f"  Progress: {idx}/{len(listing)} fetched ({ok_syms} ok, {total_bars:,} bars)", flush=True)

    for digit in sorted(by_digit.keys()):
        data_map = by_digit[digit]
        if not data_map:
            continue
        rel_key = f"universe/cn_1d/{digit}.parquet"
        existing_tbl = r2.get_parquet_table(rel_key) if args.mode == "incremental" else None
        merged_tbl = ucat.merge_shard_bars(existing_tbl, data_map)
        nbytes = r2.put_parquet_table(rel_key, merged_tbl)
        print(f"  CN Shard {digit}: {len(data_map)} syms updated, {merged_tbl.num_rows:,} total rows ({nbytes/1024:.1f} KB)", flush=True)

    catalog_out = sorted(existing_cat.values(), key=lambda x: x["s"])
    r2.put_json("universe/cn_catalog.json", catalog_out)
    stats = ucat.rebuild_unified_catalog(r2)
    print(f"[CN Universe] Done. ok_syms={ok_syms}, bars={total_bars:,}, catalog={len(catalog_out)}", flush=True)
    print(json.dumps(stats, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
