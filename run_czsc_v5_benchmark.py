#!/usr/bin/env python3
"""CZSC V5 — Strictly causal multi-timeframe resonance (Weekly + Daily).

Weekly bars are aggregated incrementally from daily bars strictly PRIOR to the
current week (never peeking at Friday's close mid-week). Both Python and JS
share identical Monday-UTC week keying and state-machine advancement.
  v5a_zs_resonance  : 大小中枢共振 (cxt_zhong_shu_gong_zhen_V221221)
  v5b_wk_trend_d_bs : 周顺势日底分 (周笔方向 + 周MA20 + 日笔确认)
  v5c_wk_zs_break   : 跨级别三买卖 (突破周中枢ZG回踩 + 破ZD/背驰离场)
  v5d_wk_d_pause    : 区间套周日停顿 (周线成笔 + 日线分型停顿)
"""

from __future__ import annotations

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

V5_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "v5a_zs_resonance",
        "label": "V5a·大小中枢共振",
        "short_tag": "共振",
        "name": "V5a 大小级别中枢共振 (V221221)",
        "description": "周线与日线最近三笔均构成有效中枢，日线中枢低点高于周线中轴且日线向下笔完成触发共振买点。",
        "source": "cxt_zhong_shu_gong_zhen_V221221",
    },
    {
        "id": "v5b_wk_trend_d_bs",
        "label": "V5b·周顺势日底分",
        "short_tag": "周顺",
        "name": "V5b 周顺势 + 日笔买卖",
        "description": "仅在周线向上运行且收盘高于已完结周MA20时参与日线向下笔底分型；周线转弱或破周MA20时逢顶分型离场。",
        "source": "Multi-timeframe trend filter (Weekly BI + MA20)",
    },
    {
        "id": "v5c_wk_zs_break",
        "label": "V5c·跨级别三买卖",
        "short_tag": "跨三",
        "name": "V5c 跨级别周中枢三买卖",
        "description": "突破最近已确认周线中枢 ZG 后日线回踩不破 ZG 视为跨级别三买；跌破 ZD 或上方笔背驰离场。",
        "source": "Weekly ZS breakout + Daily pullback",
    },
    {
        "id": "v5d_wk_d_pause",
        "label": "V5d·区间套周日停顿",
        "short_tag": "区套",
        "name": "V5d 区间套周日停顿共振",
        "description": "周线向下笔已成笔确认且日线同步向下笔后出现分型停顿（收盘站稳k3高点），双周期同步锁定拐点。",
        "source": "Weekly BI + Daily pause resonance",
    },
]

V5_PRESET_MAP: Dict[str, Dict[str, Any]] = {p["id"]: p for p in V5_PRESETS}


def week_monday_key(date_str: str) -> int:
    dt = datetime.strptime(date_str[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp()) - dt.weekday() * 86400


def _step_czsc_state(
    bars_ubi: List[Dict[str, Any]],
    bi_list: List[Dict[str, Any]],
    bar: Dict[str, Any],
    raw_idx: int,
    min_bi_len: int,
    signal_by_key: Optional[Dict[Tuple[int, str], Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    if len(bars_ubi) < 2:
        bars_ubi.append(v1._new_bar_from_raw(bar, raw_idx))
    else:
        has_inc, k3 = v1.remove_include(bars_ubi[-2], bars_ubi[-1], bar, raw_idx, enable_include=True)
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
                    bi_list.append(v3._enrich_bi(bi))
                bars_ubi = bars_ubi_
        else:
            bi, bars_ubi_ = v1.check_bi(bars_ubi, min_bi_len=min_bi_len)
            bars_ubi = bars_ubi_
            if bi is not None:
                bi_list.append(v3._enrich_bi(bi))

            last_bi = bi_list[-1]
            if (last_bi["direction"] == "up" and bars_ubi[-1]["high"] > last_bi["high"]) or (
                last_bi["direction"] == "down" and bars_ubi[-1]["low"] < last_bi["low"]
            ):
                if signal_by_key is not None:
                    broken_key = (last_bi["end_time"], last_bi["direction"])
                    if broken_key in signal_by_key:
                        signal_by_key[broken_key]["bi_broken_later"] = True
                anchor_t = last_bi["bars"][-2]["time"]
                bars_ubi = last_bi["bars"][:-2] + [x for x in bars_ubi if x["time"] >= anchor_t]
                bi_list.pop(-1)

    return bars_ubi


def _eval_v5_signal(
    method_id: str,
    wk_bi_list: List[Dict[str, Any]],
    wk_zss: List[Dict[str, Any]],
    wk_ma20: Optional[float],
    d_bi_list: List[Dict[str, Any]],
    d_bars_ubi: List[Dict[str, Any]],
    bar: Dict[str, Any],
) -> Optional[Tuple[str, str]]:
    if method_id == "v5a_zs_resonance":
        if len(wk_bi_list) < 5 or len(d_bi_list) < 5:
            return None
        w3 = wk_bi_list[-3:]
        d3 = d_bi_list[-3:]
        w_zg = min(b["high"] for b in w3)
        w_zd = max(b["low"] for b in w3)
        w_zz = w_zd + (w_zg - w_zd) / 2.0
        d_zg = min(b["high"] for b in d3)
        d_zd = max(b["low"] for b in d3)
        d_dd = min(b["low"] for b in d3)
        d_gg = max(b["high"] for b in d3)
        if not (w_zd < w_zg and d_zd < d_zg):
            return None
        if d_dd > w_zz and d_bi_list[-1]["direction"] == "down":
            return ("buy", "周中轴上共振买")
        if d_gg < w_zz and d_bi_list[-1]["direction"] == "up":
            return ("sell", "周中轴下共振卖")
        return None

    if method_id == "v5b_wk_trend_d_bs":
        if len(wk_bi_list) < 2 or wk_ma20 is None or len(d_bi_list) < 3:
            return None
        wk_dir = "up" if wk_bi_list[-1]["direction"] == "down" else "down"
        d_last_dir = d_bi_list[-1]["direction"]
        if wk_dir == "up" and bar["close"] > wk_ma20 and d_last_dir == "down":
            return ("buy", "周多·日底分")
        if (wk_dir == "down" or bar["close"] < wk_ma20) and d_last_dir == "up":
            return ("sell", "周弱·日顶分")
        return None

    if method_id == "v5c_wk_zs_break":
        if not wk_zss or len(d_bi_list) < 3:
            return None
        wzs = wk_zss[-1]
        d_last = d_bi_list[-1]
        d_prev3 = d_bi_list[-3]
        if d_last["direction"] == "down" and d_last["low"] > wzs["zg"]:
            return ("buy", "跨级别三买")
        if d_last["direction"] == "up":
            if d_last["high"] < wzs["zd"]:
                return ("sell", "跨级别三卖")
            if d_last["high"] > wzs["zg"] and d_last["high"] > d_prev3["high"] and d_last["power_price"] < d_prev3["power_price"]:
                return ("sell", "周上背驰卖")
        return None

    if method_id == "v5d_wk_d_pause":
        if len(wk_bi_list) < 3 or len(d_bi_list) < 3 or len(d_bars_ubi) < 4 or len(d_bars_ubi) > 6:
            return None
        d_last = d_bi_list[-1]
        if d_last["length"] < 6:
            return None
        k3_raws = d_last["fx_b"]["elements"][2]["elements"]
        if not k3_raws or bar["time"] <= k3_raws[-1]["time"]:
            return None
        k3_high = max(r["high"] for r in k3_raws)
        k3_low = min(r["low"] for r in k3_raws)
        wk_dir = wk_bi_list[-1]["direction"]
        if wk_dir == "down" and d_last["direction"] == "down" and bar["close"] > k3_high:
            return ("buy", "周底·日停顿")
        if wk_dir == "up" and d_last["direction"] == "up" and bar["close"] < k3_low:
            return ("sell", "周顶·日停顿")
        return None

    raise ValueError(f"Unknown V5 method_id: {method_id}")


def analyze_czsc_v5(bars: List[Dict[str, Any]], method_id: str = "v5b_wk_trend_d_bs") -> Dict[str, Any]:
    if method_id not in V5_PRESET_MAP:
        raise ValueError(f"Unknown V5 method_id: {method_id}")

    wk_bars_ubi: List[Dict[str, Any]] = []
    wk_bi_list: List[Dict[str, Any]] = []
    wk_zss: List[Dict[str, Any]] = []
    completed_wk_closes: List[float] = []
    wk_ma20: Optional[float] = None
    cur_wk_key: Optional[int] = None
    cur_wk_bar: Optional[Dict[str, Any]] = None
    wk_raw_idx = 0

    d_bars_ubi: List[Dict[str, Any]] = []
    d_bi_list: List[Dict[str, Any]] = []
    emitted_keys = set()
    signal_by_key: Dict[Tuple[int, str], Dict[str, Any]] = {}
    signals: List[Dict[str, Any]] = []

    for i, bar in enumerate(bars):
        wk_key = week_monday_key(bar["date"])
        if cur_wk_key is None:
            cur_wk_key = wk_key
            cur_wk_bar = {
                "time": bar["time"],
                "date": bar["date"],
                "open": float(bar["open"]),
                "high": float(bar["high"]),
                "low": float(bar["low"]),
                "close": float(bar["close"]),
                "volume": float(bar.get("volume", 0.0)),
            }
        elif wk_key != cur_wk_key:
            # Finalize strictly prior week BEFORE seeing this bar's week impact
            assert cur_wk_bar is not None
            completed_wk_closes.append(cur_wk_bar["close"])
            if len(completed_wk_closes) >= 20:
                wk_ma20 = sum(completed_wk_closes[-20:]) / 20.0
            wk_bars_ubi = _step_czsc_state(wk_bars_ubi, wk_bi_list, cur_wk_bar, wk_raw_idx, min_bi_len=5)
            wk_raw_idx += 1
            wk_zss = v3.get_zs_seq(wk_bi_list)

            cur_wk_key = wk_key
            cur_wk_bar = {
                "time": bar["time"],
                "date": bar["date"],
                "open": float(bar["open"]),
                "high": float(bar["high"]),
                "low": float(bar["low"]),
                "close": float(bar["close"]),
                "volume": float(bar.get("volume", 0.0)),
            }
        else:
            assert cur_wk_bar is not None
            cur_wk_bar["time"] = bar["time"]
            cur_wk_bar["date"] = bar["date"]
            if float(bar["high"]) > cur_wk_bar["high"]:
                cur_wk_bar["high"] = float(bar["high"])
            if float(bar["low"]) < cur_wk_bar["low"]:
                cur_wk_bar["low"] = float(bar["low"])
            cur_wk_bar["close"] = float(bar["close"])
            cur_wk_bar["volume"] += float(bar.get("volume", 0.0))

        d_bars_ubi = _step_czsc_state(d_bars_ubi, d_bi_list, bar, i, min_bi_len=6, signal_by_key=signal_by_key)

        if d_bi_list:
            last_bi = d_bi_list[-1]
            sig_key = (last_bi["end_time"], last_bi["direction"])
            peak_idx = last_bi["fx_b"]["raw_idx"]
            if sig_key not in emitted_keys and i > peak_idx:
                hit = _eval_v5_signal(method_id, wk_bi_list, wk_zss, wk_ma20, d_bi_list, d_bars_ubi, bar)
                if hit is not None:
                    sig_dir, sub_tag = hit
                    emitted_keys.add(sig_key)
                    wk_dir_str = wk_bi_list[-1]["direction"] if wk_bi_list else "none"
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
                        "wk_bi_dir": wk_dir_str,
                        "wk_ma20": v1._round2(wk_ma20) if wk_ma20 is not None else None,
                        "bi_len": last_bi["length"],
                        "bi_snr": last_bi["snr"],
                        "bi_broken_later": False,
                    }
                    signals.append(sig)
                    signal_by_key[sig_key] = sig

    ubi = None
    if d_bi_list and d_bars_ubi:
        last_bi = d_bi_list[-1]
        raw_ubi = [r for nb in d_bars_ubi for r in nb["elements"]]
        if raw_ubi:
            if last_bi["direction"] == "down":
                ext = max(raw_ubi, key=lambda x: x["high"])
                ubi = {"direction": "up", "start_time": last_bi["end_time"], "start_v": last_bi["end_v"], "end_time": ext["time"], "end_dt": ext["date"], "end_v": ext["high"]}
            else:
                ext = min(raw_ubi, key=lambda x: x["low"])
                ubi = {"direction": "down", "start_time": last_bi["end_time"], "start_v": last_bi["end_v"], "end_time": ext["time"], "end_dt": ext["date"], "end_v": ext["low"]}

    def _clean_bi(b: Dict[str, Any]) -> Dict[str, Any]:
        return {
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
            "snr": b["snr"],
            "fx_b_power": b["fx_b"]["power_str"],
        }

    return {
        "method_id": method_id,
        "bis": [_clean_bi(b) for b in d_bi_list],
        "ubi": ubi,
        "wk_bis": [_clean_bi(b) for b in wk_bi_list],
        "wk_zss": wk_zss,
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
        "description": "V5 共享的日线几何底座直接成笔确认信号，作为多级别共振对比基线。",
        "source": "czsc/py/analyze.py (V1b baseline)",
    }
    acc_v1b = v2._new_acc(v1b_meta)
    acc_v5 = {p["id"]: v2._new_acc(p) for p in V5_PRESETS}

    total_symbols = 0
    total_wk_zss = 0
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

        for idx_p, p in enumerate(V5_PRESETS):
            pid = p["id"]
            res_v5 = analyze_czsc_v5(bars, method_id=pid)
            if idx_p == 0:
                total_wk_zss += len(res_v5["wk_zss"])
            v2._record_result(acc_v5[pid], sym, bars, regimes, res_v5)

    base_5_rate = v1._round1(base_5_up / base_5_n * 100.0) if base_5_n else 0.0
    base_10_rate = v1._round1(base_10_up / base_10_n * 100.0) if base_10_n else 0.0
    base_t5 = {k: v1._round1(v[0] / v[1] * 100.0) if v[1] else 0.0 for k, v in base_trend5.items()}
    base_t10 = {k: v1._round1(v[0] / v[1] * 100.0) if v[1] else 0.0 for k, v in base_trend10.items()}

    v1b_out = v2._finalize_acc(acc_v1b, base_5_rate, base_10_rate, base_t5, base_t10)
    methods_out = [v2._finalize_acc(acc_v5[p["id"]], base_5_rate, base_10_rate, base_t5, base_t10) for p in V5_PRESETS]

    report = {
        "version": 5,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scan_date": max(latest_dates) if latest_dates else "",
        "total_symbols": total_symbols,
        "total_wk_zs_pivots": total_wk_zss,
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
    print(f"[CZSC V5 BENCHMARK] symbols={total_symbols} wk_zss={total_wk_zss} base5={base_5_rate}% base10={base_10_rate}% -> {out_path}")
    for row in [v1b_out] + methods_out:
        rg = row["regimes"]
        print(
            f"  {row['id']:18s} B={row['buy_count']:4d} S={row['sell_count']:4d} "
            f"lag={row['avg_lag_bars']:4.2f}k break={row['bi_break_rate']:4.1f}% "
            f"5d={row['fwd5_up_rate']:4.1f}%({row['fwd5_edge']:+4.1f}%) "
            f"10d={row['fwd10_up_rate']:4.1f}%({row['fwd10_edge']:+4.1f}%) "
            f"tr={row['trades']:4d} win={row['win_rate']:4.1f}% pf={row['profit_factor']:4.2f} "
            f"medCAGR={row['median_cagr']:+6.2f}% medMDD={row['median_mdd']:6.2f}% sh={row['median_sharpe']:+5.2f} | "
            f"bull={rg['bull']['fwd5_edge']:+4.1f} side={rg['sideways']['fwd5_edge']:+4.1f} bear={rg['bear']['fwd5_edge']:+4.1f}"
        )
    return report


def main() -> int:
    out_path = os.path.join(SCRIPT_DIR, "czsc_v5_benchmark.json")
    run_benchmark(SCRIPT_DIR, out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
