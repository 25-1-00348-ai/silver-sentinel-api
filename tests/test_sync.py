"""Sync rules: scope, paging, conflicts, orphans and repeats, for every table."""
import httpx
import pytest
from conftest import SECRET, USER, account
from helpers import envelope

from app import create_app
from sentinel import auth, registry
from sentinel.codes import Op

A = "22222222-2222-2222-2222-222222222222"
B = "33333333-3333-3333-3333-333333333333"
PARENT = "44444444-4444-4444-4444-444444444444"
STAMP = "2026-01-01T00:00:00+00:00"
TABLES = list(registry.TABLES)
PUSHABLE = [n for n, t in registry.TABLES.items() if t.write]


def params(db, name):
    return db.sent(name, "GET")[-1].url.params


@pytest.mark.parametrize("name", TABLES)
@pytest.mark.parametrize("role", registry.ROLES)
def test_pull_and_count_follow_the_registry(client, db, signed_in, name, role):
    headers = signed_in(role)
    table = registry.TABLES[name]
    db.on(name, lambda: httpx.Response(200, headers={"content-range": "*/7"}, json=[]),
          method="HEAD")
    pulled = client.get(f"/api/sync/{name}", headers=headers)
    counted = client.get(f"/api/sync/{name}/count", headers=headers)
    if role not in table.read:
        envelope(pulled, Op.FORBIDDEN)
        envelope(counted, Op.FORBIDDEN)
        return
    if name != "account":  # the fake answers account reads with the session row
        assert envelope(pulled, Op.OK)["table"] == name
    assert envelope(counted, Op.OK) == {"table": name, "count": 7}
    for request in (db.sent(name, "GET")[-1], db.sent(name, "HEAD")[-1]):
        query = request.url.params
        if table.read[role] == "own":
            assert query[table.owner] == f"eq.{USER}"
        elif table.owner and name != "account":
            assert table.owner not in query


def test_every_table_needs_a_session(client, db):
    for name in TABLES:
        envelope(client.get(f"/api/sync/{name}"), Op.UNAUTHENTICATED)
        envelope(client.get(f"/api/sync/{name}/count"), Op.UNAUTHENTICATED)
        envelope(client.post(f"/api/sync/{name}", json={"rows": []}), Op.UNAUTHENTICATED)
    assert db.requests == []


def test_unknown_table(client, signed_in):
    envelope(client.get("/api/sync/schema_version", headers=signed_in()), Op.NOT_FOUND)


def test_staff_see_contributors_without_private_columns(client, db, signed_in):
    headers = signed_in("moderator")
    other = {"uuid": A, "email": "x@y.z", "google_sub": "g", "id": 5, "role": "contributor",
             "server_updated_at": STAMP}
    # First read is the session lookup, second is the pull.
    answers = iter([[account("moderator")], [other]])
    db.on("account", lambda: httpx.Response(200, json=next(answers)), method="GET")
    items = envelope(client.get("/api/sync/account", headers=headers), Op.OK)["items"]
    assert items == [{"uuid": A, "role": "contributor", "server_updated_at": STAMP}]
    assert params(db, "account")["or"] == f"(role.eq.contributor,uuid.eq.{USER})"


def test_paging_and_since(client, db, signed_in):
    headers = signed_in()
    found = [{"uuid": key, "server_updated_at": STAMP, "id": 1} for key in (A, B, PARENT)]
    db.on("stop", found)
    data = envelope(client.get("/api/sync/stop?limit=2&since=2025-01-01T00:00:00Z",
                               headers=headers), Op.OK)
    assert [row["uuid"] for row in data["items"]] == [A, B]
    assert all("id" not in row for row in data["items"])
    assert data["server_time"]
    query = params(db, "stop")
    assert query["limit"] == "3"
    assert query["order"] == "server_updated_at.asc,uuid.asc"
    assert query["server_updated_at"] == "gt.2025-01-01T00:00:00+00:00"
    assert "archived_at" not in query  # deletions travel
    client.get(f"/api/sync/stop?cursor={data['next_cursor']}", headers=headers)
    assert f"uuid.gt.{B}" in params(db, "stop")["or"]
    for bad in ("limit=101", "since=yesterday", "cursor=abc"):
        envelope(client.get(f"/api/sync/stop?{bad}", headers=headers), Op.INVALID_INPUT)


def test_analytics_pull_keeps_the_threshold(client, db, signed_in):
    client.get("/api/sync/analytics_daily", headers=signed_in("admin"))
    assert params(db, "analytics_daily")["report_count"] == "gte.5"


def favorite(key=A, **changes):
    return {"uuid": key, "target_type": "route", "route_uuid": PARENT,
            "updated_at": STAMP, **changes}


def answer(*pairs):
    return [{"uuid": key, "status": status, "row": row} for key, status, row in pairs]


def push(client, headers, name, rows):
    return client.post(f"/api/sync/{name}", json={"rows": rows}, headers=headers)


def test_push_stamps_the_owner_and_drops_unknown_columns(client, db, signed_in):
    headers = signed_in()
    db.on("route", [{"uuid": PARENT}])
    db.on("ss_sync_push", answer((A, "applied", None)))
    row = favorite(account_uuid=B, created_by=B, id=9, bogus=1)
    data = envelope(push(client, headers, "favorite", [row]), Op.SAVED)
    assert data["ignored_columns"] == ["account_uuid", "bogus", "created_by", "id"]
    sent = db.body("ss_sync_push")
    assert sent["p_owner"] == "account_uuid"
    stored = sent["p_rows"][0]
    assert (stored["account_uuid"], stored["created_by"]) == (USER, USER)
    assert "bogus" not in stored and "id" not in stored


def test_repeated_push_takes_effect_once(client, db, signed_in):
    headers = signed_in()
    db.on("route", [{"uuid": PARENT}])
    db.on("ss_sync_push", answer((A, "unchanged", None)))
    envelope(push(client, headers, "favorite", [favorite()]), Op.ALREADY_DONE)


def test_older_write_returns_the_stored_row(client, db, signed_in):
    headers = signed_in()
    db.on("route", [{"uuid": PARENT}])
    stored = {"uuid": A, "account_uuid": USER, "target_type": "route", "route_uuid": PARENT,
              "updated_at": "2026-02-01T00:00:00+00:00", "created_by": USER, "id": 3}
    db.on("ss_sync_push", answer((A, "stale", stored)))
    result = envelope(push(client, headers, "favorite", [favorite()]),
                      Op.PARTLY_SAVED)["results"][0]
    assert result["opCode"] == "STALE_WRITE"
    assert result["row"]["updated_at"] == stored["updated_at"]
    assert "id" not in result["row"] and "created_by" not in result["row"]


def test_orphans_and_bad_rows_do_not_fail_the_batch(client, db, signed_in):
    headers = signed_in()
    db.on("route", [{"uuid": PARENT}])
    db.on("ss_sync_push", answer((A, "applied", None)))
    rows = [favorite(B, route_uuid=B), favorite(), favorite(PARENT, target_type="bus"), "junk"]
    results = envelope(push(client, headers, "favorite", rows), Op.PARTLY_SAVED)["results"]
    assert [r["opCode"] for r in results] == [
        "PARENT_MISSING", "SAVED", "INVALID_INPUT", "INVALID_INPUT"]
    assert results[0]["missing"] == ["route_uuid"]
    assert [r["uuid"] for r in db.body("ss_sync_push")["p_rows"]] == [A]


def test_all_orphans_write_nothing(client, db, signed_in):
    headers = signed_in("admin")
    row = {"uuid": A, "route_uuid": B, "stop_uuid": PARENT, "rank": 1, "updated_at": STAMP}
    data = envelope(push(client, headers, "route_stop", [row]), Op.PARTLY_SAVED)
    assert data["results"][0]["missing"] == ["route_uuid", "stop_uuid"]
    assert not db.sent("ss_sync_push")


def test_push_limit(client, signed_in):
    headers = signed_in("admin")
    for rows in ([], [favorite()] * 101):
        envelope(push(client, headers, "favorite", rows), Op.INVALID_INPUT)


@pytest.mark.parametrize("name", [n for n in TABLES if n not in PUSHABLE])
def test_server_written_tables_refuse_push(client, db, signed_in, name):
    envelope(push(client, signed_in("system_admin"), name, [{}]), Op.NOT_PUSHABLE)
    assert not db.sent("ss_sync_push")


@pytest.mark.parametrize("name", PUSHABLE)
@pytest.mark.parametrize("role", registry.ROLES)
def test_push_follows_the_registry(client, db, signed_in, name, role):
    response = push(client, signed_in(role), name, [{}])
    if role in registry.TABLES[name].write:
        envelope(response, Op.PARTLY_SAVED)  # reached validation: the empty row is invalid
    else:
        envelope(response, Op.FORBIDDEN)


def guarded_client():
    return create_app({
        "SESSION_SECRET": SECRET, "CRON_SECRET": "", "APPEAL_EMAIL": "",
        "ALLOWED_ORIGINS": set(), "LOG_LEVEL": "INFO", "WEB_PROXY_KEY": "web",
        "API_PROXY_KEY": "", "VERCEL_ENV": "production"}).test_client()


def test_staff_access_over_sync_needs_the_web_key(db, signed_in):
    headers = signed_in("admin")
    client = guarded_client()
    envelope(client.get("/api/sync/audit_log", headers=headers), Op.WEB_ONLY)
    envelope(push(client, headers, "stop", [{}]), Op.WEB_ONLY)
    envelope(client.get("/api/sync/report", headers=headers), Op.OK)
    assert params(db, "report")["account_uuid"] == f"eq.{USER}"  # contributor scope only
    web = {**headers, "X-Silver-Sentinel-Web-Proxy-Key": "web"}
    envelope(client.get("/api/sync/audit_log", headers=web), Op.OK)


@pytest.mark.parametrize("role", ["contributor", "moderator"])
def test_full_sync_is_admin_only(client, signed_in, role):
    envelope(client.get("/api/admin/sync/full", headers=signed_in(role)), Op.FORBIDDEN)


@pytest.mark.parametrize("role", registry.ADMINS)
def test_full_sync_walks_every_readable_table(client, db, signed_in, role):
    headers = signed_in(role)
    seen, cursor = [], ""
    while cursor is not None:
        data = envelope(client.get(f"/api/admin/sync/full?cursor={cursor}", headers=headers),
                        Op.OK)
        seen.append(data["table"])
        cursor = data["next_cursor"]
    assert seen == [n for n, t in registry.TABLES.items() if role in t.read]
    assert params(db, "favorite")["account_uuid"] == f"eq.{USER}"  # private even here


def test_low_confidence_and_csv_analytics(client, db, signed_in):
    envelope(client.get("/api/moderation/low-confidence", headers=signed_in("moderator")), Op.OK)
    assert params(db, "current_value")["confidence"] == "eq.low"


def test_analytics_as_csv(client, db, signed_in):
    headers = signed_in("admin")
    db.on("analytics_daily", [{"uuid": A, "day": "2026-01-01", "route_uuid": None,
                               "metric": "reports", "value": 6, "report_count": 6}])
    db.on("ss_fresh_route_share", 0.5)
    data = envelope(client.get("/api/admin/analytics?format=csv", headers=headers), Op.OK)
    assert data["csv"] == "day,route_uuid,metric,value,report_count\n2026-01-01,,reports,6,6\n"
