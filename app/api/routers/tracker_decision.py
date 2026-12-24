"""What the decision view of the hourly tracker reads beyond /hourly-tracker.

Three reads, one per tab: Meta spend by audience type, the budget board,
and the offer-wise breakup of a closed day's orders. The first two come
from the tables scripts/fetch_tracker_meta.py fills; the third from
Shopify orders and their discount rows, which arrive nightly.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Query
from sqlalchemy import text

from app.api.deps import SessionDep
from app.config import get_settings
from app.services.analytics_cache import cached_analytics

router = APIRouter(prefix="/admin/analytics/tracker", tags=["analytics"])

IST = timezone(timedelta(hours=5, minutes=30))
#: Meta's segment keys under the names the team uses. Anything else Meta
#: sends ("unknown", "uncategorized") is reported as one leftover amount.
SEGMENTS = {"prospecting": "New", "engaged": "Engaged", "existing": "Existing customers"}
# Ads Manager's own names. "Lowest cost" is not one of them: Meta files
# both "Highest volume" and "Highest value" under LOWEST_COST_WITHOUT_CAP,
# and the ad sets' optimisation goal (bid_goal) is what tells them apart.
BIDS = {"COST_CAP": "Cost per result goal", "LOWEST_COST_WITH_BID_CAP": "Bid cap",
        "LOWEST_COST_WITH_MIN_ROAS": "ROAS goal"}
NO_CAP = {"value": "Highest value", "volume": "Highest volume",
          "mixed": "Highest volume / Highest value", None: "Highest volume or value"}


def bid_label(strategy: str | None, goal: str | None) -> str:
    """'COST_CAP / LOWEST_COST_WITHOUT_CAP' + 'value' -> 'Cost per result goal / Highest value'."""
    names = [NO_CAP[goal] if b == "LOWEST_COST_WITHOUT_CAP" else BIDS.get(b, b)
             for b in (strategy or "").split(" / ") if b]
    return " / ".join(names) or "—"


def _today() -> date:
    return datetime.now(IST).date()


def _cell(r) -> dict:
    return {"spend": float(r["spend"] or 0), "value": float(r["value"] or 0),
            "impr": int(r["impr"] or 0), "reach": int(r["reach"] or 0)}


@router.get("/audience")
@cached_analytics(ttl=120.0)
async def get_tracker_audience(session: SessionDep, day: date | None = Query(default=None)) -> dict:
    """Meta spend, reported sales and reach by audience type for `day`,
    the seven days before it (d7), the seven before those (p7), and each
    of the d7 days on its own. `accounts` is the same today / d7 / p7 for
    each ad account, by the name the account is configured under."""
    day = day or _today()
    rows = (await session.execute(text("""
        SELECT day_ist, account_id, campaign_id, campaign_name, segment,
               SUM(spend) AS spend, SUM(purchase_value) AS value,
               SUM(impressions) AS impr, SUM(reach) AS reach, MAX(fetched_at) AS at
          FROM public.tracker_meta_audience
         WHERE day_ist BETWEEN :lo AND :day
         GROUP BY 1, 2, 3, 4, 5"""), {"lo": day - timedelta(days=14), "day": day})).mappings().all()
    blank = lambda: {n: {"spend": 0.0, "value": 0.0, "impr": 0, "reach": 0} for n in SEGMENTS.values()}  # noqa: E731
    today, d7, p7, daily, camps, other, at = blank(), blank(), blank(), {}, [], 0.0, None
    week = day - timedelta(days=7)
    names = {a.account_id.removeprefix("act_"): a.name for a in get_settings().meta.accounts}
    accounts: dict[str, dict] = {}
    for r in rows:
        name, cell, is_today = SEGMENTS.get(r["segment"]), _cell(r), r["day_ist"] == day
        if r["campaign_id"]:
            if is_today and name and cell["spend"] >= 1:
                camps.append([r["campaign_name"], name, cell["spend"], cell["value"],
                              cell["impr"] / cell["reach"] if cell["reach"] else 0, cell["impr"]])
            continue
        if is_today:
            at = max(at, r["at"]) if at else r["at"]
        if not name:
            other += cell["spend"] if is_today else 0
            continue
        # Reach is summed across the ad accounts, so a person both reach
        # is counted twice and frequency reads slightly low.
        span = "today" if is_today else "d7" if r["day_ist"] >= week else "p7"
        acct = (r["account_id"] or "").removeprefix("act_")
        mine = accounts.setdefault(names.get(acct) or f"Account …{acct[-4:]}",
                                   {"today": blank(), "d7": blank(), "p7": blank()})
        for into in ({"today": today, "d7": d7, "p7": p7}[span][name], mine[span][name]):
            for k, v in cell.items():
                into[k] += v
        if not is_today and r["day_ist"] >= week:
            slot = daily.setdefault(r["day_ist"], blank())[name]
            for k, v in cell.items():
                slot[k] += v
    return {"day": day.isoformat(), "at": at.isoformat() if at else None, "today": today, "d7": d7, "p7": p7,
            "accounts": accounts, "other": other, "camps": sorted(camps, key=lambda c: -c[2]),
            "daily": [{"day": d.isoformat(), **v} for d, v in sorted(daily.items())]}


@router.get("/budget")
@cached_analytics(ttl=120.0)
async def get_tracker_budget(session: SessionDep, day: date | None = Query(default=None)) -> dict:
    """Every campaign with a budget or spend on `day`: where the budget is
    set, the bid type, spend so far, and the platform's own ROAS for the
    day and the seven before it."""
    day = day or _today()
    p = {"lo": day - timedelta(days=7), "day": day}
    meta = (await session.execute(text("""
        WITH s AS (
          SELECT campaign_id, MAX(campaign_name) AS campaign_name,
                 SUM(spend) FILTER (WHERE day_ist = :day) AS spend,
                 SUM(purchase_value) FILTER (WHERE day_ist = :day) AS value,
                 SUM(spend) FILTER (WHERE day_ist < :day) AS sp7,
                 SUM(purchase_value) FILTER (WHERE day_ist < :day) AS v7
            FROM public.tracker_meta_audience
           WHERE campaign_id <> '' AND day_ist BETWEEN :lo AND :day
           GROUP BY 1)
        SELECT COALESCE(b.campaign_name, s.campaign_name) AS name, b.budget_level, b.adsets,
               b.daily_budget, b.lifetime_budget, b.bid_strategy, b.bid_min, b.bid_max, b.bid_goal, b.fetched_at,
               s.spend, s.value, s.sp7, s.v7
          FROM (SELECT * FROM public.tracker_meta_budget WHERE day_ist = :day) b
          FULL JOIN s USING (campaign_id)
         WHERE b.campaign_id IS NOT NULL OR s.spend > 0"""), p)).mappings().all()
    google = (await session.execute(text("""
        SELECT s.campaign_name AS name, MAX(c.bid_strategy) AS bid,
               SUM(s.spend) FILTER (WHERE s.day = :day) AS spend,
               SUM(s.conv_value) FILTER (WHERE s.day = :day) AS value,
               SUM(s.spend) FILTER (WHERE s.day < :day) AS sp7,
               SUM(s.conv_value) FILTER (WHERE s.day < :day) AS v7,
               MAX(s.data_as_of) FILTER (WHERE s.day = :day) AS at
          FROM public.google_ads_spend_daily s
          LEFT JOIN public.google_campaigns c USING (campaign_id)
         WHERE s.day BETWEEN :lo AND :day
         GROUP BY 1 HAVING SUM(s.spend) FILTER (WHERE s.day = :day) > 0"""), p)).mappings().all()
    f = lambda v: float(v or 0)  # noqa: E731
    rows, at, gat = [], None, None
    for r in meta:
        if r["fetched_at"]:
            at = max(at, r["fetched_at"]) if at else r["fetched_at"]
        bid = bid_label(r["bid_strategy"], r["bid_goal"])
        if r["bid_min"]:
            lo, hi = f(r["bid_min"]), f(r["bid_max"])
            bid += f" ₹{lo:,.0f}" + (f"–{hi:,.0f}" if hi != lo else "")
        level = ("Campaign" if r["budget_level"] == "campaign" else f"Ad set ({r['adsets']})"
                 if r["budget_level"] else "Not active now")
        rows.append({"name": r["name"], "src": "Meta", "level": level, "bid": bid,
                     "budget": f(r["daily_budget"]) or f(r["lifetime_budget"]) or None,
                     "life": not r["daily_budget"] and bool(r["lifetime_budget"]),
                     "spend": f(r["spend"]), "value": f(r["value"]), "sp7": f(r["sp7"]), "v7": f(r["v7"])})
    for r in google:
        gat = max(gat, r["at"]) if gat and r["at"] else r["at"] or gat
        rows.append({"name": r["name"], "src": "Google", "level": "Not stored",
                     "bid": (r["bid"] or "—").replace("_", " ").capitalize(), "budget": None, "life": False,
                     "spend": f(r["spend"]), "value": f(r["value"]), "sp7": f(r["sp7"]), "v7": f(r["v7"])})
    return {"day": day.isoformat(), "at": at.isoformat() if at else None,
            "gat": gat.isoformat() if gat else None, "rows": sorted(rows, key=lambda r: -r["spend"])}


#: Shopify orders of an IST window, under the hourly tracker's own rule
#: for which orders count (`is_excluded_order` in
#: scripts/fetch_hourly_tracker.py: cancelled, Return_Prime, inf,
#: influencer-order, or Return without Exchange are out) and its unit count (the silver coin is not
#: a unit). Kept in step with that function by hand; the two must agree
#: or this tab's order count stops matching the tracker's.
_KEPT_ORDERS = """
  SELECT regexp_replace(o.order_id, '^.*/', '') AS oid,
         (o.created_at AT TIME ZONE 'Asia/Kolkata')::date AS day,
         COALESCE(o.total_price, 0) AS price,
         (SELECT COALESCE(SUM((e->'node'->>'quantity')::int), 0)
            FROM jsonb_array_elements(CASE WHEN jsonb_typeof(o.line_items->'edges') = 'array'
                                           THEN o.line_items->'edges' ELSE '[]' END) e
           WHERE upper(btrim(COALESCE(e->'node'->>'sku', ''))) <> 'SDSILVER') AS units
    FROM public.shopify_orders o,
         LATERAL (SELECT ARRAY(SELECT lower(btrim(x)) FROM jsonb_array_elements_text(
                    CASE WHEN jsonb_typeof(o.tags) = 'array' THEN o.tags ELSE '[]' END) x) AS t) g
   WHERE o.created_at >= :lo AND o.created_at < :hi
     AND o.cancelled_at IS NULL
     AND NOT (g.t && ARRAY['return_prime', 'inf', 'influencer-order'])
     AND NOT ('return' = ANY(g.t) AND NOT ('exchange' = ANY(g.t)))
"""
#: One row per order and offer. A discount with no code is named by how
#: Shopify says it was applied ("manual" is an app or staff, not a code).
_ORDER_OFFERS = """
  SELECT d.order_id AS oid,
         COALESCE(NULLIF(upper(btrim(d.discount_code)), ''),
                  'No code · ' || replace(COALESCE(d.discount_method, 'unknown'), '_', ' ')) AS label,
         -SUM(COALESCE(d.applied_discounts, 0)) AS given
    FROM public.shopify_discounts d
   WHERE d.day BETWEEN :dlo AND :dhi
   GROUP BY 1, 2
"""


@router.get("/offers")
@cached_analytics(until_nightly=True)
async def get_tracker_offers(session: SessionDep, day: date | None = Query(default=None)) -> dict:
    """Offer-wise breakup of one closed day, and seven days of discounting.

    Defaults to the latest day whose orders have all been loaded, since
    discount codes arrive with the nightly order load and not hourly.
    """
    if day is None:
        last = (await session.execute(text(
            "SELECT (MAX(created_at) AT TIME ZONE 'Asia/Kolkata')::date FROM public.shopify_orders"
        ))).scalar()
        day = (last or _today()) - timedelta(days=1)
    first = day - timedelta(days=6)
    start = lambda d: datetime(d.year, d.month, d.day, tzinfo=IST)  # noqa: E731
    p = {"lo": start(first), "hi": start(day + timedelta(days=1)), "day": day,
         "dlo": first - timedelta(days=1), "dhi": day + timedelta(days=1)}
    days = (await session.execute(text(f"""
        WITH k AS ({_KEPT_ORDERS}), f AS ({_ORDER_OFFERS}),
             g AS (SELECT oid, SUM(given) AS given FROM f GROUP BY 1)
        SELECT k.day, COUNT(*) AS orders, SUM(k.price) AS sales, SUM(k.units) AS units,
               COALESCE(SUM(g.given), 0) AS given, COUNT(g.oid) AS dorders,
               COALESCE(SUM(k.price) FILTER (WHERE g.oid IS NOT NULL), 0) AS dsales
          FROM k LEFT JOIN g USING (oid) GROUP BY 1 ORDER BY 1"""), p)).mappings().all()
    rows = (await session.execute(text(f"""
        WITH k AS ({_KEPT_ORDERS}), f AS ({_ORDER_OFFERS})
        SELECT COALESCE(f.label, 'No discount') AS label, COUNT(*) AS orders, SUM(k.price) AS sales,
               COALESCE(SUM(f.given), 0) AS given, SUM(k.units) AS units
          FROM k LEFT JOIN f USING (oid) WHERE k.day = :day
         GROUP BY 1 ORDER BY 2 DESC, 1"""), p)).mappings().all()
    return {"day": day.isoformat(),
            "days": [{"day": r["day"].isoformat(), "orders": r["orders"], "sales": float(r["sales"]),
                      "units": int(r["units"]), "given": float(r["given"]), "dorders": r["dorders"],
                      "dsales": float(r["dsales"])} for r in days],
            "rows": [[r["label"], r["orders"], float(r["sales"]), float(r["given"]), int(r["units"])]
                     for r in rows]}
