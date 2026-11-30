from conftest import USER, api_error
from helpers import envelope

from sentinel import reports
from sentinel.codes import Op

R = "22222222-2222-2222-2222-222222222222"
ROUTE = "33333333-3333-3333-3333-333333333333"
STOP = "44444444-4444-4444-4444-444444444444"
BUS = "55555555-5555-5555-5555-555555555555"
BODY = {"uuid": R, "type": "occupancy", "route_uuid": ROUTE, "stop_uuid": STOP,
        "bus_type_uuid": BUS, "occupancy_level": "full",
        "location": {"latitude": 11.125, "longitude": 124.625, "accuracy_m": 10}}


def route_is_valid(db):
    db.on("route", [{"uuid": ROUTE}])
    db.on("bus_type", [{"uuid": BUS}])
    db.on("route_stop", [{"stop_uuid": STOP, "rank": 1}])
    db.on("stop", [{"uuid": STOP, "latitude": 11.125, "longitude": 124.625}])


def post(client, headers, **changes):
    return client.post("/api/reports", json={**BODY, **changes}, headers=headers)


def test_report_is_saved_without_coordinates(client, db, signed_in):
    headers = signed_in()
    route_is_valid(db)
    envelope(post(client, headers), Op.SAVED)
    assert len(db.sent("ss_submit_report")) == 1
    for request in db.requests:
        sent = str(request.url) + request.content.decode()
        assert "11.125" not in sent and "124.625" not in sent


def test_repeated_report_takes_effect_once(client, db, signed_in):
    headers = signed_in()
    db.on("report", [{**reports.parse(BODY), "account_uuid": USER}])
    envelope(post(client, headers, queued_seconds=9999), Op.ALREADY_DONE)
    assert not db.sent("ss_submit_report")
    envelope(post(client, headers, occupancy_level="seats_available"), Op.CONFLICT)


def test_database_limits_reach_the_client(client, db, signed_in):
    headers = signed_in()
    route_is_valid(db)
    for op in (Op.RATE_LIMITED, Op.DAILY_LIMIT):
        db.on("ss_submit_report", api_error("P0001", op.code))
        envelope(post(client, headers), op)
    assert len(db.sent("ss_submit_report")) == 2  # a write is never retried


def test_location_and_queue_rules(client, db, signed_in):
    headers = signed_in()
    route_is_valid(db)
    far = {"latitude": 11.135, "longitude": 124.625, "accuracy_m": 10}
    envelope(post(client, headers, location=far), Op.TOO_FAR)
    vague = {**BODY["location"], "accuracy_m": 80}
    envelope(post(client, headers, location=vague), Op.LOCATION_INACCURATE)
    envelope(post(client, headers, queued_seconds=301), Op.REPORT_STALE)
    assert not db.sent("ss_submit_report")
    assert envelope(post(client, headers, location=None), Op.SAVED)["location_verified"] is False


def test_consent_is_required(client, signed_in):
    envelope(post(client, signed_in(consented_at=None)), Op.CONSENT_REQUIRED)


def test_repeated_confirmation(client, db, signed_in):
    headers = signed_in()
    db.on("ss_respond", {"result": "ALREADY_DONE"})
    response = client.post(f"/api/reports/{R}/responses", json={"kind": "confirm"},
                           headers=headers)
    envelope(response, Op.ALREADY_DONE)


def test_replayed_favorite_takes_effect_once(client, db, signed_in):
    headers = signed_in()
    db.on("route", [{"uuid": ROUTE}])
    db.on("favorite", api_error("23505", status=409), method="POST")
    db.on("favorite", [{"uuid": R}], method="GET")
    body = {"uuid": R, "target_type": "route", "target_uuid": ROUTE}
    response = client.post("/api/me/favorites", json=body, headers=headers)
    envelope(response, Op.ALREADY_DONE)
    assert len(db.sent("favorite", "POST")) == 1


def test_removing_twice_is_already_done(client, signed_in):
    headers = signed_in()
    envelope(client.delete(f"/api/me/favorites/{R}", headers=headers), Op.ALREADY_DONE)


def stop_row(**changes):
    return {"uuid": STOP, "name": "Ormoc Terminal", "latitude": 11.0, "longitude": 124.6,
            "updated_at": "2026-01-01T00:00:00Z", **changes}


def test_admin_batch_is_one_call_stamped_by_the_server(client, db, signed_in):
    headers = signed_in("admin")
    db.on("ss_admin_write", {"written": 0})  # what the database answers for a replay
    body = {"items": [stop_row(created_by="someone-else"), stop_row(uuid=R)]}
    envelope(client.post("/api/admin/stops", json=body, headers=headers), Op.ALREADY_DONE)
    assert len(db.sent("ss_admin_write")) == 1
    sent = db.body("ss_admin_write")
    assert sent["p_table"] == "stop"
    assert {row["created_by"] for row in sent["p_rows"]} == {USER}


def test_admin_accepts_csv(client, db, signed_in):
    headers = signed_in("admin")
    db.on("ss_admin_write", {"written": 1})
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


def test_suspension_passes_the_action_uuid(client, db, signed_in):
    headers = signed_in("moderator")
    response = client.post(f"/api/moderation/contributors/{R}/suspend",
                           json={"action_uuid": STOP, "reason": "Spam"}, headers=headers)
    envelope(response, Op.SAVED)
    sent = db.body("ss_set_status")
    assert (sent["p_action_uuid"], sent["p_status"]) == (STOP, "suspended")
