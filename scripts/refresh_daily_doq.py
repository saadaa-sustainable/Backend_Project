"""Build public.daily_doq: one row per variant SKU, from Shopify alone.

WHAT IT HOLDS
-------------
The CURRENT reading for each variant SKU, e.g. SMCPBL_XL. The table is
replaced whole every night, so it never grows -- it has as many rows as
there are SKUs.

    units_sold      units ordered on as_of_date      shopify_orders line items
    inventory       closing stock on as_of_date      shopify_inventory
    doq_7/30/45/90  daily order quantity             units in window / in-stock days
    doh_7/30/45/90  days on hand                     inventory / doq

as_of_date is the last COMPLETE day (yesterday, IST): today's orders
are still arriving. No BigQuery and no MapleMonk anywhere in it;
bq_inventory_daily is only something to check these numbers against.

THE DOQ RULE
------------
The same one MapleMonk uses, recovered from its own columns:

    doq_N = units sold in the N days ending on as_of_date
            / days in those N on which the SKU was in stock

Dividing by in-stock days rather than N is the point: a size that sold
30 units and was out of stock for half the month sells 2 a day when it
is available, not 1. A SKU never in stock in the window has no DOQ
(NULL), which is not the same as a DOQ of zero.

ONE STOCK FIGURE PER SKU PER DAY
--------------------------------
shopify_inventory has a row per LISTING. The rule is the one
refresh_inventory_tracker.py settled on: the best listing tier (ACTIVE,
then DRAFT, then archived) and, within it, the median of the non-zero
quantities. The SKU grammar is that script's too.

Usage:
    ./.venv/bin/python scripts/refresh_daily_doq.py
    ./.venv/bin/python scripts/refresh_daily_doq.py --as-of 2026-10-20 --dry-run
"""
from __future__ import annotations

import argparse
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import psycopg2
import psycopg2.extras

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.dbq import connect  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
WINDOWS = (7, 30, 45, 90)

#: The creative columns of the CPIS section, per master SKU (see CREATIVE).
CREATIVE_METRICS = ("match_ads", "idle_video", "idle_graphic", "idle_influencer", "req_creatives_week")
CREATIVE_DDL = "".join(
    f"ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_{m}_{n}d integer;\n"
    for m in CREATIVE_METRICS for n in (7, 30, 45, 90)
) + "".join(
    f"ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_{c} integer;\n"
    for c in ("active_ads", "active_winner_ads"))


DDL = """
CREATE TABLE IF NOT EXISTS public.daily_doq (
    variant_sku     text PRIMARY KEY,
    master_sku      text NOT NULL,
    colour_sku      text NOT NULL,
    color_variant   text,
    size_variant    text,
    as_of_date      date NOT NULL,
    units_sold      integer NOT NULL DEFAULT 0,
    -- NULL when Shopify reported no stock row for the SKU on as_of_date.
    inventory       integer,
    in_stock        boolean NOT NULL DEFAULT false,
    units_30d       integer,
    units_45d       integer,
    units_90d       integer,
    instock_days_30 integer,
    instock_days_45 integer,
    instock_days_90 integer,
    doq_30          numeric,
    doq_45          numeric,
    doq_90          numeric,
    doh_30          numeric,
    doh_45          numeric,
    doh_90          numeric,
    refreshed_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_daily_doq_master ON public.daily_doq (master_sku);

-- The discontinue list, loaded by scripts/load_sku_discontinue.py. It
-- lives in its own table because daily_doq is replaced whole each night.
CREATE TABLE IF NOT EXISTS public.sku_discontinue (
    variant_code     text PRIMARY KEY,   -- a colour SKU, e.g. SDASPLI
    product_code     text NOT NULL,      -- its master SKU, e.g. SDASP
    discontinue_type text NOT NULL,      -- 'Product Discontinue' | 'Color Discontinue'
    reason           text,
    approved         boolean NOT NULL DEFAULT false,
    loaded_at        timestamptz NOT NULL DEFAULT now()
);
-- NULL discontinue_type = not discontinued. The DOQ is still computed for
-- a tagged SKU; the tag tells a reader to leave it out of planning.
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS discontinue_type text;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS discontinue_reason text;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS discontinue_approved boolean;
-- Meta ad spend of the MASTER SKU, repeated on each of its variants: ads
-- are matched to a product, never to a colour or size. Do not add it up
-- across a master's rows.
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_ad_spend_30d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_ad_spend_45d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_ad_spend_90d numeric;
-- The family a master SKU belongs to (NULL = no family, the master stands
-- alone) and the in-stock rate of that group, repeated on each variant:
-- variants in stock / variants with a stock reading on as_of_date.
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS belonging_family text;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS family_variants integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS family_variants_in_stock integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS family_instock_rate numeric;
-- MASTER SKU figures for scheduling, repeated on each of its variants.
-- Do not add them up across a master's rows.
--   master_orders        orders containing the product
--   master_units         units sold, all colours and sizes
--   master_doh           stock on hand / the summed DOQ of its variants
--   master_cost_per_unit ad spend / units the ads sold on last click: the
--                        CPIS section's Cost / Unit (NULL: the ads sold none)
--   master_sell_through  units sold / (units sold + stock on hand), 0..1
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_orders_30d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_orders_45d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_orders_90d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_units_30d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_units_45d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_units_90d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_doh_30d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_doh_45d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_doh_90d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_cost_per_unit_30d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_cost_per_unit_45d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_cost_per_unit_90d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_sell_through_30d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_sell_through_45d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_sell_through_90d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_inventory integer;
-- LAUNCH sell-through per master SKU, from BigQuery (see LAUNCH_STR): how
-- much of the stock received at launch sold in the first 7/15/30 days.
-- Not master_sell_through_*, which is the last N days against stock today.
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_launch_sales_7d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_launch_received_7d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_launch_str_7d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_launch_sales_15d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_launch_received_15d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_launch_str_15d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_launch_sales_30d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_launch_received_30d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_launch_str_30d numeric;
-- The 7-day window, added after the table existed: the same figures as
-- 30/45/90, per variant and per master SKU.
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS units_7d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS instock_days_7 integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS doq_7 numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS doh_7 numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_ad_spend_7d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_orders_7d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_units_7d integer;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_doh_7d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_cost_per_unit_7d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_sell_through_7d numeric;
-- Ad spend / orders the ads brought on last click: the CPIS section's Cost / Order.
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_cost_per_order_7d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_cost_per_order_30d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_cost_per_order_45d numeric;
ALTER TABLE public.daily_doq ADD COLUMN IF NOT EXISTS master_cost_per_order_90d numeric;
""" + CREATIVE_DDL

#: Master SKUs that are the same product under more than one code, from
#: the merchandising team. A master not listed here is its own family.
#: SDLP (linen blend) is deliberately NOT a Wide Leg Pant: other fabric.
FAMILIES = {
    "4-Way Stretchable Pant": ["SDTJ", "SDBTJ"],
    "Wide Leg Pant": ["SDWLP", "SDBWLP"],
}

#: The rate is taken over the family where there is one and over the
#: master SKU itself where there is not.
FAMILY = """
UPDATE public.daily_doq d SET belonging_family = f.family
  FROM (VALUES %s) AS f(master_sku, family)
 WHERE d.master_sku = f.master_sku;
UPDATE public.daily_doq d
   SET family_variants = g.n, family_variants_in_stock = g.i,
       family_instock_rate = ROUND(g.i::numeric / NULLIF(g.n, 0), 4)
  FROM (SELECT COALESCE(belonging_family, master_sku) AS grp,
               COUNT(*) FILTER (WHERE inventory IS NOT NULL) AS n,
               COUNT(*) FILTER (WHERE in_stock)              AS i
          FROM public.daily_doq GROUP BY 1) g
 WHERE COALESCE(d.belonging_family, d.master_sku) = g.grp;
""" % ", ".join(f"('{m}', '{fam}')" for fam, ms in FAMILIES.items() for m in ms)

#: Negative (oversold) stock counts as zero on hand.
MASTER = """
UPDATE public.daily_doq d
   SET master_inventory = m.inv,
       master_units_7d = m.u7, master_doh_7d = ROUND(m.inv / NULLIF(m.q7, 0), 1), master_sell_through_7d = ROUND(m.u7::numeric / NULLIF(m.u7 + GREATEST(m.inv, 0), 0), 4),
       master_units_30d = m.u30, master_doh_30d = ROUND(m.inv / NULLIF(m.q30, 0), 1), master_sell_through_30d = ROUND(m.u30::numeric / NULLIF(m.u30 + GREATEST(m.inv, 0), 0), 4),
       master_units_45d = m.u45, master_doh_45d = ROUND(m.inv / NULLIF(m.q45, 0), 1), master_sell_through_45d = ROUND(m.u45::numeric / NULLIF(m.u45 + GREATEST(m.inv, 0), 0), 4),
       master_units_90d = m.u90, master_doh_90d = ROUND(m.inv / NULLIF(m.q90, 0), 1), master_sell_through_90d = ROUND(m.u90::numeric / NULLIF(m.u90 + GREATEST(m.inv, 0), 0), 4)
  FROM (SELECT master_sku, SUM(GREATEST(COALESCE(inventory, 0), 0))::int AS inv, SUM(units_7d) AS u7, SUM(doq_7) AS q7, SUM(units_30d) AS u30, SUM(doq_30) AS q30, SUM(units_45d) AS u45, SUM(doq_45) AS q45, SUM(units_90d) AS u90, SUM(doq_90) AS q90
          FROM public.daily_doq GROUP BY master_sku) m
 WHERE d.master_sku = m.master_sku;
UPDATE public.daily_doq d SET master_orders_7d = o.o7, master_orders_30d = o.o30, master_orders_45d = o.o45, master_orders_90d = o.o90
  FROM (SELECT master_sku, COUNT(DISTINCT order_id) FILTER (WHERE day > a.as_of - 7) AS o7, COUNT(DISTINCT order_id) FILTER (WHERE day > a.as_of - 30) AS o30, COUNT(DISTINCT order_id) FILTER (WHERE day > a.as_of - 45) AS o45, COUNT(DISTINCT order_id) FILTER (WHERE day > a.as_of - 90) AS o90
          FROM (SELECT DISTINCT so.order_id,
                       (so.processed_at AT TIME ZONE 'Asia/Kolkata')::date AS day,
                       -- the SKU grammar of parse_sku(), in SQL
                       CASE WHEN length(g.garment) > 5
                            THEN left(g.garment, length(g.garment) - 2) ELSE g.garment END AS master_sku
                  FROM public.shopify_orders so
                  CROSS JOIN (SELECT MAX(as_of_date) AS as_of FROM public.daily_doq) a,
                       LATERAL jsonb_array_elements(so.line_items->'edges') edge,
                       LATERAL (SELECT split_part(split_part(edge->'node'->>'sku', '_', 1), '-', 1)) g(garment)
                 WHERE so.processed_at >= ((a.as_of - 89)::timestamp AT TIME ZONE 'Asia/Kolkata')
                   AND so.processed_at <  ((a.as_of + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
                   AND COALESCE(so.financial_status, '') <> 'VOIDED'
                   AND jsonb_typeof(so.line_items->'edges') = 'array') x
          CROSS JOIN (SELECT MAX(as_of_date) AS as_of FROM public.daily_doq) a
         GROUP BY master_sku) o
 WHERE d.master_sku = o.master_sku;
""" 

#: The one figure here that Shopify cannot give: stock RECEIVED at launch.
#: MapleMonk's STR_Test_Table has a row per variant per launch per window
#: (selected_days 7/15/30); a master SKU's rate is the total over all of
#: them -- sales / (closing stock + sales) -- not a mean of variant rates.
BQ_STR_TABLE = "saadaa-wh.MAPLEMONK.STR_Test_Table"
LAUNCH_STR = f"""
SELECT CATEGORY AS master_sku, selected_days,
       CAST(SUM(total_sales) AS INT64) AS sales,
       CAST(SUM(closing_inventory + total_sales) AS INT64) AS received
  FROM `{BQ_STR_TABLE}`
 WHERE selected_days IN (7, 15, 30) AND CATEGORY IS NOT NULL
 GROUP BY 1, 2
"""


def fetch_launch_str() -> list[tuple]:
    """(master_sku, sales_7, received_7, str_7, ... _15, ... _30), one per master."""
    from google.cloud import bigquery  # noqa: PLC0415 -- only this step needs it

    by: dict[str, dict[int, tuple]] = defaultdict(dict)
    for r in bigquery.Client(project=BQ_STR_TABLE.split(".")[0]).query(LAUNCH_STR).result():
        rate = round(r.sales / r.received, 4) if r.received else None
        by[r.master_sku][r.selected_days] = (r.sales, r.received, rate)
    return [(m, *(v for n in (7, 15, 30) for v in w.get(n, (None, None, None))))
            for m, w in by.items()]


LAUNCH_STR_UPDATE = """
UPDATE public.daily_doq d SET %s
  FROM (VALUES %%s) AS v(master_sku, %s)
 WHERE d.master_sku = v.master_sku
""" % (", ".join(f"master_launch_{c}_{n}d = v.{c}{n}" for n in (7, 15, 30) for c in ("sales", "received", "str")),
       ", ".join(f"{c}{n}" for n in (7, 15, 30) for c in ("sales", "received", "str")))

#: The spend and Cost / Unit CPIS shows for the same dates, from the same
#: table (cpis_by_sku_daily): spend / last-click units, not / all units sold.
#: NULL = CPIS matched no ad to the master SKU.
SPEND = """
UPDATE public.daily_doq d
   SET master_ad_spend_7d = s.s7, master_cost_per_unit_7d = s.c7,
       master_cost_per_order_7d = s.o7, master_cost_per_order_30d = s.o30, master_cost_per_order_45d = s.o45, master_cost_per_order_90d = s.o90,
       master_ad_spend_30d = s.s30, master_ad_spend_45d = s.s45, master_ad_spend_90d = s.s90,
       master_cost_per_unit_30d = s.c30, master_cost_per_unit_45d = s.c45, master_cost_per_unit_90d = s.c90
  FROM (SELECT c.master_sku,
               ROUND(SUM(c.ad_spend) FILTER (WHERE c.day > a.as_of - 7)) AS s7,
               ROUND(SUM(c.ad_spend) FILTER (WHERE c.day > a.as_of - 30)) AS s30,
               ROUND(SUM(c.ad_spend) FILTER (WHERE c.day > a.as_of - 45)) AS s45,
               ROUND(SUM(c.ad_spend))                                     AS s90,
               ROUND(SUM(c.ad_spend) FILTER (WHERE c.day > a.as_of - 7) / NULLIF(SUM(c.attributed_units) FILTER (WHERE c.day > a.as_of - 7), 0), 2) AS c7,
               ROUND(SUM(c.ad_spend) FILTER (WHERE c.day > a.as_of - 30) / NULLIF(SUM(c.attributed_units) FILTER (WHERE c.day > a.as_of - 30), 0), 2) AS c30,
               ROUND(SUM(c.ad_spend) FILTER (WHERE c.day > a.as_of - 45) / NULLIF(SUM(c.attributed_units) FILTER (WHERE c.day > a.as_of - 45), 0), 2) AS c45,
               ROUND(SUM(c.ad_spend) / NULLIF(SUM(c.attributed_units), 0), 2) AS c90,
               ROUND(SUM(c.ad_spend) FILTER (WHERE c.day > a.as_of - 7) / NULLIF(SUM(c.attributed_orders) FILTER (WHERE c.day > a.as_of - 7), 0), 2) AS o7,
               ROUND(SUM(c.ad_spend) FILTER (WHERE c.day > a.as_of - 30) / NULLIF(SUM(c.attributed_orders) FILTER (WHERE c.day > a.as_of - 30), 0), 2) AS o30,
               ROUND(SUM(c.ad_spend) FILTER (WHERE c.day > a.as_of - 45) / NULLIF(SUM(c.attributed_orders) FILTER (WHERE c.day > a.as_of - 45), 0), 2) AS o45,
               ROUND(SUM(c.ad_spend) / NULLIF(SUM(c.attributed_orders), 0), 2) AS o90
          FROM public.cpis_by_sku_daily c
          CROSS JOIN (SELECT MAX(as_of_date) AS as_of FROM public.daily_doq) a
         WHERE c.day > a.as_of - 90 AND c.day <= a.as_of
         GROUP BY c.master_sku) s
 WHERE d.master_sku = s.master_sku;
"""

#: The creative columns the CPIS section shows per master SKU, with the
#: same rules as /cpis-utm (app/api/routers/analytics.py), for windows
#: ending on as_of_date:
#:   match_ads          ads whose id is on the SKU's UTM-attributed orders
#:                      in the window (cpis_sku_ad_daily) -- "Match Ads (id)".
#:   active_ads         ads named for the SKU that are ACTIVE now.
#:   active_winner_ads  those of them categorised Winner / Incremental Winner.
#:   idle_video/graphic/influencer
#:                      assets that have run in an ad named for the SKU but
#:                      whose ads spent nothing in the window.
#:   req_creatives_week 1 per Rs 1L of weekly spend on ads named for the SKU.
#: An ad is "named for" a SKU by the endpoint's name_match rule: the code
#: bounded by non-alphanumerics with an optional 0-2 letter colour code,
#: longest SKU of a nested family only. Active counts are as of the run,
#: not windowed. SKUs CPIS does not know (cpis_sku_context) stay NULL.
_CW = (7, 30, 45, 90)
CREATIVE = """
WITH a AS (SELECT MAX(as_of_date) AS as_of FROM public.daily_doq),
iw AS (
  SELECT i.ad_id, %(iw)s
    FROM public.insights_daily_by_ad i CROSS JOIN a
   WHERE i.day > a.as_of - 90 AND i.day <= a.as_of
   GROUP BY i.ad_id
),
name_cand AS (
  SELECT s.master_sku, al.ad_id
    FROM public.cpis_sku_context s
    JOIN public.ad_lifecycle al
      ON al.ad_name ~* ('(^|[^A-Za-z0-9])' || s.master_sku || '[A-Z]?[A-Z]?([^A-Za-z0-9]|$)')
),
name_match AS (
  SELECT c.master_sku, c.ad_id
    FROM name_cand c
   WHERE NOT EXISTS (SELECT 1 FROM name_cand o
                      WHERE o.ad_id = c.ad_id
                        AND length(o.master_sku) > length(c.master_sku)
                        AND position(c.master_sku in o.master_sku) > 0)
),
name_ads AS (
  SELECT nm.master_sku,
         COUNT(DISTINCT al.ad_id) FILTER (WHERE al.ad_effective_status = 'ACTIVE') AS active_ads,
         COUNT(DISTINCT al.ad_id) FILTER (WHERE al.ad_effective_status = 'ACTIVE'
                                            AND al.category IN ('Winner', 'Incremental Winner')) AS active_winner_ads,
         %(name_spend)s
    FROM name_match nm
    JOIN public.ad_lifecycle al ON al.ad_id = nm.ad_id
    LEFT JOIN iw ON iw.ad_id = al.ad_id
   GROUP BY nm.master_sku
),
utm AS (
  SELECT u.master_sku, %(utm)s
    FROM public.cpis_sku_ad_daily u CROSS JOIN a
   WHERE u.day > a.as_of - 90 AND u.day <= a.as_of
   GROUP BY u.master_sku
),
asset_media AS (
  SELECT asset_id AS aid, 'video'::text AS media FROM public.content_asset_register WHERE asset_id IS NOT NULL
  UNION ALL
  SELECT requisition_id, 'video' FROM public.content_iterated_register WHERE requisition_id IS NOT NULL
  UNION ALL
  SELECT requisition_id, 'graphic' FROM public.content_graphic_register WHERE requisition_id IS NOT NULL
  UNION ALL
  SELECT post_id, 'influencer' FROM public.content_influencer_posts WHERE post_id IS NOT NULL
),
asset_spend AS (
  SELECT am.aid, am.media, %(asset_spend)s
    FROM asset_media am
    JOIN public.ad_asset_map map ON map.asset_id = am.aid
    LEFT JOIN iw ON iw.ad_id = map.ad_id
   GROUP BY am.aid, am.media
),
asset_sku AS (
  SELECT DISTINCT am.aid, am.media, nm.master_sku
    FROM asset_media am
    JOIN public.ad_asset_map map ON map.asset_id = am.aid
    JOIN name_match nm ON nm.ad_id = map.ad_id
),
idle AS (
  SELECT sk.master_sku, %(idle)s
    FROM asset_sku sk
    JOIN asset_spend w ON w.aid = sk.aid AND w.media = sk.media
   GROUP BY sk.master_sku
)
SELECT s.master_sku,
       COALESCE(na.active_ads, 0)::int AS master_active_ads,
       COALESCE(na.active_winner_ads, 0)::int AS master_active_winner_ads,
       %(out)s
  FROM public.cpis_sku_context s
  LEFT JOIN name_ads na USING (master_sku)
  LEFT JOIN utm USING (master_sku)
  LEFT JOIN idle USING (master_sku)
""" % {
    "iw": ", ".join(f"COALESCE(SUM(i.spend) FILTER (WHERE i.day > a.as_of - {n}), 0) AS s{n}" for n in _CW),
    "name_spend": ", ".join(f"COALESCE(SUM(iw.s{n}), 0) AS spend{n}" for n in _CW),
    "utm": ", ".join(f"COUNT(DISTINCT u.ad_id) FILTER (WHERE u.day > a.as_of - {n}) AS ads{n}" for n in _CW),
    "asset_spend": ", ".join(f"COALESCE(SUM(iw.s{n}), 0) AS s{n}" for n in _CW),
    "idle": ", ".join(f"COUNT(*) FILTER (WHERE sk.media = '{m}' AND w.s{n} = 0) AS {m}{n}"
                      for m in ("video", "graphic", "influencer") for n in _CW),
    "out": ",\n       ".join(
        f"NULLIF(utm.ads{n}, 0)::int AS master_match_ads_{n}d, "
        + ", ".join(f"COALESCE(idle.{m}{n}, 0)::int AS master_idle_{m}_{n}d" for m in ("video", "graphic", "influencer"))
        + f", GREATEST(FLOOR(COALESCE(na.spend{n}, 0) * 7.0 / {n} / 100000.0), 0)::int AS master_req_creatives_week_{n}d"
        for n in _CW),
}
CREATIVE_COLS = ["master_active_ads", "master_active_winner_ads",
                 *[f"master_{m}_{n}d" for n in _CW for m in CREATIVE_METRICS]]
CREATIVE_UPDATE = "UPDATE public.daily_doq d SET %s FROM (%s) c WHERE d.master_sku = c.master_sku" % (
    ", ".join(f"{c} = c.{c}" for c in CREATIVE_COLS), CREATIVE)


#: A discontinued PRODUCT tags every colour and size of its master SKU,
#: listed or not; a discontinued COLOUR tags that colour's sizes only.
#: The product tag wins where both apply.
TAG = """
UPDATE public.daily_doq SET discontinue_type = NULL, discontinue_reason = NULL, discontinue_approved = NULL
 WHERE discontinue_type IS NOT NULL;
UPDATE public.daily_doq d
   SET discontinue_type = p.discontinue_type, discontinue_reason = p.reason, discontinue_approved = p.approved
  FROM (SELECT DISTINCT ON (product_code) product_code, discontinue_type, reason, approved
          FROM public.sku_discontinue WHERE discontinue_type = 'Product Discontinue'
         ORDER BY product_code, approved DESC, variant_code) p
 WHERE d.master_sku = p.product_code;
UPDATE public.daily_doq d
   SET discontinue_type = c.discontinue_type, discontinue_reason = c.reason, discontinue_approved = c.approved
  FROM public.sku_discontinue c
 WHERE c.discontinue_type = 'Color Discontinue' AND d.colour_sku = c.variant_code AND d.discontinue_type IS NULL;
"""
COLUMNS = ["variant_sku", "master_sku", "colour_sku", "color_variant", "size_variant",
           "as_of_date", "units_sold", "inventory", "in_stock",
           *[f"units_{n}d" for n in WINDOWS], *[f"instock_days_{n}" for n in WINDOWS],
           *[f"doq_{n}" for n in WINDOWS], *[f"doh_{n}" for n in WINDOWS]]

STOCK = """
WITH ranked AS (
    SELECT day, product_variant_sku AS variant_sku, ending_inventory_units AS units,
           CASE product_status WHEN 'ACTIVE' THEN 0 WHEN 'DRAFT' THEN 1 ELSE 2 END AS tier,
           min(CASE product_status WHEN 'ACTIVE' THEN 0 WHEN 'DRAFT' THEN 1 ELSE 2 END)
               OVER (PARTITION BY product_variant_sku, day) AS best_tier
      FROM public.shopify_inventory
     WHERE day BETWEEN %(lo)s AND %(hi)s
)
SELECT variant_sku, day,
       COALESCE(percentile_cont(0.5) WITHIN GROUP (ORDER BY units)
                    FILTER (WHERE units <> 0), 0)::int
  FROM ranked
 WHERE tier = best_tier AND variant_sku IS NOT NULL
 GROUP BY variant_sku, day
"""

SALES = """
SELECT edge->'node'->>'sku', (so.processed_at AT TIME ZONE 'Asia/Kolkata')::date,
       SUM(COALESCE((edge->'node'->>'quantity')::int, 0))::int
  FROM public.shopify_orders so,
       LATERAL jsonb_array_elements(so.line_items->'edges') edge
 WHERE so.processed_at >= (%(lo)s::date::timestamp AT TIME ZONE 'Asia/Kolkata')
   AND so.processed_at <  ((%(hi)s::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
   -- Same cancellation rule as CPIS (refresh_cpis_by_sku_daily.py).
   AND COALESCE(so.financial_status, '') <> 'VOIDED'
   AND jsonb_typeof(so.line_items->'edges') = 'array'
   AND edge->'node'->>'sku' IS NOT NULL
 GROUP BY 1, 2
"""


def parse_sku(sku: str) -> tuple[str, str, str | None, str | None] | None:
    """SMCPBL_XL -> (SMCP, SMCPBL, BL, XL). None when the grammar cannot read it."""
    if not sku.startswith(("SD", "SM", "SU", "WC")) or "_" not in sku:
        return None
    colour_sku, _, size = sku.partition("_")
    garment = colour_sku.split("-")[0]
    if len(garment) < 5:
        return None
    if len(garment) > 5:
        return garment[:-2], colour_sku, garment[-2:], size or None
    return garment, colour_sku, None, size or None


def fetch(sql: str, params: dict, attempts: int = 4) -> list[tuple]:
    """One read on a fresh connection: the Supabase pooler drops long sessions."""
    for i in range(attempts):
        try:
            with connect(statement_timeout="300s") as conn, conn.cursor() as cur:
                cur.execute(sql, params)
                return cur.fetchall()
        except (psycopg2.OperationalError, psycopg2.InterfaceError) as exc:
            if i == attempts - 1:
                raise
            print(f"    connection lost ({exc.__class__.__name__}); retry {i + 1}", flush=True)
            time.sleep(2 ** i)
    return []


def build(as_of: date) -> list[tuple]:
    lo = as_of - timedelta(days=max(WINDOWS) - 1)
    stock: dict[str, dict[date, int]] = defaultdict(dict)
    a = lo
    while a <= as_of:  # 15-day reads: a 90-day scan in one statement is ~1M rows
        b = min(a + timedelta(days=14), as_of)
        for sku, day, units in fetch(STOCK, {"lo": a, "hi": b}):
            stock[sku][day] = units
        print(f"stock  {a} .. {b}", flush=True)
        a = b + timedelta(days=1)
    sales: dict[str, dict[date, int]] = defaultdict(dict)
    for sku, day, units in fetch(SALES, {"lo": lo, "hi": as_of}):
        sales[sku][day] = units

    out = []
    for sku in sorted(set(stock) | set(sales)):
        parsed = parse_sku(sku)
        if not parsed:
            continue
        inventory = stock[sku].get(as_of)
        units, instock, doq, doh = [], [], [], []
        for n in WINDOWS:
            start = as_of - timedelta(days=n - 1)
            u = sum(v for d, v in sales[sku].items() if d >= start)
            s = sum(1 for d, v in stock[sku].items() if d >= start and v > 0)
            q = round(u / s, 2) if s else None
            units.append(u); instock.append(s); doq.append(q)
            doh.append(round(inventory * s / u, 1) if inventory is not None and u else None)
        out.append((sku, *parsed, as_of, sales[sku].get(as_of, 0), inventory,
                    bool(inventory and inventory > 0), *units, *instock, *doq, *doh))
    return out


def main() -> int:
    assert parse_sku("SMCPBL_XL") == ("SMCP", "SMCPBL", "BL", "XL")
    assert parse_sku("WCFLKBL-CPWH_M") == ("WCFLK", "WCFLKBL-CPWH", "BL", "M")
    members = [m for ms in FAMILIES.values() for m in ms]
    assert len(members) == len(set(members)), "a master SKU sits in two families"
    assert parse_sku("GIFTCARD") is None and parse_sku("SMC_M") is None

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--as-of", type=date.fromisoformat,
                    help="day to compute for, YYYY-MM-DD. Default: yesterday (IST).")
    ap.add_argument("--dry-run", action="store_true", help="compute and print, write nothing.")
    args = ap.parse_args()
    as_of = args.as_of or datetime.now(IST).date() - timedelta(days=1)

    # Read BigQuery BEFORE the table is emptied. If it cannot be read the
    # table is still rebuilt, with the launch columns NULL, and the run
    # ends non-zero so the nightly shows the step as failed.
    try:
        launch = fetch_launch_str()
        print(f"{len(launch)} master skus with a launch sell-through", flush=True)
    except Exception as exc:  # noqa: BLE001 -- any BigQuery/auth failure
        launch = None
        print(f"launch sell-through NOT loaded: {exc.__class__.__name__}: {str(exc)[:200]}", flush=True)

    rows = build(as_of)
    print(f"{len(rows):,} skus as of {as_of}", flush=True)
    # An empty result is a failed read, not an empty catalogue: keep yesterday's table.
    assert len(rows) > 1000, f"only {len(rows)} skus -- refusing to replace the table"
    if args.dry_run:
        for r in rows[:5]:
            print(dict(zip(COLUMNS, r)))
        return 0
    with connect(autocommit=False) as conn, conn.cursor() as cur:
        cur.execute(DDL)
        cur.execute("TRUNCATE public.daily_doq")
        psycopg2.extras.execute_values(
            cur, f"INSERT INTO public.daily_doq ({', '.join(COLUMNS)}) VALUES %s", rows,
            page_size=1000)
        cur.execute(TAG)
        cur.execute(SPEND)
        cur.execute(CREATIVE_UPDATE)
        cur.execute(FAMILY)
        cur.execute(MASTER)
        if launch:
            psycopg2.extras.execute_values(
                cur, LAUNCH_STR_UPDATE, launch,
                template="(%s, %s::int, %s::int, %s::numeric, %s::int, %s::int, %s::numeric, "
                         "%s::int, %s::int, %s::numeric)")
        conn.commit()
    return 0 if launch else 1


if __name__ == "__main__":
    raise SystemExit(main())
