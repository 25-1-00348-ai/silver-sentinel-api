"""Every database call goes through here, and through supabase_client.

Reads are table queries. Writes needing several steps are Postgres functions
(migration v1.0.1), so each stays one atomic transaction.
"""
from datetime import datetime, timezone

import supabase_client

from .codes import Op


def table(name):
    return supabase_client.get_supabase(require_server_key=True).table(name)


def live_table(name, columns):
    """A select on rows that are not archived."""
    return table(name).select(columns).is_("archived_at", "null")


def rows(query):
    return query.execute().data


def first(query):
    found = rows(query.limit(1))
    return found[0] if found else None


def rpc(function, **params):
    client = supabase_client.get_supabase(require_server_key=True)
    return client.rpc(function, params).execute().data


def write_rpc(function, **params):
    """Call a write function that answers {"result": "SAVED" | "ALREADY_DONE"}."""
    return Op[rpc(function, **params)["result"]]


def now():
    return datetime.now(timezone.utc).isoformat()
