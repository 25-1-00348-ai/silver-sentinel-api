"""Synchronization: scoped pull, count, push and the admin full sync.

Access comes only from the session and the registry. Staff-level access needs the
web proxy key too; without it a staff account gets a contributor's access, so
sync cannot be used to get around the web-only routes.
"""
import base64
import json
from datetime import datetime, timedelta, timezone

from . import validate as v
from .codes import Op
from .db import rows, rpc, table as db_table
from .http import ApiError
from .registry import TABLES

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_PUSH = 100
# Requests are capped under 10 s, so a write stamped before this overlap has committed.
OVERLAP = timedelta(seconds=30)
SERVER_COLUMNS = ("created_by", "server_updated_at", "id")
ROW_CODES = {"applied": Op.SAVED, "unchanged": Op.ALREADY_DONE, "stale": Op.STALE_WRITE,
             "forbidden": Op.FORBIDDEN, "conflict": Op.CONFLICT, "invalid": Op.INVALID_INPUT}


def _role(table, user, web, allowed):
    """The role to act as, or the refusal. allowed(table, role) tests access."""
    role = user["role"] if web else "contributor"
    if allowed(table, role):
        return role
    raise ApiError(Op.WEB_ONLY if allowed(table, user["role"]) else Op.FORBIDDEN)


def _visible(table, row, user, role):
    """Drop columns this account may not see."""
    own = bool(table.owner) and row.get(table.owner) == user["uuid"]
    hidden = set() if own else set(table.private)
    if role not in ("admin", "system_admin"):
        hidden.add("created_by")
    return {name: row[name] for name in table.selected() if name in row and name not in hidden}


def _scoped(query, table, user, role):
    if table.read[role] == "own":
        query = query.eq(table.owner, user["uuid"])
    elif table.name == "account":  # staff see contributors and themselves
        query = query.or_(f"role.eq.contributor,uuid.eq.{user['uuid']}")
    for operator, column, value in table.where:
        query = getattr(query, operator)(column, value)
    return query


def _encode(values):
    return base64.urlsafe_b64encode(json.dumps(values).encode()).decode()


def _decode(cursor, size):
    try:
        values = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except ValueError:
        raise v.invalid("cursor") from None
    if not isinstance(values, list) or len(values) != size:
        raise v.invalid("cursor")
    return values


def _page(table, user, role, since, after, limit):
    """Rows ordered by (server_updated_at, uuid), continuing after `after`."""
    query = _scoped(db_table(table.name).select(",".join(table.selected())), table, user, role)
    if since:
        query = query.gt("server_updated_at", since)
    if after:
        # Both are parsed first, so cursor text cannot inject filter syntax.
        stamp = v.timestamp(after[0], "cursor").isoformat()
        key = v.uuid(after[1], "cursor")
        query = query.or_(f'server_updated_at.gt."{stamp}",'
                          f'and(server_updated_at.eq."{stamp}",uuid.gt.{key})')
    found = rows(query.order("server_updated_at").order("uuid").limit(limit + 1))
    following = None
    if len(found) > limit:
        found = found[:limit]
        following = [found[-1]["server_updated_at"], found[-1]["uuid"]]
    return [_visible(table, row, user, role) for row in found], following


def _since(args):
    if not args.get("since"):
        return None
    return v.timestamp(args["since"], "since").isoformat()


def _limit(args):
    return v.integer(args.get("limit", DEFAULT_LIMIT), "limit", 1, MAX_LIMIT)


def pull(name, user, web, args):
    table = TABLES[name]
    role = _role(table, user, web, lambda t, r: r in t.read)
    server_time = (datetime.now(timezone.utc) - OVERLAP).isoformat()
    after = _decode(args["cursor"], 2) if args.get("cursor") else None
    items, following = _page(table, user, role, _since(args), after, _limit(args))
    return {"table": name, "items": items, "server_time": server_time,
            "next_cursor": _encode(following) if following else None}


def count(name, user, web, args):
    """Live (not archived) rows in the account's scope."""
    table = TABLES[name]
    role = _role(table, user, web, lambda t, r: r in t.read)
    query = _scoped(db_table(name).select("uuid", count="exact", head=True), table, user, role)
    if table.soft_delete:
        query = query.is_("archived_at", "null")
    if _since(args):
        query = query.gt("server_updated_at", _since(args))
    return {"table": name, "count": query.execute().count}


def full(user, args):
    """Administrator only: every table the role may read, one page per request."""
    names = [n for n, t in TABLES.items() if user["role"] in t.read]
    name, stamp, key = _decode(args["cursor"], 3) if args.get("cursor") else (names[0], "", "")
    if name not in names:
        raise v.invalid("cursor")
    items, following = _page(TABLES[name], user, user["role"], None,
                             [stamp, key] if stamp else None, _limit(args))
    if following:
        next_cursor = _encode([name, *following])
    else:
        rest = names[names.index(name) + 1:]
        next_cursor = _encode([rest[0], "", ""]) if rest else None
    return {"table": name, "items": items, "next_cursor": next_cursor}


def _entry(row_uuid, op, **extra):
    return {"uuid": row_uuid, "opCode": op.code, "message": op.message, **extra}


def _json(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _clean(table, item, user):
    """Keep allowed columns only and stamp the server's own."""
    row = {"uuid": v.uuid(item.get("uuid"), "uuid")}
    for name, column in table.writable.items():
        value = item.get(name)
        row[name] = None if value is None and column.optional else column.parse(value, name)
    row["updated_at"] = v.timestamp(item.get("updated_at"), "updated_at")
    for name, fallback in (("created_at", row["updated_at"]), ("archived_at", None)):
        row[name] = fallback if item.get(name) is None else v.timestamp(item[name], name)
    if table.name == "favorite":
        wanted, other = (("route_uuid", "stop_uuid") if row["target_type"] == "route"
                         else ("stop_uuid", "route_uuid"))
        if row[wanted] is None or row[other] is not None:
            raise v.invalid(wanted)
    row["created_by"] = user["uuid"]
    if table.owner:
        row[table.owner] = user["uuid"]
    return {name: _json(value) for name, value in row.items()}


def _missing_parents(table, batch):
    """Map row uuid -> parent columns whose row has not arrived. One query per parent table."""
    wanted = {}
    for row in batch:
        for column, parent in table.parents.items():
            if row.get(column):
                wanted.setdefault(parent, set()).add(row[column])
    present = {
        parent: {r["uuid"] for r in rows(
            db_table(parent).select("uuid").in_("uuid", sorted(ids)))}
        for parent, ids in wanted.items()}
    missing = {}
    for row in batch:
        lost = [column for column, parent in table.parents.items()
                if row.get(column) and row[column] not in present[parent]]
        if lost:
            missing[row["uuid"]] = lost
    return missing


def push(name, user, web, data):
    table = TABLES[name]
    if not table.write:
        raise ApiError(Op.NOT_PUSHABLE)
    role = _role(table, user, web, lambda t, r: r in t.write)
    items = data.get("rows")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_PUSH:
        raise v.invalid("rows")

    results = [None] * len(items)
    batch, positions, ignored = [], [], set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            results[index] = _entry(None, Op.INVALID_INPUT, field="rows")
            continue
        ignored |= set(item) - set(table.writable) - {"uuid", "created_at", "updated_at",
                                                      "archived_at"}
        try:
            batch.append(_clean(table, item, user))
            positions.append(index)
        except ApiError as error:
            results[index] = _entry(item.get("uuid"), error.op, **(error.data or {}))

    orphans = _missing_parents(table, batch)
    ready = []
    for row, index in zip(batch, positions):
        if row["uuid"] in orphans:
            results[index] = _entry(row["uuid"], Op.PARENT_MISSING, missing=orphans[row["uuid"]])
        else:
            ready.append((index, row))

    if ready:
        answers = rpc("ss_sync_push", p_actor=user["uuid"], p_table=name,
                      p_rows=[row for _, row in ready], p_owner=table.owner or None)
        for (index, _), answer in zip(ready, answers):
            extra = {}
            if answer.get("row"):  # an older write gets the stored row back
                extra["row"] = _visible(table, answer["row"], user, role)
            results[index] = _entry(answer["uuid"], ROW_CODES[answer["status"]], **extra)

    codes = {result["opCode"] for result in results}
    if codes <= {Op.ALREADY_DONE.code}:
        op = Op.ALREADY_DONE
    elif codes <= {Op.SAVED.code, Op.ALREADY_DONE.code}:
        op = Op.SAVED
    else:
        op = Op.PARTLY_SAVED
    return {"table": name, "results": results, "ignored_columns": sorted(ignored)}, op
