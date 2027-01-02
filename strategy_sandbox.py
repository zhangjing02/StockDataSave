#!/usr/bin/env python3
"""Two-layer sandbox for user-submitted Python trading strategies.

Layer 1: Static AST allowlist (allowed imports, forbidden builtins, no dunder attributes,
         valid entrypoint detection, syntax error line/col reporting).
Layer 2: Secret-less isolated subprocess smoke test (`python -I`) against 30 synthetic
         OHLCV bars with timeout and Linux CPU/file-size resource limits.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

MAX_CODE_BYTES = 65536

ALLOWED_IMPORTS = frozenset(
    {
        "math",
        "statistics",
        "datetime",
        "collections",
        "itertools",
        "functools",
        "typing",
        "json",
        "numpy",
        "pandas",
    }
)

FORBIDDEN_BUILTINS = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "open",
        "input",
        "breakpoint",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
        "dir",
        "memoryview",
    }
)

STARTER_TEMPLATES: List[Dict[str, Any]] = [
    {
        "id": "dual_sma_trend",
        "slug": "dual_sma_trend",
        "name": "双均线趋势跟踪",
        "description": "当短期均线高于长期均线时持有多头 (1)，否则空仓观望 (0)。",
        "default_params": {"fast": 10, "slow": 30},
        "code": '''import pandas as pd
import numpy as np


def generate_signals(df, params=None):
    """返回与 df 等长的目标仓位序列: 1 做多, 0 空仓, -1 做空。"""
    cfg = params or {}
    fast = int(cfg.get("fast", 10))
    slow = int(cfg.get("slow", 30))
    close = df["close"].astype(float)
    sma_fast = close.rolling(window=max(2, fast), min_periods=1).mean()
    sma_slow = close.rolling(window=max(3, slow), min_periods=1).mean()
    sig = np.where(sma_fast > sma_slow, 1, 0)
    return sig.tolist()
''',
    },
    {
        "id": "rsi_mean_reversion",
        "slug": "rsi_mean_reversion",
        "name": "RSI 超卖均值回归",
        "description": "RSI(14) 低于买入阈值时做多，高于卖出阈值时平仓离场。",
        "default_params": {"period": 14, "buy_rsi": 30, "sell_rsi": 65},
        "code": '''import pandas as pd
import numpy as np


def generate_signals(df, params=None):
    """基于 Wilder 简化 RSI 的波段均值回归信号。"""
    cfg = params or {}
    period = max(2, int(cfg.get("period", 14)))
    buy_rsi = float(cfg.get("buy_rsi", 30))
    sell_rsi = float(cfg.get("sell_rsi", 65))

    close = df["close"].astype(float)
    delta = close.diff().fillna(0.0)
    gain = delta.clip(lower=0.0).rolling(period, min_periods=1).mean()
    loss = (-delta.clip(upper=0.0)).rolling(period, min_periods=1).mean()
    rs = gain / loss.replace(0.0, np.nan)
    rsi = (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)

    out = []
    pos = 0
    for val in rsi.tolist():
        if pos == 0 and val <= buy_rsi:
            pos = 1
        elif pos == 1 and val >= sell_rsi:
            pos = 0
        out.append(pos)
    return out
''',
    },
    {
        "id": "lower_shadow_rebound",
        "slug": "lower_shadow_rebound",
        "name": "长下影超跌承接",
        "description": "结合 5 日回撤与长下影占比识别承接买点，持有固定窗口后平仓。",
        "default_params": {"shadow_ratio": 0.45, "drop_5d": -0.03, "hold_days": 4},
        "code": '''import pandas as pd


def generate_signals(df, params=None):
    """超跌背景 + 长下影承接买入，持有 hold_days 个交易日退出。"""
    cfg = params or {}
    shadow_ratio = float(cfg.get("shadow_ratio", 0.45))
    drop_5d = float(cfg.get("drop_5d", -0.03))
    hold_days = max(1, int(cfg.get("hold_days", 4)))

    o = df["open"].astype(float).tolist()
    h = df["high"].astype(float).tolist()
    l = df["low"].astype(float).tolist()
    c = df["close"].astype(float).tolist()
    ret5 = df["close"].astype(float).pct_change(5).fillna(0.0).tolist()

    out = []
    hold_left = 0
    for i in range(len(c)):
        rng = max(h[i] - l[i], 1e-9)
        lower_shadow = min(o[i], c[i]) - l[i]
        is_ls = (lower_shadow / rng >= shadow_ratio) and (ret5[i] <= drop_5d)
        if hold_left > 0:
            out.append(1)
            hold_left -= 1
        elif is_ls:
            out.append(1)
            hold_left = hold_days - 1
        else:
            out.append(0)
    return out
''',
    },
]


def _ast_hash(code: str) -> str:
    norm = "\n".join(line.rstrip() for line in str(code or "").replace("\r\n", "\n").splitlines()).strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]


def _make_error(msg: str, line: Optional[int] = None, col: Optional[int] = None, kind: str = "security") -> Dict[str, Any]:
    return {"kind": kind, "line": line, "col": col, "message": msg}


def check_strategy_ast(code: str) -> Dict[str, Any]:
    raw = str(code or "")
    errors: List[Dict[str, Any]] = []
    warnings: List[str] = []

    if not raw.strip():
        return {"ok": False, "errors": [_make_error("策略代码不能为空", kind="validation")], "warnings": [], "entrypoint": "", "ast_hash": ""}
    if len(raw.encode("utf-8")) > MAX_CODE_BYTES:
        return {
            "ok": False,
            "errors": [_make_error(f"代码长度超过上限 ({MAX_CODE_BYTES} 字节)", kind="validation")],
            "warnings": [],
            "entrypoint": "",
            "ast_hash": "",
        }

    try:
        tree = ast.parse(raw, mode="exec")
    except SyntaxError as exc:
        return {
            "ok": False,
            "errors": [_make_error(f"语法错误: {exc.msg}", line=exc.lineno, col=exc.offset, kind="syntax")],
            "warnings": [],
            "entrypoint": "",
            "ast_hash": "",
        }

    defined_funcs = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            defined_funcs.add(node.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = str(alias.name or "").split(".")[0]
                if root_mod not in ALLOWED_IMPORTS:
                    errors.append(_make_error(f"禁止导入模块: {alias.name}", line=node.lineno, col=node.col_offset))
        elif isinstance(node, ast.ImportFrom):
            root_mod = str(node.module or "").split(".")[0]
            if node.level and node.level > 0:
                errors.append(_make_error("禁止相对导入", line=node.lineno, col=node.col_offset))
            elif root_mod not in ALLOWED_IMPORTS:
                errors.append(_make_error(f"禁止导入模块: {node.module}", line=node.lineno, col=node.col_offset))
        elif isinstance(node, ast.Attribute):
            if str(node.attr or "").startswith("__"):
                errors.append(_make_error(f"禁止访问双下划线属性: {node.attr}", line=node.lineno, col=node.col_offset))
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_BUILTINS:
                errors.append(_make_error(f"禁止调用危险函数: {node.func.id}()", line=node.lineno, col=node.col_offset))

    entrypoint = ""
    if "generate_signals" in defined_funcs:
        entrypoint = "generate_signals"
    elif "on_calculate" in defined_funcs:
        entrypoint = "on_calculate"
        warnings.append("检测到旧版入口 on_calculate(df)，建议迁移到 generate_signals(df, params) 以支持回测与仓位管理。")
    else:
        errors.append(
            _make_error("未找到策略入口函数，请定义 def generate_signals(df, params=None):", kind="entrypoint")
        )

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "entrypoint": entrypoint,
        "ast_hash": _ast_hash(raw),
    }


_CHILD_RUNNER = r'''
import builtins, io, json, math, sys, time, traceback
from contextlib import redirect_stdout

try:
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (1024 * 1024, 1024 * 1024))
except Exception:
    pass

ALLOWED = frozenset({
    "math", "statistics", "datetime", "collections", "itertools",
    "functools", "typing", "json", "numpy", "pandas",
})

def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level and level > 0:
        raise ImportError("Relative imports are disabled")
    root = str(name).split(".")[0]
    if root not in ALLOWED:
        raise ImportError(f"Module '{name}' is not allowed in strategy sandbox")
    return builtins.__import__(name, globals, locals, fromlist, level)

SAFE_BUILTIN_NAMES = (
    "abs", "all", "any", "bool", "dict", "enumerate", "float", "int",
    "isinstance", "len", "list", "max", "min", "pow", "print", "range",
    "reversed", "round", "set", "sorted", "str", "sum", "tuple", "zip",
    "Exception", "ValueError", "TypeError", "KeyError", "IndexError", "ZeroDivisionError",
)
safe_builtins = {k: getattr(builtins, k) for k in SAFE_BUILTIN_NAMES}
safe_builtins["__import__"] = _safe_import

def _norm_sig(val):
    if val is None:
        return 0
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("buy", "long", "1", "+1"):
            return 1
        if s in ("sell", "short", "-1"):
            return -1
        return 0
    try:
        fv = float(val)
        if math.isnan(fv) or math.isinf(fv):
            return 0
        if fv > 0:
            return 1
        if fv < 0:
            return -1
        return 0
    except Exception:
        return 0

def main():
    payload = json.loads(sys.stdin.read())
    code = payload["code"]
    params = payload.get("params") or {}
    entrypoint = payload["entrypoint"]

    import numpy as np
    import pandas as pd

    rows = []
    base = 100.0
    for i in range(30):
        wave = math.sin(i * 0.45) * 3.5 + i * 0.18
        c = round(base + wave, 2)
        o = round(c - math.cos(i * 0.6) * 0.9, 2)
        h = round(max(o, c) + 1.2 + (i % 3) * 0.25, 2)
        l = round(min(o, c) - 1.3 - (i % 4) * 0.45, 2)
        v = float(1_000_000 + (i % 5) * 180_000)
        rows.append({
            "date": f"2026-11-{i+1:02d}",
            "open": o, "high": h, "low": l, "close": c, "volume": v,
            "Open": o, "High": h, "Low": l, "Close": c, "Volume": v,
        })
    df = pd.DataFrame(rows)

    ns = {"__builtins__": safe_builtins, "pd": pd, "np": np}
    buf = io.StringIO()
    t0 = time.perf_counter()
    try:
        with redirect_stdout(buf):
            exec(compile(code, "<strategy>", "exec"), ns, ns)
            fn = ns.get(entrypoint)
            if not callable(fn):
                raise ValueError(f"Entrypoint '{entrypoint}' is not callable")
            if entrypoint == "generate_signals":
                res = fn(df.copy(), dict(params))
            else:
                res = fn(df.copy())
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        tb = traceback.extract_tb(exc.__traceback__)
        ln = None
        for frame in reversed(tb):
            if frame.filename == "<strategy>":
                ln = frame.lineno
                break
        sys.stdout.write(json.dumps({
            "ok": False,
            "runtime_ms": elapsed_ms,
            "stdout": buf.getvalue()[:2000],
            "error": {"kind": "runtime", "line": ln, "col": None, "message": f"{type(exc).__name__}: {exc}"},
        }))
        return

    if entrypoint == "on_calculate":
        if not isinstance(res, list):
            sys.stdout.write(json.dumps({
                "ok": False,
                "runtime_ms": elapsed_ms,
                "stdout": buf.getvalue()[:2000],
                "error": {"kind": "contract", "line": None, "col": None, "message": "on_calculate(df) 必须返回指标字典列表 list[dict]"},
            }))
            return
        sys.stdout.write(json.dumps({
            "ok": True,
            "runtime_ms": elapsed_ms,
            "stdout": buf.getvalue()[:2000],
            "signals": [0] * len(df),
            "series_count": len(res),
        }))
        return

    raw_sig = res.get("signals") if isinstance(res, dict) and "signals" in res else res
    if hasattr(raw_sig, "tolist"):
        seq = raw_sig.tolist()
    elif isinstance(raw_sig, (list, tuple)):
        seq = list(raw_sig)
    else:
        sys.stdout.write(json.dumps({
            "ok": False,
            "runtime_ms": elapsed_ms,
            "stdout": buf.getvalue()[:2000],
            "error": {"kind": "contract", "line": None, "col": None, "message": "generate_signals(df, params) 必须返回 list / ndarray / pandas.Series 或包含 'signals' 的字典"},
        }))
        return

    if len(seq) != len(df):
        sys.stdout.write(json.dumps({
            "ok": False,
            "runtime_ms": elapsed_ms,
            "stdout": buf.getvalue()[:2000],
            "error": {"kind": "contract", "line": None, "col": None, "message": f"信号长度 ({len(seq)}) 必须与输入 K 线长度 ({len(df)}) 一致"},
        }))
        return

    norm = [_norm_sig(x) for x in seq]
    sys.stdout.write(json.dumps({
        "ok": True,
        "runtime_ms": elapsed_ms,
        "stdout": buf.getvalue()[:2000],
        "signals": norm,
        "series_count": 0,
    }))

if __name__ == "__main__":
    main()
'''


def _minimal_subprocess_env() -> Dict[str, str]:
    env: Dict[str, str] = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
    }
    if os.name == "nt":
        for key in ("SYSTEMROOT", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "USERPROFILE"):
            if os.environ.get(key):
                env[key] = os.environ[key]
    else:
        env["PYTHONNOUSERSITE"] = "1"
        env["HOME"] = "/tmp"
    return env


def validate_strategy_code(
    code: str,
    params: Optional[Dict[str, Any]] = None,
    timeout_sec: float = 4.0,
) -> Dict[str, Any]:
    ast_res = check_strategy_ast(code)
    if not ast_res["ok"]:
        return {
            "ok": False,
            "stage": "ast",
            "ast_hash": ast_res["ast_hash"],
            "entrypoint": ast_res["entrypoint"],
            "runtime_ms": 0.0,
            "signal_counts": {"buy": 0, "sell": 0, "flat": 0, "total": 0},
            "preview_signals": [],
            "stdout": "",
            "errors": ast_res["errors"],
            "warnings": ast_res["warnings"],
        }

    payload = json.dumps(
        {
            "code": str(code),
            "params": params if isinstance(params, dict) else {},
            "entrypoint": ast_res["entrypoint"],
        }
    )
    py_flags = ["-E"] if os.name == "nt" else ["-I"]
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [sys.executable, *py_flags, "-c", _CHILD_RUNNER],
            input=payload,
            env=_minimal_subprocess_env(),
            timeout=max(1.0, float(timeout_sec)),
            capture_output=True,
            text=True,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "stage": "timeout",
            "ast_hash": ast_res["ast_hash"],
            "entrypoint": ast_res["entrypoint"],
            "runtime_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "signal_counts": {"buy": 0, "sell": 0, "flat": 0, "total": 0},
            "preview_signals": [],
            "stdout": "",
            "errors": [_make_error(f"冒烟测试超时（限制 {timeout_sec:.1f}s），请检查是否存在死循环或高耗时操作", kind="timeout")],
            "warnings": ast_res["warnings"],
        }

    raw_out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not raw_out:
        detail = (proc.stderr or raw_out or f"exit code {proc.returncode}").strip()[:400]
        return {
            "ok": False,
            "stage": "runtime",
            "ast_hash": ast_res["ast_hash"],
            "entrypoint": ast_res["entrypoint"],
            "runtime_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "signal_counts": {"buy": 0, "sell": 0, "flat": 0, "total": 0},
            "preview_signals": [],
            "stdout": "",
            "errors": [_make_error(f"沙箱子进程执行失败: {detail}", kind="runtime")],
            "warnings": ast_res["warnings"],
        }

    try:
        data = json.loads(raw_out.splitlines()[-1])
    except json.JSONDecodeError:
        return {
            "ok": False,
            "stage": "runtime",
            "ast_hash": ast_res["ast_hash"],
            "entrypoint": ast_res["entrypoint"],
            "runtime_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "signal_counts": {"buy": 0, "sell": 0, "flat": 0, "total": 0},
            "preview_signals": [],
            "stdout": raw_out[:1000],
            "errors": [_make_error("沙箱返回结果无法解析", kind="runtime")],
            "warnings": ast_res["warnings"],
        }

    if not data.get("ok"):
        return {
            "ok": False,
            "stage": "runtime",
            "ast_hash": ast_res["ast_hash"],
            "entrypoint": ast_res["entrypoint"],
            "runtime_ms": float(data.get("runtime_ms") or 0.0),
            "signal_counts": {"buy": 0, "sell": 0, "flat": 0, "total": 0},
            "preview_signals": [],
            "stdout": str(data.get("stdout") or ""),
            "errors": [data.get("error") or _make_error("策略冒烟校验失败", kind="runtime")],
            "warnings": ast_res["warnings"],
        }

    sigs = [int(x) for x in (data.get("signals") or [])]
    buy_cnt = sum(1 for x in sigs if x > 0)
    sell_cnt = sum(1 for x in sigs if x < 0)
    flat_cnt = sum(1 for x in sigs if x == 0)
    return {
        "ok": True,
        "stage": "passed",
        "ast_hash": ast_res["ast_hash"],
        "entrypoint": ast_res["entrypoint"],
        "runtime_ms": float(data.get("runtime_ms") or 0.0),
        "signal_counts": {"buy": buy_cnt, "sell": sell_cnt, "flat": flat_cnt, "total": len(sigs)},
        "preview_signals": sigs,
        "stdout": str(data.get("stdout") or ""),
        "errors": [],
        "warnings": ast_res["warnings"],
    }
