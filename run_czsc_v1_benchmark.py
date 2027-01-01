#!/usr/bin/env python3
"""CZSC V1 — Exact causal port of czsc/py/analyze.py + 77-ticker version benchmark.

Variants evaluated (zero-future-leakage causal confirmation on bar close):
  v1_old_7k     : enable_include=True,  min_bi_len=7, fx_strength="all"
  v1_new_6k     : enable_include=True,  min_bi_len=6, fx_strength="all"
  v1_strong_fx  : enable_include=True,  min_bi_len=6, fx_strength="medium_or_strong"
  v1_raw_no_inc : enable_include=False, min_bi_len=6, fx_strength="all"
"""

from __future__ import annotations

import json
import math
import os
import sys
from datetime import datetime, timezone
from statistics import mean, median
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import run_lower_shadow_scan as ls  # reuse load_watchlist, load_bars_csv, classify_regimes, atomic_write_json

V1_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "v1_old_7k",
        "label": "V1a·老笔7K",
        "name": "V1a 经典老笔 (7K)",
        "description": "开启K线包含处理，笔最小长度7根无包含K线（经典老笔，抗噪更强但确认更慢）。",
        "config": {"enable_include": True, "min_bi_len": 7, "fx_strength": "all"},
    },
    {
        "id": "v1_new_6k",
        "label": "V1b·新笔6K",
        "name": "V1b 标准新笔 (6K)",
        "description": "开启K线包含处理，笔最小长度6根无包含K线（CZSC默认标准新笔）。",
        "config": {"enable_include": True, "min_bi_len": 6, "fx_strength": "all"},
    },
    {
        "id": "v1_strong_fx",
        "label": "V1c·强分型",
        "name": "V1c 强分型新笔 (6K)",
        "description": "标准新笔6K基础上仅保留“中/强”分型确认信号（底分型k3收盘高于k2高点）。",
        "config": {"enable_include": True, "min_bi_len": 6, "fx_strength": "medium_or_strong"},
    },
    {
        "id": "v1_raw_no_inc",
        "label": "V1d·无包含",
        "name": "V1d 无包含对照 (6K)",
        "description": "关闭包含关系处理的消融对照组，检验“去包含”是否真能降低笔破坏与假信号。",
        "config": {"enable_include": False, "min_bi_len": 6, "fx_strength": "all"},
    },
]


def _round2(v: float) -> float:
    return ls.round2(v)


def _round1(v: float) -> float:
    return ls.round1(v)


def _new_bar_from_raw(bar: Dict[str, Any], raw_idx: int) -> Dict[str, Any]:
    return {
        "id": raw_idx,
        "raw_idx": raw_idx,
        "time": bar["time"],
        "date": bar["date"],
        "open": bar["open"],
        "close": bar["close"],
        "high": bar["high"],
        "low": bar["low"],
        "volume": bar.get("volume", 0.0),
        "elements": [bar],
    }


def remove_include(k1: Dict[str, Any], k2: Dict[str, Any], k3: Dict[str, Any], raw_idx: int, enable_include: bool = True) -> Tuple[bool, Dict[str, Any]]:
    if not enable_include:
        return False, _new_bar_from_raw(k3, raw_idx)

    if k1["high"] < k2["high"]:
        direction = "up"
    elif k1["high"] > k2["high"]:
        direction = "down"
    else:
        return False, _new_bar_from_raw(k3, raw_idx)

    is_inc = (k2["high"] <= k3["high"] and k2["low"] >= k3["low"]) or (
        k2["high"] >= k3["high"] and k2["low"] <= k3["low"]
    )
    if not is_inc:
        return False, _new_bar_from_raw(k3, raw_idx)

    if direction == "up":
        high = max(k2["high"], k3["high"])
        low = max(k2["low"], k3["low"])
        if k2["high"] > k3["high"]:
            dt_time, dt_date, chosen_idx = k2["time"], k2["date"], k2["raw_idx"]
        else:
            dt_time, dt_date, chosen_idx = k3["time"], k3["date"], raw_idx
    else:
        high = min(k2["high"], k3["high"])
        low = min(k2["low"], k3["low"])
        if k2["low"] < k3["low"]:
            dt_time, dt_date, chosen_idx = k2["time"], k2["date"], k2["raw_idx"]
        else:
            dt_time, dt_date, chosen_idx = k3["time"], k3["date"], raw_idx

    open_, close = (high, low) if k3["open"] > k3["close"] else (low, high)
    vol = k2["volume"] + k3.get("volume", 0.0)
    elems = [x for x in k2["elements"][:100] if x["time"] != k3["time"]] + [k3]

    return True, {
        "id": k2["id"],
        "raw_idx": chosen_idx,
        "time": dt_time,
        "date": dt_date,
        "open": open_,
        "close": close,
        "high": high,
        "low": low,
        "volume": vol,
        "elements": elems,
    }


def check_fx(k1: Dict[str, Any], k2: Dict[str, Any], k3: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    mark = None
    fx_price = None
    if k1["high"] < k2["high"] and k2["high"] > k3["high"] and k1["low"] < k2["low"] and k2["low"] > k3["low"]:
        mark = "G"
        fx_price = k2["high"]
    elif k1["low"] > k2["low"] and k2["low"] < k3["low"] and k1["high"] > k2["high"] and k2["high"] < k3["high"]:
        mark = "D"
        fx_price = k2["low"]
    if mark is None:
        return None

    if mark == "D":
        if k3["close"] > k1["high"]:
            power_str = "强"
        elif k3["close"] > k2["high"]:
            power_str = "中"
        else:
            power_str = "弱"
    else:
        if k3["close"] < k1["low"]:
            power_str = "强"
        elif k3["close"] < k2["low"]:
            power_str = "中"
        else:
            power_str = "弱"

    zd = max(k1["low"], k2["low"], k3["low"])
    zg = min(k1["high"], k2["high"], k3["high"])

    return {
        "time": k2["time"],
        "date": k2["date"],
        "raw_idx": k2["raw_idx"],
        "mark": mark,
        "high": k2["high"],
        "low": k2["low"],
        "fx": fx_price,
        "power_str": power_str,
        "has_zs": zg >= zd,
        "elements": [k1, k2, k3],
    }


def check_fxs(bars: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    fxs: List[Dict[str, Any]] = []
    for i in range(1, len(bars) - 1):
        fx = check_fx(bars[i - 1], bars[i], bars[i + 1])
        if fx is not None:
            if len(fxs) >= 2 and fx["mark"] == fxs[-1]["mark"]:
                continue
            fxs.append(fx)
    return fxs


def _compute_bi_snr(bars_a: List[Dict[str, Any]]) -> float:
    raws: List[Dict[str, Any]] = []
    for nb in bars_a[1:-1]:
        raws.extend(nb["elements"])
    if not raws:
        return 0.0
    total_change = abs(raws[-1]["close"] - raws[0]["open"])
    diff_abs = sum(abs(x["close"] - x["open"]) for x in raws)
    return round(total_change / diff_abs, 4) if diff_abs > 0 else 0.0


def check_bi(bars: List[Dict[str, Any]], min_bi_len: int = 6) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    fxs = check_fxs(bars)
    if len(fxs) < 2:
        return None, bars

    fx_a = fxs[0]
    if fx_a["mark"] == "D":
        direction = "up"
        cands = [x for x in fxs if x["mark"] == "G" and x["time"] > fx_a["time"] and x["fx"] > fx_a["fx"]]
        fx_b = max(cands, key=lambda x: x["high"], default=None)
    else:
        direction = "down"
        cands = [x for x in fxs if x["mark"] == "D" and x["time"] > fx_a["time"] and x["fx"] < fx_a["fx"]]
        fx_b = min(cands, key=lambda x: x["low"], default=None)

    if fx_b is None:
        return None, bars

    start_t = fx_a["elements"][0]["time"]
    end_t = fx_b["elements"][2]["time"]
    bars_a = [x for x in bars if start_t <= x["time"] <= end_t]
    bars_b = [x for x in bars if x["time"] >= fx_b["elements"][0]["time"]]

    ab_include = (fx_a["high"] > fx_b["high"] and fx_a["low"] < fx_b["low"]) or (
        fx_a["high"] < fx_b["high"] and fx_a["low"] > fx_b["low"]
    )
    if (not ab_include) and len(bars_a) >= min_bi_len:
        bi = {
            "fx_a": fx_a,
            "fx_b": fx_b,
            "direction": direction,
            "start_time": fx_a["time"],
            "end_time": fx_b["time"],
            "start_dt": fx_a["date"],
            "end_dt": fx_b["date"],
            "start_v": fx_a["fx"],
            "end_v": fx_b["fx"],
            "high": max(fx_a["high"], fx_b["high"]),
            "low": min(fx_a["low"], fx_b["low"]),
            "length": len(bars_a),
            "snr": _compute_bi_snr(bars_a),
            "bars": bars_a,
        }
        return bi, bars_b

    return None, bars


def _fx_passes_filter(power_str: str, fx_strength: str) -> bool:
    if fx_strength == "strong_only":
        return power_str == "强"
    if fx_strength == "medium_or_strong":
        return power_str in ("中", "强")
    return True


def analyze_czsc_v1(bars: List[Dict[str, Any]], config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = {
        "enable_include": True,
        "min_bi_len": 6,
        "fx_strength": "all",
        **(config or {}),
    }
    enable_inc = bool(cfg["enable_include"])
    min_bi_len = max(4, int(cfg["min_bi_len"]))
    fx_strength = str(cfg["fx_strength"])

    bars_ubi: List[Dict[str, Any]] = []
    bi_list: List[Dict[str, Any]] = []
    emitted_keys = set()
    signal_by_key: Dict[Tuple[int, str], Dict[str, Any]] = {}
    signals: List[Dict[str, Any]] = []

    for i, bar in enumerate(bars):
        if len(bars_ubi) < 2:
            bars_ubi.append(_new_bar_from_raw(bar, i))
        else:
            has_inc, k3 = remove_include(bars_ubi[-2], bars_ubi[-1], bar, i, enable_include=enable_inc)
            if has_inc:
                bars_ubi[-1] = k3
            else:
                bars_ubi.append(k3)

        if len(bars_ubi) >= 3:
            if not bi_list:
                fxs = check_fxs(bars_ubi)
                if fxs:
                    fx_a = fxs[0]
                    for fx in fxs:
                        if fx["mark"] != fx_a["mark"]:
                            continue
                        if (fx_a["mark"] == "D" and fx["low"] <= fx_a["low"]) or (
                            fx_a["mark"] == "G" and fx["high"] >= fx_a["high"]
                        ):
                            fx_a = fx
                    bars_ubi = [x for x in bars_ubi if x["time"] >= fx_a["elements"][0]["time"]]
                    bi, bars_ubi_ = check_bi(bars_ubi, min_bi_len=min_bi_len)
                    if bi is not None:
                        bi_list.append(bi)
                    bars_ubi = bars_ubi_
            else:
                bi, bars_ubi_ = check_bi(bars_ubi, min_bi_len=min_bi_len)
                bars_ubi = bars_ubi_
                if bi is not None:
                    bi_list.append(bi)

                last_bi = bi_list[-1]
                if (last_bi["direction"] == "up" and bars_ubi[-1]["high"] > last_bi["high"]) or (
                    last_bi["direction"] == "down" and bars_ubi[-1]["low"] < last_bi["low"]
                ):
                    broken_key = (last_bi["end_time"], last_bi["direction"])
                    if broken_key in signal_by_key:
                        signal_by_key[broken_key]["bi_broken_later"] = True
                    anchor_t = last_bi["bars"][-2]["time"]
                    bars_ubi = last_bi["bars"][:-2] + [x for x in bars_ubi if x["time"] >= anchor_t]
                    bi_list.pop(-1)

        # Causal signal emission on bar i close whenever a new finalized bi exists
        if bi_list:
            last_bi = bi_list[-1]
            sig_key = (last_bi["end_time"], last_bi["direction"])
            if sig_key not in emitted_keys:
                emitted_keys.add(sig_key)
                fx_power = last_bi["fx_b"]["power_str"]
                if _fx_passes_filter(fx_power, fx_strength):
                    is_buy = last_bi["direction"] == "down"
                    sig = {
                        "confirm_idx": i,
                        "confirm_time": bar["time"],
                        "confirm_date": bar["date"],
                        "confirm_close": _round2(bar["close"]),
                        "peak_idx": last_bi["fx_b"]["raw_idx"],
                        "peak_time": last_bi["end_time"],
                        "peak_date": last_bi["end_dt"],
                        "peak_price": _round2(last_bi["end_v"]),
                        "lag_bars": i - last_bi["fx_b"]["raw_idx"],
                        "direction": "buy" if is_buy else "sell",
                        "fx_power": fx_power,
                        "fx_has_zs": bool(last_bi["fx_b"]["has_zs"]),
                        "bi_len": last_bi["length"],
                        "bi_snr": last_bi["snr"],
                        "bi_broken_later": False,
                    }
                    signals.append(sig)
                    signal_by_key[sig_key] = sig

    # Unfinished leg (ubi)
    ubi = None
    if bi_list and bars_ubi:
        last_bi = bi_list[-1]
        raw_ubi = [r for nb in bars_ubi for r in nb["elements"]]
        if raw_ubi:
            if last_bi["direction"] == "down":
                ext = max(raw_ubi, key=lambda x: x["high"])
                ubi = {"direction": "up", "start_time": last_bi["end_time"], "start_v": last_bi["end_v"], "end_time": ext["time"], "end_dt": ext["date"], "end_v": ext["high"]}
            else:
                ext = min(raw_ubi, key=lambda x: x["low"])
                ubi = {"direction": "down", "start_time": last_bi["end_time"], "start_v": last_bi["end_v"], "end_time": ext["time"], "end_dt": ext["date"], "end_v": ext["low"]}

    clean_bis = [
        {
            "start_dt": b["start_dt"],
            "end_dt": b["end_dt"],
            "start_time": b["start_time"],
            "end_time": b["end_time"],
            "direction": b["direction"],
            "start_v": _round2(b["start_v"]),
            "end_v": _round2(b["end_v"]),
            "high": _round2(b["high"]),
            "low": _round2(b["low"]),
            "length": b["length"],
            "snr": b["snr"],
            "fx_b_power": b["fx_b"]["power_str"],
        }
        for b in bi_list
    ]

    return {
        "config": {"enable_include": enable_inc, "min_bi_len": min_bi_len, "fx_strength": fx_strength},
        "bis": clean_bis,
        "ubi": ubi,
        "signals": signals,
    }


def _simulate_long_only(bars: List[Dict[str, Any]], signals: List[Dict[str, Any]], commission: float = 0.001) -> Dict[str, Any]:
    sig_map: Dict[int, int] = {}
    for s in signals:
        sig_map[s["confirm_idx"]] = 1 if s["direction"] == "buy" else 0

    cash = 100000.0
    shares = 0.0
    pos = 0
    entry_cash = 0.0
    entry_fee = 0.0
    entry_price = 0.0
    equity: List[float] = []
    trades: List[Dict[str, float]] = []

    for i, b in enumerate(bars):
        price = b["close"]
        target = sig_map.get(i, pos)
        if target != pos:
            if pos == 1:
                rev = shares * price
                fee = rev * commission
                cash += rev - fee
                profit = shares * (price - entry_price) - (entry_fee + fee)
                trades.append({"profit": profit, "ret_pct": (profit / entry_cash * 100.0) if entry_cash > 0 else 0.0})
                shares = 0.0
            if target == 1:
                entry_fee = cash * commission
                entry_cash = cash - entry_fee
                shares = entry_cash / price
                entry_price = price
                cash = 0.0
            pos = target
        equity.append(cash + shares * price)

    if not equity or len(bars) < 2:
        return {"cum_ret": 0.0, "cagr": 0.0, "mdd": 0.0, "sharpe": 0.0, "trades": []}

    init_cap = 100000.0
    final_cap = equity[-1]
    cum_ret = (final_cap / init_cap - 1.0) * 100.0
    days = max(1.0, (bars[-1]["time"] - bars[0]["time"]) / 86400.0)
    years = days / 365.25
    cagr = (math.pow(max(final_cap, 1e-9) / init_cap, 1.0 / years) - 1.0) * 100.0 if years > 0 else 0.0

    peak = equity[0]
    mdd = 0.0
    for eq in equity:
        if eq > peak:
            peak = eq
        dd = (eq - peak) / peak if peak > 0 else 0.0
        if dd < mdd:
            mdd = dd

    rets = [(equity[i] - equity[i - 1]) / equity[i - 1] for i in range(1, len(equity)) if equity[i - 1] > 0]
    if rets:
        mr = mean(rets)
        sr = math.sqrt(sum((r - mr) ** 2 for r in rets) / len(rets))
        sharpe = (mr / sr) * math.sqrt(252.0) if sr > 0 else 0.0
    else:
        sharpe = 0.0

    return {
        "cum_ret": _round2(cum_ret),
        "cagr": _round2(cagr),
        "mdd": _round2(mdd * 100.0),
        "sharpe": _round2(sharpe),
        "trades": trades,
    }


def run_benchmark(base_dir: str, out_path: str) -> Dict[str, Any]:
    watchlist_path = os.path.join(base_dir, "watch_list.json")
    data_dir = os.path.join(base_dir, "data")
    tickers, _ = ls.load_watchlist(watchlist_path)

    base_5_up = base_5_n = 0
    base_10_up = base_10_n = 0
    base_5_rets: List[float] = []
    base_10_rets: List[float] = []
    base_trend = {"bull": [0, 0], "sideways": [0, 0], "bear": [0, 0]}  # [up, n] for 5d

    acc: Dict[str, Dict[str, Any]] = {}
    for preset in V1_PRESETS:
        acc[preset["id"]] = {
            "preset": preset,
            "buy_count": 0,
            "sell_count": 0,
            "lags": [],
            "broken_cnt": 0,
            "sig_total": 0,
            "fwd5": [],
            "fwd10": [],
            "trend5": {"bull": [], "sideways": [], "bear": []},
            "trades": [],
            "cagrs": [],
            "mdds": [],
            "sharpes": [],
            "per_symbol": {},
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
            base_5_n += 1
            if r5 > 0:
                base_5_up += 1
                base_trend[regimes[i]["trend"]][0] += 1
            base_trend[regimes[i]["trend"]][1] += 1
            base_5_rets.append(r5)
            if i + 10 < n:
                r10 = (bars[i + 10]["close"] / bars[i]["close"] - 1.0) * 100.0
                base_10_n += 1
                if r10 > 0:
                    base_10_up += 1
                base_10_rets.append(r10)

        for preset in V1_PRESETS:
            pid = preset["id"]
            res = analyze_czsc_v1(bars, preset["config"])
            sigs = res["signals"]
            st = acc[pid]

            buys = [s for s in sigs if s["direction"] == "buy"]
            sells = [s for s in sigs if s["direction"] == "sell"]
            st["buy_count"] += len(buys)
            st["sell_count"] += len(sells)
            st["sig_total"] += len(sigs)
            st["broken_cnt"] += sum(1 for s in sigs if s["bi_broken_later"])
            st["lags"].extend([s["lag_bars"] for s in sigs])

            for s in buys:
                idx = s["confirm_idx"]
                if idx + 5 < n:
                    r5 = (bars[idx + 5]["close"] / bars[idx]["close"] - 1.0) * 100.0
                    st["fwd5"].append(r5)
                    st["trend5"][regimes[idx]["trend"]].append(r5)
                if idx + 10 < n:
                    r10 = (bars[idx + 10]["close"] / bars[idx]["close"] - 1.0) * 100.0
                    st["fwd10"].append(r10)

            bt = _simulate_long_only(bars, sigs, commission=0.001)
            st["trades"].extend(bt["trades"])
            st["cagrs"].append(bt["cagr"])
            st["mdds"].append(bt["mdd"])
            st["sharpes"].append(bt["sharpe"])

            if sym in ("AAPL", "NVDA", "GOOG", "MSFT", "600570.SS", "600111.SS", "BTC-USD"):
                tw = sum(1 for t in bt["trades"] if t["profit"] > 0)
                st["per_symbol"][sym] = {
                    "bis": len(res["bis"]),
                    "buys": len(buys),
                    "sells": len(sells),
                    "cagr": bt["cagr"],
                    "mdd": bt["mdd"],
                    "sharpe": bt["sharpe"],
                    "win_rate": _round1(tw / len(bt["trades"]) * 100.0) if bt["trades"] else 0.0,
                }

    base_5_rate = _round1(base_5_up / base_5_n * 100.0) if base_5_n else 0.0
    base_10_rate = _round1(base_10_up / base_10_n * 100.0) if base_10_n else 0.0
    base_5_avg = _round2(mean(base_5_rets)) if base_5_rets else 0.0
    base_10_avg = _round2(mean(base_10_rets)) if base_10_rets else 0.0
    base_trend_out = {
        k: _round1(v[0] / v[1] * 100.0) if v[1] else 0.0
        for k, v in base_trend.items()
    }

    versions_out: List[Dict[str, Any]] = []
    for preset in V1_PRESETS:
        pid = preset["id"]
        st = acc[pid]
        f5 = st["fwd5"]
        f10 = st["fwd10"]
        trades = st["trades"]
        winners = [t["profit"] for t in trades if t["profit"] > 0]
        losers = [abs(t["profit"]) for t in trades if t["profit"] <= 0]
        gross_p = sum(winners)
        gross_l = sum(losers)
        pf = _round2(gross_p / gross_l) if gross_l > 0 else (99.0 if gross_p > 0 else 0.0)

        f5_rate = _round1(sum(1 for r in f5 if r > 0) / len(f5) * 100.0) if f5 else 0.0
        f10_rate = _round1(sum(1 for r in f10 if r > 0) / len(f10) * 100.0) if f10 else 0.0

        trend_out = {}
        for tk in ("bull", "sideways", "bear"):
            arr = st["trend5"][tk]
            up_r = _round1(sum(1 for r in arr if r > 0) / len(arr) * 100.0) if arr else 0.0
            trend_out[tk] = {
                "n": len(arr),
                "up_rate_5d": up_r,
                "edge_5d": _round1(up_r - base_trend_out[tk]),
                "avg_ret_5d": _round2(mean(arr)) if arr else 0.0,
            }

        versions_out.append(
            {
                "id": pid,
                "label": preset["label"],
                "name": preset["name"],
                "description": preset["description"],
                "config": preset["config"],
                "buy_count": st["buy_count"],
                "sell_count": st["sell_count"],
                "avg_lag_bars": _round2(mean(st["lags"])) if st["lags"] else 0.0,
                "bi_break_rate": _round1(st["broken_cnt"] / st["sig_total"] * 100.0) if st["sig_total"] else 0.0,
                "fwd5_up_rate": f5_rate,
                "fwd5_edge": _round1(f5_rate - base_5_rate),
                "fwd5_avg_ret": _round2(mean(f5)) if f5 else 0.0,
                "fwd10_up_rate": f10_rate,
                "fwd10_edge": _round1(f10_rate - base_10_rate),
                "fwd10_avg_ret": _round2(mean(f10)) if f10 else 0.0,
                "trades": len(trades),
                "win_rate": _round1(len(winners) / len(trades) * 100.0) if trades else 0.0,
                "avg_trade_ret": _round2(mean([t["ret_pct"] for t in trades])) if trades else 0.0,
                "profit_factor": pf,
                "median_cagr": _round2(median(st["cagrs"])) if st["cagrs"] else 0.0,
                "median_mdd": _round2(median(st["mdds"])) if st["mdds"] else 0.0,
                "median_sharpe": _round2(median(st["sharpes"])) if st["sharpes"] else 0.0,
                "by_trend": trend_out,
                "highlights": st["per_symbol"],
            }
        )

    report = {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scan_date": max(latest_dates) if latest_dates else "",
        "total_symbols": total_symbols,
        "baseline": {
            "fwd5_up_rate": base_5_rate,
            "fwd5_avg_ret": base_5_avg,
            "fwd10_up_rate": base_10_rate,
            "fwd10_avg_ret": base_10_avg,
            "by_trend_5d": base_trend_out,
        },
        "versions": versions_out,
    }

    ls.atomic_write_json(out_path, report)
    print(f"[CZSC V1 BENCHMARK] symbols={total_symbols} base5={base_5_rate}% base10={base_10_rate}% -> {out_path}")
    for v in versions_out:
        print(
            f"  {v['id']:14s} B={v['buy_count']:4d} S={v['sell_count']:4d} "
            f"lag={v['avg_lag_bars']:4.2f}k break={v['bi_break_rate']:4.1f}% "
            f"5d={v['fwd5_up_rate']:4.1f}%({v['fwd5_edge']:+4.1f}%) "
            f"10d={v['fwd10_up_rate']:4.1f}%({v['fwd10_edge']:+4.1f}%) "
            f"trades={v['trades']:4d} win={v['win_rate']:4.1f}% "
            f"pf={v['profit_factor']:4.2f} medCAGR={v['median_cagr']:+5.2f}% "
            f"medMDD={v['median_mdd']:6.2f}% medSharpe={v['median_sharpe']:4.2f}"
        )
    return report


def main() -> int:
    out_path = os.path.join(SCRIPT_DIR, "czsc_v1_benchmark.json")
    run_benchmark(SCRIPT_DIR, out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
