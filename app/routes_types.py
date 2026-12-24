"""Administration des types de raid : liste, création à partir d'un modèle, fiche, type par défaut, archivage."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import raid_types, schedules, services
from .db import get_db
from .deps import audit, back, flash, now_local, officer, render
from .i18n import t
from .models import RaidSchedule, RaidType, User
from .routes_core import rules_form_context
from .rules import rules_from_form, type_rules

router = APIRouter()


def _type(db: Session, type_id: int) -> RaidType:
    found = db.get(RaidType, type_id)
    if not found:
        raise HTTPException(404)
    return found


def _form(request: Request, user: User, db: Session, raid_type: RaidType, errors: list[str] | None = None,
          starter: str = "", status_code: int = 200):
    """La fiche d'un type, neuf (`raid_type.id` vide) ou existant, avec ce qui a été saisi en cas d'erreur."""
    plans = db.scalars(select(RaidSchedule).where(RaidSchedule.type_id == raid_type.id).order_by(RaidSchedule.id)
                       ).all() if raid_type.id else []
    rules = type_rules(raid_type)
    carried = bool(raid_type.id and raid_type.regular and rules.loot_mode == "ms_os" and rules.plus_one_scope == "type")
    return render(request, "raid_type.html", user, raid_type=raid_type, errors=errors or [], starter=starter,
                  used=raid_types.raids_count(db, raid_type) if raid_type.id else 0, plans=plans,
                  plus_rows=services.plus_standings(db, raid_type) if carried else None,
                  plan_summary=schedules.summary, plan_next=lambda p: next(
                      (r for r in schedules.preview(p, now_local(), 4) if not r["skipped"] and not r["done"]), None),
                  colors=raid_types.COLORS, tracking=raid_types.TRACKING, status_code=status_code,
                  **rules_form_context(type_rules(raid_type)))


FIELDS = ("name", "emoji", "color", "tracking", "rules")


async def _read(request: Request, db: Session, but: int = 0) -> tuple[RaidType, list[str]]:
    """Lit le formulaire dans un brouillon de type, hors base ; rend le brouillon et les erreurs (vides si valable)."""
    form = await request.form()
    errors = []
    name = raid_types.clean_name(str(form.get("name", "")))
    if not name:
        errors.append(t("Donnez un nom au type de raid."))
    elif raid_types.name_taken(db, name, but=but):
        errors.append(t("Un type de raid s'appelle déjà « {name} ».", name=name))
    color, tracking = str(form.get("color", "")), str(form.get("tracking", ""))
    draft = RaidType(name=name, emoji=raid_types.clean_emoji(str(form.get("emoji", ""))),
                     color=color if color in raid_types.COLORS else "gold",
                     tracking=tracking if tracking in raid_types.TRACKING else "regular", is_default=False, archived=False)
    try:
        draft.rules = rules_from_form(form).model_dump()
    except (ValidationError, ValueError) as exc:
        detail = exc.errors()[0] if isinstance(exc, ValidationError) else {"loc": ["?"], "msg": str(exc)}
        errors.append(t("Valeur refusée pour « {loc} » : {msg}", loc=detail["loc"][0], msg=detail["msg"]))
        draft.rules = {}
    return draft, errors


@router.get("/admin/types")
def types_page(request: Request, user: User = Depends(officer), db: Session = Depends(get_db)):
    types = raid_types.all_types(db, archived=True)
    plans: dict[int, list[RaidSchedule]] = {}
    for plan in db.scalars(select(RaidSchedule).order_by(RaidSchedule.id)):
        plans.setdefault(plan.type_id, []).append(plan)
    return render(request, "raid_types.html", user, types=[t_ for t_ in types if not t_.archived], plans=plans,
                  plan_summary=schedules.summary,
                  archived=[t_ for t_ in types if t_.archived], summary=raid_types.summary,
                  used={t_.id: raid_types.raids_count(db, t_) for t_ in types}, starters=raid_types.STARTERS)


@router.get("/admin/types/nouveau")
def type_new(request: Request, depart: str = "guild", user: User = Depends(officer), db: Session = Depends(get_db)):
    starter = depart if depart in raid_types.STARTERS else "guild"
    model = raid_types.STARTERS[starter]
    draft = RaidType(name="", emoji=model["emoji"], color=model["color"], tracking=model["tracking"],
                     rules=raid_types.starter_rules(db, starter).model_dump(), is_default=False, archived=False)
    return _form(request, user, db, draft, starter=starter)


@router.post("/admin/types/nouveau")
async def type_create(request: Request, user: User = Depends(officer), db: Session = Depends(get_db)):
    draft, errors = await _read(request, db)
    if errors:
        return _form(request, user, db, draft, errors, status_code=400)
    db.add(draft)
    db.flush()
    audit(db, user, "type.creation", f"{draft.name} : {raid_types.summary(draft)}")
    db.commit()
    flash(request, t("Type de raid « {name} » créé. Il est proposé à la création d'un raid.", name=draft.name))
    return back("/admin/types")


@router.get("/admin/types/{type_id}")
def type_page(request: Request, type_id: int, user: User = Depends(officer), db: Session = Depends(get_db)):
    return _form(request, user, db, _type(db, type_id))


@router.post("/admin/types/{type_id}")
async def type_save(request: Request, type_id: int, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid_type = _type(db, type_id)
    draft, errors = await _read(request, db, but=raid_type.id)
    if errors:  # rien n'est enregistré : la fiche se réaffiche avec ce qui a été saisi
        draft.id, draft.is_default, draft.archived = raid_type.id, raid_type.is_default, raid_type.archived
        return _form(request, user, db, draft, errors, status_code=400)
    before = {"name": raid_type.name, "tracking": raid_type.tracking, **type_rules(raid_type).model_dump()}
    for field in FIELDS:
        setattr(raid_type, field, getattr(draft, field))
    after = {"name": raid_type.name, "tracking": raid_type.tracking, **type_rules(raid_type).model_dump()}
    changed = [f"{k} : {before.get(k)} -> {v}" for k, v in after.items() if before.get(k) != v]
    audit(db, user, "type.modification", f"{raid_type.name} : " + (" ; ".join(changed) or t("aucun changement")))
    db.commit()
    flash(request, t("Type « {name} » enregistré. Ses raids ouverts suivent ces règles ; un raid verrouillé garde "
                     "les siennes.", name=raid_type.name))
    return back(f"/admin/types/{type_id}")


@router.post("/admin/types/{type_id}/defaut")
def type_default(request: Request, type_id: int, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid_type = _type(db, type_id)
    if not raid_type.is_default:
        raid_types.set_default(db, raid_type)
        audit(db, user, "type.defaut", raid_type.name)
        db.commit()
        flash(request, t("« {name} » est maintenant le type par défaut.", name=raid_type.name))
    return back("/admin/types")


@router.post("/admin/types/{type_id}/plus-zero")
def type_plus_reset(request: Request, type_id: int, user: User = Depends(officer), db: Session = Depends(get_db)):
    """Remet à zéro le compteur +1 cumulé du type : seuls compteront les raids qui commencent à partir de maintenant."""
    raid_type = _type(db, type_id)
    raid_type.plus_one_since = now_local()
    audit(db, user, "type.plus_zero", raid_type.name)
    db.commit()
    flash(request, t("Compteurs +1 de « {name} » remis à zéro : seuls comptent désormais les raids à partir de maintenant.",
                     name=raid_type.name))
    return back(f"/admin/types/{raid_type.id}#plus")


@router.post("/admin/types/{type_id}/archiver")
def type_archive(request: Request, type_id: int, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid_type = _type(db, type_id)
    if raid_type.is_default:
        flash(request, t("Le type par défaut ne s'archive pas : choisissez d'abord un autre type par défaut."), "err")
        return back("/admin/types")
    raid_type.archived = True
    audit(db, user, "type.archive", raid_type.name)
    db.commit()
    flash(request, t("« {name} » est archivé : il n'est plus proposé, ses raids et ses bonus restent.",
                     name=raid_type.name))
    return back("/admin/types")


@router.post("/admin/types/{type_id}/restaurer")
def type_restore(request: Request, type_id: int, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid_type = _type(db, type_id)
    raid_type.archived = False
    audit(db, user, "type.restauration", raid_type.name)
    db.commit()
    flash(request, t("« {name} » est de nouveau proposé.", name=raid_type.name))
    return back("/admin/types")


@router.post("/admin/types/{type_id}/supprimer")
def type_delete(request: Request, type_id: int, user: User = Depends(officer), db: Session = Depends(get_db)):
    raid_type = _type(db, type_id)
    if raid_type.is_default or raid_types.in_use(db, raid_type):
        flash(request, t("Ce type a déjà servi ou il est le type par défaut : archivez-le plutôt."), "err")
        return back("/admin/types")
    audit(db, user, "type.suppression", raid_type.name)
    db.delete(raid_type)
    db.commit()
    flash(request, t("Type « {name} » supprimé.", name=raid_type.name))
    return back("/admin/types")

