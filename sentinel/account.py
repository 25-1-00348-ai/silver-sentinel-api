"""The signed-in user's profile, consent, favorites and deletion request."""
from . import validate as v
from .codes import Op
from .http import ApiError
from .paging import page

PROFILE = ("uuid", "display_name", "role", "status", "suspension_reason", "locale",
           "consented_at", "privacy_notice_version", "deletion_requested_at")


def profile(account, settings):
    data = {name: account[name] for name in PROFILE}
    if account["status"] == "suspended":
        data["appeal_email"] = settings["APPEAL_EMAIL"] or None
    return data


def set_locale(tx, account, data):
    locale = v.choice(data.get("locale"), "locale", ("en", "fil", "ceb"))
    changed = tx.run("UPDATE public.account SET locale = %s, updated_at = now()"
                     " WHERE uuid = %s AND locale <> %s", (locale, account["uuid"], locale))
    return {"locale": locale}, Op.SAVED if changed else Op.ALREADY_DONE


def consent(tx, account, data):
    version = v.text(data.get("privacy_notice_version"), "privacy_notice_version", 50)
    changed = tx.run(
        "UPDATE public.account SET consented_at = now(), privacy_notice_version = %s,"
        " updated_at = now() WHERE uuid = %s AND privacy_notice_version IS DISTINCT FROM %s",
        (version, account["uuid"], version))
    return {"privacy_notice_version": version}, Op.SAVED if changed else Op.ALREADY_DONE


def request_deletion(tx, account):
    changed = tx.run("UPDATE public.account SET deletion_requested_at = now(),"
                     " updated_at = now() WHERE uuid = %s AND deletion_requested_at IS NULL",
                     (account["uuid"],))
    return None, Op.SAVED if changed else Op.ALREADY_DONE


def favorites(tx, account, args):
    return page(tx, args,
                "SELECT uuid, target_type, route_uuid, stop_uuid FROM public.favorite",
                ["account_uuid = %s", "archived_at IS NULL"], [account["uuid"]],
                [("uuid", "uuid")])


def add_favorite(tx, account, data):
    favorite_uuid = v.uuid(data.get("uuid"), "uuid")
    kind = v.choice(data.get("target_type"), "target_type", ("route", "stop"))
    target = v.uuid(data.get("target_uuid"), "target_uuid")
    if not tx.one(f"SELECT 1 AS ok FROM public.{kind} WHERE uuid = %s AND archived_at IS NULL",
                  (target,)):
        raise ApiError(Op.NOT_FOUND)
    # A replay of an add that was later removed keeps its uuid, so it stays removed.
    added = tx.run(
        f"INSERT INTO public.favorite (uuid, account_uuid, target_type, {kind}_uuid,"
        " created_by, created_at, updated_at) VALUES (%s, %s, %s, %s, %s, now(), now())"
        " ON CONFLICT DO NOTHING",
        (favorite_uuid, account["uuid"], kind, target, account["uuid"]))
    if added:
        return {"uuid": favorite_uuid}, Op.SAVED
    existing = tx.one(
        "SELECT uuid FROM public.favorite WHERE account_uuid = %s AND"
        f" (uuid = %s OR ({kind}_uuid = %s AND archived_at IS NULL)) LIMIT 1",
        (account["uuid"], favorite_uuid, target))
    if not existing:
        raise ApiError(Op.CONFLICT)
    return {"uuid": existing["uuid"]}, Op.ALREADY_DONE


def remove_favorite(tx, account, favorite_uuid):
    favorite_uuid = v.uuid(favorite_uuid, "favorite_uuid")
    changed = tx.run(
        "UPDATE public.favorite SET archived_at = now(), updated_at = now()"
        " WHERE uuid = %s AND account_uuid = %s AND archived_at IS NULL",
        (favorite_uuid, account["uuid"]))
    return {"uuid": favorite_uuid}, Op.SAVED if changed else Op.ALREADY_DONE
