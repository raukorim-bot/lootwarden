"""Règles de réserve et de bonus : tout ce qui est réglable par la guilde ou par raid."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Raid, RaidType, Setting


class Rules(BaseModel):
    # Système de butin : réserves à bonus (SR+), ou spé principale puis spé secondaire avec « +1 » (MS > OS +1)
    loot_mode: Literal["sr", "ms_os"] = "sr"
    # MS > OS +1 : le compteur repart de zéro à chaque raid, ou se cumule sur les raids du type (type régulier)
    plus_one_scope: Literal["raid", "type"] = "raid"
    # Jetons
    tokens_per_raid: int = Field(2, ge=1, le=10)
    max_same_item: int = Field(1, ge=1, le=10)
    max_chars_per_item: int = Field(0, ge=0, le=100)
    class_restriction: bool = True
    one_char_per_user: bool = True
    visibility: Literal["public", "hidden_until_lock", "officers"] = "public"
    # Bonus
    formula: Literal["exponential", "linear", "steps"] = "exponential"
    base: float = Field(5, ge=0, le=1000)
    ratio: float = Field(2, ge=1, le=10)
    increment: float = Field(10, ge=0, le=1000)
    steps: str = "5,10,20,40,80"
    cap: int = Field(80, ge=0, le=100000)
    bonus_mode: Literal["add", "range"] = "add"
    # Accumulation et remise à zéro
    trigger: Literal["per_raid", "per_drop"] = "per_raid"
    on_change: Literal["reset", "bank"] = "reset"
    absences_tolerated: int = Field(2, ge=-1, le=52)
    bench_counts: bool = True
    duplicate_effect: Literal["double", "two_rolls", "label"] = "double"
    scope: Literal["character", "account"] = "character"
    gargul_consumed_on_use: bool = True

    @field_validator("steps")
    @classmethod
    def _steps(cls, v: str) -> str:
        values = [p.strip() for p in v.replace(";", ",").split(",") if p.strip()]
        for p in values:
            float(p)
        return ",".join(values)

    @property
    def step_values(self) -> list[float]:
        return [float(p) for p in self.steps.split(",") if p]


def bonus_for(n: int, rules: Rules, tokens: int = 1) -> int:
    """Bonus après n tentatives infructueuses sur le même objet."""
    if n <= 0:
        return 0
    if rules.formula == "exponential":
        value = rules.base * rules.ratio ** (n - 1)
    elif rules.formula == "linear":
        value = rules.increment * n
    else:
        steps = rules.step_values
        value = steps[min(n, len(steps)) - 1] if steps else 0
    if rules.duplicate_effect == "double" and tokens > 1:
        value *= tokens
    if rules.cap > 0:
        value = min(value, rules.cap)
    return int(round(value))


def streak(outcomes: list[str], rules: Rules) -> int:
    """Rejoue l'historique d'un joueur sur un objet et rend son nombre de tentatives en cours.

    Issues possibles, de la plus ancienne à la plus récente :
    set:N (correction manuelle : N tentatives), won (objet obtenu),
    failed (réservé, présent, non servi), held (réservé mais ne compte pas),
    changed (présent sans réserver cet objet), absent.
    """
    n = 0
    misses = 0
    for outcome in outcomes:
        if outcome == "absent":
            misses += 1
            if rules.absences_tolerated >= 0 and misses > rules.absences_tolerated:
                n = 0
            continue
        misses = 0
        if outcome.startswith("set:"):
            n = max(0, int(outcome[4:]))
        elif outcome == "won":
            n = 0
        elif outcome == "failed":
            n += 1
        elif outcome == "changed" and rules.on_change == "reset":
            n = 0
    return n


# Description du formulaire : (clé, libellé, aide, choix éventuels)
FIELDS: list[dict] = [
    {"group": "Système de butin", "id": "loot"},
    {"key": "loot_mode", "label": "Comment le butin est attribué",
     "help": "En MS > OS +1, personne ne réserve : la spé principale passe avant la spé secondaire, et un joueur déjà "
             "servi en spé principale ce soir-là (+1) passe après ceux qui n'ont rien eu. Le site garde le suivi : "
             "attributions, compteur +1, présences, bilan. Les bonus SR+ acquis ne bougent pas pendant ces raids.",
     "options": {"sr": "SR+ : réserves avec bonus de chance", "ms_os": "MS > OS +1 : sans réserve, avec compteur +1"}},
    {"group": "Compteur +1", "id": "plus"},
    {"key": "plus_one_scope", "label": "Le compteur +1",
     "help": "Cumulé : chaque objet reçu en spé principale compte sur tous les raids de ce type, jusqu'à ce qu'un "
             "officier remette les compteurs à zéro (sur la page du type, par exemple à chaque nouvelle phase). "
             "Seulement pour un type régulier : un type ponctuel repart toujours de zéro.",
     "options": {"raid": "Remis à zéro à chaque raid", "type": "Cumulé d'un raid à l'autre, jusqu'à remise à zéro"}},
    {"group": "Jetons de réserve", "id": "tokens"},
    {"key": "tokens_per_raid", "label": "Jetons par raid", "help": "Nombre de réserves qu'un personnage peut poser."},
    {"key": "max_same_item", "label": "Jetons sur un même objet",
     "help": "1 = pas de doublon. 2 = deux jetons possibles sur le même objet."},
    {"key": "max_chars_per_item", "label": "Joueurs par objet",
     "help": "Nombre maximal de personnages sur un objet. 0 = illimité."},
    {"key": "class_restriction", "label": "Objets de classe réservés à leur classe",
     "help": "Un objet limité à certaines classes ne peut être réservé que par elles."},
    {"key": "one_char_per_user", "label": "Un seul personnage par joueur et par raid", "help": ""},
    {"key": "visibility", "label": "Visibilité des réserves", "help": "",
     "options": {"public": "Visibles par tous", "hidden_until_lock": "Masquées jusqu'au verrouillage",
                 "officers": "Officiers seulement"}},
    {"group": "Bonus de chance", "id": "bonus"},
    {"key": "formula", "label": "Formule", "help": "",
     "options": {"exponential": "Exponentielle : base × raison^(n−1)", "linear": "Linéaire : incrément × n",
                 "steps": "Paliers libres"}},
    {"key": "base", "label": "Base (exponentielle)", "help": "Bonus après la première tentative."},
    {"key": "ratio", "label": "Raison (exponentielle)", "help": "2 = le bonus double à chaque tentative."},
    {"key": "increment", "label": "Incrément (linéaire)", "help": ""},
    {"key": "steps", "label": "Paliers", "help": "Liste séparée par des virgules ; le dernier palier se répète."},
    {"key": "cap", "label": "Plafond", "help": "Bonus maximal. 0 = sans plafond."},
    {"key": "bonus_mode", "label": "Application du bonus", "help": "",
     "options": {"add": "Ajouté au /roll 1-100", "range": "Plage décalée (ex. +40 : /roll 41-140)"}},
    {"group": "Accumulation et remise à zéro", "id": "bonus"},
    {"key": "trigger", "label": "Le bonus monte", "help": "",
     "options": {"per_raid": "À chaque raid présent, objet réservé et non obtenu",
                 "per_drop": "Seulement quand l'objet tombe et part à un autre"}},
    {"key": "on_change", "label": "Changement de réserve", "help": "Quand le joueur vient au raid sans réserver l'objet.",
     "options": {"reset": "Le bonus de l'objet est perdu", "bank": "Le bonus est gardé en banque"}},
    {"key": "absences_tolerated", "label": "Absences tolérées",
     "help": "Raids manqués d'affilée avant de perdre le bonus. −1 = jamais perdu."},
    {"key": "bench_counts", "label": "Le banc compte comme une présence", "help": ""},
    {"key": "duplicate_effect", "label": "Deux jetons sur le même objet", "help": "",
     "options": {"double": "Bonus doublé", "two_rolls": "Deux jets, le meilleur compte", "label": "Simple mention"}},
    {"key": "scope", "label": "Le bonus appartient", "help": "",
     "options": {"character": "Au personnage", "account": "Au joueur (partagé entre ses personnages)"}},
    {"key": "gargul_consumed_on_use", "label": "Gargul : bonus consommé à l'attribution", "help": ""},
]


def field_kind(key: str) -> str:
    annotation = Rules.model_fields[key].annotation
    if annotation is bool:
        return "bool"
    if annotation is int:
        return "int"
    if annotation is float:
        return "float"
    return "text"


def field_bounds(key: str) -> dict:
    """Bornes d'un champ numérique, telles que le modèle les impose."""
    bounds = {}
    for constraint in Rules.model_fields[key].metadata:
        for name in ("ge", "le"):
            if getattr(constraint, name, None) is not None:
                bounds["min" if name == "ge" else "max"] = getattr(constraint, name)
    return bounds


def rules_from_form(form) -> Rules:
    data = {}
    for field in FIELDS:
        key = field.get("key")
        if not key:
            continue
        if field_kind(key) == "bool":
            data[key] = form.get(key) == "on"
        elif form.get(key) not in (None, ""):
            data[key] = str(form.get(key)).replace(",", ".") if field_kind(key) == "float" else form.get(key)
    return Rules(**data)


def default_type(db: Session) -> RaidType | None:
    """Le type de raid par défaut. Seule une base d'avant les types n'en a pas, le temps que le démarrage la range."""
    return (db.scalars(select(RaidType).where(RaidType.is_default.is_(True)).order_by(RaidType.id).limit(1)).first()
            or db.scalars(select(RaidType).where(RaidType.archived.is_not(True)).order_by(RaidType.id).limit(1)).first())


def type_rules(raid_type: RaidType | None) -> Rules:
    return Rules(**raid_type.rules) if raid_type and raid_type.rules else Rules()


def guild_rules(db: Session) -> Rules:
    """Les règles du type de raid par défaut : celles qui valent quand aucun raid n'est en jeu (aide, bonus d'un joueur)."""
    found = default_type(db)
    if found:
        return type_rules(found)
    row = db.get(Setting, "rules")  # base d'avant les types : ses règles de guilde, en attendant d'être rangée
    return Rules(**row.value) if row else Rules()


def save_guild_rules(db: Session, rules: Rules) -> None:
    """Enregistre les règles du type de raid par défaut."""
    found = default_type(db)
    if found:
        found.rules = rules.model_dump()
    else:
        row = db.get(Setting, "rules")
        if row:
            row.value = rules.model_dump()
        else:
            db.add(Setting(key="rules", value=rules.model_dump()))


def raid_type_of(db: Session, raid: Raid) -> RaidType | None:
    """Le type du raid ; le type par défaut pour un raid qui n'en a pas encore."""
    return raid.type or default_type(db)


def effective_rules(db: Session, raid: Raid) -> Rules:
    """Les règles d'un raid : figées au verrouillage ou propres au raid, sinon celles de son type."""
    return Rules(**raid.rules) if raid.rules else type_rules(raid_type_of(db, raid))


def is_ms_os(raid: Raid) -> bool:
    """Vrai si ce raid se joue en MS > OS +1 (ses règles figées ou propres, sinon celles de son type)."""
    from sqlalchemy.orm import object_session
    if raid.rules:
        return raid.rules.get("loot_mode") == "ms_os"
    if raid.type:
        return type_rules(raid.type).loot_mode == "ms_os"
    db = object_session(raid)
    return bool(db) and guild_rules(db).loot_mode == "ms_os"


def signups_closed(raid: Raid) -> bool:
    """Vrai si un nouveau joueur ne peut plus s'inscrire lui-même : roster bouclé, ou raid MS > OS +1 verrouillé.

    En SR+, le verrouillage ne fige que les réserves. Les officiers, eux, inscrivent toujours qui ils veulent.
    """
    return bool(raid.roster_at) or (raid.status == "locked" and is_ms_os(raid))
