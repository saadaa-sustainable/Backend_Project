#!/usr/bin/env python
"""Meta figures the hourly tracker does not have: audience type and budgets.

Two tables, both a DAY-TO-DATE snapshot that each run overwrites:

  tracker_meta_audience   spend, reported purchase value, impressions and
                          reach by Meta's audience segment (prospecting /
                          engaged / existing), per campaign and per account.
  tracker_meta_budget     every active campaign's budget, where it is set
                          (campaign or ad set), bid strategy and bid cap.

WHY A SNAPSHOT AND NOT HOURLY ROWS. Reach is not additive: an hour's reach
plus the next hour's is not the day's, so frequency only exists for a
whole window. Meta also refuses reach alongside its hourly breakdown.

The account-level audience rows (campaign_id = '') are fetched separately
and are NOT the sum of the campaign rows, for the same reason: a person
reached by two campaigns is one person to the account.

Budgets cannot be backfilled -- Meta only reports the current ones -- so
--from/--to fills the audience table alone.

    .venv/bin/python scripts/fetch_tracker_meta.py              # today
    .venv/bin/python scripts/fetch_tracker_meta.py --days 8     # and 7 back
    .venv/bin/python scripts/fetch_tracker_meta.py --dry-run
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.dbq import connect  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
AUDIENCE, BUDGET = "public.tracker_meta_audience", "public.tracker_meta_budget"

DDL = f"""
CREATE TABLE IF NOT EXISTS {AUDIENCE} (
    day_ist        date    NOT NULL,
    account_id     text    NOT NULL,
    campaign_id    text    NOT NULL,   -- '' is the account-level row
    campaign_name  text,
    segment        text    NOT NULL,   -- Meta's user_segment_key, as sent
    spend          numeric,
    purchase_value numeric,
    impressions    bigint,
    reach          bigint,
    fetched_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (day_ist, account_id, campaign_id, segment)
);
CREATE TABLE IF NOT EXISTS {BUDGET} (
    day_ist         date NOT NULL,
    campaign_id     text NOT NULL,
    account_id      text NOT NULL,
    campaign_name   text,
    budget_level    text,              -- 'campaign' (CBO) or 'adset' (ABO)
    adsets          integer,           -- active ad sets under the campaign
    daily_budget    numeric,           -- rupees, not Meta's paise
    lifetime_budget numeric,
    bid_strategy    text,
    bid_min         numeric,           -- cost/bid cap across the ad sets
    bid_max         numeric,
    fetched_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (day_ist, campaign_id)
);
-- 'value', 'volume' or 'mixed': what the ad sets optimise for. Meta's
-- bid_strategy is LOWEST_COST_WITHOUT_CAP for "Highest volume" and for
-- "Highest value" alike; only the ad sets' optimization_goal tells them apart.
ALTER TABLE {BUDGET} ADD COLUMN IF NOT EXISTS bid_goal text;
ALTER TABLE {AUDIENCE} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {BUDGET} ENABLE ROW LEVEL SECURITY;
"""
A_COLS = ["day_ist", "account_id", "campaign_id", "segment", "campaign_name",
          "spend", "purchase_value", "impressions", "reach"]
B_COLS = ["day_ist", "campaign_id", "account_id", "campaign_name", "budget_level", "adsets",
          "daily_budget", "lifetime_budget", "bid_strategy", "bid_min", "bid_max", "bid_goal"]


def upsert(table: str, cols: list[str], key: int) -> str:
    """INSERT .. ON CONFLICT on the first `key` columns of `cols`."""
    sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols[key:])
    return (f"INSERT INTO {table} ({', '.join(cols)}) VALUES %s "
            f"ON CONFLICT ({', '.join(cols[:key])}) DO UPDATE SET {sets}, fetched_at = now()")


def get(url: str) -> list[dict]:
    """Every page of a Graph API list. Errors never carry the URL: it holds the token."""
    out: list[dict] = []
    while url:
        try:
            with urllib.request.urlopen(url, timeout=90) as r:
                d = json.load(r)
        except urllib.error.HTTPError as e:
            err = (json.load(e) or {}).get("error", {})
            raise SystemExit(f"Meta refused the request: {err.get('message')} "
                             f"(code {err.get('code')})") from None
        out += d.get("data", [])
        url = d.get("paging", {}).get("next")
    return out


def purchase_value(row: dict) -> float:
    return sum(float(a["value"]) for a in row.get("action_values") or []
               if a.get("action_type") == "omni_purchase")


def audience_rows(account_id: str, rows: list[dict]) -> list[tuple]:
    """Insights rows -> table rows. A row with no campaign is the account's own."""
    return [(r["date_start"], account_id, r.get("campaign_id", ""),
             r.get("user_segment_key") or "unknown", r.get("campaign_name"), float(r.get("spend") or 0),
             purchase_value(r), int(float(r.get("impressions") or 0)),
             int(float(r.get("reach") or 0))) for r in rows]


def budget_row(day: str, account_id: str, c: dict, adsets: list[dict],
               goal_sets: list[dict] | None = None) -> tuple:
    """One campaign's budget and bid, read off the campaign or else its ad sets.

    A campaign that carries a budget is CBO and its own bid strategy is
    the one that applies. Without one the budget is the ad sets' (ABO),
    so both the amount and the strategy come from them.

    `goal_sets` are the ad sets to read the optimisation goal from when
    none is active: a campaign with nothing running still has a strategy.
    """
    rupees = lambda v: float(v) / 100 if v else None  # noqa: E731 -- Meta sends paise
    total = lambda k: sum(float(s[k]) for s in adsets if s.get(k)) / 100 or None  # noqa: E731
    cbo = bool(c.get("daily_budget") or c.get("lifetime_budget"))
    caps = [float(s["bid_amount"]) / 100 for s in adsets if s.get("bid_amount")]
    strategies = sorted({s["bid_strategy"] for s in adsets or goal_sets or [] if s.get("bid_strategy")})
    return (day, c["id"], account_id, c.get("name"), "campaign" if cbo else "adset", len(adsets),
            rupees(c.get("daily_budget")) if cbo else total("daily_budget"),
            rupees(c.get("lifetime_budget")) if cbo else total("lifetime_budget"),
            c.get("bid_strategy") or " / ".join(strategies) or None,
            min(caps) if caps else None, max(caps) if caps else None,
            bid_goal(adsets or goal_sets or []))


def bid_goal(adsets: list[dict]) -> str | None:
    """'value' when every ad set optimises for value, 'volume' when none does."""
    kinds = {"value" if s["optimization_goal"] == "VALUE" else "volume"
             for s in adsets if s.get("optimization_goal")}
    return "mixed" if len(kinds) > 1 else next(iter(kinds), None)


def fetch(cred, lo: date, hi: date, with_budget: bool) -> tuple[list[tuple], list[tuple]]:
    acct = cred.ad_account_id if str(cred.ad_account_id).startswith("act_") else f"act_{cred.ad_account_id}"
    root = f"https://graph.facebook.com/{cred.api_version}/{acct}/"

    def q(path: str, **params) -> list[dict]:
        return get(root + path + "?" + urllib.parse.urlencode(
            {"access_token": cred.access_token, "limit": 500, **params}))

    span = dict(time_range=json.dumps({"since": lo.isoformat(), "until": hi.isoformat()}),
                time_increment=1, breakdowns="user_segment_key")
    fields = "spend,impressions,reach,action_values"
    audience = audience_rows(acct, q("insights", level="account", fields=fields, **span))
    audience += audience_rows(acct, q("insights", level="campaign",
                                      fields="campaign_id,campaign_name," + fields, **span))
    budget: list[tuple] = []
    if with_budget:
        sets: dict[str, list[dict]] = {}
        for s in q("adsets", effective_status='["ACTIVE"]',
                   fields="campaign_id,daily_budget,lifetime_budget,bid_strategy,bid_amount,optimization_goal"):
            sets.setdefault(s["campaign_id"], []).append(s)
        camps = q("campaigns", effective_status='["ACTIVE"]',
                  fields="name,daily_budget,lifetime_budget,bid_strategy")
        # Active campaigns whose ad sets are all paused: one more read, any
        # status, only for the goal and the strategy.
        idle = [c["id"] for c in camps if c["id"] not in sets]
        paused: dict[str, list[dict]] = {}
        if idle:
            for s in q("adsets", fields="campaign_id,optimization_goal,bid_strategy", filtering=json.dumps(
                    [{"field": "campaign.id", "operator": "IN", "value": idle}])):
                paused.setdefault(s["campaign_id"], []).append(s)
        budget = [budget_row(hi.isoformat(), acct, c, sets.get(c["id"], []), paused.get(c["id"]))
                  for c in camps]
    return audience, budget


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=int, default=1, help="today and this many days back, less one")
    ap.add_argument("--from", dest="lo", type=date.fromisoformat)
    ap.add_argument("--to", dest="hi", type=date.fromisoformat)
    ap.add_argument("--dry-run", action="store_true", help="fetch and count, write nothing")
    args = ap.parse_args()

    from app.core.security import get_all_meta_credentials  # noqa: PLC0415 -- needs .env

    today = datetime.now(IST).date()
    hi = args.hi or today
    lo = args.lo or hi - timedelta(days=max(args.days, 1) - 1)
    audience: list[tuple] = []
    budget: list[tuple] = []
    for cred in get_all_meta_credentials():
        a, b = fetch(cred, lo, hi, with_budget=hi == today)
        print(f"  account ..{str(cred.ad_account_id)[-4:]}: {len(a)} audience rows, {len(b)} campaigns")
        audience += a
        budget += b
    if args.dry_run:
        print(f"dry run: {len(audience)} audience rows, {len(budget)} budget rows, {lo} to {hi}")
        return 0

    import psycopg2.extras  # noqa: PLC0415

    with connect(autocommit=False) as conn, conn.cursor() as cur:
        cur.execute(DDL)
        psycopg2.extras.execute_values(cur, upsert(AUDIENCE, A_COLS, 4), audience, page_size=500)
        if budget:
            # Replaced, not merged: a campaign paused since the last run
            # must leave today's board rather than sit there with a stale budget.
            cur.execute(f"DELETE FROM {BUDGET} WHERE day_ist = %s", (hi,))
            psycopg2.extras.execute_values(cur, upsert(BUDGET, B_COLS, 2), budget, page_size=500)
        conn.commit()
    print(f"wrote {len(audience)} audience rows and {len(budget)} budget rows, {lo} to {hi}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
