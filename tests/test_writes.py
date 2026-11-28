from datetime import datetime, timezone
from decimal import Decimal

from conftest import USER
from helpers import envelope

from sentinel import quality, reports
from sentinel.codes import Op

R = "22222222-2222-2222-2222-222222222222"
ROUTE = "33333333-3333-3333-3333-333333333333"
STOP = "44444444-4444-4444-4444-444444444444"
BUS = "55555555-5555-5555-5555-555555555555"
BODY = {"uuid": R, "type": "occupancy", "route_uuid": ROUTE, "stop_uuid": STOP,
        "bus_type_uuid": BUS, "occupancy_level": "full",
        "location": {"latitude": 11.0, "longitude": 124.6, "accuracy_m": 10}}


def route_is_valid(db, recent=0, day=0):
    db.on("FROM public.route r, public.bus_type b", {"ok": 1})
    db.on("FROM public.route_stop rs",
          [{"uuid": STOP, "latitude": 11.0, "longitude": 124.6, "rank": 1}])
    db.on("count(*) AS day", {"day": day, "recent": recent})


def post(client, headers, **changes):
    return client.post("/api/reports", json={**BODY, **changes}, headers=headers)


def test_report_is_saved_without_coordinates(client, db, signed_in):
    headers = signed_in()
    route_is_valid(db)
    envelope(post(client, headers), Op.SAVED)
    assert len(db.ran("INSERT INTO public.report (")) == 1
    stored = [value for _, params in db.calls for value in params]
    assert 11.0 not in stored and 124.6 not in stored


def test_repeated_report_takes_effect_once(client, db, signed_in):
    headers = signed_in()
    db.on("SELECT account_uuid, type", {**reports.parse(BODY), "account_uuid": USER})
    envelope(post(client, headers, queued_seconds=9999), Op.ALREADY_DONE)
    assert not db.ran("INSERT")
    envelope(post(client, headers, occupancy_level="seats_available"), Op.CONFLICT)


def test_recent_report_is_rate_limited(client, db, signed_in):
    headers = signed_in()
    route_is_valid(db, recent=1)
    envelope(post(client, headers), Op.RATE_LIMITED)
    assert not db.ran("INSERT")


def test_daily_limit_and_stale_queue(client, db, signed_in):
    headers = signed_in()
    route_is_valid(db, day=30)
    envelope(post(client, headers), Op.DAILY_LIMIT)
    envelope(post(client, headers, queued_seconds=301), Op.REPORT_STALE)
    assert not db.ran("INSERT")


def test_location_rules(client, db, signed_in):
    headers = signed_in()
    route_is_valid(db)
    far = {"latitude": 11.01, "longitude": 124.6, "accuracy_m": 10}
    envelope(post(client, headers, location=far), Op.TOO_FAR)
    vague = {**BODY["location"], "accuracy_m": 80}
    envelope(post(client, headers, location=vague), Op.LOCATION_INACCURATE)
    assert envelope(post(client, headers, location=None), Op.SAVED)["location_verified"] is False


def test_consent_is_required(client, signed_in):
    envelope(post(client, signed_in(consented_at=None)), Op.CONSENT_REQUIRED)


def test_repeated_confirmation_takes_effect_once(client, db, signed_in):
    headers = signed_in()
    db.on("SELECT * FROM public.report WHERE", {"uuid": R, "status": "published"})
    db.on("SELECT kind FROM public.report_response", [{"kind": "confirm"}])
    response = client.post(f"/api/reports/{R}/responses", json={"kind": "confirm"},
                           headers=headers)
    envelope(response, Op.ALREADY_DONE)
    assert not db.ran("INSERT")


def stop_row(**changes):
    return {"uuid": STOP, "name": "Ormoc Terminal", "latitude": 11.0, "longitude": 124.6,
            "updated_at": "2026-01-01T00:00:00Z", **changes}


def test_admin_batch_is_one_statement_and_replay_writes_nothing(client, db, signed_in):
    headers = signed_in("admin")
    body = {"items": [stop_row(created_by="someone-else"), stop_row(uuid=R)]}
    # The mocked upsert returns no rows, as Postgres does for a replay.
    envelope(client.post("/api/admin/stops", json=body, headers=headers), Op.ALREADY_DONE)
    inserts = db.ran("INSERT INTO public.stop")
    assert len(inserts) == 1
    assert "someone-else" not in inserts[0][1] and USER in inserts[0][1]
    assert not db.ran("INSERT INTO public.audit_log")


def test_admin_accepts_csv(client, db, signed_in):
    headers = signed_in("admin")
    db.on("INSERT INTO public.stop", [{"uuid": STOP}])
    row = stop_row()
    content = ",".join(row) + "\n" + ",".join(str(value) for value in row.values()) + "\n"
    response = client.post("/api/admin/stops", data=content, content_type="text/csv",
                           headers=headers)
    assert envelope(response, Op.SAVED) == {"received": 1, "written": 1}


def test_admin_batch_limits(client, signed_in):
    headers = signed_in("admin")
    for items in ([], [stop_row()] * 201, [stop_row(), stop_row()]):
        response = client.post("/api/admin/stops", json={"items": items}, headers=headers)
        envelope(response, Op.INVALID_INPUT)
    envelope(client.get("/api/admin/settings", headers=headers), Op.FORBIDDEN)


def test_replayed_suspension_changes_nothing(client, db, signed_in):
    headers = signed_in("moderator")
    db.on("SELECT role, status FROM public.account", {"role": "contributor", "status": "active"})
    db.on("INSERT INTO public.audit_log", 0)
    db.on("FROM public.audit_log",
          {"actor_uuid": USER, "action": "account.suspend", "entity_uuid": R})
    response = client.post(f"/api/moderation/contributors/{R}/suspend",
                           json={"action_uuid": STOP, "reason": "Spam"}, headers=headers)
    envelope(response, Op.ALREADY_DONE)
    assert not db.ran("UPDATE public.account")


def vote(rider, value, minute, weight=1):
    return {"rider": rider, "value": value, "weight": weight, "report_uuid": rider,
            "bus_type_uuid": BUS, "at": datetime(2026, 1, 1, 0, minute, tzinfo=timezone.utc)}


def test_confidence_rules():
    one = quality.decide([vote("a", "full", 1), vote("a", "full", 2)])
    assert (one["score"], one["confidence"]) == (1, "low")
    assert quality.decide([vote("a", "full", 1), vote("b", "full", 2)])["confidence"] == "medium"
    tie = quality.decide([vote("a", "full", 1), vote("b", "seats_available", 2)])
    assert (tie["value"], tie["confidence"]) == ("seats_available", "low")
    assert quality.decide([vote("a", "full", 1, weight=0)]) is None
    assert quality.decide([vote("a", Decimal("50.00"), 1, weight=3)])["confidence"] == "high"
