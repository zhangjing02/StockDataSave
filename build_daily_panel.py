#!/usr/bin/env python3
"""Build regression-ready Point-in-Time daily feature panel (65 US stocks + ETFs).

All features at date `t` use strictly `<= t` information:
- Macro & breadth joined via causal asof (`obs_date <= t`)
- Options summary joined on exact `dt == t`
- SEC fundamentals joined strictly where `filed_date <= t` (ZERO look-ahead bias)
- Forward return targets are explicitly prefixed `fwd_ret_*`
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import defaultdict
from datetime import date, datetime, timezone
from statistics import pstdev
from typing import Any, Dict, List, Optional, Tuple

import pyarrow as pa

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s

PANEL_SCHEMA = pa.schema(
    [
        ("date", pa.string()),
        ("symbol", pa.string()),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("volume", pa.float64()),
        # Causal technical & pattern factors
        ("ret_1d", pa.float64()),
        ("ret_5d", pa.float64()),
        ("ret_20d", pa.float64()),
        ("ret_60d", pa.float64()),
        ("vol_20d_ann", pa.float64()),
        ("atr_14_pct", pa.float64()),
        ("vol_ratio_5d", pa.float64()),
        ("dist_ma20_pct", pa.float64()),
        ("dist_ma50_pct", pa.float64()),
        ("dist_ma200_pct", pa.float64()),
        ("rsi_14", pa.float64()),
        ("lower_shadow_ratio", pa.float64()),
        ("lower_shadow_pct", pa.float64()),
        ("alpha_vs_spy_20d", pa.float64()),
        # Explicit forward regression labels
        ("fwd_ret_1d", pa.float64()),
        ("fwd_ret_4d", pa.float64()),
        ("fwd_ret_5d", pa.float64()),
        ("fwd_ret_20d", pa.float64()),
        # Causal FRED macro & breadth (asof <= date)
        ("vix", pa.float64()),
        ("dgs10", pa.float64()),
        ("dgs2", pa.float64()),
        ("t10y2y", pa.float64()),
        ("hy_oas", pa.float64()),
        ("dxy", pa.float64()),
        ("breadth_pct_ma50", pa.float64()),
        ("breadth_adv_dec", pa.float64()),
        # Options daily factors (exact dt == date)
        ("opt_pc_vol_ratio", pa.float64()),
        ("opt_pc_oi_ratio", pa.float64()),
        ("opt_iv_atm_30d", pa.float64()),
        ("opt_iv_skew_25d", pa.float64()),
        ("opt_net_gex", pa.float64()),
        ("opt_max_pain_dist_pct", pa.float64()),
        ("opt_net_delta_oi", pa.int64()),
        # Point-in-Time SEC EDGAR fundamentals (filed_date <= date)
        ("pit_filed_date", pa.string()),
        ("pit_eps_diluted", pa.float64()),
        ("pit_rev_yoy_pct", pa.float64()),
        ("pit_net_margin_pct", pa.float64()),
        ("pit_debt_to_equity", pa.float64()),
        ("pit_days_since_filing", pa.int32()),
        # FINRA Reg SHO daily short-sale volume factors (exact dt == date)
        ("short_ratio_pct", pa.float64()),
        ("short_exempt_ratio_pct", pa.float64()),
        ("short_ratio_z20", pa.float64()),
        # SEC Form 4 insider open-market trade signals (strictly filing_date <= date)
        ("insider_net_usd_30d", pa.float64()),
        ("insider_buy_cnt_90d", pa.int32()),
        ("insider_sell_cnt_90d", pa.int32()),
        # Databento EQUS.MINI high-precision 1m, BBO & TBBO orderflow (exact dt == date)
        ("close_vs_vwap_pct", pa.float64()),
        ("rv_1m_ann", pa.float64()),
        ("low_recovery_vol_share", pa.float64()),
        ("avg_spread_bps", pa.float64()),
        ("bbo_obi_mean", pa.float64()),
        ("bbo_obi_close30m", pa.float64()),
        ("of_imbalance_pct", pa.float64()),
        ("of_whale_net_usd", pa.float64()),
        ("of_low_absorption_pct", pa.float64()),
    ]
)

FRED_COL_MAP = {
    "VIXCLS": "vix",
    "DGS10": "dgs10",
    "DGS2": "dgs2",
    "T10Y2Y": "t10y2y",
    "BAMLH0A0HYM2": "hy_oas",
    "DTWEXBGS": "dxy",
}


def _r(v: Optional[float], nd: int = 4) -> Optional[float]:
    if v is None or math.isnan(v) or math.isinf(v):
        return None
    return round(v, nd)


def _days_diff(older: str, newer: str) -> int:
    try:
        return (date.fromisoformat(newer[:10]) - date.fromisoformat(older[:10])).days
    except ValueError:
        return 9999


def _asof_lookup(sorted_items: List[Tuple[str, Any]], target_dt: str, ptr: int, max_stale_days: int = 10) -> Tuple[Optional[Any], int]:
    """Advance monotonic pointer to latest item with item[0] <= target_dt."""
    n = len(sorted_items)
    if n == 0:
        return None, ptr
    while ptr + 1 < n and sorted_items[ptr + 1][0] <= target_dt:
        ptr += 1
    if ptr >= 0 and sorted_items[ptr][0] <= target_dt:
        if max_stale_days <= 0 or _days_diff(sorted_items[ptr][0], target_dt) <= max_stale_days:
            return sorted_items[ptr][1], ptr
    return None, ptr


def build_symbol_rows(
    sym: str,
    bars: List[Dict[str, Any]],
    spy_ret20: Dict[str, float],
    fred_by_col: Dict[str, List[Tuple[str, float]]],
    breadth_list: List[Tuple[str, Dict[str, Any]]],
    opt_by_dt: Dict[str, Dict[str, Any]],
    pit_filings: List[Dict[str, Any]],
    short_by_dt: Optional[Dict[str, Dict[str, Any]]] = None,
    insider_txs: Optional[List[Dict[str, Any]]] = None,
    orderflow_by_dt: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    n = len(bars)
    if n < 2:
        return []
    closes = [float(b["close"]) for b in bars]
    opens = [float(b["open"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    vols = [float(b.get("volume", 0.0)) for b in bars]
    dates = [str(b["date"])[:10] for b in bars]

    rets: List[Optional[float]] = [None]
    trs: List[float] = [highs[0] - lows[0]]
    gains: List[float] = [0.0]
    losses: List[float] = [0.0]
    for i in range(1, n):
        pc = closes[i - 1]
        rets.append((closes[i] / pc - 1.0) if pc > 0 else None)
        trs.append(max(highs[i] - lows[i], abs(highs[i] - pc), abs(lows[i] - pc)))
        chg = closes[i] - pc
        gains.append(max(0.0, chg))
        losses.append(max(0.0, -chg))

    # Strict causal sort for PIT filings (filed_date ascending, tie-break period_end ascending)
    sorted_filings = sorted(pit_filings, key=lambda f: (str(f.get("filed_date") or ""), str(f.get("period_end") or "")))
    filing_items = [(str(f.get("filed_date") or "")[:10], f) for f in sorted_filings if f.get("filed_date")]
    filing_ptr = -1

    short_map = short_by_dt or {}
    of_map = orderflow_by_dt or {}
    sorted_ins = sorted(insider_txs or [], key=lambda x: str(x.get("filing_date") or ""))
    ins_hi = 0
    ins_lo30 = 0
    ins_lo90 = 0
    ins_net30 = 0.0
    ins_buy90 = 0
    ins_sell90 = 0
    ins_dates_ordinal = []
    for x in sorted_ins:
        try:
            ins_dates_ordinal.append(date.fromisoformat(str(x.get("filing_date") or "")[:10]).toordinal())
        except ValueError:
            ins_dates_ordinal.append(-999999)

    fred_ptrs = {col: -1 for col in fred_by_col}
    breadth_ptr = -1

    sum20 = sum50 = sum200 = sum_tr14 = sum_vol5 = 0.0
    avg_gain: Optional[float] = None
    avg_loss: Optional[float] = None

    rows: List[Dict[str, Any]] = []
    for i in range(n):
        dt = dates[i]
        o, h, l, c, v = opens[i], highs[i], lows[i], closes[i], vols[i]
        sum20 += c
        sum50 += c
        sum200 += c
        sum_tr14 += trs[i]
        sum_vol5 += v
        if i >= 20:
            sum20 -= closes[i - 20]
        if i >= 50:
            sum50 -= closes[i - 50]
        if i >= 200:
            sum200 -= closes[i - 200]
        if i >= 14:
            sum_tr14 -= trs[i - 14]
        if i >= 5:
            sum_vol5 -= vols[i - 5]

        # Wilder RSI(14)
        rsi14: Optional[float] = None
        if i == 14:
            avg_gain = sum(gains[1:15]) / 14.0
            avg_loss = sum(losses[1:15]) / 14.0
        elif i > 14 and avg_gain is not None and avg_loss is not None:
            avg_gain = (avg_gain * 13.0 + gains[i]) / 14.0
            avg_loss = (avg_loss * 13.0 + losses[i]) / 14.0
        if avg_gain is not None and avg_loss is not None:
            rsi14 = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))

        r1 = (rets[i] * 100.0) if rets[i] is not None else None
        r5 = ((c / closes[i - 5] - 1.0) * 100.0) if (i >= 5 and closes[i - 5] > 0) else None
        r20 = ((c / closes[i - 20] - 1.0) * 100.0) if (i >= 20 and closes[i - 20] > 0) else None
        r60 = ((c / closes[i - 60] - 1.0) * 100.0) if (i >= 60 and closes[i - 60] > 0) else None

        vol20: Optional[float] = None
        if i >= 20:
            win = [x for x in rets[i - 19 : i + 1] if x is not None]
            if len(win) >= 15:
                vol20 = pstdev(win) * math.sqrt(252.0) * 100.0

        atr14_pct = ((sum_tr14 / 14.0) / c * 100.0) if (i >= 13 and c > 0) else None
        vol_ratio5 = (v / (sum_vol5 / 5.0)) if (i >= 4 and sum_vol5 > 0) else None
        d_ma20 = ((c / (sum20 / 20.0) - 1.0) * 100.0) if (i >= 19 and sum20 > 0) else None
        d_ma50 = ((c / (sum50 / 50.0) - 1.0) * 100.0) if (i >= 49 and sum50 > 0) else None
        d_ma200 = ((c / (sum200 / 200.0) - 1.0) * 100.0) if (i >= 199 and sum200 > 0) else None

        rng = h - l
        low_shadow = max(0.0, min(o, c) - l)
        ls_ratio = (low_shadow / rng) if rng > 1e-9 else 0.0
        ls_pct = (low_shadow / c * 100.0) if c > 0 else 0.0
        alpha20 = (r20 - spy_ret20[dt]) if (r20 is not None and dt in spy_ret20) else None

        fwd1 = ((closes[i + 1] / c - 1.0) * 100.0) if (i + 1 < n and c > 0) else None
        fwd4 = ((closes[i + 4] / c - 1.0) * 100.0) if (i + 4 < n and c > 0) else None
        fwd5 = ((closes[i + 5] / c - 1.0) * 100.0) if (i + 5 < n and c > 0) else None
        fwd20 = ((closes[i + 20] / c - 1.0) * 100.0) if (i + 20 < n and c > 0) else None

        # Causal macro & breadth asof
        macro_vals: Dict[str, Optional[float]] = {}
        for col, items in fred_by_col.items():
            val, fred_ptrs[col] = _asof_lookup(items, dt, fred_ptrs[col], max_stale_days=14)
            macro_vals[col] = _r(val, 4)

        b_item, breadth_ptr = _asof_lookup(breadth_list, dt, breadth_ptr, max_stale_days=7)
        opt_item = opt_by_dt.get(dt)

        # Causal PIT SEC filing join (strictly filed_date <= dt)
        pit_item, filing_ptr = _asof_lookup(filing_items, dt, filing_ptr, max_stale_days=0)
        pit_days: Optional[int] = None
        if pit_item:
            fd = str(pit_item.get("filed_date") or "")[:10]
            pit_days = _days_diff(fd, dt) if fd else None

        # FINRA short ratio (exact date)
        sh_item = short_map.get(dt)
        of_item = of_map.get(dt)

        # Causal rolling Form 4 insider window (strictly filing_date <= dt)
        dt_ord = date.fromisoformat(dt).toordinal() if len(dt) == 10 else -1
        if sorted_ins and dt_ord > 0:
            while ins_hi < len(sorted_ins) and ins_dates_ordinal[ins_hi] <= dt_ord:
                tx = sorted_ins[ins_hi]
                val_signed = float(tx.get("value_usd") or 0.0) * (1.0 if tx.get("tx_code") == "P" else -1.0)
                ins_net30 += val_signed
                if tx.get("tx_code") == "P":
                    ins_buy90 += 1
                else:
                    ins_sell90 += 1
                ins_hi += 1
            while ins_lo30 < ins_hi and (dt_ord - ins_dates_ordinal[ins_lo30]) > 30:
                tx = sorted_ins[ins_lo30]
                val_signed = float(tx.get("value_usd") or 0.0) * (1.0 if tx.get("tx_code") == "P" else -1.0)
                ins_net30 -= val_signed
                ins_lo30 += 1
            while ins_lo90 < ins_hi and (dt_ord - ins_dates_ordinal[ins_lo90]) > 90:
                tx = sorted_ins[ins_lo90]
                if tx.get("tx_code") == "P":
                    ins_buy90 -= 1
                else:
                    ins_sell90 -= 1
                ins_lo90 += 1

        rows.append(
            {
                "date": dt,
                "symbol": sym,
                "open": _r(o, 4),
                "high": _r(h, 4),
                "low": _r(l, 4),
                "close": _r(c, 4),
                "volume": v,
                "ret_1d": _r(r1, 4),
                "ret_5d": _r(r5, 4),
                "ret_20d": _r(r20, 4),
                "ret_60d": _r(r60, 4),
                "vol_20d_ann": _r(vol20, 2),
                "atr_14_pct": _r(atr14_pct, 3),
                "vol_ratio_5d": _r(vol_ratio5, 3),
                "dist_ma20_pct": _r(d_ma20, 3),
                "dist_ma50_pct": _r(d_ma50, 3),
                "dist_ma200_pct": _r(d_ma200, 3),
                "rsi_14": _r(rsi14, 2),
                "lower_shadow_ratio": _r(ls_ratio, 4),
                "lower_shadow_pct": _r(ls_pct, 3),
                "alpha_vs_spy_20d": _r(alpha20, 4),
                "fwd_ret_1d": _r(fwd1, 4),
                "fwd_ret_4d": _r(fwd4, 4),
                "fwd_ret_5d": _r(fwd5, 4),
                "fwd_ret_20d": _r(fwd20, 4),
                "vix": macro_vals.get("vix"),
                "dgs10": macro_vals.get("dgs10"),
                "dgs2": macro_vals.get("dgs2"),
                "t10y2y": macro_vals.get("t10y2y"),
                "hy_oas": macro_vals.get("hy_oas"),
                "dxy": macro_vals.get("dxy"),
                "breadth_pct_ma50": b_item.get("pct_above_ma50") if b_item else None,
                "breadth_adv_dec": b_item.get("adv_dec_ratio") if b_item else None,
                "opt_pc_vol_ratio": opt_item.get("pc_vol_ratio") if opt_item else None,
                "opt_pc_oi_ratio": opt_item.get("pc_oi_ratio") if opt_item else None,
                "opt_iv_atm_30d": opt_item.get("iv_atm_30d") if opt_item else None,
                "opt_iv_skew_25d": opt_item.get("iv_skew_25d") if opt_item else None,
                "opt_net_gex": opt_item.get("net_gex") if opt_item else None,
                "opt_max_pain_dist_pct": opt_item.get("max_pain_dist_pct") if opt_item else None,
                "opt_net_delta_oi": int(opt_item["net_delta_oi"]) if (opt_item and opt_item.get("net_delta_oi") is not None) else None,
                "pit_filed_date": str(pit_item.get("filed_date") or "")[:10] if pit_item else None,
                "pit_eps_diluted": pit_item.get("eps_diluted") if pit_item else None,
                "pit_rev_yoy_pct": pit_item.get("rev_yoy_pct") if pit_item else None,
                "pit_net_margin_pct": pit_item.get("net_margin_pct") if pit_item else None,
                "pit_debt_to_equity": pit_item.get("debt_to_equity") if pit_item else None,
                "pit_days_since_filing": pit_days,
                "short_ratio_pct": sh_item.get("short_ratio_pct") if sh_item else None,
                "short_exempt_ratio_pct": sh_item.get("short_exempt_ratio_pct") if sh_item else None,
                "short_ratio_z20": sh_item.get("short_ratio_z20") if sh_item else None,
                "insider_net_usd_30d": round(ins_net30, 2) if sorted_ins else None,
                "insider_buy_cnt_90d": int(ins_buy90) if sorted_ins else 0,
                "insider_sell_cnt_90d": int(ins_sell90) if sorted_ins else 0,
                "close_vs_vwap_pct": of_item.get("close_vs_vwap_pct") if of_item else None,
                "rv_1m_ann": of_item.get("rv_1m_ann") if of_item else None,
                "low_recovery_vol_share": of_item.get("low_recovery_vol_share") if of_item else None,
                "avg_spread_bps": of_item.get("avg_spread_bps") if of_item else None,
                "bbo_obi_mean": of_item.get("bbo_obi_mean") if of_item else None,
                "bbo_obi_close30m": of_item.get("bbo_obi_close30m") if of_item else None,
                "of_imbalance_pct": of_item.get("of_imbalance_pct") if of_item else None,
                "of_whale_net_usd": of_item.get("of_whale_net_usd") if of_item else None,
                "of_low_absorption_pct": of_item.get("of_low_absorption_pct") if of_item else None,
            }
        )
    return rows


def build_panel(base_dir: str = SCRIPT_DIR, dry_run: bool = False) -> Dict[str, Any]:
    r2s.load_dotenv_file(os.path.join(base_dir, ".env"))
    client = r2s.R2LakeClient()
    if not dry_run and not client.is_configured():
        raise RuntimeError("R2 credentials missing; configure .env or environment variables.")

    data_dir = os.path.join(base_dir, "data")
    wl, _ = client.get_json("meta/watch_list.json", os.path.join(base_dir, "watch_list.json"))
    us_syms = list(dict.fromkeys(list((wl or {}).get("stocks", [])) + list((wl or {}).get("etfs", []))))

    # Load macro FRED & breadth
    fred_rows, _ = client.get_parquet_rows("macro/fred_daily.parquet", use_cache=False)
    fred_by_col: Dict[str, List[Tuple[str, float]]] = {col: [] for col in FRED_COL_MAP.values()}
    for r in fred_rows:
        col = FRED_COL_MAP.get(str(r.get("series_id") or ""))
        if col and r.get("value") is not None:
            fred_by_col[col].append((str(r["date"])[:10], float(r["value"])))
    for col in fred_by_col:
        fred_by_col[col].sort(key=lambda x: x[0])

    breadth_rows, _ = client.get_parquet_rows("macro/breadth_daily.parquet", use_cache=False)
    breadth_list = sorted([(str(r["date"])[:10], r) for r in breadth_rows], key=lambda x: x[0])

    # Load PIT fundamentals
    pit_rows, _ = client.get_parquet_rows("fundamentals/pit_financials.parquet", use_cache=False)
    pit_by_sym: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for pr in pit_rows:
        pit_by_sym[str(pr.get("symbol") or "").upper()].append(pr)

    # Load FINRA short volume & SEC Form 4 insider trades
    short_rows, _ = client.get_parquet_rows("short_volume/finra_daily.parquet", use_cache=False)
    short_by_sym_dt: Dict[str, Dict[str, Dict[str, Any]]] = defaultdict(dict)
    for sr in short_rows:
        short_by_sym_dt[str(sr.get("symbol") or "").upper()][str(sr.get("date") or "")[:10]] = sr

    ins_rows, _ = client.get_parquet_rows("fundamentals/insider_form4.parquet", use_cache=False)
    ins_by_sym: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for ir in ins_rows:
        ins_by_sym[str(ir.get("symbol") or "").upper()].append(ir)

    # Load Databento EQUS.MINI daily orderflow aggregates
    of_rows, _ = client.get_parquet_rows("orderflow/daily_orderflow.parquet", use_cache=False)
    of_by_sym_dt: Dict[str, Dict[str, Dict[str, Any]]] = defaultdict(dict)
    for orow in of_rows:
        of_by_sym_dt[str(orow.get("symbol") or "").upper()][str(orow.get("date") or "")[:10]] = orow

    # SPY 20d return lookup
    spy_bars, _ = client.get_bars("SPY", tf="1d", local_data_dir=data_dir)
    spy_ret20: Dict[str, float] = {}
    for i in range(20, len(spy_bars)):
        c0 = float(spy_bars[i - 20]["close"])
        c1 = float(spy_bars[i]["close"])
        if c0 > 0:
            spy_ret20[str(spy_bars[i]["date"])[:10]] = (c1 / c0 - 1.0) * 100.0

    all_panel: List[Dict[str, Any]] = []
    for sym in us_syms:
        bars, _ = client.get_bars(sym, tf="1d", local_data_dir=data_dir)
        if len(bars) < 2:
            continue
        opt_hist, _ = client.get_parquet_rows(f"options/summary/{sym}.parquet", use_cache=False)
        opt_by_dt = {str(r["dt"])[:10]: r for r in opt_hist if r.get("dt")}
        sym_rows = build_symbol_rows(
            sym, bars, spy_ret20, fred_by_col, breadth_list, opt_by_dt, pit_by_sym.get(sym, []),
            short_by_dt=short_by_sym_dt.get(sym), insider_txs=ins_by_sym.get(sym),
            orderflow_by_dt=of_by_sym_dt.get(sym),
        )
        all_panel.extend(sym_rows)

    all_panel.sort(key=lambda r: (r["date"], r["symbol"]))
    n_rows = len(all_panel)
    date_min = all_panel[0]["date"] if all_panel else ""
    date_max = all_panel[-1]["date"] if all_panel else ""

    # Column non-null coverage stats
    non_null_pct: Dict[str, float] = {}
    for col in ("alpha_vs_spy_20d", "vix", "t10y2y", "breadth_pct_ma50", "opt_iv_atm_30d", "pit_eps_diluted", "pit_rev_yoy_pct", "short_ratio_pct", "insider_net_usd_30d", "rv_1m_ann", "bbo_obi_mean", "of_imbalance_pct", "fwd_ret_4d"):
        cnt = sum(1 for r in all_panel if r.get(col) is not None)
        non_null_pct[col] = round(cnt / n_rows * 100.0, 2) if n_rows > 0 else 0.0

    pq_bytes = 0
    if not dry_run and all_panel:
        tbl = pa.table({f.name: pa.array([r.get(f.name) for r in all_panel], type=f.type) for f in PANEL_SCHEMA}, schema=PANEL_SCHEMA)
        pq_bytes = client.put_parquet_table("features/daily_panel.parquet", tbl)

    meta = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rows": n_rows,
        "symbols": len(set(r["symbol"] for r in all_panel)),
        "date_min": date_min,
        "date_max": date_max,
        "parquet_mb": round(pq_bytes / (1024 * 1024), 2),
        "columns": [f.name for f in PANEL_SCHEMA],
        "non_null_pct": non_null_pct,
    }
    if not dry_run:
        raw = json.dumps(meta, ensure_ascii=False, allow_nan=False).encode("utf-8")
        client.put_bytes("features/panel_meta.json", raw, content_type="application/json; charset=utf-8")

    print(
        f"[Panel Build Done] rows={n_rows} symbols={meta['symbols']} range={date_min}..{date_max} "
        f"size={meta['parquet_mb']} MB non_null={non_null_pct}",
        flush=True,
    )
    return meta


def main() -> None:
    parser = argparse.ArgumentParser(description="Build regression-ready PIT daily feature panel in R2.")
    parser.add_argument("--base-dir", default=SCRIPT_DIR)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    build_panel(base_dir=args.base_dir, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
