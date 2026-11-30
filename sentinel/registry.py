"""The table registry: what each table holds, its parents, and who may touch it.

Sync routes, admin resources and the access checks are generated from this. To
add a table: add one entry (parents before children) and a migration that gives
it uuid, server_updated_at and, if clients may write it, updated_at and
archived_at (and lists it in ss_sync_push).

Not listed: schema_version, which has no uuid and is not product data.
"""
from dataclasses import dataclass, field

from . import validate as v

ROLES = ("contributor", "moderator", "admin", "system_admin")
ADMINS = ("admin", "system_admin")
STAFF = ("moderator", *ADMINS)

# Read scopes: "all" rows, or "own" rows (those whose owner column is the account).
EVERYONE = dict.fromkeys(ROLES, "all")
OWN = dict.fromkeys(ROLES, "own")
OWN_OR_STAFF = {"contributor": "own", **dict.fromkeys(STAFF, "all")}
STAFF_ONLY = dict.fromkeys(STAFF, "all")
ADMIN_ONLY = dict.fromkeys(ADMINS, "all")
SYSADMIN_ONLY = {"system_admin": "all"}

STAMPS = ("created_at", "updated_at", "archived_at", "server_updated_at")


@dataclass(frozen=True)
class Column:
    parse: object  # (value, field name) -> clean value
    optional: bool = False


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple  # readable columns besides uuid and the stamps
    read: dict  # role -> "all" | "own"; a missing role may not read
    parents: dict = field(default_factory=dict)  # column -> parent table
    writable: dict = field(default_factory=dict)  # column -> Column, for push
    write: tuple = ()  # roles that may push; empty: written only by the server
    owner: str = ""  # column holding the owning account's uuid
    private: tuple = ()  # columns shown only to the row's owner
    soft_delete: bool = True
    stamps: tuple = STAMPS
    slug: str = ""  # also served at /api/admin/<slug>
    where: tuple = ()  # (operator, column, value) applied to every read

    def selected(self):
        extra = ("created_by",) if self.writable else ()
        return tuple(dict.fromkeys(("uuid", *self.columns, *extra, *self.stamps)))


def _rank(value, name):
    return v.integer(value, name)


def _choice(*options):
    return lambda value, name: v.choice(value, name, options)


def _latitude(value, name):
    return v.number(value, name, -90, 90)


def _longitude(value, name):
    return v.number(value, name, -180, 180)


def _long_text(value, name):
    return v.text(value, name, 2000)


def _reference(name, writable, parents=None, slug="", read=EVERYONE, write=ADMINS):
    """An administrator-managed table."""
    return Table(name, tuple(writable), read, parents or {}, writable, write, slug=slug)


R, O = False, True  # required, optional

_ALL = (
    Table("account",
          ("email", "display_name", "role", "status", "suspension_reason", "suspended_at",
           "trust_weight", "confirmed_report_count", "locale", "consented_at",
           "privacy_notice_version", "deletion_requested_at"),
          OWN_OR_STAFF, owner="uuid",  # google_sub is never returned
          private=("email", "display_name", "locale", "consented_at",
                   "privacy_notice_version", "deletion_requested_at")),
    _reference("bus_type", {"name": Column(v.text), "rank": Column(_rank, O)},
               slug="bus-types"),
    _reference("route", {
        "code": Column(v.text), "name": Column(v.text), "origin_name": Column(v.text),
        "destination_name": Column(v.text), "is_active": Column(v.boolean),
        "rank": Column(_rank, O)}, slug="routes"),
    _reference("stop", {
        "name": Column(v.text), "latitude": Column(_latitude),
        "longitude": Column(_longitude)}, slug="stops"),
    _reference("route_stop", {
        "route_uuid": Column(v.uuid), "stop_uuid": Column(v.uuid), "rank": Column(_rank)},
        {"route_uuid": "route", "stop_uuid": "stop"}, slug="route-stops"),
    _reference("baseline_schedule", {
        "route_uuid": Column(v.uuid), "stop_uuid": Column(v.uuid, O),
        "bus_type_uuid": Column(v.uuid, O),
        "day_type": Column(_choice("weekday", "saturday", "sunday_holiday")),
        "departure_time": Column(v.clock)},
        {"route_uuid": "route", "stop_uuid": "stop", "bus_type_uuid": "bus_type"},
        slug="schedules"),
    _reference("baseline_fare", {
        "route_uuid": Column(v.uuid), "bus_type_uuid": Column(v.uuid),
        "origin_stop_uuid": Column(v.uuid), "destination_stop_uuid": Column(v.uuid),
        "regular_amount": Column(v.money), "discounted_amount": Column(v.money, O)},
        {"route_uuid": "route", "bus_type_uuid": "bus_type", "origin_stop_uuid": "stop",
         "destination_stop_uuid": "stop"}, slug="fares"),
    Table("report",
          ("type", "route_uuid", "stop_uuid", "bus_type_uuid", "account_uuid", "arrival_status",
           "occupancy_level", "fare_origin_stop_uuid", "fare_destination_stop_uuid",
           "fare_amount", "fare_class", "location_verified", "trust_weight", "status",
           "hidden_at", "reported_at"),
          OWN_OR_STAFF, owner="account_uuid",
          parents={"route_uuid": "route", "stop_uuid": "stop", "bus_type_uuid": "bus_type",
                   "account_uuid": "account"}),
    Table("report_response", ("report_uuid", "account_uuid", "kind", "trust_weight"),
          OWN_OR_STAFF, owner="account_uuid",
          parents={"report_uuid": "report", "account_uuid": "account"}),
    Table("current_value",
          ("type", "route_uuid", "stop_uuid", "bus_type_uuid", "arrival_status",
           "occupancy_level", "fare_origin_stop_uuid", "fare_destination_stop_uuid",
           "fare_regular_amount", "fare_discounted_amount", "confidence_score", "confidence",
           "source", "source_report_uuid", "last_reported_at", "expires_at"),
          EVERYONE, parents={"route_uuid": "route", "stop_uuid": "stop",
                             "bus_type_uuid": "bus_type"}),
    Table("moderation_item",
          ("report_uuid", "reason", "decision", "decided_by", "decided_at", "due_at"),
          STAFF_ONLY, parents={"report_uuid": "report"}),
    Table("favorite", ("account_uuid", "target_type", "route_uuid", "stop_uuid"), OWN,
          owner="account_uuid", parents={"route_uuid": "route", "stop_uuid": "stop"},
          writable={"target_type": Column(_choice("route", "stop")),
                    "route_uuid": Column(v.uuid, O), "stop_uuid": Column(v.uuid, O)},
          write=ROLES),
    Table("audit_log",
          ("actor_uuid", "actor_role", "action", "entity_type", "entity_uuid", "detail"),
          STAFF_ONLY, soft_delete=False, stamps=("created_at", "server_updated_at")),
    _reference("app_setting", {
        "feature": Column(v.text), "name": Column(v.text), "value": Column(_long_text)},
        slug="settings", read=SYSADMIN_ONLY, write=("system_admin",)),
    Table("analytics_daily", ("day", "route_uuid", "metric", "value", "report_count"),
          ADMIN_ONLY, parents={"route_uuid": "route"}, soft_delete=False,
          stamps=("created_at", "server_updated_at"),
          where=(("gte", "report_count", 5),)),  # aggregation threshold
)

TABLES = {table.name: table for table in _ALL}
BY_SLUG = {table.slug: table for table in _ALL if table.slug}
