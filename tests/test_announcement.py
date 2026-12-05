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
    return {f["name"]: f["value"] for f in embed["fields"]}, embed


def test_table_groups_tanks_then_classes_and_numbers_players_in_signup_order(world):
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
        "🛡️ Tanks (1)": "`03` Bob Test · Guerrier ❌",         # ❌ : pas encore de réserve
        "Prêtre (1)": "`01` Cleo Test · Prêtre ✅ 👍",          # ✅ : réserves posées ; 👍 : pris par un officier
        "Mage (2)": "`02` Alice Test · Mage ✅" + chr(10) + "`04` Eve Test · Mage ❌",
        "🪑 Remplaçants (1)": "Dan Test (DPS mêlée)",
    }
    assert list(fields)[0] == "🛡️ Tanks (1)"
    assert "👥 **4/40**" in embed["description"]
    assert "🛡️ Tank **1** · 💚 Soigneur **1** · ⚔️ DPS mêlée **2** · 🏹 DPS distance **0**" in embed["description"]
    assert "5 inscrit(s)" in embed["footer"]["text"]


def test_a_long_list_spills_into_a_second_field_instead_of_being_cut(world):
    pid = world.new_raid(W1)
    for i in range(45):
        world.add_player(f"Joueur{i:02d}xxxxxxxxxxxxxxxx", "mage")
        world.reserve(pid, f"Joueur{i:02d}xxxxxxxxxxxxxxxx", [])
    fields = discord_bot.announcement(world.raid(pid))["embeds"][0]["fields"]
    assert [f["name"] for f in fields] == ["Mage (45)", "Mage (suite)"]
    assert all(len(f["value"]) <= 1024 for f in fields)
    assert sum(f["value"].count(chr(10)) + 1 for f in fields) == 45
    assert fields[1]["value"].endswith("`45` Joueur44xxxxxxxxxxxxxxxx Test · Mage ❌")


# ---------- Spécialisations ----------

def test_a_spec_shows_in_the_table_and_sets_the_role(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Cleo", [1])  # prêtresse, inscrite en DPS mêlée par défaut
    cleo = world.char("Cleo")
    assert services.set_spec(world.session, cleo, "holy", world.raid(pid)) is True
    assert (world.char("Cleo").spec, world.char("Cleo").role, world.raid(pid).signups[0].role) == ("holy", "heal", "heal")
    fields, _ = _fields(world, pid)
    assert fields == {"Prêtre (1)": "`01` Cleo Test · Prêtre Sacré ✅"}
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

    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Cleo", [1])
    services.set_spec(world.session, world.char("Cleo"), "holy", world.raid(pid))
    fields, _ = _fields(world, pid)
    holy = discord_bot._icons["srp_s_priest_holy"]
    assert fields == {
        f"{discord_bot._icons['srp_c_priest']} Prêtre (1)": f"{holy} `02` Cleo Test ✅",
        "<:srp_c_mage:900> Mage (1)": "<:srp_c_mage:900> `01` Alice Test ✅",  # sans spé : l'icône de la classe
    }


def test_the_fallback_disc_is_a_valid_png():
    import base64
    import zlib
    raw = base64.b64decode(badges.disc("druid").split(",")[1])
    assert raw[:8] == bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10]) and raw[12:16] == b"IHDR"
    data = zlib.decompress(raw[raw.index(b"IDAT") + 4:raw.index(b"IEND") - 8])
    assert len(data) == 64 * (64 * 4 + 1)
    centre = data[32 * 257 + 1 + 32 * 4:32 * 257 + 1 + 32 * 4 + 4]
    assert centre == bytes((0xFF, 0x7D, 0x0A, 255)) and data[1:5][3] == 0  # orange druide au centre, coin transparent
