import ast, pathlib, re, sys, collections
out = collections.Counter(); rows = []
for p in sorted(pathlib.Path("app").glob("*.py")):
    tree = ast.parse(p.read_text(encoding="utf-8"))
    doc = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)) and n.body and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant):
            doc.add(id(n.body[0].value))
    for n in ast.walk(tree):
        s = None
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in doc: s = n.value
        if isinstance(n, ast.JoinedStr): s = "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in n.values)
        if s and re.search(r"[A-Za-zÀ-ÿ]{3,}\s+[A-Za-zÀ-ÿ']{2,}|[éèêàùçôîû]", s) and not re.fullmatch(r"[\w./:{}\-?=&%+ ]*", s):
            out[p.name] += 1; rows.append((p.name, n.lineno, s[:80]))
print(dict(out), sum(out.values()))
if len(sys.argv) > 1:
    for r in rows:
        if r[0] == sys.argv[1]: print(r[1], repr(r[2]))
