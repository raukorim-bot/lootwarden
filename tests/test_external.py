from app import external, loot


def test_character_slug():
    assert external.character_slug("  Jean  Dupont ") == "jean-dupont"
    assert external.character_slug("Jean-Dupont") == "jean-dupont"


def test_foreverdb_parser_reads_bosses_and_flat_loot():
    payload = {"data": {"name": "Onyxia", "bosses": [
        {"name": "Onyxia", "loot": [{"itemId": 17078, "name": "Cape", "quality": 4, "chance": 12.5},
                                    {"item": {"id": 17064, "name": "Shard"}, "dropChance": 3}]}],
        "loot": [{"id": 18205, "name": "Eskhandar", "classes": ["Rogue", "Guerrier"]}]}}
    items = external.parse_foreverdb_dungeon(payload)
    assert [(i["id"], i["boss"]) for i in items] == [(17078, "Onyxia"), (17064, "Onyxia"), (18205, "")]
    assert items[0]["chance"] == 12.5
    assert items[2]["classes"] == "rogue,warrior"


def test_foreverdb_parser_survives_unknown_shapes():
    assert external.parse_foreverdb_dungeon({"data": []}) == []
    assert external.parse_foreverdb_dungeon({"data": {"bosses": [{"name": "X", "loot": [{"name": "sans id"}]}]}}) == []


def test_manual_import_lines():
    rows, errors = loot.parse_manual("18814 ; Collier ; Ragnaros ; 4 ; Cou ; Prêtre, Mage\n\nabc ; x\n17078\tCape")
    assert rows[0] == {"id": 18814, "name": "Collier", "boss": "Ragnaros", "quality": 4, "slot": "Cou",
                       "classes": "priest,mage"}
    assert rows[1]["id"] == 17078 and rows[1]["quality"] == 4
    assert len(errors) == 1 and "ligne 3" in errors[0]
