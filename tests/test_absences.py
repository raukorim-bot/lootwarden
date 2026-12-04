"""Absences annoncées sur une période, et proposition automatique de roster."""

from datetime import timedelta

from sqlalchemy import select

from app import services
from app.deps import now_local
from app.models import Absence, Signup

SOON = (now_local() + timedelta(days=7)).replace(hour=21, minute=0, second=0, microsecond=0)
LATER = SOON + timedelta(days=7)


def _iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M")


def _day(moment, shift=0):
    return (moment + timedelta(days=shift)).date().isoformat()


def _status(world, pid, name):
    raid = world.raid(pid)
    entry = next((s for s in raid.signups if s.character_id == world.char(name).id), None)
    return entry.status if entry else None


def test_declaring_an_absence_marks_the_player_absent_of_raids_in_the_period(world):
    inside, outside = world.new_raid(_iso(SOON)), world.new_raid(_iso(LATER))
    world.reserve(inside, "Alice", [1])
    world.reserve(outside, "Alice", [1])
    world.players["Alice"].post("/absences", {"starts_on": _day(SOON, -1), "ends_on": _day(SOON, 1), "note": "Déménagement"})
    assert (_status(world, inside, "Alice"), _status(world, outside, "Alice")) == ("declined", "signed")
    page = world.admin.get("/absences").text
    assert "Alice" in page and "Déménagement" in page
    assert "Déménagement" not in world.players["Bob"].get("/absences").text


def test_announced_absence_shows_on_a_raid_created_later_and_is_not_duplicated_into_it(world):
    first = world.new_raid(_iso(SOON))
    world.reserve(first, "Alice", [1])
    world.reserve(first, "Bob", [1])
    world.players["Alice"].post("/absences", {"starts_on": _day(LATER), "ends_on": ""})
    world.admin.post(f"/raids/{first}/dupliquer", {"days": "7", "copy_roster": "1"})
    world.session.expire_all()
    copy = world.session.scalars(select(world.m.Raid).order_by(world.m.Raid.id.desc())).first()
    names = {s.character.name for s in copy.signups}
    assert names == {"Bob Test"}
    assert "Absences annoncées : Alice" in world.admin.get(f"/raids/{copy.public_id}").text
    assert "Absences annoncées" not in world.admin.get(f"/raids/{first}").text
    # Elle vient finalement : inscrite, elle n'est plus listée parmi les absences annoncées.
    world.reserve(copy.public_id, "Alice", [1])
    assert "Absences annoncées" not in world.admin.get(f"/raids/{copy.public_id}").text


def test_absence_dates_are_checked_and_only_the_owner_or_an_officer_removes_it(world):
    alice = world.players["Alice"]
    alice.post("/absences", {"starts_on": _day(LATER), "ends_on": _day(SOON)})
    alice.post("/absences", {"starts_on": "2020-01-01", "ends_on": "2020-01-05"})
    alice.post("/absences", {"starts_on": "n'importe quoi"})
    assert world.session.scalars(select(Absence)).all() == []
    alice.post("/absences", {"starts_on": _day(SOON)})
    absence = world.session.scalar(select(Absence))
    assert absence.ends_on == absence.starts_on
    world.players["Bob"].post(f"/absences/{absence.id}/supprimer", {})
    world.session.expire_all()
    assert world.session.scalar(select(Absence)) is not None
    world.admin.post(f"/absences/{absence.id}/supprimer", {})
    world.session.expire_all()
    assert world.session.scalar(select(Absence)) is None


def test_a_player_cannot_declare_an_absence_for_someone_else_but_an_officer_can(world):
    bob_user = world.char("Bob").user_id
    world.players["Alice"].post("/absences", {"starts_on": _day(SOON), "user_id": bob_user})
    assert world.session.scalars(select(Absence)).all() == []
    world.admin.post("/absences", {"starts_on": _day(SOON), "user_id": bob_user})
    world.session.expire_all()
    assert world.session.scalar(select(Absence)).user_id == bob_user


def _set_role(world, pid, name, role):
    entry = world.session.scalar(select(Signup).where(Signup.character_id == world.char(name).id).order_by(Signup.id.desc()))
    world.admin.post(f"/raids/{pid}/roster", {f"role_{entry.id}": role})
    return entry.id


def test_roster_proposal_respects_roles_and_puts_the_often_left_out_first(world):
    for extra in ("Dan", "Eve"):
        world.add_player(extra, "rogue")
    # Un premier raid où Bob n'est pas pris : il passe devant la fois suivante.
    first = world.new_raid("2026-01-07T21:00")
    for name in ("Alice", "Bob", "Cleo", "Dan", "Eve"):
        world.reserve(first, name, [1])
    bob = world.session.scalar(select(Signup).where(Signup.character_id == world.char("Bob").id))
    world.admin.post(f"/raids/{first}/roster", {f"status_{bob.id}": "out"})
    world.finish(first)
    # Un second où c'est Dan qui n'est pas pris, et où Eve est absente : Dan (non pris la dernière fois) passe
    # devant Bob (non pris une fois, plus anciennement), qui passe devant Eve (jamais écartée, inscrite avant lui).
    second = world.new_raid("2026-01-14T21:00")
    for name in ("Alice", "Bob", "Cleo", "Dan", "Eve"):
        world.reserve(second, name, [1])
    dan = world.session.scalar(select(Signup).where(Signup.character_id == world.char("Dan").id).order_by(Signup.id.desc()))
    world.admin.post(f"/raids/{second}/roster", {f"status_{dan.id}": "out"})
    world.finish(second, absent=["Eve"])

    pid = world.new_raid(_iso(SOON))
    for name in ("Alice", "Cleo", "Eve", "Bob", "Dan"):  # Bob et Dan s'inscrivent les derniers
        world.reserve(pid, name, [1])
    ids = {name: _set_role(world, pid, name, role) for name, role in
           (("Alice", "tank"), ("Cleo", "heal"), ("Dan", "melee"), ("Eve", "melee"), ("Bob", "melee"))}
    raid = world.raid(pid)
    raid.instance.size = 3  # une place de tank, une de soigneur, une de DPS
    world.session.commit()
    proposal = services.propose_roster(world.session, world.raid(pid), tanks=1, heals=1, bench=1)
    assert proposal == {ids["Alice"]: "confirmed", ids["Cleo"]: "confirmed", ids["Dan"]: "confirmed",
                        ids["Bob"]: "bench", ids["Eve"]: "out"}

    # La page montre la proposition sans rien écrire, et seulement à un officier.
    page = world.admin.get(f"/raids/{pid}?proposer=1&tanks=1&heals=1&rempl=1").text
    assert "Proposition, rien n'est enregistré" in page and page.count('class="proposed"') == 5
    assert {s.status for s in world.raid(pid).signups} == {"signed"}
    assert "Proposition, rien" not in world.players["Bob"].get(f"/raids/{pid}?proposer=1").text


def test_roster_proposal_keeps_what_an_officer_already_decided(world):
    pid = world.new_raid(_iso(SOON))
    for name in ("Alice", "Bob", "Cleo"):
        world.reserve(pid, name, [1])
    alice = world.session.scalar(select(Signup).where(Signup.character_id == world.char("Alice").id))
    world.admin.post(f"/raids/{pid}/roster", {f"status_{alice.id}": "confirmed"})
    raid = world.raid(pid)
    raid.instance.size = 2
    world.session.commit()
    proposal = services.propose_roster(world.session, world.raid(pid), tanks=0, heals=0, bench=0)
    assert alice.id not in proposal
    assert sorted(proposal.values()) == ["confirmed", "out"]
