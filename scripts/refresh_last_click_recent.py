"""Hourly: bring today's orders into the Last Click UTM tables.

The nightly rebuilds shopify_orders and shopify_order_attribution whole,
which takes the better part of an hour. This replaces only the orders
whose bronze rows were written in the last few hours, so the live
tracker's Last Click UTM section follows the day as it runs.

Run it straight after the order ingest:

    python scripts/ingest_shopify.py --object-types orders,discounts --date-start <yesterday>
    python scripts/refresh_last_click_recent.py
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database.session import dispose_engine, session_scope  # noqa: E402
from app.services.silver.shopify_ad_attribution import refresh_recent_order_attribution  # noqa: E402
from app.services.silver.shopify_flatten import flatten_recent_discounts, flatten_recent_orders  # noqa: E402


async def main(hours: float) -> None:
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    async with session_scope() as session:
        ids = await flatten_recent_orders(session, since)
        # The tracker's Offers section reads discounts beside orders.
        discounts = await flatten_recent_discounts(session, since)
        await session.commit()
        attributed = await refresh_recent_order_attribution(session, ids)
    print(f"[OK] {len(ids)} orders and {len(discounts)} discount rows re-flattened, {attributed} attributed "
          f"(bronze written since {since:%Y-%m-%d %H:%M} UTC)", flush=True)
    await dispose_engine()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=float, default=2.0,
                    help="Take orders whose bronze row was written in the last N hours (default 2).")
    asyncio.run(main(ap.parse_args().hours))
