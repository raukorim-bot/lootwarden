"""L'annonce du bot : un tableau des inscrits lisible d'un coup d'œil, à la façon de Raid-Helper."""

from sqlalchemy import select

from app import discord_bot
from app.models import Signup

W1 = "2026-12-09T21:00"


def _set(world, pid, name, **values):
    entry = world.session.scalar(select(Signup).where(Signup.character_id == world.char(name).id).order_by(Signup.id.desc()))
    world.admin.post(f"/raids/{pid}/roster", {f"{key}_{entry.id}": value for key, value in values.items()})


def test_table_numbers_players_in_signup_order_and_sorts_them_by_role(world):
    world.add_player("Dan", "rogue")
    pid = world.new_raid(W1)
    for name in ("Cleo", "Alice", "Bob", "Dan"):  # ordre d'inscription
        world.reserve(pid, name, [1] if name != "Bob" else [])
    _set(world, pid, "Cleo", role="heal", status="confirmed")
    _set(world, pid, "Bob", role="tank")
    _set(world, pid, "Dan", status="bench")
    embed = discord_bot.announcement(world.raid(pid))["embeds"][0]
    fields = {f["name"]: f["value"] for f in embed["fields"]}
    assert fields == {
        "🛡️ Tank (1)": "`03` Bob Test · Guerrier ·",        # « · » : pas encore de réserve
        "💚 Soigneur (1)": "`01` Cleo Test · Prêtre ✅",      # ✅ : pris par un officier
        "⚔️ DPS mêlée (1)": "`02` Alice Test · Mage",
        "🪑 Remplaçants (1)": "Dan Test (DPS mêlée)",
    }
    assert "👥 **3/40** · 🛡️ 1 · 💚 1 · ⚔️ 1 · 🏹 0" in embed["description"]
    summary = embed["description"].split(chr(10))[-1]
    assert sorted(summary.split(" · ")) == ["Guerrier 1", "Mage 1", "Prêtre 1"]
    assert "3 inscrit(s)" not in embed["footer"]["text"] and "4 inscrit(s)" in embed["footer"]["text"]


def test_a_long_role_list_spills_into_a_second_field_instead_of_being_cut(world):
    pid = world.new_raid(W1)
    for i in range(45):
        world.add_player(f"Joueur{i:02d}xxxxxxxxxxxxxxxx", "mage")
        world.reserve(pid, f"Joueur{i:02d}xxxxxxxxxxxxxxxx", [])
    fields = discord_bot.announcement(world.raid(pid))["embeds"][0]["fields"]
    assert [f["name"] for f in fields] == ["⚔️ DPS mêlée (45)", "⚔️ DPS mêlée (suite)"]
    assert all(len(f["value"]) <= 1024 for f in fields)
    assert sum(f["value"].count(chr(10)) + 1 for f in fields) == 45
    assert fields[1]["value"].endswith("`45` Joueur44xxxxxxxxxxxxxxxx Test · Mage ·")
