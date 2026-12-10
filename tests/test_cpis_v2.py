"""The CPIS v2 rules, checked against rows of the team's December sheet."""
from datetime import date

from app.services.cpis_v2 import (
    creatives_needed, eligible, plan_month, week_starts, weekly_plan, weekly_totals)


def test_a_campaign_without_skus_still_gets_weekly_numbers():
    assert weekly_totals(45, 22) == [23, 23, 12, 12]
    assert weekly_totals(10, -4) == [3, 3, 3, 3]
    assert weekly_totals(0, 0) == [0, 0, 0, 0]


def test_weeks_are_the_first_four_mondays():
    assert week_starts(2026, 12) == [date(2026, 12, d) for d in (7, 14, 21, 28)]
    assert week_starts(2027, 1) == [date(2027, 1, d) for d in (4, 11, 18, 25)]
    assert week_starts(2027, 2)[0] == date(2027, 2, 1)   # a month that starts on a Monday
    # 1-3 Jan sit in December's W4; the plan turns over on the first Monday.
    assert plan_month(date(2026, 12, 10)) == (2026, 12)
    assert plan_month(date(2027, 1, 3)) == (2026, 12)
    assert plan_month(date(2027, 1, 4)) == (2027, 1)


def test_needed_follows_budget_over_cost_to_judge():
    assert creatives_needed(110600, 76.62, False, True) == (28, "Active")
    assert creatives_needed(35000, 270.25, False, True) == (3, "Minimum 3 applied")
    assert creatives_needed(42000, 172.06, True, True) == (0, "Paused")
    assert creatives_needed(35000, 80.63, False, False) == (0, "No SKU passes stock rule")


def test_hero_survives_the_stock_rule():
    assert eligible("hero", 61.2) and eligible("A", 65.1) and not eligible("B", 65.0)


def test_weekly_plan_matches_the_sheet():
    # One hero, gap of 22: 25% of 45 each week, plus half the gap in W1 and W2.
    assert weekly_plan(45, 22, [("SMCP", "hero", 1.0)]) == {"SMCP": [23, 23, 12, 12]}
    # Rotation only: nothing in the weeks the SKU is not scheduled.
    assert weekly_plan(10, 1, [("SMANJ", "B", 1.0)]) == {"SMANJ": [0, 4, 0, 3]}
    assert weekly_plan(5, 2, [("SDLP", "A", 1.0), ("SDASP", "B", 1.0)]) == {
        "SDLP": [3, 0, 2, 0], "SDASP": [0, 3, 0, 2]}
    # Hero takes the remainder by turnover share; minimums still hold.
    kurta = weekly_plan(28, -6, [("SMFSK", "hero", 90.0), ("SMFFK", "A", 5.0), ("SMFLK", "B", 30.0)])
    assert kurta == {"SMFSK": [6, 5, 6, 5], "SMFFK": [1, 0, 1, 0], "SMFLK": [0, 2, 0, 2]}
    # Minimums can exceed the week's budget; they are never cut.
    assert weekly_plan(3, -9, [("X", "A", 1.0), ("Y", "A", 1.0), ("Z", "A", 1.0)])["X"] == [1, 0, 1, 0]
    assert weekly_plan(0, 0, [("X", "hero", 1.0)]) == {"X": [0, 0, 0, 0]}
