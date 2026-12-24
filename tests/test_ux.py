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


def test_absence_is_one_click_away_whatever_the_answer(world):
    """« Absent » sans ouvrir « Modifier mon inscription » : avant de s'inscrire, inscrit, ou pris (avec confirmation)."""
    pid = world.new_raid(W1)
    bob = world.players["Bob"]
    cid = world.char("Bob").id

    def quick(page):  # ce qui est hors du bloc replié « Modifier mon inscription »
        return page[page.index('id="inscription"'):page.index("<details><summary>", page.index('id="inscription"'))]

    assert 'value="declined" title="Prévenez les officiers' in quick(bob.get(f"/raids/{pid}").text)
    bob.post(f"/raids/{pid}/inscription", {"character_id": cid, "status": "signed"})
    page = quick(bob.get(f"/raids/{pid}").text)
    assert 'value="declined">Je serai absent</button>' in page and "data-confirm" not in page
    world.session.expire_all()
    world.raid(pid).signups[0].status = "confirmed"
    world.session.commit()
    assert "libère votre place" in quick(bob.get(f"/raids/{pid}").text)
    bob.post(f"/raids/{pid}/inscription", {"character_id": cid, "status": "declined"})
    page = quick(bob.get(f"/raids/{pid}").text)
    assert "Finalement, je viens avec Bob Test</button>" in page and 'value="declined"' not in page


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
    page = world.admin.get(f"/admin/types/{world.default_type().id}").text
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


def test_officer_pilots_the_raid_from_the_top_of_the_page(world):
    """Le panneau de pilotage dit où en est le raid et ne montre que les gestes de l'étape en cours."""
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [])
    admin = world.admin
    page = admin.get(f"/raids/{pid}").text
    assert page.index('id="gestion"') < page.index('id="butin"')  # avant la table de butin, pas tout en bas
    assert "Pilotage du raid" not in world.players["Alice"].get(f"/raids/{pid}").text
    assert "<b>2/40</b> inscrits" in page and "<b>1</b> jetons posés" in page and '<li class="warn"><b>1</b> sans réserve' in page
    bob = world.char("Bob").id
    assert f'<a href="?perso={bob}#butin" title="Poser les réserves de Bob Test à sa place">Bob Test</a>' in page
    assert 'value="locked">Verrouiller les réserves' in page and "3. Terminer le raid" not in page
    assert "Rappel Discord" not in page  # Discord pas branché : pas de bouton qui échouerait
    assert 'href="/membres#invite"' in page and 'id="invite"' in admin.get("/membres").text
    admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    page = admin.get(f"/raids/{pid}").text
    for step in ("1. Export Gargul", "2. Raid en direct", "3. Terminer le raid", "Rouvrir les réserves"):
        assert step in page
    assert 'data-confirm="Terminer le raid ? Les présences sont figées' in page
    assert "Verrouiller les réserves</button>" not in page
    admin.post(f"/raids/{pid}/statut", {"status": "done"})
    page = admin.get(f"/raids/{pid}").text
    assert "Préparer le raid suivant" in page and "Rouvrir le raid" in page and "Sans réserve :" not in page
    assert f'action="/raids/{pid}/supprimer"' in page


def test_reminder_button_follows_discord(world, monkeypatch):
    from app import discord_bot, notify
    pid = world.new_raid(W1)
    world.reserve(pid, "Bob", [])
    sent = []
    monkeypatch.setattr(discord_bot, "ready", lambda: True)
    monkeypatch.setattr(notify, "send_reminder", lambda raid: sent.append(raid.public_id))
    page = world.admin.get(f"/raids/{pid}").text
    assert "Envoyer un rappel sur Discord aux 1 inscrit(s) sans réserve ?" in page
    # Le bot seul suffit (rappel en privé), sans webhook ni salon d'annonces.
    assert "Rappel envoyé sur Discord." in world.admin.post(f"/raids/{pid}/rappel", {}).text and sent == [pid]


def test_live_page_carries_the_evening(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    admin = world.admin
    page = admin.get(f"/raids/{pid}/direct").text
    assert "Réserves encore ouvertes" in page and 'value="locked">Verrouiller maintenant' in page
    r = admin.http.post(f"/raids/{pid}/statut", data={"status": "locked", "then": "direct", "csrf": admin.token()},
                        follow_redirects=False)
    assert r.headers["location"] == f"/raids/{pid}/direct"  # on reste sur la page du soir
    admin.post(f"/raids/{pid}/attribuer", {"item_id": 1, "character_id": world.char("Alice").id, "kind": "sr", "roll": "57"})
    page = admin.get(f"/raids/{pid}/direct").text
    assert '<span class="tag locked" title="Déjà attribué ce soir">✓ Alice Test</span>' in page
    assert 'value="done">Terminer le raid' in page and f'href="/raids/{pid}#gestion">roster' in page
    admin.post(f"/raids/{pid}/statut", {"status": "done"})
    assert 'value="done">Terminer le raid' not in admin.get(f"/raids/{pid}/direct").text


def test_new_raid_offers_to_repeat_the_last_one(world):
    admin = world.admin
    assert "Même raid que la dernière fois" not in admin.get("/raids/nouveau").text  # aucun raid encore
    pid = world.new_raid("2031-03-05T21:00", lock_at="2031-03-05T18:00")
    world.reserve(pid, "Alice", [1])
    page = admin.get("/raids/nouveau").text
    assert f'action="/raids/{pid}/dupliquer"' in page and 'name="days" value="7"' in page and "Ou un raid différent" in page
    admin.post(f"/raids/{pid}/dupliquer", {"days": 7, "copy_roster": "1", "copy_reserves": "1"})
    copy = world.raid(world.session.scalars(world.select(world.m.Raid).order_by(world.m.Raid.id.desc())).first().public_id)
    assert f"{copy.starts_at:%Y-%m-%dT%H:%M}" == "2031-03-12T21:00" and [r.item_id for r in copy.reserves] == [1]


def test_raid_page_reminds_the_player_of_bonuses_and_last_choices(world):
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1, 3])
    world.finish(first, winners={"Alice": 3})
    alice, cid = world.players["Alice"], world.char("Alice").id
    # Raid terminé : ce qu'il a changé pour le joueur.
    page = alice.get(f"/raids/{first}").text
    assert "Ce que ce raid a changé" in page and "vous gagnez un bonus de <strong>+5</strong> sur cet objet" in page
    assert "Obtenu : le bonus repart de zéro." in page
    # Accueil : ses bonus, avec le suivant.
    home = alice.get("/").text
    assert "Mes bonus de chance" in home and "1 raid(s) sans l'obtenir" in home and ">+10</td>" in home
    assert "Aucun bonus pour l'instant" in world.players["Bob"].get("/").text
    # Raid suivant : inscription, rappel du dernier raid, reprise en un clic (sans l'objet obtenu).
    pid = world.new_raid("2026-12-16T21:00")
    alice.post(f"/raids/{pid}/inscription", {"character_id": cid})
    page = alice.get(f"/raids/{pid}").text
    assert "+10 si vous le ratez encore" in page and "Au dernier raid (09/12), vous aviez réservé" in page
    assert "Reprendre cette réserve</button>" in page and "sans l&#39;objet déjà obtenu" in page
    assert "Venir au raid sans réserver un de ces objets remet son bonus à zéro." in page
    assert 'data-text="S&#39;il n&#39;est pas réservé à ce raid, ce bonus repart de zéro."' in page
    memo = services.memory(world.session, world.raid(pid), world.char("Alice"))
    assert memo["suggest"] == [1] and [r["item"].id for r in memo["forgotten"]] == [1]
    world.reserve(pid, "Alice", memo["suggest"])
    page = alice.get(f"/raids/{pid}").text
    assert "Reprendre cette réserve" not in page
    assert services.memory(world.session, world.raid(pid), world.char("Alice"))["forgotten"] == []
    # Un objet passé en réserve ferme n'est plus proposé.
    world.reserve(pid, "Alice", [])
    world.admin.post(f"/raids/{pid}/reserve-ferme", {"item_id": 1})
    memo = services.memory(world.session, world.raid(pid), world.char("Alice"))
    assert memo["suggest"] == [] and memo["forgotten"] == [] and "hors réserves" in alice.get(f"/raids/{pid}").text


def test_signup_takes_the_role_and_character_of_last_time(world):
    alice = world.players["Alice"]
    alice.post("/personnages", {"name": "Alice Bis", "wow_class": "priest", "role": "heal"})
    world.session.expire_all()
    bis = world.session.scalar(world.select(world.m.Character).where(world.m.Character.name == "Alice Bis"))
    first = world.new_raid(W1)
    alice.post(f"/raids/{first}/inscription", {"character_id": bis.id, "role": "ranged"})
    user = world.session.get(world.m.User, bis.user_id)
    assert services.usual_character(world.session, user).id == bis.id  # pas le personnage principal : le dernier inscrit
    pid = world.new_raid("2026-12-16T21:00")
    page = alice.get(f"/raids/{pid}").text
    assert "Je m&#39;inscris avec Alice Bis</button>" in page and "En DPS distance, comme à votre dernière inscription" in page
    alice.post(f"/raids/{pid}/inscription", {"character_id": bis.id})
    assert [(s.character.name, s.role) for s in world.raid(pid).signups] == [("Alice Bis", "ranged")]


def test_delete_button_sits_in_the_pilot_bar_with_a_clear_confirmation(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1, 3])
    page = world.admin.get(f"/raids/{pid}").text
    pilot = page[page.index('id="gestion"'):page.index("<details", page.index('id="gestion"'))]
    # Visible sans rien déplier : dans la barre « Pilotage du raid », avant les volets repliés.
    assert f'action="/raids/{pid}/supprimer"' in pilot and "Supprimer le raid</button>" in pilot
    assert page.count(f'action="/raids/{pid}/supprimer"') == 1
    assert "Ses 1 inscription(s) et ses 2 réserve(s) partent avec lui. C'est définitif." in pilot
    assert "Supprimer le raid" not in world.players["Alice"].get(f"/raids/{pid}").text  # pas pour un membre
    world.finish(pid, winners={"Alice": 1})
    page = world.admin.get(f"/raids/{pid}").text
    assert f'action="/raids/{pid}/supprimer"' not in page and "retirez-les avant de le supprimer" in page


def test_the_live_page_shows_the_sheet_of_the_dropped_item_next_to_the_rolls(world):
    """En direct : la fiche de l'objet choisi est à l'écran sans survol, et chaque objet de la table se survole."""
    import json

    from app.models import Item
    pid = world.new_raid("2026-12-09T21:00")
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [1])
    item = world.session.get(Item, 1)
    item.sheet = json.dumps({"itemLevel": 71, "bonding": "Binds when picked up", "stats": [{"statId": 7, "value": 14}],
                             "effects": [{"trigger": "equip", "text": "Augmente vos chances de toucher de 1 %."}]})
    world.session.commit()
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    page = world.admin.get(f"/raids/{pid}/direct?objet=1").text
    sheet = page.split('class="item-sheet"')[1].split("</aside>")[0]
    assert "Niveau d'objet 71" in sheet and "+14 Endurance" in sheet and "Lié quand ramassé" in sheet
    assert "Équipé : Augmente vos chances de toucher de 1 %." in sheet and "Déjà reçu par" not in sheet
    assert page.count('class="drop ') == 4 and 'class="drop current "' in page and page.count('data-tip="1"') >= 2
    assert "data-tie hidden" in page and page.count('<tr data-bonus=') == 2
    # Attribué : sa carte le dit, avec le nom du gagnant, et le compteur d'attributions suit.
    world.admin.post(f"/raids/{pid}/attribuer", {"item_id": 1, "character_id": world.char("Alice").id, "kind": "sr",
                                                 "roll": "88"})
    page = world.admin.get(f"/raids/{pid}/direct").text
    assert 'class="drop  got"' in page and "✓ Alice Test" in page and "1 objet(s) attribué(s)" in page
    assert 'class="item-sheet"' not in page  # aucun objet choisi : pas de fiche

