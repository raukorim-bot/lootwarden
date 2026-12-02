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
        self.next_id = 500
        monkeypatch.setattr(bot, "api", self.api)
        monkeypatch.setattr(bot, "later", lambda function, *args: function(*args))
        monkeypatch.setattr(bot, "followup", lambda token, content: self.followups.append(content))

    def api(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        if path == "/users/@me/channels":
            closed = payload["recipient_id"] in self.closed_dms
            return Answer(403 if closed else 200, {"id": f"dm{payload['recipient_id']}"})
        if path.startswith("/channels/dm"):
            self.dms.append((path.split("/")[2][2:], payload["content"]))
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
    assert "pas encore de personnage" in reply["data"]["content"] and "/personnage" in reply["data"]["content"]
    assert world.session.scalar(select(User).where(User.discord_id == "444")).username == "Joueur"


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
    labels = [c["label"] for c in message["components"][0]["components"]]
    assert labels == ["S'inscrire", "Absent", "Réserver", "Mes réserves", "Ouvrir sur le site"]
    assert message["allowed_mentions"] == {"parse": []}
    raid = world.raid(pid)
    assert (raid.discord_channel_id, raid.discord_message_id) == (CHANNEL, "501")
    # Une inscription faite sur le site met l'annonce à jour, sans en publier une seconde.
    world.reserve(pid, "Alice", [1])
    method, path, message = discord.announces()[-1]
    assert (method, path) == ("PATCH", f"/channels/{CHANNEL}/messages/501")
    field = message["embeds"][0]["fields"][0]
    assert field["name"] == "⚔️ DPS mêlée (1)" and field["value"] == "Alice Test"
    assert "1 inscrit(s) · 1 jeton(s)" in message["embeds"][0]["footer"]["text"]
    assert sum(1 for m, _, d in discord.announces() if m == "POST") == 1
    # Verrouillé : on ne réserve plus. Terminé : plus rien ne se clique.
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    state = {c["label"]: c.get("disabled") for c in discord.announces()[-1][2]["components"][0]["components"]}
    assert state["Réserver"] is True and state["S'inscrire"] is False
    world.admin.post(f"/raids/{pid}/statut", {"status": "done"})
    state = {c["label"]: c.get("disabled") for c in discord.announces()[-1][2]["components"][0]["components"]}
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

def test_signup_button_role_change_and_absence(world, discord):
    pid = world.new_raid(W1)
    reply = discord.click(ALICE, f"su:{pid}")
    assert reply["type"] == 4 and reply["data"]["flags"] == 64  # jamais 7 : ce serait réécrire l'annonce publique
    assert "**Alice Test** est inscrit" in reply["data"]["content"] and "DPS mêlée" in reply["data"]["content"]
    assert buttons(reply)[f"ro:{pid}:{world.char('Alice').id}:melee"]["style"] == 1
    reply = discord.click(ALICE, f"ro:{pid}:{world.char('Alice').id}:heal", private=True)
    assert reply["type"] == 7 and "en Soigneur" in reply["data"]["content"]
    assert world.raid(pid).signups[0].role == "heal"
    assert discord.announces()[-1][2]["embeds"][0]["fields"][0]["name"] == "💚 Soigneur (1)"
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
    assert "✅ inscrit avec Alice Bis" in discord.command(ALICE, "raids")["data"]["content"]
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


def test_bonus_shows_in_commands_and_menus(world, discord):
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1])
    world.finish(first)
    assert "aucun bonus en cours" in discord.command(BOB, "bonus")["data"]["content"]
    text_ = discord.command(ALICE, "bonus")["data"]["content"]
    assert "**Repaire d'Onyxia**" in text_ and "• Épée : **+5** (1 tentative(s)) — Alice Test" in text_
    pid = world.new_raid(W2)
    assert {"name": "Épée — Onyxia (+5)", "value": "1"} in discord.complete(ALICE, "reserve", "objet", "", raid=pid)
    assert "• Épée — bonus **+5**" in discord.command(ALICE, "reserve", objet="1", raid=pid)["data"]["content"]
    menu = discord.click(ALICE, f"rvb:{pid}", ["0"], private=True)["data"]["components"][0]["components"][0]
    labels = [o["label"] for o in menu["options"]]
    assert "Épée (+5)" in labels


# ---------- Personnage ----------

def test_character_command_answers_after_the_armory(world, discord, monkeypatch):
    reply = discord.command("555", "personnage", nom="Nova Star", classe="hunter", role="ranged")
    assert reply == {"type": 5, "data": {"flags": 64}}  # « en cours… » : l'armurerie peut être lente
    assert discord.followups[-1].startswith("✅ Nova Star ajouté.")
    nova = world.session.scalar(select(Character).where(Character.name == "Nova Star"))
    assert (nova.wow_class, nova.role, nova.user.discord_id, nova.is_main) == ("hunter", "ranged", "555", True)
    discord.command("555", "personnage", nom="Sans Classe")
    assert discord.followups[-1].startswith("❌ Choisissez la classe") and "option `classe`" in discord.followups[-1]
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
    assert "tu n'as encore" in discord.dms[0][1] and "`/reserve`" in discord.dms[0][1]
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
    assert ok and message == "7 commandes enregistrées."
    method, path, payload = discord.calls[-1]
    assert (method, path) == ("PUT", f"/applications/77/guilds/{GUILD}/commands")
    names = [c["name"] for c in payload]
    assert names == ["raids", "inscription", "absent", "reserve", "mes-reserves", "bonus", "personnage"]
    reserve = next(c for c in payload if c["name"] == "reserve")
    assert reserve["options"][0] == {"name": "objet", "type": 3, "required": True, "autocomplete": True,
                                     "description": reserve["options"][0]["description"]}
    assert all(len(c["description"]) <= 100 and len(o["description"]) <= 100 for c in payload for o in c.get("options", []))
    page = world.admin.post("/admin/discord/commandes", {}).text
    assert "Bot Discord : 7 commandes enregistrées." in page and "/discord/interactions</code>" in page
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
