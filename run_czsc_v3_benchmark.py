#!/usr/bin/env python3
"""CZSC V3 — Exact causal port of ZS pivots, 3/5/7/9-bi patterns, and 1B/2B/3B signals.

All 5 V3 strategies share the V1b geometric base (enable_include=True, min_bi_len=6)
and evaluate strictly causally on raw bar i close (zero future leakage):
  v3a_bs1      : 中枢一买卖 (cxt_first_buy_V221126 + cxt_first_sell_V221126)
  v3b_bs2      : 并列二买卖 (cxt_second_bs_V240524)
  v3c_bs3      : 中枢三买卖 (cxt_third_bs_V230318 SMA34 + cxt_third_buy_V230228)
  v3d_multi_bi : 五七九笔形态 (cxt_five_bi + cxt_seven_bi + cxt_nine_bi)
  v3e_three_bi : 三笔完全分类 (cxt_three_bi_V230618)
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

V3_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "v3a_bs1",
        "label": "V3a·中枢一买卖",
        "short_tag": "一买",
        "name": "V3a 中枢一买卖 (V221126)",
        "description": "在 5~21 笔奇数序列中定位创新低/新高且价差力度与成交量/笔长背驰的一类买卖点。",
        "source": "cxt_first_buy_V221126 + cxt_first_sell_V221126",
    },
    {
        "id": "v3b_bs2",
        "label": "V3b·并列二买卖",
        "short_tag": "二买",
        "name": "V3b 中枢并列二买卖 (V240524)",
        "description": "最近 9 笔内寻找与当下完成分型区间重合 ≥2 次的并列二买/二卖（最小笔长 7K）。",
        "source": "cxt_second_bs_V240524",
    },
    {
        "id": "v3c_bs3",
        "label": "V3c·中枢三买卖",
        "short_tag": "三买",
        "name": "V3c 中枢三买卖 (V230318/V230228)",
        "description": "123 构成中枢后 4 离开、5 回抽不破上/下沿且 SMA34 同向新高/新低，辅以多笔突破三买。",
        "source": "cxt_third_bs_V230318 + cxt_third_buy_V230228",
    },
    {
        "id": "v3d_multi_bi",
        "label": "V3d·五七九笔形态",
        "short_tag": "多笔",
        "name": "V3d 五/七/九笔完全分类 (V230619~21)",
        "description": "按 9→7→5 笔优先级识别 aAb、aAbBc、ABC、类趋势背驰、颈线突破与类二/三类买卖点。",
        "source": "cxt_five_bi + cxt_seven_bi + cxt_nine_bi",
    },
    {
        "id": "v3e_three_bi",
        "label": "V3e·三笔完全分类",
        "short_tag": "三笔",
        "name": "V3e 三笔 12 种完全分类 (V230618)",
        "description": "对最近三笔做严格 12 分类，在盘背、奔走型与不重合三类结构上触发买卖信号。",
        "source": "cxt_three_bi_V230618",
    },
]

V3_PRESET_MAP: Dict[str, Dict[str, Any]] = {p["id"]: p for p in V3_PRESETS}


def _enrich_bi(bi: Dict[str, Any]) -> Dict[str, Any]:
    bi["power_price"] = v1._round2(abs(bi["fx_b"]["fx"] - bi["fx_a"]["fx"]))
    bi["power_volume"] = sum(float(nb.get("volume", 0.0)) for nb in bi["bars"][1:-1])
    return bi


def _compute_sma34(bars: List[Dict[str, Any]]) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(bars)
    if len(bars) < 34:
        return out
    rolling = sum(float(bars[i]["close"]) for i in range(34))
    out[33] = rolling / 34.0
    for i in range(34, len(bars)):
        rolling += float(bars[i]["close"]) - float(bars[i - 34]["close"])
        out[i] = rolling / 34.0
    return out


def _zs_bounds(zs_bis: List[Dict[str, Any]]) -> Tuple[float, float]:
    first3 = zs_bis[:3]
    zg = min(b["high"] for b in first3)
    zd = max(b["low"] for b in first3)
    return zg, zd


def _zs_is_valid(zs_bis: List[Dict[str, Any]]) -> bool:
    if len(zs_bis) < 3:
        return False
    zg, zd = _zs_bounds(zs_bis)
    if zg <= zd:
        return False
    for bi in zs_bis:
        if (
            (zg >= bi["high"] >= zd)
            or (zg >= bi["low"] >= zd)
            or (bi["high"] >= zg > zd >= bi["low"])
        ):
            continue
        return False
    return True


def get_zs_seq(bis: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Exact port of czsc/utils/sig.py get_zs_seq + valid ZS serialization."""
    zs_groups: List[List[Dict[str, Any]]] = []
    for bi in bis:
        if not zs_groups:
            zs_groups.append([bi])
            continue
        cur = zs_groups[-1]
        zg, zd = _zs_bounds(cur)
        if (bi["direction"] == "up" and bi["high"] < zd) or (
            bi["direction"] == "down" and bi["low"] > zg
        ):
            zs_groups.append([bi])
        else:
            cur.append(bi)

    valid: List[Dict[str, Any]] = []
    for grp in zs_groups:
        if not _zs_is_valid(grp):
            continue
        zg, zd = _zs_bounds(grp)
        gg = max(b["high"] for b in grp)
        dd = min(b["low"] for b in grp)
        zz = zd + (zg - zd) / 2.0
        valid.append(
            {
                "start_time": grp[0]["start_time"],
                "end_time": grp[-1]["end_time"],
                "start_dt": grp[0]["start_dt"],
                "end_dt": grp[-1]["end_dt"],
                "sdir": grp[0]["direction"],
                "edir": grp[-1]["direction"],
                "len_bis": len(grp),
                "zg": v1._round2(zg),
                "zd": v1._round2(zd),
                "zz": v1._round2(zz),
                "gg": v1._round2(gg),
                "dd": v1._round2(dd),
            }
        )
    return valid


def _eval_v3a_bs1(bi_list: List[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    for n in (21, 19, 17, 15, 13, 11, 9, 7, 5):
        if len(bi_list) < n:
            continue
        bis = bi_list[-n:]
        last_dir = bis[-1]["direction"]
        if bis[0]["direction"] != last_dir:
            continue
        max_h = max(b["high"] for b in bis)
        min_l = min(b["low"] for b in bis)
        if last_dir == "down":
            if max_h != bis[0]["high"] or min_l != bis[-1]["low"]:
                continue
            key_bis = [bis[0]]
            for k in range(2, n - 2, 2):
                if bis[k]["low"] < bis[k - 2]["low"]:
                    key_bis.append(bis[k])
            bc_p = bis[-1]["power_price"] < max(bis[-3]["power_price"], mean(b["power_price"] for b in key_bis))
            bc_v = bis[-1]["power_volume"] < max(bis[-3]["power_volume"], mean(b["power_volume"] for b in key_bis))
            bc_l = bis[-1]["length"] < max(bis[-3]["length"], mean(b["length"] for b in key_bis))
            if bc_p and (bc_v or bc_l):
                return ("buy", f"一买·{n}笔")
        else:
            if max_h != bis[-1]["high"] or min_l != bis[0]["low"]:
                continue
            key_bis = [bis[0]]
            for k in range(2, n - 2, 2):
                if bis[k]["high"] > bis[k - 2]["high"]:
                    key_bis.append(bis[k])
            bc_p = bis[-1]["power_price"] < max(bis[-3]["power_price"], mean(b["power_price"] for b in key_bis))
            bc_v = bis[-1]["power_volume"] < max(bis[-3]["power_volume"], mean(b["power_volume"] for b in key_bis))
            bc_l = bis[-1]["length"] < max(bis[-3]["length"], mean(b["length"] for b in key_bis))
            if bc_p and (bc_v or bc_l):
                return ("sell", f"一卖·{n}笔")
    return None


def _eval_v3b_bs2(bi_list: List[Dict[str, Any]], bars_ubi: List[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    if len(bi_list) < 15 or len(bars_ubi) > 7:
        return None
    bis = bi_list[-9:]
    last = bis[-1]
    if last["length"] < 7:
        return None
    l_hi = last["fx_b"]["high"]
    l_lo = last["fx_b"]["low"]
    fxs = [b["fx_b"] for b in bis[:-1] if b["length"] >= 7]
    zs_count = sum(1 for fx in fxs if max(fx["low"], l_lo) < min(fx["high"], l_hi))
    if zs_count >= 2:
        if last["direction"] == "down":
            return ("buy", f"二买·{zs_count}重")
        return ("sell", f"二卖·{zs_count}重")
    return None


def _eval_v3c_bs3(
    bi_list: List[Dict[str, Any]],
    sma34: List[Optional[float]],
    time_to_idx: Dict[int, int],
) -> Optional[Tuple[str, str]]:
    # Part A: cxt_third_bs_V230318 (SMA34)
    if len(bi_list) >= 7:
        b1, b2, b3, b4, b5 = bi_list[-5:]
        zs_zd = max(b1["low"], b3["low"])
        zs_zg = min(b1["high"], b3["high"])
        if zs_zd <= zs_zg:
            i1 = time_to_idx.get(b1["fx_b"]["elements"][2]["elements"][-1]["time"])
            i3 = time_to_idx.get(b3["fx_b"]["elements"][2]["elements"][-1]["time"])
            i5 = time_to_idx.get(b5["fx_b"]["elements"][2]["elements"][-1]["time"])
            if i1 is not None and i3 is not None and i5 is not None:
                m1, m3, m5 = sma34[i1], sma34[i3], sma34[i5]
                if m1 is not None and m3 is not None and m5 is not None:
                    if b5["direction"] == "down" and b5["low"] > zs_zg and m5 > m3 > m1:
                        return ("buy", "SMA三买")
                    if b5["direction"] == "up" and b5["high"] < zs_zd and m5 < m3 < m1:
                        return ("sell", "SMA三卖")

    # Part B: cxt_third_buy_V230228 (multi-bi breakout 3B)
    if len(bi_list) >= 12:
        for n in (13, 11, 9, 7, 5):
            if len(bi_list) < n + 1:
                continue
            bis = bi_list[-(n + 1) :]
            if bis[-1]["direction"] != "down" or bis[0]["direction"] != "up":
                continue
            key_bis = [bis[0]]
            for k in range(2, len(bis) - 2, 2):
                if bis[k]["high"] > bis[k - 2]["high"]:
                    key_bis.append(bis[k])
            if len(key_bis) < 2:
                continue
            tb_break = bis[-1]["low"] > min(b["high"] for b in key_bis) > max(b["low"] for b in key_bis)
            tb_price = bis[-1]["low"] < min(b["low"] for b in bis) + 1.618 * mean(b["power_price"] for b in key_bis)
            if tb_break and tb_price:
                return ("buy", f"突破三买·{n + 1}笔")
    return None


def _eval_five_bi(bi_list: List[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    bi1, bi2, bi3, bi4, bi5 = bi_list[-5:]
    max_h = max(b["high"] for b in (bi1, bi2, bi3, bi4, bi5))
    min_l = min(b["low"] for b in (bi1, bi2, bi3, bi4, bi5))
    p = lambda b: b["power_price"]
    if bi1["direction"] == "down":
        if min(bi2["high"], bi4["high"]) > max(bi2["low"], bi4["low"]) and max_h == bi1["high"] and p(bi5) < p(bi1):
            if (min_l == bi3["low"] and bi5["low"] < bi1["low"]) or (min_l == bi5["low"]):
                return ("buy", "5笔·aAb式底背驰")
        if max_h == bi1["high"] and min_l == bi5["low"] and bi4["high"] < bi2["low"] and p(bi5) < max(p(bi3), p(bi1)):
            return ("buy", "5笔·类趋势底背驰")
        if (min_l == bi1["low"] and bi5["high"] > min(bi1["high"], bi2["high"]) > bi5["low"] > bi1["low"]) or (
            min_l == bi3["low"] and bi5["high"] > bi3["high"] > bi5["low"] > bi3["low"]
        ):
            return ("buy", "5笔·上颈线突破")
        if max_h == bi5["high"] > bi5["low"] > max(bi1["high"], bi3["high"]) > min(bi1["high"], bi3["high"]) > max(bi1["low"], bi3["low"]) > min_l:
            return ("buy", "5笔·类三买")
    else:
        if min(bi2["high"], bi4["high"]) > max(bi2["low"], bi4["low"]) and min_l == bi1["low"] and p(bi5) < p(bi1):
            if (max_h == bi3["high"] and bi5["high"] > bi1["high"]) or (max_h == bi5["high"]):
                return ("sell", "5笔·aAb式顶背驰")
        if min_l == bi1["low"] and max_h == bi5["high"] and p(bi5) < max(p(bi1), p(bi3)) and bi4["low"] > bi2["high"]:
            return ("sell", "5笔·类趋势顶背驰")
        if (max_h == bi1["high"] and bi5["low"] < max(bi1["low"], bi2["low"]) < bi5["high"] < max_h) or (
            max_h == bi3["high"] and bi5["low"] < bi3["low"] < bi5["high"] < max_h
        ):
            return ("sell", "5笔·下颈线突破")
        if min_l == bi5["low"] < bi5["high"] < min(bi1["low"], bi3["low"]) < max(bi1["low"], bi3["low"]) < min(bi1["high"], bi3["high"]) < max_h:
            return ("sell", "5笔·类三卖")
    return None


def _eval_seven_bi(bi_list: List[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    bis = bi_list[-7:]
    bi1, bi2, bi3, bi4, bi5, bi6, bi7 = bis
    max_h = max(b["high"] for b in bis)
    min_l = min(b["low"] for b in bis)
    p = lambda b: b["power_price"]
    if bi7["direction"] == "down":
        if bi1["high"] == max_h and bi7["low"] == min_l:
            if min(bi2["high"], bi4["high"]) > max(bi2["low"], bi4["low"]) > bi6["high"] and p(bi7) < p(bi5):
                return ("buy", "7笔·aAbcd底背驰")
            if bi2["low"] > min(bi4["high"], bi6["high"]) > max(bi4["low"], bi6["low"]) and p(bi7) < (bi1["high"] - bi3["low"]):
                return ("buy", "7笔·abcAd底背驰")
            if min(bi2["high"], bi4["high"], bi6["high"]) > max(bi2["low"], bi4["low"], bi6["low"]) and p(bi7) < p(bi1):
                return ("buy", "7笔·aAb底背驰")
            if bi2["low"] > bi4["high"] and bi4["low"] > bi6["high"] and p(bi7) < max(p(bi5), p(bi3), p(bi1)):
                return ("buy", "7笔·类趋势底背驰")
        if (
            bi4["low"] == min_l
            and min(bi1["high"], bi3["high"]) > max(bi1["low"], bi3["low"])
            and min(bi5["high"], bi7["high"]) > max(bi5["low"], bi7["low"])
            and max(bi4["high"], bi6["high"]) > min(bi3["high"], bi4["high"])
            and max(bi1["low"], bi3["low"]) < max(bi5["high"], bi7["high"])
        ):
            return ("buy", "7笔·向上中枢完成")
        if (
            min(bi1["low"], bi3["low"]) == min_l
            and max(bi5["high"], bi7["high"]) == max_h
            and min(bi5["low"], bi7["low"]) > max(bi1["high"], bi3["high"])
            and min(bi1["high"], bi3["high"]) > max(bi1["low"], bi3["low"])
        ):
            return ("buy", "7笔·类三买")
    else:
        if bi1["low"] == min_l and bi7["high"] == max_h:
            if bi6["low"] > min(bi2["high"], bi4["high"]) > max(bi2["low"], bi4["low"]) and p(bi7) < p(bi5):
                return ("sell", "7笔·aAbcd顶背驰")
            if min(bi4["high"], bi6["high"]) > max(bi4["low"], bi6["low"]) > bi2["high"] and p(bi7) < (bi3["high"] - bi1["low"]):
                return ("sell", "7笔·abcAd顶背驰")
            if min(bi2["high"], bi4["high"], bi6["high"]) > max(bi2["low"], bi4["low"], bi6["low"]) and p(bi7) < p(bi1):
                return ("sell", "7笔·aAb顶背驰")
            if bi2["high"] < bi4["low"] and bi4["high"] < bi6["low"] and p(bi7) < max(p(bi5), p(bi3), p(bi1)):
                return ("sell", "7笔·类趋势顶背驰")
        if (
            bi4["high"] == max_h
            and min(bi1["high"], bi3["high"]) > max(bi1["low"], bi3["low"])
            and min(bi5["high"], bi7["high"]) > max(bi5["low"], bi7["low"])
            and min(bi4["low"], bi6["low"]) < max(bi3["low"], bi4["low"])
            and min(bi1["high"], bi3["high"]) > min(bi5["low"], bi7["low"])
        ):
            return ("sell", "7笔·向下中枢完成")
        if (
            min(bi5["low"], bi7["low"]) == min_l
            and max(bi1["high"], bi3["high"]) == max_h
            and max(bi7["high"], bi5["high"]) < min(bi1["low"], bi3["low"])
            and min(bi1["high"], bi3["high"]) > max(bi1["low"], bi3["low"])
        ):
            return ("sell", "7笔·类三卖")
    return None


def _eval_nine_bi(bi_list: List[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    bis = bi_list[-9:]
    bi1, bi2, bi3, bi4, bi5, bi6, bi7, bi8, bi9 = bis
    max_h = max(b["high"] for b in bis)
    min_l = min(b["low"] for b in bis)
    p = lambda b: b["power_price"]
    if bi9["direction"] == "down":
        if min_l == bi9["low"] and max_h == bi1["high"]:
            if (
                min(bi2["high"], bi4["high"], bi6["high"], bi8["high"]) > max(bi2["low"], bi4["low"], bi6["low"], bi8["low"])
                and p(bi9) < p(bi1)
                and bi3["low"] >= bi1["low"]
                and bi7["high"] <= bi9["high"]
            ):
                return ("buy", "9笔·aAb类一买")
            if min(bi2["high"], bi4["high"], bi6["high"]) > max(bi2["low"], bi4["low"], bi6["low"]) > bi8["high"] and p(bi9) < p(bi7):
                return ("buy", "9笔·aAbcd类一买")
            if (
                bi3["low"] < bi1["low"]
                and bi7["high"] > bi9["high"]
                and min(bi4["high"], bi6["high"]) > max(bi4["low"], bi6["low"])
                and (bi1["high"] - bi3["low"]) > (bi7["high"] - bi9["low"])
            ):
                return ("buy", "9笔·ABC类一买")
            if bi8["high"] < bi6["low"] < bi6["high"] < bi4["low"] < bi4["high"] < bi2["low"] and p(bi9) < max(p(bi1), p(bi3), p(bi5), p(bi7)):
                return ("buy", "9笔·类趋势一买")
        if (
            max_h == max(bi1["high"], bi3["high"])
            and min_l == bi9["low"]
            and min(bi2["high"], bi4["high"]) > max(bi2["low"], bi4["low"])
            and min(bi2["low"], bi4["low"]) > max(bi6["high"], bi8["high"])
            and min(bi6["high"], bi8["high"]) > max(bi6["low"], bi8["low"])
            and p(bi9) < p(bi5)
        ):
            return ("buy", "9笔·aAbBc类一买")
        if max_h == bi9["high"] > bi9["low"] > max(b["high"] for b in (bi1, bi3, bi5, bi7)) > min(b["high"] for b in (bi1, bi3, bi5, bi7)) > max(b["low"] for b in (bi1, bi3, bi5, bi7)) > min(bi3["low"], bi5["low"]) == min_l:
            return ("buy", "9笔·类三买A")
        if p(bi8) < p(bi2) and max_h == bi9["high"] > bi9["low"] > max(b["high"] for b in (bi3, bi5, bi7)) > min(b["high"] for b in (bi3, bi5, bi7)) > max(b["low"] for b in (bi3, bi5, bi7)) > bi1["low"] == min_l:
            return ("buy", "9笔·类三买B")
        if min_l == bi5["low"] and max_h == bi1["high"] and bi4["high"] < bi2["low"]:
            zd = max(bi5["low"], bi7["low"])
            zg = min(bi5["high"], bi7["high"])
            gg = max(bi5["high"], bi7["high"])
            if zg > zd and bi8["high"] > gg:
                if bi9["low"] > zg:
                    return ("buy", "9笔·ZG三买")
                if bi9["high"] > gg > zg > bi9["low"] > zd:
                    return ("buy", "9笔·类二买")
    else:
        if max_h == bi9["high"] and min_l == bi1["low"]:
            if (
                bi6["low"] > min(bi2["high"], bi4["high"]) > max(bi2["low"], bi4["low"])
                and min(bi6["high"], bi8["high"]) > max(bi6["low"], bi8["low"])
                and max(bi2["high"], bi4["high"]) < min(bi6["low"], bi8["low"])
                and p(bi9) < p(bi5)
            ):
                return ("sell", "9笔·aAbBc类一卖")
            if (
                min(bi2["high"], bi4["high"], bi6["high"], bi8["high"]) > max(bi2["low"], bi4["low"], bi6["low"], bi8["low"])
                and p(bi9) < p(bi1)
                and bi3["high"] <= bi1["high"]
                and bi7["low"] >= bi9["low"]
            ):
                return ("sell", "9笔·aAb类一卖")
            if bi8["low"] > min(bi2["high"], bi4["high"], bi6["high"]) > max(bi2["low"], bi4["low"], bi6["low"]) and p(bi9) < p(bi7):
                return ("sell", "9笔·aAbcd类一卖")
            if (
                bi3["high"] > bi1["high"]
                and bi7["low"] < bi9["low"]
                and min(bi4["high"], bi6["high"]) > max(bi4["low"], bi6["low"])
                and (bi3["high"] - bi1["low"]) > (bi9["high"] - bi7["low"])
            ):
                return ("sell", "9笔·ABC类一卖")
            if bi8["low"] > bi6["high"] > bi6["low"] > bi4["high"] > bi4["low"] > bi2["high"] and p(bi9) < max(p(bi1), p(bi3), p(bi5), p(bi7)):
                return ("sell", "9笔·类趋势一卖")
        if max_h == bi1["high"] and min_l == bi9["low"] and bi9["high"] < max(b["low"] for b in (bi3, bi5, bi7)) < min(b["high"] for b in (bi3, bi5, bi7)):
            return ("sell", "9笔·类三卖A")
        if min_l == bi1["low"] and max_h == bi5["high"] and bi2["high"] < bi4["low"]:
            zd = max(bi5["low"], bi7["low"])
            zg = min(bi5["high"], bi7["high"])
            dd = min(bi5["low"], bi7["low"])
            if zg > zd and bi8["low"] < dd:
                if bi9["high"] < zd:
                    return ("sell", "9笔·ZD三卖")
                if dd < zd <= bi9["high"] < zg:
                    return ("sell", "9笔·类二卖")
    return None


def _eval_v3d_multi_bi(bi_list: List[Dict[str, Any]], bars_ubi: List[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    if len(bars_ubi) > 7:
        return None
    if len(bi_list) >= 14:
        hit = _eval_nine_bi(bi_list)
        if hit:
            return hit
    if len(bi_list) >= 11:
        hit = _eval_seven_bi(bi_list)
        if hit:
            return hit
    if len(bi_list) >= 7:
        hit = _eval_five_bi(bi_list)
        if hit:
            return hit
    return None


def _eval_v3e_three_bi(bi_list: List[Dict[str, Any]], bars_ubi: List[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    if len(bi_list) < 7 or len(bars_ubi) > 7:
        return None
    bi1, bi2, bi3 = bi_list[-3:]
    cat = None
    if bi3["direction"] == "down":
        if bi3["low"] > bi1["high"]:
            cat = "向下不重合"
        elif bi2["low"] < bi3["low"] < bi1["high"] < bi2["high"]:
            cat = "向下奔走型"
        elif bi1["high"] > bi3["high"] and bi1["low"] < bi3["low"]:
            cat = "向下收敛"
        elif bi1["high"] < bi3["high"] and bi1["low"] > bi3["low"]:
            cat = "向下扩张"
        elif bi3["low"] < bi1["low"] and bi3["high"] < bi1["high"]:
            cat = "向下盘背" if bi3["power_price"] < bi1["power_price"] else "向下无背"
        if cat in ("向下盘背", "向下奔走型", "向下不重合"):
            return ("buy", cat)
    else:
        if bi3["high"] < bi1["low"]:
            cat = "向上不重合"
        elif bi2["low"] < bi1["low"] < bi3["high"] < bi2["high"]:
            cat = "向上奔走型"
        elif bi1["high"] > bi3["high"] and bi1["low"] < bi3["low"]:
            cat = "向上收敛"
        elif bi1["high"] < bi3["high"] and bi1["low"] > bi3["low"]:
            cat = "向上扩张"
        elif bi3["low"] > bi1["low"] and bi3["high"] > bi1["high"]:
            cat = "向上盘背" if bi3["power_price"] < bi1["power_price"] else "向上无背"
        if cat in ("向上盘背", "向上奔走型", "向上不重合"):
            return ("sell", cat)
    return None


def analyze_czsc_v3(bars: List[Dict[str, Any]], method_id: str = "v3e_three_bi") -> Dict[str, Any]:
    if method_id not in V3_PRESET_MAP:
        raise ValueError(f"Unknown V3 method_id: {method_id}")

    sma34 = _compute_sma34(bars)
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
                        bi_list.append(_enrich_bi(bi))
                    bars_ubi = bars_ubi_
            else:
                bi, bars_ubi_ = v1.check_bi(bars_ubi, min_bi_len=min_bi_len)
                bars_ubi = bars_ubi_
                if bi is not None:
                    bi_list.append(_enrich_bi(bi))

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
                if method_id == "v3a_bs1":
                    hit = _eval_v3a_bs1(bi_list)
                elif method_id == "v3b_bs2":
                    hit = _eval_v3b_bs2(bi_list, bars_ubi)
                elif method_id == "v3c_bs3":
                    hit = _eval_v3c_bs3(bi_list, sma34, time_to_idx)
                elif method_id == "v3d_multi_bi":
                    hit = _eval_v3d_multi_bi(bi_list, bars_ubi)
                else:
                    hit = _eval_v3e_three_bi(bi_list, bars_ubi)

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

    zss = get_zs_seq(bi_list)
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
        "description": "V3 共享的几何底座（含包含处理、最小6K新笔）直接成笔确认信号，作为统一对比基线。",
        "source": "czsc/py/analyze.py (V1b baseline)",
    }
    acc_v1b = v2._new_acc(v1b_meta)
    acc_v3 = {p["id"]: v2._new_acc(p) for p in V3_PRESETS}

    total_symbols = 0
    total_zss = 0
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

        for idx_p, p in enumerate(V3_PRESETS):
            pid = p["id"]
            res_v3 = analyze_czsc_v3(bars, method_id=pid)
            if idx_p == 0:
                total_zss += len(res_v3["zss"])
            v2._record_result(acc_v3[pid], sym, bars, regimes, res_v3)

    base_5_rate = v1._round1(base_5_up / base_5_n * 100.0) if base_5_n else 0.0
    base_10_rate = v1._round1(base_10_up / base_10_n * 100.0) if base_10_n else 0.0
    base_t5 = {k: v1._round1(v[0] / v[1] * 100.0) if v[1] else 0.0 for k, v in base_trend5.items()}
    base_t10 = {k: v1._round1(v[0] / v[1] * 100.0) if v[1] else 0.0 for k, v in base_trend10.items()}

    v1b_out = v2._finalize_acc(acc_v1b, base_5_rate, base_10_rate, base_t5, base_t10)
    methods_out = [v2._finalize_acc(acc_v3[p["id"]], base_5_rate, base_10_rate, base_t5, base_t10) for p in V3_PRESETS]

    report = {
        "version": 3,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scan_date": max(latest_dates) if latest_dates else "",
        "total_symbols": total_symbols,
        "total_zs_pivots": total_zss,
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
    print(f"[CZSC V3 BENCHMARK] symbols={total_symbols} zss={total_zss} base5={base_5_rate}% base10={base_10_rate}% -> {out_path}")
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
    out_path = os.path.join(SCRIPT_DIR, "czsc_v3_benchmark.json")
    run_benchmark(SCRIPT_DIR, out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
