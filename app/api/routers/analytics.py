"""Read-only ad performance dashboard endpoint -- backs the "User" section's
Analytics page (admin/src/app/user/analytics). Unlike the Schema Browser's
generic table introspection or the admin-authoring endpoints (Build Table,
Customise Columns) that create new tables, this is a purpose-built,
filterable read over `ad_lifecycle` -- no generic "browse any table" endpoint
exists in this project, deliberately (a generic table/column pass-through
would need to defend against SQL injection on identifiers, not just values;
a fixed target table with an allowlisted sort column sidesteps that
entirely).
"""

from __future__ import annotations

import json as _json
import math
import os
import re as _re
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from collections.abc import Iterable
from typing import Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response

from app.services import kwikchat_csv
from app.services.kwikchat_csv import ACCOUNTS as KWIKCHAT_ACCOUNTS
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import SessionDep
from app.services.ad_customer_mix import read_ad_customer_mix
from app.services.ad_efficiency import calculate_efficiency_scores, get_efficiency_anchors
from app.services.analytics_cache import cached_analytics, invalidate_nightly
from app.services.analytics_trends import SpendTrendWindowNotFound, get_cpis_spend_trends
from app.services.dashboard_sessions import META_SOURCE_SQL
from app.services.gold.cpis import match_ads_to_sku, page_path
from app.services.gold.cpis_value_weighted import RANGE_AGG_SQL, TOTALS_SQL
from app.services import landing_decision
from app.services.reach_anchors import window_anchors

router = APIRouter(prefix="/admin/analytics", tags=["analytics"])

_SORT_COLUMNS = {
    "spend": "spend",
    "roas": "roas",
    "impressions": "impressions",
    "cost_per_ncp": "cost_per_ncp",
    "cost_per_ftewv": "cost_per_ftewv",
}

_DASHBOARD_COLUMNS = (
    "ad_id, ad_name, account_name, campaign_name, ad_effective_status, category, "
    "spend, roas, cost_per_ncp, cost_per_ftewv, purchases, ncp_count, ftewv_count, "
    "impressions, ctr_pct, f1_pass, f2_pass, f3_pass, f4_pass, attribution_setting, "
    "lifecycle_refreshed_at"
)


class AdLifecycleRow(BaseModel):
    ad_id: str
    ad_name: str | None
    account_name: str | None
    campaign_name: str | None
    #: Meta's attribution window code for this ad -- 7d_click,
    #: 7d_click_1d_ev and so on. NULL where none is recorded.
    attribution_setting: str | None = None
    ad_effective_status: str | None
    category: str | None
    spend: float | None
    roas: float | None
    cost_per_ncp: float | None
    cost_per_ftewv: float | None
    purchases: float | None
    ncp_count: float | None
    ftewv_count: float | None
    impressions: float | None
    ctr_pct: float | None
    f1_pass: bool | None
    f2_pass: bool | None
    f3_pass: bool | None
    f4_pass: bool | None
    lifecycle_refreshed_at: datetime | None


class AdLifecycleResponse(BaseModel):
    rows: list[AdLifecycleRow]
    total: int
    category_counts: dict[str, int]


@router.get("/ad-lifecycle", response_model=AdLifecycleResponse)
@cached_analytics(until_nightly=True)
async def get_ad_lifecycle(
    session: SessionDep,
    account_name: str | None = Query(default=None),
    category: str | None = Query(default=None),
    ad_effective_status: str | None = Query(default=None),
    search: str | None = Query(default=None, description="Matches ad_name, case-insensitive substring."),
    sort: Literal["spend", "roas", "impressions", "cost_per_ncp", "cost_per_ftewv"] = Query(default="spend"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> AdLifecycleResponse:
    sort_column = _SORT_COLUMNS[sort]  # `sort` is already Literal-validated by FastAPI

    where_clauses = []
    params: dict[str, object] = {}
    if account_name:
        where_clauses.append("account_name = :account_name")
        params["account_name"] = account_name
    if category:
        where_clauses.append("category = :category")
        params["category"] = category
    if ad_effective_status:
        where_clauses.append("ad_effective_status = :ad_effective_status")
        params["ad_effective_status"] = ad_effective_status
    if search:
        where_clauses.append("ad_name ILIKE :search")
        params["search"] = f"%{search}%"
    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    rows_result = await session.execute(
        text(
            f"SELECT {_DASHBOARD_COLUMNS} FROM ad_lifecycle {where_sql} "
            f"ORDER BY {sort_column} DESC NULLS LAST LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": limit, "offset": offset},
    )
    rows = [AdLifecycleRow(**dict(r._mapping)) for r in rows_result]

    total = (
        await session.execute(text(f"SELECT COUNT(*) FROM ad_lifecycle {where_sql}"), params)
    ).scalar_one()

    counts_result = await session.execute(
        text(f"SELECT category, COUNT(*) FROM ad_lifecycle {where_sql} GROUP BY category"), params
    )
    category_counts = {row[0] or "Uncategorized": row[1] for row in counts_result}

    return AdLifecycleResponse(rows=rows, total=total, category_counts=category_counts)


# ----------------------------------------------------------------------
# Ads Analyse (a.k.a. Creative Testing) -- wide per-ad table combining
# Meta metrics + Shopify-attributed revenue + the F1..F4 fatigue-test
# flags + P0/P1/P2 category. Same row-level-table intent as legacy's
# "Ads Analyse" view (view-ae / ae_table_view).
#
# 2026-08-28: widened. Reading only `ad_performance_summary` (Gold, 20
# columns) hid the F1..F4 flags, cost_per_ncp, cost_per_ftewv,
# ncp_count, ftewv_count, contrib_margin_pct, roas -- which are the
# actual columns Creative Testing users pivot around ("who passed F3",
# "cost per new customer", "which ads have contribution margin > 20%").
# All of that lives in `ad_lifecycle`, which is 1:1 with
# ad_performance_summary on ad_id. Now LEFT JOINs the two so the
# response carries both sides.
#
# Efficiency scores use CTD's original lifetime formulas, with cached
# global benchmarks from ad_lifecycle shared across filters and pages.
# ----------------------------------------------------------------------

#: SELECT-list expression -> ORDER BY expression. Keeping the map here
#: instead of relying on column aliases in ORDER BY means a client
#: passing `sort=cost_per_ncp` targets the JOIN's underlying column
#: unambiguously even if some other column later gets that alias.
_ADS_ANALYSE_SORT_COLUMNS = {
    "spend": "aps.spend",
    "meta_roas": "aps.meta_roas",
    "shopify_roas": "aps.shopify_roas",
    "shopify_revenue": "aps.shopify_revenue",
    "impressions": "aps.impressions",
    "cost_per_ncp": "al.cost_per_ncp",
    "cost_per_ftewv": "al.cost_per_ftewv",
    "contrib_margin_pct": "al.contrib_margin_pct",
    "roas": "al.roas",
}

_ADS_ANALYSE_SELECT = (
    "aps.ad_id, aps.adset_id, aps.campaign_id, aps.account_id, "
    "aps.ad_name, aps.ad_status, aps.ad_effective_status, aps.adset_name, "
    "aps.campaign_name, aps.account_name, aps.category, "
    "aps.spend, aps.impressions, aps.purchases, aps.meta_conv_value, aps.meta_roas, "
    "aps.cost_per_purchase, aps.ctr_pct, "
    "aps.shopify_orders, aps.shopify_revenue, aps.shopify_aov, aps.shopify_roas, "
    "aps.cost_per_shopify_order, aps.gold_refreshed_at, "
    "aps.f1_pass, aps.f2_pass, aps.f3_pass, aps.f4_pass, "
    "al.reach, al.frequency, al.conv_value, "
    "COALESCE(bt.budget_type, 'NONE') AS budget_type, "
    "al.ncp_count, al.ftewv_count, al.cost_per_ncp, al.cost_per_ftewv, "
    "al.roas, al.contrib_margin_pct, al.profit_efficiency, al.cpr_1000, al.cpc_link, "
    "al.checkout_compl_pct, al.cr_lc_pct, al.atc_lc_pct, al.ci_atc_pct, "
    "al.inline_link_clicks AS link_clicks_raw, "
    "al.add_to_cart AS atc_count, "
    "al.checkout_initiate AS ci_count, "
    "al.engagement_count, "
    "al.ad_created_time::date AS ad_created_date, "
    # Historical tagging -- see AdsAnalyseRow's own comments. Sourced
    # from ad_history_milestones so the day-14 replay is precomputed
    # once daily rather than re-derived per request from 1.75M daily
    # rows.
    "ahm.category_at_day_14, ahm.history_status, "
    "ahm.impressions_at_day_14, "
    # Lifetime timing comes from the complete source timeline. Its day
    # counts start at first delivery, unlike the creation-based local
    # day-14 replay. Preserve source NULLs instead of mixing definitions.
    "ame.impressions_50k_date, ame.days_to_50k, "
    "ame.date_of_result, ame.days_to_result, "
    # Derivable columns — SELECT-time so no schema change needed.
    # Formulas match CTD's dashboard.js definitions verbatim.
    "CASE WHEN al.impressions > 0 THEN al.spend * 1000.0 / al.impressions END AS cost_per_1000, "
    "CASE WHEN al.conv_value > 0 "
    "     THEN (aps.shopify_revenue - al.conv_value) / al.conv_value * 100 END AS meta_shop_diff_pct, "
    "CASE WHEN al.reach > 0 THEN al.ftewv_count::numeric / al.reach * 100 END AS pct_reach_ftewv, "
    # ltv_* columns: for lifetime rows these equal reach/frequency (CTD's
    # ae_table_view keeps them separate because it also has windowed rows;
    # this endpoint is lifetime-only until the window-metrics endpoint ships).
    "al.reach AS ltv_reach, "
    "al.frequency AS ltv_frequency, "
    # First delivery from the source; local fallback only for unmirrored ads.
    "fs.first_seen_date, "
    # Asset resolution -- see _ADS_ANALYSE_FROM_ROWS for the priority
    # chain that populates these. asset_match_source tells the UI whether
    # the mapping came from a direct workflow link, CTD's fuzzy match,
    # or a regex parse of the ad_name (verified or synthetic).
    "aam.asset_id, "
    "aam.media        AS asset_media, "
    "aam.match_source AS asset_match_source, "
    "aam.name_conflict AS asset_name_conflict, "
    # Per-ad media (from ad_media silver, populated by
    # scripts/refresh_ad_media.py from raw_dump_meta joins).
    "am.thumbnail_url, am.video_url, am.video_id, "
    "am.landing_page_url, am.link_display_url, am.is_video, "
    "am.effective_object_story_id, "
    # ad_thumbnails from the legacy CTD project (mirrored via
    # scripts/_copy_ad_thumbnails.py). Provides IG permalinks for 89%
    # of ads -- the Instagram /embed/captioned/ iframe is what the
    # frontend uses for high-fidelity previews since it works for
    # dark-post ads (FB plugin doesn't). Also carries the signed video
    # source URL for a small subset of ads.
    "at.instagram_permalink, at.video_source_url"
)

# ── the per-day metric mirror ──────────────────────────────────────
#
# public.ad_daily_external holds one row per (ad, day) from the same
# provenance as the per-ad overlay. Everything the 'delivery' date mode
# shows -- the table rows, the category tiles and the KPI strip -- is
# summed from ONE expression, _DAILY_WINDOW_SOURCE, so the three cannot
# disagree. The mirror covers it as far as the mirror reaches; past
# that boundary it continues from this project's own
# insights_daily_by_ad, because the mirror's source lags and a window
# inside that lag otherwise matched no ad at all.
#
# Availability is checked once per request rather than assumed: an
# install with no source configured has the table absent or empty, and
# an EMPTY mirror must never be read as "every ad spent nothing" -- that
# renders a full page of zeroes, which looks like real data.
_AD_DAILY_EXTERNAL_EXISTS = (
    "SELECT 1 FROM information_schema.tables "
    "WHERE table_schema='public' AND table_name='ad_daily_external'"
)


@cached_analytics(ttl=60.0, max_entries=1)
async def _daily_mirror_bound(session: AsyncSession) -> date | None:
    """Newest day the external daily mirror covers, or None when there is none.

    Returns the boundary rather than a bare "is it there" flag, because
    the mirror is only as current as the system it copies and that
    system lags. Measured 2026-10-13 the mirror ended 2026-10-03 while
    this project's own `insights_daily_by_ad` held every day through
    2026-10-12 -- so every window that lay entirely inside those nine
    days matched no ad at all and Ads Analyse rendered an empty table.
    The date range looked broken; the data was there, in the other
    table. See _DAILY_WINDOW_SOURCE for what is done with the boundary.

    MAX(day) rides ix_ade_day and also answers the emptiness question --
    an absent or empty mirror yields NULL, hence None.
    """
    exists = (await session.execute(text(_AD_DAILY_EXTERNAL_EXISTS))).first()
    if exists is None:
        return None
    row = (await session.execute(text("SELECT MAX(day) FROM public.ad_daily_external"))).first()
    return row[0] if row else None


# The per-(ad, day) series every windowed figure is summed from: the
# external mirror as far as it reaches, this project's own daily table
# beyond it.
#
# The boundary is a single date, not a per-row preference, so no (ad,
# day) pair can be counted twice and no figure inside the mirror's
# coverage changes. It is bound as :mirror_max rather than computed in
# SQL so both branches get a constant predicate and keep their indexes
# -- on this instance a correlated bound turned the delivery scan from
# an index range into a seq scan over 654k rows.
#
# Where the two overlap they agree: measured 2026-10-13 over
# 2026-09-25..2026-10-03, spend was within 0.0% on the days the mirror
# had finished loading (26-27 Sep) and the mirror was SHORT by 3-26% on
# the days it had not. Our own figure was never the lower one, so the
# fallback cannot understate a window.
#
# link_clicks: the mirror takes Meta's inline_link_clicks and falls back
# to outbound_clicks (see sync_ad_metrics_external.DAILY_SELECT_SQL);
# `clicks` is the local column holding the former.
#
# The Shopify pair stays NULL on the fallback branch, which is what the
# mirror does for any window outside its rolling Shopify coverage: the
# overlay fills both from _ATTRIBUTION_DAILY -- this project's own order
# attribution -- on every window regardless. A 0 here would read as
# "this ad sold nothing", a claim the daily series cannot make.
_DAILY_WINDOW_SOURCE = (
    "(SELECT ad_id, day, spend, impressions, reach, conv_value, purchases, "
    "        link_clicks, ncp_count, ftewv_count, shopify_orders, shopify_sales "
    "   FROM public.ad_daily_external "
    "  WHERE day <= CAST(:mirror_max AS date) "
    "  UNION ALL "
    " SELECT ad_id, day, spend, impressions, reach, conv_value, purchases, "
    "        COALESCE(outbound_clicks, clicks) AS link_clicks, "
    "        ncp_count, ftewv_count, "
    "        NULL::numeric AS shopify_orders, NULL::numeric AS shopify_sales "
    "   FROM public.insights_daily_by_ad "
    "  WHERE day > CAST(:mirror_max AS date))"
)

# Per-ad windowed sums for the table rows.
_EXTERNAL_DAILY = (
    "SELECT ad_id, SUM(spend), SUM(impressions), SUM(reach), "
    "       SUM(conv_value), SUM(purchases), SUM(link_clicks), "
    "       SUM(ncp_count), SUM(ftewv_count), "
    "       SUM(shopify_orders), SUM(shopify_sales) "
    f"FROM {_DAILY_WINDOW_SOURCE} d "
    "WHERE ad_id = ANY(:ad_ids) AND day BETWEEN :from_str AND :to_str "
    "GROUP BY ad_id"
)

# Shopify orders/revenue for a window, from THIS project's own
# attribution, keyed on the order's own date.
#
# `ad_daily_external` is supposed to carry these, and on an install
# where its mirror is fully synced it does. Here it does not: measured
# 2026-09-22, ad 120233708339770431 had 340 daily rows spanning
# 2025-10-04..2026-09-20 with shopify_orders = 0 on every one, while
# shopify_order_attribution held 2,919 real orders worth 31.5L for the
# same ad. The windowed overlay took the mirror's zero and overwrote a
# correct figure with it -- an ad showing 49L of Meta conversion value
# beside "0 Shopify orders".
#
# A zero from a source that carries no Shopify data at all is not
# evidence of no sales, which is the same distinction the overlay
# already draws between NULL and 0 further down. This gives it a second
# opinion to check against.
#: Windowed on the IST calendar day, NOT created_at::date.
#:
#: created_at is UTC, so dating by it puts an order placed at 18:32 UTC
#: -- 00:02 the next morning in IST -- in the previous day. That is 7.7%
#: of orders, and it put these columns on a different day boundary from
#: the customer-mix columns beside them, which key on
#: order_customer_type.order_day (IST, like every other analytics table).
#:
#: Verified equal to order_day on all 393,764 orders since 2026-01-01,
#: so this aligns the two without needing the extra join.
#:
#: Written as the IST day expressed as a UTC RANGE, not an expression on the column: (created_at AT TIME ZONE ...)::date cannot use the created_at index and degrades to a filter -- measured 1,925ms against 20ms for this form, on identical rows (19,365).
_ATTRIBUTION_DAILY = (
    "SELECT matched_ad_id, COUNT(*), COALESCE(SUM(total_price), 0) "
    "FROM public.shopify_order_attribution "
    "WHERE matched_ad_id = ANY(:ad_ids) "
    "  AND created_at >= (CAST(:from_str AS date)::timestamp AT TIME ZONE 'Asia/Kolkata') "
    "  AND created_at <  ((CAST(:to_str AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata') "
    "GROUP BY matched_ad_id"
)

# New vs repeat customers per ad, over the same window and the same
# matched_ad_id mapping the Shopify pair above uses, so the four columns
# and shopify_orders agree about which orders belong to the ad.
#
# "New" means the customer's FIRST EVER order, decided from the whole
# order history by scripts/refresh_order_customer_type.py -- not first
# in the window. new_customers equals new orders (a first order is
# unique to a person) and adds up across ads; repeat_customers is
# DISTINCT people and does not, because one person can buy from two ads
# in one window.
# The bounded read and page-scoped SQL live in services/ad_customer_mix.py.

# Fallback daily grain for an install with no source configured: this
# project's own bronze insights. Carries spend / impressions / reach and
# nothing else, and UNION ALLs two bronze tables that overlap, so an
# (ad, day) present in both is counted twice. Kept exactly as it was --
# see the elif branch in get_ads_analyse for why it is not "fixed" here.
_LOCAL_DAILY = (
    "SELECT ad_id, SUM(spend), SUM(impressions), SUM(reach) FROM ("
    "  SELECT raw_payload->>'ad_id' AS ad_id, "
    "         COALESCE(NULLIF(raw_payload->>'spend','')::numeric,0) AS spend, "
    "         COALESCE(NULLIF(raw_payload->>'impressions','')::numeric,0) AS impressions, "
    "         COALESCE(NULLIF(raw_payload->>'reach','')::numeric,0) AS reach "
    "  FROM public.raw_dump_meta_daily "
    "  WHERE raw_payload->>'ad_id' = ANY(:ad_ids) "
    "    AND raw_payload->>'date_start' BETWEEN :from_str AND :to_str "
    "  UNION ALL "
    "  SELECT raw_payload->>'ad_id' AS ad_id, "
    "         COALESCE(NULLIF(raw_payload->>'spend','')::numeric,0), "
    "         COALESCE(NULLIF(raw_payload->>'impressions','')::numeric,0), "
    "         COALESCE(NULLIF(raw_payload->>'reach','')::numeric,0) "
    "  FROM public.raw_dump_meta "
    "  WHERE object_type='insights' "
    "    AND raw_payload->>'ad_id' = ANY(:ad_ids) "
    "    AND raw_payload->>'date_start' BETWEEN :from_str AND :to_str "
    ") u GROUP BY ad_id"
)

# Windowed sums for the KPI strip. Joined onto the SAME filtered ad set
# the table rows come from, so the strip totals what is on screen and
# not a different population.
#
# Aggregate the date range once, then join one row per ad. This avoids
# thousands of separate daily-table probes and keeps the outer ad count
# from being multiplied by the number of active days.
_DELIVERY_TOTALS_SQL = (
    "  SELECT d.ad_id, SUM(d.spend) AS spend, SUM(d.impressions) AS impressions,"
    "         SUM(d.reach) AS reach, SUM(d.conv_value) AS conv_value,"
    "         SUM(d.purchases) AS purchases, SUM(d.link_clicks) AS link_clicks,"
    "         SUM(d.ncp_count) AS ncp_count, SUM(d.ftewv_count) AS ftewv_count,"
    "         SUM(d.shopify_orders) AS shopify_orders,"
    "         SUM(d.shopify_sales) AS shopify_sales,"
    "         BOOL_OR(d.impressions > 0) AS delivered"
    f"    FROM {_DAILY_WINDOW_SOURCE} d"
    "   WHERE d.day BETWEEN :from_date AND :to_date GROUP BY d.ad_id"
)
_DELIVERY_TOTALS_JOIN = f" LEFT JOIN ({_DELIVERY_TOTALS_SQL}) w ON w.ad_id = aps.ad_id"

#: Inspector rule field -> its value over the picked window, from the
#: per-ad sums in _DELIVERY_TOTALS_SQL (alias w). The expressions are the
#: ones the row overlay computes in Python, so a rule and the cell it
#: reads agree. Left out on purpose: reach and frequency (the rows get a
#: de-duplicated reach from elsewhere), the Shopify figures (the rows
#: take those from our own attribution, not this mirror) and the funnel
#: counts, which have no daily source.
_NF_FIELDS: dict[str, str] = {
    "spend": "COALESCE(w.spend, 0)",
    "impressions": "COALESCE(w.impressions, 0)",
    "purchases": "COALESCE(w.purchases, 0)",
    "conv_value": "COALESCE(w.conv_value, 0)",
    "link_clicks_raw": "COALESCE(w.link_clicks, 0)",
    "ncp_count": "COALESCE(w.ncp_count, 0)",
    "ftewv_count": "COALESCE(w.ftewv_count, 0)",
    "roas": "w.conv_value / NULLIF(w.spend, 0)",
    "ctr_pct": "w.link_clicks * 100.0 / NULLIF(w.impressions, 0)",
    "cpc_link": "w.spend / NULLIF(w.link_clicks, 0)",
    "cost_per_1000": "w.spend * 1000.0 / NULLIF(w.impressions, 0)",
    "cost_per_ncp": "w.spend / NULLIF(w.ncp_count, 0)",
    "cost_per_ftewv": "w.spend / NULLIF(w.ftewv_count, 0)",
}
_NF_OPS = {"gte": ">=", "gt": ">", "lte": "<=", "lt": "<", "eq": "=", "ne": "<>"}


def _numeric_filter_sql(rules: list[dict], params: dict[str, object]) -> str | None:
    """The Inspector's rules as one predicate on aps.ad_id, all ANDed.

    A ratio with a zero denominator is NULL, and a NULL fails every
    comparison -- the same as the client, which drops a row whose cell
    is blank. Unknown fields and operators are skipped, never guessed.
    """
    clauses: list[str] = []
    for i, rule in enumerate(rules):
        expr, op = _NF_FIELDS.get(str(rule.get("field", ""))), _NF_OPS.get(str(rule.get("op", "")))
        if not expr or not op:
            continue
        params[f"nf_{i}"] = float(rule["value"])
        clauses.append(f"({expr}) {op} :nf_{i}")
    if not clauses:
        return None
    return (f"aps.ad_id IN (SELECT w.ad_id FROM ({_DELIVERY_TOTALS_SQL}) w "
            f"WHERE {' AND '.join(clauses)})")


# Restricts the ad set to ads that actually delivered in the window --
# the source system's own 'delivery' semantics. Without it the table
# kept every ad ever created and zero-filled the ones that did not run,
# so a one-day window rendered ~14k rows of zeroes and the category
# tiles counted every one of them.
_DELIVERED_ADS_SQL = (
    f"SELECT DISTINCT d.ad_id FROM {_DAILY_WINDOW_SOURCE} d "
    "WHERE d.day BETWEEN :from_date AND :to_date AND d.impressions > 0"
)
_DELIVERED_IN_WINDOW = (
    f"aps.ad_id IN (WITH delivered AS MATERIALIZED ({_DELIVERED_ADS_SQL}) "
    "SELECT ad_id FROM delivered)"
)



# ── Meta Ads Audit & Decision Framework ──────────────────────────────
#
# Encodes the account's own written framework. Every threshold below is
# from that document, not chosen here:
#
#   SCALE    3D LC ROAS > 2.5 AND 7D LC ROAS > 2.5
#            An INDEPENDENT rule -- the document is explicit that the
#            kill/monitor criteria must not be applied to it, so it is
#            evaluated first and short-circuits.
#   PAUSE    3D < 1.5 AND 7D < 1.5, and cost per FTEWV is ABOVE the
#            account's benchmark.
#   REPORT   the same ROAS failure but cost per FTEWV is BELOW the
#            benchmark. The document says to report rather than pause:
#            the ad set is buying cheap first-time visitors even though
#            revenue has not followed, which is a judgement call for a
#            person, not an automatic kill.
#   MONITOR  7D < 1.5 but 3D has recovered above 1.5. Recent
#            improvement, so do not pause yet.
#
# FTEWV benchmark is per account, also from the document.
_FTEWV_BENCHMARK = {"raho saadaa": 15.0, "fourth ad account - sd": 12.0}
#: Accounts the document does not name. 15 is the looser of the two it
#: does, so an unlisted account is never pause-recommended on a
#: threshold stricter than anything written down.
_FTEWV_BENCHMARK_DEFAULT = 15.0

#: How recently an ad set or campaign must have been created to be
#: flagged NEW. Paused entities built in the last few days have not had
#: a fair run -- they are pipeline, not failures -- and reading them as
#: judged is the mistake this flag exists to stop. Seven days rather
#: than the three or four observed, so the flag survives a weekend.
_NEW_ENTITY_DAYS = 7

_SCALE_ROAS = 2.5
_KILL_ROAS = 1.5


def _ftewv_benchmark(account_name: str | None) -> float:
    return _FTEWV_BENCHMARK.get((account_name or "").strip().lower(),
                                _FTEWV_BENCHMARK_DEFAULT)


def _ftewv_expensive(spend: float | None, ftewv: float | None,
                     bench: float) -> bool | None:
    """Is this window's cost per FTEWV above the account's benchmark?

    -> None when the window says nothing: no spend at all means there is
    no cost to be over or under a benchmark.

    Spending with ZERO FTEWV is True, not None. The cost per FTEWV is
    then undefined only in the arithmetic sense -- every rupee bought no
    first-time engaged visitor at all, which is the worst case the gate
    exists to catch, not a missing reading.
    """
    if not spend:
        return None
    if not ftewv:
        return True
    return (spend / ftewv) > bench


def _decide(d3_roas: float | None, d7_roas: float | None,
            account_name: str | None, *,
            d3_spend: float | None = None, d3_ftewv: float | None = None,
            d7_spend: float | None = None, d7_ftewv: float | None = None,
            ) -> tuple[str | None, str | None]:
    """-> (decision, why). None when the inputs cannot support a call.

    Returns None rather than a default verdict when either ROAS window
    is missing: an ad set that simply did not run in the last 3 days has
    no 3D ROAS, and calling that "PAUSE" would recommend killing ad sets
    for being new.

    The kill gate reads cost per FTEWV on BOTH the 3D and the 7D window
    (2026-09-23). Pausing on the 7D figure alone killed ad sets whose
    efficiency had already recovered inside the last three days, and
    pausing on 3D alone would kill on a handful of conversions. An ad
    set is only a pause when it is over its account's benchmark on both.
    Where the two windows disagree it is a MONITOR -- something is
    moving, and the decision can wait a day for them to agree.
    """
    if d3_roas is None or d7_roas is None:
        return None, "not enough recent data"
    # Independent, and deliberately first.
    if d3_roas > _SCALE_ROAS and d7_roas > _SCALE_ROAS:
        return "SCALE", f"3D {d3_roas:.2f} and 7D {d7_roas:.2f} both > {_SCALE_ROAS}"
    if d3_roas < _KILL_ROAS and d7_roas < _KILL_ROAS:
        bench = _ftewv_benchmark(account_name)
        exp3 = _ftewv_expensive(d3_spend, d3_ftewv, bench)
        exp7 = _ftewv_expensive(d7_spend, d7_ftewv, bench)
        roas = f"3D {d3_roas:.2f} and 7D {d7_roas:.2f} both < {_KILL_ROAS}"

        def _cpf(spend: float | None, ftewv: float | None) -> str:
            if not spend:
                return "no spend"
            if not ftewv:
                return "no FTEWV at all"
            return f"Rs{spend / ftewv:.2f}"

        detail = (f"cost/FTEWV 3D {_cpf(d3_spend, d3_ftewv)}, "
                  f"7D {_cpf(d7_spend, d7_ftewv)} vs the Rs{bench:.0f} benchmark")
        # Both windows expensive -> the efficiency case agrees with the
        # ROAS case, and there is nothing left to wait for.
        if exp3 and exp7:
            return "PAUSE", f"{roas}; {detail} -- over on both windows"
        # Both cheap: the REPORT case from the framework. It is buying
        # first-time engaged visitors below benchmark despite the ROAS.
        if exp3 is False and exp7 is False:
            return "REPORT", (f"{roas}, but {detail} -- under on both windows, "
                              f"review before pausing")
        # One window over, the other under (or silent). Not a kill.
        return "MONITOR", (f"{roas}; {detail} -- the two windows disagree, "
                           f"so hold rather than pause")
    if d7_roas < _KILL_ROAS <= d3_roas:
        return "MONITOR", (f"7D {d7_roas:.2f} < {_KILL_ROAS} but 3D has recovered to "
                           f"{d3_roas:.2f} -- may be recovering")
    return "OK", f"3D {d3_roas:.2f}, 7D {d7_roas:.2f} -- no rule triggered"


def _decision_sql(level: str) -> str:
    """SQL mirror of `_decide`, for the WHERE clause.

    Duplicated logic is a real cost, so the two are kept adjacent and the
    thresholds come from the same module constants. It exists because
    filtering in Python would only filter the page that was fetched --
    500 rows of 3,008 -- and a tile saying 150 that reveals 85 is worse
    than no tile.
    """
    bench = ("CASE LOWER(COALESCE(i.account_name, acct.account_name)) "
             + " ".join(f"WHEN '{k}' THEN {v}" for k, v in _FTEWV_BENCHMARK.items())
             + f" ELSE {_FTEWV_BENCHMARK_DEFAULT} END")
    # COALESCE the revenue, do NOT coalesce the spend. An ad set that
    # spent and earned nothing has a real ROAS of 0 and is a pause
    # candidate; one that did not spend has no ROAS at all and must stay
    # UNRATED. Leaving revenue NULL made the first case read as the
    # second and the SQL filter returned 27 PAUSE against Python's 150.
    d3 = "(COALESCE(rl.d3_lc_revenue, 0) / NULLIF(rm.d3_spend, 0))"
    d7 = "(COALESCE(rl.d7_lc_revenue, 0) / NULLIF(rm.d7_spend, 0))"

    # Mirror of `_ftewv_expensive`, per window. NULL when the window has
    # no spend; TRUE when it spent and produced no FTEWV at all, which
    # is the worst case and not a missing reading.
    def expensive(p: int) -> str:
        return (f"CASE WHEN COALESCE(rm.d{p}_spend, 0) = 0 THEN NULL "
                f"     WHEN COALESCE(rm.d{p}_ftewv, 0) = 0 THEN TRUE "
                f"     ELSE (rm.d{p}_spend / rm.d{p}_ftewv) > {bench} END")

    exp3, exp7 = expensive(3), expensive(7)
    return (
        f"CASE WHEN {d3} IS NULL OR {d7} IS NULL THEN 'UNRATED' "
        f"     WHEN {d3} > {_SCALE_ROAS} AND {d7} > {_SCALE_ROAS} THEN 'SCALE' "
        f"     WHEN {d3} < {_KILL_ROAS} AND {d7} < {_KILL_ROAS} "
        # Both windows over the benchmark -> pause. Both under ->
        # report. Anything else (including one window silent) is a
        # disagreement between the two, and holds as a monitor.
        f"          THEN CASE WHEN ({exp3}) AND ({exp7}) THEN 'PAUSE' "
        f"                    WHEN ({exp3}) IS FALSE AND ({exp7}) IS FALSE THEN 'REPORT' "
        f"                    ELSE 'MONITOR' END "
        f"     WHEN {d7} < {_KILL_ROAS} AND {d3} >= {_KILL_ROAS} THEN 'MONITOR' "
        f"     ELSE 'OK' END"
    )

# ── CBO / ABO: where the budget actually lives ───────────────────────
#
# Meta puts a budget at exactly one level. Campaign Budget Optimisation
# holds it on the campaign and lets Meta move money between ad sets; Ad
# Set Budget Optimisation holds it on each ad set. Verified mutually
# exclusive on this account 2026-09-23: 2,257 ad sets CBO, 1,111 ABO,
# ZERO carrying a budget at both levels, 4 at neither.
#
# Ads have no budget of their own at any time -- Meta's model has none --
# so an ad inherits its ad set's classification.
#
# NULLIF(...,'0') because Meta returns the string '0' for "not set" as
# well as leaving the field absent, and a bare NOT NULL counts '0' as a
# real budget.
_BUDGET_TYPE_SQL = """
    SELECT s.adset_id,
           s.campaign_id,
           CASE
             WHEN NULLIF(c.daily_budget,'0') IS NOT NULL
               OR NULLIF(c.lifetime_budget,'0') IS NOT NULL THEN 'CBO'
             WHEN NULLIF(s.daily_budget,'0') IS NOT NULL
               OR NULLIF(s.lifetime_budget,'0') IS NOT NULL THEN 'ABO'
             ELSE 'NONE'
           END AS budget_type
      FROM public.meta_adsets s
      LEFT JOIN public.meta_campaigns c ON c.campaign_id = s.campaign_id
"""

#: Campaign grain: a campaign is CBO when it holds the budget itself,
#: ABO when its ad sets do. Derived from the same source so the two
#: levels can never disagree about one campaign.
#: Self-contained predicate on aps.adset_id. The filter has to work
#: inside the `picked` pre-selection CTE, which selects from
#: ad_performance_summary alone and has no access to the joined `bt`
#: alias -- referencing it there fails with "missing FROM-clause entry".
_BUDGET_TYPE_PRED = """
    COALESCE((SELECT CASE
                       WHEN NULLIF(c.daily_budget,'0') IS NOT NULL
                         OR NULLIF(c.lifetime_budget,'0') IS NOT NULL THEN 'CBO'
                       WHEN NULLIF(s.daily_budget,'0') IS NOT NULL
                         OR NULLIF(s.lifetime_budget,'0') IS NOT NULL THEN 'ABO'
                       ELSE 'NONE' END
                FROM public.meta_adsets s
                LEFT JOIN public.meta_campaigns c ON c.campaign_id = s.campaign_id
               WHERE s.adset_id = aps.adset_id), 'NONE')
"""

_BUDGET_TYPE_CAMPAIGN_SQL = """
    SELECT c.campaign_id,
           CASE
             WHEN NULLIF(c.daily_budget,'0') IS NOT NULL
               OR NULLIF(c.lifetime_budget,'0') IS NOT NULL THEN 'CBO'
             WHEN EXISTS (SELECT 1 FROM public.meta_adsets s
                           WHERE s.campaign_id = c.campaign_id
                             AND (NULLIF(s.daily_budget,'0') IS NOT NULL
                               OR NULLIF(s.lifetime_budget,'0') IS NOT NULL)) THEN 'ABO'
             ELSE 'NONE'
           END AS budget_type
      FROM public.meta_campaigns c
"""

# ── de-duplicated reach snapshots (public.ad_reach_cumulative) ────────
#
# Reach counts PEOPLE, so it cannot be summed across days: a person who
# saw an ad on five days is one person, not five. Measured against Meta
# on 2026-09-01..15, the daily sum overstated account reach by 2.55x
# (13,995,699 vs a true 5,481,912). Every column here therefore comes
# from snapshots Meta itself de-duplicated -- scripts/fetch_reach_cumulative.py
# stores cumulative reach over a growing window [epoch, as_of_date],
# which turns incremental reach into a subtraction with no further API
# calls.
#
# DISTINCT ON picks the newest snapshot at or before the anchor rather
# than requiring an exact hit, so a custom range that falls between
# stored anchors still answers -- and `as_of_date` comes back with the
# value so the caller can say which day it actually describes instead
# of implying the one that was asked for.
# `epoch_date = :epoch` is NOT optional. The table stores two unrelated
# shapes of row under the same columns: CUMULATIVE snapshots, whose
# epoch is the fetcher's --epoch, and EXACT WINDOWS (the Rolling 3/7/14/
# 28D groups), whose epoch is the window's own start. Without the epoch
# predicate a 3-day window row is the newest row for its entity, so
# DISTINCT ON returns 3 days of reach where the caller asked for
# cumulative -- reading Latest Reach as a few thousand people instead of
# a few million, and Incr. Reach as a large negative clamped to 0.
_REACH_ANCHOR_SQL = (
    "SELECT DISTINCT ON (entity_id) entity_id, cumulative_reach, as_of_date "
    "  FROM public.ad_reach_cumulative "
    " WHERE level = :level AND entity_id = ANY(:entity_ids) "
    "   AND epoch_date = :epoch "
    "   AND as_of_date <= :anchor "
    " ORDER BY entity_id, as_of_date DESC"
)

# Each entity's two most recent snapshots at or before the anchor.
#
# This is the "Lifetime" path, and it is the ORIGINAL CTD definition of
# these columns: the legacy `ae_reach_recent` view took each ad's latest
# and previous delivered days and subtracted them. That reading needs no
# date range at all, which is exactly why the columns were meaningful on
# an unbounded view in the old dashboard. A window, when the user picks
# one, overrides it with the stricter from/to anchors.
_REACH_RECENT_TWO_SQL = (
    "SELECT entity_id, cumulative_reach, as_of_date, epoch_date, rn FROM ("
    "  SELECT entity_id, cumulative_reach, as_of_date, epoch_date,"
    "         row_number() OVER (PARTITION BY entity_id"
    "                            ORDER BY as_of_date DESC) AS rn"
    "    FROM public.ad_reach_cumulative"
    "   WHERE level = :level AND entity_id = ANY(:entity_ids)"
    "     AND epoch_date = :epoch"
    "     AND as_of_date <= :anchor"
    ") t WHERE rn <= 2"
)

# Spend over exactly the interval the incremental reach covers --
# (prev_as_of, latest_as_of]. Deriving it rather than reusing the row's
# `spend` is what lets Cost / 1k Incr. exist outside 'delivery' mode:
# the row's spend is lifetime there, and pairing lifetime spend with a
# windowed reach is the basis mismatch that has produced a wrong
# headline number in this file twice.
#
# Parameterised by grain so the ad-set and campaign roll-ups get the same
# column rather than a blank one: the arithmetic is identical, only the
# daily table and its id column change.
def _reach_interval_spend_sql(table: str, id_col: str) -> str:
    return (
        f"SELECT {id_col}, COALESCE(SUM(spend), 0) "
        f"  FROM public.{table} "
        f" WHERE {id_col} = ANY(:ad_ids) AND day > :after AND day <= :until "
        f" GROUP BY {id_col}"
    )


_REACH_INTERVAL_SPEND_SQL = _reach_interval_spend_sql("insights_daily_by_ad", "ad_id")

_REACH_TABLE_EXISTS = (
    "SELECT 1 FROM information_schema.tables "
    "WHERE table_schema='public' AND table_name='ad_reach_cumulative'"
)


@cached_analytics(ttl=60.0, max_entries=1)
async def _reach_snapshots_ready(session: AsyncSession) -> bool:
    """Whether the reach snapshot table exists and has anything in it.

    Kept behind a probe because the five reach columns ship ahead of a
    full backfill: an install that has not run the fetcher yet should
    see em dashes, not a 500.
    """
    if (await session.execute(text(_REACH_TABLE_EXISTS))).first() is None:
        return False
    return (
        await session.execute(text("SELECT 1 FROM public.ad_reach_cumulative LIMIT 1"))
    ).first() is not None


async def _reach_anchor(
    session: AsyncSession, *, level: str, entity_ids: list[str], anchor: date,
    epoch: date,
) -> dict[str, tuple[int, date]]:
    """{entity_id: (cumulative_reach, snapshot_date)} at or before `anchor`."""
    if not entity_ids:
        return {}
    result = await session.execute(text(_REACH_ANCHOR_SQL), {
        "level": level, "entity_ids": entity_ids, "anchor": anchor,
        "epoch": epoch,
    })
    return {r[0]: (int(r[1] or 0), r[2]) for r in result}


async def _reach_recent_two(
    session: AsyncSession, *, level: str, entity_ids: list[str], anchor: date,
    epoch: date,
) -> tuple[dict[str, tuple[int, date]], dict[str, tuple[int, date]]]:
    """(latest, previous) maps from each entity's two newest snapshots.

    The unbounded-range reading of these columns: "what did this ad add
    between its last two snapshots", which is answerable without a date
    filter. Returns the same shape as `_reach_anchor` so the caller can
    treat the two paths identically.
    """
    if not entity_ids:
        return {}, {}
    result = await session.execute(text(_REACH_RECENT_TWO_SQL), {
        "level": level, "entity_ids": entity_ids, "anchor": anchor,
        "epoch": epoch,
    })
    latest: dict[str, tuple[int, date]] = {}
    prev: dict[str, tuple[int, date]] = {}
    for entity_id, reach, as_of, _epoch, rn in result:
        (latest if rn == 1 else prev)[entity_id] = (int(reach or 0), as_of)
    return latest, prev


@cached_analytics(ttl=300.0, max_entries=1)
async def _reach_epoch(session: AsyncSession) -> date | None:
    """The window start every cumulative snapshot is measured from.

    Read rather than hard-coded: it is a `--epoch` flag on the fetcher,
    and a constant duplicated here would silently disagree with the data
    the first time someone changes it.
    """
    # MIN, and across every level. MAX was safe only while the table
    # held cumulative rows alone; the exact-window rows that feed the
    # Rolling groups carry their own window start as `epoch_date`, and
    # the newest of those is a few days ago -- so MAX now returns a
    # rolling window start rather than the epoch. The `level = 'ad'`
    # scope went with it: the fetcher can be run per level, and the
    # epoch is a property of the fetch, not of a grain.
    return (await session.execute(text(
        "SELECT MIN(epoch_date) FROM public.ad_reach_cumulative"
    ))).scalar_one_or_none()


@cached_analytics(ttl=60.0, max_entries=4)
async def _reach_spend_bound(session: AsyncSession, table: str) -> date | None:
    """Newest day `table` holds spend for -- the latest day reach may anchor on.

    The reach snapshots and the daily spend tables are filled by
    DIFFERENT steps of the nightly, so they routinely end on different
    days: measured 2026-10-21, `ad_reach_cumulative` held 21 Oct while
    `insights_daily_by_ad` and `insights_daily_by_campaign` both stopped
    at 20 Oct. Anchoring reach on the requested `to_date` then put two
    different spans on one row -- Latest / Prev / Incr. Reach describing
    22 Sep..21 Oct while spend, ROAS and the rolling 3/7D columns beside
    them described 22 Sep..20 Oct.

    `Cost / 1k Incr.` is where that actually lies: it divided the spend
    of 29 days by the reach of 30, so it read cheap. Clamping here is
    the cheaper half of the fix -- the larger error was snapshot vintage,
    see --refetch in scripts/refresh_all_daily.py.
    """
    row = (await session.execute(
        text(f"SELECT MAX(day) FROM public.{table}"))).first()
    return row[0] if row else None


async def _reach_interval_spend(
    session: AsyncSession, *, ad_ids: list[str], after: date, until: date,
    table: str = "insights_daily_by_ad", id_col: str = "ad_id",
) -> dict[str, float]:
    """Spend per entity over (after, until] -- the incremental reach's own span."""
    if not ad_ids or after >= until:
        return {}
    result = await session.execute(
        text(_reach_interval_spend_sql(table, id_col)),
        {"ad_ids": ad_ids, "after": after, "until": until},
    )
    return {r[0]: float(r[1] or 0) for r in result}

# True for exactly the ads the asset resolver below produces a non-NULL
# asset_id for -- i.e. the ads whose "Asset ID" column is populated in
# the UI.
#
# Written WITHOUT the asset joins on purpose. The resolver lives in
# _ADS_ANALYSE_FROM_ROWS, which only the row query uses; COUNT / totals /
# category-counts run against _ADS_ANALYSE_FROM_AGG. A filter expressed
# in terms of the resolver's output column could therefore only be
# applied to the rows, and the table would silently disagree with the
# count above it and the KPI tiles beside it -- the exact class of bug
# the delivery-window work went out of its way to fix. Restating the
# predicate over aps alone keeps all four queries filtering the same
# population.
#
# The three EXISTS cover the `direct` and `ctd_matched` tiers; the three
# regexes cover `name_parsed` and `name_synthetic` alike, since both are
# reached only when a code is present in ad_name (name_parsed just also
# finds it in a register). COALESCE because a NULL ad_name would make the
# whole OR-chain NULL, which would drop those ads out of BOTH sides of
# the filter rather than putting them on the "no asset" side where they
# belong.
_HAS_ASSET_ID = (
    "EXISTS (SELECT 1 FROM public.ad_asset_map m WHERE m.ad_id = aps.ad_id)"
)

# Base FROM used by COUNT / totals / category-counts. Deliberately does
# NOT include the first_seen LATERAL nor the asset-lookup subquery --
# neither is referenced by aggregate SELECTs, and the LATERAL costs one
# ad_insights probe per aps row (~40s cold on a 220k-ad table). Only the
# row query pays for those joins, via _ADS_ANALYSE_FROM_ROWS below.
_ADS_ANALYSE_FROM_AGG = (
    "FROM ad_performance_summary aps "
    "LEFT JOIN ad_lifecycle al ON al.ad_id = aps.ad_id "
    # Historical tagging. A plain PK join onto a ~14.9k-row table, so it
    # costs nothing next to the joins around it.
    "LEFT JOIN public.ad_history_milestones ahm ON ahm.ad_id = aps.ad_id "
    # CBO / ABO. Joined on the AGG clause, not the row clause, so the
    # filter reaches the count and the category tiles too -- a filter
    # applied to rows alone makes the table disagree with the number
    # above it, which has happened in this file before.
    f"LEFT JOIN ({_BUDGET_TYPE_SQL}) bt ON bt.adset_id = COALESCE(al.adset_id, aps.adset_id)"
)

# Source timing uses first positive delivery across the full history.
# An existing source row with NULL first_seen has no known delivery; do
# not replace it with a date from incomplete local reporting. CASE also
# avoids probing ad_insights for ads already covered by the mirror.
_ROWS_PICK_FS = (
    " LEFT JOIN public.ad_metrics_external ame ON ame.ad_id = aps.ad_id"
    " LEFT JOIN LATERAL ("
    "  SELECT CASE WHEN ame.ad_id IS NOT NULL THEN ame.first_seen_date"
    "    ELSE (SELECT MIN(ai.date_start) FROM ad_insights ai WHERE ai.ad_id = aps.ad_id)"
    "  END AS first_seen_date"
    ") fs ON true"
)

# Row queries pay for timing lookups only after selecting the page.
# Aggregate queries need them only when filtering by first_seen.
_ADS_ANALYSE_FROM = _ADS_ANALYSE_FROM_AGG + _ROWS_PICK_FS


# Row-fetching FROM: extends the base with an asset-lookup that
# resolves each ad_id to an asset_id from one of the three mirrored
# CTD tables (content_asset_register / content_graphic_register /
# content_influencer_posts).
#
# Priority chain (first match wins):
#   1  direct           -- content_*_register.ad_id = aps.ad_id
#                          (workflow-optimiser wrote the link explicitly)
#   2  ctd_matched      -- content_*_register.matched_ad_id = aps.ad_id
#                          (CTD's substring matcher against primary_table.ad_name)
#   3  name_parsed      -- regex-extracted from aps.ad_name AND the extracted
#                          code exists in a register table
#   4  name_synthetic   -- regex-extracted from aps.ad_name, code NOT in any
#                          register table yet. Surfaced anyway so a merchant
#                          can trace which asset the ad_name references.
#
# 2026-09-03 refactor: what used to be one giant per-row LATERAL now
# splits into (a) a subquery-joined ad_id -> asset map (materialised
# ONCE per query for the direct + ctd_matched sources -- ~2000 rows
# total, hashed) and (b) a small regex-parse LATERAL per row that only
# fires when direct/matched missed. Cuts /ads-analyse from ~25s to
# a couple of seconds because we no longer scan the 3 register tables
# per row.
#
# Regex patterns match the observed nomenclature conventions:
#   Video      SDCSS_BST_CPL001-0026_20_03_2026   -> CPL001-0026   ({3 letters}{3 digits}-{4 digits})
#   Graphic    SDCP_VRP_MH_SC_GAD-Dec-627         -> GAD-Dec-627   (GAD-<Mon>-<n>)
#   Influencer SIF-11695-P1-username-VRP-...      -> SIF-11695-P1  (SIF-<n>-P<n>)
#
# The asset lookup is deliberately NOT in the base FROM used by
# COUNT/totals queries -- row query only.
# Row-fetching FROM. The asset lookup is a plain PK join onto
# public.ad_asset_map, built nightly by scripts/refresh_ad_asset_map.py.
#
# It used to be a union subquery over three register tables plus a
# per-row regex LATERAL, resolved at request time on every uncached hit.
# That had three problems: it cost real latency, nothing outside this one
# query could read the result, and the register columns it keyed on
# (`ad_id`, `matched_ad_id`) are hand-filled upstream and drift. The map
# now matches on ad NAME only -- see that script's docstring for why the
# two ad_id-pointer tiers were dropped, and for the measurement showing
# they contributed 2 unique ads out of ~6,900.
_ADS_ANALYSE_FROM_ROWS = _ADS_ANALYSE_FROM + (
    " LEFT JOIN public.ad_asset_map aam ON aam.ad_id = aps.ad_id"
    # ad_media silver -- per-ad thumbnail / video / landing-URL flatten
    # from raw_dump_meta (via scripts/refresh_ad_media.py). Coverage is
    # 19% today: only ads with an asset_feed_spec resolve. Adding a
    # separate /adcreatives fetcher for the remaining 81% is a follow-up.
    " LEFT JOIN public.ad_media am ON am.ad_id = aps.ad_id"
    " LEFT JOIN public.ad_thumbnails at ON at.ad_id = aps.ad_id"
)


#: Narrow relations the row query needs BEFORE it can pick its page:
#: `al` when the sort or the created-date filter touches ad_lifecycle,
#: `fs` when the first_seen filter does.
_ROWS_PICK_AL = " LEFT JOIN ad_lifecycle al ON al.ad_id = aps.ad_id"


def _ads_analyse_rows_sql(where_sql: str, sort_column: str) -> str:
    """Two stages: pick the page's ad_ids off the narrowest possible
    relation set, then join the wide tables to just those rows.

    Joining first and limiting last is what made this endpoint time out.
    ad_lifecycle is 205 columns over a 26 MB heap, and the single-stage
    query hash-joined all of it -- plus an ad_insights probe for every
    one of ~11k candidate rows -- to return 50. Cold, that measured 90s
    to over 180s and returned HTTP 500 on the statement timeout; warm it
    was 0.8s, so the whole cost was reading a table the answer barely
    touches. Limiting first turns the wide joins into 50 PK lookups.

    The pick stage carries ad_lifecycle / the first_seen LATERAL only
    when the sort or a filter actually references them -- on the default
    `spend` sort it reads ad_performance_summary alone.
    """
    needs_al = sort_column.startswith("al.") or "al." in where_sql
    needs_fs = "fs." in where_sql
    pick_from = "FROM ad_performance_summary aps"
    if needs_al:
        pick_from += _ROWS_PICK_AL
    if needs_fs:
        pick_from += _ROWS_PICK_FS
    return (
        # MATERIALIZED is load-bearing. Postgres inlines CTEs by default
        # since v12, which flattens this straight back into the single
        # wide join it exists to avoid -- measured 25s inlined against
        # sub-second materialised.
        "WITH picked AS MATERIALIZED ("
        f" SELECT aps.ad_id, {sort_column} AS _sort {pick_from} {where_sql}"
        f" ORDER BY {sort_column} DESC NULLS LAST LIMIT :limit OFFSET :offset"
        ") "
        # OFFSET 0 keeps this parameterized lookup from being flattened.
        # A materialized page alone still let the planner join all 20k wide
        # lifecycle rows before joining picked at the end of the plan.
        "SELECT details.* FROM picked CROSS JOIN LATERAL ("
        f"SELECT {_ADS_ANALYSE_SELECT} {_ADS_ANALYSE_FROM_ROWS} "
        "WHERE aps.ad_id = picked.ad_id OFFSET 0) details "
        "ORDER BY picked._sort DESC NULLS LAST"
    )


def _ads_analyse_aggregate_from(where_sql: str, *, lifetime_totals: bool = False) -> str:
    # Counts, categories and totals must resolve the same first_seen
    # date as the page picker; other filters avoid this join entirely.
    source = "FROM ad_performance_summary aps"
    if lifetime_totals or "al." in where_sql:
        source += _ROWS_PICK_AL
    if "fs." in where_sql:
        source += _ROWS_PICK_FS
    return source


def _ads_analyse_count_sql(where_sql: str) -> str:
    return f"SELECT COUNT(*) {_ads_analyse_aggregate_from(where_sql)} {where_sql}"


def _ads_analyse_category_counts_sql(where_sql: str) -> str:
    return (
        f"SELECT COALESCE(aps.category, 'Uncategorized'), COUNT(*) "
        f"{_ads_analyse_aggregate_from(where_sql)} {where_sql} GROUP BY 1"
    )


def _ads_analyse_totals_sql(where_sql: str, *, windowed: bool) -> str:
    """The KPI strip, over the same filter set as the table.

    `windowed` picks the delivery-mode variant, which re-sums every
    counter from the per-day mirror across the picked window and takes
    BLENDED ratios (sum / sum). Blended, not a mean of per-ad ratios:
    summing the parts and dividing once is the only figure that divides
    out to the spend and revenue tiles printed beside it -- a mean would
    let a Rs 200 ad with one sale outweigh a Rs 2,00,000 ad.

    The lifetime variant keeps AVG for the rate-style metrics, with
    NULLs excluded so a handful of unpopulated rows don't drag the tile
    to zero.

    Both are built here rather than inline so scripts/check_sql_syntax.py
    parses the exact string the endpoint executes. The one time a query
    in this repo shipped broken, what had been verified was a
    hand-edited copy of it.
    """
    if windowed:
        return (
            "SELECT COUNT(*) AS ad_count, "
            "COALESCE(SUM(w.spend),0) AS spend, "
            "COALESCE(SUM(w.impressions),0) AS impressions, "
            "COALESCE(SUM(w.reach),0) AS reach, "
            "COALESCE(SUM(w.purchases),0) AS purchases, "
            "COALESCE(SUM(w.conv_value),0) AS conv_value, "
            "SUM(w.shopify_orders) AS shopify_orders, "
            "SUM(w.shopify_sales) AS shopify_revenue, "
            "COALESCE(SUM(w.ncp_count),0) AS ncp_count, "
            "COALESCE(SUM(w.ftewv_count),0) AS ftewv_count, "
            "SUM(w.conv_value) / NULLIF(SUM(w.spend),0) AS avg_meta_roas, "
            "SUM(w.shopify_sales) / NULLIF(SUM(w.spend),0) AS avg_shopify_roas, "
            "SUM(w.link_clicks) * 100.0 / NULLIF(SUM(w.impressions),0) AS avg_ctr_pct "
            f"{_ads_analyse_aggregate_from(where_sql)}{_DELIVERY_TOTALS_JOIN} {where_sql}"
        )
    return (
        "SELECT COUNT(*) AS ad_count, "
        "COALESCE(SUM(aps.spend),0) AS spend, "
        "COALESCE(SUM(aps.impressions),0) AS impressions, "
        "COALESCE(SUM(al.reach),0) AS reach, "
        "COALESCE(SUM(aps.purchases),0) AS purchases, "
        "COALESCE(SUM(al.conv_value),0) AS conv_value, "
        "COALESCE(SUM(aps.shopify_orders),0) AS shopify_orders, "
        "COALESCE(SUM(aps.shopify_revenue),0) AS shopify_revenue, "
        "COALESCE(SUM(al.ncp_count),0) AS ncp_count, "
        "COALESCE(SUM(al.ftewv_count),0) AS ftewv_count, "
        "AVG(NULLIF(aps.meta_roas,0)) AS avg_meta_roas, "
        "AVG(NULLIF(aps.shopify_roas,0)) AS avg_shopify_roas, "
        "AVG(NULLIF(aps.ctr_pct,0)) AS avg_ctr_pct, "
        # Overview-Performance sums (see AdsAnalyseTotals docstring).
        # ad_lifecycle carries these as lifetime accumulators so a plain
        # SUM matches CTD's Overview strip. outbound_clicks is stored as
        # Meta's JSONB action-array (one row per action_type); extract
        # the outbound_click value out of element 0 to keep the tile a
        # scalar. Same pattern CTD's primary_sync.py uses.
        "COALESCE(SUM(al.thruplays),0) AS thruplays, "
        "COALESCE(SUM(al.three_sec_video_plays),0) AS three_sec_video_plays, "
        "COALESCE(SUM(((al.outbound_clicks->0)->>'value')::numeric),0) AS outbound_clicks, "
        "COALESCE(SUM(al.post_engagements),0) AS post_engagements "
        f"{_ads_analyse_aggregate_from(where_sql, lifetime_totals=True)} {where_sql}"
    )


def _ads_analyse_summary_sql(row_where: str, base_where: str, *, windowed: bool) -> str:
    # Category tiles intentionally ignore the selected category. Totals and
    # the row count include it. Share the costly delivery scan across both.
    prefix = ""
    if _DELIVERED_IN_WINDOW in base_where:
        if windowed:
            # Delivery membership and KPI values need the same date range.
            # Scan it once, retaining zero-impression days in the sums while
            # requiring at least one positive-impression day for membership.
            prefix = (
                f"WITH window_metrics AS MATERIALIZED ({_DELIVERY_TOTALS_SQL}), "
                "delivered AS MATERIALIZED (SELECT ad_id FROM window_metrics WHERE delivered) "
            )
        else:
            prefix = f"WITH delivered AS MATERIALIZED ({_DELIVERED_ADS_SQL}) "
        row_where = row_where.replace(_DELIVERED_IN_WINDOW, "aps.ad_id IN (SELECT ad_id FROM delivered)")
        base_where = base_where.replace(_DELIVERED_IN_WINDOW, "aps.ad_id IN (SELECT ad_id FROM delivered)")
    totals = _ads_analyse_totals_sql(row_where, windowed=windowed)
    if windowed and prefix:
        totals = totals.replace(_DELIVERY_TOTALS_JOIN, " LEFT JOIN window_metrics w ON w.ad_id = aps.ad_id")
    return (
        prefix + "SELECT (SELECT to_jsonb(t) FROM (" + totals + ") t) AS totals, "
        "COALESCE((SELECT jsonb_object_agg(category, n) FROM ("
        "SELECT COALESCE(aps.category, 'Uncategorized') AS category, COUNT(*) AS n "
        f"{_ads_analyse_aggregate_from(base_where)} {base_where} GROUP BY 1"
        ") c), '{}'::jsonb) AS category_counts"
    )


@cached_analytics(until_nightly=True)
async def _get_ads_analyse_summary(
    session: AsyncSession, row_where: str, base_where: str, params: dict[str, Any], windowed: bool,
) -> dict[str, Any]:
    result = (await session.execute(
        text(_ads_analyse_summary_sql(row_where, base_where, windowed=windowed)), params,
    )).mappings().one()
    return {key: _json.loads(value) if isinstance(value, str) else value for key, value in result.items()}


class AdsAnalyseRow(BaseModel):
    ad_id: str
    adset_id: str | None
    campaign_id: str | None
    account_id: str | None
    ad_name: str | None
    ad_status: str | None
    ad_effective_status: str | None
    adset_name: str | None
    campaign_name: str | None
    account_name: str | None
    category: str | None
    spend: float | None
    impressions: float | None
    reach: float | None
    frequency: float | None
    purchases: float | None
    conv_value: float | None
    meta_conv_value: float | None
    meta_roas: float | None
    cost_per_purchase: float | None
    ctr_pct: float | None
    shopify_orders: float | None
    shopify_revenue: float | None
    #: New vs repeat customers, and the sales from each. See
    #: services/ad_customer_mix.py -- repeat_customers is distinct people and
    #: must not be summed across rows.
    new_customers: int | None = None
    repeat_customers: int | None = None
    new_customer_sales: float | None = None
    repeat_customer_sales: float | None = None
    shopify_aov: float | None
    shopify_roas: float | None
    cost_per_shopify_order: float | None
    gold_refreshed_at: datetime | None
    #: Fatigue-test / creative-diagnostic flags -- see ad_lifecycle's
    #: F1..F4 column comments for the exact thresholds each one enforces.
    #: Exposed so a Creative Testing UI can filter to "F1 passed", "F1-F3
    #: passed but F4 failed", etc. without the caller having to know the
    #: raw metrics behind each rule.
    f1_pass: bool | None
    f2_pass: bool | None
    f3_pass: bool | None
    f4_pass: bool | None
    ncp_count: float | None
    ftewv_count: float | None
    cost_per_ncp: float | None
    cost_per_ftewv: float | None
    #: Meta-side ROAS from ad_lifecycle (conv_value / spend). Distinct
    #: from `meta_roas` in ad_performance_summary -- that column reads
    #: from the same source but rounds/typecasts differently in the Gold
    #: build; both are exposed so the UI can match whatever CTD number
    #: users are used to.
    roas: float | None
    contrib_margin_pct: float | None
    profit_efficiency: float | None
    cpr_1000: float | None
    # Lifetime efficiency ratios against all ads, including when the
    # delivery overlay replaces the displayed raw metrics with a window.
    blended_eff: float | None = None
    delivery_eff: float | None = None
    sales_spend_eff: float | None = None
    cpr_eff: float | None = None
    ftv_contrib_eff: float | None = None
    ftev_volume: float | None = None
    ncp_cost_eff: float | None = None
    roas_eff: float | None = None
    profit_vol_eff: float | None = None
    cpc_link: float | None
    checkout_compl_pct: float | None
    cr_lc_pct: float | None
    atc_lc_pct: float | None
    ci_atc_pct: float | None
    ad_created_date: date | None
    # Tier-2 derivable columns (computed in the SELECT, no schema change)
    link_clicks_raw: float | None
    atc_count: float | None
    ci_count: float | None
    engagement_count: float | None
    cost_per_1000: float | None
    #: (shopify_revenue - conv_value) / conv_value * 100 -- CTD's "Meta
    #: over-reporting" metric. Negative means Meta reported MORE than
    #: Shopify's ground-truth revenue; positive means Meta under-reported.
    meta_shop_diff_pct: float | None
    pct_reach_ftewv: float | None
    ltv_reach: float | None
    ltv_frequency: float | None
    first_seen_date: date | None
    #: 'CBO' | 'ABO' | 'NONE' -- which level holds this ad's budget.
    #: Ads never hold one themselves, so this is the ad set's answer.
    budget_type: str | None = None

    # ── de-duplicated reach (public.ad_reach_cumulative) ─────────────
    # These five are the only reach numbers on this row Meta itself
    # de-duplicated. `reach` above is still a sum of daily rows and so
    # overstates -- see _REACH_ANCHOR_SQL for the measurement.
    #
    # All four snapshot columns are NULL, not 0, when no snapshot covers
    # the window. Zero would read as "this ad reached nobody", which is
    # a claim the absence of a snapshot cannot support.
    #: Cumulative unique reach at the day BEFORE the window opened.
    previous_reach: float | None = None
    #: Cumulative unique reach at the window's last day.
    latest_reach: float | None = None
    #: MAX(0, latest - previous): people reached during the window who
    #: had never been reached since the epoch. Not the same as "unique
    #: reach within the window", which would re-count earlier viewers.
    incremental_reach: float | None = None
    #: Windowed spend per 1,000 genuinely new people. NULL when
    #: incremental reach is 0 -- the cost of reaching nobody new is not
    #: infinity, it is undefined.
    cost_per_1000_incremental_reach: float | None = None
    #: This ad's share of the reach of every ad under the same filters,
    #: as a percentage. Numerator and denominator share a basis, so the
    #: share is meaningful even though the underlying reach is a sum.
    reach_weight_pct: float | None = None
    #: The snapshot dates the two anchors actually came from. They differ
    #: from the requested window when the backfill is sparse, and the UI
    #: surfaces them rather than implying an exact hit.
    reach_prev_as_of: date | None = None
    reach_latest_as_of: date | None = None

    # ── Historical tagging (public.ad_history_milestones) ────────────
    #: What this ad's category WAS on the 14th day of its life, scored
    #: on metrics cumulative over creation_day..creation_day+13. The
    #: `category` column above is a LIVE verdict re-evaluated against
    #: today's lifetime metrics, so an ad that won its first fortnight
    #: and has since decayed reads "Discarded" there and "Winner" here.
    #: That difference is the point of the column.
    #:
    #: NULL when the first fortnight cannot be reconstructed -- read
    #: history_status to find out why rather than treating NULL as
    #: "no result".
    category_at_day_14: str | None
    #: 'ok' | 'not_yet_14_days' | 'partial_history' | 'no_history'.
    #: Meta insights in bronze begin 2026-01-01, so ~9,800 of ~14,900
    #: ads were created before any daily data exists for them.
    history_status: str | None
    #: Cumulative impressions over the first fortnight -- the number
    #: behind category_at_day_14's F1 test, shown so the verdict is
    #: auditable rather than asserted.
    impressions_at_day_14: float | None

    # Lifetime timeline from the authoritative per-ad mirror. These
    # remain lifetime values even when delivery metrics use a date window.
    #: First day cumulative impressions reached 50,000; NULL if unknown/unreached.
    impressions_50k_date: date | None
    #: Days from first delivery to crossing 50k, clamped at zero by the source.
    days_to_50k: int | None
    #: Crossing date, otherwise first delivery +14 days, otherwise creation +14 days.
    date_of_result: date | None = None
    #: Days from first delivery to result; NULL without a known first delivery.
    days_to_result: int | None = None

    # Asset resolution from the three CTD content tables. Match source is
    # one of: 'direct' (workflow ad_id link), 'ctd_matched' (CTD's fuzzy
    # substring matcher), 'name_parsed' (regex-extracted from ad_name and
    # verified against a register table), 'name_synthetic' (regex parse
    # only, code not yet in a register table -- still surfaced so a
    # merchant can trace which brief the ad_name references).
    asset_id: str | None
    asset_media: str | None
    asset_match_source: str | None
    # True when the ad name resolves to more than one registered asset.
    asset_name_conflict: bool | None = None
    # Per-ad media flatten (from ad_media silver -- built by
    # scripts/refresh_ad_media.py from raw_dump_meta). Coverage ~19% of
    # ads today (only those whose creative has an asset_feed_spec in
    # bronze). All null for ads without a resolvable creative fetch.
    thumbnail_url: str | None
    video_url: str | None
    video_id: str | None
    landing_page_url: str | None
    link_display_url: str | None
    is_video: bool | None
    # <page_id>_<post_id> for FB post iframe embed (78% coverage)
    effective_object_story_id: str | None
    # IG permalink from ad_thumbnails mirror (89% coverage). Feeds the
    # https://www.instagram.com/{p|reel}/{shortcode}/embed/captioned/
    # iframe which works for dark-post ads. Higher-fidelity than the FB
    # plugin path -- prefer this in the ThumbnailCell modal.
    instagram_permalink: str | None
    # Signed video source URL from ad_thumbnails mirror (~9 rows today).
    video_source_url: str | None


class AdsAnalyseTotals(BaseModel):
    """Aggregate KPI totals for the summary strip -- computed over the
    SAME filter set as `rows` (including category + date filters), so
    the tiles reflect exactly what the table below shows. Mirrors
    kwikengage's Marketing Insights KPI row.

    In every mode but 'delivery' the ROAS/CTR figures are simple
    averages across ads -- weighting by spend gets a more honest number
    but changes the semantics from "average ad" to "one ad's worth of
    the aggregate", which is harder to explain in a tile. Kwikengage
    uses simple averages too.

    'delivery' is the exception and uses blended ratios (sum / sum),
    because there the strip and the table are both re-summed over the
    picked window and a mean of per-ad ratios would not divide out to
    the spend and revenue tiles printed beside it.

    The two Shopify tiles are None when the picked window predates the
    daily Shopify series -- unknown, not zero."""
    ad_count: int
    spend: float
    impressions: float
    reach: float
    purchases: float
    conv_value: float
    shopify_orders: float | None
    shopify_revenue: float | None
    ncp_count: float
    ftewv_count: float
    avg_meta_roas: float | None
    avg_shopify_roas: float | None
    avg_ctr_pct: float | None
    # 2026-09-14: added for CTD-parity Overview-Performance block on the
    # Creative Testing tab. All sums off ad_lifecycle (al). Rates
    # (hook / thruplay / hold / engagement / CT ROAS / outbound CTR) are
    # computed client-side from these + spend/impressions, so each tile
    # divides the numerator and denominator over the same filter set
    # the table shows. Windowed-delivery totals do not populate these
    # -- there is no daily source for them yet.
    thruplays: float
    three_sec_video_plays: float
    outbound_clicks: float
    post_engagements: float


class AdsAnalyseResponse(BaseModel):
    rows: list[AdsAnalyseRow]
    total: int
    customer_mix_unavailable: bool = False
    #: Per-category ad counts under the SAME filters as `rows` (except
    #: `category` itself is dropped, so the client can render the
    #: category tiles alongside a category-filtered table without those
    #: tiles collapsing to just the one selected category). Matches
    #: CTD's KPI-card behaviour on the Creative Testing view.
    category_counts: dict[str, int]
    #: Aggregate totals for the KPI strip above the category tiles.
    #: Reflects the current filter set (including date_field/date-range
    #: filters). Kwikengage-style: ad_count, spend, impressions, reach,
    #: purchases, conv_value, ncp, ROAS averages, CTR average.
    totals: AdsAnalyseTotals


async def warm_ads_analyse_cache() -> None:
    """Fill the caches of the views people open first.

    Uses the same parameters and response caches as browser requests.
    Concurrent visitors share these fills instead of repeating the SQL.
    Each fill is on its own so one failure does not stop the rest.
    """
    from datetime import timedelta as _timedelta
    from zoneinfo import ZoneInfo

    from app.database.session import session_scope

    import logging
    log = logging.getLogger(__name__)
    # The browser's "today": readers are in India, the server runs in UTC.
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    month_ago = today - _timedelta(days=29)
    meta_through = today
    try:
        async with session_scope() as session:
            freshness = await get_cpis_utm_data_freshness(session)
            meta_through = freshness.max_meta_day or today
            # Match AdsAnalyse's Lifetime preset (DateRangePicker.DATA_FLOOR),
            # delivery mode and first-page size. Warming an unbounded request
            # misses the browser's cache key and repeats all of its SQL.
            # The decorator resolves Query defaults exactly as FastAPI does.
            await get_ads_analyse(
                session=session, limit=100, from_date=date(2026, 1, 1),
                to_date=meta_through, date_field="delivery",
            )
    except Exception:
        log.exception("ads_analyse_warmer_failed")
    # The Ad Sets and Campaigns views: the two slowest reads on the site.
    for level in ("adset", "campaign"):
        try:
            async with session_scope() as session:
                await get_ads_analyse_rollup(
                    session=session, level=level, sort="spend", limit=500,
                    from_date=date(2026, 1, 1), to_date=meta_through,
                )
        except Exception:
            log.exception("ads_analyse_rollup_warmer_failed")
    for days in (30, 7):
        try:
            async with session_scope() as session:
                await get_creative_testing(
                    session=session, from_date=today - _timedelta(days=days - 1), to_date=today,
                )
        except Exception:
            log.exception("creative_testing_warmer_failed")

    try:
        async with session_scope() as session:
            # CPIS opens its published 30-day window and paginates the loaded
            # SKU catalogue locally. Match the browser's response-cache key.
            await get_cpis_utm(session=session, window="30d", limit=250)
    except Exception:
        log.exception("cpis_warmer_failed")

    # Last Click UTM as LastClickUtm.tsx opens it: the last 30 days,
    # newest first, BATCH_SIZE rows, and the name-miss panel beside it.
    try:
        async with session_scope() as session:
            await get_last_click_utm(
                session=session, from_date=month_ago, to_date=today,
                sort="created_at", limit=500,
            )
        async with session_scope() as session:
            await get_name_misses(
                session=session, from_date=month_ago, to_date=today, limit=200)
    except Exception:
        log.exception("last_click_utm_warmer_failed")

    # First Click, all three grains over the page's opening window. The
    # rows are kept unsorted, so every sort and row limit reuses them.
    for grain in _FIRST_CLICK_GRAINS:
        try:
            async with session_scope() as session:
                await _first_click_rows(session, grain, "order", month_ago, today)
                await _first_click_head(session, grain, month_ago, today)
        except Exception:
            log.exception("first_click_warmer_failed")


#: When the newest refresh run ended. A run killed at the workflow's
#: 330-minute limit may not record its end, so one with no end counts as
#: over 340 minutes after it started -- otherwise the caches would hold
#: the previous day's answers until the following run.
_REFRESH_MARKER_SQL = """
SELECT max(coalesce(run_finished,
                    CASE WHEN run_started < now() - interval '340 minutes'
                         THEN run_started END))
  FROM public.cron_run_log
"""


async def watch_refresh_runs(poll_seconds: float = 60.0) -> None:
    """Warm at startup; then drop the until_nightly answers and warm again
    whenever a refresh run ends.

    Also warms when the IST day changes: views that default to "the last
    30 days ending today" ask a new question at midnight, which the
    previous day's cached answer does not match.
    """
    import asyncio
    import logging
    from zoneinfo import ZoneInfo

    from app.database.session import session_scope

    ist = ZoneInfo("Asia/Kolkata")
    await warm_ads_analyse_cache()
    seen = None
    day = datetime.now(ist).date()
    while True:
        await asyncio.sleep(poll_seconds)
        try:
            async with session_scope() as session:
                marker = (await session.execute(text(_REFRESH_MARKER_SQL))).scalar()
        except Exception:
            logging.getLogger(__name__).exception("refresh_watch_failed")
            continue
        today = datetime.now(ist).date()
        # `seen is None` is the first poll: nothing to compare against yet,
        # and the startup fill above is already current.
        if seen is not None and marker != seen:
            invalidate_nightly()
            await warm_ads_analyse_cache()
        elif today != day:
            await warm_ads_analyse_cache()
        seen, day = marker, today


@router.get("/ads-analyse", response_model=AdsAnalyseResponse)
@cached_analytics(until_nightly=True)
async def get_ads_analyse(
    session: SessionDep,
    account_name: str | None = Query(default=None),
    campaign_name: str | None = Query(default=None),
    ad_effective_status: str | None = Query(default=None),
    category: str | None = Query(
        default=None,
        description="Filter to one category (P0/P1/P2/Winner/Discarded/etc.). "
        "Does not affect `category_counts` -- those always reflect all categories "
        "under the OTHER filters, so a UI can render category tiles + a filtered table.",
    ),
    f1_pass: bool | None = Query(default=None),
    f2_pass: bool | None = Query(default=None),
    f3_pass: bool | None = Query(default=None),
    f4_pass: bool | None = Query(default=None),
    search: str | None = Query(default=None, description="Matches ad_name, case-insensitive substring."),
    budget_type: str | None = Query(
        default=None,
        description="CBO (budget on the campaign, Meta reallocates between "
                    "ad sets) or ABO (budget on each ad set). NONE for the "
                    "handful with neither. Comma-separated to pass several.",
    ),
    only_with_shopify_orders: bool = Query(default=False),
    content_type: str | None = Query(
        default=None,
        description=(
            "Filter ads by naming-convention token in ad_name (case-insensitive). "
            "Matches CTD Creative Testing's Content type dropdown: IFAD, GAD "
            "(Graphic AD), VID (Video), STATIC. Applied as ILIKE '%<token>%' so "
            "'GAD' matches 'GAD01', 'GAD-Sep' etc. Runs against base_where so "
            "KPI tiles + totals reflect the filter."
        ),
    ),
    multi_filter: str | None = Query(
        default=None,
        description='JSON rule list for the Multi-Filter builder, e.g. '
                    '{"join":"and","rules":[{"field":"ad_name",'
                    '"op":"contains_all","value":"BST IFAD"}]}. '
                    'join is and | or | nand. Fields and operators are '
                    'whitelisted server-side; values are always bound.',
    ),
    numeric_filter: str | None = Query(
        default=None,
        description='JSON list of the Inspector\'s numeric rules, e.g. '
                    '[{"field":"ctr_pct","op":"gt","value":1.5}]. Every rule must '
                    'hold (AND). Applied only to a delivery date window, over '
                    'that window\'s figures -- see _NF_FIELDS; a field not '
                    'listed there is skipped and left to the client.',
    ),
    has_asset_id: bool | None = Query(
        default=None,
        description=(
            "Filter on whether the ad resolves to a creative asset. "
            "true = only ads whose Asset ID column is populated (any value, by "
            "any match source -- direct / ctd_matched / name_parsed / "
            "name_synthetic); false = only ads with an EMPTY Asset ID, i.e. no "
            "asset code in the ad name and no register row pointing at it; "
            "omit for all ads. Applied to base_where, so the row count, the "
            "category tiles and the KPI strip all describe the same filtered "
            "population as the table."
        ),
    ),
    excl_copy: bool = Query(
        default=False,
        description=(
            "Hide ads whose ad_name contains the word 'copy' (case-insensitive). "
            "Matches CTD's Creative Testing 'Excl. copy' toggle -- Meta duplicates "
            "add ' - Copy N' to the ad name, so hiding them isolates the original "
            "creative under evaluation. Applied to both the row query AND "
            "category_counts/totals so KPI tiles stay honest under the toggle."
        ),
    ),
    from_date: date | None = Query(
        default=None,
        description=(
            "Together with to_date + date_field, filters the ads list. "
            "See date_field for how the window is applied. Both are required."
        ),
    ),
    to_date: date | None = Query(default=None),
    date_field: Literal["created", "first_seen", "delivery"] = Query(
        default="created",
        description=(
            "How to apply [from_date, to_date]: "
            "'created' filters ads whose ad_created_date falls inside the window (default, "
            "matches CTD's Creative Testing behaviour where you're evaluating recently-launched creatives); "
            "'first_seen' filters ads whose first delivery date falls in the window "
            "(the local reporting minimum is used only for ads absent from the source mirror); "
            "'delivery' asks what the ads DID during the window: it keeps only ads that "
            "delivered impressions in it, and every metric on the row -- spend, impressions, "
            "reach, conversion value, purchases, NCP, FTEWV and every ratio built on them -- is "
            "re-summed at daily grain over the window, as are the category tiles and the KPI "
            "strip. Columns with no daily source (add-to-cart, checkout-initiate, engagement and "
            "the funnel percentages) come back NULL rather than as a lifetime figure sitting "
            "beside windowed spend. Lifetime timeline dates and elapsed days stay unchanged."
        ),
    ),
    sort: Literal[
        "spend", "meta_roas", "shopify_roas", "shopify_revenue", "impressions",
        "cost_per_ncp", "cost_per_ftewv", "contrib_margin_pct", "roas",
    ] = Query(default="spend"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> AdsAnalyseResponse:
    sort_column = _ADS_ANALYSE_SORT_COLUMNS[sort]

    # Base predicates apply to BOTH the row query and the category_counts
    # query -- everything except `category` itself, because
    # category_counts should show the distribution across categories
    # under the current filters (the whole point of a KPI-tile is to
    # show what user's filters leave behind per category).
    base_where: list[str] = []
    params: dict[str, object] = {}
    if account_name:
        base_where.append("aps.account_name = :account_name")
        params["account_name"] = account_name
    if campaign_name:
        base_where.append("aps.campaign_name = :campaign_name")
        params["campaign_name"] = campaign_name
    if ad_effective_status:
        base_where.append("aps.ad_effective_status = :ad_effective_status")
        params["ad_effective_status"] = ad_effective_status
    if search:
        base_where.append("aps.ad_name ILIKE :search")
        params["search"] = f"%{search}%"
    if budget_type:
        # base_where, not row_where: this has to reach the count and the
        # category tiles as well as the table.
        wanted = [v.strip().upper() for v in budget_type.split(",") if v.strip()]
        if wanted:
            base_where.append(f"{_BUDGET_TYPE_PRED} = ANY(:budget_type)")
            params["budget_type"] = wanted
    if only_with_shopify_orders:
        base_where.append("aps.shopify_orders > 0")
    if excl_copy:
        # Meta's ad-duplication flow appends "- Copy" (variants: "- copy 2",
        # "COPY_", etc.) to the child ad's name. A single ILIKE '%copy%'
        # catches all variants because we're on Postgres, not the case-
        # sensitive Meta SQL some analysts are used to.
        base_where.append("aps.ad_name NOT ILIKE '%copy%'")
    if content_type:
        # Canned ILIKE against the naming token. Bound as a param so an
        # analyst who pokes a value like '%; DROP TABLE' can't sneak it in.
        base_where.append("aps.ad_name ILIKE :content_type")
        params["content_type"] = f"%{content_type}%"
    if multi_filter:
        try:
            parsed = _json.loads(multi_filter)
            clause = _multi_filter_sql(
                parsed.get("rules") or [], str(parsed.get("join", "and")), params
            )
        except (ValueError, TypeError, AttributeError):
            # Malformed JSON is the client's bug, not a reason to serve a
            # silently unfiltered table that looks correct.
            raise HTTPException(status_code=400, detail="multi_filter is not valid JSON")
        if clause:
            base_where.append(clause)

    if has_asset_id is not None:
        # _HAS_ASSET_ID is self-contained over aps, so it drops into
        # base_where and reaches all four queries -- see its definition
        # for why it does not reference the resolver's output column.
        base_where.append(_HAS_ASSET_ID if has_asset_id else f"NOT {_HAS_ASSET_ID}")
    for flag_name, flag_val in (
        ("f1_pass", f1_pass), ("f2_pass", f2_pass), ("f3_pass", f3_pass), ("f4_pass", f4_pass),
    ):
        if flag_val is not None:
            base_where.append(f"aps.{flag_name} = :{flag_name}")
            params[flag_name] = flag_val
    # ── date_field filter ──────────────────────────────────────────
    # 'created' and 'first_seen' HIDE ads outside the picked window
    # (the CTD Creative Testing default -- you're evaluating recent
    # creative launches). 'delivery' KEEPS every ad but overlays the
    # windowed metrics below in the overlay block.
    if from_date and to_date and date_field == "created":
        base_where.append("al.ad_created_time::date BETWEEN :from_date AND :to_date")
        params["from_date"] = from_date
        params["to_date"] = to_date
    elif from_date and to_date and date_field == "first_seen":
        base_where.append("fs.first_seen_date BETWEEN :from_date AND :to_date")
        params["from_date"] = from_date
        params["to_date"] = to_date

    # 'delivery' needs the mirror's availability BEFORE the WHERE is
    # built, because in that mode the window is a predicate on the ad
    # set and not merely an overlay on the rows that came back.
    # Resolving it here is what keeps the table, the category tiles and
    # the KPI strip describing one population: they all inherit
    # base_where.
    windowed_delivery = False
    mirror_max: date | None = None
    if from_date and to_date and date_field == "delivery":
        # The boundary between the external mirror and this project's own
        # daily table. Every windowed query below spans both -- see
        # _DAILY_WINDOW_SOURCE -- so it has to be bound wherever one of
        # them runs: here for the delivery predicate (which base_where
        # carries into the rows, the tiles and the KPI strip) and again
        # on the per-ad overlay further down.
        mirror_max = await _daily_mirror_bound(session)
        windowed_delivery = mirror_max is not None
        if windowed_delivery:
            base_where.append(_DELIVERED_IN_WINDOW)
            params["from_date"] = from_date
            params["to_date"] = to_date
            params["mirror_max"] = mirror_max

    if numeric_filter and windowed_delivery:
        try:
            clause = _numeric_filter_sql(_json.loads(numeric_filter), params)
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(status_code=400, detail="numeric_filter is not valid JSON")
        if clause:
            # In base_where, so the rows, the count, the KPI strip and the
            # category tiles are all narrowed by the same rules.
            base_where.append(clause)

    row_where = list(base_where)
    if category:
        row_where.append("aps.category = :category")
        params["category"] = category
    row_where_sql = f"WHERE {' AND '.join(row_where)}" if row_where else ""
    base_where_sql = f"WHERE {' AND '.join(base_where)}" if base_where else ""

    rows_result = await session.execute(
        text(_ads_analyse_rows_sql(row_where_sql, sort_column)),
        {**params, "limit": limit, "offset": offset},
    )
    rows = [AdsAnalyseRow(**dict(r._mapping)) for r in rows_result]

    # New vs repeat customers, for EVERY date_field -- not only
    # 'delivery'. The windowed overlay below rewrites the Meta metrics
    # for delivery mode alone, but these four come from our own order
    # attribution and are just as meaningful beside a lifetime row. Left
    # out of that branch they would read NULL on two of the three modes,
    # which looks like missing data rather than a different question.
    #
    # Bounded by the picked dates when there are any, lifetime otherwise
    # -- the same rule the row's other Shopify columns follow.
    mix_map = await read_ad_customer_mix(
        session, [r.ad_id for r in rows], from_date, to_date,
    )
    for _r in rows:
        # Unavailable is not zero sales. Keep the main page usable without
        # inventing customer figures when the optional breakdown times out.
        _nc, _rc, _ns, _rs = (
            mix_map.get(_r.ad_id, (0, 0, 0.0, 0.0))
            if mix_map is not None else (None, None, None, None)
        )
        _r.new_customers = _nc
        _r.repeat_customers = _rc
        _r.new_customer_sales = _ns
        _r.repeat_customer_sales = _rs

    # The Shopify pair comes from OUR attribution on every date_field,
    # not just 'delivery'.
    #
    # It used to be overridden only in the delivery branch below, so on
    # 'created' and 'first_seen' these two columns kept the mirror's
    # figures while the four customer-mix columns above always came from
    # our own attribution. A row could then show a new-customer total
    # LARGER than the Shopify sales it is a subset of: ad
    # 120254015637550422 over 30 days read 8,067 of Shopify sales (9
    # orders, the mirror) beside 15,524 of new-customer sales (15
    # orders, ours). Both were right about their own source; neither was
    # comparable with the other.
    #
    # Our attribution is the one to keep -- the same evidence the
    # delivery branch already records: the daily mirror carries 29% of
    # Meta-sourced orders against our 95%. This simply stops that
    # judgement from depending on which date mode is selected.
    #
    # Skipped for delivery, which re-sums every metric from daily grain
    # a few lines down and would overwrite this anyway.
    if rows and from_date and to_date and not windowed_delivery:
        _attr = {
            aid: (int(n or 0), float(rev or 0))
            for aid, n, rev in (await session.execute(text(_ATTRIBUTION_DAILY), {
                "ad_ids": [r.ad_id for r in rows],
                "from_str": from_date,
                "to_str": to_date,
            })).all()
        }
        for _r in rows:
            _n, _rev = _attr.get(_r.ad_id, (0, 0.0))
            _r.shopify_orders = float(_n)
            _r.shopify_revenue = _rev
            # Rebuilt from the replaced pair. Leaving these as the SQL
            # computed them would leave ROAS and the Meta-vs-Shopify gap
            # describing the mirror's revenue beside ours.
            _r.shopify_aov = (_rev / _n) if _n else None
            _r.shopify_roas = (_rev / _r.spend) if _r.spend else None
            _r.cost_per_shopify_order = (_r.spend / _n) if _n else None
            _r.meta_shop_diff_pct = (
                (_rev - _r.conv_value) * 100.0 / _r.conv_value
                if _r.conv_value else None
            )

    # The legacy table keeps efficiency scores on lifetime inputs even
    # when delivery metrics are overlaid. Calculate before that overlay,
    # using one cached full-population aggregate, never the current page.
    if rows:
        anchors = await get_efficiency_anchors(session)
        for row in rows:
            for key, score in calculate_efficiency_scores(row.model_dump(), anchors).items():
                setattr(row, key, score)

    # ── delivery-window overlay ──────────────────────────────────
    # Only for date_field='delivery'. 'created' / 'first_seen' already
    # filtered the ad set by the window, so their lifetime metrics are
    # what the user asked for ("everything this ad ever did, and it
    # launched inside the window"). 'delivery' instead asks what the ads
    # did DURING the window, so every metric is re-summed at daily
    # grain.
    if rows and windowed_delivery:
        # The ad set was already narrowed to ads that delivered in the
        # window (see _DELIVERED_IN_WINDOW). What remains is to replace
        # every lifetime metric on those rows with the window's sums, so
        # a row describes the period the user picked and nothing else.
        ad_ids = [r.ad_id for r in rows]
        windowed_map: dict[str, dict[str, float | None]] = {}
        daily_rows = (await session.execute(text(_EXTERNAL_DAILY), {
            "ad_ids": ad_ids,
            "from_str": from_date,
            "to_str": to_date,
            "mirror_max": mirror_max,
        })).all()
        # Second opinion on the Shopify pair, from our own attribution.
        # See _ATTRIBUTION_DAILY: the mirror's Shopify columns can be
        # uniformly zero on an install whose sync never ran, and a zero
        # there is indistinguishable from "sold nothing" once it lands
        # on the row.
        attr_rows = (await session.execute(text(_ATTRIBUTION_DAILY), {
            "ad_ids": ad_ids,
            "from_str": from_date,
            "to_str": to_date,
        })).all()
        attr_map = {aid: (int(n or 0), float(rev or 0)) for aid, n, rev in attr_rows}

        for (aid, spend, impr, reach, conv, purch, clicks,
             ncp, ftewv, s_orders, s_sales) in daily_rows:
            windowed_map[aid] = {
                "spend": float(spend or 0),
                "impressions": float(impr or 0),
                "reach": float(reach or 0),
                "conv_value": float(conv or 0),
                "purchases": float(purch or 0),
                "link_clicks": float(clicks or 0),
                "ncp_count": float(ncp or 0),
                "ftewv_count": float(ftewv or 0),
                # NULL, not 0: the daily Shopify pair only
                # exists inside the rolling 90-day series. A
                # zero for an older window would read as "this
                # ad sold nothing", which is a claim the data
                # cannot support.
                "shopify_orders": None if s_orders is None else float(s_orders),
                "shopify_revenue": None if s_sales is None else float(s_sales),
            }

        # Our attribution wins outright for the Shopify pair.
        #
        # An earlier version of this only filled NULLs and zeros, on the
        # reasoning that a populated mirror had better coverage. That is
        # true of the LIFETIME mirror (ad_metrics_external) and false of
        # this DAILY one. Measured over 2026-01-01..09-22:
        #
        #   ad_daily_external      56,550 orders   6.17 Cr   1,142 ads
        #   this project           183,150 orders  22.39 Cr
        #   all Meta-sourced       193,345 orders  23.61 Cr
        #
        # The daily mirror carries 29% of Meta-sourced orders against
        # our 95%, so preferring it understated Shopify revenue by ~9x
        # on affected ads -- ad 120215866514990422 read 425 orders and
        # "-92% Meta vs Shop" against a true 3,834, which looks like an
        # ad that cannot convert rather than a column reading the wrong
        # table.
        #
        # Our figure is also the only one that survives the obvious
        # sanity check: Meta over-reports, so Shopify orders must come in
        # BELOW Meta's purchase count. Ours does (3,834 < 4,817). The
        # lifetime mirror does not (8,494 > 4,817), on 274 ads.
        for aid, (n_orders, revenue) in attr_map.items():
            w = windowed_map.setdefault(aid, {})
            w["shopify_orders"] = float(n_orders)
            w["shopify_revenue"] = revenue

        for r in rows:
            w = windowed_map.get(r.ad_id) or {}
            r.spend = w.get("spend", 0.0)
            r.impressions = w.get("impressions", 0.0)
            r.reach = w.get("reach", 0.0)
            r.conv_value = w.get("conv_value", 0.0)
            r.meta_conv_value = r.conv_value
            r.purchases = w.get("purchases", 0.0)
            r.link_clicks_raw = w.get("link_clicks", 0.0)
            r.ncp_count = w.get("ncp_count", 0.0)
            r.ftewv_count = w.get("ftewv_count", 0.0)
            r.shopify_orders = w.get("shopify_orders")
            r.shopify_revenue = w.get("shopify_revenue")

            # Every ratio built on a windowed input has to be rebuilt
            # from the windowed values. A stored lifetime ratio sitting
            # beside a windowed numerator is how a row ends up
            # describing two different periods at once.
            r.frequency = (r.impressions / r.reach) if r.reach else None
            r.cost_per_1000 = (r.spend * 1000.0 / r.impressions) if r.impressions else None
            r.cpr_1000 = r.cost_per_1000
            r.ctr_pct = (r.link_clicks_raw * 100.0 / r.impressions) if r.impressions else None
            r.cpc_link = (r.spend / r.link_clicks_raw) if r.link_clicks_raw else None
            r.roas = (r.conv_value / r.spend) if r.spend else None
            r.meta_roas = r.roas
            r.cost_per_purchase = (r.spend / r.purchases) if r.purchases else None
            r.cost_per_ncp = (r.spend / r.ncp_count) if r.ncp_count else None
            r.cost_per_ftewv = (r.spend / r.ftewv_count) if r.ftewv_count else None
            r.profit_efficiency = r.conv_value - r.spend
            r.contrib_margin_pct = (
                (1 - r.spend / r.conv_value) * 100.0
                if r.spend and r.conv_value else -100.0
            )
            if r.shopify_revenue is None:
                r.shopify_aov = None
                r.shopify_roas = None
                r.cost_per_shopify_order = None
                r.meta_shop_diff_pct = None
            else:
                r.shopify_aov = (r.shopify_revenue / r.shopify_orders) if r.shopify_orders else None
                r.shopify_roas = (r.shopify_revenue / r.spend) if r.spend else None
                r.cost_per_shopify_order = (
                    (r.spend / r.shopify_orders) if r.shopify_orders else None
                )
                r.meta_shop_diff_pct = (
                    (r.shopify_revenue - r.conv_value) * 100.0 / r.conv_value
                    if r.conv_value else None
                )
            # No daily source for these, so a windowed view cannot show
            # them honestly. NULL renders as an em dash; a lifetime
            # figure beside windowed spend would read as if it belonged
            # to the window.
            r.atc_count = None
            r.ci_count = None
            r.engagement_count = None
            r.checkout_compl_pct = None
            r.cr_lc_pct = None
            r.atc_lc_pct = None
            r.ci_atc_pct = None
            r.pct_reach_ftewv = None

    elif rows and from_date and to_date and date_field == "delivery":
        # No source configured. Fall back to this project's own bronze
        # insights, which carry spend / impressions / reach at daily
        # grain and nothing else -- so only those three are windowed and
        # the ad set is not narrowed. Deliberately the pre-existing
        # query, double-count and all: this path exists so an install
        # without a source still gets a working delivery filter, and
        # changing its arithmetic here would make the two paths disagree
        # in a second way on top of the coverage difference they already
        # have.
        ad_ids = [r.ad_id for r in rows]
        local_map: dict[str, dict[str, float]] = {}
        daily_rows = (await session.execute(text(_LOCAL_DAILY), {
            "ad_ids": ad_ids,
            "from_str": from_date.isoformat(),
            "to_str": to_date.isoformat(),
        })).all()
        for aid, spend, impr, reach in daily_rows:
            local_map[aid] = {
                "spend": float(spend or 0),
                "impressions": float(impr or 0),
                "reach": float(reach or 0),
            }
        for r in rows:
            w = local_map.get(r.ad_id)
            if w is None:
                # No coverage in window -> the ad did not run in it.
                r.spend = r.impressions = r.reach = 0.0
            else:
                r.spend, r.impressions, r.reach = w["spend"], w["impressions"], w["reach"]
            r.cost_per_1000 = (r.spend * 1000.0 / r.impressions) if r.impressions else None

    # ── de-duplicated reach overlay ──────────────────────────────────
    # Two snapshots answer all four columns: cumulative unique reach at
    # the window's end, and at the day before it opened. Their
    # difference is the only figure here that means "new people", and it
    # is a subtraction rather than an API call because the fetcher
    # stores a growing window.
    #
    # Runs without a window too. "Lifetime" sends no dates at all, and it
    # is this endpoint's DEFAULT preset, so gating the whole block on
    # `from_date and to_date` left every one of these columns empty on
    # arrival. Unbounded therefore falls back to CTD's original reading
    # of these columns (`ae_reach_recent`): each ad's two most recent
    # snapshots, answering "what did this ad add most recently" -- a
    # question that needs no date filter. A window, when picked,
    # overrides it with the stricter from/to anchors.
    if rows and await _reach_snapshots_ready(session):
        ad_ids = [r.ad_id for r in rows]
        # Unbounded anchors on the last COMPLETED day, not today. Meta's
        # figures for the current day are still accruing and the daily
        # spend mirror has no row for it at all, so anchoring on today
        # compared a finished day against a few partial hours: 6,305 of
        # 6,806 ads showed an incremental reach of exactly 0 and Cost /
        # 1k had no spend to divide. A window the user picked is honoured
        # as given -- they asked for that end date.
        anchor = to_date or (date.today() - timedelta(days=1))
        # ... and a window the user picked is honoured only as far as the
        # spend table reaches. Past that the row would pair a reach span
        # that includes a day with a spend span that cannot.
        spend_bound = await _reach_spend_bound(session, "insights_daily_by_ad")
        if spend_bound is not None and anchor > spend_bound:
            anchor = spend_bound
        # Read before the lookups, not after: it now scopes them. Both
        # queries must be pinned to the epoch or an exact-window row
        # answers in place of a cumulative snapshot.
        epoch = await _reach_epoch(session)
        # `from_date > epoch` and not merely `from_date`. A window that
        # opens AT the epoch has nothing before it by construction: the
        # previous anchor is the day before the epoch, no snapshot can
        # exist there, and Prev Reach comes back empty -- which makes
        # Incr. Reach equal Latest Reach on every row, i.e. the column
        # stops being incremental.
        #
        # That is not a corner case, it is the DEFAULT. "Lifetime" is
        # this page's default preset and the client sends it as an
        # explicit from_date of 2026-01-01, which is exactly the epoch,
        # so the strict branch was taken every time and the unbounded
        # reading below was unreachable from the UI. Measured 2026-09-30
        # on the Lifetime preset: 300 of 300 ads had a blank Prev Reach
        # and an Incr. Reach identical to Latest Reach.
        if from_date and epoch and from_date > epoch:
            prev_day = from_date - timedelta(days=1)
            latest_map = await _reach_anchor(
                session, level="ad", entity_ids=ad_ids, anchor=anchor,
                epoch=epoch)
            prev_map = await _reach_anchor(
                session, level="ad", entity_ids=ad_ids,
                anchor=prev_day, epoch=epoch)
            # The nearest-snapshot pair above is the FLOOR, not the
            # answer. Only the ~8 preset as-of dates are stored, so a
            # CUSTOM range silently resolves to whatever snapshot came
            # before it: a 1 Oct..10 Oct range landed on the 30 Sep
            # snapshot at both ends and read 0 new people where the true
            # figure was 158,263. window_anchors measures the two dates
            # the range actually needs, on one shared vintage, and
            # returns None when it cannot -- which leaves the floor in
            # place rather than blanking the column.
            exact = await window_anchors(
                session, level="ad", entity_ids=ad_ids,
                prev_day=prev_day, latest_day=anchor, epoch=epoch)
            for entity_id, (lo, hi) in (exact or {}).items():
                prev_map[entity_id] = (lo, prev_day)
                latest_map[entity_id] = (hi, anchor)
        else:
            latest_map, prev_map = await _reach_recent_two(
                session, level="ad", entity_ids=ad_ids, anchor=anchor,
                epoch=epoch)

        for r in rows:
            latest = latest_map.get(r.ad_id)
            if latest is None:
                continue
            prev = prev_map.get(r.ad_id)
            r.latest_reach, r.reach_latest_as_of = float(latest[0]), latest[1]
            if prev is not None:
                r.previous_reach, r.reach_prev_as_of = float(prev[0]), prev[1]
            # No earlier snapshot means the ad had not been reached
            # before this point as far as the stored history goes, so
            # every person in `latest` is new to it -- the same reading
            # GREATEST(0, ...) gives when prev is absent.
            r.incremental_reach = max(0.0, r.latest_reach - (r.previous_reach or 0.0))

        # Cost / 1k over exactly the span the incremental reach covers,
        # rather than the row's own `spend`. Outside 'delivery' mode
        # that spend is the ad's LIFETIME total, and dividing it by an
        # incremental reach measured over days or weeks is the
        # numerator/denominator basis mismatch that has produced a wrong
        # headline number in this file twice. Ads are grouped by their
        # (prev, latest) snapshot pair -- with shared anchor dates that
        # is normally one or two groups, so one or two extra queries.
        spans: dict[tuple[date, date], list[str]] = defaultdict(list)
        for r in rows:
            if r.incremental_reach and r.reach_latest_as_of:
                # Without a previous snapshot the span opens at the
                # epoch, since that is where the cumulative count
                # starts. `after` is exclusive, hence the day before.
                start = r.reach_prev_as_of or (
                    epoch - timedelta(days=1) if epoch else None)
                if start is None:
                    continue
                spans[(start, r.reach_latest_as_of)].append(r.ad_id)
        spend_by_ad: dict[str, float] = {}
        for (after, until), ids in spans.items():
            spend_by_ad.update(await _reach_interval_spend(
                session, ad_ids=ids, after=after, until=until))
        for r in rows:
            spend = spend_by_ad.get(r.ad_id)
            if spend and r.incremental_reach:
                r.cost_per_1000_incremental_reach = spend * 1000.0 / r.incremental_reach

    # Aggregate totals for the KPI strip -- kwikengage's Marketing
    # Insights row. Same filter set as `rows` (row_where_sql includes
    # category + F1..F4 flags + date_field filter).
    #
    # In 'delivery' mode the strip is summed from the per-day mirror
    # over the same window as the table, because a lifetime total above
    # a windowed table is not a summary of it -- it is a different
    # number for a different period, sitting where users read the
    # headline. Every other mode keeps the lifetime aggregate, which is
    # correct there: those modes filter the ad set by the window and
    # then report what those ads did in total.
    summary = await _get_ads_analyse_summary(
        session, row_where_sql, base_where_sql, params, windowed_delivery,
    )
    totals_row = SimpleNamespace(**summary["totals"])
    total = int(totals_row.ad_count or 0)
    category_counts = summary["category_counts"]
    # Overview-Performance sums exist only on the non-windowed branch --
    # the windowed totals SQL sums from the per-day mirror w, which does
    # not carry thruplays/three_sec/etc. Return 0 there so the frontend
    # tiles render 0.00% instead of NaN.
    thruplays = float(getattr(totals_row, "thruplays", None) or 0)
    three_sec = float(getattr(totals_row, "three_sec_video_plays", None) or 0)
    outbound_clicks = float(getattr(totals_row, "outbound_clicks", None) or 0)
    post_engagements = float(getattr(totals_row, "post_engagements", None) or 0)
    totals = AdsAnalyseTotals(
        ad_count=int(totals_row.ad_count or 0),
        spend=float(totals_row.spend or 0),
        impressions=float(totals_row.impressions or 0),
        reach=float(totals_row.reach or 0),
        purchases=float(totals_row.purchases or 0),
        conv_value=float(totals_row.conv_value or 0),
        shopify_orders=(None if totals_row.shopify_orders is None
                        else float(totals_row.shopify_orders)),
        shopify_revenue=(None if totals_row.shopify_revenue is None
                         else float(totals_row.shopify_revenue)),
        ncp_count=float(totals_row.ncp_count or 0),
        ftewv_count=float(totals_row.ftewv_count or 0),
        avg_meta_roas=float(totals_row.avg_meta_roas) if totals_row.avg_meta_roas is not None else None,
        avg_shopify_roas=float(totals_row.avg_shopify_roas) if totals_row.avg_shopify_roas is not None else None,
        avg_ctr_pct=float(totals_row.avg_ctr_pct) if totals_row.avg_ctr_pct is not None else None,
        thruplays=thruplays,
        three_sec_video_plays=three_sec,
        outbound_clicks=outbound_clicks,
        post_engagements=post_engagements,
    )

    # Share of fleet reach. Deliberately against `totals.reach` -- the
    # aggregate over the SAME filter set the rows came from -- so the
    # column reads as "share of what is on screen" and the visible page
    # of rows does not renormalise to 100% on its own.
    if totals.reach:
        for r in rows:
            if r.reach is not None:
                r.reach_weight_pct = r.reach * 100.0 / totals.reach

    resp = AdsAnalyseResponse(
        rows=rows, total=total, category_counts=category_counts, totals=totals,
        customer_mix_unavailable=mix_map is None,
    )
    return resp


# ----------------------------------------------------------------------
# Last Click UTM -- order-level Shopify->Meta attribution, backed by
# shopify_order_attribution. Mirrors legacy's "Ad Intelligence" view:
# channel tiles (Meta/Google/Retention/Other, classified from utm_source)
# plus a filterable per-order table showing the resolved ad/campaign.
# Channel classification is real branching logic -> done in Python
# (_classify_channel), not a SQL CASE, per user preference (2026-08-27).
#
# 2026-08-28: switched from exact-set match to substring/prefix match --
# the old {"meta","facebook","instagram","ig"} whitelist misclassified
# every real-world source variant ("fb", "IG_Ads", "instagram-stories",
# "meta_ads", "Facebook_Feed", ...) as "Other". Substring match on the
# LOWER'd source catches all of them without maintaining an exhaustive
# whitelist. Also added a date window: the old tiles ran an unfiltered
# COUNT over the entire lifetime of shopify_order_attribution on every
# call, which meant tiles grew forever and were never comparable
# period-over-period.
# ----------------------------------------------------------------------

#: Substrings that identify a channel from utm_source. Order matters --
#: earlier channels win over later. Ported from CTD dashboard.js:5351-5361
#: (channel color mapping) and observed live utm_source values in
#: media_data_saadaa's shopify_order_attribution table (2026-08-28).
#:
#: Nine channels, not four:
#:   1. Meta / Google / Retention   -- paid + owned messaging (unchanged from earlier)
#:   2. Organic (IG)                -- Instagram bio_link / stories not tagged as ads
#:   3. Brand Collab                -- influencer / affiliate partnerships
#:   4. AI                          -- ChatGPT, Perplexity, and other LLM-driven traffic
#:   5. Organic (Direct)            -- untagged direct/type-in traffic
#:   6. Loyalty                     -- nector / kwikpass loyalty apps
#:   7. Other                       -- fallback bucket
#:
#: Retention wins over Meta wins over Google to keep classification
#: stable when a source happens to contain multiple keywords (rare, but
#: e.g. an email campaign whose name mentions "facebook" would otherwise
#: swing tile totals around).
#: `META_SOURCE_SQL` with its column alias-qualified, for queries that
#: name the orders table. Derived, never retyped: the session band's
#: numerator and its denominator have to be the same population, and a
#: second hand-copied edition of the rule is how they stop being that.
_META_ORDER_SQL = META_SOURCE_SQL.replace("utm_source", "o.utm_source")

_CHANNEL_SUBSTRINGS: list[tuple[str, tuple[str, ...]]] = [
    ("Retention", ("email", "sms", "whatsapp", "klaviyo", "wati", "mailmodo", "spur", "robylon", "kwikengage", "kwikchat")),
    ("Meta", ("meta", "facebook", "instagram", "ig_", "igshop", "igstor", "fb_", "fbads")),
    ("Google", ("google", "adwords", "gads", "youtube")),
    ("Organic (IG)", ("mkr.bio", "linktr.ee", "linkin.bio")),
    ("Brand Collab", ("wishlink", "affiliate", "influencer", "brandcollab", "collab")),
    ("AI", ("chatgpt", "perplexity", "claude.ai", "gemini")),
    ("Loyalty", ("nector", "kwikpass", "fealtyx", "sagepilot")),
]

#: Whole-token matches for short-and-ambiguous channel identifiers. Set
#: membership over the tokenized source, not substring, because these
#: two-letter tokens ("fb", "ig", "wa") would otherwise match anywhere
#: they appear as a substring inside unrelated words ("flybrand",
#: "bigmart", "warehouse"). Order matches `_CHANNEL_SUBSTRINGS`.
_CHANNEL_TOKENS: list[tuple[str, frozenset[str]]] = [
    ("Retention", frozenset({"wa", "rcs"})),
    ("Meta", frozenset({"fb", "ig"})),
    ("Google", frozenset({"yt"})),
    ("Organic (Direct)", frozenset({"direct", "typein", "type_in"})),
]

#: Canonical channel order for tile rendering. Total Orders tile is
#: not included here -- the UI adds it as a synthetic first tile.
_CHANNEL_ORDER = (
    "Meta", "Google", "Organic (IG)", "Retention", "Brand Collab",
    "AI", "Organic (Direct)", "Loyalty", "Other",
)

_CAMEL_SPLIT_RE = _re.compile(r"[_\-\s.]+|(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _tokenize_source(raw: str) -> set[str]:
    """Split on underscores, dashes, whitespace, dots, AND camelCase
    boundaries -- so ``IGShopping`` yields ``{"ig", "shopping"}`` and
    ``google_ads`` yields ``{"google", "ads"}``. Real-world Shopify utm_source
    values mix both conventions (checked live 2026-08-28)."""
    return {seg.lower() for seg in _CAMEL_SPLIT_RE.split(raw) if seg}


#: utm_content values that mean "the Instagram bio link", i.e. organic
#: profile traffic rather than a paid placement. These orders arrive with
#: utm_source='ig', which the Meta token rule below would otherwise claim
#: -- 898 orders / Rs 14,76,052 of organic traffic counted as paid Meta
#: (measured live 2026-09-16). The pair is the signal: utm_source alone
#: cannot tell a bio link from an ad, because both say "ig".
_ORGANIC_IG_CONTENT = frozenset({"link_in_bio", "linkinbio", "link-in-bio", "linkin_bio"})
#: utm_source tokens that mean Instagram specifically.
_IG_TOKENS = frozenset({"ig", "instagram"})


def _is_organic_ig(utm_source: str | None, utm_content: str | None) -> bool:
    if not utm_content or utm_content.strip().lower() not in _ORGANIC_IG_CONTENT:
        return False
    return bool(_tokenize_source((utm_source or "").strip()) & _IG_TOKENS)


def _classify_channel(utm_source: str | None, utm_content: str | None = None) -> str:
    raw = (utm_source or "").strip()
    # Checked BEFORE the token rules: 'ig' is a Meta token, so anything
    # later would already have claimed these.
    if _is_organic_ig(raw, utm_content):
        return "Organic (IG)"
    if not raw:
        return "Other"
    source_lower = raw.lower()
    tokens = _tokenize_source(raw)

    for channel, whole_tokens in _CHANNEL_TOKENS:
        if tokens & whole_tokens:
            return channel
    for channel, needles in _CHANNEL_SUBSTRINGS:
        if any(n in source_lower for n in needles):
            return channel
    return "Other"


#: SQL fragment matching every source string _classify_channel would tag
#: as `channel`. Kept in lockstep with _CHANNEL_SUBSTRINGS +
#: _CHANNEL_TOKENS -- one place to edit, both the tile counts
#: (Python-side) and the row filter (SQL-side) stay consistent.
#: The (source, content) PAIR rule, which cannot live in the substring
#: or token tables above because those only ever see utm_source.
_ORGANIC_IG_SQL = (
    "(COALESCE(utm_source,'') ~* '(^|[^A-Za-z0-9])(ig|instagram)([^a-z0-9]|$)' "
    "AND lower(COALESCE(utm_content,'')) IN "
    "('link_in_bio','linkinbio','link-in-bio','linkin_bio'))"
)


def _param_slug(channel: str) -> str:
    """'Brand Collab' -> 'brand_collab'.

    Bind parameter names cannot contain spaces or parentheses. The old
    builder used `channel.lower()` directly, which produced
    `:ch_brand collab_0` and `:ch_organic (ig)_0` -- SQLAlchemy stops
    parsing the name at the space, so filtering by Brand Collab returned
    HTTP 500 rather than rows.
    """
    return _re.sub(r"[^a-z0-9]+", "_", channel.lower()).strip("_")


def _channel_rules() -> list[tuple[str, str, dict[str, str]]]:
    """Every classification rule as SQL, in the EXACT order
    `_classify_channel` evaluates them.

    Order is the whole point. `_classify_channel` runs the pair rule,
    then every TOKEN rule, then every SUBSTRING rule, and returns on the
    first hit -- so a source matching Google's token and Retention's
    substring is Google. Any predicate that ignores that precedence will
    disagree with the tiles for exactly the sources that match two
    channels, which is the hardest kind of discrepancy to notice.

    Generating both from one ordered list is what keeps them in step:
    add a rule here and the tile count, the row filter and the "Other"
    complement all move together.
    """
    rules: list[tuple[str, str, dict[str, str]]] = [
        ("Organic (IG)", _ORGANIC_IG_SQL, {}),
    ]
    for channel, whole_tokens in _CHANNEL_TOKENS:
        slug = _param_slug(channel)
        parts, params = [], {}
        for token in sorted(whole_tokens):
            # POSIX-regex whole-token match, mirroring _tokenize_source's
            # split on _-.\s AND camelCase boundaries. Postgres POSIX has
            # no lookarounds, so both anchored and case-boundary shapes
            # are covered by the character classes.
            key = f"ch_{slug}_tok_{token}"
            parts.append(f"COALESCE(utm_source,'') ~* :{key}")
            params[key] = rf"(^|[^A-Za-z0-9])({token})([^a-z0-9]|$)"
        if parts:
            rules.append((channel, f"({' OR '.join(parts)})", params))
    for channel, needles in _CHANNEL_SUBSTRINGS:
        slug = _param_slug(channel)
        parts, params = [], {}
        for i, needle in enumerate(needles):
            key = f"ch_{slug}_sub_{i}"
            parts.append(f"LOWER(COALESCE(utm_source,'')) LIKE :{key}")
            params[key] = f"%{needle}%"
        if parts:
            rules.append((channel, f"({' OR '.join(parts)})", params))
    return rules


def _channel_sql_predicate(channel: str) -> tuple[str, dict[str, str]]:
    """Rows `_classify_channel` would tag as `channel`.

    Built mechanically from `_channel_rules()`: a rule only fires for its
    channel when no EARLIER rule fired, which is precisely what the
    first-hit-wins loop in `_classify_channel` does. "Other" is the
    complement of every rule -- it used to be the complement of Meta,
    Google and Retention only, so selecting it also returned Organic
    (Direct), Brand Collab, Loyalty, AI and Organic (IG): 12,688 rows
    behind a tile reading 5,182.
    """
    rules = _channel_rules()
    params: dict[str, str] = {}

    if channel == "Other":
        for _, _, rule_params in rules:
            params.update(rule_params)
        return f"(NOT ({' OR '.join(clause for _, clause, _ in rules)}))", params

    mine: list[str] = []
    for i, (rule_channel, clause, rule_params) in enumerate(rules):
        if rule_channel != channel:
            continue
        earlier = [rules[j][1] for j in range(i)]
        if earlier:
            mine.append(f"({clause} AND NOT ({' OR '.join(earlier)}))")
            for j in range(i):
                params.update(rules[j][2])
        else:
            mine.append(clause)
        params.update(rule_params)

    if not mine:
        # A channel with no rules at all can only ever be reached by
        # falling through, i.e. it is "Other" by another name. Match
        # nothing rather than crash, which is what a missing
        # _CHANNEL_SUBSTRINGS entry used to do (KeyError -> HTTP 500 on
        # Organic (Direct)).
        return "FALSE", {}
    return f"({' OR '.join(mine)})", params


_UTM_ORDER_COLUMNS = (
    "soa.order_id, soa.name, soa.total_price, soa.created_at, soa.customer_id, "
    "soa.utm_source, soa.utm_medium, soa.utm_campaign, soa.utm_content, soa.utm_term, "
    "soa.tier, soa.matched_ad_id, soa.matched_ad_name, soa.matched_value, "
    "soa.matched_campaign_id, soa.matched_campaign_name, "
    # matched_adset_id is not stored directly on shopify_order_attribution
    # (Backend_Project's Silver flatten only kept ad/campaign IDs) -- join
    # ad_lifecycle to recover it for the row-level drill-down.
    "al.adset_id AS matched_adset_id, "
    # The ad's Meta attribution setting, for reading last-click revenue
    # one setting at a time. Already on ad_lifecycle, which is joined
    # here anyway, so this costs no extra table.
    "al.attribution_setting AS attribution_setting, "
    # Contact info from shopify_customer_analytics (same GID-strip join as
    # the Customer Journey endpoint). Left-joined so orders whose customer
    # never made it to shopify_customer_analytics still appear.
    "ca.customer_email AS contact_email, "
    "ca.total_number_of_orders AS customer_num_orders"
)

_UTM_ORDER_FROM = (
    "FROM shopify_order_attribution soa "
    "LEFT JOIN ad_lifecycle al ON al.ad_id = soa.matched_ad_id "
    "LEFT JOIN shopify_customer_analytics ca ON ca.customer_id = split_part(soa.customer_id, '/', 5)"
)


class UtmOrderRow(BaseModel):
    order_id: str
    name: str | None
    total_price: float | None
    created_at: datetime | None
    customer_id: str | None
    utm_source: str | None
    utm_medium: str | None
    utm_campaign: str | None
    utm_content: str | None
    utm_term: str | None
    tier: str | None
    matched_ad_id: str | None
    matched_ad_name: str | None
    matched_adset_id: str | None
    #: Meta's code for the ad's attribution window -- 7d_click,
    #: 7d_click_1d_ev, 1d_click and so on. NULL where the ad has no
    #: setting recorded, which today is every account but Fourth: the
    #: insights fetch stopped requesting the field in Aug 2026 and the
    #: gap is filled from an Ads Manager export that covers one account.
    attribution_setting: str | None
    matched_campaign_id: str | None
    matched_campaign_name: str | None
    #: The value the cascade matched ON (utm_content / utm_term /
    #: utm_campaign, depending on the step). Shown beside the tier in the
    #: order table: the tier names the rule, this names the input.
    matched_value: str | None
    contact_email: str | None
    customer_num_orders: float | None
    channel: str
    has_match: bool


class ChannelSummary(BaseModel):
    count: int
    sales: float


class SourceBreakdown(BaseModel):
    """Per-utm_source rollup INSIDE a channel -- powers CTD's channel
    drill-down where clicking a Meta tile expands to show the breakdown
    of Meta orders by source (META vs facebook vs ig vs fb, etc.)."""
    utm_source: str | None
    count: int
    sales: float


# ══════════════════════════════════════════════════════════════════════
# First click vs last click -- where attribution credit MOVES
# ══════════════════════════════════════════════════════════════════════
#
# ga4_order_attribution holds both ends of each order's journey: the
# source of the session that FIRST brought the person in, and of the
# session they converted on. Reporting first click on its own would
# just be the last-click table with different numbers in it.
#
# What a buyer cannot get anywhere else is the DIFFERENCE. Measured over
# 30 days, 17.4% of orders are introduced by one source and closed by
# another, and the imbalance is not evenly spread: Meta keeps 13,729 of
# the orders it introduces and loses 1,075, while Google keeps 2,843 and
# loses 1,111 -- more than a quarter of everything it starts. A channel
# judged on last click alone is judged on the half of its work that
# happens to land last.
#
# The table states that difference in money, on both ends, at FULL
# credit. An order worth Rs 100 that ad X opened and ad Y closed adds
# 100 to X's first_click_revenue and 100 to Y's last_click_revenue --
# no fractional split. The question each column answers is "what is
# every rupee this ad OPENED worth" against "what is every rupee it
# CLOSED worth", and an ad is doing unbilled work exactly when the
# first number runs well ahead of the second.
#
# Measured over 30 days at ad grain, Rs 1.28 crore of revenue is
# carried on both sides under two DIFFERENT ads, so the overlap is not
# a rounding detail. It is why a row's two numbers must never be added
# together, and why a column may safely be totalled down the page.
#
# The earlier kept / handed_off / captured order counts were dropped
# 2026-10-12: the same hand-off they described is legible in the
# revenue pair, and three partitioning counts beside two overlapping
# sums invited reading the row as an arithmetic whole.
#: What a journey's two ends are keyed on.
#:
#: Source grain answers "which channel introduces buyers". Ad grain
#: answers the sharper question -- which CREATIVE introduces them --
#: and the two disagree far more than the channel view suggests:
#: measured over 30 days, 17.6% of orders change source between the
#: first and last click, but 46% change AD (8,097 of the 17,628 orders
#: carrying an ad at both ends). Most hand-offs happen inside one
#: channel, between its own creatives, and the source view hides every
#: one of them.
# Both ends of a journey, keyed at one grain. The FIRST comes from GA4,
# reached by transaction_id -- which IS the Shopify order number -- and
# GA4 is consulted for nothing else. The LAST is ours: the UTM the order
# itself carries, mapped to an ad by shopify_order_attribution. GA4's
# own last click was a second, conflicting answer and has been dropped
# from the database entirely.
# An ad's campaign: its own, else the one its sibling ads in the same
# ad set carry (ad_lifecycle leaves campaign_id empty on some ads).
_FC_CAMP_F = "COALESCE(pf.p_campaign, cf.c_campaign)"
_FC_CAMP_L = "COALESCE(pl.p_campaign, cl.c_campaign)"

_FIRST_CLICK_GRAINS = {
    "source": ("COALESCE(NULLIF(btrim(first_source), ''), '(none)')",
               "COALESCE(NULLIF(btrim(last_source), ''), '(none)')"),
    # The three id grains are ONE set of orders at three levels: an end
    # counts only when its ad is one Meta has told us about AND that ad's
    # campaign is known, so ad, ad set and campaign total the same revenue.
    # Kwikengage, sagepilot and google tokens share utm_content with real
    # ad ids; they have no campaign, so they are in none of the three.
    #
    # The ad is resolved, not raw: utm_content also holds ad NAMES, which
    # ad_token_resolution maps back to an id where that is unambiguous --
    # see scripts/refresh_ad_token_resolution.py.
    #
    # Never GA4's own campaign columns. first_campaign_id carries a
    # per-session suffix ("..._v2_s02", "..._v2_s03"), so first and last
    # could never be equal and every campaign looked as though it handed
    # off 100% of its orders.
    "ad":       (f"CASE WHEN {_FC_CAMP_F} IS NOT NULL THEN pf.p_ad END",
                 f"CASE WHEN {_FC_CAMP_L} IS NOT NULL THEN pl.p_ad END"),
    "adset":    (f"CASE WHEN {_FC_CAMP_F} IS NOT NULL THEN pf.p_adset END",
                 f"CASE WHEN {_FC_CAMP_L} IS NOT NULL THEN pl.p_adset END"),
    "campaign": (_FC_CAMP_F, _FC_CAMP_L),
}

# Each ad's parents, read once and narrow: ad_lifecycle is wide, and the
# joins below would otherwise scan it once per side.
_FIRST_CLICK_PARENT_CTE = (
    "fc_parent AS MATERIALIZED (\n"
    "  SELECT ad_id AS p_ad, adset_id AS p_adset, campaign_id AS p_campaign\n"
    "    FROM ad_lifecycle\n"
    "), fc_camp AS MATERIALIZED (\n"
    "  SELECT p_adset AS c_adset, MIN(p_campaign) AS c_campaign\n"
    "    FROM fc_parent WHERE p_campaign IS NOT NULL GROUP BY p_adset\n"
    ")")


def _first_click_cte(grain: str) -> str:
    """The CTEs the grain's joins read, or '' when it needs none."""
    return "" if grain == "source" else _FIRST_CLICK_PARENT_CTE


def _first_click_joins(grain: str) -> str:
    """Joins onto shopify_order_clicks that the grain's two keys read.

    The same joins at every id grain, which is what keeps the three on
    the same orders. Every joined column has a name of its own, so the
    unqualified columns the queries select (revenue, first_source, ...)
    stay unambiguous. Both sides are always joined: the pair predicate
    on one side names the other.
    """
    if grain == "source":
        return ""
    return (
        "  LEFT JOIN public.ad_token_resolution rf ON rf.token = first_ad_id\n"
        "  LEFT JOIN public.ad_token_resolution rl ON rl.token = last_ad_id\n"
        "  LEFT JOIN fc_parent pf ON pf.p_ad = COALESCE(rf.resolved_ad_id, first_ad_id)\n"
        "  LEFT JOIN fc_parent pl ON pl.p_ad = COALESCE(rl.resolved_ad_id, last_ad_id)\n"
        "  LEFT JOIN fc_camp cf ON cf.c_adset = pf.p_adset\n"
        "  LEFT JOIN fc_camp cl ON cl.c_adset = pl.p_adset\n")


def _first_click_sql(grain: str, basis: str = "order",
                     paired_only: bool = True) -> str:
    """Both ends of each order, aggregated per entity at one grain.

    Unions the two ENDS rather than joining an entity list back onto the
    orders. "first_key = entity OR last_key = entity" cannot hash, so
    the planner falls to a nested loop over every order per entity --
    the first version of this timed out at 150s. Unioning costs one pass
    over 2N rows and hash-aggregates.

    At ad grain the label comes from ad_lifecycle where the id resolves,
    and falls back to the raw id where it does not. Both happen: of
    1,688 distinct first-click ad ids in a 30-day window only 877
    resolve, because Meta ads resolve at 86% while kwikengage,
    sagepilot-ai and google put their own tokens in the same field.
    Those rows are kept and labelled by their channel rather than
    dropped -- they are real orders, and silently losing a third of the
    population would be worse than showing an unresolved id.

    Spend follows the same rule and shows NULL where the entity is not
    a Meta id: measured over 30 days only 1,277 of 2,320 ad-grain
    entities carry spend, the rest being kwikengage, affiliate and
    google tokens that Meta never billed. A dash there is honest; a
    zero would claim the orders were free.
    """
    first_k, last_k = _FIRST_CLICK_GRAINS[grain]
    # Count an order only when BOTH ends resolve to an entity.
    #
    # Without this the two columns cover different sets of orders, so
    # their totals differ by whatever lands at one end only -- measured
    # over 30 days, Rs 29.2 L opened by an ad and closed without one
    # against Rs 22.9 L the other way, a Rs 6.3 L gap that reads as an
    # error and is not one. Requiring a pair makes the totals identical
    # by construction, so the whole first-versus-last difference lives
    # where it is useful: per entity.
    #
    # It is not free. Orders with one end only leave the section
    # entirely -- Rs 52.1 L of real revenue over that window -- which is
    # why the endpoint reports what it dropped instead of quietly
    # shrinking.
    pair = (f"     AND {first_k} IS NOT NULL AND {last_k} IS NOT NULL\n"
            if paired_only else "")
    first_join = last_join = _first_click_joins(grain)
    parent_cte = _first_click_cte(grain)
    parent_cte = parent_cte + ", " if parent_cte else ""
    roas_min = _ROAS_MIN_SPEND
    # Source is never NULL after the COALESCE above; every id grain can
    # be, when an order's journey never touched a paid click at that end.
    not_null = "" if grain == "source" else (
        f"     AND ({first_k} IS NOT NULL OR {last_k} IS NOT NULL)\n")

    # Which date the window means, per side.
    #
    # The LAST touch IS the session that converted, so it sits on the
    # order's own day: windowing it by order date and by last-touch date
    # are the same thing, and `basis` never moves it.
    #
    # The FIRST touch can sit weeks earlier -- measured over 26 Sep to
    # 25 Oct at ad grain, 30.4% of orders (Rs 85.2L, 31.2% of first-click
    # revenue) were opened BEFORE the window, average 14.9 days to
    # convert and up to 89. On the default 'order' basis that revenue is
    # credited against spend from a window that did not contain the click
    # which earned it, so first-click ROAS reads 30-50% high on an
    # established ad and is unchanged only where the whole life sits
    # inside the window.
    #
    # basis='first_touch' asks the cohort question instead: of the
    # journeys this ad OPENED in these dates, what have they returned so
    # far, against what it cost in these dates. Numerator and denominator
    # then describe the same clicks.
    #
    # The trade is real and is why this is a toggle rather than a fix.
    # On 'first_touch' the two sides no longer describe the same orders,
    # so the columns stop being addable against the last-click table, and
    # journeys opened in-window that have not converted yet are missing
    # their revenue -- it understates recent ads exactly as 'order'
    # overstates old ones.
    def _window(column: str) -> str:
        return (f"   WHERE {column} >= (CAST(:from_date AS date)::timestamp"
                " AT TIME ZONE 'Asia/Kolkata')\n"
                f"     AND {column} <  ((CAST(:to_date AS date) + 1)::timestamp"
                " AT TIME ZONE 'Asia/Kolkata')\n")

    order_window = _window("order_at")
    first_window = _window("first_seen_at") if basis == "first_touch" else order_window
    # Each id grain has its own name source. Falling back to the raw id
    # rather than hiding the row: an unresolved id is still a real order
    # the entity above it earned.
    names = {
        "ad":       ("ad_lifecycle",         "ad_id",       "ad_name"),
        "adset":    ("public.meta_adsets",   "adset_id",    "adset_name"),
        "campaign": ("public.meta_campaigns", "campaign_id", "campaign_name"),
    }
    # Aggregate the entity's actual spend over the selected window ONCE.
    # Each attribution side includes it only if the entity appears at that
    # end of an order in the same window. Repeated orders must not multiply
    # spend. Both sides can include the same cost; they are not additive.
    #
    # Pre-aggregated before the join. Joining insights_daily_by_* raw
    # would fan every entity out by its number of active days and
    # multiply the revenue sums above it.
    #
    # Source grain gets NULL, not 0. A source like 'kwikengage' or
    # 'affiliate' has no Meta spend to report, and a zero there would
    # read as "this channel cost nothing" rather than "not measured
    # here".
    spend_tables = {
        "ad":    ("public.insights_daily_by_ad",    "ad_id"),
        "adset": ("public.insights_daily_by_adset", "adset_id"),
        "campaign": ("public.insights_daily_by_campaign", "campaign_id"),
    }
    if grain == "source":
        spend_col, spend_join = "NULL::numeric", ""
    else:
        sp_tbl, sp_key = spend_tables[grain]
        spend_col = "sp.spend"
        spend_join = (
            f"  LEFT JOIN (SELECT {sp_key} AS k, SUM(spend) AS spend"
            f" FROM {sp_tbl}"
            " WHERE day BETWEEN CAST(:from_date AS date)"
            " AND CAST(:to_date AS date)"
            f" GROUP BY {sp_key}) sp ON sp.k = e.entity"
        )

    if grain == "source":
        label, join = "e.entity", ""
    else:
        tbl, key, col = names[grain]
        label = f"COALESCE(NULLIF(btrim(n.{col}), ''), e.entity)"
        join = f"  LEFT JOIN {tbl} n ON n.{key} = e.entity\n"
    # The id behind the name, and only where it is really Meta's.
    #
    # `entity` is whatever utm_content held, which is ad ids, ad names,
    # kwikengage and sagepilot tokens, google ad ids and the occasional
    # unexpanded {{ad.id}}. Taking it as an ad id would print a token
    # under a column headed "ad id" and invite somebody to paste it
    # into Ads Manager. The join to ad_lifecycle already decides this:
    # it matches only ids Meta has told us about, so NULL there is the
    # honest answer for everything else.
    # CAST(...), not NULL::text: the spend tests run this same SQL
    # through sqlite, which does not know the Postgres cast operator.
    entity_id = "n.ad_id" if grain == "ad" else "CAST(NULL AS text)"
    side_spend = {
        side: ("NULL::numeric" if grain == "source" else
               f"CASE WHEN {spend_col} IS NULL THEN NULL "
               f"WHEN e.{side}_orders > 0 THEN {spend_col} ELSE 0 END")
        for side in ("first", "last")
    }
    # Lifetime: the same two questions asked of ALL history held rather
    # than the picked dates, so one row shows recent form beside total
    # return. Aggregated once per entity and joined, NOT looked up per
    # page row.
    #
    # Measured against an 18,737-block baseline. Per-row LATERAL lookups
    # are cheap only while the page is small -- 50,840 blocks at
    # limit=25, but 97,882 at the default limit of 200, because the top
    # rows are the highest-volume ads and each one's lifetime sum touches
    # a heap row per order. That grows with the page, and `limit` goes to
    # 5,000. Aggregating up front is flat: 84,353 blocks at ad grain and
    # 54,400 at adset whatever the limit, and it is the only version that
    # can be SORTED on, because every entity has a value before the LIMIT
    # runs. The endpoint is cached 900s, so it is paid once a window.
    #
    # Lifetime spend comes from the DAILY table, deliberately not from
    # ad_insights: that holds one all_days row per ad over whatever
    # window each was last fetched in, and those windows overlap and
    # disagree -- it totals Rs 69.8L against the daily table's Rs 12.04 Cr.
    if grain == "source":
        # Same rule as `spend`: a source like 'kwikengage' or 'affiliate'
        # is not a billable entity, so there is no lifetime cost to show
        # and a zero would claim the orders were free.
        life_cte, life_join = "", ""
        life_cols = ("NULL::numeric AS lifetime_spend,\n"
                     "       NULL::numeric AS lifetime_first_click_roas")
    else:
        sp_tbl, sp_key = spend_tables[grain]
        # The same key as the window, so the two ROAS columns describe
        # the same entity and the same rule about which orders count.
        fc_key, fc_join = first_k, first_join
        life_cte = (
            f"life_spend AS (\n"
            f"  SELECT {sp_key} AS k, SUM(spend) AS lifetime_spend\n"
            f"    FROM {sp_tbl} GROUP BY {sp_key}\n"
            f"), life_first AS (\n"
            f"  SELECT {fc_key} AS k, SUM(revenue) AS revenue, COUNT(*) AS orders\n"
            f"    FROM public.shopify_order_clicks\n{fc_join}"
            f"   WHERE {fc_key} IS NOT NULL GROUP BY 1\n"
            f"), ")
        # Slightly conservative by construction: spend history starts
        # 2025-12-29 but ga4_order_attribution starts 2026-01-01, so an
        # ad that spent in those three days carries cost without revenue.
        life_cols = (
            "ls.lifetime_spend AS lifetime_spend,\n"
            f"       CASE WHEN ls.lifetime_spend >= {roas_min} AND lf.orders > 0\n"
            "            THEN lf.revenue / ls.lifetime_spend END AS lifetime_first_click_roas")
        life_join = ("  LEFT JOIN life_spend ls ON ls.k = e.entity\n"
                     "  LEFT JOIN life_first lf ON lf.k = e.entity\n")
    return f"""
WITH {parent_cte}{life_cte}ends AS (
  -- One SELECT per side rather than a shared scan, because `basis` can
  -- give each side a different date column. On the default they are the
  -- same predicate and this is the query it always was.
  SELECT {first_k} AS entity,
         COALESCE(NULLIF(btrim(first_source), ''), '(none)') AS channel,
         'first'::text AS side, revenue, days_to_convert, total_sessions
    FROM public.shopify_order_clicks
{first_join}{first_window}     AND {first_k} IS NOT NULL
{pair}
  UNION ALL
  SELECT {last_k},
         COALESCE(NULLIF(btrim(last_source), ''), '(none)'),
         'last'::text, revenue, days_to_convert, total_sessions
    FROM public.shopify_order_clicks
{last_join}{order_window}     AND {last_k} IS NOT NULL
{pair}
), agg AS (
  SELECT entity,
         -- One entity can carry rows from two spellings of its channel
         -- (META and Meta both appear). MIN keeps the pick stable
         -- across rebuilds instead of leaving it to row order.
         MIN(channel)                                                   AS channel,
         -- FULL CREDIT ON BOTH ENDS, deliberately not a split. An order
         -- worth Rs 100 that ad X opened and ad Y closed adds 100 to X's
         -- first_click_revenue and 100 to Y's last_click_revenue. The two
         -- columns are separate claims on the same money, so summing a
         -- column down the page is valid and summing a ROW across is not.
         COALESCE(SUM(revenue) FILTER (WHERE side = 'first'), 0)         AS first_click_revenue,
         COALESCE(SUM(revenue) FILTER (WHERE side = 'last'),  0)         AS last_click_revenue,
         COUNT(*) FILTER (WHERE side = 'first')                        AS first_orders,
         COUNT(*) FILTER (WHERE side = 'last')                         AS last_orders,
         -- Rounded to one place: the inputs are whole days and whole
         -- sessions, so more precision would imply a resolution the
         -- source does not have. Averaged over orders this entity
         -- STARTED -- a journey's length belongs to whoever began it.
         ROUND(AVG(days_to_convert) FILTER (WHERE side = 'first'), 1)    AS avg_days_to_convert,
         ROUND(AVG(total_sessions)  FILTER (WHERE side = 'first'), 1)    AS avg_sessions
    FROM ends
   GROUP BY entity
)
SELECT e.entity AS source, {label} AS label, {entity_id} AS ad_id,
       e.channel AS channel,
       {spend_col} AS spend,
       {side_spend['first']} AS first_click_spend,
       {side_spend['last']} AS last_click_spend,
       e.first_click_revenue, e.last_click_revenue,
       -- Each ROAS divides its OWN side's revenue by the entity's
       -- window spend, so the pair reads "what every rupee this ad
       -- OPENED returned on what Meta billed it" against the same for
       -- CLOSED. Spend is the same denominator in both, because it is
       -- the entity's cost and not an attribution-side figure -- see
       -- the spend comment above.
       --
       -- The two are therefore in the same ratio as the revenue pair,
       -- and like it they must not be added or averaged together. An
       -- ad whose first-click ROAS runs well ahead of its last-click
       -- ROAS is doing work that last click bills to someone else.
       --
       -- NULL, not 0, below _ROAS_MIN_SPEND: source grain carries no
       -- Meta spend at all, an entity Meta never billed (kwikengage,
       -- affiliate, google tokens) would show an infinite return on a
       -- cost of zero, and a few hundred rupees of spend makes a
       -- quotient that is noise rather than a rate. See that constant
       -- for the measured distribution behind the threshold.
       CASE WHEN {spend_col} >= {roas_min} AND e.first_orders > 0
            THEN e.first_click_revenue / {spend_col} END AS first_click_roas,
       CASE WHEN {spend_col} >= {roas_min} AND e.last_orders > 0
            THEN e.last_click_revenue  / {spend_col} END AS last_click_roas,
       e.avg_days_to_convert, e.avg_sessions,
       {life_cols}
  FROM agg e
{join}{spend_join}
{life_join}"""


class FirstClickRow(BaseModel):
    """One entity, seen from both ends of the journey.

    The revenue pair does NOT partition, by design. Each side carries
    the order's FULL value: an order worth Rs 100 that ad X opened and
    ad Y closed adds 100 to X's first_click_revenue and 100 to Y's
    last_click_revenue. Where X and Y are the same ad, that one order
    lands in both of ITS columns.

    So the two columns are separate claims on the same money. Reading
    down either column is valid -- first_click_revenue totals every
    rupee the window's journeys were opened by. Adding a row's two
    numbers together is not; it double-counts.
    """
    source: str
    #: What to show. At source grain the key itself; at ad grain the
    #: ad's name, falling back to the raw id when it does not resolve.
    label: str
    #: Meta's own ad id, at ad grain, where `source` is an id Meta has
    #: told us about. None everywhere else -- at source and adset
    #: grain, and for the kwikengage, sagepilot, affiliate and google
    #: tokens that share the utm_content field with real ad ids. A
    #: token printed under this name would look like something you
    #: could search for in Ads Manager, and it is not.
    ad_id: str | None = None
    #: The channel this entity belongs to. At source grain it repeats
    #: `source`; at ad grain it is what explains an unresolved id.
    channel: str
    #: Meta spend for this entity over the SELECTED window. None at
    #: source grain, and None for an entity Meta never billed -- a dash
    #: in the UI, deliberately not a zero.
    spend: float | None
    #: The entity's selected-window spend, counted once per attribution side
    #: where it appears. Zero if this side has no orders and spend is known;
    #: None if spend is unavailable or at source grain. The pair overlaps.
    first_click_spend: float | None
    last_click_spend: float | None
    #: The entity's spend over ALL history held (insights_daily_by_ad runs
    #: from 2025-12-29), ignoring the selected window. None at source grain,
    #: and None for an entity Meta never billed.
    #:
    #: NOT from ad_insights despite its name: that table holds one
    #: all_days row per ad over whatever window each was last fetched in,
    #: and those windows overlap and disagree -- it totals Rs 69.8L
    #: against the daily table's Rs 12.04 Cr.
    lifetime_spend: float | None
    #: Lifetime first-click revenue over lifetime spend, on the same
    #: _ROAS_MIN_SPEND floor as the windowed pair. None where lifetime
    #: spend is unavailable, under the floor, or the entity opened no
    #: order ever.
    #:
    #: Slightly conservative by construction: spend history starts
    #: 2025-12-29 but ga4_order_attribution starts 2026-01-01, so an ad
    #: that spent in those three days carries the cost without the
    #: revenue.
    lifetime_first_click_roas: float | None
    first_click_revenue: float
    last_click_revenue: float
    #: Each side's revenue over the entity's own window spend. None at
    #: source grain, without orders on that side, and below _ROAS_MIN_SPEND.
    #: A dash, never an infinite return on a cost of nothing. In the same ratio as the
    #: revenue pair, so the same rule applies: read a column down, never
    #: a row across.
    #:
    #: first_click_roas runs HIGH for an ad winding down: its revenue
    #: comes from journeys it opened up to weeks earlier while its
    #: in-window spend falls away. Compare it with this row's
    #: last_click_roas, not with another row's.
    first_click_roas: float | None
    last_click_roas: float | None
    #: NULL when the source introduced nothing in the window -- it only
    #: ever appears as a closer. Averaged over the orders it STARTED,
    #: because a journey's length belongs to whoever began it.
    avg_days_to_convert: float | None
    avg_sessions: float | None


class FirstClickResponse(BaseModel):
    rows: list[FirstClickRow]
    #: Rows in THIS page.
    total: int
    #: Entities matching the filters before the limit. Greater than
    #: `total` means the page is truncated, which the UI must say out
    #: loud -- a silently cut table reads as a complete one.
    matched: int
    #: Orders in the window whose first and last source disagree, and
    #: the window's order count. The share of one in the other is the
    #: single number that says how much last click is deciding.
    orders_reattributed: int
    orders_total: int
    #: Which date the window meant for the FIRST-click side. Echoed so a
    #: reader of the payload alone cannot mistake a cohort view for the
    #: default one -- they answer different questions.
    basis: Literal["order", "first_touch"] = "order"
    #: Orders left OUT because they carried an entity at one end only,
    #: and what they were worth. The section counts a pair or nothing,
    #: which is what makes the two revenue columns total the same -- but
    #: that exclusion is real money and the UI has to be able to say so
    #: rather than let a reader assume the table covers every order.
    orders_unpaired: int = 0
    revenue_unpaired: float = 0.0
    #: The window's revenue over EVERY matching entity, not just the
    #: rows on this page.
    #:
    #: A headline figure must not move when somebody changes the row
    #: limit. Summed over the page these two disagree -- the table sorts
    #: by first-click revenue, so the top 200 by that measure are not
    #: the top 200 by last-click revenue, and at limit=200 the pair came
    #: out Rs 56,746 apart while all 2,156 entities totalled identically.
    #: That read as an attribution error and was a sampling artifact.
    first_click_revenue_total: float = 0.0
    last_click_revenue_total: float = 0.0


class UtmOrderResponse(BaseModel):
    rows: list[UtmOrderRow]
    total: int
    channel_counts: dict[str, ChannelSummary]
    #: Cascade step -> (orders, sales). The step tiles show both: a step
    #: that is 4% of orders is often a very different share of revenue.
    tier_summary: dict[str, ChannelSummary]
    #: channel -> tier -> (count, sales). The cascade only ever runs
    #: against paid click-ids, so scoping the steps to Meta or Google is
    #: the only way to read a match rate honestly: "unmatched" over ALL
    #: orders is dominated by Organic/Direct traffic that was never a
    #: candidate for an ad match in the first place.
    tier_by_channel: dict[str, dict[str, ChannelSummary]]
    #: Per-source breakdown per channel, for the click-to-drill-down UI.
    #: Sources within a channel are ordered by count desc.
    channel_sources: dict[str, list[SourceBreakdown]]
    #: Meta attribution code -> (orders, sales), over the same filters as
    #: `rows` EXCEPT the attribution filter itself -- so a tab strip
    #: built from this keeps every tab's count visible while one is
    #: selected. '(none)' carries orders whose matched ad has no setting
    #: recorded; today that is every account but Fourth, so it is the
    #: largest bucket and has to be shown rather than hidden.
    attribution_counts: dict[str, ChannelSummary] = {}


class GoogleCampaignRoas(BaseModel):
    orders: int
    sales: float
    spend: float
    #: sales / spend; None when the campaign spent nothing in the window.
    roas: float | None


def _parse_text_filter(raw: str | None, key_prefix: str) -> tuple[list[str], dict[str, str]]:
    """CTD's IN/EX + OR/AND pill mechanic for utm_campaign/content/term.
    Input format: comma-separated terms; a leading '!' means exclude.
    Returns (WHERE clause list, params dict). All terms combined with OR
    for includes and AND-NOT for excludes -- CTD's default when no
    explicit AND toggle is set (dashboard.js:4937)."""
    if not raw:
        return [], {}
    terms = [t.strip() for t in raw.split(",") if t.strip()]
    if not terms:
        return [], {}
    includes, excludes = [], []
    params: dict[str, str] = {}
    for i, t in enumerate(terms):
        if t.startswith("!"):
            excludes.append((f"{key_prefix}_ex_{i}", t[1:].strip()))
        else:
            includes.append((f"{key_prefix}_in_{i}", t))
    clauses: list[str] = []
    if includes:
        or_clauses = []
        for key, val in includes:
            or_clauses.append(f"soa.{key_prefix} ILIKE :{key}")
            params[key] = f"%{val}%"
        clauses.append(f"({' OR '.join(or_clauses)})")
    for key, val in excludes:
        clauses.append(f"(soa.{key_prefix} IS NULL OR soa.{key_prefix} NOT ILIKE :{key})")
        params[key] = f"%{val}%"
    return clauses, params


#: Minimum window spend before a ROAS is shown at all.
#:
#: Not a round number picked for tidiness -- it is where the figure stops
#: being a rate. Measured 2026-10-22 at ad grain over the 30 days to
#: 2026-10-21, median first-click ROAS by window spend:
#:
#:     spend < Rs 1       5 rows    no revenue
#:     Rs 1 - 100         6 rows    median  812.0   max 46,672
#:     Rs 100 - 1k        6 rows    median   20.6   max    100
#:     Rs 1k - 10k       80 rows    median    2.3   max     19
#:     over Rs 10k      219 rows    median    1.6   max     11
#:
#: Below a thousand rupees the denominator is noise and the quotient is
#: meaningless; above it the distribution is sane. Only 17 of 316 rows
#: fall below the line, but sorted by ROAS they would occupy the whole
#: first page -- the top row was an ad with Rs 1.48 of window spend
#: reading 46,672x.
#:
#: WHY THE DENOMINATOR GOES SMALL IN THE FIRST PLACE is worth stating,
#: because it is not only tiny-budget ads. First-click revenue is
#: credited to whichever ad OPENED the journey, and the average journey
#: takes 13 days; a retired ad keeps collecting conversions it opened
#: while its in-window spend falls to nothing. That Rs 1.48 ad had spent
#: Rs 4,37,651 between January and September. So first-click ROAS pairs
#: revenue from journeys opened earlier with spend billed now, and runs
#: high for anything winding down. Read it as a direction, not a rate,
#: and compare it against the same row's last-click ROAS rather than
#: against another row's.
_ROAS_MIN_SPEND = 1000

_FIRST_CLICK_SORTS = {
    "spend": "spend",
    "first_click_spend": "first_click_spend",
    "last_click_spend": "last_click_spend",
    "first_click_revenue": "first_click_revenue",
    "last_click_revenue": "last_click_revenue",
    "first_click_roas": "first_click_roas",
    "last_click_roas": "last_click_roas",
    "avg_days_to_convert": "avg_days_to_convert",
    "avg_sessions": "avg_sessions",
    "lifetime_spend": "lifetime_spend",
    "lifetime_first_click_roas": "lifetime_first_click_roas",
}


@cached_analytics(until_nightly=True)
async def _first_click_rows(session, grain: str, basis: str,
                            from_d: date, to_d: date) -> list[dict]:
    """Every entity at this grain for the window, unsorted."""
    result = await session.execute(
        text(_first_click_sql(grain, basis)),
        {"from_date": from_d, "to_date": to_d},
    )
    return [dict(r._mapping) for r in result]


@cached_analytics(until_nightly=True)
async def _first_click_head(session, grain: str, from_d: date, to_d: date):
    """The window's headline counts and what the paired rule left out.

    One statement for the counts AND the exclusion, so the page cannot
    report a total it did not also measure the gap for.
    """
    first_k, last_k = _FIRST_CLICK_GRAINS[grain]
    cte = _first_click_cte(grain)
    return (await session.execute(text(f"""
        {"WITH " + cte if cte else ""}
        SELECT COUNT(*)::int AS orders_total,
               COUNT(*) FILTER (WHERE COALESCE(NULLIF(btrim(first_source),''),'(none)')
                             IS DISTINCT FROM
                                COALESCE(NULLIF(btrim(last_source),''),'(none)'))::int
                 AS orders_reattributed,
               COUNT(*) FILTER (
                   WHERE ({first_k} IS NULL) <> ({last_k} IS NULL))::int
                 AS orders_unpaired,
               COALESCE(SUM(revenue) FILTER (
                   WHERE ({first_k} IS NULL) <> ({last_k} IS NULL)), 0)
                 AS revenue_unpaired,
               -- Over every entity, on the same paired rule the table
               -- uses, so the cards describe the window rather than
               -- whatever slice the row limit happened to return.
               COALESCE(SUM(revenue) FILTER (
                   WHERE {first_k} IS NOT NULL AND {last_k} IS NOT NULL), 0)
                 AS first_click_revenue_total,
               COALESCE(SUM(revenue) FILTER (
                   WHERE {first_k} IS NOT NULL AND {last_k} IS NOT NULL), 0)
                 AS last_click_revenue_total
          FROM public.shopify_order_clicks
          {_first_click_joins(grain)}
         WHERE order_at >= (CAST(:from_date AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')
           AND order_at <  ((CAST(:to_date AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
    """), {"from_date": from_d, "to_date": to_d})).one()


@router.get("/first-click", response_model=FirstClickResponse)
@cached_analytics(until_nightly=True)
async def get_first_click(
    session: SessionDep,
    from_date: date | None = Query(default=None, description="Start of the window (defaults to 30 days back)."),
    to_date: date | None = Query(default=None, description="End of the window (defaults to today)."),
    grain: str = Query(default="source", description="Key the journey's two ends on: " + ", ".join(_FIRST_CLICK_GRAINS)),
    sort: str = Query(default="first_click_revenue", description="One of " + ", ".join(_FIRST_CLICK_SORTS)),
    direction: Literal["desc", "asc"] = Query(
        default="desc",
        description="Sort direction. NULLs stay last either way, so a dash "
                    "never leads the table.",
    ),
    basis: Literal["order", "first_touch"] = Query(
        default="order",
        description="Which date the window means for the FIRST-click side. "
                    "'order' (default) counts orders that CLOSED in these "
                    "dates, matching the last-click side and the last-click "
                    "table. 'first_touch' counts journeys this entity OPENED "
                    "in these dates, so first-click revenue and spend describe "
                    "the same clicks -- at the cost that the two sides no "
                    "longer cover the same orders, and journeys not yet "
                    "converted carry no revenue. The last-click side is never "
                    "affected: the last touch is the converting session.",
    ),
    limit: int = Query(default=200, ge=1, le=5000,
                      description="Rows per page. The ad grain has ~2,300 entities "
                                  "in a 30-day window, so the old cap of 200 hid most "
                                  "of them; `matched` reports how many exist."),
) -> FirstClickResponse:
    """Where attribution credit moves between the first and last click.

    Windowed on the order's IST day, the same boundary every other
    order-based figure in this API uses, so a row here counts the same
    orders the last-click table counts.
    """
    if sort not in _FIRST_CLICK_SORTS:
        raise HTTPException(400, f"sort must be one of {sorted(_FIRST_CLICK_SORTS)}")
    if grain not in _FIRST_CLICK_GRAINS:
        raise HTTPException(400, f"grain must be one of {sorted(_FIRST_CLICK_GRAINS)}")
    to_d = to_date or date.today()
    from_d = from_date or (to_d - timedelta(days=29))

    # Sorted and cut here, not in SQL. The aggregate is the same for
    # every sort and row limit, so it is computed once per grain, basis
    # and window; a header click then costs nothing at the database.
    every = await _first_click_rows(session, grain, basis, from_d, to_d)
    key = _FIRST_CLICK_SORTS[sort]
    # NULLs last in BOTH directions: the column is full of honest NULLs
    # (source grain, ads Meta never billed, ROAS under the spend floor)
    # and a page that opens on dashes buries the answer.
    known = sorted((r for r in every if r[key] is not None),
                   key=lambda r: r[key], reverse=direction == "desc")
    ordered = known + [r for r in every if r[key] is None]
    matched = len(every)
    rows = [FirstClickRow(**r) for r in ordered[:limit]]
    head = await _first_click_head(session, grain, from_d, to_d)

    return FirstClickResponse(
        rows=rows, total=len(rows), matched=matched, basis=basis,
        orders_reattributed=head.orders_reattributed,
        orders_total=head.orders_total,
        orders_unpaired=head.orders_unpaired,
        revenue_unpaired=float(head.revenue_unpaired or 0),
        first_click_revenue_total=float(head.first_click_revenue_total or 0),
        last_click_revenue_total=float(head.last_click_revenue_total or 0),
    )


# ══════════════════════════════════════════════════════════════════════
# First click, day by day
# ══════════════════════════════════════════════════════════════════════
#
# The table above is one row per entity over a whole window. This asks
# the same question per DAY, and the reason it needs its own endpoint is
# that a day-wise view forces a choice the window-level view never has
# to make: which day does an order belong to?
#
# An order placed on the 11th whose journey opened on the 3rd, read in a
# window of the 6th to the 11th, has three defensible homes and the two
# existing bases pick two of them:
#
#   basis='order'        -> the 11th. Its own order date.
#   basis='first_touch'  -> nowhere. The 3rd is outside the window, so
#                           the order drops out of the view entirely.
#   here                 -> the 6th, as carried-in.
#
# Dropping it is right for a window total, where the point is that
# numerator and denominator describe the same clicks. It is wrong for a
# daily series, where the days must still add up to the window: the
# middle column of a three-way comparison on one real ad came to
# Rs 23,359 against the window's true Rs 26,471, and the missing
# Rs 3,112 was simply gone with nothing on the page to say so.
#
# So this keeps every order the window contains and places each one on
# GREATEST(first_seen_day, window_start) -- but reports the clamped
# portion SEPARATELY rather than folding it into day one. That matters
# because the fold is not a small correction: on the same ad, day one
# went from Rs 806 actually opened to Rs 3,918, a 4.9x bar that is an
# artifact of where the window was cut and moves if you scroll it. Split
# out, the reader sees "Rs 806 opened here, Rs 3,112 carried in from
# before", which is true and stays true whatever the boundary.


class FirstClickDailyRow(BaseModel):
    """One IST day of the selected window."""

    day: date
    #: Revenue of orders in this window whose journey OPENED on this day.
    opened_revenue: float
    opened_orders: int
    #: Only ever non-zero on the window's first day. Revenue of orders in
    #: this window whose journey opened BEFORE it -- kept so the days sum
    #: to the window, reported apart so day one is not inflated by a tail
    #: of unknown length. Read it as "and this much was already in
    #: flight", never as same-day activity.
    carried_in_revenue: float
    carried_in_orders: int
    #: Revenue of orders that CLOSED on this day. Needs no clamp: the
    #: last touch is the converting session, so it is always in-window.
    closed_revenue: float
    closed_orders: int
    #: Spend on this day. The entity's own when one is named, otherwise
    #: every ad's, which is the account's daily spend and not the spend
    #: of the rows above it. None at source grain, which Meta never bills.
    spend: float | None


class FirstClickDailyResponse(BaseModel):
    """Day-wise first click. The three revenue series answer different
    questions and only two of them are addable: ``opened_revenue`` plus
    ``carried_in_revenue`` totals the window exactly, and equals what the
    windowed table reports on ``basis='order'``. ``closed_revenue``
    covers the same orders counted at their other end, so it must never
    be added to either."""

    rows: list[FirstClickDailyRow]
    grain: str
    #: The single entity this is scoped to, or None for every entity at
    #: this grain.
    entity: str | None
    opened_total: float
    carried_in_total: float
    #: How many journeys the carried-in figure covers, so the reader can
    #: size the backlog rather than guess at it from one bar.
    carried_in_orders_total: int
    closed_total: float
    spend_total: float | None


@router.get("/first-click/daily", response_model=FirstClickDailyResponse)
@cached_analytics(until_nightly=True)
async def get_first_click_daily(
    session: SessionDep,
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    grain: str = Query(default="ad", description="One of " + ", ".join(_FIRST_CLICK_GRAINS)),
    entity: str | None = Query(
        default=None,
        description="Scope to one ad id / ad set id / campaign id / source. Omit for every "
                    "entity at this grain, which totals the window's orders.",
    ),
) -> FirstClickDailyResponse:
    """First-click and last-click revenue per IST day.

    Every order the window contains is kept. One opened before the window
    is placed on the first day and counted in ``carried_in_revenue``, so
    the series adds to the window total without pretending the click
    happened on that day.
    """
    if grain not in _FIRST_CLICK_GRAINS:
        raise HTTPException(400, f"grain must be one of {sorted(_FIRST_CLICK_GRAINS)}")
    to_d = to_date or date.today()
    from_d = from_date or (to_d - timedelta(days=29))
    if from_d > to_d:
        raise HTTPException(400, "from_date must not be after to_date.")

    first_k, last_k = _FIRST_CLICK_GRAINS[grain]
    # An entity filter binds; no entity means "wherever this grain
    # resolves at all", which is what makes the no-entity totals equal
    # the window's own order revenue.
    first_match = "o.fk = :entity" if entity else "o.fk IS NOT NULL"
    last_match = "o.lk = :entity" if entity else "o.lk IS NOT NULL"

    params: dict[str, object] = {"from_date": from_d, "to_date": to_d}
    if entity:
        params["entity"] = entity

    cte = _first_click_cte(grain)
    sql = f"""
    WITH {cte + "," if cte else ""} b AS (
        SELECT CAST(:from_date AS date) AS a, CAST(:to_date AS date) AS z
    ),
    o AS (
        SELECT (g.order_at      AT TIME ZONE 'Asia/Kolkata')::date AS od,
               (g.first_seen_at AT TIME ZONE 'Asia/Kolkata')::date AS fd,
               g.revenue,
               {first_k} AS fk,
               {last_k}  AS lk
          FROM public.shopify_order_clicks g CROSS JOIN b
          {_first_click_joins(grain)}
         WHERE g.order_at >= (b.a::timestamp AT TIME ZONE 'Asia/Kolkata')
           AND g.order_at <  ((b.z + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
    ),
    d AS (SELECT generate_series(b.a, b.z, '1 day')::date AS day FROM b)
    SELECT d.day,
           COALESCE(SUM(o.revenue) FILTER (
               WHERE {first_match} AND o.fd = d.day AND o.fd >= b.a), 0) AS opened_revenue,
           COUNT(*) FILTER (
               WHERE {first_match} AND o.fd = d.day AND o.fd >= b.a)     AS opened_orders,
           COALESCE(SUM(o.revenue) FILTER (
               WHERE {first_match} AND o.fd < b.a AND d.day = b.a), 0)   AS carried_in_revenue,
           COUNT(*) FILTER (
               WHERE {first_match} AND o.fd < b.a AND d.day = b.a)       AS carried_in_orders,
           COALESCE(SUM(o.revenue) FILTER (
               WHERE {last_match} AND o.od = d.day), 0)                  AS closed_revenue,
           COUNT(*) FILTER (
               WHERE {last_match} AND o.od = d.day)                      AS closed_orders
      FROM d
      CROSS JOIN b
      -- Every order joins every day, then the FILTERs above pick the day
      -- each one belongs to per series. The window is at most a few
      -- hundred days against a few tens of thousands of orders, and the
      -- alternative -- one pass per series UNIONed -- reads worse for
      -- the same work.
      LEFT JOIN o ON TRUE
     GROUP BY d.day
     ORDER BY d.day
    """
    rows = [dict(r._mapping) for r in await session.execute(text(sql), params)]

    # Spend keeps the same rule as the windowed table: a dash where Meta
    # never billed the entity, never a zero that would claim the orders
    # were free.
    spend_by_day: dict[date, float] = {}
    if grain != "source":
        sp_tbl, sp_key = (f"public.insights_daily_by_{grain}", f"{grain}_id")
        where = "WHERE day BETWEEN :from_date AND :to_date"
        if entity:
            where += f" AND {sp_key} = :entity"
        spend_rows = await session.execute(
            text(f"SELECT day, SUM(spend) AS spend FROM {sp_tbl} {where} GROUP BY day"),
            params,
        )
        spend_by_day = {r.day: float(r.spend or 0) for r in spend_rows}

    out = [
        FirstClickDailyRow(
            day=r["day"],
            opened_revenue=float(r["opened_revenue"]),
            opened_orders=r["opened_orders"],
            carried_in_revenue=float(r["carried_in_revenue"]),
            carried_in_orders=r["carried_in_orders"],
            closed_revenue=float(r["closed_revenue"]),
            closed_orders=r["closed_orders"],
            spend=spend_by_day.get(r["day"]) if grain != "source" else None,
        )
        for r in rows
    ]
    return FirstClickDailyResponse(
        rows=out,
        grain=grain,
        entity=entity,
        opened_total=sum(r.opened_revenue for r in out),
        carried_in_total=sum(r.carried_in_revenue for r in out),
        carried_in_orders_total=sum(r.carried_in_orders for r in out),
        closed_total=sum(r.closed_revenue for r in out),
        spend_total=(sum(r.spend or 0 for r in out) if grain != "source" else None),
    )


# Its own endpoint, asked for only when Google is selected, so the
# order list keeps its four queries for every other channel.
@router.get("/last-click-utm/google-campaign-roas", response_model=dict[str, GoogleCampaignRoas])
@cached_analytics(until_nightly=True)
async def get_google_campaign_roas(
    session: SessionDep,
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
) -> dict[str, GoogleCampaignRoas]:
    """Last-click sales of each Google campaign over its spend, for one date window."""
    rows = (await session.execute(text(
        "SELECT o.cid, o.n, o.sales, COALESCE(s.spend, 0) AS spend FROM ("
        "  SELECT matched_campaign_id AS cid, COUNT(*) AS n, COALESCE(SUM(total_price), 0) AS sales"
        "    FROM shopify_order_attribution"
        "   WHERE utm_source ILIKE '%google%' AND matched_campaign_id IS NOT NULL"
        "     AND (CAST(:from_date AS date) IS NULL OR created_at >= (CAST(:from_date AS date)::timestamp AT TIME ZONE 'Asia/Kolkata'))"
        "     AND (CAST(:to_date AS date) IS NULL OR created_at < ((CAST(:to_date AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata'))"
        "   GROUP BY 1) o "
        "LEFT JOIN ("
        "  SELECT campaign_id::text AS cid, SUM(spend) AS spend FROM google_ads_spend_daily"
        "   WHERE (CAST(:from_date AS date) IS NULL OR day >= CAST(:from_date AS date))"
        "     AND (CAST(:to_date AS date) IS NULL OR day <= CAST(:to_date AS date))"
        "   GROUP BY 1) s USING (cid)"), {"from_date": from_date, "to_date": to_date})).all()
    return {cid: GoogleCampaignRoas(
        orders=int(n), sales=float(sales), spend=float(spend),
        roas=(float(sales) / float(spend) if spend else None)) for cid, n, sales, spend in rows}


# Five minutes, not until the nightly: the hourly run rewrites today's
# orders, and an until-nightly answer here froze the tiles and the total
# under the tracker's own five-minute routes.
@cached_analytics(ttl=300.0)
async def _last_click_tiles(session: AsyncSession, from_date: date | None, to_date: date | None):
    """The tiles and per-source drill-down for one date window.

    They ignore every filter but the dates, so they are cached on the
    dates alone: changing a filter, the sort or the page reuses them.
    """
    # ── tile counts + per-source breakdown (windowed only, ignores every
    # non-date filter) so the tiles represent "everything in this period"
    # and the per-source drill-down works even after row filters change.
    tile_where: list[str] = []
    tile_params: dict[str, object] = {}
    if from_date:
        tile_where.append("created_at >= (CAST(:from_date AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')")
        tile_params["from_date"] = from_date
    if to_date:
        tile_where.append("created_at < ((CAST(:to_date AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')")
        tile_params["to_date"] = to_date
    tile_where_sql = f"WHERE {' AND '.join(tile_where)}" if tile_where else ""

    # 2026-09-04 perf fix: was loading every row of the window into
    # Python (~300k rows in a 30d slice) and bucketing on the client
    # side. That was the biggest chunk of the 30s prod time. Now the
    # bucketing happens in SQL: one row per (utm_source, tier) with the
    # already-summed counts + sales. Cuts the summary query from ~20s
    # to ~1-2s, and the Python loop below shrinks proportionally.
    summary_rows = (
        await session.execute(
            text(
                "SELECT COALESCE(utm_source, '') AS utm_source, "
                "       COALESCE(tier, 'unmatched') AS tier, "
                # A BOOLEAN, not utm_content itself. The channel rule
                # needs to know only whether this is bio-link traffic;
                # grouping by the raw utm_content would take this from a
                # few hundred groups to tens of thousands and undo the
                # 20s -> 1-2s the pre-aggregation bought.
                "       (lower(COALESCE(utm_content, '')) = ANY(:organic_ig_content)) "
                "         AS organic_ig, "
                "       COUNT(*) AS n, "
                "       COALESCE(SUM(total_price), 0) AS sales "
                f"FROM shopify_order_attribution {tile_where_sql} "
                "GROUP BY 1, 2, 3"
            ),
            {**tile_params, "organic_ig_content": sorted(_ORGANIC_IG_CONTENT)},
        )
    ).all()

    channel_counts: dict[str, ChannelSummary] = {
        c: ChannelSummary(count=0, sales=0.0) for c in _CHANNEL_ORDER
    }
    tier_summary: dict[str, ChannelSummary] = {}
    # channel -> tier -> (count, sales). Free: the summary query already
    # groups by (utm_source, tier), and channel is a pure function of
    # utm_source, so scoping the cascade by channel costs one more dict.
    tier_by_channel: dict[str, dict[str, ChannelSummary]] = {c: {} for c in _CHANNEL_ORDER}
    # channel -> utm_source -> (count, sales) for the drill-down
    channel_source_buckets: dict[str, dict[str, tuple[int, float]]] = {c: {} for c in _CHANNEL_ORDER}
    for row_utm_source, row_tier, row_organic_ig, row_n, row_sales in summary_rows:
        n = int(row_n or 0)
        sales = float(row_sales or 0)
        ch = _classify_channel(row_utm_source or None,
                               "link_in_bio" if row_organic_ig else None)
        channel_counts[ch].count += n
        channel_counts[ch].sales += sales
        step = row_tier or "unmatched"
        agg = tier_summary.setdefault(step, ChannelSummary(count=0, sales=0.0))
        agg.count += n
        agg.sales += sales
        scoped = tier_by_channel[ch].setdefault(step, ChannelSummary(count=0, sales=0.0))
        scoped.count += n
        scoped.sales += sales
        src_key = (row_utm_source or "").strip() or "(none)"
        prev = channel_source_buckets[ch].get(src_key, (0, 0.0))
        channel_source_buckets[ch][src_key] = (prev[0] + n, prev[1] + sales)

    channel_sources: dict[str, list[SourceBreakdown]] = {}
    for ch, sources in channel_source_buckets.items():
        # sort by count desc, cap at top 25 to keep the response small
        ordered = sorted(sources.items(), key=lambda kv: kv[1][0], reverse=True)[:25]
        channel_sources[ch] = [
            SourceBreakdown(
                utm_source=(k if k != "(none)" else None), count=v[0], sales=v[1]
            )
            for k, v in ordered
        ]
    return channel_counts, tier_summary, tier_by_channel, channel_sources


@cached_analytics(ttl=300.0)
async def _last_click_counts(
    session: AsyncSession, where_sql: str, params: dict[str, object],
    facet_sql: str, facet_params: dict[str, object],
):
    """Row total and per-tab counts for one filter set.

    Cached apart from the page: they do not depend on sort, limit or
    offset, so "load more" and a re-sort do not count the table again.
    """
    total = (
        await session.execute(
            text(f"SELECT COUNT(*) {_UTM_ORDER_FROM} {where_sql}"), params
        )
    ).scalar_one()

    facet_rows = (await session.execute(text(
        "SELECT COALESCE(al.attribution_setting, '(none)') AS setting, "
        "       COUNT(*) AS n, COALESCE(SUM(soa.total_price), 0) AS sales "
        f"{_UTM_ORDER_FROM} {facet_sql} GROUP BY 1"), facet_params)).mappings().all()
    attribution_counts = {
        r["setting"]: ChannelSummary(count=int(r["n"]), sales=float(r["sales"]))
        for r in facet_rows
    }
    return total, attribution_counts


@router.get("/last-click-utm", response_model=UtmOrderResponse)
@cached_analytics(until_nightly=True)
async def get_last_click_utm(
    session: SessionDep,
    channel: Literal[
        "Meta", "Google", "Retention", "Organic (IG)", "Brand Collab",
        "AI", "Organic (Direct)", "Loyalty", "Other",
    ] | None = Query(default=None),
    tier: str | None = Query(default=None),
    attribution_setting: str | None = Query(
        default=None,
        description=(
            "Meta attribution window code -- 7d_click, 7d_click_1d_ev, 1d_click, "
            "1d_view_7d_click, 1d_view_7d_click_1d_ev, incrementality. "
            "Pass '(none)' for orders whose matched ad has no setting recorded."
        ),
    ),
    utm_source: str | None = Query(
        default=None,
        description="Comma-separated list of utm_source values to include (CTD's multi-select popover pattern).",
    ),
    utm_medium: str | None = Query(default=None),
    utm_campaign: str | None = Query(
        default=None,
        description=(
            "Comma-separated terms; prefix a term with '!' to exclude. "
            "Includes OR-joined, excludes AND-NOT joined -- matches CTD's IN/EX pills."
        ),
    ),
    utm_content: str | None = Query(default=None, description="Same IN/EX comma format as utm_campaign."),
    utm_term: str | None = Query(default=None, description="Same IN/EX comma format as utm_campaign."),
    matched_value: str | None = Query(
        default=None,
        description="Same IN/EX comma format -- matches against matched_ad_name.",
    ),
    only_matched: bool = Query(default=False, description="Only rows where has_match=true."),
    only_unmatched: bool = Query(default=False, description="Only rows where has_match=false."),
    search: str | None = Query(default=None, description="Case-insensitive substring over order name, utm_content, utm_term and matched ad name; exact match on matched_ad_id."),
    from_date: date | None = Query(default=None, description="Only orders placed on or after this IST day."),
    to_date: date | None = Query(default=None, description="Only orders with created_at <= this date (inclusive)."),
    sort: Literal["created_at", "total_price", "customer_num_orders"] = Query(default="created_at"),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> UtmOrderResponse:
    channel_counts, tier_summary, tier_by_channel, channel_sources = await _last_click_tiles(
        session=session, from_date=from_date, to_date=to_date)

    # ── row query filters ─────────────────────────────────────────
    # Note: prefixes all column refs with soa. because of the LEFT JOINs.
    where_clauses = [f"soa.{c}" for c in [] ]  # placeholder — real clauses below use full expressions
    where_clauses = []
    params: dict[str, object] = {
        k: v for k, v in (("from_date", from_date), ("to_date", to_date)) if v}
    # apply date bounds on the joined row query too
    if from_date:
        where_clauses.append("soa.created_at >= (CAST(:from_date AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')")
    if to_date:
        where_clauses.append("soa.created_at < ((CAST(:to_date AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')")
    if tier:
        where_clauses.append("soa.tier = :tier")
        params["tier"] = tier
    if attribution_setting:
        # '(none)' is a real choice, not an absent filter: it selects the
        # orders a per-setting tab would otherwise silently drop.
        if attribution_setting == "(none)":
            where_clauses.append("al.attribution_setting IS NULL")
        else:
            where_clauses.append("al.attribution_setting = :attribution_setting")
            params["attribution_setting"] = attribution_setting
    if only_matched:
        where_clauses.append("soa.matched_ad_id IS NOT NULL")
    if only_unmatched:
        where_clauses.append("soa.matched_ad_id IS NULL")
    if utm_source:
        # comma-separated multi-select (CTD's popover)
        srcs = [s.strip() for s in utm_source.split(",") if s.strip()]
        if srcs:
            keys = []
            for i, s in enumerate(srcs):
                k = f"src_{i}"
                keys.append(f":{k}")
                params[k] = s
            where_clauses.append(f"soa.utm_source IN ({','.join(keys)})")
    if utm_medium:
        where_clauses.append("soa.utm_medium = :utm_medium")
        params["utm_medium"] = utm_medium
    for filter_val, prefix in (
        (utm_campaign, "utm_campaign"),
        (utm_content, "utm_content"),
        (utm_term, "utm_term"),
    ):
        if filter_val:
            sub_clauses, sub_params = _parse_text_filter(filter_val, prefix)
            where_clauses.extend(sub_clauses)
            params.update(sub_params)
    if matched_value:
        # NOTE: the `matched_value` QUERY PARAM and the `matched_value`
        # COLUMN are not the same thing, and the param came first. The
        # param has always filtered on matched_ad_name -- the UI labels it
        # "Matched ad name" -- so it keeps doing that. Filtering the new
        # column instead would silently change what an existing saved
        # filter returns.
        sub_clauses, sub_params = _parse_text_filter(matched_value, "matched_ad_name")
        where_clauses.extend(sub_clauses)
        params.update(sub_params)
    if search:
        # Order name OR the identifiers the page puts on screen.
        #
        # This matched `soa.name` alone, so pasting a utm_content -- the
        # exact value the "Adset matched · ad name failed" panel above
        # displays, and the natural thing to reach for when chasing a
        # mismatch -- returned nothing at all. The value was in the
        # table; the box simply was not looking at that column.
        #
        # An empty result from a search box reads as "no such order",
        # which is a different and much more alarming claim than "I only
        # search names". utm_term and the matched ad name are included
        # for the same reason: every one of them is rendered in this
        # table, so every one of them is something a reader will paste
        # back in.
        where_clauses.append(
            "(soa.name ILIKE :search"
            " OR soa.utm_content ILIKE :search"
            " OR soa.utm_term ILIKE :search"
            " OR soa.matched_ad_name ILIKE :search"
            " OR soa.matched_ad_id = :search_exact)"
        )
        params["search"] = f"%{search}%"
        # Exact on the id: a substring match on an 18-digit id would
        # make a short query match half the account.
        params["search_exact"] = search.strip()
    if channel:
        channel_sql, channel_params = _channel_sql_predicate(channel)
        # Qualify the predicate's column refs with soa. -- the row query
        # LEFT JOINs ad_lifecycle and shopify_customer_analytics, so a
        # bare column name is only safe by accident. utm_content joined
        # utm_source here when the Organic (IG) pair rule was added; an
        # unqualified reference worked only because neither joined table
        # happens to have that column today.
        for col in ("utm_source", "utm_content"):
            channel_sql = channel_sql.replace(col, f"soa.{col}")
        where_clauses.append(channel_sql)
        params.update(channel_params)
    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    sort_column = {
        "created_at": "soa.created_at",
        "total_price": "soa.total_price",
        "customer_num_orders": "ca.total_number_of_orders",
    }[sort]
    rows_result = await session.execute(
        text(
            f"SELECT {_UTM_ORDER_COLUMNS} {_UTM_ORDER_FROM} {where_sql} "
            f"ORDER BY {sort_column} DESC NULLS LAST LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": limit, "offset": offset},
    )
    rows = []
    for r in rows_result:
        m = dict(r._mapping)
        rows.append(
            UtmOrderRow(
                **m,
                channel=_classify_channel(m["utm_source"], m.get("utm_content")),
                has_match=m["matched_ad_id"] is not None,
            )
        )

    # Every tab's count, under every filter EXCEPT the attribution one.
    # Counting under its own filter would leave each tab showing only
    # itself and zeroes beside it, which is useless for choosing a tab.
    facet_where = [c for c in where_clauses
                   if "al.attribution_setting" not in c]
    facet_sql = f"WHERE {' AND '.join(facet_where)}" if facet_where else ""
    facet_params = {k: v for k, v in params.items() if k != "attribution_setting"}
    total, attribution_counts = await _last_click_counts(
        session=session, where_sql=where_sql, params=params,
        facet_sql=facet_sql, facet_params=facet_params)

    return UtmOrderResponse(
        rows=rows,
        total=total,
        channel_counts=channel_counts,
        tier_summary=tier_summary,
        tier_by_channel=tier_by_channel,
        channel_sources=channel_sources,
        attribution_counts=attribution_counts,
    )


# ----------------------------------------------------------------------
# Adset matched, ad name did not -- the naming-drift worklist.
#
# `adset_name_miss` orders are the ones where checkout captured a real
# adset in utm_term but utm_content matched no ad name inside it under
# the strict rule. Counting them is not enough to act on: the useful
# question is "which ad is this SUPPOSED to be", and answering it needs
# the utm_content the order carried set against the ad names that
# actually live in that adset.
#
# So this groups by (utm_content, adset) rather than listing orders --
# one row per distinct naming mismatch, which is the grain someone
# fixing ad names works at. 500 orders a month collapse to a few dozen
# rows. The candidate ad names come from the same universe the cascade
# uses (ad_lifecycle UNION meta_ads), capped per row.
# ----------------------------------------------------------------------

class NameMissRow(BaseModel):
    utm_content: str | None
    utm_term: str | None
    adset_name: str | None
    campaign_name: str | None
    orders: int
    sales: float
    #: Ads that DO live in that adset -- what utm_content could have
    #: matched. Empty when the adset is in the roster but holds no ads,
    #: which is a different problem (missing ads, not drifted names).
    candidate_ad_names: list[str]
    ads_in_adset: int


class NameMissResponse(BaseModel):
    rows: list[NameMissRow]
    #: Totals below are over the WHOLE window, not over `rows` -- `rows`
    #: is capped by `limit`, and a KPI card that silently means "of the
    #: first 200" is the same defect as a tile computed from the loaded
    #: page. They come from their own aggregate for that reason.
    total_rows: int
    total_orders: int
    total_sales: float
    #: Distinct adsets involved. Fewer adsets than mismatches means the
    #: drift is concentrated -- one adset generating several bad names.
    adsets_affected: int
    #: Mismatches where the adset holds no ads at all. These are NOT a
    #: naming problem and nobody should go looking for a rename: there
    #: was nothing to match against in the first place.
    rows_without_ads: int


_NAME_MISS_SQL = (
    "WITH miss AS ( "
    "  SELECT utm_content, utm_term, "
    "         MAX(matched_campaign_name) AS campaign_name, "
    "         COUNT(*)::int AS orders, "
    "         COALESCE(SUM(total_price), 0)::float AS sales "
    "    FROM shopify_order_attribution "
    "   WHERE tier = 'adset_name_miss' "
    # CAST on the IS NULL side too: asyncpg infers each placeholder's type
    # from its context, and a bare `:p IS NULL` gives it none --
    # "could not determine data type of parameter $1".
    "     AND (CAST(:from_date AS date) IS NULL OR created_at >= (CAST(:from_date AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')) "
    "     AND (CAST(:to_date   AS date) IS NULL OR created_at <  ((CAST(:to_date AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')) "
    "   GROUP BY utm_content, utm_term "
    "), universe AS ( "
    "  SELECT COALESCE(al.ad_id, a.ad_id)         AS ad_id, "
    "         COALESCE(al.ad_name, a.ad_name)     AS ad_name, "
    "         COALESCE(al.adset_id, a.adset_id)   AS adset_id "
    "    FROM ad_lifecycle al "
    "    FULL OUTER JOIN meta_ads a ON a.ad_id = al.ad_id "
    "   WHERE COALESCE(al.ad_name, a.ad_name) IS NOT NULL "
    ") "
    "SELECT m.utm_content, m.utm_term, ms.adset_name, m.campaign_name, "
    "       m.orders, m.sales, "
    "       COALESCE(c.names, ARRAY[]::text[]) AS candidate_ad_names, "
    "       COALESCE(c.n, 0)::int              AS ads_in_adset "
    "  FROM miss m "
    "  LEFT JOIN meta_adsets ms ON ms.adset_id = m.utm_term "
    "  LEFT JOIN LATERAL ( "
    "      SELECT ARRAY_AGG(u.ad_name ORDER BY u.ad_name) "
    "               FILTER (WHERE u.rn <= 8) AS names, "
    "             COUNT(*)                    AS n "
    "        FROM (SELECT ad_name, ROW_NUMBER() OVER (ORDER BY ad_name) AS rn "
    "                FROM universe WHERE adset_id = m.utm_term) u "
    "  ) c ON TRUE "
    " ORDER BY m.orders DESC "
    " LIMIT :limit"
)


_NAME_MISS_SUMMARY_SQL = (
    "WITH miss AS ( "
    "  SELECT utm_content, utm_term, COUNT(*)::int AS orders, "
    "         COALESCE(SUM(total_price), 0)::float AS sales "
    "    FROM shopify_order_attribution "
    "   WHERE tier = 'adset_name_miss' "
    "     AND (CAST(:from_date AS date) IS NULL OR created_at >= (CAST(:from_date AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')) "
    "     AND (CAST(:to_date   AS date) IS NULL OR created_at <  ((CAST(:to_date AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')) "
    "   GROUP BY utm_content, utm_term "
    "), universe AS ( "
    "  SELECT COALESCE(al.adset_id, a.adset_id) AS adset_id "
    "    FROM ad_lifecycle al "
    "    FULL OUTER JOIN meta_ads a ON a.ad_id = al.ad_id "
    "   WHERE COALESCE(al.ad_name, a.ad_name) IS NOT NULL "
    ") "
    "SELECT COUNT(*)::int                          AS total_rows, "
    "       COALESCE(SUM(orders), 0)::int          AS total_orders, "
    "       COALESCE(SUM(sales), 0)::float         AS total_sales, "
    "       COUNT(DISTINCT utm_term)::int          AS adsets_affected, "
    "       COUNT(*) FILTER (WHERE NOT EXISTS ( "
    "           SELECT 1 FROM universe u WHERE u.adset_id = miss.utm_term))::int "
    "                                              AS rows_without_ads "
    "  FROM miss"
)


@router.get("/last-click-utm/name-misses", response_model=NameMissResponse)
@cached_analytics(until_nightly=True)
async def get_name_misses(
    session: SessionDep,
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
) -> NameMissResponse:
    """Orders whose adset matched but whose ad name did not, grouped into
    one row per distinct (utm_content, adset) mismatch."""
    rows = (
        await session.execute(
            text(_NAME_MISS_SQL),
            {"from_date": from_date, "to_date": to_date, "limit": limit},
        )
    ).all()

    out = [
        NameMissRow(
            utm_content=r.utm_content,
            utm_term=r.utm_term,
            adset_name=r.adset_name,
            campaign_name=r.campaign_name,
            orders=int(r.orders or 0),
            sales=float(r.sales or 0),
            candidate_ad_names=list(r.candidate_ad_names or []),
            ads_in_adset=int(r.ads_in_adset or 0),
        )
        for r in rows
    ]
    summary = (
        await session.execute(
            text(_NAME_MISS_SUMMARY_SQL),
            {"from_date": from_date, "to_date": to_date},
        )
    ).one()

    return NameMissResponse(
        rows=out,
        total_rows=int(summary.total_rows or 0),
        total_orders=int(summary.total_orders or 0),
        total_sales=float(summary.total_sales or 0),
        adsets_affected=int(summary.adsets_affected or 0),
        rows_without_ads=int(summary.rows_without_ads or 0),
    )


# The same three reads for the live tracker, which shows today. The
# dashboard's copies above are kept until the nightly ends; the hourly
# run rewrites today's orders (scripts/refresh_last_click_recent.py), so
# these keep an answer for five minutes instead.
router.get("/tracker/last-click-utm", response_model=UtmOrderResponse)(
    cached_analytics(ttl=300.0)(get_last_click_utm.__wrapped__))
router.get("/tracker/last-click-utm/google-campaign-roas", response_model=dict[str, GoogleCampaignRoas])(
    cached_analytics(ttl=300.0)(get_google_campaign_roas.__wrapped__))
router.get("/tracker/last-click-utm/name-misses", response_model=NameMissResponse)(
    cached_analytics(ttl=300.0)(get_name_misses.__wrapped__))


# ----------------------------------------------------------------------
# Customer Journey -- extends Last Click UTM's ad<->order match
# (shopify_order_attribution) one hop further: order -> customer, via
# shopify_customer_analytics (name/email/location, RFM group, predicted
# spend tier, lifetime orders & spend, cohort month). One row per order
# (same grain as Last Click UTM), plus a per-customer drill-down endpoint
# showing that customer's full order history and every ad that touched
# it -- the actual "journey", not just a single order's last-click match.
#
# `shopify_customers` (the GraphQL customer sync) was deliberately NOT
# used here despite having its own customer_id column -- checked live
# 2026-08-27: it only has 5 rows (that object type barely got fetched),
# while shopify_customer_analytics (the ShopifyQL customer_analytics
# table) has 5,496 rows and already carries name/email/location/RFM, so
# it's the only viable customer-profile source right now.
#
# Also found live: shopify_order_attribution.customer_id is a full GID
# ("gid://shopify/Customer/9343486460150") but
# shopify_customer_analytics.customer_id is the bare numeric id
# ("9343486460150") -- two different ingestion paths (GraphQL orders vs.
# ShopifyQL customer_analytics) format the same id differently. The join
# strips the GID prefix via split_part(..., '/', 5) rather than silently
# returning zero matches (confirmed live: 0 matches with a naive `=` join,
# 5,790 with the prefix stripped).
# ----------------------------------------------------------------------

_JOURNEY_ORDER_COLUMNS = (
    "soa.order_id, soa.name, soa.total_price, soa.created_at, soa.tier, "
    "soa.matched_ad_id, soa.matched_ad_name, soa.matched_campaign_id, soa.matched_campaign_name, "
    "soa.customer_id, "
    "ca.customer_name, ca.customer_email, ca.customer_city, ca.customer_country, "
    "ca.total_number_of_orders AS customer_lifetime_orders, ca.total_amount_spent AS customer_lifetime_spend, "
    "ca.rfm_group, ca.predicted_spend_tier, ca.customer_cohort_month, ca.days_since_last_order"
)

_JOURNEY_JOIN = (
    "FROM shopify_order_attribution soa "
    "LEFT JOIN shopify_customer_analytics ca ON ca.customer_id = split_part(soa.customer_id, '/', 5)"
)


class CustomerJourneyOrderRow(BaseModel):
    order_id: str
    name: str | None
    total_price: float | None
    created_at: datetime | None
    tier: str | None
    matched_ad_id: str | None
    matched_ad_name: str | None
    matched_campaign_id: str | None
    matched_campaign_name: str | None
    customer_id: str | None
    customer_name: str | None
    customer_email: str | None
    customer_city: str | None
    customer_country: str | None
    customer_lifetime_orders: float | None
    customer_lifetime_spend: float | None
    rfm_group: str | None
    predicted_spend_tier: str | None
    customer_cohort_month: date | None
    days_since_last_order: float | None


class CustomerJourneyResponse(BaseModel):
    rows: list[CustomerJourneyOrderRow]
    total: int
    rfm_counts: dict[str, int]


@cached_analytics(until_nightly=True)
async def _customer_journey_counts(
    session: AsyncSession, where_sql: str, params: dict[str, object],
) -> tuple[int, dict[str, int]]:
    """Total and per-group counts for one filter set.

    Cached apart from the page: they do not depend on sort, limit or
    offset, so "load more" and a re-sort reuse them instead of running
    both whole-table counts again for every page.
    """
    total = (
        await session.execute(text(f"SELECT COUNT(*) {_JOURNEY_JOIN} {where_sql}"), params)
    ).scalar_one()
    rfm_result = await session.execute(
        text(f"SELECT COALESCE(ca.rfm_group, 'Unknown'), COUNT(*) {_JOURNEY_JOIN} {where_sql} GROUP BY 1"), params
    )
    return total, {row[0]: row[1] for row in rfm_result}


@router.get("/customer-journey", response_model=CustomerJourneyResponse)
@cached_analytics(until_nightly=True)
async def get_customer_journey(
    session: SessionDep,
    rfm_group: str | None = Query(default=None),
    tier: str | None = Query(default=None, description="Ad-match tier, same values as Last Click UTM."),
    only_matched: bool = Query(default=False, description="Only orders that resolved to a specific ad."),
    only_with_customer: bool = Query(default=False, description="Only orders that joined to a known customer."),
    search: str | None = Query(default=None, description="Matches order name, customer name, or email."),
    sort: Literal["created_at", "total_price", "customer_lifetime_spend"] = Query(default="created_at"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> CustomerJourneyResponse:
    where_clauses = []
    params: dict[str, object] = {}
    if rfm_group:
        where_clauses.append("ca.rfm_group = :rfm_group")
        params["rfm_group"] = rfm_group
    if tier:
        where_clauses.append("soa.tier = :tier")
        params["tier"] = tier
    if only_matched:
        where_clauses.append("soa.matched_ad_id IS NOT NULL")
    if only_with_customer:
        where_clauses.append("soa.customer_id IS NOT NULL AND ca.customer_id IS NOT NULL")
    if search:
        where_clauses.append("(soa.name ILIKE :search OR ca.customer_email ILIKE :search OR ca.customer_name ILIKE :search)")
        params["search"] = f"%{search}%"
    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    sort_column = {"created_at": "soa.created_at", "total_price": "soa.total_price", "customer_lifetime_spend": "ca.total_amount_spent"}[sort]

    rows_result = await session.execute(
        text(
            f"SELECT {_JOURNEY_ORDER_COLUMNS} {_JOURNEY_JOIN} {where_sql} "
            f"ORDER BY {sort_column} DESC NULLS LAST LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": limit, "offset": offset},
    )
    rows = [CustomerJourneyOrderRow(**dict(r._mapping)) for r in rows_result]

    total, rfm_counts = await _customer_journey_counts(
        session=session, where_sql=where_sql, params=params)
    return CustomerJourneyResponse(rows=rows, total=total, rfm_counts=rfm_counts)


class CustomerJourneyDetailOrderRow(BaseModel):
    order_id: str
    name: str | None
    total_price: float | None
    created_at: datetime | None
    tier: str | None
    matched_ad_id: str | None
    matched_ad_name: str | None
    matched_campaign_name: str | None


class CustomerJourneyDetailResponse(BaseModel):
    customer_id: str
    customer_name: str | None
    email: str | None
    lifetime_orders: float | None
    lifetime_spend: float | None
    rfm_group: str | None
    predicted_spend_tier: str | None
    first_order_date: date | None
    last_order_date: date | None
    orders: list[CustomerJourneyDetailOrderRow]
    ads_touched: list[str]


@router.get("/customer-journey/{customer_id}", response_model=CustomerJourneyDetailResponse)
async def get_customer_journey_detail(session: SessionDep, customer_id: str) -> CustomerJourneyDetailResponse:
    """`customer_id` is the bare numeric id as shopify_customer_analytics
    stores it (what the list endpoint above returns/links) -- matched
    against shopify_order_attribution's full-GID customer_id the same
    prefix-stripped way the list query does."""
    profile_result = await session.execute(
        text(
            "SELECT customer_id, customer_name, customer_email AS email, "
            "total_number_of_orders AS lifetime_orders, total_amount_spent AS lifetime_spend, "
            "rfm_group, predicted_spend_tier, first_order_date, last_order_date "
            "FROM shopify_customer_analytics WHERE customer_id = :customer_id"
        ),
        {"customer_id": customer_id},
    )
    profile = profile_result.mappings().first()
    if profile is None:
        raise HTTPException(status_code=404, detail=f"No customer found with id '{customer_id}'.")

    orders_result = await session.execute(
        text(
            "SELECT order_id, name, total_price, created_at, tier, matched_ad_id, matched_ad_name, matched_campaign_name "
            "FROM shopify_order_attribution WHERE split_part(customer_id, '/', 5) = :customer_id ORDER BY created_at DESC"
        ),
        {"customer_id": customer_id},
    )
    orders = [CustomerJourneyDetailOrderRow(**dict(r._mapping)) for r in orders_result]
    ads_touched = sorted({o.matched_ad_name for o in orders if o.matched_ad_name})

    return CustomerJourneyDetailResponse(**dict(profile), orders=orders, ads_touched=ads_touched)


# ----------------------------------------------------------------------
# Landing Page Analysis -- backed by landing_page_analysis_30d (page grain)
# and landing_page_ad_breakdown_30d (page x ad grain), ported from the
# legacy Meta_ads_data Postgres functions of the same name.
# ----------------------------------------------------------------------

_LANDING_PAGE_SORT_COLUMNS = {
    "ga4_sessions":              "ga4_sessions",
    "ga4_purchases":             "ga4_purchases",
    "ga4_pdp_views":             "ga4_pdp_views",
    "ga4_add_to_carts":          "ga4_add_to_carts",
    "ga4_checkouts":             "ga4_checkouts",
    "ga4_bounce_rate":           "ga4_bounce_rate",
    "shopify_sessions":          "shopify_sessions",
    "shopify_atc_rate":          "shopify_atc_rate",
    "shopify_bounce_rate":       "shopify_bounce_rate",
    "sessions_delta":            "sessions_delta",
    "sessions_delta_pct":        "sessions_delta_pct",
    "bounce_rate_delta":         "bounce_rate_delta",
    "conversion_rate":           "conversion_rate",
    "pdp_to_atc_rate":           "pdp_to_atc_rate",
    "pdp_to_checkout_rate":      "pdp_to_checkout_rate",
    "atc_to_checkout_rate":      "atc_to_checkout_rate",
    "checkout_to_purchase_rate": "checkout_to_purchase_rate",
    "pdp_to_purchase_rate":      "pdp_to_purchase_rate",
    "last_click_orders":         "last_click_orders",
    "last_click_revenue":        "last_click_revenue",
    "last_click_aov":            "last_click_aov",
    "last_click_rev_per_session": "last_click_rev_per_session",
}

#: Page-type buckets, as predicates over the joined landing_page_path.
#:
#: Anchored regexes rather than LIKE '/collections%': the bare section
#: index pages (/collections, /products) are real rows with real
#: sessions and belong in their bucket, but a prefix wildcard would
#: also swallow an unrelated /collections-sale. '(/|$)' takes the
#: section page and everything under it, and nothing else.
#:
#: Shopify and GA4 agree on this shape -- both sources' top segments
#: are collections, products, '/', pages, then a long tail of
#: apps/account/cart/search/checkouts/blogs/policies -- so one set of
#: predicates classifies rows from either side of the FULL OUTER JOIN.
_LANDING_PAGE_TYPE_SQL: dict[str, str] = {
    "collections": "landing_page_path ~ '^/collections(/|$)'",
    "products":    "landing_page_path ~ '^/products(/|$)'",
    "home":        "landing_page_path IN ('/', '')",
    "pages":       "landing_page_path ~ '^/pages(/|$)'",
}

#: Everything the named buckets do not claim: cart, account, search,
#: checkouts, blogs, policies, app proxies, and GA4's '(not set)'.
#:
#: COALESCE(..., TRUE) is load-bearing. landing_page_path is
#: COALESCE(ga.path, sh.path) and can still be NULL if a source stored
#: a NULL path; NOT (NULL) is NULL, which a WHERE drops. A row whose
#: page is unknown is not a collection or a product, so "other" is
#: where it belongs -- silently vanishing from every bucket would make
#: the four filtered counts fail to add up to the unfiltered one.
_LANDING_PAGE_TYPE_OTHER_SQL = (
    "COALESCE(NOT (" + " OR ".join(_LANDING_PAGE_TYPE_SQL.values()) + "), TRUE)"
)


# ----------------------------------------------------------------------
# Landing page gender
# ----------------------------------------------------------------------
#: THE TRAP: "women" CONTAINS "men". A substring match files every
#: women's page under men -- /collections/women-airy-linen-short-kurta
#: would be a men's page. Both patterns therefore demand a token
#: boundary: the word starts at the path start or after a `-` or `/`,
#: and ends at a `-` or `/` or the path end. Measured over all 190,096
#: distinct paths, the two patterns overlap on ZERO of them.
#:
#: `wo-?mens?` and `mens?` also take the plural and the hyphenated
#: "wo-men" spelling, both of which occur in the catalogue's slugs.
_LANDING_PAGE_GENDER_SLUG: dict[str, str] = {
    "women": r"landing_page_path ~ '(^|[-/])wo-?mens?([-/]|$)'",
    "men":   r"landing_page_path ~ '(^|[-/])mens?([-/]|$)'",
}


def _landing_page_gender_tag_sql(tag: str) -> str:
    """Shopify's own `men` / `women` product tags, for product pages.

    The slug alone leaves half the catalogue's traffic uncategorised,
    because a collection like /collections/viscose-palazzo-pants names
    the garment and not who wears it. Tags recover the product pages:
    measured 2026-10-16 over the trailing 30 days, they move 153,466
    sessions out of "other", taking it from 50.6% of traffic to 42.6%.

    An IN-subquery rather than a join, so the row shape of the
    surrounding SELECT is untouched -- Postgres hashes it once rather
    than running it per row. The lookup reads 6,114 blocks against the
    ~55,000 the endpoint already reads, so it is noise in the total.

    Tags are matched exactly or as the head of a compound ("men",
    "men topwear"), never as a substring: a bare LIKE '%men%' would
    bring back every "women ..." tag and reintroduce the trap above.
    """
    # COALESCE(..., FALSE) is load-bearing, and its absence was a bug.
    # `substring()` is NULL on every non-product page, and NULL IN
    # (subquery) is NULL, not FALSE. That made the women expression NULL
    # for a men's COLLECTION page, so `NOT (women) AND (men)` was NULL
    # and the row fell out of men -- while "other" correctly rejected
    # it, leaving it in no bucket at all. Measured before the fix: the
    # three buckets returned 2,800 of 2,872 pages and 1.27M of 1.79M
    # sessions. A three-valued predicate must be collapsed to two before
    # it can be negated.
    return (
        "COALESCE(substring(landing_page_path from '^/products/([^/?#]+)') IN ("
        " SELECT p.handle FROM ("
        "  SELECT DISTINCT ON (source_id) raw_payload->>'handle' AS handle,"
        "         raw_payload->'tags' AS tags"
        "  FROM public.raw_dump_shopify WHERE object_type = 'products'"
        "  ORDER BY source_id, extracted_at DESC"
        " ) p, LATERAL jsonb_array_elements_text(p.tags) AS t"
        f" WHERE p.handle IS NOT NULL"
        f"   AND (lower(t) = '{tag}' OR lower(t) LIKE '{tag} %')), FALSE)"
    )


_LANDING_PAGE_WOMEN_SQL = (
    f"({_LANDING_PAGE_GENDER_SLUG['women']}"
    f" OR {_landing_page_gender_tag_sql('women')})"
)
_LANDING_PAGE_MEN_SQL = (
    f"({_LANDING_PAGE_GENDER_SLUG['men']}"
    f" OR {_landing_page_gender_tag_sql('men')})"
)

#: The three buckets PARTITION the pages, like the page_type ones do:
#: every row lands in exactly one, so the three filtered counts add up
#: to the unfiltered total and a reader can trust the split.
#:
#: Women wins a tie. Eight products carry both tags (bundles and
#: pick-any sets), and a page cannot be in two buckets without breaking
#: the partition; the women's catalogue is the larger of the two, so a
#: both-tagged page is likelier to be read as women's.
_LANDING_PAGE_GENDER_SQL: dict[str, str] = {
    "women": _LANDING_PAGE_WOMEN_SQL,
    "men": f"(NOT {_LANDING_PAGE_WOMEN_SQL} AND {_LANDING_PAGE_MEN_SQL})",
}

#: Everything neither bucket claims: the home page, and the collections
#: whose slug names a garment rather than who wears it. COALESCE(...,
#: TRUE) for the same reason the page_type version has it -- a NULL
#: path is not men's and not women's, so "other" is where it belongs
#: rather than vanishing from all three.
_LANDING_PAGE_GENDER_OTHER_SQL = (
    f"COALESCE(NOT ({_LANDING_PAGE_WOMEN_SQL} OR {_LANDING_PAGE_MEN_SQL}), TRUE)"
)


class LandingPageRow(BaseModel):
    """One landing page, with metrics from BOTH sources side by side.

    The two are deliberately not merged into single columns. They
    disagree substantially on the same page -- GA4 reported 223,593
    sessions for /collections/men-cotton-pant in July where Shopify's
    own count differs -- because they define a session and a landing
    page differently. Presenting one blended number would hide that;
    presenting both, labelled, lets a reader see it.

    Shopify supplies the top of the funnel, where it is reliable. GA4
    supplies the tail, where Shopify is not: its checkout and purchase
    counts read about 10x low on this store because GoKwik owns the
    checkout and Shopify never observes the completion.

    Rates are computed from SUMMED COMPONENTS over the requested window
    (cart-addition sessions / sessions), never by averaging the stored
    daily rates -- an unweighted mean of per-day rates lets a day with
    three sessions count as much as a day with thirty thousand.
    """
    landing_page_path: str
    #: Shopify
    shopify_sessions: int | None
    #: Session COUNTS, carried alongside the rates so the summary band
    #: can draw a Shopify funnel without multiplying a two-decimal rate
    #: back up by the session count.
    #:
    #: shopify_checkout_sessions undercounts by roughly 10x -- GoKwik
    #: owns the checkout, so Shopify never sees the completion. The
    #: table's checkout and purchase columns are GA4's for that reason;
    #: this is here only so Shopify's funnel has a third step, and the
    #: UI says what it is.
    shopify_atc_sessions: int | None
    shopify_checkout_sessions: int | None
    shopify_atc_rate: float | None
    shopify_bounce_rate: float | None
    #: GA4 counts
    ga4_sessions: int | None
    ga4_pdp_views: int | None
    ga4_add_to_carts: int | None
    ga4_checkouts: int | None
    ga4_purchases: int | None
    ga4_bounce_rate: float | None
    #: How far apart the two sources are on the metrics they BOTH
    #: measure. NULL whenever either side is missing: a page only one
    #: source ever saw has no disagreement to report, and rendering a
    #: delta against an absent number would invent one.
    #:
    #: sessions_delta is GA4 minus Shopify, so a negative figure means
    #: GA4 recorded fewer -- the usual direction, since client-side
    #: tracking loses sessions that Shopify's server-side count keeps.
    sessions_delta: int | None
    sessions_delta_pct: float | None
    #: In percentage POINTS, not percent. It is the difference between
    #: two rates, and calling it a percentage would invite reading a
    #: 10-point gap as a 10% relative change, which it is not.
    bounce_rate_delta: float | None
    #: Funnel ratios, derived in SQL from the sums above. Not stored:
    #: each depends on the requested window, so a persisted value would
    #: be correct for exactly one date range.
    conversion_rate: float | None
    pdp_to_atc_rate: float | None
    pdp_to_checkout_rate: float | None
    atc_to_checkout_rate: float | None
    checkout_to_purchase_rate: float | None
    pdp_to_purchase_rate: float | None
    #: Last-click orders and revenue credited to this page, from
    #: `ga4_order_attribution` (see `_LP_LAST_CLICK_SQL` for why GA4 and
    #: not Shopify's own journey summary, and why the rupees are still
    #: Shopify's). Narrowed by the `source` filter when one is given, so
    #: these two move with it while every other column on the row stays
    #: whole-traffic -- the source filter asks "which traffic bought",
    #: not "which traffic visited".
    #:
    #: NULL means GA4 attributed no order in this window to this page,
    #: which with 74% order coverage is not the same claim as zero.
    last_click_orders: int | None
    last_click_revenue: float | None
    last_click_aov: float | None
    last_click_rev_per_session: float | None


#: The funnel figures, summed over EVERY page the filters match --
#: not over the page of rows being returned.
#:
#: The summary band used to add up whatever 50 rows the client happened
#: to hold, so it answered "where does the funnel leak across the rows
#: on screen", which is a different and much less useful question than
#: the one it appeared to answer. Loading more rows moved every figure.
#:
#: Carried on the response rather than fetched separately: these are
#: window aggregates on the statement that already runs, evaluated
#: before LIMIT, so they cost no extra query and no extra round trip --
#: the same trick `_total` uses.
class LandingPageTotals(BaseModel):
    #: Pages the filters match. Equals `total`; repeated here so the
    #: band can state its own basis without reaching outside itself.
    pages: int
    ga4_sessions: int
    ga4_pdp_views: int
    ga4_add_to_carts: int
    ga4_checkouts: int
    ga4_purchases: int
    shopify_sessions: int
    shopify_atc_sessions: int
    shopify_checkout_sessions: int
    #: Last click, narrowed by `source` exactly as the row columns are.
    last_click_orders: int
    last_click_revenue: float


#: The columns the totals sum, as (response field, SQL column). One
#: list, so adding a figure to the band cannot leave the SELECT and the
#: model disagreeing about what was asked for.
_LANDING_PAGE_TOTAL_COLUMNS = (
    "ga4_sessions", "ga4_pdp_views", "ga4_add_to_carts", "ga4_checkouts",
    "ga4_purchases", "shopify_sessions", "shopify_atc_sessions",
    "shopify_checkout_sessions", "last_click_orders", "last_click_revenue",
)


class LandingPageResponse(BaseModel):
    rows: list[LandingPageRow]
    total: int
    totals: LandingPageTotals
    #: Echoed back so the client can show what the figures were narrowed
    #: to without having to trust its own request state.
    source: str | None = None
    #: Every channel this filter accepts, in the order the rest of the
    #: app lists them. Sent with the rows so the control cannot drift
    #: from the classifier.
    sources: list[str] = []


#: FULL OUTER JOIN, not INNER: a page that only one source saw still
#: has to appear. The two disagree about which pages exist at all --
#: GA4 records a landing page for sessions Shopify's own analytics
#: never attributed, and vice versa -- and dropping those rows would
#: quietly shorten the list of pages the section is meant to cover.
#: `ga4_order_attribution.last_landing` is a full URL with its query
#: string (`https://saadaa.in/collections/x?utm_source=META&...`), while
#: every landing-page table here keys on the bare path GA4's own
#: `landingPage` dimension yields (`/collections/x`). This is the
#: bridge: drop scheme and host, drop everything from `?` or `#`, then
#: apply the same trailing-slash rule as
#: `app.services.gold.landing_page.normalize_session_path` -- bare root
#: stays "/", anything else loses its trailing slash.
#:
#: Measured over the 28,467 GA4-attributed orders in the 30 days to
#: 2026-10-15: every one normalises to a path, and 97.1% of them land on
#: a path that already exists in both landing-page tables.
_LP_LAST_CLICK_PATH_SQL = """
  CASE
    WHEN regexp_replace(regexp_replace(g.last_landing, '^https?://[^/]*', ''),
                        '[?#].*$', '') IN ('', '/')
      THEN '/'
    ELSE regexp_replace(
           regexp_replace(regexp_replace(g.last_landing, '^https?://[^/]*', ''),
                          '[?#].*$', ''),
           '/+$', '')
  END"""

#: Last-click orders and revenue per landing page.
#:
#: WHY GA4 AND NOT SHOPIFY. Shopify's own `customerJourneySummary` --
#: the only place Shopify records which page a buyer landed on -- is
#: populated for 4.0% of orders on this store (1,528 of 38,464 in the
#: 30 days to 2026-10-15; the rest carry `lastVisit: null`). GoKwik owns
#: the checkout, so Shopify never observes the session. GA4 sees 74.0%
#: of orders and 83.2% of revenue, and is the only workable source --
#: the same conclusion `scripts/fetch_ga4_order_attribution.py` reached.
#:
#: WHY SHOPIFY'S RUPEES ANYWAY. `transaction_id` IS `shopify_orders.name`
#: and joins for 95.7% of these rows, so the money is Shopify's
#: `total_price` -- the same figure every other revenue column on this
#: dashboard reports -- and only the 4.3% that cannot be joined fall
#: back to GA4's own `revenue`. The PAGE is GA4's; the MONEY is
#: Shopify's wherever Shopify has it.
#:
#: `utm_source` is likewise Shopify's where the order joined, because
#: that is the column the Last Click UTM section classifies and a user
#: reading both should not meet two different answers. The alias is
#: literally `utm_source` so `_channel_sql_predicate()` -- the one
#: ordered rule set behind every channel filter in this file -- applies
#: here unchanged.
_LP_LAST_CLICK_SQL = f"""
  SELECT path, COUNT(*)::bigint AS orders, SUM(revenue) AS revenue
    FROM (
      SELECT {_LP_LAST_CLICK_PATH_SQL} AS path,
             COALESCE(s.total_price, g.revenue)   AS revenue,
             -- Shopify's UTM alone now. GA4's last_source was the
             -- fallback for the 4.3% that do not join; it has been
             -- dropped from the database, because the last click is
             -- ours and GA4 is never a second opinion on it. Those
             -- rows classify as unsourced rather than by GA4's answer.
             s.utm_source                          AS utm_source,
             -- The Organic (IG) rule reads utm_content as well as
             -- utm_source, so the subquery has to expose it or the
             -- predicate fails to compile -- which it did, with
             -- `column "utm_content" does not exist`, the first time
             -- any channel was selected. GA4 carries no equivalent
             -- field, so this is Shopify's alone: the rule can only
             -- fire for the 95.7% of orders that joined, and an
             -- unjoined bio-link order classifies on its source.
             s.utm_content                        AS utm_content
        FROM public.ga4_order_attribution g
        LEFT JOIN public.shopify_order_attribution s ON s.name = g.transaction_id
       WHERE g.order_at >= :from_date
         AND g.order_at < (CAST(:to_date AS date) + 1)
    ) o
   WHERE {{source_predicate}}
   GROUP BY path"""

_LANDING_PAGE_SQL = """
WITH sh AS (
  SELECT landing_page_path AS path,
         SUM(sessions)::bigint                     AS sessions,
         SUM(sessions_with_cart_additions)::bigint AS atc,
         -- Shopify's own checkout count. It reads about 10x low on this
         -- store because GoKwik owns the checkout and Shopify never
         -- observes the completion, which is exactly why the table's
         -- checkout and purchase COLUMNS are GA4's. It is carried here
         -- anyway because the summary band's Shopify funnel needs a
         -- third step, and a step that is honestly labelled as
         -- undercounted is more use than no step at all.
         SUM(sessions_that_reached_checkout)::bigint AS checkouts,
         SUM(bounces)::bigint                      AS bounces
    FROM public.landing_page_sessions_daily
   WHERE session_date BETWEEN :from_date AND :to_date
   GROUP BY 1
), ga AS (
  SELECT landing_page AS path,
         SUM(sessions)::bigint     AS sessions,
         SUM(pdp_views)::bigint    AS pdp_views,
         SUM(add_to_carts)::bigint AS add_to_carts,
         SUM(checkouts)::bigint    AS checkouts,
         SUM(purchases)::bigint    AS purchases,
         -- bounce_rate is a RATE, stored per day x page x channel, so it
         -- cannot be summed. Weighting by sessions recovers the true
         -- overall figure EXACTLY rather than approximately: each row's
         -- rate is bounces/sessions, so rate * sessions = bounces, and
         -- SUM(bounces) / SUM(sessions) is the real rate. A plain AVG()
         -- would instead let a channel with nine sessions weigh as much
         -- as one with ninety thousand.
         SUM(bounce_rate * sessions) / NULLIF(SUM(sessions), 0) AS bounce_rate
    FROM public.ga4_daily_landing
   WHERE day BETWEEN :from_date AND :to_date
   GROUP BY 1
), lc AS (
{last_click_cte}
), joined AS (
  SELECT COALESCE(ga.path, sh.path)                            AS landing_page_path,
         sh.sessions                                           AS shopify_sessions,
         -- COUNTS, not only the rates below. The summary band draws a
         -- funnel from these, and reconstructing them by multiplying a
         -- rate rounded to two decimals back up by the session count
         -- would put the bars out by hundreds on a page with 350k
         -- sessions.
         sh.atc                                                AS shopify_atc_sessions,
         sh.checkouts                                          AS shopify_checkout_sessions,
         ROUND(100.0 * sh.atc     / NULLIF(sh.sessions, 0), 2) AS shopify_atc_rate,
         ROUND(100.0 * sh.bounces / NULLIF(sh.sessions, 0), 2) AS shopify_bounce_rate,
         ga.sessions                                           AS ga4_sessions,
         ga.pdp_views                                          AS ga4_pdp_views,
         ga.add_to_carts                                       AS ga4_add_to_carts,
         ga.checkouts                                          AS ga4_checkouts,
         ga.purchases                                          AS ga4_purchases,
         ROUND(100.0 * ga.bounce_rate, 2)                      AS ga4_bounce_rate,
         -- Source disagreement, on the two metrics both sources report.
         --
         -- Subtraction, so a row missing either side yields NULL and the
         -- column renders an em dash: there is no gap to state between a
         -- number and an absence.
         (ga.sessions - sh.sessions)                           AS sessions_delta,
         ROUND(100.0 * (ga.sessions - sh.sessions)
                     / NULLIF(sh.sessions, 0), 2)              AS sessions_delta_pct,
         -- Differenced BEFORE rounding, from the same expressions the
         -- two bounce columns round for display. Subtracting the two
         -- already-rounded values would let their rounding errors add,
         -- so the delta could disagree with the columns beside it by up
         -- to 0.01 -- small, but it would make the row look inconsistent.
         ROUND(100.0 * ga.bounce_rate
             - 100.0 * sh.bounces / NULLIF(sh.sessions, 0), 2) AS bounce_rate_delta,
         -- Funnel ratios, every one of them GA4-only.
         --
         -- Each is computed from SUMS over the window, never by
         -- averaging per-day ratios: an unweighted mean would let a day
         -- with three sessions count as much as one with thirty
         -- thousand. NULLIF makes a zero denominator yield NULL rather
         -- than an error or a misleading 0 -- "no PDP views, so the
         -- rate is undefined" is a different statement from "0%", and
         -- the column renders an em dash for it.
         --
         -- Deliberately NOT mixed across sources: conversion rate uses
         -- GA4 sessions, not Shopify's, because its numerator
         -- (purchases) is GA4's. The two count sessions differently,
         -- and dividing one source's numerator by the other's
         -- denominator produces a number that belongs to neither.
         ROUND(100.0 * ga.purchases    / NULLIF(ga.sessions, 0),     2) AS conversion_rate,
         ROUND(100.0 * ga.add_to_carts / NULLIF(ga.pdp_views, 0),    2) AS pdp_to_atc_rate,
         ROUND(100.0 * ga.checkouts    / NULLIF(ga.pdp_views, 0),    2) AS pdp_to_checkout_rate,
         ROUND(100.0 * ga.checkouts    / NULLIF(ga.add_to_carts, 0), 2) AS atc_to_checkout_rate,
         ROUND(100.0 * ga.purchases    / NULLIF(ga.checkouts, 0),    2) AS checkout_to_purchase_rate,
         ROUND(100.0 * ga.purchases    / NULLIF(ga.pdp_views, 0),    2) AS pdp_to_purchase_rate,
         -- Last click. LEFT-joined onto the session rows, never
         -- outer-joined into the page list: a page that took orders
         -- but recorded no sessions in the window is a tracking
         -- artefact (chiefly /account and /account/login, where the
         -- "landing" is a return visit), and letting it create a row
         -- would put pages in this table that the sessions half cannot
         -- describe at all.
         --
         -- NULL, not 0, when a page has no last-click orders: this
         -- table shows an em dash for an undefined figure, and with
         -- GA4 seeing 74% of orders "no orders observed" and "no
         -- orders" are genuinely different claims.
         lc.orders                                             AS last_click_orders,
         ROUND(lc.revenue, 2)                                  AS last_click_revenue,
         ROUND(lc.revenue / NULLIF(lc.orders, 0), 2)           AS last_click_aov,
         -- Revenue per GA4 session on the same page. GA4 on both sides
         -- for the reason the funnel ratios give: the last-click order
         -- is placed by a GA4-identified session, so Shopify's session
         -- count is the wrong denominator for it.
         ROUND(lc.revenue / NULLIF(ga.sessions, 0), 2)         AS last_click_rev_per_session
    FROM ga
         FULL OUTER JOIN sh ON sh.path = ga.path
         LEFT JOIN lc ON lc.path = COALESCE(ga.path, sh.path)
)
SELECT * FROM joined
"""


@router.get("/landing-pages", response_model=LandingPageResponse)
@cached_analytics(until_nightly=True)
async def get_landing_pages(
    session: SessionDep,
    search: str | None = Query(default=None, description="Matches landing_page_path, case-insensitive substring."),
    page_type: str | None = Query(
        default=None,
        description="Restrict to one section: " + ", ".join(_LANDING_PAGE_TYPE_SQL) + ", other. Omit for all pages.",
    ),
    gender: str | None = Query(
        default=None,
        description="Restrict to men, women, or other. Read from the page "
                    "slug, and for product pages from Shopify's own product "
                    "tags. `other` is every page neither claims -- chiefly "
                    "the home page and collections named after the garment "
                    "rather than who wears it. The three partition the set, "
                    "so their counts add up to the unfiltered total.",
    ),
    sort: str = Query(default="ga4_sessions", description="One of " + ", ".join(_LANDING_PAGE_SORT_COLUMNS)),
    source: str | None = Query(
        default=None,
        description=(
            "Narrow the last-click order and revenue columns to one channel: "
            + ", ".join(_CHANNEL_ORDER)
            + ". Omit for combined (every source)."
        ),
    ),
    from_date: date | None = Query(default=None, description="Start of the window (defaults to 30 days back)."),
    to_date: date | None = Query(default=None, description="End of the window (defaults to today)."),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> LandingPageResponse:
    if sort not in _LANDING_PAGE_SORT_COLUMNS:
        raise HTTPException(400, f"sort must be one of {sorted(_LANDING_PAGE_SORT_COLUMNS)}")
    sort_column = _LANDING_PAGE_SORT_COLUMNS[sort]
    to_d = to_date or date.today()
    from_d = from_date or (to_d - timedelta(days=29))
    params: dict[str, object] = {"from_date": from_d, "to_date": to_d}

    # The channel filter narrows the last-click CTE and nothing else, so
    # it is built into the statement rather than applied as a WHERE over
    # the joined result: filtering afterwards would have to either drop
    # pages that took no orders from that source -- which is exactly the
    # finding a reader is looking for -- or leave their session columns
    # standing beside last-click figures belonging to a different
    # population. Narrowing the CTE leaves every page in place with its
    # last-click columns reading the em dash.
    #
    # The predicate itself comes from `_channel_sql_predicate`, the same
    # ordered rule set the channel tiles and the Last Click UTM row
    # filter use. Reimplementing it here is how two parts of one app
    # come to disagree about what "Meta" means.
    if source and source not in _CHANNEL_ORDER:
        raise HTTPException(400, f"source must be one of {list(_CHANNEL_ORDER)}")
    if source:
        source_predicate, channel_params = _channel_sql_predicate(source)
        params.update(channel_params)
    else:
        source_predicate = "TRUE"
    last_click_cte = _LP_LAST_CLICK_SQL.format(source_predicate=source_predicate)
    statement_sql = _LANDING_PAGE_SQL.format(last_click_cte=last_click_cte)

    # Filtered in SQL, not in the client. The response is paginated and
    # carries a total, and both have to describe the filtered set: a
    # client-side filter would hide rows out of a 50-row page while the
    # count still claimed every page, and sorting by sessions would rank
    # within whatever happened to be fetched rather than within the
    # section being looked at.
    where_clauses: list[str] = []
    if search:
        where_clauses.append("landing_page_path ILIKE :search")
        params["search"] = f"%{search}%"
    if page_type:
        if page_type == "other":
            where_clauses.append(_LANDING_PAGE_TYPE_OTHER_SQL)
        elif page_type in _LANDING_PAGE_TYPE_SQL:
            where_clauses.append(_LANDING_PAGE_TYPE_SQL[page_type])
        else:
            raise HTTPException(
                400, f"page_type must be one of {sorted(_LANDING_PAGE_TYPE_SQL) + ['other']}")
    if gender:
        if gender == "other":
            where_clauses.append(_LANDING_PAGE_GENDER_OTHER_SQL)
        elif gender in _LANDING_PAGE_GENDER_SQL:
            where_clauses.append(_LANDING_PAGE_GENDER_SQL[gender])
        else:
            raise HTTPException(
                400, f"gender must be one of {sorted(_LANDING_PAGE_GENDER_SQL) + ['other']}")
    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    # ONE statement, not two. The previous form ran the whole FULL OUTER
    # JOIN twice -- once for the page of rows, once for COUNT(*) -- which
    # cost two full aggregations AND two network round trips.
    #
    # The round trips are what actually hurt: the aggregation itself
    # measures ~60ms warm, while a bare "SELECT 1" to this database
    # measures ~500ms from a developer machine. Halving the statements
    # halves the dominant cost, and on an API colocated with the database
    # it still halves the work.
    #
    # COUNT(*) OVER () is evaluated across the whole filtered result
    # BEFORE LIMIT applies, so it is the same total the separate COUNT
    # returned -- the window sees every matching row, not just the 50
    # being sent back.
    # Window aggregates, evaluated across the whole filtered set BEFORE
    # LIMIT applies -- the same property that makes COUNT(*) OVER ()
    # the real total rather than the page's length. So the summary band
    # describes every page the filters match, at the cost of nothing:
    # no second statement, no second round trip, and on this database a
    # round trip is ~500ms against ~60ms of aggregation.
    #
    # COALESCE wraps the WINDOW, not the aggregate inside it: `OVER`
    # binds to the aggregate call, so `COALESCE(SUM(c), 0) OVER ()` is
    # a syntax error. It is needed because SUM skips NULLs and returns
    # NULL when every row is one -- a page only one source saw has
    # NULLs in the other's columns, and a filtered set of nothing but
    # those would otherwise fail the non-optional model field.
    total_selects = ", ".join(
        f"COALESCE(SUM({c}) OVER (), 0) AS _t_{c}" for c in _LANDING_PAGE_TOTAL_COLUMNS
    )
    rows_result = await session.execute(
        text(
            f"SELECT *, COUNT(*) OVER () AS _total, {total_selects} "
            f"FROM ({statement_sql}) t {where_sql} "
            f"ORDER BY {sort_column} DESC NULLS LAST LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": limit, "offset": offset},
    )
    mappings = [dict(r._mapping) for r in rows_result]
    # Popped, not just ignored: LandingPageRow would reject the extra keys.
    total = mappings[0]["_total"] if mappings else 0
    extra = {"_total", *(f"_t_{c}" for c in _LANDING_PAGE_TOTAL_COLUMNS)}
    rows = [LandingPageRow(**{k: v for k, v in m.items() if k not in extra}) for m in mappings]
    # An empty result has no row to read the windows off. Zeroes are
    # right here in a way they are not on a row: "no page matched these
    # filters" really is a total of nothing.
    first = mappings[0] if mappings else {}
    totals = LandingPageTotals(
        pages=total,
        **{c: (first.get(f"_t_{c}") or 0) for c in _LANDING_PAGE_TOTAL_COLUMNS},
    )

    return LandingPageResponse(
        rows=rows, total=total, totals=totals,
        source=source, sources=list(_CHANNEL_ORDER),
    )


class LandingPageAdRow(BaseModel):
    landing_page_path: str
    ad_id: str
    ad_name: str | None
    ad_status: str | None
    campaign_name: str | None
    adset_name: str | None
    account_name: str | None
    preview_link: str | None
    ad_link: str | None
    #: When the ad was created in Meta (from ad_lifecycle.ad_created_time,
    #: LEFT-joined). Exposed so the client can filter/sort by ad age -- the
    #: 30-day landing-page rollup itself has no cutoff by ad-creation date
    #: (an old ad that ran within the last 30d appears alongside a newly
    #: launched one), and product users typically want to isolate "ads
    #: launched in the last N days" when triaging a page's traffic.
    ad_created_date: date | None
    impressions: int | None
    spend: float | None
    conv_value: float | None
    purchases: int | None
    meta_roas: float | None
    shopify_orders: int | None
    shopify_sales: float | None
    shopify_roas: float | None
    roas_gap_pct: float | None
    page_sessions: int | None
    page_atc_rate: float | None
    page_bounce_rate: float | None
    page_cost_per_sess: float | None


class LandingPageAdBreakdownResponse(BaseModel):
    rows: list[LandingPageAdRow]
    total: int


_LP_AD_SORT_COLUMNS = {
    "spend": "b.spend",
    "shopify_sales": "b.shopify_sales",
    "shopify_roas": "b.shopify_roas",
    "meta_roas": "b.meta_roas",
    "impressions": "b.impressions",
    "ad_created_date": "al.ad_created_time",
}


@router.get("/landing-pages/{landing_page_path:path}/ads", response_model=LandingPageAdBreakdownResponse)
async def get_landing_page_ad_breakdown(
    session: SessionDep,
    landing_page_path: str,
    sort: Literal["spend", "shopify_sales", "shopify_roas", "meta_roas", "impressions", "ad_created_date"] = Query(default="spend"),
    ad_created_from: date | None = Query(default=None, description="Only ads created on/after this date."),
    ad_created_to: date | None = Query(default=None, description="Only ads created on/before this date (inclusive)."),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> LandingPageAdBreakdownResponse:
    path = landing_page_path if landing_page_path.startswith("/") else f"/{landing_page_path}"
    sort_column = _LP_AD_SORT_COLUMNS[sort]

    where_clauses = ["b.landing_page_path = :landing_page_path"]
    params: dict[str, object] = {"landing_page_path": path}
    if ad_created_from:
        where_clauses.append("al.ad_created_time::date >= :ad_created_from")
        params["ad_created_from"] = ad_created_from
    if ad_created_to:
        where_clauses.append("al.ad_created_time::date <= :ad_created_to")
        params["ad_created_to"] = ad_created_to
    where_sql = "WHERE " + " AND ".join(where_clauses)

    # LEFT JOIN ad_lifecycle for ad_created_time -- landing_page_ad_breakdown_30d
    # doesn't carry it. NULL is possible for ads that never made it into
    # ad_lifecycle (rare, but Silver flatten lags Bronze by a day or two),
    # so we LEFT-join instead of INNER-join to keep those rows.
    select_cols = (
        "b.landing_page_path, b.ad_id, b.ad_name, b.ad_status, b.campaign_name, b.adset_name, "
        "b.account_name, b.preview_link, b.ad_link, al.ad_created_time::date AS ad_created_date, "
        "b.impressions, b.spend, b.conv_value, b.purchases, b.meta_roas, b.shopify_orders, "
        "b.shopify_sales, b.shopify_roas, b.roas_gap_pct, b.page_sessions, b.page_atc_rate, "
        "b.page_bounce_rate, b.page_cost_per_sess"
    )
    rows_result = await session.execute(
        text(
            f"SELECT {select_cols} FROM landing_page_ad_breakdown_30d b "
            f"LEFT JOIN ad_lifecycle al ON al.ad_id = b.ad_id "
            f"{where_sql} ORDER BY {sort_column} DESC NULLS LAST LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": limit, "offset": offset},
    )
    rows = [LandingPageAdRow(**dict(r._mapping)) for r in rows_result]

    total = (
        await session.execute(
            text(
                f"SELECT COUNT(*) FROM landing_page_ad_breakdown_30d b "
                f"LEFT JOIN ad_lifecycle al ON al.ad_id = b.ad_id {where_sql}"
            ),
            params,
        )
    ).scalar_one()

    return LandingPageAdBreakdownResponse(rows=rows, total=total)


# ----------------------------------------------------------------------
# Shopify Explorer -- ad-hoc metric x dimension pivot over the Shopify
# Silver tables, so a user can pick what they want to see (e.g. "sessions
# by landing_page_path and utm_source" or "gross_profit by day and
# new_or_returning_customer") instead of only reading fixed pre-built
# tables. Each "dataset" below is one Silver table with an EXPLICIT
# allowlist of which columns can be a dimension/metric and how a metric
# aggregates -- same reasoning as this module's other endpoints (see the
# module docstring): a generic "GROUP BY whatever column names the client
# sends" endpoint would need to defend against SQL injection on
# identifiers, not just values, so the allowlist is the whole defense,
# not a formality. Resolving a request against that allowlist (which
# columns exist, what SQL expression/aggregate they map to) is real
# branching logic -> done in Python (_resolve_query), not embedded in a
# dynamically-built SQL string beyond the final parameterized SELECT.
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class _Dimension:
    label: str
    expr: str  # a column name or a safe cast expression, e.g. "created_at::date" -- always server-defined, never client text


@dataclass(frozen=True)
class _Metric:
    label: str
    agg: Literal["sum", "count"]
    expr: str | None = None  # column name to aggregate; None means COUNT(*)


@dataclass(frozen=True)
class _Dataset:
    label: str
    table: str
    dimensions: dict[str, _Dimension]
    metrics: dict[str, _Metric]


_DATASETS: dict[str, _Dataset] = {
    "sessions": _Dataset(
        label="Sessions (shopify_sessions)",
        table="shopify_sessions",
        dimensions={
            "day": _Dimension("Day", "day"),
            "landing_page_path": _Dimension("Landing page", "landing_page_path"),
            "landing_page_type": _Dimension("Landing page type", "landing_page_type"),
            "referrer_source": _Dimension("Referrer source", "referrer_source"),
            "utm_source": _Dimension("UTM source", "utm_source"),
            "utm_campaign": _Dimension("UTM campaign", "utm_campaign"),
            "utm_medium": _Dimension("UTM medium", "utm_medium"),
        },
        metrics={
            "sessions": _Metric("Sessions", "sum", "sessions"),
            "pageviews": _Metric("Pageviews", "sum", "pageviews"),
            "online_store_visitors": _Metric("Visitors", "sum", "online_store_visitors"),
            "bounces": _Metric("Bounces", "sum", "bounces"),
            "sessions_with_cart_additions": _Metric("Sessions w/ cart add", "sum", "sessions_with_cart_additions"),
            "sessions_that_reached_checkout": _Metric("Sessions reached checkout", "sum", "sessions_that_reached_checkout"),
            "sessions_that_completed_checkout": _Metric("Sessions completed checkout", "sum", "sessions_that_completed_checkout"),
        },
    ),
    "sales": _Dataset(
        label="Sales (shopify_sales)",
        table="shopify_sales",
        dimensions={
            "day": _Dimension("Day", "day"),
            "new_or_returning_customer": _Dimension("New/returning customer", "new_or_returning_customer"),
            # is_pos_sale dropped: it left the fetch grain (it split every
            # order into a valued row and a zero row), so it is NULL now.
            "sales_channel": _Dimension("Sales channel", "sales_channel"),
        },
        metrics={
            "orders": _Metric("Orders", "sum", "orders"),
            "gross_sales": _Metric("Gross sales", "sum", "gross_sales"),
            "net_sales": _Metric("Net sales", "sum", "net_sales"),
            "total_sales": _Metric("Total sales", "sum", "total_sales"),
            "discounts": _Metric("Discounts", "sum", "discounts"),
            "shipping_charges": _Metric("Shipping charges", "sum", "shipping_charges"),
            "taxes": _Metric("Taxes", "sum", "taxes"),
            "cost_of_goods_sold": _Metric("Cost of goods sold", "sum", "cost_of_goods_sold"),
            "gross_profit": _Metric("Gross profit", "sum", "gross_profit"),
            "quantity_ordered": _Metric("Quantity ordered", "sum", "quantity_ordered"),
        },
    ),
    "orders": _Dataset(
        label="Orders (shopify_orders)",
        table="shopify_orders",
        dimensions={
            "day": _Dimension("Day", "created_at::date"),
            "utm_source": _Dimension("UTM source", "utm_source"),
            "utm_campaign": _Dimension("UTM campaign", "utm_campaign"),
            "utm_medium": _Dimension("UTM medium", "utm_medium"),
            "financial_status": _Dimension("Financial status", "financial_status"),
            "fulfillment_status": _Dimension("Fulfillment status", "fulfillment_status"),
            "currency": _Dimension("Currency", "currency"),
        },
        metrics={
            "order_count": _Metric("Order count", "count"),
            "total_price": _Metric("Total price", "sum", "total_price"),
            "subtotal_price": _Metric("Subtotal price", "sum", "subtotal_price"),
        },
    ),
    "customer_analytics": _Dataset(
        label="Customer analytics (shopify_customer_analytics)",
        table="shopify_customer_analytics",
        dimensions={
            "customer_cohort_month": _Dimension("Cohort month", "customer_cohort_month"),
            "rfm_group": _Dimension("RFM group", "rfm_group"),
            "predicted_spend_tier": _Dimension("Predicted spend tier", "predicted_spend_tier"),
            "customer_country": _Dimension("Country", "customer_country"),
            "customer_region": _Dimension("Region", "customer_region"),
            "customer_account_status": _Dimension("Account status", "customer_account_status"),
        },
        metrics={
            "customer_count": _Metric("Customer count", "count"),
            "total_amount_spent": _Metric("Total amount spent", "sum", "total_amount_spent"),
            "total_number_of_orders": _Metric("Total number of orders", "sum", "total_number_of_orders"),
        },
    ),
    "discounts": _Dataset(
        label="Discounts (shopify_discounts)",
        table="shopify_discounts",
        dimensions={
            "day": _Dimension("Day", "day"),
            "discount_code": _Dimension("Discount code", "discount_code"),
            "discount_type": _Dimension("Discount type", "discount_type"),
            "discount_method": _Dimension("Discount method", "discount_method"),
            "discount_class": _Dimension("Discount class", "discount_class"),
        },
        metrics={
            "discounted_orders": _Metric("Discounted orders", "sum", "discounted_orders"),
            "applied_discounts": _Metric("Applied discounts", "sum", "applied_discounts"),
            "product_and_order_discounts": _Metric("Product/order discounts", "sum", "product_and_order_discounts"),
            "shipping_discounts": _Metric("Shipping discounts", "sum", "shipping_discounts"),
        },
    ),
    "inventory": _Dataset(
        label="Inventory (shopify_inventory)",
        table="shopify_inventory",
        dimensions={
            "day": _Dimension("Day", "day"),
            "product_title": _Dimension("Product", "product_title"),
            "product_type": _Dimension("Product type", "product_type"),
            "product_vendor": _Dimension("Vendor", "product_vendor"),
            "product_status": _Dimension("Product status", "product_status"),
        },
        metrics={
            "ending_inventory_units": _Metric("Ending inventory units", "sum", "ending_inventory_units"),
            "ending_inventory_value": _Metric("Ending inventory value", "sum", "ending_inventory_value"),
            "inventory_units_sold": _Metric("Units sold", "sum", "inventory_units_sold"),
            "starting_inventory_units": _Metric("Starting inventory units", "sum", "starting_inventory_units"),
        },
    ),
}


class ShopifyExplorerSchemaDataset(BaseModel):
    key: str
    label: str
    date_dimension: str | None
    dimensions: list[dict[str, str]]
    metrics: list[dict[str, str]]


class ShopifyExplorerSchemaResponse(BaseModel):
    datasets: list[ShopifyExplorerSchemaDataset]


@router.get("/shopify-explorer/schema", response_model=ShopifyExplorerSchemaResponse)
async def get_shopify_explorer_schema() -> ShopifyExplorerSchemaResponse:
    """Every selectable dataset/dimension/metric -- drives the picker UI so
    the frontend never hardcodes column names, only ever echoes back keys
    this endpoint handed out."""
    datasets = []
    for key, ds in _DATASETS.items():
        datasets.append(
            ShopifyExplorerSchemaDataset(
                key=key,
                label=ds.label,
                date_dimension="day" if "day" in ds.dimensions else None,
                dimensions=[{"key": k, "label": d.label} for k, d in ds.dimensions.items()],
                metrics=[{"key": k, "label": m.label} for k, m in ds.metrics.items()],
            )
        )
    return ShopifyExplorerSchemaResponse(datasets=datasets)


class ShopifyExplorerQueryRequest(BaseModel):
    dataset: str
    dimensions: list[str] = []
    metrics: list[str]
    date_from: date | None = None
    date_to: date | None = None
    limit: int = 200


class ShopifyExplorerQueryResponse(BaseModel):
    columns: list[str]
    rows: list[dict[str, Any]]


def _resolve_shopify_explorer_query(body: ShopifyExplorerQueryRequest) -> tuple[str, dict[str, Any]]:
    """All the branching lives here, not in the SQL: validate the dataset
    and every requested dimension/metric key against the allowlist, then
    assemble a SELECT built entirely from server-defined expressions
    (`_Dimension.expr` / `_Metric.expr`) -- client input only ever selects
    *which* of those pre-approved expressions to use, never supplies SQL
    text itself."""
    dataset = _DATASETS.get(body.dataset)
    if dataset is None:
        raise HTTPException(status_code=400, detail=f"Unknown dataset '{body.dataset}'. See /shopify-explorer/schema.")
    if not body.metrics:
        raise HTTPException(status_code=400, detail="At least one metric is required.")

    unknown_dims = [d for d in body.dimensions if d not in dataset.dimensions]
    if unknown_dims:
        raise HTTPException(status_code=400, detail=f"Unknown dimension(s) for dataset '{body.dataset}': {unknown_dims}")
    unknown_metrics = [m for m in body.metrics if m not in dataset.metrics]
    if unknown_metrics:
        raise HTTPException(status_code=400, detail=f"Unknown metric(s) for dataset '{body.dataset}': {unknown_metrics}")

    dim_select = [f"{dataset.dimensions[d].expr} AS {d}" for d in body.dimensions]
    metric_select = []
    for m in body.metrics:
        metric = dataset.metrics[m]
        if metric.agg == "count":
            metric_select.append(f"COUNT(*) AS {m}")
        else:
            metric_select.append(f"SUM({metric.expr}) AS {m}")

    where_clauses = []
    params: dict[str, Any] = {}
    date_dim = dataset.dimensions.get("day")
    if date_dim is not None and (body.date_from or body.date_to):
        if body.date_from:
            where_clauses.append(f"{date_dim.expr} >= :date_from")
            params["date_from"] = body.date_from
        if body.date_to:
            where_clauses.append(f"{date_dim.expr} <= :date_to")
            params["date_to"] = body.date_to
    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    group_by_sql = f"GROUP BY {', '.join(body.dimensions)}" if body.dimensions else ""
    order_by_sql = f"ORDER BY {body.metrics[0]} DESC NULLS LAST"

    sql = (
        f"SELECT {', '.join(dim_select + metric_select)} FROM {dataset.table} "
        f"{where_sql} {group_by_sql} {order_by_sql} LIMIT :limit"
    )
    params["limit"] = min(body.limit, 1000)
    return sql, params


@router.post("/shopify-explorer/query", response_model=ShopifyExplorerQueryResponse)
async def query_shopify_explorer(session: SessionDep, body: ShopifyExplorerQueryRequest) -> ShopifyExplorerQueryResponse:
    sql, params = _resolve_shopify_explorer_query(body)
    result = await session.execute(text(sql), params)
    columns = list(result.keys())
    rows = [dict(r._mapping) for r in result]
    return ShopifyExplorerQueryResponse(columns=columns, rows=rows)


# ----------------------------------------------------------------------
# Meta Explorer -- same ad-hoc pivot idea as Shopify Explorer, but over
# `ad_lifecycle` / `adset_insights` / `campaign_insights`. Those tables
# already carry the FULL Meta Insights registry per row (~169 fields --
# ad_lifecycle.py's own docstring: "EVERY raw metric from ad_insights...
# not a narrow curated subset"), so unlike Shopify Explorer's hand-written
# per-dataset allowlist, hand-typing ~95 usable (non-jsonb) columns per
# table here would just be re-transcribing what Postgres already knows.
# Instead the allowlist is built by INTROSPECTING information_schema at
# request time -- still exactly as safe (every dimension/metric key the
# client can send is one this endpoint itself read from the live schema
# moments earlier, same "server defines the universe of valid identifiers"
# guarantee as Shopify Explorer's hardcoded dict), just generated instead
# of transcribed. jsonb columns (actions[], action_values[], etc. -- the
# 102 raw per-action-type arrays) are excluded: they're not scalar, so
# "SUM" or "GROUP BY" on them isn't meaningful -- the useful numbers
# inside them (purchases, conv_value, roas, ncp_count, ...) are already
# extracted into ad_lifecycle's own numeric computed columns, which DO
# show up here.
#
# Known gap, flagged rather than faked: demographic (age/gender) and
# placement/device breakdown dimensions are NOT available -- this project
# has never fetched breakdown-split Insights data (every backfill so far
# used breakdowns=[[]]). That's a separate, materially larger fetch (each
# breakdown combo multiplies row count the same way high entity-count
# levels do -- see insights_flatten.py's own notes on this), not something
# this endpoint can surface from data that doesn't exist yet.
# `attribution_setting` / `anchor_event_attribution_setting` (the actual
# per-ad attribution CONFIGURATION, not a breakdown) ARE already fetched
# and appear below as ordinary dimensions.
# ----------------------------------------------------------------------

_META_DATASETS: dict[str, dict[str, str | None]] = {
    "ad_performance": {"label": "Ad performance (ad_lifecycle -- full ~195-column width)", "table": "ad_lifecycle", "date_column": None},
    "adset_insights": {"label": "Adset insights", "table": "adset_insights", "date_column": "date_start"},
    "campaign_insights": {"label": "Campaign insights", "table": "campaign_insights", "date_column": "date_start"},
}

#: column_name -> extra columns to exclude even though their type would
#: otherwise qualify (housekeeping timestamps, not something anyone wants
#: to group-by or sum).
_META_EXCLUDED_COLUMNS = {"extracted_at", "updated_at", "flattened_at", "lifecycle_refreshed_at"}

_DIMENSION_TYPES = {"text", "boolean", "date", "timestamp with time zone"}
_METRIC_TYPES = {"numeric", "integer", "bigint", "double precision", "real"}


def _humanize_column(name: str) -> str:
    overrides = {"roas": "ROAS", "ctr": "CTR", "cpc": "CPC", "cpm": "CPM", "cpp": "CPP", "ncp": "NCP", "ftewv": "FTEWV", "utm": "UTM", "id": "ID"}
    words = [overrides.get(w, w.capitalize()) for w in name.split("_")]
    return " ".join(words)


async def _introspect_meta_dataset(session: AsyncSession, table: str) -> tuple[dict[str, str], dict[str, str]]:
    result = await session.execute(
        text("SELECT column_name, data_type FROM information_schema.columns WHERE table_name = :t"), {"t": table}
    )
    dimensions: dict[str, str] = {}
    metrics: dict[str, str] = {}
    for column_name, data_type in result.all():
        if column_name in _META_EXCLUDED_COLUMNS:
            continue
        if data_type in _METRIC_TYPES:
            metrics[column_name] = _humanize_column(column_name)
        elif data_type in _DIMENSION_TYPES:
            dimensions[column_name] = _humanize_column(column_name)
    return dimensions, metrics


class MetaExplorerSchemaDataset(BaseModel):
    key: str
    label: str
    date_dimension: str | None
    dimensions: list[dict[str, str]]
    metrics: list[dict[str, str]]


class MetaExplorerSchemaResponse(BaseModel):
    datasets: list[MetaExplorerSchemaDataset]


@router.get("/meta-explorer/schema", response_model=MetaExplorerSchemaResponse)
async def get_meta_explorer_schema(session: SessionDep) -> MetaExplorerSchemaResponse:
    datasets = []
    for key, cfg in _META_DATASETS.items():
        dims, metrics = await _introspect_meta_dataset(session, cfg["table"])
        datasets.append(
            MetaExplorerSchemaDataset(
                key=key,
                label=cfg["label"],
                date_dimension=cfg["date_column"],
                dimensions=[{"key": k, "label": v} for k, v in sorted(dims.items())],
                metrics=[{"key": k, "label": v} for k, v in sorted(metrics.items())],
            )
        )
    return MetaExplorerSchemaResponse(datasets=datasets)


class MetaExplorerQueryRequest(BaseModel):
    dataset: str
    dimensions: list[str] = []
    metrics: list[str]
    date_from: date | None = None
    date_to: date | None = None
    limit: int = 200


class MetaExplorerQueryResponse(BaseModel):
    columns: list[str]
    rows: list[dict[str, Any]]


async def _resolve_meta_explorer_query(session: AsyncSession, body: MetaExplorerQueryRequest) -> tuple[str, dict[str, Any]]:
    cfg = _META_DATASETS.get(body.dataset)
    if cfg is None:
        raise HTTPException(status_code=400, detail=f"Unknown dataset '{body.dataset}'. See /meta-explorer/schema.")
    if not body.metrics:
        raise HTTPException(status_code=400, detail="At least one metric is required.")

    dims, metrics = await _introspect_meta_dataset(session, cfg["table"])

    unknown_dims = [d for d in body.dimensions if d not in dims]
    if unknown_dims:
        raise HTTPException(status_code=400, detail=f"Unknown dimension(s) for dataset '{body.dataset}': {unknown_dims}")
    unknown_metrics = [m for m in body.metrics if m not in metrics]
    if unknown_metrics:
        raise HTTPException(status_code=400, detail=f"Unknown metric(s) for dataset '{body.dataset}': {unknown_metrics}")

    dim_select = [f"{d} AS {d}" for d in body.dimensions]
    metric_select = [f"SUM({m}) AS {m}" for m in body.metrics]

    where_clauses = []
    params: dict[str, Any] = {}
    date_column = cfg["date_column"]
    if date_column and (body.date_from or body.date_to):
        if body.date_from:
            where_clauses.append(f"{date_column} >= :date_from")
            params["date_from"] = body.date_from
        if body.date_to:
            where_clauses.append(f"{date_column} <= :date_to")
            params["date_to"] = body.date_to
    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    group_by_sql = f"GROUP BY {', '.join(body.dimensions)}" if body.dimensions else ""
    order_by_sql = f"ORDER BY {body.metrics[0]} DESC NULLS LAST"

    sql = (
        f"SELECT {', '.join(dim_select + metric_select)} FROM {cfg['table']} "
        f"{where_sql} {group_by_sql} {order_by_sql} LIMIT :limit"
    )
    params["limit"] = min(body.limit, 1000)
    return sql, params


@router.post("/meta-explorer/query", response_model=MetaExplorerQueryResponse)
async def query_meta_explorer(session: SessionDep, body: MetaExplorerQueryRequest) -> MetaExplorerQueryResponse:
    sql, params = await _resolve_meta_explorer_query(session, body)
    result = await session.execute(text(sql), params)
    columns = list(result.keys())
    rows = [dict(r._mapping) for r in result]
    return MetaExplorerQueryResponse(columns=columns, rows=rows)


# ----------------------------------------------------------------------
# CPIS -- backed by cpis_by_sku (app/services/gold/cpis.py). See that
# module's docstring for the full story: legacy's own `cpis` column was
# never actually computed (always written None); this reads the two
# metrics legacy actually shipped (cost_per_ncp) plus the literal CPIS
# formula legacy left unfinished (cost_per_unit_sold), per master SKU,
# across 1d/7d/30d windows. units_sold is genuinely windowed;
# ad_spend/ncp_count are lifetime totals (ad_lifecycle has no daily grain
# yet) -- surfaced as separate fields, not blended into one misleading
# number.
# ----------------------------------------------------------------------

_CPIS_SORT_COLUMNS = {
    "ad_spend": "ad_spend",
    "cost_per_ncp": "cost_per_ncp",
    "cost_per_unit_sold": "cost_per_unit_sold",
    "units_sold": "units_sold",
}


class CpisRow(BaseModel):
    master_sku: str
    window_key: str
    window_from: date | None
    window_to: date | None
    units_sold: float | None
    ending_inventory_units: float | None
    avg_sell_through_rate: float | None
    matched_ad_count: int | None
    # Windowed ad metrics — computed on-the-fly from raw_dump_meta so
    # they actually respect the picked window (the underlying Silver
    # table cpis_by_sku stores lifetime totals in these columns for
    # every window_key, a known bug that manifested as "selecting 7d
    # doesn't change ad_spend"). NCP within a window is derived
    # proportionally from lifetime NCP × (windowed_spend / lifetime_spend)
    # because Silver only carries lifetime NCP per ad, not per day.
    ad_spend: float | None
    ncp_count: float | None
    cost_per_ncp: float | None
    cost_per_unit_sold: float | None
    #: Lifetime references so the UI can show both windowed and lifetime
    #: values side-by-side. Users find it useful for spotting a SKU whose
    #: recent 7-day spend is small but whose lifetime spend is huge.
    ad_spend_lifetime: float | None = None
    ncp_count_lifetime: float | None = None


class CpisResponse(BaseModel):
    rows: list[CpisRow]
    total: int


@router.get("/cpis", response_model=CpisResponse)
@cached_analytics(until_nightly=True)
async def get_cpis(
    session: SessionDep,
    window: Literal["1d", "7d", "30d"] = Query(default="7d"),
    search: str | None = Query(default=None, description="Matches master_sku, case-insensitive substring."),
    only_matched: bool = Query(default=False, description="Only SKUs with at least one matched ad."),
    sort: Literal["ad_spend", "cost_per_ncp", "cost_per_unit_sold", "units_sold"] = Query(default="ad_spend"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> CpisResponse:
    """CPIS per master SKU with windowed ad metrics.

    WHAT `ad_spend` MEANS HERE, because CPIS has two things by that
    name and mixing them up is the single easiest way to be wrong:

      THIS endpoint          the windowed spend of every ad whose NAME
                             contains the SKU code as a whole word.
                             NOT ADDITIVE. An ad naming two SKUs is
                             counted in full against both, so summing
                             the column across SKUs exceeds what Meta
                             charged. Today that is 1.01x overall (53
                             ads name more than one SKU) but up to 2x
                             for the SKUs involved. An ad that sold the
                             SKU without naming it contributes zero.
                             Answers: how are THIS SKU's own ads doing?

      cpis_by_sku_utm        the SKU's SHARE of the spend behind its
      (/cpis-utm)            attributed orders -- each ad's spend split
                             per order, then within the order by line
                             revenue. ADDITIVE: every rupee lands on
                             exactly one SKU line and the column totals
                             to Meta's own spend.
                             Answers: how should the budget be divided?

    Neither is "money spent selling this product"; the first is money
    behind ads that mention it, the second is a modelled share.

    Ad-side metrics (ad_spend, ncp_count, cost_per_ncp) are computed
    *at query time* so they respect the picked window; the underlying
    cpis_by_sku table stores those columns as lifetime totals per SKU
    regardless of window_key, which is why picking 7d used to show the
    same ad_spend as 30d. Fixed 2026-08-29.

    The sort and the page are taken on the WINDOWED value as of
    2026-09-26. They used to be taken on the stored lifetime one while
    the windowed figure was displayed, so "sort by ad spend" returned a
    column that read as unsorted -- on 30d the first row showed Rs 2,893
    and the tenth Rs 17.1L -- and LIMIT/OFFSET ran on that same wrong
    order, which could keep a heavy in-window spender off page one.

    Both windowed ad_spend and windowed ncp_count come from
    insights_daily_by_ad, which is keyed (ad_id, day) and therefore
    counts each ad-day once.

    Until 2026-09-23 they came from raw_dump_meta instead, matched on
    raw_payload->>'ad_id'. That table is an append-only dump and holds
    the same ad-day several times over -- 7.3x on average, 12x for some
    ads -- so the spend it reported was the true figure multiplied by
    however many times the dump had seen it. cost_per_ncp and
    cost_per_unit_sold are derived from that spend and were inflated
    with it.

    NCP was additionally a proportional approximation,
    lifetime_ncp × (windowed_spend / lifetime_spend), which stood in
    only until Silver carried per-day NCP. It now does, so the real
    windowed count is summed instead.
    """
    sort_column = _CPIS_SORT_COLUMNS[sort]

    where_clauses = ["c.window_key = :window"]
    params: dict[str, object] = {"window": window}
    if search:
        where_clauses.append("c.master_sku ILIKE :search")
        params["search"] = f"%{search}%"
    if only_matched:
        where_clauses.append("c.matched_ad_count > 0")
    where_sql = "WHERE " + " AND ".join(where_clauses)

    # Two-part query. First get the windowed CPIS rows from Silver
    # (units_sold, sell-through, matched_ad_count, ending_inventory --
    # these ARE windowed correctly). Then for each master_sku on the
    # page, compute windowed ad_spend from raw_dump_meta and apply the
    # proportional NCP approximation.
    #
    # We do this in one big SQL rather than a Python loop so the whole
    # thing lands in a single request. The `matched_ads` CTE reuses the
    # same word-boundary regex we use in /cpis/{sku}/ads.
    # Windowed sort keys, so the ORDER BY names the same number the
    # column shows. `units_sold` is the one stored figure that is
    # already per-window.
    _ORDER = {
        "ad_spend":           "ad_spend_windowed",
        "cost_per_ncp":       "cost_per_ncp_windowed",
        "cost_per_unit_sold": "cost_per_unit_sold_windowed",
        "units_sold":         "units_sold",
    }
    order_expr = _ORDER[sort]

    sql = f"""
      -- EVERY matching SKU, not a page of them. The windowed figures
      -- have to exist before the sort can use them, and the set is 97
      -- rows per window -- the old "expand only the page" shape was
      -- guarding against a cost that does not exist.
      WITH candidates AS (
        SELECT master_sku, window_key, window_from, window_to,
               units_sold, ending_inventory_units, avg_sell_through_rate,
               matched_ad_count,
               ad_spend           AS ad_spend_lifetime,
               ncp_count          AS ncp_count_lifetime,
               cost_per_ncp       AS cost_per_ncp_lifetime,
               cost_per_unit_sold AS cost_per_unit_sold_lifetime
        FROM cpis_by_sku c
        {where_sql}
      ),
      -- Expand each SKU to the ads whose NAME carries its code. Same
      -- rule as get_cpis_utm and /cpis/{{sku}}/ads -- bounded on
      -- non-alphanumerics, a 0-2 letter colour code allowed, and the
      -- longest SKU of a nested family wins. See get_cpis_utm's
      -- name_cand comment for the measurements behind each half.
      --
      -- An ad naming two UNRELATED SKUs still joins to both, which is
      -- why this column is not additive across rows -- see the
      -- docstring.
      name_cand AS (
        SELECT s.master_sku, al.ad_id
          FROM public.cpis_sku_context s
          JOIN ad_lifecycle al
            ON al.ad_name ~* ('(^|[^A-Za-z0-9])' || s.master_sku
                              || '[A-Z]?[A-Z]?([^A-Za-z0-9]|$)')
      ),
      name_match AS (
        SELECT c.master_sku, c.ad_id
          FROM name_cand c
         WHERE NOT EXISTS (
                 SELECT 1 FROM name_cand o
                  WHERE o.ad_id = c.ad_id
                    AND length(o.master_sku) > length(c.master_sku)
                    AND position(c.master_sku in o.master_sku) > 0)
      ),
      matched AS (
        SELECT c.master_sku, nm.ad_id
        FROM candidates c
        JOIN name_match nm ON nm.master_sku = c.master_sku
      ),
      windowed_ad AS (
        SELECT m.master_sku, m.ad_id,
               COALESCE(SUM(i.spend), 0)     AS windowed_spend,
               COALESCE(SUM(i.ncp_count), 0) AS windowed_ncp
        FROM matched m
        JOIN candidates c ON c.master_sku = m.master_sku
        LEFT JOIN public.insights_daily_by_ad i
          ON i.ad_id = m.ad_id
         AND i.day >= c.window_from
         AND i.day <= c.window_to
        GROUP BY m.master_sku, m.ad_id
      ),
      windowed_sku AS (
        SELECT master_sku,
               SUM(windowed_spend) AS ad_spend_windowed,
               SUM(windowed_ncp)   AS ncp_count_windowed
        FROM windowed_ad
        GROUP BY master_sku
      ),
      scored AS (
        SELECT c.*,
               COALESCE(w.ad_spend_windowed, 0)::numeric  AS ad_spend_windowed,
               COALESCE(w.ncp_count_windowed, 0)::numeric AS ncp_count_windowed,
               CASE WHEN COALESCE(w.ncp_count_windowed, 0) > 0
                 THEN w.ad_spend_windowed / w.ncp_count_windowed END
                 AS cost_per_ncp_windowed,
               CASE WHEN COALESCE(c.units_sold, 0) > 0
                 THEN COALESCE(w.ad_spend_windowed, 0) / c.units_sold END
                 AS cost_per_unit_sold_windowed
        FROM candidates c
        LEFT JOIN windowed_sku w USING (master_sku)
      )
      SELECT master_sku, window_key, window_from, window_to,
             units_sold, ending_inventory_units, avg_sell_through_rate,
             matched_ad_count,
             ad_spend_windowed           AS ad_spend,
             ncp_count_windowed          AS ncp_count,
             cost_per_ncp_windowed       AS cost_per_ncp,
             cost_per_unit_sold_windowed AS cost_per_unit_sold,
             ad_spend_lifetime,
             ncp_count_lifetime
      FROM scored
      -- Sorted on the value the column actually shows. Until
      -- 2026-09-26 this sorted on cpis_by_sku's stored LIFETIME spend
      -- and then displayed the windowed one, so "sort by ad spend"
      -- returned a column that read as unsorted: on the 30d window the
      -- first row showed Rs 2,893 and the tenth Rs 17.1L. Worse than
      -- cosmetic -- LIMIT/OFFSET ran on the lifetime order too, so a
      -- SKU spending heavily inside the window could sit off page one
      -- entirely.
      ORDER BY {order_expr} DESC NULLS LAST, master_sku
      LIMIT :limit OFFSET :offset
    """

    rows_result = await session.execute(text(sql), {**params, "limit": limit, "offset": offset})
    rows = [CpisRow(**dict(r._mapping)) for r in rows_result]

    total = (
        await session.execute(text(f"SELECT COUNT(*) FROM cpis_by_sku c {where_sql}"), params)
    ).scalar_one()

    return CpisResponse(rows=rows, total=total)


class CpisMatchedAdRow(BaseModel):
    ad_id: str
    ad_name: str | None
    ad_effective_status: str | None
    account_name: str | None
    category: str | None
    spend: float | None
    ncp_count: float | None
    conv_value: float | None
    roas: float | None
    cost_per_ncp: float | None
    impressions: float | None
    clicks: float | None
    ctr: float | None


class CpisMatchedAdsResponse(BaseModel):
    master_sku: str
    ads: list[CpisMatchedAdRow]
    matched_count: int


#: SKUs are internally-controlled identifiers (product master codes) --
#: alphanumeric plus dash/underscore/slash/period are the only characters
#: this project's own SKU registry ever produces. Any other input is a
#: category error (typo, unsafe injection attempt, unrelated free text),
#: not a real SKU -- rejected up front so we can safely embed the value
#: into a regex without escaping every possible metachar.
_SKU_ALLOWED_PATTERN = _re.compile(r"^[A-Za-z0-9_\-./]+$")


@router.get("/cpis/{master_sku}/ads", response_model=CpisMatchedAdsResponse)
async def get_cpis_matched_ads(session: SessionDep, master_sku: str) -> CpisMatchedAdsResponse:
    """Every ad this master SKU's spend/NCP totals were built from --
    lets a user verify the boundary match wasn't a false positive.

    Matches ad_name where the SKU appears as a whole word (bounded by
    non-alphanumeric on both sides, or the start/end of the string).
    Bare ILIKE '%<sku>%' was a real correctness bug: a two-letter master
    like 'BR' would match every ad_name containing 'BR' anywhere --
    'SMCP_VRP_UB_...', 'SDCPTR_...', etc. -- and inflate the drill-down
    to hundreds of unrelated ads, silently misattributing spend/NCP."""
    if not _SKU_ALLOWED_PATTERN.match(master_sku):
        raise HTTPException(
            status_code=400,
            detail=(
                "master_sku may only contain letters, digits, and _-./ characters. "
                "Free-text queries aren't supported -- use the /admin/analytics/cpis "
                "list endpoint's search param to find a valid SKU first."
            ),
        )

    # Postgres POSIX regex: \y = word boundary. Escape any regex
    # metachars still present after the allowlist (period is the only
    # one that matters -- and it's in the allowlist because real SKUs
    # like "SD.CP" exist).
    # Bounded on non-alphanumerics, NOT \y..\y: `_` is a word
    # character in Postgres, so the word-boundary form missed every
    # ad named `<SKU>_...`. Must stay identical to the predicate in
    # get_cpis_utm, or this list disagrees with the row it opened.
    regex = (r"(^|[^A-Za-z0-9])" + _re.escape(master_sku)
             + r"[A-Z]?[A-Z]?([^A-Za-z0-9]|$)")

    rows_result = await session.execute(
        text(
            """
            WITH cand AS (
              SELECT ad_id, ad_name FROM ad_lifecycle WHERE ad_name ~* :regex
            ),
            losers AS (
              -- Ads where a LONGER SKU containing this one also matches:
              -- `SDFS` must not claim an ad named `SDFSK_...`.
              SELECT DISTINCT c.ad_id
                FROM cand c
                JOIN public.cpis_sku_context o
                  ON length(o.master_sku) > length(:sku)
                 AND position(:sku in o.master_sku) > 0
                 AND c.ad_name ~* ('(^|[^A-Za-z0-9])' || o.master_sku
                                   || '[A-Z]?[A-Z]?([^A-Za-z0-9]|$)')
            )
            SELECT
              ad_id,
              ad_name,
              ad_effective_status,
              account_name,
              category,
              spend,
              ncp_count,
              conv_value,
              CASE WHEN spend > 0 THEN conv_value / spend ELSE NULL END AS roas,
              CASE WHEN ncp_count > 0 THEN spend / ncp_count ELSE NULL END AS cost_per_ncp,
              impressions,
              clicks,
              ctr
            FROM ad_lifecycle
            WHERE ad_name ~* :regex
              AND ad_id NOT IN (SELECT ad_id FROM losers)
            ORDER BY
              CASE ad_effective_status WHEN 'ACTIVE' THEN 0 ELSE 1 END,
              spend DESC NULLS LAST
            """
        ),
        {"regex": regex, "sku": master_sku},
    )
    ads = [CpisMatchedAdRow(**dict(r._mapping)) for r in rows_result]
    return CpisMatchedAdsResponse(master_sku=master_sku, ads=ads, matched_count=len(ads))


# ----------------------------------------------------------------------
# CPIS (UTM-attributed) -- backed by cpis_by_sku_utm
# (app/services/gold/cpis_utm.py). Different attribution model than the
# /cpis endpoint above: this one uses order.utm_content = ad_id + order
# line_items.sku -> master_sku, so every metric is causally tied to real
# orders of that SKU. See cpis_utm.py's module docstring for the tradeoff
# vs. the ad_name-substring approach.
# ----------------------------------------------------------------------

_CPIS_UTM_SORT_COLUMNS = {
    "ad_spend": "ad_spend",
    "attributed_orders": "attributed_orders",
    "attributed_units": "attributed_units",
    "attributed_revenue": "attributed_revenue",
    "cost_per_order": "cost_per_order",
    "cost_per_unit_sold": "cost_per_unit_sold",
    "roas": "roas",
}


class CpisUtmRow(BaseModel):
    master_sku: str
    window_key: str | None  # None when a custom from_date/to_date range is used
    window_from: date | None
    window_to: date | None
    # Product-context (from raw_dump_shopify products with matching
    # ^S[DMU][A-Z]{2,6}$ SKU tag -- 2026-08-31 enrichment).
    product_name: str | None
    category: str | None
    product_type_count: int | None
    price_min: float | None
    price_max: float | None
    variant_count: int | None
    available_variant_count: int | None
    # Enrichment: ads whose ad_name contains this master_sku (word-boundary
    # substring), plus their WINDOWED spend/ncp from ad_lifecycle joined
    # to raw_dump_meta insights. Primary attribution signal per user's
    # 2026-08-31 direction: SKU code as base, matched against ad_name.
    name_matched_ads: int | None
    name_matched_spend: float | None
    # NEW (2026-09-02): UTM-content-derived spend. For each SKU, we
    # find the SET of ad_ids that appeared in this SKU's UTM-attributed
    # orders during the picked window, then SUM those ads' windowed
    # spend from insights_daily_by_ad. Answers "how much did I spend on
    # ads that actually reached buyers of this SKU?" -- the metric the
    # merchant asked for, replacing name-matched as the primary spend
    # signal in the UI. Deliberately double-counts across SKUs
    # (an ad selling SMCP+SDCP counts 100% of its spend for BOTH); use
    # ad_spend (LC group) for the allocation-aware version.
    utm_matched_ads: int | None
    utm_matched_spend: float | None
    utm_matched_ncp: float | None
    name_matched_ncp: float | None
    name_matched_roas_lifetime: float | None
    name_matched_nc_roas: float | None
    # Creative-inventory metrics: how many name-matched ads are currently
    # ACTIVE, and of those how many are categorised as Winner /
    # Incremental Winner in ad_lifecycle.category. Lets a merchant see
    # not just what spent but what's still spending.
    active_creative_count: int | None
    winning_creative_count: int | None
    #: The same counts over the distinct assets those ads run.
    name_matched_assets: int | None = None
    utm_matched_assets: int | None = None
    active_asset_count: int | None = None
    winning_asset_count: int | None = None
    # Current daily burn: spend on this SKU's name-matched ads over the
    # last seven days with data, divided by seven.
    active_spend_per_day: float | None
    # Last-click UTM aggregates (surfaced explicitly for the Last Click
    # column group -- these are already in cpis_by_sku_utm; renaming
    # them here for the UI's Last-Click semantics).
    #: Basket value of the attributed orders, counted once per order.
    #: attributed_revenue is this SKU's own lines; this is the whole
    #: order, so order_revenue >= attributed_revenue always.
    order_revenue: float | None = None
    #: Total units in those same baskets -- the unit-count twin of
    #: order_revenue. attributed_units counts only this SKU's units.
    order_units: int | None = None
    #: Everything this SKU sold in the window, whatever brought the order
    #: (sku_sales_daily). attributed_revenue is the part ad orders sold.
    total_revenue: float | None = None
    total_units: int | None = None
    lc_avg_order_value: float | None
    lc_avg_qty_per_order: float | None
    # Spend-trend sparkline: 30 daily spend values (most recent day
    # last) + previous-30-day total for a percent-change comparison.
    # Nulls -> zero when a day had no spend (Meta stops emitting rows
    # for zero-spend days). Length may be < 30 if the window is <30d.
    spend_trend_current: list[float] | None
    spend_trend_prev_total: float | None
    # Inventory context -- ONE Shopify source (2026-09-04). All of
    # units_in_stock / variant_in_stock_rate / size_in_stock_rate derive
    # from raw_dump_shopify products.variants[].inventoryQuantity, the
    # same variant rows product_name/variant_count come from, so the
    # whole inventory group reconciles internally. Previously
    # units_in_stock came off the ShopifyQL daily grain
    # (shopify_inventory) and the two rates off MapleMonk/BigQuery
    # (master_sku_inventory_current) -- three columns, two grains, two
    # vendors, numbers that never quite tied out.
    #
    # units_in_stock       SUM(GREATEST(inventoryQuantity, 0)) across the
    #                      family's variants (negative = oversold, floored),
    #                      ONE quantity per variant SKU taken from the
    #                      ACTIVE listing when the SKU has one. Each
    #                      duplicate listing (price test, A/B) carries its
    #                      own inventory items and never sells while
    #                      unpublished, so its quantity freezes -- and the
    #                      old plain MAX picked that frozen number on 26 of
    #                      100 SKUs. See the variant_stock CTE in
    #                      scripts/refresh_cpis_sku_context.py.
    # variant_in_stock_rate % of variants buyable right now, 0-100
    # size_in_stock_rate    % of DISTINCT sizes still available in ANY
    #                       color, 0-100 -- catches size-run gaps the
    #                       variant rate hides. NULL when the family has
    #                       no _<size>-suffixed variants at all.
    units_in_stock: int | None
    # Denominator for variant_in_stock_rate. NOT the same as
    # variant_count above: that one counts non-price-test listings only
    # (it describes the catalogue entry), while this counts every variant
    # SKU holding stock (it describes the inventory).
    variant_total_ct: int | None
    variant_in_stock_ct: int | None
    variant_in_stock_rate: float | None
    size_total_ct: int | None
    size_in_stock_ct: int | None
    size_in_stock_rate: float | None
    # Per-size stock breakdown, e.g. {"XS":12, "S":65, "M":29, ..., "5XL":0}.
    # Not rendered in the main table (dropped 2026-09-03) but kept for
    # CSV export and drilldown. Values may be None for sizes with no
    # stored count, so the union stays widened.
    stock_by_size: dict[str, int | None] | None
    # MapleMonk inventory-planning enrichment (2026-08-31, from
    # master_sku_inventory_current -- variant-latest rollup of the
    # bq_inventory_daily 90-day pull). Gives the merchant days-of-quantity,
    # out-of-stock history, lead time, and MapleMonk's own current-stock
    # count alongside the Shopify one.
    mm_as_of_date: date | None
    mm_variant_ct: int | None
    mm_current_stock: int | None
    mm_total_inprogress: int | None
    mm_daily_quantity: float | None
    mm_t45_quantity: float | None
    mm_total_sales_45d: float | None
    # DoQ (Days of Quantity) -- every planning horizon MapleMonk ships,
    # aggregated to master SKU. Short (7/15) for near-term stockout risk,
    # medium (30/45) for monthly planning, long (90/365) for seasonal.
    # 7_30 / 30_45 are velocity-trend ratios (rising / falling).
    # weighted / weightage / v_doq are MapleMonk's own recommendation
    # signals.
    mm_doq_7: float | None
    mm_doq_15: float | None
    mm_doq_30: float | None
    mm_doq_45: float | None
    mm_doq_90: float | None
    mm_doq_365: float | None
    mm_doq_7_30: float | None
    mm_doq_30_45: float | None
    mm_weighted_doq_45: float | None
    mm_weightage_doq: float | None
    mm_monthly_doq: float | None
    mm_yearly_doq: float | None
    mm_v_doq: float | None
    mm_oos_days_30: int | None
    mm_oos_days_90: int | None
    mm_lead_time: int | None
    mm_buffer_days: int | None
    # Business-model columns derived from ops sheet (2026-09-03). The
    # sheet uses a fixed-percentage cost model against selling price:
    #   COGS               = SP * 35%
    #   Gross Margin       = SP * 65%   (SP - COGS)
    #   Logistics & Return = SP * 10%
    #   Contribution       = SP * 55%   (SP - COGS - LOG&RTN)
    # We follow the same model so numbers match the sheet exactly.
    #
    # selling_price (2026-09-04) is Shopify's own
    # products.variants[].price -- the TOP of the family's variant price
    # ladder, the same rows the price_min/price_max range column above
    # comes from. It previously read MapleMonk's shopify_sp_max, which
    # was that same Shopify number mirrored through BigQuery, so it
    # lagged the store and could contradict the Price column beside it.
    # Every column below is SP * a fixed rate, so the whole cost model
    # is now Shopify-sourced.
    #
    # Caveat unchanged by the source move: these are the sheet's
    # ASSUMED rates, not measured per-SKU costs. MapleMonk does carry a
    # real per-SKU cost (cost_min/cost_max in
    # master_sku_inventory_current) that would let a merchant see where
    # the 35% assumption diverges -- it is not surfaced on this endpoint
    # today, and would be a genuine addition rather than a source swap.
    selling_price: float | None
    cogs: float | None
    gross_margin_pct: float | None
    contribution_margin: float | None
    logistics_return: float | None
    # Inventory-derived metrics. All three were recomputed 2026-09-04 --
    # each was previously wrong, not merely sourced from elsewhere:
    #
    #   ip_doq / total_doh divided by MapleMonk's `daily_quantity`,
    #     which is "today's ordered qty" -- one day's count, not a rate.
    #     Days-of-cover therefore swung with a single day's orders and
    #     went NULL whenever the SKU didn't sell that day. Both now
    #     divide by a trailing 30-day mean from Shopify's daily
    #     inventory grain. total_doh's numerator also moves to the
    #     Shopify units_in_stock the table displays (it used to use
    #     MapleMonk's current_stock, a number the merchant can't see).
    #     ip_doq's numerator stays MapleMonk's total_inprogress --
    #     Shopify has no stock-on-a-PO concept to move it to.
    #
    #   oos_pct was MapleMonk oos_days_30 / 30, but that column is
    #     stored as MAX across variants (worst case by design), so one
    #     chronically-out size pinned the whole family near 100%. Now
    #     the share of variant-days closed with no sellable stock.
    #
    # Window is a fixed trailing 30 days anchored on the newest day
    # present in shopify_inventory, independent of the picked CPIS
    # window, so it stays comparable with the OOS 30d column.
    # DoQ (Daily Order Quantity): mean units sold per day over the
    # trailing 30 days, from Shopify. This is a RATE (units/day), which
    # is what makes total_doh = units_in_stock / daily_order_qty come out
    # in days. It replaces MapleMonk's doq_30 (which was itself already
    # a days figure, so the two are not interchangeable).
    daily_order_qty: float | None
    units_sold_30d: int | None
    # When the Shopify products snapshot behind units_in_stock and the
    # price ladder was last pulled -- these columns are only ever as
    # fresh as the last products ingest, so the UI shows this rather than
    # letting a stale ingest read as a stock movement.
    inventory_as_of: datetime | None
    ip_doq: float | None            # in-process days of cover
    total_doh: float | None         # days on hand from Shopify stock
    oos_pct: float | None           # % of variant-days out of stock, 30d
    # Depth beside oos_pct's breadth: days the WORST variant of this
    # master sat out of stock in the trailing 30. Replaces
    # mm_oos_days_30, which held the same MAX-across-variants figure but
    # came through MapleMonk/BigQuery and froze at 2026-10-01 when that
    # pull was dropped. Same derivation, now off shopify_inventory.
    oos_days_30: int | None
    tentative_replenish_date: date | None  # today + lead_time
    # Halo attribution share
    halo_sale_pct: float | None
    # Untested backlog rolled to a single "ready to test" number
    pipeline_avail_to_test: int | None
    #: Assets that HAVE run but spent nothing in the picked window --
    #: proven creative sitting idle. The SKU is taken from the ad the
    #: asset ran under rather than the asset's own nomenclature, which
    #: is why influencer has a real count here and cannot in the
    #: untested columns.
    tested_idle_video_ct: int | None = None
    tested_idle_graphic_ct: int | None = None
    tested_idle_influencer_ct: int | None = None
    # Per-SKU untested-asset backlog counts (see untested_by_sku CTE).
    # untested_influencer_ct is always 0 today -- influencer nomenclature
    # doesn't carry a product code, so no SKU mapping exists. Column
    # stays in the schema so if we route SKU derivation through a
    # different signal later (e.g. matched_ad_id -> ad -> SKU), no
    # breaking change is needed on the frontend.
    untested_video_ct: int | None
    untested_graphic_ct: int | None
    untested_influencer_ct: int | None
    # Return metrics from MapleMonk (BigQuery -> master_sku_returns
    # silver, refreshed nightly by scripts/refresh_master_sku_returns.py).
    # Joined per-window so 30d CPIS row gets 30d returns.
    return_rate_pct: float | None
    return_units: int | None
    refund_value: float | None
    # Net ROAS: gross ROAS discounted by return rate. Rough model --
    #   net_revenue    = attributed_revenue * (1 - return_rate_pct/100)
    #   net_roas       = net_revenue / ad_spend
    # If BQ returns aren't populated for the SKU, this equals gross roas.
    net_roas: float | None
    # Creative-testing cadence: 1 test per week per 1L of weekly spend.
    # weekly_ad_spend is name_matched_spend normalised to a 7-day rate;
    # required_creatives_per_week is FLOOR(weekly_ad_spend / 100000).
    weekly_ad_spend: float | None
    required_creatives_per_week: int | None
    # UTM-attributed metrics (from cpis_by_sku_utm). Two spend allocations
    # populated in one refresh pass -- frontend picks which to display via
    # the "attribution mode" toggle:
    #   ad_spend / cost_per_order / cost_per_unit_sold / roas          -- equal per order
    #   ad_spend_vw / cost_per_order_vw / cost_per_unit_sold_vw / roas_vw -- value-weighted per order
    # Value-weighted requests use the daily revenue-share source for ALL
    # attribution metrics, including units/orders. The legacy _vw fields are
    # only populated in that mode, never with the superseded window formula.
    attributed_orders: int | None
    attributed_units: int | None
    attributed_revenue: float | None
    matched_ad_count: int | None
    ad_spend: float | None
    cost_per_order: float | None
    cost_per_unit_sold: float | None
    roas: float | None
    ad_spend_vw: float | None
    cost_per_order_vw: float | None
    cost_per_unit_sold_vw: float | None
    #: The three profit columns from the CPIS spec's Step 8.
    #:
    #:   acos             allocated spend / product sales. The share of
    #:                    ad-driven revenue spent on ads; lower is better.
    #:                    ROAS is its inverse, and is already here.
    #:   break_even_cpis  unit profit before ads -- the most one unit can
    #:                    carry in ad spend before it loses money. Taken
    #:                    from contribution_margin, which is already
    #:                    selling_price - cogs - logistics_return.
    #:   headroom         break_even_cpis - CPIS. Profit left per unit
    #:                    after ads; NEGATIVE means every unit sold loses
    #:                    money, which is the whole point of the column.
    #:
    #: break_even_cpis has no _vw twin: it is a property of the product,
    #: not of how spend was allocated. acos and headroom do, because CPIS
    #: and allocated spend differ between the two views.
    acos: float | None = None
    acos_vw: float | None = None
    break_even_cpis: float | None = None
    headroom: float | None = None
    headroom_vw: float | None = None
    roas_vw: float | None
    # Halo counterpart -- basket effect from the same ad-driven orders.
    # Not counted in CPIS / ROAS (those use primary only); exposed here
    # so a merchant can see the full basket-level footprint per SKU.
    halo_orders: int | None
    halo_units: float | None
    halo_revenue: float | None
    halo_spend: float | None
    primary_weight: float | None
    # Derived: attributed_revenue / attributed_units.
    avg_selling_price: float | None


# ── why spend goes untethered ───────────────────────────────────────
#
# "Untethered" is Meta spend in the window that no attributed order
# claims. A bare percentage next to it invites the wrong conclusion --
# that 40% of the ad budget did nothing -- so the endpoint returns the
# reasons, measured, and the tile prints them.
#
# The chain an order has to survive to attribute (see
# scripts/refresh_cpis_by_sku_daily.py) is: utm_content present ->
# utm_content is an ad_id -> that ad_id exists in ad_lifecycle -> the
# order has line items -> a line's SKU parses to a master SKU. Measured
# 2026-09-05 over 2026-08-06..09-04: 41,595 orders, 26,163 carry any
# utm_content, 20,136 of those are an ad_id, and 15,231 survive the
# ad_lifecycle check. The SKU parse loses nothing (21,896 of 21,896
# lines). So the losses are utm coverage and ad coverage, not SKU
# naming.
#
# This query splits the untethered spend into the two buckets that are
# NOT a matter of attribution rules:
#
#   ad_unknown      an order that day named this ad, but the ad is
#                   absent from ad_lifecycle so the order could not be
#                   attributed. Pure coverage hole -- 369 of the 766 ads
#                   named by orders in that window were missing.
#   no_conversion   the ad drove no attributed order anywhere in the
#                   window. Genuinely unconverted spend.
#
# Whatever is left over is conversion LAG -- the ad converted in the
# window but not on the day it spent -- and the caller derives it by
# subtraction, so the four numbers always sum to the Meta total no
# matter which attribution rule the active view used.
_CPIS_RECONCILIATION_INPUTS = """
WITH spend AS MATERIALIZED (
    SELECT ad_id, day AS d, spend
      FROM public.insights_daily_by_ad
     WHERE day BETWEEN :wf AND :wt
),
orders_in_window AS MATERIALIZED (
    -- IST, because Meta counts its spend days in the ad account's
    -- timezone (Asia/Kolkata) and this joins order days to spend days.
    -- processed_at::date casts at the session timezone, UTC, which put
    -- 16.7% of orders on the day either side of the one they belong to.
    SELECT so.order_id, so.utm_content AS ad_id,
           (so.processed_at AT TIME ZONE 'Asia/Kolkata')::date AS d,
           jsonb_typeof(so.line_items->'edges') = 'array' AS has_items
      FROM shopify_orders so
     WHERE so.processed_at >= (CAST(:wf AS date)::timestamp
                                 AT TIME ZONE 'Asia/Kolkata')
       AND so.processed_at <  ((CAST(:wt AS date) + 1)::timestamp
                                 AT TIME ZONE 'Asia/Kolkata')
       AND so.utm_content ~ '^[0-9]{10,20}$'
)
"""

_CPIS_BREAKDOWN_CTES = """
order_ad_days AS MATERIALIZED (
    -- shopify_orders has one row per order_id. Group once before checking
    -- ad coverage, then reuse the groups for counts and spend reconciliation.
    SELECT ad_id, d, COUNT(*) FILTER (WHERE has_items) AS orders_with_items
    FROM orders_in_window
    GROUP BY ad_id, d
),
cited AS (
    SELECT ad_id, d FROM order_ad_days
),
attributable AS MATERIALIZED (
    SELECT o.ad_id, o.d, o.orders_with_items FROM order_ad_days o
     WHERE o.orders_with_items > 0
       AND EXISTS (SELECT 1 FROM ad_lifecycle al WHERE al.ad_id = o.ad_id)
),
converted_ads AS (SELECT DISTINCT ad_id FROM attributable),
breakdown AS (
SELECT
    COALESCE(SUM(s.spend) FILTER (
        WHERE a.ad_id IS NULL AND c.ad_id IS NOT NULL), 0) AS ad_unknown,
    COALESCE(SUM(s.spend) FILTER (
        WHERE a.ad_id IS NULL AND c.ad_id IS NULL AND ca.ad_id IS NULL), 0) AS no_conversion
FROM spend s
LEFT JOIN attributable  a  ON a.ad_id  = s.ad_id AND a.d = s.d
LEFT JOIN cited         c  ON c.ad_id  = s.ad_id AND c.d = s.d
LEFT JOIN converted_ads ca ON ca.ad_id = s.ad_id
WHERE s.spend > 0
)
"""

_CPIS_UNTETHERED_BREAKDOWN = (
    _CPIS_RECONCILIATION_INPUTS + ", " + _CPIS_BREAKDOWN_CTES + "SELECT * FROM breakdown"
)


def _cpis_reconciliation_sql(custom: bool) -> str:
    attributed = (
        "SELECT COALESCE(SUM(ad_spend), 0) FROM cpis_by_sku_daily WHERE day BETWEEN :wf AND :wt"
        if custom else
        "SELECT COALESCE(SUM(ad_spend), 0) FROM cpis_by_sku_utm WHERE window_key = :window"
    )
    return (
        # The breakdown, headline and distinct-order count reuse the same
        # narrow inputs. In particular, detoast order line_items only once.
        _CPIS_RECONCILIATION_INPUTS + ", " + _CPIS_BREAKDOWN_CTES + " "
        # AD grain for the headline total.
        #
        # This read campaign grain for a while, because the grains
        # disagreed and campaign happened to land closest to Ads
        # Manager. That was treating a symptom. All three grains were
        # inflated by the same bug in the two silver builders: they
        # spread each Meta row's spend evenly across its date range,
        # and Meta returns rolling trailing summaries (7-21, 8-22,
        # 9-23 Sep) next to the true daily rows, so pro-rating
        # invented spend on days that already had a real row.
        #
        # With both builders restricted to date_start = date_stop, all
        # three grains agree with Meta's own account-level total.
        # Measured 2026-08-28..09-24 over the two live accounts (the
        # third is deactivated and spent nothing), against
        # /act_<id>/insights at level=account -- the same figure Ads
        # Manager renders:
        #
        #     by ad         Rs 1,11,21,641
        #     by adset      Rs 1,11,21,641
        #     by campaign   Rs 1,11,21,641
        #     Meta account  Rs 1,11,21,647    (level=ad agrees exactly)
        #
        # Rs 6 in Rs 1.11 crore, which is rounding over 1,891 ads.
        # Ad grain is now both the correct total and the grain the
        # per-ad and per-SKU work already uses, so the headline and
        # the rows beneath it come from one place.
        "SELECT b.*, (SELECT COALESCE(SUM(spend), 0) "
        "FROM spend) AS meta_total_spend, "
        # The newest day the sum above actually covers. Meta lands
        # insights a day in arrears, so a window ending today is
        # summed only to yesterday. Printing the requested end date
        # beside a total that stops earlier is how a correct number
        # gets read as a 4% shortfall against Ads Manager.
        "(SELECT MAX(d) FROM spend) AS spend_through, "
        # DISTINCT orders, not the sum of per-SKU order counts. A basket
        # holding two master SKUs is one order but appears once under
        # each, so summing the per-SKU column overstated the headline by
        # 14.7% (22,162 against 19,317 real orders over 30 days). The
        # per-SKU column itself is right -- "orders containing this SKU"
        # -- it just does not add up across SKUs.
        "(SELECT COALESCE(SUM(orders_with_items), 0) "
        " FROM attributable) AS attributed_orders_distinct, "
        f"({attributed}) AS attributed_spend FROM breakdown b"
    )


@cached_analytics(until_nightly=True)
async def _get_cpis_reconciliation(
    session: AsyncSession, wf: date, wt: date, window: str, custom: bool,
) -> dict[str, Any]:
    result = await session.execute(
        text(_cpis_reconciliation_sql(custom)), {"wf": wf, "wt": wt, "window": window},
    )
    return dict(result.mappings().one())


def _cpis_placement_sql(custom: bool) -> str:
    """How the window's spend reached a product, and how many Meta orders
    name the ad they came from. Only an order that names a known ad can
    carry spend; the rest are Meta orders we cannot tie to an ad."""
    src = ("cpis_by_sku_daily WHERE day BETWEEN :wf AND :wt" if custom
           else "cpis_by_sku_utm WHERE window_key = :window")
    return f"""
SELECT (SELECT COALESCE(SUM(spend_direct), 0) FROM {src})   AS spend_direct,
       (SELECT COALESCE(SUM(spend_fallback), 0) FROM {src}) AS spend_fallback,
       COUNT(*)                                             AS meta_orders,
       COUNT(*) FILTER (WHERE known)                        AS meta_orders_identified,
       COALESCE(SUM(total_price) FILTER (WHERE NOT known), 0) AS meta_revenue_unidentified
  FROM (SELECT so.total_price::numeric AS total_price,
               (so.utm_content ~ '^[0-9]{{10,20}}$' AND EXISTS (
                    SELECT 1 FROM ad_lifecycle al WHERE al.ad_id = so.utm_content)) AS known,
               {META_SOURCE_SQL.format().replace("utm_source", "so.utm_source")} AS meta_source
          FROM shopify_orders so
         WHERE so.processed_at >= (CAST(:wf AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')
           AND so.processed_at <  ((CAST(:wt AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
           AND COALESCE(so.financial_status, '') <> 'VOIDED') x
 WHERE known OR meta_source
"""


@cached_analytics(until_nightly=True)
async def _get_cpis_placement(
    session: AsyncSession, wf: date, wt: date, window: str, custom: bool,
) -> dict[str, Any]:
    result = await session.execute(
        text(_cpis_placement_sql(custom)), {"wf": wf, "wt": wt, "window": window},
    )
    return dict(result.mappings().one())


_CPIS_ROUTES_SQL = """
SELECT COALESCE(pm.route, 'untagged') AS route,
       COUNT(DISTINCT i.ad_id)        AS ads,
       COALESCE(SUM(i.spend), 0)      AS spend
  FROM public.insights_daily_by_ad i
  LEFT JOIN public.ad_product_map pm USING (ad_id)
 WHERE i.day BETWEEN :wf AND :wt AND i.spend > 0
 GROUP BY 1
"""

#: Ads that spent in the window and that neither an asset, the ad name
#: nor a manual tag ties to a product -- the list to tag by hand.
_CPIS_UNTAGGED_ADS_SQL = """
SELECT i.ad_id, MAX(al.ad_name) AS ad_name, MAX(al.account_name) AS account_name,
       MAX(pm.reason) AS reason, MAX(pm.asset_id) AS asset_id,
       MAX(COALESCE(lm.landing_page_url, m.landing_page_url)) AS landing_page_url,
       SUM(i.spend) AS spend
  FROM public.insights_daily_by_ad i
  LEFT JOIN public.ad_product_map pm USING (ad_id)
  LEFT JOIN public.ad_lifecycle al USING (ad_id)
  LEFT JOIN public.ad_landing_map lm USING (ad_id)
  LEFT JOIN public.ad_media m USING (ad_id)
 WHERE i.day BETWEEN :wf AND :wt AND i.spend > 0 AND pm.master_sku IS NULL
 GROUP BY i.ad_id
 ORDER BY SUM(i.spend) DESC
 LIMIT :limit
"""


class CpisProductRoute(BaseModel):
    #: asset | ad_name | manual | untagged
    route: str
    ads: int
    spend: float


@cached_analytics(until_nightly=True)
async def _get_cpis_product_routes(session: AsyncSession, wf: date, wt: date) -> list[dict[str, Any]]:
    result = await session.execute(text(_CPIS_ROUTES_SQL), {"wf": wf, "wt": wt})
    return [dict(r) for r in result.mappings().all()]


class CpisUntaggedAd(BaseModel):
    ad_id: str
    ad_name: str | None
    account_name: str | None
    reason: str | None
    asset_id: str | None
    landing_page_url: str | None
    spend: float


class CpisUntaggedAdsResponse(BaseModel):
    window_from: date
    window_to: date
    ads: list[CpisUntaggedAd]


@router.get("/cpis-utm/untagged-ads", response_model=CpisUntaggedAdsResponse)
@cached_analytics(until_nightly=True)
async def get_cpis_untagged_ads(
    session: SessionDep,
    window: Literal["7d", "30d", "90d"] = "30d",
    from_date: date | None = None,
    to_date: date | None = None,
    limit: int = Query(default=500, ge=1, le=5000),
) -> CpisUntaggedAdsResponse:
    """Spending ads with no product from their asset, name or a manual
    tag, largest spend first: the list to tag by hand."""
    if from_date and to_date:
        wf, wt = from_date, to_date
    else:
        bounds = (await session.execute(text(
            "SELECT window_from, window_to FROM cpis_by_sku_utm WHERE window_key = :window LIMIT 1"),
            {"window": window})).first()
        if not bounds:
            raise HTTPException(status_code=404, detail="No CPIS window computed yet.")
        wf, wt = bounds[0], bounds[1]
    rows = (await session.execute(
        text(_CPIS_UNTAGGED_ADS_SQL), {"wf": wf, "wt": wt, "limit": limit})).mappings().all()
    return CpisUntaggedAdsResponse(
        window_from=wf, window_to=wt,
        ads=[CpisUntaggedAd(**{**r, "spend": float(r["spend"] or 0)}) for r in rows])


class CpisUtmResponse(BaseModel):
    rows: list[CpisUtmRow]
    total: int
    attribution_mode: Literal["equal", "value_weighted"] = "equal"
    # Meta-side totals for the picked window, so the KPI strip can show
    # honest reconciliation:
    #   meta_total_spend    total ad spend in the window (from silver
    #                       insights_daily_by_ad -- matches Ads Manager
    #                       within pipeline gap)
    #   attributed_spend    slice attributed to any catalog SKU
    #                       (SUM of ad_spend across rows on this page,
    #                        or all rows if user is viewing full list --
    #                        computed server-side so it reflects the
    #                        SKUs whose orders drove the join, not just
    #                        the paginated page)
    #   untethered_spend    Meta total minus attributed -- spend on ads
    #                       that ran in the window but drove no
    #                       UTM-attributed orders
    meta_total_spend: float | None
    attributed_spend: float | None
    untethered_spend: float | None
    #: Newest day meta_total_spend actually covers, which is earlier
    #: than the requested end whenever Meta has not landed the tail of
    #: the window yet. The UI labels the tile with this, not with what
    #: the user asked for.
    spend_through: date | None = None
    #: DISTINCT attributed orders in the window. The per-SKU
    #: attributed_orders column counts orders containing that SKU, so it
    #: double-counts mixed baskets when summed; this does not.
    attributed_orders_distinct: int | None = None
    #: Why the untethered slice is untethered. See
    #: _CPIS_UNTETHERED_BREAKDOWN. These three always sum to
    #: untethered_spend, so the tile can print the reasons rather than
    #: leaving a bare percentage to be read as wasted budget.
    #:   untethered_ad_unknown    an order named the ad, but the ad is
    #:                            missing from ad_lifecycle
    #:   untethered_lag           the ad converted in the window, on a
    #:                            different day than it spent
    #:   untethered_no_conversion the ad drove no attributed order at all
    untethered_ad_unknown: float | None
    untethered_lag: float | None
    untethered_no_conversion: float | None
    #: How the allocated spend reached a product (Equal / Order only):
    #: straight from a page that stands for one product, shared by the
    #: orders of a mixed page, or the fallback share (no link, no order).
    spend_direct: float | None = None
    spend_shared: float | None = None
    spend_fallback: float | None = None
    #: Meta orders in the window, and how many name a known ad. Only
    #: those can carry spend; the rest are unattributed Meta orders.
    meta_orders: int | None = None
    meta_orders_identified: int | None = None
    meta_revenue_unidentified: float | None = None
    #: Product sales over every SKU: from orders that name a Meta ad, and
    #: from all orders. Same lines and list-price basis, so they compare.
    paid_revenue: float | None = None
    total_revenue: float | None = None
    #: Ads and spend by how the ad was tied to a product: its asset, its
    #: name, a manual tag, or untagged (still on the landing-page rule).
    product_routes: list[CpisProductRoute] | None = None


@router.get("/cpis-utm", response_model=CpisUtmResponse)
@cached_analytics(until_nightly=True)
async def get_cpis_utm(
    session: SessionDep,
    window: Literal["7d", "30d", "90d"] = Query(default="30d"),
    from_date: date | None = Query(default=None, description="Custom date range start. When provided together with to_date, overrides `window` and pulls a summed row set from cpis_by_sku_daily instead of the pre-computed cpis_by_sku_utm."),
    to_date:   date | None = Query(default=None, description="Custom date range end (inclusive). Requires from_date."),
    search: str | None = Query(default=None, description="Matches master_sku, case-insensitive substring."),
    only_matched: bool = Query(default=False, description="Only SKUs with at least one attributed order in the window. Default False: the table shows the whole live catalogue, with attribution columns at zero for SKUs no ad drove."),
    include_archived: bool = Query(default=False, description="Also include archived SKUs -- zero stock, no active listing, nothing sold in 30 days. Off by default: ~11 of the 97 are dead rows."),
    sort: Literal["ad_spend", "attributed_orders", "attributed_units", "attributed_revenue", "cost_per_order", "cost_per_unit_sold", "roas"] = Query(default="attributed_units"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    attribution_mode: Literal["equal", "value_weighted"] = Query(default="equal"),
) -> CpisUtmResponse:
    """CPIS per master SKU where every metric is UTM-attributed:
    order.utm_content = ad_id (Meta stamps this on every click), order
    line_items.sku parses to a master SKU, and the ad's spend in-window
    is summed from raw_dump_meta insights.

    Enriched (2026-08-31) with three extra column groups per row:

      * Name-matched signals -- ads whose ad_name contains this SKU as
        a whole word (word-boundary regex, same convention as legacy
        cpis_by_sku). Their combined WINDOWED spend/ncp and derived
        ROAS -- windowed via raw_dump_meta insights within the picked
        7d/30d/90d horizon. NCP is a proportional approximation
        (lifetime_ncp * (windowed_spend / lifetime_spend)) since
        ad_lifecycle only stores lifetime NCP per ad.

      * Inventory (2026-09-04: single Shopify source) -- units_in_stock,
        variant_in_stock_rate and size_in_stock_rate all roll up from
        raw_dump_shopify products.variants[].inventoryQuantity on
        master_sku. Previously units came off the ShopifyQL daily grain
        and the two rates off MapleMonk/BigQuery; the three now share
        one grain and one vendor, so they reconcile with each other and
        with variant_count / available_variant_count. MapleMonk is still
        the source for the planning signals only it has (DoQ, OOS
        history, lead time, in-process stock).

      * Derived avg_selling_price -- attributed_revenue / attributed_units.

    Everything is a LEFT JOIN so a SKU with no ads or no inventory still
    shows up (values fall through as null in that column, not the whole
    row missing).
    """
    sort_column = _CPIS_UTM_SORT_COLUMNS[sort]

    # 2026-09-04 revised: guards removed. Earlier perf commit disabled
    # utm_sku_ads + name_ads on custom range to keep it fast, but that
    # left matched_ads / active_creative_count / winning_creative_count
    # all zero -- which merchants read as "no data" rather than "not
    # computed". Guards below stay unconditional (empty strings) so both
    # branches produce complete rows. Custom-range perf is comparable
    # to pre-computed once the underlying indexes are warm.
    utm_sku_ads_guard = ""

    # Two data paths:
    #   1. Custom date range given (from_date + to_date) -> sum from
    #      cpis_by_sku_daily on the fly, derived metrics recomputed at
    #      the summed grain.
    #   2. Otherwise -> use the pre-computed cpis_by_sku_utm (7d/30d/90d).
    # Always bind window (the master_sku_returns LEFT JOIN uses it,
    # regardless of custom-range vs pre-computed path).
    params: dict[str, object] = {"limit": limit, "offset": offset, "window": window}
    if attribution_mode == "value_weighted":
        if bool(from_date) != bool(to_date):
            raise HTTPException(status_code=422, detail="Both from_date and to_date are required")
        if not (from_date and to_date):
            bounds = (await session.execute(text(
                "SELECT MIN(window_from), MAX(window_to) FROM cpis_by_sku_utm "
                "WHERE window_key = :window"
            ), {"window": window})).first()
            from_date, to_date = bounds if bounds else (None, None)
        if not (from_date and to_date):
            raise HTTPException(status_code=503, detail="CPIS date windows have not been refreshed")
        if from_date > to_date:
            raise HTTPException(status_code=422, detail="from_date must be on or before to_date")
        params.update(from_date=from_date, to_date=to_date)
        clauses = ["(ctx.is_live OR c.master_sku IS NOT NULL)"]
        if include_archived:
            clauses = ["true"]
        if search:
            clauses.append("ctx.master_sku ILIKE :search")
            params["search"] = f"%{search}%"
        if only_matched:
            clauses.append("COALESCE(c.attributed_orders, 0) > 0")
        universe_sql = (
            "FROM public.cpis_sku_context ctx LEFT JOIN vw c USING (master_sku) WHERE "
            + " AND ".join(clauses)
        )
        page_cte = f"""
          bounds AS (SELECT CAST(:from_date AS date) AS lo, CAST(:to_date AS date) AS hi),
          vw AS ({RANGE_AGG_SQL}),
          page AS (
            SELECT ctx.master_sku, CAST(:window AS text) AS window_key,
                   CAST(:from_date AS date) AS window_from, CAST(:to_date AS date) AS window_to,
                   COALESCE(c.attributed_orders, 0) AS attributed_orders,
                   COALESCE(c.attributed_units, 0) AS attributed_units,
                   COALESCE(c.attributed_revenue, 0) AS attributed_revenue,
                   COALESCE(c.order_revenue, 0) AS order_revenue,
                   COALESCE(c.order_units, 0) AS order_units,
                   COALESCE(c.matched_ad_count, 0) AS matched_ad_count,
                   COALESCE(c.ad_spend, 0) AS ad_spend,
                   c.cost_per_order, c.cost_per_unit_sold, c.roas,
                   COALESCE(c.ad_spend_vw, 0) AS ad_spend_vw,
                   c.cost_per_order_vw, c.cost_per_unit_sold_vw, c.roas_vw,
                   COALESCE(c.halo_orders, 0) AS halo_orders,
                   COALESCE(c.halo_units, 0) AS halo_units,
                   COALESCE(c.halo_revenue, 0) AS halo_revenue,
                   0::numeric AS halo_spend, NULL::numeric AS primary_weight
            {universe_sql}
            ORDER BY c.{sort_column} DESC NULLS LAST, ctx.master_sku
            LIMIT :limit OFFSET :offset
          ),
        """
        count_sql = f"WITH vw AS ({RANGE_AGG_SQL}) SELECT COUNT(*) {universe_sql}"
    elif from_date and to_date:
        params["from_date"] = from_date
        params["to_date"]   = to_date
        page_where = "WHERE day BETWEEN :from_date AND :to_date"
        if search:
            page_where += " AND master_sku ILIKE :search"
            params["search"] = f"%{search}%"
        # Same catalogue-driven universe as the pre-computed branch --
        # otherwise picking a custom date range would silently drop the
        # table back to attributed-only and the row count would jump
        # around as the user changed filters. The daily aggregate is
        # LEFT JOINed onto the catalogue rather than driving it.
        ctx_where = ["(ctx.is_live OR agg.master_sku IS NOT NULL)"]
        if include_archived:
            ctx_where = ["true"]
        if search:
            ctx_where.append("ctx.master_sku ILIKE :search")
        if only_matched:
            ctx_where.append("COALESCE(agg.attributed_orders, 0) > 0")
        ctx_where_sql = "WHERE " + " AND ".join(ctx_where)
        # Aggregate cpis_by_sku_daily. SUM the raw metrics; derive the
        # cost/ROAS columns from the sums so ratios stay honest at the
        # summed grain (SUM(cost_per_order) would be nonsense).
        page_cte = f"""
          page AS (
            WITH agg AS (
            SELECT master_sku,
                   SUM(attributed_orders)::int  AS attributed_orders,
                   SUM(attributed_units)::int   AS attributed_units,
                   SUM(attributed_revenue)      AS attributed_revenue,
                   SUM(order_revenue)           AS order_revenue,
                   SUM(order_units)::int        AS order_units,
                   MAX(matched_ad_count)::int   AS matched_ad_count,
                   SUM(ad_spend)                AS ad_spend,
                   SUM(ad_spend_vw)             AS ad_spend_vw,
                   CASE WHEN SUM(attributed_orders) > 0 THEN SUM(ad_spend)    / SUM(attributed_orders) END AS cost_per_order,
                   CASE WHEN SUM(attributed_units)  > 0 THEN SUM(ad_spend)    / SUM(attributed_units)  END AS cost_per_unit_sold,
                   CASE WHEN SUM(ad_spend)          > 0 THEN SUM(attributed_revenue) / SUM(ad_spend)    END AS roas,
                   CASE WHEN SUM(attributed_orders) > 0 THEN SUM(ad_spend_vw) / SUM(attributed_orders) END AS cost_per_order_vw,
                   CASE WHEN SUM(attributed_units)  > 0 THEN SUM(ad_spend_vw) / SUM(attributed_units)  END AS cost_per_unit_sold_vw,
                   CASE WHEN SUM(ad_spend_vw)       > 0 THEN SUM(attributed_revenue) / SUM(ad_spend_vw) END AS roas_vw,
                   -- 2026-09-04: halo now lives per (sku, day) in
                   -- cpis_by_sku_daily -- summing across the picked
                   -- window is the right aggregation (each order is
                   -- credited on its own processed_at day, no cross-
                   -- day dedup needed). halo_spend intentionally 0
                   -- since ad_spend is already fully distributed.
                   COALESCE(SUM(halo_orders), 0)::int  AS halo_orders,
                   COALESCE(SUM(halo_units), 0)        AS halo_units,
                   COALESCE(SUM(halo_revenue), 0)      AS halo_revenue
            FROM cpis_by_sku_daily
            {page_where}
            GROUP BY master_sku
          )
          SELECT ctx.master_sku,
                 NULL::text  AS window_key,
                 CAST(:from_date AS date) AS window_from,
                 CAST(:to_date AS date)   AS window_to,
                 COALESCE(agg.attributed_orders, 0)  AS attributed_orders,
                 COALESCE(agg.attributed_units, 0)   AS attributed_units,
                 COALESCE(agg.attributed_revenue, 0) AS attributed_revenue,
                 COALESCE(agg.order_revenue, 0)      AS order_revenue,
                 COALESCE(agg.order_units, 0)        AS order_units,
                 COALESCE(agg.matched_ad_count, 0)   AS matched_ad_count,
                 COALESCE(agg.ad_spend, 0)           AS ad_spend,
                 COALESCE(agg.ad_spend_vw, 0)        AS ad_spend_vw,
                 agg.cost_per_order, agg.cost_per_unit_sold, agg.roas,
                 agg.cost_per_order_vw, agg.cost_per_unit_sold_vw, agg.roas_vw,
                 COALESCE(agg.halo_orders, 0)  AS halo_orders,
                 COALESCE(agg.halo_units, 0)   AS halo_units,
                 COALESCE(agg.halo_revenue, 0) AS halo_revenue,
                 0::numeric                    AS halo_spend,
                 NULL::numeric                 AS primary_weight
          FROM public.cpis_sku_context ctx
          LEFT JOIN agg ON agg.master_sku = ctx.master_sku
          {ctx_where_sql}
          ORDER BY agg.{sort_column} DESC NULLS LAST, ctx.master_sku
          LIMIT :limit OFFSET :offset
          ),
          bounds AS (
            SELECT CAST(:from_date AS date) AS lo, CAST(:to_date AS date) AS hi
          ),
        """
        count_sql = (
            "WITH agg AS ("
            "  SELECT master_sku, SUM(attributed_orders) AS attributed_orders "
            f" FROM cpis_by_sku_daily {page_where} GROUP BY master_sku"
            ")"
            " SELECT COUNT(*) FROM public.cpis_sku_context ctx"
            " LEFT JOIN agg ON agg.master_sku = ctx.master_sku "
            f" {ctx_where_sql}"
        )
    else:
        params["window"] = window
        # The SKU UNIVERSE is the catalogue, not the attribution table.
        #
        # This used to read FROM cpis_by_sku_utm, which by construction
        # only holds SKUs with at least one UTM-attributed order -- 74 of
        # the catalogue's 97 in the 30d window (59 in 7d, 81 in 90d). A
        # SKU with 412 units on the shelf that no ad happened to drive
        # was not "zero spend" on the dashboard, it was ABSENT, which
        # reads as "we don't sell that" rather than "nothing ran".
        #
        # Driving from cpis_sku_context and LEFT JOINing the attribution
        # inverts that: every live SKU gets a row, and the attribution
        # columns fall through as 0/NULL when no ad drove it -- the same
        # treatment the ad and inventory columns already got.
        # Verified live 2026-09-04: every master_sku in cpis_by_sku_daily
        # exists in the catalogue, so nothing is lost by the swap.
        where_clauses = ["(ctx.is_live OR c.master_sku IS NOT NULL)"]
        if include_archived:
            # Archived SKUs are still real rows; is_live just hides the
            # dead ones by default.
            where_clauses = ["true"]
        if search:
            where_clauses.append("ctx.master_sku ILIKE :search")
            params["search"] = f"%{search}%"
        if only_matched:
            where_clauses.append("COALESCE(c.attributed_orders, 0) > 0")
        where_sql_page = "WHERE " + " AND ".join(where_clauses)
        universe_sql = f"""
            FROM public.cpis_sku_context ctx
            LEFT JOIN cpis_by_sku_utm c
                   ON c.master_sku = ctx.master_sku
                  AND c.window_key = :window
            {where_sql_page}
        """
        page_cte = f"""
          bounds AS (
            SELECT MIN(window_from) AS lo, MAX(window_to) AS hi
            FROM cpis_by_sku_utm
            WHERE window_key = :window
          ),
          page AS (
            SELECT ctx.master_sku,
                   CAST(:window AS text)     AS window_key,
                   -- An unattributed SKU has no cpis_by_sku_utm row and
                   -- so no window bounds of its own; fall back to the
                   -- window's, or the row would render a blank date
                   -- range next to populated ones.
                   COALESCE(c.window_from, (SELECT lo FROM bounds)) AS window_from,
                   COALESCE(c.window_to,   (SELECT hi FROM bounds)) AS window_to,
                   -- Counts read as 0, ratios stay NULL. A SKU no ad
                   -- drove genuinely had zero orders, but its
                   -- cost_per_order is undefined, not free.
                   COALESCE(c.attributed_orders, 0)  AS attributed_orders,
                   COALESCE(c.attributed_units, 0)   AS attributed_units,
                   COALESCE(c.attributed_revenue, 0) AS attributed_revenue,
                   COALESCE(c.order_revenue, 0)      AS order_revenue,
                   COALESCE(c.order_units, 0)        AS order_units,
                   COALESCE(c.matched_ad_count, 0)   AS matched_ad_count,
                   COALESCE(c.ad_spend, 0)           AS ad_spend,
                   c.cost_per_order, c.cost_per_unit_sold, c.roas,
                   COALESCE(c.halo_orders, 0)  AS halo_orders,
                   COALESCE(c.halo_units, 0)   AS halo_units,
                   COALESCE(c.halo_revenue, 0) AS halo_revenue,
                   COALESCE(c.halo_spend, 0)   AS halo_spend,
                   c.primary_weight,
                   COALESCE(c.ad_spend_vw, 0)  AS ad_spend_vw,
                   c.cost_per_order_vw, c.cost_per_unit_sold_vw, c.roas_vw
            {universe_sql}
            ORDER BY c.{sort_column} DESC NULLS LAST, ctx.master_sku
            LIMIT :limit OFFSET :offset
          ),
        """
        count_sql = f"SELECT COUNT(*) {universe_sql}"

    sql = f"""
      WITH {page_cte}
      -- Windowed per-ad metrics from the materialised insights_daily_by_ad
      -- table (see scripts/refresh_insights_daily_by_ad.py). This
      -- replaces the earlier raw_dump_meta JSONB scan that took 60+s
      -- at 50-row pagination.
      -- The newest day Meta spend has landed for, inside the window.
      -- The window can end today, before today's spend arrives, and a
      -- seven-day rate over six days of data would read a seventh low.
      recent AS (
        SELECT MAX(day) AS last_day
          FROM public.insights_daily_by_ad
         WHERE day >= (SELECT lo FROM bounds)
           AND day <= (SELECT hi FROM bounds)
      ),
      insights_windowed AS (
        SELECT
          ad_id,
          SUM(spend)      AS spend,
          SUM(conv_value) AS conv_value,
          SUM(ncp_count)  AS ncp_count,
          -- The last seven days with spend data, for Spend/Day.
          SUM(spend) FILTER (WHERE day > (SELECT last_day FROM recent) - 7) AS spend_7d
        FROM public.insights_daily_by_ad
        WHERE day >= (SELECT lo FROM bounds)
          AND day <= (SELECT hi FROM bounds)
        GROUP BY ad_id
      ),
      -- Ads that drove UTM-attributed orders for each master SKU inside
      -- the picked window (2026-09-02). Same allocation logic as
      -- refresh_cpis_utm.py, except we skip revenue-proportional
      -- weighting -- we just want the SET of ad_ids that touched each
      -- SKU, then SUM their windowed spend from insights_windowed.
      -- This is the *real* answer to "how much did I spend on ads
      -- that reached buyers of this SKU?" -- unlike name_matched_spend
      -- which only catches ads NAMED after the SKU (~10% of spend).
      -- Note: this deliberately double-counts across SKUs -- an ad
      -- driving SMCP + SDCP orders counts 100% of its spend for BOTH
      -- SKUs. That's the intent: this is an affinity metric, not a
      -- portfolio-share allocation (ad_spend column below is the
      -- allocation-aware one).
      utm_sku_ads AS (
        -- (day, master_sku, ad_id) tuples: which ads drove orders for
        -- which SKUs on which days. The `day` dimension is crucial for
        -- the day-scoped spend calc below -- an ad's Meta spend counts
        -- for a SKU only on the days that ad actually drove SKU orders.
        --
        -- Read from the materialised mapping
        -- (scripts/refresh_cpis_sku_ad_daily.py). This was a
        --   FROM shopify_orders so,
        --        LATERAL jsonb_array_elements(so.line_items->'edges')
        -- over the whole picked window, which detoasted and exploded
        -- every order's line_items on every request: 24s of this
        -- endpoint's 26s, to rebuild a mapping that only changes when
        -- orders arrive. The script carries the same SKU parse and the
        -- same utm_content predicate, so the tuples are identical.
        SELECT day, master_sku, ad_id
          FROM public.cpis_sku_ad_daily
         WHERE day >= (SELECT lo FROM bounds)
           AND day <= (SELECT hi FROM bounds)
           {utm_sku_ads_guard}
      ),
      utm_ads AS (
        -- Day-scoped spend rollup (2026-09-02): join each
        -- (sku, day, ad_id) tuple to that ad's spend ON THAT
        -- SPECIFIC DAY. Sum per SKU.
        -- Effect: an ad's Meta spend on Wednesday counts for SMCP
        -- ONLY IF Wednesday's SMCP orders had this ad in utm_content.
        -- Days where the ad ran but drove no SKU orders -> excluded.
        SELECT usa.master_sku,
               COUNT(DISTINCT usa.ad_id)          AS utm_matched_ads,
               -- The same ads counted as the assets they run. One map
               -- row per ad, so the join cannot fan the sums out.
               COUNT(DISTINCT am.asset_id)        AS utm_matched_assets,
               COALESCE(SUM(idba.spend), 0)       AS utm_matched_spend,
               COALESCE(SUM(idba.ncp_count), 0)   AS utm_matched_ncp,
               COALESCE(SUM(idba.conv_value), 0)  AS utm_matched_conv_value
        FROM utm_sku_ads usa
        LEFT JOIN public.insights_daily_by_ad idba
          ON idba.ad_id = usa.ad_id
         AND idba.day   = usa.day
        LEFT JOIN public.ad_asset_map am ON am.ad_id = usa.ad_id
        GROUP BY usa.master_sku
      ),
      -- WHICH ADS CARRY A SKU'S CODE IN THEIR NAME.
      --
      -- Three rules have been tried here. The first two were wrong in
      -- opposite directions, so the shape below is deliberate.
      --
      -- NOT a bare substring: `SDFS` appears inside `SDFSK_GRWM_DEC23`,
      -- and crediting it there is what `cpis_by_sku` still does, worth
      -- Rs 4.36 Cr of spend charged to SKUs never advertised.
      --
      -- NOT \\y..\\y either. Postgres treats `_` as a WORD character,
      -- so \\ySDFSK\\y did not match `SDFSK_GRWM_DEC23` -- an ad plainly
      -- named for that SKU. Measured 2026-10-22 over the 30 days to
      -- 2026-10-21 that cost Rs 33,45,795: Rs 60,80,028 found against
      -- Rs 94,25,823 available.
      --
      -- So: bounded on [^A-Za-z0-9], and the SKU may carry a 0-2 letter
      -- COLOUR CODE. SMFSK's largest ads are `PDP-SMFSKEC_...` and
      -- `SMFSKRT/...`; without the colour code SMFSK read Rs 93,924
      -- against Meta's Rs 2,04,081 -- 46% of the truth.
      --
      -- Colour tolerance ALONE is unsafe, because `SDFS` + `K` is itself
      -- a legal colour code. Measured across the seven nested families
      -- it would misattribute Rs 12.8 L, Rs 6,20,266 of it SDFSK's
      -- entire spend landing on SDFS. Hence name_match: when several
      -- SKUs match one ad, only the longest of a nested family is
      -- credited. Unrelated SKUs on a multi-SKU ad all survive.
      --
      -- Built as a CTE, NOT as a correlated NOT EXISTS in the join. The
      -- correlated form re-runs the regex per candidate row and cost
      -- 83,661 blocks against this shape's 14,034 -- measured, and
      -- 10,026 for the version before colour codes.
      name_cand AS (
        -- The WHOLE catalogue, not just this page: longest-match has to
        -- see a longer SKU even when the page does not show it.
        SELECT s.master_sku, al.ad_id
          FROM public.cpis_sku_context s
          JOIN ad_lifecycle al
            ON al.ad_name ~* ('(^|[^A-Za-z0-9])' || s.master_sku
                              || '[A-Z]?[A-Z]?([^A-Za-z0-9]|$)')
      ),
      name_match AS (
        SELECT c.master_sku, c.ad_id
          FROM name_cand c
         WHERE NOT EXISTS (
                 SELECT 1 FROM name_cand o
                  WHERE o.ad_id = c.ad_id
                    AND length(o.master_sku) > length(c.master_sku)
                    AND position(c.master_sku in o.master_sku) > 0)
      ),
      -- 2026-08-31 fix: metrics are now WINDOWED via insights_windowed
      -- above -- SUMs are of ONLY the daily insight rows that fall
      -- inside the picked window. Matches Creative Testing / Ads
      -- Analyse's own windowed spend so a merchant can reconcile
      -- values across sections.
      name_ads AS (
        SELECT p.master_sku,
               COUNT(DISTINCT al.ad_id)                          AS name_matched_ads,
               COALESCE(SUM(iw.spend), 0)                        AS name_matched_spend,
               COALESCE(SUM(iw.ncp_count), 0)                    AS name_matched_ncp,
               COALESCE(SUM(iw.conv_value), 0)                   AS name_matched_conv_value,
               COUNT(DISTINCT al.ad_id) FILTER (
                 WHERE al.ad_effective_status = 'ACTIVE'
               )                                                 AS active_creative_count,
               COUNT(DISTINCT al.ad_id) FILTER (
                 WHERE al.ad_effective_status = 'ACTIVE'
                   AND al.category IN ('Winner', 'Incremental Winner')
               )                                                 AS winning_creative_count,
               -- Asset level: the same three counts over the assets
               -- those ads run. An ad with no mapped asset counts in none.
               COUNT(DISTINCT am.asset_id)                       AS name_matched_assets,
               COUNT(DISTINCT am.asset_id) FILTER (
                 WHERE al.ad_effective_status = 'ACTIVE'
               )                                                 AS active_asset_count,
               COUNT(DISTINCT am.asset_id) FILTER (
                 WHERE al.ad_effective_status = 'ACTIVE'
                   AND al.category IN ('Winner', 'Incremental Winner')
               )                                                 AS winning_asset_count,
               -- Every named ad, paused or not: an ad paused yesterday
               -- still spent this week, and one active now may have
               -- started this week.
               COALESCE(SUM(iw.spend_7d), 0)                     AS recent_spend_7d
        FROM page p
        LEFT JOIN name_match nm ON nm.master_sku = p.master_sku
        LEFT JOIN ad_lifecycle al ON al.ad_id = nm.ad_id
        LEFT JOIN insights_windowed iw
          ON iw.ad_id = al.ad_id
        LEFT JOIN public.ad_asset_map am ON am.ad_id = al.ad_id
        GROUP BY p.master_sku
      ),
      -- Per-SKU untested-asset counts. Merchant lens: "for SKU SDCP,
      -- how many briefed-but-unused videos / graphics do I still have
      -- in the pipeline?"
      --
      -- UNTESTED MEANS NO AD EVER RESOLVED TO THE ASSET -- the same
      -- rule /untested uses. It used to read each register's OWN
      -- bookkeeping column (content_asset_register.ad_id IS NULL,
      -- content_graphic_register.computed_is_tested = false), which
      -- reports an asset untested whenever the content workflow simply
      -- never wrote the link back, even though its id appears verbatim
      -- in a live ad's name. Measured 2026-09-26:
      --
      --     video     788 -> 581   213 had demonstrably run (27%)
      --     graphic   698 -> 517   196 had demonstrably run (28%)
      --
      -- The two sections disagreed by that much on the same question,
      -- which is worse than either number alone: the backlog here read
      -- a quarter larger than the backlog on the tab built to show it.
      --
      -- It also counts the SAME POPULATION /untested does: assets the
      -- register holds a link for. An asset with no file cannot be put
      -- in an ad, so counting it as backlog asks someone to action work
      -- that has nothing to action. /untested made that scope explicit
      -- on 2026-09-25 and this is the other half of the same change --
      -- without it the two tabs still answer differently, just by a
      -- smaller margin than the rule alone accounted for.
      --
      --   * video    -- content_asset_register, link_to_asset, SKU from
      --                 split_part(planning_nomenclature, '_', 1)
      --   * graphic  -- content_graphic_register, first of
      --                 link_1/2/3 or creative, SKU from the
      --                 pre-populated `product` column, falling back to
      --                 split_part(nomenclature, '_', 1)
      --   * inf.     -- NOT COUNTED PER SKU and still 0 here. SIF-<n>
      --                 nomenclature carries no product code, so there
      --                 is nothing to join on; 13,429 posts are
      --                 genuinely untested and none of them can be
      --                 attributed to a SKU. The Untested Assets tab
      --                 owns that number.
      untested_by_sku AS (
        SELECT master_sku,
               COUNT(*) FILTER (WHERE media = 'video')      AS untested_video_ct,
               COUNT(*) FILTER (WHERE media = 'graphic')    AS untested_graphic_ct,
               COUNT(*) FILTER (WHERE media = 'influencer') AS untested_influencer_ct
        FROM (
          SELECT
            'video'::text AS media,
            NULLIF(split_part(COALESCE(car.planning_nomenclature, ''), '_', 1), '') AS master_sku
          FROM public.content_asset_register car
          WHERE btrim(COALESCE(car.link_to_asset, '')) <> ''
            AND NOT EXISTS (
              SELECT 1 FROM public.ad_asset_map m WHERE m.asset_id = car.asset_id)
          UNION ALL
          SELECT
            'graphic'::text,
            COALESCE(
              NULLIF(cgr.product, ''),
              NULLIF(split_part(COALESCE(cgr.nomenclature, ''), '_', 1), '')
            )
          FROM public.content_graphic_register cgr
          WHERE btrim(COALESCE(cgr.link_1, cgr.link_2, cgr.link_3,
                               cgr.creative, '')) <> ''
            AND NOT EXISTS (
              SELECT 1 FROM public.ad_asset_map m WHERE m.asset_id = cgr.requisition_id)
          -- Influencer left out of the union: no per-SKU derivation.
          -- Frontend surfaces the global total separately.
        ) u
        WHERE master_sku IS NOT NULL
        GROUP BY master_sku
      ),
      -- Assets that HAVE run but spent nothing in the picked window:
      -- proven creative sitting idle. The merchant question is the
      -- mirror of the untested columns -- not "what have I never
      -- tried?" but "what worked once and is not running now?"
      --
      -- The SKU comes from the ad the asset ran under, not from the
      -- asset's own nomenclature. That is what makes an INFLUENCER
      -- count possible here when the untested columns cannot have one:
      -- SIF-<n> carries no product code, but the ad that ran the post
      -- does, and a tested asset always has an ad by definition.
      --
      -- Zero spend, not absence: an asset whose ads exist but recorded
      -- no spend in these dates is idle, which is the finding. The
      -- LEFT JOIN keeps ads with no insights row at all, and those sum
      -- to zero, which is the same state.
      asset_media AS (
        SELECT asset_id AS aid, 'video'::text AS media
          FROM public.content_asset_register WHERE asset_id IS NOT NULL
        UNION ALL
        SELECT requisition_id, 'video'
          FROM public.content_iterated_register WHERE requisition_id IS NOT NULL
        UNION ALL
        SELECT requisition_id, 'graphic'
          FROM public.content_graphic_register WHERE requisition_id IS NOT NULL
        UNION ALL
        SELECT post_id, 'influencer'
          FROM public.content_influencer_posts WHERE post_id IS NOT NULL
      ),
      asset_window_spend AS (
        SELECT am.aid, am.media, COALESCE(SUM(i.spend), 0) AS spend
          FROM asset_media am
          JOIN public.ad_asset_map map ON map.asset_id = am.aid
          -- Reuse the identical per-ad window sum instead of expanding
          -- every asset into all of its daily rows and summing again.
          LEFT JOIN insights_windowed i ON i.ad_id = map.ad_id
         GROUP BY am.aid, am.media
      ),
      asset_sku AS (
        SELECT DISTINCT am.aid, am.media, p.master_sku
          FROM asset_media am
          JOIN public.ad_asset_map map ON map.asset_id = am.aid
          JOIN ad_lifecycle al ON al.ad_id = map.ad_id
          JOIN name_match nm ON nm.ad_id = al.ad_id
          JOIN page p ON p.master_sku = nm.master_sku
      ),
      tested_idle_by_sku AS (
        SELECT sk.master_sku,
               COUNT(*) FILTER (WHERE sk.media = 'video')      AS tested_idle_video_ct,
               COUNT(*) FILTER (WHERE sk.media = 'graphic')    AS tested_idle_graphic_ct,
               COUNT(*) FILTER (WHERE sk.media = 'influencer') AS tested_idle_influencer_ct
          FROM asset_sku sk
          JOIN asset_window_spend w ON w.aid = sk.aid AND w.media = sk.media
         WHERE w.spend = 0
         GROUP BY sk.master_sku
      ),
      -- Window length in days so the frontend doesn't have to know
      -- window_key -> length mapping. Same for every row.
      window_days AS (
        SELECT (hi - lo + 1) AS n_days FROM bounds
      ),
      -- Sparkline is served lazily via /cpis-utm/spend-trends so the main
      -- table stays fast (< 2s). This CTE returns NULLs from the join
      -- so the schema stays stable; the client fetches the actual daily
      -- series per visible row in parallel after mount.
      spend_trend AS (
        SELECT
          master_sku,
          NULL::jsonb   AS spend_trend_current,
          NULL::numeric AS spend_trend_prev_total
        FROM page
      ),
      -- ---------------------------------------------------------------
      -- SKU context: precomputed, not derived per request.
      --
      -- These five CTEs used to be TEN, and they did real work on every
      -- single call: a JSONB unnest of the whole Shopify products dump
      -- (product_sku_map -> product_variants -> variant_stock ->
      -- stock_ctx / stock_by_size_ctx / products_ctx) plus a 30-day
      -- slice of shopify_inventory (inv_window -> inv_daily ->
      -- velocity_ctx). None of it depends on window, search, sort,
      -- pagination or date range -- every filter change recomputed the
      -- identical 97 rows. Measured live 2026-09-04:
      --
      --     30d shopify_inventory slice   264,613 rows   10,815 ms warm
      --     products JSONB unnest           7,642 rows      553 ms
      --     the page itself                    74 rows        6 ms
      --
      -- Eleven seconds per keystroke to rebuild a 97-row answer that
      -- only moves when the silver layer refreshes. It now lives in
      -- public.cpis_sku_context, rebuilt by
      -- scripts/refresh_cpis_sku_context.py in the same pipeline as the
      -- silver tables it reads.
      --
      -- Kept as CTEs with their original names and columns so the big
      -- SELECT below is untouched -- Postgres inlines these to plain
      -- lookups on a 97-row table. Verified live: all 97 SKUs match the
      -- old inline computation on units_in_stock, both in-stock rates,
      -- price ladder, variant_count, units_sold_30d, oos_pct and
      -- stock_by_size, with zero differences.
      --
      -- If you change a formula here, change it in
      -- refresh_cpis_sku_context.py -- that script is now the only place
      -- these numbers are computed.
      -- ---------------------------------------------------------------
      products_ctx AS (
        SELECT master_sku, product_name, product_type_count, variant_count,
               available_variant_count, price_min, price_max
        FROM public.cpis_sku_context
      ),
      stock_ctx AS (
        SELECT master_sku, units_in_stock, variant_total_ct, variant_in_stock_ct,
               variant_in_stock_rate, size_total_ct, size_in_stock_ct, size_in_stock_rate
        FROM public.cpis_sku_context
      ),
      stock_by_size_ctx AS (
        SELECT master_sku, stock_by_size FROM public.cpis_sku_context
      ),
      velocity_ctx AS (
        SELECT master_sku, units_sold_30d, avg_daily_units, variant_days,
               oos_variant_days, oos_pct, oos_days_30
        FROM public.cpis_sku_context
      ),
      products_as_of AS (
        -- One value for the whole table (the products snapshot stamp),
        -- stored per row. MAX collapses it back to the single scalar the
        -- old CTE produced.
        SELECT MAX(inventory_as_of) AS inventory_as_of FROM public.cpis_sku_context
      )
      SELECT p.master_sku, p.window_key, p.window_from, p.window_to,
             -- Product-context group (SKU-primary attribution basis)
             pc.product_name,
             CASE
               WHEN LEFT(p.master_sku, 2) = 'SD' THEN 'Women'
               WHEN LEFT(p.master_sku, 2) = 'SM' THEN 'Men'
               WHEN LEFT(p.master_sku, 2) = 'SU' THEN 'Unisex'
               ELSE NULL
             END                        AS category,
             pc.product_type_count::integer,
             pc.price_min,
             pc.price_max,
             pc.variant_count::integer,
             pc.available_variant_count::integer,
             -- Name-matched (primary attribution signal)
             na.name_matched_ads,
             na.name_matched_spend,
             na.name_matched_ncp,
             -- UTM-matched (2026-09-02): ad_ids seen in this SKU's
             -- UTM-attributed orders, their windowed spend.
             ua.utm_matched_ads::integer AS utm_matched_ads,
             ua.utm_matched_spend        AS utm_matched_spend,
             ua.utm_matched_ncp          AS utm_matched_ncp,
             CASE WHEN COALESCE(na.name_matched_spend, 0) > 0
                  THEN na.name_matched_conv_value / na.name_matched_spend
                  ELSE NULL END AS name_matched_roas_lifetime,
             -- NC ROAS: approximate the revenue attributable to
             -- NEW-customer purchases as (ncp * avg_order_value from
             -- last-click UTM), divided by spend. Uses attributed_orders
             -- and attributed_revenue from cpis_by_sku_utm as the AOV
             -- source (the true "revenue per new customer" isn't in
             -- ad_lifecycle -- Meta only exposes it inside JSONB blobs).
             CASE
               WHEN COALESCE(na.name_matched_spend, 0) > 0
                AND COALESCE(p.attributed_orders, 0) > 0
               THEN (na.name_matched_ncp * (p.attributed_revenue / p.attributed_orders))
                    / na.name_matched_spend
               ELSE NULL
             END AS name_matched_nc_roas,
             na.active_creative_count::integer,
             na.winning_creative_count::integer,
             na.name_matched_assets::integer,
             ua.utm_matched_assets::integer AS utm_matched_assets,
             na.active_asset_count::integer,
             na.winning_asset_count::integer,
             -- Current burn: the last seven days of spend over seven,
             -- or over the window's length when it is shorter. It was
             -- 30 days of spend on ads active TODAY over 30, which read
             -- six times high for a product whose spend had fallen and
             -- dropped every ad paused since.
             na.recent_spend_7d / NULLIF(LEAST(7, wd.n_days), 0)
                                          AS active_spend_per_day,
             -- Last-click AOV: BASKET value per attributed order.
             --
             -- This divided attributed_revenue, which is only this
             -- SKU's own lines -- so a column labelled "average order
             -- value" was reporting average SKU value per order and
             -- came out below the real basket on every mixed order.
             -- order_revenue counts each order's full value once.
             CASE WHEN COALESCE(p.attributed_orders, 0) > 0
                  THEN COALESCE(p.order_revenue, p.attributed_revenue)
                       / p.attributed_orders
                  ELSE NULL END           AS lc_avg_order_value,
             -- Avg qty of THIS SKU per attributed order
             CASE WHEN COALESCE(p.attributed_orders, 0) > 0
                  THEN p.attributed_units::numeric / p.attributed_orders
                  ELSE NULL END           AS lc_avg_qty_per_order,
             st.spend_trend_current::text AS spend_trend_current_json,
             st.spend_trend_prev_total    AS spend_trend_prev_total,
             -- Inventory (Shopify products.variants.inventoryQuantity)
             sc.units_in_stock::integer,
             sc.variant_total_ct::integer,
             sc.variant_in_stock_ct::integer,
             sc.variant_in_stock_rate,
             sc.size_total_ct::integer,
             sc.size_in_stock_ct::integer,
             sc.size_in_stock_rate,
             sbs.stock_by_size,
             -- MapleMonk inventory-planning (variant-latest per master)
             mm.as_of_date       AS mm_as_of_date,
             mm.variant_ct       AS mm_variant_ct,
             mm.current_stock::integer    AS mm_current_stock,
             mm.total_inprogress::integer AS mm_total_inprogress,
             mm.daily_quantity   AS mm_daily_quantity,
             mm.t45_quantity     AS mm_t45_quantity,
             mm.total_sales_45d  AS mm_total_sales_45d,
             mm.doq_7            AS mm_doq_7,
             mm.doq_15           AS mm_doq_15,
             mm.doq_30           AS mm_doq_30,
             mm.doq_45           AS mm_doq_45,
             mm.doq_90           AS mm_doq_90,
             mm.doq_365          AS mm_doq_365,
             mm.doq_7_30         AS mm_doq_7_30,
             mm.doq_30_45        AS mm_doq_30_45,
             mm.weighted_doq_45  AS mm_weighted_doq_45,
             mm.weightage_doq    AS mm_weightage_doq,
             mm.monthly_doq      AS mm_monthly_doq,
             mm.yearly_doq       AS mm_yearly_doq,
             mm.v_doq            AS mm_v_doq,
             mm.oos_days_30      AS mm_oos_days_30,
             mm.oos_days_90      AS mm_oos_days_90,
             mm.lead_time        AS mm_lead_time,
             mm.buffer_days      AS mm_buffer_days,
             -- Business-model columns (2026-09-03, matches ops sheet).
             -- 2026-09-04: Selling Price moved OFF MapleMonk/BigQuery
             -- (mm.shopify_sp_max) ONTO Shopify -- products.variants[].price,
             -- the same variant rows the Price range column comes from.
             -- MapleMonk's shopify_sp_* was a mirror of this number
             -- taken through BigQuery, so it lagged the store and could
             -- disagree with the Price column sitting right beside it.
             -- Reading Shopify directly removes both problems.
             --
             -- Rule preserved from the MM version: prefer the TOP of the
             -- variant price ladder (what a customer sees for the
             -- most-tagged variant), falling back to the bottom so a SKU
             -- with a single price still gets a value. price_max is only
             -- NULL when price_min is too, but the COALESCE keeps the
             -- intent explicit.
             --
             -- Every column below derives from that one Shopify number,
             -- so the whole cost model is Shopify-sourced. Percentages
             -- are the ops sheet's fixed-rate assumptions, not measured
             -- per-SKU costs -- see the class docstring.
             COALESCE(pc.price_max, pc.price_min) AS selling_price,
             COALESCE(pc.price_max, pc.price_min) * 0.35 AS cogs,
             -- Model constant (100% - 35% COGS), not derived from any
             -- source column -- stays fixed whatever the price source.
             65.0::numeric                        AS gross_margin_pct,
             COALESCE(pc.price_max, pc.price_min) * 0.55 AS contribution_margin,
             COALESCE(pc.price_max, pc.price_min) * 0.10 AS logistics_return,
             -- DoQ (Daily Order Quantity) -- mean units sold per day
             -- over the trailing 30 days, from Shopify's own daily
             -- inventory grain. Replaces MapleMonk's doq_30 as the
             -- planning rate. Total DOH below is exactly
             -- inventory / DoQ.
             vc.avg_daily_units                              AS daily_order_qty,
             vc.units_sold_30d::integer                      AS units_sold_30d,
             pa.inventory_as_of                              AS inventory_as_of,
             -- In-Process DOQ: days the incoming pipeline covers at the
             -- trailing 30-day sales rate. The numerator stays
             -- MapleMonk's -- Shopify has no concept of stock on a
             -- purchase order, so total_inprogress has no Shopify
             -- equivalent to move to. The DIVISOR is now the real rate
             -- (see velocity_ctx); it used to be MapleMonk's
             -- daily_quantity, i.e. today's orders alone.
             CASE WHEN vc.avg_daily_units > 0
                  THEN mm.total_inprogress::numeric / vc.avg_daily_units
                  END                                       AS ip_doq,
             -- Total DOH: days the stock on hand covers at that same
             -- rate. Numerator is the Shopify units_in_stock the table
             -- actually displays -- it used to be MapleMonk's
             -- current_stock, so Total DOH was computed against a stock
             -- figure the merchant could not see and which no longer
             -- matched the Units in Stock column beside it.
             CASE WHEN vc.avg_daily_units > 0
                  THEN sc.units_in_stock::numeric / vc.avg_daily_units
                  END                                       AS total_doh,
             -- Out-of-stock rate over the trailing 30 days -- share of
             -- variant-days closed with no sellable stock. See
             -- velocity_ctx for why the MapleMonk version was wrong.
             vc.oos_pct                                      AS oos_pct,
             -- Depth, not breadth: days the worst variant was out of
             -- stock in the trailing 30. Was mm.oos_days_30 until the
             -- BigQuery pull behind it was dropped and it froze at
             -- 2026-10-01; same derivation, now off shopify_inventory.
             vc.oos_days_30                                  AS oos_days_30,
             -- Tentative replenish date: today + lead_time. Naive
             -- projection -- assumes replenishment kicks off right now
             -- and lead-time is a straight-line delay from PO to stock.
             CASE WHEN mm.lead_time IS NOT NULL
                  THEN CURRENT_DATE + mm.lead_time::integer
                  END                                       AS tentative_replenish_date,
             -- Halo Sale %: halo orders as a fraction of (primary + halo)
             -- attributed orders. High halo % = SKU rides along in
             -- baskets rather than being the reason for the sale.
             CASE WHEN COALESCE(p.attributed_orders, 0) + COALESCE(p.halo_orders, 0) > 0
                  THEN COALESCE(p.halo_orders, 0)::numeric
                       / (COALESCE(p.attributed_orders, 0) + COALESCE(p.halo_orders, 0))
                       * 100
                  END                                       AS halo_sale_pct,
             -- Pipeline available to test: video + graphic backlog
             -- (influencer excluded -- no per-SKU derivation).
             (COALESCE(ubs.untested_video_ct, 0)
              + COALESCE(ubs.untested_graphic_ct, 0))::integer AS pipeline_avail_to_test,
             -- Return metrics (from master_sku_returns silver, joined
             -- below by (master_sku, window_key)).
             ret.return_rate_pct                        AS return_rate_pct,
             ret.units_returned::integer                AS return_units,
             ret.refund_value                           AS refund_value,
             -- Net ROAS = gross ROAS * (1 - return_rate/100). Rough
             -- model: assumes returned units get their revenue fully
             -- refunded and ad spend is fully sunk.
             CASE
               WHEN p.ad_spend > 0 AND ret.return_rate_pct IS NOT NULL
               THEN p.attributed_revenue * (1 - ret.return_rate_pct / 100.0) / p.ad_spend
               WHEN p.ad_spend > 0
               THEN p.attributed_revenue / p.ad_spend
               ELSE NULL
             END                                        AS net_roas,
             -- Per-SKU untested-asset counts (see untested_by_sku CTE
             -- for derivation). Influencer is 0 for every SKU because
             -- its nomenclature carries no product code; frontend shows
             -- a footer note with the global count so it isn't hidden.
             COALESCE(tib.tested_idle_video_ct,      0)::integer AS tested_idle_video_ct,
             COALESCE(tib.tested_idle_graphic_ct,    0)::integer AS tested_idle_graphic_ct,
             COALESCE(tib.tested_idle_influencer_ct, 0)::integer AS tested_idle_influencer_ct,
             COALESCE(ubs.untested_video_ct,      0)::integer AS untested_video_ct,
             COALESCE(ubs.untested_graphic_ct,    0)::integer AS untested_graphic_ct,
             COALESCE(ubs.untested_influencer_ct, 0)::integer AS untested_influencer_ct,
             -- Creative-testing cadence rule (merchant-defined,
             -- 2026-09-03): 1 fresh creative should be tested per week
             -- per 1L (100,000) of weekly name-matched spend. So a SKU
             -- burning 5L / week needs 5 tests to keep the funnel
             -- healthy. Weekly rate normalises across window lengths
             -- (7d / 30d / 90d / custom) so the requirement stays
             -- comparable regardless of the picked date range.
             CASE WHEN wd.n_days > 0 AND na.name_matched_spend IS NOT NULL
                  THEN na.name_matched_spend * 7.0 / wd.n_days
                  ELSE NULL END                              AS weekly_ad_spend,
             CASE WHEN wd.n_days > 0 AND COALESCE(na.name_matched_spend, 0) > 0
                  THEN FLOOR(na.name_matched_spend * 7.0 / wd.n_days / 100000.0)::integer
                  ELSE 0 END                                 AS required_creatives_per_week,
             -- UTM-attributed (secondary comparison)
             p.attributed_orders, p.attributed_units, p.attributed_revenue,
             p.order_revenue, p.order_units,
             p.matched_ad_count, p.ad_spend,
             p.cost_per_order, p.cost_per_unit_sold, p.roas,
             p.halo_orders, p.halo_units, p.halo_revenue, p.halo_spend,
             p.primary_weight,
             p.ad_spend_vw, p.cost_per_order_vw, p.cost_per_unit_sold_vw, p.roas_vw,
             CASE WHEN COALESCE(p.attributed_units, 0) > 0
                  THEN p.attributed_revenue / p.attributed_units
                  ELSE NULL END AS avg_selling_price
      FROM page p
      LEFT JOIN name_ads na    USING (master_sku)
      LEFT JOIN utm_ads  ua    USING (master_sku)
      LEFT JOIN untested_by_sku ubs USING (master_sku)
      LEFT JOIN tested_idle_by_sku tib USING (master_sku)
      -- Return metrics from BQ. Pre-filter to a single window inside
      -- the subquery so USING(master_sku) works without ambiguity
      -- against the other joins. Custom date ranges fall back to 30d
      -- as an approximation -- return rate is fairly stable per SKU.
      LEFT JOIN (
        SELECT master_sku, return_rate_pct, units_returned, refund_value
        FROM public.master_sku_returns
        WHERE window_key = COALESCE(NULLIF(:window, ''), '30d')
      ) ret USING (master_sku)
      LEFT JOIN products_ctx pc USING (master_sku)
      LEFT JOIN stock_ctx sc  USING (master_sku)
      LEFT JOIN stock_by_size_ctx sbs USING (master_sku)
      LEFT JOIN velocity_ctx vc USING (master_sku)
      CROSS JOIN products_as_of pa
      LEFT JOIN public.master_sku_inventory_current mm USING (master_sku)
      LEFT JOIN spend_trend st USING (master_sku)
      CROSS JOIN window_days wd
      ORDER BY p.{sort_column} DESC NULLS LAST
    """
    rows_result = await session.execute(text(sql), {**params, "limit": limit, "offset": offset})
    # Parse the spend_trend_current_json string ('[1.2, 3.4, ...]') into
    # a real list before Pydantic validation. Sqlalchemy hands us the
    # jsonb column as a TEXT string here because of the ::text cast we
    # used to keep it out of asyncpg's jsonb-specific decoder path
    # (which sometimes returns a str, sometimes a list depending on
    # driver + version).
    import json as _json
    rows: list[CpisUtmRow] = []
    for r in rows_result:
        row_dict = dict(r._mapping)
        raw = row_dict.pop("spend_trend_current_json", None)
        parsed: list[float] | None = None
        if raw is not None:
            try:
                arr = _json.loads(raw) if isinstance(raw, str) else list(raw)
                # jsonb_agg picks up NULLs from LEFT-JOIN-with-no-match
                # rows -- coerce them to 0.0 so Pydantic doesn't reject
                # a `list[float]` with None elements.
                parsed = [float(v) if v is not None else 0.0 for v in arr]
            except (ValueError, TypeError):
                parsed = None
        row_dict["spend_trend_current"] = parsed

        # Derived here rather than in SQL because the two source
        # branches (cpis_by_sku_utm for presets, cpis_by_sku_daily
        # summed for custom ranges) build their columns separately, and
        # a formula duplicated across both is a formula that drifts.
        if attribution_mode == "equal":
            for field in ("ad_spend_vw", "cost_per_order_vw", "cost_per_unit_sold_vw", "roas_vw"):
                row_dict[field] = None
        _rev = row_dict.get("attributed_revenue") or 0.0
        _be = row_dict.get("contribution_margin")
        for _suffix in ("", "_vw"):
            _spend = row_dict.get(f"ad_spend{_suffix}")
            # ACoS is undefined without revenue, not zero: a SKU that
            # spent and sold nothing has no meaningful ratio, and 0
            # would read as "perfectly efficient".
            row_dict[f"acos{_suffix}"] = (
                float(_spend) / float(_rev) * 100.0
                if _spend is not None and _rev else None
            )
            _cpis = row_dict.get(f"cost_per_unit_sold{_suffix}")
            row_dict[f"headroom{_suffix}"] = (
                float(_be) - float(_cpis)
                if _be is not None and _cpis is not None else None
            )
        row_dict["break_even_cpis"] = _be

        rows.append(CpisUtmRow(**row_dict))

    # `count_sql` was built above alongside `page_cte` to match whichever
    # source we picked (daily vs pre-computed) -- reuse it here.
    total = (await session.execute(text(count_sql), params)).scalar_one()

    # Window bounds for the reconciliation totals: for custom-range
    # requests we already have from_date / to_date in scope; for
    # pre-computed windows we read window_from / window_to off any
    # cpis_by_sku_utm row for the picked window_key (all rows share the
    # same bounds).
    if from_date and to_date:
        wf, wt = from_date, to_date
    else:
        bnds_row = (
            await session.execute(
                text(
                    "SELECT window_from, window_to FROM cpis_by_sku_utm "
                    "WHERE window_key = :window LIMIT 1"
                ),
                {"window": window},
            )
        ).first()
        wf, wt = (bnds_row[0], bnds_row[1]) if bnds_row else (None, None)

    meta_total_spend: float | None = None
    attributed_spend: float | None = None
    untethered_spend: float | None = None
    untethered_ad_unknown: float | None = None
    untethered_lag: float | None = None
    untethered_no_conversion: float | None = None
    spend_through: date | None = None
    attributed_orders_distinct: int | None = None
    placement: dict[str, Any] | None = None
    product_routes: list[dict[str, Any]] | None = None
    if wf and wt:
        # The reconciliation strip is independent of pagination/search.
        # Cache its complete, original population by allocation mode + dates.
        if attribution_mode == "value_weighted":
            rec = dict((await session.execute(text(TOTALS_SQL), {"wf": wf, "wt": wt}))
                       .mappings().one())
        else:
            rec = await _get_cpis_reconciliation(session, wf, wt, window, bool(from_date and to_date))
        meta_total_spend = float(rec["meta_total_spend"] or 0)
        spend_through = rec["spend_through"]
        attributed_orders_distinct = rec["attributed_orders_distinct"]
        attributed_spend = float(rec["attributed_spend"] or 0)
        untethered_spend = max(0.0, meta_total_spend - attributed_spend)
        if attribution_mode == "equal":
            untethered_ad_unknown = min(float(rec["ad_unknown"] or 0), untethered_spend)
            untethered_no_conversion = min(
                float(rec["no_conversion"] or 0), untethered_spend - untethered_ad_unknown
            )
            # Preserve Equal / Order's existing reconciliation. These reasons
            # cannot be reused for the new ad-set/day population; VW reports
            # the unallocated total without inventing a breakdown.
            untethered_lag = max(
                0.0, untethered_spend - untethered_ad_unknown - untethered_no_conversion
            )
            placement = await _get_cpis_placement(
                session, wf, wt, window, bool(from_date and to_date))
            product_routes = await _get_cpis_product_routes(session, wf, wt)

    paid_revenue: float | None = None
    total_revenue: float | None = None
    if wf and wt:
        sold = {r[0]: (float(r[1] or 0), int(r[2] or 0)) for r in (await session.execute(text(
            "SELECT master_sku, SUM(revenue), SUM(units) FROM sku_sales_daily "
            "WHERE day BETWEEN :wf AND :wt GROUP BY master_sku"), {"wf": wf, "wt": wt})).all()}
        for row in rows:
            row.total_revenue, row.total_units = sold.get(row.master_sku, (0.0, 0))
        total_revenue = sum(v[0] for v in sold.values())
        paid_revenue = float((await session.execute(text(
            "SELECT COALESCE(SUM(attributed_revenue), 0) FROM cpis_by_sku_daily "
            "WHERE day BETWEEN :wf AND :wt"), {"wf": wf, "wt": wt})).scalar_one())

    return CpisUtmResponse(
        rows=rows,
        total=total,
        attribution_mode=attribution_mode,
        paid_revenue=paid_revenue,
        total_revenue=total_revenue,
        product_routes=product_routes,
        meta_total_spend=meta_total_spend,
        attributed_spend=attributed_spend,
        untethered_spend=untethered_spend,
        untethered_ad_unknown=untethered_ad_unknown,
        untethered_lag=untethered_lag,
        untethered_no_conversion=untethered_no_conversion,
        spend_through=spend_through,
        attributed_orders_distinct=attributed_orders_distinct,
        **({} if placement is None else {
            "spend_direct": float(placement["spend_direct"]),
            "spend_fallback": float(placement["spend_fallback"]),
            "spend_shared": max(0.0, (attributed_spend or 0.0)
                                - float(placement["spend_direct"])
                                - float(placement["spend_fallback"])),
            "meta_orders": placement["meta_orders"],
            "meta_orders_identified": placement["meta_orders_identified"],
            "meta_revenue_unidentified": float(placement["meta_revenue_unidentified"]),
        }),
    )


class CpisSpendTrendResponse(BaseModel):
    master_sku: str
    window_key: str
    window_from: date | None
    window_to: date | None
    spend_trend_current: list[float]
    spend_trend_prev_total: float | None


class CpisSpendTrendsRequest(BaseModel):
    master_skus: list[str] = Field(min_length=1, max_length=100)
    window: Literal["7d", "30d", "90d"] = "30d"
    from_date: date | None = None
    to_date: date | None = None


class CpisSpendTrendsResponse(BaseModel):
    rows: list[CpisSpendTrendResponse]


@router.post("/cpis-utm/spend-trends", response_model=CpisSpendTrendsResponse)
@cached_analytics(until_nightly=True)
async def get_cpis_utm_spend_trends(
    session: SessionDep, body: CpisSpendTrendsRequest,
) -> CpisSpendTrendsResponse:
    try:
        rows = await get_cpis_spend_trends(
            session, body.master_skus, window=body.window,
            from_date=body.from_date, to_date=body.to_date,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except SpendTrendWindowNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    return CpisSpendTrendsResponse(rows=rows)


class CpisDataFreshnessResponse(BaseModel):
    """Latest date available in each of the underlying tables the CPIS
    endpoint consumes. Frontend uses `max_day` (the newer of the two)
    to cap the date-range picker so the merchant can't pick a "to"
    date that has no data yet."""
    max_meta_day: date | None      # freshest Meta insight day
    max_orders_day: date | None    # freshest Shopify processed_at day
    max_daily_day: date | None     # freshest day in cpis_by_sku_daily
    distinct_skus: int
    computed_at: datetime


class CpisDailyPoint(BaseModel):
    day: date
    #: Every rupee Meta charged that day, across all ads -- not just the
    #: slice that tied to an order. This is the honest "what did the day
    #: cost" figure.
    #:
    ad_spend: float
    #: Orders that day which an ad drove, by last-click UTM. Matched to
    #: the SAME day, so an order placed today against yesterday's spend
    #: sits on today's point, not yesterday's.
    attributed_orders: int


class CpisDailySeriesResponse(BaseModel):
    window_from: date | None
    window_to: date | None
    points: list[CpisDailyPoint]
    #: Series maxima, so the client can label each line's own scale
    #: without re-deriving them from the points.
    max_spend: float
    max_orders: int
    #: Set when the series stops short of the requested end, with the
    #: reason. Meta reports a day in arrears and today's orders are
    #: still arriving, so the last day or two of any range are partial:
    #: plotted, they read as a collapse in both spend and demand on
    #: exactly the days a reader looks at first.
    truncated_to: date | None = None


@router.get("/cpis-utm/daily-series", response_model=CpisDailySeriesResponse)
@cached_analytics(until_nightly=True)
async def get_cpis_utm_daily_series(
    session: SessionDep,
    window: str = Query(default="30d"),
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    attribution_mode: Literal["equal", "value_weighted"] = Query(default="equal"),
) -> CpisDailySeriesResponse:
    """Daily ad spend beside the orders it is credited with.

    One row per day, so the shape of the two can be read against each
    other: does a heavier spend day actually produce more orders?

    The two series come from different places on purpose.

      ad_spend           insights_daily_by_ad, summed over every ad.
                         Meta's own charge for the day, whether or not
                         it tied to anything. Ad grain, the same as the
                         headline tile -- all three grains now agree
                         with Meta's account-level total; see the note
                         in _cpis_reconciliation_sql.
      attributed_orders  cpis_by_sku_daily, summed over every SKU.
                         Orders that day credited to an ad.

    They are therefore NOT two views of one number and the ratio between
    them is not a conversion rate: the spend line includes prospecting
    that will convert later or never, and the order line includes orders
    against earlier days' spend. Same-day matching is what makes the
    comparison legible day by day; it is also why the lines can diverge
    without either being wrong.

    The series stops at the last COMPLETE day: Meta reports a day in
    arrears and today's orders are still arriving, so the newest day or
    two of any range are partial. Plotted, they read as a collapse in
    both spend and demand on exactly the days a reader looks at first.
    `truncated_to` says where it actually ends, so the client can print
    that instead of implying the range it was asked for.

    Days inside that bound are returned even when they are zero, so a
    real gap in delivery reads as a gap rather than as a shorter line.
    """
    if from_date and to_date:
        wf, wt = from_date, to_date
    else:
        row = (await session.execute(
            text("SELECT window_from, window_to FROM cpis_by_sku_utm "
                 "WHERE window_key = :window LIMIT 1"),
            {"window": window},
        )).first()
        wf, wt = (row[0], row[1]) if row else (None, None)

    if not (wf and wt):
        return CpisDailySeriesResponse(window_from=None, window_to=None,
                                       points=[], max_spend=0.0, max_orders=0)

    orders_sql = """
          SELECT day, COALESCE(SUM(attributed_orders), 0) AS attributed_orders
            FROM public.cpis_by_sku_daily
           WHERE day BETWEEN :wf AND :wt GROUP BY day
    """
    if attribution_mode == "value_weighted":
        orders_sql = """
          SELECT day, SUM(orders) AS attributed_orders FROM (
            SELECT day, entity_id, MAX(entity_orders) AS orders
            FROM public.cpis_value_weighted_daily
            WHERE day BETWEEN :wf AND :wt GROUP BY day, entity_id
          ) entities GROUP BY day
        """
    rows = (await session.execute(text(f"""
        WITH days AS (
          -- CAST(), not :wf::date -- SQLAlchemy's bind-parameter
          -- scanner does not see a name followed by '::' and left
          -- both series bounds unbound, which the driver reported
          -- only as a missing parameter for the whole statement.
          SELECT generate_series(CAST(:wf AS date), CAST(:wt AS date),
                                 INTERVAL '1 day')::date AS day
        ),
        spend AS (
          -- Ad grain, same as the headline tile, so this plot and
          -- that number can never drift apart.
          SELECT day, COALESCE(SUM(spend), 0) AS ad_spend
            FROM public.insights_daily_by_ad
           WHERE day BETWEEN :wf AND :wt
           GROUP BY day
        ),
        orders AS (
          {orders_sql}
        )
        SELECT d.day,
               COALESCE(s.ad_spend, 0)::float        AS ad_spend,
               COALESCE(o.attributed_orders, 0)::int AS attributed_orders
          FROM days d
          LEFT JOIN spend  s USING (day)
          LEFT JOIN orders o USING (day)
         WHERE d.day <= (SELECT MAX(day) FROM public.insights_daily_by_ad)
           AND d.day <  CURRENT_DATE
         ORDER BY d.day
    """), {"wf": wf, "wt": wt})).all()

    points = [CpisDailyPoint(day=r.day, ad_spend=r.ad_spend,
                             attributed_orders=r.attributed_orders) for r in rows]
    last = points[-1].day if points else None
    return CpisDailySeriesResponse(
        window_from=wf, window_to=wt, points=points,
        max_spend=max((p.ad_spend for p in points), default=0.0),
        max_orders=max((p.attributed_orders for p in points), default=0),
        truncated_to=last if (last and last < wt) else None,
    )


@router.get("/cpis-utm/data-freshness", response_model=CpisDataFreshnessResponse)
@cached_analytics(until_nightly=True)
async def get_cpis_utm_data_freshness(session: SessionDep) -> CpisDataFreshnessResponse:
    """Cheap freshness probe. Frontend calls this once on mount to set
    the default to_date on the date-range picker to whatever's actually
    available (not "today", which may have no data yet).

    2026-09-04 perf fix: was 9s on prod because MAX(processed_at::date)
    couldn't use the (processed_at) index and forced a full scan of
    shopify_orders. Now we take the raw timestamp MAX (index-friendly)
    and cast in Python, and put every single-row query into a single
    SQL statement so we pay one round-trip instead of four across the
    ~50ms Render->Supabase link.
    """
    row = (
        await session.execute(
            text("""
                SELECT
                  (SELECT MAX(day) FROM insights_daily_by_ad)              AS max_meta,
                  -- MAX(created_at) has a full btree index (0.15s);
                  -- MAX(processed_at) would force a seq scan since its
                  -- index is partial (WHERE utm_content IS NOT NULL).
                  -- created_at is Shopify's original timestamp so
                  -- max_orders_day matches "latest order" as expected.
                  (SELECT MAX(created_at)::date FROM shopify_orders)       AS max_orders,
                  (SELECT MAX(day) FROM cpis_by_sku_daily)                 AS max_daily,
                  (SELECT COUNT(DISTINCT master_sku) FROM cpis_by_sku_daily) AS n_sku
            """)
        )
    ).one()
    return CpisDataFreshnessResponse(
        max_meta_day=row.max_meta,
        max_orders_day=row.max_orders,
        max_daily_day=row.max_daily,
        distinct_skus=int(row.n_sku or 0),
        computed_at=datetime.now(timezone.utc),
    )


# ----------------------------------------------------------------------
# Saturation curve -- real Python computation (not a canned table read):
# fits a power-law diminishing-returns curve (y = a * spend^b) to a set
# of ads' (spend, conversions) points via log-log linear regression.
# b < 1 is the textbook signature of ad-spend saturation -- each
# additional rupee buys fewer incremental conversions than the last; b >=
# 1 means the data doesn't show diminishing returns (or there isn't
# enough spread to tell). Uses the stdlib's `statistics.linear_regression`
# (Python 3.10+) -- no numpy/scipy in this project's venv, and a
# log-log power-law fit doesn't need them (it's ordinary least squares on
# the logged values, which the stdlib already does correctly).
#
# This is deliberately scoped to `ad_lifecycle` -- real per-ad
# lifetime-total spend and conversions, same "as of last sync, not a
# daily series" caveat as everywhere else in this project (see
# ad_lifecycle.py). A per-ad scatter, not a per-day one -- the curve
# describes how conversions scale ACROSS this project's whole roster of
# ads at different spend levels, not one ad's spend ramping over time.
# ----------------------------------------------------------------------

# ----------------------------------------------------------------------
# Untested Assets -- backed by three mirror tables from the legacy CTD
# dashboard, each surfacing a different asset media type:
#
#   * media=video       -> content_asset_register     (untested: ad_id IS NULL)
#   * media=graphic     -> content_graphic_register   (untested: computed_is_tested = false)
#   * media=influencer  -> content_influencer_posts   (untested: computed_is_tested = false)
#
# SKU derivation:
#   * video    -> split_part(planning_nomenclature, '_', 1)
#   * graphic  -> the pre-populated `product` column (fall back to
#                 split_part(nomenclature, '_', 1) if `product` is null)
#   * inf.     -> influencer nomenclature (SIF-<n>-...) doesn't carry a
#                 SKU code -- candidate_master_sku is always null here.
#
# We LEFT JOIN cpis_by_sku_utm (30d) whenever a candidate SKU exists so
# a merchant can prioritise concepts for SKUs already selling. The
# response shape is normalized across the three media types -- the UI
# has a single row renderer with a media-aware column set.
# ----------------------------------------------------------------------


UntestedMedia = Literal["video", "graphic", "influencer"]


class UntestedAssetRow(BaseModel):
    # Row identity + media source
    id: str
    media: UntestedMedia
    # Presentation fields (normalized across the three tables)
    title: str | None                # username (influencer) / product (graphic) / null (video)
    nomenclature: str | None         # planning_nomenclature / nomenclature / nomenclature
    kind: str | None                 # asset_type / graphic_type / content_type
    sub_kind: str | None             # category / audience_type / deliverable_type
    link: str | None                 # link_to_asset / link_1 or creative / post_link
    thumbnail: str | None            # only influencer has one right now
    date_produced: date | None       # date_of_production / asset_date / post_date
    created_at: datetime | None
    #: Ads whose name carries this asset's id. 0 is the definition of
    #: untested, so the column is the filter's own evidence.
    matched_ads: int = 0
    #: Where the asset RECORD came from, which is a different question
    #: from what the asset is:
    #:   database   -- a live Supabase register the team maintains today
    #:   historical -- a Google Sheet from before those registers existed
    #: Kept because the two need reading differently. A database asset
    #: that never ran is a live backlog item someone can still action; a
    #: sheet asset that never ran is mostly archaeology, and its id may
    #: predate the naming convention the matcher relies on.
    origin: str
    #: The specific upstream, for when "historical" is not precise enough.
    source_system: str
    #: EVERY link the register holds for this asset, labelled, in column
    #: order. Was a single COALESCE, which silently dropped link_2,
    #: link_3, `creative` and reference_links on graphics -- those are
    #: usually different cuts of the requisition, not copies of one file.
    links: list[dict] = Field(default_factory=list)
    # SKU mapping + 30d CPIS window enrichment
    candidate_master_sku: str | None
    matched_master_sku: str | None
    sku_attributed_orders: int | None
    sku_ad_spend: float | None
    sku_cost_per_order: float | None


class UntestedAssetsResponse(BaseModel):
    media: UntestedMedia
    total_rows: int
    with_sku_match: int
    without_sku_match: int
    #: The same rows counted by where the record came from, so the UI can
    #: show the live backlog separately from the sheet-era archive.
    from_database: int
    from_historical: int
    #: The register this tab reads, in full -- so "untested" has a
    #: denominator. `matched_assets` is how many ids DO appear in an ad
    #: name, and `matched_ads` is how many ads those account for.
    register_total: int = 0
    matched_assets: int = 0
    matched_ads: int = 0
    #: The DAM population: assets the register actually holds a link
    #: for. This is the denominator that matters operationally -- an
    #: asset with no link cannot be tested, because there is no file to
    #: put in an ad, so counting it as "untested backlog" overstates
    #: what the team can act on.
    dam_total: int = 0
    #: The DAM split. dam_tested + dam_untested == dam_total always.
    dam_tested: int = 0
    dam_untested: int = 0
    #: Register rows with no link at all -- present so dam_total can be
    #: read against the whole register without arithmetic.
    without_link: int = 0
    rows: list[UntestedAssetRow]
    computed_at: datetime


# "Untested" now means: no ad in ad_asset_map ever resolved to this
# asset. It used to mean "the register's own ad_id / computed_is_tested
# column is unset" -- which reported an asset as untested whenever the
# content workflow simply never wrote the link back, even when the
# asset's code appears verbatim in a live ad's name. Measured 2026-09-15
# against the old rule: 26 of 269 video and 9 of 203 graphic assets were
# called untested despite demonstrably having run.
#
# Per-media SQL fragments producing a common column set. Each SELECT
# yields: id, title, nomenclature, kind, sub_kind, link, thumbnail,
# date_produced, created_at, candidate_master_sku (already NULLIF'd).
#: How much of each register has ever matched an ad, so the untested
#: count has a denominator. The register list per media mirrors
#: _UNTESTED_SQL's UNION branches exactly -- video spans two registers.
_UNTESTED_COVERAGE_SQL: dict[str, str] = {
    "video": """
        SELECT COUNT(DISTINCT k.id)                                        AS register_total,
               COUNT(DISTINCT k.id) FILTER (WHERE m.asset_id IS NOT NULL)  AS matched_assets,
               COUNT(m.ad_id)                                              AS matched_ads
          FROM (SELECT asset_id AS id FROM public.content_asset_register
                 WHERE asset_id IS NOT NULL
                UNION
                SELECT requisition_id FROM public.content_iterated_register
                 WHERE requisition_id IS NOT NULL) k
          LEFT JOIN public.ad_asset_map m ON m.asset_id = k.id
    """,
    "graphic": """
        SELECT COUNT(DISTINCT r.requisition_id)                                       AS register_total,
               COUNT(DISTINCT r.requisition_id) FILTER (WHERE m.asset_id IS NOT NULL)  AS matched_assets,
               COUNT(m.ad_id)                                                          AS matched_ads
          FROM public.content_graphic_register r
          LEFT JOIN public.ad_asset_map m ON m.asset_id = r.requisition_id
    """,
    "influencer": """
        SELECT COUNT(DISTINCT r.post_id)                                       AS register_total,
               COUNT(DISTINCT r.post_id) FILTER (WHERE m.asset_id IS NOT NULL)  AS matched_assets,
               COUNT(m.ad_id)                                                   AS matched_ads
          FROM public.content_influencer_posts r
          LEFT JOIN public.ad_asset_map m ON m.asset_id = r.post_id
    """,
}

#: An asset is "in the DAM" when the register holds a link for it.
#: `b.link` is the normalised primary link across the three media --
#: link_to_asset on content_asset_register, edited_link on the iterated
#: video register, link_1/creative on graphics, post_link on influencer
#: posts -- so this is one predicate rather than four.
#:
#: Written once and read by BOTH the has_link filter and the dam_*
#: counts. Two spellings would let the tile say 180 while the filtered
#: table showed a different number, and nothing on screen would say why.
#:
#: An empty string is not a link. The registers are hand-maintained and
#: a cleared cell arrives as '' rather than NULL, so a bare IS NOT NULL
#: counts blanks as assets that have a file.
_HAS_LINK = "(b.link IS NOT NULL AND btrim(b.link) <> '')"

_UNTESTED_SQL: dict[str, str] = {
    "video": """
        SELECT
          car.asset_id                                          AS id,
          NULL::text                                            AS title,
          car.planning_nomenclature                             AS nomenclature,
          car.asset_type                                        AS kind,
          car.category                                          AS sub_kind,
          car.link_to_asset                                     AS link,
          NULL::text                                            AS thumbnail,
          car.date_of_production                                AS date_produced,
          car.created_at                                        AS created_at,
          NULLIF(split_part(COALESCE(car.planning_nomenclature, ''), '_', 1), '')
                                                                AS candidate_master_sku,
          -- Origin is a property of the REGISTER, not of the row: each
          -- register is fed by exactly one upstream system. The live
          -- Supabase projects are where the team records assets TODAY;
          -- the Google Sheets are the era before that, kept because the
          -- ads referencing those ids are still running.
          -- Every link the register holds, not just the first. The
          -- graphics register alone carries link_1..3 plus `creative`
          -- and reference_links, and COALESCE threw four of them away --
          -- which matters because they are often different cuts of the
          -- same requisition, not duplicates of one file.
          (SELECT jsonb_agg(jsonb_build_object('label', l.label, 'url', btrim(l.url))
                            ORDER BY l.ord)
             FROM (VALUES (1, 'Asset', car.link_to_asset), (2, 'Instagram', car.ads_instagram_permalink)) AS l(ord, label, url)
            WHERE l.url IS NOT NULL AND btrim(l.url) <> '')        AS links,
          -- Ads whose name carries this asset's id. Zero IS the
          -- definition of untested, so the column doubles as the
          -- filter's own evidence.
          (SELECT COUNT(*) FROM public.ad_asset_map m
            WHERE m.asset_id = car.asset_id)::int                        AS matched_ads,
          'database'::text                                      AS origin,
          'Supabase · asset-register'::text                     AS source_system
        FROM public.content_asset_register car

        UNION ALL
        -- Iterated video lives in its own register (keyed on a
        -- requisition id, not an asset_id) but reports as media='video'
        -- everywhere else, so it has to be counted here too -- otherwise
        -- "untested video" in the UI would silently exclude a whole
        -- register that the map, the tiles and the tier badge all treat
        -- as video.
        SELECT
          -- Group on requisition_id ALONE. One requisition can have
          -- several cuts (V1, V2) whose edited_by / format / approval
          -- differ, and grouping on those too splits one asset into
          -- several "untested" rows -- which showed up immediately as
          -- 316 against the refresh script's 315.
          cir.requisition_id                                    AS id,
          MIN(cir.edited_by)                                    AS title,
          MIN(cir.nomenclature)                                 AS nomenclature,
          MIN(cir.video_format)                                 AS kind,
          MIN(cir.approval_status)                              AS sub_kind,
          MIN(cir.edited_link)                                  AS link,
          NULL::text                                            AS thumbnail,
          NULL::date                                            AS date_produced,
          NULL::timestamptz                                     AS created_at,
          NULLIF(split_part(MIN(COALESCE(cir.nomenclature, '')), '_', 1), '')
                                                                AS candidate_master_sku,
          -- Every link the register holds, not just the first. The
          -- graphics register alone carries link_1..3 plus `creative`
          -- and reference_links, and COALESCE threw four of them away --
          -- which matters because they are often different cuts of the
          -- same requisition, not duplicates of one file.
          (SELECT jsonb_agg(jsonb_build_object('label', l.label, 'url', btrim(l.url))
                            ORDER BY l.ord)
             FROM (VALUES (1, 'Edited', MIN(cir.edited_link))) AS l(ord, label, url)
            WHERE l.url IS NOT NULL AND btrim(l.url) <> '')        AS links,
          -- Ads whose name carries this asset's id. Zero IS the
          -- definition of untested, so the column doubles as the
          -- filter's own evidence.
          (SELECT COUNT(*) FROM public.ad_asset_map m
            WHERE m.asset_id = cir.requisition_id)::int                        AS matched_ads,
          'historical'::text                                    AS origin,
          'Sheet · Iterated Content'::text                      AS source_system
        FROM public.content_iterated_register cir

        GROUP BY cir.requisition_id

        UNION ALL
        -- "Edited Content": the newer video cuts, a second sheet-era
        -- register alongside Iterated Content. Both are historical, but
        -- they are NAMED apart rather than merged into one bucket --
        -- these ids carry no family prefix (bare 'Feb-97', not
        -- 'ITE-Sep-273'), so when a row looks wrong it matters which
        -- sheet it came from.
        SELECT
          -- Grouped on requisition_id alone, for the same reason as the
          -- iterated branch above: one requisition can hold several cuts
          -- whose editor and format differ, and grouping on those too
          -- would split one asset into several "untested" rows.
          cec.requisition_id                                    AS id,
          MIN(cec.edited_by)                                    AS title,
          MIN(cec.nomenclature)                                 AS nomenclature,
          MIN(cec.video_format)                                 AS kind,
          MIN(cec.approval_status)                              AS sub_kind,
          MIN(cec.edited_link)                                  AS link,
          NULL::text                                            AS thumbnail,
          -- The sheet stores completion as dd/mm/yyyy TEXT. Converted
          -- only when it matches that shape: a bare to_date() would
          -- raise on the first hand-typed cell and take the whole
          -- Untested Assets tab down with it.
          (CASE WHEN MIN(cec.date_of_completion) ~ '^[0-9]{2}/[0-9]{2}/[0-9]{4}$'
                THEN to_date(MIN(cec.date_of_completion), 'DD/MM/YYYY') END)
                                                                AS date_produced,
          NULL::timestamptz                                     AS created_at,
          NULLIF(split_part(MIN(COALESCE(cec.nomenclature, '')), '_', 1), '')
                                                                AS candidate_master_sku,
          (SELECT jsonb_agg(jsonb_build_object('label', l.label, 'url', btrim(l.url))
                            ORDER BY l.ord)
             FROM (VALUES (1, 'Edited', MIN(cec.edited_link))) AS l(ord, label, url)
            WHERE l.url IS NOT NULL AND btrim(l.url) <> '')        AS links,
          -- Counts BOTH branches the map writes for this register --
          -- asset_id and nomenclature -- because both record the same
          -- requisition_id as asset_id. Counting one would under-report
          -- and park tested assets in the untested list.
          (SELECT COUNT(*) FROM public.ad_asset_map m
            WHERE m.asset_id = cec.requisition_id)::int                        AS matched_ads,
          'historical'::text                                    AS origin,
          'Sheet · Edited Content'::text                        AS source_system
        FROM public.content_edited_content cec

        GROUP BY cec.requisition_id
    """,
    "graphic": """
        SELECT
          cgr.requisition_id                                    AS id,
          cgr.product                                           AS title,
          cgr.nomenclature                                      AS nomenclature,
          cgr.graphic_type                                      AS kind,
          cgr.audience_type                                     AS sub_kind,
          COALESCE(cgr.link_1, cgr.link_2, cgr.link_3, cgr.creative)
                                                                AS link,
          NULL::text                                            AS thumbnail,
          cgr.asset_date                                        AS date_produced,
          NULL::timestamptz                                     AS created_at,
          COALESCE(
            NULLIF(cgr.product, ''),
            NULLIF(split_part(COALESCE(cgr.nomenclature, ''), '_', 1), '')
          )                                                     AS candidate_master_sku,
          -- Graphics has ONE upstream and it is a sheet, so this tab is
          -- entirely historical. Both the live tab and the fuller
          -- historic file land in this same register.
          -- Every link the register holds, not just the first. The
          -- graphics register alone carries link_1..3 plus `creative`
          -- and reference_links, and COALESCE threw four of them away --
          -- which matters because they are often different cuts of the
          -- same requisition, not duplicates of one file.
          (SELECT jsonb_agg(jsonb_build_object('label', l.label, 'url', btrim(l.url))
                            ORDER BY l.ord)
             FROM (VALUES (1, 'Link 1', cgr.link_1), (2, 'Link 2', cgr.link_2), (3, 'Link 3', cgr.link_3), (4, 'Creative', cgr.creative), (5, 'Reference', cgr.reference_links)) AS l(ord, label, url)
            WHERE l.url IS NOT NULL AND btrim(l.url) <> '')        AS links,
          -- Ads whose name carries this asset's id. Zero IS the
          -- definition of untested, so the column doubles as the
          -- filter's own evidence.
          (SELECT COUNT(*) FROM public.ad_asset_map m
            WHERE m.asset_id = cgr.requisition_id)::int                        AS matched_ads,
          'historical'::text                                    AS origin,
          'Sheet · Creative Mastersheet (Graphics)'::text        AS source_system
        FROM public.content_graphic_register cgr

    """,
    "influencer": """
        SELECT
          -- post_id, NOT the legacy bigint `id`. That column is NULL for
          -- the 2,648 rows sourced from the creatorhub `cleaned_data`
          -- export (its NOT NULL was dropped to load them), which made
          -- this endpoint 500 on a model that requires a string id.
          -- post_id is the table's real key: non-null and unique across
          -- all 14,709 rows, and it is the identifier that appears in ad
          -- names, so it is also what the NOT EXISTS below matches on.
          cip.post_id                                           AS id,
          cip.username                                          AS title,
          cip.nomenclature                                      AS nomenclature,
          cip.content_type                                      AS kind,
          cip.deliverable_type                                  AS sub_kind,
          cip.post_link                                         AS link,
          cip.post_thumbnail                                    AS thumbnail,
          cip.post_date                                         AS date_produced,
          cip.created_at                                        AS created_at,
          NULL::text                                            AS candidate_master_sku,
          -- Every link the register holds, not just the first. The
          -- graphics register alone carries link_1..3 plus `creative`
          -- and reference_links, and COALESCE threw four of them away --
          -- which matters because they are often different cuts of the
          -- same requisition, not duplicates of one file.
          (SELECT jsonb_agg(jsonb_build_object('label', l.label, 'url', btrim(l.url))
                            ORDER BY l.ord)
             FROM (VALUES (1, 'Post', cip.post_link), (2, 'Download', cip.download_link)) AS l(ord, label, url)
            WHERE l.url IS NOT NULL AND btrim(l.url) <> '')        AS links,
          -- creatorhub holds three tables and only ONE is live:
          --   posts          780 -- what the team maintains today
          --   historic_posts 1,203 -- explicitly the archive
          --   cleaned_data  12,726 -- the legacy table, loaded from an
          --                           export because RLS blocks the API
          -- So the live/historical split applies inside this project
          -- too; it is not a Supabase-vs-Sheet distinction.
          -- Ads whose name carries this asset's id. Zero IS the
          -- definition of untested, so the column doubles as the
          -- filter's own evidence.
          (SELECT COUNT(*) FROM public.ad_asset_map m
            WHERE m.asset_id = cip.post_id)::int                        AS matched_ads,
          CASE WHEN cip.source_table = 'posts' THEN 'database' ELSE 'historical' END
                                                                AS origin,
          CASE cip.source_table
               WHEN 'posts'          THEN 'Supabase · creatorhub (posts)'
               WHEN 'historic_posts' THEN 'Supabase · creatorhub (historic_posts)'
               WHEN 'cleaned_data'   THEN 'Supabase · creatorhub (cleaned_data)'
               ELSE 'Supabase · creatorhub'
          END                                                   AS source_system
        FROM public.content_influencer_posts cip
        -- Join on post_id, NOT the bigint PK: the map is keyed on the
        -- identifier that actually appears in ad names (SIF-15233-P1).

    """,
}


@router.get("/untested", response_model=UntestedAssetsResponse)
@cached_analytics(until_nightly=True, max_entries=12)
async def get_untested_assets(
    session: SessionDep,
    media: UntestedMedia = Query(default="video", description="Which asset media type -- video / graphic / influencer"),
    match_state: Literal["untested", "matched", "all"] = Query(
        default="untested",
        description="untested = the id appears in NO ad name (the default, and "
                    "what this section is for). matched = it appears in at "
                    "least one. all = the whole register, which is what makes "
                    "the matched_ads column worth reading.",
    ),
    has_sku: bool | None = Query(default=None, description="If true, only rows whose SKU prefix matches a catalog SKU. If false, only unmatched rows. Ignored for influencer (which has no SKU derivation)."),
    has_link: bool | None = Query(
        default=None,
        description="The DAM filter. true = only assets the register holds a "
                    "link for, which is the population that can actually be "
                    "tested; false = only those with no link, which is a data "
                    "gap to chase rather than a testing backlog. Omitted "
                    "returns both. Combines with match_state, so "
                    "has_link=true&match_state=untested is the real backlog.",
    ),
) -> UntestedAssetsResponse:
    base_select = _UNTESTED_SQL[media]

    outer_filters: list[str] = []
    if match_state == "untested":
        outer_filters.append("b.matched_ads = 0")
    elif match_state == "matched":
        outer_filters.append("b.matched_ads > 0")
    if has_link is True:
        outer_filters.append(_HAS_LINK)
    elif has_link is False:
        outer_filters.append(f"NOT {_HAS_LINK}")
    if has_sku is True and media != "influencer":
        outer_filters.append("cpis.master_sku IS NOT NULL")
    elif has_sku is False and media != "influencer":
        outer_filters.append("cpis.master_sku IS NULL")
    where_clause = ("WHERE " + " AND ".join(outer_filters)) if outer_filters else ""
    # Newest-first is right for the untested backlog -- the freshest
    # unrun asset is the most actionable. It is exactly wrong for the
    # other two views: the newest assets are precisely the ones that have
    # not run, so date order buries every non-zero Ads count hundreds of
    # rows down and page 1 reads as a column of zeros.
    order_lead = "" if match_state == "untested" else "b.matched_ads DESC,"

    sql = text(f"""
        WITH base AS ({base_select})
        SELECT
          b.id, b.title, b.nomenclature, b.kind, b.sub_kind,
          b.link, b.thumbnail, b.date_produced, b.created_at,
          b.candidate_master_sku,
          b.origin, b.source_system, b.links, b.matched_ads,
          cpis.master_sku       AS matched_master_sku,
          cpis.attributed_orders AS sku_attributed_orders,
          cpis.ad_spend          AS sku_ad_spend,
          cpis.cost_per_order    AS sku_cost_per_order
        FROM base b
        LEFT JOIN public.cpis_by_sku_utm cpis
          ON cpis.master_sku = b.candidate_master_sku
         AND cpis.window_key = '30d'
        {where_clause}
        ORDER BY {order_lead}
                 COALESCE(b.date_produced, DATE '1900-01-01') DESC,
                 b.created_at DESC NULLS LAST,
                 b.id
    """)
    result = await session.execute(sql)
    rows = [
        UntestedAssetRow(
            id=r.id,
            media=media,
            title=r.title,
            nomenclature=r.nomenclature,
            kind=r.kind,
            sub_kind=r.sub_kind,
            link=r.link,
            thumbnail=r.thumbnail,
            date_produced=r.date_produced,
            created_at=r.created_at,
            candidate_master_sku=r.candidate_master_sku,
            matched_ads=int(r.matched_ads or 0),
            origin=r.origin,
            source_system=r.source_system,
            links=list(r.links or []),
            matched_master_sku=r.matched_master_sku,
            sku_attributed_orders=int(r.sku_attributed_orders) if r.sku_attributed_orders is not None else None,
            sku_ad_spend=float(r.sku_ad_spend) if r.sku_ad_spend is not None else None,
            sku_cost_per_order=float(r.sku_cost_per_order) if r.sku_cost_per_order is not None else None,
        )
        for r in result
    ]
    # Register coverage and the DAM split, in ONE round trip.
    #
    # Both are aggregates over the whole register and neither looks at
    # `where_clause`, so the tiles describe the register rather than
    # whatever the current filters left behind -- the defect that once
    # had the ad-level category tiles report "3" against a real 1,768.
    #
    # Deliberately not a second execute(). This endpoint already costs
    # two round trips and tests/test_untested_loading.py pins that, for
    # the same reason this branch exists: every extra trip is paid on
    # every load. cov and dam are one row.
    #
    # The DAM half reads `base` rather than _UNTESTED_COVERAGE_SQL
    # because only base carries the normalised `link` column, and
    # counting it off a different query is how a tile and a table start
    # disagreeing.
    cov = (await session.execute(text(f"""
        WITH base AS ({base_select}),
             cov AS ({_UNTESTED_COVERAGE_SQL[media]}),
             dam AS (
               SELECT COUNT(*) FILTER (WHERE {_HAS_LINK})                       AS dam_total,
                      COUNT(*) FILTER (WHERE {_HAS_LINK} AND b.matched_ads > 0) AS dam_tested,
                      COUNT(*) FILTER (WHERE {_HAS_LINK} AND b.matched_ads = 0) AS dam_untested,
                      COUNT(*) FILTER (WHERE NOT {_HAS_LINK})                   AS without_link
                 FROM base b
             )
        SELECT cov.register_total, cov.matched_assets, cov.matched_ads,
               dam.dam_total, dam.dam_tested, dam.dam_untested, dam.without_link
          FROM cov CROSS JOIN dam
    """))).one()
    dam = cov
    matched = sum(1 for r in rows if r.matched_master_sku)
    from_db = sum(1 for r in rows if r.origin == "database")
    return UntestedAssetsResponse(
        media=media,
        total_rows=len(rows),
        with_sku_match=matched,
        without_sku_match=len(rows) - matched,
        from_database=from_db,
        from_historical=len(rows) - from_db,
        register_total=int(cov.register_total or 0),
        matched_assets=int(cov.matched_assets or 0),
        matched_ads=int(cov.matched_ads or 0),
        dam_total=int(dam.dam_total or 0),
        dam_tested=int(dam.dam_tested or 0),
        dam_untested=int(dam.dam_untested or 0),
        without_link=int(dam.without_link or 0),
        rows=rows,
        computed_at=datetime.now(timezone.utc),
    )


# ----------------------------------------------------------------------
# Instagram -- per-post Silver read over public.insta_data (55 structured
# columns: post metadata + engagement counts + insights + owner profile).
# The Silver table is populated by the older ingest_instagram.py path;
# ingest_instagram_chronological (used by /admin/ingest) writes Bronze
# only, so `insta_data` can lag Bronze by however long since the last
# Silver flatten run. UI surfaces the freshness gap explicitly.
# ----------------------------------------------------------------------

_IG_SORT_COLUMNS = {
    "posted_at": "posted_at",
    "like_count": "like_count",
    "comments_count": "comments_count",
    "insights_reach": "insights_reach",
    "insights_views": "insights_views",
    "total_views_count": "total_views_count",
    "insights_total_interactions": "insights_total_interactions",
}

_IG_ROW_COLUMNS = (
    "id::text AS id, source_id, media_id, ig_object_id, username, media_owner_username, "
    "caption, media_url, thumbnail_url, media_type, media_product_type, "
    "media_audio_type, permalink, shortcode, posted_at, "
    "is_comment_enabled, is_shared_to_feed, is_ai_generated, "
    "like_count, comments_count, total_like_count, total_comments_count, "
    "total_views_count, saved_count, shares_count, reposts_count, "
    "insights_reach, insights_views, avg_watch_time_ms, total_watch_time_ms, "
    "reels_skip_rate_pct, insights_follows, insights_profile_visits, "
    "insights_profile_activity, insights_navigation, insights_replies, "
    "insights_total_interactions, ingested_at"
)


#: Shortcodes are Instagram's own base64-ish ids. Anchored and bounded
#: because this value is interpolated into an outbound URL: without it
#: the endpoint is an open proxy for anything on instagram.com.
_IG_SHORTCODE_RE = _re.compile(r"^[A-Za-z0-9_-]{5,32}$")


#: Instagram usernames: letters, digits, dot, underscore. Anchored
#: because it reaches a SQL parameter and, through it, an outbound
#: fetch.
_IG_USERNAME_RE = _re.compile(r"^[A-Za-z0-9._]{1,30}$")


@router.get("/instagram/avatar/{username}")
async def get_instagram_avatar(session: SessionDep, username: str) -> Response:
    """Serve a profile picture, fetched server-side.

    Profile picture URLs expire like every other Instagram CDN link, and
    the ones flattened into insta_data are long dead -- all three 403 to
    a server fetch, not just to the browser, so there is nothing to
    proxy there.

    raw_dump_instagram keeps every payload it has ever ingested, so the
    NEWEST one per username is the freshest URL that exists anywhere in
    this database. For an account the nightly ingest still reaches, that
    is hours old and works; measured today, saadaadesigns returned a
    48 KB JPEG while an August capture for saadaa_women returned 403.

    A stale one 404s here and the caller draws initials instead. The
    only real fix for those is the ingest running again, which is not
    something a read endpoint can do.
    """
    if not _IG_USERNAME_RE.match(username):
        raise HTTPException(status_code=400, detail="Bad username.")
    # Walked in Python, not with jsonb_path_query: the two ingest paths
    # nest the profile at different depths and under different keys, and
    # a path expression that matched one returned NULL for the other.
    rows = (await session.execute(text(
        # BOTH predicates. Filtering on the username alone returned the
        # 40 newest MEDIA payloads, which mention the account constantly
        # and carry no profile block at all -- so the walk found nothing
        # and every account 404'd.
        "SELECT raw_payload FROM public.raw_dump_instagram "
        " WHERE raw_payload::text ILIKE :like "
        "   AND raw_payload::text ILIKE '%profile_picture_url%' "
        " ORDER BY ingested_at DESC LIMIT 40"
    ), {"like": f'%"{username}"%'})).scalars().all()

    def _find_avatar(node: object) -> str | None:
        """First profile_picture_url sitting beside this username."""
        if isinstance(node, dict):
            if node.get("username") == username and node.get("profile_picture_url"):
                return str(node["profile_picture_url"])
            for value in node.values():
                if (hit := _find_avatar(value)):
                    return hit
        elif isinstance(node, list):
            for value in node:
                if (hit := _find_avatar(value)):
                    return hit
        return None

    url = None
    for payload in rows:
        raw = payload if isinstance(payload, (dict, list)) else _json.loads(payload)
        if (url := _find_avatar(raw)):
            break
    if not url:
        raise HTTPException(status_code=404, detail="No avatar on file.")
    try:
        import httpx
        async with httpx.AsyncClient(follow_redirects=True, timeout=12.0) as client:
            r = await client.get(url)
    except Exception:
        raise HTTPException(status_code=502, detail="Instagram unreachable.")
    ctype = r.headers.get("content-type", "")
    if r.status_code != 200 or not ctype.startswith("image/"):
        # Expired capture. The caller falls back to initials.
        raise HTTPException(status_code=404, detail="Avatar expired.")
    return Response(
        content=r.content,
        media_type=ctype,
        # Shorter than the post thumbnail's day: a profile picture can
        # change, and the URL behind this one expires on its own clock.
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/instagram/thumb/{shortcode}")
async def get_instagram_thumb(shortcode: str) -> Response:
    """Serve a post's thumbnail, fetched server-side.

    The stored thumbnail_url and media_url are CDN URLs that EXPIRE --
    55 of the 63 tiles on the first screen of the grid were 403ing.
    Instagram's public /p/<code>/media/ endpoint does not expire, but it
    302s to a CDN URL signed against the requester, and that signed URL
    403s when a browser follows it from our origin. Measured: 58 of 59
    such follows failed in the page, while the same URL returns a JPEG
    to a server-side fetch.

    So the fetch happens here. The browser asks us, we ask Instagram.

    ALWAYS the /p/ form, never /reel/: /reel/<code>/media/ answers 404
    or 500 for the very same post that /p/<code>/media/ serves.
    """
    if not _IG_SHORTCODE_RE.match(shortcode):
        raise HTTPException(status_code=400, detail="Bad shortcode.")
    url = f"https://www.instagram.com/p/{shortcode}/media/?size=m"
    try:
        import httpx
        async with httpx.AsyncClient(follow_redirects=True, timeout=12.0) as client:
            r = await client.get(url)
    except Exception:
        # A dead upstream must not surface as a 500 on the page: the
        # caller renders its own placeholder for any non-200.
        raise HTTPException(status_code=502, detail="Instagram unreachable.")
    ctype = r.headers.get("content-type", "")
    if r.status_code != 200 or not ctype.startswith("image/"):
        raise HTTPException(status_code=404, detail="No thumbnail.")
    return Response(
        content=r.content,
        media_type=ctype,
        # A post's thumbnail does not change. Cache hard, so the grid
        # costs one upstream fetch per post rather than one per view.
        headers={"Cache-Control": "public, max-age=86400, immutable"},
    )


class InstagramPostRow(BaseModel):
    id: str
    source_id: str | None
    media_id: str | None
    ig_object_id: str | None
    username: str | None
    media_owner_username: str | None
    caption: str | None
    media_url: str | None
    thumbnail_url: str | None
    media_type: str | None
    media_product_type: str | None
    media_audio_type: str | None
    permalink: str | None
    shortcode: str | None
    posted_at: datetime | None
    is_comment_enabled: bool | None
    is_shared_to_feed: bool | None
    is_ai_generated: bool | None
    like_count: float | None
    comments_count: float | None
    total_like_count: float | None
    total_comments_count: float | None
    total_views_count: float | None
    saved_count: float | None
    shares_count: float | None
    reposts_count: float | None
    insights_reach: float | None
    insights_views: float | None
    avg_watch_time_ms: float | None
    total_watch_time_ms: float | None
    reels_skip_rate_pct: float | None
    insights_follows: float | None
    insights_profile_visits: float | None
    insights_profile_activity: float | None
    insights_navigation: float | None
    insights_replies: float | None
    insights_total_interactions: float | None
    ingested_at: datetime | None


class InstagramProfile(BaseModel):
    """Per-account profile snapshot -- one row per configured IG user_id.
    Read from insta_data rows where object_type='ig_user'. Only surfaced
    on the summary endpoint (not embedded in every post row)."""
    username: str | None
    ig_user_id: str | None
    biography: str | None
    website: str | None
    profile_picture_url: str | None
    followers_count: float | None
    follows_count: float | None
    media_count: float | None


class InstagramSummary(BaseModel):
    total_posts: int
    total_reach: float
    total_views: float
    total_likes: float
    total_comments: float
    avg_engagement_rate_pct: float | None
    #: Post count broken down by media_type (IMAGE / VIDEO / CAROUSEL_ALBUM / REEL).
    media_type_counts: dict[str, int]
    profiles: list[InstagramProfile]
    #: When insta_data was last written -- helps the UI show a freshness
    #: banner ("data is 3 days old") without a separate roundtrip.
    silver_last_ingested_at: datetime | None


class InstagramPostsResponse(BaseModel):
    rows: list[InstagramPostRow]
    total: int
    summary: InstagramSummary


@router.get("/instagram", response_model=InstagramPostsResponse)
@cached_analytics(until_nightly=True)
async def get_instagram_posts(
    session: SessionDep,
    username: str | None = Query(default=None, description="Filter to one IG account username."),
    media_type: str | None = Query(default=None, description="IMAGE / VIDEO / CAROUSEL_ALBUM."),
    media_product_type: str | None = Query(default=None, description="FEED / REELS / STORY."),
    search: str | None = Query(default=None, description="Case-insensitive substring match on caption."),
    from_date: date | None = Query(default=None, description="Only posts with posted_at >= this date."),
    to_date: date | None = Query(default=None, description="Only posts with posted_at <= this date (inclusive)."),
    sort: Literal[
        "posted_at", "like_count", "comments_count", "insights_reach", "insights_views",
        "total_views_count", "insights_total_interactions",
    ] = Query(default="posted_at"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> InstagramPostsResponse:
    sort_column = _IG_SORT_COLUMNS[sort]

    where_clauses = ["object_type = 'ig_media'"]
    params: dict[str, object] = {}
    if username:
        where_clauses.append("(username = :username OR media_owner_username = :username)")
        params["username"] = username
    if media_type:
        where_clauses.append("media_type = :media_type")
        params["media_type"] = media_type
    if media_product_type:
        where_clauses.append("media_product_type = :media_product_type")
        params["media_product_type"] = media_product_type
    if search:
        where_clauses.append("caption ILIKE :search")
        params["search"] = f"%{search}%"
    if from_date:
        where_clauses.append("posted_at >= :from_date")
        params["from_date"] = from_date
    if to_date:
        where_clauses.append("posted_at < (CAST(:to_date AS date) + 1)")
        params["to_date"] = to_date
    where_sql = "WHERE " + " AND ".join(where_clauses)

    rows_result = await session.execute(
        text(
            f"SELECT {_IG_ROW_COLUMNS} FROM insta_data {where_sql} "
            f"ORDER BY {sort_column} DESC NULLS LAST LIMIT :limit OFFSET :offset"
        ),
        {**params, "limit": limit, "offset": offset},
    )
    rows = [InstagramPostRow(**dict(r._mapping)) for r in rows_result]

    total = (
        await session.execute(text(f"SELECT COUNT(*) FROM insta_data {where_sql}"), params)
    ).scalar_one()

    # Summary tiles + media_type distribution over the SAME filters as
    # the rows -- so tiles reflect the visible slice, not the entire
    # Silver table.
    summary_row = (
        await session.execute(
            text(
                f"SELECT count(*) AS n, "
                f"COALESCE(SUM(insights_reach),0) AS r, "
                f"COALESCE(SUM(insights_views),0) AS v, "
                f"COALESCE(SUM(like_count),0) AS l, "
                f"COALESCE(SUM(comments_count),0) AS c, "
                f"COALESCE(SUM(insights_total_interactions),0) AS ti "
                f"FROM insta_data {where_sql}"
            ),
            params,
        )
    ).one()
    n, total_reach, total_views, total_likes, total_comments, total_interactions = summary_row
    # Engagement rate = total_interactions / total_reach * 100, matching
    # the industry-standard "reach-based" formula (not impression-based).
    eng_rate = float(total_interactions) / float(total_reach) * 100 if total_reach else None

    mt_result = await session.execute(
        text(f"SELECT COALESCE(media_type,'unknown'), count(*) FROM insta_data {where_sql} GROUP BY 1"),
        params,
    )
    media_type_counts = {row[0]: row[1] for row in mt_result}

    # Per-account profile snapshot -- one row per ig_user object_type.
    profile_rows = await session.execute(
        text(
            "SELECT username, ig_user_id, biography, website, profile_picture_url, "
            "followers_count, follows_count, media_count "
            "FROM insta_data WHERE object_type = 'ig_user' ORDER BY username"
        )
    )
    profiles = [InstagramProfile(**dict(r._mapping)) for r in profile_rows]

    # Freshness marker -- max ingested_at across every object_type in
    # insta_data. Consumed by the UI to show a "data is N days old"
    # banner when the Silver flatten lags Bronze.
    freshness = (
        await session.execute(text("SELECT MAX(ingested_at) FROM insta_data"))
    ).scalar_one()

    return InstagramPostsResponse(
        rows=rows,
        total=int(total),
        summary=InstagramSummary(
            total_posts=int(n),
            total_reach=float(total_reach),
            total_views=float(total_views),
            total_likes=float(total_likes),
            total_comments=float(total_comments),
            avg_engagement_rate_pct=eng_rate,
            media_type_counts=media_type_counts,
            profiles=profiles,
            silver_last_ingested_at=freshness,
        ),
    )


_SATURATION_Y_METRICS = {
    "ncp_count": "NCP",
    "purchases": "Purchases",
    "ftewv_count": "First-time EWV",
}


class SaturationPoint(BaseModel):
    ad_id: str
    ad_name: str | None
    spend: float
    y: float


class SaturationFit(BaseModel):
    a: float
    b: float
    r_squared: float
    is_saturating: bool
    curve_points: list[dict[str, float]]


class SaturationCurveResponse(BaseModel):
    y_metric: str
    y_label: str
    points: list[SaturationPoint]
    fit: SaturationFit | None
    excluded_zero_or_missing: int


def _fit_power_law(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    """OLS on log(x)/log(y) -> y = a * x^b. Returns (a, b, r_squared)."""
    log_x = [math.log(v) for v in xs]
    log_y = [math.log(v) for v in ys]
    b, log_a = statistics.linear_regression(log_x, log_y)
    a = math.exp(log_a)

    mean_log_y = sum(log_y) / len(log_y)
    ss_tot = sum((v - mean_log_y) ** 2 for v in log_y)
    ss_res = sum((ly - (log_a + b * lx)) ** 2 for lx, ly in zip(log_x, log_y))
    r_squared = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return a, b, r_squared


@router.get("/saturation-curve", response_model=SaturationCurveResponse)
@cached_analytics(until_nightly=True)
async def get_saturation_curve(
    session: SessionDep,
    y_metric: Literal["ncp_count", "purchases", "ftewv_count"] = Query(default="ncp_count"),
    master_sku: str | None = Query(default=None, description="Restrict to ads matching this master SKU (same substring match as CPIS)."),
    category: str | None = Query(default=None, description="Restrict to one ad_lifecycle category, e.g. 'Winner'."),
    account_name: str | None = Query(default=None),
) -> SaturationCurveResponse:
    where_clauses = ["spend IS NOT NULL"]
    params: dict[str, object] = {}
    if master_sku:
        where_clauses.append("ad_name ILIKE :needle")
        params["needle"] = f"%{master_sku}%"
    if category:
        where_clauses.append("category = :category")
        params["category"] = category
    if account_name:
        where_clauses.append("account_name = :account_name")
        params["account_name"] = account_name
    where_sql = f"WHERE {' AND '.join(where_clauses)}"

    rows = (
        await session.execute(
            text(f"SELECT ad_id, ad_name, spend, {y_metric} AS y FROM ad_lifecycle {where_sql}"), params
        )
    ).mappings().all()

    points = [
        SaturationPoint(ad_id=r["ad_id"], ad_name=r["ad_name"], spend=float(r["spend"]), y=float(r["y"] or 0))
        for r in rows
    ]

    # Power-law fit needs strictly positive x AND y (log undefined at/below 0).
    fittable = [p for p in points if p.spend > 0 and p.y > 0]
    excluded = len(points) - len(fittable)

    fit: SaturationFit | None = None
    if len(fittable) >= 5:
        xs = [p.spend for p in fittable]
        ys = [p.y for p in fittable]
        a, b, r_squared = _fit_power_law(xs, ys)

        x_min, x_max = min(xs), max(xs)
        steps = 40
        curve_points = [
            {"x": x_min + (x_max - x_min) * i / (steps - 1), "y": a * (x_min + (x_max - x_min) * i / (steps - 1)) ** b}
            for i in range(steps)
        ]
        fit = SaturationFit(a=a, b=b, r_squared=r_squared, is_saturating=b < 1.0, curve_points=curve_points)

    return SaturationCurveResponse(
        y_metric=y_metric,
        y_label=_SATURATION_Y_METRICS[y_metric],
        points=points,
        fit=fit,
        excluded_zero_or_missing=excluded,
    )


# ----------------------------------------------------------------------
# Overview summary -- powers the Dashboard tab's widget tiles. One
# efficient aggregate read instead of the widgets each composing several
# of the row-level endpoints above (which paginate and aren't meant for
# "give me the grand total"). Plain SQL aggregates only -- no branching
# logic here, so no reason to reach for Python per this project's own
# "prefer Python for real logic, SQL is fine for plain aggregates" rule.
# ----------------------------------------------------------------------

class BreakdownItem(BaseModel):
    label: str
    value: float


class TopLandingPage(BaseModel):
    landing_page_path: str
    sessions: int
    ad_spend: float


class TopCpisSku(BaseModel):
    master_sku: str
    ad_spend: float
    cost_per_ncp: float | None


#: Kwikchat's flat daily figure, the same one `kwikchat_spend_daily`
#: carries on every row it has -- all 292 of them are is_estimate at
#: exactly this number. Used to fill days the table has not reached
#: yet: it stopped at 2026-10-19, so a window ending later would
#: otherwise contribute nothing for the tail and read the blended cost
#: low. A placeholder either way; the UI says how many days are it.
KWIKCHAT_DAILY_ESTIMATE = 30_000.0


async def _blended_spend(
    session: AsyncSession, date_from: date | None, date_to: date | None,
) -> tuple[float, float, float, int]:
    """Google Ads and Kwikchat spend for the window, with Kwikchat filled.

    Returns (google, kwikchat, blended_extra, kwikchat_estimated_days),
    where blended_extra is the sum of the two -- what gets added to Meta
    spend to make the blended figure the Shopify and Google tabs divide
    by. Meta's own total is already fetched beside this.

    Composed the same way as the Blended MER section: Meta + Google +
    Kwikchat. The difference is the fill -- MER sums only the rows
    Kwikchat has, so its denominator runs short past 2026-10-19 too.
    """
    where, params = "", {}
    if date_from and date_to:
        where = "WHERE day BETWEEN :df AND :dt"
        params = {"df": date_from, "dt": date_to}

    # One statement, three scalars. Both tables are tiny -- a few
    # hundred daily rows each -- and the dashboard already makes
    # several round trips per request without adding two more.
    row = (await session.execute(text(
        "SELECT"
        f" (SELECT COALESCE(SUM(spend), 0) FROM public.google_ads_spend_daily {where}),"
        f" (SELECT COALESCE(SUM(spend), 0) FROM public.kwikchat_spend_daily {where}),"
        f" (SELECT COUNT(DISTINCT day) FROM public.kwikchat_spend_daily {where})"
    ), params)).one()
    google, kwik, covered = float(row[0] or 0), float(row[1] or 0), int(row[2] or 0)

    # Only a bounded window can be filled: lifetime has no last day to
    # fill up to, so it reports what the table holds.
    estimated_days = covered
    if date_from and date_to:
        window_days = (date_to - date_from).days + 1
        missing = max(0, window_days - covered)
        kwik += missing * KWIKCHAT_DAILY_ESTIMATE
        estimated_days = window_days

    return google, kwik, google + kwik, estimated_days


class KpisResponse(BaseModel):
    total_spend: float
    total_impressions: float
    #: ALL Shopify revenue and orders, every traffic source. The
    #: headline cards show these.
    total_shopify_revenue: float
    total_shopify_orders: int
    #: The Meta-driven slice of the two above, selected by the same
    #: utm_source rule that builds `meta_sessions`.
    #:
    #: The Dashboard's session band divides by Meta-driven sessions, so
    #: its numerator has to be Meta's too. It was the all-traffic figure
    #: until 2026-10-28, which made revenue per session read 97 per cent
    #: high -- Rs 4.65cr over 29 Sep to 28 Oct where Meta drove Rs
    #: 2.36cr, against a session count narrowed to Meta alone.
    meta_shopify_revenue: float = 0.0
    meta_shopify_orders: int = 0
    #: Every platform's spend, not Meta's alone: Meta + Google Ads +
    #: Kwikchat, composed as the Blended MER section composes it.
    #:
    #: The Meta tab divides by Meta spend, because its sessions are
    #: Meta's. The Shopify and Google tabs cover ALL traffic, so a
    #: Meta-only numerator over them answered nothing -- it read the
    #: cost of one channel against everybody's visits.
    google_spend: float = 0.0
    kwikchat_spend: float = 0.0
    blended_spend: float = 0.0
    #: Days of the window whose Kwikchat figure is the flat estimate.
    kwikchat_estimated_days: int = 0
    #: Customers whose FIRST EVER Shopify order falls inside the
    #: selected window -- newly acquired in that window, not merely
    #: active in it. Read off `order_customer_type.is_new_customer`,
    #: which flags exactly one order per customer (the builder asserts
    #: new-order count == distinct customers before it publishes).
    #:
    #: Windowed on `order_day`, the same calendar the spend beside it
    #: uses, so Acquisition MER divides two figures covering one period.
    new_customers: int = 0
    #: What those customers spent on that first order. Carried beside
    #: the count because the count alone cannot say whether cheaper
    #: acquisition bought worse customers.
    new_customer_revenue: float = 0.0
    #: Earliest day insights_daily_by_ad actually covers. Only set on a
    #: windowed request, and only when the window reaches back past it --
    #: spend/impressions before this day are NOT in the daily table, so the
    #: UI must say the figure is partial rather than let it read as a drop.
    spend_data_from: str | None = None


class DashboardSessionsResponse(BaseModel):
    #: Meta-driven sessions. This is what the Dashboard's session
    #: ratios divide by, because their numerator -- `total_spend` --
    #: is Meta ad spend. Dividing Meta spend by all traffic, which is
    #: what this field used to carry, understated cost per session by
    #: the 27.6% of sessions Meta never sent.
    total_sessions: int | None
    #: All traffic, kept so the tile can say what share of it is Meta
    #: rather than quoting a smaller number with no explanation.
    all_sessions: int | None
    #: GA4's ARPU for the window: GA4 revenue / GA4 active users, both
    #: GA4's own figures. NOT Shopify revenue -- the point of this
    #: number is that GA4 deduplicates the user count itself, and
    #: dividing someone else's revenue by it would describe neither.
    #:
    #: Summed from ga4_arpu_daily over the selected range, which means
    #: it is revenue per active user-DAY. GA4 deduplicates activeUsers
    #: per query window, so a user active on eight days is one user in
    #: GA4's own 30-day figure and eight here: 1,390,380 user-days
    #: against 1,164,394 users over 2026-09-16..10-15, ARPU 31.42
    #: against GA4's 37.52.
    #:
    #: Daily on purpose. A stored-window table matched GA4 exactly but
    #: only for the windows it held, and answered a custom date range
    #: with nothing. This answers every range, and the UI names the
    #: denominator so the two are not mistaken for each other.
    ga4_arpu: float | None = None
    #: User-DAYS over the range, not unique users.
    ga4_active_users: int | None = None
    ga4_revenue: float | None = None
    #: GA4's own session and purchase counts, so the Google tab can
    #: divide GA4 by GA4 rather than borrowing Shopify's denominator.
    #:
    #: ALL traffic, not Meta-driven -- GA4 cannot be narrowed to Meta
    #: with the data we hold. Its landing_page column is stripped of
    #: query strings (0 of 68,241 rows over 30 days carry a utm_source),
    #: and its own channel_group files the bulk of Meta traffic under
    #: Organic Social: 1,194,834 sessions there against 20,242 in Paid
    #: Social, while Shopify's utm_source rule finds 1,504,827 Meta
    #: sessions over the same days. So the Google tab is all-traffic by
    #: necessity and the UI says so -- the alternative is a Meta share
    #: invented from a channel grouping that demonstrably misfiles it.
    ga4_sessions: int | None = None
    ga4_purchases: int | None = None
    session_data_from: date | None
    session_data_to: date | None
    available_days: int


class DashboardSessionTrendPoint(BaseModel):
    day: date
    sessions: int | None
    #: GA4 revenue / GA4 active users, for THIS day.
    #:
    #: Exact at day grain, unlike the windowed figure on the card: GA4
    #: deduplicates active users per query, and a single day is one
    #: deduplication window. The card's number is a sum of these
    #: denominators and so counts a repeat visitor once per day; a
    #: point on this line does not.
    ga4_arpu: float | None = None
    ga4_active_users: int | None = None
    ad_spend: float | None
    attributed_revenue: float
    attributed_orders: int
    cost_per_session: float | None
    revenue_per_session: float | None
    # Fraction, like the existing frontend KPI: 0.05 means 5%.
    conversion_rate: float | None
    #: The same three ratios on GA4's own figures, so the chart can
    #: follow the source tab above it instead of always plotting
    #: Shopify's. GA4 is all traffic -- it cannot be narrowed to Meta --
    #: so `ga4_cost_per_session` is Meta spend over every GA4 session
    #: and is the one line here that mixes two sources.
    ga4_sessions: int | None = None
    ga4_cost_per_session: float | None = None
    ga4_revenue_per_session: float | None = None
    ga4_conversion_rate: float | None = None
    #: Shopify's whole shop -- every traffic source, the superset that
    #: `sessions` and `attributed_revenue` above are the Meta part of.
    #: `all_cost_per_session` is the one that mixes sources: the spend
    #: is Meta's and this denominator is not.
    #: Meta + Google Ads + Kwikchat for the day. What the all-traffic
    #: tabs divide by -- their sessions are everyone's, so their
    #: numerator cannot be one platform's.
    blended_spend: float | None = None
    all_sessions: int | None = None
    all_revenue: float = 0.0
    all_orders: int = 0
    all_cost_per_session: float | None = None
    all_revenue_per_session: float | None = None
    all_conversion_rate: float | None = None


class DashboardSessionTrendResponse(BaseModel):
    points: list[DashboardSessionTrendPoint]
    spend_data_from: date | None
    spend_data_to: date | None


@router.get("/dashboard/session-trend", response_model=DashboardSessionTrendResponse)
@cached_analytics(ttl=300.0)
async def get_dashboard_session_trend(
    session: SessionDep,
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
) -> DashboardSessionTrendResponse:
    """Daily ratios on the same source definitions as the session cards.

    Aggregate each source before joining days, avoiding multiplication of
    spend by orders/sessions. Lifetime follows available session history;
    a lifetime ad snapshot cannot be divided into a historical daily line.
    """
    if (date_from is None) != (date_to is None):
        raise HTTPException(status_code=422, detail="Provide both date_from and date_to")
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from must not be after date_to")
    if date_from and date_to and (date_to - date_from).days > 10000:
        raise HTTPException(status_code=422, detail="Select a date range of at most 10,001 days")
    try:
        rows = (await session.execute(text(f"""
            WITH bounds AS (
                SELECT COALESCE(CAST(:df AS date), MIN(day)) AS lo,
                       COALESCE(CAST(:dt AS date), MAX(day)) AS hi
                FROM public.shopify_sessions_daily
            ), session_days AS (
                -- Both counts. meta_sessions is a SUBSET of sessions:
                -- the Meta tab divides by the subset, the Shopify tab
                -- by the whole, and they are different questions.
                SELECT s.day, s.meta_sessions AS sessions,
                       s.sessions AS all_sessions
                FROM public.shopify_sessions_daily s, bounds b
                WHERE s.day BETWEEN b.lo AND b.hi
            ), arpu_days AS (
                -- `(all)` only: the per-device rows beside it would
                -- double-count anyone who used two devices that day.
                SELECT g.day, g.active_users, g.total_revenue,
                       g.sessions, g.purchases
                FROM public.ga4_arpu_daily g, bounds b
                WHERE g.device_category = '(all)'
                  AND g.day BETWEEN b.lo AND b.hi
            ), ad_days AS (
                SELECT d.day, SUM(d.spend) AS spend
                FROM insights_daily_by_ad d, bounds b
                WHERE d.day BETWEEN b.lo AND b.hi GROUP BY d.day
            ), goog_days AS (
                SELECT g.day, SUM(g.spend) AS spend
                FROM public.google_ads_spend_daily g, bounds b
                WHERE g.day BETWEEN b.lo AND b.hi GROUP BY g.day
            ), kwik_days AS (
                -- Days this table has not reached are filled in Python
                -- at the flat rate every row it does have already uses.
                SELECT k.day, SUM(k.spend) AS spend
                FROM public.kwikchat_spend_daily k, bounds b
                WHERE k.day BETWEEN b.lo AND b.hi GROUP BY k.day
            ), order_days AS (
                -- Meta's orders only. `session_days` above is
                -- meta_sessions, so an unfiltered numerator here
                -- divided all of Shopify by Meta's traffic alone and
                -- read 97 per cent high, exactly as the cards did.
                -- Same rule as the cards and as meta_sessions itself.
                SELECT CAST(o.created_at AS date) AS day,
                       SUM(o.total_price) FILTER (WHERE {_META_ORDER_SQL}) AS revenue,
                       COUNT(*) FILTER (WHERE {_META_ORDER_SQL}) AS orders,
                       SUM(o.total_price) AS all_revenue,
                       COUNT(*) AS all_orders
                FROM shopify_order_attribution o, bounds b
                WHERE o.created_at >= b.lo AND o.created_at < (b.hi + 1)
                GROUP BY CAST(o.created_at AS date)
            ), days AS (
                SELECT day FROM session_days UNION SELECT day FROM ad_days
                UNION SELECT day FROM order_days
            ), spend_bounds AS (
                SELECT MIN(day) AS first_day, MAX(day) AS last_day FROM insights_daily_by_ad
            )
            SELECT d.day, s.sessions, a.spend, o.revenue, o.orders,
                   sb.first_day, sb.last_day,
                   g.active_users, g.total_revenue,
                   g.sessions AS ga4_sessions, g.purchases AS ga4_purchases,
                   s.all_sessions, o.all_revenue, o.all_orders,
                   gd.spend AS google_spend, kd.spend AS kwikchat_spend
            FROM days d
            LEFT JOIN session_days s ON s.day = d.day
            LEFT JOIN ad_days a ON a.day = d.day
            LEFT JOIN order_days o ON o.day = d.day
            LEFT JOIN arpu_days g ON g.day = d.day
            LEFT JOIN goog_days gd ON gd.day = d.day
            LEFT JOIN kwik_days kd ON kd.day = d.day
            CROSS JOIN spend_bounds sb
            ORDER BY d.day
        """), {"df": date_from, "dt": date_to})).all()
    except DBAPIError as exc:
        sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
        # 42703 = undefined_column, i.e. a rollup built before the Meta
        # split added meta_sessions. Same remedy as a missing table.
        if sqlstate in ("42P01", "42703"):
            raise HTTPException(status_code=503, detail="Daily session trend sources are not ready.") from exc
        raise

    if not rows:
        return DashboardSessionTrendResponse(points=[], spend_data_from=None, spend_data_to=None)
    spend_from, spend_to = rows[0][5], rows[0][6]
    by_day = {r[0]: r for r in rows}
    start, end = date_from or rows[0][0], date_to or rows[-1][0]
    points = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        row = by_day.get(day)
        sessions = int(row[1]) if row and row[1] is not None else None
        # A missing ad/day inside source coverage means no spend. Outside
        # that coverage it is unknown, and must be a gap rather than zero.
        spend = float((row[2] if row else 0) or 0) if spend_from and spend_from <= day <= spend_to else None
        revenue = float((row[3] if row else 0) or 0)
        orders = int((row[4] if row else 0) or 0)
        denominator = sessions if sessions and sessions > 0 else None
        # NULL where GA4 has no row for the day, never 0: the ARPU
        # table starts later than the session history, and a zero line
        # would read as "nobody spent anything" rather than "not
        # measured here".
        g_users = int(row[7]) if row and row[7] is not None else None
        g_rev = float(row[8]) if row and row[8] is not None else None
        # GA4 divided by GA4, exactly as the Google tab's cards do.
        # NULL rather than 0 where GA4 has no row, for the same reason
        # as ARPU above: the day was not measured, not empty.
        g_sess = int(row[9]) if row and row[9] is not None else None
        g_buys = int(row[10]) if row and row[10] is not None else None
        g_denom = g_sess if g_sess and g_sess > 0 else None
        # Shopify's whole shop. Same shape as the Meta figures beside
        # them, over the superset they are a part of.
        a_sess = int(row[11]) if row and row[11] is not None else None
        a_rev = float((row[12] if row else 0) or 0)
        a_orders = int((row[13] if row else 0) or 0)
        a_denom = a_sess if a_sess and a_sess > 0 else None
        # Blended spend: every platform, not Meta's alone. The Shopify
        # and GA4 denominators are all-traffic, so the numerator over
        # them has to be too. Kwikchat falls back to its flat rate on
        # days its table has not reached; Google to zero, which is what
        # a day it has not reported yet contributes.
        blended = None
        if spend is not None:
            g_sp = float(row[14]) if row and row[14] is not None else 0.0
            k_sp = (float(row[15]) if row and row[15] is not None
                    else KWIKCHAT_DAILY_ESTIMATE)
            blended = spend + g_sp + k_sp
        points.append(DashboardSessionTrendPoint(
            day=day, sessions=sessions, ad_spend=spend,
            ga4_active_users=g_users,
            ga4_arpu=(g_rev / g_users) if g_users and g_rev is not None else None,
            attributed_revenue=revenue, attributed_orders=orders,
            cost_per_session=spend / denominator if denominator and spend is not None else None,
            revenue_per_session=revenue / denominator if denominator else None,
            conversion_rate=orders / denominator if denominator else None,
            ga4_sessions=g_sess,
            ga4_cost_per_session=(blended / g_denom) if g_denom and blended is not None else None,
            ga4_revenue_per_session=(g_rev / g_denom) if g_denom and g_rev is not None else None,
            ga4_conversion_rate=(g_buys / g_denom) if g_denom and g_buys is not None else None,
            all_sessions=a_sess,
            all_revenue=a_rev,
            all_orders=a_orders,
            blended_spend=blended,
            all_cost_per_session=(blended / a_denom) if a_denom and blended is not None else None,
            all_revenue_per_session=(a_rev / a_denom) if a_denom else None,
            all_conversion_rate=(a_orders / a_denom) if a_denom else None,
        ))
    return DashboardSessionTrendResponse(points=points, spend_data_from=spend_from, spend_data_to=spend_to)


@cached_analytics(ttl=60.0)
async def _get_dashboard_order_groups(
    session: AsyncSession, date_from: date | None, date_to: date | None,
) -> list[tuple[Any, ...]]:
    """Share one order scan across the KPI and channel widgets for a range."""
    where, params = "", {}
    if date_from and date_to:
        # Keep the existing database-timezone calendar days, including the
        # full end day, without casting every row's indexed timestamp.
        where = ("WHERE created_at >= CAST(:df AS date) "
                 "AND created_at < (CAST(:dt AS date) + 1) ")
        params = {"df": date_from, "dt": date_to}
    # Returned and cancelled orders are dropped here, at the one scan
    # both the KPI cards and the channel widget read, so every figure
    # built on it is net rather than gross without either widget having
    # to know. LEFT JOIN, not INNER: an attributed order with no row in
    # shopify_orders yet must still count, and a NULL on the right side
    # fails the exclusion test, which keeps it.
    result = await session.execute(text(
        "SELECT a.utm_source, "
        "       (lower(COALESCE(a.utm_content, '')) IN "
        "        ('link_in_bio','linkinbio','link-in-bio','linkin_bio')) AS organic_ig, "
        "       SUM(a.total_price), COUNT(*) "
        "  FROM shopify_order_attribution a "
        "  LEFT JOIN shopify_orders o ON o.order_id = a.order_id "
        + (where.replace("created_at", "a.created_at") if where else "WHERE ")
        + ("AND " if where else "")
        + f"NOT COALESCE({_EXCLUDED_ORDER_SQL}, FALSE) "
        + "GROUP BY a.utm_source, 2"
    ), params)
    return [tuple(row) for row in result.all()]


#: Orders whose revenue never really arrived, excluded from the
#: Overview's revenue and conversion figures.
#:
#: CANCELLED: the order was called off, so no goods and no money.
#:
#: RETURNED, but only where the customer did NOT also take an exchange.
#: An exchange here is swapped for an item of equivalent value, so the
#: revenue stands and excluding it would understate the shop. 152 orders
#: over 30 Sep - 30 Oct carry both tags and are KEPT for that reason:
#: the return happened, but the value stayed.
#:
#: Return Prime is the source of truth, not Shopify's returnStatus.
#: That field reads NO_RETURN on every one of these -- the partner does
#: not use Shopify's native returns API, so Shopify never hears about a
#: return it processed. See shopify_flatten's column comment.
#:
#: RTO is deliberately NOT here. A courier returning an undelivered
#: parcel is a delivery failure, a different question from a customer
#: sending goods back, and folding it in would take the exclusion from
#: 14.8 per cent of revenue to over 19.
#: jsonb_exists(), not the `?` operator. `?` is a parameter placeholder
#: in several drivers -- sqlite, which these endpoints are tested
#: against, fails to parse the statement at all -- and the function form
#: means exactly the same thing to Postgres.
#: What the DASHBOARD does not count: cancelled, returned, or
#: exchanged. The dashboard answers "what did we end up keeping", and
#: an exchange means the original order's goods came back.
#:
#: The hourly tracker uses a deliberately different rule -- it keeps
#: exchanges, because it is asking what a campaign hour brought in and
#: an equal-value swap did not cost that hour anything. See
#: `is_excluded_order` in scripts/fetch_hourly_tracker.py. The two are
#: separate products and are allowed to disagree; what is not allowed
#: is for either to be unclear about which rule it used.
_EXCLUDED_ORDER_SQL = """(
    o.cancelled_at IS NOT NULL
 OR jsonb_exists(o.tags, 'Return')
 OR jsonb_exists(o.tags, 'Exchange')
)"""


async def _meta_sources(session: AsyncSession, sources: Iterable[Any]) -> set[str]:
    """Which of `sources` the session rule counts as Meta.

    META_SOURCE_SQL is the SAME rule that builds `meta_sessions`, and
    the session band divides these orders by that count -- a ratio whose
    halves are selected by two different definitions of "Meta" is not a
    ratio of anything. This file holds a second, nearly-identical
    definition in `_classify_channel`; over 29 Sep to 28 Oct the two
    differ by 85 orders and Rs 1.38L (0.46 per cent), almost all of it
    the Organic (IG) bio-link carve-out the channel rules make and the
    session rule does not.

    Classified as a VALUES list rather than in the scan above, and not
    reimplemented in Python. Adding the predicate to that GROUP BY
    flipped its plan from an Index Scan to a parallel Gather Merge --
    3,884 blocks to 10,058 -- while there are only 46 distinct
    utm_source values in the whole table and 23 in a typical month, so
    classifying the keys alone touches no table at all: 0 blocks.
    """
    names = sorted({s for s in sources if s})
    if not names:
        return set()
    # UNION ALL rather than VALUES ... v(col): naming a VALUES list's
    # columns is Postgres-only syntax, and these endpoints are covered
    # against SQLite. Both read the same, and neither touches a table.
    values = " UNION ALL ".join(
        f"SELECT :s{i} AS utm_source" for i in range(len(names)))
    params = {f"s{i}": n for i, n in enumerate(names)}
    rows = await session.execute(text(
        f"SELECT utm_source FROM ({values}) v WHERE {META_SOURCE_SQL}"), params)
    return {r[0] for r in rows}


# ----------------------------------------------------------------------
# Comparative analysis (Overview)
# ----------------------------------------------------------------------
#: Day-over-day comparison on three fixed bases. One ANCHOR day is
#: measured against the same metrics on three earlier days:
#:
#:   yesterday    anchor - 1 day    raw movement, noisiest
#:   last_week    anchor - 7 days   same weekday, so Friday meets Friday
#:   last_month   anchor - 1 month  same date, so the 16th meets the 16th
#:
#: Seven days back rather than "the previous Friday" by name because
#: retail traffic is strongly weekday-shaped -- comparing a Friday with
#: a Thursday mostly measures the day of the week, not the business. One
#: calendar month back rather than 30 days for the same reason in
#: reverse: the 16th is the 16th whatever weekday it lands on, which is
#: what a month-on-month read of a date is asking for. Postgres clamps a
#: month subtraction to the last valid day, so 31 Mar - 1 month gives
#: 28/29 Feb rather than an error.
#:
#: All three bases come back in ONE response. They are four cheap day
#: lookups against an indexed day column, and returning them together
#: makes the basis toggle instant instead of a refetch each time -- the
#: point of the section is reading one movement three ways.
_COMPARATIVE_BASES: dict[str, str] = {
    "yesterday": "1 day",
    "last_week": "7 days",
    "last_month": "1 month",
}


class ComparativeMetrics(BaseModel):
    """One day's figures for one row. Null where that day has no data."""
    # Products
    sales: float | None = None
    units: int | None = None
    # Landing pages
    sessions: int | None = None
    atc: int | None = None
    #: Percent, 0-100. Purchases/sessions on GA4; Shopify has no purchase
    #: event at this grain and uses reached-checkout/sessions, a strictly
    #: earlier funnel step, so the UI labels which one is showing.
    conversion_rate: float | None = None


class ComparativeRow(BaseModel):
    #: master_sku for products, landing page path for landing pages.
    key: str
    current: ComparativeMetrics
    yesterday: ComparativeMetrics
    last_week: ComparativeMetrics
    last_month: ComparativeMetrics


class ComparativeResponse(BaseModel):
    dimension: str
    source: str | None
    #: The day everything is measured against. Echoed back because the
    #: request may name a day the source has not landed yet (GA4 runs a
    #: day behind Shopify) and the UI has to say which day it drew.
    anchor: date
    #: True when the anchor is the current date, so its figures cover
    #: only the hours elapsed so far and are NOT comparable with the
    #: three complete days beside them. Measured 2026-10-16 at 16:30
    #: IST, product sales read 89,706 against 591,959 the day before --
    #: a 85% "drop" that is only the clock. The UI says so on the face
    #: of the section rather than letting the deltas be read straight.
    anchor_is_partial: bool
    basis_days: dict[str, date]
    rows: list[ComparativeRow]
    #: Summed over the rows RETURNED, not the whole store. For products
    #: that is the tracked master-SKU catalogue, which was 88% of store
    #: sales and 74% of units on 2026-10-15; the rest sits on SKUs
    #: outside the SD/SM/SU master pattern.
    totals: ComparativeRow
    row_count: int


#: Four day-slots pivoted in one pass. A FILTER per slot beats four
#: scans or a self-join: the day column is indexed, the IN list is four
#: literals, and every matching row is visited once.
_COMPARATIVE_SQL: dict[str, str] = {
    "products": """
SELECT master_sku AS key,
       {agg}
FROM cpis_by_sku_daily
WHERE day IN (:d_current, :d_yesterday, :d_last_week, :d_last_month)
GROUP BY master_sku
""",
    "landing-pages:ga4": """
SELECT landing_page AS key,
       {agg}
FROM ga4_daily_landing
WHERE day IN (:d_current, :d_yesterday, :d_last_week, :d_last_month)
  AND landing_page IS NOT NULL
GROUP BY landing_page
""",
    "landing-pages:shopify": """
SELECT landing_page_path AS key,
       {agg}
FROM landing_page_sessions_daily
WHERE session_date IN (:d_current, :d_yesterday, :d_last_week, :d_last_month)
  AND landing_page_path IS NOT NULL
GROUP BY landing_page_path
""",
}

#: Per source, the SQL for each metric inside a slot's FILTER. `{d}` is
#: the day parameter for that slot.
_COMPARATIVE_METRICS: dict[str, dict[str, str]] = {
    "products": {
        "sales": "COALESCE(SUM(order_revenue) FILTER (WHERE day = {d}), 0)",
        "units": "COALESCE(SUM(order_units) FILTER (WHERE day = {d}), 0)",
    },
    "landing-pages:ga4": {
        "sessions": "COALESCE(SUM(sessions) FILTER (WHERE day = {d}), 0)",
        "atc": "COALESCE(SUM(add_to_carts) FILTER (WHERE day = {d}), 0)",
        "conversion_rate": (
            "ROUND(100.0 * SUM(purchases) FILTER (WHERE day = {d}) "
            "/ NULLIF(SUM(sessions) FILTER (WHERE day = {d}), 0), 2)"),
    },
    "landing-pages:shopify": {
        "sessions": "COALESCE(SUM(sessions) FILTER (WHERE session_date = {d}), 0)",
        "atc": ("COALESCE(SUM(sessions_with_cart_additions) "
                "FILTER (WHERE session_date = {d}), 0)"),
        "conversion_rate": (
            "ROUND(100.0 * SUM(sessions_that_reached_checkout) "
            "FILTER (WHERE session_date = {d}) "
            "/ NULLIF(SUM(sessions) FILTER (WHERE session_date = {d}), 0), 2)"),
    },
}

#: Which metric orders the table, per dimension. Biggest current value
#: first -- the rows worth comparing are the ones carrying the volume.
_COMPARATIVE_SORT = {"products": "sales", "landing-pages": "sessions"}

#: Newest day each source holds, for clamping the anchor.
_COMPARATIVE_NEWEST: dict[str, str] = {
    "products": "SELECT MAX(day) FROM cpis_by_sku_daily",
    "landing-pages:ga4": "SELECT MAX(day) FROM ga4_daily_landing",
    "landing-pages:shopify":
        "SELECT MAX(session_date) FROM landing_page_sessions_daily",
}


def _comparative_key(dimension: str, source: str) -> str:
    return dimension if dimension == "products" else dimension + ":" + source


@router.get("/dashboard/comparative", response_model=ComparativeResponse)
@cached_analytics(ttl=300.0)
async def get_dashboard_comparative(
    session: SessionDep,
    dimension: Literal["products", "landing-pages"] = Query(
        default="products", description="Which table to compare."),
    source: Literal["ga4", "shopify"] = Query(
        default="ga4",
        description="Landing pages only. GA4 reads purchases for the "
                    "conversion rate; Shopify has no purchase event at "
                    "this grain and reads reached-checkout instead."),
    anchor: date | None = Query(
        default=None,
        description="Day under comparison. Defaults to the newest day the "
                    "chosen source holds, which is not the same day for "
                    "every source."),
    limit: int = Query(default=25, ge=1, le=200),
) -> ComparativeResponse:
    """One day against yesterday, the same weekday last week, and the
    same date last month.

    All three bases come back together; the UI switches between them
    without another request.
    """
    key = _comparative_key(dimension, source)
    # Clamp to what the source actually holds. GA4 lands a day behind
    # Shopify, so asking for today is a reasonable request that would
    # otherwise come back empty with nothing explaining why.
    newest = (await session.execute(text(_COMPARATIVE_NEWEST[key]))).scalar()
    empty = ComparativeMetrics()
    if newest is None:
        return ComparativeResponse(
            dimension=dimension,
            source=None if dimension == "products" else source,
            anchor=date.today(), anchor_is_partial=True, basis_days={}, rows=[],
            totals=ComparativeRow(key="TOTAL", current=empty, yesterday=empty,
                                  last_week=empty, last_month=empty),
            row_count=0)
    resolved = min(anchor, newest) if anchor else newest

    # Date arithmetic in Postgres, not Python: '1 month' has to clamp to
    # the month's last valid day, which timedelta cannot express. All
    # three in one statement rather than one round trip each.
    #
    # CAST(:a AS date), not :a::date -- SQLAlchemy's text() reads the
    # colon in `::` as the start of another bind parameter and emits
    # SQL the driver rejects.
    basis_sql = ", ".join(
        "CAST(CAST(:a AS date) - INTERVAL '" + interval + "' AS date) AS " + name
        for name, interval in _COMPARATIVE_BASES.items())
    basis_row = (await session.execute(
        text("SELECT " + basis_sql), {"a": resolved})).mappings().one()
    basis_days: dict[str, date] = {name: basis_row[name] for name in _COMPARATIVE_BASES}
    params: dict[str, object] = {"d_current": resolved}
    for name, day in basis_days.items():
        params["d_" + name] = day

    metrics = _COMPARATIVE_METRICS[key]
    slots = ["current", *_COMPARATIVE_BASES]
    agg = ",\n       ".join(
        expr.format(d=":d_" + slot) + " AS " + slot + "_" + metric
        for slot in slots for metric, expr in metrics.items())
    sort_metric = _COMPARATIVE_SORT[dimension]
    sql = (_COMPARATIVE_SQL[key].format(agg=agg)
           + "ORDER BY current_" + sort_metric + " DESC NULLS LAST, key\n"
           + "LIMIT :limit")
    params["limit"] = limit

    result = (await session.execute(text(sql), params)).mappings().all()

    def pick(row, slot: str) -> ComparativeMetrics:
        out: dict[str, float | int | None] = {}
        for m in metrics:
            raw = row[slot + "_" + m]
            out[m] = None if raw is None else (
                float(raw) if m in ("sales", "conversion_rate") else int(raw))
        return ComparativeMetrics(**out)

    rows = [ComparativeRow(key=r["key"], current=pick(r, "current"),
                           yesterday=pick(r, "yesterday"),
                           last_week=pick(r, "last_week"),
                           last_month=pick(r, "last_month"))
            for r in result]

    def total(slot: str) -> ComparativeMetrics:
        out: dict[str, float | int | None] = {}
        for m in metrics:
            if m == "conversion_rate":
                continue
            vals = [v for r in rows
                    if (v := getattr(getattr(r, slot), m)) is not None]
            out[m] = sum(vals) if vals else None
        # A rate cannot be summed. Rebuild it from the slot's own
        # numerator and denominator so a 40k-session page outweighs a
        # 12-session one instead of counting the same.
        if "conversion_rate" in metrics:
            sess = 0
            conv = 0.0
            for r in rows:
                slot_metrics = getattr(r, slot)
                s = slot_metrics.sessions or 0
                sess += s
                conv += (slot_metrics.conversion_rate or 0.0) / 100.0 * s
            out["conversion_rate"] = round(100.0 * conv / sess, 2) if sess else None
        return ComparativeMetrics(**out)

    return ComparativeResponse(
        dimension=dimension,
        source=None if dimension == "products" else source,
        anchor=resolved, anchor_is_partial=resolved >= date.today(),
        basis_days=basis_days, rows=rows,
        totals=ComparativeRow(key="TOTAL", current=total("current"),
                              yesterday=total("yesterday"),
                              last_week=total("last_week"),
                              last_month=total("last_month")),
        row_count=len(rows))


@router.get("/dashboard/sessions", response_model=DashboardSessionsResponse)
@cached_analytics(ttl=300.0)
async def get_dashboard_sessions(
    session: SessionDep,
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
) -> DashboardSessionsResponse:
    """Meta-driven Shopify sessions, cached apart from the headline KPIs.

    The silver refresh pre-aggregates one row per day, carrying both the
    all-traffic total and the Meta-only subset (the source rule lives in
    `app.services.dashboard_sessions.META_SOURCE_SQL`). Read that small
    snapshot instead of scanning millions of session rows on each cache
    miss. NULL distinguishes missing data from a recorded zero.

    Meta-only because every numerator paired with it on the Dashboard --
    ad spend, attributed revenue, attributed orders -- is Meta's. Over
    all history that is 14,519,759 sessions of 20,045,933, so the old
    all-traffic denominator made cost per session read 27.6% low.
    """
    if (date_from is None) != (date_to is None):
        raise HTTPException(status_code=422, detail="Provide both date_from and date_to")
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from must not be after date_to")
    where = "WHERE day IS NOT NULL AND sessions IS NOT NULL"
    params: dict[str, object] = {}
    if date_from and date_to:
        where += " AND day BETWEEN :date_from AND :date_to"
        params = {"date_from": date_from, "date_to": date_to}
    try:
        row = (await session.execute(text(
            "SELECT SUM(meta_sessions), SUM(sessions), MIN(day), MAX(day), COUNT(*) "
            f"FROM public.shopify_sessions_daily {where}"
        ), params)).one()
    except DBAPIError as exc:
        sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
        if sqlstate == "42P01":
            # Do not fall back to the expensive raw scan or cache false zeros.
            raise HTTPException(
                status_code=503,
                detail="Session summary is not ready. Run scripts/refresh_dashboard_sessions.py once.",
            ) from exc
        # 42703 = undefined_column: the rollup predates meta_sessions.
        # Same answer as a missing table -- rerun the refresh -- and the
        # same refusal to quietly serve all-traffic numbers in its place.
        if sqlstate == "42703":
            raise HTTPException(
                status_code=503,
                detail="Session summary predates the Meta split. Run scripts/refresh_dashboard_sessions.py once.",
            ) from exc
        raise
    # ARPU comes from a separate, tiny table and must not take the
    # whole tile down if it is missing -- it was added later than the
    # rest of this response.
    arpu = {}
    try:
        # The `(all)` rows only: the per-device rows beside them would
        # double-count anyone who used two devices in a day.
        where = "WHERE device_category = '(all)'"
        aparams: dict[str, object] = {}
        if date_from and date_to:
            where += " AND day BETWEEN :af AND :at"
            aparams = {"af": date_from, "at": date_to}
        a = (await session.execute(text(
            "SELECT COALESCE(SUM(active_users), 0), COALESCE(SUM(total_revenue), 0), "
            "       COALESCE(SUM(sessions), 0), COALESCE(SUM(purchases), 0) "
            f"FROM public.ga4_arpu_daily {where}"
        ), aparams)).first()
        if a and a[0]:
            arpu = {"ga4_arpu": float(a[1]) / int(a[0]),
                    "ga4_active_users": int(a[0]),
                    "ga4_revenue": float(a[1])}
        # Sessions can be present on days active_users is not, so these
        # are kept outside the ARPU guard rather than hidden by it.
        if a and a[2]:
            arpu["ga4_sessions"] = int(a[2])
            arpu["ga4_purchases"] = int(a[3])
    except DBAPIError:
        # Table not built yet. The session figures are still good.
        pass

    return DashboardSessionsResponse(
        total_sessions=int(row[0]) if row[0] is not None else None,
        all_sessions=int(row[1]) if row[1] is not None else None,
        session_data_from=row[2], session_data_to=row[3], available_days=int(row[4]),
        **arpu,
    )


# ------------------------------------------------------------------
# Dashboard tab -- per-widget endpoints. The old monolithic
# /overview-summary ran 5 queries serially and took ~65s, dominated
# by loading 340k shopify_order_attribution rows to Python and
# classifying channels there (~27s alone). Splitting lets the
# frontend fire all 5 in parallel AND render each tile as its own
# data arrives (progressive loading, no head-of-line blocking).
# ------------------------------------------------------------------
@router.get("/dashboard/kpis", response_model=KpisResponse)
@cached_analytics(ttl=60.0)
async def get_dashboard_kpis(
    session: SessionDep,
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
) -> KpisResponse:
    """Lifetime from the gold table; windowed from the daily sources.

    The two paths read DIFFERENT tables on purpose, because neither can do
    both jobs:

      ad_performance_summary  one row per ad, lifetime, no date column. It is
                              the only source that spans all history, so the
                              unwindowed view must keep using it -- its spend
                              is 40.4cr against the daily table's 11.4cr.
      insights_daily_by_ad    day grain, but only back to SPEND_DATA_FLOOR
                              (2025-12-29). Correct inside that span, 72%
                              short of lifetime outside it.
      shopify_order_attribution  created_at spans 2020-11 onward, so revenue
                              and orders window exactly with no floor.

    Swapping the lifetime view to the daily table would have silently cut the
    headline spend by ~72%, so it is left alone; a windowed request reports
    spend_data_from when it reaches past the floor.
    """
    df, dt = _dashboard_date_bounds(date_from, date_to)

    if not (df and dt):
        totals = (await session.execute(text(
            "SELECT COALESCE(SUM(spend),0), COALESCE(SUM(impressions),0), "
            "COALESCE(SUM(shopify_revenue),0), COALESCE(SUM(shopify_orders),0) "
            "FROM ad_performance_summary"
        ))).one()
        acq = (await session.execute(text(
            "SELECT COUNT(*), COALESCE(SUM(total_price),0) "
            "FROM public.order_customer_type WHERE is_new_customer"
        ))).one()
        # Lifetime takes its headline from ad_performance_summary, which
        # is per-AD and so already Meta's. The session band still needs
        # the figure selected the same way as its denominator, so it is
        # read from the orders table under the session rule rather than
        # assumed equal to the headline.
        meta = (await session.execute(text(
            "SELECT COALESCE(SUM(total_price),0), COUNT(*) "
            "FROM shopify_order_attribution "
            f"WHERE {META_SOURCE_SQL}"
        ))).one()
        g_spend, k_spend, _extra, k_days = await _blended_spend(session, None, None)
        return KpisResponse(
            total_spend=float(totals[0]),
            total_impressions=float(totals[1]),
            total_shopify_revenue=float(totals[2]),
            total_shopify_orders=int(totals[3]),
            meta_shopify_revenue=float(meta[0]),
            meta_shopify_orders=int(meta[1]),
            google_spend=round(g_spend, 2),
            kwikchat_spend=round(k_spend, 2),
            blended_spend=round(float(totals[0]) + g_spend + k_spend, 2),
            kwikchat_estimated_days=k_days,
            new_customers=int(acq[0]),
            new_customer_revenue=float(acq[1]),
        )

    ads = (await session.execute(text(
        "SELECT COALESCE(SUM(spend),0), COALESCE(SUM(impressions),0), "
        "(SELECT MIN(day) FROM insights_daily_by_ad) "
        "FROM insights_daily_by_ad WHERE day BETWEEN :df AND :dt"
    ), {"df": df, "dt": dt})).one()
    shop = await _get_dashboard_order_groups(session, df, dt)
    meta_srcs = await _meta_sources(session, (row[0] for row in shop))
    g_spend, k_spend, _extra, k_days = await _blended_spend(session, df, dt)
    # `order_day` is a date, so BETWEEN is inclusive on both ends and
    # matches the spend window above exactly -- the two halves of
    # Acquisition MER must cover the same days or the ratio is a
    # comparison between two different periods.
    acq = (await session.execute(text(
        "SELECT COUNT(*), COALESCE(SUM(total_price),0) "
        "FROM public.order_customer_type "
        "WHERE is_new_customer AND order_day BETWEEN :df AND :dt"
    ), {"df": df, "dt": dt})).one()
    floor = ads[2]
    return KpisResponse(
        total_spend=float(ads[0]),
        total_impressions=float(ads[1]),
        total_shopify_revenue=float(sum(row[2] or 0 for row in shop)),
        total_shopify_orders=sum(row[3] for row in shop),
        meta_shopify_revenue=float(sum(row[2] or 0 for row in shop if row[0] in meta_srcs)),
        meta_shopify_orders=sum(row[3] for row in shop if row[0] in meta_srcs),
        google_spend=round(g_spend, 2),
        kwikchat_spend=round(k_spend, 2),
        blended_spend=round(float(ads[0]) + g_spend + k_spend, 2),
        kwikchat_estimated_days=k_days,
        new_customers=int(acq[0]),
        new_customer_revenue=float(acq[1]),
        spend_data_from=floor.isoformat() if floor and df < floor else None,
    )


@router.get("/dashboard/category-breakdown", response_model=list[BreakdownItem])
@cached_analytics(ttl=60.0)
async def get_dashboard_category_breakdown(
    session: SessionDep,
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
) -> list[BreakdownItem]:
    # Windowed: daily spend joined to the gold table purely for `category`,
    # which only exists at ad grain. Same floor caveat as /dashboard/kpis.
    df, dt = _dashboard_date_bounds(date_from, date_to)
    if df and dt:
        rows = (await session.execute(text(
            "SELECT COALESCE(s.category,'Uncategorized'), SUM(d.spend) "
            "FROM insights_daily_by_ad d "
            "LEFT JOIN ad_performance_summary s ON s.ad_id = d.ad_id "
            "WHERE d.day BETWEEN :df AND :dt "
            "GROUP BY 1 ORDER BY 2 DESC"
        ), {"df": df, "dt": dt})).all()
        return [BreakdownItem(label=r[0], value=float(r[1] or 0)) for r in rows]
    rows = (await session.execute(text(
        "SELECT COALESCE(category,'Uncategorized'), SUM(spend) "
        "FROM ad_performance_summary GROUP BY 1 ORDER BY 2 DESC"
    ))).all()
    return [BreakdownItem(label=r[0], value=float(r[1] or 0)) for r in rows]


# Dashboard ranges use inclusive calendar dates across every widget. Lifetime
# ad totals retain the gold history; selected dates read daily metrics.
def _parse_day(value: str | None, field: str) -> date | None:
    """ISO string -> date, or a 400. Never hand asyncpg the raw string.

    asyncpg types each bind param from its SQL context and then encodes the
    Python value itself -- given a date column it calls .toordinal() on the
    argument, so a str raises
        DataError: invalid input ... ('str' object has no attribute 'toordinal')
    and the endpoint 500s. psycopg2 coerces strings silently, so the same SQL
    verified by hand against psycopg2 still fails here. Parse, then bind.
    """
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{field} must be YYYY-MM-DD, got {value!r}")


def _dashboard_date_bounds(date_from: str | None, date_to: str | None) -> tuple[date | None, date | None]:
    df, dt = _parse_day(date_from, "date_from"), _parse_day(date_to, "date_to")
    if (df is None) != (dt is None):
        raise HTTPException(status_code=422, detail="Provide both date_from and date_to")
    if df and dt and df > dt:
        raise HTTPException(status_code=422, detail="date_from must not be after date_to")
    return df, dt


# ----------------------------------------------------------------------
# MER (Meta + Google)
# ----------------------------------------------------------------------
#: Store revenue over paid spend, with NO attribution anywhere in it.
#:
#: Every other efficiency figure on this dashboard divides an ATTRIBUTED
#: numerator by spend, and attribution on this store is partial by
#: construction: GA4 sees 76% of orders, Shopify's own journey data is
#: empty for 96% (GoKwik owns the checkout), and roughly half of ad ids
#: never resolve to a named ad. MER needs none of that. Two totals, both
#: measured directly, neither depending on a join holding up.
#:
#: WHAT THE TWO SIDES ARE
#:
#:   numerator    shopify_sales_daily.total_sales
#:   denominator  insights_daily_by_ad.spend  (Meta)
#:              + google_ads_spend_daily.spend (Google)
#:
#: total_sales, not gross_sales, because that is the column the media
#: plan's own "Shopify Gross Sales" row holds -- verified to the rupee
#: for Aug and Sep 2026 (Rs 4,66,64,711 and Rs 4,70,14,114). gross_sales
#: in this warehouse is a different, larger figure (Rs 5,68,42,195 for
#: Sep) and using it would silently inflate every reading by ~21%.
#:
#: WHAT THIS IS NOT
#:
#: The media plan tracks three MERs. This is NONE of them exactly:
#:
#:   TOTAL MER  all-channel revenue / all marketing cost      3.60 Sep 26
#:   D2C MER    Shopify / (Meta + Google + Kwikchat)          3.22 Sep 26
#:   this       Shopify / (Meta + Google)                     3.58 Sep 26
#:
#: Kwikchat was Rs 14.3L in September, 8.5% of D2C spend, and leaving it
#: out lifts the ratio about 11%. The warehouse holds no Kwikchat spend,
#: nor Amazon/Myntra/Zepto ads, content, influencer or tech cost, and no
#: marketplace revenue -- so neither of the plan's figures can be
#: reproduced here yet. The UI says Meta + Google on its face for that
#: reason: a reader comparing it with the monthly deck must be able to
#: see why the two differ without being told.
#: CLAMPED TO THE DAYS BOTH PLATFORMS COVER, and revenue to the same
#: window.
#:
#: The two spend tables do not end on the same day. Meta's insights
#: arrive a day behind while Google's land the same morning, so a range
#: ending today picks up revenue and Google spend for a day Meta has
#: not reported. That is a denominator missing one of its two parts
#: against a full numerator, and the ratio reads high -- on 2026-10-19
#: it was the difference between a real 3.55x and a day showing no Meta
#: spend at all.
#:
#: So the window is the INTERSECTION: the later of the two first days,
#: the earlier of the two last days, inside whatever range was asked
#: for. Revenue is cut to the same window, because a numerator covering
#: more days than its denominator is the same error in the other
#: direction. The response hands back the window it actually used.
#:
#: GREATEST and LEAST skip NULLs in Postgres, so a bound coming back
#: empty widens rather than annihilates the window.
_BLENDED_MER_SQL = """
WITH bounds AS (
  SELECT GREATEST((SELECT MIN(day) FROM public.insights_daily_by_ad),
                  (SELECT MIN(day) FROM public.google_ads_spend_daily)
                  {clamp_lo}) AS lo,
         LEAST((SELECT MAX(day) FROM public.insights_daily_by_ad),
               (SELECT MAX(day) FROM public.google_ads_spend_daily)
               {clamp_hi}) AS hi
),
days AS (
  SELECT s.day FROM public.shopify_sales_daily s, bounds b
  WHERE s.day BETWEEN b.lo AND b.hi
  GROUP BY s.day
),
rev AS (
  -- The D2C block of the media plan, same grain and same window as the
  -- ratio above it. Every column here is Shopify's own, so the figures
  -- reconcile with the plan to the rupee rather than being rebuilt from
  -- orders.
  SELECT s.day,
         SUM(s.total_sales)            AS revenue,
         SUM(s.new_customers)          AS new_customers,
         SUM(s.returning_customers)    AS returning_customers,
         SUM(s.total_sales_first_time) AS sales_first_time,
         SUM(s.total_sales_returning)  AS sales_returning
  FROM public.shopify_sales_daily s, bounds b
  WHERE s.day BETWEEN b.lo AND b.hi
  GROUP BY s.day
),
meta AS (
  SELECT i.day, SUM(i.spend) AS spend
  FROM public.insights_daily_by_ad i, bounds b
  WHERE i.day BETWEEN b.lo AND b.hi
  GROUP BY i.day
),
goog AS (
  SELECT g.day, SUM(g.spend) AS spend
  FROM public.google_ads_spend_daily g, bounds b
  WHERE g.day BETWEEN b.lo AND b.hi
  GROUP BY g.day
),
-- Kwikchat deliberately does NOT constrain the window above. It is a
-- flat placeholder, so letting it clamp the range would be the tail
-- wagging the dog; the window stays the days Meta and Google both
-- report, and Kwikchat contributes whatever it has inside that.
kwik AS (
  SELECT k.day, SUM(k.spend) AS spend,
         bool_or(k.is_estimate) AS is_estimate
  FROM public.kwikchat_spend_daily k, bounds b
  WHERE k.day BETWEEN b.lo AND b.hi
  GROUP BY k.day
)
SELECT d.day,
       COALESCE(rev.revenue, 0)             AS revenue,
       COALESCE(rev.new_customers, 0)       AS new_customers,
       COALESCE(rev.returning_customers, 0) AS returning_customers,
       COALESCE(rev.sales_first_time, 0)    AS sales_first_time,
       COALESCE(rev.sales_returning, 0)     AS sales_returning,
       COALESCE(meta.spend, 0)   AS meta_spend,
       COALESCE(goog.spend, 0)   AS google_spend,
       COALESCE(kwik.spend, 0)   AS kwikchat_spend,
       COALESCE(kwik.is_estimate, false) AS kwikchat_is_estimate
FROM days d
     LEFT JOIN rev  ON rev.day  = d.day
     LEFT JOIN meta ON meta.day = d.day
     LEFT JOIN goog ON goog.day = d.day
     LEFT JOIN kwik ON kwik.day = d.day
ORDER BY d.day
"""


class BlendedMerPoint(BaseModel):
    day: date
    revenue: float
    meta_spend: float
    google_spend: float
    kwikchat_spend: float
    #: None, not 0, on a day with revenue but no spend yet. Meta reports
    #: a day behind, so today's row would otherwise read as an enormous
    #: ratio rather than an absent one.
    mer: float | None


class BlendedMerResponse(BaseModel):
    revenue: float
    meta_spend: float
    google_spend: float
    #: A flat placeholder until the real figures arrive, so every ratio
    #: that divides by spend stops reading high. Omitting it was not
    #: neutral: Sep 2026 gives MER 3.58x without and 3.35x with, against
    #: the media plan's own 3.22x.
    kwikchat_spend: float
    #: Days in the window whose Kwikchat figure is still the estimate.
    #: Non-zero means the card must say so -- an assumption a reader
    #: cannot see is worse than one they can.
    kwikchat_estimated_days: int
    total_spend: float
    mer: float | None
    #: Share of spend each platform carries, so a reader can see at a
    #: glance how much of the denominator Google is -- it was 9.1% over
    #: the 30 days to 2026-10-19, which is the whole reason this figure
    #: moved from 3.97x to 3.61x when Google was ingested.
    google_share_of_spend: float | None
    points: list[BlendedMerPoint]
    #: Days inside the window that carry revenue but no spend from one
    #: of the two platforms. After the clamp these are GAPS IN THE
    #: MIDDLE, not the trailing reporting lag -- that is cut off by the
    #: window itself. Stated rather than smoothed over: they push the
    #: ratio up.
    days_missing_meta: int
    days_missing_google: int
    #: The window actually measured: the days BOTH platforms cover,
    #: inside whatever was asked for. Echoed back because it is often
    #: narrower than the range on the picker -- Meta reports a day
    #: behind Google, so "to today" almost always means "to yesterday".
    window_from: date | None
    window_to: date | None
    #: True when the clamp moved either end, so the UI can say which
    #: days it is actually describing instead of implying the picker's.
    window_clamped: bool

    # --- the media plan's D2C block, same window -------------------
    new_customers: int
    returning_customers: int
    sales_first_time: float
    sales_returning: float
    #: Returning as a share of customers who bought in the window.
    #:
    #: returning / (new + returning). The media plan's own cell reads
    #: W31/SUM(W29:W31), which spans "NEW CUSTOMERS ACQUIRED", "New New
    #: Customers after cancelation and return and RTO" AND "RETURNING
    #: CUSTOMERS" -- and rows 29 and 30 are the same cohort counted
    #: twice, the second adjusted for RTO. That halves the figure: Sep
    #: 2026 reads 19.6% there against 32.8% here on the same inputs.
    #: This is the undoubled one.
    returning_customer_pct: float | None
    #: returning sales / (first-time + returning). Matches the plan
    #: exactly -- 41.35% for Sep 2026, 39.93% for Aug.
    returning_revenue_pct: float | None
    #: Spend per new customer, on the SAME two platforms as the ratio
    #: above. The plan divides Meta+Google+Kwikchat by an RTO-adjusted
    #: new-customer count and gets Rs 588.52 for Sep; this reads lower
    #: because the warehouse holds neither Kwikchat spend nor the RTO
    #: adjustment.
    blended_cac: float | None


@router.get("/dashboard/blended-mer", response_model=BlendedMerResponse)
@cached_analytics(ttl=300.0)
async def get_dashboard_blended_mer(
    session: SessionDep,
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
) -> BlendedMerResponse:
    """Shopify revenue over Meta + Google spend, with no attribution."""
    df, dt = _dashboard_date_bounds(date_from, date_to)
    params: dict[str, object] = {}
    # The requested range is one more bound among the coverage bounds,
    # not a separate filter -- GREATEST/LEAST pick whichever is tighter.
    clamp_lo = clamp_hi = ""
    if df and dt:
        clamp_lo, clamp_hi = ", :df", ", :dt"
        params = {"df": df, "dt": dt}
    sql = _BLENDED_MER_SQL.format(clamp_lo=clamp_lo, clamp_hi=clamp_hi)
    rows = (await session.execute(text(sql), params)).mappings().all()

    points: list[BlendedMerPoint] = []
    revenue = meta_total = google_total = kwik_total = 0.0
    kwik_estimated = 0
    new_c = ret_c = 0
    sales_first = sales_ret = 0.0
    missing_meta = missing_google = 0
    for r in rows:
        rv = float(r["revenue"] or 0)
        new_c += int(r["new_customers"] or 0)
        ret_c += int(r["returning_customers"] or 0)
        sales_first += float(r["sales_first_time"] or 0)
        sales_ret += float(r["sales_returning"] or 0)
        ms = float(r["meta_spend"] or 0)
        gs = float(r["google_spend"] or 0)
        ks = float(r["kwikchat_spend"] or 0)
        if r["kwikchat_is_estimate"]:
            kwik_estimated += 1
        kwik_total += ks
        revenue += rv
        meta_total += ms
        google_total += gs
        if rv > 0 and ms == 0:
            missing_meta += 1
        if rv > 0 and gs == 0:
            missing_google += 1
        spend = ms + gs + ks
        points.append(BlendedMerPoint(
            day=r["day"], revenue=rv, meta_spend=ms, google_spend=gs,
            kwikchat_spend=ks,
            mer=round(rv / spend, 3) if spend > 0 else None))

    total_spend = meta_total + google_total + kwik_total
    return BlendedMerResponse(
        revenue=round(revenue, 2),
        meta_spend=round(meta_total, 2),
        google_spend=round(google_total, 2),
        kwikchat_spend=round(kwik_total, 2),
        kwikchat_estimated_days=kwik_estimated,
        total_spend=round(total_spend, 2),
        mer=round(revenue / total_spend, 3) if total_spend > 0 else None,
        google_share_of_spend=(round(100.0 * google_total / total_spend, 1)
                               if total_spend > 0 else None),
        points=points,
        days_missing_meta=missing_meta,
        days_missing_google=missing_google,
        window_from=points[0].day if points else None,
        window_to=points[-1].day if points else None,
        window_clamped=bool(points) and bool(df and dt)
                       and (points[0].day != df or points[-1].day != dt),
        new_customers=new_c,
        returning_customers=ret_c,
        sales_first_time=round(sales_first, 2),
        sales_returning=round(sales_ret, 2),
        returning_customer_pct=(round(100.0 * ret_c / (new_c + ret_c), 2)
                                if (new_c + ret_c) else None),
        returning_revenue_pct=(round(100.0 * sales_ret / (sales_first + sales_ret), 2)
                               if (sales_first + sales_ret) else None),
        blended_cac=(round(total_spend / new_c, 2) if new_c else None))

# ----------------------------------------------------------------------
# MER by month (the media plan's own layout)
# ----------------------------------------------------------------------
#: The Blended MER + CAC tab, month by month, for the figures this
#: warehouse can source. Metrics down the rows, months across the
#: columns -- the plan's orientation, kept so the two can be read side
#: by side.
#:
#: FORMULAS TRACK THE TAB AS OF 2026-10-19, which changed that morning:
#:
#:   Returning Customer %  was W31/SUM(W29:W31), counting the new
#:                         cohort twice; now W32/SUM(W30,W32). The
#:                         corrected shape is what this already used.
#:   Ad spend + GST@18%    was SUM(W2:W4)*1.18; now SUM(W2:W4). GST
#:                         left the A-MER denominator, so A-MER rose
#:                         from 1.60 to 1.89 for Sep 2026.
#:   CM                    was W55-W54; now W56-W55-(0.18*W55). The
#:                         18% moved here.
#:   CM %                  new row, CM / Shopify gross sales.
#:
#: The tab's "Ad spend + GST@18%" label is now stale -- it no longer
#: adds GST -- so this calls the same quantity "ad spend" and applies
#: the 18% only inside contribution margin, which is where the tab now
#: applies it too.
#:
#: SPEND IS META + GOOGLE, as the card above it. The plan's own D2C
#: figures add Kwikchat, so its D2C MER and Blended CAC read lower and
#: higher respectively; the UI says so rather than implying a match.
_MER_BY_PERIOD_SQL = """
WITH bounds AS (
  SELECT GREATEST((SELECT MIN(day) FROM public.insights_daily_by_ad),
                  (SELECT MIN(day) FROM public.google_ads_spend_daily)) AS lo,
         LEAST((SELECT MAX(day) FROM public.insights_daily_by_ad),
               (SELECT MAX(day) FROM public.google_ads_spend_daily)) AS hi
),
shop AS (
  SELECT date_trunc(:grain, s.day)::date AS mo,
         SUM(s.total_sales)            AS revenue,
         SUM(s.new_customers)          AS new_customers,
         SUM(s.returning_customers)    AS returning_customers,
         SUM(s.total_sales_first_time) AS sales_first_time,
         SUM(s.total_sales_returning)  AS sales_returning
  FROM public.shopify_sales_daily s, bounds b
  WHERE s.day BETWEEN b.lo AND b.hi
  GROUP BY 1
),
meta AS (
  SELECT date_trunc(:grain, i.day)::date AS mo,
         SUM(i.spend) AS spend, SUM(i.conv_value) AS claimed
  FROM public.insights_daily_by_ad i, bounds b
  WHERE i.day BETWEEN b.lo AND b.hi
  GROUP BY 1
),
goog AS (
  -- conv_value is Google's `metrics.conversions_value`, the PRIMARY
  -- conversion actions only. Verified against the Google Ads API on
  -- 2026-10-21: exact to the rupee on every settled day, +0.56% over 30
  -- days, all of it the last 8 days still attributing.
  --
  -- It is emphatically NOT `all_conversions_value`, which over the same
  -- 30 days reads Rs 456,427,216 against Rs 7,053,096 -- 65x, because it
  -- counts every secondary action. Picking that field would put a
  -- fictional number in the Platform MER row.
  SELECT date_trunc(:grain, g.day)::date AS mo, SUM(g.spend) AS spend,
         SUM(g.conv_value) AS claimed
  FROM public.google_ads_spend_daily g, bounds b
  WHERE g.day BETWEEN b.lo AND b.hi
  GROUP BY 1
),
kwik AS (
  SELECT date_trunc(:grain, k.day)::date AS mo, SUM(k.spend) AS spend,
         bool_or(k.is_estimate) AS is_estimate
  FROM public.kwikchat_spend_daily k, bounds b
  WHERE k.day BETWEEN b.lo AND b.hi
  GROUP BY 1
)
SELECT s.mo,
       COALESCE(s.revenue, 0)             AS revenue,
       COALESCE(s.new_customers, 0)       AS new_customers,
       COALESCE(s.returning_customers, 0) AS returning_customers,
       COALESCE(s.sales_first_time, 0)    AS sales_first_time,
       COALESCE(s.sales_returning, 0)     AS sales_returning,
       COALESCE(m.spend, 0)               AS meta_spend,
       COALESCE(m.claimed, 0)             AS meta_claimed,
       COALESCE(g.spend, 0)               AS google_spend,
       COALESCE(g.claimed, 0)             AS google_claimed,
       COALESCE(k.spend, 0)               AS kwikchat_spend,
       COALESCE(k.is_estimate, false)     AS kwikchat_is_estimate
FROM shop s LEFT JOIN meta m ON m.mo = s.mo
            LEFT JOIN goog g ON g.mo = s.mo
            LEFT JOIN kwik k ON k.mo = s.mo
ORDER BY s.mo
"""


class MerMonth(BaseModel):
    #: First day of the period -- month, quarter or year start.
    month: date
    revenue: float
    meta_spend: float
    google_spend: float
    kwikchat_spend: float
    #: True where any day of the month still carries the placeholder.
    kwikchat_estimated: bool
    ad_spend: float
    #: Meta's own claimed purchase value. Matches the plan to the rupee
    #: (Aug 35,806,763 / Sep 37,231,279), unlike Google's, which runs
    #: 12-44% above the plan's and so is left out entirely.
    meta_claimed: float
    meta_mer: float | None
    #: Google's own claimed conversion value, on the same basis as
    #: Meta's. It was left out of this block until 2026-10-21 because it
    #: ran 12-44% above the media plan's Google figure -- but the plan is
    #: not the authority here. Checked straight against the Google Ads
    #: API, our number is Google's to the rupee, so the divergence is the
    #: plan's own (a different conversion-action set), and excluding a
    #: correct figure made the Platform block read as if Meta were the
    #: only platform claiming anything.
    google_claimed: float
    #: Google's claimed return on its own spend. Runs far above Meta's
    #: -- 5.72x to 12.56x against Meta's 2.88x to 3.49x across May-Oct
    #: 2026 -- which is what Search, Shopping and PMax capturing
    #: high-intent demand looks like, not an error.
    google_mer: float | None
    #: meta_claimed + google_claimed.
    platform_claimed: float
    #: PLATFORM-REPORTED MER: what the ad platforms between them say they
    #: returned, over the spend of the platforms that said it.
    #:
    #: The denominator is meta + google spend, NOT `ad_spend`. Kwikchat
    #: claims nothing, so including its spend would divide a
    #: two-platform numerator by three platforms' spend and read low for
    #: a reason that has nothing to do with the platforms' claims.
    #:
    #: Read it beside `mer`, never instead of it. The two disagree in
    #: both directions -- measured against Shopify's own revenue,
    #: platform-claimed ran -8.5% (Oct), -3.8% (Sep), -0.1% (Aug),
    #: +0.6% (Jul), +3.6% (Jun) and +14.0% (May 2026). Recent months
    #: UNDER-claim because attribution windows are still filling; older
    #: ones over-claim because two platforms bill themselves for the same
    #: order. `mer` is the number that reconciles with the bank.
    platform_mer: float | None
    mer: float | None
    a_mer: float | None
    blended_cac: float | None
    new_customers: int
    returning_customers: int
    sales_first_time: float
    sales_returning: float
    returning_customer_pct: float | None
    returning_revenue_pct: float | None
    #: Net Sales (new-customer revenue) - ad spend - 18% GST on it.
    contribution_margin: float | None
    contribution_margin_pct: float | None
    #: (revenue - prior month revenue) / (spend - prior month spend).
    #: Null for the first month, and where spend did not move.
    incremental_roas: float | None
    #: The month is still running, or one of the two spend sources has
    #: not reported all of it. Flagged rather than dropped: a part-month
    #: is informative as long as nobody reads it as a full one.
    partial: bool


def _period_is_current(start: date, grain: str, today: date) -> bool:
    """Whether `start` names the period `today` falls in."""
    if grain == "year":
        return start.year == today.year
    if grain == "quarter":
        return (start.year, (start.month - 1) // 3) == (today.year, (today.month - 1) // 3)
    return (start.year, start.month) == (today.year, today.month)


@router.get("/dashboard/mer-by-period", response_model=list[MerMonth])
@cached_analytics(ttl=300.0)
async def get_dashboard_mer_by_period(
    session: SessionDep,
    grain: Literal["month", "quarter", "year"] = Query(
        default="month",
        description="Period to aggregate into. The plan reports monthly; "
                    "quarter and year roll the same arithmetic up."),
    periods: int = Query(default=12, ge=1, le=60,
                         description="How many trailing periods to return."),
) -> list[MerMonth]:
    """The media plan's Blended MER tab, for what the warehouse holds.

    Every figure is recomputed FROM THE DAILY ROWS at the requested
    grain -- never averaged up from monthly results. A quarter's MER is
    its revenue over its spend, which is not the mean of three monthly
    MERs: that would weigh a quiet month as heavily as a loud one.
    """
    rows = (await session.execute(
        text(_MER_BY_PERIOD_SQL), {"grain": grain})).mappings().all()
    today = date.today()
    out: list[MerMonth] = []
    prev_rev = prev_spend = None
    for r in rows:
        rev = float(r["revenue"] or 0)
        ms = float(r["meta_spend"] or 0)
        gs = float(r["google_spend"] or 0)
        ks = float(r["kwikchat_spend"] or 0)
        spend = ms + gs + ks
        new_c = int(r["new_customers"] or 0)
        ret_c = int(r["returning_customers"] or 0)
        s_first = float(r["sales_first_time"] or 0)
        s_ret = float(r["sales_returning"] or 0)
        claimed = float(r["meta_claimed"] or 0)
        g_claimed = float(r["google_claimed"] or 0)
        # GST sits ONLY here, matching the tab after its 2026-10-19
        # change: the A-MER denominator is raw spend, contribution
        # margin carries the 18%.
        cm = s_first - spend - 0.18 * spend if spend > 0 else None
        inc = None
        if prev_rev is not None and prev_spend is not None and spend != prev_spend:
            inc = round((rev - prev_rev) / (spend - prev_spend), 2)
        out.append(MerMonth(
            month=r["mo"],
            revenue=round(rev, 2),
            meta_spend=round(ms, 2), google_spend=round(gs, 2),
            kwikchat_spend=round(ks, 2),
            kwikchat_estimated=bool(r["kwikchat_is_estimate"]),
            ad_spend=round(spend, 2),
            meta_claimed=round(claimed, 2),
            meta_mer=round(claimed / ms, 2) if ms > 0 else None,
            google_claimed=round(g_claimed, 2),
            google_mer=round(g_claimed / gs, 2) if gs > 0 else None,
            platform_claimed=round(claimed + g_claimed, 2),
            platform_mer=(round((claimed + g_claimed) / (ms + gs), 2)
                          if (ms + gs) > 0 else None),
            mer=round(rev / spend, 2) if spend > 0 else None,
            a_mer=round(s_first / spend, 2) if spend > 0 else None,
            blended_cac=round(spend / new_c, 2) if new_c else None,
            new_customers=new_c, returning_customers=ret_c,
            sales_first_time=round(s_first, 2), sales_returning=round(s_ret, 2),
            returning_customer_pct=(round(100.0 * ret_c / (new_c + ret_c), 2)
                                    if (new_c + ret_c) else None),
            returning_revenue_pct=(round(100.0 * s_ret / (s_first + s_ret), 2)
                                   if (s_first + s_ret) else None),
            contribution_margin=round(cm, 2) if cm is not None else None,
            contribution_margin_pct=(round(100.0 * cm / rev, 2)
                                     if cm is not None and rev > 0 else None),
            incremental_roas=inc,
            # "Still running" depends on the grain: September is finished
            # when October starts, Q3 is not finished until October, and
            # 2026 is not finished until 2027.
            partial=_period_is_current(r["mo"], grain, today)))
        prev_rev, prev_spend = rev, spend
    return out[-periods:]

@router.get("/dashboard/channel-breakdown", response_model=list[BreakdownItem])
@cached_analytics(ttl=60.0)
async def get_dashboard_channel_breakdown(
    session: SessionDep,
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
) -> list[BreakdownItem]:
    # Aggregate in SQL first (340k rows -> ~200 distinct sources),
    # THEN apply _classify_channel in Python. The branching logic
    # stays in Python (per project convention) but the row shuffle
    # doesn't. This alone drops 27s -> <1s.
    df, dt = _dashboard_date_bounds(date_from, date_to)
    rows = await _get_dashboard_order_groups(session, df, dt)
    channel_totals: dict[str, float] = {}
    for utm_source, organic_ig, total_price, _orders in rows:
        ch = _classify_channel(utm_source, "link_in_bio" if organic_ig else None)
        channel_totals[ch] = channel_totals.get(ch, 0.0) + float(total_price or 0)
    return [BreakdownItem(label=k, value=v) for k, v in channel_totals.items()]


@router.get("/dashboard/top-landing-pages", response_model=list[TopLandingPage])
@cached_analytics(ttl=60.0)
async def get_dashboard_top_landing_pages(
    session: SessionDep,
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
) -> list[TopLandingPage]:
    df, dt = _dashboard_date_bounds(date_from, date_to)
    # Use the same day-grain source for both selected dates and lifetime.
    # The old no-range path silently returned a fixed 30-day snapshot.
    where = "WHERE landing_page_path IS NOT NULL"
    params: dict[str, object] = {}
    if df and dt:
        where += " AND day BETWEEN :df AND :dt"
        params = {"df": df, "dt": dt}
    rows = (await session.execute(text(
        "SELECT landing_page_path, SUM(sessions) AS sessions "
        "FROM shopify_landing_page_analysis " + where +
        " GROUP BY landing_page_path ORDER BY sessions DESC, landing_page_path LIMIT 5"
    ), params)).all()
    return [TopLandingPage(landing_page_path=r[0], sessions=int(r[1] or 0), ad_spend=0.0)
            for r in rows]


@router.get("/dashboard/top-cpis-skus", response_model=list[TopCpisSku])
@cached_analytics(ttl=60.0)
async def get_dashboard_top_cpis_skus(
    session: SessionDep,
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
) -> list[TopCpisSku]:
    df, dt = _dashboard_date_bounds(date_from, date_to)
    if not (df and dt):
        # These two columns are lifetime totals in every stored window.
        rows = (await session.execute(text(
            "SELECT master_sku, ad_spend, cost_per_ncp FROM cpis_by_sku "
            "WHERE window_key = '7d' AND matched_ad_count > 0 "
            "ORDER BY ad_spend DESC, master_sku LIMIT 5"
        ))).all()
        return [TopCpisSku(master_sku=r[0], ad_spend=float(r[1] or 0),
                           cost_per_ncp=float(r[2]) if r[2] is not None else None) for r in rows]

    # Aggregate once per ad before name matching, so each SKU does not
    # rescan the daily table. Reuse the gold layer's exact matching rules.
    rows = (await session.execute(text("""
        SELECT a.ad_id, a.ad_name, d.spend, d.ncp_count
        FROM (
            SELECT ad_id, SUM(spend) AS spend, SUM(ncp_count) AS ncp_count
            FROM insights_daily_by_ad WHERE day BETWEEN :df AND :dt
            GROUP BY ad_id
        ) d
        JOIN ad_lifecycle a ON a.ad_id = d.ad_id
        WHERE a.ad_name IS NOT NULL
    """), {"df": df, "dt": dt})).all()
    skus = (await session.execute(text("SELECT DISTINCT master_sku FROM cpis_by_sku"))).all()
    names = {r[0]: r[1] for r in rows}
    metrics = {r[0]: (r[2] or 0, r[3] or 0) for r in rows}
    result = []
    for (sku,) in skus:
        matched = match_ads_to_sku(sku, names)
        if not matched:
            continue
        spend = sum(metrics[ad_id][0] for ad_id in matched)
        ncp = sum(metrics[ad_id][1] for ad_id in matched)
        result.append(TopCpisSku(master_sku=sku, ad_spend=float(spend),
                                 cost_per_ncp=float(spend / ncp) if ncp > 0 else None))
    return sorted(result, key=lambda row: (-row.ad_spend, row.master_sku))[:5]


# ══════════════════════════════════════════════════════════════════════
# Creative Testing -- ASSET grain, not ad grain
# ══════════════════════════════════════════════════════════════════════
#
# Creative Testing answers "which creatives did we test in this window,
# and how did they do?". The unit is therefore the ASSET, counted once,
# not the ad -- one asset routinely runs in several ads and would
# otherwise be counted several times.
#
# NEW vs ITERATION is decided by when the asset was FIRST PUT IN THE
# AIR, ignoring Meta duplicates -- not by its production date in the
# register (see _CT_IS_NEW for what that cost):
#
#     first non-copy ad launched inside the window  -> New Creative
#     first non-copy ad launched before the window  -> Iteration
#     every ad for the asset is a "copy"            -> always Iteration
#
# The register date is still shown on the row; it just no longer
# decides the bucket. It answers "when was this made", which is not the
# same question as "has this been tested before".
#
# The copy rule is load-bearing, not a detail. Measured 2026-09-15:
# 1,833 of 3,911 mapped ads (46%) carry "copy" in the name, and 604 of
# 1,219 assets (50%) appear in at least one. Meta's duplication flow
# appends "- Copy" to the child ad, so a creative first tested in March
# and duplicated in September would otherwise read as a brand-new
# September test. Dating off the asset register instead of the ad makes
# that impossible by construction.
#
# Copy ads still contribute their spend and conversions -- the same
# creative really did deliver through them -- they just never make an
# asset count as new.

_CT_ASSET_DATES = (
    "SELECT asset_id AS asset_id, date_of_production AS asset_created,"
    "       'video'::text AS reg_media,"
    "       NULLIF(btrim(link_to_asset), '') AS preview_url,"
    "       NULL::text AS thumbnail_url FROM public.content_asset_register"
    " UNION ALL "
    "SELECT requisition_id, asset_date, 'graphic',"
    "       COALESCE(NULLIF(btrim(link_1), ''), NULLIF(btrim(link_2), ''),"
    "                NULLIF(btrim(link_3), ''), NULLIF(btrim(creative), '')),"
    "       NULL::text FROM public.content_graphic_register"
    " UNION ALL "
    "SELECT post_id, post_date, 'influencer',"
    "       COALESCE(NULLIF(btrim(post_link), ''), NULLIF(btrim(download_link), '')),"
    "       NULLIF(btrim(post_thumbnail), '') FROM public.content_influencer_posts"
)

#: Per-ad spend/outcome metrics SCOPED TO THE WINDOW.
#:
#: ad_asset_map carries LIFETIME totals -- ad_lifecycle holds one row per
#: ad, not one per day -- so summing them gave an asset's whole history
#: no matter which dates were selected. The date range only ever decided
#: which assets appeared (`ads_in_window > 0`), never how much money was
#: counted, and the result did not reconcile with Meta: Aug 18 - Sep 17
#: read Rs 3,12,38,772 against a true Rs 1,00,96,279 of spend in the
#: window, 8.3x the Rs 37,42,409 those creatives actually spent in it.
#:
#: insights_daily_by_ad is the only genuinely daily table, so the money
#: metrics come from it. It does NOT carry thruplays, 3-second plays,
#: outbound clicks or post engagements, and Bronze's daily insights rows
#: do not either, so those four stay lifetime and the UI marks them.
_CT_WINDOW_METRICS = (
    "  SELECT i.ad_id,"
    "         sum(i.spend)             AS spend,"
    "         sum(i.impressions)       AS impressions,"
    "         sum(i.purchases)         AS purchases,"
    "         sum(i.conv_value)        AS conv_value,"
    "         sum(i.ncp_count)         AS ncp_count,"
    "         sum(i.ftewv_count)       AS ftewv_count,"
    "         sum(i.clicks)            AS link_clicks,"
    "         sum(i.thruplays)         AS thruplays,"
    "         sum(i.three_sec_plays)   AS three_sec_plays,"
    "         sum(i.outbound_clicks)   AS outbound_clicks,"
    "         sum(i.post_engagements)  AS post_engagements,"
    # Added 2026-09-18. `reach` and `clicks` were in Bronze all along --
    # the flatten never read them, and read inline_link_clicks (a field
    # the fetch never requested) instead, which is why CTR was 0.
    "         sum(i.all_clicks)        AS all_clicks,"
    "         sum(i.reach)             AS reach,"
    "         sum(i.add_to_cart)       AS atc_count,"
    "         sum(i.checkout_initiate) AS ci_count"
    "    FROM public.insights_daily_by_ad i"
    "    JOIN scoped_ad_ids scope ON scope.ad_id = i.ad_id"
    "   WHERE i.day BETWEEN :from_date AND :to_date"
    "   GROUP BY i.ad_id"
)

#: Shopify outcomes for the window, per ad. Windowed on the ORDER's own
#: date, which is the only date that means anything here: an ad that ran
#: in July did not earn a September order.
_CT_WINDOW_SHOPIFY = (
    "  SELECT a.matched_ad_id AS ad_id,"
    "         COUNT(*)                        AS shopify_orders,"
    "         COALESCE(SUM(a.total_price), 0) AS shopify_revenue"
    "    FROM public.shopify_order_attribution a"
    "    JOIN scoped_ad_ids scope ON scope.ad_id = a.matched_ad_id"
    "   WHERE a.matched_ad_id IS NOT NULL"
    "     AND a.created_at >= CAST(:from_date AS date)"
    "     AND a.created_at < (CAST(:to_date AS date) + 1)"
    "   GROUP BY a.matched_ad_id"
)

#: Per-asset rollup across every ad whose name carries the asset's id.
#: `ads_in_window` is what puts an asset in scope; the money metrics are
#: that asset's spend INSIDE the window, so the column sums reconcile
#: with what Meta charged over the same dates.
_CT_AGG = (
    # Decide which assets are in the window before reading their metrics.
    # Keep ALL ads of each qualifying asset: its original/iteration dates,
    # lifetime counters and latest verdict still use exactly the old scope.
    # in_scope reads ad_asset_map DIRECTLY, not through a materialized
    # copy of it.
    #
    # There used to be a `mapped AS MATERIALIZED (SELECT * FROM
    # ad_asset_map)` CTE here that in_scope and scoped_ads both read.
    # MATERIALIZED is an optimisation fence: it spools the ENTIRE table,
    # every column and every row, before the date filter is applied --
    # so ix_ad_asset_map_created (which exists precisely for this
    # predicate) could never be used, and the spool exceeded work_mem
    # (3.5 MB on this instance) and went to disk. The whole table was
    # then spooled a SECOND time for scoped_ads.
    #
    # Reading the table twice through its own indexes is cheaper than
    # spooling it twice to disk: the date range picks up the index, and
    # the join back picks up ix_ad_asset_map_asset. scoped_ads stays
    # MATERIALIZED because the aggregate below does read it repeatedly,
    # and by then it holds only the window's ads rather than all of them.
    "WITH in_scope AS (SELECT asset_id, media FROM public.ad_asset_map "
    " WHERE ad_created_date BETWEEN :from_date AND :to_date GROUP BY asset_id, media), "
    "scoped_ads AS MATERIALIZED (SELECT m.* FROM public.ad_asset_map m JOIN in_scope s "
    " ON s.asset_id = m.asset_id AND s.media IS NOT DISTINCT FROM m.media), "
    "scoped_ad_ids AS MATERIALIZED (SELECT DISTINCT ad_id FROM scoped_ads), "
    "asset_dates AS (" + _CT_ASSET_DATES + "), "
    "win AS (" + _CT_WINDOW_METRICS + "), "
    "winshop AS (" + _CT_WINDOW_SHOPIFY + "), "
    "agg AS ("
    "  SELECT m.asset_id, m.media,"
    "         count(*)                                                   AS ads,"
    "         count(*) FILTER (WHERE m.ad_name ILIKE '%copy%')            AS copy_ads,"
    "         count(*) FILTER (WHERE m.ad_created_date"
    "                                 BETWEEN :from_date AND :to_date)    AS ads_in_window,"
    "         count(*) FILTER (WHERE m.ad_name NOT ILIKE '%copy%')        AS original_ads,"
    "         min(m.ad_created_date)                                      AS first_ad_date,"
    # The date this creative was FIRST put in the air, ignoring
    # Meta duplicates. This is what decides new vs retest -- see
    # _CT_IS_NEW for why the register date cannot.
    "         min(m.ad_created_date) FILTER (WHERE m.ad_name NOT ILIKE '%copy%')"
    "                                                                     AS first_original_ad_date,"
    # When this creative went live on Meta INSIDE the selected dates --
    # the first ad carrying it that was built in the window. This is the
    # date the Timeline column shows: an asset that ran in March and was
    # put back up this week should read this week, because this week is
    # what the window is asking about. `ads_in_window > 0` gates every
    # row, so the filter can never be empty.
    "         min(m.ad_created_date) FILTER (WHERE m.ad_created_date"
    "                                 BETWEEN :from_date AND :to_date)    AS launched_in_window,"
    "         max(m.ad_created_date)                                      AS last_ad_date,"
    "         min(m.account_name)                                         AS account_name,"
    "         bool_or(m.name_conflict)                                    AS name_conflict,"
    "         sum(COALESCE(w.spend, 0))                                   AS spend,"
    "         sum(COALESCE(w.impressions, 0))                             AS impressions,"
    # Denominator for the four video-engagement metrics above, which are
    # still LIFETIME. They must be divided by this and never by the
    # windowed impressions beside it -- the two are ~8x apart over 30
    # days, which rendered a 90% hook rate where the truth was 9.1%.
    "         sum(m.impressions)                                          AS impressions_lifetime,"
    "         sum(COALESCE(w.purchases, 0))                               AS purchases,"
    "         sum(COALESCE(w.conv_value, 0))                              AS conv_value,"
    "         sum(COALESCE(w.ncp_count, 0))                               AS ncp_count,"
    "         sum(COALESCE(w.ftewv_count, 0))                             AS ftewv_count,"
    # LIFETIME. insights_daily_by_ad.clicks is only populated on 3,193 of
    # 168,539 rows in a 30-day window, so windowing this drove ctr_pct to
    # zero. Everything derived from clicks therefore stays lifetime, and
    # spend_lifetime / purchases_lifetime exist so those ratios divide
    # like-for-like instead of mixing a windowed numerator with a
    # lifetime denominator.
    "         sum(COALESCE(w.all_clicks, 0))                              AS link_clicks,"
    "         sum(m.spend)                                                AS spend_lifetime,"
    "         sum(m.purchases)                                            AS purchases_lifetime,"
    # The verdict of this asset's MOST RECENT ad, not the best one it
    # ever reached.
    #
    # It used to be min() over a rank, i.e. the strongest result any ad
    # ever produced -- an asset that was a Winner once in March and
    # Discarded in every test since still read "Winner". That is a claim
    # about its history, and the column sits beside windowed spend and
    # a new/retest bucket that are both about now.
    #
    # Ordered by the ad's creation date, tie-broken on ad_id so the pick
    # is stable across rebuilds rather than whichever row the planner
    # happened to emit first. Capped at :to_date so looking at a past
    # window cannot surface a verdict from an ad built after it --
    # `ads_in_window > 0` guarantees at least one ad survives the
    # filter, so this is never empty.
    "         (array_agg(m.category ORDER BY m.ad_created_date DESC NULLS LAST,"
    "                                        m.ad_id DESC)"
    "            FILTER (WHERE m.ad_created_date <= :to_date))[1]          AS latest_category,"
    "         max(m.ad_name)                                              AS sample_ad_name,"
    "         sum(m.thruplays)                                            AS thruplays,"
    "         sum(COALESCE(w.three_sec_plays, 0))                         AS three_sec_plays,"
    "         sum(m.outbound_clicks)                                      AS outbound_clicks,"
    "         sum(m.post_engagements)                                     AS post_engagements,"
    # Keep both outbound links tied to one real ad. Lifetime spend matches
    # the metrics shown for this asset; ad_id breaks equal-spend ties.
    "         (array_agg(m.ad_id ORDER BY COALESCE(w.spend, 0) DESC NULLS LAST,"
    "                                    m.spend DESC NULLS LAST, m.ad_id))[1]"
    "                                                                     AS preview_ad_id,"
    # Everything Ads Analyse reads, rolled up to the asset. The ad-grain
    # tables are joined here rather than copied into ad_asset_map so the
    # two sections cannot drift: an asset column is the SUM of the same
    # expression the ad column shows.
    "         COUNT(DISTINCT aps.campaign_id)                             AS campaigns,"
    "         COUNT(DISTINCT aps.adset_id)                                AS adsets,"
    "         bool_or(aps.ad_effective_status = 'ACTIVE')                 AS any_active,"
    "         bool_or(COALESCE(aps.f1_pass, false))                       AS f1_pass,"
    "         bool_or(COALESCE(aps.f2_pass, false))                       AS f2_pass,"
    "         bool_or(COALESCE(aps.f3_pass, false))                       AS f3_pass,"
    "         bool_or(COALESCE(aps.f4_pass, false))                       AS f4_pass,"
    "         sum(COALESCE(ws.shopify_orders, 0))                         AS shopify_orders,"
    "         sum(COALESCE(ws.shopify_revenue, 0))                        AS shopify_revenue,"
    # Reach does NOT add up -- one person reached by three ads of the
    # same asset is one person, and Meta gives no asset-level dedupe. The
    # sum is an UPPER BOUND and the column says so.
    "         sum(COALESCE(w.reach, 0))                                   AS reach_upper,"
    "         sum(COALESCE(w.atc_count, 0))                               AS atc_count,"
    "         sum(COALESCE(w.ci_count, 0))                                AS ci_count,"
    "         sum(COALESCE(al.engagement_count, 0))                       AS engagement_count,"
    "         min(aps.campaign_name)                                      AS sample_campaign_name"
    "    FROM scoped_ads m"
    "    LEFT JOIN win w ON w.ad_id = m.ad_id"
    "    LEFT JOIN public.ad_performance_summary aps ON aps.ad_id = m.ad_id"
    "    LEFT JOIN public.ad_lifecycle al ON al.ad_id = m.ad_id"
    "    LEFT JOIN winshop ws ON ws.ad_id = m.ad_id"
    "   GROUP BY m.asset_id, m.media"
    ") "
)

#: Everything downstream reads this shape, so the row query, the count
#: and the totals cannot describe different populations.
_CT_BASE = (
    "FROM agg a LEFT JOIN asset_dates d ON d.asset_id = a.asset_id "
    "WHERE a.ads_in_window > 0"
)

#: The asset's verdict: the category of its most recent ad. See the agg
#: for why this is no longer the best verdict it ever reached.
_CT_CATEGORY = "COALESCE(a.latest_category, 'Discarded')"

#: An asset is NEW in this window when the window contains its FIRST
#: ever test -- its earliest non-copy ad went live inside it.
#:
#: This used to read `d.asset_created BETWEEN :from_date AND :to_date`,
#: the asset's production date in its register. Those are different
#: questions, and the gap between them broke the section:
#:
#:   * A creative produced on the 15th and first launched on the 20th
#:     reads as a RETEST on any window starting after the 15th, and is
#:     then labelled historical_discarded -- "has had its chances and
#:     never drew an audience" -- on its very first run. GAD-Sep-1589
#:     is exactly this.
#:   * Measured 2026-09-23 on a trailing 7 days: of 228 assets tested,
#:     the register rule called ZERO of them new. Production always
#:     precedes launch, so a short window can only ever exclude it.
#:   * 314 of 2,723 mapped assets have no usable register date at all
#:     (184 no row, 130 a NULL date) and so could never be new whatever
#:     the window.
#:
#: The copy rule the register was protecting is kept, and kept where it
#: belongs: `first_original_ad_date` ignores ads whose name carries
#: "copy", so a creative first tested in March and duplicated in
#: September still dates to March and is still a retest. An asset whose
#: only ads are copies has no original ad date and is never new.
_CT_IS_NEW = (
    "(a.first_original_ad_date BETWEEN :from_date AND :to_date)"
)

#: The bar a creative has to clear to count as genuinely tested. An asset
#: that has been put back in the air across several ads and STILL cannot
#: reach this many impressions has been answered -- repeatedly.
_CT_IMPRESSION_FLOOR = 50_000

#: Which of the three buckets an asset belongs to.
#:
#: Everything that is not new is a RETEST, and retests split on lifetime
#: impressions summed across every ad that ever carried the asset --
#: deliberately lifetime, not the selected window. The question being
#: asked is "has this creative ever been given a fair run?", and a window
#: cannot answer that: an asset retested four times across a year would
#: look untested in any single month.
#:
#: historical_discarded -- retested and still under the floor. It has had
#:   its chances and never drew an audience.
#: refresh_discarded    -- retested and over the floor. It cleared the
#:   bare minimum, so its numbers mean something.
_CT_KIND = (
    f"CASE WHEN COALESCE({_CT_IS_NEW}, false) THEN 'new' "
    f"     WHEN COALESCE(a.impressions_lifetime, 0) >= {_CT_IMPRESSION_FLOOR} "
    f"     THEN 'refresh_discarded' ELSE 'historical_discarded' END"
)


def _ct_http_url(column: str) -> str:
    """Normalize a recorded HTTP(S) URL from a fixed SQL column expression."""
    return (
        f"CASE WHEN btrim({column}) ~* '^https?://[^[:space:]]+$' "
        f"THEN btrim({column}) END"
    )


# Both the asset summary and per-ad drill-down use these source priorities.
# Never replace a missing ad link with the original asset or a generic website.
_CT_AD_PREVIEW_URL = (
    "COALESCE("
    + _ct_http_url("at.instagram_permalink") + ", "
    + _ct_http_url("at.fb_permalink") + ", "
    "CASE WHEN btrim(am.effective_object_story_id) ~ '^[0-9]+_[0-9]+$' "
    "THEN 'https://www.facebook.com/' "
    "|| split_part(btrim(am.effective_object_story_id), '_', 1) "
    "|| '/posts/' || split_part(btrim(am.effective_object_story_id), '_', 2) END)"
)
_CT_DESTINATION_URL = (
    "COALESCE(" + _ct_http_url("at.destination_url") + ", "
    + _ct_http_url("am.landing_page_url") + ")"
)


class CreativeTestingRow(BaseModel):
    """One ASSET, counted once, with its performance rolled up across
    every ad that named it."""
    asset_id: str
    media: str | None
    asset_created: date | None
    #: Original asset/post link from its register; null when unavailable.
    preview_url: str | None = None
    #: Register thumbnail when available; loading the preview stays opt-in.
    thumbnail_url: str | None = None
    #: Social post preview and website destination for the same highest-spend ad.
    ad_preview_url: str | None = None
    destination_url: str | None = None
    preview_ad_id: str | None = None
    #: Best verdict any ad of this asset reached.
    category: str | None
    #: One of the asset's ad names -- the client derives Product Focus
    #: (CLP/CTP/VRP/PDP prefix) from it, same as CTD's strip.
    sample_ad_name: str | None
    #: "new", "historical_discarded" or "refresh_discarded" -- see _CT_KIND.
    kind: str
    #: Times this asset was reused beyond its first outing. 0 = new.
    iteration_count: int
    ads: int
    copy_ads: int
    ads_in_window: int
    first_ad_date: date | None
    #: Earliest ad for this asset whose name does NOT carry "copy" --
    #: when it was genuinely first put in the air. Decides new vs
    #: retest (see _CT_IS_NEW), and stands in for the production date
    #: on the 314 assets whose register has none.
    first_original_ad_date: date | None = None
    #: First ad carrying this asset that was CREATED inside the selected
    #: window -- when it launched on Meta for this date range. Distinct
    #: from first_ad_date, which is its first launch ever.
    launched_in_window: date | None = None
    last_ad_date: date | None
    account_name: str | None
    #: The asset's id appears in an ad that also names another asset.
    name_conflict: bool | None
    spend: float | None
    impressions: float | None
    purchases: float | None
    conv_value: float | None
    ncp_count: float | None
    ftewv_count: float | None
    roas: float | None
    cost_per_ncp: float | None
    cost_per_ftewv: float | None
    ctr_pct: float | None

    # --- inspector columns, asset grain -------------------------------
    # Every ratio here is recomputed from the SUMS, never averaged across
    # the per-ad ratios -- a 3-impression ad must not weigh the same as a
    # 3-million-impression one.
    #: LIFETIME, with spend_lifetime / purchases_lifetime beside it so
    #: the click-derived ratios divide like-for-like. The daily table's
    #: `clicks` is too sparsely populated to window (3,193 non-zero rows
    #: of 168,539 over 30 days), which is why these are not windowed.
    link_clicks: float | None = None
    spend_lifetime: float | None = None
    purchases_lifetime: float | None = None
    #: How many distinct campaigns / ad sets the asset has run across. An
    #: asset has no single campaign or ad set, which is why Ads Analyse's
    #: campaign_id and adset_id columns have no counterpart here.
    campaigns: int | None = None
    adsets: int | None = None
    any_active: bool | None = None
    f1_pass: bool | None = None
    f2_pass: bool | None = None
    f3_pass: bool | None = None
    f4_pass: bool | None = None
    sample_campaign_name: str | None = None
    #: UPPER BOUND. Reach does not add up across ads -- one person reached
    #: by three ads of the same asset is one person, and Meta exposes no
    #: asset-level de-duplication. frequency_upper and pct_reach_ftewv
    #: inherit the same caveat, and the column headers say so.
    reach_upper: float | None = None
    frequency_upper: float | None = None
    pct_reach_ftewv: float | None = None
    atc_count: float | None = None
    ci_count: float | None = None
    engagement_count: float | None = None
    shopify_orders: float | None = None
    shopify_revenue: float | None = None
    shopify_roas: float | None = None
    cost_per_shopify_order: float | None = None
    meta_shop_diff_pct: float | None = None
    thruplays: float | None = None
    three_sec_plays: float | None = None
    outbound_clicks: float | None = None
    post_engagements: float | None = None
    impressions_lifetime: float | None = None
    cost_per_1000: float | None = None
    cpc_link: float | None = None
    atc_lc_pct: float | None = None
    ci_atc_pct: float | None = None
    checkout_compl_pct: float | None = None
    cr_lc_pct: float | None = None
    profit_efficiency: float | None = None
    contrib_margin_pct: float | None = None


class CreativeTestingTotals(BaseModel):
    assets: int
    new_creatives: int
    #: Retested and still under _CT_IMPRESSION_FLOOR lifetime impressions
    #: across every ad that ever carried the asset -- put back in the air
    #: repeatedly and never given, or never able to draw, an audience.
    historical_discarded: int
    #: Retested and over the floor: it cleared the bare minimum, so its
    #: performance figures actually mean something.
    refresh_discarded: int
    #: Spend and the outcome metrics below are scoped to the selected
    #: window, so they reconcile with what Meta charged over those dates.
    spend: float
    impressions: float
    purchases: float
    conv_value: float
    ncp_count: float
    ftewv_count: float
    #: Blended (sum/sum), not a mean of per-asset ratios -- these sit
    #: beside the spend and revenue tiles and have to divide out to them.
    roas: float | None
    cost_per_ncp: float | None
    cost_per_ftewv: float | None
    #: Overview-Performance strip. Blended (sum/sum) so every tile
    #: divides out to the impressions printed beside it.
    #:
    #: Windowed like everything else. They could not be until
    #: 2026-09-17: the daily insights fetch never requested
    #: video_thruplay_watched_actions, outbound_clicks or
    #: inline_post_engagement, so the daily rows carried none of them and
    #: the flatten wrote zeros -- 3,010 rows with thruplays against
    #: 21,947 with spend over a 30-day window. Adding those three fields
    #: and re-fetching is what made these scopeable.
    thruplays: float
    three_sec_plays: float
    outbound_clicks: float
    post_engagements: float
    impressions_lifetime: float


class CreativeTestingResponse(BaseModel):
    rows: list[CreativeTestingRow]
    total: int
    totals: CreativeTestingTotals
    #: Per-category asset counts under the same filters as `rows` minus
    #: `category` itself, so the Winner/P0/P1/P2 tiles keep their real
    #: sizes while one of them is selected.
    category_counts: dict[str, int]
    #: {"new": n, "historical_discarded": n, "refresh_discarded": n} under
    #: the same filters as `rows` minus `kind` itself, so every tab shows
    #: its true size whichever one is open.
    kind_counts: dict[str, int]
    #: Assets with a link whose id never appears in an ad name, by media.
    #: That is not the same as never having run -- see _CT_UNMATCHED_SQL. NOT
    #: windowed -- see _CT_UNMATCHED_SQL.
    unmatched_counts: dict[str, int] = {}
    #: Everything Meta spent in the window (in the one account, when an
    #: account is asked for), matched to a creative or not. What the
    #: section's own spend is a share of.
    meta_total_spend: float = 0.0
    #: The part of that spend on ads the ad map ties to any registered
    #: creative, whether or not the creative is in this section.
    meta_matched_spend: float = 0.0


#: Fields the Creative Testing multi-filter can match on. Asset grain,
#: so there is no ad_id or adset_id here -- an asset spans many of both.
#: `category` and `kind` are the computed expressions, not columns, so a
#: rule reads what the table actually shows.
_CT_MF_FIELDS: dict[str, str] = {
    "asset_id": "a.asset_id",
    "ad_name": "a.sample_ad_name",
    "campaign_name": "a.sample_campaign_name",
    "media": "a.media",
    "account_name": "a.account_name",
    "category": _CT_CATEGORY,
    "kind": _CT_KIND,
    # ::text because the rule language is all string operators --
    # equals / starts_with / contains -- and has no >= for a date. As
    # ISO text, "starts_with 2026-09" reads as "launched in September",
    # which is the question this field is actually asked.
    "launched_in_window": "a.launched_in_window::text",
}

_CT_SORT_COLUMNS: dict[str, str] = {
    "spend": "a.spend",
    "impressions": "a.impressions",
    "purchases": "a.purchases",
    "roas": "CASE WHEN a.spend > 0 THEN a.conv_value / a.spend END",
    "cost_per_ncp": "CASE WHEN a.ncp_count > 0 THEN a.spend / a.ncp_count END",
    "cost_per_ftewv": "CASE WHEN a.ftewv_count > 0 THEN a.spend / a.ftewv_count END",
    "asset_created": "d.asset_created",
    "launched_in_window": "a.launched_in_window",
    "last_ad_date": "a.last_ad_date",
    "ads": "a.ads",
}


@router.get("/creative-testing", response_model=CreativeTestingResponse)
@cached_analytics(until_nightly=True)
async def get_creative_testing(
    session: SessionDep,
    from_date: date = Query(..., description="Window start (required)."),
    to_date: date = Query(..., description="Window end (required)."),
    kind: Literal[
        "new", "historical_discarded", "refresh_discarded", "iteration",
    ] | None = Query(
        default=None,
        description="Filter to one bucket. Omit for all. `iteration` is the "
                    "pre-split name and still means every retest, i.e. both "
                    "discarded buckets. Does not affect `kind_counts`.",
    ),
    media: Literal["video", "graphic", "influencer"] | None = Query(default=None),
    category: str | None = Query(
        default=None,
        description="Filter to one verdict bucket (Winner / P0 analysis / ...). "
                    "Does not affect `category_counts`.",
    ),
    account_name: str | None = Query(default=None),
    search: str | None = Query(default=None, description="Substring of asset_id."),
    multi_filter: str | None = Query(
        default=None,
        description='JSON {"join": "and|or|nand|nor", "rules": [{"field", "op", '
                    '"value"}]}. Same rule language as Ads Analyse, at asset '
                    "grain -- see _CT_MF_FIELDS for the fields it accepts.",
    ),
    sort: Literal[
        "spend", "impressions", "purchases", "roas",
        "cost_per_ncp", "cost_per_ftewv", "asset_created", "launched_in_window",
        "last_ad_date", "ads",
    ] = Query(default="spend"),
    # Cap is high on purpose. The funnel, the Product-Focus and the
    # Creative-Focus strips are all derived client-side from the row set
    # (verbatim ports of CTD's detectCtype / detectProductFocus), so the
    # client pulls every asset in the window once and paginates the
    # table locally. Worst case today is 1,219 assets over lifetime.
    limit: int = Query(default=2000, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
) -> CreativeTestingResponse:
    """Uniquely-tested creative assets in a window, split New vs Iteration.

    Grain is the asset, so an asset running in six ads is one row, not
    six. See the block comment above _CT_ASSET_DATES for why New vs
    Iteration is decided by the asset register's creation date rather
    than by any ad date.
    """
    params: dict[str, object] = {"from_date": from_date, "to_date": to_date}
    where: list[str] = []
    if media:
        where.append("a.media = :media")
        params["media"] = media
    if account_name:
        where.append("a.account_name = :account_name")
        params["account_name"] = account_name
    if search:
        where.append("a.asset_id ILIKE :search")
        params["search"] = f"%{search}%"
    if multi_filter:
        try:
            parsed = _json.loads(multi_filter)
            clause = _multi_filter_sql(
                parsed.get("rules") or [], str(parsed.get("join", "and")),
                params, _CT_MF_FIELDS,
            )
        except (ValueError, TypeError, AttributeError):
            # Malformed JSON is the client's bug. Serving a silently
            # unfiltered table that looks correct is the worse failure.
            raise HTTPException(status_code=400, detail="multi_filter is not valid JSON")
        if clause:
            where.append(clause)

    base_where = (" AND " + " AND ".join(where)) if where else ""
    # category rides with kind_where, not base_where -- the tiles must
    # keep showing every bucket while one of them is selected.
    cat_where = ""
    if category:
        cat_where = f" AND {_CT_CATEGORY} = :category"
        params["category"] = category
    kind_where = ""
    if kind in ("new", "historical_discarded", "refresh_discarded"):
        kind_where = f" AND {_CT_KIND} = '{kind}'"
    elif kind == "iteration":
        # The old two-way name, kept so a saved link or bookmark from
        # before the split still resolves to the same set of assets.
        kind_where = f" AND {_CT_KIND} <> 'new'"

    select_cols = (
        "a.asset_id, a.media, d.asset_created, d.preview_url, d.thumbnail_url, "
        "a.preview_ad_id, "
        f"{_CT_CATEGORY} AS category, a.sample_ad_name, "
        f"{_CT_KIND} AS kind, "
        "GREATEST(a.ads - 1, 0) AS iteration_count, "
        "a.ads, a.copy_ads, a.ads_in_window, a.first_ad_date, a.first_original_ad_date, "
        "a.launched_in_window, a.last_ad_date, "
        "a.account_name, a.name_conflict, "
        "a.spend, a.impressions, a.purchases, a.conv_value, a.ncp_count, a.ftewv_count, "
        "CASE WHEN a.spend > 0 THEN a.conv_value / a.spend END AS roas, "
        "CASE WHEN a.ncp_count > 0 THEN a.spend / a.ncp_count END AS cost_per_ncp, "
        "CASE WHEN a.ftewv_count > 0 THEN a.spend / a.ftewv_count END AS cost_per_ftewv, "
        "CASE WHEN a.impressions > 0 "
        "     THEN a.link_clicks::numeric / a.impressions * 100 END AS ctr_pct, "
        # --- inspector columns, asset grain -------------------------
        # Every ratio is recomputed from the SUMS, never averaged from
        # the per-ad ratios: a 3-impression ad would otherwise weigh the
        # same as a 3-million-impression one.
        "a.link_clicks, a.campaigns, a.adsets, a.any_active, "
        "a.f1_pass, a.f2_pass, a.f3_pass, a.f4_pass, "
        "a.sample_campaign_name, a.reach_upper, a.atc_count, a.ci_count, "
        "a.engagement_count, a.shopify_orders, a.shopify_revenue, "
        "a.thruplays, a.three_sec_plays, a.outbound_clicks, a.post_engagements, "
        "a.impressions_lifetime, "
        "CASE WHEN a.impressions > 0 THEN a.spend / a.impressions * 1000 END AS cost_per_1000, "
        "CASE WHEN a.link_clicks > 0 THEN a.spend / a.link_clicks END AS cpc_link, "
        "CASE WHEN a.link_clicks > 0 THEN a.atc_count::numeric / a.link_clicks * 100 END AS atc_lc_pct, "
        "CASE WHEN a.atc_count > 0 THEN a.ci_count::numeric / a.atc_count * 100 END AS ci_atc_pct, "
        "CASE WHEN a.ci_count > 0 "
        "     THEN a.purchases::numeric / a.ci_count * 100 END AS checkout_compl_pct, "
        "CASE WHEN a.link_clicks > 0 "
        "     THEN a.purchases::numeric / a.link_clicks * 100 END AS cr_lc_pct, "
        "CASE WHEN a.reach_upper > 0 "
        "     THEN a.impressions::numeric / a.reach_upper END AS frequency_upper, "
        "CASE WHEN a.reach_upper > 0 THEN a.ftewv_count::numeric / a.reach_upper * 100 END AS pct_reach_ftewv, "
        "CASE WHEN a.spend > 0 "
        "     THEN a.shopify_revenue / a.spend END AS shopify_roas, "
        "CASE WHEN a.shopify_orders > 0 "
        "     THEN a.spend / a.shopify_orders END AS cost_per_shopify_order, "
        "CASE WHEN a.conv_value > 0 "
        "     THEN (a.shopify_revenue - a.conv_value) / a.conv_value * 100 END AS meta_shop_diff_pct, "
        "a.spend_lifetime, a.purchases_lifetime, "
        "(a.conv_value - a.spend) AS profit_efficiency, "
        "CASE WHEN a.conv_value > 0 "
        "     THEN (a.conv_value - a.spend) / a.conv_value * 100 END AS contrib_margin_pct"
    )

    # Aggregate the ad/asset relation once for the entire response. Each
    # panel retains its original filter scope, but reads this shared result.
    totals_sql = (
            "SELECT COUNT(*) AS assets, "
            # All three read off the one _CT_KIND expression, so they
            # partition the asset count by construction. The previous
            # pair did not: _CT_IS_NEW is NULL for an asset with no
            # recorded creation date and `NOT NULL` is NULL, so 18 assets
            # landed in neither tile and 148 + 308 came to 456 against a
            # real 474. A single CASE cannot lose a row that way.
            f"COUNT(*) FILTER (WHERE {_CT_KIND} = 'new') AS new_creatives, "
            f"COUNT(*) FILTER (WHERE {_CT_KIND} = 'historical_discarded') "
            f"    AS historical_discarded, "
            f"COUNT(*) FILTER (WHERE {_CT_KIND} = 'refresh_discarded') "
            f"    AS refresh_discarded, "
            "COALESCE(SUM(a.spend),0) AS spend, COALESCE(SUM(a.impressions),0) AS impressions, "
            "COALESCE(SUM(a.purchases),0) AS purchases, COALESCE(SUM(a.conv_value),0) AS conv_value, "
            "COALESCE(SUM(a.ncp_count),0) AS ncp_count, COALESCE(SUM(a.ftewv_count),0) AS ftewv_count, "
            "CASE WHEN SUM(a.spend) > 0 THEN SUM(a.conv_value)/SUM(a.spend) END AS roas, "
            "CASE WHEN SUM(a.ncp_count) > 0 THEN SUM(a.spend)/SUM(a.ncp_count) END AS cost_per_ncp, "
            "CASE WHEN SUM(a.ftewv_count) > 0 THEN SUM(a.spend)/SUM(a.ftewv_count) END AS cost_per_ftewv, "
            "COALESCE(SUM(a.impressions_lifetime),0) AS impressions_lifetime, "
            "COALESCE(SUM(a.thruplays),0) AS thruplays, "
            "COALESCE(SUM(a.three_sec_plays),0) AS three_sec_plays, "
            "COALESCE(SUM(a.outbound_clicks),0) AS outbound_clicks, "
            "COALESCE(SUM(a.post_engagements),0) AS post_engagements "
            f"{_CT_BASE}{base_where}{kind_where}{cat_where}"
    )
    aggregate_sql = _CT_AGG.replace("agg AS (", "agg AS MATERIALIZED (")
    sql = (
        aggregate_sql + " SELECT "
        "COALESCE((SELECT jsonb_agg(to_jsonb(page) || jsonb_build_object("
        f"'ad_preview_url', {_CT_AD_PREVIEW_URL}, "
        f"'destination_url', {_CT_DESTINATION_URL}) "
        f"ORDER BY page.{sort} DESC NULLS LAST, page.asset_id) FROM ("
        f"SELECT {select_cols} {_CT_BASE}{base_where}{kind_where}{cat_where} "
        f"ORDER BY {_CT_SORT_COLUMNS[sort]} DESC NULLS LAST, a.asset_id "
        # Resolve links only after pagination, using unique ad_id lookups.
        # These joins cannot multiply the ad/asset aggregate or its totals.
        "LIMIT :limit OFFSET :offset) page "
        "LEFT JOIN public.ad_thumbnails at ON at.ad_id = page.preview_ad_id "
        "LEFT JOIN public.ad_media am ON am.ad_id = page.preview_ad_id"
        "), '[]'::jsonb) AS rows, "
        "COALESCE((SELECT jsonb_object_agg(k, n) FROM ("
        f"SELECT {_CT_KIND} AS k, "
        f"COUNT(*) AS n {_CT_BASE}{base_where} GROUP BY 1"
        ") kinds), '{}'::jsonb) AS kind_counts, "
        "COALESCE((SELECT jsonb_object_agg(c, n) FROM ("
        f"SELECT {_CT_CATEGORY} AS c, COUNT(*) AS n "
        f"{_CT_BASE}{base_where}{kind_where} GROUP BY 1"
        ") categories), '{}'::jsonb) AS category_counts, "
        f"(SELECT to_jsonb(t) FROM ({totals_sql}) t) AS totals, "
        f"(SELECT to_jsonb(u) FROM ({_CT_UNMATCHED_SQL}) u) AS unmatched_counts, "
        # Same statement on purpose: one round trip, one snapshot.
        # Wrapped like every other panel: (SELECT .. FROM (subquery) x).
        "(SELECT COALESCE(SUM(m.spend), 0) FROM ("
        "SELECT i.spend FROM public.insights_daily_by_ad i "
        "WHERE i.day BETWEEN :from_date AND :to_date"
        + (" AND EXISTS (SELECT 1 FROM public.ad_performance_summary s "
           "WHERE s.ad_id = i.ad_id AND s.account_name = :account_name)"
           if account_name else "")
        + ") m) AS meta_total_spend, "
        "(SELECT COALESCE(SUM(m.spend), 0) FROM ("
        "SELECT i.spend FROM public.insights_daily_by_ad i "
        "WHERE i.day BETWEEN :from_date AND :to_date "
        "AND EXISTS (SELECT 1 FROM public.ad_asset_map am WHERE am.ad_id = i.ad_id)"
        + (" AND EXISTS (SELECT 1 FROM public.ad_performance_summary s "
           "WHERE s.ad_id = i.ad_id AND s.account_name = :account_name)"
           if account_name else "")
        + ") m) AS meta_matched_spend"
    )
    result = (await session.execute(
        text(sql), {**params, "limit": limit, "offset": offset},
    )).mappings().one()
    # Raw SQL JSONB can be decoded by the driver or returned as text.
    import json
    values = {k: json.loads(v) if isinstance(v, str) else v for k, v in result.items()}
    totals = CreativeTestingTotals(**values["totals"])
    return CreativeTestingResponse(
        # .get for the same reason as unmatched_counts below.
        meta_total_spend=float(values.get("meta_total_spend") or 0),
        meta_matched_spend=float(values.get("meta_matched_spend") or 0),
        rows=values["rows"], total=totals.assets, totals=totals,
        category_counts=values["category_counts"],
        # Seeded so a bucket with no assets still renders its tab at zero
        # rather than vanishing from the strip.
        kind_counts={
            "new": 0, "historical_discarded": 0, "refresh_discarded": 0,
            **values["kind_counts"],
        },
        # .get, not [...]: the endpoint is exercised with a mocked row in
        # tests, and a missing key here should not turn three optional
        # counts into a 500.
        unmatched_counts=values.get("unmatched_counts") or {},
    )


# Creatives that have never been matched to an ad, windowed the way the
# tiles beside them are.
#
# SAME rule /untested and CPIS use: a link exists, and ad_asset_map holds
# no row for the asset's id. Repeating that rule rather than inventing a
# second -- a "not matched" tile disagreeing with the Untested Assets tab
# it sits one click from would be worse than no tile.
#
# WHAT THE RULE ACTUALLY PROVES. ad_asset_map ties an asset to an ad if
# and only if the asset's own identifier appears inside that ad's NAME
# (see scripts/refresh_ad_asset_map.py). So a row here means the id was
# never written into any ad name -- NOT that the creative never ran. An
# ad built from this creative but named without its id is invisible to
# every figure in this section and counts as unmatched. The number is
# therefore a backlog and a naming-hygiene signal mixed together, and
# nothing in the data separates them.
#
# TWO numbers per media, because they answer different questions:
#
#   in_window   made inside the picked dates and still not tested. This
#               is what pairs with the tiles beside it. An asset no ad
#               has ever carried has no ad date, so the date it was MADE
#               is the only one it has -- which is a different basis
#               from "New creatives", where _CT_IS_NEW windows on
#               first_original_ad_date, the day it first went live.
#               Made-and-not-tested against first-tested is the honest
#               pairing: both count this window's creative output, split
#               on whether it reached the air.
#
#   backlog     every untested asset regardless of age. The queue the
#               team is actually working through, and much larger -- it
#               carries assets made long before this window that never
#               went live.
_CT_UNMATCHED_SQL = """
WITH reg AS (
  SELECT car.asset_id AS id, car.date_of_production AS made, 'video' AS media
    FROM public.content_asset_register car
   WHERE btrim(COALESCE(car.link_to_asset, '')) <> ''
  UNION ALL
  SELECT cgr.requisition_id, cgr.asset_date, 'graphic'
    FROM public.content_graphic_register cgr
   WHERE btrim(COALESCE(cgr.link_1, cgr.link_2, cgr.link_3,
                        cgr.creative, '')) <> ''
  UNION ALL
  SELECT cip.post_id, cip.post_date, 'influencer'
    FROM public.content_influencer_posts cip
   WHERE btrim(COALESCE(cip.post_link, '')) <> '' AND cip.post_id IS NOT NULL
),
untested AS (
  SELECT media, made FROM reg
   WHERE NOT EXISTS (SELECT 1 FROM public.ad_asset_map m WHERE m.asset_id = reg.id)
)
SELECT
  COUNT(*) FILTER (WHERE media = 'video'
                     AND made BETWEEN :from_date AND :to_date)::int      AS video,
  COUNT(*) FILTER (WHERE media = 'graphic'
                     AND made BETWEEN :from_date AND :to_date)::int      AS graphic,
  COUNT(*) FILTER (WHERE media = 'influencer'
                     AND made BETWEEN :from_date AND :to_date)::int      AS influencer,
  COUNT(*)::int                                                          AS backlog
FROM untested
"""


class CreativeTestingAdRow(BaseModel):
    """One ad that named this asset, in launch order."""
    ad_id: str
    ad_name: str | None
    ad_status: str | None
    category: str | None
    ad_created_date: date | None
    ad_preview_url: str | None = None
    destination_url: str | None = None
    is_copy: bool
    #: 0 = the original outing, 1 = 1st iteration, 2 = 2nd, ...
    iteration_index: int
    spend: float | None
    impressions: float | None
    purchases: float | None
    conv_value: float | None
    ncp_count: float | None
    ftewv_count: float | None
    roas: float | None
    cost_per_ncp: float | None
    cost_per_ftewv: float | None
    ctr_pct: float | None
    f1_pass: bool | None
    f2_pass: bool | None
    f3_pass: bool | None
    f4_pass: bool | None


class CreativeTestingAdsResponse(BaseModel):
    asset_id: str
    media: str | None
    ads: list[CreativeTestingAdRow]


#: Per-ad drill-down for one asset. Joins ad_lifecycle for the handful
#: of fields the map does not denormalise (ad_status, F1-F4) -- a PK
#: lookup over ~10 rows, so the wide-table cost that made the asset-grain
#: rollup unusable does not apply here.
#:
#: iteration_index is launch order, so the UI can step through "how did
#: this creative do the 1st time, the 2nd time, ...". The original is 0.
_CT_ADS_SQL = (
    "SELECT m.ad_id, m.ad_name, al.ad_status, m.category, m.ad_created_date, "
    f"       {_CT_AD_PREVIEW_URL} AS ad_preview_url, "
    f"       {_CT_DESTINATION_URL} AS destination_url, "
    "       (m.ad_name ILIKE '%copy%') AS is_copy, "
    "       (row_number() OVER (ORDER BY m.ad_created_date NULLS LAST, m.ad_id) - 1)::int "
    "           AS iteration_index, "
    "       m.spend, m.impressions, m.purchases, m.conv_value, "
    "       m.ncp_count, m.ftewv_count, "
    "       CASE WHEN m.spend > 0 THEN m.conv_value / m.spend END AS roas, "
    "       CASE WHEN m.ncp_count > 0 THEN m.spend / m.ncp_count END AS cost_per_ncp, "
    "       CASE WHEN m.ftewv_count > 0 THEN m.spend / m.ftewv_count END AS cost_per_ftewv, "
    "       CASE WHEN m.impressions > 0 "
    "            THEN m.link_clicks::numeric / m.impressions * 100 END AS ctr_pct, "
    "       al.f1_pass, al.f2_pass, al.f3_pass, al.f4_pass "
    "FROM public.ad_asset_map m "
    "LEFT JOIN ad_lifecycle al ON al.ad_id = m.ad_id "
    "LEFT JOIN public.ad_thumbnails at ON at.ad_id = m.ad_id "
    "LEFT JOIN public.ad_media am ON am.ad_id = m.ad_id "
    "WHERE m.asset_id = :asset_id "
    "ORDER BY m.ad_created_date NULLS LAST, m.ad_id"
)


@router.get("/creative-testing/{asset_id}/ads", response_model=CreativeTestingAdsResponse)
@cached_analytics(until_nightly=True)
async def get_creative_testing_ads(
    session: SessionDep,
    asset_id: str,
) -> CreativeTestingAdsResponse:
    """Every ad that named this asset, oldest first.

    A "new" asset normally has one; an iterated one has several, and the
    client steps through them so a merchant can see how the same creative
    performed each time it was put back in market. Untested Assets reuses
    this read for its tested-asset popup: its matched_ads count uses the
    same asset_id predicate, with no date, status, or media restriction.
    """
    result = await session.execute(text(_CT_ADS_SQL), {"asset_id": asset_id})
    ads = [CreativeTestingAdRow(**dict(r._mapping)) for r in result]
    media_result = await session.execute(
        text("SELECT media FROM public.ad_asset_map WHERE asset_id = :asset_id LIMIT 1"),
        {"asset_id": asset_id},
    )
    return CreativeTestingAdsResponse(
        asset_id=asset_id, media=media_result.scalar(), ads=ads
    )


# ══════════════════════════════════════════════════════════════════════
# Ads Analyse -- adset / campaign rollup
# ══════════════════════════════════════════════════════════════════════
#
# The Ads Analyse "Ads / Ad Sets / Campaigns" toggle and the Group By
# dropdown were built disabled, labelled "needs backend adset/campaign
# rollup RPCs -- Phase 2". This is that.
#
# Source is adset_insights / campaign_insights, NOT a SUM() over
# ad_lifecycle, and that distinction is the whole point. Spend and
# impressions would roll up fine, but REACH would not: Meta dedupes a
# person per entity, so adding ad-level reach counts the same human once
# per ad they saw. CTD measured that overstatement at 30-75% and the
# legacy refresh_ae_table.py carries the same warning. These tables hold
# Meta's own deduplicated figure for the entity, which is the only
# correct source for reach and frequency at this grain.
#
# `ads` is still counted from ad_lifecycle -- that genuinely is a count,
# and it is the one thing the level tables cannot tell you.
#
# HONEST CAVEAT, same one ad_insights carries: these are one row per
# entity holding whatever window that entity was MOST RECENTLY FETCHED
# with, not a true all-time total. Measured 2026-09-15 the rows spanned
# date_start 2026-01-01 .. date_stop 2026-09-14, so two entities are not
# necessarily comparable over the same period. date_start/date_stop are
# returned per row so the UI can show what each figure actually covers.

_ROLLUP_CFG = {
    "campaign": ("campaign_insights", "campaign_id", "campaign_name"),
    "adset": ("adset_insights", "adset_id", "adset_name"),
}

#: Daily grain for the same entities, built by
#: scripts/refresh_insights_daily_by_entity.py.
#:
#: The caveat above is why these exist. `adset_insights` holds ONE
#: fetched window per entity -- ad set 120233707955260431 carried
#: 2026-09-07..09-21, fifteen days -- and the rollup put that beside
#: Shopify figures covering whatever range the user picked. That ad set
#: read 21.5L of conversion value against a true 3.07 Cr over Jan..Sep,
#: and "% Meta vs Shop" showed +923% when the honest answer was -29%.
#: Summing the daily grain over the requested window puts both sides of
#: every ratio on one period.
_ROLLUP_DAILY = {
    "campaign": ("insights_daily_by_campaign", "campaign_id"),
    "adset": ("insights_daily_by_adset", "adset_id"),
}

#: Rolling 3/7/14/28-day performance, anchored on the LAST DATE PRESENT
#: IN THE DATA rather than on today. Meta's daily insights land a day in
#: arrears, so anchoring on today would make every "3D" column cover two
#: real days and one empty one, and every entity would look like it had
#: just slowed down.
#:
#: Windows, exactly as specified:
#:     current   [last - (P-1), last]
#:     previous  [last - (2P-1), last - P]
#: The previous window is fetched only for the reach comparison.
#:
#: REACH PROXY is a deliberate SUM of daily reach and is NOT
#: de-duplicated -- that is the point of the name. It counts person-days,
#: so it is a directional volume signal, not a headcount; the Reach
#: column above it remains the de-duplicated figure. The two differ by
#: design and should not be reconciled.
_ROLLING_PERIODS = (3, 7, 14, 28)


def _rolling_metrics_sql(table: str, id_col: str) -> str:
    """Every rolling window in ONE pass over the daily table."""
    parts = []
    for p in _ROLLING_PERIODS:
        parts += [
            f"SUM(spend) FILTER (WHERE day > CAST(:last_date AS date) - {p}) AS d{p}_spend",
            f"SUM(reach) FILTER (WHERE day > CAST(:last_date AS date) - {p}) AS d{p}_reach_proxy",
            f"SUM(reach) FILTER (WHERE day > CAST(:last_date AS date) - {2 * p} "
            f"                     AND day <= CAST(:last_date AS date) - {p}) AS d{p}_reach_prev",
            f"SUM(ftewv_count) FILTER (WHERE day > CAST(:last_date AS date) - {p}) AS d{p}_ftewv",
        ]
    return (
        f"SELECT {id_col} AS entity_id, " + ", ".join(parts) +
        f" FROM public.{table} "
        f" WHERE day > CAST(:last_date AS date) - {2 * max(_ROLLING_PERIODS)} AND day <= CAST(:last_date AS date) "
        f" GROUP BY {id_col}"
    )


#: De-duplicated unique reach for each rolling window, and for the
#: equally long window before it.
#:
#: This is what `d{P}_reach_proxy` above could never be. The proxy sums
#: daily reach, so a person seen on three days counts three times.
#: Measured on the 28D window, campaign level, 2026-09-28:
#:
#:     fleet          39,100,399 people   vs  80,239,692 person-days  2.05x
#:     top campaign   10,523,710          vs  28,513,881             2.71x
#:     worst campaign                                                3.1x
#:
#: The multiple is not a constant, so the proxy is not even a rescalable
#: stand-in: it overstates the busiest entities most, which are the ones
#: these columns are read for. A delta between two such numbers is a
#: change in person-days, which is not a quantity anybody wants to read
#: next to spend.
#:
#: The figures here are Meta's own, fetched one /insights call per window
#: with an explicit time_range and no time_increment -- the shape
#: `getAdsetReach` uses in the Apps Script this dashboard replaced. The
#: fetcher stores a window as (epoch_date = since, as_of_date = until),
#: so the lookup is an equality match on the pair:
#:
#:     current   epoch = L - (P-1),  as_of = L
#:     previous  epoch = L - (2P-1), as_of = L - P
#:
#: which are exactly the two spans _rolling_metrics_sql filters for, so
#: the unique figure and the proxy beside it describe the same days.
#:
#: NULL when the window has not been fetched -- deliberately, so the
#: column goes blank rather than falling back to the proxy. A cell that
#: silently switches between de-duplicated people and person-days is
#: worse than an empty one. `scripts/fetch_reach_cumulative.py
#: --preset-windows` fetches every window this reads, for the anchors
#: `last_date` can take (today, or yesterday while Meta is a day behind).
def _rolling_unique_reach_sql(level_param: str = "reach_level") -> str:
    parts = []
    for p in _ROLLING_PERIODS:
        parts += [
            f"MAX(cumulative_reach) FILTER ("
            f"  WHERE epoch_date = CAST(:last_date AS date) - {p - 1} "
            f"    AND as_of_date = CAST(:last_date AS date)"
            f") AS d{p}_reach_unique",
            f"MAX(cumulative_reach) FILTER ("
            f"  WHERE epoch_date = CAST(:last_date AS date) - {2 * p - 1} "
            f"    AND as_of_date = CAST(:last_date AS date) - {p}"
            f") AS d{p}_reach_unique_prev",
        ]
    return (
        "SELECT entity_id, " + ", ".join(parts) +
        "  FROM public.ad_reach_cumulative "
        f" WHERE level = :{level_param} "
        # Bounded so this does not scan the whole cumulative history.
        # The longest span read is the 28D previous window, which opens
        # 2*28-1 days before last_date.
        f"   AND as_of_date <= CAST(:last_date AS date) "
        f"   AND as_of_date >= CAST(:last_date AS date) - {2 * max(_ROLLING_PERIODS)} "
        " GROUP BY entity_id"
    )


#: Creative-level scaling gates, from section 3 of the Meta Ads Audit &
#: Decision Framework ("Before Pausing: Check for Scalable Creatives").
#:
#: The document's core principle is that killing an ad set must not kill
#: the good creatives inside it, so a PAUSE verdict is only actionable
#: once you know what is worth lifting out first.
#:
#: All four must hold. Cost per FTEWV uses the SAME per-account limit
#: the ad-set rule uses (Rs15 Raho Saadaa, Rs12 Fourth) -- the document
#: writes a bare Rs15 in the creative table, which is the Raho figure it
#: sets out two sections earlier.
_CREATIVE_SCALE_ROAS = 2.0        # last-click ROAS
_CREATIVE_SCALE_NC_ROAS = 2.5     # new-customer ROAS
_CREATIVE_SCALE_CPNCP = 525.0     # cost per new customer purchase


def _scalable_creative_sql(level: str) -> str:
    """Ads inside each entity that qualify for scaling.

    Every figure is windowed on the SAME :from_date/:to_date as the rest
    of the row. Mixing a rolling creative window into a date-ranged row
    is the defect class this project keeps hitting, so the user's own
    date choice governs all four gates.

    New-customer revenue comes from shopify_sales.new_or_returning_customer,
    joined on the numeric tail of the attribution row's Shopify GID --
    shopify_order_attribution stores "gid://shopify/Order/123" while
    shopify_sales stores "123". Measured 2026-09-24: 99.9% of
    ad-attributed orders join.
    """
    parent = "al.adset_id" if level == "adset" else "al.campaign_id"
    bench = ("CASE LOWER(COALESCE(al.account_name, '')) "
             + " ".join(f"WHEN '{k}' THEN {v}" for k, v in _FTEWV_BENCHMARK.items())
             + f" ELSE {_FTEWV_BENCHMARK_DEFAULT} END")
    return (
        "SELECT entity_id, COUNT(*) AS scalable_creatives "
        "  FROM ( "
        f"   SELECT {parent} AS entity_id, al.ad_id, "
        "          SUM(i.spend)       AS spend, "
        "          SUM(i.ncp_count)   AS ncp, "
        "          SUM(i.ftewv_count) AS ftewv, "
        f"         MAX({bench})       AS bench, "
        "          MAX(lc.revenue)    AS revenue, "
        "          MAX(lc.new_revenue) AS new_revenue "
        "     FROM public.insights_daily_by_ad i "
        "     JOIN public.ad_lifecycle al ON al.ad_id = i.ad_id "
        "     LEFT JOIN ( "
        "          SELECT a.matched_ad_id AS ad_id, "
        "                 SUM(a.total_price) AS revenue, "
        "                 SUM(a.total_price) FILTER (WHERE ss.kind = 'New') AS new_revenue "
        "            FROM public.shopify_order_attribution a "
        # Scoped to the window. Unscoped, this DISTINCT scanned all
        # 400,481 rows of shopify_sales and spilled to temp files on
        # EVERY rollup request, no matter which dates were picked -- the
        # single largest node in the plan, inside the subquery that was
        # 57% of the query. The attribution rows it joins to are already
        # window-filtered, so only those orders' customer kind is needed.
        #
        # Verified on a 30-day window: 19,365 of 19,365 orders still
        # resolve. The one-day margin either side is insurance for an
        # order whose sales row lands on the far side of a day boundary;
        # extra rows here cannot change a result, because the join is on
        # order_id and the attribution set is already scoped.
        "            LEFT JOIN (SELECT DISTINCT order_id, new_or_returning_customer AS kind "
        "                         FROM public.shopify_sales "
        "                        WHERE day BETWEEN (CAST(:from_date AS date) - 1) "
        "                                      AND (CAST(:to_date AS date) + 1)) ss "
        "                   ON ss.order_id = split_part(a.order_id, '/', 5) "
        "           WHERE a.matched_ad_id IS NOT NULL "
        "             AND a.created_at >= (CAST(:from_date AS date)::timestamp "
        "                                   AT TIME ZONE 'Asia/Kolkata') "
        "             AND a.created_at <  ((CAST(:to_date AS date) + 1)::timestamp "
        "                                   AT TIME ZONE 'Asia/Kolkata') "
        "           GROUP BY a.matched_ad_id) lc ON lc.ad_id = al.ad_id "
        f"    WHERE {parent} IS NOT NULL "
        "      AND i.day BETWEEN :from_date AND :to_date "
        f"    GROUP BY {parent}, al.ad_id) x "
        " WHERE spend > 0 "
        f"   AND COALESCE(revenue, 0) / spend > {_CREATIVE_SCALE_ROAS} "
        f"   AND COALESCE(new_revenue, 0) / spend > {_CREATIVE_SCALE_NC_ROAS} "
        f"   AND ncp > 0 AND spend / ncp < {_CREATIVE_SCALE_CPNCP} "
        "    AND ftewv > 0 AND spend / ftewv < bench "
        " GROUP BY entity_id"
    )


def _ncp_rollup_sql(level: str) -> str:
    """Windowed new-customer purchases per ad set / campaign.

    Meta reports NCP at AD grain only -- neither insights_daily_by_adset
    nor insights_daily_by_campaign carries the column -- so it is summed
    from insights_daily_by_ad and attributed to the ad's parent through
    ad_lifecycle. Every ad belongs to exactly one ad set and one
    campaign, so nothing is double counted.

    Windowed on the same :from_date/:to_date as the spend beside it, so
    cost per NCP divides two figures from one period.
    """
    parent = "al.adset_id" if level == "adset" else "al.campaign_id"
    return (
        f"SELECT {parent} AS entity_id, SUM(i.ncp_count) AS ncp_count "
        "  FROM public.insights_daily_by_ad i "
        "  JOIN public.ad_lifecycle al ON al.ad_id = i.ad_id "
        f" WHERE {parent} IS NOT NULL "
        "   AND i.day BETWEEN :from_date AND :to_date "
        f" GROUP BY {parent}"
    )


def _customer_mix_sql(level: str) -> str:
    """New vs repeat customers, and the sales from each, per entity.

    An order is a NEW-customer order when it is that customer's first
    ever, judged from the whole order history by
    scripts/refresh_order_customer_type.py -- not from the window. A
    customer who first bought in March and bought again in September is
    a repeat customer on the September order, even though a 30-day view
    sees only one of them.

    Mapping matches _rolling_lc_sql exactly -- utm_term for ad sets,
    matched_campaign_id for campaigns -- so these columns and LC Revenue
    can never disagree about which orders belong to the entity. That is
    deliberately NOT the ad_lifecycle mapping _ncp_rollup_sql uses; NCP
    is a Meta-reported figure at ad grain, these are Shopify orders.

    ADDITIVITY, which differs per column:

        new_customers    == new orders. A first order is unique to a
                            customer, so the two are the same number
                            and both add up across entities.
        repeat_customers  counted DISTINCT here, and does NOT add up.
                            One person buying twice in the window from
                            two ad sets is one customer but two rows,
                            so summing this column across entities
                            overstates. Fine per row, wrong in a total.
    """
    if level == "campaign":
        src = ("FROM public.shopify_order_attribution a "
               "JOIN public.order_customer_type oct ON oct.order_id = a.order_id "
               "WHERE a.matched_campaign_id IS NOT NULL")
        key = "a.matched_campaign_id"
    else:
        src = ("FROM public.shopify_order_attribution a "
               "JOIN public.order_customer_type oct ON oct.order_id = a.order_id "
               "JOIN public.meta_adsets s ON s.adset_id = a.utm_term "
               "WHERE a.utm_term IS NOT NULL AND BTRIM(a.utm_term) <> '' "
               "  AND LOWER(COALESCE(a.utm_source, '')) ~ '(meta|facebook|fb|instagram|ig)'")
        key = "a.utm_term"
    return (
        f"SELECT {key} AS entity_id, "
        "       COUNT(*) FILTER (WHERE oct.is_new_customer) AS new_customers, "
        "       COUNT(DISTINCT oct.customer_id) "
        "         FILTER (WHERE NOT oct.is_new_customer) AS repeat_customers, "
        "       COALESCE(SUM(oct.total_price) "
        "         FILTER (WHERE oct.is_new_customer), 0) AS new_customer_sales, "
        "       COALESCE(SUM(oct.total_price) "
        "         FILTER (WHERE NOT oct.is_new_customer), 0) AS repeat_customer_sales "
        f"{src} "
        "  AND oct.order_day BETWEEN :from_date AND :to_date "
        f"GROUP BY {key}"
    )


def _rolling_lc_sql(level: str) -> str:
    """Last-click revenue per rolling window, same mapping the Shopify
    columns use -- utm_term for ad sets, matched_campaign_id for
    campaigns -- so LC Revenue and Shop. Revenue cannot disagree about
    which orders belong to the entity."""
    parts = [
        f"SUM(total_price) FILTER (WHERE created_at >= CAST(:last_date AS date) - {p - 1}) AS d{p}_lc_revenue"
        for p in _ROLLING_PERIODS
    ]
    if level == "campaign":
        src = ("FROM public.shopify_order_attribution "
               "WHERE matched_campaign_id IS NOT NULL")
        key = "matched_campaign_id"
    else:
        src = ("FROM public.shopify_order_attribution a "
               "JOIN public.meta_adsets s ON s.adset_id = a.utm_term "
               "WHERE a.utm_term IS NOT NULL AND BTRIM(a.utm_term) <> '' "
               "  AND LOWER(COALESCE(a.utm_source, '')) ~ '(meta|facebook|fb|instagram|ig)'")
        key = "a.utm_term"
        parts = [x.replace("total_price", "a.total_price")
                  .replace("created_at", "a.created_at") for x in parts]
    timestamp_column = "created_at" if level == "campaign" else "a.created_at"
    return (
        f"SELECT {key} AS entity_id, " + ", ".join(parts) + f" {src} "
        f"  AND {timestamp_column} >= CAST(:last_date AS date) - {max(_ROLLING_PERIODS) - 1} "
        f"  AND {timestamp_column} < CAST(:last_date AS date) + 1 "
        f"GROUP BY {key}"
    )


#: De-duplicated reach for a window, from public.ad_reach_cumulative.
#:
#: Reach is the one metric that must NOT be summed from the daily table:
#: Meta dedupes a person per entity per window, so adding 265 daily
#: figures counts the same human once per day they saw the ad set. This
#: takes the cumulative snapshot at each end of the window and
#: subtracts, which is people-new-in-window rather than person-days.
_ROLLUP_REACH_SQL = """
    SELECT COALESCE(x.entity_id, c.entity_id) AS entity_id,
           COALESCE(x.reach, c.reach) AS reach
      FROM (
        -- EXACT window, fetched the way the Apps Script asks for it:
        -- one /insights call with time_range {since, until}, reading
        -- `reach` off the response. Meta de-duplicates over precisely
        -- that range, so this IS the unique reach for the window.
        SELECT entity_id, cumulative_reach AS reach
          FROM public.ad_reach_cumulative
         WHERE level = :reach_level
           AND epoch_date = CAST(:from_date AS date)
           AND as_of_date = CAST(:to_date AS date)
      ) x
      FULL OUTER JOIN (
        -- Fallback for a window nobody has fetched: the difference
        -- between two cumulative snapshots. That is people NEW since
        -- the epoch, which is NOT the same quantity as unique reach in
        -- the window -- it excludes anyone first reached earlier. Kept
        -- because a directional figure beats a blank column, but the
        -- exact row above always wins when it exists.
        SELECT l.entity_id,
               GREATEST(0, l.cumulative_reach - COALESCE(p.cumulative_reach, 0)) AS reach
          FROM (SELECT DISTINCT ON (entity_id) entity_id, cumulative_reach
                  FROM public.ad_reach_cumulative
                 WHERE level = :reach_level AND as_of_date <= CAST(:to_date AS date)
                 ORDER BY entity_id, as_of_date DESC) l
          LEFT JOIN (SELECT DISTINCT ON (entity_id) entity_id, cumulative_reach
                       FROM public.ad_reach_cumulative
                      WHERE level = :reach_level AND as_of_date < CAST(:from_date AS date)
                      ORDER BY entity_id, as_of_date DESC) p ON p.entity_id = l.entity_id
      ) c ON c.entity_id = x.entity_id
"""

#: Last-click Shopify outcomes rolled up to the level the toggle is on,
#: so Ad Sets and Campaigns carry the same attributed orders and revenue
#: the ad level already shows.
#:
#: The two levels resolve DIFFERENTLY, and it matters:
#:
#:   campaign -- straight off `matched_campaign_id`. The cascade can
#:     attribute a campaign without ever resolving an ad (the
#:     campaign_scoped and campaign_only tiers), so a campaign reached
#:     this way has orders that no ad-level roll-up would ever count.
#:     Measured over 30 days: 21,111 orders carry a campaign against
#:     20,664 that carry an ad -- 447 that summing ads would lose.
#:
#:   adset -- NOT stored on the attribution row, so it comes from the
#:     matched ad's current ad set. Every one of the 20,664 ad-matched
#:     orders resolves, but an order attributed only to a campaign has
#:     no ad set and is correctly absent here.
#:
#: Windowed on the ORDER's own date: an ad set that ran in July did not
#: earn a September order.
#:
#: That date is the IST calendar day, not created_at::date. created_at is
#: UTC, so dating by it moved every order placed after 18:30 IST into the
#: previous day -- 7.7% of them -- and left these columns on a different
#: boundary from the new/repeat customer columns beside them, which key
#: on order_customer_type.order_day. The two now select the same orders.
_ROLLUP_SHOPIFY_SQL = {
    "campaign": """
        SELECT a.matched_campaign_id                  AS entity_id,
               COUNT(*)                               AS shopify_orders,
               COALESCE(SUM(a.total_price), 0)        AS shopify_revenue
          FROM public.shopify_order_attribution a
         WHERE a.matched_campaign_id IS NOT NULL
           AND a.created_at >= (CAST(:from_date AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')
           AND a.created_at <  ((CAST(:to_date AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
         GROUP BY a.matched_campaign_id
    """,
    # Grouped on utm_term -- the ad set id the click itself carried --
    # not on the ad set of whatever ad the cascade managed to match.
    #
    # utm_term IS the ad set id: of 850 distinct numeric values, 842 are
    # real adset_ids, 0 are ad ids, 0 are campaign ids. It needs no
    # matching step, so it cannot be wrong about which ad set was
    # involved, and it counts orders whose AD was never resolved.
    #
    # The old form joined meta_ads on matched_ad_id, which credited the
    # ad set that OWNS the matched ad rather than the one the click came
    # from. Measured 2026-01-01..09-22, the two disagree on 272 of 842
    # shared ad sets, net -7,300 orders, always over-crediting the ad set
    # holding the popular ad names -- ad set 120215821591390422 read
    # 11,813 against a true 11,293. The account-wide override mappings
    # make this drift by construction ("orders from ad set A naming an
    # ad in B"), so it grows as more of them are added.
    #
    # Two filters are not optional. META ONLY: Google Ads puts its
    # keyword/criterion id in utm_term, and 148136693402 (5,496 orders)
    # would otherwise look like an ad set. KNOWN AD SETS ONLY: utm_term
    # also carries literal junk -- 'cta' alone is 1,238 orders.
    "adset": """
        SELECT a.utm_term                             AS entity_id,
               COUNT(*)                               AS shopify_orders,
               COALESCE(SUM(a.total_price), 0)        AS shopify_revenue
          FROM public.shopify_order_attribution a
          JOIN public.meta_adsets s ON s.adset_id = a.utm_term
         WHERE a.utm_term IS NOT NULL AND BTRIM(a.utm_term) <> ''
           AND LOWER(COALESCE(a.utm_source, '')) ~ '(meta|facebook|fb|instagram|ig)'
           AND a.created_at >= (CAST(:from_date AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')
           AND a.created_at <  ((CAST(:to_date AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
         GROUP BY a.utm_term
    """,
}

#: Pull one action_type's value out of Meta's JSONB action array.
def _action_sql(column: str, *types: str) -> str:
    wanted = ", ".join(f"'{t}'" for t in types)
    return (
        f"(SELECT MAX((x ->> 'value')::numeric) FROM jsonb_array_elements(i.{column}) x "
        f"WHERE x ->> 'action_type' IN ({wanted}))"
    )


class RollupRow(BaseModel):
    entity_id: str
    entity_name: str | None
    account_name: str | None
    #: Ads belonging to this entity, counted from ad_lifecycle.
    ads: int
    #: The window these figures actually cover -- see the caveat above.
    date_start: date | None
    date_stop: date | None
    spend: float | None
    impressions: float | None
    #: Meta-deduplicated. Never a SUM of ad-level reach.
    reach: float | None
    frequency: float | None
    clicks: float | None
    ctr: float | None
    cpm: float | None
    purchases: float | None
    conv_value: float | None
    roas: float | None
    cost_per_purchase: float | None
    cpr_1000: float | None
    #: Last-click Shopify outcomes for this entity -- the same attribution
    #: the ad level shows, rolled up to whichever level is selected. See
    #: _ROLLUP_SHOPIFY_SQL for why campaign and adset resolve differently.
    shopify_orders: int | None = None
    shopify_revenue: float | None = None
    shopify_roas: float | None = None
    cost_per_shopify_order: float | None = None
    #: (shopify_revenue - conv_value) / conv_value * 100 -- the same
    #: "Meta over-reporting" measure the ad level carries, rolled up.
    #:
    #: Negative means Meta claimed MORE revenue than last-click Shopify
    #: found, which is the normal direction: Meta counts 7-day-click and
    #: 1-day-view, last-click counts the final touch. Across the fleet
    #: over 2026 that gap is ~1.49x, so roughly -33% here is ordinary.
    #: Sharply worse than that is worth a look; positive means Meta
    #: under-reported, which is rare.
    #:
    #: NULL, not 0, when conv_value is 0 -- with no Meta claim there is
    #: nothing to be over or under, and a 0 would sort among real values
    #: as though it were agreement.
    meta_shop_diff_pct: float | None = None
    #: 'CBO' | 'ABO' | 'NONE'. At campaign grain, CBO means the campaign
    #: holds the budget; ABO means its ad sets do.
    budget_type: str | None = None
    #: New customer purchases in the window, and spend per one. Meta
    #: reports NCP only at ad grain, so both are rolled up from
    #: insights_daily_by_ad through ad_lifecycle's adset_id/campaign_id.
    ncp_count: float | None = None
    cost_per_ncp: float | None = None
    #: New vs repeat customers in the window, from Shopify orders mapped
    #: the same way LC Revenue is. new_customers equals new orders and
    #: adds up across rows; repeat_customers is DISTINCT people and does
    #: not, since one person can buy from two ad sets in one window.
    new_customers: int | None = None
    repeat_customers: int | None = None
    new_customer_sales: float | None = None
    repeat_customer_sales: float | None = None
    #: Ads inside this entity that meet all four creative-scaling gates
    #: from section 3 of the framework. Matters most on a PAUSE row: the
    #: document's principle is that killing a weak ad set must not kill
    #: the good creatives in it.
    scalable_creatives: int = 0
    #: Ad set rows only -- which campaign it sits under.
    campaign_name: str | None = None
    #: When Meta created the entity. Not the first day it delivered.
    created_date: date | None = None
    #: Created within the last _NEW_ENTITY_DAYS. A paused ad set built
    #: three days ago has not been judged and should not be read as one
    #: that failed: 26 ad sets and 5 campaigns created in the last week
    #: are already non-ACTIVE.
    is_new_entity: bool = False
    #: Meta's EFFECTIVE status, not the entity's own switch. An ad set
    #: reads ACTIVE while its campaign is paused -- Meta reports that as
    #: CAMPAIGN_PAUSED, and it is not delivering. Measured 2026-09-23:
    #: 1,471 ad sets are switched on, only 256 are actually running.
    effective_status: str | None = None
    #: 'SCALE' | 'PAUSE' | 'MONITOR' | 'REPORT' | 'OK', per the account's
    #: Meta Ads Audit & Decision Framework. NULL when the ad set lacks a
    #: 3D or 7D window to judge on.
    decision: str | None = None
    #: The arithmetic behind the verdict, so it can be checked rather
    #: than trusted.
    decision_reason: str | None = None

    # -- de-duplicated reach, the same five columns the ad table has --
    #: Share of the reach of every entity under the current filters.
    reach_weight_pct: float | None = None
    #: Cumulative unique people from the reach epoch to the day before
    #: the window opened, and to the window's end.
    previous_reach: float | None = None
    latest_reach: float | None = None
    #: Latest - Prev: people reached in the window who had never been
    #: reached before it. The only figure here that means "new people".
    incremental_reach: float | None = None
    cost_per_1000_incremental_reach: float | None = None
    #: The days the two snapshots above actually describe, which is not
    #: necessarily the days that were asked for.
    reach_prev_as_of: date | None = None
    reach_latest_as_of: date | None = None

    #: Rolling 3-day window ending at the data's last date.
    d3_spend: float | None = None
    d3_lc_revenue: float | None = None
    d3_lc_roas: float | None = None
    #: SUMMED daily reach -- person-days, NOT de-duplicated people.
    d3_reach_proxy: float | None = None
    d3_reach_prev: float | None = None
    #: Meta's de-duplicated unique reach for this window, and for
    #: the equally long window before it. NULL when unfetched.
    d3_reach_unique: float | None = None
    d3_reach_unique_prev: float | None = None
    d3_reach_delta: float | None = None
    d3_reach_delta_pct: float | None = None
    d3_ftewv: float | None = None
    d3_cost_per_ftewv: float | None = None
    #: Rolling 7-day window ending at the data's last date.
    d7_spend: float | None = None
    d7_lc_revenue: float | None = None
    d7_lc_roas: float | None = None
    #: SUMMED daily reach -- person-days, NOT de-duplicated people.
    d7_reach_proxy: float | None = None
    d7_reach_prev: float | None = None
    #: Meta's de-duplicated unique reach for this window, and for
    #: the equally long window before it. NULL when unfetched.
    d7_reach_unique: float | None = None
    d7_reach_unique_prev: float | None = None
    d7_reach_delta: float | None = None
    d7_reach_delta_pct: float | None = None
    d7_ftewv: float | None = None
    d7_cost_per_ftewv: float | None = None
    #: Rolling 14-day window ending at the data's last date.
    d14_spend: float | None = None
    d14_lc_revenue: float | None = None
    d14_lc_roas: float | None = None
    #: SUMMED daily reach -- person-days, NOT de-duplicated people.
    d14_reach_proxy: float | None = None
    d14_reach_prev: float | None = None
    #: Meta's de-duplicated unique reach for this window, and for
    #: the equally long window before it. NULL when unfetched.
    d14_reach_unique: float | None = None
    d14_reach_unique_prev: float | None = None
    d14_reach_delta: float | None = None
    d14_reach_delta_pct: float | None = None
    d14_ftewv: float | None = None
    d14_cost_per_ftewv: float | None = None
    #: Rolling 28-day window ending at the data's last date.
    d28_spend: float | None = None
    d28_lc_revenue: float | None = None
    d28_lc_roas: float | None = None
    #: SUMMED daily reach -- person-days, NOT de-duplicated people.
    d28_reach_proxy: float | None = None
    d28_reach_prev: float | None = None
    #: Meta's de-duplicated unique reach for this window, and for
    #: the equally long window before it. NULL when unfetched.
    d28_reach_unique: float | None = None
    d28_reach_unique_prev: float | None = None
    d28_reach_delta: float | None = None
    d28_reach_delta_pct: float | None = None
    d28_ftewv: float | None = None
    d28_cost_per_ftewv: float | None = None


class DecisionSummary(BaseModel):
    count: int
    spend: float


class RollupResponse(BaseModel):
    level: str
    rows: list[RollupRow]
    total: int
    #: verdict -> (entities, spend) over EVERY entity matching the
    #: filters, not just the page that was returned.
    #:
    #: Computed server-side on purpose. Deriving these from `rows` would
    #: describe one page of 500 while claiming to describe all 3,008 ad
    #: sets -- the same defect that once made the ad-level category tiles
    #: read "P2 analysis 3" against a real 1,768.
    decision_counts: dict[str, DecisionSummary] = {}


def _is_new_entity_sql(level: str, id_col: str) -> str:
    """Whether Meta created this entity inside the last _NEW_ENTITY_DAYS.

    Correlated, not joined: the count and summary queries build their
    own FROM and would not see a join -- the same reason the budget and
    status predicates are written this way.

    Factored out because the badge in the SELECT and the filter in the
    WHERE have to be the same expression. If they drift, "exclude new"
    hides rows that are not badged new, which is worse than either
    behaviour on its own because nothing on screen explains it.
    """
    src, key = (("public.meta_adsets", "adset_id") if level == "adset"
                else ("public.meta_campaigns", "campaign_id"))
    return (f"COALESCE((SELECT n.created_time::date FROM {src} n "
            f"           WHERE n.{key} = i.{id_col}) "
            f"         > CAST(:last_date AS date) - {_NEW_ENTITY_DAYS}, false)")


def _delivery_status_sql(level: str, id_ref: str) -> str:
    """Meta's effective status, corrected for what it never cascades UP:
    an ad set reads ACTIVE with every ad paused, a campaign ACTIVE with
    every ad set off. Ads Manager calls those "Not delivering"; here they
    are NO_ACTIVE_ADS / NO_ACTIVE_ADSETS. Only when children are known --
    a new ad set whose ads the roster has not fetched yet stays ACTIVE."""
    parent, pkey, pcol, child, ccol, label = (
        ("public.meta_adsets", "adset_id", "adset_effective_status",
         "public.meta_ads", "ad_effective_status", "NO_ACTIVE_ADS")
        if level == "adset" else
        ("public.meta_campaigns", "campaign_id", "campaign_effective_status",
         "public.meta_adsets", "adset_effective_status", "NO_ACTIVE_ADSETS"))
    return (
        f"(SELECT CASE WHEN p.{pcol} = 'ACTIVE'"
        f"   AND EXISTS (SELECT 1 FROM {child} k WHERE k.{pkey} = p.{pkey})"
        f"   AND NOT EXISTS (SELECT 1 FROM {child} k WHERE k.{pkey} = p.{pkey}"
        f"                    AND k.{ccol} = 'ACTIVE')"
        f"  THEN '{label}' ELSE p.{pcol} END"
        f"  FROM {parent} p WHERE p.{pkey} = {id_ref})")


@router.get("/ads-analyse/rollup", response_model=RollupResponse)
@cached_analytics(until_nightly=True)
async def get_ads_analyse_rollup(
    session: SessionDep,
    level: Literal["adset", "campaign"] = Query(...),
    account_name: str | None = Query(default=None),
    search: str | None = Query(default=None, description="Substring of the entity name."),
    budget_type: str | None = Query(
        default=None,
        description="CBO (campaign holds the budget) or ABO (ad sets do). "
                    "Comma-separated to pass several.",
    ),
    d3_roas_min: float | None = Query(
        default=None, description="Minimum 3-day last-click ROAS."),
    d3_roas_max: float | None = Query(
        default=None, description="Maximum 3-day last-click ROAS."),
    d7_roas_min: float | None = Query(
        default=None, description="Minimum 7-day last-click ROAS."),
    d7_roas_max: float | None = Query(
        default=None, description="Maximum 7-day last-click ROAS."),
    status: str | None = Query(
        default=None,
        description="Meta EFFECTIVE delivery status: ACTIVE, PAUSED, "
                    "CAMPAIGN_PAUSED, ARCHIVED, WITH_ISSUES. This is what is "
                    "actually delivering, not the entity's own on/off switch "
                    "-- an ad set under a paused campaign reads ACTIVE on "
                    "itself but CAMPAIGN_PAUSED here. Comma-separated to pass "
                    "several.",
    ),
    decision: str | None = Query(
        default=None,
        description="Framework verdict: SCALE / PAUSE / MONITOR / REPORT / OK "
                    "/ UNRATED. Comma-separated to pass several.",
    ),
    new_entities: Literal["exclude", "only"] | None = Query(
        default=None,
        description=f"How to treat entities Meta created in the last "
                    f"{_NEW_ENTITY_DAYS} days -- the ones carrying the NEW "
                    f"badge. 'exclude' drops them, 'only' keeps just them, "
                    f"omitted keeps everything. A new ad set has not had time "
                    f"to be judged, so leaving it in drags down any average "
                    f"read across the table and makes a deliberate pause look "
                    f"like a failure.",
    ),
    sort: Literal[
        "spend", "impressions", "reach", "roas", "ads",
        "shopify_orders", "shopify_revenue", "shopify_roas",
    ] = Query(default="spend"),
    from_date: date | None = Query(
        default=None,
        description="Window for the Shopify last-click columns, on the ORDER's "
                    "own date. The Meta metrics beside them come from the "
                    "insights tables and carry their own window -- see "
                    "date_start / date_stop on each row.",
    ),
    to_date: date | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> RollupResponse:
    """Ad set / campaign rollup for the Ads Analyse level toggle."""
    table, id_col, name_col = _ROLLUP_CFG[level]
    purchases = _action_sql("actions", "omni_purchase", "purchase")
    conv_value = _action_sql("action_values", "omni_purchase", "purchase")

    where = [f"i.{id_col} IS NOT NULL"]
    params: dict[str, object] = {"limit": limit, "offset": offset}
    if account_name:
        # Against the RESOLVED name, not the raw column: filtering on the
        # raw one would silently exclude every row whose account_name is
        # NULL -- which is the majority of the top spenders.
        where.append("COALESCE(i.account_name, acct.account_name) = :account_name")
        params["account_name"] = account_name
    if search:
        where.append(f"i.{name_col} ILIKE :search")
        params["search"] = f"%{search}%"
    if budget_type:
        wanted = [v.strip().upper() for v in budget_type.split(",") if v.strip()]
        if wanted:
            # Inline rather than via the `bt` alias: the count query
            # below builds its own FROM and would not see the join.
            src = ("public.meta_adsets s LEFT JOIN public.meta_campaigns c "
                   "ON c.campaign_id = s.campaign_id"
                   if level == "adset" else "public.meta_campaigns c")
            key = "s.adset_id" if level == "adset" else "c.campaign_id"
            adset_arm = ("WHEN NULLIF(s.daily_budget,'0') IS NOT NULL "
                         "  OR NULLIF(s.lifetime_budget,'0') IS NOT NULL THEN 'ABO' "
                         if level == "adset" else
                         "WHEN EXISTS (SELECT 1 FROM public.meta_adsets s2 "
                         "              WHERE s2.campaign_id = c.campaign_id "
                         "                AND (NULLIF(s2.daily_budget,'0') IS NOT NULL "
                         "                  OR NULLIF(s2.lifetime_budget,'0') IS NOT NULL)) THEN 'ABO' ")
            where.append(
                f"COALESCE((SELECT CASE WHEN NULLIF(c.daily_budget,'0') IS NOT NULL "
                f"  OR NULLIF(c.lifetime_budget,'0') IS NOT NULL THEN 'CBO' {adset_arm}"
                f"  ELSE 'NONE' END FROM {src} WHERE {key} = i.{id_col}), 'NONE') "
                f"= ANY(:budget_type)")
            params["budget_type"] = wanted
    if new_entities:
        # Same expression the is_new_entity badge is built from, so a
        # hidden row is always a badged row.
        expr = _is_new_entity_sql(level, id_col)
        where.append(expr if new_entities == "only" else f"NOT {expr}")
    if status:
        wanted_s = [v.strip().upper() for v in status.split(",") if v.strip()]
        if wanted_s:
            # EFFECTIVE status, because that is what "active" has to
            # mean: an ad set whose own switch is ACTIVE but whose
            # campaign is paused delivers nothing. Filtering on the
            # entity's own status would return 1,471 "active" ad sets of
            # which 1,215 are spending nothing.
            #
            # Correlated rather than joined, for the same reason the
            # budget predicate above is: the count and summary queries
            # build their own FROM and would not see a join.
            where.append(
                f"COALESCE({_delivery_status_sql(level, f'i.{id_col}')}, "
                f"         'UNKNOWN') = ANY(:status)")
            params["status"] = wanted_s

    # Rolling last-click ROAS bounds. Same expressions the verdict rule
    # reads, so a row can never pass "7D ROAS below 1.5" here and be
    # rated on a different number. COALESCE the revenue but not the
    # spend: an entity that spent and earned nothing has a real ROAS of
    # 0 and must be reachable by a max filter, while one that did not
    # spend has no ROAS at all and is excluded by any bound.
    _roas_expr = {
        3: "(COALESCE(rl.d3_lc_revenue, 0) / NULLIF(rm.d3_spend, 0))",
        7: "(COALESCE(rl.d7_lc_revenue, 0) / NULLIF(rm.d7_spend, 0))",
    }
    roas_clauses: list[str] = []
    for days, lo, hi in ((3, d3_roas_min, d3_roas_max), (7, d7_roas_min, d7_roas_max)):
        if lo is not None:
            roas_clauses.append(f"{_roas_expr[days]} >= :d{days}_roas_min")
            params[f"d{days}_roas_min"] = lo
        if hi is not None:
            roas_clauses.append(f"{_roas_expr[days]} <= :d{days}_roas_max")
            params[f"d{days}_roas_max"] = hi
    # Kept out of `where`: these read rm/rl, which only the queries that
    # join them may reference. Appended beside decision_clause instead.
    roas_clause = ("" if not roas_clauses else " AND " + " AND ".join(roas_clauses))

    where_sql = "WHERE " + " AND ".join(where)

    sort_sql = {
        "spend": "spend", "impressions": "impressions", "reach": "reach",
        "roas": "roas", "ads": "ads",
        "shopify_orders": "shopify_orders", "shopify_revenue": "shopify_revenue",
        "shopify_roas": "shopify_roas",
    }[sort]

    # Default to the trailing 30 days rather than all time: an unbounded
    # sum would put three years of orders beside a 30-day spend figure
    # and read as a spectacular ROAS.
    # Defined unconditionally: it is referenced by the row, count and
    # summary queries regardless of whether a verdict was requested.
    decision_clause = ""
    if decision:
        wanted_d = [v.strip().upper() for v in decision.split(",") if v.strip()]
        if wanted_d:
            decision_clause = f" AND {_decision_sql(level)} = ANY(:decision)"
            params["decision"] = wanted_d

    daily_table, daily_id = _ROLLUP_DAILY[level]
    # Anchored on the data, not the clock -- Meta's daily insights land
    # a day in arrears, so `today` would give every entity one empty day
    # in its 3D window and make the whole fleet look like it just stalled.
    params["last_date"] = (await session.execute(
        text(f"SELECT MAX(day) FROM public.{daily_table}"))).scalar() or date.today()
    params["to_date"] = to_date or date.today()
    params["from_date"] = from_date or (params["to_date"] - timedelta(days=29))

    params["reach_level"] = level
    # Every Meta figure comes from the daily grain summed over the
    # REQUESTED window, so it shares a period with the Shopify columns
    # beside it.
    #
    # The fallback is 0, NOT the lifetime figure on `i`. It used to be
    # `COALESCE(w.x, i.x)`, justified as covering "entities the daily
    # table has not seen" -- but the daily tables run from 2025-12-31,
    # before the 2026-01-01 data floor, so no window inside the picker's
    # range is uncovered. What the fallback actually caught was
    # entities with NO ACTIVITY IN THE WINDOW, and for those it printed
    # their whole lifetime spend under the window's own date_start and
    # date_stop.
    #
    # Measured 2026-09-24 on a 7-day window: 114 ad sets and 20
    # campaigns reported lifetime as window, inflating 7-day ad set
    # spend by 82% (Rs 48.9L shown against a true Rs 26.9L). A paused
    # ad set reported Rs 2.95L of spend and 1.36M impressions for a week
    # in which Meta charged nothing. The error was largest on the
    # shortest windows -- exactly the ones the pause and scale rules
    # read -- and vanished on the lifetime preset, where the window
    # covers everything and the fallback never fires.
    #
    # An entity that did not run in the window spent nothing in it. 0 is
    # the answer.
    m = "COALESCE(w.{0}, 0)"
    spend, impr = m.format("spend"), m.format("impressions")
    # Reach was already correct: it never fell back to i.reach, because
    # that value describes the insights row's own window.
    reach = "rw.reach"
    clicks = "COALESCE(w.clicks, 0)"

    sql = (
        # account_name is NULL on a good share of the insights rows --
        # 311 of 2,995 ad sets, and specifically the highest-spend ones,
        # so the column read empty exactly where it mattered. account_id
        # is always present, so fall back to resolving the name from it.
        f"SELECT i.{id_col} AS entity_id, i.{name_col} AS entity_name, "
        f"       {_delivery_status_sql(level, f'i.{id_col}')} AS effective_status, "
        # Entity creation date, and whether that is recent enough to
        # mean "not judged yet". Both read the same subquery so the
        # badge and the date can never disagree.
        f"       (SELECT {'s2.created_time' if level == 'adset' else 'c2.created_time'}::date "
        f"          FROM {'public.meta_adsets s2 WHERE s2.adset_id' if level == 'adset' else 'public.meta_campaigns c2 WHERE c2.campaign_id'}"
        f"             = i.{id_col}) AS created_date, "
        f"       {_is_new_entity_sql(level, id_col)} AS is_new_entity, "
        + (f"       (SELECT s4.campaign_name FROM public.meta_adsets s4 "
           f"          WHERE s4.adset_id = i.{id_col}) AS campaign_name, "
           if level == "adset" else "       NULL::text AS campaign_name, ")
        + f"       COALESCE(scal.scalable_creatives, 0)::int AS scalable_creatives, "
        "       COALESCE(cmx.new_customers, 0) AS new_customers, "
        "       COALESCE(cmx.repeat_customers, 0) AS repeat_customers, "
        "       COALESCE(cmx.new_customer_sales, 0) AS new_customer_sales, "
        "       COALESCE(cmx.repeat_customer_sales, 0) AS repeat_customer_sales, "
        f"       npc.ncp_count AS ncp_count, "
        f"       CASE WHEN COALESCE(npc.ncp_count, 0) > 0 "
        f"            THEN COALESCE(w.spend, 0) / npc.ncp_count END AS cost_per_ncp, "
        "        COALESCE(i.account_name, acct.account_name) AS account_name, "
        f"       COALESCE(c.ads, 0)::int AS ads, "
        "        COALESCE(bt.budget_type, 'NONE') AS budget_type, "
        # The window these figures actually cover is now the one asked
        # for, not whatever the insights row happened to be fetched with.
        "        CAST(:from_date AS date) AS date_start, "
        "        CAST(:to_date AS date) AS date_stop, "
        f"       {spend} AS spend, {impr} AS impressions, {reach} AS reach, "
        f"       CASE WHEN {reach} > 0 THEN {impr} / {reach} END AS frequency, "
        f"       {clicks} AS clicks, "
        f"       CASE WHEN {impr} > 0 THEN {clicks} * 100.0 / {impr} END AS ctr, "
        f"       CASE WHEN {impr} > 0 THEN {spend} * 1000.0 / {impr} END AS cpm, "
        f"       COALESCE(w.purchases, 0) AS purchases, "
        f"       COALESCE(w.conv_value, 0) AS conv_value, "
        f"       CASE WHEN {spend} > 0 THEN COALESCE(w.conv_value, 0) / {spend} END AS roas, "
        f"       CASE WHEN COALESCE(w.purchases, 0) > 0 "
        f"            THEN {spend} / COALESCE(w.purchases, 0) END AS cost_per_purchase, "
        f"       CASE WHEN {reach} > 0 THEN {spend} * 1000.0 / {reach} END AS cpr_1000, "
        "        COALESCE(sh.shopify_orders, 0)::int AS shopify_orders, "
        "        COALESCE(sh.shopify_revenue, 0) AS shopify_revenue, "
        f"       CASE WHEN {spend} > 0 "
        f"            THEN COALESCE(sh.shopify_revenue, 0) / {spend} END AS shopify_roas, "
        "        CASE WHEN COALESCE(sh.shopify_orders, 0) > 0 "
        f"            THEN {spend} / sh.shopify_orders END AS cost_per_shopify_order, "
        "        rm.d3_spend, rm.d3_reach_proxy, rm.d3_reach_prev, rm.d3_ftewv, rl.d3_lc_revenue, rm.d7_spend, rm.d7_reach_proxy, rm.d7_reach_prev, rm.d7_ftewv, rl.d7_lc_revenue, rm.d14_spend, rm.d14_reach_proxy, rm.d14_reach_prev, rm.d14_ftewv, rl.d14_lc_revenue, rm.d28_spend, rm.d28_reach_proxy, rm.d28_reach_prev, rm.d28_ftewv, rl.d28_lc_revenue, "
        "        ur.d3_reach_unique, ur.d3_reach_unique_prev, "
        "        ur.d7_reach_unique, ur.d7_reach_unique_prev, "
        "        ur.d14_reach_unique, ur.d14_reach_unique_prev, "
        "        ur.d28_reach_unique, ur.d28_reach_unique_prev "
        f"FROM public.{table} i "
        "LEFT JOIN (SELECT account_id, MIN(account_name) AS account_name "
        "             FROM ad_lifecycle "
        "            WHERE account_id IS NOT NULL AND account_name IS NOT NULL "
        "            GROUP BY account_id) acct ON acct.account_id = i.account_id "
        f"LEFT JOIN (SELECT {daily_id} AS entity_id, SUM(spend) AS spend, "
        "                  SUM(impressions) AS impressions, SUM(clicks) AS clicks, "
        "                  SUM(conv_value) AS conv_value, SUM(purchases) AS purchases "
        f"             FROM public.{daily_table} "
        "            WHERE day BETWEEN :from_date AND :to_date "
        f"            GROUP BY {daily_id}) w ON w.entity_id = i.{id_col} "
        f"LEFT JOIN ({_ROLLUP_REACH_SQL}) rw ON rw.entity_id = i.{id_col} "
        f"LEFT JOIN ({_rolling_metrics_sql(daily_table, daily_id)}) rm "
        f"       ON rm.entity_id = i.{id_col} "
        f"LEFT JOIN ({_rolling_unique_reach_sql()}) ur ON ur.entity_id = i.{id_col} "
        f"LEFT JOIN ({_rolling_lc_sql(level)}) rl ON rl.entity_id = i.{id_col} "
        f"LEFT JOIN ({_ncp_rollup_sql(level)}) npc ON npc.entity_id = i.{id_col} "
        f"LEFT JOIN ({_customer_mix_sql(level)}) cmx ON cmx.entity_id = i.{id_col} "
        f"LEFT JOIN ({_scalable_creative_sql(level)}) scal ON scal.entity_id = i.{id_col} "
        f"LEFT JOIN ({_BUDGET_TYPE_SQL if level == 'adset' else _BUDGET_TYPE_CAMPAIGN_SQL}) bt "
        f"       ON bt.{id_col} = i.{id_col} "
        f"LEFT JOIN ({_ROLLUP_SHOPIFY_SQL[level]}) sh ON sh.entity_id = i.{id_col} "
        f"LEFT JOIN (SELECT {id_col}, COUNT(*) AS ads FROM ad_lifecycle "
        f"            WHERE {id_col} IS NOT NULL GROUP BY {id_col}) c "
        f"       ON c.{id_col} = i.{id_col} "
        f"{where_sql}{decision_clause}{roas_clause} "
        f"ORDER BY {sort_sql} DESC NULLS LAST LIMIT :limit OFFSET :offset"
    )
    rows = [RollupRow(**dict(r._mapping)) for r in await session.execute(text(sql), params)]

    # Derived here rather than in SQL: both inputs are already on the
    # row, and computing it in the query would mean repeating the
    # campaign/adset Shopify join a second time just to divide by it.
    for r in rows:
        if r.conv_value and r.shopify_revenue is not None:
            r.meta_shop_diff_pct = (r.shopify_revenue - r.conv_value) * 100.0 / r.conv_value
        # Ratios derived here, per spec: a zero denominator returns 0
        # rather than NULL, so the column sorts as "no movement" instead
        # of dropping to the bottom as unknown.
        if r.d3_spend:
            r.d3_lc_roas = (r.d3_lc_revenue or 0) / r.d3_spend
        if r.d3_ftewv:
            r.d3_cost_per_ftewv = (r.d3_spend or 0) / r.d3_ftewv
        if r.d7_spend:
            r.d7_lc_roas = (r.d7_lc_revenue or 0) / r.d7_spend
        if r.d7_ftewv:
            r.d7_cost_per_ftewv = (r.d7_spend or 0) / r.d7_ftewv
        if r.d14_spend:
            r.d14_lc_roas = (r.d14_lc_revenue or 0) / r.d14_spend
        if r.d14_ftewv:
            r.d14_cost_per_ftewv = (r.d14_spend or 0) / r.d14_ftewv
        if r.d28_spend:
            r.d28_lc_roas = (r.d28_lc_revenue or 0) / r.d28_spend
        if r.d28_ftewv:
            r.d28_cost_per_ftewv = (r.d28_spend or 0) / r.d28_ftewv

        # Reach delta, from the DE-DUPLICATED figures rather than the
        # proxy beside them. It used to subtract two summed-daily-reach
        # numbers, which is a change in person-days -- and since the
        # proxy overstates by 2.0x to 3.1x depending on how many days an
        # entity ran, the two windows it subtracted were not even
        # inflated by the same amount.
        #
        # Left NULL, not 0, when the window has not been fetched. A zero
        # there is indistinguishable from "reach did not move", which is
        # the one thing these columns exist to tell you.
        for _p in _ROLLING_PERIODS:
            cur = getattr(r, f"d{_p}_reach_unique")
            if cur is None:
                continue
            prev = getattr(r, f"d{_p}_reach_unique_prev") or 0
            setattr(r, f"d{_p}_reach_delta", cur - prev)
            setattr(r, f"d{_p}_reach_delta_pct",
                    (cur - prev) / prev * 100.0 if prev else 0.0)

        # Framework verdict. Cost/FTEWV is read on BOTH windows: a kill
        # needs the 3D and the 7D figure to agree that the entity is
        # over its account's benchmark.
        r.decision, r.decision_reason = _decide(
            r.d3_lc_roas, r.d7_lc_roas, r.account_name,
            d3_spend=r.d3_spend, d3_ftewv=r.d3_ftewv,
            d7_spend=r.d7_spend, d7_ftewv=r.d7_ftewv)

    # -- de-duplicated reach overlay, the ad table's five columns -------
    #
    # Same helpers, same definitions, only `level` changes: the fetcher
    # already stores adset and campaign snapshots, so these columns were
    # missing here for no reason other than that nobody had wired them.
    #
    # Reach Weight % is the one column that CANNOT be lifted from the ad
    # table's arithmetic. There it divides by the summed reach of every
    # ad under the filters. Here the denominator is the summed reach of
    # the rows returned, i.e. this page -- Meta de-duplicates per entity,
    # so there is no honest "total unique reach of every ad set" to
    # divide by short of another API call per filter combination. It is
    # therefore a share of what is on screen, which is what the header
    # says and what sorting by it is useful for.
    if rows and await _reach_snapshots_ready(session):
        entity_ids = [r.entity_id for r in rows]
        epoch = await _reach_epoch(session)
        # Same epoch test the ad table makes, and for the same reason:
        # from_date is ALWAYS set here (it defaults above), so without
        # it this branch was unconditional and a Lifetime window --
        # which opens at the epoch -- left Prev Reach blank on every
        # row, collapsing Incr. Reach onto Latest Reach.
        # Clamped to the last day `daily_table` has, for the reason in
        # _reach_spend_bound: `last_date` is already that MAX(day), and
        # it is what the rolling 3/7/14/28D columns on this same row
        # anchor on, so this also stops the two halves of the row
        # disagreeing about which day "latest" means.
        reach_anchor_day = min(params["to_date"], params["last_date"])
        if epoch and params["from_date"] > epoch:
            prev_day = params["from_date"] - timedelta(days=1)
            latest_map = await _reach_anchor(
                session, level=level, entity_ids=entity_ids,
                anchor=reach_anchor_day, epoch=epoch)
            prev_map = await _reach_anchor(
                session, level=level, entity_ids=entity_ids,
                anchor=prev_day, epoch=epoch)
            # Exact anchors for a custom range -- see the ad table above
            # for why the nearest-snapshot pair is only a floor.
            exact = await window_anchors(
                session, level=level, entity_ids=entity_ids,
                prev_day=prev_day, latest_day=reach_anchor_day, epoch=epoch)
            for entity_id, (lo, hi) in (exact or {}).items():
                prev_map[entity_id] = (lo, prev_day)
                latest_map[entity_id] = (hi, reach_anchor_day)
        else:
            # Each entity's two newest snapshots: what it added most
            # recently, a question a window opening at the epoch can
            # still answer. ReachCell prints both snapshot dates, so the
            # cell says which days it describes.
            latest_map, prev_map = await _reach_recent_two(
                session, level=level, entity_ids=entity_ids,
                anchor=reach_anchor_day, epoch=epoch)

        for r in rows:
            latest = latest_map.get(r.entity_id)
            if latest is None:
                continue
            r.latest_reach, r.reach_latest_as_of = float(latest[0]), latest[1]
            prev = prev_map.get(r.entity_id)
            if prev is not None:
                r.previous_reach, r.reach_prev_as_of = float(prev[0]), prev[1]
            # No earlier snapshot means nothing was counted for this
            # entity before the window, so everyone in `latest` is new
            # to it -- the reading GREATEST(0, ...) gives for a NULL prev.
            r.incremental_reach = max(0.0, r.latest_reach - (r.previous_reach or 0.0))

        # Spend over exactly the span the incremental reach covers, not
        # the row's own windowed spend. The two usually agree here
        # (the roll-up's spend is already windowed) but they diverge
        # whenever a snapshot lands on a different day from the window
        # edge, which DISTINCT ON allows by design.
        spans: dict[tuple[date, date], list[str]] = defaultdict(list)
        for r in rows:
            if r.incremental_reach and r.reach_latest_as_of:
                start = r.reach_prev_as_of or (
                    epoch - timedelta(days=1) if epoch else None)
                if start is None:
                    continue
                spans[(start, r.reach_latest_as_of)].append(r.entity_id)
        spend_by_entity: dict[str, float] = {}
        for (after, until), ids in spans.items():
            spend_by_entity.update(await _reach_interval_spend(
                session, ad_ids=ids, after=after, until=until,
                table=daily_table, id_col=daily_id))
        for r in rows:
            spend = spend_by_entity.get(r.entity_id)
            if spend and r.incremental_reach:
                r.cost_per_1000_incremental_reach = spend * 1000.0 / r.incremental_reach

        page_reach = sum(r.reach or 0 for r in rows)
        if page_reach:
            for r in rows:
                if r.reach is not None:
                    r.reach_weight_pct = r.reach * 100.0 / page_reach

    # Same account join as the row query: where_sql now references
    # `acct`, and a count without it fails with "missing FROM-clause
    # entry" the moment an account filter is applied.
    count_joins = ""
    if decision_clause or roas_clause:
        # The predicate reads rm/rl; without these joins the count fails
        # with "missing FROM-clause entry" the moment a verdict is picked.
        count_joins = (
            f"LEFT JOIN ({_rolling_metrics_sql(daily_table, daily_id)}) rm "
            f"       ON rm.entity_id = i.{id_col} "
            f"LEFT JOIN ({_rolling_lc_sql(level)}) rl ON rl.entity_id = i.{id_col} "
        )
    count_sql = (
        f"SELECT COUNT(*) FROM public.{table} i "
        "LEFT JOIN (SELECT account_id, MIN(account_name) AS account_name "
        "             FROM ad_lifecycle "
        "            WHERE account_id IS NOT NULL AND account_name IS NOT NULL "
        "            GROUP BY account_id) acct ON acct.account_id = i.account_id "
        f"{count_joins}{where_sql}{decision_clause}{roas_clause}"
    )
    total = int((await session.execute(text(count_sql), params)).scalar() or 0)

    # Verdict tiles over the whole filter set. Selects only the inputs
    # `_decide` reads, so it skips the Shopify and reach joins the row
    # query needs. d3_ftewv joined d7_ftewv here when the kill gate
    # started reading cost/FTEWV on both windows.
    summary_sql = (
        f"SELECT COALESCE(i.account_name, acct.account_name) AS account_name, "
        f"       COALESCE(w.spend, 0) AS spend, "
        "        rm.d3_spend, rm.d3_ftewv, rm.d7_spend, rm.d7_ftewv, "
        "        rl.d3_lc_revenue, rl.d7_lc_revenue "
        f"FROM public.{table} i "
        "LEFT JOIN (SELECT account_id, MIN(account_name) AS account_name "
        "             FROM ad_lifecycle "
        "            WHERE account_id IS NOT NULL AND account_name IS NOT NULL "
        "            GROUP BY account_id) acct ON acct.account_id = i.account_id "
        f"LEFT JOIN (SELECT {daily_id} AS entity_id, SUM(spend) AS spend "
        f"             FROM public.{daily_table} "
        "            WHERE day BETWEEN :from_date AND :to_date "
        f"            GROUP BY {daily_id}) w ON w.entity_id = i.{id_col} "
        f"LEFT JOIN ({_rolling_metrics_sql(daily_table, daily_id)}) rm "
        f"       ON rm.entity_id = i.{id_col} "
        f"LEFT JOIN ({_rolling_lc_sql(level)}) rl ON rl.entity_id = i.{id_col} "
        # Deliberately WITHOUT decision_clause: the tiles describe every
        # verdict under the other filters, so selecting one does not
        # collapse the rest to zero and strand the user.
        #
        # roas_clause DOES apply. It narrows which entities are in
        # scope, the way account or budget level does -- it is not the
        # dimension the tiles enumerate, so honouring it keeps the tiles
        # describing the table the user is looking at.
        f"{where_sql}{roas_clause}"
    )
    counts: dict[str, DecisionSummary] = {}
    for row in await session.execute(text(summary_sql), params):
        # Same ratios the row path derives, so a tile and a row can never
        # disagree about one entity's verdict.
        d3 = (float(row.d3_lc_revenue or 0) / float(row.d3_spend)) if row.d3_spend else None
        d7 = (float(row.d7_lc_revenue or 0) / float(row.d7_spend)) if row.d7_spend else None
        verdict, _why = _decide(
            d3, d7, row.account_name,
            d3_spend=row.d3_spend, d3_ftewv=row.d3_ftewv,
            d7_spend=row.d7_spend, d7_ftewv=row.d7_ftewv)
        key = verdict or "UNRATED"
        agg = counts.setdefault(key, DecisionSummary(count=0, spend=0.0))
        agg.count += 1
        agg.spend += float(row.spend or 0)
    return RollupResponse(level=level, rows=rows, total=total,
                          decision_counts=counts)


class ScalableCreativeRow(BaseModel):
    ad_id: str
    ad_name: str | None
    spend: float
    lc_roas: float
    nc_roas: float
    cost_per_ncp: float | None
    cost_per_ftewv: float | None
    ftewv_benchmark: float


class ScalableCreativesResponse(BaseModel):
    entity_id: str
    level: str
    ads: list[ScalableCreativeRow]


@router.get("/ads-analyse/rollup/scalable-creatives",
            response_model=ScalableCreativesResponse)
@cached_analytics(until_nightly=True)
async def get_scalable_creatives(
    session: SessionDep,
    level: Literal["adset", "campaign"] = Query(...),
    entity_id: str = Query(..., description="The ad set or campaign to look inside."),
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
) -> ScalableCreativesResponse:
    """The creatives worth lifting out of an ad set before it is paused.

    Section 3 of the Meta Ads Audit & Decision Framework: killing a weak
    ad set must not kill the good creatives inside it. An ad qualifies
    only when all four gates hold -- last-click ROAS, new-customer ROAS,
    cost per new customer, cost per first-time engaged visitor.

    Same window as the table it is opened from, so the numbers here and
    the count on the row cannot disagree.
    """
    params: dict[str, object] = {
        "entity_id": entity_id,
        "to_date": to_date or date.today(),
        "from_date": from_date or ((to_date or date.today()) - timedelta(days=29)),
    }
    parent = "al.adset_id" if level == "adset" else "al.campaign_id"
    bench = ("CASE LOWER(COALESCE(al.account_name, '')) "
             + " ".join(f"WHEN '{k}' THEN {v}" for k, v in _FTEWV_BENCHMARK.items())
             + f" ELSE {_FTEWV_BENCHMARK_DEFAULT} END")
    sql = (
        "SELECT ad_id, ad_name, spend, "
        "       COALESCE(revenue, 0) / spend       AS lc_roas, "
        "       COALESCE(new_revenue, 0) / spend   AS nc_roas, "
        "       CASE WHEN ncp   > 0 THEN spend / ncp   END AS cost_per_ncp, "
        "       CASE WHEN ftewv > 0 THEN spend / ftewv END AS cost_per_ftewv, "
        "       bench AS ftewv_benchmark "
        "  FROM ( "
        "   SELECT al.ad_id, MIN(al.ad_name) AS ad_name, "
        "          SUM(i.spend) AS spend, SUM(i.ncp_count) AS ncp, "
        "          SUM(i.ftewv_count) AS ftewv, "
        f"         MAX({bench}) AS bench, "
        "          MAX(lc.revenue) AS revenue, MAX(lc.new_revenue) AS new_revenue "
        "     FROM public.insights_daily_by_ad i "
        "     JOIN public.ad_lifecycle al ON al.ad_id = i.ad_id "
        "     LEFT JOIN ( "
        "          SELECT a.matched_ad_id AS ad_id, "
        "                 SUM(a.total_price) AS revenue, "
        "                 SUM(a.total_price) FILTER (WHERE ss.kind = 'New') AS new_revenue "
        "            FROM public.shopify_order_attribution a "
        # Scoped to the window. Unscoped, this DISTINCT scanned all
        # 400,481 rows of shopify_sales and spilled to temp files on
        # EVERY rollup request, no matter which dates were picked -- the
        # single largest node in the plan, inside the subquery that was
        # 57% of the query. The attribution rows it joins to are already
        # window-filtered, so only those orders' customer kind is needed.
        #
        # Verified on a 30-day window: 19,365 of 19,365 orders still
        # resolve. The one-day margin either side is insurance for an
        # order whose sales row lands on the far side of a day boundary;
        # extra rows here cannot change a result, because the join is on
        # order_id and the attribution set is already scoped.
        "            LEFT JOIN (SELECT DISTINCT order_id, new_or_returning_customer AS kind "
        "                         FROM public.shopify_sales "
        "                        WHERE day BETWEEN (CAST(:from_date AS date) - 1) "
        "                                      AND (CAST(:to_date AS date) + 1)) ss "
        "                   ON ss.order_id = split_part(a.order_id, '/', 5) "
        "           WHERE a.matched_ad_id IS NOT NULL "
        "             AND a.created_at >= (CAST(:from_date AS date)::timestamp "
        "                                   AT TIME ZONE 'Asia/Kolkata') "
        "             AND a.created_at <  ((CAST(:to_date AS date) + 1)::timestamp "
        "                                   AT TIME ZONE 'Asia/Kolkata') "
        "           GROUP BY a.matched_ad_id) lc ON lc.ad_id = al.ad_id "
        f"    WHERE {parent} = :entity_id "
        "      AND i.day BETWEEN :from_date AND :to_date "
        "     GROUP BY al.ad_id) x "
        " WHERE spend > 0 "
        f"   AND COALESCE(revenue, 0) / spend > {_CREATIVE_SCALE_ROAS} "
        f"   AND COALESCE(new_revenue, 0) / spend > {_CREATIVE_SCALE_NC_ROAS} "
        f"   AND ncp > 0 AND spend / ncp < {_CREATIVE_SCALE_CPNCP} "
        "    AND ftewv > 0 AND spend / ftewv < bench "
        " ORDER BY spend DESC"
    )
    rows = [ScalableCreativeRow(**dict(r._mapping))
            for r in await session.execute(text(sql), params)]
    return ScalableCreativesResponse(entity_id=entity_id, level=level, ads=rows)


# ══════════════════════════════════════════════════════════════════════
# Ads Analyse -- ads launched per day
# ══════════════════════════════════════════════════════════════════════
#
# Replaces the three client-side charts that used to sit here (spend by
# category, top-10 by spend, category donut). Those were computed from
# the rows already loaded, which is one PAGE -- so they described 50-100
# ads while claiming to describe the filter set, the same defect that
# made the category tiles read "P2 analysis 3" against a real 1,768.
#
# This is a server-side aggregate over every matching ad, so the bars
# mean what they say regardless of paging.
#
# "Launched" is deliberately selectable, because the two readings differ:
#   created     -- the day the ad was built (ad_lifecycle.ad_created_time)
#   first_seen  -- the day it first actually delivered an impression
# An ad can be created and never run, so `created` counts intent and
# `first_seen` counts activity. The section's own date_field selector
# already makes that distinction for the table; this follows it.

_LAUNCH_SOURCE = {
    "created": "al.ad_created_time::date",
    "first_seen": "fs.first_seen_date",
}


class LaunchPoint(BaseModel):
    day: date
    ads: int


class LaunchesResponse(BaseModel):
    #: "created" or "first_seen" -- what the counts actually measure.
    basis: str
    points: list[LaunchPoint]
    total_ads: int


@router.get("/ads-analyse/launches", response_model=LaunchesResponse)
@cached_analytics(until_nightly=True)
async def get_ads_analyse_launches(
    session: SessionDep,
    from_date: date = Query(...),
    to_date: date = Query(...),
    basis: Literal["created", "first_seen"] = Query(default="created"),
    account_name: str | None = Query(default=None),
    category: str | None = Query(default=None),
    ad_effective_status: str | None = Query(default=None),
    search: str | None = Query(default=None),
    excl_copy: bool = Query(default=False),
) -> LaunchesResponse:
    """Ads launched per day across the window, over the whole filter set."""
    params: dict[str, object] = {"from_date": from_date, "to_date": to_date}
    where = [f"{_LAUNCH_SOURCE[basis]} BETWEEN :from_date AND :to_date"]
    if account_name:
        where.append("aps.account_name = :account_name")
        params["account_name"] = account_name
    if category:
        where.append("aps.category = :category")
        params["category"] = category
    if ad_effective_status:
        where.append("aps.ad_effective_status = :ad_effective_status")
        params["ad_effective_status"] = ad_effective_status
    if search:
        where.append("aps.ad_name ILIKE :search")
        params["search"] = f"%{search}%"
    if excl_copy:
        where.append("aps.ad_name NOT ILIKE '%copy%'")

    # first_seen comes from insights_daily_by_ad, NOT ad_insights.
    # ad_insights is one lifetime row per ad whose date_start is just the
    # window it was last fetched with -- since the all_days change that is
    # the same date for nearly every ad, so MIN(date_start) over it is not
    # a first-delivery date at all. Confirmed: it put 1,441 of 1,469 ads
    # on a single day. insights_daily_by_ad is true (ad_id, day) grain, so
    # MIN(day) is the genuine first day the ad delivered.
    #
    # Grouped once rather than probed per row -- a single scan, not the
    # per-row LATERAL that made the main row query time out.
    join_fs = (
        " JOIN (SELECT ad_id, MIN(day) AS first_seen_date"
        "         FROM insights_daily_by_ad GROUP BY ad_id) fs ON fs.ad_id = aps.ad_id"
        if basis == "first_seen" else ""
    )
    sql = (
        f"SELECT {_LAUNCH_SOURCE[basis]} AS day, COUNT(*)::int AS ads "
        "FROM ad_performance_summary aps "
        "LEFT JOIN ad_lifecycle al ON al.ad_id = aps.ad_id"
        f"{join_fs} "
        f"WHERE {' AND '.join(where)} "
        "GROUP BY 1 ORDER BY 1"
    )
    points = [LaunchPoint(**dict(r._mapping)) for r in await session.execute(text(sql), params)]
    return LaunchesResponse(
        basis=basis, points=points, total_ads=sum(p.ads for p in points)
    )


# ══════════════════════════════════════════════════════════════════════
# Ads Analyse -- multi-filter rule builder
# ══════════════════════════════════════════════════════════════════════
#
# Server-side on purpose. Evaluating these rules against the loaded rows
# would filter one PAGE while appearing to filter the dataset -- the same
# defect that had the category tiles reading "P2 analysis 3" against a
# real 1,768, and the old charts describing 50 ads as if they were 19,784.
#
# Fields and operators are whitelists mapping to fixed SQL. Values are
# always bound parameters, never interpolated, so a rule cannot reach
# past the column it names.

#: Rule field -> the column it filters. Anything absent is rejected.
_MF_FIELDS: dict[str, str] = {
    "ad_name": "aps.ad_name",
    "campaign_name": "aps.campaign_name",
    "adset_id": "aps.adset_id",
    "ad_id": "aps.ad_id",
    "category": "aps.category",
    "status": "aps.ad_effective_status",
    "account_name": "aps.account_name",
}

#: Operators that split their value on whitespace into keywords.
_MF_KEYWORD_OPS = {"contains_all", "contains_any", "contains_none"}


def _multi_filter_sql(
    rules: list[dict], join: str, params: dict[str, object],
    fields: dict[str, str] | None = None,
) -> str | None:
    """Compile the rule list into one boolean SQL expression.

    `fields` maps a rule's field name to the SQL column it filters on.
    It is a parameter because the same rule language drives two different
    grains: Ads Analyse filters ad columns, Creative Testing filters the
    per-asset rollup, and a field like "ad_name" means a different
    expression in each. Defaults to the ad-grain map.

    `join` is how the rules combine:
        and   every rule must hold
        or    at least one must hold
        nand  NOT (every rule holds)  -- complement of `and`
        nor   NOT (any rule holds)    -- complement of `or`

    The negated pair exists because "exclude" is a separate axis from
    "combine": the UI offers AND/OR between rules plus an exclude
    checkbox, and the four combinations land here. nor is the useful one
    for "none of these keywords", which `and`+exclude cannot express.

    Returns None when there is nothing to apply, so the caller can leave
    its WHERE untouched rather than appending a vacuous TRUE.
    """
    clauses: list[str] = []
    for i, rule in enumerate(rules):
        col = (fields if fields is not None else _MF_FIELDS).get(
            str(rule.get("field", ""))
        )
        op = str(rule.get("op", ""))
        raw = str(rule.get("value", "") or "").strip()
        if not col or not raw:
            continue

        if op in _MF_KEYWORD_OPS:
            words = [w for w in raw.split() if w]
            if not words:
                continue
            parts = []
            for j, w in enumerate(words):
                key = f"mf_{i}_{j}"
                params[key] = f"%{w}%"
                parts.append(f"{col} ILIKE :{key}")
            if op == "contains_all":
                clauses.append("(" + " AND ".join(parts) + ")")
            elif op == "contains_any":
                clauses.append("(" + " OR ".join(parts) + ")")
            else:  # contains_none
                clauses.append("NOT (" + " OR ".join(parts) + ")")
            continue

        key = f"mf_{i}"
        if op == "equals":
            params[key] = raw
            clauses.append(f"{col} = :{key}")
        elif op == "not_equals":
            params[key] = raw
            # IS DISTINCT FROM, not <>: a NULL column must count as
            # "not equal to X" here, and <> would drop those rows.
            clauses.append(f"{col} IS DISTINCT FROM :{key}")
        elif op == "starts_with":
            params[key] = f"{raw}%"
            clauses.append(f"{col} ILIKE :{key}")
        elif op == "ends_with":
            params[key] = f"%{raw}"
            clauses.append(f"{col} ILIKE :{key}")

    if not clauses:
        return None
    if join == "or":
        return "(" + " OR ".join(clauses) + ")"
    if join == "nand":
        return "NOT (" + " AND ".join(clauses) + ")"
    if join == "nor":
        return "NOT (" + " OR ".join(clauses) + ")"
    return "(" + " AND ".join(clauses) + ")"


# ----------------------------------------------------------------------
# Shopify Analytics -- customer acquisition, day by day.
#
# Port of the store's own ShopifyQL report:
#
#     FROM sales
#     SHOW customers, average_order_value, total_sales,
#          quantity_ordered_per_order, orders, new_customers,
#          returning_customers, returning_customer_rate,
#          total_sales_returning, total_sales_first_time, net_items_sold
#     WHERE sales_channel != 'Return Prime: Order Return'
#     GROUP BY day WITH TOTALS, PERCENT_CHANGE
#     SINCE startOfDay(-30d) UNTIL today
#     COMPARE TO previous_year_match_day_of_week
#
# Everything above is served from `shopify_sales`, which this project
# mirrors at (day, order_id, new_or_returning_customer, sales_channel).
# Three notes on the translation, because it is not one-to-one:
#
#   * `new_customers` / `returning_customers` here are ORDER counts split
#     by whether the buyer was new, which is what ShopifyQL's sales table
#     actually measures -- it has no distinct-customer metric at this
#     grain. A true distinct-customer count needs shopify_orders, which
#     is why `customers` is served from there instead.
#
#   * `net_items_sold` does not exist in the mirrored dataset;
#     `quantity_ordered` does, and is gross of returns. It is labelled
#     "units" rather than silently passed off as net.
#
#   * COMPARE TO previous_year_match_day_of_week is a self-join on
#     day - 364 (52 weeks), NOT day - 365 -- 364 keeps the weekday
#     aligned, which is the entire point of that comparison. Retail
#     demand is weekday-shaped, so comparing a Saturday to a Friday
#     would read as a swing that never happened.
# ----------------------------------------------------------------------

#: Channels that are refunds, not sales. The store's own report excludes
#: this one by name; carrying sales_channel in the mirror is what makes
#: that possible. Without it a refund day reads as negative revenue.
_RETURN_CHANNELS = ("Return Prime: Order Return",)


class ShopifyDayRow(BaseModel):
    day: date
    orders: int
    #: Distinct buyers, Shopify's own count. None only on the derived
    #: fallback (include_returns), where the order grain cannot express it.
    customers: int | None
    total_sales: float
    average_order_value: float | None
    #: net_items_sold -- NET of returns, as the original report asked.
    units: int
    #: quantity_ordered -- GROSS. Kept because it is the figure the
    #: ad-side metrics divide by, so the two are comparable side by side.
    units_gross: int
    units_per_order: float | None
    new_customers: int | None
    returning_customers: int | None
    returning_customer_rate: float | None
    total_sales_first_time: float
    total_sales_returning: float
    gross_sales: float
    discounts: float
    net_sales: float


class ShopifyTotals(BaseModel):
    orders: int
    #: DISTINCT over the whole window. The daily figures are Shopify's
    #: and exact, but distinct counts do NOT sum -- adding the 31 days of
    #: this window gives 38,220 buyers where the window itself has about
    #: 36,100, because a shopper who ordered twice in the window is
    #: counted on both days. So these two come from our own order mirror,
    #: which can be de-duplicated across the window, and
    #: `customers_coverage_pct` says how much of the window that mirror
    #: actually holds.
    customers: int | None
    returning_customers: int | None
    customers_coverage_pct: float | None
    total_sales: float
    average_order_value: float | None
    units: int
    units_gross: int
    units_per_order: float | None
    #: This one DOES sum: a shopper is new exactly once, ever, so no day
    #: can double-count them. Verified against the window figure --
    #: 26,005 summed vs 25,980 reported, the gap being today still
    #: growing after the mirror was taken.
    new_customers: int | None
    returning_customer_rate: float | None
    total_sales_first_time: float
    total_sales_returning: float
    gross_sales: float
    discounts: float
    net_sales: float


class ShopifyChannelRow(BaseModel):
    sales_channel: str
    orders: int
    total_sales: float
    share_pct: float


class ShopifyAnalyticsResponse(BaseModel):
    rows: list[ShopifyDayRow]
    #: How far each SOURCE actually reaches. The two are fetched by
    #: different jobs at different times, so on any given morning one is
    #: hours ahead of the other -- measured 2026-09-17, `sales` had 718
    #: orders for the day and the order mirror had 127, because the
    #: order fetch ran at 02:24 UTC and the sales fetch at 11:00.
    #: Without surfacing this the Customers tile reads as a collapse in
    #: customers rather than a partial day.
    #:
    #: `orders_through` is the last day the order mirror COVERS (>=99%
    #: of that day's sale orders present), not the last day it holds a
    #: row for -- one straggling order should not certify a whole day.
    sales_through: date | None
    orders_through: date | None
    #: "shopify_daily" -- every day figure is Shopify's own, mirrored
    #: from the store's report. "derived" -- include_returns was set, so
    #: the day rows are aggregated from the order grain instead and the
    #: distinct-customer metrics are unavailable.
    source: str
    totals: ShopifyTotals
    #: Same shape over the comparison window (day - 364), so the UI can
    #: show a percent change without a second round trip.
    previous: ShopifyTotals
    channels: list[ShopifyChannelRow]
    excluded_channels: list[str]


#: The store's own report, read back verbatim from the day-grain mirror
#: (ingest_shopify.py's SALES_DAILY_* -- see its comment for why three of
#: these metrics cannot be derived from the order-grain table). Every
#: figure here is Shopify's own, so the section reconciles with Shopify
#: Analytics by construction rather than by a matching derivation.
#:
#: `units` is net_items_sold, NET of returns, which is what the original
#: report asked for. The gross figure is kept alongside as units_gross
#: rather than dropped -- it is the one the ad-side metrics divide by.
_SHOPIFY_DAY_SQL = """
SELECT day,
       orders::int                             AS orders,
       customers::int                          AS customers,
       total_sales::float                      AS total_sales,
       average_order_value::float              AS average_order_value,
       net_items_sold::int                     AS units,
       quantity_ordered::int                   AS units_gross,
       quantity_ordered_per_order::float       AS units_per_order,
       new_customers::int                      AS new_customers,
       returning_customers::int                AS returning_customers,
       -- Shopify reports this as a fraction; the UI wants percent.
       (returning_customer_rate * 100)::float  AS returning_customer_rate,
       total_sales_first_time::float           AS total_sales_first_time,
       total_sales_returning::float            AS total_sales_returning,
       gross_sales::float                      AS gross_sales,
       discounts::float                        AS discounts,
       net_sales::float                        AS net_sales
  FROM shopify_sales_daily
 WHERE day BETWEEN :from_date AND :to_date
 ORDER BY day ASC
"""

#: Fallback for include_returns=true. The day-grain mirror bakes in the
#: report's own `WHERE sales_channel != 'Return Prime: Order Return'`, so
#: asking to see the refund rows means leaving Shopify's numbers behind
#: and aggregating the order-grain table instead. The response says so
#: via `source` rather than quietly serving different definitions under
#: the same labels:
#:   * units becomes GROSS quantity_ordered -- there is no net figure at
#:     order grain.
#:   * customers/new/returning would become ORDER counts, not distinct
#:     buyers. That is the error this table exists to avoid, so they come
#:     back NULL rather than wrong.
_SHOPIFY_DAY_DERIVED_SQL = """
SELECT day::date                                              AS day,
       SUM(COALESCE(orders, 0))::int                          AS orders,
       NULL::int                                              AS customers,
       SUM(COALESCE(total_sales, 0))::float                   AS total_sales,
       AVG(average_order_value)::float                        AS average_order_value,
       SUM(COALESCE(quantity_ordered, 0))::int                AS units,
       SUM(COALESCE(quantity_ordered, 0))::int                AS units_gross,
       CASE WHEN SUM(COALESCE(orders, 0)) > 0
            THEN SUM(COALESCE(quantity_ordered, 0))::float
                 / SUM(COALESCE(orders, 0)) END               AS units_per_order,
       NULL::int                                              AS new_customers,
       NULL::int                                              AS returning_customers,
       NULL::float                                            AS returning_customer_rate,
       SUM(COALESCE(total_sales, 0)) FILTER
           (WHERE new_or_returning_customer = 'New')::float   AS total_sales_first_time,
       SUM(COALESCE(total_sales, 0)) FILTER
           (WHERE new_or_returning_customer = 'Returning')::float AS total_sales_returning,
       SUM(COALESCE(gross_sales, 0))::float                   AS gross_sales,
       SUM(COALESCE(discounts, 0))::float                     AS discounts,
       SUM(COALESCE(net_sales, 0))::float                     AS net_sales
  FROM shopify_sales
 WHERE day::date BETWEEN :from_date AND :to_date
 GROUP BY day::date
 ORDER BY 1 ASC
"""

#: Sales by channel over the window -- what the exclusion is filtering,
#: made visible rather than silently applied.
_SHOPIFY_CHANNEL_SQL = """
SELECT COALESCE(sales_channel, '(none)') AS sales_channel,
       SUM(COALESCE(orders, 0))::int     AS orders,
       SUM(COALESCE(total_sales, 0))::float AS total_sales
  FROM shopify_sales
 WHERE day::date BETWEEN :from_date AND :to_date
 GROUP BY 1 ORDER BY 3 DESC
"""


#: Buyers across the WHOLE window, distinct. Summing the per-day
#: figures would count a repeat shopper once per day they ordered; over
#: 30 days that inflated the tile by about 4%. Same join and same
#: scoping as the `cust` CTE above -- see its comment for why the join
#: is on order id.
_SHOPIFY_CUSTOMERS_SQL = """
WITH so AS (
    SELECT DISTINCT order_id, new_or_returning_customer AS kind
      FROM shopify_sales
     WHERE day::date BETWEEN :from_date AND :to_date
       AND order_id IS NOT NULL
       AND (sales_channel IS NULL OR NOT (sales_channel = ANY(:excluded)))
), j AS (
    SELECT o.order_id AS found, o.customer_id, so.kind
      FROM so LEFT JOIN shopify_orders o
        ON o.order_id = 'gid://shopify/Order/' || so.order_id
)
SELECT (COUNT(DISTINCT customer_id)
        + COUNT(*) FILTER (WHERE found IS NOT NULL AND customer_id IS NULL))::int AS customers,
       (COUNT(DISTINCT customer_id) FILTER (WHERE kind = 'Returning')
        + COUNT(*) FILTER (WHERE kind = 'Returning'
                             AND found IS NOT NULL
                             AND customer_id IS NULL))::int AS returning_customers,
       COUNT(found)::float / NULLIF(COUNT(*), 0) * 100 AS coverage_pct
  FROM j
"""


def _shopify_totals(
    rows: list[ShopifyDayRow],
    customers: int | None = None,
    returning_customers: int | None = None,
    customers_coverage_pct: float | None = None,
) -> ShopifyTotals:
    """Roll the day rows up the way each metric actually reduces.

    Sums where sums are valid, a weighted mean where they are not
    (averaging an average would weight a 3-order day the same as a
    3,000-order one), and NOT AT ALL for the two distinct counts --
    `customers` and `returning_customers` are passed in from a query
    that de-duplicates across the window, because adding up daily
    distinct counts counts a repeat shopper once per day they ordered.
    """
    orders = sum(r.orders for r in rows)
    units = sum(r.units for r in rows)
    units_gross = sum(r.units_gross for r in rows)
    sales = sum(r.total_sales for r in rows)
    # A shopper is new exactly once, ever, so this one is safe to sum.
    new = sum(r.new_customers or 0 for r in rows) if any(
        r.new_customers is not None for r in rows) else None

    # Shopify's AOV is the mean of the per-ORDER values, so the window
    # figure is the daily means weighted by the orders behind each.
    aov_num = sum((r.average_order_value or 0) * r.orders for r in rows)
    aov = (aov_num / orders) if orders else None

    rate = None
    if customers and returning_customers is not None:
        # Shopify's own definition: returning buyers over all buyers,
        # NOT returning orders over all orders.
        rate = returning_customers / customers * 100

    return ShopifyTotals(
        orders=orders,
        customers=customers,
        returning_customers=returning_customers,
        customers_coverage_pct=customers_coverage_pct,
        total_sales=sales,
        average_order_value=aov,
        units=units,
        units_gross=units_gross,
        units_per_order=(units_gross / orders) if orders else None,
        new_customers=new,
        returning_customer_rate=rate,
        total_sales_first_time=sum(r.total_sales_first_time for r in rows),
        total_sales_returning=sum(r.total_sales_returning for r in rows),
        gross_sales=sum(r.gross_sales for r in rows),
        discounts=sum(r.discounts for r in rows),
        net_sales=sum(r.net_sales for r in rows),
    )


@router.get("/shopify-analytics", response_model=ShopifyAnalyticsResponse)
@cached_analytics(until_nightly=True)
async def get_shopify_analytics(
    session: SessionDep,
    from_date: date = Query(..., description="Window start (inclusive)."),
    to_date: date = Query(..., description="Window end (inclusive)."),
    include_returns: bool = Query(
        default=False,
        description="Include the Return Prime refund channel. Off by default -- "
                    "those rows are refunds and make a day read negative.",
    ),
) -> ShopifyAnalyticsResponse:
    excluded: list[str] = [] if include_returns else list(_RETURN_CHANNELS)
    params = {"from_date": from_date, "to_date": to_date, "excluded": excluded}

    # The mirrored report already has the exclusion baked in, so it can
    # only serve the default view; asking to see the refund rows drops
    # to aggregating the order grain, with three metrics unavailable.
    day_sql = _SHOPIFY_DAY_DERIVED_SQL if include_returns else _SHOPIFY_DAY_SQL
    source = "derived" if include_returns else "shopify_daily"

    rows = [
        ShopifyDayRow(**dict(r._mapping))
        for r in (await session.execute(text(day_sql), params))
    ]

    # 364 days, not 365: keeps the weekday aligned.
    span = (to_date - from_date).days
    prev_to = to_date - timedelta(days=364)
    prev_from = prev_to - timedelta(days=span)
    prev_params = {"from_date": prev_from, "to_date": prev_to, "excluded": excluded}
    prev_rows = [
        ShopifyDayRow(**dict(r._mapping))
        for r in (await session.execute(text(day_sql), prev_params))
    ]

    cust = (await session.execute(text(_SHOPIFY_CUSTOMERS_SQL), params)).one()
    prev_cust = (await session.execute(
        text(_SHOPIFY_CUSTOMERS_SQL), prev_params
    )).one()

    through = (await session.execute(text(
        "SELECT (SELECT MAX(day)::date FROM shopify_sales_daily) AS sales_through, "
        "       (SELECT MAX(created_at)::date FROM shopify_orders) AS orders_through"
    ))).one()
    sales_through = through.sales_through
    # The order mirror only matters for the two window-level distinct
    # counts now -- the day rows are Shopify's own. Report the last day
    # it actually COVERS rather than the last day it holds any row for:
    # on 2026-09-17 it held 127 of the day's 718 orders and would
    # otherwise have certified the day as complete.
    orders_through = through.orders_through
    if (cust.coverage_pct or 0) < 99.0 and orders_through:
        orders_through = min(orders_through, to_date - timedelta(days=1))

    channel_rows = (await session.execute(
        text(_SHOPIFY_CHANNEL_SQL), {"from_date": from_date, "to_date": to_date}
    )).all()
    channel_total = sum(abs(float(r.total_sales or 0)) for r in channel_rows) or 1.0
    channels = [
        ShopifyChannelRow(
            sales_channel=r.sales_channel,
            orders=int(r.orders or 0),
            total_sales=float(r.total_sales or 0),
            share_pct=abs(float(r.total_sales or 0)) / channel_total * 100,
        )
        for r in channel_rows
    ]

    return ShopifyAnalyticsResponse(
        rows=rows,
        sales_through=sales_through,
        orders_through=orders_through,
        source=source,
        totals=_shopify_totals(
            rows, cust.customers, cust.returning_customers, cust.coverage_pct),
        previous=_shopify_totals(
            prev_rows, prev_cust.customers, prev_cust.returning_customers,
            prev_cust.coverage_pct),
        channels=channels,
        excluded_channels=excluded,
    )


# ─────────────────────────────────────────────────────────────────────
# Asset Analysis — two results per asset
#
# An asset runs as a SERIES of ads. ad_asset_map already carries
# asset_id, ad_created_date and category per ad, so the whole section is
# one pass over it:
#
#     current result = the category of the newest iteration
#     first win      = the FIRST iteration that reached Winner or
#                      Incremental Winner, if any
#
# Both matter, and today only the first is visible anywhere. Measured
# 2026-10-14 over 3,450 assets: 2,149 ran more than one iteration, 869
# fell from their best, and 301 reached winner grade and then fell --
# SIF-2441-P1 won at iteration 4 of 6 and reads "Discarded" on every
# other screen in this product. That is the asset the buyer most wants
# back, and nothing surfaces it.
#
# LANES follow from the two results, and the winner lanes take
# precedence over the current result: a win is kept however the asset is
# doing now. A win at iteration 1 is a first-time winner; a win later is
# a retest that worked, which is a different and more interesting fact.
# ─────────────────────────────────────────────────────────────────────

#: Best to worst. "First win" is any iteration at rank <= 2.
#:
#: Takes the column explicitly: ad_performance_summary carries its own
#: `category`, so an unqualified one is ambiguous the moment this is
#: used in a query that joins it.
def _asset_rank(col: str) -> str:
    return f"""
  CASE {col}
    WHEN 'Incremental Winner' THEN 1
    WHEN 'Winner'             THEN 2
    WHEN 'P0 analysis'        THEN 3
    WHEN 'P1 analysis'        THEN 4
    WHEN 'P2 analysis'        THEN 5
    WHEN 'Result Awaited'     THEN 6
    WHEN 'Discarded'          THEN 7
    ELSE 8 END
"""


_ASSET_RANK = _asset_rank("category")

ASSET_LANES = [
    "Incremental Winners", "First Time Ad Winners", "Retesting Winners",
    "P0 analysis", "P1 analysis", "P2 analysis", "Result Awaited", "Discarded", "Unrated",
]

#: Everything downstream reads from this. Kept as one CTE chain rather
#: than a view so the window filter can be pushed in before the
#: row_number()s are computed -- iteration numbers must be relative to
#: the ads in scope, not to all time.
_ASSET_ROLLUP = f"""
WITH it AS (
  SELECT m.asset_id, m.ad_id, m.ad_name, m.media, m.account_name,
         m.ad_created_date, m.category, {_ASSET_RANK} AS rk,
         COALESCE(m.spend, 0) AS spend, COALESCE(m.impressions, 0) AS impressions,
         COALESCE(m.conv_value, 0) AS conv_value, COALESCE(m.ncp_count, 0) AS ncp,
         COALESCE(m.ftewv_count, 0) AS ftewv, COALESCE(m.purchases, 0) AS purchases,
         COALESCE(m.reach, 0) AS reach, m.fc_revenue, COALESCE(m.fc_orders, 0) AS fc_orders,
         pm.master_sku,
         row_number() OVER (PARTITION BY m.asset_id
                            ORDER BY m.ad_created_date ASC NULLS LAST, m.ad_id) AS iter_no,
         row_number() OVER (PARTITION BY m.asset_id
                            ORDER BY m.ad_created_date DESC NULLS LAST, m.ad_id) AS newest,
         count(*) OVER (PARTITION BY m.asset_id) AS iterations
    FROM public.ad_asset_map m
    -- One row per ad, so this cannot multiply. An asset's products are
    -- the products its ads sell.
    LEFT JOIN public.ad_product_map pm ON pm.ad_id = m.ad_id
   WHERE m.asset_id IS NOT NULL
     AND (CAST(:from_date AS date) IS NULL OR m.ad_created_date >= CAST(:from_date AS date))
     AND (CAST(:to_date   AS date) IS NULL OR m.ad_created_date <= CAST(:to_date   AS date))
),
wins AS (
  SELECT asset_id,
         min(iter_no)         AS first_win_iter,
         min(ad_created_date)  AS first_win_date
    FROM it WHERE rk <= 2 GROUP BY asset_id
),
roll AS (
  SELECT i.asset_id,
         max(i.iterations)                               AS iterations,
         max(i.media)                                    AS media,
         max(i.account_name)                             AS account_name,
         max(CASE WHEN i.newest = 1 THEN i.category END) AS newest_result,
         COALESCE(array_agg(DISTINCT i.master_sku) FILTER (WHERE i.master_sku IS NOT NULL),
                  CAST(ARRAY[] AS text[]))                AS products,
         max(CASE WHEN i.newest = 1 THEN i.ad_name END)  AS latest_ad_name,
         min(i.ad_created_date)                          AS first_tested,
         max(i.ad_created_date)                          AS last_tested,
         count(*)                                        AS ads,
         sum(i.spend)       AS spend,
         sum(i.impressions) AS impressions,
         sum(i.conv_value)  AS conv_value,
         sum(i.ncp)         AS ncp,
         sum(i.ftewv)       AS ftewv,
         sum(i.purchases)   AS purchases,
         sum(i.reach)       AS reach,
         -- People counted once across the asset's ads, from Meta
         -- (scripts/fetch_asset_reach.py). NULL unless it covers exactly
         -- the ads in this rollup: a date filter or a newly launched ad
         -- would divide these impressions by another set's reach.
         CASE WHEN max(ar.ads) = count(*) FILTER (WHERE i.impressions > 0)
              THEN max(ar.reach) END AS dedup_reach,
         -- First click is judged on the ads that HAVE first-click orders
         -- only: revenue and spend from the same ads, and fc_ads says how
         -- many of the asset's ads that is.
         count(*)          FILTER (WHERE i.fc_orders > 0) AS fc_ads,
         sum(i.fc_revenue) FILTER (WHERE i.fc_orders > 0) AS fc_revenue,
         sum(i.spend)      FILTER (WHERE i.fc_orders > 0) AS fc_spend
    FROM it i
    LEFT JOIN (SELECT asset_id, sum(ads) AS ads, sum(reach) AS reach
                 FROM public.asset_reach GROUP BY asset_id) ar ON ar.asset_id = i.asset_id
   GROUP BY i.asset_id
),
prev AS (
  -- The SAME preview source Creative Testing reads (_CT_ASSET_DATES):
  -- link_to_asset for video, link_1..creative for graphics, post_link
  -- for influencer. Reused rather than re-derived so a card here and a
  -- card there never disagree about what an asset looks like.
  SELECT asset_id, max(preview_url) AS preview_url, max(thumbnail_url) AS thumbnail_url
    FROM ({_CT_ASSET_DATES}) p GROUP BY asset_id
),
judged AS (
  SELECT r.*,
         -- The asset judged as ONE ad: the framework's rules
         -- (app/services/silver/ad_lifecycle.py) applied to the totals
         -- of all its ads. The limits are the request's, defaulting to
         -- the framework's. Below the impression floor a cheap new
         -- customer is a signal too, at its own, looser limit.
         CASE
           WHEN r.impressions >= :min_impressions
            AND (r.conv_value / NULLIF(r.spend, 0) >= :roas OR r.spend / NULLIF(r.ncp, 0) <= :ncp_cost)
            AND r.spend / NULLIF(r.ftewv, 0) <= :visit_cost   THEN 'Incremental Winner'
           WHEN r.impressions >= :min_impressions
            AND (r.conv_value / NULLIF(r.spend, 0) >= :roas OR r.spend / NULLIF(r.ncp, 0) <= :ncp_cost)
                                                              THEN 'Winner'
           WHEN r.impressions >= :min_impressions
            AND r.spend / NULLIF(r.ftewv, 0) <= :visit_cost   THEN 'P0 analysis'
           WHEN r.impressions >= :min_impressions             THEN 'P1 analysis'
           WHEN r.conv_value / NULLIF(r.spend, 0) >= :roas
             OR r.spend / NULLIF(r.ncp, 0) <= :signal_ncp_cost THEN 'P2 analysis'
           WHEN r.last_tested > CURRENT_DATE - CAST(:test_days AS integer) THEN 'Result Awaited'
           ELSE 'Discarded'
         END AS overall_result
    FROM roll r
),
shown AS (
  -- `basis` picks which verdict the whole section reads as the asset's
  -- result: its newest ad's, or the combined one. Everything downstream
  -- (lanes, verdict strip, "won, then fell") follows from this column.
  SELECT j.*, CASE WHEN CAST(:basis AS text) = 'overall' THEN j.overall_result
                   ELSE j.newest_result END AS current_result
    FROM judged j
),
laned AS (
  SELECT r.*, w.first_win_iter, w.first_win_date,
         pv.preview_url, pv.thumbnail_url,
         CASE
           WHEN r.current_result = 'Incremental Winner' THEN 'Incremental Winners'
           -- On the overall basis the lane is the combined verdict alone:
           -- a combined win on one ad is a first-time win, on several a
           -- retest that worked.
           WHEN CAST(:basis AS text) = 'overall' THEN
             CASE WHEN r.current_result <> 'Winner' THEN r.current_result
                  WHEN r.iterations = 1             THEN 'First Time Ad Winners'
                  ELSE 'Retesting Winners' END
           WHEN w.first_win_iter = 1                    THEN 'First Time Ad Winners'
           WHEN w.first_win_iter IS NOT NULL            THEN 'Retesting Winners'
           ELSE COALESCE(r.current_result, 'Unrated')
         END AS lane
    FROM shown r
    LEFT JOIN wins w  ON w.asset_id  = r.asset_id
    LEFT JOIN prev pv ON pv.asset_id = r.asset_id
)
"""

#: The filters every query below shares. `lane` is deliberately NOT here:
#: the lane counts must keep their true sizes while one lane is open,
#: exactly as creative-testing's category_counts do.
#
#: Every text parameter is CAST explicitly. asyncpg infers a parameter's
#: type from its use, and `:search IS NULL OR col ILIKE :search` gives it
#: nothing to infer from when the value is NULL -- it raises
#: AmbiguousParameterError rather than guessing. The dates already cast
#: for the same reason.
_ASSET_WHERE = """
  (CAST(:media AS text) IS NULL OR media = CAST(:media AS text))
  AND (CAST(:product AS text) IS NULL OR CAST(:product AS text) = ANY(products))
  AND (CAST(:status AS text) IS NOT NULL OR CAST(:account_name AS text) IS NULL
       OR account_name = CAST(:account_name AS text))
  -- Qualify the asset on whether ANY mapped ad is currently ACTIVE;
  -- retain all its iterations and lifetime values in the rollup either
  -- way, including paused ads. Applied before pagination and identically
  -- to the KPI/lane counts.
  --
  -- 'inactive' is the exact COMPLEMENT of 'active', not a list of paused
  -- states, which is what keeps the two filters summing to the whole.
  -- Measured 2026-10-14 across mapped ads: CAMPAIGN_PAUSED 3,403,
  -- PAUSED 2,573, ADSET_PAUSED 2,256, WITH_ISSUES 312, ARCHIVED 64, and
  -- 2,330 with no status at all against 874 ACTIVE. Enumerating the
  -- paused states would silently drop those 2,330 and every state Meta
  -- adds later; "has no active ad" cannot.
  AND (CAST(:status AS text) IS NULL
       OR (CAST(:status AS text) = 'active') = EXISTS (
       SELECT 1 FROM public.ad_asset_map active_map
       JOIN public.ad_lifecycle active_ad ON active_ad.ad_id = active_map.ad_id
       WHERE active_map.asset_id = laned.asset_id
         AND active_ad.ad_effective_status = 'ACTIVE'
         AND (CAST(:account_name AS text) IS NULL
              OR active_map.account_name = CAST(:account_name AS text))))
  AND (CAST(:search AS text) IS NULL
       OR asset_id ILIKE CAST(:search AS text)
       OR latest_ad_name ILIKE CAST(:search AS text))
  AND (CAST(:only AS text) IS NULL
       OR (CAST(:only AS text) = 'ever_won' AND first_win_iter IS NOT NULL)
       OR (CAST(:only AS text) = 'never'    AND first_win_iter IS NULL)
       OR (CAST(:only AS text) = 'won_fell' AND first_win_iter IS NOT NULL
           AND current_result NOT IN ('Winner', 'Incremental Winner')))
"""


class AssetAnalysisRow(BaseModel):
    asset_id: str
    media: str | None
    account_name: str | None
    lane: str
    #: The asset's result on the requested `basis`: what its newest
    #: iteration earned, or what all its ads earn combined.
    current_result: str | None
    #: The combined verdict, whatever the basis.
    overall_result: str | None = None
    #: The newest ad's verdict, whatever the basis.
    newest_result: str | None = None
    #: Master SKUs the asset's ads sell. Empty where none is tied to one.
    products: list[str] = []
    #: The first iteration that reached winner grade, and when. None when
    #: the asset has never won -- which is most of them.
    first_win_iter: int | None
    first_win_date: date | None
    iterations: int
    ads: int
    latest_ad_name: str | None
    first_tested: date | None
    last_tested: date | None
    spend: float
    impressions: float
    conv_value: float
    ncp: float
    ftewv: float
    purchases: float
    roas: float | None
    cost_per_ncp: float | None
    #: Lifetime impressions / reach, both summed over the asset's ads. A
    #: person reached by two of its ads counts twice, so this reads LOW.
    frequency: float | None = None
    #: Lifetime impressions over Meta's de-duplicated reach for the
    #: asset's ads: that person counts once. None where Meta's figure
    #: does not cover exactly these ads.
    dedup_frequency: float | None = None
    #: Ads with at least one first-click order -- the only ads the
    #: first-click ROAS is built from (their revenue over their spend).
    fc_ads: int = 0
    fc_roas: float | None = None
    #: Same preview source Creative Testing uses, so a card is a card.
    preview_url: str | None
    thumbnail_url: str | None


class AssetAnalysisTotals(BaseModel):
    assets: int
    ever_won: int
    #: Assets that reached winner grade and have since fallen out of it.
    #: The number this section exists to surface.
    won_then_fell: int
    spend: float
    conv_value: float
    ncp: float
    roas: float | None
    median_iterations: int


class AssetResultCount(BaseModel):
    count: int
    spend: float


class AssetAnalysisResponse(BaseModel):
    rows: list[AssetAnalysisRow]
    total: int
    totals: AssetAnalysisTotals
    #: Assets by their CURRENT result, with the spend behind each. This
    #: is the verdict strip, and it is a different cut from `lane_counts`:
    #: the lanes fold every winner into First Time / Retesting, so a
    #: winner never appears under its own verdict there. Both are wanted
    #: -- the lanes say what to work on, the verdicts say where the money
    #: currently sits.
    result_counts: dict[str, AssetResultCount]
    #: Per-lane counts under the same filters as `rows` minus `lane`
    #: itself, so every lane keeps its true size while one is open.
    lane_counts: dict[str, int]
    accounts: list[str]
    #: Every product some mapped asset can be filtered to.
    products: list[str] = []


class AssetIteration(BaseModel):
    iter_no: int
    ad_id: str
    ad_name: str | None
    campaign_name: str | None
    account_name: str | None = None
    adset_name: str | None = None
    ad_effective_status: str | None
    ad_created_date: date | None
    category: str | None
    #: True where this iteration is itself a winner-grade result.
    won: bool
    spend: float
    impressions: float
    conv_value: float
    ncp: float
    roas: float | None
    purchases: float | None = None
    ftewv: float | None = None
    link_clicks: float | None = None
    shopify_orders: float | None = None
    shopify_revenue: float | None = None
    shopify_roas: float | None = None
    gold_refreshed_at: datetime | None = None
    match_source: str | None = None
    name_conflict: bool | None = None
    reach: float | None = None
    #: None where no order has this ad as its first click.
    fc_revenue: float | None = None
    fc_orders: int | None = None
    #: Raw counts behind the benchmark scorecard (Asset Reporting).
    thruplays: float | None = None
    three_sec_plays: float | None = None
    outbound_clicks: float | None = None
    post_engagements: float | None = None
    add_to_cart: float | None = None
    #: Spend over the same days `add_to_cart` covers.
    atc_spend: float | None = None
    #: Outbound clicks and impressions over the daily table's days.
    daily_outbound_clicks: float | None = None
    daily_impressions: float | None = None


class AssetIterationsResponse(BaseModel):
    asset_id: str
    iterations: list[AssetIteration]
    #: The asset's de-duplicated reach, or None where it does not cover
    #: exactly these ads -- the reader then adds the ads' own reach.
    reach: float | None = None


def _asset_params(
    media: str | None, account_name: str | None, search: str | None,
    only: str | None, from_date: date | None, to_date: date | None,
    status: str | None = None, basis: str = "current", product: str | None = None,
    min_impressions: float = 50000, roas: float = 3.0, ncp_cost: float = 525,
    signal_ncp_cost: float = 550, visit_cost: float = 12, test_days: int = 14,
) -> dict[str, object]:
    return {
        "min_impressions": min_impressions, "roas": roas, "ncp_cost": ncp_cost,
        "signal_ncp_cost": signal_ncp_cost, "visit_cost": visit_cost, "test_days": test_days,
        "media": media,
        "account_name": account_name,
        "search": f"%{search}%" if search else None,
        "only": only,
        "from_date": from_date,
        "to_date": to_date,
        "status": status,
        "basis": basis,
        "product": product,
    }


@router.get("/asset-analysis", response_model=AssetAnalysisResponse)
@cached_analytics(until_nightly=True)
async def get_asset_analysis(
    session: SessionDep,
    from_date: date | None = Query(default=None, description="Only iterations created on or after this date."),
    to_date: date | None = Query(default=None, description="Only iterations created on or before this date."),
    lane: str | None = Query(default=None, description="One of ASSET_LANES. Does not affect `lane_counts`."),
    media: Literal["video", "graphic", "influencer"] | None = Query(default=None),
    account_name: str | None = Query(default=None),
    status: Literal["active", "inactive"] | None = Query(
        default=None,
        description="active: assets with any currently active mapped ad, "
                    "including older and zero-spend ads. inactive: the exact "
                    "complement -- assets whose every mapped ad is paused, "
                    "campaign-paused, adset-paused, archived, with issues, or "
                    "carries no status at all. The two partition the set.",
    ),
    search: str | None = Query(default=None, description="Substring of asset_id or the latest ad name."),
    only: Literal["ever_won", "won_fell", "never"] | None = Query(
        default=None,
        description="ever_won: reached winner grade at some iteration. "
                    "won_fell: reached it and has since fallen out -- the "
                    "assets whose current result hides a win. never: the rest.",
    ),
    basis: Literal["current", "overall"] = Query(
        default="current",
        description="Which verdict is the asset's result. current: its newest "
                    "ad's. overall: the framework applied to all its ads combined. "
                    "Lanes, result counts and `only` all follow it.",
    ),
    product: str | None = Query(default=None, description="Master SKU: assets with an ad selling it."),
    result: str | None = Query(
        default=None,
        description="Comma-separated results (on the requested basis) to list. "
                    "Narrows `rows` and `total` only, so `result_counts` keeps every result's size.",
    ),
    min_impressions: float = Query(default=50000, ge=0, description="Overall verdict: impressions an asset needs to win or fail."),
    roas: float = Query(default=3.0, ge=0, description="Overall verdict: ROAS that counts as selling."),
    ncp_cost: float = Query(default=525, ge=0, description="Overall verdict: cost per new customer that counts as selling."),
    signal_ncp_cost: float = Query(default=550, ge=0, description="Overall verdict: cost per new customer that is a signal below the impression floor."),
    visit_cost: float = Query(default=12, ge=0, description="Overall verdict: cost per first-time visit that counts as cheap."),
    test_days: int = Query(default=14, ge=0, le=3650, description="Overall verdict: days an asset with no signal stays Result Awaited."),
    sort: Literal["spend", "roas", "iterations", "last_tested", "ncp", "impressions"] = Query(default="spend"),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> AssetAnalysisResponse:
    params = _asset_params(media, account_name, search, only, from_date, to_date, status, basis, product,
                           min_impressions, roas, ncp_cost, signal_ncp_cost, visit_cost, test_days)
    sort_sql = {
        "impressions": "impressions DESC NULLS LAST, purchases DESC NULLS LAST",
        "spend": "spend DESC NULLS LAST",
        "roas": "(conv_value / NULLIF(spend, 0)) DESC NULLS LAST",
        "ncp": "ncp DESC NULLS LAST",
        "iterations": "iterations DESC",
        "last_tested": "last_tested DESC NULLS LAST",
    }[sort]

    rows_sql = f"""
      {_ASSET_ROLLUP}
      SELECT * FROM laned
       WHERE {_ASSET_WHERE} AND (CAST(:lane AS text) IS NULL OR lane = CAST(:lane AS text))
         AND (CAST(:result AS text) IS NULL
              OR current_result = ANY(string_to_array(CAST(:result AS text), ',')))
       ORDER BY {sort_sql}, asset_id
       LIMIT :limit OFFSET :offset
    """
    res = await session.execute(text(rows_sql), {**params, "lane": lane, "result": result, "limit": limit, "offset": offset})
    rows: list[AssetAnalysisRow] = []
    for r in res.mappings():
        spend = float(r["spend"] or 0)
        ncp = float(r["ncp"] or 0)
        conv = float(r["conv_value"] or 0)
        rows.append(AssetAnalysisRow(
            asset_id=r["asset_id"], media=r["media"], account_name=r["account_name"],
            lane=r["lane"], current_result=r["current_result"],
            overall_result=r["overall_result"], newest_result=r["newest_result"], products=list(r["products"] or []),
            first_win_iter=r["first_win_iter"], first_win_date=r["first_win_date"],
            iterations=int(r["iterations"] or 0), ads=int(r["ads"] or 0),
            latest_ad_name=r["latest_ad_name"],
            first_tested=r["first_tested"], last_tested=r["last_tested"],
            spend=spend, impressions=float(r["impressions"] or 0), conv_value=conv,
            ncp=ncp, ftewv=float(r["ftewv"] or 0), purchases=float(r["purchases"] or 0),
            roas=(conv / spend) if spend else None,
            cost_per_ncp=(spend / ncp) if ncp else None,
            frequency=float(r["impressions"] or 0) / float(r["reach"]) if r["reach"] else None,
            dedup_frequency=float(r["impressions"] or 0) / float(r["dedup_reach"]) if r["dedup_reach"] else None,
            fc_ads=int(r["fc_ads"] or 0),
            fc_roas=float(r["fc_revenue"] or 0) / float(r["fc_spend"]) if r["fc_spend"] else None,
            preview_url=r["preview_url"], thumbnail_url=r["thumbnail_url"],
        ))

    # Counts and totals ignore `lane`, so the lanes keep their real sizes
    # while one of them is selected.
    agg_sql = f"""
      {_ASSET_ROLLUP}
      SELECT lane, count(*) AS n,
             sum(spend) AS spend, sum(conv_value) AS conv_value, sum(ncp) AS ncp,
             count(*) FILTER (WHERE first_win_iter IS NOT NULL) AS ever_won,
             count(*) FILTER (WHERE first_win_iter IS NOT NULL
                              AND current_result NOT IN ('Winner','Incremental Winner')) AS won_fell,
             percentile_disc(0.5) WITHIN GROUP (ORDER BY iterations) AS med_iter
        FROM laned WHERE {_ASSET_WHERE}
       GROUP BY GROUPING SETS ((lane), ())
    """
    agg = (await session.execute(text(agg_sql), params)).mappings().all()

    # Same filters, grouped by the asset's current result rather than by
    # lane. Ignores `lane` for the same reason the lane counts do.
    res_sql = f"""
      {_ASSET_ROLLUP}
      SELECT current_result, count(*) AS n, sum(spend) AS spend
        FROM laned WHERE {_ASSET_WHERE}
       GROUP BY current_result
    """
    result_counts = {
        r["current_result"]: AssetResultCount(
            count=int(r["n"] or 0), spend=float(r["spend"] or 0))
        for r in (await session.execute(text(res_sql), params)).mappings()
        if r["current_result"]
    }
    lane_counts = {ln: 0 for ln in ASSET_LANES}
    total = ever_won = won_fell = 0
    spend_t = conv_t = ncp_t = 0.0
    median_iterations = 0
    for a in agg:
        if a["lane"] is None:
            # Median of all matching assets, not a median of lane medians.
            median_iterations = int(a["med_iter"] or 0)
            continue
        lane_counts[a["lane"]] = int(a["n"] or 0)
        total += int(a["n"] or 0)
        ever_won += int(a["ever_won"] or 0)
        won_fell += int(a["won_fell"] or 0)
        spend_t += float(a["spend"] or 0)
        conv_t += float(a["conv_value"] or 0)
        ncp_t += float(a["ncp"] or 0)

    accounts = [
        r[0] for r in (await session.execute(text(
            "SELECT DISTINCT account_name FROM public.ad_asset_map "
            "WHERE account_name IS NOT NULL ORDER BY 1"))).all()
    ]

    return AssetAnalysisResponse(
        rows=rows,
        total=(sum(c.count for k, c in result_counts.items() if k in result.split(",")) if result
               else lane_counts.get(lane, 0) if lane else total),
        totals=AssetAnalysisTotals(
            assets=total, ever_won=ever_won, won_then_fell=won_fell,
            spend=spend_t, conv_value=conv_t, ncp=ncp_t,
            roas=(conv_t / spend_t) if spend_t else None,
            median_iterations=median_iterations,
        ),
        lane_counts=lane_counts,
        result_counts=result_counts,
        accounts=accounts,
        products=[
            r[0] for r in (await session.execute(text(
                "SELECT DISTINCT pm.master_sku FROM public.ad_asset_map m "
                "JOIN public.ad_product_map pm ON pm.ad_id = m.ad_id "
                "WHERE m.asset_id IS NOT NULL AND pm.master_sku IS NOT NULL ORDER BY 1"))).all()
        ],
    )


@router.get("/asset-analysis/{asset_id}/iterations", response_model=AssetIterationsResponse)
@cached_analytics(until_nightly=True)
async def get_asset_iterations(
    session: SessionDep,
    asset_id: str,
) -> AssetIterationsResponse:
    """Every ad this asset has run, in order, with the result it earned.

    Deliberately NOT windowed: the point of opening an asset is to see
    where it won and what happened after, and a window that cuts off
    iteration 4 hides exactly that.
    """
    sql = f"""
      SELECT m.ad_id, m.ad_name, COALESCE(al.campaign_name, aps.campaign_name) AS campaign_name,
             al.ad_effective_status, m.account_name, COALESCE(al.adset_name, aps.adset_name) AS adset_name,
             m.ad_created_date, m.category, {_asset_rank("m.category")} AS rk,
             COALESCE(m.spend, 0) AS spend, COALESCE(m.impressions, 0) AS impressions,
             COALESCE(m.conv_value, 0) AS conv_value, COALESCE(m.ncp_count, 0) AS ncp,
             m.purchases, m.ftewv_count AS ftewv, m.link_clicks, m.match_source, m.name_conflict,
             m.reach, m.fc_revenue, m.fc_orders,
             m.thruplays, m.three_sec_plays, m.outbound_clicks, m.post_engagements,
             atc.add_to_cart, atc.atc_spend, atc.daily_outbound_clicks, atc.daily_impressions,
             -- The asset's de-duplicated reach, the same on every row.
             (SELECT sum(ar.reach) FROM public.asset_reach ar WHERE ar.asset_id = m.asset_id) AS asset_reach,
             (SELECT sum(ar.ads)   FROM public.asset_reach ar WHERE ar.asset_id = m.asset_id) AS asset_reach_ads,
             aps.shopify_orders, aps.shopify_revenue, aps.shopify_roas, aps.gold_refreshed_at,
             row_number() OVER (ORDER BY m.ad_created_date ASC NULLS LAST, m.ad_id) AS iter_no
        FROM public.ad_asset_map m
        LEFT JOIN public.ad_lifecycle al ON al.ad_id = m.ad_id
        LEFT JOIN public.ad_performance_summary aps ON aps.ad_id = m.ad_id
        -- Add to cart is not on the map, and the map's outbound clicks
        -- are far short of the daily ones. The daily table starts later
        -- than some ads, so its own spend and impressions go with them:
        -- each rate must divide like by like. One index scan per ad, one
        -- asset only.
        LEFT JOIN LATERAL (
          SELECT sum(d.add_to_cart) AS add_to_cart, sum(d.spend) AS atc_spend,
                 sum(d.outbound_clicks) AS daily_outbound_clicks,
                 sum(d.impressions) AS daily_impressions
            FROM public.insights_daily_by_ad d WHERE d.ad_id = m.ad_id
        ) atc ON true
       WHERE m.asset_id = :asset_id
       ORDER BY iter_no
    """
    res = await session.execute(text(sql), {"asset_id": asset_id})
    out: list[AssetIteration] = []
    stored: dict[str, object] = {}
    for r in res.mappings():
        stored = {"reach": r.get("asset_reach"), "reach_ads": r.get("asset_reach_ads")}
        spend = float(r["spend"] or 0)
        conv = float(r["conv_value"] or 0)
        out.append(AssetIteration(
            iter_no=int(r["iter_no"]), ad_id=r["ad_id"], ad_name=r["ad_name"],
            campaign_name=r["campaign_name"], ad_effective_status=r["ad_effective_status"],
            account_name=r["account_name"], adset_name=r["adset_name"],
            ad_created_date=r["ad_created_date"], category=r["category"],
            won=int(r["rk"] or 9) <= 2,
            spend=spend, impressions=float(r["impressions"] or 0), conv_value=conv,
            ncp=float(r["ncp"] or 0),
            roas=(conv / spend) if spend else None,
            purchases=r["purchases"], ftewv=r["ftewv"], link_clicks=r["link_clicks"],
            shopify_orders=r["shopify_orders"], shopify_revenue=r["shopify_revenue"],
            shopify_roas=r["shopify_roas"], gold_refreshed_at=r["gold_refreshed_at"],
            match_source=r["match_source"], name_conflict=r["name_conflict"],
            reach=r["reach"], fc_revenue=r["fc_revenue"], fc_orders=r["fc_orders"],
            thruplays=r["thruplays"], three_sec_plays=r["three_sec_plays"],
            outbound_clicks=r["outbound_clicks"], post_engagements=r["post_engagements"],
            add_to_cart=r["add_to_cart"], atc_spend=r["atc_spend"],
            daily_outbound_clicks=r["daily_outbound_clicks"], daily_impressions=r["daily_impressions"],
        ))
    delivered = sum(1 for ad in out if ad.impressions > 0)
    return AssetIterationsResponse(
        asset_id=asset_id, iterations=out,
        reach=float(stored["reach"]) if stored.get("reach") and stored.get("reach_ads") == delivered else None,
    )


# ----------------------------------------------------------------------
# Campaign tracker -- is each campaign still being given new creative?
# ----------------------------------------------------------------------

#: The question this answers is NOT "how is this campaign performing" --
#: every other section covers that. It is "has anyone added new ads to it
#: lately, or is it spending on the same creative it had a month ago".
#:
#: So the row is structural (counts of ad sets and ads) plus one date
#: (the newest ad's created_time) plus enough spend to tell a live
#: campaign from a dormant one. A campaign spending real money whose
#: newest ad is weeks old is the thing worth seeing, and nothing in the
#: dashboard showed it before.
_CAMPAIGN_TRACKER_SQL = """
WITH adsets AS (
  SELECT campaign_id,
         count(*)                                                   AS adsets,
         count(*) FILTER (WHERE adset_effective_status = 'ACTIVE')  AS adsets_active,
         max(created_time)                                          AS newest_adset
    FROM public.meta_adsets GROUP BY campaign_id
), ads AS (
  SELECT campaign_id,
         count(*)                                                     AS ads,
         count(*) FILTER (WHERE ad_effective_status = 'ACTIVE')        AS ads_active,
         count(*) FILTER (WHERE created_time >= now() - interval  '7 days') AS ads_added_7d,
         count(*) FILTER (WHERE created_time >= now() - interval '30 days') AS ads_added_30d,
         max(created_time)                                            AS newest_ad
    FROM public.meta_ads GROUP BY campaign_id
), spend AS (
  -- Joined through meta_ads because insights_daily_by_ad has no
  -- campaign_id of its own. Seven days is enough to separate a live
  -- campaign from a paused one without widening the scan.
  SELECT a.campaign_id, SUM(i.spend) AS spend_7d
    FROM public.insights_daily_by_ad i
    JOIN public.meta_ads a ON a.ad_id = i.ad_id
   WHERE i.day >= (now() AT TIME ZONE 'Asia/Kolkata')::date - 7
   GROUP BY a.campaign_id
)
SELECT c.campaign_id,
       c.campaign_name,
       c.campaign_effective_status                      AS status,
       c.objective,
       c.account_name,
       COALESCE(s.adsets, 0)                            AS adsets,
       COALESCE(s.adsets_active, 0)                     AS adsets_active,
       COALESCE(a.ads, 0)                               AS ads,
       COALESCE(a.ads_active, 0)                        AS ads_active,
       COALESCE(a.ads_added_7d, 0)                      AS ads_added_7d,
       COALESCE(a.ads_added_30d, 0)                     AS ads_added_30d,
       a.newest_ad::date                                AS newest_ad,
       s.newest_adset::date                             AS newest_adset,
       ((now() AT TIME ZONE 'Asia/Kolkata')::date - a.newest_ad::date)
                                                        AS days_since_new_ad,
       COALESCE(sp.spend_7d, 0)::float                  AS spend_7d
  FROM public.meta_campaigns c
  LEFT JOIN adsets s ON s.campaign_id = c.campaign_id
  LEFT JOIN ads    a ON a.campaign_id = c.campaign_id
  LEFT JOIN spend sp ON sp.campaign_id = c.campaign_id
"""

_CAMPAIGN_TRACKER_SORTS = {
    "days_since_new_ad": "days_since_new_ad",
    "ads_added_7d": "ads_added_7d",
    "ads_added_30d": "ads_added_30d",
    "ads": "ads",
    "ads_active": "ads_active",
    "adsets": "adsets",
    "adsets_active": "adsets_active",
    "spend_7d": "spend_7d",
    "newest_ad": "newest_ad",
}


class CampaignTrackerRow(BaseModel):
    campaign_id: str
    campaign_name: str
    status: str | None
    objective: str | None
    account_name: str | None
    adsets: int
    adsets_active: int
    ads: int
    ads_active: int
    #: Ads whose created_time falls in the trailing window. This is a
    #: CREATION count, not a delivery count: an ad made today that has
    #: not spent yet still counts, which is the point.
    ads_added_7d: int
    ads_added_30d: int
    #: None where the campaign has no ads at all -- a dash, not a zero.
    newest_ad: date | None
    newest_adset: date | None
    days_since_new_ad: int | None
    spend_7d: float


class CampaignTrackerResponse(BaseModel):
    rows: list[CampaignTrackerRow]
    total: int
    #: Campaigns matching the filters before the limit.
    matched: int
    #: Headline counts over the FILTERED population, not the page.
    campaigns: int
    ads_added_7d: int
    ads_added_30d: int
    #: Campaigns that spent in the last 7 days and whose newest ad is
    #: older than `stale_days`. The number the section exists for.
    stale_spending: int
    stale_days: int
    as_of: date


@router.get("/campaign-tracker", response_model=CampaignTrackerResponse)
@cached_analytics(until_nightly=True)
async def get_campaign_tracker(
    session: SessionDep,
    status: str = Query(default="ACTIVE",
                        description="Campaign effective status, or 'all'."),
    account: str | None = Query(default=None, description="Exact account_name."),
    search: str | None = Query(default=None, max_length=120),
    stale_days: int = Query(default=14, ge=1, le=365,
                            description="A campaign counts as stale when it spent in "
                                        "the last 7 days and its newest ad is older "
                                        "than this."),
    only_stale: bool = Query(default=False),
    sort: str = Query(default="days_since_new_ad",
                      description="One of " + ", ".join(_CAMPAIGN_TRACKER_SORTS)),
    direction: Literal["desc", "asc"] = Query(default="desc"),
    limit: int = Query(default=200, ge=1, le=2000),
) -> CampaignTrackerResponse:
    """Campaign structure and creative refresh, one row per campaign.

    Counts come from the Silver entity tables (`meta_campaigns`,
    `meta_adsets`, `meta_ads`), so they are current as of the last
    `silver_meta_entities` run, not live from Meta.
    """
    if sort not in _CAMPAIGN_TRACKER_SORTS:
        raise HTTPException(400, f"sort must be one of {sorted(_CAMPAIGN_TRACKER_SORTS)}")

    where: list[str] = []
    params: dict[str, object] = {"limit": limit, "stale_days": stale_days}
    if status and status.lower() != "all":
        where.append("status = :status")
        params["status"] = status.upper()
    if account:
        where.append("account_name = :account")
        params["account"] = account
    if search:
        where.append("campaign_name ILIKE :search")
        params["search"] = f"%{search}%"
    # Spent recently AND has not been given a new ad since stale_days.
    stale_expr = ("(spend_7d > 0 AND (days_since_new_ad IS NULL "
                  "OR days_since_new_ad > :stale_days))")
    if only_stale:
        where.append(stale_expr)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    order_by = (f"{_CAMPAIGN_TRACKER_SORTS[sort]} "
                f"{'ASC' if direction == 'asc' else 'DESC'} NULLS LAST")

    rows_result = await session.execute(text(f"""
        WITH base AS ({_CAMPAIGN_TRACKER_SQL}), filtered AS (
          SELECT * FROM base {where_sql}
        )
        SELECT *,
               COUNT(*)            OVER ()::int AS _matched,
               SUM(ads_added_7d)   OVER ()::int AS _added_7d,
               SUM(ads_added_30d)  OVER ()::int AS _added_30d,
               COUNT(*) FILTER (WHERE {stale_expr}) OVER ()::int AS _stale
          FROM filtered
         ORDER BY {order_by}, campaign_name
         LIMIT :limit
    """), params)
    raw = [dict(r._mapping) for r in rows_result]

    head = raw[0] if raw else {}
    meta_keys = ("_matched", "_added_7d", "_added_30d", "_stale")
    rows = [CampaignTrackerRow(**{k: v for k, v in r.items() if k not in meta_keys})
            for r in raw]
    today = (await session.execute(
        text("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date"))).scalar()

    return CampaignTrackerResponse(
        rows=rows,
        total=len(rows),
        matched=int(head.get("_matched") or 0),
        campaigns=int(head.get("_matched") or 0),
        ads_added_7d=int(head.get("_added_7d") or 0),
        ads_added_30d=int(head.get("_added_30d") or 0),
        stale_spending=int(head.get("_stale") or 0),
        stale_days=stale_days,
        as_of=today,
    )


# ----------------------------------------------------------------------
# Meta Hypothesis -- the team's own experiment register
# ----------------------------------------------------------------------

#: Meta exposes no notion of an experiment, so the team's sheet IS the
#: register and this section reads it back with its own headers intact.
#: scripts/ingest_meta_hypotheses.py mirrors it into
#: public.meta_hypothesis_tests and resolves each test's campaign or ad
#: set name where it can.
#:
#: Only about a third resolve -- 32 of 102, measured 2026-10-27 -- because
#: the name column is hand-typed and drifts from Meta. That is reported
#: rather than hidden: an unmatched test is still a real test, and
#: dropping it would make the register look smaller than it is.
#: The campaign being analysed plus the ones it is compared with.
_CAMPAIGN_ANALYSIS_MAX = 5

#: Each query returns rows at (campaign, ad set, day) grain; Python folds
#: them into totals, a daily series and an ad set table. Last click uses
#: shopify_order_attribution.matched_campaign_id, the mapping Ads Analyse
#: uses, so the two pages agree. First click is GA4's first ad, so it only
#: covers orders GA4 saw.
_CAMPAIGN_ANALYSIS_SQL = {
    "meta": """
SELECT a.campaign_id, a.adset_id, i.day,
       SUM(i.spend)::float AS spend, SUM(i.impressions)::float AS impressions,
       -- Link clicks, as Ads Analyse counts them; `clicks` alone is empty.
       SUM(COALESCE(i.outbound_clicks, i.clicks))::float AS clicks,
       SUM(i.purchases)::float AS purchases,
       SUM(i.conv_value)::float AS conv_value, SUM(i.ncp_count)::float AS ncp
  FROM public.insights_daily_by_ad i
  JOIN public.meta_ads a ON a.ad_id = i.ad_id
 WHERE a.campaign_id = ANY(:ids) AND i.day BETWEEN :wf AND :wt
 GROUP BY 1, 2, 3""",
    "lc": """
SELECT o.matched_campaign_id AS campaign_id, a.adset_id,
       (o.created_at AT TIME ZONE 'Asia/Kolkata')::date AS day,
       COUNT(*)::float AS lc_orders, SUM(o.total_price)::float AS lc_revenue,
       COUNT(*) FILTER (WHERE oct.is_new_customer)::float AS lc_new_orders,
       COALESCE(SUM(o.total_price) FILTER (WHERE oct.is_new_customer), 0)::float
         AS lc_new_revenue
  FROM public.shopify_order_attribution o
  LEFT JOIN public.meta_ads a ON a.ad_id = o.matched_ad_id
  LEFT JOIN public.order_customer_type oct ON oct.order_id = o.order_id
 WHERE o.matched_campaign_id = ANY(:ids)
   AND o.created_at >= (CAST(:wf AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')
   AND o.created_at <  ((CAST(:wt AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
 GROUP BY 1, 2, 3""",
    # The tables behind shopify_order_clicks; the view scans every order.
    # Per-ad lookups into GA4 (OFFSET 0 keeps the planner from turning them
    # into a merge join over GA4's whole first-ad index), then the window's
    # orders from shopify_order_attribution, which carries Shopify's revenue
    # and time for every order and is far narrower than shopify_orders.
    "fc": """
WITH fc AS MATERIALIZED (
  SELECT g.transaction_id, a.campaign_id, a.adset_id
    FROM public.meta_ads a
    CROSS JOIN LATERAL (SELECT transaction_id FROM public.ga4_order_attribution
                         WHERE first_ad_id = a.ad_id OFFSET 0) g
   WHERE a.campaign_id = ANY(:ids)
), w AS MATERIALIZED (
  SELECT name, created_at, total_price FROM public.shopify_order_attribution
   WHERE created_at >= (CAST(:wf AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')
     AND created_at <  ((CAST(:wt AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
)
SELECT fc.campaign_id, fc.adset_id, (w.created_at AT TIME ZONE 'Asia/Kolkata')::date AS day,
       COUNT(*)::float AS fc_orders, SUM(w.total_price)::float AS fc_revenue
  FROM fc JOIN w ON w.name = fc.transaction_id
 GROUP BY 1, 2, 3""",
}


class CampaignMetrics(BaseModel):
    """Additive counts only; the page derives ROAS, CTR, CPM and the rest."""
    spend: float = 0
    impressions: float = 0
    clicks: float = 0
    purchases: float = 0
    conv_value: float = 0
    ncp: float = 0
    lc_orders: float = 0
    lc_revenue: float = 0
    lc_new_orders: float = 0
    lc_new_revenue: float = 0
    fc_orders: float = 0
    fc_revenue: float = 0


class CampaignDay(CampaignMetrics):
    day: date


class CampaignAdset(CampaignMetrics):
    adset_id: str | None
    adset_name: str | None = None
    status: str | None = None


class CampaignAnalysis(BaseModel):
    campaign_id: str
    campaign_name: str | None = None
    status: str | None = None
    objective: str | None = None
    account_name: str | None = None
    bid_strategy: str | None = None
    daily_budget: float | None = None
    lifetime_budget: float | None = None
    created: date | None = None
    totals: CampaignMetrics
    daily: list[CampaignDay]
    adsets: list[CampaignAdset]


class CampaignAnalysisResponse(BaseModel):
    from_date: date
    to_date: date
    campaigns: list[CampaignAnalysis]


@router.get("/campaign-tracker/analysis", response_model=CampaignAnalysisResponse)
@cached_analytics(until_nightly=True)
async def get_campaign_analysis(
    session: SessionDep,
    campaign_ids: str = Query(..., description="Comma-separated campaign ids; the first "
                                                "is the one analysed, the rest compared."),
    from_date: date | None = Query(default=None, description="Defaults to 29 days before to_date."),
    to_date: date | None = Query(default=None, description="Defaults to yesterday (IST): "
                                                            "Meta lands a day in arrears."),
) -> CampaignAnalysisResponse:
    """Meta, last-click and first-click figures for up to five campaigns,
    as totals, by day and by ad set, over one window."""
    ids = list(dict.fromkeys(x.strip() for x in campaign_ids.split(",") if x.strip().isdigit()))
    if not ids or len(ids) > _CAMPAIGN_ANALYSIS_MAX:
        raise HTTPException(400, f"campaign_ids takes 1 to {_CAMPAIGN_ANALYSIS_MAX} numeric ids")
    if to_date is None:
        to_date = datetime.now(timezone(timedelta(hours=5, minutes=30))).date() - timedelta(days=1)
    if from_date is None:
        from_date = to_date - timedelta(days=29)
    if from_date > to_date:
        raise HTTPException(400, "from_date is after to_date")
    params = {"ids": ids, "wf": from_date, "wt": to_date}

    info = {r["campaign_id"]: r for r in (await session.execute(text("""
        SELECT campaign_id, campaign_name, campaign_effective_status AS status, objective,
               account_name, bid_strategy, daily_budget::float AS daily_budget,
               lifetime_budget::float AS lifetime_budget, created_time::date AS created
          FROM public.meta_campaigns WHERE campaign_id = ANY(:ids)"""), params)).mappings()}
    adset_info = {r["adset_id"]: r for r in (await session.execute(text("""
        SELECT adset_id, adset_name, adset_effective_status AS status
          FROM public.meta_adsets WHERE campaign_id = ANY(:ids)"""), params)).mappings()}

    metric_names = tuple(CampaignMetrics.model_fields)
    totals: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    daily: dict[str, dict] = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
    adsets: dict[str, dict] = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
    for sql in _CAMPAIGN_ANALYSIS_SQL.values():
        for r in (await session.execute(text(sql), params)).mappings():
            c = r["campaign_id"]
            for bucket in (totals[c], daily[c][r["day"]], adsets[c][r["adset_id"]]):
                for m in metric_names:
                    if m in r:
                        bucket[m] += r[m] or 0

    campaigns = []
    for c in ids:
        meta = info.get(c, {})
        campaigns.append(CampaignAnalysis(
            campaign_id=c,
            **{k: meta.get(k) for k in ("campaign_name", "status", "objective", "account_name",
                                        "bid_strategy", "daily_budget", "lifetime_budget", "created")},
            totals=CampaignMetrics(**totals[c]),
            daily=[CampaignDay(day=d, **v) for d, v in sorted(daily[c].items())],
            adsets=sorted(
                (CampaignAdset(adset_id=a, adset_name=adset_info.get(a, {}).get("adset_name"),
                               status=adset_info.get(a, {}).get("status"), **v)
                 for a, v in adsets[c].items()),
                key=lambda x: -x.spend),
        ))
    return CampaignAnalysisResponse(from_date=from_date, to_date=to_date, campaigns=campaigns)


_HYPOTHESIS_SQL = """
SELECT id, source, row_index, test_date, test_date_parsed, month_of_testing, test_category,
       hypothesis_code, hypothesis, test_status, primary_kpi, success_criteria,
       test_threshold, confidence_interval, supporting_metrics, budget_per_day,
       launch_date, launch_date_parsed, ad_account, entity_raw, entity_names,
       matched_level, matched_id, matched_name, completion_date,
       completion_date_parsed, total_ad_spend, performance_summary,
       insight_audience, insight_creative, insight_extra, kpi_change,
       outcome_next_steps, detail_link, test_result, ingested_at
  FROM public.meta_hypothesis_tests
"""

_HYPOTHESIS_SORTS = {
    "row_index": "row_index",
    "launch_date": "launch_date_parsed",
    "test_date": "test_date_parsed",
    "completion_date": "completion_date_parsed",
    "test_category": "test_category",
    "test_status": "test_status",
    "test_result": "test_result",
}


class HypothesisRow(BaseModel):
    """One test, with the sheet's own fields.

    Every text field is passed through as written. The sheet mixes
    '26-Sep-2024', '26/10/2024' and '8-2026' in its date columns, so the
    raw string is always kept and `*_parsed` carries a real date ONLY
    where the format was unambiguous.
    """
    #: The register's own key. row_index is the SHEET's line number and
    #: is null on anything entered from the dashboard, so it cannot be the
    #: identity -- `id` is.
    id: int
    #: 'sheet' | 'dashboard'.
    source: str
    row_index: int | None
    test_date: str | None
    test_date_parsed: date | None
    month_of_testing: str | None
    test_category: str | None
    hypothesis_code: str | None
    hypothesis: str | None
    test_status: str | None
    primary_kpi: str | None
    success_criteria: str | None
    test_threshold: str | None
    confidence_interval: str | None
    supporting_metrics: str | None
    budget_per_day: str | None
    launch_date: str | None
    launch_date_parsed: date | None
    ad_account: str | None
    #: The name cell as typed; `entity_names` splits a multi-line cell.
    entity_raw: str | None
    entity_names: list[str] | None
    #: 'campaign' | 'adset' | 'campaign~' | 'adset~' (~ = fuzzy), or None
    #: where the typed name matches nothing in Meta.
    matched_level: str | None
    matched_id: str | None
    matched_name: str | None
    completion_date: str | None
    completion_date_parsed: date | None
    total_ad_spend: str | None
    performance_summary: str | None
    insight_audience: str | None
    insight_creative: str | None
    insight_extra: str | None
    kpi_change: str | None
    outcome_next_steps: str | None
    detail_link: str | None
    test_result: str | None
    #: Null on a dashboard row: it was typed here, not ingested.
    ingested_at: datetime | None


class HypothesisResponse(BaseModel):
    rows: list[HypothesisRow]
    total: int
    matched: int
    #: Counts over the FILTERED population, for the facet controls.
    by_category: dict[str, int]
    by_status: dict[str, int]
    by_result: dict[str, int]
    #: Tests whose typed name resolves to a live Meta entity.
    resolved: int
    sheet_rows: int
    #: How many of `sheet_rows` were entered here rather than synced.
    dashboard_rows: int
    ingested_at: datetime | None


@router.get("/meta-hypotheses", response_model=HypothesisResponse)
@cached_analytics(ttl=600.0)
async def get_meta_hypotheses(
    session: SessionDep,
    category: str | None = Query(default=None),
    status: str | None = Query(default=None),
    result: str | None = Query(default=None),
    account: str | None = Query(default=None),
    search: str | None = Query(default=None, max_length=160),
    only_matched: bool = Query(default=False,
                               description="Only tests whose name resolves to a Meta entity."),
    sort: str = Query(default="launch_date",
                      description="One of " + ", ".join(_HYPOTHESIS_SORTS)),
    direction: Literal["desc", "asc"] = Query(default="desc"),
    limit: int = Query(default=250, ge=1, le=1000),
) -> HypothesisResponse:
    """The hypothesis register, as the team records it."""
    if sort not in _HYPOTHESIS_SORTS:
        raise HTTPException(400, f"sort must be one of {sorted(_HYPOTHESIS_SORTS)}")

    where: list[str] = []
    params: dict[str, object] = {"limit": limit}
    for field, value in (("test_category", category), ("test_status", status),
                         ("test_result", result), ("ad_account", account)):
        if value:
            where.append(f"{field} = :{field}")
            params[field] = value
    if search:
        # Across the fields someone would actually search by.
        where.append("(hypothesis ILIKE :search OR hypothesis_code ILIKE :search "
                     "OR entity_raw ILIKE :search OR primary_kpi ILIKE :search "
                     "OR outcome_next_steps ILIKE :search)")
        params["search"] = f"%{search}%"
    if only_matched:
        where.append("matched_level IS NOT NULL")
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    order_by = (f"{_HYPOTHESIS_SORTS[sort]} "
                f"{'ASC' if direction == 'asc' else 'DESC'} NULLS LAST")

    rows_result = await session.execute(text(
        f"WITH base AS ({_HYPOTHESIS_SQL}) "
        f"SELECT *, COUNT(*) OVER ()::int AS _matched FROM base {where_sql} "
        f"ORDER BY {order_by}, row_index NULLS LAST, id LIMIT :limit"), params)
    raw = [dict(r._mapping) for r in rows_result]
    matched = int(raw[0]["_matched"]) if raw else 0
    rows = [HypothesisRow(**{k: v for k, v in r.items() if k != "_matched"}) for r in raw]

    # Facet counts over the whole register, so the controls do not change
    # their options as you filter.
    facets = (await session.execute(text("""
        SELECT 'category' AS kind, COALESCE(test_category, '(blank)') AS key, COUNT(*)::int AS n
          FROM public.meta_hypothesis_tests GROUP BY 1, 2
        UNION ALL
        SELECT 'status', COALESCE(test_status, '(blank)'), COUNT(*)::int
          FROM public.meta_hypothesis_tests GROUP BY 1, 2
        UNION ALL
        SELECT 'result', COALESCE(test_result, '(blank)'), COUNT(*)::int
          FROM public.meta_hypothesis_tests GROUP BY 1, 2
    """))).mappings().all()

    head = (await session.execute(text("""
        SELECT COUNT(*)::int AS sheet_rows,
               COUNT(*) FILTER (WHERE matched_level IS NOT NULL)::int AS resolved,
               COUNT(*) FILTER (WHERE source = 'dashboard')::int AS dashboard_rows,
               MAX(ingested_at) AS ingested_at
          FROM public.meta_hypothesis_tests"""))).mappings().one()

    def facet(kind: str) -> dict[str, int]:
        return {f["key"]: f["n"] for f in facets if f["kind"] == kind}

    return HypothesisResponse(
        rows=rows, total=len(rows), matched=matched,
        by_category=facet("category"), by_status=facet("status"),
        by_result=facet("result"),
        resolved=head["resolved"], sheet_rows=head["sheet_rows"],
        dashboard_rows=head["dashboard_rows"],
        ingested_at=head["ingested_at"],
    )


# ----------------------------------------------------------------------
# Meta Hypothesis -- creating a test from the dashboard
# ----------------------------------------------------------------------

#: Campaign and ad set names, for the form's entity picker.
#:
#: The whole reason only 32 of 102 sheet tests link to Meta is that the
#: name is typed from memory. Letting the form search the real roster and
#: store the resolved id at creation time is what stops the next hundred
#: tests landing in the same state.
#:
#: The search is token-wise: every whitespace-separated word must appear,
#: in any order. Meta's names join their parts with '_', '+' and '-'
#: ("NCP_CBO_SMCP_EX-P(30)_1C_Oct-2025"), but people type them with
#: spaces -- a single ILIKE on "SMCP EX-P" matches nothing at all, which
#: is exactly the dead end that leaves a test unlinked.
_ENTITY_SEARCH_SQL = """
-- The UNION sits in a subquery because Postgres only allows bare result
-- column names in a set operation's ORDER BY, and the ACTIVE-first sort
-- is an expression.
SELECT * FROM (
    SELECT 'campaign' AS level, campaign_id AS id, campaign_name AS name,
           account_name, campaign_effective_status AS status
      FROM public.meta_campaigns
     WHERE {campaign_terms}
    UNION ALL
    SELECT 'adset', adset_id, adset_name, account_name, adset_effective_status
      FROM public.meta_adsets
     WHERE {adset_terms}
) m
ORDER BY (status = 'ACTIVE') DESC, length(name), name
LIMIT :limit
"""


class EntityMatch(BaseModel):
    level: str
    id: str
    name: str
    account_name: str | None
    status: str | None


class EntitySearchResponse(BaseModel):
    matches: list[EntityMatch]


@router.get("/meta-hypotheses/entity-search", response_model=EntitySearchResponse)
async def search_hypothesis_entity(
    session: SessionDep,
    q: str = Query(min_length=2, max_length=160),
    limit: int = Query(default=20, ge=1, le=100),
) -> EntitySearchResponse:
    """Campaigns and ad sets matching every word of `q`, ACTIVE first."""
    terms = q.split()[:6]  # six words is already more than any name needs
    if not terms:
        return EntitySearchResponse(matches=[])
    params: dict[str, object] = {"limit": limit}
    for i, term in enumerate(terms):
        params[f"t{i}"] = f"%{term}%"
    sql = _ENTITY_SEARCH_SQL.format(
        campaign_terms=" AND ".join(f"campaign_name ILIKE :t{i}" for i in range(len(terms))),
        adset_terms=" AND ".join(f"adset_name ILIKE :t{i}" for i in range(len(terms))),
    )
    rows = (await session.execute(text(sql), params)).mappings().all()
    return EntitySearchResponse(matches=[EntityMatch(**r) for r in rows])


class HypothesisCreate(BaseModel):
    """A test entered from the dashboard.

    Only the four fields a test is meaningless without are required. The
    sheet's own rows are frequently missing everything else, and refusing
    a partially-filled test would just push the team back to the sheet --
    which is the drift this is meant to end.
    """
    hypothesis: str = Field(min_length=5, max_length=2000)
    test_category: str = Field(min_length=2, max_length=80)
    primary_kpi: str = Field(min_length=1, max_length=120)
    test_status: str = Field(default="Ongoing", max_length=40)

    hypothesis_code: str | None = Field(default=None, max_length=60)
    success_criteria: str | None = Field(default=None, max_length=1000)
    test_threshold: str | None = Field(default=None, max_length=120)
    confidence_interval: str | None = Field(default=None, max_length=40)
    supporting_metrics: str | None = Field(default=None, max_length=1000)
    budget_per_day: str | None = Field(default=None, max_length=120)
    ad_account: str | None = Field(default=None, max_length=120)
    launch_date: date | None = None
    completion_date: date | None = None
    #: Chosen from entity-search, so the id is known rather than guessed.
    matched_level: Literal["campaign", "adset"] | None = None
    matched_id: str | None = Field(default=None, max_length=40)
    matched_name: str | None = Field(default=None, max_length=400)
    created_by: str | None = Field(default=None, max_length=120)


class HypothesisCreated(BaseModel):
    id: int
    matched_level: str | None
    matched_name: str | None


@router.post("/meta-hypotheses", response_model=HypothesisCreated, status_code=201)
async def create_meta_hypothesis(
    session: SessionDep, body: HypothesisCreate,
) -> HypothesisCreated:
    """Record a test from the dashboard.

    Written with source='dashboard'. scripts/ingest_meta_hypotheses.py
    only ever touches source='sheet' rows, so a sheet sync cannot
    overwrite or delete what is entered here.
    """
    # A claimed entity is re-checked against Meta rather than trusted
    # from the form -- otherwise a stale picker would store an id that
    # resolves to nothing and the test would silently carry no metrics.
    today = datetime.now(timezone.utc).date()
    level, ident, name = body.matched_level, body.matched_id, body.matched_name
    if level and ident:
        table, id_col, name_col = (
            ("public.meta_campaigns", "campaign_id", "campaign_name") if level == "campaign"
            else ("public.meta_adsets", "adset_id", "adset_name"))
        found = (await session.execute(
            text(f"SELECT {name_col} AS name FROM {table} WHERE {id_col} = :id"),
            {"id": ident})).first()
        if not found:
            raise HTTPException(422, f"No {level} in Meta with id {ident}. "
                                     "Pick it again from the search.")
        name = found.name
    else:
        level = ident = name = None

    row = (await session.execute(text("""
        INSERT INTO public.meta_hypothesis_tests (
            source, hypothesis, test_category, primary_kpi, test_status,
            hypothesis_code, success_criteria, test_threshold,
            confidence_interval, supporting_metrics, budget_per_day,
            ad_account, launch_date, launch_date_parsed,
            completion_date, completion_date_parsed,
            test_date, test_date_parsed, month_of_testing,
            entity_raw, entity_names, matched_level, matched_id, matched_name,
            created_by
        ) VALUES (
            'dashboard', :hypothesis, :test_category, :primary_kpi, :test_status,
            :hypothesis_code, :success_criteria, :test_threshold,
            :confidence_interval, :supporting_metrics, :budget_per_day,
            :ad_account, :launch_text, :launch_date,
            :completion_text, :completion_date,
            -- The sheet's "test date" is the day the test was written down.
            -- Here that is today, and the month label follows from it so the
            -- row groups with its neighbours.
            :test_text, :test_date, :month_of_testing,
            :entity_raw, :entity_names, :matched_level, :matched_id, :matched_name,
            :created_by
        ) RETURNING id"""), {
        "hypothesis": body.hypothesis.strip(),
        "test_category": body.test_category.strip(),
        "primary_kpi": body.primary_kpi.strip(),
        "test_status": body.test_status.strip(),
        "hypothesis_code": body.hypothesis_code,
        "success_criteria": body.success_criteria,
        "test_threshold": body.test_threshold,
        "confidence_interval": body.confidence_interval,
        "supporting_metrics": body.supporting_metrics,
        "budget_per_day": body.budget_per_day,
        "ad_account": body.ad_account,
        # Both forms stored: the text column keeps the sheet's shape, the
        # parsed one is what sorting and any window maths use.
        "launch_text": body.launch_date.isoformat() if body.launch_date else None,
        "launch_date": body.launch_date,
        "completion_text": body.completion_date.isoformat() if body.completion_date else None,
        "completion_date": body.completion_date,
        "test_text": today.isoformat(),
        "test_date": today,
        "month_of_testing": today.strftime("%B %Y"),
        "entity_raw": name,
        "entity_names": [name] if name else None,
        "matched_level": level,
        "matched_id": ident,
        "matched_name": name,
        "created_by": body.created_by,
    })).first()
    await session.commit()
    # The register read is cached for ten minutes. Without this, a test
    # saved here would not show up until the cache aged out -- and the
    # team, seeing nothing, would simply save it again.
    get_meta_hypotheses.analytics_cache.invalidate()
    return HypothesisCreated(id=row.id, matched_level=level, matched_name=name)


# ----------------------------------------------------------------------
# Hourly campaign tracker
#
# Same definitions as the Overview's session band, bucketed by hour, so
# a day summed here agrees with the daily figures. Built for live
# campaign days where waiting for tomorrow's dashboard is too late.
#
# Every ratio is computed HERE rather than stored, because a stored
# ratio cannot be re-aggregated: summing 24 hourly cost-per-session
# figures does not give the day's cost per session, and someone would
# eventually do it. The table holds counts and money; the division
# happens once, at the edge.
# ----------------------------------------------------------------------
#: Asia/Kolkata. The tracker stores the UTC instant that starts an IST
#: hour, so the day a row belongs to is already decided -- `day_ist` --
#: and no endpoint has to re-derive it.
_HOURLY_TRACKER_SQL = """
SELECT hour, day_ist, hour_of_day,
       sessions, sessions_paid, sessions_direct, sessions_meta, sessions_google,
       sessions_by_source, sessions_with_cart, meta_spend_by_account,
       revenue, orders, orders_paid, orders_direct,
       orders_excluded, revenue_excluded,
       pnl_sales, pnl_orders, pnl_exchange_orders, pnl_discount_orders, pnl_qty,
       silver_coin_orders, silver_coin_qty,
       pnl_cancelled_orders, pnl_cancelled_sales, pnl_cancelled_qty,
       pnl_refunds, pnl_cancelled_refunded,
       revenue_shopifyql, shopify_total_sales, shopify_returns,
       shopify_gross_sales, shopify_discounts, shopify_shipping,
       shopify_return_fees, shopify_taxes, shopify_duties,
       shopify_additional_fees, ql_net_sales, ql_orders, ql_orders_all,
       revenue_meta, revenue_google, revenue_paid,
       orders_meta, new_customers, new_customer_revenue,
       qty_ordered, ql_new_customers, ql_sales_first_time,
       ql_sales_returning AS returning_customer_revenue,
       meta_spend, meta_impressions, kwikchat_spend,
       google_spend, google_spend_as_of,
       ga4_sessions, ga4_revenue, ga4_active_users,
       -- Read through the row's JSON so the query still answers in the
       -- gap between this code deploying and the hourly job adding them.
       to_jsonb(t) -> 'sessions_by_channel' AS sessions_by_channel,
       to_jsonb(t) -> 'orders_by_channel'   AS orders_by_channel,
       to_jsonb(t) -> 'revenue_by_channel'  AS revenue_by_channel
  FROM public.hourly_campaign_tracker t
 WHERE day_ist = ANY(:days)
 ORDER BY hour
"""


#: Returns from Return Prime, on the hour the ORDER was placed.
#:
#: Dated by the order and not by the request, for the reason refunds
#: are: a return on a three-week-old order must not land on this
#: afternoon's hour and make a good hour read badly. Rejected and
#: archived requests are not returns. One order can file two requests,
#: so orders are counted distinct.
#:
#: The range is a half-open pair of instants on the indexed column, not
#: a date cast of it, so the index is usable.
_RETURN_PRIME_HOURLY_SQL = """
SELECT (order_created_at AT TIME ZONE 'Asia/Kolkata')::date AS day_ist,
       EXTRACT(HOUR FROM order_created_at AT TIME ZONE 'Asia/Kolkata')::int AS hour_of_day,
       COUNT(DISTINCT order_name) AS rp_return_orders,
       COALESCE(SUM(total_qty), 0) AS rp_return_qty,
       COALESCE(SUM(return_value), 0)::float AS rp_return_value
  FROM public.return_prime_requests
 WHERE request_type = 'return'
   AND stage NOT IN ('rejected', 'archived')
   AND order_created_at >= (CAST(:lo AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')
   AND order_created_at <  ((CAST(:hi AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
 GROUP BY 1, 2
"""


class HourlyRow(BaseModel):
    hour: datetime
    day_ist: date
    hour_of_day: int
    sessions: int | None
    sessions_paid: int | None
    sessions_direct: int | None
    sessions_meta: int | None
    sessions_google: int | None
    #: utm_source -> sessions for the hour. The buckets above are lossy;
    #: this is what they were bucketed FROM.
    sessions_by_source: dict[str, int] | None = None
    #: Sessions with something added to the cart (Shopify), and that
    #: over sessions: Shopify's added-to-cart rate. None for hours
    #: stored before the count was kept.
    sessions_with_cart: int | None = None
    atc_rate: float | None = None
    #: Meta ad account name -> spend; sums to meta_spend.
    meta_spend_by_account: dict[str, float] | None = None
    #: Channel (meta, google, (direct), else the utm_source itself) ->
    #: sessions, orders and sales. None for hours stored before they were kept.
    sessions_by_channel: dict[str, int] | None = None
    orders_by_channel: dict[str, int] | None = None
    revenue_by_channel: dict[str, float] | None = None
    #: Summed from order totals -- the same basis the Overview divides
    #: by, so the channel figures below reconcile to it exactly.
    revenue: float | None
    orders: int | None
    #: Orders on the same denominators as the session buckets, so a
    #: conversion rate can be taken per channel. These two sum to orders.
    orders_paid: int | None = None
    orders_direct: int | None = None
    #: Cancelled or returned, and therefore NOT in revenue/orders above.
    #: Surfaced so a gap against Shopify's own admin has an explanation.
    orders_excluded: int | None = None
    revenue_excluded: float | None = None
    #: The P&L basis, which is NOT the revenue basis above: it drops
    #: orders tagged `inf` or `Return_Prime` and KEEPS cancelled ones,
    #: which are then reported separately so the statement can deduct
    #: them on their own line.
    #:
    #: Returned raw, not as a finished margin. Every deduction in that
    #: margin is an assumption the reader is meant to argue with, so the
    #: page recomputes from these and the numbers move as they type.
    pnl_sales: float | None = None
    pnl_orders: int | None = None
    #: Units sold with the gift coin taken out -- it is not an item sold.
    pnl_qty: int | None = None
    silver_coin_orders: int | None = None
    #: COINS, not orders. An order can ship more than one, so the cost
    #: is taken on this and not on the order count.
    silver_coin_qty: int | None = None
    #: Cancellations inside the P&L population -- a SUBSET of
    #: pnl_sales/pnl_orders, measured, not a rate. Dated by the order's
    #: own hour rather than the hour it was cancelled in, so the hours
    #: still sum to the day.
    pnl_cancelled_orders: int | None = None
    pnl_cancelled_sales: float | None = None
    #: Units on the cancelled orders, so ASP divides a net numerator by
    #: a net denominator.
    pnl_cancelled_qty: int | None = None
    #: Refunded on orders this hour placed, excluding cancelled ones
    #: (already deducted at full price). NOT Shopify's `returns`, which
    #: counts by the day a refund was ISSUED rather than the day the
    #: order was placed.
    pnl_refunds: float | None = None
    #: Returns filed through Return Prime against orders this hour
    #: placed: value (discount out, tax in), orders and units. NULL
    #: where the returns table has not been loaded, which is a different
    #: answer from an hour nobody returned anything from.
    #:
    #: These GROW for weeks after the day: a return is filed days after
    #: the order, so a recent day always reads low.
    rp_return_value: float | None = None
    rp_return_orders: int | None = None
    rp_return_qty: int | None = None
    #: Orders in the P&L population carrying an `Exchange` tag -- the
    #: second leg of a sale already paid for. Not orders the
    #: advertising bought, so ad spend per order divides by
    #: `pnl_orders` LESS these. Every other per-order cost keeps the
    #: whole population, because an exchange ships and its logistics
    #: are real. The tag lands days late, so a live day reports nearly
    #: none and the count fills in behind it.
    pnl_exchange_orders: int | None = None
    #: How much of the cancelled value Shopify has ALREADY refunded and
    #: therefore already removed from Total sales. The P&L deducts only
    #: `pnl_cancelled_sales - pnl_cancelled_refunded`, or it would take
    #: the same money out twice.
    pnl_cancelled_refunded: float | None = None
    #: ShopifyQL's own total for the hour, a deliberately different
    #: measure kept as a cross-check. Typically within half a per cent.
    revenue_shopifyql: float | None
    #: Shopify's OWN Total sales, stored verbatim so the headline can
    #: equal what the Shopify admin shows. Returns in it are dated by
    #: the day the REFUND was issued, not the day the order was placed,
    #: and cancelled orders that were never refunded are still inside
    #: it -- a COD order cancelled before payment produces no refund.
    shopify_total_sales: float | None = None
    #: Negative, as ShopifyQL reports it.
    shopify_returns: float | None = None
    #: Shopify's own Total sales breakdown, the eight lines its admin
    #: shows under the headline. Two identities hold to the paisa:
    #:
    #:     gross + discounts + returns                = net sales
    #:     net + shipping + return fees + taxes
    #:         + duties + additional fees             = total sales
    #:
    #: `shopify_discounts` is NEGATIVE, like `shopify_returns` -- both
    #: arrive that way from ShopifyQL and are stored unchanged, so the
    #: identities above are additions rather than a mix of signs.
    #:
    #: NULL on an hour ingested before the columns existed, and on an
    #: hour Shopify reported no sales for at all. The page draws the
    #: breakdown only when the lines reconcile, so a part-filled window
    #: shows the headline alone rather than a block that does not add up.
    shopify_gross_sales: float | None = None
    shopify_discounts: float | None = None
    shopify_shipping: float | None = None
    shopify_return_fees: float | None = None
    shopify_taxes: float | None = None
    shopify_duties: float | None = None
    shopify_additional_fees: float | None = None
    #: Shopify's own `net_sales` -- gross less discounts less returns.
    #: Not re-derived from the three columns above: it is the figure
    #: Shopify reported, and a second copy of a subtraction is a second
    #: chance to disagree with it.
    ql_net_sales: float | None = None
    #: Shopify's order count with Return Prime's zero-value return
    #: legs EXCLUDED -- orders that carry money. The right denominator
    #: for a conversion rate, and the wrong one for an AOV.
    ql_orders: int | None = None
    #: SHOPIFY'S OWN ORDER COUNT, unfiltered, and the denominator of
    #: the AOV its admin shows.
    #:
    #:     average_order_value = (net_sales - returns) / ql_orders_all
    #:
    #: Verified against the admin's "Orders and average order value"
    #: card on two days: the unfiltered count reproduces its AOV to the
    #: paisa, and the filtered one lands roughly a tenth high.
    #:
    #: The money is the same either way, because the return legs carry
    #: none. Only the count moves, which is why there are two of them.
    #:
    #: It is also NOT total_sales / orders, which runs LOW: that
    #: numerator has had the reversals taken out while the denominator
    #: still counts every order.
    ql_orders_all: int | None = None
    #: The ORDER-derived total, which is what the per-channel splits are
    #: carved from. Gross of returns, so it does not tie to `revenue`
    #: above -- a refund belongs to no campaign hour.
    revenue_attributed: float | None = None
    revenue_meta: float | None
    revenue_google: float | None
    revenue_paid: float | None
    orders_meta: int | None
    new_customers: int | None
    new_customer_revenue: float | None
    #: Shopify's own sales to returning customers (ShopifyQL); None for
    #: hours written before that column existed.
    returning_customer_revenue: float | None = None
    #: Shopify's quantity_ordered, the Quantity report's units.
    units: int | None = None
    #: Net sales before returns: what Shopify divides for its AOV.
    aov_sales: float | None = None
    pnl_discount_orders: int | None = None
    #: Total sales / total spend, all three channels.
    mer: float | None = None
    #: Spend / new customers.
    cac: float | None = None
    #: Net sales before returns / units: the per-unit twin of AOV.
    asp: float | None = None
    qty_per_order: float | None = None
    #: Orders carrying any discount / orders placed (pnl_orders).
    discount_rate: float | None = None
    #: Meta + Kwikchat. Google Ads is absent on purpose: it arrives in a
    #: daily export, and spreading a day across 24 hours would be an
    #: invention rather than a measurement.
    meta_spend: float | None
    meta_impressions: int | None
    kwikchat_spend: float | None
    #: A daily total shared out across the hours by that hour's share of
    #: the day's Google-driven sessions. The total is measured; the
    #: shape is inferred. NULL for an hour its daily capture does not
    #: reach, which is not the same as zero.
    google_spend: float | None = None
    #: When that daily total was captured. On a day still running it is
    #: this morning, so the figure is the spend placed up to then.
    google_spend_as_of: datetime | None = None
    ga4_sessions: int | None
    ga4_revenue: float | None
    ga4_active_users: int | None

    # --- derived, never stored ------------------------------------
    spend: float | None = None
    cost_per_session: float | None = None
    cost_per_paid_session: float | None = None
    pct_paid: float | None = None
    pct_direct: float | None = None
    revenue_per_session: float | None = None
    revenue_per_meta_session: float | None = None
    revenue_per_google_session: float | None = None
    revenue_per_paid_session: float | None = None
    #: Revenue over ORDERS, not sessions -- basket size, not traffic
    #: quality. Same revenue basis as the rest of the row: order totals
    #: net of cancellations and Return-tagged orders.
    aov: float | None = None
    #: Orders over sessions. The paid and direct variants use the
    #: matching order count, never the whole-site one over a slice of
    #: traffic -- that ratio is not a conversion rate of anything.
    conversion_rate: float | None = None
    conversion_rate_paid: float | None = None
    conversion_rate_direct: float | None = None
    amer: float | None = None
    ga4_arpu: float | None = None


def _derive_hourly(m: dict) -> HourlyRow:
    """Fill the ratios. A zero denominator yields NULL, not 0 -- an hour
    with no paid sessions has no cost per paid session, and 0 would sort
    it below an hour that genuinely performed badly."""
    def over(num, den):
        return (float(num) / float(den)) if (num is not None and den) else None

    # All three channels. Meta is measured hourly; Google and Kwikchat
    # are daily figures shared across the hours, so this is a mix of a
    # measurement and two allocations and the page says as much.
    spend = ((m.get("meta_spend") or 0)
             + (m.get("kwikchat_spend") or 0)
             + (m.get("google_spend") or 0))
    sessions = m.get("sessions") or 0

    # THE HEADLINE IS SHOPIFY'S OWN TOTAL SALES.
    #
    # `revenue` as stored is derived from the orders: it is gross of
    # returns and drops whole orders by tag. That is the right basis for
    # splitting revenue by channel -- ShopifyQL cannot do it at all --
    # but it is NOT the number anyone sees in the Shopify admin, and a
    # dashboard whose headline disagrees with Shopify is a dashboard
    # nobody trusts.
    #
    # So the order-derived figure moves to `revenue_attributed`, where
    # the channel splits live, and `revenue` becomes Shopify's Total
    # sales. The two do not tie, and cannot: returns are dated by the
    # day the refund was ISSUED, so they belong to no campaign hour.
    #
    # Falls back to the order figure only for rows written before the
    # column existed, so history renders rather than showing a dash.
    attributed = m.pop("revenue", None)
    headline = m.pop("shopify_total_sales", None)
    # Popped as well: a caller may hand us a dict built off the model
    # itself, which already carries the key we are about to set.
    m.pop("revenue_attributed", None)
    if headline is None:
        headline = attributed

    # ORDERS, AOV AND NEW CUSTOMERS ARE SHOPIFY'S REPORT FIGURES, the
    # ones the Quantity tab shows, so the two tabs cannot disagree. The
    # per-channel splits (orders_paid, revenue_meta, ...) stay carved
    # from our own orders, which ShopifyQL cannot split. Hours written
    # before the ql_ columns existed keep the order-derived figures.
    # A dict built off the model already carries the two derived keys.
    for k in ("aov_sales", "mer", "cac", "asp", "qty_per_order", "discount_rate"):
        m.pop(k, None)
    units = m.pop("units", None)
    units = m.pop("qty_ordered", units)
    ql_new, ql_first = m.pop("ql_new_customers", None), m.pop("ql_sales_first_time", None)
    aov_sales = headline
    if m.get("ql_orders") is not None:
        m["orders"] = m["ql_orders"]
        # returns arrive negative, so subtracting adds them back.
        aov_sales = float(m.get("ql_net_sales") or 0) - float(m.get("shopify_returns") or 0)
    if ql_new is not None:
        m["new_customers"], m["new_customer_revenue"] = ql_new, ql_first

    return HourlyRow(
        **m,
        units=units, aov_sales=aov_sales,
        mer=over(headline, spend), cac=over(spend, m.get("new_customers")),
        asp=over(aov_sales, units), qty_per_order=over(units, m.get("orders")),
        discount_rate=over(m.get("pnl_discount_orders"), m.get("pnl_orders")),
        revenue=headline,
        revenue_attributed=attributed,
        shopify_total_sales=headline,
        spend=spend or None,
        cost_per_session=over(spend, sessions),
        cost_per_paid_session=over(spend, m.get("sessions_paid")),
        pct_paid=over(m.get("sessions_paid"), sessions),
        pct_direct=over(m.get("sessions_direct"), sessions),
        revenue_per_session=over(headline, sessions),
        revenue_per_meta_session=over(m.get("revenue_meta"), m.get("sessions_meta")),
        revenue_per_google_session=over(m.get("revenue_google"), m.get("sessions_google")),
        revenue_per_paid_session=over(m.get("revenue_paid"), m.get("sessions_paid")),
        aov=over(aov_sales, m.get("orders")),
        conversion_rate=over(m.get("orders"), sessions),
        atc_rate=over(m.get("sessions_with_cart"), sessions) if m.get("sessions_with_cart") is not None else None,
        conversion_rate_paid=over(m.get("orders_paid"), m.get("sessions_paid")),
        conversion_rate_direct=over(m.get("orders_direct"), m.get("sessions_direct")),
        amer=over(m.get("new_customer_revenue"), spend),
        ga4_arpu=over(m.get("ga4_revenue"), m.get("ga4_active_users")),
    )


class HourlyTotals(BaseModel):
    """A day, or a day up to an hour. Ratios are recomputed from the
    summed counts -- never averaged from the hourly ratios, which would
    weight a quiet 4am hour the same as a 9pm peak."""
    #: The LAST day of the window. For a single day, that day.
    day: date
    #: Distinct hours-of-day covered: 24 for any complete window,
    #: whether it is one day or ninety.
    hours: int
    #: How many days were folded in. 1 for a single day. The page needs
    #: it to label the window and to stop reading `hours` as elapsed
    #: time -- seven days is 24 hours-of-day but 168 hours of trading.
    day_count: int = 1
    #: The first day of the window, so the page can name the span
    #: without re-deriving it from the rows.
    first_day: date | None = None
    sessions: int
    sessions_paid: int
    sessions_direct: int
    sessions_meta: int
    sessions_google: int
    #: Shopify's own Total sales for the span -- the headline.
    revenue: float
    shopify_total_sales: float
    shopify_returns: float
    #: Shopify's own breakdown, summed. Additive every one of them, so
    #: a ninety-day window reconciles exactly as a single day does.
    #: None where no hour in the window reported the column, which is
    #: not the same as zero -- the page needs to tell those apart
    #: before it draws a line saying a figure was nil.
    shopify_gross_sales: float | None = None
    shopify_discounts: float | None = None
    shopify_shipping: float | None = None
    shopify_return_fees: float | None = None
    shopify_taxes: float | None = None
    shopify_duties: float | None = None
    shopify_additional_fees: float | None = None
    ql_net_sales: float | None = None
    ql_orders: int | None = None
    ql_orders_all: int | None = None
    #: The order-derived total the channel splits are carved from.
    #: Gross of returns, so it does NOT tie to `revenue`.
    revenue_attributed: float
    orders: int
    orders_paid: int
    orders_direct: int
    orders_excluded: int
    revenue_excluded: float
    pnl_sales: float
    pnl_orders: int
    pnl_qty: int
    silver_coin_orders: int
    silver_coin_qty: int
    pnl_cancelled_orders: int
    pnl_cancelled_sales: float
    pnl_cancelled_qty: int
    pnl_refunds: float
    pnl_cancelled_refunded: float
    rp_return_value: float | None = None
    rp_return_orders: int | None = None
    rp_return_qty: int | None = None
    pnl_exchange_orders: int | None = None
    spend: float
    meta_impressions: int
    meta_spend: float
    kwikchat_spend: float
    google_spend: float
    #: The oldest Google capture in the range -- how stale the Google
    #: part of `spend` is, worst case.
    google_spend_as_of: datetime | None
    new_customers: int
    new_customer_revenue: float
    returning_customer_revenue: float | None = None
    units: int | None = None
    aov_sales: float | None = None
    pnl_discount_orders: int | None = None
    #: Total sales / total spend, all three channels.
    mer: float | None = None
    #: Spend / new customers.
    cac: float | None = None
    #: Net sales before returns / units: the per-unit twin of AOV.
    asp: float | None = None
    qty_per_order: float | None = None
    #: Orders carrying any discount / orders placed (pnl_orders).
    discount_rate: float | None = None
    cost_per_session: float | None
    cost_per_paid_session: float | None
    pct_paid: float | None
    pct_direct: float | None
    revenue_per_session: float | None
    revenue_per_meta_session: float | None
    revenue_per_google_session: float | None
    revenue_per_paid_session: float | None
    aov: float | None
    conversion_rate: float | None
    sessions_with_cart: int | None = None
    atc_rate: float | None = None
    meta_spend_by_account: dict[str, float] | None = None
    conversion_rate_paid: float | None
    conversion_rate_direct: float | None
    amer: float | None
    ga4_arpu: float | None


class SourceSlice(BaseModel):
    source: str
    sessions: int
    share: float


class HourlyTrackerResponse(BaseModel):
    rows: list[HourlyRow]
    #: The day's sessions by utm_source, biggest first, for the donut.
    #: Everything past the top slices is folded into one "other" entry:
    #: a ring of forty labels is a decoration, not a chart, and the tail
    #: here is dozens of sources with a handful of sessions each.
    sources: list[SourceSlice] = []
    #: Yesterday's same hours, for the comparison lines.
    compare_rows: list[HourlyRow]
    today: HourlyTotals | None
    #: Yesterday CLAMPED to the same hours today has reached, which is
    #: the only honest comparison mid-day: a full yesterday against a
    #: part-finished today always flatters yesterday.
    compare: HourlyTotals | None
    #: Yesterday in full, for when the day is over and the clamp stops
    #: mattering.
    compare_full: HourlyTotals | None
    latest_hour: int | None
    fetched_at: datetime | None
    #: The span the table actually holds. A day outside it is not a
    #: failure, it is a day nobody has ingested -- and without this the
    #: page cannot tell the two apart, so it says "no data" and leaves
    #: the reader guessing which dates are worth trying.
    first_day: date | None = None
    last_day: date | None = None


#: Columns that are not quantities and must not be summed when several
#: days are folded onto one hour-of-day.
_BY_KEY = ("sessions_by_source", "meta_spend_by_account",
           "sessions_by_channel", "orders_by_channel", "revenue_by_channel")
_HOUR_KEYS = {"hour", "day_ist", "hour_of_day", "google_spend_as_of", *_BY_KEY}


def _day_span(start: date, end: date, cap: int = 120) -> list[date]:
    """Every IST day from start to end inclusive, oldest first.

    Capped because the window comes from a query string: a hand-typed
    `from=2020-01-01` would otherwise build a list thousands long and
    hand it to `= ANY()`. The cap is well past the table's own span, so
    no honest request is ever shortened by it.
    """
    if end < start:
        start, end = end, start
    n = min((end - start).days, cap - 1)
    return [start + timedelta(days=i) for i in range(n + 1)]


def _add(a, b):
    """a + b, through nested dicts, treating None as absent.

    The hourly columns are not all scalars: `sessions_by_source` is
    source -> sessions and `basket_mix` is bucket -> {"qty": n}, so a
    plain `+` raises on the dicts and silently drops a key present in
    only one of two days. Recursing covers both, and returning None for
    two Nones keeps absent distinguishable from zero.
    """
    if a is None:
        return b
    if b is None:
        return a
    if isinstance(a, dict) and isinstance(b, dict):
        return {k: _add(a.get(k), b.get(k)) for k in {*a, *b}}
    return a + b


def _merge_hours(rows: list[dict]) -> list[dict]:
    """Several days folded onto one row per hour-of-day.

    Done HERE rather than in the page because the window can be ninety
    days -- two thousand rows and a megabyte of JSON for a table that
    is twenty-four lines long either way. The merge is of the RAW
    columns, so every ratio is re-derived afterwards from the summed
    counts by the same `_derive_hourly` a single day goes through.
    Averaging the days' own ratios would weight a dead Tuesday the
    same as a sale weekend.

    NULL is preserved where every contributing day was NULL. A column
    added after a day was ingested reads NULL for it, and summing that
    to 0 would let a ratio render a confident "0.00%" for a figure
    nobody ever measured -- the distinction `_totals.have()` relies on.
    """
    if not rows:
        return []
    by_hour: dict[int, dict] = {}
    for r in sorted(rows, key=lambda x: (x["hour_of_day"], x.get("day_ist") or date.min)):
        h = r["hour_of_day"]
        acc = by_hour.get(h)
        if acc is None:
            # The LAST day's identity, so an hour still carries a real
            # timestamp and the newest day wins the "live" marker.
            # Deep-copied, or the first day's own dict columns would be
            # mutated by every day merged into them.
            by_hour[h] = {k: (dict(v) if isinstance(v, dict) else v)
                          for k, v in r.items()}
            continue
        for k, v in r.items():
            if k in _HOUR_KEYS:
                continue
            acc[k] = _add(acc.get(k), v)
        for k in ("hour", "day_ist"):
            if k in r:
                acc[k] = r[k]
        for k in _BY_KEY:
            acc[k] = _add(acc.get(k), r.get(k))
        # The oldest export wins: it is the one that bounds how much of
        # the window Google spend can honestly describe.
        a, b = acc.get("google_spend_as_of"), r.get("google_spend_as_of")
        acc["google_spend_as_of"] = min(x for x in (a, b) if x is not None) \
            if (a or b) else None
    return [by_hour[h] for h in sorted(by_hour)]


def _totals(day: date, rows: list[HourlyRow],
            days: list[date] | None = None) -> HourlyTotals | None:
    if not rows:
        return None
    span = sorted(days) if days else [day]
    s = lambda k: sum(getattr(r, k) or 0 for r in rows)  # noqa: E731

    def have(k: str) -> bool:
        """Did any hour actually report this column?

        A column added after a day was ingested is NULL for every hour
        of it, and summing those gives 0 -- which a ratio then renders
        as a confident "0.00%". Absent and zero are different answers
        and the page has to be able to tell them apart.
        """
        return any(getattr(r, k) is not None for r in rows)

    sessions, paid = s("sessions"), s("sessions_paid")
    spend, orders = s("spend"), s("orders")
    # Summed from the rows, where _derive_hourly has already made
    # `revenue` Shopify's Total sales. The ratios below re-divide from
    # that, never from the order-derived figure, or the day would
    # disagree with its own hours.
    revenue = s("revenue")
    ncr, users = s("new_customer_revenue"), s("ga4_active_users")
    # A row without the figure divides its Total sales, as it always did.
    aov_sales = sum((r.revenue or 0) if r.aov_sales is None else r.aov_sales for r in rows)
    cart_sessions = sum(r.sessions or 0 for r in rows if r.sessions_with_cart is not None)
    by_account = None
    for r in rows:
        by_account = _add(by_account, r.meta_spend_by_account)
    return HourlyTotals(
        day=span[-1], first_day=span[0], day_count=len(span), hours=len(rows),
        sessions=sessions, sessions_paid=paid, sessions_direct=s("sessions_direct"),
        sessions_meta=s("sessions_meta"), sessions_google=s("sessions_google"),
        revenue=revenue, orders=orders,
        shopify_total_sales=revenue,
        shopify_returns=s("shopify_returns"),
        # `have()` rather than a bare sum: an hour written before these
        # columns existed reads NULL, and summing those to 0 would draw
        # a confident "Gross sales 0" under a headline of lakhs.
        **{k: (s(k) if have(k) else None) for k in (
            "shopify_gross_sales", "shopify_discounts", "shopify_shipping",
            "shopify_return_fees", "shopify_taxes", "shopify_duties",
            "shopify_additional_fees", "ql_net_sales", "ql_orders",
            "ql_orders_all")},
        revenue_attributed=s("revenue_attributed"),
        orders_paid=s("orders_paid"), orders_direct=s("orders_direct"),
        orders_excluded=s("orders_excluded"), revenue_excluded=s("revenue_excluded"),
        pnl_sales=s("pnl_sales"), pnl_orders=s("pnl_orders"),
        pnl_qty=s("pnl_qty"), silver_coin_orders=s("silver_coin_orders"),
        silver_coin_qty=s("silver_coin_qty"),
        pnl_cancelled_orders=s("pnl_cancelled_orders"),
        pnl_cancelled_sales=s("pnl_cancelled_sales"),
        pnl_cancelled_qty=s("pnl_cancelled_qty"),
        pnl_refunds=s("pnl_refunds"),
        pnl_cancelled_refunded=s("pnl_cancelled_refunded"),
        **{k: (s(k) if have(k) else None) for k in (
            "rp_return_value", "rp_return_orders", "rp_return_qty")},
        pnl_exchange_orders=(s("pnl_exchange_orders")
                             if have("pnl_exchange_orders") else None),
        spend=spend, meta_impressions=s("meta_impressions"),
        meta_spend=s("meta_spend"), kwikchat_spend=s("kwikchat_spend"),
        google_spend=s("google_spend"),
        google_spend_as_of=min((r.google_spend_as_of for r in rows
                                if r.google_spend_as_of is not None), default=None),
        new_customers=s("new_customers"), new_customer_revenue=ncr,
        returning_customer_revenue=s("returning_customer_revenue") if have("returning_customer_revenue") else None,
        units=s("units") if have("units") else None, aov_sales=aov_sales,
        pnl_discount_orders=s("pnl_discount_orders") if have("pnl_discount_orders") else None,
        mer=(revenue / spend) if spend else None,
        cac=(spend / s("new_customers")) if s("new_customers") else None,
        asp=(aov_sales / s("units")) if s("units") else None,
        qty_per_order=(s("units") / orders) if (orders and have("units")) else None,
        discount_rate=((s("pnl_discount_orders")
                        / sum(r.pnl_orders or 0 for r in rows if r.pnl_discount_orders is not None))
                       if any(r.pnl_discount_orders is not None and r.pnl_orders for r in rows) else None),
        cost_per_session=(spend / sessions) if sessions else None,
        cost_per_paid_session=(spend / paid) if paid else None,
        pct_paid=(paid / sessions) if sessions else None,
        pct_direct=(s("sessions_direct") / sessions) if sessions else None,
        revenue_per_session=(revenue / sessions) if sessions else None,
        revenue_per_meta_session=(s("revenue_meta") / s("sessions_meta"))
                                 if s("sessions_meta") else None,
        revenue_per_google_session=(s("revenue_google") / s("sessions_google"))
                                   if s("sessions_google") else None,
        revenue_per_paid_session=(s("revenue_paid") / paid) if paid else None,
        # Re-divided from the summed revenue and orders, like every
        # other ratio here. Averaging the hourly AOVs would weight an
        # hour with one order the same as an hour with four hundred.
        aov=(aov_sales / orders) if orders else None,
        conversion_rate=(orders / sessions) if sessions else None,
        sessions_with_cart=s("sessions_with_cart") if have("sessions_with_cart") else None,
        # Over the sessions of the hours that have the count, so a range
        # reaching back before it was kept is not diluted by those hours.
        atc_rate=(s("sessions_with_cart") / cart_sessions) if cart_sessions else None,
        meta_spend_by_account=by_account,
        conversion_rate_paid=(s("orders_paid") / paid)
                             if (paid and have("orders_paid")) else None,
        conversion_rate_direct=(s("orders_direct") / s("sessions_direct"))
                               if (s("sessions_direct") and have("orders_direct")) else None,
        amer=(ncr / spend) if spend else None,
        ga4_arpu=(s("ga4_revenue") / users) if users else None,
    )


# Five named slices plus "other" fills the six-colour categorical
# palette exactly, which is the house rule: a seventh series folds into
# "other" rather than inventing a hue. The tail is dozens of sources
# under 1% each, so nothing legible is lost.
_TOP_SOURCES = 5


def _rank_sources(rows: list[HourlyRow]) -> list[SourceSlice]:
    """The day's sessions by utm_source, biggest first, tail folded.

    Summed here rather than in the page so the admin section and the
    standalone tracker cannot slice the same day two different ways.

    Case is folded again even though the ingest now folds it, because
    hours written before it did are still in the table and would
    otherwise show up as a second slice of the same source.
    """
    totals: dict[str, int] = {}
    for r in rows:
        for src, n in (r.sessions_by_source or {}).items():
            key = (src or "").strip().lower() or "(direct)"
            totals[key] = totals.get(key, 0) + int(n or 0)

    # Ties broken by name so the slice order -- and therefore the colour
    # each source gets -- does not shuffle between two equal sources.
    ranked = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
    grand = sum(n for _, n in ranked)
    if not grand:
        return []

    out = [SourceSlice(source=k, sessions=n, share=n / grand)
           for k, n in ranked[:_TOP_SOURCES] if n]
    tail = sum(n for _, n in ranked[_TOP_SOURCES:])
    if tail:
        out.append(SourceSlice(source="other", sessions=tail, share=tail / grand))
    return out


# ----------------------------------------------------------------------
# Hourly landing-page tracker
# ----------------------------------------------------------------------
#
# hourly_landing_tracker is written by scripts/refresh_hourly_landing.py.
# Read that file for where each column comes from; the part that matters
# to a caller is that the ORDER side only covers orders GA4 saw -- about
# 71% of orders and 84% of revenue -- so `coverage` below is returned
# alongside the totals rather than left for the reader to discover.

_LANDING_HOURLY_PAGES_SQL = """
SELECT landing_page_path,
       SUM(sessions)                AS sessions,
       SUM(visitors)                AS visitors,
       SUM(bounces)                 AS bounces,
       SUM(cart_additions)          AS cart_additions,
       SUM(reached_checkout)        AS reached_checkout,
       SUM(orders)                  AS orders,
       SUM(revenue)                 AS revenue,
       SUM(new_customer_orders)     AS new_customer_orders,
       SUM(new_customer_sales)      AS new_customer_sales,
       SUM(repeat_customer_orders)  AS repeat_customer_orders,
       SUM(repeat_customer_sales)   AS repeat_customer_sales,
       SUM(meta_spend)              AS meta_spend,
       SUM(order_spend)             AS order_spend,
       SUM(quantity)                AS quantity,
       SUM(meta_impressions)        AS meta_impressions,
       SUM(meta_conv_value)         AS meta_conv_value,
       SUM(meta_purchases)          AS meta_purchases,
       SUM(ncp)                     AS ncp
  FROM public.hourly_landing_tracker
 WHERE hour >= :lo AND hour < :hi
   AND (CAST(:source AS text) IS NULL OR source = CAST(:source AS text))
 GROUP BY landing_page_path
 ORDER BY SUM(revenue) DESC NULLS LAST, SUM(sessions) DESC, SUM(meta_spend) DESC
 LIMIT :limit
"""

#: Folded onto 24 rows, one per hour of the IST day, the same way
#: /hourly-tracker folds a multi-day window. Keeps the payload one size
#: whether the caller asks for a day or a month.
_LANDING_HOURLY_HOURS_SQL = """
SELECT EXTRACT(HOUR FROM hour AT TIME ZONE 'Asia/Kolkata')::int AS hour_of_day,
       SUM(sessions)                AS sessions,
       SUM(bounces)                 AS bounces,
       SUM(cart_additions)          AS cart_additions,
       SUM(orders)                  AS orders,
       SUM(revenue)                 AS revenue,
       SUM(new_customer_sales)      AS new_customer_sales,
       SUM(repeat_customer_sales)   AS repeat_customer_sales,
       SUM(meta_spend)              AS meta_spend,
       SUM(order_spend)             AS order_spend,
       SUM(quantity)                AS quantity,
       SUM(meta_conv_value)         AS meta_conv_value,
       SUM(ncp)                     AS ncp
  FROM public.hourly_landing_tracker
 WHERE hour >= :lo AND hour < :hi
   AND (CAST(:path AS text) IS NULL OR landing_page_path = CAST(:path AS text))
   AND (CAST(:source AS text) IS NULL OR source = CAST(:source AS text))
 GROUP BY 1 ORDER BY 1
"""

#: The window's own totals, NOT the sum of the returned pages: with a
#: limit in play those are the top N, and labelling their sum "all pages"
#: would under-report the window by however many pages fell off the end.
#: The same measures grouped by source instead of page: "how much of
#: this came from Meta, from Google, from direct". Ordered by sessions
#: so the traffic sources lead, not whichever happened to convert.
_LANDING_HOURLY_SOURCES_SQL = """
SELECT source,
       SUM(sessions)                AS sessions,
       SUM(visitors)                AS visitors,
       SUM(bounces)                 AS bounces,
       SUM(cart_additions)          AS cart_additions,
       SUM(reached_checkout)        AS reached_checkout,
       SUM(orders)                  AS orders,
       SUM(revenue)                 AS revenue,
       SUM(new_customer_orders)     AS new_customer_orders,
       SUM(new_customer_sales)      AS new_customer_sales,
       SUM(repeat_customer_orders)  AS repeat_customer_orders,
       SUM(repeat_customer_sales)   AS repeat_customer_sales,
       SUM(meta_spend)              AS meta_spend,
       SUM(order_spend)             AS order_spend,
       SUM(quantity)                AS quantity,
       SUM(meta_impressions)        AS meta_impressions,
       SUM(meta_conv_value)         AS meta_conv_value,
       SUM(meta_purchases)          AS meta_purchases,
       SUM(ncp)                     AS ncp
  FROM public.hourly_landing_tracker
 WHERE hour >= :lo AND hour < :hi
   AND (CAST(:path AS text) IS NULL OR landing_page_path = CAST(:path AS text))
 GROUP BY source
 ORDER BY SUM(sessions) DESC NULLS LAST, SUM(revenue) DESC
"""

_LANDING_HOURLY_TOTAL_SQL = """
SELECT SUM(sessions)                AS sessions,
       SUM(visitors)                AS visitors,
       SUM(bounces)                 AS bounces,
       SUM(cart_additions)          AS cart_additions,
       SUM(reached_checkout)        AS reached_checkout,
       SUM(orders)                  AS orders,
       SUM(revenue)                 AS revenue,
       SUM(new_customer_orders)     AS new_customer_orders,
       SUM(new_customer_sales)      AS new_customer_sales,
       SUM(repeat_customer_orders)  AS repeat_customer_orders,
       SUM(repeat_customer_sales)   AS repeat_customer_sales,
       SUM(meta_spend)              AS meta_spend,
       SUM(order_spend)             AS order_spend,
       SUM(quantity)                AS quantity,
       SUM(meta_impressions)        AS meta_impressions,
       SUM(meta_conv_value)         AS meta_conv_value,
       SUM(meta_purchases)          AS meta_purchases,
       SUM(ncp)                     AS ncp
  FROM public.hourly_landing_tracker
 WHERE hour >= :lo AND hour < :hi
   AND (CAST(:source AS text) IS NULL OR source = CAST(:source AS text))
"""

#: What share of the store the page table could actually place.
#:
#: The denominator is hourly_campaign_tracker, NOT order_customer_type.
#: That matters more than it looks. Every order-level table in the
#: warehouse -- shopify_orders, order_customer_type and
#: ga4_order_attribution alike -- is rebuilt once a day by the 01:30 UTC
#: nightly, so from 07:00 IST onwards they are all frozen at that
#: morning's snapshot. Measured 2026-11-27 at 13:47 IST: all three
#: stopped at 07:07, holding 285 orders, while the store had actually
#: taken several times that.
#:
#: Dividing one stale table by another hid that completely -- it read
#: "82% of orders covered" while the page table was missing six hours of
#: trade. hourly_campaign_tracker is written every hour straight from
#: Shopify, so it is the only honest denominator for a day in progress.
_LANDING_COVERAGE_SQL = """
SELECT COALESCE(SUM(orders), 0)  AS all_orders,
       COALESCE(SUM(revenue), 0) AS all_revenue
  FROM public.hourly_campaign_tracker
 WHERE hour >= :lo AND hour < :hi
"""

#: When the order and session writers last ran for this window.
#:
#: This used to read order_customer_type, back when the orders came from
#: there. They no longer do: the writers now pull orders and sessions
#: live from Shopify every hour, so what matters is not how far a daily
#: rebuild reached but whether the hourly job is still running. A table
#: last written two hours ago is a dead cron, and the hours since it
#: will read zero.
#: What the STORE took over the window, from Shopify's own `sales`
#: dataset via landing_store_totals. This is the figure that reconciles
#: with Shopify admin; hourly_campaign_tracker is our own order fetch
#: and lands close but is not the same thing.
_LANDING_STORE_SQL = """
SELECT COALESCE(SUM(gross_sales), 0) AS store_gross,
       COALESCE(SUM(total_sales), 0) AS store_total,
       COALESCE(SUM(orders), 0)      AS store_orders,
       MAX(refreshed_at)             AS store_at
  FROM public.landing_store_totals
 WHERE day >= :lo_day AND day <= :hi_day
"""

_LANDING_FRESHNESS_SQL = """
SELECT MAX(orders_refreshed_at)   AS orders_at,
       MAX(sessions_refreshed_at) AS sessions_at
  FROM public.hourly_landing_tracker
 WHERE hour >= :lo AND hour < :hi
"""


_LANDING_SPEND_ALL_SQL = """
SELECT COALESCE(SUM(meta_spend), 0) AS meta_spend_all
  FROM public.hourly_campaign_tracker
 WHERE hour >= :lo AND hour < :hi
"""


class LandingHourlyPageRow(BaseModel):
    landing_page_path: str
    #: Traffic, from ShopifyQL at hour x landing-page grain.
    sessions: int = 0
    visitors: int = 0
    bounces: int = 0
    cart_additions: int = 0
    reached_checkout: int = 0
    orders: int = 0
    revenue: float = 0.0
    new_customer_orders: int = 0
    new_customer_sales: float = 0.0
    repeat_customer_orders: int = 0
    repeat_customer_sales: float = 0.0
    #: Units across the line items of the orders placed here.
    quantity: int = 0
    meta_spend: float = 0.0
    #: Spend on ads that EARNED an order on this page, not spend on ads
    #: that point at it. The order carries both its own URL and the Meta
    #: ad id in utm_content, so each ad's spend follows its own orders,
    #: split by order share (see scripts/refresh_hourly_landing.py).
    #:
    #: This is the figure to compare with `revenue`: both are keyed on
    #: the order's full_url, so page_roas below is a like-for-like
    #: ratio, which meta_spend / revenue is not. It also covers far more
    #: spend -- 97.5% of account spend against 23.2% on 2026-11-27 --
    #: because an ad created today has no ad_media row yet but still
    #: takes orders within the hour.
    order_spend: float = 0.0
    meta_impressions: int = 0
    #: Meta's own reported conversion value for the ads pointing here.
    meta_conv_value: float = 0.0
    #: Meta's purchase count -- "conversions" on the dashboard.
    meta_purchases: float = 0.0
    ncp: float = 0.0
    #: Meta's number divided by Meta's spend: what the ad platform claims.
    meta_roas: float | None = None
    #: The store's own revenue from people who landed here, over the same
    #: spend. Different question from meta_roas; both are kept.
    shopify_roas: float | None = None
    #: revenue / order_spend -- the only one of these ratios whose
    #: numerator and denominator share a key.
    page_roas: float | None = None
    #: Rates over SESSIONS, so they answer "of the people who LANDED
    #: here, how many...". None rather than 0 when the page had no
    #: sessions: a page nobody visited has no bounce rate, and 0% would
    #: read as a perfect one.
    #:
    #: There is deliberately NO conversion rate and no revenue per
    #: session. `sessions` counts visits that LANDED on this page;
    #: `orders` counts orders PLACED on it, keyed on the order's own
    #: full_url. Measured 2026-11-27 those are different pages for 94%
    #: of ad-driven orders (714 of 756) -- buyers land on a collection
    #: and order from a product. Dividing one by the other invents a
    #: rate from two different populations: it understates collections
    #: and produced a 54.76% "CVR" on a product page with 84 sessions.
    #:
    #: Shopify's own sessions_that_completed_checkout would be the
    #: same-population answer, but GoKwik owns this store's checkout, so
    #: Shopify books 5 completions against 11,146 sessions on the
    #: biggest collection. GA4 sees the real figure and lands daily --
    #: see the note on hourly freshness.
    bounce_rate: float | None = None
    atc_rate: float | None = None
    checkout_rate: float | None = None


class LandingHourRow(BaseModel):
    hour_of_day: int
    sessions: int = 0
    bounces: int = 0
    cart_additions: int = 0
    orders: int = 0
    revenue: float = 0.0
    new_customer_sales: float = 0.0
    repeat_customer_sales: float = 0.0
    meta_spend: float = 0.0
    order_spend: float = 0.0
    meta_conv_value: float = 0.0
    ncp: float = 0.0


class LandingCoverage(BaseModel):
    #: The store's own orders and revenue for these hours, from
    #: hourly_campaign_tracker -- refreshed hourly, so current.
    #: Shopify's own figures for the window: gross is before discounts
    #: and returns, total is the headline Shopify admin shows. Zero when
    #: the store writer has not run for these days.
    store_gross_sales: float = 0.0
    store_total_sales: float = 0.0
    store_orders: int = 0
    all_orders: int
    all_revenue: float
    #: What the page table could place, which is bounded by the daily
    #: order ingest and will trail `all_*` for any day in progress.
    placed_orders: int
    placed_revenue: float
    order_share: float | None = None
    revenue_share: float | None = None
    #: Spend that reached a page row, over all Meta spend in these hours.
    #: `placed_spend` follows the ad creative's URL; `placed_order_spend`
    #: follows the ads' own orders and covers far more of the account.
    placed_spend: float = 0.0
    placed_order_spend: float = 0.0
    all_spend: float = 0.0
    spend_share: float | None = None
    order_spend_share: float | None = None
    #: When the hourly writers last pulled orders / sessions for this
    #: window (UTC). Null when nothing has been written at all.
    data_through: datetime | None = None
    #: True when that pull is too old to trust for a day in progress --
    #: the hours since it will read zero because nothing fetched them,
    #: not because nothing happened.
    stale: bool = False


class LandingSourceRow(LandingHourlyPageRow):
    """One traffic source over the window -- same measures as a page.

    Inherits the page row rather than repeating seventeen fields, so a
    column added to one is never missing from the other.
    """
    source: str = "direct"
    landing_page_path: str = ""


class LandingHourlyResponse(BaseModel):
    pages: list[LandingHourlyPageRow]
    #: The same window split by traffic source instead of by page.
    sources: list[LandingSourceRow] = []
    hours: list[LandingHourRow]
    totals: LandingHourlyPageRow | None
    coverage: LandingCoverage | None
    from_day: date
    to_day: date
    #: Set when the table has never been written for this window, so the
    #: UI can say "not collected yet" instead of showing convincing zeros.
    empty: bool = False
    refreshed_at: datetime | None = None


def _rate_fields(out) -> None:
    """Fill the session-based rates in place.

    Shared by pages, sources and the window total so a page's bounce
    rate and Meta's bounce rate can never be computed two different
    ways. Rates are recomputed from the summed counts, never averaged
    down a column: averaging would weight a page with 3 sessions the
    same as one with 30,000.
    """
    sess = out.sessions
    if sess > 0:
        out.bounce_rate = out.bounces / sess
        out.atc_rate = out.cart_additions / sess
        out.checkout_rate = out.reached_checkout / sess


def _with_rates(row: dict) -> LandingHourlyPageRow:
    """Every ratio recomputed from the summed counts, never averaged.

    Averaging a rate down a column weights a page with 3 sessions the
    same as one with 30,000 and is the classic way a table of
    percentages stops adding up.
    """
    spend = float(row.get("meta_spend") or 0)
    out = LandingHourlyPageRow(**{k: (v or 0) for k, v in row.items()
                                  if k in LandingHourlyPageRow.model_fields})
    if spend > 0:
        out.meta_roas = float(row.get("meta_conv_value") or 0) / spend
        out.shopify_roas = float(row.get("revenue") or 0) / spend
    # The like-for-like one: revenue and order_spend share the order's
    # own URL as their key, so this ratio compares one population.
    order_spend = float(row.get("order_spend") or 0)
    if order_spend > 0:
        out.page_roas = float(row.get("revenue") or 0) / order_spend
    _rate_fields(out)
    return out


@router.get("/landing-hourly", response_model=LandingHourlyResponse)
@cached_analytics(ttl=120.0)
async def get_landing_hourly(
    session: SessionDep,
    day: date | None = Query(default=None,
                             description="IST day, or the LAST day of the window. "
                                         "Default: today."),
    from_day: date | None = Query(default=None,
                                  description="First day of the window. Default: `day`."),
    path: str | None = Query(default=None,
                             description="Restrict the hourly series to one landing page. "
                                         "The page table always covers every page."),
    source: str | None = Query(default=None,
                               description="Restrict everything to one traffic source "
                                           "(meta, google, direct, kwikchat...). The "
                                           "`sources` rollup always covers all of them."),
    limit: int = Query(default=100, ge=1, le=500,
                       description="How many pages to return, biggest revenue first."),
) -> LandingHourlyResponse:
    """Revenue, orders and Meta cost per landing page, by the hour.

    Two shapes in one answer: `pages` is the window totalled per landing
    page, `hours` is the window folded onto 24 hour-of-day rows. A
    dashboard needs both and they come from one table, so one round trip
    serves them rather than two.
    """
    ist = timezone(timedelta(hours=5, minutes=30))
    target = day or datetime.now(ist).date()
    lo_day = from_day or target
    if lo_day > target:
        lo_day = target
    lo = datetime.combine(lo_day, datetime.min.time(), ist)
    hi = datetime.combine(target + timedelta(days=1), datetime.min.time(), ist)

    # Sequential, not gathered: one AsyncSession cannot run two
    # statements at once -- see the note on get_dashboard_all.
    pages = (await session.execute(text(_LANDING_HOURLY_PAGES_SQL),
                                   {"lo": lo, "hi": hi, "limit": limit,
                                    "source": source})).mappings().all()
    hours = (await session.execute(text(_LANDING_HOURLY_HOURS_SQL),
                                   {"lo": lo, "hi": hi, "path": path,
                                    "source": source})).mappings().all()
    cov = (await session.execute(text(_LANDING_COVERAGE_SQL),
                                 {"lo": lo, "hi": hi})).mappings().first()
    fresh = (await session.execute(text(_LANDING_FRESHNESS_SQL),
                                   {"lo": lo, "hi": hi})).mappings().first()
    stamp = (await session.execute(text(
        "SELECT MAX(GREATEST(COALESCE(orders_refreshed_at, meta_refreshed_at), "
        "                    COALESCE(meta_refreshed_at, orders_refreshed_at))) AS at "
        "  FROM public.hourly_landing_tracker WHERE hour >= :lo AND hour < :hi"),
        {"lo": lo, "hi": hi})).scalar()

    spend_all = float((await session.execute(
        text(_LANDING_SPEND_ALL_SQL), {"lo": lo, "hi": hi})).scalar() or 0)
    st = (await session.execute(text(_LANDING_STORE_SQL),
                                {"lo_day": lo_day, "hi_day": target})).mappings().first()
    # The window's own totals, NOT the sum of the returned pages: with a
    # limit in play those are the top N.
    grand = (await session.execute(text(_LANDING_HOURLY_TOTAL_SQL),
                                   {"lo": lo, "hi": hi,
                                    "source": source})).mappings().first()
    src_rows = (await session.execute(text(_LANDING_HOURLY_SOURCES_SQL),
                                      {"lo": lo, "hi": hi, "path": path})).mappings().all()

    page_rows = [_with_rates(dict(r)) for r in pages]

    def _source_row(r: dict) -> LandingSourceRow:
        row = LandingSourceRow(**{k: (v or 0) for k, v in r.items()
                                  if k in LandingSourceRow.model_fields})
        row.source = r.get("source") or "direct"
        spend = float(r.get("meta_spend") or 0)
        if spend > 0:
            row.meta_roas = float(r.get("meta_conv_value") or 0) / spend
            row.shopify_roas = float(r.get("revenue") or 0) / spend
        _rate_fields(row)
        return row

    source_rows = [_source_row(dict(r)) for r in src_rows]
    total = {k: (v or 0) for k, v in dict(grand or {}).items()}
    total["landing_page_path"] = "ALL PAGES"
    placed_spend = float(total.get("meta_spend") or 0)
    placed_order_spend = float(total.get("order_spend") or 0)

    all_orders = int(cov["all_orders"] or 0) if cov else 0
    all_revenue = float(cov["all_revenue"] or 0) if cov else 0.0
    placed_orders = int(total.get("orders") or 0)
    placed_revenue = float(total.get("revenue") or 0)

    # Orders now come from Shopify directly, so this window can hold
    # MORE of them than hourly_campaign_tracker, which was written on
    # its own hourly cadence and may be up to an hour behind. The two
    # are a freshness cross-check, not a numerator over a denominator,
    # and a share above 1 means this table is ahead rather than wrong.
    orders_at = (fresh or {}).get("orders_at")
    now_utc = datetime.now(timezone.utc)
    stale = bool(orders_at and (now_utc - orders_at) > timedelta(minutes=95)
                 and hi > now_utc)

    coverage = LandingCoverage(
        store_gross_sales=float((st or {}).get("store_gross") or 0),
        store_total_sales=float((st or {}).get("store_total") or 0),
        store_orders=int((st or {}).get("store_orders") or 0),
        all_orders=all_orders, all_revenue=all_revenue,
        placed_orders=placed_orders, placed_revenue=placed_revenue,
        order_share=(placed_orders / all_orders) if all_orders else None,
        revenue_share=(placed_revenue / all_revenue) if all_revenue else None,
        placed_spend=placed_spend, placed_order_spend=placed_order_spend,
        all_spend=spend_all,
        spend_share=(placed_spend / spend_all) if spend_all else None,
        order_spend_share=((placed_order_spend / spend_all) if spend_all else None),
        data_through=orders_at, stale=stale)

    return LandingHourlyResponse(
        pages=page_rows,
        sources=source_rows,
        hours=[LandingHourRow(**{k: (v or 0) for k, v in dict(r).items()
                                 if k in LandingHourRow.model_fields}) for r in hours],
        totals=_with_rates(total) if page_rows else None,
        coverage=coverage,
        from_day=lo_day, to_day=target,
        empty=not page_rows,
        refreshed_at=stamp,
    )


_LANDING_ADS_MEASURES = """
       COALESCE(SUM(t.spend), 0)            AS spend,
       COALESCE(SUM(t.impressions), 0)      AS impressions,
       COALESCE(SUM(t.sessions), 0)         AS sessions,
       COALESCE(SUM(t.visitors), 0)         AS visitors,
       COALESCE(SUM(t.bounces), 0)          AS bounces,
       COALESCE(SUM(t.cart_additions), 0)   AS cart_additions,
       COALESCE(SUM(t.duration_seconds), 0) AS duration_seconds,
       COALESCE(SUM(t.sessions_on_page), 0) AS sessions_on_page,
       COALESCE(SUM(t.orders), 0)           AS orders,
       COALESCE(SUM(t.revenue), 0)          AS revenue,
       COALESCE(SUM(t.new_orders), 0)       AS new_orders,
       COALESCE(SUM(t.new_sales), 0)        AS new_sales,
       COALESCE(SUM(t.rep_orders), 0)       AS rep_orders,
       COALESCE(SUM(t.rep_sales), 0)        AS rep_sales,
       COALESCE(SUM(t.quantity), 0)         AS quantity
"""

# The landing URL is joined at read time, never stored on the row, so a
# corrected ad map corrects every past hour as well. ad_media first (a
# URL read from the creative), then the Ads Manager export.
_LANDING_ADS_SQL = f"""
WITH seen AS (
  -- The page most of each ad's sessions landed on, as Shopify saw it,
  -- and what share of the ad's sessions that page took.
  SELECT DISTINCT ON (ad_id) ad_id, landing_page_path AS seen_page,
         s::float / NULLIF(tot, 0) AS seen_share
    FROM (SELECT ad_id, landing_page_path, SUM(sessions) AS s,
                 SUM(SUM(sessions)) OVER (PARTITION BY ad_id) AS tot
            FROM public.ad_landing_seen
           WHERE day >= :lo_day AND day <= :hi_day
           GROUP BY ad_id, landing_page_path) x
   ORDER BY ad_id, s DESC
)
SELECT t.ad_id,
       MAX(sn.seen_page)                                       AS seen_page,
       MAX(sn.seen_share)                                      AS seen_share,
       MAX(l.ad_name)                                          AS ad_name,
       MAX(l.campaign_name)                                    AS campaign_name,
       MAX(l.account_name)                                     AS account_name,
       MAX(COALESCE(m.landing_page_url, g.landing_page_url))   AS landing_page_url,
       {_LANDING_ADS_MEASURES}
  FROM public.hourly_ad_tracker t
  LEFT JOIN public.ad_lifecycle   l ON l.ad_id = t.ad_id
  LEFT JOIN public.ad_media       m ON m.ad_id = t.ad_id
  LEFT JOIN public.ad_landing_map g ON g.ad_id = t.ad_id
  LEFT JOIN seen                 sn ON sn.ad_id = t.ad_id
 WHERE t.hour >= :lo AND t.hour < :hi
 GROUP BY t.ad_id
 ORDER BY SUM(t.spend) DESC, SUM(t.sessions) DESC, SUM(t.revenue) DESC
 LIMIT :limit
"""

# The same ads folded onto the 24 hours of the day, for the hourly chart.
_LANDING_ADS_HOURS_SQL = f"""
SELECT EXTRACT(HOUR FROM t.hour AT TIME ZONE 'Asia/Kolkata')::int AS hour_of_day,
       {_LANDING_ADS_MEASURES}
  FROM public.hourly_ad_tracker t
 WHERE t.hour >= :lo AND t.hour < :hi
 GROUP BY 1 ORDER BY 1
"""

_LANDING_ADS_TOTAL_SQL = f"""
SELECT COUNT(DISTINCT t.ad_id) AS ads, {_LANDING_ADS_MEASURES}
  FROM public.hourly_ad_tracker t
 WHERE t.hour >= :lo AND t.hour < :hi
"""


class LandingAdRow(BaseModel):
    ad_id: str = ""
    ad_name: str | None = None
    campaign_name: str | None = None
    #: The Meta ad account the ad runs in.
    account_name: str | None = None
    #: From the ad map: the creative's own URL, else the Ads Manager
    #: export. None when the ad is in neither.
    landing_page_url: str | None = None
    landing_page_path: str | None = None
    spend: float = 0.0
    impressions: int = 0
    #: Shopify sessions whose utm_content is this ad.
    sessions: int = 0
    visitors: int = 0
    bounces: int = 0
    cart_additions: int = 0
    bounce_rate: float | None = None
    atc_rate: float | None = None
    avg_session_seconds: float | None = None
    #: Share of the ad's sessions that Shopify saw land on the mapped
    #: page -- the check on the map itself.
    page_match: float | None = None
    #: Where most of the ad's sessions really landed, per Shopify, and
    #: that page's share of them. Independent of the ad map.
    seen_page: str | None = None
    seen_share: float | None = None
    #: match: the map and Shopify agree. mismatch: they name different
    #: pages. unmapped: the ad is not in the map. no_sessions: Shopify
    #: saw no session for the ad, so there is nothing to check against.
    page_status: str | None = None
    #: Shopify orders whose utm_content is this ad.
    orders: int = 0
    revenue: float = 0.0
    new_orders: int = 0
    new_sales: float = 0.0
    rep_orders: int = 0
    rep_sales: float = 0.0
    quantity: int = 0
    #: Sessions, orders and spend all belong to the same ad here, so
    #: unlike the page table these two ratios compare one population.
    cvr: float | None = None
    roas: float | None = None


class LandingAdPageRow(LandingAdRow):
    """The ads rolled up onto the landing page the ad map gives them.

    This is the page view the ad map exists for: an order counts for
    the page its AD sent the buyer to, wherever on the site the order
    was finally placed, so a collection page gets the sales its ads
    earned even though the checkout happened on a product page.
    """
    ad_count: int = 0


class LandingAdsFunnel(BaseModel):
    """How much of the store's sales the by-ad view accounts for.

    Three nested amounts: everything Shopify booked, the part whose
    orders name a Meta ad, and the part of that whose ad the map can
    place on a landing page. The first is Shopify's total sales (after
    returns); the other two are order values at the time of sale.
    """
    store_sales: float = 0.0
    store_orders: int = 0
    ad_sales: float = 0.0
    ad_orders: int = 0
    mapped_sales: float = 0.0
    mapped_orders: int = 0


class LandingAdHourRow(BaseModel):
    hour_of_day: int
    spend: float = 0.0
    sessions: int = 0
    bounces: int = 0
    cart_additions: int = 0
    orders: int = 0
    revenue: float = 0.0
    new_sales: float = 0.0
    rep_sales: float = 0.0
    quantity: int = 0


class LandingAdsResponse(BaseModel):
    funnel: LandingAdsFunnel = LandingAdsFunnel()
    hours: list[LandingAdHourRow] = []
    from_day: date
    to_day: date
    #: One row per mapped landing page, biggest spend first. Ads the
    #: map does not know are gathered in one row with a null path.
    pages: list[LandingAdPageRow] = []
    ads: list[LandingAdRow]
    totals: LandingAdRow
    ad_count: int = 0
    empty: bool = False


def _ad_row(row: dict) -> LandingAdRow:
    out = LandingAdRow(**{k: (v if v is not None else LandingAdRow.model_fields[k].default)
                          for k, v in row.items() if k in LandingAdRow.model_fields})
    if out.landing_page_url:
        out.landing_page_path = page_path(out.landing_page_url) or None
    sess = out.sessions
    if sess > 0:
        out.bounce_rate = out.bounces / sess
        out.atc_rate = out.cart_additions / sess
        out.avg_session_seconds = float(row.get("duration_seconds") or 0) / sess
        out.cvr = out.orders / sess
        if out.landing_page_path:
            out.page_match = float(row.get("sessions_on_page") or 0) / sess
    if out.spend >= _ROAS_MIN_SPEND:
        out.roas = out.revenue / out.spend
    if not out.landing_page_path:
        out.page_status = "unmapped"
    elif not out.seen_page:
        out.page_status = "no_sessions"
    else:
        out.page_status = "match" if out.seen_page == out.landing_page_path else "mismatch"
    return out


# Two paths, one handler. Ad blockers drop any request whose URL has
# "-ads" in it, which left this tab blank for anyone running one; the
# dashboard calls the neutral path and the old one stays for callers
# that already have it.
@router.get("/landing-creatives", response_model=LandingAdsResponse)
@router.get("/landing-ads", response_model=LandingAdsResponse)
@cached_analytics(ttl=120.0)
async def get_landing_ads(
    session: SessionDep,
    day: date | None = Query(default=None,
                             description="IST day, or the LAST day of the window. "
                                         "Default: today."),
    from_day: date | None = Query(default=None,
                                  description="First day of the window. Default: `day`."),
    limit: int = Query(default=300, ge=1, le=2000,
                       description="How many ads to return, biggest spend first."),
) -> LandingAdsResponse:
    """Spend, Shopify sessions and Shopify orders per Meta ad, for a window.

    Everything is tied to the ad: spend by its id, sessions and orders by
    utm_content. The landing page shown is the one the ad map names for
    the ad, not the URL an order happened to be placed on.
    """
    ist = timezone(timedelta(hours=5, minutes=30))
    target = day or datetime.now(ist).date()
    lo_day = min(from_day or target, target)
    bounds = {"lo": datetime.combine(lo_day, datetime.min.time(), ist),
              "hi": datetime.combine(target + timedelta(days=1), datetime.min.time(), ist)}
    # Every ad, not the first `limit`: the page rollup below has to
    # cover the whole account or its pages would not add up to it.
    rows = (await session.execute(
        text(_LANDING_ADS_SQL),
        {**bounds, "limit": 100000, "lo_day": lo_day, "hi_day": target})).mappings().all()

    summed = ("spend", "impressions", "sessions", "visitors", "bounces",
              "cart_additions", "duration_seconds", "sessions_on_page", "orders",
              "revenue", "new_orders", "new_sales", "rep_orders", "rep_sales", "quantity")
    by_page: dict[str | None, dict] = {}
    for r in rows:
        path = (page_path(r["landing_page_url"]) or None) if r["landing_page_url"] else None
        b = by_page.setdefault(path, {k: 0 for k in summed} | {"ad_count": 0})
        b["ad_count"] += 1
        for k in summed:
            b[k] += float(r[k] or 0)
    pages = []
    for path, b in by_page.items():
        ints = {k: int(b[k]) for k in ("impressions", "sessions", "visitors", "bounces",
                                       "cart_additions", "orders", "new_orders",
                                       "rep_orders", "quantity", "ad_count")}
        pr = LandingAdPageRow(**{**_ad_row({**b, **ints}).model_dump(), "ad_count": ints["ad_count"]})
        pr.landing_page_path = path
        pr.page_status = None
        if path and pr.sessions:
            pr.page_match = b["sessions_on_page"] / pr.sessions
        pages.append(pr)
    pages.sort(key=lambda x: (-x.spend, -x.revenue))
    rows = rows[:limit]
    st = (await session.execute(text(_LANDING_STORE_SQL),
                                {"lo_day": lo_day, "hi_day": target})).mappings().first() or {}
    funnel = LandingAdsFunnel(
        store_sales=float(st.get("store_total") or 0),
        store_orders=int(st.get("store_orders") or 0),
        ad_sales=sum(x.revenue for x in pages), ad_orders=sum(x.orders for x in pages),
        mapped_sales=sum(x.revenue for x in pages if x.landing_page_path),
        mapped_orders=sum(x.orders for x in pages if x.landing_page_path))
    total = dict((await session.execute(text(_LANDING_ADS_TOTAL_SQL),
                                        bounds)).mappings().first() or {})
    totals = _ad_row(total)
    totals.ad_id = "All ads"
    totals.page_status = None
    return LandingAdsResponse(
        from_day=lo_day, to_day=target,
        pages=pages, funnel=funnel,
        hours=[LandingAdHourRow(**{k: v for k, v in dict(h).items()
                                   if k in LandingAdHourRow.model_fields})
               for h in (await session.execute(text(_LANDING_ADS_HOURS_SQL),
                                               bounds)).mappings().all()],
        ads=[_ad_row(dict(r)) for r in rows],
        totals=totals, ad_count=int(total.get("ads") or 0), empty=not rows)


@router.get("/hourly-tracker", response_model=HourlyTrackerResponse)
@cached_analytics(ttl=120.0)
async def get_hourly_tracker(
    session: SessionDep,
    day: date | None = Query(default=None,
                             description="IST day, or the LAST day of the window. "
                                         "Default: today."),
    from_day: date | None = Query(default=None,
                                  description="First day of the window. Default: `day`, "
                                              "i.e. a single day."),
    compare_to: date | None = Query(
        default=None, description="Last day of the comparison window. Default: the day "
                                  "before the window starts."),
    compare_from: date | None = Query(
        default=None, description="First day of the comparison window. Default: a window "
                                  "of the same length as the main one."),
    compare: bool = Query(
        default=True, description="false asks for NO comparison at all. Absent is not "
                                  "the same thing: it means 'use the default window'."),
) -> HourlyTrackerResponse:
    """The campaign tracker, hour by hour, against another window.

    A WINDOW OF SEVERAL DAYS IS FOLDED ONTO TWENTY-FOUR ROWS, one per
    hour-of-day, summed. That keeps the section hourly -- the question
    it answers is when in the day the business trades -- and keeps the
    payload the same size whether one day is asked for or ninety.

    The comparison defaults to the window of equal length immediately
    before this one, so "last 7 days" compares against the 7 before it
    without the caller having to do the arithmetic.
    """
    ist_now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    target = day or ist_now.date()
    window = _day_span(from_day or target, target)

    # The comparison window matches the main one in LENGTH, not just in
    # end date. Comparing seven days against one would read as a
    # collapse that never happened.
    if not compare:
        # Asked for explicitly. An ABSENT compare_to means "default",
        # so there has to be a way to say "none" that is not an absent
        # date -- and it halves the rows this has to read.
        base_window = []
        baseline = window[0] - timedelta(days=1)
    elif compare_to or compare_from:
        c_end = compare_to or (compare_from + timedelta(days=len(window) - 1))
        base_window = _day_span(compare_from or c_end, c_end)
        baseline = base_window[-1]
    else:
        c_end = window[0] - timedelta(days=1)
        base_window = _day_span(c_end - timedelta(days=len(window) - 1), c_end)
        baseline = base_window[-1]

    days = sorted({*window, *base_window})
    result = (await session.execute(text(_HOURLY_TRACKER_SQL),
                                    {"days": days})).mappings().all()

    # Two statements rather than one: the span covers the whole table
    # while the rows are two days of it, and folding them together
    # would mean re-deriving the span per row.
    #
    # Sequential, NOT asyncio.gather. One AsyncSession cannot run two
    # statements at once -- see the note on get_dashboard_all, where
    # gathering on a single session raised InterfaceError ("another
    # operation is in progress") and 500'd every call. Both queries
    # ride the day_ist index: 9 blocks for this one.
    span_row = (await session.execute(text(
        "SELECT MIN(day_ist) AS first_day, MAX(day_ist) AS last_day, "
        # Asked here so a deploy that has not loaded returns yet costs
        # no extra round trip and raises nothing.
        "to_regclass('public.return_prime_requests') IS NOT NULL AS has_returns "
        "FROM public.hourly_campaign_tracker"))).mappings().first() or {}
    raw = [dict(r) for r in result]
    if span_row.get("has_returns") and raw:
        returned = {
            (r["day_ist"], r["hour_of_day"]): r
            for r in (await session.execute(
                text(_RETURN_PRIME_HOURLY_SQL),
                {"lo": min(days), "hi": max(days)})).mappings().all()}
        for m in raw:
            hit = returned.get((m["day_ist"], m["hour_of_day"]))
            # Zero, not NULL, for an hour with none: the table is
            # loaded, so "nothing came back" is a measurement.
            m["rp_return_value"] = hit["rp_return_value"] if hit else 0.0
            m["rp_return_orders"] = hit["rp_return_orders"] if hit else 0
            m["rp_return_qty"] = hit["rp_return_qty"] if hit else 0
    win, base = set(window), set(base_window)
    # The days that ACTUALLY produced rows, not the days asked for. A
    # "last 90 days" against a table holding fifty would otherwise
    # report a 90-day window and a first day nobody has ingested --
    # the count is what the figures are built from, so it has to be
    # the days that exist.
    covered = sorted({m["day_ist"] for m in raw if m["day_ist"] in win})
    covered_base = sorted({m["day_ist"] for m in raw if m["day_ist"] in base})
    today_rows = [_derive_hourly(m)
                  for m in _merge_hours([m for m in raw if m["day_ist"] in win])]
    base_rows = [_derive_hourly(m)
                 for m in _merge_hours([m for m in raw if m["day_ist"] in base])]

    # The live hour is a property of the window's LAST day, not of the
    # merged rows: once several days are folded together hour 23 exists
    # for the complete ones even while today has not reached it, and
    # taking the max off the merge would report the window as finished.
    latest = max((m["hour_of_day"] for m in raw if m["day_ist"] == target),
                 default=None)
    # Clamp the baseline to the hours the window has actually reached.
    # On a multi-day window only the newest day is partial, so the clamp
    # is applied to the comparison's newest day alone -- clamping the
    # whole of it would throw away complete days to match one that is
    # still filling.
    if latest is None or latest >= 23 or len(base_window) == 0:
        clamped_raw = [m for m in raw if m["day_ist"] in base]
    else:
        clamped_raw = [m for m in raw if m["day_ist"] in base
                       and (m["day_ist"] != baseline or m["hour_of_day"] <= latest)]
    clamped = [_derive_hourly(m) for m in _merge_hours(clamped_raw)]

    sources = _rank_sources(today_rows)

    return HourlyTrackerResponse(
        rows=today_rows,
        sources=sources,
        compare_rows=base_rows,
        today=_totals(target, today_rows, covered or window),
        compare=_totals(baseline, clamped, covered_base or base_window),
        compare_full=_totals(baseline, base_rows, covered_base or base_window),
        latest_hour=latest,
        fetched_at=ist_now,
        first_day=span_row.get("first_day"),
        last_day=span_row.get("last_day"),
    )


# ----------------------------------------------------------------------
# Inventory tracker: master SKU -> colour SKU -> variant SKU
#
# Built from Shopify alone. The codes are parsed out of the variant SKU
# by scripts/refresh_inventory_tracker.py, which also applies the
# one-quantity-per-SKU rule (ACTIVE listing preferred) that CPIS uses --
# the two must agree or the same garment reads differently in two places.
_INVENTORY_SQL = """
SELECT i.master_sku, i.colour_sku, i.variant_sku, i.size, i.size_rank,
       i.units, i.in_stock, i.oversold, i.product_title, i.variant_title,
       -- Virtual stock is PROMISED, not held, so it is carried beside
       -- the real count and never folded into it. A left join: most
       -- SKUs have none, and absent means none rather than unknown.
       COALESCE(v.virtual_units, 0) AS virtual_units
  FROM public.inventory_variant_current i
  LEFT JOIN public.virtual_inventory_current v
         ON v.variant_sku = upper(i.variant_sku)
 WHERE i.unparsed_reason IS NULL
 ORDER BY i.master_sku, i.colour_sku, i.size_rank NULLS LAST, i.variant_sku
"""

#: The production sheet, at colour grain, for the side-by-side.
#:
#: Its rate is taken AS THE SHEET WRITES IT and never recomputed from
#: its own size columns: the comparison is only honest if each side
#: keeps its own arithmetic, and a difference in the rate is itself a
#: finding rather than something to normalise away.
_SHEET_SQL = """
SELECT colour_sku, total_stock, colour_instock_rate, stock_by_size,
       colour_instock_status, scm_comment, sheet_as_of
  FROM public.production_sheet_oos
"""


class InventoryVariant(BaseModel):
    variant_sku: str
    size: str | None
    units: int | None
    in_stock: bool
    oversold: bool
    #: Promised, not held. Never added to `units`.
    virtual_units: int = 0


class InventoryNode(BaseModel):
    """A master or a colour. Both carry the same three measures, so a
    colour can be judged by the same yardstick as the product above it."""
    sku: str
    title: str | None = None
    variants: int
    #: Variant SKUs with units > 0. A COUNT, as CPIS reports it.
    in_stock: int
    #: in_stock / variants.
    var_in_stock_rate: float | None
    sizes: int
    sizes_in_stock: int
    #: Distinct sizes available in ANY colour / distinct sizes. Catches
    #: size-run gaps the variant rate hides: a product can be 31% on
    #: variants and still offer every size somewhere.
    size_in_stock_rate: float | None
    units: int
    #: Virtual (promised) stock, summed. Deliberately NOT added to
    #: `units` anywhere -- a shelf count and a promise are different
    #: things, and a page that quietly sums them tells you that you
    #: have stock you cannot ship.
    virtual_units: int = 0
    oversold: int
    #: The production sheet's figures for the same SKU, and the gap.
    #: None means the sheet does not carry this SKU at all.
    sheet_units: int | None = None
    sheet_rate: float | None = None
    #: shopify units - sheet units. Positive means Shopify reads higher.
    gap: int | None = None
    sheet_status: str | None = None
    colours: list["InventoryNode"] | None = None
    items: list[InventoryVariant] | None = None


class VirtualImport(BaseModel):
    """Provenance of the virtual-inventory load currently on screen.

    This table has no automatic refresh by design -- the file is
    maintained by hand -- so a figure with no visible age is a figure
    nobody can judge. Which file, how many SKUs, and when.
    """
    source_file: str | None = None
    imported_at: datetime | None = None
    skus: int = 0
    units: int = 0
    #: In the file but matching no Shopify variant, so invisible on the
    #: page. Reported rather than dropped.
    unmatched: int = 0


class InventoryResponse(BaseModel):
    #: When the Shopify reading was taken, to the second. A date would
    #: read as frozen now that the refresh is hourly -- the whole point
    #: of an hourly tracker is being able to see that it moved.
    as_of: datetime | None
    #: When the SHEET last recalculated. Shown beside `as_of` because
    #: the two sides are snapshots of different moments and every gap
    #: has to be read in that light.
    sheet_as_of: datetime | None = None
    masters: list[InventoryNode]
    totals: InventoryNode
    #: Colours present in one source only. NOT a stock discrepancy --
    #: a SKU the other side has never heard of is a catalogue
    #: difference, and ranking it as a gap would bury the real ones.
    shopify_only: list[str] = []
    sheet_only: list[str] = []
    virtual: VirtualImport = VirtualImport()


def _roll_up(sku: str, title: str | None, rows: list[dict]) -> dict:
    """The three measures for one group of variant rows.

    Sizes are counted DISTINCT across the group, so at master level a
    size counts as available when any colour has it -- which is the
    definition, and why this cannot be summed from the colour rows
    beneath it.
    """
    sizes = {r["size"] for r in rows if r["size"]}
    in_sizes = {r["size"] for r in rows if r["size"] and r["in_stock"]}
    n_in = sum(1 for r in rows if r["in_stock"])
    return {
        "sku": sku, "title": title, "variants": len(rows), "in_stock": n_in,
        "var_in_stock_rate": (n_in / len(rows)) if rows else None,
        "sizes": len(sizes), "sizes_in_stock": len(in_sizes),
        "size_in_stock_rate": (len(in_sizes) / len(sizes)) if sizes else None,
        "units": sum(r["units"] or 0 for r in rows),
        "virtual_units": sum(r.get("virtual_units") or 0 for r in rows),
        "oversold": sum(1 for r in rows if r["oversold"]),
    }


@router.get("/inventory", response_model=InventoryResponse)
@cached_analytics(ttl=300.0)
async def get_inventory(session: SessionDep) -> InventoryResponse:
    """Live inventory, master SKU to colour SKU to variant SKU."""
    result = await session.execute(text(_INVENTORY_SQL))
    rows = [dict(r) for r in result.mappings()]
    if not rows:
        empty = _roll_up("ALL", None, [])
        return InventoryResponse(as_of=None, masters=[], totals=InventoryNode(**empty))

    sheet_rows = await session.execute(text(_SHEET_SQL))
    sheet = {r["colour_sku"].upper(): dict(r) for r in sheet_rows.mappings()}

    by_master: dict[str, list[dict]] = {}
    for r in rows:
        by_master.setdefault(r["master_sku"], []).append(r)

    masters: list[InventoryNode] = []
    for msku, mrows in by_master.items():
        by_colour: dict[str, list[dict]] = {}
        for r in mrows:
            by_colour.setdefault(r["colour_sku"], []).append(r)
        colours = []
        for csku, crows in by_colour.items():
            node = _roll_up(csku, crows[0]["product_title"], crows)
            sh = sheet.get(csku.upper())
            if sh is not None:
                node["sheet_units"] = sh["total_stock"]
                node["sheet_rate"] = (float(sh["colour_instock_rate"])
                                      if sh["colour_instock_rate"] is not None else None)
                node["sheet_status"] = sh["colour_instock_status"]
                if sh["total_stock"] is not None:
                    node["gap"] = node["units"] - sh["total_stock"]
            colours.append(InventoryNode(
                **node,
                items=[InventoryVariant(variant_sku=r["variant_sku"], size=r["size"],
                                        units=r["units"], in_stock=r["in_stock"],
                                        oversold=r["oversold"],
                                        virtual_units=r["virtual_units"] or 0)
                       for r in crows],
            ))

        mnode = _roll_up(msku, mrows[0]["product_title"], mrows)
        # A master's sheet figure is the sum of the colours the sheet
        # actually carries. Colours it has never heard of are left out
        # rather than counted as zero -- a missing SKU is not empty
        # stock, and treating it as such would invent a gap the size of
        # the whole colour.
        known = [c for c in colours if c.sheet_units is not None]
        if known:
            mnode["sheet_units"] = sum(c.sheet_units for c in known)
            mnode["gap"] = sum(c.units for c in known) - mnode["sheet_units"]
            rates = [c.sheet_rate for c in known if c.sheet_rate is not None]
            mnode["sheet_rate"] = (sum(rates) / len(rates)) if rates else None
        masters.append(InventoryNode(**mnode, colours=colours))

    # Worst first: an inventory page is opened to find what is broken.
    masters.sort(key=lambda m: (m.var_in_stock_rate if m.var_in_stock_rate is not None else 1))

    as_of = await session.execute(
        # COALESCE because a row built from the daily export has no
        # instant to report, only a date. Casting the date rather than
        # returning null keeps the field populated through the switch.
        text("SELECT COALESCE(max(as_of_at), max(as_of_date)::timestamptz) AS d "
             "  FROM public.inventory_variant_current"))

    shop_colours = {r["colour_sku"].upper() for r in rows}
    totals = _totals_node(rows, masters)
    matched = [c for m in masters for c in (m.colours or []) if c.sheet_units is not None]
    if matched:
        totals["sheet_units"] = sum(c.sheet_units for c in matched)
        totals["gap"] = sum(c.units for c in matched) - totals["sheet_units"]

    vmeta = await session.execute(text("""
        SELECT max(source_file) AS source_file, max(imported_at) AS imported_at,
               count(*)::int AS skus, COALESCE(sum(virtual_units),0)::int AS units,
               count(*) FILTER (WHERE i.variant_sku IS NULL)::int AS unmatched
          FROM public.virtual_inventory_current v
          LEFT JOIN public.inventory_variant_current i
                 ON upper(i.variant_sku) = v.variant_sku AND i.unparsed_reason IS NULL
    """))
    vrow = vmeta.mappings().first()

    return InventoryResponse(
        as_of=as_of.mappings().first()["d"],
        virtual=VirtualImport(**dict(vrow)) if vrow else VirtualImport(),
        sheet_as_of=next((v["sheet_as_of"] for v in sheet.values() if v["sheet_as_of"]), None),
        masters=masters,
        totals=InventoryNode(**totals),
        shopify_only=sorted(shop_colours - set(sheet)),
        sheet_only=sorted(set(sheet) - shop_colours),
    )


def _totals_node(rows: list[dict], masters: list[InventoryNode]) -> dict:
    """The store-wide row.

    Everything rolls up by summing EXCEPT the size rate, which cannot.
    Taken across all 80 products, "distinct sizes available in any
    colour" is every size the store sells, so it reads 100% on a day
    when half the range has holes in it -- true by the definition and
    worthless as a headline.

    So the store-wide size rate is the MEAN of the per-product rates,
    which is the question anyone asking it means: how complete is a
    typical product's size run. Each product counts once, a six-variant
    product the same as a seventy-variant one, because the rate being
    averaged is already a proportion.
    """
    node = _roll_up("ALL", None, rows)
    rates = [m.size_in_stock_rate for m in masters if m.size_in_stock_rate is not None]
    node["size_in_stock_rate"] = (sum(rates) / len(rates)) if rates else None
    node["sizes_in_stock"] = sum(1 for m in masters
                                 if m.size_in_stock_rate is not None
                                 and m.size_in_stock_rate >= 0.999)
    node["sizes"] = len(rates)
    return node


# ----------------------------------------------------------------------
class VirtualRow(BaseModel):
    variant_sku: str
    size: str | None
    virtual_units: int
    #: False when no Shopify variant carries this SKU, so the row is
    #: stored but invisible on the inventory page. Shown here because
    #: this view is the file as ingested, and a row silently missing
    #: from the page should still be findable.
    matched: bool


class VirtualSheet(BaseModel):
    source_file: str | None
    imported_at: datetime | None
    rows: list[VirtualRow]


@router.get("/inventory/virtual", response_model=VirtualSheet)
@cached_analytics(ttl=300.0)
async def get_virtual_inventory(session: SessionDep) -> VirtualSheet:
    """The ingested virtual-inventory file, as rows.

    Separate from /inventory rather than folded into it: the tree
    endpoint is already half a megabyte and almost nobody opening the
    inventory page wants all 280 source rows with it.
    """
    result = await session.execute(text("""
        SELECT v.variant_sku, v.size, v.virtual_units,
               (i.variant_sku IS NOT NULL) AS matched,
               v.source_file, v.imported_at
          FROM public.virtual_inventory_current v
          LEFT JOIN public.inventory_variant_current i
                 ON upper(i.variant_sku) = v.variant_sku
                AND i.unparsed_reason IS NULL
         ORDER BY v.variant_sku
    """))
    rows = [dict(r) for r in result.mappings()]
    return VirtualSheet(
        source_file=rows[0]["source_file"] if rows else None,
        imported_at=rows[0]["imported_at"] if rows else None,
        rows=[VirtualRow(**{k: r[k] for k in
                            ("variant_sku", "size", "virtual_units", "matched")})
              for r in rows],
    )



# ----------------------------------------------------------------------
class CoinDay(BaseModel):
    day: date
    orders: int
    coin_orders: int
    coins: int
    attach_rate: float | None
    cost: float
    coin_only: int
    shipped: int
    prepaid: int
    partial: int
    cod: int
    bundle_no_coin: int
    ship_now: int
    call_list: int
    address_bad: int


class CoinShipment(BaseModel):
    """Where the coin orders stand on getting out of the door.

    A different cut from the dispatch buckets above it: those answer
    "what is stopping this parcel", this answers "how many can go
    today". The two populations are the same orders counted by
    different questions and are not meant to reconcile line for line.

    WHAT CLEARS AN ORDER. Prepaid is cleared because the money is
    already in. A COD is cleared once GoKwik has scored it LOW, or
    once the desk has rung it and tagged `silver-cod-verified`.
    Everything else pending is held: medium and high risk, and COD
    that carries no score at all -- never scored is not the same as
    scored safe, and shipping an unchecked COD is the mistake this
    split exists to prevent.

    The two sub-counts PARTITION the pending orders, so they add back
    to it exactly. A low-risk COD is cleared, by the rule above; there
    are enough of them that reading it the other way would move the
    held count several-fold, which is why the rule is written out
    rather than left to the column names.
    """
    #: The window these counts cover. Null means the whole promotion.
    first_day: date | None = None
    last_day: date | None = None
    #: Every coin order placed in the window.
    total: int
    #: Already fulfilled in Shopify.
    shipped: int
    #: total - shipped. What is still to go out.
    pending: int
    #: Prepaid, low risk, or rung and verified.
    cleared: int
    #: Medium or high risk, or COD with no score.
    held: int


class CoinsResponse(BaseModel):
    """The gift-coin promotion, every day it has run.

    Separate from the P&L because the question is cumulative -- how
    many have gone out and what have they cost -- while the P&L asks
    what one day earned.
    """
    #: Rupees per COIN. Mirrors the P&L's editable rate; the page can
    #: override it, and the API states what it used.
    coin_cost: float
    first_day: date | None
    last_day: date | None
    days: list[CoinDay]
    total_orders: int
    total_coin_orders: int
    total_coins: int
    total_cost: float
    #: Coin orders over all orders, across the whole run.
    attach_rate: float | None
    #: Shipment standing for the SELECTED window, not the whole run --
    #: the only block here that moves with the date control.
    shipment: CoinShipment | None = None
    #: How many orders the five dispatch buckets partition. Counted
    #: from the same rows as the buckets themselves, so the strip adds
    #: up; it differs slightly from total_coin_orders, which is summed
    #: from the per-hour columns.
    dispatch_orders: int = 0
    #: The dispatch desk's breakdown of the same coin population.
    #: Payment and fulfilment are read when the hour is ingested and
    #: both move afterwards, so a past day holds the state as it was
    #: then. The page says so rather than implying these are live.
    total_coin_only: int
    total_shipped: int
    total_prepaid: int
    total_partial: int
    total_cod: int
    #: The dispatch buckets. Every counted coin order is in exactly
    #: one of shipped / coin_only / address_bad / call_list / ship_now,
    #: so these five sum to total_coin_orders.
    total_ship_now: int
    total_call_list: int
    total_address_bad: int
    #: Crosses the buckets rather than partitioning them.
    total_watchlist: int
    #: NOT part of the coin counts -- these orders carry no coin at
    #: all. Orders that looked eligible and went out without one.
    total_bundle_no_coin: int


_COINS_SQL = """
SELECT day_ist AS day,
       COALESCE(sum(pnl_orders), 0)::int         AS orders,
       COALESCE(sum(silver_coin_orders), 0)::int AS coin_orders,
       COALESCE(sum(silver_coin_qty), 0)::int    AS coins,
       COALESCE(sum(coin_only_orders), 0)::int    AS coin_only,
       COALESCE(sum(coin_shipped_orders), 0)::int AS shipped,
       COALESCE(sum(coin_prepaid_orders), 0)::int AS prepaid,
       COALESCE(sum(coin_partial_orders), 0)::int AS partial,
       COALESCE(sum(coin_cod_orders), 0)::int     AS cod,
       COALESCE(sum(bundle_no_coin_orders), 0)::int AS bundle_no_coin,
       COALESCE(sum(coin_ship_now_orders), 0)::int    AS ship_now,
       COALESCE(sum(coin_call_list_orders), 0)::int   AS call_list,
       COALESCE(sum(coin_address_bad_orders), 0)::int AS address_bad
  FROM public.hourly_campaign_tracker
 GROUP BY day_ist
HAVING COALESCE(sum(silver_coin_orders), 0) > 0
 ORDER BY day_ist
"""


_COIN_DISPATCH_SQL = """
-- The desk's buckets, counted from the ORDER ROWS rather than from the
-- per-hour columns on hourly_campaign_tracker.
--
-- Those columns are frozen at the hour an order was written and never
-- revisited, so a parcel that ships three days after the order was
-- placed stayed "not yet fulfilled" for ever: shipped read well under
-- what Shopify said, and the error grew with order age, always
-- understating dispatch and overstating the backlog.
--
-- The two sources are also different POPULATIONS -- the hourly column
-- and this table disagree on what counts as a coin order, by enough to
-- notice -- so the numerator and the denominator have to come
-- from the same place or the five buckets stop summing to the total
-- they are drawn under.
SELECT COUNT(*) FILTER (WHERE bucket <> 'bundle_no_coin')  AS coin_orders,
       COUNT(*) FILTER (WHERE bucket = 'ship_now')         AS ship_now,
       COUNT(*) FILTER (WHERE bucket = 'call_list')        AS call_list,
       COUNT(*) FILTER (WHERE bucket = 'address_bad')      AS address_bad,
       COUNT(*) FILTER (WHERE bucket = 'shipped')          AS shipped,
       COUNT(*) FILTER (WHERE bucket = 'coin_only')        AS coin_only,
       COUNT(*) FILTER (WHERE bucket = 'bundle_no_coin')   AS bundle_no_coin
  FROM public.silver_coin_order
"""


_COIN_SHIPMENT_SQL = """
SELECT MIN(day_ist) AS first_day,
       MAX(day_ist) AS last_day,
       COUNT(*)                                            AS total,
       COUNT(*) FILTER (WHERE shipped)                     AS shipped,
       COUNT(*) FILTER (WHERE NOT shipped)                 AS pending,
       COUNT(*) FILTER (WHERE NOT shipped AND cleared)     AS cleared,
       COUNT(*) FILTER (WHERE NOT shipped AND NOT cleared) AS held
  FROM (
    SELECT day_ist,
           COALESCE(fulfillment ILIKE 'fulfilled', false) AS shipped,
           -- Prepaid: the money is in. Low: GoKwik scored it safe.
           -- cod_verified: the desk rang it. Anything else pending is
           -- held -- including COD with NO score, because never
           -- scored is not the same as scored safe.
           --
           -- COALESCE AROUND THE WHOLE CHAIN, not around one term.
           -- `NULL OR false` is NULL, not false, so an order with no
           -- payment and no risk tag made the test NULL and fell out
           -- of BOTH sub-counts -- they stopped adding back to
           -- pending, by 365 orders on the first window tried. TRUE
           -- still wins over a NULL beside it, so a known-good order
           -- is unaffected.
           COALESCE(payment = 'Prepaid' OR risk_tag = 'Low'
                      OR cod_verified, false) AS cleared
      FROM public.silver_coin_order
     WHERE (CAST(:from_day AS date) IS NULL OR day_ist >= CAST(:from_day AS date))
       AND (CAST(:to_day   AS date) IS NULL OR day_ist <= CAST(:to_day   AS date))
  ) t
"""


@router.get("/coins", response_model=CoinsResponse)
@cached_analytics(ttl=120.0)
async def get_coins(
    session: SessionDep,
    coin_cost: float = Query(default=500.0, ge=0, le=100000,
                             description="Rupees per coin. Default 500."),
    day: date | None = Query(default=None,
                             description="Last day of the shipment window. Default: "
                                         "the whole promotion."),
    from_day: date | None = Query(default=None,
                                  description="First day of the shipment window."),
) -> CoinsResponse:
    """Silver coin orders and their cost, for every day the promotion ran.

    ONE BLOCK MOVES WITH THE DATE and the rest does not. The coins,
    the cost and the attach rate are cumulative by design -- the
    question they answer is how many have gone out since the promotion
    started -- while the shipment standing is about what the desk has
    to do with a particular stretch of orders. Mixing the two would
    make "cost to date" mean something different depending on a
    control three rows above it.
    """
    result = await session.execute(text(_COINS_SQL))
    rows = [dict(r) for r in result.mappings()]

    disp = (await session.execute(text(_COIN_DISPATCH_SQL))).mappings().first() or {}

    ship = (await session.execute(
        text(_COIN_SHIPMENT_SQL),
        {"from_day": from_day, "to_day": day})).mappings().first()
    shipment = CoinShipment(**dict(ship)) if ship and ship["total"] else None

    days = [
        CoinDay(day=r["day"], orders=r["orders"], coin_orders=r["coin_orders"],
                coins=r["coins"],
                # Attach is on ORDERS -- the share of baskets carrying a
                # coin. Cost is on COINS, because an order can ship more
                # than one. Mixing the two would make the cost disagree
                # with the rate beside it.
                attach_rate=(r["coin_orders"] / r["orders"]) if r["orders"] else None,
                cost=r["coins"] * coin_cost,
                coin_only=r["coin_only"], shipped=r["shipped"],
                prepaid=r["prepaid"], partial=r["partial"], cod=r["cod"],
                bundle_no_coin=r["bundle_no_coin"],
                ship_now=r["ship_now"], call_list=r["call_list"],
                address_bad=r["address_bad"])
        for r in rows
    ]
    # Counted from the order rows, not the hourly table: the
    # watchlist crosses buckets, so there is no per-hour column that
    # could be summed without double counting.
    watch_q = await session.execute(text(
        "SELECT count(*) AS n FROM public.silver_coin_order "
        " WHERE watchlist IS NOT NULL AND bucket <> 'bundle_no_coin'"))
    watch = watch_q.mappings().first()["n"]
    t_orders = sum(d.orders for d in days)
    t_coin_orders = sum(d.coin_orders for d in days)
    t_coins = sum(d.coins for d in days)
    return CoinsResponse(
        coin_cost=coin_cost,
        first_day=days[0].day if days else None,
        last_day=days[-1].day if days else None,
        days=days,
        total_orders=t_orders, total_coin_orders=t_coin_orders, total_coins=t_coins,
        total_cost=t_coins * coin_cost,
        attach_rate=(t_coin_orders / t_orders) if t_orders else None,
        shipment=shipment,
        # From the order rows, not the per-hour columns: those freeze an
        # order's fulfilment at the hour it was placed and never revisit
        # it. See _COIN_DISPATCH_SQL.
        total_coin_only=disp.get("coin_only", 0),
        total_shipped=disp.get("shipped", 0),
        total_prepaid=sum(d.prepaid for d in days),
        total_partial=sum(d.partial for d in days),
        total_cod=sum(d.cod for d in days),
        # STILL from the hourly columns, unlike the five above. The
        # order table holds only a fraction of these, a small part of
        # what the ingest counted -- and until that gap is understood,
        # taking the smaller number would silently drop orders from a
        # card. It is not part of the partition, so the mixed source
        # costs nothing in consistency.
        total_bundle_no_coin=sum(d.bundle_no_coin for d in days),
        total_ship_now=disp.get("ship_now", 0),
        total_call_list=disp.get("call_list", 0),
        total_address_bad=disp.get("address_bad", 0),
        #: The denominator the five buckets partition. NOT
        #: total_coin_orders: that is summed from the hourly columns,
        #: which count a slightly different population, and dividing
        #: one source by the other made the strip fail to add up.
        dispatch_orders=disp.get("coin_orders", 0),
        total_watchlist=watch,
    )


class CoinOrderRow(BaseModel):
    order_name: str | None
    #: shipped | coin_only | address_bad | call_list | ship_now
    bucket: str | None
    #: Why it is held, in the words the person acting on it needs.
    bucket_reason: str | None
    #: Deliverable but worth knowing -- a shop or a hostel room. Never
    #: a reason to hold.
    address_flag: str | None
    #: An OVERLAY, not a bucket: a watchlisted order still sits in the
    #: queue it belongs to. Says only that it is worth a second look.
    watchlist: str | None
    #: Semicolon-joined keys. An order can trip SEVERAL rules and the
    #: desk shows them all, so the page gets the list, not a headline.
    call_reasons: str | None
    address_issues: str | None
    customer_name: str | None
    phone: str | None
    address1: str | None
    address2: str | None
    channel: str | None
    item_count: int | None
    bundles: str | None
    created_at: datetime
    coins: int
    amount: float | None
    payment: str | None
    fulfillment: str | None
    #: GoKwik scores COD checkouts only, so null on a COD order means
    #: NEVER SCORED -- which is not the same as low risk.
    risk_tag: str | None
    customer_orders: int | None
    is_returning: bool | None
    city: str | None
    state: str | None
    pincode: str | None
    coin_only: bool | None


class CoinOrdersResponse(BaseModel):
    rows: list[CoinOrderRow]
    #: Every coin order, not just this page -- the page needs it to
    #: know whether a "Load more" is worth offering.
    total: int
    offset: int
    limit: int


_COIN_ORDERS_SQL = """
SELECT order_name, bucket, bucket_reason, address_flag, watchlist,
       call_reasons, address_issues, customer_name, phone, address1, address2,
       channel, item_count, bundles, created_at, coins,
       amount, payment, fulfillment, risk_tag, customer_orders, is_returning,
       city, state, pincode, coin_only
  FROM public.silver_coin_order
 -- CAST because asyncpg cannot infer the type of a bare parameter
 -- used only in an IS NULL test, and fails the statement outright.
 --
 -- With no bucket asked for, bundle-no-coin rows are LEFT OUT: they
 -- carry no coin, so including them in "all" would quietly inflate
 -- every coin figure the list is read against.
 WHERE (CASE WHEN CAST(:bucket AS text) IS NOT NULL THEN bucket = CAST(:bucket AS text)
             ELSE bucket <> 'bundle_no_coin' END)
   AND (NOT CAST(:watchlist AS boolean) OR watchlist IS NOT NULL)
   AND (CAST(:issue AS text) IS NULL
        OR string_to_array(COALESCE(address_issues, ''), ';') && CAST(:issue_keys AS text[]))
   AND (CAST(:pay AS text) IS NULL OR payment = CAST(:pay AS text))
   AND (CAST(:q AS text) IS NULL OR (
        COALESCE(order_name, '')    ILIKE '%%' || CAST(:q AS text) || '%%'
     OR COALESCE(customer_name, '') ILIKE '%%' || CAST(:q AS text) || '%%'
     OR COALESCE(phone, '')         ILIKE '%%' || CAST(:q AS text) || '%%'
     OR COALESCE(city, '')          ILIKE '%%' || CAST(:q AS text) || '%%'
     OR COALESCE(pincode, '')       ILIKE '%%' || CAST(:q AS text) || '%%'
     OR COALESCE(address1, '')      ILIKE '%%' || CAST(:q AS text) || '%%'
     OR COALESCE(bundles, '')       ILIKE '%%' || CAST(:q AS text) || '%%'))
 -- The Call list is a QUEUE and is worked oldest first; every other
 -- tab is read newest first.
 ORDER BY CASE WHEN CAST(:bucket AS text) = 'call_list' THEN created_at END ASC,
          created_at DESC
 LIMIT :limit OFFSET :offset
"""

_COIN_ORDERS_COUNT_SQL = """
SELECT count(*) AS n FROM public.silver_coin_order
 WHERE (CASE WHEN CAST(:bucket AS text) IS NOT NULL THEN bucket = CAST(:bucket AS text)
             ELSE bucket <> 'bundle_no_coin' END)
   AND (NOT CAST(:watchlist AS boolean) OR watchlist IS NOT NULL)
   AND (CAST(:issue AS text) IS NULL
        OR string_to_array(COALESCE(address_issues, ''), ';') && CAST(:issue_keys AS text[]))
   AND (CAST(:pay AS text) IS NULL OR payment = CAST(:pay AS text))
   AND (CAST(:q AS text) IS NULL OR (
        COALESCE(order_name, '')    ILIKE '%%' || CAST(:q AS text) || '%%'
     OR COALESCE(customer_name, '') ILIKE '%%' || CAST(:q AS text) || '%%'
     OR COALESCE(phone, '')         ILIKE '%%' || CAST(:q AS text) || '%%'
     OR COALESCE(city, '')          ILIKE '%%' || CAST(:q AS text) || '%%'
     OR COALESCE(pincode, '')       ILIKE '%%' || CAST(:q AS text) || '%%'
     OR COALESCE(address1, '')      ILIKE '%%' || CAST(:q AS text) || '%%'
     OR COALESCE(bundles, '')       ILIKE '%%' || CAST(:q AS text) || '%%'))
"""


@router.get("/coins/orders", response_model=CoinOrdersResponse)
@cached_analytics(ttl=120.0)
async def get_coin_orders(
    session: SessionDep,
    # 1000 by default and capped at 2000: the whole promotion is
    # several thousand rows, and sending them all would be a megabyte
    # of JSON for a table nobody scrolls to the end of.
    limit: int = Query(default=1000, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    bucket: str | None = Query(
        default=None,
        pattern="^(shipped|coin_only|address_bad|call_list|ship_now|bundle_no_coin)$"),
    watchlist: bool = Query(default=False),
    issue: str | None = Query(default=None, max_length=40),
    pay: str | None = Query(default=None,
                            pattern="^(Prepaid|Partial COD|COD)$"),
    q: str | None = Query(default=None, max_length=80),
) -> CoinOrdersResponse:
    """Silver-coin orders, paged, optionally filtered."""
    from scripts.coin_dispatch import ISSUE_GROUP  # noqa: PLC0415

    # A sub-filter is a GROUP of raw issue keys, and an address can
    # trip several, so the match is an array overlap rather than
    # equality -- a row showing two issues belongs under both.
    keys = [k for k, g in ISSUE_GROUP.items() if g == issue] if issue else []
    args = {"limit": limit, "offset": offset, "bucket": bucket,
            "watchlist": watchlist, "issue": issue if keys else None,
            "issue_keys": keys, "pay": pay, "q": (q or "").strip() or None}
    result = await session.execute(text(_COIN_ORDERS_SQL), args)
    rows = [CoinOrderRow(**dict(r)) for r in result.mappings()]
    count_args = {k: v for k, v in args.items() if k not in ("limit", "offset")}
    total = await session.execute(text(_COIN_ORDERS_COUNT_SQL), count_args)
    return CoinOrdersResponse(rows=rows, total=total.mappings().first()["n"],
                              offset=offset, limit=limit)


class CoinIssueGroup(BaseModel):
    key: str
    label: str
    count: int


class CoinRiskRow(BaseModel):
    label: str
    new: int
    returning: int
    total: int


class CoinRepeatBuyer(BaseModel):
    orders: int
    name: str | None
    phone: str | None
    city: str | None
    total: float
    order_names: str


class CoinExtrasResponse(BaseModel):
    """The panels the plain order list cannot carry.

    Address-issue sub-filters, the risk-tag matrix and repeat buyers
    are aggregates, not rows, so they are computed in the database
    rather than by paging thousands of orders into the browser.
    """
    issue_groups: list[CoinIssueGroup]
    risk_rows: list[CoinRiskRow]
    repeat_buyers: list[CoinRepeatBuyer]


_RISK_SQL = """
SELECT CASE
         WHEN payment <> 'COD' THEN 'No tag (prepaid / partial COD)'
         WHEN risk_tag IS NULL THEN 'Untagged COD'
         ELSE risk_tag || ' Risk' END                        AS label,
       count(*) FILTER (WHERE NOT COALESCE(is_returning, false))::int AS new,
       count(*) FILTER (WHERE COALESCE(is_returning, false))::int     AS returning,
       count(*)::int                                                  AS total
  FROM public.silver_coin_order
 WHERE bucket <> 'bundle_no_coin'
 GROUP BY 1
"""

_REPEAT_SQL = """
SELECT count(*)::int AS orders,
       max(customer_name) AS name,
       phone,
       max(city) AS city,
       COALESCE(sum(amount), 0)::float AS total,
       string_agg(order_name, ', ' ORDER BY created_at) AS order_names
  FROM public.silver_coin_order
 WHERE bucket <> 'bundle_no_coin' AND phone IS NOT NULL AND phone <> ''
 GROUP BY phone
HAVING count(*) > 1
 ORDER BY count(*) DESC, sum(amount) DESC
 LIMIT 200
"""


@router.get("/coins/extras", response_model=CoinExtrasResponse)
@cached_analytics(ttl=300.0)
async def get_coin_extras(session: SessionDep) -> CoinExtrasResponse:
    """Sub-filter counts, the risk matrix and repeat buyers."""
    from scripts.coin_dispatch import GROUP_LABEL, ISSUE_GROUP  # noqa: PLC0415

    rows = await session.execute(text(
        "SELECT address_issues FROM public.silver_coin_order "
        " WHERE bucket = 'address_bad' AND address_issues IS NOT NULL"))
    # An address can fail several checks, so a row counts toward every
    # group it trips -- the groups overlap and do NOT sum to the tab's
    # total, exactly as on the desk.
    tally: dict[str, int] = {}
    for (raw,) in rows:
        for key in {ISSUE_GROUP.get(i) for i in (raw or "").split(";") if i}:
            if key:
                tally[key] = tally.get(key, 0) + 1
    groups = [CoinIssueGroup(key=k, label=GROUP_LABEL[k], count=tally.get(k, 0))
              for k in GROUP_LABEL if tally.get(k)]
    groups.sort(key=lambda g: -g.count)

    risk = await session.execute(text(_RISK_SQL))
    order = ["High Risk", "Medium Risk", "Low Risk", "Untagged COD",
             "No tag (prepaid / partial COD)"]
    by_label = {r["label"]: dict(r) for r in risk.mappings()}
    # Every band is listed even at zero. "High Risk 0" says the check
    # ran and found none; omitting the row leaves a reader unable to
    # tell that from the band not being evaluated at all.
    risk_rows = [CoinRiskRow(**by_label.get(
        k, {"label": k, "new": 0, "returning": 0, "total": 0})) for k in order]

    rep = await session.execute(text(_REPEAT_SQL))
    return CoinExtrasResponse(
        issue_groups=groups, risk_rows=risk_rows,
        repeat_buyers=[CoinRepeatBuyer(**dict(r)) for r in rep.mappings()])


# ----------------------------------------------------------------------
class QuantityHour(BaseModel):
    hour: int
    qty: int
    #: Shopify's order count on the report's population, which is not
    #: the tracker's `orders` elsewhere in this API.
    orders: int
    #: qty / orders, re-divided per hour rather than averaged.
    qty_per_order: float | None
    sales: float
    #: Shopify's average_order_value: net sales BEFORE returns over
    #: orders, which is NOT total_sales / orders -- that reads low.
    aov: float | None
    #: Distinct customers who ordered. Shopify's own denominator for
    #: the returning rate, and NOT new + returning: the two buckets
    #: overlap, so they sum higher than this.
    customers: int
    new_customers: int
    returning_customers: int
    #: returning / customers, Shopify's definition.
    returning_rate: float | None
    sales_returning: float
    sales_first_time: float
    #: Basket size -> units. Sizes are open-ended, so this is a map.
    mix: dict[str, int]


class QuantityTotals(BaseModel):
    """One window's Quantity figures.

    Its own model so the comparison window can be reported in exactly
    the same shape as the main one -- two hand-written blocks of the
    same fifteen fields are two chances for them to drift apart.
    """
    #: The LAST day of the window. For a single day, that day.
    day: date
    #: The first day of the window, and how many days it spans.
    first_day: date | None = None
    day_count: int = 1
    #: Distinct hours-of-day covered: 24 for any complete window.
    hours: int = 0
    qty: int
    orders: int
    qty_per_order: float | None
    sales: float
    aov: float | None
    #: Summed from the hours, so a customer who ordered in two hours is
    #: counted twice. Measured against Shopify's own day-grain figure
    #: it ran about two percent over, moving the rate a quarter of a
    #: point. Close enough to read, not exact.
    #:
    #: Over a WINDOW the same overcount compounds across days -- a
    #: weekly shopper counts once per day they bought on -- so the
    #: wider the window, the higher this reads against the true number
    #: of distinct people. The page says so where it shows it.
    customers: int
    #: This one DOES sum exactly: "new" is a once-ever classification,
    #: so nobody can be new in two hours of the same day.
    new_customers: int
    returning_customers: int
    returning_rate: float | None
    sales_returning: float
    sales_first_time: float
    #: Day-level basket mix, summed from the hours.
    mix: dict[str, int]
    #: Units from the ORDERS, excluding the gift coin. A deliberately
    #: different measure kept beside Shopify's own, not a correction of
    #: it — the two answer different questions.
    pnl_qty: int


class QuantityResponse(QuantityTotals):
    """The Quantity report, hour by hour, against another window.

    Mirrors the Shopify report that groups by
    `number_of_products_bought_together`, with the same Return Prime
    channel exclusion, but broken down by IST hour so the day can be
    watched as it runs rather than read afterwards.

    The totals are inherited FLAT rather than nested, because every
    existing reader takes them from the top level; `hours` is widened
    from a count to the rows themselves for the same reason.
    """
    hours: list[QuantityHour]
    #: The same figures for the comparison window, clamped to the hours
    #: this one has reached. None when there is nothing to compare
    #: against, or when the caller asked for no comparison.
    compare: QuantityTotals | None = None
    #: The comparison window's own hours, clamped the same way, so the
    #: table can set each hour against its counterpart.
    compare_hours: list[QuantityHour] = []


_QUANTITY_SQL = """
SELECT day_ist, hour_of_day, qty_ordered, orders, basket_mix, pnl_qty,
       shopify_total_sales, shopify_returns,
       ql_orders, ql_net_sales, ql_customers, ql_new_customers, ql_returning_customers,
       ql_sales_returning, ql_sales_first_time
  FROM public.hourly_campaign_tracker
 WHERE day_ist = ANY(:days)
 ORDER BY hour_of_day
"""


def _quantity_hours(rows: list[dict]) -> tuple[list[QuantityHour], dict[str, int]]:
    """The merged rows as hour objects, plus the basket mix summed."""
    hours: list[QuantityHour] = []
    total_mix: dict[str, int] = {}
    for r in rows:
        mix_raw = r["basket_mix"] or {}
        mix = {k: int(v.get("qty") or 0) for k, v in mix_raw.items()}
        for k, v in mix.items():
            total_mix[k] = total_mix.get(k, 0) + v
        qty = r["qty_ordered"] or 0
        # Shopify's own order count, NOT the tracker's `orders`. Both
        # the units and the sales on this tab come from Shopify, and
        # dividing one population by another produced a units/order
        # that matched neither side.
        orders = r["ql_orders"] or 0
        sales = float(r["shopify_total_sales"] or 0)
        # returns arrive negative, so subtracting adds them back.
        aov_base = float(r["ql_net_sales"] or 0) - float(r["shopify_returns"] or 0)
        cust = r["ql_customers"] or 0
        ret = r["ql_returning_customers"] or 0
        hours.append(QuantityHour(
            hour=r["hour_of_day"], qty=qty, orders=orders,
            qty_per_order=(qty / orders) if orders else None,
            sales=sales, aov=(aov_base / orders) if orders else None,
            customers=cust, new_customers=r["ql_new_customers"] or 0,
            returning_customers=ret,
            returning_rate=(ret / cust) if cust else None,
            sales_returning=float(r["ql_sales_returning"] or 0),
            sales_first_time=float(r["ql_sales_first_time"] or 0),
            mix=mix))
    return hours, total_mix


def _quantity_totals(rows: list[dict], covered: list[date]) -> QuantityTotals | None:
    """One window's totals. Ratios re-divided from the sums, as everywhere.

    Averaging the hourly AOVs would weight a dead 4am the same as a 9pm
    peak, and over a window it would weight a quiet Tuesday the same as
    a sale weekend.
    """
    if not rows:
        return None
    hours, total_mix = _quantity_hours(rows)
    t_qty = sum(h.qty for h in hours)
    t_orders = sum(h.orders for h in hours)
    t_aov_base = sum(float(r["ql_net_sales"] or 0) - float(r["shopify_returns"] or 0)
                     for r in rows)
    t_cust = sum(h.customers for h in hours)
    t_ret = sum(h.returning_customers for h in hours)
    return QuantityTotals(
        day=covered[-1], first_day=covered[0], day_count=len(covered),
        hours=len(hours),
        qty=t_qty, orders=t_orders,
        qty_per_order=(t_qty / t_orders) if t_orders else None,
        sales=sum(h.sales for h in hours),
        aov=(t_aov_base / t_orders) if t_orders else None,
        customers=t_cust,
        new_customers=sum(h.new_customers for h in hours),
        returning_customers=t_ret,
        returning_rate=(t_ret / t_cust) if t_cust else None,
        sales_returning=sum(h.sales_returning for h in hours),
        sales_first_time=sum(h.sales_first_time for h in hours),
        mix=dict(sorted(total_mix.items(), key=lambda kv: int(kv[0]))),
        pnl_qty=sum(r["pnl_qty"] or 0 for r in rows),
    )


@router.get("/quantity", response_model=QuantityResponse)
@cached_analytics(ttl=120.0)
async def get_quantity(
    session: SessionDep,
    day: date | None = Query(default=None,
                             description="IST day, or the LAST day of the window. "
                                         "Default: today."),
    from_day: date | None = Query(default=None,
                                  description="First day of the window. Default: `day`."),
    compare_to: date | None = Query(
        default=None, description="Last day of the comparison window. Default: the day "
                                  "before the window starts."),
    compare_from: date | None = Query(
        default=None, description="First day of the comparison window. Default: a window "
                                  "of the same length as the main one."),
    compare: bool = Query(
        default=True, description="false asks for NO comparison. Absent is not the same "
                                  "thing: it means 'use the default window'."),
) -> QuantityResponse:
    """Units ordered and basket mix, by the hour, against another window.

    Several days fold onto twenty-four rows, summed per hour-of-day,
    the same way the hourly tracker does -- see `_merge_hours`. The
    ratios are then re-divided from those sums, so a window behaves
    exactly as one long day rather than as an average of days.

    ONE FIGURE IS NOT ADDITIVE AND IS NOT CLAIMED TO BE. `ql_customers`
    is a DISTINCT count, so a shopper who bought on Monday and again on
    Friday counts once in each day and twice in their sum. Over a
    window the customer counts -- and the returning RATE taken from
    them -- read high. They are the only figures here that do.
    """
    ist_now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    target = day or ist_now.date()
    window = _day_span(from_day or target, target)

    # Same rule as the hourly tracker: the comparison matches the main
    # window in LENGTH, not just in end date, so "last 7 days" compares
    # against the 7 before it without the caller doing the arithmetic.
    if not compare:
        base_window = []
    elif compare_to or compare_from:
        c_end = compare_to or (compare_from + timedelta(days=len(window) - 1))
        base_window = _day_span(compare_from or c_end, c_end)
    else:
        c_end = window[0] - timedelta(days=1)
        base_window = _day_span(c_end - timedelta(days=len(window) - 1), c_end)

    result = await session.execute(text(_QUANTITY_SQL),
                                   {"days": sorted({*window, *base_window})})
    raw = [dict(r) for r in result.mappings()]
    win, base = set(window), set(base_window)
    raw_win = [r for r in raw if r["day_ist"] in win]
    covered = sorted({r["day_ist"] for r in raw_win}) or window
    rows = _merge_hours(raw_win)

    # The newest day of a live window is part-finished, so the
    # comparison is clamped to the hours it has actually reached --
    # and only on ITS newest day, since clamping the whole of it would
    # throw away complete days to match one that is still filling.
    latest = max((r["hour_of_day"] for r in raw_win
                  if r["day_ist"] == target), default=None)
    raw_base = [r for r in raw if r["day_ist"] in base]
    if latest is not None and latest < 23 and base_window:
        newest = base_window[-1]
        raw_base = [r for r in raw_base
                    if r["day_ist"] != newest or r["hour_of_day"] <= latest]
    covered_base = sorted({r["day_ist"] for r in raw_base})
    base_rows = _merge_hours(raw_base)
    cmp_totals = _quantity_totals(base_rows, covered_base) if raw_base else None
    cmp_hours = _quantity_hours(base_rows)[0] if raw_base else []

    hours, total_mix = _quantity_hours(rows)
    tot = _quantity_totals(rows, covered)
    if tot is None:
        return QuantityResponse(
            day=covered[-1], first_day=covered[0], day_count=len(covered),
            hours=[], qty=0, orders=0, qty_per_order=None, sales=0.0, aov=None,
            customers=0, new_customers=0, returning_customers=0,
            returning_rate=None, sales_returning=0.0, sales_first_time=0.0,
            mix={}, pnl_qty=0, compare=cmp_totals, compare_hours=cmp_hours)
    # The totals stay flat on the response as well as nested, because
    # every existing reader of this endpoint takes them from the top
    # level and a rename would break all of them for no gain.
    return QuantityResponse(
        hours=hours, compare=cmp_totals, compare_hours=cmp_hours,
        **tot.model_dump(exclude={"hours"}))


# ----------------------------------------------------------------------
# Kwikchat spend: per-account upload
#
# Kwikchat is the third channel in the spend block and the only one with
# no feed into this warehouse. Meta comes from the Insights API, Google
# from the MapleMonk export; Kwikchat exists as a CSV somebody downloads
# from a console, one file per workspace. Until now that meant a flat
# daily placeholder against a real figure that swings by more than two
# orders of magnitude day to day -- an error every ratio with spend in
# it inherited.
#
# THIS ENDPOINT TAKES NO CREDENTIAL. That is a deliberate choice by the
# owner, made with the exposure stated: the API is public and anyone who
# finds this path can write spend. The mitigations that do not need auth
# are all here -- a size cap, a known-accounts allowlist, a parse that
# refuses anything that is not a daily-spend export, and an audit row
# per (account, day) recording when it was written and from which file.
#: One statement per entry. asyncpg prepares every statement it is
#: given, and a prepared statement cannot carry two commands -- the
#: table and its index in one string raise PostgresSyntaxError.
_KWIKCHAT_ACCOUNT_DDL = (
    """CREATE TABLE IF NOT EXISTS public.kwikchat_account_spend (
           account     text    NOT NULL,
           day         date    NOT NULL,
           spend       numeric NOT NULL,
           source      text    NOT NULL,
           uploaded_at timestamptz NOT NULL DEFAULT now(),
           PRIMARY KEY (account, day)
       )""",
    """CREATE INDEX IF NOT EXISTS ix_kwikchat_account_spend_day
         ON public.kwikchat_account_spend(day)""",
)


async def _kwikchat_ensure(session: SessionDep) -> None:
    for stmt in _KWIKCHAT_ACCOUNT_DDL:
        await session.execute(text(stmt))

#: One upload is a month of daily rows -- a few kilobytes. The cap is
#: three orders of magnitude above that and exists so a public endpoint
#: cannot be made to buffer something large.
_KWIKCHAT_MAX_BYTES = 2_000_000


class KwikchatAccount(BaseModel):
    """One workspace, and how far its real spend reaches."""
    account: str
    #: The newest day this account has measured spend for. None means
    #: nothing has ever been uploaded for it.
    updated_to: date | None = None
    first_day: date | None = None
    days: int = 0
    total: float = 0.0
    last_upload: datetime | None = None


class KwikchatStatus(BaseModel):
    accounts: list[KwikchatAccount]
    #: The newest day EVERY account has reached. The spend total is only
    #: wholly measured up to here -- past it some accounts are still on
    #: the placeholder, so the day reads low.
    covered_to: date | None = None
    #: Days that have at least one account but not all of them.
    partial_days: list[date] = []


class KwikchatDayResult(BaseModel):
    day: date
    spend: float
    #: written | skipped. A day at or before the account's current
    #: reach is skipped rather than replaced, unless overwrite is set.
    status: str
    was: float | None = None


class KwikchatUploadResult(BaseModel):
    account: str
    files: list[str]
    written: int
    skipped: int
    days: list[KwikchatDayResult]
    updated_to: date | None = None
    #: Days whose tracker rows were recomputed from the new totals.
    rebuilt_days: int = 0
    #: Days written for this ACCOUNT but left alone in the day total,
    #: because the figure already there is larger and came from more
    #: workspaces than this upload carries.
    held_days: list[date] = []
    message: str


async def _kwikchat_status(session: SessionDep) -> KwikchatStatus:
    rows = (await session.execute(text("""
        SELECT account,
               MAX(day)          AS updated_to,
               MIN(day)          AS first_day,
               COUNT(*)          AS days,
               SUM(spend)        AS total,
               MAX(uploaded_at)  AS last_upload
          FROM public.kwikchat_account_spend
         GROUP BY account
    """))).mappings().all()
    by_account = {r["account"]: r for r in rows}

    accounts = [
        KwikchatAccount(
            account=name,
            updated_to=(by_account.get(name) or {}).get("updated_to"),
            first_day=(by_account.get(name) or {}).get("first_day"),
            days=int((by_account.get(name) or {}).get("days") or 0),
            total=float((by_account.get(name) or {}).get("total") or 0),
            last_upload=(by_account.get(name) or {}).get("last_upload"),
        )
        for name in KWIKCHAT_ACCOUNTS
    ]
    # The weakest account bounds the total. A day where seven of eight
    # have reported is not a measured day -- it is a day missing one
    # workspace's spend, and it reads low by exactly that much.
    reaches = [a.updated_to for a in accounts if a.updated_to is not None]
    covered = min(reaches) if len(reaches) == len(accounts) and reaches else None

    partial = (await session.execute(text("""
        SELECT day FROM public.kwikchat_account_spend
         GROUP BY day HAVING COUNT(DISTINCT account) < :n
         ORDER BY day DESC LIMIT 60
    """), {"n": len(KWIKCHAT_ACCOUNTS)})).scalars().all()
    return KwikchatStatus(accounts=accounts, covered_to=covered,
                          partial_days=list(partial))


@router.get("/kwikchat/status", response_model=KwikchatStatus)
async def get_kwikchat_status(session: SessionDep) -> KwikchatStatus:
    """Which workspaces have uploaded, and how far each one reaches."""
    await _kwikchat_ensure(session)
    await session.commit()
    return await _kwikchat_status(session)


@router.post("/kwikchat/upload", response_model=KwikchatUploadResult)
async def post_kwikchat_upload(
    session: SessionDep,
    account: str = Form(..., description="Which workspace these files belong to."),
    overwrite: bool = Form(
        default=False,
        description="Replace days this account has already measured. Off by "
                    "default: an upload that re-covers old ground reports "
                    "them instead of silently rewriting them."),
    files: list[UploadFile] = File(..., description="Daily-spend CSV exports."),
) -> KwikchatUploadResult:
    """Load one workspace's daily-spend export.

    SEVERAL FILES FOR ONE ACCOUNT ARE SUMMED, not applied in turn. The
    console exports per channel as well as per workspace, so a month can
    arrive as three files covering the same dates; writing them one
    after another would leave only the last and silently drop the rest.

    A DAY THIS ACCOUNT HAS ALREADY MEASURED IS SKIPPED. The normal use
    is filling forward, and an upload that happens to re-cover old
    ground should not quietly change figures somebody has already read.
    Backfilling and correcting are real needs, so `overwrite` does it
    explicitly and the response says which days moved and from what.
    """
    if account not in KWIKCHAT_ACCOUNTS:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown account {account!r}. Known: {', '.join(KWIKCHAT_ACCOUNTS)}")
    if not files:
        raise HTTPException(status_code=422, detail="No file uploaded.")

    await _kwikchat_ensure(session)

    # Summed across the files, by day.
    totals: dict[date, float] = {}
    names: list[str] = []
    for f in files:
        raw = await f.read()
        if len(raw) > _KWIKCHAT_MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"{f.filename} is {len(raw):,} bytes; the limit is "
                       f"{_KWIKCHAT_MAX_BYTES:,}. A daily-spend export is a few KB.")
        try:
            # utf-8-sig: the console writes a BOM, and without stripping
            # it the first column is named "﻿Date" and never found.
            body = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise HTTPException(
                status_code=422, detail=f"{f.filename} is not UTF-8 text.") from exc
        try:
            rows = kwikchat_csv.read_rows(body, f.filename or "upload")
        except kwikchat_csv.KwikchatCsvError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        names.append(f.filename or "upload")
        for day, spend in rows:
            totals[day] = totals.get(day, 0.0) + spend

    reach = (await session.execute(text(
        "SELECT MAX(day) FROM public.kwikchat_account_spend WHERE account = :a"),
        {"a": account})).scalar()

    existing = {
        r["day"]: float(r["spend"]) for r in (await session.execute(text(
            "SELECT day, spend FROM public.kwikchat_account_spend "
            " WHERE account = :a AND day = ANY(:days)"),
            {"a": account, "days": list(totals)})).mappings().all()
    }

    source = "kwikchat upload: " + ", ".join(names)
    held: list[date] = []
    results: list[KwikchatDayResult] = []
    to_write: list[tuple[str, date, float, str]] = []
    for day in sorted(totals):
        spend = round(totals[day], 2)
        known = existing.get(day)
        # Already measured and not asked to replace it.
        if known is not None and not overwrite:
            results.append(KwikchatDayResult(day=day, spend=known, status="skipped",
                                             was=known))
            continue
        results.append(KwikchatDayResult(day=day, spend=spend, status="written",
                                         was=known))
        to_write.append((account, day, spend, source))

    if to_write:
        await session.execute(text("""
            INSERT INTO public.kwikchat_account_spend (account, day, spend, source,
                                                       uploaded_at)
            SELECT t.acct, t.day, t.spend, t.src, now()
              FROM UNNEST(CAST(:accounts AS text[]), CAST(:days AS date[]),
                          CAST(:spends AS numeric[]), CAST(:sources AS text[]))
                     AS t(acct, day, spend, src)
            ON CONFLICT (account, day) DO UPDATE SET
              spend = EXCLUDED.spend,
              source = EXCLUDED.source,
              uploaded_at = EXCLUDED.uploaded_at
        """), {"accounts": [r[0] for r in to_write],
               "days": [r[1] for r in to_write],
               "spends": [r[2] for r in to_write],
               "sources": [r[3] for r in to_write]})

        # The day total the rest of the warehouse reads is the SUM over
        # accounts, rebuilt here rather than left to drift.
        #
        # A PARTIAL UPLOAD MUST NEVER REDUCE A MEASURED DAY. One
        # workspace's figure is a lower bound on the day, not the day:
        # rebuilding unconditionally replaced a correct multi-workspace
        # total with one workspace's share AND marked it measured, so
        # the number got worse while looking more trustworthy. A day is
        # only written when it has nothing yet, when what it has is a
        # placeholder, when the new sum is at least as large, or when
        # every workspace has finally reported -- which is the one case
        # where a LOWER figure is the right one.
        #
        # is_estimate stays TRUE until all of them are in, because
        # until then the total is still short by whoever is missing.
        rebuilt = (await session.execute(text("""
            INSERT INTO public.kwikchat_spend_daily (day, spend, is_estimate,
                                                     source, fetched_at)
            SELECT a.day, a.total, a.n < :n_all,
                   -- CAST(), not :n_all::text. SQLAlchemy's bind parser
                   -- reads the parameter and the cast colons together and
                   -- splits out a phantom bind, leaving a stray token the
                   -- server rejects with `syntax error at or near ":"`.
                   'kwikchat upload: ' || CAST(a.n AS text) || ' of '
                     || CAST(:n_all AS text) || ' accounts', now()
              FROM (SELECT day, SUM(spend) AS total,
                           COUNT(DISTINCT account) AS n
                      FROM public.kwikchat_account_spend
                     WHERE day = ANY(:days)
                     GROUP BY day) a
              LEFT JOIN public.kwikchat_spend_daily d ON d.day = a.day
             WHERE d.day IS NULL
                OR d.is_estimate
                OR a.total >= d.spend
                OR a.n = :n_all
            ON CONFLICT (day) DO UPDATE SET
              spend = EXCLUDED.spend,
              is_estimate = EXCLUDED.is_estimate,
              source = EXCLUDED.source,
              fetched_at = EXCLUDED.fetched_at
            RETURNING day
        """), {"days": [r[1] for r in to_write],
               "n_all": len(KWIKCHAT_ACCOUNTS)})).scalars().all()
        held = sorted(set(r[1] for r in to_write) - set(rebuilt))
    await session.commit()
    if to_write:
        # Every reader of blended spend is holding an answer from before
        # this write, for up to five minutes. An upload whose figures do
        # not move reads as an upload that failed, so the three that show
        # Kwikchat are dropped now rather than left to expire.
        for reader in (get_dashboard_blended_mer, get_dashboard_mer_by_period,
                       get_hourly_tracker):
            reader.analytics_cache.invalidate()

    status = await _kwikchat_status(session)
    mine = next((a for a in status.accounts if a.account == account), None)
    written = sum(1 for r in results if r.status == "written")
    skipped = len(results) - written
    msg = (f"{account}: {written} day(s) written"
           + (f", {skipped} already measured and left alone" if skipped else "")
           + (f". Now updated to {mine.updated_to}" if mine and mine.updated_to else "."))
    if skipped and not overwrite:
        msg += (f" This account already had data to {reach}; re-upload with "
                "overwrite to replace those days.")
    if held:
        msg += (f" {len(held)} day(s) kept their existing, larger measured total "
                "\u2014 one workspace's figure cannot lower a day the others "
                "have already reported on.")
    return KwikchatUploadResult(
        account=account, files=names, written=written, skipped=skipped,
        days=results, updated_to=mine.updated_to if mine else None,
        rebuilt_days=len(to_write) - len(held), held_days=held, message=msg)


# ── CPIS v2: creatives each testing campaign needs, by SKU and week ──
# The rules and the campaign -> SKU plan live in app/services/cpis_v2.py.

class CpisV2Campaign(BaseModel):
    label: str
    campaign_id: str
    campaign_name: str | None
    account_name: str | None
    daily_budget: float
    weekly_budget: float
    cpm: float | None
    cost_per_creative: float | None
    needed: int
    live_now: int
    #: live_now = under_test_new + under_test_old + judged.
    under_test_new: int
    under_test_old: int
    judged: int
    gap: int
    status: str
    note: str
    #: Meta's own status for the campaign (ACTIVE / PAUSED / ...).
    meta_status: str | None
    spend_7d: float
    #: New creatives for W1..W4: the sum of the campaign's SKU rows, or
    #: the campaign's own weekly numbers when it has no SKU list.
    weeks: list[int]


class CpisV2Sku(BaseModel):
    label: str
    campaign_id: str
    master_sku: str
    product_name: str | None
    slot: str
    stock_rate: float | None
    stock_units: int
    eligible: bool
    live_creatives: int
    weeks: list[int]
    total: int


class CpisV2Response(BaseModel):
    campaigns: list[CpisV2Campaign]
    skus: list[CpisV2Sku]
    week_starts: list[date]
    #: The plan month shown ("2026-12") and the ones on offer: the current
    #: one and the next. The same rules run for both, on today's figures.
    plan_month: str
    plan_months: list[str]
    cpm_from: date
    cpm_to: date
    live_from: date
    live_to: date
    stock_as_of: date | None


@router.get("/cpis-v2", response_model=CpisV2Response)
@cached_analytics(until_nightly=True)
async def get_cpis_v2(
    session: SessionDep,
    month: str | None = Query(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$",
                              description="Plan month, YYYY-MM. Default: the current one."),
) -> CpisV2Response:
    from app.services import cpis_v2 as v2

    cur_y, cur_m = v2.plan_month(date.today())
    nxt_y, nxt_m = (cur_y + 1, 1) if cur_m == 12 else (cur_y, cur_m + 1)
    plan_y, plan_m = (int(month[:4]), int(month[5:])) if month else (cur_y, cur_m)

    yesterday = date.today() - timedelta(days=1)
    cpm_from, live_from = yesterday - timedelta(days=29), yesterday - timedelta(days=6)
    ids = [c[1] for c in v2.CAMPAIGNS]
    all_skus = sorted({s for c in v2.CAMPAIGNS for s, _ in c[2]})

    async def rows(sql: str, **p):
        return (await session.execute(text(sql), p)).mappings().all()

    camp = {r["campaign_id"]: r for r in await rows(
        "SELECT c.campaign_id, c.campaign_name, c.account_name, c.campaign_effective_status AS status, "
        # Meta stores budgets in paise.
        # A campaign budgeted at ad-set level has none of its own.
        "COALESCE(c.daily_budget, (SELECT SUM(a.daily_budget) FROM public.meta_adsets a "
        "  WHERE a.campaign_id = c.campaign_id AND a.adset_effective_status = 'ACTIVE'), 0) / 100.0 AS daily_budget, "
        "(SELECT COALESCE(SUM(i.spend), 0) FROM public.insights_daily_by_campaign i "
        "  WHERE i.campaign_id = c.campaign_id AND i.day BETWEEN :lf AND :t) AS spend_7d, "
        "(SELECT SUM(i.spend) / NULLIF(SUM(i.impressions), 0) * 1000 "
        "   FROM public.insights_daily_by_campaign i "
        "  WHERE i.campaign_id = c.campaign_id AND i.day BETWEEN :f AND :t) AS cpm "
        # The plan's campaigns, every active one, and any that spent in the
        # CPM window -- so a campaign paused last week is still on the page.
        "FROM public.meta_campaigns c WHERE c.campaign_id = ANY(:ids) "
        "OR c.campaign_effective_status = 'ACTIVE' "
        "OR EXISTS (SELECT 1 FROM public.insights_daily_by_campaign i "
        "  WHERE i.campaign_id = c.campaign_id AND i.day BETWEEN :f AND :t AND i.spend > 0)",
        ids=ids, f=cpm_from, lf=live_from, t=yesterday)}
    planned = set(ids)
    ids = list(planned | set(camp))
    # A creative is live when its ads in the campaign spent >= the floor in 7 days.
    live_sql = (
        "FROM (SELECT s.campaign_id, m.asset_id, MAX(p.master_sku) AS master_sku "
        "        FROM public.insights_daily_by_ad i "
        "        JOIN public.ad_performance_summary s ON s.ad_id = i.ad_id "
        "        JOIN public.ad_asset_map m ON m.ad_id = i.ad_id "
        "        LEFT JOIN public.ad_product_map p ON p.ad_id = i.ad_id "
        "       WHERE i.day BETWEEN :f AND :t AND s.campaign_id = ANY(:ids) "
        "       GROUP BY 1, 2 HAVING SUM(i.spend) >= :floor) x ")
    lp = dict(ids=ids, f=live_from, t=yesterday, floor=v2.LIVE_SPEND_FLOOR)
    # Lifetime impressions and first ad are the creative's, not the
    # campaign's: the same 50,000 floor Creative Testing splits on.
    live = {r["campaign_id"]: r for r in await rows(
        "SELECT x.campaign_id, COUNT(*) AS n, "
        "COUNT(*) FILTER (WHERE l.imp >= :judge) AS judged, "
        "COUNT(*) FILTER (WHERE l.imp < :judge AND l.first_ad >= :new_from) AS test_new "
        + live_sql +
        "JOIN (SELECT m.asset_id, COALESCE(SUM(i.impressions), 0) AS imp, "
        "             MIN(m.ad_created_date) AS first_ad "
        "        FROM public.ad_asset_map m "
        "        LEFT JOIN public.insights_daily_by_ad i ON i.ad_id = m.ad_id "
        "       GROUP BY 1) l ON l.asset_id = x.asset_id "
        "GROUP BY 1", judge=v2.IMPRESSIONS_TO_JUDGE,
        new_from=yesterday - timedelta(days=v2.NEW_WITHIN_DAYS - 1), **lp)}

    live_sku = {(r["campaign_id"], r["master_sku"]): r["n"] for r in await rows(
        "SELECT campaign_id, master_sku, COUNT(*) AS n " + live_sql + "GROUP BY 1, 2", **lp)}
    sku = {r["master_sku"]: r for r in await rows(
        "SELECT v.master_sku, MAX(v.as_of_date) AS as_of, "
        "ROUND(100.0 * COUNT(*) FILTER (WHERE v.in_stock) / COUNT(*), 1) AS stock_rate, "
        "SUM(GREATEST(v.units, 0)) AS units, "
        "(SELECT x.product_name FROM public.cpis_sku_context x WHERE x.master_sku = v.master_sku) AS product_name, "
        "(SELECT COALESCE(SUM(d.revenue), 0) FROM public.sku_sales_daily d "
        "  WHERE d.master_sku = v.master_sku AND d.day BETWEEN :f AND :t) AS turnover "
        "FROM public.inventory_variant_current v "
        "WHERE v.master_sku = ANY(:skus) AND v.product_status = 'ACTIVE' GROUP BY 1",
        skus=all_skus, f=cpm_from, t=yesterday)}

    campaigns: list[CpisV2Campaign] = []
    skus: list[CpisV2Sku] = []
    # Plan order first, then the rest: active before paused, biggest spender first.
    others = sorted((c for cid, c in camp.items() if cid not in planned),
                    key=lambda c: (c["status"] != "ACTIVE", -float(c["spend_7d"] or 0)))
    for label, cid, plan_skus, note in v2.CAMPAIGNS + [
            (c["campaign_name"] or c["campaign_id"], c["campaign_id"], [], "") for c in others]:
        c = camp.get(cid) or {}
        ok = [(s, slot, float((sku.get(s) or {}).get("turnover") or 0))
              for s, slot in plan_skus
              if v2.eligible(slot, float(sku[s]["stock_rate"]) if s in sku else None)]
        daily = float(c.get("daily_budget") or 0)
        cpm = float(c["cpm"]) if c.get("cpm") else None
        needed, status = v2.creatives_needed(
            daily * 7, cpm, paused=c.get("status") != "ACTIVE",
            # No SKU list means no stock rule to fail: judge on budget alone.
            has_eligible_sku=bool(ok) or not plan_skus)
        if needed and cpm and float(c.get("spend_7d") or 0) < v2.IMPRESSIONS_TO_JUDGE / 1000 * cpm:
            # Switched on in Meta but barely delivering: a week's spend
            # that cannot judge even one creative is not a budget to plan on.
            needed, status = 0, "Not spending"
        lv = live.get(cid) or {}
        live_now, judged, test_new = int(lv.get("n") or 0), int(lv.get("judged") or 0), int(lv.get("test_new") or 0)
        under_test = live_now - judged
        gap = needed - under_test if needed else 0
        plan = v2.weekly_plan(needed, gap, ok)
        weeks = ([sum(w[i] for w in plan.values()) for i in range(4)] if plan_skus
                 else v2.weekly_totals(needed, gap))
        campaigns.append(CpisV2Campaign(
            label=label, campaign_id=cid, campaign_name=c.get("campaign_name"),
            account_name=c.get("account_name"), daily_budget=daily, weekly_budget=daily * 7,
            cpm=cpm, cost_per_creative=v2.IMPRESSIONS_TO_JUDGE / 1000 * cpm if cpm else None,
            needed=needed, live_now=live_now, under_test_new=test_new,
            under_test_old=under_test - test_new, judged=judged,
            gap=gap, status=status, note=note, meta_status=c.get("status"),
            spend_7d=float(c.get("spend_7d") or 0), weeks=weeks))
        for s, slot in plan_skus:
            info = sku.get(s) or {}
            weeks = plan.get(s, [0, 0, 0, 0])
            skus.append(CpisV2Sku(
                label=label, campaign_id=cid, master_sku=s, product_name=info.get("product_name"),
                slot=slot, stock_rate=float(info["stock_rate"]) if info else None,
                stock_units=int(info.get("units") or 0), eligible=s in plan,
                live_creatives=int(live_sku.get((cid, s), 0)), weeks=weeks, total=sum(weeks)))
    return CpisV2Response(
        campaigns=campaigns, skus=skus,
        week_starts=v2.week_starts(plan_y, plan_m),
        plan_month=f"{plan_y}-{plan_m:02d}",
        plan_months=[f"{cur_y}-{cur_m:02d}", f"{nxt_y}-{nxt_m:02d}"],
        cpm_from=cpm_from, cpm_to=yesterday, live_from=live_from, live_to=yesterday,
        stock_as_of=max((r["as_of"] for r in sku.values()), default=None))


# ── Monthly Report: the team's monthly KPIs against their targets ──

#: (key, name, group, Input | Output, unit, target, higher_is_better, how it is made)
_MONTHLY_KPIS: list[tuple[str, str, str, str, str, float, bool, str]] = [
    ("frequency", "Ad Account Frequency", "Performance", "Output", "x", 4.5, True,
     "Meta impressions ÷ Meta reach for the month, each ad account de-duplicated by Meta and the accounts added together."),
    ("cac", "CAC", "Performance", "Output", "inr", 525, False,
     "All ad spend (Meta + Google + Kwikchat) ÷ new customers in the month."),
    ("hypotheses", "Count of Hypothesis", "Performance", "Input", "n", 5, True,
     "Hypotheses logged in Meta Hypothesis with a test date in the month."),
    ("cpp", "CPP", "Performance", "Output", "inr", 450, False,
     "All ad spend ÷ all Shopify orders in the month."),
    ("testing_met", "Creative Testing Met %", "Performance", "Input", "pct", 100, True,
     "Of the creatives first launched in the month, the share that reached 50,000 lifetime impressions."),
    ("incremental_reach", "Incremental Reach", "Performance", "Output", "n", 500000, True,
     "People reached by the end of the month who had not been reached before it, since 1 Jan 2026, per ad account."),
    ("mer", "MER", "Performance", "Output", "x", 4.5, True,
     "Total Shopify sales ÷ all ad spend."),
    ("new_creatives", "NNC Count", "Performance", "Input", "n", 100, True,
     "Creatives whose first ad was launched in the month."),
    ("winning_formats", "Winning Formats", "Performance", "Output", "pct", 49, True,
     "Of the creatives first launched in the month, the share with an ad judged Winner or Incremental Winner."),
    ("returning_revenue", "Absolute Revenue", "Retention", "Output", "inr", 2500000, True,
     "Shopify sales from returning customers in the month."),
    ("clv", "Customer Lifetime Value", "Retention", "Output", "inr", 1500, True,
     "All revenue to the end of the month ÷ all customers to the end of the month."),
    ("repeat_rate", "Repeat Purchase Rate", "Retention", "Output", "pct", 40, True,
     "Returning customers ÷ all customers who ordered in the month."),
]

_MONTHLY_SQL = """
WITH m AS (
  SELECT generate_series(date_trunc('month', CAST(:last AS date)) - make_interval(months => :n - 1),
                         date_trunc('month', CAST(:last AS date)), interval '1 month')::date AS month
),
sales AS (
  SELECT date_trunc('month', day)::date AS month, SUM(total_sales) AS sales, SUM(orders) AS orders,
         SUM(new_customers) AS new_c, SUM(returning_customers) AS ret_c,
         SUM(total_sales_returning) AS ret_sales
    FROM public.shopify_sales_daily GROUP BY 1
),
spend AS (
  SELECT month, SUM(s) AS spend FROM (
    SELECT date_trunc('month', day)::date AS month, SUM(spend) AS s FROM public.insights_daily_by_campaign GROUP BY 1
    UNION ALL SELECT date_trunc('month', day)::date, SUM(spend) FROM public.google_ads_spend_daily GROUP BY 1
    UNION ALL SELECT date_trunc('month', day)::date, SUM(spend) FROM public.kwikchat_spend_daily GROUP BY 1) x
   GROUP BY 1
),
reach AS (
  SELECT month, SUM(impressions)::numeric / NULLIF(SUM(reach), 0) AS frequency,
         SUM(incremental_reach) AS incremental_reach
    FROM public.meta_account_reach_monthly GROUP BY 1
),
hyp AS (
  SELECT date_trunc('month', test_date_parsed)::date AS month, COUNT(*) AS n
    FROM public.meta_hypothesis_tests WHERE test_date_parsed IS NOT NULL GROUP BY 1
),
asset AS (
  SELECT am.asset_id, date_trunc('month', MIN(am.ad_created_date))::date AS month,
         COALESCE(SUM(i.imp), 0) AS imp,
         BOOL_OR(s.category IN ('Winner', 'Incremental Winner')) AS won
    FROM public.ad_asset_map am
    LEFT JOIN (SELECT ad_id, SUM(impressions) AS imp FROM public.insights_daily_by_ad GROUP BY 1) i ON i.ad_id = am.ad_id
    LEFT JOIN public.ad_performance_summary s ON s.ad_id = am.ad_id
   GROUP BY 1
),
creative AS (
  SELECT month, COUNT(*) AS n,
         100.0 * COUNT(*) FILTER (WHERE imp >= 50000) / COUNT(*) AS testing_met,
         100.0 * COUNT(*) FILTER (WHERE won) / COUNT(*) AS winning
    FROM asset GROUP BY 1
)
SELECT m.month,
       r.frequency, r.incremental_reach,
       sp.spend / NULLIF(s.new_c, 0) AS cac,
       sp.spend / NULLIF(s.orders, 0) AS cpp,
       s.sales / NULLIF(sp.spend, 0) AS mer,
       COALESCE(h.n, 0) AS hypotheses,
       c.n AS new_creatives, c.testing_met, c.winning AS winning_formats,
       s.ret_sales AS returning_revenue,
       100.0 * s.ret_c / NULLIF(s.new_c + s.ret_c, 0) AS repeat_rate,
       (SELECT SUM(o.total_price) / NULLIF(COUNT(DISTINCT o.customer_id), 0)
          FROM public.order_customer_type o
         WHERE o.order_day < m.month + interval '1 month') AS clv
  FROM m
  LEFT JOIN sales s USING (month) LEFT JOIN spend sp USING (month) LEFT JOIN reach r USING (month)
  LEFT JOIN hyp h USING (month) LEFT JOIN creative c USING (month)
 ORDER BY m.month
"""


class MonthlyKpi(BaseModel):
    key: str
    name: str
    group: str
    kind: str
    unit: str
    target: float
    higher_is_better: bool
    formula: str
    #: One value per entry of `months`, oldest first; None where the
    #: month has no data for this KPI.
    values: list[float | None]


class MonthlyReportResponse(BaseModel):
    months: list[date]
    #: The month still running -- its figures are to date, not final.
    open_month: date
    kpis: list[MonthlyKpi]


@router.get("/monthly-report", response_model=MonthlyReportResponse)
@cached_analytics(until_nightly=True)
async def get_monthly_report(
    session: SessionDep,
    months: int = Query(default=6, ge=2, le=12, description="How many months back, the current one included."),
) -> MonthlyReportResponse:
    today = date.today()
    rows = (await session.execute(text(_MONTHLY_SQL), {"last": today, "n": months})).mappings().all()
    return MonthlyReportResponse(
        months=[r["month"] for r in rows], open_month=today.replace(day=1),
        kpis=[MonthlyKpi(
            key=k, name=name, group=group, kind=kind, unit=unit, target=target,
            higher_is_better=hib, formula=formula,
            values=[float(r[k]) if r[k] is not None else None for r in rows],
        ) for k, name, group, kind, unit, target, hib, formula in _MONTHLY_KPIS])


# ── Sale orders: where every order of a sale period stands ──

#: The Black Friday / B2G1 window, in IST. The default for the section.
_SALE_FROM, _SALE_TO = date(2026, 11, 26), date(2026, 11, 30)

#: One stage per order, so the stages add up to the orders. Delivery
#: comes from Shopify's fulfilment report (shopify_fulfillments), the
#: rest from the order itself.
_SALE_ORDERS_CTE = """
WITH o AS (
  SELECT order_id, name, created_at, total_price, financial_status, fulfillment_status,
         cancelled_at, COALESCE(refunded_amount, 0) AS refunded_amount, shipping_city, shipping_state,
         (created_at AT TIME ZONE 'Asia/Kolkata')::date AS day
    FROM public.shopify_orders
   WHERE created_at >= (CAST(:from_day AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')
     AND created_at <  ((CAST(:to_day AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
),
f AS (
  SELECT order_name, MAX(orders_delivered) AS delivered, MAX(shipping_carrier) AS carrier
    FROM public.shopify_fulfillments WHERE day >= CAST(:from_day AS date) GROUP BY 1
),
d AS (
  -- The sale offer reaches the order as a manual fixed-amount discount.
  SELECT DISTINCT order_id FROM public.shopify_discounts
   WHERE day BETWEEN CAST(:from_day AS date) AND CAST(:to_day AS date) + 1
     AND discount_method = 'manual' AND discount_type = 'fixed_amount'
),
s AS (
  SELECT o.*, f.carrier, (d.order_id IS NOT NULL) AS offer,
         CASE WHEN o.cancelled_at IS NOT NULL THEN 'cancelled'
              WHEN COALESCE(f.delivered, 0) > 0 THEN 'delivered'
              WHEN o.fulfillment_status = 'FULFILLED' THEN 'in_transit'
              WHEN o.fulfillment_status = 'PARTIALLY_FULFILLED' THEN 'partially_fulfilled'
              ELSE 'unfulfilled' END AS stage,
         CASE o.financial_status WHEN 'PAID' THEN 'paid' WHEN 'PENDING' THEN 'cod_pending'
              WHEN 'PARTIALLY_PAID' THEN 'partially_paid' WHEN 'REFUNDED' THEN 'refunded'
              WHEN 'PARTIALLY_REFUNDED' THEN 'refunded' WHEN 'VOIDED' THEN 'voided'
              ELSE lower(COALESCE(o.financial_status, 'unknown')) END AS payment
    FROM o
    LEFT JOIN f ON f.order_name = o.name
    LEFT JOIN d ON d.order_id = split_part(o.order_id, '/', 5)
)
"""


class SaleOrderCount(BaseModel):
    key: str
    orders: int
    sales: float


class SaleOrderDay(BaseModel):
    day: date
    orders: int
    sales: float
    delivered: int
    in_transit: int
    partially_fulfilled: int
    unfulfilled: int
    cancelled: int
    paid: int
    cod_pending: int


class SaleOrderRow(BaseModel):
    order_name: str
    created_at: datetime
    city: str | None
    state: str | None
    stage: str
    payment: str
    carrier: str | None
    offer: bool
    amount: float
    refunded: float


class SaleOrdersResponse(BaseModel):
    from_day: date
    to_day: date
    orders: int
    sales: float
    offer_orders: int
    refunded_orders: int
    refunded_amount: float
    stages: list[SaleOrderCount]
    payments: list[SaleOrderCount]
    days: list[SaleOrderDay]
    rows: list[SaleOrderRow]
    #: Orders matching `stage` / `payment`, of which `rows` is the newest page.
    total: int


@router.get("/sale-orders", response_model=SaleOrdersResponse)
@cached_analytics(ttl=300.0)
async def get_sale_orders(
    session: SessionDep,
    from_day: date = Query(default=_SALE_FROM),
    to_day: date = Query(default=_SALE_TO),
    stage: str | None = Query(default=None, pattern="^(delivered|in_transit|partially_fulfilled|unfulfilled|cancelled)$"),
    payment: str | None = Query(default=None, pattern="^(paid|cod_pending|partially_paid|refunded|voided)$"),
    limit: int = Query(default=200, ge=1, le=1000),
) -> SaleOrdersResponse:
    """Every order placed in a sale window, by where it stands now."""
    if to_day < from_day or (to_day - from_day).days > 31:
        raise HTTPException(status_code=422, detail="the window must be 1 to 32 days, from_day first")
    args = {"from_day": from_day, "to_day": to_day}
    grouped = (await session.execute(text(
        _SALE_ORDERS_CTE + "SELECT day, stage, payment, COUNT(*) AS n, SUM(total_price) AS sales, "
        "COUNT(*) FILTER (WHERE offer) AS offer, COUNT(*) FILTER (WHERE refunded_amount > 0) AS refunded, "
        "SUM(refunded_amount) AS refunded_amount FROM s GROUP BY 1, 2, 3"), args)).mappings().all()
    rows = (await session.execute(text(
        _SALE_ORDERS_CTE + "SELECT name AS order_name, created_at, shipping_city AS city, shipping_state AS state, "
        "stage, payment, carrier, offer, total_price AS amount, refunded_amount AS refunded FROM s "
        "WHERE (CAST(:stage AS text) IS NULL OR stage = :stage) AND (CAST(:payment AS text) IS NULL OR payment = :payment) "
        "ORDER BY created_at DESC LIMIT :limit"), {**args, "stage": stage, "payment": payment, "limit": limit})).mappings().all()
    stages: dict[str, list[float]] = defaultdict(lambda: [0, 0.0])
    payments: dict[str, list[float]] = defaultdict(lambda: [0, 0.0])
    days: dict[date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for g in grouped:
        n, sales = int(g["n"]), float(g["sales"] or 0)
        for bucket, key in ((stages, g["stage"]), (payments, g["payment"])):
            bucket[key][0] += n
            bucket[key][1] += sales
        day = days[g["day"]]
        day["orders"] += n
        day["sales"] += sales
        day[g["stage"]] += n
        day[g["payment"]] += n
    count = lambda b: [SaleOrderCount(key=k, orders=int(v[0]), sales=v[1])  # noqa: E731
                       for k, v in sorted(b.items(), key=lambda kv: -kv[1][0])]
    return SaleOrdersResponse(
        from_day=from_day, to_day=to_day,
        orders=sum(int(g["n"]) for g in grouped), sales=sum(float(g["sales"] or 0) for g in grouped),
        offer_orders=sum(int(g["offer"]) for g in grouped),
        refunded_orders=sum(int(g["refunded"]) for g in grouped),
        refunded_amount=sum(float(g["refunded_amount"] or 0) for g in grouped),
        stages=count(stages), payments=count(payments),
        days=[SaleOrderDay(day=d, orders=int(v["orders"]), sales=v["sales"], **{
            k: int(v[k]) for k in ("delivered", "in_transit", "partially_fulfilled", "unfulfilled", "cancelled", "paid", "cod_pending")})
            for d, v in sorted(days.items())],
        rows=[SaleOrderRow(**dict(r)) for r in rows],
        total=sum(int(g["n"]) for g in grouped
                  if (stage is None or g["stage"] == stage) and (payment is None or g["payment"] == payment)))


# ── CPIS: a product's ads by the landing page they send traffic to ──

_PRODUCT_LANDING_SQL = r"""
WITH cand AS (
  SELECT ad_id, ad_name FROM ad_lifecycle WHERE ad_name ~* :regex
),
losers AS (
  -- The same guard as the matched-ads list: `SDFS` must not claim `SDFSK_...`.
  SELECT DISTINCT c.ad_id FROM cand c
    JOIN public.cpis_sku_context o
      ON length(o.master_sku) > length(:sku) AND position(:sku in o.master_sku) > 0
     AND c.ad_name ~* ('(^|[^A-Za-z0-9])' || o.master_sku || '[A-Z]?[A-Z]?([^A-Za-z0-9]|$)')
),
mine AS (SELECT * FROM cand WHERE ad_id NOT IN (SELECT ad_id FROM losers)),
multi AS (
  -- The name also carries a DIFFERENT product's code: its spend cannot be
  -- given to this product's pages without being counted under the other too.
  SELECT DISTINCT m.ad_id FROM mine m
    JOIN public.cpis_sku_context o
      ON position(:sku in o.master_sku) = 0 AND position(o.master_sku in :sku) = 0
     AND m.ad_name ~* ('(^|[^A-Za-z0-9])' || o.master_sku || '[A-Z]?[A-Z]?([^A-Za-z0-9]|$)')
),
w AS (
  SELECT i.ad_id, SUM(i.spend) AS spend, SUM(i.impressions) AS impressions,
         SUM(i.outbound_clicks) AS outbound_clicks, SUM(i.landing_page_views) AS lpv,
         SUM(i.add_to_cart) AS atc, SUM(i.checkout_initiate) AS checkouts,
         SUM(i.purchases) AS purchases, SUM(i.conv_value) AS value
    FROM public.insights_daily_by_ad i
   WHERE i.day BETWEEN :from_date AND :to_date AND i.ad_id IN (SELECT ad_id FROM mine)
   GROUP BY 1
)
SELECT w.*, (w.ad_id IN (SELECT ad_id FROM multi)) AS is_multi, lm.landing_page_url,
       (SELECT ad_name FROM mine WHERE mine.ad_id = w.ad_id) AS ad_name
  FROM w LEFT JOIN public.ad_landing_map lm ON lm.ad_id = w.ad_id
 WHERE COALESCE(w.spend, 0) > 0 OR COALESCE(w.impressions, 0) > 0
"""

_LANDING_SUMS = ("spend", "impressions", "outbound_clicks", "lpv", "atc", "checkouts", "purchases", "value")


class ProductLandingAd(BaseModel):
    ad_id: str
    ad_name: str | None
    spend: float
    purchases: float


class ProductLandingRow(BaseModel):
    #: The canonical page for a page row; a label for the total and the exceptions.
    page: str
    ads: int
    spend: float
    impressions: float
    outbound_clicks: float
    #: None until the daily table has Meta's landing page views for the period.
    lpv: float | None
    atc: float
    checkouts: float
    purchases: float
    value: float
    #: "Leader", "Runner-up", "Below the volume needed" or "".
    standing: str = ""
    #: The ads behind a page or exception row, highest spend first.
    ad_list: list[ProductLandingAd] = Field(default_factory=list)
    #: 1 = lowest cost per purchase among the pages with enough data to be
    #: compared; None for a page below that volume, the total and exceptions.
    rank: int | None = None


class ProductLandingDecision(BaseModel):
    status: str
    page: str | None
    runner_up: str | None
    cpa_lead: float | None
    reason: str


class ProductLandingResponse(BaseModel):
    master_sku: str
    from_date: date
    to_date: date
    total: ProductLandingRow
    pages: list[ProductLandingRow]
    #: Spend that is NOT in the page rows, each counted once: ads naming
    #: several products, ads with no known destination, ads sent off the site.
    exceptions: list[ProductLandingRow]
    #: Page spend / (page spend + spend with no usable destination).
    coverage: float | None
    decision: ProductLandingDecision
    rules: dict[str, float]


@router.get("/cpis/{master_sku}/landing-pages", response_model=ProductLandingResponse)
@cached_analytics(until_nightly=True)
async def get_cpis_landing_pages(
    session: SessionDep, master_sku: str,
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
) -> ProductLandingResponse:
    """One product's ads, grouped by landing page, with the page to prefer.

    The default period is the latest 30 completed days. Each ad is counted
    once: under its page, or under exactly one exception.
    """
    if not _SKU_ALLOWED_PATTERN.match(master_sku):
        raise HTTPException(status_code=400, detail="master_sku may only contain letters, digits, and _-./ characters.")
    to_date = to_date or datetime.now(timezone(timedelta(hours=5, minutes=30))).date() - timedelta(days=1)
    from_date = from_date or to_date - timedelta(days=29)
    regex = r"(^|[^A-Za-z0-9])" + _re.escape(master_sku) + r"[A-Z]?[A-Z]?([^A-Za-z0-9]|$)"
    rows = (await session.execute(text(_PRODUCT_LANDING_SQL), {
        "regex": regex, "sku": master_sku, "from_date": from_date, "to_date": to_date})).mappings().all()

    def blank(page: str) -> dict:
        return {"page": page, "ads": 0, **{k: 0.0 for k in _LANDING_SUMS}, "_lpv_seen": False}

    pages: dict[str, dict] = {}
    exceptions: dict[str, dict] = {}
    total = blank(master_sku)
    for r in rows:
        key = landing_decision.page_key(r["landing_page_url"])
        if r["is_multi"]:
            bucket = exceptions.setdefault("multi", blank("Ads naming more than one product"))
        elif not r["landing_page_url"]:
            bucket = exceptions.setdefault("unknown", blank("Destination not known"))
        elif key is None:
            bucket = exceptions.setdefault("offsite", blank("Sent somewhere other than the website"))
        else:
            bucket = pages.setdefault(key, blank(key))
        bucket.setdefault("_ads", []).append({"ad_id": r["ad_id"], "ad_name": r["ad_name"],
                                              "spend": float(r["spend"] or 0), "purchases": float(r["purchases"] or 0)})
        for b in (bucket, total):
            b["ads"] += 1
            for k in _LANDING_SUMS:
                b[k] += float(r[k] or 0)
            b["_lpv_seen"] = b["_lpv_seen"] or r["lpv"] is not None

    page_rows = sorted(pages.values(), key=lambda p: -p["spend"])
    page_spend = sum(p["spend"] for p in page_rows)
    unusable = sum(exceptions[k]["spend"] for k in ("unknown", "offsite") if k in exceptions)
    coverage = page_spend / (page_spend + unusable) if page_spend + unusable > 0 else None
    decision = landing_decision.decide(page_rows, coverage)
    if page_rows and not total["_lpv_seen"]:
        # The daily table has no landing page views for this period yet, so
        # "too few views" would be the wrong thing to say.
        decision = {"status": "Insufficient data", "page": None, "runner_up": None, "cpa_lead": None,
                    "reason": "Meta's landing page views are not loaded for this period yet, so pages cannot be compared."}
    # The brief's order: eligible pages by lowest pooled purchase CPA.
    ranked = sorted((p for p in page_rows if landing_decision.is_eligible(p)), key=lambda p: p["spend"] / p["purchases"])
    for i, p in enumerate(ranked, 1):
        p["rank"] = i
    page_rows = ranked + [p for p in page_rows if "rank" not in p]
    for p in page_rows:
        # The sample's four row labels.
        won = decision["status"] == "Recommended"
        p["standing"] = ("Low volume" if not landing_decision.is_eligible(p)
                         else "Recommended" if won and p["page"] == decision["page"]
                         else "Runner-up" if won else "Eligible")

    def row(b: dict) -> ProductLandingRow:
        return ProductLandingRow(**{k: v for k, v in b.items() if k not in ("lpv", "_lpv_seen", "_ads")},
                                 lpv=b["lpv"] if b["_lpv_seen"] else None,
                                 ad_list=sorted(b.get("_ads", []), key=lambda a: -a["spend"]))

    return ProductLandingResponse(
        master_sku=master_sku, from_date=from_date, to_date=to_date,
        total=row(total), pages=[row(p) for p in page_rows],
        exceptions=[row(exceptions[k]) for k in ("multi", "unknown", "offsite") if k in exceptions],
        coverage=coverage, decision=ProductLandingDecision(**decision),
        rules={"min_lpv": landing_decision.MIN_LPV, "min_purchases": landing_decision.MIN_PURCHASES,
               "min_coverage": landing_decision.MIN_COVERAGE, "min_cpa_lead": landing_decision.MIN_CPA_LEAD,
               "min_roas_share": landing_decision.MIN_ROAS_SHARE})


# ── CPIS: the content project's counts per product (videos, graphics, briefs) ──

class ContentPipelineSku(BaseModel):
    campaigns: int
    briefs: int
    briefs_approved: int
    briefs_waiting: int
    videos: int
    videos_planned: int
    videos_shot: int
    videos_edited: int
    graphics: int
    graphics_approved: int
    live_in_ads: int


@router.get("/cpis-content-pipeline", response_model=dict[str, ContentPipelineSku])
@cached_analytics(until_nightly=True)
async def get_cpis_content_pipeline(session: SessionDep) -> dict[str, ContentPipelineSku]:
    """Videos, graphics and briefs per product, mirrored nightly from the
    content project's product_coverage by scripts/sync_ad_pipeline.py."""
    rows = (await session.execute(text("SELECT * FROM public.content_pipeline_sku"))).mappings().all()
    return {r["product_code"]: ContentPipelineSku(**{k: r[k] for k in ContentPipelineSku.model_fields}) for r in rows}


# ── CPIS: the untested assets behind a product's Untested Video / Graphic count ──

#: Same rule as untested_by_sku in get_cpis_utm, row by row instead of
#: counted: the asset has a file, and no ad ever resolved to it.
_CPIS_UNTESTED_SQL = {
    "video": """
        SELECT car.asset_id AS id, car.planning_nomenclature AS nomenclature, car.asset_type AS kind,
               car.category AS sub_kind, car.link_to_asset AS link, car.date_of_production AS produced
          FROM public.content_asset_register car
         WHERE btrim(COALESCE(car.link_to_asset, '')) <> ''
           AND NULLIF(split_part(COALESCE(car.planning_nomenclature, ''), '_', 1), '') = :sku
           AND NOT EXISTS (SELECT 1 FROM public.ad_asset_map m WHERE m.asset_id = car.asset_id)
         ORDER BY car.date_of_production DESC NULLS LAST, car.asset_id
    """,
    "graphic": """
        SELECT cgr.requisition_id AS id, cgr.nomenclature, cgr.graphic_type AS kind,
               cgr.audience_type AS sub_kind,
               COALESCE(cgr.link_1, cgr.link_2, cgr.link_3, cgr.creative) AS link, cgr.asset_date AS produced
          FROM public.content_graphic_register cgr
         WHERE btrim(COALESCE(cgr.link_1, cgr.link_2, cgr.link_3, cgr.creative, '')) <> ''
           AND COALESCE(NULLIF(cgr.product, ''),
                        NULLIF(split_part(COALESCE(cgr.nomenclature, ''), '_', 1), '')) = :sku
           AND NOT EXISTS (SELECT 1 FROM public.ad_asset_map m WHERE m.asset_id = cgr.requisition_id)
         ORDER BY cgr.asset_date DESC NULLS LAST, cgr.requisition_id
    """,
}


class CpisUntestedAsset(BaseModel):
    id: str
    nomenclature: str | None
    kind: str | None
    sub_kind: str | None
    link: str | None
    produced: date | None


@router.get("/cpis/{master_sku}/untested", response_model=list[CpisUntestedAsset])
@cached_analytics(until_nightly=True)
async def get_cpis_untested_assets(
    session: SessionDep, master_sku: str,
    media: Literal["video", "graphic"] = Query(default="video"),
) -> list[CpisUntestedAsset]:
    """The assets counted in a product's Untested Video or Untested Graphic cell."""
    if not _SKU_ALLOWED_PATTERN.match(master_sku):
        raise HTTPException(status_code=400, detail="master_sku may only contain letters, digits, and _-./ characters.")
    rows = (await session.execute(text(_CPIS_UNTESTED_SQL[media]), {"sku": master_sku})).mappings().all()
    return [CpisUntestedAsset(**{**dict(r), "produced": _as_date(r["produced"])}) for r in rows]


def _as_date(v) -> date | None:
    """The registers hold dates as dates, timestamps or text; anything unreadable is None."""
    if v is None or isinstance(v, datetime):
        return v.date() if v else None
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None
