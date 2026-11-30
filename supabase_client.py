"""The only way this back-end reaches Supabase.

get_supabase() returns a cached client. Its HTTP traffic goes through one
transport that speaks HTTP/1.1, lets 6 requests run at a time, retries a
dropped read once (never a write) and keeps a request inside its time budget.
"""
import base64
import json
import os
import threading
import time
from contextvars import ContextVar

import httpx
from dotenv import load_dotenv

load_dotenv()  # local development; real environment variables win

MAX_IN_FLIGHT = 6
BUDGET_S = 8.0  # all database work of one API request, under Vercel's 10 s
CALL_TIMEOUT_S = 4.0
READ_METHODS = ("GET", "HEAD")

_gate = threading.BoundedSemaphore(MAX_IN_FLIGHT)
_deadline = ContextVar("deadline", default=None)
_clients = {}
_lock = threading.Lock()


class SupabaseConfigError(Exception):
    """Configuration problem. The message is plain and never contains a value."""


def start_budget():
    """Call at the start of each API request."""
    _deadline.set(time.monotonic() + BUDGET_S)


def _remaining(request):
    deadline = _deadline.get()
    left = CALL_TIMEOUT_S if deadline is None else min(CALL_TIMEOUT_S,
                                                       deadline - time.monotonic())
    if left <= 0:
        raise httpx.PoolTimeout("Request time budget used up", request=request)
    return left


class GatedTransport(httpx.BaseTransport):
    def __init__(self, inner=None):
        self.inner = inner or httpx.HTTPTransport(http1=True, http2=False)

    def handle_request(self, request):
        if not _gate.acquire(timeout=_remaining(request)):
            raise httpx.PoolTimeout("Too many database requests at once", request=request)
        try:
            try:
                return self._send(request)
            except (httpx.NetworkError, httpx.RemoteProtocolError):
                if request.method not in READ_METHODS:
                    raise  # a write may already have happened
                return self._send(request)
        finally:
            _gate.release()

    def _send(self, request):
        left = _remaining(request)
        request.extensions["timeout"] = dict.fromkeys(("connect", "read", "write", "pool"), left)
        response = self.inner.handle_request(request)
        try:
            response.read()  # finish inside the gate, so a drop mid-body is seen here
        except Exception:
            response.close()
            raise
        return response

    def close(self):
        self.inner.close()


def _is_server_key(key):
    """True for a secret key (sb_secret_...) or a legacy service_role JWT."""
    if key.startswith("sb_secret_"):
        return True
    try:
        payload = key.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return claims.get("role") == "service_role"
    except (IndexError, ValueError, AttributeError):
        return False


def get_supabase(require_server_key=False):
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = os.environ.get("SUPABASE_KEY", "").strip()
    for name, value in (("SUPABASE_URL", url), ("SUPABASE_KEY", key)):
        if not value:
            raise SupabaseConfigError(f"{name} is not set.")
    if require_server_key and not _is_server_key(key):
        raise SupabaseConfigError("SUPABASE_KEY must be the secret or service_role key.")
    with _lock:
        if (url, key) not in _clients:
            # Imported here so a broken install is reported like any other outage.
            from supabase import ClientOptions, create_client

            options = ClientOptions(
                httpx_client=httpx.Client(transport=GatedTransport(), follow_redirects=True),
                postgrest_client_retry=False,  # retries happen only in the transport
                auto_refresh_token=False,
                persist_session=False,
            )
            _clients[(url, key)] = create_client(url, key, options=options)
        return _clients[(url, key)]
