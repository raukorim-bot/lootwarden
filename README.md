# Lootwarden

**Self-hosted WoW raid manager: soft reserves (SR+), roster, loot history, Discord bot. Works with Gargul.**

Raids, rosters, soft reserves and loot tracking for World of Warcraft guilds — a self-hosted web app with a
Discord bot, built for *World of Warcraft: Forever* and compatible with the [Gargul](https://github.com/papa-smurf/Gargul) addon.

Lootwarden runs your raid nights from sign-up to loot: players sign up and place their reserves from the website
or straight from Discord, officers build the roster, lock, hand out loot, and everyone gets a summary at the end.
It supports **SR+** (soft reserve with a luck bonus that grows each time you miss your item) and **MS > OS +1**.

> Free software (MIT) made by the guild **[Le Refuge](https://lerefuge.raukorim.fr)**. If you install it for your
> guild, a word or a link back is always appreciated. Formerly known as *Raid SR+* and *Rollcall*.
>
> 🇫🇷 [Documentation en français](README.fr.md) · The interface ships in **English and French**
> ([add your language](docs/translating.md)).

## What it does

**For players**
- Sign in with Discord, add a character (looked up in the game armory), sign up for a raid in one click.
- Place reserve tokens on the raid's loot table; see your current luck bonus on every item and what it becomes
  if you miss again. One click re-uses last week's reserves.
- Wishlists (★ on loot tables), a personal profile (attendance, loot received, bonuses), announced absences for
  a whole period, and a calendar with a private iCal feed for Google Calendar or your phone.

**For officers**
- A raid control panel: who signed up, who has not reserved yet, and only the actions of the current step.
- Roster building with a fairness counter (how often each player was picked, benched, left out), an automatic
  roster proposal by role, then *finalize the roster* to announce it.
- Live loot page: for the item that dropped, everyone who reserved it with their exact bonus; type the rolls,
  the best total wins. Or paste Gargul's loot export after the raid — every format is read.
- A guild dashboard (attendance per raid, loot per player, most wanted items) and a raid summary published on
  the site and on Discord when the raid ends.

**On Discord**
- The raid announcement is a live roster table with class and specialization icons and buttons:
  **Sign up**, **Absent**, **Reserve**, **My reserves**. No extra process to run: Discord calls the website.
- Slash commands: `/raids`, `/signup`, `/reserve`, `/my-reserves`, `/bonus`, `/absent`, `/character`,
  `/manage` (officers), `/help`.

## Quick start (Docker)

You need a Linux host with Docker, a domain name served over HTTPS (a reverse proxy such as nginx or Caddy),
and a Discord application for sign-in.

```sh
curl -fsSL https://github.com/raukorim-bot/lootwarden/releases/latest/download/install.sh | sh
cd lootwarden
nano .env               # PUBLIC_URL, GUILD_NAME, LANGUAGE, the Discord keys
docker compose up -d
```

The installer downloads `docker-compose.yml` and a commented `.env`, and generates the two secrets
(`SECRET_KEY`, `POSTGRES_PASSWORD`). The app then listens on `127.0.0.1:8097`; point your reverse proxy at it.
Prefer to do it by hand? See [Installation](docs/installation.md).

The image is published for `linux/amd64` and `linux/arm64`:
`ghcr.io/raukorim-bot/lootwarden:latest` (or a fixed version such as `:1.0.0`).

## Documentation

| Guide | What you will find |
|---|---|
| [Installation](docs/installation.md) | Docker install, reverse proxy, updates, backups |
| [Configuration](docs/configuration.md) | every setting of `.env`, and where to create each key |
| [Discord: sign-in, announcements, bot](docs/discord.md) | step-by-step setup of the Discord application and bot |
| [Loot systems and rules](docs/loot-rules.md) | SR+, how the bonus is computed, MS > OS +1, every tunable rule |
| [Raid night, step by step](docs/raid-night.md) | the player's and the officer's journey |
| [Gargul](docs/gargul.md) | exporting reserves to the addon, importing awarded loot back |
| [Security and privacy](docs/security-privacy.md) | safeguards, cookies, personal data |
| [Translating](docs/translating.md) | how the interface is translated, adding a language |
| [Development](docs/development.md) | running from source, tests, architecture, known limits |

## Licence

[MIT](LICENSE) — free to use, modify and redistribute, keeping the copyright notice.

Item data: [Data from ForeverDB.net](https://foreverdb.net). Class and specialization icons are fetched from
Blizzard's image server at setup time and are not part of this repository. World of Warcraft is a trademark of
Blizzard Entertainment; this project is not affiliated with Blizzard.
