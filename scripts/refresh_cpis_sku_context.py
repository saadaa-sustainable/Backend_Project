"""Rebuild public.cpis_sku_context -- the per-master-SKU context the
CPIS table needs on every request but that does not depend on the
request at all.

Why this table exists
---------------------
The /cpis-utm endpoint used to compute all of this inline, as CTEs, on
every single call: a JSONB unnest of the whole Shopify products dump for
stock and prices, plus a 30-day slice of shopify_inventory for velocity.
Neither depends on window, search, sort, pagination or date range -- the
same rows came back for every filter change -- yet they dominated the
query. Measured live 2026-09-04 against Supabase:

    30d slice of shopify_inventory  264,613 rows   10,815 ms  (warm)
    products JSONB unnest             7,642 rows      553 ms
    the page itself (cpis_by_sku_utm)     74 rows        6 ms

So the dashboard was spending eleven seconds rebuilding a 97-row answer
that only changes when the silver layer refreshes. Precomputing it here
takes that cost out of the request path entirely; the endpoint joins 97
rows by primary key instead.

It also fixes a second problem. The endpoint's row set came FROM
cpis_by_sku_utm, which by construction only holds SKUs with at least one
UTM-attributed order -- 74 of the catalogue's 97 in the 30d window. SKUs
with real stock but no attributed orders were invisible. This table is
built from the CATALOGUE, so it is the SKU universe: every master SKU
that exists, whether or not an ad ever drove an order for it. Verified
live: every SKU in cpis_by_sku_daily is present in the catalogue, so
nothing is lost by making the catalogue the universe.

is_live
-------
Of the 97, a dozen are archived with zero stock and nothing sold -- real
rows, but dead ones. `is_live` marks the rest: stock on hand, OR at
least one variant still on an ACTIVE listing, OR units sold in the last
30 days. That third clause is not decoration -- SDFAK and SDVSK carry
zero stock on archived listings yet moved 3 and 51 units in the last 30
days, and both are already in today's 74.

Deliberately NOT "appears anywhere in cpis_by_sku_daily". That is
all-time, and it marked SDFLS/SDFWP/SDLWC live -- archived, empty, 1/0/0
units in 30 days -- because an ad drove an order for them once. Showing
a SKU in the window where it actually traded is the endpoint's job: it
unions in whatever the SELECTED window attributes, so a 90d view still
surfaces a SKU that only sold 60 days ago without a 30d view carrying it
as a permanently dead row.

Grain and semantics are kept byte-for-byte identical to the CTEs this
replaces -- same bundle exclusions, same master-SKU parse, same
per-variant MAX dedupe, same 30-day velocity anchor -- so the numbers on
the dashboard do not move. See app/api/routers/analytics.py for the
originals; if you change one, change both.

Usage:
    ./.venv/Scripts/python.exe scripts/refresh_cpis_sku_context.py
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=True)

import psycopg2  # noqa: E402


DSN = (os.environ.get("DATABASE_URL_SYNC") or os.environ.get("DATABASE_URL") or "").replace(
    "postgresql+psycopg2://", "postgresql://"
).replace("postgresql+asyncpg://", "postgresql://")


DDL = """
CREATE TABLE IF NOT EXISTS public.cpis_sku_context (
    master_sku              text PRIMARY KEY,

    -- products_ctx: price ladder + naming. Excludes "price test"
    -- listings so a duplicate listing at a trial price cannot move the
    -- displayed price, while its STOCK still counts below.
    product_name            text,
    product_type_count      integer,
    variant_count           integer,
    available_variant_count integer,
    price_min               numeric,
    price_max               numeric,

    -- stock_ctx: one Shopify grain for units and both breadth rates.
    units_in_stock          numeric,
    variant_total_ct        integer,
    variant_in_stock_ct     integer,
    variant_in_stock_rate   numeric,
    size_total_ct           integer,
    size_in_stock_ct        integer,
    size_in_stock_rate      numeric,
    stock_by_size           jsonb,

    -- velocity_ctx: trailing 30 days of the shopify_inventory daily grain.
    units_sold_30d          numeric,
    avg_daily_units         numeric,
    variant_days            integer,
    oos_variant_days        integer,
    oos_pct                 numeric,
    -- Days the WORST variant of this master SKU sat out of stock in the
    -- trailing 30. Re-sourced from shopify_inventory on 2026-10-16 to
    -- replace master_sku_inventory_current.oos_days_30, which came from
    -- MapleMonk through BigQuery and froze at as_of_date 2026-10-01 when
    -- that pull was dropped. Same derivation as MapleMonk's: per variant,
    -- count the days with no sellable stock; per master, take the MAX.
    --
    -- Distinct from oos_pct beside it. oos_pct is breadth -- what share of
    -- all variant-days were out of stock. This is depth: one size gone for
    -- the whole month reads 30 here and barely moves oos_pct. Both
    -- saturate on this catalogue (108 of 130 masters read 30), which the
    -- MapleMonk column did too (78 of 107), so this is the metric behaving
    -- as it always has, not a regression.
    oos_days_30             integer,

    -- Provenance shown on the dashboard's Units in Stock tile.
    inventory_as_of         timestamptz,
    velocity_anchor_day     date,

    is_live                 boolean NOT NULL DEFAULT true,
    has_active_variant      boolean NOT NULL DEFAULT false,
    computed_at             timestamptz
)
"""

#: The DDL above is CREATE TABLE IF NOT EXISTS, so it does nothing to a
#: table that already exists. Every column added after the first deploy
#: needs its own ALTER here or the INSERT fails on a live database.
MIGRATIONS = [
    "ALTER TABLE public.cpis_sku_context ADD COLUMN IF NOT EXISTS oos_days_30 integer",
]

INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_cpis_sku_context_live ON public.cpis_sku_context (is_live)",
]

#: One statement. Mirrors the CTE chain it replaces, in the same order,
#: so a diff against analytics.py stays readable.
REFRESH = """
WITH product_sku_map AS (
    -- A "price test" listing is a DUPLICATE of the same product at a
    -- different price: same variant SKUs, but its own variant rows and
    -- so its own inventory items. Flagged, not excluded -- excluding it
    -- threw away real inventory for SKUs that live only on a duplicate
    -- listing. variant_stock takes ONE quantity per variant SKU,
    -- preferring the active listing, so counting both listings can
    -- neither double-count nor inherit a stale duplicate's figure.
    --
    -- The rest stay hard filters: combo / set / "buy any 3" listings are
    -- BUNDLES of different products, so their inventory count is a
    -- bundle count, not this SKU's units.
    --
    -- The bundle test reads the TITLE as well as productType. It used
    -- to read productType alone, and 36 of the 1,408 products carry a
    -- blank one -- among them "Cotton Pant Combo", two kurta combos
    -- and five bedsheets, 14 bundles in total, which sailed through
    -- every filter because '' contains none of these words.
    --
    -- Both of the defects this fixes trace to that one hole. SDCP's
    -- combo ran to Rs 1,598 against the real pant at Rs 799, and
    -- price_max took it; the same listing's blank productType then won
    -- the shortest-string contest below and left the SKU unnamed.
    SELECT
      r.raw_payload->>'productType' AS product_type,
      r.raw_payload->>'title'        AS product_title,
      lower(coalesce(r.raw_payload->>'productType','')) LIKE '%price test%' AS is_price_test,
      upper(coalesce(r.raw_payload->>'status','')) = 'ACTIVE'              AS is_active,
      r.raw_payload AS p
    FROM raw_dump_shopify r
    WHERE r.object_type = 'products'
      AND lower(coalesce(r.raw_payload->>'productType','') || ' '
                || coalesce(r.raw_payload->>'title',''))
          !~ '(combo|bedsheet|co-ord|comforter|buy any 3| set)'
),
product_variants AS (
    -- Master SKU parsed from the variant SKU: strip the trailing
    -- _<size>, then the 2-char colour code. Byte-for-byte the
    -- derivation cpis_utm.py uses on order line items, so a SKU rolls
    -- up identically on both sides of the join.
    SELECT
      SUBSTRING(
        regexp_replace(edge->'node'->>'sku', '_[A-Za-z0-9]+$', '')
        FROM 1
        FOR GREATEST(1, length(regexp_replace(edge->'node'->>'sku','_[A-Za-z0-9]+$','')) - 2)
      )                                                      AS master_sku,
      psm.product_type,
      psm.product_title,
      psm.is_price_test,
      psm.is_active,
      edge->'node'->>'sku'                                   AS variant_sku,
      (edge->'node'->>'price')::numeric                      AS price,
      coalesce((edge->'node'->>'inventoryQuantity')::int, 0)  AS inv,
      NULLIF(upper((regexp_match(edge->'node'->>'sku', '_([A-Za-z0-9]+)$'))[1]), '') AS size
    FROM product_sku_map psm,
         LATERAL jsonb_array_elements(COALESCE(psm.p->'variants'->'edges','[]'::jsonb)) edge
    WHERE edge->'node'->>'sku' IS NOT NULL
      AND SUBSTRING(
            regexp_replace(edge->'node'->>'sku', '_[A-Za-z0-9]+$', '')
            FROM 1
            FOR GREATEST(1, length(regexp_replace(edge->'node'->>'sku','_[A-Za-z0-9]+$','')) - 2)
          ) ~ '^(SD|SM|SU)[A-Z]{1,4}$'
),
variant_stock AS (
    -- One quantity per variant SKU, taken from an ACTIVE listing
    -- whenever the SKU has one.
    --
    -- This used to be a plain MAX across every listing, on the premise
    -- that duplicate listings of the same SKU "point at ONE physical
    -- stock figure". They do not. Each listing is a separate product
    -- with its own variant rows, so each carries its OWN inventory
    -- item -- and an unpublished duplicate does not sell, so its
    -- quantity freezes at whatever it held the day it was created
    -- while the live listing's keeps falling.
    --
    -- Plain MAX therefore picked the stale number every time, because
    -- stale means higher. Measured live 2026-10-13, SMCSS:
    --
    --     ACTIVE listing                            796 units
    --     ShopifyQL ending_inventory_units (today)  806   <- agrees
    --     DRAFT price-test duplicate              1,244   <- frozen
    --     what CPIS displayed                     1,244
    --
    -- Per variant, SMCSSBL_L read 53 active / 67 draft and SMCSSGR_S
    -- read 2 active / 4 draft. Catalogue-wide the old rule overstated
    -- 26 of 100 master SKUs by 37,659 units (203,028 vs 165,369),
    -- worst SDCP +11,425.
    --
    -- Validated against the deduped ShopifyQL daily grain across all
    -- 5,176 variant SKUs: total absolute error falls from 38,681 units
    -- to 4,086 (timing drift between the 03:13 UTC products snapshot
    -- and the ShopifyQL day close, plus the 1,032 SKUs with no active
    -- listing, where ShopifyQL has no row at all).
    --
    -- The fallback matters: 1,032 of the 5,176 SKUs sit only on draft
    -- or archived listings. Those keep their own figure -- it is the
    -- only one there is -- which is also why the dedupe still cannot
    -- double-count across listings.
    --
    -- A zero on the active listing wins over a non-zero duplicate on
    -- purpose. Zero sellable stock is the answer, not a reason to go
    -- looking for a bigger number elsewhere.
    SELECT master_sku, variant_sku,
           COALESCE(
             MAX(GREATEST(inv, 0)) FILTER (WHERE is_active),
             MAX(GREATEST(inv, 0))
           )                             AS units,
           MAX(size)                     AS size,
           bool_or(is_active)            AS is_active
    FROM product_variants
    GROUP BY master_sku, variant_sku
),
products_ctx AS (
    SELECT
      master_sku,
      -- The most-listed NON-BLANK productType, falling back to the
      -- product title. Was the SHORTEST product_type, which meant any
      -- listing with a blank one won outright and the SKU showed no
      -- name at all -- 6 of 102 SKUs. Shortest was never the point
      -- either; the main listing is the one most variants sit under.
      COALESCE(
        (SELECT pt FROM (
           SELECT product_type AS pt, COUNT(*) n
             FROM product_variants pv
            WHERE pv.master_sku = product_variants.master_sku
              AND btrim(COALESCE(pv.product_type, '')) <> ''
            GROUP BY product_type ORDER BY n DESC, length(product_type) LIMIT 1) x),
        MIN(product_title)
      )                                                         AS product_name,
      COUNT(DISTINCT product_type)                              AS product_type_count,
      COUNT(DISTINCT variant_sku)                               AS variant_count,
      COUNT(DISTINCT variant_sku) FILTER (WHERE inv > 0)        AS available_variant_count,
      -- Non-positive prices are not price points. The gift listing
      -- "🎁 Black Cotton Tote Bag" carries variant SDCTBBL at Rs 0
      -- beside the same SKU's real Rs 499, and it dragged that SKU's
      -- floor to zero.
      MIN(price) FILTER (WHERE price > 0)                       AS price_min,
      MAX(price) FILTER (WHERE price > 0)                       AS price_max
    FROM product_variants
    WHERE NOT is_price_test
    GROUP BY master_sku
),
stock_ctx AS (
    SELECT
      master_sku,
      SUM(units)                                    AS units_in_stock,
      COUNT(*)                                      AS variant_total_ct,
      COUNT(*) FILTER (WHERE units > 0)             AS variant_in_stock_ct,
      CASE WHEN COUNT(*) > 0
           THEN ROUND(100.0 * (COUNT(*) FILTER (WHERE units > 0))::numeric
                      / COUNT(*)::numeric, 1) END   AS variant_in_stock_rate,
      COUNT(DISTINCT size)                          AS size_total_ct,
      COUNT(DISTINCT size) FILTER (WHERE units > 0) AS size_in_stock_ct,
      CASE WHEN COUNT(DISTINCT size) > 0
           THEN ROUND(100.0 * (COUNT(DISTINCT size) FILTER (WHERE units > 0))::numeric
                      / COUNT(DISTINCT size)::numeric, 1) END AS size_in_stock_rate,
      bool_or(is_active)                            AS has_active_variant
    FROM variant_stock
    GROUP BY master_sku
),
stock_by_size_ctx AS (
    SELECT master_sku, jsonb_object_agg(size, units) AS stock_by_size
    FROM (
      SELECT master_sku, size, SUM(units)::int AS units
      FROM variant_stock
      WHERE size IS NOT NULL
      GROUP BY master_sku, size
    ) t
    GROUP BY master_sku
),
inv_window AS (
    SELECT DATE '__ANCHOR_DAY__' AS anchor_day
),
products_as_of AS (
    SELECT MAX(extracted_at) AS inventory_as_of
    FROM raw_dump_shopify WHERE object_type = 'products'
),
inv_slice AS MATERIALIZED (
    -- The 30 days are read FIRST, by day, and only then joined to the
    -- variants. Left to itself the planner walked every variant's whole
    -- history by SKU -- 8M rows on an 18GB table -- and the step timed
    -- out at 600s every night from 2026-11-26. Literal dates, because
    -- it cannot size the slice from a joined anchor.
    SELECT si.product_variant_sku, si.day, si.inventory_units_sold,
           si.ending_inventory_units, si.product_status
    FROM shopify_inventory si
    WHERE si.day >= DATE '__ANCHOR_DAY__' - 29
      AND si.day <= DATE '__ANCHOR_DAY__'
),
inv_daily AS (
    SELECT vs.master_sku,
           si.product_variant_sku                 AS variant_sku,
           si.day                                 AS day,
           COALESCE(si.inventory_units_sold, 0)   AS units_sold,
           COALESCE(si.ending_inventory_units, 0) AS ending_units,
           si.product_status                      AS product_status
    FROM inv_slice si
    JOIN variant_stock vs ON vs.variant_sku = si.product_variant_sku
),
inv_variant_day AS (
    SELECT master_sku, variant_sku, day,
           COALESCE(
             MAX(ending_units) FILTER (WHERE product_status = 'ACTIVE'),
             MAX(ending_units)
           ) AS ending_units
    FROM inv_daily
    GROUP BY master_sku, variant_sku, day
),
oos_depth AS (
    SELECT master_sku, MAX(oos_days)::int AS oos_days_30
    FROM (
        SELECT master_sku, variant_sku,
               COUNT(*) FILTER (WHERE ending_units <= 0) AS oos_days
        FROM inv_variant_day
        GROUP BY master_sku, variant_sku
    ) v
    GROUP BY master_sku
),
variant_units AS (
    -- shopify_inventory has a row per LISTING, and a variant's draft and
    -- archived listings repeat units its active listing already carries:
    -- summing them all put SMCP 23% above every order source. Active
    -- listings alone match the order data. A variant with no active
    -- listing in the window keeps what its other listings report, so a
    -- SKU that sold on an archived listing does not read as zero.
    SELECT master_sku, variant_sku,
           COALESCE(SUM(units_sold) FILTER (WHERE product_status = 'ACTIVE'),
                    SUM(units_sold)) AS units
    FROM inv_daily
    GROUP BY master_sku, variant_sku
),
velocity_ctx AS (
    SELECT
      master_sku,
      (SELECT SUM(u.units) FROM variant_units u
        WHERE u.master_sku = inv_daily.master_sku)                AS units_sold_30d,
      (SELECT SUM(u.units) FROM variant_units u
        WHERE u.master_sku = inv_daily.master_sku)::numeric / 30.0 AS avg_daily_units,
      COUNT(*)                                 AS variant_days,
      COUNT(*) FILTER (WHERE ending_units <= 0) AS oos_variant_days,
      CASE WHEN COUNT(*) > 0
           THEN ROUND(100.0 * (COUNT(*) FILTER (WHERE ending_units <= 0))::numeric
                      / COUNT(*)::numeric, 1) END AS oos_pct
    FROM inv_daily
    GROUP BY master_sku
)
INSERT INTO public.cpis_sku_context (
    master_sku, product_name, product_type_count, variant_count,
    available_variant_count, price_min, price_max,
    units_in_stock, variant_total_ct, variant_in_stock_ct, variant_in_stock_rate,
    size_total_ct, size_in_stock_ct, size_in_stock_rate, stock_by_size,
    units_sold_30d, avg_daily_units, variant_days, oos_variant_days, oos_pct,
    oos_days_30,
    inventory_as_of, velocity_anchor_day, is_live, has_active_variant, computed_at
)
SELECT
    sc.master_sku,
    pc.product_name, pc.product_type_count, pc.variant_count,
    pc.available_variant_count, pc.price_min, pc.price_max,
    sc.units_in_stock, sc.variant_total_ct, sc.variant_in_stock_ct, sc.variant_in_stock_rate,
    sc.size_total_ct, sc.size_in_stock_ct, sc.size_in_stock_rate, sbs.stock_by_size,
    vc.units_sold_30d, vc.avg_daily_units, vc.variant_days, vc.oos_variant_days, vc.oos_pct,
    od.oos_days_30,
    (SELECT inventory_as_of FROM products_as_of),
    (SELECT anchor_day FROM inv_window),
    -- is_live: on hand, still listed, or still selling. The third
    -- clause is what keeps a sold-out-but-trading SKU visible -- SDFAK
    -- and SDVSK carry zero stock on an archived listing yet moved 3 and
    -- 51 units in the last 30 days, and both are already in today's 74.
    --
    -- Deliberately NOT "appears anywhere in cpis_by_sku_daily": that is
    -- all-time, so it resurrected SDFLS/SDFWP/SDLWC -- archived, empty,
    -- and 1/0/0 units in 30 days -- purely because an ad drove an order
    -- for them once. Per-window visibility is the endpoint's job: it
    -- unions in whatever the SELECTED window attributes, so a 90d view
    -- still shows a SKU that only traded 60 days ago without a 30d view
    -- carrying it as a permanently dead row.
    (COALESCE(sc.units_in_stock, 0) > 0
     OR COALESCE(sc.has_active_variant, false)
     OR COALESCE(vc.units_sold_30d, 0) > 0) AS is_live,
    COALESCE(sc.has_active_variant, false) AS has_active_variant,
    now()
FROM stock_ctx sc
LEFT JOIN products_ctx       pc  USING (master_sku)
LEFT JOIN stock_by_size_ctx  sbs USING (master_sku)
LEFT JOIN velocity_ctx       vc  USING (master_sku)
LEFT JOIN oos_depth          od  USING (master_sku)
"""


def main() -> int:
    if not DSN:
        raise SystemExit("Set DATABASE_URL_SYNC (or DATABASE_URL) first.")
    t0 = time.time()
    conn = psycopg2.connect(DSN)
    try:
        with conn, conn.cursor() as cur:
            # The 30-day shopify_inventory join is the expensive half and
            # measured ~11s on live data; the DB default ceiling is 120s,
            # which is enough today but not with room to spare as the
            # table grows. SET LOCAL, not SET -- Supavisor pools in
            # transaction mode.
            cur.execute("SET LOCAL statement_timeout = '600s'")
            cur.execute("SET LOCAL work_mem = '64MB'")
            cur.execute(DDL)
            for statement in MIGRATIONS:
                cur.execute(statement)
            for statement in INDEXES:
                cur.execute(statement)
            # TRUNCATE + INSERT in ONE transaction: a failure rolls back
            # to the previous good snapshot rather than leaving the
            # dashboard with an empty SKU universe.
            cur.execute("TRUNCATE public.cpis_sku_context")
            cur.execute("SELECT MAX(day) FROM shopify_inventory")
            anchor = cur.fetchone()[0]
            cur.execute(REFRESH.replace("__ANCHOR_DAY__", anchor.isoformat()))
            written = cur.rowcount
            cur.execute("SELECT COUNT(*) FILTER (WHERE is_live), COUNT(*) "
                        "FROM public.cpis_sku_context")
            live, total = cur.fetchone()
        print(f"cpis_sku_context: {written} rows written "
              f"({live} live, {total - live} archived/empty) in {time.time() - t0:.1f}s")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
