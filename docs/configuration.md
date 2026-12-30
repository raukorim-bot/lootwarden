# Configuration

Everything is set in the `.env` file next to `docker-compose.yml`; restart the app after a change
(`docker compose up -d`). The **Admin** page shows what is ready and what is missing, and lets you test each
connection.

Only Discord sign-in is required. Without Battle.net or ForeverDB keys, characters and loot tables are entered by
hand.

## Application

| Variable | Default | Meaning |
|---|---|---|
| `SITE_NAME` | `Lootwarden` | name shown in the page title and footer |
| `GUILD_NAME` | `My guild` | your guild's name, shown in the header |
| `LANGUAGE` | `fr` | language of the whole installation — website, Discord announcements, bot: `en` or `fr` |
| `PUBLIC_URL` | — | public address of the site, e.g. `https://raid.example.org` |
| `SECRET_KEY` | — | long random string (32 characters at least) signing sessions |
| `TIMEZONE` | `Europe/Paris` | the guild's time zone; raid times are stored and shown in it |
| `COOKIE_SECURE` | `true` | keep `true` behind HTTPS |
| `SESSION_DAYS` | `7` | days before Discord is asked again (ranks are re-read then) |
| `ANTIBOT` | `true` | JavaScript security cookie required to start a sign-in |
| `DEV_LOGIN` | `false` | test sign-in without Discord — **never** in production |
| `LEGAL_CONTACT`, `LEGAL_OWNER`, `LEGAL_HOST` | empty | shown on the *Cookies and data* page: who to write to, who answers for the site, who hosts it |

## Database and network

| Variable | Default | Meaning |
|---|---|---|
| `POSTGRES_PASSWORD` | — | password of the bundled Postgres |
| `DATABASE_URL` | built from the above | SQLAlchemy URL; change it only to use an external database |
| `APP_BIND`, `APP_PORT` | `127.0.0.1`, `8097` | host address and port the app is published on |
| `LOOTWARDEN_VERSION` | `latest` | image tag to run (release compose file only) |

## Discord

Created at <https://discord.com/developers/applications>. Step-by-step instructions: [Discord](discord.md).

| Variable | Meaning |
|---|---|
| `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET` | sign-in (OAuth2). Redirect to declare: `PUBLIC_URL/auth/callback` |
| `DISCORD_GUILD_ID` | your Discord server; only its members can sign in |
| `DISCORD_OPEN_LOGIN` | `true` lets any Discord account in when no server is set (not recommended) |
| `ADMIN_DISCORD_IDS` | Discord user IDs (comma-separated) that are administrators |
| `DISCORD_OFFICER_ROLE_IDS` | Discord role IDs that grant the officer rank |
| `DISCORD_RAIDER_ROLE_IDS` | Discord role IDs required to sign up for raids (empty: every member) |
| `DISCORD_WEBHOOK_URL` | channel webhook for plain announcements; unused once the bot can post in a channel |
| `REMINDER_HOURS` | hours before reserves close when the reminder goes out, once per raid (`0`: none) |
| `DISCORD_BOT_TOKEN`, `DISCORD_PUBLIC_KEY` | the bot: buttons under the announcement and slash commands |
| `DISCORD_CHANNEL_ID` | optional: channel(s) where the bot posts raid announcements, comma-separated. Used until an officer ticks the announcement channels on the website (*Administration → Discord* tab), where the bot lists the server channels it can write in |
| `ANNOUNCEMENT_KEEP_HOURS` | hours after a raid starts when the bot removes its announcement, reminders, lock and roster messages from the channel (`24`; `0`: keep them). The loot summary stays. |

## Battle.net (character lookup)

Create a client at <https://develop.battle.net>.

| Variable | Default | Meaning |
|---|---|---|
| `BLIZZARD_CLIENT_ID`, `BLIZZARD_CLIENT_SECRET` | empty | API client |
| `BLIZZARD_REGION` | `eu` | `eu`, `us`, `kr`, `tw` |
| `BLIZZARD_NAMESPACE` | `profile-forever-eu` | profile namespace of your game version and region |
| `BLIZZARD_LOCALE` | `fr_FR` | locale of the answers, e.g. `en_GB`, `en_US` |

## ForeverDB (loot tables)

Request a key at <https://foreverdb.net/developers>.

| Variable | Default | Meaning |
|---|---|---|
| `FOREVERDB_API_KEY` | empty | API key |
| `FOREVERDB_LANG` | `fr` | language of item names: `fr`, `de`, `es`, `es-MX`; empty for English |
| `FOREVERDB_DEVELOPER_ID` | empty | your developer ID; published at `/.well-known/foreverdb.txt` so ForeverDB can verify the key |
| `LOOT_SYNC_HOURS` | `12` | hours between automatic loot syncs (`0`: off) |
| `FOREVERDB_MIN_QUALITY` | `3` | lowest quality imported for items seen in game (2 uncommon, 3 rare, 4 epic) |
| `FOREVERDB_CLASSIC_MIN_QUALITY` | `4` | same, for items only known from Classic data (less reliable; `6`: none) |
| `FOREVERDB_TOOLTIPS` | `false` | `true` loads foreverdb.net's tooltip script in the pages (third-party script) |

## Language

`LANGUAGE` applies to the whole installation: pages, flash messages, the bot's slash commands (their names
too: `/signup` in English, `/inscription` in French), announcements and reminders. After changing it:

1. restart the app;
2. in **Admin**, click *Register the bot commands* so Discord shows them in the new language.

Data already stored keeps the language it was written in (instance names seeded at first start, sync status
lines, the officers' log). Item names come from ForeverDB in `FOREVERDB_LANG`.

Dates are shown as `Wed 09/12/2026 at 21:00` (day/month/year, 24-hour clock) in the guild's `TIMEZONE`.
