import logging

import httpx

from conftest import USER, account, api_error, make_client
from helpers import envelope
from sentinel import auth, google_token
from sentinel.codes import Op

IDENTITY = {"sub": "google-123", "email": "rider@example.org", "name": "Rider One"}
ID_TOKEN = "header.payload.signature-that-must-never-be-logged"


def verified(identity=IDENTITY):
    seen = []

    def verify(token, audiences):
        seen.append((token, audiences))
        return identity
    verify.seen = seen
    return verify


def refused(error):
    def verify(token, audiences):
        raise error
    return verify


def sign_in(client, token=ID_TOKEN):
    return client.post("/api/auth/google", json={"id_token": token})


def stored(**changes):
    """An account row as the database returns it, with the columns that must stay private."""
    return {**account(), "google_sub": IDENTITY["sub"], "email": IDENTITY["email"], **changes}


def test_a_first_sign_in_creates_a_contributor_and_returns_a_working_token(db):
    db.on("account", [stored()], method="POST")
    verify = verified()

    data = envelope(sign_in(make_client(verify)), Op.OK)

    assert verify.seen == [(ID_TOKEN, ["web-client-id"])]
    assert data["new_account"] is True
    assert auth.read_token("Bearer " + data["token"], "test-secret") == USER
    assert data["expires_at"]
    sent = db.body("account", "POST")
    assert sent["google_sub"] == "google-123" and sent["email"] == "rider@example.org"
    assert sent["display_name"] == "Rider One"
    assert sent["created_by"] == sent["uuid"]
    # The database sets the role, status and trust, so the client can never pick them.
    assert not {"role", "status", "trust_weight", "id"} & set(sent)


def test_the_reply_never_shows_the_google_id_or_the_email(db):
    db.on("account", [stored()], method="POST")

    data = envelope(sign_in(make_client(verified())), Op.OK)

    assert set(data["profile"]) == set(account()) - {"trust_weight"}
    assert "google-123" not in str(data) and "rider@example.org" not in str(data)


def test_signing_in_again_finds_the_same_account(db):
    db.on("account", [stored()], method="GET")

    data = envelope(sign_in(make_client(verified())), Op.OK)

    assert data["new_account"] is False
    assert db.sent("account", "POST") == []
    assert [r for r in db.sent("account", "GET")][0].url.params["google_sub"] == "eq.google-123"


def test_a_suspended_account_still_gets_a_token_and_its_reason(db):
    db.on("account", [stored(status="suspended", suspension_reason="Spam")], method="GET")

    data = envelope(sign_in(make_client(verified())), Op.OK)

    assert data["profile"]["status"] == "suspended"
    assert data["profile"]["suspension_reason"] == "Spam"
    assert data["profile"]["appeal_email"] == "appeal@example.org"
    assert data["token"]


def test_an_account_waiting_for_deletion_still_gets_a_token(db):
    db.on("account", [stored(deletion_requested_at="2026-12-01T00:00:00+00:00")], method="GET")

    data = envelope(sign_in(make_client(verified())), Op.OK)

    assert data["profile"]["deletion_requested_at"]
    assert data["token"]


def test_a_token_google_would_refuse_is_unauthenticated_and_creates_nothing(db, caplog):
    caplog.set_level(logging.DEBUG)

    envelope(sign_in(make_client(refused(ValueError("expired")))), Op.UNAUTHENTICATED)

    assert db.requests == []
    assert ID_TOKEN not in caplog.text


def test_google_being_unreachable_is_unavailable(db):
    envelope(sign_in(make_client(refused(google_token.Unavailable()))), Op.UNAVAILABLE)


def test_a_missing_or_malformed_token_is_invalid_input(db):
    client = make_client(verified())
    for body in ({}, {"id_token": ""}, {"id_token": 5}, {"id_token": "x" * 5000}, []):
        envelope(client.post("/api/auth/google", json=body), Op.INVALID_INPUT)
    assert db.requests == []


def test_without_configuration_nothing_is_issued(db):
    envelope(sign_in(make_client(verified(), GOOGLE_CLIENT_ID=[])), Op.UNAVAILABLE)
    envelope(sign_in(make_client(verified(), SESSION_SECRET="")), Op.UNAVAILABLE)
    assert db.requests == []


def test_two_first_sign_ins_at_once_end_up_with_one_account(db):
    reads = []

    def read():
        reads.append(1)
        return httpx.Response(200, json=[] if len(reads) == 1 else [stored()])
    db.on("account", read, method="GET")
    db.on("account", api_error("23505", status=409), method="POST")

    data = envelope(sign_in(make_client(verified())), Op.OK)

    assert data["new_account"] is False
    assert auth.read_token("Bearer " + data["token"], "test-secret") == USER


def test_an_email_already_used_by_another_google_account_is_a_conflict(db):
    db.on("account", api_error("23505", status=409), method="POST")

    envelope(sign_in(make_client(verified())), Op.CONFLICT)


def test_another_database_error_is_not_hidden_as_a_conflict(db):
    db.on("account", api_error("XX000", status=500), method="POST")

    envelope(sign_in(make_client(verified())), Op.SERVER_ERROR)


def test_the_route_needs_no_token_and_no_proxy_key(db):
    db.on("account", [stored()], method="POST")

    response = make_client(verified()).post(
        "/api/auth/google", json={"id_token": ID_TOKEN}, headers={})

    envelope(response, Op.OK)
