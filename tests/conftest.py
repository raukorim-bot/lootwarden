import os

os.environ.update(DATABASE_URL="sqlite:///:memory:", DEV_LOGIN="true", SECRET_KEY="test", COOKIE_SECURE="false",
                  DISCORD_CLIENT_ID="", BLIZZARD_CLIENT_ID="", FOREVERDB_API_KEY="", DISCORD_OFFICER_ROLE_IDS="")

import re

import pytest
from fastapi.testclient import TestClient

from app import db as dbmod
from app.config import Settings, get_settings

Settings.model_config["env_file"] = None
get_settings.cache_clear()


class Browser:
    """Client de test qui gère le jeton de formulaire."""

    def __init__(self, app):
        self.http = TestClient(app, follow_redirects=True)
        self.http.__enter__()

    def token(self) -> str:
        return re.search(r'name="csrf" value="([^"]+)"', self.http.get("/").text).group(1)

    def post(self, url, data=None, **kwargs):
        payload = dict(data or {})
        payload["csrf"] = self.token()
        return self.http.post(url, data=payload, **kwargs)

    def get(self, url, **kwargs):
        return self.http.get(url, **kwargs)

    def login(self, name, role="member"):
        return self.post("/auth/dev", {"name": name, "role": role})


@pytest.fixture
def app():
    from app.main import create_app
    dbmod.init_engine("sqlite:///:memory:")
    return create_app(background=False)


@pytest.fixture
def browser(app, monkeypatch):
    monkeypatch.setattr("app.main.init_engine", lambda url=None: None)  # garder la base créée par la fixture
    made = []

    def make():
        b = Browser(app)
        made.append(b)
        return b

    yield make
    for b in made:
        b.http.__exit__(None, None, None)


@pytest.fixture
def session(app):
    with dbmod.session_factory()() as s:
        yield s
