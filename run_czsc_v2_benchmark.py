#!/usr/bin/env python3
"""CZSC V2 — 5 causal 'current bi-end' schools vs V1b baseline + 77-ticker benchmark.

All 5 V2 methods share the V1b geometric base (enable_include=True, min_bi_len=6)
and evaluate strictly causally on raw bar i close (zero future leakage):
  v2a_pause      : 分型停顿 (zdy_bi_end_V230406 + byi_bi_end_V230106 strong tag)
  v2b_verify_fx  : 验证分型 (byi_bi_end_V230107)
  v2c_biaoli     : 表里关系 (cxt_bi_status_V230101)
  v2d_mini_zs    : 小中枢波峰 (cxt_bi_end_V230618)
  v2e_fast_break : 快速突破 (cxt_bi_end_V230815)
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from statistics import mean, median
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import run_lower_shadow_scan as ls
import run_czsc_v1_benchmark as v1

V2_VERIFY_MAX_UBI = 7

V2_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "v2a_pause",
        "label": "V2a·分型停顿",
        "short_tag": "停顿",
        "name": "V2a 分型停顿 (V230406/V230106)",
        "description": "分型形成后等待后续K线收盘站稳分型第3根K线极值（强实体突破整个分型标记为强停顿），过滤假毛刺。",
        "source": "zdy_bi_end_V230406 + byi_bi_end_V230106",
    },
    {
        "id": "v2b_verify_fx",
        "label": "V2b·验证分型",
        "short_tag": "验证",
        "name": "V2b 验证分型 (V230107)",
        "description": "要求未完成笔内出现同向二次分型且不再创新低/新高（底抬高/顶降低）形成双确认，显著降低抄底接刀风险。",
        "source": "byi_bi_end_V230107",
    },
    {
        "id": "v2c_biaoli",
        "label": "V2c·表里关系",
        "short_tag": "表里",
        "name": "V2c 表里关系 (V230101)",
        "description": "未完成笔长度超过7根无包含K线且同向分型延伸时判定表里一致转折，用时间与结构换取更高确定性。",
        "source": "cxt_bi_status_V230101",
    },
    {
        "id": "v2d_mini_zs",
        "label": "V2d·小中枢波峰",
        "short_tag": "中枢",
        "name": "V2d 笔内小中枢波峰 (V230618)",
        "description": "将笔内K线价格区间映射到100分位统计重叠波峰数作为近似次级别中枢，并要求内部最后两段分型振幅收敛。",
        "source": "cxt_bi_end_V230618",
    },
    {
        "id": "v2e_fast_break",
        "label": "V2e·快速突破",
        "short_tag": "快突",
        "name": "V2e 快速反向突破 (V230815)",
        "description": "成笔后前4根无包含K线内迅速反向突破前一笔极值（反包上破/下破），捕捉V型反转与剧烈洗盘。",
        "source": "cxt_bi_end_V230815",
    },
]

V2_PRESET_MAP: Dict[str, Dict[str, Any]] = {p["id"]: p for p in V2_PRESETS}


def _solid(bar: Dict[str, Any]) -> float:
    return abs(bar["close"] - bar["open"])


def _upper(bar: Dict[str, Any]) -> float:
    return bar["high"] - max(bar["open"], bar["close"])


def _lower(bar: Dict[str, Any]) -> float:
    return min(bar["open"], bar["close"]) - bar["low"]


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


def cal_zs_number(raw_bars: List[Dict[str, Any]]) -> int:
    """Count price-overlap peaks across raw_bars[:-1] mapped onto [0..100]."""
    sample = raw_bars[:-1]
    if len(sample) < 2:
        return 0
    max_p = max(b["high"] for b in sample)
    min_p = min(b["low"] for b in sample)
    rng = max_p - min_p
    if rng <= 0:
        return 0

    counts = [0] * 101
    for b in sample:
        hi_idx = min(100, max(0, int(100.0 * (b["high"] - min_p) / rng)))
        lo_idx = min(100, max(0, int(100.0 * (b["low"] - min_p) / rng)))
        for k in range(lo_idx, hi_idx + 1):
            counts[k] += 1

    peak_count = 0
    for k in range(1, 100):
        if counts[k] == 1 and counts[k] < counts[k - 1]:
            peak_count += 1
    return peak_count


def _eval_v2_signal(
    method_id: str,
    bi_list: List[Dict[str, Any]],
    bars_ubi: List[Dict[str, Any]],
    bar: Dict[str, Any],
    verify_max_ubi: int = V2_VERIFY_MAX_UBI,
) -> Optional[Tuple[str, str]]:
    if not bi_list or not bars_ubi:
        return None
    last_bi = bi_list[-1]
    direction = last_bi["direction"]

    if method_id == "v2a_pause":
        if len(bi_list) < 3 or len(bars_ubi) < 4 or len(bars_ubi) > 6 or last_bi["length"] < 6:
            return None
        k3_raws = last_bi["fx_b"]["elements"][2]["elements"]
        if not k3_raws or bar["time"] <= k3_raws[-1]["time"]:
            return None
        k3_high = max(r["high"] for r in k3_raws)
        k3_low = min(r["low"] for r in k3_raws)
        fx_raws = _raw_bars_of_fx(last_bi["fx_b"])
        s_body = _solid(bar)
        wick_max = max(_upper(bar), _lower(bar))
        if direction == "down" and bar["close"] > k3_high:
            fx_hi = max(r["high"] for r in fx_raws)
            is_strong = bar["close"] > fx_hi and bar["close"] > bar["open"] and s_body > wick_max
            return ("buy", "强停顿" if is_strong else "标准停顿")
        if direction == "up" and bar["close"] < k3_low:
            fx_lo = min(r["low"] for r in fx_raws)
            is_strong = bar["close"] < fx_lo and bar["close"] < bar["open"] and s_body > wick_max
            return ("sell", "强停顿" if is_strong else "标准停顿")
        return None

    if method_id == "v2b_verify_fx":
        if len(bi_list) < 3 or len(bars_ubi) > verify_max_ubi:
            return None
        ubi_fxs = v1.check_fxs(bars_ubi)
        if len(ubi_fxs) < 3:
            return None
        fx1, fx2, fx3 = ubi_fxs[-3], ubi_fxs[-2], ubi_fxs[-1]
        fx3_last_raw = fx3["elements"][2]["elements"][-1]
        if not (last_bi["fx_b"]["time"] == fx1["time"] and fx1["mark"] == fx3["mark"] and bar["time"] == fx3_last_raw["time"]):
            return None
        closes = [r["close"] for r in _raw_bars_of_fx(fx1) + _raw_bars_of_fx(fx2)]
        _high = max(closes)
        _low = min(closes)
        s_body = _solid(bar)
        wick_max = max(_upper(bar), _lower(bar))
        if direction == "down" and fx1["mark"] == "D" and fx3["low"] > fx1["low"]:
            is_strong = s_body > wick_max and bar["close"] > bar["open"] and bar["close"] > _high
            return ("buy", "强验证" if is_strong else "弱验证")
        if direction == "up" and fx1["mark"] == "G" and fx3["high"] < fx1["high"]:
            is_strong = s_body > wick_max and bar["close"] < bar["open"] and bar["close"] < _low
            return ("sell", "强验证" if is_strong else "弱验证")
        return None

    if method_id == "v2c_biaoli":
        if len(bi_list) < 3:
            return None
        ubi_fxs = v1.check_fxs(bars_ubi)
        if not ubi_fxs:
            return None
        if direction == "down":
            v1_state = "向上" if len(bars_ubi) > 7 else "向下"
        else:
            v1_state = "向下" if len(bars_ubi) > 7 else "向上"
        last_ufx = ubi_fxs[-1]
        if last_ufx["mark"] == "D":
            v2_state = "底分" if v1_state == "向下" else "延伸"
        else:
            v2_state = "顶分" if v1_state == "向上" else "延伸"
        if direction == "down" and v1_state == "向上" and v2_state == "延伸":
            return ("buy", "向上延伸")
        if direction == "up" and v1_state == "向下" and v2_state == "延伸":
            return ("sell", "向下延伸")
        return None

    if method_id == "v2d_mini_zs":
        if len(bi_list) < 7 or len(bars_ubi) > 5:
            return None
        zs_count = cal_zs_number(_raw_bars_of_bi(last_bi))
        bi_fxs = v1.check_fxs(last_bi["bars"])
        if (
            len(bi_fxs) >= 4
            and zs_count >= 1
            and abs(bi_fxs[-4]["fx"] - bi_fxs[-3]["fx"]) > abs(bi_fxs[-2]["fx"] - bi_fxs[-1]["fx"])
        ):
            sig_dir = "buy" if direction == "down" else "sell"
            return (sig_dir, f"{zs_count}小中枢")
        return None

    if method_id == "v2e_fast_break":
        if len(bi_list) < 5 or len(bars_ubi) >= 5:
            return None
        last_nb = bars_ubi[-1]
        if direction == "down" and last_nb["high"] > last_bi["high"]:
            return ("buy", "反包上破")
        if direction == "up" and last_nb["low"] < last_bi["low"]:
            return ("sell", "反包下破")
        return None

    raise ValueError(f"Unknown V2 method_id: {method_id}")


def analyze_czsc_v2(
    bars: List[Dict[str, Any]],
    method_id: str = "v2a_pause",
    verify_max_ubi: int = V2_VERIFY_MAX_UBI,
) -> Dict[str, Any]:
    if method_id not in V2_PRESET_MAP:
        raise ValueError(f"Unknown V2 method_id: {method_id}")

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
                        bi_list.append(bi)
                    bars_ubi = bars_ubi_
            else:
                bi, bars_ubi_ = v1.check_bi(bars_ubi, min_bi_len=min_bi_len)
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

        # Strictly causal V2 check on bar i close
        if bi_list:
            last_bi = bi_list[-1]
            sig_key = (last_bi["end_time"], last_bi["direction"])
            peak_idx = last_bi["fx_b"]["raw_idx"]
            if sig_key not in emitted_keys and i > peak_idx:
                hit = _eval_v2_signal(method_id, bi_list, bars_ubi, bar, verify_max_ubi=verify_max_ubi)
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
                        "bi_snr": last_bi["snr"],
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
            "snr": b["snr"],
            "fx_b_power": b["fx_b"]["power_str"],
        }
        for b in bi_list
    ]

    return {
        "method_id": method_id,
        "bis": clean_bis,
        "ubi": ubi,
        "signals": signals,
    }


def _new_acc(meta: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "meta": meta,
        "buy_count": 0,
        "sell_count": 0,
        "lags": [],
        "broken_cnt": 0,
        "sig_total": 0,
        "fwd5": [],
        "fwd10": [],
        "trend5": {"bull": [], "sideways": [], "bear": []},
        "trend10": {"bull": [], "sideways": [], "bear": []},
        "trades": [],
        "cagrs": [],
        "mdds": [],
        "sharpes": [],
        "per_symbol": {},
    }


def _finalize_acc(st: Dict[str, Any], base_5_rate: float, base_10_rate: float, base_trend5: Dict[str, float], base_trend10: Dict[str, float]) -> Dict[str, Any]:
    meta = st["meta"]
    f5 = st["fwd5"]
    f10 = st["fwd10"]
    trades = st["trades"]
    winners = [t["profit"] for t in trades if t["profit"] > 0]
    losers = [abs(t["profit"]) for t in trades if t["profit"] <= 0]
    gross_p = sum(winners)
    gross_l = sum(losers)
    pf = v1._round2(gross_p / gross_l) if gross_l > 0 else (99.0 if gross_p > 0 else 0.0)

    f5_rate = v1._round1(sum(1 for r in f5 if r > 0) / len(f5) * 100.0) if f5 else 0.0
    f10_rate = v1._round1(sum(1 for r in f10 if r > 0) / len(f10) * 100.0) if f10 else 0.0

    regimes_out = {}
    for tk in ("bull", "sideways", "bear"):
        a5 = st["trend5"][tk]
        a10 = st["trend10"][tk]
        u5 = v1._round1(sum(1 for r in a5 if r > 0) / len(a5) * 100.0) if a5 else 0.0
        u10 = v1._round1(sum(1 for r in a10 if r > 0) / len(a10) * 100.0) if a10 else 0.0
        regimes_out[tk] = {
            "n": len(a5),
            "fwd5_up_rate": u5,
            "fwd5_edge": v1._round1(u5 - base_trend5[tk]),
            "fwd5_avg_ret": v1._round2(mean(a5)) if a5 else 0.0,
            "fwd10_up_rate": u10,
            "fwd10_edge": v1._round1(u10 - base_trend10[tk]),
        }

    return {
        "id": meta["id"],
        "label": meta["label"],
        "short_tag": meta.get("short_tag", ""),
        "name": meta["name"],
        "description": meta["description"],
        "source": meta.get("source", ""),
        "buy_count": st["buy_count"],
        "sell_count": st["sell_count"],
        "avg_lag_bars": v1._round2(mean(st["lags"])) if st["lags"] else 0.0,
        "bi_break_rate": v1._round1(st["broken_cnt"] / st["sig_total"] * 100.0) if st["sig_total"] else 0.0,
        "fwd5_up_rate": f5_rate,
        "fwd5_edge": v1._round1(f5_rate - base_5_rate),
        "fwd5_avg_ret": v1._round2(mean(f5)) if f5 else 0.0,
        "fwd10_up_rate": f10_rate,
        "fwd10_edge": v1._round1(f10_rate - base_10_rate),
        "fwd10_avg_ret": v1._round2(mean(f10)) if f10 else 0.0,
        "trades": len(trades),
        "win_rate": v1._round1(len(winners) / len(trades) * 100.0) if trades else 0.0,
        "avg_trade_ret": v1._round2(mean([t["ret_pct"] for t in trades])) if trades else 0.0,
        "profit_factor": pf,
        "median_cagr": v1._round2(median(st["cagrs"])) if st["cagrs"] else 0.0,
        "median_mdd": v1._round2(median(st["mdds"])) if st["mdds"] else 0.0,
        "median_sharpe": v1._round2(median(st["sharpes"])) if st["sharpes"] else 0.0,
        "regimes": regimes_out,
        "per_symbol": st["per_symbol"],
    }


def _record_result(st: Dict[str, Any], sym: str, bars: List[Dict[str, Any]], regimes: List[Dict[str, str]], res: Dict[str, Any]) -> None:
    sigs = res["signals"]
    n = len(bars)
    buys = [s for s in sigs if s["direction"] == "buy"]
    sells = [s for s in sigs if s["direction"] == "sell"]
    st["buy_count"] += len(buys)
    st["sell_count"] += len(sells)
    st["sig_total"] += len(sigs)
    st["broken_cnt"] += sum(1 for s in sigs if s["bi_broken_later"])
    st["lags"].extend([s["lag_bars"] for s in sigs])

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
            st["trend10"][tk].append(r10)

    bt = v1._simulate_long_only(bars, sigs, commission=0.001)
    st["trades"].extend(bt["trades"])
    st["cagrs"].append(bt["cagr"])
    st["mdds"].append(bt["mdd"])
    st["sharpes"].append(bt["sharpe"])

    if sym in ("AAPL", "NVDA", "GOOG", "MSFT", "TSLA", "600570.SS", "600111.SS", "BTC-USD"):
        tw = sum(1 for t in bt["trades"] if t["profit"] > 0)
        st["per_symbol"][sym] = {
            "buys": len(buys),
            "sells": len(sells),
            "avg_lag": v1._round2(mean([s["lag_bars"] for s in sigs])) if sigs else 0.0,
            "break_rate": v1._round1(sum(1 for s in sigs if s["bi_broken_later"]) / len(sigs) * 100.0) if sigs else 0.0,
            "cagr": bt["cagr"],
            "mdd": bt["mdd"],
            "sharpe": bt["sharpe"],
            "win_rate": v1._round1(tw / len(bt["trades"]) * 100.0) if bt["trades"] else 0.0,
        }


def run_benchmark(base_dir: str, out_path: str, verify_max_ubi: int = V2_VERIFY_MAX_UBI) -> Dict[str, Any]:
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
        "description": "V2 共享的几何底座（含包含处理、最小6K新笔）直接成笔确认信号，作为五流派对决的统一基线。",
        "source": "czsc/py/analyze.py (V1b baseline)",
    }
    acc_v1b = _new_acc(v1b_meta)
    acc_v2 = {p["id"]: _new_acc(p) for p in V2_PRESETS}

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
        _record_result(acc_v1b, sym, bars, regimes, res_v1b)

        for p in V2_PRESETS:
            pid = p["id"]
            res_v2 = analyze_czsc_v2(bars, method_id=pid, verify_max_ubi=verify_max_ubi)
            _record_result(acc_v2[pid], sym, bars, regimes, res_v2)

    base_5_rate = v1._round1(base_5_up / base_5_n * 100.0) if base_5_n else 0.0
    base_10_rate = v1._round1(base_10_up / base_10_n * 100.0) if base_10_n else 0.0
    base_t5 = {k: v1._round1(v[0] / v[1] * 100.0) if v[1] else 0.0 for k, v in base_trend5.items()}
    base_t10 = {k: v1._round1(v[0] / v[1] * 100.0) if v[1] else 0.0 for k, v in base_trend10.items()}

    v1b_out = _finalize_acc(acc_v1b, base_5_rate, base_10_rate, base_t5, base_t10)
    methods_out = [_finalize_acc(acc_v2[p["id"]], base_5_rate, base_10_rate, base_t5, base_t10) for p in V2_PRESETS]

    report = {
        "version": 2,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scan_date": max(latest_dates) if latest_dates else "",
        "total_symbols": total_symbols,
        "verify_max_ubi": verify_max_ubi,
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
    print(f"[CZSC V2 BENCHMARK] symbols={total_symbols} verify_max_ubi={verify_max_ubi} base5={base_5_rate}% base10={base_10_rate}% -> {out_path}")
    for row in [v1b_out] + methods_out:
        rg = row["regimes"]
        print(
            f"  {row['id']:15s} B={row['buy_count']:4d} S={row['sell_count']:4d} "
            f"lag={row['avg_lag_bars']:4.2f}k break={row['bi_break_rate']:4.1f}% "
            f"5d={row['fwd5_up_rate']:4.1f}%({row['fwd5_edge']:+4.1f}%) "
            f"10d={row['fwd10_up_rate']:4.1f}%({row['fwd10_edge']:+4.1f}%) "
            f"tr={row['trades']:4d} win={row['win_rate']:4.1f}% pf={row['profit_factor']:4.2f} "
            f"medCAGR={row['median_cagr']:+6.2f}% medMDD={row['median_mdd']:6.2f}% sh={row['median_sharpe']:+5.2f} | "
            f"bull={rg['bull']['fwd5_edge']:+4.1f} side={rg['sideways']['fwd5_edge']:+4.1f} bear={rg['bear']['fwd5_edge']:+4.1f}"
        )
    return report


def main() -> int:
    out_path = os.path.join(SCRIPT_DIR, "czsc_v2_benchmark.json")
    run_benchmark(SCRIPT_DIR, out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
