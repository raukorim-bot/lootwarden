"""Chaque fonctionnalité vérifiée de bout en bout : la requête passe par HTTP, le résultat est relu en base."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app import external, gargul
from app.config import get_settings
from app.deps import now_local
from app.models import Adjustment, AuditLog, Award, Character, HardReserve, Instance, InstanceItem, Raid, Reserve, Signup, User
from app.routes_core import loot_by_boss

W1, W2, W3, W4 = "2026-12-09T21:00", "2026-12-16T21:00", "2026-12-23T21:00", "2026-12-30T21:00"


# ---------- Moteur de bonus, règle par règle ----------

def test_bonus_follows_the_exponential_curve_week_after_week(world):
    seen = []
    for start in (W1, W2, W3, W4):
        pid = world.new_raid(start)
        world.reserve(pid, "Alice", [1])
        seen.append(world.bonuses(pid)["Alice"][1])
        world.finish(pid)
    assert seen == [0, 5, 10, 20]


def test_per_drop_trigger_only_counts_when_the_item_went_to_someone_else(world):
    world.set_rules(trigger="per_drop")
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1, 3])
    world.reserve(first, "Bob", [1])
    world.finish(first, winners={"Bob": 1})
    second = world.new_raid(W2)
    world.reserve(second, "Alice", [1, 3])
    assert world.bonuses(second)["Alice"] == {1: 5, 3: 0}  # l'épée est tombée, pas l'anneau


def test_absence_keeps_then_loses_the_bonus(world):
    world.set_rules(absences_tolerated=1)
    for i, start in enumerate((W1, W2, W3)):
        pid = world.new_raid(start)
        world.reserve(pid, "Alice", [1])
        world.finish(pid, absent=["Alice"] if i else [])
    last = world.new_raid(W4)
    world.reserve(last, "Alice", [1])
    assert world.bonuses(last)["Alice"][1] == 0  # deux absences d'affilée, une seule tolérée
    world.set_rules(absences_tolerated=2)
    assert world.bonuses(last)["Alice"][1] == 5


def test_bench_counts_as_presence_only_when_the_rule_says_so(world):
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1])
    world.finish(first, bench=["Alice"])
    second = world.new_raid(W2)
    world.reserve(second, "Alice", [1])
    assert world.bonuses(second)["Alice"][1] == 5
    world.set_rules(bench_counts=False, absences_tolerated=0)
    assert world.bonuses(second)["Alice"][1] == 0


def test_changing_reserve_resets_or_banks(world):
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1])
    world.finish(first)
    second = world.new_raid(W2)
    world.reserve(second, "Alice", [3])
    world.finish(second)
    third = world.new_raid(W3)
    world.reserve(third, "Alice", [1, 3])
    assert world.bonuses(third)["Alice"] == {1: 0, 3: 5}
    world.set_rules(on_change="bank")
    assert world.bonuses(third)["Alice"] == {1: 5, 3: 5}


def test_double_token_doubles_the_bonus(world):
    world.set_rules(max_same_item=2)
    first = world.new_raid(W1)
    assert "(2/2)" in world.reserve(first, "Alice", [1, 1]).text
    world.finish(first)
    second = world.new_raid(W2)
    world.reserve(second, "Alice", [1, 1])
    assert world.bonuses(second)["Alice"][1] == 10
    world.set_rules(max_same_item=2, duplicate_effect="label")
    assert world.bonuses(second)["Alice"][1] == 5


def test_account_scope_shares_the_bonus_between_characters(world):
    world.set_rules(scope="account", one_char_per_user=True)
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1])
    world.finish(first)
    alice = world.players["Alice"]
    alice.post("/personnages", {"name": "Alt Test", "wow_class": "rogue", "role": "melee"})
    second = world.new_raid(W2)
    alt = world.char("Alt")
    alice.post(f"/raids/{second}/inscription", {"character_id": alt.id, "status": "signed"})
    alice.post(f"/raids/{second}/reserves", {"character_id": alt.id, "item_ids": [1]})
    assert world.bonuses(second)["Alt"][1] == 5
    world.set_rules(scope="character")
    assert world.bonuses(second)["Alt"][1] == 0


def test_manual_correction_sets_the_attempts_and_raids_keep_counting(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    alice = world.char("Alice")
    r = world.admin.post("/admin/bonus", {"character_id": alice.id, "item_id": 1, "attempts": 3, "note": "ancien tableau"})
    assert "soit un bonus de +20" in r.text
    assert world.bonuses(pid)["Alice"][1] == 20
    page = world.admin.get("/admin/bonus").text
    assert "Alice Test" in page and "+20" in page and "ancien tableau" in page
    world.finish(pid)
    world.session.expire_all()
    # Le raid suivant est après la correction : il compte une tentative de plus (dates réelles de test > correction).
    adj = world.session.scalar(select(Adjustment))
    adj.created_at = world.raid(pid).starts_at - timedelta(days=1)
    world.session.commit()
    nxt = world.new_raid(W2)
    world.reserve(nxt, "Alice", [1])
    assert world.bonuses(nxt)["Alice"][1] == 40
    world.admin.post(f"/admin/bonus/{adj.id}/supprimer", {})
    assert world.bonuses(nxt)["Alice"][1] == 5
    assert world.admin.post("/admin/bonus", {"character_id": alice.id, "item_id": 1, "attempts": 99}).text.count("invalide")


# ---------- Raids ----------

def test_raid_lifecycle_snapshot_reopen_and_custom_rules(world):
    pid = world.new_raid(W1)
    assert world.raid(pid).rules is None
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    assert world.raid(pid).rules["tokens_per_raid"] == 2  # règles figées au verrouillage
    world.set_rules(tokens_per_raid=4)
    assert world.raid(pid).rules["tokens_per_raid"] == 2
    world.admin.post(f"/raids/{pid}/statut", {"status": "open"})
    assert world.raid(pid).rules is None  # rouvert : suit de nouveau la guilde
    world.set_rules(url=f"/raids/{pid}/regles", tokens_per_raid=1)
    raid = world.raid(pid)
    assert raid.custom_rules and raid.rules["tokens_per_raid"] == 1
    assert "1 jeton(s) au plus" in world.reserve(pid, "Alice", [1, 3]).text
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    world.admin.post(f"/raids/{pid}/statut", {"status": "open"})
    assert world.raid(pid).rules["tokens_per_raid"] == 1  # des règles propres survivent à la réouverture
    world.admin.post(f"/raids/{pid}/regles", {"reset": "1"})
    raid = world.raid(pid)
    assert raid.rules is None and not raid.custom_rules


def test_reserves_lock_by_themselves_when_the_deadline_passes(world):
    past = (now_local() - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M")
    pid = world.new_raid(W1, lock_at=past)
    assert world.raid(pid).status == "locked"  # verrouillé dès la première lecture après l'échéance
    assert world.raid(pid).rules is not None
    assert "verrouillées" in world.reserve(pid, "Alice", [1]).text
    # Rouvrir efface l'échéance dépassée, sinon le raid se reverrouillerait.
    world.admin.post(f"/raids/{pid}/statut", {"status": "open"})
    assert "enregistrées" in world.reserve(pid, "Alice", [1]).text


def test_raid_edit_delete_and_duplicate(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1, 3])
    world.reserve(pid, "Bob", [1])
    world.admin.post(f"/raids/{pid}/reserve-ferme", {"item_id": 4, "for_name": "Chef"})
    world.admin.post(f"/raids/{pid}/modifier", {"title": "Soirée Ony", "starts_at": W1, "lock_at": "", "note": "Potions !"})
    raid = world.raid(pid)
    assert (raid.title, raid.note) == ("Soirée Ony", "Potions !")
    world.finish(pid, winners={"Alice": 1})
    assert "des attributions" in world.admin.post(f"/raids/{pid}/supprimer", {}).text
    assert world.raid(pid) is not None

    world.admin.post(f"/raids/{pid}/dupliquer", {"days": 7, "copy_roster": "1", "copy_reserves": "1"})
    world.session.expire_all()
    copy = world.session.scalars(select(Raid).order_by(Raid.id.desc())).first()
    assert copy.public_id != pid and copy.status == "open" and f"{copy.starts_at:%Y-%m-%dT%H:%M}" == W2
    kept = sorted((r.character.name, r.item_id) for r in copy.reserves)
    assert kept == [("Alice Test", 3), ("Bob Test", 1)]  # l'épée gagnée par Alice n'est pas reprise
    assert [h.item_id for h in copy.hard_reserves] == [4]
    assert world.bonuses(copy.public_id) == {"Alice": {3: 5}, "Bob": {1: 5}}
    # Un raid sans attribution se supprime, avec ses inscriptions et ses réserves.
    copy_id, copy_pid = copy.id, copy.public_id
    world.admin.post(f"/raids/{copy_pid}/supprimer", {})
    world.session.expunge_all()
    assert world.session.scalar(select(Raid).where(Raid.id == copy_id)) is None
    assert world.session.scalars(select(Reserve).where(Reserve.raid_id == copy_id)).all() == []
    assert world.session.scalars(select(Signup).where(Signup.raid_id == copy_id)).all() == []


def test_signup_decline_swap_character_and_officer_roster(world):
    pid = world.new_raid(W1)
    alice = world.players["Alice"]
    world.reserve(pid, "Alice", [1])
    alice.post("/personnages", {"name": "Alt Test", "wow_class": "rogue", "role": "melee"})
    alt = world.char("Alt")
    alice.post(f"/raids/{pid}/inscription", {"character_id": alt.id, "status": "signed", "role": "tank", "note": "en retard"})
    raid = world.raid(pid)
    assert [(s.character.name, s.role, s.note) for s in raid.signups] == [("Alt Test", "tank", "en retard")]
    assert raid.reserves == []  # un seul personnage par joueur : l'ancien part avec ses réserves
    alice.post(f"/raids/{pid}/inscription", {"character_id": alt.id, "status": "declined"})
    assert world.raid(pid).signups[0].status == "declined"
    assert "Inscrivez d&#39;abord" in alice.post(f"/raids/{pid}/reserves", {"character_id": alt.id, "item_ids": [1]}).text
    # L'officier ajoute Bob, le passe confirmé soigneur, puis le retire.
    bob = world.char("Bob")
    world.admin.post(f"/raids/{pid}/roster", {"add_character": bob.id})
    entry = next(s for s in world.raid(pid).signups if s.character_id == bob.id)
    assert entry.status == "confirmed"
    world.admin.post(f"/raids/{pid}/reserves", {"character_id": bob.id, "item_ids": [1]})  # réserve posée pour lui
    world.admin.post(f"/raids/{pid}/roster", {f"status_{entry.id}": "bench", f"role_{entry.id}": "heal", f"seen_{entry.id}": "1"})
    entry = next(s for s in world.raid(pid).signups if s.character_id == bob.id)
    assert (entry.status, entry.role, entry.present) == ("bench", "heal", False)
    world.admin.post(f"/raids/{pid}/roster", {f"remove_{entry.id}": "1"})
    raid = world.raid(pid)
    assert bob.id not in {s.character_id for s in raid.signups} and raid.reserves == []


def test_reserve_limits_per_item_and_hard_reserve(world):
    world.set_rules(max_chars_per_item=1)
    pid = world.new_raid(W1)
    assert "enregistrées" in world.reserve(pid, "Alice", [1]).text
    assert "nombre maximal" in world.reserve(pid, "Bob", [1]).text
    world.admin.post(f"/raids/{pid}/reserve-ferme", {"item_id": 1, "for_name": "Chef", "note": "tank"})
    raid = world.raid(pid)
    assert raid.reserves == [] and [(h.item_id, h.for_name) for h in raid.hard_reserves] == [(1, "Chef")]
    world.admin.post(f"/raids/{pid}/reserve-ferme", {"item_id": 1, "remove": "1"})
    assert world.session.scalars(select(HardReserve)).all() == []
    assert "enregistrées" in world.reserve(pid, "Bob", [1]).text


@pytest.mark.parametrize("visibility,before,after", [("public", True, True), ("hidden_until_lock", False, True),
                                                      ("officers", False, False)])
def test_visibility_of_other_players_reserves(world, visibility, before, after):
    world.set_rules(visibility=visibility)
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [3])
    bob = world.players["Bob"]

    def sees_alice():
        return 'data-search="épée onyxia alice test"' in bob.get(f"/raids/{pid}").text

    assert sees_alice() is before
    assert 'data-search="anneau onyxia bob test"' in bob.get(f"/raids/{pid}").text  # ses propres réserves, toujours
    assert "alice test" in world.admin.get(f"/raids/{pid}").text  # l'officier voit tout
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    assert sees_alice() is after


def test_live_awards_and_history(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [3])
    alice, bob = world.char("Alice"), world.char("Bob")
    refused = world.admin.post(f"/raids/{pid}/attribuer", {"item_id": 1, "character_id": bob.id, "kind": "sr"})
    assert "pas réservé cet objet" in refused.text
    world.admin.post(f"/raids/{pid}/attribuer", {"item_id": 1, "character_id": alice.id, "kind": "sr", "roll": "64"})
    world.admin.post(f"/raids/{pid}/attribuer", {"item_id": 4, "character_id": bob.id, "kind": "os", "roll": "12"})
    assert world.admin.post(f"/raids/{pid}/attribuer", {"item_id": 999, "character_id": bob.id, "kind": "ms"}).status_code == 400
    world.session.expire_all()
    awards = world.session.scalars(select(Award).order_by(Award.id)).all()
    assert [(a.item_id, a.character.name, a.kind, a.roll) for a in awards] == [(1, "Alice Test", "sr", 64),
                                                                               (4, "Bob Test", "os", 12)]
    history = world.players["Bob"].get("/historique").text
    assert "Épée" in history and "Cape" in history and "Spé secondaire" in history
    assert "Cape" in world.players["Bob"].get("/historique?q=bob").text
    assert "Épée" not in world.players["Bob"].get("/historique?q=bob").text
    world.admin.post(f"/raids/{pid}/attribution/{awards[1].id}/retirer", {})
    world.session.expire_all()
    assert world.session.scalars(select(Award.item_id)).all() == [1]


def test_gargul_export_content(world):
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1])
    world.reserve(first, "Bob", [1])
    world.finish(first)
    pid = world.new_raid(W2)
    world.reserve(pid, "Alice", [1, 3])  # +5 sur l'épée, 0 sur l'anneau : bonus différents
    world.reserve(pid, "Bob", [1])       # +5 partout
    world.reserve(pid, "Cleo", [3])
    cleo = world.char("Cleo")
    world.players["Cleo"].post(f"/raids/{pid}/inscription", {"character_id": cleo.id, "status": "declined"})
    world.admin.post(f"/raids/{pid}/reserve-ferme", {"item_id": 4, "for_name": "Chef"})
    page = world.admin.get(f"/raids/{pid}/gargul").text
    payload = gargul.decode(page.split('id="gargul">')[1].split("<")[0].strip())
    assert {p["name"]: [i["id"] for i in p["items"]] for p in payload["softreserves"]} == {
        "Alice Test": [1, 3], "Bob Test": [1]}  # Cleo, absente, n'est pas exportée
    assert {p["name"]: p["class"] for p in payload["softreserves"]} == {"Alice Test": "mage", "Bob Test": "warrior"}
    assert payload["bonusrolls"] == [{"name": "Bob Test", "bonus": 5}]
    assert next(p["note"] for p in payload["softreserves"] if p["name"] == "Alice Test") == "SR+ Épée +5"
    assert payload["hardreserves"] == [{"id": 4, "for": "Chef", "note": ""}]
    assert payload["metadata"]["id"] == pid and payload["metadata"]["url"].endswith(f"/raids/{pid}")
    assert "bonus différents selon l" in page


# ---------- Personnages et armurerie ----------

def test_character_management(world):
    alice = world.players["Alice"]
    assert "déjà enregistré" in alice.post("/personnages", {"name": "alice  test", "wow_class": "mage"}).text
    assert "Choisissez la classe" in alice.post("/personnages", {"name": "Sans Classe"}).text
    alice.post("/personnages", {"name": "Alt Test", "wow_class": "rogue", "role": "ranged"})
    alt, main = world.char("Alt"), world.char("Alice")
    assert (main.is_main, alt.is_main, alt.role) == (True, False, "ranged")
    alice.post(f"/personnages/{alt.id}/modifier", {"role": "tank", "wow_class": "druid", "make_main": "1"})
    alt, main = world.char("Alt"), world.char("Alice")
    assert (alt.role, alt.wow_class, alt.is_main, main.is_main) == ("tank", "druid", True, False)
    # Pas touche aux personnages des autres.
    assert world.players["Bob"].post(f"/personnages/{alt.id}/supprimer", {}).status_code == 404
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    assert "historique de raid" in alice.post(f"/personnages/{main.id}/supprimer", {}).text
    alice.post(f"/personnages/{alt.id}/supprimer", {})
    assert world.char("Alt") is None and world.char("Alice") is not None


def test_armory_lookup_fills_the_character(world, monkeypatch):
    monkeypatch.setattr(get_settings(), "blizzard_client_id", "x")
    monkeypatch.setattr(get_settings(), "blizzard_client_secret", "y")
    found = {"name": "Dora-Lumen", "wow_class": "paladin", "level": 60, "item_level": 63}
    monkeypatch.setattr(external, "blizzard_character", lambda name: found if "dora" in name.lower() else None)
    alice = world.players["Alice"]
    alice.post("/personnages", {"name": "dora lumen"})
    dora = world.session.scalar(select(Character).where(Character.name == "Dora-Lumen"))
    assert (dora.wow_class, dora.level, dora.item_level, dora.source) == ("paladin", 60, 63, "blizzard")
    assert "introuvable dans l&#39;armurerie" in alice.post("/personnages", {"name": "Inconnu Total"}).text
    found["level"] = 61
    alice.post(f"/personnages/{dora.id}/synchroniser", {})
    world.session.expire_all()
    assert world.session.get(Character, dora.id).level == 61

    def down(name):
        raise external.ExternalError("panne")

    monkeypatch.setattr(external, "blizzard_character", down)
    assert "enregistré à la main" in alice.post("/personnages", {"name": "Repli Manuel", "wow_class": "mage"}).text
    assert world.session.scalar(select(Character).where(Character.name == "Repli Manuel")).source == "manual"
    assert "Armurerie : échec" in world.admin.post("/admin/test/armurerie", {"name": "x y"}).text


def test_blizzard_client_reads_a_profile(monkeypatch):
    calls = []

    class Reply:
        def __init__(self, status, data):
            self.status_code, self._data = status, data

        def json(self):
            return self._data

    class Http:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, **kw):
            calls.append(url)
            return Reply(200, {"access_token": "t", "expires_in": 3600})

        def get(self, url, **kw):
            calls.append((url, kw["params"]["namespace"]))
            if url.endswith("/nobody-here"):
                return Reply(404, {})
            return Reply(200, {"name": "Judy", "surname": "Judgement", "level": 42, "character_class": {"id": 2},
                               "equipped_item_level": 38})

    monkeypatch.setattr(external, "_client", lambda **kw: Http())
    monkeypatch.setattr(external, "_blizzard_token", None)
    monkeypatch.setattr(get_settings(), "blizzard_client_id", "x")
    monkeypatch.setattr(get_settings(), "blizzard_client_secret", "y")
    assert external.blizzard_character("Judy Judgement") == {"name": "Judy-Judgement", "wow_class": "paladin",
                                                             "level": 42, "item_level": 38}
    assert calls[1] == ("https://eu.api.blizzard.com/profile/wow/character/judy-judgement", "profile-forever-eu")
    assert external.blizzard_character("Nobody Here") is None
    assert calls.count("https://oauth.battle.net/token") == 1  # le jeton est réutilisé


# ---------- Connexion Discord ----------

def test_discord_login_roles_guild_and_blocked(browser, session, monkeypatch):
    settings = get_settings()
    for key, value in (("discord_client_id", "id"), ("discord_client_secret", "secret"), ("discord_guild_id", "42"),
                       ("discord_officer_role_ids", "777"), ("admin_discord_ids", "1")):
        monkeypatch.setattr(settings, key, value)
    identities = {
        "boss": {"id": "1", "username": "Boss", "avatar": "", "roles": set(), "in_guild": True},
        "off": {"id": "2", "username": "Off", "avatar": "", "roles": {"777", "5"}, "in_guild": True},
        "mem": {"id": "3", "username": "Mem", "avatar": "", "roles": {"5"}, "in_guild": True},
        "out": {"id": "4", "username": "Out", "avatar": "", "roles": set(), "in_guild": False},
    }
    monkeypatch.setattr(external, "discord_identity", lambda code: identities[code])

    def connect(code, forged_state=None):
        b = browser()
        redirect = b.http.get("/auth/login", follow_redirects=False)
        location = redirect.headers["location"]
        assert location.startswith("https://discord.com/oauth2/authorize?") and "guilds.members.read" in location
        state = location.split("state=")[1].split("&")[0]
        return b, b.get(f"/auth/callback?code={code}&state={forged_state or state}")

    assert "Bienvenue, Boss" in connect("boss")[1].text
    assert "Bienvenue, Off" in connect("off")[1].text
    b_mem, r = connect("mem")
    assert "Bienvenue, Mem" in r.text
    assert "pas membre du serveur" in connect("out")[1].text
    assert "Connexion interrompue" in connect("mem", forged_state="faux")[1].text
    # Messages : rang annoncé, première visite signalée une seule fois, refus et pannes expliqués.
    assert "Connexion réussie. Bienvenue, Boss — rang : Administrateur." in connect("boss")[1].text
    assert "Première visite" in r.text and "Première visite" not in connect("mem")[1].text
    assert "Vous êtes déconnecté." in connect("off")[0].post("/auth/logout", {}).text
    assert "Le compte Discord « Out » n&#39;est pas membre" in connect("out")[1].text
    denied = browser()
    denied.http.get("/auth/login", follow_redirects=False)
    assert "Vous avez refusé l&#39;autorisation" in denied.get("/auth/callback?error=access_denied&state=x").text
    assert "Discord a interrompu la connexion" in denied.get("/auth/callback?error=server_error").text
    roles = dict(session.execute(select(User.username, User.role)).tuples().all())
    assert roles == {"Boss": "admin", "Off": "officer", "Mem": "member"}
    assert b_mem.get("/admin").status_code == 403
    # Un compte bloqué ne passe plus, même reconnecté.
    mem = session.scalar(select(User).where(User.username == "Mem"))
    mem.role = "blocked"
    session.commit()
    assert b_mem.get("/raids").status_code == 403
    blocked, answer = connect("mem")
    assert "bloqué par un officier" in answer.text and "Se connecter avec Discord" in blocked.get("/raids").text
    # Déconnexion.
    boss, _ = connect("boss")
    boss.post("/auth/logout", {})
    assert "Se connecter avec Discord" in boss.get("/raids").text


def test_dev_login_is_closed_in_production(browser, monkeypatch):
    b = browser()
    token = b.token()
    monkeypatch.setattr(get_settings(), "dev_login", False)
    assert b.http.post("/auth/dev", data={"name": "Intrus", "role": "admin", "csrf": token}).status_code == 404
    assert "Connexion de test" not in b.get("/").text


# ---------- Tables de butin ----------

def test_loot_tables_manual_and_foreverdb_sync(world, monkeypatch):
    admin = world.admin
    admin.post("/butin", {"name": "Cœur du Magma", "size": 40, "source_ref": "409"})
    mc = world.session.scalar(select(Instance).where(Instance.slug == "coeur-du-magma"))
    assert (mc.name, mc.size, mc.source_ref) == ("Cœur du Magma", 40, "409")
    admin.post("/butin/coeur-du-magma/reference", {"source_ref": "mc", "name": "Cœur du Magma", "size": 20})
    monkeypatch.setattr(get_settings(), "foreverdb_api_key", "fdb_test")
    asked = []

    def fake(ref):
        asked.append(ref)
        if ref not in ("mc", "409"):
            raise external.ExternalError("instance inconnue")
        items = [{"id": 18814, "name": "Collier", "boss": "Ragnaros", "quality": 5, "icon": "", "slot": "Cou",
                  "classes": "", "chance": 12.0},
                 {"id": 1, "name": "Épée", "boss": "Ragnaros", "quality": 4, "icon": "", "slot": "", "classes": "",
                  "chance": None}]
        return {"id": "409", "name": "Molten Core", "bosses": ["Ragnaros", "Garr"], "items": items, "seen": 2, "classic": 180}

    monkeypatch.setattr(external, "foreverdb_dungeon", fake)
    admin.post("/butin/coeur-du-magma/synchroniser", {})
    world.session.expire_all()
    mc = world.session.scalar(select(Instance).where(Instance.slug == "coeur-du-magma"))
    rows = world.session.scalars(select(InstanceItem).where(InstanceItem.instance_id == mc.id)).all()
    assert sorted((r.item_id, r.boss, r.manual) for r in rows) == [(1, "Ragnaros", False), (18814, "Ragnaros", False)]
    assert mc.sync_status == "OK : 2 objets lus, 2 ajoutés." and mc.synced_at
    assert mc.source_ref == "409" and mc.boss_names == ["Ragnaros", "Garr"]  # le numéro remplace le nom saisi
    assert '<option value="Garr">' in admin.get("/butin/coeur-du-magma").text  # boss proposés à la saisie
    admin.post("/butin/coeur-du-magma/synchroniser", {})  # rejouée : aucun doublon
    world.session.expire_all()
    assert len(world.session.scalars(select(InstanceItem).where(InstanceItem.instance_id == mc.id)).all()) == 2
    # Un échec garde la table et dit pourquoi.
    admin.post("/admin/synchroniser", {})
    world.session.expire_all()
    ony = world.session.scalar(select(Instance).where(Instance.slug == "onyxias-lair"))
    assert ony.sync_status == "Échec : instance inconnue" and len(ony.loot) == 4
    assert "onyxias-lair" in asked and "mc" in asked
    assert "« Molten Core » (n° 409), 2 boss, 2 objets publiés" in admin.post("/admin/test/foreverdb", {"ref": "mc"}).text
    assert "ForeverDB : échec — instance inconnue" in admin.post("/admin/test/foreverdb", {"ref": "zz"}).text
    # Retrait d'un objet, réservé aux officiers.
    row, other = rows[0], rows[1]
    assert world.players["Alice"].post("/butin/coeur-du-magma/retirer", {"row_id": row.id}).status_code == 403
    assert "La synchronisation ne le rajoutera pas" in admin.post("/butin/coeur-du-magma/retirer", {"row_id": row.id}).text
    admin.post("/butin/coeur-du-magma/synchroniser", {})  # un objet lu chez ForeverDB puis retiré ne revient pas

    def visible():
        world.session.expire_all()
        return [li.item_id for _, lines in loot_by_boss(world.session, mc) for li in lines]

    page = admin.get("/butin/coeur-du-magma").text
    assert visible() == [other.item_id] and "Objets retirés de la table (1)" in page
    assert "Objets retirés" not in world.players["Alice"].get("/butin/coeur-du-magma").text
    pid = world.new_raid(W1, instance_id=mc.id)
    assert "Objet absent de la table de butin" in world.reserve(pid, "Alice", [row.item_id]).text
    admin.post("/butin/coeur-du-magma/remettre", {"row_id": row.id})
    assert sorted(visible()) == sorted([row.item_id, other.item_id])
    # Un objet saisi à la main, lui, est vraiment supprimé.
    admin.post("/butin/coeur-du-magma/objet", {"item_id": 777, "name": "Bâton", "boss": "Garr"})
    manual = world.session.scalar(select(InstanceItem).where(InstanceItem.item_id == 777))
    admin.post("/butin/coeur-du-magma/retirer", {"row_id": manual.id})
    assert world.session.scalar(select(InstanceItem.id).where(InstanceItem.item_id == 777)) is None
    assert "Cœur du Magma" in world.players["Alice"].get("/butin").text


# ---------- Membres et administration ----------

def test_members_roles_guests_transfer_and_deletion(world):
    admin = world.admin
    bob_user = world.char("Bob").user_id
    officer = world.browser()
    officer.login("Second", "officer")
    assert officer.post(f"/membres/{bob_user}/role", {"role": "officer"}).status_code == 403  # réservé à l'admin
    admin.post(f"/membres/{bob_user}/role", {"role": "officer"})
    assert world.players["Bob"].get("/admin").status_code == 200
    me = world.session.scalar(select(User).where(User.username == "Chef"))
    assert "propre rang" in admin.post(f"/membres/{me.id}/role", {"role": "member"}).text
    # Joueur invité (possible pour un officier), puis transfert vers un vrai compte.
    officer.post("/membres/invite", {"name": "Gus Invité", "wow_class": "hunter", "role": "ranged"})
    gus = world.session.scalar(select(Character).where(Character.name == "Gus Invité"))
    guest = world.session.get(User, gus.user_id)
    assert guest.discord_id.startswith("guest-") and gus.wow_class == "hunter"
    pid = world.new_raid(W1)
    admin.post(f"/raids/{pid}/roster", {"add_character": gus.id})
    admin.post(f"/raids/{pid}/reserves", {"character_id": gus.id, "item_ids": [3]})
    assert world.bonuses(pid) == {"Gus": {3: 0}}
    guest_id, gus_id = guest.id, gus.id
    assert "encore des personnages" in admin.post(f"/membres/{guest_id}/supprimer", {}).text
    admin.post(f"/membres/personnage/{gus_id}/transferer", {"user_id": bob_user})
    world.session.expunge_all()
    assert world.session.get(Character, gus_id).user_id == bob_user
    admin.post(f"/membres/{guest_id}/supprimer", {})
    world.session.expunge_all()
    assert world.session.get(User, guest_id) is None
    assert world.session.scalar(select(Signup).where(Signup.character_id == gus_id)) is not None  # l'historique reste
    assert "historique de raid" in admin.post(f"/membres/personnage/{gus_id}/supprimer", {}).text
    # Supprimer un compte qui a créé un raid ne casse rien.
    officer_user = world.session.scalar(select(User).where(User.username == "Second"))
    officer.post("/raids/nouveau", {"instance_id": 1, "title": "Par Second", "starts_at": W2})
    officer_id = officer_user.id
    admin.post(f"/membres/{officer_id}/supprimer", {})
    world.session.expunge_all()
    assert world.session.get(User, officer_id) is None
    assert world.session.scalar(select(Raid).where(Raid.title == "Par Second")).created_by is None


def test_admin_page_gathers_everything_and_logs_actions(world):
    admin = world.admin
    page = admin.get("/admin").text
    for link in ('href="/admin/types"', 'href="/admin/bonus"', 'href="/membres"', 'href="/butin"', 'href="/raids"',
                 'href="/historique"', 'action="/admin/synchroniser"', 'action="/admin/test/armurerie"',
                 'action="/admin/test/foreverdb"'):
        assert link in page, link
    assert "Connexion de test coupée" in page and "À faire" in page  # la configuration incomplète est signalée
    assert "clés Battle.net ne sont pas renseignées" in admin.post("/admin/test/armurerie", {"name": "a b"}).text
    assert "rien à synchroniser" in admin.post("/admin/synchroniser", {}).text
    world.set_rules(cap=60)
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.finish(pid, winners={"Alice": 1})
    world.session.expire_all()
    actions = world.session.scalars(select(AuditLog.action)).all()
    for expected in ("butin.import", "type.modification", "raid.statut", "butin.attribution"):
        assert expected in actions, expected
    detail = world.session.scalar(select(AuditLog.detail).where(AuditLog.action == "type.modification"))
    assert detail == "Raid de guilde : cap : 80 -> 60"
    assert "Raid de guilde : cap : 80 -&gt; 60" in admin.get("/admin").text
    # Chaque page d'administration refuse un simple membre.
    alice = world.players["Alice"]
    for url in ("/admin", "/admin/bonus", "/admin/types", "/admin/types/1", "/admin/types/nouveau", "/admin/discord",
                "/membres"):
        assert alice.get(url).status_code == 403, url
    for url, data in (("/admin/bonus", {"character_id": 1, "item_id": 1, "attempts": 5}), ("/admin/synchroniser", {}),
                      ("/membres/invite", {"name": "X Y", "wow_class": "mage"}), (f"/raids/{pid}/dupliquer", {}),
                      (f"/raids/{pid}/statut", {"status": "open"}), ("/butin", {"name": "Z"}),
                      (f"/raids/{pid}/attribuer", {"item_id": 1, "character_id": 1}),
                      (f"/raids/{pid}/roster", {}), (f"/raids/{pid}/regles", {}), (f"/raids/{pid}/supprimer", {}),
                      (f"/raids/{pid}/reserve-ferme", {"item_id": 1}), ("/admin/test/foreverdb", {"ref": "x"}),
                      ("/admin/types/nouveau", {"name": "X"}), ("/admin/types/1", {"name": "X"}),
                      ("/admin/types/1/defaut", {}), ("/admin/types/1/archiver", {}), ("/admin/types/1/supprimer", {}),
                      ("/admin/types/1/restaurer", {}), ("/admin/discord/salons", {}),
                      ("/admin/discord/nettoyage", {}), ("/admin/discord/effacement", {})):
        assert alice.post(url, data).status_code == 403, url


def test_synchronisation_reprend_les_lignes_saisies_sous_un_autre_boss(session):
    """ForeverDB publie un objet déjà saisi à la main sous un autre nom de boss : pas de doublon."""
    from app import loot
    hyjal = session.scalar(select(Instance).where(Instance.slug == "hyjal-summit"))
    saisie = [{"id": 1, "name": "Bâton", "boss": "Elder Minderel", "quality": 4},
              {"id": 2, "name": "Jeton", "boss": "Kathris the Haunted", "quality": 4},
              {"id": 3, "name": "Cape", "boss": "", "quality": 4}]
    assert loot.upsert_loot(session, hyjal, saisie, manual=True) == 3
    session.commit()
    session.expire_all()
    next(li for li in hyjal.loot if li.item_id == 3).hidden = True  # retirée par un officier
    publie = [{"id": 1, "name": "Bâton", "boss": "Restauration d'Ala'ro", "quality": 4, "chance": 12.0},
              {"id": 2, "name": "Jeton", "boss": "Kathris the Haunted", "quality": 4},  # même boss : rien ne bouge
              {"id": 2, "name": "Jeton", "boss": "The Wild King", "quality": 4},  # tombe aussi ailleurs : une ligne de plus
              {"id": 3, "name": "Cape", "boss": "Hors boss", "quality": 4},
              {"id": 4, "name": "Anneau", "boss": "The Wild King", "quality": 4}]
    assert loot.upsert_loot(session, hyjal, publie, manual=False) == 2
    assert loot.drop_stale(session, hyjal, publie) == 0
    session.commit()
    session.expire_all()
    lignes = sorted((li.item_id, li.boss, li.manual, li.chance, bool(li.hidden)) for li in hyjal.loot)
    assert lignes == [(1, "Restauration d'Ala'ro", True, 12.0, False), (2, "Kathris the Haunted", True, None, False),
                      (2, "The Wild King", False, None, False), (3, "Hors boss", True, None, True),
                      (4, "The Wild King", False, None, False)]
    assert loot.upsert_loot(session, hyjal, publie, manual=False) == 0  # rejouée : rien ne change
