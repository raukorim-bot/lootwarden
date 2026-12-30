"""Actions communes au site et au bot Discord : comptes, personnages, inscriptions, réserves.

Chaque action rend un `Result` (réussite, message) : le site en fait un bandeau, le bot une réponse privée.
Les règles sont donc appliquées une seule fois, au même endroit, quel que soit le chemin pris par le joueur.
"""

import secrets
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from . import external, notify
from .config import get_settings
from .deps import now_local
from .engine import character_bonuses, current_bonuses, raid_bonuses
from .i18n import t
from .models import (
    CLASSES,
    ROLES,
    SIGNUP_STATUS,
    Absence,
    Award,
    Character,
    HardReserve,
    Instance,
    InstanceItem,
    Item,
    Raid,
    RaidType,
    Reserve,
    Signup,
    User,
)
from .rules import Rules, bonus_for, default_type, effective_rules, is_ms_os, raid_type_of, signups_closed, type_rules

MAX_CHARACTERS = 12


@dataclass
class Result:
    ok: bool
    message: str
    warnings: list[str] = field(default_factory=list)
    character: Character | None = None
    need_class: bool = False  # création refusée faute de classe : la demander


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
    if roles is not None:
        user.raider = bool(set(roles) & settings.raider_role_ids)
    db.commit()
    return user


NOT_A_RAIDER = ("Il faut le rôle de raideur sur le Discord de la guilde pour s'inscrire aux raids : "
                "demande-le à un officier.")


def can_raid(user: User) -> bool:
    """Droit de s'inscrire soi-même à un raid : le rôle de raideur, si la guilde en a désigné un.
    Officiers et administrateurs passent toujours ; des rôles encore jamais lus ne bloquent personne."""
    return not get_settings().raider_role_ids or user.is_officer or user.raider is not False


# ---------- Personnages ----------

def create_character(db: Session, user: User, name: str, wow_class: str = "", role: str = "") -> Result:
    name = " ".join(name.split())[:64]
    if not external.character_slug(name):
        return Result(False, t("Indiquez le nom du personnage."))
    if len(user.characters) >= MAX_CHARACTERS and not user.is_officer:
        return Result(False, t("{max_characters} personnages au plus par joueur.", max_characters=MAX_CHARACTERS))
    found, warnings = None, []
    try:
        found = external.blizzard_character(name)
    except Exception:
        warnings.append(t("L'armurerie ne répond pas : personnage enregistré à la main."))
    if found:
        name = found["name"]
        wow_class = found["wow_class"] or wow_class
    if wow_class not in CLASSES:
        if get_settings().blizzard_ready:
            return Result(False, t("Personnage introuvable dans l'armurerie (il doit être niveau 10 et s'être "
                                   "déconnecté). Choisissez sa classe pour l'ajouter à la main."), warnings, need_class=True)
        return Result(False, t("Choisissez la classe du personnage."), warnings, need_class=True)
    key = external.character_slug(name)
    if db.scalar(select(Character.id).where(Character.name_key == key)):
        return Result(False, t("Ce personnage est déjà enregistré."), warnings)
    character = Character(
        user_id=user.id, name=name, name_key=key, wow_class=wow_class, role=role if role in ROLES else "melee",
        is_main=not user.characters, source="blizzard" if found else "manual",
        level=found["level"] if found else 0, item_level=found["item_level"] if found else 0,
        synced_at=datetime.utcnow() if found else None,
    )
    db.add(character)
    db.commit()
    db.expire(user, ["characters"])
    return Result(True, t("{name} ajouté", name=name) + (" depuis l'armurerie." if found else "."), warnings, character)


def set_spec(db: Session, character: Character, spec: str, raid: Raid | None = None) -> bool:
    """Pose la spécialisation (vide = aucune). Elle donne aussi le rôle : au personnage, et à son inscription à `raid`."""
    from .models import SPECS
    known = SPECS.get(character.wow_class, {})
    if spec and spec not in known:
        return False
    changed = (character.spec or "") != spec
    character.spec = spec or None
    if spec and changed:
        character.role = known[spec][1]
        entry = next((s for s in raid.signups if s.character_id == character.id), None) if raid else None
        if entry:
            entry.role = character.role
    db.commit()
    return True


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
        raid.rules = type_rules(raid_type_of(db, raid)).model_dump()  # règles figées
    if status == "open" and not raid.custom_rules:
        raid.rules = None  # rouvert : le raid suit de nouveau les règles de son type
    if status == "done":
        for s in raid.signups:
            if s.present is None:
                s.present = s.status in ("signed", "confirmed")
    changed = raid.status != status
    raid.status = status
    return changed


def lock_roster(db: Session, raid: Raid, rest: str = "confirmed") -> dict[str, int]:
    """Boucle le roster : les inscrits pas encore classés prennent le statut `rest`. Rend le compte par statut."""
    rest = rest if rest in ("confirmed", "bench", "out") else "confirmed"
    for s in raid.signups:
        if s.status == "signed":
            s.status = rest
        elif s.status == "tentative":  # un « Peut-être » qui n'a pas tranché n'est jamais pris d'office
            s.status = "bench" if rest == "confirmed" else rest
    raid.roster_at = now_local()
    return {key: sum(1 for s in raid.signups if s.status == key) for key in ("confirmed", "bench", "out")}


BULK_MAX = 31  # un mois au plus par envoi


def bulk_defaults(db: Session) -> dict:
    """Ce que le formulaire de création en masse propose : l'instance, l'heure et le verrouillage du dernier raid.
    Pas son titre : il ne vaut que pour son donjon, et vide donne le nom de l'instance choisie."""
    from .raid_types import all_types
    instances = db.scalars(select(Instance).order_by(Instance.size.desc(), Instance.name)).all()
    last = db.scalars(select(Raid).order_by(Raid.starts_at.desc()).limit(1)).first()
    types = all_types(db)
    hours = 3.0
    if last and last.lock_at:
        hours = round(max(0.0, (last.starts_at - last.lock_at).total_seconds() / 3600), 2)
    hours = int(hours) if hours == int(hours) else hours  # « 3 » plutôt que « 3.0 »
    from . import discord_bot
    return {"instances": instances, "instance_id": last.instance_id if last else None,
            "hour": last.starts_at.strftime("%H:%M") if last else "21:00", "lock_hours": hours,
            "channels": discord_bot.channel_choices(), "default_channel": discord_bot.default_channel(),
            "types": types if len(types) > 1 else [], "type_id": types[0].id if types else None}


def create_raids(db: Session, user: User, days: list[date], instance: Instance, hour: time, lock_hours: float | None,
                 title: str = "", note: str = "", channel: str | None = None,
                 raid_type: RaidType | None = None) -> tuple[list[Raid], list[date]]:
    """Crée un raid par jour choisi, à la même heure, du type donné (le type par défaut sinon). Un jour passé, ou qui
    a déjà un raid de ce type sur cette instance, est sauté. Rend (raids créés, jours sautés). Rien n'est annoncé ici.
    `channel` : le salon Discord de leur annonce."""
    raid_type = raid_type or default_type(db)
    now = now_local()
    created, skipped = [], []
    for day in sorted(set(days))[:BULK_MAX]:
        start = datetime.combine(day, hour)
        taken = db.scalar(select(Raid.id).where(Raid.instance_id == instance.id, Raid.type_id == raid_type.id,
                                                Raid.starts_at >= datetime.combine(day, time.min),
                                                Raid.starts_at < datetime.combine(day + timedelta(days=1), time.min)))
        if start <= now or taken:
            skipped.append(day)
            continue
        lock = start - timedelta(hours=lock_hours) if lock_hours is not None else None
        raid = Raid(public_id=secrets.token_urlsafe(6), instance_id=instance.id, title=title.strip()[:120] or instance.name,
                    starts_at=start, lock_at=lock, note=note.strip()[:2000], created_by=user.id,
                    discord_channel_id=channel, type_id=raid_type.id)
        db.add(raid)
        created.append(raid)
    db.flush()
    return created, skipped


def unlock_roster(raid: Raid) -> None:
    """Rouvre les inscriptions ; les décisions déjà prises restent."""
    raid.roster_at = None


# ---------- Absences annoncées ----------

def absences_on(db: Session, day: date) -> dict[int, Absence]:
    """Les joueurs qui ont annoncé leur absence ce jour-là : {joueur: absence}."""
    rows = db.scalars(select(Absence).where(Absence.starts_on <= day, Absence.ends_on >= day).order_by(Absence.id))
    return {a.user_id: a for a in rows}


def declare_absence(db: Session, user: User, starts_on: date | None, ends_on: date | None, note: str = "") -> Result:
    """Enregistre la période et note le joueur absent des raids à venir qui tombent dedans."""
    if not starts_on:
        return Result(False, t("Indiquez au moins la date de début."))
    ends_on = ends_on or starts_on
    if ends_on < starts_on:
        return Result(False, t("La date de fin est avant la date de début."))
    if ends_on < now_local().date():
        return Result(False, t("Cette période est déjà passée."))
    if (ends_on - starts_on).days > 366:
        return Result(False, t("Une absence dure un an au plus : au-delà, voyez avec un officier."))
    db.add(Absence(user_id=user.id, starts_on=starts_on, ends_on=ends_on, note=note.strip()[:200]))
    mine = {c.id for c in user.characters}
    touched = []
    for raid in open_raids(db):
        if starts_on <= raid.starts_at.date() <= ends_on:
            for s in raid.signups:
                if s.character_id in mine and s.status != "declined":
                    s.status = "declined"
                    touched.append(raid)
    db.commit()
    for raid in touched:
        notify.raid_touched(raid)
    extra = t(" Vous êtes noté absent de {touched} raid(s) déjà prévu(s).", touched=len(touched)) if touched else ""
    return Result(True, t("Absence enregistrée.{extra}", extra=extra))


# ---------- Équité et proposition de roster ----------

def participation(db: Session) -> dict[int, dict]:
    """Par joueur (tous ses personnages), sur les raids terminés : combien de fois pris, remplaçant, non pris.

    Sert à composer un roster équitable. Un absent ou un excusé n'est compté nulle part, ni un raid de type ponctuel.
    """
    rank = {"taken": 0, "bench": 1, "out": 2}
    tally: dict[int, dict] = {}
    from .raid_types import tracked_ids
    raids = db.scalars(select(Raid).where(Raid.status == "done", Raid.type_id.in_(tracked_ids(db) or {0}))
                       .order_by(Raid.starts_at, Raid.id).options(selectinload(Raid.signups).selectinload(Signup.character)))
    for raid in raids:
        verdicts: dict[int, str] = {}
        for s in raid.signups:
            if s.status == "out":
                kind = "out"
            elif s.status == "bench":
                kind = "bench"
            elif s.status in ("signed", "confirmed") and s.present:
                kind = "taken"
            else:
                continue
            user_id = s.character.user_id
            if user_id not in verdicts or rank[kind] < rank[verdicts[user_id]]:
                verdicts[user_id] = kind  # pris avec un personnage : c'est ce qui compte ce soir-là
        for user_id, kind in verdicts.items():
            row = tally.setdefault(user_id, {"taken": 0, "bench": 0, "out": 0, "last": ""})
            row[kind] += 1
            row["last"] = kind
    for row in tally.values():
        row["total"] = row["taken"] + row["bench"] + row["out"]
    return tally


def roster_defaults(size: int) -> dict[str, int]:
    """Composition de départ pour une proposition, à la taille du raid."""
    return {"tanks": max(2, size // 10), "heals": max(2, size // 4), "bench": max(1, size // 10)}


def propose_roster(db: Session, raid: Raid, tanks: int, heals: int, bench: int) -> dict[int, str]:
    """Propose un statut pour chaque inscrit pas encore classé : {inscription: pris | remplaçant | non pris}.

    Rien n'est écrit. Les décisions déjà prises par un officier restent et occupent leur place. Dans chaque rôle,
    passent d'abord ceux qui ont été le plus souvent non pris, puis non pris la dernière fois, puis le plus
    souvent remplaçants, puis ceux qui ont le moins raidé, puis les premiers inscrits. Les « Peut-être » ne passent
    qu'après tous les inscrits fermes.
    """
    fair = participation(db)
    size = raid.instance.size
    quota = {"tank": max(0, tanks), "heal": max(0, heals)}
    quota["dps"] = max(0, size - quota["tank"] - quota["heal"])

    def group(s: Signup) -> str:
        return s.role if s.role in ("tank", "heal") else "dps"

    def priority(s: Signup):
        f = fair.get(s.character.user_id, {})
        # Les « Peut-être » passent après tous les inscrits fermes, quels que soient leurs autres titres.
        return (s.status == "tentative", -f.get("out", 0), 0 if f.get("last") == "out" else 1, -f.get("bench", 0),
                f.get("taken", 0), s.created_at, s.id)

    taken = Counter(group(s) for s in raid.signups if s.status == "confirmed")
    seats = max(0, bench - sum(1 for s in raid.signups if s.status == "bench"))
    proposal = {}
    for s in sorted((s for s in raid.signups if s.status in ("signed", "tentative")), key=priority):
        g = group(s)
        if taken[g] < quota[g] and sum(taken.values()) < size:
            taken[g] += 1
            proposal[s.id] = "confirmed"
        elif seats > 0:
            seats -= 1
            proposal[s.id] = "bench"
        else:
            proposal[s.id] = "out"
    return proposal


def status_changed(raid: Raid) -> None:
    """Annonce un changement de statut, une fois celui-ci enregistré (l'annonce relit la base)."""
    if raid.status == "locked":
        if not is_ms_os(raid):  # sans réserve, rien à annoncer : l'annonce du raid dit déjà « Raid verrouillé »
            notify.dispatch_for(raid, notify.raid_locked(raid))
    elif raid.status == "done":
        from sqlalchemy.orm import object_session

        from . import insights  # (import tardif : insights s'appuie sur ce module-ci)
        db = object_session(raid)
        rules = effective_rules(db, raid)
        report = insights.raid_report(db, raid, rules) if db else None
        if report and rules.visibility == "officers":
            report["changes"] = []  # bonus réservés aux officiers : rien dans un salon public
        notify.dispatch(notify.raid_done(raid, report), raid)
    notify.raid_touched(raid)


def plus_carried(db: Session | None, raid: Raid) -> RaidType | None:
    """Le type dont le compteur +1 se cumule d'un raid à l'autre pour ce raid ; rien s'il repart de zéro."""
    if db is None:
        return None
    rules = effective_rules(db, raid)
    kind = raid_type_of(db, raid)
    if rules.loot_mode != "ms_os" or rules.plus_one_scope != "type" or not kind or not kind.regular:
        return None
    return kind


def _earlier_plus(db: Session, kind: RaidType, before: Raid | None = None) -> Counter:
    """Objets reçus en spé principale dans les raids de ce type depuis sa remise à zéro (avant `before`)."""
    query = select(Award.character_id).join(Raid, Raid.id == Award.raid_id).where(
        Raid.type_id == kind.id, Award.kind == "ms")
    if kind.plus_one_since:
        query = query.where(Raid.starts_at >= kind.plus_one_since)
    if before is not None:
        query = query.where(Raid.starts_at <= before.starts_at, Raid.id != before.id)
    return Counter(db.scalars(query))


def plus_ones(raid: Raid) -> Counter:
    """Compteur « +1 » du raid : objets reçus en spé principale par chaque personnage ce soir, plus, si le type
    cumule le compteur, ceux des raids précédents de ce type depuis sa remise à zéro."""
    from sqlalchemy.orm import object_session
    tonight = Counter(a.character_id for a in raid.awards if a.kind == "ms")
    db = object_session(raid)
    kind = plus_carried(db, raid)
    return tonight + _earlier_plus(db, kind, raid) if kind else tonight


def plus_standings(db: Session, kind: RaidType) -> list[tuple[Character, int]]:
    """Le compteur +1 cumulé de chaque personnage sur ce type, du plus servi au moins servi."""
    counts = _earlier_plus(db, kind)
    chars = {c.id: c for c in db.scalars(select(Character).where(Character.id.in_(counts)))} if counts else {}
    return sorted(((chars[i], n) for i, n in counts.items() if i in chars), key=lambda p: (-p[1], p[0].name.lower()))


def active_signup(raid: Raid, user: User) -> Signup | None:
    """L'inscription en cours du joueur dans ce raid (hors « absent »)."""
    mine = {c.id for c in user.characters}
    return next((s for s in raid.signups if s.character_id in mine and s.status != "declined"), None)


def player_state(db: Session, raid: Raid, user: User) -> dict:
    """Où en est le joueur dans ce raid : inscription, jetons posés, et la prochaine chose à faire."""
    mine = {c.id for c in user.characters}
    entries = [s for s in raid.signups if s.character_id in mine]
    entry = next((s for s in entries if s.status != "declined"), None) or next(iter(entries), None)
    rules = effective_rules(db, raid)
    allowed = 0 if rules.loot_mode == "ms_os" else rules.tokens_per_raid  # MS > OS +1 : rien à réserver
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
    return {"signup": entry, "tokens": tokens, "allowed": allowed, "step": step,
            "closed": raid.status != "done" and signups_closed(raid) and not user.is_officer}


def sign_up(db: Session, raid: Raid, character: Character, actor: User, role: str = "", status: str = "signed",
            note: str | None = None) -> Result:
    if raid.status == "done" and not actor.is_officer:
        return Result(False, t("Ce raid est terminé."))
    if status != "declined" and not can_raid(actor):
        return Result(False, t(NOT_A_RAIDER))
    known = next((s for s in raid.signups if s.character_id == character.id), None)
    # Déjà inscrit, on peut encore confirmer un « Peut-être », changer de rôle ou se dire absent.
    if signups_closed(raid) and not actor.is_officer and status != "declined" and (not known or known.status == "declined"):
        return Result(False, t("Le roster de ce raid est bouclé : demandez une place à un officier.") if raid.roster_at
                      else t("Les inscriptions de ce raid sont fermées : demandez une place à un officier."))
    rules = effective_rules(db, raid)
    if rules.one_char_per_user:
        for other in list(raid.signups):
            if other.character.user_id == character.user_id and other.character_id != character.id:
                for r in [r for r in raid.reserves if r.character_id == other.character_id]:
                    db.delete(r)
                db.delete(other)
    entry = next((s for s in raid.signups if s.character_id == character.id), None)
    if not entry:
        usual = usual_role(db, character)  # comme à sa dernière inscription ; lu avant d'ajouter celle-ci
        entry = Signup(raid_id=raid.id, character_id=character.id, role=usual)
        db.add(entry)
    if role in ROLES:
        entry.role = role
    wanted = status if status in ("signed", "tentative", "declined") else "signed"
    # Un joueur peut se déclarer absent, mais pas défaire une décision d'officier (pris, remplaçant, non pris).
    if actor.is_officer or wanted == "declined" or entry.status not in ("bench", "confirmed", "out"):
        entry.status = wanted
    if note is not None:
        entry.note = note.strip()[:200]
    db.commit()
    db.expire(raid)
    notify.raid_touched(raid)
    return Result(True, f"{character.name} : {SIGNUP_STATUS[entry.status].lower()}.", character=character)


# ---------- Mémoire du joueur : ses bonus, ses choix passés ----------

def _same_owner(character: Character, rules: Rules) -> set[int]:
    """Les personnages dont l'historique compte pour celui-ci (tout le compte si le bonus appartient au joueur)."""
    return {c.id for c in character.user.characters} if rules.scope == "account" else {character.id}


def usual_character(db: Session, user: User) -> Character | None:
    """Le personnage que le joueur a inscrit la dernière fois, sinon son personnage principal."""
    mine = {c.id: c for c in user.characters}
    if not mine:
        return None
    last = db.scalars(select(Signup).join(Raid).where(Signup.character_id.in_(mine), Signup.status != "declined")
                      .order_by(Raid.starts_at.desc(), Signup.id.desc()).limit(1)).first()
    return mine[last.character_id] if last else main_character(user)


def usual_role(db: Session, character: Character) -> str:
    """Le rôle tenu par ce personnage à sa dernière inscription, sinon son rôle habituel."""
    last = db.scalars(select(Signup).join(Raid).where(Signup.character_id == character.id, Signup.status != "declined")
                      .order_by(Raid.starts_at.desc(), Signup.id.desc()).limit(1)).first()
    return last.role if last and last.role in ROLES else character.role


def last_reserves(db: Session, raid: Raid, character: Character, rules: Rules) -> dict | None:
    """Le dernier raid terminé de la même instance où ce joueur avait réservé : ses objets, et ceux qu'il a obtenus."""
    ids = _same_owner(character, rules)
    past = db.scalars(
        select(Raid).where(Raid.instance_id == raid.instance_id, Raid.type_id == raid.type_id, Raid.status == "done",
                           Raid.id != raid.id, Raid.starts_at < raid.starts_at)
        .order_by(Raid.starts_at.desc(), Raid.id.desc()).limit(12)
        .options(selectinload(Raid.reserves).selectinload(Reserve.item), selectinload(Raid.awards))
    ).all()
    for old in past:
        mine = sorted((r for r in old.reserves if r.character_id in ids), key=lambda r: r.id)
        if mine:
            won = {a.item_id for a in old.awards if a.character_id in ids}
            return {"raid": old, "items": [(r.item, r.item_id in won) for r in mine]}
    return None


def memory(db: Session, raid: Raid, character: Character) -> dict:
    """Ce que le joueur a besoin de se rappeler devant ce raid.

    `rows` : ses bonus en cours dans l'instance (bonus, tentatives, bonus suivant, réservé ou non dans ce raid) ;
    `last` : ses réserves du dernier raid ; `suggest` : celles qu'il peut reprendre telles quelles ;
    `results` (raid terminé) : ce que ce raid a changé pour lui.
    """
    rules = effective_rules(db, raid)
    table = loot_items(db, raid)
    hard = {h.item_id for h in raid.hard_reserves}
    mine = [r.item_id for r in sorted(raid.reserves, key=lambda r: r.id) if r.character_id == character.id]
    rows = []
    for item_id, b in character_bonuses(db, raid, character, rules).items():
        item = table.get(item_id) or db.get(Item, item_id)
        if item:
            after = bonus_for(b.attempts + 1, rules)
            rows.append({"item": item, "bonus": b.bonus, "attempts": b.attempts, "next": after, "capped": after <= b.bonus,
                         "reserved": item_id in mine, "available": item_id in table and item_id not in hard})
    rows.sort(key=lambda r: (-r["bonus"], r["item"].name))
    last = last_reserves(db, raid, character, rules)
    suggest: list[int] = []
    if last and raid.status == "open" and not mine:
        for item, won in last["items"]:
            if not won and item.id in table and item.id not in hard and len(suggest) < rules.tokens_per_raid:
                suggest.append(item.id)
        if suggest and reserve_error(raid, character, suggest, rules, table):
            suggest = []
    results = []
    if raid.status == "done" and mine:
        before = raid_bonuses(db, raid, rules)
        now = current_bonuses(db, raid.instance_id, character, rules, raid_type_of(db, raid))
        won = {a.item_id for a in raid.awards if a.character_id in _same_owner(character, rules)}
        for item_id in dict.fromkeys(mine):
            item = table.get(item_id) or db.get(Item, item_id)
            old = before.get((character.id, item_id))
            results.append({"item": item, "won": item_id in won, "before": old.bonus if old else 0,
                            "after": now[item_id].bonus if item_id in now else 0})
    return {"rows": rows, "last": last, "suggest": suggest, "results": results, "rules": rules,
            "forgotten": [r for r in rows if not r["reserved"] and r["available"]] if raid.status == "open" else []}


def user_bonuses(db: Session, user: User) -> list[dict]:
    """Tous les bonus en cours du joueur, type de raid par type puis instance par instance, avec le bonus qui suivrait.

    Seuls les types réguliers en SR+ en donnent : chacun a ses règles et son propre historique."""
    from .raid_types import all_types
    rows = []
    for raid_type in all_types(db):
        rules = type_rules(raid_type)
        if not raid_type.regular or rules.loot_mode != "sr":
            continue
        owners = [main_character(user)] if rules.scope == "account" else list(user.characters)
        for instance in db.scalars(select(Instance).order_by(Instance.size.desc(), Instance.name)):
            for character in filter(None, owners):
                for item_id, b in current_bonuses(db, instance.id, character, rules, raid_type).items():
                    item = db.get(Item, item_id)
                    after = bonus_for(b.attempts + 1, rules)
                    rows.append({"type": raid_type, "instance": instance, "character": character, "item": item,
                                 "bonus": b.bonus, "attempts": b.attempts, "next": after, "capped": after <= b.bonus})
    order = {raid_type.id: i for i, raid_type in enumerate(all_types(db))}
    rows.sort(key=lambda r: (order[r["type"].id], r["instance"].name, -r["bonus"], r["item"].name if r["item"] else ""))
    return rows


def loot_items(db: Session, raid: Raid) -> dict[int, Item]:
    return {li.item_id: li.item for li in db.scalars(
        select(InstanceItem).where(InstanceItem.instance_id == raid.instance_id, InstanceItem.hidden.isnot(True))
        .options(selectinload(InstanceItem.item)))}


def reserve_error(raid: Raid, character: Character, item_ids: list[int], rules: Rules, items: dict[int, Item]) -> str | None:
    """Première règle enfreinte par cette liste de jetons, ou None si elle est acceptable."""
    if len(item_ids) > rules.tokens_per_raid:
        return t("{tokens_per_raid} jeton(s) au plus par raid.", tokens_per_raid=rules.tokens_per_raid)
    hard = {h.item_id for h in raid.hard_reserves}
    for item_id, count in Counter(item_ids).items():
        item = items.get(item_id)
        if not item:
            return t("Objet absent de la table de butin de ce raid.")
        if item_id in hard:
            return t("{item} est en réserve ferme.", item=item.name)
        if count > rules.max_same_item:
            return t("{item} : {max_same_item} jeton(s) au plus sur un même objet.",
                     item=item.name, max_same_item=rules.max_same_item)
        if rules.class_restriction and item.class_keys and character.wow_class not in item.class_keys:
            return t("{item} est réservé à d'autres classes.", item=item.name)
        if rules.max_chars_per_item:
            holders = {r.character_id for r in raid.reserves if r.item_id == item_id and r.character_id != character.id}
            if len(holders) >= rules.max_chars_per_item:
                return t("{item} a déjà atteint son nombre maximal de réservations.", item=item.name)
    return None


def save_reserves(db: Session, raid: Raid, character: Character, actor: User, item_ids: list[int]) -> Result:
    """Remplace les jetons du personnage par cette liste, si les règles du raid l'acceptent."""
    if raid.status != "open" and not actor.is_officer:
        return Result(False, t("Les réserves sont verrouillées."))
    if not any(s.character_id == character.id and s.status != "declined" for s in raid.signups):
        return Result(False, t("Inscrivez d'abord ce personnage au raid."))
    rules = effective_rules(db, raid)
    if rules.loot_mode == "ms_os":
        return Result(False, t("Ce raid se joue en MS > OS +1 : il n'y a pas de réserve à poser."))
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
    return Result(True, t("Réserves de {character} enregistrées ({item_ids}/{tokens_per_raid}).",
                          character=character.name, item_ids=len(item_ids), tokens_per_raid=rules.tokens_per_raid))
