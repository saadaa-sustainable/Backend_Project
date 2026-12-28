# Dashboard SOP: how it was built and the logic it runs on

How the dashboard grew from its first commit to today, and the logic and flows behind every number it shows.

---

## Contents

1. [Purpose of this document](#1-purpose-of-this-document)
2. [How the dashboard was developed](#2-how-the-dashboard-was-developed)
3. [The design decisions that shaped it](#3-the-design-decisions-that-shaped-it)
4. [System flow: from source to screen](#4-system-flow-from-source-to-screen)
5. [Nightly refresh flow](#5-nightly-refresh-flow)
6. [Hourly ingest flow](#6-hourly-ingest-flow)
7. [Request and caching flow](#7-request-and-caching-flow)
8. [Attribution logic](#8-attribution-logic)
9. [Ad and creative verdict logic](#9-ad-and-creative-verdict-logic)
10. [Creative asset logic](#10-creative-asset-logic)
11. [CPIS logic](#11-cpis-logic)
12. [Blended MER and customer logic](#12-blended-mer-and-customer-logic)
13. [Hourly Tracker and Live P&L logic](#13-hourly-tracker-and-live-p-l-logic)
14. [Landing page logic](#14-landing-page-logic)
15. [Release flow](#15-release-flow)
16. [Standard procedures](#16-standard-procedures)
17. [When a bug occurs: where to look](#17-when-a-bug-occurs-where-to-look)
18. [GitHub flows in detail](#18-github-flows-in-detail)
19. [Deployment flows in detail](#19-deployment-flows-in-detail)
20. [Script index](#20-script-index)

## 1. Purpose of this document

The knowledge base tab says what each section shows and where its data comes from. This document explains **why the dashboard is built the way it is** and **the rules each number follows**, so a new owner can change it without breaking a rule they did not know existed.

Read part 2 and 3 once. Use parts 4 to 15 as a reference when you touch that area.

## 2. How the dashboard was developed

The project began on 22 August 2026 and has about 780 commits and over 220 pull requests. Dates below are from the git history, by month.

| When | What was built | Why |
| --- | --- | --- |
| August 2026 | The first commit. Meta ad data fetched into raw tables; a cleaned layer on top; the `ad_lifecycle` table; a first admin panel. | To own the ad data in one database instead of reading it from Ads Manager and sheets. |
| Early September 2026 | Hosting on Render for the backend and the dashboard. Shopify orders and stock added. CPIS, Ads Analyse and Last Click UTM sections. Untested Assets, brought over from the older creative testing tool (CTD). | Ad spend alone answers nothing; it had to be joined to what the store sold. |
| Mid September 2026 | The nightly refresh as a scheduled job. Landing page tables. Shopify Analytics. Ad-to-asset matching widened to cover far more ads. | The data had to stay current without anyone running scripts by hand. |
| Early October 2026 | GA4 added: landing page sessions and first-click attribution. The First Click section. Reach for ad sets and campaigns. A round of loading-time work. | Last click only shows who closed a sale; GA4 shows who introduced the customer. |
| Mid October 2026 | The thirteen sections rebuilt on shared layouts and grouped into five groups; written explanations moved to Help. Asset Analysis, Customer Journey, Comparative Analysis and the Explorers. Google Ads spend added, making Blended MER possible. | Thirteen tabs no longer fitted one row, and MER could not be stated honestly without Google spend. |
| Late October 2026 | Campaign Tracker. The Hourly Tracker, with its own hourly job. | The team needed to watch a sale day as it happened, not the morning after. |
| November 2026 | Live P&L. Kwikchat spend and cancellations measured instead of assumed. Answers kept until the next nightly ends. A code clean-up and speed round. Return Prime returns. | Profit by the hour during the sale season, and a dashboard that stays fast under load. |
| December 2026 | Landing Pages by Ads. First Click at ad set and campaign level. Tracker decision views (Offers, Audience, Budget Board). CPIS v2. Monthly Report. The Google Ads API as the spend source. A rebuilt tracker and a redesign draft of the dashboard on a component library. CPIS as its own dashboard. Asset Analysis: an overall result, a product filter, lifetime frequency, first-click ROAS and an export. The live tracker's audience cards split by ad account. The Documentation page: knowledge base, SOP, flowcharts and search. | Moving from "what happened" to "what to do next", and a more maintainable front end. |

### How the work was done

1. Each piece of work was built on its own branch and merged through a pull request.
2. Pull request titles and descriptions are written in plain language; they are the best record of why a change was made.
3. Fixes that the nightly depends on were merged to `master` the same day, because the nightly only runs `master`.

## 3. The design decisions that shaped it

| Decision | What it means | Why it was made |
| --- | --- | --- |
| Keep every source response unchanged | Raw tables are never edited. Everything else is rebuilt from them. | A wrong rule can be fixed and the history rebuilt, without fetching again. |
| Rebuild, do not patch | Most cleaned and report-ready tables are emptied and refilled every night. | A full rebuild cannot drift; patches accumulate mistakes. |
| One spend table | `insights_daily_by_ad` is the only source of Meta spend per day. | Two spend sources always end up disagreeing. |
| Last click is ours | The ad on the order's own UTM decides last click. GA4's last click is never used. | The order's UTM is known for every order; GA4 sees only about three quarters of them. |
| First click is GA4's | Only GA4 knows the first visit. | Nothing else records the journey before the order. |
| India time everywhere | Every day boundary is IST. | A UTC boundary puts five and a half hours of spend against the wrong day's sales. |
| Ratios from totals | A ratio is always recalculated from summed counts. | Averaging ratios gives wrong answers. |
| Scheduled jobs on GitHub Actions | The nightly and hourly jobs run there, not inside the backend. | The free hosting tier restarts and would run jobs twice or not at all. |
| Each step fails alone | One failed step does not stop the nightly. | One bad source should not blank the whole dashboard. |
| Small memory, small cache | Four kept answers per request type. | A larger cache ran the backend out of memory. |
| Only the open section loads | Each section loads its own code and data when opened. | A slow section must not hold up the rest. |
| Plain words on screen | Labels and Help are written for non-technical readers. | The users are marketers, not engineers. |

## 4. System flow: from source to screen

```
Meta, Shopify, Google Ads, GA4, Instagram, Return Prime, DAM, CreatorHub
        |  fetch scripts (ingest_*, fetch_*)
        v
RAW tables (raw_dump_*)                 kept exactly as received
        |  build scripts (refresh_*), code in app/services/silver
        v
CLEANED tables                          orders, ads, daily insights, ad_lifecycle
        |  build scripts (refresh_*), code in app/services/gold
        v
REPORT-READY tables                     ad_performance_summary, cpis_*, landing_page_*
        |  queries in app/api/routers/analytics.py
        v
Backend answer (kept in memory)
        |  requests from admin/src/lib/api.ts
        v
Dashboard section
```

| Part | Where it runs | Where the code is |
| --- | --- | --- |
| Scheduled jobs | GitHub Actions | `.github/workflows/`, `scripts/` |
| Database | Supabase (Postgres) | Table definitions in `scripts/sql/` and the build scripts |
| Backend | Render service `backend-project` | `app/` |
| Dashboard | Render service `backend-project-admin` | `admin/` |
| Live tracker site | Render static site from the `Live_Tracker_Dashboard` repo | `tracker/`, `tracker-draft/` |

## 5. Nightly refresh flow

1. At about 07:00 IST the job "Backend_Project daily refresh" starts.
2. A guard checks whether a refresh already ran today in India time. If one did, the job stops, unless "force refresh" was ticked.
3. It checks out `master`, installs the packages and writes the Google credentials to files.
4. It runs [`scripts/refresh_all_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_all_daily.py).
5. **Fetch phase.** Three lanes run side by side: Meta and Instagram in one (they share Meta's rate limit), Shopify in the second, everything else in the third.
6. **Build phase.** Steps run one after another, each with its own time limit, in an order that respects what each table reads.
7. A step that fails is recorded and the run carries on. Three steps are skipped when what they depend on failed.
8. Every step's result is written to `cron_run_log`. The run ends as `ok`, `partial` or `failed`.
9. The backend notices the finished run within a minute, clears its kept answers and loads the most-used views again.

The build order, in words: Meta and Google rosters, daily insights, ad lifecycle, ad-to-asset map, Shopify tables, order attribution, ad performance, product context and stock, the CPIS tables, ad media, landing page tables, stored views last.

## 6. Hourly ingest flow

1. At minute 5 of every hour the job "Hourly Tracker ingest" starts. When it finishes, a second job waits for the next hour and starts it again, because GitHub's own schedule can run hours late.
2. Google Ads spend for the last two days is refreshed from the Google Ads API.
3. A Kwikchat placeholder is written for today if no real figure exists.
4. **Fetch:** orders and sessions from Shopify and spend from Meta are read for the day and written one row per hour. Each run replaces the hour's row. This is the only step that can fail the run.
5. Missing ad landing links are filled.
6. Hourly landing page and per-ad tables are refreshed.
7. Meta audience split and campaign budgets are refreshed. The audience split is read for two days, so yesterday settles on every run.
8. Returns from Return Prime are refreshed.
9. Live stock is refreshed from Shopify.
10. A last step reports how far behind the newest hour is.

On a normal run, yesterday is pulled once more if it was last written before its day ended, so the closed day settles.

## 7. Request and caching flow

1. You open a section. The page sends its request to the backend.
2. The backend builds a key from the request's options.
3. If an answer for that key is kept, it is returned at once.
4. If not, the query runs. Two identical requests at the same moment share one query.
5. The answer is kept: until the next nightly ends for nightly sections, 2 minutes for hourly sections, 1 to 5 minutes for Dashboard widgets.
6. The browser keeps its own copy for 5 minutes.
7. When a nightly run finishes, or a flatten job succeeds, every kept answer is cleared.

A hand-made data fix therefore shows only after the next nightly ends or the backend restarts.

## 8. Attribution logic

### Last click: which ad closed the order

Each order carries the UTM it arrived with. The order is matched to an ad by trying these steps in order and stopping at the first that fits.

| Step | Name | The order is matched when |
| --- | --- | --- |
| 1 | Direct | `utm_content` is an ad id that exists |
| 2 | Within the ad set | The ad set is known and the ad is found inside it |
| 3 | Edited name | The UTM carries a name the ad had before it was renamed |
| 4 | Ad name | The UTM carries the ad's current name |
| 5 | Ad set matched, ad name failed | The ad set is certain but no ad in it fits; credit stays at ad set level |
| 6 | Within the campaign | Only the campaign is known and one ad fits inside it |
| 7 | Campaign only | Only the campaign can be named |
| 8 | Unmatched | Nothing fits |

The code is in `app/services/silver/shopify_ad_attribution.py`; the result is the table `shopify_order_attribution`. Every order is matched again every night against that night's list of ads.

### First click: who introduced the customer

1. GA4 records each visit. For every order, the visits of the same browser in the 90 days before it are read.
2. The first of those visits is the first click.
3. It is joined to the order by order name, the only bridge between GA4 and the store.
4. Both the first click and the last click take the order's full value.

So within one column you may add orders; across the two columns you may not.

| Term | Meaning |
| --- | --- |
| Paired | Both the first click and the last click resolve; only these orders are in the table |
| Unpaired | Only one end resolves; reported as a count beside the table |
| Reattributed | The first source differs from the last source |

### Messy UTM values

`utm_content` holds ad ids, ad names, other tools' tokens and unfilled placeholders. A name is turned into an ad only when it is unambiguous: one ad has that name, or exactly one of the ads with that name spent money. This is the view `ad_token_resolution`.

## 9. Ad and creative verdict logic

### Ads and creatives: Winner or Discarded

Each ad is tested on four points.

| Test | Passes when |
| --- | --- |
| F1 | Impressions are at least 50,000 |
| F2 | ROAS is at least 3.0 |
| F3 | Cost per new customer purchase is ₹525 or less |
| F4 | Cost per first-time visitor is ₹12 or less |

| Verdict | Rule |
| --- | --- |
| Incremental Winner | F1 and (F2 or F3) and F4 |
| Winner | F1 and (F2 or F3) |
| P0 | F1 and F4 |
| P1 | F1 only |
| P2 | F2 alone |
| Result Awaited | The ad was created within the last 14 days |
| Discarded | Everything else |

The verdict is set when `ad_lifecycle` is built (`app/services/silver/ad_lifecycle.py`). Creative Testing, Asset Analysis and the ad level of Ads Analyse all read it from there.

### Ad sets and campaigns: Scale, Pause, Monitor, Report

Ad sets and campaigns use a different rule. It compares ROAS over the last 3 and the last 7 days of data with two limits (2.5 and 1.5), and cost per first-time visitor with the ad account's own limit. The rule is `_decision_sql` in `app/api/routers/analytics.py`.

Do not mix the two systems: a "Winner" is an ad; "Scale" is an ad set or campaign.

## 10. Creative asset logic

1. Each creative has an asset id in a register: videos and graphics in DAM, influencer posts in CreatorHub, older items in Google Sheets.
2. The nightly copies the registers into the `content_*` tables.
3. An ad is linked to its asset by finding the asset id in the ad's name. Ids that were mistyped are recovered where the intent is clear.
4. The result is `ad_asset_map`: one row per ad with its asset.
5. An asset is **New** when its first ad that is not a copy was created in the chosen dates. A copy of an ad does not make an asset new.
6. An asset is **untested** when its id appears in no ad name.

An ad named without its asset id therefore makes its creative look untested. Ad naming is part of the data.

### Two results for one asset

| Result | How it is reached |
| --- | --- |
| Current | The verdict of the asset's newest ad |
| Overall | The ad verdict rules of part 9 applied to the totals of all the asset's ads, as if they were one ad |

1. Asset Analysis has a switch between the two. The lanes, the result strip, the "Show" filter and "won then fell" follow it.
2. On the overall reading, a Winner with a single ad sits in First Time Ad Winners; with several ads, in Retesting Winners.
3. Overall "Result Awaited" uses the newest ad's creation date.
4. The overall rule is written out in `_ASSET_ROLLUP` in `app/api/routers/analytics.py`. It repeats the limits in `app/services/silver/ad_lifecycle.py`; change both together.

### What else an asset carries

1. **Products:** the products its ads sell, from `ad_product_map`. The product filter keeps assets with an ad selling that product.
2. **Frequency:** impressions ÷ reach, summed over its ads. Reach is summed per ad, so a person reached by two ads counts twice.
3. **First-click ROAS:** from the ads that have first-click orders only, their first-click revenue ÷ their spend, with the count of those ads beside it.
4. Reach and the first-click figures are columns of `ad_asset_map`, filled by the nightly `ad_asset_map` step. That step runs before the night's orders are refreshed, so the first-click figures trail by one day.

## 11. CPIS logic

CPIS is the ad spend given to a product divided by the units of that product sold. The hard part is deciding which product each ad's spend belongs to.

### Step 1: the product

A variant code such as `SDCPBL_L` loses its size to become the colour code, and loses the colour to become the master SKU `SDCP`. Every row of CPIS is one master SKU.

### Step 2: the ad's own product

| Order | Rule |
| --- | --- |
| 1 | The ad's asset has exactly one product in the asset reference |
| 2 | The ad's name contains exactly one product code |
| 3 | A manual tag, used only when the first two gave nothing |
| 4 | Otherwise the ad is untagged and the landing page decides |

An asset or name that holds several products is never split.

### Step 3: the landing page

| Case | Where the spend goes |
| --- | --- |
| Direct | A page that stands for one product gives its whole spend to that product |
| Shared | Any other page is split over the orders its ads brought |
| Fallback | A shared page with no order, and ads with no link, are split over every order in the period |
| Unplaced | Spend in a period with no order at all; reported, never hidden |

### Step 4: the split

| Split | How |
| --- | --- |
| Equal per order | Spend is shared equally between orders, then by line value inside each order |
| Value-weighted | Spend is shared by each product's share of revenue in the ad's (or ad set's) day |

### Step 5: the result

Cost per unit = spend given to the product ÷ units sold. Break-even cost is the product's contribution, taken as a fixed share of its selling price. Profit per unit is the difference.

The rules are in `app/services/gold/cpis.py` and `app/services/gold/cpis_value_weighted.py`.

### The export

The CSV export is built in the page (`Cpis.tsx`), one entry per table heading. It writes the table's columns in the table's order as plain numbers, and follows the attribution and match toggles. A column added to the table must be added to that mapping too.

## 12. Blended MER and customer logic

| Measure | Rule |
| --- | --- |
| MER | Shopify total sales ÷ (Meta + Google + Kwikchat spend) |
| A-MER, Acquisition MER | New-customer revenue ÷ ad spend |
| CAC | Ad spend ÷ new customers |
| Contribution margin (Blended MER) | New-customer revenue − ad spend − 18% GST on that spend |
| Incremental ROAS | Change in sales ÷ change in spend between two periods |

- A customer is **new** in a period only if their first-ever order falls inside it. This is the table `order_customer_type`.
- Google spend comes from the Google Ads API. An older copy from a data warehouse fills in only when the API figure is three days stale.
- Kwikchat spend has no feed. It is uploaded from the Kwikchat console; until then a flat placeholder stands in, marked as an estimate.
- Blended MER uses no attribution at all, which is why it is the figure to trust for the business as a whole.

## 13. Hourly Tracker and Live P&L logic

### How orders are counted

| Basis | Left out | Kept |
| --- | --- | --- |
| Revenue | Cancelled orders, returns that are not exchanges, every Return Prime order | Exchanges |
| P&L | Influencer and Return Prime orders | Cancelled orders (deducted further down) |
| Coin orders | Cancelled, refunded and test orders, internal email addresses | Everything else |

### How spend reaches each hour

| Platform | Rule |
| --- | --- |
| Meta | Read by the hour |
| Google | The day's total shared across the hours by Google-driven sessions; corrected when the final total arrives |
| Kwikchat | The day's total ÷ 24; rewritten from the real total once the day closes |

### The newest hour

The newest hour of today is still filling. Its change against the comparison day is withheld, and the comparison day is cut to the same hours.

### Meta spend by audience type (live tracker)

1. The hourly job reads Meta spend split by audience type (New, Engaged, Existing customers) into `tracker_meta_audience`, one row per account.
2. The spend at the top of the tracker comes from a different read: account-level spend by the hour.
3. Meta keeps adding to a day's spend after midnight. The audience read covers two days, so yesterday is final; the top figure is re-read for 30 days every night.
4. A small part of Meta spend belongs to no audience type. The cards' note says how much.
5. Each card lists the ad accounts under its figures: spend, share, today's ROAS and the 7-day ROAS. The list is hidden when there is one account.
6. Account names come from the backend's `META_ACCOUNT_<N>_NAME` settings; the two main accounts are labelled Women and Men.

The request is `/audience` in `app/api/routers/tracker_decision.py`; the cards are in `tracker-draft/src/components/tracker/hourly.tsx`.

### The Live P&L statement

1. **Total sales:** Shopify's own figure.
2. **Realisable sales** = (sales − refunds) × (1 − cancellation % − RTO % − returns %). The three rates apply to the same base.
3. **Deductions:** ad spend, GST on ad spend, logistics per order, payment gateway fees, silver coin cost, exchange cost, COGS.
4. **Contribution margin** = realisable sales − all deductions.
5. **Break-even ROAS** = sales × (1 + GST) ÷ (contribution margin + ad spend + GST on ad spend).

The rates are assumptions each person sets in their own browser. The page calculates the statement; the backend only supplies the hourly counts.

## 14. Landing page logic

- **Two pages per order.** Sessions are counted on the page where the visit landed; orders on the page where the order was placed. For most ad-driven orders these differ, so no conversion rate is shown per page in the hourly view.
- **Two ROAS figures.** Meta ROAS is Meta's own value for the ads pointing at the page. Shopify ROAS is what the store booked from people who landed there.
- **By ads.** Landing Pages by Ads credits each order to the page its ad was built to send people to, wherever the checkout happened.
- **The ad's landing link** comes from an imported Ads Manager export first, and from the ad's creative otherwise. New ads have no link until one of those arrives.
- **A recommended page for a product** is named only with enough evidence: at least 500 landing page views and 30 purchases, nearly all spend on known pages, a clear lead on cost per purchase, and ROAS close to the best.

## 15. Release flow

### Backend and dashboard

1. Create a branch from `master`.
2. Make the change and test it locally.
3. If an analytics request or section changed, run the filter sweep.
4. Open a pull request with a plain-language description. Keep revenue and spend figures out of it; the repo is public.
5. An automatic check parses the SQL and runs the pipeline tests.
6. Merge to `master`. Render deploys the backend and the dashboard on its own.
7. Anything the nightly runs takes effect at the next nightly.

### Live tracker

1. Change the pages in `Backend_Project/tracker`.
2. Copy them to the `Live_Tracker_Dashboard` repo and push to `main`. Nothing goes live until this is done.

## 16. Standard procedures

| Procedure | When | Steps in short |
| --- | --- | --- |
| Morning check | Daily | Read `cron_run_log`; open the dashboard; confirm yesterday is showing; re-run a failed step |
| Re-run the nightly | When it failed | GitHub Actions, "Backend_Project daily refresh", tick "force refresh" |
| Restart the hourly chain | When the tracker stops moving | GitHub Actions, "Hourly Tracker ingest", run once with the date blank |
| Kwikchat upload | Monthly | Export from the Kwikchat console; upload in Blended MER or Hourly Tracker |
| Landing link import | Weekly | Export ads with their website URL from Ads Manager; [`scripts/import_landing_urls_csv.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/import_landing_urls_csv.py), preview then `--write` |
| Tag ads with no product | Weekly | CPIS, "Ads to tag by hand"; fix the name or load tags |
| Backfill a gap | As needed | Measure the gap; run the manual Meta or Shopify backfill job in the evening; measure again |
| Query the database | As needed | [`scripts/dbq.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/dbq.py) only; judge cost by blocks |
| Release a change | As needed | Part 15 |

The step-by-step version of each procedure, with every option, is in the Knowledge Transfer document.

## 17. When a bug occurs: where to look

This part is the reference for fixing a bug. Find the kind of bug first, then the section, then follow the chain from the page back to the source.

### First five questions

1. **Is it one section or all of them?** All sections wrong or stale points to the nightly, the database or the backend. One section points to that section's own tables or code.
2. **Is the number stale or wrong?** Stale means a job did not run. Wrong means a rule, a join or a source figure.
3. **Is it the page or the data?** Run the section's request yourself, or query its table with [`scripts/dbq.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/dbq.py). If the table is right and the page is wrong, the bug is in the page file. If the table is wrong, it is in the build.
4. **Did anything change?** Check recent merges to `master` on GitHub, and whether the ad team changed naming, UTMs or campaigns.
5. **Since when?** The first wrong day usually names the cause: a release, a failed night, an expired token.

### Kind of bug and where to look

| Kind of bug | Look at first | Then |
| --- | --- | --- |
| Whole dashboard stops at an old date | `cron_run_log`; GitHub Actions, "Backend_Project daily refresh" | The run's log; the failed step's script in `scripts/` |
| One section is stale | The section's step names (table below) in `cron_run_log` | The step's error text; re-run that script |
| A number is wrong | The section's report-ready table, then the cleaned table it reads | The build script and its rule file (part 4 of the knowledge base) |
| Page shows an error or stays loading | Browser console and network tab; Render logs for `backend-project` | The section's backend function in `app/api/routers/analytics.py` |
| Page loads but a filter does nothing | [`scripts/filter_sweep.py --only <request path>`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/filter_sweep.py) | The filter's handling in the backend function |
| Slow or timing out | Supabase load; whether a backfill or heavy script is running | [`scripts/dbq.py --explain`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/dbq.py) on the section's query; count blocks |
| A fix does not appear | The kept answer (part 7) | Wait for the nightly or restart the backend; hard-reload the browser |
| Hourly Tracker frozen | GitHub Actions, "Hourly Tracker ingest": is a run queued for the next hour? | Run it once by hand; read the "How far behind is it now?" step |
| Spend too low or missing for one platform | The fetch step for that platform | The token or credential for that source (table below) |
| Orders not matched to ads | Last Click UTM, the unmatched and "name failed" tiers | Ad names and UTMs in Meta; `ad_edit_log`; `ad_token_resolution` |
| Creative missing or shown as untested | The ad's name (does it carry the asset id?) | `asset_sources` step; `ad_asset_map` |
| CPIS spend on the wrong product | `ad_product_map` for the ad; the ad's landing link in `ad_landing_map` | `app/services/gold/cpis.py` |
| Live tracker page blank | Whether the site's address is in the backend's `EXTRA_APP_ORIGINS` | Whether the pages were pushed to `Live_Tracker_Dashboard` |
| Assistant or connector fails | [`scripts/check_assistant_provider.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_assistant_provider.py); the `ASSISTANT_API_*` settings on Render | `app/services/assistant_mcp.py`, `assistant_api_auth.py` |
| Every workflow fails in seconds, no step runs | The run's annotation: "account is locked due to a billing issue" | An organisation owner fixes billing on GitHub; then run "Hourly Tracker ingest" once and the nightly with "force refresh" |
| Asset shows a different result than its newest ad | The Current / Overall switch in Asset Analysis | `overall_result` in `_ASSET_ROLLUP`; the limits in `ad_lifecycle.py` |
| Audience cards do not add up to the top spend | Whether the day is closed; the note under the cards | `tracker_meta_audience` for that day; re-run [`fetch_tracker_meta.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_tracker_meta.py) for the days |
| Documentation slow, or an edit not showing | Whether the dashboard deployed after the merge | `admin/src/app/user/docs/`; part 19, "Documentation page" |
| Deploy failed | Render deploy log for the service | The last merge to `master`; `requirements.txt` or `admin/package.json` |

### Section reference: the code

Page files are in `admin/src/app/user/analytics/`. Backend functions are in `app/api/routers/analytics.py`. Tests are in `tests/`; run one with `.venv/bin/python -m pytest tests/<name>.py -q`.

| Section | Page file | Backend function | Tests to run |
| --- | --- | --- | --- |
| Hourly Tracker | `HourlyTracker.tsx` | `get_hourly_tracker` | `test_hourly_tracker_rollups` |
| Hourly Landing Pages | `HourlyLanding.tsx` | `get_landing_hourly` | `test_hourly_landing` |
| Landing Pages by Ads | `HourlyLandingAds.tsx` | `get_landing_ads` | `test_hourly_landing` |
| Dashboard | `Dashboard.tsx` | `get_dashboard_kpis`, `get_dashboard_sessions`, `get_dashboard_session_trend` and four more `get_dashboard_*` | `test_dashboard_acquisition_mer`, `test_dashboard_sessions`, `test_dashboard_session_trend`, `test_dashboard_date_filters` |
| Monthly Report | `MonthlyReport.tsx` | `get_monthly_report` | None found |
| Live P&L | `LivePnlSection.tsx`, `charts/LivePnl.tsx` | `get_hourly_tracker` | `test_hourly_tracker_rollups`; `admin/tests/contribution.test.mjs` |
| Comparative Analysis | `ComparativeAnalysis.tsx` | `get_dashboard_comparative` | `test_dashboard_comparative` |
| Blended MER | `BlendedMerSection.tsx`, `BlendedMer.tsx`, `MerMonthly.tsx` | `get_dashboard_blended_mer`, `get_dashboard_mer_by_period` | `test_dashboard_blended_mer`, `test_dashboard_mer_by_period` |
| Creative Testing | `CreativeTesting.tsx` | `get_creative_testing`, `get_creative_testing_ads` | `test_dam_filter` |
| Asset Analysis | `AssetAnalysis.tsx`, `AssetAnalysisDrawer.tsx` | `get_asset_analysis`, `get_asset_iterations` | `test_asset_analysis` |
| Documentation | `admin/src/app/user/docs/`: `shared.tsx`, `[slug]/page.tsx`, `page.tsx` | None; reads `docs/*.md` when the dashboard is built | None |
| Untested Assets | `UntestedAssets.tsx` | `get_untested_assets` | `test_untested_loading`, `test_untested_matched_ads` |
| Campaign Tracker | `CampaignTracker.tsx`, `CampaignAnalysis.tsx` | `get_campaign_tracker`, `get_campaign_analysis` | `test_campaign_analysis` |
| Instagram | `Instagram.tsx` | `get_instagram_posts` | None found |
| Last Click UTM | `LastClickUtm.tsx` | `get_last_click_utm`, `get_name_misses`, `get_google_campaign_roas` | `test_last_click_loading`, `test_shopify_utm`, `test_attribution_refresh` |
| First Click | `FirstClick.tsx` | `get_first_click`, `get_first_click_daily` | `test_first_click_basis`, `test_first_click_roas`, `test_first_click_spend`, `test_first_click_daywise`, `test_first_click_sorting` |
| Customer Journey | `CustomerJourney.tsx` | `get_customer_journey`, `get_customer_journey_detail` | None found |
| Landing Page Analysis | `LandingPageAnalysis.tsx` | `get_landing_pages`, `get_landing_page_ad_breakdown` | `test_landing_page_last_click`, `test_landing_page_gender` |
| Ads Analyse | `AdsAnalyse.tsx` | `get_ads_analyse`, `get_ads_analyse_rollup` | `test_ad_efficiency`, `test_ad_customer_mix`, `test_decision_framework`, `test_reach_anchors`, `test_new_entity_filter`, `test_windowed_metrics`, `test_ads_cache_warmup` |
| CPIS | `Cpis.tsx`, `CpisLandingPages.tsx` | `get_cpis_utm` and the other `get_cpis_*` | `test_cpis_allocate_spend`, `test_cpis_product_for_ad`, `test_cpis_ad_name_match`, `test_cpis_page_path`, `test_cpis_value_weighted`, `test_landing_decision`, `test_analytics_trends` |
| CPIS v2 | `CpisV2.tsx` | `get_cpis_v2` | `test_cpis_v2` |
| Meta Hypothesis | `MetaHypothesis.tsx`, `AddHypothesis.tsx` | `get_meta_hypotheses`, `create_meta_hypothesis` | None found |
| Shopify Analytics | `ShopifyAnalytics.tsx` | `get_shopify_analytics` | None found |
| Shopify Explorer, Meta Explorer | `ShopifyExplorer.tsx`, `MetaExplorer.tsx`, `MetricDimensionExplorer.tsx` | `query_shopify_explorer`, `query_meta_explorer` | None found |

Every request the pages make is defined in `admin/src/lib/api.ts`. Kept answers are handled in `app/services/analytics_cache.py` (`test_analytics_cache`, `test_until_nightly_cache`).

### Section reference: the data

Follow a row from left to right to trace a bug back to its source.

| Section | Tables to check | Built by these steps | Rule file | Source |
| --- | --- | --- | --- | --- |
| Hourly Tracker, Live P&L | `hourly_campaign_tracker`, `return_prime_requests`, `google_ads_spend_daily`, `kwikchat_spend_daily` | Hourly "Fetch" ([`fetch_hourly_tracker.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_hourly_tracker.py)) | The script | Shopify, Meta, Google Ads, Kwikchat upload |
| Hourly Landing Pages | `hourly_landing_tracker`, `landing_store_totals` | Hourly "Refresh hourly landing pages" ([`refresh_hourly_landing.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_hourly_landing.py)) | The script | Shopify, Meta |
| Landing Pages by Ads | `hourly_ad_tracker`, `ad_landing_map`, `ad_landing_seen`, `ad_media` | Hourly landing step; "Fill missing ad landing links"; nightly `silver_ad_media` | [`refresh_hourly_landing.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_hourly_landing.py), [`fill_ad_landing_map.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fill_ad_landing_map.py) | Shopify, Meta, Ads Manager export |
| Dashboard | `insights_daily_by_ad`, `ad_performance_summary`, `shopify_orders`, `shopify_order_attribution`, `order_customer_type`, `shopify_sessions_daily`, `ga4_arpu_daily` | `silver_insights_daily`, `gold_ad_performance`, `silver_shopify`, `silver_shopify_attribution`, `order_customer_type`, `ga4_arpu` | `app/services/gold/ad_performance.py` | Meta, Shopify, GA4 |
| Monthly Report | `insights_daily_by_ad`, `insights_daily_by_campaign`, `meta_account_reach_monthly`, `shopify_sales_daily`, `order_customer_type`, `meta_hypothesis_tests` | `silver_insights_daily`, `silver_insights_entity`, `silver_shopify`, `order_customer_type` | `_MONTHLY_SQL` in `analytics.py` | Meta, Shopify, Google Ads, Kwikchat |
| Comparative Analysis | `cpis_by_sku_daily`, `ga4_daily_landing`, `landing_page_sessions_daily` | `silver_cpis_daily`, `ga4_landing`, `landing_page_gold` | `_COMPARATIVE_SQL` | Shopify, GA4 |
| Blended MER | `shopify_sales_daily`, `insights_daily_by_ad`, `google_ads_spend_daily`, `kwikchat_spend_daily` | `silver_shopify`, `silver_insights_daily`, `google_ads_api` | `_BLENDED_MER_SQL` | Shopify, Meta, Google Ads, Kwikchat upload |
| Creative Testing, Asset Analysis | `ad_asset_map`, `ad_lifecycle`, `ad_performance_summary`, `content_*` registers | `asset_sources`, `ad_lifecycle`, `asset_id_recovery`, `ad_asset_map`, `gold_ad_performance` | `app/services/silver/ad_lifecycle.py`, [`refresh_ad_asset_map.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_asset_map.py) | Meta, DAM, CreatorHub, Google Sheets |
| Untested Assets | `content_asset_register`, `content_graphic_register`, `content_influencer_posts`, `ad_asset_map` | `asset_sources`, `ad_asset_map` | [`ingest_asset_sources.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_asset_sources.py) | DAM, CreatorHub, Google Sheets |
| Campaign Tracker | `meta_campaigns`, `meta_adsets`, `meta_ads`, `insights_daily_by_ad` | `meta_roster`, `meta_ads_recent`, `silver_meta_entities`, `silver_insights_daily` | `app/services/meta/entity_flatten.py` | Meta |
| Instagram | `insta_data`, `raw_dump_instagram` | `instagram_posts`; the Instagram flatten job | `app/services/silver/instagram_flatten.py` | Instagram |
| Last Click UTM, Customer Journey | `shopify_order_attribution`, `shopify_orders`, `ad_edit_log`, `ad_name_override`, `shopify_customer_analytics` | `ad_edit_log`, `silver_shopify`, `silver_shopify_attribution` | `app/services/silver/shopify_ad_attribution.py`, `shopify_utm.py` | Shopify, Meta |
| First Click | View `shopify_order_clicks`, `ga4_order_attribution`, `ad_token_resolution` | `ga4_attribution`, `silver_shopify_attribution`, `ad_token_resolution` | `_first_click_sql`; [`fetch_ga4_order_attribution.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ga4_order_attribution.py) | GA4 (BigQuery), Shopify |
| Landing Page Analysis | `landing_page_sessions_daily`, `ga4_daily_landing`, `ga4_order_attribution`, `landing_page_ad_breakdown_30d` | `ga4_landing`, `ga4_attribution`, `landing_page_gold` | `app/services/gold/landing_page.py` | GA4, Shopify |
| Ads Analyse | `ad_performance_summary`, `insights_daily_by_ad`, `ad_lifecycle`, `ad_reach_cumulative`, `ad_daily_external` | `meta_insights_15d`, `meta_insights_lifetime`, `meta_reach_cumulative`, `meta_reach_windows`, `ad_metrics_sync`, `ad_lifecycle`, `gold_ad_performance` | `app/services/silver/ad_lifecycle.py`, `app/services/gold/ad_performance.py`, `_decision_sql` | Meta, Shopify |
| CPIS | `cpis_by_sku_utm`, `cpis_by_sku_daily`, `cpis_value_weighted_daily`, `cpis_sku_context`, `ad_product_map`, `ad_landing_map`, `sku_page_map` | `cpis_sku_context`, `ad_product_map`, `silver_cpis_daily`, `silver_cpis_sku_ad`, `silver_cpis_utm`, `cpis_value_weighted`, `sku_page_map` | `app/services/gold/cpis.py`, `cpis_value_weighted.py` | Shopify, Meta, Ads Manager export |
| CPIS v2 | `meta_campaigns`, `insights_daily_by_campaign`, `ad_asset_map`, `ad_product_map`, `inventory_variant_current`, `cpis_sku_context` | `silver_meta_entities`, `silver_insights_entity`, `ad_asset_map`, `ad_product_map`, `cpis_sku_context`; hourly inventory | `app/services/cpis_v2.py` | Meta, Shopify |
| Meta Hypothesis | `meta_hypothesis_tests` | Saved from the form | `create_meta_hypothesis` | People |
| Shopify Analytics, Shopify Explorer | `shopify_sales_daily`, `shopify_sales`, `shopify_orders` and the other `shopify_*` tables | `shopify_daily`, `silver_shopify` | `app/services/silver/shopify_flatten.py` | Shopify |
| Meta Explorer | `ad_lifecycle`, `adset_insights`, `campaign_insights` | `meta_insights_lifetime`, `silver_insights_tables`, `ad_lifecycle` | `app/services/silver/insights_flatten.py` | Meta |

### Source reference: when a source fails

| Source | Fetch script | Setting or secret it needs | Raw table | First sign of failure |
| --- | --- | --- | --- | --- |
| Meta Ads | [`ingest_last_15_days.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_last_15_days.py), [`fetch_ads_by_id.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ads_by_id.py) | `META_ACCESS_TOKEN`, the `META_ACCOUNT_*` ids | `raw_dump_meta` | Spend stops at an old date everywhere |
| Meta reach | [`fetch_reach_cumulative.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_reach_cumulative.py) | The same | `ad_reach_cumulative` | Reach and frequency columns blank in Ads Analyse |
| Shopify | [`ingest_shopify.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_shopify.py) | `SHOP_DOMAIN`, `ADMIN_ACCESS_TOKEN` | `raw_dump_shopify` | Orders stop; `silver_shopify` fails |
| Google Ads | [`fetch_google_ads_api.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_google_ads_api.py) | `GOOGLE_ADS_API`, `GOOGLE_ADS_OAUTH_TOKEN` | `google_ads_spend_daily` | Google spend flat or zero; MER jumps |
| GA4 | [`fetch_ga4_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ga4_daily.py), [`fetch_ga4_order_attribution.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ga4_order_attribution.py), [`fetch_ga4_arpu.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ga4_arpu.py) | `GOOGLE_CREDS_JSON`, `GA4_OAUTH_TOKEN` | `ga4_daily_landing`, `ga4_order_attribution`, `ga4_arpu_daily` | First Click and GA4 columns stop; ARPU blank |
| Instagram | [`ingest_instagram_chronological.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_instagram_chronological.py) | The Meta token, `IG_USER_ID_*` | `raw_dump_instagram` | "Days stale" banner in Instagram |
| Return Prime | [`fetch_return_prime.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_return_prime.py) | `RP_TOKEN` | `return_prime_requests` | Returns stop in the tracker |
| DAM, CreatorHub, sheets | [`ingest_asset_sources.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_asset_sources.py) | `ASSET_REGISTER_*`, `CREATORHUB_*`, sheet ids, the Google credential | `content_*` tables | New creatives missing from Creative and Untested |
| Kwikchat | [`import_kwikchat_spend.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/import_kwikchat_spend.py) or the upload panel | None; a file from the console | `kwikchat_spend_daily` | Kwikchat spend flat and marked as an estimate |

Secrets for the scheduled jobs are stored in GitHub (repository settings, Actions secrets). Settings for the live backend are stored on Render. A renewed token must be updated in both where both use it.

### Where the logs are

| What | Where |
| --- | --- |
| Nightly and hourly job logs | GitHub, Actions tab of `Backend_Project`; each run's log, and a downloadable log file kept 14 days |
| Step results and errors | Table `cron_run_log`; [`scripts/check_cron_status.py --show-steps --failed-only`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_cron_status.py) |
| Backend errors | Render, service `backend-project`, Logs |
| Dashboard build and run errors | Render, service `backend-project-admin`, Logs |
| Page errors | Browser developer tools: Console and Network |
| Database load, slow queries | Supabase dashboard for the project |
| What changed | GitHub pull requests and `git log` on `master` |

### Tools for diagnosing

| Tool | Use |
| --- | --- |
| [`scripts/dbq.py "SELECT ..."`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/dbq.py) | Look at any table; add `--explain` for a query's cost |
| [`scripts/check_cron_status.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_cron_status.py) | Recent runs and failed steps |
| [`scripts/filter_sweep.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/filter_sweep.py) | Test every filter on every request |
| [`scripts/check_sql_syntax.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_sql_syntax.py) | Catch a broken SQL statement without a database |
| [`scripts/verify_sku_inventory.py --sku <code>`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/verify_sku_inventory.py) | Reconcile one product's stock with Shopify |
| [`scripts/validate_reach.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/validate_reach.py) | Check reach figures are sane |
| [`scripts/check_decision_parity.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_decision_parity.py) | Confirm the ad set and campaign verdict agrees in both places it is coded |
| [`scripts/shoot.py <path>`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/shoot.py) | Screenshot a section of the locally running dashboard |
| The local backend's `/docs` page | Try any request by hand |

### Known traps

- **Branch work is undone by the nightly.** A fix that lives only on a branch is overwritten when the nightly rebuilds the table from `master`. Merge first.
- **A green run is not proof.** Most hourly steps continue on failure, and the nightly's guard exits green when a run already happened that day.
- **`partial` is common.** Read which step failed before deciding the data is bad.
- **Do not edit report tables by hand.** The next rebuild erases it.
- **[`refresh_cpis_by_sku_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_by_sku_daily.py) empties its whole table.** Never pass it a recent start date.
- **The flatten job named `cpis_by_sku_utm`** runs older code. Use [`scripts/refresh_cpis_utm.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_utm.py).
- **Timings on an idle database mislead.** The same query is many times slower when the dashboard is in use.
- **Long single statements are dropped** by the connection pooler. Read and write in pieces.
- **Verify spend against Meta's account-level figures** for the same dates, not an Ads Manager screenshot.
- **A failed check is not always the code.** When every pull request and every scheduled run fails without starting, look at the GitHub account before the change.
- **A pull request merged before its last commit is pushed leaves that commit behind.** Check the merge holds every commit; raise a second pull request for what was missed.
- **The live tracker needs its own push.** A tracker change merged here shows only after the built pages are pushed to `Live_Tracker_Dashboard`.
- **Some comments and Help articles are out of date.** When the document and the code disagree, the code is right.

### After the fix

1. Run the section's tests and [`scripts/check_sql_syntax.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_sql_syntax.py).
2. Run the filter sweep if a request or section file changed.
3. Merge to `master` through a pull request.
4. Rebuild the affected table (re-run its script) or wait for the nightly.
5. Restart the backend if the old answer must go at once; hard-reload the browser.
6. Confirm the number on the page against the table and against the source.
7. If the cause could return, add a test and a line under "Known traps".

## 18. GitHub flows in detail

### The repositories

| Repository | Holds | Main branch | Link |
| --- | --- | --- | --- |
| `Backend_Project` (public) | Backend, dashboard, every script, the scheduled jobs, the tracker pages | `master` | [Open on GitHub](https://github.com/saadaa-sustainable/Backend_Project) |
| `Live_Tracker_Dashboard` (private) | Only the published tracker pages | `main` | In the same GitHub organisation |

Because `Backend_Project` is public, never commit a settings file, a token, or revenue and spend figures in commit messages and pull request text.

### What each GitHub event sets off

| Event | What runs |
| --- | --- |
| A pull request is opened or updated | [SQL syntax check](https://github.com/saadaa-sustainable/Backend_Project/blob/master/.github/workflows/sql-syntax-check.yml): parses every SQL statement and runs the pipeline tests |
| A merge (push) to `master` | The same SQL check; Render redeploys the backend and the dashboard; if `admin/` changed, the CPIS page is rebuilt on GitHub Pages |
| 01:30 UTC every day (07:00 IST) | [Backend_Project daily refresh](https://github.com/saadaa-sustainable/Backend_Project/blob/master/.github/workflows/daily-refresh.yml) |
| Minute 5 of every hour | [Hourly Tracker ingest](https://github.com/saadaa-sustainable/Backend_Project/blob/master/.github/workflows/hourly-tracker.yml) |
| Someone clicks "Run workflow" | Any of the jobs below, including the three manual ones |

### Flow of one code change, start to finish

1. **Update your copy.** `git checkout master`, then `git pull`.
2. **Branch.** `git checkout -b fix/short-name`. Use `fix/`, `feat/` or `perf/` as the existing branches do.
3. **Change and test locally.** Run the backend on port 8002 and the dashboard on port 3000. Run the tests for the section you touched (part 17).
4. **Check SQL.** `.venv/bin/python scripts/check_sql_syntax.py`.
5. **Check filters** if a request or a section file changed: `.venv/bin/python scripts/filter_sweep.py --check`.
6. **Commit.** A short plain-language message saying what changed for the user. One finished piece of work per pull request.
7. **Push.** `git push -u origin fix/short-name`.
8. **Open a pull request** into `master`. Describe what changed and why, in plain language, with no figures.
9. **The SQL syntax check runs** on the pull request. Wait for it to pass.
10. **Review and merge.** Merging is what releases the change.
11. **Render deploys** the backend and the dashboard from `master` within a few minutes (part 19).
12. **Scheduled jobs pick it up.** The hourly job uses the new code at its next run; the nightly at its next run. Nothing the jobs run takes effect before it is on `master`.
13. **Verify** on the live dashboard, and in `cron_run_log` after the next nightly if a build script changed.
14. **Delete the branch** once merged.

### Each workflow in detail

All workflow files are in [`.github/workflows/`](https://github.com/saadaa-sustainable/Backend_Project/tree/master/.github/workflows). Each "runs" link opens that job's history, where the "Run workflow" button is.

**1. [Backend_Project daily refresh](https://github.com/saadaa-sustainable/Backend_Project/blob/master/.github/workflows/daily-refresh.yml)** ([runs](https://github.com/saadaa-sustainable/Backend_Project/actions/workflows/daily-refresh.yml))

| | |
| --- | --- |
| Starts | 01:30 UTC daily; or by hand |
| Options when run by hand | `skip_meta` (build phase only), `only_silver` (build phase only), `force_refresh` (run even if one already ran today) |
| Time limit | 330 minutes |
| Queue | Group `bp-daily-refresh`: shares one queue with the three manual jobs, so they wait for each other and never run together |

1. **Guard: one refresh attempt per India day.** Counts today's earlier runs, including failed and cancelled ones. If there is one, every later step is skipped and the run ends green. `force_refresh` bypasses the guard.
2. Checkout of `master`.
3. Set up Python 3.12 and install `requirements.txt`.
4. Restore the Google service account from the `GOOGLE_CREDS_JSON` secret into a file. Failure here does not stop the run.
5. Write the GA4 and Google Ads sign-in tokens from their secrets into `secrets/`.
6. **Run [`scripts/refresh_all_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_all_daily.py)** with the chosen options: the fetch phase in three lanes, then the build phase in order (part 5).
7. Report Shopify freshness: prints the newest fetch time per Shopify data type.
8. Upload the full log as a file, kept 14 days.

What it updates: every raw, cleaned and report-ready table the nightly sections read, and `cron_run_log`.

**2. [Hourly Tracker ingest](https://github.com/saadaa-sustainable/Backend_Project/blob/master/.github/workflows/hourly-tracker.yml)** ([runs](https://github.com/saadaa-sustainable/Backend_Project/actions/workflows/hourly-tracker.yml))

| | |
| --- | --- |
| Starts | Minute 5 of every hour; or by hand |
| Options when run by hand | `date` (an India day; blank means today), `days` (how many days ending on that date) |
| Time limit | 45 minutes for the fetch job, 75 for the chain job |
| Queue | Group `hourly-tracker-ingest`; runs wait, they are not cancelled |

1. Checkout, Python 3.12, install packages.
2. Restore the Google service account; write the GA4 token.
3. Refresh Google Ads spend ([`fetch_google_ads_api.py --days 2`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_google_ads_api.py)).
4. Refresh Kwikchat spend placeholder for today ([`seed_kwikchat_spend.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/seed_kwikchat_spend.py)).
5. **Fetch** ([`fetch_hourly_tracker.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_hourly_tracker.py)). The only step that can fail the run.
6. Fill missing ad landing links ([`fill_ad_landing_map.py --write`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fill_ad_landing_map.py)).
7. Refresh hourly landing pages ([`refresh_hourly_landing.py --days 1`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_hourly_landing.py)).
8. Refresh Meta audience split and budgets ([`fetch_tracker_meta.py --days 2`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_tracker_meta.py)).
9. Refresh returns ([`fetch_return_prime.py --days 7`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_return_prime.py)).
10. Refresh inventory ([`ingest_shopify.py --object-types products`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_shopify.py), then [`refresh_inventory_tracker.py --source live`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_inventory_tracker.py)).
11. "How far behind is it now?": reports an error if today has no rows or the newest hour is over two hours old.
12. **Chain job:** waits until minute 5 of the next hour and starts this workflow again. It runs after a scheduled run, or a manual run with `date` blank and `days` 1.

What it updates: the tracker tables, landing tables, Google spend, returns and live stock.

**3. [Meta history backfill (manual)](https://github.com/saadaa-sustainable/Backend_Project/blob/master/.github/workflows/meta-backfill.yml)** ([runs](https://github.com/saadaa-sustainable/Backend_Project/actions/workflows/meta-backfill.yml))

| | |
| --- | --- |
| Starts | By hand only |
| Options | `days` (window ending today), `chunk_days` (fetch and write in pieces; leave at 30), `account` (one ad account), `skip_fetch` (rebuild only), `rebuild_downstream` |
| Time limit | 350 minutes |
| Queue | `bp-daily-refresh` |

1. Fetch Meta history ([`ingest_last_15_days.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_last_15_days.py) with the window and piece size).
2. Rebuild what reads it: [`refresh_insights_daily_by_ad.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_insights_daily_by_ad.py), [`sync_ad_metrics_external.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/sync_ad_metrics_external.py), [`refresh_ad_lifecycle.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_lifecycle.py), [`refresh_ad_history_milestones.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_history_milestones.py).
3. Report how many ads have spend, by month.

**4. [Shopify order backfill (manual)](https://github.com/saadaa-sustainable/Backend_Project/blob/master/.github/workflows/shopify-backfill.yml)** ([runs](https://github.com/saadaa-sustainable/Backend_Project/actions/workflows/shopify-backfill.yml))

| | |
| --- | --- |
| Starts | By hand only |
| Options | `from_month`, `to_month` (YYYY-MM), `object_types` (orders by default), `rebuild_downstream` |
| Time limit | 350 minutes |
| Queue | `bp-daily-refresh` |

1. Fetch Shopify month by month ([`ingest_shopify.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_shopify.py)). A month that fails is logged and the loop continues.
2. Rebuild: [`refresh_shopify_silver.py --force`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_shopify_silver.py), [`refresh_cpis_by_sku_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_by_sku_daily.py), [`refresh_cpis_utm.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_utm.py), [`refresh_cpis_sku_context.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_sku_context.py).
3. Report order coverage by year.

**5. [Shopify refresh (manual)](https://github.com/saadaa-sustainable/Backend_Project/blob/master/.github/workflows/shopify-refresh.yml)** ([runs](https://github.com/saadaa-sustainable/Backend_Project/actions/workflows/shopify-refresh.yml))

| | |
| --- | --- |
| Starts | By hand only |
| Options | `only_silver` (no fetch), `skip_cpis`, `object_types`, `force_silver` (rebuild everything; needed after changing how Shopify tables are built), `verify_sku` and `verify_expected` (check one product's unit count) |
| Time limit | 300 minutes |
| Queue | `bp-daily-refresh` |

1. Run [`refresh_all_daily.py --only-shopify`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_all_daily.py) (or `--only-shopify-silver`) with the chosen options.
2. Report inventory freshness.
3. Verify one product's stock if asked ([`verify_sku_inventory.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/verify_sku_inventory.py)).
4. Upload the log.

**6. [SQL syntax check](https://github.com/saadaa-sustainable/Backend_Project/blob/master/.github/workflows/sql-syntax-check.yml)** ([runs](https://github.com/saadaa-sustainable/Backend_Project/actions/workflows/sql-syntax-check.yml))

| | |
| --- | --- |
| Starts | Every pull request, and every push to `master` |
| Time limit | 10 minutes |

1. Starts a throwaway Postgres database for the tests.
2. [`check_sql_syntax.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_sql_syntax.py) parses every registered SQL statement.
3. Runs the pipeline tests: attribution refresh, the nightly step order, the one-run-per-day guard, Shopify UTM, daily ad metrics, dashboard timeout protections.

A new SQL statement must be registered in [`check_sql_syntax.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_sql_syntax.py) to be covered.

**7. [CPIS dashboard (GitHub Pages)](https://github.com/saadaa-sustainable/Backend_Project/blob/master/.github/workflows/cpis-pages.yml)** ([runs](https://github.com/saadaa-sustainable/Backend_Project/actions/workflows/cpis-pages.yml))

| | |
| --- | --- |
| Starts | A push to `master` that changes `admin/`; or by hand |
| Queue | Group `cpis-pages`; a newer run cancels an older one |

1. Checkout and Node 20.
2. Builds only the CPIS page as a static site, pointed at the live backend.
3. Publishes it to GitHub Pages.

The Pages address must be in the backend's `EXTRA_APP_ORIGINS`, or the page loads empty.

### Running a workflow by hand

1. Open the repository on GitHub and go to the **Actions** tab.
2. Pick the workflow in the left list.
3. Click **Run workflow**, keep the branch as `master`, fill the options and confirm.
4. Open the run to watch each step. A red step shows its error in the log.
5. From a terminal the same is `gh workflow run <file>.yml -f option=value`, and `gh run watch` to follow it.

### How secrets reach a job

1. Secrets are stored in GitHub: repository **Settings**, **Secrets and variables**, **Actions**.
2. Each workflow names the secrets it needs in its `env:` block; nothing else is visible to the job.
3. Token files (Google service account, GA4 and Google Ads sign-in) are stored as secrets holding the file's text and written to disk by a step at the start of the run.
4. A local `.env` never overrides a GitHub secret inside a job.
5. When a token is renewed, update the GitHub secret, and the Render setting too if the backend uses it.

## 19. Deployment flows in detail

### What is deployed where

| What | Host | Deploys from | Trigger | Defined in |
| --- | --- | --- | --- | --- |
| Backend (`backend-project`) | Render web service, Python | `Backend_Project`, `master` | Automatic on every merge to `master` | [`render.yaml`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/render.yaml) |
| Dashboard (`backend-project-admin`) | Render web service, Node | `Backend_Project`, `master`, folder `admin` | Automatic on every merge to `master` | [`render.yaml`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/render.yaml) |
| Live tracker site | Render static site | `Live_Tracker_Dashboard`, `main` | Automatic on a push to that repo | That repo |
| CPIS standalone page | GitHub Pages | `Backend_Project`, `master` | Workflow 7 above | [cpis-pages.yml](https://github.com/saadaa-sustainable/Backend_Project/blob/master/.github/workflows/cpis-pages.yml) |
| Scheduled jobs | GitHub Actions | `Backend_Project`, `master` | Schedule or by hand | [`.github/workflows/`](https://github.com/saadaa-sustainable/Backend_Project/tree/master/.github/workflows) |
| Database | Supabase | Not deployed; changed by scripts and migrations | By hand | `scripts/sql/`, `supabase/migrations/` |

`render.yaml` also defines a static site and an hourly cron inside `Backend_Project`. The live tracker people use is the one from `Live_Tracker_Dashboard`; confirm on Render which of the others are switched on.

### Backend deploy

1. A merge lands on `master`.
2. Render starts a build: `pip install -r requirements.txt`, on Python 3.12.7.
3. Render starts the new version: `uvicorn app.main:app`.
4. Render calls `/live` until it answers, then sends traffic to the new version.
5. On start, the backend loads the most-used views into memory and starts the watcher that clears kept answers when a nightly finishes.
6. Every kept answer is lost on a deploy, so the first load of each section afterwards is slower.

Check: open the backend's `/live` address, then load Ads Analyse on the dashboard.

### Dashboard deploy

1. A merge lands on `master`.
2. Render builds in the `admin` folder: `npm ci`, then `npm run build`.
3. Before the build, the guides in `docs/` (this SOP, the knowledge base, the connector and First Click guides) are copied into the dashboard, so a document edited in `docs/` is published by the same deploy.
4. Render starts it with `npm start`.

Check: open the dashboard, hard-reload, and open the section you changed.

### Documentation page

1. The four documents are markdown files in `docs/`. The build copies them into the dashboard (step 3 above).
2. Each document is turned into a finished page once, during the build, at `/user/docs/<name>`. Opening it does no work on the server.
3. `/user/docs` itself only runs the search, or sends the reader on to a document. Old links of the form `/user/docs?doc=<name>` still work.
4. An edit to a document therefore shows only after a merge to `master` and a deploy.
5. To add a document: put the file in `docs/`, add it to the copy line in `admin/package.json`, and add an entry to `DOCS` in `admin/src/app/user/docs/shared.tsx`.
6. A flowchart is a fenced block marked `flow`: one box per line; a line starting `(source)`, `(rule)`, `(table)` or `(screen)` sets the box's kind; a line starting `? ` is a question, and the `- label: outcome` lines under it are its answers.
7. The redesign draft (`tool-draft`) keeps its own copies in `tool-draft/public/docs/`; copy the files there by hand.

Rebuilding a document on every visit took many seconds on the live server and made the page look broken. Keep the documents pre-built.

### Live tracker deploy

1. Change the pages in `Backend_Project/tracker` and merge as usual.
2. Copy `index.html`, `landing.html` and `decision.html` into the root of `Live_Tracker_Dashboard`.
3. Commit and push to `main` there. Render publishes within a minute or two.
4. Open the live tracker and hard-reload.

Until step 3 is done, nothing changes for users, whatever was merged in `Backend_Project`.

For the rebuilt tracker, the pages to copy are the output of `NEXT_PUBLIC_TRACKER_STATIC=1 npm run build` in `tracker-draft`, found in `tracker-draft/out/`.

### Changing a setting on the live services

1. Open the service on Render, then **Environment**.
2. Add or change the setting and save. Render redeploys the service.
3. If a scheduled job uses the same value, change the GitHub secret as well.
4. Addresses allowed to call the backend are `ADMIN_APP_ORIGIN` and `EXTRA_APP_ORIGINS`; a new site that reads the backend must be added there.

### Changing the database structure

1. Write the change as a script or a migration file; do not type it into the database by hand.
2. Run it with [`scripts/dbq.py --write`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/dbq.py) or the script itself, outside working hours.
3. If a build script creates the table, change the script, so the next rebuild does not undo it.
4. Add the table's notes to `docs/database-guide.md`.

### Undoing a bad release

1. **Fastest:** on Render, open the service's deploy list and redeploy the last good version.
2. **Properly:** on GitHub, revert the pull request and merge the revert. This also undoes it for the scheduled jobs.
3. If a build script wrote wrong data, re-run that script after the revert, or wait for the nightly.
4. For the tracker, push the previous pages to `Live_Tracker_Dashboard`.

### After every deploy

1. Backend answers on `/live`.
2. Dashboard opens and the changed section shows data.
3. Hourly Tracker still shows the current hour.
4. The next nightly ends `ok` or with only its usual failures.

## 20. Script index

Every Python script in [`scripts/`](https://github.com/saadaa-sustainable/Backend_Project/tree/master/scripts) on `master`, with a link to its source. Run any of them from the project folder as `.venv/bin/python scripts/<name>`; most accept `--help`, and many accept `--dry-run`.

### Fetch from a source (raw data in)

| Script | What it does (from the script's own header) |
| --- | --- |
| [`fetch_account_reach_monthly.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_account_reach_monthly.py) | Fetch each Meta ad account's reach for a calendar month into meta_account_reach_monthly. |
| [`fetch_ad_product_insights.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ad_product_insights.py) | Pull Meta Insights sliced by breakdowns=product_id for the DPA / Advantage+ catalog adsets in the account, and land the raw payloads in… |
| [`fetch_ads_by_id.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ads_by_id.py) | Fetch specific Meta ads by id into Bronze, for ads the nightly roster missed. |
| [`fetch_bq_inventory_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_bq_inventory_daily.py) | Fetch saadaa-wh.MAPLEMONK.saadaa_inventory_planning from BigQuery and mirror it into public.bq_inventory_daily in media_data_saadaa. |
| [`fetch_ga4_arpu.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ga4_arpu.py) | ARPU from GA4, daily, split by device category. |
| [`fetch_ga4_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ga4_daily.py) | Fetch GA4 landing-page x channel daily rows into public.ga4_daily_landing. |
| [`fetch_ga4_order_attribution.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_ga4_order_attribution.py) | First-click and last-click attribution per order, from the GA4 export. |
| [`fetch_google_ads_api.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_google_ads_api.py) | Google Ads daily campaign metrics, straight from the API. |
| [`fetch_google_ads_entities.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_google_ads_entities.py) | BRONZE: the Google Ads roster, exactly as the API returned it. |
| [`fetch_google_ads_spend.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_google_ads_spend.py) | Google Ads spend, per campaign per day, for blended MER. |
| [`fetch_hourly_tracker.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_hourly_tracker.py) | Hourly campaign tracker -- sessions, spend and revenue by the hour. |
| [`fetch_product_collection_map.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_product_collection_map.py) | Fetch every product's handle, variant SKUs and collection membership. |
| [`fetch_reach_cumulative.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_reach_cumulative.py) | Fetch de-duplicated unique reach from Meta into ad_reach_cumulative. |
| [`fetch_return_prime.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_return_prime.py) | Pull RETURN requests from Return Prime into the warehouse. |
| [`fetch_tracker_meta.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fetch_tracker_meta.py) | Meta figures the hourly tracker does not have: audience type and budgets. |
| [`ingest_ad_attribution.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_ad_attribution.py) | Per-ad attribution setting, from an Ads Manager export. |
| [`ingest_ad_edit_log.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_ad_edit_log.py) | Mirror ad_edit_log from the legacy Meta_ads_data project. |
| [`ingest_asset_sources.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_asset_sources.py) | Mirror the three creative-asset registers into Backend_Project. |
| [`ingest_easyecom_orders.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_easyecom_orders.py) | Pull EasyEcom's order book into this database. |
| [`ingest_gokwik_orders.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_gokwik_orders.py) | Copy GoKwik's order table from the legacy project into this one. |
| [`ingest_instagram.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_instagram.py) | Fetch Instagram data (profile, media, media insights) via the Instagram Graph API, across every configured account, and write it into… |
| [`ingest_instagram_chronological.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_instagram_chronological.py) | Chronological (oldest-first), resumable Instagram backfill. |
| [`ingest_last_15_days.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_last_15_days.py) | Trial run: fetch the last N days (default 15) of Meta ad-level daily Insights across every configured account, concurrently, and write it into the… |
| [`ingest_meta_hypotheses.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_meta_hypotheses.py) | Mirror the Meta hypothesis-testing sheet into Postgres. |
| [`ingest_production_sheet.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_production_sheet.py) | Load the production sheet's OOS tab into Postgres, for comparison. |
| [`ingest_shopify.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_shopify.py) | Fetch Shopify data (shop, products, orders, customers, aggregated sessions) via the Admin GraphQL API across every configured store, and write it… |
| [`ingest_shopify_all_objects.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/ingest_shopify_all_objects.py) | Fetch ONE sample row from EVERY fetchable Shopify object type (per scripts/shopify_object_manifest.json, built by shopify_discover_objects.py via… |

### Build tables (nightly and hourly rebuilds)

| Script | What it does (from the script's own header) |
| --- | --- |
| [`flatten_silver_metrics.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/flatten_silver_metrics.py) | Runs the 4 Bronze -> Silver flatten functions (scripts/sql/functions/ flatten_{account,campaign,adset,ad}_metrics.sql) via Supabase RPC. |
| [`match_google_orders.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/match_google_orders.py) | Last-click Google: map Shopify orders to campaign / ad group / ad. |
| [`recover_asset_ids.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/recover_asset_ids.py) | Recover asset ids that ad names spell differently from the registers. |
| [`refresh_ad_asset_map.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_asset_map.py) | Persist the ad_id -> asset_id mapping into public.ad_asset_map. |
| [`refresh_ad_history_milestones.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_history_milestones.py) | Rebuild public.ad_history_milestones -- what an ad looked like THEN, not what it looks like now. |
| [`refresh_ad_lifecycle.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_lifecycle.py) | One-shot ad_lifecycle rebuild. |
| [`refresh_ad_media.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_media.py) | Silver flatten: per-ad thumbnail, video, and landing-page URL. |
| [`refresh_ad_name_aliases.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_name_aliases.py) | Build ad_name_alias: every name an ad has ever answered to. |
| [`refresh_ad_performance_summary.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_performance_summary.py) | Rebuild ad_performance_summary -- the table Ads Analyse reads. |
| [`refresh_ad_product_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_product_daily.py) | Silver flatten of raw_dump_meta object_type='insights_product' into a flat per-(ad_id, day, product_id) table so downstream (CPIS / product-level… |
| [`refresh_ad_product_map.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_product_map.py) | Rebuild ad_product_map: the product each Meta ad sells, from its name. |
| [`refresh_ad_token_resolution.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_ad_token_resolution.py) | Resolve the tokens GA4 puts in utm_content to real ad ids. |
| [`refresh_all_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_all_daily.py) | Backend_Project daily orchestrator. |
| [`refresh_cpis_by_sku.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_by_sku.py) | Rebuild cpis_by_sku -- the table behind /cpis. |
| [`refresh_cpis_by_sku_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_by_sku_daily.py) | True day-scoped CPIS rollup. |
| [`refresh_cpis_sku_ad_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_sku_ad_daily.py) | Materialise (day, master_sku, ad_id) -- which ad drove orders for which SKU on which day. |
| [`refresh_cpis_sku_context.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_sku_context.py) | Rebuild public.cpis_sku_context -- the per-master-SKU context the CPIS table needs on every request but that does not depend on the request at all. |
| [`refresh_cpis_utm.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_utm.py) | Populate cpis_by_sku_utm -- spend follows the ad's landing page. |
| [`refresh_cpis_value_weighted.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_cpis_value_weighted.py) | Refresh daily revenue-weighted CPIS without changing Equal / Order data. |
| [`refresh_daily_doq.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_daily_doq.py) | Build public.daily_doq: one row per variant SKU, from Shopify alone. |
| [`refresh_dashboard_sessions.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_dashboard_sessions.py) | Build dashboard session totals without re-ingesting Shopify data. |
| [`refresh_easyecom_events.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_easyecom_events.py) | Turn raw webhook_events into tables you can actually query. |
| [`refresh_google.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_google.py) | Everything that comes from Google, in one run. |
| [`refresh_google_entities.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_google_entities.py) | SILVER: rebuild google_campaigns / google_ad_groups / google_ads from Bronze. |
| [`refresh_hourly_landing.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_hourly_landing.py) | Hourly landing-page tracker -- traffic, orders and ad cost per page, per hour. |
| [`refresh_insights_daily_by_ad.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_insights_daily_by_ad.py) | Materialise raw_dump_meta insights into a flat (ad_id, day, spend, conv_value, ncp_count, ftewv_count, impressions, clicks) table so CPIS + Creative… |
| [`refresh_insights_daily_by_entity.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_insights_daily_by_entity.py) | Flatten raw_dump_meta ADSET / CAMPAIGN insights into daily tables. |
| [`refresh_insights_tables.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_insights_tables.py) | Rebuild ad_insights / adset_insights / campaign_insights from Bronze. |
| [`refresh_inventory_tracker.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_inventory_tracker.py) | Rebuild public.inventory_variant_current from Shopify inventory alone. |
| [`refresh_landing_page_gold.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_landing_page_gold.py) | Populate landing_page_sessions_daily, landing_page_analysis_30d, and landing_page_ad_breakdown_30d. |
| [`refresh_master_sku_inventory.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_master_sku_inventory.py) | Rebuild public.master_sku_inventory_current from bq_inventory_daily. |
| [`refresh_master_sku_returns.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_master_sku_returns.py) | Silver: per-master-SKU return metrics pulled from MapleMonk's consolidated returns table in BigQuery. |
| [`refresh_meta_entities.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_meta_entities.py) | Rebuild meta_campaigns / meta_adsets / meta_ads from Bronze. |
| [`refresh_order_customer_type.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_order_customer_type.py) | Classify every Shopify order as a NEW or REPEAT customer purchase. |
| [`refresh_raw_dump_meta_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_raw_dump_meta_daily.py) | Bronze → Silver day-wise flatten. |
| [`refresh_shopify_first_last.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_shopify_first_last.py) | Shopify-anchored first/last click attribution. |
| [`refresh_shopify_silver.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_shopify_silver.py) | One-shot Shopify silver-layer refresh. |
| [`refresh_sku_price_impact.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_sku_price_impact.py) | Build the price-change impact views for the 2026-10-28 repricing. |
| [`refresh_snapshot_views.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_snapshot_views.py) | Rebuild the founder-facing meta_direct_* snapshots. |
| [`sync_ad_metrics_external.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/sync_ad_metrics_external.py) | Mirror the authoritative per-ad metrics table into public.ad_metrics_external, then let ad_lifecycle overlay from it. |
| [`sync_ad_pipeline.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/sync_ad_pipeline.py) | Sync public.ad_pipeline in the content-workflow-optimizer project. |

### Load by hand (files and sheets)

| Script | What it does (from the script's own header) |
| --- | --- |
| [`import_kwikchat_spend.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/import_kwikchat_spend.py) | Load real Kwikchat spend from the console's daily-spend CSV export. |
| [`import_landing_urls_csv.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/import_landing_urls_csv.py) | Landing page URLs from an Ads Manager export ("Link (ad settings)" or "Website URL"). |
| [`import_virtual_inventory.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/import_virtual_inventory.py) | Load the manually-maintained virtual inventory sheet. |
| [`load_ad_name_overrides.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/load_ad_name_overrides.py) | Load hand-supplied utm_content -> ad_name mappings. |
| [`load_price_change_workbook.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/load_price_change_workbook.py) | Turn a price-change workbook into the JSON the impact loader reads. |
| [`load_sku_discontinue.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/load_sku_discontinue.py) | Load the discontinue list into public.sku_discontinue and re-tag daily_doq. |
| [`seed_kwikchat_spend.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/seed_kwikchat_spend.py) | Kwikchat spend, per day. |

### Backfill and one-time repair

| Script | What it does (from the script's own header) |
| --- | --- |
| [`_copy_ad_thumbnails.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/_copy_ad_thumbnails.py) | One-shot: copy public.ad_thumbnails from CTD Supabase to BP Supabase. |
| [`apply_dashboard_timeout_indexes.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/apply_dashboard_timeout_indexes.py) | Build the dashboard timeout indexes without blocking ingestion writes. |
| [`backfill_ad_landing_urls.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/backfill_ad_landing_urls.py) | The landing-page URL for every Meta ad. |
| [`backfill_ad_result_timing.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/backfill_ad_result_timing.py) | Copy exact lifetime ad timing into the existing metrics mirror. |
| [`backfill_landing_urls_from_preview.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/backfill_landing_urls_from_preview.py) | Destination URLs for the ads the creative fields cannot answer. |
| [`backfill_sales_breakdown.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/backfill_sales_breakdown.py) | Fill the Total sales breakdown columns on days already ingested. |
| [`create_perf_indexes.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/create_perf_indexes.py) | One-shot / idempotent: create the indexes that keep the analytics endpoints under the 10s SLO. |
| [`dedupe_raw_dump_shopify.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/dedupe_raw_dump_shopify.py) | Find and remove duplicate bronze rows. |
| [`migrate_asset_register_from_ctd.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/migrate_asset_register_from_ctd.py) | One-shot migration: copy the three CTD content tables into Backend_Project's Supabase. |
| [`optimize_analytics_indexes.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/optimize_analytics_indexes.py) | Install the small index set used by dashboard date and ad filters. |

### Check, verify and diagnose

| Script | What it does (from the script's own header) |
| --- | --- |
| [`check_assistant_provider.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_assistant_provider.py) | Verify the server's OpenAI or Anthropic API credentials without user authentication. |
| [`check_cron_status.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_cron_status.py) | Read recent cron_run_log rows. |
| [`check_decision_parity.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_decision_parity.py) | Does the SQL mirror of the verdict rule agree with the Python one? |
| [`check_google_ads_access.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_google_ads_access.py) | Does the Google Ads developer token actually work? |
| [`check_shopify_attribution_coverage.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_shopify_attribution_coverage.py) | How many ads carry correct Shopify orders/sales, and against what? |
| [`check_sql_syntax.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/check_sql_syntax.py) | Parse every SQL constant in this repo with a real PostgreSQL parser. |
| [`dbq.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/dbq.py) | One-line database queries, so nothing has to re-derive the DSN. |
| [`dry_run_instagram.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/dry_run_instagram.py) | Dry run: confirm the Instagram Graph API works with the existing META_ACCESS_TOKEN and show the shape of the data before building anything bigger --… |
| [`dry_run_meta.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/dry_run_meta.py) | Dry-run smoke test: fetch exactly one ad from the Meta Marketing API and print it. |
| [`dry_run_shopify.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/dry_run_shopify.py) | Dry run: confirm Shopify credentials work and show the shape of the data before building anything bigger on top -- the Shopify counterpart to… |
| [`filter_sweep.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/filter_sweep.py) | Exercise every filter on the analytics API, and measure what it costs. |
| [`order_journey.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/order_journey.py) | Print one order's whole life, from checkout to whatever ended it. |
| [`shoot.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/shoot.py) | Screenshot a page of the running dashboard. |
| [`validate_reach.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/validate_reach.py) | Validate stored reach against the properties a unique count must obey. |
| [`verify_ads_initial_load.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/verify_ads_initial_load.py) | Verify Ads Analyse request sequencing with local browser fixtures. |
| [`verify_analytics_navigation.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/verify_analytics_navigation.py) | Verify section navigation with illustrative browser fixtures, never production data. |
| [`verify_sku_inventory.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/verify_sku_inventory.py) | Reconcile a master SKU's unit count. |

### Helpers, exports and access

| Script | What it does (from the script's own header) |
| --- | --- |
| [`adset_shopify_by_utm_term.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/adset_shopify_by_utm_term.py) | Shopify orders and sales per ad set, mapped on utm_term. |
| [`coin_dispatch.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/coin_dispatch.py) | Which bucket a silver-coin order belongs in, by the dispatch desk's rules. |
| [`create_assistant_access_key.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/create_assistant_access_key.py) | Generate one user access key locally; no database or network access. |
| [`dump_test_table.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/dump_test_table.py) | Trial run: fetch YESTERDAY's ad-level Meta Insights, using every field in the full Insights registry (INSIGHTS_FIELD_GROUPS in… |
| [`export_landing_artifact.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/export_landing_artifact.py) | Dump the landing-page tracker as flat JSON for the Claude artifact. |
| [`export_underperforming_ads_by_sku.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/export_underperforming_ads_by_sku.py) | Expensive, low-converting ads, grouped by the SKU they advertise. |
| [`export_utm_worklist.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/export_utm_worklist.py) | Export the unmatched utm_content values as a fill-in-the-blank sheet. |
| [`fill_ad_landing_map.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/fill_ad_landing_map.py) | Landing links for ads that are spending but have none on file. |
| [`google_ads_auth.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/google_ads_auth.py) | Shared Google Ads API auth: developer token + OAuth + version probe. |
| [`google_oauth_login.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/google_oauth_login.py) | Mint a long-lived Google refresh token from a Desktop OAuth client. |
| [`instagram_client.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/instagram_client.py) | Shared, standalone (Python-3.9-compatible) Instagram Graph API client helpers -- the Instagram counterpart to shopify_client.py. |
| [`md2pdf.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/md2pdf.py) | Render a repo Markdown doc to a print-quality PDF. |
| [`mint_easyecom_jwt.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/mint_easyecom_jwt.py) | Mint the EasyEcom JWT and record which locations the account can see. |
| [`mint_easyecom_key.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/mint_easyecom_key.py) | Mint the Supabase API key EasyEcom will post with. |
| [`read_sheet.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/read_sheet.py) | Read a Google Sheet tab through the project's own Sheets OAuth token. |
| [`shopify_client.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/shopify_client.py) | Shared, standalone (Python-3.9-compatible) Shopify Admin GraphQL client helpers -- the Shopify counterpart to the request/retry/pagination logic… |
| [`shopify_discover_objects.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/shopify_discover_objects.py) | One-time discovery: introspect Shopify's live GraphQL schema (ground truth, not docs -- shopify.dev's query reference pages are client-rendered and… |

### Other code worth knowing

| File or folder | What it holds |
| --- | --- |
| [`scripts/refresh_all_daily.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/scripts/refresh_all_daily.py) | The nightly's step list, order and time limits |
| [`utils/cron_log.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/utils/cron_log.py) | How each step is run and recorded in `cron_run_log` |
| [`app/api/routers/analytics.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/app/api/routers/analytics.py) | Every dashboard request and its query |
| [`app/services/silver/`](https://github.com/saadaa-sustainable/Backend_Project/tree/master/app/services/silver) | Rules that build the cleaned tables (ad lifecycle, Shopify tables, order attribution) |
| [`app/services/gold/`](https://github.com/saadaa-sustainable/Backend_Project/tree/master/app/services/gold) | Rules that build the report-ready tables (ad performance, CPIS, landing pages) |
| [`app/services/analytics_cache.py`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/app/services/analytics_cache.py) | How answers are kept and cleared |
| [`admin/src/app/user/analytics/`](https://github.com/saadaa-sustainable/Backend_Project/tree/master/admin/src/app/user/analytics) | One page file per dashboard section |
| [`admin/src/lib/api.ts`](https://github.com/saadaa-sustainable/Backend_Project/blob/master/admin/src/lib/api.ts) | Every request the dashboard makes |
| [`tests/`](https://github.com/saadaa-sustainable/Backend_Project/tree/master/tests) | The tests |
| [`docs/`](https://github.com/saadaa-sustainable/Backend_Project/tree/master/docs) | The guides, including the source of this page |
