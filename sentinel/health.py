"""One light query that proves the key, the connection and the schema."""
from .db import first, table


def check():
    first(table("schema_version").select("version"))
    return {"status": "ok", "database": "ok"}
