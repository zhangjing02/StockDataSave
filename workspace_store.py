#!/usr/bin/env python3
"""Dual-backend persistence store for StockDataSave (Neon Postgres + SQLite fallback).

Supports multi-user authentication, per-user personal API keys, and user-scoped
workspace data (symbol params, prediction ledger, research notes, and custom
strategies). Automatically selects Neon Postgres when `DATABASE_URL` is a
`postgres://` or `postgresql://` DSN; falls back to local SQLite WAL mode.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_postgres_dsn(dsn: Optional[str]) -> bool:
    s = str(dsn or "").strip().lower()
    return s.startswith("postgres://") or s.startswith("postgresql://")


class WorkspaceStore:
    def __init__(self, db_path: str, database_url: Optional[str] = None) -> None:
        self.db_path = os.path.abspath(db_path)
        self.database_url = str(database_url if database_url is not None else os.environ.get("DATABASE_URL", "")).strip()
        self.is_pg = _is_postgres_dsn(self.database_url)
        self.backend_name = "neon_postgres" if self.is_pg else "sqlite"
        self._lock = threading.Lock()
        self._pg_mod = None
        self._pg_dict_row = None

        if self.is_pg:
            try:
                import psycopg
                from psycopg.rows import dict_row
            except ImportError as exc:
                raise RuntimeError("psycopg[binary] is required when DATABASE_URL points to Postgres") from exc
            self._pg_mod = psycopg
            self._pg_dict_row = dict_row
        else:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)

        self._init_schema()

    def _connect_sqlite(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _connect_pg(self):
        return self._pg_mod.connect(self.database_url, row_factory=self._pg_dict_row, connect_timeout=10)

    def _fmt_sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.is_pg else sql

    def _fetchone(self, sql: str, params: Tuple[Any, ...] = ()) -> Optional[Dict[str, Any]]:
        q = self._fmt_sql(sql)
        if self.is_pg:
            with self._connect_pg() as conn:
                with conn.cursor() as cur:
                    cur.execute(q, params)
                    row = cur.fetchone()
                    return dict(row) if row else None
        with self._connect_sqlite() as conn:
            row = conn.execute(q, params).fetchone()
            return dict(row) if row else None

    def _fetchall(self, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
        q = self._fmt_sql(sql)
        if self.is_pg:
            with self._connect_pg() as conn:
                with conn.cursor() as cur:
                    cur.execute(q, params)
                    return [dict(r) for r in cur.fetchall()]
        with self._connect_sqlite() as conn:
            return [dict(r) for r in conn.execute(q, params).fetchall()]

    def _execute(self, sql: str, params: Tuple[Any, ...] = ()) -> int:
        q = self._fmt_sql(sql)
        if self.is_pg:
            with self._lock, self._connect_pg() as conn:
                with conn.cursor() as cur:
                    cur.execute(q, params)
                    rc = int(cur.rowcount or 0)
                conn.commit()
                return rc
        with self._lock, self._connect_sqlite() as conn:
            cur = conn.execute(q, params)
            conn.commit()
            return int(cur.rowcount or 0)

    def _insert_returning(self, sql_pg_ret: str, sql_sqlite: str, params: Tuple[Any, ...], fetch_sql_sqlite: str) -> Dict[str, Any]:
        if self.is_pg:
            with self._lock, self._connect_pg() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql_pg_ret, params)
                    row = cur.fetchone()
                conn.commit()
                return dict(row)
        with self._lock, self._connect_sqlite() as conn:
            cur = conn.execute(sql_sqlite, params)
            new_id = cur.lastrowid
            row = conn.execute(fetch_sql_sqlite, (new_id,)).fetchone()
            conn.commit()
            return dict(row)

    def _init_schema(self) -> None:
        if self.is_pg:
            ddl_stmts = [
                """
                CREATE TABLE IF NOT EXISTS users (
                    id BIGSERIAL PRIMARY KEY,
                    email TEXT UNIQUE NOT NULL,
                    display_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS api_keys (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    label TEXT NOT NULL,
                    key_prefix TEXT NOT NULL,
                    key_hash TEXT UNIQUE NOT NULL,
                    scopes TEXT NOT NULL DEFAULT 'paper:trade,strategy:write',
                    created_at TEXT NOT NULL,
                    last_used_at TEXT,
                    revoked_at TEXT
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS user_symbol_params (
                    user_id BIGINT NOT NULL DEFAULT 0,
                    symbol TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, symbol)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS predictions (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL DEFAULT 0,
                    symbol TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    signal_date TEXT NOT NULL,
                    entry_price DOUBLE PRECISION,
                    target_pct DOUBLE PRECISION,
                    horizon_days INTEGER,
                    status TEXT NOT NULL DEFAULT 'pending',
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS notes (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL DEFAULT 0,
                    symbol TEXT NOT NULL,
                    tag TEXT NOT NULL DEFAULT '研报',
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS custom_strategies (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL DEFAULT 0,
                    name TEXT NOT NULL,
                    stage TEXT NOT NULL DEFAULT 'v6',
                    config_json TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                "CREATE INDEX IF NOT EXISTS idx_api_keys_user ON api_keys(user_id)",
                "CREATE INDEX IF NOT EXISTS idx_predictions_user ON predictions(user_id)",
                "CREATE INDEX IF NOT EXISTS idx_notes_user_sym ON notes(user_id, symbol)",
                "CREATE INDEX IF NOT EXISTS idx_custom_strat_user ON custom_strategies(user_id)",
            ]
            with self._lock, self._connect_pg() as conn:
                with conn.cursor() as cur:
                    for stmt in ddl_stmts:
                        cur.execute(stmt)
                conn.commit()
            return

        with self._lock, self._connect_sqlite() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT UNIQUE NOT NULL,
                    display_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS api_keys (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    label TEXT NOT NULL,
                    key_prefix TEXT NOT NULL,
                    key_hash TEXT UNIQUE NOT NULL,
                    scopes TEXT NOT NULL DEFAULT 'paper:trade,strategy:write',
                    created_at TEXT NOT NULL,
                    last_used_at TEXT,
                    revoked_at TEXT
                );
                CREATE TABLE IF NOT EXISTS user_symbol_params (
                    user_id INTEGER NOT NULL DEFAULT 0,
                    symbol TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, symbol)
                );
                CREATE TABLE IF NOT EXISTS symbol_params (
                    symbol TEXT PRIMARY KEY,
                    params_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS predictions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL DEFAULT 0,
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
                    user_id INTEGER NOT NULL DEFAULT 0,
                    symbol TEXT NOT NULL,
                    tag TEXT NOT NULL DEFAULT '研报',
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS custom_strategies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL DEFAULT 0,
                    name TEXT NOT NULL,
                    stage TEXT NOT NULL DEFAULT 'v6',
                    config_json TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            # Migrate existing legacy SQLite DBs safely if `user_id` column is missing
            for tbl in ("predictions", "notes", "custom_strategies"):
                cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                if "user_id" not in cols:
                    conn.execute(f"ALTER TABLE {tbl} ADD COLUMN user_id INTEGER NOT NULL DEFAULT 0")
            # Copy legacy symbol_params rows into user_symbol_params(user_id=0) once
            conn.execute(
                """
                INSERT OR IGNORE INTO user_symbol_params(user_id, symbol, params_json, updated_at)
                SELECT 0, symbol, params_json, updated_at FROM symbol_params
                """
            )
            conn.commit()

    # ── Health ───────────────────────────────────────────────
    def health_info(self) -> Dict[str, Any]:
        try:
            row = self._fetchone("SELECT COUNT(*) AS cnt FROM users")
            return {
                "backend": self.backend_name,
                "connected": True,
                "users_count": int((row or {}).get("cnt") or 0),
            }
        except Exception as exc:
            return {
                "backend": self.backend_name,
                "connected": False,
                "users_count": 0,
                "error": str(exc)[:180],
            }

    # ── Users & Auth ─────────────────────────────────────────
    @staticmethod
    def _public_user(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        return {
            "id": int(row["id"]),
            "email": str(row["email"]),
            "display_name": str(row["display_name"]),
            "role": str(row.get("role") or "user"),
            "is_active": bool(row.get("is_active", 1)),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def count_users(self) -> int:
        row = self._fetchone("SELECT COUNT(*) AS cnt FROM users")
        return int((row or {}).get("cnt") or 0)

    def create_user(self, email: str, display_name: str, password_hash: str, role: str = "user") -> Dict[str, Any]:
        now = _utc_now()
        em = str(email).strip().lower()
        dn = str(display_name).strip()
        row = self._insert_returning(
            """
            INSERT INTO users(email, display_name, password_hash, role, is_active, created_at, updated_at)
            VALUES(%s, %s, %s, %s, 1, %s, %s)
            RETURNING *
            """,
            """
            INSERT INTO users(email, display_name, password_hash, role, is_active, created_at, updated_at)
            VALUES(?, ?, ?, ?, 1, ?, ?)
            """,
            (em, dn, password_hash, role, now, now),
            "SELECT * FROM users WHERE id = ?",
        )
        return self._public_user(row) or {}

    def get_user_by_email(self, email: str, include_secret: bool = False) -> Optional[Dict[str, Any]]:
        row = self._fetchone("SELECT * FROM users WHERE email = ?", (str(email).strip().lower(),))
        if not row:
            return None
        return row if include_secret else self._public_user(row)

    def get_user_by_id(self, user_id: int, include_secret: bool = False) -> Optional[Dict[str, Any]]:
        row = self._fetchone("SELECT * FROM users WHERE id = ?", (int(user_id),))
        if not row:
            return None
        return row if include_secret else self._public_user(row)

    def update_user_profile(
        self, user_id: int, display_name: Optional[str] = None, password_hash: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        now = _utc_now()
        if display_name is not None and password_hash is not None:
            self._execute(
                "UPDATE users SET display_name = ?, password_hash = ?, updated_at = ? WHERE id = ?",
                (str(display_name).strip(), password_hash, now, int(user_id)),
            )
        elif display_name is not None:
            self._execute(
                "UPDATE users SET display_name = ?, updated_at = ? WHERE id = ?",
                (str(display_name).strip(), now, int(user_id)),
            )
        elif password_hash is not None:
            self._execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (password_hash, now, int(user_id)),
            )
        return self.get_user_by_id(user_id)

    # ── Personal API Keys ────────────────────────────────────
    def create_api_key(
        self, user_id: int, label: str, key_prefix: str, key_hash: str, scopes: str = "paper:trade,strategy:write"
    ) -> Dict[str, Any]:
        now = _utc_now()
        lbl = str(label or "Trading Bot").strip()[:60]
        row = self._insert_returning(
            """
            INSERT INTO api_keys(user_id, label, key_prefix, key_hash, scopes, created_at)
            VALUES(%s, %s, %s, %s, %s, %s)
            RETURNING id, user_id, label, key_prefix, scopes, created_at, last_used_at, revoked_at
            """,
            """
            INSERT INTO api_keys(user_id, label, key_prefix, key_hash, scopes, created_at)
            VALUES(?, ?, ?, ?, ?, ?)
            """,
            (int(user_id), lbl, str(key_prefix), str(key_hash), str(scopes), now),
            "SELECT id, user_id, label, key_prefix, scopes, created_at, last_used_at, revoked_at FROM api_keys WHERE id = ?",
        )
        return dict(row)

    def list_api_keys(self, user_id: int) -> List[Dict[str, Any]]:
        return self._fetchall(
            """
            SELECT id, user_id, label, key_prefix, scopes, created_at, last_used_at, revoked_at
            FROM api_keys
            WHERE user_id = ?
            ORDER BY id DESC
            """,
            (int(user_id),),
        )

    def revoke_api_key(self, user_id: int, key_id: int) -> bool:
        now = _utc_now()
        rc = self._execute(
            "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
            (now, int(key_id), int(user_id)),
        )
        return rc > 0

    def authenticate_api_key(self, key_hash: str) -> Optional[Dict[str, Any]]:
        row = self._fetchone(
            """
            SELECT k.id AS key_id, k.user_id, k.scopes, k.revoked_at,
                   u.id, u.email, u.display_name, u.role, u.is_active, u.created_at, u.updated_at
            FROM api_keys k
            JOIN users u ON u.id = k.user_id
            WHERE k.key_hash = ? AND k.revoked_at IS NULL AND u.is_active = 1
            """,
            (str(key_hash),),
        )
        if not row:
            return None
        try:
            self._execute("UPDATE api_keys SET last_used_at = ? WHERE id = ?", (_utc_now(), int(row["key_id"])))
        except Exception:
            pass
        user = self._public_user(row)
        if user:
            user["api_key_id"] = int(row["key_id"])
            user["scopes"] = str(row.get("scopes") or "")
        return user

    # ── User-Scoped Symbol Params ────────────────────────────
    def get_symbol_params(self, symbol: str, user_id: int = 0) -> Optional[Dict[str, Any]]:
        sym = symbol.strip()
        row = self._fetchone(
            "SELECT user_id, symbol, params_json, updated_at FROM user_symbol_params WHERE user_id = ? AND symbol = ?",
            (int(user_id), sym),
        )
        if not row:
            return None
        return {
            "user_id": int(row["user_id"]),
            "symbol": row["symbol"],
            "params": json.loads(row["params_json"]),
            "updated_at": row["updated_at"],
        }

    def upsert_symbol_params(self, symbol: str, params: Dict[str, Any], user_id: int = 0) -> Dict[str, Any]:
        sym = symbol.strip()
        now = _utc_now()
        payload = json.dumps(params, ensure_ascii=False)
        self._execute(
            """
            INSERT INTO user_symbol_params(user_id, symbol, params_json, updated_at)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(user_id, symbol) DO UPDATE SET
                params_json = excluded.params_json,
                updated_at = excluded.updated_at
            """,
            (int(user_id), sym, payload, now),
        )
        return {"user_id": int(user_id), "symbol": sym, "params": params, "updated_at": now}

    # ── User-Scoped Predictions ──────────────────────────────
    def list_predictions(
        self, symbol: Optional[str] = None, status: Optional[str] = None, user_id: int = 0
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = ["user_id = ?"]
        args: List[Any] = [int(user_id)]
        if symbol:
            clauses.append("symbol = ?")
            args.append(symbol.strip())
        if status:
            clauses.append("status = ?")
            args.append(status.strip())
        sql = f"SELECT * FROM predictions WHERE {' AND '.join(clauses)} ORDER BY id DESC"
        return self._fetchall(sql, tuple(args))

    def create_prediction(self, data: Dict[str, Any], user_id: int = 0) -> Dict[str, Any]:
        now = _utc_now()
        params = (
            int(user_id),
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
        )
        return self._insert_returning(
            """
            INSERT INTO predictions(user_id, symbol, strategy, signal_date, entry_price, target_pct, horizon_days, status, note, created_at, updated_at)
            VALUES(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            """
            INSERT INTO predictions(user_id, symbol, strategy, signal_date, entry_price, target_pct, horizon_days, status, note, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            params,
            "SELECT * FROM predictions WHERE id = ?",
        )

    def delete_prediction(self, pred_id: int, user_id: int = 0) -> bool:
        return self._execute("DELETE FROM predictions WHERE id = ? AND user_id = ?", (int(pred_id), int(user_id))) > 0

    # ── User-Scoped Notes ────────────────────────────────────
    def list_notes(self, symbol: str, user_id: int = 0) -> List[Dict[str, Any]]:
        return self._fetchall(
            "SELECT * FROM notes WHERE user_id = ? AND symbol = ? ORDER BY id DESC",
            (int(user_id), symbol.strip()),
        )

    def create_note(self, symbol: str, content: str, tag: str = "研报", user_id: int = 0) -> Dict[str, Any]:
        now = _utc_now()
        return self._insert_returning(
            "INSERT INTO notes(user_id, symbol, tag, content, created_at) VALUES(%s, %s, %s, %s, %s) RETURNING *",
            "INSERT INTO notes(user_id, symbol, tag, content, created_at) VALUES(?, ?, ?, ?, ?)",
            (int(user_id), symbol.strip(), str(tag or "研报").strip(), str(content), now),
            "SELECT * FROM notes WHERE id = ?",
        )

    def delete_note(self, note_id: int, user_id: int = 0) -> bool:
        return self._execute("DELETE FROM notes WHERE id = ? AND user_id = ?", (int(note_id), int(user_id))) > 0

    # ── User-Scoped Custom Strategies ────────────────────────
    def list_custom_strategies(self, user_id: int = 0) -> List[Dict[str, Any]]:
        rows = self._fetchall("SELECT * FROM custom_strategies WHERE user_id = ? ORDER BY id DESC", (int(user_id),))
        out: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["config"] = json.loads(item.pop("config_json"))
            out.append(item)
        return out

    def create_custom_strategy(
        self, name: str, config: Dict[str, Any], stage: str = "v6", description: str = "", user_id: int = 0
    ) -> Dict[str, Any]:
        now = _utc_now()
        row = self._insert_returning(
            """
            INSERT INTO custom_strategies(user_id, name, stage, config_json, description, created_at, updated_at)
            VALUES(%s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            """
            INSERT INTO custom_strategies(user_id, name, stage, config_json, description, created_at, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(user_id),
                str(name).strip(),
                str(stage or "v6").strip(),
                json.dumps(config, ensure_ascii=False),
                str(description or ""),
                now,
                now,
            ),
            "SELECT * FROM custom_strategies WHERE id = ?",
        )
        row["config"] = json.loads(row.pop("config_json"))
        return row

    def delete_custom_strategy(self, strat_id: int, user_id: int = 0) -> bool:
        return self._execute(
            "DELETE FROM custom_strategies WHERE id = ? AND user_id = ?",
            (int(strat_id), int(user_id)),
        ) > 0
