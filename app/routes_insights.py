"""Pages de suivi : calendrier (et son flux), fiche de joueur, liste de souhaits, tableau de bord, bilan de raid."""

import secrets

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import insights, services
from .config import get_settings
from .db import get_db
from .deps import back, current_user, flash, now_local, officer, render
from .i18n import t
from .models import Character, InstanceItem, User
from .rules import effective_rules, guild_rules

router = APIRouter()


# ---------- Calendrier ----------

@router.get("/calendrier")
def calendar_page(request: Request, mois: str = "", choisir: int = 0, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    today = now_local().date()
    year, month = today.year, today.month
    parts = mois.split("-")
    if len(parts) == 2 and all(p.isdigit() for p in parts) and 2000 <= int(parts[0]) <= 2100 and 1 <= int(parts[1]) <= 12:
        year, month = int(parts[0]), int(parts[1])
    feed = ""
    if user.calendar_token:
        feed = f"{get_settings().public_url.rstrip('/')}/calendrier.ics?cle={user.calendar_token}"
    bulk = services.bulk_defaults(db) if choisir and user.is_officer else None
    return render(request, "calendar.html", user, view=insights.month_view(db, year, month, user), today=today,
                  feed=feed, weekdays=insights.WEEKDAYS, bulk=bulk)


@router.post("/calendrier/lien")
def calendar_link(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Crée (ou remplace) l'adresse secrète du flux : l'ancienne cesse de répondre."""
    user.calendar_token = secrets.token_urlsafe(24)
    db.commit()
    flash(request, t("Adresse d'abonnement prête : collez-la dans votre agenda."))
    return back("/calendrier#abonnement")


@router.get("/calendrier.ics")
def calendar_feed(cle: str = "", db: Session = Depends(get_db)):
    """Flux lu par un agenda, sans connexion : la clé dans l'adresse tient lieu d'identité."""
    owner = db.scalar(select(User).where(User.calendar_token == cle)) if len(cle) >= 20 else None
    if not owner or owner.role == "blocked":
        raise HTTPException(404)
    return PlainTextResponse(insights.ics_feed(db, owner, now_local()), media_type="text/calendar; charset=utf-8")


# ---------- Fiche de joueur ----------

@router.get("/joueurs/{user_id}")
def player_page(request: Request, user_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    player = db.get(User, user_id)
    if not player:
        raise HTTPException(404)
    own = player.id == user.id
    # Les bonus suivent la règle de visibilité des réserves : publics, ou réservés au joueur et aux officiers.
    see_bonus = own or user.is_officer or guild_rules(db).visibility == "public"
    return render(request, "player.html", user, player=player, own=own, record=insights.player_record(db, player),
                  bonuses=services.user_bonuses(db, player) if see_bonus and player.characters else [],
                  see_bonus=see_bonus, wishes=insights.wishes_of(db, {c.id for c in player.characters}),
                  verdicts=insights.VERDICTS)


@router.get("/moi")
def my_page(user: User = Depends(current_user)):
    return back(f"/joueurs/{user.id}")


# ---------- Liste de souhaits ----------

@router.post("/souhaits")
def wish(request: Request, character_id: int = Form(...), item_id: int = Form(...), on: str = Form(""),
         next_url: str = Form("/moi"), user: User = Depends(current_user), db: Session = Depends(get_db)):
    character = db.get(Character, character_id)
    if not character or character.user_id != user.id:
        raise HTTPException(404)
    if on and not db.scalar(select(InstanceItem.id).where(InstanceItem.item_id == item_id)):
        raise HTTPException(400, t("Objet hors des tables de butin."))
    insights.toggle_wish(db, character, item_id, bool(on))
    flash(request, t("Ajouté à vos souhaits.") if on else t("Retiré de vos souhaits."))
    return back(next_url if next_url.startswith("/") and not next_url.startswith("//") else "/moi")


# ---------- Tableau de bord ----------

@router.get("/admin/tableau")
def guild_dashboard(request: Request, user: User = Depends(officer), db: Session = Depends(get_db)):
    return render(request, "dashboard.html", user, d=insights.dashboard(db), verdicts=insights.VERDICTS)


# ---------- Bilan d'un raid ----------

@router.get("/raids/{pid}/bilan")
def raid_report(request: Request, pid: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    raid = services.load_raid(db, pid)
    if not raid:
        raise HTTPException(404)
    if raid.status != "done":
        flash(request, t("Le bilan paraît quand le raid est terminé."), "warn")
        return back(f"/raids/{pid}")
    rules = effective_rules(db, raid)
    report = insights.raid_report(db, raid, rules)
    if not (user.is_officer or rules.visibility != "officers"):
        mine = {c.id for c in user.characters}
        report["changes"] = [c for c in report["changes"] if c["character"].id in mine]
    return render(request, "raid_report.html", user, raid=raid, report=report, verdicts=insights.VERDICTS,
                  users={s.character_id: s.character.user_id for s in raid.signups})
