"""Parcours complet : personnages, raid, réserves, fin de raid, bonus au raid suivant, export Gargul."""

import re

from sqlalchemy import select

from app import gargul
from app.models import Award, Character, Raid, Reserve

LOOT = "1 ; Épée ; Onyxia ; 4\n2 ; Robe ; Onyxia ; 4 ; Torse ; Mage\n3 ; Anneau ; Onyxia"


def _setup(browser):
    officer = browser()
    officer.login("Chef", "officer")
    officer.post("/butin/onyxias-lair/importer", {"lines": LOOT})
    players = {}
    for name, cls in (("Alice", "mage"), ("Bob", "warrior")):
        b = browser()
        b.login(name)
        r = b.post("/personnages", {"name": f"{name} Test", "wow_class": cls, "role": "melee"})
        assert f"{name} Test" in r.text
        players[name] = b
    return officer, players


def _raid(officer, session, start):
    officer.post("/raids/nouveau", {"instance_id": 1, "title": f"Ony {start}", "starts_at": start})
    session.expire_all()
    return session.scalars(select(Raid).order_by(Raid.id.desc())).first().public_id


def _char(session, name):
    return session.scalar(select(Character).where(Character.name == f"{name} Test"))


def _reserve(b, session, pid, name, items):
    cid = _char(session, name).id
    b.post(f"/raids/{pid}/inscription", {"character_id": cid, "status": "signed"})
    return b.post(f"/raids/{pid}/reserves", {"character_id": cid, "item_ids": items})


def test_bonus_grows_after_a_raid_without_the_item(browser, session):
    officer, players = _setup(browser)
    first = _raid(officer, session, "2026-12-09T21:00")
    assert "enregistrées (2/2)" in _reserve(players["Alice"], session, first, "Alice", [1, 3]).text
    _reserve(players["Bob"], session, first, "Bob", [1])
    # Bob gagne l'épée ; Alice repart sans rien.
    officer.post(f"/raids/{first}/statut", {"status": "locked"})
    bob_id = _char(session, "Bob").id
    r = officer.post(f"/raids/{first}/attribuer", {"item_id": 1, "character_id": bob_id, "kind": "sr", "roll": "88"})
    assert "Attribué à Bob Test" in r.text
    officer.post(f"/raids/{first}/statut", {"status": "done"})

    second = _raid(officer, session, "2026-12-16T21:00")
    _reserve(players["Alice"], session, second, "Alice", [1])
    _reserve(players["Bob"], session, second, "Bob", [1])
    page = officer.get(f"/raids/{second}/direct?objet=1").text
    rows = dict(re.findall(r'<tr data-bonus="(\d+)">\s*<td><span class="char c-\w+" title="[^"]*">(\w+) Test', page))
    assert rows == {"5": "Alice", "0": "Bob"}  # Alice : une tentative ; Bob : remis à zéro par son gain

    export = officer.get(f"/raids/{second}/gargul").text
    data = re.search(r'id="gargul">([^<]+)<', export).group(1).strip()
    payload = gargul.decode(data)
    assert payload["bonusrolls"] == [{"name": "Alice Test", "bonus": 5}]
    reserved = {p["name"]: [i["id"] for i in p["items"]] for p in payload["softreserves"]}
    assert reserved == {"Alice Test": [1], "Bob Test": [1]}

    # Le gain en réserve garde le bonus appliqué.
    officer.post(f"/raids/{second}/attribuer", {"item_id": 1, "character_id": _char(session, "Alice").id, "kind": "sr"})
    session.expire_all()
    assert session.scalars(select(Award).order_by(Award.id.desc())).first().bonus == 5


def test_reserve_rules_are_enforced(browser, session):
    officer, players = _setup(browser)
    pid = _raid(officer, session, "2026-12-09T21:00")
    alice, bob = players["Alice"], players["Bob"]
    assert "jeton(s) au plus par raid" in _reserve(alice, session, pid, "Alice", [1, 2, 3]).text
    assert "au plus sur un même objet" in _reserve(alice, session, pid, "Alice", [1, 1]).text
    assert "autres classes" in _reserve(bob, session, pid, "Bob", [2]).text
    assert "absent de la table" in _reserve(bob, session, pid, "Bob", [999]).text
    # Un joueur ne touche pas aux réserves d'un autre.
    alice_id = _char(session, "Alice").id
    assert bob.post(f"/raids/{pid}/reserves", {"character_id": alice_id, "item_ids": [1]}).status_code == 404
    # Réserve ferme : l'objet n'est plus réservable.
    officer.post(f"/raids/{pid}/reserve-ferme", {"item_id": 3, "for_name": "Chef"})
    assert "est en réserve ferme" in _reserve(alice, session, pid, "Alice", [3]).text
    # Verrouillé : plus de changement pour un joueur.
    _reserve(alice, session, pid, "Alice", [1])
    officer.post(f"/raids/{pid}/statut", {"status": "locked"})
    assert "Les réserves sont verrouillées" in _reserve(alice, session, pid, "Alice", [2]).text
    session.expire_all()
    assert [r.item_id for r in session.scalars(select(Reserve))] == [1]


def test_pages_need_login_and_officer_rank(browser, session):
    officer, players = _setup(browser)
    pid = _raid(officer, session, "2026-12-09T21:00")
    anonymous = browser()
    assert "Connexion de test" in anonymous.get("/raids").text
    alice = players["Alice"]
    for url in ("/admin/types", "/membres", f"/raids/{pid}/gargul", f"/raids/{pid}/direct", "/raids/nouveau"):
        assert alice.get(url).status_code == 403, url
    assert alice.post("/admin/types/1", {"name": "X", "tokens_per_raid": "5"}).status_code == 403
    # Sans jeton de formulaire, un POST est refusé.
    assert alice.http.post("/personnages", data={"name": "X Y", "wow_class": "mage"}).status_code == 403


def test_settings_are_saved_and_frozen_at_lock(browser, session):
    officer, players = _setup(browser)
    pid = _raid(officer, session, "2026-12-09T21:00")
    form = {"tokens_per_raid": "3", "max_same_item": "2", "max_chars_per_item": "0", "visibility": "public",
            "formula": "linear", "base": "5", "ratio": "2", "increment": "15", "steps": "5,10", "cap": "0",
            "bonus_mode": "add", "trigger": "per_raid", "on_change": "bank", "absences_tolerated": "-1",
            "duplicate_effect": "label", "scope": "account"}
    form["name"] = "Raid de guilde"  # (les règles de la guilde sont celles du type de raid par défaut)
    assert "Type « Raid de guilde » enregistré" in officer.post("/admin/types/1", form).text
    assert "enregistrées (3/3)" in _reserve(players["Alice"], session, pid, "Alice", [1, 1, 3]).text
    officer.post(f"/raids/{pid}/statut", {"status": "locked"})
    officer.post("/admin/types/1", {**form, "tokens_per_raid": "1"})
    session.expire_all()
    assert session.scalar(select(Raid)).rules["tokens_per_raid"] == 3
    assert "Valeur refusée" in officer.post("/admin/types/1", {**form, "tokens_per_raid": "99"}).text
