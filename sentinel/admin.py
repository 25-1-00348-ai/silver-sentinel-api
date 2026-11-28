"""Administrator batch writes (JSON or CSV) and analytics.

Rows carry a client-minted uuid and updated_at. A row is written only when it is
new or strictly newer (db-design-choices.md section 6), so a repeat does nothing.
"""
import csv
import io

from . import audit
from . import validate as v
from .codes import Op
from .http import ApiError
from .paging import page

MAX_BATCH = 200
OPTIONAL = True
REQUIRED = False


def _rank(value, field):
    return v.integer(value, field)


def _days(value, field):
    return v.choice(value, field, ("weekday", "saturday", "sunday_holiday"))


def _latitude(value, field):
    return v.number(value, field, -90, 90)


def _longitude(value, field):
    return v.number(value, field, -180, 180)


def _long_text(value, field):
    return v.text(value, field, 2000)


# resource -> (table, {column: (parser, optional)})
RESOURCES = {
    "bus-types": ("bus_type", {"name": (v.text, REQUIRED), "rank": (_rank, OPTIONAL)}),
    "routes": ("route", {
        "code": (v.text, REQUIRED), "name": (v.text, REQUIRED),
        "origin_name": (v.text, REQUIRED), "destination_name": (v.text, REQUIRED),
        "is_active": (v.boolean, REQUIRED), "rank": (_rank, OPTIONAL)}),
    "stops": ("stop", {
        "name": (v.text, REQUIRED), "latitude": (_latitude, REQUIRED),
        "longitude": (_longitude, REQUIRED)}),
    "route-stops": ("route_stop", {
        "route_uuid": (v.uuid, REQUIRED), "stop_uuid": (v.uuid, REQUIRED),
        "rank": (_rank, REQUIRED)}),
    "schedules": ("baseline_schedule", {
        "route_uuid": (v.uuid, REQUIRED), "stop_uuid": (v.uuid, OPTIONAL),
        "bus_type_uuid": (v.uuid, OPTIONAL), "day_type": (_days, REQUIRED),
        "departure_time": (v.clock, REQUIRED)}),
    "fares": ("baseline_fare", {
        "route_uuid": (v.uuid, REQUIRED), "bus_type_uuid": (v.uuid, REQUIRED),
        "origin_stop_uuid": (v.uuid, REQUIRED), "destination_stop_uuid": (v.uuid, REQUIRED),
        "regular_amount": (v.money, REQUIRED), "discounted_amount": (v.money, OPTIONAL)}),
    "settings": ("app_setting", {
        "feature": (v.text, REQUIRED), "name": (v.text, REQUIRED),
        "value": (_long_text, REQUIRED)}),
}


def _resource(name):
    if name not in RESOURCES:
        raise ApiError(Op.NOT_FOUND)
    return RESOURCES[name]


def read_items(request):
    if request.mimetype == "text/csv":
        try:
            content = request.get_data().decode("utf-8-sig")
            rows = list(csv.DictReader(io.StringIO(content)))
        except (UnicodeDecodeError, csv.Error):
            raise v.invalid("body") from None
        return [{k: (value if value != "" else None) for k, value in row.items()}
                for row in rows]
    return v.body(request).get("items")


def parse(columns, items):
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_BATCH:
        raise v.invalid("items")
    rows, seen = [], set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise v.invalid(f"items[{index}]")
        prefix = f"items[{index}]."
        row = {"uuid": v.uuid(item.get("uuid"), prefix + "uuid")}
        for name, (parser, optional) in columns.items():
            value = item.get(name)
            row[name] = None if value is None and optional else parser(value, prefix + name)
        row["updated_at"] = v.timestamp(item.get("updated_at"), prefix + "updated_at")
        archived = item.get("archived_at")
        row["archived_at"] = None if archived is None else v.timestamp(
            archived, prefix + "archived_at")
        if row["uuid"] in seen:
            raise v.invalid(prefix + "uuid")
        seen.add(row["uuid"])
        rows.append(row)
    return rows


def write(tx, actor, resource, items):
    table, columns = _resource(resource)
    rows = parse(columns, items)
    for row in rows:
        row["created_by"] = actor["uuid"]  # stamped by the server, never from input
        row["created_at"] = row["updated_at"]
    names = list(rows[0])
    one = "(" + ", ".join(["%s"] * len(names)) + ")"
    updates = ", ".join(f"{n} = EXCLUDED.{n}" for n in names
                        if n not in ("uuid", "created_by", "created_at"))
    stamp = f"COALESCE({table}.updated_at, '-infinity'::timestamptz)"
    written = tx.all(
        f"INSERT INTO public.{table} ({', '.join(names)})"
        f" VALUES {', '.join([one] * len(rows))}"
        f" ON CONFLICT (uuid) DO UPDATE SET {updates}"
        f" WHERE {stamp} < EXCLUDED.updated_at"
        f" OR (EXCLUDED.archived_at IS NOT NULL AND {table}.archived_at IS NULL"
        f" AND {stamp} <= EXCLUDED.updated_at)"
        " RETURNING uuid",
        [row[name] for row in rows for name in names])
    if written:
        # One audit row per batch keeps the request short.
        audit.record(tx, actor, f"{table}.write", table, None,
                     {"uuids": [row["uuid"] for row in written]})
    result = {"received": len(rows), "written": len(written)}
    return result, Op.SAVED if written else Op.ALREADY_DONE


def listing(tx, resource, args):
    table, columns = _resource(resource)
    return page(tx, args,
                f"SELECT uuid, {', '.join(columns)}, updated_at, archived_at FROM public.{table}",
                [], [], [("uuid", "uuid")])


def analytics(tx, args):
    # Aggregates are shown only when backed by 5 or more reports.
    where, params = ["report_count >= 5"], []
    if args.get("from"):
        where.append("day >= %s")
        params.append(v.day(args["from"], "from"))
    if args.get("to"):
        where.append("day <= %s")
        params.append(v.day(args["to"], "to"))
    result = page(tx, args,
                  "SELECT uuid, day, route_uuid, metric, value, report_count"
                  " FROM public.analytics_daily",
                  where, params, [("day", "date"), ("uuid", "uuid")])
    fresh = tx.one(
        "SELECT count(*) AS routes, count(*) FILTER (WHERE EXISTS ("
        " SELECT 1 FROM public.report p WHERE p.route_uuid = r.uuid AND p.status = 'published'"
        " AND p.reported_at > now() - interval '30 minutes')) AS fresh"
        " FROM public.route r WHERE r.is_active AND r.archived_at IS NULL")
    result["fresh_route_share_now"] = (
        round(fresh["fresh"] / fresh["routes"], 4) if fresh and fresh["routes"] else None)
    return result
