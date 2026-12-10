"""CPIS v2: how many creatives each testing campaign needs, and which
SKUs the new ones should be made for, week by week.

The rules are the team's "Creative Testing" method:

  weekly budget      = campaign daily budget x 7
  cost per creative  = 50,000 impressions at the campaign's own CPM
  creatives needed   = floor(weekly budget / cost per creative), 3..50;
                       0 when the campaign is paused or no SKU is eligible
  live now           = creatives with >= Rs 100 spend in the last 7 days, split:
                         judged      50,000+ lifetime impressions, across every
                                     ad that ever carried the creative
                         under test  below that; "new" when its first ad is
                                     within the last 30 days, otherwise "old"
  gap                = needed - under test. A judged creative no longer
                       needs judging, so it does not use up the campaign's number.
  new each week      = 25% of needed, plus half of a positive gap in W1 and W2;
                       every scheduled SKU >= 1, heroes >= 2, rest by turnover share
  SKU eligibility    = in-stock rate > 65% (heroes are kept regardless)
  weeks              = heroes every week; rotation A in W1 + W3; B in W2 + W4;
                       W1..W4 are the first four Mondays of the plan month

Every campaign gets its number. Which SKUs sit in which campaign, and
their hero / rotation slot, is a planning decision the data cannot
derive, so it lives here; a campaign with no SKU list is judged on its
budget alone and its new creatives are given per week, not per SKU.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

IMPRESSIONS_TO_JUDGE = 50_000
MIN_CREATIVES, MAX_CREATIVES = 3, 50
STOCK_RULE_PCT = 65.0
LIVE_SPEND_FLOOR = 100
NEW_WITHIN_DAYS = 30


def week_starts(year: int, month: int) -> list[date]:
    """W1..W4 of a plan month: its first four Mondays (Dec 2026 -> 7, 14, 21, 28).

    shortcut: a month with five Mondays has its last week left inside W4;
    give it a W5 if the team starts planning a fifth week.
    """
    first = date(year, month, 1)
    monday = first + timedelta(days=(7 - first.weekday()) % 7)
    return [monday + timedelta(days=7 * i) for i in range(4)]


def plan_month(today: date) -> tuple[int, int]:
    """The plan month `today` falls in. Days before a month's first Monday
    still belong to the previous month's W4."""
    y, m = today.year, today.month
    if today < week_starts(y, m)[0]:
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return y, m

#: (label, Meta campaign id, [(master SKU, "hero" | "A" | "B")], note)
CAMPAIGNS: list[tuple[str, str, list[tuple[str, str]], str]] = [
    ("Kurta", "120214622004650431", [("SMFSK", "hero"), ("SMFFK", "A"), ("SMFLK", "B")], ""),
    ("SMCP", "120233615696240431", [("SMCP", "hero")], ""),
    ("Bottomwear > 999", "120252400749030431", [], "Standby SKUs: SMLP, SMCFP"),
    ("Shirt", "120242205915810431", [], ""),
    ("SMANJ", "120251301383740431", [("SMANJ", "B")], ""),
    ("BW below 999", "120235188471980422",
     [("SDCP", "hero"), ("SDVPL", "A"), ("SDAS", "A"), ("SDAWP", "B"), ("SDARP", "B")], ""),
    ("BW above 999", "120254255371570422", [("SDLP", "A"), ("SDASP", "B")], ""),
    ("SDAWP", "120254631224600422", [("SDAWP", "B")], ""),
    ("other tops", "120254672822050422",
     [("SDRST", "A"), ("SDAWC", "A"), ("SDLCT", "A"), ("SDRPT", "B"), ("SDFCT", "B")], ""),
    ("Shirts below 1200", "120254660187960422", [("SDCES", "A"), ("SDALS", "B")], ""),
    ("Shirts above 1200", "120254672903060422", [], ""),
    ("Kurta Scale", "120253394748030422",
     [("SDFSK", "hero"), ("SDASK", "A"), ("SDFLK", "A"), ("SDAPSK", "A"), ("SDAVLK", "A"),
      ("SDAMK", "B"), ("SDAPLK", "B"), ("SDAVSK", "B"), ("SDFAK", "B")], ""),
]


def eligible(slot: str, stock_rate: float | None) -> bool:
    return slot == "hero" or (stock_rate is not None and stock_rate > STOCK_RULE_PCT)


def creatives_needed(weekly_budget: float, cpm: float | None,
                     paused: bool, has_eligible_sku: bool) -> tuple[int, str]:
    """(needed, status)."""
    if paused:
        return 0, "Paused"
    if not has_eligible_sku:
        return 0, "No SKU passes stock rule"
    if not cpm:
        return 0, "No CPM yet"
    raw = math.floor(weekly_budget / (IMPRESSIONS_TO_JUDGE / 1000 * cpm))
    if raw < MIN_CREATIVES:
        return MIN_CREATIVES, f"Minimum {MIN_CREATIVES} applied"
    if raw > MAX_CREATIVES:
        return MAX_CREATIVES, f"Maximum {MAX_CREATIVES} applied"
    return raw, "Active"


def weekly_totals(needed: int, gap: int) -> list[int]:
    """New creatives for W1..W4 of a campaign that has no SKU list to
    split them across: 25% of needed, plus half of a positive gap in W1 and W2."""
    if needed <= 0:
        return [0, 0, 0, 0]
    base = math.ceil(needed * 0.25)
    extra = math.ceil(gap / 2) if gap > 0 else 0
    return [base + extra, base + extra, base, base]


def weekly_plan(needed: int, gap: int,
                skus: list[tuple[str, str, float]]) -> dict[str, list[int]]:
    """New creatives per SKU for W1..W4. `skus` is the ELIGIBLE ones only:
    (sku, slot, 30-day turnover)."""
    plan = {sku: [0, 0, 0, 0] for sku, _, _ in skus}
    if needed <= 0:
        return plan
    base = math.ceil(needed * 0.25)
    extra = math.ceil(gap / 2) if gap > 0 else 0
    for w in range(4):
        rota = "A" if w % 2 == 0 else "B"
        sched = [s for s in skus if s[1] in ("hero", rota)]
        if not sched:
            continue
        for sku, slot, _ in sched:
            plan[sku][w] = 2 if slot == "hero" else 1
        rest = base + (extra if w < 2 else 0) - sum(plan[s[0]][w] for s in sched)
        if rest <= 0:
            continue
        total = sum(t for _, _, t in sched)
        shares = [(t / total if total else 1 / len(sched)) * rest for _, _, t in sched]
        for (sku, _, _), share in zip(sched, shares):
            plan[sku][w] += math.floor(share)
        left = rest - sum(math.floor(x) for x in shares)
        # Largest remainder, so the week's total is exactly the budgeted one.
        for i in sorted(range(len(sched)), key=lambda i: shares[i] - math.floor(shares[i]), reverse=True)[:left]:
            plan[sched[i][0]][w] += 1
    return plan
