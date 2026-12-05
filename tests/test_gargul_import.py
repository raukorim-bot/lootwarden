"""Import de l'export de butin de Gargul : tous ses formats, aperçu puis enregistrement."""

import json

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
    assert "Enregistrer 2 attribution(s)" in page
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
