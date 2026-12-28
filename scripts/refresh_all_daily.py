"""refresh_all_daily.py -- Backend_Project daily orchestrator.

Runs the whole ingest + silver chain in dependency-correct order, wraps
each step in the cron_log helper, and returns a non-zero exit code if
any critical step failed so GitHub Actions marks the run red.

Called by .github/workflows/daily-refresh.yml at 05:00 IST daily.
Also runnable manually:

    ./.venv/Scripts/python.exe scripts/refresh_all_daily.py
    ./.venv/Scripts/python.exe scripts/refresh_all_daily.py --skip-meta
    ./.venv/Scripts/python.exe scripts/refresh_all_daily.py --only-silver
    ./.venv/Scripts/python.exe scripts/refresh_all_daily.py --only-shopify
    ./.venv/Scripts/python.exe scripts/refresh_all_daily.py --only-shopify-silver

Phase layout mirrors CTD's _refresh_all_dashboard_data.py:

  PHASE 1 -- INGEST (external APIs, throttle-heavy, sequential)
     ingest_last_15_days.py                 Meta ads insights bronze
     fetch_ad_product_insights.py           Meta DPA product_id breakdown
     ingest_instagram_chronological.py      IG posts bronze
     ingest_shopify.py                      Shopify products/orders/customers bronze

  PHASE 2 -- SILVER (DB-only, depends on Phase 1)
     refresh_raw_dump_meta_daily.py         bronze meta -> daily flatten
     refresh_insights_daily_by_ad.py        dedup + range-expand -> ad x day
     refresh_shopify_silver.py              shopify bronze -> silver
     refresh_master_sku_inventory.py        BQ inventory -> master_sku silver
     refresh_master_sku_returns.py          BQ returns -> master_sku silver
     refresh_cpis_by_sku_daily.py           daily CPIS aggregate
     refresh_cpis_utm.py                    windowed CPIS (7/30/90d)
     refresh_cpis_sku_ad_daily.py           (day, sku, ad) for /cpis-utm
     refresh_snapshot_views.py              meta_direct_* founder snapshots
     refresh_ad_product_daily.py            DPA product silver
     refresh_ad_media.py                    ad-media joined silver

Wall time: ~35-60 min depending on Meta throttle.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import os
import pathlib
import sys
from dotenv import load_dotenv

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env", override=False)  # override=False so GH secrets win

# Every step below is spawned as a subprocess and inherits this, which
# is the point: the async steps share app/database/session.py with the
# API, and its 150s asyncpg command_timeout exists to stop a stalled
# Supavisor connection hanging an HTTP request forever. A rebuild is not
# an HTTP request -- it raises the server's statement_timeout on purpose
# and holds single INSERTs open for many minutes. On 2026-10-15, the
# first nightly to run with that ceiling in place, silver_shopify was
# killed at 233.6s by the client rather than the server, taking
# silver_shopify_attribution and gold_ad_performance down with it.
#
# 0 = no client-side cap; the database's own statement_timeout, which
# each script sets for itself, stays the only limit. setdefault so an
# operator can still pin a value on the command line.
os.environ.setdefault("DB_COMMAND_TIMEOUT_S", "0")

from utils.cron_log import CronRun  # noqa: E402

PY = sys.executable

# ----------------------------------------------------------------------
# Shopify ingest tuning -- shared by the daily run AND --only-shopify
# ----------------------------------------------------------------------
#
# A bare `ingest_shopify.py` walks ALL ten object types over full
# history: customers 984k, sessions 1.37M, inventory 1.28M, orders 347k
# and the rest -- ~4.8M bronze rows. It cannot finish in 1800s, and it
# didn't: measured 2026-09-04, raw_dump_shopify 'products' was 8 days
# stale (newest 2026-08-27) while cron_run_log showed
# shopify_daily = "timeout after 1800s" on EVERY recent run. The daily
# refresh has therefore not updated Shopify data since 27 August.
#
# So the daily step is scoped and re-timed, not just the manual one --
# an unscoped daily run is exactly what was failing.
SHOPIFY_INGEST_TIMEOUT_S = 5400

#: Fetch and save core dashboard sources before the large inventory and
#: fulfillment datasets. On October 16, Shopify returned sessions but
#: the 90-minute ingestion limit expired while saving results; sessions
#: were last and the dashboard stayed on October 14. The ingest now
#: persists each completed source before starting the next one.
#: What the nightly fetches from Shopify.
#:
#: Was "products,inventory,orders" -- which is why every ShopifyQL dataset
#: sat 21 days stale (bronze `sales`, `discounts`, `fulfillments` and
#: `customer_analytics` all stopped at 2026-08-27 while `orders` stayed
#: current). Nothing was broken; they simply were not being asked for.
#:
#: `sales` and `customer_analytics` are what the customer-acquisition
#: reporting reads -- new vs returning split, first-time vs returning
#: revenue, units per order. `fulfillments` and `discounts` are added for
#: the same reason: they are ShopifyQL tables this project already
#: flattens into silver, so leaving them out of the nightly just means
#: they rot.
DEFAULT_SHOPIFY_OBJECT_TYPES = (
    # `sales_daily` is the store's own customer-acquisition report at day
    # grain -- one query for the whole range, and the only source of the
    # distinct-customer counts and net_items_sold, which cannot be
    # derived from `sales` (see ingest_shopify.py's SALES_DAILY_*).
    # `sessions` was MISSING from this list, which is why
    # public.shopify_sessions stopped at 2026-08-27 while orders stayed
    # current -- the nightly never asked for it. The last pull was a
    # manual one on 2026-09-02. It is the only source of
    # added_to_cart_rate and sessions_with_cart_additions; nothing else
    # in the warehouse records a cart addition, because a cart is not an
    # order and the Admin API has no cart object.
    "products,orders,sessions,sales_daily,sales,customer_analytics,discounts,inventory,fulfillments"
)

#: --incremental makes orders/customers/products resume from the newest
#: row already in bronze (minus a 1-day overlap) on updated_at, instead
#: of re-walking full history every run. Without it, run #7 (2026-09-04)
#: spent 1079s on a ~347k-order full walk and returned ZERO rows before
#: failing. Falls back to a full walk automatically when bronze is empty
#: or the watermark can't be read, so a fresh database still backfills.
#: --ql-days 7, not the 30-day default.
#:
#: The six ShopifyQL tables have no incremental mode: every run
#: re-fetches and re-writes the whole window. At 30 days that is
#: ~240k session rows alone, re-pulled nightly to capture maybe two
#: days of revision, and the WRITE is what overruns -- run #74 spent
#: 1,404s fetching and the remaining ~4,000s writing before the 5,400s
#: cap killed it.
#:
#: `sessions` is last in the object list, so the cap landed on it: on
#: 2026-10-16 the day 14 Oct held 8,871 sessions against ~60,000 on
#: every neighbouring day, because it had last been extracted at 03:09
#: ON the 14th -- three hours of that day -- and no later run got far
#: enough down the list to replace it. Revenue/session and conversion
#: rate on the dashboard both spiked that day off the short
#: denominator.
#:
#: Seven days still covers Shopify's own revision of recent figures
#: and cuts the ShopifyQL work roughly fourfold. A deeper repair is a
#: one-off: --object-types sessions --date-start/--date-end.
SHOPIFY_INGEST_CMD = [
    "scripts/ingest_shopify.py",
    "--object-types", DEFAULT_SHOPIFY_OBJECT_TYPES,
    "--incremental",
    "--ql-days", "7",
]

# (label, [script + args], timeout_seconds). Ordered by dependency.
PHASE_INGEST = [
    # TWO insights fetches, because two consumers need two grains.
    #
    #   daily (time_increment=1, ad level)  -> insights_daily_by_ad, which
    #       reads raw_payload directly and dedups on (ad_id, date_start).
    #       This is the historical behaviour; unchanged.
    #
    #   daily (time_increment=1, adset + campaign) -> the entity daily
    #       tables. Added 2026-09-24: without it those tables were built
    #       by dividing a 15-day total across 15 days.
    #
    #   lifetime (all_days, all three levels) -> ad_insights /
    #       adset_insights / campaign_insights, whose primary key is the
    #       bare entity id. Feeding those from the daily fetch produces
    #       15 rows per entity and fails outright: confirmed live,
    #       `duplicate key value violates unique constraint
    #       campaign_insights_pkey`.
    #
    # Only the lifetime fetch tags parent_ids->>'level', which is what
    # the silver flatten selects on -- see _build_rows in the ingest.
    # Until 2026-09-15 the ingest hardcoded level=ad and never tagged
    # level at all, so campaign_insights / adset_insights sat at 488 and
    # 1,171 rows against 523 campaigns and 3,126 adsets.
    # Current-state rosters (campaigns / adsets / ads). NOT time-windowed,
    # so it is not part of either insights fetch -- and deliberately its
    # own step rather than `--include-roster` bolted onto one of them:
    # the roster pull is what tripped Meta's app-level rate limiter on
    # this script's first trial run, and as a separate step a throttle
    # there costs the roster, not the night's insights.
    #
    # Nothing in this pipeline fetched entities before (2026-09-16).
    # Bronze's newest `ad` row was 2026-09-04 and meta_ads' newest ad was
    # 2026-08-24, so the ad universe the order-attribution cascade runs
    # against was three weeks behind -- see scripts/refresh_meta_entities.py
    # for what that cost in unattributed orders.
    # Campaigns and ad sets only: paging all ~27k ads trips Meta's
    # ads-management rate limit (80004, an hour's backoff) and never
    # finished inside this step. The ads that matter are refreshed by id
    # in meta_ads_recent, same Bronze shape, so thumbnails are unaffected.
    ("meta_roster",           ["scripts/ingest_last_15_days.py",
                               "--roster-only", "--skip-ad-roster"],        600),
    ("meta_ads_recent",       ["scripts/fetch_ads_by_id.py", "--recent"],   1200),
    ("meta_insights_15d",     ["scripts/ingest_last_15_days.py",
                               "--levels", "ad"],                           2700),
    # DAILY rows for adset and campaign. Without this they were fetched
    # only at all_days, so their "daily" table was the 15-day total
    # divided by 15 -- refresh_insights_daily_by_entity used to spread
    # any multi-day Bronze row evenly across its days.
    #
    # It no longer does: that builder now keeps only rows where
    # date_start = date_stop, because the pro-rating was inventing spend
    # on days that already had a real daily row (campaign grain ran
    # +4.37% and adset +7.65% over Meta's own account total). Which
    # makes THIS step load-bearing rather than merely an improvement --
    # drop the `--time-increment 1` below and the adset and campaign
    # tables go empty, not coarse.
    #
    # The damage was real: 132 of 268 ad sets carried byte-identical
    # spend on 22 and 23 Sep because both days were one sixteenth of the
    # same block, and NCP_ASC-7DC+1DEV_CP_Jan2025 read Rs 75,062 for
    # 17-23 Sep against Meta's Rs 74,401. With true daily rows it reads
    # Rs 74,401.61 -- 61 paise out over a week.
    #
    # chunk-days 1 because the size of each request is what makes this
    # endpoint fail, not the number of them: ad-level daily over a
    # 15-day span returns HTTP 500 error_code 1. Ad set and campaign are
    # far lighter (3.4k and 575 entities against ~20k ads) and a
    # one-day chunk returns in about two seconds per account.
    ("meta_insights_daily_entity",
                              ["scripts/ingest_last_15_days.py",
                               "--levels", "adset,campaign",
                               "--time-increment", "1",
                               "--chunk-days", "1"],                        2700),
    ("meta_insights_lifetime",["scripts/ingest_last_15_days.py",
                               "--levels", "campaign,adset,ad",
                               "--time-increment", "all_days"],             2700),
    # De-duplicated unique reach. Cannot be derived from the daily rows
    # above at any later stage: reach counts people, and summing days
    # counts a person once per day they saw the ad -- measured at 2.55x
    # the truth over a 15-day window. --anchors keeps this to the ~8
    # as-of dates the UI's date presets can ask for.
    #
    # The skip is now SETTLE-AWARE, which was a correctness fix: see
    # _existing_windows in the fetcher. Meta keeps revising a cumulative
    # window while its last day is still accruing, so a snapshot
    # measured ON its own as-of date is provisional -- up to 24% off.
    # It stops moving the moment that day closes, and is then exact
    # forever (verified at +1, +2, +7, +30 and +90 days: 0.00%).
    #
    # Skipping every stored row, as this used to, therefore froze the
    # provisional ones: incremental reach subtracted a figure measured
    # weeks ago from one measured last night, and the 7-day columns read
    # ~14% high. Re-measuring all 8 anchors would fix it at 3x the
    # requests; re-measuring only the provisional ones fixes it for the
    # cost of the newest one or two, which is what this now does.
    ("meta_reach_cumulative", ["scripts/fetch_reach_cumulative.py",
                               "--anchors",
                               "--levels", "ad,adset,campaign"],            3600),
    # EXACT-WINDOW unique reach, which --anchors above does not fetch:
    # the two flags are mutually exclusive, and they collect different
    # shapes of row. --anchors stores cumulative snapshots [epoch, as_of],
    # feeding Prev / Latest / Incr. Reach. --preset-windows stores one row
    # per (since, until) pair, feeding the Rolling 3/7/14/28D reach
    # columns in the Ads Analyse roll-up.
    #
    # This step is NOT optional for those columns to work. They match on
    # an exact (epoch_date, as_of_date) pair against windows anchored on
    # the last date in the daily insights table, so the day after this
    # stops running every one of them reads blank -- there is no nearest
    # -snapshot fallback, deliberately, because a window of the wrong
    # length is not a worse answer, it is a different quantity.
    #
    # adset and campaign only. The roll-up is the only reader, and at ad
    # level 33 windows would be ~900 requests against a token whose
    # hourly budget is small. Measured 2026-09-30: 120s for both levels.
    ("meta_reach_windows",    ["scripts/fetch_reach_cumulative.py",
                               "--preset-windows",
                               "--levels", "adset,campaign"],               1800),
    ("meta_dpa_products",     ["scripts/fetch_ad_product_insights.py"],     1800),
    # --resume-from-db: a fresh runner has no checkpoint file, and without
    # it every night restarted from the oldest post and timed out.
    ("instagram_posts",       ["scripts/ingest_instagram_chronological.py",
                               "--resume-from-db"],                         1800),
    ("shopify_daily",         SHOPIFY_INGEST_CMD,        SHOPIFY_INGEST_TIMEOUT_S),
    # REMOVED 2026-10-16, by request: BigQuery inventory.
    #
    #   ("bq_inventory",     ["scripts/fetch_bq_inventory_daily.py"],   900),
    #   ("silver_inventory", ["scripts/refresh_master_sku_inventory.py"], 600),
    #
    # Shopify is the inventory source this dashboard uses. The CPIS
    # stock, price, DoQ and in-stock columns read raw_dump_shopify and
    # the shopify_inventory silver table through cpis_sku_context, and
    # none of that touches BigQuery.
    #
    # What the pull cost for that: 14.1M source rows scanned in
    # BigQuery, streamed into a 1,085,000-row / 245 MB Postgres table,
    # every night, on a 1 GB Micro instance -- for one rendered column.
    #
    # What it fed: public.bq_inventory_daily -> master_sku_inventory_current
    # -> twelve mm_* fields on /cpis, of which the UI rendered exactly
    # one, mm_oos_days_30 (the OOS-days cell), frozen at as_of_date
    # 2026-10-01 from the moment the pull was dropped.
    #
    # 2026-10-16: that cell was re-sourced from shopify_inventory and now
    # comes off cpis_sku_context.oos_days_30, built in the cpis_sku_context
    # step below. Same derivation MapleMonk used -- per variant, days with
    # no sellable stock in the trailing 30; per master, the MAX -- so the
    # column means what it always did, minus the BigQuery round trip. The
    # frozen mm_* fields stay on the API for now; nothing renders them.
    # The three creative-asset registers (video / influencer / graphics).
    # Ingest, not silver: two are other Supabase projects and one is a
    # Google Sheet, so this is an external-API pull like every other step
    # in this phase. Feeds ad_asset_map in PHASE_SILVER below.
    ("asset_sources",         ["scripts/ingest_asset_sources.py",
                               "--source", "all"],                          900),
    # GA4. Neither of these has ever been in the nightly, which is why
    # ga4_daily_landing sat five days stale and ga4_order_attribution
    # four on 2026-10-16 while everything around them was current.
    #
    # Both need Google credentials, so they will fail in CI until
    # GOOGLE_CREDS_JSON is set -- the same blocker silver_returns has.
    # Listed anyway: a step that fails loudly every night is a standing
    # reminder, where a step nobody wrote down is invisible.
    #
    # ga4_landing feeds the Landing Page Analysis GA4 columns.
    ("ga4_landing",           ["scripts/fetch_ga4_daily.py", "--days", "10",
                               "--property", "383126449"], 1200),  # same property as fetch_ga4_arpu.py
    # ga4_attribution feeds the last-click order/revenue columns. The
    # 90-day session lookback makes this the expensive one -- ~91 GiB
    # scanned, about $0.56 a run -- so it takes a short order window.
    ("ga4_attribution",       ["scripts/fetch_ga4_order_attribution.py",
                               "--days", "5"],                              1800),
    # ARPU by day and by window, split by device. Cheap: six small
    # Data API calls, no BigQuery.
    ("ga4_arpu",              ["scripts/fetch_ga4_arpu.py", "--days", "35"],  900),
    # Google Ads spend, per campaign per day. The ONLY non-Meta spend in
    # the warehouse, and the reason blended MER can be stated honestly:
    # Google was 9.1% of the 30 days to 2026-10-19 (Rs 11.6L against
    # Meta's Rs 1.16Cr), so revenue over Meta spend alone reads 3.97x
    # where the blended figure is 3.61x.
    #
    # Reads a MapleMonk BigQuery table that Airbyte refreshes daily.
    # Unrelated to the bq_inventory pull dropped above: that scanned
    # 14.1M rows nightly for one column, this reads four columns of a
    # 1.8 MB table -- 0.001 GiB a run, free in practice. 35 days because
    # Google restates recent days as conversions land.
    ("google_ads_spend",      ["scripts/fetch_google_ads_spend.py",
                               "--days", "35"],                              900),
    # The third spend channel, and the only one with no feed. A flat
    # placeholder, so it has to be EXTENDED rather than fetched: without
    # this the table simply stops on the day somebody last seeded it and
    # every ratio that divides by blended spend starts reading high
    # again. Found 11 days stale on 2026-10-30, which had Blended MER
    # understating spend by about Rs 3.3L.
    #
    # Safe to run every night: the upsert only ever overwrites a row
    # that is itself an estimate, so a real figure landing for a day is
    # never undone by the placeholder.
    ("kwikchat_spend",        ["scripts/seed_kwikchat_spend.py"],            300),
    # Returns, from Return Prime -- the only measure of them anywhere,
    # since they are settled outside Shopify. The hourly job re-reads a
    # week; this re-reads sixty days, because a request filed weeks ago
    # can still move from approved to inspected or be rejected, and a
    # rejected request has to come back out of the P&L.
    ("return_prime",          ["scripts/fetch_return_prime.py",
                               "--days", "60"],                              900),
    # The hourly tracker's past days, read again as the orders stand
    # today. The hourly job only writes the current day, so an order
    # cancelled or tagged returned later stayed in its hour's revenue:
    # re-reading 30 days on 2026-12-23 took 7.5 per cent off revenue,
    # which is how much MER had been overstated. Measured at 17 minutes.
    ("hourly_tracker_settle", ["scripts/fetch_hourly_tracker.py",
                               "--days", "30"],                             2700),
    # The SAME table, from Google's own API, and it runs AFTER MapleMonk
    # on purpose: the API is the authority and must have the last word.
    #
    # Spend is not why. Checked day by day on 2026-10-21, MapleMonk's
    # spend is exact -- Rs 18,220,448 against Rs 18,220,323 over 430
    # days. CONVERSIONS are why. Google keeps attributing for about a
    # week after the fact, and MapleMonk's copy freezes whatever had
    # landed when it synced: Rs 39,332 short over 30 days, every rupee
    # of it inside the last eight days. Re-reading a trailing window
    # from the API lets those days settle. It is also a day fresher.
    #
    # MapleMonk is NOT redundant. It reaches back to 2025-08-18 and
    # needs no Google Ads credential, so it is the fallback: its upsert
    # declines to overwrite an API row until that row is three days
    # stale, at which point a dead API feed degrades to MapleMonk rather
    # than freezing the table.
    ("google_ads_api",        ["scripts/fetch_google_ads_api.py",
                               "--days", "35"],                              900),
    # BRONZE for the Google roster: raw_dump_google_ads, the counterpart
    # of raw_dump_meta's campaign/adset/ad rows. Three GAQL queries, ~806
    # rows a run, no fee. Silver is a separate step --
    # `silver_google_entities` in PHASE_SILVER -- exactly as
    # raw_dump_meta is promoted by `silver_meta_entities`.
    ("google_ads_entities",   ["scripts/fetch_google_ads_entities.py"],      600),
]

PHASE_SILVER = [
    ("silver_raw_dump_meta",  ["scripts/refresh_raw_dump_meta_daily.py"],   1200),
    # meta_campaigns / meta_adsets / meta_ads. Registry-only job number
    # three, and the one that silently cost the most -- the Last Click
    # UTM cascade builds its ad universe from meta_ads, so a stale
    # meta_ads means orders whose utm_content names a real, known ad get
    # written down as `unmatched`. Measured against the legacy dashboard
    # on 2026-09-16: 2,797 orders / Rs 33.3L in a single 30-day window.
    # Must precede ad_lifecycle (reads meta_ads for ad_name/status) and
    # silver_shopify (re-derives the whole attribution table each run).
    ("silver_meta_entities",  ["scripts/refresh_meta_entities.py"],          900),
    # google_campaigns / google_ad_groups / google_ads from
    # raw_dump_google_ads. Same ordering constraint as the Meta step
    # above and for the same reason: silver_shopify_attribution
    # re-derives every order against whatever roster exists at that
    # moment, and its Google pass reads google_ads / google_campaigns.
    #
    # Reading Silver rather than calling the Google Ads API live during
    # the rebuild is the whole point -- the nightly runs in CI, where no
    # refresh token exists, and the live-API version silently degraded
    # to campaign-level matching there. Bronze is append-only, so Silver
    # also keeps naming campaigns and ads that GAQL has since aged out.
    ("silver_google_entities", ["scripts/refresh_google_entities.py"],       600),
    # 900 -> 2400 (2026-09-21). The rebuild takes 1372-1514s measured, so
    # a 900s budget killed it EVERY night: the table sat frozen at
    # 2026-09-17 -- the date of the last manual run -- while Bronze had
    # data through the 20th, and every Creative Testing window past that
    # date silently read zeros.
    #
    # Build into a temporary stage, then publish changed rows in place.
    # Readers remain available and dependent views retain the live table's
    # identity. The earlier rename-swap stranded views on the old table.
    ("silver_insights_daily", ["scripts/refresh_insights_daily_by_ad.py"],  2400),
    # Adset/campaign daily grain. Feeds the Ads Analyse rollup's Meta
    # metrics and its rolling 3/7/14/28-day columns, both of which are
    # windowed -- without this they fall back to adset_insights, which
    # holds one arbitrary fetched window per entity and put 21.5L of
    # conversion value beside a true 3.07 Cr.
    ("silver_insights_entity", ["scripts/refresh_insights_daily_by_entity.py"], 1800),
    # ad_lifecycle was NEVER in this pipeline. It was registered only as
    # a FlattenJob in app/services/silver/registry.py, so the in-process
    # scheduler was the only thing that refreshed it -- and that
    # scheduler does not run in production. Measured 2026-09-05: the
    # table's newest lifecycle_refreshed_at was 2026-08-25, eleven days
    # stale, while insights_daily_by_ad beside it was six hours old.
    # Every Winner/Discarded verdict on the Ads Analyse dashboard was
    # being read off eleven-day-old metrics. Runs after
    # silver_insights_daily because both read ad_insights and this one
    # is the heavier of the two.
    # Mirrors the authoritative per-ad metrics into
    # public.ad_metrics_external. MUST run before ad_lifecycle, which
    # overlays from it -- reversed, the overlay would apply yesterday's
    # mirror. No-ops with a clear message when no source is configured.
    # --since-days 120: the source's daily rollup only holds ~90 days,
    # so nothing older moves between nightly runs. Mirroring from
    # 2025-01-01 every night would re-upsert 456,604 rows to rewrite a
    # few thousand. Deep history is a one-off:
    #   python scripts/sync_ad_metrics_external.py --since 2025-01-01
    # ad_insights / adset_insights / campaign_insights. Another job that
    # lived only in the FlattenJob registry, so nothing in production ever
    # ran it. MUST precede ad_lifecycle, which reads ad_insights.
    ("silver_insights_tables",["scripts/refresh_insights_tables.py"],        1800),
    ("ad_metrics_sync",       ["scripts/sync_ad_metrics_external.py",
                               "--since-days", "120"],                    1200),
    ("ad_lifecycle",          ["scripts/refresh_ad_lifecycle.py"],          1200),
    # Historical tagging: the day-14 category and the 50k-impressions
    # crossing date. Must run AFTER both of the above -- it reads
    # ad_created_time from ad_lifecycle and the daily grain from
    # insights_daily_by_ad, and a stale either side would date the
    # milestones wrong.
    ("ad_history_milestones", ["scripts/refresh_ad_history_milestones.py"],  900),
    # ad_id -> content-workflow asset code. Reads ad_lifecycle (for the ad
    # universe + ad_name) and the three mirrored content registers, so it
    # must follow ad_lifecycle. Persists what /ads-analyse used to compute
    # inline on every request; also the input the Untested Assets view
    # needs to stop calling an asset untested purely because the register's
    # own ad_id column was never written back.
    # Re-spellings of register ids that ad names write differently
    # ('ITE_Feb19' for 'ITE-Feb-19'). Writes ad_asset_recovered, which
    # the map unions in at its lowest priority, so it MUST run first.
    # Every id it emits was checked to exist in a register -- it widens
    # how an asset can be reached, never what assets exist.
    ("asset_id_recovery",     ["scripts/recover_asset_ids.py"],              600),
    ("ad_asset_map",          ["scripts/refresh_ad_asset_map.py"],           600),
    # Each asset's de-duplicated reach, one Meta call per asset that is
    # still running. Needs the map above. Asset Analysis falls back to
    # the summed reach for any asset this did not measure.
    ("asset_reach",           ["scripts/fetch_asset_reach.py"],             1800),
    # 900 -> 3600 (2026-09-04). refresh_shopify_silver.py TRUNCATEs and
    # re-INSERTs all EIGHT silver tables from ~4.9M bronze rows every
    # run -- sessions 1.37M, inventory 1.38M, customers 984k, orders
    # 347k -- each needing a DISTINCT ON sort. Run #8 raised the
    # Postgres statement_timeout (the 120s DB ceiling that killed it at
    # 183s) only to hit THIS budget instead: "timeout after 900s" with
    # the log stopped at "[1/2] refresh_shopify_tables". The work is
    # genuinely bigger than 15 minutes; capping it lower just moves the
    # failure.
    # Ad rename history, mirrored from the legacy Meta_ads_data project.
    # MUST run before silver_shopify, which re-derives the whole
    # attribution table: the cascade's `edit_name_match` step resolves
    # `utm_content` against names an ad USED to have, and a stale mirror
    # silently narrows that step rather than failing.
    ("ad_edit_log",           ["scripts/ingest_ad_edit_log.py"],             900),
    # Separate budgets: on Oct 3 flattening used 25 minutes of a shared
    # hour, then attribution was killed before publishing its new rows.
    ("silver_shopify",        ["scripts/refresh_shopify_silver.py", "--skip-attribution"], 3600),
    ("silver_shopify_attribution", ["scripts/refresh_shopify_silver.py", "--only-attribution"], 3600),
    # Gold: the table Ads Analyse reads. Fifth registry-only job --
    # registered in app/services/silver/registry.py and wired to nothing,
    # so it had not refreshed in ten days while ad_lifecycle beside it
    # was current. Runs AFTER silver_shopify because it joins Meta
    # metrics to Shopify-attributed revenue; earlier just rebuilds
    # yesterday's answer.
    ("gold_ad_performance",   ["scripts/refresh_ad_performance_summary.py"], 1200),
    # Must run AFTER silver_shopify: it reads raw_dump_shopify products
    # and the shopify_inventory silver table, and precomputes the
    # per-SKU stock/price/velocity context the CPIS endpoint used to
    # rebuild inline on every request (~11s of the page load). If this
    # step is skipped the dashboard does not break -- it serves the
    # PREVIOUS snapshot -- but Units in Stock and the in-stock rates
    # stop moving, which looks exactly like a failed ingest. 600s is
    # ~50x the measured 12s.
    ("cpis_sku_context",      ["scripts/refresh_cpis_sku_context.py"],       600),
    ("silver_returns",        ["scripts/refresh_master_sku_returns.py"],     900),
    # New vs repeat customer flag per order. Depends only on
    # shopify_orders, so it sits before anything that reads it;
    # the Ads Analyse new/repeat columns join it per ad.
    ("order_customer_type",   ["scripts/refresh_order_customer_type.py"],   900),
    # Which product each ad sells, from its name: asset, product code,
    # manual tag. Needs ad_asset_map and the SKU catalogue above; both
    # CPIS refreshes below place spend by it.
    ("ad_product_map",        ["scripts/refresh_ad_product_map.py"],         600),
    ("silver_cpis_daily",     ["scripts/refresh_cpis_by_sku_daily.py"],      900),
    # One row per variant SKU: units sold, stock, DOQ and DOH over
    # 30/45/90 days. Shopify only -- shopify_orders and shopify_inventory,
    # both flattened by silver_shopify above. Replaced whole each night,
    # so it does not grow. Measured 6m45s (90 days of shopify_inventory).
    # It also reads the launch sell-through per master SKU from BigQuery
    # (MAPLEMONK.STR_Test_Table), through GOOGLE_APPLICATION_CREDENTIALS.
    # If that read fails the table is still rebuilt and the step fails.
    # After silver_cpis_daily: its ad spend and cost per unit are read from
    # cpis_by_sku_daily, and must be tonight's, not last night's.
    ("daily_doq",             ["scripts/refresh_daily_doq.py"],             1800),
    # Master SKU figures from daily_doq into the content project's
    # ad_pipeline table, one row per product_coverage product. Needs
    # ASSET_REGISTER_REST_URL and ASSET_REGISTER_SERVICE_KEY.
    ("ad_pipeline_sync",      ["scripts/sync_ad_pipeline.py"],               300),
    # (day, master_sku, ad_id) for /cpis-utm. Must run after the
    # Shopify ingest: the endpoint reads this instead of exploding
    # line_items per request, so a stale table silently drops the
    # newest orders from every SKU row.
    ("silver_cpis_sku_ad",    ["scripts/refresh_cpis_sku_ad_daily.py"],      900),
    ("silver_cpis_utm",       ["scripts/refresh_cpis_utm.py"],              1200),
    # Daily revenue-share allocation, independent of Equal / Order. Rebuild
    # after both Meta and Shopify; API presets/custom dates use this same grain.
    ("cpis_value_weighted",   ["scripts/refresh_cpis_value_weighted.py"],   1200),
    # cpis_by_sku -- the table /cpis serves. Fourth instance of the
    # registry-only bug: it had a FlattenJob entry and no pipeline step,
    # so only the in-process scheduler (off on Render) could run it.
    # Measured 2026-10-22 its computed_at was 2026-08-28, 55 days stale,
    # while ad_lifecycle (03:30 that morning) and shopify_inventory
    # (through 2026-10-20) were both current.
    #
    # Last of the CPIS steps because it reads ad_lifecycle and
    # shopify_inventory, and cheap -- ~300 rows, one TRUNCATE + insert.
    #
    # NOTE: this table CORRELATES ads to SKUs by substring on the ad
    # name, so refreshing it makes its numbers current, not correct --
    # see docs/cpis-attribution.md section D for the Rs 4.36 Cr
    # nested-substring collision it still contains.
    ("silver_cpis_by_sku",    ["scripts/refresh_cpis_by_sku.py"],            600),
    ("silver_ad_product",     ["scripts/refresh_ad_product_daily.py"],       600),
    ("silver_ad_media",       ["scripts/refresh_ad_media.py"],               900),
    # Gold: three landing-page tables (sessions_daily / analysis_30d /
    # ad_breakdown_30d). Was left OUT of the daily chain until 2026-09-14
    # -- the FlattenJob for it was only fired by the in-process scheduler,
    # which is disabled on Render (SCHEDULER_ENABLED=false), so
    # analysis_30d had been frozen on the 2026-08-28 window since then
    # and the Landing Page Analysis tab was serving a fixed 30d snapshot
    # that ended two weeks in the past.
    ("landing_page_gold",     ["scripts/refresh_landing_page_gold.py"],      900),
    # The SKU -> page map behind the price-impact Google Sheet: which
    # product page carries which master SKU, and which collections each
    # one sits in. A Shopify GraphQL walk over ~1,200 products, about
    # 30s, no BigQuery -- so it is unaffected by the GOOGLE_CREDS_JSON
    # gap that currently fails ga4_landing and ga4_attribution.
    #
    # It needs refreshing because it is a SNAPSHOT, not a view: a
    # product moving between collections, or a new launch, silently
    # stops matching until this runs again. Everything else the sheet
    # reads is a view over tables this pipeline already rebuilds.
    # Maps the ad NAMES and third-party tokens GA4 leaves in utm_content
    # back to real ad ids where that is unambiguous, so the First Click
    # ad grain stops splitting one creative across a token row and an id
    # row. Must follow ad_lifecycle (the name source) and the insights
    # rebuild (the spend tie-break). A view, so this is cheap.
    ("ad_token_resolution",   ["scripts/refresh_ad_token_resolution.py"],    300),
    ("sku_page_map",          ["scripts/fetch_product_collection_map.py"],   600),
    # Rebuilds the price-impact views on top of it. Cheap -- CREATE OR
    # REPLACE VIEW only, no scan -- but it has to follow sku_page_map so
    # a column added to one is present in the other on the same run.
    ("sku_price_impact",      ["scripts/refresh_sku_price_impact.py",
                               "--views-only"],                             300),
    # LAST on purpose. The meta_direct_* snapshots are materialized
    # views feeding a founder-facing Google Sheet, so they must be
    # rebuilt only once Meta insights, Shopify and the attribution
    # rebuild have all landed. Run earlier and the sheet shows
    # yesterday's numbers under today's window.
    #
    # REFRESH ... CONCURRENTLY, so a sheet pulling mid-refresh is never
    # locked out. ~30s for all four.
    ("snapshot_views",        ["scripts/refresh_snapshot_views.py"],         900),
]


#: The Shopify-only path (--only-shopify), in dependency order. Listed
#: BY LABEL and resolved against PHASE_INGEST/PHASE_SILVER above rather
#: than redefined here, so a script path or timeout can never diverge
#: between the daily run and the manual Shopify refresh.
#:
#: The two CPIS steps are included because the dashboard's attribution
#: columns read the PRE-COMPUTED cpis_by_sku_utm / cpis_by_sku_daily
#: tables. (The inventory columns -- units in stock, in-stock rates, DoQ,
#: DOH, OOS -- read raw_dump_shopify and shopify_inventory live at query
#: time via public.cpis_sku_context, so those are current the moment
#: cpis_sku_context finishes -- which is why that step is part of the
#: SILVER group here, not the CPIS group: --skip-cpis must NOT skip it,
#: or a manual refresh would pull fresh stock into bronze and leave the
#: dashboard showing the previous snapshot.) Pass --skip-cpis to stop
#: after silver when you only care about inventory.
SHOPIFY_INGEST_STEPS = ["shopify_daily"]
#: The fetch phase runs as parallel lanes: each external API waits on its
#: own source, so one queue spent ~2 of the run's 4 hours idle behind the
#: slowest. Steps sharing the Meta token stay in ONE lane, in order, so they
#: never compete for its rate budget. The Shopify flatten reads no Meta
#: table, so it starts as soon as the Shopify fetch lands.
SHOPIFY_LANE = ["shopify_daily", "silver_shopify"]


def _lane_of(label: str) -> int:
    if label.startswith("meta_") or label == "instagram_posts":
        return 0
    return 1 if label in SHOPIFY_LANE else 2
SHOPIFY_SILVER_STEPS = ["silver_shopify", "silver_shopify_attribution", "cpis_sku_context"]
SHOPIFY_CPIS_STEPS = ["silver_cpis_daily", "silver_cpis_utm", "cpis_value_weighted", "silver_cpis_by_sku"]


def _steps_by_label(labels: list[str]) -> list[tuple[str, list[str], int]]:
    """Resolve step labels against the canonical phase lists.

    Raises on an unknown label rather than skipping it: a rename in
    PHASE_INGEST/PHASE_SILVER should break loudly here, not quietly
    produce a refresh that silently missed a step.
    """
    catalog = {label: (label, cmd, timeout)
               for label, cmd, timeout in PHASE_INGEST + PHASE_SILVER}
    missing = [label for label in labels if label not in catalog]
    if missing:
        raise SystemExit(
            f"Unknown step label(s) {missing}. Valid: {sorted(catalog)}. "
            "A step was probably renamed in PHASE_INGEST/PHASE_SILVER "
            "without updating the SHOPIFY_*_STEPS lists."
        )
    return [catalog[label] for label in labels]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-meta", action="store_true",
                    help="skip Phase 1 (use when Meta token is throttled)")
    ap.add_argument("--only-silver", action="store_true",
                    help="only Phase 2 (silver rebuild from existing bronze)")
    ap.add_argument("--only-shopify", action="store_true",
                    help="only the Shopify chain: ingest -> silver -> CPIS "
                         "aggregates. For refreshing store data (inventory, "
                         "prices, orders) without waiting on Meta.")
    ap.add_argument("--only-shopify-silver", action="store_true",
                    help="rebuild Shopify silver, attribution and CPIS from "
                         "existing bronze without fetching external sources")
    ap.add_argument("--shopify-object-types", default=DEFAULT_SHOPIFY_OBJECT_TYPES,
                    help="With --only-shopify, the object types to fetch "
                         f"(default: {DEFAULT_SHOPIFY_OBJECT_TYPES}). Pass a "
                         "comma-separated list, or 'all' for every type.")
    ap.add_argument("--skip-cpis", action="store_true",
                    help="with --only-shopify, stop after the silver rebuild "
                         "and skip the CPIS aggregates.")
    ap.add_argument("--force-silver", action="store_true",
                    help="rebuild EVERY Shopify silver table, even ones whose "
                         "bronze has not moved since the last run. Needed after "
                         "editing the flatten SQL in "
                         "app/services/silver/shopify_flatten.py -- the skip "
                         "check watches bronze, so a code-only change looks "
                         "like 'nothing to do'.")
    args = ap.parse_args()

    if (args.only_shopify or args.only_shopify_silver) and (args.skip_meta or args.only_silver):
        raise SystemExit(
            "Shopify-only modes cannot be combined with --skip-meta/--only-silver: "
            "they select different, overlapping step sets. Pick one."
        )
    if args.only_shopify and args.only_shopify_silver:
        raise SystemExit("Choose --only-shopify or --only-shopify-silver, not both.")
    if args.skip_cpis and not (args.only_shopify or args.only_shopify_silver):
        raise SystemExit("--skip-cpis only applies to a Shopify-only mode.")

    steps: list[tuple[str, list[str], int]] = []
    if args.only_shopify or args.only_shopify_silver:
        labels = ([] if args.only_shopify_silver else SHOPIFY_INGEST_STEPS) + SHOPIFY_SILVER_STEPS
        if not args.skip_cpis:
            labels += SHOPIFY_CPIS_STEPS
        steps = _steps_by_label(labels)
    else:
        if not (args.skip_meta or args.only_silver):
            steps += PHASE_INGEST
        steps += PHASE_SILVER

    # Apply the --shopify-object-types override to WHICHEVER path was
    # selected. The daily run now carries the scoped command by default
    # (see SHOPIFY_INGEST_CMD), so this only rewrites it when the caller
    # asked for something different -- and it rewrites it for the daily
    # run too, not just --only-shopify, so `--shopify-object-types all`
    # means the same thing everywhere.
    if args.shopify_object_types != DEFAULT_SHOPIFY_OBJECT_TYPES:
        scoped = ([] if args.shopify_object_types.strip().lower() == "all"
                  else ["--object-types", args.shopify_object_types])
        steps = [
            (label,
             [SHOPIFY_INGEST_CMD[0], *scoped, "--incremental"]
             if label in SHOPIFY_INGEST_STEPS else cmd,
             timeout)
            for label, cmd, timeout in steps
        ]

    # --force-silver is the escape hatch for the one thing the silver
    # freshness check cannot see. refresh_shopify_tables() skips a table
    # whose bronze extracted_at has not advanced, which is right for a
    # data refresh and wrong the first time NEW flatten SQL ships: bronze
    # is untouched, so every table would be skipped and the new columns
    # would never appear. Rewritten here rather than baked into
    # PHASE_SILVER so the default stays the cheap path.
    if args.force_silver:
        steps = [
            (label, [*cmd, "--force"] if label == "silver_shopify" else cmd, timeout)
            for label, cmd, timeout in steps
        ]

    with CronRun(project="backend_project") as run:
        def run_one(name: str, cmd: list[str], timeout: int) -> None:
            with run.step(name, timeout=timeout) as step:
                if name == "cpis_value_weighted":
                    failed_sources = [source for source in (
                        "silver_shopify", "silver_insights_daily", "silver_insights_entity",
                        "ad_lifecycle", "silver_cpis_utm", "cpis_sku_context",
                    ) if source in run.steps and run.steps[source]["status"] != "ok"]
                    if failed_sources:
                        step.skip(f"{', '.join(failed_sources)} did not finish; preserving CPIS")
                        return
                dependency = {
                    "silver_shopify_attribution": "silver_shopify",
                    "gold_ad_performance": "silver_shopify_attribution",
                }.get(name)
                if dependency in run.steps and run.steps[dependency]["status"] != "ok":
                    step.skip(f"{dependency} did not finish; preserving the previous derived table")
                    return
                # Prepend the interpreter so the workflow doesn't need to
                # know each script's shebang; also lets us pin the venv.
                full_cmd = [PY, str(ROOT / cmd[0]), *cmd[1:]]
                step.run(full_cmd, cwd=str(ROOT))

        fetch = {label for label, _, _ in PHASE_INGEST} | {"silver_shopify"}
        if any(label in fetch and label not in SHOPIFY_LANE for label, _, _ in steps):
            lanes: list[list] = [[], [], []]
            for st in steps:
                if st[0] in fetch:
                    lanes[_lane_of(st[0])].append(st)
            with ThreadPoolExecutor(len(lanes)) as pool:
                list(pool.map(lambda lane: [run_one(*st) for st in lane], lanes))
            steps = [st for st in steps if st[0] not in fetch]
        for st in steps:
            run_one(*st)

    # Exit red if ANY step failed so GitHub marks the run failed and
    # sends a notification. Partial success still fails the job.
    return 0 if run.steps and all(s["status"] == "ok" for s in run.steps.values()) else 1


if __name__ == "__main__":
    # Keep encoding changes out of imports used by orchestration tests.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    except AttributeError:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
