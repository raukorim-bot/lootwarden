"""Création de plusieurs raids d'un coup, en cochant des jours sur le calendrier."""
from datetime import date, timedelta

from sqlalchemy import select

from app import notify
from app.deps import now_local
from app.models import AuditLog, Raid


def _future(days: int) -> date:
    return now_local().date() + timedelta(days=days)


def _raids(world):
    world.session.expire_all()
    return world.session.scalars(select(Raid).order_by(Raid.starts_at)).all()


def test_calendar_offers_day_picking_to_officers_only(world):
    month = f"{_future(1):%Y-%m}"
    page = world.admin.get(f"/calendrier?mois={month}&choisir=1").text
    assert 'action="/raids/en-masse"' in page and 'name="days"' in page and "data-pick-dow" in page
    assert f'value="{now_local().date() - timedelta(days=1)}"' not in page  # pas de case sur un jour passé
    assert "Créer plusieurs raids" in world.admin.get("/calendrier").text
    player = world.players["Alice"].get(f"/calendrier?mois={month}&choisir=1").text
    assert "/raids/en-masse" not in player and "Créer plusieurs raids" not in player
    assert world.players["Alice"].post("/raids/en-masse", {"days": [_future(3).isoformat()], "instance_id": 1,
                                                          "hour": "21:00"}).status_code == 403


def test_one_raid_per_ticked_day_same_hour_and_lock(world, monkeypatch):
    announced = []
    monkeypatch.setattr(notify, "raid_announced", lambda raid: announced.append(raid.id))
    days = [_future(3), _future(10), _future(17)]
    page = world.admin.post("/raids/en-masse", {"days": [d.isoformat() for d in days] + [days[0].isoformat(), "pas-un-jour"],
                                                "instance_id": 1, "hour": "20:45", "lock_hours": "2,5",
                                                "title": "Ony du mercredi", "note": "Flacons"}).text
    assert "3 raid(s) créé(s)." in page and "Jours sautés" not in page  # un jour coché deux fois compte une fois
    raids = _raids(world)
    assert [r.starts_at.date() for r in raids] == days
    same = {(r.starts_at.strftime("%H:%M"), r.title, r.note, r.instance_id) for r in raids}
    assert same == {("20:45", "Ony du mercredi", "Flacons", 1)}
    assert all(r.starts_at - r.lock_at == timedelta(hours=2.5) for r in raids)
    assert sorted(announced) == sorted(r.id for r in raids)  # chacun annoncé sur Discord
    assert world.session.scalar(select(AuditLog).where(AuditLog.action == "raid.bulk")) is not None
    # Le même jour sur la même instance est sauté ; un jour passé aussi ; un jour libre passe.
    page = world.admin.post("/raids/en-masse", {"days": [days[0].isoformat(), _future(-2).isoformat(), _future(24).isoformat()],
                                                "instance_id": 1, "hour": "21:00", "lock_hours": ""}).text
    assert "1 raid(s) créé(s)." in page and f"{days[0]:%d/%m}" in page and f"{_future(-2):%d/%m}" in page
    last = _raids(world)[-1]
    assert (last.starts_at.date(), last.lock_at, last.title) == (_future(24), None, "Repaire d'Onyxia")


def test_bulk_form_refuses_nothing_ticked_or_too_many(world):
    assert "Cochez au moins un jour" in world.admin.post("/raids/en-masse", {"instance_id": 1, "hour": "21:00"}).text
    assert "Cochez au moins un jour" in world.admin.post("/raids/en-masse", {"days": [_future(2).isoformat()],
                                                                           "instance_id": 1, "hour": "x"}).text
    many = [_future(n).isoformat() for n in range(1, 33)]
    assert "31 jours au plus" in world.admin.post("/raids/en-masse", {"days": many, "instance_id": 1, "hour": "21:00"}).text
    assert _raids(world) == []


def test_bulk_form_suggests_the_last_raid(world):
    world.new_raid(f"{_future(5)}T20:30", lock_at=f"{_future(5)}T18:30", title="Ony hebdo")
    page = world.admin.get("/calendrier?choisir=1").text
    assert "Tous les lundis du mois" in page
    assert 'value="20:30"' in page and 'value="2"' in page and 'value="Ony hebdo"' not in page  # sinon un autre donjon en hérite
