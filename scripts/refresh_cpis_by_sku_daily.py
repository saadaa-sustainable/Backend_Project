"""refresh_cpis_by_sku_daily.py -- true day-scoped CPIS rollup.

Each row is a self-contained daily P&L slice:
    (master_sku, day, attributed_orders, attributed_units,
     attributed_revenue, matched_ad_count, ad_spend, ad_spend_vw)

For each day D:
  1. Attributed metrics = orders processed on D driven by any UTM-tagged
     ad, rolled up per master_sku.
  2. Ad spend on D follows the ad's product (ad_product_map: asset, ad
     name, manual tag), else the ad's landing page, as in
     refresh_cpis_utm.py but inside that day: a one-product page gives
     its spend of D to that product, any other page is shared by the
     orders of D its ads brought, and the rest (no link, no order on D)
     is shared by every such order of D. See allocate_spend in
     app/services/gold/cpis.py.

Summing daily rows across any picked window is safe and cheap.
Reconciliation across arbitrary date ranges is direct and by design.

Table:
    public.cpis_by_sku_daily(
        master_sku text, day date,
        attributed_orders int, attributed_units int, attributed_revenue numeric,
        matched_ad_count int, ad_spend numeric, ad_spend_vw numeric
    )

Usage:
    ./.venv/Scripts/python.exe scripts/refresh_cpis_by_sku_daily.py
    ./.venv/Scripts/python.exe scripts/refresh_cpis_by_sku_daily.py --since 2026-01-01
"""
from __future__ import annotations

import argparse
import os
from collections import defaultdict
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=True)

import sys  # noqa: E402

import psycopg2  # noqa: E402
import psycopg2.extras  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.gold.cpis import (  # noqa: E402
    AD_PRODUCT_DDL, AD_SPEND_KEY_SQL, SINGLE_PRODUCT_PAGES_SQL, allocate_spend,
    key_products, spend_key,
)


DSN = os.environ["DATABASE_URL_SYNC"].replace("postgresql+psycopg2://", "postgresql://")
DEFAULT_SINCE = date(2026, 1, 1)


DDL = """
CREATE TABLE IF NOT EXISTS cpis_by_sku_daily (
    master_sku          text NOT NULL,
    day                 date NOT NULL,
    attributed_orders   integer,
    attributed_units    integer,
    attributed_revenue  numeric,
    order_revenue       numeric,
    order_units         integer,
    matched_ad_count    integer,
    ad_spend            numeric,
    ad_spend_vw         numeric,
    -- 2026-09-04 halo columns (basket co-occurrence over Meta-family
    -- traffic). Additive across days -- summing halo_* over a date
    -- range gives the correct total for that range.
    halo_orders         integer DEFAULT 0,
    halo_units          integer DEFAULT 0,
    halo_revenue        numeric DEFAULT 0,
    refreshed_at        timestamptz DEFAULT NOW(),
    PRIMARY KEY (master_sku, day)
);
CREATE INDEX IF NOT EXISTS ix_cbsd_day ON cpis_by_sku_daily(day);
CREATE INDEX IF NOT EXISTS ix_cbsd_sku ON cpis_by_sku_daily(master_sku);
"""

# Existing tables may have been created before the halo columns landed;
# add them idempotently so a fresh install and a legacy install both work.
DDL_MIGRATE = """
ALTER TABLE cpis_by_sku_daily
    ADD COLUMN IF NOT EXISTS halo_orders  integer DEFAULT 0,
    ADD COLUMN IF NOT EXISTS halo_units   integer DEFAULT 0,
    ADD COLUMN IF NOT EXISTS halo_revenue numeric DEFAULT 0,
    ADD COLUMN IF NOT EXISTS order_revenue numeric,
    ADD COLUMN IF NOT EXISTS order_units   integer,
    -- Parts of ad_spend: straight from the SKU's own pages, and fallback.
    ADD COLUMN IF NOT EXISTS spend_direct   numeric,
    ADD COLUMN IF NOT EXISTS spend_fallback numeric
"""


# Same shape as refresh_cpis_utm.py but no window filter -- we fetch
# every ad-driven order since --since and bucket by IST order day.
SQL_LINES = """
WITH orders_in_range AS (
  -- IST, because Meta reports its days in the ad account's timezone
  -- (Asia/Kolkata on all three accounts) while processed_at::date would
  -- cast at the session timezone, UTC. That put 3,233 of 19,316 orders
  -- (16.7 pct) on the wrong day against the spend they are compared
  -- with. Keep the percent sign out of this string entirely: psycopg2
  -- reads one as a placeholder even inside a SQL comment, and the query
  -- then dies with "dict is not a sequence".
  --
  -- Expressed as a timestamptz BOUND rather than by transforming every
  -- row, so the index on processed_at is still usable.
  SELECT so.order_id, so.utm_content AS ad_id,
         (so.processed_at AT TIME ZONE 'Asia/Kolkata')::date AS order_day,
         so.line_items,
         -- The AD's landing URL, not the URL the order was placed on;
         -- picks the page whose spend this order shares.
         {ad_url} AS full_url
  FROM shopify_orders so
  LEFT JOIN public.ad_product_map pm ON pm.ad_id = so.utm_content
  LEFT JOIN public.ad_landing_map lm ON lm.ad_id = so.utm_content
  LEFT JOIN public.ad_media m ON m.ad_id = so.utm_content
  WHERE so.processed_at >= (%(since)s::date::timestamp
                             AT TIME ZONE 'Asia/Kolkata')
    AND so.utm_content ~ '^[0-9]{10,20}$'
    AND EXISTS (SELECT 1 FROM ad_lifecycle al WHERE al.ad_id = so.utm_content)
    -- Cancelled orders are out of units and sales, per the CPIS spec.
    -- VOIDED is the only signal we have and it is a safe one: every
    -- VOIDED order in a 30-day window is UNFULFILLED, so none shipped.
    -- PENDING is COD awaiting payment, not a cancellation, and stays.
    AND COALESCE(so.financial_status, '') <> 'VOIDED'
    AND jsonb_typeof(so.line_items->'edges') = 'array'
),
line_items AS (
  SELECT
    ow.order_id, ow.ad_id, ow.order_day, ow.full_url,
    (edge->'node'->>'sku') AS variant_sku,
    COALESCE((edge->'node'->>'quantity')::int, 0) AS qty,
    COALESCE(
      (edge->'node'->'originalUnitPriceSet'->'shopMoney'->>'amount')::numeric,
      0
    ) AS unit_price
  FROM orders_in_range ow,
       LATERAL jsonb_array_elements(ow.line_items->'edges') edge
  WHERE edge->'node'->>'sku' IS NOT NULL
),
parsed AS (
  SELECT
    order_id, ad_id, order_day, full_url, variant_sku, qty, unit_price,
    (qty * unit_price) AS line_revenue,
    SUBSTRING(
      regexp_replace(variant_sku, '_[A-Za-z0-9]+$', '')
      FROM 1
      FOR GREATEST(1,
        length(regexp_replace(variant_sku, '_[A-Za-z0-9]+$', '')) - 2
      )
    ) AS master_sku
  FROM line_items
),
tagged AS (
  -- Rs 0 lines are free gifts (the silver coin), not items sold.
  SELECT * FROM parsed
  WHERE master_sku ~ '^(SD|SM|SU)[A-Z]{1,4}$' AND unit_price > 0
),
order_totals AS (
  SELECT order_id,
         SUM(line_revenue) AS order_total_revenue,
         SUM(qty)          AS order_total_qty
  FROM tagged GROUP BY order_id
)
SELECT
  t.full_url, t.ad_id, t.order_day, t.order_id, t.master_sku,
  SUM(t.qty)::int      AS qty,
  SUM(t.line_revenue)  AS line_revenue,
  ot.order_total_revenue,
  ot.order_total_qty
FROM tagged t
JOIN order_totals ot USING (order_id)
GROUP BY t.full_url, t.ad_id, t.order_day, t.order_id, t.master_sku,
         ot.order_total_revenue, ot.order_total_qty
""".replace("{ad_url}", AD_SPEND_KEY_SQL)


# Every order, whatever brought it: what each product sold in total, to
# set beside what the ads sold. Same lines, same list-price basis and
# the same exclusions as SQL_LINES, minus the ad filter.
DDL_SALES = """
CREATE TABLE IF NOT EXISTS sku_sales_daily (
    master_sku  text NOT NULL,
    day         date NOT NULL,
    orders      integer,
    units       integer,
    revenue     numeric,
    PRIMARY KEY (master_sku, day)
);
CREATE INDEX IF NOT EXISTS ix_ssd_day ON sku_sales_daily(day)
"""

SQL_SALES = """
WITH lines AS (
  SELECT so.order_id,
         (so.processed_at AT TIME ZONE 'Asia/Kolkata')::date AS day,
         edge->'node'->>'sku' AS variant_sku,
         COALESCE((edge->'node'->>'quantity')::int, 0) AS qty,
         COALESCE((edge->'node'->'originalUnitPriceSet'->'shopMoney'->>'amount')::numeric, 0) AS unit_price
  FROM shopify_orders so,
       LATERAL jsonb_array_elements(so.line_items->'edges') edge
  WHERE so.processed_at >= (%(since)s::date::timestamp AT TIME ZONE 'Asia/Kolkata')
    AND COALESCE(so.financial_status, '') <> 'VOIDED'
    AND jsonb_typeof(so.line_items->'edges') = 'array'
    AND edge->'node'->>'sku' IS NOT NULL
),
parsed AS (
  SELECT order_id, day, qty, unit_price,
         SUBSTRING(regexp_replace(variant_sku, '_[A-Za-z0-9]+$', '') FROM 1
                   FOR GREATEST(1, length(regexp_replace(variant_sku, '_[A-Za-z0-9]+$', '')) - 2)
         ) AS master_sku
  FROM lines
)
SELECT master_sku, day, COUNT(DISTINCT order_id), SUM(qty)::int, SUM(qty * unit_price)
FROM parsed
WHERE master_sku ~ '^(SD|SM|SU)[A-Z]{1,4}$' AND unit_price > 0
GROUP BY 1, 2
"""


# Per-day-per-ad Meta spend, since --since. Anchor for day-scoped allocation.
#
# 2026-09-03 rewrite: reads from public.insights_daily_by_ad (the
# canonical (ad_id, day) silver) instead of re-implementing the
# raw-dedup + range-expansion logic against raw_dump_meta. Single
# source of truth -- when the underlying silver refresh gets fixed,
# this and refresh_cpis_utm.py both pick it up on the next run.
SQL_SPEND_DAILY = """
SELECT {ad_url}, i.day, SUM(i.spend)
FROM public.insights_daily_by_ad i
LEFT JOIN public.ad_product_map pm USING (ad_id)
LEFT JOIN public.ad_landing_map lm USING (ad_id)
LEFT JOIN public.ad_media m USING (ad_id)
WHERE i.day >= %(since)s
  AND i.spend > 0
GROUP BY 1, 2
""".replace("{ad_url}", AD_SPEND_KEY_SQL)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", default=DEFAULT_SINCE.isoformat(),
                    help=f"Start date (default {DEFAULT_SINCE})")
    args = ap.parse_args()
    since = date.fromisoformat(args.since)

    conn = psycopg2.connect(DSN)
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(DDL)
                cur.execute(DDL_MIGRATE)
                cur.execute(AD_PRODUCT_DDL)
                cur.execute("SET LOCAL statement_timeout = '900s'")

                print(f"[step 1] pulling (ad, day, order, sku) lines since {since} ...", flush=True)
                cur.execute(SQL_LINES, {"since": since})
                # Order rows keyed by the page they landed on, not the ad.
                lines = [(spend_key(u), *rest) for u, *rest in cur.fetchall()]
                print(f"          -> {len(lines):,} rows", flush=True)

                print(f"[step 2] pulling (page, day) -> spend map since {since} ...", flush=True)
                cur.execute(SQL_SPEND_DAILY, {"since": since})
                # Every ad pointing at a page pools its day's spend there.
                spend_map: dict[tuple[str, date], float] = defaultdict(float)
                lost: dict[date, float] = defaultdict(float)
                for url, day, spend in cur.fetchall():
                    page = spend_key(url)
                    if page in (None, "OFFSITE"):
                        lost[day] += float(spend or 0)
                    else:
                        spend_map[(page, day)] += float(spend or 0)
                cur.execute(SINGLE_PRODUCT_PAGES_SQL)
                placed, unplaced = allocate_spend(
                    [(page, day, order_id, sku, q, rev, otr, otq)
                     for page, _ad, day, order_id, sku, q, rev, otr, otq in lines],
                    spend_map, lost,
                    key_products(dict(cur.fetchall()), (k[0] for k in spend_map)),
                )
                print(f"          -> {len(spend_map):,} (page, day) rows; "
                      f"Rs {unplaced:,.0f} on days with no ad order stays unplaced", flush=True)

                # Aggregate by (master_sku, day). Each line's spend
                # allocation lands on its OWN processed_at day.
                halo_agg: dict[tuple[str, date], dict] = defaultdict(lambda: {
                    "orders": set(), "units": 0, "revenue": 0.0,
                })
                agg: dict[tuple[str, date], dict] = defaultdict(lambda: {
                    "orders": set(), "units": 0, "revenue": 0.0,
                    "ad_spend": 0.0, "ad_spend_vw": 0.0, "ad_ids": set(),
                    "spend_direct": 0.0, "spend_fallback": 0.0,
                    # Basket value of the orders this SKU appeared in,
                    # once per order. `revenue` is the SKU's own lines;
                    # this is the whole order, which is what an average
                    # ORDER value has to divide.
                    "order_revenue_by_order": {},
                    "order_units_by_order": {},
                })
                for page, ad_id, order_day, order_id, master_sku, qty, line_rev, order_total_rev, order_total_qty in lines:
                    qty = int(qty or 0)
                    line_rev = float(line_rev or 0)
                    order_total_rev = float(order_total_rev or 0)
                    order_total_qty = int(order_total_qty or 0)
                    key = (master_sku, order_day)
                    a = agg[key]
                    a["orders"].add(order_id)
                    a["order_revenue_by_order"][order_id] = order_total_rev
                    a["order_units_by_order"][order_id] = order_total_qty
                    a["units"]   += qty
                    a["revenue"] += line_rev
                    # Halo = the rest of THIS basket. Scoped to the
                    # mapped orders so that, per (sku, day),
                    #     revenue + halo_revenue = order_revenue
                    # holds exactly. It used to run over all Meta-family
                    # traffic, paid and organic alike, which counted
                    # orders that carry no ad spend and are not in
                    # attributed_orders -- breaking that identity.
                    halo_rev_here   = order_total_rev - line_rev
                    halo_units_here = order_total_qty - qty
                    if halo_rev_here > 0 or halo_units_here > 0:
                        h = halo_agg[(master_sku, order_day)]
                        h["orders"].add(order_id)
                        h["units"]   += halo_units_here
                        h["revenue"] += halo_rev_here
                    a["ad_ids"].add(ad_id)

                # A product can carry spend on a day with no order.
                for key, c in placed.items():
                    a = agg[key]
                    a["ad_spend"] += c["equal"]
                    a["ad_spend_vw"] += c["vw"]
                    a["spend_direct"] += c["direct"]
                    a["spend_fallback"] += c["fallback"]

                rows: list[tuple] = []
                # Union of keys across attributed and halo (a SKU can have
                # halo activity on a day even without attributed orders,
                # and vice versa). Missing side gets zeros.
                all_keys = set(agg.keys()) | set(halo_agg.keys())
                for key in all_keys:
                    master_sku, day = key
                    a = agg.get(key, {
                        "orders": set(), "units": 0, "revenue": 0.0,
                        "ad_spend": 0.0, "ad_spend_vw": 0.0, "ad_ids": set(),
                        "spend_direct": 0.0, "spend_fallback": 0.0,
                        "order_revenue_by_order": {},
                        "order_units_by_order": {},
                    })
                    h = halo_agg.get(key, {"orders": set(), "units": 0, "revenue": 0.0})
                    rows.append((
                        master_sku, day,
                        len(a["orders"]), a["units"], a["revenue"],
                        float(sum(a["order_revenue_by_order"].values())),
                        int(sum(a["order_units_by_order"].values())),
                        len(a["ad_ids"]), a["ad_spend"], a["ad_spend_vw"],
                        len(h["orders"]), h["units"], h["revenue"],
                        a["spend_direct"], a["spend_fallback"],
                    ))

                print(f"[step 3] writing {len(rows):,} (sku, day) rows ...", flush=True)
                cur.execute("TRUNCATE cpis_by_sku_daily")
                psycopg2.extras.execute_values(
                    cur,
                    """
                    INSERT INTO cpis_by_sku_daily (
                      master_sku, day,
                      attributed_orders, attributed_units, attributed_revenue,
                      order_revenue, order_units,
                      matched_ad_count, ad_spend, ad_spend_vw,
                      halo_orders, halo_units, halo_revenue,
                      spend_direct, spend_fallback
                    ) VALUES %s
                    """,
                    rows,
                    template="(" + ",".join(["%s"] * 15) + ")",
                )

                print("[step 4] total sales per (sku, day), every order ...", flush=True)
                cur.execute(DDL_SALES)
                cur.execute(SQL_SALES, {"since": since})
                sales = cur.fetchall()
                cur.execute("TRUNCATE sku_sales_daily")
                psycopg2.extras.execute_values(
                    cur, "INSERT INTO sku_sales_daily (master_sku, day, orders, units, revenue) VALUES %s", sales)
                print(f"          -> {len(sales):,} rows", flush=True)

                cur.execute("SELECT MIN(day), MAX(day), COUNT(DISTINCT master_sku), SUM(ad_spend), SUM(ad_spend_vw) FROM cpis_by_sku_daily")
                mn, mx, n_sku, s_eq, s_vw = cur.fetchone()
                print(f"\n[OK] cpis_by_sku_daily populated")
                print(f"     day range     : {mn} -> {mx}")
                print(f"     distinct SKUs : {n_sku}")
                print(f"     rows          : {len(rows):,}")
                print(f"     total spend eq: Rs {float(s_eq or 0):,.0f}")
                print(f"     total spend vw: Rs {float(s_vw or 0):,.0f}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
