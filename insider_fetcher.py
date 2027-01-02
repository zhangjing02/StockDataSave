#!/usr/bin/env python3
"""SEC EDGAR Form 4 Point-in-Time insider open-market trades (P/S) collector."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

import pyarrow as pa
import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s

INSIDER_FORM4_SCHEMA = pa.schema(
    [
        ("symbol", pa.string()),
        ("accession", pa.string()),
        ("filing_date", pa.string()),
        ("transaction_date", pa.string()),
        ("owner_name", pa.string()),
        ("owner_title", pa.string()),
        ("is_officer", pa.bool_()),
        ("is_director", pa.bool_()),
        ("tx_code", pa.string()),
        ("shares", pa.float64()),
        ("price", pa.float64()),
        ("value_usd", pa.float64()),
    ]
)


def _sec_headers(accept: str = "application/json") -> Dict[str, str]:
    ua = os.environ.get("SEC_USER_AGENT", "").strip() or "StockDataSaveQuantResearch quant@stockdatasave.app"
    return {"User-Agent": ua, "Accept": accept, "Accept-Encoding": "gzip, deflate"}


def _get_proxies() -> Optional[Dict[str, str]]:
    hp = (os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or os.environ.get("R2_PROXY") or "").strip()
    return {"http": hp, "https": hp} if hp else None


def _http_get(url: str, accept: str = "application/json", timeout: int = 20) -> Optional[requests.Response]:
    proxies = _get_proxies()
    for attempt in range(2):
        try:
            r = requests.get(url, headers=_sec_headers(accept), proxies=proxies, timeout=timeout)
            if r.status_code == 200:
                return r
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * (attempt + 1))
                continue
            return None
        except requests.RequestException:
            time.sleep(1.5 * (attempt + 1))
    return None


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _find_text(elem: Optional[ET.Element], path: str) -> str:
    if elem is None:
        return ""
    cur: Optional[ET.Element] = elem
    for seg in path.split("/"):
        nxt = None
        for child in list(cur):
            if _local_tag(child.tag) == seg:
                nxt = child
                break
        if nxt is None:
            return ""
        cur = nxt
    return (cur.text or "").strip()


def _parse_bool(val: str) -> bool:
    return val.strip().lower() in ("1", "true", "yes")


def parse_form4_xml(xml_text: str, symbol: str, accession: str, filing_date: str) -> List[Dict[str, Any]]:
    """Extract ONLY open-market purchase (P) and sale (S) non-derivative transactions."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    owner_name = _find_text(root, "reportingOwner/reportingOwnerId/rptOwnerName")
    owner_title = _find_text(root, "reportingOwner/reportingOwnerRelationship/officerTitle")
    is_officer = _parse_bool(_find_text(root, "reportingOwner/reportingOwnerRelationship/isOfficer"))
    is_director = _parse_bool(_find_text(root, "reportingOwner/reportingOwnerRelationship/isDirector"))

    out: List[Dict[str, Any]] = []
    for elem in root.iter():
        if _local_tag(elem.tag) != "nonDerivativeTransaction":
            continue
        tx_code = _find_text(elem, "transactionCoding/transactionCode").upper()
        if tx_code not in ("P", "S"):
            continue
        tx_date = _find_text(elem, "transactionDate/value")[:10]
        raw_shares = _find_text(elem, "transactionAmounts/transactionShares/value")
        raw_price = _find_text(elem, "transactionAmounts/transactionPricePerShare/value")
        try:
            shares = float(raw_shares)
            price = float(raw_price)
        except ValueError:
            continue
        if shares <= 0 or price <= 0 or math.isnan(shares) or math.isnan(price):
            continue
        out.append(
            {
                "symbol": symbol,
                "accession": accession,
                "filing_date": filing_date,
                "transaction_date": tx_date or filing_date,
                "owner_name": owner_name,
                "owner_title": owner_title,
                "is_officer": is_officer,
                "is_director": is_director,
                "tx_code": tx_code,
                "shares": shares,
                "price": round(price, 4),
                "value_usd": round(shares * price, 2),
            }
        )
    return out


def _load_cik_map() -> Dict[str, str]:
    r = _http_get("https://www.sec.gov/files/company_tickers.json", accept="application/json", timeout=25)
    if r is None:
        return {}
    data = r.json()
    out: Dict[str, str] = {}
    if isinstance(data, dict):
        for rec in data.values():
            tk = str(rec.get("ticker", "")).strip().upper()
            cik = rec.get("cik_str")
            if tk and cik is not None:
                pad = str(int(cik)).zfill(10)
                out[tk] = pad
                out[tk.replace("-", ".")] = pad
                out[tk.replace(".", "-")] = pad
    return out


def sync_insiders(
    base_dir: str = SCRIPT_DIR,
    years: int = 3,
    max_per_symbol: int = 35,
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

    existing_rows: List[Dict[str, Any]] = []
    if client.is_configured():
        existing_rows, _ = client.get_parquet_rows("fundamentals/insider_form4.parquet", use_cache=False)
    seen_acc: Set[str] = {str(r.get("accession") or "") for r in existing_rows if r.get("accession")}

    cik_map = _load_cik_map()
    if not cik_map:
        print("[Insider Form4] WARN: failed to load SEC CIK map.", flush=True)
        return {"total_rows": len(existing_rows), "symbols_count": 0}

    start_iso = max(date(2024, 1, 1), date.today() - timedelta(days=years * 365)).strftime("%Y-%m-%d")
    print(
        f"[Insider Form4] targets={len(targets)} existing_rows={len(existing_rows)} "
        f"seen_acc={len(seen_acc)} start={start_iso} max_per_sym={max_per_symbol}",
        flush=True,
    )

    new_rows: List[Dict[str, Any]] = []
    for idx, sym in enumerate(targets, 1):
        cik = cik_map.get(sym) or cik_map.get(sym.replace(".", "-"))
        if not cik:
            continue
        r_sub = _http_get(f"https://data.sec.gov/submissions/CIK{cik}.json", accept="application/json", timeout=20)
        time.sleep(0.13)
        if r_sub is None:
            continue
        recent = ((r_sub.json() or {}).get("filings") or {}).get("recent") or {}
        forms = recent.get("form") or []
        fdates = recent.get("filingDate") or []
        accs = recent.get("accessionNumber") or []
        docs = recent.get("primaryDocument") or []

        sym_fetched = 0
        sym_new_tx = 0
        cik_int = str(int(cik))
        for form, fdt, acc, doc in zip(forms, fdates, accs, docs):
            if str(form).strip().upper() not in ("4", "4/A"):
                continue
            fdt_s = str(fdt)[:10]
            if fdt_s < start_iso:
                continue
            if acc in seen_acc:
                continue
            if sym_fetched >= max_per_symbol:
                break
            xml_name = str(doc).split("/")[-1]
            if not xml_name.lower().endswith(".xml"):
                continue
            acc_nodash = str(acc).replace("-", "")
            xml_url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{xml_name}"
            r_xml = _http_get(xml_url, accept="application/xml,text/xml", timeout=15)
            time.sleep(0.13)
            sym_fetched += 1
            seen_acc.add(acc)
            if r_xml is None:
                continue
            txs = parse_form4_xml(r_xml.text, sym, str(acc), fdt_s)
            if txs:
                new_rows.extend(txs)
                sym_new_tx += len(txs)

        if sym_fetched > 0 or sym_new_tx > 0:
            print(f"  [{idx}/{len(targets)}] {sym}: checked {sym_fetched} Form4 XMLs -> {sym_new_tx} P/S trades", flush=True)

    all_rows = existing_rows + new_rows
    # Dedup defensively
    dedup: Dict[Tuple[str, str, str, float, float], Dict[str, Any]] = {}
    for r in all_rows:
        key = (str(r["accession"]), str(r["tx_code"]), str(r["transaction_date"]), float(r["shares"]), float(r["price"]))
        dedup[key] = r
    final_rows = sorted(dedup.values(), key=lambda r: (str(r["symbol"]), str(r["filing_date"]), str(r["transaction_date"])))

    # Build 90-day summary per symbol
    cutoff_90 = (date.today() - timedelta(days=90)).strftime("%Y-%m-%d")
    by_sym: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in final_rows:
        by_sym[str(r["symbol"]).upper()].append(r)

    sym_summary: Dict[str, Dict[str, Any]] = {}
    for sym, srows in by_sym.items():
        r90 = [x for x in srows if str(x["filing_date"])[:10] >= cutoff_90]
        buys = [x for x in r90 if x["tx_code"] == "P"]
        sells = [x for x in r90 if x["tx_code"] == "S"]
        buy_usd = sum(float(x["value_usd"]) for x in buys)
        sell_usd = sum(float(x["value_usd"]) for x in sells)
        distinct_buyers = len({str(x.get("owner_name") or "").upper() for x in buys})
        sym_summary[sym] = {
            "buy_usd_90d": round(buy_usd, 2),
            "sell_usd_90d": round(sell_usd, 2),
            "net_usd_90d": round(buy_usd - sell_usd, 2),
            "buy_cnt_90d": len(buys),
            "sell_cnt_90d": len(sells),
            "distinct_buyers_90d": distinct_buyers,
            "cluster_buy_90d": distinct_buyers >= 2,
            "total_rows": len(srows),
            "latest_filing_date": str(srows[-1]["filing_date"])[:10],
        }

    recent_buys = sorted([r for r in final_rows if r["tx_code"] == "P"], key=lambda r: str(r["filing_date"]), reverse=True)[:30]
    latest_doc = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "total_rows": len(final_rows),
        "new_rows": len(new_rows),
        "symbols_count": len(sym_summary),
        "symbols": sym_summary,
        "recent_buys": recent_buys,
    }

    if not dry_run and final_rows:
        tbl = pa.table(
            {f.name: pa.array([r.get(f.name) for r in final_rows], type=f.type) for f in INSIDER_FORM4_SCHEMA},
            schema=INSIDER_FORM4_SCHEMA,
        )
        pq_bytes = client.put_parquet_table("fundamentals/insider_form4.parquet", tbl)
        raw_json = json.dumps(latest_doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
        client.put_bytes("fundamentals/latest_insiders.json", raw_json, content_type="application/json; charset=utf-8")
        print(f"[Insider Form4 Done] total_rows={len(final_rows)} new={len(new_rows)} syms={len(sym_summary)} size={pq_bytes/1024:.1f} KB", flush=True)
    else:
        print(f"[Insider Form4 Done] total_rows={len(final_rows)} new={len(new_rows)} syms={len(sym_summary)}", flush=True)
    return latest_doc


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch SEC EDGAR Form 4 open-market insider trades to R2.")
    parser.add_argument("--base-dir", default=SCRIPT_DIR)
    parser.add_argument("--years", type=int, default=3)
    parser.add_argument("--max-per-symbol", type=int, default=35)
    parser.add_argument("--symbols", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    syms = [s.strip() for s in args.symbols.split(",") if s.strip()] if args.symbols else None
    sync_insiders(
        base_dir=args.base_dir,
        years=args.years,
        max_per_symbol=args.max_per_symbol,
        symbols_override=syms,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()
