#!/usr/bin/env python3
"""StockDataSave FastAPI backend — R2 Parquet lake + authoritative CZSC V1~V6 + Workspace CRUD."""

from __future__ import annotations

import hmac
import math
import os
import sys
from datetime import datetime, timezone
from statistics import mean
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s
import sync_r2_lake as r2sync
from workspace_store import WorkspaceStore

import run_lower_shadow_scan as ls
import run_czsc_v1_benchmark as v1
import run_czsc_v2_benchmark as v2
import run_czsc_v3_benchmark as v3
import run_czsc_v4_benchmark as v4
import run_czsc_v5_benchmark as v5
import run_czsc_v6_benchmark as v6

r2s.load_dotenv_file(os.path.join(SCRIPT_DIR, ".env"))
DATA_DIR = os.path.join(SCRIPT_DIR, "data")
r2 = r2s.get_r2_client(SCRIPT_DIR)
_db_path = os.environ.get("WORKSPACE_DB_PATH", "workspace.db")
if not os.path.isabs(_db_path):
    _db_path = os.path.join(SCRIPT_DIR, _db_path)
store = WorkspaceStore(_db_path)

app = FastAPI(title="StockDataSave Quant API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_json_val(val: Any) -> Any:
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return None
    if isinstance(val, dict):
        return {k: _clean_json_val(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_clean_json_val(v) for v in val]
    return val


def _ok(data: Any, source: Optional[str] = None, extra_meta: Optional[Dict[str, Any]] = None, status_code: int = 200) -> JSONResponse:
    meta: Dict[str, Any] = {"ts": _utc_iso()}
    if source:
        meta["source"] = source
    if extra_meta:
        meta.update(extra_meta)
    return JSONResponse(status_code=status_code, content=_clean_json_val({"ok": True, "data": data, "meta": meta}))


def _err(msg: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"ok": False, "error": msg, "meta": {"ts": _utc_iso()}})


def require_api_key(request: Request) -> None:
    expected = os.environ.get("ADMIN_API_KEY", "").strip()
    if not expected:
        return
    provided = request.headers.get("X-API-Key", "").strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise PermissionError("Invalid or missing X-API-Key header")


@app.exception_handler(PermissionError)
async def _perm_exc(_request: Request, exc: PermissionError):
    return _err(str(exc), status_code=401)


def _filter_bars_by_date(bars: List[Dict[str, Any]], start: Optional[str], end: Optional[str]) -> List[Dict[str, Any]]:
    out = bars
    if start:
        s = start.strip()[:10]
        out = [b for b in out if str(b["date"])[:10] >= s]
    if end:
        e = end.strip()[:10]
        out = [b for b in out if str(b["date"])[:10] <= e]
    return out


def _simulate_directional(
    bars: List[Dict[str, Any]],
    signals: List[Dict[str, Any]],
    initial_capital: float = 100000.0,
    commission: float = 0.001,
    direction: str = "long_only",
) -> Dict[str, Any]:
    if len(bars) < 2:
        return {"equity": [], "trades": [], "stats": {"initial_capital": initial_capital, "final_capital": initial_capital, "cum_ret": 0.0, "cagr": 0.0, "mdd": 0.0, "sharpe": 0.0, "win_rate": 0.0, "profit_factor": 0.0, "total_trades": 0}}

    sig_map: Dict[int, int] = {}
    for s in signals:
        sig_map[s["confirm_idx"]] = 1 if s["direction"] == "buy" else -1

    def apply_dir(p: int) -> int:
        if direction == "long_only":
            return p if p > 0 else 0
        if direction == "short_only":
            return p if p < 0 else 0
        return p

    cash = float(initial_capital)
    shares = 0.0
    pos = 0
    trades: List[Dict[str, Any]] = []
    equity: List[Dict[str, Any]] = []

    for i, b in enumerate(bars):
        price = float(b["close"])
        raw = sig_map.get(i)
        target = apply_dir(raw) if raw is not None else pos
        if target != pos:
            if pos != 0:
                rev = shares * price
                fee = abs(rev) * commission
                cash += rev - fee
                if trades and trades[-1]["status"] == "open":
                    t = trades[-1]
                    t["exit_idx"] = i
                    t["exit_date"] = b["date"]
                    t["exit_price"] = v1._round2(price)
                    t["profit"] = v1._round2(
                        shares * (price - t["entry_price"]) - (t["entry_fee"] + fee)
                        if t["type"] == "long"
                        else abs(shares) * (t["entry_price"] - price) - (t["entry_fee"] + fee)
                    )
                    t["ret_pct"] = v1._round2(t["profit"] / t["entry_cash"] * 100.0) if t["entry_cash"] > 0 else 0.0
                    t["status"] = "closed"
            if target != 0:
                fee = cash * commission
                avail = cash - fee
                shares = avail / price if target > 0 else -(avail / price)
                cash -= shares * price
                trades.append({
                    "type": "long" if target > 0 else "short",
                    "entry_idx": i,
                    "entry_date": b["date"],
                    "entry_price": price,
                    "entry_fee": fee,
                    "entry_cash": avail,
                    "status": "open",
                })
            else:
                shares = 0.0
            pos = target
        equity.append({"time": b["time"], "value": round(cash + shares * price, 2)})

    closed = [t for t in trades if t["status"] == "closed"]
    for t in closed:
        t.pop("entry_fee", None)
        t.pop("entry_cash", None)
        t.pop("status", None)
        t["entry_price"] = v1._round2(t["entry_price"])

    final_cap = equity[-1]["value"]
    cum_ret = (final_cap / initial_capital - 1.0) * 100.0
    days = max(1.0, (bars[-1]["time"] - bars[0]["time"]) / 86400.0)
    years = days / 365.25
    cagr = (math.pow(max(final_cap, 1e-9) / initial_capital, 1.0 / years) - 1.0) * 100.0 if years > 0 else 0.0
    peak = equity[0]["value"]
    mdd = 0.0
    for eq in equity:
        val = eq["value"]
        if val > peak:
            peak = val
        dd = (val - peak) / peak if peak > 0 else 0.0
        if dd < mdd:
            mdd = dd
    rets = [(equity[i]["value"] - equity[i - 1]["value"]) / equity[i - 1]["value"] for i in range(1, len(equity)) if equity[i - 1]["value"] > 0]
    if rets:
        mr = mean(rets)
        sr = math.sqrt(sum((r - mr) ** 2 for r in rets) / len(rets))
        sharpe = (mr / sr) * math.sqrt(252.0) if sr > 0 else 0.0
    else:
        sharpe = 0.0

    wins = [t["profit"] for t in closed if t["profit"] > 0]
    losses = [abs(t["profit"]) for t in closed if t["profit"] <= 0]
    gp, gl = sum(wins), sum(losses)
    pf = v1._round2(gp / gl) if gl > 0 else (99.0 if gp > 0 else 0.0)

    return {
        "equity": equity,
        "trades": closed,
        "stats": {
            "initial_capital": initial_capital,
            "final_capital": v1._round2(final_cap),
            "cum_ret": v1._round2(cum_ret),
            "cagr": v1._round2(cagr),
            "mdd": v1._round2(mdd * 100.0),
            "sharpe": v1._round2(sharpe),
            "win_rate": v1._round1(len(wins) / len(closed) * 100.0) if closed else 0.0,
            "profit_factor": pf,
            "total_trades": len(closed),
        },
    }


def _build_markers(stage: str, signals: List[Dict[str, Any]], meta_tag: str = "") -> List[Dict[str, Any]]:
    markers: List[Dict[str, Any]] = []
    for s in signals:
        is_buy = s["direction"] == "buy"
        if stage == "v1":
            txt = f"{'B' if is_buy else 'S'}({s.get('fx_power', '')})"
        elif stage == "v2":
            lbl = s.get("sub_tag", "") if meta_tag == "中枢" else meta_tag
            txt = f"{'B' if is_buy else 'S'}·{lbl}"
        elif stage == "v3":
            txt = f"{'B' if is_buy else 'S'}·{s.get('sub_tag', '')}"
        elif stage == "v4":
            txt = f"{'B' if is_buy else 'S'}·{meta_tag}"
        elif stage == "v5":
            txt = f"{'B' if is_buy else 'S'}·{meta_tag}"
        else:
            txt = "B·入场" if is_buy else f"S·{s.get('sub_tag', '')}"
        markers.append({
            "time": s["confirm_date"],
            "peak_time": s.get("peak_date"),
            "position": "belowBar" if is_buy else "aboveBar",
            "color": "#00FFD1" if is_buy else "#FF5E5E",
            "shape": "arrowUp" if is_buy else "arrowDown",
            "text": txt,
            "sub_tag": s.get("sub_tag", ""),
            "lag_bars": s.get("lag_bars"),
            "bi_broken_later": s.get("bi_broken_later", False),
            "size": 1,
        })
    return markers


# ── /api/v1/ Health & Sync ───────────────────────────────────

@app.get("/api/v1/health")
async def api_v1_health():
    stats = r2.get_prefix_stats()
    manifest = stats.get("manifest") or {}
    return _ok(
        {
            "status": "ok",
            "r2_configured": r2.is_configured(),
            "r2_connected": bool(stats.get("connected")),
            "bucket": r2.bucket,
            "prefix": r2.prefix,
            "latest_daily_date": manifest.get("latest_daily_date", ""),
            "quant_objects": stats.get("objects", 0),
            "quant_mb": stats.get("total_mb", 0.0),
            "db_ready": os.path.isfile(store.db_path),
            "auth_enabled": bool(os.environ.get("ADMIN_API_KEY", "").strip()),
        },
        source="r2" if stats.get("connected") else "local",
    )


@app.post("/api/v1/jobs/sync")
async def api_v1_jobs_sync(request: Request):
    require_api_key(request)
    body = await request.json() if (await request.body()) else {}
    try:
        manifest = r2sync.sync_lake(
            base_dir=SCRIPT_DIR,
            timeframes=body.get("timeframes"),
            symbols=body.get("symbols"),
            skip_combined=bool(body.get("skip_combined", False)),
        )
        r2.invalidate()
        return _ok(manifest, source="r2")
    except Exception as exc:
        return _err(f"Sync failed: {exc}", status_code=500)


# ── /api/v1/ Market Data ─────────────────────────────────────

@app.get("/api/v1/market/watchlist")
async def api_v1_market_watchlist():
    wl, src = r2.get_json("meta/watch_list.json", os.path.join(SCRIPT_DIR, "watch_list.json"))
    sm, _ = r2.get_json("meta/sector_map.json", os.path.join(SCRIPT_DIR, "sector_map.json"))
    mi, _ = r2.get_json("meta/market_info.json", os.path.join(DATA_DIR, "market_info.json"))
    if not wl:
        return _err("watch_list.json not found", status_code=404)
    return _ok({"watch_list": wl, "sector_map": sm or {}, "market_info": mi or {}}, source=src)


@app.get("/api/v1/market/bars")
async def api_v1_market_bars(
    symbol: str = Query(..., min_length=1),
    tf: str = Query("1d"),
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    limit: Optional[int] = Query(None, ge=1, le=20000),
):
    sym = symbol.strip()
    bars, src = r2.get_bars(sym, tf=tf, local_data_dir=DATA_DIR)
    if not bars:
        return _err(f"No bar data found for {sym} ({tf})", status_code=404)
    filtered = _filter_bars_by_date(bars, start, end)
    if limit is not None and len(filtered) > limit:
        filtered = filtered[-limit:]
    return _ok(
        {"symbol": sym, "tf": tf, "bars": filtered, "count": len(filtered)},
        source=src,
    )


@app.get("/api/v1/market/sector-compare")
async def api_v1_sector_compare(
    symbol: str = Query(..., min_length=1),
    mode: str = Query("sector"),
    start: Optional[str] = Query(None),
):
    sym = symbol.strip()
    sm, _ = r2.get_json("meta/sector_map.json", os.path.join(SCRIPT_DIR, "sector_map.json"))
    symbols_map = (sm or {}).get("symbols", {})
    meta = symbols_map.get(sym, {})
    bench_sym = meta.get("market_benchmark" if mode == "market" else "benchmark")
    if not bench_sym:
        bench_sym = "000300.SS" if sym.endswith((".SS", ".SZ")) else "SPY"

    stock_bars, src_s = r2.get_bars(sym, tf="1d", local_data_dir=DATA_DIR)
    bench_bars, src_b = r2.get_bars(bench_sym, tf="1d", local_data_dir=DATA_DIR)
    if not stock_bars or not bench_bars:
        return _err(f"Missing bars for {sym} or benchmark {bench_sym}", status_code=404)

    stock_bars = _filter_bars_by_date(stock_bars, start, None)
    b_map = {str(b["date"])[:10]: float(b["close"]) for b in bench_bars}
    aligned = []
    for b in stock_bars:
        dt = str(b["date"])[:10]
        if dt in b_map and b_map[dt] > 0:
            aligned.append((dt, int(b["time"]), float(b["close"]), b_map[dt]))
    if len(aligned) < 2:
        return _err("Insufficient overlapping dates", status_code=400)

    base_s = aligned[0][2]
    base_b = aligned[0][3]
    series = []
    for dt, ts, sc, bc in aligned:
        sr = (sc / base_s - 1.0) * 100.0
        br = (bc / base_b - 1.0) * 100.0
        series.append({
            "date": dt,
            "time": ts,
            "stock_pct": round(sr, 2),
            "bench_pct": round(br, 2),
            "alpha_pct": round(sr - br, 2),
        })

    return _ok(
        {
            "symbol": sym,
            "benchmark": bench_sym,
            "sector_name": meta.get("sector", ""),
            "mode": mode,
            "anchor_date": aligned[0][0],
            "latest_date": aligned[-1][0],
            "stock_return_pct": series[-1]["stock_pct"],
            "bench_return_pct": series[-1]["bench_pct"],
            "alpha_pct": series[-1]["alpha_pct"],
            "series": series,
        },
        source="r2" if (src_s == "r2" and src_b == "r2") else "local",
    )


# ── /api/v1/ Strategy Engines ────────────────────────────────

@app.post("/api/v1/strategy/czsc/run")
async def api_v1_czsc_run(request: Request):
    payload = await request.json()
    symbol = str(payload.get("symbol", "AAPL")).strip()
    tf = str(payload.get("timeframe", "1d")).strip()
    stage = str(payload.get("stage", "v1")).strip().lower()
    bars, src = r2.get_bars(symbol, tf=tf, local_data_dir=DATA_DIR)
    if not bars:
        return _err(f"No data for {symbol} ({tf})", status_code=404)

    work_bars = _filter_bars_by_date(bars, payload.get("start_date"), payload.get("end_date"))
    if len(work_bars) < 20:
        work_bars = bars

    initial_capital = float(payload.get("initial_capital", 100000.0))
    commission = float(payload.get("commission", 0.001))
    direction = str(payload.get("direction", "long_only"))

    try:
        if stage == "v1":
            cfg = payload.get("config") or {
                "enable_include": payload.get("enable_include", True),
                "min_bi_len": payload.get("min_bi_len", 6),
                "fx_strength": payload.get("fx_strength", "all"),
            }
            res = v1.analyze_czsc_v1(work_bars, cfg)
            bt = _simulate_directional(work_bars, res["signals"], initial_capital, commission, direction)
            return _ok({
                "stage": "v1", "symbol": symbol, "timeframe": tf,
                "config": res["config"], "bis": res["bis"], "ubi": res["ubi"],
                "signals": res["signals"], "markers": _build_markers("v1", res["signals"]),
                **bt,
            }, source=src)

        if stage == "v2":
            mid = payload.get("v2_method") or payload.get("method_id") or payload.get("preset_id") or "v2a_pause"
            res = v2.analyze_czsc_v2(work_bars, method_id=mid)
            bt = _simulate_directional(work_bars, res["signals"], initial_capital, commission, direction)
            return _ok({
                "stage": "v2", "method_id": mid, "symbol": symbol, "timeframe": tf,
                "bis": res["bis"], "ubi": res["ubi"],
                "signals": res["signals"], "markers": _build_markers("v2", res["signals"], v2.V2_PRESET_MAP[mid]["short_tag"]),
                **bt,
            }, source=src)

        if stage == "v3":
            mid = payload.get("v3_method") or payload.get("method_id") or payload.get("preset_id") or "v3e_three_bi"
            res = v3.analyze_czsc_v3(work_bars, method_id=mid)
            bt = _simulate_directional(work_bars, res["signals"], initial_capital, commission, direction)
            return _ok({
                "stage": "v3", "method_id": mid, "symbol": symbol, "timeframe": tf,
                "bis": res["bis"], "ubi": res["ubi"], "zss": res["zss"],
                "signals": res["signals"], "markers": _build_markers("v3", res["signals"]),
                **bt,
            }, source=src)

        if stage == "v4":
            mid = payload.get("v4_method") or payload.get("method_id") or payload.get("preset_id") or "v4b_vol_bs2"
            res = v4.analyze_czsc_v4(work_bars, method_id=mid)
            bt = _simulate_directional(work_bars, res["signals"], initial_capital, commission, direction)
            return _ok({
                "stage": "v4", "method_id": mid, "symbol": symbol, "timeframe": tf,
                "bis": res["bis"], "ubi": res["ubi"], "zss": res["zss"],
                "signals": res["signals"], "markers": _build_markers("v4", res["signals"], v4.V4_PRESET_MAP[mid]["short_tag"]),
                **bt,
            }, source=src)

        if stage == "v5":
            mid = payload.get("v5_method") or payload.get("method_id") or payload.get("preset_id") or "v5b_wk_trend_d_bs"
            res = v5.analyze_czsc_v5(work_bars, method_id=mid)
            bt = _simulate_directional(work_bars, res["signals"], initial_capital, commission, direction)
            return _ok({
                "stage": "v5", "method_id": mid, "symbol": symbol, "timeframe": tf,
                "bis": res["bis"], "ubi": res["ubi"], "wk_zss": res["wk_zss"],
                "signals": res["signals"], "markers": _build_markers("v5", res["signals"], v5.V5_PRESET_MAP[mid]["short_tag"]),
                **bt,
            }, source=src)

        if stage == "v6":
            pid = payload.get("v6_preset") or payload.get("preset_id") or "v6e_full_czsc"
            cfg = payload.get("config") or v6.V6_PRESET_MAP.get(pid, v6.V6_PRESETS[-1])["config"]
            sim = v6.simulate_czsc_v6(work_bars, cfg, initial_capital=initial_capital, commission=commission)
            return _ok({
                "stage": "v6", "preset_id": pid if not payload.get("config") else "custom",
                "symbol": symbol, "timeframe": tf,
                "bis": sim["bis"], "ubi": sim["ubi"], "wk_zss": sim["wk_zss"],
                "signals": sim["signals"], "markers": _build_markers("v6", sim["signals"]),
                "trades": sim["trades"], "equity": sim["equity"], "stats": sim["stats"],
                "exit_counts": sim["exit_counts"],
            }, source=src)

        return _err(f"Unsupported stage: {stage}", status_code=400)
    except Exception as exc:
        return _err(str(exc), status_code=400)


@app.get("/api/v1/strategy/benchmarks")
async def api_v1_strategy_benchmarks(stage: str = Query("v6")):
    st = stage.strip().lower()
    if st not in ("v1", "v2", "v3", "v4", "v5", "v6"):
        return _err("stage must be one of v1..v6", status_code=400)
    fname = f"czsc_{st}_benchmark.json"
    data, src = r2.get_json(f"reports/{fname}", os.path.join(SCRIPT_DIR, fname))
    if not data:
        return _err(f"{fname} not found", status_code=404)
    return _ok(data, source=src)


@app.get("/api/v1/strategy/lower-shadow/catalog")
async def api_v1_lower_shadow_catalog():
    p_doc, src_p = r2.get_json("meta/lower_shadow_params.json", os.path.join(SCRIPT_DIR, "lower_shadow_params.json"))
    a_doc, src_a = r2.get_json("reports/lower_shadow_alerts.json", os.path.join(DATA_DIR, "lower_shadow_alerts.json"))
    if not p_doc and not a_doc:
        return _err("lower-shadow catalog not found", status_code=404)
    return _ok(
        {"params": p_doc, "alerts": a_doc},
        source="r2" if (src_p == "r2" or src_a == "r2") else "local",
    )


@app.post("/api/v1/strategy/lower-shadow/run")
async def api_v1_lower_shadow_run(request: Request):
    payload = await request.json()
    sym = str(payload.get("symbol", "AAPL")).strip()
    bars, src = r2.get_bars(sym, tf="1d", local_data_dir=DATA_DIR)
    if not bars:
        return _err(f"No daily data for {sym}", status_code=404)

    merged = dict(ls.DEFAULT_PARAMS)
    p_doc, _ = r2.get_json("meta/lower_shadow_params.json", os.path.join(SCRIPT_DIR, "lower_shadow_params.json"))
    if isinstance(p_doc, dict) and isinstance(p_doc.get("symbols"), dict) and sym in p_doc["symbols"]:
        sym_entry = p_doc["symbols"][sym]
        if isinstance(sym_entry.get("params"), dict):
            merged.update(sym_entry["params"])
    saved = store.get_symbol_params(sym)
    if saved and isinstance(saved.get("params"), dict):
        merged.update(saved["params"])
    if isinstance(payload.get("params"), dict):
        merged.update(payload["params"])

    ev = ls.evaluate_lower_shadow(bars, merged)
    return _ok({"symbol": sym, "params": merged, "evaluation": ev}, source=src)


@app.get("/api/v1/strategy/eval/report")
async def api_v1_eval_report():
    doc, src = r2.get_json("reports/strategy_eval_report.json", os.path.join(DATA_DIR, "strategy_eval_report.json"))
    if not doc:
        doc, src = r2.get_json("reports/strategy_eval_report.json", os.path.join(SCRIPT_DIR, "strategy_eval_report.json"))
    if not doc:
        return _err("strategy_eval_report.json not found", status_code=404)
    return _ok(doc, source=src)


@app.get("/api/v1/strategy/eval/ledger")
async def api_v1_eval_ledger(
    symbol: Optional[str] = Query(None),
    strategy: Optional[str] = Query(None),
    regime: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=2000),
):
    doc, src = r2.get_json("reports/strategy_eval_report.json", os.path.join(DATA_DIR, "strategy_eval_report.json"))
    if not doc:
        return _err("strategy_eval_report.json not found", status_code=404)
    recs = doc.get("recent_predictions", []) or []
    if symbol:
        s = symbol.strip()
        recs = [r for r in recs if r.get("symbol") == s]
    if strategy:
        st = strategy.strip()
        recs = [r for r in recs if r.get("strategy_id") == st or r.get("strategy") == st]
    if regime:
        rg = regime.strip()
        recs = [r for r in recs if r.get("trend") == rg or r.get("regime") == rg]
    return _ok(
        {
            "generated_at": doc.get("generated_at"),
            "total_predictions": doc.get("total_predictions"),
            "strategies": doc.get("strategies", []),
            "filtered_count": len(recs),
            "predictions": recs[:limit],
        },
        source=src,
    )


# ── /api/v1/ Options, Macro & Data Quality ──────────────────

@app.get("/api/v1/options/summary")
async def api_v1_options_summary(symbol: Optional[str] = Query(None)):
    doc, src = r2.get_json("options/latest_summary.json")
    if not symbol:
        if not doc:
            return _err("options/latest_summary.json not found in R2 yet", status_code=404)
        return _ok(doc, source=src)
    sym = symbol.strip().upper()
    latest = ((doc or {}).get("symbols") or {}).get(sym) if isinstance(doc, dict) else None
    hist, hsrc = r2.get_parquet_rows(f"options/summary/{sym}.parquet")
    if latest is None and not hist:
        return _err(f"No options summary found for {sym}", status_code=404)
    return _ok(
        {"symbol": sym, "latest": latest, "history": hist},
        source="r2" if (src == "r2" or hsrc == "r2") else "local",
    )


@app.get("/api/v1/options/chain")
async def api_v1_options_chain(
    symbol: str = Query(..., min_length=1),
    dt: Optional[str] = Query(None),
    expiration: Optional[str] = Query(None),
    option_type: Optional[str] = Query(None),
    min_oi: int = Query(0, ge=0),
    min_vol: int = Query(0, ge=0),
    limit: int = Query(500, ge=1, le=5000),
):
    sym = symbol.strip().upper()
    target_dt = dt.strip()[:10] if dt else ""
    if not target_dt:
        doc, _ = r2.get_json("options/latest_summary.json")
        target_dt = str((doc or {}).get("latest_dt") or "")
    if not target_dt:
        return _err("No options snapshot date available yet", status_code=404)

    rows, src = r2.get_parquet_rows(f"options/chains/dt={target_dt}/{sym}.parquet")
    if not rows:
        return _err(f"No options chain found for {sym} on {target_dt}", status_code=404)

    expirations = sorted(set(str(r.get("expiration") or "") for r in rows if r.get("expiration")))
    filtered = rows
    if expiration:
        e = expiration.strip()[:10]
        filtered = [r for r in filtered if str(r.get("expiration") or "")[:10] == e]
    if option_type:
        ot = option_type.strip().lower()
        filtered = [r for r in filtered if str(r.get("option_type") or "").lower() == ot]
    if min_oi > 0:
        filtered = [r for r in filtered if int(r.get("open_interest") or 0) >= min_oi]
    if min_vol > 0:
        filtered = [r for r in filtered if int(r.get("volume") or 0) >= min_vol]

    filtered.sort(key=lambda r: (str(r.get("expiration") or ""), float(r.get("strike") or 0.0), str(r.get("option_type") or "")))
    return _ok(
        {
            "symbol": sym,
            "dt": target_dt,
            "total_contracts": len(rows),
            "filtered_count": len(filtered),
            "expirations": expirations,
            "contracts": filtered[:limit],
        },
        source=src,
    )


@app.get("/api/v1/options/flow")
async def api_v1_options_flow(
    dt: Optional[str] = Query(None),
    symbol: Optional[str] = Query(None),
    option_type: Optional[str] = Query(None),
    directional_only: bool = Query(False),
    limit: int = Query(100, ge=1, le=500),
):
    target_dt = dt.strip()[:10] if dt else ""
    if not target_dt:
        doc, _ = r2.get_json("options/latest_summary.json")
        target_dt = str((doc or {}).get("latest_dt") or "")
    if not target_dt:
        return _err("No options flow date available yet", status_code=404)

    rows, src = r2.get_parquet_rows(f"options/flow/dt={target_dt}.parquet")
    if symbol:
        s = symbol.strip().upper()
        rows = [r for r in rows if str(r.get("underlying") or "").upper() == s]
    if option_type:
        ot = option_type.strip().lower()
        rows = [r for r in rows if str(r.get("option_type") or "").lower() == ot]
    if directional_only:
        rows = [
            r for r in rows
            if r.get("delta") is not None and not math.isnan(float(r["delta"])) and 0.10 <= abs(float(r["delta"])) <= 0.85
        ]
    return _ok(
        {"dt": target_dt, "count": len(rows), "directional_only": directional_only, "flow": rows[:limit]},
        source=src,
    )


@app.get("/api/v1/macro/series")
async def api_v1_macro_series(
    ids: Optional[str] = Query(None),
    start: Optional[str] = Query("2020-01-01"),
    end: Optional[str] = Query(None),
    include_breadth: bool = Query(True),
):
    latest, lsrc = r2.get_json("macro/latest_macro.json")
    fred_rows, fsrc = r2.get_parquet_rows("macro/fred_daily.parquet")
    if not latest and not fred_rows:
        return _err("Macro data not found in R2 yet", status_code=404)

    id_set = {x.strip().upper() for x in ids.split(",") if x.strip()} if ids else None
    s_dt = start.strip()[:10] if start else ""
    e_dt = end.strip()[:10] if end else ""
    series_map: Dict[str, List[Dict[str, Any]]] = {}
    for r in fred_rows:
        sid = str(r.get("series_id") or "")
        if id_set and sid.upper() not in id_set:
            continue
        dt_val = str(r.get("date") or "")[:10]
        if s_dt and dt_val < s_dt:
            continue
        if e_dt and dt_val > e_dt:
            continue
        series_map.setdefault(sid, []).append({"date": dt_val, "value": r.get("value")})

    breadth_out: List[Dict[str, Any]] = []
    if include_breadth:
        b_rows, _ = r2.get_parquet_rows("macro/breadth_daily.parquet")
        for r in b_rows:
            dt_val = str(r.get("date") or "")[:10]
            if s_dt and dt_val < s_dt:
                continue
            if e_dt and dt_val > e_dt:
                continue
            breadth_out.append(r)

    return _ok(
        {"latest": latest, "series": series_map, "breadth": breadth_out},
        source="r2" if (lsrc == "r2" or fsrc == "r2") else "local",
    )


@app.get("/api/v1/fundamentals/pit")
async def api_v1_fundamentals_pit(symbol: Optional[str] = Query(None)):
    summary, ssrc = r2.get_json("fundamentals/latest_fundamentals.json")
    if not symbol:
        if not summary:
            return _err("fundamentals/latest_fundamentals.json not found in R2 yet", status_code=404)
        return _ok(summary, source=ssrc)

    sym = symbol.strip().upper()
    all_rows, fsrc = r2.get_parquet_rows("fundamentals/pit_financials.parquet")
    filings = [r for r in all_rows if str(r.get("symbol") or "").upper() == sym]
    filings.sort(key=lambda r: (str(r.get("filed_date") or ""), str(r.get("period_end") or "")), reverse=True)
    ca_rows, _ = r2.get_parquet_rows("fundamentals/corporate_actions.parquet")
    actions = [r for r in ca_rows if str(r.get("symbol") or "").upper() == sym]
    actions.sort(key=lambda r: str(r.get("ex_date") or ""), reverse=True)
    latest = ((summary or {}).get("symbols") or {}).get(sym) if isinstance(summary, dict) else (filings[0] if filings else None)
    if not latest and not filings:
        return _err(f"No PIT fundamentals found for {sym}", status_code=404)
    return _ok(
        {"symbol": sym, "latest": latest, "filings": filings[:40], "corporate_actions": actions[:40]},
        source="r2" if (ssrc == "r2" or fsrc == "r2") else "local",
    )


@app.get("/api/v1/features/panel")
async def api_v1_features_panel(
    symbol: Optional[str] = Query(None),
    start: Optional[str] = Query("2024-01-01"),
    end: Optional[str] = Query(None),
    limit: int = Query(252, ge=1, le=2000),
):
    meta, msrc = r2.get_json("features/panel_meta.json")
    rows, psrc = r2.get_parquet_rows("features/daily_panel.parquet")
    if not meta and not rows:
        return _err("features/daily_panel.parquet not found in R2 yet", status_code=404)

    if symbol:
        sym = symbol.strip().upper()
        s_dt = start.strip()[:10] if start else ""
        e_dt = end.strip()[:10] if end else ""
        filtered = [
            r for r in rows
            if str(r.get("symbol") or "").upper() == sym
            and (not s_dt or str(r.get("date") or "")[:10] >= s_dt)
            and (not e_dt or str(r.get("date") or "")[:10] <= e_dt)
        ]
        if len(filtered) > limit:
            filtered = filtered[-limit:]
        return _ok(
            {"meta": meta, "symbol": sym, "count": len(filtered), "rows": filtered},
            source="r2" if (msrc == "r2" or psrc == "r2") else "local",
        )

    max_dt = str((meta or {}).get("date_max") or "")
    if not max_dt and rows:
        max_dt = max(str(r.get("date") or "")[:10] for r in rows)
    latest_cs = [r for r in rows if str(r.get("date") or "")[:10] == max_dt]
    return _ok(
        {"meta": meta, "date": max_dt, "count": len(latest_cs), "latest_cross_section": latest_cs},
        source="r2" if (msrc == "r2" or psrc == "r2") else "local",
    )


@app.get("/api/v1/research/factor-ic")
async def api_v1_research_factor_ic():
    doc, src = r2.get_json("reports/factor_ic_report.json", os.path.join(DATA_DIR, "factor_ic_report.json"))
    if not doc:
        return _err("factor_ic_report.json not found yet", status_code=404)
    return _ok(doc, source=src)


@app.get("/api/v1/market/short-volume")
async def api_v1_short_volume(
    symbol: Optional[str] = Query(None),
    limit: int = Query(120, ge=1, le=1000),
):
    summary, ssrc = r2.get_json("short_volume/latest_short.json")
    if not symbol:
        if not summary:
            return _err("short_volume/latest_short.json not found yet", status_code=404)
        return _ok(summary, source=ssrc)
    sym = symbol.strip().upper()
    rows, rsrc = r2.get_parquet_rows("short_volume/finra_daily.parquet")
    filtered = [r for r in rows if str(r.get("symbol") or "").upper() == sym]
    filtered.sort(key=lambda r: str(r.get("date") or ""))
    if len(filtered) > limit:
        filtered = filtered[-limit:]
    latest = ((summary or {}).get("symbols") or {}).get(sym) if isinstance(summary, dict) else (filtered[-1] if filtered else None)
    if not latest and not filtered:
        return _err(f"No FINRA short volume data found for {sym}", status_code=404)
    return _ok(
        {"symbol": sym, "latest": latest, "count": len(filtered), "rows": filtered},
        source="r2" if (ssrc == "r2" or rsrc == "r2") else "local",
    )


@app.get("/api/v1/fundamentals/insiders")
async def api_v1_insiders(
    symbol: Optional[str] = Query(None),
    limit: int = Query(60, ge=1, le=500),
):
    summary, ssrc = r2.get_json("fundamentals/latest_insiders.json")
    if not symbol:
        if not summary:
            return _err("fundamentals/latest_insiders.json not found yet", status_code=404)
        return _ok(summary, source=ssrc)
    sym = symbol.strip().upper()
    rows, rsrc = r2.get_parquet_rows("fundamentals/insider_form4.parquet")
    filtered = [r for r in rows if str(r.get("symbol") or "").upper() == sym]
    filtered.sort(key=lambda r: (str(r.get("filing_date") or ""), str(r.get("transaction_date") or "")), reverse=True)
    latest = ((summary or {}).get("symbols") or {}).get(sym) if isinstance(summary, dict) else None
    return _ok(
        {"symbol": sym, "latest": latest, "count": len(filtered), "trades": filtered[:limit]},
        source="r2" if (ssrc == "r2" or rsrc == "r2") else "local",
    )


@app.get("/api/v1/market/orderflow")
async def api_v1_orderflow(
    symbol: Optional[str] = Query(None),
    limit: int = Query(120, ge=1, le=1000),
):
    summary, ssrc = r2.get_json("orderflow/latest_orderflow.json")
    if not symbol:
        if not summary:
            return _err("orderflow/latest_orderflow.json not found yet", status_code=404)
        return _ok(summary, source=ssrc)
    sym = symbol.strip().upper()
    rows, rsrc = r2.get_parquet_rows(f"orderflow/daily_by_sym/{sym}.parquet")
    if not rows:
        all_rows, rsrc = r2.get_parquet_rows("orderflow/daily_orderflow.parquet")
        rows = [r for r in all_rows if str(r.get("symbol") or "").upper() == sym]
    rows.sort(key=lambda r: str(r.get("date") or ""))
    if len(rows) > limit:
        rows = rows[-limit:]
    latest = ((summary or {}).get("symbols") or {}).get(sym) if isinstance(summary, dict) else (rows[-1] if rows else None)
    if not latest and not rows:
        return _err(f"No Databento orderflow data found for {sym}", status_code=404)
    return _ok(
        {
            "symbol": sym,
            "latest": latest,
            "bars_range": (summary or {}).get("bars_range", "") if isinstance(summary, dict) else "",
            "tbbo_range": (summary or {}).get("tbbo_range", "") if isinstance(summary, dict) else "",
            "count": len(rows),
            "history": rows,
        },
        source="r2" if (ssrc == "r2" or rsrc == "r2") else "local",
    )


@app.get("/api/v1/market/orderflow/intraday")
async def api_v1_orderflow_intraday(
    symbol: str = Query(..., min_length=1),
    days: int = Query(3, ge=1, le=10),
):
    sym = symbol.strip().upper()
    rows, rsrc = r2.get_parquet_rows(f"orderflow/intraday_1m/{sym}.parquet")
    if not rows:
        return _err(f"No intraday 1m orderflow found for {sym}", status_code=404)
    dts = sorted({str(r.get("dt") or "")[:10] for r in rows if r.get("dt")})
    keep = set(dts[-days:])
    filtered = [r for r in rows if str(r.get("dt") or "")[:10] in keep]
    filtered.sort(key=lambda r: str(r.get("ts") or ""))
    if len(filtered) > 2000:
        filtered = filtered[-2000:]
    return _ok(
        {"symbol": sym, "days": sorted(keep), "count": len(filtered), "rows": filtered},
        source=rsrc,
    )


@app.get("/api/v1/data/quality")
async def api_v1_data_quality():
    doc, src = r2.get_json("reports/data_quality.json", os.path.join(DATA_DIR, "data_quality.json"))
    if not doc:
        return _err("data_quality.json not found yet", status_code=404)
    return _ok(doc, source=src)


# ── /api/v1/ Workspace CRUD (SQLite persisted, write-auth) ───

@app.get("/api/v1/workspace/params/{symbol}")
async def api_v1_get_params(symbol: str):
    row = store.get_symbol_params(symbol)
    return _ok(row or {"symbol": symbol.strip(), "params": None, "updated_at": None}, source="sqlite")


@app.put("/api/v1/workspace/params/{symbol}")
async def api_v1_put_params(symbol: str, request: Request):
    require_api_key(request)
    body = await request.json()
    params = body.get("params") if isinstance(body, dict) and "params" in body else body
    if not isinstance(params, dict):
        return _err("params must be a JSON object", status_code=400)
    saved = store.upsert_symbol_params(symbol, params)
    return _ok(saved, source="sqlite")


@app.get("/api/v1/workspace/predictions")
async def api_v1_list_predictions(symbol: Optional[str] = Query(None), status: Optional[str] = Query(None)):
    return _ok(store.list_predictions(symbol=symbol, status=status), source="sqlite")


@app.post("/api/v1/workspace/predictions")
async def api_v1_create_prediction(request: Request):
    require_api_key(request)
    body = await request.json()
    if not isinstance(body, dict) or not body.get("symbol"):
        return _err("symbol is required", status_code=400)
    return _ok(store.create_prediction(body), source="sqlite", status_code=201)


@app.delete("/api/v1/workspace/predictions/{pred_id}")
async def api_v1_delete_prediction(pred_id: int, request: Request):
    require_api_key(request)
    if not store.delete_prediction(pred_id):
        return _err("prediction not found", status_code=404)
    return _ok({"deleted": pred_id}, source="sqlite")


@app.get("/api/v1/workspace/notes/{symbol}")
async def api_v1_list_notes(symbol: str):
    return _ok(store.list_notes(symbol), source="sqlite")


@app.post("/api/v1/workspace/notes/{symbol}")
async def api_v1_create_note(symbol: str, request: Request):
    require_api_key(request)
    body = await request.json()
    content = (body or {}).get("content", "").strip()
    if not content:
        return _err("content is required", status_code=400)
    return _ok(store.create_note(symbol, content, tag=body.get("tag", "研报")), source="sqlite", status_code=201)


@app.delete("/api/v1/workspace/notes/{note_id}")
async def api_v1_delete_note(note_id: int, request: Request):
    require_api_key(request)
    if not store.delete_note(note_id):
        return _err("note not found", status_code=404)
    return _ok({"deleted": note_id}, source="sqlite")


@app.get("/api/v1/workspace/custom-strategies")
async def api_v1_list_custom_strategies():
    return _ok(store.list_custom_strategies(), source="sqlite")


@app.post("/api/v1/workspace/custom-strategies")
async def api_v1_create_custom_strategy(request: Request):
    require_api_key(request)
    body = await request.json()
    name = (body or {}).get("name", "").strip()
    config = (body or {}).get("config")
    if not name or not isinstance(config, dict):
        return _err("name and config object are required", status_code=400)
    return _ok(
        store.create_custom_strategy(
            name=name, config=config, stage=body.get("stage", "v6"), description=body.get("description", "")
        ),
        source="sqlite",
        status_code=201,
    )


@app.delete("/api/v1/workspace/custom-strategies/{strat_id}")
async def api_v1_delete_custom_strategy(strat_id: int, request: Request):
    require_api_key(request)
    if not store.delete_custom_strategy(strat_id):
        return _err("custom strategy not found", status_code=404)
    return _ok({"deleted": strat_id}, source="sqlite")


# ── Legacy Compatibility (/api/run_strategy) ─────────────────

async def calculate_signals(symbol: str, tf: str, config: dict | None = None):
    bars, _src = r2.get_bars(symbol, tf=tf, local_data_dir=DATA_DIR)
    if not bars:
        return {"error": f"Data not found for {symbol}_{tf}"}
    try:
        cfg = config or {}
        stage = cfg.get("stage", "v1")
        if stage == "v6":
            preset_id = cfg.get("v6_preset", "v6e_full_czsc")
            preset = v6.V6_PRESET_MAP.get(preset_id, v6.V6_PRESETS[-1])
            sim = v6.simulate_czsc_v6(bars, preset["config"])
            return {
                "symbol": symbol, "interval": tf, "stage": "v6", "v6_preset": preset["id"],
                "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "bi": sim["bis"], "ubi": sim["ubi"], "wk_zs": sim["wk_zss"],
                "trades": sim["trades"], "exit_counts": sim["exit_counts"],
                "markers": _build_markers("v6", sim["signals"]),
            }
        if stage == "v5":
            mid = cfg.get("v5_method", "v5b_wk_trend_d_bs")
            res = v5.analyze_czsc_v5(bars, method_id=mid)
            return {
                "symbol": symbol, "interval": tf, "stage": "v5", "v5_method": mid,
                "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "bi": res["bis"], "ubi": res["ubi"], "wk_zs": res["wk_zss"],
                "markers": _build_markers("v5", res["signals"], v5.V5_PRESET_MAP[mid]["short_tag"]),
            }
        if stage == "v4":
            mid = cfg.get("v4_method", "v4b_vol_bs2")
            res = v4.analyze_czsc_v4(bars, method_id=mid)
            return {
                "symbol": symbol, "interval": tf, "stage": "v4", "v4_method": mid,
                "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "bi": res["bis"], "ubi": res["ubi"], "zs": res["zss"],
                "markers": _build_markers("v4", res["signals"], v4.V4_PRESET_MAP[mid]["short_tag"]),
            }
        if stage == "v3":
            mid = cfg.get("v3_method", "v3e_three_bi")
            res = v3.analyze_czsc_v3(bars, method_id=mid)
            return {
                "symbol": symbol, "interval": tf, "stage": "v3", "v3_method": mid,
                "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "bi": res["bis"], "ubi": res["ubi"], "zs": res["zss"],
                "markers": _build_markers("v3", res["signals"]),
            }
        if stage == "v2":
            mid = cfg.get("v2_method", "v2a_pause")
            res = v2.analyze_czsc_v2(bars, method_id=mid)
            return {
                "symbol": symbol, "interval": tf, "stage": "v2", "v2_method": mid,
                "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "bi": res["bis"], "ubi": res["ubi"],
                "markers": _build_markers("v2", res["signals"], v2.V2_PRESET_MAP[mid]["short_tag"]),
            }
        res = v1.analyze_czsc_v1(bars, cfg)
        return {
            "symbol": symbol, "interval": tf,
            "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "config": res["config"], "bi": res["bis"], "ubi": res["ubi"],
            "markers": _build_markers("v1", res["signals"]),
        }
    except Exception as exc:
        return {"error": str(exc)}


@app.post("/api/run_strategy")
async def run_strategy(request: Request):
    payload = await request.json()
    symbol = payload.get("symbol", "AAPL")
    tf = payload.get("timeframe", "1d")
    cfg = {
        "stage": payload.get("stage", "v1"),
        "v2_method": payload.get("v2_method", "v2a_pause"),
        "v3_method": payload.get("v3_method", "v3e_three_bi"),
        "v4_method": payload.get("v4_method", "v4b_vol_bs2"),
        "v5_method": payload.get("v5_method", "v5b_wk_trend_d_bs"),
        "v6_preset": payload.get("v6_preset", "v6e_full_czsc"),
        "enable_include": payload.get("enable_include", True),
        "min_bi_len": payload.get("min_bi_len", 6),
        "fx_strength": payload.get("fx_strength", "all"),
    }
    result = await calculate_signals(symbol, tf, cfg)
    if "error" in result:
        return JSONResponse(status_code=400, content={"message": result["error"]})
    return JSONResponse(content={"status": "success", "data": result})


# Mount static frontend last
app.mount("/", StaticFiles(directory=SCRIPT_DIR, html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), reload=True)
