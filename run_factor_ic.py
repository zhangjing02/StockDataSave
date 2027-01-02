#!/usr/bin/env python3
"""3-Year Cross-Sectional Factor IC, Quintile Spread & Lower-Shadow Resonance Engine."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone
from statistics import mean, pstdev
from typing import Any, Callable, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s

FACTORS: List[Tuple[str, str, str]] = [
    ("ret_1d", "1日收益率 (反转)", "technical"),
    ("ret_5d", "5日收益率 (短动量/超跌)", "technical"),
    ("ret_20d", "20日收益率 (月动量)", "technical"),
    ("ret_60d", "60日收益率 (季动量)", "technical"),
    ("alpha_vs_spy_20d", "相对SPY 20日超额", "technical"),
    ("dist_ma20_pct", "偏离MA20%", "technical"),
    ("dist_ma50_pct", "偏离MA50%", "technical"),
    ("rsi_14", "RSI(14)", "technical"),
    ("vol_20d_ann", "20日年化波动率", "volatility"),
    ("atr_14_pct", "ATR(14)%", "volatility"),
    ("vol_ratio_5d", "5日量比", "volume"),
    ("lower_shadow_ratio", "下影线占比", "pattern"),
    ("lower_shadow_pct", "下影线长度%", "pattern"),
    ("short_ratio_pct", "FINRA 卖空成交比%", "short"),
    ("short_ratio_z20", "卖空比 20日 Z分", "short"),
    ("short_exempt_ratio_pct", "豁免卖空比%", "short"),
    ("pit_rev_yoy_pct", "PIT 营收同比%", "fundamental"),
    ("pit_net_margin_pct", "PIT 净利率%", "fundamental"),
    ("close_vs_vwap_pct", "收盘偏离日内VWAP%", "microstructure"),
    ("rv_1m_ann", "1分钟已实现波动率%", "microstructure"),
    ("low_recovery_vol_share", "低点后成交量占比", "microstructure"),
    ("avg_spread_bps", "盘口平均价差(bps)", "microstructure"),
    ("bbo_obi_mean", "日内盘口不平衡 OBI", "orderflow"),
    ("bbo_obi_close30m", "尾盘30分盘口 OBI", "orderflow"),
    ("of_imbalance_pct", "主动买卖订单流失衡%", "orderflow"),
    ("of_whale_net_usd", "鲸鱼大单净流入($50k+)", "orderflow"),
    ("of_low_absorption_pct", "低位区主动买盘占比%", "orderflow"),
]


def _ranks(vals: List[float]) -> List[float]:
    n = len(vals)
    idx_sorted = sorted(range(n), key=lambda i: vals[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and vals[idx_sorted[j + 1]] == vals[idx_sorted[i]]:
            j += 1
        avg_r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[idx_sorted[k]] = avg_r
        i = j + 1
    return ranks


def spearman_corr(xs: List[float], ys: List[float]) -> Optional[float]:
    n = len(xs)
    if n < 5:
        return None
    rx = _ranks(xs)
    ry = _ranks(ys)
    mx = mean(rx)
    my = mean(ry)
    num = sum((rx[i] - mx) * (ry[i] - my) for i in range(n))
    dx = math.sqrt(sum((rx[i] - mx) ** 2 for i in range(n)))
    dy = math.sqrt(sum((ry[i] - my) ** 2 for i in range(n)))
    if dx <= 1e-12 or dy <= 1e-12:
        return None
    return num / (dx * dy)


def _eval_cross_section(by_date: Dict[str, List[Dict[str, Any]]], col: str, fwd_col: str, min_n: int = 20) -> Dict[str, Any]:
    ics: List[float] = []
    spreads: List[float] = []
    for dt in sorted(by_date.keys()):
        pairs = [
            (float(r[col]), float(r[fwd_col]))
            for r in by_date[dt]
            if r.get(col) is not None and r.get(fwd_col) is not None
        ]
        if len(pairs) < min_n:
            continue
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
        ic = spearman_corr(xs, ys)
        if ic is not None:
            ics.append(ic)
        sorted_p = sorted(pairs, key=lambda p: p[0])
        q = max(4, len(sorted_p) // 5)
        q1 = mean([p[1] for p in sorted_p[:q]])
        q5 = mean([p[1] for p in sorted_p[-q:]])
        spreads.append(q5 - q1)

    if len(ics) < 10:
        return {"mean_ic": None, "icir": None, "t_stat": None, "ic_pos_pct": None, "q5_q1_pct": None, "n_days": len(ics)}
    mu = mean(ics)
    sd = pstdev(ics)
    se = sd / math.sqrt(len(ics)) if sd > 0 else 0.0
    t_stat = (mu / se) if se > 0 else 0.0
    return {
        "mean_ic": round(mu, 4),
        "icir": round(mu / sd, 3) if sd > 0 else 0.0,
        "t_stat": round(t_stat, 2),
        "ic_pos_pct": round(sum(1 for v in ics if v > 0) / len(ics) * 100.0, 1),
        "q5_q1_pct": round(mean(spreads), 3) if spreads else None,
        "n_days": len(ics),
    }


def _eval_bucket(rows: List[Dict[str, Any]], label: str, pred: Callable[[Dict[str, Any]], bool], base_4d: float) -> Dict[str, Any]:
    sub = [r for r in rows if pred(r)]
    r4 = [float(r["fwd_ret_4d"]) for r in sub if r.get("fwd_ret_4d") is not None]
    r20 = [float(r["fwd_ret_20d"]) for r in sub if r.get("fwd_ret_20d") is not None]
    if len(r4) < 5:
        return {"label": label, "n": len(r4), "win_4d_pct": None, "mean_4d_pct": None, "edge_4d_pct": None, "t_stat_4d": None, "win_20d_pct": None, "mean_20d_pct": None}
    mu4 = mean(r4)
    sd4 = pstdev(r4)
    t4 = ((mu4 - base_4d) / (sd4 / math.sqrt(len(r4)))) if sd4 > 0 else 0.0
    return {
        "label": label,
        "n": len(r4),
        "win_4d_pct": round(sum(1 for v in r4 if v > 0) / len(r4) * 100.0, 1),
        "mean_4d_pct": round(mu4, 3),
        "edge_4d_pct": round(mu4 - base_4d, 3),
        "t_stat_4d": round(t4, 2),
        "win_20d_pct": round(sum(1 for v in r20 if v > 0) / len(r20) * 100.0, 1) if r20 else None,
        "mean_20d_pct": round(mean(r20), 3) if r20 else None,
    }


def run_factor_ic(base_dir: str = SCRIPT_DIR, start_date: str = "2024-01-01", dry_run: bool = False) -> Dict[str, Any]:
    r2s.load_dotenv_file(os.path.join(base_dir, ".env"))
    client = r2s.R2LakeClient()
    rows, src = client.get_parquet_rows("features/daily_panel.parquet", use_cache=False)
    if not rows:
        raise RuntimeError("features/daily_panel.parquet not found in R2.")

    win_rows = [r for r in rows if str(r.get("date") or "")[:10] >= start_date]
    by_date: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in win_rows:
        by_date[str(r["date"])[:10]].append(r)

    factor_results: List[Dict[str, Any]] = []
    for col, label, cat in FACTORS:
        h4 = _eval_cross_section(by_date, col, "fwd_ret_4d")
        h20 = _eval_cross_section(by_date, col, "fwd_ret_20d")
        factor_results.append(
            {
                "factor": col,
                "label": label,
                "category": cat,
                "h4": h4,
                "h20": h20,
                "significant": bool((h4["t_stat"] is not None and abs(h4["t_stat"]) >= 2.0) or (h20["t_stat"] is not None and abs(h20["t_stat"]) >= 2.0)),
            }
        )
    factor_results.sort(key=lambda x: abs(float(x["h4"]["t_stat"] or 0.0)), reverse=True)

    # Baseline & Conditional Lower-Shadow Resonance Matrix
    all_4d = [float(r["fwd_ret_4d"]) for r in win_rows if r.get("fwd_ret_4d") is not None]
    base_4d = mean(all_4d) if all_4d else 0.0

    def is_ls(r: Dict[str, Any]) -> bool:
        return (
            r.get("ret_5d") is not None and float(r["ret_5d"]) <= -4.0
            and r.get("lower_shadow_ratio") is not None and float(r["lower_shadow_ratio"]) >= 0.45
        )

    resonance = [
        _eval_bucket(win_rows, "全样本基线 (3年所有交易日)", lambda _r: True, base_4d),
        _eval_bucket(win_rows, "长下影超跌基线 (5日≤-4% & 下影≥45%)", is_ls, base_4d),
        _eval_bucket(win_rows, "下影线 + 高卖空压力 (Z20≥0.5)", lambda r: is_ls(r) and r.get("short_ratio_z20") is not None and float(r["short_ratio_z20"]) >= 0.5, base_4d),
        _eval_bucket(win_rows, "下影线 + 豁免卖空放量 (≥1.0%)", lambda r: is_ls(r) and r.get("short_exempt_ratio_pct") is not None and float(r["short_exempt_ratio_pct"]) >= 1.0, base_4d),
        _eval_bucket(win_rows, "下影线 + 恐慌高波 (VIX≥20)", lambda r: is_ls(r) and r.get("vix") is not None and float(r["vix"]) >= 20.0, base_4d),
        _eval_bucket(win_rows, "下影线 + 温和波动 (VIX<20)", lambda r: is_ls(r) and r.get("vix") is not None and float(r["vix"]) < 20.0, base_4d),
        _eval_bucket(win_rows, "下影线 + 营收正增长 (PIT YoY>0%)", lambda r: is_ls(r) and r.get("pit_rev_yoy_pct") is not None and float(r["pit_rev_yoy_pct"]) > 0.0, base_4d),
        _eval_bucket(win_rows, "卖空比极端异动 (Z20≥1.5)", lambda r: r.get("short_ratio_z20") is not None and float(r["short_ratio_z20"]) >= 1.5, base_4d),
        _eval_bucket(win_rows, "高管近期增持 (90日 Form4 P≥1)", lambda r: int(r.get("insider_buy_cnt_90d") or 0) >= 1, base_4d),
        _eval_bucket(win_rows, "下影线 + 盘口净买盘 (OBI>0)", lambda r: is_ls(r) and r.get("bbo_obi_mean") is not None and float(r["bbo_obi_mean"]) > 0.0, base_4d),
        _eval_bucket(win_rows, "下影线 + 低点后放量回升 (占比≥45%)", lambda r: is_ls(r) and r.get("low_recovery_vol_share") is not None and float(r["low_recovery_vol_share"]) >= 0.45, base_4d),
        _eval_bucket(win_rows, "下影线 + 主动订单流净流入 (OF>0%)", lambda r: is_ls(r) and r.get("of_imbalance_pct") is not None and float(r["of_imbalance_pct"]) > 0.0, base_4d),
        _eval_bucket(win_rows, "下影线 + 鲸鱼大单净流入 (Whale>0)", lambda r: is_ls(r) and r.get("of_whale_net_usd") is not None and float(r["of_whale_net_usd"]) > 0.0, base_4d),
    ]

    report = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": src,
        "window_start": start_date,
        "window_end": max(by_date.keys()) if by_date else "",
        "trading_days": len(by_date),
        "total_panel_rows": len(win_rows),
        "symbols_count": len({str(r["symbol"]) for r in win_rows}),
        "baseline_4d_pct": round(base_4d, 3),
        "factors": factor_results,
        "resonance": resonance,
    }

    data_dir = os.path.join(base_dir, "data")
    os.makedirs(data_dir, exist_ok=True)
    with open(os.path.join(data_dir, "factor_ic_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    if not dry_run and client.is_configured():
        raw = json.dumps(report, ensure_ascii=False, allow_nan=False).encode("utf-8")
        client.put_bytes("reports/factor_ic_report.json", raw, content_type="application/json; charset=utf-8")

    sig_names = [f["factor"] for f in factor_results if f["significant"]]
    print(f"[Factor IC Done] days={len(by_date)} rows={len(win_rows)} sig={sig_names}", flush=True)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 3-year cross-sectional Factor IC & resonance research.")
    parser.add_argument("--base-dir", default=SCRIPT_DIR)
    parser.add_argument("--start", default="2024-01-01")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    run_factor_ic(base_dir=args.base_dir, start_date=args.start, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
