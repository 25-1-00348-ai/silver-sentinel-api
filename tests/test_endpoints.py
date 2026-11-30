"""One test per feature endpoint: the allowed role succeeds, the others are refused."""
import pytest
from helpers import envelope

from sentinel.codes import Op

ID = "22222222-2222-2222-2222-222222222222"
ACTION = {"action_uuid": ID}

PUBLIC = ["/api/bus-types", "/api/routes?q=ormoc", "/api/stops?q=a",
          f"/api/routes/{ID}/stops", f"/api/routes/{ID}/schedules?day_type=weekday",
          f"/api/routes/{ID}/fares", f"/api/routes/{ID}/live?stop_uuid={ID}"]

# method, path, body, a role that may, a role that may not (or None)
PRIVATE = [
    ("GET", "/api/me", None, "contributor", None),
    ("PATCH", "/api/me", {"locale": "ceb"}, "contributor", None),
    ("POST", "/api/me/consent", {"privacy_notice_version": "2"}, "contributor", None),
    ("POST", "/api/me/deletion", None, "contributor", None),
    ("GET", "/api/me/favorites", None, "contributor", None),
    ("POST", f"/api/reports/{ID}/responses", {"kind": "flag"}, "contributor", None),
    ("GET", "/api/moderation/queue", None, "moderator", "contributor"),
    ("POST", f"/api/moderation/queue/{ID}/decision", {**ACTION, "decision": "hide"},
     "moderator", "contributor"),
    ("GET", "/api/moderation/contributors?status=suspended", None, "moderator", "contributor"),
    ("GET", "/api/moderation/low-confidence", None, "moderator", "contributor"),
    ("POST", f"/api/moderation/contributors/{ID}/suspend", {**ACTION, "reason": "Spam"},
     "moderator", "contributor"),
    ("POST", f"/api/moderation/contributors/{ID}/reinstate", ACTION, "moderator", "contributor"),
    ("GET", "/api/moderation/audit-log", None, "moderator", "contributor"),
    ("GET", "/api/admin/analytics", None, "admin", "moderator"),
    ("POST", f"/api/admin/reports/{ID}/confirm-fare", ACTION, "admin", "moderator"),
    *[("GET", f"/api/admin/{slug}", None, "admin", "moderator")
      for slug in ("bus-types", "routes", "stops", "route-stops", "schedules", "fares")],
    ("GET", "/api/admin/settings", None, "system_admin", "admin"),
]


@pytest.mark.parametrize("path", PUBLIC)
def test_guests_can_browse(client, db, path):
    db.on("route", [{"uuid": ID}])
    envelope(client.get(path), Op.OK)


@pytest.mark.parametrize("method,path,body,allowed,refused", PRIVATE)
def test_endpoint_access(client, db, signed_in, method, path, body, allowed, refused):
    envelope(client.open(path, method=method, json=body), Op.UNAUTHENTICATED)
    if refused:
        envelope(client.open(path, method=method, json=body, headers=signed_in(refused)),
                 Op.FORBIDDEN)
        db.answers.clear()
    response = client.open(path, method=method, json=body, headers=signed_in(allowed))
    assert response.status_code == 200, response.get_json()
    assert set(response.get_json()) == {"data", "feedback"}
