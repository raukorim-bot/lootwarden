"""Fiches d'objets : caractéristiques lues chez ForeverDB, gardées en base et montrées au survol d'un objet."""

import json
import logging
import threading
import time
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from . import external
from .config import get_settings
from .db import session_factory
from .i18n import Labels
from .models import InstanceItem, Item

log = logging.getLogger("srplus.items")
FRESH = timedelta(days=7)  # au-delà, la fiche est relue (traduction arrivée, objet retouché par le jeu)
RETRY_AFTER = 600  # secondes sans nouvel essai, après un échec, pour un objet survolé
_failed: dict[int, float] = {}

KEPT = ("itemLevel", "requiredLevel", "subclass", "armor", "stats", "damage", "speed", "bonding", "unique", "effects")

# Caractéristiques : identifiant du jeu -> libellé. Une caractéristique absente d'ici garde son nom anglais.
STATS = Labels({0: "Mana", 1: "Vie", 3: "Agilité", 4: "Force", 5: "Intelligence", 6: "Esprit", 7: "Endurance", 12: "Défense",
         13: "Esquive", 14: "Parade", 15: "Blocage", 31: "Toucher", 32: "Coup critique", 36: "Hâte", 37: "Expertise",
         38: "Puissance d'attaque", 39: "Puissance d'attaque à distance", 41: "Soins", 42: "Dégâts des sorts",
         43: "Mana toutes les 5 s", 44: "Pénétration d'armure", 45: "Puissance des sorts", 46: "Vie toutes les 5 s",
         47: "Pénétration des sorts", 48: "Valeur de blocage", 50: "Armure supplémentaire", 51: "Résistance au Feu",
         52: "Résistance au Givre", 53: "Résistance au Sacré", 54: "Résistance à l'Ombre", 55: "Résistance à la Nature",
         56: "Résistance aux Arcanes", 128: "Puissance d'attaque contre les morts-vivants",
         135: "Dégâts des sorts contre les démons"})
TYPES = Labels({"Cloth": "Tissu", "Leather": "Cuir", "Mail": "Mailles", "Plate": "Plaques", "Bow": "Arc",
         "Crossbow": "Arbalète", "Gun": "Arme à feu", "Fist Weapon": "Arme de pugilat", "Polearm": "Arme d'hast",
         "Staff": "Bâton", "Dagger": "Dague", "Axe": "Hache", "Mace": "Masse", "Sword": "Épée", "Wand": "Baguette",
         "Libram": "Libram", "Idol": "Idole", "Totem": "Totem"})
TRIGGERS = Labels({"equip": "Équipé :", "use": "Utiliser :", "chance on hit": "Chances quand vous touchez :"})
BONDING = Labels({"Binds when picked up": "Lié quand ramassé", "Binds when equipped": "Lié quand équipé",
         "Binds when used": "Lié quand utilisé"})


def store(item: Item, data: dict) -> None:
    """Garde la fiche sur l'objet, et complète ce qui lui manquait."""
    summary = external.item_summary(data)
    item.sheet = json.dumps({k: data[k] for k in KEPT if data.get(k) not in (None, "", [], False)}, ensure_ascii=False)
    item.sheet_at = datetime.utcnow()
    item.icon = item.icon or summary["icon"]
    item.slot = item.slot or summary["slot"]
    item.classes = item.classes or external.parse_classes(data.get("classes"))


def ensure(db: Session, item_id: int) -> Item | None:
    """L'objet, lu chez ForeverDB s'il est encore inconnu du site. None s'il n'a pas de nom ou si ForeverDB se tait."""
    item = db.get(Item, item_id)
    if item or not _may_fetch(item_id):
        return item
    data = _fetch(item_id)
    if not data or not data.get("name"):
        return None
    summary = external.item_summary(data)
    item = Item(id=item_id, name=summary["name"][:200], slot="", icon="", classes="",
                quality=4 if summary["quality"] is None else summary["quality"])
    store(item, data)
    db.add(item)
    db.commit()
    return item


def refresh(db: Session, item: Item) -> None:
    """Va chercher la fiche si elle manque. En cas d'échec, ce que le site sait déjà suffit à l'affichage."""
    if item.sheet_at or not _may_fetch(item.id):
        return
    if data := _fetch(item.id):
        store(item, data)
        db.commit()


def _may_fetch(item_id: int) -> bool:
    return bool(get_settings().foreverdb_api_key) and time.monotonic() >= _failed.get(item_id, 0)


def _fetch(item_id: int) -> dict | None:
    try:
        data = external.foreverdb_item_data(item_id)
        _failed.pop(item_id, None)
        return data
    except Exception as exc:  # réseau, quota, objet inconnu : le survol ne doit jamais casser une page
        log.info("fiche de l'objet %s : %s", item_id, type(exc).__name__)
        _failed[item_id] = time.monotonic() + RETRY_AFTER
        return None


def describe(item: Item) -> dict:
    """La fiche prête à afficher, dans la langue du site."""
    raw = json.loads(item.sheet) if item.sheet else {}
    damage, speed = raw.get("damage") or {}, raw.get("speed")
    low, high = damage.get("min"), damage.get("max")
    school = damage.get("school") or ""
    subclass = raw.get("subclass") or ""
    return {
        "level": raw.get("itemLevel"), "required": raw.get("requiredLevel"), "armor": raw.get("armor"),
        "type": "" if subclass in ("Miscellaneous", "Quest", "Shield", "Thrown") else TYPES.get(subclass, subclass),
        "bonding": BONDING.get(raw.get("bonding"), raw.get("bonding") or ""), "unique": bool(raw.get("unique")),
        "low": low, "high": high, "speed": speed, "school": "" if school == "Physical" else school,
        "dps": round((low + high) / 2 / speed, 1) if low and high and speed else None,
        "stats": [(s["value"], STATS.get(s.get("statId"), s.get("stat") or "")) for s in raw.get("stats") or []
                  if s.get("value")],
        "effects": [(TRIGGERS.get(e.get("trigger"), ""), e["text"]) for e in raw.get("effects") or [] if e.get("text")],
    }


def fill_sheets(stop: threading.Event, pause: float = 3) -> int:
    """Remplit d'avance les fiches des tables de butin, sans hâte (30 appels par minute au plus chez ForeverDB)."""
    with session_factory()() as db:
        old = datetime.utcnow() - FRESH
        wanted = db.scalars(select(Item.id).where(Item.id.in_(select(InstanceItem.item_id)),
                                                  or_(Item.sheet_at.is_(None), Item.sheet_at < old))).all()
    done = 0
    for item_id in wanted:
        if stop.wait(pause):
            break
        with session_factory()() as db:
            item = db.get(Item, item_id)
            if not item:
                continue
            try:
                store(item, external.foreverdb_item_data(item_id))
                done += 1
            except external.UnknownReference:
                item.sheet_at = datetime.utcnow()  # pas de fiche chez ForeverDB : on reverra dans une semaine
            except external.ExternalError as exc:
                log.info("fiches d'objets interrompues : %s", exc)  # quota ou clé : inutile d'insister
                break
            db.commit()
    return done
