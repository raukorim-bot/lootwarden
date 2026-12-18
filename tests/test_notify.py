"""Annonces Discord par webhook : le bon message au bon moment, jamais deux fois."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app import notify
from app.config import get_settings
from app.deps import now_local
from app.models import Raid, User

W1 = "2026-12-09T21:00"
HOOK = "https://discord.com/api/webhooks/123/abc"


@pytest.fixture
def sent(monkeypatch):
    """Active le webhook et capture ce qui partirait vers Discord."""
    monkeypatch.setattr(get_settings(), "discord_webhook_url", HOOK)
    messages = []
    monkeypatch.setattr(notify, "dispatch", lambda message, raid=None: messages.append(message) if notify.enabled() else None)
    monkeypatch.setattr(notify, "_post", lambda message, channel="": messages.append(message) or True)
    return messages


def test_nothing_is_sent_without_a_webhook(world, monkeypatch):
    posted = []
    monkeypatch.setattr(notify, "_post", lambda message, channel="": posted.append(message))
    pid = world.new_raid(W1)
    world.finish(pid)
    assert posted == [] and not notify.enabled()
    assert "Discord n&#39;est pas branché" in world.admin.post(f"/raids/{world.new_raid(W1)}/rappel", {}).text
    # Une adresse qui n'est pas un webhook Discord n'est jamais appelée.
    monkeypatch.setattr(get_settings(), "discord_webhook_url", "https://exemple.org/api/webhooks/1/x")
    assert not notify.enabled()
    assert "n&#39;est pas une adresse de webhook" in world.admin.post("/admin/test/discord", {}).text
    assert posted == []


def test_each_raid_event_sends_one_message(world, sent):
    pid = world.new_raid(W1, lock_at="2026-12-09T18:00")
    assert len(sent) == 1
    created = sent[0]["content"]
    assert "Nouveau raid : Ony" in created and "mercredi 09/12 à 21:00" in created and f"/raids/{pid}" in created
    assert "Réserves ouvertes jusqu'au mercredi 09/12 à 18:00" in created
    world.reserve(pid, "Alice", [1, 3])
    world.reserve(pid, "Bob", [])
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    assert len(sent) == 2
    assert "réserves verrouillées. 2 inscrit(s), 2 jeton(s) posé(s)." in sent[1]["content"]
    assert "Sans réserve : Bob Test" in sent[1]["content"]
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})  # même statut : pas de doublon
    assert len(sent) == 2
    world.admin.post(f"/raids/{pid}/attribuer", {"item_id": 1, "character_id": world.char("Alice").id, "kind": "sr"})
    world.admin.post(f"/raids/{pid}/statut", {"status": "done"})
    assert len(sent) == 3
    assert "terminé." in sent[2]["content"] and "• Épée → Alice Test" in sent[2]["content"]
    for message in sent:
        assert message["allowed_mentions"] == {"parse": [], "users": []}


def test_reminder_mentions_only_real_discord_accounts_without_reserve(world, sent):
    pid = world.new_raid(W1)
    world.reserve(pid, "Alice", [1])
    world.reserve(pid, "Bob", [])
    world.reserve(pid, "Cleo", [])
    bob = world.session.scalar(select(User).where(User.username == "Bob"))
    bob.discord_id = "111222333"
    world.session.commit()
    sent.clear()
    assert "Rappel envoyé" in world.admin.post(f"/raids/{pid}/rappel", {}).text
    message = sent[0]
    assert "Il manque celles de : <@111222333>, Cleo Test" in message["content"]  # Cleo n'a pas de compte Discord réel
    assert "Alice" not in message["content"]
    assert message["allowed_mentions"] == {"parse": [], "users": ["111222333"]}
    assert world.raid(pid).reminded_at is not None
    assert world.players["Alice"].post(f"/raids/{pid}/rappel", {}).status_code == 403
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    assert "ne sont plus ouvertes" in world.admin.post(f"/raids/{pid}/rappel", {}).text


def test_automatic_reminder_goes_once_inside_the_window(world, sent):
    soon = (now_local() + timedelta(hours=10)).strftime("%Y-%m-%dT%H:%M")
    far = (now_local() + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M")
    near_pid = world.new_raid(W1, lock_at=soon)
    world.new_raid(W1, lock_at=far)
    world.reserve(near_pid, "Bob", [])
    sent.clear()
    assert notify.send_due_reminders(world.session, now_local()) == 1
    assert len(sent) == 1 and "les réserves ferment" in sent[0]["content"] and "Bob Test" in sent[0]["content"]
    assert notify.send_due_reminders(world.session, now_local()) == 0  # une seule fois par raid
    assert notify.send_due_reminders(world.session, now_local() + timedelta(days=4, hours=12)) == 1  # l'autre, à son heure
    assert len(sent) == 2
    get_settings().reminder_hours = 0
    try:
        world.session.execute(Raid.__table__.update().values(reminded_at=None))
        world.session.commit()
        assert notify.send_due_reminders(world.session, now_local()) == 0
    finally:
        get_settings().reminder_hours = 24


def test_player_text_cannot_ping_everyone_or_break_formatting(world, sent):
    world.admin.post("/raids/nouveau", {"instance_id": 1, "title": "@everyone **gratuit** <@&1>", "starts_at": W1})
    content = sent[0]["content"]
    assert "@everyone" not in content and "<@&1>" not in content and "everyone gratuit &1" in content
    assert sent[0]["allowed_mentions"]["parse"] == []
    long = notify.payload("ligne\n" * 1000)
    assert len(long["content"]) <= 2000 and long["content"].endswith("…")


def test_admin_test_button_and_status(world, sent):
    assert "message de test envoyé" in world.admin.post("/admin/test/discord", {}).text
    assert "arrivent bien dans ce salon" in sent[-1]["content"]
    assert world.players["Alice"].post("/admin/test/discord", {}).status_code == 403
    page = world.admin.get("/admin").text
    assert "Annonces Discord" in page and 'action="/admin/test/discord"' in page


def test_a_ms_os_raid_never_talks_about_reserves_in_the_channel(world, sent):
    world.set_rules(loot_mode="ms_os")
    soon = (now_local() + timedelta(hours=10)).strftime("%Y-%m-%dT%H:%M")
    pid = world.new_raid(W1, lock_at=soon)
    assert "Inscription : " in sent[0]["content"] and "éserve" not in sent[0]["content"]
    world.reserve(pid, "Bob", [])
    sent.clear()
    assert notify.send_due_reminders(world.session, now_local()) == 0
    assert "pas de rappel" in world.admin.post(f"/raids/{pid}/rappel", {}).text
    world.admin.post(f"/raids/{pid}/statut", {"status": "locked"})
    assert sent == []  # ni rappel, ni « réserves verrouillées »
    world.admin.post(f"/raids/{pid}/statut", {"status": "open"})
    world.admin.post(f"/raids/{pid}/roster/boucler", {"rest": "confirmed"})
    assert len(sent) == 1 and "roster est bouclé" in sent[0]["content"] and "bonus" not in sent[0]["content"]
