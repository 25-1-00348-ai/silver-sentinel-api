"""Public, read-only browsing: bus types, routes, stops, schedules, fares, live."""
from datetime import datetime, timezone

from . import validate as v
from .codes import Op
from .db import first, live_table, rows
from .http import ApiError
from .paging import page

FRESHNESS_S = {"occupancy": 15 * 60, "arrival": 30 * 60, "fare": 30 * 24 * 3600}


def money(value):
    return None if value is None else f"{value:.2f}"


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _term(term):
    """An ILIKE 'contains' pattern with the user's wildcards made literal."""
    term = term.strip()[:100].replace("*", "")  # PostgREST reads * as a wildcard
    for char in ("\\", "%", "_"):
        term = term.replace(char, "\\" + char)
    return f"%{term}%"


def quoted(value):
    """Quote a value used inside an or=() filter, so commas stay data."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _route(route_uuid):
    route_uuid = v.uuid(route_uuid, "route_uuid")
    if not first(live_table("route", "uuid").eq("uuid", route_uuid).eq("is_active", True)):
        raise ApiError(Op.NOT_FOUND)
    return route_uuid


def bus_types(args):
    return page(args, live_table("bus_type", "uuid,name"), "rank", "uuid")


def routes(args):
    query = live_table("route", "uuid,code,name,origin_name,destination_name").eq(
        "is_active", True)
    if args.get("q"):
        pattern = quoted(_term(args["q"]))
        query = query.or_(",".join(
            f"{column}.ilike.{pattern}"
            for column in ("name", "code", "origin_name", "destination_name")))
    return page(args, query, "rank", "uuid")


def stops(args):
    query = live_table("stop", "uuid,name,latitude,longitude")
    if args.get("q"):
        query = query.ilike("name", _term(args["q"]))
    return page(args, query, "name", "uuid")


def route_stops(route_uuid, args):
    result = page(args, live_table("route_stop", "stop_uuid,rank").eq(
        "route_uuid", _route(route_uuid)), "rank", "uuid")
    ids = [item["stop_uuid"] for item in result["items"]]
    found = rows(live_table("stop", "uuid,name,latitude,longitude").in_("uuid", ids)) if ids else []
    by_id = {stop["uuid"]: stop for stop in found}
    result["items"] = [{**by_id[item["stop_uuid"]], "rank": item["rank"]}
                       for item in result["items"] if item["stop_uuid"] in by_id]
    return result


def schedules(route_uuid, args):
    query = live_table(
        "baseline_schedule",
        "uuid,stop_uuid,bus_type_uuid,day_type,departure_time,updated_at",
    ).eq("route_uuid", _route(route_uuid))
    if args.get("day_type"):
        query = query.eq("day_type", v.choice(args["day_type"], "day_type",
                                              ("weekday", "saturday", "sunday_holiday")))
    return page(args, query, "departure_time", "uuid")


def fares(route_uuid, args):
    result = page(args, live_table(
        "baseline_fare",
        "uuid,bus_type_uuid,origin_stop_uuid,destination_stop_uuid,"
        "regular_amount,discounted_amount,updated_at",
    ).eq("route_uuid", _route(route_uuid)), "uuid")
    for item in result["items"]:
        for name in ("regular_amount", "discounted_amount"):
            item[name] = money(item.get(name))
    return result


def live(route_uuid, args):
    query = live_table(
        "current_value",
        "uuid,type,stop_uuid,bus_type_uuid,arrival_status,occupancy_level,"
        "fare_origin_stop_uuid,fare_destination_stop_uuid,fare_regular_amount,"
        "fare_discounted_amount,confidence,source,report_uuid:source_report_uuid,"
        "last_reported_at,expires_at",
    ).eq("route_uuid", _route(route_uuid))
    if args.get("stop_uuid"):
        stop = v.uuid(args["stop_uuid"], "stop_uuid")
        query = query.or_(f"stop_uuid.eq.{stop},type.eq.fare")
    result = page(args, query, "uuid")
    now = datetime.now(timezone.utc)
    for item in result["items"]:
        verified = item["source"] == "admin" or item["confidence"] != "low"
        item["status"] = "Verified" if verified else "Unconfirmed"
        item["freshness_seconds"] = FRESHNESS_S[item["type"]]
        item["stale"] = parse_time(item.pop("expires_at")) <= now
        item["age_seconds"] = max(0, int(
            (now - parse_time(item["last_reported_at"])).total_seconds()))
        for name in ("fare_regular_amount", "fare_discounted_amount"):
            item[name] = money(item.get(name))
    return result
