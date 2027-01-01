#!/usr/bin/env python3
"""Sync local StockDataSave CSVs and analysis JSONs into Cloudflare R2 Parquet lake."""

from __future__ import annotations

import argparse
import glob
import io
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import pyarrow as pa
import pyarrow.parquet as pq

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s

ALL_TIMEFRAMES = ("1d", "1wk", "1mo", "5m", "1m")

META_FILES = [
    ("watch_list.json", "meta/watch_list.json"),
    ("sector_map.json", "meta/sector_map.json"),
    ("data/market_info.json", "meta/market_info.json"),
    ("lower_shadow_params.json", "meta/lower_shadow_params.json"),
]

REPORT_FILES = [
    ("czsc_v1_benchmark.json", "reports/czsc_v1_benchmark.json"),
    ("czsc_v2_benchmark.json", "reports/czsc_v2_benchmark.json"),
    ("czsc_v3_benchmark.json", "reports/czsc_v3_benchmark.json"),
    ("czsc_v4_benchmark.json", "reports/czsc_v4_benchmark.json"),
    ("czsc_v5_benchmark.json", "reports/czsc_v5_benchmark.json"),
    ("czsc_v6_benchmark.json", "reports/czsc_v6_benchmark.json"),
    ("data/lower_shadow_alerts.json", "reports/lower_shadow_alerts.json"),
    ("data/strategy_eval_report.json", "reports/strategy_eval_report.json"),
]


def _upload_one_bar_csv(
    client: r2s.R2LakeClient,
    symbol: str,
    tf: str,
    csv_path: str,
    dry_run: bool,
) -> Tuple[str, str, int, int, str]:
    bars = r2s.load_bars_csv_any_tf(csv_path, tf=tf)
    if not bars:
        return symbol, tf, 0, 0, ""
    raw_pq = r2s.bars_to_parquet_bytes(bars)
    if not dry_run:
        client.put_bytes(f"bars/{tf}/{symbol}.parquet", raw_pq, content_type="application/octet-stream")
    return symbol, tf, len(bars), len(raw_pq), str(bars[-1]["date"])[:10]


def sync_lake(
    base_dir: str = SCRIPT_DIR,
    timeframes: Optional[List[str]] = None,
    symbols: Optional[List[str]] = None,
    dry_run: bool = False,
    skip_combined: bool = False,
    max_workers: int = 8,
) -> Dict[str, Any]:
    r2s.load_dotenv_file(os.path.join(base_dir, ".env"))
    client = r2s.R2LakeClient()
    if not dry_run and not client.is_configured():
        raise RuntimeError("R2 credentials missing; configure .env or environment variables first.")

    tfs = [t for t in (timeframes or list(ALL_TIMEFRAMES)) if t in ALL_TIMEFRAMES]
    sym_filter = set(s.strip() for s in symbols) if symbols else None
    data_dir = os.path.join(base_dir, "data")

    tasks: List[Tuple[str, str, str]] = []
    for tf in tfs:
        pattern = os.path.join(data_dir, f"*_{tf}.csv")
        suffix = f"_{tf}.csv"
        for path in sorted(glob.glob(pattern)):
            fname = os.path.basename(path)
            sym = fname[: -len(suffix)]
            if sym_filter and sym not in sym_filter:
                continue
            tasks.append((sym, tf, path))

    tf_stats: Dict[str, Dict[str, Any]] = {tf: {"files": 0, "rows": 0, "parquet_bytes": 0} for tf in tfs}
    latest_daily_date = ""
    total_bar_bytes = 0
    errors: List[str] = []

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {
            ex.submit(_upload_one_bar_csv, client, sym, tf, path, dry_run): (sym, tf)
            for sym, tf, path in tasks
        }
        for fut in as_completed(futs):
            sym, tf = futs[fut]
            try:
                _s, _t, nrows, nbytes, last_dt = fut.result()
                if nrows > 0:
                    tf_stats[tf]["files"] += 1
                    tf_stats[tf]["rows"] += nrows
                    tf_stats[tf]["parquet_bytes"] += nbytes
                    total_bar_bytes += nbytes
                    if tf == "1d" and last_dt > latest_daily_date:
                        latest_daily_date = last_dt
            except Exception as exc:
                errors.append(f"{sym}_{tf}: {type(exc).__name__}: {exc}")

    if errors:
        raise RuntimeError(f"R2 bar upload errors ({len(errors)}): {errors[:5]}")

    # Build combined daily Parquet table for fast analytics/DuckDB scans
    combined_1d_bytes = 0
    combined_1d_rows = 0
    if not skip_combined and "1d" in tfs and not sym_filter:
        all_sym: List[str] = []
        all_dt: List[str] = []
        all_ts: List[int] = []
        all_o: List[float] = []
        all_h: List[float] = []
        all_l: List[float] = []
        all_c: List[float] = []
        all_v: List[float] = []
        for path in sorted(glob.glob(os.path.join(data_dir, "*_1d.csv"))):
            sym = os.path.basename(path)[: -len("_1d.csv")]
            bars = r2s.load_bars_csv_any_tf(path, tf="1d")
            if not bars:
                continue
            n = len(bars)
            all_sym.extend([sym] * n)
            all_dt.extend(str(b["date"]) for b in bars)
            all_ts.extend(int(b["time"]) for b in bars)
            all_o.extend(float(b["open"]) for b in bars)
            all_h.extend(float(b["high"]) for b in bars)
            all_l.extend(float(b["low"]) for b in bars)
            all_c.extend(float(b["close"]) for b in bars)
            all_v.extend(float(b.get("volume", 0.0)) for b in bars)

        if all_ts:
            table = pa.table(
                {
                    "symbol": pa.array(all_sym, type=pa.string()),
                    "date": pa.array(all_dt, type=pa.string()),
                    "time": pa.array(all_ts, type=pa.int64()),
                    "open": pa.array(all_o, type=pa.float64()),
                    "high": pa.array(all_h, type=pa.float64()),
                    "low": pa.array(all_l, type=pa.float64()),
                    "close": pa.array(all_c, type=pa.float64()),
                    "volume": pa.array(all_v, type=pa.float64()),
                },
                schema=r2s.BAR_WITH_SYMBOL_SCHEMA,
            )
            buf = io.BytesIO()
            pq.write_table(table, buf, compression="zstd")
            raw_comb = buf.getvalue()
            combined_1d_bytes = len(raw_comb)
            combined_1d_rows = len(all_ts)
            if not dry_run:
                client.put_bytes("bars/1d_all.parquet", raw_comb, content_type="application/octet-stream")

    # Upload metadata & report JSONs
    json_uploaded = 0
    json_bytes = 0
    for local_rel, r2_rel in META_FILES + REPORT_FILES:
        lpath = os.path.join(base_dir, local_rel)
        if not os.path.isfile(lpath):
            continue
        with open(lpath, "rb") as f:
            raw = f.read()
        # sanity parse JSON
        json.loads(raw.decode("utf-8"))
        if not dry_run:
            client.put_bytes(r2_rel, raw, content_type="application/json; charset=utf-8")
        json_uploaded += 1
        json_bytes += len(raw)

    total_files = sum(v["files"] for v in tf_stats.values()) + (1 if combined_1d_bytes else 0) + json_uploaded + 1
    manifest = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "bucket": client.bucket,
        "prefix": client.prefix,
        "latest_daily_date": latest_daily_date,
        "timeframes": tf_stats,
        "combined_1d_rows": combined_1d_rows,
        "combined_1d_mb": round(combined_1d_bytes / (1024 * 1024), 2),
        "total_parquet_mb": round((total_bar_bytes + combined_1d_bytes) / (1024 * 1024), 2),
        "json_files": json_uploaded,
        "json_mb": round(json_bytes / (1024 * 1024), 2),
        "total_quant_files": total_files,
        "dry_run": dry_run,
    }
    if not dry_run:
        client.put_json("reports/manifest.json", manifest)
        client.invalidate()

    print(
        f"[R2 SYNC] bucket={client.bucket} prefix={client.prefix}/ "
        f"files={total_files} parquet={manifest['total_parquet_mb']} MB "
        f"combined_1d={manifest['combined_1d_mb']} MB ({combined_1d_rows} rows) "
        f"json={manifest['json_mb']} MB ({json_uploaded} files) latest={latest_daily_date}"
    )
    for tf, st in tf_stats.items():
        print(f"  {tf:4s}: {st['files']:3d} files, {st['rows']:7d} rows, {st['parquet_bytes']/(1024*1024):6.2f} MB")
    return manifest


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Sync StockDataSave CSV/JSON files to Cloudflare R2 Parquet lake.")
    ap.add_argument("--timeframes", nargs="+", default=None, help="Subset of timeframes (1d 1wk 1mo 5m 1m)")
    ap.add_argument("--symbols", nargs="+", default=None, help="Subset of symbols")
    ap.add_argument("--dry-run", action="store_true", help="Convert locally without uploading")
    ap.add_argument("--skip-combined", action="store_true", help="Skip bars/1d_all.parquet build")
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    sync_lake(
        base_dir=SCRIPT_DIR,
        timeframes=args.timeframes,
        symbols=args.symbols,
        dry_run=args.dry_run,
        skip_combined=args.skip_combined,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
