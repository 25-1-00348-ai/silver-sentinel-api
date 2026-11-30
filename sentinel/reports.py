"""Submitting reports. The client mints the report uuid, so retries are safe."""
import math
from decimal import Decimal

from . import validate as v
from .codes import Op
from .db import first, live_table, rows, rpc, table
from .http import ApiError

PROXIMITY_M = 300
ACCURACY_M = 50
MAX_QUEUED_S = 300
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


def _check_route(report):
    """Check the references and return the route's stops by uuid."""
    if not first(live_table("route", "uuid").eq("uuid", report["route_uuid"])
                 .eq("is_active", True)):
        raise v.invalid("route_uuid")
    if not first(live_table("bus_type", "uuid").eq("uuid", report["bus_type_uuid"])):
        raise v.invalid("bus_type_uuid")
    ranks = {row["stop_uuid"]: row["rank"] for row in rows(
        live_table("route_stop", "stop_uuid,rank").eq("route_uuid", report["route_uuid"]))}
    found = rows(live_table("stop", "uuid,latitude,longitude").in_("uuid", list(ranks))
                 ) if ranks else []
    stops = {stop["uuid"]: {**stop, "rank": ranks[stop["uuid"]]} for stop in found}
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


def _same(existing, report):
    amount = existing["fare_amount"]
    stored = {**existing, "fare_amount": None if amount is None else Decimal(str(amount))}
    return all(stored[name] == report[name] for name in PAYLOAD)


def submit(account, data):
    report = parse(data)
    location = parse_location(data)
    queued = v.integer(data.get("queued_seconds", 0), "queued_seconds")
    if not account["consented_at"]:
        raise ApiError(Op.CONSENT_REQUIRED)

    # A replay must be answered before the staleness and rate-limit checks.
    existing = first(table("report").select("account_uuid," + ",".join(PAYLOAD))
                     .eq("uuid", report["uuid"]))
    if existing:
        if existing["account_uuid"] != account["uuid"] or not _same(existing, report):
            raise ApiError(Op.CONFLICT)
        return {"uuid": report["uuid"]}, Op.ALREADY_DONE

    if queued > MAX_QUEUED_S:
        raise ApiError(Op.REPORT_STALE)
    verified = _check_location(location, _check_route(report))
    payload = dict(report)
    if payload["fare_amount"] is not None:
        payload["fare_amount"] = str(payload["fare_amount"])
    # Rate limits, the insert and the current value happen in one transaction.
    result = rpc("ss_submit_report", p_account=account["uuid"], p_report=payload,
                 p_verified=verified)
    return {"uuid": report["uuid"], "location_verified": verified}, Op[result["result"]]
