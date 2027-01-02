#!/usr/bin/env python3
"""Databento EQUS.MINI high-precision 1m bars, BBO, and streaming TBBO orderflow -> R2.

Strict budget & R2 safety:
- Defaults to `$0` estimate-only mode (`metadata.get_cost()`).
- Enforces `--max-cost-usd` hard fuse before downloading anything.
- Checkpoints every completed `(phase, symbol[, month])` unit in R2 so retries never double-bill.
- Streams `tbbo` month-by-month using pure vectorized pandas/numpy aggregation (zero Python tick loops).
- In `--mode incremental`, hard-stops on `CREDIT_CUTOFF_DATE = "2027-06-28"` before free credit expiry.
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s

DATASET = "EQUS.MINI"
CREDIT_CUTOFF_DATE = "2027-06-28"
ET_TZ = ZoneInfo("America/New_York")
CHECKPOINT_KEY = "orderflow/backfill_checkpoint.json"
DAILY_ALL_KEY = "orderflow/daily_orderflow.parquet"
LATEST_META_KEY = "orderflow/latest_orderflow.json"

INTRADAY_SCHEMA = pa.schema(
    [
        ("ts", pa.string()),
        ("dt", pa.string()),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("volume", pa.float64()),
        ("spread_bps", pa.float64()),
        ("obi", pa.float64()),
        ("buy_vol", pa.float64()),
        ("sell_vol", pa.float64()),
        ("net_delta", pa.float64()),
        ("whale_net_usd", pa.float64()),
        ("trade_count", pa.int64()),
    ]
)

DAILY_SCHEMA = pa.schema(
    [
        ("date", pa.string()),
        ("symbol", pa.string()),
        ("intraday_vwap", pa.float64()),
        ("close_vs_vwap_pct", pa.float64()),
        ("open_30m_ret_pct", pa.float64()),
        ("close_30m_ret_pct", pa.float64()),
        ("rv_1m_ann", pa.float64()),
        ("low_recovery_vol_share", pa.float64()),
        ("avg_spread_bps", pa.float64()),
        ("bbo_obi_mean", pa.float64()),
        ("bbo_obi_close30m", pa.float64()),
        ("of_buy_vol", pa.float64()),
        ("of_sell_vol", pa.float64()),
        ("of_net_delta", pa.float64()),
        ("of_imbalance_pct", pa.float64()),
        ("of_whale_net_usd", pa.float64()),
        ("of_low_absorption_pct", pa.float64()),
        ("of_trade_count", pa.int64()),
        ("source", pa.string()),
    ]
)

DAILY_COLS = [f.name for f in DAILY_SCHEMA]
INTRADAY_COLS = [f.name for f in INTRADAY_SCHEMA]


def _load_databento_client(api_key: str):
    try:
        import databento as db
    except ImportError as exc:
        raise RuntimeError("databento SDK not installed. Run: pip install databento") from exc
    return db.Historical(api_key)


def _fetch_range_df_with_retry(
    db_client: Any,
    *,
    dataset: str,
    symbol: str,
    schema: str,
    start: str,
    end: str,
    max_attempts: int = 4,
) -> pd.DataFrame:
    last_exc: Optional[Exception] = None
    for attempt in range(1, max_attempts + 1):
        try:
            data = db_client.timeseries.get_range(
                dataset=dataset,
                symbols=[symbol],
                stype_in="raw_symbol",
                schema=schema,
                start=start,
                end=end,
            )
            df = data.to_df()
            del data
            return df
        except Exception as exc:
            last_exc = exc
            msg = str(exc)
            if attempt >= max_attempts:
                break
            wait_s = min(30, 3 * (2 ** (attempt - 1)))
            print(f"  [RETRY {attempt}/{max_attempts-1}] {schema} {symbol} {start}..{end}: {msg[:160]} (sleeping {wait_s}s)", flush=True)
            time.sleep(wait_s)
    raise RuntimeError(f"Failed fetching {schema} {symbol} {start}..{end} after {max_attempts} attempts: {last_exc}")


def _load_symbols(base_dir: str, symbols_arg: str) -> List[str]:
    if symbols_arg.strip().upper() != "ALL":
        return [s.strip().upper() for s in symbols_arg.split(",") if s.strip()]
    wl_path = os.path.join(base_dir, "watch_list.json")
    with open(wl_path, "r", encoding="utf-8") as f:
        wl = json.load(f)
    stocks = [str(s).strip().upper() for s in (wl.get("stocks") or []) if str(s).strip()]
    etfs = [str(s).strip().upper() for s in (wl.get("etfs") or []) if str(s).strip()]
    return list(dict.fromkeys(stocks + etfs))


def _generate_month_ranges(start_str: str, end_str: str) -> List[Tuple[str, str, str]]:
    """Return list of (YYYY-MM, chunk_start, chunk_end_exclusive) clipped to [start_str, end_str)."""
    s = date.fromisoformat(start_str[:10])
    e = date.fromisoformat(end_str[:10])
    if s >= e:
        return []
    out: List[Tuple[str, str, str]] = []
    cur = date(s.year, s.month, 1)
    while cur < e:
        if cur.month == 12:
            nxt = date(cur.year + 1, 1, 1)
        else:
            nxt = date(cur.year, cur.month + 1, 1)
        cs = max(cur, s)
        ce = min(nxt, e)
        if cs < ce:
            out.append((f"{cur.year:04d}-{cur.month:02d}", cs.isoformat(), ce.isoformat()))
        cur = nxt
    return out


def _get_ts_col(df: pd.DataFrame) -> str:
    if "ts_event" in df.columns:
        return "ts_event"
    if "ts_recv" in df.columns:
        return "ts_recv"
    return df.columns[0]


def _to_rth_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    work = df.reset_index()
    ts_col = _get_ts_col(work)
    ts_utc = pd.to_datetime(work[ts_col], utc=True, errors="coerce")
    valid = ts_utc.notna()
    if not valid.any():
        return pd.DataFrame()
    work = work.loc[valid].copy()
    ts_et = ts_utc.loc[valid].dt.tz_convert(ET_TZ)
    mins = ts_et.dt.hour * 60 + ts_et.dt.minute
    rth_mask = (mins >= 570) & (mins < 960)
    if not rth_mask.any():
        return pd.DataFrame()
    work = work.loc[rth_mask].copy()
    ts_et_rth = ts_et.loc[rth_mask]
    work["_ts_min"] = ts_et_rth.dt.floor("min").dt.strftime("%Y-%m-%d %H:%M")
    work["_dt"] = ts_et_rth.dt.strftime("%Y-%m-%d")
    work["_mins"] = mins.loc[rth_mask].to_numpy(dtype=np.int32)
    return work


def _aggregate_ohlcv_1m(raw_df: pd.DataFrame, symbol: str) -> Tuple[pd.DataFrame, pd.DataFrame]:
    work = _to_rth_frame(raw_df)
    if work.empty:
        return pd.DataFrame(), pd.DataFrame()
    for col in ("open", "high", "low", "close", "volume"):
        work[col] = pd.to_numeric(work[col], errors="coerce").fillna(0.0).astype(np.float64)
    work = work[(work["close"] > 0) & (work["high"] > 0) & (work["low"] > 0)].copy()
    if work.empty:
        return pd.DataFrame(), pd.DataFrame()
    work = work.sort_values("_ts_min")

    # 1-minute output (dedup keep last per minute)
    m_df = (
        work.groupby("_ts_min", as_index=False)
        .agg(
            dt=("_dt", "first"),
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
            _mins=("_mins", "first"),
        )
        .rename(columns={"_ts_min": "ts"})
    )

    # Daily vectorized metrics
    m_df["typ_px_vol"] = ((m_df["high"] + m_df["low"] + m_df["close"]) / 3.0) * m_df["volume"]
    m_df["prev_close"] = m_df.groupby("dt")["close"].shift(1)
    with np.errstate(divide="ignore", invalid="ignore"):
        m_df["log_ret_sq"] = np.where(
            (m_df["prev_close"] > 0) & (m_df["close"] > 0),
            np.log(m_df["close"] / m_df["prev_close"]) ** 2,
            0.0,
        )

    # Low recovery volume share: volume occurring at or after minute of intraday low
    idx_min = m_df.groupby("dt")["low"].idxmin()
    low_ts_map = m_df.loc[idx_min, ["dt", "ts"]].set_index("dt")["ts"]
    m_df["_low_ts"] = m_df["dt"].map(low_ts_map)
    m_df["_post_low_vol"] = np.where(m_df["ts"] >= m_df["_low_ts"], m_df["volume"], 0.0)

    # Open 30m (09:30-10:00) and Close 30m (15:30-16:00) masks
    o30 = m_df[m_df["_mins"] < 600].groupby("dt").agg(o30_open=("open", "first"), o30_close=("close", "last"))
    c30 = m_df[m_df["_mins"] >= 930].groupby("dt").agg(c30_open=("open", "first"), c30_close=("close", "last"))

    d_df = m_df.groupby("dt", as_index=False).agg(
        rth_close=("close", "last"),
        tot_vol=("volume", "sum"),
        sum_tpv=("typ_px_vol", "sum"),
        sum_r2=("log_ret_sq", "sum"),
        post_low_vol=("_post_low_vol", "sum"),
    )
    d_df = d_df.merge(o30, on="dt", how="left").merge(c30, on="dt", how="left")
    d_df["intraday_vwap"] = np.where(d_df["tot_vol"] > 0, d_df["sum_tpv"] / d_df["tot_vol"], np.nan)
    d_df["close_vs_vwap_pct"] = np.where(
        d_df["intraday_vwap"] > 0, (d_df["rth_close"] / d_df["intraday_vwap"] - 1.0) * 100.0, np.nan
    )
    d_df["open_30m_ret_pct"] = np.where(
        d_df["o30_open"] > 0, (d_df["o30_close"] / d_df["o30_open"] - 1.0) * 100.0, np.nan
    )
    d_df["close_30m_ret_pct"] = np.where(
        d_df["c30_open"] > 0, (d_df["c30_close"] / d_df["c30_open"] - 1.0) * 100.0, np.nan
    )
    d_df["rv_1m_ann"] = np.sqrt(np.maximum(0.0, d_df["sum_r2"]) * 252.0) * 100.0
    d_df["low_recovery_vol_share"] = np.where(d_df["tot_vol"] > 0, d_df["post_low_vol"] / d_df["tot_vol"], np.nan)

    daily_out = pd.DataFrame(
        {
            "date": d_df["dt"],
            "symbol": symbol,
            "intraday_vwap": d_df["intraday_vwap"].round(4),
            "close_vs_vwap_pct": d_df["close_vs_vwap_pct"].round(4),
            "open_30m_ret_pct": d_df["open_30m_ret_pct"].round(4),
            "close_30m_ret_pct": d_df["close_30m_ret_pct"].round(4),
            "rv_1m_ann": d_df["rv_1m_ann"].round(2),
            "low_recovery_vol_share": d_df["low_recovery_vol_share"].round(4),
            "source": "databento_equs_mini",
        }
    )
    intra_out = m_df[["ts", "dt", "open", "high", "low", "close", "volume"]].copy()
    return intra_out, daily_out


def _aggregate_bbo_1m(raw_df: pd.DataFrame, symbol: str) -> Tuple[pd.DataFrame, pd.DataFrame]:
    work = _to_rth_frame(raw_df)
    if work.empty:
        return pd.DataFrame(), pd.DataFrame()
    for col in ("bid_px_00", "ask_px_00", "bid_sz_00", "ask_sz_00"):
        if col not in work.columns:
            return pd.DataFrame(), pd.DataFrame()
        work[col] = pd.to_numeric(work[col], errors="coerce").astype(np.float64)
    valid = (
        (work["bid_px_00"] > 0)
        & (work["ask_px_00"] > work["bid_px_00"])
        & ((work["bid_sz_00"].fillna(0) + work["ask_sz_00"].fillna(0)) > 0)
    )
    work = work.loc[valid].copy()
    if work.empty:
        return pd.DataFrame(), pd.DataFrame()

    mid = 0.5 * (work["bid_px_00"] + work["ask_px_00"])
    bsz = work["bid_sz_00"].fillna(0.0)
    asz = work["ask_sz_00"].fillna(0.0)
    work["spread_bps"] = np.clip((work["ask_px_00"] - work["bid_px_00"]) / mid * 10000.0, 0.0, 500.0)
    work["obi"] = np.clip((bsz - asz) / (bsz + asz), -1.0, 1.0)

    m_df = (
        work.groupby("_ts_min", as_index=False)
        .agg(
            dt=("_dt", "first"),
            spread_bps=("spread_bps", "mean"),
            obi=("obi", "mean"),
            _mins=("_mins", "first"),
        )
        .rename(columns={"_ts_min": "ts"})
    )

    c30 = m_df[m_df["_mins"] >= 930].groupby("dt", as_index=False).agg(bbo_obi_close30m=("obi", "mean"))
    d_df = m_df.groupby("dt", as_index=False).agg(
        avg_spread_bps=("spread_bps", "mean"),
        bbo_obi_mean=("obi", "mean"),
    )
    d_df = d_df.merge(c30, on="dt", how="left")

    daily_out = pd.DataFrame(
        {
            "date": d_df["dt"],
            "symbol": symbol,
            "avg_spread_bps": d_df["avg_spread_bps"].round(3),
            "bbo_obi_mean": d_df["bbo_obi_mean"].round(4),
            "bbo_obi_close30m": d_df["bbo_obi_close30m"].round(4),
            "source": "databento_equs_mini",
        }
    )
    intra_out = m_df[["ts", "dt", "spread_bps", "obi"]].copy()
    intra_out["spread_bps"] = intra_out["spread_bps"].round(3)
    intra_out["obi"] = intra_out["obi"].round(4)
    return intra_out, daily_out


def _aggregate_tbbo_chunk(raw_df: pd.DataFrame, symbol: str, whale_threshold_usd: float) -> Tuple[pd.DataFrame, pd.DataFrame]:
    work = _to_rth_frame(raw_df)
    if work.empty:
        return pd.DataFrame(), pd.DataFrame()
    for col in ("price", "size"):
        if col not in work.columns:
            return pd.DataFrame(), pd.DataFrame()
        work[col] = pd.to_numeric(work[col], errors="coerce").fillna(0.0).astype(np.float64)
    work = work[(work["price"] > 0) & (work["size"] > 0)].copy()
    if work.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Vectorized aggressor sign: primary Databento `side`, fallback quote rule against simultaneous BBO mid
    if "side" in work.columns:
        side_s = work["side"].astype(str).str.upper().str.strip()
        sign = np.where(side_s == "B", 1, np.where(side_s == "A", -1, 0)).astype(np.int8)
    else:
        sign = np.zeros(len(work), dtype=np.int8)

    if "bid_px_00" in work.columns and "ask_px_00" in work.columns:
        bid = pd.to_numeric(work["bid_px_00"], errors="coerce").to_numpy(dtype=np.float64)
        ask = pd.to_numeric(work["ask_px_00"], errors="coerce").to_numpy(dtype=np.float64)
        px = work["price"].to_numpy(dtype=np.float64)
        valid_q = (bid > 0) & (ask > bid)
        mid = 0.5 * (bid + ask)
        fb = np.where(valid_q & (px > mid), 1, np.where(valid_q & (px < mid), -1, 0)).astype(np.int8)
        sign = np.where(sign != 0, sign, fb)

    sz = work["size"].to_numpy(dtype=np.float64)
    px = work["price"].to_numpy(dtype=np.float64)
    notional = px * sz
    work["_buy_vol"] = np.where(sign > 0, sz, 0.0)
    work["_sell_vol"] = np.where(sign < 0, sz, 0.0)
    work["_whale_net"] = np.where(notional >= whale_threshold_usd, sign.astype(np.float64) * notional, 0.0)

    # 1-minute orderflow aggregate
    m_df = (
        work.groupby("_ts_min", as_index=False)
        .agg(
            dt=("_dt", "first"),
            buy_vol=("_buy_vol", "sum"),
            sell_vol=("_sell_vol", "sum"),
            whale_net_usd=("_whale_net", "sum"),
            trade_count=("price", "count"),
        )
        .rename(columns={"_ts_min": "ts"})
    )
    m_df["net_delta"] = m_df["buy_vol"] - m_df["sell_vol"]
    m_df["whale_net_usd"] = m_df["whale_net_usd"].round(2)
    m_df["trade_count"] = m_df["trade_count"].astype(np.int64)

    # Lower 25% of intraday price range -> direct tick-level lower-shadow absorption metric
    day_lo = work.groupby("_dt")["price"].transform("min")
    day_hi = work.groupby("_dt")["price"].transform("max")
    in_low_q = work["price"] <= (day_lo + 0.25 * (day_hi - day_lo))
    work["_low_buy"] = np.where(in_low_q, work["_buy_vol"], 0.0)
    work["_low_sell"] = np.where(in_low_q, work["_sell_vol"], 0.0)

    d_df = work.groupby("_dt", as_index=False).agg(
        of_buy_vol=("_buy_vol", "sum"),
        of_sell_vol=("_sell_vol", "sum"),
        of_whale_net_usd=("_whale_net", "sum"),
        low_buy=("_low_buy", "sum"),
        low_sell=("_low_sell", "sum"),
        of_trade_count=("price", "count"),
    )
    d_df["of_net_delta"] = d_df["of_buy_vol"] - d_df["of_sell_vol"]
    tot_dir = d_df["of_buy_vol"] + d_df["of_sell_vol"]
    low_tot = d_df["low_buy"] + d_df["low_sell"]
    d_df["of_imbalance_pct"] = np.where(tot_dir > 0, (d_df["of_net_delta"] / tot_dir) * 100.0, np.nan)
    d_df["of_low_absorption_pct"] = np.where(low_tot > 0, (d_df["low_buy"] / low_tot) * 100.0, np.nan)

    daily_out = pd.DataFrame(
        {
            "date": d_df["_dt"],
            "symbol": symbol,
            "of_buy_vol": d_df["of_buy_vol"].round(2),
            "of_sell_vol": d_df["of_sell_vol"].round(2),
            "of_net_delta": d_df["of_net_delta"].round(2),
            "of_imbalance_pct": d_df["of_imbalance_pct"].round(3),
            "of_whale_net_usd": d_df["of_whale_net_usd"].round(2),
            "of_low_absorption_pct": d_df["of_low_absorption_pct"].round(2),
            "of_trade_count": d_df["of_trade_count"].astype(np.int64),
            "source": "databento_equs_mini",
        }
    )
    intra_out = m_df[["ts", "dt", "buy_vol", "sell_vol", "net_delta", "whale_net_usd", "trade_count"]].copy()
    return intra_out, daily_out


def _read_r2_df(r2_client: r2s.R2LakeClient, key: str) -> pd.DataFrame:
    rows, _ = r2_client.get_parquet_rows(key, use_cache=False)
    return pd.DataFrame(rows) if rows else pd.DataFrame()


def _write_r2_df(r2_client: r2s.R2LakeClient, key: str, df: pd.DataFrame, schema: pa.Schema) -> int:
    cols = {}
    n = len(df)
    for field in schema:
        name = field.name
        if name not in df.columns or n == 0:
            cols[name] = pa.array([None] * n, type=field.type)
        elif pa.types.is_string(field.type):
            vals = [None if pd.isna(v) else str(v) for v in df[name].tolist()]
            cols[name] = pa.array(vals, type=field.type)
        elif pa.types.is_integer(field.type):
            vals = [None if pd.isna(v) else int(round(float(v))) for v in df[name].tolist()]
            cols[name] = pa.array(vals, type=field.type)
        else:
            vals = [None if pd.isna(v) else float(v) for v in df[name].tolist()]
            cols[name] = pa.array(vals, type=field.type)
    tbl = pa.table(cols, schema=schema)
    return r2_client.put_parquet_table(key, tbl)


def _merge_update_df(existing: pd.DataFrame, incoming: pd.DataFrame, key_cols: List[str], all_cols: List[str]) -> pd.DataFrame:
    if incoming is None or incoming.empty:
        return existing
    inc = incoming.copy()
    for c in all_cols:
        if c not in inc.columns:
            inc[c] = np.nan
    inc = inc[all_cols]
    if existing is None or existing.empty:
        return inc.drop_duplicates(subset=key_cols, keep="last").sort_values(key_cols).reset_index(drop=True)

    ex = existing.copy()
    for c in all_cols:
        if c not in ex.columns:
            ex[c] = np.nan
    ex = ex[all_cols]

    # Column-wise upsert preserving non-null values from existing when incoming schema only fills a subset of columns
    ex_idx = ex.set_index(key_cols)
    inc_idx = inc.drop_duplicates(subset=key_cols, keep="last").set_index(key_cols)
    combined_index = ex_idx.index.union(inc_idx.index)
    ex_re = ex_idx.reindex(combined_index)
    inc_re = inc_idx.reindex(combined_index)
    for col in all_cols:
        if col in key_cols:
            continue
        inc_vals = inc_re[col]
        ex_vals = ex_re[col]
        if inc_vals.isna().all():
            continue
        if ex_vals.isna().all():
            ex_re[col] = inc_vals
        else:
            ex_re[col] = inc_vals.where(inc_vals.notna(), ex_vals)
    return ex_re.reset_index()[all_cols].sort_values(key_cols).reset_index(drop=True)


def _load_checkpoint(r2_client: r2s.R2LakeClient, enabled: bool) -> Dict[str, Any]:
    if not enabled or not r2_client.is_configured():
        return {"ohlcv-1m": [], "bbo-1m": [], "tbbo": {}, "estimated_spent_usd": 0.0}
    doc, _ = r2_client.get_json(CHECKPOINT_KEY)
    if isinstance(doc, dict):
        doc.setdefault("ohlcv-1m", [])
        doc.setdefault("bbo-1m", [])
        doc.setdefault("tbbo", {})
        doc.setdefault("estimated_spent_usd", 0.0)
        return doc
    return {"ohlcv-1m": [], "bbo-1m": [], "tbbo": {}, "estimated_spent_usd": 0.0}


def _save_checkpoint(r2_client: r2s.R2LakeClient, ckpt: Dict[str, Any], enabled: bool) -> None:
    if not enabled or not r2_client.is_configured():
        return
    ckpt["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    r2_client.put_json(CHECKPOINT_KEY, ckpt)


def _rebuild_consolidated_daily(r2_client: r2s.R2LakeClient) -> Dict[str, Any]:
    keys = sorted(k for k in r2_client.list_keys("orderflow/daily_by_sym/") if k.endswith(".parquet"))
    frames: List[pd.DataFrame] = []
    latest_by_sym: Dict[str, Dict[str, Any]] = {}
    all_dates_min = ""
    all_dates_max = ""
    tbbo_min = ""
    tbbo_max = ""

    for k in keys:
        df = _read_r2_df(r2_client, k)
        if df.empty:
            continue
        frames.append(df)
        df = df.sort_values("date")
        sym = str(df["symbol"].iloc[-1]).upper()
        dmin = str(df["date"].iloc[0])[:10]
        dmax = str(df["date"].iloc[-1])[:10]
        all_dates_min = dmin if not all_dates_min else min(all_dates_min, dmin)
        all_dates_max = dmax if not all_dates_max else max(all_dates_max, dmax)
        tbbo_rows = df[df["of_imbalance_pct"].notna()] if "of_imbalance_pct" in df.columns else pd.DataFrame()
        if not tbbo_rows.empty:
            tmin = str(tbbo_rows["date"].iloc[0])[:10]
            tmax = str(tbbo_rows["date"].iloc[-1])[:10]
            tbbo_min = tmin if not tbbo_min else min(tbbo_min, tmin)
            tbbo_max = tmax if not tbbo_max else max(tbbo_max, tmax)

        # Latest row with any valid orderflow or bars metric
        last_rec = df.iloc[-1].to_dict()
        clean_last: Dict[str, Any] = {}
        for col, val in last_rec.items():
            clean_last[col] = None if (val is None or (isinstance(val, float) and np.isnan(val))) else val
        if "of_imbalance_pct" in df.columns and tbbo_rows.empty is False:
            tb_last = tbbo_rows.iloc[-1]
            for oc in ("of_buy_vol", "of_sell_vol", "of_net_delta", "of_imbalance_pct", "of_whale_net_usd", "of_low_absorption_pct", "of_trade_count"):
                if clean_last.get(oc) is None and pd.notna(tb_last.get(oc)):
                    clean_last[oc] = tb_last.get(oc)
            clean_last["tbbo_latest_date"] = str(tb_last["date"])[:10]
        latest_by_sym[sym] = clean_last

    full_df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=DAILY_COLS)
    if not full_df.empty:
        full_df = full_df.drop_duplicates(subset=["date", "symbol"], keep="last").sort_values(["date", "symbol"]).reset_index(drop=True)
    pq_bytes = _write_r2_df(r2_client, DAILY_ALL_KEY, full_df, DAILY_SCHEMA)
    meta = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dataset": DATASET,
        "credit_cutoff_date": CREDIT_CUTOFF_DATE,
        "symbols_count": len(latest_by_sym),
        "total_daily_rows": int(len(full_df)),
        "parquet_mb": round(pq_bytes / (1024 * 1024), 2),
        "bars_range": f"{all_dates_min}..{all_dates_max}" if all_dates_min else "",
        "tbbo_range": f"{tbbo_min}..{tbbo_max}" if tbbo_min else "",
        "latest_date": all_dates_max,
        "symbols": latest_by_sym,
    }
    r2_client.put_json(LATEST_META_KEY, meta)
    print(
        f"[Orderflow Consolidated] symbols={meta['symbols_count']} rows={meta['total_daily_rows']} "
        f"size={meta['parquet_mb']} MB bars={meta['bars_range']} tbbo={meta['tbbo_range']}",
        flush=True,
    )
    return meta


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill or incrementally update Databento EQUS.MINI 1m + BBO + TBBO orderflow in R2.")
    parser.add_argument("--base-dir", default=SCRIPT_DIR)
    parser.add_argument("--symbols", default="ALL")
    parser.add_argument("--phases", default="ohlcv-1m,bbo-1m,tbbo")
    parser.add_argument("--start-bars", default="2024-01-02")
    parser.add_argument("--start-tbbo", default="2026-01-02")
    parser.add_argument("--end", default="2027-01-01")
    parser.add_argument("--mode", choices=("backfill", "incremental"), default="backfill")
    parser.add_argument("--max-cost-usd", type=float, default=95.0)
    parser.add_argument("--whale-threshold-usd", type=float, default=50000.0)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--no-checkpoint", action="store_true")
    args = parser.parse_args()

    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if args.mode == "incremental" and today_utc >= CREDIT_CUTOFF_DATE:
        print(
            f"[CUTOFF GUARD] today={today_utc} >= CREDIT_CUTOFF_DATE={CREDIT_CUTOFF_DATE}. "
            "Skipping Databento incremental pull to protect credit card from post-credit billing.",
            flush=True,
        )
        return

    r2s.load_dotenv_file(os.path.join(args.base_dir, ".env"))
    api_key = os.environ.get("DATABENTO_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("DATABENTO_API_KEY is missing.")

    r2_client = r2s.R2LakeClient()
    if args.execute and not r2_client.is_configured():
        raise RuntimeError("R2 credentials missing; cannot upload orderflow data.")

    db_client = _load_databento_client(api_key)
    symbols = _load_symbols(args.base_dir, args.symbols)
    phases = [p.strip() for p in args.phases.split(",") if p.strip()]
    use_ckpt = (args.mode == "backfill") and (not args.no_checkpoint)
    ckpt = _load_checkpoint(r2_client, use_ckpt)

    # Clamp end date to live EQUS.MINI dataset range ($0 free metadata call)
    rng = db_client.metadata.get_dataset_range(dataset=DATASET)
    avail_start = str((rng or {}).get("start") or "")[:10]
    avail_end = str((rng or {}).get("end") or "")[:10]
    eff_end = args.end
    if avail_end and eff_end > avail_end:
        eff_end = avail_end
    eff_start_bars = max(args.start_bars, avail_start) if avail_start else args.start_bars
    eff_start_tbbo = max(args.start_tbbo, avail_start) if avail_start else args.start_tbbo

    # Determine incremental start date from R2 latest_orderflow.json if mode == incremental
    if args.mode == "incremental":
        meta_doc, _ = r2_client.get_json(LATEST_META_KEY)
        latest_dt = str((meta_doc or {}).get("latest_date") or "")[:10]
        if latest_dt:
            inc_start = (date.fromisoformat(latest_dt) + timedelta(days=1)).isoformat()
        else:
            inc_start = (date.fromisoformat(today_utc) - timedelta(days=3)).isoformat()
        eff_start_bars = inc_start
        eff_start_tbbo = inc_start
        if inc_start >= eff_end:
            print(f"[Incremental] Already up to date (inc_start={inc_start} >= avail_end={eff_end}).", flush=True)
            return

    print(
        f"[Databento Orderflow] mode={args.mode} dataset={DATASET} avail={avail_start}..{avail_end} "
        f"symbols={len(symbols)} phases={phases} bars={eff_start_bars}..{eff_end} tbbo={eff_start_tbbo}..{eff_end} "
        f"ckpt={'on' if use_ckpt else 'off'}",
        flush=True,
    )

    # Build un-checkpointed job list and compute exact $0 metadata cost quote BEFORE downloading
    plan_cost = 0.0
    jobs_bars: List[Tuple[str, str, str, str]] = []  # (phase, sym, start, end)
    jobs_tbbo: List[Tuple[str, str, str, str, str]] = []  # (sym, month_key, start, end)

    done_ohlcv = set(ckpt.get("ohlcv-1m", []))
    done_bbo = set(ckpt.get("bbo-1m", []))
    done_tbbo: Dict[str, List[str]] = ckpt.get("tbbo", {})

    for ph in phases:
        if ph in ("ohlcv-1m", "bbo-1m"):
            done_set = done_ohlcv if ph == "ohlcv-1m" else done_bbo
            todo_syms = [s for s in symbols if (not use_ckpt or s not in done_set)]
            if todo_syms:
                c = float(
                    db_client.metadata.get_cost(
                        dataset=DATASET,
                        symbols=todo_syms,
                        stype_in="raw_symbol",
                        schema=ph,
                        start=eff_start_bars,
                        end=eff_end,
                    )
                )
                plan_cost += c
                print(f"  [Cost Quote] {ph:<10} | {len(todo_syms):>2} syms | {eff_start_bars}..{eff_end} | ${c:.4f}", flush=True)
                for s in todo_syms:
                    jobs_bars.append((ph, s, eff_start_bars, eff_end))
        elif ph == "tbbo":
            months = _generate_month_ranges(eff_start_tbbo, eff_end)
            tbbo_phase_syms = []
            for s in symbols:
                s_done = set(done_tbbo.get(s, []))
                rem_months = [m for m in months if (not use_ckpt or m[0] not in s_done)]
                if rem_months:
                    tbbo_phase_syms.append(s)
                    for mk, ms, me in rem_months:
                        jobs_tbbo.append((s, mk, ms, me))
            if tbbo_phase_syms:
                c = float(
                    db_client.metadata.get_cost(
                        dataset=DATASET,
                        symbols=tbbo_phase_syms,
                        stype_in="raw_symbol",
                        schema="tbbo",
                        start=eff_start_tbbo,
                        end=eff_end,
                    )
                )
                # Note: if partial checkpointed months exist, upper-bound cost is <= full quote
                plan_cost += c
                print(f"  [Cost Quote] tbbo       | {len(tbbo_phase_syms):>2} syms | {len(jobs_tbbo)} sym-months | ${c:.4f} (upper bound)", flush=True)

    print(f"[Total Estimated Cost] ${plan_cost:.4f} (hard fuse --max-cost-usd=${args.max_cost_usd:.2f})", flush=True)
    if not args.execute:
        print("Estimate-only complete ($0.00 charged). Pass --execute to download.", flush=True)
        return

    if plan_cost > args.max_cost_usd:
        raise RuntimeError(
            f"COST FUSE TRIPPED: estimated ${plan_cost:.4f} exceeds --max-cost-usd=${args.max_cost_usd:.2f}."
        )

    # Execute Phase 1 & 2: ohlcv-1m and bbo-1m (fast per-symbol batch with transient stream retry)
    for ph, sym, st, en in jobs_bars:
        print(f"[Download] {ph} {sym} {st}..{en} ...", flush=True)
        raw_df = _fetch_range_df_with_retry(
            db_client,
            dataset=DATASET,
            symbol=sym,
            schema=ph,
            start=st,
            end=en,
        )
        if ph == "ohlcv-1m":
            intra_inc, daily_inc = _aggregate_ohlcv_1m(raw_df, sym)
        else:
            intra_inc, daily_inc = _aggregate_bbo_1m(raw_df, sym)
        del raw_df
        gc.collect()

        d_key = f"orderflow/daily_by_sym/{sym}.parquet"
        i_key = f"orderflow/intraday_1m/{sym}.parquet"
        d_merged = _merge_update_df(_read_r2_df(r2_client, d_key), daily_inc, ["date", "symbol"], DAILY_COLS)
        i_merged = _merge_update_df(_read_r2_df(r2_client, i_key), intra_inc, ["ts"], INTRADAY_COLS)
        _write_r2_df(r2_client, d_key, d_merged, DAILY_SCHEMA)
        _write_r2_df(r2_client, i_key, i_merged, INTRADAY_SCHEMA)
        print(f"  {sym} {ph}: daily={len(daily_inc)} rows (total={len(d_merged)}), 1m={len(intra_inc)} rows", flush=True)

        if use_ckpt:
            if sym not in ckpt[ph]:
                ckpt[ph].append(sym)
            _save_checkpoint(r2_client, ckpt, True)

    # Execute Phase 3: tbbo streamed month-by-month per symbol (zero OOM, checkpointed every month!)
    cur_sym = None
    d_cache: pd.DataFrame = pd.DataFrame()
    i_cache: pd.DataFrame = pd.DataFrame()
    for idx, (sym, mk, ms, me) in enumerate(jobs_tbbo, 1):
        d_key = f"orderflow/daily_by_sym/{sym}.parquet"
        i_key = f"orderflow/intraday_1m/{sym}.parquet"
        if sym != cur_sym:
            d_cache = _read_r2_df(r2_client, d_key)
            i_cache = _read_r2_df(r2_client, i_key)
            cur_sym = sym

        print(f"[TBBO {idx}/{len(jobs_tbbo)}] {sym} {mk} ({ms}..{me}) ...", flush=True)
        raw_df = _fetch_range_df_with_retry(
            db_client,
            dataset=DATASET,
            symbol=sym,
            schema="tbbo",
            start=ms,
            end=me,
        )
        raw_rows = len(raw_df)
        intra_inc, daily_inc = _aggregate_tbbo_chunk(raw_df, sym, args.whale_threshold_usd)
        del raw_df
        gc.collect()

        d_cache = _merge_update_df(d_cache, daily_inc, ["date", "symbol"], DAILY_COLS)
        i_cache = _merge_update_df(i_cache, intra_inc, ["ts"], INTRADAY_COLS)
        _write_r2_df(r2_client, d_key, d_cache, DAILY_SCHEMA)
        _write_r2_df(r2_client, i_key, i_cache, INTRADAY_SCHEMA)
        print(f"  {sym} {mk}: ticks={raw_rows:,} -> daily={len(daily_inc)} rows, 1m={len(intra_inc)} rows", flush=True)

        if use_ckpt:
            ckpt.setdefault("tbbo", {}).setdefault(sym, [])
            if mk not in ckpt["tbbo"][sym]:
                ckpt["tbbo"][sym].append(mk)
            _save_checkpoint(r2_client, ckpt, True)

    if use_ckpt:
        ckpt["estimated_spent_usd"] = round(float(ckpt.get("estimated_spent_usd", 0.0)) + plan_cost, 4)
        _save_checkpoint(r2_client, ckpt, True)

    _rebuild_consolidated_daily(r2_client)
    print(f"[Databento Orderflow Done] est_cost=${plan_cost:.4f} ts={datetime.now(timezone.utc).isoformat()}", flush=True)


if __name__ == "__main__":
    main()
