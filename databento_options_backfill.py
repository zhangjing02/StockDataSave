#!/usr/bin/env python3
"""Databento OPRA.PILLAR 3-year historical options backfill into R2 Parquet lake.

Defaults strictly to `--estimate-only` (calls `metadata.get_cost()`, spends $0.00).
Passing `--execute` enforces `--max-cost-usd` hard fuse before downloading anything.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s
import options_fetcher as opt

DEFAULT_SYMBOLS = "SPY,QQQ,NVDA,AAPL,TSLA,MSFT,META,AMZN,AMD,PLTR"
DEFAULT_SCHEMAS = ("ohlcv-1d", "statistics")


def _check_cost_fuse(total_cost: float, max_cost_usd: float) -> None:
    if total_cost > max_cost_usd:
        raise RuntimeError(
            f"COST FUSE TRIPPED: estimated ${total_cost:.2f} exceeds --max-cost-usd=${max_cost_usd:.2f}. "
            "Reduce --symbols or date range before retrying."
        )


def _load_databento_client(api_key: str):
    try:
        import databento as db
    except ImportError as exc:
        raise RuntimeError("databento SDK not installed. Run: pip install databento") from exc
    return db.Historical(api_key)


def estimate_costs(client: Any, symbols: List[str], start: str, end: str, schemas: Tuple[str, ...]) -> Tuple[float, List[Dict[str, Any]]]:
    breakdown: List[Dict[str, Any]] = []
    total = 0.0
    for sym in symbols:
        parent_sym = f"{sym}.OPT"
        for schema in schemas:
            try:
                cost = float(
                    client.metadata.get_cost(
                        dataset="OPRA.PILLAR",
                        symbols=[parent_sym],
                        stype_in="parent",
                        schema=schema,
                        start=start,
                        end=end,
                    )
                )
            except Exception as exc:
                print(f"  [WARN] get_cost failed for {parent_sym} {schema}: {exc}", flush=True)
                cost = -1.0
            if cost >= 0:
                total += cost
            breakdown.append({"symbol": sym, "schema": schema, "cost_usd": round(cost, 4)})
            print(f"  {sym:<6} | {schema:<10} | ${cost:.4f}" if cost >= 0 else f"  {sym:<6} | {schema:<10} | ERROR", flush=True)
    return round(total, 4), breakdown


def _backfill_symbol(
    db_client: Any,
    r2_client: r2s.R2LakeClient,
    sym: str,
    start: str,
    end: str,
    spot_by_dt: Dict[str, float],
    risk_free: float,
) -> int:
    parent = f"{sym}.OPT"
    print(f"[Backfill] Downloading {parent} ({start}..{end})...", flush=True)

    # 1. Fetch EOD option bars (ohlcv-1d)
    bars_df = db_client.timeseries.get_range(
        dataset="OPRA.PILLAR",
        symbols=[parent],
        stype_in="parent",
        schema="ohlcv-1d",
        start=start,
        end=end,
    ).to_df().reset_index()

    if bars_df.empty:
        print(f"  {sym}: 0 ohlcv-1d rows", flush=True)
        return 0

    # 2. Fetch daily statistics (includes open interest updates where stat_type == 9)
    oi_map: Dict[Tuple[str, str], int] = {}
    try:
        stats_df = db_client.timeseries.get_range(
            dataset="OPRA.PILLAR",
            symbols=[parent],
            stype_in="parent",
            schema="statistics",
            start=start,
            end=end,
        ).to_df().reset_index()
        if not stats_df.empty and "stat_type" in stats_df.columns:
            oi_rows = stats_df[stats_df["stat_type"] == 9]
            for rec in oi_rows.to_dict(orient="records"):
                dt_s = str(rec.get("ts_event") or "")[:10]
                csym = str(rec.get("symbol") or "").replace(" ", "").strip()
                qty = opt._si(rec.get("quantity"))
                if dt_s and csym and qty >= 0:
                    oi_map[(dt_s, csym)] = qty
    except Exception as exc:
        print(f"  [WARN] {sym} statistics skipped: {exc}", flush=True)

    # Group by trading date
    by_dt: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for rec in bars_df.to_dict(orient="records"):
        dt_s = str(rec.get("ts_event") or "")[:10]
        raw_csym = str(rec.get("symbol") or "").replace(" ", "").strip()
        parsed = opt.parse_occ_symbol(raw_csym)
        if not parsed or not dt_s:
            continue
        exp, opt_type, strike = parsed
        spot = spot_by_dt.get(dt_s)
        close_px = opt._sf(rec.get("close")) or 0.0
        vol = opt._si(rec.get("volume"))
        oi = oi_map.get((dt_s, raw_csym), 0)
        dte_val = opt._dte(exp, date.fromisoformat(dt_s))
        iv = None
        d = g = th = vg = rh = None
        if spot and spot > 0 and close_px > 0 and dte_val >= 1:
            iv = opt.solve_bs_iv(close_px, spot, strike, dte_val / 365.0, risk_free, opt_type)
            if iv is not None:
                d, g, th, vg, rh = opt.bs_greeks(spot, strike, dte_val / 365.0, risk_free, iv, opt_type)

        by_dt[dt_s].append(
            {
                "dt": dt_s,
                "snapshot_mode": "databento_eod",
                "underlying": sym,
                "contract_symbol": raw_csym,
                "expiration": exp,
                "dte": dte_val,
                "option_type": opt_type,
                "strike": float(strike),
                "spot": round(spot, 4) if spot else None,
                "bid": round(close_px, 4),
                "ask": round(close_px, 4),
                "bid_size": 0,
                "ask_size": 0,
                "mid": round(close_px, 4),
                "last_price": round(close_px, 4),
                "last_size": 0,
                "close_price": round(close_px, 4),
                "spread_pct": 0.0,
                "volume": vol,
                "trade_count": 0,
                "open_interest": oi,
                "open_interest_date": dt_s,
                "notional_vol": round(vol * close_px * 100.0, 2),
                "iv": iv,
                "delta": d,
                "gamma": g,
                "theta": th,
                "vega": vg,
                "rho": rh,
                "prev_oi": None,
                "delta_oi": None,
                "prev_iv": None,
                "delta_iv": None,
                "vol_oi_ratio": None,
                "unusual_score": 0.0,
                "source": "databento",
            }
        )

    # Sort dates, diff T vs T-1, upload chains + upsert summaries
    prev_rows: List[Dict[str, Any]] = []
    sum_key = f"options/summary/{sym}.parquet"
    existing_sums, _ = r2_client.get_parquet_rows(sum_key, use_cache=False)
    sum_by_dt = {str(r["dt"])[:10]: r for r in existing_sums if r.get("dt")}

    sorted_dts = sorted(by_dt.keys())
    upload_items: List[Tuple[str, Any]] = []
    for dt_s in sorted_dts:
        day_rows = by_dt[dt_s]
        opt.enrich_changes(day_rows, prev_rows)
        upload_items.append((dt_s, opt.rows_to_chain_table(day_rows)))
        sum_by_dt[dt_s] = opt.compute_symbol_summary(day_rows, dt_s, sym, "databento_eod")
        prev_rows = day_rows

    if upload_items:
        def _upload_one(item: Tuple[str, Any]) -> None:
            dt_key, table = item
            r2_client.put_parquet_table(f"options/chains/dt={dt_key}/{sym}.parquet", table)

        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_upload_one, item) for item in upload_items]
            for fut in as_completed(futs):
                fut.result()

    merged_sums = [sum_by_dt[d] for d in sorted(sum_by_dt.keys())]
    r2_client.put_parquet_table(sum_key, opt.rows_to_summary_table(merged_sums))
    print(f"  {sym}: uploaded {len(sorted_dts)} historical option chain days.", flush=True)
    return len(sorted_dts)


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill 3-year Databento OPRA.PILLAR options into R2.")
    parser.add_argument("--base-dir", default=SCRIPT_DIR)
    parser.add_argument("--symbols", default=DEFAULT_SYMBOLS)
    parser.add_argument("--start", default="2024-01-02")
    parser.add_argument("--end", default="2026-12-31")
    parser.add_argument("--schemas", default=",".join(DEFAULT_SCHEMAS))
    parser.add_argument("--max-cost-usd", type=float, default=100.0)
    parser.add_argument("--execute", action="store_true", help="Actually download & bill (default is free --estimate-only)")
    args = parser.parse_args()

    r2s.load_dotenv_file(os.path.join(args.base_dir, ".env"))
    api_key = os.environ.get("DATABENTO_API_KEY", "").strip()
    if not api_key:
        print(
            "DATABENTO_API_KEY is not set.\n"
            "1. Sign up at https://databento.com/signup to claim the free ~$125 historical credit.\n"
            "2. Add DATABENTO_API_KEY to local StockDataSave/.env or GitHub Actions Secrets.\n"
            "3. Re-run this script without --execute first to inspect the exact $0 cost estimate.",
            flush=True,
        )
        raise SystemExit(2)

    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    schemas = tuple(s.strip() for s in args.schemas.split(",") if s.strip())
    db_client = _load_databento_client(api_key)

    effective_start = args.start
    effective_end = args.end
    try:
        rng = db_client.metadata.get_dataset_range(dataset="OPRA.PILLAR")
        avail_start = str((rng or {}).get("start") or "")[:10]
        avail_end = str((rng or {}).get("end") or "")[:10]
        print(f"[Databento Dataset Range] OPRA.PILLAR start={avail_start} end={avail_end}", flush=True)
        if avail_start and effective_start < avail_start:
            effective_start = avail_start
        if avail_end and effective_end > avail_end:
            print(f"[Databento Range Clamp] Clamping --end {effective_end} -> {avail_end}", flush=True)
            effective_end = avail_end
    except Exception as exc:
        print(f"[WARN] get_dataset_range failed: {exc}", flush=True)

    print(f"[Databento Estimate] OPRA.PILLAR symbols={symbols} range={effective_start}..{effective_end} schemas={schemas}", flush=True)
    total_cost, _breakdown = estimate_costs(db_client, symbols, effective_start, effective_end, schemas)
    print(f"[Databento Total Estimated Cost] ${total_cost:.4f} (safety fuse --max-cost-usd=${args.max_cost_usd:.2f})", flush=True)

    if not args.execute:
        print("Estimate-only mode complete ($0.00 charged). Re-run with --execute to download.", flush=True)
        return

    _check_cost_fuse(total_cost, args.max_cost_usd)
    r2_client = r2s.R2LakeClient()
    if not r2_client.is_configured():
        raise RuntimeError("R2 credentials missing; cannot upload backfilled options.")
    risk_free = opt._load_risk_free_rate(r2_client)
    data_dir = os.path.join(args.base_dir, "data")
    total_days = 0
    for sym in symbols:
        bars, _ = r2_client.get_bars(sym, tf="1d", local_data_dir=data_dir)
        spot_by_dt = {str(b["date"])[:10]: float(b["close"]) for b in bars}
        total_days += _backfill_symbol(db_client, r2_client, sym, effective_start, effective_end, spot_by_dt, risk_free)
    print(f"[Databento Backfill Done] symbols={len(symbols)} total_chain_days={total_days} ts={datetime.now(timezone.utc).isoformat()}", flush=True)


if __name__ == "__main__":
    main()
