"""The CPIS v2 rules, checked against rows of the team's December sheet."""
from app.services.cpis_v2 import creatives_needed, eligible, weekly_plan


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
