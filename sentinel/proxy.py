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


def install(app, settings):
    web_key = settings.get("WEB_PROXY_KEY", "")
    api_key = settings.get("API_PROXY_KEY", "")
    on_vercel = bool(settings.get("VERCEL_ENV"))

    @app.before_request
    def guard():
        rule = request.url_rule  # the matched route, not the raw path
        if rule is None or not rule.rule.startswith(WEB_ONLY_PREFIXES):
            return None
        if not web_key:
            return reply(op=Op.WEB_ONLY) if on_vercel else None
        sent = request.headers.get(WEB_KEY_HEADER, "")
        if not hmac.compare_digest(sent.encode(), web_key.encode()):
            return reply(op=Op.WEB_ONLY)
        return None

    @app.after_request
    def identify(response):
        if api_key:
            response.headers[API_KEY_HEADER] = api_key
        return response
