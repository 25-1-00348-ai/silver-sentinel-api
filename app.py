"""Routes only. Logic lives in the sentinel package."""
import logging

from flask import Flask, request

from sentinel import (account, admin, audit, auth, catalog, config, moderation, reports,
                      responses, retention)
from sentinel import validate as v
from sentinel.codes import Op
from sentinel.db import Database
from sentinel.http import install, reply


def create_app(settings=None, database=None):
    settings = settings or config.load()
    logging.basicConfig(level=settings["LOG_LEVEL"])
    db = database or Database(settings["DATABASE_URL"])
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 256 * 1024
    install(app, settings["ALLOWED_ORIGINS"])

    def public(handler, *extra):
        with db.transaction() as tx:
            data = handler(tx, *extra, request.args)
        return reply(data)

    def signed_in(action, roles=auth.CONTRIBUTORS, active=True):
        """Run action(tx, user) in one transaction; it returns (data, op)."""
        header = request.headers.get("Authorization")
        auth.read_token(header, settings["SESSION_SECRET"])  # fail before connecting
        with db.transaction() as tx:
            user = auth.session(tx, header, settings, roles, active)
            data, op = action(tx, user)
        return reply(data, op)  # only after the commit succeeded

    @app.get("/api/health")
    def health():
        return reply({"status": "ok"})

    # Public browsing
    @app.get("/api/bus-types")
    def bus_types():
        return public(catalog.bus_types)

    @app.get("/api/routes")
    def routes():
        return public(catalog.routes)

    @app.get("/api/stops")
    def stops():
        return public(catalog.stops)

    @app.get("/api/routes/<route_uuid>/stops")
    def route_stops(route_uuid):
        return public(catalog.route_stops, route_uuid)

    @app.get("/api/routes/<route_uuid>/schedules")
    def schedules(route_uuid):
        return public(catalog.schedules, route_uuid)

    @app.get("/api/routes/<route_uuid>/fares")
    def fares(route_uuid):
        return public(catalog.fares, route_uuid)

    @app.get("/api/routes/<route_uuid>/live")
    def live(route_uuid):
        return public(catalog.live, route_uuid)

    # The signed-in user (suspended users may still read, and delete their account)
    @app.get("/api/me")
    def me():
        return signed_in(lambda tx, u: (account.profile(u, settings), Op.OK), active=False)

    @app.patch("/api/me")
    def update_me():
        return signed_in(lambda tx, u: account.set_locale(tx, u, v.body(request)))

    @app.post("/api/me/consent")
    def consent():
        return signed_in(lambda tx, u: account.consent(tx, u, v.body(request)))

    @app.post("/api/me/deletion")
    def delete_me():
        return signed_in(account.request_deletion, active=False)

    @app.get("/api/me/favorites")
    def favorites():
        return signed_in(lambda tx, u: (account.favorites(tx, u, request.args), Op.OK))

    @app.post("/api/me/favorites")
    def add_favorite():
        return signed_in(lambda tx, u: account.add_favorite(tx, u, v.body(request)))

    @app.delete("/api/me/favorites/<favorite_uuid>")
    def remove_favorite(favorite_uuid):
        return signed_in(lambda tx, u: account.remove_favorite(tx, u, favorite_uuid))

    # Contributing
    @app.post("/api/reports")
    def submit_report():
        return signed_in(lambda tx, u: reports.submit(tx, u, v.body(request)))

    @app.post("/api/reports/<report_uuid>/responses")
    def respond(report_uuid):
        return signed_in(lambda tx, u: responses.respond(tx, u, report_uuid, v.body(request)))

    # Moderation
    def moderator(action):
        return signed_in(action, auth.MODERATORS)

    @app.get("/api/moderation/queue")
    def queue():
        return moderator(lambda tx, u: (moderation.queue(tx, request.args), Op.OK))

    @app.post("/api/moderation/queue/<item_uuid>/decision")
    def decide(item_uuid):
        return moderator(lambda tx, u: moderation.decide(tx, u, item_uuid, v.body(request)))

    @app.get("/api/moderation/contributors")
    def contributors():
        return moderator(lambda tx, u: (moderation.contributors(tx, request.args), Op.OK))

    @app.post("/api/moderation/contributors/<account_uuid>/suspend")
    def suspend(account_uuid):
        return moderator(lambda tx, u: moderation.set_status(
            tx, u, account_uuid, v.body(request), suspend=True))

    @app.post("/api/moderation/contributors/<account_uuid>/reinstate")
    def reinstate(account_uuid):
        return moderator(lambda tx, u: moderation.set_status(
            tx, u, account_uuid, v.body(request), suspend=False))

    @app.get("/api/moderation/audit-log")
    def audit_log():
        return moderator(lambda tx, u: (audit.entries(tx, request.args), Op.OK))

    # Administration (settings are System Administrator only)
    def roles_for(resource):
        return ("system_admin",) if resource == "settings" else auth.ADMINS

    @app.get("/api/admin/analytics")
    def analytics():
        return signed_in(lambda tx, u: (admin.analytics(tx, request.args), Op.OK), auth.ADMINS)

    @app.post("/api/admin/reports/<report_uuid>/confirm-fare")
    def confirm_fare(report_uuid):
        return signed_in(lambda tx, u: moderation.confirm_fare(
            tx, u, report_uuid, v.body(request)), auth.ADMINS)

    @app.get("/api/admin/<resource>")
    def admin_list(resource):
        return signed_in(lambda tx, u: (admin.listing(tx, resource, request.args), Op.OK),
                         roles_for(resource))

    @app.post("/api/admin/<resource>")
    def admin_write(resource):
        return signed_in(lambda tx, u: admin.write(tx, u, resource, admin.read_items(request)),
                         roles_for(resource))

    # Scheduled by vercel.json
    @app.get("/api/cron/retention")
    def retention_job():
        retention.check_secret(request.headers.get("Authorization"), settings["CRON_SECRET"])
        with db.transaction() as tx:
            data = retention.run(tx)
        return reply(data)

    return app


app = create_app()

if __name__ == "__main__":
    app.run(port=5000)
