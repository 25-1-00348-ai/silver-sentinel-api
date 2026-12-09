# silver-sentinel-api handoff

**As of:** 2026-12-08, `main` `e869333`. Setup, commands, layout and rules are in `CLAUDE.md`;
this file records state and risk. The cross-repository audit is in
`../silver-sentinel-specs/Development/handoff/`.

## State

- Built: browsing, account, favorites, reports, responses, moderation, administration, sync,
  retention.
- Sign-in and account creation: `POST /api/auth/google`, built on branch `feature/google-sign-in`
  and tested with a faked Google check. **Not yet run against real Google**: it needs
  `GOOGLE_CLIENT_ID` set in Vercel and a real sign-in from the Android app.
- Tests: 242 passed on Python 3.12. The database is mocked.
- Deployed at `https://silver-sentinel-api.vercel.app`: health is OK, transit lists are empty.

## Do first

1. Add dummy route data (F-04); the deployed `route` table is empty. Owner: Francois-Beltran.
2. Add a CI job that applies every migration to a real PostgreSQL.
3. Set `GOOGLE_CLIENT_ID` in Vercel, then record one real sign-in (F-02, F-03). Owner: Francois-Beltran.

F-01 is resolved: v1.0.1 and v1.0.2 were applied to the deployed database on 2026-12-08.

## Routes by consumer

| Consumer | Routes |
|---|---|
| Android and web | `health`, browsing, `me`, `me/consent`, `me/deletion`, `me/favorites`, `sync/*` |
| Android only | `POST reports`, `POST reports/{id}/responses` |
| Web only (proxy key) | `moderation/*`, `admin/*`, staff-level sync |
| Vercel cron | `cron/retention`, daily 18:00 UTC (02:00 Manila) |

Full contract: `../silver-sentinel-specs/Design/api/README.md`.

## Open findings in this repository or its SQL

F-05 (confirm returns `REPORT_STALE` on a fresh value), F-06 (trust cannot recover), F-08 and
F-09 (analytics), F-11, F-12, F-14, F-15 (missing endpoints), F-19 to F-21, F-23 (health check is
shallow).

## Traps

- Freshness windows are duplicated in `sentinel/catalog.py` and the SQL functions.
- A new table needs a `sentinel/registry.py` entry, a migration, the web proxy table list and the
  policy data inventory.
- Passing tests say nothing about the SQL.
