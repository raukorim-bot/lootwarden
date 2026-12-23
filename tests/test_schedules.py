"""Planning automatique : les raids se créent et s'annoncent tout seuls, sans doublon ni rattrapage."""

from datetime import date, datetime, timedelta

from sqlalchemy import select

from app import schedules
from app.models import AuditLog, Raid, RaidSchedule, ScheduleDate
from app.rules import default_type

# L'horloge de la suite : mardi 1er décembre 2026 à midi (voir conftest). Mercredi = 2, dimanche = 6.
NOW = datetime(2026, 12, 1, 12, 0)


def plan(world, days=(2, 6), hour="20:30", open_days=7, lock_hours="3", **extra):
    """Crée un planning par la page d'administration du type par défaut ; rend son identifiant."""
    kind = world.default_type()
    form = {"weekdays": [str(d) for d in days], "instance_id": "1", "start_time": hour, "open_days": str(open_days),
            "lock_hours": lock_hours, "title": "", "note": "Prévoir les potions", **extra}
    reply = world.admin.post(f"/admin/types/{kind.id}/planning", form)
    world.session.expire_all()
    found = world.session.scalars(select(RaidSchedule).order_by(RaidSchedule.id.desc())).first()
    return (found.id if found else None), reply


def raids(session):
    session.expire_all()
    return session.scalars(select(Raid).where(Raid.schedule_id.is_not(None)).order_by(Raid.starts_at)).all()


def run(session, now=NOW):
    session.expire_all()
    return schedules.run(session, now)


def test_dates_follow_the_ticked_weekdays_and_the_announcement_window():
    s = RaidSchedule(weekdays="2,6", start_time="20:30", open_days=7, dates=[])
    NOW = datetime(2026, 12, 23, 12, 0)  # un mercredi
    assert schedules.next_days(s, date(2026, 12, 23), 4) == [date(2026, 12, 23), date(2026, 12, 27),
                                                             date(2026, 12, 30), date(2027, 1, 3)]
    # Dans les 7 jours qui viennent, début pas encore passé : ce soir, dimanche, et mercredi prochain à 20:30.
    # Annoncé 7 jours avant, à l'heure du début : ce soir et dimanche ; mercredi prochain s'ouvre ce soir à 20:30.
    assert schedules.due_days(s, NOW) == [date(2026, 12, 23), date(2026, 12, 27)]
    # Après 20:30, celui du jour n'est plus dû (une date passée n'est jamais rattrapée) et le suivant s'ouvre.
    assert schedules.due_days(s, datetime(2026, 12, 23, 21, 0)) == [date(2026, 12, 27), date(2026, 12, 30)]
    assert schedules.summary(s) == "mer., dim. · 20:30 · annoncé 7 j avant"


def test_a_schedule_creates_its_raids_once_and_announces_them(world, monkeypatch):
    from app.deps import now_local
    announced = []
    monkeypatch.setattr("app.notify.raid_announced", lambda raid: announced.append(raid.id))
    sid, reply = plan(world)
    assert "raid(s) créé(s) tout de suite" in reply.text  # les dates déjà dans la fenêtre sont créées sans attendre
    made = raids(world.session)
    first = now_local()
    assert all(r.type_id == default_type(world.session).id and r.created_by is None for r in made)
    assert all(r.starts_at.strftime("%H:%M") == "20:30" and r.lock_at == r.starts_at - timedelta(hours=3) for r in made)
    assert made[0].title == "Repaire d'Onyxia" and made[0].note == "Prévoir les potions"
    assert sorted(announced) == sorted(r.id for r in made)
    assert all(first < r.starts_at <= first + timedelta(days=7) for r in made)
    # Repasser ne crée rien de plus.
    count = len(made)
    assert schedules.run(world.session, first) == [] and len(raids(world.session)) == count
    assert world.session.scalar(select(AuditLog.action).where(AuditLog.action == "raid.planning"))


def test_a_deleted_raid_is_not_created_again_and_a_skipped_date_stays_skipped(world):
    sid, _ = plan(world, days=(6,), open_days=7)  # dimanche 6, déjà dans la fenêtre : créé tout de suite
    [sunday] = raids(world.session)
    world.admin.post(f"/raids/{sunday.public_id}/supprimer", {})
    assert run(world.session) == [] and raids(world.session) == []
    done = world.session.scalar(select(ScheduleDate).where(ScheduleDate.schedule_id == sid))
    assert (done.day, done.raid_id, done.skipped) == (date(2026, 12, 6), None, False)  # le raid parti, la date reste
    # Sauter le dimanche suivant, avant que sa fenêtre ne s'ouvre.
    world.admin.post(f"/admin/planning/{sid}/sauter", {"day": "2026-12-13"})
    assert run(world.session, datetime(2026, 12, 7, 12, 0)) == []
    page = world.admin.get(f"/admin/planning/{sid}").text
    assert "sauté" in page and "Remettre" in page and "supprimé" in page
    # Le remettre : il est créé dès que sa fenêtre est ouverte.
    world.admin.post(f"/admin/planning/{sid}/sauter", {"day": "2026-12-13"})
    assert [r.starts_at.date() for r in run(world.session, datetime(2026, 12, 7, 12, 0))] == [date(2026, 12, 13)]
    # Une date déjà créée ne se saute pas : on supprime son raid.
    reply = world.admin.post(f"/admin/planning/{sid}/sauter", {"day": "2026-12-13"}).text
    assert "déjà créé" in reply


def test_a_raid_created_by_hand_that_day_is_taken_over_without_duplicate(world):
    pid = world.new_raid("2026-12-06T21:00")
    sid, _ = plan(world, days=(6,))
    run(world.session)
    assert raids(world.session) == []  # pas de second raid ce dimanche
    done = world.session.scalar(select(ScheduleDate).where(ScheduleDate.schedule_id == sid))
    assert done.raid_id == world.raid(pid).id


def test_a_paused_schedule_or_an_archived_type_creates_nothing(world):
    from tests.test_raid_types import new_type
    sid, _ = plan(world, days=(6,), open_days=1)  # dimanche 6 : pas encore dans la fenêtre d'un jour
    assert raids(world.session) == []
    world.admin.post(f"/admin/planning/{sid}/pause", {})
    assert run(world.session, datetime(2026, 12, 5, 21, 0)) == []
    world.admin.post(f"/admin/planning/{sid}/pause", {})
    other = new_type(world, "Reroll")
    world.session.get(RaidSchedule, sid).type_id = other
    world.session.commit()
    world.admin.post(f"/admin/types/{other}/archiver", {})
    assert run(world.session, datetime(2026, 12, 5, 21, 0)) == []
    world.admin.post(f"/admin/types/{other}/restaurer", {})
    assert len(run(world.session, datetime(2026, 12, 5, 21, 0))) == 1


def test_the_schedule_form_refuses_what_cannot_work_and_keeps_what_was_typed(world):
    sid, reply = plan(world, days=(), open_days=2, lock_hours="72", title="Hyjal du mercredi")
    assert sid is None and reply.status_code == 400
    assert "Cochez au moins un jour" in reply.text and "fermeraient avant même" in reply.text
    assert 'value="Hyjal du mercredi"' in reply.text
    sid, reply = plan(world, days=(2,), open_days=0)
    assert sid is None and "entre 1 et 30 jours" in reply.text
    # Modifier un planning ne touche pas les raids déjà créés.
    sid, _ = plan(world, days=(6,))
    run(world.session)
    form = {"weekdays": ["6"], "instance_id": "1", "start_time": "21:15", "open_days": "7", "lock_hours": ""}
    world.admin.post(f"/admin/planning/{sid}", form)
    world.session.expire_all()
    assert [r.starts_at.strftime("%H:%M") for r in raids(world.session)] == ["20:30"]
    assert world.session.get(RaidSchedule, sid).start_time == "21:15"


def test_deleting_a_schedule_keeps_its_raids_and_the_type_page_shows_it(world):
    sid, _ = plan(world, days=(6,))
    run(world.session)
    kind = world.default_type()
    page = world.admin.get(f"/admin/types/{kind.id}").text
    assert f'href="/admin/planning/{sid}"' in page and "dim. · 20:30 · annoncé 7 j avant" in page
    assert "↻" in world.admin.get("/admin/types").text
    [made] = raids(world.session)
    assert "planning automatique" in world.admin.get(f"/raids/{made.public_id}").text  # vu des officiers
    assert "planning automatique" not in world.players["Alice"].get(f"/raids/{made.public_id}").text
    world.admin.post(f"/admin/planning/{sid}/supprimer", {})
    world.session.expire_all()
    assert world.session.get(RaidSchedule, sid) is None and world.raid(made.public_id).schedule_id is None
    # Un simple membre ne touche à aucun planning.
    alice = world.players["Alice"]
    assert alice.get(f"/admin/types/{kind.id}/planning").status_code == 403
    for url in (f"/admin/types/{kind.id}/planning", "/admin/planning/1", "/admin/planning/1/pause",
                "/admin/planning/1/sauter", "/admin/planning/1/supprimer"):
        assert alice.post(url, {}).status_code == 403, url
