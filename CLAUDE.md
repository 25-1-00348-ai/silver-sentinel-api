# silver-sentinel-api

The back-end web application that communicates between the Supabase database and the
web/Android clients for Silver-Sentinel (product name: Dasaka). Clients never access the
database directly.

Flask 3 on Python 3.12, deployed to Vercel with `@vercel/python`. `vercel.json` routes
everything to `app.py`, which exposes `app`.

## Specs (in ../silver-sentinel-specs)

- `Analysis/business-logic-v1.1.md`: behaviour
- `Development/migration/`: newest schema snapshot (`v1.0.0.sql`), then later migrations
- `db-design-choices.md`: identity, soft delete, last-write-wins
- `Deployment/git-guidelines.md`: commits are `silver-sentinel-api: Imperative summary`,
  50 characters at most, no AI co-author; never commit directly to `main`

## Commands

```sh
python -m venv .venv
.venv/Scripts/activate                   # Windows; elsewhere: source .venv/bin/activate
pip install -r requirements-dev.txt
pytest                                   # the database is mocked
flask --app app run --port 5000          # then GET http://localhost:5000/api/health
python -m sentinel.auth <account_uuid>   # mint a development token (needs SESSION_SECRET)
vercel deploy
```

Locally, copy `.env.example` to `.env`; `supabase_client.py` loads it.

## Environment variables

Names only here; values stay in Vercel or your shell. See `.env.example`.

| Name | Purpose |
|---|---|
| `SUPABASE_URL` | The Supabase project URL. |
| `SUPABASE_KEY` | The secret (`sb_secret_...`) or legacy `service_role` key. Server only. Publishable and anon keys are refused. |
| `SESSION_SECRET` | Signs session tokens; long and random. Empty: all tokens are rejected and sign-in answers `UNAVAILABLE`. |
| `GOOGLE_CLIENT_ID` | The Google OAuth **web** client id(s) a sign-in token must be issued for; comma-separated. Not a secret. Empty: sign-in answers `UNAVAILABLE`. |
| `ALLOWED_ORIGINS` | Comma-separated CORS allow-list of exact origins. |
| `CRON_SECRET` | Vercel sends it to `/api/cron/retention`. Empty: the job is refused. |
| `APPEAL_EMAIL` | Shown to suspended users. |
| `LOG_LEVEL` | Default `INFO`. |

## Layout

`app.py` holds routes only. `supabase_client.py` is the connection. `sentinel/` holds the
logic: `codes` (operation codes), `http` (envelope, errors, CORS), `config`, `db`, `auth`,
`validate`, `paging`, `registry` (tables), `sync`, `health`, `catalog`, `reports`, `responses`, `moderation`, `admin`,
`account`, `audit`, `retention`, `google_token` (checks a Google ID token), `signin` (finds or creates the account and issues the session token).

## Database

Apply `v1.0.0.sql`, then `v1.0.1.sql`, then `v1.0.2.sql` (sync). v1.0.1 holds the functions (every multi-step write,
including confidence scoring) in the Supabase SQL editor. `/api/health` needs only
v1.0.0. The tests mock Supabase, so they do not exercise any SQL.

## Rules

1. Every response is `{data, feedback: {opCode, message}}`. The only exception is the
   empty CORS preflight (`OPTIONS`).
2. Operation codes exist only in `sentinel/codes.py`.
3. Clients see the plain registry message. Exception text is logged, never returned.
4. Never log or store a reporter's coordinates. Never show a reporter to other riders.
5. Every request fits Vercel Hobby's 10 s: database work has an 8 s budget; page every
   list (default 50, max 100); batch writes (max 200 rows, one call).
   Every database call goes through `sentinel/db.py` and `supabase_client.get_supabase`
   with `require_server_key=True`. HTTP/1.1, 6 requests at a time, a dropped read is
   retried once and a write never. A write needing several steps is a Postgres function.
6. Writes are idempotent: a repeated identical request takes effect once. Reports,
   favorites and admin rows use a client-minted `uuid`; moderator actions use a
   client-minted `action_uuid`; admin rows apply only when `updated_at` is newer.
7. The server stamps actor columns (`created_by`, ...); never accept them from clients.
8. Server `id` columns never leave the server.
9. Sign-in is `POST /api/auth/google` (spec: `../silver-sentinel-specs/Design/auth/google-sign-in.md`). Never log or store an ID token or an email. A suspended or deleting account still gets a token so the app can show why.
10. CORS allows only the origins in `ALLOWED_ORIGINS`.
11. Pin dependencies in `requirements.txt`; test-only ones go in `requirements-dev.txt`.
12. Tests mock the database. Add one with every behaviour change and run `pytest`.
13. Schema changes are new forward migrations in the specs repo, never edits.

## Choices the specs left open

Change these deliberately, together with the specs.

- Page cursors are offsets, so rows added while paging can repeat or be skipped.
- Confidence is the sum of distinct riders' trust weights, so one weight-3 rider is High.
- The daily report limit is a rolling 24 hours.
- Proximity means within 300 m of any stop on the route.
- "Low-trust contributor" means weight 0. Trust rises by 1 at every 5th confirmed report,
  up to 3. Reinstating restores at least 1.
- Every hidden report counts as hidden-as-false.
- A rider may confirm or dispute a report, not both.
- Analytics days are UTC; daily active users counts reporters only.
- Stale entries are flagged `stale`; clients read `/schedules` and `/fares` for fallback.
- Analytics are returned as JSON rows; clients build the CSV.

## Web proxy

Browsers reach this API only through the web app's server proxy (`server/api/[...path].ts`).

- `SILVER_SENTINEL_WEB_PROXY_KEY` and `SILVER_SENTINEL_API_PROXY_KEY`: same values in the web
  and API projects. Unset closes the guard on Vercel (`VERCEL_ENV`) and opens it locally.
- Web-only routes are `/api/moderation/*` and `/api/admin/*` (`sentinel/proxy.py`). They need
  the web key and answer `WEB_ONLY` (403, not 401) without it. The other routes stay open,
  because the Android app calls them directly.
- Every response carries the API key header, including responses to direct callers, so it
  identifies the back-end but is not a secret. Never use it to authorise anything.
- CORS allows only `ALLOWED_ORIGINS`.

## Sync and the table registry

The API reference is `../silver-sentinel-specs/Design/api/README.md`; update it with any route,
payload, code or access change. `sentinel/registry.py` declares each table's columns, parents
and who may read or write it; sync routes and admin resources are generated from it. A new
table needs a registry entry (parents first) and a migration giving it `uuid`,
`server_updated_at` with the `ss_touch` trigger and, if clients write it, a place in
`ss_sync_push`.
