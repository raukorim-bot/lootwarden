"""Calcul du bonus de chaque réserve à partir de l'historique des raids terminés et des corrections."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .models import Adjustment, Character, Instance, InstanceItem, Raid, RaidType
from .rules import Rules, bonus_for, default_type, streak

Owner = tuple[str, int]


def owner_of(character: Character, rules: Rules) -> Owner:
    return ("u", character.user_id) if rules.scope == "account" else ("c", character.id)


@dataclass
class PastRaid:
    at: datetime
    present: set[Owner] = field(default_factory=set)
    # Inscrits que les officiers n'ont pas pris : ni présents ni absents, leur bonus ne bouge pas.
    excused: set[Owner] = field(default_factory=set)
    reserved: dict[Owner, set[int]] = field(default_factory=lambda: defaultdict(set))
    winners: dict[int, set[Owner]] = field(default_factory=lambda: defaultdict(set))
    dropped: set[int] = field(default_factory=set)


@dataclass
class History:
    raids: list[PastRaid]
    # (joueur, objet) -> corrections manuelles [(date, tentatives fixées)]
    adjustments: dict[tuple[Owner, int], list[tuple[datetime, int]]]


@dataclass
class Bonus:
    attempts: int
    bonus: int
    tokens: int = 1


def load_history(db: Session, instance_id: int, before: datetime, rules: Rules, exclude_raid_id: int = 0,
                 raid_type: RaidType | None = None) -> History:
    """Raids terminés de l'instance antérieurs à `before`, et corrections manuelles antérieures à `before`.

    Seulement ceux du type de raid donné (le type par défaut sinon) : chaque type a son propre suivi. Un type
    ponctuel n'en a aucun : ni bonus, ni absence, ni correction."""
    raid_type = raid_type or default_type(db)
    if raid_type is None or not raid_type.regular:
        return History([], {})
    past = db.scalars(
        select(Raid)
        .where(Raid.instance_id == instance_id, Raid.type_id == raid_type.id, Raid.status == "done",
               Raid.id != exclude_raid_id, Raid.starts_at < before)
        .order_by(Raid.starts_at, Raid.id)
        .options(selectinload(Raid.signups), selectinload(Raid.reserves), selectinload(Raid.awards))
    ).all()
    raids = []
    for r in past:
        if (r.rules or {}).get("loot_mode") == "ms_os":
            continue  # raid sans réserve : ni tentative, ni absence, ni changement de réserve
        entry = PastRaid(at=r.starts_at)
        for s in r.signups:
            attended = bool(s.present) or (rules.bench_counts and s.status == "bench")
            if s.status == "out":  # non pris : l'emporte sur une case « présent » restée cochée
                entry.excused.add(owner_of(s.character, rules))
            elif attended:
                entry.present.add(owner_of(s.character, rules))
        for res in r.reserves:
            entry.reserved[owner_of(res.character, rules)].add(res.item_id)
        for a in r.awards:
            entry.winners[a.item_id].add(owner_of(a.character, rules))
            entry.dropped.add(a.item_id)
        raids.append(entry)
    item_ids = select(InstanceItem.item_id).where(InstanceItem.instance_id == instance_id)
    adjustments: dict[tuple[Owner, int], list[tuple[datetime, int]]] = defaultdict(list)
    for adj in db.scalars(select(Adjustment).where(Adjustment.item_id.in_(item_ids), Adjustment.type_id == raid_type.id,
                                                   Adjustment.created_at < before)
                          .order_by(Adjustment.created_at, Adjustment.id)):
        adjustments[(owner_of(adj.character, rules), adj.item_id)].append((adj.created_at, adj.attempts))
    return History(raids, adjustments)


def history_for_raid(db: Session, raid: Raid, rules: Rules) -> History:
    # Un raid à venir ou en cours voit toutes les corrections ; un raid terminé garde l'état de son époque.
    before = raid.starts_at if raid.status == "done" else datetime.max
    history = load_history(db, raid.instance_id, before, rules, exclude_raid_id=raid.id,
                           raid_type=raid.type or default_type(db))
    history.raids = [r for r in history.raids if r.at < raid.starts_at]
    return history


def outcomes(owner: Owner, item_id: int, history: History, rules: Rules) -> list[str]:
    timeline: list[tuple[datetime, int, str]] = []
    for past in history.raids:
        if owner in past.winners.get(item_id, ()):
            kind = "won"
        elif owner in past.excused:
            kind = "held"
        elif owner not in past.present:
            kind = "absent"
        elif item_id in past.reserved.get(owner, ()):
            kind = "failed" if rules.trigger == "per_raid" or item_id in past.dropped else "held"
        else:
            kind = "changed"
        timeline.append((past.at, 0, kind))
    for at, attempts in history.adjustments.get((owner, item_id), ()):
        timeline.append((at, 1, f"set:{attempts}"))
    timeline.sort(key=lambda t: (t[0], t[1]))
    return [kind for _, _, kind in timeline]


def attempts_for(owner: Owner, item_id: int, history: History, rules: Rules) -> int:
    return streak(outcomes(owner, item_id, history, rules), rules)


def raid_bonuses(db: Session, raid: Raid, rules: Rules) -> dict[tuple[int, int], Bonus]:
    """Bonus de chaque couple (personnage, objet) réservé dans ce raid."""
    history = history_for_raid(db, raid, rules)
    tokens = Counter((r.character_id, r.item_id) for r in raid.reserves)
    characters = {r.character_id: r.character for r in raid.reserves}
    result = {}
    for (char_id, item_id), count in tokens.items():
        n = attempts_for(owner_of(characters[char_id], rules), item_id, history, rules)
        result[(char_id, item_id)] = Bonus(n, bonus_for(n, rules, count), count)
    return result


def _known_items(owner: Owner, history: History) -> set[int]:
    items = {item_id for (o, item_id) in history.adjustments if o == owner}
    for past in history.raids:
        items |= past.reserved.get(owner, set())
    return items


def character_bonuses(db: Session, raid: Raid, character: Character, rules: Rules) -> dict[int, Bonus]:
    """Bonus en cours d'un personnage sur chaque objet où il a un historique dans cette instance."""
    history = history_for_raid(db, raid, rules)
    owner = owner_of(character, rules)
    result = {}
    for item_id in _known_items(owner, history):
        n = attempts_for(owner, item_id, history, rules)
        if n:
            result[item_id] = Bonus(n, bonus_for(n, rules))
    return result


def current_bonuses(db: Session, instance_id: int, character: Character, rules: Rules,
                    raid_type: RaidType | None = None) -> dict[int, Bonus]:
    """Bonus d'un personnage à ce jour dans une instance et un type de raid, tous raids terminés comptés."""
    history = load_history(db, instance_id, datetime.max, rules, raid_type=raid_type)
    owner = owner_of(character, rules)
    result = {}
    for item_id in _known_items(owner, history):
        n = attempts_for(owner, item_id, history, rules)
        if n:
            result[item_id] = Bonus(n, bonus_for(n, rules))
    return result


def standings(db: Session, instance: Instance, rules: Rules,
              raid_type: RaidType | None = None) -> list[tuple[Character, int, Bonus]]:
    """Tous les bonus en cours dans une instance et un type de raid : (personnage, objet, bonus), du plus fort au plus
    faible."""
    history = load_history(db, instance.id, datetime.max, rules, raid_type=raid_type)
    rows = []
    seen: set[Owner] = set()
    for character in db.scalars(select(Character).order_by(Character.is_main.desc(), Character.name)):
        owner = owner_of(character, rules)
        if owner in seen:
            continue
        seen.add(owner)
        for item_id in _known_items(owner, history):
            n = attempts_for(owner, item_id, history, rules)
            if n:
                rows.append((character, item_id, Bonus(n, bonus_for(n, rules))))
    rows.sort(key=lambda r: (-r[2].bonus, r[0].name))
    return rows
