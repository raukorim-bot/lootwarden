"""L'annonce du bot : un tableau des inscrits à la façon de Raid-Helper, avec classes, spécialisations et icônes."""

import pytest
from sqlalchemy import select

from app import badges, discord_bot, services
from app.models import SPECS, Signup

W1 = "2026-12-09T21:00"


@pytest.fixture(autouse=True)
def _no_icons(monkeypatch):
    monkeypatch.setattr(discord_bot, "_icons", {})
    monkeypatch.setattr(badges, "official", lambda icon: None)  # jamais de réseau dans la suite


def _set(world, pid, name, **values):
    entry = world.session.scalar(select(Signup).where(Signup.character_id == world.char(name).id).order_by(Signup.id.desc()))
    world.admin.post(f"/raids/{pid}/roster", {f"{key}_{entry.id}": value for key, value in values.items()})


def _fields(world, pid):
    embed = discord_bot.announcement(world.raid(pid))["embeds"][0]
    return {f["name"]: f["value"] for f in embed["fields"] if f != discord_bot.BLANK}, embed


def test_table_groups_tanks_then_heals_then_classes_and_numbers_players_in_signup_order(world):
    world.add_player("Dan", "rogue")
    world.add_player("Eve", "mage")
    pid = world.new_raid(W1)
    for name in ("Cleo", "Alice", "Bob", "Dan", "Eve"):  # ordre d'inscription
        world.reserve(pid, name, [1] if name not in ("Bob", "Eve") else [])
    _set(world, pid, "Cleo", role="heal", status="confirmed")
    _set(world, pid, "Bob", role="tank")
    _set(world, pid, "Dan", status="bench")
    fields, embed = _fields(world, pid)
    assert fields == {
        "🛡️ Tanks (1)": "`03` Bob Test · Guerrier",
        "💚 Soigneurs (1)": "`01` Cleo Test · Prêtre 👍",  # 👍 : pris par un officier, seule marque à côté d'un nom
        "Mage (2)": "`02` Alice Test · Mage" + chr(10) + "`04` Eve Test · Mage",
        "🪑 Remplaçants (1)": "Dan Test (Voleur ⚔️)",
    }
    # Grille alignée : la rangée des rôles, puis celle des classes, chacune complétée à trois colonnes.
    blank = discord_bot.BLANK["name"]
    assert [f["name"] for f in embed["fields"]] == [
        "🛡️ Tanks (1)", "💚 Soigneurs (1)", blank, "Mage (2)", blank, blank, "🪑 Remplaçants (1)"]
    assert sum(1 for f in embed["fields"] if f["inline"]) % 3 == 0
    assert "👥 **4/40**" in embed["description"]
    assert "🛡️ Tank **1** · 💚 Soigneur **1** · ⚔️ DPS mêlée **2** · 🏹 DPS distance **0**" in embed["description"]
    assert "Guerrier **1** · Prêtre **1** · Mage **2**" in embed["description"]  # composition par classe
    assert "5 inscrit(s)" in embed["footer"]["text"]
    assert "🎟️ Réserves posées : **2/4** joueurs" in embed["description"]  # en total : le remplaçant n'y compte pas
    assert not any(mark in str(embed) for mark in "✅❌")  # se confondaient avec « pris / non pris »


def test_a_long_list_spills_into_a_second_field_instead_of_being_cut(world):
    pid = world.new_raid(W1)
    for i in range(45):
        world.add_player(f"Joueur{i:02d}xxxxxxxxxxxxxxxx", "mage")
        world.reserve(pid, f"Joueur{i:02d}xxxxxxxxxxxxxxxx", [])
    fields = discord_bot.announcement(world.raid(pid))["embeds"][0]["fields"]
    fields = [f for f in fields if f != discord_bot.BLANK]
    assert [f["name"] for f in fields] == ["Mage (45)", "Mage (suite)"]
    assert all(len(f["value"]) <= 1024 for f in fields)
    assert sum(f["value"].count(chr(10)) + 1 for f in fields) == 45
    assert fields[1]["value"].endswith("`45` Joueur44xxxxx… · Mage")  # nom abrégé : il tient sur une ligne


# ---------- Spécialisations ----------

def test_a_spec_shows_in_the_table_and_sets_the_role(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Cleo", [1])  # prêtresse, inscrite en DPS mêlée par défaut
    cleo = world.char("Cleo")
    assert services.set_spec(world.session, cleo, "holy", world.raid(pid)) is True
    assert (world.char("Cleo").spec, world.char("Cleo").role, world.raid(pid).signups[0].role) == ("holy", "heal", "heal")
    fields, _ = _fields(world, pid)
    assert fields == {"💚 Soigneurs (1)": "`01` Cleo Test · Prêtre Sacré"}
    # Une spé d'une autre classe est refusée, et vider la spé ne touche pas au rôle.
    assert services.set_spec(world.session, world.char("Cleo"), "frost") is False
    assert services.set_spec(world.session, world.char("Cleo"), "") is True
    assert (world.char("Cleo").spec, world.char("Cleo").role) == (None, "heal")


def test_the_site_form_sets_the_spec_and_respects_a_role_chosen_at_the_same_time(world):
    bob = world.char("Bob")  # guerrier, DPS mêlée
    world.players["Bob"].post(f"/personnages/{bob.id}/modifier", {"role": "melee", "spec": "protection"})
    assert (world.char("Bob").spec, world.char("Bob").role) == ("protection", "tank")
    world.players["Bob"].post(f"/personnages/{bob.id}/modifier", {"role": "melee", "spec": "protection"})
    assert world.char("Bob").role == "melee"  # il a changé le rôle lui-même : la spé ne le lui reprend pas
    world.players["Bob"].post(f"/personnages/{bob.id}/modifier", {"role": "heal", "spec": "arms"})
    assert (world.char("Bob").spec, world.char("Bob").role) == ("arms", "heal")  # rôle et spé changés ensemble : son rôle gagne
    world.players["Alice"].post(f"/personnages/{bob.id}/modifier", {"role": "tank", "spec": "fury"})
    assert (world.char("Bob").spec, world.char("Bob").role) == ("arms", "heal")  # le personnage d'un autre ne se modifie pas


def test_every_spec_names_a_known_role_and_has_an_icon():
    from app.models import CLASSES, ROLES
    assert set(SPECS) == set(CLASSES) == set(badges.CLASS_ICONS)
    for cls, specs in SPECS.items():
        for key, (label, role) in specs.items():
            assert label and role in ROLES and (cls, key) in badges.SPEC_ICONS, (cls, key)
    assert len(badges.emoji_names()) == len(badges.CLASS_ICONS) + len(badges.SPEC_ICONS)


# ---------- Icônes ----------

class _Answer:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body or {}

    def json(self):
        return self._body


def test_icons_are_uploaded_once_then_used_in_front_of_each_name(world, monkeypatch):
    calls = []
    existing = {"items": [{"name": "srp_c_mage", "id": "900"}]}
    monkeypatch.setattr(badges, "official", lambda icon: None if icon == "classicon_druid" else f"data:image/jpeg;base64,{icon}")

    def api(method, path, payload=None):
        calls.append((method, path, payload))
        if method == "GET":
            return _Answer(200, existing)
        return _Answer(200, {"id": str(1000 + len(calls))})

    monkeypatch.setattr(discord_bot, "api", api)
    count = discord_bot.sync_icons()
    posted = {p["name"]: p["image"] for m, _, p in calls if m == "POST"}
    assert count == len(badges.emoji_names()) and "srp_c_mage" not in posted  # déjà là : pas renvoyé
    assert posted["srp_s_priest_holy"] == "data:image/jpeg;base64,spell_holy_guardianspirit"
    assert posted["srp_c_druid"].startswith("data:image/png;base64,")  # serveur d'images muet : pastille de repli
    assert all(path.endswith("/emojis") for _, path, _ in calls)

    world.add_player("Dan", "rogue")
    world.add_player("Fay", "warrior")
    pid = world.new_raid(W1)
    for name in ("Alice", "Cleo", "Dan", "Fay"):
        world.reserve(pid, name, [1])
    services.set_spec(world.session, world.char("Cleo"), "holy", world.raid(pid))
    services.set_spec(world.session, world.char("Fay"), "fury", world.raid(pid))
    _set(world, pid, "Dan", status="bench")
    fields, embed = _fields(world, pid)
    icons = discord_bot._icons
    assert fields == {
        # Soigneurs (et tanks) : l'icône de la classe, puis celle de la spé ; plus de nom de classe en texte.
        "💚 Soigneurs (1)": f"{icons['srp_c_priest']} {icons['srp_s_priest_holy']} `02` Cleo Test",
        # Colonne de classe : la classe est dans le titre ; seule la spé, si elle est connue, précède le nom.
        f"{icons['srp_c_warrior']} Guerrier (1)": f"{icons['srp_s_warrior_fury']} `03` Fay Test",
        "<:srp_c_mage:900> Mage (1)": "`01` Alice Test",
        "🪑 Remplaçants (1)": f"{icons['srp_c_rogue']} Dan Test ⚔️",
    }
    assert f"{icons['srp_c_warrior']} **1** · {icons['srp_c_priest']} **1** · <:srp_c_mage:900> **1**" in embed["description"]


# ---------- Limites de Discord ----------

def _embed(fields, note=""):
    description = "Raid" + (chr(10) + note if note else "")
    return {"title": "Raid", "description": description, "footer": {"text": "pied"}, "fields": fields}


def test_an_oversized_embed_loses_the_side_lists_first_never_the_roster():
    roster = [{"name": f"Classe {i} (5)", "value": "x" * 500, "inline": True} for i in range(8)]  # 4 000 caractères
    absents = {"name": "Absents (90)", "value": "a, " * 400, "inline": False}
    left_out = {"name": "Non pris (90)", "value": "n, " * 400, "inline": False}
    note = "note " * 120
    embed = _embed([dict(f) for f in roster] + [absents, left_out], note)
    assert discord_bot._size(embed) > 6000
    discord_bot._fit(embed, note)
    assert discord_bot._size(embed) <= discord_bot.EMBED_BUDGET
    assert embed["fields"][:8] == roster and note in embed["description"]  # roster et note intacts
    assert embed["fields"][9]["value"].endswith("…")                         # les non pris abrégés d'abord
    # Plus serré encore : les absents puis la note y passent, le roster jamais.
    big = [{"name": f"Classe {i} (9)", "value": "x" * 640, "inline": True} for i in range(8)]
    embed = _embed([dict(f) for f in big] + [dict(absents), dict(left_out)], note)
    discord_bot._fit(embed, note)
    assert discord_bot._size(embed) <= discord_bot.EMBED_BUDGET
    assert embed["fields"][:8] == big and note not in embed["description"]


def test_blank_cells_go_first_when_discord_s_25_fields_would_be_exceeded():
    fields = []
    for i in range(10):
        fields += [{"name": f"Classe {i} (1)", "value": "x", "inline": True}, dict(discord_bot.BLANK), dict(discord_bot.BLANK)]
    embed = _embed(fields)
    discord_bot._fit(embed, "")
    assert len(embed["fields"]) == 10 and discord_bot.BLANK not in embed["fields"]


def test_the_fallback_disc_is_a_valid_png():
    import base64
    import zlib
    raw = base64.b64decode(badges.disc("druid").split(",")[1])
    assert raw[:8] == bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10]) and raw[12:16] == b"IHDR"
    data = zlib.decompress(raw[raw.index(b"IDAT") + 4:raw.index(b"IEND") - 8])
    assert len(data) == 64 * (64 * 4 + 1)
    centre = data[32 * 257 + 1 + 32 * 4:32 * 257 + 1 + 32 * 4 + 4]
    assert centre == bytes((0xFF, 0x7D, 0x0A, 255)) and data[1:5][3] == 0  # orange druide au centre, coin transparent


def test_a_refused_update_is_retried_and_a_burst_of_changes_makes_one_update(world, monkeypatch):
    """Discord freine les modifications trop rapprochées (429) : l'annonce restait alors sur l'ancien roster."""
    from app.config import get_settings
    s = get_settings()
    for name, value in (("discord_bot_token", "jeton"), ("discord_public_key", "ab"), ("discord_client_id", "77"),
                        ("discord_channel_id", "55")):
        monkeypatch.setattr(s, name, value)
    monkeypatch.setattr(discord_bot, "RETRY_PAUSES", (0, 0, 0))
    monkeypatch.setattr(discord_bot, "_icons", {})
    waiting = []
    monkeypatch.setattr(discord_bot, "later", lambda function, *args: waiting.append((function, args)))
    answers, calls = [], []

    def api(method, path, payload=None):
        calls.append(method)
        return answers.pop(0) if answers else _Answer(200, {"id": "900"})

    monkeypatch.setattr(discord_bot, "api", api)
    pid = world.new_raid(W1)
    raid = world.raid(pid)
    raid.discord_channel_id, raid.discord_message_id = "55", "900"
    world.session.commit()
    waiting.clear()
    discord_bot._queued.clear()
    for _ in range(5):  # cinq changements coup sur coup : une seule mise à jour en attente
        discord_bot.publish_soon(raid.id)
    assert len(waiting) == 1
    answers[:] = [_Answer(429, {"retry_after": 0}), None, _Answer(502)]
    function, args = waiting.pop()
    function(*args)
    assert calls == ["PATCH"] * 4  # freiné, réseau coupé, panne : le quatrième essai passe
    discord_bot.publish_soon(raid.id)  # la suivante repart
    assert len(waiting) == 1


# ---------- Le salon se range tout seul ----------

def test_past_announcements_leave_the_channel_the_next_day(world, monkeypatch):
    from datetime import timedelta

    from app.config import get_settings
    from app.deps import now_local
    settings = get_settings()
    monkeypatch.setattr(settings, "discord_bot_token", "x")
    monkeypatch.setattr(settings, "discord_public_key", "00" * 32)
    monkeypatch.setattr(settings, "discord_channel_id", "55")
    monkeypatch.setattr(settings, "discord_client_id", "1")
    monkeypatch.setattr(discord_bot, "later", lambda function, *args: function(*args))
    calls, answers = [], {}

    def api(method, path, payload=None):
        calls.append((method, path))
        return _Answer(answers.get(method, 200), {"id": str(700 + len(calls))})

    monkeypatch.setattr(discord_bot, "api", api)
    monkeypatch.setattr(discord_bot, "api_retry", api)
    assert discord_bot.can_announce()
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.admin.post(f"/raids/{pid}/roster/boucler", {"rest": "confirmed"})
    raid = world.raid(pid)
    announce, (note,) = raid.discord_message_id, [m.message_id for m in raid.messages if m.tidy]
    assert announce and note

    assert discord_bot.tidy() == 0  # raid à venir : rien ne bouge
    raid.starts_at = now_local() - timedelta(hours=23)
    world.session.commit()
    assert discord_bot.tidy() == 0  # pas encore le lendemain
    raid.starts_at = now_local() - timedelta(hours=25)
    world.session.commit()
    calls.clear()
    answers["DELETE"] = 403  # Discord refuse : on garde la trace pour réessayer
    assert discord_bot.tidy() == 0 and world.raid(pid).discord_message_id == announce
    answers["DELETE"] = 404  # déjà retiré à la main : c'est réglé
    calls.clear()
    assert discord_bot.tidy() == 1
    assert sorted(calls) == sorted([("DELETE", f"/channels/55/messages/{announce}"), ("DELETE", f"/channels/55/messages/{note}")])
    raid = world.raid(pid)
    assert raid.discord_message_id is None and raid.discord_notes is None and raid.messages == []

    calls.clear()
    world.players["Bob"].post(f"/raids/{pid}/inscription", {"character_id": world.char("Bob").id, "status": "declined"})
    world.admin.post(f"/raids/{pid}/statut", {"status": "done"})
    assert calls == [("POST", "/channels/55/messages")]  # le bilan du raid, qui reste dans le salon
    calls.clear()
    discord_bot.publish(raid.id)
    assert discord_bot.tidy() == 0 and calls == []  # une annonce retirée ne revient pas
    monkeypatch.setattr(settings, "announcement_keep_hours", 0)
    discord_bot.publish(raid.id)
    assert [m for m, _ in calls] == ["POST"]  # réglage à 0 : les annonces restent
