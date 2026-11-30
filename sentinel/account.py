"""The signed-in user's profile, consent, favorites and deletion request."""
from postgrest.exceptions import APIError

from . import validate as v
from .catalog import quoted
from .codes import Op
from .db import first, live_table, now, rows, table
from .http import ApiError
from .paging import page

PROFILE = ("uuid", "display_name", "role", "status", "suspension_reason", "locale",
           "consented_at", "privacy_notice_version", "deletion_requested_at")


def profile(account, settings):
    data = {name: account[name] for name in PROFILE}
    if account["status"] == "suspended":
        data["appeal_email"] = settings["APPEAL_EMAIL"] or None
    return data


def _changed(query):
    """Run a guarded update: no matching row means it was already done."""
    return Op.SAVED if rows(query) else Op.ALREADY_DONE


def set_locale(account, data):
    locale = v.choice(data.get("locale"), "locale", ("en", "fil", "ceb"))
    op = _changed(table("account").update({"locale": locale, "updated_at": now()})
                  .eq("uuid", account["uuid"]).neq("locale", locale))
    return {"locale": locale}, op


def consent(account, data):
    version = v.text(data.get("privacy_notice_version"), "privacy_notice_version", 50)
    op = _changed(
        table("account")
        .update({"consented_at": now(), "privacy_notice_version": version, "updated_at": now()})
        .eq("uuid", account["uuid"])
        .or_(f"privacy_notice_version.is.null,privacy_notice_version.neq.{quoted(version)}"))
    return {"privacy_notice_version": version}, op


def request_deletion(account):
    op = _changed(table("account")
                  .update({"deletion_requested_at": now(), "updated_at": now()})
                  .eq("uuid", account["uuid"]).is_("deletion_requested_at", "null"))
    return None, op


def favorites(account, args):
    return page(args, live_table("favorite", "uuid,target_type,route_uuid,stop_uuid")
                .eq("account_uuid", account["uuid"]), "uuid")


def add_favorite(account, data):
    favorite_uuid = v.uuid(data.get("uuid"), "uuid")
    kind = v.choice(data.get("target_type"), "target_type", ("route", "stop"))
    target = v.uuid(data.get("target_uuid"), "target_uuid")
    if not first(live_table(kind, "uuid").eq("uuid", target)):
        raise ApiError(Op.NOT_FOUND)
    stamp = now()
    try:
        table("favorite").insert({
            "uuid": favorite_uuid, "account_uuid": account["uuid"], "target_type": kind,
            f"{kind}_uuid": target, "created_by": account["uuid"],
            "created_at": stamp, "updated_at": stamp}).execute()
        return {"uuid": favorite_uuid}, Op.SAVED
    except APIError as error:
        if error.code != "23505":  # unique violation
            raise
    # A replay of an add that was later removed keeps its uuid, so it stays removed.
    existing = first(table("favorite").select("uuid").eq("account_uuid", account["uuid"])
                     .eq("uuid", favorite_uuid)) or first(
        live_table("favorite", "uuid").eq("account_uuid", account["uuid"])
        .eq(f"{kind}_uuid", target))
    if not existing:
        raise ApiError(Op.CONFLICT)
    return {"uuid": existing["uuid"]}, Op.ALREADY_DONE


def remove_favorite(account, favorite_uuid):
    favorite_uuid = v.uuid(favorite_uuid, "favorite_uuid")
    op = _changed(table("favorite").update({"archived_at": now(), "updated_at": now()})
                  .eq("uuid", favorite_uuid).eq("account_uuid", account["uuid"])
                  .is_("archived_at", "null"))
    return {"uuid": favorite_uuid}, op
