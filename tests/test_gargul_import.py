"""Import de l'export de butin de Gargul : tous ses formats, aperçu puis enregistrement."""

import json
import re

import pytest

from app import gargul_import

W1 = "2026-12-09T21:00"
NL = chr(10)


def test_every_gargul_format_reads_the_same_award():
    cases = {
        "tmb": NL.join(["dateTime,character,itemID,offspec,id", "2026-12-09,Alice Test,18205,1,a1b2c3d4e5f6a7b8c9d0"]),
        "custom": "18205;2026-12-09 21:14;Alice Test",
        "rrobin": "18205,2026-12-09 21:14,Alice Test-Forever",
        "dft": "09/12/2026;[18205];Alice Test",
        "json": json.dumps([{"itemID": 18205, "awardedTo": "Alice Test-Forever", "timestamp": 1796850000, "OS": True}]),
    }
    for name, text in cases.items():
        lines, unread = gargul_import.parse(text)
        assert unread == [], name
        assert [(line.item_id, line.winner.split("-")[0]) for line in lines] == [(18205, "Alice Test")], name
    assert gargul_import.parse(cases["tmb"])[0][0].offspec is True
    assert gargul_import.parse(cases["custom"])[0][0].offspec is False
    assert str(gargul_import.parse(cases["dft"])[0][0].day) == "2026-12-09"
    assert gargul_import.parse(NL.join(["n'importe quoi", "", "18205;;"]))[1] == ["n'importe quoi", "18205;;"]


def _post(world, pid, text, **extra):
    return world.admin.post(f"/raids/{pid}/import-gargul", {"text": text, **extra})


def test_preview_writes_nothing_then_apply_creates_the_awards_with_their_bonus(world):
    first = world.new_raid("2026-12-02T21:00")
    world.reserve(first, "Alice", [1])
    world.finish(first)
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [3])
    text = NL.join([
        "1;2026-12-09 21:14;Alice Test",        # réservé, bonus +5
        "4;2026-12-10 00:20;Bob Test-Forever",  # pas réservé, après minuit, avec royaume
        "3;2026-12-09 22:00;_disenchanted",
        "999;2026-12-09 22:10;Bob Test",        # hors table de butin
        "3;2026-12-09 22:20;Inconnu",
        "3;2026-11-25 22:00;Bob Test",          # un autre soir
    ])
    page = _post(world, pid, text).text
    assert world.raid(pid).awards == []
    assert "2 à enregistrer" in page
    for reason in ("désenchanté", "objet hors de la table de butin", "personnage inconnu du site", "autre jour (25/11)"):
        assert reason in page

    _post(world, pid, text, apply="1")
    awards = sorted((a.item_id, a.character.name, a.kind, a.bonus) for a in world.raid(pid).awards)
    assert awards == [(1, "Alice Test", "sr", 5), (4, "Bob Test", "ms", 0)]

    # Recoller le même export ne double rien ; cocher « autres jours » prend la ligne du 25/11.
    _post(world, pid, text, apply="1")
    assert len(world.raid(pid).awards) == 2
    _post(world, pid, text, apply="1", all_days="1")
    assert sorted(a.item_id for a in world.raid(pid).awards) == [1, 3, 4]


def test_offspec_flag_and_renumbered_item_are_understood(world):
    world.admin.post("/butin/onyxias-lair/importer", {"lines": "18423 ; Tête d'Onyxia ; Onyxia ; 4"})
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    text = NL.join(["dateTime,character,itemID,offspec,id", "2026-12-09,Alice Test,18422,0,abcdefabcdefabcdefab",
                    "2026-12-09,Alice Test,4,1,abcdefabcdefabcdefac"])
    _post(world, pid, text, apply="1")
    assert sorted((a.item_id, a.kind) for a in world.raid(pid).awards) == [(4, "os"), (18423, "ms")]


def test_only_officers_import(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.players["Alice"].post(f"/raids/{pid}/import-gargul", {"text": "1;2026-12-09 21:14;Alice Test", "apply": "1"})
    assert world.raid(pid).awards == []


# ---------- Corriger l'aperçu, puis les attributions ----------

SHEET = {"id": 999, "name": "Anneau votif", "qualityId": 4, "inventoryTypeId": 11, "icon": "https://foreverdb.net/icons/1.webp",
         "itemLevel": 65, "requiredLevel": 60, "subclass": "Miscellaneous", "bonding": "Binds when picked up",
         "stats": [{"statId": 7, "stat": "Stamina", "value": 10}, {"statId": 9999, "stat": "Weird Stat", "value": 3}],
         "effects": [{"trigger": "equip", "text": "Brille <b>la nuit</b>."}]}


@pytest.fixture
def foreverdb(monkeypatch):
    """ForeverDB ne connaît que l'objet 999 ; rend la liste des numéros demandés."""
    from app import external, items
    from app.config import get_settings
    asked = []

    def data(item_id):
        asked.append(item_id)
        if item_id != 999:
            raise external.UnknownReference("inconnu")
        return SHEET

    monkeypatch.setattr(get_settings(), "foreverdb_api_key", "test")
    monkeypatch.setattr(external, "foreverdb_item_data", data)
    items._failed.clear()
    yield asked
    items._failed.clear()


def _digest(page):
    return re.search(r'name="digest" value="([^"]+)"', page).group(1)


def _got(world, pid):
    return sorted((a.item_id, a.character.name, a.kind) for a in world.raid(pid).awards)


def test_the_preview_can_be_corrected_line_by_line_and_pasting_again_adds_nothing(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [])
    bob, cleo = world.char("Bob").id, world.char("Cleo").id
    text = NL.join(["1;2026-12-09 21:14;Alice Test", "3;2026-12-09 21:30;Surnom", "4;2026-12-09 21:40;Alice Test"])
    page = _post(world, pid, text).text
    assert "1 à compléter" in page and "Surnom" in page
    fixed = {"digest": _digest(page), "apply": "1", "seen_0": "1", "take_0": "1", "char_0": bob, "kind_0": "os",
             "seen_1": "1", "take_1": "1", "char_1": cleo, "kind_1": "ms", "seen_2": "1", "char_2": world.char("Alice").id}
    _post(world, pid, text, **fixed)
    assert _got(world, pid) == [(1, "Bob Test", "os"), (3, "Cleo Test", "ms")]  # la ligne décochée n'est pas prise

    # La ligne 1 a changé de gagnant, la 3 d'un surnom : toutes deux restent reconnues.
    _post(world, pid, NL.join(text.split(NL)[:2]), apply="1")
    assert len(world.raid(pid).awards) == 2
    # Et le surnom est retenu pour le raid suivant.
    other = world.new_raid("2026-12-10T21:00")
    _post(world, other, "4;2026-12-10 21:14;Surnom", apply="1")
    assert _got(world, other) == [(4, "Cleo Test", "ms")]


def test_corrections_made_on_another_text_are_not_applied(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [])
    page = _post(world, pid, "1;2026-12-09 21:14;Alice Test").text
    reply = _post(world, pid, "4;2026-12-09 21:14;Alice Test", digest=_digest(page), apply="1", seen_0="1", take_0="1",
                  char_0=world.char("Bob").id, kind_0="ms").text
    assert "Le texte collé a changé" in reply
    assert world.raid(pid).awards == []


def test_an_item_missing_from_the_loot_table_is_read_from_foreverdb_and_added(world, foreverdb):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [])
    text = NL.join(["999;2026-12-09 21:14;Alice Test", "998;2026-12-09 21:20;Alice Test"])
    page = _post(world, pid, text).text
    assert "Anneau votif" in page and "sera ajouté à la table de butin" in page
    assert "Anneau votif" not in world.admin.get("/butin/onyxias-lair").text
    _post(world, pid, text, apply="1")
    assert _got(world, pid) == [(999, "Alice Test", "ms")]
    assert "Anneau votif" in world.admin.get("/butin/onyxias-lair").text


def test_an_award_can_be_corrected_afterwards_by_an_officer_only(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    _post(world, pid, "4;2026-12-09 21:14;Alice Test", apply="1")
    url = f"/raids/{pid}/attribution/{world.raid(pid).awards[0].id}/modifier"
    bob = world.char("Bob").id
    world.players["Bob"].post(url, {"character_id": bob, "kind": "ms"})
    assert _got(world, pid) == [(4, "Alice Test", "ms")]
    world.admin.post(url, {"character_id": bob, "kind": "sr"})  # Bob n'a rien réservé
    assert _got(world, pid) == [(4, "Alice Test", "ms")]
    world.admin.post(url, {"character_id": bob, "kind": "os"})
    assert _got(world, pid) == [(4, "Bob Test", "os")]
    page = world.players["Alice"].get(f"/raids/{pid}").text  # le butin se voit sur la page du raid, par tous
    assert "Butin du raid" in page and "Corriger les attributions" not in page


# ---------- Fiche d'un objet ----------

def test_item_sheet_is_fetched_once_and_shown_escaped(world, foreverdb):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [])
    _post(world, pid, "999;2026-12-09 21:14;Alice Test", apply="1")
    assert 'data-tip="999"' in world.players["Bob"].get(f"/raids/{pid}").text
    asked = foreverdb.count(999)
    for _ in range(2):
        tip = world.players["Bob"].get("/objets/999/fiche").text
    assert foreverdb.count(999) == asked  # la fiche vient de la base
    for text in ("Anneau votif", "Niveau d'objet 65", "+10 Endurance", "+3 Weird Stat", "Équipé :", "Repaire d&#39;Onyxia",
                 "Alice Test"):
        assert text in tip, text
    assert "<b>la nuit" not in tip


def test_item_sheet_survives_foreverdb_being_down_and_needs_a_login(world, browser, foreverdb):
    for _ in range(3):
        tip = world.players["Bob"].get("/objets/1/fiche")
    assert tip.status_code == 200 and "Épée" in tip.text and "pas encore connues" in tip.text
    assert foreverdb == [1]  # un échec n'est pas redemandé à chaque survol
    assert world.players["Bob"].get("/objets/123456/fiche").status_code == 404
    assert "Épée" not in browser().get("/objets/1/fiche").text


def test_sheets_are_filled_in_the_background(world, foreverdb):
    import threading

    from app import items
    world.admin.post("/butin/onyxias-lair/importer", {"lines": "999 ; Anneau votif ; Onyxia ; 4"})
    assert items.fill_sheets(threading.Event(), pause=0) == 1
    assert sorted(foreverdb) == [1, 2, 3, 4, 999]
    assert items.fill_sheets(threading.Event(), pause=0) == 0 and len(foreverdb) == 5  # rien n'est relu avant une semaine
