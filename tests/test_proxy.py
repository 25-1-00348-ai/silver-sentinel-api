"""The web-only guard: missing, wrong and right key."""
import pytest
from conftest import SECRET, USER, account
from helpers import envelope

from app import create_app
from sentinel import auth
from sentinel.codes import Op

WEB, API = "web-key", "api-key"
GUARDED = "/api/moderation/queue"


def make(web=WEB, api=API, vercel="production"):
    return create_app({
        "SESSION_SECRET": SECRET, "CRON_SECRET": "", "APPEAL_EMAIL": "",
        "ALLOWED_ORIGINS": set(), "LOG_LEVEL": "INFO", "WEB_PROXY_KEY": web,
        "API_PROXY_KEY": api, "VERCEL_ENV": vercel}).test_client()


def headers(web_key=None):
    sent = {"Authorization": "Bearer " + auth.issue(USER, SECRET)}
    if web_key is not None:
        sent["X-Silver-Sentinel-Web-Proxy-Key"] = web_key
    return sent


@pytest.mark.parametrize("path", [GUARDED, "/api/moderation/audit-log", "/api/admin/stops",
                                  "/api/admin/analytics", "/api/moderation/queue/"])
@pytest.mark.parametrize("key", [None, "", "wrong", "web-key-and-more"])
def test_missing_or_wrong_key_is_refused_before_the_database(db, path, key):
    response = make().get(path, headers=headers(key))
    envelope(response, Op.WEB_ONLY)
    assert response.status_code == 403
    assert db.requests == []


def test_right_key_reaches_the_route(db):
    db.on("account", [account("moderator")], method="GET")
    response = make().get(GUARDED, headers=headers(WEB))
    envelope(response, Op.OK)
    assert response.headers["X-Silver-Sentinel-Api-Proxy-Key"] == API


def test_right_key_does_not_replace_sign_in(db):
    response = make().get(GUARDED, headers={"X-Silver-Sentinel-Web-Proxy-Key": WEB})
    envelope(response, Op.UNAUTHENTICATED)


def test_other_routes_need_no_web_key_and_every_response_has_the_api_key(db):
    client = make()
    for path in ("/api/health", "/api/stops", "/nope", GUARDED):
        assert client.get(path).headers["X-Silver-Sentinel-Api-Proxy-Key"] == API
    envelope(client.get("/api/stops"), Op.OK)


def test_unset_key_is_closed_on_vercel_and_open_locally(db):
    db.on("account", [account("moderator")], method="GET")
    envelope(make(web="").get(GUARDED, headers=headers("anything")), Op.WEB_ONLY)
    response = make(web="", api="", vercel="").get(GUARDED, headers=headers())
    envelope(response, Op.OK)
    assert "X-Silver-Sentinel-Api-Proxy-Key" not in response.headers
