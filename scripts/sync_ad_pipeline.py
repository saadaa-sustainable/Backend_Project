"""Sync public.ad_pipeline in the content-workflow-optimizer project.

One row per product_coverage.product_code there: every column of
product_coverage as it stood at sync time (refreshed_at says how fresh),
plus the master SKU figures from public.daily_doq here: stock, in-stock
rate, DOQ, days of stock, orders, units, ad cost per unit and
sell-through rate.

product_code IS the master SKU, so the two join on it directly. A
product in coverage that daily_doq does not know (no Shopify stock or
sales under that code) keeps its row with the figures NULL, so the
content side can see the gap rather than lose the product.

The table is replaced to match coverage each run: rows are upserted and
codes that left product_coverage are deleted. Run it after
refresh_daily_doq.py.

Needs ASSET_REGISTER_REST_URL and ASSET_REGISTER_SERVICE_KEY: the
table has row level security, so the anon key cannot write to it.

Usage:
    ./.venv/bin/python scripts/sync_ad_pipeline.py
    ./.venv/bin/python scripts/sync_ad_pipeline.py --dry-run
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env", override=True)
sys.path.insert(0, str(ROOT))

from scripts.dbq import connect  # noqa: E402

_W = ("7d", "30d", "45d", "90d")
_MASTER = [f"master_{m}_{w}" for m in ("orders", "units", "doh", "ad_spend",
                                       "cost_per_unit", "cost_per_order", "sell_through") for w in _W]
# The CPIS section's creative columns (refresh_daily_doq.py CREATIVE).
_MASTER += [f"master_{m}_{w}" for m in ("match_ads", "idle_video", "idle_graphic", "idle_influencer",
                                        "req_creatives_week") for w in _W]
_MASTER += ["master_active_ads", "master_active_winner_ads"]
# Launch sell-through (from BigQuery, via daily_doq): first 7/15/30 days.
_MASTER += [f"master_launch_{m}_{w}" for w in ("7d", "15d", "30d")
            for m in ("sales", "received", "str")]

#: product_coverage's counts per product, kept in this database too.
MIRROR_COLS = ("campaigns", "briefs", "briefs_approved", "briefs_waiting", "videos", "videos_planned",
               "videos_shot", "videos_edited", "graphics", "graphics_approved", "live_in_ads")
MIRROR_DDL = f"""
CREATE TABLE IF NOT EXISTS public.content_pipeline_sku (
    product_code text PRIMARY KEY,
    {', '.join(f'{c} integer NOT NULL DEFAULT 0' for c in MIRROR_COLS)},
    synced_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE public.content_pipeline_sku ENABLE ROW LEVEL SECURITY;
"""

SQL = f"""
SELECT master_sku AS product_code,
       MAX(belonging_family) AS belonging_family,
       MAX(discontinue_type) FILTER (WHERE discontinue_type = 'Product Discontinue') AS discontinue_type,
       MAX(as_of_date)::text AS as_of_date,
       (COUNT(*) FILTER (WHERE inventory IS NOT NULL))::int AS variants,
       (COUNT(*) FILTER (WHERE in_stock))::int AS variants_in_stock,
       ROUND(COUNT(*) FILTER (WHERE in_stock)::numeric
             / NULLIF(COUNT(*) FILTER (WHERE inventory IS NOT NULL), 0), 4) AS instock_rate,
       MAX(family_instock_rate) AS family_instock_rate,
       MAX(master_inventory) AS master_inventory,
       {', '.join(f'SUM(doq_{w[:-1]}) AS master_doq_{w}' for w in _W)},
       {', '.join(f'MAX({c}) AS {c}' for c in _MASTER)}
  FROM public.daily_doq
 GROUP BY master_sku
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="build the rows, write nothing.")
    args = ap.parse_args()

    base = (os.environ.get("ASSET_REGISTER_REST_URL") or "").rstrip("/")
    key = os.environ.get("ASSET_REGISTER_SERVICE_KEY") or ""
    if not base or not key:
        raise SystemExit("ASSET_REGISTER_REST_URL / ASSET_REGISTER_SERVICE_KEY are not set")
    api = httpx.Client(base_url=f"{base}/rest/v1", timeout=60,
                       headers={"apikey": key, "Authorization": f"Bearer {key}"})

    r = api.get("/product_coverage", params={
"select": "*", "is_test": "is.false"})
    r.raise_for_status()
    # '—' is coverage's bucket for content with no product code, not a product.
    coverage = [c for c in r.json() if c["product_code"] and c["product_code"] != "—"]

    with connect() as conn, conn.cursor() as cur:
        cur.execute(SQL)
        cols = [c[0] for c in cur.description]
        doq = {row[0]: dict(zip(cols, row)) for row in cur.fetchall()}
    blank = dict.fromkeys(cols)

    rows = []
    for c in coverage:
        d = doq.get(c["product_code"], blank)
        # numeric -> float: PostgREST takes JSON numbers, not Decimals.
        rows.append({**{k: float(v) if hasattr(v, "quantize") else v for k, v in d.items()},
                     **c, "synced_at": "now()"})
    matched = sum(1 for c in coverage if c["product_code"] in doq)
    print(f"{len(rows)} products in coverage, {matched} with DOQ figures, "
          f"{len(rows) - matched} without", flush=True)
    # An empty read is a failed read, not an empty catalogue.
    assert len(rows) > 20 and matched > 20, "too few rows -- refusing to sync"
    if args.dry_run:
        print(rows[0])
        return 0

    # The content counts, mirrored here so the CPIS dashboard can read them
    # from its own database: the web server holds no key to the content project.
    with connect(autocommit=False) as conn, conn.cursor() as cur:
        cur.execute(MIRROR_DDL)
        cur.execute("TRUNCATE public.content_pipeline_sku")
        cur.executemany(
            f"INSERT INTO public.content_pipeline_sku (product_code, {', '.join(MIRROR_COLS)}) "
            f"VALUES (%s, {', '.join(['%s'] * len(MIRROR_COLS))})",
            [(c["product_code"], *[c.get(k) or 0 for k in MIRROR_COLS]) for c in coverage])
        conn.commit()

    # product_coverage grows columns without notice, and PostgREST rejects
    # the whole write over one it does not know. Send what ad_pipeline has
    # and name the rest, so the figures still land and the gap is visible.
    have = api.get("/ad_pipeline", params={"select": "*", "limit": 1})
    have.raise_for_status()
    known = set(have.json()[0]) if have.json() else set(rows[0])
    extra = sorted(set(rows[0]) - known)
    if extra:
        print(f"NOT synced, missing from ad_pipeline: {', '.join(extra)}", flush=True)
        rows = [{k: v for k, v in r.items() if k in known} for r in rows]
    api.post("/ad_pipeline", json=rows, params={"on_conflict": "product_code"},
             headers={"Prefer": "resolution=merge-duplicates,return=minimal"}).raise_for_status()
    codes = ",".join('"%s"' % r["product_code"] for r in rows)
    api.delete("/ad_pipeline", params={"product_code": f"not.in.({codes})"}).raise_for_status()
    return 1 if extra else 0


if __name__ == "__main__":
    raise SystemExit(main())
