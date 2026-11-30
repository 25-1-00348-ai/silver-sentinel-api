"""Moderation queue, decisions, and suspend/reinstate.

Every action takes a client-minted action_uuid (stored as the audit entry's
uuid), so a late retry cannot undo a newer action.
"""
from . import validate as v
from .codes import Op
from .db import first, live_table, now, rows, table, write_rpc
from .http import ApiError
from .paging import page

DECISIONS = {"keep": "kept", "edit": "edited", "hide": "hidden"}
EDITABLE = {"arrival": ("arrival_status", ("arrived_now", "delayed", "not_coming")),
            "occupancy": ("occupancy_level", ("seats_available", "standing_room_only", "full"))}
REPORT_COLUMNS = ("uuid,type,route_uuid,stop_uuid,bus_type_uuid,arrival_status,occupancy_level,"
                  "fare_amount,fare_class,reported_at,contributor_uuid:account_uuid")


def queue(args):
    decision = v.choice(args.get("decision", "pending"), "decision",
                        ("pending", "kept", "edited", "hidden"))
    result = page(args, live_table(
        "moderation_item", "uuid,report_uuid,reason,decision,due_at,created_at"
    ).eq("decision", decision), "created_at", "uuid")
    ids = [item["report_uuid"] for item in result["items"]]
    reports = rows(table("report").select(REPORT_COLUMNS).in_("uuid", ids)) if ids else []
    by_id = {report.pop("uuid"): report for report in reports}
    for item in result["items"]:
        item.update(by_id.get(item["report_uuid"], {}))
    return result


def low_confidence(args):
    """Unconfirmed crowd values that are still fresh, for review."""
    query = live_table(
        "current_value",
        "uuid,type,route_uuid,stop_uuid,bus_type_uuid,arrival_status,occupancy_level,"
        "fare_regular_amount,fare_discounted_amount,report_uuid:source_report_uuid,"
        "last_reported_at,expires_at",
    ).eq("confidence", "low").eq("source", "crowd").gt("expires_at", now())
    return page(args, query, "last_reported_at", "uuid")


def contributors(args):
    query = live_table("account", "uuid,status,trust_weight,suspension_reason,suspended_at"
                       ).eq("role", "contributor")
    if args.get("status"):
        query = query.eq("status", v.choice(args["status"], "status", ("active", "suspended")))
    return page(args, query, "uuid")


def decide(actor, item_uuid, data):
    item_uuid = v.uuid(item_uuid, "item_uuid")
    action_uuid = v.uuid(data.get("action_uuid"), "action_uuid")
    action = v.choice(data.get("decision"), "decision", tuple(DECISIONS))
    change = {}
    if action == "edit":
        item = first(live_table("moderation_item", "report_uuid").eq("uuid", item_uuid))
        report = item and first(table("report").select("type").eq("uuid", item["report_uuid"]))
        if not report:
            raise ApiError(Op.NOT_FOUND)
        if report["type"] == "fare":
            change = {"fare_amount": str(v.money(data.get("fare_amount"), "fare_amount"))}
        else:
            column, options = EDITABLE[report["type"]]
            change = {column: v.choice(data.get(column), column, options)}
    op = write_rpc("ss_moderate", p_actor=actor["uuid"], p_item=item_uuid,
                   p_action_uuid=action_uuid, p_decision=DECISIONS[action], p_change=change)
    return {"uuid": item_uuid, "decision": DECISIONS[action]}, op


def set_status(actor, account_uuid, data, suspend):
    account_uuid = v.uuid(account_uuid, "account_uuid")
    action_uuid = v.uuid(data.get("action_uuid"), "action_uuid")
    reason = v.text(data.get("reason"), "reason", 500) if suspend else None
    status = "suspended" if suspend else "active"
    op = write_rpc("ss_set_status", p_actor=actor["uuid"], p_target=account_uuid,
                   p_action_uuid=action_uuid, p_status=status, p_reason=reason)
    return {"uuid": account_uuid, "status": status}, op


def confirm_fare(actor, report_uuid, data):
    report_uuid = v.uuid(report_uuid, "report_uuid")
    action_uuid = v.uuid(data.get("action_uuid"), "action_uuid")
    op = write_rpc("ss_confirm_fare", p_actor=actor["uuid"], p_report=report_uuid,
                   p_action_uuid=action_uuid)
    return {"report_uuid": report_uuid}, op
