"""Import des tables de butin de la phase 1 depuis la page de Method, complétées par ForeverDB.

    python tools/import_method_loot.py                 # écrit un fichier par instance dans ./butin-method/
    python tools/import_method_loot.py --only hyjal-summit
    python tools/import_method_loot.py --apply         # écrit aussi dans la base (DATABASE_URL)

Tant que ForeverDB ne publie pas le butin d'un raid, la synchronisation n'a rien à lire. La page de Method
(https://www.method.gg) donne, pour chaque boss, les objets avec leur numéro (liens Wowhead) : on en tire
« numéro + boss », et la fiche objet de ForeverDB fournit le nom, la qualité, l'emplacement et l'icône.

Sans --apply, chaque fichier `<instance>.txt` se colle tel quel dans « Importer des objets » de la page de
l'instance (les icônes ne passent pas par ce formulaire). Avec --apply, les objets sont écrits comme saisis
à la main : la synchronisation ne les retire pas, et un objet déjà dans la table (même retiré par un
officier) n'est pas touché. Pensez à créditer Method si la table est publique.

ForeverDB limite à 30 appels par minute : compter une dizaine de minutes au premier passage, les fiches
sont ensuite gardées dans un fichier (--cache).
"""

import argparse
import html
import json
import re
import sys
import tempfile
import time
from pathlib import Path

try:
    ROOT = Path(__file__).resolve().parent.parent
except NameError:  # lu sur l'entrée standard (docker compose exec -T app python - < ce fichier)
    ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from app import external  # noqa: E402
from app.i18n import t  # noqa: E402

PAGE = "https://www.method.gg/wow-forever/all-wow-forever-phase-1-raid-loot-hyjal-summit-the-barrow-deeps-and-onyxias-lair"
USER_AGENT = "Mozilla/5.0 (compatible; lootwarden-import)"

# Titre de section chez Method -> instance du site.
RAIDS = {"Hyjal Summit": "hyjal-summit", "The Barrow Deeps": "barrow-deeps", "Onyxia's Lair": "onyxias-lair"}
# Method nomme certains boss par leur créature, ForeverDB (et le site) par la rencontre.
BOSSES = {
    "hyjal-summit": {
        "Bandalar": "Bandalar, Summit Guardian",
        "Sylvestris Dusksong": "Sylvestris and Stormwraith",
        "Anara Chillwind": "Priestess of the Eclipse",
        "Elder Minderel": "The Restoration of Ala'ro",
    },
}
TRASH = "Raid Trash"
# Jetons de set : la fin du nom dit quelles classes peuvent l'échanger (comme les heaumes d'Onyxia sur ForeverDB).
TOKENS = {"of the Harbinger": "shaman,warlock,warrior", "of the Sentinel": "paladin,priest,rogue",
          "of the Warden": "druid,hunter,mage"}

_BLOCK = re.compile(r"<h2[^>]*>(.*?)</h2>|<h3[^>]*>(.*?)</h3>|<tr>(.*?)</tr>", re.S)
_ROW = re.compile(r'item=(\d+)"[^>]*>(.*?)</a>\s*</td>\s*<td[^>]*>(.*?)</td>', re.S)


def _text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", fragment)).split())


def parse_page(page: str) -> dict[str, list[dict]]:
    """Rend, par instance, les lignes {id, name, boss, kind} lues dans les tableaux de la page."""
    tables: dict[str, list[dict]] = {slug: [] for slug in RAIDS.values()}
    slug = boss = None
    for h2, h3, row in _BLOCK.findall(page):
        if h2:
            slug, boss = RAIDS.get(_text(h2).removesuffix(" Boss Loot")), None
        elif h3:
            title = _text(h3)
            boss = title.removesuffix(" Loot Table") if title.endswith(" Loot Table") else None
        elif slug and boss and (found := _ROW.search(row)):
            name = TRASH if boss == TRASH else BOSSES.get(slug, {}).get(boss, boss)
            tables[slug].append({"id": int(found.group(1)), "name": _text(found.group(2)),
                                 "boss": t(external.TRASH) if name == TRASH else name, "kind": _text(found.group(3))})
    return tables


def slot_from_kind(kind: str) -> str:
    """« Fist Weapon Off Hand » -> emplacement : le plus long suffixe connu."""
    words = kind.split()
    for start in range(len(words)):
        if label := external.slot_label(None, " ".join(words[start:])):
            return label
    return ""


def item_sheet(item_id: int, cache: dict, pause: float) -> dict:
    """Fiche ForeverDB d'un objet (gardée en cache), ou {} si ForeverDB ne le connaît pas ou ne répond pas."""
    key = str(item_id)
    if key in cache:
        return cache[key]
    unknown = t("ForeverDB ne connaît pas cette référence.")
    for attempt in range(4):
        time.sleep(pause if attempt == 0 else 30)
        try:
            cache[key] = external.foreverdb_item(item_id)
            return cache[key]
        except external.ExternalError as exc:
            if str(exc) == unknown:
                cache[key] = {}
                return {}
            print(f"  objet {item_id} : {exc}", file=sys.stderr)
        except httpx.HTTPError as exc:
            print(f"  objet {item_id} : {type(exc).__name__}", file=sys.stderr)
    return {}  # pas mis en cache : on réessaiera au prochain passage


def complete(rows: list[dict], cache: dict, pause: float) -> list[dict]:
    done = []
    for row in rows:
        sheet = item_sheet(row["id"], cache, pause)
        quality = sheet.get("quality")
        classes = next((keys for ending, keys in TOKENS.items()
                        if row["name"].startswith("Corrupted ") and row["name"].endswith(ending)), "")
        done.append({"id": row["id"], "name": sheet.get("name") or row["name"], "boss": row["boss"],
                     "quality": 4 if quality is None else quality, "classes": classes,
                     "slot": sheet.get("slot") or slot_from_kind(row["kind"]), "icon": sheet.get("icon", "")})
    return done


def manual_lines(rows: list[dict]) -> str:
    """Le format du formulaire d'import : identifiant ; nom ; boss ; qualité ; emplacement ; classes."""
    clean = lambda value: str(value).replace(";", ",")  # noqa: E731
    return "".join(f"{r['id']} ; {clean(r['name'])} ; {clean(r['boss'])} ; {r['quality']} ; {clean(r['slot'])} ; "
                   f"{r['classes']}\n"
                   for r in rows)


def apply(tables: dict[str, list[dict]]) -> None:
    from sqlalchemy import select

    from app import loot
    from app.db import init_engine, session_factory
    from app.models import Instance

    init_engine()
    with session_factory()() as db:
        for slug, rows in tables.items():
            instance = db.scalar(select(Instance).where(Instance.slug == slug))
            if not instance:
                print(f"{slug} : instance absente de la base, rien d'écrit.")
                continue
            present = {li.item_id for li in instance.loot}
            fresh = [row for row in rows if row["id"] not in present]
            added = loot.upsert_loot(db, instance, fresh, manual=True)
            db.commit()
            print(f"{slug} : {added} lignes ajoutées, {len(rows) - len(fresh)} déjà présentes.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Tables de butin de la phase 1 : Method + ForeverDB.")
    parser.add_argument("--page", help="fichier HTML déjà téléchargé, au lieu de lire la page de Method")
    parser.add_argument("--only", action="append", choices=sorted(RAIDS.values()), help="une instance (répétable)")
    parser.add_argument("--out", default="butin-method", help="dossier des fichiers à coller (défaut : butin-method)")
    parser.add_argument("--cache", default=str(Path(tempfile.gettempdir()) / "lootwarden-method-items.json"),
                        help="fichier où garder les fiches lues chez ForeverDB")
    parser.add_argument("--pause", type=float, default=2.2, help="secondes entre deux appels à ForeverDB")
    parser.add_argument("--apply", action="store_true", help="écrit dans la base (DATABASE_URL)")
    args = parser.parse_args()

    if args.page:
        page = Path(args.page).read_text(encoding="utf-8")
    else:
        response = httpx.get(PAGE, headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True)
        response.raise_for_status()
        page = response.text
    tables = {slug: rows for slug, rows in parse_page(page).items() if not args.only or slug in args.only}
    if not any(tables.values()):
        print("Aucun tableau de butin reconnu : la page de Method a dû changer de forme.", file=sys.stderr)
        return 1

    cache_file = Path(args.cache)
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        for slug, rows in tables.items():
            tables[slug] = complete(rows, cache, args.pause)
            unknown = sum(1 for row in rows if not cache.get(str(row["id"])))
            (out / f"{slug}.txt").write_text(manual_lines(tables[slug]), encoding="utf-8")
            bosses = len({row["boss"] for row in rows})
            print(f"{slug} : {len(rows)} objets, {bosses} sources, {unknown} sans fiche ForeverDB -> {out / (slug + '.txt')}")
    finally:
        cache_file.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    if args.apply:
        apply(tables)
    return 0


if __name__ == "__main__":
    sys.exit(main())
