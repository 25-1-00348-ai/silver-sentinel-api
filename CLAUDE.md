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
python -m sentinel.auth <account_uuid>   # mint a stub token (needs SESSION_SECRET)
vercel deploy
```

The app does not read `.env` files; export the variables in your shell.

## Environment variables

Names only here; values stay in Vercel or your shell. See `.env.example`.

| Name | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection string. Use Supabase's transaction pooler (port 6543) with a role that bypasses RLS. Empty: database routes answer `UNAVAILABLE`. |
| `SESSION_SECRET` | Signs stub session tokens; long and random. Empty: all tokens are rejected. |
| `ALLOWED_ORIGINS` | Comma-separated CORS allow-list of exact origins. |
| `CRON_SECRET` | Vercel sends it to `/api/cron/retention`. Empty: the job is refused. |
| `APPEAL_EMAIL` | Shown to suspended users. |
| `LOG_LEVEL` | Default `INFO`. |

## Layout

`app.py` holds routes only. `sentinel/` holds the logic: `codes` (operation codes), `http`
(envelope, errors, CORS), `config`, `db`, `auth`, `validate`, `paging`, `catalog`,
`reports`, `responses`, `quality` (confidence), `moderation`, `admin`, `account`, `audit`,
`retention`.

## Rules

1. Every response is `{data, feedback: {opCode, message}}`. The only exception is the
   empty CORS preflight (`OPTIONS`).
2. Operation codes exist only in `sentinel/codes.py`.
3. Clients see the plain registry message. Exception text is logged, never returned.
4. Never log or store a reporter's coordinates. Never show a reporter to other riders.
5. Every request fits Vercel Hobby's 10 s: use `db.transaction()` (timeouts and deadline),
   page every list (default 50, max 100), batch writes (max 200 rows, one statement).
6. Writes are idempotent: a repeated identical request takes effect once. Reports,
   favorites and admin rows use a client-minted `uuid`; moderator actions use a
   client-minted `action_uuid`; admin rows apply only when `updated_at` is newer.
7. The server stamps actor columns (`created_by`, ...); never accept them from clients.
8. Server `id` columns never leave the server.
9. Sign-in is a stub (`sentinel/auth.py`) until it is specified. No route issues tokens.
10. CORS allows only the origins in `ALLOWED_ORIGINS`.
11. Pin dependencies in `requirements.txt`; test-only ones go in `requirements-dev.txt`.
12. Tests mock the database. Add one with every behaviour change and run `pytest`.
13. Schema changes are new forward migrations in the specs repo, never edits.

## Choices the specs left open

Change these deliberately, together with the specs.

- Direct Postgres (psycopg), not the Supabase REST API: report writes need transactions
  and locks.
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
