#!/usr/bin/env python3
"""Pure-function multi-market paper trading accounting engine.

Supports 3 isolated sub-accounts:
  - us     : US equities, ETFs, and US equity options (100x multiplier, OCC/ORF/SEC/TAF,
             Reg T / FINRA 4210 stock & option margin incl. covered calls & vertical spreads).
  - cn     : China A-shares & ETFs (CNY, 100-share buy lots, T+1 sell lock, stamp duty & transfer fee).
  - crypto : Spot/margin crypto (USDT, fractional qty, Maker/Taker fee, 24/7 T+0).
"""

from __future__ import annotations

import copy
import re
from typing import Any, Dict, List, Optional, Tuple

OCC_RE = re.compile(r"^([A-Z]{1,6})(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")

REG_T_RULES: Dict[str, Any] = {
    "long_initial_rate": 0.50,
    "long_maintenance_rate": 0.25,
    "short_initial_rate": 0.50,
    "short_maintenance_rate": 0.30,
    "short_low_price_threshold": 5.00,
    "short_low_price_min_per_share": 2.50,
    "pdt_equity_threshold": 25000.0,
    "pdt_max_day_trades_5d": 3,
    "day_trade_buying_power_mult": 4.0,
    "reg_t_buying_power_mult": 2.0,
    "option_multiplier": 100,
}

MARKET_CONFIGS: Dict[str, Dict[str, Any]] = {
    "us": {
        "market": "us",
        "label": "美股账户",
        "short_label": "美股",
        "currency": "USD",
        "symbol": "$",
        "default_capital": 100000.0,
        "default_account_type": "margin",
        "default_fee_preset": "ibkr_tiered",
        "t_plus_1_default": False,
        "lot_size": 1,
        "fx_to_usd": 1.0,
    },
    "cn": {
        "market": "cn",
        "label": "A股账户",
        "short_label": "A股",
        "currency": "CNY",
        "symbol": "¥",
        "default_capital": 500000.0,
        "default_account_type": "cash",
        "default_fee_preset": "cn_standard",
        "t_plus_1_default": True,
        "lot_size": 100,
        "fx_to_usd": 1.0 / 7.25,
    },
    "crypto": {
        "market": "crypto",
        "label": "币圈账户",
        "short_label": "币圈",
        "currency": "USDT",
        "symbol": "$",
        "default_capital": 50000.0,
        "default_account_type": "margin",
        "default_fee_preset": "crypto_binance",
        "t_plus_1_default": False,
        "lot_size": 0,
        "fx_to_usd": 1.0,
    },
}

FEE_PRESETS: Dict[str, Dict[str, Any]] = {
    "ibkr_tiered": {
        "id": "ibkr_tiered",
        "market": "us",
        "label": "IBKR 阶梯式 (Tiered)",
        "description": "正股每股 $0.0035 最低 $0.35；期权每张 $0.65 最低 $1.00 + OCC/ORF/监管费。",
        "commission_per_share": 0.0035,
        "commission_rate": 0.0,
        "min_commission": 0.35,
        "max_commission_pct": 0.01,
        "sec_fee_rate": 0.0000206,
        "finra_taf_per_share": 0.000195,
        "finra_taf_cap": 9.79,
        "stamp_duty_rate": 0.0,
        "transfer_fee_rate": 0.0,
        "option_commission_per_contract": 0.65,
        "option_min_commission": 1.00,
        "option_occ_fee": 0.02,
        "option_orf_fee": 0.02905,
        "option_finra_taf": 0.00279,
        "slippage_bps": 1.0,
        "margin_interest_apr": 0.0683,
        "short_borrow_apr": 0.015,
        "t_plus_1": 0.0,
    },
    "ibkr_fixed": {
        "id": "ibkr_fixed",
        "market": "us",
        "label": "IBKR 固定式 (Fixed)",
        "description": "正股每股 $0.005 最低 $1.00；期权每张 $0.65 最低 $1.00 + OCC/ORF/监管费。",
        "commission_per_share": 0.005,
        "commission_rate": 0.0,
        "min_commission": 1.00,
        "max_commission_pct": 0.01,
        "sec_fee_rate": 0.0000206,
        "finra_taf_per_share": 0.000195,
        "finra_taf_cap": 9.79,
        "stamp_duty_rate": 0.0,
        "transfer_fee_rate": 0.0,
        "option_commission_per_contract": 0.65,
        "option_min_commission": 1.00,
        "option_occ_fee": 0.02,
        "option_orf_fee": 0.02905,
        "option_finra_taf": 0.00279,
        "slippage_bps": 1.0,
        "margin_interest_apr": 0.0683,
        "short_borrow_apr": 0.015,
        "t_plus_1": 0.0,
    },
    "zero_commission": {
        "id": "zero_commission",
        "market": "us",
        "label": "零佣金券商 (Zero-Comm)",
        "description": "正股/期权免佣金（滑点 2 bps）；卖出保留 SEC/TAF/OCC 监管费。",
        "commission_per_share": 0.0,
        "commission_rate": 0.0,
        "min_commission": 0.0,
        "max_commission_pct": 0.0,
        "sec_fee_rate": 0.0000206,
        "finra_taf_per_share": 0.000195,
        "finra_taf_cap": 9.79,
        "stamp_duty_rate": 0.0,
        "transfer_fee_rate": 0.0,
        "option_commission_per_contract": 0.0,
        "option_min_commission": 0.0,
        "option_occ_fee": 0.02,
        "option_orf_fee": 0.02905,
        "option_finra_taf": 0.00279,
        "slippage_bps": 2.0,
        "margin_interest_apr": 0.0683,
        "short_borrow_apr": 0.015,
        "t_plus_1": 0.0,
    },
    "custom": {
        "id": "custom",
        "market": "us",
        "label": "自定义费率 (Custom)",
        "description": "自由调整佣金、监管费、滑点及融资/融券年化利率。",
        "commission_per_share": 0.0035,
        "commission_rate": 0.0,
        "min_commission": 0.35,
        "max_commission_pct": 0.01,
        "sec_fee_rate": 0.0000206,
        "finra_taf_per_share": 0.000195,
        "finra_taf_cap": 9.79,
        "stamp_duty_rate": 0.0,
        "transfer_fee_rate": 0.0,
        "option_commission_per_contract": 0.65,
        "option_min_commission": 1.00,
        "option_occ_fee": 0.02,
        "option_orf_fee": 0.02905,
        "option_finra_taf": 0.00279,
        "slippage_bps": 1.0,
        "margin_interest_apr": 0.0683,
        "short_borrow_apr": 0.015,
        "t_plus_1": 0.0,
    },
    "cn_standard": {
        "id": "cn_standard",
        "market": "cn",
        "label": "A股标准 (万2.5 + 印花税)",
        "description": "佣金万2.5最低¥5，过户费十万分之一(双边)，印花税万5(仅卖出，ETF免)，T+1。",
        "commission_per_share": 0.0,
        "commission_rate": 0.00025,
        "min_commission": 5.0,
        "max_commission_pct": 0.0,
        "sec_fee_rate": 0.0,
        "finra_taf_per_share": 0.0,
        "finra_taf_cap": 0.0,
        "stamp_duty_rate": 0.0005,
        "transfer_fee_rate": 0.00001,
        "option_commission_per_contract": 0.0,
        "option_min_commission": 0.0,
        "option_occ_fee": 0.0,
        "option_orf_fee": 0.0,
        "option_finra_taf": 0.0,
        "slippage_bps": 2.0,
        "margin_interest_apr": 0.055,
        "short_borrow_apr": 0.08,
        "t_plus_1": 1.0,
    },
    "cn_low_comm": {
        "id": "cn_low_comm",
        "market": "cn",
        "label": "A股优惠 (万1 最低¥5)",
        "description": "佣金万1最低¥5，过户费十万分之一，卖出印花税万5，ETF免印花税，T+1。",
        "commission_per_share": 0.0,
        "commission_rate": 0.0001,
        "min_commission": 5.0,
        "max_commission_pct": 0.0,
        "sec_fee_rate": 0.0,
        "finra_taf_per_share": 0.0,
        "finra_taf_cap": 0.0,
        "stamp_duty_rate": 0.0005,
        "transfer_fee_rate": 0.00001,
        "option_commission_per_contract": 0.0,
        "option_min_commission": 0.0,
        "option_occ_fee": 0.0,
        "option_orf_fee": 0.0,
        "option_finra_taf": 0.0,
        "slippage_bps": 2.0,
        "margin_interest_apr": 0.055,
        "short_borrow_apr": 0.08,
        "t_plus_1": 1.0,
    },
    "crypto_binance": {
        "id": "crypto_binance",
        "market": "crypto",
        "label": "币圈标准 (0.10% Taker)",
        "description": "按成交额 0.10% 收取手续费，支持小数份额与 24/7 T+0 交易。",
        "commission_per_share": 0.0,
        "commission_rate": 0.001,
        "min_commission": 0.0,
        "max_commission_pct": 0.0,
        "sec_fee_rate": 0.0,
        "finra_taf_per_share": 0.0,
        "finra_taf_cap": 0.0,
        "stamp_duty_rate": 0.0,
        "transfer_fee_rate": 0.0,
        "option_commission_per_contract": 0.0,
        "option_min_commission": 0.0,
        "option_occ_fee": 0.0,
        "option_orf_fee": 0.0,
        "option_finra_taf": 0.0,
        "slippage_bps": 3.0,
        "margin_interest_apr": 0.05,
        "short_borrow_apr": 0.05,
        "t_plus_1": 0.0,
    },
    "crypto_zero_maker": {
        "id": "crypto_zero_maker",
        "market": "crypto",
        "label": "币圈低费率 (0.05%)",
        "description": "按成交额 0.05% 收取手续费，模拟 VIP/Maker 费率。",
        "commission_per_share": 0.0,
        "commission_rate": 0.0005,
        "min_commission": 0.0,
        "max_commission_pct": 0.0,
        "sec_fee_rate": 0.0,
        "finra_taf_per_share": 0.0,
        "finra_taf_cap": 0.0,
        "stamp_duty_rate": 0.0,
        "transfer_fee_rate": 0.0,
        "option_commission_per_contract": 0.0,
        "option_min_commission": 0.0,
        "option_occ_fee": 0.0,
        "option_orf_fee": 0.0,
        "option_finra_taf": 0.0,
        "slippage_bps": 2.0,
        "margin_interest_apr": 0.05,
        "short_borrow_apr": 0.05,
        "t_plus_1": 0.0,
    },
}

NUMERIC_FEE_BOUNDS: Dict[str, Tuple[float, float]] = {
    "commission_per_share": (0.0, 5.0),
    "commission_rate": (0.0, 0.05),
    "min_commission": (0.0, 500.0),
    "max_commission_pct": (0.0, 0.10),
    "sec_fee_rate": (0.0, 0.01),
    "finra_taf_per_share": (0.0, 0.10),
    "finra_taf_cap": (0.0, 1000.0),
    "stamp_duty_rate": (0.0, 0.01),
    "transfer_fee_rate": (0.0, 0.01),
    "option_commission_per_contract": (0.0, 20.0),
    "option_min_commission": (0.0, 100.0),
    "option_occ_fee": (0.0, 5.0),
    "option_orf_fee": (0.0, 5.0),
    "option_finra_taf": (0.0, 5.0),
    "slippage_bps": (0.0, 500.0),
    "margin_interest_apr": (0.0, 1.0),
    "short_borrow_apr": (0.0, 1.0),
    "t_plus_1": (0.0, 1.0),
}


def normalize_market(market: Optional[str]) -> str:
    m = str(market or "us").strip().lower()
    if m == "default":
        return "us"
    if m not in MARKET_CONFIGS:
        raise ValueError(f"Unsupported market: {market} (expected us, cn, or crypto)")
    return m


def parse_occ_option_symbol(symbol: str) -> Optional[Dict[str, Any]]:
    s = str(symbol or "").strip().upper().replace(" ", "")
    m = OCC_RE.match(s)
    if not m:
        return None
    und, yy, mm, dd, cp, strike_raw = m.groups()
    return {
        "contract_symbol": s,
        "underlying": und,
        "expiration": f"20{yy}-{mm}-{dd}",
        "option_type": "call" if cp == "C" else "put",
        "strike": round(int(strike_raw) / 1000.0, 3),
        "multiplier": 100,
    }


def infer_market_and_asset(symbol: str, asset_class: Optional[str] = None) -> Tuple[str, str, int]:
    s = str(symbol or "").strip().upper()
    ac = str(asset_class or "").strip().lower()
    if ac == "option" or parse_occ_option_symbol(s) is not None:
        return ("us", "option", 100)
    if s.endswith(".SS") or s.endswith(".SZ"):
        return ("cn", "equity", 1)
    if s.endswith("-USD"):
        return ("crypto", "crypto", 1)
    return ("us", "equity", 1)


def is_cn_etf(symbol: str) -> bool:
    code = str(symbol or "").strip().upper().split(".", 1)[0]
    return code.startswith(("51", "56", "58", "15"))


def public_fee_presets() -> Dict[str, Any]:
    return {
        "markets": copy.deepcopy(MARKET_CONFIGS),
        "presets": copy.deepcopy(FEE_PRESETS),
        "reg_t": copy.deepcopy(REG_T_RULES),
    }


def normalize_fee_config(preset: str = "ibkr_tiered", overrides: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    pid = str(preset or "ibkr_tiered").strip().lower()
    if pid not in FEE_PRESETS:
        raise ValueError(f"Unsupported fee_preset: {pid}")
    base = {k: float(FEE_PRESETS[pid][k]) for k in NUMERIC_FEE_BOUNDS}
    if overrides:
        if not isinstance(overrides, dict):
            raise ValueError("fee_config must be an object")
        for key, (lo, hi) in NUMERIC_FEE_BOUNDS.items():
            if key in overrides and overrides[key] is not None and overrides[key] != "":
                try:
                    val = float(overrides[key])
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"Invalid numeric value for {key}") from exc
                if val < lo or val > hi:
                    raise ValueError(f"{key} must be between {lo} and {hi}")
                base[key] = val
    return base


def estimate_trade_execution(
    side: str,
    qty: float,
    mark_price: float,
    fee_config: Dict[str, float],
    market: str = "us",
    asset_class: str = "equity",
    symbol: str = "",
    multiplier: Optional[int] = None,
    direct_exec_price: Optional[float] = None,
) -> Dict[str, float]:
    s = str(side).strip().lower()
    if s not in ("buy", "sell"):
        raise ValueError("side must be 'buy' or 'sell'")
    mkt = normalize_market(market)
    ac = str(asset_class or "equity").strip().lower()
    mult = int(multiplier if multiplier is not None else (100 if ac == "option" else 1))
    q = float(qty)
    mp = float(mark_price)
    if q <= 0:
        raise ValueError("qty must be > 0")
    if mp <= 0:
        raise ValueError("mark_price must be > 0")

    if direct_exec_price is not None and direct_exec_price > 0:
        exec_price = round(float(direct_exec_price), 6)
    else:
        bps = float(fee_config.get("slippage_bps", 0.0))
        exec_price = mp * (1.0 + bps / 10000.0) if s == "buy" else mp * (1.0 - bps / 10000.0)
        exec_price = round(exec_price, 6)

    notional = q * exec_price * mult
    slippage_cost = abs(exec_price - mp) * q * mult
    commission = 0.0
    sec_fee = 0.0
    finra_taf = 0.0
    extra_reg_fee = 0.0  # OCC/ORF for options or stamp_duty/transfer for CN

    if ac == "option":
        opt_cps = float(fee_config.get("option_commission_per_contract", 0.65))
        opt_min = float(fee_config.get("option_min_commission", 1.00))
        if opt_cps == 0.0 and opt_min == 0.0:
            commission = 0.0
        else:
            commission = round(max(q * opt_cps, opt_min), 4)
        occ_fee = q * float(fee_config.get("option_occ_fee", 0.02))
        orf_fee = q * float(fee_config.get("option_orf_fee", 0.02905))
        extra_reg_fee = round(occ_fee + orf_fee, 6)
        if s == "sell":
            sec_fee = round(notional * float(fee_config.get("sec_fee_rate", 0.0)), 6)
            finra_taf = round(q * float(fee_config.get("option_finra_taf", 0.00279)), 6)
        sec_fee = round(sec_fee + extra_reg_fee, 6)  # Store combined SEC+OCC+ORF in sec_fee column cleanly
    elif mkt == "cn":
        rate = float(fee_config.get("commission_rate", 0.00025))
        min_c = float(fee_config.get("min_commission", 5.0))
        commission = round(max(notional * rate, min_c), 4) if (rate > 0 or min_c > 0) else 0.0
        transfer_fee = notional * float(fee_config.get("transfer_fee_rate", 0.00001))
        stamp_duty = 0.0
        if s == "sell" and not is_cn_etf(symbol):
            stamp_duty = notional * float(fee_config.get("stamp_duty_rate", 0.0005))
        sec_fee = round(stamp_duty, 6)      # Stamp duty stored in sec_fee slot
        finra_taf = round(transfer_fee, 6)  # Transfer fee stored in finra_taf slot
    elif mkt == "crypto":
        rate = float(fee_config.get("commission_rate", 0.001))
        min_c = float(fee_config.get("min_commission", 0.0))
        commission = round(max(notional * rate, min_c), 4)
    else:
        cps = float(fee_config.get("commission_per_share", 0.0))
        min_comm = float(fee_config.get("min_commission", 0.0))
        max_pct = float(fee_config.get("max_commission_pct", 0.0))
        if cps == 0.0 and min_comm == 0.0:
            commission = 0.0
        else:
            raw_comm = max(q * cps, min_comm)
            commission = min(raw_comm, notional * max_pct) if max_pct > 0.0 else raw_comm
        commission = round(commission, 4)
        if s == "sell":
            sec_fee = round(notional * float(fee_config.get("sec_fee_rate", 0.0)), 6)
            finra_cap = float(fee_config.get("finra_taf_cap", 0.0))
            raw_taf = q * float(fee_config.get("finra_taf_per_share", 0.0))
            finra_taf = round(min(raw_taf, finra_cap) if finra_cap > 0.0 else raw_taf, 6)

    total_fee = round(commission + sec_fee + finra_taf, 4)
    cash_delta = -(notional + total_fee) if s == "buy" else (notional - total_fee)

    return {
        "side": s,
        "market": mkt,
        "asset_class": ac,
        "multiplier": mult,
        "qty": round(q, 6),
        "mark_price": round(mp, 6),
        "exec_price": exec_price,
        "notional": round(notional, 4),
        "slippage_cost": round(slippage_cost, 4),
        "commission": commission,
        "sec_fee": sec_fee,
        "finra_taf": finra_taf,
        "total_fee": total_fee,
        "cash_delta": round(cash_delta, 4),
    }


def _recompute_position_avg_cost(lots: List[Dict[str, Any]]) -> Tuple[float, float]:
    total_qty = sum(float(l["qty"]) for l in lots)
    if abs(total_qty) <= 1e-9:
        return 0.0, 0.0
    total_cost = sum(abs(float(l["qty"])) * float(l["price"]) for l in lots)
    return round(total_qty, 6), round(total_cost / abs(total_qty), 6)


def apply_fill_to_position(
    pos: Optional[Dict[str, Any]],
    side: str,
    qty: float,
    exec_price: float,
    total_fee: float,
    filled_at: str,
    multiplier: Optional[int] = None,
    asset_class: Optional[str] = None,
    option_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    s = str(side).strip().lower()
    if s not in ("buy", "sell"):
        raise ValueError("side must be 'buy' or 'sell'")
    q = float(qty)
    px = float(exec_price)
    fee = float(total_fee)
    mult = int(multiplier if multiplier is not None else ((pos or {}).get("multiplier") or 1))
    ac = str(asset_class or (pos or {}).get("asset_class") or ("option" if mult == 100 else "equity"))
    meta = dict(option_meta if option_meta is not None else ((pos or {}).get("option_meta") or {}))
    if q <= 0 or px < 0:
        raise ValueError("qty must be > 0 and exec_price must be >= 0")

    signed_fill = q if s == "buy" else -q
    fee_per_unit = fee / q
    fill_date = str(filled_at or "")[:10]

    existing_lots: List[Dict[str, Any]] = []
    if pos:
        raw_lots = pos.get("lots")
        if isinstance(raw_lots, list) and raw_lots:
            existing_lots = [
                {
                    "qty": float(l["qty"]),
                    "price": float(l["price"]),
                    "fee_per_sh": float(l.get("fee_per_sh", 0.0)),
                    "opened_at": str(l.get("opened_at", "")),
                }
                for l in raw_lots
                if abs(float(l.get("qty", 0.0))) > 1e-9
            ]
        elif abs(float(pos.get("qty", 0.0))) > 1e-9:
            existing_lots = [
                {
                    "qty": float(pos["qty"]),
                    "price": float(pos.get("avg_cost", px)),
                    "fee_per_sh": 0.0,
                    "opened_at": str(pos.get("updated_at", "")),
                }
            ]

    remaining = signed_fill
    new_lots: List[Dict[str, Any]] = []
    realized_gross = 0.0
    entry_fee_closed = 0.0
    closed_qty = 0.0
    is_day_trade = False

    for lot in existing_lots:
        lot_qty = lot["qty"]
        if remaining == 0.0 or (lot_qty > 0) == (remaining > 0):
            new_lots.append(lot)
            continue
        match_abs = min(abs(lot_qty), abs(remaining))
        if lot_qty > 0:
            realized_gross += match_abs * (px - lot["price"]) * mult
            remaining += match_abs
            leftover = lot_qty - match_abs
        else:
            realized_gross += match_abs * (lot["price"] - px) * mult
            remaining -= match_abs
            leftover = lot_qty + match_abs
        entry_fee_closed += match_abs * lot["fee_per_sh"]
        closed_qty += match_abs
        if fill_date and str(lot.get("opened_at", ""))[:10] == fill_date:
            is_day_trade = True
        if abs(leftover) > 1e-9:
            new_lots.append({
                "qty": round(leftover, 6),
                "price": lot["price"],
                "fee_per_sh": lot["fee_per_sh"],
                "opened_at": lot["opened_at"],
            })

    if abs(remaining) > 1e-9:
        new_lots.append({
            "qty": round(remaining, 6),
            "price": round(px, 6),
            "fee_per_sh": round(fee_per_unit, 8),
            "opened_at": str(filled_at or ""),
        })

    exit_fee_closed = fee * (closed_qty / q) if closed_qty > 0 else 0.0
    realized_net = realized_gross - entry_fee_closed - exit_fee_closed
    new_qty, new_avg_cost = _recompute_position_avg_cost(new_lots)
    prev_realized = float((pos or {}).get("realized_pnl", 0.0))

    return {
        "qty": new_qty,
        "avg_cost": new_avg_cost,
        "multiplier": mult,
        "asset_class": ac,
        "option_meta": meta,
        "lots": new_lots,
        "closed_qty": round(closed_qty, 6),
        "realized_pnl_gross": round(realized_gross, 4),
        "realized_pnl_net": round(realized_net, 4),
        "cumulative_realized_pnl": round(prev_realized + realized_net, 4),
        "is_day_trade": bool(is_day_trade),
    }


def compute_margin_requirements(
    positions: List[Dict[str, Any]],
    prices_map: Dict[str, float],
    account_type: str = "margin",
    market: str = "us",
    underlying_spots: Optional[Dict[str, float]] = None,
) -> Dict[str, float]:
    acct_type = str(account_type or "margin").strip().lower()
    mkt = normalize_market(market)
    u_spots = underlying_spots or {}
    long_mv = 0.0
    short_mv = 0.0
    init_req = 0.0
    maint_req = 0.0

    # Gather equity long shares by symbol for Covered Call offset
    long_shares_by_sym: Dict[str, float] = {}
    long_opts: List[Dict[str, Any]] = []
    short_opts: List[Dict[str, Any]] = []

    for p in positions:
        qty = float(p.get("qty", 0.0))
        if abs(qty) <= 1e-9:
            continue
        sym = str(p["symbol"]).upper()
        ac = str(p.get("asset_class") or ("option" if parse_occ_option_symbol(sym) else "equity")).lower()
        mult = int(p.get("multiplier") or (100 if ac == "option" else 1))
        px = float(prices_map.get(sym, p.get("mark_price", p.get("avg_cost", 0.0))) or 0.0)
        mv = abs(qty) * px * mult

        if ac == "option":
            meta = dict(p.get("option_meta") or {})
            if not meta.get("underlying"):
                parsed = parse_occ_option_symbol(sym) or {}
                meta.update(parsed)
            entry = {
                "symbol": sym,
                "qty": qty,
                "mark": px,
                "mv": mv,
                "mult": mult,
                "underlying": str(meta.get("underlying") or "").upper(),
                "expiration": str(meta.get("expiration") or ""),
                "option_type": str(meta.get("option_type") or "call").lower(),
                "strike": float(meta.get("strike") or 0.0),
            }
            if qty > 0:
                long_mv += mv
                # US long options are 100% non-marginable
                init_req += mv
                maint_req += mv
                long_opts.append(entry)
            else:
                short_mv += mv
                short_opts.append(entry)
            continue

        if qty > 0:
            long_mv += mv
            long_shares_by_sym[sym] = long_shares_by_sym.get(sym, 0.0) + qty
            if acct_type == "cash" or mkt == "cn":
                init_req += mv
            else:
                init_req += mv * REG_T_RULES["long_initial_rate"]
                maint_req += mv * REG_T_RULES["long_maintenance_rate"]
        else:
            short_mv += mv
            if acct_type == "cash" or mkt == "cn":
                init_req += mv
                maint_req += mv
            else:
                init_req += mv * REG_T_RULES["short_initial_rate"]
                if px < REG_T_RULES["short_low_price_threshold"]:
                    per_sh_min = max(REG_T_RULES["short_low_price_min_per_share"], px)
                    maint_req += abs(qty) * per_sh_min
                else:
                    maint_req += mv * REG_T_RULES["short_maintenance_rate"]

    # Track remaining long option contracts available for vertical spread offset
    avail_long_opts = [dict(o, rem=o["qty"]) for o in long_opts]

    for so in short_opts:
        rem_short = abs(so["qty"])
        und = so["underlying"]
        spot = float(u_spots.get(und) or prices_map.get(und) or so["strike"] or 100.0)

        # 1) Covered Call offset against long underlying shares
        if so["option_type"] == "call" and und in long_shares_by_sym:
            cover_contracts = min(rem_short, int(long_shares_by_sym[und] // 100))
            if cover_contracts > 0:
                long_shares_by_sym[und] -= cover_contracts * 100
                rem_short -= cover_contracts

        # 2) Vertical Spread offset (same underlying, expiration, option_type)
        if rem_short > 1e-9:
            for lo in avail_long_opts:
                if rem_short <= 1e-9:
                    break
                if lo["rem"] <= 1e-9:
                    continue
                if lo["underlying"] == und and lo["expiration"] == so["expiration"] and lo["option_type"] == so["option_type"]:
                    match = min(rem_short, lo["rem"])
                    width = abs(so["strike"] - lo["strike"])
                    if (so["option_type"] == "call" and so["strike"] > lo["strike"]) or (
                        so["option_type"] == "put" and so["strike"] < lo["strike"]
                    ):
                        # Defined-risk debit spread: risk already capped by long leg cost
                        spread_margin = 0.0
                    else:
                        # Credit spread: cap risk at strike width
                        spread_margin = width * so["mult"] * match
                    init_req += spread_margin
                    maint_req += spread_margin
                    lo["rem"] -= match
                    rem_short -= match

        # 3) Remaining uncovered short option margin (FINRA 4210 / Cash-Secured Put)
        if rem_short > 1e-9:
            if acct_type == "cash" and so["option_type"] == "put":
                req = so["strike"] * so["mult"] * rem_short
            elif so["option_type"] == "call":
                otm = max(0.0, so["strike"] - spot)
                per_sh = so["mark"] + max(0.20 * spot - otm, 0.10 * spot)
                req = per_sh * so["mult"] * rem_short
            else:
                otm = max(0.0, spot - so["strike"])
                per_sh = so["mark"] + max(0.20 * spot - otm, 0.10 * so["strike"])
                req = per_sh * so["mult"] * rem_short
            init_req += req
            maint_req += req

    return {
        "long_mv": round(long_mv, 2),
        "short_mv": round(short_mv, 2),
        "gross_exposure": round(long_mv + short_mv, 2),
        "initial_margin_req": round(init_req, 2),
        "maintenance_margin_req": round(maint_req, 2),
    }


def enrich_positions(
    positions: List[Dict[str, Any]],
    prices_map: Dict[str, float],
    option_quotes: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], float, Dict[str, float]]:
    oq = option_quotes or {}
    out: List[Dict[str, Any]] = []
    total_unrealized = 0.0
    greeks = {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0}

    for p in positions:
        qty = float(p.get("qty", 0.0))
        if abs(qty) <= 1e-9:
            continue
        sym = str(p["symbol"]).upper()
        ac = str(p.get("asset_class") or ("option" if parse_occ_option_symbol(sym) else "equity")).lower()
        mult = int(p.get("multiplier") or (100 if ac == "option" else 1))
        avg_cost = float(p.get("avg_cost", 0.0))
        mark_price = float(prices_map.get(sym, avg_cost) or avg_cost)
        mv = qty * mark_price * mult
        unreal = (mark_price - avg_cost) * qty * mult
        cost_basis = abs(qty) * avg_cost * mult
        unreal_pct = (unreal / cost_basis * 100.0) if cost_basis > 0 else 0.0
        total_unrealized += unreal

        opt_meta = dict(p.get("option_meta") or {})
        q_info = oq.get(sym) or {}
        if ac == "option" and not opt_meta.get("expiration"):
            opt_meta.update(parse_occ_option_symbol(sym) or {})

        pos_delta = None
        pos_theta = None
        if ac == "option":
            d = float(q_info.get("delta") or 0.0)
            g = float(q_info.get("gamma") or 0.0)
            th = float(q_info.get("theta") or 0.0)
            vg = float(q_info.get("vega") or 0.0)
            pos_delta = round(d * qty * mult, 2)
            pos_theta = round(th * qty * mult, 2)
            greeks["delta"] += d * qty * mult
            greeks["gamma"] += g * qty * mult
            greeks["theta"] += th * qty * mult
            greeks["vega"] += vg * qty * mult

        out.append({
            "symbol": sym,
            "asset_class": ac,
            "multiplier": mult,
            "qty": round(qty, 6),
            "side": "long" if qty > 0 else "short",
            "avg_cost": round(avg_cost, 4),
            "mark_price": round(mark_price, 4),
            "market_value": round(mv, 2),
            "unrealized_pnl": round(unreal, 2),
            "unrealized_pnl_pct": round(unreal_pct, 2),
            "realized_pnl": round(float(p.get("realized_pnl", 0.0)), 2),
            "lots_count": len(p.get("lots") or []),
            "option_meta": opt_meta,
            "pos_delta": pos_delta,
            "pos_theta": pos_theta,
            "updated_at": str(p.get("updated_at", "")),
        })

    greeks_rounded = {k: round(v, 3) for k, v in greeks.items()}
    return out, round(total_unrealized, 2), greeks_rounded


def compute_account_summary(
    account: Dict[str, Any],
    positions: List[Dict[str, Any]],
    prices_map: Dict[str, float],
    day_trades_5d: int = 0,
    option_quotes: Optional[Dict[str, Dict[str, Any]]] = None,
    underlying_spots: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    mkt = normalize_market(account.get("market") or account.get("name") or "us")
    mcfg = MARKET_CONFIGS[mkt]
    acct_type = str(account.get("account_type", mcfg["default_account_type"])).strip().lower()
    cash = float(account.get("cash", 0.0))
    net_deposits = float(account.get("net_deposits", account.get("initial_capital", 0.0)))
    realized_pnl = float(account.get("realized_pnl", 0.0))
    total_fees = float(account.get("total_fees_paid", 0.0))
    total_interest = float(account.get("total_interest_paid", 0.0))

    mreq = compute_margin_requirements(positions, prices_map, acct_type, market=mkt, underlying_spots=underlying_spots)
    _, unrealized_pnl, port_greeks = enrich_positions(positions, prices_map, option_quotes=option_quotes)

    long_mv = mreq["long_mv"]
    short_mv = mreq["short_mv"]
    equity = round(cash + long_mv - short_mv, 2)
    init_req = mreq["initial_margin_req"]
    maint_req = mreq["maintenance_margin_req"]
    available_funds = round(equity - init_req, 2)
    excess_liquidity = round(equity - maint_req, 2)

    if acct_type == "cash" or mkt == "cn":
        buying_power = round(max(0.0, cash), 2)
        dt_buying_power = buying_power
        margin_call = False
        margin_call_deficit = 0.0
    else:
        buying_power = round(max(0.0, available_funds * REG_T_RULES["reg_t_buying_power_mult"]), 2)
        if mkt == "us" and equity >= REG_T_RULES["pdt_equity_threshold"]:
            dt_buying_power = round(max(0.0, excess_liquidity * REG_T_RULES["day_trade_buying_power_mult"]), 2)
        else:
            dt_buying_power = buying_power
        margin_call = excess_liquidity < -0.01 and (long_mv > 0 or short_mv > 0)
        margin_call_deficit = round(max(0.0, maint_req - equity), 2) if margin_call else 0.0

    gross = mreq["gross_exposure"]
    margin_ratio = round((equity / gross * 100.0), 2) if gross > 0 else 100.0
    margin_loan = round(max(0.0, -cash), 2)
    total_pnl = round(equity - net_deposits, 2)
    total_pnl_pct = round((total_pnl / net_deposits * 100.0), 2) if net_deposits > 0 else 0.0

    return {
        "market": mkt,
        "currency": mcfg["currency"],
        "currency_symbol": mcfg["symbol"],
        "account_type": acct_type,
        "cash": round(cash, 2),
        "margin_loan": margin_loan,
        "long_mv": long_mv,
        "short_mv": short_mv,
        "gross_exposure": gross,
        "equity": equity,
        "initial_capital": round(float(account.get("initial_capital", 0.0)), 2),
        "net_deposits": round(net_deposits, 2),
        "initial_margin_req": init_req,
        "maintenance_margin_req": maint_req,
        "available_funds": available_funds,
        "excess_liquidity": excess_liquidity,
        "buying_power": buying_power,
        "day_trading_buying_power": dt_buying_power,
        "margin_ratio": margin_ratio,
        "margin_call": margin_call,
        "margin_call_deficit": margin_call_deficit,
        "unrealized_pnl": unrealized_pnl,
        "realized_pnl": round(realized_pnl, 2),
        "total_pnl": total_pnl,
        "total_pnl_pct": total_pnl_pct,
        "total_fees_paid": round(total_fees, 2),
        "total_interest_paid": round(total_interest, 2),
        "portfolio_greeks": port_greeks,
        "pdt_enforced": bool(account.get("pdt_enforced", False)),
        "pdt_day_trades_5d": int(day_trades_5d),
        "pdt_restricted": bool(
            mkt == "us"
            and account.get("pdt_enforced", False)
            and acct_type == "margin"
            and equity < REG_T_RULES["pdt_equity_threshold"]
            and int(day_trades_5d) >= REG_T_RULES["pdt_max_day_trades_5d"]
        ),
    }


def _check_t_plus_1_sell(pos: Optional[Dict[str, Any]], qty: float, trade_date: str) -> Optional[str]:
    if not pos:
        return "A股账户不允许融券卖空，当前无持仓"
    lots = pos.get("lots") or []
    td = str(trade_date or "")[:10]
    if not lots:
        return None
    sellable = sum(float(l["qty"]) for l in lots if float(l["qty"]) > 0 and str(l.get("opened_at") or "")[:10] < td)
    if qty > sellable + 1e-6:
        return f"触发 A 股 T+1 限制：今日买入股份需下一交易日可卖，当前可卖 {int(max(0, sellable))} 股"
    return None


def validate_pre_trade(
    account: Dict[str, Any],
    positions: List[Dict[str, Any]],
    prices_map: Dict[str, float],
    symbol: str,
    side: str,
    qty: float,
    est_exec: Dict[str, float],
    filled_at: str,
    day_trades_5d: int = 0,
    asset_class: str = "equity",
    action: str = "",
    option_meta: Optional[Dict[str, Any]] = None,
    underlying_spots: Optional[Dict[str, float]] = None,
) -> Optional[str]:
    mkt = normalize_market(account.get("market") or account.get("name") or "us")
    acct_type = str(account.get("account_type", "margin")).strip().lower()
    cash = float(account.get("cash", 0.0))
    sym = str(symbol).upper()
    ac = str(asset_class or "equity").lower()
    mult = int(est_exec.get("multiplier") or (100 if ac == "option" else 1))
    act = str(action or "").strip().upper()
    cur_pos = next((p for p in positions if str(p["symbol"]).upper() == sym), None)
    cur_qty = float(cur_pos["qty"]) if cur_pos else 0.0
    fee_cfg = account.get("fee_config") or {}

    # Market-specific validation
    if mkt == "cn":
        if side == "buy":
            if abs(qty - round(qty)) > 1e-6 or int(round(qty)) % 100 != 0:
                return "A股买入数量必须为 100 股（1 手）的整数倍"
        else:
            if qty > cur_qty + 1e-6:
                return "A股账户不允许卖空，卖出数量不能超过当前持仓"
            if float(fee_cfg.get("t_plus_1", 1.0)) >= 0.5:
                t1_err = _check_t_plus_1_sell(cur_pos, qty, filled_at)
                if t1_err:
                    return t1_err

    if ac == "option":
        if abs(qty - round(qty)) > 1e-6:
            return "美股期权委托张数必须为正整数"
        if act == "STC" and qty > cur_qty + 1e-6:
            return f"STC 卖出平仓失败：当前多头持仓仅 {int(max(0, cur_qty))} 张"
        if act == "BTC" and qty > abs(min(0.0, cur_qty)) + 1e-6:
            return f"BTC 买入平空失败：当前空头持仓仅 {int(abs(min(0.0, cur_qty)))} 张"
        if act == "STO" and acct_type == "cash":
            parsed = option_meta or parse_occ_option_symbol(sym) or {}
            if str(parsed.get("option_type") or "").lower() == "call":
                und = str(parsed.get("underlying") or "").upper()
                und_pos = next((p for p in positions if str(p["symbol"]).upper() == und), None)
                und_qty = float(und_pos["qty"]) if und_pos else 0.0
                if und_qty < qty * 100:
                    return "现金账户卖出 Call 必须持有足够正股（备兑 Covered Call，每张 100 股）"

    fill_res = apply_fill_to_position(
        cur_pos, side, qty, est_exec["exec_price"], est_exec["total_fee"], filled_at,
        multiplier=mult, asset_class=ac, option_meta=option_meta,
    )

    if acct_type == "cash" or mkt == "cn":
        if ac != "option" and fill_res["qty"] < -1e-9:
            return "现金账户不支持做空，请切换为保证金账户 (Margin) 或减少卖出数量"
        if side == "buy" and cash + 1e-6 < (est_exec["notional"] + est_exec["total_fee"]):
            need = est_exec["notional"] + est_exec["total_fee"]
            csym = MARKET_CONFIGS[mkt]["symbol"]
            return f"现金余额不足：需要 {csym}{need:,.2f}，当前可用 {csym}{cash:,.2f}"
        if ac == "option" and side == "sell" and fill_res["qty"] < -1e-9:
            # Cash-secured put check
            post_positions = [p for p in positions if str(p["symbol"]).upper() != sym]
            post_positions.append({"symbol": sym, "asset_class": ac, "multiplier": mult, "qty": fill_res["qty"], "avg_cost": fill_res["avg_cost"], "option_meta": fill_res["option_meta"]})
            post_prices = dict(prices_map)
            post_prices.setdefault(sym, est_exec["mark_price"])
            post_req = compute_margin_requirements(post_positions, post_prices, acct_type, market=mkt, underlying_spots=underlying_spots)
            post_equity = cash + est_exec["cash_delta"] + post_req["long_mv"] - post_req["short_mv"]
            if post_equity + 1e-6 < post_req["initial_margin_req"]:
                return f"现金担保不足：需要 ${post_req['initial_margin_req']:,.2f} 担保金（Cash-Secured Put）"
        return None

    # Margin account checks
    pre_req = compute_margin_requirements(positions, prices_map, "margin", market=mkt, underlying_spots=underlying_spots)
    pre_equity = cash + pre_req["long_mv"] - pre_req["short_mv"]

    if (
        mkt == "us"
        and bool(account.get("pdt_enforced", False))
        and fill_res["is_day_trade"]
        and pre_equity < REG_T_RULES["pdt_equity_threshold"]
        and int(day_trades_5d) >= REG_T_RULES["pdt_max_day_trades_5d"]
    ):
        return (
            f"触发美股 PDT 当日交易限制：账户权益 ${pre_equity:,.2f} 低于 $25,000，"
            f"且近 5 个交易日已有 {day_trades_5d} 次日内交易"
        )

    post_positions = [p for p in positions if str(p["symbol"]).upper() != sym]
    if abs(fill_res["qty"]) > 1e-9:
        post_positions.append({
            "symbol": sym,
            "asset_class": ac,
            "multiplier": mult,
            "qty": fill_res["qty"],
            "avg_cost": fill_res["avg_cost"],
            "option_meta": fill_res["option_meta"],
        })
    post_prices = dict(prices_map)
    post_prices.setdefault(sym, est_exec["mark_price"])
    post_req = compute_margin_requirements(post_positions, post_prices, "margin", market=mkt, underlying_spots=underlying_spots)
    post_cash = cash + est_exec["cash_delta"]
    post_equity = post_cash + post_req["long_mv"] - post_req["short_mv"]

    # Always allow risk-reducing trades
    if post_req["initial_margin_req"] <= pre_req["initial_margin_req"] + 1e-6:
        return None

    if post_equity + 1e-6 < post_req["initial_margin_req"]:
        csym = MARKET_CONFIGS[mkt]["symbol"]
        return (
            f"保证金不足：交易后权益 {csym}{post_equity:,.2f} 低于所需保证金 "
            f"{csym}{post_req['initial_margin_req']:,.2f}"
        )
    return None


def validate_combo_pre_trade(
    account: Dict[str, Any],
    positions: List[Dict[str, Any]],
    prices_map: Dict[str, float],
    legs_est: List[Dict[str, Any]],
    filled_at: str,
    underlying_spots: Optional[Dict[str, float]] = None,
) -> Optional[str]:
    """Validate an atomic multi-leg US options combo against combined post-combo margin."""
    acct_type = str(account.get("account_type", "margin")).strip().lower()
    cash = float(account.get("cash", 0.0))
    sim_pos_map = {str(p["symbol"]).upper(): dict(p) for p in positions}
    total_cash_delta = 0.0
    sim_prices = dict(prices_map)

    for leg in legs_est:
        sym = str(leg["symbol"]).upper()
        cur = sim_pos_map.get(sym)
        est = leg["est"]
        res = apply_fill_to_position(
            cur, est["side"], est["qty"], est["exec_price"], est["total_fee"], filled_at,
            multiplier=est["multiplier"], asset_class=est["asset_class"], option_meta=leg.get("option_meta"),
        )
        if abs(res["qty"]) <= 1e-9:
            sim_pos_map.pop(sym, None)
        else:
            sim_pos_map[sym] = {
                "symbol": sym,
                "asset_class": est["asset_class"],
                "multiplier": est["multiplier"],
                "qty": res["qty"],
                "avg_cost": res["avg_cost"],
                "option_meta": res["option_meta"],
            }
        total_cash_delta += est["cash_delta"]
        sim_prices[sym] = est["mark_price"]

    post_positions = list(sim_pos_map.values())
    post_req = compute_margin_requirements(post_positions, sim_prices, acct_type, market="us", underlying_spots=underlying_spots)
    post_cash = cash + total_cash_delta
    post_equity = post_cash + post_req["long_mv"] - post_req["short_mv"]
    if post_cash < -0.01 and acct_type == "cash":
        return f"组合现金不足：成交后现金将为 ${post_cash:,.2f}"
    if post_equity + 1e-6 < post_req["initial_margin_req"]:
        return (
            f"组合保证金不足：成交后权益 ${post_equity:,.2f} 低于组合保证金要求 "
            f"${post_req['initial_margin_req']:,.2f}"
        )
    return None


def compute_daily_interest(
    account: Dict[str, Any],
    positions: List[Dict[str, Any]],
    prices_map: Dict[str, float],
    fee_config: Dict[str, float],
    days: int = 1,
) -> Dict[str, float]:
    d = max(0, int(days))
    mkt = normalize_market(account.get("market") or account.get("name") or "us")
    if d == 0 or str(account.get("account_type", "margin")).lower() == "cash" or mkt == "cn":
        return {"margin_interest": 0.0, "short_borrow_fee": 0.0, "total_interest": 0.0}
    cash = float(account.get("cash", 0.0))
    margin_loan = max(0.0, -cash)
    mreq = compute_margin_requirements(positions, prices_map, "margin", market=mkt)
    margin_apr = float(fee_config.get("margin_interest_apr", 0.0))
    borrow_apr = float(fee_config.get("short_borrow_apr", 0.0))
    margin_int = round(margin_loan * margin_apr * d / 360.0, 4)
    short_fee = round(mreq["short_mv"] * borrow_apr * d / 360.0, 4)
    return {
        "margin_interest": margin_int,
        "short_borrow_fee": short_fee,
        "total_interest": round(margin_int + short_fee, 4),
    }
