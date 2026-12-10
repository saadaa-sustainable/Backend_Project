"""Fetch each Meta ad account's reach for a calendar month into
``meta_account_reach_monthly``.

Reach counts people, so it cannot be added up from daily or campaign
rows (see fetch_reach_cumulative.py). The Monthly Report needs two
account-level figures that only Meta can de-duplicate:

  frequency          impressions / reach, for the month's own window
  incremental reach  people reached by the end of the month who had not
                     been reached by the end of the month before:
                     reach[epoch .. month end] - reach[epoch .. previous month end]

Three /insights calls per account per month, no ``time_increment``.

Usage:
    .venv/bin/python scripts/fetch_account_reach_monthly.py --month 2026-11
    .venv/bin/python scripts/fetch_account_reach_monthly.py            # last complete month
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.dbq import connect  # noqa: E402
from scripts.fetch_reach_cumulative import DEFAULT_EPOCH  # noqa: E402
from scripts.ingest_last_15_days import (  # noqa: E402
    REQUEST_TIMEOUT_SECONDS, _discover_accounts, _paginate)

DDL = """
CREATE TABLE IF NOT EXISTS public.meta_account_reach_monthly (
    account_id          text        NOT NULL,
    month               date        NOT NULL,   -- first day of the month
    account_name        text,
    reach               bigint,                 -- de-duplicated, the month's own window
    impressions         bigint,
    spend               numeric,
    epoch_date          date        NOT NULL,   -- where the cumulative windows start
    cumulative_reach    bigint,                 -- [epoch .. month end]
    incremental_reach   bigint,                 -- cumulative minus [epoch .. previous month end]
    fetched_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, month)
);
"""


def month_bounds(month: str | None, today: date) -> tuple[date, date]:
    """(first day, last day). Default: the last complete month."""
    first = (date.fromisoformat(month + "-01") if month
             else (today.replace(day=1) - timedelta(days=1)).replace(day=1))
    return first, (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


async def _window(client, base_url, token, account_id, since: date, until: date) -> dict:
    rows = await _paginate(client, f"{base_url}/act_{account_id}/insights", {
        "access_token": token, "level": "account",
        "fields": "reach,impressions,spend",
        "time_range": json.dumps({"since": since.isoformat(), "until": until.isoformat()}),
    })
    return rows[0] if rows else {}


async def fetch(first: date, last: date, epoch: date) -> list[tuple]:
    token = os.environ["META_ACCESS_TOKEN"]
    base_url = os.getenv("META_GRAPH_API_BASE_URL",
                         f"https://graph.facebook.com/{os.getenv('META_API_VERSION', 'v21.0')}")
    out = []
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
        for acct in _discover_accounts().values():
            own = await _window(client, base_url, token, acct.account_id, first, last)
            cum = await _window(client, base_url, token, acct.account_id, epoch, last)
            # Nothing before the epoch to subtract when the month IS the first one.
            prev = (await _window(client, base_url, token, acct.account_id, epoch, first - timedelta(days=1))
                    if first > epoch else {})
            cum_reach = int(cum.get("reach") or 0)
            out.append(("act_" + acct.account_id, first, acct.name, int(own.get("reach") or 0),
                        int(own.get("impressions") or 0), float(own.get("spend") or 0), epoch,
                        cum_reach, max(cum_reach - int(prev.get("reach") or 0), 0)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--month", help="YYYY-MM. Default: the last complete month.")
    ap.add_argument("--dry-run", action="store_true", help="Fetch and print, write nothing.")
    args = ap.parse_args()
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    first, last = month_bounds(args.month, date.today())
    assert month_bounds("2026-11", date(2026, 12, 10)) == (date(2026, 11, 1), date(2026, 11, 30))
    assert month_bounds(None, date(2027, 1, 3)) == (date(2026, 12, 1), date(2026, 12, 31))
    rows = asyncio.run(fetch(first, last, DEFAULT_EPOCH))
    for r in rows:
        freq = r[4] / r[3] if r[3] else 0
        print(f"{r[2] or r[0]:28} {first:%Y-%m}  reach {r[3]:>11,}  impressions {r[4]:>12,}  "
              f"frequency {freq:5.2f}  incremental reach {r[8]:>10,}")
    if args.dry_run or not rows:
        return 0
    with connect() as conn, conn.cursor() as cur:
        cur.execute(DDL)
        cur.executemany(
            "INSERT INTO public.meta_account_reach_monthly (account_id, month, account_name, reach, "
            "impressions, spend, epoch_date, cumulative_reach, incremental_reach) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (account_id, month) DO UPDATE SET "
            "account_name=EXCLUDED.account_name, reach=EXCLUDED.reach, impressions=EXCLUDED.impressions, "
            "spend=EXCLUDED.spend, epoch_date=EXCLUDED.epoch_date, cumulative_reach=EXCLUDED.cumulative_reach, "
            "incremental_reach=EXCLUDED.incremental_reach, fetched_at=now()", rows)
    print(f"[OK] {len(rows)} account-month rows written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
