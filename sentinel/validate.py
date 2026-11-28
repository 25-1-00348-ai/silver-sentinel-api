"""Input checks. Every failure is INVALID_INPUT naming the field."""
import math
import uuid as uuidlib
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation

from .codes import Op
from .http import ApiError


def invalid(field):
    return ApiError(Op.INVALID_INPUT, {"field": field})


def body(request):
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise invalid("body")
    return value


def uuid(value, field):
    try:
        return str(uuidlib.UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise invalid(field) from None


def text(value, field, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise invalid(field)
    return value.strip()


def choice(value, field, options):
    if not isinstance(value, str) or value not in options:
        raise invalid(field)
    return value


def integer(value, field, low=0, high=2**31 - 1):
    if isinstance(value, str):
        try:
            value = int(value)
        except ValueError:
            raise invalid(field) from None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise invalid(field)
    return value


def number(value, field, low, high):
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            raise invalid(field) from None
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not low <= value <= high):
        raise invalid(field)
    return float(value)


def boolean(value, field):
    if value in (True, "true"):
        return True
    if value in (False, "false"):
        return False
    raise invalid(field)


def money(value, field):
    if isinstance(value, bool):
        raise invalid(field)
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not 0 <= amount <= Decimal("999999.99"):
            raise invalid(field)
        rounded = amount.quantize(Decimal("0.01"))
    except InvalidOperation:
        raise invalid(field) from None
    if rounded != amount:
        raise invalid(field)
    return rounded


def clock(value, field):
    try:
        return time.fromisoformat(value).replace(tzinfo=None)
    except (ValueError, TypeError):
        raise invalid(field) from None


def day(value, field):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        raise invalid(field) from None


def timestamp(value, field):
    """ISO-8601 with a zone, no more than 5 minutes in the future."""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError, AttributeError):
        raise invalid(field) from None
    if parsed.tzinfo is None or parsed > datetime.now(timezone.utc) + timedelta(minutes=5):
        raise invalid(field)
    return parsed
