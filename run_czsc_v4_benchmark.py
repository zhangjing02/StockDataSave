#!/usr/bin/env python3
"""CZSC V4 — BI dynamics (SNR/slope/volume) + MACD area/DIF/zero-axis divergence.

All 5 V4 strategies share the V1b geometric base (enable_include=True, min_bi_len=6)
and evaluate strictly causally on raw bar i close (zero future leakage):
  v4a_snr_pullback : 强笔SNR回踩 (cxt_bs_V240526)
  v4b_vol_bs2      : 放量笔二买 (cxt_decision_V240613)
  v4c_macd_area    : MACD面积背驰 (zdy_macd_bc_V230422, th=70)
  v4d_macd_dif_bc  : 中枢DIF背驰 (tas_macd_bc_V230804)
  v4e_dif_zero     : DIF回抽零轴 (tas_dif_zero_V240612)
"""

from __future__ import annotations

import math
import os
import sys
from datetime import datetime, timezone
from statistics import mean
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import run_lower_shadow_scan as ls
import run_czsc_v1_benchmark as v1
import run_czsc_v2_benchmark as v2
import run_czsc_v3_benchmark as v3

V4_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "v4a_snr_pullback",
        "label": "V4a·强笔SNR回踩",
        "short_tag": "SNR",
        "name": "V4a 强笔 SNR 回踩 (V240526)",
        "description": "前笔 SNR≥0.7 且在最近 7 笔中价差/量能/斜率居首时，次笔回踩力度在 10%~70% 之间形成趋势跟随买卖点。",
        "source": "cxt_bs_V240526",
    },
    {
        "id": "v4b_vol_bs2",
        "label": "V4b·放量笔二买",
        "short_tag": "放量",
        "name": "V4b 放量笔二买卖 (V240613)",
        "description": "最近 4 笔中当前笔累计成交量最大且向下不破前低（或向上不破前高），识别机构承接与放量滞涨。",
        "source": "cxt_decision_V240613",
    },
    {
        "id": "v4c_macd_area",
        "label": "V4c·MACD面积背驰",
        "short_tag": "面积背",
        "name": "V4c MACD 面积背驰 (V230422)",
        "description": "5/7/9 笔内中枢成立且中枢将 DIF 拉至零轴对侧，离开段 MACD 面积衰减至进入段 70% 以内且 DIF 不创新极值。",
        "source": "zdy_macd_bc_V230422",
    },
    {
        "id": "v4d_macd_dif_bc",
        "label": "V4d·中枢DIF背驰",
        "short_tag": "DIF背",
        "name": "V4d 中枢 DIF 黄白线背驰 (V230804)",
        "description": "近 5 笔构成有效中枢，末笔刺入 7 笔区间边缘 25% 极值带但分型处 DIF 未创新极值，确认动能衰竭。",
        "source": "tas_macd_bc_V230804",
    },
    {
        "id": "v4e_dif_zero",
        "label": "V4e·DIF回抽零轴",
        "short_tag": "回零轴",
        "name": "V4e DIF 远离后回抽零轴 (V240612)",
        "description": "笔内 DIF 曾显著偏离零轴（超过 |均值|+1σ），末尾回到零轴 ±0.5σ 区间内形成波段拐点。",
        "source": "tas_dif_zero_V240612",
    },
]

V4_PRESET_MAP: Dict[str, Dict[str, Any]] = {p["id"]: p for p in V4_PRESETS}


def _raw_bars_of_fx(fx: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for nb in fx["elements"]:
        out.extend(nb["elements"])
    return out


def _raw_bars_of_bi(bi: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for nb in bi["bars"]:
        out.extend(nb["elements"])
    return out


def _enrich_bi_v4(bi: Dict[str, Any]) -> Dict[str, Any]:
    v3._enrich_bi(bi)
    raws = _raw_bars_of_bi(bi)
    if raws:
        total_change = abs(raws[-1]["close"] - raws[0]["open"])
        diff_abs = sum(abs(r["close"] - r["open"]) for r in raws)
        bi["snr_full"] = round(total_change / diff_abs, 4) if diff_abs > 0 else 0.0
    else:
        bi["snr_full"] = 0.0

    m = len(raws)
    if m >= 2:
        ys = [float(r["close"]) for r in raws]
        xm = (m - 1) / 2.0
        ym = sum(ys) / m
        num = sum((k - xm) * (ys[k] - ym) for k in range(m))
        den = sum((k - xm) ** 2 for k in range(m))
        bi["slope"] = num / den if den > 0 else 0.0
    else:
        bi["slope"] = 0.0
    return bi


def _ema(arr: List[float], period: int) -> List[float]:
    n = len(arr)
    if n == 0:
        return []
    out = [0.0] * n
    out[0] = float(arr[0])
    k1 = 2.0
    k2 = float(period - 1)
    den = float(period + 1)
    for i in range(1, n):
        out[i] = (k1 * float(arr[i]) + out[i - 1] * k2) / den
    return out


def compute_macd(bars: List[Dict[str, Any]], fast: int = 12, slow: int = 26, signal: int = 9) -> Tuple[List[float], List[float], List[float]]:
    closes = [float(b["close"]) for b in bars]
    ema_f = _ema(closes, fast)
    ema_s = _ema(closes, slow)
    dif = [ema_f[i] - ema_s[i] for i in range(len(closes))]
    dea = _ema(dif, signal)
    macd = [(dif[i] - dea[i]) * 2.0 for i in range(len(closes))]
    return dif, dea, macd


def _eval_v4a_snr_pullback(bi_list: List[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    if len(bi_list) < 11:
        return None
    bis = bi_list[-7:]
    b2, b1 = bis[-2], bis[-1]
    max_pp = max(b["power_price"] for b in bis)
    max_pv = max(b["power_volume"] for b in bis)
    max_sl = max(abs(b["slope"]) for b in bis)
    if b2["snr_full"] < 0.7 or (
        b2["power_price"] < max_pp and b2["power_volume"] < max_pv and abs(b2["slope"]) < max_sl
    ):
        return None
    if b2["direction"] == "up" and b1["direction"] == "down":
        if 0.1 * b2["power_price"] < b1["power_price"] < 0.7 * b2["power_price"]:
            return ("buy", f"强笔回踩·SNR{b2['snr_full']:.2f}")
    if b2["direction"] == "down" and b1["direction"] == "up":
        if 0.2 * b2["power_price"] < b1["power_price"] < 0.7 * b2["power_price"]:
            return ("sell", f"强笔反抽·SNR{b2['snr_full']:.2f}")
    return None


def _eval_v4b_vol_bs2(bi_list: List[Dict[str, Any]], bars_ubi: List[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    if len(bi_list) < 6 or len(bars_ubi) > 7:
        return None
    bis = bi_list[-4:]
    last = bis[-1]
    max_vol = max(b["power_volume"] for b in bis)
    if last["power_volume"] != max_vol or last["power_volume"] <= 0:
        return None
    if last["direction"] == "down" and last["low"] != min(b["low"] for b in bis):
        return ("buy", "放量不新低")
    if last["direction"] == "up" and last["high"] != max(b["high"] for b in bis):
        return ("sell", "放量不新高")
    return None


def _eval_v4c_macd_area(
    bi_list: List[Dict[str, Any]],
    bars_ubi: List[Dict[str, Any]],
    dif: List[float],
    macd: List[float],
    time_to_idx: Dict[int, int],
    th: int = 70,
) -> Optional[Tuple[str, str]]:
    if len(bi_list) < 7 or len(bars_ubi) > 7:
        return None
    for n in (9, 7, 5):
        if len(bi_list) < n:
            continue
        bis = bi_list[-n:]
        zs_bis = bis[1:-1]
        if not v3._zs_is_valid(zs_bis):
            continue
        bi1, bi2 = bis[0], bis[-1]
        if bi1["direction"] != bi2["direction"]:
            continue
        b1_raws = _raw_bars_of_bi(bi1)
        b2_raws = _raw_bars_of_bi(bi2)
        if len(b1_raws) < 3 or len(b2_raws) < 3:
            continue
        bi1_macd = [macd[time_to_idx[r["time"]]] for r in b1_raws[1:-1]]
        bi2_macd = [macd[time_to_idx[r["time"]]] for r in b2_raws[1:-1]]
        bi1_dif = dif[time_to_idx[b1_raws[-2]["time"]]]
        bi2_dif = dif[time_to_idx[b2_raws[-2]["time"]]]
        zs_fxb_difs = [dif[time_to_idx[r["time"]]] for b in zs_bis for r in _raw_bars_of_fx(b["fx_b"])]
        min_l = min(b["low"] for b in bis)
        max_h = max(b["high"] for b in bis)

        if bi1["direction"] == "down":
            a1 = sum(-m for m in bi1_macd if m < 0)
            a2 = sum(-m for m in bi2_macd if m < 0)
            dif_zero = max(zs_fxb_difs)
            if (
                a1 > 0
                and a2 <= a1 * th / 100.0
                and bi1["high"] == max_h
                and bi2["low"] == min_l
                and dif_zero > 0
                and bi1_dif < bi2_dif < 0
            ):
                return ("buy", f"面积底背·{n}笔")
        else:
            a1 = sum(m for m in bi1_macd if m > 0)
            a2 = sum(m for m in bi2_macd if m > 0)
            dif_zero = min(zs_fxb_difs)
            if (
                a1 > 0
                and a2 <= a1 * th / 100.0
                and bi1["low"] == min_l
                and bi2["high"] == max_h
                and dif_zero < 0
                and bi1_dif > bi2_dif > 0
            ):
                return ("sell", f"面积顶背·{n}笔")
    return None


def _eval_v4d_macd_dif_bc(
    bi_list: List[Dict[str, Any]],
    bars_ubi: List[Dict[str, Any]],
    dif: List[float],
    time_to_idx: Dict[int, int],
) -> Optional[Tuple[str, str]]:
    if len(bi_list) < 7 or len(bars_ubi) >= 7:
        return None
    bis = bi_list[-7:]
    sub5 = bis[-5:]
    if not v3._zs_is_valid(sub5):
        return None
    dd = min(b["low"] for b in bis)
    gg = max(b["high"] for b in bis)
    b1, b2, b3, b4, b5 = sub5
    if b5["direction"] == "up" and b5["high"] > gg - (gg - dd) / 4.0:
        b5_dif = max(dif[time_to_idx[r["time"]]] for r in _raw_bars_of_fx(b5["fx_b"]))
        od_dif = max(dif[time_to_idx[r["time"]]] for r in _raw_bars_of_fx(b1["fx_b"]) + _raw_bars_of_fx(b3["fx_b"]))
        if 0 < b5_dif < od_dif:
            return ("sell", "DIF顶背驰")
    if b5["direction"] == "down" and b5["low"] < dd + (gg - dd) / 4.0:
        b5_dif = min(dif[time_to_idx[r["time"]]] for r in _raw_bars_of_fx(b5["fx_b"]))
        od_dif = min(dif[time_to_idx[r["time"]]] for r in _raw_bars_of_fx(b1["fx_b"]) + _raw_bars_of_fx(b3["fx_b"]))
        if 0 > b5_dif > od_dif:
            return ("buy", "DIF底背驰")
    return None


def _eval_v4e_dif_zero(
    bar_idx: int,
    bi_list: List[Dict[str, Any]],
    bars_ubi: List[Dict[str, Any]],
    dif: List[float],
    time_to_idx: Dict[int, int],
) -> Optional[Tuple[str, str]]:
    if bar_idx + 1 < 110 or len(bars_ubi) > 7 or not bi_list:
        return None
    bi = bi_list[-1]
    bi_raws = _raw_bars_of_bi(bi)
    if len(bi_raws) < 7:
        return None
    diffs = [dif[time_to_idx[r["time"]]] for r in bi_raws]
    mean_d = sum(diffs) / len(diffs)
    var_d = sum((d - mean_d) ** 2 for d in diffs) / len(diffs)
    std_d = math.sqrt(var_d)
    delta = std_d * 0.5
    abs_mean_d = abs(mean_d)
    last_d = diffs[-1]
    if bi["direction"] == "down" and -delta < last_d < delta and max(diffs) > abs_mean_d + std_d:
        return ("buy", "DIF回抽零轴买")
    if bi["direction"] == "up" and -delta < last_d < delta and min(diffs) < -(abs_mean_d + std_d):
        return ("sell", "DIF回抽零轴卖")
    return None


def analyze_czsc_v4(bars: List[Dict[str, Any]], method_id: str = "v4b_vol_bs2") -> Dict[str, Any]:
    if method_id not in V4_PRESET_MAP:
        raise ValueError(f"Unknown V4 method_id: {method_id}")

    dif, _dea, macd = compute_macd(bars)
    time_to_idx: Dict[int, int] = {b["time"]: idx for idx, b in enumerate(bars)}

    enable_inc = True
    min_bi_len = 6
    bars_ubi: List[Dict[str, Any]] = []
    bi_list: List[Dict[str, Any]] = []
    emitted_keys = set()
    signal_by_key: Dict[Tuple[int, str], Dict[str, Any]] = {}
    signals: List[Dict[str, Any]] = []

    for i, bar in enumerate(bars):
        if len(bars_ubi) < 2:
            bars_ubi.append(v1._new_bar_from_raw(bar, i))
        else:
            has_inc, k3 = v1.remove_include(bars_ubi[-2], bars_ubi[-1], bar, i, enable_include=enable_inc)
            if has_inc:
                bars_ubi[-1] = k3
            else:
                bars_ubi.append(k3)

        if len(bars_ubi) >= 3:
            if not bi_list:
                fxs = v1.check_fxs(bars_ubi)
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
                    bi, bars_ubi_ = v1.check_bi(bars_ubi, min_bi_len=min_bi_len)
                    if bi is not None:
                        bi_list.append(_enrich_bi_v4(bi))
                    bars_ubi = bars_ubi_
            else:
                bi, bars_ubi_ = v1.check_bi(bars_ubi, min_bi_len=min_bi_len)
                bars_ubi = bars_ubi_
                if bi is not None:
                    bi_list.append(_enrich_bi_v4(bi))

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

        if bi_list:
            last_bi = bi_list[-1]
            sig_key = (last_bi["end_time"], last_bi["direction"])
            peak_idx = last_bi["fx_b"]["raw_idx"]
            if sig_key not in emitted_keys and i > peak_idx:
                if method_id == "v4a_snr_pullback":
                    hit = _eval_v4a_snr_pullback(bi_list)
                elif method_id == "v4b_vol_bs2":
                    hit = _eval_v4b_vol_bs2(bi_list, bars_ubi)
                elif method_id == "v4c_macd_area":
                    hit = _eval_v4c_macd_area(bi_list, bars_ubi, dif, macd, time_to_idx, th=70)
                elif method_id == "v4d_macd_dif_bc":
                    hit = _eval_v4d_macd_dif_bc(bi_list, bars_ubi, dif, time_to_idx)
                else:
                    hit = _eval_v4e_dif_zero(i, bi_list, bars_ubi, dif, time_to_idx)

                if hit is not None:
                    sig_dir, sub_tag = hit
                    emitted_keys.add(sig_key)
                    sig = {
                        "confirm_idx": i,
                        "confirm_time": bar["time"],
                        "confirm_date": bar["date"],
                        "confirm_close": v1._round2(bar["close"]),
                        "peak_idx": peak_idx,
                        "peak_time": last_bi["end_time"],
                        "peak_date": last_bi["end_dt"],
                        "peak_price": v1._round2(last_bi["end_v"]),
                        "lag_bars": i - peak_idx,
                        "direction": sig_dir,
                        "sub_tag": sub_tag,
                        "fx_power": last_bi["fx_b"]["power_str"],
                        "bi_len": last_bi["length"],
                        "bi_snr": last_bi["snr_full"],
                        "bi_slope": round(last_bi["slope"], 4),
                        "confirm_dif": round(dif[i], 4),
                        "bi_broken_later": False,
                    }
                    signals.append(sig)
                    signal_by_key[sig_key] = sig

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

    zss = v3.get_zs_seq(bi_list)
    clean_bis = [
        {
            "start_dt": b["start_dt"],
            "end_dt": b["end_dt"],
            "start_time": b["start_time"],
            "end_time": b["end_time"],
            "direction": b["direction"],
            "start_v": v1._round2(b["start_v"]),
            "end_v": v1._round2(b["end_v"]),
            "high": v1._round2(b["high"]),
            "low": v1._round2(b["low"]),
            "length": b["length"],
            "snr": b["snr_full"],
            "slope": round(b["slope"], 4),
            "power_price": b["power_price"],
            "fx_b_power": b["fx_b"]["power_str"],
        }
        for b in bi_list
    ]

    return {
        "method_id": method_id,
        "bis": clean_bis,
        "ubi": ubi,
        "zss": zss,
        "signals": signals,
    }


def run_benchmark(base_dir: str, out_path: str) -> Dict[str, Any]:
    watchlist_path = os.path.join(base_dir, "watch_list.json")
    data_dir = os.path.join(base_dir, "data")
    tickers, _ = ls.load_watchlist(watchlist_path)

    base_5_up = base_5_n = 0
    base_10_up = base_10_n = 0
    base_5_rets: List[float] = []
    base_10_rets: List[float] = []
    base_trend5 = {"bull": [0, 0], "sideways": [0, 0], "bear": [0, 0]}
    base_trend10 = {"bull": [0, 0], "sideways": [0, 0], "bear": [0, 0]}

    v1b_meta = {
        "id": "v1_new_6k",
        "label": "V1b·基准6K",
        "short_tag": "基准",
        "name": "V1b 标准新笔基准 (6K)",
        "description": "V4 共享的几何底座（含包含处理、最小6K新笔）直接成笔确认信号，作为统一对比基线。",
        "source": "czsc/py/analyze.py (V1b baseline)",
    }
    acc_v1b = v2._new_acc(v1b_meta)
    acc_v4 = {p["id"]: v2._new_acc(p) for p in V4_PRESETS}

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
            base_5_rets.append(r5)
            if i + 10 < n:
                r10 = (bars[i + 10]["close"] / bars[i]["close"] - 1.0) * 100.0
                base_10_n += 1
                if r10 > 0:
                    base_10_up += 1
                    base_trend10[tk][0] += 1
                base_trend10[tk][1] += 1
                base_10_rets.append(r10)

        res_v1b = v1.analyze_czsc_v1(bars, {"enable_include": True, "min_bi_len": 6, "fx_strength": "all"})
        v2._record_result(acc_v1b, sym, bars, regimes, res_v1b)

        for p in V4_PRESETS:
            pid = p["id"]
            res_v4 = analyze_czsc_v4(bars, method_id=pid)
            v2._record_result(acc_v4[pid], sym, bars, regimes, res_v4)

    base_5_rate = v1._round1(base_5_up / base_5_n * 100.0) if base_5_n else 0.0
    base_10_rate = v1._round1(base_10_up / base_10_n * 100.0) if base_10_n else 0.0
    base_t5 = {k: v1._round1(v[0] / v[1] * 100.0) if v[1] else 0.0 for k, v in base_trend5.items()}
    base_t10 = {k: v1._round1(v[0] / v[1] * 100.0) if v[1] else 0.0 for k, v in base_trend10.items()}

    v1b_out = v2._finalize_acc(acc_v1b, base_5_rate, base_10_rate, base_t5, base_t10)
    methods_out = [v2._finalize_acc(acc_v4[p["id"]], base_5_rate, base_10_rate, base_t5, base_t10) for p in V4_PRESETS]

    report = {
        "version": 4,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scan_date": max(latest_dates) if latest_dates else "",
        "total_symbols": total_symbols,
        "baseline": {
            "fwd5_up_rate": base_5_rate,
            "fwd5_avg_ret": v1._round2(mean(base_5_rets)) if base_5_rets else 0.0,
            "fwd10_up_rate": base_10_rate,
            "fwd10_avg_ret": v1._round2(mean(base_10_rets)) if base_10_rets else 0.0,
            "by_trend_5d": base_t5,
            "by_trend_10d": base_t10,
        },
        "v1b_baseline": v1b_out,
        "methods": methods_out,
    }

    ls.atomic_write_json(out_path, report)
    print(f"[CZSC V4 BENCHMARK] symbols={total_symbols} base5={base_5_rate}% base10={base_10_rate}% -> {out_path}")
    for row in [v1b_out] + methods_out:
        rg = row["regimes"]
        print(
            f"  {row['id']:16s} B={row['buy_count']:4d} S={row['sell_count']:4d} "
            f"lag={row['avg_lag_bars']:4.2f}k break={row['bi_break_rate']:4.1f}% "
            f"5d={row['fwd5_up_rate']:4.1f}%({row['fwd5_edge']:+4.1f}%) "
            f"10d={row['fwd10_up_rate']:4.1f}%({row['fwd10_edge']:+4.1f}%) "
            f"tr={row['trades']:4d} win={row['win_rate']:4.1f}% pf={row['profit_factor']:4.2f} "
            f"medCAGR={row['median_cagr']:+6.2f}% medMDD={row['median_mdd']:6.2f}% sh={row['median_sharpe']:+5.2f} | "
            f"bull={rg['bull']['fwd5_edge']:+4.1f} side={rg['sideways']['fwd5_edge']:+4.1f} bear={rg['bear']['fwd5_edge']:+4.1f}"
        )
    return report


def main() -> int:
    out_path = os.path.join(SCRIPT_DIR, "czsc_v4_benchmark.json")
    run_benchmark(SCRIPT_DIR, out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
