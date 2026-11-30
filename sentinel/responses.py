"""Confirm ("Still true"), dispute ("Wrong") and flag."""
from . import validate as v
from .codes import Op
from .db import write_rpc
from .http import ApiError


def respond(account, report_uuid, data):
    report_uuid = v.uuid(report_uuid, "report_uuid")
    kind = v.choice(data.get("kind"), "kind", ("confirm", "dispute", "flag"))
    if not account["consented_at"]:
        raise ApiError(Op.CONSENT_REQUIRED)
    op = write_rpc("ss_respond", p_account=account["uuid"], p_report=report_uuid, p_kind=kind)
    return {"report_uuid": report_uuid, "kind": kind}, op
