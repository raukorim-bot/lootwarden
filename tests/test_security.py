"""Passe de sécurité : chaque garde a son test."""

import pytest
from sqlalchemy import select

from app import external
from app.config import Settings, get_settings
from app.main import content_security_policy, create_app
from app.models import Award, Character, Signup

W1 = "2026-12-09T21:00"
SECRET = "x" * 40


# ---------- Configuration dangereuse refusée au démarrage ----------

@pytest.mark.parametrize("kwargs,expected", [
    ({"dev_login": True, "public_url": "https://raid.example.org", "cookie_secure": True}, "DEV_LOGIN"),
    ({"dev_login": False, "secret_key": "court", "public_url": "https://raid.example.org", "cookie_secure": True}, "SECRET_KEY"),
    ({"dev_login": False, "secret_key": "", "public_url": "http://127.0.0.1:8000"}, "SECRET_KEY"),
    ({"dev_login": False, "secret_key": SECRET, "public_url": "https://raid.example.org", "cookie_secure": False},
     "COOKIE_SECURE"),
])
def test_dangerous_configuration_is_refused(kwargs, expected):
    errors = Settings(**kwargs).startup_errors()
    assert len(errors) == 1 and expected in errors[0]


def test_safe_configurations_start():
    public = Settings(dev_login=False, secret_key=SECRET, public_url="https://raid.example.org", cookie_secure=True)
    assert public.startup_errors() == []
    assert Settings(dev_login=True, public_url="http://127.0.0.1:8097").startup_errors() == []
    assert Settings(dev_login=True, public_url="http://localhost.evil.org").startup_errors() != []


def test_app_refuses_to_start_with_dev_login_on_a_public_address(monkeypatch):
    monkeypatch.setattr(get_settings(), "public_url", "https://raid.example.org")
    with pytest.raises(RuntimeError, match="DEV_LOGIN"):
        create_app(background=False)


# ---------- En-têtes ----------

def test_security_headers_and_no_third_party_script_by_default(world):
    r = world.admin.get("/raids")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self';" in csp and "foreverdb" not in csp and "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp and "form-action 'self'" in csp
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
    assert "tooltips.js" not in r.text
    assert "cache-control" not in world.admin.get("/static/css/app.css").headers
    assert "strict-transport-security" not in r.headers  # posé seulement derrière HTTPS
    assert "script-src 'self' https://foreverdb.net;" in content_security_policy(True)


def test_session_cookie_is_httponly_and_lax(browser):
    b = browser()
    cookie = b.http.get("/").headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie


def test_tooltips_script_is_opt_in(world, monkeypatch):
    monkeypatch.setattr(get_settings(), "foreverdb_tooltips", True)
    assert "https://foreverdb.net/embed/tooltips.js" in world.admin.get("/raids").text


# ---------- Session et connexion ----------

def test_session_expires_and_asks_discord_again(world, monkeypatch):
    alice = world.players["Alice"]
    assert alice.get("/raids").status_code == 200 and "Raids" in alice.get("/raids").text
    monkeypatch.setattr(get_settings(), "session_days", -1)
    assert "Connexion de test" in alice.get("/raids").text  # renvoyé à l'accueil public
    monkeypatch.setattr(get_settings(), "session_days", 7)
    assert "Connexion de test" in alice.get("/raids").text  # la session a bien été vidée, pas seulement masquée


def test_discord_login_is_closed_without_a_guild_unless_opened(browser, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "discord_client_id", "id")
    monkeypatch.setattr(settings, "discord_client_secret", "secret")
    b = browser()
    assert "connexion fermée" in b.get("/auth/login").text
    assert b.get("/auth/callback?code=x&state=y").status_code == 404
    monkeypatch.setattr(settings, "discord_open_login", True)
    location = b.http.get("/auth/login", follow_redirects=False).headers["location"]
    assert location.startswith("https://discord.com/oauth2/authorize?") and "guilds.members.read" not in location


# ---------- Injections ----------

def test_names_cannot_reach_another_address_of_the_external_apis(monkeypatch):
    assert external.character_slug("../../data/wow/token?x=1#frag") == "data-wow-token-x-1-frag"
    assert external.character_slug("  /../  ") == ""
    assert external.character_slug("Élyra d'Ombre") == "élyra-d-ombre"
    monkeypatch.setattr(get_settings(), "foreverdb_api_key", "fdb_test")
    monkeypatch.setattr(external, "_client", lambda **kw: pytest.fail("aucune requête ne doit partir"))
    for ref in ("../items", "x?y=1", "a/b", "", "a" * 65):
        with pytest.raises(external.ExternalError, match="invalide"):
            external.foreverdb_dungeon(ref)


def test_html_in_names_is_escaped_everywhere(world):
    payload = '<img src=x onerror=alert(1)>'
    world.admin.post("/butin/onyxias-lair/importer", {"lines": f"50 ; {payload}\"' ; Boss {payload} ; 4"})
    mallory = world.add_player("Mallory", "rogue")
    mallory.post("/personnages", {"name": f"{payload} Test", "wow_class": "rogue"})
    evil = world.session.scalar(select(Character).where(Character.name.like("<img%")))
    pid = world.new_raid(W1)
    mallory.post(f"/raids/{pid}/inscription", {"character_id": evil.id, "status": "signed", "note": payload})
    mallory.post(f"/raids/{pid}/reserves", {"character_id": evil.id, "item_ids": [50]})
    world.admin.post("/raids/" + pid + "/attribuer", {"item_id": 50, "character_id": evil.id, "kind": "sr"})
    pages = ["/", "/raids", f"/raids/{pid}", f"/raids/{pid}?perso={evil.id}", f"/raids/{pid}/direct?objet=50",
             f"/raids/{pid}/gargul", "/butin/onyxias-lair", "/historique", "/membres", "/admin", "/admin/bonus"]
    for url in pages:
        text = world.admin.get(url).text
        assert "<img src=x" not in text, url
    assert "&lt;img src=x" in world.admin.get(f"/raids/{pid}").text


def test_search_wildcards_are_literal(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.admin.post(f"/raids/{pid}/attribuer", {"item_id": 1, "character_id": world.char("Alice").id, "kind": "sr"})
    alice = world.players["Alice"]
    assert "Épée" in alice.get("/historique?q=ali").text
    assert "Aucune attribution" in alice.get("/historique?q=%25").text
    assert "Aucune attribution" in alice.get("/historique?q=_").text


def test_redirect_parameter_cannot_leave_the_site_or_split_headers(world):
    r = world.admin.http.post("/admin/bonus", data={"character_id": 0, "item_id": 0, "attempts": 1, "csrf": world.admin.token(),
                                                    "instance": "//evil.example\r\nSet-Cookie: x=1"}, follow_redirects=False)
    location = r.headers["location"]
    assert location.startswith("/admin/bonus?instance=") and "\r" not in location and "//" not in location
    assert "set-cookie" not in {k.lower() for k in r.headers if k.lower() == "set-cookie" and "x=1" in r.headers[k]}


def test_oversized_numbers_do_not_crash(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    alice_id = world.char("Alice").id
    world.admin.post(f"/raids/{pid}/attribuer", {"item_id": 1, "character_id": alice_id, "kind": "sr", "roll": "9" * 30})
    world.session.expire_all()
    assert [(x.item_id, x.roll) for x in world.session.scalars(select(Award))] == [(1, None)]
    huge = "9" * 25
    assert world.admin.post(f"/personnages/{huge}/supprimer", {}).status_code in (400, 404, 422)
    assert world.admin.get(f"/raids/{pid}?perso={huge}").status_code in (200, 400, 422)
    r = world.admin.post(f"/raids/{pid}/reserves", {"character_id": alice_id, "item_ids": [huge]})
    assert r.status_code in (200, 400, 422)


# ---------- Droits ----------

def test_player_cannot_undo_a_bench_decided_by_an_officer(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    alice = world.char("Alice")
    entry = world.session.scalar(select(Signup).where(Signup.character_id == alice.id))
    world.admin.post(f"/raids/{pid}/roster", {f"status_{entry.id}": "bench", f"seen_{entry.id}": "1"})
    world.players["Alice"].post(f"/raids/{pid}/inscription", {"character_id": alice.id, "status": "signed"})
    assert world.raid(pid).signups[0].status == "bench"
    world.players["Alice"].post(f"/raids/{pid}/inscription", {"character_id": alice.id, "status": "declined"})
    assert world.raid(pid).signups[0].status == "declined"


def test_character_count_is_capped_for_players(world):
    alice = world.players["Alice"]
    for i in range(12):
        alice.post("/personnages", {"name": f"Alt{i} Test", "wow_class": "mage"})
    assert "12 personnages au plus" in alice.post("/personnages", {"name": "Trop Test", "wow_class": "mage"}).text
    alice_user = world.char("Alice").user_id
    world.session.expire_all()
    assert len(world.session.scalars(select(Character).where(Character.user_id == alice_user)).all()) == 12


def test_a_player_cannot_act_on_another_players_character(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    alice_id, bob = world.char("Alice").id, world.players["Bob"]
    for url, data in ((f"/personnages/{alice_id}/modifier", {"role": "tank"}),
                      (f"/personnages/{alice_id}/supprimer", {}), (f"/personnages/{alice_id}/synchroniser", {}),
                      (f"/raids/{pid}/inscription", {"character_id": alice_id, "status": "declined"}),
                      (f"/raids/{pid}/reserves", {"character_id": alice_id, "item_ids": []})):
        assert bob.post(url, data).status_code == 404, url
    raid = world.raid(pid)
    assert raid.signups[0].status == "signed" and len(raid.reserves) == 1
    # Un joueur ne voit pas les réserves d'un autre en demandant son personnage dans l'adresse.
    world.set_rules(visibility="officers")
    assert 'data-chosen=\'[1]\'' not in bob.get(f"/raids/{pid}?perso={alice_id}").text
