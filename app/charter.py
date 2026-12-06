"""Charte de raid : un texte que les officiers écrivent dans le panneau d'administration, lisible par tous, même
sans compte.

Le texte s'écrit en Markdown simple (titres `#`, listes `*` ou `-`, `**gras**`, `*italique*`, `` `code` ``,
liens `[texte](https://…)`). Tout le reste est affiché tel quel : le HTML tapé dans le texte est échappé, jamais
interprété.
"""

import re
from datetime import datetime
from pathlib import Path

from markupsafe import Markup, escape
from sqlalchemy.orm import Session

from .i18n import language
from .models import Setting

KEY = "charter"
MAX_LENGTH = 20_000

DEFAULT = (Path(__file__).parent / "charter_default.md").read_text(encoding="utf-8")  # la charte de départ


def default() -> str:
    """La charte de départ, dans la langue de l'installation quand elle existe."""
    path = Path(__file__).parent / f"charter_default.{language()}.md"
    return path.read_text(encoding="utf-8") if path.exists() else DEFAULT


def load(db: Session) -> dict:
    """{"text", "updated_at", "by"} : le texte enregistré, ou la charte de départ."""
    row = db.get(Setting, KEY)
    value = row.value if row and isinstance(row.value, dict) else {}
    return {"text": value.get("text", default()), "updated_at": value.get("updated_at"), "by": value.get("by")}


def save(db: Session, text: str, by: str, when: datetime) -> None:
    value = {"text": text.replace("\r\n", "\n")[:MAX_LENGTH], "updated_at": when.isoformat(timespec="minutes"), "by": by}
    row = db.get(Setting, KEY)
    if row:
        row.value = value
    else:
        db.add(Setting(key=KEY, value=value))


# ---------- Markdown simple ----------

_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])")
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")


def _inline(text: str) -> str:
    """Une ligne échappée puis mise en forme ; le contenu des `code` n'est pas retouché."""
    codes: list[str] = []

    def keep(match: re.Match) -> str:
        codes.append(f"<code>{match.group(1)}</code>")
        return f"\x00{len(codes) - 1}\x00"

    out = _CODE.sub(keep, str(escape(text)))
    out = _LINK.sub(lambda m: f'<a href="{m.group(2)}" rel="noopener" target="_blank">{m.group(1)}</a>', out)
    out = _BOLD.sub(r"<strong>\1</strong>", out)
    out = _ITALIC.sub(r"<em>\1</em>", out)
    return re.sub("\x00(\\d+)\x00", lambda m: codes[int(m.group(1))], out)


def render(text: str) -> Markup:
    html, paragraph, items = [], [], []

    def flush() -> None:
        if paragraph:
            html.append("<p>" + "<br>".join(_inline(line) for line in paragraph) + "</p>")
            paragraph.clear()
        if items:
            html.append("<ul>" + "".join(f"<li>{_inline(item)}</li>" for item in items) + "</ul>")
            items.clear()

    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        heading = re.match(r"(#{1,4})\s+(.*)", line)
        bullet = re.match(r"[*-]\s+(.*)", line)
        if not line:
            flush()
        elif heading:
            flush()
            level = max(len(heading.group(1)), 2)  # « # » et « ## » font un h2 : le h1 est le titre de la page
            html.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
        elif bullet:
            if paragraph:
                flush()
            items.append(bullet.group(1))
        elif items and raw[:1].isspace():
            items[-1] += " " + line  # suite d'un élément de liste sur la ligne suivante
        else:
            if items:
                flush()
            paragraph.append(line)
    flush()
    return Markup("\n".join(html))
