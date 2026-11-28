"""Append-only log of moderator and administrator actions."""
import json
import uuid

from .codes import Op
from .http import ApiError
from .paging import page


def record(tx, actor, action, entity_type, entity_uuid, detail=None, action_uuid=None):
    """Write one entry. Returns False when action_uuid was already used for the
    same action, which means the request is a replay and must change nothing.
    """
    action_uuid = action_uuid or str(uuid.uuid4())
    inserted = tx.run(
        "INSERT INTO public.audit_log"
        " (uuid, actor_uuid, actor_role, action, entity_type, entity_uuid, detail)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb) ON CONFLICT (uuid) DO NOTHING",
        (action_uuid, actor["uuid"], actor["role"], action, entity_type, entity_uuid,
         json.dumps(detail, default=str) if detail is not None else None))
    if inserted:
        return True
    previous = tx.one("SELECT actor_uuid, action, entity_uuid FROM public.audit_log"
                      " WHERE uuid = %s", (action_uuid,))
    if (previous["actor_uuid"], previous["action"], previous["entity_uuid"]) != (
            actor["uuid"], action, entity_uuid):
        raise ApiError(Op.CONFLICT)
    return False


def entries(tx, args):
    return page(tx, args,
                "SELECT uuid, actor_uuid, actor_role, action, entity_type, entity_uuid, detail,"
                " created_at FROM public.audit_log", [], [],
                [("created_at", "timestamptz"), ("uuid", "uuid")])
