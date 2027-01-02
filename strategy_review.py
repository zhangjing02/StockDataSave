#!/usr/bin/env python3
"""Pure-function weekly / custom-period strategy review engine.

Computes realized PnL, cost/slippage drag, equity-curve risk metrics (Sharpe, Sortino,
max drawdown), VIX/breadth market regime attribution, and structured Chinese findings.
"""

from __future__ import annotations

import math
from statistics import mean
from typing import Any, Dict, List, Optional


def _vix_bucket(vix: Optional[float]) -> str:
    if vix is None:
        return "unknown"
    if vix < 15.0:
        return "low_vol"
    if vix < 22.0:
        return "normal"
    if vix < 30.0:
        return "elevated"
    return "stress"


BUCKET_LABELS: Dict[str, str] = {
    "low_vol": "低波 (<15)",
    "normal": "常态 (15-22)",
    "elevated": "偏高 (22-30)",
    "stress": "恐慌 (>=30)",
    "unknown": "未知波动",
}


def _extract_vix_series(fred_rows: Optional[List[Dict[str, Any]]]) -> List[tuple[str, float]]:
    pts: List[tuple[str, float]] = []
    if not fred_rows:
        return pts
    for r in fred_rows:
        sid = str(r.get("series_id") or r.get("id") or "").upper()
        if sid and sid != "VIXCLS":
            continue
        dt = str(r.get("date") or "")[:10]
        raw_v = r.get("value")
        if raw_v is None and "VIXCLS" in r:
            raw_v = r.get("VIXCLS")
        if not dt or raw_v is None:
            continue
        try:
            pts.append((dt, float(raw_v)))
        except (TypeError, ValueError):
            continue
    pts.sort(key=lambda x: x[0])
    return pts


def _extract_latest_macro(macro_doc: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(macro_doc, dict):
        return {}
    series = macro_doc.get("series") or {}
    vix_val = None
    vix_obj = series.get("VIXCLS") or series.get("vix")
    if isinstance(vix_obj, dict):
        raw = vix_obj.get("latest") if vix_obj.get("latest") is not None else vix_obj.get("value")
        try:
            vix_val = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            vix_val = None
    breadth = macro_doc.get("breadth") or {}
    return {
        "latest_vix": round(vix_val, 2) if vix_val is not None else None,
        "vol_regime": macro_doc.get("vol_regime") or (_vix_bucket(vix_val) if vix_val is not None else ""),
        "breadth_regime": macro_doc.get("breadth_regime") or "",
        "pct_above_ma50": breadth.get("pct_above_ma50"),
        "as_of": str(macro_doc.get("as_of") or macro_doc.get("generated_at") or "")[:10],
    }


def _lookup_prior_vix(date_str: str, vix_pts: List[tuple[str, float]], fallback_vix: Optional[float]) -> Optional[float]:
    d = str(date_str or "")[:10]
    best = None
    for dt, val in vix_pts:
        if dt <= d:
            best = val
        else:
            break
    return best if best is not None else fallback_vix


def build_strategy_review(
    strategy_id: str,
    period_type: str,
    start_date: str,
    end_date: str,
    fills: List[Dict[str, Any]],
    orders: List[Dict[str, Any]],
    snapshots: List[Dict[str, Any]],
    macro_doc: Optional[Dict[str, Any]] = None,
    fred_rows: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    sid = str(strategy_id or "all").strip() or "all"
    sd = str(start_date or "")[:10]
    ed = str(end_date or "")[:10]

    def _in_range(dt_raw: Any) -> bool:
        d = str(dt_raw or "")[:10]
        if not d:
            return False
        if sd and d < sd:
            return False
        if ed and d > ed:
            return False
        return True

    def _match_strat(row: Dict[str, Any]) -> bool:
        if sid == "all":
            return True
        return str(row.get("strategy_id") or "") == sid

    f_fills = [f for f in fills if _in_range(f.get("filled_at")) and _match_strat(f)]
    f_orders = [o for o in orders if _in_range(o.get("created_at")) and _match_strat(o)]
    f_snaps = sorted([s for s in snapshots if _in_range(s.get("snap_date"))], key=lambda x: str(x.get("snap_date")))

    buy_cnt = sum(1 for f in f_fills if str(f.get("side") or "").lower() == "buy")
    sell_cnt = sum(1 for f in f_fills if str(f.get("side") or "").lower() == "sell")
    day_trades = sum(1 for f in f_fills if bool(f.get("is_day_trade")))
    symbols = sorted({str(f.get("symbol") or "").upper() for f in f_fills if f.get("symbol")})

    turnover = sum(float(f.get("notional") or 0.0) for f in f_fills)
    gross_pnl = sum(float(f.get("realized_pnl_gross") or 0.0) for f in f_fills)
    net_pnl = sum(float(f.get("realized_pnl_net") or 0.0) for f in f_fills)
    comm = sum(float(f.get("commission") or 0.0) for f in f_fills)
    sec_fee = sum(float(f.get("sec_fee") or 0.0) for f in f_fills)
    taf = sum(float(f.get("finra_taf") or 0.0) for f in f_fills)
    fees = sum(float(f.get("total_fee") or 0.0) for f in f_fills)
    slip = sum(float(f.get("slippage_cost") or 0.0) for f in f_fills)
    cost_bps = ((fees + slip) / turnover * 10000.0) if turnover > 0 else 0.0

    # Treat fills with non-zero gross/net realized pnl or closing fills (sell/cover) as closed samples
    closed_pnls = [
        float(f.get("realized_pnl_net") or 0.0)
        for f in f_fills
        if abs(float(f.get("realized_pnl_gross") or 0.0)) > 1e-9 or abs(float(f.get("realized_pnl_net") or 0.0)) > 1e-9
    ]
    wins = [p for p in closed_pnls if p > 0]
    losses = [abs(p) for p in closed_pnls if p <= 0]
    win_rate = (len(wins) / len(closed_pnls) * 100.0) if closed_pnls else 0.0
    gp = sum(wins)
    gl = sum(losses)
    pf = (gp / gl) if gl > 0 else (99.0 if gp > 0 else 0.0)
    avg_win = mean(wins) if wins else 0.0
    avg_loss = mean(losses) if losses else 0.0
    best_trade = max(closed_pnls) if closed_pnls else 0.0
    worst_trade = min(closed_pnls) if closed_pnls else 0.0

    # Equity curve risk metrics
    period_ret = 0.0
    sharpe = 0.0
    sortino = 0.0
    mdd = 0.0
    if len(f_snaps) >= 2:
        eqs = [float(s.get("equity") or 0.0) for s in f_snaps if float(s.get("equity") or 0.0) > 0]
        if len(eqs) >= 2:
            period_ret = (eqs[-1] / eqs[0] - 1.0) * 100.0
            peak = eqs[0]
            for v in eqs:
                if v > peak:
                    peak = v
                dd = (v - peak) / peak if peak > 0 else 0.0
                if dd < mdd:
                    mdd = dd
            rets = [(eqs[i] - eqs[i - 1]) / eqs[i - 1] for i in range(1, len(eqs)) if eqs[i - 1] > 0]
            if rets:
                mr = mean(rets)
                sd_ret = math.sqrt(sum((r - mr) ** 2 for r in rets) / len(rets))
                sharpe = (mr / sd_ret) * math.sqrt(252.0) if sd_ret > 0 else 0.0
                neg_rets = [r for r in rets if r < 0]
                if neg_rets:
                    down_sd = math.sqrt(sum(r ** 2 for r in neg_rets) / len(neg_rets))
                    sortino = (mr / down_sd) * math.sqrt(252.0) if down_sd > 0 else 0.0

    # VIX & Breadth regime attribution
    vix_pts = _extract_vix_series(fred_rows)
    macro_snap = _extract_latest_macro(macro_doc)
    fallback_vix = macro_snap.get("latest_vix")

    buckets: Dict[str, Dict[str, Any]] = {}
    for f in f_fills:
        v = _lookup_prior_vix(str(f.get("filled_at") or ""), vix_pts, fallback_vix)
        bkey = _vix_bucket(v)
        b = buckets.setdefault(
            bkey,
            {"regime": bkey, "label": BUCKET_LABELS[bkey], "fills": 0, "closed": 0, "wins": 0, "net_pnl": 0.0},
        )
        b["fills"] += 1
        rp = float(f.get("realized_pnl_net") or 0.0)
        rg = float(f.get("realized_pnl_gross") or 0.0)
        b["net_pnl"] += rp
        if abs(rp) > 1e-9 or abs(rg) > 1e-9:
            b["closed"] += 1
            if rp > 0:
                b["wins"] += 1

    regime_rows = []
    for bkey in ("low_vol", "normal", "elevated", "stress", "unknown"):
        if bkey not in buckets:
            continue
        b = buckets[bkey]
        regime_rows.append(
            {
                "regime": bkey,
                "label": b["label"],
                "fills": b["fills"],
                "closed": b["closed"],
                "win_rate_pct": round(b["wins"] / b["closed"] * 100.0, 1) if b["closed"] else 0.0,
                "net_pnl": round(b["net_pnl"], 2),
            }
        )

    metrics = {
        "orders_count": len(f_orders),
        "fills_count": len(f_fills),
        "buy_count": buy_cnt,
        "sell_count": sell_cnt,
        "closed_trades_count": len(closed_pnls),
        "day_trades_count": day_trades,
        "symbols_traded": symbols,
        "turnover_notional": round(turnover, 2),
        "realized_pnl_gross": round(gross_pnl, 2),
        "realized_pnl_net": round(net_pnl, 2),
        "total_commission": round(comm, 2),
        "total_sec_fee": round(sec_fee, 4),
        "total_finra_taf": round(taf, 4),
        "total_fees": round(fees, 2),
        "total_slippage": round(slip, 2),
        "total_cost_bps": round(cost_bps, 2),
        "win_rate_pct": round(win_rate, 1),
        "profit_factor": round(pf, 2),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "best_trade": round(best_trade, 2),
        "worst_trade": round(worst_trade, 2),
        "period_return_pct": round(period_ret, 2),
        "sharpe": round(sharpe, 2),
        "sortino": round(sortino, 2),
        "max_drawdown_pct": round(mdd * 100.0, 2),
    }

    findings: List[Dict[str, str]] = []
    if len(f_fills) == 0:
        findings.append({"level": "info", "title": "本周期无成交记录", "detail": "该策略在所选日期区间内没有触发成交，可扩大日期范围或检查模拟盘下单标签。"})
    else:
        if net_pnl > 0:
            findings.append({"level": "good", "title": "区间已实现净盈利", "detail": f"共 {len(f_fills)} 笔成交，已实现净盈亏 +${net_pnl:,.2f}，胜率 {win_rate:.1f}%。"})
        elif net_pnl < 0:
            findings.append({"level": "warn", "title": "区间已实现净亏损", "detail": f"共 {len(f_fills)} 笔成交，已实现净盈亏 -${abs(net_pnl):,.2f}，需复核止损纪律与入场节奏。"})
        else:
            findings.append({"level": "info", "title": "区间仅开仓或持平", "detail": f"共 {len(f_fills)} 笔成交，当前尚无显著已实现盈亏。"})

        if cost_bps >= 8.0:
            findings.append({"level": "warn", "title": "摩擦成本偏高", "detail": f"总费息与滑点占换手率 {cost_bps:.2f} bps（佣金 ${comm:.2f}，监管费 ${sec_fee + taf:.4f}，滑点 ${slip:.2f}），建议降低换手或改用阶梯费率。"})
        else:
            findings.append({"level": "info", "title": "交易成本可控", "detail": f"费率与滑点综合成本 {cost_bps:.2f} bps（总现金费用 ${fees:.2f}，滑点 ${slip:.2f}）。"})

        if day_trades >= 3:
            findings.append({"level": "warn", "title": "日内回转偏多", "detail": f"区间内包含 {day_trades} 笔 T+0 当日平仓成交，低于 $25,000 保证金账户需警惕 PDT 限制。"})

        if regime_rows:
            best_reg = max(regime_rows, key=lambda x: x["net_pnl"])
            if best_reg["fills"] > 0:
                findings.append({"level": "info", "title": "波动率环境归因", "detail": f"在 {best_reg['label']} 环境下表现相对最好（{best_reg['fills']} 笔成交，净盈亏 ${best_reg['net_pnl']:,.2f}）。"})

    return {
        "strategy_id": sid,
        "period_type": str(period_type or "custom"),
        "start_date": sd,
        "end_date": ed,
        "metrics": metrics,
        "regime": {"macro": macro_snap, "buckets": regime_rows},
        "findings": findings,
    }
