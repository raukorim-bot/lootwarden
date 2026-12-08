"""« Peut-être » : une inscription qui ne prend pas de place ferme, passe après les inscrits fermes, et reçoit une
relance automatique avant le raid pour qu'elle tranche (présent ou absent)."""
from datetime import timedelta

from test_discord_bot import ALICE, BOB, CHANNEL, CLEO, GUILD, buttons, discord  # noqa: F401
from test_notify import sent  # noqa: F401

from app import notify, services
from app.config import get_settings
from app.deps import now_local
from app.models import Raid


def _in(hours: float) -> str:
    return (now_local() + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M")


def _sign(world, pid, name, status):
    return world.players[name].post(f"/raids/{pid}/inscription", {"character_id": world.char(name).id, "status": status})


def _status(world, pid, name):
    return next(s.status for s in world.raid(pid).signups if s.character.name == f"{name} Test")


# ---------- Sur le site ----------

def test_maybe_on_the_site_then_confirm_or_decline(world):
    pid = world.new_raid(_in(24 * 5))
    _sign(world, pid, "Alice", "tentative")
    assert _status(world, pid, "Alice") == "tentative"
    page = world.players["Alice"].get(f"/raids/{pid}").text
    assert "Vous êtes en « Peut-être »" in page and "Je viens" in page and "Je serai absent" in page
    officer = world.admin.get(f"/raids/{pid}").text
    assert "<b>1</b> peut-être" in officer and "Proposer un roster" in officer
    _sign(world, pid, "Alice", "signed")
    assert _status(world, pid, "Alice") == "signed"
    assert "Vous êtes en « Peut-être »" not in world.players["Alice"].get(f"/raids/{pid}").text
    _sign(world, pid, "Alice", "tentative")
    _sign(world, pid, "Alice", "declined")
    assert _status(world, pid, "Alice") == "declined"


def test_maybe_comes_after_firm_sign_ups_and_is_never_taken_by_default(world):
    pid = world.new_raid(_in(24 * 5))
    _sign(world, pid, "Alice", "tentative")  # la première inscrite…
    _sign(world, pid, "Bob", "signed")
    raid = world.raid(pid)
    raid.instance.size = 1
    proposal = services.propose_roster(world.session, raid, 0, 0, 1)
    by_name = {s.character.name.split()[0]: proposal[s.id] for s in raid.signups}
    assert by_name == {"Alice": "bench", "Bob": "confirmed"}  # …passe après l'inscrit ferme
    counts = services.lock_roster(world.session, raid, "confirmed")
    world.session.flush()
    assert (_status(world, pid, "Alice"), _status(world, pid, "Bob")) == ("bench", "confirmed")
    assert counts == {"confirmed": 1, "bench": 1, "out": 0}
    world.session.rollback()
    raid = world.raid(pid)
    services.lock_roster(world.session, raid, "out")
    world.session.flush()
    assert _status(world, pid, "Alice") == "out"
    world.session.rollback()


# ---------- Relance automatique ----------

def test_maybe_reminder_goes_once_in_the_48_hours_before_the_raid(world, sent):  # noqa: F811
    near = world.new_raid(_in(30))
    far = world.new_raid(_in(24 * 4))
    firm = world.new_raid(_in(20))
    _sign(world, near, "Alice", "tentative")
    _sign(world, near, "Bob", "signed")
    _sign(world, far, "Cleo", "tentative")
    _sign(world, firm, "Bob", "signed")  # aucun « Peut-être » : rien à relancer
    sent.clear()
    assert notify.send_due_maybe_reminders(world.session, now_local()) == 1
    assert len(sent) == 1 and "Alice Test, vous êtes en « Peut-être »" in sent[0]["content"]
    assert "Bob" not in sent[0]["content"] and f"/raids/{near}" in sent[0]["content"]
    assert world.raid(near).maybe_reminded_at is not None and world.raid(far).maybe_reminded_at is None
    assert notify.send_due_maybe_reminders(world.session, now_local()) == 0  # une seule fois par raid
    assert notify.send_due_maybe_reminders(world.session, now_local() + timedelta(days=2, hours=12)) == 1  # l'autre
    world.session.execute(Raid.__table__.update().values(maybe_reminded_at=None))
    world.session.commit()
    assert notify.send_due_maybe_reminders(world.session, now_local() + timedelta(days=30)) == 0  # raids passés
    get_settings().maybe_reminder_hours = 0
    try:
        world.session.execute(Raid.__table__.update().values(maybe_reminded_at=None))
        world.session.commit()
        assert notify.send_due_maybe_reminders(world.session, now_local()) == 0
    finally:
        get_settings().maybe_reminder_hours = 48


def test_maybe_reminder_goes_in_private_and_falls_back_to_a_mention(world, discord):  # noqa: F811
    pid = world.new_raid(_in(30))
    for name in ("Alice", "Bob", "Cleo"):
        _sign(world, pid, name, "tentative" if name != "Bob" else "signed")
    discord.closed_dms.add(CLEO)
    discord.calls.clear()
    assert notify.send_due_maybe_reminders(world.session, now_local()) == 1
    assert [who for who, _ in discord.dms] == [ALICE]
    assert "tu es en « Peut-être »" in discord.dms[0][1]
    message_id = world.raid(pid).discord_message_id
    links = [c["url"] for c in discord.dm_components[0][0]["components"]]
    assert links == [notify.raid_url(world.raid(pid)), f"https://discord.com/channels/{GUILD}/{CHANNEL}/{message_id}"]
    channel = [d for m, p, d in discord.calls if p == f"/channels/{CHANNEL}/messages" and "content" in (d or {})][-1]
    assert f"<@{CLEO}>, vous êtes en « Peut-être »" in channel["content"] and ALICE not in channel["content"]
    assert channel["allowed_mentions"] == {"parse": [], "users": [CLEO]}


# ---------- Dans Discord ----------

def test_maybe_button_in_discord_and_the_announcement(world, discord):  # noqa: F811
    pid = world.new_raid(_in(24 * 5))
    reply = discord.click(ALICE, f"pe:{pid}")
    assert "est noté « Peut-être »" in reply["data"]["content"]
    assert _status(world, pid, "Alice") == "tentative"
    fields = discord.announces()[-1][2]["embeds"][0]["fields"]
    maybe = next(f for f in fields if f["name"].startswith("❔ Peut-être"))
    assert maybe["name"] == "❔ Peut-être (1)" and "Alice Test" in maybe["value"]
    assert not any("Alice Test" in f["value"] for f in fields if f is not maybe)  # pas compté dans un rôle
    assert "0 inscrit(s)" in discord.announces()[-1][2]["embeds"][0]["footer"]["text"]
    # Le panneau de l'inscription « Peut-être » propose de confirmer ; « S'inscrire » la rend ferme.
    panel = discord.command(ALICE, "raids")
    assert "Tu passes après les inscrits fermes" in panel["data"]["content"] and f"su:{pid}" in buttons(panel)
    discord.click(ALICE, f"su:{pid}")
    assert _status(world, pid, "Alice") == "signed"
    assert discord.click(BOB, f"pe:{pid}")  # sans souci pour un autre joueur
    assert _status(world, pid, "Bob") == "tentative"
