"""Connexion, accueil, personnages, tables de butin, historique, réglages, membres."""

import logging
import secrets
import time
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from . import external, loot, verif
from .config import get_settings
from .db import get_db
from .deps import admin, audit, back, current_user, flash, now_local, officer, optional_user, render
from .models import CLASSES, ROLES, USER_ROLES, Adjustment, Award, Character, Instance, InstanceItem, Item, Raid, Signup, User
from .rules import FIELDS, Rules, field_kind, guild_rules, rules_from_form, save_guild_rules

router = APIRouter()
MAX_CHARACTERS = 12

log = logging.getLogger("srplus.auth")


# ---------- Connexion ----------

def _login(request: Request, db: Session, identity: dict) -> User:
    settings = get_settings()
    user = db.scalar(select(User).where(User.discord_id == identity["id"]))
    if not user:
        user = User(discord_id=identity["id"], username=identity["username"])
        db.add(user)
    user.username = identity["username"][:100]
    user.avatar = identity.get("avatar", "")
    if identity["id"] in settings.admin_ids:
        user.role = "admin"
    elif settings.officer_role_ids and user.role not in ("admin", "blocked"):
        user.role = "officer" if identity.get("roles", set()) & settings.officer_role_ids else "member"
    db.commit()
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
    lines = ["User-agent: *", "Allow: /$", "Allow: /confidentialite$", "Allow: /static/", "Disallow: /"]
    return PlainTextResponse(chr(10).join(lines) + chr(10), headers={"Cache-Control": "public, max-age=86400"})


@router.get("/confidentialite")
def privacy(request: Request, user: User | None = Depends(optional_user)):
    """Information sur les cookies et les données : lisible sans compte."""
    return render(request, "privacy.html", user)


@router.get("/auth/login")
def login(request: Request):
    settings = get_settings()
    if not verif.is_browser(request):
        return _ask_browser_check(request, "/auth/login")
    if not settings.discord_ready:
        flash(request, "La connexion Discord n'est pas encore configurée.", "err")
        return back("/")
    if not settings.discord_guild_id and not settings.discord_open_login:
        flash(request, "Le serveur Discord de la guilde n'est pas configuré : connexion fermée.", "err")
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
        raise HTTPException(403, "Vérification du navigateur manquante.")
    if error:
        refused = error == "access_denied"
        flash(request, "Vous avez refusé l'autorisation sur Discord : la connexion n'a pas eu lieu." if refused
              else "Discord a interrompu la connexion. Réessayez ; si cela persiste, prévenez un officier.", "err")
        return back("/")
    if not code or not state or not secrets.compare_digest(state, expected):
        flash(request, "Connexion interrompue (la page de connexion a expiré ou a été ouverte deux fois). Réessayez.",
              "err")
        return back("/")
    try:
        identity = external.discord_identity(code)
    except external.ExternalError:
        # Le plus souvent : clé secrète fausse, ou adresse de retour absente des « Redirects » de l'application.
        log.warning("Discord a refusé l'échange du code de connexion")
        flash(request, "Discord a refusé la connexion : la configuration du site est à vérifier. Prévenez un officier.",
              "err")
        return back("/")
    except Exception as exc:
        log.warning("Discord injoignable : %s", type(exc).__name__)
        flash(request, "Discord ne répond pas pour l'instant. Réessayez dans quelques minutes.", "err")
        return back("/")
    if not identity["in_guild"]:
        flash(request, f"Le compte Discord « {identity['username']} » n'est pas membre du serveur de la guilde. "
                       "Rejoignez le serveur, ou changez de compte Discord, puis réessayez.", "err")
        return back("/")
    known = db.scalar(select(User).where(User.discord_id == identity["id"]))
    if known and known.role == "blocked":
        flash(request, "Ce compte a été bloqué par un officier : la connexion est refusée.", "err")
        return back("/")
    user = _login(request, db, identity)
    flash(request, f"Connexion réussie. Bienvenue, {user.username} — rang : {USER_ROLES[user.role]}.")
    if not known:
        flash(request, "Première visite : ajoutez votre personnage dans « Personnages » pour vous inscrire aux raids.",
              "warn")
    return back("/")


@router.post("/auth/dev")
def dev_login(request: Request, name: str = Form(...), role: str = Form("member"), db: Session = Depends(get_db)):
    if not get_settings().dev_login:
        raise HTTPException(404)
    if not verif.is_browser(request):
        raise HTTPException(403, "Vérification du navigateur manquante.")
    name = name.strip()[:40] or "Testeur"
    user = _login(request, db, {"id": f"dev-{name.lower()}", "username": name})
    if role in USER_ROLES:
        user.role = role
        db.commit()
    flash(request, f"Connexion de test réussie : {user.username}, rang {USER_ROLES[user.role]}.")
    return back("/")


@router.post("/auth/logout")
def logout(request: Request):
    request.session.clear()
    flash(request, "Vous êtes déconnecté.")
    return back("/")


# ---------- Accueil ----------

@router.get("/")
def home(request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    if not user:
        return render(request, "landing.html", verif_next=request.session.pop("verif_next", ""))
    upcoming = db.scalars(
        select(Raid).where(Raid.status != "done").order_by(Raid.starts_at)
        .options(selectinload(Raid.instance), selectinload(Raid.signups))
    ).all()
    my_chars = {c.id for c in user.characters}
    recent = db.scalars(
        select(Award).order_by(Award.created_at.desc()).limit(8)
        .options(selectinload(Award.item), selectinload(Award.character), selectinload(Award.raid))
    ).all()
    return render(request, "home.html", user, raids=upcoming, my_chars=my_chars, recent=recent)


# ---------- Personnages ----------

@router.get("/personnages")
def characters(request: Request, user: User = Depends(current_user)):
    return render(request, "characters.html", user, blizzard=get_settings().blizzard_ready)


@router.post("/personnages")
def add_character(request: Request, name: str = Form(...), wow_class: str = Form(""), role: str = Form("melee"),
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    name = " ".join(name.split())[:64]
    if not external.character_slug(name):
        flash(request, "Indiquez le nom du personnage.", "err")
        return back("/personnages")
    if len(user.characters) >= MAX_CHARACTERS and not user.is_officer:
        flash(request, f"{MAX_CHARACTERS} personnages au plus par joueur.", "err")
        return back("/personnages")
    found = None
    try:
        found = external.blizzard_character(name)
    except Exception:
        flash(request, "L'armurerie ne répond pas : personnage enregistré à la main.", "warn")
    if found:
        name = found["name"]
        wow_class = found["wow_class"] or wow_class
    if wow_class not in CLASSES:
        message = ("Personnage introuvable dans l'armurerie (il doit être niveau 10 et s'être déconnecté). "
                   "Choisissez sa classe pour l'ajouter à la main.") if get_settings().blizzard_ready else \
            "Choisissez la classe du personnage."
        flash(request, message, "err")
        return back("/personnages")
    key = external.character_slug(name)
    if db.scalar(select(Character.id).where(Character.name_key == key)):
        flash(request, "Ce personnage est déjà enregistré.", "err")
        return back("/personnages")
    character = Character(
        user_id=user.id, name=name, name_key=key, wow_class=wow_class, role=role if role in ROLES else "melee",
        is_main=not user.characters, source="blizzard" if found else "manual",
        level=found["level"] if found else 0, item_level=found["item_level"] if found else 0,
        synced_at=datetime.utcnow() if found else None,
    )
    db.add(character)
    db.commit()
    flash(request, f"{name} ajouté" + (" depuis l'armurerie." if found else "."))
    return back("/personnages")


def _own_character(db: Session, user: User, char_id: int) -> Character:
    character = db.get(Character, char_id)
    if not character or (character.user_id != user.id and not user.is_officer):
        raise HTTPException(404)
    return character


@router.post("/personnages/{char_id}/modifier")
def edit_character(request: Request, char_id: int, role: str = Form("melee"), wow_class: str = Form(""),
                   make_main: str = Form(""), user: User = Depends(current_user), db: Session = Depends(get_db)):
    character = _own_character(db, user, char_id)
    if role in ROLES:
        character.role = role
    if wow_class in CLASSES and character.source == "manual":
        character.wow_class = wow_class
    if make_main:
        for other in character.user.characters:
            other.is_main = other.id == character.id
    db.commit()
    flash(request, f"{character.name} mis à jour.")
    return back("/personnages")


@router.post("/personnages/{char_id}/synchroniser")
def sync_character(request: Request, char_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    character = _own_character(db, user, char_id)
    try:
        found = external.blizzard_character(character.name)
    except Exception:
        found = None
    if not found:
        flash(request, "Personnage introuvable dans l'armurerie pour le moment.", "warn")
        return back("/personnages")
    character.level, character.item_level = found["level"], found["item_level"]
    character.wow_class = found["wow_class"] or character.wow_class
    character.source, character.synced_at = "blizzard", datetime.utcnow()
    db.commit()
    flash(request, f"{character.name} synchronisé.")
    return back("/personnages")


@router.post("/personnages/{char_id}/supprimer")
def delete_character(request: Request, char_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    character = _own_character(db, user, char_id)
    used = db.scalar(select(func.count()).select_from(Signup).where(Signup.character_id == character.id))
    used += db.scalar(select(func.count()).select_from(Award).where(Award.character_id == character.id))
    used += db.scalar(select(func.count()).select_from(Adjustment).where(Adjustment.character_id == character.id))
    if used:
        flash(request, "Ce personnage a un historique de raid : il ne peut plus être supprimé.", "err")
        return back("/personnages")
    db.delete(character)
    db.commit()
    flash(request, "Personnage supprimé.")
    return back("/personnages")


# ---------- Tables de butin ----------

@router.get("/butin")
def loot_index(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    instances = db.scalars(select(Instance).order_by(Instance.size.desc(), Instance.name)).all()
    counts = dict(db.execute(select(InstanceItem.instance_id, func.count()).group_by(InstanceItem.instance_id)).tuples().all())
    return render(request, "loot_index.html", user, instances=instances, counts=counts,
                  foreverdb=bool(get_settings().foreverdb_api_key))


def _instance(db: Session, slug: str) -> Instance:
    instance = db.scalar(select(Instance).where(Instance.slug == slug))
    if not instance:
        raise HTTPException(404)
    return instance


def loot_by_boss(db: Session, instance: Instance) -> list[tuple[str, list[InstanceItem]]]:
    rows = db.scalars(
        select(InstanceItem).where(InstanceItem.instance_id == instance.id)
        .options(selectinload(InstanceItem.item)).order_by(InstanceItem.id)
    ).all()
    groups: dict[str, list[InstanceItem]] = {}
    for row in rows:
        groups.setdefault(row.boss or "Autres", []).append(row)
    for items in groups.values():
        items.sort(key=lambda r: (-r.item.quality, r.item.name))
    return list(groups.items())


@router.get("/butin/{slug}")
def loot_instance(request: Request, slug: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    instance = _instance(db, slug)
    return render(request, "loot_instance.html", user, instance=instance, groups=loot_by_boss(db, instance),
                  foreverdb=bool(get_settings().foreverdb_api_key))


@router.post("/butin")
def add_instance(request: Request, name: str = Form(...), size: int = Form(40), source_ref: str = Form(""),
                 user: User = Depends(officer), db: Session = Depends(get_db)):
    name = name.strip()[:100]
    slug = external.slugify(name)[:64]
    if not slug or db.scalar(select(Instance.id).where(Instance.slug == slug)):
        flash(request, "Nom vide ou instance déjà existante.", "err")
        return back("/butin")
    db.add(Instance(slug=slug, name=name, size=max(1, min(size, 100)), source_ref=source_ref.strip()[:64] or slug))
    audit(db, user, "butin.instance", name)
    db.commit()
    flash(request, f"Instance « {name} » créée.")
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
    flash(request, "Instance mise à jour.")
    return back(f"/butin/{slug}")


def _sync_job(instance_id: int) -> None:
    from .db import session_factory
    with session_factory()() as db:
        loot.sync_instance(db, db.get(Instance, instance_id))


@router.post("/butin/{slug}/synchroniser")
def sync_loot(request: Request, slug: str, tasks: BackgroundTasks, user: User = Depends(officer),
              db: Session = Depends(get_db)):
    instance = _instance(db, slug)
    instance.sync_status = "Synchronisation en cours…"
    audit(db, user, "butin.synchronisation", instance.name)
    db.commit()
    tasks.add_task(_sync_job, instance.id)
    flash(request, "Synchronisation lancée : rechargez la page dans quelques secondes.")
    return back(f"/butin/{slug}")


@router.post("/butin/{slug}/importer")
def import_loot(request: Request, slug: str, lines: str = Form(""), user: User = Depends(officer),
                db: Session = Depends(get_db)):
    instance = _instance(db, slug)
    rows, errors = loot.parse_manual(lines)
    added = loot.upsert_loot(db, instance, rows, manual=True)
    audit(db, user, "butin.import", f"{instance.name} : {len(rows)} objets lus, {added} ajoutés")
    db.commit()
    if errors:
        flash(request, "Lignes ignorées — " + " ; ".join(errors[:5]), "warn")
    flash(request, f"{len(rows)} objets lus, {added} ajoutés à la table.")
    return back(f"/butin/{slug}")


@router.post("/butin/{slug}/retirer")
def remove_loot(request: Request, slug: str, row_id: int = Form(...), user: User = Depends(officer),
                db: Session = Depends(get_db)):
    instance = _instance(db, slug)
    row = db.get(InstanceItem, row_id)
    if row and row.instance_id == instance.id:
        audit(db, user, "butin.retrait_table", f"{instance.name} : objet {row.item_id}")
        db.delete(row)
        db.commit()
        flash(request, "Objet retiré de la table.")
    return back(f"/butin/{slug}")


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
    return {"fields": FIELDS, "rules": rules.model_dump(), "kind": field_kind}


@router.get("/reglages")
def settings_page(request: Request, user: User = Depends(officer), db: Session = Depends(get_db)):
    return render(request, "settings.html", user, **rules_form_context(guild_rules(db)))


@router.post("/reglages")
async def save_settings(request: Request, user: User = Depends(officer), db: Session = Depends(get_db)):
    try:
        rules = rules_from_form(await request.form())
    except (ValidationError, ValueError) as exc:
        detail = exc.errors()[0] if isinstance(exc, ValidationError) else {"loc": ["?"], "msg": str(exc)}
        flash(request, f"Valeur refusée pour « {detail['loc'][0]} » : {detail['msg']}", "err")
        return back("/reglages")
    before = guild_rules(db).model_dump()
    changed = [f"{k} : {before[k]} -> {v}" for k, v in rules.model_dump().items() if before[k] != v]
    save_guild_rules(db, rules)
    audit(db, user, "regles.guilde", " ; ".join(changed) or "aucun changement")
    db.commit()
    flash(request, "Règles de la guilde enregistrées. Les raids déjà verrouillés gardent les leurs.")
    return back("/reglages")


# ---------- Membres ----------

@router.get("/membres")
def members(request: Request, user: User = Depends(officer), db: Session = Depends(get_db)):
    users = db.scalars(select(User).order_by(User.username).options(selectinload(User.characters))).all()
    return render(request, "members.html", user, users=users, now=now_local())


@router.post("/membres/{user_id}/role")
def set_role(request: Request, user_id: int, role: str = Form(...), user: User = Depends(admin),
             db: Session = Depends(get_db)):
    target = db.get(User, user_id)
    if not target or role not in USER_ROLES:
        raise HTTPException(404)
    if target.id == user.id and role != "admin":
        flash(request, "Vous ne pouvez pas retirer votre propre rang d'administrateur.", "err")
        return back("/membres")
    target.role = role
    audit(db, user, "membres.rang", f"{target.username} : {USER_ROLES[role]}")
    db.commit()
    flash(request, f"{target.username} : {USER_ROLES[role]}.")
    return back("/membres")
