#!/usr/bin/env python3
"""US equity/ETF options chain & daily change collector for Cloudflare R2 Parquet lake.

Primary source: Alpaca Options API (/v2/options/contracts + /v1beta1/options/snapshots).
Fallback source: yfinance options chain (limited expirations, local BS Greeks).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pyarrow as pa
import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s

OCC_RE = re.compile(r"^([A-Z.\-]+?)(\d{6})([CP])(\d{8})$")
SQRT_2PI = math.sqrt(2.0 * math.pi)
ET_TZ = ZoneInfo("America/New_York")

OPTION_CHAIN_SCHEMA = pa.schema(
    [
        ("dt", pa.string()),
        ("snapshot_mode", pa.string()),
        ("underlying", pa.string()),
        ("contract_symbol", pa.string()),
        ("expiration", pa.string()),
        ("dte", pa.int32()),
        ("option_type", pa.string()),
        ("strike", pa.float64()),
        ("spot", pa.float64()),
        ("bid", pa.float64()),
        ("ask", pa.float64()),
        ("bid_size", pa.int64()),
        ("ask_size", pa.int64()),
        ("mid", pa.float64()),
        ("last_price", pa.float64()),
        ("last_size", pa.int64()),
        ("close_price", pa.float64()),
        ("spread_pct", pa.float64()),
        ("volume", pa.int64()),
        ("trade_count", pa.int64()),
        ("open_interest", pa.int64()),
        ("open_interest_date", pa.string()),
        ("notional_vol", pa.float64()),
        ("iv", pa.float64()),
        ("delta", pa.float64()),
        ("gamma", pa.float64()),
        ("theta", pa.float64()),
        ("vega", pa.float64()),
        ("rho", pa.float64()),
        ("prev_oi", pa.int64()),
        ("delta_oi", pa.int64()),
        ("prev_iv", pa.float64()),
        ("delta_iv", pa.float64()),
        ("vol_oi_ratio", pa.float64()),
        ("unusual_score", pa.float64()),
        ("source", pa.string()),
    ]
)

OPTION_SUMMARY_SCHEMA = pa.schema(
    [
        ("dt", pa.string()),
        ("symbol", pa.string()),
        ("snapshot_mode", pa.string()),
        ("spot", pa.float64()),
        ("contract_count", pa.int32()),
        ("greeks_coverage_pct", pa.float64()),
        ("call_vol", pa.int64()),
        ("put_vol", pa.int64()),
        ("total_vol", pa.int64()),
        ("pc_vol_ratio", pa.float64()),
        ("call_oi", pa.int64()),
        ("put_oi", pa.int64()),
        ("total_oi", pa.int64()),
        ("pc_oi_ratio", pa.float64()),
        ("call_bid_size", pa.int64()),
        ("call_ask_size", pa.int64()),
        ("put_bid_size", pa.int64()),
        ("put_ask_size", pa.int64()),
        ("call_delta_oi", pa.int64()),
        ("put_delta_oi", pa.int64()),
        ("net_delta_oi", pa.int64()),
        ("iv_atm_30d", pa.float64()),
        ("iv_near", pa.float64()),
        ("iv_far", pa.float64()),
        ("term_slope", pa.float64()),
        ("iv_skew_25d", pa.float64()),
        ("net_gex", pa.float64()),
        ("abs_gex", pa.float64()),
        ("max_pain", pa.float64()),
        ("max_pain_dist_pct", pa.float64()),
        ("call_wall", pa.float64()),
        ("put_wall", pa.float64()),
        ("unusual_call_notional", pa.float64()),
        ("unusual_put_notional", pa.float64()),
        ("unusual_count", pa.int32()),
        ("source", pa.string()),
    ]
)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / SQRT_2PI


def bs_greeks(
    spot: float,
    strike: float,
    t_years: float,
    r: float,
    iv: float,
    opt_type: str,
) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float], Optional[float]]:
    """Pure-Python Black-Scholes Greeks (theta per calendar day, vega/rho per 1%)."""
    if spot <= 0 or strike <= 0 or t_years <= 0 or iv <= 0.001:
        return None, None, None, None, None
    try:
        sqrt_t = math.sqrt(t_years)
        d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t_years) / (iv * sqrt_t)
        d2 = d1 - iv * sqrt_t
        pdf_d1 = _norm_pdf(d1)
        disc = math.exp(-r * t_years)
        gamma = pdf_d1 / (spot * iv * sqrt_t)
        vega = (spot * pdf_d1 * sqrt_t) / 100.0
        if opt_type == "call":
            delta = _norm_cdf(d1)
            theta = (-spot * pdf_d1 * iv / (2.0 * sqrt_t) - r * strike * disc * _norm_cdf(d2)) / 365.0
            rho = (strike * t_years * disc * _norm_cdf(d2)) / 100.0
        else:
            delta = _norm_cdf(d1) - 1.0
            theta = (-spot * pdf_d1 * iv / (2.0 * sqrt_t) + r * strike * disc * _norm_cdf(-d2)) / 365.0
            rho = (-strike * t_years * disc * _norm_cdf(-d2)) / 100.0
        return (
            round(delta, 6),
            round(gamma, 6),
            round(theta, 6),
            round(vega, 6),
            round(rho, 6),
        )
    except (ValueError, OverflowError, ZeroDivisionError):
        return None, None, None, None, None


def bs_price(spot: float, strike: float, t_years: float, r: float, iv: float, opt_type: str) -> float:
    """European Black-Scholes option theoretical price."""
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t_years) / (iv * sqrt_t)
    d2 = d1 - iv * sqrt_t
    disc = math.exp(-r * t_years)
    if opt_type == "call":
        return spot * _norm_cdf(d1) - strike * disc * _norm_cdf(d2)
    return strike * disc * _norm_cdf(-d2) - spot * _norm_cdf(-d1)


def solve_bs_iv(
    market_price: float,
    spot: float,
    strike: float,
    t_years: float,
    r: float,
    opt_type: str,
) -> Optional[float]:
    """Pure-Python bisection solver for Black-Scholes implied volatility."""
    if market_price <= 0 or spot <= 0 or strike <= 0 or t_years < (1.0 / 365.0):
        return None
    intrinsic = max(0.0, spot - strike) if opt_type == "call" else max(0.0, strike - spot)
    upper = spot if opt_type == "call" else strike
    if market_price <= intrinsic + 0.01 or market_price >= upper:
        return None
    lo, hi = 0.01, 5.0
    p_lo = bs_price(spot, strike, t_years, r, lo, opt_type)
    p_hi = bs_price(spot, strike, t_years, r, hi, opt_type)
    if market_price < p_lo or market_price > p_hi:
        return None
    for _ in range(40):
        mid_iv = 0.5 * (lo + hi)
        px = bs_price(spot, strike, t_years, r, mid_iv, opt_type)
        diff = px - market_price
        if abs(diff) < 1e-5:
            return round(mid_iv, 6)
        if diff > 0:
            hi = mid_iv
        else:
            lo = mid_iv
    return round(0.5 * (lo + hi), 6)


def _sf(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        f = float(v)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except (ValueError, TypeError):
        return None


def _si(v: Any) -> int:
    f = _sf(v)
    return int(round(f)) if f is not None else 0


def _clean_json(val: Any) -> Any:
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return None
    if isinstance(val, dict):
        return {k: _clean_json(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_clean_json(v) for v in val]
    return val


def parse_occ_symbol(contract_symbol: str) -> Optional[Tuple[str, str, float]]:
    m = OCC_RE.match(str(contract_symbol).strip().upper())
    if not m:
        return None
    _root, yymmdd, cp, strike_raw = m.groups()
    try:
        exp_dt = datetime.strptime(yymmdd, "%y%m%d").strftime("%Y-%m-%d")
        opt_type = "call" if cp == "C" else "put"
        strike = int(strike_raw) / 1000.0
        return exp_dt, opt_type, strike
    except ValueError:
        return None


def _us_today_str() -> str:
    return datetime.now(ET_TZ).strftime("%Y-%m-%d")


def _dte(exp_str: str, ref_dt: date) -> int:
    try:
        return max(0, (date.fromisoformat(exp_str[:10]) - ref_dt).days)
    except ValueError:
        return 0


def _get_proxies() -> Optional[Dict[str, str]]:
    hp = (os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or os.environ.get("R2_PROXY") or "").strip()
    return {"http": hp, "https": hp} if hp else None


class AlpacaOptionsClient:
    def __init__(self, api_key: str, secret_key: str) -> None:
        self.api_key = api_key.strip()
        self.secret_key = secret_key.strip()
        self._lock = threading.Lock()
        self._trading_base = "https://paper-api.alpaca.markets" if self.api_key.upper().startswith("PK") else "https://api.alpaca.markets"
        self._alt_trading_base = "https://api.alpaca.markets" if "paper-api" in self._trading_base else "https://paper-api.alpaca.markets"
        self._trading_verified = False
        self._headers = {
            "APCA-API-KEY-ID": self.api_key,
            "APCA-API-SECRET-KEY": self.secret_key,
        }
        self._proxies = _get_proxies()

    def is_configured(self) -> bool:
        return bool(self.api_key and self.secret_key)

    def _get(self, url: str, params: Dict[str, Any], timeout: int = 20) -> Optional[requests.Response]:
        for attempt in range(4):
            try:
                resp = requests.get(url, headers=self._headers, params=params, proxies=self._proxies, timeout=timeout)
                if resp.status_code == 200:
                    return resp
                if resp.status_code == 429:
                    wait_s = 6 * (attempt + 1)
                    time.sleep(wait_s)
                    continue
                if resp.status_code >= 500 and attempt < 3:
                    time.sleep(2 * (attempt + 1))
                    continue
                return resp
            except requests.RequestException:
                if attempt < 3:
                    time.sleep(2 * (attempt + 1))
                    continue
                return None
        return None

    def fetch_contracts(self, symbol: str, exp_gte: str, exp_lte: str, max_pages: int = 12) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        page_token: Optional[str] = None
        for page_idx in range(max_pages):
            with self._lock:
                base = self._trading_base
            params: Dict[str, Any] = {
                "underlying_symbols": symbol.upper(),
                "status": "active",
                "expiration_date_gte": exp_gte,
                "expiration_date_lte": exp_lte,
                "limit": 1000,
            }
            if page_token:
                params["page_token"] = page_token
            resp = self._get(f"{base}/v2/options/contracts", params)
            if resp is not None and resp.status_code in (401, 403) and page_idx == 0 and not self._trading_verified:
                with self._lock:
                    self._trading_base, self._alt_trading_base = self._alt_trading_base, self._trading_base
                    base = self._trading_base
                resp = self._get(f"{base}/v2/options/contracts", params)
            if resp is None or resp.status_code != 200:
                if resp is not None and page_idx == 0:
                    print(f"    [Alpaca contracts] {symbol} HTTP {resp.status_code}: {resp.text[:140]}", flush=True)
                break
            with self._lock:
                self._trading_verified = True
            payload = resp.json() or {}
            contracts = payload.get("option_contracts") or []
            for c in contracts:
                csym = str(c.get("symbol", "")).strip()
                if csym:
                    out[csym] = c
            page_token = payload.get("next_page_token")
            if not page_token or not contracts:
                break
            time.sleep(0.25)
        return out

    def fetch_snapshots(self, symbol: str, exp_gte: str, exp_lte: str, max_pages: int = 12) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        page_token: Optional[str] = None
        for page_idx in range(max_pages):
            params: Dict[str, Any] = {
                "feed": "indicative",
                "expiration_date_gte": exp_gte,
                "expiration_date_lte": exp_lte,
                "limit": 1000,
            }
            if page_token:
                params["page_token"] = page_token
            resp = self._get(f"https://data.alpaca.markets/v1beta1/options/snapshots/{symbol.upper()}", params)
            if resp is None or resp.status_code != 200:
                if resp is not None and page_idx == 0:
                    print(f"    [Alpaca snapshots] {symbol} HTTP {resp.status_code}: {resp.text[:140]}", flush=True)
                break
            payload = resp.json() or {}
            snaps = payload.get("snapshots") or {}
            for csym, snap in snaps.items():
                if isinstance(snap, dict):
                    out[str(csym).strip()] = snap
            page_token = payload.get("next_page_token")
            if not page_token or not snaps:
                break
            time.sleep(0.25)
        return out


def fetch_symbol_alpaca(
    alpaca: AlpacaOptionsClient,
    symbol: str,
    target_dt: str,
    spot_hint: Optional[float],
    risk_free: float,
    max_dte: int,
    snapshot_mode: str,
) -> List[Dict[str, Any]]:
    ref_dt = date.fromisoformat(target_dt)
    exp_gte = ref_dt.strftime("%Y-%m-%d")
    exp_lte = (ref_dt + timedelta(days=max_dte)).strftime("%Y-%m-%d")

    contracts = alpaca.fetch_contracts(symbol, exp_gte, exp_lte)
    snapshots = alpaca.fetch_snapshots(symbol, exp_gte, exp_lte)
    all_syms = sorted(set(contracts.keys()) | set(snapshots.keys()))
    if not all_syms:
        return []

    raw_rows: List[Dict[str, Any]] = []
    for csym in all_syms:
        c = contracts.get(csym) or {}
        s = snapshots.get(csym) or {}
        exp = str(c.get("expiration_date") or "").strip()[:10]
        opt_type = str(c.get("type") or "").strip().lower()
        strike = _sf(c.get("strike_price"))
        if not exp or opt_type not in ("call", "put") or strike is None:
            parsed = parse_occ_symbol(csym)
            if not parsed:
                continue
            exp, opt_type, strike = parsed

        quote = s.get("latestQuote") or {}
        trade = s.get("latestTrade") or {}
        dbar = s.get("dailyBar") or {}
        greeks = s.get("greeks") or {}

        bid = _sf(quote.get("bp")) or 0.0
        ask = _sf(quote.get("ap")) or 0.0
        bid_size = _si(quote.get("bs"))
        ask_size = _si(quote.get("as"))
        mid = round((bid + ask) / 2.0, 4) if (bid > 0 and ask > 0 and ask >= bid) else (bid or ask or 0.0)
        last_price = _sf(trade.get("p")) or _sf(dbar.get("c")) or mid or 0.0
        last_size = _si(trade.get("s"))
        close_price = _sf(c.get("close_price")) or _sf(dbar.get("c")) or last_price or 0.0
        vol = _si(dbar.get("v"))
        trade_count = _si(dbar.get("n"))
        oi = _si(c.get("open_interest"))
        oi_date = str(c.get("open_interest_date") or "").strip()[:10]

        # Skip completely dead contracts with zero quote, trade, volume, and OI
        if bid <= 0 and ask <= 0 and last_price <= 0 and vol <= 0 and oi <= 0:
            continue

        spread_pct = round((ask - bid) / mid * 100.0, 2) if (mid > 0 and ask >= bid > 0) else None
        iv = _sf(s.get("impliedVolatility"))
        if iv is not None and iv <= 0:
            iv = None
        delta = _sf(greeks.get("delta"))
        gamma = _sf(greeks.get("gamma"))
        theta = _sf(greeks.get("theta"))
        vega = _sf(greeks.get("vega"))
        rho = _sf(greeks.get("rho"))

        raw_rows.append(
            {
                "dt": target_dt,
                "snapshot_mode": snapshot_mode,
                "underlying": symbol,
                "contract_symbol": csym,
                "expiration": exp,
                "dte": _dte(exp, ref_dt),
                "option_type": opt_type,
                "strike": float(strike),
                "spot": float(spot_hint) if (spot_hint and spot_hint > 0) else None,
                "bid": round(bid, 4),
                "ask": round(ask, 4),
                "bid_size": bid_size,
                "ask_size": ask_size,
                "mid": round(mid, 4),
                "last_price": round(last_price, 4),
                "last_size": last_size,
                "close_price": round(close_price, 4),
                "spread_pct": spread_pct,
                "volume": vol,
                "trade_count": trade_count,
                "open_interest": oi,
                "open_interest_date": oi_date,
                "notional_vol": round(vol * (mid or last_price) * 100.0, 2),
                "iv": round(iv, 6) if iv is not None else None,
                "delta": delta,
                "gamma": gamma,
                "theta": theta,
                "vega": vega,
                "rho": rho,
                "prev_oi": None,
                "delta_oi": None,
                "prev_iv": None,
                "delta_iv": None,
                "vol_oi_ratio": None,
                "unusual_score": 0.0,
                "source": "alpaca",
            }
        )

    # Infer spot from put-call parity if missing; solve missing IV and fill BS Greeks
    spot = spot_hint if (spot_hint and spot_hint > 0) else _infer_spot_pcp(raw_rows)
    if spot and spot > 0:
        for r in raw_rows:
            r["spot"] = round(spot, 4)
            if r["iv"] is None and r["dte"] >= 1:
                px = r["mid"] if (r["mid"] and r["mid"] > 0) else r["last_price"]
                if px and px > 0:
                    solved = solve_bs_iv(px, spot, r["strike"], r["dte"] / 365.0, risk_free, r["option_type"])
                    if solved is not None:
                        r["iv"] = solved
            if r["delta"] is None and r["iv"] is not None and r["dte"] >= 0:
                t_yrs = max(r["dte"], 0.5) / 365.0
                d, g, th, vg, rh = bs_greeks(spot, r["strike"], t_yrs, risk_free, r["iv"], r["option_type"])
                r["delta"], r["gamma"], r["theta"], r["vega"], r["rho"] = d, g, th, vg, rh
    return raw_rows


def _infer_spot_pcp(rows: List[Dict[str, Any]]) -> Optional[float]:
    by_key: Dict[Tuple[str, float], Dict[str, float]] = defaultdict(dict)
    for r in rows:
        px = r["mid"] if r["mid"] and r["mid"] > 0 else r["last_price"]
        if px and px > 0:
            by_key[(r["expiration"], r["strike"])][r["option_type"]] = px
    ests: List[Tuple[float, float]] = []
    for (_exp, strike), mp in by_key.items():
        if "call" in mp and "put" in mp:
            diff = abs(mp["call"] - mp["put"])
            ests.append((diff, strike + mp["call"] - mp["put"]))
    if not ests:
        return None
    ests.sort(key=lambda x: x[0])
    return ests[0][1] if ests[0][1] > 0 else None


def fetch_symbol_yfinance(
    symbol: str,
    target_dt: str,
    spot_hint: Optional[float],
    risk_free: float,
    max_dte: int,
    snapshot_mode: str,
) -> List[Dict[str, Any]]:
    import yfinance as yf

    ref_dt = date.fromisoformat(target_dt)
    tk = yf.Ticker(symbol)
    try:
        exps = list(tk.options or [])
    except Exception:
        return []
    eligible = [e for e in exps if _dte(e, ref_dt) <= max_dte][:8]
    if not eligible:
        return []

    rows: List[Dict[str, Any]] = []
    spot = spot_hint
    for exp in eligible:
        try:
            ch = tk.option_chain(exp)
        except Exception:
            continue
        dte_val = _dte(exp, ref_dt)
        for opt_type, df in (("call", ch.calls), ("put", ch.puts)):
            if df is None or df.empty:
                continue
            for rec in df.to_dict(orient="records"):
                bid = _sf(rec.get("bid")) or 0.0
                ask = _sf(rec.get("ask")) or 0.0
                mid = round((bid + ask) / 2.0, 4) if (bid > 0 and ask >= bid) else (bid or ask or 0.0)
                last_px = _sf(rec.get("lastPrice")) or mid or 0.0
                vol = _si(rec.get("volume"))
                oi = _si(rec.get("openInterest"))
                if bid <= 0 and ask <= 0 and last_px <= 0 and vol <= 0 and oi <= 0:
                    continue
                strike = float(rec.get("strike"))
                iv = _sf(rec.get("impliedVolatility"))
                if iv is not None and iv <= 0:
                    iv = None
                if iv is None and spot and spot > 0 and dte_val >= 1:
                    iv = solve_bs_iv(mid or last_px, spot, strike, dte_val / 365.0, risk_free, opt_type)
                spread_pct = round((ask - bid) / mid * 100.0, 2) if (mid > 0 and ask >= bid > 0) else None
                d = g = th = vg = rh = None
                if spot and spot > 0 and iv is not None:
                    d, g, th, vg, rh = bs_greeks(spot, strike, max(dte_val, 0.5) / 365.0, risk_free, iv, opt_type)
                rows.append(
                    {
                        "dt": target_dt,
                        "snapshot_mode": snapshot_mode,
                        "underlying": symbol,
                        "contract_symbol": str(rec.get("contractSymbol") or ""),
                        "expiration": exp,
                        "dte": dte_val,
                        "option_type": opt_type,
                        "strike": strike,
                        "spot": round(spot, 4) if spot else None,
                        "bid": round(bid, 4),
                        "ask": round(ask, 4),
                        "bid_size": 0,
                        "ask_size": 0,
                        "mid": round(mid, 4),
                        "last_price": round(last_px, 4),
                        "last_size": 0,
                        "close_price": round(last_px, 4),
                        "spread_pct": spread_pct,
                        "volume": vol,
                        "trade_count": 0,
                        "open_interest": oi,
                        "open_interest_date": target_dt,
                        "notional_vol": round(vol * (mid or last_px) * 100.0, 2),
                        "iv": round(iv, 6) if iv is not None else None,
                        "delta": d,
                        "gamma": g,
                        "theta": th,
                        "vega": vg,
                        "rho": rh,
                        "prev_oi": None,
                        "delta_oi": None,
                        "prev_iv": None,
                        "delta_iv": None,
                        "vol_oi_ratio": None,
                        "unusual_score": 0.0,
                        "source": "yfinance",
                    }
                )
        time.sleep(0.2)
    return rows


def enrich_changes(rows: List[Dict[str, Any]], prev_rows: Optional[List[Dict[str, Any]]]) -> None:
    """Compute ΔOI, ΔIV, Vol/OI ratio, and unusual flow score against prior snapshot."""
    prev_map: Dict[str, Dict[str, Any]] = {}
    if prev_rows:
        for pr in prev_rows:
            csym = str(pr.get("contract_symbol") or "")
            if csym:
                prev_map[csym] = pr

    for r in rows:
        vol = _si(r.get("volume"))
        oi = _si(r.get("open_interest"))
        pr = prev_map.get(r["contract_symbol"])
        if pr is not None:
            p_oi = _si(pr.get("open_interest"))
            r["prev_oi"] = p_oi
            r["delta_oi"] = oi - p_oi
            p_iv = _sf(pr.get("iv"))
            c_iv = _sf(r.get("iv"))
            r["prev_iv"] = p_iv
            r["delta_iv"] = round(c_iv - p_iv, 6) if (c_iv is not None and p_iv is not None) else None
        else:
            r["prev_oi"] = None
            r["delta_oi"] = None
            r["prev_iv"] = None
            r["delta_iv"] = None

        ratio = vol / max(oi, 1) if vol > 0 else 0.0
        r["vol_oi_ratio"] = round(ratio, 3)
        notional = float(r.get("notional_vol") or 0.0)
        d_oi_abs = abs(r["delta_oi"]) if r["delta_oi"] is not None else 0
        if vol >= 100 and notional >= 10000.0:
            eff_ratio = min(ratio, 5.0 if oi == 0 else 20.0)
            base_score = math.log10(max(notional, 1.0)) * eff_ratio + (0.002 * d_oi_abs)
            # Down-weight deep ITM stock-replacement blocks relative to directional sweeps
            delta_val = _sf(r.get("delta"))
            spot_val = _sf(r.get("spot"))
            mid_val = _sf(r.get("mid")) or _sf(r.get("last_price")) or 0.0
            if delta_val is not None:
                is_deep_itm = abs(delta_val) > 0.85
                is_lotto = abs(delta_val) < 0.08
                weight = 0.15 if is_deep_itm else (0.5 if is_lotto else 1.0)
            elif spot_val and spot_val > 0 and mid_val >= 0.35 * spot_val:
                weight = 0.15
            else:
                weight = 1.0
            r["unusual_score"] = round(base_score * weight, 3)
        else:
            r["unusual_score"] = 0.0


def merge_oi_morning(base_rows: List[Dict[str, Any]], fresh_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Update EOD chain with fresh OCC-settled OI while preserving EOD volume/IV/Greeks if morning vol is 0."""
    fresh_map = {r["contract_symbol"]: r for r in fresh_rows if r.get("contract_symbol")}
    merged: List[Dict[str, Any]] = []
    seen = set()
    for br in base_rows:
        csym = br["contract_symbol"]
        seen.add(csym)
        fr = fresh_map.get(csym)
        if fr is None:
            merged.append(dict(br))
            continue
        item = dict(br)
        item["snapshot_mode"] = "eod+oi"
        if _si(fr.get("open_interest")) > 0 or fr.get("open_interest_date"):
            item["open_interest"] = _si(fr.get("open_interest"))
            item["open_interest_date"] = fr.get("open_interest_date") or item.get("open_interest_date", "")
        if _si(item.get("volume")) == 0 and _si(fr.get("volume")) > 0:
            item["volume"] = _si(fr.get("volume"))
            item["notional_vol"] = fr.get("notional_vol", 0.0)
        if _si(fr.get("bid_size")) > 0:
            item["bid_size"] = _si(fr.get("bid_size"))
        if _si(fr.get("ask_size")) > 0:
            item["ask_size"] = _si(fr.get("ask_size"))
        if _si(fr.get("last_size")) > 0:
            item["last_size"] = _si(fr.get("last_size"))
        if _si(item.get("trade_count")) == 0 and _si(fr.get("trade_count")) > 0:
            item["trade_count"] = _si(fr.get("trade_count"))
        if item.get("iv") is None and fr.get("iv") is not None:
            item["iv"] = fr["iv"]
        if item.get("delta") is None and fr.get("delta") is not None:
            for gk in ("delta", "gamma", "theta", "vega", "rho"):
                item[gk] = fr.get(gk)
        merged.append(item)
    for csym, fr in fresh_map.items():
        if csym not in seen:
            merged.append(dict(fr))
    return merged


def _compute_max_pain(rows: List[Dict[str, Any]], target_exp: Optional[str]) -> Optional[float]:
    sub = [r for r in rows if (not target_exp or r["expiration"] == target_exp) and _si(r["open_interest"]) > 0]
    if not sub:
        return None
    strikes = sorted(set(float(r["strike"]) for r in sub))
    if not strikes:
        return None
    calls = [(float(r["strike"]), _si(r["open_interest"])) for r in sub if r["option_type"] == "call"]
    puts = [(float(r["strike"]), _si(r["open_interest"])) for r in sub if r["option_type"] == "put"]
    best_strike = strikes[0]
    best_pain = float("inf")
    for s in strikes:
        pain = sum(max(0.0, s - k) * oi for k, oi in calls) + sum(max(0.0, k - s) * oi for k, oi in puts)
        if pain < best_pain:
            best_pain = pain
            best_strike = s
    return round(best_strike, 2)


def compute_symbol_summary(rows: List[Dict[str, Any]], dt: str, symbol: str, snapshot_mode: str) -> Dict[str, Any]:
    if not rows:
        return {
            "dt": dt,
            "symbol": symbol,
            "snapshot_mode": snapshot_mode,
            "spot": None,
            "contract_count": 0,
            "greeks_coverage_pct": 0.0,
            "call_vol": 0,
            "put_vol": 0,
            "total_vol": 0,
            "pc_vol_ratio": None,
            "call_oi": 0,
            "put_oi": 0,
            "total_oi": 0,
            "pc_oi_ratio": None,
            "call_bid_size": 0,
            "call_ask_size": 0,
            "put_bid_size": 0,
            "put_ask_size": 0,
            "call_delta_oi": 0,
            "put_delta_oi": 0,
            "net_delta_oi": 0,
            "iv_atm_30d": None,
            "iv_near": None,
            "iv_far": None,
            "term_slope": None,
            "iv_skew_25d": None,
            "net_gex": 0.0,
            "abs_gex": 0.0,
            "max_pain": None,
            "max_pain_dist_pct": None,
            "call_wall": None,
            "put_wall": None,
            "unusual_call_notional": 0.0,
            "unusual_put_notional": 0.0,
            "unusual_count": 0,
            "source": "none",
        }

    spot = next((float(r["spot"]) for r in rows if r.get("spot") and float(r["spot"]) > 0), None)
    call_rows = [r for r in rows if r["option_type"] == "call"]
    put_rows = [r for r in rows if r["option_type"] == "put"]
    call_vol = sum(_si(r["volume"]) for r in call_rows)
    put_vol = sum(_si(r["volume"]) for r in put_rows)
    call_oi = sum(_si(r["open_interest"]) for r in call_rows)
    put_oi = sum(_si(r["open_interest"]) for r in put_rows)
    call_bid_size = sum(_si(r.get("bid_size")) for r in call_rows)
    call_ask_size = sum(_si(r.get("ask_size")) for r in call_rows)
    put_bid_size = sum(_si(r.get("bid_size")) for r in put_rows)
    put_ask_size = sum(_si(r.get("ask_size")) for r in put_rows)
    call_d_oi = sum(_si(r["delta_oi"]) for r in call_rows if r.get("delta_oi") is not None)
    put_d_oi = sum(_si(r["delta_oi"]) for r in put_rows if r.get("delta_oi") is not None)

    greeks_ok = sum(1 for r in rows if r.get("delta") is not None and r.get("gamma") is not None)
    greeks_cov = round(greeks_ok / len(rows) * 100.0, 1)

    # GEX: dealer net gamma exposure in $ per 1% spot move (call +OI, put -OI convention)
    net_gex = 0.0
    abs_gex = 0.0
    if spot and spot > 0:
        for r in rows:
            g = _sf(r.get("gamma"))
            oi = _si(r.get("open_interest"))
            if g is not None and oi > 0:
                val = oi * 100.0 * g * (spot * spot) * 0.01
                abs_gex += val
                net_gex += val if r["option_type"] == "call" else -val

    # Call/Put Walls (highest OI strike)
    call_oi_by_k: Dict[float, int] = defaultdict(int)
    put_oi_by_k: Dict[float, int] = defaultdict(int)
    for r in call_rows:
        call_oi_by_k[float(r["strike"])] += _si(r["open_interest"])
    for r in put_rows:
        put_oi_by_k[float(r["strike"])] += _si(r["open_interest"])
    call_wall = max(call_oi_by_k.items(), key=lambda x: x[1])[0] if call_oi_by_k else None
    put_wall = max(put_oi_by_k.items(), key=lambda x: x[1])[0] if put_oi_by_k else None

    # Expiries for ATM IV, Term Slope, 25D Skew, Max Pain
    exps = sorted(set(r["expiration"] for r in rows))
    exp_dte = {e: min(int(r["dte"]) for r in rows if r["expiration"] == e) for e in exps}

    def atm_iv_for_exp(target_e: str) -> Optional[float]:
        cands = [r for r in rows if r["expiration"] == target_e and r.get("iv") is not None and spot]
        if not cands:
            return None
        cands.sort(key=lambda r: abs(float(r["strike"]) - float(spot)))
        ivs = [float(r["iv"]) for r in cands[:4]]
        return round(sum(ivs) / len(ivs) * 100.0, 2) if ivs else None

    exp_30 = min(exps, key=lambda e: abs(exp_dte[e] - 30)) if exps else None
    exp_near = min([e for e in exps if exp_dte[e] >= 3] or exps, key=lambda e: exp_dte[e]) if exps else None
    exp_far = min([e for e in exps if exp_dte[e] >= 45] or exps, key=lambda e: abs(exp_dte[e] - 90)) if exps else None

    iv_atm_30d = atm_iv_for_exp(exp_30) if exp_30 else None
    iv_near = atm_iv_for_exp(exp_near) if exp_near else None
    iv_far = atm_iv_for_exp(exp_far) if exp_far else None
    term_slope = round(iv_far - iv_near, 2) if (iv_far is not None and iv_near is not None) else None

    # 25D Skew on ~30D expiry (put25 IV - call25 IV)
    iv_skew_25d = None
    if exp_30:
        c25 = [r for r in call_rows if r["expiration"] == exp_30 and r.get("delta") is not None and r.get("iv") is not None]
        p25 = [r for r in put_rows if r["expiration"] == exp_30 and r.get("delta") is not None and r.get("iv") is not None]
        if c25 and p25:
            best_c = min(c25, key=lambda r: abs(float(r["delta"]) - 0.25))
            best_p = min(p25, key=lambda r: abs(abs(float(r["delta"])) - 0.25))
            iv_skew_25d = round((float(best_p["iv"]) - float(best_c["iv"])) * 100.0, 2)

    mp_exp = min([e for e in exps if exp_dte[e] >= 1] or exps, key=lambda e: exp_dte[e]) if exps else None
    max_pain = _compute_max_pain(rows, mp_exp)
    mp_dist = round((max_pain / spot - 1.0) * 100.0, 2) if (max_pain is not None and spot and spot > 0) else None

    unusual_calls = [r for r in call_rows if float(r.get("unusual_score") or 0) > 0]
    unusual_puts = [r for r in put_rows if float(r.get("unusual_score") or 0) > 0]

    return {
        "dt": dt,
        "symbol": symbol,
        "snapshot_mode": snapshot_mode,
        "spot": round(spot, 4) if spot is not None else None,
        "contract_count": len(rows),
        "greeks_coverage_pct": greeks_cov,
        "call_vol": call_vol,
        "put_vol": put_vol,
        "total_vol": call_vol + put_vol,
        "pc_vol_ratio": round(put_vol / call_vol, 3) if call_vol > 0 else None,
        "call_oi": call_oi,
        "put_oi": put_oi,
        "total_oi": call_oi + put_oi,
        "pc_oi_ratio": round(put_oi / call_oi, 3) if call_oi > 0 else None,
        "call_bid_size": call_bid_size,
        "call_ask_size": call_ask_size,
        "put_bid_size": put_bid_size,
        "put_ask_size": put_ask_size,
        "call_delta_oi": call_d_oi,
        "put_delta_oi": put_d_oi,
        "net_delta_oi": call_d_oi - put_d_oi,
        "iv_atm_30d": iv_atm_30d,
        "iv_near": iv_near,
        "iv_far": iv_far,
        "term_slope": term_slope,
        "iv_skew_25d": iv_skew_25d,
        "net_gex": round(net_gex, 2),
        "abs_gex": round(abs_gex, 2),
        "max_pain": max_pain,
        "max_pain_dist_pct": mp_dist,
        "call_wall": call_wall,
        "put_wall": put_wall,
        "unusual_call_notional": round(sum(float(r.get("notional_vol") or 0) for r in unusual_calls), 2),
        "unusual_put_notional": round(sum(float(r.get("notional_vol") or 0) for r in unusual_puts), 2),
        "unusual_count": len(unusual_calls) + len(unusual_puts),
        "source": rows[0].get("source", "alpaca"),
    }


def rows_to_chain_table(rows: List[Dict[str, Any]]) -> pa.Table:
    cols = {}
    for field in OPTION_CHAIN_SCHEMA:
        name = field.name
        cols[name] = pa.array([r.get(name) for r in rows], type=field.type)
    return pa.table(cols, schema=OPTION_CHAIN_SCHEMA)


def rows_to_summary_table(rows: List[Dict[str, Any]]) -> pa.Table:
    int_defaults = {
        "contract_count", "call_vol", "put_vol", "total_vol",
        "call_oi", "put_oi", "total_oi",
        "call_bid_size", "call_ask_size", "put_bid_size", "put_ask_size",
        "call_delta_oi", "put_delta_oi", "net_delta_oi", "unusual_count",
    }
    cols = {}
    for field in OPTION_SUMMARY_SCHEMA:
        name = field.name
        if name in int_defaults:
            cols[name] = pa.array([_si(r.get(name)) for r in rows], type=field.type)
        else:
            cols[name] = pa.array([r.get(name) for r in rows], type=field.type)
    return pa.table(cols, schema=OPTION_SUMMARY_SCHEMA)


def _discover_chain_dates(client: r2s.R2LakeClient) -> List[str]:
    keys = client.list_keys("options/chains/")
    dates = set()
    for k in keys:
        parts = k.split("/")
        for p in parts:
            if p.startswith("dt=") and len(p) == 13:
                dates.add(p[3:])
    return sorted(dates)


def _load_risk_free_rate(client: r2s.R2LakeClient) -> float:
    macro, _ = client.get_json("macro/latest_macro.json")
    if isinstance(macro, dict):
        dgs3 = ((macro.get("series") or {}).get("DGS3MO") or {}).get("latest_value")
        if dgs3 is not None and 0 <= float(dgs3) <= 20:
            return float(dgs3) / 100.0
    return 0.045


def sync_options(
    base_dir: str = SCRIPT_DIR,
    mode: str = "eod",
    symbols_override: Optional[List[str]] = None,
    max_dte: int = 180,
    max_workers: int = 3,
    dry_run: bool = False,
) -> Dict[str, Any]:
    r2s.load_dotenv_file(os.path.join(base_dir, ".env"))
    client = r2s.R2LakeClient()
    if not dry_run and not client.is_configured():
        raise RuntimeError("R2 credentials missing; configure .env or environment variables.")

    api_key = os.environ.get("ALPACA_API_KEY") or os.environ.get("APCA_API_KEY_ID") or ""
    secret_key = os.environ.get("ALPACA_SECRET_KEY") or os.environ.get("APCA_API_SECRET_KEY") or ""
    alpaca = AlpacaOptionsClient(api_key, secret_key)

    wl, _ = client.get_json("meta/watch_list.json", os.path.join(base_dir, "watch_list.json"))
    if symbols_override:
        targets = [s.strip().upper() for s in symbols_override if s.strip()]
    else:
        targets = list(dict.fromkeys(list((wl or {}).get("stocks", [])) + list((wl or {}).get("etfs", []))))

    available_dates = _discover_chain_dates(client) if client.is_configured() else []
    today_et = _us_today_str()
    if mode == "oi_morning" and available_dates:
        save_dt = available_dates[-1]
        prev_dates = [d for d in available_dates if d < save_dt]
        prev_dt = prev_dates[-1] if prev_dates else None
    else:
        save_dt = today_et
        prev_dates = [d for d in available_dates if d < save_dt]
        prev_dt = prev_dates[-1] if prev_dates else None

    risk_free = _load_risk_free_rate(client) if client.is_configured() else 0.045
    data_dir = os.path.join(base_dir, "data")
    print(
        f"[Options Sync] mode={mode} save_dt={save_dt} prev_dt={prev_dt} targets={len(targets)} "
        f"alpaca={alpaca.is_configured()} rf={risk_free:.4f} max_dte={max_dte}",
        flush=True,
    )

    def _process_one(sym: str) -> Tuple[str, Optional[Dict[str, Any]], List[Dict[str, Any]], str]:
        bars, _ = client.get_bars(sym, tf="1d", local_data_dir=data_dir)
        spot_hint = float(bars[-1]["close"]) if bars else None
        rows: List[Dict[str, Any]] = []
        if alpaca.is_configured():
            rows = fetch_symbol_alpaca(alpaca, sym, save_dt, spot_hint, risk_free, max_dte, mode)
        if not rows:
            rows = fetch_symbol_yfinance(sym, save_dt, spot_hint, risk_free, max_dte, mode)
        if not rows:
            return sym, None, [], "no_data"

        if mode == "oi_morning" and client.is_configured() and save_dt in available_dates:
            existing_rows, _ = client.get_parquet_rows(f"options/chains/dt={save_dt}/{sym}.parquet", use_cache=False)
            if existing_rows:
                rows = merge_oi_morning(existing_rows, rows)

        prev_rows: List[Dict[str, Any]] = []
        if prev_dt and client.is_configured():
            prev_rows, _ = client.get_parquet_rows(f"options/chains/dt={prev_dt}/{sym}.parquet", use_cache=False)
        enrich_changes(rows, prev_rows)

        actual_mode = rows[0].get("snapshot_mode", mode)
        summary = compute_symbol_summary(rows, save_dt, sym, actual_mode)

        if not dry_run:
            client.put_parquet_table(f"options/chains/dt={save_dt}/{sym}.parquet", rows_to_chain_table(rows))
            sum_key = f"options/summary/{sym}.parquet"
            hist_rows, _ = client.get_parquet_rows(sum_key, use_cache=False)
            hist_rows = [hr for hr in hist_rows if str(hr.get("dt")) != save_dt]
            hist_rows.append(summary)
            hist_rows.sort(key=lambda hr: str(hr.get("dt")))
            client.put_parquet_table(sum_key, rows_to_summary_table(hist_rows))

        unusual = [r for r in rows if float(r.get("unusual_score") or 0) > 0]
        unusual.sort(key=lambda r: float(r.get("unusual_score") or 0), reverse=True)
        return sym, summary, unusual[:25], "ok"

    summaries: Dict[str, Dict[str, Any]] = {}
    all_unusual: List[Dict[str, Any]] = []
    failed: List[str] = []
    total_contracts = 0
    greeks_covs: List[float] = []

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(_process_one, s): s for s in targets}
        for idx, fut in enumerate(as_completed(futs), 1):
            sym = futs[fut]
            try:
                _s, summary, unusual, status = fut.result()
                if status == "ok" and summary is not None:
                    summaries[sym] = summary
                    all_unusual.extend(unusual)
                    total_contracts += int(summary["contract_count"])
                    greeks_covs.append(float(summary["greeks_coverage_pct"]))
                    print(
                        f"  [{idx}/{len(targets)}] {sym}: {summary['contract_count']} contracts "
                        f"(greeks {summary['greeks_coverage_pct']}%, src={summary['source']}, iv30={summary['iv_atm_30d']})",
                        flush=True,
                    )
                else:
                    failed.append(sym)
                    print(f"  [{idx}/{len(targets)}] {sym}: FAILED ({status})", flush=True)
            except Exception as exc:
                failed.append(sym)
                print(f"  [{idx}/{len(targets)}] {sym}: ERR {type(exc).__name__}: {exc}", flush=True)

    all_unusual.sort(key=lambda r: float(r.get("unusual_score") or 0), reverse=True)
    top_flow = all_unusual[:500]

    # Merge into existing latest_summary.json if running partial symbol override
    prev_latest = {}
    if symbols_override and client.is_configured():
        prev_latest, _ = client.get_json("options/latest_summary.json")
        if not isinstance(prev_latest, dict):
            prev_latest = {}
    merged_symbols = dict((prev_latest.get("symbols") or {})) if symbols_override else {}
    merged_symbols.update(summaries)

    all_dates = sorted(set(available_dates) | {save_dt})
    latest_doc = _clean_json(
        {
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "latest_dt": save_dt,
            "prev_dt": prev_dt,
            "snapshot_mode": mode,
            "total_symbols": len(targets),
            "succeeded": len(summaries),
            "failed": failed,
            "total_contracts": total_contracts,
            "avg_greeks_coverage_pct": round(sum(greeks_covs) / len(greeks_covs), 1) if greeks_covs else 0.0,
            "available_dates": all_dates,
            "symbols": merged_symbols,
            "top_flow": top_flow[:50],
        }
    )

    if not dry_run:
        if top_flow:
            client.put_parquet_table(f"options/flow/dt={save_dt}.parquet", rows_to_chain_table(top_flow))
        raw_json = json.dumps(latest_doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
        client.put_bytes("options/latest_summary.json", raw_json, content_type="application/json; charset=utf-8")

    print(
        f"[Options Sync Done] succeeded={len(summaries)}/{len(targets)} contracts={total_contracts} "
        f"flow={len(top_flow)} failed={len(failed)}",
        flush=True,
    )
    return latest_doc


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch US options chains & daily changes to R2 Parquet lake.")
    parser.add_argument("--base-dir", default=SCRIPT_DIR)
    parser.add_argument("--mode", choices=("eod", "oi_morning"), default="eod")
    parser.add_argument("--symbols", default="", help="Comma-separated symbol subset")
    parser.add_argument("--max-dte", type=int, default=180)
    parser.add_argument("--max-workers", type=int, default=3)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    sym_list = [s.strip() for s in args.symbols.split(",") if s.strip()] if args.symbols else None
    sync_options(
        base_dir=args.base_dir,
        mode=args.mode,
        symbols_override=sym_list,
        max_dte=args.max_dte,
        max_workers=args.max_workers,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
