"""Keyset pagination. Cursors carry sort values and uuids, never server ids."""
import base64
import json

from .validate import integer, invalid

DEFAULT_LIMIT = 50
MAX_LIMIT = 100


def _decode(cursor, size):
    try:
        values = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except ValueError:
        raise invalid("cursor") from None
    if (not isinstance(values, list) or len(values) != size
            or not all(isinstance(v, str) for v in values)):
        raise invalid("cursor")
    return values


def page(tx, args, select, where, params, keys):
    """Run a paged SELECT.

    select: "SELECT ... FROM ..."; where: list of conditions; keys: list of
    (sql expression, sql type), non-null and unique together, sorted ascending.
    """
    limit = integer(args.get("limit", DEFAULT_LIMIT), "limit", 1, MAX_LIMIT)
    where, params = list(where), list(params)
    if args.get("cursor"):
        marks = ", ".join(f"%s::{kind}" for _, kind in keys)
        where.append(f"({', '.join(expr for expr, _ in keys)}) > ({marks})")
        params += _decode(args["cursor"], len(keys))
    columns = ", ".join(f"({expr})::text AS _k{i}" for i, (expr, _) in enumerate(keys))
    # The last FROM names the tables; an earlier one may be inside EXTRACT(... FROM ...).
    head, source = select.rsplit(" FROM ", 1)
    sql = f"{head}, {columns} FROM {source}"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY " + ", ".join(expr for expr, _ in keys) + " LIMIT %s"
    rows = tx.all(sql, params + [limit + 1])
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        last = [rows[-1][f"_k{i}"] for i in range(len(keys))]
        next_cursor = base64.urlsafe_b64encode(json.dumps(last).encode()).decode()
    items = [{k: v for k, v in row.items() if not k.startswith("_k")} for row in rows]
    return {"items": items, "next_cursor": next_cursor}
