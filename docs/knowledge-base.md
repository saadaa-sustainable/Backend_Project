# Dashboard knowledge base

A working guide to the SAADAA analytics dashboard for someone new to it: what you need, how it works, how its tables are built, how to use it, and a reference for every section.

---

## Contents

1. [Start here](#1-start-here)
2. [What you need](#2-what-you-need)
3. [How the dashboard works](#3-how-the-dashboard-works)
4. [How the tables are made](#4-how-the-tables-are-made)
5. [Using the dashboard](#5-using-the-dashboard)
6. [Section by section](#6-section-by-section)
7. [Daily and weekly routine](#7-daily-and-weekly-routine)
8. [When something looks wrong](#8-when-something-looks-wrong)
9. [Glossary](#9-glossary)
10. [Other pages](#10-other-pages)

Sections in part 6:

| Group | Sections |
| --- | --- |
| Overview | [Hourly Tracker](#hourly-tracker) · [Hourly Landing Pages](#hourly-landing-pages) · [Landing Pages by Ads](#landing-pages-by-ads) · [Dashboard](#dashboard) · [Monthly Report](#monthly-report) · [Live P&L](#live-p-l) · [Comparative Analysis](#comparative-analysis) · [Blended MER](#blended-mer) |
| Creative | [Creative Testing](#creative-testing) · [Asset Analysis](#asset-analysis) · [Untested Assets](#untested-assets) · [Campaign Tracker](#campaign-tracker) · [Instagram](#instagram) |
| Attribution | [Last Click UTM](#last-click-utm) · [First Click](#first-click) · [Customer Journey](#customer-journey) · [Landing Page Analysis](#landing-page-analysis) |
| Product | [Ads Analyse](#ads-analyse) · [CPIS](#cpis) · [CPIS v2](#cpis-v2) · [Meta Hypothesis](#meta-hypothesis) |
| Explore | [Shopify Analytics](#shopify-analytics) · [Shopify Explorer](#shopify-explorer) · [Meta Explorer](#meta-explorer) |

---

## 1. Start here

### What the dashboard is

The dashboard is one website that answers marketing and product questions from one database. It joins what the ad platforms say was spent with what the store says was sold, so the team can see what each ad, creative, landing page and product earned.

It has 24 sections in five groups. Each section answers one question.

| Group | The question it answers | Mostly used by |
| --- | --- | --- |
| Overview | How is today and this month going? | Growth, management |
| Creative | Which creatives work, and what is waiting to be tested? | Creative and performance marketing teams |
| Attribution | Which ad or channel brought each order? | Performance marketing |
| Product | What does each ad and each product cost and earn? | Growth, performance marketing |
| Explore | Any other cut of Shopify or Meta data | Anyone |

### The picture in five lines

1. Every night, and every hour for the live sections, scheduled jobs fetch new data from Meta, Shopify, Google, GA4 and a few smaller sources.
2. The fetched data is stored exactly as received, in **raw** tables.
3. Build scripts turn raw data into **cleaned** tables (one tidy row per order, ad, day), then into **report-ready** tables shaped for a section.
4. When you open a section, the page asks the backend a question; the backend runs a query on those tables and returns the answer.
5. The answer is kept in memory until the next refresh, so the second person to ask gets it at once.

### What to read next

- To get set up, read part 2.
- To understand where a number comes from, read parts 3 and 4.
- To use the dashboard on your first day, read part 5.
- To look up one section, use part 6.

## 2. What you need

### To use the dashboard

| You need | Why |
| --- | --- |
| The dashboard's web address | It has no login of its own. Treat the address as confidential. |
| A modern browser | Chrome is what it is tested on. |
| The live tracker's address, and a Google account on its allowed list | For the separate Hourly Tracker site. |
| An assistant access key (optional) | To ask questions in plain language from the Assistant page or from Claude. Issued by the dashboard owner. |

### To run and maintain it

| You need | Why |
| --- | --- |
| GitHub access to the organisation, with write access to `Backend_Project` and `Live_Tracker_Dashboard` | The code, the scheduled jobs and their stored secrets live here. |
| Render access | Hosts the backend, the dashboard and the tracker site. |
| Supabase access to the project's database | To inspect tables and watch load. |
| Meta Business access to the ad accounts | To verify spend and renew the access token. |
| Shopify admin access | To verify orders and stock. |
| Google access: Google Ads, the GA4 property and the BigQuery project | Google spend, first-click attribution and landing page sessions. |
| Access to DAM and CreatorHub | The creative registers the Creative group depends on. |
| Return Prime and Kwikchat console access | Returns, and the monthly Kwikchat spend file. |
| The secure credentials sheet | The settings file and token files for a local setup. Never put these in the repo; it is public. |

### On your computer

| You need | Used for |
| --- | --- |
| Python 3.12 | The backend and every script |
| Node 20 | The dashboard |
| Git and the GitHub command-line tool | Code and releases |
| The project's settings file (`.env`) and the token files in `secrets/` | Connecting to the database and the sources |

### First-time setup

1. Clone `Backend_Project` and open the folder.
2. Create the Python environment: `python3.12 -m venv .venv`, then `.venv/bin/pip install -r requirements.txt`.
3. Put the `.env` file in the project root and the token files in `secrets/`.
4. Start the backend: `SCHEDULER_ENABLED=false .venv/bin/python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8002`.
5. In `admin/`, create `.env.local` containing `NEXT_PUBLIC_API_BASE_URL=http://localhost:8002`, then run `npm ci` and `npm run dev`.
6. Open `http://localhost:3000/user/analytics`.
7. Check the database connection: `.venv/bin/python scripts/dbq.py "SELECT 1"`.

> Your computer connects to the live database. There is no test copy. Any script that writes, writes to production, so use `--dry-run` wherever a script offers it.

## 3. How the dashboard works

### The path of a number

| Step | What happens | Where |
| --- | --- | --- |
| 1. Fetch | A scheduled job calls each source and saves the response unchanged | GitHub Actions; scripts named `ingest_*` and `fetch_*`; tables named `raw_dump_*` |
| 2. Clean | Build scripts rebuild tidy tables from the raw data | Scripts named `refresh_*`; code in `app/services/silver/` |
| 3. Shape | Further scripts build tables made for one section | Scripts named `refresh_*`; code in `app/services/gold/` |
| 4. Ask | The open section sends a request to the backend | `admin/src/lib/api.ts` |
| 5. Answer | The backend runs a query on the tables and returns rows | `app/api/routers/analytics.py` |
| 6. Keep | The answer is held in memory until the next refresh | `app/services/analytics_cache.py` |
| 7. Show | The section draws the table and charts | `admin/src/app/user/analytics/` |

### The whole flow in one chart

```flow
(source) Meta, Shopify, Google Ads, GA4, Instagram, the creative registers, Return Prime, Kwikchat
A scheduled job on GitHub Actions calls each source: every night, and every hour for the live sections
(table) Raw tables keep each response exactly as received
Build scripts rebuild the cleaned tables: one tidy row per order, ad and day
(rule) The rules are applied here: order matching, ad verdicts, new or returning customer, spend given to products
(table) Report-ready tables, shaped for one section each
? You open a section: is its answer already kept?
- Yes: Returned at once
- No: The backend runs the section's query and keeps the answer
(screen) The section draws its tables and charts
```

How to read the flowcharts in this guide:

| Box | Meaning |
| --- | --- |
| Source | Where the data comes from |
| Plain box | A step that happens |
| Decision | A question the system asks; the boxes under it are the possible outcomes |
| Rule | A fixed rule or formula |
| Table | Where the result is stored |
| On screen | What you see |

### The three layers of tables

| Layer | What it holds | Examples | Rule |
| --- | --- | --- | --- |
| Raw | Each source's response as received | `raw_dump_meta`, `raw_dump_shopify`, `raw_dump_google_ads`, `raw_dump_instagram` | Never edited |
| Cleaned | One tidy row per order, ad, day and so on | `shopify_orders`, `meta_ads`, `insights_daily_by_ad`, `ad_lifecycle`, `shopify_order_attribution` | Rebuilt from raw |
| Report-ready | Tables shaped for a section | `ad_performance_summary`, the `cpis_*` tables, `landing_page_*`, `hourly_campaign_tracker` | Rebuilt from cleaned |

Anything typed by hand into a cleaned or report-ready table is erased by the next refresh. A lasting fix goes into the build code.

### The two scheduled jobs

Both run on GitHub Actions and both run the code on the `master` branch. A change that is not merged to `master` does not run.

### The nightly refresh

- **Job:** "Backend_Project daily refresh" (`.github/workflows/daily-refresh.yml`), every morning at about 07:00 IST.
- **What it runs:** [`scripts/refresh_all_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_all_daily.py), in two phases.
- **Fetch phase:** pulls new data from each source into the raw tables. Three lanes run side by side: Meta and Instagram, Shopify, and everything else.
- **Build phase:** rebuilds the cleaned and report-ready tables from the raw tables, one step after another.
- **Record:** every run and every step is written to the table `cron_run_log`.

Fetch steps, by source:

| Source | Step names | Script | Lands in |
| --- | --- | --- | --- |
| Meta Ads | `meta_roster`, `meta_ads_recent`, `meta_insights_15d`, `meta_insights_daily_entity`, `meta_insights_lifetime`, `meta_dpa_products` | [`ingest_last_15_days.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_last_15_days.py), [`fetch_ads_by_id.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ads_by_id.py), [`fetch_ad_product_insights.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ad_product_insights.py) | `raw_dump_meta` |
| Meta reach | `meta_reach_cumulative`, `meta_reach_windows` | [`fetch_reach_cumulative.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_reach_cumulative.py) | `ad_reach_cumulative` |
| Instagram | `instagram_posts` | [`ingest_instagram_chronological.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_instagram_chronological.py) | `raw_dump_instagram` |
| Shopify | `shopify_daily` | [`ingest_shopify.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_shopify.py) | `raw_dump_shopify` |
| Creative registers | `asset_sources` | [`ingest_asset_sources.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_asset_sources.py) | `content_*` tables |
| GA4 | `ga4_landing`, `ga4_attribution`, `ga4_arpu` | [`fetch_ga4_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ga4_daily.py), [`fetch_ga4_order_attribution.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ga4_order_attribution.py), [`fetch_ga4_arpu.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ga4_arpu.py) | `ga4_daily_landing`, `ga4_order_attribution`, `ga4_arpu_daily` |
| Google Ads | `google_ads_spend`, `google_ads_api`, `google_ads_entities` | [`fetch_google_ads_spend.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_google_ads_spend.py), [`fetch_google_ads_api.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_google_ads_api.py), [`fetch_google_ads_entities.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_google_ads_entities.py) | `google_ads_spend_daily`, `raw_dump_google_ads` |
| Kwikchat | `kwikchat_spend` | [`seed_kwikchat_spend.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/seed_kwikchat_spend.py) (placeholder until the real file is uploaded) | `kwikchat_spend_daily` |
| Return Prime | `return_prime` | [`fetch_return_prime.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_return_prime.py) | `return_prime_requests`, `return_prime_items` |

Build steps, in the order they run:

| Step name | Script | Builds |
| --- | --- | --- |
| `silver_raw_dump_meta` | [`refresh_raw_dump_meta_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_raw_dump_meta_daily.py) | `raw_dump_meta_daily` |
| `silver_meta_entities` | [`refresh_meta_entities.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_meta_entities.py) | `meta_campaigns`, `meta_adsets`, `meta_ads` |
| `silver_google_entities` | [`refresh_google_entities.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_google_entities.py) | `google_campaigns`, `google_ad_groups`, `google_ads` |
| `silver_insights_daily` | [`refresh_insights_daily_by_ad.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_insights_daily_by_ad.py) | `insights_daily_by_ad` |
| `silver_insights_entity` | [`refresh_insights_daily_by_entity.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_insights_daily_by_entity.py) | `insights_daily_by_adset`, `insights_daily_by_campaign` |
| `silver_insights_tables` | [`refresh_insights_tables.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_insights_tables.py) | `ad_insights`, `adset_insights`, `campaign_insights` |
| `ad_metrics_sync` | [`sync_ad_metrics_external.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/sync_ad_metrics_external.py) | `ad_metrics_external`, `ad_daily_external` |
| `ad_lifecycle` | [`refresh_ad_lifecycle.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_lifecycle.py) | `ad_lifecycle` |
| `ad_history_milestones` | [`refresh_ad_history_milestones.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_history_milestones.py) | `ad_history_milestones` |
| `asset_id_recovery`, `ad_asset_map` | [`recover_asset_ids.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/recover_asset_ids.py), [`refresh_ad_asset_map.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_asset_map.py) | `ad_asset_map` |
| `ad_edit_log` | [`ingest_ad_edit_log.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_ad_edit_log.py) | `ad_edit_log` |
| `silver_shopify` | [`refresh_shopify_silver.py --skip-attribution`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_shopify_silver.py) | `shopify_orders`, `shopify_inventory`, `shopify_sessions`, `shopify_sales`, `shopify_sales_daily`, `shopify_discounts`, `shopify_fulfillments`, `shopify_customer_analytics` |
| `silver_shopify_attribution` | [`refresh_shopify_silver.py --only-attribution`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_shopify_silver.py) | `shopify_order_attribution`, `shopify_landing_page_analysis` |
| `gold_ad_performance` | [`refresh_ad_performance_summary.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_performance_summary.py) | `ad_performance_summary` |
| `cpis_sku_context` | [`refresh_cpis_sku_context.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_sku_context.py) | `cpis_sku_context` |
| `daily_doq` | [`refresh_daily_doq.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_daily_doq.py) | `daily_doq` |
| `silver_returns` | [`refresh_master_sku_returns.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_master_sku_returns.py) | `master_sku_returns` |
| `order_customer_type` | [`refresh_order_customer_type.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_order_customer_type.py) | `order_customer_type` |
| `ad_product_map` | [`refresh_ad_product_map.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_product_map.py) | `ad_product_map` |
| `silver_cpis_daily` | [`refresh_cpis_by_sku_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_by_sku_daily.py) | `cpis_by_sku_daily`, `sku_sales_daily` |
| `silver_cpis_sku_ad` | [`refresh_cpis_sku_ad_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_sku_ad_daily.py) | `cpis_sku_ad_daily` |
| `silver_cpis_utm` | [`refresh_cpis_utm.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_utm.py) | `cpis_by_sku_utm` |
| `cpis_value_weighted` | [`refresh_cpis_value_weighted.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_value_weighted.py) | `cpis_value_weighted_daily` |
| `silver_cpis_by_sku` | [`refresh_cpis_by_sku.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_by_sku.py) | `cpis_by_sku` |
| `silver_ad_media` | [`refresh_ad_media.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_media.py) | `ad_media` |
| `landing_page_gold` | [`refresh_landing_page_gold.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_landing_page_gold.py) | `landing_page_sessions_daily`, `landing_page_analysis_30d`, `landing_page_ad_breakdown_30d` |
| `ad_token_resolution` | [`refresh_ad_token_resolution.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_token_resolution.py) | `ad_token_resolution` |
| `sku_page_map` | [`fetch_product_collection_map.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_product_collection_map.py) | `sku_page_map` |
| `snapshot_views` | [`refresh_snapshot_views.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_snapshot_views.py) | Stored views; always last |

The scripts are in `scripts/`. The SQL each script runs is inside the script, or in the service it calls under `app/services/silver/` and `app/services/gold/`.

### The hourly ingest

- **Job:** "Hourly Tracker ingest" (`.github/workflows/hourly-tracker.yml`), at minute 5 of every hour. Each run starts the next one.

| Step | Script | Builds |
| --- | --- | --- |
| Refresh Google Ads spend | [`fetch_google_ads_api.py --days 2`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_google_ads_api.py) | `google_ads_spend_daily` |
| Refresh Kwikchat spend | [`seed_kwikchat_spend.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/seed_kwikchat_spend.py) | `kwikchat_spend_daily` |
| Fetch | [`fetch_hourly_tracker.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_hourly_tracker.py) | `hourly_campaign_tracker`, `silver_coin_order` |
| Fill missing ad landing links | [`fill_ad_landing_map.py --write`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fill_ad_landing_map.py) | `ad_landing_map` |
| Refresh hourly landing pages | [`refresh_hourly_landing.py --days 1`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_hourly_landing.py) | `hourly_landing_tracker`, `hourly_ad_tracker`, `landing_store_totals`, `ad_landing_seen` |
| Refresh Meta audience and budgets | [`fetch_tracker_meta.py --days 2`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_tracker_meta.py) | `tracker_meta_audience`, `tracker_meta_budget` |
| Refresh returns | [`fetch_return_prime.py --days 7`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_return_prime.py) | `return_prime_requests`, `return_prime_items` |
| Refresh inventory | [`ingest_shopify.py --object-types products`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_shopify.py), [`refresh_inventory_tracker.py --source live`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_inventory_tracker.py) | `inventory_variant_current` |

### Data loaded by hand

| Data | How | Used by |
| --- | --- | --- |
| Kwikchat spend | Upload panel in Hourly Tracker or Blended MER, or [`scripts/import_kwikchat_spend.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/import_kwikchat_spend.py) | Hourly Tracker, Live P&L, Blended MER, Dashboard, Monthly Report |
| Ad landing page links | [`scripts/import_landing_urls_csv.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/import_landing_urls_csv.py) from a Meta Ads Manager export | Landing Pages by Ads, CPIS |
| Hypotheses | "Add hypothesis" form | Meta Hypothesis, Monthly Report |
| Manual product tags for ads | [`scripts/refresh_ad_product_map.py --tags`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_product_map.py) | CPIS |

### How answers are kept

- Each request's answer is kept in the backend's memory by `cached_analytics` in `app/services/analytics_cache.py`. Up to four recent answers are kept per request type.
- Sections fed by the nightly refresh keep an answer **until the next nightly run ends**. A watcher reads `cron_run_log` every minute and clears every kept answer when a run finishes.
- Sections fed by the hourly ingest keep an answer for **2 minutes**. Dashboard widgets keep theirs for 1 to 5 minutes.
- The browser also keeps answers for 5 minutes. A hard reload clears the browser's copy.
- A fix made to the data by hand may therefore not show until the next nightly ends or the backend restarts.

## 4. How the tables are made

### The pattern every build follows

1. A build script in `scripts/` is started by the nightly job (or by you).
2. It runs one or more SQL statements. The SQL is either inside the script or in a service file the script calls.
3. The statement reads from the layer below and writes the table. Most tables are **emptied and refilled** in full; a few replace only the days they rebuild, or build a new copy beside the old one and swap them.
4. The script prints what it wrote, and the nightly records the step's result in `cron_run_log`.

To read the query that makes a table, open the file in the "Query lives in" column below and search for the table's name.

### Which query makes which table

| Table | Built by (in `scripts/`) | Query lives in | Reads from | How it is written |
| --- | --- | --- | --- | --- |
| `meta_campaigns`, `meta_adsets`, `meta_ads` | [`refresh_meta_entities.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_meta_entities.py) | `app/services/meta/entity_flatten.py` | `raw_dump_meta` | Emptied and refilled |
| `insights_daily_by_ad` | [`refresh_insights_daily_by_ad.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_insights_daily_by_ad.py) | The script | `raw_dump_meta` | Deletes and re-inserts the days it rebuilds |
| `insights_daily_by_adset`, `insights_daily_by_campaign` | [`refresh_insights_daily_by_entity.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_insights_daily_by_entity.py) | The script | `raw_dump_meta` | Emptied and refilled |
| `ad_insights`, `adset_insights`, `campaign_insights` | [`refresh_insights_tables.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_insights_tables.py) | `app/services/silver/insights_flatten.py` | `raw_dump_meta` | Rebuilt |
| `ad_lifecycle` | [`refresh_ad_lifecycle.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_lifecycle.py) | `app/services/silver/ad_lifecycle.py` | `ad_insights`, `insights_daily_by_ad`, `meta_ads`, `ad_metrics_external` | Emptied and refilled |
| `ad_asset_map` | [`refresh_ad_asset_map.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_asset_map.py) | The script | `ad_lifecycle`, the `content_*` registers, `ad_asset_recovered` | Emptied and refilled |
| `shopify_orders`, `shopify_inventory`, `shopify_sessions`, `shopify_sales`, `shopify_sales_daily`, `shopify_discounts`, `shopify_fulfillments`, `shopify_customer_analytics` | [`refresh_shopify_silver.py --skip-attribution`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_shopify_silver.py) | `app/services/silver/shopify_flatten.py` | `raw_dump_shopify` | Emptied and refilled |
| `shopify_order_attribution`, `shopify_landing_page_analysis` | [`refresh_shopify_silver.py --only-attribution`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_shopify_silver.py) | `app/services/silver/shopify_ad_attribution.py` | `shopify_orders`, `shopify_sessions`, `meta_ads`, `meta_adsets`, `meta_campaigns`, `ad_lifecycle`, `ad_edit_log`, `ad_name_override` | Emptied and refilled |
| `ad_performance_summary` | [`refresh_ad_performance_summary.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_performance_summary.py) | `app/services/gold/ad_performance.py` | `ad_lifecycle`, `ad_metrics_external`, `shopify_order_attribution` | Emptied and refilled |
| `order_customer_type` | [`refresh_order_customer_type.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_order_customer_type.py) | The script | `shopify_orders` | New copy built, then swapped in |
| `cpis_sku_context` | [`refresh_cpis_sku_context.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_sku_context.py) | The script | `raw_dump_shopify` (products), `shopify_inventory` | Emptied and refilled |
| `ad_product_map` | [`refresh_ad_product_map.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_product_map.py) | The script and `app/services/gold/cpis.py` | `ad_lifecycle`, `ad_asset_map`, `asset_product_map`, `ad_product_tag`, `cpis_sku_context`, `sku_page_map` | Emptied and refilled |
| `cpis_by_sku_daily`, `sku_sales_daily` | [`refresh_cpis_by_sku_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_by_sku_daily.py) | The script and `app/services/gold/cpis.py` | `shopify_orders`, `insights_daily_by_ad`, `ad_lifecycle`, `ad_product_map`, `ad_landing_map`, `ad_media`, `sku_page_map` | Emptied and refilled |
| `cpis_sku_ad_daily` | [`refresh_cpis_sku_ad_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_sku_ad_daily.py) | The script | `shopify_orders` | New copy built, then swapped in |
| `cpis_by_sku_utm` | [`refresh_cpis_utm.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_utm.py) | The script and `app/services/gold/cpis.py` | The same tables as `cpis_by_sku_daily` | Emptied and refilled |
| `cpis_value_weighted_daily` | [`refresh_cpis_value_weighted.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_value_weighted.py) | `app/services/gold/cpis_value_weighted.py` | `shopify_orders`, `insights_daily_by_ad`, `insights_daily_by_adset`, `ad_lifecycle`, `meta_adsets` | Deletes and re-inserts in 7-day pieces |
| `ad_media` | [`refresh_ad_media.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_media.py) | The script | `raw_dump_meta` | Emptied and refilled |
| `landing_page_sessions_daily`, `landing_page_analysis_30d`, `landing_page_ad_breakdown_30d` | [`refresh_landing_page_gold.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_landing_page_gold.py) | `app/services/gold/landing_page.py` | `shopify_sessions`, `shopify_order_attribution`, `ad_performance_summary` | Emptied and refilled |
| `ad_token_resolution` | [`refresh_ad_token_resolution.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_token_resolution.py) | The script | `ad_lifecycle`, `insights_daily_by_ad`, `ga4_order_attribution`, `google_ads` | Recreated as a view |
| `hourly_campaign_tracker`, `silver_coin_order` | [`fetch_hourly_tracker.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_hourly_tracker.py) | The script | Shopify and Meta directly, plus `google_ads_spend_daily`, `kwikchat_spend_daily` | Each hour's row is replaced on every run |
| `hourly_landing_tracker`, `hourly_ad_tracker`, `landing_store_totals` | [`refresh_hourly_landing.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_hourly_landing.py) | The script | Shopify and Meta directly, plus `ad_landing_map`, `ad_media` | Replaces the days it rebuilds |

### Order matters

A table can only be as fresh as the tables it reads. The nightly therefore builds in this order: Meta and Google rosters, daily insights, `ad_lifecycle`, the ad-to-asset map, the Shopify tables, order attribution, `ad_performance_summary`, then the CPIS tables, landing page tables and stored views.

### Tracing one number back to its source

Example: "Cost / Unit" for a product in the CPIS section.

1. Part 6 says the CPIS table comes from `GET /cpis-utm`, answered by `get_cpis_utm`.
2. That function reads `cpis_by_sku_utm` for the last 7, 30 or 90 days.
3. The table above says `cpis_by_sku_utm` is built by [`refresh_cpis_utm.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_utm.py), with its rules in `app/services/gold/cpis.py`.
4. That build reads ad spend from `insights_daily_by_ad` and orders from `shopify_orders`.
5. Those come from `raw_dump_meta` and `raw_dump_shopify`, which the nightly fetched from Meta and Shopify.

So a wrong Cost / Unit is either wrong spend, wrong orders, or spend placed on the wrong product. Check each in that order.

### Looking at a table yourself

- One query: `.venv/bin/python scripts/dbq.py "SELECT * FROM cpis_by_sku_utm LIMIT 5"`.
- A query's cost: add `--explain`. Judge it by blocks read, not by seconds.
- Always use [`scripts/dbq.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/dbq.py); never build the database address by hand.

## 5. Using the dashboard

### Your first ten minutes

1. Open the dashboard. It lands on Hourly Tracker.
2. The top row is the five groups. Pick a group, then a section from the second row.
3. Set the date range. In most sections "last N days" ends yesterday, because Meta reports a day late.
4. Look for the "data through" date or freshness caption. If it is more than two days old, the nightly did not finish; see part 8.
5. Click a row to drill in wherever a section offers it (ads behind a product, ads behind a creative, ads behind a landing page).
6. Use Export to download what you see as CSV.
7. Each section has a "?" that opens its Help article.

### Controls you will meet everywhere

| Control | What it does |
| --- | --- |
| Date range | The days the figures cover. Presets are anchored on the newest day the data has. |
| Compare | Adds a second period beside the first. |
| Search and filters | Narrow the rows. Text filters accept several terms separated by commas. |
| Sort | Click a column heading. |
| Column picker | Show or hide columns (Ads Analyse). |
| Export | Downloads every page of the table, not only the rows on screen. |

### Rules for reading the numbers

1. All days are India time.
2. All figures start on 1 January 2026. "Lifetime" means since that date.
3. Meta's "conversion value" is not Shopify sales. Never mix the two; say which one a number is.
4. Last click comes from the order's own UTM. First click comes from GA4. Do not add first-click and last-click revenue together.
5. GA4 sees about three quarters of orders, so GA4 totals are light while ratios hold.
6. Reach can never be added across days, accounts or groups.
7. Ratios are recalculated from totals. Never average a ratio.
8. A day still in progress shows spend before its revenue. Judge complete days.

### Common tasks

| I want to | Go to |
| --- | --- |
| See how today compares with yesterday | Hourly Tracker |
| Know whether today is profitable | Live P&L |
| Find the best and worst ads this week | Ads Analyse |
| See which new creatives won | Creative Testing |
| See what creative is waiting to be tested | Untested Assets |
| See which ad brought an order | Last Click UTM |
| See what first introduced customers | First Click |
| Compare landing pages | Landing Page Analysis |
| See what it costs to sell one unit of a product | CPIS |
| Plan how many creatives to make | CPIS v2 |
| Report the month | Monthly Report and Blended MER |

## 6. Section by section

Each entry has the same parts: what it answers, a link to open it, how the data is fetched (the request, the backend function, how long the answer is kept), the named queries, the tables read, what updates the data, a flowchart of how the section works, and the rules behind its figures.

All requests go to the backend under `/admin/analytics`. Query names are in `app/api/routers/analytics.py` unless another file is named; search the file for the name.

**Overview group**

### Hourly Tracker

- **What it answers:** Is this hour better or worse than the same hour on the comparison day. Shows sessions, spend, sales, conversion rates, AOV, MER and AMER by hour.
- **Open it:** [Hourly Tracker](/user/analytics#hourly-tracker)
- **How the data is fetched:** `GET /hourly-tracker`, answered by `get_hourly_tracker`. Kept for 2 minutes. The page re-fetches every hour.
- **Queries:** `_HOURLY_TRACKER_SQL`, `_RETURN_PRIME_HOURLY_SQL`.
- **Tables read:** `hourly_campaign_tracker`, `return_prime_requests`.
- **How the data is updated:** Hourly ingest. The "Fetch" step ([`fetch_hourly_tracker.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_hourly_tracker.py)) writes one row per IST hour, replacing the hour on each run. Google spend comes from "Refresh Google Ads spend". Kwikchat spend is uploaded by hand.
- **Notes:** Only Meta spend is measured by the hour. Google and Kwikchat arrive as daily totals and are shared across the hours.

**How it works**

```flow
(source) Shopify (sessions, orders, sales report) and Meta (account spend by hour), read live every hour
`fetch_hourly_tracker.py` reads today in India time; yesterday is read again if it never reached its last hour
? Should this order count towards revenue?
- Cancelled, a Return Prime order, or a return that is not an exchange: Left out, and counted separately as excluded
- Anything else, including exchanges: Counted in the hour it was placed
Spend is placed in each hour: Meta by the hour, Google's day total shared by Google-driven sessions, Kwikchat's day total divided by 24
(table) `hourly_campaign_tracker`: one row per India-time hour, replaced on every run
`get_hourly_tracker` reads the chosen days and an equal-length comparison period; several days are folded onto 24 hour rows
(rule) The newest hour is still filling, so the comparison is cut to the same hours
(screen) Hourly table, tiles and charts; the page asks again every hour
```

**The rules**

- **Headline sales and orders** are Shopify's own sales report figures. If that column is empty for an hour, the figure counted from orders is used.
- **Spend** = Meta + Google + Kwikchat. Only Meta is measured by the hour.
- **MER** = sales ÷ spend. **AMER** = new-customer sales ÷ spend. **CAC** = spend ÷ new customers.
- **AOV** = (net sales − returns) ÷ orders. **ASP** = the same sales ÷ units.
- **Conversion rate** = orders ÷ sessions, also split into paid and direct.
- **A new customer** is one whose order is their first.
- **Comparison period:** the equal-length period just before the one chosen, unless you pick another. At most 120 days can be chosen.
- **Returns** are Return Prime return requests, placed in the hour the original order was made; rejected and archived requests are left out.
- Every total is re-divided from summed counts. A ratio with a zero denominator shows blank, not 0.

### Hourly Landing Pages

- **What it answers:** The same hourly question, one level down: per landing page.
- **Open it:** [Hourly Landing Pages](/user/analytics#hourly-landing)
- **How the data is fetched:** `GET /landing-hourly`, answered by `get_landing_hourly`. Kept for 2 minutes.
- **Queries:** `_LANDING_HOURLY_PAGES_SQL`, `_LANDING_HOURLY_HOURS_SQL`, `_LANDING_HOURLY_SOURCES_SQL`, `_LANDING_HOURLY_TOTAL_SQL`, `_LANDING_COVERAGE_SQL`, `_LANDING_FRESHNESS_SQL`, `_LANDING_SPEND_ALL_SQL`, `_LANDING_STORE_SQL`.
- **Tables read:** `hourly_landing_tracker`, `landing_store_totals`, `hourly_campaign_tracker`.
- **How the data is updated:** Hourly ingest, step "Refresh hourly landing pages" ([`refresh_hourly_landing.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_hourly_landing.py)).
- **Notes:** Meta ROAS and Shopify ROAS are shown side by side and measure different things. A red "Stale" banner shows when the data is more than an hour old.

**How it works**

```flow
(source) Shopify sessions and orders, and Meta ad spend by hour, read live every hour
`refresh_hourly_landing.py` runs three separate writers: sessions, orders and spend
Every web address is reduced to one page key: query and trailing slash removed, `/collections/x/products/y` becomes `/products/y`, another site becomes `OFFSITE`
? Which page does each figure belong to?
- Sessions: The page the visit landed on
- Orders: The page recorded on the order itself; an order with no page is counted as lost, with no page row
- Meta spend: The page the ad points at
- Order spend: Each ad's spend shared over the pages its own orders landed on
(table) `hourly_landing_tracker`: one row per hour, page and traffic source; all-zero rows are deleted
`get_landing_hourly` returns the top pages, the 24 hour rows, the sources, and the period's own totals
? Is the data stale?
- Newest order refresh is over 95 minutes old and the period is still running: Red "Stale" banner
- Otherwise: No banner
(screen) Page table, hour chart, source split and coverage figures
```

**The rules**

- **An ad's page** is looked up in this order: the ad's creative link (`ad_media`), then `ad_landing_map`, then the 30-day landing page table. An ad with no page is counted as "unmapped"; its spend is not spread over other pages.
- **An order is linked to an ad** only when its `utm_content` is an ad id (10 to 20 digits).
- **Meta's purchases and value** arrive per ad for the whole day and are spread over that ad's hours by its share of spend.
- **Traffic source** is tidied: blank and "(direct)" become `direct`; Facebook and Instagram names become `meta`; Google names become `google`.
- **Bounce rate, add-to-cart rate, checkout rate** = the count ÷ sessions, from summed counts.
- **Meta ROAS** = Meta's own purchase value ÷ Meta spend. **Shopify ROAS** = store revenue ÷ Meta spend. **Page ROAS** = store revenue ÷ order spend. Each shows only when its spend is above zero.
- **No conversion rate per page**, on purpose: sessions are counted on the landing page and orders on the page where the order was placed.
- **Coverage** compares the orders, revenue and spend placed on pages with the Hourly Tracker totals. A share above 100% means this table refreshed later than the tracker.
- Before 03:00 India time the run also re-reads yesterday, so late figures settle.

### Landing Pages by Ads

- **What it answers:** What each ad's intended landing page earned, wherever the checkout happened.
- **Open it:** [Landing Pages by Ads](/user/analytics#landing-by-ads)
- **How the data is fetched:** `GET /landing-creatives` (also served as `/landing-ads`), answered by `get_landing_ads`. Kept for 2 minutes. The page re-fetches every 15 minutes.
- **Queries:** `_LANDING_ADS_SQL`, `_LANDING_ADS_HOURS_SQL`, `_LANDING_ADS_TOTAL_SQL`, `_LANDING_STORE_SQL`.
- **Tables read:** `hourly_ad_tracker`, `ad_landing_map`, `ad_landing_seen`, `ad_lifecycle`, `ad_media`, `landing_store_totals`.
- **How the data is updated:** Hourly ingest, steps "Refresh hourly landing pages" and "Fill missing ad landing links". `ad_lifecycle` and `ad_media` are nightly (`ad_lifecycle`, `silver_ad_media`). Landing links for new ads may need the manual import.
- **Notes:** "Last N days" means complete days ending yesterday.

**How it works**

```flow
(source) Meta spend per ad, Shopify sessions and orders that carry an ad id, read every hour
(table) `hourly_ad_tracker`: spend, sessions and orders per ad and hour
? Where was this ad built to send people?
- The ad's creative has a link (`ad_media`): Use it
- Otherwise a link in `ad_landing_map`: Use it
- Neither: The ad is "unmapped"
`fill_ad_landing_map.py` fills missing links hourly: first from the ad's creative on Meta, then from Meta's ad preview; a link already there is never overwritten
`get_landing_ads` adds every ad into its intended page and compares it with the page its visitors actually landed on
? Does the intended page match where visitors landed?
- No intended page: Unmapped
- No sessions seen: No sessions
- Same page: Match
- Different page: Mismatch
(screen) Pages ranked by spend, the ads behind each, and the store-to-ad funnel
```

**The rules**

- **An order is credited to the ad's intended page**, wherever the checkout actually happened.
- **The link filler** only looks at ads that spent in the last 7 days and have no link yet.
- **ROAS** = revenue ÷ spend, shown only once the ad has spent at least ₹1,000 in the period.
- **CVR** = orders ÷ sessions. **Page match** = sessions on the intended page ÷ all the ad's sessions.
- **Funnel:** store sales, then sales from orders that name an ad, then sales from ads with a known page.
- **The period** is the days you choose, in India time. The table shows the top 300 ads by default; the page totals count every ad.

### Dashboard

- **What it answers:** The overview: spend, attributed revenue and orders, Acquisition MER, sessions, spend by category, revenue by channel, top landing pages and top products.
- **Open it:** [Dashboard](/user/analytics#dashboard)
- **How the data is fetched:** Seven requests, one per widget. Kept for 1 to 5 minutes.

| Request | Function | Queries | Tables read |
| --- | --- | --- | --- |
| `GET /dashboard/kpis` | `get_dashboard_kpis` | Inline SQL, `_EXCLUDED_ORDER_SQL` | `insights_daily_by_ad`, `ad_performance_summary`, `shopify_orders`, `shopify_order_attribution`, `order_customer_type`, `google_ads_spend_daily`, `kwikchat_spend_daily` |
| `GET /dashboard/sessions` | `get_dashboard_sessions` | Inline SQL | `shopify_sessions_daily`, `ga4_arpu_daily` |
| `GET /dashboard/session-trend` | `get_dashboard_session_trend` | Inline SQL, `_META_ORDER_SQL` | `shopify_sessions_daily`, `ga4_arpu_daily`, `shopify_order_attribution`, spend tables |
| `GET /dashboard/category-breakdown` | `get_dashboard_category_breakdown` | Inline SQL | `insights_daily_by_ad`, `ad_performance_summary` |
| `GET /dashboard/channel-breakdown` | `get_dashboard_channel_breakdown` | Inline SQL, `_EXCLUDED_ORDER_SQL` | `shopify_orders`, `shopify_order_attribution` |
| `GET /dashboard/top-landing-pages` | `get_dashboard_top_landing_pages` | Inline SQL | `shopify_landing_page_analysis` |
| `GET /dashboard/top-cpis-skus` | `get_dashboard_top_cpis_skus` | Inline SQL | `cpis_by_sku`, `ad_lifecycle`, `insights_daily_by_ad` |

- **How the data is updated:** Nightly. Steps `silver_insights_daily`, `silver_shopify`, `silver_shopify_attribution`, `gold_ad_performance`, `order_customer_type`, `silver_cpis_by_sku`, `ga4_arpu`, `google_ads_api`.
- **Notes:** Acquisition MER is new-customer revenue divided by ad spend. A customer counts only if their first-ever order falls in the dates chosen.

**How it works**

```flow
(table) Nightly tables: `insights_daily_by_ad`, `shopify_orders`, `shopify_order_attribution`, `order_customer_type`, the spend tables
You choose dates, or none for Lifetime
? Should this order count?
- Cancelled, or tagged Return or Exchange: Left out
- Anything else: Counted
? Is the order from Meta?
- Its `utm_source` is a Facebook or Instagram name: Counted as Meta
- Anything else: Counted in store totals only
Seven requests answer the seven widgets, each kept for 1 to 5 minutes
(screen) KPI strip, sessions, spend by category, revenue by channel, top landing pages, top products
```

**The rules**

- **Acquisition MER** = new-customer revenue ÷ Meta spend. **Cost per new customer** = Meta spend ÷ new customers.
- **A new customer** is counted on their first-ever order only, from `order_customer_type`.
- **Blended spend** = Meta + Google + Kwikchat. A day with no Kwikchat row is filled with the flat placeholder and marked as an estimate.
- **Per-session figures** come in three views: Meta sessions, all Shopify sessions, and GA4 sessions. Cost per session, revenue per session and CVR are each divided by that view's sessions.
- **Spend by category** uses each ad's verdict category; ads with none are "Uncategorized".
- **Revenue by channel** sorts each order's `utm_source` by the rules below, first match wins:

| Order | Channel | Matches |
| --- | --- | --- |
| 1 | Organic (IG) | Instagram source with a link-in-bio `utm_content` |
| 2 | Retention | WhatsApp, RCS, email, SMS and the messaging tools |
| 3 | Meta | Facebook and Instagram names |
| 4 | Google | Google, AdWords, YouTube |
| 5 | Organic (Direct) | direct, typed in |
| 6 | Brand Collab, AI, Loyalty | Affiliate and influencer links; AI assistants; loyalty tools |
| 7 | Other | Everything else, and orders with no source |

- **Top landing pages** are the five with the most sessions. **Top products** are the five with the most ad spend.

### Monthly Report

- **What it answers:** The team's monthly KPIs against their targets.
- **Open it:** [Monthly Report](/user/analytics#monthly-report)
- **How the data is fetched:** `GET /monthly-report`, answered by `get_monthly_report`. Kept until the next nightly ends.
- **Queries:** `_MONTHLY_SQL`.
- **Tables read:** `insights_daily_by_ad`, `insights_daily_by_campaign`, `meta_account_reach_monthly`, `shopify_sales_daily`, `order_customer_type`, `google_ads_spend_daily`, `kwikchat_spend_daily`, `ad_asset_map`, `ad_performance_summary`, `meta_hypothesis_tests`.
- **How the data is updated:** Nightly. Steps `silver_insights_daily`, `silver_insights_entity`, `silver_shopify`, `order_customer_type`, `ad_asset_map`, `gold_ad_performance`, `google_ads_api`. Kwikchat spend is uploaded by hand.
- **Notes:** The targets are fixed in the code beside `_MONTHLY_SQL`. Changing one is a code change.

**How it works**

```flow
(table) Nightly tables: Shopify daily sales, spend from Meta, Google and Kwikchat, account reach, the hypothesis register, the ad-to-asset map
`_MONTHLY_SQL` works out twelve KPIs for each of the last months (6 by default, 2 to 12 allowed)
Each KPI is compared with its target
? Is higher better for this KPI?
- Yes: Target met % = actual ÷ target
- No, lower is better: Target met % = target ÷ actual
? How close is it?
- 100% or more: Met (green)
- 70% to under 100%: Close (amber)
- Under 70%: Short (red)
(screen) One column per month; it opens on the last complete month, and the running month is marked "to date"
```

**The rules**

| KPI | How it is worked out | Better when |
| --- | --- | --- |
| Ad Account Frequency | Impressions ÷ reach | Higher |
| CAC | Spend ÷ new customers | Lower |
| Count of Hypothesis | Tests dated in the month | Higher |
| CPP | Spend ÷ Shopify orders | Lower |
| Creative Testing Met % | Share of creatives first launched in the month that reached 50,000 impressions | Higher |
| Incremental Reach | Sum of incremental reach | Higher |
| MER | Total sales ÷ spend | Higher |
| NNC Count | Creatives first launched in the month | Higher |
| Winning Formats | Share of those creatives with an ad rated Winner or Incremental Winner | Higher |
| Absolute Revenue (Retention) | Sales from returning customers | Higher |
| Customer Lifetime Value | All order value to the end of the month ÷ customers | Higher |
| Repeat Purchase Rate | Returning ÷ (new + returning) customers | Higher |

- **Spend** = Meta (campaign-level daily table) + Google + Kwikchat.
- **The targets** are fixed in the code as `_MONTHLY_KPIS`, beside `_MONTHLY_SQL`.

### Live P&L

- **What it answers:** Is the day paying: sales down to contribution margin, hour by hour.
- **Open it:** [Live P&L](/user/analytics#live-pnl)
- **How the data is fetched:** The same request as Hourly Tracker: `GET /hourly-tracker`, answered by `get_hourly_tracker`. Kept for 2 minutes. The statement itself is calculated in the browser.
- **Queries:** `_HOURLY_TRACKER_SQL`, `_RETURN_PRIME_HOURLY_SQL`.
- **Tables read:** `hourly_campaign_tracker`, `return_prime_requests`.
- **How the data is updated:** Hourly ingest, step "Fetch".
- **Notes:** The cost assumptions (COGS, logistics, coin cost and others) are saved in each person's browser, so two people can see different margins.

**How it works**

```flow
(table) `hourly_campaign_tracker`, the same hourly rows as Hourly Tracker
? Should this order count in the P&L?
- Influencer or Return Prime order: Left out
- Anything else, including cancelled orders: Counted; cancellations and refunds are tracked beside it
`get_hourly_tracker` sends the hourly counts to the page
The page reads your saved assumptions from your own browser
Total sales, less refunds and returns
Less allowances for further cancellation, RTO and returns, each taken on the same base
(rule) Realisable sales = what is left
Less deductions: ad spend, GST on ad spend, logistics, payment fees, silver coin cost, exchange cost, COGS
(screen) Contribution margin, break-even ROAS and target ROAS, for the day and hour by hour
```

**The rules**

- **Total sales** is Shopify's own figure; it already leaves out cancellations, so they are not deducted twice.
- **The three allowances** are each a rate × sales after refunds. They are never applied on top of each other.
- **Ad spend** is the measured spend, unless you set a fixed ad spend per order.
- **Contribution margin** = realisable sales − all deductions. **CM %** = contribution margin ÷ realisable sales.
- **Break-even ROAS** = sales × (1 + GST) ÷ (contribution margin + ad spend + GST on ad spend).
- **Target ROAS** is the ROAS that would leave your target margin; it shows only when that margin is reachable.
- **Silver coin orders** are counted under stricter rules: cancelled, refunded, test and internal orders are left out.
- **Change against the comparison day** under half a percent reads as "flat". For deductions, lower is shown as better.
- **The assumptions** have defaults in `charts/LivePnl.tsx` and are saved per browser, so two people can see different margins.

### Comparative Analysis

- **What it answers:** Is today normal. One day against yesterday, the same weekday last week and the same date last month, for products or landing pages.
- **Open it:** [Comparative Analysis](/user/analytics#comparative)
- **How the data is fetched:** `GET /dashboard/comparative`, answered by `get_dashboard_comparative`. Kept for 5 minutes.
- **Queries:** `_COMPARATIVE_SQL` (one query per view: products, landing pages by GA4, landing pages by Shopify).
- **Tables read:** `cpis_by_sku_daily`, `ga4_daily_landing`, `landing_page_sessions_daily`.
- **How the data is updated:** Nightly. Steps `silver_cpis_daily`, `ga4_landing`, `landing_page_gold`.

**How it works**

```flow
You choose products, or landing pages (by GA4 or by Shopify), and optionally a day
(rule) The anchor day is the newest day the data holds; a later day you ask for is pulled back to it
Three comparison days are worked out from the anchor
- Yesterday: The day before
- Last week: 7 days before, the same weekday
- Last month: The same date one month before
(table) Products from `cpis_by_sku_daily`; landing pages from `ga4_daily_landing` or `landing_page_sessions_daily`
`get_dashboard_comparative` returns the four days side by side, ranked by the anchor day
The page works out the change for each comparison
(screen) One row per product or page, with change against each of the three days
```

**The rules**

- **Products** compare sales and units. **Landing pages** compare sessions, add-to-carts and CVR.
- **CVR (GA4)** = purchases ÷ sessions. **CVR (Shopify)** = sessions that reached checkout ÷ sessions.
- **Change** = (anchor − comparison) ÷ comparison. CVR change is in percentage points.
- A row that was zero on the comparison day and is not now reads "new". A missing side reads "—".
- **Colour** is green for a rise and red for a fall. There is no threshold: any change is coloured.
- **Totals** add up the rows shown. A banner warns when the anchor day is today and still filling.

### Blended MER

- **What it answers:** Store revenue over all paid spend, with no attribution involved.
- **Open it:** [Blended MER](/user/analytics#blended-mer)
- **How the data is fetched:** `GET /dashboard/blended-mer` (`get_dashboard_blended_mer`) for the top band and `GET /dashboard/mer-by-period` (`get_dashboard_mer_by_period`) for the period table. Kept for 5 minutes.
- **Queries:** `_BLENDED_MER_SQL`, `_MER_BY_PERIOD_SQL`.
- **Tables read:** `shopify_sales_daily`, `insights_daily_by_ad`, `google_ads_spend_daily`, `kwikchat_spend_daily`.
- **How the data is updated:** Nightly. Steps `silver_shopify`, `silver_insights_daily`, `google_ads_api`. Kwikchat spend is uploaded by hand; until then it is a flat placeholder.
- **Notes:** MER is Shopify total sales divided by Meta, Google and Kwikchat spend together.

**How it works**

```flow
(table) `shopify_sales_daily` (store sales), `insights_daily_by_ad` (Meta spend), `google_ads_spend_daily`, `kwikchat_spend_daily`
(rule) The period is cut to the days that both Meta and Google spend cover
Each day: store sales, new and returning customers, and the three spends
(rule) MER = store sales ÷ (Meta + Google + Kwikchat spend)
? Is the Kwikchat figure real?
- The month's file was uploaded: Used as is
- Not yet uploaded: The flat placeholder is used and the day is marked as an estimate
`get_dashboard_blended_mer` fills the top band; `get_dashboard_mer_by_period` fills the table by month, quarter or year
(screen) MER band, daily trend and the period table
```

**The rules**

- **No attribution is used.** Every sale and every paid rupee is counted, which is why this is the figure to trust for the business as a whole.
- **A-MER** = first-time customer sales ÷ spend. **Blended CAC** = spend ÷ new customers.
- **Platform MER** = what Meta and Google each claim ÷ their own spend. It is shown for comparison and is not store revenue.
- **Contribution margin** (period table) = first-time sales − spend − 18% GST on that spend.
- **Incremental ROAS** = change in sales ÷ change in spend against the previous period; blank when spend did not change.
- **Warnings:** days with sales but no Meta or Google spend are counted as missing; the running period is marked partial; a note shows when the period you asked for was cut.

**Creative group**

### Creative Testing

- **What it answers:** How each creative asset tested in the chosen dates performed, counted once per asset, with its verdict.
- **Open it:** [Creative Testing](/user/analytics#creative-testing)
- **How the data is fetched:** `GET /creative-testing` (`get_creative_testing`); a card's ads come from `GET /creative-testing/{asset_id}/ads` (`get_creative_testing_ads`). Kept until the next nightly ends.
- **Queries:** Built from the parts `_CT_BASE`, `_CT_AGG`, `_CT_WINDOW_METRICS`, `_CT_WINDOW_SHOPIFY`, `_CT_ASSET_DATES`, `_CT_CATEGORY`, `_CT_IS_NEW`, plus `_CT_UNMATCHED_SQL` and `_CT_ADS_SQL`.
- **Tables read:** `ad_asset_map`, `ad_performance_summary`, `ad_lifecycle`, `insights_daily_by_ad`, `ad_media`, `ad_thumbnails`, `shopify_order_attribution`, `content_asset_register`, `content_graphic_register`, `content_influencer_posts`.
- **How the data is updated:** Nightly. Steps `asset_sources`, `ad_lifecycle`, `asset_id_recovery`, `ad_asset_map`, `gold_ad_performance`, `silver_ad_media`.
- **Notes:** The verdict is set per ad when `ad_lifecycle` is built, in `app/services/silver/ad_lifecycle.py`. An asset shows the verdict of its newest ad.

**How it works**

```flow
(source) Meta ads and their daily results; the creative registers from DAM, CreatorHub and Google Sheets
Each ad is rated when `ad_lifecycle` is built, on its results since 1 January 2026
? F1: has the ad reached 50,000 impressions?
- Yes, and (F2 or F3), and F4: Incremental Winner
- Yes, and (F2 or F3): Winner
- Yes, and F4 only: P0 analysis
- Yes, nothing else: P1 analysis
- No, but F2 passes: P2 analysis
- No, and created in the last 14 days: Result Awaited
- No, otherwise: Discarded
Each ad is linked to its creative by the asset id in its name (`ad_asset_map`)
An asset is in scope when at least one of its ads was created in your dates; then all its ads are added up
(rule) The asset's verdict is the verdict of its newest ad
? Is the asset new?
- Its first ad that is not a copy was created in your dates: New
- Otherwise, with 50,000 lifetime impressions: Refresh of a discarded asset
- Otherwise: Historical
(screen) One card per asset with its verdict, spend, ROAS and the ads behind it
```

**The rules**

| Test | Passes when |
| --- | --- |
| F1 | Impressions are at least 50,000 |
| F2 | ROAS (Meta's purchase value ÷ spend) is at least 3.0 |
| F3 | Spend ÷ new customer purchases is ₹525 or less |
| F4 | Spend ÷ first-time visitors is ₹12 or less |

- **The order matters.** The verdicts are tried from the top and the first that fits is used. Without 50,000 impressions an ad can only be P2, Result Awaited or Discarded.
- **Spend, purchases and the other money figures** on a card cover your dates only. The verdict uses the ad's whole life.
- **Shopify orders and revenue** on a card are last-click orders matched to the asset's ads, in your dates.
- **A copy** is an ad with "copy" in its name. An asset whose only ads are copies is never New.
- **Unmatched** lists register assets that have a link but whose id appears in no ad name. It means "not found in an ad name", not "never ran".
- **Ratios** (ROAS, CTR, cost per new customer and so on) are re-divided from the asset's totals.

### Asset Analysis

- **What it answers:** Each asset's result beside its first win, so assets that won and then fell are visible. The result can be read two ways: by the asset's newest ad, or by all its ads combined.
- **Open it:** [Asset Analysis](/user/analytics#asset-analysis)
- **How the data is fetched:** `GET /asset-analysis` (`get_asset_analysis`); one asset's history from `GET /asset-analysis/{asset_id}/iterations` (`get_asset_iterations`). Kept until the next nightly ends.
- **Filters sent with the request:** `basis` (`current` or `overall`), `product` (a master SKU), plus dates, media, account, status, search and lane.
- **Queries:** `_ASSET_ROLLUP`, `_ASSET_WHERE`, `_ASSET_RANK`.
- **Tables read:** `ad_asset_map`, `ad_product_map`, `ad_lifecycle`, `ad_performance_summary`, and the content registers.
- **How the data is updated:** Nightly. Steps `ad_lifecycle`, `ad_asset_map`, `gold_ad_performance`, `asset_sources`. The `ad_asset_map` step ([`refresh_ad_asset_map.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_asset_map.py)) also fills each ad's lifetime reach and first-click revenue and orders.
- **Notes:** The first-click figures trail by one day, because the asset map is built before the night's orders are refreshed.

**How it works**

```flow
(table) `ad_asset_map`: every ad with its asset, verdict, lifetime reach and first-click orders
(table) `ad_product_map`: the product each ad sells; an asset's products are the products of its ads
An asset's ads are numbered from oldest to newest: iteration 1, 2, 3 and so on
(rule) First win = the first iteration rated Winner or Incremental Winner
? Which result is the section reading? (the Current / Overall switch)
- Current: The verdict of the asset's newest ad
- Overall: The ad verdict rules applied to the totals of all the asset's ads, as if they were one ad
? Which lane does the asset go in?
- The result is Incremental Winner: Incremental Winners
- Current reading, won on iteration 1: First Time Ad Winners
- Current reading, won on a later iteration: Retesting Winners
- Overall reading, a Winner with a single ad: First Time Ad Winners
- Overall reading, a Winner with several ads: Retesting Winners
- Anything else: Its result
? Did it win and then fall?
- It has a first win and its result is not a winner: Won then fell
- Otherwise: Not flagged
(screen) Lanes of assets; opening one shows every iteration in date order. Export writes asset, current result and overall result
```

**The rules**

- **Verdict rank**, best first: Incremental Winner, Winner, P0, P1, P2, Result Awaited, Discarded.
- **Current result** = the newest ad's verdict. **Overall result** = the same four tests and limits an ad is judged on, applied to the asset's summed impressions, spend, revenue, new customer purchases and first-time visitors.
- **Overall "Result Awaited"** depends on the newest ad's creation date, not the oldest.
- **An asset with a single ad** has the same current and overall result.
- **The switch changes everything downstream:** the lanes, the result strip, the "Show" filter and "won then fell" all follow the chosen reading.
- **Products** are the products the asset's ads sell. The product filter keeps assets with at least one ad selling that product, on either reading.
- **Frequency** = impressions ÷ reach, summed over the asset's ads. A person reached by two ads of one asset is counted twice, so it reads slightly low.
- **First-click ROAS** uses only the ads that have first-click orders: their first-click revenue ÷ their spend. **First-click ads** says how many of the asset's ads that is, as a count and a share.
- **With dates chosen**, only ads created in those dates are numbered, so "iteration 1" means the first inside the period.
- **Active** means the asset has at least one ad currently running.
- **ROAS** = Meta's purchase value ÷ spend, over the asset's ads. **Cost per new customer** = spend ÷ new customer purchases.
- **The iterations view** ignores the dates and always shows the asset's full history. Each ad shows its own frequency, first-click ROAS and first-click orders.
- **Export** has three columns only: asset, current result, overall result. It follows the filters, and "all rows" writes every matching asset, not only those loaded on screen.

### Untested Assets

- **What it answers:** The creative backlog: assets in the registers that have not run as an ad.
- **Open it:** [Untested Assets](/user/analytics#untested-assets)
- **How the data is fetched:** `GET /untested`, answered by `get_untested_assets`. Kept until the next nightly ends.
- **Queries:** `_UNTESTED_SQL` and `_UNTESTED_COVERAGE_SQL` (one query per media type).
- **Tables read:** `content_asset_register`, `content_graphic_register`, `content_influencer_posts`, `content_iterated_register`, `ad_asset_map`, `cpis_by_sku_utm`.
- **How the data is updated:** Nightly. Step `asset_sources` copies the registers from DAM, CreatorHub and the Google Sheets; `ad_asset_map` matches ads to assets.
- **Notes:** An ad named without its asset id makes its creative look untested.

**How it works**

```flow
(source) The creative registers: videos and graphics from DAM, influencer posts from CreatorHub, older items from Google Sheets
Nightly step `asset_sources` copies them into the `content_*` tables
`ad_asset_map` records which asset ids appear in ad names
For each asset, count the ads that carry its id
? How many ads carry the asset's id?
- None: Untested
- One or more: Matched
The product is read from the asset's name or its product column, and joined to that product's 30-day CPIS row
(screen) The backlog, newest production date first, with tiles for register coverage
```

**The rules**

- **Untested means the id is in no ad name.** An ad named without its asset id makes its creative look untested.
- **Videos** come from three registers (the asset register, iterated and edited content); **graphics** from one; **influencer posts** from CreatorHub. Influencer posts carry no product.
- **Has a link** means the asset's file link is filled in. The DAM tiles count only assets with a link.
- **Order:** the untested view is sorted by production date, newest first. There is no ranking by product sales.
- **The tiles ignore the filters**; they always describe the whole register.

### Campaign Tracker

- **What it answers:** Is each campaign still being given new creative. "Analyse campaign" opens one campaign in depth.
- **Open it:** [Campaign Tracker](/user/analytics#campaign-tracker)
- **How the data is fetched:** `GET /campaign-tracker` (`get_campaign_tracker`) and `GET /campaign-tracker/analysis` (`get_campaign_analysis`). Kept until the next nightly ends.
- **Queries:** `_CAMPAIGN_TRACKER_SQL`, `_CAMPAIGN_ANALYSIS_SQL`.
- **Tables read:** `meta_campaigns`, `meta_adsets`, `meta_ads`, `insights_daily_by_ad`; the analysis also reads `shopify_order_attribution`, `ga4_order_attribution`, `order_customer_type`.
- **How the data is updated:** Nightly. Steps `meta_roster`, `meta_ads_recent`, `silver_meta_entities`, `silver_insights_daily`, `silver_shopify_attribution`, `ga4_attribution`.
- **Notes:** It reads the nightly copy of Meta, not Meta live.

**How it works**

```flow
(table) `meta_campaigns`, `meta_adsets`, `meta_ads` (last night's copy of Meta) and `insights_daily_by_ad`
For each campaign: its ad sets and ads, ads added in the last 7 and 30 days, the newest ad's date, and spend in the last 7 days
(rule) Days since new ad = today − the newest ad's creation date
? Is the campaign going stale?
- It spent in the last 7 days and has had no new ad for more than 14 days, or has no ads: Stale
- Otherwise: Fine
(screen) Campaigns with the longest wait first; "Analyse campaign" opens one in depth
```

**The rules**

- **"New ad" means an ad created**, not an ad that delivered.
- **The 14-day limit** can be changed on the page, from 1 to 365 days.
- **By default only active campaigns** are listed.
- **Analyse campaign** covers yesterday and the 29 days before it unless you choose dates, for one campaign beside up to four others. It shows three views: Meta's own figures, last-click orders (with new-customer orders), and first-click orders from GA4.

### Instagram

- **What it answers:** How each Instagram post performed: reach, likes, comments, engagement.
- **Open it:** [Instagram](/user/analytics#instagram)
- **How the data is fetched:** `GET /instagram`, answered by `get_instagram_posts`. Kept until the next nightly ends. Pictures come through `/instagram/thumb/{shortcode}` and `/instagram/avatar/{username}`.
- **Queries:** Inline SQL in `get_instagram_posts`.
- **Tables read:** `insta_data`; avatars read `raw_dump_instagram`.
- **How the data is updated:** Nightly step `instagram_posts` fetches raw posts. The cleaned table `insta_data` is built by the Instagram flatten job (`app/services/silver/instagram_flatten.py`).
- **Notes:** Fetching raw posts does not rebuild `insta_data`; the flatten job does. A banner shows when `insta_data` is more than 3 days old.

**How it works**

```flow
(source) Instagram, through the Meta API
Nightly step `instagram_posts` saves each post as received in `raw_dump_instagram`
The Instagram flatten job rebuilds `insta_data` in full: one row per post with its reach, views, likes and comments
`get_instagram_posts` filters by account, post type, caption and dates
(rule) Engagement rate = total interactions ÷ reach
? How old is the cleaned table?
- More than 3 days: Warning banner, "consider re-flattening"
- 3 days or less: Green freshness note
(screen) Summary tiles and the post grid
```

**The rules**

- **Engagement rate is based on reach**, not followers, and is recalculated from the totals of the posts shown.
- **The tiles follow the filters**: they add up exactly the posts listed.
- **Pictures** are fetched through the backend and kept for a day; a missing avatar falls back to initials.
- **The freshness date** is the newest row in `insta_data`, not the time the raw posts were fetched.

**Attribution group**

### Last Click UTM

- **What it answers:** Which ad each order's own UTM points to, and how exact the match was.
- **Open it:** [Last Click UTM](/user/analytics#last-click-utm)
- **How the data is fetched:** `GET /last-click-utm` (`get_last_click_utm`), `GET /last-click-utm/name-misses` (`get_name_misses`), `GET /last-click-utm/google-campaign-roas` (`get_google_campaign_roas`). Kept until the next nightly ends.
- **Queries:** Inline SQL with `_channel_sql_predicate` and `_ORGANIC_IG_SQL`; `_NAME_MISS_SQL`, `_NAME_MISS_SUMMARY_SQL`.
- **Tables read:** `shopify_order_attribution`, `ad_lifecycle`, `shopify_customer_analytics`, `meta_ads`, `meta_adsets`, `google_ads_spend_daily`.
- **How the data is updated:** Nightly. Step `silver_shopify_attribution` rebuilds every order's match (`app/services/silver/shopify_ad_attribution.py`), after `silver_meta_entities`, `ad_edit_log` and `silver_shopify`.
- **Notes:** Last click always comes from the order's own UTM, never from GA4.

**How it works**

```flow
(source) Each Shopify order carries the UTM tags of the visit that placed it
Missing tags are filled from the order's last recorded visit
Every night each order is matched again against that night's list of ads, top to bottom, stopping at the first fit
? `utm_content` is an ad id that exists?
- Yes, exactly one ad: Direct match
- No: Try the next step
? `utm_term` is a known ad set?
- The ad's name is found inside that ad set: Matched within the ad set
- An older name of the ad is found (edit history): Matched by edited name
- No ad fits: Ad set matched, ad name failed; credit stays at the campaign
? `utm_campaign` is a known campaign?
- One ad's name fits inside it: Matched within the campaign
- No ad fits: Campaign only
? The name matches exactly one ad anywhere?
- Yes: Matched by ad name
- No: Unmatched
(table) `shopify_order_attribution`: one row per order with its match and how exact it was
(screen) Orders by channel and by match quality, with the list of name misses
```

**The rules**

- **Ambiguity ends a match.** If a value fits more than one ad at any step, the order is left unmatched; it is never guessed.
- **Name comparison** is tried three ways: as written; with "Copy" and numbered suffixes removed; with separators ignored. Outside an ad set, a long partial name may also match.
- **A hand-written correction** (`ad_name_override`) is applied before the ad set step.
- **Google orders** that stay unmatched are tried against Google ads and campaigns.
- **Last click is never taken from GA4.** It comes only from the order's own UTM.
- **Channel** is decided from `utm_source` by the ordered rules shown under Dashboard.
- **Name misses** lists the "ad set matched, ad name failed" orders with up to eight ad names from that ad set, so the name can be fixed.

### First Click

- **What it answers:** What each source, campaign, ad set or ad introduced (first click) beside what it closed (last click).
- **Open it:** [First Click](/user/analytics#first-click)
- **How the data is fetched:** `GET /first-click` (`get_first_click`) and `GET /first-click/daily` (`get_first_click_daily`). Kept until the next nightly ends.
- **Queries:** `_first_click_sql`.
- **Tables read:** The view `shopify_order_clicks`, `ad_token_resolution`, `ad_lifecycle`, and the daily insights tables for spend.
- **How the data is updated:** Nightly. Steps `ga4_attribution` (first click, from GA4), `silver_shopify_attribution` (last click), `ad_token_resolution`, `silver_insights_daily`, `silver_insights_entity`.
- **Notes:** The revenue columns overlap; do not add them. GA4 sees about three quarters of orders, so totals are light while ratios hold. The full guide is under the "First Click" tab of this page.

**How it works**

```flow
(source) GA4 records every visit; Shopify records every order
For each order, GA4's first visit by the same browser is taken as the first click
It is joined to the order by order name (GA4's transaction id)
(rule) The last click is our own UTM match, never GA4's
The first click's ad token is turned into an ad (`ad_token_resolution`)
? What is the token?
- An ad id: That ad
- A name only one ad has: That ad
- A name several ads share, and only one ever spent: That ad
- A name several ads share otherwise: Left unresolved
- An unfilled placeholder or another tool's token: Left unresolved
? Do both ends of the order resolve?
- Both: The order is paired and counted
- Only one: Reported as unpaired, outside the table
(rule) The first click side gets the order's full value, and so does the last click side
(screen) One row per source, campaign, ad set or ad, with first-click and last-click revenue side by side
```

**The rules**

- **The two revenue columns overlap.** Add orders within one column; never add the two columns together.
- **Reattributed orders** are those whose first source differs from their last source.
- **Two ways to set the dates.** "Order" (the default) places both sides by order date. "First touch" places the first side by the date of the first visit, which suits long-running ads.
- **ROAS** = that side's revenue ÷ spend in the period, shown only when spend is at least ₹1,000.
- **GA4 sees about three quarters of orders**, so totals are light while ratios hold.
- **Days to convert and sessions** are averaged over the first-click side's orders.

### Customer Journey

- **What it answers:** The sequence of touches behind one order or one customer.
- **Open it:** [Customer Journey](/user/analytics#customer-journey)
- **How the data is fetched:** `GET /customer-journey` (`get_customer_journey`), kept until the next nightly ends; one customer from `GET /customer-journey/{customer_id}` (`get_customer_journey_detail`), not kept.
- **Queries:** Inline SQL built from `_JOURNEY_ORDER_COLUMNS` and `_JOURNEY_JOIN`.
- **Tables read:** `shopify_order_attribution`, `shopify_customer_analytics`.
- **How the data is updated:** Nightly. Steps `silver_shopify`, `silver_shopify_attribution`.

**How it works**

```flow
(table) `shopify_order_attribution`: every order with its matched ad
Each order is joined to its customer's profile in `shopify_customer_analytics`
Filters: customer group (RFM), match quality, matched orders only, orders with a known customer, search
(screen) The order list, newest first
You open one customer
`get_customer_journey_detail` reads the profile and every order of that customer, newest first
(screen) The customer's orders in sequence and the ads that touched them
```

**The rules**

- **One touch per order.** The journey is the customer's orders in date order, each with its last-click ad. It is not a list of every visit.
- **Ads touched** is the distinct list of matched ad names across the customer's orders.
- **The customer group** comes from Shopify's customer analytics; orders with none are shown as "Unknown".
- **The list is kept until the next nightly ends; one customer's detail is read fresh each time.**

### Landing Page Analysis

- **What it answers:** How each landing page performs through the funnel, with last-click revenue.
- **Open it:** [Landing Page Analysis](/user/analytics#landing-page)
- **How the data is fetched:** `GET /landing-pages` (`get_landing_pages`), kept until the next nightly ends; a page's ads from `GET /landing-pages/{path}/ads` (`get_landing_page_ad_breakdown`), not kept.
- **Queries:** `_LANDING_PAGE_SQL`, `_LP_LAST_CLICK_SQL`, `_LP_LAST_CLICK_PATH_SQL`, the gender and page-type filters `_LANDING_PAGE_MEN_SQL`, `_LANDING_PAGE_WOMEN_SQL`, `_LANDING_PAGE_GENDER_OTHER_SQL`, `_LANDING_PAGE_TYPE_OTHER_SQL`.
- **Tables read:** `landing_page_sessions_daily`, `ga4_daily_landing`, `ga4_order_attribution`, `shopify_order_attribution`, `landing_page_ad_breakdown_30d`, `ad_lifecycle`.
- **How the data is updated:** Nightly. Steps `ga4_landing`, `ga4_attribution`, `silver_shopify_attribution`, `landing_page_gold`.
- **Notes:** The GA4 steps need the Google service account; without it they fail and GA4 columns go stale.

**How it works**

```flow
(source) Shopify sessions, GA4 landing page data, and GA4's record of each order's landing page
Every address is reduced to a path: site name, query and trailing slash removed
(table) `landing_page_sessions_daily` (Shopify, last 90 days) and `ga4_daily_landing` (GA4)
The two are joined on the path, keeping pages that only one of them knows
Last-click orders and revenue are added from each order's landing page
? What type of page is it?
- Starts with `/collections`: Collection
- Starts with `/products`: Product
- `/`: Home
- Starts with `/pages`: Page
- Anything else: Other
(screen) One row per page: sessions from both sources, the funnel, and last-click revenue
```

**The rules**

- **Funnel rates (GA4):** product view to cart, cart to checkout, checkout to purchase; each is the later step ÷ the earlier step.
- **Conversion %** = GA4 purchases ÷ GA4 sessions. **Revenue per session** = last-click revenue ÷ GA4 sessions.
- **Sessions delta** = GA4 sessions − Shopify sessions, shown so the two sources can be compared.
- **Last-click revenue** uses the Shopify order value, and GA4's value only when Shopify's is missing.
- **Men or women** is read from the address, or from the product's Shopify tag for product pages. When both fit, women wins.
- **The channel filter** applies to the last-click columns only; sessions are not filtered by it.
- **Totals** cover every page that matches the filters, not only the rows on screen.

**Product group**

### Ads Analyse

- **What it answers:** Everything about every ad, ad set and campaign: the full table with all filters and metrics, and a verdict per row.
- **Open it:** [Ads Analyse](/user/analytics#ads-analyse)
- **How the data is fetched:** `GET /ads-analyse` (`get_ads_analyse`) for ads; `GET /ads-analyse/rollup` (`get_ads_analyse_rollup`) for ad sets and campaigns; also `/ads-analyse/rollup/scalable-creatives` and `/ads-analyse/launches`. Kept until the next nightly ends, and loaded in advance when the backend starts.
- **Queries (ads):** `_ads_analyse_rows_sql`, `_ads_analyse_totals_sql`, `_ads_analyse_summary_sql`, `_DELIVERED_ADS_SQL`, `_DELIVERY_TOTALS_SQL`, `_REACH_ANCHOR_SQL`, `_REACH_RECENT_TWO_SQL`, `_BUDGET_TYPE_SQL`.
- **Queries (ad sets and campaigns):** `_rolling_metrics_sql`, `_rolling_lc_sql`, `_rolling_unique_reach_sql`, `_ROLLUP_SHOPIFY_SQL`, `_ROLLUP_REACH_SQL`, `_ncp_rollup_sql`, `_customer_mix_sql`, `_decision_sql`, `_action_sql`.
- **Tables read:** `ad_performance_summary`, `insights_daily_by_ad`, `ad_lifecycle`, `ad_daily_external`, `ad_reach_cumulative`, `ad_asset_map`, `ad_media`, `meta_adsets`, `meta_campaigns`, `shopify_order_attribution`, `shopify_sales`, `order_customer_type`.
- **How the data is updated:** Nightly. Steps `meta_insights_15d`, `meta_insights_lifetime`, `meta_reach_cumulative`, `meta_reach_windows`, `silver_insights_daily`, `ad_metrics_sync`, `ad_lifecycle`, `silver_shopify_attribution`, `gold_ad_performance`.
- **Notes:** Ads use the Winner and Discarded categories. Ad sets and campaigns use a different verdict: Scale, Pause, Monitor or Report (`_decision_sql`).

**How it works: ads**

```flow
(table) `ad_performance_summary` and `ad_lifecycle`: one row per ad
? Which dates are you filtering on?
- Created: Ads created in the dates
- First seen: Ads first seen delivering in the dates
- Delivery: Only ads with at least one impression in the dates
In delivery mode every figure is re-added from the daily tables for those dates, and every ratio is rebuilt from the new sums
Shopify orders and revenue always come from our own last-click match
Reach is taken from Meta's de-duplicated snapshots; it is never added across days
(screen) The ad table with its verdict tiles and KPI strip
```

**How it works: ad sets and campaigns**

```flow
(table) `insights_daily_by_adset` or `insights_daily_by_campaign`, with last-click revenue
Last-click ROAS is worked out for the last 3 days and the last 7 days of data
? Are both ROAS figures known?
- No: Unrated (not enough recent data)
- Yes: Go on
? Where do the 3-day and 7-day ROAS sit?
- Both above 2.5: Scale
- Both below 1.5: Check the cost per first-time visitor
- 7-day below 1.5 but 3-day at or above it: Monitor (may be recovering)
- Anything else: OK
? Both below 1.5: is the cost per first-time visitor above the account's limit?
- Above in both periods: Pause
- Within the limit in both periods: Report
- Mixed, or not known in one: Monitor
(screen) The ad set or campaign table with a verdict on each row
```

**The rules**

- **Two verdict systems.** Ads carry Winner, P0, Discarded and so on (see Creative Testing). Ad sets and campaigns carry Scale, Pause, Monitor, Report, OK or Unrated. Do not mix them.
- **"Last 3 days" ends on the newest day of data**, not today.
- **Last-click revenue for an ad set** needs the order's `utm_term` to be that ad set's id and its source to be Meta. For a campaign it uses the matched campaign.
- **Spent but earned nothing** counts as ROAS 0. **No spend at all** is Unrated.
- **CBO or ABO:** CBO when the campaign holds the budget; ABO when the ad set does.
- **Incremental reach** = the newest reach snapshot − the one before the period, never below zero.
- **Scalable creatives** counts the ads in the ad set or campaign that pass all four: last-click ROAS above 2.0, new-customer ROAS above 2.5, cost per new customer below ₹525, and cost per first-time visitor below the account's limit.
- **Totals** are re-divided from sums in delivery mode. In lifetime mode ROAS and CTR are averages across ads.
- **Columns with no daily source** (add to cart, checkout, engagement) are blank in delivery mode.

### CPIS

- **What it answers:** Cost Per Item Sold: what it cost in ads to sell one unit of each product, beside its margin, creative backlog and stock.
- **Open it:** [CPIS](/user/analytics#cpis)
- **How the data is fetched:** Kept until the next nightly ends.

| Request | Function | Used for |
| --- | --- | --- |
| `GET /cpis-utm` | `get_cpis_utm` | Main table and KPI tiles |
| `GET /cpis-utm/untagged-ads` | `get_cpis_untagged_ads` | "Ads to tag by hand" list |
| `POST /cpis-utm/spend-trends` | `get_cpis_utm_spend_trends` | Spend trend lines |
| `GET /cpis-utm/daily-series` | `get_cpis_utm_daily_series` | "Spend and orders, day by day" chart |
| `GET /cpis-utm/data-freshness` | `get_cpis_utm_data_freshness` | "data through" caption |
| `GET /cpis/{master_sku}/ads` | `get_cpis_matched_ads` | Ads matched to one product |
| `GET /cpis/{master_sku}/landing-pages` | `get_cpis_landing_pages` | Landing pages for one product |

- **Queries:** Inline SQL in `get_cpis_utm`, with `_cpis_reconciliation_sql`, `_cpis_placement_sql`, `_CPIS_ROUTES_SQL`, `_CPIS_UNTAGGED_ADS_SQL`, `_PRODUCT_LANDING_SQL`. Spend trends are in `app/services/analytics_trends.py`.
- **Tables read:** `cpis_sku_context`, `cpis_by_sku_utm` (last 7, 30, 90 days), `cpis_by_sku_daily` (custom dates), `cpis_value_weighted_daily` (value-weighted split), `cpis_sku_ad_daily`, `sku_sales_daily`, `insights_daily_by_ad`, `ad_lifecycle`, `ad_product_map`, `ad_landing_map`, `ad_media`, `ad_asset_map`, `master_sku_returns`, `shopify_orders`, and the content registers.
- **How the data is updated:** Nightly, in this order: `cpis_sku_context`, `ad_product_map`, `silver_cpis_daily`, `silver_cpis_sku_ad`, `silver_cpis_utm`, `cpis_value_weighted`, `silver_cpis_by_sku`, then `sku_page_map`. The spend allocation rules are in `app/services/gold/cpis.py` and `app/services/gold/cpis_value_weighted.py`. Landing links are also filled hourly.
- **Notes:** "Ads that name it" spend double-counts across products; never add it up. The columns IP DOQ and Replenish are manual and stale.

**How it works**

```flow
(source) Meta spend per ad per day; Shopify orders with their line items
(rule) Every variant code is reduced to its master SKU; each CPIS row is one master SKU
? Which product is this ad for?
- Its asset has exactly one product: That product
- Its name holds exactly one product code: That product
- A manual tag exists: That product
- None of these: Untagged; the landing page decides
? Where does the ad's spend go?
- The ad has a product, or its page stands for one product: Direct, the whole spend to that product
- Any other page: Shared across the orders that page's ads brought
- A shared page with no orders, or an ad with no link: Fallback, shared across every order in the period
- A period with no orders at all: Unplaced, reported and never hidden
? How is shared spend split?
- Equal per order: Equally between orders, then by line value inside each order
- Value-weighted: By each product's share of revenue in the ad's day
(table) `cpis_by_sku_utm` (last 7, 30, 90 days), `cpis_by_sku_daily` (custom dates), `cpis_value_weighted_daily`
(rule) Cost per unit = spend given to the product ÷ units sold
(screen) One row per product: cost per unit, margin headroom, creative backlog and stock
```

**The rules**

- **An order counts** when its `utm_content` is an ad id we know, it is not voided, and the line has a price above zero (free gifts are left out).
- **An asset or ad name that holds several products is never split.** It goes to a manual tag, or to the landing page rule.
- **A page stands for one product** when it is a product page, or a page that lists exactly one master SKU.
- **Break-even cost** is the product's contribution, taken as a fixed share of its selling price. **Headroom** = break-even − cost per unit.
- **ROAS** = attributed revenue ÷ spend. **ACoS** = spend ÷ revenue. **Net ROAS** allows for the product's return rate.
- **DoQ** = average units sold per day over 30 days. **DOH** = units in stock ÷ DoQ.
- **Halo sale %** = the other products in the same baskets ÷ (attributed + halo) sales.
- **"Ads that name it" spend** counts an ad for every product it sold, so it double-counts across products. Never add it up.
- **Reconciliation strip:** Meta's total spend against the spend placed on products. The gap is split into ads we do not know, ads that brought no order, and timing lag.
- **Ads to tag by hand** lists spending ads with no product, largest spend first.
- **Export** writes the table's columns only, in the table's order and under its headings, as plain numbers. It follows the attribution and match toggles. "In-Stock" is the in-stock variant count alone, and "Spend Trend" is its percentage change, blank for rows that were never on screen.

### CPIS v2

- **What it answers:** How many creatives each campaign needs this month, and how many to make each week.
- **Open it:** [CPIS v2](/user/analytics#cpis-v2)
- **How the data is fetched:** `GET /cpis-v2`, answered by `get_cpis_v2`. Kept until the next nightly ends.
- **Queries:** Inline SQL in `get_cpis_v2`. The rules and the campaign-to-product list are in `app/services/cpis_v2.py`.
- **Tables read:** `meta_campaigns`, `meta_adsets`, `insights_daily_by_campaign`, `insights_daily_by_ad`, `ad_performance_summary`, `ad_asset_map`, `ad_product_map`, `inventory_variant_current`, `cpis_sku_context`, `sku_sales_daily`.
- **How the data is updated:** Nightly. Steps `silver_meta_entities`, `silver_insights_entity`, `gold_ad_performance`, `ad_asset_map`, `ad_product_map`, `cpis_sku_context`, `silver_cpis_daily`. Stock (`inventory_variant_current`) is refreshed hourly.
- **Notes:** The campaign-to-product assignments are fixed in the code; changing them is a code change.

**How it works**

```flow
(table) Campaign budgets and spend, CPM over the last 30 days, live creatives, stock and 30-day product sales
The campaign-to-product plan is read from the code: each product is a hero, or in rotation A or B
? Can the campaign take new creatives?
- Not active: 0, "Paused"
- It has products but none passes the stock rule: 0, "No SKU passes stock rule"
- No CPM yet: 0, "No CPM yet"
- Spent less in 7 days than one creative needs: 0, "Not spending"
- Otherwise: Go on
(rule) Creatives needed = weekly budget ÷ the cost of 50,000 impressions, kept between 3 and 50
(rule) Gap = needed − live creatives still under test
? How is the month spread over four weeks?
- Every week: A quarter of the need
- Weeks 1 and 2: Plus half of the gap each
Within a week: heroes every week, rotation A in weeks 1 and 3, rotation B in weeks 2 and 4
(screen) Creatives to make per campaign, per week and per product
```

**The rules**

- **50,000 impressions** is what a creative needs to be judged. Its cost = 50 × the campaign's CPM.
- **Weekly budget** = the campaign's daily budget × 7, or the sum of its active ad sets' budgets.
- **Stock rule:** a product is eligible when it is a hero, or more than 65% of its variants are in stock.
- **A live creative** is an asset whose ads in the campaign spent at least ₹100 in the last 7 days. It is **judged** once it has 50,000 lifetime impressions, and **under test** until then.
- **Within a week**, a scheduled hero gets two creatives and any other scheduled product one; the rest are shared by each product's 30-day sales.
- **Weeks** are the first four Mondays of the month. The month's figure is the sum of the four weeks.
- **Choosing another month** only changes the week labels; the figures always use today's data.

### Meta Hypothesis

- **What it answers:** The team's register of hypothesis tests and their results.
- **Open it:** [Meta Hypothesis](/user/analytics#meta-hypothesis)
- **How the data is fetched:** `GET /meta-hypotheses` (`get_meta_hypotheses`), kept for 10 minutes. The form's search uses `GET /meta-hypotheses/entity-search`; saving uses `POST /meta-hypotheses`, which clears the kept answer.
- **Queries:** `_HYPOTHESIS_SQL`, `_ENTITY_SEARCH_SQL`.
- **Tables read:** `meta_hypothesis_tests`, `meta_campaigns`, `meta_adsets`.
- **How the data is updated:** When someone saves the "Add hypothesis" form. It is not part of the nightly. The older sheet copy, [`scripts/ingest_meta_hypotheses.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_meta_hypotheses.py), is run by hand only.

**How it works**

```flow
Someone fills in the "Add hypothesis" form
The form's search finds the campaign or ad set in last night's copy of Meta
? Is the form valid?
- Hypothesis, category and primary KPI are filled in: Go on
- Something required is missing or too long: Rejected with a message
? Does the chosen campaign or ad set exist?
- Yes: Saved with Meta's own name for it
- No: Rejected
(table) `meta_hypothesis_tests`: one row per test
The kept answer is cleared, so the new row shows at once
(screen) The register, with counts by category, status and result
```

**The rules**

- **Status and result are typed in, not calculated.** The dashboard stores what the team records.
- **A new test** starts as "Ongoing" and is dated the day it is saved.
- **The counts by category, status and result** cover the whole register, whatever filters are applied to the list.
- **Older rows** came from the team's sheet and were matched to a campaign or ad set by name.
- **The Monthly Report** counts the tests dated in each month from this table.

**Explore group**

### Shopify Analytics

- **What it answers:** Customer acquisition day by day, built to agree with Shopify's own report.
- **Open it:** [Shopify Analytics](/user/analytics#shopify-analytics)
- **How the data is fetched:** `GET /shopify-analytics`, answered by `get_shopify_analytics`. Kept until the next nightly ends.
- **Queries:** `_SHOPIFY_DAY_SQL`, `_SHOPIFY_DAY_DERIVED_SQL`, `_SHOPIFY_CHANNEL_SQL`, `_SHOPIFY_CUSTOMERS_SQL`.
- **Tables read:** `shopify_sales_daily`, `shopify_sales`, `shopify_orders`.
- **How the data is updated:** Nightly. Steps `shopify_daily`, `silver_shopify`. The manual job "Shopify refresh (manual)" rebuilds the same tables on demand.

**How it works**

```flow
(source) Shopify's own sales report, copied each night
(table) `shopify_sales_daily`: one row per day, exactly as Shopify reports it
? Include return orders?
- No (the default): Shopify's daily report is used, so the page agrees with Shopify by construction
- Yes: Figures are rebuilt from the order-level table `shopify_sales`; customer counts are not available in this view
A comparison period of the same length, ending 364 days earlier, is read so weekdays line up
Customers in the period are counted from the orders themselves
(screen) Day-by-day table, totals, channel split and the comparison
```

**The rules**

- **The Return Prime return channel is left out by default**, as Shopify's report does.
- **New customers** are added across days, because a customer is new only once.
- **Returning rate** = returning buyers ÷ all buyers in the period. It counts people, not orders.
- **AOV** in the totals is weighted by orders, not averaged across days.
- **Units per order** = units ordered ÷ orders.
- **Channel share** = the channel's sales ÷ all sales.
- **Two freshness dates:** the sales report's newest day, and the newest order. If fewer than 99% of the period's orders are matched, the order date is pulled back a day.

### Shopify Explorer

- **What it answers:** Any cut of Shopify data: pick a dataset, then dimensions and measures.
- **Open it:** [Shopify Explorer](/user/analytics#shopify-explorer)
- **How the data is fetched:** `GET /shopify-explorer/schema` lists what can be picked; `POST /shopify-explorer/query` (`query_shopify_explorer`) runs it. Not kept.
- **Queries:** Built for each request from the choices made; there is no fixed query.
- **Tables read:** `shopify_sessions`, `shopify_sales`, `shopify_orders`, `shopify_customer_analytics`, `shopify_discounts`, `shopify_inventory`.
- **How the data is updated:** Nightly. Steps `shopify_daily`, `silver_shopify`.

**How it works**

```flow
The page asks the backend which datasets, dimensions and measures can be picked
You choose a dataset, dimensions, measures and dates
? Is every choice on the allowed list?
- Yes: Go on
- No, or no measure chosen: Rejected
The backend builds the query from its own fixed expressions; nothing you type becomes part of the query
Rows are grouped by the dimensions, sorted by the first measure, and cut at 1,000
(screen) The result table, ready to export
```

**The rules**

| Dataset | Table |
| --- | --- |
| Sessions | `shopify_sessions` |
| Sales | `shopify_sales` |
| Orders | `shopify_orders` |
| Customer analytics | `shopify_customer_analytics` |
| Discounts | `shopify_discounts` |
| Inventory | `shopify_inventory` |

- **Measures** are counts or sums. There are no averages; divide two measures yourself.
- **The date filter** applies only to datasets that have a day.
- **At most 1,000 rows** come back (200 unless you ask for more). The answer is not kept; every run reads the tables.

### Meta Explorer

- **What it answers:** Any cut of Meta data at ad, ad set or campaign level.
- **Open it:** [Meta Explorer](/user/analytics#meta-explorer)
- **How the data is fetched:** `GET /meta-explorer/schema` and `POST /meta-explorer/query` (`query_meta_explorer`). Not kept.
- **Queries:** Built for each request from the choices made.
- **Tables read:** `ad_lifecycle`, `adset_insights`, `campaign_insights`.
- **How the data is updated:** Nightly. Steps `meta_insights_lifetime`, `silver_insights_tables`, `ad_lifecycle`.
- **Notes:** Demographic and placement breakdowns are not fetched from Meta.

**How it works**

```flow
The page asks the backend what can be picked
(rule) The list is read from the tables' own columns each time: number columns are measures; text, date and yes/no columns are dimensions
You choose a level (ad, ad set or campaign), dimensions, measures and dates
? Is every choice on the list?
- Yes: Go on
- No, or no measure chosen: Rejected
The backend builds the query; every measure is a sum
Rows are grouped, sorted by the first measure, and cut at 1,000
(screen) The result table, ready to export
```

**The rules**

| Level | Table | Dates |
| --- | --- | --- |
| Ad | `ad_lifecycle` | None; figures are since 1 January 2026 |
| Ad set | `adset_insights` | Filtered on the row's start date |
| Campaign | `campaign_insights` | Filtered on the row's start date |

- **Every measure is summed.** Summing a ratio column (ROAS, CTR, frequency) gives a meaningless number; sum the parts and divide.
- **Reach must not be added** across rows.
- **A new column in a table appears here by itself**, with no code change.
- **At most 1,000 rows** come back (200 unless you ask for more). The answer is not kept.

## 7. Daily and weekly routine

### Every morning

1. Run `.venv/bin/python scripts/check_cron_status.py --limit 5 --show-steps` to see recent runs and any failed step.
2. Or query the record directly: `.venv/bin/python scripts/dbq.py "SELECT run_started, status, n_steps_ok, n_steps_fail FROM cron_run_log ORDER BY run_started DESC LIMIT 5"`.
3. A status of `partial` means some steps failed. Find the section's step names in its entry below and check those.
4. In the dashboard, date presets are anchored on the newest day the data covers. If that day is more than two days old, the nightly did not finish.

### Every week

1. Open each section with the last 7 days and confirm it loads and shows yesterday.
2. In CPIS, review "Ads to tag by hand".
3. In Last Click UTM, note the share of unmatched orders; a jump means an ad naming or UTM change.
4. Load landing page links for new ads from a Meta Ads Manager export.
5. Review open pull requests on GitHub.

### Every month

1. Upload the Kwikchat spend file for the month.
2. Check the Meta and Google tokens have not expired.
3. Check database size and load in Supabase.

## 8. When something looks wrong

| What you see | Likely cause | What to do |
| --- | --- | --- |
| Every section stops at an old date | The nightly failed or did not start | Check `cron_run_log`; re-run the nightly from GitHub Actions with "force refresh" ticked |
| One section is stale, others are fine | One build step failed | Find the section's step names in part 6, read that step's error in `cron_run_log`, re-run the script |
| Hourly Tracker stops moving | The hourly job stopped chaining | Open GitHub Actions, "Hourly Tracker ingest", and run it once by hand |
| Spend looks too low | A source token expired, or Kwikchat is still a placeholder | Check the fetch steps; upload the Kwikchat file |
| A fix does not show on the page | The old answer is still kept | Wait for the next nightly, or restart the backend service; then hard-reload the browser |
| A section is slow or times out | A heavy job is running on the database | Run heavy scripts outside working hours |
| GA4 columns are blank | The Google credential expired | Renew it and update the GitHub secret |
| A new creative is missing | Its ad name lacks the asset id, or the register copy failed | Check the ad name and the `asset_sources` step |
| Every scheduled job fails within seconds and no step runs | GitHub has locked the account over billing | An organisation owner settles it under Settings, Billing and plans; then run the hourly job once by hand and the nightly with "force refresh" |
| The live tracker's audience cards add up to less than the spend at the top | A small part of Meta spend belongs to no audience type; today's two reads are also minutes apart | Read the note under the cards; compare a closed day, not today |
| An edit to a document does not show in Documentation | Documents are built when the dashboard deploys | Merge the edit to `master` and wait for the deploy |

Compare ad spend against Meta's account-level figures for the exact same dates, not against an Ads Manager screenshot.

## 9. Glossary

| Term | Meaning |
| --- | --- |
| AOV | Average order value: sales divided by orders |
| ASP | Average selling price: sales divided by units |
| MER | Store sales divided by all ad spend |
| AMER, Acquisition MER | New-customer revenue divided by ad spend |
| ROAS | Revenue credited to ads divided by their spend |
| CAC | Ad spend divided by new customers |
| NCP | New customer purchases, as Meta reports them |
| CPIS | Cost Per Item Sold: ad spend given to a product divided by its units sold |
| Master SKU | The product code without colour and size |
| DoQ | Daily order quantity: units sold per day |
| DOH | Days of stock on hand: units in stock divided by DoQ |
| UTM | The tags on a link that say which ad or channel a visit came from |
| Last click | The ad named on the order's own UTM |
| First click | The first visit GA4 recorded for the customer before the order |
| Raw, cleaned, report-ready | The three layers of tables; also called bronze, silver and gold in the code |
| Nightly | The daily refresh job |
| Step | One script inside the nightly, recorded by name in `cron_run_log` |

## 10. Other pages

| Page | What it is for |
| --- | --- |
| [Assistant](/user/assistant) | Ask questions of the same data in plain language |
| [Documentation](/user/docs) | This knowledge base, the SOP, the Claude connector guide and the First Click guide, with a search across all four |
| [Help](/user/analytics#help) | Short articles on definitions, attribution and freshness; each section's "?" opens its article |
| `/fetch` | Start an ingest by hand; rebuild three CPIS tables |
| `/cron` | Scheduler and sync status |
| `/errors` | Error logs and failed jobs |
| `/schema` | Browse tables and raw fields |
