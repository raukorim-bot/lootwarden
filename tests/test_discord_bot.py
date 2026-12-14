"""Bot Discord : signature, annonce à boutons, commandes, menus de réserve, rappels privés."""

import json
import time
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import create_engine, inspect, select, text

from app import db as dbmod
from app import discord_bot as bot
from app import external, notify, routes_discord
from app.config import get_settings
from app.deps import now_local
from app.models import Character, Raid, Reserve, Signup, User

W1 = "2026-12-09T21:00"
W2 = "2026-12-16T21:00"
GUILD, CHANNEL = "42", "9000"


class Answer:
    def __init__(self, status=200, data=None):
        self.status_code, self._data = status, data or {}

    def json(self):
        return self._data


class Discord:
    """Faux Discord : signe les interactions comme lui, et retient ce que le bot lui envoie."""

    def __init__(self, monkeypatch, client):
        self.key = Ed25519PrivateKey.generate()
        public = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
        s = get_settings()
        for name, value in (("discord_bot_token", "jeton"), ("discord_public_key", public), ("discord_client_id", "77"),
                            ("discord_guild_id", GUILD), ("discord_channel_id", CHANNEL)):
            monkeypatch.setattr(s, name, value)
        self.client, self.calls, self.dms, self.followups, self.closed_dms = client, [], [], [], set()
        self.dm_components, self.followup_components, self.roles = [], [], {}
        self.next_id = 500
        monkeypatch.setattr(bot, "api", self.api)
        monkeypatch.setattr(bot, "later", lambda function, *args: function(*args))
        monkeypatch.setattr(bot, "followup", self.followup)
        monkeypatch.setattr(bot, "_icons", {})  # (pas d'icône : les annonces se lisent en texte)
        monkeypatch.setattr("app.badges.official", lambda icon: None)  # jamais de réseau dans la suite

    def followup(self, token, content, components=None):
        self.followups.append(content)
        self.followup_components = components or []

    def modal(self, discord_id, custom_id, **fields):
        rows = [{"type": 1, "components": [{"type": 4, "custom_id": k, "value": v}]} for k, v in fields.items()]
        return self.send({"type": 5, "token": "tok", **self.member(discord_id),
                          "data": {"custom_id": custom_id, "components": rows}}).json()

    def api(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        if path == "/users/@me/channels":
            closed = payload["recipient_id"] in self.closed_dms
            return Answer(403 if closed else 200, {"id": f"dm{payload['recipient_id']}"})
        if path.startswith("/channels/dm"):
            self.dms.append((path.split("/")[2][2:], payload["content"]))
            self.dm_components.append(payload.get("components"))
            return Answer()
        if method == "POST":
            self.next_id += 1
            return Answer(200, {"id": str(self.next_id)})
        return Answer()

    def send(self, payload, signed=True, stamp=None):
        body = json.dumps({"guild_id": GUILD, **payload}).encode()
        stamp = stamp or str(int(time.time()))
        signature = self.key.sign(stamp.encode() + body).hex() if signed else "00" * 64
        return self.client.post("/discord/interactions", content=body,
                                headers={"X-Signature-Ed25519": signature, "X-Signature-Timestamp": stamp})

    def member(self, discord_id, name="Joueur", roles=()):
        roles = roles or self.roles.get(discord_id, ())
        return {"member": {"nick": name, "roles": list(roles), "user": {"id": discord_id, "username": name}}}

    def command(self, discord_id, name, **options):
        return self.send({"type": 2, "token": "tok", **self.member(discord_id),
                          "data": {"name": name, "options": [{"name": k, "value": v} for k, v in options.items()]}}).json()

    def complete(self, discord_id, name, focused, value, **options):
        opts = [{"name": k, "value": v} for k, v in options.items()] + [{"name": focused, "value": value, "focused": True}]
        reply = self.send({"type": 4, **self.member(discord_id), "data": {"name": name, "options": opts}})
        return reply.json()["data"]["choices"]

    def click(self, discord_id, custom_id, values=None, private=False):
        return self.send({"type": 3, **self.member(discord_id), "message": {"flags": 64 if private else 0},
                          "data": {"custom_id": custom_id, "values": values or []}}).json()

    def announces(self):
        return [(m, p, d) for m, p, d in self.calls if d and "embeds" in d]


@pytest.fixture
def discord(world, monkeypatch):
    d = Discord(monkeypatch, world.admin.http)
    for index, name in enumerate(("Alice", "Bob", "Cleo"), start=1):
        world.session.scalar(select(User).where(User.username == name)).discord_id = str(index) * 3
    world.session.commit()
    return d


ALICE, BOB, CLEO = "111", "222", "333"


def buttons(reply):
    return {c.get("custom_id") or c.get("url"): c for row in reply["data"]["components"] for c in row["components"]}


# ---------- Porte d'entrée ----------

def test_only_discord_signed_requests_are_answered(world, discord):
    assert discord.send({"type": 1}).json() == {"type": 1}
    assert discord.send({"type": 1}, signed=False).status_code == 401
    assert discord.send({"type": 1}, stamp=str(int(time.time()) - 3600)).status_code == 401  # rejeu d'une vieille requête
    assert world.admin.http.post("/discord/interactions", content=b"{}").status_code == 401
    other = discord.send({"type": 2, "guild_id": "999", **discord.member(ALICE), "data": {"name": "raids"}}).json()
    assert "que sur le serveur Discord de la guilde" in other["data"]["content"] and other["data"]["flags"] == 64
    get_settings().discord_public_key = ""
    assert discord.send({"type": 1}).status_code == 401  # bot non configuré : la porte est fermée


def test_blocked_account_and_new_member(world, discord):
    world.session.scalar(select(User).where(User.username == "Bob")).role = "blocked"
    world.session.commit()
    assert "bloqué" in discord.command(BOB, "raids")["data"]["content"]
    assert discord.complete(BOB, "reserve", "objet", "ep") == []
    # Un membre du serveur jamais venu sur le site : son compte est créé, il lui manque un personnage.
    pid = world.new_raid(W1)
    reply = discord.click("444", f"su:{pid}")
    assert reply["type"] == 9 and reply["data"]["custom_id"] == f"pn:{pid}"  # la fenêtre « nom du personnage »
    assert world.session.scalar(select(User).where(User.discord_id == "444")).username == "Joueur"
    # Par une commande, pas de fenêtre possible d'emblée : un bouton l'ouvre.
    reply = discord.command("444", "inscription")
    assert "pas encore de personnage" in reply["data"]["content"] and f"pa:{pid}" in buttons(reply)
    assert discord.click("444", f"pa:{pid}", private=True)["type"] == 9


def test_first_signup_is_guided_from_the_name_to_the_roster(world, discord, monkeypatch):
    pid = world.new_raid(W1)
    # Armurerie muette : le bot demande la classe sans faire retaper le nom, puis inscrit le joueur.
    assert discord.modal("444", f"pn:{pid}", nom="  Nova   Star ") == {"type": 5, "data": {"flags": 64}}
    assert discord.followups[-1] == "**Nova Star** n'est pas (encore) dans l'armurerie. Quelle est sa classe ?"
    menu = discord.followup_components[0]["components"][0]
    assert menu["custom_id"] == f"pc:{pid}:Nova Star" and len(menu["custom_id"]) <= 100
    assert [o["value"] for o in menu["options"]][:2] == list(routes_discord.CLASSES)[:2]
    assert discord.click("444", menu["custom_id"], ["hunter"], private=True) == {"type": 6}
    assert discord.followups[-1].startswith("✅ Nova Star ajouté.\n✅ **Inscription confirmée**\n**Nova Star** est inscrit")
    assert f"rv:{pid}" in {c.get("custom_id") for row in discord.followup_components for c in row["components"]}
    nova = world.session.scalar(select(Character).where(Character.name == "Nova Star"))
    assert nova.wow_class == "hunter" and [s.character_id for s in world.raid(pid).signups] == [nova.id]
    # Armurerie bavarde : le nom suffit.
    monkeypatch.setattr(external, "blizzard_character",
                        lambda name: {"name": "Judy-Judgement", "wow_class": "paladin", "level": 60, "item_level": 70})
    discord.modal("666", f"pn:{pid}", nom="judy judgement")
    assert discord.followups[-1].startswith("✅ Judy-Judgement ajouté depuis l'armurerie.\n✅ **Inscription confirmée**\n")
    # Sans raid en vue : le personnage est créé, et le prochain raid est proposé.
    discord.modal("888", "pn:-", nom="judy judgement")
    assert "déjà enregistré" in discord.followups[-1]
    monkeypatch.setattr(external, "blizzard_character", lambda name: None)
    discord.click("888", "pc:-:Solo", ["mage"], private=True)
    assert discord.followups[-1] == "✅ Solo ajouté.\nInscris-toi au prochain raid :"
    assert discord.followup_components[0]["components"][0]["custom_id"] == f"su:{pid}"
    assert discord.modal("888", "xx:1", nom="x")["data"]["content"] == "Action inconnue."


def test_raids_command_shows_where_the_player_stands(world, discord):
    pid = world.new_raid(W1)
    reply = discord.command(ALICE, "raids")  # un seul raid : son panneau, directement
    assert "Tu n'es pas encore inscrit." in reply["data"]["content"]
    assert set(buttons(reply)) >= {f"su:{pid}", f"ab:{pid}"} and f"gs:{pid}" not in buttons(reply)
    discord.click(ALICE, f"su:{pid}", private=True)
    reply = discord.command(ALICE, "raids")
    assert "✅ Inscrit avec **Alice Test**" in reply["data"]["content"] and "jetons posés : **0/2**" in reply["data"]["content"]
    assert "Il te reste des réserves à poser." in reply["data"]["content"] and buttons(reply)[f"rv:{pid}"]["style"] == 3
    absent = discord.click(ALICE, f"ab:{pid}", private=True)
    assert "noté absent" in absent["data"]["content"] and f"su:{pid}" in buttons(absent)  # « Finalement, je viens »
    assert "Tu es noté absent." in discord.command(ALICE, "raids")["data"]["content"]
    assert "pas encore de personnage" in discord.command("444", "raids")["data"]["content"]
    # Plusieurs raids : la liste, et un menu pour en ouvrir un.
    second = world.new_raid(W2)
    reply = discord.command(ALICE, "raids")
    menu = reply["data"]["components"][0]["components"][0]
    assert menu["custom_id"] == "rp:-" and [o["value"] for o in menu["options"]] == [pid, second]
    opened = discord.click(ALICE, "rp:-", [second], private=True)
    assert opened["type"] == 7 and f"su:{second}" in buttons(opened)
    assert "n'existe plus" in discord.click(ALICE, "rp:-", ["zzz"], private=True)["data"]["content"]
    assert "Comment ça marche" in discord.command(ALICE, "aide")["data"]["content"]


def test_officers_manage_the_raid_from_discord(world, discord, monkeypatch):
    monkeypatch.setattr(get_settings(), "discord_officer_role_ids", "777")
    discord.roles[ALICE] = ["777"]
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [])
    assert "réservée aux officiers" in discord.command(BOB, "gestion")["data"]["content"]
    for custom in (f"gl:{pid}:locked", f"gr:{pid}", f"gs:{pid}"):
        assert "réservée aux officiers" in discord.click(BOB, custom, private=True)["data"]["content"]
    assert world.raid(pid).status == "open" and discord.dms == []
    reply = discord.command(ALICE, "gestion")
    text = reply["data"]["content"]
    assert "Inscrits : **2/" in text and "jetons posés : **1**" in text and "Sans réserve (1) : Bob Test" in text
    assert {f"gl:{pid}:locked", f"gr:{pid}", f"{get_settings().public_url.rstrip('/')}/raids/{pid}/gargul"} <= set(buttons(reply))
    assert f"gs:{pid}" in buttons(discord.command(ALICE, "raids"))  # le panneau du raid y mène aussi
    reply = discord.click(ALICE, f"gr:{pid}", private=True)
    assert "Rappel envoyé en privé à 1 inscrit(s)" in reply["data"]["content"] and [who for who, _ in discord.dms] == [BOB]
    reply = discord.click(ALICE, f"gl:{pid}:locked", private=True)
    assert reply["type"] == 7 and "✅ Réserves verrouillées." in reply["data"]["content"] and world.raid(pid).status == "locked"
    assert f"gl:{pid}:open" in buttons(reply) and f"gr:{pid}" not in buttons(reply)
    assert discord.announces()[-1][2]["embeds"][0]["description"].count("🔒") == 1  # l'annonce suit
    assert "❌" in discord.click(ALICE, f"gl:{pid}:done", private=True)["data"]["content"] and world.raid(pid).status == "locked"
    discord.click(ALICE, f"gl:{pid}:open", private=True)
    assert world.raid(pid).status == "open"
    world.reserve(pid, "Bob", [1])
    reply = discord.command(ALICE, "gestion")
    assert "Tous les inscrits ont réservé." in reply["data"]["content"] and buttons(reply)[f"gr:{pid}"]["disabled"]


def test_officer_rank_follows_the_discord_role(world, discord, monkeypatch):
    monkeypatch.setattr(get_settings(), "discord_officer_role_ids", "777")
    discord.send({"type": 2, **discord.member(ALICE, "Alice", roles=["777"]), "data": {"name": "raids"}})
    world.session.expire_all()
    assert world.session.scalar(select(User).where(User.discord_id == ALICE)).role == "officer"


# ---------- Annonce ----------

def test_raid_announcement_is_posted_then_kept_up_to_date(world, discord):
    pid = world.new_raid(W1, lock_at="2026-12-09T18:00")
    method, path, message = discord.announces()[0]
    assert (method, path) == ("POST", f"/channels/{CHANNEL}/messages")
    embed = message["embeds"][0]
    assert embed["title"] == f"Ony {W1}" and embed["url"].endswith(f"/raids/{pid}") and "0 inscrit(s)" in embed["footer"]["text"]
    rows = [[c["label"] for c in row["components"]] for row in message["components"]]
    assert rows == [["S'inscrire", "Peut-être", "Absent"], ["Réserver", "Mes réserves", "Ouvrir sur le site"]]
    assert message["allowed_mentions"] == {"parse": []}
    raid = world.raid(pid)
    assert (raid.discord_channel_id, raid.discord_message_id) == (CHANNEL, "501")
    # Une inscription faite sur le site met l'annonce à jour, sans en publier une seconde.
    world.reserve(pid, "Alice", [1])
    method, path, message = discord.announces()[-1]
    assert (method, path) == ("PATCH", f"/channels/{CHANNEL}/messages/501")
    field = message["embeds"][0]["fields"][0]
    assert field["name"] == "Mage (1)" and field["value"] == "`01` Alice Test · Mage ✅"
    assert "1 inscrit(s) · 1 jeton(s)" in message["embeds"][0]["footer"]["text"]
    assert sum(1 for m, _, d in discord.announces() if m == "POST") == 1
    # Verrouillé : on ne réserve plus. Terminé : plus rien ne se clique.
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    state = {c["label"]: c.get("disabled") for row in discord.announces()[-1][2]["components"] for c in row["components"]}
    assert state["Réserver"] is True and state["S'inscrire"] is False
    world.admin.post(f"/raids/{pid}/statut", {"status": "done"})
    state = {c["label"]: c.get("disabled") for row in discord.announces()[-1][2]["components"] for c in row["components"]}
    assert state["S'inscrire"] is True and state["Mes réserves"] is True
    # Message effacé à la main dans Discord : l'annonce est republiée.
    pid2 = world.new_raid(W2)
    discord.api = lambda method, path, payload=None: (discord.calls.append((method, path, payload)),
                                                     Answer(404 if method == "PATCH" else 200, {"id": "900"}))[1]
    bot.api = discord.api
    world.reserve(pid2, "Bob", [])
    assert world.raid(pid2).discord_message_id == "900"
    world.admin.post(f"/raids/{pid2}/supprimer", {})
    assert discord.calls[-1][:2] == ("DELETE", f"/channels/{CHANNEL}/messages/900")


# ---------- Inscription ----------

def test_spec_menu_after_signup_sets_the_spec_and_the_role(world, discord):
    pid = world.new_raid(W1)
    reply = discord.click(CLEO, f"su:{pid}")  # prêtresse, DPS mêlée par défaut
    cleo = world.char("Cleo").id
    menu = next(c for row in reply["data"]["components"] for c in row["components"] if c.get("custom_id") == f"sp:{pid}:{cleo}")
    assert [o["value"] for o in menu["options"]] == ["discipline", "holy", "shadow"]
    assert "spécialisation" in reply["data"]["content"]
    reply = discord.click(CLEO, f"sp:{pid}:{cleo}", values=["holy"], private=True)
    assert reply["type"] == 7 and "en Soigneur" in reply["data"]["content"]
    assert (world.char("Cleo").spec, world.raid(pid).signups[0].role) == ("holy", "heal")
    assert discord.announces()[-1][2]["embeds"][0]["fields"][0]["value"] == "`01` Cleo Test · Prêtre Sacré ❌"
    # La spé du personnage d'un autre ne se règle pas.
    discord.click(ALICE, f"sp:{pid}:{cleo}", values=["shadow"], private=True)
    assert world.char("Cleo").spec == "holy"


def test_signup_button_role_change_and_absence(world, discord):
    pid = world.new_raid(W1)
    reply = discord.click(ALICE, f"su:{pid}")
    assert reply["type"] == 4 and reply["data"]["flags"] == 64  # jamais 7 : ce serait réécrire l'annonce publique
    assert "**Alice Test** est inscrit" in reply["data"]["content"] and "DPS mêlée" in reply["data"]["content"]
    assert buttons(reply)[f"ro:{pid}:{world.char('Alice').id}:melee"]["style"] == 1
    reply = discord.click(ALICE, f"ro:{pid}:{world.char('Alice').id}:heal", private=True)
    assert reply["type"] == 7 and "en Soigneur" in reply["data"]["content"]
    assert world.raid(pid).signups[0].role == "heal"
    assert "💚 Soigneur **1**" in discord.announces()[-1][2]["embeds"][0]["description"]
    # Le personnage d'un autre ne se manipule pas.
    discord.click(BOB, f"ro:{pid}:{world.char('Alice').id}:tank", private=True)
    assert world.raid(pid).signups[0].role == "heal"
    assert "noté absent" in discord.click(ALICE, f"ab:{pid}")["data"]["content"]
    assert world.raid(pid).signups[0].status == "declined"
    assert discord.announces()[-1][2]["embeds"][0]["fields"][0] == {"name": "Absents (1)", "value": "Alice Test", "inline": False}
    assert "Ce raid n'existe plus" in discord.click(ALICE, "su:inconnu")["data"]["content"]


def test_several_characters_ask_which_one(world, discord):
    world.players["Alice"].post("/personnages", {"name": "Alice Bis", "wow_class": "priest", "role": "heal"})
    pid = world.new_raid(W1)
    reply = discord.click(ALICE, f"su:{pid}")
    menu = reply["data"]["components"][0]["components"][0]
    assert menu["custom_id"] == f"suc:{pid}" and [o["label"] for o in menu["options"]] == ["Alice Test", "Alice Bis"]
    bis = world.session.scalar(select(Character).where(Character.name == "Alice Bis"))
    reply = discord.click(ALICE, f"suc:{pid}", [str(bis.id)], private=True)
    assert "**Alice Bis** est inscrit" in reply["data"]["content"] and "Soigneur" in reply["data"]["content"]
    assert "✅ Inscrit avec **Alice Bis**" in discord.command(ALICE, "raids")["data"]["content"]
    reply = discord.command(ALICE, "inscription", personnage=str(world.char("Alice").id), role="tank")
    assert "**Alice Test** est inscrit" in reply["data"]["content"] and "en Tank" in reply["data"]["content"]
    assert [s.character.name for s in world.raid(pid).signups] == ["Alice Test"]  # un seul personnage par joueur
    assert "noté absent" in discord.command(ALICE, "absent")["data"]["content"]


# ---------- Réserves ----------

def test_reserve_command_with_autocomplete(world, discord):
    pid = world.new_raid(W1)
    names = [c["name"] for c in discord.complete(BOB, "reserve", "objet", "")]
    assert names == ["Anneau — Onyxia", "Cape — Onyxia", "Épée — Onyxia"]  # la Robe est réservée aux mages
    assert [c["name"] for c in discord.complete(ALICE, "reserve", "objet", "rob")] == ["Robe — Onyxia"]
    assert discord.complete(ALICE, "reserve", "objet", "EPEE") == [{"name": "Épée — Onyxia", "value": "1"}]
    assert len(discord.complete(ALICE, "reserve", "objet", "onyx")) == 4  # recherche par boss
    assert discord.complete(ALICE, "reserve", "raid", "ony")[0]["value"] == pid
    assert discord.complete(ALICE, "inscription", "personnage", "ali")[0]["name"] == "Alice Test (Mage)"
    # Poser un jeton inscrit le joueur au passage, puis applique les règles du raid.
    reply = discord.command(ALICE, "reserve", objet="1")
    text_ = reply["data"]["content"]
    assert "vient de l'être" in text_ and "✅ Jeton posé." in text_ and "jetons : **1/2**" in text_ and "• Épée" in text_
    assert "jetons : **2/2**" in discord.command(ALICE, "reserve", objet="3", raid=pid)["data"]["content"]
    refused = discord.command(ALICE, "reserve", objet="4")
    assert "déjà posés" in refused["data"]["content"] and buttons(refused)[f"rv:{pid}"]["disabled"] is True
    assert sorted(r.item_id for r in world.raid(pid).reserves) == [1, 3]
    assert "✅ Jeton posé." in discord.command(BOB, "reserve", objet="1")["data"]["content"]  # l'Épée se partage
    assert "réservé à d'autres classes" in discord.command(BOB, "reserve", objet="2")["data"]["content"]
    assert "Choisis l'objet dans la liste" in discord.command(BOB, "reserve", objet="epee")["data"]["content"]
    assert "absent de la table de butin" in discord.command(BOB, "reserve", objet="999")["data"]["content"]
    world.admin.post(f"/raids/{pid}/reserve-ferme", {"item_id": 4, "for_name": "Tank"})
    assert "Cape — Onyxia" not in [c["name"] for c in discord.complete(BOB, "reserve", "objet", "")]
    assert "réserve ferme" in discord.command(BOB, "reserve", objet="4")["data"]["content"]


def test_my_reserves_and_removal(world, discord):
    pid = world.new_raid(W1)
    assert "Tu n'es pas inscrit" in discord.command(ALICE, "mes-reserves")["data"]["content"]
    world.reserve(pid, "Alice", [1, 3])
    world.reserve(pid, "Bob", [1])
    reply = discord.click(ALICE, f"mr:{pid}")
    assert reply["type"] == 4 and "jetons : **2/2**" in reply["data"]["content"]
    removal = [b for key, b in buttons(reply).items() if key.startswith("rm:")]
    assert [b["label"] for b in removal] == ["Retirer Épée", "Retirer Anneau"]
    # Bob ne peut pas retirer le jeton d'Alice.
    discord.click(BOB, removal[0]["custom_id"], private=True)
    assert len(world.raid(pid).reserves) == 3
    reply = discord.click(ALICE, removal[0]["custom_id"], private=True)
    assert reply["type"] == 7 and "Jeton retiré" in reply["data"]["content"] and "jetons : **1/2**" in reply["data"]["content"]
    assert sorted((r.character.name, r.item_id) for r in world.raid(pid).reserves) == [("Alice Test", 3), ("Bob Test", 1)]
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    left = [b for key, b in buttons(discord.click(ALICE, f"mr:{pid}")).items() if key.startswith("rm:")]
    assert left == []
    assert "verrouillées" in discord.click(ALICE, f"rm:{pid}:{world.raid(pid).reserves[0].id}", private=True)["data"]["content"]
    assert "verrouillées" in discord.command(ALICE, "reserve", objet="4", raid=pid)["data"]["content"]
    assert "verrouillées" in discord.click(ALICE, f"rv:{pid}")["data"]["content"]
    assert len(world.raid(pid).reserves) == 2


def test_reserve_menus_boss_then_item_with_pages(world, discord):
    lines = "\n".join(f"{100 + i} ; Objet {i:02d} ; Nefarian" for i in range(30))
    world.admin.post("/butin/onyxias-lair/importer", {"lines": lines})
    pid = world.new_raid(W1)
    reply = discord.click(BOB, f"rv:{pid}")
    assert reply["type"] == 4 and "vient de l'être" in reply["data"]["content"]
    menu = reply["data"]["components"][0]["components"][0]
    assert menu["custom_id"] == f"rvb:{pid}" and [o["label"] for o in menu["options"]] == ["Onyxia", "Nefarian"]
    page = discord.click(BOB, f"rvb:{pid}", ["1"], private=True)
    options = page["data"]["components"][0]["components"][0]["options"]
    assert page["type"] == 7 and len(options) == 25 and options[-1] == {"label": "Suite de la liste…", "value": "p1"}
    page2 = discord.click(BOB, f"rvi:{pid}:1:0", ["p1"], private=True)
    options2 = page2["data"]["components"][0]["components"][0]
    assert options2["custom_id"] == f"rvi:{pid}:1:1" and [o["label"] for o in options2["options"]][-1] == "Objet 29"
    assert len(options2["options"]) == 6
    done = discord.click(BOB, f"rvi:{pid}:1:1", ["129"], private=True)
    assert done["type"] == 7 and "✅ Jeton posé." in done["data"]["content"] and "• Objet 29" in done["data"]["content"]
    onyxia = discord.click(BOB, f"rvb:{pid}", ["0"], private=True)["data"]["components"][0]["components"][0]["options"]
    assert [o["label"] for o in onyxia] == ["Anneau", "Cape", "Épée"]  # pas la Robe des mages
    assert [r.item_id for r in world.raid(pid).reserves] == [129]


def test_bonus_wording_follows_the_per_drop_trigger(world, discord):
    world.set_rules(trigger="per_drop")
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1, 3])
    world.reserve(first, "Bob", [1])
    world.finish(first, winners={"Bob": 1})
    text_ = discord.command(ALICE, "bonus")["data"]["content"]
    assert "• Épée : **+5** (tombé 1 fois sans l'obtenir)" in text_ and "Anneau" not in text_  # l'anneau n'est pas tombé
    assert "tombe et part à un autre" in discord.command(BOB, "bonus")["data"]["content"]
    assert "chaque fois que l'objet tombe" in discord.command(BOB, "aide")["data"]["content"]
    assert "tombé 1 fois sans l'obtenir" in world.players["Alice"].get("/").text


def test_bonus_shows_in_commands_and_menus(world, discord):
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1])
    world.finish(first)
    assert "aucun bonus en cours" in discord.command(BOB, "bonus")["data"]["content"]
    text_ = discord.command(ALICE, "bonus")["data"]["content"]
    assert "**Repaire d'Onyxia**" in text_
    assert "• Épée : **+5** (1 raid(s) sans l'obtenir) → +10 si tu le rates encore" in text_
    pid = world.new_raid(W2)
    assert {"name": "Épée — Onyxia (+5)", "value": "1"} in discord.complete(ALICE, "reserve", "objet", "", raid=pid)
    reply = discord.command(ALICE, "reserve", objet="1", raid=pid)["data"]["content"]
    assert "• Épée — bonus **+5** (+10 si tu le rates encore)" in reply and "⚠️" not in reply
    menu = discord.click(ALICE, f"rvb:{pid}", ["0"], private=True)["data"]["components"][0]["components"][0]
    labels = [o["label"] for o in menu["options"]]
    assert "Épée (+5)" in labels


def test_the_bot_remembers_last_week(world, discord):
    """À l'inscription, le bot rappelle les réserves du dernier raid et les bonus, et les reprend en un clic."""
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1, 3])
    world.reserve(first, "Bob", [4])
    world.finish(first, winners={"Alice": 3})
    pid = world.new_raid(W2)
    reply = discord.click(ALICE, f"su:{pid}")
    text_ = reply["data"]["content"]
    assert "Tes bonus ici : Épée **+5**" in text_ and "La dernière fois tu avais réservé : Épée." in text_  # pas l'objet obtenu
    assert buttons(reply)[f"rl:{pid}"]["style"] == 3
    # Sans reprendre : le menu met ses objets à bonus en tête, et la vue des réserves prévient du bonus laissé.
    menu = discord.click(ALICE, f"rv:{pid}", private=True)["data"]["components"][0]["components"][0]
    assert menu["options"][0]["value"] == "b"
    starred = discord.click(ALICE, f"rvb:{pid}", ["b"], private=True)["data"]
    assert "Mes objets à bonus" in starred["content"]
    assert [o["label"] for o in starred["components"][0]["components"][0]["options"]] == ["Épée (+5)"]
    view = discord.click(ALICE, f"mr:{pid}", private=True)["data"]["content"]
    assert "⚠️ Bonus non repris : Épée (+5). Un bonus repart de zéro si tu viens sans le réserver." in view
    taken = discord.click(ALICE, f"rl:{pid}", private=True)
    assert "✅ Réserves du dernier raid reprises." in taken["data"]["content"] and "⚠️" not in taken["data"]["content"]
    assert [r.item_id for r in world.raid(pid).reserves] == [1] and f"rl:{pid}" not in buttons(taken)
    assert "Rien à reprendre" in discord.click(ALICE, f"rl:{pid}", private=True)["data"]["content"]
    # Bob n'avait pas gagné non plus ; Cleo n'a pas d'historique : rien ne lui est proposé.
    assert f"rl:{pid}" in buttons(discord.click(BOB, f"su:{pid}"))
    quiet = discord.click(CLEO, f"su:{pid}")
    assert f"rl:{pid}" not in buttons(quiet) and "dernière fois" not in quiet["data"]["content"]


# ---------- Personnage ----------

def test_character_command_answers_after_the_armory(world, discord, monkeypatch):
    reply = discord.command("555", "personnage", nom="Nova Star", classe="hunter", role="ranged")
    assert reply == {"type": 5, "data": {"flags": 64}}  # « en cours… » : l'armurerie peut être lente
    assert discord.followups[-1].startswith("✅ Nova Star ajouté.")
    nova = world.session.scalar(select(Character).where(Character.name == "Nova Star"))
    assert (nova.wow_class, nova.role, nova.user.discord_id, nova.is_main) == ("hunter", "ranged", "555", True)
    discord.command("555", "personnage", nom="Sans Classe")
    assert "Quelle est sa classe ?" in discord.followups[-1]  # demandée ici même, par un menu
    discord.command("555", "personnage", nom="Nova Star", classe="mage")
    assert "déjà enregistré" in discord.followups[-1]
    monkeypatch.setattr(external, "blizzard_character",
                        lambda name: {"name": "Judy-Judgement", "wow_class": "paladin", "level": 60, "item_level": 70})
    discord.command("555", "personnage", nom="judy judgement")
    assert discord.followups[-1].startswith("✅ Judy-Judgement ajouté depuis l'armurerie.")
    pid = world.new_raid(W1)
    assert f"suc:{pid}" in buttons(discord.click("555", f"su:{pid}"))


# ---------- Rappels ----------

def test_reminder_goes_in_private_and_falls_back_to_a_mention(world, discord):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [])
    world.reserve(pid, "Cleo", [])
    discord.closed_dms.add(CLEO)
    discord.calls.clear()
    assert "Rappel envoyé" in world.admin.post(f"/raids/{pid}/rappel", {}).text
    assert [who for who, _ in discord.dms] == [BOB]
    assert "tu n'as encore" in discord.dms[0][1] and "/reserve" not in discord.dms[0][1]  # sans effet en privé
    links = [c["url"] for c in discord.dm_components[0][0]["components"]]
    message_id = world.raid(pid).discord_message_id
    assert links == [f"{notify.raid_url(world.raid(pid))}#butin", f"https://discord.com/channels/{GUILD}/{CHANNEL}/{message_id}"]
    channel = [d for m, p, d in discord.calls if p == f"/channels/{CHANNEL}/messages" and "content" in (d or {})][-1]
    assert "Rappel envoyé en privé à 1 inscrit(s)" in channel["content"]
    assert f"Il manque aussi celles de : <@{CLEO}>" in channel["content"] and BOB not in channel["content"]
    assert channel["allowed_mentions"] == {"parse": [], "users": [CLEO]}
    # Rappel automatique : même chemin, une seule fois par raid.
    world.session.execute(Raid.__table__.update().values(reminded_at=None, lock_at=now_local() + timedelta(hours=3)))
    world.session.commit()
    discord.dms.clear()
    assert notify.send_due_reminders(world.session, now_local()) == 1
    assert [who for who, _ in discord.dms] == [BOB]
    assert notify.send_due_reminders(world.session, now_local()) == 0


def test_commands_are_registered_on_the_guild(world, discord):
    ok, message = bot.register_commands()
    assert ok and message == "9 commandes enregistrées, 9 icônes de classe et de spécialisation prêtes."
    method, path, payload = next(c for c in discord.calls if c[0] == "PUT")
    assert path == f"/applications/77/guilds/{GUILD}/commands"
    names = [c["name"] for c in payload]
    assert names == ["raids", "inscription", "absent", "reserve", "mes-reserves", "bonus", "gestion", "aide", "personnage"]
    reserve = next(c for c in payload if c["name"] == "reserve")
    assert reserve["options"][0] == {"name": "objet", "type": 3, "required": True, "autocomplete": True,
                                     "description": reserve["options"][0]["description"]}
    assert all(len(c["description"]) <= 100 and len(o["description"]) <= 100 for c in payload for o in c.get("options", []))
    page = world.admin.post("/admin/discord/commandes", {}).text
    assert "Bot Discord : 9 commandes enregistrées" in page and "/discord/interactions</code>" in page
    assert world.players["Alice"].post("/admin/discord/commandes", {}).status_code == 403
    bot.api = lambda *a, **k: Answer(403)
    assert "pas encore invité" in world.admin.post("/admin/discord/commandes", {}).text


def test_without_bot_nothing_changes(world, monkeypatch):
    calls = []
    monkeypatch.setattr(bot, "api", lambda *a, **k: calls.append(a))
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    assert calls == [] and not bot.ready() and world.raid(pid).discord_message_id is None
    assert "Bot Discord : Le bot n&#39;est pas configuré" in world.admin.post("/admin/discord/commandes", {}).text


# ---------- Base ----------

def test_new_optional_columns_are_added_to_an_existing_table(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'ancien.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE raids (id INTEGER PRIMARY KEY, public_id VARCHAR(16), title VARCHAR(120))"))
        conn.execute(text("INSERT INTO raids (id, public_id, title) VALUES (1, 'abc', 'Ancien raid')"))
    added = dbmod.add_missing_columns(engine)
    assert "raids.discord_message_id" in added and "raids.reminded_at" in added and "raids.lock_at" in added
    assert "raids.starts_at" not in added  # une colonne obligatoire ne s'invente pas
    columns = {c["name"] for c in inspect(engine).get_columns("raids")}
    assert {"discord_channel_id", "discord_message_id", "reminded_at"} <= columns
    with engine.connect() as conn:
        assert conn.execute(text("SELECT title, discord_message_id FROM raids")).one() == ("Ancien raid", None)
    assert dbmod.add_missing_columns(engine) == []
    engine.dispose()


def test_helpers_keep_within_discord_limits(world, discord):
    assert Reserve and Signup and routes_discord.PAGE == 24
    long = routes_discord._say("x" * 5000)
    assert len(long["data"]["content"]) == 1900 and long["data"]["flags"] == 64


# ---------- Butin en MS > OS +1 ----------

def test_a_ms_os_raid_never_offers_a_reserve_in_discord(world, discord):
    world.set_rules(loot_mode="ms_os")
    pid = world.new_raid(W1, lock_at="2026-12-09T18:00")
    embed = discord_bot_announcement(world, pid)
    assert "Inscriptions ouvertes jusqu'à" in embed["description"] and "Réserves ouvertes" not in embed["description"]
    reply = discord.click(ALICE, f"su:{pid}")  # l'inscription : pas de « Réserver » ni de « Mes réserves »
    assert "MS > OS +1" in reply["data"]["content"]
    labels = [c.get("label") for row in reply["data"]["components"] for c in row["components"]]
    assert not {"Réserver", "Mes réserves", "Reprendre mes réserves"} & set(labels)
    panel = discord.command(ALICE, "raids")["data"]  # un seul raid : son panneau
    assert "jetons posés" not in panel["content"] and "rien à réserver" in panel["content"]
    assert not {"Réserver", "Mes réserves"} & {c.get("label") for row in panel["components"] for c in row["components"]}
    # Commandes et vieux boutons : un mot clair, et aucune réserve posée.
    for reply in (discord.command(ALICE, "reserve", objet="1", raid=pid), discord.command(ALICE, "mes-reserves", raid=pid),
                  discord.click(ALICE, f"rv:{pid}"), discord.click(ALICE, f"mr:{pid}"),
                  discord.click(ALICE, f"rvi:{pid}:0", ["1"])):
        assert "pas de réserve à poser" in reply["data"]["content"]
    assert world.raid(pid).reserves == []
    world.session.scalar(select(User).where(User.discord_id == ALICE)).role = "officer"
    world.session.commit()
    officer = discord.command(ALICE, "gestion", raid=pid)["data"]
    assert "jetons posés" not in officer["content"] and "Tous les inscrits ont réservé" not in officer["content"]
    labels = {c.get("label") for row in officer["components"] for c in row["components"]}
    assert "Verrouiller le raid" in labels and "Rappel aux sans-réserve" not in labels


def discord_bot_announcement(world, pid):
    return bot.announcement(world.raid(pid))["embeds"][0]


# ---------- Rôle de raideur ----------

def test_only_raiders_may_sign_up_once_the_guild_names_the_role(world, discord, monkeypatch):
    pid = world.new_raid(W1)
    assert "inscrit" in discord.click(ALICE, f"su:{pid}")["data"]["content"]  # pas de rôle désigné : tout le monde
    monkeypatch.setattr(get_settings(), "discord_raider_role_ids", "555")
    monkeypatch.setattr(get_settings(), "discord_officer_role_ids", "777")
    pid2 = world.new_raid(W2)
    # Bob n'a pas le rôle : ni bouton, ni commande, ni site ; il peut toujours se dire absent.
    denied = discord.send({"type": 3, **discord.member(BOB, "Bob", roles=["123"]),
                           "message": {"flags": 0}, "data": {"custom_id": f"su:{pid2}", "values": []}}).json()
    assert "rôle de raideur" in denied["data"]["content"]
    bob = world.session.scalar(select(User).where(User.discord_id == BOB))
    world.session.refresh(bob)
    assert bob.raider is False
    page = world.players["Bob"].get(f"/raids/{pid2}").text
    assert "rôle de raideur" in page and "Je m&#39;inscris avec" not in page and "Je m'inscris avec" not in page
    world.players["Bob"].post(f"/raids/{pid2}/inscription", {"character_id": world.char("Bob").id, "status": "signed"})
    assert world.raid(pid2).signups == []
    assert "absent" in discord.send({"type": 3, **discord.member(BOB, "Bob", roles=["123"]), "message": {"flags": 0},
                                      "data": {"custom_id": f"ab:{pid2}", "values": []}}).json()["data"]["content"]
    # Cleo a le rôle ; Alice est officière sans l'avoir : toutes deux s'inscrivent.
    for who, roles in ((CLEO, ["555"]), (ALICE, ["777"])):
        reply = discord.send({"type": 3, **discord.member(who, "X", roles=roles), "message": {"flags": 0},
                              "data": {"custom_id": f"su:{pid2}", "values": []}}).json()
        assert "rôle de raideur" not in reply["data"]["content"], who
    statuses = sorted((s.character.name, s.status) for s in world.raid(pid2).signups)
    assert statuses == [("Alice Test", "signed"), ("Bob Test", "declined"), ("Cleo Test", "signed")]


def test_roster_decisions_are_told_in_private_when_the_roster_is_locked(world, discord):
    pid = world.new_raid(W1)
    for name in ("Alice", "Bob", "Cleo"):
        world.reserve(pid, name, [1])
    page = world.players["Bob"].get("/personnages").text
    assert 'name="dm_roster" value="1" checked' in page  # par défaut : oui
    world.players["Bob"].post("/moi/notifications", {})    # Bob coupe ces messages
    assert 'name="dm_roster" value="1" >' in world.players["Bob"].get("/personnages").text
    entries = {s.character.name.split()[0]: s for s in world.raid(pid).signups}
    discord.dms.clear()
    # Enregistrer le roster n'écrit à personne : seul le bouclage prévient.
    world.admin.post(f"/raids/{pid}/roster", {f"decision_{entries['Alice'].id}": "confirmed",
                                              f"decision_{entries['Bob'].id}": "bench"})
    assert discord.dms == []
    world.admin.post(f"/raids/{pid}/roster/boucler", {"rest": "out"})
    assert [who for who, _ in discord.dms] == [ALICE, CLEO]
    assert "Tu es pris" in discord.dms[0][1] and "/personnages#notifications" in discord.dms[0][1]
    assert "pas pris cette fois" in discord.dms[1][1]
    # Rouvert puis bouclé de nouveau : seul celui dont la décision a changé est prévenu.
    world.admin.post(f"/raids/{pid}/roster/rouvrir", {})
    world.admin.post(f"/raids/{pid}/roster", {f"decision_{entries['Cleo'].id}": "confirmed"})
    world.admin.post(f"/raids/{pid}/roster/boucler", {"rest": "out"})
    assert [who for who, _ in discord.dms] == [ALICE, CLEO, CLEO] and "Tu es pris" in discord.dms[2][1]


def test_a_player_can_send_themselves_a_test_message(world, discord):
    discord.dms.clear()
    assert "Message de test envoyé" in world.players["Alice"].post("/moi/notifications/test", {}).text
    assert [who for who, _ in discord.dms] == [ALICE]
    assert "Message de test" in discord.dms[0][1] and "Tu es pris" in discord.dms[0][1]
    discord.closed_dms.add(BOB)
    assert "pas pu vous écrire" in world.players["Bob"].post("/moi/notifications/test", {}).text
