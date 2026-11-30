import logging

import httpx
from conftest import ORIGIN, SECRET, USER
from helpers import envelope

from sentinel import auth
from sentinel.codes import Op


def test_codes_are_unique():
    assert len({op.code for op in Op}) == len(list(Op))


def test_unknown_path_and_method_use_the_envelope(client):
    envelope(client.get("/nope"), Op.NOT_FOUND)
    envelope(client.delete("/api/health"), Op.METHOD_NOT_ALLOWED)


def test_exception_text_is_logged_not_returned(client, db, caplog):
    db.on("stop", RuntimeError("secret detail"))
    with caplog.at_level(logging.ERROR):
        response = client.get("/api/stops")
    envelope(response, Op.SERVER_ERROR)
    assert "secret detail" not in response.get_data(as_text=True)
    assert "secret detail" in caplog.text


def test_unreachable_database(client, db):
    db.on("schema_version", httpx.ConnectError("refused"))
    envelope(client.get("/api/health"), Op.UNAVAILABLE)


def test_cors_allows_only_listed_origins(client):
    allowed = client.options("/api/reports", headers={"Origin": ORIGIN})
    assert allowed.headers["Access-Control-Allow-Origin"] == ORIGIN
    other = client.get("/nope", headers={"Origin": "https://evil.example"})
    assert "Access-Control-Allow-Origin" not in other.headers


def test_bad_tokens_are_rejected(client, db):
    tokens = (None, "nonsense", auth.issue(USER, "other-secret"),
              auth.issue(USER, SECRET, ttl=-1))
    for token in tokens:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        envelope(client.get("/api/me", headers=headers), Op.UNAUTHENTICATED)
    assert db.requests == []


def test_roles_are_enforced(client, signed_in):
    headers = signed_in("contributor")
    envelope(client.get("/api/moderation/queue", headers=headers), Op.FORBIDDEN)
    envelope(client.get("/api/admin/stops", headers=headers), Op.FORBIDDEN)


def test_suspended_user_sees_reason_and_appeal_contact(client, signed_in):
    headers = signed_in(status="suspended", suspension_reason="Spam")
    data = envelope(client.get("/api/me/favorites", headers=headers), Op.SUSPENDED)
    assert data == {"reason": "Spam", "appeal_email": "appeal@example.org"}


def test_lists_are_paged(client, db):
    db.on("stop", [{"uuid": str(i)} for i in range(3)])
    data = envelope(client.get("/api/stops?limit=2"), Op.OK)
    assert [row["uuid"] for row in data["items"]] == ["0", "1"]
    params = db.sent("stop")[-1].url.params
    assert (params["offset"], params["limit"]) == ("0", "3")
    client.get("/api/stops?limit=2&cursor=" + data["next_cursor"])
    assert db.sent("stop")[-1].url.params["offset"] == "2"
    envelope(client.get("/api/stops?limit=101"), Op.INVALID_INPUT)
    envelope(client.get("/api/stops?cursor=zzz"), Op.INVALID_INPUT)


def test_live_entries_carry_status_and_age(client, db):
    db.on("route", [{"uuid": USER}])
    db.on("current_value", [{
        "uuid": "a", "type": "occupancy", "source": "crowd", "confidence": "low",
        "last_reported_at": "2026-01-01T00:00:00+00:00",
        "expires_at": "2026-01-01T00:15:00+00:00"}])
    entry = envelope(client.get(f"/api/routes/{USER}/live"), Op.OK)["items"][0]
    assert (entry["status"], entry["stale"], entry["freshness_seconds"]) == (
        "Unconfirmed", True, 900)
    assert entry["age_seconds"] > 0


def test_cron_needs_its_secret(client, db):
    envelope(client.get("/api/cron/retention"), Op.UNAUTHENTICATED)
    assert db.requests == []
    db.on("ss_retention", {"reports": 0})
    response = client.get("/api/cron/retention", headers={"Authorization": "Bearer cron"})
    assert envelope(response, Op.OK) == {"reports": 0}
