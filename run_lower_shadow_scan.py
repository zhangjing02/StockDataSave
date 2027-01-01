#!/usr/bin/env python3
"""Per-stock lower-shadow strategy optimizer, daily scanner, and prediction tracker.

Modes:
  --optimize : Search volatility-anchored parameters per ticker using an
               anti-overfitting IS/OOS 70/30 split with frequency-vs-edge
               tradeoff, write lower_shadow_params.json, then run daily scan.
  (default)  : Load lower_shadow_params.json, scan latest bars for all 75
               tickers, update & settle pending predictions, write
               data/lower_shadow_alerts.json and data/lower_shadow_daily.md.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from statistics import mean, median
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_PARAMS: Dict[str, Any] = {
    "shadowRatioMin": 40,
    "shadowLenMin": 1.5,
    "dropLookback": 5,
    "dropMaxPct": -5.0,
    "verifyDays": 4,
    "targetMaxGain": 2.0,
    "useVolFilter": False,
    "volRatioMin": 1.3,
    "useMa20Filter": False,
    "useLowStop": True,
    "source": "default",
}


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def js_round(v: float, digits: int = 0) -> float:
    """Match JS Math.round(v * 10**digits) / 10**digits (Math.floor(x + 0.5))."""
    if not math.isfinite(v):
        return 0.0
    factor = 10 ** digits
    res = math.floor(v * factor + 0.5) / factor
    return float(res) if digits > 0 else float(int(res))


def round1(v: float) -> float:
    return js_round(v, 1)


def round2(v: float) -> float:
    return js_round(v, 2)


def atomic_write_text(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}"
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    os.replace(tmp_path, path)


def atomic_write_json(path: str, payload: Any) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def load_watchlist(watchlist_path: str) -> Tuple[List[str], Dict[str, str]]:
    with open(watchlist_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    tickers: List[str] = []
    categories: Dict[str, str] = {}
    seen = set()

    if isinstance(data, dict):
        for cat in ("stocks", "cn_stocks", "etfs", "crypto"):
            for raw in data.get(cat, []) or []:
                sym = str(raw).strip()
                if sym and sym not in seen:
                    seen.add(sym)
                    tickers.append(sym)
                    categories[sym] = cat
    else:
        raise ValueError("watch_list.json must be an object with stocks/etfs/crypto arrays.")

    return tickers, categories


def load_bars_csv(csv_path: str) -> List[Dict[str, Any]]:
    if not os.path.isfile(csv_path):
        return []

    rows: List[Dict[str, Any]] = []
    with open(csv_path, "r", encoding="utf-8-sig", errors="ignore", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header:
            return []

        norm = [str(c).strip().lower() for c in header]

        def find_col(candidates: Tuple[str, ...]) -> int:
            for c in candidates:
                if c in norm:
                    return norm.index(c)
            return -1

        dt_idx = find_col(("date", "datetime", "dt", "timestamp", "unnamed: 0", ""))
        if dt_idx < 0:
            dt_idx = 0
        o_idx = find_col(("open",))
        h_idx = find_col(("high",))
        l_idx = find_col(("low",))
        c_idx = find_col(("close",))
        v_idx = find_col(("volume", "vol"))

        if min(o_idx, h_idx, l_idx, c_idx) < 0:
            return []

        for cols in reader:
            if len(cols) <= max(dt_idx, o_idx, h_idx, l_idx, c_idx):
                continue
            time_str = str(cols[dt_idx]).strip()
            if not time_str:
                continue
            date_str = time_str[:10]
            try:
                dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                ts = int(dt.timestamp())
                o = float(cols[o_idx])
                h = float(cols[h_idx])
                lo = float(cols[l_idx])
                c = float(cols[c_idx])
                v = float(cols[v_idx]) if v_idx >= 0 and cols[v_idx] != "" else 0.0
            except (ValueError, TypeError):
                continue

            if not (
                math.isfinite(o)
                and math.isfinite(h)
                and math.isfinite(lo)
                and math.isfinite(c)
                and c > 0
            ):
                continue
            if not math.isfinite(v):
                v = 0.0

            rows.append(
                {
                    "time": ts,
                    "date": date_str,
                    "open": o,
                    "high": h,
                    "low": lo,
                    "close": c,
                    "volume": v,
                }
            )

    rows.sort(key=lambda r: r["time"])
    return rows


def compute_atr_pct(bars: List[Dict[str, Any]], period: int = 20) -> float:
    if not bars or len(bars) < period + 1:
        return 2.5
    tr_pcts: List[float] = []
    start = max(1, len(bars) - period)
    for i in range(start, len(bars)):
        b = bars[i]
        prev_close = bars[i - 1]["close"]
        if not prev_close or prev_close <= 0:
            continue
        tr = max(
            b["high"] - b["low"],
            abs(b["high"] - prev_close),
            abs(b["low"] - prev_close),
        )
        tr_pcts.append((tr / prev_close) * 100.0)
    return round2(mean(tr_pcts)) if tr_pcts else 2.5


def compute_hist_atr_pct(bars: List[Dict[str, Any]], period: int = 20) -> float:
    if not bars or len(bars) < period + 1:
        return compute_atr_pct(bars, period)
    tr_all: List[float] = []
    for i in range(1, len(bars)):
        b = bars[i]
        prev_close = bars[i - 1]["close"]
        if not prev_close or prev_close <= 0:
            continue
        tr = max(
            b["high"] - b["low"],
            abs(b["high"] - prev_close),
            abs(b["low"] - prev_close),
        )
        tr_all.append((tr / prev_close) * 100.0)
    if len(tr_all) < period:
        return round2(mean(tr_all)) if tr_all else 2.5
    rolling_means: List[float] = []
    s = sum(tr_all[:period])
    rolling_means.append(s / period)
    for i in range(period, len(tr_all)):
        s += tr_all[i] - tr_all[i - period]
        rolling_means.append(s / period)
    return round2(median(rolling_means)) if rolling_means else 2.5


def summarize_triggers(triggers: List[Dict[str, Any]], target_max_gain: float) -> Dict[str, Any]:
    verified = [t for t in triggers if t["outcome"] != "pending"]
    n = len(verified)
    if n == 0:
        return {
            "n": 0,
            "upRate": 0.0,
            "maxGainRate": 0.0,
            "hitRate": 0.0,
            "partialRate": 0.0,
            "missRate": 0.0,
            "avgReturn": 0.0,
            "medianReturn": 0.0,
            "stopAdjAvgReturn": 0.0,
            "expectancy": 0.0,
            "ci95": 0.0,
            "lowSample": True,
            "targetMaxGain": target_max_gain,
        }

    up_count = sum(1 for t in verified if t["fwdReturnPct"] > 0)
    gain_count = sum(1 for t in verified if t["maxGainPct"] > target_max_gain)
    hit_count = sum(1 for t in verified if t["outcome"] == "hit")
    partial_count = sum(1 for t in verified if t["outcome"] == "partial")
    miss_count = sum(1 for t in verified if t["outcome"] == "miss")

    rets = [t["fwdReturnPct"] for t in verified]
    stop_rets = [t["stopAdjReturnPct"] for t in verified]
    winners = [r for r in rets if r > 0]
    losers = [r for r in rets if r <= 0]
    win_prob = len(winners) / n
    avg_win = mean(winners) if winners else 0.0
    avg_loss = abs(mean(losers)) if losers else 0.0
    expectancy = win_prob * avg_win - (1.0 - win_prob) * avg_loss
    p_up = up_count / n
    ci95 = 1.96 * math.sqrt((p_up * (1.0 - p_up)) / n) * 100.0

    return {
        "n": n,
        "upRate": round1(p_up * 100.0),
        "maxGainRate": round1((gain_count / n) * 100.0),
        "hitRate": round1((hit_count / n) * 100.0),
        "partialRate": round1((partial_count / n) * 100.0),
        "missRate": round1((miss_count / n) * 100.0),
        "avgReturn": round2(mean(rets)),
        "medianReturn": round2(median(rets)),
        "stopAdjAvgReturn": round2(mean(stop_rets)),
        "expectancy": round2(expectancy),
        "ci95": round1(ci95),
        "lowSample": n < 30,
        "targetMaxGain": target_max_gain,
    }


def precompute_features(bars: List[Dict[str, Any]], lookback: int, verify_days: int) -> Dict[str, Any]:
    """Precompute per-bar features & forward outcomes for fast grid search."""
    n = len(bars)
    start_idx = max(lookback + 1, 20)
    shadow_ratios = [0.0] * n
    shadow_lens = [0.0] * n
    prior_drops = [0.0] * n
    vol_ratios = [1.0] * n
    below_ma20 = [False] * n
    valid = [False] * n

    fwd_ret_r2 = [None] * n  # type: List[Optional[float]]
    max_gain_r2 = [None] * n  # type: List[Optional[float]]
    stop_adj_r2 = [None] * n  # type: List[Optional[float]]
    broke_low_win = [False] * n
    broke_low_next = [False] * n
    base_fwd_raw = [None] * n  # type: List[Optional[float]]
    base_max_gain_raw = [None] * n  # type: List[Optional[float]]

    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    opens = [b["open"] for b in bars]
    vols = [b["volume"] for b in bars]

    for i in range(start_idx, n):
        prev_close = closes[i - 1]
        base_close = closes[i - 1 - lookback]
        if prev_close <= 0 or base_close <= 0:
            continue

        valid[i] = True
        rng = highs[i] - lows[i]
        lower_len = max(0.0, min(opens[i], closes[i]) - lows[i])
        shadow_ratios[i] = (lower_len / rng) * 100.0 if rng > 0 else 0.0
        shadow_lens[i] = (lower_len / prev_close) * 100.0
        prior_drops[i] = ((prev_close / base_close) - 1.0) * 100.0

        avg_vol5 = sum(vols[i - 5 : i]) / 5.0
        vol_ratios[i] = (vols[i] / avg_vol5) if avg_vol5 > 0 else 1.0
        ma20 = sum(closes[i - 19 : i + 1]) / 20.0
        below_ma20[i] = closes[i] < ma20

        if i + verify_days < n:
            raw_fwd = ((closes[i + verify_days] / closes[i]) - 1.0) * 100.0
            max_h = closes[i]
            min_l = math.inf
            for k in range(i + 1, i + verify_days + 1):
                if highs[k] > max_h:
                    max_h = highs[k]
                if lows[k] < min_l:
                    min_l = lows[k]
            raw_gain = ((max_h / closes[i]) - 1.0) * 100.0

            base_fwd_raw[i] = raw_fwd
            base_max_gain_raw[i] = raw_gain

            fwd_r = round2(raw_fwd)
            gain_r = round2(raw_gain)
            bl_next = lows[i + 1] < lows[i]
            bl_win = min_l < lows[i]
            stop_r = round2(((lows[i] / closes[i]) - 1.0) * 100.0) if bl_win else fwd_r

            fwd_ret_r2[i] = fwd_r
            max_gain_r2[i] = gain_r
            stop_adj_r2[i] = stop_r
            broke_low_next[i] = bl_next
            broke_low_win[i] = bl_win

    return {
        "n": n,
        "start_idx": start_idx,
        "lookback": lookback,
        "verify_days": verify_days,
        "valid": valid,
        "shadow_ratios": shadow_ratios,
        "shadow_lens": shadow_lens,
        "prior_drops": prior_drops,
        "vol_ratios": vol_ratios,
        "below_ma20": below_ma20,
        "fwd_ret_r2": fwd_ret_r2,
        "max_gain_r2": max_gain_r2,
        "stop_adj_r2": stop_adj_r2,
        "broke_low_next": broke_low_next,
        "broke_low_win": broke_low_win,
        "base_fwd_raw": base_fwd_raw,
        "base_max_gain_raw": base_max_gain_raw,
    }


def evaluate_lower_shadow(
    bars: List[Dict[str, Any]],
    raw_params: Optional[Dict[str, Any]] = None,
    precomp: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    p = {**DEFAULT_PARAMS, **(raw_params or {})}
    lookback = max(1, int(js_round(float(p["dropLookback"]), 0) or 5))
    h_days = max(1, int(js_round(float(p["verifyDays"]), 0) or 4))
    target_gain = float(p["targetMaxGain"])
    ratio_min = float(p["shadowRatioMin"])
    len_min = float(p["shadowLenMin"])
    drop_max = float(p["dropMaxPct"])
    use_vol = bool(p.get("useVolFilter", False))
    vol_min = float(p.get("volRatioMin", 1.3))
    use_ma20 = bool(p.get("useMa20Filter", False))

    if precomp is None or precomp["lookback"] != lookback or precomp["verify_days"] != h_days:
        precomp = precompute_features(bars, lookback, h_days)

    n = precomp["n"]
    start_idx = precomp["start_idx"]
    if n <= start_idx:
        empty_st = summarize_triggers([], target_gain)
        return {
            "params": p,
            "triggers": [],
            "stats": empty_st,
            "isStats": empty_st,
            "oosStats": empty_st,
            "baseline": {"n": 0, "upRate": 0.0, "maxGainRate": 0.0, "avgReturn": 0.0},
            "isBaseline": {"n": 0, "upRate": 0.0, "maxGainRate": 0.0, "avgReturn": 0.0},
            "oosBaseline": {"n": 0, "upRate": 0.0, "maxGainRate": 0.0, "avgReturn": 0.0},
            "atrPct": compute_atr_pct(bars, 20),
        }

    oos_split_idx = int(math.floor(n * 0.7))
    triggers: List[Dict[str, Any]] = []

    base_cnt = base_up = base_gain = 0
    base_rets: List[float] = []
    is_base_cnt = is_base_up = is_base_gain = 0
    is_base_rets: List[float] = []
    oos_base_cnt = oos_base_up = oos_base_gain = 0
    oos_base_rets: List[float] = []

    valid = precomp["valid"]
    sr_arr = precomp["shadow_ratios"]
    sl_arr = precomp["shadow_lens"]
    pd_arr = precomp["prior_drops"]
    vr_arr = precomp["vol_ratios"]
    bm_arr = precomp["below_ma20"]
    bf_arr = precomp["base_fwd_raw"]
    bg_arr = precomp["base_max_gain_raw"]
    fwd_r_arr = precomp["fwd_ret_r2"]
    gain_r_arr = precomp["max_gain_r2"]
    stop_r_arr = precomp["stop_adj_r2"]
    bln_arr = precomp["broke_low_next"]
    blw_arr = precomp["broke_low_win"]

    for i in range(start_idx, n):
        if not valid[i]:
            continue

        bf = bf_arr[i]
        if bf is not None:
            bg = bg_arr[i]
            base_cnt += 1
            if bf > 0:
                base_up += 1
            if bg is not None and bg > target_gain:
                base_gain += 1
            base_rets.append(bf)

            if i < oos_split_idx:
                is_base_cnt += 1
                if bf > 0:
                    is_base_up += 1
                if bg is not None and bg > target_gain:
                    is_base_gain += 1
                is_base_rets.append(bf)
            else:
                oos_base_cnt += 1
                if bf > 0:
                    oos_base_up += 1
                if bg is not None and bg > target_gain:
                    oos_base_gain += 1
                oos_base_rets.append(bf)

        if sr_arr[i] < ratio_min or sl_arr[i] < len_min or pd_arr[i] > drop_max:
            continue
        if use_vol and vr_arr[i] < vol_min:
            continue
        if use_ma20 and not bm_arr[i]:
            continue

        fwd_r = fwd_r_arr[i]
        if fwd_r is None:
            outcome = "pending"
            gain_r = None
            stop_r = None
            bl_next = False
            bl_win = False
        else:
            gain_r = gain_r_arr[i]
            stop_r = stop_r_arr[i]
            bl_next = bln_arr[i]
            bl_win = blw_arr[i]
            is_up = fwd_r > 0
            is_gain = gain_r is not None and gain_r > target_gain
            if is_up and is_gain:
                outcome = "hit"
            elif is_up or is_gain:
                outcome = "partial"
            else:
                outcome = "miss"

        b = bars[i]
        triggers.append(
            {
                "index": i,
                "time": b["time"],
                "date": b["date"],
                "close": round2(b["close"]),
                "low": round2(b["low"]),
                "shadowRatio": round1(sr_arr[i]),
                "shadowLenPct": round2(sl_arr[i]),
                "priorDropPct": round1(pd_arr[i]),
                "volRatio5": round2(vr_arr[i]),
                "belowMa20": bm_arr[i],
                "fwdReturnPct": fwd_r,
                "maxGainPct": gain_r,
                "stopAdjReturnPct": stop_r,
                "brokeLowNextDay": bl_next,
                "brokeLowInWindow": bl_win,
                "outcome": outcome,
                "isOos": i >= oos_split_idx,
            }
        )

    stats = summarize_triggers(triggers, target_gain)
    is_stats = summarize_triggers([t for t in triggers if not t["isOos"]], target_gain)
    oos_stats = summarize_triggers([t for t in triggers if t["isOos"]], target_gain)

    def pack_base(cnt: int, up: int, gn: int, rets: List[float]) -> Dict[str, Any]:
        return {
            "n": cnt,
            "upRate": round1((up / cnt) * 100.0) if cnt else 0.0,
            "maxGainRate": round1((gn / cnt) * 100.0) if cnt else 0.0,
            "avgReturn": round2(mean(rets)) if cnt else 0.0,
        }

    return {
        "params": p,
        "triggers": triggers,
        "stats": stats,
        "isStats": is_stats,
        "oosStats": oos_stats,
        "baseline": pack_base(base_cnt, base_up, base_gain, base_rets),
        "isBaseline": pack_base(is_base_cnt, is_base_up, is_base_gain, is_base_rets),
        "oosBaseline": pack_base(oos_base_cnt, oos_base_up, oos_base_gain, oos_base_rets),
        "atrPct": compute_atr_pct(bars, 20),
    }


def freq_utility(sig_per_yr: float) -> float:
    """Reward practical opportunity flow (4-16/yr), penalize starvation or spam."""
    if sig_per_yr <= 0:
        return 0.0
    if sig_per_yr < 2.5:
        return 0.40 * (sig_per_yr / 2.5)
    if sig_per_yr < 4.5:
        return 0.65 + (sig_per_yr - 2.5) / 2.0 * 0.35
    if sig_per_yr <= 16.0:
        return 1.0
    return max(0.50, math.sqrt(16.0 / sig_per_yr))


def dedup_preserve(values: List[float]) -> List[float]:
    seen = set()
    out: List[float] = []
    for v in values:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out


def optimize_symbol(symbol: str, category: str, bars: List[Dict[str, Any]]) -> Dict[str, Any]:
    bars_per_year = 365.0 if "-" in symbol else (242.0 if symbol.upper().endswith((".SS", ".SZ")) else 252.0)
    n_bars = len(bars)
    atr_pct = compute_atr_pct(bars, 20)
    hist_atr_pct = compute_hist_atr_pct(bars, 20)
    v = hist_atr_pct if hist_atr_pct > 0 else atr_pct

    lookback = 5
    verify_days = 4
    target_gain = clamp(round1(v * 0.8), 1.5, 6.0)

    baseline_params = {
        **DEFAULT_PARAMS,
        "shadowRatioMin": 35,
        "shadowLenMin": clamp(round1(v * 0.55), 0.7, 5.5),
        "dropLookback": lookback,
        "dropMaxPct": -clamp(round1(v * 1.4), 2.0, 15.0),
        "verifyDays": verify_days,
        "targetMaxGain": target_gain,
        "source": "calibrated",
    }

    if n_bars < 120:
        short_params = {
            **baseline_params,
            "shadowLenMin": clamp(round1(v * 0.50), 0.7, 5.0),
        }
        ev = evaluate_lower_shadow(bars, short_params)
        total_years = max(0.2, (max(n_bars, 21) - 20) / bars_per_year)
        sig_per_yr = round1(ev["stats"]["n"] / total_years) if total_years > 0 else 0.0
        return _pack_symbol_result(
            symbol=symbol,
            category=category,
            bars=bars,
            ev=ev,
            atr_pct=atr_pct,
            hist_atr_pct=hist_atr_pct,
            sig_per_yr=sig_per_yr,
            selection_mode="short-history-atr",
            grid_evaluated=0,
            tier="样本不足",
        )

    precomp = precompute_features(bars, lookback, verify_days)
    split_idx = int(math.floor(n_bars * 0.7))
    is_years = max(0.25, (split_idx - 20) / bars_per_year)
    total_years = max(0.2, (n_bars - 20) / bars_per_year)

    min_is_n = max(8, int(js_round(is_years * 2.5))) if n_bars >= 250 else max(4, int(js_round(is_years * 2.0)))

    ratio_grid = [30, 35, 40, 45]
    len_grid = dedup_preserve([clamp(round1(v * m), 0.6, 5.5) for m in (0.40, 0.55, 0.70)])
    drop_grid = dedup_preserve([-clamp(round1(v * m), 1.5, 18.0) for m in (1.0, 1.4, 1.8, 2.2)])

    # Score map keyed by (ri, li, di)
    scores: Dict[Tuple[int, int, int], Dict[str, Any]] = {}
    for ri, ratio_val in enumerate(ratio_grid):
        for li, len_val in enumerate(len_grid):
            for di, drop_val in enumerate(drop_grid):
                cand_params = {
                    **DEFAULT_PARAMS,
                    "shadowRatioMin": ratio_val,
                    "shadowLenMin": len_val,
                    "dropLookback": lookback,
                    "dropMaxPct": drop_val,
                    "verifyDays": verify_days,
                    "targetMaxGain": target_gain,
                    "source": "calibrated",
                }
                ev = evaluate_lower_shadow(bars, cand_params, precomp=precomp)
                is_st = ev["isStats"]
                is_base = ev["isBaseline"]
                is_n = is_st["n"]
                if is_n < min_is_n:
                    continue

                is_sig_per_yr = is_n / is_years
                f_util = freq_utility(is_sig_per_yr)
                shrink = is_n / (is_n + 12.0)
                edge_up = is_st["upRate"] - is_base["upRate"]
                edge_ret = is_st["avgReturn"] - is_base["avgReturn"]
                raw_score = (
                    0.45 * edge_up * shrink
                    + 2.2 * edge_ret * shrink
                    + 1.5 * is_st["expectancy"] * shrink
                ) * f_util

                scores[(ri, li, di)] = {
                    "params": cand_params,
                    "raw_score": raw_score,
                    "is_n": is_n,
                    "is_sig_per_yr": is_sig_per_yr,
                }

    best_key: Optional[Tuple[int, int, int]] = None
    best_final = -math.inf

    for key, info in scores.items():
        ri, li, di = key
        neighbor_raws: List[float] = []
        for dri in (-1, 0, 1):
            for dli in (-1, 0, 1):
                for ddi in (-1, 0, 1):
                    if dri == 0 and dli == 0 and ddi == 0:
                        continue
                    nk = (ri + dri, li + dli, di + ddi)
                    if nk in scores:
                        neighbor_raws.append(scores[nk]["raw_score"])
        if neighbor_raws:
            final_score = 0.60 * info["raw_score"] + 0.40 * mean(neighbor_raws)
        else:
            final_score = info["raw_score"]

        if final_score > best_final:
            best_final = final_score
            best_key = key

    if best_key is not None and best_final > 0:
        chosen_params = scores[best_key]["params"]
        selection_mode = "grid-is-smoothed"
    else:
        chosen_params = baseline_params
        selection_mode = "atr-fallback"

    ev = evaluate_lower_shadow(bars, chosen_params, precomp=precomp)
    st = ev["stats"]
    base = ev["baseline"]
    oos = ev["oosStats"]
    oos_base = ev["oosBaseline"]
    sig_per_yr = round1(st["n"] / total_years) if total_years > 0 else 0.0

    if n_bars < 120 or st["n"] < 10:
        tier = "样本不足"
    elif (
        st["n"] >= 20
        and oos["n"] >= 5
        and st["upRate"] >= base["upRate"] + 3.0
        and oos["upRate"] >= oos_base["upRate"]
        and st["expectancy"] > 0
    ):
        tier = "强优势"
    elif (
        st["n"] >= 12
        and (st["upRate"] >= base["upRate"] + 1.0 or st["expectancy"] > base["avgReturn"])
        and (oos["n"] < 4 or oos["upRate"] >= oos_base["upRate"] - 3.0)
    ):
        tier = "中等优势"
    else:
        tier = "观察(ATR基准)"

    return _pack_symbol_result(
        symbol=symbol,
        category=category,
        bars=bars,
        ev=ev,
        atr_pct=atr_pct,
        hist_atr_pct=hist_atr_pct,
        sig_per_yr=sig_per_yr,
        selection_mode=selection_mode,
        grid_evaluated=len(scores),
        tier=tier,
    )


def _pack_symbol_result(
    symbol: str,
    category: str,
    bars: List[Dict[str, Any]],
    ev: Dict[str, Any],
    atr_pct: float,
    hist_atr_pct: float,
    sig_per_yr: float,
    selection_mode: str,
    grid_evaluated: int,
    tier: str,
) -> Dict[str, Any]:
    st = ev["stats"]
    base = ev["baseline"]
    return {
        "symbol": symbol,
        "category": category,
        "bars": len(bars),
        "start_date": bars[0]["date"] if bars else None,
        "end_date": bars[-1]["date"] if bars else None,
        "atr_pct": atr_pct,
        "hist_atr_pct": hist_atr_pct,
        "selection_mode": selection_mode,
        "grid_candidates": grid_evaluated,
        "confidence_tier": tier,
        "signals_per_year": sig_per_yr,
        "edge_up_rate": round1(st["upRate"] - base["upRate"]),
        "params": ev["params"],
        "stats": st,
        "is_stats": ev["isStats"],
        "oos_stats": ev["oosStats"],
        "baseline": base,
        "oos_baseline": ev["oosBaseline"],
    }


def optimize_all(base_dir: str, out_params_path: str) -> Dict[str, Any]:
    watchlist_path = os.path.join(base_dir, "watch_list.json")
    data_dir = os.path.join(base_dir, "data")
    tickers, categories = load_watchlist(watchlist_path)

    symbols_out: Dict[str, Any] = {}
    tier_counts = {"强优势": 0, "中等优势": 0, "观察(ATR基准)": 0, "样本不足": 0}
    mode_counts: Dict[str, int] = {}

    for sym in tickers:
        csv_path = os.path.join(data_dir, f"{sym}_1d.csv")
        bars = load_bars_csv(csv_path)
        res = optimize_symbol(sym, categories[sym], bars)
        symbols_out[sym] = res
        tier = res["confidence_tier"]
        tier_counts[tier] = tier_counts.get(tier, 0) + 1
        sm = res["selection_mode"]
        mode_counts[sm] = mode_counts.get(sm, 0) + 1

    valid_normal = [r for r in symbols_out.values() if r["bars"] >= 120]
    med_sig_yr = round1(median([r["signals_per_year"] for r in valid_normal])) if valid_normal else 0.0
    med_up = round1(median([r["stats"]["upRate"] for r in valid_normal])) if valid_normal else 0.0
    med_base_up = round1(median([r["baseline"]["upRate"] for r in valid_normal])) if valid_normal else 0.0
    med_edge_up = round1(median([r["edge_up_rate"] for r in valid_normal])) if valid_normal else 0.0
    med_oos_up = round1(
        median([r["oos_stats"]["upRate"] for r in valid_normal if r["oos_stats"]["n"] > 0])
    ) if any(r["oos_stats"]["n"] > 0 for r in valid_normal) else 0.0
    med_exp = round2(median([r["stats"]["expectancy"] for r in valid_normal])) if valid_normal else 0.0

    catalog = {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "methodology": {
            "split": "70% In-Sample / 30% Out-of-Sample",
            "anchor": "historical median 20-day ATR%",
            "tradeoff": "Empirical-Bayes edge x frequency utility (target 4-16 signals/yr) + 3D neighbor smoothing",
            "verify_days": 4,
            "drop_lookback": 5,
        },
        "summary": {
            "total_symbols": len(symbols_out),
            "tier_counts": tier_counts,
            "selection_modes": mode_counts,
            "median_signals_per_year": med_sig_yr,
            "median_up_rate": med_up,
            "median_baseline_up_rate": med_base_up,
            "median_edge_up_rate": med_edge_up,
            "median_oos_up_rate": med_oos_up,
            "median_expectancy": med_exp,
        },
        "symbols": symbols_out,
    }

    atomic_write_json(out_params_path, catalog)
    print(f"[OPTIMIZE] Saved {len(symbols_out)} symbols to {out_params_path}")
    print(
        f"[OPTIMIZE] Tiers={tier_counts} | med_sig/yr={med_sig_yr} | "
        f"med_up={med_up}% vs base={med_base_up}% (edge={med_edge_up:+.1f}%) | "
        f"med_oos_up={med_oos_up}% | med_exp={med_exp:+.2f}%"
    )
    return catalog


def _send_webhook(url: str, payload: Dict[str, Any]) -> None:
    if not url:
        return
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(f"[NOTIFY] Webhook POST status={resp.status}")
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        print(f"[NOTIFY] Webhook failed (non-fatal): {exc}")


def _settle_or_update_record(
    rec: Dict[str, Any],
    bars: List[Dict[str, Any]],
    now_iso: str,
) -> bool:
    """Update live progress for a pending record and settle once verify_days elapsed.

    Returns True if the record transitioned from pending to settled on this call.
    """
    if rec.get("status") != "pending" or not bars:
        return False

    sig_date = rec["signal_date"]
    sig_idx = -1
    for i, b in enumerate(bars):
        if b["date"] == sig_date:
            sig_idx = i
            break
    if sig_idx < 0:
        for i, b in enumerate(bars):
            if b["date"] >= sig_date:
                sig_idx = i
                break
    if sig_idx < 0:
        return False

    sig_bar = bars[sig_idx]
    sig_close = float(rec.get("signal_close") or sig_bar["close"])
    sig_low = float(rec.get("signal_low") or sig_bar["low"])
    verify_days = max(1, int(rec.get("verify_days", 4)))
    target_gain = float(rec.get("target_max_gain", 2.0))

    last_idx = len(bars) - 1
    days_elapsed = max(0, last_idx - sig_idx)
    rec["days_elapsed"] = days_elapsed
    rec["latest_date"] = bars[last_idx]["date"]
    rec["latest_close"] = round2(bars[last_idx]["close"])
    rec["current_return_pct"] = round2(((bars[last_idx]["close"] / sig_close) - 1.0) * 100.0) if sig_close > 0 else 0.0

    if days_elapsed > 0:
        win_end = min(last_idx, sig_idx + verify_days)
        max_h = sig_close
        min_l = math.inf
        for k in range(sig_idx + 1, win_end + 1):
            if bars[k]["high"] > max_h:
                max_h = bars[k]["high"]
            if bars[k]["low"] < min_l:
                min_l = bars[k]["low"]
        rec["max_gain_so_far_pct"] = round2(((max_h / sig_close) - 1.0) * 100.0) if sig_close > 0 else 0.0
        rec["broke_low_so_far"] = min_l < sig_low
    else:
        rec["max_gain_so_far_pct"] = 0.0
        rec["broke_low_so_far"] = False

    if sig_idx + verify_days <= last_idx:
        end_bar = bars[sig_idx + verify_days]
        fwd_r = round2(((end_bar["close"] / sig_close) - 1.0) * 100.0) if sig_close > 0 else 0.0
        max_h = sig_close
        min_l = math.inf
        for k in range(sig_idx + 1, sig_idx + verify_days + 1):
            if bars[k]["high"] > max_h:
                max_h = bars[k]["high"]
            if bars[k]["low"] < min_l:
                min_l = bars[k]["low"]
        gain_r = round2(((max_h / sig_close) - 1.0) * 100.0) if sig_close > 0 else 0.0
        broke_low = min_l < sig_low
        stop_r = round2(((sig_low / sig_close) - 1.0) * 100.0) if broke_low and sig_close > 0 else fwd_r

        is_up = fwd_r > 0
        is_gain = gain_r > target_gain
        if is_up and is_gain:
            status = "hit"
        elif is_up or is_gain:
            status = "partial"
        else:
            status = "miss"

        rec["status"] = status
        rec["days_elapsed"] = verify_days
        rec["settled_date"] = end_bar["date"]
        rec["settled_close"] = round2(end_bar["close"])
        rec["fwd_return_pct"] = fwd_r
        rec["max_gain_pct"] = gain_r
        rec["broke_low_in_window"] = broke_low
        rec["stop_adj_return_pct"] = stop_r
        rec["updated_at"] = now_iso
        return True

    rec["updated_at"] = now_iso
    return False


def build_daily_markdown(alerts: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append(f"# 长下影承接策略 · 每日入场雷达与预测复盘 ({alerts['scan_date']})")
    lines.append("")
    ls = alerts["live_stats"]
    lines.append(
        f"- 扫描标的：{alerts['total_scanned']} 只 | "
        f"最新日触发：**{len(alerts['triggered_today'])}** 只 | "
        f"验证中预测：**{len(alerts['active_pending'])}** 条"
    )
    lines.append(
        f"- 自动复盘累计：{ls['settled_total']} 条 "
        f"(命中 {ls['hit']} / 部分 {ls['partial']} / 未命中 {ls['miss']}，"
        f"上涨率 {ls['up_rate']}% ，平均收益 {ls['avg_return']:+.2f}%)"
    )
    lines.append("")

    lines.append("## 今日入场提醒")
    if not alerts["triggered_today"]:
        lines.append("最新交易日无新增触发标的。")
    else:
        lines.append("| 标的 | 信号日 | 收盘价 | 止损参考(低点) | 下影占比 | 前期跌幅 | 历史4日上涨率 | 样本外胜率 | 置信度 |")
        lines.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
        for r in alerts["triggered_today"]:
            lines.append(
                f"| {r['symbol']} | {r['signal_date']} | {r['signal_close']:.2f} | "
                f"{r['signal_low']:.2f} | {r['shadow_ratio']:.1f}% | {r['prior_drop_pct']:+.1f}% | "
                f"{r['hist_up_rate']:.1f}% (基准{r['baseline_up_rate']:.1f}%) | "
                f"{r['oos_up_rate']:.1f}% | {r['confidence_tier']} |"
            )
    lines.append("")

    lines.append("## 验证中预测")
    if not alerts["active_pending"]:
        lines.append("当前无待验证记录。")
    else:
        lines.append("| 标的 | 信号日 | 进度 | 当前收益 | 最高浮盈 | 破低点 | 历史胜率 |")
        lines.append("| --- | --- | --- | ---: | ---: | --- | ---: |")
        for r in alerts["active_pending"][:30]:
            lines.append(
                f"| {r['symbol']} | {r['signal_date']} | {r.get('days_elapsed', 0)}/{r['verify_days']}日 | "
                f"{r.get('current_return_pct', 0.0):+.2f}% | {r.get('max_gain_so_far_pct', 0.0):+.2f}% | "
                f"{'是' if r.get('broke_low_so_far') else '否'} | {r['hist_up_rate']:.1f}% |"
            )
    lines.append("")

    lines.append("## 近期已复盘")
    if not alerts["recently_settled"]:
        lines.append("暂无已复盘记录。")
    else:
        lines.append("| 标的 | 信号日 | 结算日 | 4日收益 | 最大涨幅 | 破低 | 结果 |")
        lines.append("| --- | --- | --- | ---: | ---: | --- | --- |")
        label_map = {"hit": "✓ 命中", "partial": "◐ 部分", "miss": "✗ 未中"}
        for r in alerts["recently_settled"][:20]:
            lines.append(
                f"| {r['symbol']} | {r['signal_date']} | {r.get('settled_date', '--')} | "
                f"{r.get('fwd_return_pct', 0.0):+.2f}% | {r.get('max_gain_pct', 0.0):+.2f}% | "
                f"{'是' if r.get('broke_low_in_window') else '否'} | {label_map.get(r['status'], r['status'])} |"
            )
    lines.append("")
    return "\n".join(lines)


def run_daily_scan(
    base_dir: str,
    params_path: str,
    alerts_path: str,
    daily_md_path: str,
    seed_lookback_bars: int = 14,
    daily_lookback_bars: int = 5,
    webhook_url: str = "",
) -> Dict[str, Any]:
    watchlist_path = os.path.join(base_dir, "watch_list.json")
    data_dir = os.path.join(base_dir, "data")
    tickers, categories = load_watchlist(watchlist_path)

    catalog_symbols: Dict[str, Any] = {}
    if os.path.isfile(params_path):
        with open(params_path, "r", encoding="utf-8") as f:
            catalog = json.load(f)
            catalog_symbols = catalog.get("symbols", {}) or {}

    is_first_run = not os.path.isfile(alerts_path)
    existing_records: Dict[str, Dict[str, Any]] = {}
    if not is_first_run:
        try:
            with open(alerts_path, "r", encoding="utf-8") as f:
                old_payload = json.load(f)
            for rec in old_payload.get("records", []) or []:
                rid = rec.get("id")
                if rid:
                    existing_records[rid] = rec
        except Exception as exc:
            print(f"[SCAN] Warning reading existing alerts file ({exc}); starting fresh.")
            is_first_run = True

    lookback_bars = seed_lookback_bars if is_first_run else daily_lookback_bars
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    latest_dates_by_sym: Dict[str, str] = {}
    bars_cache: Dict[str, List[Dict[str, Any]]] = {}
    new_ids: List[str] = []
    newly_settled_ids: List[str] = []

    for sym in tickers:
        csv_path = os.path.join(data_dir, f"{sym}_1d.csv")
        bars = load_bars_csv(csv_path)
        if not bars:
            continue
        bars_cache[sym] = bars
        latest_dates_by_sym[sym] = bars[-1]["date"]

        entry = catalog_symbols.get(sym)
        if entry and isinstance(entry.get("params"), dict):
            params = {**DEFAULT_PARAMS, **entry["params"]}
            hist_up = float(entry.get("stats", {}).get("upRate", 0.0))
            base_up = float(entry.get("baseline", {}).get("upRate", 0.0))
            oos_up = float(entry.get("oos_stats", {}).get("upRate", 0.0))
            tier = str(entry.get("confidence_tier", "观察(ATR基准)"))
        else:
            params = dict(DEFAULT_PARAMS)
            hist_up = base_up = oos_up = 0.0
            tier = "观察(ATR基准)"

        ev = evaluate_lower_shadow(bars, params)
        recent_cutoff = max(0, len(bars) - lookback_bars)

        for trig in ev["triggers"]:
            if trig["index"] < recent_cutoff:
                continue
            rid = f"{sym}:{trig['date']}"
            if rid in existing_records:
                continue

            rec = {
                "id": rid,
                "symbol": sym,
                "category": categories.get(sym, "stocks"),
                "signal_date": trig["date"],
                "signal_close": trig["close"],
                "signal_low": trig["low"],
                "shadow_ratio": trig["shadowRatio"],
                "shadow_len_pct": trig["shadowLenPct"],
                "prior_drop_pct": trig["priorDropPct"],
                "vol_ratio5": trig["volRatio5"],
                "below_ma20": trig["belowMa20"],
                "verify_days": int(params["verifyDays"]),
                "target_max_gain": float(params["targetMaxGain"]),
                "hist_up_rate": hist_up,
                "baseline_up_rate": base_up,
                "oos_up_rate": oos_up,
                "confidence_tier": tier,
                "params_used": {
                    "shadowRatioMin": params["shadowRatioMin"],
                    "shadowLenMin": params["shadowLenMin"],
                    "dropLookback": params["dropLookback"],
                    "dropMaxPct": params["dropMaxPct"],
                    "verifyDays": params["verifyDays"],
                    "targetMaxGain": params["targetMaxGain"],
                },
                "status": "pending",
                "days_elapsed": 0,
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            existing_records[rid] = rec
            new_ids.append(rid)

    # Update & settle all pending records
    for rid, rec in existing_records.items():
        if rec.get("status") != "pending":
            continue
        bars = bars_cache.get(rec["symbol"])
        if not bars:
            continue
        settled = _settle_or_update_record(rec, bars, now_iso)
        if settled:
            newly_settled_ids.append(rid)

    all_records = sorted(
        existing_records.values(),
        key=lambda r: (r["signal_date"], r["symbol"]),
        reverse=True,
    )
    # Keep latest 500 records to bound JSON growth
    all_records = all_records[:500]

    triggered_today = [
        r for r in all_records
        if latest_dates_by_sym.get(r["symbol"]) == r["signal_date"]
    ]
    active_pending = [r for r in all_records if r.get("status") == "pending"]
    settled_all = [r for r in all_records if r.get("status") in ("hit", "partial", "miss")]
    recently_settled = sorted(
        settled_all,
        key=lambda r: (r.get("settled_date") or r["signal_date"], r["symbol"]),
        reverse=True,
    )[:30]

    hit_cnt = sum(1 for r in settled_all if r["status"] == "hit")
    partial_cnt = sum(1 for r in settled_all if r["status"] == "partial")
    miss_cnt = sum(1 for r in settled_all if r["status"] == "miss")
    up_cnt = sum(1 for r in settled_all if (r.get("fwd_return_pct") or 0.0) > 0)
    avg_ret = round2(mean([float(r.get("fwd_return_pct") or 0.0) for r in settled_all])) if settled_all else 0.0
    up_rate = round1((up_cnt / len(settled_all)) * 100.0) if settled_all else 0.0

    scan_date = max(latest_dates_by_sym.values()) if latest_dates_by_sym else now_iso[:10]

    payload = {
        "generated_at": now_iso,
        "scan_date": scan_date,
        "total_scanned": len(bars_cache),
        "new_registered_count": len(new_ids),
        "newly_settled_count": len(newly_settled_ids),
        "triggered_today": triggered_today,
        "active_pending": active_pending,
        "recently_settled": recently_settled,
        "live_stats": {
            "settled_total": len(settled_all),
            "hit": hit_cnt,
            "partial": partial_cnt,
            "miss": miss_cnt,
            "up_rate": up_rate,
            "avg_return": avg_ret,
        },
        "records": all_records,
    }

    atomic_write_json(alerts_path, payload)
    md = build_daily_markdown(payload)
    atomic_write_text(daily_md_path, md)

    print(
        f"[SCAN] date={scan_date} scanned={len(bars_cache)} "
        f"new={len(new_ids)} newly_settled={len(newly_settled_ids)} "
        f"triggered_today={len(triggered_today)} active_pending={len(active_pending)} "
        f"total_records={len(all_records)}"
    )

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as sf:
                sf.write("\n" + md + "\n")
        except OSError as exc:
            print(f"[SCAN] Warning writing GITHUB_STEP_SUMMARY: {exc}")

    if webhook_url and (triggered_today or newly_settled_ids):
        _send_webhook(
            webhook_url,
            {
                "event": "lower_shadow_daily_scan",
                "scan_date": scan_date,
                "triggered_today": [
                    {
                        "symbol": r["symbol"],
                        "signal_date": r["signal_date"],
                        "close": r["signal_close"],
                        "low_stop": r["signal_low"],
                        "hist_up_rate": r["hist_up_rate"],
                        "tier": r["confidence_tier"],
                    }
                    for r in triggered_today
                ],
                "newly_settled": [
                    {
                        "symbol": existing_records[rid]["symbol"],
                        "signal_date": existing_records[rid]["signal_date"],
                        "status": existing_records[rid]["status"],
                        "fwd_return_pct": existing_records[rid].get("fwd_return_pct"),
                    }
                    for rid in newly_settled_ids
                    if rid in existing_records
                ],
                "markdown": md,
            },
        )

    return payload


STRATEGY_DEFS: List[Dict[str, str]] = [
    {
        "id": "ls_calibrated",
        "name": "长下影·个股校准",
        "short_name": "长下影校准",
        "description": "按个股 ATR 波动率寻优的长下影线超跌承接策略。",
    },
    {
        "id": "ls_volume",
        "name": "长下影+放量承接",
        "short_name": "长下影+放量",
        "description": "长下影校准信号基础上叠加 5 日量比 ≥ 1.3。",
    },
    {
        "id": "ls_below_ma20",
        "name": "长下影+MA20下方",
        "short_name": "长下影+均线下",
        "description": "长下影校准信号基础上要求收盘价低于 MA20。",
    },
    {
        "id": "boll_oversold",
        "name": "布林下轨超跌反弹",
        "short_name": "BOLL超跌",
        "description": "收盘触及 BOLL(20,2) 下轨下方且收阳、前5日跌幅 ≤ -3%。",
    },
    {
        "id": "rsi_reversal",
        "name": "RSI(14)超卖拐头",
        "short_name": "RSI拐头",
        "description": "前一日 Wilder RSI(14) < 30 且当日 RSI 向上拐头。",
    },
    {
        "id": "macd_golden",
        "name": "MACD金叉启动",
        "short_name": "MACD金叉",
        "description": "DIF(12,26) 上穿 DEA(9) 形成金叉。",
    },
    {
        "id": "czsc_bottom_fx",
        "name": "缠论底分型确认",
        "short_name": "底分型确认",
        "description": "三K线底分型确认收阳且前5日跌幅 ≤ -2%（无未来函数）。",
    },
]

TREND_LABELS = {"bull": "上升趋势", "sideways": "震荡行情", "bear": "下跌趋势"}
VOL_LABELS = {"high_vol": "高波动", "normal_vol": "常态波动", "low_vol": "低波动"}
POS_LABELS = {"low_pos": "低位区", "mid_pos": "中位区", "high_pos": "高位区"}


def classify_regimes(bars: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Strictly causal market regime labels using only bars <= i."""
    n = len(bars)
    if n == 0:
        return []

    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]

    tr_pct = [0.0] * n
    atr20 = [0.0] * n
    tr_sum = 0.0
    for i in range(1, n):
        prev_c = closes[i - 1]
        if prev_c > 0:
            tr = max(highs[i] - lows[i], abs(highs[i] - prev_c), abs(lows[i] - prev_c))
            tr_pct[i] = (tr / prev_c) * 100.0
        tr_sum += tr_pct[i]
        if i > 20:
            tr_sum -= tr_pct[i - 20]
        cnt = min(i, 20)
        atr20[i] = tr_sum / cnt if cnt > 0 else 0.0

    regimes: List[Dict[str, str]] = []
    c_sum20 = 0.0
    c_sum60 = 0.0
    for i in range(n):
        c = closes[i]
        c_sum20 += c
        if i >= 20:
            c_sum20 -= closes[i - 20]
        ma20 = c_sum20 / min(i + 1, 20)

        c_sum60 += c
        if i >= 60:
            c_sum60 -= closes[i - 60]
        ma60 = c_sum60 / min(i + 1, 60)

        if i >= 59:
            if c >= ma60 and ma20 > ma60:
                trend = "bull"
            elif c < ma60 and ma20 < ma60:
                trend = "bear"
            else:
                trend = "sideways"
        else:
            if c > ma20 * 1.02:
                trend = "bull"
            elif c < ma20 * 0.98:
                trend = "bear"
            else:
                trend = "sideways"

        if i >= 20:
            hist_start = max(20, i - 250)
            hist_slice = atr20[hist_start : i + 1]
            ref_atr = median(hist_slice) if hist_slice else atr20[i]
            if ref_atr > 0 and atr20[i] > ref_atr * 1.20:
                vol = "high_vol"
            elif ref_atr > 0 and atr20[i] < ref_atr * 0.80:
                vol = "low_vol"
            else:
                vol = "normal_vol"
        else:
            vol = "normal_vol"

        pos_start = max(0, i - 119)
        win_c = closes[pos_start : i + 1]
        rank_cnt = sum(1 for x in win_c if x <= c)
        pct_rank = (rank_cnt / len(win_c)) * 100.0 if win_c else 50.0
        if pct_rank <= 33.3:
            pos = "low_pos"
        elif pct_rank >= 66.7:
            pos = "high_pos"
        else:
            pos = "mid_pos"

        regimes.append({"trend": trend, "vol": vol, "pos": pos})

    return regimes


def _compute_wilder_rsi(closes: List[float], period: int = 14) -> List[Optional[float]]:
    n = len(closes)
    out: List[Optional[float]] = [None] * n
    if n <= period:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        if diff >= 0:
            gains += diff
        else:
            losses -= diff
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = 100.0 if avg_loss == 0 else (100.0 - 100.0 / (1.0 + avg_gain / avg_loss))
    for i in range(period + 1, n):
        diff = closes[i] - closes[i - 1]
        gain = diff if diff >= 0 else 0.0
        loss = -diff if diff < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[i] = 100.0 if avg_loss == 0 else (100.0 - 100.0 / (1.0 + avg_gain / avg_loss))
    return out


def _compute_macd(closes: List[float]) -> Tuple[List[Optional[float]], List[Optional[float]]]:
    n = len(closes)
    dif: List[Optional[float]] = [None] * n
    dea: List[Optional[float]] = [None] * n
    if n < 34:
        return dif, dea

    k12 = 2.0 / 13.0
    k26 = 2.0 / 27.0
    k9 = 2.0 / 10.0
    ema12 = closes[0]
    ema26 = closes[0]
    dea_val = 0.0
    for i in range(n):
        if i > 0:
            ema12 = (closes[i] - ema12) * k12 + ema12
            ema26 = (closes[i] - ema26) * k26 + ema26
        if i >= 25:
            d = ema12 - ema26
            dif[i] = d
            if i == 25:
                dea_val = d
            else:
                dea_val = (d - dea_val) * k9 + dea_val
            if i >= 33:
                dea[i] = dea_val
    return dif, dea


def build_attribution(
    outcome: str,
    trend: str,
    fwd_ret: Optional[float],
    max_gain: Optional[float],
    broke_low: bool,
    stop_adj: Optional[float],
    days_left: int = 0,
) -> str:
    trend_label = TREND_LABELS.get(trend, trend)
    if outcome == "pending":
        return f"验证进行中，距到期还剩 {days_left} 个交易日"
    fr = fwd_ret or 0.0
    mg = max_gain or 0.0
    sr = stop_adj or 0.0
    if outcome == "hit":
        if broke_low:
            return f"盘中曾破低点但随后收复，4日收涨 {fr:+.2f}%（最高 {mg:+.2f}%）"
        return f"守住信号日低点，4日收涨 {fr:+.2f}% 且盘中冲高 {mg:+.2f}%"
    if outcome == "partial":
        if fr <= 0:
            return f"盘中冲高 {mg:+.2f}% 达标但收盘回落至 {fr:+.2f}%"
        return f"4日温和收涨 {fr:+.2f}% 但未达盘中目标涨幅（最高 {mg:+.2f}%）"
    if broke_low:
        return f"窗口内跌破信号日低点，{trend_label}承接失败（收 {fr:+.2f}%，止损参考 {sr:+.2f}%）"
    return f"未破低但反弹乏力，4日收 {fr:+.2f}%（最高 {mg:+.2f}%）"


def evaluate_all_strategies_for_symbol(
    symbol: str,
    bars: List[Dict[str, Any]],
    ls_params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Evaluate all 7 causal strategies + unconditional baselines on a symbol."""
    p = {**DEFAULT_PARAMS, **(ls_params or {})}
    h_days = max(1, int(js_round(float(p["verifyDays"]), 0) or 4))
    lookback = max(1, int(js_round(float(p["dropLookback"]), 0) or 5))
    target_gain = float(p["targetMaxGain"])
    ratio_min = float(p["shadowRatioMin"])
    len_min = float(p["shadowLenMin"])
    drop_max = float(p["dropMaxPct"])

    n = len(bars)
    start_idx = max(lookback + 1, 20)
    empty_base = {"n": 0, "up": 0, "gain": 0, "sumRet": 0.0}
    if n <= start_idx:
        return {"bars": n, "baseline": empty_base, "baselineByRegime": {}, "predictions": [], "byStrategy": {}}

    closes = [b["close"] for b in bars]
    opens = [b["open"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    vols = [b["volume"] for b in bars]

    regimes = classify_regimes(bars)
    rsi14 = _compute_wilder_rsi(closes, 14)
    dif, dea = _compute_macd(closes)

    base_all = {"n": 0, "up": 0, "gain": 0, "sumRet": 0.0}
    base_reg: Dict[str, Dict[str, Dict[str, Any]]] = {
        "trend": {k: dict(empty_base) for k in ("bull", "sideways", "bear")},
        "vol": {k: dict(empty_base) for k in ("high_vol", "normal_vol", "low_vol")},
        "pos": {k: dict(empty_base) for k in ("low_pos", "mid_pos", "high_pos")},
    }

    strat_map: Dict[str, List[Dict[str, Any]]] = {sd["id"]: [] for sd in STRATEGY_DEFS}
    strat_name_map = {sd["id"]: sd["name"] for sd in STRATEGY_DEFS}
    all_preds: List[Dict[str, Any]] = []

    for i in range(start_idx, n):
        b = bars[i]
        reg = regimes[i]
        prev_c = closes[i - 1]
        base_c_lb = closes[i - 1 - lookback]
        base_c_5 = closes[i - 6]
        if prev_c <= 0 or base_c_lb <= 0 or base_c_5 <= 0:
            continue

        # Forward window (shared across all strategies)
        has_fwd = i + h_days < n
        fwd_r: Optional[float] = None
        gain_r: Optional[float] = None
        stop_r: Optional[float] = None
        broke_low = False
        outcome = "pending"
        days_left = max(0, (i + h_days) - (n - 1))

        if has_fwd:
            raw_fwd = ((closes[i + h_days] / closes[i]) - 1.0) * 100.0
            max_h = closes[i]
            min_l = math.inf
            for k in range(i + 1, i + h_days + 1):
                if highs[k] > max_h:
                    max_h = highs[k]
                if lows[k] < min_l:
                    min_l = lows[k]
            raw_gain = ((max_h / closes[i]) - 1.0) * 100.0

            base_all["n"] += 1
            if raw_fwd > 0:
                base_all["up"] += 1
            if raw_gain > target_gain:
                base_all["gain"] += 1
            base_all["sumRet"] += raw_fwd

            for dim in ("trend", "vol", "pos"):
                slot = base_reg[dim][reg[dim]]
                slot["n"] += 1
                if raw_fwd > 0:
                    slot["up"] += 1
                if raw_gain > target_gain:
                    slot["gain"] += 1
                slot["sumRet"] += raw_fwd

            fwd_r = round2(raw_fwd)
            gain_r = round2(raw_gain)
            broke_low = min_l < lows[i]
            stop_r = round2(((lows[i] / closes[i]) - 1.0) * 100.0) if broke_low else fwd_r
            is_up = fwd_r > 0
            is_gain = gain_r > target_gain
            if is_up and is_gain:
                outcome = "hit"
            elif is_up or is_gain:
                outcome = "partial"
            else:
                outcome = "miss"

        # Common features
        rng = highs[i] - lows[i]
        lower_len = max(0.0, min(opens[i], closes[i]) - lows[i])
        sr = (lower_len / rng) * 100.0 if rng > 0 else 0.0
        sl_pct = (lower_len / prev_c) * 100.0
        prior_drop_lb = ((prev_c / base_c_lb) - 1.0) * 100.0
        prior_drop_5 = ((prev_c / base_c_5) - 1.0) * 100.0
        avg_vol5 = sum(vols[i - 5 : i]) / 5.0
        vol_ratio5 = (vols[i] / avg_vol5) if avg_vol5 > 0 else 1.0

        win20 = closes[i - 19 : i + 1]
        ma20 = sum(win20) / 20.0
        var20 = sum((x - ma20) ** 2 for x in win20) / 20.0
        std20 = math.sqrt(var20)
        boll_lower = ma20 - 2.0 * std20

        ls_hit = sr >= ratio_min and sl_pct >= len_min and prior_drop_lb <= drop_max
        fired: List[str] = []
        if ls_hit:
            fired.append("ls_calibrated")
            if vol_ratio5 >= 1.3:
                fired.append("ls_volume")
            if closes[i] < ma20:
                fired.append("ls_below_ma20")

        if closes[i] <= boll_lower and closes[i] > opens[i] and prior_drop_5 <= -3.0:
            fired.append("boll_oversold")

        r_prev = rsi14[i - 1]
        r_cur = rsi14[i]
        if r_prev is not None and r_cur is not None and r_prev < 30.0 and r_cur > r_prev:
            fired.append("rsi_reversal")

        if i >= 34 and dif[i - 1] is not None and dea[i - 1] is not None and dif[i] is not None and dea[i] is not None:
            if dif[i - 1] <= dea[i - 1] and dif[i] > dea[i]:
                fired.append("macd_golden")

        if (
            lows[i - 1] < lows[i - 2]
            and lows[i - 1] < lows[i]
            and highs[i - 1] < highs[i - 2]
            and highs[i - 1] < highs[i]
            and closes[i] > opens[i]
            and prior_drop_5 <= -2.0
        ):
            fired.append("czsc_bottom_fx")

        if not fired:
            continue

        attr = build_attribution(outcome, reg["trend"], fwd_r, gain_r, broke_low, stop_r, days_left)
        for sid in fired:
            rec = {
                "id": f"{symbol}:{sid}:{b['date']}",
                "symbol": symbol,
                "strategy_id": sid,
                "strategy_name": strat_name_map[sid],
                "signal_date": b["date"],
                "signal_close": round2(b["close"]),
                "signal_low": round2(b["low"]),
                "target_max_gain": target_gain,
                "trend": reg["trend"],
                "vol": reg["vol"],
                "pos": reg["pos"],
                "fwd_return_pct": fwd_r,
                "max_gain_pct": gain_r,
                "stop_adj_return_pct": stop_r,
                "broke_low": broke_low,
                "outcome": outcome,
                "days_left": days_left,
                "attribution": attr,
            }
            strat_map[sid].append(rec)
            all_preds.append(rec)

    return {
        "bars": n,
        "baseline": base_all,
        "baselineByRegime": base_reg,
        "byStrategy": strat_map,
        "predictions": all_preds,
    }


def _pack_baseline_obj(b: Dict[str, Any]) -> Dict[str, Any]:
    cnt = int(b["n"])
    return {
        "n": cnt,
        "upRate": round1((b["up"] / cnt) * 100.0) if cnt else 0.0,
        "maxGainRate": round1((b["gain"] / cnt) * 100.0) if cnt else 0.0,
        "avgReturn": round2(b["sumRet"] / cnt) if cnt else 0.0,
    }


def _summarize_eval_records(
    recs: List[Dict[str, Any]],
    base_up_rate: float,
    total_ticker_years: float = 0.0,
) -> Dict[str, Any]:
    verified = [r for r in recs if r["outcome"] != "pending"]
    pending = len(recs) - len(verified)
    n = len(verified)
    if n == 0:
        return {
            "n": 0,
            "pending": pending,
            "hit": 0,
            "partial": 0,
            "miss": 0,
            "upRate": 0.0,
            "hitRate": 0.0,
            "partialRate": 0.0,
            "missRate": 0.0,
            "maxGainRate": 0.0,
            "avgReturn": 0.0,
            "medianReturn": 0.0,
            "stopAdjAvgReturn": 0.0,
            "expectancy": 0.0,
            "ci95": 0.0,
            "edgeUpRate": 0.0,
            "signalsPerTickerPerYear": 0.0,
        }

    hit_cnt = sum(1 for r in verified if r["outcome"] == "hit")
    part_cnt = sum(1 for r in verified if r["outcome"] == "partial")
    miss_cnt = sum(1 for r in verified if r["outcome"] == "miss")
    up_cnt = sum(1 for r in verified if (r["fwd_return_pct"] or 0.0) > 0)
    gain_cnt = sum(1 for r in verified if (r["max_gain_pct"] or 0.0) > float(r.get("target_max_gain", 2.0)))

    rets = [float(r["fwd_return_pct"] or 0.0) for r in verified]
    stop_rets = [float(r["stop_adj_return_pct"] or 0.0) for r in verified]
    winners = [x for x in rets if x > 0]
    losers = [x for x in rets if x <= 0]
    win_prob = len(winners) / n
    avg_win = mean(winners) if winners else 0.0
    avg_loss = abs(mean(losers)) if losers else 0.0
    expectancy = win_prob * avg_win - (1.0 - win_prob) * avg_loss
    p_up = up_cnt / n
    ci95 = 1.96 * math.sqrt((p_up * (1.0 - p_up)) / n) * 100.0
    up_rate = round1(p_up * 100.0)

    return {
        "n": n,
        "pending": pending,
        "hit": hit_cnt,
        "partial": part_cnt,
        "miss": miss_cnt,
        "upRate": up_rate,
        "hitRate": round1((hit_cnt / n) * 100.0),
        "partialRate": round1((part_cnt / n) * 100.0),
        "missRate": round1((miss_cnt / n) * 100.0),
        "maxGainRate": round1((gain_cnt / n) * 100.0),
        "avgReturn": round2(mean(rets)),
        "medianReturn": round2(median(rets)),
        "stopAdjAvgReturn": round2(mean(stop_rets)),
        "expectancy": round2(expectancy),
        "ci95": round1(ci95),
        "edgeUpRate": round1(up_rate - base_up_rate),
        "signalsPerTickerPerYear": round1(n / total_ticker_years) if total_ticker_years > 0 else 0.0,
    }


def build_strategy_eval_report(
    base_dir: str,
    params_path: str,
    out_paths: List[str],
    max_recent_predictions: int = 600,
) -> Dict[str, Any]:
    watchlist_path = os.path.join(base_dir, "watch_list.json")
    data_dir = os.path.join(base_dir, "data")
    tickers, _ = load_watchlist(watchlist_path)

    catalog_symbols: Dict[str, Any] = {}
    if os.path.isfile(params_path):
        with open(params_path, "r", encoding="utf-8") as f:
            catalog_symbols = (json.load(f).get("symbols") or {})

    empty_base = {"n": 0, "up": 0, "gain": 0, "sumRet": 0.0}
    agg_base = dict(empty_base)
    agg_base_reg: Dict[str, Dict[str, Dict[str, Any]]] = {
        "trend": {k: dict(empty_base) for k in ("bull", "sideways", "bear")},
        "vol": {k: dict(empty_base) for k in ("high_vol", "normal_vol", "low_vol")},
        "pos": {k: dict(empty_base) for k in ("low_pos", "mid_pos", "high_pos")},
    }
    agg_strat: Dict[str, List[Dict[str, Any]]] = {sd["id"]: [] for sd in STRATEGY_DEFS}
    all_preds: List[Dict[str, Any]] = []
    total_ticker_years = 0.0
    total_symbols = 0
    latest_dates: List[str] = []

    for sym in tickers:
        csv_path = os.path.join(data_dir, f"{sym}_1d.csv")
        bars = load_bars_csv(csv_path)
        if not bars:
            continue
        total_symbols += 1
        latest_dates.append(bars[-1]["date"])
        bars_per_year = 365.0 if "-" in sym else (242.0 if sym.upper().endswith((".SS", ".SZ")) else 252.0)
        total_ticker_years += max(0.0, (len(bars) - 20) / bars_per_year)

        entry = catalog_symbols.get(sym) or {}
        ls_params = entry.get("params") if isinstance(entry.get("params"), dict) else DEFAULT_PARAMS
        res = evaluate_all_strategies_for_symbol(sym, bars, ls_params)

        for k in ("n", "up", "gain", "sumRet"):
            agg_base[k] += res["baseline"][k]
        for dim, buckets in res["baselineByRegime"].items():
            for rk, vals in buckets.items():
                for k in ("n", "up", "gain", "sumRet"):
                    agg_base_reg[dim][rk][k] += vals[k]
        for sid, recs in res["byStrategy"].items():
            agg_strat[sid].extend(recs)
        all_preds.extend(res["predictions"])

    packed_base = _pack_baseline_obj(agg_base)
    packed_base_reg = {
        dim: {rk: _pack_baseline_obj(vals) for rk, vals in buckets.items()}
        for dim, buckets in agg_base_reg.items()
    }

    strategies_out: List[Dict[str, Any]] = []
    for sd in STRATEGY_DEFS:
        sid = sd["id"]
        recs = agg_strat[sid]
        overall = _summarize_eval_records(recs, packed_base["upRate"], total_ticker_years)
        by_regime: Dict[str, Dict[str, Any]] = {}
        for dim, keys in (
            ("trend", ("bull", "sideways", "bear")),
            ("vol", ("high_vol", "normal_vol", "low_vol")),
            ("pos", ("low_pos", "mid_pos", "high_pos")),
        ):
            dim_out: Dict[str, Any] = {}
            for rk in keys:
                sub = [r for r in recs if r[dim] == rk]
                b_up = packed_base_reg[dim][rk]["upRate"]
                s = _summarize_eval_records(sub, b_up, 0.0)
                dim_out[rk] = {
                    "n": s["n"],
                    "hit": s["hit"],
                    "partial": s["partial"],
                    "miss": s["miss"],
                    "upRate": s["upRate"],
                    "hitRate": s["hitRate"],
                    "avgReturn": s["avgReturn"],
                    "expectancy": s["expectancy"],
                    "edgeUpRate": s["edgeUpRate"],
                }
            by_regime[dim] = dim_out

        valid_trends = [(k, v["edgeUpRate"]) for k, v in by_regime["trend"].items() if v["n"] >= 15]
        best_trend = max(valid_trends, key=lambda x: x[1])[0] if valid_trends else None

        strategies_out.append(
            {
                "id": sid,
                "name": sd["name"],
                "short_name": sd["short_name"],
                "description": sd["description"],
                "overall": overall,
                "by_regime": by_regime,
                "best_trend_regime": best_trend,
            }
        )

    all_preds.sort(key=lambda r: (r["signal_date"], r["symbol"], r["strategy_id"]), reverse=True)
    recent_trimmed = [
        {
            "id": r["id"],
            "symbol": r["symbol"],
            "strategy_id": r["strategy_id"],
            "strategy_name": r["strategy_name"],
            "signal_date": r["signal_date"],
            "signal_close": r["signal_close"],
            "signal_low": r["signal_low"],
            "trend": r["trend"],
            "vol": r["vol"],
            "pos": r["pos"],
            "fwd_return_pct": r["fwd_return_pct"],
            "max_gain_pct": r["max_gain_pct"],
            "stop_adj_return_pct": r["stop_adj_return_pct"],
            "broke_low": r["broke_low"],
            "outcome": r["outcome"],
            "attribution": r["attribution"],
        }
        for r in all_preds[:max_recent_predictions]
    ]

    scan_date = max(latest_dates) if latest_dates else datetime.now(timezone.utc).strftime("%Y-%m-%d")
    report = {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scan_date": scan_date,
        "verify_days": 4,
        "total_symbols": total_symbols,
        "total_predictions": len(all_preds),
        "baseline": {
            **packed_base,
            "by_regime": packed_base_reg,
        },
        "strategies": strategies_out,
        "recent_predictions": recent_trimmed,
    }

    for path in out_paths:
        atomic_write_json(path, report)

    print(
        f"[EVAL] symbols={total_symbols} total_preds={len(all_preds)} "
        f"recent_saved={len(recent_trimmed)} base_up={packed_base['upRate']}% "
        f"outputs={out_paths}"
    )
    for st_obj in strategies_out:
        ov = st_obj["overall"]
        print(
            f"  {st_obj['id']:16s} n={ov['n']:5d} up={ov['upRate']:5.1f}% "
            f"(edge={ov['edgeUpRate']:+5.1f}%) hit={ov['hitRate']:4.1f}% "
            f"avg={ov['avgReturn']:+5.2f}% exp={ov['expectancy']:+5.2f}% "
            f"best_trend={st_obj['best_trend_regime']}"
        )
    return report


def parse_args() -> argparse.Namespace:
    default_base = os.path.dirname(os.path.abspath(__file__))
    parser = argparse.ArgumentParser(description="Lower-shadow optimizer & daily alert scanner.")
    parser.add_argument("--base-dir", default=default_base, help="StockDataSave project directory.")
    parser.add_argument("--optimize", action="store_true", help="Run per-stock IS/OOS parameter optimization.")
    parser.add_argument("--write-root-eval", action="store_true", help="Also write strategy_eval_report.json to repo root.")
    parser.add_argument("--params-out", default="", help="Override path for lower_shadow_params.json.")
    parser.add_argument("--alerts-out", default="", help="Override path for data/lower_shadow_alerts.json.")
    parser.add_argument("--daily-md-out", default="", help="Override path for data/lower_shadow_daily.md.")
    parser.add_argument("--seed-lookback-bars", type=int, default=14, help="Lookback bars on first run.")
    parser.add_argument("--daily-lookback-bars", type=int, default=5, help="Lookback bars on subsequent runs.")
    parser.add_argument("--no-webhook", action="store_true", help="Disable NOTIFY_WEBHOOK_URL POST.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    base_dir = os.path.abspath(args.base_dir)
    params_path = os.path.abspath(args.params_out) if args.params_out else os.path.join(base_dir, "lower_shadow_params.json")
    alerts_path = os.path.abspath(args.alerts_out) if args.alerts_out else os.path.join(base_dir, "data", "lower_shadow_alerts.json")
    daily_md_path = os.path.abspath(args.daily_md_out) if args.daily_md_out else os.path.join(base_dir, "data", "lower_shadow_daily.md")
    webhook_url = "" if args.no_webhook else os.environ.get("NOTIFY_WEBHOOK_URL", "").strip()

    if args.optimize:
        optimize_all(base_dir, params_path)

    run_daily_scan(
        base_dir=base_dir,
        params_path=params_path,
        alerts_path=alerts_path,
        daily_md_path=daily_md_path,
        seed_lookback_bars=args.seed_lookback_bars,
        daily_lookback_bars=args.daily_lookback_bars,
        webhook_url=webhook_url,
    )

    eval_paths = [os.path.join(base_dir, "data", "strategy_eval_report.json")]
    if args.optimize or args.write_root_eval:
        eval_paths.append(os.path.join(base_dir, "strategy_eval_report.json"))
    build_strategy_eval_report(base_dir=base_dir, params_path=params_path, out_paths=eval_paths)
    return 0


if __name__ == "__main__":
    sys.exit(main())
