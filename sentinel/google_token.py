"""Checking a Google ID token. The token is never stored or logged."""
import time

ISSUERS = ("accounts.google.com", "https://accounts.google.com")
# Google's own expiry (one hour) bounds how long a token is accepted. There is no shorter age
# limit: Google Play services hands the app the same cached token for up to an hour.
SKEW_S = 60          # how far ahead of this server's clock Google's may be
FETCH_TIMEOUT_S = 4  # Google's keys must arrive well inside the 10 s request budget


class Unavailable(Exception):
    """Google's signing keys could not be fetched."""


def check(claims, audiences, now=None):
    """Return {sub, email, name} or raise ValueError. The signature is checked by verify()."""
    now = time.time() if now is None else now
    if claims.get("iss") not in ISSUERS:
        raise ValueError("issuer")
    audience = claims.get("aud")
    if not set(audience if isinstance(audience, list) else [audience]) & set(audiences):
        raise ValueError("audience")
    issued = claims.get("iat")
    if isinstance(issued, bool) or not isinstance(issued, (int, float)):
        raise ValueError("issued time")
    if now - issued < -SKEW_S:
        raise ValueError("issued in the future")
    expires = claims.get("exp")
    if isinstance(expires, bool) or not isinstance(expires, (int, float)) or expires <= now:
        raise ValueError("expired")
    if claims.get("email_verified") not in (True, "true"):
        raise ValueError("email not verified")
    sub, email = claims.get("sub"), claims.get("email")
    if not all(isinstance(x, str) and x.strip() for x in (sub, email)):
        raise ValueError("missing identity")
    name = claims.get("name")
    return {"sub": sub, "email": email.strip(),
            "name": name.strip()[:100] if isinstance(name, str) and name.strip() else None}


def verify(id_token, audiences):
    """Check the signature and expiry with Google's public keys, then check(). ValueError: bad."""
    from google.auth.exceptions import TransportError
    from google.auth.transport import requests as transport
    from google.oauth2 import id_token as google_id_token

    class Request(transport.Request):
        def __call__(self, url, method="GET", body=None, headers=None,
                     timeout=FETCH_TIMEOUT_S, **kwargs):
            return super().__call__(url, method, body, headers, timeout=timeout, **kwargs)

    try:
        claims = google_id_token.verify_oauth2_token(
            id_token, Request(), audience=None, clock_skew_in_seconds=SKEW_S)
    except TransportError as error:
        raise Unavailable from error
    return check(claims, audiences)
