#!/usr/bin/env python3
"""Fetch FRED daily macro series + US cross-sectional market breadth to R2 Parquet lake."""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from statistics import median, pstdev
from typing import Any, Dict, List, Optional, Tuple

import pyarrow as pa
import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s

MIN_DATE = "2000-01-01"

FRED_SERIES: Dict[str, Tuple[str, str]] = {
    "VIXCLS": ("CBOE VIX 恐慌指数", "volatility"),
    "DGS10": ("美国10年期国债收益率", "rates"),
    "DGS2": ("美国2年期国债收益率", "rates"),
    "DGS3MO": ("美国3个月国债收益率", "rates"),
    "T10Y2Y": ("美债10Y-2Y利差", "curve"),
    "T10Y3M": ("美债10Y-3M利差", "curve"),
    "BAMLH0A0HYM2": ("美国高收益债信用利差 OAS", "credit"),
    "DFF": ("联邦基金有效利率", "rates"),
    "DTWEXBGS": ("广义美元指数", "fx"),
    "DCOILWTICO": ("WTI原油价格", "commodity"),
    "SP500": ("标普500指数(FRED)", "equity"),
    "NASDAQCOM": ("纳斯达克综合指数(FRED)", "equity"),
}

FRED_SCHEMA = pa.schema(
    [
        ("date", pa.string()),
        ("series_id", pa.string()),
        ("value", pa.float64()),
    ]
)

BREADTH_SCHEMA = pa.schema(
    [
        ("date", pa.string()),
        ("n_symbols", pa.int32()),
        ("advancing", pa.int32()),
        ("declining", pa.int32()),
        ("adv_dec_ratio", pa.float64()),
        ("pct_above_ma20", pa.float64()),
        ("pct_above_ma50", pa.float64()),
        ("pct_above_ma200", pa.float64()),
        ("median_ret_1d_pct", pa.float64()),
        ("median_vol_20d_ann", pa.float64()),
    ]
)


def _clean_num(val: Any) -> Any:
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return None
    if isinstance(val, dict):
        return {k: _clean_num(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_clean_num(v) for v in val]
    return val


def _get_proxies() -> Optional[Dict[str, str]]:
    hp = (os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or os.environ.get("R2_PROXY") or "").strip()
    if hp:
        return {"http": hp, "https": hp}
    return None


def fetch_fred_series(series_id: str, session: requests.Session) -> List[Tuple[str, str, float]]:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    proxies = _get_proxies()
    last_err: Optional[Exception] = None
    for attempt in range(3):
        try:
            resp = session.get(url, proxies=proxies, timeout=20, headers={"User-Agent": "StockDataSave/1.0"})
            if resp.status_code != 200:
                last_err = RuntimeError(f"HTTP {resp.status_code}")
                time.sleep(1.5 * (attempt + 1))
                continue
            rows: List[Tuple[str, str, float]] = []
            reader = csv.reader(io.StringIO(resp.text))
            next(reader, None)
            for row in reader:
                if len(row) < 2:
                    continue
                dt = row[0].strip()[:10]
                raw = row[1].strip()
                if not dt or dt < MIN_DATE or not raw or raw == ".":
                    continue
                try:
                    val = float(raw)
                except ValueError:
                    continue
                if math.isnan(val) or math.isinf(val):
                    continue
                rows.append((dt, series_id, val))
            return rows
        except Exception as exc:
            last_err = exc
            time.sleep(1.5 * (attempt + 1))
    print(f"  [FRED] WARN {series_id} failed: {last_err}", flush=True)
    return []


def compute_us_breadth(base_dir: str, client: r2s.R2LakeClient) -> List[Dict[str, Any]]:
    wl_path = os.path.join(base_dir, "watch_list.json")
    data_dir = os.path.join(base_dir, "data")
    wl, _ = client.get_json("meta/watch_list.json", wl_path)
    if not isinstance(wl, dict):
        return []
    us_syms = list(dict.fromkeys(list(wl.get("stocks", [])) + list(wl.get("etfs", []))))
    buckets: Dict[str, List[Tuple[float, Optional[bool], Optional[bool], Optional[bool], Optional[float]]]] = defaultdict(list)

    for sym in us_syms:
        bars, _ = client.get_bars(sym, tf="1d", local_data_dir=data_dir)
        if len(bars) < 25:
            continue
        closes = [float(b["close"]) for b in bars]
        dates = [str(b["date"])[:10] for b in bars]
        rets: List[Optional[float]] = [None]
        for i in range(1, len(closes)):
            prev_c = closes[i - 1]
            rets.append((closes[i] / prev_c - 1.0) if prev_c > 0 else None)

        sum20 = sum50 = sum200 = 0.0
        for i, c in enumerate(closes):
            sum20 += c
            sum50 += c
            sum200 += c
            if i >= 20:
                sum20 -= closes[i - 20]
            if i >= 50:
                sum50 -= closes[i - 50]
            if i >= 200:
                sum200 -= closes[i - 200]
            r1 = rets[i]
            if r1 is None:
                continue
            ab20 = (c > sum20 / 20.0) if i >= 19 else None
            ab50 = (c > sum50 / 50.0) if i >= 49 else None
            ab200 = (c > sum200 / 200.0) if i >= 199 else None
            vol20: Optional[float] = None
            if i >= 20:
                win = [x for x in rets[i - 19 : i + 1] if x is not None]
                if len(win) >= 15:
                    vol20 = pstdev(win) * math.sqrt(252.0) * 100.0
            buckets[dates[i]].append((r1, ab20, ab50, ab200, vol20))

    out: List[Dict[str, Any]] = []
    for dt in sorted(buckets.keys()):
        items = buckets[dt]
        if len(items) < 10:
            continue
        n = len(items)
        adv = sum(1 for x in items if x[0] > 0)
        dec = sum(1 for x in items if x[0] < 0)
        m20 = [x[1] for x in items if x[1] is not None]
        m50 = [x[2] for x in items if x[2] is not None]
        m200 = [x[3] for x in items if x[3] is not None]
        vols = [x[4] for x in items if x[4] is not None]
        med_ret = median([x[0] * 100.0 for x in items])
        out.append(
            {
                "date": dt,
                "n_symbols": n,
                "advancing": adv,
                "declining": dec,
                "adv_dec_ratio": round(adv / dec, 4) if dec > 0 else float(adv),
                "pct_above_ma20": round(sum(1 for b in m20 if b) / len(m20) * 100.0, 2) if m20 else None,
                "pct_above_ma50": round(sum(1 for b in m50 if b) / len(m50) * 100.0, 2) if m50 else None,
                "pct_above_ma200": round(sum(1 for b in m200 if b) / len(m200) * 100.0, 2) if m200 else None,
                "median_ret_1d_pct": round(med_ret, 4),
                "median_vol_20d_ann": round(median(vols), 2) if vols else None,
            }
        )
    return out


def _derive_regime(series_meta: Dict[str, Any], latest_breadth: Optional[Dict[str, Any]]) -> Dict[str, str]:
    vix = (series_meta.get("VIXCLS") or {}).get("latest_value")
    if vix is None:
        vix_reg = "unknown"
    elif vix < 15:
        vix_reg = "low_vol"
    elif vix < 25:
        vix_reg = "normal"
    else:
        vix_reg = "high_vol"

    t10y2y = (series_meta.get("T10Y2Y") or {}).get("latest_value")
    if t10y2y is None:
        curve_state = "unknown"
    elif t10y2y < 0:
        curve_state = "inverted"
    elif t10y2y < 0.5:
        curve_state = "flat"
    else:
        curve_state = "normal_steep"

    hy = (series_meta.get("BAMLH0A0HYM2") or {}).get("latest_value")
    if hy is None:
        credit_reg = "unknown"
    elif hy < 3.5:
        credit_reg = "tight"
    elif hy < 5.0:
        credit_reg = "normal"
    else:
        credit_reg = "stress"

    p50 = (latest_breadth or {}).get("pct_above_ma50")
    if p50 is None:
        breadth_reg = "unknown"
    elif p50 >= 65:
        breadth_reg = "risk_on"
    elif p50 <= 35:
        breadth_reg = "risk_off"
    else:
        breadth_reg = "mixed"

    return {
        "vix_regime": vix_reg,
        "yield_curve_state": curve_state,
        "credit_regime": credit_reg,
        "breadth_regime": breadth_reg,
    }


def sync_macro(base_dir: str = SCRIPT_DIR, dry_run: bool = False) -> Dict[str, Any]:
    r2s.load_dotenv_file(os.path.join(base_dir, ".env"))
    client = r2s.R2LakeClient()
    if not dry_run and not client.is_configured():
        raise RuntimeError("R2 credentials missing; configure .env or environment variables.")

    session = requests.Session()
    all_rows: List[Tuple[str, str, float]] = []
    series_meta: Dict[str, Any] = {}

    for sid, (name, cat) in FRED_SERIES.items():
        rows = fetch_fred_series(sid, session)
        if not rows:
            continue
        rows.sort(key=lambda x: x[0])
        all_rows.extend(rows)
        vals = [r[2] for r in rows]
        latest_dt, _sid, latest_val = rows[-1]
        prev_dt, prev_val = (rows[-2][0], rows[-2][2]) if len(rows) >= 2 else (latest_dt, latest_val)
        val_20d = rows[-21][2] if len(rows) >= 21 else vals[0]
        tail_1y = vals[-252:]
        pct_rank = sum(1 for v in tail_1y if v <= latest_val) / len(tail_1y) * 100.0 if tail_1y else 50.0
        series_meta[sid] = {
            "name": name,
            "category": cat,
            "latest_date": latest_dt,
            "latest_value": round(latest_val, 4),
            "prev_date": prev_dt,
            "prev_value": round(prev_val, 4),
            "chg_1d": round(latest_val - prev_val, 4),
            "chg_20d": round(latest_val - val_20d, 4),
            "pct_rank_1y": round(pct_rank, 1),
            "rows": len(rows),
        }
        print(f"  [FRED] {sid}: {len(rows)} rows, latest {latest_dt}={latest_val:.4f}", flush=True)

    all_rows.sort(key=lambda x: (x[1], x[0]))
    breadth_rows = compute_us_breadth(base_dir, client)
    latest_breadth = breadth_rows[-1] if breadth_rows else None
    print(f"  [Breadth] {len(breadth_rows)} daily rows computed.", flush=True)

    latest_doc = _clean_num(
        {
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "series_count": len(series_meta),
            "fred_rows": len(all_rows),
            "breadth_rows": len(breadth_rows),
            "latest_breadth": latest_breadth,
            "regime": _derive_regime(series_meta, latest_breadth),
            "series": series_meta,
        }
    )

    fred_bytes = 0
    breadth_bytes = 0
    if not dry_run:
        if all_rows:
            fred_tbl = pa.table(
                {
                    "date": pa.array([r[0] for r in all_rows], type=pa.string()),
                    "series_id": pa.array([r[1] for r in all_rows], type=pa.string()),
                    "value": pa.array([r[2] for r in all_rows], type=pa.float64()),
                },
                schema=FRED_SCHEMA,
            )
            fred_bytes = client.put_parquet_table("macro/fred_daily.parquet", fred_tbl)
        if breadth_rows:
            b_tbl = pa.table(
                {
                    "date": pa.array([r["date"] for r in breadth_rows], type=pa.string()),
                    "n_symbols": pa.array([int(r["n_symbols"]) for r in breadth_rows], type=pa.int32()),
                    "advancing": pa.array([int(r["advancing"]) for r in breadth_rows], type=pa.int32()),
                    "declining": pa.array([int(r["declining"]) for r in breadth_rows], type=pa.int32()),
                    "adv_dec_ratio": pa.array([r["adv_dec_ratio"] for r in breadth_rows], type=pa.float64()),
                    "pct_above_ma20": pa.array([r["pct_above_ma20"] for r in breadth_rows], type=pa.float64()),
                    "pct_above_ma50": pa.array([r["pct_above_ma50"] for r in breadth_rows], type=pa.float64()),
                    "pct_above_ma200": pa.array([r["pct_above_ma200"] for r in breadth_rows], type=pa.float64()),
                    "median_ret_1d_pct": pa.array([r["median_ret_1d_pct"] for r in breadth_rows], type=pa.float64()),
                    "median_vol_20d_ann": pa.array([r["median_vol_20d_ann"] for r in breadth_rows], type=pa.float64()),
                },
                schema=BREADTH_SCHEMA,
            )
            breadth_bytes = client.put_parquet_table("macro/breadth_daily.parquet", b_tbl)
        raw_json = json.dumps(latest_doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
        client.put_bytes("macro/latest_macro.json", raw_json, content_type="application/json; charset=utf-8")

    summary = {
        "series_count": len(series_meta),
        "fred_rows": len(all_rows),
        "fred_kb": round(fred_bytes / 1024, 1),
        "breadth_rows": len(breadth_rows),
        "breadth_kb": round(breadth_bytes / 1024, 1),
        "regime": latest_doc["regime"],
    }
    print(f"[Macro Sync Done] {summary}", flush=True)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch FRED macro & US market breadth to R2 Parquet lake.")
    parser.add_argument("--base-dir", default=SCRIPT_DIR)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    sync_macro(base_dir=args.base_dir, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
