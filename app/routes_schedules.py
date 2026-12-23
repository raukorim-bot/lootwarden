"""Administration du planning automatique : chaque planning appartient à un type de raid."""

from datetime import date

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from . import discord_bot, schedules
from .db import get_db
from .deps import audit, back, flash, now_local, officer, render
from .i18n import t
from .insights import WEEKDAYS
from .models import Instance, Raid, RaidSchedule, RaidType, ScheduleDate, User

router = APIRouter()


def _schedule(db: Session, schedule_id: int) -> RaidSchedule:
    found = db.get(RaidSchedule, schedule_id)
    if not found:
        raise HTTPException(404)
    return found


def _form(request: Request, user: User, db: Session, schedule: RaidSchedule, raid_type: RaidType,
          errors: list[str] | None = None, status_code: int = 200):
    instances = db.scalars(select(Instance).order_by(Instance.size.desc(), Instance.name)).all()
    return render(request, "raid_schedule.html", user, schedule=schedule, raid_type=raid_type, errors=errors or [],
                  instances=instances, weekdays=WEEKDAYS, channels=discord_bot.channel_choices(),
                  default_channel=discord_bot.default_channel(), status_code=status_code,
                  rows=schedules.preview(schedule, now_local()) if schedule.id else [], summary=schedules.summary)


def _created(request: Request, db: Session) -> None:
    """Crée tout de suite les raids déjà dans leur fenêtre d'annonce, et le dit."""
    made = schedules.run_and_announce(db, now_local())
    if made:
        flash(request, t("{n} raid(s) créé(s) tout de suite : leur date est déjà dans la fenêtre d'annonce.",
                         n=len(made)))


@router.get("/admin/types/{type_id}/planning")
def schedule_new(request: Request, type_id: int, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid_type = db.get(RaidType, type_id)
    if not raid_type:
        raise HTTPException(404)
    draft = RaidSchedule(type_id=raid_type.id, weekdays="", start_time="21:00", lock_hours=None, open_days=7,
                         title="", note="", paused=False, channel_id=discord_bot.default_channel() or None)
    return _form(request, user, db, draft, raid_type)


@router.post("/admin/types/{type_id}/planning")
async def schedule_create(request: Request, type_id: int, user: User = Depends(officer),
                          db: Session = Depends(get_db)):
    raid_type = db.get(RaidType, type_id)
    if not raid_type:
        raise HTTPException(404)
    form = await request.form()
    draft = RaidSchedule(type_id=raid_type.id, paused=False, created_by=user.id)
    errors = schedules.read_form(form, draft)
    instance = db.get(Instance, int(form.get("instance_id") or 0)) if str(form.get("instance_id", "")).isdigit() else None
    if not instance:
        errors.append(t("Choisissez une instance."))
    draft.instance_id = instance.id if instance else None
    draft.channel_id = _channel(str(form.get("channel", "")))
    if errors:
        return _form(request, user, db, draft, raid_type, errors, status_code=400)
    db.add(draft)
    db.flush()
    audit(db, user, "planning.creation", f"{raid_type.name} : {schedules.summary(draft)}")
    db.commit()
    flash(request, t("Planning enregistré : {summary}.", summary=schedules.summary(draft)))
    _created(request, db)
    return back(f"/admin/planning/{draft.id}")


@router.get("/admin/planning/{schedule_id}")
def schedule_page(request: Request, schedule_id: int, user: User = Depends(officer), db: Session = Depends(get_db)):
    schedule = _schedule(db, schedule_id)
    return _form(request, user, db, schedule, schedule.type)


@router.post("/admin/planning/{schedule_id}")
async def schedule_save(request: Request, schedule_id: int, user: User = Depends(officer),
                        db: Session = Depends(get_db)):
    schedule = _schedule(db, schedule_id)
    form = await request.form()
    draft = RaidSchedule(type_id=schedule.type_id)
    errors = schedules.read_form(form, draft)
    instance = db.get(Instance, int(form.get("instance_id") or 0)) if str(form.get("instance_id", "")).isdigit() else None
    if not instance:
        errors.append(t("Choisissez une instance."))
    draft.instance_id = instance.id if instance else schedule.instance_id
    draft.channel_id = _channel(str(form.get("channel", "")))
    if errors:  # rien n'est enregistré : la fiche se réaffiche avec ce qui a été saisi
        draft.id, draft.paused, draft.dates = schedule.id, schedule.paused, []
        return _form(request, user, db, draft, schedule.type, errors, status_code=400)
    for field in ("title", "weekdays", "start_time", "lock_hours", "open_days", "note", "instance_id", "channel_id"):
        setattr(schedule, field, getattr(draft, field))
    audit(db, user, "planning.modification", f"{schedule.type.name} : {schedules.summary(schedule)}")
    db.commit()
    flash(request, t("Planning enregistré. Les raids déjà créés ne changent pas ; les suivants suivent ce réglage."))
    _created(request, db)
    return back(f"/admin/planning/{schedule.id}")


@router.post("/admin/planning/{schedule_id}/pause")
def schedule_pause(request: Request, schedule_id: int, user: User = Depends(officer), db: Session = Depends(get_db)):
    schedule = _schedule(db, schedule_id)
    schedule.paused = not schedule.paused
    audit(db, user, "planning.pause" if schedule.paused else "planning.reprise", schedules.summary(schedule))
    db.commit()
    if schedule.paused:
        flash(request, t("Planning en pause : plus aucun raid n'est créé jusqu'à la reprise."))
    else:
        flash(request, t("Planning repris."))
        _created(request, db)
    return back(f"/admin/planning/{schedule.id}")


@router.post("/admin/planning/{schedule_id}/sauter")
def schedule_skip(request: Request, schedule_id: int, day: str = Form(""), user: User = Depends(officer),
                  db: Session = Depends(get_db)):
    """Saute une date à venir, ou la remet au planning si elle était sautée."""
    schedule = _schedule(db, schedule_id)
    try:
        wanted = date.fromisoformat(day)
    except ValueError:
        wanted = None
    if not wanted or wanted not in {row["day"] for row in schedules.preview(schedule, now_local(), 60)}:
        flash(request, t("Cette date n'est pas une date à venir de ce planning."), "err")
        return back(f"/admin/planning/{schedule.id}")
    done = next((d for d in schedule.dates if d.day == wanted), None)
    if done and not done.skipped:
        flash(request, t("Le raid de cette date est déjà créé : supprimez-le depuis sa page s'il n'a pas lieu."), "err")
        return back(f"/admin/planning/{schedule.id}")
    if done:
        db.delete(done)
        audit(db, user, "planning.date_reprise", f"{schedule.type.name} : {wanted:%d/%m/%Y}")
        db.commit()
        flash(request, t("Le {day} est de nouveau au planning.", day=f"{wanted:%d/%m}"))
        _created(request, db)
    else:
        db.add(ScheduleDate(schedule_id=schedule.id, day=wanted, skipped=True))
        audit(db, user, "planning.date_sautee", f"{schedule.type.name} : {wanted:%d/%m/%Y}")
        db.commit()
        flash(request, t("Le {day} est sauté : aucun raid ne sera créé ce jour-là.", day=f"{wanted:%d/%m}"))
    return back(f"/admin/planning/{schedule.id}")


@router.post("/admin/planning/{schedule_id}/supprimer")
def schedule_delete(request: Request, schedule_id: int, user: User = Depends(officer), db: Session = Depends(get_db)):
    schedule = _schedule(db, schedule_id)
    type_id = schedule.type_id
    db.execute(update(Raid).where(Raid.schedule_id == schedule.id).values(schedule_id=None))  # ses raids restent
    audit(db, user, "planning.suppression", f"{schedule.type.name} : {schedules.summary(schedule)}")
    db.delete(schedule)
    db.commit()
    flash(request, t("Planning supprimé. Les raids qu'il avait déjà créés restent."))
    return back(f"/admin/types/{type_id}")


def _channel(value: str) -> str | None:
    """Le salon demandé s'il fait partie de ceux du bot ; sinon rien (le salon par défaut à la création)."""
    return value if value in discord_bot.channels() else None
