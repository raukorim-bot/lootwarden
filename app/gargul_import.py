"""Lecture de l'export de butin de Gargul (fenêtre « Export » de l'addon), quel que soit le format choisi en jeu.

Formats lus, d'après `Classes/Exporter.lua` de Gargul :
- That's My BiS : `dateTime,character,itemID,offspec,id` puis `2026-12-09,Nom,18205,0,<empreinte>` ;
- personnalisé (défaut `@ID;@DATE @TIME;@WINNER`) et RRobin (`@ID,@DATE @TIME,@WINNER-@REALM`) ;
- DFT : `09/12/2026;[18205];Nom` ;
- JSON : liste d'objets `itemID`, `awardedTo`, `timestamp`, `OS`.
Une ligne est lue champ par champ : le premier nombre est l'objet, le premier mot est le gagnant.
"""

import json
import re
from dataclasses import dataclass
from datetime import date, datetime

# Objets que Gargul renumérote à l'export That's My BiS (la tête d'Onyxia, par exemple) : on accepte les deux.
ALIASES = {18422: 18423, 19002: 19003, 32385: 32386, 44083: 43959, 211452: 209693, 217351: 217350, 221363: 221346}
ALIASES.update({v: k for k, v in list(ALIASES.items())})
DISENCHANTED = "_disenchanted"
MAX_LINES = 600


@dataclass
class Line:
    item_id: int
    winner: str  # nom du personnage tel qu'exporté, royaume éventuel compris
    day: date | None = None
    offspec: bool = False
    raw: str = ""


def _day(token: str) -> date | None:
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", token)
    if m:
        y, mo, d = (int(x) for x in m.groups())
    else:
        m = re.match(r"^(\d{1,2})[/.](\d{1,2})[/.](\d{4})", token)
        if not m:
            return None
        a, b, y = (int(x) for x in m.groups())
        d, mo = (a, b) if b <= 12 else (b, a)  # jour/mois (Europe) ; mois/jour quand ce ne peut être que ça
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def _name(token: str) -> str:
    # Le royaume éventuel (« Nom-Royaume ») reste : sur WoW: Forever un nom peut lui-même porter un tiret.
    return token.strip()[:64]


def _from_json(text: str) -> list[Line] | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if isinstance(data, dict):
        data = list(data.values())
    if not isinstance(data, list):
        return None
    lines = []
    for entry in data[:MAX_LINES]:
        if not isinstance(entry, dict):
            continue
        item, winner, stamp = entry.get("itemID"), entry.get("awardedTo"), entry.get("timestamp")
        if not str(item).isdigit() or not isinstance(winner, str):
            continue
        day = datetime.fromtimestamp(int(stamp)).date() if str(stamp).isdigit() else None
        lines.append(Line(int(item), _name(winner), day, bool(entry.get("OS")), f"{item} -> {winner}"[:120]))
    return lines


def parse(text: str) -> tuple[list[Line], list[str]]:
    """Rend (lignes lues, lignes incomprises)."""
    text = text.strip()
    if text[:1] in "[{":
        found = _from_json(text)
        if found is not None:
            return found, []
    lines, unread = [], []
    tmb = False
    for raw in text.splitlines()[:MAX_LINES]:
        raw = raw.strip()
        if not raw:
            continue
        if raw.lower().startswith("datetime,character"):
            tmb = True
            continue
        fields = [f.strip() for f in re.split(r"[;,\t]", raw)]
        item_id, winner, day = 0, "", None
        for field in fields:
            bare = field.strip("[]")
            when = _day(field)
            if when:
                day = day or when
            elif bare.isdigit():
                if not item_id:  # le premier nombre est l'objet ; les suivants sont des drapeaux
                    item_id = int(bare)
            elif not winner and re.search(r"[^\W\d_]", field):
                winner = field  # le premier mot ; l'empreinte finale de That's My BiS vient après le nom
        if not item_id or not winner:
            unread.append(raw[:120])
            continue
        offspec = tmb and len(fields) >= 4 and fields[3] == "1"
        lines.append(Line(item_id, _name(winner) if winner != DISENCHANTED else DISENCHANTED, day, offspec, raw[:120]))
    return lines, unread
