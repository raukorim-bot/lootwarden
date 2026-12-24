"""Raids : création, roster, réserves, export Gargul, attribution en direct."""

import hashlib
import secrets
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from . import discord_bot, external, gargul, gargul_import, items, loot, notify, raid_types, services
from .config import get_settings
from .db import get_db
from .deps import audit, back, current_user, flash, now_local, officer, render, to_timestamp
from .engine import character_bonuses, raid_bonuses
from .i18n import t
from .models import (
    AWARD_KINDS,
    RAID_STATUS,
    ROLES,
    SIGNUP_STATUS,
    Award,
    Character,
    HardReserve,
    Instance,
    InstanceItem,
    Raid,
    RaidType,
    Reserve,
    Signup,
    User,
)
from .routes_core import loot_by_boss, rules_form_context
from .rules import Rules, effective_rules, raid_type_of, rules_from_form, type_rules

router = APIRouter(prefix="/raids")


def _raid(db: Session, pid: str) -> Raid:
    raid = services.load_raid(db, pid)
    if not raid:
        raise HTTPException(404, t("Raid introuvable."))
    return raid


_set_status = services.set_status


def _parse_dt(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def _channel(value: str) -> str | None:
    """Le salon Discord demandé pour un raid, s'il fait partie de ceux du bot ; sinon rien (salon par défaut)."""
    return value if value in discord_bot.channels() else None


@router.get("")
def raid_list(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    raids = db.scalars(
        select(Raid).order_by(Raid.starts_at.desc()).limit(100)
        .options(selectinload(Raid.instance), selectinload(Raid.signups))
    ).all()
    upcoming = services.open_raids(db)
    done = [r for r in raids if r.status == "done"]
    states = {r.id: services.player_state(db, r, user) for r in upcoming}
    return render(request, "raid_list.html", user, upcoming=upcoming, done=done, states=states)


@router.get("/nouveau")
def raid_new(request: Request, type: str = "", user: User = Depends(officer), db: Session = Depends(get_db)):
    instances = db.scalars(select(Instance).order_by(Instance.size.desc(), Instance.name)).all()
    types = raid_types.all_types(db)
    kind = raid_types.pick(db, type, types)
    # Les raids reviennent chaque semaine : on propose le même soir, la semaine suivant le dernier raid de ce type.
    last = db.scalars(select(Raid).where(Raid.type_id == kind.id).order_by(Raid.starts_at.desc()).limit(1)).first()
    start = lock = None
    if last:
        start = last.starts_at + timedelta(days=7)
        while start < now_local():
            start += timedelta(days=7)
        lock = start - (last.starts_at - last.lock_at) if last.lock_at else None
    days = (start.date() - last.starts_at.date()).days if last else 0
    return render(request, "raid_new.html", user, instances=instances, last=last, start=start, lock=lock, days=days,
                  ms=type_rules(kind).loot_mode == "ms_os", channels=discord_bot.channel_choices(),
                  default_channel=discord_bot.default_channel(), types=types if len(types) > 1 else [], kind=kind,
                  summary=raid_types.summary)


@router.post("/nouveau")
def raid_create(request: Request, instance_id: int = Form(...), title: str = Form(""), starts_at: str = Form(...),
                lock_at: str = Form(""), note: str = Form(""), channel: str = Form(""), type_id: str = Form(""),
                user: User = Depends(officer), db: Session = Depends(get_db)):
    instance = db.get(Instance, instance_id)
    start = _parse_dt(starts_at)
    kind = raid_types.pick(db, type_id)  # un type archivé ou inconnu : le type par défaut
    if not instance or not start:
        flash(request, t("Instance ou date invalide."), "err")
        return back(f"/raids/nouveau?type={kind.id}")
    raid = Raid(public_id=secrets.token_urlsafe(6), instance_id=instance.id, title=title.strip()[:120] or instance.name,
                starts_at=start, lock_at=_parse_dt(lock_at), note=note.strip()[:2000], created_by=user.id,
                discord_channel_id=_channel(channel), type_id=kind.id)
    db.add(raid)
    db.commit()
    notify.raid_announced(raid)
    flash(request, t("Raid créé."))
    return back(f"/raids/{raid.public_id}")


def _loot_of(raid: Raid, groups: list) -> list[tuple[str, list[Award]]]:
    """Les attributions du raid rangées par boss, dans l'ordre de la table de butin."""
    boss_of: dict[int, str] = {}
    for boss, rows in groups:
        for li in rows:
            boss_of.setdefault(li.item_id, boss)
    found: dict[str, list[Award]] = defaultdict(list)
    for a in sorted(raid.awards, key=lambda a: (a.item.name, a.id)):
        found[boss_of.get(a.item_id, "Autres")].append(a)
    order = [boss for boss, _ in groups]
    return sorted(found.items(), key=lambda g: order.index(g[0]) if g[0] in order else len(order))


@router.get("/{pid}")
def raid_detail(request: Request, pid: str, perso: int = 0, proposer: int = 0, tanks: int = -1, heals: int = -1,
                rempl: int = -1, user: User = Depends(current_user), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    rules = effective_rules(db, raid)
    my_ids = {c.id for c in user.characters}
    my_signups = [s for s in raid.signups if s.character_id in my_ids]
    active = next((s for s in my_signups if s.character_id == perso), None)
    if not active and user.is_officer and perso:
        active = next((s for s in raid.signups if s.character_id == perso), None)
    active = active or next((s for s in my_signups if s.status != "declined"), None)

    bonuses = raid_bonuses(db, raid, rules)
    see_all = (user.is_officer or rules.visibility == "public"
               or (rules.visibility == "hidden_until_lock" and raid.status != "open"))
    by_item: dict[int, list[dict]] = defaultdict(list)
    for (char_id, item_id), b in bonuses.items():
        if rules.loot_mode == "ms_os":
            break  # réserves posées avant le passage en MS > OS +1 : elles ne comptent plus, on ne les montre pas
        if see_all or char_id in my_ids:
            character = next(r.character for r in raid.reserves if r.character_id == char_id)
            by_item[item_id].append({"character": character, "tokens": b.tokens, "bonus": b.bonus, "attempts": b.attempts})
    for rows in by_item.values():
        rows.sort(key=lambda r: (-r["bonus"], r["character"].name))

    my_reserves, my_bonus = [], {}
    if active:
        my_reserves = [r.item_id for r in raid.reserves if r.character_id == active.character_id]
        my_bonus = {i: b.bonus for i, b in character_bonuses(db, raid, active.character, rules).items()}
    roster = {key: [s for s in raid.signups if s.role == key and s.status not in ("declined", "out")] for key in ROLES}
    left_out = sorted((s for s in raid.signups if s.status == "out"), key=lambda s: s.character.name)
    tally = Counter(s.status for s in raid.signups)
    declined = [s for s in raid.signups if s.status == "declined"]
    signed_ids = {s.character_id for s in raid.signups}
    others = []
    if user.is_officer:
        others = db.scalars(select(Character).where(Character.id.notin_(signed_ids or {0})).order_by(Character.name)).all()
    groups = loot_by_boss(db, raid.instance)
    usual = services.usual_character(db, user)
    fair = services.participation(db) if user.is_officer else {}
    plan = services.roster_defaults(raid.instance.size)
    plan = {"tanks": tanks if 0 <= tanks <= 40 else plan["tanks"], "heals": heals if 0 <= heals <= 40 else plan["heals"],
            "bench": rempl if 0 <= rempl <= 40 else plan["bench"]}
    proposal = {}
    if proposer and raid.status != "done":  # affichée dans le seul panneau des officiers
        proposal = services.propose_roster(db, raid, plan["tanks"], plan["heals"], plan["bench"])
    busy = {s.character.user_id for s in raid.signups}  # inscrit ou déjà noté absent : il est dans une autre liste
    away = [a for uid, a in services.absences_on(db, raid.starts_at.date()).items() if uid not in busy]
    # Les inscrits le plus souvent écartés (non pris, puis remplaçants) : à prendre en premier.
    owed = sorted((s for s in raid.signups if s.status != "declined" and fair.get(s.character.user_id, {}).get("out")),
                  key=lambda s: (-fair[s.character.user_id]["out"], -fair[s.character.user_id]["bench"], s.character.name))[:8]
    usual_role = services.usual_role(db, usual) if usual else ""
    hard_ids = {h.item_id for h in raid.hard_reserves}
    return render(
        request, "raid_detail.html", user, raid=raid, rules=rules, groups=groups, roster=roster, declined=declined,
        can_raid=services.can_raid(user), not_a_raider=t(services.NOT_A_RAIDER),
        left_out=left_out, tally=tally, fair=fair, owed=owed, plan=plan, proposal=proposal,
        proposed=Counter(proposal.values()), away=sorted(away, key=lambda a: a.user.username.lower()),
        my_signups=my_signups, active=active, my_reserves=my_reserves, my_bonus=my_bonus, by_item=by_item,
        see_all=see_all, hard={h.item_id: h for h in raid.hard_reserves}, others=others,
        can_reserve=(raid.status == "open" or user.is_officer) and rules.loot_mode == "sr",
        ms=rules.loot_mode == "ms_os", plus=services.plus_ones(raid), plus_carried=services.plus_carried(db, raid),
        items={li.item_id: li.item for _, rows in groups for li in rows},
        loot=_loot_of(raid, groups),
        free_chars=[c for c in user.characters if c.id not in signed_ids],
        picker_items={str(i): {"name": it.name, "q": it.quality, "bonus": my_bonus.get(i, 0), "ok": i not in hard_ids}
                      for _, rows in groups for li in rows for i, it in [(li.item_id, li.item)]},
        present_count=sum(1 for s in raid.signups if s.status in ("signed", "confirmed")),
        bot_trouble=discord_bot.trouble_text() if user.is_officer else "",
        channels=discord_bot.channel_choices() if user.is_officer else {}, raid_channel=discord_bot.channel_of(raid),
        untold=sorted((s for s in raid.signups if raid.roster_at and s.status in discord_bot.DECISIONS and s.told != s.status),
                      key=lambda s: s.character.name),
        state=services.player_state(db, raid, user), main_char=usual, usual_role=usual_role,
        memo=services.memory(db, raid, active.character) if active and rules.loot_mode == "sr" else None,
        bot=discord_bot.ready(), missing=sorted(notify._missing(raid), key=lambda s: s.character.name),
        can_remind=(notify.enabled() or discord_bot.ready()) and rules.loot_mode != "ms_os",
    )


def _editable_character(db: Session, user: User, char_id: int) -> Character:
    character = db.get(Character, char_id)
    if not character or (character.user_id != user.id and not user.is_officer):
        raise HTTPException(404)
    return character


@router.post("/{pid}/inscription")
def signup(request: Request, pid: str, character_id: int = Form(...), role: str = Form(""), status: str = Form("signed"),
           note: str = Form(""), user: User = Depends(current_user), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    character = _editable_character(db, user, character_id)
    result = services.sign_up(db, raid, character, user, role=role, status=status, note=note)
    flash(request, result.message, "ok" if result.ok else "err")
    return back(f"/raids/{pid}?perso={character.id}" if result.ok else f"/raids/{pid}")


@router.post("/{pid}/reserves")
def save_reserves(request: Request, pid: str, character_id: int = Form(...), item_ids: list[int] = Form(default=[]),
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    character = _editable_character(db, user, character_id)
    result = services.save_reserves(db, raid, character, user, item_ids)
    flash(request, result.message, "ok" if result.ok else "err")
    return back(f"/raids/{pid}?perso={character.id}#butin")


@router.post("/{pid}/roster")
async def update_roster(request: Request, pid: str, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    form = await request.form()
    for s in list(raid.signups):
        if form.get(f"remove_{s.id}"):
            for r in [r for r in raid.reserves if r.character_id == s.character_id]:
                db.delete(r)
            db.delete(s)
            continue
        if form.get(f"status_{s.id}") in SIGNUP_STATUS:
            s.status = form[f"status_{s.id}"]
        # La réponse du joueur (vient, peut-être, absent) lui appartient : un officier ne la change qu'en la forçant.
        answer = form.get(f"answer_{s.id}")
        if form.get(f"force_{s.id}") and answer in ("present", "tentative", "declined"):
            if answer != "present":
                s.status = answer
            elif s.status in ("tentative", "declined"):
                s.status = "signed"
        # La décision de l'officier (pris, remplaçant, non pris) ne porte que sur un joueur qui a dit venir.
        if form.get(f"decision_{s.id}") in ("signed", "confirmed", "bench", "out") and s.status not in ("tentative", "declined"):
            s.status = form[f"decision_{s.id}"]
        if form.get(f"role_{s.id}") in ROLES:
            s.role = form[f"role_{s.id}"]
        if form.get(f"seen_{s.id}"):
            s.present = form.get(f"present_{s.id}") == "on"
    add_id = form.get("add_character")
    if add_id and str(add_id).isdigit():
        character = db.get(Character, int(add_id))
        if character and not any(s.character_id == character.id for s in raid.signups):
            db.add(Signup(raid_id=raid.id, character_id=character.id, role=character.role, status="confirmed"))
    db.commit()
    notify.raid_touched(raid)
    flash(request, t("Roster mis à jour."))
    return back(f"/raids/{pid}#roster")


@router.post("/{pid}/roster/boucler")
def roster_lock(request: Request, pid: str, rest: str = Form("confirmed"), user: User = Depends(officer),
                db: Session = Depends(get_db)):
    """Arrête le roster : pris, remplaçants, non pris. Les joueurs ne peuvent plus s'inscrire eux-mêmes."""
    raid = _raid(db, pid)
    if raid.status == "done":
        flash(request, t("Ce raid est terminé."), "err")
        return back(f"/raids/{pid}")
    count = services.lock_roster(db, raid, rest)
    audit(db, user, "raid.roster", t("{raid} : roster bouclé", raid=raid.title))
    db.commit()
    notify.dispatch_for(raid, notify.roster_locked(raid))
    notify.raid_touched(raid)
    discord_bot.later(discord_bot.tell_decisions, raid.id)
    flash(request, t("Roster bouclé : {confirmed} pris, {bench} remplaçant(s), {out} non pris.",
                     confirmed=count['confirmed'], bench=count['bench'], out=count['out']))
    return back(f"/raids/{pid}#gestion")


@router.post("/{pid}/roster/prevenir")
def roster_tell(request: Request, pid: str, user: User = Depends(officer), db: Session = Depends(get_db)):
    """Après le bouclage : écrit en privé aux joueurs dont la décision a changé depuis."""
    raid = _raid(db, pid)
    if not raid.roster_at or raid.status == "done":
        flash(request, t("Le roster de ce raid n'est pas bouclé."), "err")
    else:
        discord_bot.later(discord_bot.tell_decisions, raid.id)
        flash(request, t("Les joueurs dont la décision a changé sont prévenus en privé."))
    return back(f"/raids/{pid}#composer")


@router.post("/{pid}/roster/rouvrir")
def roster_unlock(request: Request, pid: str, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    services.unlock_roster(raid)
    audit(db, user, "raid.roster", t("{raid} : roster rouvert", raid=raid.title))
    db.commit()
    notify.raid_touched(raid)
    flash(request, t("Inscriptions rouvertes. Les décisions déjà prises restent."))
    return back(f"/raids/{pid}#gestion")


@router.post("/{pid}/statut")
def set_status(request: Request, pid: str, status: str = Form(...), then: str = Form(""),
               user: User = Depends(officer), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    if status not in RAID_STATUS:
        raise HTTPException(400)
    if status == "open" and raid.lock_at and now_local() >= raid.lock_at:
        raid.lock_at = None  # sinon le raid se reverrouillerait aussitôt
    changed = _set_status(db, raid, status)
    audit(db, user, "raid.statut", f"{raid.title} : {RAID_STATUS[status]}")
    db.commit()
    if changed:
        services.status_changed(raid)
    flash(request, f"Raid : {RAID_STATUS[status].lower()}.")
    return back(f"/raids/{pid}/direct" if then == "direct" else f"/raids/{pid}")


@router.post("/{pid}/modifier")
def raid_edit(request: Request, pid: str, title: str = Form(""), starts_at: str = Form(""), lock_at: str = Form(""),
              note: str = Form(""), channel: str = Form(""), user: User = Depends(officer),
              db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    raid.title = title.strip()[:120] or raid.title
    raid.starts_at = _parse_dt(starts_at) or raid.starts_at
    raid.lock_at = _parse_dt(lock_at)
    raid.note = note.strip()[:2000]
    left = None
    target = _channel(channel)
    if target and target != discord_bot.channel_of(raid):
        # Changement de salon : l'annonce et tous les messages du raid quittent l'ancien et sont reposés dans le nouveau.
        left = (raid.discord_channel_id, raid.discord_message_id, raid.discord_notes)
        raid.discord_channel_id, raid.discord_message_id, raid.discord_notes = target, None, None
        audit(db, user, "raid.salon", f"{raid.title} : {discord_bot.channel_choices().get(target, target)}")
    db.commit()
    if left and discord_bot.can_announce():
        discord_bot.later(discord_bot.move, raid.id, *left)
    else:
        notify.raid_touched(raid)
    flash(request, t("Raid mis à jour."))
    return back(f"/raids/{pid}")


@router.post("/{pid}/supprimer")
def raid_delete(request: Request, pid: str, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    if raid.awards:
        flash(request, t("Ce raid a des attributions : retirez-les avant de le supprimer."), "err")
        return back(f"/raids/{pid}")
    audit(db, user, "raid.suppression", raid.title)
    posted = (raid.discord_channel_id, raid.discord_message_id, raid.discord_notes,
              tuple((m.channel_id, m.message_id) for m in raid.messages))
    db.delete(raid)
    db.commit()
    if (posted[0] and any(posted[1:3]) or posted[3]) and discord_bot.ready():
        discord_bot.later(discord_bot.unpublish, *posted)
    flash(request, t("Raid supprimé."))
    return back("/raids")


@router.post("/{pid}/rappel")
def raid_remind(request: Request, pid: str, user: User = Depends(officer), db: Session = Depends(get_db)):
    """Rappel Discord envoyé à la main par un officier."""
    raid = _raid(db, pid)
    if not (notify.enabled() or discord_bot.ready()):
        flash(request, t("Discord n'est pas branché : il faut le bot (DISCORD_BOT_TOKEN) ou un webhook."), "err")
    elif effective_rules(db, raid).loot_mode == "ms_os":
        flash(request, t("Raid en MS > OS +1 : pas de réserve, donc pas de rappel."), "err")
    elif raid.status != "open":
        flash(request, t("Les réserves de ce raid ne sont plus ouvertes."), "err")
    else:
        raid.reminded_at = now_local()
        audit(db, user, "raid.rappel", raid.title)
        db.commit()
        notify.send_reminder(raid)
        flash(request, t("Rappel envoyé sur Discord."))
    return back(f"/raids/{pid}")


@router.post("/en-masse")
def raid_bulk_create(request: Request, days: list[str] = Form(default=[]), instance_id: int = Form(...),
                     hour: str = Form("21:00"), lock_hours: str = Form(""), title: str = Form(""), note: str = Form(""),
                     channel: str = Form(""), type_id: str = Form(""), user: User = Depends(officer),
                     db: Session = Depends(get_db)):
    """Un raid par jour coché sur le calendrier, tous du même type, à la même heure et avec le même verrouillage."""
    picked = []
    for value in days:
        try:
            picked.append(date.fromisoformat(value))
        except ValueError:
            continue
    try:
        start_hour = time.fromisoformat(hour)
    except ValueError:
        start_hour = None
    try:
        lock = max(0.0, min(float(lock_hours.replace(",", ".")), 24 * 14)) if lock_hours.strip() else None
    except ValueError:
        lock = None
    instance = db.get(Instance, instance_id)
    month = f"{picked[0]:%Y-%m}" if picked else ""
    if not instance or not start_hour or not picked:
        flash(request, t("Cochez au moins un jour, et donnez une instance et une heure."), "err")
        return back(f"/calendrier?mois={month}&choisir=1" if month else "/calendrier?choisir=1")
    if len(set(picked)) > services.BULK_MAX:
        flash(request, t("{n} jours au plus à la fois.", n=services.BULK_MAX), "err")
        return back(f"/calendrier?mois={month}&choisir=1")
    created, skipped = services.create_raids(db, user, picked, instance, start_hour, lock, title, note,
                                             _channel(channel), raid_types.pick(db, type_id))
    if created:
        audit(db, user, "raid.bulk", f"{len(created)} raid(s) : {', '.join(f'{r.starts_at:%d/%m}' for r in created)}")
    db.commit()
    for raid in created:
        notify.raid_announced(raid)
    message = t("{n} raid(s) créé(s).", n=len(created))
    if skipped:
        message += " " + t("Jours sautés (passés ou déjà pris sur cette instance) : {days}.",
                           days=", ".join(f"{d:%d/%m}" for d in skipped))
    flash(request, message, "ok" if created else "err")
    return back(f"/calendrier?mois={month}")


@router.post("/{pid}/dupliquer")
def raid_duplicate(request: Request, pid: str, days: int = Form(7), copy_roster: str = Form(""),
                   copy_reserves: str = Form(""), user: User = Depends(officer), db: Session = Depends(get_db)):
    """Recrée le raid N jours plus tard, avec au choix le roster et les réserves."""
    raid = _raid(db, pid)
    delta = timedelta(days=max(1, min(days, 365)))
    copy = Raid(public_id=secrets.token_urlsafe(6), instance_id=raid.instance_id, title=raid.title, note=raid.note,
                starts_at=raid.starts_at + delta, lock_at=raid.lock_at + delta if raid.lock_at else None,
                rules=raid.rules if raid.custom_rules else None, custom_rules=raid.custom_rules, created_by=user.id,
                discord_channel_id=_channel(raid.discord_channel_id or ""),  # même salon que l'original
                type_id=raid_types.pick(db, raid.type_id).id)  # même type, sauf s'il est archivé depuis
    db.add(copy)
    db.flush()
    kept = set()
    if copy_roster or copy_reserves:
        away = services.absences_on(db, copy.starts_at.date())  # un absent annoncé n'est pas réinscrit d'office
        for s in raid.signups:
            if s.status != "declined" and s.character.user_id not in away:
                db.add(Signup(raid_id=copy.id, character_id=s.character_id, role=s.role, status="signed"))
                kept.add(s.character_id)
    if copy_reserves:
        won = {(a.character_id, a.item_id) for a in raid.awards}
        hard = {h.item_id for h in raid.hard_reserves}
        for r in raid.reserves:
            # Un objet déjà obtenu n'est pas réservé de nouveau.
            if r.character_id in kept and (r.character_id, r.item_id) not in won and r.item_id not in hard:
                db.add(Reserve(raid_id=copy.id, character_id=r.character_id, item_id=r.item_id))
    for h in raid.hard_reserves:
        db.add(HardReserve(raid_id=copy.id, item_id=h.item_id, for_name=h.for_name, note=h.note))
    audit(db, user, "raid.duplication", f"{raid.title} -> {copy.starts_at:%d/%m/%Y}")
    db.commit()
    notify.raid_announced(copy)
    flash(request, t("Raid dupliqué : vérifiez la date et le roster."))
    return back(f"/raids/{copy.public_id}")


@router.post("/{pid}/reserve-ferme")
def hard_reserve(request: Request, pid: str, item_id: int = Form(...), for_name: str = Form(""), note: str = Form(""),
                 remove: str = Form(""), user: User = Depends(officer), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    existing = next((h for h in raid.hard_reserves if h.item_id == item_id), None)
    if remove:
        if existing:
            db.delete(existing)
    elif not existing:
        if not db.scalar(select(InstanceItem.id).where(InstanceItem.instance_id == raid.instance_id,
                                                       InstanceItem.item_id == item_id)):
            raise HTTPException(400, t("Objet hors de la table de butin."))
        db.add(HardReserve(raid_id=raid.id, item_id=item_id, for_name=for_name.strip()[:64], note=note.strip()[:200]))
        for r in [r for r in raid.reserves if r.item_id == item_id]:
            db.delete(r)
    db.commit()
    notify.raid_touched(raid)
    flash(request, t("Réserves fermes mises à jour."))
    return back(f"/raids/{pid}#butin")


@router.get("/{pid}/regles")
def raid_rules(request: Request, pid: str, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    types = raid_types.all_types(db)
    current = raid_type_of(db, raid)
    return render(request, "raid_rules.html", user, raid=raid, current_type=current, summary=raid_types.summary,
                  types=types if len(types) > 1 or (current and current.archived) else [],
                  **rules_form_context(effective_rules(db, raid)))


@router.post("/{pid}/regles")
async def raid_rules_save(request: Request, pid: str, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    form = await request.form()
    if form.get("reset"):
        raid.rules = None if raid.status == "open" else type_rules(raid_type_of(db, raid)).model_dump()
        raid.custom_rules = False
        audit(db, user, "raid.regles", t("{raid} : retour aux règles de son type", raid=raid.title))
        flash(request, t("Ce raid suit de nouveau les règles de son type."))
    else:
        try:
            raid.rules = rules_from_form(form).model_dump()
        except (ValidationError, ValueError):
            flash(request, t("Une valeur est hors limites : rien n'a été enregistré."), "err")
            return back(f"/raids/{pid}/regles")
        raid.custom_rules = True
        audit(db, user, "raid.regles", t("{raid} : règles propres", raid=raid.title))
        flash(request, t("Règles propres à ce raid enregistrées."))
    db.commit()
    notify.raid_touched(raid)  # MS > OS +1 ou SR+ : l'annonce ne propose pas les mêmes boutons
    return back(f"/raids/{pid}")


@router.post("/{pid}/type")
def raid_change_type(request: Request, pid: str, type_id: int = Form(...), user: User = Depends(officer),
                     db: Session = Depends(get_db)):
    """Change le type d'un raid ouvert. Ensuite il ne change plus : un raid verrouillé écrit l'historique de son type."""
    raid = _raid(db, pid)
    kind = db.get(RaidType, type_id)
    if raid.status != "open":
        flash(request, t("Le type d'un raid verrouillé ou terminé ne change plus : il compte déjà dans le suivi de "
                         "son type."), "err")
        return back(f"/raids/{pid}/regles")
    if not kind or kind.archived:
        flash(request, t("Ce type de raid n'est pas proposé."), "err")
        return back(f"/raids/{pid}/regles")
    if kind.id != raid.type_id:
        before = raid_types.label(raid_type_of(db, raid))
        raid.type_id, raid.type = kind.id, kind
        audit(db, user, "raid.type", f"{raid.title} : {before} -> {raid_types.label(kind)}")
        db.commit()
        notify.raid_touched(raid)
        flash(request, t("« {raid} » est maintenant un raid « {type} ».", raid=raid.title, type=kind.name)
              + (" " + t("Il garde ses règles propres.") if raid.custom_rules else ""))
    return back(f"/raids/{pid}")


def _gargul_string(db: Session, raid: Raid, rules: Rules) -> tuple[str, dict]:
    bonuses = raid_bonuses(db, raid, rules)
    players: dict[int, gargul.Player] = {}
    active = {s.character_id for s in raid.signups if s.status not in ("declined", "out")}
    for r in sorted(raid.reserves, key=lambda r: r.id):
        if r.character_id not in active:
            continue
        p = players.setdefault(r.character_id, gargul.Player(r.character.name, r.character.wow_class, []))
        p.items.append(r.item_id)
        p.bonuses[r.item_id] = bonuses[(r.character_id, r.item_id)].bonus
        p.item_names[r.item_id] = r.item.name
    payload = gargul.build_payload(
        raid_id=raid.public_id, url=f"{get_settings().public_url.rstrip('/')}/raids/{raid.public_id}",
        starts_at=to_timestamp(raid.starts_at), created_at=to_timestamp(now_local()),
        hidden=rules.visibility != "public", players=sorted(players.values(), key=lambda p: p.name),
        hard_reserves=[{"id": h.item_id, "for": h.for_name, "note": h.note} for h in raid.hard_reserves],
        consumed_on_use=rules.gargul_consumed_on_use,
    )
    return gargul.encode(payload), payload


@router.get("/{pid}/gargul")
def gargul_export(request: Request, pid: str, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    rules = effective_rules(db, raid)
    data, payload = _gargul_string(db, raid, rules)
    split = [p for p in payload["softreserves"] if "SR+" in p["note"]
             and p["name"] not in {b["name"] for b in payload["bonusrolls"]}]
    return render(request, "raid_gargul.html", user, raid=raid, data=data, payload=payload, split=split, rules=rules,
                  tokens=sum(len(p["items"]) for p in payload["softreserves"]))


@router.get("/{pid}/direct")
def live(request: Request, pid: str, objet: int = 0, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    rules = effective_rules(db, raid)
    groups = loot_by_boss(db, raid.instance)
    table = {li.item_id: li.item for _, rows in groups for li in rows}
    bonuses = raid_bonuses(db, raid, rules)
    reserved_counts = Counter(item_id for (_, item_id) in bonuses)
    rows = []
    if objet in table:
        names = {r.character_id: r.character for r in raid.reserves}
        status = {s.character_id: s for s in raid.signups}
        for (char_id, item_id), b in bonuses.items():
            if item_id == objet:
                s = status.get(char_id)
                rows.append({"character": names[char_id], "bonus": b.bonus, "attempts": b.attempts, "tokens": b.tokens,
                             "here": bool(s and s.status in ("signed", "confirmed") and s.present is not False)})
        rows.sort(key=lambda r: (-r["bonus"], r["character"].name))
    roster = sorted((s.character for s in raid.signups if s.status not in ("declined", "out")), key=lambda c: c.name)
    plus = services.plus_ones(raid)
    if rules.loot_mode == "ms_os" and objet in table:
        # Sans réserve : tout le roster peut prétendre à l'objet ; ceux qui n'ont encore rien eu passent d'abord.
        rows = [{"character": c, "plus": plus[c.id]} for c in roster
                if not table[objet].class_keys or c.wow_class in table[objet].class_keys]
        rows.sort(key=lambda r: (r["plus"], r["character"].name))
    awards = sorted(raid.awards, key=lambda a: a.created_at, reverse=True)
    awarded: dict[int, list[str]] = defaultdict(list)
    for a in reversed(awards):
        awarded[a.item_id].append(a.character.name)
    chosen = table.get(objet)
    if chosen:
        items.refresh(db, chosen)  # sa fiche s'affiche en grand à côté des jets
    return render(request, "raid_live.html", user, raid=raid, rules=rules, groups=groups, item=chosen,
                  tip=items.describe(chosen) if chosen else None, awarded=awarded,
                  rows=rows, roster=roster, people=_people(db, raid), awards=awards, reserved_counts=reserved_counts,
                  ms=rules.loot_mode == "ms_os", plus=plus, plus_carried=services.plus_carried(db, raid),
                  hard={h.item_id: h for h in raid.hard_reserves})


@router.post("/{pid}/attribuer")
def award(request: Request, pid: str, item_id: int = Form(...), character_id: int = Form(...), kind: str = Form("sr"),
          roll: str = Form(""), user: User = Depends(officer), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    character = db.get(Character, character_id)
    if not character or kind not in AWARD_KINDS:
        raise HTTPException(400)
    if not db.scalar(select(InstanceItem.id).where(InstanceItem.instance_id == raid.instance_id,
                                                   InstanceItem.item_id == item_id)):
        raise HTTPException(400, t("Objet hors de la table de butin."))
    bonus = 0
    if kind == "sr" and effective_rules(db, raid).loot_mode == "ms_os":
        flash(request, t("Ce raid se joue en MS > OS +1 : attribuez en spé principale ou secondaire."), "err")
        return back(f"/raids/{pid}/direct?objet={item_id}")
    if kind == "sr":
        found = raid_bonuses(db, raid, effective_rules(db, raid)).get((character.id, item_id))
        if not found:
            flash(request, t("{character} n'a pas réservé cet objet.", character=character.name), "err")
            return back(f"/raids/{pid}/direct?objet={item_id}")
        bonus = found.bonus
    db.add(Award(raid_id=raid.id, item_id=item_id, character_id=character.id, kind=kind, bonus=bonus,
                 roll=int(roll) if roll.strip().isdigit() and len(roll.strip()) <= 5 else None,
                 by_user_id=user.id))
    audit(db, user, "butin.attribution", t("{raid} : objet {item_id} à {character} (bonus {bonus})",
                                           raid=raid.title, item_id=item_id, character=character.name, bonus=bonus))
    db.commit()
    flash(request, t("Attribué à {character}.", character=character.name))
    return back(f"/raids/{pid}/direct")


def _people(db: Session, raid: Raid) -> dict[str, list[Character]]:
    """Les personnages qu'un officier peut désigner comme gagnants : les inscrits d'abord, puis tous les autres."""
    signed = {s.character_id for s in raid.signups}
    everyone = db.scalars(select(Character).order_by(Character.name)).all()
    return {"signed": [c for c in everyone if c.id in signed], "others": [c for c in everyone if c.id not in signed]}


LOOKUPS = 20  # objets inconnus du site demandés à ForeverDB, au plus, pour un même export


def _find_winner(db: Session, signed: dict[str, Character], winner: str) -> Character | None:
    """« Nom-Royaume » ou « Prénom-Nom » : on essaie le nom entier, puis sans son dernier morceau."""
    parts = external.character_slug(winner).split("-")
    while parts:
        key = "-".join(parts)
        if character := signed.get(key) or db.scalar(select(Character).where(Character.name_key == key)):
            return character
        parts.pop()
    # Nom inconnu, mais qu'un officier a déjà rattaché à un personnage lors d'un import précédent.
    known = db.scalar(select(Award).where(Award.gargul_name == winner).order_by(Award.id.desc()).limit(1))
    return known.character if known else None


def _same_line(award: Award, row: dict) -> bool:
    return award.gargul_key == row["key"]


def _same_gift(award: Award, row: dict) -> bool:
    return bool(row["character"]) and (award.character_id, award.item_id) == (row["character"].id, row["item"].id)


def _import_plan(db: Session, raid: Raid, text: str, all_days: bool, choices: dict | None = None) -> dict:
    """Ce que l'export Gargul collé ferait : une ligne par attribution, avec ce qui en serait fait et pourquoi.

    `choices` : ce que l'officier a coché et corrigé dans l'aperçu (`take_N`, `char_N`, `kind_N` ; `seen_N` dit que la
    ligne N lui a été montrée). Ligne `locked` : rien à décider ; `missing` : il faut choisir un gagnant.
    """
    choices = choices or {}
    lines, unread = gargul_import.parse(text)
    table = {li.item_id: li.item for li in db.scalars(
        select(InstanceItem).where(InstanceItem.instance_id == raid.instance_id).options(selectinload(InstanceItem.item)))}
    signed = {s.character.name_key: s.character for s in raid.signups}
    rules = effective_rules(db, raid)
    bonuses = raid_bonuses(db, raid, rules) if rules.loot_mode == "sr" else {}
    days = {raid.starts_at.date(), (raid.starts_at + timedelta(days=1)).date()}  # un raid peut passer minuit
    rows, lookups = [], 0
    for n, line in enumerate(lines):
        row = {"n": n, "line": line, "item": None, "character": None, "kind": "", "bonus": 0, "skip": "", "locked": True,
               "missing": False, "take": False, "added": False, "can_sr": False, "done": False, "other_day": False,
               "key": f"{line.item_id}|{line.winner.lower()}|{line.day or ''}"}
        rows.append(row)
        item_id = line.item_id if line.item_id in table else gargul_import.ALIASES.get(line.item_id, 0)
        row["item"] = table.get(item_id)
        if line.winner == gargul_import.DISENCHANTED:
            row["skip"] = t("désenchanté")
            continue
        row["character"] = _find_winner(db, signed, line.winner)
        if line.day and line.day not in days and not all_days:
            row["skip"], row["other_day"] = t("autre jour ({day:%d/%m})", day=line.day), True
            continue
        if not row["item"] and lookups < LOOKUPS:
            lookups += 1
            row["item"], row["added"] = items.ensure(db, line.item_id), True
        if not row["item"]:
            row["skip"] = t("objet hors de la table de butin")
            continue
        row["locked"] = False

    # Déjà enregistré ? D'abord les attributions venues de la même ligne d'export (même corrigées depuis), puis celles
    # du même objet au même personnage. Chaque attribution ne répond que d'une ligne.
    left = list(raid.awards)
    for same in (_same_line, _same_gift):
        for row in rows:
            if not row["locked"] and (found := next((a for a in left if same(a, row)), None)):
                left.remove(found)
                row.update(locked=True, done=True, skip=t("déjà attribué"), character=found.character)

    people = {c.id: c for group in _people(db, raid).values() for c in group}
    for row in rows:
        if row["locked"]:
            continue
        n = row["n"]
        seen = f"seen_{n}" in choices
        row["take"] = f"take_{n}" in choices if seen else not (row["added"] and row["item"].quality < 3)
        if seen:
            chosen = str(choices.get(f"char_{n}") or "")
            row["character"] = people.get(int(chosen)) if chosen.isdigit() else None
        found = bonuses.get((row["character"].id, row["item"].id)) if row["character"] else None
        row["can_sr"] = bool(found)
        row["kind"] = "sr" if found else ("os" if row["line"].offspec else "ms")
        wanted = choices.get(f"kind_{n}") if seen else None
        if wanted in AWARD_KINDS and (wanted != "sr" or found):
            row["kind"] = wanted
        row["bonus"] = found.bonus if found and row["kind"] == "sr" else 0
        if not row["take"]:
            row["skip"] = t("décoché") if seen else t("hors de la table de butin, qualité inférieure à rare")
        elif not row["character"]:
            row["skip"], row["missing"] = t("personnage inconnu du site"), True
    return {"rows": rows, "unread": unread, "todo": [r for r in rows if not r["skip"]],
            "to_fix": sum(r["missing"] for r in rows), "done": sum(r["done"] for r in rows),
            "aside": sum(1 for r in rows if r["skip"] and not r["missing"] and not r["done"]),
            "other_days": any(r["other_day"] for r in rows)}


async def _raw_form(request: Request) -> dict:
    return dict(await request.form())


@router.get("/{pid}/import-gargul")
def gargul_import_form(request: Request, pid: str, user: User = Depends(officer), db: Session = Depends(get_db)):
    return render(request, "raid_import.html", user, raid=_raid(db, pid), plan=None, text="", all_days=False)


@router.post("/{pid}/import-gargul")
def gargul_import_run(request: Request, pid: str, text: str = Form(""), all_days: str = Form(""), apply: str = Form(""),
                      digest: str = Form(""), form: dict = Depends(_raw_form), user: User = Depends(officer),
                      db: Session = Depends(get_db)):
    """Premier envoi : aperçu, rien n'est attribué. Second (apply) : les attributions cochées sont créées."""
    raid = _raid(db, pid)
    text = text[:200_000]
    # Les corrections portent sur des numéros de ligne : elles ne valent que pour le texte qui a été montré.
    shown = hashlib.sha256(f"{bool(all_days)}|{' '.join(text.split())}".encode()).hexdigest()[:24]
    changed = bool(digest) and digest != shown
    plan = _import_plan(db, raid, text, bool(all_days), {} if changed else form)
    if not apply or changed:
        if apply:
            flash(request, t("Le texte collé a changé depuis l'aperçu : vérifiez-le de nouveau avant d'enregistrer."), "warn")
        return render(request, "raid_import.html", user, raid=raid, plan=plan, text=text, all_days=bool(all_days),
                      digest=shown, people=_people(db, raid))
    new = {r["item"].id: r["item"] for r in plan["todo"] if r["added"]}
    if new:
        loot.upsert_loot(db, raid.instance, [{"id": i.id, "name": i.name, "quality": i.quality} for i in new.values()],
                         manual=True)
    for row in plan["todo"]:
        db.add(Award(raid_id=raid.id, item_id=row["item"].id, character_id=row["character"].id, kind=row["kind"],
                     bonus=row["bonus"], by_user_id=user.id, gargul_key=row["key"], gargul_name=row["line"].winner))
    if plan["todo"]:
        audit(db, user, "butin.import", t("{raid} : {todo} attribution(s) lues dans l'export Gargul",
                                          raid=raid.title, todo=len(plan['todo'])))
    db.commit()
    skipped = len(plan["rows"]) - len(plan["todo"])
    flash(request, t("{todo} attribution(s) importée(s) de Gargul", todo=len(plan['todo']))
                   + (t(", {skipped} ligne(s) laissée(s) de côté.", skipped=skipped) if skipped else "."),
          "ok" if plan["todo"] else "warn")
    return back(f"/raids/{pid}#gagne")


@router.post("/{pid}/attribution/{award_id}/modifier")
def edit_award(request: Request, pid: str, award_id: int, character_id: int = Form(...), kind: str = Form(...),
               user: User = Depends(officer), db: Session = Depends(get_db)):
    """Corrige le gagnant ou le type d'une attribution, sans la retirer puis la ressaisir."""
    raid = _raid(db, pid)
    entry, character = db.get(Award, award_id), db.get(Character, character_id)
    if not entry or entry.raid_id != raid.id or not character or kind not in AWARD_KINDS:
        raise HTTPException(400)
    bonus = 0
    if kind == "sr":
        rules = effective_rules(db, raid)
        found = raid_bonuses(db, raid, rules).get((character.id, entry.item_id)) if rules.loot_mode == "sr" else None
        if not found:
            flash(request, t("{character} n'a pas réservé cet objet.", character=character.name), "err")
            return back(f"/raids/{pid}/direct#attributions")
        bonus = found.bonus
    audit(db, user, "butin.correction", t("{raid} : {item}, {before} → {after}", raid=raid.title, item=entry.item.name,
                                          before=f"{entry.character.name} ({AWARD_KINDS[entry.kind]})",
                                          after=f"{character.name} ({AWARD_KINDS[kind]})"))
    entry.character_id, entry.kind, entry.bonus = character.id, kind, bonus
    db.commit()
    flash(request, t("Attribution corrigée."))
    return back(f"/raids/{pid}/direct#attributions")


@router.post("/{pid}/attribution/{award_id}/retirer")
def remove_award(request: Request, pid: str, award_id: int, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid = _raid(db, pid)
    entry = db.get(Award, award_id)
    if entry and entry.raid_id == raid.id:
        audit(db, user, "butin.retrait", t("{raid} : objet {item_id} repris à {character}",
                                           raid=raid.title, item_id=entry.item_id, character=entry.character.name))
        db.delete(entry)
        db.commit()
        flash(request, t("Attribution retirée."))
    return back(f"/raids/{pid}/direct")
