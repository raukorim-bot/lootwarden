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

    # Forme de `?loot=full`, relevée le 03/12/2026.
    FULL = {"bosses": [{"name": "Onyxia", "order": 1, "encounterId": 1084, "loot": [
        {"itemId": 18422, "name": "Tête d'Onyxia", "quality": "Epic", "qualityId": 4, "slot": None, "classes": None,
         "icon": "https://foreverdb.net/icons/134153.webp", "source": "classic", "seenInForever": False,
         "dropChancePercent": 100.0},
        {"itemId": 18705, "name": "Tendon de dragon noir adulte", "quality": "Epic", "qualityId": 4, "slot": None,
         "classes": ["Hunter"], "icon": "", "source": "classic", "dropChancePercent": 40.0},
        {"itemId": 13053, "name": "Doombringer", "quality": "Rare", "qualityId": 3, "slot": "Two-Hand", "classes": None,
         "icon": "", "source": "classic", "dropChancePercent": 2.52},
        {"itemId": 271202, "name": "Brassards", "quality": "Rare", "qualityId": 3, "slot": "Wrist", "classes": None,
         "icon": "", "source": "seen", "seenInForever": True, "timesSeen": 11, "dropChancePercent": 45.83}]}],
        "trashLoot": [{"itemId": 2976, "name": "Gants de chasse", "quality": "Uncommon", "qualityId": 2,
                       "slot": "Hands", "classes": None, "icon": "", "source": "seen", "from": "Gardien"},
                      {"itemId": 2977, "name": "Bague", "quality": "Rare", "qualityId": 3, "slot": "Finger",
                       "classes": None, "icon": "", "source": "seen", "from": "Gardien"}],
        "lootCount": 6, "build": "1.60.1.71139"}

    def __init__(self, full=False):
        self.calls = []
        self.full = self.FULL if full else {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, params=None, headers=None):
        self.calls.append((url, dict(params or {}), dict(headers or {})))
        path = url.split("/api/v1")[1]
        if path == "/dungeons":
            page = [{"id": 409, "name": "Cœur du Magma", "nameEn": "Molten Core"}, self.ONYXIA,
                    {"id": 3052, "name": "The Barrow Deeps", "nameEn": "The Barrow Deeps"}]
            return Reply(200, {"data": page if not params.get("offset") else [], "meta": {"total": 2}})
        if path == "/dungeons/249":
            return Reply(200, {"data": {**self.ONYXIA, **self.full} if params.get("loot") == "full" else self.ONYXIA})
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
    assert url == "https://api.foreverdb.net/api/v1/dungeons/249" and params == {"lang": "fr", "loot": "full"}
    assert headers == {"X-API-Key": "fdb_test"}
    # L'article de tête ne compte pas : « barrow-deeps » retrouve « The Barrow Deeps ».
    assert external.foreverdb_find_instance("barrow-deeps")["id"] == 3052
    assert external.foreverdb_find_instance("the-barrow-deeps")["id"] == 3052
    assert external.foreverdb_find_instance("deeps") is None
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


def test_full_loot_is_read_by_boss_and_filtered_by_quality(world, monkeypatch):
    from app.config import get_settings
    api = FakeForeverDB(full=True)
    monkeypatch.setattr(get_settings(), "foreverdb_api_key", "fdb_test")
    monkeypatch.setattr(external, "_client", lambda **kw: api)
    items = {i["id"]: i for i in external.foreverdb_dungeon("249")["items"]}
    assert len(items) == 6
    assert (items[13053]["quality"], items[13053]["slot"], items[13053]["source"]) == (3, "Arme à deux mains", "classic")
    assert (items[18705]["classes"], items[18705]["chance"], items[18705]["boss"]) == ("hunter", 40.0, "Onyxia")
    assert (items[2977]["boss"], items[2977]["slot"], items[2977]["source"]) == ("Hors boss", "Doigt", "seen")

    def synced():
        world.admin.post("/butin/onyxias-lair/synchroniser", {})
        world.session.expire_all()
        ony = world.session.scalar(world.select(world.m.Instance).where(world.m.Instance.slug == "onyxias-lair"))
        return ony, {(li.item_id, li.boss) for li in ony.loot if not li.manual}

    # Vu dans Forever : dès le rare. Connu de Classic seulement : épique. L'inhabituel reste dehors.
    ony, auto = synced()
    assert auto == {(18422, "Onyxia"), (18705, "Onyxia"), (271202, "Onyxia"), (2977, "Hors boss")}
    assert ony.sync_status == ("OK : 4 objets lus, 4 ajoutés. 2 viennent de Classic et ne sont pas encore confirmés "
                               "dans Forever : à vérifier.")
    assert world.session.get(world.m.Item, 18705).classes == "hunter"
    manual = sum(1 for li in ony.loot if li.manual)
    # ForeverDB retire un objet : la ligne part, sauf si quelqu'un l'a réservé ; la saisie manuelle ne bouge pas.
    raid = world.m.Raid(public_id="stale1", title="Ony", instance_id=ony.id, starts_at=ony.synced_at)
    world.session.add(raid)
    world.session.flush()
    world.session.add(world.m.HardReserve(raid_id=raid.id, item_id=18705))
    world.session.commit()
    monkeypatch.setattr(api, "full", {**api.FULL, "bosses": [{"name": "Onyxia", "loot": api.FULL["bosses"][0]["loot"][3:]}]})
    ony, auto = synced()
    assert auto == {(18705, "Onyxia"), (271202, "Onyxia"), (2977, "Hors boss")}
    assert "1 retirés" in ony.sync_status and sum(1 for li in ony.loot if li.manual) == manual
    # Réglage : ne rien reprendre de Classic, tout prendre de Forever.
    monkeypatch.setattr(get_settings(), "foreverdb_min_quality", 2)
    assert (2976, "Hors boss") in synced()[1]
    monkeypatch.setattr(get_settings(), "foreverdb_min_quality", 6)
    assert synced()[0].sync_status.startswith("ForeverDB publie 3 objets pour cette instance, aucun de la qualité retenue")


def test_foreverdb_parser_survives_unknown_shapes():
    assert external.parse_foreverdb_dungeon({"data": []}) == []
    assert external.parse_foreverdb_dungeon({"data": {"bosses": [{"name": "X", "loot": [{"name": "sans id"}]}]}}) == []


def test_manual_import_lines():
    rows, errors = loot.parse_manual("18814 ; Collier ; Ragnaros ; 4 ; Cou ; Prêtre, Mage\n\nabc ; x\n17078\tCape")
    assert rows[0] == {"id": 18814, "name": "Collier", "boss": "Ragnaros", "quality": 4, "slot": "Cou",
                       "classes": "priest,mage"}
    assert rows[1]["id"] == 17078 and rows[1]["quality"] == 4
    assert len(errors) == 1 and "ligne 3" in errors[0]
