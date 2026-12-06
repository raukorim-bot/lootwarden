"""Outil de chantier (jetable) : entoure de t(...) les textes français des fonctions d'un module Python.

Une chaîne simple devient t("…") ; une f-string devient t("… {nom} …", nom=expression). Les chaînes de module
(évaluées à l'import) ne sont pas touchées : elles sont listées pour être traitées à la main.
"""

import ast
import pathlib
import re
import sys

PROSE = re.compile(r"[A-Za-zÀ-ÿ]{3,}[ '’][A-Za-zÀ-ÿ']{2,}|[éèêàùçôîûÉÈÀ]")
PLAIN = re.compile(r"[\w./:{}\-?=&%+ ]*")
SKIP_CALLS = {"warning", "info", "exception", "error", "debug", "compile", "match", "search", "sub", "split", "fullmatch",
              "getLogger", "t", "th", "startswith", "endswith", "strftime", "strptime", "encode", "Field", "getattr",
              "replace", "partition", "index", "count", "find", "text", "RuntimeError", "mapped_column", "relationship"}


def prose(text: str) -> bool:
    if re.search(r"[éèêàùçôîûÉÈÀ«»…]", text):
        return True
    return bool(re.search(r"[A-Za-z]{3,} [a-z]{2,}", text)) and not re.match(r"(Bot |Bearer |SELECT |select |data:|https?:)", text)


def name_for(expr: str, used: set[str]) -> str:
    words = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", expr)
    words = [w for w in words if w not in ("len", "str", "int", "sorted", "join", "get", "sum", "min", "max", "if", "else", "for",
                                           "in", "not", "and", "or", "c", "s", "r", "a", "x", "notify", "_clean", "strftime")]
    base = (words[-1] if words else "v").lower().strip("_") or "v"
    if base in ("name", "title") and len(words) > 1:
        base = words[-2].lower().strip("_") if words[-2] not in ("self",) else base
    candidate, n = base, 2
    while candidate in used:
        candidate, n = f"{base}{n}", n + 1
    used.add(candidate)
    return candidate


def quote(text: str, indent: int = 0) -> str:
    def one(piece: str) -> str:
        return '"' + piece.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'

    width = max(40, 118 - indent)
    if len(text) <= width:
        return one(text)
    pieces, current = [], ""
    for word in re.split(r"(?<= )", text):
        if current and len(current) + len(word) > width:
            pieces.append(current)
            current = ""
        current += word
    pieces.append(current)
    return ("\n" + " " * indent).join(one(piece) for piece in pieces)


def convert(node: ast.AST, source: str) -> str | None:
    if isinstance(node, ast.Constant):
        return f"t({quote(node.value, node.col_offset + 2)})"
    template, kwargs, used = "", [], set()
    for part in node.values:
        if isinstance(part, ast.Constant):
            template += part.value.replace("{", "{{").replace("}", "}}")
            continue
        expr = ast.get_source_segment(source, part.value)
        if expr is None or part.conversion != -1:
            return None
        spec = ""
        if part.format_spec is not None:
            if not all(isinstance(v, ast.Constant) for v in part.format_spec.values):
                return None
            spec = ":" + "".join(v.value for v in part.format_spec.values)
        name = name_for(expr, used)
        template += "{" + name + spec + "}"
        kwargs.append(f"{name}={expr}")
    indent = node.col_offset + 2
    head = f"t({quote(template, indent)}"
    tail = "".join(", " + k for k in kwargs) + ")"
    if kwargs and len(head.split("\n")[-1]) + len(tail) + indent > 124:
        tail = ",\n" + " " * indent + ", ".join(kwargs) + ")"
    return head + tail


def main(path: str, apply: bool) -> None:
    file = pathlib.Path(path)
    source = file.read_text(encoding="utf-8")
    tree = ast.parse(source)
    parents = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    docstrings = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)) and n.body:
            first = n.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(first.value)

    def inside_function(n) -> bool:
        while n in parents:
            n = parents[n]
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                return True
        return False

    def skipped(n) -> str:
        p = parents.get(n)
        if isinstance(p, ast.FormattedValue) or isinstance(p, ast.JoinedStr):
            return "partie de f-string"
        chain = n
        while chain in parents:
            up = parents[chain]
            if isinstance(up, ast.Compare):
                return "comparaison"
            if isinstance(up, ast.Subscript) and up.slice is chain:
                return "indice"
            if isinstance(up, ast.Dict) and chain in up.keys:
                return "clé"
            if isinstance(up, ast.Call):
                func = up.func
                fname = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if fname in SKIP_CALLS:
                    return f"appel {fname}"
                if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "log":
                    return "journal"
            if isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module, ast.stmt)) and not isinstance(up, ast.Expr):
                break
            chain = up
        return ""

    edits, manual = [], []
    for n in ast.walk(tree):
        text = None
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and n not in docstrings:
            text = n.value
        elif isinstance(n, ast.JoinedStr):
            text = "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in n.values)
        if text is None or not prose(text):
            continue
        why = skipped(n)
        if why:
            if why not in ("partie de f-string", "journal") and not why.startswith("appel"):
                manual.append((n.lineno, why, text[:90]))
            continue
        if not inside_function(n):
            manual.append((n.lineno, "niveau module", text[:90]))
            continue
        new = convert(n, source)
        if new is None:
            manual.append((n.lineno, "f-string complexe", text[:90]))
            continue
        edits.append((n.lineno, n.col_offset, n.end_lineno, n.end_col_offset, new))

    lines = source.split("\n")
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line.encode("utf-8")) + 1)
    raw = source.encode("utf-8")
    spans = sorted(((offsets[l1 - 1] + c1, offsets[l2 - 1] + c2, new) for l1, c1, l2, c2, new in edits), reverse=True)
    kept, last_start = [], None
    for start, end, new in spans:  # du bas vers le haut ; une chaîne imbriquée dans une autre déjà prise est laissée
        if last_start is not None and end > last_start:
            continue
        kept.append((start, end, new))
        last_start = start
    for start, end, new in kept:
        raw = raw[:start] + new.encode("utf-8") + raw[end:]
    print(f"{file.name}: {len(kept)} texte(s) entouré(s), {len(manual)} à voir à la main")
    for line, why, text in manual:
        print(f"   à la main l.{line} ({why}) : {text!r}")
    if apply:
        out = raw.decode("utf-8")
        if kept and "from .i18n import" not in out:
            out = re.sub(r"(\nfrom \.[a-z_]+ import [^\n]+\n)", r"\1from .i18n import t\n", out, count=1)
        file.write_text(out, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main(sys.argv[1], "--apply" in sys.argv)
