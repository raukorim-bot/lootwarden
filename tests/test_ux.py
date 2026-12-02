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


# ---------- Formulaires sans friction ----------

def test_long_lists_are_searchable_and_never_preselect_a_wrong_value(world):
    pid = world.new_raid(W1)
    bonus = world.admin.get("/admin/bonus").text
    assert 'name="character_id" required data-combo="Tapez le nom du personnage"><option value="">Choisir…</option>' in bonus
    assert 'name="item_id" required data-combo=' in bonus and "Alice Test (Mage)" in bonus
    assert 'name="instance" data-autosubmit' in bonus
    assert 'name="add_character" data-combo=' in world.admin.get(f"/raids/{pid}").text
    live = world.admin.get(f"/raids/{pid}/direct?objet=1").text
    assert 'name="character_id" required data-combo="Tapez le nom du joueur"' in live
    members = world.admin.get("/membres").text
    assert 'data-filter placeholder="Chercher un joueur ou un personnage…"' in members
    assert 'data-search="alice alice test"' in members and 'name="user_id" required data-combo="Vers quel joueur ?"' in members
    assert '<select id="members_wow_class" name="wow_class" required><option value="">Choisir…</option>' in members
    assert '<label for="members_name">Nom du personnage</label>' in members  # libellé relié à son champ
    # Sans choix, le serveur refuse au lieu de prendre le premier de la liste.
    assert "Nom ou classe invalide" in world.admin.post("/membres/invite", {"name": "Sans Classe", "wow_class": ""}).text


def test_rule_fields_carry_their_bounds(world):
    page = world.admin.get("/reglages").text
    assert 'name="tokens_per_raid" type="number" step="1" value="2" required min="1" max="10"' in page
    assert 'name="ratio" type="number" step="any" value="2" required min="1" max="10"' in page
    assert 'data-rules data-guard' in page


def test_character_form_keeps_what_was_typed_after_an_error(world, browser):
    b = browser()
    b.login("Etourdi")
    page = b.post("/personnages", {"name": "Mon Heros", "wow_class": "", "role": "heal"}).text
    assert "Choisissez la classe" in page and 'value="Mon Heros"' in page
    assert '<option value="heal" selected>' in page
    assert 'value="Mon Heros"' not in b.get("/personnages").text  # une seule fois
    assert "Mon Heros ajouté" in b.post("/personnages", {"name": "Mon Heros", "wow_class": "druid", "role": "heal"}).text


def test_new_raid_is_prefilled_from_the_last_one(world):
    assert 'name="starts_at" required value=""' in world.admin.get("/raids/nouveau").text
    world.new_raid("2035-03-07T20:30", lock_at="2035-03-07T18:00")
    page = world.admin.get("/raids/nouveau").text
    assert 'name="starts_at" required value="2035-03-14T20:30"' in page  # même soir, une semaine après
    assert 'name="lock_at" data-suggest value="2035-03-14T18:00"' in page
    assert '<option value="1" selected>' in page
    world.new_raid("2020-01-01T21:00")  # un vieux raid ne change rien : le plus récent sert de modèle
    assert 'value="2035-03-14T20:30"' in world.admin.get("/raids/nouveau").text


def test_hard_reserve_asks_for_whom(world):
    pid = world.new_raid(W1)
    page = world.admin.get(f"/raids/{pid}").text
    assert 'name="for_name" maxlength="64" placeholder="Pour qui ?' in page
    world.admin.post(f"/raids/{pid}/reserve-ferme", {"item_id": 4, "for_name": "Tank principal"})
    assert "Réserve ferme : Tank principal" in world.admin.get(f"/raids/{pid}").text


def test_one_loot_item_can_be_added_field_by_field(world):
    form = {"item_id": 500, "name": "  Bâton   du Sage ", "boss": "Onyxia", "quality": 5, "slot": "Arme à deux mains",
            "classes": ["mage", "druid", "inconnue"]}
    assert "Bâton du Sage ajouté à la table." in world.admin.post("/butin/onyxias-lair/objet", form).text
    item = world.session.get(world.m.Item, 500)
    assert (item.name, item.quality, item.slot, item.class_keys) == ("Bâton du Sage", 5, "Arme à deux mains", {"mage", "druid"})
    assert "était déjà dans la table" in world.admin.post("/butin/onyxias-lair/objet", form).text
    assert "Indiquez l&#39;identifiant" in world.admin.post("/butin/onyxias-lair/objet", {**form, "item_id": 0}).text
    assert world.players["Alice"].post("/butin/onyxias-lair/objet", form).status_code == 403
    page = world.admin.get("/butin/onyxias-lair").text
    assert '<datalist id="bosses"><option value="Onyxia">' in page and "Coller plusieurs objets d&#39;un coup" not in page
    assert "Coller plusieurs objets d'un coup" in page and "Réglages de l'instance" in page


def test_an_empty_required_field_comes_back_to_the_form_not_a_technical_page(world):
    r = world.admin.http.post("/raids/nouveau", data={"csrf": world.admin.token(), "title": "Sans date"},
                              headers={"referer": "http://testserver/raids/nouveau"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/raids/nouveau"
    assert "Un champ est vide ou invalide" in world.admin.get("/raids/nouveau").text
    # Un référent étranger ne sert jamais d'adresse de retour.
    r = world.admin.http.post("/raids/nouveau", data={"csrf": world.admin.token()},
                              headers={"referer": "https://ailleurs.example/piege"}, follow_redirects=False)
    assert r.headers["location"] == "/"
