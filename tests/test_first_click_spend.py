"""Execute the attribution SQL against orders, spend and IST boundary fixtures."""
from datetime import date, datetime, time, timedelta, timezone
import sqlite3

import pytest

from app.api.routers.analytics import _first_click_sql


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        -- shopify_order_clicks, not ga4_order_attribution: the order
        -- book and the LAST click are Shopify's, and GA4 supplies only
        -- the first click, reached by transaction_id.
        CREATE TABLE shopify_order_clicks (
            order_at TEXT, first_source TEXT, last_source TEXT,
            first_ad_id TEXT, last_ad_id TEXT, first_adset_id TEXT, last_adset_id TEXT,
            revenue REAL, days_to_convert INTEGER, total_sessions INTEGER);
        CREATE TABLE insights_daily_by_ad(ad_id TEXT, day TEXT, spend REAL);
        CREATE TABLE insights_daily_by_adset(adset_id TEXT, day TEXT, spend REAL);
        CREATE TABLE insights_daily_by_campaign(campaign_id TEXT, day TEXT, spend REAL);
        -- Each ad's parents: ad set and campaign roll the AD up through these.
        CREATE TABLE ad_lifecycle(ad_id TEXT, ad_name TEXT, adset_id TEXT, campaign_id TEXT);
        CREATE TABLE meta_adsets(adset_id TEXT, adset_name TEXT);
        CREATE TABLE meta_campaigns(campaign_id TEXT, campaign_name TEXT);
        -- utm_content holds ad NAMES and third-party tokens as well as
        -- ad ids, so the ad grain resolves through this before grouping.
        -- See scripts/refresh_ad_token_resolution.py.
        CREATE TABLE ad_token_resolution(
            token TEXT, resolved_ad_id TEXT, method TEXT, label TEXT,
            ads_sharing_this_name INTEGER);
    """)
    orders = [
        ("2026-09-30 18:29:59", "a", "a", 9999),  # Before 1 Oct IST.
        ("2026-09-30 18:30:00", "a", "b", 100),
        ("2026-10-01 12:00:00", "a", "b", 200),  # Same ad/day, second order.
        ("2026-10-02 18:29:59", "a", "a", 300),
        ("2026-10-02 18:30:00", "a", "a", 9999),  # After 2 Oct IST.
        ("2026-10-01 13:00:00", "unknown", None, 50),
        ("2026-10-02 08:00:00", "b", "c", 400),
        ("2026-10-01 14:00:00", "d", "b", 500),
        ("2026-10-01 14:30:00", "e", "a", 0),  # A zero-value order still has a first touch.
        ("2026-10-01 15:00:00", "idle", "b", 90),
    ]
    for at, first, last, revenue in orders:
        conn.execute("INSERT INTO shopify_order_clicks VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (at, "META", "META", first, last, first, last, revenue, 20, 3))
    spend = [
        ("a", "2026-09-30", 9999), ("a", "2026-10-01", 1100),
        ("a", "2026-10-02", 1200), ("a", "2026-10-03", 9999),
        ("b", "2026-10-01", 900), ("b", "2026-10-02", 600),
        ("c", "2026-10-02", 400), ("d", "2026-10-01", 2000),
        ("e", "2026-10-01", 1500), ("idle", "2026-09-30", 9999),
    ]
    for entity, day, amount in spend:
        conn.execute("INSERT INTO insights_daily_by_ad VALUES (?,?,?)", (entity, day, amount))
        conn.execute("INSERT INTO insights_daily_by_adset VALUES (?,?,?)", (entity, day, amount * 2))
    for entity in ("a", "b", "c", "d", "e", "idle"):
        # One ad per ad set, named alike; ads a and b share campaign X.
        conn.execute("INSERT INTO ad_lifecycle VALUES (?,?,?,?)",
                     (entity, "Ad " + entity, entity, "X" if entity in "ab" else "Y"))
        conn.execute("INSERT INTO meta_adsets VALUES (?,?)", (entity, "Set " + entity))
        # Every id resolves to itself, which is the ordinary case: these
        # fixtures use ids, so the resolver must be a pass-through and
        # leave every figure in this file unchanged.
        conn.execute("INSERT INTO ad_token_resolution VALUES (?,?,?,?,?)",
                     (entity, entity, "id", "Ad " + entity, None))
    for camp, amount in (("X", 5000), ("Y", 3000)):
        conn.execute("INSERT INTO meta_campaigns VALUES (?,?)", (camp, "Campaign " + camp))
        conn.execute("INSERT INTO insights_daily_by_campaign VALUES (?,?,?)", (camp, "2026-10-01", amount))
    # 'unknown' is a token nothing resolves -- it must survive the join
    # rather than being dropped, since those are real orders.
    conn.execute("INSERT INTO ad_token_resolution VALUES (?,?,?,?,?)",
                 ("unknown", None, "third_party_token", "unknown", None))
    yield conn
    conn.close()


def query(db, grain, start="2026-10-01", end="2026-10-02"):
    # Adapt only PostgreSQL syntax and timestamp parameters; execute the actual
    # aggregation, joins, side counts and ROAS expressions unchanged.
    sql = _first_click_sql(grain).replace("public.", "").replace("btrim(", "trim(")
    sql = sql.replace("'first'::text", "'first'").replace("'last'::text", "'last'")
    sql = sql.replace("NULL::numeric", "CAST(NULL AS NUMERIC)")
    sql = sql.replace("(CAST(:from_date AS date)::timestamp AT TIME ZONE 'Asia/Kolkata')", ":start_utc")
    sql = sql.replace("((CAST(:to_date AS date) + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')", ":end_utc")
    sql = sql.replace("CAST(:from_date AS date)", ":from_date").replace("CAST(:to_date AS date)", ":to_date")
    ist = timezone(timedelta(hours=5, minutes=30))
    def utc(day):
        return datetime.combine(day, time.min, ist).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    params = {"from_date": start, "to_date": end, "start_utc": utc(date.fromisoformat(start)),
              "end_utc": utc(date.fromisoformat(end) + timedelta(days=1))}
    return {r["source"]: dict(r) for r in db.execute(sql, params)}


@pytest.mark.parametrize("grain,multiplier", [("ad", 1), ("adset", 2)])
def test_spend_is_once_per_entity_per_side_and_only_in_selected_dates(db, grain, multiplier):
    rows = query(db, grain)
    a = rows["a"]
    assert a["first_click_revenue"] == 600
    assert a["last_click_revenue"] == 300
    assert a["first_click_spend"] == a["last_click_spend"] == 2300 * multiplier
    assert a["first_click_roas"] == pytest.approx(600 / (2300 * multiplier))
    assert a["last_click_roas"] == pytest.approx(300 / (2300 * multiplier))
    assert rows["b"]["first_click_spend"] == rows["b"]["last_click_spend"] == 1500 * multiplier
    # Day-one spend is included even though b only first-opens an order on day two.
    assert rows["b"]["first_click_revenue"] == 400


@pytest.mark.parametrize("grain", ["ad", "adset"])
def test_only_one_journey_side_does_not_claim_both_spends(db, grain):
    rows = query(db, grain)
    assert rows["d"]["first_click_spend"] > 0
    assert rows["d"]["last_click_spend"] == 0
    assert rows["d"]["last_click_roas"] is None
    assert rows["c"]["first_click_spend"] == 0
    assert rows["c"]["last_click_spend"] > 0
    assert rows["c"]["first_click_roas"] is None
    assert rows["c"]["last_click_roas"] is None  # Below the ₹1,000 floor.


def test_campaign_grain_is_the_ads_rolled_up_to_their_campaign(db):
    rows = query(db, "campaign")
    assert set(rows) == {"X", "Y"}
    # a and b opened 600 + 400; d, e and idle opened 500 + 0 + 90.
    assert rows["X"]["first_click_revenue"] == 1000
    assert rows["Y"]["first_click_revenue"] == 590
    assert rows["X"]["last_click_revenue"] == 1190
    assert rows["Y"]["last_click_revenue"] == 400
    # Same paired orders as ad grain, so both columns total alike.
    # The three id grains are the same orders at three levels.
    ad, adset = query(db, "ad"), query(db, "adset")
    for col in ("first_click_revenue", "last_click_revenue"):
        assert (sum(r[col] for r in rows.values()) == sum(r[col] for r in ad.values())
                == sum(r[col] for r in adset.values()) == 1590)
    assert rows["X"]["label"] == "Campaign X"
    assert rows["X"]["first_click_roas"] == pytest.approx(1000 / 5000)


def test_an_ad_meta_never_told_us_about_is_in_none_of_the_three_levels(db):
    # A third-party token in utm_content has no campaign, so counting it
    # at ad level alone would make the levels disagree.
    db.execute("INSERT INTO shopify_order_clicks VALUES (?,?,?,?,?,?,?,?,?,?)",
               ("2026-10-01 12:00:00", "kwik", "kwik", "tok", "tok", "tok", "tok", 700, 1, 1))
    for grain in ("ad", "adset", "campaign"):
        rows = query(db, grain)
        assert "tok" not in rows
        assert sum(r["first_click_revenue"] for r in rows.values()) == 1590


def test_missing_spend_and_zero_revenue_do_not_change_order_presence(db):
    # `idle` has orders but no spend inside the range, and `e` has an
    # order worth nothing. Neither fact may remove a row or invent a
    # ROAS out of a cost of zero.
    rows = query(db, "ad")
    assert rows["idle"]["first_click_spend"] is None
    assert rows["idle"]["last_click_spend"] is None
    assert rows["idle"]["first_click_roas"] is None
    assert rows["e"]["first_click_spend"] == 1500
    assert rows["e"]["first_click_roas"] == 0


def test_an_order_with_an_entity_at_one_end_only_is_excluded(db):
    """The section counts a PAIR or nothing.

    `unknown` opened one order that closed with no ad at all. Counting
    it would put its revenue in the first-click column and nothing in
    the last-click column, and the two totals would stop matching --
    on live data that one-ended revenue came to Rs 52.1 L and left a
    Rs 6.3 L gap between the columns that read as an error and was not.

    The exclusion is real money, so the endpoint reports what it
    dropped rather than quietly shrinking; this only pins that the row
    is gone from the table.
    """
    rows = query(db, "ad")
    assert "unknown" not in rows
    # And the two columns now total the same over what remains.
    first = sum(r["first_click_revenue"] for r in rows.values())
    last = sum(r["last_click_revenue"] for r in rows.values())
    assert first == last


def test_changing_range_changes_orders_and_both_spend_columns(db):
    rows = query(db, "ad", end="2026-10-01")
    assert rows["a"]["first_click_spend"] == rows["a"]["last_click_spend"] == 1100
    assert rows["a"]["first_click_revenue"] == 300
    assert rows["a"]["last_click_revenue"] == 0
    assert rows["b"]["first_click_spend"] == 0
    assert rows["b"]["last_click_spend"] == 900
    assert "c" not in rows


def test_source_grain_retains_revenue_without_inventing_channel_spend(db):
    row = query(db, "source")["META"]
    assert row["first_click_revenue"] == row["last_click_revenue"] == 1640
    for field in ("spend", "first_click_spend", "last_click_spend", "first_click_roas", "last_click_roas"):
        assert row[field] is None


def test_the_headline_totals_do_not_depend_on_the_row_limit(db):
    """A figure that moves when you change a page size is a trap.

    The table sorts by first-click revenue, so the top N by that measure
    are not the top N by last-click revenue. Summed over the page the
    two disagree -- on live data, Rs 56,746 apart at 200 rows while all
    2,156 entities totalled identically, which read as an attribution
    error and was a sampling artifact. The cards therefore report the
    window, and the window is what this pins.
    """
    rows = query(db, "ad")
    first = sum(r["first_click_revenue"] for r in rows.values())
    last = sum(r["last_click_revenue"] for r in rows.values())
    # Over EVERY entity the two sides cover the same orders, so they
    # agree exactly. That is the property the headline figures rely on.
    assert first == last
    # And it is a real number, not two zeroes agreeing.
    assert first > 0
