from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    site_name: str = "Raid SR+"
    guild_name: str = "Ma guilde"
    public_url: str = "http://127.0.0.1:8000"
    secret_key: str = ""
    timezone: str = "Europe/Paris"
    cookie_secure: bool = False
    dev_login: bool = False

    database_url: str = "sqlite:///./srplus.db"

    discord_client_id: str = ""
    discord_client_secret: str = ""
    discord_guild_id: str = ""
    discord_officer_role_ids: str = ""
    admin_discord_ids: str = ""

    blizzard_client_id: str = ""
    blizzard_client_secret: str = ""
    blizzard_region: str = "eu"
    blizzard_namespace: str = "profile-forever-eu"
    blizzard_locale: str = "fr_FR"

    foreverdb_api_key: str = ""
    foreverdb_base_url: str = "https://foreverdb.net/api/v1"
    loot_sync_hours: float = 12

    @staticmethod
    def _ids(raw: str) -> set[str]:
        return {p.strip() for p in raw.split(",") if p.strip()}

    @property
    def officer_role_ids(self) -> set[str]:
        return self._ids(self.discord_officer_role_ids)

    @property
    def admin_ids(self) -> set[str]:
        return self._ids(self.admin_discord_ids)

    @property
    def discord_ready(self) -> bool:
        return bool(self.discord_client_id and self.discord_client_secret)

    @property
    def blizzard_ready(self) -> bool:
        return bool(self.blizzard_client_id and self.blizzard_client_secret)


@lru_cache
def get_settings() -> Settings:
    return Settings()
