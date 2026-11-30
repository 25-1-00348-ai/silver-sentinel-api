"""Offset pagination behind an opaque cursor. No server ids are exposed."""
import base64
import binascii

from .db import rows
from .validate import integer, invalid

DEFAULT_LIMIT = 50
MAX_LIMIT = 100


def _decode(cursor):
    try:
        text = base64.urlsafe_b64decode(cursor.encode()).decode()
    except (binascii.Error, UnicodeError, ValueError):
        raise invalid("cursor") from None
    return integer(text, "cursor")


def page(args, query, *order):
    """Run a filtered select, sorted by the `order` columns (the last one unique)."""
    limit = integer(args.get("limit", DEFAULT_LIMIT), "limit", 1, MAX_LIMIT)
    start = _decode(args["cursor"]) if args.get("cursor") else 0
    for column in order:
        query = query.order(column, nullsfirst=False)
    found = rows(query.range(start, start + limit))  # one extra: is there more?
    next_cursor = None
    if len(found) > limit:
        next_cursor = base64.urlsafe_b64encode(str(start + limit).encode()).decode()
    return {"items": found[:limit], "next_cursor": next_cursor}
