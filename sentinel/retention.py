"""Daily job: keep aggregates, then purge in small batches.

Safe to run repeatedly. Anything left over is handled by the next run.
Days are UTC.
"""
import hmac

from .codes import Op
from .http import ApiError

BATCH = 500
ACCOUNT_BATCH = 20


def check_secret(header, secret):
    if not secret or not hmac.compare_digest((header or "").encode(),
                                             f"Bearer {secret}".encode()):
        raise ApiError(Op.UNAUTHENTICATED)


def _aggregate(tx):
    """Write per-route and system-wide metrics for the last 7 finished days."""
    metrics = (
        ("reports", "count(*)"),
        ("daily_active_users", "count(DISTINCT r.account_uuid)"),  # reporters only
        ("hidden_report_rate", "avg((r.status = 'hidden')::int)"),
        ("confirmation_rate",
         "avg((EXISTS (SELECT 1 FROM public.report_response x WHERE x.report_uuid = r.uuid"
         " AND x.kind = 'confirm' AND x.archived_at IS NULL))::int)"),
    )
    written = 0
    for metric, expression in metrics:
        for route, group in (("r.route_uuid", "1, r.route_uuid"), ("NULL::uuid", "1")):
            written += tx.run(
                "INSERT INTO public.analytics_daily"
                " (uuid, day, route_uuid, metric, value, report_count)"
                " SELECT gen_random_uuid(), s.day, s.route_uuid, s.metric, s.value, s.n FROM ("
                " SELECT (r.reported_at AT TIME ZONE 'UTC')::date AS day,"
                f" {route} AS route_uuid, '{metric}' AS metric,"
                f" {expression} AS value, count(*) AS n FROM public.report r"
                " WHERE (r.reported_at AT TIME ZONE 'UTC')::date"
                " BETWEEN (now() AT TIME ZONE 'UTC')::date - 7"
                " AND (now() AT TIME ZONE 'UTC')::date - 1"
                f" GROUP BY {group}) s ON CONFLICT DO NOTHING")
    return written


def _purge(tx, table, condition):
    return tx.run(f"DELETE FROM public.{table} WHERE id IN"
                  f" (SELECT id FROM public.{table} WHERE {condition} LIMIT {BATCH})")


def _delete_accounts(tx):
    rows = tx.all("SELECT uuid FROM public.account WHERE deletion_requested_at IS NOT NULL"
                  " ORDER BY deletion_requested_at LIMIT %s", (ACCOUNT_BATCH,))
    ids = [row["uuid"] for row in rows]
    if not ids:
        return 0
    mine = "SELECT uuid FROM public.report WHERE account_uuid = ANY(%s::uuid[])"
    tx.run("DELETE FROM public.report_response WHERE account_uuid = ANY(%s::uuid[])"
           f" OR report_uuid IN ({mine})", (ids, ids))
    tx.run(f"DELETE FROM public.moderation_item WHERE report_uuid IN ({mine})", (ids,))
    for table in ("report", "favorite"):
        tx.run(f"DELETE FROM public.{table} WHERE account_uuid = ANY(%s::uuid[])", (ids,))
    return tx.run("DELETE FROM public.account WHERE uuid = ANY(%s::uuid[])", (ids,))


def run(tx):
    aggregated = _aggregate(tx)
    old = "reported_at < now() - interval '90 days'"
    old_reports = f"report_uuid IN (SELECT uuid FROM public.report WHERE {old})"
    return {
        "aggregated": aggregated,
        "responses": _purge(tx, "report_response", old_reports),
        "moderation_items": _purge(tx, "moderation_item", old_reports),
        "reports": _purge(tx, "report", old),
        "audit_entries": _purge(tx, "audit_log", "created_at < now() - interval '1 year'"),
        "accounts": _delete_accounts(tx),
    }
