#!/usr/bin/env python3
"""CZSC V6 — Signal -> Event -> Position composer + pos.py risk controls + V1~V6 Hall of Fame.

Reuses V1~V5 causal engines directly (zero duplicated signal logic). All risk
controls execute strictly causally on bar i close (zero future leakage):
  - pos_fx_stop_V230414 : bottom fractal stop (min of last N confirmed down-bi lows at entry)
  - pos_stop_V240717    : ATR20 * 0.67 breach count >= N
  - pos_holds_V240428   : trailing breakeven profit lock (peak > H bp & cur < peak * T%)
  - pos_holds_V230414   : time stop (after N bars, return < M bp)
"""

from __future__ import annotations

import json
import math
import os
import sys
from datetime import datetime, timezone
from statistics import mean, median
from typing import Any, Dict, List, Optional

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import run_lower_shadow_scan as ls
import run_czsc_v1_benchmark as v1
import run_czsc_v2_benchmark as v2
import run_czsc_v3_benchmark as v3
import run_czsc_v4_benchmark as v4
import run_czsc_v5_benchmark as v5

SOURCE_META: List[Dict[str, str]] = [
    {"id": "v5a_zs_resonance", "label": "V5a·大小中枢共振"},
    {"id": "v5b_wk_trend_d_bs", "label": "V5b·周顺势日底分"},
    {"id": "v5c_wk_zs_break", "label": "V5c·跨级别三买卖"},
    {"id": "v3a_bs1", "label": "V3a·中枢一买卖"},
    {"id": "v4d_macd_dif_bc", "label": "V4d·中枢DIF背驰"},
    {"id": "v2e_fast_break", "label": "V2e·快速突破"},
]
SOURCE_LABEL_MAP = {s["id"]: s["label"] for s in SOURCE_META}

EXIT_REASON_KEYS = ["信号离场", "分型止损", "ATR止损", "保本止盈", "时间止损"]

BASE_ENTRY = ["v5b_wk_trend_d_bs", "v5c_wk_zs_break", "v3a_bs1"]
BASE_EXIT = ["v5b_wk_trend_d_bs", "v3a_bs1"]

V6_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "v6a_fx_stop",
        "label": "V6a·分型止损",
        "name": "V6a 多级别共振 + 分型止损 (V230414)",
        "description": "多级别共振入场，记录入场前最近 2 个已确认底分型最低点，收盘跌破即触发缠论结构止损。",
        "config": {
            "entry_any": list(BASE_ENTRY),
            "entry_not": [],
            "exit_any": list(BASE_EXIT),
            "use_fx_stop": True, "fx_stop_n": 2,
            "use_atr_stop": False, "atr_stop_n": 3,
            "use_trailing_lock": False, "lock_n": 5, "lock_h": 600, "lock_t": 40,
            "use_time_stop": False, "time_n": 10, "time_m": 100,
        },
    },
    {
        "id": "v6b_atr_stop",
        "label": "V6b·ATR止损",
        "name": "V6b 多级别共振 + ATR 止损 (V240717)",
        "description": "累计有 ≥3 根 K 线最低价跌破（入场价 - 0.67×ATR20）时止损，过滤单日毛刺扫损。",
        "config": {
            "entry_any": list(BASE_ENTRY),
            "entry_not": [],
            "exit_any": list(BASE_EXIT),
            "use_fx_stop": False, "fx_stop_n": 2,
            "use_atr_stop": True, "atr_stop_n": 3,
            "use_trailing_lock": False, "lock_n": 5, "lock_h": 600, "lock_t": 40,
            "use_time_stop": False, "time_n": 10, "time_m": 100,
        },
    },
    {
        "id": "v6c_trailing_lock",
        "label": "V6c·保本止盈",
        "name": "V6c 多级别共振 + 保本回撤单 (V240428)",
        "description": "持仓 ≥5 日且峰值浮盈超 6% 后，若回撤至峰值收益的 40% 以下立即锁定利润。",
        "config": {
            "entry_any": list(BASE_ENTRY),
            "entry_not": [],
            "exit_any": list(BASE_EXIT),
            "use_fx_stop": False, "fx_stop_n": 2,
            "use_atr_stop": False, "atr_stop_n": 3,
            "use_trailing_lock": True, "lock_n": 5, "lock_h": 600, "lock_t": 40,
            "use_time_stop": False, "time_n": 10, "time_m": 100,
        },
    },
    {
        "id": "v6d_time_stop",
        "label": "V6d·时间止损",
        "name": "V6d 多级别共振 + 时间趋势止损 (V230414)",
        "description": "开仓 10 个交易日后仍未脱离成本区（收益 <1%）则退出等待，提高资金周转率。",
        "config": {
            "entry_any": list(BASE_ENTRY),
            "entry_not": [],
            "exit_any": list(BASE_EXIT),
            "use_fx_stop": False, "fx_stop_n": 2,
            "use_atr_stop": False, "atr_stop_n": 3,
            "use_trailing_lock": False, "lock_n": 5, "lock_h": 600, "lock_t": 40,
            "use_time_stop": True, "time_n": 10, "time_m": 100,
        },
    },
    {
        "id": "v6e_full_czsc",
        "label": "V6e·缠论完全体",
        "name": "V6e 缠论完全体（多源共振 + 一票否决 + 三重风控）",
        "description": "融合 V5 共振/周顺/跨三 + V3a 一买 + V4d DIF背驰，叠加 V2e/V5c 卖出否决与分型/ATR/保本三重风控。",
        "config": {
            "entry_any": ["v5a_zs_resonance", "v5b_wk_trend_d_bs", "v5c_wk_zs_break", "v3a_bs1", "v4d_macd_dif_bc"],
            "entry_not": ["v2e_fast_break", "v5c_wk_zs_break"],
            "exit_any": ["v5b_wk_trend_d_bs", "v3a_bs1", "v4d_macd_dif_bc"],
            "use_fx_stop": True, "fx_stop_n": 2,
            "use_atr_stop": True, "atr_stop_n": 3,
            "use_trailing_lock": True, "lock_n": 5, "lock_h": 600, "lock_t": 40,
            "use_time_stop": False, "time_n": 10, "time_m": 100,
        },
    },
]

V6_PRESET_MAP: Dict[str, Dict[str, Any]] = {p["id"]: p for p in V6_PRESETS}


def compute_atr20(bars: List[Dict[str, Any]], period: int = 20) -> List[float]:
    n = len(bars)
    if n == 0:
        return []
    tr = [0.0] * n
    tr[0] = float(bars[0]["high"]) - float(bars[0]["low"])
    for i in range(1, n):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        pc = float(bars[i - 1]["close"])
        tr[i] = max(h - l, abs(h - pc), abs(l - pc))
    out = [0.0] * n
    running = 0.0
    for i in range(n):
        running += tr[i]
        if i >= period:
            running -= tr[i - period]
        cnt = min(i + 1, period)
        out[i] = running / cnt
    return out


def precompute_sources(bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    v1b = v1.analyze_czsc_v1(bars, {"enable_include": True, "min_bi_len": 6, "fx_strength": "all"})
    src_results = {
        "v5a_zs_resonance": v5.analyze_czsc_v5(bars, "v5a_zs_resonance"),
        "v5b_wk_trend_d_bs": v5.analyze_czsc_v5(bars, "v5b_wk_trend_d_bs"),
        "v5c_wk_zs_break": v5.analyze_czsc_v5(bars, "v5c_wk_zs_break"),
        "v3a_bs1": v3.analyze_czsc_v3(bars, "v3a_bs1"),
        "v4d_macd_dif_bc": v4.analyze_czsc_v4(bars, "v4d_macd_dif_bc"),
        "v2e_fast_break": v2.analyze_czsc_v2(bars, "v2e_fast_break"),
    }
    buy_sets: Dict[str, set] = {}
    sell_sets: Dict[str, set] = {}
    for k, r in src_results.items():
        buy_sets[k] = {s["confirm_idx"] for s in r["signals"] if s["direction"] == "buy"}
        sell_sets[k] = {s["confirm_idx"] for s in r["signals"] if s["direction"] == "sell"}

    d_lows_by_idx: Dict[int, List[float]] = {}
    for s in v1b["signals"]:
        if s["direction"] == "buy":
            d_lows_by_idx.setdefault(s["confirm_idx"], []).append(float(s["peak_price"]))

    ref_v5 = src_results["v5b_wk_trend_d_bs"]
    return {
        "bis": ref_v5["bis"],
        "ubi": ref_v5["ubi"],
        "wk_zss": ref_v5["wk_zss"],
        "buy_sets": buy_sets,
        "sell_sets": sell_sets,
        "d_lows_by_idx": d_lows_by_idx,
        "atr20": compute_atr20(bars, 20),
    }


def simulate_czsc_v6(
    bars: List[Dict[str, Any]],
    cfg: Dict[str, Any],
    pre: Optional[Dict[str, Any]] = None,
    initial_capital: float = 100000.0,
    commission: float = 0.001,
) -> Dict[str, Any]:
    if pre is None:
        pre = precompute_sources(bars)

    buy_sets = pre["buy_sets"]
    sell_sets = pre["sell_sets"]
    d_lows_by_idx = pre["d_lows_by_idx"]
    atr20 = pre["atr20"]

    entry_any = cfg.get("entry_any") or []
    entry_not = cfg.get("entry_not") or []
    exit_any = cfg.get("exit_any") or []
    use_fx = bool(cfg.get("use_fx_stop", False))
    fx_n = max(1, int(cfg.get("fx_stop_n", 2)))
    use_atr = bool(cfg.get("use_atr_stop", False))
    atr_n = max(1, int(cfg.get("atr_stop_n", 3)))
    use_lock = bool(cfg.get("use_trailing_lock", False))
    lock_n = int(cfg.get("lock_n", 5))
    lock_h = float(cfg.get("lock_h", 600))
    lock_t = float(cfg.get("lock_t", 40))
    use_time = bool(cfg.get("use_time_stop", False))
    time_n = int(cfg.get("time_n", 10))
    time_m = float(cfg.get("time_m", 100))

    cash = float(initial_capital)
    shares = 0.0
    pos = 0
    entry_idx = -1
    entry_price = 0.0
    entry_cash = 0.0
    entry_fee = 0.0
    entry_atr = 0.0
    entry_reason = ""
    atr_breach = 0
    peak_close = 0.0
    fx_stop_price: Optional[float] = None
    confirmed_d_lows: List[float] = []

    equity: List[Dict[str, Any]] = []
    trades: List[Dict[str, Any]] = []
    signals: List[Dict[str, Any]] = []
    exit_counts: Dict[str, int] = {k: 0 for k in EXIT_REASON_KEYS}

    for i, bar in enumerate(bars):
        if i in d_lows_by_idx:
            confirmed_d_lows.extend(d_lows_by_idx[i])

        price = float(bar["close"])
        low_p = float(bar["low"])

        if pos == 0:
            matched_entries = [src for src in entry_any if i in buy_sets.get(src, set())]
            veto_hit = any(i in sell_sets.get(src, set()) for src in entry_not)
            if matched_entries and not veto_hit:
                entry_fee = cash * commission
                entry_cash = cash - entry_fee
                shares = entry_cash / price
                cash = 0.0
                pos = 1
                entry_idx = i
                entry_price = price
                entry_atr = atr20[i]
                atr_breach = 0
                peak_close = price
                entry_reason = "+".join(s.split("_")[0].upper() for s in matched_entries)
                fx_stop_price = min(confirmed_d_lows[-fx_n:]) if (use_fx and confirmed_d_lows) else None
                signals.append(
                    {
                        "confirm_idx": i,
                        "confirm_time": bar["time"],
                        "confirm_date": bar["date"],
                        "confirm_close": v1._round2(price),
                        "direction": "buy",
                        "sub_tag": entry_reason,
                        "bi_broken_later": False,
                    }
                )
        elif pos == 1 and i > entry_idx:
            hold_bars = i - entry_idx
            if price > peak_close:
                peak_close = price
            if low_p < entry_price - 0.67 * entry_atr:
                atr_breach += 1

            exit_reason: Optional[str] = None
            if use_fx and fx_stop_price is not None and price < fx_stop_price:
                exit_reason = "分型止损"
            elif use_atr and atr_breach >= atr_n:
                exit_reason = "ATR止损"
            elif use_lock and hold_bars >= lock_n:
                y1_bp = (peak_close - entry_price) / entry_price * 10000.0
                y2_bp = (price - entry_price) / entry_price * 10000.0
                if y1_bp > lock_h and y2_bp < y1_bp * lock_t / 100.0:
                    exit_reason = "保本止盈"
            if exit_reason is None and use_time and hold_bars >= time_n:
                zdf_bp = (price - entry_price) / entry_price * 10000.0
                if zdf_bp < time_m:
                    exit_reason = "时间止损"
            if exit_reason is None and any(i in sell_sets.get(src, set()) for src in exit_any):
                exit_reason = "信号离场"

            if exit_reason is not None:
                rev = shares * price
                fee = rev * commission
                cash = rev - fee
                profit = shares * (price - entry_price) - (entry_fee + fee)
                ret_pct = (profit / entry_cash * 100.0) if entry_cash > 0 else 0.0
                shares = 0.0
                pos = 0
                exit_counts[exit_reason] = exit_counts.get(exit_reason, 0) + 1
                trades.append(
                    {
                        "entry_idx": entry_idx,
                        "exit_idx": i,
                        "entry_date": bars[entry_idx]["date"],
                        "exit_date": bar["date"],
                        "entry_price": v1._round2(entry_price),
                        "exit_price": v1._round2(price),
                        "hold_bars": hold_bars,
                        "profit": v1._round2(profit),
                        "ret_pct": v1._round2(ret_pct),
                        "entry_reason": entry_reason,
                        "exit_reason": exit_reason,
                    }
                )
                signals.append(
                    {
                        "confirm_idx": i,
                        "confirm_time": bar["time"],
                        "confirm_date": bar["date"],
                        "confirm_close": v1._round2(price),
                        "direction": "sell",
                        "sub_tag": exit_reason,
                        "bi_broken_later": False,
                    }
                )

        equity.append({"time": bar["time"], "value": cash + shares * price})

    final_cap = equity[-1]["value"] if equity else initial_capital
    cum_ret = (final_cap / initial_capital - 1.0) * 100.0
    days = max(1.0, (bars[-1]["time"] - bars[0]["time"]) / 86400.0) if len(bars) >= 2 else 1.0
    years = days / 365.25
    cagr = (math.pow(max(final_cap, 1e-9) / initial_capital, 1.0 / years) - 1.0) * 100.0 if years > 0 else 0.0

    peak = equity[0]["value"] if equity else initial_capital
    mdd = 0.0
    for eq in equity:
        val = eq["value"]
        if val > peak:
            peak = val
        dd = (val - peak) / peak if peak > 0 else 0.0
        if dd < mdd:
            mdd = dd

    rets = [
        (equity[i]["value"] - equity[i - 1]["value"]) / equity[i - 1]["value"]
        for i in range(1, len(equity))
        if equity[i - 1]["value"] > 0
    ]
    if rets:
        mr = mean(rets)
        sr = math.sqrt(sum((r - mr) ** 2 for r in rets) / len(rets))
        sharpe = (mr / sr) * math.sqrt(252.0) if sr > 0 else 0.0
    else:
        sharpe = 0.0

    winners = [t["profit"] for t in trades if t["profit"] > 0]
    losers = [abs(t["profit"]) for t in trades if t["profit"] <= 0]
    gross_p = sum(winners)
    gross_l = sum(losers)
    pf = v1._round2(gross_p / gross_l) if gross_l > 0 else (99.0 if gross_p > 0 else 0.0)

    return {
        "bis": pre["bis"],
        "ubi": pre["ubi"],
        "wk_zss": pre["wk_zss"],
        "signals": signals,
        "trades": trades,
        "equity": equity,
        "exit_counts": exit_counts,
        "stats": {
            "initial_capital": initial_capital,
            "final_capital": v1._round2(final_cap),
            "cum_ret": v1._round2(cum_ret),
            "cagr": v1._round2(cagr),
            "mdd": v1._round2(mdd * 100.0),
            "sharpe": v1._round2(sharpe),
            "win_rate": v1._round1(len(winners) / len(trades) * 100.0) if trades else 0.0,
            "profit_factor": pf,
            "total_trades": len(trades),
        },
    }


def _load_hall_of_fame(base_dir: str, v6_methods: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    picks = [
        ("V1", "czsc_v1_benchmark.json", "versions", "v1_new_6k"),
        ("V1", "czsc_v1_benchmark.json", "versions", "v1_raw_no_inc"),
        ("V2", "czsc_v2_benchmark.json", "methods", "v2c_biaoli"),
        ("V2", "czsc_v2_benchmark.json", "methods", "v2d_mini_zs"),
        ("V2", "czsc_v2_benchmark.json", "methods", "v2e_fast_break"),
        ("V3", "czsc_v3_benchmark.json", "methods", "v3a_bs1"),
        ("V3", "czsc_v3_benchmark.json", "methods", "v3c_bs3"),
        ("V4", "czsc_v4_benchmark.json", "methods", "v4d_macd_dif_bc"),
        ("V5", "czsc_v5_benchmark.json", "methods", "v5a_zs_resonance"),
        ("V5", "czsc_v5_benchmark.json", "methods", "v5c_wk_zs_break"),
        ("V5", "czsc_v5_benchmark.json", "methods", "v5d_wk_d_pause"),
    ]
    rows: List[Dict[str, Any]] = []
    cache: Dict[str, Any] = {}
    for stage, fname, key, mid in picks:
        if fname not in cache:
            fpath = os.path.join(base_dir, fname)
            if os.path.exists(fpath):
                with open(fpath, encoding="utf-8") as f:
                    cache[fname] = json.load(f)
            else:
                cache[fname] = None
        doc = cache[fname]
        if not doc:
            continue
        match = next((x for x in doc.get(key, []) if x.get("id") == mid), None)
        if not match:
            continue
        rows.append(
            {
                "stage": stage,
                "id": match["id"],
                "label": match.get("label") or match.get("name"),
                "fwd5_edge": match["fwd5_edge"],
                "fwd10_edge": match["fwd10_edge"],
                "trades": match["trades"],
                "win_rate": match["win_rate"],
                "profit_factor": match["profit_factor"],
                "median_cagr": match["median_cagr"],
                "median_mdd": match["median_mdd"],
                "median_sharpe": match["median_sharpe"],
            }
        )
    for m in v6_methods:
        rows.append(
            {
                "stage": "V6",
                "id": m["id"],
                "label": m["label"],
                "fwd5_edge": m["fwd5_edge"],
                "fwd10_edge": m["fwd10_edge"],
                "trades": m["trades"],
                "win_rate": m["win_rate"],
                "profit_factor": m["profit_factor"],
                "median_cagr": m["median_cagr"],
                "median_mdd": m["median_mdd"],
                "median_sharpe": m["median_sharpe"],
            }
        )
    return rows


def run_benchmark(base_dir: str, out_path: str) -> Dict[str, Any]:
    watchlist_path = os.path.join(base_dir, "watch_list.json")
    data_dir = os.path.join(base_dir, "data")
    tickers, _ = ls.load_watchlist(watchlist_path)

    base_5_up = base_5_n = 0
    base_10_up = base_10_n = 0
    base_trend5 = {"bull": [0, 0], "sideways": [0, 0], "bear": [0, 0]}
    base_trend10 = {"bull": [0, 0], "sideways": [0, 0], "bear": [0, 0]}

    acc = {
        p["id"]: {
            "meta": p,
            "buy_count": 0, "sell_count": 0,
            "fwd5": [], "fwd10": [],
            "trend5": {"bull": [], "sideways": [], "bear": []},
            "trades": [], "cagrs": [], "mdds": [], "sharpes": [],
            "exit_counts": {k: 0 for k in EXIT_REASON_KEYS},
        }
        for p in V6_PRESETS
    }

    total_symbols = 0
    latest_dates: List[str] = []

    for sym in tickers:
        bars = ls.load_bars_csv(os.path.join(data_dir, f"{sym}_1d.csv"))
        if len(bars) < 60:
            continue
        total_symbols += 1
        latest_dates.append(bars[-1]["date"])
        regimes = ls.classify_regimes(bars)
        n = len(bars)
        for i in range(20, n - 5):
            r5 = (bars[i + 5]["close"] / bars[i]["close"] - 1.0) * 100.0
            tk = regimes[i]["trend"]
            base_5_n += 1
            if r5 > 0:
                base_5_up += 1
                base_trend5[tk][0] += 1
            base_trend5[tk][1] += 1
            if i + 10 < n:
                r10 = (bars[i + 10]["close"] / bars[i]["close"] - 1.0) * 100.0
                base_10_n += 1
                if r10 > 0:
                    base_10_up += 1
                    base_trend10[tk][0] += 1
                base_trend10[tk][1] += 1

        pre = precompute_sources(bars)
        for p in V6_PRESETS:
            pid = p["id"]
            sim = simulate_czsc_v6(bars, p["config"], pre=pre)
            st = acc[pid]
            buys = [s for s in sim["signals"] if s["direction"] == "buy"]
            sells = [s for s in sim["signals"] if s["direction"] == "sell"]
            st["buy_count"] += len(buys)
            st["sell_count"] += len(sells)
            for s in buys:
                idx = s["confirm_idx"]
                tk = regimes[idx]["trend"]
                if idx + 5 < n:
                    r5 = (bars[idx + 5]["close"] / bars[idx]["close"] - 1.0) * 100.0
                    st["fwd5"].append(r5)
                    st["trend5"][tk].append(r5)
                if idx + 10 < n:
                    r10 = (bars[idx + 10]["close"] / bars[idx]["close"] - 1.0) * 100.0
                    st["fwd10"].append(r10)
            st["trades"].extend(sim["trades"])
            st["cagrs"].append(sim["stats"]["cagr"])
            st["mdds"].append(sim["stats"]["mdd"])
            st["sharpes"].append(sim["stats"]["sharpe"])
            for ek, ev in sim["exit_counts"].items():
                st["exit_counts"][ek] = st["exit_counts"].get(ek, 0) + ev

    base_5_rate = v1._round1(base_5_up / base_5_n * 100.0) if base_5_n else 0.0
    base_10_rate = v1._round1(base_10_up / base_10_n * 100.0) if base_10_n else 0.0
    base_t5 = {k: v1._round1(v[0] / v[1] * 100.0) if v[1] else 0.0 for k, v in base_trend5.items()}

    methods_out: List[Dict[str, Any]] = []
    for p in V6_PRESETS:
        st = acc[p["id"]]
        trades = st["trades"]
        winners = [t["profit"] for t in trades if t["profit"] > 0]
        losers = [abs(t["profit"]) for t in trades if t["profit"] <= 0]
        gross_p = sum(winners)
        gross_l = sum(losers)
        pf = v1._round2(gross_p / gross_l) if gross_l > 0 else (99.0 if gross_p > 0 else 0.0)
        f5 = st["fwd5"]
        f10 = st["fwd10"]
        f5_rate = v1._round1(sum(1 for r in f5 if r > 0) / len(f5) * 100.0) if f5 else 0.0
        f10_rate = v1._round1(sum(1 for r in f10 if r > 0) / len(f10) * 100.0) if f10 else 0.0
        regimes_out = {}
        for tk in ("bull", "sideways", "bear"):
            a5 = st["trend5"][tk]
            u5 = v1._round1(sum(1 for r in a5 if r > 0) / len(a5) * 100.0) if a5 else 0.0
            regimes_out[tk] = {"n": len(a5), "fwd5_up_rate": u5, "fwd5_edge": v1._round1(u5 - base_t5[tk])}

        methods_out.append(
            {
                "id": p["id"],
                "label": p["label"],
                "name": p["name"],
                "description": p["description"],
                "buy_count": st["buy_count"],
                "sell_count": st["sell_count"],
                "fwd5_up_rate": f5_rate,
                "fwd5_edge": v1._round1(f5_rate - base_5_rate),
                "fwd10_up_rate": f10_rate,
                "fwd10_edge": v1._round1(f10_rate - base_10_rate),
                "trades": len(trades),
                "win_rate": v1._round1(len(winners) / len(trades) * 100.0) if trades else 0.0,
                "profit_factor": pf,
                "median_cagr": v1._round2(median(st["cagrs"])) if st["cagrs"] else 0.0,
                "median_mdd": v1._round2(median(st["mdds"])) if st["mdds"] else 0.0,
                "median_sharpe": v1._round2(median(st["sharpes"])) if st["sharpes"] else 0.0,
                "exit_counts": st["exit_counts"],
                "regimes": regimes_out,
            }
        )

    hall_of_fame = _load_hall_of_fame(base_dir, methods_out)

    report = {
        "version": 6,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scan_date": max(latest_dates) if latest_dates else "",
        "total_symbols": total_symbols,
        "baseline": {"fwd5_up_rate": base_5_rate, "fwd10_up_rate": base_10_rate, "by_trend_5d": base_t5},
        "methods": methods_out,
        "hall_of_fame": hall_of_fame,
    }

    ls.atomic_write_json(out_path, report)
    print(f"[CZSC V6 BENCHMARK] symbols={total_symbols} base5={base_5_rate}% base10={base_10_rate}% -> {out_path}")
    for m in methods_out:
        ec = m["exit_counts"]
        print(
            f"  {m['id']:18s} tr={m['trades']:4d} win={m['win_rate']:4.1f}% pf={m['profit_factor']:4.2f} "
            f"5d={m['fwd5_edge']:+4.1f}% 10d={m['fwd10_edge']:+4.1f}% "
            f"medCAGR={m['median_cagr']:+6.2f}% medMDD={m['median_mdd']:6.2f}% sh={m['median_sharpe']:+5.2f} | "
            f"sig={ec['信号离场']} fx={ec['分型止损']} atr={ec['ATR止损']} lock={ec['保本止盈']} time={ec['时间止损']}"
        )
    return report


def main() -> int:
    out_path = os.path.join(SCRIPT_DIR, "czsc_v6_benchmark.json")
    run_benchmark(SCRIPT_DIR, out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
