#!/usr/bin/env python3
"""DoltHub `post-no-preference/options` ($0 public SQL API) probe & backfill scaffold.

Always run `--probe-only` first to verify exact schema, date freshness, sampling
cadence (daily vs weekly), field completeness (IV/Greeks vs Volume/OI), and
coverage across the 65 US stocks + ETFs in `watch_list.json`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DOLTHUB_SQL_URL = "https://www.dolthub.com/api/v1alpha1/post-no-preference/options/master"
BENCHMARK_SYMBOLS = ["SPY", "QQQ", "NVDA", "AAPL", "TSLA", "PLTR"]


def _get_proxies() -> Optional[Dict[str, str]]:
    hp = (os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or "").strip()
    return {"http": hp, "https": hp} if hp else None


def _dolt_sql(query: str, timeout: int = 45, max_retries: int = 4) -> Dict[str, Any]:
    proxies = _get_proxies()
    headers = {"User-Agent": "StockDataSave-QuantProbe/1.0"}
    last_err: Optional[str] = None
    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.get(
                DOLTHUB_SQL_URL,
                params={"q": query},
                headers=headers,
                proxies=proxies,
                timeout=timeout,
            )
            if resp.status_code == 200:
                payload = resp.json()
                status = str(payload.get("query_execution_status") or "")
                if status.lower() == "success":
                    return payload
                msg = str(payload.get("query_execution_message") or status)
                last_err = f"SQL status={status}: {msg}"
                if "timeout" in msg.lower() or "rate" in msg.lower() or "busy" in msg.lower():
                    time.sleep(2 ** attempt)
                    continue
                return {"error": last_err, "payload": payload, "rows": []}
            if resp.status_code in (429, 500, 502, 503, 504):
                last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
                time.sleep(2 ** attempt)
                continue
            return {"error": f"HTTP {resp.status_code}: {resp.text[:300]}", "rows": []}
        except requests.RequestException as exc:
            last_err = str(exc)
            if attempt < max_retries:
                time.sleep(2 ** attempt)
                continue
    return {"error": last_err or "unknown error", "rows": []}


def _load_us_targets(base_dir: str) -> List[str]:
    wl_path = os.path.join(base_dir, "watch_list.json")
    if not os.path.exists(wl_path):
        return list(BENCHMARK_SYMBOLS)
    with open(wl_path, "r", encoding="utf-8") as f:
        wl = json.load(f)
    stocks = [str(s).strip().upper() for s in (wl.get("stocks") or []) if str(s).strip()]
    etfs = [str(s).strip().upper() for s in (wl.get("etfs") or []) if str(s).strip()]
    return list(dict.fromkeys(stocks + etfs))


def _sql_list(symbols: List[str]) -> str:
    return ",".join("'" + s.replace("'", "") + "'" for s in symbols)


def _chunked(items: List[str], size: int) -> List[List[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _extract_columns_from_ddl(ddl: str) -> List[str]:
    cols: List[str] = []
    for line in ddl.splitlines():
        s = line.strip()
        if s.startswith("`"):
            name = s.split("`", 2)[1]
            if name:
                cols.append(name)
    return cols


def run_probe(base_dir: str) -> int:
    print(f"[DoltHub Probe] start={datetime.now(timezone.utc).isoformat()} url={DOLTHUB_SQL_URL}", flush=True)

    # 1. Repo metadata (last commit / update check)
    try:
        meta_resp = requests.get(
            "https://www.dolthub.com/api/v1alpha1/post-no-preference/options",
            headers={"User-Agent": "StockDataSave-QuantProbe/1.0"},
            proxies=_get_proxies(),
            timeout=20,
        )
        print(f"\n=== 0. REPO METADATA (HTTP {meta_resp.status_code}) ===", flush=True)
        if meta_resp.status_code == 200:
            meta = meta_resp.json()
            for k in ("repository_owner", "repository_name", "default_branch", "visibility", "description", "updated_at"):
                if k in meta:
                    print(f"  {k}: {meta.get(k)}", flush=True)
    except Exception as exc:
        print(f"  metadata err: {exc}", flush=True)

    # 2. SHOW TABLES
    print("\n=== 1. SHOW TABLES ===", flush=True)
    r_tables = _dolt_sql("SHOW TABLES", timeout=30)
    if r_tables.get("error"):
        print(f"  ERROR: {r_tables['error']}", flush=True)
        return 1
    tables = [list(row.values())[0] for row in (r_tables.get("rows") or []) if row]
    print(f"  tables: {tables}", flush=True)

    # 3. SHOW CREATE TABLE
    ddl_map: Dict[str, str] = {}
    cols_map: Dict[str, List[str]] = {}
    for tbl in ("option_chain", "volatility_history"):
        print(f"\n=== 2. SHOW CREATE TABLE {tbl} ===", flush=True)
        if tbl not in tables:
            print(f"  MISSING table {tbl}", flush=True)
            continue
        res = _dolt_sql(f"SHOW CREATE TABLE {tbl}", timeout=30)
        if res.get("error"):
            print(f"  ERROR: {res['error']}", flush=True)
            continue
        rows = res.get("rows") or []
        ddl = str((rows[0].get("Create Table") if rows else "") or "")
        ddl_map[tbl] = ddl
        cols_map[tbl] = _extract_columns_from_ddl(ddl)
        print(ddl, flush=True)
        print(f"  parsed_columns ({len(cols_map[tbl])}): {cols_map[tbl]}", flush=True)

    # 4. Sample recent rows
    print("\n=== 3. SAMPLE RECENT ROWS (AAPL) ===", flush=True)
    vh_sample = _dolt_sql("SELECT * FROM volatility_history WHERE act_symbol='AAPL' ORDER BY date DESC LIMIT 3", timeout=45)
    print("  volatility_history sample:", flush=True)
    if vh_sample.get("error"):
        print(f"    ERROR: {vh_sample['error']}", flush=True)
    else:
        for row in vh_sample.get("rows") or []:
            print(f"    {row}", flush=True)

    oc_sample = _dolt_sql("SELECT * FROM option_chain WHERE act_symbol='AAPL' AND date >= '2026-01-01' ORDER BY date DESC LIMIT 3", timeout=45)
    if oc_sample.get("error") or not (oc_sample.get("rows") or []):
        # Fallback if date filter was empty (e.g. stale DB)
        oc_sample_fb = _dolt_sql("SELECT * FROM option_chain WHERE act_symbol='AAPL' ORDER BY date DESC LIMIT 3", timeout=45)
        if oc_sample_fb.get("rows"):
            oc_sample = oc_sample_fb
    print("  option_chain sample:", flush=True)
    if oc_sample.get("error"):
        print(f"    ERROR: {oc_sample['error']}", flush=True)
    else:
        for row in oc_sample.get("rows") or []:
            print(f"    {row}", flush=True)

    # 5. Benchmark symbol per-year stats (2024, 2025, 2026)
    print("\n=== 4. BENCHMARK PER-YEAR STATS (2024-2026) ===", flush=True)
    vh_bench_days_per_yr: List[int] = []
    oc_bench_days_per_yr: List[int] = []
    for sym in BENCHMARK_SYMBOLS:
        q_vh = (
            f"SELECT YEAR(date) AS yr, MIN(date) AS min_dt, MAX(date) AS max_dt, COUNT(DISTINCT date) AS days "
            f"FROM volatility_history WHERE act_symbol = '{sym}' AND date >= '2024-01-01' "
            f"GROUP BY YEAR(date) ORDER BY yr"
        )
        rv = _dolt_sql(q_vh, timeout=45)
        print(f"  [VH] {sym}: {rv.get('error') or rv.get('rows')}", flush=True)
        for row in rv.get("rows") or []:
            try:
                vh_bench_days_per_yr.append(int(row.get("days") or 0))
            except (TypeError, ValueError):
                pass

        q_oc = (
            f"SELECT YEAR(date) AS yr, MIN(date) AS min_dt, MAX(date) AS max_dt, "
            f"COUNT(DISTINCT date) AS days, COUNT(*) AS rows_cnt "
            f"FROM option_chain WHERE act_symbol = '{sym}' AND date >= '2024-01-01' "
            f"GROUP BY YEAR(date) ORDER BY yr"
        )
        ro = _dolt_sql(q_oc, timeout=45)
        print(f"  [OC] {sym}: {ro.get('error') or ro.get('rows')}", flush=True)
        for row in ro.get("rows") or []:
            try:
                oc_bench_days_per_yr.append(int(row.get("days") or 0))
            except (TypeError, ValueError):
                pass

    # 6. Full 65-symbol US coverage check
    targets = _load_us_targets(base_dir)
    print(f"\n=== 5. WATCHLIST COVERAGE ({len(targets)} US stocks + ETFs) ===", flush=True)

    vh_cov: Dict[str, Dict[str, Any]] = {}
    q_vh_all = (
        f"SELECT act_symbol, MIN(date) AS min_dt, MAX(date) AS max_dt, COUNT(*) AS days "
        f"FROM volatility_history WHERE act_symbol IN ({_sql_list(targets)}) AND date >= '2024-01-01' "
        f"GROUP BY act_symbol"
    )
    rv_all = _dolt_sql(q_vh_all, timeout=45)
    if rv_all.get("error"):
        print(f"  [VH] single IN query failed ({rv_all['error']}), retrying in chunks of 13...", flush=True)
        for chunk in _chunked(targets, 13):
            qc = (
                f"SELECT act_symbol, MIN(date) AS min_dt, MAX(date) AS max_dt, COUNT(*) AS days "
                f"FROM volatility_history WHERE act_symbol IN ({_sql_list(chunk)}) AND date >= '2024-01-01' "
                f"GROUP BY act_symbol"
            )
            rc = _dolt_sql(qc, timeout=45)
            for row in rc.get("rows") or []:
                vh_cov[str(row.get("act_symbol")).upper()] = row
    else:
        for row in rv_all.get("rows") or []:
            vh_cov[str(row.get("act_symbol")).upper()] = row

    vh_missing = [s for s in targets if s not in vh_cov]
    vh_max_dates = sorted(str(v.get("max_dt") or "") for v in vh_cov.values() if v.get("max_dt"))
    vh_min_dates = sorted(str(v.get("min_dt") or "") for v in vh_cov.values() if v.get("min_dt"))
    print(
        f"  [VH 2024+] covered={len(vh_cov)}/{len(targets)} "
        f"min_dt={vh_min_dates[0] if vh_min_dates else 'NONE'} "
        f"max_dt={vh_max_dates[-1] if vh_max_dates else 'NONE'} "
        f"missing={vh_missing}",
        flush=True,
    )

    oc_cov: Dict[str, Dict[str, Any]] = {}
    q_oc_all = (
        f"SELECT act_symbol, MIN(date) AS min_dt, MAX(date) AS max_dt, COUNT(DISTINCT date) AS days "
        f"FROM option_chain WHERE act_symbol IN ({_sql_list(targets)}) AND date >= '2026-01-01' "
        f"GROUP BY act_symbol"
    )
    ro_all = _dolt_sql(q_oc_all, timeout=45)
    if ro_all.get("error"):
        print(f"  [OC 2026+] single IN query failed ({ro_all['error']}), retrying in chunks of 10...", flush=True)
        for chunk in _chunked(targets, 10):
            qc = (
                f"SELECT act_symbol, MIN(date) AS min_dt, MAX(date) AS max_dt, COUNT(DISTINCT date) AS days "
                f"FROM option_chain WHERE act_symbol IN ({_sql_list(chunk)}) AND date >= '2026-01-01' "
                f"GROUP BY act_symbol"
            )
            rc = _dolt_sql(qc, timeout=45)
            if rc.get("error"):
                print(f"    chunk {chunk[:3]}.. err: {rc['error']}", flush=True)
            for row in rc.get("rows") or []:
                oc_cov[str(row.get("act_symbol")).upper()] = row
    else:
        for row in ro_all.get("rows") or []:
            oc_cov[str(row.get("act_symbol")).upper()] = row

    oc_missing = [s for s in targets if s not in oc_cov]
    oc_max_dates = sorted(str(v.get("max_dt") or "") for v in oc_cov.values() if v.get("max_dt"))
    oc_min_dates = sorted(str(v.get("min_dt") or "") for v in oc_cov.values() if v.get("min_dt"))
    print(
        f"  [OC 2026+] covered={len(oc_cov)}/{len(targets)} "
        f"min_dt={oc_min_dates[0] if oc_min_dates else 'NONE'} "
        f"max_dt={oc_max_dates[-1] if oc_max_dates else 'NONE'} "
        f"missing={oc_missing}",
        flush=True,
    )

    # 7. Structured Verdict
    oc_cols_lc = {c.lower() for c in cols_map.get("option_chain", [])}
    has_bid_ask = {"bid", "ask"}.issubset(oc_cols_lc)
    has_iv_vol_col = "vol" in oc_cols_lc or "iv" in oc_cols_lc or "implied_volatility" in oc_cols_lc
    has_greeks = {"delta", "gamma", "theta", "vega"}.issubset(oc_cols_lc)
    has_volume = "volume" in oc_cols_lc or "trade_volume" in oc_cols_lc
    has_oi = "open_interest" in oc_cols_lc or "oi" in oc_cols_lc

    avg_vh_days = (sum(vh_bench_days_per_yr) / len(vh_bench_days_per_yr)) if vh_bench_days_per_yr else 0.0
    avg_oc_days = (sum(oc_bench_days_per_yr) / len(oc_bench_days_per_yr)) if oc_bench_days_per_yr else 0.0

    print("\n=== 6. VERDICT ===", flush=True)
    print(f"  option_chain cols: bid/ask={has_bid_ask} iv/vol_col={has_iv_vol_col} greeks={has_greeks} volume={has_volume} open_interest={has_oi}", flush=True)
    print(f"  volatility_history: covered={len(vh_cov)}/{len(targets)} avg_days_per_yr={avg_vh_days:.1f} max_dt={vh_max_dates[-1] if vh_max_dates else 'NONE'}", flush=True)
    print(f"  option_chain:       covered={len(oc_cov)}/{len(targets)} avg_days_per_yr={avg_oc_days:.1f} max_dt={oc_max_dates[-1] if oc_max_dates else 'NONE'}", flush=True)
    full_pass = (
        len(oc_cov) >= int(len(targets) * 0.8)
        and avg_oc_days >= 180
        and has_bid_ask
        and has_greeks
        and has_volume
        and has_oi
    )
    if full_pass:
        print("  STATUS: FULL_PASS (daily 3Y option_chain with IV/Greeks/Volume/OI)", flush=True)
    elif len(oc_cov) > 0 and has_bid_ask and has_greeks:
        reasons = []
        if avg_oc_days < 180:
            reasons.append(f"non-daily_cadence({avg_oc_days:.1f}_days/yr)")
        if not has_volume:
            reasons.append("missing_volume")
        if not has_oi:
            reasons.append("missing_open_interest")
        if len(oc_cov) < int(len(targets) * 0.8):
            reasons.append(f"low_coverage({len(oc_cov)}/{len(targets)})")
        print(f"  STATUS: PARTIAL ({', '.join(reasons)})", flush=True)
    else:
        print("  STATUS: FAIL (missing core option_chain fields or coverage)", flush=True)

    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Probe or backfill DoltHub post-no-preference/options.")
    parser.add_argument("--base-dir", default=SCRIPT_DIR)
    parser.add_argument("--probe-only", action="store_true", help="Run $0 read-only schema/coverage probe (default)")
    parser.add_argument("--execute", action="store_true", help="Placeholder until probe schema is verified")
    args = parser.parse_args()

    if args.execute:
        raise RuntimeError(
            "Backfill --execute is intentionally gated until --probe-only verifies the live DoltHub "
            "option_chain / volatility_history schema, cadence, and Volume/OI availability."
        )

    rc = run_probe(args.base_dir)
    raise SystemExit(rc)


if __name__ == "__main__":
    main()
