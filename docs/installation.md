# Installation

Lootwarden ships as a Docker image (`linux/amd64` and `linux/arm64`) with a Postgres database in a second
container. You need:

- a Linux host with Docker and the Compose plugin;
- a domain name served over **HTTPS** by a reverse proxy (nginx, Caddy, Traefik, Nginx Proxy Manager…);
- a Discord application for sign-in (free, five minutes — see [Discord](discord.md)).

## One-line install

```sh
curl -fsSL https://github.com/raukorim-bot/lootwarden/releases/latest/download/install.sh | sh
```

This creates a `lootwarden/` directory containing:

- `docker-compose.yml` — the app (published image) and its database;
- `.env` — the commented settings file, with `SECRET_KEY` and `POSTGRES_PASSWORD` already generated
  (file mode `600`).

Pass another directory name as an argument if you like: `… | sh -s -- my-guild`. Running the installer again
in an existing directory refreshes `docker-compose.yml` and never touches your `.env`.

Then:

```sh
cd lootwarden
nano .env             # at least PUBLIC_URL, GUILD_NAME, LANGUAGE and the Discord sign-in keys
docker compose up -d
docker compose logs -f app    # the app refuses to start on an unsafe configuration and says why
```

## Manual install

```sh
mkdir lootwarden && cd lootwarden
curl -fsSLO https://github.com/raukorim-bot/lootwarden/releases/latest/download/docker-compose.yml
curl -fsSL -o .env https://github.com/raukorim-bot/lootwarden/releases/latest/download/env.example
chmod 600 .env
```

Fill in `.env`. Two values must be long random strings:

```sh
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # SECRET_KEY
python3 -c "import secrets; print(secrets.token_urlsafe(24))"   # POSTGRES_PASSWORD
```

Then `docker compose up -d`.

## Reverse proxy

The app listens on `127.0.0.1:8097` (change with `APP_BIND` and `APP_PORT`). Put it behind HTTPS and forward
the usual headers. A minimal nginx server block:

```nginx
server {
    listen 443 ssl http2;
    server_name raid.example.org;
    # ssl_certificate … ; ssl_certificate_key … ;

    location / {
        proxy_pass http://127.0.0.1:8097;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

A fuller example lives in [`deploy/`](../deploy/). With Caddy: `raid.example.org { reverse_proxy 127.0.0.1:8097 }`.

Set `PUBLIC_URL` to the public address (`https://raid.example.org`) and keep `COOKIE_SECURE=true`.

## First sign-in

1. Put your own Discord user ID in `ADMIN_DISCORD_IDS` (Discord → Settings → Advanced → Developer Mode, then
   right-click your name → *Copy User ID*).
2. Open the site and sign in with Discord: you are an administrator.
3. Go to **Admin**: the page lists what is configured and what is missing, with a test button for each
   connection.
4. Open **Loot**, check the instances and their loot tables, then create your first raid.

## Updating

```sh
cd lootwarden
docker compose pull && docker compose up -d
```

The database schema is created at start-up and new optional columns are added automatically. To pin a version,
set `LOOTWARDEN_VERSION=1.0.0` in `.env` (default: `latest`).

## Backups

Everything lives in the Postgres volume. Dump it regularly:

```sh
docker compose exec -T db pg_dump -U srplus srplus | gzip > lootwarden-$(date +%F).sql.gz
```

Restore into an empty database with
`gunzip -c lootwarden-2026-12-06.sql.gz | docker compose exec -T db psql -U srplus srplus`.
Keep a copy of `.env` as well: it holds the secrets.

## From source

```sh
git clone https://github.com/raukorim-bot/lootwarden.git && cd lootwarden
cp .env.example .env
docker compose up -d --build
```

The `docker-compose.yml` at the root of the repository builds the image locally instead of pulling it.
