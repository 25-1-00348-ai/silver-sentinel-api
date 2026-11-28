"""Moderation queue, decisions, and suspend/reinstate.

Every action takes a client-minted action_uuid (stored as the audit entry's
uuid), so a late retry cannot undo a newer action.
"""
from . import audit, quality
from . import validate as v
from .codes import Op
from .http import ApiError
from .paging import page

DECISIONS = {"keep": "kept", "edit": "edited", "hide": "hidden"}
AUTO_SUSPEND_AT = 3
EDITABLE = {"arrival": ("arrival_status", ("arrived_now", "delayed", "not_coming")),
            "occupancy": ("occupancy_level", ("seats_available", "standing_room_only", "full"))}


def queue(tx, args):
    decision = v.choice(args.get("decision", "pending"), "decision",
                        ("pending", "kept", "edited", "hidden"))
    return page(tx, args,
                "SELECT m.uuid, m.report_uuid, m.reason, m.decision, m.due_at, m.created_at,"
                " r.type, r.route_uuid, r.stop_uuid, r.bus_type_uuid, r.arrival_status,"
                " r.occupancy_level, r.fare_amount, r.fare_class, r.reported_at,"
                " r.account_uuid AS contributor_uuid"
                " FROM public.moderation_item m JOIN public.report r ON r.uuid = m.report_uuid",
                ["m.decision = %s", "m.archived_at IS NULL"], [decision],
                [("m.created_at", "timestamptz"), ("m.uuid", "uuid")])


def contributors(tx, args):
    where, params = ["role = 'contributor'", "archived_at IS NULL"], []
    if args.get("status"):
        where.append("status = %s")
        params.append(v.choice(args["status"], "status", ("active", "suspended")))
    return page(tx, args,
                "SELECT uuid, status, trust_weight, suspension_reason, suspended_at"
                " FROM public.account", where, params, [("uuid", "uuid")])


def _penalize(tx, actor, account_uuid):
    """A hidden report zeroes trust; three in 30 days suspend the contributor."""
    tx.run("UPDATE public.account SET trust_weight = 0, updated_at = now() WHERE uuid = %s",
           (account_uuid,))
    hidden = tx.one("SELECT count(*) AS n FROM public.report WHERE account_uuid = %s"
                    " AND status = 'hidden' AND hidden_at > now() - interval '30 days'",
                    (account_uuid,))
    if hidden["n"] < AUTO_SUSPEND_AT:
        return
    changed = tx.run(
        "UPDATE public.account SET status = 'suspended', suspended_at = now(),"
        " suspension_reason = %s, updated_at = now()"
        " WHERE uuid = %s AND status = 'active' AND role = 'contributor'",
        ("Several of your reports were hidden. A moderator will review your account.",
         account_uuid))
    if changed:
        audit.record(tx, actor, "account.auto_suspend", "account", account_uuid)


def decide(tx, actor, item_uuid, data):
    item_uuid = v.uuid(item_uuid, "item_uuid")
    action_uuid = v.uuid(data.get("action_uuid"), "action_uuid")
    action = v.choice(data.get("decision"), "decision", tuple(DECISIONS))
    outcome = DECISIONS[action]
    item = tx.one("SELECT uuid, report_uuid, decision FROM public.moderation_item"
                  " WHERE uuid = %s AND archived_at IS NULL FOR UPDATE", (item_uuid,))
    if not item:
        raise ApiError(Op.NOT_FOUND)
    result = {"uuid": item_uuid, "decision": outcome}
    if item["decision"] != "pending":
        if item["decision"] == outcome:
            return result, Op.ALREADY_DONE
        raise ApiError(Op.CONFLICT)
    report = tx.one("SELECT * FROM public.report WHERE uuid = %s FOR UPDATE",
                    (item["report_uuid"],))
    if not report:
        raise ApiError(Op.NOT_FOUND)

    change = {}
    if action == "edit":
        if report["type"] == "fare":
            change = {"fare_amount": v.money(data.get("fare_amount"), "fare_amount")}
        else:
            column, options = EDITABLE[report["type"]]
            change = {column: v.choice(data.get(column), column, options)}
    detail = {"before": {name: report[name] for name in change}, "after": change}
    if not audit.record(tx, actor, f"report.{action}", "report", report["uuid"],
                        detail, action_uuid):
        return result, Op.ALREADY_DONE

    if action == "edit":
        column, value = next(iter(change.items()))
        tx.run(f"UPDATE public.report SET {column} = %s, updated_at = now() WHERE uuid = %s",
               (value, report["uuid"]))
        quality.recompute(tx, {**report, **change}, retracted=True)
    elif action == "hide":
        newly = tx.run("UPDATE public.report SET status = 'hidden', hidden_at = now(),"
                       " updated_at = now() WHERE uuid = %s AND status = 'published'",
                       (report["uuid"],))
        if newly:
            _penalize(tx, actor, report["account_uuid"])
            quality.recompute(tx, report, retracted=True)

    # Hiding settles every open reason for the report; other decisions settle one.
    column, key = ("report_uuid", report["uuid"]) if action == "hide" else ("uuid", item_uuid)
    tx.run("UPDATE public.moderation_item SET decision = %s, decided_by = %s,"
           f" decided_at = now(), updated_at = now() WHERE {column} = %s"
           " AND decision = 'pending'", (outcome, actor["uuid"], key))
    return result, Op.SAVED


def set_status(tx, actor, account_uuid, data, suspend):
    account_uuid = v.uuid(account_uuid, "account_uuid")
    action_uuid = v.uuid(data.get("action_uuid"), "action_uuid")
    reason = v.text(data.get("reason"), "reason", 500) if suspend else None
    target = tx.one("SELECT role, status FROM public.account WHERE uuid = %s"
                    " AND archived_at IS NULL FOR UPDATE", (account_uuid,))
    if not target:
        raise ApiError(Op.NOT_FOUND)
    if target["role"] != "contributor":
        raise ApiError(Op.FORBIDDEN)
    status = "suspended" if suspend else "active"
    result = {"uuid": account_uuid, "status": status}
    if target["status"] == status:
        return result, Op.ALREADY_DONE
    action = "account.suspend" if suspend else "account.reinstate"
    if not audit.record(tx, actor, action, "account", account_uuid,
                        {"reason": reason} if suspend else None, action_uuid):
        return {"uuid": account_uuid, "status": target["status"]}, Op.ALREADY_DONE
    # Reinstating restores the starting trust weight of 1.
    trust = "" if suspend else ", trust_weight = GREATEST(trust_weight, 1)"
    tx.run("UPDATE public.account SET status = %s, suspension_reason = %s,"
           f" suspended_at = CASE WHEN %s THEN now() END, updated_at = now(){trust}"
           " WHERE uuid = %s", (status, reason, suspend, account_uuid))
    return result, Op.SAVED


def confirm_fare(tx, actor, report_uuid, data):
    report_uuid = v.uuid(report_uuid, "report_uuid")
    action_uuid = v.uuid(data.get("action_uuid"), "action_uuid")
    report = tx.one("SELECT * FROM public.report WHERE uuid = %s AND type = 'fare'"
                    " AND status = 'published' AND archived_at IS NULL", (report_uuid,))
    if not report:
        raise ApiError(Op.NOT_FOUND)
    if not audit.record(tx, actor, "fare.confirm", "report", report_uuid,
                        action_uuid=action_uuid):
        return {"report_uuid": report_uuid}, Op.ALREADY_DONE
    quality.admin_fare(tx, report, actor["uuid"])
    return {"report_uuid": report_uuid}, Op.SAVED
