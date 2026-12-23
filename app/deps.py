import secrets
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from markupsafe import Markup, escape
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .i18n import Words, js_strings, language, t, th
from .models import AWARD_KINDS, CLASSES, RAID_STATUS, ROLES, SIGNUP_STATUS, SPECS, USER_ROLES, AuditLog, User, spec_label
from .raid_types import label as type_label

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

_DAYS = Words(["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."])


def _dt(value: datetime | None) -> str:
    if not value:
        return ""
    return t("{day} {date} à {time}", day=_DAYS[value.weekday()], date=f"{value:%d/%m/%Y}", time=f"{value:%H:%M}")


templates.env.filters["dt"] = _dt


def _item_link(item) -> Markup:
    icon = ""
    # Fiche au survol, sauf si le script de foreverdb.net s'en charge déjà.
    tip = "" if get_settings().foreverdb_tooltips else Markup(' data-tip="{}"').format(item.id)
    if item.icon.startswith("https://"):
        icon = Markup('<img src="{}" alt="" loading="lazy">').format(item.icon)
    return Markup(
        '<a class="item q{}"{} href="https://foreverdb.net/item/{}" target="_blank" rel="noopener">{}{}</a>'
    ).format(item.quality, tip, item.id, icon, item.name)


def _char(c) -> Markup:
    title = " · ".join(filter(None, [CLASSES.get(c.wow_class, ""), spec_label(c)]))
    return Markup('<span class="char c-{}" title="{}">{}</span>').format(c.wow_class, title, c.name)


def _when(value: datetime | None) -> Markup:
    """Date affichée en clair ; `app.js` y ajoute le temps restant (« dans 2 j 4 h »)."""
    if not value:
        return Markup("")
    return Markup('<time datetime="{}" data-ts="{}">{}</time>').format(value.isoformat(), to_timestamp(value), _dt(value))


def _type_badge(raid_type, always: bool = False) -> Markup:
    """Pastille du type d'un raid ; rien pour le type par défaut, sauf `always` (liste des types)."""
    if not raid_type or (raid_type.is_default and not always):
        return Markup("")
    return Markup('<span class="tag rtype rt-{}">{}</span>').format(raid_type.color, type_label(raid_type))


@pass_context
def _csrf_field(ctx) -> Markup:
    return Markup('<input type="hidden" name="csrf" value="{}">').format(escape(ctx.get("csrf", "")))


templates.env.globals.update(item_link=_item_link, char=_char, csrf_field=_csrf_field, when=_when, spec_label=spec_label,
                              SPECS=SPECS, type_label=type_label, type_badge=_type_badge)
# Dans un gabarit, `_()` rend du HTML sûr : le texte du catalogue est écrit par nous (une apostrophe reste une
# apostrophe), et les valeurs qu'on lui passe sont échappées.
templates.env.globals.update(_=th)
templates.env.globals.update(
    CLASSES=CLASSES, ROLES=ROLES, SIGNUP_STATUS=SIGNUP_STATUS, RAID_STATUS=RAID_STATUS,
    AWARD_KINDS=AWARD_KINDS, USER_ROLES=USER_ROLES,
)


class NeedLogin(Exception):
    pass


def now_local() -> datetime:
    """Heure locale de la guilde, sans fuseau (les dates sont stockées ainsi)."""
    return datetime.now(ZoneInfo(get_settings().timezone)).replace(tzinfo=None, microsecond=0)


def to_timestamp(value: datetime) -> int:
    return int(value.replace(tzinfo=ZoneInfo(get_settings().timezone)).timestamp())


def csrf_token(request: Request) -> str:
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(24)
    return request.session["csrf"]


async def csrf_check(request: Request) -> None:
    if request.url.path == "/verif":
        return  # aucun état modifié ; l'en-tête X-Verif y impose déjà une requête préliminaire (CORS)
    if request.url.path == "/discord/interactions":
        return  # appel de Discord, authentifié par sa signature et non par un cookie
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        form = await request.form()
        sent = str(form.get("csrf") or "")
        if not sent or not secrets.compare_digest(sent, request.session.get("csrf", "")):
            raise HTTPException(403, t("Jeton de formulaire invalide : rechargez la page."))


def optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    uid = request.session.get("uid")
    if not uid:
        return None
    # Passé le délai, on redemande Discord : c'est là que les rangs et l'appartenance au serveur sont relus.
    if time.time() - request.session.get("login_at", 0) > get_settings().session_days * 86400:
        request.session.clear()
        flash(request, t("Votre session a expiré : reconnectez-vous avec Discord."), "warn")
        return None
    return db.get(User, uid)


def current_user(user: User | None = Depends(optional_user)) -> User:
    if not user:
        raise NeedLogin()
    if user.role == "blocked":
        raise HTTPException(403, t("Ce compte est bloqué."))
    return user


def officer(user: User = Depends(current_user)) -> User:
    if not user.is_officer:
        raise HTTPException(403, t("Réservé aux officiers."))
    return user


def admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, t("Réservé aux administrateurs."))
    return user


def audit(db: Session, user: User, action: str, detail: str = "") -> None:
    """Consigne une action d'administration (validée avec la transaction en cours)."""
    db.add(AuditLog(at=now_local(), username=user.username, action=action, detail=detail[:2000]))


def flash(request: Request, message: str, kind: str = "ok") -> None:
    request.session.setdefault("flash", []).append([kind, message])


def render(request: Request, name: str, user: User | None = None, status_code: int = 200, **ctx):
    settings = get_settings()
    ctx.update(
        user=user, settings=settings, csrf=csrf_token(request),
        flashes=request.session.pop("flash", []), path=request.url.path, lang=language(), js_i18n=js_strings(),
    )
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def back(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)
