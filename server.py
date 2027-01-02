#!/usr/bin/env python3
"""StockDataSave FastAPI backend — R2 Parquet lake + authoritative CZSC V1~V6 + Workspace CRUD."""

from __future__ import annotations

import hmac
import math
import os
import secrets
import sys
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from statistics import mean
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from fastapi import Depends, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import auth_utils as auth
import email_service as emsvc
import paper_engine as pe
import r2_storage as r2s
import strategy_review as srev
import strategy_sandbox as sbox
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
store = WorkspaceStore(_db_path, database_url=os.environ.get("DATABASE_URL"))
_FALLBACK_JWT_SECRET = secrets.token_urlsafe(32)


def _jwt_secret() -> str:
    return (
        os.environ.get("JWT_SECRET", "").strip()
        or os.environ.get("ADMIN_API_KEY", "").strip()
        or _FALLBACK_JWT_SECRET
    )


def get_optional_user(request: Request) -> Optional[Dict[str, Any]]:
    auth_hdr = request.headers.get("Authorization", "").strip()
    token = ""
    if auth_hdr.lower().startswith("bearer "):
        token = auth_hdr[7:].strip()
    x_key = request.headers.get("X-API-Key", "").strip()

    if token.startswith(auth.API_KEY_PREFIX):
        return store.authenticate_api_key(auth.hash_api_key(token))
    if x_key.startswith(auth.API_KEY_PREFIX):
        return store.authenticate_api_key(auth.hash_api_key(x_key))
    if token:
        payload = auth.verify_access_token(token, _jwt_secret())
        if payload and payload.get("sub") is not None:
            user = store.get_user_by_id(int(payload["sub"]))
            if user and user.get("is_active"):
                return user
    return None


def require_user(request: Request) -> Dict[str, Any]:
    user = get_optional_user(request)
    if not user:
        raise PermissionError("Authentication required")
    return user


def resolve_workspace_actor(request: Request, write: bool = False) -> int:
    user = get_optional_user(request)
    if user:
        return int(user["id"])
    if write:
        expected = os.environ.get("ADMIN_API_KEY", "").strip()
        if expected:
            provided = request.headers.get("X-API-Key", "").strip()
            if not provided or not hmac.compare_digest(provided, expected):
                raise PermissionError("Authentication required")
    return 0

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
    db_info = store.health_info()
    u_stats = r2.get_universe_stats()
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
            "universe_symbols": int(u_stats.get("total_symbols") or 0),
            "db_ready": bool(db_info.get("connected")),
            "db_backend": db_info.get("backend"),
            "db_connected": bool(db_info.get("connected")),
            "users_count": int(db_info.get("users_count") or 0),
            "auth_enabled": True,
            "email_otp_enabled": emsvc.is_email_configured(),
        },
        source="r2" if stats.get("connected") else "local",
    )


# ── /api/v1/ Auth, Email OTP & Personal API Keys ─────────────

OTP_TTL_MINUTES = 10
OTP_COOLDOWN_SECONDS = 60


@app.get("/api/v1/auth/config")
async def api_v1_auth_config():
    return _ok(
        {
            "min_password_length": auth.MIN_PASSWORD_LENGTH,
            "email_otp_enabled": emsvc.is_email_configured(),
            "otp_ttl_minutes": OTP_TTL_MINUTES,
            "cooldown_seconds": OTP_COOLDOWN_SECONDS,
            "email_status": emsvc.get_email_status(),
        },
        source="config",
    )


@app.post("/api/v1/auth/send-code")
async def api_v1_auth_send_code(request: Request):
    from datetime import timedelta
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    purpose = str(body.get("purpose") or "").strip().lower()
    if purpose not in auth.OTP_PURPOSES:
        return _err("Invalid OTP purpose", status_code=400)

    if purpose == "change_password":
        user = require_user(request)
        email = auth.normalize_email(user["email"])
    else:
        email = auth.normalize_email(body.get("email", ""))
        if not auth.validate_email(email):
            return _err("请输入有效的邮箱地址", status_code=400)
        exists = bool(store.get_user_by_email(email))
        if purpose == "register" and exists:
            return _err("该邮箱已注册，请直接登录", status_code=409)
        if purpose == "reset_password" and not exists:
            return _err("该邮箱尚未注册", status_code=404)

    if not emsvc.is_email_configured():
        return _err("邮箱发信服务尚未配置，请联系管理员添加 Gmail SMTP 应用专用密码 (SMTP_USER / SMTP_PASS)", status_code=503)

    last_ts = store.latest_otp_created_at(email, purpose)
    if last_ts:
        try:
            dt_last = datetime.strptime(last_ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            elapsed = (datetime.now(timezone.utc) - dt_last).total_seconds()
            if elapsed < OTP_COOLDOWN_SECONDS:
                wait_s = max(1, int(OTP_COOLDOWN_SECONDS - elapsed))
                return _err(f"发送过于频繁，请 {wait_s} 秒后再试", status_code=429)
        except ValueError:
            pass

    code = auth.generate_otp_code()
    code_hash = auth.hash_otp_code(email, purpose, code, _jwt_secret())
    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=OTP_TTL_MINUTES)).strftime("%Y-%m-%dT%H:%M:%SZ")
    store.create_email_otp(email, purpose, code_hash, expires_at)
    try:
        emsvc.send_otp_email(email, code, purpose, ttl_minutes=OTP_TTL_MINUTES)
    except Exception as exc:
        return _err(f"邮件发送失败：{str(exc)[:140]}", status_code=502)

    return _ok(
        {
            "sent": True,
            "email": email,
            "purpose": purpose,
            "ttl_minutes": OTP_TTL_MINUTES,
            "cooldown_seconds": OTP_COOLDOWN_SECONDS,
        },
        source="smtp",
    )


@app.post("/api/v1/auth/register")
async def api_v1_auth_register(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    email = auth.normalize_email(body.get("email", ""))
    password = str(body.get("password", ""))
    if not auth.validate_email(email):
        return _err("请输入有效的邮箱地址", status_code=400)
    pw_err = auth.validate_password(password)
    if pw_err:
        return _err(pw_err, status_code=400)
    if store.get_user_by_email(email):
        return _err("该邮箱已注册，请直接登录", status_code=409)

    if emsvc.is_email_configured():
        code = str(body.get("code") or "").strip()
        if not code:
            return _err("请输入邮箱验证码", status_code=400)
        ok_otp, otp_err = store.verify_and_consume_otp(email, "register", auth.hash_otp_code(email, "register", code, _jwt_secret()))
        if not ok_otp:
            return _err(otp_err, status_code=400)

    display_name = auth.normalize_display_name(body.get("display_name"), email)
    pw_hash = auth.hash_password(password)
    user = store.create_user(email=email, display_name=display_name, password_hash=pw_hash)
    token = auth.create_access_token(user, _jwt_secret())
    return _ok({"token": token, "user": user, "db_backend": store.backend_name}, source=store.backend_name, status_code=201)


@app.post("/api/v1/auth/reset-password")
async def api_v1_auth_reset_password(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    email = auth.normalize_email(body.get("email", ""))
    code = str(body.get("code") or "").strip()
    new_pw = str(body.get("new_password") or "")
    if not auth.validate_email(email):
        return _err("请输入有效的邮箱地址", status_code=400)
    pw_err = auth.validate_password(new_pw)
    if pw_err:
        return _err(pw_err, status_code=400)
    if not code:
        return _err("请输入邮箱验证码", status_code=400)
    if not store.get_user_by_email(email):
        return _err("该邮箱尚未注册", status_code=404)

    ok_otp, otp_err = store.verify_and_consume_otp(
        email, "reset_password", auth.hash_otp_code(email, "reset_password", code, _jwt_secret())
    )
    if not ok_otp:
        return _err(otp_err, status_code=400)

    updated = store.update_user_password_by_email(email, auth.hash_password(new_pw))
    if not updated:
        return _err("重置失败，账户不存在", status_code=404)
    return _ok({"reset": True, "email": email, "message": "密码已重置，请使用新密码登录"}, source=store.backend_name)


@app.post("/api/v1/auth/login")
async def api_v1_auth_login(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    email = auth.normalize_email(body.get("email", ""))
    password = str(body.get("password", ""))
    rec = store.get_user_by_email(email, include_secret=True)
    if not rec or not rec.get("is_active") or not auth.verify_password(password, rec.get("password_hash", "")):
        return _err("邮箱或密码错误", status_code=401)
    user = store._public_user(rec)
    token = auth.create_access_token(user, _jwt_secret())
    return _ok({"token": token, "user": user, "db_backend": store.backend_name}, source=store.backend_name)


@app.get("/api/v1/auth/me")
async def api_v1_auth_me(request: Request):
    user = require_user(request)
    keys = store.list_api_keys(int(user["id"]))
    active_cnt = sum(1 for k in keys if not k.get("revoked_at"))
    return _ok(
        {
            "user": user,
            "db_backend": store.backend_name,
            "active_api_keys": active_cnt,
        },
        source=store.backend_name,
    )


@app.patch("/api/v1/auth/me")
async def api_v1_auth_update_me(request: Request):
    user = require_user(request)
    uid = int(user["id"])
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    new_name = body.get("display_name")
    new_pw = body.get("new_password")
    dn_clean = str(new_name).strip()[:40] if new_name is not None and str(new_name).strip() else None
    pw_hash = None
    if new_pw:
        pw_err = auth.validate_password(str(new_pw))
        if pw_err:
            return _err(pw_err, status_code=400)
        email_code = str(body.get("email_code") or "").strip()
        if email_code:
            em = auth.normalize_email(user["email"])
            ok_otp, otp_err = store.verify_and_consume_otp(
                em, "change_password", auth.hash_otp_code(em, "change_password", email_code, _jwt_secret())
            )
            if not ok_otp:
                return _err(otp_err, status_code=400)
        else:
            cur_pw = str(body.get("current_password") or "")
            full = store.get_user_by_id(uid, include_secret=True)
            if not full or not auth.verify_password(cur_pw, full.get("password_hash", "")):
                return _err("当前密码不正确（或改用邮箱验证码修改）", status_code=401)
        pw_hash = auth.hash_password(str(new_pw))
    updated = store.update_user_profile(uid, display_name=dn_clean, password_hash=pw_hash)
    return _ok({"user": updated}, source=store.backend_name)


@app.get("/api/v1/auth/api-keys")
async def api_v1_auth_list_keys(request: Request):
    user = require_user(request)
    return _ok({"keys": store.list_api_keys(int(user["id"]))}, source=store.backend_name)


@app.post("/api/v1/auth/api-keys")
async def api_v1_auth_create_key(request: Request):
    user = require_user(request)
    body = await request.json()
    label = str((body or {}).get("label") or "Trading Bot").strip()[:60]
    scopes = str((body or {}).get("scopes") or "paper:trade,strategy:write").strip()[:120]
    raw_key, key_prefix, key_hash = auth.generate_api_key()
    rec = store.create_api_key(int(user["id"]), label=label, key_prefix=key_prefix, key_hash=key_hash, scopes=scopes)
    return _ok({"key": rec, "raw_api_key": raw_key}, source=store.backend_name, status_code=201)


@app.delete("/api/v1/auth/api-keys/{key_id}")
async def api_v1_auth_revoke_key(key_id: int, request: Request):
    user = require_user(request)
    if not store.revoke_api_key(int(user["id"]), key_id):
        return _err("API key not found or already revoked", status_code=404)
    return _ok({"revoked": key_id}, source=store.backend_name)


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


def _fetch_on_demand_1m(symbol: str) -> List[Dict[str, Any]]:
    """Fetch 7d 1m bars on demand for non-core US tickers (Alpaca SIP first, yfinance fallback)."""
    sym = str(symbol or "").strip().upper()
    if not sym or sym.endswith((".SS", ".SZ", "-USD")):
        return []
    import requests
    from datetime import timedelta

    ak = (os.environ.get("ALPACA_API_KEY") or os.environ.get("APCA_API_KEY_ID") or "").strip()
    sk = (os.environ.get("ALPACA_SECRET_KEY") or os.environ.get("APCA_API_SECRET_KEY") or "").strip()
    if ak and sk:
        try:
            now = datetime.now(timezone.utc)
            end_iso = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
            start_iso = (now - timedelta(days=7)).strftime("%Y-%m-%dT00:00:00Z")
            resp = requests.get(
                "https://data.alpaca.markets/v2/stocks/bars",
                params={
                    "symbols": sym,
                    "timeframe": "1Min",
                    "start": start_iso,
                    "end": end_iso,
                    "adjustment": "all",
                    "feed": os.environ.get("ALPACA_DATA_FEED", "sip"),
                    "limit": 10000,
                },
                headers={"APCA-API-KEY-ID": ak, "APCA-API-SECRET-KEY": sk},
                timeout=15,
            )
            if resp.status_code == 200:
                raw_bars = ((resp.json().get("bars") or {}).get(sym)) or []
                out = []
                for r in raw_bars:
                    t_raw = str(r.get("t") or "").replace("T", " ").replace("Z", "")[:19]
                    if len(t_raw) < 19:
                        continue
                    ts = int(datetime.strptime(t_raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
                    out.append({
                        "date": t_raw,
                        "time": ts,
                        "open": float(r["o"]),
                        "high": float(r["h"]),
                        "low": float(r["l"]),
                        "close": float(r["c"]),
                        "volume": float(r.get("v", 0.0)),
                    })
                if out:
                    out.sort(key=lambda b: b["time"])
                    return out
        except Exception:
            pass
    try:
        import yfinance as yf
        df = yf.Ticker(sym).history(period="5d", interval="1m", auto_adjust=True)
        if df is not None and not df.empty:
            out = []
            for idx, row in df.iterrows():
                ts = int(idx.to_pydatetime().astimezone(timezone.utc).timestamp())
                dt_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                out.append({
                    "date": dt_str,
                    "time": ts,
                    "open": float(row["Open"]),
                    "high": float(row["High"]),
                    "low": float(row["Low"]),
                    "close": float(row["Close"]),
                    "volume": float(row.get("Volume", 0.0)),
                })
            return out
    except Exception:
        pass
    return []


@app.get("/api/v1/market/universe/stats")
async def api_v1_market_universe_stats():
    stats = dict(r2.get_universe_stats() or {})
    cache_stats = r2.get_1m_cache_stats(max_cache_mb=300.0)
    stats["one_min_cache"] = cache_stats
    return _ok(stats, source="r2" if stats.get("total_symbols") else "empty")


@app.get("/api/v1/market/search")
async def api_v1_market_search(
    q: str = Query(""),
    market: str = Query("all"),
    limit: int = Query(25, ge=1, le=100),
):
    query = str(q or "").strip().lower()
    mkt_filter = str(market or "all").strip().lower()
    catalog = r2.get_universe_catalog()
    src = "r2"
    if not catalog:
        wl, src = r2.get_json("meta/watch_list.json", os.path.join(SCRIPT_DIR, "watch_list.json"))
        mi, _ = r2.get_json("meta/market_info.json", os.path.join(DATA_DIR, "market_info.json"))
        mi = mi if isinstance(mi, dict) else {}
        catalog = []
        if isinstance(wl, dict):
            cmap = {"stocks": ("us_stock", "US"), "etfs": ("us_etf", "US"), "cn_stocks": ("cn_stock", "CN"), "crypto": ("crypto", "CRYPTO")}
            for k, (mk, ex) in cmap.items():
                for sym in wl.get(k, []) or []:
                    su = str(sym).upper()
                    info = mi.get(sym) or mi.get(su) or {}
                    catalog.append({"s": su, "n": str(info.get("shortName") or su), "m": mk, "ex": ex, "c": None, "dt": ""})

    ranked: List[Tuple[int, Dict[str, Any]]] = []
    for item in catalog:
        sym = str(item.get("s") or "").upper()
        name = str(item.get("n") or sym)
        mk = str(item.get("m") or "")
        if mkt_filter != "all" and mk != mkt_filter:
            continue
        if not query:
            ranked.append((0 if item.get("core") else 5, item))
            continue
        sl = sym.lower()
        nl = name.lower()
        if sl == query:
            score = 0
        elif sl.startswith(query):
            score = 1
        elif query in sl:
            score = 2
        elif nl.startswith(query):
            score = 3
        elif query in nl:
            score = 4
        else:
            continue
        if item.get("core"):
            score = max(0, score)
        ranked.append((score, item))

    ranked.sort(key=lambda pair: (pair[0], 0 if pair[1].get("core") else 1, str(pair[1].get("s") or "")))
    out_items = [
        {
            "symbol": it.get("s"),
            "name": it.get("n"),
            "market": it.get("m"),
            "exchange": it.get("ex"),
            "last_close": it.get("c"),
            "last_date": it.get("dt"),
            "core": bool(it.get("core")),
        }
        for _sc, it in ranked[:limit]
    ]
    return _ok(
        {
            "query": q,
            "total_universe": len(catalog),
            "count": len(out_items),
            "items": out_items,
        },
        source=src,
    )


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
    if not bars and tf == "1m" and r2.is_configured():
        fetched = _fetch_on_demand_1m(sym)
        if fetched:
            try:
                r2.put_1m_cache_bars(sym, fetched, max_cache_mb=300.0)
                src = "r2_1m_cache"
            except Exception:
                src = "on_demand"
            bars = fetched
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


# ── Split-Adjusted High-Precision Volume Profile & CYQ Engine ──

_VP_1M_CACHE: "OrderedDict[str, Optional[Dict[str, Any]]]" = OrderedDict()
_VP_1M_LOCK = threading.Lock()
_VP_1M_MAX = 8


def _compute_value_area(counts: np.ndarray, centers: np.ndarray, pct: float = 0.70) -> Tuple[float, float, float]:
    total = float(counts.sum())
    if total <= 0 or len(counts) == 0:
        return 0.0, 0.0, 0.0
    poc_idx = int(np.argmax(counts))
    poc_px = float(centers[poc_idx])
    target = total * pct
    acc = float(counts[poc_idx])
    lo = poc_idx
    hi = poc_idx
    n = len(counts)
    while acc < target and (lo > 0 or hi < n - 1):
        lv = float(counts[lo - 1]) if lo > 0 else -1.0
        hv = float(counts[hi + 1]) if hi < n - 1 else -1.0
        if hv >= lv and hi < n - 1:
            hi += 1
            acc += hv
        elif lo > 0:
            lo -= 1
            acc += lv
        else:
            break
    return poc_px, float(centers[hi]), float(centers[lo])


def _load_adjusted_1m_arrays(sym: str) -> Optional[Dict[str, Any]]:
    key = sym.strip().upper()
    with _VP_1M_LOCK:
        if key in _VP_1M_CACHE:
            _VP_1M_CACHE.move_to_end(key)
            return _VP_1M_CACHE[key]

    try:
        tbl = r2.get_parquet_table(f"orderflow/intraday_1m/{key}.parquet")
    except Exception:
        tbl = None

    if tbl is None or tbl.num_rows == 0:
        with _VP_1M_LOCK:
            _VP_1M_CACHE[key] = None
            if len(_VP_1M_CACHE) > _VP_1M_MAX:
                _VP_1M_CACHE.popitem(last=False)
        return None

    col_names = set(tbl.column_names)
    dts_raw = np.asarray(tbl.column("dt").to_numpy(zero_copy_only=False), dtype=str)
    dts_raw = np.array([d[:10] for d in dts_raw], dtype="U10")
    order = np.argsort(dts_raw, kind="mergesort")
    dts = dts_raw[order]

    def _fcol(name: str) -> np.ndarray:
        if name not in col_names:
            return np.zeros(len(order), dtype=np.float64)
        arr = np.asarray(tbl.column(name).to_numpy(zero_copy_only=False), dtype=np.float64)
        arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
        return arr[order]

    op = _fcol("open")
    hi = _fcol("high")
    lo = _fcol("low")
    cl = _fcol("close")
    vl = _fcol("volume")
    bv = _fcol("buy_vol")
    sv = _fcol("sell_vol")
    tp_raw = (op + hi + lo + cl) * 0.25

    valid = (tp_raw > 0) & (cl > 0) & (vl > 0)
    dts = dts[valid]
    cl = cl[valid]
    tp_raw = tp_raw[valid]
    vl = vl[valid]
    bv = bv[valid]
    sv = sv[valid]
    if len(dts) == 0:
        return None

    # Build daily close lookup for exact per-day split/dividend adjustment
    daily_bars, _ = r2.get_bars(key, tf="1d", local_data_dir=DATA_DIR)
    adj_close_map: Dict[str, float] = {}
    for b in daily_bars:
        bd = str(b.get("date") or "")[:10]
        bc = float(b.get("close") or 0.0)
        if bd and bc > 0:
            adj_close_map[bd] = bc

    unique_dts, start_idx, counts = np.unique(dts, return_index=True, return_counts=True)
    end_idx = start_idx + counts
    factors = np.ones(len(dts), dtype=np.float64)
    day_ref_close = np.zeros(len(unique_dts), dtype=np.float64)
    day_adj_vol = np.zeros(len(unique_dts), dtype=np.float64)

    for i, dt_s in enumerate(unique_dts):
        s_i = int(start_idx[i])
        e_i = int(end_idx[i])
        raw_c = float(cl[e_i - 1])
        adj_c = adj_close_map.get(str(dt_s), raw_c)
        fac = (adj_c / raw_c) if (raw_c > 0 and adj_c > 0) else 1.0
        if not (0.01 <= fac <= 100.0):
            fac = 1.0
        factors[s_i:e_i] = fac
        day_ref_close[i] = raw_c * fac
        day_adj_vol[i] = float(vl[s_i:e_i].sum()) / fac

    tp = tp_raw * factors
    vol = vl / factors
    buy_vol = bv / factors
    sell_vol = sv / factors

    payload = {
        "dts": dts,
        "unique_dts": unique_dts,
        "start_idx": start_idx,
        "end_idx": end_idx,
        "day_ref_close": day_ref_close,
        "day_adj_vol": day_adj_vol,
        "tp": tp,
        "vol": vol,
        "buy_vol": buy_vol,
        "sell_vol": sell_vol,
    }
    with _VP_1M_LOCK:
        _VP_1M_CACHE[key] = payload
        _VP_1M_CACHE.move_to_end(key)
        if len(_VP_1M_CACHE) > _VP_1M_MAX:
            _VP_1M_CACHE.popitem(last=False)
    return payload


def _lookup_float_shares(sym: str) -> Optional[float]:
    mi, _ = r2.get_json("meta/market_info.json", os.path.join(DATA_DIR, "market_info.json"))
    if not isinstance(mi, dict):
        return None
    entry = mi.get(sym) or mi.get(sym.upper()) or {}
    fs = entry.get("floatShares") or entry.get("totalShares")
    try:
        val = float(fs)
        return val if val > 0 else None
    except (TypeError, ValueError):
        return None


def _compute_daily_triangular_profile(
    bars: List[Dict[str, Any]],
    mode: str,
    start_dt: str,
    end_dt: str,
    bins: int,
    float_shares: Optional[float],
) -> Dict[str, Any]:
    if end_dt:
        bars = [b for b in bars if str(b.get("date") or "")[:10] <= end_dt]
    if mode == "vp":
        sliced = [b for b in bars if (not start_dt or str(b.get("date") or "")[:10] >= start_dt)]
        if len(sliced) < 2:
            sliced = bars[-90:]
    else:
        sliced = bars[-252:]

    sliced = [b for b in sliced if float(b.get("high") or 0) > 0 and float(b.get("low") or 0) > 0 and float(b.get("volume") or 0) > 0]
    if not sliced:
        return {"levels": [], "bars_used": 0}

    min_p = min(float(b["low"]) for b in sliced)
    max_p = max(float(b["high"]) for b in sliced)
    if max_p <= min_p:
        max_p = min_p * 1.01 + 0.01
    pad = (max_p - min_p) * 0.005
    lo_edge = max(0.0, min_p - pad)
    hi_edge = max_p + pad
    edges = np.linspace(lo_edge, hi_edge, bins + 1)
    centers = 0.5 * (edges[:-1] + edges[1:])
    step = float(edges[1] - edges[0])

    vols_arr = np.array([float(b["volume"]) for b in sliced], dtype=np.float64)
    med_vol = float(np.median(vols_arr)) if len(vols_arr) > 0 else 1.0
    hist = np.zeros(bins, dtype=np.float64)

    for b in sliced:
        bl = float(b["low"])
        bh = float(b["high"])
        bo = float(b["open"])
        bc = float(b["close"])
        bv = float(b["volume"])
        mid = (bo + bh + bl + bc) * 0.25
        if mode == "cyq":
            if float_shares and float_shares > 0:
                to = min(0.30, max(0.001, bv / float_shares))
            else:
                to = float(np.clip(0.02 * (bv / max(med_vol, 1.0)), 0.005, 0.15))
            hist *= (1.0 - to)
        mask = (centers >= bl - step * 0.5) & (centers <= bh + step * 0.5)
        idxs = np.nonzero(mask)[0]
        if len(idxs) == 0:
            bi = int(np.clip(np.searchsorted(edges, mid) - 1, 0, bins - 1))
            hist[bi] += bv
        elif len(idxs) == 1:
            hist[idxs[0]] += bv
        else:
            c_sub = centers[idxs]
            half_span = max((bh - bl) * 0.5, step)
            # Triangular density peaked at OHLC/4 average price
            w = np.maximum(0.08, 1.0 - np.abs(c_sub - mid) / (half_span + step * 0.5))
            hist[idxs] += bv * (w / w.sum())

    total = float(hist.sum())
    poc, vah, val = _compute_value_area(hist, centers, 0.70)
    ref_close = float(sliced[-1]["close"])
    avg_cost = float((hist * centers).sum() / total) if total > 0 else ref_close
    profit_pct = float(hist[centers <= ref_close].sum() / total * 100.0) if total > 0 else 0.0
    levels = [
        {"price": round(float(centers[i]), 4), "volume": round(float(hist[i]), 2), "buy_vol": 0.0, "sell_vol": 0.0, "delta": 0.0}
        for i in range(bins)
        if hist[i] > 0
    ]
    return {
        "levels": levels,
        "poc": round(poc, 4),
        "vah": round(vah, 4),
        "val": round(val, 4),
        "avg_cost": round(avg_cost, 4),
        "ref_close": round(ref_close, 4),
        "profit_ratio_pct": round(profit_pct, 1),
        "has_delta": False,
        "step": round(step, 4),
        "bars_used": len(sliced),
        "start": str(sliced[0]["date"])[:10],
        "end": str(sliced[-1]["date"])[:10],
        "source": "daily_triangular",
    }


@app.get("/api/v1/market/volume-profile")
async def api_v1_volume_profile(
    symbol: str = Query(..., min_length=1),
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    mode: str = Query("vp"),
    bins: int = Query(72, ge=24, le=160),
):
    sym = symbol.strip().upper()
    m = mode.strip().lower()
    if m not in ("vp", "cyq"):
        return _err("mode must be 'vp' or 'cyq'", status_code=400)
    s_dt = start.strip()[:10] if start else ""
    e_dt = end.strip()[:10] if end else ""

    arr = _load_adjusted_1m_arrays(sym)
    float_shares = _lookup_float_shares(sym)

    if arr is None:
        bars, bsrc = r2.get_bars(sym, tf="1d", local_data_dir=DATA_DIR)
        if not bars:
            return _err(f"No bar data found for {sym}", status_code=404)
        res = _compute_daily_triangular_profile(bars, m, s_dt, e_dt, bins, float_shares)
        res.update({"symbol": sym, "mode": m})
        return _ok(res, source=bsrc)

    u_dts = arr["unique_dts"]
    if len(u_dts) == 0:
        return _err(f"Empty 1m data for {sym}", status_code=404)

    di_end = int(np.searchsorted(u_dts, e_dt, side="right")) if e_dt else len(u_dts)
    di_end = max(1, min(len(u_dts), di_end))
    if m == "vp":
        if s_dt:
            di_start = int(np.searchsorted(u_dts, s_dt, side="left"))
        else:
            di_start = max(0, di_end - 90)
        if di_start >= di_end:
            di_start = max(0, di_end - 90)
    else:
        di_start = max(0, di_end - 252)

    i0 = int(arr["start_idx"][di_start])
    i1 = int(arr["end_idx"][di_end - 1])
    tp_s = arr["tp"][i0:i1]
    vl_s = arr["vol"][i0:i1]
    bv_s = arr["buy_vol"][i0:i1]
    sv_s = arr["sell_vol"][i0:i1]
    if len(tp_s) == 0:
        return _err(f"No 1m data in requested range for {sym}", status_code=404)

    min_p = float(tp_s.min())
    max_p = float(tp_s.max())
    if max_p <= min_p:
        max_p = min_p * 1.01 + 0.01
    pad = (max_p - min_p) * 0.005
    edges = np.linspace(max(0.0, min_p - pad), max_p + pad, bins + 1)
    centers = 0.5 * (edges[:-1] + edges[1:])
    step = float(edges[1] - edges[0])

    if m == "vp":
        hist, _ = np.histogram(tp_s, bins=edges, weights=vl_s)
        b_hist, _ = np.histogram(tp_s, bins=edges, weights=bv_s)
        s_hist, _ = np.histogram(tp_s, bins=edges, weights=sv_s)
        tot_vol = float(hist.sum())
        dir_cov = float((b_hist.sum() + s_hist.sum()) / max(tot_vol, 1.0))
        has_delta = dir_cov >= 0.10
        src_label = "databento_1m_tbbo" if has_delta else "databento_1m"
    else:
        day_vols = arr["day_adj_vol"][di_start:di_end]
        med_vol = float(np.median(day_vols)) if len(day_vols) > 0 else 1.0
        hist = np.zeros(bins, dtype=np.float64)
        b_hist = np.zeros(bins, dtype=np.float64)
        s_hist = np.zeros(bins, dtype=np.float64)
        for di in range(di_start, di_end):
            dv = float(arr["day_adj_vol"][di])
            if float_shares and float_shares > 0:
                to = min(0.30, max(0.001, dv / float_shares))
            else:
                to = float(np.clip(0.02 * (dv / max(med_vol, 1.0)), 0.005, 0.15))
            hist *= (1.0 - to)
            b_hist *= (1.0 - to)
            s_hist *= (1.0 - to)
            ds = int(arr["start_idx"][di])
            de = int(arr["end_idx"][di])
            idx_bin = np.clip(np.searchsorted(edges, arr["tp"][ds:de], side="right") - 1, 0, bins - 1)
            hist += np.bincount(idx_bin, weights=arr["vol"][ds:de], minlength=bins)
            b_hist += np.bincount(idx_bin, weights=arr["buy_vol"][ds:de], minlength=bins)
            s_hist += np.bincount(idx_bin, weights=arr["sell_vol"][ds:de], minlength=bins)
        tot_vol = float(hist.sum())
        has_delta = False
        src_label = "databento_1m"

    poc, vah, val = _compute_value_area(hist, centers, 0.70)
    ref_close = float(arr["day_ref_close"][di_end - 1])
    avg_cost = float((hist * centers).sum() / tot_vol) if tot_vol > 0 else ref_close
    profit_pct = float(hist[centers <= ref_close].sum() / tot_vol * 100.0) if tot_vol > 0 else 0.0
    levels = [
        {
            "price": round(float(centers[i]), 4),
            "volume": round(float(hist[i]), 2),
            "buy_vol": round(float(b_hist[i]), 2),
            "sell_vol": round(float(s_hist[i]), 2),
            "delta": round(float(b_hist[i] - s_hist[i]), 2),
        }
        for i in range(bins)
        if hist[i] > 0
    ]
    return _ok(
        {
            "symbol": sym,
            "mode": m,
            "source": src_label,
            "has_delta": has_delta,
            "start": str(u_dts[di_start]),
            "end": str(u_dts[di_end - 1]),
            "bars_used": int(di_end - di_start),
            "step": round(step, 4),
            "poc": round(poc, 4),
            "vah": round(vah, 4),
            "val": round(val, 4),
            "avg_cost": round(avg_cost, 4),
            "ref_close": round(ref_close, 4),
            "profit_ratio_pct": round(profit_pct, 1),
            "levels": levels,
        },
        source="r2",
    )


_VP_SERIES_CACHE: "OrderedDict[Tuple[str, int, int], Dict[str, Any]]" = OrderedDict()
_VP_SERIES_LOCK = threading.Lock()
_VP_SERIES_MAX = 8


@app.get("/api/v1/market/volume-profile/series")
async def api_v1_volume_profile_series(
    symbol: str = Query(..., min_length=1),
    bins: int = Query(180, ge=60, le=240),
    max_days: int = Query(760, ge=60, le=1260),
):
    sym = symbol.strip().upper()
    cache_key = (sym, int(bins), int(max_days))
    with _VP_SERIES_LOCK:
        if cache_key in _VP_SERIES_CACHE:
            _VP_SERIES_CACHE.move_to_end(cache_key)
            return _ok(_VP_SERIES_CACHE[cache_key], source="cache")

    float_shares = _lookup_float_shares(sym)
    arr = _load_adjusted_1m_arrays(sym)

    if arr is not None and len(arr["unique_dts"]) > 0:
        u_dts = arr["unique_dts"]
        di_end = len(u_dts)
        di_start = max(0, di_end - max_days)
        i0 = int(arr["start_idx"][di_start])
        i1 = int(arr["end_idx"][di_end - 1])
        tp_all = arr["tp"][i0:i1]
        min_p = float(tp_all.min())
        max_p = float(tp_all.max())
        if max_p <= min_p:
            max_p = min_p * 1.01 + 0.01
        pad = (max_p - min_p) * 0.005
        edges = np.linspace(max(0.0, min_p - pad), max_p + pad, bins + 1)
        centers = 0.5 * (edges[:-1] + edges[1:])
        step = float(edges[1] - edges[0])

        day_vols = arr["day_adj_vol"][di_start:di_end]
        med_vol = float(np.median(day_vols)) if len(day_vols) > 0 else 1.0

        days_out: List[Dict[str, Any]] = []
        tot_dir_all = 0.0
        tot_vol_all = 0.0
        for di in range(di_start, di_end):
            ds = int(arr["start_idx"][di])
            de = int(arr["end_idx"][di])
            idx_bin = np.clip(np.searchsorted(edges, arr["tp"][ds:de], side="right") - 1, 0, bins - 1)
            vh = np.bincount(idx_bin, weights=arr["vol"][ds:de], minlength=bins)
            bh = np.bincount(idx_bin, weights=arr["buy_vol"][ds:de], minlength=bins)
            sh = np.bincount(idx_bin, weights=arr["sell_vol"][ds:de], minlength=bins)
            nz = np.nonzero(vh > 0)[0]
            sparse_bins = [
                [int(bi), round(float(vh[bi]), 1), round(float(bh[bi]), 1), round(float(sh[bi]), 1)]
                for bi in nz
            ]
            tot_vol_all += float(vh.sum())
            tot_dir_all += float(bh.sum() + sh.sum())
            days_out.append(
                {
                    "dt": str(u_dts[di]),
                    "c": round(float(arr["day_ref_close"][di]), 4),
                    "v": round(float(arr["day_adj_vol"][di]), 2),
                    "b": sparse_bins,
                }
            )
        src_label = "databento_1m_tbbo" if (tot_dir_all / max(tot_vol_all, 1.0)) >= 0.05 else "databento_1m"
        payload = {
            "symbol": sym,
            "source": src_label,
            "bins": int(bins),
            "step": round(step, 4),
            "centers": [round(float(x), 4) for x in centers],
            "float_shares": float_shares,
            "median_vol": round(med_vol, 2),
            "days": days_out,
        }
        with _VP_SERIES_LOCK:
            _VP_SERIES_CACHE[cache_key] = payload
            _VP_SERIES_CACHE.move_to_end(cache_key)
            if len(_VP_SERIES_CACHE) > _VP_SERIES_MAX:
                _VP_SERIES_CACHE.popitem(last=False)
        return _ok(payload, source="r2")

    # Fallback: A-shares / Crypto daily triangular sparse series
    bars, bsrc = r2.get_bars(sym, tf="1d", local_data_dir=DATA_DIR)
    if not bars:
        return _err(f"No bar data found for {sym}", status_code=404)
    sliced = [
        b for b in bars[-max_days:]
        if float(b.get("high") or 0) > 0 and float(b.get("low") or 0) > 0 and float(b.get("volume") or 0) > 0
    ]
    if not sliced:
        return _err(f"No valid daily bars for {sym}", status_code=404)

    min_p = min(float(b["low"]) for b in sliced)
    max_p = max(float(b["high"]) for b in sliced)
    if max_p <= min_p:
        max_p = min_p * 1.01 + 0.01
    pad = (max_p - min_p) * 0.005
    edges = np.linspace(max(0.0, min_p - pad), max_p + pad, bins + 1)
    centers = 0.5 * (edges[:-1] + edges[1:])
    step = float(edges[1] - edges[0])
    vols_arr = np.array([float(b["volume"]) for b in sliced], dtype=np.float64)
    med_vol = float(np.median(vols_arr)) if len(vols_arr) > 0 else 1.0

    days_out = []
    for b in sliced:
        bl = float(b["low"])
        bh = float(b["high"])
        bo = float(b["open"])
        bc = float(b["close"])
        bv = float(b["volume"])
        mid = (bo + bh + bl + bc) * 0.25
        mask = (centers >= bl - step * 0.5) & (centers <= bh + step * 0.5)
        idxs = np.nonzero(mask)[0]
        if len(idxs) == 0:
            bi = int(np.clip(np.searchsorted(edges, mid) - 1, 0, bins - 1))
            sparse_bins = [[bi, round(bv, 1), 0.0, 0.0]]
        elif len(idxs) == 1:
            sparse_bins = [[int(idxs[0]), round(bv, 1), 0.0, 0.0]]
        else:
            c_sub = centers[idxs]
            half_span = max((bh - bl) * 0.5, step)
            w = np.maximum(0.08, 1.0 - np.abs(c_sub - mid) / (half_span + step * 0.5))
            ws = w / w.sum()
            sparse_bins = [[int(idxs[j]), round(float(bv * ws[j]), 1), 0.0, 0.0] for j in range(len(idxs))]
        days_out.append(
            {
                "dt": str(b["date"])[:10],
                "c": round(bc, 4),
                "v": round(bv, 2),
                "b": sparse_bins,
            }
        )

    payload = {
        "symbol": sym,
        "source": "daily_triangular",
        "bins": int(bins),
        "step": round(step, 4),
        "centers": [round(float(x), 4) for x in centers],
        "float_shares": float_shares,
        "median_vol": round(med_vol, 2),
        "days": days_out,
    }
    with _VP_SERIES_LOCK:
        _VP_SERIES_CACHE[cache_key] = payload
        _VP_SERIES_CACHE.move_to_end(cache_key)
        if len(_VP_SERIES_CACHE) > _VP_SERIES_MAX:
            _VP_SERIES_CACHE.popitem(last=False)
    return _ok(payload, source=bsrc)


@app.get("/api/v1/data/quality")
async def api_v1_data_quality():
    doc, src = r2.get_json("reports/data_quality.json", os.path.join(DATA_DIR, "data_quality.json"))
    if not doc:
        return _err("data_quality.json not found yet", status_code=404)
    return _ok(doc, source=src)


# ── /api/v1/ Workspace CRUD (user-scoped, Neon Postgres / SQLite) ───

@app.get("/api/v1/workspace/params/{symbol}")
async def api_v1_get_params(symbol: str, request: Request):
    uid = resolve_workspace_actor(request, write=False)
    row = store.get_symbol_params(symbol, user_id=uid)
    return _ok(row or {"user_id": uid, "symbol": symbol.strip(), "params": None, "updated_at": None}, source=store.backend_name)


@app.put("/api/v1/workspace/params/{symbol}")
async def api_v1_put_params(symbol: str, request: Request):
    uid = resolve_workspace_actor(request, write=True)
    body = await request.json()
    params = body.get("params") if isinstance(body, dict) and "params" in body else body
    if not isinstance(params, dict):
        return _err("params must be a JSON object", status_code=400)
    saved = store.upsert_symbol_params(symbol, params, user_id=uid)
    return _ok(saved, source=store.backend_name)


@app.get("/api/v1/workspace/predictions")
async def api_v1_list_predictions(request: Request, symbol: Optional[str] = Query(None), status: Optional[str] = Query(None)):
    uid = resolve_workspace_actor(request, write=False)
    return _ok(store.list_predictions(symbol=symbol, status=status, user_id=uid), source=store.backend_name)


@app.post("/api/v1/workspace/predictions")
async def api_v1_create_prediction(request: Request):
    uid = resolve_workspace_actor(request, write=True)
    body = await request.json()
    if not isinstance(body, dict) or not body.get("symbol"):
        return _err("symbol is required", status_code=400)
    return _ok(store.create_prediction(body, user_id=uid), source=store.backend_name, status_code=201)


@app.delete("/api/v1/workspace/predictions/{pred_id}")
async def api_v1_delete_prediction(pred_id: int, request: Request):
    uid = resolve_workspace_actor(request, write=True)
    if not store.delete_prediction(pred_id, user_id=uid):
        return _err("prediction not found", status_code=404)
    return _ok({"deleted": pred_id}, source=store.backend_name)


@app.get("/api/v1/workspace/notes/{symbol}")
async def api_v1_list_notes(symbol: str, request: Request):
    uid = resolve_workspace_actor(request, write=False)
    return _ok(store.list_notes(symbol, user_id=uid), source=store.backend_name)


@app.post("/api/v1/workspace/notes/{symbol}")
async def api_v1_create_note(symbol: str, request: Request):
    uid = resolve_workspace_actor(request, write=True)
    body = await request.json()
    content = (body or {}).get("content", "").strip()
    if not content:
        return _err("content is required", status_code=400)
    return _ok(store.create_note(symbol, content, tag=body.get("tag", "研报"), user_id=uid), source=store.backend_name, status_code=201)


@app.delete("/api/v1/workspace/notes/{note_id}")
async def api_v1_delete_note(note_id: int, request: Request):
    uid = resolve_workspace_actor(request, write=True)
    if not store.delete_note(note_id, user_id=uid):
        return _err("note not found", status_code=404)
    return _ok({"deleted": note_id}, source=store.backend_name)


@app.get("/api/v1/workspace/custom-strategies")
async def api_v1_list_custom_strategies(request: Request):
    uid = resolve_workspace_actor(request, write=False)
    return _ok(store.list_custom_strategies(user_id=uid), source=store.backend_name)


@app.post("/api/v1/workspace/custom-strategies")
async def api_v1_create_custom_strategy(request: Request):
    uid = resolve_workspace_actor(request, write=True)
    body = await request.json()
    name = (body or {}).get("name", "").strip()
    config = (body or {}).get("config")
    if not name or not isinstance(config, dict):
        return _err("name and config object are required", status_code=400)
    return _ok(
        store.create_custom_strategy(
            name=name, config=config, stage=body.get("stage", "v6"), description=body.get("description", ""), user_id=uid
        ),
        source=store.backend_name,
        status_code=201,
    )


@app.delete("/api/v1/workspace/custom-strategies/{strat_id}")
async def api_v1_delete_custom_strategy(strat_id: int, request: Request):
    uid = resolve_workspace_actor(request, write=True)
    if not store.delete_custom_strategy(strat_id, user_id=uid):
        return _err("custom strategy not found", status_code=404)
    return _ok({"deleted": strat_id}, source=store.backend_name)


# ── /api/v1/ Paper Trading Engine & Programmatic Order API (Multi-Market + US Options) ──

def _paper_pdt_since_date() -> str:
    from datetime import timedelta
    # 7 calendar days approximates 5 rolling US equity trading days
    return (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        fv = float(val)
        return default if math.isnan(fv) or math.isinf(fv) else fv
    except (TypeError, ValueError):
        return default


def _get_latest_mark_price(symbol: str) -> Optional[Tuple[float, str, str]]:
    sym = str(symbol or "").strip().upper()
    if not sym:
        return None
    bars, src = r2.get_bars(sym, tf="1d", local_data_dir=DATA_DIR)
    if not bars and sym != str(symbol).strip():
        bars, src = r2.get_bars(str(symbol).strip(), tf="1d", local_data_dir=DATA_DIR)
    if not bars:
        return None
    last = bars[-1]
    close_px = float(last.get("close", 0.0) or 0.0)
    if close_px <= 0:
        return None
    return (close_px, str(last.get("date", ""))[:10], src)


def _get_latest_option_quote(contract_symbol: str) -> Optional[Dict[str, Any]]:
    parsed = pe.parse_occ_option_symbol(contract_symbol)
    if not parsed:
        return None
    doc, _ = r2.get_json("options/latest_summary.json")
    latest_dt = str((doc or {}).get("latest_dt") or "")
    if not latest_dt:
        return None
    rows, src = r2.get_parquet_rows(f"options/chains/dt={latest_dt}/{parsed['underlying']}.parquet")
    if not rows:
        return None
    target_sym = parsed["contract_symbol"]
    row = next((r for r in rows if str(r.get("contract_symbol") or "").strip().upper() == target_sym), None)
    if not row:
        return None
    bid = round(_safe_float(row.get("bid"), 0.0), 4)
    ask = round(_safe_float(row.get("ask"), 0.0), 4)
    last_px = round(_safe_float(row.get("last_price"), 0.0), 4)
    if bid > 0 and ask > 0:
        mid = round((bid + ask) / 2.0, 4)
    elif last_px > 0:
        mid = last_px
    elif ask > 0:
        mid = ask
    else:
        mid = bid
    und_px = _safe_float(row.get("underlying_price"), 0.0)
    if und_px <= 0:
        u_info = _get_latest_mark_price(parsed["underlying"])
        und_px = u_info[0] if u_info else 0.0
    return {
        "symbol": target_sym,
        "contract_symbol": target_sym,
        "asset_class": "option",
        "multiplier": 100,
        "underlying": parsed["underlying"],
        "expiration": str(row.get("expiration") or parsed["expiration"])[:10],
        "option_type": str(row.get("option_type") or parsed["option_type"]).lower(),
        "strike": round(_safe_float(row.get("strike"), parsed["strike"]), 3),
        "bid": bid,
        "ask": ask,
        "mid": mid,
        "last_price": last_px,
        "mark_price": mid,
        "iv": round(_safe_float(row.get("iv"), 0.0), 4),
        "delta": round(_safe_float(row.get("delta"), 0.0), 4),
        "gamma": round(_safe_float(row.get("gamma"), 0.0), 4),
        "theta": round(_safe_float(row.get("theta"), 0.0), 4),
        "vega": round(_safe_float(row.get("vega"), 0.0), 4),
        "open_interest": int(_safe_float(row.get("open_interest"), 0.0)),
        "volume": int(_safe_float(row.get("volume"), 0.0)),
        "underlying_price": round(und_px, 4),
        "bar_date": latest_dt,
        "source": src,
    }


def _option_intrinsic_value(option_type: str, strike: float, spot: float) -> float:
    if str(option_type).lower() == "call":
        return round(max(0.0, float(spot) - float(strike)), 4)
    return round(max(0.0, float(strike) - float(spot)), 4)


def _build_paper_prices_map(
    positions: List[Dict[str, Any]],
    extra_symbol: Optional[str] = None,
    extra_price: Optional[float] = None,
) -> Tuple[Dict[str, float], Dict[str, Dict[str, Any]], Dict[str, float]]:
    pmap: Dict[str, float] = {}
    opt_quotes: Dict[str, Dict[str, Any]] = {}
    u_spots: Dict[str, float] = {}
    today = _utc_iso()[:10]

    for p in positions:
        sym = str(p["symbol"]).upper()
        parsed = pe.parse_occ_option_symbol(sym)
        is_opt = str(p.get("asset_class") or "").lower() == "option" or parsed is not None
        if is_opt:
            q = _get_latest_option_quote(sym)
            meta = dict(p.get("option_meta") or {})
            if parsed:
                meta = {**parsed, **meta}
            und = str(meta.get("underlying") or "").upper()
            if q:
                opt_quotes[sym] = q
                pmap[sym] = float(q["mark_price"])
                if und and float(q.get("underlying_price") or 0.0) > 0:
                    u_spots[und] = float(q["underlying_price"])
            else:
                spot = u_spots.get(und, 0.0)
                if spot <= 0 and und:
                    u_info = _get_latest_mark_price(und)
                    if u_info:
                        spot = u_info[0]
                        u_spots[und] = spot
                exp = str(meta.get("expiration") or "")[:10]
                if exp and exp < today and spot > 0:
                    pmap[sym] = _option_intrinsic_value(str(meta.get("option_type") or "call"), float(meta.get("strike") or 0.0), spot)
                else:
                    pmap[sym] = float(p.get("avg_cost", 0.0))
        else:
            info = _get_latest_mark_price(sym)
            px = info[0] if info else float(p.get("avg_cost", 0.0))
            pmap[sym] = px
            u_spots[sym] = px

    if extra_symbol and extra_price is not None and extra_price >= 0:
        pmap[str(extra_symbol).upper()] = float(extra_price)
    return pmap, opt_quotes, u_spots


def _build_paper_state(user_id: int, market: str = "us") -> Dict[str, Any]:
    mkt = pe.normalize_market(market)
    acct = store.get_or_create_paper_account(user_id, market=mkt)
    raw_positions = store.get_paper_positions(acct["id"])
    prices_map, opt_quotes, u_spots = _build_paper_prices_map(raw_positions)
    day_trades_5d = store.count_recent_day_trades(acct["id"], _paper_pdt_since_date())
    summary = pe.compute_account_summary(
        acct, raw_positions, prices_map,
        day_trades_5d=day_trades_5d,
        option_quotes=opt_quotes,
        underlying_spots=u_spots,
    )
    enriched_positions, _, port_greeks = pe.enrich_positions(
        raw_positions, prices_map, option_quotes=opt_quotes
    )
    return {
        "market": mkt,
        "account": acct,
        "summary": summary,
        "positions": enriched_positions,
        "raw_positions": raw_positions,
        "prices_map": prices_map,
        "option_quotes": opt_quotes,
        "underlying_spots": u_spots,
        "portfolio_greeks": port_greeks,
        "day_trades_5d": day_trades_5d,
    }


def _public_paper_fill(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    item = dict(row)
    item["is_day_trade"] = bool(item.get("is_day_trade"))
    item["asset_class"] = str(item.get("asset_class") or "equity")
    item["multiplier"] = int(float(item.get("multiplier") or 1.0))
    item["action"] = str(item.get("action") or "")
    item["combo_id"] = str(item.get("combo_id") or "")
    return item


def _public_paper_order(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    item = dict(row)
    item["asset_class"] = str(item.get("asset_class") or "equity")
    item["multiplier"] = int(float(item.get("multiplier") or 1.0))
    item["action"] = str(item.get("action") or "")
    item["combo_id"] = str(item.get("combo_id") or "")
    raw_meta = item.pop("option_meta_json", "{}")
    if isinstance(raw_meta, str):
        try:
            item["option_meta"] = json.loads(raw_meta or "{}")
        except Exception:
            item["option_meta"] = {}
    else:
        item["option_meta"] = raw_meta or {}
    return item


def _parse_market_param(raw: Optional[str]) -> Tuple[Optional[str], Optional[JSONResponse]]:
    try:
        return pe.normalize_market(raw or "us"), None
    except ValueError as exc:
        return None, _err(str(exc), status_code=400)


_OPTION_ACTION_SIDE = {
    "BTO": "buy",
    "BTC": "buy",
    "STC": "sell",
    "STO": "sell",
}


def _resolve_option_action_and_side(
    raw_positions: List[Dict[str, Any]],
    symbol: str,
    side: str,
    action: str,
) -> Tuple[str, str, Optional[str]]:
    act = str(action or "").strip().upper()
    s = str(side or "").strip().lower()
    if act:
        if act not in _OPTION_ACTION_SIDE:
            return s, act, "期权 action 必须为 BTO / STC / STO / BTC"
        implied_side = _OPTION_ACTION_SIDE[act]
        if s and s != implied_side:
            return s, act, f"期权指令 {act} 与方向 {s} 冲突（应为 {implied_side}）"
        return implied_side, act, None
    if s not in ("buy", "sell"):
        return s, act, "side must be 'buy' or 'sell'"
    cur_pos = next((p for p in raw_positions if str(p["symbol"]).upper() == symbol.upper()), None)
    cur_qty = float(cur_pos["qty"]) if cur_pos else 0.0
    if s == "buy":
        act = "BTC" if cur_qty < -1e-9 else "BTO"
    else:
        act = "STC" if cur_qty > 1e-9 else "STO"
    return s, act, None


@app.get("/api/v1/paper/fee-presets")
async def api_v1_paper_fee_presets():
    return _ok(pe.public_fee_presets(), source="engine")


@app.get("/api/v1/paper/quote")
async def api_v1_paper_quote(
    request: Request,
    symbol: str = Query(..., min_length=1),
    asset_class: Optional[str] = Query(None),
):
    require_user(request)
    sym = symbol.strip().upper()
    parsed = pe.parse_occ_option_symbol(sym)
    is_opt = (str(asset_class or "").strip().lower() == "option") or parsed is not None
    if is_opt:
        q = _get_latest_option_quote(sym)
        if not q:
            return _err(f"未找到美股期权合约 {sym} 的最新链报价", status_code=404)
        return _ok(q, source=str(q.get("source") or "r2"))
    info = _get_latest_mark_price(sym)
    if not info:
        return _err(f"未找到 {sym} 的日线行情价格", status_code=404)
    return _ok(
        {
            "symbol": sym,
            "asset_class": "crypto" if sym.endswith("-USD") else "equity",
            "multiplier": 1,
            "mark_price": round(info[0], 6),
            "bar_date": info[1],
            "source": info[2],
        },
        source=info[2],
    )


@app.get("/api/v1/paper/overview")
async def api_v1_paper_overview(request: Request):
    user = require_user(request)
    uid = int(user["id"])
    usdcny = 7.25
    today = _utc_iso()[:10]
    markets_out: List[Dict[str, Any]] = []
    equity_usd = 0.0
    net_deposits_usd = 0.0

    for mkt in ("us", "cn", "crypto"):
        mcfg = pe.MARKET_CONFIGS[mkt]
        st = _build_paper_state(uid, market=mkt)
        snaps = store.list_paper_equity_snapshots(uid, limit=365, account_id=st["account"]["id"])
        live_pt = {
            "snap_date": today,
            "equity": st["summary"]["equity"],
            "cash": st["summary"]["cash"],
            "long_mv": st["summary"]["long_mv"],
            "short_mv": st["summary"]["short_mv"],
            "unrealized_pnl": st["summary"]["unrealized_pnl"],
            "realized_pnl": st["summary"]["realized_pnl"],
            "total_fees_paid": st["summary"]["total_fees_paid"],
        }
        if not snaps or snaps[-1].get("snap_date") != today:
            snaps.append(live_pt)
        else:
            snaps[-1] = {**snaps[-1], **live_pt}

        base_eq = float(st["summary"]["net_deposits"] or st["summary"]["initial_capital"] or 0.0)
        if base_eq <= 0 and snaps:
            base_eq = float(snaps[0].get("equity") or 0.0)
        norm_curve = [
            {
                "snap_date": pt["snap_date"],
                "equity": float(pt.get("equity") or 0.0),
                "return_pct": round(((float(pt.get("equity") or 0.0) - base_eq) / base_eq * 100.0), 2) if base_eq > 0 else 0.0,
            }
            for pt in snaps
        ]
        fx = float(mcfg["fx_to_usd"])
        eq_usd_i = round(float(st["summary"]["equity"]) * fx, 2)
        dep_usd_i = round(float(st["summary"]["net_deposits"]) * fx, 2)
        equity_usd += eq_usd_i
        net_deposits_usd += dep_usd_i
        markets_out.append({
            "market": mkt,
            "label": mcfg["label"],
            "short_label": mcfg["short_label"],
            "currency": mcfg["currency"],
            "currency_symbol": mcfg["symbol"],
            "account": st["account"],
            "summary": st["summary"],
            "positions_count": len(st["positions"]),
            "equity_usd": eq_usd_i,
            "curve": norm_curve,
        })

    total_pnl_usd = round(equity_usd - net_deposits_usd, 2)
    total_pnl_pct = round((total_pnl_usd / net_deposits_usd * 100.0), 2) if net_deposits_usd > 0 else 0.0
    return _ok(
        {
            "usdcny": usdcny,
            "markets": markets_out,
            "combined_usd": {
                "equity_usd": round(equity_usd, 2),
                "net_deposits_usd": round(net_deposits_usd, 2),
                "total_pnl_usd": total_pnl_usd,
                "total_pnl_pct": total_pnl_pct,
            },
        },
        source=store.backend_name,
    )


@app.get("/api/v1/paper/account")
async def api_v1_paper_account(request: Request, market: str = Query("us")):
    user = require_user(request)
    mkt, err = _parse_market_param(market)
    if err:
        return err
    st = _build_paper_state(int(user["id"]), market=mkt)
    return _ok(
        {"market": mkt, "account": st["account"], "summary": st["summary"], "positions": st["positions"]},
        source=store.backend_name,
    )


@app.patch("/api/v1/paper/account/config")
async def api_v1_paper_account_config(request: Request):
    user = require_user(request)
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    mkt, err = _parse_market_param(body.get("market", "us"))
    if err:
        return err
    st = _build_paper_state(int(user["id"]), market=mkt)
    acct = st["account"]

    new_type = str(body.get("account_type", acct["account_type"])).strip().lower()
    if new_type not in ("margin", "cash"):
        return _err("account_type must be 'margin' or 'cash'", status_code=400)
    if mkt == "cn" and new_type != "cash":
        return _err("A股模拟账户仅支持现金模式 (Cash)", status_code=400)
    if new_type == "cash":
        has_short = any(float(p["qty"]) < -1e-9 for p in st["raw_positions"])
        if has_short:
            return _err("当前存在空头持仓，无法切换为现金账户 (Cash)", status_code=400)
        if float(acct["cash"]) < -0.01:
            return _err("当前存在融资负债，请先还款或平仓后再切换为现金账户 (Cash)", status_code=400)

    new_preset = str(body.get("fee_preset", acct["fee_preset"])).strip().lower()
    if new_preset in pe.FEE_PRESETS and new_preset != "custom":
        preset_mkt = pe.FEE_PRESETS[new_preset].get("market", "us")
        if preset_mkt != mkt:
            return _err(f"费率模板 {new_preset} 不适用于 {mkt} 市场账户", status_code=400)
    overrides = body.get("fee_config")
    try:
        if overrides is not None:
            new_fee_cfg = pe.normalize_fee_config(new_preset if new_preset in pe.FEE_PRESETS else pe.MARKET_CONFIGS[mkt]["default_fee_preset"], overrides)
        elif new_preset != acct["fee_preset"]:
            new_fee_cfg = pe.normalize_fee_config(new_preset)
        else:
            new_fee_cfg = dict(acct["fee_config"])
    except ValueError as exc:
        return _err(str(exc), status_code=400)

    new_pdt = bool(body.get("pdt_enforced", acct["pdt_enforced"])) if mkt == "us" else False
    store.update_paper_account_config(int(user["id"]), new_type, new_preset, new_fee_cfg, new_pdt, market=mkt)
    st_after = _build_paper_state(int(user["id"]), market=mkt)
    return _ok(
        {"market": mkt, "account": st_after["account"], "summary": st_after["summary"], "positions": st_after["positions"]},
        source=store.backend_name,
    )


@app.post("/api/v1/paper/account/cash")
async def api_v1_paper_account_cash(request: Request):
    user = require_user(request)
    uid = int(user["id"])
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    mkt, err = _parse_market_param(body.get("market", "us"))
    if err:
        return err
    csym = pe.MARKET_CONFIGS[mkt]["symbol"]
    action = str(body.get("action", "")).strip().lower()
    if action not in ("deposit", "withdraw", "reset"):
        return _err("action must be 'deposit', 'withdraw', or 'reset'", status_code=400)
    try:
        amount = float(body.get("amount", body.get("initial_capital", 0)))
    except (TypeError, ValueError):
        return _err("Invalid numeric amount", status_code=400)
    if amount <= 0 or amount > 1_000_000_000:
        return _err("金额必须在 1 至 1,000,000,000 之间", status_code=400)
    note = str(body.get("note", "")).strip()[:160]

    st = _build_paper_state(uid, market=mkt)
    if action == "withdraw":
        acct = st["account"]
        raw_pos = st["raw_positions"]
        pmap = st["prices_map"]
        post_acct = dict(acct)
        post_acct["cash"] = float(acct["cash"]) - amount
        post_sum = pe.compute_account_summary(
            post_acct, raw_pos, pmap,
            day_trades_5d=st["day_trades_5d"],
            option_quotes=st["option_quotes"],
            underlying_spots=st["underlying_spots"],
        )
        if acct["account_type"] == "cash" and post_acct["cash"] < -0.01:
            return _err(f"可用现金不足，最多可提取 {csym}{max(0.0, float(acct['cash'])):,.2f}", status_code=400)
        if acct["account_type"] == "margin" and (post_sum["available_funds"] < -0.01 or post_sum["excess_liquidity"] < -0.01):
            max_wd = max(0.0, min(st["summary"]["available_funds"], st["summary"]["excess_liquidity"]))
            return _err(f"保证金限制无法提取，当前最大可提约 {csym}{max_wd:,.2f}", status_code=400)

    def _snap_after(updated_acct: Dict[str, Any]) -> Dict[str, Any]:
        return pe.compute_account_summary(
            updated_acct, st["raw_positions"], st["prices_map"],
            day_trades_5d=st["day_trades_5d"],
            option_quotes=st["option_quotes"],
            underlying_spots=st["underlying_spots"],
        )

    store.apply_paper_cash_action(uid, action, amount, note=note, summary_after_fn=_snap_after, market=mkt)
    st_after = _build_paper_state(uid, market=mkt)
    return _ok(
        {"market": mkt, "account": st_after["account"], "summary": st_after["summary"], "positions": st_after["positions"]},
        source=store.backend_name,
    )


@app.post("/api/v1/paper/orders")
async def api_v1_paper_create_order(request: Request):
    user = require_user(request)
    uid = int(user["id"])
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)

    mkt, err = _parse_market_param(body.get("market", "us"))
    if err:
        return err

    client_order_id = str(body.get("client_order_id", "")).strip() or None
    if client_order_id:
        if len(client_order_id) > 80:
            return _err("client_order_id too long (max 80 chars)", status_code=400)
        existing = store.find_paper_order_by_client_id(uid, client_order_id)
        if existing:
            fills = store.get_paper_fills_for_order(uid, int(existing["id"]))
            st_replay = _build_paper_state(uid, market=mkt)
            return _ok(
                {
                    "market": mkt,
                    "order": _public_paper_order(existing),
                    "fill": _public_paper_fill(fills[0]) if fills else None,
                    "idempotent_replay": True,
                    "account_summary": st_replay["summary"],
                    "positions": st_replay["positions"],
                },
                source=store.backend_name,
            )

    symbol = str(body.get("symbol", "")).strip().upper()
    raw_side = str(body.get("side", "")).strip().lower()
    raw_action = str(body.get("action", "")).strip().upper()
    order_type = str(body.get("order_type", "market")).strip().lower()
    strategy_id = str(body.get("strategy_id", "")).strip()[:60]
    note = str(body.get("note", "")).strip()[:160]

    if not symbol:
        return _err("symbol is required", status_code=400)
    if order_type not in ("market", "limit"):
        return _err("order_type must be 'market' or 'limit'", status_code=400)

    inferred_mkt, inferred_ac, mult = pe.infer_market_and_asset(symbol, body.get("asset_class"))
    if inferred_mkt != mkt:
        target_lbl = pe.MARKET_CONFIGS[inferred_mkt]["label"]
        cur_lbl = pe.MARKET_CONFIGS[mkt]["label"]
        return _err(f"标的 {symbol} 属于{target_lbl}，当前选中为{cur_lbl}，请先切换账户后再下单", status_code=400)

    try:
        qty = float(body.get("qty", 0))
    except (TypeError, ValueError):
        return _err("Invalid qty", status_code=400)
    if qty <= 0 or qty > 10_000_000:
        return _err("qty must be > 0 and <= 10,000,000", status_code=400)

    limit_price: Optional[float] = None
    if order_type == "limit":
        try:
            limit_price = float(body.get("limit_price", 0))
        except (TypeError, ValueError):
            return _err("Invalid limit_price", status_code=400)
        if limit_price <= 0:
            return _err("limit_price must be > 0 for limit orders", status_code=400)

    st = _build_paper_state(uid, market=mkt)
    acct = st["account"]
    raw_pos = st["raw_positions"]
    pmap = dict(st["prices_map"])
    opt_quotes = dict(st["option_quotes"])
    u_spots = dict(st["underlying_spots"])
    day_trades_5d = st["day_trades_5d"]
    now_iso = _utc_iso()

    opt_meta: Dict[str, Any] = {}
    direct_exec_px: Optional[float] = None
    if inferred_ac == "option":
        side, act, act_err = _resolve_option_action_and_side(raw_pos, symbol, raw_side, raw_action)
        if act_err:
            return _err(act_err, status_code=400)
        oq = _get_latest_option_quote(symbol)
        if not oq:
            return _err(f"无法获取美股期权合约 {symbol} 的最新行情报价", status_code=404)
        mark_price = float(oq["mark_price"])
        bar_date = str(oq["bar_date"])
        if mark_price <= 0:
            return _err(f"期权合约 {symbol} 当前无有效买卖报价", status_code=400)
        opt_quotes[symbol] = oq
        if float(oq.get("underlying_price") or 0.0) > 0:
            u_spots[oq["underlying"]] = float(oq["underlying_price"])
        opt_meta = {
            "contract_symbol": oq["contract_symbol"],
            "underlying": oq["underlying"],
            "expiration": oq["expiration"],
            "option_type": oq["option_type"],
            "strike": oq["strike"],
            "multiplier": 100,
        }
        if order_type == "market":
            if side == "buy" and oq["ask"] > 0:
                direct_exec_px = float(oq["ask"])
            elif side == "sell" and oq["bid"] > 0:
                direct_exec_px = float(oq["bid"])
            else:
                direct_exec_px = mark_price
    else:
        side = raw_side
        act = raw_action or side.upper()
        if side not in ("buy", "sell"):
            return _err("side must be 'buy' or 'sell'", status_code=400)
        quote_info = _get_latest_mark_price(symbol)
        if not quote_info:
            return _err(f"无法获取 {symbol} 最新行情价格，请检查标的代码", status_code=404)
        mark_price, bar_date, _src = quote_info
        u_spots[symbol] = mark_price

    pmap[symbol] = mark_price
    csym = pe.MARKET_CONFIGS[mkt]["symbol"]

    # Check if a limit order is immediately marketable
    is_marketable = (
        order_type == "market"
        or (side == "buy" and limit_price is not None and mark_price <= limit_price)
        or (side == "sell" and limit_price is not None and mark_price >= limit_price)
    )

    def _reject_response(reject_msg: str):
        res_rej = store.commit_paper_order_tx(
            acct["id"],
            uid,
            {
                "client_order_id": client_order_id,
                "symbol": symbol,
                "side": side,
                "order_type": order_type,
                "qty": qty,
                "limit_price": limit_price,
                "filled_qty": 0.0,
                "avg_fill_price": None,
                "status": "rejected",
                "reject_reason": reject_msg,
                "strategy_id": strategy_id,
                "note": note,
                "asset_class": inferred_ac,
                "multiplier": mult,
                "action": act,
                "option_meta": opt_meta,
                "created_at": now_iso,
            },
        )
        return _ok(
            {
                "market": mkt,
                "order": _public_paper_order(res_rej["order"]),
                "fill": None,
                "idempotent_replay": False,
                "account_summary": st["summary"],
                "positions": st["positions"],
            },
            source=store.backend_name,
            status_code=200,
        )

    if not is_marketable:
        est_resting = pe.estimate_trade_execution(
            side, qty, float(limit_price), acct["fee_config"],
            market=mkt, asset_class=inferred_ac, symbol=symbol, multiplier=mult,
            direct_exec_price=float(limit_price),
        )
        reject_msg = pe.validate_pre_trade(
            acct, raw_pos, pmap, symbol, side, qty, est_resting, now_iso,
            day_trades_5d=day_trades_5d, asset_class=inferred_ac, action=act,
            option_meta=opt_meta, underlying_spots=u_spots,
        )
        if reject_msg:
            return _reject_response(reject_msg)
        res_open = store.commit_paper_order_tx(
            acct["id"],
            uid,
            {
                "client_order_id": client_order_id,
                "symbol": symbol,
                "side": side,
                "order_type": order_type,
                "qty": qty,
                "limit_price": limit_price,
                "filled_qty": 0.0,
                "avg_fill_price": None,
                "status": "open",
                "reject_reason": "",
                "strategy_id": strategy_id,
                "note": note or f"限价挂单 (当前市价 {csym}{mark_price:.2f}, 行情日期 {bar_date})",
                "asset_class": inferred_ac,
                "multiplier": mult,
                "action": act,
                "option_meta": opt_meta,
                "created_at": now_iso,
            },
        )
        return _ok(
            {
                "market": mkt,
                "order": _public_paper_order(res_open["order"]),
                "fill": None,
                "idempotent_replay": False,
                "account_summary": st["summary"],
                "positions": st["positions"],
            },
            source=store.backend_name,
        )

    est = pe.estimate_trade_execution(
        side, qty, mark_price, acct["fee_config"],
        market=mkt, asset_class=inferred_ac, symbol=symbol, multiplier=mult,
        direct_exec_price=direct_exec_px,
    )
    if order_type == "limit" and limit_price is not None:
        if side == "buy" and est["exec_price"] > limit_price:
            est = pe.estimate_trade_execution(
                side, qty, mark_price, acct["fee_config"],
                market=mkt, asset_class=inferred_ac, symbol=symbol, multiplier=mult,
                direct_exec_price=limit_price,
            )
        elif side == "sell" and est["exec_price"] < limit_price:
            est = pe.estimate_trade_execution(
                side, qty, mark_price, acct["fee_config"],
                market=mkt, asset_class=inferred_ac, symbol=symbol, multiplier=mult,
                direct_exec_price=limit_price,
            )

    reject_msg = pe.validate_pre_trade(
        acct, raw_pos, pmap, symbol, side, qty, est, now_iso,
        day_trades_5d=day_trades_5d, asset_class=inferred_ac, action=act,
        option_meta=opt_meta, underlying_spots=u_spots,
    )
    if reject_msg:
        return _reject_response(reject_msg)

    cur_pos = next((p for p in raw_pos if p["symbol"] == symbol), None)
    pos_res = pe.apply_fill_to_position(
        cur_pos, side, qty, est["exec_price"], est["total_fee"], now_iso,
        multiplier=mult, asset_class=inferred_ac, option_meta=opt_meta,
    )
    pos_res["symbol"] = symbol

    post_acct = dict(acct)
    post_acct["cash"] = round(float(acct["cash"]) + est["cash_delta"], 4)
    post_acct["realized_pnl"] = round(float(acct["realized_pnl"]) + pos_res["realized_pnl_net"], 4)
    post_acct["total_fees_paid"] = round(float(acct["total_fees_paid"]) + est["total_fee"], 4)
    post_positions = [p for p in raw_pos if p["symbol"] != symbol]
    if abs(pos_res["qty"]) > 1e-9:
        post_positions.append({
            "symbol": symbol,
            "asset_class": inferred_ac,
            "multiplier": mult,
            "qty": pos_res["qty"],
            "avg_cost": pos_res["avg_cost"],
            "realized_pnl": pos_res["cumulative_realized_pnl"],
            "lots": pos_res["lots"],
            "option_meta": pos_res["option_meta"],
            "updated_at": now_iso,
        })
    post_dt_cnt = day_trades_5d + (1 if pos_res["is_day_trade"] else 0)
    post_summary = pe.compute_account_summary(
        post_acct, post_positions, pmap,
        day_trades_5d=post_dt_cnt,
        option_quotes=opt_quotes,
        underlying_spots=u_spots,
    )
    post_enriched, _, _ = pe.enrich_positions(post_positions, pmap, option_quotes=opt_quotes)

    cash_delta_notional = -est["notional"] if side == "buy" else est["notional"]
    tx_res = store.commit_paper_order_tx(
        acct["id"],
        uid,
        order_data={
            "client_order_id": client_order_id,
            "symbol": symbol,
            "side": side,
            "order_type": order_type,
            "qty": qty,
            "limit_price": limit_price,
            "filled_qty": qty,
            "avg_fill_price": est["exec_price"],
            "status": "filled",
            "reject_reason": "",
            "strategy_id": strategy_id,
            "note": note,
            "asset_class": inferred_ac,
            "multiplier": mult,
            "action": act,
            "option_meta": opt_meta,
            "created_at": now_iso,
        },
        fill_data={
            "symbol": symbol,
            "side": side,
            "qty": qty,
            "mark_price": est["mark_price"],
            "exec_price": est["exec_price"],
            "notional": est["notional"],
            "commission": est["commission"],
            "sec_fee": est["sec_fee"],
            "finra_taf": est["finra_taf"],
            "slippage_cost": est["slippage_cost"],
            "total_fee": est["total_fee"],
            "realized_pnl_gross": pos_res["realized_pnl_gross"],
            "realized_pnl_net": pos_res["realized_pnl_net"],
            "is_day_trade": pos_res["is_day_trade"],
            "strategy_id": strategy_id,
            "asset_class": inferred_ac,
            "multiplier": mult,
            "action": act,
            "filled_at": now_iso,
        },
        new_pos_data=pos_res,
        cash_delta_notional=cash_delta_notional,
        fee_amount=est["total_fee"],
        realized_pnl_net=pos_res["realized_pnl_net"],
        summary_snapshot=post_summary,
    )
    return _ok(
        {
            "market": mkt,
            "order": _public_paper_order(tx_res["order"]),
            "fill": _public_paper_fill(tx_res["fill"]),
            "idempotent_replay": False,
            "account_summary": post_summary,
            "positions": post_enriched,
        },
        source=store.backend_name,
    )


@app.post("/api/v1/paper/orders/combo")
async def api_v1_paper_create_combo_order(request: Request):
    user = require_user(request)
    uid = int(user["id"])
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    mkt, err = _parse_market_param(body.get("market", "us"))
    if err:
        return err
    if mkt != "us":
        return _err("多腿期权组合单仅支持美股账户 (us)", status_code=400)
    legs = body.get("legs")
    if not isinstance(legs, list) or len(legs) < 2 or len(legs) > 4:
        return _err("legs 必须包含 2 到 4 条组合腿", status_code=400)

    strategy_name = str(body.get("strategy_name", "custom_combo")).strip()[:60]
    strategy_id = str(body.get("strategy_id", strategy_name)).strip()[:60]
    note = str(body.get("note", strategy_name)).strip()[:160]
    client_cid = str(body.get("client_order_id", "")).strip()[:64] or None
    combo_id = client_cid or f"cmb_{int(datetime.now(timezone.utc).timestamp() * 1000)}_{uid}"

    if client_cid:
        existing_leg1 = store.find_paper_order_by_client_id(uid, f"{client_cid}_L1")
        if existing_leg1:
            st_rep = _build_paper_state(uid, market="us")
            return _ok(
                {
                    "market": "us",
                    "combo_id": combo_id,
                    "status": "filled",
                    "idempotent_replay": True,
                    "orders": [_public_paper_order(existing_leg1)],
                    "fills": [],
                    "account_summary": st_rep["summary"],
                    "positions": st_rep["positions"],
                },
                source=store.backend_name,
            )

    st = _build_paper_state(uid, market="us")
    acct = st["account"]
    raw_pos = st["raw_positions"]
    pmap = dict(st["prices_map"])
    opt_quotes = dict(st["option_quotes"])
    u_spots = dict(st["underlying_spots"])
    now_iso = _utc_iso()

    resolved_legs: List[Dict[str, Any]] = []
    for idx, leg in enumerate(legs, start=1):
        if not isinstance(leg, dict):
            return _err(f"第 {idx} 条腿格式无效", status_code=400)
        sym = str(leg.get("symbol", "")).strip().upper()
        if not sym:
            return _err(f"第 {idx} 条腿缺少 symbol", status_code=400)
        inferred_mkt, inferred_ac, mult = pe.infer_market_and_asset(sym, leg.get("asset_class"))
        if inferred_mkt != "us":
            return _err(f"组合腿 {sym} 不属于美股市场", status_code=400)
        try:
            qty = float(leg.get("qty", 0))
        except (TypeError, ValueError):
            return _err(f"第 {idx} 条腿 qty 无效", status_code=400)
        if qty <= 0:
            return _err(f"第 {idx} 条腿 qty 必须大于 0", status_code=400)

        raw_side = str(leg.get("side", "")).strip().lower()
        raw_act = str(leg.get("action", "")).strip().upper()
        opt_meta: Dict[str, Any] = {}
        direct_px: Optional[float] = None

        if inferred_ac == "option":
            side, act, act_err = _resolve_option_action_and_side(raw_pos, sym, raw_side, raw_act)
            if act_err:
                return _err(f"第 {idx} 条腿: {act_err}", status_code=400)
            oq = _get_latest_option_quote(sym)
            if not oq:
                return _err(f"无法获取期权合约 {sym} 报价", status_code=404)
            mark_px = float(oq["mark_price"])
            if mark_px <= 0:
                return _err(f"期权合约 {sym} 当前无有效报价", status_code=400)
            opt_quotes[sym] = oq
            if float(oq.get("underlying_price") or 0.0) > 0:
                u_spots[oq["underlying"]] = float(oq["underlying_price"])
            opt_meta = {
                "contract_symbol": oq["contract_symbol"],
                "underlying": oq["underlying"],
                "expiration": oq["expiration"],
                "option_type": oq["option_type"],
                "strike": oq["strike"],
                "multiplier": 100,
            }
            if side == "buy" and oq["ask"] > 0:
                direct_px = float(oq["ask"])
            elif side == "sell" and oq["bid"] > 0:
                direct_px = float(oq["bid"])
            else:
                direct_px = mark_px
        else:
            side = raw_side
            act = raw_act or side.upper()
            if side not in ("buy", "sell"):
                return _err(f"第 {idx} 条腿 side 必须为 buy 或 sell", status_code=400)
            info = _get_latest_mark_price(sym)
            if not info:
                return _err(f"无法获取 {sym} 最新价格", status_code=404)
            mark_px = info[0]
            u_spots[sym] = mark_px

        pmap[sym] = mark_px
        est = pe.estimate_trade_execution(
            side, qty, mark_px, acct["fee_config"],
            market="us", asset_class=inferred_ac, symbol=sym, multiplier=mult,
            direct_exec_price=direct_px,
        )
        resolved_legs.append({
            "idx": idx,
            "symbol": sym,
            "side": side,
            "action": act,
            "asset_class": inferred_ac,
            "multiplier": mult,
            "qty": qty,
            "option_meta": opt_meta,
            "est": est,
        })

    combo_err = pe.validate_combo_pre_trade(acct, raw_pos, pmap, resolved_legs, now_iso, underlying_spots=u_spots)
    if combo_err:
        return _ok(
            {
                "market": "us",
                "combo_id": combo_id,
                "status": "rejected",
                "reject_reason": combo_err,
                "orders": [],
                "fills": [],
                "account_summary": st["summary"],
                "positions": st["positions"],
            },
            source=store.backend_name,
        )

    sim_pos_map = {str(p["symbol"]).upper(): dict(p) for p in raw_pos}
    legs_payload: List[Dict[str, Any]] = []
    net_cash_delta = 0.0
    total_fees = 0.0
    total_realized_net = 0.0
    dt_inc = 0

    for lg in resolved_legs:
        sym = lg["symbol"]
        est = lg["est"]
        cur = sim_pos_map.get(sym)
        pos_res = pe.apply_fill_to_position(
            cur, lg["side"], lg["qty"], est["exec_price"], est["total_fee"], now_iso,
            multiplier=lg["multiplier"], asset_class=lg["asset_class"], option_meta=lg["option_meta"],
        )
        pos_res["symbol"] = sym
        if abs(pos_res["qty"]) <= 1e-9:
            sim_pos_map.pop(sym, None)
        else:
            sim_pos_map[sym] = {
                "symbol": sym,
                "asset_class": lg["asset_class"],
                "multiplier": lg["multiplier"],
                "qty": pos_res["qty"],
                "avg_cost": pos_res["avg_cost"],
                "realized_pnl": pos_res["cumulative_realized_pnl"],
                "lots": pos_res["lots"],
                "option_meta": pos_res["option_meta"],
                "updated_at": now_iso,
            }
        net_cash_delta += est["cash_delta"]
        total_fees += est["total_fee"]
        total_realized_net += pos_res["realized_pnl_net"]
        if pos_res["is_day_trade"]:
            dt_inc += 1
        legs_payload.append({
            "order_data": {
                "client_order_id": f"{client_cid}_L{lg['idx']}" if client_cid else None,
                "symbol": sym,
                "side": lg["side"],
                "order_type": "combo",
                "qty": lg["qty"],
                "limit_price": None,
                "filled_qty": lg["qty"],
                "avg_fill_price": est["exec_price"],
                "status": "filled",
                "reject_reason": "",
                "strategy_id": strategy_id,
                "note": note,
                "asset_class": lg["asset_class"],
                "multiplier": lg["multiplier"],
                "action": lg["action"],
                "combo_id": combo_id,
                "option_meta": lg["option_meta"],
                "created_at": now_iso,
            },
            "fill_data": {
                "symbol": sym,
                "side": lg["side"],
                "qty": lg["qty"],
                "mark_price": est["mark_price"],
                "exec_price": est["exec_price"],
                "notional": est["notional"],
                "commission": est["commission"],
                "sec_fee": est["sec_fee"],
                "finra_taf": est["finra_taf"],
                "slippage_cost": est["slippage_cost"],
                "total_fee": est["total_fee"],
                "realized_pnl_gross": pos_res["realized_pnl_gross"],
                "realized_pnl_net": pos_res["realized_pnl_net"],
                "is_day_trade": pos_res["is_day_trade"],
                "strategy_id": strategy_id,
                "asset_class": lg["asset_class"],
                "multiplier": lg["multiplier"],
                "action": lg["action"],
                "combo_id": combo_id,
                "filled_at": now_iso,
            },
            "new_pos_data": pos_res,
            "cash_delta_notional": -est["notional"] if lg["side"] == "buy" else est["notional"],
            "fee_amount": est["total_fee"],
            "realized_pnl_net": pos_res["realized_pnl_net"],
        })

    post_acct = dict(acct)
    post_acct["cash"] = round(float(acct["cash"]) + net_cash_delta, 4)
    post_acct["realized_pnl"] = round(float(acct["realized_pnl"]) + total_realized_net, 4)
    post_acct["total_fees_paid"] = round(float(acct["total_fees_paid"]) + total_fees, 4)
    post_positions = list(sim_pos_map.values())
    post_summary = pe.compute_account_summary(
        post_acct, post_positions, pmap,
        day_trades_5d=st["day_trades_5d"] + dt_inc,
        option_quotes=opt_quotes,
        underlying_spots=u_spots,
    )
    post_enriched, _, _ = pe.enrich_positions(post_positions, pmap, option_quotes=opt_quotes)
    tx_results = store.commit_paper_combo_tx(acct["id"], uid, legs_payload, summary_snapshot=post_summary)
    return _ok(
        {
            "market": "us",
            "combo_id": combo_id,
            "strategy_name": strategy_name,
            "status": "filled",
            "idempotent_replay": False,
            "net_cash_delta": round(net_cash_delta, 2),
            "total_fees": round(total_fees, 2),
            "orders": [_public_paper_order(r["order"]) for r in tx_results],
            "fills": [_public_paper_fill(r["fill"]) for r in tx_results],
            "account_summary": post_summary,
            "positions": post_enriched,
        },
        source=store.backend_name,
    )


@app.get("/api/v1/paper/orders")
async def api_v1_paper_list_orders(
    request: Request,
    market: str = Query("us"),
    status: Optional[str] = Query(None),
    symbol: Optional[str] = Query(None),
    strategy_id: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
):
    user = require_user(request)
    mkt, err = _parse_market_param(market)
    if err:
        return err
    acct = store.get_or_create_paper_account(int(user["id"]), market=mkt)
    rows = store.list_paper_orders(
        int(user["id"]), status=status, symbol=symbol, strategy_id=strategy_id,
        limit=limit, account_id=acct["id"],
    )
    return _ok({"market": mkt, "orders": [_public_paper_order(r) for r in rows]}, source=store.backend_name)


@app.delete("/api/v1/paper/orders/{order_id}")
async def api_v1_paper_cancel_order(order_id: int, request: Request):
    user = require_user(request)
    updated = store.cancel_paper_order(int(user["id"]), order_id)
    if not updated:
        return _err("未找到可撤回的挂单 (open)", status_code=404)
    return _ok({"order": _public_paper_order(updated)}, source=store.backend_name)


@app.get("/api/v1/paper/fills")
async def api_v1_paper_list_fills(
    request: Request,
    market: str = Query("us"),
    symbol: Optional[str] = Query(None),
    strategy_id: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
):
    user = require_user(request)
    mkt, err = _parse_market_param(market)
    if err:
        return err
    acct = store.get_or_create_paper_account(int(user["id"]), market=mkt)
    rows = store.list_paper_fills(
        int(user["id"]), symbol=symbol, strategy_id=strategy_id,
        limit=limit, account_id=acct["id"],
    )
    return _ok({"market": mkt, "fills": [_public_paper_fill(r) for r in rows]}, source=store.backend_name)


@app.get("/api/v1/paper/ledger")
async def api_v1_paper_list_ledger(
    request: Request,
    market: str = Query("us"),
    limit: int = Query(100, ge=1, le=500),
):
    user = require_user(request)
    mkt, err = _parse_market_param(market)
    if err:
        return err
    acct = store.get_or_create_paper_account(int(user["id"]), market=mkt)
    rows = store.list_paper_ledger(int(user["id"]), limit=limit, account_id=acct["id"])
    return _ok({"market": mkt, "ledger": rows}, source=store.backend_name)


@app.get("/api/v1/paper/equity-curve")
async def api_v1_paper_equity_curve(
    request: Request,
    market: str = Query("us"),
    limit: int = Query(365, ge=1, le=1000),
):
    user = require_user(request)
    uid = int(user["id"])
    mkt, err = _parse_market_param(market)
    if err:
        return err
    st = _build_paper_state(uid, market=mkt)
    snaps = store.list_paper_equity_snapshots(uid, limit=limit, account_id=st["account"]["id"])
    today = _utc_iso()[:10]
    live_pt = {
        "snap_date": today,
        "equity": st["summary"]["equity"],
        "cash": st["summary"]["cash"],
        "long_mv": st["summary"]["long_mv"],
        "short_mv": st["summary"]["short_mv"],
        "unrealized_pnl": st["summary"]["unrealized_pnl"],
        "realized_pnl": st["summary"]["realized_pnl"],
        "total_fees_paid": st["summary"]["total_fees_paid"],
    }
    if not snaps or snaps[-1].get("snap_date") != today:
        snaps.append(live_pt)
    else:
        snaps[-1] = {**snaps[-1], **live_pt}
    return _ok({"market": mkt, "curve": snaps, "summary": st["summary"]}, source=store.backend_name)


@app.post("/api/v1/paper/mark-to-market")
async def api_v1_paper_mark_to_market(request: Request):
    user = require_user(request)
    uid = int(user["id"])
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    mkt, err = _parse_market_param(body.get("market", "us"))
    if err:
        return err
    accrue_interest = bool(body.get("accrue_interest", False))
    today = _utc_iso()[:10]
    as_of_date = str(body.get("as_of_date") or today)[:10]
    filled_count = 0
    settled_expired = 0
    interest_charged = 0.0

    st_init = _build_paper_state(uid, market=mkt)
    acct_id = st_init["account"]["id"]

    # 1) Check open limit orders for this market account
    open_orders = store.list_paper_orders(uid, status="open", limit=200, account_id=acct_id)
    for ord_row in reversed(open_orders):
        sym = str(ord_row["symbol"]).upper()
        ac = str(ord_row.get("asset_class") or "equity").lower()
        mult = int(float(ord_row.get("multiplier") or (100 if ac == "option" else 1)))
        act = str(ord_row.get("action") or "")
        raw_meta = ord_row.get("option_meta_json") or "{}"
        opt_meta = json.loads(raw_meta) if isinstance(raw_meta, str) else dict(raw_meta or {})
        if ac == "option":
            oq = _get_latest_option_quote(sym)
            if not oq:
                continue
            mark_px = float(oq["mark_price"])
        else:
            info = _get_latest_mark_price(sym)
            if not info:
                continue
            mark_px = info[0]
        lpx = float(ord_row["limit_price"] or 0.0)
        side = str(ord_row["side"]).lower()
        hit = (side == "buy" and mark_px <= lpx) or (side == "sell" and mark_px >= lpx)
        if not hit:
            continue
        st_cur = _build_paper_state(uid, market=mkt)
        acct = st_cur["account"]
        pmap = dict(st_cur["prices_map"])
        pmap[sym] = mark_px
        est = pe.estimate_trade_execution(
            side, float(ord_row["qty"]), mark_px, acct["fee_config"],
            market=mkt, asset_class=ac, symbol=sym, multiplier=mult,
        )
        now_iso = _utc_iso()
        if pe.validate_pre_trade(
            acct, st_cur["raw_positions"], pmap, sym, side, float(ord_row["qty"]), est, now_iso,
            day_trades_5d=st_cur["day_trades_5d"], asset_class=ac, action=act,
            option_meta=opt_meta, underlying_spots=st_cur["underlying_spots"],
        ):
            continue
        cur_pos = next((p for p in st_cur["raw_positions"] if p["symbol"] == sym), None)
        pos_res = pe.apply_fill_to_position(
            cur_pos, side, float(ord_row["qty"]), est["exec_price"], est["total_fee"], now_iso,
            multiplier=mult, asset_class=ac, option_meta=opt_meta,
        )
        pos_res["symbol"] = sym
        post_acct = dict(acct)
        post_acct["cash"] = round(float(acct["cash"]) + est["cash_delta"], 4)
        post_acct["realized_pnl"] = round(float(acct["realized_pnl"]) + pos_res["realized_pnl_net"], 4)
        post_acct["total_fees_paid"] = round(float(acct["total_fees_paid"]) + est["total_fee"], 4)
        post_pos = [p for p in st_cur["raw_positions"] if p["symbol"] != sym]
        if abs(pos_res["qty"]) > 1e-9:
            post_pos.append({
                "symbol": sym, "asset_class": ac, "multiplier": mult,
                "qty": pos_res["qty"], "avg_cost": pos_res["avg_cost"],
                "realized_pnl": pos_res["cumulative_realized_pnl"],
                "lots": pos_res["lots"], "option_meta": opt_meta, "updated_at": now_iso,
            })
        post_sum = pe.compute_account_summary(
            post_acct, post_pos, pmap,
            day_trades_5d=st_cur["day_trades_5d"] + (1 if pos_res["is_day_trade"] else 0),
            option_quotes=st_cur["option_quotes"],
            underlying_spots=st_cur["underlying_spots"],
        )
        res_fill = store.fill_open_limit_order_tx(
            int(ord_row["id"]),
            acct["id"],
            uid,
            {
                "symbol": sym,
                "side": side,
                "qty": float(ord_row["qty"]),
                "mark_price": est["mark_price"],
                "exec_price": est["exec_price"],
                "notional": est["notional"],
                "commission": est["commission"],
                "sec_fee": est["sec_fee"],
                "finra_taf": est["finra_taf"],
                "slippage_cost": est["slippage_cost"],
                "total_fee": est["total_fee"],
                "realized_pnl_gross": pos_res["realized_pnl_gross"],
                "realized_pnl_net": pos_res["realized_pnl_net"],
                "is_day_trade": pos_res["is_day_trade"],
                "strategy_id": str(ord_row.get("strategy_id") or ""),
                "asset_class": ac,
                "multiplier": mult,
                "action": act,
                "filled_at": now_iso,
            },
            pos_res,
            -est["notional"] if side == "buy" else est["notional"],
            est["total_fee"],
            pos_res["realized_pnl_net"],
            summary_snapshot=post_sum,
        )
        if res_fill.get("filled"):
            filled_count += 1

    # 2) Settle expired US options at intrinsic value
    if mkt == "us":
        st_opt = _build_paper_state(uid, market="us")
        for pos in list(st_opt["raw_positions"]):
            sym = str(pos["symbol"]).upper()
            parsed = pe.parse_occ_option_symbol(sym)
            if str(pos.get("asset_class") or "").lower() != "option" and parsed is None:
                continue
            meta = dict(pos.get("option_meta") or {})
            if parsed:
                meta = {**parsed, **meta}
            exp = str(meta.get("expiration") or "")[:10]
            if not exp or exp >= as_of_date:
                continue
            qty = float(pos.get("qty") or 0.0)
            if abs(qty) <= 1e-9:
                continue
            und = str(meta.get("underlying") or "").upper()
            spot = float(st_opt["underlying_spots"].get(und) or 0.0)
            if spot <= 0 and und:
                u_info = _get_latest_mark_price(und)
                spot = u_info[0] if u_info else float(meta.get("strike") or 0.0)
            strike = float(meta.get("strike") or 0.0)
            opt_type = str(meta.get("option_type") or "call").lower()
            iv_px = _option_intrinsic_value(opt_type, strike, spot)
            close_qty = abs(qty)
            close_side = "sell" if qty > 0 else "buy"
            mult = int(pos.get("multiplier") or 100)
            notional = round(close_qty * iv_px * mult, 4)
            now_iso = _utc_iso()
            pos_res = pe.apply_fill_to_position(
                pos, close_side, close_qty, iv_px, 0.0, now_iso,
                multiplier=mult, asset_class="option", option_meta=meta,
            )
            pos_res["symbol"] = sym
            cash_delta_notional = notional if close_side == "sell" else -notional
            st_now = _build_paper_state(uid, market="us")
            post_acct = dict(st_now["account"])
            post_acct["cash"] = round(float(post_acct["cash"]) + cash_delta_notional, 4)
            post_acct["realized_pnl"] = round(float(post_acct["realized_pnl"]) + pos_res["realized_pnl_net"], 4)
            post_pos = [p for p in st_now["raw_positions"] if p["symbol"] != sym]
            post_sum = pe.compute_account_summary(
                post_acct, post_pos, st_now["prices_map"],
                day_trades_5d=st_now["day_trades_5d"],
                option_quotes=st_now["option_quotes"],
                underlying_spots=st_now["underlying_spots"],
            )
            store.commit_paper_order_tx(
                acct_id,
                uid,
                order_data={
                    "client_order_id": None,
                    "symbol": sym,
                    "side": close_side,
                    "order_type": "expiry_settlement",
                    "qty": close_qty,
                    "limit_price": None,
                    "filled_qty": close_qty,
                    "avg_fill_price": iv_px,
                    "status": "filled",
                    "reject_reason": "",
                    "strategy_id": "expiry_settlement",
                    "note": f"期权到期自动结算 (Spot ${spot:.2f}, 内在价值 ${iv_px:.2f})",
                    "asset_class": "option",
                    "multiplier": mult,
                    "action": "EXPIRE",
                    "option_meta": meta,
                    "created_at": now_iso,
                },
                fill_data={
                    "symbol": sym,
                    "side": close_side,
                    "qty": close_qty,
                    "mark_price": iv_px,
                    "exec_price": iv_px,
                    "notional": notional,
                    "commission": 0.0,
                    "sec_fee": 0.0,
                    "finra_taf": 0.0,
                    "slippage_cost": 0.0,
                    "total_fee": 0.0,
                    "realized_pnl_gross": pos_res["realized_pnl_gross"],
                    "realized_pnl_net": pos_res["realized_pnl_net"],
                    "is_day_trade": False,
                    "strategy_id": "expiry_settlement",
                    "asset_class": "option",
                    "multiplier": mult,
                    "action": "EXPIRE",
                    "filled_at": now_iso,
                },
                new_pos_data=pos_res,
                cash_delta_notional=cash_delta_notional,
                fee_amount=0.0,
                realized_pnl_net=pos_res["realized_pnl_net"],
                summary_snapshot=post_sum,
            )
            settled_expired += 1

    st_final = _build_paper_state(uid, market=mkt)
    if accrue_interest:
        last_dt = str(st_final["account"].get("last_interest_date") or today)
        if today > last_dt:
            try:
                days_diff = (datetime.strptime(today, "%Y-%m-%d") - datetime.strptime(last_dt, "%Y-%m-%d")).days
            except ValueError:
                days_diff = 1
            int_calc = pe.compute_daily_interest(
                st_final["account"], st_final["raw_positions"], st_final["prices_map"],
                st_final["account"]["fee_config"], days=days_diff,
            )
            interest_charged = store.accrue_paper_interest_tx(
                st_final["account"]["id"], uid, int_calc["margin_interest"], int_calc["short_borrow_fee"], today
            )
            st_final = _build_paper_state(uid, market=mkt)

    store.upsert_paper_equity_snapshot(st_final["account"]["id"], uid, today, st_final["summary"])
    return _ok(
        {
            "market": mkt,
            "filled_limit_orders": filled_count,
            "settled_expired_options": settled_expired,
            "interest_charged": round(interest_charged, 4),
            "account": st_final["account"],
            "summary": st_final["summary"],
            "positions": st_final["positions"],
        },
        source=store.backend_name,
    )


# ── /api/v1/ Python Strategy IDE & Periodic Reviews (Phase 3) ──

def _normalize_slug(raw: str, fallback: str = "") -> str:
    import re
    base = str(raw or fallback or "").strip().lower()
    base = re.sub(r"[^a-z0-9_-]+", "_", base).strip("_")
    return base[:50] or "custom_strategy"


@app.get("/api/v1/strategies/templates")
async def api_v1_strategy_templates():
    return _ok({"templates": sbox.STARTER_TEMPLATES}, source="sandbox")


@app.post("/api/v1/strategies/validate")
async def api_v1_strategy_validate(request: Request):
    require_user(request)
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    code = str(body.get("code") or "")
    params = body.get("params") if isinstance(body.get("params"), dict) else {}
    res = sbox.validate_strategy_code(code, params=params, timeout_sec=4.0)
    return _ok(res, source="sandbox")


@app.get("/api/v1/strategies")
async def api_v1_list_user_strategies(request: Request):
    user = require_user(request)
    return _ok({"strategies": store.list_user_strategies(int(user["id"]))}, source=store.backend_name)


@app.get("/api/v1/strategies/{strat_id}")
async def api_v1_get_user_strategy(strat_id: int, request: Request):
    user = require_user(request)
    item = store.get_user_strategy(int(user["id"]), strat_id, include_versions=True)
    if not item:
        return _err("策略不存在", status_code=404)
    return _ok({"strategy": item}, source=store.backend_name)


@app.post("/api/v1/strategies")
async def api_v1_create_user_strategy(request: Request):
    user = require_user(request)
    uid = int(user["id"])
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    name = str(body.get("name") or "").strip()[:80]
    code = str(body.get("code") or "")
    description = str(body.get("description") or "").strip()[:400]
    params = body.get("params") if isinstance(body.get("params"), dict) else {}
    commit_note = str(body.get("commit_note") or "Initial version").strip()[:160]
    if not name:
        return _err("请输入策略名称", status_code=400)
    slug = _normalize_slug(body.get("slug"), fallback=name)

    val_res = sbox.validate_strategy_code(code, params=params, timeout_sec=4.0)
    if not val_res.get("ok"):
        return JSONResponse(
            status_code=422,
            content=_clean_json_val({
                "ok": False,
                "error": "策略未通过编译或安全冒烟校验，未保存到云端",
                "validation": val_res,
                "meta": {"ts": _utc_iso()},
            }),
        )

    try:
        saved = store.create_user_strategy_tx(
            user_id=uid,
            slug=slug,
            name=name,
            description=description,
            code=code,
            params=params,
            validation_res=val_res,
            commit_note=commit_note,
        )
    except Exception as exc:
        msg = str(exc)
        if "unique" in msg.lower() or "duplicate" in msg.lower():
            return _err(f"策略标识 '{slug}' 已存在，请更换标识或在原策略上保存新版本", status_code=409)
        return _err(f"保存策略失败: {msg[:180]}", status_code=500)
    return _ok({"strategy": saved, "validation": val_res}, source=store.backend_name, status_code=201)


@app.put("/api/v1/strategies/{strat_id}")
async def api_v1_update_user_strategy(strat_id: int, request: Request):
    user = require_user(request)
    uid = int(user["id"])
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    existing = store.get_user_strategy(uid, strat_id, include_versions=False)
    if not existing:
        return _err("策略不存在", status_code=404)

    name = str(body.get("name")).strip()[:80] if body.get("name") is not None else None
    description = str(body.get("description")).strip()[:400] if body.get("description") is not None else None
    code = str(body.get("code") if body.get("code") is not None else existing["code"])
    params = body.get("params") if isinstance(body.get("params"), dict) else existing.get("params") or {}
    commit_note = str(body.get("commit_note") or "").strip()[:160]

    val_res = sbox.validate_strategy_code(code, params=params, timeout_sec=4.0)
    if not val_res.get("ok"):
        return JSONResponse(
            status_code=422,
            content=_clean_json_val({
                "ok": False,
                "error": "新版本未通过编译或安全冒烟校验，原版本已保留",
                "validation": val_res,
                "meta": {"ts": _utc_iso()},
            }),
        )

    updated = store.update_user_strategy_tx(
        user_id=uid,
        strat_id=strat_id,
        name=name,
        description=description,
        code=code,
        params=params,
        validation_res=val_res,
        commit_note=commit_note,
    )
    if not updated:
        return _err("策略不存在", status_code=404)
    return _ok({"strategy": updated, "validation": val_res}, source=store.backend_name)


@app.delete("/api/v1/strategies/{strat_id}")
async def api_v1_delete_user_strategy(strat_id: int, request: Request):
    user = require_user(request)
    if not store.delete_user_strategy(int(user["id"]), strat_id):
        return _err("策略不存在", status_code=404)
    return _ok({"deleted": strat_id}, source=store.backend_name)


@app.post("/api/v1/reviews/generate")
async def api_v1_generate_review(request: Request):
    from datetime import timedelta
    user = require_user(request)
    uid = int(user["id"])
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)

    strategy_id = str(body.get("strategy_id") or "all").strip() or "all"
    period_type = str(body.get("period_type") or "weekly").strip().lower()
    save = bool(body.get("save", True))
    today = _utc_iso()[:10]
    if period_type == "weekly":
        end_date = str(body.get("end_date") or today)[:10]
        start_date = str(body.get("start_date") or (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d"))[:10]
    elif period_type == "monthly":
        end_date = str(body.get("end_date") or today)[:10]
        start_date = str(body.get("start_date") or (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d"))[:10]
    else:
        period_type = "custom"
        end_date = str(body.get("end_date") or today)[:10]
        start_date = str(body.get("start_date") or (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d"))[:10]

    fills = store.list_paper_fills(uid, limit=500)
    orders = store.list_paper_orders(uid, limit=500)
    snaps = store.list_paper_equity_snapshots(uid, limit=365)
    macro_doc, _ = r2.get_json("macro/latest_macro.json") if r2.is_configured() else (None, "none")
    fred_rows, _ = r2.get_parquet_rows("macro/fred_daily.parquet") if r2.is_configured() else (None, "none")

    rep = srev.build_strategy_review(
        strategy_id=strategy_id,
        period_type=period_type,
        start_date=start_date,
        end_date=end_date,
        fills=fills,
        orders=orders,
        snapshots=snaps,
        macro_doc=macro_doc,
        fred_rows=fred_rows,
    )
    if save:
        saved = store.create_strategy_review(
            user_id=uid,
            strategy_id=rep["strategy_id"],
            period_type=rep["period_type"],
            start_date=rep["start_date"],
            end_date=rep["end_date"],
            metrics=rep["metrics"],
            regime=rep["regime"],
            findings=rep["findings"],
            user_notes=str(body.get("user_notes") or ""),
        )
        return _ok({"review": saved}, source=store.backend_name, status_code=201)
    return _ok({"review": rep}, source=store.backend_name)


@app.get("/api/v1/reviews")
async def api_v1_list_reviews(
    request: Request,
    strategy_id: Optional[str] = Query(None),
    period_type: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
):
    user = require_user(request)
    rows = store.list_strategy_reviews(int(user["id"]), strategy_id=strategy_id, period_type=period_type, limit=limit)
    return _ok({"reviews": rows}, source=store.backend_name)


@app.patch("/api/v1/reviews/{review_id}")
async def api_v1_update_review(review_id: int, request: Request):
    user = require_user(request)
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    updated = store.update_strategy_review_notes(int(user["id"]), review_id, str(body.get("user_notes") or ""))
    if not updated:
        return _err("复盘报告不存在", status_code=404)
    return _ok({"review": updated}, source=store.backend_name)


@app.delete("/api/v1/reviews/{review_id}")
async def api_v1_delete_review(review_id: int, request: Request):
    user = require_user(request)
    if not store.delete_strategy_review(int(user["id"]), review_id):
        return _err("复盘报告不存在", status_code=404)
    return _ok({"deleted": review_id}, source=store.backend_name)


# ── /api/v1/ User Favorites (US, A-Shares, ETFs, Crypto) ─────

@app.get("/api/v1/favorites")
async def api_v1_list_favorites(request: Request):
    user = require_user(request)
    return _ok({"favorites": store.list_favorites(int(user["id"]))}, source=store.backend_name)


@app.post("/api/v1/favorites")
async def api_v1_add_favorite(request: Request):
    user = require_user(request)
    uid = int(user["id"])
    body = await request.json()
    if not isinstance(body, dict):
        return _err("Invalid JSON body", status_code=400)
    symbol = str(body.get("symbol") or "").strip().upper()
    if not symbol:
        return _err("symbol is required", status_code=400)
    market = str(body.get("market") or ("cn_stock" if symbol.endswith((".SS", ".SZ")) else ("crypto" if symbol.endswith("-USD") else "us_stock"))).strip().lower()
    display_name = str(body.get("display_name") or symbol).strip()[:80]
    fav = store.upsert_favorite(uid, symbol, market, display_name)
    return _ok({"favorite": fav, "favorites": store.list_favorites(uid)}, source=store.backend_name)


@app.delete("/api/v1/favorites/{symbol}")
async def api_v1_delete_favorite(symbol: str, request: Request):
    user = require_user(request)
    uid = int(user["id"])
    sym = symbol.strip().upper()
    deleted = store.delete_favorite(uid, sym)
    return _ok({"deleted": deleted, "symbol": sym, "favorites": store.list_favorites(uid)}, source=store.backend_name)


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
