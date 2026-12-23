"""Planning automatique : des raids créés et annoncés tout seuls, chaque semaine les jours choisis.

Ce que ce module garantit, et que les tests vérifient :
- un raid naît quand sa date entre dans la fenêtre d'ouverture (`open_days` jours avant le début), jamais après son
  début : une date ratée (serveur arrêté, planning en pause) n'est pas rattrapée une fois passée ;
- chaque date n'est traitée qu'une fois (`ScheduleDate`) : un raid supprimé à la main n'est pas recréé, une date
  sautée reste sautée, et deux passages ne créent jamais deux raids ;
- un raid de ce type déjà créé à la main sur cette instance ce jour-là est repris tel quel, sans doublon ;
- un planning en pause, ou dont le type est archivé, ne crée rien ;
- modifier un planning ne touche que les raids qu'il n'a pas encore créés.
"""

import logging
import secrets
import threading
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .i18n import t
from .models import AuditLog, Raid, RaidSchedule, ScheduleDate

log = logging.getLogger("srplus.schedules")

OPEN_DAYS_MAX = 30
LOCK_HOURS_MAX = 24 * 14
SHORT_DAYS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]


# ---------- Dates ----------

def start_time(schedule: RaidSchedule) -> time:
    try:
        return time.fromisoformat(schedule.start_time)
    except ValueError:
        return time(21, 0)


def start_of(schedule: RaidSchedule, day: date) -> datetime:
    return datetime.combine(day, start_time(schedule))


def next_days(schedule: RaidSchedule, after: date, count: int) -> list[date]:
    """Les `count` prochaines dates du planning à partir de `after` (compris)."""
    days, wanted = [], set(schedule.days)
    if not wanted:
        return days
    day = after
    while len(days) < count:
        if day.weekday() in wanted:
            days.append(day)
        day += timedelta(days=1)
    return days


def due_days(schedule: RaidSchedule, now: datetime) -> list[date]:
    """Les dates dont le raid doit exister maintenant : début à venir, et fenêtre d'ouverture commencée."""
    horizon = now + timedelta(days=schedule.open_days)
    return [day for day in next_days(schedule, now.date(), schedule.open_days + 7)
            if now < start_of(schedule, day) <= horizon]


def preview(schedule: RaidSchedule, now: datetime, count: int = 8) -> list[dict]:
    """Les prochaines dates du planning et ce qu'elles deviennent : créée (avec son raid), sautée, ou à venir."""
    known = {d.day: d for d in schedule.dates}
    rows = []
    for day in next_days(schedule, now.date(), count + 1):
        start = start_of(schedule, day)
        if start <= now:
            continue
        done = known.get(day)
        rows.append({"day": day, "start": start, "opens": start - timedelta(days=schedule.open_days),
                     "skipped": bool(done and done.skipped), "raid_id": done.raid_id if done else None,
                     "raid": done.raid if done else None,
                     "done": bool(done and not done.skipped)})
    return rows[:count]


def summary(schedule: RaidSchedule) -> str:
    """« mer., dim. · 20:30 · annoncé 7 j avant » : le planning en une ligne."""
    days = ", ".join(t(SHORT_DAYS[d]) for d in schedule.days) or t("aucun jour")
    return t("{days} · {hour} · annoncé {n} j avant", days=days, hour=schedule.start_time, n=schedule.open_days)


# ---------- Création des raids ----------

def run(db: Session, now: datetime) -> list[Raid]:
    """Crée les raids dus de tous les plannings actifs et les enregistre. Rend les raids créés, à annoncer."""
    from . import discord_bot
    created: list[Raid] = []
    known_channels = set(discord_bot.channels())  # lu avant toute écriture : il ouvre sa propre session
    schedules = db.scalars(select(RaidSchedule).where(RaidSchedule.paused.is_not(True))
                           .options(selectinload(RaidSchedule.dates), selectinload(RaidSchedule.type),
                                    selectinload(RaidSchedule.instance))).all()
    for schedule in schedules:
        if schedule.type.archived or not schedule.days:
            continue
        known = {d.day for d in schedule.dates}
        for day in due_days(schedule, now):
            if day in known:
                continue
            start = start_of(schedule, day)
            # Un raid de ce type déjà créé à la main ce jour-là sur cette instance : on le reprend, sans doublon.
            raid = db.scalar(select(Raid).where(
                Raid.type_id == schedule.type_id, Raid.instance_id == schedule.instance_id,
                Raid.starts_at >= datetime.combine(day, time.min),
                Raid.starts_at < datetime.combine(day + timedelta(days=1), time.min)).limit(1))
            if raid is None:
                lock = start - timedelta(hours=schedule.lock_hours) if schedule.lock_hours is not None else None
                channel = schedule.channel_id if schedule.channel_id in known_channels else None
                raid = Raid(public_id=secrets.token_urlsafe(6), instance_id=schedule.instance_id,
                            title=schedule.title or schedule.instance.name, starts_at=start, lock_at=lock,
                            note=schedule.note, created_by=None, discord_channel_id=channel, type_id=schedule.type_id,
                            schedule_id=schedule.id)
                db.add(raid)
                db.flush()
                created.append(raid)
                db.add(AuditLog(at=now, username="LootWarden", action="raid.planning",
                                detail=f"{raid.title} {start:%d/%m %H:%M} ({schedule.type.name})"))
            db.add(ScheduleDate(schedule_id=schedule.id, day=day, raid_id=raid.id))
            known.add(day)
    db.commit()
    return created


def run_and_announce(db: Session, now: datetime) -> list[Raid]:
    from . import notify
    created = run(db, now)
    for raid in created:
        notify.raid_announced(raid)
    return created


def start_loop(stop: threading.Event, every: int = 300, first: int = 15) -> threading.Thread:
    """Toutes les cinq minutes, crée les raids dus. Tourne même sans bot Discord : le site les affiche."""
    from .db import session_factory
    from .deps import now_local

    def loop():
        wait = first
        while not stop.wait(wait):
            wait = every
            try:
                with session_factory()() as db:
                    run_and_announce(db, now_local())
            except Exception:
                log.exception("planning automatique")

    thread = threading.Thread(target=loop, name="raid-schedules", daemon=True)
    thread.start()
    return thread


# ---------- Formulaire ----------

def read_form(form, schedule: RaidSchedule) -> list[str]:
    """Reporte le formulaire sur `schedule` (hors base tant qu'il n'est pas ajouté) ; rend les erreurs."""
    errors = []
    schedule.title = " ".join(str(form.get("title", "")).split())[:120]
    schedule.weekdays = ",".join(str(d) for d in sorted({int(v) for v in form.getlist("weekdays")
                                                           if str(v).isdigit() and 0 <= int(v) <= 6}))
    if not schedule.weekdays:
        errors.append(t("Cochez au moins un jour."))
    hour = str(form.get("start_time", ""))
    try:
        schedule.start_time = time.fromisoformat(hour).strftime("%H:%M")
    except ValueError:
        errors.append(t("Heure de début invalide."))
        schedule.start_time = hour[:5]
    try:
        schedule.open_days = int(str(form.get("open_days", "")))
        if not 1 <= schedule.open_days <= OPEN_DAYS_MAX:
            raise ValueError
    except ValueError:
        errors.append(t("Annonce : entre 1 et {max} jours avant le raid.", max=OPEN_DAYS_MAX))
        schedule.open_days = 7
    lock = str(form.get("lock_hours", "")).strip().replace(",", ".")
    try:
        schedule.lock_hours = float(lock) if lock else None
        if schedule.lock_hours is not None and not 0 <= schedule.lock_hours <= LOCK_HOURS_MAX:
            raise ValueError
    except ValueError:
        errors.append(t("Fin des inscriptions : entre 0 et {max} heures avant le début.", max=LOCK_HOURS_MAX))
        schedule.lock_hours = None
    if schedule.lock_hours is not None and schedule.lock_hours >= schedule.open_days * 24:
        errors.append(t("Les inscriptions fermeraient avant même l'annonce du raid : annoncez-le plus tôt ou fermez "
                        "plus tard."))
    schedule.note = str(form.get("note", "")).strip()[:2000]
    return errors
