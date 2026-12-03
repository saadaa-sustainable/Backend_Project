"""Populate cpis_by_sku_utm -- spend follows the ad's landing page.

    0. An ad whose NAME gives a product -- its asset, else a product
       code, else a manual tag (ad_product_map) -- gives that product its
       whole spend. The steps below are for the ads still untagged.
    1. Every ad has a landing page: the Ads Manager export
       (ad_landing_map, as the hourly landing tracker uses), else the
       creative's URL. Spend is pooled per page.
    2. A page that stands for ONE product -- a product page, or a
       collection with a single master SKU (sku_page_map) -- gives its
       whole spend to that product.
    3. Any other page (homepage, shop-all, campaign collections) is shared
       by the last-click orders its ads brought (utm_content -> ad -> page):
       equally per order (ad_spend) or by order value (ad_spend_vw), and
       inside an order by line value.
    4. What is left -- ads with no usable link, shared pages with no
       order -- is shared the same way over every such order, so the
       whole Meta spend of the window lands on a product.

Orders, units and revenue count for the SKU bought, on every page. Rs 0
lines (free gifts) are not items. See allocate_spend in
app/services/gold/cpis.py.

Halo = the rest of the basket (same orders), so per SKU
attributed_revenue + halo_revenue = order_revenue. halo_spend stays 0:
spend is already spread over every line.

Runs via psycopg2 sync against DATABASE_URL_SYNC (port 5432).

Usage:
    ./.venv/Scripts/python.exe scripts/refresh_cpis_utm.py
"""
from __future__ import annotations

import os
from collections import defaultdict
from datetime import date, timedelta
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
WINDOWS = {"7d": 7, "30d": 30, "90d": 90}


DDL = """
CREATE TABLE IF NOT EXISTS cpis_by_sku_utm (
    master_sku          text NOT NULL,
    window_key          text NOT NULL,
    window_from         date,
    window_to           date,
    attributed_orders   integer,
    attributed_units    integer,
    attributed_revenue  numeric,
    matched_ad_count    integer,
    ad_spend            numeric,
    cost_per_order      numeric,
    cost_per_unit_sold  numeric,
    roas                numeric,
    computed_at         timestamptz,
    PRIMARY KEY (master_sku, window_key)
)
"""

DDL_MIGRATE = """
ALTER TABLE cpis_by_sku_utm
    ADD COLUMN IF NOT EXISTS order_revenue  numeric,
    ADD COLUMN IF NOT EXISTS order_units    integer,
    ADD COLUMN IF NOT EXISTS halo_orders    integer,
    ADD COLUMN IF NOT EXISTS halo_units     numeric,
    ADD COLUMN IF NOT EXISTS halo_revenue   numeric,
    ADD COLUMN IF NOT EXISTS halo_spend     numeric,
    ADD COLUMN IF NOT EXISTS primary_weight numeric,
    -- Value-weighted spend allocation. ad_spend above uses per-order
    -- equal split; ad_spend_vw uses per-order value-weighted split.
    -- Both columns computed in the same refresh pass.
    ADD COLUMN IF NOT EXISTS ad_spend_vw           numeric,
    ADD COLUMN IF NOT EXISTS cost_per_order_vw     numeric,
    ADD COLUMN IF NOT EXISTS cost_per_unit_sold_vw numeric,
    ADD COLUMN IF NOT EXISTS roas_vw               numeric,
    -- How ad_spend got here: straight from the SKU's own pages, and the
    -- fallback share. The rest of ad_spend is the shared-page split.
    ADD COLUMN IF NOT EXISTS spend_direct          numeric,
    ADD COLUMN IF NOT EXISTS spend_fallback        numeric;
"""


# Step 1: per (ad_id, order_id, master_sku) contribution -- qty, revenue,
# and the order's TOTAL revenue so Python can compute the spend share for
# each line as line_revenue / order_total_revenue.
SQL_STEP1 = """
WITH orders_in_window AS (
  -- Last-click ad orders: utm_content names a Meta ad we know. The order
  -- pools with its AD: under the ad's product when its name gives one
  -- (ad_product_map), else under the ad's landing URL.
  SELECT so.order_id, so.utm_content AS ad_id, so.line_items,
         {ad_url}                                                 AS full_url
  FROM shopify_orders so
  LEFT JOIN public.ad_product_map pm ON pm.ad_id = so.utm_content
  LEFT JOIN public.ad_landing_map lm ON lm.ad_id = so.utm_content
  LEFT JOIN public.ad_media m ON m.ad_id = so.utm_content
  -- IST, because Meta reports its days in the ad account's timezone
  -- (Asia/Kolkata on all three accounts). Expressed as timestamptz BOUNDS
  -- rather than by transforming every row, so the index on processed_at
  -- is still usable (the cast form took this query to over nine minutes).
  WHERE so.processed_at >= (%(window_from)s::date::timestamp
                              AT TIME ZONE 'Asia/Kolkata')
    AND so.processed_at <  ((%(window_to)s::date + 1)::timestamp
                              AT TIME ZONE 'Asia/Kolkata')
    AND so.utm_content ~ '^[0-9]{10,20}$'
    AND EXISTS (SELECT 1 FROM ad_lifecycle al WHERE al.ad_id = so.utm_content)
    -- Cancelled orders are out, per the CPIS spec. VOIDED is the signal:
    -- every VOIDED order is UNFULFILLED. PENDING is COD awaiting payment
    -- and stays; REFUNDED stays too (gross units).
    AND COALESCE(so.financial_status, '') <> 'VOIDED'
    AND jsonb_typeof(so.line_items->'edges') = 'array'
),
line_items AS (
  SELECT
    ow.order_id, ow.ad_id, ow.full_url,
    (edge->'node'->>'sku')                                          AS variant_sku,
    COALESCE((edge->'node'->>'quantity')::int, 0)                   AS qty,
    COALESCE(
      (edge->'node'->'originalUnitPriceSet'->'shopMoney'->>'amount')::numeric,
      0
    )                                                               AS unit_price
  FROM orders_in_window ow,
       LATERAL jsonb_array_elements(ow.line_items->'edges') edge
  WHERE edge->'node'->>'sku' IS NOT NULL
),
parsed AS (
  SELECT
    order_id, ad_id, full_url, variant_sku, qty, unit_price,
    (qty * unit_price)                                                AS line_revenue,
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
  -- Free gifts (the silver coin, Rs 0) are not items sold: they would
  -- add units at no cost and pull every cost per item down.
  SELECT * FROM parsed
  WHERE master_sku ~ '^(SD|SM|SU)[A-Z]{1,4}$' AND unit_price > 0
)
-- Basket totals by window function, not a join back to a per-order
-- aggregate: the planner guessed 1 row for each side and nested-looped
-- them, which grew with the square of the window and timed out on 90d.
SELECT
  full_url, ad_id, order_id, master_sku,
  SUM(qty)::int                                       AS qty,
  SUM(line_revenue)                                   AS line_revenue,
  SUM(SUM(line_revenue)) OVER (PARTITION BY order_id) AS order_total_revenue,
  SUM(SUM(qty))          OVER (PARTITION BY order_id) AS order_total_qty
FROM tagged
GROUP BY full_url, ad_id, order_id, master_sku
""".replace("{ad_url}", AD_SPEND_KEY_SQL)


# Spend per ad landing URL. Python normalises each URL to its page and
# pools the ads that share one.
SQL_STEP2 = """
SELECT {ad_url}, SUM(i.spend) AS spend
FROM public.insights_daily_by_ad i
LEFT JOIN public.ad_product_map pm USING (ad_id)
LEFT JOIN public.ad_landing_map lm USING (ad_id)
LEFT JOIN public.ad_media m USING (ad_id)
WHERE i.day BETWEEN %(window_from)s AND %(window_to)s
  AND i.spend > 0
GROUP BY 1
""".replace("{ad_url}", AD_SPEND_KEY_SQL)


def pool_spend_by_page(rows) -> tuple[dict[str, float], float]:
    """(landing_url, spend) rows -> spend per store page, plus the spend
    on ads with no URL or one off the store, which no order can match."""
    pooled: dict[str, float] = defaultdict(float)
    lost = 0.0
    for url, spend in rows:
        page = spend_key(url)
        if page in (None, "OFFSITE"):
            lost += float(spend or 0)
        else:
            pooled[page] += float(spend or 0)
    return dict(pooled), lost


def _refresh_window(cur, window_key: str, window_from: date, window_to: date) -> int:
    cur.execute("SET LOCAL statement_timeout = '600s'")

    print(f"[{window_key}] step1: (ad, order, sku) lines with basket totals "
          f"({window_from}..{window_to}) ...", flush=True)
    cur.execute(SQL_STEP1, {"window_from": window_from, "window_to": window_to})
    raw = cur.fetchall()
    print(f"[{window_key}]   -> {len(raw)} (order, sku) rows", flush=True)

    print(f"[{window_key}] step2: landing URL -> spend map from insights ...", flush=True)
    cur.execute(SQL_STEP2, {"window_from": window_from, "window_to": window_to})
    spend_map, lost = pool_spend_by_page(cur.fetchall())

    # Each order belongs to its ad's page; every rupee lands on a product.
    lines = [(spend_key(u), *rest) for u, *rest in raw]
    cur.execute(SINGLE_PRODUCT_PAGES_SQL)
    placed, unplaced = allocate_spend(
        [(page, None, order_id, sku, q, rev, otr, otq)
         for page, _ad, order_id, sku, q, rev, otr, otq in lines],
        {(page, None): v for page, v in spend_map.items()},
        {None: lost}, key_products(dict(cur.fetchall()), spend_map),
    )
    total = sum(spend_map.values()) + lost
    direct = sum(c["direct"] for c in placed.values())
    fallback = sum(c["fallback"] for c in placed.values())
    print(f"[{window_key}]   -> Rs {total:,.0f} spent: Rs {direct:,.0f} straight to a product, "
          f"Rs {total - direct - fallback - unplaced:,.0f} shared by page orders, "
          f"Rs {fallback:,.0f} fallback, Rs {unplaced:,.0f} unplaced", flush=True)

    sku_agg: dict[str, dict] = defaultdict(lambda: {
        "orders": set(), "units": 0, "revenue": 0.0,
        "ad_spend": 0.0, "ad_spend_vw": 0.0, "ad_ids": set(),
        "spend_direct": 0.0, "spend_fallback": 0.0,
        # 2026-09-04 halo columns (basket co-occurrence). For each SKU
        # in a MIXED basket (2+ distinct master SKUs), halo_units and
        # halo_revenue are the units/revenue of the OTHER SKUs in the
        # same order:
        #     halo_units_this_order = order_total_qty - this_sku_qty
        #     halo_rev_this_order   = order_total_revenue - this_sku_line_rev
        # halo_orders counts distinct orders that contributed halo.
        # halo_spend intentionally stays 0 -- spend is already
        # fractionally distributed across the basket by ad_spend /
        # ad_spend_vw, so charging halo_spend on top would double-count.
        "halo_orders": set(), "halo_units": 0, "halo_revenue": 0.0,
        # Basket value of the orders this SKU appeared in, counted ONCE
        # per order. `revenue` above is the SKU's own lines only; this is
        # the whole order, so it is what an average ORDER value must
        # divide. Keyed by order_id because a SKU can appear on several
        # lines of one order and the basket must not be added twice.
        "order_revenue_by_order": {},
        # Total units in those baskets, once per order -- the unit-count
        # twin of order_revenue. attributed_units counts only this SKU.
        "order_units_by_order": {},
    })
    for page, ad_id, order_id, master_sku, qty, line_rev, order_total_rev, order_total_qty in lines:
        qty      = int(qty or 0)
        line_rev = float(line_rev or 0)
        order_total_rev = float(order_total_rev or 0)
        order_total_qty = int(order_total_qty or 0)
        agg = sku_agg[master_sku]
        agg["orders"].add(order_id)
        agg["order_revenue_by_order"][order_id] = order_total_rev
        agg["order_units_by_order"][order_id] = order_total_qty
        agg["units"]   += qty
        agg["revenue"] += line_rev
        agg["ad_ids"].add(ad_id)

        # HALO: the rest of the basket, from these same mapped orders.
        #
        # This briefly ran over all Meta-family traffic instead -- paid
        # and organic IG/FB alike -- on the reasoning that basket
        # co-occurrence is worth knowing wherever it happens. It broke
        # the one identity that makes the row readable:
        #
        #     LC Revenue + Halo Rev = Order Sales
        #
        # because halo was counting orders that carry no ad spend and
        # are not in LC Orders. For SMCP over 30 days it reported
        # Rs 7,91,450 where the real rest-of-basket was Rs 7,10,123.
        #
        # Scoped back to the mapped orders, the two columns now split
        # each order exactly: this SKU's lines, and everything else.
        halo_rev_here   = order_total_rev - line_rev
        halo_units_here = order_total_qty - qty
        if halo_rev_here > 0 or halo_units_here > 0:
            agg["halo_orders"].add(order_id)
            agg["halo_units"]   += halo_units_here
            agg["halo_revenue"] += halo_rev_here

    # A product can carry spend with no order: an ad pointed at its page.
    for (master_sku, _scope), c in placed.items():
        agg = sku_agg[master_sku]
        agg["ad_spend"] += c["equal"]
        agg["ad_spend_vw"] += c["vw"]
        agg["spend_direct"] += c["direct"]
        agg["spend_fallback"] += c["fallback"]

    rows: list[tuple] = []
    for master_sku, agg in sku_agg.items():
        orders      = len(agg["orders"])
        units       = agg["units"]
        revenue     = agg["revenue"]
        order_revenue = float(sum(agg["order_revenue_by_order"].values()))
        order_units   = int(sum(agg["order_units_by_order"].values()))
        ad_spend    = agg["ad_spend"]
        ad_spend_vw = agg["ad_spend_vw"]
        cost_per_order        = (ad_spend    / orders) if orders else None
        cost_per_unit_sold    = (ad_spend    / units)  if units  else None
        roas                  = (revenue     / ad_spend)    if ad_spend    else None
        cost_per_order_vw     = (ad_spend_vw / orders) if orders else None
        cost_per_unit_sold_vw = (ad_spend_vw / units)  if units  else None
        roas_vw               = (revenue     / ad_spend_vw) if ad_spend_vw else None
        halo_orders  = len(agg["halo_orders"])
        halo_units   = int(agg["halo_units"])
        halo_revenue = float(agg["halo_revenue"])
        rows.append((
            master_sku, window_key, window_from, window_to,
            orders, units, revenue, order_revenue, order_units,
            len(agg["ad_ids"]), ad_spend,
            cost_per_order, cost_per_unit_sold, roas,
            # halo_spend intentionally 0 -- ad_spend is already fully
            # distributed across every SKU in the basket, so a positive
            # halo_spend would double-count the same rupees.
            halo_orders, halo_units, halo_revenue, 0.0,
            None,  # primary_weight NULL under Option A (deterministic revenue split, not weighted)
            ad_spend_vw, cost_per_order_vw, cost_per_unit_sold_vw, roas_vw,
            agg["spend_direct"], agg["spend_fallback"],
        ))

    if rows:
        psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO cpis_by_sku_utm (
              master_sku, window_key, window_from, window_to,
              attributed_orders, attributed_units, attributed_revenue,
              order_revenue, order_units,
              matched_ad_count, ad_spend,
              cost_per_order, cost_per_unit_sold, roas,
              halo_orders, halo_units, halo_revenue, halo_spend,
              primary_weight,
              ad_spend_vw, cost_per_order_vw, cost_per_unit_sold_vw, roas_vw,
              spend_direct, spend_fallback,
              computed_at
            ) VALUES %s
            """,
            rows,
            template="(" + "%s," * 25 + "now())",
        )
    print(f"[{window_key}]   -> inserted {len(rows)} rows", flush=True)
    return len(rows)


def main() -> None:
    conn = psycopg2.connect(DSN)
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(DDL)
                cur.execute(DDL_MIGRATE)
                cur.execute(AD_PRODUCT_DDL)
                cur.execute("""
                    SELECT max((raw_payload->>'date_start')::date)
                    FROM raw_dump_meta
                    WHERE object_type = 'insights'
                """)
                anchor = cur.fetchone()[0]
                if anchor is None:
                    raise RuntimeError("no insights rows in raw_dump_meta")
                print(f"anchor date (max insights date_start): {anchor}", flush=True)

                cur.execute("TRUNCATE cpis_by_sku_utm")
                total = 0
                for window_key, days in WINDOWS.items():
                    window_from = anchor - timedelta(days=days - 1)
                    total += _refresh_window(cur, window_key, window_from, anchor)
                print(f"\ntotal rows: {total}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
