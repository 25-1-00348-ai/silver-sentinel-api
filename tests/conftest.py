"""The database is mocked: each test scripts what queries return."""
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from app import create_app
from sentinel import auth

USER = "11111111-1111-1111-1111-111111111111"
SECRET = "test-secret"
ORIGIN = "https://web.example"


class FakeDb:
    """Matches SQL by substring. The first matching rule wins.

    Defaults: all() -> [], one() -> None, run() -> 1.
    """

    def __init__(self):
        self.rules = []
        self.calls = []

    def on(self, fragment, result):
        self.rules.append((fragment, result))

    def _answer(self, sql, params, default):
        self.calls.append((sql, list(params)))
        for fragment, result in self.rules:
            if fragment in sql:
                if isinstance(result, Exception):
                    raise result
                return result
        return default

    def all(self, sql, params=()):
        return self._answer(sql, params, [])

    def one(self, sql, params=()):
        return self._answer(sql, params, None)

    def run(self, sql, params=()):
        return self._answer(sql, params, 1)

    def ran(self, fragment):
        return [call for call in self.calls if fragment in call[0]]

    @contextmanager
    def transaction(self):
        yield self


def account(role="contributor", **changes):
    return {"uuid": USER, "role": role, "status": "active", "suspension_reason": None,
            "trust_weight": 1, "locale": "en", "consented_at": datetime.now(timezone.utc),
            "privacy_notice_version": "1", "deletion_requested_at": None,
            "display_name": "Rider", **changes}


@pytest.fixture
def db():
    return FakeDb()


@pytest.fixture
def client(db):
    settings = {"DATABASE_URL": "", "SESSION_SECRET": SECRET, "CRON_SECRET": "cron",
                "APPEAL_EMAIL": "appeal@example.org", "ALLOWED_ORIGINS": {ORIGIN},
                "LOG_LEVEL": "INFO"}
    return create_app(settings, db).test_client()


@pytest.fixture
def signed_in(db):
    def sign_in(role="contributor", **changes):
        # Matches only the session lookup, not other reads of the account table.
        db.on("deletion_requested_at, display_name", account(role, **changes))
        return {"Authorization": "Bearer " + auth.issue(USER, SECRET)}
    return sign_in
