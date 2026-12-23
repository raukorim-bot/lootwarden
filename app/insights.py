"""Lectures de la base pour les pages de suivi : fiche de joueur, tableau de bord, bilan de raid, calendrier, souhaits.

Rien n'est écrit ici, hors les souhaits. Tout part des raids terminés : présences, réserves, attributions.
"""

import calendar
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .config import get_settings
from .deps import to_timestamp
from .engine import attempts_for, load_history, owner_of, raid_bonuses
from .i18n import Labels, Words, t
from .models import ROLES, Absence, Award, Character, InstanceItem, Item, Raid, Reserve, Signup, User, Wish
from .raid_types import tracked_ids
from .rules import Rules, bonus_for, effective_rules, raid_type_of

VERDICTS = Labels({"taken": "Pris", "bench": "Remplaçant", "out": "Non pris", "absent": "Absent"})
WEEKDAYS = Words(["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"])
MONTHS = Words(["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre",
          "décembre"])


def verdict(signup: Signup) -> str:
    """Ce qu'un raid terminé a été pour cette inscription : pris, remplaçant, non pris ou absent."""
    if signup.status == "out":
        return "out"
    if signup.status == "bench":
        return "bench"
    if signup.status in ("signed", "confirmed") and signup.present:
        return "taken"
    return "absent"


def _done_raids(db: Session) -> list[Raid]:
    """Raids terminés, du plus ancien au plus récent, tous types confondus."""
    return list(db.scalars(
        select(Raid).where(Raid.status == "done").order_by(Raid.starts_at, Raid.id)
        .options(selectinload(Raid.instance), selectinload(Raid.signups).selectinload(Signup.character),
                 selectinload(Raid.awards).selectinload(Award.item), selectinload(Raid.awards).selectinload(Award.character),
                 selectinload(Raid.reserves))))


def _best(verdicts: list[str]) -> str:
    """Un joueur venu avec un personnage est venu : le meilleur de ses verdicts du soir."""
    return min(verdicts, key=list(VERDICTS).index)


def _rate(row: dict) -> int | None:
    """Assiduité : part des raids où le joueur était disponible (pris, remplaçant ou non pris) parmi ceux où il a répondu."""
    total = row["taken"] + row["bench"] + row["out"] + row["absent"]
    return round(100 * (total - row["absent"]) / total) if total else None


# ---------- Fiche de joueur ----------

def player_record(db: Session, player: User) -> dict:
    """Parcours du joueur sur les raids terminés : décompte, assiduité, derniers raids, objets obtenus."""
    mine = {c.id for c in player.characters}
    counts = dict.fromkeys(VERDICTS, 0)
    nights, roles = [], Counter()
    tracked = tracked_ids(db)
    for raid in _done_raids(db):
        entries = [s for s in raid.signups if s.character_id in mine]
        if not entries:
            continue
        kind = _best([verdict(s) for s in entries])
        entry = next(s for s in entries if verdict(s) == kind)
        if raid.type_id in tracked:  # un raid ponctuel reste dans le parcours, sans compter dans l'assiduité
            counts[kind] += 1
            if kind == "taken":
                roles[entry.role] += 1
        nights.append({"raid": raid, "character": entry.character, "role": entry.role, "verdict": kind,
                       "awards": [a for a in raid.awards if a.character_id in mine]})
    awards = db.scalars(select(Award).where(Award.character_id.in_(mine or {0})).order_by(Award.created_at.desc())
                        .options(selectinload(Award.item), selectinload(Award.character), selectinload(Award.raid))).all()
    return {**counts, "rate": _rate(counts), "nights": nights[::-1], "awards": awards,
            "roles": [(ROLES[key], n) for key, n in roles.most_common()]}


# ---------- Liste de souhaits ----------

def wishes_of(db: Session, character_ids: set[int]) -> list[dict]:
    """Souhaits de ces personnages, avec l'instance où l'objet tombe et s'il a déjà été obtenu."""
    if not character_ids:
        return []
    rows = db.scalars(select(Wish).where(Wish.character_id.in_(character_ids)).order_by(Wish.id)
                      .options(selectinload(Wish.item), selectinload(Wish.character))).all()
    won = set(db.execute(select(Award.character_id, Award.item_id).where(Award.character_id.in_(character_ids))).tuples())
    where = {}
    for li in db.scalars(select(InstanceItem).where(InstanceItem.item_id.in_({w.item_id for w in rows} or {0}))
                         .options(selectinload(InstanceItem.instance))):
        where.setdefault(li.item_id, li)
    return [{"wish": w, "item": w.item, "character": w.character, "won": (w.character_id, w.item_id) in won,
             "source": where.get(w.item_id)} for w in rows if w.character and w.item]


def demand(db: Session, item_ids: set[int]) -> dict[int, list[Character]]:
    """Qui souhaite encore chaque objet (ceux qui l'ont déjà obtenu ne comptent plus)."""
    if not item_ids:
        return {}
    won = set(db.execute(select(Award.character_id, Award.item_id).where(Award.item_id.in_(item_ids))).tuples())
    wanted: dict[int, list[Character]] = defaultdict(list)
    for w in db.scalars(select(Wish).where(Wish.item_id.in_(item_ids)).options(selectinload(Wish.character))):
        if w.character and (w.character_id, w.item_id) not in won:
            wanted[w.item_id].append(w.character)
    for names in wanted.values():
        names.sort(key=lambda c: c.name)
    return wanted


def toggle_wish(db: Session, character: Character, item_id: int, on: bool) -> bool:
    """Ajoute ou retire un souhait. Rend vrai si l'objet est souhaité à la sortie."""
    wish = db.scalar(select(Wish).where(Wish.character_id == character.id, Wish.item_id == item_id))
    if on and not wish and db.get(Item, item_id):
        db.add(Wish(character_id=character.id, item_id=item_id))
    elif not on and wish:
        db.delete(wish)
    db.commit()
    return on


# ---------- Bilan d'un raid ----------

def raid_report(db: Session, raid: Raid, rules: Rules | None = None) -> dict:
    """Ce qu'un raid terminé a donné : présences, butin, et les bonus qu'il a fait bouger."""
    rules = rules or effective_rules(db, raid)
    groups: dict[str, list[Signup]] = {key: [] for key in VERDICTS}
    for s in sorted(raid.signups, key=lambda s: s.character.name):
        groups[verdict(s)].append(s)
    before = raid_bonuses(db, raid, rules) if rules.loot_mode == "sr" else {}
    after_history = load_history(db, raid.instance_id, raid.starts_at + timedelta(seconds=1), rules,
                                 raid_type=raid_type_of(db, raid))
    won = {(a.character_id, a.item_id) for a in raid.awards}
    items = {r.item_id: r.item for r in raid.reserves}
    characters = {r.character_id: r.character for r in raid.reserves}
    changes = []
    for (char_id, item_id), old in before.items():
        if (char_id, item_id) in won:
            continue
        attempts = attempts_for(owner_of(characters[char_id], rules), item_id, after_history, rules)
        new = bonus_for(attempts, rules, old.tokens)
        if new != old.bonus:
            changes.append({"character": characters[char_id], "item": items[item_id], "before": old.bonus, "after": new})
    changes.sort(key=lambda c: (-c["after"], c["character"].name, c["item"].name))
    awards = sorted(raid.awards, key=lambda a: a.id)
    upcoming = db.scalar(select(Raid).where(Raid.status != "done", Raid.type_id == raid.type_id, Raid.starts_at > raid.starts_at)
                         .order_by(Raid.starts_at))
    plus = Counter(a.character_id for a in awards if a.kind == "ms")
    names = {a.character_id: a.character for a in awards}
    return {"groups": groups, "awards": awards, "changes": changes, "next": upcoming, "ms": rules.loot_mode == "ms_os",
            "plus": sorted(((names[i], n) for i, n in plus.items()), key=lambda p: (-p[1], p[0].name)),
            "served": sum(1 for a in awards if a.kind == "sr"), "reserves": len(raid.reserves)}


# ---------- Tableau de bord de la guilde ----------

def dashboard(db: Session) -> dict:
    tracked = tracked_ids(db)
    raids = [r for r in _done_raids(db) if r.type_id in tracked]  # les raids ponctuels restent hors statistiques
    per_raid, by_day, role_sum, class_sum = [], defaultdict(list), Counter(), Counter()
    players: dict[int, dict] = {}
    loot_by_player: Counter = Counter()
    last_loot: dict[int, datetime] = {}
    kinds: Counter = Counter()
    boss_of = {(li.instance_id, li.item_id): li.boss or "Autres" for li in db.scalars(select(InstanceItem))}
    by_boss: Counter = Counter()
    for raid in raids:
        seen: dict[int, list[str]] = defaultdict(list)
        counts = dict.fromkeys(VERDICTS, 0)
        for s in raid.signups:
            kind = verdict(s)
            seen[s.character.user_id].append(kind)
            if kind == "taken":
                role_sum[s.role] += 1
                class_sum[s.character.wow_class] += 1
        for user_id, kinds_seen in seen.items():
            kind = _best(kinds_seen)
            counts[kind] += 1
            row = players.setdefault(user_id, dict.fromkeys(VERDICTS, 0))
            row[kind] += 1
        per_raid.append({"raid": raid, **counts, "fill": min(100, round(100 * counts["taken"] / max(1, raid.instance.size))),
                         "loot": len(raid.awards)})
        by_day[raid.starts_at.weekday()].append(counts["taken"])
        for a in raid.awards:
            loot_by_player[a.character.user_id] += 1
            last_loot[a.character.user_id] = max(last_loot.get(a.character.user_id, raid.starts_at), raid.starts_at)
            kinds[a.kind] += 1
            by_boss[(raid.instance.name, boss_of.get((raid.instance_id, a.item_id), "Autres"))] += 1
    users = {u.id: u for u in db.scalars(select(User).options(selectinload(User.characters)))}
    roster = []
    for user_id, row in players.items():
        if user_id in users:
            roster.append({"user": users[user_id], **row, "rate": _rate(row), "loot": loot_by_player.get(user_id, 0),
                           "last_loot": last_loot.get(user_id)})
    roster.sort(key=lambda r: (-(r["rate"] or 0), -r["taken"], r["user"].username.lower()))
    n = max(1, len(raids))
    reserved = Counter(r.item_id for r in db.scalars(select(Reserve).join(Raid).where(Raid.status != "done")))
    wished = Counter({item_id: len(chars) for item_id, chars in demand(
        db, set(db.scalars(select(Wish.item_id).distinct()))).items()})
    names = {i.id: i for i in db.scalars(select(Item).where(Item.id.in_(set(reserved) | set(wished) or {0})))}
    rates = [r["rate"] for r in roster if r["rate"] is not None]
    total_loot = sum(kinds.values())
    return {
        "raids": len(raids), "per_raid": per_raid[-12:][::-1], "roster": roster,
        "average": round(sum(r["taken"] for r in per_raid) / n, 1) if raids else 0,
        "rate": round(sum(rates) / len(rates)) if rates else None,
        "loot": total_loot, "served": round(100 * kinds["sr"] / total_loot) if total_loot else None,
        "days": [(WEEKDAYS[d], len(v), round(sum(v) / len(v), 1)) for d, v in sorted(by_day.items())],
        "roles": [(ROLES[key], round(role_sum[key] / n, 1)) for key in ROLES],
        "classes": class_sum.most_common(), "class_max": max(class_sum.values(), default=1),
        "bosses": [(instance, boss, count) for (instance, boss), count in by_boss.most_common(15)],
        "reserved": [(names[i], c) for i, c in reserved.most_common(10) if i in names],
        "wished": [(names[i], c) for i, c in wished.most_common(10) if i in names],
        "peak": max((r["taken"] for r in per_raid), default=1) or 1,
    }


# ---------- Calendrier ----------

def my_answer(entries: list, away: bool) -> str:
    """Où en est le joueur pour ce raid, d'un mot : in (inscrit ou pris), bench (remplaçant), maybe (peut-être),
    out (absent ou non pris, ou absence annoncée ce jour-là), none (pas encore répondu)."""
    statuses = {s.status for s in entries}
    for status, answer in (("confirmed", "in"), ("signed", "in"), ("bench", "bench"), ("tentative", "maybe")):
        if status in statuses:
            return answer
    return "out" if statuses or away else "none"


def month_view(db: Session, year: int, month: int, viewer: User) -> dict:
    """La grille du mois : raids et absences annoncées, jour par jour."""
    weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(year, month)
    first, last = weeks[0][0], weeks[-1][-1]
    raids = db.scalars(select(Raid).where(Raid.starts_at >= datetime.combine(first, datetime.min.time()),
                                          Raid.starts_at < datetime.combine(last + timedelta(days=1), datetime.min.time()))
                       .order_by(Raid.starts_at).options(selectinload(Raid.instance), selectinload(Raid.signups))).all()
    absences = db.scalars(select(Absence).where(Absence.starts_on <= last, Absence.ends_on >= first)
                          .order_by(Absence.starts_on, Absence.id).options(selectinload(Absence.user))).all()
    mine = {c.id for c in viewer.characters}
    by_day: dict[date, dict] = {day: {"day": day, "raids": [], "away": [], "me_away": False} for week in weeks for day in week}
    for a in absences:
        day = max(a.starts_on, first)
        while day <= min(a.ends_on, last):
            by_day[day]["away"].append(a)
            by_day[day]["me_away"] = by_day[day]["me_away"] or a.user_id == viewer.id
            day += timedelta(days=1)
    for raid in raids:
        entries = [s for s in raid.signups if s.character_id in mine]
        by_day[raid.starts_at.date()]["raids"].append(
            {"raid": raid, "me": my_answer(entries, by_day[raid.starts_at.date()]["me_away"])})
    before = date(year, month, 1) - timedelta(days=1)
    after = date(year, month, 28) + timedelta(days=7)
    return {"weeks": [[by_day[day] for day in week] for week in weeks], "month": month, "year": year,
            "title": f"{MONTHS[month - 1]} {year}", "previous": f"{before.year}-{before.month:02d}",
            "following": f"{after.year}-{after.month:02d}", "busy": bool(raids or absences)}


def _ics_text(value: str) -> str:
    for old, new in (("\\", "\\\\"), (";", "\\;"), (",", "\\,"), ("\r", ""), ("\n", "\\n")):
        value = value.replace(old, new)
    return value


def _utc(moment: datetime) -> str:
    return datetime.fromtimestamp(to_timestamp(moment), UTC).strftime("%Y%m%dT%H%M%SZ")


def ics_feed(db: Session, viewer: User, now: datetime) -> str:
    """Flux iCalendar du joueur : les raids du mois écoulé et à venir, et ses propres absences."""
    settings = get_settings()
    site = settings.public_url.rstrip("/")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Raid SR+//FR", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
             f"X-WR-CALNAME:{_ics_text('Raids ' + settings.guild_name)}"]
    stamp = _utc(now)
    raids = db.scalars(select(Raid).where(Raid.starts_at >= now - timedelta(days=31)).order_by(Raid.starts_at)
                       .options(selectinload(Raid.instance))).all()
    for raid in raids:
        lines += ["BEGIN:VEVENT", f"UID:raid-{raid.public_id}@raid-srplus", f"DTSTAMP:{stamp}",
                  f"DTSTART:{_utc(raid.starts_at)}", f"DTEND:{_utc(raid.starts_at + timedelta(hours=3))}",
                  f"SUMMARY:{_ics_text(raid.title)}", f"LOCATION:{_ics_text(raid.instance.name)}",
                  f"DESCRIPTION:{_ics_text(t("Inscription et réserves : ") + site + '/raids/' + raid.public_id)}",
                  f"URL:{site}/raids/{raid.public_id}", "END:VEVENT"]
    for a in db.scalars(select(Absence).where(Absence.user_id == viewer.id, Absence.ends_on >= now.date() - timedelta(days=31))):
        lines += ["BEGIN:VEVENT", f"UID:absence-{a.id}@raid-srplus", f"DTSTAMP:{stamp}",
                  f"DTSTART;VALUE=DATE:{a.starts_on:%Y%m%d}", f"DTEND;VALUE=DATE:{a.ends_on + timedelta(days=1):%Y%m%d}",
                  "SUMMARY:" + t("Absence annoncée à la guilde"), "TRANSP:TRANSPARENT", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
