#!/usr/bin/env python3
"""SQLite workspace persistence store for StockDataSave /api/v1/workspace/*.

Stores user-scoped state (per-symbol strategy params, prediction ledger entries,
research notes, and custom declarative strategy definitions) in WAL mode so it
can run locally today and swap cleanly to Postgres/libSQL later.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class WorkspaceStore:
    def __init__(self, db_path: str) -> None:
        self.db_path = os.path.abspath(db_path)
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS symbol_params (
                    symbol TEXT PRIMARY KEY,
                    params_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS predictions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    signal_date TEXT NOT NULL,
                    entry_price REAL,
                    target_pct REAL,
                    horizon_days INTEGER,
                    status TEXT NOT NULL DEFAULT 'pending',
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    tag TEXT NOT NULL DEFAULT '研报',
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS custom_strategies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    stage TEXT NOT NULL DEFAULT 'v6',
                    config_json TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    # ── Symbol Params ────────────────────────────────────────
    def get_symbol_params(self, symbol: str) -> Optional[Dict[str, Any]]:
        sym = symbol.strip()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT symbol, params_json, updated_at FROM symbol_params WHERE symbol = ?",
                (sym,),
            ).fetchone()
        if not row:
            return None
        return {
            "symbol": row["symbol"],
            "params": json.loads(row["params_json"]),
            "updated_at": row["updated_at"],
        }

    def upsert_symbol_params(self, symbol: str, params: Dict[str, Any]) -> Dict[str, Any]:
        sym = symbol.strip()
        now = _utc_now()
        payload = json.dumps(params, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO symbol_params(symbol, params_json, updated_at)
                VALUES(?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    params_json = excluded.params_json,
                    updated_at = excluded.updated_at
                """,
                (sym, payload, now),
            )
        return {"symbol": sym, "params": params, "updated_at": now}

    # ── Predictions ──────────────────────────────────────────
    def list_predictions(
        self, symbol: Optional[str] = None, status: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        args: List[Any] = []
        if symbol:
            clauses.append("symbol = ?")
            args.append(symbol.strip())
        if status:
            clauses.append("status = ?")
            args.append(status.strip())
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM predictions{where} ORDER BY id DESC"
        with self._connect() as conn:
            rows = conn.execute(sql, tuple(args)).fetchall()
        return [dict(r) for r in rows]

    def create_prediction(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = _utc_now()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO predictions(symbol, strategy, signal_date, entry_price, target_pct, horizon_days, status, note, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(data["symbol"]).strip(),
                    str(data.get("strategy", "manual")).strip(),
                    str(data.get("signal_date", now[:10])).strip(),
                    float(data["entry_price"]) if data.get("entry_price") is not None else None,
                    float(data["target_pct"]) if data.get("target_pct") is not None else None,
                    int(data["horizon_days"]) if data.get("horizon_days") is not None else None,
                    str(data.get("status", "pending")).strip(),
                    str(data.get("note", "")),
                    now,
                    now,
                ),
            )
            pid = cur.lastrowid
            row = conn.execute("SELECT * FROM predictions WHERE id = ?", (pid,)).fetchone()
        return dict(row)

    def delete_prediction(self, pred_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM predictions WHERE id = ?", (int(pred_id),))
            return cur.rowcount > 0

    # ── Notes ────────────────────────────────────────────────
    def list_notes(self, symbol: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM notes WHERE symbol = ? ORDER BY id DESC",
                (symbol.strip(),),
            ).fetchall()
        return [dict(r) for r in rows]

    def create_note(self, symbol: str, content: str, tag: str = "研报") -> Dict[str, Any]:
        now = _utc_now()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO notes(symbol, tag, content, created_at) VALUES(?, ?, ?, ?)",
                (symbol.strip(), str(tag or "研报").strip(), str(content), now),
            )
            nid = cur.lastrowid
            row = conn.execute("SELECT * FROM notes WHERE id = ?", (nid,)).fetchone()
        return dict(row)

    def delete_note(self, note_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM notes WHERE id = ?", (int(note_id),))
            return cur.rowcount > 0

    # ── Custom Strategies ────────────────────────────────────
    def list_custom_strategies(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM custom_strategies ORDER BY id DESC").fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["config"] = json.loads(item.pop("config_json"))
            out.append(item)
        return out

    def create_custom_strategy(
        self, name: str, config: Dict[str, Any], stage: str = "v6", description: str = ""
    ) -> Dict[str, Any]:
        now = _utc_now()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO custom_strategies(name, stage, config_json, description, created_at, updated_at)
                VALUES(?, ?, ?, ?, ?, ?)
                """,
                (str(name).strip(), str(stage or "v6").strip(), json.dumps(config, ensure_ascii=False), str(description or ""), now, now),
            )
            sid = cur.lastrowid
            row = conn.execute("SELECT * FROM custom_strategies WHERE id = ?", (sid,)).fetchone()
        item = dict(row)
        item["config"] = json.loads(item.pop("config_json"))
        return item

    def delete_custom_strategy(self, strat_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM custom_strategies WHERE id = ?", (int(strat_id),))
            return cur.rowcount > 0
