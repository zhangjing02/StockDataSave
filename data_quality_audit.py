#!/usr/bin/env python3
"""Data lake completeness, freshness, and integrity auditor -> R2 reports/data_quality.json."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Set

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s

EXPECTED_MACRO_SERIES = 12


def _asset_class(sym: str) -> str:
    s = sym.upper()
    if s.endswith((".SS", ".SZ")):
        return "cn"
    if "-" in s:
        return "crypto"
    return "us"


def _days_between(older: str, newer: str) -> int:
    try:
        return max(0, (date.fromisoformat(newer[:10]) - date.fromisoformat(older[:10])).days)
    except ValueError:
        return 999


def audit_lake(base_dir: str = SCRIPT_DIR, dry_run: bool = False) -> Dict[str, Any]:
    r2s.load_dotenv_file(os.path.join(base_dir, ".env"))
    client = r2s.R2LakeClient()
    data_dir = os.path.join(base_dir, "data")

    wl, _ = client.get_json("meta/watch_list.json", os.path.join(base_dir, "watch_list.json"))
    sm, _ = client.get_json("meta/sector_map.json", os.path.join(base_dir, "sector_map.json"))
    target_syms: List[str] = []
    if isinstance(wl, dict):
        for k in ("stocks", "cn_stocks", "etfs", "crypto"):
            target_syms.extend(list(wl.get(k, [])))
    us_target_count = len(set(list((wl or {}).get("stocks", [])) + list((wl or {}).get("etfs", []))))
    us_stock_count = len(set(list((wl or {}).get("stocks", []))))
    if isinstance(sm, dict):
        target_syms.extend(list((sm.get("benchmarks") or {}).keys()))
    target_syms = list(dict.fromkeys([s.strip() for s in target_syms if str(s).strip()]))

    # Index R2 bar keys for fast TF presence checks
    r2_bar_keys: Set[str] = set()
    if client.is_configured():
        try:
            r2_bar_keys = set(client.list_keys("bars/"))
        except Exception:
            r2_bar_keys = set()

    sym_stats: Dict[str, Dict[str, Any]] = {}
    asset_max_dt: Dict[str, str] = {"us": "", "cn": "", "crypto": ""}
    cal_spy: Set[str] = set()
    cal_cn: Set[str] = set()
    bar_cache: Dict[str, List[Dict[str, Any]]] = {}

    for sym in target_syms:
        bars, src = client.get_bars(sym, tf="1d", local_data_dir=data_dir)
        bar_cache[sym] = bars
        ac = _asset_class(sym)
        if bars:
            last_dt = str(bars[-1]["date"])[:10]
            if last_dt > asset_max_dt[ac]:
                asset_max_dt[ac] = last_dt
            if sym == "SPY":
                cal_spy = set(str(b["date"])[:10] for b in bars[-252:])
            elif sym == "000300.SS":
                cal_cn = set(str(b["date"])[:10] for b in bars[-252:])
        sym_stats[sym] = {"asset_class": ac, "source": src, "rows": len(bars)}

    issues: List[Dict[str, str]] = []
    bars_ok = 0
    total_ohlc_err = 0
    total_jumps = 0
    tf_coverage = {tf: 0 for tf in ("1d", "1wk", "1mo", "5m", "1m")}

    for sym in target_syms:
        bars = bar_cache[sym]
        st = sym_stats[sym]
        ac = st["asset_class"]
        for tf in ("1d", "1wk", "1mo", "5m", "1m"):
            present = (f"bars/{tf}/{sym}.parquet" in r2_bar_keys) or os.path.isfile(os.path.join(data_dir, f"{sym}_{tf}.csv"))
            if present:
                tf_coverage[tf] += 1

        if not bars:
            issues.append({"severity": "error", "domain": "bars", "symbol": sym, "message": "Missing 1d bar data"})
            continue

        first_dt = str(bars[0]["date"])[:10]
        last_dt = str(bars[-1]["date"])[:10]
        lag_days = _days_between(last_dt, asset_max_dt[ac]) if asset_max_dt[ac] else 0
        ohlc_bad = 0
        zero_vol = 0
        jumps = 0
        dates_set: Set[str] = set()
        prev_c: float | None = None
        for b in bars:
            o, h, l, c, v = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"]), float(b.get("volume", 0.0))
            dates_set.add(str(b["date"])[:10])
            if l <= 0 or c <= 0 or h < max(o, c) - 1e-6 or l > min(o, c) + 1e-6:
                ohlc_bad += 1
            if v <= 0:
                zero_vol += 1
            if prev_c and prev_c > 0 and abs(c / prev_c - 1.0) > 0.45:
                jumps += 1
            prev_c = c

        missing_td = 0
        if ac == "us" and cal_spy and sym != "SPY":
            missing_td = len([d for d in cal_spy if d >= first_dt and d not in dates_set])
        elif ac == "cn" and cal_cn and sym != "000300.SS":
            missing_td = len([d for d in cal_cn if d >= first_dt and d not in dates_set])

        total_ohlc_err += ohlc_bad
        total_jumps += jumps
        st.update(
            {
                "first_date": first_dt,
                "latest_date": last_dt,
                "lag_days": lag_days,
                "ohlc_violations": ohlc_bad,
                "zero_vol_pct": round(zero_vol / len(bars) * 100.0, 2),
                "extreme_jumps": jumps,
                "missing_td_252": missing_td,
            }
        )
        if lag_days > 5:
            issues.append({"severity": "warn", "domain": "bars", "symbol": sym, "message": f"1d stale by {lag_days}d (latest {last_dt})"})
        else:
            bars_ok += 1
        if ohlc_bad > 0:
            issues.append({"severity": "warn", "domain": "bars", "symbol": sym, "message": f"{ohlc_bad} OHLC integrity violations"})
        if missing_td >= 5:
            issues.append({"severity": "warn", "domain": "bars", "symbol": sym, "message": f"Missing {missing_td} trading days vs benchmark in last 252"})
        if jumps > 0:
            issues.append({"severity": "warn", "domain": "bars", "symbol": sym, "message": f"{jumps} price jumps >45% (check split adjustment)"})

    # Audit Macro
    macro_doc, _ = client.get_json("macro/latest_macro.json")
    today_str = date.today().strftime("%Y-%m-%d")
    macro_count = 0
    macro_stale: List[str] = []
    macro_latest_dt = ""
    if isinstance(macro_doc, dict):
        ser = macro_doc.get("series") or {}
        macro_count = len(ser)
        for sid, meta in ser.items():
            ldt = str(meta.get("latest_date") or "")
            if ldt > macro_latest_dt:
                macro_latest_dt = ldt
            if ldt and _days_between(ldt, today_str) > 10:
                macro_stale.append(sid)
    if macro_count < EXPECTED_MACRO_SERIES:
        issues.append(
            {
                "severity": "warn" if macro_count > 0 else "error",
                "domain": "macro",
                "symbol": "FRED",
                "message": f"Macro series {macro_count}/{EXPECTED_MACRO_SERIES} present",
            }
        )
    if macro_stale:
        issues.append({"severity": "warn", "domain": "macro", "symbol": ",".join(macro_stale), "message": "Macro series older than 10 days"})

    # Audit Options
    opt_doc, _ = client.get_json("options/latest_summary.json")
    opt_covered = 0
    opt_contracts = 0
    opt_greeks_cov = 0.0
    opt_latest_dt = ""
    opt_mode = ""
    if isinstance(opt_doc, dict):
        opt_covered = len(opt_doc.get("symbols") or {})
        opt_contracts = int(opt_doc.get("total_contracts") or 0)
        opt_greeks_cov = float(opt_doc.get("avg_greeks_coverage_pct") or 0.0)
        opt_latest_dt = str(opt_doc.get("latest_dt") or "")
        opt_mode = str(opt_doc.get("snapshot_mode") or "")
    if opt_covered == 0:
        issues.append({"severity": "warn", "domain": "options", "symbol": "ALL", "message": "No options chain snapshots in R2 yet"})
    elif opt_covered < us_target_count:
        issues.append({"severity": "warn", "domain": "options", "symbol": "OPTIONS", "message": f"Options coverage {opt_covered}/{us_target_count} symbols"})

    # Audit PIT Fundamentals & Regression Panel
    fund_doc, _ = client.get_json("fundamentals/latest_fundamentals.json")
    fund_covered = len((fund_doc or {}).get("symbols") or {}) if isinstance(fund_doc, dict) else 0
    fund_rows = int((fund_doc or {}).get("total_rows") or 0) if isinstance(fund_doc, dict) else 0
    fund_ca = int((fund_doc or {}).get("corporate_actions_count") or 0) if isinstance(fund_doc, dict) else 0
    fund_gen = str((fund_doc or {}).get("generated_at") or "") if isinstance(fund_doc, dict) else ""

    panel_doc, _ = client.get_json("features/panel_meta.json")
    panel_rows = int((panel_doc or {}).get("rows") or 0) if isinstance(panel_doc, dict) else 0
    panel_syms = int((panel_doc or {}).get("symbols") or 0) if isinstance(panel_doc, dict) else 0
    panel_mb = float((panel_doc or {}).get("parquet_mb") or 0.0) if isinstance(panel_doc, dict) else 0.0
    panel_min = str((panel_doc or {}).get("date_min") or "") if isinstance(panel_doc, dict) else ""
    panel_max = str((panel_doc or {}).get("date_max") or "") if isinstance(panel_doc, dict) else ""
    panel_gen = str((panel_doc or {}).get("generated_at") or "") if isinstance(panel_doc, dict) else ""

    short_doc, _ = client.get_json("short_volume/latest_short.json")
    short_info = {
        "symbols": int((short_doc or {}).get("symbols_count") or 0) if isinstance(short_doc, dict) else 0,
        "total_rows": int((short_doc or {}).get("total_rows") or 0) if isinstance(short_doc, dict) else 0,
        "latest_date": str((short_doc or {}).get("latest_date") or "") if isinstance(short_doc, dict) else "",
    }
    ins_doc, _ = client.get_json("fundamentals/latest_insiders.json")
    ins_info = {
        "symbols": int((ins_doc or {}).get("symbols_count") or 0) if isinstance(ins_doc, dict) else 0,
        "total_rows": int((ins_doc or {}).get("total_rows") or 0) if isinstance(ins_doc, dict) else 0,
    }
    of_doc, _ = client.get_json("orderflow/latest_orderflow.json")
    of_info = {
        "symbols": int((of_doc or {}).get("symbols_count") or 0) if isinstance(of_doc, dict) else 0,
        "total_daily_rows": int((of_doc or {}).get("total_daily_rows") or 0) if isinstance(of_doc, dict) else 0,
        "bars_range": str((of_doc or {}).get("bars_range") or "") if isinstance(of_doc, dict) else "",
        "tbbo_range": str((of_doc or {}).get("tbbo_range") or "") if isinstance(of_doc, dict) else "",
        "latest_date": str((of_doc or {}).get("latest_date") or "") if isinstance(of_doc, dict) else "",
    }

    # Weighted health score (0..100)
    bar_score = (bars_ok / max(len(target_syms), 1)) * 55.0
    tf_score = (sum(tf_coverage.values()) / max(len(target_syms) * 5, 1)) * 15.0
    macro_score = min(1.0, macro_count / EXPECTED_MACRO_SERIES) * 15.0
    opt_score = min(1.0, opt_covered / max(us_target_count, 1)) * 15.0
    penalty = min(15.0, total_ohlc_err * 0.2 + total_jumps * 0.5)
    health_score = round(max(0.0, min(100.0, bar_score + tf_score + macro_score + opt_score - penalty)), 1)
    status = "healthy" if health_score >= 85 else ("degraded" if health_score >= 60 else "warning")

    report: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": status,
        "health_score": health_score,
        "bars": {
            "total_symbols": len(target_syms),
            "fresh_1d_symbols": bars_ok,
            "asset_latest_dates": asset_max_dt,
            "tf_coverage": tf_coverage,
            "ohlc_violations_total": total_ohlc_err,
            "extreme_jumps_total": total_jumps,
        },
        "macro": {
            "series_count": macro_count,
            "expected_series": EXPECTED_MACRO_SERIES,
            "latest_date": macro_latest_dt,
            "stale_series": macro_stale,
        },
        "options": {
            "covered_symbols": opt_covered,
            "target_symbols": us_target_count,
            "total_contracts": opt_contracts,
            "avg_greeks_coverage_pct": opt_greeks_cov,
            "latest_dt": opt_latest_dt,
            "snapshot_mode": opt_mode,
        },
        "fundamentals": {
            "covered_symbols": fund_covered,
            "target_symbols": us_stock_count,
            "total_rows": fund_rows,
            "corporate_actions_count": fund_ca,
            "generated_at": fund_gen,
        },
        "panel": {
            "rows": panel_rows,
            "symbols": panel_syms,
            "date_min": panel_min,
            "date_max": panel_max,
            "parquet_mb": panel_mb,
            "generated_at": panel_gen,
        },
        "short_volume": short_info,
        "insiders": ins_info,
        "orderflow": of_info,
        "issue_count": len(issues),
        "issues": issues[:80],
    }

    os.makedirs(data_dir, exist_ok=True)
    local_out = os.path.join(data_dir, "data_quality.json")
    with open(local_out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    if not dry_run and client.is_configured():
        client.put_json("reports/data_quality.json", report)

    print(
        f"[Quality Audit] score={health_score} status={status} bars={bars_ok}/{len(target_syms)} "
        f"macro={macro_count}/{EXPECTED_MACRO_SERIES} options={opt_covered}/{us_target_count} issues={len(issues)}",
        flush=True,
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Audit R2 data lake completeness, freshness, and integrity.")
    parser.add_argument("--base-dir", default=SCRIPT_DIR)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    audit_lake(base_dir=args.base_dir, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
