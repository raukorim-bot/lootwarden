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


class Reply:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        return self._data


class FakeForeverDB:
    """Répond comme l'API réelle, relevée le 03/12/2026 (fiche d'Onyxia, objet caché, recherche)."""

    ONYXIA = {"id": 249, "name": "Repaire d'Onyxia", "nameEn": "Onyxia's Lair", "kind": "raid", "players": 40,
              "loot": {"seenInForever": 0, "classicOnly": 82, "clientClues": 0}, "bosses": ["Onyxia"],
              "notableLoot": [{"itemId": 11302, "name": "Uther's Strength", "why": ["top pick"]}]}

    def __init__(self):
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, params=None, headers=None):
        self.calls.append((url, dict(params or {}), dict(headers or {})))
        path = url.split("/api/v1")[1]
        if path == "/dungeons":
            page = [{"id": 409, "name": "Cœur du Magma", "nameEn": "Molten Core"}, self.ONYXIA]
            return Reply(200, {"data": page if not params.get("offset") else [], "meta": {"total": 2}})
        if path == "/dungeons/249":
            return Reply(200, {"data": self.ONYXIA})
        if path == "/items/15138":
            return Reply(200, {"data": {"id": 15138, "name": "Cape en écailles d'Onyxia", "qualityId": 3,
                                        "inventoryTypeId": 16, "inventoryType": "Back", "icon": "https://foreverdb.net/icons/1.webp"}})
        if path == "/items/18813":
            return Reply(200, {"data": {"id": 18813, "name": None, "hidden": True, "slot": "Finger"}})
        if path == "/items":
            row = {"id": 15138, "name": "Cape en écailles d'Onyxia", "qualityId": 3, "inventoryTypeId": 16}
            return Reply(200, {"data": [row]})
        return Reply(403 if path == "/items/1" else 404, {})


def test_foreverdb_real_shapes(monkeypatch):
    from app.config import get_settings
    api = FakeForeverDB()
    monkeypatch.setattr(get_settings(), "foreverdb_api_key", "fdb_test")
    monkeypatch.setattr(external, "_client", lambda **kw: api)
    sheet = external.foreverdb_dungeon("onyxias-lair")  # un nom : retrouvé dans la liste, quelle que soit la ponctuation
    assert sheet == {"id": "249", "name": "Repaire d'Onyxia", "bosses": ["Onyxia"], "items": [], "seen": 0, "classic": 82}
    url, params, headers = api.calls[-1]
    assert url == "https://api.foreverdb.net/api/v1/dungeons/249" and params == {"lang": "fr"}
    assert headers == {"X-API-Key": "fdb_test"}
    api.calls.clear()
    assert external.foreverdb_dungeon("249")["bosses"] == ["Onyxia"] and len(api.calls) == 1  # un numéro : un seul appel
    assert external.foreverdb_item(15138) == {"id": 15138, "name": "Cape en écailles d'Onyxia", "quality": 3, "slot": "Dos",
                                              "icon": "https://foreverdb.net/icons/1.webp", "hidden": False}
    assert external.foreverdb_item(18813) == {"id": 18813, "name": "", "quality": None, "slot": "Doigt", "icon": "",
                                              "hidden": True}
    assert external.foreverdb_search("cape")[0]["slot"] == "Dos" and api.calls[-1][1] == {"q": "cape", "limit": 12, "lang": "fr"}
    for ref, message in (("hyjal-summit", "ne connaît pas encore l'instance"), ("999", "ne connaît pas cette référence")):
        try:
            external.foreverdb_dungeon(ref)
            raise AssertionError("aurait dû échouer")
        except external.ExternalError as exc:
            assert message in str(exc)
    try:
        external.foreverdb_item(1)
        raise AssertionError("aurait dû échouer")
    except external.ExternalError as exc:
        assert "refuse la clé" in str(exc)


def test_sync_says_plainly_when_the_api_has_no_loot_yet(world, monkeypatch):
    from app.config import get_settings
    api = FakeForeverDB()
    monkeypatch.setattr(get_settings(), "foreverdb_api_key", "fdb_test")
    monkeypatch.setattr(external, "_client", lambda **kw: api)
    world.admin.post("/butin/onyxias-lair/synchroniser", {})
    world.session.expire_all()
    ony = world.session.scalar(world.select(world.m.Instance).where(world.m.Instance.slug == "onyxias-lair"))
    assert ony.sync_status.startswith("ForeverDB ne publie pas encore le butin de cette instance (0 vus dans Forever, 82 connus")
    assert "Boss : Onyxia." in ony.sync_status and ony.source_ref == "249" and len(ony.loot) == 4  # rien d'importé à tort
    # Ajout par numéro : ForeverDB fournit le nom français, la qualité, l'emplacement et l'icône.
    added = world.admin.post("/butin/onyxias-lair/objet", {"item_id": 15138, "boss": "Onyxia"}).text
    assert "Cape en écailles d&#39;Onyxia ajouté" in added
    item = world.session.get(world.m.Item, 15138)
    assert (item.name, item.quality, item.slot) == ("Cape en écailles d'Onyxia", 3, "Dos")
    assert item.icon == "https://foreverdb.net/icons/1.webp"
    # Objet que le jeu cache encore : le nom est demandé, l'emplacement vient quand même de ForeverDB.
    assert "objet caché par le jeu" in world.admin.post("/butin/onyxias-lair/objet", {"item_id": 18813}).text
    world.admin.post("/butin/onyxias-lair/objet", {"item_id": 18813, "name": "Anneau de lien", "quality": "4"})
    ring = world.session.get(world.m.Item, 18813)
    assert (ring.name, ring.quality, ring.slot) == ("Anneau de lien", 4, "Doigt")
    found = world.admin.get("/recherche-objets?q=cape").json()
    assert found["items"][0]["id"] == 15138 and world.admin.get("/recherche-objets?q=ca").json() == {"items": []}
    assert world.players["Alice"].get("/recherche-objets?q=cape").status_code == 403


def test_foreverdb_parser_survives_unknown_shapes():
    assert external.parse_foreverdb_dungeon({"data": []}) == []
    assert external.parse_foreverdb_dungeon({"data": {"bosses": [{"name": "X", "loot": [{"name": "sans id"}]}]}}) == []


def test_manual_import_lines():
    rows, errors = loot.parse_manual("18814 ; Collier ; Ragnaros ; 4 ; Cou ; Prêtre, Mage\n\nabc ; x\n17078\tCape")
    assert rows[0] == {"id": 18814, "name": "Collier", "boss": "Ragnaros", "quality": 4, "slot": "Cou",
                       "classes": "priest,mage"}
    assert rows[1]["id"] == 17078 and rows[1]["quality"] == 4
    assert len(errors) == 1 and "ligne 3" in errors[0]
