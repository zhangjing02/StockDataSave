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
                """
                CREATE TABLE IF NOT EXISTS paper_accounts (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    name TEXT NOT NULL DEFAULT 'default',
                    account_type TEXT NOT NULL DEFAULT 'margin',
                    fee_preset TEXT NOT NULL DEFAULT 'ibkr_tiered',
                    fee_config_json TEXT NOT NULL,
                    initial_capital DOUBLE PRECISION NOT NULL,
                    net_deposits DOUBLE PRECISION NOT NULL,
                    cash DOUBLE PRECISION NOT NULL,
                    realized_pnl DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    total_fees_paid DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    total_interest_paid DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    pdt_enforced INTEGER NOT NULL DEFAULT 0,
                    last_interest_date TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, name)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS paper_cash_ledger (
                    id BIGSERIAL PRIMARY KEY,
                    account_id BIGINT NOT NULL REFERENCES paper_accounts(id) ON DELETE CASCADE,
                    user_id BIGINT NOT NULL,
                    entry_type TEXT NOT NULL,
                    amount DOUBLE PRECISION NOT NULL,
                    balance_after DOUBLE PRECISION NOT NULL,
                    ref_order_id BIGINT,
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS paper_positions (
                    id BIGSERIAL PRIMARY KEY,
                    account_id BIGINT NOT NULL REFERENCES paper_accounts(id) ON DELETE CASCADE,
                    user_id BIGINT NOT NULL,
                    symbol TEXT NOT NULL,
                    qty DOUBLE PRECISION NOT NULL,
                    avg_cost DOUBLE PRECISION NOT NULL,
                    realized_pnl DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    lots_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL,
                    UNIQUE(account_id, symbol)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS paper_orders (
                    id BIGSERIAL PRIMARY KEY,
                    account_id BIGINT NOT NULL REFERENCES paper_accounts(id) ON DELETE CASCADE,
                    user_id BIGINT NOT NULL,
                    client_order_id TEXT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    qty DOUBLE PRECISION NOT NULL,
                    limit_price DOUBLE PRECISION,
                    filled_qty DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    avg_fill_price DOUBLE PRECISION,
                    status TEXT NOT NULL,
                    reject_reason TEXT DEFAULT '',
                    strategy_id TEXT DEFAULT '',
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS paper_fills (
                    id BIGSERIAL PRIMARY KEY,
                    order_id BIGINT NOT NULL REFERENCES paper_orders(id) ON DELETE CASCADE,
                    account_id BIGINT NOT NULL,
                    user_id BIGINT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    qty DOUBLE PRECISION NOT NULL,
                    mark_price DOUBLE PRECISION NOT NULL,
                    exec_price DOUBLE PRECISION NOT NULL,
                    notional DOUBLE PRECISION NOT NULL,
                    commission DOUBLE PRECISION NOT NULL,
                    sec_fee DOUBLE PRECISION NOT NULL,
                    finra_taf DOUBLE PRECISION NOT NULL,
                    slippage_cost DOUBLE PRECISION NOT NULL,
                    total_fee DOUBLE PRECISION NOT NULL,
                    realized_pnl_gross DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    realized_pnl_net DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    is_day_trade INTEGER NOT NULL DEFAULT 0,
                    strategy_id TEXT DEFAULT '',
                    filled_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS paper_equity_snapshots (
                    id BIGSERIAL PRIMARY KEY,
                    account_id BIGINT NOT NULL REFERENCES paper_accounts(id) ON DELETE CASCADE,
                    user_id BIGINT NOT NULL,
                    snap_date TEXT NOT NULL,
                    equity DOUBLE PRECISION NOT NULL,
                    cash DOUBLE PRECISION NOT NULL,
                    long_mv DOUBLE PRECISION NOT NULL,
                    short_mv DOUBLE PRECISION NOT NULL,
                    initial_margin_req DOUBLE PRECISION NOT NULL,
                    maintenance_margin_req DOUBLE PRECISION NOT NULL,
                    unrealized_pnl DOUBLE PRECISION NOT NULL,
                    realized_pnl DOUBLE PRECISION NOT NULL,
                    total_fees_paid DOUBLE PRECISION NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(account_id, snap_date)
                )
                """,
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_paper_orders_idem ON paper_orders(user_id, client_order_id) WHERE client_order_id IS NOT NULL",
                "CREATE INDEX IF NOT EXISTS idx_paper_orders_acct ON paper_orders(account_id, id DESC)",
                "CREATE INDEX IF NOT EXISTS idx_paper_fills_acct ON paper_fills(account_id, id DESC)",
                "CREATE INDEX IF NOT EXISTS idx_paper_ledger_acct ON paper_cash_ledger(account_id, id DESC)",
                """
                CREATE TABLE IF NOT EXISTS user_strategies (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    slug TEXT NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    code TEXT NOT NULL,
                    params_json TEXT NOT NULL DEFAULT '{}',
                    entrypoint TEXT NOT NULL DEFAULT 'generate_signals',
                    ast_hash TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    compile_status TEXT NOT NULL DEFAULT 'passed',
                    last_smoke_ms DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    last_signal_summary_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, slug)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS user_strategy_versions (
                    id BIGSERIAL PRIMARY KEY,
                    strategy_id BIGINT NOT NULL REFERENCES user_strategies(id) ON DELETE CASCADE,
                    user_id BIGINT NOT NULL,
                    version INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    params_json TEXT NOT NULL DEFAULT '{}',
                    ast_hash TEXT NOT NULL,
                    commit_note TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS strategy_reviews (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    strategy_id TEXT NOT NULL,
                    period_type TEXT NOT NULL,
                    start_date TEXT NOT NULL,
                    end_date TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    regime_json TEXT NOT NULL,
                    findings_json TEXT NOT NULL,
                    user_notes TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                "CREATE INDEX IF NOT EXISTS idx_user_strategies_user ON user_strategies(user_id)",
                "CREATE INDEX IF NOT EXISTS idx_user_strat_ver ON user_strategy_versions(strategy_id, version DESC)",
                "CREATE INDEX IF NOT EXISTS idx_strategy_reviews_user ON strategy_reviews(user_id, created_at DESC)",
                """
                CREATE TABLE IF NOT EXISTS user_favorites (
                    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    symbol TEXT NOT NULL,
                    market TEXT NOT NULL DEFAULT 'us_stock',
                    display_name TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, symbol)
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS email_otp_codes (
                    id BIGSERIAL PRIMARY KEY,
                    email TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    code_hash TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    consumed_at TEXT,
                    created_at TEXT NOT NULL
                )
                """,
                "CREATE INDEX IF NOT EXISTS idx_favorites_user ON user_favorites(user_id, created_at DESC)",
                "CREATE INDEX IF NOT EXISTS idx_email_otp_lookup ON email_otp_codes(email, purpose, id DESC)",
                "ALTER TABLE paper_accounts ADD COLUMN IF NOT EXISTS currency TEXT NOT NULL DEFAULT 'USD'",
                "ALTER TABLE paper_positions ADD COLUMN IF NOT EXISTS asset_class TEXT NOT NULL DEFAULT 'equity'",
                "ALTER TABLE paper_positions ADD COLUMN IF NOT EXISTS multiplier DOUBLE PRECISION NOT NULL DEFAULT 1.0",
                "ALTER TABLE paper_positions ADD COLUMN IF NOT EXISTS option_meta_json TEXT NOT NULL DEFAULT '{}'",
                "ALTER TABLE paper_orders ADD COLUMN IF NOT EXISTS asset_class TEXT NOT NULL DEFAULT 'equity'",
                "ALTER TABLE paper_orders ADD COLUMN IF NOT EXISTS multiplier DOUBLE PRECISION NOT NULL DEFAULT 1.0",
                "ALTER TABLE paper_orders ADD COLUMN IF NOT EXISTS action TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE paper_orders ADD COLUMN IF NOT EXISTS combo_id TEXT DEFAULT ''",
                "ALTER TABLE paper_orders ADD COLUMN IF NOT EXISTS option_meta_json TEXT NOT NULL DEFAULT '{}'",
                "ALTER TABLE paper_fills ADD COLUMN IF NOT EXISTS asset_class TEXT NOT NULL DEFAULT 'equity'",
                "ALTER TABLE paper_fills ADD COLUMN IF NOT EXISTS multiplier DOUBLE PRECISION NOT NULL DEFAULT 1.0",
                "ALTER TABLE paper_fills ADD COLUMN IF NOT EXISTS action TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE paper_fills ADD COLUMN IF NOT EXISTS combo_id TEXT DEFAULT ''",
                """
                UPDATE paper_accounts SET name = 'us'
                WHERE name = 'default'
                  AND NOT EXISTS (
                      SELECT 1 FROM paper_accounts pa2
                      WHERE pa2.user_id = paper_accounts.user_id AND pa2.name = 'us'
                  )
                """,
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
                CREATE TABLE IF NOT EXISTS paper_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    name TEXT NOT NULL DEFAULT 'default',
                    account_type TEXT NOT NULL DEFAULT 'margin',
                    fee_preset TEXT NOT NULL DEFAULT 'ibkr_tiered',
                    fee_config_json TEXT NOT NULL,
                    initial_capital REAL NOT NULL,
                    net_deposits REAL NOT NULL,
                    cash REAL NOT NULL,
                    realized_pnl REAL NOT NULL DEFAULT 0.0,
                    total_fees_paid REAL NOT NULL DEFAULT 0.0,
                    total_interest_paid REAL NOT NULL DEFAULT 0.0,
                    pdt_enforced INTEGER NOT NULL DEFAULT 0,
                    last_interest_date TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, name)
                );
                CREATE TABLE IF NOT EXISTS paper_cash_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL REFERENCES paper_accounts(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL,
                    entry_type TEXT NOT NULL,
                    amount REAL NOT NULL,
                    balance_after REAL NOT NULL,
                    ref_order_id INTEGER,
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL REFERENCES paper_accounts(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    qty REAL NOT NULL,
                    avg_cost REAL NOT NULL,
                    realized_pnl REAL NOT NULL DEFAULT 0.0,
                    lots_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL,
                    UNIQUE(account_id, symbol)
                );
                CREATE TABLE IF NOT EXISTS paper_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL REFERENCES paper_accounts(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL,
                    client_order_id TEXT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    qty REAL NOT NULL,
                    limit_price REAL,
                    filled_qty REAL NOT NULL DEFAULT 0.0,
                    avg_fill_price REAL,
                    status TEXT NOT NULL,
                    reject_reason TEXT DEFAULT '',
                    strategy_id TEXT DEFAULT '',
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_fills (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id INTEGER NOT NULL REFERENCES paper_orders(id) ON DELETE CASCADE,
                    account_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    qty REAL NOT NULL,
                    mark_price REAL NOT NULL,
                    exec_price REAL NOT NULL,
                    notional REAL NOT NULL,
                    commission REAL NOT NULL,
                    sec_fee REAL NOT NULL,
                    finra_taf REAL NOT NULL,
                    slippage_cost REAL NOT NULL,
                    total_fee REAL NOT NULL,
                    realized_pnl_gross REAL NOT NULL DEFAULT 0.0,
                    realized_pnl_net REAL NOT NULL DEFAULT 0.0,
                    is_day_trade INTEGER NOT NULL DEFAULT 0,
                    strategy_id TEXT DEFAULT '',
                    filled_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_equity_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id INTEGER NOT NULL REFERENCES paper_accounts(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL,
                    snap_date TEXT NOT NULL,
                    equity REAL NOT NULL,
                    cash REAL NOT NULL,
                    long_mv REAL NOT NULL,
                    short_mv REAL NOT NULL,
                    initial_margin_req REAL NOT NULL,
                    maintenance_margin_req REAL NOT NULL,
                    unrealized_pnl REAL NOT NULL,
                    realized_pnl REAL NOT NULL,
                    total_fees_paid REAL NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(account_id, snap_date)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_paper_orders_idem ON paper_orders(user_id, client_order_id) WHERE client_order_id IS NOT NULL;
                CREATE INDEX IF NOT EXISTS idx_paper_orders_acct ON paper_orders(account_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_paper_fills_acct ON paper_fills(account_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_paper_ledger_acct ON paper_cash_ledger(account_id, id DESC);
                CREATE TABLE IF NOT EXISTS user_strategies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    slug TEXT NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    code TEXT NOT NULL,
                    params_json TEXT NOT NULL DEFAULT '{}',
                    entrypoint TEXT NOT NULL DEFAULT 'generate_signals',
                    ast_hash TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    compile_status TEXT NOT NULL DEFAULT 'passed',
                    last_smoke_ms REAL NOT NULL DEFAULT 0.0,
                    last_signal_summary_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, slug)
                );
                CREATE TABLE IF NOT EXISTS user_strategy_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    strategy_id INTEGER NOT NULL REFERENCES user_strategies(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL,
                    version INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    params_json TEXT NOT NULL DEFAULT '{}',
                    ast_hash TEXT NOT NULL,
                    commit_note TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS strategy_reviews (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    strategy_id TEXT NOT NULL,
                    period_type TEXT NOT NULL,
                    start_date TEXT NOT NULL,
                    end_date TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    regime_json TEXT NOT NULL,
                    findings_json TEXT NOT NULL,
                    user_notes TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_user_strategies_user ON user_strategies(user_id);
                CREATE INDEX IF NOT EXISTS idx_user_strat_ver ON user_strategy_versions(strategy_id, version DESC);
                CREATE INDEX IF NOT EXISTS idx_strategy_reviews_user ON strategy_reviews(user_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS user_favorites (
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    symbol TEXT NOT NULL,
                    market TEXT NOT NULL DEFAULT 'us_stock',
                    display_name TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, symbol)
                );
                CREATE TABLE IF NOT EXISTS email_otp_codes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    code_hash TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    consumed_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_favorites_user ON user_favorites(user_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_email_otp_lookup ON email_otp_codes(email, purpose, id DESC);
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
            # Wave B idempotent SQLite column migrations for multi-market & options
            sqlite_migrations = {
                "paper_accounts": [("currency", "TEXT NOT NULL DEFAULT 'USD'")],
                "paper_positions": [
                    ("asset_class", "TEXT NOT NULL DEFAULT 'equity'"),
                    ("multiplier", "REAL NOT NULL DEFAULT 1.0"),
                    ("option_meta_json", "TEXT NOT NULL DEFAULT '{}'"),
                ],
                "paper_orders": [
                    ("asset_class", "TEXT NOT NULL DEFAULT 'equity'"),
                    ("multiplier", "REAL NOT NULL DEFAULT 1.0"),
                    ("action", "TEXT NOT NULL DEFAULT ''"),
                    ("combo_id", "TEXT DEFAULT ''"),
                    ("option_meta_json", "TEXT NOT NULL DEFAULT '{}'"),
                ],
                "paper_fills": [
                    ("asset_class", "TEXT NOT NULL DEFAULT 'equity'"),
                    ("multiplier", "REAL NOT NULL DEFAULT 1.0"),
                    ("action", "TEXT NOT NULL DEFAULT ''"),
                    ("combo_id", "TEXT DEFAULT ''"),
                ],
            }
            for tbl, col_defs in sqlite_migrations.items():
                existing_cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
                for cname, cdef in col_defs:
                    if cname not in existing_cols:
                        conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {cname} {cdef}")
            conn.execute(
                """
                UPDATE paper_accounts SET name = 'us'
                WHERE name = 'default'
                  AND NOT EXISTS (
                      SELECT 1 FROM paper_accounts pa2
                      WHERE pa2.user_id = paper_accounts.user_id AND pa2.name = 'us'
                  )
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

    # ── Phase 2 + Wave B: Multi-Market Paper Trading Accounts, Orders, Fills & Ledger ──
    @staticmethod
    def _decode_paper_account(row: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(row)
        out["id"] = int(out["id"])
        out["user_id"] = int(out["user_id"])
        mkt = str(out.get("name") or "us").strip().lower()
        if mkt == "default":
            mkt = "us"
        out["market"] = mkt
        out["currency"] = str(out.get("currency") or ("CNY" if mkt == "cn" else ("USDT" if mkt == "crypto" else "USD")))
        out["initial_capital"] = float(out["initial_capital"])
        out["net_deposits"] = float(out["net_deposits"])
        out["cash"] = float(out["cash"])
        out["realized_pnl"] = float(out["realized_pnl"])
        out["total_fees_paid"] = float(out["total_fees_paid"])
        out["total_interest_paid"] = float(out["total_interest_paid"])
        out["pdt_enforced"] = bool(out.get("pdt_enforced", 0))
        out["fee_config"] = json.loads(out.pop("fee_config_json"))
        return out

    @staticmethod
    def _decode_paper_position(row: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(row)
        out["id"] = int(out["id"])
        out["account_id"] = int(out["account_id"])
        out["user_id"] = int(out["user_id"])
        out["asset_class"] = str(out.get("asset_class") or "equity")
        out["multiplier"] = int(float(out.get("multiplier") or 1.0))
        out["qty"] = float(out["qty"])
        out["avg_cost"] = float(out["avg_cost"])
        out["realized_pnl"] = float(out["realized_pnl"])
        out["lots"] = json.loads(out.pop("lots_json") or "[]")
        out["option_meta"] = json.loads(out.pop("option_meta_json", "{}") or "{}")
        return out

    def _run_tx(self, fn):
        if self.is_pg:
            with self._lock, self._connect_pg() as conn:
                with conn.cursor() as cur:
                    res = fn(cur, True)
                conn.commit()
                return res
        with self._lock:
            conn = self._connect_sqlite()
            try:
                cur = conn.cursor()
                res = fn(cur, False)
                conn.commit()
                return res
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _exec_returning_cur(self, cur, is_pg: bool, sql_pg_ret: str, sql_sqlite: str, params: Tuple[Any, ...], fetch_sqlite_sql: str) -> Dict[str, Any]:
        if is_pg:
            cur.execute(sql_pg_ret, params)
            return dict(cur.fetchone())
        cur.execute(sql_sqlite, params)
        new_id = cur.lastrowid
        row = cur.execute(fetch_sqlite_sql, (new_id,)).fetchone()
        return dict(row)

    def _upsert_snapshot_cur(self, cur, is_pg: bool, account_id: int, user_id: int, snap_date: str, summary: Dict[str, Any], now: str) -> None:
        sql = self._fmt_sql(
            """
            INSERT INTO paper_equity_snapshots(
                account_id, user_id, snap_date, equity, cash, long_mv, short_mv,
                initial_margin_req, maintenance_margin_req, unrealized_pnl, realized_pnl,
                total_fees_paid, created_at
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, snap_date) DO UPDATE SET
                equity = excluded.equity,
                cash = excluded.cash,
                long_mv = excluded.long_mv,
                short_mv = excluded.short_mv,
                initial_margin_req = excluded.initial_margin_req,
                maintenance_margin_req = excluded.maintenance_margin_req,
                unrealized_pnl = excluded.unrealized_pnl,
                realized_pnl = excluded.realized_pnl,
                total_fees_paid = excluded.total_fees_paid,
                created_at = excluded.created_at
            """
        )
        cur.execute(
            sql,
            (
                int(account_id),
                int(user_id),
                str(snap_date)[:10],
                float(summary["equity"]),
                float(summary["cash"]),
                float(summary["long_mv"]),
                float(summary["short_mv"]),
                float(summary["initial_margin_req"]),
                float(summary["maintenance_margin_req"]),
                float(summary["unrealized_pnl"]),
                float(summary["realized_pnl"]),
                float(summary["total_fees_paid"]),
                now,
            ),
        )

    def get_or_create_paper_account(
        self,
        user_id: int,
        market: str = "us",
        default_capital: Optional[float] = None,
        default_fee_preset: Optional[str] = None,
        default_fee_config: Optional[Dict[str, float]] = None,
    ) -> Dict[str, Any]:
        import paper_engine as pe

        uid = int(user_id)
        mkt = pe.normalize_market(market)
        mcfg = pe.MARKET_CONFIGS[mkt]
        acct_type = mcfg["default_account_type"]
        preset = default_fee_preset or mcfg["default_fee_preset"]
        fee_cfg = default_fee_config or pe.normalize_fee_config(preset)
        fee_json = json.dumps(fee_cfg, ensure_ascii=False)
        cap = float(default_capital if default_capital is not None else mcfg["default_capital"])
        ccy = mcfg["currency"]
        label = mcfg["label"]
        now = _utc_now()
        today = now[:10]

        def _tx(cur, is_pg: bool) -> Dict[str, Any]:
            cur.execute(self._fmt_sql("SELECT * FROM paper_accounts WHERE user_id = ? AND name = ?"), (uid, mkt))
            row = cur.fetchone()
            if row:
                return dict(row)
            acct = self._exec_returning_cur(
                cur,
                is_pg,
                """
                INSERT INTO paper_accounts(
                    user_id, name, currency, account_type, fee_preset, fee_config_json,
                    initial_capital, net_deposits, cash, realized_pnl, total_fees_paid,
                    total_interest_paid, pdt_enforced, last_interest_date, created_at, updated_at
                )
                VALUES(%s, %s, %s, %s, %s, %s, %s, %s, %s, 0.0, 0.0, 0.0, 0, %s, %s, %s)
                RETURNING *
                """,
                """
                INSERT INTO paper_accounts(
                    user_id, name, currency, account_type, fee_preset, fee_config_json,
                    initial_capital, net_deposits, cash, realized_pnl, total_fees_paid,
                    total_interest_paid, pdt_enforced, last_interest_date, created_at, updated_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, 0.0, 0.0, 0, ?, ?, ?)
                """,
                (uid, mkt, ccy, acct_type, preset, fee_json, cap, cap, cap, today, now, now),
                "SELECT * FROM paper_accounts WHERE id = ?",
            )
            aid = int(acct["id"])
            cur.execute(
                self._fmt_sql(
                    """
                    INSERT INTO paper_cash_ledger(account_id, user_id, entry_type, amount, balance_after, ref_order_id, note, created_at)
                    VALUES(?, ?, 'initial_deposit', ?, ?, NULL, ?, ?)
                    """
                ),
                (aid, uid, cap, cap, f"{label} ({ccy}) 初始化资金", now),
            )
            init_summary = {
                "equity": cap,
                "cash": cap,
                "long_mv": 0.0,
                "short_mv": 0.0,
                "initial_margin_req": 0.0,
                "maintenance_margin_req": 0.0,
                "unrealized_pnl": 0.0,
                "realized_pnl": 0.0,
                "total_fees_paid": 0.0,
            }
            self._upsert_snapshot_cur(cur, is_pg, aid, uid, today, init_summary, now)
            return acct

        return self._decode_paper_account(self._run_tx(_tx))

    def update_paper_account_config(
        self,
        user_id: int,
        account_type: str,
        fee_preset: str,
        fee_config: Dict[str, float],
        pdt_enforced: bool,
        market: str = "us",
    ) -> Dict[str, Any]:
        import paper_engine as pe

        uid = int(user_id)
        mkt = pe.normalize_market(market)
        self.get_or_create_paper_account(uid, market=mkt)
        now = _utc_now()
        self._execute(
            """
            UPDATE paper_accounts
            SET account_type = ?, fee_preset = ?, fee_config_json = ?, pdt_enforced = ?, updated_at = ?
            WHERE user_id = ? AND name = ?
            """,
            (
                str(account_type).strip().lower(),
                str(fee_preset).strip().lower(),
                json.dumps(fee_config, ensure_ascii=False),
                1 if pdt_enforced else 0,
                now,
                uid,
                mkt,
            ),
        )
        return self.get_or_create_paper_account(uid, market=mkt)

    def apply_paper_cash_action(
        self,
        user_id: int,
        action: str,
        amount: float,
        note: str = "",
        summary_after_fn=None,
        market: str = "us",
    ) -> Dict[str, Any]:
        import paper_engine as pe

        uid = int(user_id)
        mkt = pe.normalize_market(market)
        csym = pe.MARKET_CONFIGS[mkt]["symbol"]
        self.get_or_create_paper_account(uid, market=mkt)
        act = str(action).strip().lower()
        amt = round(float(amount), 2)
        now = _utc_now()
        today = now[:10]

        def _tx(cur, is_pg: bool) -> Dict[str, Any]:
            cur.execute(self._fmt_sql("SELECT * FROM paper_accounts WHERE user_id = ? AND name = ?"), (uid, mkt))
            row = cur.fetchone()
            if not row:
                raise ValueError("Paper account not found")
            acct = dict(row)
            aid = int(acct["id"])

            if act == "reset":
                cur.execute(self._fmt_sql("DELETE FROM paper_positions WHERE account_id = ?"), (aid,))
                cur.execute(self._fmt_sql("DELETE FROM paper_fills WHERE account_id = ?"), (aid,))
                cur.execute(self._fmt_sql("DELETE FROM paper_orders WHERE account_id = ?"), (aid,))
                cur.execute(self._fmt_sql("DELETE FROM paper_equity_snapshots WHERE account_id = ?"), (aid,))
                cur.execute(self._fmt_sql("DELETE FROM paper_cash_ledger WHERE account_id = ?"), (aid,))
                cur.execute(
                    self._fmt_sql(
                        """
                        UPDATE paper_accounts
                        SET initial_capital = ?, net_deposits = ?, cash = ?, realized_pnl = 0.0,
                            total_fees_paid = 0.0, total_interest_paid = 0.0, last_interest_date = ?, updated_at = ?
                        WHERE id = ?
                        """
                    ),
                    (amt, amt, amt, today, now, aid),
                )
                cur.execute(
                    self._fmt_sql(
                        """
                        INSERT INTO paper_cash_ledger(account_id, user_id, entry_type, amount, balance_after, ref_order_id, note, created_at)
                        VALUES(?, ?, 'reset', ?, ?, NULL, ?, ?)
                        """
                    ),
                    (aid, uid, amt, amt, note or f"重置模拟盘资金至 {csym}{amt:,.2f}", now),
                )
                snap = {
                    "equity": amt,
                    "cash": amt,
                    "long_mv": 0.0,
                    "short_mv": 0.0,
                    "initial_margin_req": 0.0,
                    "maintenance_margin_req": 0.0,
                    "unrealized_pnl": 0.0,
                    "realized_pnl": 0.0,
                    "total_fees_paid": 0.0,
                }
                self._upsert_snapshot_cur(cur, is_pg, aid, uid, today, snap, now)
            elif act == "deposit":
                new_cash = round(float(acct["cash"]) + amt, 2)
                new_dep = round(float(acct["net_deposits"]) + amt, 2)
                cur.execute(
                    self._fmt_sql("UPDATE paper_accounts SET cash = ?, net_deposits = ?, updated_at = ? WHERE id = ?"),
                    (new_cash, new_dep, now, aid),
                )
                cur.execute(
                    self._fmt_sql(
                        """
                        INSERT INTO paper_cash_ledger(account_id, user_id, entry_type, amount, balance_after, ref_order_id, note, created_at)
                        VALUES(?, ?, 'deposit', ?, ?, NULL, ?, ?)
                        """
                    ),
                    (aid, uid, amt, new_cash, note or "追加模拟盘资金", now),
                )
            elif act == "withdraw":
                new_cash = round(float(acct["cash"]) - amt, 2)
                new_dep = round(float(acct["net_deposits"]) - amt, 2)
                cur.execute(
                    self._fmt_sql("UPDATE paper_accounts SET cash = ?, net_deposits = ?, updated_at = ? WHERE id = ?"),
                    (new_cash, new_dep, now, aid),
                )
                cur.execute(
                    self._fmt_sql(
                        """
                        INSERT INTO paper_cash_ledger(account_id, user_id, entry_type, amount, balance_after, ref_order_id, note, created_at)
                        VALUES(?, ?, 'withdraw', ?, ?, NULL, ?, ?)
                        """
                    ),
                    (aid, uid, -amt, new_cash, note or "提取模拟盘资金", now),
                )
            else:
                raise ValueError(f"Unsupported cash action: {act}")

            cur.execute(self._fmt_sql("SELECT * FROM paper_accounts WHERE id = ?"), (aid,))
            updated = dict(cur.fetchone())
            if summary_after_fn is not None and act != "reset":
                snap = summary_after_fn(self._decode_paper_account(updated))
                self._upsert_snapshot_cur(cur, is_pg, aid, uid, today, snap, now)
            return updated

        return self._decode_paper_account(self._run_tx(_tx))

    def get_paper_positions(self, account_id: int, include_zero: bool = False) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM paper_positions WHERE account_id = ?"
        if not include_zero:
            sql += " AND ABS(qty) > 1e-9"
        sql += " ORDER BY symbol ASC"
        return [self._decode_paper_position(r) for r in self._fetchall(sql, (int(account_id),))]

    def find_paper_order_by_client_id(self, user_id: int, client_order_id: str) -> Optional[Dict[str, Any]]:
        cid = str(client_order_id or "").strip()
        if not cid:
            return None
        return self._fetchone(
            "SELECT * FROM paper_orders WHERE user_id = ? AND client_order_id = ?",
            (int(user_id), cid),
        )

    def get_paper_order(self, user_id: int, order_id: int) -> Optional[Dict[str, Any]]:
        return self._fetchone(
            "SELECT * FROM paper_orders WHERE id = ? AND user_id = ?",
            (int(order_id), int(user_id)),
        )

    def get_paper_fills_for_order(self, user_id: int, order_id: int) -> List[Dict[str, Any]]:
        return self._fetchall(
            "SELECT * FROM paper_fills WHERE order_id = ? AND user_id = ? ORDER BY id ASC",
            (int(order_id), int(user_id)),
        )

    def count_recent_day_trades(self, account_id: int, since_date: str) -> int:
        row = self._fetchone(
            """
            SELECT COUNT(*) AS cnt FROM paper_fills
            WHERE account_id = ? AND is_day_trade = 1 AND SUBSTR(filled_at, 1, 10) >= ?
            """,
            (int(account_id), str(since_date)[:10]),
        )
        return int((row or {}).get("cnt") or 0)

    def _commit_one_leg_cur(
        self,
        cur,
        is_pg: bool,
        aid: int,
        uid: int,
        order_data: Dict[str, Any],
        fill_data: Optional[Dict[str, Any]],
        new_pos_data: Optional[Dict[str, Any]],
        cash_delta_notional: float,
        fee_amount: float,
        realized_pnl_net: float,
        now: str,
    ) -> Dict[str, Any]:
        ac = str(order_data.get("asset_class") or "equity")
        mult = float(order_data.get("multiplier") or (100.0 if ac == "option" else 1.0))
        act = str(order_data.get("action") or "")
        combo_id = str(order_data.get("combo_id") or "")
        opt_json = json.dumps(order_data.get("option_meta") or {}, ensure_ascii=False)

        order_row = self._exec_returning_cur(
            cur,
            is_pg,
            """
            INSERT INTO paper_orders(
                account_id, user_id, client_order_id, symbol, side, order_type, qty, limit_price,
                filled_qty, avg_fill_price, status, reject_reason, strategy_id, note,
                asset_class, multiplier, action, combo_id, option_meta_json, created_at, updated_at
            )
            VALUES(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            """
            INSERT INTO paper_orders(
                account_id, user_id, client_order_id, symbol, side, order_type, qty, limit_price,
                filled_qty, avg_fill_price, status, reject_reason, strategy_id, note,
                asset_class, multiplier, action, combo_id, option_meta_json, created_at, updated_at
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                aid, uid, order_data.get("client_order_id"), str(order_data["symbol"]),
                str(order_data["side"]), str(order_data["order_type"]), float(order_data["qty"]),
                float(order_data["limit_price"]) if order_data.get("limit_price") is not None else None,
                float(order_data.get("filled_qty", 0.0)),
                float(order_data["avg_fill_price"]) if order_data.get("avg_fill_price") is not None else None,
                str(order_data["status"]), str(order_data.get("reject_reason") or ""),
                str(order_data.get("strategy_id") or ""), str(order_data.get("note") or ""),
                ac, mult, act, combo_id, opt_json, now, now,
            ),
            "SELECT * FROM paper_orders WHERE id = ?",
        )
        oid = int(order_row["id"])
        fill_row = None

        if fill_data is not None:
            fill_row = self._exec_returning_cur(
                cur,
                is_pg,
                """
                INSERT INTO paper_fills(
                    order_id, account_id, user_id, symbol, side, qty, mark_price, exec_price,
                    notional, commission, sec_fee, finra_taf, slippage_cost, total_fee,
                    realized_pnl_gross, realized_pnl_net, is_day_trade, strategy_id,
                    asset_class, multiplier, action, combo_id, filled_at
                )
                VALUES(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                """
                INSERT INTO paper_fills(
                    order_id, account_id, user_id, symbol, side, qty, mark_price, exec_price,
                    notional, commission, sec_fee, finra_taf, slippage_cost, total_fee,
                    realized_pnl_gross, realized_pnl_net, is_day_trade, strategy_id,
                    asset_class, multiplier, action, combo_id, filled_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    oid, aid, uid, str(fill_data["symbol"]), str(fill_data["side"]), float(fill_data["qty"]),
                    float(fill_data["mark_price"]), float(fill_data["exec_price"]), float(fill_data["notional"]),
                    float(fill_data["commission"]), float(fill_data["sec_fee"]), float(fill_data["finra_taf"]),
                    float(fill_data["slippage_cost"]), float(fill_data["total_fee"]),
                    float(fill_data.get("realized_pnl_gross", 0.0)), float(fill_data.get("realized_pnl_net", 0.0)),
                    1 if fill_data.get("is_day_trade") else 0, str(fill_data.get("strategy_id") or ""),
                    str(fill_data.get("asset_class") or ac), float(fill_data.get("multiplier") or mult),
                    str(fill_data.get("action") or act), str(fill_data.get("combo_id") or combo_id),
                    str(fill_data.get("filled_at") or now),
                ),
                "SELECT * FROM paper_fills WHERE id = ?",
            )
            if new_pos_data is not None:
                sym = str(new_pos_data["symbol"])
                new_qty = float(new_pos_data["qty"])
                if abs(new_qty) <= 1e-9:
                    cur.execute(self._fmt_sql("DELETE FROM paper_positions WHERE account_id = ? AND symbol = ?"), (aid, sym))
                else:
                    cur.execute(
                        self._fmt_sql(
                            """
                            INSERT INTO paper_positions(
                                account_id, user_id, symbol, qty, avg_cost, realized_pnl,
                                lots_json, asset_class, multiplier, option_meta_json, updated_at
                            )
                            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(account_id, symbol) DO UPDATE SET
                                qty = excluded.qty,
                                avg_cost = excluded.avg_cost,
                                realized_pnl = excluded.realized_pnl,
                                lots_json = excluded.lots_json,
                                asset_class = excluded.asset_class,
                                multiplier = excluded.multiplier,
                                option_meta_json = excluded.option_meta_json,
                                updated_at = excluded.updated_at
                            """
                        ),
                        (
                            aid, uid, sym, new_qty, float(new_pos_data["avg_cost"]),
                            float(new_pos_data["cumulative_realized_pnl"]),
                            json.dumps(new_pos_data["lots"], ensure_ascii=False),
                            str(new_pos_data.get("asset_class") or ac),
                            float(new_pos_data.get("multiplier") or mult),
                            json.dumps(new_pos_data.get("option_meta") or {}, ensure_ascii=False),
                            now,
                        ),
                    )
            cur.execute(self._fmt_sql("SELECT cash, realized_pnl, total_fees_paid FROM paper_accounts WHERE id = ?"), (aid,))
            acct_now = dict(cur.fetchone())
            bal_after_trade = round(float(acct_now["cash"]) + float(cash_delta_notional), 4)
            bal_after_fee = round(bal_after_trade - float(fee_amount), 4)
            new_realized = round(float(acct_now["realized_pnl"]) + float(realized_pnl_net), 4)
            new_fees = round(float(acct_now["total_fees_paid"]) + float(fee_amount), 4)
            cur.execute(
                self._fmt_sql("UPDATE paper_accounts SET cash = ?, realized_pnl = ?, total_fees_paid = ?, updated_at = ? WHERE id = ?"),
                (bal_after_fee, new_realized, new_fees, now, aid),
            )
            entry_type = "trade_buy" if fill_data["side"] == "buy" else "trade_sell"
            unit_lbl = "ct" if ac == "option" else "sh"
            act_lbl = act or fill_data["side"].upper()
            cur.execute(
                self._fmt_sql(
                    """
                    INSERT INTO paper_cash_ledger(account_id, user_id, entry_type, amount, balance_after, ref_order_id, note, created_at)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                    """
                ),
                (
                    aid, uid, entry_type, round(float(cash_delta_notional), 4), bal_after_trade, oid,
                    f"{act_lbl} {fill_data['qty']:g}{unit_lbl} {fill_data['symbol']} @ {fill_data['exec_price']:.4f}",
                    now,
                ),
            )
            if float(fee_amount) > 0:
                cur.execute(
                    self._fmt_sql(
                        """
                        INSERT INTO paper_cash_ledger(account_id, user_id, entry_type, amount, balance_after, ref_order_id, note, created_at)
                        VALUES(?, ?, 'fee', ?, ?, ?, ?, ?)
                        """
                    ),
                    (
                        aid, uid, -round(float(fee_amount), 4), bal_after_fee, oid,
                        f"费用 (Comm {fill_data['commission']:.2f}, Reg/Stamp {fill_data['sec_fee']:.4f}, TAF/Transfer {fill_data['finra_taf']:.4f})",
                        now,
                    ),
                )
        return {"order": order_row, "fill": fill_row}

    def commit_paper_order_tx(
        self,
        account_id: int,
        user_id: int,
        order_data: Dict[str, Any],
        fill_data: Optional[Dict[str, Any]] = None,
        new_pos_data: Optional[Dict[str, Any]] = None,
        cash_delta_notional: float = 0.0,
        fee_amount: float = 0.0,
        realized_pnl_net: float = 0.0,
        summary_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        aid = int(account_id)
        uid = int(user_id)
        now = str(order_data.get("created_at") or _utc_now())
        today = now[:10]

        def _tx(cur, is_pg: bool) -> Dict[str, Any]:
            res = self._commit_one_leg_cur(
                cur, is_pg, aid, uid, order_data, fill_data, new_pos_data,
                cash_delta_notional, fee_amount, realized_pnl_net, now,
            )
            if fill_data is not None and summary_snapshot is not None:
                self._upsert_snapshot_cur(cur, is_pg, aid, uid, today, summary_snapshot, now)
            return res

        return self._run_tx(_tx)

    def commit_paper_combo_tx(
        self,
        account_id: int,
        user_id: int,
        legs_payload: List[Dict[str, Any]],
        summary_snapshot: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        aid = int(account_id)
        uid = int(user_id)
        now = _utc_now()
        today = now[:10]

        def _tx(cur, is_pg: bool) -> List[Dict[str, Any]]:
            results = []
            for leg in legs_payload:
                results.append(
                    self._commit_one_leg_cur(
                        cur, is_pg, aid, uid,
                        leg["order_data"], leg["fill_data"], leg["new_pos_data"],
                        leg["cash_delta_notional"], leg["fee_amount"], leg["realized_pnl_net"],
                        now,
                    )
                )
            if summary_snapshot is not None:
                self._upsert_snapshot_cur(cur, is_pg, aid, uid, today, summary_snapshot, now)
            return results

        return self._run_tx(_tx)

    def fill_open_limit_order_tx(
        self,
        order_id: int,
        account_id: int,
        user_id: int,
        fill_data: Dict[str, Any],
        new_pos_data: Dict[str, Any],
        cash_delta_notional: float,
        fee_amount: float,
        realized_pnl_net: float,
        summary_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        oid = int(order_id)
        aid = int(account_id)
        uid = int(user_id)
        now = str(fill_data.get("filled_at") or _utc_now())
        today = now[:10]

        def _tx(cur, is_pg: bool) -> Dict[str, Any]:
            cur.execute(
                self._fmt_sql(
                    """
                    UPDATE paper_orders
                    SET status = 'filled', filled_qty = ?, avg_fill_price = ?, updated_at = ?
                    WHERE id = ? AND user_id = ? AND status = 'open'
                    """
                ),
                (float(fill_data["qty"]), float(fill_data["exec_price"]), now, oid, uid),
            )
            if int(cur.rowcount or 0) == 0:
                return {"filled": False}
            ac = str(fill_data.get("asset_class") or "equity")
            mult = float(fill_data.get("multiplier") or (100.0 if ac == "option" else 1.0))
            act = str(fill_data.get("action") or "")
            combo_id = str(fill_data.get("combo_id") or "")
            opt_meta_json = json.dumps(new_pos_data.get("option_meta") or {}, ensure_ascii=False)
            fill_row = self._exec_returning_cur(
                cur,
                is_pg,
                """
                INSERT INTO paper_fills(
                    order_id, account_id, user_id, symbol, side, qty, mark_price, exec_price,
                    notional, commission, sec_fee, finra_taf, slippage_cost, total_fee,
                    realized_pnl_gross, realized_pnl_net, is_day_trade, strategy_id,
                    asset_class, multiplier, action, combo_id, filled_at
                )
                VALUES(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                """
                INSERT INTO paper_fills(
                    order_id, account_id, user_id, symbol, side, qty, mark_price, exec_price,
                    notional, commission, sec_fee, finra_taf, slippage_cost, total_fee,
                    realized_pnl_gross, realized_pnl_net, is_day_trade, strategy_id,
                    asset_class, multiplier, action, combo_id, filled_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    oid,
                    aid,
                    uid,
                    str(fill_data["symbol"]),
                    str(fill_data["side"]),
                    float(fill_data["qty"]),
                    float(fill_data["mark_price"]),
                    float(fill_data["exec_price"]),
                    float(fill_data["notional"]),
                    float(fill_data["commission"]),
                    float(fill_data["sec_fee"]),
                    float(fill_data["finra_taf"]),
                    float(fill_data["slippage_cost"]),
                    float(fill_data["total_fee"]),
                    float(fill_data.get("realized_pnl_gross", 0.0)),
                    float(fill_data.get("realized_pnl_net", 0.0)),
                    1 if fill_data.get("is_day_trade") else 0,
                    str(fill_data.get("strategy_id") or ""),
                    ac,
                    mult,
                    act,
                    combo_id,
                    now,
                ),
                "SELECT * FROM paper_fills WHERE id = ?",
            )
            sym = str(new_pos_data["symbol"])
            new_qty = float(new_pos_data["qty"])
            if abs(new_qty) <= 1e-9:
                cur.execute(self._fmt_sql("DELETE FROM paper_positions WHERE account_id = ? AND symbol = ?"), (aid, sym))
            else:
                cur.execute(
                    self._fmt_sql(
                        """
                        INSERT INTO paper_positions(
                            account_id, user_id, symbol, qty, avg_cost, realized_pnl,
                            lots_json, asset_class, multiplier, option_meta_json, updated_at
                        )
                        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(account_id, symbol) DO UPDATE SET
                            qty = excluded.qty,
                            avg_cost = excluded.avg_cost,
                            realized_pnl = excluded.realized_pnl,
                            lots_json = excluded.lots_json,
                            asset_class = excluded.asset_class,
                            multiplier = excluded.multiplier,
                            option_meta_json = excluded.option_meta_json,
                            updated_at = excluded.updated_at
                        """
                    ),
                    (
                        aid,
                        uid,
                        sym,
                        new_qty,
                        float(new_pos_data["avg_cost"]),
                        float(new_pos_data["cumulative_realized_pnl"]),
                        json.dumps(new_pos_data["lots"], ensure_ascii=False),
                        str(new_pos_data.get("asset_class") or ac),
                        float(new_pos_data.get("multiplier") or mult),
                        opt_meta_json,
                        now,
                    ),
                )
            cur.execute(self._fmt_sql("SELECT cash, realized_pnl, total_fees_paid FROM paper_accounts WHERE id = ?"), (aid,))
            acct_now = dict(cur.fetchone())
            bal_after_trade = round(float(acct_now["cash"]) + float(cash_delta_notional), 4)
            bal_after_fee = round(bal_after_trade - float(fee_amount), 4)
            cur.execute(
                self._fmt_sql(
                    "UPDATE paper_accounts SET cash = ?, realized_pnl = ?, total_fees_paid = ?, updated_at = ? WHERE id = ?"
                ),
                (
                    bal_after_fee,
                    round(float(acct_now["realized_pnl"]) + float(realized_pnl_net), 4),
                    round(float(acct_now["total_fees_paid"]) + float(fee_amount), 4),
                    now,
                    aid,
                ),
            )
            entry_type = "trade_buy" if fill_data["side"] == "buy" else "trade_sell"
            cur.execute(
                self._fmt_sql(
                    """
                    INSERT INTO paper_cash_ledger(account_id, user_id, entry_type, amount, balance_after, ref_order_id, note, created_at)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                    """
                ),
                (
                    aid,
                    uid,
                    entry_type,
                    round(float(cash_delta_notional), 4),
                    bal_after_trade,
                    oid,
                    f"LIMIT FILL {fill_data['side'].upper()} {fill_data['qty']:g} {fill_data['symbol']} @ ${fill_data['exec_price']:.4f}",
                    now,
                ),
            )
            if float(fee_amount) > 0:
                cur.execute(
                    self._fmt_sql(
                        """
                        INSERT INTO paper_cash_ledger(account_id, user_id, entry_type, amount, balance_after, ref_order_id, note, created_at)
                        VALUES(?, ?, 'fee', ?, ?, ?, ?, ?)
                        """
                    ),
                    (aid, uid, -round(float(fee_amount), 4), bal_after_fee, oid, "限价单成交佣金/监管费", now),
                )
            if summary_snapshot is not None:
                self._upsert_snapshot_cur(cur, is_pg, aid, uid, today, summary_snapshot, now)
            return {"filled": True, "fill": fill_row}

        return self._run_tx(_tx)

    def cancel_paper_order(self, user_id: int, order_id: int) -> Optional[Dict[str, Any]]:
        now = _utc_now()
        rc = self._execute(
            "UPDATE paper_orders SET status = 'cancelled', updated_at = ? WHERE id = ? AND user_id = ? AND status = 'open'",
            (now, int(order_id), int(user_id)),
        )
        if rc == 0:
            return None
        return self.get_paper_order(user_id, order_id)

    def accrue_paper_interest_tx(
        self, account_id: int, user_id: int, margin_interest: float, short_fee: float, snap_date: str
    ) -> float:
        total = round(float(margin_interest) + float(short_fee), 4)
        aid = int(account_id)
        uid = int(user_id)
        now = _utc_now()
        sd = str(snap_date)[:10]

        def _tx(cur, _is_pg: bool) -> float:
            cur.execute(self._fmt_sql("SELECT cash, total_interest_paid, last_interest_date FROM paper_accounts WHERE id = ?"), (aid,))
            row = dict(cur.fetchone())
            if str(row.get("last_interest_date") or "") >= sd:
                return 0.0
            new_cash = round(float(row["cash"]) - total, 4)
            new_int = round(float(row["total_interest_paid"]) + total, 4)
            cur.execute(
                self._fmt_sql(
                    "UPDATE paper_accounts SET cash = ?, total_interest_paid = ?, last_interest_date = ?, updated_at = ? WHERE id = ?"
                ),
                (new_cash, new_int, sd, now, aid),
            )
            if total > 0:
                cur.execute(
                    self._fmt_sql(
                        """
                        INSERT INTO paper_cash_ledger(account_id, user_id, entry_type, amount, balance_after, ref_order_id, note, created_at)
                        VALUES(?, ?, 'interest', ?, ?, NULL, ?, ?)
                        """
                    ),
                    (aid, uid, -total, new_cash, f"融资利息 ${margin_interest:.2f} / 融券费 ${short_fee:.2f} ({sd})", now),
                )
            return total

        return float(self._run_tx(_tx))

    def upsert_paper_equity_snapshot(self, account_id: int, user_id: int, snap_date: str, summary: Dict[str, Any]) -> None:
        now = _utc_now()
        self._run_tx(lambda cur, is_pg: self._upsert_snapshot_cur(cur, is_pg, account_id, user_id, snap_date, summary, now))

    def list_paper_orders(
        self,
        user_id: int,
        status: Optional[str] = None,
        symbol: Optional[str] = None,
        strategy_id: Optional[str] = None,
        limit: int = 100,
        account_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        clauses = ["user_id = ?"]
        args: List[Any] = [int(user_id)]
        if account_id is not None:
            clauses.append("account_id = ?")
            args.append(int(account_id))
        if status:
            clauses.append("status = ?")
            args.append(str(status).strip().lower())
        if symbol:
            clauses.append("UPPER(symbol) = ?")
            args.append(str(symbol).strip().upper())
        if strategy_id:
            clauses.append("strategy_id = ?")
            args.append(str(strategy_id).strip())
        args.append(max(1, min(500, int(limit))))
        return self._fetchall(
            f"SELECT * FROM paper_orders WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
            tuple(args),
        )

    def list_paper_fills(
        self,
        user_id: int,
        symbol: Optional[str] = None,
        strategy_id: Optional[str] = None,
        limit: int = 100,
        account_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        clauses = ["user_id = ?"]
        args: List[Any] = [int(user_id)]
        if account_id is not None:
            clauses.append("account_id = ?")
            args.append(int(account_id))
        if symbol:
            clauses.append("UPPER(symbol) = ?")
            args.append(str(symbol).strip().upper())
        if strategy_id:
            clauses.append("strategy_id = ?")
            args.append(str(strategy_id).strip())
        args.append(max(1, min(500, int(limit))))
        return self._fetchall(
            f"SELECT * FROM paper_fills WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
            tuple(args),
        )

    def list_paper_ledger(self, user_id: int, limit: int = 100, account_id: Optional[int] = None) -> List[Dict[str, Any]]:
        if account_id is not None:
            return self._fetchall(
                "SELECT * FROM paper_cash_ledger WHERE user_id = ? AND account_id = ? ORDER BY id DESC LIMIT ?",
                (int(user_id), int(account_id), max(1, min(500, int(limit)))),
            )
        return self._fetchall(
            "SELECT * FROM paper_cash_ledger WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (int(user_id), max(1, min(500, int(limit)))),
        )

    def list_paper_equity_snapshots(self, user_id: int, limit: int = 365, account_id: Optional[int] = None) -> List[Dict[str, Any]]:
        if account_id is not None:
            return self._fetchall(
                "SELECT * FROM paper_equity_snapshots WHERE user_id = ? AND account_id = ? ORDER BY snap_date ASC LIMIT ?",
                (int(user_id), int(account_id), max(1, min(1000, int(limit)))),
            )
        return self._fetchall(
            "SELECT * FROM paper_equity_snapshots WHERE user_id = ? ORDER BY snap_date ASC LIMIT ?",
            (int(user_id), max(1, min(1000, int(limit)))),
        )

    # ── Phase 3: Versioned User Python Strategies & Reviews ──
    @staticmethod
    def _decode_user_strategy(row: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(row)
        out["id"] = int(out["id"])
        out["user_id"] = int(out["user_id"])
        out["version"] = int(out["version"])
        out["last_smoke_ms"] = float(out.get("last_smoke_ms") or 0.0)
        out["params"] = json.loads(out.pop("params_json") or "{}")
        out["last_signal_summary"] = json.loads(out.pop("last_signal_summary_json") or "{}")
        return out

    @staticmethod
    def _decode_strategy_review(row: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(row)
        out["id"] = int(out["id"])
        out["user_id"] = int(out["user_id"])
        out["metrics"] = json.loads(out.pop("metrics_json") or "{}")
        out["regime"] = json.loads(out.pop("regime_json") or "{}")
        out["findings"] = json.loads(out.pop("findings_json") or "[]")
        return out

    def list_all_active_user_ids(self) -> List[int]:
        rows = self._fetchall("SELECT id FROM users WHERE is_active = 1 ORDER BY id ASC")
        return [int(r["id"]) for r in rows]

    def list_user_strategies(self, user_id: int) -> List[Dict[str, Any]]:
        rows = self._fetchall(
            "SELECT * FROM user_strategies WHERE user_id = ? ORDER BY updated_at DESC, id DESC",
            (int(user_id),),
        )
        return [self._decode_user_strategy(r) for r in rows]

    def get_user_strategy(self, user_id: int, strat_id: int, include_versions: bool = True) -> Optional[Dict[str, Any]]:
        row = self._fetchone(
            "SELECT * FROM user_strategies WHERE id = ? AND user_id = ?",
            (int(strat_id), int(user_id)),
        )
        if not row:
            return None
        strat = self._decode_user_strategy(row)
        if include_versions:
            vers = self._fetchall(
                """
                SELECT id, strategy_id, version, code, params_json, ast_hash, commit_note, created_at
                FROM user_strategy_versions
                WHERE strategy_id = ? AND user_id = ?
                ORDER BY version DESC
                """,
                (int(strat_id), int(user_id)),
            )
            strat["versions"] = [
                {
                    **dict(v),
                    "id": int(v["id"]),
                    "strategy_id": int(v["strategy_id"]),
                    "version": int(v["version"]),
                    "params": json.loads(v.get("params_json") or "{}"),
                }
                for v in vers
            ]
            for v in strat["versions"]:
                v.pop("params_json", None)
        return strat

    def create_user_strategy_tx(
        self,
        user_id: int,
        slug: str,
        name: str,
        description: str,
        code: str,
        params: Dict[str, Any],
        validation_res: Dict[str, Any],
        commit_note: str = "Initial version",
    ) -> Dict[str, Any]:
        uid = int(user_id)
        now = _utc_now()
        params_json = json.dumps(params or {}, ensure_ascii=False)
        sig_sum_json = json.dumps(validation_res.get("signal_counts") or {}, ensure_ascii=False)
        ast_hash = str(validation_res.get("ast_hash") or "")
        entry = str(validation_res.get("entrypoint") or "generate_signals")
        smoke_ms = float(validation_res.get("runtime_ms") or 0.0)

        def _tx(cur, is_pg: bool) -> Dict[str, Any]:
            srow = self._exec_returning_cur(
                cur,
                is_pg,
                """
                INSERT INTO user_strategies(
                    user_id, slug, name, description, code, params_json, entrypoint,
                    ast_hash, version, compile_status, last_smoke_ms, last_signal_summary_json,
                    created_at, updated_at
                )
                VALUES(%s, %s, %s, %s, %s, %s, %s, %s, 1, 'passed', %s, %s, %s, %s)
                RETURNING *
                """,
                """
                INSERT INTO user_strategies(
                    user_id, slug, name, description, code, params_json, entrypoint,
                    ast_hash, version, compile_status, last_smoke_ms, last_signal_summary_json,
                    created_at, updated_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, 1, 'passed', ?, ?, ?, ?)
                """,
                (
                    uid,
                    str(slug).strip(),
                    str(name).strip(),
                    str(description or "").strip(),
                    str(code),
                    params_json,
                    entry,
                    ast_hash,
                    smoke_ms,
                    sig_sum_json,
                    now,
                    now,
                ),
                "SELECT * FROM user_strategies WHERE id = ?",
            )
            sid = int(srow["id"])
            cur.execute(
                self._fmt_sql(
                    """
                    INSERT INTO user_strategy_versions(strategy_id, user_id, version, code, params_json, ast_hash, commit_note, created_at)
                    VALUES(?, ?, 1, ?, ?, ?, ?, ?)
                    """
                ),
                (sid, uid, str(code), params_json, ast_hash, str(commit_note or "Initial version")[:160], now),
            )
            return srow

        created = self._decode_user_strategy(self._run_tx(_tx))
        return self.get_user_strategy(uid, created["id"], include_versions=True) or created

    def update_user_strategy_tx(
        self,
        user_id: int,
        strat_id: int,
        name: Optional[str],
        description: Optional[str],
        code: str,
        params: Dict[str, Any],
        validation_res: Dict[str, Any],
        commit_note: str = "",
    ) -> Optional[Dict[str, Any]]:
        uid = int(user_id)
        sid = int(strat_id)
        now = _utc_now()
        params_json = json.dumps(params or {}, ensure_ascii=False)
        sig_sum_json = json.dumps(validation_res.get("signal_counts") or {}, ensure_ascii=False)
        ast_hash = str(validation_res.get("ast_hash") or "")
        entry = str(validation_res.get("entrypoint") or "generate_signals")
        smoke_ms = float(validation_res.get("runtime_ms") or 0.0)

        def _tx(cur, _is_pg: bool) -> Optional[Dict[str, Any]]:
            cur.execute(self._fmt_sql("SELECT * FROM user_strategies WHERE id = ? AND user_id = ?"), (sid, uid))
            row = cur.fetchone()
            if not row:
                return None
            existing = dict(row)
            new_ver = int(existing["version"]) + 1
            new_name = str(name).strip() if name is not None and str(name).strip() else str(existing["name"])
            new_desc = str(description).strip() if description is not None else str(existing.get("description") or "")
            cur.execute(
                self._fmt_sql(
                    """
                    UPDATE user_strategies
                    SET name = ?, description = ?, code = ?, params_json = ?, entrypoint = ?,
                        ast_hash = ?, version = ?, compile_status = 'passed', last_smoke_ms = ?,
                        last_signal_summary_json = ?, updated_at = ?
                    WHERE id = ? AND user_id = ?
                    """
                ),
                (new_name, new_desc, str(code), params_json, entry, ast_hash, new_ver, smoke_ms, sig_sum_json, now, sid, uid),
            )
            cur.execute(
                self._fmt_sql(
                    """
                    INSERT INTO user_strategy_versions(strategy_id, user_id, version, code, params_json, ast_hash, commit_note, created_at)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                    """
                ),
                (sid, uid, new_ver, str(code), params_json, ast_hash, str(commit_note or f"v{new_ver}")[:160], now),
            )
            cur.execute(self._fmt_sql("SELECT * FROM user_strategies WHERE id = ?"), (sid,))
            return dict(cur.fetchone())

        updated = self._run_tx(_tx)
        if not updated:
            return None
        return self.get_user_strategy(uid, sid, include_versions=True)

    def delete_user_strategy(self, user_id: int, strat_id: int) -> bool:
        return self._execute(
            "DELETE FROM user_strategies WHERE id = ? AND user_id = ?",
            (int(strat_id), int(user_id)),
        ) > 0

    def create_strategy_review(
        self,
        user_id: int,
        strategy_id: str,
        period_type: str,
        start_date: str,
        end_date: str,
        metrics: Dict[str, Any],
        regime: Dict[str, Any],
        findings: List[Dict[str, str]],
        user_notes: str = "",
    ) -> Dict[str, Any]:
        now = _utc_now()
        row = self._insert_returning(
            """
            INSERT INTO strategy_reviews(
                user_id, strategy_id, period_type, start_date, end_date,
                metrics_json, regime_json, findings_json, user_notes, created_at, updated_at
            )
            VALUES(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            """
            INSERT INTO strategy_reviews(
                user_id, strategy_id, period_type, start_date, end_date,
                metrics_json, regime_json, findings_json, user_notes, created_at, updated_at
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(user_id),
                str(strategy_id),
                str(period_type),
                str(start_date)[:10],
                str(end_date)[:10],
                json.dumps(metrics or {}, ensure_ascii=False),
                json.dumps(regime or {}, ensure_ascii=False),
                json.dumps(findings or [], ensure_ascii=False),
                str(user_notes or ""),
                now,
                now,
            ),
            "SELECT * FROM strategy_reviews WHERE id = ?",
        )
        return self._decode_strategy_review(row)

    def list_strategy_reviews(
        self,
        user_id: int,
        strategy_id: Optional[str] = None,
        period_type: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        clauses = ["user_id = ?"]
        args: List[Any] = [int(user_id)]
        if strategy_id:
            clauses.append("strategy_id = ?")
            args.append(str(strategy_id).strip())
        if period_type:
            clauses.append("period_type = ?")
            args.append(str(period_type).strip())
        args.append(max(1, min(200, int(limit))))
        rows = self._fetchall(
            f"SELECT * FROM strategy_reviews WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
            tuple(args),
        )
        return [self._decode_strategy_review(r) for r in rows]

    def update_strategy_review_notes(self, user_id: int, review_id: int, user_notes: str) -> Optional[Dict[str, Any]]:
        now = _utc_now()
        rc = self._execute(
            "UPDATE strategy_reviews SET user_notes = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (str(user_notes or "")[:4000], now, int(review_id), int(user_id)),
        )
        if rc == 0:
            return None
        row = self._fetchone(
            "SELECT * FROM strategy_reviews WHERE id = ? AND user_id = ?",
            (int(review_id), int(user_id)),
        )
        return self._decode_strategy_review(row) if row else None

    def delete_strategy_review(self, user_id: int, review_id: int) -> bool:
        return self._execute(
            "DELETE FROM strategy_reviews WHERE id = ? AND user_id = ?",
            (int(review_id), int(user_id)),
        ) > 0

    # ── Wave A: Cross-Market Favorites & Email OTP ───────────
    def list_favorites(self, user_id: int) -> List[Dict[str, Any]]:
        rows = self._fetchall(
            "SELECT user_id, symbol, market, display_name, created_at FROM user_favorites WHERE user_id = ? ORDER BY created_at DESC, symbol ASC",
            (int(user_id),),
        )
        return [dict(r) for r in rows]

    def upsert_favorite(self, user_id: int, symbol: str, market: str = "us_stock", display_name: str = "") -> Dict[str, Any]:
        uid = int(user_id)
        sym = str(symbol).strip().upper()
        mkt = str(market or "us_stock").strip().lower()
        name = str(display_name or sym).strip()[:80]
        now = _utc_now()
        self._execute(
            """
            INSERT INTO user_favorites(user_id, symbol, market, display_name, created_at)
            VALUES(?, ?, ?, ?, ?)
            ON CONFLICT(user_id, symbol) DO UPDATE SET
                market = excluded.market,
                display_name = excluded.display_name
            """,
            (uid, sym, mkt, name, now),
        )
        return {"user_id": uid, "symbol": sym, "market": mkt, "display_name": name, "created_at": now}

    def delete_favorite(self, user_id: int, symbol: str) -> bool:
        sym = str(symbol).strip().upper()
        return self._execute(
            "DELETE FROM user_favorites WHERE user_id = ? AND symbol = ?",
            (int(user_id), sym),
        ) > 0

    def update_user_password_by_email(self, email: str, password_hash: str) -> Optional[Dict[str, Any]]:
        em = str(email).strip().lower()
        now = _utc_now()
        rc = self._execute(
            "UPDATE users SET password_hash = ?, updated_at = ? WHERE email = ?",
            (password_hash, now, em),
        )
        if rc == 0:
            return None
        return self.get_user_by_email(em)

    def latest_otp_created_at(self, email: str, purpose: str) -> Optional[str]:
        row = self._fetchone(
            "SELECT created_at FROM email_otp_codes WHERE email = ? AND purpose = ? ORDER BY id DESC LIMIT 1",
            (str(email).strip().lower(), str(purpose).strip().lower()),
        )
        return str(row["created_at"]) if row and row.get("created_at") else None

    def create_email_otp(self, email: str, purpose: str, code_hash: str, expires_at: str, max_attempts: int = 5) -> int:
        now = _utc_now()
        row = self._insert_returning(
            """
            INSERT INTO email_otp_codes(email, purpose, code_hash, expires_at, attempts, max_attempts, created_at)
            VALUES(%s, %s, %s, %s, 0, %s, %s)
            RETURNING id
            """,
            """
            INSERT INTO email_otp_codes(email, purpose, code_hash, expires_at, attempts, max_attempts, created_at)
            VALUES(?, ?, ?, ?, 0, ?, ?)
            """,
            (str(email).strip().lower(), str(purpose).strip().lower(), str(code_hash), str(expires_at), int(max_attempts), now),
            "SELECT id FROM email_otp_codes WHERE id = ?",
        )
        return int(row["id"])

    def verify_and_consume_otp(self, email: str, purpose: str, code_hash: str) -> Tuple[bool, str]:
        import hmac as _hmac

        em = str(email).strip().lower()
        purp = str(purpose).strip().lower()
        now = _utc_now()

        def _tx(cur, _is_pg: bool) -> Tuple[bool, str]:
            cur.execute(
                self._fmt_sql(
                    """
                    SELECT * FROM email_otp_codes
                    WHERE email = ? AND purpose = ? AND consumed_at IS NULL
                    ORDER BY id DESC LIMIT 1
                    """
                ),
                (em, purp),
            )
            row = cur.fetchone()
            if not row:
                return False, "请先获取邮箱验证码"
            rec = dict(row)
            if str(rec.get("expires_at") or "") < now:
                return False, "验证码已过期，请重新获取"
            attempts = int(rec.get("attempts") or 0)
            max_att = int(rec.get("max_attempts") or 5)
            if attempts >= max_att:
                return False, "错误次数过多，请重新获取验证码"
            if not _hmac.compare_digest(str(rec.get("code_hash") or ""), str(code_hash)):
                cur.execute(
                    self._fmt_sql("UPDATE email_otp_codes SET attempts = attempts + 1 WHERE id = ?"),
                    (int(rec["id"]),),
                )
                return False, "验证码不正确"
            cur.execute(
                self._fmt_sql("UPDATE email_otp_codes SET consumed_at = ? WHERE id = ?"),
                (now, int(rec["id"])),
            )
            return True, ""

        return self._run_tx(_tx)
