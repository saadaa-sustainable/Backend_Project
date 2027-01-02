import io
import json

from scripts import refresh_inventory_tracker as inv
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


def test_each_listed_member_is_messaged_and_one_failure_does_not_stop_the_rest(monkeypatch, capsys):
    sent = []

    def fake(req, timeout):
        body = json.loads(req.data)
        sent.append((body["channel"], req.get_header("Authorization")))
        return io.BytesIO(json.dumps({"ok": body["channel"] != "UBAD", "error": "channel_not_found"}).encode())

    monkeypatch.setattr(inv.urllib.request, "urlopen", fake)
    rows = [("Polo", "SMCCPBE", "M", 4)]

    monkeypatch.delenv("SLACK_STOCK_BOT_TOKEN", raising=False)
    monkeypatch.setenv("SLACK_STOCK_ALERT_USERS", "U1")
    inv.notify_slack(rows)
    assert sent == []  # no token: nothing is sent

    monkeypatch.setenv("SLACK_STOCK_BOT_TOKEN", "xoxb-test")
    monkeypatch.setenv("SLACK_STOCK_ALERT_USERS", "U1, UBAD ,U2")
    inv.notify_slack(rows)
    assert sent == [("U1", "Bearer xoxb-test"), ("UBAD", "Bearer xoxb-test"), ("U2", "Bearer xoxb-test")]
    out = capsys.readouterr().out
    assert "UBAD failed: channel_not_found" in out and "sent to 2 of 3" in out and "xoxb" not in out
