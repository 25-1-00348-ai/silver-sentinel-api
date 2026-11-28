import logging

from conftest import ORIGIN, SECRET, USER
from helpers import envelope

from sentinel import auth
from sentinel.codes import Op


def test_codes_are_unique():
    assert len({op.code for op in Op}) == len(list(Op))


def test_health(client, db):
    assert envelope(client.get("/api/health"), Op.OK) == {"status": "ok"}
    assert db.calls == []


def test_unknown_path_and_method_use_the_envelope(client):
    envelope(client.get("/nope"), Op.NOT_FOUND)
    envelope(client.delete("/api/health"), Op.METHOD_NOT_ALLOWED)


def test_exception_text_is_logged_not_returned(client, db, caplog):
    db.on("FROM public.stop", RuntimeError("secret detail"))
    with caplog.at_level(logging.ERROR):
        response = client.get("/api/stops")
    envelope(response, Op.SERVER_ERROR)
    assert "secret detail" not in response.get_data(as_text=True)
    assert "secret detail" in caplog.text


def test_cors_allows_only_listed_origins(client):
    allowed = client.options("/api/reports", headers={"Origin": ORIGIN})
    assert allowed.headers["Access-Control-Allow-Origin"] == ORIGIN
    other = client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert "Access-Control-Allow-Origin" not in other.headers


def test_bad_tokens_are_rejected(client):
    tokens = (None, "nonsense", auth.issue(USER, "other-secret"),
              auth.issue(USER, SECRET, ttl=-1))
    for token in tokens:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        envelope(client.get("/api/me", headers=headers), Op.UNAUTHENTICATED)


def test_roles_are_enforced(client, signed_in):
    headers = signed_in("contributor")
    envelope(client.get("/api/moderation/queue", headers=headers), Op.FORBIDDEN)
    envelope(client.get("/api/admin/stops", headers=headers), Op.FORBIDDEN)


def test_suspended_user_sees_reason_and_appeal_contact(client, signed_in):
    headers = signed_in(status="suspended", suspension_reason="Spam")
    data = envelope(client.get("/api/me/favorites", headers=headers), Op.SUSPENDED)
    assert data == {"reason": "Spam", "appeal_email": "appeal@example.org"}


def test_lists_are_paged(client, db):
    db.on("FROM public.stop", [{"uuid": str(i), "_k0": "a", "_k1": str(i)} for i in range(3)])
    data = envelope(client.get("/api/stops?limit=2"), Op.OK)
    assert [row["uuid"] for row in data["items"]] == ["0", "1"]
    assert db.calls[-1][1][-1] == 3
    client.get("/api/stops?cursor=" + data["next_cursor"])
    assert db.calls[-1][1][:2] == ["a", "1"]
    envelope(client.get("/api/stops?limit=101"), Op.INVALID_INPUT)
    envelope(client.get("/api/stops?cursor=zzz"), Op.INVALID_INPUT)


def test_cron_needs_its_secret(client, db):
    envelope(client.get("/api/cron/retention"), Op.UNAUTHENTICATED)
    assert db.calls == []
    envelope(client.get("/api/cron/retention", headers={"Authorization": "Bearer cron"}), Op.OK)
