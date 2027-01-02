#!/usr/bin/env python3
"""Shared shard-merge and unified catalog builder for Phase 4 full-market universe."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import pyarrow as pa

import r2_storage as r2s

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def merge_shard_bars(
    existing_table: Optional[pa.Table],
    new_rows_by_sym: Dict[str, List[Dict[str, Any]]],
) -> pa.Table:
    """Merge existing shard Parquet table with new symbol->bars map, deduping (symbol, date)."""
    merged: Dict[tuple[str, str], Dict[str, Any]] = {}

    if existing_table is not None and existing_table.num_rows > 0:
        syms = existing_table.column("symbol").to_pylist()
        dates = existing_table.column("date").to_pylist()
        times = existing_table.column("time").to_pylist()
        opens = existing_table.column("open").to_pylist()
        highs = existing_table.column("high").to_pylist()
        lows = existing_table.column("low").to_pylist()
        closes = existing_table.column("close").to_pylist()
        vols = existing_table.column("volume").to_pylist()
        for i in range(len(syms)):
            s = str(syms[i]).upper()
            d = str(dates[i])[:10]
            merged[(s, d)] = {
                "symbol": s,
                "date": d,
                "time": int(times[i]),
                "open": float(opens[i]),
                "high": float(highs[i]),
                "low": float(lows[i]),
                "close": float(closes[i]),
                "volume": float(vols[i]),
            }

    for sym, bars in new_rows_by_sym.items():
        s = str(sym).strip().upper()
        for b in bars:
            d = str(b.get("date") or "")[:10]
            if not d:
                continue
            merged[(s, d)] = {
                "symbol": s,
                "date": d,
                "time": int(b["time"]),
                "open": float(b["open"]),
                "high": float(b["high"]),
                "low": float(b["low"]),
                "close": float(b["close"]),
                "volume": float(b.get("volume", 0.0)),
            }

    rows = sorted(merged.values(), key=lambda r: (r["symbol"], r["time"]))
    if not rows:
        return pa.table(
            {
                "symbol": pa.array([], type=pa.string()),
                "date": pa.array([], type=pa.string()),
                "time": pa.array([], type=pa.int64()),
                "open": pa.array([], type=pa.float64()),
                "high": pa.array([], type=pa.float64()),
                "low": pa.array([], type=pa.float64()),
                "close": pa.array([], type=pa.float64()),
                "volume": pa.array([], type=pa.float64()),
            },
            schema=r2s.BAR_WITH_SYMBOL_SCHEMA,
        )

    return pa.table(
        {
            "symbol": pa.array([r["symbol"] for r in rows], type=pa.string()),
            "date": pa.array([r["date"] for r in rows], type=pa.string()),
            "time": pa.array([r["time"] for r in rows], type=pa.int64()),
            "open": pa.array([r["open"] for r in rows], type=pa.float64()),
            "high": pa.array([r["high"] for r in rows], type=pa.float64()),
            "low": pa.array([r["low"] for r in rows], type=pa.float64()),
            "close": pa.array([r["close"] for r in rows], type=pa.float64()),
            "volume": pa.array([r["volume"] for r in rows], type=pa.float64()),
        },
        schema=r2s.BAR_WITH_SYMBOL_SCHEMA,
    )


def _compute_prefix_bytes(r2: r2s.R2LakeClient, rel_prefix: str) -> tuple[int, float]:
    if not r2.is_configured():
        return 0, 0.0
    s3 = r2._client()
    full_prefix = f"{r2.prefix}/{rel_prefix.strip('/')}/"
    paginator = s3.get_paginator("list_objects_v2")
    cnt = 0
    total = 0
    for page in paginator.paginate(Bucket=r2.bucket, Prefix=full_prefix):
        for obj in page.get("Contents", []):
            cnt += 1
            total += int(obj.get("Size", 0))
    return cnt, round(total / (1024 * 1024), 2)


def rebuild_unified_catalog(r2: r2s.R2LakeClient) -> Dict[str, Any]:
    """Merge US catalog + CN catalog + core watch_list into universe/catalog.json & stats.json."""
    by_sym: Dict[str, Dict[str, Any]] = {}

    # Seed from core watchlist + market_info
    wl, _ = r2.get_json("meta/watch_list.json", os.path.join(SCRIPT_DIR, "watch_list.json"))
    mi, _ = r2.get_json("meta/market_info.json", os.path.join(SCRIPT_DIR, "data", "market_info.json"))
    mi = mi if isinstance(mi, dict) else {}
    if isinstance(wl, dict):
        cat_map = {
            "stocks": ("us_stock", "US"),
            "etfs": ("us_etf", "US"),
            "cn_stocks": ("cn_stock", "CN"),
            "crypto": ("crypto", "CRYPTO"),
        }
        for key, (mkt, ex) in cat_map.items():
            for sym in wl.get(key, []) or []:
                su = str(sym).strip().upper()
                info = mi.get(sym) or mi.get(su) or {}
                by_sym[su] = {
                    "s": su,
                    "n": str(info.get("shortName") or info.get("longName") or su)[:80],
                    "m": mkt,
                    "ex": ex,
                    "c": None,
                    "dt": str(info.get("last_update") or ""),
                    "core": True,
                }

    # Overlay US universe catalog
    us_cat, _ = r2.get_json("universe/us_catalog.json")
    if isinstance(us_cat, list):
        for item in us_cat:
            su = str(item.get("s") or "").strip().upper()
            if not su:
                continue
            prev = by_sym.get(su)
            by_sym[su] = {
                "s": su,
                "n": str(item.get("n") or (prev or {}).get("n") or su)[:80],
                "m": str(item.get("m") or (prev or {}).get("m") or "us_stock"),
                "ex": str(item.get("ex") or (prev or {}).get("ex") or "US"),
                "c": item.get("c"),
                "dt": str(item.get("dt") or ""),
                "core": bool((prev or {}).get("core")),
            }

    # Overlay CN universe catalog
    cn_cat, _ = r2.get_json("universe/cn_catalog.json")
    if isinstance(cn_cat, list):
        for item in cn_cat:
            su = str(item.get("s") or "").strip().upper()
            if not su:
                continue
            prev = by_sym.get(su)
            by_sym[su] = {
                "s": su,
                "n": str(item.get("n") or (prev or {}).get("n") or su)[:80],
                "m": str(item.get("m") or (prev or {}).get("m") or "cn_stock"),
                "ex": str(item.get("ex") or (prev or {}).get("ex") or "CN"),
                "c": item.get("c"),
                "dt": str(item.get("dt") or ""),
                "core": bool((prev or {}).get("core")),
            }

    items = sorted(by_sym.values(), key=lambda x: (0 if x.get("core") else 1, x["s"]))
    counts: Dict[str, int] = {"us_stock": 0, "us_etf": 0, "cn_stock": 0, "cn_etf": 0, "crypto": 0}
    latest_us = ""
    latest_cn = ""
    for it in items:
        m = it.get("m") or ""
        counts[m] = counts.get(m, 0) + 1
        dt = str(it.get("dt") or "")[:10]
        if m.startswith("us_") and dt > latest_us:
            latest_us = dt
        if m.startswith("cn_") and dt > latest_cn:
            latest_cn = dt

    us_shards, us_mb = _compute_prefix_bytes(r2, "universe/us_1d")
    cn_shards, cn_mb = _compute_prefix_bytes(r2, "universe/cn_1d")
    stats = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "total_symbols": len(items),
        "counts": counts,
        "latest_us_date": latest_us,
        "latest_cn_date": latest_cn,
        "us_shards": us_shards,
        "us_mb": us_mb,
        "cn_shards": cn_shards,
        "cn_mb": cn_mb,
        "total_universe_mb": round(us_mb + cn_mb, 2),
    }
    if r2.is_configured():
        r2.put_json("universe/catalog.json", items)
        r2.put_json("universe/stats.json", stats)
    return stats


if __name__ == "__main__":
    client = r2s.get_r2_client(SCRIPT_DIR)
    print(json.dumps(rebuild_unified_catalog(client), ensure_ascii=False, indent=2))
