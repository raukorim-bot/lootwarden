"""Types de raid : chacun a ses règles de butin et son propre suivi.

Ce que ce module garantit, et que les tests vérifient :
- il y a toujours exactement un type par défaut, et il n'est jamais archivé ;
- tout raid a un type : le démarrage range ceux d'avant les types dans le type par défaut, et un raid créé sans type
  le reçoit au moment d'être écrit en base ;
- les bonus SR+, les absences et les corrections se comptent par type (voir `engine.load_history`) ; un type ponctuel
  ne garde rien d'un raid à l'autre ;
- seuls les types réguliers comptent dans les présences et l'équité du roster (`tracked_ids`) ;
- le type d'un raid ne change que tant qu'il est ouvert : ensuite, il écrit l'historique de son type.
"""

from sqlalchemy import event, func, select, update
from sqlalchemy.orm import Session

from .i18n import Labels, t
from .models import Adjustment, Raid, RaidSchedule, RaidType, Setting
from .rules import Rules, default_type, type_rules

# Couleurs proposées : une liste courte, lisible sur le fond du site comme dans Discord.
COLORS = Labels({"gold": "Or", "blue": "Bleu", "green": "Vert", "purple": "Violet", "red": "Rouge", "grey": "Gris"})
HEX = {"gold": 0xC9A227, "blue": 0x4A90D9, "green": 0x4CAF7A, "purple": 0x9B6FD6, "red": 0xD9574A, "grey": 0x8A8F98}
TRACKING = Labels({"regular": "Régulier", "oneoff": "Ponctuel"})

# Points de départ d'un nouveau type : on choisit le plus proche, puis on ajuste. (Libellés traduits à l'affichage.)
STARTERS = {
    "guild": {"label": "Comme le type par défaut", "help": "Mêmes règles, pour un deuxième groupe qui garde ses bonus à part.",
              "emoji": "🏆", "color": "blue", "tracking": "regular", "rules": None},
    "ms_os": {"label": "MS > OS +1", "help": "Sans réserve : la spé principale passe avant, compteur +1 du soir.",
              "emoji": "🎲", "color": "green", "tracking": "oneoff", "rules": {"loot_mode": "ms_os"}},
    "simple": {"label": "SR simple, sans bonus", "help": "Une réserve par joueur, aucun bonus ni historique.",
               "emoji": "🎯", "color": "purple", "tracking": "oneoff",
               "rules": {"loot_mode": "sr", "tokens_per_raid": 1}},
}

NAME_MAX = 60


# ---------- Lecture ----------

def all_types(db: Session, archived: bool = False) -> list[RaidType]:
    """Les types, le type par défaut d'abord puis par nom ; sans les archivés, sauf demande."""
    query = select(RaidType).order_by(RaidType.is_default.desc(), func.lower(RaidType.name))
    if not archived:
        query = query.where(RaidType.archived.is_not(True))
    return list(db.scalars(query))


def several(db: Session) -> bool:
    """Vrai dès qu'il existe deux types en service : alors seulement l'interface parle de types."""
    return len(all_types(db)) > 1


def tracked_ids(db: Session) -> set[int]:
    """Les types réguliers : leurs raids comptent dans les présences et l'équité du roster."""
    return set(db.scalars(select(RaidType.id).where(RaidType.tracking == "regular")))


def bonus_types(db: Session) -> list[RaidType]:
    """Les types qui donnent des bonus SR+ : réguliers et en SR+. Le type par défaut en tête, même sans bonus."""
    found = [r for r in all_types(db) if r.regular and type_rules(r).loot_mode == "sr"]
    first = default_type(db)
    return found if not first or first in found else [first, *found]


def pick(db: Session, type_id: int | str | None, among: list[RaidType] | None = None) -> RaidType | None:
    """Le type demandé s'il fait partie des choix, sinon le premier choix (le type par défaut d'abord)."""
    among = all_types(db) if among is None else among
    wanted = str(type_id or "")
    return next((r for r in among if str(r.id) == wanted), among[0] if among else default_type(db))


def raids_count(db: Session, raid_type: RaidType) -> int:
    return db.scalar(select(func.count()).select_from(Raid).where(Raid.type_id == raid_type.id)) or 0


def in_use(db: Session, raid_type: RaidType) -> bool:
    """Vrai si le type a des raids, des corrections de bonus ou un planning : il s'archive alors, il ne se
    supprime pas."""
    return bool(raids_count(db, raid_type)
                or db.scalar(select(Adjustment.id).where(Adjustment.type_id == raid_type.id).limit(1))
                or db.scalar(select(RaidSchedule.id).where(RaidSchedule.type_id == raid_type.id).limit(1)))


def summary(raid_type: RaidType) -> str:
    """Les règles du type en une ligne, pour la liste des types et le choix à la création d'un raid."""
    rules = type_rules(raid_type)
    if rules.loot_mode == "ms_os":
        parts = [t("MS > OS +1")]
    else:
        parts = [t("SR+") if raid_type.regular else t("SR sans bonus"),
                 t("{n} jeton(s)", n=rules.tokens_per_raid)]
        if raid_type.regular:
            if rules.formula == "exponential":
                parts.append(t("bonus ×{ratio} dès +{base}", ratio=f"{rules.ratio:g}", base=f"{rules.base:g}"))
            elif rules.formula == "linear":
                parts.append(t("bonus +{n} par tentative", n=f"{rules.increment:g}"))
            else:
                parts.append(t("bonus par paliers"))
            if rules.cap:
                parts.append(t("plafond {cap}", cap=rules.cap))
    parts.append(TRACKING[raid_type.tracking].lower())
    return " · ".join(parts)


def label(raid_type: RaidType | None) -> str:
    """« 🎲 Reroll » : l'emoji puis le nom ; rien sans type."""
    return f"{raid_type.emoji} {raid_type.name}".strip() if raid_type else ""


# ---------- Écriture ----------

def clean_name(name: str) -> str:
    return " ".join((name or "").split())[:NAME_MAX]


def name_taken(db: Session, name: str, but: int = 0) -> bool:
    return bool(db.scalar(select(RaidType.id).where(func.lower(RaidType.name) == name.lower(), RaidType.id != but)))


def clean_emoji(emoji: str) -> str:
    """Un emoji, ou rien : au plus quelques caractères, sans espace ni balise."""
    emoji = "".join((emoji or "").split())[:8]
    return "" if any(c in emoji for c in "<>&\"'") else emoji


def set_default(db: Session, raid_type: RaidType) -> None:
    """Fait de ce type le type par défaut ; l'ancien redevient un type ordinaire."""
    db.execute(update(RaidType).where(RaidType.id != raid_type.id).values(is_default=False))
    raid_type.is_default, raid_type.archived = True, False


def starter_rules(db: Session, key: str) -> Rules:
    base = default_type(db)
    found = STARTERS[key]["rules"]
    return type_rules(base) if found is None else Rules(**found)


# ---------- Migration et garde-fou ----------

def ensure_types(db: Session) -> None:
    """Range une base d'avant les types : crée le type par défaut avec les règles de la guilde, y met les raids et
    les corrections qui n'ont pas de type, et rétablit un seul type par défaut. Sans effet sur une base déjà rangée."""
    types = list(db.scalars(select(RaidType).order_by(RaidType.id).execution_options(populate_existing=True)))
    if not types:
        row = db.get(Setting, "rules")
        rules = Rules(**row.value) if row else Rules()
        found = RaidType(name=t("Raid de guilde"), emoji="🏆", color="gold", tracking="regular",
                         rules=rules.model_dump(), is_default=True)
        db.add(found)
        db.flush()
    else:
        defaults = [r for r in types if r.is_default]
        found = defaults[0] if defaults else next((r for r in types if not r.archived), types[0])
        if defaults != [found] or found.archived:
            set_default(db, found)
    db.execute(update(Raid).where(Raid.type_id.is_(None)).values(type_id=found.id))
    db.execute(update(Adjustment).where(Adjustment.type_id.is_(None)).values(type_id=found.id))
    db.commit()


@event.listens_for(Session, "before_flush")
def _typed(db: Session, flush_context, instances) -> None:
    """Un raid ou une correction écrits sans type reçoivent le type par défaut : aucun ne reste sans type."""
    pending = [o for o in db.new if isinstance(o, (Raid, Adjustment)) and o.type_id is None
               and getattr(o, "type", None) is None]
    if pending:
        with db.no_autoflush:
            found = default_type(db)
        for one in pending:
            if found:
                one.type_id = found.id
