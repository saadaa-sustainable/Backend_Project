"""Every rupee of ad spend lands on a product, by the ad's landing page."""
import pytest

from app.services.gold.cpis import allocate_spend

PAGE_SKU = {"/collections/men-cotton-pant": "SMCP"}
# (page, scope, order_id, sku, qty, line_rev, order_rev, order_qty)
LINES = [
    # Bought a kurta through a cotton-pant ad.
    ("/collections/men-cotton-pant", None, "o1", "SDFSK", 1, 1000.0, 1000.0, 1),
    # Homepage: one mixed basket and one single-item order.
    ("/", None, "o2", "SMCP", 1, 600.0, 2000.0, 2),
    ("/", None, "o2", "SDCP", 1, 1400.0, 2000.0, 2),
    ("/", None, "o3", "SDCP", 1, 2000.0, 2000.0, 1),
]


def run(spend, lost=None, lines=LINES):
    return allocate_spend(lines, spend, lost or {}, PAGE_SKU)


def test_one_product_page_gives_its_whole_spend_to_that_product():
    out, unplaced = run({("/collections/men-cotton-pant", None): 500.0})
    assert out == {("SMCP", None): {"equal": 500.0, "vw": 500.0, "direct": 500.0, "fallback": 0.0}}
    assert unplaced == 0


def test_shared_page_splits_by_its_own_orders_both_ways():
    out, _ = run({("/", None): 400.0})
    # Equal: 200 per order; o2 splits 30/70 by line value.
    assert out[("SMCP", None)]["equal"] == pytest.approx(60.0)
    assert out[("SDCP", None)]["equal"] == pytest.approx(340.0)
    # Value weighted: by line value over the page's 4000.
    assert out[("SMCP", None)]["vw"] == pytest.approx(60.0)
    assert out[("SDCP", None)]["vw"] == pytest.approx(340.0)
    assert ("SDFSK", None) not in out  # its order came from another page


def test_spend_with_no_link_or_no_order_falls_back_to_every_order():
    out, unplaced = run({("/collections/sale", None): 300.0}, lost={None: 300.0})
    assert unplaced == 0
    assert sum(c["equal"] for c in out.values()) == pytest.approx(600.0)
    assert sum(c["vw"] for c in out.values()) == pytest.approx(600.0)
    assert sum(c["fallback"] for c in out.values()) == pytest.approx(600.0)
    assert out[("SDFSK", None)]["equal"] == pytest.approx(200.0)  # one of three orders


def test_spend_never_crosses_days_and_a_day_without_orders_is_reported():
    lines = [("/", "mon", "o1", "SDCP", 1, 100.0, 100.0, 1)]
    out, unplaced = run({("/", "mon"): 50.0, ("/", "tue"): 70.0}, lines=lines)
    assert out == {("SDCP", "mon"): {"equal": 50.0, "vw": 50.0, "direct": 0.0, "fallback": 0.0}}
    assert unplaced == 70.0
