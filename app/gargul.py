"""Chaîne d'import des réserves pour l'addon Gargul.

Format lu dans Gargul (Classes/SoftRes.lua, importGargulData) : JSON, compressé en zlib, encodé en
base64 standard. Le bonus de Gargul (`bonusrolls`) est par joueur et non par objet : il n'est rempli
que si toutes les réserves du joueur portent le même bonus. Le détail par objet va dans la note.
"""

import base64
import json
import zlib
from dataclasses import dataclass, field


@dataclass
class Player:
    name: str
    wow_class: str
    items: list[int]  # un identifiant par jeton, répété en cas de doublon
    bonuses: dict[int, int] = field(default_factory=dict)  # objet -> bonus
    item_names: dict[int, str] = field(default_factory=dict)
    note: str = ""


def build_payload(*, raid_id: str, url: str, starts_at: int, created_at: int, hidden: bool,
                  players: list[Player], hard_reserves: list[dict], consumed_on_use: bool,
                  discord_url: str = "") -> dict:
    soft, bonus_rolls = [], []
    for p in players:
        if not p.items:
            continue
        parts = [f"{p.item_names.get(i, i)} +{b}" for i, b in p.bonuses.items() if b > 0]
        note = " | ".join(x for x in [p.note, ("SR+ " + ", ".join(parts)) if parts else ""] if x)
        soft.append({
            "name": p.name,
            "class": p.wow_class,
            "note": note,
            "plusOnes": 0,
            "items": [{"id": i} for i in p.items],
        })
        values = {p.bonuses.get(i, 0) for i in set(p.items)}
        if len(values) == 1 and (bonus := values.pop()) > 0:
            bonus_rolls.append({"name": p.name, "bonus": bonus})
    return {
        "metadata": {
            "id": raid_id,
            "url": url,
            "createdAt": created_at,
            "updatedAt": created_at,
            "raidStartsAt": starts_at,
            "hidden": hidden,
            "discordUrl": discord_url,
            "bonusrolls_consumed_on_use": consumed_on_use,
        },
        "softreserves": soft,
        "hardreserves": hard_reserves,
        "bonusrolls": bonus_rolls,
    }


def encode(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(zlib.compress(raw, 9)).decode("ascii")


def decode(data: str) -> dict:
    return json.loads(zlib.decompress(base64.b64decode(data)).decode("utf-8"))
