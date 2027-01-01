#!/usr/bin/env python3
"""SEC EDGAR Point-in-Time XBRL financials + Alpaca Corporate Actions collector.

Every financial record is strictly indexed by `filed_date` (when it became public)
so downstream regressions can join with ZERO look-ahead bias.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import pyarrow as pa
import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s

def _sec_headers() -> Dict[str, str]:
    ua = os.environ.get("SEC_USER_AGENT", "").strip() or "StockDataSaveQuantResearch quant@stockdatasave.app"
    return {
        "User-Agent": ua,
        "Accept": "application/json",
        "Accept-Encoding": "gzip, deflate",
    }

MIN_FILED_DATE = "2018-01-01"
ALLOWED_FORMS = {"10-Q", "10-K", "20-F", "6-K", "10-Q/A", "10-K/A", "20-F/A"}

# Priority-ordered XBRL tags across US-GAAP and IFRS namespaces
FIELD_TAGS: Dict[str, List[Tuple[str, str, str]]] = {
    "revenue": [
        ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax", "USD"),
        ("us-gaap", "Revenues", "USD"),
        ("us-gaap", "SalesRevenueNet", "USD"),
        ("us-gaap", "RevenueFromContractWithCustomerIncludingAssessedTax", "USD"),
        ("ifrs-full", "Revenue", "USD"),
        ("ifrs-full", "Revenue", "CNY"),
        ("ifrs-full", "Revenue", "EUR"),
        ("ifrs-full", "Revenue", "TWD"),
        ("ifrs-full", "Revenue", "DKK"),
    ],
    "net_income": [
        ("us-gaap", "NetIncomeLoss", "USD"),
        ("us-gaap", "ProfitLoss", "USD"),
        ("ifrs-full", "ProfitLoss", "USD"),
        ("ifrs-full", "ProfitLossAttributableToOwnersOfParent", "USD"),
        ("ifrs-full", "ProfitLoss", "CNY"),
        ("ifrs-full", "ProfitLoss", "EUR"),
        ("ifrs-full", "ProfitLoss", "TWD"),
        ("ifrs-full", "ProfitLoss", "DKK"),
    ],
    "operating_income": [
        ("us-gaap", "OperatingIncomeLoss", "USD"),
        ("ifrs-full", "ProfitLossFromOperatingActivities", "USD"),
        ("ifrs-full", "ProfitLossFromOperatingActivities", "CNY"),
        ("ifrs-full", "ProfitLossFromOperatingActivities", "EUR"),
        ("ifrs-full", "ProfitLossFromOperatingActivities", "TWD"),
        ("ifrs-full", "ProfitLossFromOperatingActivities", "DKK"),
    ],
    "operating_cash_flow": [
        ("us-gaap", "NetCashProvidedByUsedInOperatingActivities", "USD"),
        ("ifrs-full", "CashFlowsFromUsedInOperatingActivities", "USD"),
        ("ifrs-full", "CashFlowsFromUsedInOperatingActivities", "CNY"),
        ("ifrs-full", "CashFlowsFromUsedInOperatingActivities", "EUR"),
        ("ifrs-full", "CashFlowsFromUsedInOperatingActivities", "TWD"),
        ("ifrs-full", "CashFlowsFromUsedInOperatingActivities", "DKK"),
    ],
    "eps_diluted": [
        ("us-gaap", "EarningsPerShareDiluted", "USD/shares"),
        ("us-gaap", "EarningsPerShareBasic", "USD/shares"),
        ("ifrs-full", "DilutedEarningsLossPerShare", "USD/shares"),
        ("ifrs-full", "BasicEarningsLossPerShare", "USD/shares"),
        ("ifrs-full", "DilutedEarningsLossPerShare", "CNY/shares"),
        ("ifrs-full", "DilutedEarningsLossPerShare", "EUR/shares"),
        ("ifrs-full", "DilutedEarningsLossPerShare", "TWD/shares"),
        ("ifrs-full", "DilutedEarningsLossPerShare", "DKK/shares"),
    ],
    "total_assets": [
        ("us-gaap", "Assets", "USD"),
        ("ifrs-full", "Assets", "USD"),
        ("ifrs-full", "Assets", "CNY"),
        ("ifrs-full", "Assets", "EUR"),
        ("ifrs-full", "Assets", "TWD"),
        ("ifrs-full", "Assets", "DKK"),
    ],
    "total_liabilities": [
        ("us-gaap", "Liabilities", "USD"),
        ("ifrs-full", "Liabilities", "USD"),
        ("ifrs-full", "Liabilities", "CNY"),
        ("ifrs-full", "Liabilities", "EUR"),
        ("ifrs-full", "Liabilities", "TWD"),
        ("ifrs-full", "Liabilities", "DKK"),
    ],
    "stockholders_equity": [
        ("us-gaap", "StockholdersEquity", "USD"),
        ("us-gaap", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "USD"),
        ("ifrs-full", "Equity", "USD"),
        ("ifrs-full", "Equity", "CNY"),
        ("ifrs-full", "Equity", "EUR"),
        ("ifrs-full", "Equity", "TWD"),
        ("ifrs-full", "Equity", "DKK"),
    ],
    "cash_and_equiv": [
        ("us-gaap", "CashAndCashEquivalentsAtCarryingValue", "USD"),
        ("ifrs-full", "CashAndCashEquivalents", "USD"),
        ("ifrs-full", "CashAndCashEquivalents", "CNY"),
        ("ifrs-full", "CashAndCashEquivalents", "EUR"),
        ("ifrs-full", "CashAndCashEquivalents", "TWD"),
        ("ifrs-full", "CashAndCashEquivalents", "DKK"),
    ],
    "shares_diluted": [
        ("us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding", "shares"),
        ("us-gaap", "CommonStockSharesOutstanding", "shares"),
        ("ifrs-full", "WeightedAverageShares", "shares"),
        ("dei", "EntityCommonStockSharesOutstanding", "shares"),
    ],
}

FLOW_FIELDS = {"revenue", "net_income", "operating_income", "operating_cash_flow", "eps_diluted"}

PIT_FINANCIALS_SCHEMA = pa.schema(
    [
        ("symbol", pa.string()),
        ("cik", pa.string()),
        ("filed_date", pa.string()),
        ("period_end", pa.string()),
        ("form", pa.string()),
        ("fiscal_year", pa.int32()),
        ("fiscal_period", pa.string()),
        ("currency", pa.string()),
        ("revenue", pa.float64()),
        ("net_income", pa.float64()),
        ("operating_income", pa.float64()),
        ("operating_cash_flow", pa.float64()),
        ("eps_diluted", pa.float64()),
        ("total_assets", pa.float64()),
        ("total_liabilities", pa.float64()),
        ("stockholders_equity", pa.float64()),
        ("cash_and_equiv", pa.float64()),
        ("shares_diluted", pa.float64()),
        ("net_margin_pct", pa.float64()),
        ("debt_to_equity", pa.float64()),
        ("rev_yoy_pct", pa.float64()),
        ("eps_yoy_pct", pa.float64()),
    ]
)

CORP_ACTION_SCHEMA = pa.schema(
    [
        ("symbol", pa.string()),
        ("action_type", pa.string()),
        ("ex_date", pa.string()),
        ("payable_date", pa.string()),
        ("cash_amount", pa.float64()),
        ("split_ratio", pa.float64()),
        ("raw_id", pa.string()),
    ]
)


def _sf(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except (ValueError, TypeError):
        return None


def _clean_json(val: Any) -> Any:
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return None
    if isinstance(val, dict):
        return {k: _clean_json(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_clean_json(v) for v in val]
    return val


def _get_proxies() -> Optional[Dict[str, str]]:
    hp = (os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or os.environ.get("R2_PROXY") or "").strip()
    return {"http": hp, "https": hp} if hp else None


def _http_get_json(url: str, headers: Dict[str, str], params: Optional[Dict[str, Any]] = None, timeout: int = 25) -> Optional[Any]:
    proxies = _get_proxies()
    for attempt in range(3):
        try:
            r = requests.get(url, headers=headers, params=params, proxies=proxies, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 500, 502, 503, 504):
                print(f"    [HTTP {r.status_code}] {url} retry {attempt+1}/3", flush=True)
                time.sleep(2.0 * (attempt + 1))
                continue
            print(f"    [HTTP {r.status_code}] {url}: {r.text[:200]}", flush=True)
            return None
        except requests.RequestException as exc:
            print(f"    [REQ ERR] {url}: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
            time.sleep(2.0 * (attempt + 1))
    return None


def load_cik_map() -> Dict[str, str]:
    data = _http_get_json("https://www.sec.gov/files/company_tickers.json", _sec_headers(), timeout=25)
    out: Dict[str, str] = {}
    if isinstance(data, dict):
        for rec in data.values():
            tk = str(rec.get("ticker", "")).strip().upper()
            cik = rec.get("cik_str")
            if tk and cik is not None:
                cik_pad = str(int(cik)).zfill(10)
                out[tk] = cik_pad
                out[tk.replace("-", ".")] = cik_pad
                out[tk.replace(".", "-")] = cik_pad
    return out


def _duration_days(start_s: Optional[str], end_s: Optional[str]) -> Optional[int]:
    if not start_s or not end_s:
        return None
    try:
        d0 = datetime.strptime(start_s[:10], "%Y-%m-%d")
        d1 = datetime.strptime(end_s[:10], "%Y-%m-%d")
        return (d1 - d0).days
    except ValueError:
        return None


def extract_pit_rows(symbol: str, cik: str, facts_json: Dict[str, Any]) -> List[Dict[str, Any]]:
    facts = (facts_json or {}).get("facts") or {}
    # Keyed by (filed_date, period_end, form, fiscal_period)
    grouped: Dict[Tuple[str, str, str, str], Dict[str, Any]] = {}
    field_priorities: Dict[Tuple[Tuple[str, str, str, str], str], Tuple[int, int]] = {}

    for field, tag_list in FIELD_TAGS.items():
        for prio, (ns, tag, unit) in enumerate(tag_list):
            ns_dict = facts.get(ns) or {}
            tag_obj = ns_dict.get(tag)
            if not isinstance(tag_obj, dict):
                continue
            units = tag_obj.get("units") or {}
            entries = units.get(unit)
            if not isinstance(entries, list):
                continue
            curr_label = unit.split("/")[0] if field not in ("shares_diluted",) else ""
            for e in entries:
                form = str(e.get("form") or "").strip().upper()
                if form not in ALLOWED_FORMS:
                    continue
                filed = str(e.get("filed") or "").strip()[:10]
                end = str(e.get("end") or "").strip()[:10]
                if not filed or not end or filed < MIN_FILED_DATE:
                    continue
                fp = str(e.get("fp") or "").strip().upper() or "FY"
                fy_raw = e.get("fy")
                try:
                    fy = int(fy_raw) if fy_raw is not None else int(end[:4])
                except (ValueError, TypeError):
                    fy = int(end[:4])
                val = _sf(e.get("val"))
                if val is None:
                    continue

                # Prefer true quarterly (~90d) for 10-Q/6-K flow items and annual (~365d) for 10-K/20-F
                dur = _duration_days(e.get("start"), end)
                dur_rank = 0
                if field in FLOW_FIELDS and dur is not None:
                    if form.startswith("10-K") or form.startswith("20-F"):
                        dur_rank = 0 if 300 <= dur <= 400 else 2
                    else:
                        dur_rank = 0 if 70 <= dur <= 110 else (1 if 150 <= dur <= 200 else 2)

                key = (filed, end, form.replace("/A", ""), fp)
                rk = (dur_rank, prio)
                prev_rk = field_priorities.get((key, field))
                if prev_rk is not None and rk >= prev_rk:
                    continue
                field_priorities[(key, field)] = rk
                rec = grouped.setdefault(
                    key,
                    {
                        "symbol": symbol,
                        "cik": cik,
                        "filed_date": filed,
                        "period_end": end,
                        "form": form.replace("/A", ""),
                        "fiscal_year": fy,
                        "fiscal_period": fp,
                        "currency": curr_label or "USD",
                    },
                )
                rec[field] = val
                if curr_label and field in ("revenue", "net_income"):
                    rec["currency"] = curr_label

    # Keep only rows that have at least one core financial metric
    core = ("revenue", "net_income", "eps_diluted", "total_assets")
    rows = [r for r in grouped.values() if any(r.get(k) is not None for k in core)]
    rows.sort(key=lambda r: (r["filed_date"], r["period_end"]))

    # Compute causal derived ratios & YoY growth (strictly referencing prior filings with filed_date <= curr.filed_date)
    seen_by_fy_fp: Dict[Tuple[int, str], Dict[str, Any]] = {}
    for r in rows:
        rev = _sf(r.get("revenue"))
        ni = _sf(r.get("net_income"))
        eps = _sf(r.get("eps_diluted"))
        liab = _sf(r.get("total_liabilities"))
        eq = _sf(r.get("stockholders_equity"))

        r["net_margin_pct"] = round(ni / rev * 100.0, 2) if (ni is not None and rev and rev > 0) else None
        r["debt_to_equity"] = round(liab / eq, 3) if (liab is not None and eq and eq != 0) else None

        prior = seen_by_fy_fp.get((int(r["fiscal_year"]) - 1, r["fiscal_period"]))
        rev_yoy = None
        eps_yoy = None
        if prior:
            p_rev = _sf(prior.get("revenue"))
            p_eps = _sf(prior.get("eps_diluted"))
            if rev is not None and p_rev and p_rev > 0:
                rev_yoy = round((rev / p_rev - 1.0) * 100.0, 2)
            if eps is not None and p_eps and abs(p_eps) > 0.01:
                eps_yoy = round((eps - p_eps) / abs(p_eps) * 100.0, 2)
        r["rev_yoy_pct"] = rev_yoy
        r["eps_yoy_pct"] = eps_yoy

        # Ensure all schema keys exist
        for field in PIT_FINANCIALS_SCHEMA:
            r.setdefault(field.name, None)

        seen_by_fy_fp[(int(r["fiscal_year"]), r["fiscal_period"])] = r

    return rows


def fetch_corporate_actions(symbols: List[str]) -> List[Dict[str, Any]]:
    api_key = os.environ.get("ALPACA_API_KEY") or os.environ.get("APCA_API_KEY_ID") or ""
    secret_key = os.environ.get("ALPACA_SECRET_KEY") or os.environ.get("APCA_API_SECRET_KEY") or ""
    if not api_key or not secret_key:
        return []
    headers = {"APCA-API-KEY-ID": api_key.strip(), "APCA-API-SECRET-KEY": secret_key.strip()}
    out: List[Dict[str, Any]] = []
    for i in range(0, len(symbols), 20):
        batch = symbols[i : i + 20]
        page_token: Optional[str] = None
        for _ in range(10):
            params: Dict[str, Any] = {
                "symbols": ",".join(batch),
                "types": "forward_split,reverse_split,cash_dividend",
                "start": "2020-01-01",
                "limit": 1000,
            }
            if page_token:
                params["page_token"] = page_token
            data = _http_get_json("https://data.alpaca.markets/v1/corporate-actions", headers, params=params, timeout=20)
            if not isinstance(data, dict):
                break
            ca = data.get("corporate_actions") or {}
            for rec in ca.get("cash_dividends") or []:
                out.append(
                    {
                        "symbol": str(rec.get("symbol") or "").upper(),
                        "action_type": "cash_dividend",
                        "ex_date": str(rec.get("ex_date") or "")[:10],
                        "payable_date": str(rec.get("payable_date") or "")[:10],
                        "cash_amount": _sf(rec.get("rate")),
                        "split_ratio": None,
                        "raw_id": str(rec.get("id") or ""),
                    }
                )
            for key_name in ("forward_splits", "reverse_splits"):
                atype = key_name[:-1]
                for rec in ca.get(key_name) or []:
                    old_r = _sf(rec.get("old_rate")) or 1.0
                    new_r = _sf(rec.get("new_rate")) or 1.0
                    out.append(
                        {
                            "symbol": str(rec.get("symbol") or "").upper(),
                            "action_type": atype,
                            "ex_date": str(rec.get("ex_date") or "")[:10],
                            "payable_date": str(rec.get("payable_date") or "")[:10],
                            "cash_amount": None,
                            "split_ratio": round(new_r / old_r, 6) if old_r > 0 else None,
                            "raw_id": str(rec.get("id") or ""),
                        }
                    )
            page_token = data.get("next_page_token")
            if not page_token:
                break
            time.sleep(0.2)
    out.sort(key=lambda r: (r["symbol"], r["ex_date"]))
    return out


def sync_fundamentals(
    base_dir: str = SCRIPT_DIR,
    symbols_override: Optional[List[str]] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    r2s.load_dotenv_file(os.path.join(base_dir, ".env"))
    client = r2s.R2LakeClient()
    if not dry_run and not client.is_configured():
        raise RuntimeError("R2 credentials missing; configure .env or environment variables.")

    wl, _ = client.get_json("meta/watch_list.json", os.path.join(base_dir, "watch_list.json"))
    if symbols_override:
        targets = [s.strip().upper() for s in symbols_override if s.strip()]
    else:
        targets = list(dict.fromkeys([str(s).strip().upper() for s in (wl or {}).get("stocks", [])]))

    print(f"[Fundamentals Sync] Loading SEC CIK map for {len(targets)} US stocks...", flush=True)
    cik_map = load_cik_map()
    if not cik_map:
        raise RuntimeError("Failed to download SEC EDGAR company_tickers.json")

    all_rows: List[Dict[str, Any]] = []
    latest_by_sym: Dict[str, Dict[str, Any]] = {}
    failed: List[str] = []

    for idx, sym in enumerate(targets, 1):
        cik = cik_map.get(sym) or cik_map.get(sym.replace(".", "-"))
        if not cik:
            failed.append(sym)
            print(f"  [{idx}/{len(targets)}] {sym}: CIK not found", flush=True)
            continue
        facts = _http_get_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", _sec_headers(), timeout=25)
        if not isinstance(facts, dict):
            failed.append(sym)
            print(f"  [{idx}/{len(targets)}] {sym}: companyfacts fetch failed (CIK {cik})", flush=True)
            time.sleep(0.15)
            continue
        rows = extract_pit_rows(sym, cik, facts)
        if not rows:
            failed.append(sym)
            print(f"  [{idx}/{len(targets)}] {sym}: 0 XBRL rows (CIK {cik})", flush=True)
        else:
            all_rows.extend(rows)
            latest_by_sym[sym] = rows[-1]
            print(
                f"  [{idx}/{len(targets)}] {sym}: {len(rows)} filings, latest filed={rows[-1]['filed_date']} "
                f"end={rows[-1]['period_end']} eps={rows[-1]['eps_diluted']} rev_yoy={rows[-1]['rev_yoy_pct']}",
                flush=True,
            )
        time.sleep(0.15)

    all_rows.sort(key=lambda r: (r["symbol"], r["filed_date"], r["period_end"]))
    ca_rows = fetch_corporate_actions(targets)
    print(f"[Corporate Actions] fetched {len(ca_rows)} splits/dividends.", flush=True)

    summary_doc = _clean_json(
        {
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "total_symbols": len(targets),
            "succeeded": len(latest_by_sym),
            "failed": failed,
            "total_rows": len(all_rows),
            "corporate_actions_count": len(ca_rows),
            "symbols": latest_by_sym,
        }
    )

    if not dry_run:
        if all_rows:
            tbl = pa.table({f.name: pa.array([r.get(f.name) for r in all_rows], type=f.type) for f in PIT_FINANCIALS_SCHEMA}, schema=PIT_FINANCIALS_SCHEMA)
            client.put_parquet_table("fundamentals/pit_financials.parquet", tbl)
        if ca_rows:
            ca_tbl = pa.table({f.name: pa.array([r.get(f.name) for r in ca_rows], type=f.type) for f in CORP_ACTION_SCHEMA}, schema=CORP_ACTION_SCHEMA)
            client.put_parquet_table("fundamentals/corporate_actions.parquet", ca_tbl)
        raw = json.dumps(summary_doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
        client.put_bytes("fundamentals/latest_fundamentals.json", raw, content_type="application/json; charset=utf-8")

    print(
        f"[Fundamentals Sync Done] succeeded={len(latest_by_sym)}/{len(targets)} "
        f"rows={len(all_rows)} corp_actions={len(ca_rows)} failed={len(failed)}",
        flush=True,
    )
    return summary_doc


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch SEC EDGAR PIT financials & corporate actions to R2.")
    parser.add_argument("--base-dir", default=SCRIPT_DIR)
    parser.add_argument("--symbols", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    syms = [s.strip() for s in args.symbols.split(",") if s.strip()] if args.symbols else None
    sync_fundamentals(base_dir=args.base_dir, symbols_override=syms, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
