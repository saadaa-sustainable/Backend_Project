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
| Refresh Meta audience and budgets | [`fetch_tracker_meta.py --days 1`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_tracker_meta.py) | `tracker_meta_audience`, `tracker_meta_budget` |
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

Each entry has the same parts: what it answers, a link to open it, how the data is fetched (the request, the backend function, how long the answer is kept), the named queries, the tables read, and what updates the data.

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

### Hourly Landing Pages

- **What it answers:** The same hourly question, one level down: per landing page.
- **Open it:** [Hourly Landing Pages](/user/analytics#hourly-landing)
- **How the data is fetched:** `GET /landing-hourly`, answered by `get_landing_hourly`. Kept for 2 minutes.
- **Queries:** `_LANDING_HOURLY_PAGES_SQL`, `_LANDING_HOURLY_HOURS_SQL`, `_LANDING_HOURLY_SOURCES_SQL`, `_LANDING_HOURLY_TOTAL_SQL`, `_LANDING_COVERAGE_SQL`, `_LANDING_FRESHNESS_SQL`, `_LANDING_SPEND_ALL_SQL`, `_LANDING_STORE_SQL`.
- **Tables read:** `hourly_landing_tracker`, `landing_store_totals`, `hourly_campaign_tracker`.
- **How the data is updated:** Hourly ingest, step "Refresh hourly landing pages" ([`refresh_hourly_landing.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_hourly_landing.py)).
- **Notes:** Meta ROAS and Shopify ROAS are shown side by side and measure different things. A red "Stale" banner shows when the data is more than an hour old.

### Landing Pages by Ads

- **What it answers:** What each ad's intended landing page earned, wherever the checkout happened.
- **Open it:** [Landing Pages by Ads](/user/analytics#landing-by-ads)
- **How the data is fetched:** `GET /landing-creatives` (also served as `/landing-ads`), answered by `get_landing_ads`. Kept for 2 minutes. The page re-fetches every 15 minutes.
- **Queries:** `_LANDING_ADS_SQL`, `_LANDING_ADS_HOURS_SQL`, `_LANDING_ADS_TOTAL_SQL`, `_LANDING_STORE_SQL`.
- **Tables read:** `hourly_ad_tracker`, `ad_landing_map`, `ad_landing_seen`, `ad_lifecycle`, `ad_media`, `landing_store_totals`.
- **How the data is updated:** Hourly ingest, steps "Refresh hourly landing pages" and "Fill missing ad landing links". `ad_lifecycle` and `ad_media` are nightly (`ad_lifecycle`, `silver_ad_media`). Landing links for new ads may need the manual import.
- **Notes:** "Last N days" means complete days ending yesterday.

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

### Monthly Report

- **What it answers:** The team's monthly KPIs against their targets.
- **Open it:** [Monthly Report](/user/analytics#monthly-report)
- **How the data is fetched:** `GET /monthly-report`, answered by `get_monthly_report`. Kept until the next nightly ends.
- **Queries:** `_MONTHLY_SQL`.
- **Tables read:** `insights_daily_by_ad`, `insights_daily_by_campaign`, `meta_account_reach_monthly`, `shopify_sales_daily`, `order_customer_type`, `google_ads_spend_daily`, `kwikchat_spend_daily`, `ad_asset_map`, `ad_performance_summary`, `meta_hypothesis_tests`.
- **How the data is updated:** Nightly. Steps `silver_insights_daily`, `silver_insights_entity`, `silver_shopify`, `order_customer_type`, `ad_asset_map`, `gold_ad_performance`, `google_ads_api`. Kwikchat spend is uploaded by hand.
- **Notes:** The targets are fixed in the code beside `_MONTHLY_SQL`. Changing one is a code change.

### Live P&L

- **What it answers:** Is the day paying: sales down to contribution margin, hour by hour.
- **Open it:** [Live P&L](/user/analytics#live-pnl)
- **How the data is fetched:** The same request as Hourly Tracker: `GET /hourly-tracker`, answered by `get_hourly_tracker`. Kept for 2 minutes. The statement itself is calculated in the browser.
- **Queries:** `_HOURLY_TRACKER_SQL`, `_RETURN_PRIME_HOURLY_SQL`.
- **Tables read:** `hourly_campaign_tracker`, `return_prime_requests`.
- **How the data is updated:** Hourly ingest, step "Fetch".
- **Notes:** The cost assumptions (COGS, logistics, coin cost and others) are saved in each person's browser, so two people can see different margins.

### Comparative Analysis

- **What it answers:** Is today normal. One day against yesterday, the same weekday last week and the same date last month, for products or landing pages.
- **Open it:** [Comparative Analysis](/user/analytics#comparative)
- **How the data is fetched:** `GET /dashboard/comparative`, answered by `get_dashboard_comparative`. Kept for 5 minutes.
- **Queries:** `_COMPARATIVE_SQL` (one query per view: products, landing pages by GA4, landing pages by Shopify).
- **Tables read:** `cpis_by_sku_daily`, `ga4_daily_landing`, `landing_page_sessions_daily`.
- **How the data is updated:** Nightly. Steps `silver_cpis_daily`, `ga4_landing`, `landing_page_gold`.

### Blended MER

- **What it answers:** Store revenue over all paid spend, with no attribution involved.
- **Open it:** [Blended MER](/user/analytics#blended-mer)
- **How the data is fetched:** `GET /dashboard/blended-mer` (`get_dashboard_blended_mer`) for the top band and `GET /dashboard/mer-by-period` (`get_dashboard_mer_by_period`) for the period table. Kept for 5 minutes.
- **Queries:** `_BLENDED_MER_SQL`, `_MER_BY_PERIOD_SQL`.
- **Tables read:** `shopify_sales_daily`, `insights_daily_by_ad`, `google_ads_spend_daily`, `kwikchat_spend_daily`.
- **How the data is updated:** Nightly. Steps `silver_shopify`, `silver_insights_daily`, `google_ads_api`. Kwikchat spend is uploaded by hand; until then it is a flat placeholder.
- **Notes:** MER is Shopify total sales divided by Meta, Google and Kwikchat spend together.

**Creative group**

### Creative Testing

- **What it answers:** How each creative asset tested in the chosen dates performed, counted once per asset, with its verdict.
- **Open it:** [Creative Testing](/user/analytics#creative-testing)
- **How the data is fetched:** `GET /creative-testing` (`get_creative_testing`); a card's ads come from `GET /creative-testing/{asset_id}/ads` (`get_creative_testing_ads`). Kept until the next nightly ends.
- **Queries:** Built from the parts `_CT_BASE`, `_CT_AGG`, `_CT_WINDOW_METRICS`, `_CT_WINDOW_SHOPIFY`, `_CT_ASSET_DATES`, `_CT_CATEGORY`, `_CT_IS_NEW`, plus `_CT_UNMATCHED_SQL` and `_CT_ADS_SQL`.
- **Tables read:** `ad_asset_map`, `ad_performance_summary`, `ad_lifecycle`, `insights_daily_by_ad`, `ad_media`, `ad_thumbnails`, `shopify_order_attribution`, `content_asset_register`, `content_graphic_register`, `content_influencer_posts`.
- **How the data is updated:** Nightly. Steps `asset_sources`, `ad_lifecycle`, `asset_id_recovery`, `ad_asset_map`, `gold_ad_performance`, `silver_ad_media`.
- **Notes:** The verdict (Winner, P0, P1, P2, Discarded and so on) is set per ad when `ad_lifecycle` is built, in `app/services/silver/ad_lifecycle.py`.

### Asset Analysis

- **What it answers:** Each asset's current result beside its first win, so assets that won and then fell are visible.
- **Open it:** [Asset Analysis](/user/analytics#asset-analysis)
- **How the data is fetched:** `GET /asset-analysis` (`get_asset_analysis`); one asset's history from `GET /asset-analysis/{asset_id}/iterations` (`get_asset_iterations`). Kept until the next nightly ends.
- **Queries:** `_ASSET_ROLLUP`, `_ASSET_WHERE`, `_ASSET_RANK`.
- **Tables read:** `ad_asset_map`, `ad_lifecycle`, `ad_performance_summary`, and the content registers.
- **How the data is updated:** Nightly. Steps `ad_lifecycle`, `ad_asset_map`, `gold_ad_performance`, `asset_sources`.

### Untested Assets

- **What it answers:** The creative backlog: assets in the registers that have not run as an ad.
- **Open it:** [Untested Assets](/user/analytics#untested-assets)
- **How the data is fetched:** `GET /untested`, answered by `get_untested_assets`. Kept until the next nightly ends.
- **Queries:** `_UNTESTED_SQL` and `_UNTESTED_COVERAGE_SQL` (one query per media type).
- **Tables read:** `content_asset_register`, `content_graphic_register`, `content_influencer_posts`, `content_iterated_register`, `ad_asset_map`, `cpis_by_sku_utm`.
- **How the data is updated:** Nightly. Step `asset_sources` copies the registers from DAM, CreatorHub and the Google Sheets; `ad_asset_map` matches ads to assets.
- **Notes:** An ad named without its asset id makes its creative look untested.

### Campaign Tracker

- **What it answers:** Is each campaign still being given new creative. "Analyse campaign" opens one campaign in depth.
- **Open it:** [Campaign Tracker](/user/analytics#campaign-tracker)
- **How the data is fetched:** `GET /campaign-tracker` (`get_campaign_tracker`) and `GET /campaign-tracker/analysis` (`get_campaign_analysis`). Kept until the next nightly ends.
- **Queries:** `_CAMPAIGN_TRACKER_SQL`, `_CAMPAIGN_ANALYSIS_SQL`.
- **Tables read:** `meta_campaigns`, `meta_adsets`, `meta_ads`, `insights_daily_by_ad`; the analysis also reads `shopify_order_attribution`, `ga4_order_attribution`, `order_customer_type`.
- **How the data is updated:** Nightly. Steps `meta_roster`, `meta_ads_recent`, `silver_meta_entities`, `silver_insights_daily`, `silver_shopify_attribution`, `ga4_attribution`.
- **Notes:** It reads the nightly copy of Meta, not Meta live.

### Instagram

- **What it answers:** How each Instagram post performed: reach, likes, comments, engagement.
- **Open it:** [Instagram](/user/analytics#instagram)
- **How the data is fetched:** `GET /instagram`, answered by `get_instagram_posts`. Kept until the next nightly ends. Pictures come through `/instagram/thumb/{shortcode}` and `/instagram/avatar/{username}`.
- **Queries:** Inline SQL in `get_instagram_posts`.
- **Tables read:** `insta_data`; avatars read `raw_dump_instagram`.
- **How the data is updated:** Nightly step `instagram_posts` fetches raw posts. The cleaned table `insta_data` is built by the Instagram flatten job (`app/services/silver/instagram_flatten.py`).
- **Notes:** The Refresh button only re-fetches raw posts. A "days stale" banner shows when `insta_data` lags.

**Attribution group**

### Last Click UTM

- **What it answers:** Which ad each order's own UTM points to, and how exact the match was.
- **Open it:** [Last Click UTM](/user/analytics#last-click-utm)
- **How the data is fetched:** `GET /last-click-utm` (`get_last_click_utm`), `GET /last-click-utm/name-misses` (`get_name_misses`), `GET /last-click-utm/google-campaign-roas` (`get_google_campaign_roas`). Kept until the next nightly ends.
- **Queries:** Inline SQL with `_channel_sql_predicate` and `_ORGANIC_IG_SQL`; `_NAME_MISS_SQL`, `_NAME_MISS_SUMMARY_SQL`.
- **Tables read:** `shopify_order_attribution`, `ad_lifecycle`, `shopify_customer_analytics`, `meta_ads`, `meta_adsets`, `google_ads_spend_daily`.
- **How the data is updated:** Nightly. Step `silver_shopify_attribution` rebuilds every order's match (`app/services/silver/shopify_ad_attribution.py`), after `silver_meta_entities`, `ad_edit_log` and `silver_shopify`.
- **Notes:** Last click always comes from the order's own UTM, never from GA4.

### First Click

- **What it answers:** Where credit moves between the first and the last touch: kept, handed off, or captured.
- **Open it:** [First Click](/user/analytics#first-click)
- **How the data is fetched:** `GET /first-click` (`get_first_click`) and `GET /first-click/daily` (`get_first_click_daily`). Kept until the next nightly ends.
- **Queries:** `_first_click_sql`.
- **Tables read:** The view `shopify_order_clicks`, `ad_token_resolution`, `ad_lifecycle`, and the daily insights tables for spend.
- **How the data is updated:** Nightly. Steps `ga4_attribution` (first click, from GA4), `silver_shopify_attribution` (last click), `ad_token_resolution`, `silver_insights_daily`, `silver_insights_entity`.
- **Notes:** The revenue columns overlap; do not add them. GA4 sees about three quarters of orders, so totals are light while ratios hold. The full guide is under the "First Click" tab of this page.

### Customer Journey

- **What it answers:** The sequence of touches behind one order or one customer.
- **Open it:** [Customer Journey](/user/analytics#customer-journey)
- **How the data is fetched:** `GET /customer-journey` (`get_customer_journey`), kept until the next nightly ends; one customer from `GET /customer-journey/{customer_id}` (`get_customer_journey_detail`), not kept.
- **Queries:** Inline SQL built from `_JOURNEY_ORDER_COLUMNS` and `_JOURNEY_JOIN`.
- **Tables read:** `shopify_order_attribution`, `shopify_customer_analytics`.
- **How the data is updated:** Nightly. Steps `silver_shopify`, `silver_shopify_attribution`.

### Landing Page Analysis

- **What it answers:** How each landing page performs through the funnel, with last-click revenue.
- **Open it:** [Landing Page Analysis](/user/analytics#landing-page)
- **How the data is fetched:** `GET /landing-pages` (`get_landing_pages`), kept until the next nightly ends; a page's ads from `GET /landing-pages/{path}/ads` (`get_landing_page_ad_breakdown`), not kept.
- **Queries:** `_LANDING_PAGE_SQL`, `_LP_LAST_CLICK_SQL`, `_LP_LAST_CLICK_PATH_SQL`, the gender and page-type filters `_LANDING_PAGE_MEN_SQL`, `_LANDING_PAGE_WOMEN_SQL`, `_LANDING_PAGE_GENDER_OTHER_SQL`, `_LANDING_PAGE_TYPE_OTHER_SQL`.
- **Tables read:** `landing_page_sessions_daily`, `ga4_daily_landing`, `ga4_order_attribution`, `shopify_order_attribution`, `landing_page_ad_breakdown_30d`, `ad_lifecycle`.
- **How the data is updated:** Nightly. Steps `ga4_landing`, `ga4_attribution`, `silver_shopify_attribution`, `landing_page_gold`.
- **Notes:** The GA4 steps need the Google service account; without it they fail and GA4 columns go stale.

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

### CPIS v2

- **What it answers:** How many creatives each campaign needs this month, and how many to make each week.
- **Open it:** [CPIS v2](/user/analytics#cpis-v2)
- **How the data is fetched:** `GET /cpis-v2`, answered by `get_cpis_v2`. Kept until the next nightly ends.
- **Queries:** Inline SQL in `get_cpis_v2`. The rules and the campaign-to-product list are in `app/services/cpis_v2.py`.
- **Tables read:** `meta_campaigns`, `meta_adsets`, `insights_daily_by_campaign`, `insights_daily_by_ad`, `ad_performance_summary`, `ad_asset_map`, `ad_product_map`, `inventory_variant_current`, `cpis_sku_context`, `sku_sales_daily`.
- **How the data is updated:** Nightly. Steps `silver_meta_entities`, `silver_insights_entity`, `gold_ad_performance`, `ad_asset_map`, `ad_product_map`, `cpis_sku_context`, `silver_cpis_daily`. Stock (`inventory_variant_current`) is refreshed hourly.
- **Notes:** The campaign-to-product assignments are fixed in the code; changing them is a code change.

### Meta Hypothesis

- **What it answers:** The team's register of hypothesis tests and their results.
- **Open it:** [Meta Hypothesis](/user/analytics#meta-hypothesis)
- **How the data is fetched:** `GET /meta-hypotheses` (`get_meta_hypotheses`), kept for 10 minutes. The form's search uses `GET /meta-hypotheses/entity-search`; saving uses `POST /meta-hypotheses`, which clears the kept answer.
- **Queries:** `_HYPOTHESIS_SQL`, `_ENTITY_SEARCH_SQL`.
- **Tables read:** `meta_hypothesis_tests`, `meta_campaigns`, `meta_adsets`.
- **How the data is updated:** When someone saves the "Add hypothesis" form. It is not part of the nightly. The older sheet copy, [`scripts/ingest_meta_hypotheses.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_meta_hypotheses.py), is run by hand only.

**Explore group**

### Shopify Analytics

- **What it answers:** Customer acquisition day by day, built to agree with Shopify's own report.
- **Open it:** [Shopify Analytics](/user/analytics#shopify-analytics)
- **How the data is fetched:** `GET /shopify-analytics`, answered by `get_shopify_analytics`. Kept until the next nightly ends.
- **Queries:** `_SHOPIFY_DAY_SQL`, `_SHOPIFY_DAY_DERIVED_SQL`, `_SHOPIFY_CHANNEL_SQL`, `_SHOPIFY_CUSTOMERS_SQL`.
- **Tables read:** `shopify_sales_daily`, `shopify_sales`, `shopify_orders`.
- **How the data is updated:** Nightly. Steps `shopify_daily`, `silver_shopify`. The manual job "Shopify refresh (manual)" rebuilds the same tables on demand.

### Shopify Explorer

- **What it answers:** Any cut of Shopify data: pick a dataset, then dimensions and measures.
- **Open it:** [Shopify Explorer](/user/analytics#shopify-explorer)
- **How the data is fetched:** `GET /shopify-explorer/schema` lists what can be picked; `POST /shopify-explorer/query` (`query_shopify_explorer`) runs it. Not kept.
- **Queries:** Built for each request from the choices made; there is no fixed query.
- **Tables read:** `shopify_sessions`, `shopify_sales`, `shopify_orders`, `shopify_customer_analytics`, `shopify_discounts`, `shopify_inventory`.
- **How the data is updated:** Nightly. Steps `shopify_daily`, `silver_shopify`.

### Meta Explorer

- **What it answers:** Any cut of Meta data at ad, ad set or campaign level.
- **Open it:** [Meta Explorer](/user/analytics#meta-explorer)
- **How the data is fetched:** `GET /meta-explorer/schema` and `POST /meta-explorer/query` (`query_meta_explorer`). Not kept.
- **Queries:** Built for each request from the choices made.
- **Tables read:** `ad_lifecycle`, `adset_insights`, `campaign_insights`.
- **How the data is updated:** Nightly. Steps `meta_insights_lifetime`, `silver_insights_tables`, `ad_lifecycle`.
- **Notes:** Demographic and placement breakdowns are not fetched from Meta.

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
| [Documentation](/user/docs) | This knowledge base, the Claude connector guide and the First Click guide |
| [Help](/user/analytics#help) | Short articles on definitions, attribution and freshness; each section's "?" opens its article |
| `/fetch` | Start an ingest by hand; rebuild three CPIS tables |
| `/cron` | Scheduler and sync status |
| `/errors` | Error logs and failed jobs |
| `/schema` | Browse tables and raw fields |
