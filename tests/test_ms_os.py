"""Butin en MS > OS +1 : pas de réserve, un compteur +1 par raid, et le suivi qui continue."""

from app import discord_bot, insights, notify, services

W1, W2, W3 = "2026-01-07T21:00", "2026-01-14T21:00", "2026-01-21T21:00"


def _award(world, pid, name, item, kind):
    return world.admin.post(f"/raids/{pid}/attribuer", {"item_id": item, "character_id": world.char(name).id, "kind": kind})


def test_no_reserve_can_be_placed_and_nobody_is_late(world):
    world.set_rules(loot_mode="ms_os")
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    raid = world.raid(pid)
    assert [s.character.name for s in raid.signups] == ["Alice Test"] and raid.reserves == []
    state = services.player_state(world.session, raid, world.session.get(world.m.User, world.char("Alice").user_id))
    assert (state["step"], state["allowed"]) == ("ready", 0)
    assert notify._missing(raid) == []
    page = world.players["Alice"].get(f"/raids/{pid}").text
    assert "Butin en MS &gt; OS +1" in page and "data-picker" not in page and "data-pick=" not in page
    message = discord_bot.announcement(raid)
    labels = [b["label"] for row in message["components"] for b in row["components"]]
    assert labels == ["S'inscrire", "Peut-être", "Absent", "Ouvrir sur le site"]  # ni « Réserver » ni « Mes réserves »


def test_plus_one_counts_main_spec_only_and_orders_the_live_page(world):
    world.set_rules(loot_mode="ms_os")
    pid = world.new_raid(W1)
    for name in ("Alice", "Bob", "Cleo"):
        world.reserve(pid, name, [])
    _award(world, pid, "Bob", 1, "ms")
    _award(world, pid, "Cleo", 3, "os")
    assert _award(world, pid, "Alice", 4, "sr").status_code == 200  # refusé : pas de réserve dans ce raid
    raid = world.raid(pid)
    assert sorted((a.character.name, a.kind) for a in raid.awards) == [("Bob Test", "ms"), ("Cleo Test", "os")]
    assert dict(services.plus_ones(raid)) == {world.char("Bob").id: 1}

    page = world.admin.get(f"/raids/{pid}/direct?objet=4").text
    rows = page.split("<tbody>")[1].split("</tbody>")[0]
    assert rows.index("Alice Test") < rows.index("Cleo Test") < rows.index("Bob Test")  # Bob, déjà servi, passe après
    assert rows.count('class="first-pick"') == 2 and 'value="ms"' in rows and 'value="os"' in rows
    # Un objet de classe ne liste que ceux qui peuvent le porter (l'objet 2 est réservé aux mages).
    mages = world.admin.get(f"/raids/{pid}/direct?objet=2").text.split("<tbody>")[1].split("</tbody>")[0]
    assert "Alice Test" in mages and "Bob Test" not in mages
    tag = '<span class="tag gold" title="Objet(s) reçu(s) en spé principale ce soir">+1</span>'
    assert tag in world.players["Alice"].get(f"/raids/{pid}").text


def test_ms_os_raids_leave_the_sr_bonuses_untouched(world):
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1])
    world.finish(first)
    world.set_rules(loot_mode="ms_os")
    second = world.new_raid(W2)
    world.reserve(second, "Alice", [])
    world.finish(second)
    world.set_rules(loot_mode="sr")
    third = world.new_raid(W3)
    world.reserve(third, "Alice", [1])
    # Sans le raid MS > OS, Alice aurait « changé de réserve » et perdu son bonus.
    assert world.bonuses(third)["Alice"][1] == 5


def test_the_report_and_the_tracking_keep_working(world):
    world.set_rules(loot_mode="ms_os")
    pid = world.new_raid(W1)
    for name in ("Alice", "Bob"):
        world.reserve(pid, name, [])
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    _award(world, pid, "Bob", 1, "ms")
    _award(world, pid, "Bob", 3, "ms")
    _award(world, pid, "Alice", 4, "os")
    world.finish(pid)
    world.session.expire_all()
    report = insights.raid_report(world.session, world.raid(pid))
    assert report["ms"] and [(c.name, n) for c, n in report["plus"]] == [("Bob Test", 2)] and report["changes"] == []
    page = world.players["Alice"].get(f"/raids/{pid}/bilan").text
    assert "Compteur +1 du soir" in page and "Bonus qui bougent" not in page
    bob = world.session.get(world.m.User, world.char("Bob").user_id)
    assert len(insights.player_record(world.session, bob)["awards"]) == 2
    assert insights.dashboard(world.session)["loot"] == 3


def test_a_single_raid_can_switch_while_the_guild_stays_in_sr(world):
    pid = world.new_raid(W1)
    world.set_rules(url=f"/raids/{pid}/regles", loot_mode="ms_os")
    world.reserve(pid, "Alice", [1])
    assert world.raid(pid).reserves == [] and notify._missing(world.raid(pid)) == []
    other = world.new_raid(W2)
    world.reserve(other, "Alice", [1])
    assert len(world.raid(other).reserves) == 1


def test_gargul_import_marks_main_and_off_spec_without_reserve(world):
    world.set_rules(loot_mode="ms_os")
    pid = world.new_raid("2026-12-09T21:00")
    world.reserve(pid, "Alice", [])
    text = chr(10).join(["dateTime,character,itemID,offspec,id", "2026-12-09,Alice Test,1,0,abcdefabcdefabcdefab",
                         "2026-12-09,Alice Test,4,1,abcdefabcdefabcdefac"])
    world.admin.post(f"/raids/{pid}/import-gargul", {"text": text, "apply": "1"})
    assert sorted((a.item_id, a.kind) for a in world.raid(pid).awards) == [(1, "ms"), (4, "os")]


def test_reserves_placed_before_the_switch_no_longer_count(world):
    pid = world.new_raid("2026-12-09T21:00")
    world.reserve(pid, "Alice", [1])
    world.set_rules(url=f"/raids/{pid}/regles", loot_mode="ms_os")
    page = world.admin.get(f"/raids/{pid}").text
    assert "who-res" in page and ">Alice Test</span></span>" not in page
    _award(world, pid, "Alice", 1, "sr")
    assert world.raid(pid).awards == []
    world.admin.post(f"/raids/{pid}/import-gargul", {"text": "1;2026-12-09 21:14;Alice Test", "apply": "1"})
    assert [(a.item_id, a.kind, a.bonus) for a in world.raid(pid).awards] == [(1, "ms", 0)]


def _answer(world, pid, name, status):
    return world.players[name].post(f"/raids/{pid}/inscription", {"character_id": world.char(name).id, "status": status}).text


def test_signups_close_at_the_lock_time_of_a_ms_os_raid(world):
    from datetime import timedelta

    from app import discord_bot
    from app.deps import now_local
    world.set_rules(loot_mode="ms_os")
    pid = world.new_raid("2026-12-09T21:00", lock_at="2026-12-09T18:00")
    _answer(world, pid, "Alice", "tentative")
    assert notify.close_due_signups(world.session, now_local()) == 0
    raid = world.raid(pid)
    raid.lock_at = now_local() - timedelta(minutes=1)
    world.session.commit()
    assert notify.close_due_signups(world.session, now_local()) == 1  # à l'heure, sans attendre une visite
    assert world.raid(pid).status == "locked"
    assert "demandez une place à un officier" in _answer(world, pid, "Bob", "signed")
    assert [s.character.name for s in world.raid(pid).signups] == ["Alice Test"]
    page = world.players["Bob"].get(f"/raids/{pid}").text
    assert "Les inscriptions sont fermées" in page and "Je m&#39;inscris avec" not in page
    assert "Inscriptions fermées" in world.players["Bob"].get("/raids").text
    message = discord_bot.announcement(world.raid(pid))
    buttons = {b["label"]: b.get("disabled", False) for row in message["components"] for b in row["components"]}
    assert buttons["S'inscrire"] and buttons["Peut-être"] and not buttons["Absent"]
    assert "Inscriptions fermées" in message["embeds"][0]["description"]
    # Déjà inscrit : confirmer ou se dire absent reste possible ; une fois absent, on repasse par un officier.
    _answer(world, pid, "Alice", "signed")
    assert world.raid(pid).signups[0].status == "signed"
    _answer(world, pid, "Alice", "declined")
    _answer(world, pid, "Alice", "signed")
    assert world.raid(pid).signups[0].status == "declined"


def test_locking_a_sr_raid_still_leaves_signups_open(world):
    pid = world.new_raid("2026-12-09T21:00")
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    _answer(world, pid, "Bob", "signed")
    assert [s.status for s in world.raid(pid).signups] == ["signed"]


def test_a_ms_os_raid_never_talks_about_bonuses(world):
    from app import discord_bot
    world.set_rules(loot_mode="ms_os")
    pid = world.new_raid("2026-12-09T21:00")
    _answer(world, pid, "Alice", "signed")
    pages = ""
    for status in ("open", "locked", "done"):
        world.admin.post(f"/raids/{pid}/statut", {"status": status})
        pages += world.admin.get(f"/raids/{pid}").text + world.admin.get(f"/raids/{pid}/direct").text
    assert "le bilan est publié" in pages
    for text in ("son bonus monter", "bonus calculés", "Ses bonus ne", "garde son bonus", "ne gagne pas de bonus",
                 "réserve(s) partent", "réserves non servies"):
        assert text not in pages, text
    assert "bonus" not in discord_bot.decision_text("out", "Hyjal", "ce soir", "Alice", "Tank", True)


def test_a_sr_raid_still_explains_its_bonuses(world):
    pid = world.new_raid("2026-12-09T21:00")
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    page = world.admin.get(f"/raids/{pid}").text
    assert "son bonus monter" in page and "garde son bonus" in page and "réserves non servies" in page
