from functools import lru_cache
from urllib.parse import urlsplit

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    site_name: str = "Lootwarden"
    # Langue de toute l'installation (site, annonces, bot) : fr ou en. Voir app/i18n.py pour en ajouter une.
    language: str = "fr"
    guild_name: str = "Ma guilde"
    public_url: str = "http://127.0.0.1:8000"
    secret_key: str = ""
    timezone: str = "Europe/Paris"
    cookie_secure: bool = False
    dev_login: bool = False
    # Jours avant de redemander la connexion Discord (rangs et appartenance au serveur relus à ce moment-là).
    session_days: int = 7
    # Cookie de sécurité posé par JavaScript, exigé pour entamer une connexion (écarte les robots simples).
    antibot: bool = True
    # Page « Cookies et données » : à qui demander l'effacement d'un compte, qui répond du site, qui l'héberge.
    legal_contact: str = ""
    legal_owner: str = ""
    legal_host: str = ""

    database_url: str = "sqlite:///./srplus.db"

    discord_client_id: str = ""
    discord_client_secret: str = ""
    discord_guild_id: str = ""
    discord_officer_role_ids: str = ""
    # Rôles Discord qui donnent le droit de s'inscrire aux raids (vide = tout membre du serveur).
    discord_raider_role_ids: str = ""
    # Sans DISCORD_GUILD_ID, la connexion est refusée, sauf si ce réglage l'ouvre à tout compte Discord.
    discord_open_login: bool = False
    admin_discord_ids: str = ""
    # Webhook du salon où annoncer les raids (vide = aucune annonce).
    discord_webhook_url: str = ""
    # Heures avant la fermeture des réserves où part le rappel, une fois par raid (0 = pas de rappel).
    reminder_hours: float = 24
    # Heures avant le début du raid où les « Peut-être » sont relancés pour dire s'ils viennent (0 = pas de relance).
    maybe_reminder_hours: float = 48
    # Heures après le début d'un raid où le bot retire son annonce du salon (0 = elle reste).
    announcement_keep_hours: float = 24
    # Bot Discord : jeton du bot, clé publique de l'application (signature des interactions), salons des annonces.
    discord_bot_token: str = ""
    discord_public_key: str = ""
    # Un ou plusieurs salons, séparés par des virgules : chaque raid choisit le sien, le premier sert par défaut.
    discord_channel_id: str = ""

    blizzard_client_id: str = ""
    blizzard_client_secret: str = ""
    blizzard_region: str = "eu"
    blizzard_namespace: str = "profile-forever-eu"
    blizzard_locale: str = "fr_FR"

    foreverdb_api_key: str = ""
    # api.foreverdb.net : foreverdb.net passe par un contrôle anti-robots qui peut refuser un serveur.
    foreverdb_base_url: str = "https://api.foreverdb.net/api/v1"
    # Langue des noms d'objets (fr, de, es, es-MX ; vide = anglais).
    foreverdb_lang: str = "fr"
    # Identifiant développeur ForeverDB (dev-XXXX) : publié sur le site pour que ForeverDB vérifie la clé.
    foreverdb_developer_id: str = ""
    loot_sync_hours: float = 12
    # Qualité minimale reprise (2 inhabituel, 3 rare, 4 épique) : objets vus dans Forever, puis objets seulement
    # connus de Classic, moins sûrs (6 = n'en reprendre aucun).
    foreverdb_min_quality: int = 3
    foreverdb_classic_min_quality: int = 4
    # Charge le script d'infobulles de foreverdb.net (un script tiers, exécuté dans les pages du site).
    foreverdb_tooltips: bool = False

    @staticmethod
    def _ids(raw: str) -> set[str]:
        return {p.strip() for p in raw.split(",") if p.strip()}

    @property
    def officer_role_ids(self) -> set[str]:
        return self._ids(self.discord_officer_role_ids)

    @property
    def raider_role_ids(self) -> set[str]:
        return self._ids(self.discord_raider_role_ids)

    @property
    def admin_ids(self) -> set[str]:
        return self._ids(self.admin_discord_ids)

    @property
    def channel_ids(self) -> list[str]:
        """Salons d'annonce du bot, dans l'ordre du réglage et sans doublon : le premier sert par défaut."""
        found = []
        for part in self.discord_channel_id.replace(";", ",").split(","):
            if part.strip().isdigit() and part.strip() not in found:
                found.append(part.strip())
        return found

    @property
    def is_local(self) -> bool:
        """Vrai si l'adresse publique déclarée est celle d'un poste de développement."""
        host = (urlsplit(self.public_url).hostname or "").lower()
        return host in ("localhost", "127.0.0.1", "::1") or host.endswith((".localhost", ".test"))

    def startup_errors(self) -> list[str]:
        """Réglages dangereux qui interdisent le démarrage."""
        from .i18n import t  # (import tardif : i18n lit ce module)
        errors = []
        if self.dev_login and not self.is_local:
            errors.append(t("DEV_LOGIN=true avec une adresse publique : n'importe qui pourrait se connecter en "
                            "administrateur. Mettez DEV_LOGIN=false."))
        if not self.dev_login and len(self.secret_key) < 32:
            errors.append(t("SECRET_KEY doit faire au moins 32 caractères aléatoires."))
        if not self.is_local and not self.cookie_secure:
            errors.append(t("COOKIE_SECURE=false avec une adresse publique : le cookie de session partirait en clair."))
        return errors

    @property
    def discord_ready(self) -> bool:
        return bool(self.discord_client_id and self.discord_client_secret)

    @property
    def blizzard_ready(self) -> bool:
        return bool(self.blizzard_client_id and self.blizzard_client_secret)


@lru_cache
def get_settings() -> Settings:
    return Settings()
