"""Sign in with Google: find or create the account, then issue a session token."""
import time
import uuid as uuidlib
from datetime import datetime, timezone

from postgrest.exceptions import APIError

from . import auth
from . import validate as v
from .account import PROFILE, profile
from .codes import Op
from .db import first, live_table, now, rows, table
from .google_token import Unavailable
from .http import ApiError

COLUMNS = ",".join(PROFILE)


def _find(sub):
    return first(live_table("account", COLUMNS).eq("google_sub", sub))


def _create(identity):
    """Return (account, created). created is False if another request made it first."""
    account_uuid = str(uuidlib.uuid4())
    stamp = now()
    try:
        created = rows(table("account").insert({
            "uuid": account_uuid, "google_sub": identity["sub"], "email": identity["email"],
            "display_name": identity["name"], "created_by": account_uuid,
            "created_at": stamp, "updated_at": stamp}))
        return created[0], True
    except APIError as error:
        if error.code != "23505":  # unique violation
            raise
    # Two first sign-ins at once: the other one won, so use its account. If there is none,
    # the email belongs to a different Google account.
    existing = _find(identity["sub"])
    if not existing:
        raise ApiError(Op.CONFLICT) from None
    return existing, False


def google(data, settings, verify):
    """POST /api/auth/google. Returns (data, op). `verify` is google_token.verify."""
    id_token = v.text(data.get("id_token"), "id_token", 4096)
    if not settings["GOOGLE_CLIENT_ID"] or not settings["SESSION_SECRET"]:
        raise ApiError(Op.UNAVAILABLE)  # not configured: a token would be useless
    try:
        identity = verify(id_token, settings["GOOGLE_CLIENT_ID"])
    except Unavailable:
        raise ApiError(Op.UNAVAILABLE) from None
    except ValueError:
        raise ApiError(Op.UNAUTHENTICATED) from None  # nothing about the token is logged

    account = _find(identity["sub"])
    created = False
    if not account:
        account, created = _create(identity)
    # A suspended or deleting account still gets a token, so the app can show its message.
    token = auth.issue(account["uuid"], settings["SESSION_SECRET"])
    expires = datetime.fromtimestamp(int(time.time()) + auth.TTL_S, timezone.utc)
    return {"token": token, "expires_at": expires.isoformat(),
            "new_account": created, "profile": profile(account, settings)}, Op.OK
