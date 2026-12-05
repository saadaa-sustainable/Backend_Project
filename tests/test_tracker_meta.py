"""The two shapes fetch_tracker_meta turns Meta's answers into."""
from scripts.fetch_tracker_meta import A_COLS, audience_rows, budget_row, upsert


def test_audience_row_keeps_only_omni_purchase_value():
    row = {"date_start": "2026-12-05", "campaign_id": "c1", "campaign_name": "A<B",
           "user_segment_key": "engaged", "spend": "10.5", "impressions": "200", "reach": "100",
           "action_values": [{"action_type": "omni_purchase", "value": "40"},
                             {"action_type": "purchase", "value": "40"}]}
    assert audience_rows("act_1", [row]) == [
        ("2026-12-05", "act_1", "c1", "engaged", "A<B", 10.5, 40.0, 200, 100)]
    # An account-level row has no campaign and still lands on the key.
    assert audience_rows("act_1", [{"date_start": "2026-12-05", "spend": "1"}])[0][2:4] == ("", "unknown")
    assert len(audience_rows("act_1", [row])[0]) == len(A_COLS)


def test_budget_comes_from_the_campaign_when_it_has_one_else_the_ad_sets():
    cbo = budget_row("2026-12-05", "act_1",
                     {"id": "c1", "name": "n", "daily_budget": "500000", "bid_strategy": "COST_CAP"},
                     [{"bid_amount": "31000"}, {"bid_amount": "36000"}])
    assert cbo[4:] == ("campaign", 2, 5000.0, None, "COST_CAP", 310.0, 360.0)
    abo = budget_row("2026-12-05", "act_1", {"id": "c2", "name": "n"},
                     [{"daily_budget": "80000", "bid_strategy": "LOWEST_COST_WITHOUT_CAP"},
                      {"daily_budget": "20000", "bid_strategy": "LOWEST_COST_WITHOUT_CAP"}])
    assert abo[4:] == ("adset", 2, 1000.0, None, "LOWEST_COST_WITHOUT_CAP", None, None)


def test_upsert_conflicts_on_the_leading_key_columns():
    sql = upsert("t", ["a", "b", "c"], 2)
    assert "ON CONFLICT (a, b)" in sql and "c = EXCLUDED.c" in sql and "a = EXCLUDED.a" not in sql
