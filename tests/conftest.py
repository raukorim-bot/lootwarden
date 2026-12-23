import os

os.environ.update(DATABASE_URL="sqlite:///:memory:", DEV_LOGIN="true", SECRET_KEY="test", COOKIE_SECURE="false",
                  DISCORD_CLIENT_ID="", BLIZZARD_CLIENT_ID="", FOREVERDB_API_KEY="", DISCORD_OFFICER_ROLE_IDS="",
                  DISCORD_WEBHOOK_URL="", DISCORD_BOT_TOKEN="", DISCORD_PUBLIC_KEY="", DISCORD_CHANNEL_ID="",
                  DISCORD_GUILD_ID="")

import re

import pytest
from fastapi.testclient import TestClient

from app import db as dbmod
from app.config import Settings, get_settings

Settings.model_config["env_file"] = None
get_settings.cache_clear()


class Browser:
    """Client de test qui gère le jeton de formulaire."""

    def __init__(self, app, verified=True):
        self.http = TestClient(app, follow_redirects=True)
        self.http.__enter__()
        if verified:
            self.verify()

    def verify(self):
        """Ce que fait `verif.js` dans un vrai navigateur."""
        return self.http.post("/verif", headers={"X-Verif": "1"})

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


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    """Les scénarios datent leurs raids de décembre 2026 : l'horloge de l'application est figée juste avant, pour que
    la suite ne dépende pas du jour où on la lance (un raid « à venir » ne devient pas passé avec le temps)."""
    import sys
    from datetime import datetime

    def fixed() -> datetime:
        return datetime(2026, 12, 1, 12, 0)

    from app import deps
    real = deps.now_local
    for module in list(sys.modules.values()):  # l'application comme les tests qui lisent l'heure
        if getattr(module, "now_local", None) is real:
            monkeypatch.setattr(module, "now_local", fixed)
    from app import discord_bot
    discord_bot._queued.clear()  # aucune mise à jour d'annonce en attente héritée du test précédent
    discord_bot._channel_cache.clear()  # ni nom de salon lu par un autre faux Discord


@pytest.fixture
def app():
    from app.main import create_app
    from app.models import Base
    # TEST_DATABASE_URL permet de rejouer la suite sur un vrai Postgres (base jetable : tout y est effacé).
    url = os.environ.get("TEST_DATABASE_URL", "sqlite:///:memory:")
    if not url.startswith("sqlite"):
        Base.metadata.drop_all(dbmod.init_engine(url))
    dbmod.init_engine(url)
    return create_app(background=False)


@pytest.fixture
def browser(app, monkeypatch):
    monkeypatch.setattr("app.main.init_engine", lambda url=None: None)  # garder la base créée par la fixture
    made = []

    def make(verified=True):
        b = Browser(app, verified)
        made.append(b)
        return b

    yield make
    for b in made:
        b.http.__exit__(None, None, None)


@pytest.fixture
def session(app):
    with dbmod.session_factory()() as s:
        yield s


LOOT = chr(10).join(["1 ; Épée ; Onyxia ; 4", "2 ; Robe ; Onyxia ; 4 ; Torse ; Mage", "3 ; Anneau ; Onyxia", "4 ; Cape ; Onyxia"])


class World:
    """Une guilde de test : un administrateur, des joueurs, et des raccourcis pour dérouler des raids."""

    def __init__(self, browser, session):
        from sqlalchemy import select

        from app import models
        self.select, self.m, self.session, self.browser = select, models, session, browser
        self.admin = browser()
        self.admin.login("Chef", "admin")
        self.admin.post("/butin/onyxias-lair/importer", {"lines": LOOT})
        self.players = {}
        for name, cls in (("Alice", "mage"), ("Bob", "warrior"), ("Cleo", "priest")):
            self.add_player(name, cls)

    def add_player(self, name, cls):
        b = self.browser()
        b.login(name)
        b.post("/personnages", {"name": f"{name} Test", "wow_class": cls, "role": "melee"})
        self.players[name] = b
        return b

    def char(self, name):
        self.session.expire_all()
        return self.session.scalar(self.select(self.m.Character).where(self.m.Character.name == f"{name} Test"))

    def raid(self, pid):
        self.session.expire_all()
        return self.session.scalar(self.select(self.m.Raid).where(self.m.Raid.public_id == pid))

    def new_raid(self, start, **extra):
        self.admin.post("/raids/nouveau", {"instance_id": 1, "title": f"Ony {start}", "starts_at": start, **extra})
        self.session.expire_all()
        return self.session.scalars(self.select(self.m.Raid).order_by(self.m.Raid.id.desc())).first().public_id

    def reserve(self, pid, name, items):
        cid = self.char(name).id
        self.players[name].post(f"/raids/{pid}/inscription", {"character_id": cid, "status": "signed"})
        return self.players[name].post(f"/raids/{pid}/reserves", {"character_id": cid, "item_ids": items})

    def set_rules(self, url=None, **overrides):
        """Enregistre ces règles : celles du type de raid par défaut, ou celles de la page `url` (un raid)."""
        from app.rules import Rules
        values = Rules(**overrides).model_dump()
        form = {k: ("on" if v is True else str(v)) for k, v in values.items() if v is not False}
        if url is None:
            kind = self.default_type()
            url = f"/admin/types/{kind.id}"
            form.update(name=kind.name, emoji=kind.emoji, color=kind.color, tracking=kind.tracking)
        return self.admin.post(url, form)

    def default_type(self):
        from app.rules import default_type
        self.session.expire_all()
        return default_type(self.session)

    def finish(self, pid, winners=None, absent=(), bench=()):
        """Verrouille, attribue, pointe les présences et termine le raid."""
        self.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
        for name, item in (winners or {}).items():
            self.admin.post(f"/raids/{pid}/attribuer", {"item_id": item, "character_id": self.char(name).id, "kind": "sr"})
        form = {}
        for s in self.raid(pid).signups:
            who = s.character.name.split()[0]
            form[f"seen_{s.id}"] = "1"
            form[f"status_{s.id}"] = "bench" if who in bench else s.status
            if who not in absent and who not in bench:
                form[f"present_{s.id}"] = "on"
        self.admin.post(f"/raids/{pid}/roster", form)
        self.admin.post(f"/raids/{pid}/statut", {"status": "done"})

    def bonuses(self, pid):
        """{prénom: {objet: bonus}} des réserves du raid, lus par le moteur."""
        from app.engine import raid_bonuses
        from app.rules import effective_rules
        raid = self.raid(pid)
        names = {r.character_id: r.character.name.split()[0] for r in raid.reserves}
        out = {}
        for (cid, item), b in raid_bonuses(self.session, raid, effective_rules(self.session, raid)).items():
            out.setdefault(names[cid], {})[item] = b.bonus
        return out


@pytest.fixture
def world(browser, session):
    return World(browser, session)
