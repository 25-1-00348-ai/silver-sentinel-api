"""Response envelope, error handling, JSON encoding and CORS."""
import logging

import httpx
from flask import jsonify, request
from postgrest.exceptions import APIError
from werkzeug.exceptions import HTTPException

from supabase_client import SupabaseConfigError, start_budget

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


def _database_error(error):
    code = str(error.code or "")
    if code == "P0001":  # raised on purpose by our functions, with an opCode
        return Op.__members__.get(error.message, Op.SERVER_ERROR)
    if code == "23505":
        return Op.CONFLICT
    if code in ("57014", "55P03"):
        return Op.TIMEOUT
    if code.startswith(("22", "23")):
        return Op.INVALID_INPUT
    return Op.SERVER_ERROR


def install(app, allowed_origins):
    app.url_map.strict_slashes = False
    app.before_request(start_budget)

    @app.errorhandler(ApiError)
    def api_error(error):
        return reply(error.data, error.op)

    @app.errorhandler(SupabaseConfigError)
    def config_error(error):
        log.error("Supabase is not configured: %s", error)
        return reply(op=Op.UNAVAILABLE)

    @app.errorhandler(APIError)
    def database_error(error):
        if error.code != "P0001":
            log.exception("Database error on %s %s", request.method, request.path)
        return reply(op=_database_error(error))

    @app.errorhandler(httpx.HTTPError)
    def transport_error(error):
        log.exception("Database unreachable on %s %s", request.method, request.path)
        return reply(op=Op.TIMEOUT if isinstance(error, httpx.TimeoutException)
                     else Op.UNAVAILABLE)

    @app.errorhandler(ImportError)
    def import_error(error):
        log.exception("A library could not be loaded")
        return reply(op=Op.UNAVAILABLE)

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
