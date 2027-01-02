#!/usr/bin/env python3
"""FINRA Reg SHO daily short-sale volume collector (3-year backfill + incremental)."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from statistics import mean, pstdev
from typing import Any, Dict, List, Optional, Set, Tuple

import pyarrow as pa
import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s

FINRA_SHORT_SCHEMA = pa.schema(
    [
        ("date", pa.string()),
        ("symbol", pa.string()),
        ("short_volume", pa.float64()),
        ("short_exempt_volume", pa.float64()),
        ("total_volume", pa.float64()),
        ("short_ratio_pct", pa.float64()),
        ("short_exempt_ratio_pct", pa.float64()),
        ("short_ratio_z20", pa.float64()),
    ]
)

HEADERS = {"User-Agent": "StockDataSaveQuantResearch/1.0"}


def _get_proxies() -> Optional[Dict[str, str]]:
    hp = (os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or os.environ.get("R2_PROXY") or "").strip()
    return {"http": hp, "https": hp} if hp else None


def parse_finra_regsho_text(raw_text: str, universe: Set[str]) -> List[Dict[str, Any]]:
    """Parse FINRA pipe-delimited CNMSshvol text into canonical float rows."""
    out: List[Dict[str, Any]] = []
    lines = raw_text.splitlines()
    if len(lines) < 2:
        return out
    for line in lines[1:]:
        parts = line.split("|")
        if len(parts) < 5:
            continue
        raw_dt = parts[0].strip()
        sym = parts[1].strip().upper()
        if sym not in universe or len(raw_dt) != 8 or not raw_dt.isdigit():
            continue
        try:
            sv = float(parts[2])
            sev = float(parts[3])
            tv = float(parts[4])
        except ValueError:
            continue
        if tv <= 0 or math.isnan(sv) or math.isnan(tv):
            continue
        dt_iso = f"{raw_dt[:4]}-{raw_dt[4:6]}-{raw_dt[6:8]}"
        out.append(
            {
                "date": dt_iso,
                "symbol": sym,
                "short_volume": sv,
                "short_exempt_volume": sev,
                "total_volume": tv,
                "short_ratio_pct": round(sv / tv * 100.0, 4),
                "short_exempt_ratio_pct": round(sev / tv * 100.0, 4),
                "short_ratio_z20": None,
            }
        )
    return out


def compute_short_zscores(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Compute strictly causal trailing 20-day Z-score of short_ratio_pct per symbol."""
    by_sym: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_sym[str(r["symbol"]).upper()].append(r)

    out: List[Dict[str, Any]] = []
    for sym in sorted(by_sym.keys()):
        srows = sorted(by_sym[sym], key=lambda x: str(x["date"]))
        ratios = [float(x["short_ratio_pct"]) for x in srows]
        for i, r in enumerate(srows):
            if i >= 19:
                win = ratios[i - 19 : i + 1]
                mu = mean(win)
                sd = pstdev(win)
                r["short_ratio_z20"] = round((ratios[i] - mu) / sd, 4) if sd > 1e-6 else 0.0
            else:
                r["short_ratio_z20"] = None
            out.append(r)
    return out


def _fetch_one_day(dt_obj: date, universe: Set[str], proxies: Optional[Dict[str, str]]) -> List[Dict[str, Any]]:
    ymd = dt_obj.strftime("%Y%m%d")
    url = f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{ymd}.txt"
    for attempt in range(2):
        try:
            r = requests.get(url, headers=HEADERS, proxies=proxies, timeout=12)
            if r.status_code == 200:
                return parse_finra_regsho_text(r.text, universe)
            if r.status_code in (403, 404):
                return []
            time.sleep(0.6 * (attempt + 1))
        except requests.RequestException:
            time.sleep(0.6 * (attempt + 1))
    return []


def sync_finra_short(
    base_dir: str = SCRIPT_DIR,
    years: int = 3,
    days: int = 0,
    max_workers: int = 10,
    dry_run: bool = False,
) -> Dict[str, Any]:
    r2s.load_dotenv_file(os.path.join(base_dir, ".env"))
    client = r2s.R2LakeClient()
    if not dry_run and not client.is_configured():
        raise RuntimeError("R2 credentials missing; configure .env or environment variables.")

    wl, _ = client.get_json("meta/watch_list.json", os.path.join(base_dir, "watch_list.json"))
    universe = set(str(s).strip().upper() for s in (list((wl or {}).get("stocks", [])) + list((wl or {}).get("etfs", []))))

    existing_rows: List[Dict[str, Any]] = []
    if client.is_configured():
        existing_rows, _ = client.get_parquet_rows("short_volume/finra_daily.parquet", use_cache=False)

    existing_map: Dict[Tuple[str, str], Dict[str, Any]] = {
        (str(r["date"])[:10], str(r["symbol"]).upper()): r for r in existing_rows
    }
    existing_dates = {k[0] for k in existing_map.keys()}

    today = date.today()
    if days > 0:
        start_dt = today - timedelta(days=days)
    else:
        floor_dt = date(2024, 1, 1)
        start_dt = max(floor_dt, today - timedelta(days=years * 365))

    candidates: List[date] = []
    cur = start_dt
    while cur <= today:
        if cur.weekday() < 5:
            iso = cur.strftime("%Y-%m-%d")
            # Always re-check last 5 days in case FINRA revises recent files; skip older cached dates
            if iso not in existing_dates or (today - cur).days <= 5:
                candidates.append(cur)
        cur += timedelta(days=1)

    print(
        f"[FINRA Short] universe={len(universe)} existing_rows={len(existing_rows)} "
        f"existing_dates={len(existing_dates)} dates_to_fetch={len(candidates)} ({start_dt}..{today})",
        flush=True,
    )

    proxies = _get_proxies()
    fetched_rows = 0
    fetched_days = 0
    if candidates:
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futs = {ex.submit(_fetch_one_day, d, universe, proxies): d for d in candidates}
            for idx, fut in enumerate(as_completed(futs), 1):
                day_rows = fut.result()
                if day_rows:
                    fetched_days += 1
                    fetched_rows += len(day_rows)
                    for r in day_rows:
                        existing_map[(r["date"], r["symbol"])] = r
                if idx % 100 == 0 or idx == len(candidates):
                    print(f"  [FINRA] progress {idx}/{len(candidates)} days_ok={fetched_days} new_rows={fetched_rows}", flush=True)

    all_rows = compute_short_zscores(list(existing_map.values()))
    latest_by_sym: Dict[str, Dict[str, Any]] = {}
    latest_dt = ""
    for r in all_rows:
        sym = str(r["symbol"]).upper()
        dt = str(r["date"])[:10]
        if dt > latest_dt:
            latest_dt = dt
        if sym not in latest_by_sym or dt >= str(latest_by_sym[sym]["date"]):
            latest_by_sym[sym] = r

    spikes = [r for r in latest_by_sym.values() if r.get("short_ratio_z20") is not None]
    spikes.sort(key=lambda x: float(x["short_ratio_z20"]), reverse=True)

    summary = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "latest_date": latest_dt,
        "total_rows": len(all_rows),
        "symbols_count": len(latest_by_sym),
        "fetched_days": fetched_days,
        "symbols": latest_by_sym,
        "top_short_spikes": spikes[:15],
    }

    if not dry_run and all_rows:
        tbl = pa.table(
            {f.name: pa.array([r.get(f.name) for r in all_rows], type=f.type) for f in FINRA_SHORT_SCHEMA},
            schema=FINRA_SHORT_SCHEMA,
        )
        pq_bytes = client.put_parquet_table("short_volume/finra_daily.parquet", tbl)
        raw_json = json.dumps(summary, ensure_ascii=False, allow_nan=False).encode("utf-8")
        client.put_bytes("short_volume/latest_short.json", raw_json, content_type="application/json; charset=utf-8")
        print(f"[FINRA Short Done] rows={len(all_rows)} syms={len(latest_by_sym)} latest={latest_dt} size={pq_bytes/1024:.1f} KB", flush=True)
    else:
        print(f"[FINRA Short DryRun] rows={len(all_rows)} syms={len(latest_by_sym)} latest={latest_dt}", flush=True)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch FINRA Reg SHO daily short volume to R2.")
    parser.add_argument("--base-dir", default=SCRIPT_DIR)
    parser.add_argument("--years", type=int, default=3)
    parser.add_argument("--days", type=int, default=0)
    parser.add_argument("--max-workers", type=int, default=10)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    sync_finra_short(
        base_dir=args.base_dir,
        years=args.years,
        days=args.days,
        max_workers=args.max_workers,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
