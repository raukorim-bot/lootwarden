"""Calcul du bonus de chaque réserve à partir de l'historique des raids terminés."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .models import Character, Raid
from .rules import Rules, bonus_for, streak

Owner = tuple[str, int]


def owner_of(character: Character, rules: Rules) -> Owner:
    return ("u", character.user_id) if rules.scope == "account" else ("c", character.id)


@dataclass
class PastRaid:
    present: set[Owner] = field(default_factory=set)
    reserved: dict[Owner, set[int]] = field(default_factory=lambda: defaultdict(set))
    winners: dict[int, set[Owner]] = field(default_factory=lambda: defaultdict(set))
    dropped: set[int] = field(default_factory=set)


@dataclass
class Bonus:
    attempts: int
    bonus: int
    tokens: int = 1


def load_history(db: Session, raid: Raid, rules: Rules) -> list[PastRaid]:
    """Raids terminés de la même instance, antérieurs à celui-ci, du plus ancien au plus récent."""
    past = db.scalars(
        select(Raid)
        .where(Raid.instance_id == raid.instance_id, Raid.status == "done", Raid.id != raid.id,
               Raid.starts_at < raid.starts_at)
        .order_by(Raid.starts_at, Raid.id)
        .options(selectinload(Raid.signups), selectinload(Raid.reserves), selectinload(Raid.awards))
    ).all()
    history = []
    for r in past:
        entry = PastRaid()
        for s in r.signups:
            attended = bool(s.present) or (rules.bench_counts and s.status == "bench")
            if attended:
                entry.present.add(owner_of(s.character, rules))
        for res in r.reserves:
            entry.reserved[owner_of(res.character, rules)].add(res.item_id)
        for a in r.awards:
            entry.winners[a.item_id].add(owner_of(a.character, rules))
            entry.dropped.add(a.item_id)
        history.append(entry)
    return history


def outcomes(owner: Owner, item_id: int, history: list[PastRaid], rules: Rules) -> list[str]:
    result = []
    for past in history:
        if owner in past.winners.get(item_id, ()):
            result.append("won")
        elif owner not in past.present:
            result.append("absent")
        elif item_id in past.reserved.get(owner, ()):
            counted = rules.trigger == "per_raid" or item_id in past.dropped
            result.append("failed" if counted else "held")
        else:
            result.append("changed")
    return result


def attempts_for(owner: Owner, item_id: int, history: list[PastRaid], rules: Rules) -> int:
    return streak(outcomes(owner, item_id, history, rules), rules)


def raid_bonuses(db: Session, raid: Raid, rules: Rules) -> dict[tuple[int, int], Bonus]:
    """Bonus de chaque couple (personnage, objet) réservé dans ce raid."""
    history = load_history(db, raid, rules)
    tokens = Counter((r.character_id, r.item_id) for r in raid.reserves)
    characters = {r.character_id: r.character for r in raid.reserves}
    result = {}
    for (char_id, item_id), count in tokens.items():
        n = attempts_for(owner_of(characters[char_id], rules), item_id, history, rules)
        result[(char_id, item_id)] = Bonus(n, bonus_for(n, rules, count), count)
    return result


def character_bonuses(db: Session, raid: Raid, character: Character, rules: Rules) -> dict[int, Bonus]:
    """Bonus en cours d'un personnage sur chaque objet qu'il a déjà réservé dans cette instance."""
    history = load_history(db, raid, rules)
    owner = owner_of(character, rules)
    item_ids = set()
    for past in history:
        item_ids |= past.reserved.get(owner, set())
    result = {}
    for item_id in item_ids:
        n = attempts_for(owner, item_id, history, rules)
        if n:
            result[item_id] = Bonus(n, bonus_for(n, rules))
    return result
