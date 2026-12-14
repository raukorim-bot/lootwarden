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


def test_past_raids_are_counted_per_player_to_keep_the_roster_fair(world):
    from app import services
    first = world.new_raid(W1)
    for name in ("Alice", "Bob", "Cleo"):
        world.reserve(first, name, [1])
    _classify(world, first, Bob="out", Cleo="bench")
    world.admin.post(f"/raids/{first}/roster/boucler", {})
    world.finish(first, bench=["Cleo"])
    second = world.new_raid(W2)
    for name in ("Alice", "Bob"):
        world.reserve(second, name, [1])
    world.finish(second, absent=["Alice"])

    world.session.expire_all()
    fair = services.participation(world.session)
    alice, bob, cleo = (fair[world.char(n).user_id] for n in ("Alice", "Bob", "Cleo"))
    assert (alice["taken"], alice["bench"], alice["out"]) == (1, 0, 0)  # absente au second : pas comptée
    assert (bob["taken"], bob["out"], bob["last"], bob["total"]) == (1, 1, "taken", 2)
    assert (cleo["taken"], cleo["bench"], cleo["out"]) == (0, 1, 0)

    third = world.new_raid("2026-01-21T21:00")
    world.reserve(third, "Bob", [1])
    page = world.admin.get(f"/raids/{third}").text
    assert "1 pris · <b class=\"\">1 non pris</b>" in page
    assert "Bob Test <span class=\"muted\">(1 fois non pris sur 2)" in page
    assert "Raids passés" not in world.players["Bob"].get(f"/raids/{third}").text
    assert "1 non pris" in world.admin.get("/membres").text


def test_a_player_taken_with_one_character_is_not_counted_as_left_out(world):
    from app import services
    from app.models import Character
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [1])
    bob = world.char("Bob")
    alt = Character(user_id=bob.user_id, name="Bob Reroll", name_key="bob reroll", wow_class="mage", role="ranged")
    world.session.add(alt)
    world.session.flush()
    world.session.add(Signup(raid_id=world.raid(pid).id, character_id=alt.id, role="ranged", status="out"))
    world.session.commit()
    world.finish(pid)
    world.session.expire_all()
    row = services.participation(world.session)[bob.user_id]
    assert (row["taken"], row["out"], row["total"]) == (1, 0, 1)


def test_officer_decides_only_for_players_who_come_and_forces_an_answer_explicitly(world):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [1])
    world.players["Bob"].post(f"/raids/{pid}/inscription", {"character_id": world.char("Bob").id, "status": "declined"})
    alice, bob = (next(s for s in world.raid(pid).signups if s.character.name.startswith(n)) for n in ("Alice", "Bob"))
    page = world.admin.get(f"/raids/{pid}").text
    assert f'name="decision_{bob.id}" data-decision disabled' in page
    assert f'name="decision_{alice.id}" data-decision  aria' in page
    # Une décision sur un absent est ignorée ; sa réponse ne bouge pas sans « Forcer ».
    world.admin.post(f"/raids/{pid}/roster", {f"decision_{alice.id}": "confirmed", f"decision_{bob.id}": "confirmed",
                                              f"answer_{bob.id}": "present"})
    world.session.expire_all()
    assert (alice.status, bob.status) == ("confirmed", "declined")
    # Forcée : l'absent vient, et peut être classé dans la foulée ; un pris forcé en « Peut-être » perd sa place.
    world.admin.post(f"/raids/{pid}/roster", {
        f"force_{bob.id}": "1", f"answer_{bob.id}": "present", f"decision_{bob.id}": "bench",
        f"force_{alice.id}": "1", f"answer_{alice.id}": "tentative", f"decision_{alice.id}": "confirmed"})
    world.session.expire_all()
    assert (alice.status, bob.status) == ("tentative", "bench")


def test_composing_groups_by_role_counts_live_and_tells_changes_made_after_the_lock(world, monkeypatch):
    from app import discord_bot
    told = []
    monkeypatch.setattr(discord_bot, "ready", lambda: True)
    monkeypatch.setattr(discord_bot, "later", lambda function, *args: function(*args))
    monkeypatch.setattr(discord_bot, "publish", lambda raid_id: None)
    monkeypatch.setattr(discord_bot, "dm", lambda discord_id, text, links=None: told.append(text) or True)
    from sqlalchemy import select

    from app.models import User
    for n, account in enumerate(world.session.scalars(select(User)), 1000):
        account.discord_id = str(n)  # un vrai compte Discord : le bot peut lui écrire
    world.session.commit()
    pid = world.new_raid(W1)
    for name in ("Alice", "Bob", "Cleo"):
        world.reserve(pid, name, [1])
    world.players["Bob"].post(f"/raids/{pid}/inscription", {"character_id": world.char("Bob").id, "status": "declined"})
    page = world.admin.get(f"/raids/{pid}").text
    table = page[page.index('<table class="compose">'):page.index("</table>", page.index('<table class="compose">'))]
    # Un groupe par rôle tenu, les absents à part et en dernier ; le compteur et les actions en lot sont là.
    assert table.index('class="group gone"') > table.index("Alice Test") and table.count('class="group') >= 2
    assert "data-roster-tally" in page and 'data-bulk="confirmed"' in page and "Composer le roster" in page
    assert "le bot écrit en privé à chaque joueur" in page  # la confirmation avant de boucler dit ce qui part
    world.admin.post(f"/raids/{pid}/roster/boucler", {"rest": "confirmed"})
    assert len(told) == 2 and "Prévenir ces joueurs" not in world.admin.get(f"/raids/{pid}").text
    # Reclassé après le bouclage : rien ne part tout seul, l'officier le voit et prévient d'un clic.
    cleo = next(s for s in world.raid(pid).signups if s.character.name.startswith("Cleo"))
    world.admin.post(f"/raids/{pid}/roster", {f"decision_{cleo.id}": "bench"})
    page = world.admin.get(f"/raids/{pid}").text
    assert len(told) == 2 and "Prévenir ces joueurs" in page and "Cleo Test (Remplaçant)" in page
    world.admin.post(f"/raids/{pid}/roster/prevenir", {})
    assert len(told) == 3 and "Tu es remplaçant" in told[2]
    assert "Prévenir ces joueurs" not in world.admin.get(f"/raids/{pid}").text


def test_officers_are_told_when_discord_refuses_the_announcement(world, monkeypatch):
    from app import discord_bot
    monkeypatch.setattr(discord_bot, "trouble", {})
    pid = world.new_raid(W1)
    assert "plus accès au salon" not in world.admin.get(f"/raids/{pid}").text
    discord_bot._note_trouble(type("R", (), {"status_code": 403})())
    assert "plus accès au salon" in world.admin.get(f"/raids/{pid}").text
    assert "plus accès au salon" in world.admin.get("/admin").text
    assert "plus accès au salon" not in world.players["Alice"].get(f"/raids/{pid}").text  # l'affaire des officiers
    discord_bot._note_trouble(type("R", (), {"status_code": 200})())
    assert "plus accès au salon" not in world.admin.get("/admin").text
