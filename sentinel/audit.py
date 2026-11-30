"""Reading the append-only log. Entries are written by the database functions."""
from .db import table
from .paging import page


def entries(args):
    return page(args, table("audit_log").select(
        "uuid,actor_uuid,actor_role,action,entity_type,entity_uuid,detail,created_at"),
        "created_at", "uuid")
