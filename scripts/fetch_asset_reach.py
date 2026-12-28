"""Fetch each asset's DE-DUPLICATED reach from Meta into ``asset_reach``.

WHY
---
An asset runs as several ads, and the same person sees more than one of
them. Adding the ads' reach together counts that person once per ad, so
the asset's frequency (impressions / reach) read too LOW. Measured
2026-12-28 on one asset: its ads' reach added up gave a frequency of
3.93; Meta's own de-duplicated reach for the same ads gives 5.87.

HOW
---
One /insights call per (asset, ad account): ``level=account`` with a
``filtering`` clause on the asset's ad ids and no ``time_increment``.
Meta then returns ONE row for the whole set, with people counted once.
Reach cannot be de-duplicated across ad accounts, so an asset in two
accounts gets one row per account and the reader adds those.

A group of one ad needs no call: its own lifetime reach is already
de-duplicated. A group whose ads are all inactive, already stored for
the same number of ads, is settled and skipped -- so the nightly only
re-measures assets that are still running.

Usage:
    ./.venv/bin/python scripts/fetch_asset_reach.py          # nightly
    ./.venv/bin/python scripts/fetch_asset_reach.py --all    # re-measure everything
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.dbq import connect  # noqa: E402
from scripts.ingest_last_15_days import REQUEST_TIMEOUT_SECONDS, _paginate  # noqa: E402

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

DDL = """
CREATE TABLE IF NOT EXISTS public.asset_reach (
    asset_id    text        NOT NULL,
    account_id  text        NOT NULL,
    -- How many ads the figure covers. A reader uses the stored reach only
    -- while this still matches the asset's ads, so a newly launched ad
    -- falls back to the summed reach until the next run.
    ads         integer     NOT NULL,
    reach       numeric     NOT NULL,
    fetched_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (asset_id, account_id)
)
"""

#: Only ads that delivered: an ad with no impressions reached nobody.
GROUPS_SQL = """
SELECT m.asset_id, al.account_id,
       array_agg(m.ad_id ORDER BY m.ad_id)                      AS ad_ids,
       bool_or(al.ad_effective_status = 'ACTIVE')               AS active,
       COALESCE(sum(m.reach), 0)                                AS summed_reach,
       ar.ads                                                   AS stored_ads
  FROM public.ad_asset_map m
  JOIN public.ad_lifecycle al ON al.ad_id = m.ad_id
  LEFT JOIN public.asset_reach ar
    ON ar.asset_id = m.asset_id AND ar.account_id = al.account_id
 WHERE m.impressions > 0 AND al.account_id IS NOT NULL
 GROUP BY m.asset_id, al.account_id, ar.ads
"""

UPSERT_SQL = """
INSERT INTO public.asset_reach (asset_id, account_id, ads, reach)
VALUES (%s, %s, %s, %s)
ON CONFLICT (asset_id, account_id) DO UPDATE
   SET ads = EXCLUDED.ads, reach = EXCLUDED.reach, fetched_at = now()
"""

CONCURRENCY = 4


def needs_call(ads: int, active: bool, stored_ads: int | None, force: bool = False) -> bool:
    """A single ad is already de-duplicated; a settled group does not move."""
    if ads < 2:
        return False
    return force or active or stored_ads != ads


async def _measure(client: httpx.AsyncClient, base_url: str, token: str,
                   account_id: str, ad_ids: list[str]) -> float | None:
    rows = await _paginate(client, f"{base_url}/act_{account_id.removeprefix('act_')}/insights", {
        "access_token": token,
        "level": "account",
        "fields": "reach",
        "date_preset": "maximum",
        "filtering": json.dumps([{"field": "ad.id", "operator": "IN", "value": ad_ids}]),
    })
    return float(rows[0]["reach"]) if rows and rows[0].get("reach") is not None else None


async def _run(groups: list[tuple], base_url: str, token: str, save) -> tuple[int, int]:
    done = failed = 0
    gate = asyncio.Semaphore(CONCURRENCY)

    async def one(client, asset_id, account_id, ad_ids):
        nonlocal done, failed
        async with gate:
            try:
                reach = await _measure(client, base_url, token, account_id, ad_ids)
            except Exception as exc:  # noqa: BLE001 -- one asset must not lose the run
                failed += 1
                # The type only: an httpx error's text carries the request URL and its token.
                print(f"  failed {asset_id}: {type(exc).__name__}", file=sys.stderr)
                return
        if reach is not None:
            save(asset_id, account_id, len(ad_ids), reach)
            done += 1

    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
        await asyncio.gather(*(one(client, a, acct, ids) for a, acct, ids in groups))
    return done, failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--all", action="store_true", help="Re-measure settled groups too.")
    args = parser.parse_args()
    if load_dotenv:
        load_dotenv()
    token = os.getenv("META_ACCESS_TOKEN")
    if not token:
        print("META_ACCESS_TOKEN is not set.", file=sys.stderr)
        return 2
    api_version = os.getenv("META_API_VERSION", "v21.0")
    base_url = os.getenv("META_GRAPH_API_BASE_URL", f"https://graph.facebook.com/{api_version}")

    t0 = time.monotonic()
    with connect(statement_timeout=None) as conn:
        cur = conn.cursor()
        cur.execute(DDL)
        cur.execute(GROUPS_SQL)
        groups = cur.fetchall()

        def save(asset_id, account_id, ads, reach):
            cur.execute(UPSERT_SQL, (asset_id, account_id, ads, reach))

        calls, singles = [], 0
        for asset_id, account_id, ad_ids, active, summed, stored_ads in groups:
            if needs_call(len(ad_ids), bool(active), stored_ads, args.all):
                calls.append((asset_id, account_id, ad_ids))
            elif len(ad_ids) == 1:
                save(asset_id, account_id, 1, summed)
                singles += 1
        print(f"{len(groups)} asset groups: {singles} single-ad (no call), "
              f"{len(calls)} to measure, {len(groups) - singles - len(calls)} settled.")
        done, failed = asyncio.run(_run(calls, base_url, token, save))
    print(f"Measured {done}, failed {failed}, in {time.monotonic() - t0:.0f}s.")
    # A partial run still leaves every measured asset correct; the rest keep
    # the summed reach. Fail only when nothing could be measured at all.
    return 1 if calls and not done else 0


if __name__ == "__main__":
    raise SystemExit(main())
