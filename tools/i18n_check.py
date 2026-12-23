"""Contrôle de traduction des gabarits.

    python tools/i18n_check.py                       # tous les gabarits
    python tools/i18n_check.py app/templates/x.html  # ceux-là seulement

Pour chaque gabarit : il doit se compiler ; tout texte passé à `_()` / `_h()` doit avoir sa traduction anglaise ;
et aucun texte visible ne doit rester hors de `_()` (texte entre balises, ou attribut placeholder / title /
aria-label / data-confirm / alt / value d'un bouton). Sort en erreur (code 1) s'il reste quelque chose.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jinja2 import Environment, FileSystemLoader  # noqa: E402

from app.i18n import catalog  # noqa: E402

CALL = re.compile(r"""\b_h?\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")
ATTRS = re.compile(r"""\b(placeholder|title|aria-label|data-confirm|alt|data-combo|data-text)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
WORD = re.compile(r"[A-Za-zÀ-ÿ]{2,}")


def msgids(source: str) -> list[str]:
    found = []
    for double, single in CALL.findall(source):
        text = double if double else single
        found.append(text.replace('\\"', '"').replace("\\'", "'").replace("\\\\", "\\"))
    return found


def _strip_jinja(source: str) -> str:
    source = re.sub(r"\{#.*?#\}", " ", source, flags=re.S)
    source = re.sub(r"\{%.*?%\}", " ", source, flags=re.S)
    return re.sub(r"\{\{.*?\}\}", " ", source, flags=re.S)


def leftovers(source: str) -> list[str]:
    """Textes visibles restés hors de `_()`."""
    found = []
    for name, double, single in ATTRS.findall(source):
        value = _strip_jinja(double or single)
        if WORD.search(value):
            found.append(f'{name}="{(double or single)[:70]}"')
    bare = _strip_jinja(source)
    bare = re.sub(r"<(script|style)\b.*?</\1>", " ", bare, flags=re.S)
    bare = re.sub(r"<[^>]*>", "\n", bare)
    for piece in bare.split("\n"):
        piece = " ".join(piece.split())
        if WORD.search(piece) and not re.fullmatch(r"(&\w+;|[\W\d_])*", piece):
            found.append(piece[:90])
    return found


def main(paths: list[str]) -> int:
    files = [Path(p) for p in paths] or sorted((ROOT / "app" / "templates").glob("*.html"))
    env = Environment(loader=FileSystemLoader(str(ROOT / "app" / "templates")), autoescape=True)
    env.filters["dt"] = lambda value: ""
    english = catalog("en")
    problems = 0
    for path in files:
        source = path.read_text(encoding="utf-8")
        try:
            env.parse(source)
        except Exception as exc:  # noqa: BLE001
            print(f"{path.name}: NE COMPILE PAS — {exc}")
            problems += 1
            continue
        missing = sorted({m for m in msgids(source) if m not in english})
        rest = leftovers(source)
        for m in missing:
            print(f"{path.name}: sans traduction anglaise — {m[:100]!r}")
        for r in rest:
            print(f"{path.name}: texte hors de _() — {r!r}")
        problems += len(missing) + len(rest)
    print(f"{len(files)} gabarit(s), {problems} problème(s).")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))


def python_msgids() -> list[str]:
    """Textes passés à t() / th() dans le code, et libellés que le code traduit à la volée."""
    import ast

    found: list[str] = []
    for path in sorted((ROOT / "app").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("t", "th") and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                found.append(node.args[0].value)
    from app import db, external, insights, items, models, raid_types, rules, services
    from app.i18n import JS_STRINGS
    for labels in (models.CLASSES, models.ROLES, models.SIGNUP_STATUS, models.RAID_STATUS, models.AWARD_KINDS,
                   models.USER_ROLES, insights.VERDICTS, external.SLOTS, items.STATS, items.TYPES, items.TRIGGERS,
                   items.BONDING, raid_types.COLORS, raid_types.TRACKING):
        found += list(labels.raw().values())
    found += [label for specs in models.SPECS.values() for label, _role in specs.values()]
    found += list(list.__iter__(insights.WEEKDAYS)) + list(list.__iter__(insights.MONTHS))
    found += [services.NOT_A_RAIDER, external.TRASH] + [name for _slug, name, _size in db.SEED_INSTANCES] + JS_STRINGS
    found += [starter[key] for starter in raid_types.STARTERS.values() for key in ("label", "help")]
    for field in rules.FIELDS:
        found += [field[key] for key in ("group", "label", "help") if field.get(key)]
        found += list(field.get("options", {}).values())
    return list(dict.fromkeys(found))
