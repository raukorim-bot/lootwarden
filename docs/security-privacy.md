# Security and privacy

## Safeguards

- **Start-up is refused** on a dangerous configuration: `DEV_LOGIN=true` with a public address, a `SECRET_KEY`
  shorter than 32 characters, or a non-secure cookie on a public address.
- **Sign-in is closed by default**: without `DISCORD_GUILD_ID` nobody can sign in (`DISCORD_OPEN_LOGIN=true`
  opens it to any Discord account).
- **Seven-day sessions** (`SESSION_DAYS`): after that, Discord is asked again and ranks are re-read. To cut an
  access at once, set the account to *Blocked*.
- **Anti-bot**: a script on the page requests a signed security cookie (`sr_verif`, 30 days), required to
  start a sign-in. A program that does not run JavaScript does not get through (`ANTIBOT=false` to disable).
  `robots.txt` only opens the home page and the information page to search engines.
- Every form carries an anti-CSRF token; pages are never cached; no third-party script is loaded by default
  (`FOREVERDB_TOOLTIPS=true` replaces the site's own item sheets with foreverdb.net's tooltips, a script executed in the
  site's pages).
- A strict Content-Security-Policy, and the usual hardening headers.
- Discord interactions are authenticated by their Ed25519 signature; the bot only answers on the guild's
  server.
- The container runs unprivileged, with a read-only file system.
- The armory does not prove that a character belongs to the player who declares it: in case of dispute, an
  administrator transfers the character.
- The calendar feed is protected by a secret address per player, replaceable at any time.

## Cookies

The site sets two cookies, both strictly necessary, hence no consent banner:

| Cookie | Purpose | Lifetime |
|---|---|---|
| `sr_verif` | security cookie: proves that a browser is reading the page, keeps simple bots out. Holds only a date and a signature, nothing identifying the visitor | 30 days |
| `srplus` | session: keeps the player signed in and protects forms | 7 days (`SESSION_DAYS`) |

## Personal data

The `/confidentialite` page (*Cookies and data*), linked at the bottom of every page, explains this to
visitors: what is stored (Discord account, characters, raid activity, announced absences, wishlist), who can
see it, and how to have it erased. Three optional settings complete it: `LEGAL_CONTACT` (who to write to),
`LEGAL_OWNER` (who answers for the site) and `LEGAL_HOST` (the hosting provider).

**If you install Lootwarden for your guild, you are responsible for this information: read that page and adapt
the settings.** The text was written with EU rules (GDPR) in mind.

Fonts are loaded from Google Fonts, which receives the visitor's IP address; the page says so.

## Secrets

All secrets live in `.env` (mode `600`), never in the repository. The Discord bot token and the webhook URL
are passwords: anyone holding them can post as your bot. If one leaks, reset it in the Discord developer
portal (or delete and recreate the webhook) and update `.env`.
