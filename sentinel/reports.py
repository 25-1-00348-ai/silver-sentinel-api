"""Submitting reports. The client mints the report uuid, so retries are safe."""
import math
from datetime import datetime, timedelta, timezone

from . import quality
from . import validate as v
from .codes import Op
from .db import lock
from .http import ApiError
from .responses import enqueue

PROXIMITY_M = 300
ACCURACY_M = 50
MAX_QUEUED_S = 300
PER_ROUTE_TYPE = timedelta(minutes=5)
PER_DAY = 30  # counted over a rolling 24 hours
PAYLOAD = ("type", "route_uuid", "stop_uuid", "bus_type_uuid", "arrival_status",
           "occupancy_level", "fare_origin_stop_uuid", "fare_destination_stop_uuid",
           "fare_amount", "fare_class")


def distance_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371000 * math.asin(math.sqrt(a))


def parse(data):
    report = dict.fromkeys(PAYLOAD)
    report["uuid"] = v.uuid(data.get("uuid"), "uuid")
    report["type"] = kind = v.choice(data.get("type"), "type", ("arrival", "occupancy", "fare"))
    report["route_uuid"] = v.uuid(data.get("route_uuid"), "route_uuid")
    report["bus_type_uuid"] = v.uuid(data.get("bus_type_uuid"), "bus_type_uuid")
    if kind != "fare" or data.get("stop_uuid"):
        report["stop_uuid"] = v.uuid(data.get("stop_uuid"), "stop_uuid")
    if kind == "arrival":
        report["arrival_status"] = v.choice(data.get("arrival_status"), "arrival_status",
                                            ("arrived_now", "delayed", "not_coming"))
    elif kind == "occupancy":
        report["occupancy_level"] = v.choice(
            data.get("occupancy_level"), "occupancy_level",
            ("seats_available", "standing_room_only", "full"))
    else:
        for name in ("fare_origin_stop_uuid", "fare_destination_stop_uuid"):
            report[name] = v.uuid(data.get(name), name)
        report["fare_amount"] = v.money(data.get("fare_amount"), "fare_amount")
        report["fare_class"] = v.choice(data.get("fare_class"), "fare_class",
                                        ("regular", "discounted"))
    return report


def parse_location(data):
    """Return (lat, lon, accuracy) or None. Used once; never stored or logged."""
    location = data.get("location")
    if location is None:
        return None
    if not isinstance(location, dict):
        raise v.invalid("location")
    return (v.number(location.get("latitude"), "location.latitude", -90, 90),
            v.number(location.get("longitude"), "location.longitude", -180, 180),
            v.number(location.get("accuracy_m"), "location.accuracy_m", 0, 1e7))


def _check_route(tx, report):
    """Check the references and return the route's stops by uuid."""
    ok = tx.one(
        "SELECT 1 AS ok FROM public.route r, public.bus_type b"
        " WHERE r.uuid = %s AND r.is_active AND r.archived_at IS NULL"
        " AND b.uuid = %s AND b.archived_at IS NULL",
        (report["route_uuid"], report["bus_type_uuid"]))
    if not ok:
        raise v.invalid("route_uuid")
    rows = tx.all(
        "SELECT s.uuid, s.latitude, s.longitude, rs.rank FROM public.route_stop rs"
        " JOIN public.stop s ON s.uuid = rs.stop_uuid WHERE rs.route_uuid = %s"
        " AND rs.archived_at IS NULL AND s.archived_at IS NULL", (report["route_uuid"],))
    stops = {row["uuid"]: row for row in rows}
    for name in ("stop_uuid", "fare_origin_stop_uuid", "fare_destination_stop_uuid"):
        if report[name] and report[name] not in stops:
            raise v.invalid(name)
    origin, destination = report["fare_origin_stop_uuid"], report["fare_destination_stop_uuid"]
    if origin and stops[origin]["rank"] >= stops[destination]["rank"]:
        raise v.invalid("fare_destination_stop_uuid")
    return stops


def _check_location(location, stops):
    """Return True when verified, False when the rider picked a stop instead."""
    if location is None:
        return False
    lat, lon, accuracy = location
    if accuracy > ACCURACY_M:
        raise ApiError(Op.LOCATION_INACCURATE)
    if not any(distance_m(lat, lon, s["latitude"], s["longitude"]) <= PROXIMITY_M
               for s in stops.values()):
        raise ApiError(Op.TOO_FAR)
    return True


def submit(tx, account, data):
    report = parse(data)
    location = parse_location(data)
    queued = v.integer(data.get("queued_seconds", 0), "queued_seconds")
    if not account["consented_at"]:
        raise ApiError(Op.CONSENT_REQUIRED)
    lock(tx, "account:" + account["uuid"])  # makes the limits below race-free

    # A replay must be answered before the staleness and rate-limit checks.
    existing = tx.one(f"SELECT account_uuid, {', '.join(PAYLOAD)} FROM public.report"
                      " WHERE uuid = %s", (report["uuid"],))
    if existing:
        same = (existing["account_uuid"] == account["uuid"]
                and all(existing[name] == report[name] for name in PAYLOAD))
        if not same:
            raise ApiError(Op.CONFLICT)
        return {"uuid": report["uuid"]}, Op.ALREADY_DONE

    if queued > MAX_QUEUED_S:
        raise ApiError(Op.REPORT_STALE)
    stops = _check_route(tx, report)
    verified = _check_location(location, stops)

    now = datetime.now(timezone.utc)
    counts = tx.one(
        "SELECT count(*) AS day,"
        " count(*) FILTER (WHERE route_uuid = %s AND type = %s AND reported_at > %s) AS recent"
        " FROM public.report WHERE account_uuid = %s AND reported_at > %s",
        (report["route_uuid"], report["type"], now - PER_ROUTE_TYPE,
         account["uuid"], now - timedelta(days=1)))
    if counts["recent"]:
        raise ApiError(Op.RATE_LIMITED)
    if counts["day"] >= PER_DAY:
        raise ApiError(Op.DAILY_LIMIT)

    weight = account["trust_weight"] if verified else min(account["trust_weight"], 1)
    row = {**report, "account_uuid": account["uuid"], "created_by": account["uuid"],
           "location_verified": verified, "trust_weight": weight,
           "reported_at": now, "created_at": now, "updated_at": now}
    tx.run(f"INSERT INTO public.report ({', '.join(row)})"
           f" VALUES ({', '.join(['%s'] * len(row))})", list(row.values()))

    if account["trust_weight"] == 0:
        enqueue(tx, report["uuid"], "low_trust")
    quality.recompute(tx, row)
    return {"uuid": report["uuid"], "location_verified": verified}, Op.SAVED
