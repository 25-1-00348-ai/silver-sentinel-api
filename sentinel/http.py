"""Response envelope, error handling, JSON encoding and CORS."""
import logging
from datetime import date, datetime, time
from decimal import Decimal

import psycopg
from flask import jsonify, request
from werkzeug.exceptions import HTTPException

from .codes import Op

log = logging.getLogger("sentinel")


class ApiError(Exception):
    def __init__(self, op, data=None):
        super().__init__(op.code)
        self.op = op
        self.data = data


def reply(data=None, op=Op.OK):
    body = {"data": data, "feedback": {"opCode": op.code, "message": op.message}}
    return jsonify(body), op.status


def _encode(value):
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return f"{value:.2f}" if value.as_tuple().exponent >= -2 else str(value)
    raise TypeError(f"Cannot encode {type(value).__name__}")


def _database_error(error):
    if isinstance(error, psycopg.errors.UniqueViolation):
        return Op.CONFLICT
    if isinstance(error, (psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable)):
        return Op.TIMEOUT
    if isinstance(error, (psycopg.DataError, psycopg.IntegrityError)):
        return Op.INVALID_INPUT
    if isinstance(error, psycopg.OperationalError):
        return Op.UNAVAILABLE
    return Op.SERVER_ERROR


def install(app, allowed_origins):
    app.json.default = _encode
    app.url_map.strict_slashes = False

    @app.errorhandler(ApiError)
    def api_error(error):
        return reply(error.data, error.op)

    @app.errorhandler(psycopg.Error)
    def database_error(error):
        log.exception("Database error on %s %s", request.method, request.path)
        return reply(op=_database_error(error))

    @app.errorhandler(HTTPException)
    def http_error(error):
        by_status = {404: Op.NOT_FOUND, 405: Op.METHOD_NOT_ALLOWED, 413: Op.TOO_LARGE}
        return reply(op=by_status.get(error.code, Op.INVALID_INPUT))

    @app.errorhandler(Exception)
    def unexpected(error):
        log.exception("Unhandled error on %s %s", request.method, request.path)
        return reply(op=Op.SERVER_ERROR)

    @app.after_request
    def cors(response):
        origin = request.headers.get("Origin")
        response.headers.add("Vary", "Origin")
        if origin in allowed_origins:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
            response.headers["Access-Control-Max-Age"] = "600"
        return response
