"""Web-only routes: only the web front-end's server proxy may call them.

The proxy proves itself with X-Silver-Sentinel-Web-Proxy-Key. Every response
carries X-Silver-Sentinel-Api-Proxy-Key so the proxy can check who answered.
An unset key closes the guard on Vercel and leaves it open locally.
"""
import hmac

from flask import request

from .codes import Op
from .http import reply

WEB_KEY_HEADER = "X-Silver-Sentinel-Web-Proxy-Key"
API_KEY_HEADER = "X-Silver-Sentinel-Api-Proxy-Key"
WEB_ONLY_PREFIXES = ("/api/moderation/", "/api/admin/")


def is_web(settings):
    """Whether this request may use web-only access."""
    web_key = settings.get("WEB_PROXY_KEY", "")
    if not web_key:
        return not settings.get("VERCEL_ENV")  # closed on Vercel, open locally
    sent = request.headers.get(WEB_KEY_HEADER, "")
    return hmac.compare_digest(sent.encode(), web_key.encode())


def install(app, settings):
    api_key = settings.get("API_PROXY_KEY", "")

    @app.before_request
    def guard():
        rule = request.url_rule  # the matched route, not the raw path
        if rule is None or not rule.rule.startswith(WEB_ONLY_PREFIXES):
            return None
        return None if is_web(settings) else reply(op=Op.WEB_ONLY)

    @app.after_request
    def identify(response):
        if api_key:
            response.headers[API_KEY_HEADER] = api_key
        return response
