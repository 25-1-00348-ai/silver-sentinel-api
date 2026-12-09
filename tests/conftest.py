"""The database is mocked at the network: real query builders and the real gated
transport run against a fake Supabase that each test scripts.
"""
import json

import httpx
import pytest
from postgrest import SyncPostgrestClient

import supabase_client
from app import create_app
from sentinel import auth

USER = "11111111-1111-1111-1111-111111111111"
SECRET = "test-secret"
ORIGIN = "https://web.example"


class FakeSupabase(httpx.BaseTransport):
    """Answers by table or function name. Default: no rows; functions say SAVED."""

    def __init__(self):
        self.answers = {}
        self.requests = []

    def on(self, name, answer, method=None):
        """answer: JSON data, an httpx.Response factory, or an exception to raise."""
        self.answers[(method, name)] = answer

    def handle_request(self, request):
        self.requests.append(request)
        name = request.url.path.rsplit("/", 1)[-1]
        default = {"result": "SAVED"} if "/rpc/" in request.url.path else []
        answer = self.answers.get((request.method, name),
                                  self.answers.get((None, name), default))
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return answer()
        return httpx.Response(200, json=answer)

    def sent(self, name, method=None):
        return [r for r in self.requests if r.url.path.rsplit("/", 1)[-1] == name
                and method in (None, r.method)]

    def body(self, name, method="POST"):
        return json.loads(self.sent(name, method)[-1].content)


def api_error(code, message="error", status=400):
    return lambda: httpx.Response(
        status, json={"code": code, "message": message, "details": None, "hint": None})


def account(role="contributor", **changes):
    return {"uuid": USER, "role": role, "status": "active", "suspension_reason": None,
            "trust_weight": 1, "locale": "en", "consented_at": "2026-01-01T00:00:00+00:00",
            "privacy_notice_version": "1", "deletion_requested_at": None,
            "display_name": "Rider", **changes}


def make_client(verify_google=None, **changes):
    settings = {"SESSION_SECRET": SECRET, "CRON_SECRET": "cron",
                "APPEAL_EMAIL": "appeal@example.org", "ALLOWED_ORIGINS": {ORIGIN},
                "LOG_LEVEL": "INFO", "GOOGLE_CLIENT_ID": ["web-client-id"], **changes}
    options = {"verify_google": verify_google} if verify_google else {}
    return create_app(settings, **options).test_client()


@pytest.fixture
def db(monkeypatch):
    fake = FakeSupabase()
    postgrest = SyncPostgrestClient(
        "https://project.example/rest/v1", retry_enabled=False,
        http_client=httpx.Client(transport=supabase_client.GatedTransport(inner=fake)))
    monkeypatch.setattr(supabase_client, "get_supabase",
                        lambda require_server_key=False: postgrest)
    return fake


@pytest.fixture
def client(db):
    return make_client()


@pytest.fixture
def signed_in(db):
    def sign_in(role="contributor", **changes):
        db.on("account", [account(role, **changes)], method="GET")
        return {"Authorization": "Bearer " + auth.issue(USER, SECRET)}
    return sign_in
