"""Bearer sessions.

A token is a signed (account uuid, expiry). POST /api/auth/google (sentinel/signin.py) issues
them after checking a Google ID token; developers can also mint one with
`python -m sentinel.auth <account_uuid>`. Role and status are read from the database on every
request. Without SESSION_SECRET every token is rejected. There is no refresh or revocation of
one token: it lasts TTL_S, and the client signs in with Google again.
"""
import base64
import hashlib
import hmac
import os
import sys
import time

from .codes import Op
from .db import first, live_table
from .http import ApiError

TTL_S = 12 * 3600
CONTRIBUTORS = ("contributor", "moderator", "admin", "system_admin")
MODERATORS = ("moderator", "admin", "system_admin")
ADMINS = ("admin", "system_admin")


def _sign(payload, secret):
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def issue(account_uuid, secret, ttl=TTL_S):
    payload = f"{account_uuid}:{int(time.time()) + ttl}"
    encoded = base64.urlsafe_b64encode(payload.encode()).decode()
    return f"{encoded}.{_sign(payload, secret)}"


def read_token(header, secret):
    scheme, _, token = (header or "").partition(" ")
    if not secret or scheme.lower() != "bearer":
        raise ApiError(Op.UNAUTHENTICATED)
    try:
        encoded, signature = token.strip().split(".")
        payload = base64.urlsafe_b64decode(encoded.encode()).decode()
        account_uuid, expires = payload.split(":")
        valid = hmac.compare_digest(signature.encode(), _sign(payload, secret).encode())
        if not valid or int(expires) < time.time():
            raise ApiError(Op.UNAUTHENTICATED)
    except ValueError:
        raise ApiError(Op.UNAUTHENTICATED) from None
    return account_uuid


def session(header, settings, roles=CONTRIBUTORS, active=True):
    """Return the signed-in account. active=False admits suspended/deleting users."""
    account_uuid = read_token(header, settings["SESSION_SECRET"])
    account = first(live_table(
        "account", "uuid,role,status,suspension_reason,trust_weight,locale,consented_at,"
        "privacy_notice_version,deletion_requested_at,display_name").eq("uuid", account_uuid))
    if not account:
        raise ApiError(Op.UNAUTHENTICATED)
    if active:
        if account["status"] == "suspended":
            raise ApiError(Op.SUSPENDED, {"reason": account["suspension_reason"],
                                          "appeal_email": settings["APPEAL_EMAIL"] or None})
        if account["deletion_requested_at"]:
            raise ApiError(Op.DELETION_PENDING)
    if account["role"] not in roles:
        raise ApiError(Op.FORBIDDEN)
    return account


if __name__ == "__main__":
    secret = os.environ.get("SESSION_SECRET")
    if not secret or len(sys.argv) != 2:
        sys.exit("Usage: SESSION_SECRET=... python -m sentinel.auth <account_uuid>")
    print(issue(sys.argv[1], secret))
