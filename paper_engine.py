#!/usr/bin/env python3
"""Pure-function US equity paper trading accounting engine.

Implements realistic broker fee schedules (IBKR Tiered, IBKR Fixed, Zero-Commission,
Custom), US regulatory sell-side fees (SEC Section 31 & FINRA TAF), directional
slippage, FIFO tax-lot realized PnL (including position flips), Reg T & FINRA
Rule 4210 margin accounting, PDT day-trade protection, and daily interest accrual.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

REG_T_RULES: Dict[str, Any] = {
    "long_initial_rate": 0.50,
    "long_maintenance_rate": 0.25,
    "short_initial_rate": 0.50,        # 150% proceeds total => 50% equity above short proceeds
    "short_maintenance_rate": 0.30,    # FINRA Rule 4210 for price >= $5.00
    "short_low_price_threshold": 5.00,
    "short_low_price_min_per_share": 2.50,
    "pdt_equity_threshold": 25000.0,
    "pdt_max_day_trades_5d": 3,        # 4th day trade within 5 business days triggers PDT
    "day_trade_buying_power_mult": 4.0,
    "reg_t_buying_power_mult": 2.0,
}

FEE_PRESETS: Dict[str, Dict[str, Any]] = {
    "ibkr_tiered": {
        "id": "ibkr_tiered",
        "label": "IBKR 阶梯式 (Tiered)",
        "description": "每股 $0.0035，最低 $0.35，上限成交额 1%；卖出叠加 SEC 与 FINRA TAF。",
        "commission_per_share": 0.0035,
        "min_commission": 0.35,
        "max_commission_pct": 0.01,
        "sec_fee_rate": 0.0000206,
        "finra_taf_per_share": 0.000195,
        "finra_taf_cap": 9.79,
        "slippage_bps": 1.0,
        "margin_interest_apr": 0.0683,
        "short_borrow_apr": 0.015,
    },
    "ibkr_fixed": {
        "id": "ibkr_fixed",
        "label": "IBKR 固定式 (Fixed)",
        "description": "每股 $0.005，最低 $1.00，上限成交额 1%；卖出叠加 SEC 与 FINRA TAF。",
        "commission_per_share": 0.005,
        "min_commission": 1.00,
        "max_commission_pct": 0.01,
        "sec_fee_rate": 0.0000206,
        "finra_taf_per_share": 0.000195,
        "finra_taf_cap": 9.79,
        "slippage_bps": 1.0,
        "margin_interest_apr": 0.0683,
        "short_borrow_apr": 0.015,
    },
    "zero_commission": {
        "id": "zero_commission",
        "label": "零佣金券商 (Zero-Comm)",
        "description": "佣金 $0（模拟稍宽点差滑点 2 bps）；卖出仍收取 SEC 与 FINRA TAF。",
        "commission_per_share": 0.0,
        "min_commission": 0.0,
        "max_commission_pct": 0.0,
        "sec_fee_rate": 0.0000206,
        "finra_taf_per_share": 0.000195,
        "finra_taf_cap": 9.79,
        "slippage_bps": 2.0,
        "margin_interest_apr": 0.0683,
        "short_borrow_apr": 0.015,
    },
    "custom": {
        "id": "custom",
        "label": "自定义费率 (Custom)",
        "description": "基于 IBKR 阶梯式默认参数自由调整佣金、监管费、滑点及融资/融券年化利率。",
        "commission_per_share": 0.0035,
        "min_commission": 0.35,
        "max_commission_pct": 0.01,
        "sec_fee_rate": 0.0000206,
        "finra_taf_per_share": 0.000195,
        "finra_taf_cap": 9.79,
        "slippage_bps": 1.0,
        "margin_interest_apr": 0.0683,
        "short_borrow_apr": 0.015,
    },
}

NUMERIC_FEE_BOUNDS: Dict[str, Tuple[float, float]] = {
    "commission_per_share": (0.0, 5.0),
    "min_commission": (0.0, 500.0),
    "max_commission_pct": (0.0, 0.10),
    "sec_fee_rate": (0.0, 0.01),
    "finra_taf_per_share": (0.0, 0.10),
    "finra_taf_cap": (0.0, 1000.0),
    "slippage_bps": (0.0, 500.0),
    "margin_interest_apr": (0.0, 1.0),
    "short_borrow_apr": (0.0, 1.0),
}


def public_fee_presets() -> Dict[str, Any]:
    presets_clean = {}
    for k, v in FEE_PRESETS.items():
        item = copy.deepcopy(v)
        item["description"] = item["description"].replace("\\$", "$")
        presets_clean[k] = item
    return {"presets": presets_clean, "reg_t": copy.deepcopy(REG_T_RULES)}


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


def estimate_trade_execution(side: str, qty: float, mark_price: float, fee_config: Dict[str, float]) -> Dict[str, float]:
    s = str(side).strip().lower()
    if s not in ("buy", "sell"):
        raise ValueError("side must be 'buy' or 'sell'")
    q = float(qty)
    mp = float(mark_price)
    if q <= 0:
        raise ValueError("qty must be > 0")
    if mp <= 0:
        raise ValueError("mark_price must be > 0")

    bps = float(fee_config.get("slippage_bps", 0.0))
    exec_price = mp * (1.0 + bps / 10000.0) if s == "buy" else mp * (1.0 - bps / 10000.0)
    exec_price = round(exec_price, 6)
    notional = q * exec_price
    slippage_cost = abs(exec_price - mp) * q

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
    else:
        sec_fee = 0.0
        finra_taf = 0.0

    total_fee = round(commission + sec_fee + finra_taf, 4)
    cash_delta = -(notional + total_fee) if s == "buy" else (notional - total_fee)

    return {
        "side": s,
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
) -> Dict[str, Any]:
    s = str(side).strip().lower()
    if s not in ("buy", "sell"):
        raise ValueError("side must be 'buy' or 'sell'")
    q = float(qty)
    px = float(exec_price)
    fee = float(total_fee)
    if q <= 0 or px <= 0:
        raise ValueError("qty and exec_price must be > 0")

    signed_fill = q if s == "buy" else -q
    fee_per_sh = fee / q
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
            # Closing a long lot with a sell
            realized_gross += match_abs * (px - lot["price"])
            remaining += match_abs
            leftover = lot_qty - match_abs
        else:
            # Covering a short lot with a buy
            realized_gross += match_abs * (lot["price"] - px)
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
            "fee_per_sh": round(fee_per_sh, 8),
            "opened_at": str(filled_at or ""),
        })

    exit_fee_closed = fee * (closed_qty / q) if closed_qty > 0 else 0.0
    realized_net = realized_gross - entry_fee_closed - exit_fee_closed
    new_qty, new_avg_cost = _recompute_position_avg_cost(new_lots)
    prev_realized = float((pos or {}).get("realized_pnl", 0.0))

    return {
        "qty": new_qty,
        "avg_cost": new_avg_cost,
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
) -> Dict[str, float]:
    acct_type = str(account_type or "margin").strip().lower()
    long_mv = 0.0
    short_mv = 0.0
    init_req = 0.0
    maint_req = 0.0

    for p in positions:
        qty = float(p.get("qty", 0.0))
        if abs(qty) <= 1e-9:
            continue
        sym = str(p["symbol"])
        px = float(prices_map.get(sym, p.get("mark_price", p.get("avg_cost", 0.0))) or 0.0)
        mv = abs(qty) * px
        if qty > 0:
            long_mv += mv
            if acct_type == "cash":
                init_req += mv
                maint_req += 0.0
            else:
                init_req += mv * REG_T_RULES["long_initial_rate"]
                maint_req += mv * REG_T_RULES["long_maintenance_rate"]
        else:
            short_mv += mv
            if acct_type == "cash":
                init_req += mv
                maint_req += mv
            else:
                init_req += mv * REG_T_RULES["short_initial_rate"]
                if px < REG_T_RULES["short_low_price_threshold"]:
                    per_sh_min = max(REG_T_RULES["short_low_price_min_per_share"], px)
                    maint_req += abs(qty) * per_sh_min
                else:
                    maint_req += mv * REG_T_RULES["short_maintenance_rate"]

    return {
        "long_mv": round(long_mv, 2),
        "short_mv": round(short_mv, 2),
        "gross_exposure": round(long_mv + short_mv, 2),
        "initial_margin_req": round(init_req, 2),
        "maintenance_margin_req": round(maint_req, 2),
    }


def enrich_positions(positions: List[Dict[str, Any]], prices_map: Dict[str, float]) -> Tuple[List[Dict[str, Any]], float]:
    out: List[Dict[str, Any]] = []
    total_unrealized = 0.0
    for p in positions:
        qty = float(p.get("qty", 0.0))
        if abs(qty) <= 1e-9:
            continue
        sym = str(p["symbol"])
        avg_cost = float(p.get("avg_cost", 0.0))
        mark_price = float(prices_map.get(sym, avg_cost) or avg_cost)
        mv = qty * mark_price
        unreal = (mark_price - avg_cost) * qty
        cost_basis = abs(qty) * avg_cost
        unreal_pct = (unreal / cost_basis * 100.0) if cost_basis > 0 else 0.0
        total_unrealized += unreal
        out.append({
            "symbol": sym,
            "qty": round(qty, 6),
            "side": "long" if qty > 0 else "short",
            "avg_cost": round(avg_cost, 4),
            "mark_price": round(mark_price, 4),
            "market_value": round(mv, 2),
            "unrealized_pnl": round(unreal, 2),
            "unrealized_pnl_pct": round(unreal_pct, 2),
            "realized_pnl": round(float(p.get("realized_pnl", 0.0)), 2),
            "lots_count": len(p.get("lots") or []),
            "updated_at": str(p.get("updated_at", "")),
        })
    return out, round(total_unrealized, 2)


def compute_account_summary(
    account: Dict[str, Any],
    positions: List[Dict[str, Any]],
    prices_map: Dict[str, float],
    day_trades_5d: int = 0,
) -> Dict[str, Any]:
    acct_type = str(account.get("account_type", "margin")).strip().lower()
    cash = float(account.get("cash", 0.0))
    net_deposits = float(account.get("net_deposits", account.get("initial_capital", 0.0)))
    realized_pnl = float(account.get("realized_pnl", 0.0))
    total_fees = float(account.get("total_fees_paid", 0.0))
    total_interest = float(account.get("total_interest_paid", 0.0))

    mreq = compute_margin_requirements(positions, prices_map, acct_type)
    _, unrealized_pnl = enrich_positions(positions, prices_map)

    long_mv = mreq["long_mv"]
    short_mv = mreq["short_mv"]
    equity = round(cash + long_mv - short_mv, 2)
    init_req = mreq["initial_margin_req"]
    maint_req = mreq["maintenance_margin_req"]
    available_funds = round(equity - init_req, 2)
    excess_liquidity = round(equity - maint_req, 2)

    if acct_type == "cash":
        buying_power = round(max(0.0, cash), 2)
        dt_buying_power = buying_power
        margin_call = False
        margin_call_deficit = 0.0
    else:
        buying_power = round(max(0.0, available_funds * REG_T_RULES["reg_t_buying_power_mult"]), 2)
        if equity >= REG_T_RULES["pdt_equity_threshold"]:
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
        "pdt_enforced": bool(account.get("pdt_enforced", False)),
        "pdt_day_trades_5d": int(day_trades_5d),
        "pdt_restricted": bool(
            account.get("pdt_enforced", False)
            and acct_type == "margin"
            and equity < REG_T_RULES["pdt_equity_threshold"]
            and int(day_trades_5d) >= REG_T_RULES["pdt_max_day_trades_5d"]
        ),
    }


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
) -> Optional[str]:
    acct_type = str(account.get("account_type", "margin")).strip().lower()
    cash = float(account.get("cash", 0.0))
    sym = str(symbol)

    cur_pos = next((p for p in positions if p["symbol"] == sym), None)
    fill_res = apply_fill_to_position(
        cur_pos, side, qty, est_exec["exec_price"], est_exec["total_fee"], filled_at
    )

    if acct_type == "cash":
        if fill_res["qty"] < -1e-9:
            return "现金账户 (Cash) 不允许融券做空，请切换为保证金账户 (Margin) 或减少卖出股数"
        if side == "buy" and cash + 1e-6 < (est_exec["notional"] + est_exec["total_fee"]):
            need = est_exec["notional"] + est_exec["total_fee"]
            return f"现金余额不足：需要 ${need:,.2f}，当前可用现金 ${cash:,.2f}"
        return None

    # Margin account checks
    pre_req = compute_margin_requirements(positions, prices_map, "margin")
    pre_equity = cash + pre_req["long_mv"] - pre_req["short_mv"]

    # PDT rule check (when explicitly enabled and closing same-day lot under $25k)
    if (
        bool(account.get("pdt_enforced", False))
        and fill_res["is_day_trade"]
        and pre_equity < REG_T_RULES["pdt_equity_threshold"]
        and int(day_trades_5d) >= REG_T_RULES["pdt_max_day_trades_5d"]
    ):
        return (
            f"触发美股 PDT 当日交易限制：账户权益 ${pre_equity:,.2f} 低于 $25,000，"
            f"且近 5 个交易日已有 {day_trades_5d} 次日内交易"
        )

    post_positions: List[Dict[str, Any]] = []
    for p in positions:
        if p["symbol"] == sym:
            continue
        post_positions.append(p)
    if abs(fill_res["qty"]) > 1e-9:
        post_positions.append({"symbol": sym, "qty": fill_res["qty"], "avg_cost": fill_res["avg_cost"]})

    post_prices = dict(prices_map)
    post_prices.setdefault(sym, est_exec["mark_price"])
    post_req = compute_margin_requirements(post_positions, post_prices, "margin")
    post_cash = cash + est_exec["cash_delta"]
    post_equity = post_cash + post_req["long_mv"] - post_req["short_mv"]

    # Always allow risk-reducing trades (reducing initial margin requirement)
    if post_req["initial_margin_req"] <= pre_req["initial_margin_req"] + 1e-6:
        return None

    if post_equity + 1e-6 < post_req["initial_margin_req"]:
        return (
            f"Reg T 初始保证金不足：交易后权益 ${post_equity:,.2f} 低于所需初始保证金 "
            f"${post_req['initial_margin_req']:,.2f}（请减少数量、切换资金重置或充值）"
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
    if d == 0 or str(account.get("account_type", "margin")).lower() == "cash":
        return {"margin_interest": 0.0, "short_borrow_fee": 0.0, "total_interest": 0.0}
    cash = float(account.get("cash", 0.0))
    margin_loan = max(0.0, -cash)
    mreq = compute_margin_requirements(positions, prices_map, "margin")
    margin_apr = float(fee_config.get("margin_interest_apr", 0.0))
    borrow_apr = float(fee_config.get("short_borrow_apr", 0.0))
    margin_int = round(margin_loan * margin_apr * d / 360.0, 4)
    short_fee = round(mreq["short_mv"] * borrow_apr * d / 360.0, 4)
    return {
        "margin_interest": margin_int,
        "short_borrow_fee": short_fee,
        "total_interest": round(margin_int + short_fee, 4),
    }
