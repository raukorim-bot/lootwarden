"""Calendrier et flux d'agenda, fiche de joueur, liste de souhaits, tableau de bord, bilan de raid."""

from datetime import timedelta

from sqlalchemy import select

from app import insights, notify
from app.deps import now_local
from app.models import Signup, User, Wish

W1, W2 = "2026-01-07T21:00", "2026-01-14T21:00"
SOON = (now_local() + timedelta(days=5)).replace(hour=21, minute=0, second=0, microsecond=0)


def _user(world, name):
    return world.session.get(User, world.char(name).user_id)


def _history(world):
    """Deux raids terminés : Bob non pris au premier, Cleo remplaçante au premier et absente au second."""
    first = world.new_raid(W1)
    for name in ("Alice", "Bob", "Cleo"):
        world.reserve(first, name, [1])
    bob = world.session.scalar(select(Signup).where(Signup.character_id == world.char("Bob").id))
    world.admin.post(f"/raids/{first}/roster", {f"status_{bob.id}": "out"})
    world.finish(first, winners={"Alice": 1}, bench=["Cleo"])
    second = world.new_raid(W2)
    for name in ("Alice", "Bob", "Cleo"):
        world.reserve(second, name, [3])
    world.finish(second, absent=["Cleo"])
    world.session.expire_all()
    return first, second


# ---------- Fiche de joueur ----------

def test_player_record_counts_each_night_once_and_measures_attendance(world):
    _history(world)
    alice, bob, cleo = (insights.player_record(world.session, _user(world, n)) for n in ("Alice", "Bob", "Cleo"))
    assert (alice["taken"], alice["bench"], alice["out"], alice["absent"], alice["rate"]) == (2, 0, 0, 0, 100)
    assert (bob["taken"], bob["out"], bob["rate"]) == (1, 1, 100)  # non pris : il était disponible
    assert (cleo["taken"], cleo["bench"], cleo["absent"], cleo["rate"]) == (0, 1, 1, 50)
    assert [a.item_id for a in alice["awards"]] == [1]
    assert [n["verdict"] for n in bob["nights"]] == ["taken", "out"]  # le plus récent d'abord


def test_player_page_shows_the_record_and_hides_bonuses_when_the_guild_keeps_them_private(world):
    _history(world)
    bob = _user(world, "Bob")
    page = world.players["Alice"].get(f"/joueurs/{bob.id}").text
    assert "Bob" in page and "fois non pris" in page and '<span class="tag bonus">+5</span>' in page
    world.set_rules(visibility="officers")
    assert "ne sont pas publics" in world.players["Alice"].get(f"/joueurs/{bob.id}").text
    assert "ne sont pas publics" not in world.players["Bob"].get(f"/joueurs/{bob.id}").text
    assert "ne sont pas publics" not in world.admin.get(f"/joueurs/{bob.id}").text
    assert world.players["Alice"].get("/joueurs/99999").status_code == 404
    assert str(world.players["Bob"].get("/moi").url).endswith(f"/joueurs/{bob.id}")


# ---------- Liste de souhaits ----------

def test_wishes_are_toggled_by_their_owner_and_stop_counting_once_the_item_is_won(world):
    alice, bob = world.char("Alice"), world.char("Bob")
    world.players["Alice"].post("/souhaits", {"character_id": alice.id, "item_id": 1, "on": "1"})
    world.players["Bob"].post("/souhaits", {"character_id": bob.id, "item_id": 1, "on": "1"})
    world.players["Bob"].post("/souhaits", {"character_id": bob.id, "item_id": 1, "on": "1"})  # deux fois : une seule ligne
    assert world.session.scalars(select(Wish)).all().__len__() == 2
    # Ni pour le personnage d'un autre, ni pour un objet hors des tables.
    assert world.players["Bob"].post("/souhaits", {"character_id": alice.id, "item_id": 3, "on": "1"}).status_code == 404
    assert world.players["Bob"].post("/souhaits", {"character_id": bob.id, "item_id": 999, "on": "1"}).status_code == 400
    page = world.players["Cleo"].get("/butin/onyxias-lair").text
    assert "★ 2" in page and "Souhaité par Alice Test, Bob Test" in page

    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.finish(pid, winners={"Alice": 1})
    world.session.expire_all()
    assert [c.name for c in insights.demand(world.session, {1})[1]] == ["Bob Test"]
    mine = insights.wishes_of(world.session, {alice.id})
    assert [(w["item"].id, w["won"]) for w in mine] == [(1, True)]

    world.players["Bob"].post("/souhaits", {"character_id": bob.id, "item_id": 1})
    world.session.expire_all()
    assert insights.demand(world.session, {1}) == {}


# ---------- Bilan de raid ----------

def test_raid_report_lists_loot_and_the_bonuses_that_moved(world):
    first, second = _history(world)
    report = insights.raid_report(world.session, world.raid(first))
    assert [(a.character.name, a.item_id) for a in report["awards"]] == [("Alice Test", 1)]
    assert {k: len(v) for k, v in report["groups"].items()} == {"taken": 1, "bench": 1, "out": 1, "absent": 0}
    # Cleo, remplaçante, voit son bonus monter ; Bob, non pris, garde le sien ; Alice a gagné.
    assert [(c["character"].name, c["before"], c["after"]) for c in report["changes"]] == [("Cleo Test", 0, 5)]
    assert (report["served"], report["next"]) == (1, None)

    page = world.players["Bob"].get(f"/raids/{first}/bilan").text
    assert "Bonus qui bougent" in page and "Cleo Test" in page
    raid = world.raid(first)  # (ses règles ont été figées au verrouillage : c'est elles qu'on change)
    raid.rules = {**raid.rules, "visibility": "officers"}
    world.session.commit()
    assert "→" in world.admin.get(f"/raids/{first}/bilan").text.split("Bonus qui bougent")[1].split("Présences")[0]
    assert "→" not in world.players["Bob"].get(f"/raids/{first}/bilan").text.split("Bonus qui bougent")[1].split("Présences")[0]

    upcoming = world.new_raid(SOON.strftime("%Y-%m-%dT%H:%M"))
    r = world.players["Bob"].get(f"/raids/{upcoming}/bilan")
    assert str(r.url).endswith(f"/raids/{upcoming}")


def test_a_winner_is_not_listed_as_losing_the_bonus_that_served(world):
    first = world.new_raid(W1)
    world.reserve(first, "Alice", [1])
    world.finish(first)
    second = world.new_raid(W2)
    world.reserve(second, "Alice", [1])
    world.finish(second, winners={"Alice": 1})
    world.session.expire_all()
    report = insights.raid_report(world.session, world.raid(second))
    assert [a.bonus for a in report["awards"]] == [5] and report["changes"] == []


def test_discord_summary_names_the_rising_bonuses_and_links_the_report(world):
    first, _ = _history(world)
    raid = world.raid(first)
    text = notify.raid_done(raid, insights.raid_report(world.session, raid))["content"]
    assert "1 joueur(s), 1 objet(s)." in text and "• Épée → Alice Test" in text
    assert "📈 **Bonus en hausse**" in text and "Cleo Test : Épée +0 → **+5**" in text
    assert text.rstrip().endswith(f"/raids/{first}/bilan")
    assert "Bonus en hausse" not in notify.raid_done(raid)["content"]


# ---------- Tableau de bord ----------

def test_dashboard_adds_up_attendance_loot_and_demand_and_is_for_officers(world):
    _history(world)
    bob = world.char("Bob")
    world.players["Bob"].post("/souhaits", {"character_id": bob.id, "item_id": 4, "on": "1"})
    world.session.expire_all()
    d = insights.dashboard(world.session)
    assert (d["raids"], d["loot"], d["served"], d["average"]) == (2, 1, 100, 1.5)
    rows = {r["user"].username: r for r in d["roster"]}
    assert (rows["Bob"]["taken"], rows["Bob"]["out"], rows["Alice"]["loot"], rows["Cleo"]["rate"]) == (1, 1, 1, 50)
    assert [(i.name, c) for i, c in d["wished"]] == [("Cape", 1)]
    assert [(r["taken"], r["bench"], r["out"], r["absent"]) for r in d["per_raid"]] == [(2, 0, 0, 1), (1, 1, 1, 0)]
    assert "Joueur par joueur" in world.admin.get("/admin/tableau").text
    assert "Joueur par joueur" not in world.players["Bob"].get("/admin/tableau").text


# ---------- Calendrier ----------

def test_calendar_shows_raids_and_absences_of_the_month(world):
    pid = world.new_raid(SOON.strftime("%Y-%m-%dT%H:%M"))
    world.reserve(pid, "Alice", [1])
    world.players["Bob"].post("/absences", {"starts_on": SOON.date().isoformat(), "ends_on": ""})
    month = f"{SOON.year}-{SOON.month:02d}"
    page = world.players["Alice"].get(f"/calendrier?mois={month}").text
    assert f'href="/raids/{pid}"' in page and "Vous êtes inscrit" in page and ">Bob</div>" in page.replace("\n        ", "")
    assert "Vous êtes inscrit" not in world.players["Cleo"].get(f"/calendrier?mois={month}").text
    other = world.players["Alice"].get("/calendrier?mois=2031-02").text
    assert f"/raids/{pid}" not in other and "février 2031" in other
    assert world.players["Alice"].get("/calendrier?mois=n-importe").status_code == 200


def test_calendar_colours_each_raid_by_the_viewer_answer(world):
    pid = world.new_raid(SOON.strftime("%Y-%m-%dT%H:%M"))
    month = f"{SOON.year}-{SOON.month:02d}"

    def mark(name):
        page = world.players[name].get(f"/calendrier?mois={month}").text
        return page.split(f'href="/raids/{pid}"')[0].rsplit('class="cal-raid ', 1)[1].split('"')[0]

    def answer(name, status):
        world.players[name].post(f"/raids/{pid}/inscription", {"character_id": world.char(name).id, "status": status})

    assert mark("Alice") == "s-open me-none"
    answer("Alice", "signed")
    answer("Bob", "tentative")
    answer("Cleo", "declined")
    assert (mark("Alice"), mark("Bob"), mark("Cleo")) == ("s-open me-in", "s-open me-maybe", "s-open me-out")
    for s in world.raid(pid).signups:
        s.status = {"Alice Test": "bench", "Bob Test": "out", "Cleo Test": "confirmed"}.get(s.character.name, s.status)
    world.session.commit()
    assert (mark("Alice"), mark("Bob"), mark("Cleo")) == ("s-open me-bench", "s-open me-out", "s-open me-in")
    world.add_player("Dora", "rogue").post("/absences", {"starts_on": SOON.date().isoformat(), "ends_on": ""})
    assert mark("Dora") == "s-open me-out"  # absence annoncée ce jour-là, sans réponse au raid


def test_calendar_feed_needs_the_secret_key_and_a_new_key_kills_the_old_one(world, browser):
    pid = world.new_raid(SOON.strftime("%Y-%m-%dT%H:%M"))
    alice = world.players["Alice"]
    alice.post("/absences", {"starts_on": SOON.date().isoformat(), "ends_on": ""})
    stranger = browser(verified=False)
    assert stranger.get("/calendrier.ics").status_code == 404
    assert stranger.get("/calendrier.ics?cle=" + "x" * 30).status_code == 404
    alice.post("/calendrier/lien")
    key = _user(world, "Alice").calendar_token
    feed = stranger.get(f"/calendrier.ics?cle={key}")
    assert feed.status_code == 200 and feed.headers["content-type"].startswith("text/calendar")
    assert f"UID:raid-{pid}@raid-srplus" in feed.text and "SUMMARY:Absence annoncée à la guilde" in feed.text
    assert feed.text.startswith("BEGIN:VCALENDAR") and feed.text.rstrip().endswith("END:VCALENDAR")
    assert "Absence annoncée" not in _feed_of(world, stranger, "Bob")  # les absences des autres n'y sont pas
    alice.post("/calendrier/lien")
    world.session.expire_all()
    assert stranger.get(f"/calendrier.ics?cle={key}").status_code == 404


def _feed_of(world, reader, name):
    world.players[name].post("/calendrier/lien")
    world.session.expire_all()
    return reader.get(f"/calendrier.ics?cle={_user(world, name).calendar_token}").text
