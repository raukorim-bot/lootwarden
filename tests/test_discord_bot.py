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
from app.models import Character, Raid, RaidMessage, Reserve, Signup, User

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
        monkeypatch.setattr(bot, "_vanishing", {})
        monkeypatch.setattr(bot, "_vanishing_thread", [None])  # pas de tâche de fond : les tests appellent `vanish_due`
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
    assert field["name"] == "Mage (1)" and field["value"] == "`01` Alice Test · Mage"
    assert "1 inscrit(s) · 1 jeton(s)" in message["embeds"][0]["footer"]["text"]
    assert sum(1 for m, _, d in discord.announces() if m == "POST") == 1
    # Verrouillé : on ne réserve plus. Terminé : plus rien ne se clique.
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    state = {c["label"]: c.get("disabled") for row in discord.announces()[-1][2]["components"] for c in row["components"]}
    assert state["Réserver"] is True and state["S'inscrire (1)"] is False
    world.admin.post(f"/raids/{pid}/statut", {"status": "done"})
    state = {c["label"]: c.get("disabled") for row in discord.announces()[-1][2]["components"] for c in row["components"]}
    assert state["S'inscrire (1)"] is True and state["Mes réserves"] is True
    # Message effacé à la main dans Discord : l'annonce est republiée.
    pid2 = world.new_raid(W2)
    discord.api = lambda method, path, payload=None: (discord.calls.append((method, path, payload)),
                                                     Answer(404 if method == "PATCH" else 200, {"id": "900"}))[1]
    bot.api = discord.api
    world.reserve(pid2, "Bob", [])
    assert world.raid(pid2).discord_message_id == "900"
    world.admin.post(f"/raids/{pid2}/supprimer", {})
    assert discord.calls[-1][:2] == ("DELETE", f"/channels/{CHANNEL}/messages/900")


# ---------- Plusieurs salons ----------

OTHER = "9001"


@pytest.fixture
def two_channels(discord, monkeypatch):
    """Le bot est inscrit sur deux salons ; Discord donne le nom du premier, le second lui est invisible."""
    monkeypatch.setattr(get_settings(), "discord_channel_id", f"{CHANNEL}, {OTHER},{CHANNEL},pas-un-salon")
    plain = discord.api

    def api(method, path, payload=None):
        if method == "GET" and path == f"/channels/{CHANNEL}":
            discord.calls.append((method, path, payload))
            return Answer(200, {"id": CHANNEL, "name": "raids-40"})
        if method == "GET" and path == f"/channels/{OTHER}":
            discord.calls.append((method, path, payload))
            return Answer(403)
        return plain(method, path, payload)

    monkeypatch.setattr(bot, "api", api)
    return discord


def posts(discord, channel):
    return [d for m, p, d in discord.calls if (m, p) == ("POST", f"/channels/{channel}/messages")]


def test_the_channel_setting_lists_several_channels_and_the_first_is_the_default(world, two_channels):
    assert get_settings().channel_ids == [CHANNEL, OTHER] and bot.can_announce()
    assert bot.channel_choices() == {CHANNEL: "#raids-40", OTHER: f"Salon {OTHER} (invisible pour le bot)"}
    bot.channel_choices()  # (les noms sont gardés : Discord n'est pas réinterrogé à chaque page)
    assert sum(1 for m, _, _ in two_channels.calls if m == "GET") == 3  # la liste du serveur (illisible ici), puis chaque salon
    # Sans choix, ou avec un salon qui n'est pas au bot : le premier de la liste.
    for extra in ({}, {"channel": "123456"}):
        pid = world.new_raid(W1, **extra)
        assert world.raid(pid).discord_channel_id == CHANNEL
    assert len(posts(two_channels, CHANNEL)) == 2 and not posts(two_channels, OTHER)


def test_a_single_channel_offers_no_choice(world, discord):
    assert bot.channel_choices() == {}
    assert 'name="channel"' not in world.admin.get("/raids/nouveau").text
    assert not [c for c in discord.calls if c[0] == "GET"]


def test_a_raid_is_announced_in_its_own_channel_with_all_its_messages(world, two_channels):
    form = world.admin.get("/raids/nouveau").text
    assert f'<option value="{CHANNEL}" selected>#raids-40</option>' in form and f'<option value="{OTHER}" >' in form
    pid = world.new_raid(W1, channel=OTHER)
    raid = world.raid(pid)
    assert (raid.discord_channel_id, raid.discord_message_id) == (OTHER, "501")
    assert len(posts(two_channels, OTHER)) == 1 and not posts(two_channels, CHANNEL)
    # Mise à jour de l'annonce, rappel, verrouillage, roster et bilan : tout reste dans le salon du raid.
    world.reserve(pid, "Alice", [1])
    assert two_channels.announces()[-1][:2] == ("PATCH", f"/channels/{OTHER}/messages/501")
    two_channels.closed_dms.add(ALICE)
    world.players["Bob"].post(f"/raids/{pid}/inscription", {"character_id": world.char("Bob").id, "status": "signed"})
    world.admin.post(f"/raids/{pid}/rappel", {})
    world.finish(pid, winners={"Alice": 1})
    texts = [d["content"] for d in posts(two_channels, OTHER) if "content" in d]
    assert any("les réserves ferment" in text for text in texts) and any("réserves verrouillées" in text for text in texts)
    assert any("terminé" in text for text in texts)
    assert not posts(two_channels, CHANNEL)
    # Le formulaire de modification propose les salons, celui du raid choisi ; un duplicata garde ce salon.
    assert f'<option value="{OTHER}" selected>' in world.admin.get(f"/raids/{pid}").text
    world.admin.post(f"/raids/{pid}/dupliquer", {"days": 7})
    copy = world.session.scalars(select(Raid).order_by(Raid.id.desc())).first()
    assert copy.public_id != pid and copy.discord_channel_id == OTHER and copy.discord_message_id


def test_moving_a_raid_to_another_channel_moves_its_announcement(world, two_channels, monkeypatch):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    raid = world.raid(pid)
    raid.discord_notes = "777"  # un message de roster posé dans l'ancien salon
    world.session.commit()
    edit = {"title": raid.title, "starts_at": W1, "lock_at": "", "note": ""}
    world.admin.post(f"/raids/{pid}/modifier", {**edit, "channel": CHANNEL})  # même salon : rien ne bouge
    assert world.raid(pid).discord_message_id == "501" and not [c for c in two_channels.calls if c[0] == "DELETE"]
    world.admin.post(f"/raids/{pid}/modifier", {**edit, "channel": OTHER})
    deleted = sorted(p for m, p, _ in two_channels.calls if m == "DELETE")
    assert deleted == [f"/channels/{CHANNEL}/messages/501", f"/channels/{CHANNEL}/messages/777"]
    raid = world.raid(pid)
    assert raid.discord_channel_id == OTHER and raid.discord_message_id not in (None, "501") and raid.discord_notes is None
    assert "1 inscrit(s)" in posts(two_channels, OTHER)[-1]["embeds"][0]["footer"]["text"]
    # Un salon retiré du réglage : le raid déjà annoncé y reste, un nouveau raid va au salon par défaut.
    world.session.add(Raid(public_id="orphelin", instance_id=1, title="Orphelin", starts_at=raid.starts_at,
                           discord_channel_id=OTHER))
    world.session.commit()
    monkeypatch.setattr(get_settings(), "discord_channel_id", CHANNEL)
    assert bot.channel_of(world.raid(pid)) == OTHER and bot.channel_of(world.raid("orphelin")) == CHANNEL


def test_every_message_of_a_raid_follows_it_to_its_new_channel(world, two_channels):
    """Rappel, verrouillage, roster et bilan : en changeant de salon, le raid emporte tout ce que le bot a dit de lui."""
    pid = world.new_raid(W1)
    other_raid = world.new_raid(W2)
    world.reserve(pid, "Alice", [1])
    two_channels.closed_dms.add(BOB)  # (injoignable en privé : le rappel le mentionne dans le salon)
    world.players["Bob"].post(f"/raids/{pid}/inscription", {"character_id": world.char("Bob").id, "status": "signed"})
    world.admin.post(f"/raids/{pid}/rappel", {})
    world.admin.post(f"/raids/{pid}/roster/boucler", {"rest": "confirmed"})
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    said = [m.payload["content"] for m in world.raid(pid).messages]
    assert len(said) == 3 and "les réserves ferment" in said[0] and "roster est bouclé" in said[1]
    assert "réserves verrouillées" in said[2] and [m.tidy for m in world.raid(pid).messages] == [True, True, True]
    assert f"<@{BOB}>" in said[0] and world.raid(pid).messages[0].payload["allowed_mentions"]["users"] == [BOB]
    before = {m.message_id for m in world.raid(pid).messages} | {world.raid(pid).discord_message_id}
    two_channels.calls.clear()
    raid = world.raid(pid)
    world.admin.post(f"/raids/{pid}/modifier", {"title": raid.title, "starts_at": W1, "lock_at": "", "note": "",
                                                "channel": OTHER})
    # Tout a quitté l'ancien salon, et rien d'autre : le second raid garde son annonce.
    deleted = {p.rsplit("/", 1)[1] for m, p, _ in two_channels.calls if m == "DELETE"}
    assert deleted == before and all(p.startswith(f"/channels/{CHANNEL}/") for m, p, _ in two_channels.calls if m == "DELETE")
    assert world.raid(other_raid).discord_message_id not in deleted
    # Dans le nouveau : l'annonce d'abord, puis les mêmes messages dans le même ordre, sans notifier personne.
    moved = posts(two_channels, OTHER)
    assert "embeds" in moved[0] and [d["content"] for d in moved[1:]] == said
    assert all(d["allowed_mentions"] == {"parse": []} for d in moved[1:]) and not posts(two_channels, CHANNEL)
    raid = world.raid(pid)
    assert {m.channel_id for m in raid.messages} == {OTHER} and not before & {m.message_id for m in raid.messages}
    assert raid.discord_channel_id == OTHER and raid.discord_message_id not in before
    # La suite se passe dans le nouveau salon ; un raid supprimé emporte tous ses messages.
    world.admin.post(f"/raids/{pid}/statut", {"status": "done"})
    assert "terminé" in posts(two_channels, OTHER)[-1]["content"] and len(world.raid(pid).messages) == 4
    present = {m.message_id for m in world.raid(pid).messages} | {world.raid(pid).discord_message_id}
    two_channels.calls.clear()
    world.admin.post(f"/raids/{pid}/supprimer", {})
    assert {p.rsplit("/", 1)[1] for m, p, _ in two_channels.calls if m == "DELETE"} == present
    assert all(p.startswith(f"/channels/{OTHER}/") for m, p, _ in two_channels.calls if m == "DELETE")


def test_bulk_creation_and_the_test_message_follow_the_channels(world, two_channels):
    assert 'name="channel"' in world.admin.get("/calendrier?mois=2026-12&choisir=1").text
    world.admin.post("/raids/en-masse", {"days": ["2026-12-10", "2026-12-17"], "instance_id": 1, "hour": "21:00",
                                         "channel": OTHER})
    made = world.session.scalars(select(Raid)).all()
    assert len(made) == 2 and {r.discord_channel_id for r in made} == {OTHER}
    page = world.admin.post("/admin/test/discord", {}).text
    assert "message de test envoyé dans les 2 salons" in page
    assert len([d for d in posts(two_channels, CHANNEL) if "content" in d]) == 1


def test_the_default_channel_is_chosen_in_the_settings(world, two_channels):
    page = block(world.admin.get("/admin/discord").text)
    assert 'action="/admin/discord/salons"' in page and "#raids-40" in page and "n'a pas pu lire la liste des salons" in page
    assert page.count('name="channels"') == 2 and page.count(" checked>") == 3  # deux salons cochés, un par défaut
    assert bot.default_channel() == CHANNEL
    # Un salon qui n'est pas au bot ne passe pas ; un joueur ne règle rien.
    world.players["Alice"].post("/admin/discord/salons", {"channels": [OTHER], "default": OTHER})
    assert bot.channels() == [CHANNEL, OTHER] and bot.default_channel() == CHANNEL
    reply = world.admin.post("/admin/discord/salons", {"channels": [CHANNEL, OTHER, "123456"], "default": OTHER}).text
    assert "Salons d&#39;annonce enregistrés : #raids-40" in reply and "Par défaut : Salon 9001" in reply
    assert bot.channels() == [CHANNEL, OTHER] and bot.default_channel() == OTHER
    # Il est proposé à la création (seul ou en masse), et sert quand le formulaire n'en dit rien.
    assert f'<option value="{OTHER}" selected>' in world.admin.get("/raids/nouveau").text
    assert f'<option value="{OTHER}" selected>' in world.admin.get("/calendrier?mois=2026-12&choisir=1").text
    pid = world.new_raid(W1)
    assert world.raid(pid).discord_channel_id == OTHER and len(posts(two_channels, OTHER)) == 1
    explicit = world.new_raid(W2, channel=CHANNEL)
    assert world.raid(explicit).discord_channel_id == CHANNEL
    # Un message qui n'est lié à aucun raid part dans le salon par défaut.
    assert bot.post_channel({"content": "test"}) and posts(two_channels, OTHER)[-1] == {"content": "test"}
    # Salon par défaut décoché : on retombe sur le premier qui reste ; le raid annoncé reste où il est.
    world.admin.post("/admin/discord/salons", {"channels": [CHANNEL], "default": OTHER})
    assert bot.channels() == [CHANNEL] and bot.default_channel() == CHANNEL and bot.channel_of(world.raid(pid)) == OTHER


VIEW, SEND, EMBED = 0x400, 0x800, 0x4000


def block(page):
    """Le bloc « Salons Discord » de la page des réglages."""
    return page[page.index('id="salon"'):]


@pytest.fixture
def guild(discord, monkeypatch):
    """Un serveur que le bot sait lire : deux catégories, des salons où il peut écrire et d'autres non. Aucun salon
    dans DISCORD_CHANNEL_ID : tout se règle sur le site."""
    monkeypatch.setattr(get_settings(), "discord_channel_id", "")
    deny = lambda who, bits: {"id": who, "type": 0, "allow": "0", "deny": str(bits)}  # noqa: E731
    allow = lambda who, bits: {"id": who, "type": 0, "allow": str(bits), "deny": "0"}  # noqa: E731
    server = {
        "channels": [
            {"id": "10", "type": 4, "name": "Raids", "position": 1},
            {"id": "11", "type": 4, "name": "Officiers", "position": 0},
            {"id": OTHER, "type": 0, "name": "raids-20", "parent_id": "10", "position": 1},
            {"id": CHANNEL, "type": 0, "name": "raids-40", "parent_id": "10", "position": 0},
            {"id": "9002", "type": 0, "name": "officiers", "parent_id": "11", "position": 0,
             "permission_overwrites": [deny(GUILD, VIEW)]},
            # Fermé à tous en écriture, rouvert au rôle du bot.
            {"id": "9003", "type": 5, "name": "annonces", "position": 0,
             "permission_overwrites": [deny(GUILD, SEND), allow("r1", SEND)]},
            {"id": "9004", "type": 2, "name": "Vocal", "parent_id": "10", "position": 0},
            {"id": "9005", "type": 0, "name": "muet", "parent_id": "10", "position": 2,
             "permission_overwrites": [deny("77", SEND)]},  # (77 : le bot lui-même)
        ],
        "roles": [{"id": GUILD, "permissions": str(VIEW | SEND | EMBED)}, {"id": "r1", "permissions": "0"}],
        "member": {"roles": ["r1"]},
    }
    plain = discord.api

    def api(method, path, payload=None):
        answers = {f"/guilds/{GUILD}/channels": server["channels"], f"/guilds/{GUILD}/roles": server["roles"],
                   f"/guilds/{GUILD}/members/77": server["member"]}
        if method == "GET" and path in answers:
            discord.calls.append((method, path, payload))
            return Answer(200, answers[path]) if answers[path] is not None else Answer(404)
        return plain(method, path, payload)

    monkeypatch.setattr(bot, "api", api)
    discord.server = server
    return discord


def test_the_bot_discovers_the_channels_it_can_write_in(world, guild):
    found = bot.discover()
    assert list(found) == ["9003", "9002", CHANNEL, OTHER, "9005"]  # ordre de Discord ; pas de vocal ni de catégorie
    assert {one: c["ok"] for one, c in found.items()} == {"9003": True, "9002": False, CHANNEL: True, OTHER: True, "9005": False}
    assert found[CHANNEL] == {"id": CHANNEL, "name": "raids-40", "category": "Raids", "ok": True, "can_clean": False}
    # Rien de coché, rien dans DISCORD_CHANNEL_ID : pas d'annonce, et la page propose les salons où le bot peut écrire.
    assert not bot.can_announce() and bot.default_channel() == ""
    page = block(world.admin.get("/admin/discord").text)
    assert all(name in page for name in ("#annonces", "#raids-40", "#raids-20")) and "#officiers" not in page
    assert "#muet" not in page and "Vocal" not in page and "n'a pas pu lire" not in page and " checked>" not in page
    # Un officier coche deux salons : le bot annonce, sans que DISCORD_CHANNEL_ID existe. Les salons où il ne peut
    # pas écrire, les vocaux et les inconnus ne passent pas.
    reply = world.admin.post("/admin/discord/salons", {"channels": [OTHER, CHANNEL, "9002", "9004", "424242"], "default": OTHER})
    assert "Salons d&#39;annonce enregistrés : #raids-40, #raids-20. Par défaut : #raids-20." in reply.text
    assert bot.channels() == [CHANNEL, OTHER] and bot.can_announce() and bot.default_channel() == OTHER
    assert bot.channel_choices() == {CHANNEL: "#raids-40", OTHER: "#raids-20"}
    assert not [p for m, p, _ in guild.calls if m == "GET" and p.startswith("/channels/")]  # les noms viennent de la liste
    pid = world.new_raid(W1)
    assert world.raid(pid).discord_channel_id == OTHER and len(posts(guild, OTHER)) == 1
    # Le bot perd l'accès à un salon retenu : il reste coché, signalé, dès que la liste est relue.
    guild.server["channels"][2]["permission_overwrites"] = [{"id": "r1", "type": 0, "allow": "0", "deny": str(VIEW)}]
    assert "ne peut pas y écrire" not in world.admin.get("/admin/discord").text  # (liste gardée dix minutes)
    page = world.admin.get("/admin/discord?relire=1").text
    assert "ne peut pas y écrire" in page and "#raids-20" in page and bot.channels() == [CHANNEL, OTHER]
    # Tout décocher : retour à DISCORD_CHANNEL_ID, ici vide, donc plus d'annonce.
    assert "Aucun salon coché" in world.admin.post("/admin/discord/salons", {}).text
    assert bot.channels() == [] and not bot.can_announce()


def test_an_administrator_bot_can_write_everywhere_and_unknown_roles_hide_nothing(world, guild):
    guild.server["roles"][1]["permissions"] = "8"
    assert all(c["ok"] for c in bot.discover().values())
    guild.server["roles"][1]["permissions"] = "0"
    guild.server["member"] = None  # (rôles du bot illisibles : on propose tout, le message de test tranchera)
    assert all(c["ok"] for c in bot.discover().values())


def test_without_the_bot_the_settings_page_shows_no_channel(world):
    assert 'action="/admin/discord/salons"' not in world.admin.get("/admin/discord").text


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
    assert discord.announces()[-1][2]["embeds"][0]["fields"][0]["value"] == "`01` Cleo Test · Prêtre Sacré"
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


def test_reminders_leave_the_channel_once_the_raid_is_over_even_with_a_webhook(world, discord, monkeypatch):
    """Le webhook passait avant le bot : rappels et verrouillages, jamais retenus, restaient dans le salon."""
    monkeypatch.setattr(get_settings(), "discord_webhook_url", "https://discord.com/api/webhooks/123/abc")
    monkeypatch.setattr(notify.httpx, "post", lambda *a, **k: pytest.fail("le webhook ne sert plus quand le bot est là"))
    pid = world.new_raid(W1)
    discord.closed_dms.add(BOB)
    for name, status in (("Alice", "tentative"), ("Bob", "signed")):
        world.players[name].post(f"/raids/{pid}/inscription", {"character_id": world.char(name).id, "status": status})
    discord.closed_dms.add(ALICE)
    world.admin.post(f"/raids/{pid}/rappel", {})
    notify.send_maybe_reminder(world.raid(pid))
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    world.admin.post(f"/raids/{pid}/statut", {"status": "done"})
    raid = world.raid(pid)
    said = [m.payload["content"] for m in raid.messages]
    assert [m.tidy for m in raid.messages] == [True, True, True, False]
    assert "ferment" in said[0] and "Peut-être" in said[1] and "verrouillées" in said[2] and "terminé" in said[3]
    leaving = {m.message_id for m in raid.messages if m.tidy} | {raid.discord_message_id}
    raid.starts_at = now_local() - timedelta(hours=25)
    world.session.commit()
    discord.calls.clear()
    assert bot.tidy() == 1
    assert {p.rsplit("/", 1)[1] for m, p, _ in discord.calls if m == "DELETE"} == leaving
    assert [m.payload["content"] for m in world.raid(pid).messages] == [said[3]]  # le bilan reste


def test_the_players_own_answer_stands_out_and_the_announcement_counts_answers(world, discord):
    """Les boutons publics sont les mêmes pour tous : ils comptent. Ceux de la réponse privée disent la sienne."""
    pid = world.new_raid(W1)

    def own(reply):
        return [(b["label"], b["disabled"]) for b in reply["data"]["components"][0]["components"]]

    def public():
        return [b["label"] for b in bot.announcement(world.raid(pid))["components"][0]["components"]]

    assert public() == ["S'inscrire", "Peut-être", "Absent"]
    signed = [("✅ Tu es inscrit", True), ("Peut-être", False), ("Absent", False)]
    assert own(discord.click(ALICE, f"su:{pid}")) == signed
    assert public() == ["S'inscrire (1)", "Peut-être", "Absent"]
    reply = discord.click(ALICE, f"pe:{pid}", private=True)
    assert reply["type"] == 7  # le message privé change sur place
    assert own(reply) == [("Je viens", False), ("❔ Tu es en peut-être", True), ("Absent", False)]
    assert public() == ["S'inscrire", "Peut-être (1)", "Absent"]
    assert own(discord.click(ALICE, f"ab:{pid}", private=True)) == [
        ("Finalement, je viens", False), ("Peut-être", False), ("👋 Tu es absent", True)]
    assert public() == ["S'inscrire", "Peut-être", "Absent (1)"]


def test_private_replies_say_which_date_they_are_about(world, discord):
    """Le même raid revient chaque semaine : sans la date, « inscrit à Sommet d'Hyjal » ne dit pas lequel."""
    from app.deps import to_timestamp
    pid, other = world.new_raid(W1), world.new_raid(W2)
    date = f"📅 <t:{to_timestamp(world.raid(pid).starts_at)}:F>"
    for action in ("su", "pe", "rv", "mr", "ab"):
        said = discord.click(ALICE, f"{action}:{pid}")["data"]["content"]
        assert date in said, (action, said)
    assert date not in discord.click(ALICE, f"su:{other}")["data"]["content"]


def test_private_replies_vanish_after_ten_minutes_without_a_click(world, discord, monkeypatch):
    clock, deleted = [time.time()], []
    monkeypatch.setattr(bot.time, "time", lambda: clock[0])
    monkeypatch.setattr(bot.httpx, "delete", lambda url, **k: deleted.append(url.split("/webhooks/")[1]))
    pid = world.new_raid(W1)

    def click(action, token, message, id="i-x"):
        return discord.send({"type": 3, "id": id, "token": token, **discord.member(ALICE), "message": message,
                             "data": {"custom_id": f"{action}:{pid}", "values": []}}, stamp=str(int(clock[0]))).json()

    public, private = {"id": "501", "flags": 0}, {"id": "9", "flags": 64, "interaction_metadata": {"id": "i-1"}}
    assert click("su", "t1", public, id="i-1")["type"] == 4  # sous l'annonce : une réponse privée naît
    clock[0] += 500
    assert click("pe", "t2", private)["type"] == 7  # un clic dessus relance les dix minutes, avec son propre jeton
    clock[0] += 500
    assert bot.vanish_due() == 0 and deleted == []
    clock[0] += 101
    assert bot.vanish_due() == 1 and deleted == ["77/t2/messages/@original"]
    # Jamais l'annonce : une mise à jour qui viserait un message public n'est pas programmée.
    bot.vanish_later({"id": "i-2", "token": "t3", "message": public}, {"type": 7, "data": {"flags": 64}})
    bot.vanish_later({"id": "i-2", "token": "t3", "message": public}, {"type": 6})
    assert bot._vanishing == {}
    # Coupé depuis l'administration, puis réactivé.
    page = world.admin.get("/admin/discord").text
    assert "Effacement activé" in page and "Désactiver l'effacement" in page
    page = world.admin.post("/admin/discord/effacement", {"vanish": "0"}).text
    assert "Effacement désactivé" in page and not bot.vanish_enabled()
    click("su", "t4", public, id="i-4")
    clock[0] += 601
    assert bot.vanish_due() == 0 and len(deleted) == 1 and bot._vanishing == {}
    world.admin.post("/admin/discord/effacement", {"vanish": "1"})
    assert bot.vanish_enabled()


def _id(hours, n=0):
    """L'identifiant d'un message posté il y a `hours` heures."""
    return str((int((time.time() - hours * 3600) * 1000) - 1420070400000 << 22) + n)


def test_a_clean_channel_keeps_only_active_raids_and_pinned_messages(world, two_channels, monkeypatch):
    pid, past = world.new_raid(W1), world.new_raid(W2)
    note, summary, chat, fresh, pinned, old = _id(30), _id(31), _id(48), _id(1), _id(400), _id(500)
    announce, extra = _id(200), _id(600)
    raid, gone = world.raid(pid), world.raid(past)
    raid.discord_message_id = announce
    gone.discord_message_id, gone.starts_at = None, now_local() - timedelta(hours=72)
    for owner, one in ((raid, note), (gone, summary)):
        world.session.add(RaidMessage(raid_id=owner.id, channel_id=CHANNEL, message_id=one, payload={}, tidy=False))
    world.session.commit()
    history = [{"id": one, "pinned": one == pinned} for one in (fresh, note, summary, chat, announce, pinned, old, extra)]
    plain = bot.api
    refuse = []

    def api(method, path, payload=None):
        if "/messages?limit=100" in path:
            two_channels.calls.append((method, path, payload))
            return Answer(200, history if CHANNEL in path else [])
        if refuse and "bulk-delete" in path:
            return Answer(403)
        return plain(method, path, payload)

    monkeypatch.setattr(bot, "api", api)
    two_channels.calls.clear()
    assert bot.sweep() == 0 and two_channels.calls == []  # éteint par défaut : rien n'est même lu
    page = world.admin.get("/admin/discord").text
    assert 'id="nettoyage"' in page and page.count('name="clean"') == 2 and "ceux des joueurs" in page
    reply = world.admin.post("/admin/discord/nettoyage", {"clean": [CHANNEL, "424242"]}).text
    assert "Nettoyage automatique activé pour : #raids-40." in reply and bot.clean_channels() == [CHANNEL]
    # Supprimés : le bilan du raid passé, le message d'un joueur, et un à un ceux de plus de quatorze jours.
    assert [d["messages"] for m, p, d in two_channels.calls if p.endswith("bulk-delete")] == [[summary, chat]]
    assert [p.rsplit("/", 1)[1] for m, p, _ in two_channels.calls if m == "DELETE"] == [old, extra]
    assert not [p for _, p, _ in two_channels.calls if f"/channels/{OTHER}/messages" in p]  # salon non coché
    assert [m.message_id for m in world.raid(pid).messages] == [note] and world.raid(past).messages == []
    assert world.raid(pid).discord_message_id == announce
    refuse.append(True)  # droit manquant : on n'insiste pas, et rien n'est oublié en base
    history[:] = [{"id": summary}, {"id": chat}]
    assert bot.sweep() == 0
    world.admin.post("/admin/discord/salons", {"channels": [CHANNEL, OTHER], "default": OTHER})
    assert bot.clean_channels() == [CHANNEL]  # changer les salons ne perd pas le réglage
    assert "désactivé" in world.admin.post("/admin/discord/nettoyage", {}).text and bot.clean_channels() == []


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
    page = world.players["Bob"].get("/moi").text
    assert 'name="dm_roster" value="1" checked' in page  # par défaut : oui
    world.players["Bob"].post("/moi/notifications", {})    # Bob coupe ces messages
    assert 'name="dm_roster" value="1" >' in world.players["Bob"].get("/moi").text
    entries = {s.character.name.split()[0]: s for s in world.raid(pid).signups}
    discord.dms.clear()
    # Enregistrer le roster n'écrit à personne : seul le bouclage prévient.
    world.admin.post(f"/raids/{pid}/roster", {f"decision_{entries['Alice'].id}": "confirmed",
                                              f"decision_{entries['Bob'].id}": "bench"})
    assert discord.dms == []
    world.admin.post(f"/raids/{pid}/roster/boucler", {"rest": "out"})
    assert [who for who, _ in discord.dms] == [ALICE, CLEO]
    assert "Tu es pris" in discord.dms[0][1] and "/moi#notifications" in discord.dms[0][1]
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


def test_each_announcement_update_is_logged_and_a_stale_copy_kept_by_discord_is_flagged(world, discord, caplog):
    pid = world.new_raid(W1)
    caplog.set_level("INFO", logger="srplus.bot")
    world.reserve(pid, "Alice", [1])
    assert f"Annonce {pid} mise à jour : « 1 inscrit(s)" in caplog.text and "(1 présents en base" in caplog.text
    # Discord répond 200 mais garde l'ancien contenu : on le dit dans le journal.
    plain = discord.api

    def stale(method, path, payload=None):
        answer = plain(method, path, payload)
        if method == "PATCH":
            return Answer(200, {"embeds": [{"description": "vieux", "footer": {"text": "0 inscrit(s)"}}]})
        return answer

    bot.api = stale
    caplog.clear()
    world.reserve(pid, "Bob", [])
    assert "Discord garde un autre contenu que celui envoyé" in caplog.text and "gardé « 0 inscrit(s)" in caplog.text
