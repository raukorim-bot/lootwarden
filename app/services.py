"""Actions communes au site et au bot Discord : comptes, personnages, inscriptions, réserves.

Chaque action rend un `Result` (réussite, message) : le site en fait un bandeau, le bot une réponse privée.
Les règles sont donc appliquées une seule fois, au même endroit, quel que soit le chemin pris par le joueur.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from . import external, notify
from .config import get_settings
from .deps import now_local
from .models import (
    CLASSES,
    ROLES,
    SIGNUP_STATUS,
    Award,
    Character,
    HardReserve,
    InstanceItem,
    Item,
    Raid,
    Reserve,
    Signup,
    User,
)
from .rules import Rules, effective_rules, guild_rules

MAX_CHARACTERS = 12


@dataclass
class Result:
    ok: bool
    message: str
    warnings: list[str] = field(default_factory=list)
    character: Character | None = None


# ---------- Comptes ----------

def upsert_user(db: Session, identity: dict) -> User:
    """Crée ou met à jour le compte d'un joueur Discord. `roles` à None = rôles inconnus (rang inchangé)."""
    settings = get_settings()
    user = db.scalar(select(User).where(User.discord_id == identity["id"]))
    if not user:
        user = User(discord_id=identity["id"], username=identity["username"])
        db.add(user)
    user.username = identity["username"][:100]
    if identity.get("avatar") is not None:
        user.avatar = identity["avatar"]
    roles = identity.get("roles")
    if identity["id"] in settings.admin_ids:
        user.role = "admin"
    elif roles is not None and settings.officer_role_ids and user.role not in ("admin", "blocked"):
        user.role = "officer" if set(roles) & settings.officer_role_ids else "member"
    db.commit()
    return user


# ---------- Personnages ----------

def create_character(db: Session, user: User, name: str, wow_class: str = "", role: str = "") -> Result:
    name = " ".join(name.split())[:64]
    if not external.character_slug(name):
        return Result(False, "Indiquez le nom du personnage.")
    if len(user.characters) >= MAX_CHARACTERS and not user.is_officer:
        return Result(False, f"{MAX_CHARACTERS} personnages au plus par joueur.")
    found, warnings = None, []
    try:
        found = external.blizzard_character(name)
    except Exception:
        warnings.append("L'armurerie ne répond pas : personnage enregistré à la main.")
    if found:
        name = found["name"]
        wow_class = found["wow_class"] or wow_class
    if wow_class not in CLASSES:
        if get_settings().blizzard_ready:
            return Result(False, "Personnage introuvable dans l'armurerie (il doit être niveau 10 et s'être "
                                 "déconnecté). Choisissez sa classe pour l'ajouter à la main.", warnings)
        return Result(False, "Choisissez la classe du personnage.", warnings)
    key = external.character_slug(name)
    if db.scalar(select(Character.id).where(Character.name_key == key)):
        return Result(False, "Ce personnage est déjà enregistré.", warnings)
    character = Character(
        user_id=user.id, name=name, name_key=key, wow_class=wow_class, role=role if role in ROLES else "melee",
        is_main=not user.characters, source="blizzard" if found else "manual",
        level=found["level"] if found else 0, item_level=found["item_level"] if found else 0,
        synced_at=datetime.utcnow() if found else None,
    )
    db.add(character)
    db.commit()
    db.expire(user, ["characters"])
    return Result(True, f"{name} ajouté" + (" depuis l'armurerie." if found else "."), warnings, character)


def main_character(user: User) -> Character | None:
    return next((c for c in user.characters if c.is_main), None) or next(iter(user.characters), None)


# ---------- Raids ----------

def load_raid(db: Session, pid: str) -> Raid | None:
    """Le raid et tout ce qui s'affiche avec lui. Verrouille les réserves si l'heure est passée."""
    raid = db.scalar(
        select(Raid).where(Raid.public_id == pid).options(
            selectinload(Raid.instance),
            selectinload(Raid.signups).selectinload(Signup.character).selectinload(Character.user),
            selectinload(Raid.reserves).selectinload(Reserve.item),
            selectinload(Raid.reserves).selectinload(Reserve.character),
            selectinload(Raid.awards).selectinload(Award.item),
            selectinload(Raid.awards).selectinload(Award.character),
            selectinload(Raid.hard_reserves).selectinload(HardReserve.item),
        ).execution_options(populate_existing=True)
    )
    if raid and raid.status == "open" and raid.lock_at and now_local() >= raid.lock_at:
        set_status(db, raid, "locked")
        db.commit()
        status_changed(raid)
    return raid


def open_raids(db: Session) -> list[Raid]:
    """Raids à venir (ouverts ou verrouillés), du plus proche au plus lointain."""
    return list(db.scalars(
        select(Raid).where(Raid.status != "done").order_by(Raid.starts_at, Raid.id)
        .options(selectinload(Raid.instance), selectinload(Raid.signups).selectinload(Signup.character),
                 selectinload(Raid.reserves))
    ))


def set_status(db: Session, raid: Raid, status: str) -> bool:
    """Change le statut du raid. Rend vrai s'il a changé : l'annoncer par `status_changed` après le commit."""
    if status != "open" and raid.rules is None:
        raid.rules = guild_rules(db).model_dump()  # règles figées
    if status == "open" and not raid.custom_rules:
        raid.rules = None  # rouvert : le raid suit de nouveau les règles de la guilde
    if status == "done":
        for s in raid.signups:
            if s.present is None:
                s.present = s.status in ("signed", "confirmed")
    changed = raid.status != status
    raid.status = status
    return changed


def status_changed(raid: Raid) -> None:
    """Annonce un changement de statut, une fois celui-ci enregistré (l'annonce relit la base)."""
    if raid.status == "locked":
        notify.dispatch(notify.raid_locked(raid))
    elif raid.status == "done":
        notify.dispatch(notify.raid_done(raid))
    notify.raid_touched(raid)


def active_signup(raid: Raid, user: User) -> Signup | None:
    """L'inscription en cours du joueur dans ce raid (hors « absent »)."""
    mine = {c.id for c in user.characters}
    return next((s for s in raid.signups if s.character_id in mine and s.status != "declined"), None)


def player_state(db: Session, raid: Raid, user: User) -> dict:
    """Où en est le joueur dans ce raid : inscription, jetons posés, et la prochaine chose à faire."""
    mine = {c.id for c in user.characters}
    entries = [s for s in raid.signups if s.character_id in mine]
    entry = next((s for s in entries if s.status != "declined"), None) or next(iter(entries), None)
    allowed = effective_rules(db, raid).tokens_per_raid
    tokens = sum(1 for r in raid.reserves if entry and r.character_id == entry.character_id)
    if raid.status == "done":
        step = "done"
    elif not user.characters:
        step = "character"
    elif not entry:
        step = "signup"
    elif entry.status == "declined":
        step = "declined"
    elif raid.status != "open":
        step = "locked"
    elif tokens < allowed:
        step = "reserve"
    else:
        step = "ready"
    return {"signup": entry, "tokens": tokens, "allowed": allowed, "step": step}


def sign_up(db: Session, raid: Raid, character: Character, actor: User, role: str = "", status: str = "signed",
            note: str | None = None) -> Result:
    if raid.status == "done" and not actor.is_officer:
        return Result(False, "Ce raid est terminé.")
    rules = effective_rules(db, raid)
    if rules.one_char_per_user:
        for other in list(raid.signups):
            if other.character.user_id == character.user_id and other.character_id != character.id:
                for r in [r for r in raid.reserves if r.character_id == other.character_id]:
                    db.delete(r)
                db.delete(other)
    entry = next((s for s in raid.signups if s.character_id == character.id), None)
    if not entry:
        entry = Signup(raid_id=raid.id, character_id=character.id)
        db.add(entry)
    entry.role = role if role in ROLES else character.role
    wanted = status if status in ("signed", "declined") else "signed"
    # Un joueur peut se déclarer absent, mais pas défaire un « banc » ou un « confirmé » posé par un officier.
    if actor.is_officer or wanted == "declined" or entry.status not in ("bench", "confirmed"):
        entry.status = wanted
    if note is not None:
        entry.note = note.strip()[:200]
    db.commit()
    db.expire(raid)
    notify.raid_touched(raid)
    return Result(True, f"{character.name} : {SIGNUP_STATUS[entry.status].lower()}.", character=character)


def loot_items(db: Session, raid: Raid) -> dict[int, Item]:
    return {li.item_id: li.item for li in db.scalars(
        select(InstanceItem).where(InstanceItem.instance_id == raid.instance_id, InstanceItem.hidden.isnot(True))
        .options(selectinload(InstanceItem.item)))}


def reserve_error(raid: Raid, character: Character, item_ids: list[int], rules: Rules, items: dict[int, Item]) -> str | None:
    """Première règle enfreinte par cette liste de jetons, ou None si elle est acceptable."""
    if len(item_ids) > rules.tokens_per_raid:
        return f"{rules.tokens_per_raid} jeton(s) au plus par raid."
    hard = {h.item_id for h in raid.hard_reserves}
    for item_id, count in Counter(item_ids).items():
        item = items.get(item_id)
        if not item:
            return "Objet absent de la table de butin de ce raid."
        if item_id in hard:
            return f"{item.name} est en réserve ferme."
        if count > rules.max_same_item:
            return f"{item.name} : {rules.max_same_item} jeton(s) au plus sur un même objet."
        if rules.class_restriction and item.class_keys and character.wow_class not in item.class_keys:
            return f"{item.name} est réservé à d'autres classes."
        if rules.max_chars_per_item:
            holders = {r.character_id for r in raid.reserves if r.item_id == item_id and r.character_id != character.id}
            if len(holders) >= rules.max_chars_per_item:
                return f"{item.name} a déjà atteint son nombre maximal de réservations."
    return None


def save_reserves(db: Session, raid: Raid, character: Character, actor: User, item_ids: list[int]) -> Result:
    """Remplace les jetons du personnage par cette liste, si les règles du raid l'acceptent."""
    if raid.status != "open" and not actor.is_officer:
        return Result(False, "Les réserves sont verrouillées.")
    if not any(s.character_id == character.id and s.status != "declined" for s in raid.signups):
        return Result(False, "Inscrivez d'abord ce personnage au raid.")
    rules = effective_rules(db, raid)
    error = reserve_error(raid, character, item_ids, rules, loot_items(db, raid))
    if error:
        return Result(False, error)
    for r in [r for r in raid.reserves if r.character_id == character.id]:
        db.delete(r)
    for item_id in item_ids:
        db.add(Reserve(raid_id=raid.id, character_id=character.id, item_id=item_id))
    db.commit()
    db.expire(raid)
    notify.raid_touched(raid)
    return Result(True, f"Réserves de {character.name} enregistrées ({len(item_ids)}/{rules.tokens_per_raid}).")
