"""The connection module and /api/health. No network and no real Supabase."""
import base64
import json
import sys
import threading
import time
import types

import httpx
import pytest
from conftest import FakeSupabase, make_client
from helpers import envelope
from postgrest import SyncPostgrestClient

import supabase_client
from sentinel.codes import Op
from supabase_client import GatedTransport, SupabaseConfigError, get_supabase

URL = "https://project.example"


def jwt(role):
    claims = base64.urlsafe_b64encode(json.dumps({"role": role}).encode()).decode().rstrip("=")
    return f"header.{claims}.signature"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Ignore any developer .env and start with an empty client cache."""
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setattr(supabase_client, "_clients", {})
    supabase_client._deadline.set(None)


@pytest.fixture
def library(monkeypatch):
    """Stand in for the supabase package, wired to a fake network."""
    fake = FakeSupabase()
    created = []

    def create_client(url, key, options):
        created.append((url, key, options))
        transport = options.httpx_client._transport
        transport.inner = fake
        return SyncPostgrestClient(f"{url}/rest/v1", http_client=options.httpx_client,
                                   retry_enabled=options.postgrest_client_retry)

    module = types.SimpleNamespace(
        create_client=create_client,
        ClientOptions=lambda **options: types.SimpleNamespace(**options))
    monkeypatch.setitem(sys.modules, "supabase", module)
    return types.SimpleNamespace(fake=fake, created=created)


def configure(monkeypatch, key="sb_secret_test"):
    monkeypatch.setenv("SUPABASE_URL", URL)
    monkeypatch.setenv("SUPABASE_KEY", key)


@pytest.mark.parametrize("missing", ["SUPABASE_URL", "SUPABASE_KEY"])
def test_missing_variable(monkeypatch, library, missing):
    configure(monkeypatch)
    monkeypatch.delenv(missing)
    with pytest.raises(SupabaseConfigError, match=f"{missing} is not set"):
        get_supabase()
    envelope(make_client().get("/api/health"), Op.UNAVAILABLE)
    assert not library.created


@pytest.mark.parametrize("key", ["sb_publishable_abc", jwt("anon"), jwt("authenticated"), "junk"])
def test_refused_key(monkeypatch, library, key):
    configure(monkeypatch, key)
    with pytest.raises(SupabaseConfigError) as error:
        get_supabase(require_server_key=True)
    assert key not in str(error.value)
    response = make_client().get("/api/health")
    envelope(response, Op.UNAVAILABLE)
    assert key not in response.get_data(as_text=True)
    assert not library.created


@pytest.mark.parametrize("key", ["sb_secret_abc", jwt("service_role")])
def test_working_connection(monkeypatch, library, key):
    configure(monkeypatch, key)
    library.fake.on("schema_version", [{"version": "v1.0.1"}])
    client = make_client()
    for _ in range(2):
        data = envelope(client.get("/api/health"), Op.OK)
        assert data == {"status": "ok", "database": "ok"}
    assert len(library.created) == 1  # cached per URL and key
    assert library.created[0][2].postgrest_client_retry is False
    query = library.fake.sent("schema_version")[0]
    assert query.method == "GET" and query.url.params["limit"] == "1"


def test_one_client_per_url_and_key(monkeypatch, library):
    configure(monkeypatch)
    first = get_supabase()
    assert get_supabase() is first
    configure(monkeypatch, "sb_secret_other")
    assert get_supabase() is not first


def test_default_transport_is_http_1_1():
    pool = GatedTransport().inner._pool
    assert (pool._http1, pool._http2) == (True, False)


class Flaky(httpx.BaseTransport):
    def __init__(self, failures):
        self.failures, self.calls = failures, 0

    def handle_request(self, request):
        self.calls += 1
        if self.calls <= self.failures:
            raise httpx.RemoteProtocolError("dropped", request=request)
        return httpx.Response(200, json=[])


@pytest.mark.parametrize("method,failures,calls,succeeds", [
    ("GET", 1, 2, True), ("GET", 2, 2, False), ("POST", 1, 1, False),
    ("PATCH", 1, 1, False), ("DELETE", 1, 1, False)])
def test_only_a_dropped_read_is_retried_once(method, failures, calls, succeeds):
    inner = Flaky(failures)
    with httpx.Client(transport=GatedTransport(inner=inner)) as client:
        if succeeds:
            assert client.request(method, URL).status_code == 200
        else:
            with pytest.raises(httpx.RemoteProtocolError):
                client.request(method, URL)
    assert inner.calls == calls


def test_no_more_than_six_requests_at_once():
    running, peak, guard = [0], [0], threading.Lock()

    def slow(request):
        with guard:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.05)
        with guard:
            running[0] -= 1
        return httpx.Response(200)

    # Two transports share the one gate.
    clients = [httpx.Client(transport=GatedTransport(inner=httpx.MockTransport(slow)))
               for _ in range(2)]
    threads = [threading.Thread(target=clients[i % 2].get, args=(URL,)) for i in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert peak[0] == 6
