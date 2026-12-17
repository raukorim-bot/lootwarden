"""Tables de butin : synchronisation ForeverDB (tâche de fond) et import manuel."""

import logging
import threading
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import external, items
from .config import get_settings
from .db import session_factory
from .i18n import t
from .models import HardReserve, Instance, InstanceItem, Item, Raid, Reserve

log = logging.getLogger("srplus.loot")


def _misfiled(instance: Instance, item_id: int, published: set) -> InstanceItem | None:
    """Une ligne saisie à la main pour cet objet, sous un boss où ForeverDB ne le publie pas."""
    return next((li for li in instance.loot
                 if li.manual and li.item_id == item_id and (li.item_id, li.boss) not in published), None)


def upsert_loot(db: Session, instance: Instance, rows: list[dict], manual: bool) -> int:
    """Ajoute ou met à jour des objets. Rend le nombre de lignes de butin ajoutées."""
    existing = {(li.item_id, li.boss) for li in instance.loot}
    published = {(row["id"], row.get("boss", "")) for row in rows}
    added = 0
    for row in rows:
        item = db.get(Item, row["id"])
        if not item:
            item = Item(id=row["id"], name=row["name"])
            db.add(item)
        item.name = row["name"]
        item.quality = row.get("quality", item.quality if item.quality is not None else 4)
        for attr in ("slot", "icon", "classes"):
            if row.get(attr):
                setattr(item, attr, row[attr])
        key = (row["id"], row.get("boss", ""))
        if key in existing:
            for li in instance.loot:
                if (li.item_id, li.boss) == key:
                    if manual:
                        li.hidden = None  # ressaisi par un officier : l'objet revient dans la table
                    elif row.get("chance") is not None and not li.manual:
                        li.chance = row["chance"]
        elif not manual and (moved := _misfiled(instance, row["id"], published)):
            # Saisi à la main sous un autre boss (ou sans boss) que celui de ForeverDB : la ligne change de boss,
            # au lieu d'apparaître deux fois. Retirée par un officier, elle le reste.
            existing.discard((moved.item_id, moved.boss))
            moved.boss = row.get("boss", "")
            if moved.chance is None:
                moved.chance = row.get("chance")
            existing.add(key)
        else:
            db.add(InstanceItem(instance_id=instance.id, item_id=row["id"], boss=row.get("boss", ""),
                                chance=row.get("chance"), manual=manual))
            existing.add(key)
            added += 1
    return added


def parse_manual(text: str) -> tuple[list[dict], list[str]]:
    """Une ligne par objet : identifiant ; nom ; boss ; qualité (0-5) ; emplacement ; classes."""
    rows, errors = [], []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = [p.strip() for p in line.replace("\t", ";").split(";")]
        if len(parts) < 2 or not parts[0].isdigit() or not parts[1]:
            errors.append(t("ligne {number} : attendu « identifiant ; nom ; boss ; qualité ; emplacement ; classes »",
                            number=number))
            continue
        parts += [""] * (6 - len(parts))
        rows.append({
            "id": int(parts[0]), "name": parts[1], "boss": parts[2],
            "quality": int(parts[3]) if parts[3].isdigit() and int(parts[3]) <= 5 else 4,
            "slot": parts[4], "classes": external.parse_classes(parts[5]),
        })
    return rows, errors


def wanted(row: dict) -> bool:
    """Un objet vu dans Forever est repris dès la qualité réglée ; un objet seulement connu de Classic, plus haut."""
    s = get_settings()
    floor = s.foreverdb_min_quality if row.get("source", "seen") == "seen" else s.foreverdb_classic_min_quality
    return row.get("quality", 4) >= floor


def drop_stale(db: Session, instance: Instance, rows: list[dict]) -> int:
    """Retire les lignes lues autrefois chez ForeverDB et qu'il ne publie plus, sauf objet saisi à la main ou réservé."""
    current = {(row["id"], row.get("boss", "")) for row in rows}
    reserved = set()
    for model in (Reserve, HardReserve):
        reserved.update(db.scalars(select(model.item_id).join(Raid).where(Raid.instance_id == instance.id)).all())
    removed = 0
    for li in list(instance.loot):
        if not li.manual and not li.hidden and (li.item_id, li.boss) not in current and li.item_id not in reserved:
            instance.loot.remove(li)
            db.delete(li)
            removed += 1
    return removed


def sync_instance(db: Session, instance: Instance) -> str:
    """Synchronise une instance depuis ForeverDB. Rend le message d'état (aussi stocké)."""
    try:
        sheet = external.foreverdb_dungeon(instance.source_ref or instance.slug)
        instance.source_ref = sheet["id"]  # le numéro : plus de recherche par nom au passage suivant
        if sheet["bosses"]:
            instance.bosses = chr(10).join(sheet["bosses"])
        instance.synced_at = datetime.utcnow()
        rows = [row for row in sheet["items"] if wanted(row)]
        if rows:
            added = upsert_loot(db, instance, rows, manual=False)
            removed = drop_stale(db, instance, rows)
            unconfirmed = sum(1 for row in rows if row.get("source", "seen") != "seen")
            instance.sync_status = t("OK : {rows} objets lus, {added} ajoutés.", rows=len(rows), added=added)
            if removed:
                instance.sync_status += t(" {removed} retirés (ForeverDB ne les publie plus).", removed=removed)
            if unconfirmed:
                instance.sync_status += (t(" {unconfirmed} viennent de Classic et ne sont pas encore confirmés dans "
                                           "Forever : à vérifier.",
                                           unconfirmed=unconfirmed))
        elif sheet["items"]:
            instance.sync_status = (t("ForeverDB publie {items} objets pour cette instance, aucun de la qualité "
                                      "retenue (FOREVERDB_MIN_QUALITY, FOREVERDB_CLASSIC_MIN_QUALITY).",
                                      items=len(sheet['items'])))
        else:
            known = t("{seen} vus dans Forever, {classic} connus de Classic",
                      seen=sheet['seen'], classic=sheet['classic'])
            bosses = f" Boss : {', '.join(sheet['bosses'])}." if sheet["bosses"] else ""
            instance.sync_status = (t("ForeverDB ne publie pas encore le butin de cette instance ({known}).{bosses} "
                                      "Ajoutez les objets ci-dessous en attendant.",
                                      known=known, bosses=bosses))
    except external.ExternalError as exc:
        # Une instance pas encore dans la base de ForeverDB n'est pas une panne : on réessaiera au prochain passage.
        waiting = isinstance(exc, external.UnknownInstance)
        if waiting:
            instance.sync_status = (t("En attente : {exc} Nouvel essai automatique toutes les {loot_sync_hours:g} h.",
                                      exc=exc, loot_sync_hours=get_settings().loot_sync_hours))
        else:
            instance.sync_status = t("Échec : {exc}", exc=exc)
    except Exception as exc:  # réseau, JSON : on garde la table en place
        log.exception("synchronisation %s", instance.slug)
        instance.sync_status = t("Échec : {exc}", exc=type(exc).__name__)
    db.commit()
    return instance.sync_status


def sync_all() -> None:
    with session_factory()() as db:
        for instance in db.scalars(select(Instance)).all():
            sync_instance(db, instance)


def start_background_sync(stop: threading.Event) -> threading.Thread | None:
    settings = get_settings()
    if settings.loot_sync_hours <= 0 or not settings.foreverdb_api_key:
        return None

    def loop():
        while not stop.wait(5):
            try:
                sync_all()
                items.fill_sheets(stop)
            except Exception:
                log.exception("synchronisation du butin")
            if stop.wait(settings.loot_sync_hours * 3600):
                break

    thread = threading.Thread(target=loop, name="loot-sync", daemon=True)
    thread.start()
    return thread
