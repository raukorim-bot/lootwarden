"""Cookie de sécurité : sans lui, pas de connexion."""

import time

from app import external, verif
from app.config import get_settings


def test_token_is_signed_and_expires():
    token = verif.new_token()
    assert verif.token_valid(token)
    stamp, signature = token.split(".")
    assert not verif.token_valid(f"{int(stamp) - 1}.{signature}")  # horodatage retouché
    assert not verif.token_valid(f"{stamp}.{'0' * 32}")
    assert not verif.token_valid("") and not verif.token_valid(None) and not verif.token_valid("abc")
    old = verif.new_token(time.time() - verif.MAX_AGE - 10)
    assert not verif.token_valid(old)
    assert not verif.token_valid(verif.new_token(time.time() + 3600))  # daté du futur


def test_token_depends_on_the_secret(monkeypatch):
    token = verif.new_token()
    monkeypatch.setattr(get_settings(), "secret_key", "un-autre-secret")
    assert not verif.token_valid(token)


def test_verif_route_needs_the_header_and_sets_a_readable_cookie(browser):
    b = browser(verified=False)
    plain = b.http.post("/verif")
    assert plain.status_code == 204 and "set-cookie" not in plain.headers  # un formulaire d'un autre site n'obtient rien
    r = b.verify()
    cookie = r.headers["set-cookie"]
    assert r.status_code == 204 and cookie.startswith("sr_verif=") and "Max-Age=2592000" in cookie
    assert "httponly" not in cookie.lower() and "samesite=lax" in cookie.lower()
    assert verif.token_valid(b.http.cookies.get("sr_verif"))


def test_a_script_without_the_cookie_cannot_log_in(browser, monkeypatch):
    settings = get_settings()
    for key, value in (("discord_client_id", "id"), ("discord_client_secret", "secret"), ("discord_guild_id", "42")):
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(external, "discord_identity",
                        lambda code: {"id": "9", "username": "Bot", "avatar": "", "roles": set(), "in_guild": True})
    bot = browser(verified=False)
    # Connexion de test : refusée.
    token = bot.token()
    assert bot.http.post("/auth/dev", data={"name": "Bot", "role": "admin", "csrf": token}).status_code == 403
    assert "Bonjour" not in bot.get("/").text
    # Connexion Discord : pas de départ vers Discord, retour à l'accueil avec la reprise prévue.
    r = bot.http.get("/auth/login", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    page = bot.get("/").text
    assert '<meta name="sr-verif" content="/auth/login">' in page and "Vérification du navigateur en cours" in page
    assert '<meta name="sr-verif"' not in bot.get("/").text  # proposé une seule fois
    assert bot.get("/auth/callback?code=x&state=y").status_code == 403
    # Un jeton forgé ne passe pas.
    bot.http.cookies.set("sr_verif", f"{int(time.time())}.{'a' * 32}")
    assert bot.http.get("/auth/login", follow_redirects=False).headers["location"] == "/"
    # Le navigateur, lui, obtient le jeton et part vers Discord.
    bot.http.cookies.delete("sr_verif")
    bot.verify()
    assert bot.http.get("/auth/login", follow_redirects=False).headers["location"].startswith("https://discord.com/")


def test_pages_carry_the_script_and_robots_txt_only_opens_the_home_page(browser, world):
    anonymous = browser(verified=False)
    assert '<script src="/static/js/verif.js' in anonymous.get("/").text
    assert "sr_verif" in anonymous.get("/static/js/verif.js").text
    robots = anonymous.get("/robots.txt")
    assert robots.text.splitlines() == ["User-agent: *", "Allow: /$", "Allow: /confidentialite$", "Allow: /charte$",
                                       "Allow: /static/", "Allow: /.well-known/foreverdb.txt", "Disallow: /"]
    assert '<meta name="robots" content="noindex">' in world.admin.get("/raids").text
    assert '<meta name="robots"' not in anonymous.get("/").text


def test_protection_can_be_switched_off(browser, monkeypatch):
    monkeypatch.setattr(get_settings(), "antibot", False)
    b = browser(verified=False)
    assert "Bonjour, Libre" in b.login("Libre").text
    assert "verif.js" not in b.get("/").text
