"""Roster bouclé : pris, remplaçants, non pris ; plus d'inscription libre ensuite."""

from sqlalchemy import select

from app import notify
from app.models import Signup

W1, W2 = "2026-01-07T21:00", "2026-01-14T21:00"


def _entry(world, name):
    world.session.expire_all()
    return world.session.scalar(select(Signup).where(Signup.character_id == world.char(name).id).order_by(Signup.id.desc()))


def _classify(world, pid, **statuses):
    form = {}
    for name, status in statuses.items():
        entry = _entry(world, name)
        form[f"status_{entry.id}"] = status
    world.admin.post(f"/raids/{pid}/roster", form)


def test_locking_the_roster_sorts_everyone_and_closes_signups(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [1])
    _classify(world, pid, Bob="out")
    world.admin.post(f"/raids/{pid}/roster/boucler", {"rest": "confirmed"})
    assert world.raid(pid).roster_at is not None
    assert (_entry(world, "Alice").status, _entry(world, "Bob").status) == ("confirmed", "out")

    cleo = world.char("Cleo")
    r = world.players["Cleo"].post(f"/raids/{pid}/inscription", {"character_id": cleo.id, "status": "signed"})
    assert _entry(world, "Cleo") is None
    assert "roster de ce raid est bouclé" in world.players["Cleo"].get(f"/raids/{pid}").text or "bouclé" in r.text

    # Un non pris ne se remet pas « inscrit » lui-même, mais peut encore se déclarer absent.
    bob = world.char("Bob")
    world.players["Bob"].post(f"/raids/{pid}/inscription", {"character_id": bob.id, "status": "signed"})
    assert _entry(world, "Bob").status == "out"

    # Un officier, lui, ajoute encore qui il veut.
    world.admin.post(f"/raids/{pid}/inscription", {"character_id": cleo.id, "status": "signed"})
    assert _entry(world, "Cleo") is not None

    world.admin.post(f"/raids/{pid}/roster/rouvrir", {})
    assert world.raid(pid).roster_at is None
    assert _entry(world, "Bob").status == "out"


def test_the_undecided_take_the_status_the_officer_picks(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [1])
    _classify(world, pid, Alice="confirmed")
    world.admin.post(f"/raids/{pid}/roster/boucler", {"rest": "bench"})
    assert (_entry(world, "Alice").status, _entry(world, "Bob").status) == ("confirmed", "bench")


def test_a_player_cannot_lock_the_roster(world):
    pid = world.new_raid(W1)
    world.players["Alice"].post(f"/raids/{pid}/roster/boucler", {"rest": "out"})
    assert world.raid(pid).roster_at is None


def test_left_out_player_keeps_the_bonus_as_it_was(world):
    world.set_rules(absences_tolerated=0)  # une absence remettrait le bonus à zéro : un non pris n'est pas un absent
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1])
    world.reserve(first, "Bob", [1])
    world.finish(first)
    second = world.new_raid(W2)
    world.reserve(second, "Alice", [1])
    world.reserve(second, "Bob", [1])
    _classify(world, second, Bob="out")
    world.admin.post(f"/raids/{second}/roster/boucler", {})
    world.finish(second)
    third = world.new_raid("2026-01-21T21:00")
    world.reserve(third, "Alice", [1])
    world.reserve(third, "Bob", [1])
    assert world.bonuses(third)["Alice"][1] == 10
    assert world.bonuses(third)["Bob"][1] == 5


def test_left_out_players_are_out_of_the_gargul_export_and_listed_apart(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [1])
    _classify(world, pid, Bob="out")
    world.admin.post(f"/raids/{pid}/roster/boucler", {})
    page = world.admin.get(f"/raids/{pid}").text
    assert "Non pris : " in page and "Roster bouclé" in page
    export = world.admin.get(f"/raids/{pid}/gargul").text
    assert "Alice Test" in export and "Bob Test" not in export


def test_roster_announcement_names_the_three_groups(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [1])
    world.reserve(pid, "Cleo", [3])
    _classify(world, pid, Bob="bench", Cleo="out")
    world.admin.post(f"/raids/{pid}/roster/boucler", {})
    text = notify.roster_locked(world.raid(pid))["content"]
    assert "✅ Pris (1) : " in text and "🪑 Remplaçants (1) : " in text and "Non pris (1) : " in text
