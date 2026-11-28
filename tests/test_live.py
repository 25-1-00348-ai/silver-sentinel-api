from helpers import envelope

from sentinel.codes import Op

ROUTE = "33333333-3333-3333-3333-333333333333"


def test_live_entries_carry_status_and_paging_keeps_extract_intact(client, db):
    db.on("FROM public.route WHERE", {"ok": 1})
    db.on("FROM public.current_value",
          [{"uuid": "a", "type": "occupancy", "source": "crowd", "confidence": "low", "_k0": "a"}])
    data = envelope(client.get(f"/api/routes/{ROUTE}/live"), Op.OK)
    entry = data["items"][0]
    assert (entry["status"], entry["freshness_seconds"]) == ("Unconfirmed", 900)
    assert "EXTRACT(EPOCH FROM now() - last_reported_at)" in db.calls[-1][0]
