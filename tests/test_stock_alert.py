from scripts.refresh_inventory_tracker import stock_messages


def test_one_line_per_colour_and_long_lists_split():
    assert stock_messages([]) == []
    rows = [("Polo", "SMCCPBE", "M", 4), ("Polo", "SMCCPBE", "L", 9), ("Polo", "SMCCPWH", "S", 1)]
    (msg,) = stock_messages(rows)
    assert "3 variant(s) went out of stock" in msg
    assert "*Polo* (SMCCPBE): M (had 4), L (had 9)" in msg and "(SMCCPWH): S (had 1)" in msg

    many = [(f"Product {i}", f"SKU{i}", "M", 1) for i in range(200)]
    parts = stock_messages(many, limit=500)
    assert len(parts) > 1 and all(len(p) <= 500 for p in parts)
    assert sum(p.count("\u2022") for p in parts) == 200
