"""Daily job: keep aggregates, then purge in small batches (ss_retention).

Safe to run repeatedly. Anything left over is handled by the next run.
"""
import hmac

from .codes import Op
from .db import rpc
from .http import ApiError


def check_secret(header, secret):
    if not secret or not hmac.compare_digest((header or "").encode(),
                                             f"Bearer {secret}".encode()):
        raise ApiError(Op.UNAUTHENTICATED)


def run():
    return rpc("ss_retention")
