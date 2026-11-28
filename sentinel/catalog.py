"""Public, read-only browsing: bus types, routes, stops, schedules, fares, live."""
from . import validate as v
from .codes import Op
from .http import ApiError
from .paging import page
from .quality import WINDOWS

LAST = 2147483647  # sorts unranked rows after ranked ones


def _like(term):
    term = term.strip()[:100]
    for char in ("\\", "%", "_"):
        term = term.replace(char, "\\" + char)
    return f"%{term}%"


def _route(tx, route_uuid):
    route_uuid = v.uuid(route_uuid, "route_uuid")
    if not tx.one("SELECT 1 AS ok FROM public.route WHERE uuid = %s AND is_active"
                  " AND archived_at IS NULL", (route_uuid,)):
        raise ApiError(Op.NOT_FOUND)
    return route_uuid


def bus_types(tx, args):
    return page(tx, args, "SELECT uuid, name FROM public.bus_type", ["archived_at IS NULL"], [],
                [(f"COALESCE(rank, {LAST})", "int"), ("uuid", "uuid")])


def routes(tx, args):
    where, params = ["archived_at IS NULL", "is_active"], []
    if args.get("q"):
        where.append("(name ILIKE %s OR code ILIKE %s OR origin_name ILIKE %s"
                     " OR destination_name ILIKE %s)")
        params += [_like(args["q"])] * 4
    return page(tx, args,
                "SELECT uuid, code, name, origin_name, destination_name FROM public.route",
                where, params, [(f"COALESCE(rank, {LAST})", "int"), ("uuid", "uuid")])


def stops(tx, args):
    where, params = ["archived_at IS NULL"], []
    if args.get("q"):
        where.append("name ILIKE %s")
        params.append(_like(args["q"]))
    return page(tx, args, "SELECT uuid, name, latitude, longitude FROM public.stop",
                where, params, [("lower(name)", "text"), ("uuid", "uuid")])


def route_stops(tx, route_uuid, args):
    route_uuid = _route(tx, route_uuid)
    return page(tx, args,
                "SELECT s.uuid, s.name, s.latitude, s.longitude, rs.rank"
                " FROM public.route_stop rs JOIN public.stop s ON s.uuid = rs.stop_uuid",
                ["rs.route_uuid = %s", "rs.archived_at IS NULL", "s.archived_at IS NULL"],
                [route_uuid], [("rs.rank", "int"), ("rs.uuid", "uuid")])


def schedules(tx, route_uuid, args):
    where, params = ["route_uuid = %s", "archived_at IS NULL"], [_route(tx, route_uuid)]
    if args.get("day_type"):
        where.append("day_type = %s")
        params.append(v.choice(args["day_type"], "day_type",
                               ("weekday", "saturday", "sunday_holiday")))
    return page(tx, args,
                "SELECT uuid, stop_uuid, bus_type_uuid, day_type, departure_time, updated_at"
                " FROM public.baseline_schedule",
                where, params, [("departure_time", "time"), ("uuid", "uuid")])


def fares(tx, route_uuid, args):
    return page(tx, args,
                "SELECT uuid, bus_type_uuid, origin_stop_uuid, destination_stop_uuid,"
                " regular_amount, discounted_amount, updated_at FROM public.baseline_fare",
                ["route_uuid = %s", "archived_at IS NULL"], [_route(tx, route_uuid)],
                [("uuid", "uuid")])


def live(tx, route_uuid, args):
    where, params = ["route_uuid = %s", "archived_at IS NULL"], [_route(tx, route_uuid)]
    if args.get("stop_uuid"):
        where.append("(stop_uuid = %s OR type = 'fare')")
        params.append(v.uuid(args["stop_uuid"], "stop_uuid"))
    result = page(tx, args,
                  "SELECT uuid, type, stop_uuid, bus_type_uuid, arrival_status, occupancy_level,"
                  " fare_origin_stop_uuid, fare_destination_stop_uuid, fare_regular_amount,"
                  " fare_discounted_amount, confidence, source, source_report_uuid AS report_uuid,"
                  " last_reported_at, expires_at <= now() AS stale,"
                  " GREATEST(0, EXTRACT(EPOCH FROM now() - last_reported_at))::int AS age_seconds"
                  " FROM public.current_value",
                  where, params, [("uuid", "uuid")])
    for item in result["items"]:
        verified = item["source"] == "admin" or item["confidence"] != "low"
        item["status"] = "Verified" if verified else "Unconfirmed"
        item["freshness_seconds"] = int(WINDOWS[item["type"]].total_seconds())
    return result
