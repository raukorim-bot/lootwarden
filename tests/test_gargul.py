import base64
import json
import zlib

from app import gargul


def _payload(players):
    return gargul.build_payload(raid_id="abc", url="https://x/raids/abc", starts_at=1, created_at=1, hidden=False,
                                players=players, hard_reserves=[{"id": 9, "for": "Jean", "note": ""}],
                                consumed_on_use=True)


def test_string_is_base64_zlib_json_without_comma():
    player = gargul.Player("Jean-Dupont", "mage", [1, 1, 2], {1: 20, 2: 0}, {1: "Bâton", 2: "Robe"})
    data = gargul.encode(_payload([player]))
    assert "," not in data  # une virgule ferait prendre le chemin CSV à Gargul
    decoded = json.loads(zlib.decompress(base64.b64decode(data)))
    assert decoded == gargul.decode(data)
    assert decoded["metadata"]["id"] == "abc"
    assert decoded["softreserves"][0]["items"] == [{"id": 1}, {"id": 1}, {"id": 2}]
    assert decoded["softreserves"][0]["class"] == "mage"
    assert decoded["hardreserves"] == [{"id": 9, "for": "Jean", "note": ""}]
    assert decoded["metadata"]["bonusrolls_consumed_on_use"] is True


def test_bonus_sent_to_gargul_only_when_unambiguous():
    same = gargul.Player("A", "mage", [1, 2], {1: 20, 2: 20}, {1: "X", 2: "Y"})
    mixed = gargul.Player("B", "priest", [1, 2], {1: 20, 2: 5}, {1: "X", 2: "Y"})
    none = gargul.Player("C", "rogue", [3], {3: 0}, {3: "Z"})
    payload = _payload([same, mixed, none])
    assert payload["bonusrolls"] == [{"name": "A", "bonus": 20}]
    notes = {p["name"]: p["note"] for p in payload["softreserves"]}
    assert notes["B"] == "SR+ X +20, Y +5"
    assert notes["C"] == ""


def test_player_without_item_is_left_out():
    assert _payload([gargul.Player("A", "mage", [])])["softreserves"] == []
