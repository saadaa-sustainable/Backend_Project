from app.services.landing_decision import decide, page_key

P = lambda page, spend, lpv, purchases, value: dict(page=page, spend=spend, lpv=lpv, purchases=purchases, value=value)  # noqa: E731


def test_page_key_drops_tracking_and_keeps_what_changes_the_page():
    assert page_key("https://saadaa.in/collections/x/?utm_source=meta&fbclid=1") == "/collections/x"
    assert page_key("https://www.saadaa.in/collections/x?gender=men&utm_content=7") == "/collections/x?gender=men"
    assert page_key("https://fb.com/canvas_doc/1") is None and page_key(None) is None and page_key("https://saadaa.in") == "/"


def test_a_clear_leader_is_recommended():
    d = decide([P("/a", 100_000, 4000, 200, 320_000), P("/b", 100_000, 4000, 150, 300_000)], 1.0)
    assert d["status"] == "Recommended" and d["page"] == "/a" and d["runner_up"] == "/b" and round(d["cpa_lead"], 2) == 0.25


def test_a_close_result_and_a_roas_reversal_are_not_called():
    assert decide([P("/a", 100_000, 4000, 200, 300_000), P("/b", 100_000, 4000, 190, 300_000)], 1.0)["status"] == "No clear winner"
    assert decide([P("/a", 100_000, 4000, 200, 200_000), P("/b", 100_000, 4000, 150, 300_000)], 1.0)["status"] == "No clear winner"


def test_thin_data_low_coverage_and_a_single_page():
    assert decide([P("/a", 100_000, 4000, 200, 300_000), P("/b", 9_000, 400, 29, 30_000)], 1.0)["status"] == "Insufficient data"
    assert decide([P("/a", 100_000, 4000, 200, 320_000), P("/b", 100_000, 4000, 150, 300_000)], 0.9)["status"] == "Insufficient data"
    assert decide([P("/a", 100_000, 4000, 200, 300_000)], 1.0)["status"] == "Insufficient data"
    assert decide([], None)["status"] == "Insufficient data"
