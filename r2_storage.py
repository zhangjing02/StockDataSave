#!/usr/bin/env python3
"""Cloudflare R2 Parquet & JSON data lake client with strict prefix isolation.

All reads and writes are strictly confined under `{R2_PREFIX}/` (default `quant/`),
so co-located buckets (such as MOODY music/covers/lyrics/themes) can never be
modified or deleted by this client.
"""

from __future__ import annotations

import csv
import io
import json
import os
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import boto3
from botocore.config import Config
import pyarrow as pa
import pyarrow.parquet as pq

import run_lower_shadow_scan as ls

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

BAR_SCHEMA = pa.schema(
    [
        ("date", pa.string()),
        ("time", pa.int64()),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("volume", pa.float64()),
    ]
)

BAR_WITH_SYMBOL_SCHEMA = pa.schema(
    [
        ("symbol", pa.string()),
        ("date", pa.string()),
        ("time", pa.int64()),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("volume", pa.float64()),
    ]
)


def load_dotenv_file(env_path: Optional[str] = None) -> bool:
    """Load key=value pairs from .env without overriding existing os.environ."""
    path = env_path or os.path.join(SCRIPT_DIR, ".env")
    if not os.path.isfile(path):
        return False
    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
    return True


def load_bars_csv_any_tf(csv_path: str, tf: str = "1d") -> List[Dict[str, Any]]:
    """Load OHLCV bars from CSV preserving daily parity and intraday UTC epoch."""
    if tf in ("1d", "1wk", "1mo"):
        return ls.load_bars_csv(csv_path)

    if not os.path.isfile(csv_path):
        return []

    rows_by_ts: Dict[int, Dict[str, Any]] = {}
    with open(csv_path, "r", encoding="utf-8-sig", errors="ignore", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if not header:
            return []
        norm = [str(c).strip().lower() for c in header]

        def find_col(cands: Tuple[str, ...]) -> int:
            for c in cands:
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
        v_idx = find_col(("volume",))
        if min(o_idx, h_idx, l_idx, c_idx) < 0:
            return []

        for row in reader:
            if len(row) <= max(dt_idx, o_idx, h_idx, l_idx, c_idx):
                continue
            raw_dt = row[dt_idx].strip()
            if not raw_dt:
                continue
            clean_dt = raw_dt.replace("T", " ")
            if "+" in clean_dt:
                clean_dt = clean_dt.split("+", 1)[0].strip()
            if clean_dt.endswith("Z"):
                clean_dt = clean_dt[:-1].strip()
            try:
                if len(clean_dt) >= 19:
                    dt_str = clean_dt[:19]
                    ts = int(datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
                else:
                    dt_str = clean_dt[:10]
                    ts = int(datetime.strptime(dt_str, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
                o = float(row[o_idx])
                h = float(row[h_idx])
                l = float(row[l_idx])
                c = float(row[c_idx])
                v = float(row[v_idx]) if (v_idx >= 0 and v_idx < len(row) and row[v_idx].strip() != "") else 0.0
            except (ValueError, TypeError):
                continue
            rows_by_ts[ts] = {
                "date": dt_str,
                "time": ts,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
            }

    return [rows_by_ts[k] for k in sorted(rows_by_ts.keys())]


def bars_to_parquet_bytes(bars: List[Dict[str, Any]], include_symbol: Optional[str] = None) -> bytes:
    """Serialize canonical bar list to zstd-compressed Parquet bytes."""
    if include_symbol is not None:
        table = pa.table(
            {
                "symbol": pa.array([include_symbol] * len(bars), type=pa.string()),
                "date": pa.array([str(b["date"]) for b in bars], type=pa.string()),
                "time": pa.array([int(b["time"]) for b in bars], type=pa.int64()),
                "open": pa.array([float(b["open"]) for b in bars], type=pa.float64()),
                "high": pa.array([float(b["high"]) for b in bars], type=pa.float64()),
                "low": pa.array([float(b["low"]) for b in bars], type=pa.float64()),
                "close": pa.array([float(b["close"]) for b in bars], type=pa.float64()),
                "volume": pa.array([float(b.get("volume", 0.0)) for b in bars], type=pa.float64()),
            },
            schema=BAR_WITH_SYMBOL_SCHEMA,
        )
    else:
        table = pa.table(
            {
                "date": pa.array([str(b["date"]) for b in bars], type=pa.string()),
                "time": pa.array([int(b["time"]) for b in bars], type=pa.int64()),
                "open": pa.array([float(b["open"]) for b in bars], type=pa.float64()),
                "high": pa.array([float(b["high"]) for b in bars], type=pa.float64()),
                "low": pa.array([float(b["low"]) for b in bars], type=pa.float64()),
                "close": pa.array([float(b["close"]) for b in bars], type=pa.float64()),
                "volume": pa.array([float(b.get("volume", 0.0)) for b in bars], type=pa.float64()),
            },
            schema=BAR_SCHEMA,
        )
    buf = io.BytesIO()
    pq.write_table(table, buf, compression="zstd")
    return buf.getvalue()


def parquet_bytes_to_bars(raw_bytes: bytes, symbol_filter: Optional[str] = None) -> List[Dict[str, Any]]:
    """Deserialize Parquet bytes back to canonical bar dicts (with optional predicate pushdown)."""
    if symbol_filter:
        sym = str(symbol_filter).strip().upper()
        table = pq.read_table(io.BytesIO(raw_bytes), filters=[("symbol", "=", sym)])
    else:
        table = pq.read_table(io.BytesIO(raw_bytes))
    if table.num_rows == 0:
        return []
    dates = table.column("date").to_pylist()
    times = table.column("time").to_pylist()
    opens = table.column("open").to_pylist()
    highs = table.column("high").to_pylist()
    lows = table.column("low").to_pylist()
    closes = table.column("close").to_pylist()
    vols = table.column("volume").to_pylist()
    return [
        {
            "date": dates[i],
            "time": int(times[i]),
            "open": float(opens[i]),
            "high": float(highs[i]),
            "low": float(lows[i]),
            "close": float(closes[i]),
            "volume": float(vols[i]),
        }
        for i in range(len(times))
    ]


def us_universe_shard_key(symbol: str) -> str:
    sym = str(symbol or "").strip().upper()
    ch = sym[0] if sym and "A" <= sym[0] <= "Z" else "OTHER"
    return f"universe/us_1d/{ch}.parquet"


def cn_universe_shard_key(symbol: str) -> str:
    sym = str(symbol or "").strip().upper()
    code = sym.split(".", 1)[0]
    digit = code[-1] if code and code[-1].isdigit() else "0"
    return f"universe/cn_1d/{digit}.parquet"


def universe_shard_key_for_symbol(symbol: str) -> str:
    sym = str(symbol or "").strip().upper()
    if sym.endswith((".SS", ".SZ")):
        return cn_universe_shard_key(sym)
    return us_universe_shard_key(sym)


def resample_daily_bars(bars: List[Dict[str, Any]], tf: str) -> List[Dict[str, Any]]:
    """Resample canonical daily bars into 1wk / 1mo / 3mo / 1y OHLCV bars."""
    if not bars or tf not in ("1wk", "1mo", "3mo", "1y"):
        return bars if tf == "1d" else []

    buckets: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for b in bars:
        dt_str = str(b.get("date") or "")[:10]
        if len(dt_str) < 10:
            continue
        try:
            dt = datetime.strptime(dt_str, "%Y-%m-%d")
        except ValueError:
            continue
        if tf == "1wk":
            iso = dt.isocalendar()
            key = f"{iso[0]}-W{iso[1]:02d}"
        elif tf == "1mo":
            key = dt_str[:7]
        elif tf == "3mo":
            q = (dt.month - 1) // 3 + 1
            key = f"{dt.year}-Q{q}"
        else:
            key = dt_str[:4]

        o = float(b["open"])
        h = float(b["high"])
        l = float(b["low"])
        c = float(b["close"])
        v = float(b.get("volume", 0.0))
        ts = int(b["time"])

        if key not in buckets:
            buckets[key] = {
                "date": dt_str,
                "time": ts,
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
            }
            order.append(key)
        else:
            cur = buckets[key]
            cur["date"] = dt_str
            cur["time"] = ts
            if h > cur["high"]:
                cur["high"] = h
            if l < cur["low"]:
                cur["low"] = l
            cur["close"] = c
            cur["volume"] += v

    return [buckets[k] for k in order]


class R2LakeClient:
    """Thread-safe S3-compatible R2 client strictly scoped to a single prefix."""

    def __init__(
        self,
        account_id: Optional[str] = None,
        bucket: Optional[str] = None,
        prefix: Optional[str] = None,
        access_key_id: Optional[str] = None,
        secret_access_key: Optional[str] = None,
        proxy: Optional[str] = None,
        ttl_sec: float = 300.0,
        maxsize: int = 256,
    ) -> None:
        self.account_id = (account_id if account_id is not None else os.environ.get("R2_ACCOUNT_ID", "")).strip()
        self.bucket = (bucket if bucket is not None else os.environ.get("R2_BUCKET", "")).strip()
        raw_prefix = prefix if prefix is not None else os.environ.get("R2_PREFIX", "quant")
        self.prefix = str(raw_prefix).strip().strip("/")
        if not self.prefix or ".." in self.prefix:
            raise ValueError(f"Invalid R2_PREFIX: {raw_prefix!r} (must be non-empty safe prefix)")
        self.access_key_id = (access_key_id if access_key_id is not None else os.environ.get("R2_ACCESS_KEY_ID", "")).strip()
        self.secret_access_key = (
            secret_access_key if secret_access_key is not None else os.environ.get("R2_SECRET_ACCESS_KEY", "")
        ).strip()
        self.proxy = (proxy if proxy is not None else os.environ.get("R2_PROXY", "")).strip()
        self.ttl_sec = float(ttl_sec)
        self.maxsize = int(maxsize)
        self._lock = threading.Lock()
        self._cache: OrderedDict[str, Tuple[float, Any]] = OrderedDict()
        self._s3 = None

    def is_configured(self) -> bool:
        return bool(self.account_id and self.bucket and self.access_key_id and self.secret_access_key)

    def _full_key(self, rel_key: str) -> str:
        clean = str(rel_key).replace("\\", "/").lstrip("/")
        if not clean or ".." in clean.split("/"):
            raise ValueError(f"Refusing unsafe R2 relative key: {rel_key!r}")
        return f"{self.prefix}/{clean}"

    def _client(self):
        if self._s3 is None:
            with self._lock:
                if self._s3 is None:
                    if not self.is_configured():
                        raise RuntimeError("R2 credentials are not configured")
                    cfg_kwargs: Dict[str, Any] = {
                        "max_pool_connections": 16,
                        "retries": {"max_attempts": 3, "mode": "standard"},
                    }
                    if self.proxy:
                        cfg_kwargs["proxies"] = {"http": self.proxy, "https": self.proxy}
                    self._s3 = boto3.client(
                        "s3",
                        endpoint_url=f"https://{self.account_id}.r2.cloudflarestorage.com",
                        aws_access_key_id=self.access_key_id,
                        aws_secret_access_key=self.secret_access_key,
                        region_name="auto",
                        config=Config(**cfg_kwargs),
                    )
        return self._s3

    def _cache_get(self, key: str) -> Tuple[bool, Any]:
        now = time.monotonic()
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return False, None
            exp, val = entry
            if now >= exp:
                self._cache.pop(key, None)
                return False, None
            self._cache.move_to_end(key)
            return True, val

    def _cache_set(self, key: str, val: Any) -> None:
        exp = time.monotonic() + self.ttl_sec
        with self._lock:
            self._cache[key] = (exp, val)
            self._cache.move_to_end(key)
            while len(self._cache) > self.maxsize:
                self._cache.popitem(last=False)

    def invalidate(self, rel_key: Optional[str] = None) -> None:
        with self._lock:
            if rel_key is None:
                self._cache.clear()
            else:
                self._cache.pop(f"bytes:{rel_key}", None)
                self._cache.pop(f"bars:{rel_key}", None)
                self._cache.pop(f"json:{rel_key}", None)
                self._cache.pop(f"pq:{rel_key}", None)

    def list_keys(self, rel_prefix: str = "") -> List[str]:
        if not self.is_configured():
            return []
        clean = str(rel_prefix or "").replace("\\", "/").strip("/")
        if clean and ".." in clean.split("/"):
            raise ValueError(f"Refusing unsafe R2 relative prefix: {rel_prefix!r}")
        full_prefix = f"{self.prefix}/{clean}" if clean else f"{self.prefix}/"
        if clean and not full_prefix.endswith("/"):
            full_prefix += "/"
        base_prefix = f"{self.prefix}/"
        s3 = self._client()
        paginator = s3.get_paginator("list_objects_v2")
        keys: List[str] = []
        for page in paginator.paginate(Bucket=self.bucket, Prefix=full_prefix):
            for obj in page.get("Contents", []):
                k = str(obj.get("Key", ""))
                if k.startswith(base_prefix):
                    keys.append(k[len(base_prefix):])
        return sorted(keys)

    def put_parquet_table(self, rel_key: str, table: pa.Table) -> int:
        buf = io.BytesIO()
        pq.write_table(table, buf, compression="zstd")
        data = buf.getvalue()
        self.put_bytes(rel_key, data, content_type="application/octet-stream")
        return len(data)

    def get_parquet_table(self, rel_key: str) -> Optional[pa.Table]:
        if not self.is_configured():
            return None
        raw = self.get_bytes(rel_key)
        if raw is None:
            return None
        return pq.read_table(io.BytesIO(raw))

    def get_parquet_rows(self, rel_key: str, use_cache: bool = True) -> Tuple[List[Dict[str, Any]], str]:
        ck = f"pq:{rel_key}"
        if use_cache:
            hit, val = self._cache_get(ck)
            if hit:
                return val, "r2"
        if not self.is_configured():
            return [], "missing"
        table = self.get_parquet_table(rel_key)
        if table is None:
            return [], "missing"
        rows = table.to_pylist()
        if use_cache:
            self._cache_set(ck, rows)
        return rows, "r2"

    def put_bytes(self, rel_key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        full = self._full_key(rel_key)
        self._client().put_object(Bucket=self.bucket, Key=full, Body=data, ContentType=content_type)
        self.invalidate(rel_key)
        return full

    def get_bytes(self, rel_key: str) -> Optional[bytes]:
        if not self.is_configured():
            return None
        full = self._full_key(rel_key)
        try:
            resp = self._client().get_object(Bucket=self.bucket, Key=full)
            return resp["Body"].read()
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404", "NotFound"):
                return None
            return None

    def put_json(self, rel_key: str, obj: Any) -> str:
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        return self.put_bytes(rel_key, payload, content_type="application/json; charset=utf-8")

    def get_json(self, rel_key: str, fallback_local_path: Optional[str] = None) -> Tuple[Any, str]:
        ck = f"json:{rel_key}"
        hit, val = self._cache_get(ck)
        if hit:
            return val, "r2"

        if self.is_configured():
            raw = self.get_bytes(rel_key)
            if raw is not None:
                data = json.loads(raw.decode("utf-8"))
                self._cache_set(ck, data)
                return data, "r2"

        if fallback_local_path and os.path.isfile(fallback_local_path):
            with open(fallback_local_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data, "local"

        return None, "missing"

    def delete_key(self, rel_key: str) -> None:
        full = self._full_key(rel_key)
        self._client().delete_object(Bucket=self.bucket, Key=full)
        self.invalidate(rel_key)

    def get_1m_cache_stats(self, max_cache_mb: float = 300.0) -> Dict[str, Any]:
        if not self.is_configured():
            return {"objects": 0, "total_mb": 0.0, "cap_mb": float(max_cache_mb)}
        full_prefix = f"{self.prefix}/bars/1m_cache/"
        s3 = self._client()
        paginator = s3.get_paginator("list_objects_v2")
        cnt = 0
        total_bytes = 0
        for page in paginator.paginate(Bucket=self.bucket, Prefix=full_prefix):
            for obj in page.get("Contents", []):
                cnt += 1
                total_bytes += int(obj.get("Size", 0))
        return {
            "objects": cnt,
            "total_mb": round(total_bytes / (1024 * 1024), 2),
            "cap_mb": float(max_cache_mb),
        }

    def put_1m_cache_bars(self, symbol: str, bars: List[Dict[str, Any]], max_cache_mb: float = 300.0) -> Dict[str, Any]:
        sym = str(symbol or "").strip().upper()
        rel = f"bars/1m_cache/{sym}.parquet"
        raw = bars_to_parquet_bytes(bars)
        self.put_bytes(rel, raw, content_type="application/octet-stream")

        evicted = 0
        total_bytes = 0
        try:
            full_prefix = f"{self.prefix}/bars/1m_cache/"
            base_prefix = f"{self.prefix}/"
            s3 = self._client()
            paginator = s3.get_paginator("list_objects_v2")
            items = []
            for page in paginator.paginate(Bucket=self.bucket, Prefix=full_prefix):
                for obj in page.get("Contents", []):
                    k = str(obj.get("Key", ""))
                    sz = int(obj.get("Size", 0))
                    lm = obj.get("LastModified")
                    items.append((k, sz, lm))
                    total_bytes += sz
            cap_bytes = int(float(max_cache_mb) * 1024 * 1024)
            target_bytes = int(cap_bytes * 0.85)
            if total_bytes > cap_bytes:
                items.sort(key=lambda x: x[2] or datetime.min.replace(tzinfo=timezone.utc))
                for k, sz, _lm in items:
                    if total_bytes <= target_bytes:
                        break
                    if k.startswith(base_prefix) and not k.endswith(f"/{sym}.parquet"):
                        s3.delete_object(Bucket=self.bucket, Key=k)
                        self.invalidate(k[len(base_prefix):])
                        total_bytes -= sz
                        evicted += 1
        except Exception:
            pass

        return {
            "key": rel,
            "bytes": len(raw),
            "evicted": evicted,
            "cache_total_mb": round(total_bytes / (1024 * 1024), 2),
        }

    def get_universe_catalog(self) -> List[Dict[str, Any]]:
        data, _src = self.get_json("universe/catalog.json")
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data["items"]
        return []

    def get_universe_stats(self) -> Dict[str, Any]:
        data, _src = self.get_json("universe/stats.json")
        return data if isinstance(data, dict) else {}

    def get_bars(self, symbol: str, tf: str = "1d", local_data_dir: Optional[str] = None) -> Tuple[List[Dict[str, Any]], str]:
        sym = str(symbol or "").strip()
        sym_up = sym.upper()
        rel = f"bars/{tf}/{sym}.parquet"
        ck = f"bars:{rel}"
        hit, val = self._cache_get(ck)
        if hit:
            return val, "r2"

        if self.is_configured():
            raw = self.get_bytes(rel)
            if raw is None and sym_up != sym:
                raw = self.get_bytes(f"bars/{tf}/{sym_up}.parquet")
            if raw is not None:
                bars = parquet_bytes_to_bars(raw)
                if bars:
                    self._cache_set(ck, bars)
                    return bars, "r2"

            # Phase 4: Sharded full-market daily lookup with PyArrow predicate pushdown
            if tf == "1d":
                ukey = f"bars:univ:{sym_up}"
                uhit, uval = self._cache_get(ukey)
                if uhit:
                    return uval, "r2_universe"
                shard_rel = universe_shard_key_for_symbol(sym_up)
                shard_raw = self.get_bytes(shard_rel)
                if shard_raw is not None:
                    bars = parquet_bytes_to_bars(shard_raw, symbol_filter=sym_up)
                    if bars:
                        bars.sort(key=lambda b: b["time"])
                        self._cache_set(ukey, bars)
                        return bars, "r2_universe"

            # Phase 4: On-the-fly resampling for higher timeframes of universe tickers
            if tf in ("1wk", "1mo", "3mo", "1y"):
                daily_bars, dsrc = self.get_bars(sym, tf="1d", local_data_dir=local_data_dir)
                if daily_bars:
                    resamp = resample_daily_bars(daily_bars, tf)
                    if resamp:
                        self._cache_set(ck, resamp)
                        return resamp, dsrc

            # Phase 4: On-demand LRU 1m cache lookup
            if tf == "1m":
                c_raw = self.get_bytes(f"bars/1m_cache/{sym_up}.parquet")
                if c_raw is not None:
                    bars = parquet_bytes_to_bars(c_raw)
                    if bars:
                        self._cache_set(ck, bars)
                        return bars, "r2_1m_cache"

        data_dir = local_data_dir or os.path.join(SCRIPT_DIR, "data")
        csv_path = os.path.join(data_dir, f"{sym}_{tf}.csv")
        if os.path.isfile(csv_path):
            bars = load_bars_csv_any_tf(csv_path, tf=tf)
            return bars, "local"

        return [], "missing"

    def get_prefix_stats(self) -> Dict[str, Any]:
        if not self.is_configured():
            return {"connected": False, "objects": 0, "total_bytes": 0, "total_mb": 0.0, "manifest": None}
        s3 = self._client()
        paginator = s3.get_paginator("list_objects_v2")
        count = 0
        total_bytes = 0
        for page in paginator.paginate(Bucket=self.bucket, Prefix=f"{self.prefix}/"):
            for obj in page.get("Contents", []):
                count += 1
                total_bytes += int(obj["Size"])
        manifest, _src = self.get_json("reports/manifest.json")
        return {
            "connected": True,
            "objects": count,
            "total_bytes": total_bytes,
            "total_mb": round(total_bytes / (1024 * 1024), 2),
            "manifest": manifest,
        }


_SINGLETON_LOCK = threading.Lock()
_SINGLETON_CLIENT: Optional[R2LakeClient] = None


def get_r2_client(base_dir: Optional[str] = None) -> R2LakeClient:
    global _SINGLETON_CLIENT
    if _SINGLETON_CLIENT is None:
        with _SINGLETON_LOCK:
            if _SINGLETON_CLIENT is None:
                load_dotenv_file(os.path.join(base_dir or SCRIPT_DIR, ".env"))
                _SINGLETON_CLIENT = R2LakeClient()
    return _SINGLETON_CLIENT
