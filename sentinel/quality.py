"""Current value and confidence for one (route, stop, type) or one fare key."""
import uuid
from datetime import datetime, timedelta, timezone

from .db import lock

WINDOWS = {"occupancy": timedelta(minutes=15), "arrival": timedelta(minutes=30),
           "fare": timedelta(days=30)}
COLUMN = {"arrival": "arrival_status", "occupancy": "occupancy_level", "fare": "fare_amount"}
LEVELS = ("low", "medium", "high")


def level(score):
    return "high" if score >= 3 else "medium" if score >= 2 else "low"


def decide(votes):
    """Pick the value to show, or None.

    votes: dicts with rider, value, at, weight, report_uuid, bus_type_uuid.
    Each rider counts once (their latest vote); weight 0 never counts. The
    highest trust-weighted score wins; a tie shows the most recent as low.
    """
    latest = {}
    for vote in sorted(votes, key=lambda item: item["at"]):
        latest[vote["rider"]] = vote
    groups = {}
    for vote in latest.values():
        if vote["weight"] > 0:
            groups.setdefault(vote["value"], []).append(vote)
    if not groups:
        return None
    scores = {value: sum(x["weight"] for x in group) for value, group in groups.items()}
    best = max(scores.values())
    leaders = [value for value, score in scores.items() if score == best]
    newest = max((x for value in leaders for x in groups[value]), key=lambda x: x["at"])
    return {"value": newest["value"], "score": best,
            "confidence": "low" if len(leaders) > 1 else level(best),
            "at": newest["at"], "report_uuid": newest["report_uuid"],
            "bus_type_uuid": newest["bus_type_uuid"]}


def _key_filter(report, alias=""):
    """Conditions selecting everything that shares this report's current value."""
    prefix = f"{alias}." if alias else ""
    names = ["type", "route_uuid"]
    if report["type"] == "fare":
        names += ["bus_type_uuid", "fare_origin_stop_uuid", "fare_destination_stop_uuid"]
    else:  # bus type is only a label on arrival and occupancy
        names += ["stop_uuid"]
    where = " AND ".join(f"{prefix}{name} = %s" for name in names)
    return where, [report[name] for name in names]


def _votes(tx, report, since):
    where, params = _key_filter(report, "r")
    column = COLUMN[report["type"]]
    fields = f"r.{column} AS value, r.fare_class, r.uuid AS report_uuid, r.bus_type_uuid"
    sql = (
        f"SELECT r.account_uuid AS rider, {fields}, r.reported_at AS at,"
        " LEAST(r.trust_weight, a.trust_weight,"
        "       CASE WHEN r.location_verified THEN 3 ELSE 1 END) AS weight"
        " FROM public.report r JOIN public.account a ON a.uuid = r.account_uuid"
        f" WHERE {where} AND r.status = 'published' AND r.archived_at IS NULL"
        " AND r.reported_at > %s"
        " UNION ALL "
        f"SELECT x.account_uuid AS rider, {fields}, x.created_at AS at,"
        " LEAST(x.trust_weight, a.trust_weight) AS weight"
        " FROM public.report_response x"
        " JOIN public.report r ON r.uuid = x.report_uuid"
        " JOIN public.account a ON a.uuid = x.account_uuid"
        f" WHERE {where} AND r.status = 'published' AND r.archived_at IS NULL"
        " AND x.kind = 'confirm' AND x.archived_at IS NULL AND x.created_at > %s"
    )
    return tx.all(sql, params + [since] + params + [since])


def _current(tx, report):
    where, params = _key_filter(report)
    return tx.one(f"SELECT * FROM public.current_value WHERE {where}"
                  " AND archived_at IS NULL ORDER BY last_reported_at DESC LIMIT 1 FOR UPDATE",
                  params)


def _lock_key(tx, report):
    lock(tx, "value:" + "|".join(str(p) for p in _key_filter(report)[1]))


def _save(tx, report, current, fields):
    fields["updated_at"] = datetime.now(timezone.utc)
    if current:
        sets = ", ".join(f"{name} = %s" for name in fields)
        tx.run(f"UPDATE public.current_value SET {sets} WHERE uuid = %s",
               [*fields.values(), current["uuid"]])
        return
    is_fare = report["type"] == "fare"
    fields.update({
        "uuid": str(uuid.uuid4()), "type": report["type"], "route_uuid": report["route_uuid"],
        "stop_uuid": None if is_fare else report["stop_uuid"],
        "fare_origin_stop_uuid": report["fare_origin_stop_uuid"],
        "fare_destination_stop_uuid": report["fare_destination_stop_uuid"],
        "created_at": fields["updated_at"],
    })
    tx.run(f"INSERT INTO public.current_value ({', '.join(fields)})"
           f" VALUES ({', '.join(['%s'] * len(fields))})", list(fields.values()))


def _archive(tx, current):
    tx.run("UPDATE public.current_value SET archived_at = now(), updated_at = now()"
           " WHERE uuid = %s", (current["uuid"],))


def recompute(tx, report, retracted=False):
    """Refresh the current value after a report, confirmation, edit or hide.

    retracted=True: `report` was hidden or edited, so a value taken from it must
    not survive when nothing else supports one.
    """
    _lock_key(tx, report)
    kind = report["type"]
    window = WINDOWS[kind]
    current = _current(tx, report)
    now = datetime.now(timezone.utc)
    from_retracted = bool(retracted and current
                          and current["source_report_uuid"] == report["uuid"])
    # An Administrator value always overrides, unless it came from a retracted report.
    if (current and current["source"] == "admin" and current["expires_at"] > now
            and not from_retracted):
        return
    votes = _votes(tx, report, now - window)

    if kind != "fare":
        winner = decide(votes)
        if winner:
            _save(tx, report, current, {
                COLUMN[kind]: winner["value"], "bus_type_uuid": winner["bus_type_uuid"],
                "confidence": winner["confidence"], "confidence_score": winner["score"],
                "source": "crowd", "source_report_uuid": winner["report_uuid"],
                "last_reported_at": winner["at"], "expires_at": winner["at"] + window,
            })
        elif current and retracted:
            _archive(tx, current)
        return

    # A fare becomes current only at medium confidence or higher, per fare class.
    winners = {}
    for fare_class in ("regular", "discounted"):
        winner = decide([x for x in votes if x["fare_class"] == fare_class])
        if winner and winner["confidence"] != "low":
            winners[fare_class] = winner
    if not winners:
        if from_retracted:
            _archive(tx, current)
        return
    newest = max(winners.values(), key=lambda x: x["at"])
    weakest = min(winners.values(), key=lambda x: LEVELS.index(x["confidence"]))
    fields = {f"fare_{name}_amount": winner["value"] for name, winner in winners.items()}
    if from_retracted:
        for name in ("regular", "discounted"):
            fields.setdefault(f"fare_{name}_amount", None)
    fields.update({
        "bus_type_uuid": report["bus_type_uuid"], "confidence": weakest["confidence"],
        "confidence_score": weakest["score"], "source": "crowd",
        "source_report_uuid": newest["report_uuid"], "last_reported_at": newest["at"],
        "expires_at": newest["at"] + window,
    })
    _save(tx, report, current, fields)


def admin_fare(tx, report, actor_uuid):
    """An Administrator confirms a reported fare; it overrides the crowd value."""
    _lock_key(tx, report)
    current = _current(tx, report)
    now = datetime.now(timezone.utc)
    _save(tx, report, current, {
        f"fare_{report['fare_class']}_amount": report["fare_amount"],
        "bus_type_uuid": report["bus_type_uuid"], "confidence": "high",
        "confidence_score": 3, "source": "admin", "source_report_uuid": report["uuid"],
        "last_reported_at": now, "expires_at": now + WINDOWS["fare"], "created_by": actor_uuid,
    })
