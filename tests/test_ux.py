"""Parcours du joueur : à chaque page, la prochaine chose à faire est dite et se fait en un clic."""

from app import services
from app.config import get_settings

W1 = "2026-12-09T21:00"


def test_home_tells_each_player_what_to_do_next(world, browser):
    newcomer = browser()
    newcomer.login("Nouveau")
    page = newcomer.get("/").text
    assert "Trois étapes pour être prêt" in page and 'href="/personnages">Ajouter mon personnage' in page
    pid = world.new_raid(W1, lock_at="2026-12-09T18:00")
    assert "Ajoutez un personnage pour vous inscrire" in newcomer.get("/").text
    alice = world.players["Alice"]
    page = alice.get("/").text
    assert "Un raid vous attend" in page and "<strong>S'inscrire →</strong>" in page
    world.reserve(pid, "Alice", [1])
    page = alice.get("/").text
    assert "Il vous reste des réserves à poser" in page and f'href="/raids/{pid}#butin"' in page
    assert "<strong>Poser mes réserves →</strong> <span>1/2 jeton(s)" in page
    world.reserve(pid, "Alice", [1, 3])
    page = alice.get("/").text
    assert "✓ Inscrit · 2/2 réserves posées" in page and "Il vous reste" not in page and "Un raid vous attend" not in page
    assert "✓ Inscrit · 2/2 réserves posées" in alice.get("/raids").text
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    assert "✓ Inscrit · 2 réserve(s) · verrouillé" in alice.get("/").text
    cid = world.char("Alice").id
    alice.post(f"/raids/{pid}/inscription", {"character_id": cid, "status": "declined"})
    assert "Vous êtes noté absent" in alice.get("/").text


def test_player_state_steps(world, session):
    pid = world.new_raid(W1)
    users = {u.username: u for u in session.scalars(world.select(world.m.User))}
    step = lambda name: services.player_state(session, world.raid(pid), users[name])["step"]  # noqa: E731
    assert step("Bob") == "signup"
    world.reserve(pid, "Bob", [])
    assert step("Bob") == "reserve"
    world.reserve(pid, "Bob", [1, 3])
    state = services.player_state(session, world.raid(pid), users["Bob"])
    assert (state["step"], state["tokens"], state["allowed"]) == ("ready", 2, 2)
    world.finish(pid)
    assert step("Bob") == "done"


def test_raid_page_signs_up_in_one_click_and_keeps_the_reserve_bar_after_the_table(world):
    pid = world.new_raid(W1, lock_at="2026-12-09T18:00")
    bob = world.players["Bob"]
    page = bob.get(f"/raids/{pid}").text
    assert "Je m&#39;inscris avec Bob Test</button>" in page and 'class="steps wide"' in page
    assert 'data-picker' not in page  # pas de réserves sans inscription
    assert '<time datetime="2026-12-09T18:00:00" data-ts="' in page  # date de fermeture, avec le temps restant
    world.reserve(pid, "Bob", [1])
    page = bob.get(f"/raids/{pid}").text
    assert "Je m&#39;inscris avec" not in page and "Modifier mon inscription" in page
    assert 'href="#butin">1/2 jeton(s) posé(s)</a>' in page
    assert page.index('id="butin"') < page.index('id="reserves"')  # la barre suit la table : elle reste à l'écran
    assert "data-chosen='[1]'" in page and 'data-locked=""' in page and "data-save" in page
    # Après l'enregistrement, retour sur la table, message en notification (visible même sur une ancre).
    cid = world.char("Bob").id
    r = bob.http.post(f"/raids/{pid}/reserves", data={"character_id": cid, "item_ids": [1, 3], "csrf": bob.token()},
                      follow_redirects=False)
    assert r.headers["location"] == f"/raids/{pid}?perso={cid}#butin"
    page = bob.get(f"/raids/{pid}").text
    assert '<div class="toasts" role="status" aria-live="polite">' in page and "enregistrées (2/2)" in page
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    page = bob.get(f"/raids/{pid}").text
    assert 'data-locked="1"' in page and "data-save" not in page and "Réserves verrouillées" in page
    bob.post(f"/raids/{pid}/inscription", {"character_id": cid, "status": "declined"})
    assert "Finalement, je viens avec Bob Test</button>" in bob.get(f"/raids/{pid}").text


def test_pages_mention_discord_only_when_the_bot_is_there(world, monkeypatch):
    pid = world.new_raid(W1)
    alice = world.players["Alice"]
    assert "/reserve" not in alice.get(f"/raids/{pid}").text
    s = get_settings()
    for name in ("discord_bot_token", "discord_public_key", "discord_client_id"):
        monkeypatch.setattr(s, name, "x")
    assert "la commande <code>/reserve</code>" in alice.get(f"/raids/{pid}").text


def test_base_page_has_skip_link_and_named_navigation(world):
    page = world.players["Alice"].get("/personnages").text
    assert '<a class="skip" href="#contenu">' in page and '<main id="contenu">' in page
    assert 'aria-label="Navigation principale"' in page and "data-autosubmit" in page
    assert 'id="lock_at" type="datetime-local" name="lock_at" data-suggest' in world.admin.get("/raids/nouveau").text
