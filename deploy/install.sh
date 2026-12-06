#!/bin/sh
# Lootwarden installer: downloads the compose file and a commented .env, and generates the two secrets.
#   curl -fsSL https://github.com/raukorim-bot/lootwarden/releases/latest/download/install.sh | sh
#   … | sh -s -- my-directory      (default directory: lootwarden)
# Running it again refreshes docker-compose.yml and never touches an existing .env.
set -eu

REPO="raukorim-bot/lootwarden"
BASE="https://github.com/${REPO}/releases/latest/download"
DIR="${1:-lootwarden}"

command -v curl >/dev/null 2>&1 || { echo "curl is required." >&2; exit 1; }
command -v docker >/dev/null 2>&1 || echo "Warning: docker was not found on this machine; install it before starting the app." >&2

secret() {
  # $1 = number of random bytes; prints a URL-safe string
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -base64 "$1" | tr -d '\n=' | tr '+/' '-_'
  else
    head -c "$1" /dev/urandom | base64 | tr -d '\n=' | tr '+/' '-_'
  fi
}

mkdir -p "$DIR"
cd "$DIR"
curl -fsSL -o docker-compose.yml "${BASE}/docker-compose.yml"
echo "docker-compose.yml downloaded."

if [ -f .env ]; then
  echo ".env already exists: left untouched."
else
  umask 077
  curl -fsSL -o .env "${BASE}/env.example"
  KEY="$(secret 48)"
  PASS="$(secret 24)"
  sed -i.bak -e "s|^SECRET_KEY=.*|SECRET_KEY=${KEY}|" -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=${PASS}|" .env
  rm -f .env.bak
  chmod 600 .env
  echo ".env created, with SECRET_KEY and POSTGRES_PASSWORD generated."
fi

cat <<NEXT

Next steps:
  1. cd ${DIR}
  2. Edit .env: PUBLIC_URL, GUILD_NAME, LANGUAGE, and the Discord sign-in keys
     (guide: https://github.com/${REPO}/blob/main/docs/discord.md)
  3. docker compose up -d
  4. Point your HTTPS reverse proxy at 127.0.0.1:8097
NEXT
