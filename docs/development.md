# Development

## Running from source

```sh
git clone https://github.com/raukorim-bot/lootwarden.git && cd lootwarden
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
DEV_LOGIN=true SECRET_KEY=dev LANGUAGE=en .venv/bin/uvicorn app.main:app --reload
```

`DEV_LOGIN=true` adds a test sign-in without Discord (pick a name and a rank on the landing page). Never enable
it in production: the app refuses to start with it on a public address.

Without `DATABASE_URL` the app uses a local SQLite file, which is fine for development.

## Tests and lint

```sh
.venv/bin/pytest -q
.venv/bin/ruff check app tests tools
```

The suite runs on in-memory SQLite, end to end through HTTP. `TEST_DATABASE_URL=postgresql+psycopg://…` replays
it on a throw-away Postgres (every table is wiped). Nothing in the suite touches the network: Discord, the
armory and ForeverDB are faked.

## Architecture

FastAPI, SQLAlchemy 2, Postgres, Jinja templates, dependency-free CSS and JavaScript.

| Path | Role |
|---|---|
| `app/main.py` | application, security headers, error pages |
| `app/models.py` | tables, and the label dictionaries (classes, roles, statuses, specializations) |
| `app/rules.py` | the tunable rules and the bonus formula |
| `app/engine.py` | replays the history of finished raids to compute bonuses |
| `app/services.py` | sign-ups, reserves, roster, absences — the logic shared by the site and the bot |
| `app/insights.py` | calendar, player profile, dashboard, raid summary, wishlist |
| `app/routes_*.py` | pages (`core`, `raids`, `admin`, `insights`) and Discord interactions (`discord`) |
| `app/discord_bot.py`, `app/notify.py` | bot commands, raid announcement, webhook messages |
| `app/external.py`, `app/loot.py` | Battle.net and ForeverDB clients, loot table sync |
| `app/items.py` | item sheets shown on hover: read from ForeverDB, stored in the database |
| `app/gargul.py`, `app/gargul_import.py` | export to and import from the Gargul addon |
| `app/i18n.py`, `app/locales/` | translation (see [Translating](translating.md)) |
| `app/badges.py` | class and specialization icons for Discord |
| `tools/i18n_check.py` | translation checker |

The database schema is created at start-up; new optional columns are added automatically
(`db.add_missing_columns`). There are no migrations yet.

## Releases

Pushing a tag `vX.Y.Z` runs `.github/workflows/release.yml`: it builds the multi-architecture image, pushes it
to `ghcr.io/raukorim-bot/lootwarden` (tags `X.Y.Z`, `X.Y` and `latest`), and creates the GitHub release with
`docker-compose.yml`, `env.example` and `install.sh` attached. Every push and pull request runs the tests and
the linter (`ci.yml`).

## Known limits

- **ForeverDB loot**: the sync reads each instance's full loot, boss by boss (`/dungeons/{id}?loot=full`),
  every `LOOT_SYNC_HOURS` hours. An item seen in game by ForeverDB's players is imported from
  `FOREVERDB_MIN_QUALITY` (rare by default). Until a raid has opened, ForeverDB only has Classic data,
  unconfirmed and sometimes wrong: only epics are taken from it (`FOREVERDB_CLASSIC_MIN_QUALITY`), and the
  instance page says so. An item ForeverDB stops publishing is removed, unless it was entered by hand or is
  reserved. An item an officer removes from the table does not come back at the next sync.
- **Armory**: the Battle.net API of WoW: Forever is not documented by Blizzard; the armory reader is written
  tolerantly and has not yet been checked against a real character.
- **Specializations** are the three classic trees of each class (plus a tank variant for druids).
- No database migrations yet.
- Page addresses are in French.
