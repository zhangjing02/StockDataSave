#!/usr/bin/env python3
"""Batch generator for weekly user strategy reviews in Neon Postgres.

Safe to run in GitHub Actions cron: exits 0 cleanly if DATABASE_URL is absent.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import r2_storage as r2s
import strategy_review as sr
from workspace_store import WorkspaceStore


def main() -> int:
    r2s.load_dotenv_file(os.path.join(SCRIPT_DIR, ".env"))
    dsn = os.environ.get("DATABASE_URL", "").strip()
    if not dsn:
        print("DATABASE_URL not configured; skipping weekly strategy reviews.")
        return 0

    db_path = os.environ.get("WORKSPACE_DB_PATH", os.path.join(SCRIPT_DIR, "workspace.db"))
    store = WorkspaceStore(db_path, database_url=dsn)
    r2 = r2s.get_r2_client(SCRIPT_DIR)
    macro_doc, _ = r2.get_json("macro/latest_macro.json") if r2.is_configured() else (None, "none")
    fred_rows, _ = r2.get_parquet_rows("macro/fred_daily.parquet") if r2.is_configured() else (None, "none")

    now = datetime.now(timezone.utc)
    end_date = now.strftime("%Y-%m-%d")
    start_date = (now - timedelta(days=7)).strftime("%Y-%m-%d")

    uids = store.list_all_active_user_ids()
    created = 0
    for uid in uids:
        fills = store.list_paper_fills(uid, limit=500)
        recent = [f for f in fills if start_date <= str(f.get("filled_at") or "")[:10] <= end_date]
        if not recent:
            continue
        orders = store.list_paper_orders(uid, limit=500)
        snaps = store.list_paper_equity_snapshots(uid, limit=365)
        strat_ids = sorted({"all"} | {str(f.get("strategy_id") or "manual") for f in recent})
        for sid in strat_ids:
            rep = sr.build_strategy_review(
                strategy_id=sid,
                period_type="weekly",
                start_date=start_date,
                end_date=end_date,
                fills=fills,
                orders=orders,
                snapshots=snaps,
                macro_doc=macro_doc,
                fred_rows=fred_rows,
            )
            store.create_strategy_review(
                user_id=uid,
                strategy_id=rep["strategy_id"],
                period_type=rep["period_type"],
                start_date=rep["start_date"],
                end_date=rep["end_date"],
                metrics=rep["metrics"],
                regime=rep["regime"],
                findings=rep["findings"],
                user_notes="",
            )
            created += 1

    print(f"Weekly review job finished: users={len(uids)}, created={created}, window={start_date}..{end_date}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
