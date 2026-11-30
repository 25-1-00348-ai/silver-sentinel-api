"""The one registry of operation codes: (opCode, HTTP status, client message).

Messages are plain and safe to show to users. Never put exception text in them.
"""
from enum import Enum


class Op(Enum):
    OK = ("OK", 200, "Done.")
    SAVED = ("SAVED", 200, "Saved.")
    ALREADY_DONE = ("ALREADY_DONE", 200, "This was already done.")

    PARTLY_SAVED = ("PARTLY_SAVED", 200, "Some items were not saved.")
    # Per-row outcomes of a sync push.
    STALE_WRITE = ("STALE_WRITE", 409, "A newer version is already saved.")
    PARENT_MISSING = ("PARENT_MISSING", 409, "Something this item depends on is not here yet.")
    NOT_PUSHABLE = ("NOT_PUSHABLE", 403, "These records cannot be changed this way.")

    INVALID_INPUT = ("INVALID_INPUT", 400, "Some of the information sent is not valid.")
    UNAUTHENTICATED = ("UNAUTHENTICATED", 401, "Please sign in to continue.")
    FORBIDDEN = ("FORBIDDEN", 403, "You are not allowed to do this.")
    # Deliberately not an authentication failure: the web app must not sign the user out.
    WEB_ONLY = ("WEB_ONLY", 403, "This is only available through the website.")
    SUSPENDED = ("SUSPENDED", 403, "Your account is suspended.")
    CONSENT_REQUIRED = ("CONSENT_REQUIRED", 403, "Please accept the privacy notice first.")
    DELETION_PENDING = ("DELETION_PENDING", 403, "This account is scheduled for deletion.")
    NOT_FOUND = ("NOT_FOUND", 404, "We could not find that.")
    METHOD_NOT_ALLOWED = ("METHOD_NOT_ALLOWED", 405, "That action is not supported here.")
    CONFLICT = ("CONFLICT", 409, "This conflicts with something already saved.")
    TOO_LARGE = ("TOO_LARGE", 413, "That request is too large. Send fewer items.")

    OWN_REPORT = ("OWN_REPORT", 422, "You cannot confirm or dispute your own report.")
    REPORT_STALE = ("REPORT_STALE", 422, "This report is too old.")
    LOCATION_INACCURATE = ("LOCATION_INACCURATE", 422,
                           "Your location is not accurate enough. Try again or pick your stop.")
    TOO_FAR = ("TOO_FAR", 422, "You are too far from this route to report on it.")
    RATE_LIMITED = ("RATE_LIMITED", 429, "You have reported this recently. Please wait.")
    DAILY_LIMIT = ("DAILY_LIMIT", 429, "You have reached today's report limit.")

    SERVER_ERROR = ("SERVER_ERROR", 500, "Something went wrong. Please try again.")
    UNAVAILABLE = ("UNAVAILABLE", 503, "The service is unavailable. Please try again.")
    TIMEOUT = ("TIMEOUT", 503, "That took too long. Please try again.")

    def __init__(self, code, status, message):
        self.code = code
        self.status = status
        self.message = message
