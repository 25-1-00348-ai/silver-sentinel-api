"""Routes only. Logic lives in the sentinel package."""
import logging

from flask import Flask, request

import supabase_client  # noqa: F401  (loads .env before settings are read)
from sentinel import (account, admin, audit, auth, catalog, config, google_token, health,
                      moderation, proxy, registry, reports, responses, retention, signin, sync)
from sentinel import validate as v
from sentinel.codes import Op
from sentinel.http import install, reply


def create_app(settings=None, verify_google=google_token.verify):
    settings = settings or config.load()
    logging.basicConfig(level=settings["LOG_LEVEL"])
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 256 * 1024
    install(app, settings["ALLOWED_ORIGINS"])
    proxy.install(app, settings)  # after install, so the time budget starts first

    def public(handler, *extra):
        return reply(handler(*extra, request.args))

    def signed_in(action, roles=auth.CONTRIBUTORS, active=True):
        """Run action(user); it returns (data, op)."""
        user = auth.session(request.headers.get("Authorization"), settings, roles, active)
        data, op = action(user)
        return reply(data, op)

    @app.get("/api/health")
    def health_check():
        return reply(health.check())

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

    # Sign-in (no token needed: the Google ID token is the proof)
    @app.post("/api/auth/google")
    def sign_in_with_google():
        return reply(*signin.google(v.body(request), settings, verify_google))

    # The signed-in user (suspended users may still read, and delete their account)
    @app.get("/api/me")
    def me():
        return signed_in(lambda u: (account.profile(u, settings), Op.OK), active=False)

    @app.patch("/api/me")
    def update_me():
        return signed_in(lambda u: account.set_locale(u, v.body(request)))

    @app.post("/api/me/consent")
    def consent():
        return signed_in(lambda u: account.consent(u, v.body(request)))

    @app.post("/api/me/deletion")
    def delete_me():
        return signed_in(account.request_deletion, active=False)

    @app.get("/api/me/favorites")
    def favorites():
        return signed_in(lambda u: (account.favorites(u, request.args), Op.OK))

    @app.post("/api/me/favorites")
    def add_favorite():
        return signed_in(lambda u: account.add_favorite(u, v.body(request)))

    @app.delete("/api/me/favorites/<favorite_uuid>")
    def remove_favorite(favorite_uuid):
        return signed_in(lambda u: account.remove_favorite(u, favorite_uuid))

    # Contributing
    @app.post("/api/reports")
    def submit_report():
        return signed_in(lambda u: reports.submit(u, v.body(request)))

    @app.post("/api/reports/<report_uuid>/responses")
    def respond(report_uuid):
        return signed_in(lambda u: responses.respond(u, report_uuid, v.body(request)))

    # Synchronization: one set of routes per registry table
    def add_sync_routes(name):
        def pull():
            return signed_in(lambda u: (
                sync.pull(name, u, proxy.is_web(settings), request.args), Op.OK))

        def count():
            return signed_in(lambda u: (
                sync.count(name, u, proxy.is_web(settings), request.args), Op.OK))

        def push():
            return signed_in(lambda u: sync.push(
                name, u, proxy.is_web(settings), v.body(request)))

        app.add_url_rule(f"/api/sync/{name}", f"pull_{name}", pull, methods=["GET"])
        app.add_url_rule(f"/api/sync/{name}/count", f"count_{name}", count, methods=["GET"])
        app.add_url_rule(f"/api/sync/{name}", f"push_{name}", push, methods=["POST"])

    for name in registry.TABLES:
        add_sync_routes(name)

    @app.get("/api/admin/sync/full")
    def full_sync():
        return signed_in(lambda u: (sync.full(u, request.args), Op.OK), auth.ADMINS)

    # Moderation
    def moderator(action):
        return signed_in(action, auth.MODERATORS)

    @app.get("/api/moderation/queue")
    def queue():
        return moderator(lambda u: (moderation.queue(request.args), Op.OK))

    @app.post("/api/moderation/queue/<item_uuid>/decision")
    def decide(item_uuid):
        return moderator(lambda u: moderation.decide(u, item_uuid, v.body(request)))

    @app.get("/api/moderation/low-confidence")
    def low_confidence():
        return moderator(lambda u: (moderation.low_confidence(request.args), Op.OK))

    @app.get("/api/moderation/contributors")
    def contributors():
        return moderator(lambda u: (moderation.contributors(request.args), Op.OK))

    @app.post("/api/moderation/contributors/<account_uuid>/suspend")
    def suspend(account_uuid):
        return moderator(lambda u: moderation.set_status(
            u, account_uuid, v.body(request), suspend=True))

    @app.post("/api/moderation/contributors/<account_uuid>/reinstate")
    def reinstate(account_uuid):
        return moderator(lambda u: moderation.set_status(
            u, account_uuid, v.body(request), suspend=False))

    @app.get("/api/moderation/audit-log")
    def audit_log():
        return moderator(lambda u: (audit.entries(request.args), Op.OK))

    # Administration (settings are System Administrator only)
    def roles_for(resource):
        return ("system_admin",) if resource == "settings" else auth.ADMINS

    @app.get("/api/admin/analytics")
    def analytics():
        return signed_in(lambda u: (admin.analytics(request.args), Op.OK), auth.ADMINS)

    @app.post("/api/admin/reports/<report_uuid>/confirm-fare")
    def confirm_fare(report_uuid):
        return signed_in(lambda u: moderation.confirm_fare(
            u, report_uuid, v.body(request)), auth.ADMINS)

    @app.get("/api/admin/<resource>")
    def admin_list(resource):
        return signed_in(lambda u: (admin.listing(resource, request.args), Op.OK),
                         roles_for(resource))

    @app.post("/api/admin/<resource>")
    def admin_write(resource):
        return signed_in(lambda u: admin.write(u, resource, admin.read_items(request)),
                         roles_for(resource))

    # Scheduled by vercel.json
    @app.get("/api/cron/retention")
    def retention_job():
        retention.check_secret(request.headers.get("Authorization"), settings["CRON_SECRET"])
        return reply(retention.run())

    return app


app = create_app()

if __name__ == "__main__":
    app.run(port=5000)
