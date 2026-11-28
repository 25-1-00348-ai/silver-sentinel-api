"""Confirm ("Still true"), dispute ("Wrong") and flag."""
import uuid
from datetime import datetime, timezone

from . import quality
from . import validate as v
from .codes import Op
from .db import lock
from .http import ApiError

CONFIRMS_PER_BONUS = 5
MAX_TRUST = 3


def enqueue(tx, report_uuid, reason):
    """Queue a report once per reason; a decided item is never reopened."""
    if tx.one("SELECT 1 AS ok FROM public.moderation_item WHERE report_uuid = %s"
              " AND reason = %s AND archived_at IS NULL", (report_uuid, reason)):
        return
    due = "now() + interval '24 hours'" if reason == "flagged" else "NULL"
    tx.run("INSERT INTO public.moderation_item"
           " (uuid, report_uuid, reason, due_at, created_at, updated_at)"
           f" VALUES (%s, %s, %s, {due}, now(), now()) ON CONFLICT DO NOTHING",
           (str(uuid.uuid4()), report_uuid, reason))


def _reward(tx, report):
    """Count a report's first confirmation toward its author's trust bonus."""
    first = tx.one("SELECT count(*) AS n FROM public.report_response WHERE report_uuid = %s"
                   " AND kind = 'confirm' AND archived_at IS NULL", (report["uuid"],))
    if first["n"] != 1 or not report["location_verified"]:
        return
    # %% is a literal modulo sign for psycopg.
    tx.run("UPDATE public.account SET confirmed_report_count = confirmed_report_count + 1,"
           " trust_weight = CASE WHEN (confirmed_report_count + 1) %% %s = 0"
           " AND trust_weight BETWEEN 1 AND %s THEN trust_weight + 1 ELSE trust_weight END,"
           " updated_at = now() WHERE uuid = %s",
           (CONFIRMS_PER_BONUS, MAX_TRUST - 1, report["account_uuid"]))


def respond(tx, account, report_uuid, data):
    report_uuid = v.uuid(report_uuid, "report_uuid")
    kind = v.choice(data.get("kind"), "kind", ("confirm", "dispute", "flag"))
    if not account["consented_at"]:
        raise ApiError(Op.CONSENT_REQUIRED)
    lock(tx, "report:" + report_uuid)
    report = tx.one("SELECT * FROM public.report WHERE uuid = %s AND archived_at IS NULL",
                    (report_uuid,))
    if not report:
        raise ApiError(Op.NOT_FOUND)
    mine = {row["kind"] for row in tx.all(
        "SELECT kind FROM public.report_response WHERE report_uuid = %s"
        " AND account_uuid = %s AND archived_at IS NULL", (report_uuid, account["uuid"]))}
    result = {"report_uuid": report_uuid, "kind": kind}
    if kind in mine:
        return result, Op.ALREADY_DONE
    if report["status"] != "published":
        raise ApiError(Op.NOT_FOUND)
    if kind != "flag":
        if report["account_uuid"] == account["uuid"]:
            raise ApiError(Op.OWN_REPORT)
        if mine & {"confirm", "dispute"}:
            raise ApiError(Op.CONFLICT)
        age = datetime.now(timezone.utc) - report["reported_at"]
        if age > quality.WINDOWS[report["type"]]:
            raise ApiError(Op.REPORT_STALE)

    tx.run("INSERT INTO public.report_response (uuid, report_uuid, account_uuid, kind,"
           " trust_weight, created_by, created_at, updated_at)"
           " VALUES (%s, %s, %s, %s, %s, %s, now(), now())",
           (str(uuid.uuid4()), report_uuid, account["uuid"], kind,
            account["trust_weight"], account["uuid"]))

    if kind == "flag":
        enqueue(tx, report_uuid, "flagged")
    elif kind == "dispute":
        count = tx.one("SELECT count(DISTINCT account_uuid) AS n FROM public.report_response"
                       " WHERE report_uuid = %s AND kind = 'dispute' AND archived_at IS NULL",
                       (report_uuid,))
        if count["n"] >= 2:
            enqueue(tx, report_uuid, "disputed")
    else:
        if account["trust_weight"] > 0:
            _reward(tx, report)
        quality.recompute(tx, report)
    return result, Op.SAVED
