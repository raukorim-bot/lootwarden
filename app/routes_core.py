"""Connexion, accueil, personnages, tables de butin, historique, réglages, membres."""

import logging
import re
import secrets
import time
from datetime import date, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from . import charter, discord_bot, external, items, loot, services, verif
from .config import get_settings
from .db import get_db
from .deps import admin, audit, back, current_user, flash, now_local, officer, optional_user, render
from .i18n import t
from .models import (
    CLASSES,
    ROLES,
    USER_ROLES,
    Absence,
    Adjustment,
    Award,
    Character,
    Instance,
    InstanceItem,
    Item,
    Raid,
    Signup,
    User,
)
from .rules import FIELDS, Rules, field_bounds, field_kind, guild_rules

router = APIRouter()

log = logging.getLogger("srplus.auth")


# ---------- Connexion ----------

def _login(request: Request, db: Session, identity: dict) -> User:
    user = services.upsert_user(db, {"avatar": "", "roles": set(), **identity})
    request.session.clear()
    request.session["uid"] = user.id
    request.session["login_at"] = int(time.time())
    return user


def _ask_browser_check(request: Request, then: str):
    """Renvoie à l'accueil, où `verif.js` obtient le jeton puis reprend l'action demandée."""
    request.session["verif_next"] = then
    return back("/")


@router.post("/verif", status_code=204, include_in_schema=False)
def browser_token(request: Request) -> Response:
    response = Response(status_code=204)
    if request.headers.get("x-verif") != "1":
        return response
    response.set_cookie(
        verif.COOKIE, verif.new_token(), max_age=verif.MAX_AGE, path="/", samesite="lax",
        # Lisible par `verif.js`, qui y lit l'âge du jeton pour le renouveler ; il ne protège aucun compte.
        httponly=False, secure=get_settings().cookie_secure,
    )
    return response


@router.get("/robots.txt", include_in_schema=False)
def robots():
    lines = ["User-agent: *", "Allow: /$", "Allow: /confidentialite$", "Allow: /charte$", "Allow: /static/",
             "Allow: /.well-known/foreverdb.txt", "Disallow: /"]
    return PlainTextResponse(chr(10).join(lines) + chr(10), headers={"Cache-Control": "public, max-age=86400"})


@router.get("/.well-known/foreverdb.txt", include_in_schema=False)
def foreverdb_proof():
    """Preuve demandée par ForeverDB : le site publie l'identifiant du développeur à qui appartient la clé."""
    developer = get_settings().foreverdb_developer_id.strip()
    if not re.fullmatch(r"dev-[A-Za-z0-9]{1,32}", developer):
        raise HTTPException(404)
    return PlainTextResponse(developer + chr(10), headers={"Cache-Control": "public, max-age=3600"})


@router.get("/confidentialite")
def privacy(request: Request, user: User | None = Depends(optional_user)):
    """Information sur les cookies et les données : lisible sans compte."""
    return render(request, "privacy.html", user)


@router.get("/charte")
def charter_page(request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    """Charte de raid de la guilde : lisible sans compte, écrite par les officiers dans l'administration."""
    page = charter.load(db)
    return render(request, "charter.html", user, body=charter.render(page["text"]), page=page)


@router.get("/auth/login")
def login(request: Request):
    settings = get_settings()
    if not verif.is_browser(request):
        return _ask_browser_check(request, "/auth/login")
    if not settings.discord_ready:
        flash(request, t("La connexion Discord n'est pas encore configurée."), "err")
        return back("/")
    if not settings.discord_guild_id and not settings.discord_open_login:
        flash(request, t("Le serveur Discord de la guilde n'est pas configuré : connexion fermée."), "err")
        return back("/")
    state = secrets.token_urlsafe(16)
    request.session["oauth_state"] = state
    return back(external.discord_authorize_url(state))


@router.get("/auth/callback")
def callback(request: Request, code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db)):
    expected = request.session.pop("oauth_state", "")
    settings = get_settings()
    if not settings.discord_ready or not (settings.discord_guild_id or settings.discord_open_login):
        raise HTTPException(404)
    if not verif.is_browser(request):
        raise HTTPException(403, t("Vérification du navigateur manquante."))
    if error:
        refused = error == "access_denied"
        flash(request, t("Vous avez refusé l'autorisation sur Discord : la connexion n'a pas eu lieu.") if refused
              else t("Discord a interrompu la connexion. Réessayez ; si cela persiste, prévenez un officier."), "err")
        return back("/")
    if not code or not state or not secrets.compare_digest(state, expected):
        flash(request, t("Connexion interrompue (la page de connexion a expiré ou a été ouverte deux fois). Réessayez."),
              "err")
        return back("/")
    try:
        identity = external.discord_identity(code)
    except external.ExternalError:
        # Le plus souvent : clé secrète fausse, ou adresse de retour absente des « Redirects » de l'application.
        log.warning("Discord a refusé l'échange du code de connexion")
        flash(request, t("Discord a refusé la connexion : la configuration du site est à vérifier. Prévenez un "
                         "officier."),
              "err")
        return back("/")
    except Exception as exc:
        log.warning("Discord injoignable : %s", type(exc).__name__)
        flash(request, t("Discord ne répond pas pour l'instant. Réessayez dans quelques minutes."), "err")
        return back("/")
    if not identity["in_guild"]:
        flash(request, t("Le compte Discord « {username} » n'est pas membre du serveur de la guilde. Rejoignez le "
                         "serveur, ou changez de compte Discord, puis réessayez.",
                         username=identity['username']), "err")
        return back("/")
    known = db.scalar(select(User).where(User.discord_id == identity["id"]))
    if known and known.role == "blocked":
        flash(request, t("Ce compte a été bloqué par un officier : la connexion est refusée."), "err")
        return back("/")
    user = _login(request, db, identity)
    flash(request, t("Connexion réussie. Bienvenue, {username} — rang : {role}.",
                     username=user.username, role=USER_ROLES[user.role]))
    if not known:
        flash(request, t("Première visite : ajoutez votre personnage dans « Personnages » pour vous inscrire aux raids."),
              "warn")
    return back("/")


@router.post("/auth/dev")
def dev_login(request: Request, name: str = Form(...), role: str = Form("member"), db: Session = Depends(get_db)):
    if not get_settings().dev_login:
        raise HTTPException(404)
    if not verif.is_browser(request):
        raise HTTPException(403, t("Vérification du navigateur manquante."))
    name = name.strip()[:40] or "Testeur"
    user = _login(request, db, {"id": f"dev-{name.lower()}", "username": name})
    if role in USER_ROLES:
        user.role = role
        db.commit()
    flash(request, t("Connexion de test réussie : {username}, rang {role}.",
                     username=user.username, role=USER_ROLES[user.role]))
    return back("/")


@router.post("/auth/logout")
def logout(request: Request):
    request.session.clear()
    flash(request, t("Vous êtes déconnecté."))
    return back("/")


# ---------- Accueil ----------

@router.get("/")
def home(request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    if not user:
        return render(request, "landing.html", verif_next=request.session.pop("verif_next", ""))
    upcoming = services.open_raids(db)
    my_chars = {c.id for c in user.characters}
    states = {r.id: services.player_state(db, r, user) for r in upcoming}
    recent = db.scalars(
        select(Award).order_by(Award.created_at.desc()).limit(8)
        .options(selectinload(Award.item), selectinload(Award.character), selectinload(Award.raid))
    ).all()
    todo = next((r for r in upcoming if states[r.id]["step"] in ("signup", "reserve")), None)
    return render(request, "home.html", user, raids=upcoming, my_chars=my_chars, recent=recent, states=states, todo=todo,
                  bot=discord_bot.ready(), bonuses=services.user_bonuses(db, user) if user.characters else [],
                  per_drop=guild_rules(db).trigger == "per_drop", no_reserves=guild_rules(db).loot_mode == "ms_os")


# ---------- Personnages ----------

@router.get("/personnages")
def characters(request: Request, user: User = Depends(current_user)):
    return render(request, "characters.html", user, blizzard=get_settings().blizzard_ready,
                  form=request.session.pop("character_form", {}))


@router.post("/personnages")
def add_character(request: Request, name: str = Form(...), wow_class: str = Form(""), role: str = Form("melee"),
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    result = services.create_character(db, user, name, wow_class, role)
    for warning in result.warnings:
        flash(request, warning, "warn")
    flash(request, result.message, "ok" if result.ok else "err")
    if not result.ok:
        # Rien à retaper : le formulaire revient avec ce qui a été saisi.
        request.session["character_form"] = {"name": name[:64], "wow_class": wow_class[:16], "role": role[:16]}
    return back("/personnages" + ("" if result.ok else "#ajouter"))


@router.post("/moi/notifications")
def my_notifications(request: Request, dm_roster: str = Form(""), user: User = Depends(current_user),
                     db: Session = Depends(get_db)):
    """Réglage personnel : recevoir ou non le message privé du bot quand un officier décide du roster."""
    user.dm_roster = bool(dm_roster)
    db.commit()
    flash(request, t("Réglage enregistré : le bot vous écrira quand vous serez pris, remplaçant ou non pris.") if dm_roster
          else t("Réglage enregistré : le bot ne vous écrira plus pour le roster."))
    return back("/moi#notifications")


@router.post("/moi/notifications/test")
def test_my_notifications(request: Request, user: User = Depends(current_user)):
    """Envoie au joueur lui-même un exemple du message privé du roster : il voit s'il lui arrive, et à quoi il ressemble."""
    from .notify import _clean, _when
    character = services.main_character(user)
    text = t("🧪 **Message de test** : voici ce que tu recevras quand un roster sera bouclé.\n") + discord_bot.decision_text(
        "confirmed", t("Raid d'exemple"), _when(now_local()), _clean(character.name) if character else user.username,
        ROLES[character.role] if character else ROLES["melee"])
    if not discord_bot.ready():
        flash(request, t("Le bot Discord n'est pas configuré sur ce site."), "err")
    elif user.discord_id.isdigit() and discord_bot.dm(user.discord_id, text):
        flash(request, t("Message de test envoyé : regardez vos messages privés Discord."))
    else:
        flash(request, t("Le bot n'a pas pu vous écrire : ouvrez vos messages privés pour le serveur Discord de la guilde "
                         "(clic droit sur le serveur, Paramètres de confidentialité), puis réessayez."), "err")
    return back("/moi#notifications")


# ---------- Absences ----------

def _parse_day(value: str) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


@router.get("/absences")
def absences(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    today = now_local().date()
    query = select(Absence).where(Absence.ends_on >= today).order_by(Absence.starts_on, Absence.id)
    rows = db.scalars(query.options(selectinload(Absence.user))).all()
    members = []
    if user.is_officer:
        members = db.scalars(select(User).where(User.role != "blocked").order_by(func.lower(User.username))).all()
    return render(request, "absences.html", user, mine=[a for a in rows if a.user_id == user.id],
                  everyone=rows, members=members, today=today)


@router.post("/absences")
def add_absence(request: Request, starts_on: str = Form(""), ends_on: str = Form(""), note: str = Form(""),
                user_id: int = Form(0), user: User = Depends(current_user), db: Session = Depends(get_db)):
    target = user
    if user_id and user_id != user.id:
        if not user.is_officer:
            raise HTTPException(403)
        target = db.get(User, user_id)
        if not target:
            raise HTTPException(404)
    result = services.declare_absence(db, target, _parse_day(starts_on), _parse_day(ends_on), note)
    if result.ok and target.id != user.id:
        audit(db, user, "absence.ajout", f"{target.username} : {starts_on} -> {ends_on or starts_on}")
        db.commit()
    flash(request, result.message, "ok" if result.ok else "err")
    return back("/absences")


@router.post("/absences/{absence_id}/supprimer")
def delete_absence(request: Request, absence_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    absence = db.get(Absence, absence_id)
    if not absence or (absence.user_id != user.id and not user.is_officer):
        raise HTTPException(404)
    db.delete(absence)
    db.commit()
    flash(request, t("Absence retirée. Pensez à vous réinscrire aux raids concernés."))
    return back("/absences")


def _own_character(db: Session, user: User, char_id: int) -> Character:
    character = db.get(Character, char_id)
    if not character or (character.user_id != user.id and not user.is_officer):
        raise HTTPException(404)
    return character


@router.post("/personnages/{char_id}/modifier")
def edit_character(request: Request, char_id: int, role: str = Form("melee"), wow_class: str = Form(""),
                   spec: str | None = Form(None), make_main: str = Form(""), user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    character = _own_character(db, user, char_id)
    new_role = role in ROLES and role != character.role
    if role in ROLES:
        character.role = role
    if wow_class in CLASSES and character.source == "manual":
        character.wow_class = wow_class
    if spec is not None:
        # Une spé qui vient d'être choisie donne le rôle, sauf si le joueur a changé le rôle dans le même envoi.
        kept = character.role
        services.set_spec(db, character, spec[:24])
        if new_role:
            character.role = kept
    if make_main:
        for other in character.user.characters:
            other.is_main = other.id == character.id
    db.commit()
    flash(request, t("{character} mis à jour.", character=character.name))
    return back("/personnages")


@router.post("/personnages/{char_id}/synchroniser")
def sync_character(request: Request, char_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    character = _own_character(db, user, char_id)
    try:
        found = external.blizzard_character(character.name)
    except Exception:
        found = None
    if not found:
        flash(request, t("Personnage introuvable dans l'armurerie pour le moment."), "warn")
        return back("/personnages")
    character.level, character.item_level = found["level"], found["item_level"]
    character.wow_class = found["wow_class"] or character.wow_class
    character.source, character.synced_at = "blizzard", datetime.utcnow()
    db.commit()
    flash(request, t("{character} synchronisé.", character=character.name))
    return back("/personnages")


@router.post("/personnages/{char_id}/supprimer")
def delete_character(request: Request, char_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    character = _own_character(db, user, char_id)
    used = db.scalar(select(func.count()).select_from(Signup).where(Signup.character_id == character.id))
    used += db.scalar(select(func.count()).select_from(Award).where(Award.character_id == character.id))
    used += db.scalar(select(func.count()).select_from(Adjustment).where(Adjustment.character_id == character.id))
    if used:
        flash(request, t("Ce personnage a un historique de raid : il ne peut plus être supprimé."), "err")
        return back("/personnages")
    db.delete(character)
    db.commit()
    flash(request, t("Personnage supprimé."))
    return back("/personnages")


# ---------- Tables de butin ----------

@router.get("/butin")
def loot_index(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    instances = db.scalars(select(Instance).order_by(Instance.size.desc(), Instance.name)).all()
    counts = dict(db.execute(select(InstanceItem.instance_id, func.count()).where(InstanceItem.hidden.isnot(True))
                             .group_by(InstanceItem.instance_id)).tuples().all())
    return render(request, "loot_index.html", user, instances=instances, counts=counts,
                  foreverdb=bool(get_settings().foreverdb_api_key))


def _instance(db: Session, slug: str) -> Instance:
    instance = db.scalar(select(Instance).where(Instance.slug == slug))
    if not instance:
        raise HTTPException(404)
    return instance


def loot_by_boss(db: Session, instance: Instance) -> list[tuple[str, list[InstanceItem]]]:
    rows = db.scalars(
        select(InstanceItem).where(InstanceItem.instance_id == instance.id, InstanceItem.hidden.isnot(True))
        .options(selectinload(InstanceItem.item)).order_by(InstanceItem.id)
    ).all()
    groups: dict[str, list[InstanceItem]] = {}
    for row in rows:
        groups.setdefault(row.boss or "Autres", []).append(row)
    for found in groups.values():
        found.sort(key=lambda r: (-r.item.quality, r.item.name))
    return list(groups.items())


@router.get("/butin/{slug}")
def loot_instance(request: Request, slug: str, perso: int = 0, user: User = Depends(current_user),
                  db: Session = Depends(get_db)):
    instance = _instance(db, slug)
    groups = loot_by_boss(db, instance)
    bosses = list(dict.fromkeys(instance.boss_names + [boss for boss, _ in groups if boss]))
    removed = db.scalars(select(InstanceItem).where(InstanceItem.instance_id == instance.id, InstanceItem.hidden.is_(True))
                         .options(selectinload(InstanceItem.item))).all() if user.is_officer else []
    from . import insights
    mine = {c.id: c for c in user.characters}
    wisher = mine.get(perso) or services.usual_character(db, user)
    item_ids = {li.item_id for _, rows in groups for li in rows}
    return render(request, "loot_instance.html", user, instance=instance, groups=groups, bosses=bosses, removed=removed,
                  foreverdb=bool(get_settings().foreverdb_api_key), wisher=wisher, demand=insights.demand(db, item_ids),
                  wished={w["item"].id for w in insights.wishes_of(db, {wisher.id})} if wisher else set())


@router.post("/butin")
def add_instance(request: Request, name: str = Form(...), size: int = Form(40), source_ref: str = Form(""),
                 user: User = Depends(officer), db: Session = Depends(get_db)):
    name = name.strip()[:100]
    slug = external.slugify(name)[:64]
    if not slug or db.scalar(select(Instance.id).where(Instance.slug == slug)):
        flash(request, t("Nom vide ou instance déjà existante."), "err")
        return back("/butin")
    db.add(Instance(slug=slug, name=name, size=max(1, min(size, 100)), source_ref=source_ref.strip()[:64] or slug))
    audit(db, user, "butin.instance", name)
    db.commit()
    flash(request, t("Instance « {name} » créée.", name=name))
    return back(f"/butin/{slug}")


@router.post("/butin/{slug}/reference")
def set_reference(request: Request, slug: str, source_ref: str = Form(""), name: str = Form(""), size: int = Form(0),
                  user: User = Depends(officer), db: Session = Depends(get_db)):
    instance = _instance(db, slug)
    instance.source_ref = source_ref.strip()[:64]
    if name.strip():
        instance.name = name.strip()[:100]
    if size > 0:
        instance.size = min(size, 100)
    db.commit()
    flash(request, t("Instance mise à jour."))
    return back(f"/butin/{slug}")


def _sync_job(instance_id: int) -> None:
    from .db import session_factory
    with session_factory()() as db:
        loot.sync_instance(db, db.get(Instance, instance_id))


@router.post("/butin/{slug}/synchroniser")
def sync_loot(request: Request, slug: str, tasks: BackgroundTasks, user: User = Depends(officer),
              db: Session = Depends(get_db)):
    instance = _instance(db, slug)
    instance.sync_status = t("Synchronisation en cours…")
    audit(db, user, "butin.synchronisation", instance.name)
    db.commit()
    tasks.add_task(_sync_job, instance.id)
    flash(request, t("Synchronisation lancée : rechargez la page dans quelques secondes."))
    return back(f"/butin/{slug}")


@router.post("/butin/{slug}/importer")
def import_loot(request: Request, slug: str, lines: str = Form(""), user: User = Depends(officer),
                db: Session = Depends(get_db)):
    instance = _instance(db, slug)
    rows, errors = loot.parse_manual(lines)
    added = loot.upsert_loot(db, instance, rows, manual=True)
    audit(db, user, "butin.import", t("{instance} : {rows} objets lus, {added} ajoutés",
                                      instance=instance.name, rows=len(rows), added=added))
    db.commit()
    if errors:
        flash(request, t("Lignes ignorées — ") + " ; ".join(errors[:5]), "warn")
    flash(request, t("{rows} objets lus, {added} ajoutés à la table.", rows=len(rows), added=added))
    return back(f"/butin/{slug}")


@router.get("/recherche-objets")
def search_items(q: str = "", user: User = Depends(officer)):
    """Objets de ForeverDB dont le nom contient `q` : alimente la recherche du formulaire d'ajout."""
    if len(q.strip()) < 3 or not get_settings().foreverdb_api_key:
        return {"items": []}
    try:
        return {"items": [i for i in external.foreverdb_search(q) if i["name"]]}
    except Exception:
        return {"items": [], "error": t("ForeverDB ne répond pas.")}


@router.post("/butin/{slug}/objet")
def add_loot_item(request: Request, slug: str, item_id: int = Form(...), name: str = Form(""), boss: str = Form(""),
                  quality: str = Form(""), slot: str = Form(""), classes: list[str] = Form(default=[]),
                  user: User = Depends(officer), db: Session = Depends(get_db)):
    """Un objet saisi champ par champ ; ForeverDB complète ce qui manque (nom, qualité, emplacement, icône)."""
    instance = _instance(db, slug)
    name = " ".join(name.split())[:200]
    known = {}
    if item_id > 0 and get_settings().foreverdb_api_key:
        try:
            known = external.foreverdb_item(item_id)
        except Exception:
            known = {}
    name = name or known.get("name", "")
    if item_id <= 0 or not name:
        hidden = (t(" ForeverDB ne connaît pas encore son nom (objet caché par le jeu) : saisissez-le.")
                  if known.get("hidden") else "")
        flash(request, t("Indiquez l'identifiant de l'objet (le nombre dans son adresse sur ForeverDB) et son nom.") + hidden,
              "err")
        return back(f"/butin/{slug}#ajouter")
    grade = int(quality) if quality.isdigit() and int(quality) <= 5 else known.get("quality")
    row = {"id": item_id, "name": name, "boss": " ".join(boss.split())[:100], "quality": 4 if grade is None else grade,
           "slot": slot.strip()[:64] or known.get("slot", ""), "icon": known.get("icon", ""),
           "classes": ",".join(c for c in classes if c in CLASSES)}
    added = loot.upsert_loot(db, instance, [row], manual=True)
    audit(db, user, "butin.objet", f"{instance.name} : {name}")
    db.commit()
    flash(request, t("{name} ajouté à la table.", name=name) if added
          else t("{name} était déjà dans la table : sa fiche est mise à jour.", name=name))
    return back(f"/butin/{slug}#ajouter")


@router.post("/butin/{slug}/retirer")
def remove_loot(request: Request, slug: str, row_id: int = Form(...), user: User = Depends(officer),
                db: Session = Depends(get_db)):
    instance = _instance(db, slug)
    row = db.get(InstanceItem, row_id)
    if row and row.instance_id == instance.id:
        audit(db, user, "butin.retrait_table", f"{instance.name} : objet {row.item_id}")
        if row.manual:
            db.delete(row)
            flash(request, t("Objet retiré de la table."))
        else:
            row.hidden = True  # lu chez ForeverDB : la ligne reste, masquée, sinon la synchronisation la rajouterait
            flash(request, t("Objet retiré de la table. La synchronisation ne le rajoutera pas ; il se remet en bas de "
                             "page."))
        db.commit()
    return back(f"/butin/{slug}")


@router.post("/butin/{slug}/remettre")
def restore_loot(request: Request, slug: str, row_id: int = Form(...), user: User = Depends(officer),
                 db: Session = Depends(get_db)):
    instance = _instance(db, slug)
    row = db.get(InstanceItem, row_id)
    if row and row.instance_id == instance.id and row.hidden:
        row.hidden = None
        audit(db, user, "butin.remise_table", f"{instance.name} : objet {row.item_id}")
        db.commit()
        flash(request, t("Objet remis dans la table."))
    return back(f"/butin/{slug}")


@router.get("/objets/{item_id}/fiche")
def item_tip(request: Request, item_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """La fiche montrée au survol d'un objet : un fragment de page. Seuls les objets déjà connus du site en ont une."""
    item = db.get(Item, item_id)
    if not item:
        raise HTTPException(404, t("Objet inconnu."))
    items.refresh(db, item)
    sources = db.scalars(select(InstanceItem).where(InstanceItem.item_id == item_id, InstanceItem.hidden.isnot(True))
                         .options(selectinload(InstanceItem.instance)).limit(4)).all()
    awards = db.scalars(select(Award).join(Award.raid).where(Award.item_id == item_id).order_by(Raid.starts_at.desc())
                        .limit(5).options(selectinload(Award.character), selectinload(Award.raid))).all()
    waiting = request.session.get("flash")  # une requête de fond ne consomme pas un message destiné à la page
    response = render(request, "item_tip.html", user, item=item, tip=items.describe(item), sources=sources, awards=awards)
    if waiting:
        request.session["flash"] = waiting
    return response


# ---------- Historique ----------

def escape_like(text: str) -> str:
    """Neutralise les jokers de LIKE dans une saisie."""
    for char in ("\\", "%", "_"):
        text = text.replace(char, "\\" + char)
    return text


@router.get("/historique")
def history(request: Request, q: str = "", user: User = Depends(current_user), db: Session = Depends(get_db)):
    query = (select(Award).join(Award.item).join(Award.character).order_by(Award.created_at.desc()).limit(300)
             .options(selectinload(Award.item), selectinload(Award.character), selectinload(Award.raid)))
    if q.strip():
        like = "%" + escape_like(q.strip().lower()[:80]) + "%"
        query = query.where(func.lower(Item.name).like(like, escape="\\")
                            | func.lower(Character.name).like(like, escape="\\"))
    return render(request, "history.html", user, awards=db.scalars(query).all(), q=q)


# ---------- Réglages ----------

def rules_form_context(rules: Rules) -> dict:
    return {"fields": FIELDS, "rules": rules.model_dump(), "kind": field_kind, "bounds": field_bounds}


@router.get("/reglages")
def settings_page():
    """Ancienne adresse des règles de la guilde : elles vivent désormais dans les types de raid."""
    return back("/admin/types")


@router.get("/admin/discord")
def discord_page(request: Request, relire: str = "", user: User = Depends(officer)):
    # Salons Discord : ceux que le bot découvre sur le serveur ; `relire` redemande la liste à Discord sans attendre.
    rows = discord_bot.channel_rows(refresh=bool(relire)) if discord_bot.ready() else None
    return render(request, "admin_discord.html", user, channel_rows=rows, default_channel=discord_bot.default_channel(),
                  discovered=bool(rows is not None and discord_bot.directory()),
                  clean_rows=discord_bot.clean_rows() if rows is not None else [],
                  keep_hours=get_settings().announcement_keep_hours or 24, vanish=discord_bot.vanish_enabled())


@router.post("/admin/discord/effacement")
def save_vanish(request: Request, vanish: str = Form(""), user: User = Depends(officer), db: Session = Depends(get_db)):
    """Active ou coupe l'effacement des réponses privées du bot après dix minutes sans clic."""
    on = vanish == "1"
    discord_bot.save_vanish(db, on)
    audit(db, user, "discord.effacement", "activé" if on else "désactivé")
    db.commit()
    flash(request, t("Les réponses privées du bot s'effacent après 10 minutes sans clic.") if on
          else t("Les réponses privées du bot ne s'effacent plus toutes seules."))
    return back("/admin/discord#prives")


@router.post("/admin/discord/nettoyage")
def save_clean(request: Request, clean: list[str] = Form(default=[]), user: User = Depends(officer),
               db: Session = Depends(get_db)):
    """Les salons d'annonce dont le bot supprime tout ce qui n'est pas un raid actif."""
    if not discord_bot.ready():
        flash(request, t("Le bot n'est pas configuré (DISCORD_BOT_TOKEN, DISCORD_PUBLIC_KEY)."), "err")
        return back("/admin/discord")
    kept = discord_bot.save_clean(db, clean)
    names = ", ".join(discord_bot.channel_label(one) for one in kept)
    audit(db, user, "discord.nettoyage", names or "aucun")
    db.commit()
    if kept:
        flash(request, t("Nettoyage automatique activé pour : {names}.", names=names))
        discord_bot.later(discord_bot.sweep)
    else:
        flash(request, t("Nettoyage automatique désactivé."))
    return back("/admin/discord#nettoyage")


@router.post("/admin/discord/salons")
def save_channels(request: Request, channels: list[str] = Form(default=[]), default: str = Form(""),
                  user: User = Depends(officer), db: Session = Depends(get_db)):
    """Les salons Discord où le bot annonce les raids, et celui proposé quand on n'en choisit pas d'autre."""
    if not discord_bot.ready():
        flash(request, t("Le bot n'est pas configuré (DISCORD_BOT_TOKEN, DISCORD_PUBLIC_KEY)."), "err")
        return back("/admin/discord")
    kept = discord_bot.save_channels(db, channels, default)
    db.commit()
    names = ", ".join(discord_bot.channel_label(one) for one in kept)
    if kept:
        audit(db, user, "discord.salons", f"{names} ; défaut : {discord_bot.channel_label(discord_bot.default_channel())}")
        flash(request, t("Salons d'annonce enregistrés : {names}. Par défaut : {default}.", names=names,
                         default=discord_bot.channel_label(discord_bot.default_channel())))
    else:
        audit(db, user, "discord.salons", "aucun")
        flash(request, t("Aucun salon coché : le bot revient à ceux de DISCORD_CHANNEL_ID, s'il y en a."), "warn")
    db.commit()
    return back("/admin/discord")


# ---------- Membres ----------

@router.get("/membres")
def members(request: Request, user: User = Depends(officer), db: Session = Depends(get_db)):
    users = db.scalars(select(User).order_by(User.username).options(selectinload(User.characters))).all()
    return render(request, "members.html", user, users=users, now=now_local(), fair=services.participation(db))


@router.post("/membres/{user_id}/role")
def set_role(request: Request, user_id: int, role: str = Form(...), user: User = Depends(admin),
             db: Session = Depends(get_db)):
    target = db.get(User, user_id)
    if not target or role not in USER_ROLES:
        raise HTTPException(404)
    if target.id == user.id and role != "admin":
        flash(request, t("Vous ne pouvez pas retirer votre propre rang d'administrateur."), "err")
        return back("/membres")
    target.role = role
    audit(db, user, "membres.rang", f"{target.username} : {USER_ROLES[role]}")
    db.commit()
    flash(request, f"{target.username} : {USER_ROLES[role]}.")
    return back("/membres")
