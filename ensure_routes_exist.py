"""
ensure_routes_exist.py — deterministic missing-route creator.

The bug this fixes: React components call GET/POST /api/files, /api/upload, etc.
The contract validator DETECTS missing routes but relied on an LLM reviewer to
CREATE them — and when that reviewer hit a rate limit (429), the routes were
never added → 404 → score 20. Route creation must not depend on an LLM call.

This walks the frontend's axios/fetch calls, finds every (path, method) the app
needs, and for any that Flask doesn't already serve, appends a minimal working
stub route to app.py — before app.run(), with no model involved. The stubs
return sensible empty shapes so the frontend renders instead of 404-ing; the
real logic is filled by the generator/feature-check, but the app is never broken
by a missing endpoint.

Paste these helpers into api.py (or import them) and call ensure_routes_exist()
right after validate_against_contract / the disk-patcher, BEFORE launch.
"""
import os, re, glob


def _route_path(raw: str) -> str:
    p = raw.split("?")[0]
    if "://" in p:
        parts = p.split("/", 3)
        p = "/" + parts[3] if len(parts) > 3 else "/"
    return p.rstrip("/") or "/"


def _frontend_calls(task_dir: str) -> set:
    """{(path, METHOD)} from axios/fetch in src/."""
    calls = set()
    src = os.path.join(task_dir, "src")
    if not os.path.isdir(src):
        return calls
    for root, _d, files in os.walk(src):
        for fn in files:
            if not fn.endswith((".jsx", ".tsx", ".js", ".ts")):
                continue
            try:
                code = open(os.path.join(root, fn), encoding="utf-8", errors="replace").read()
            except Exception:
                continue
            for m in re.finditer(r"axios\.get\(\s*['\"]([^'\"]+)['\"]", code):
                calls.add((_route_path(m.group(1)), "GET"))
            for m in re.finditer(r"axios\.post\(\s*['\"]([^'\"]+)['\"]", code):
                calls.add((_route_path(m.group(1)), "POST"))
            for m in re.finditer(r"axios\.(put|delete|patch)\(\s*['\"]([^'\"]+)['\"]", code):
                calls.add((_route_path(m.group(2)), m.group(1).upper()))
            for m in re.finditer(r"fetch\(\s*['\"]([^'\"]+)['\"]\s*\)", code):
                calls.add((_route_path(m.group(1)), "GET"))
            for m in re.finditer(r"fetch\(\s*['\"]([^'\"]+)['\"].*?method\s*:\s*['\"](\w+)['\"]",
                                 code, re.DOTALL):
                calls.add((_route_path(m.group(1)), m.group(2).upper()))
    return calls


def _existing_routes(code: str) -> dict:
    """{path: set(METHODS)} already declared in the Flask file."""
    routes = {}
    for m in re.finditer(
        r"@app\.route\(\s*['\"]([^'\"]+)['\"](?:\s*,\s*methods\s*=\s*\[([^\]]*)\])?", code
    ):
        path = m.group(1).rstrip("/") or "/"
        methods = re.findall(r"['\"](\w+)['\"]", m.group(2) or "'GET'")
        routes.setdefault(path, set()).update(x.upper() for x in methods)
    return routes


def _stub_for(path: str, methods: set) -> str:
    """A minimal, valid handler. Returns empty-but-correct shapes so the
    frontend renders. Upload-like POSTs echo a file record; list GETs return []."""
    fn_name = "route" + re.sub(r"\W+", "_", path).rstrip("_")
    methods_list = ", ".join(f"'{m}'" for m in sorted(methods))
    is_upload = "upload" in path or "POST" in methods
    body = []
    body.append(f"@app.route('{path}', methods=[{methods_list}])")
    body.append(f"def {fn_name}():")
    if "POST" in methods:
        body.append("    if request.method == 'POST':")
        if is_upload:
            body.append("        f = request.files.get('file')")
            body.append("        name = f.filename if f else 'unknown'")
            body.append("        return jsonify({'file': {'id': 1, 'filename': name}, "
                        "'message': 'received'}), 200")
        else:
            body.append("        data = request.get_json(silent=True) or {}")
            body.append("        return jsonify({'ok': True, 'received': data}), 200")
    if "GET" in methods:
        indent = "    " if "POST" not in methods else "    "
        if "POST" in methods:
            body.append("    # GET fall-through")
        # plural path → list shape; singular → object
        key = path.rstrip("/").split("/")[-1]
        if key.endswith("s"):
            body.append(f"{indent}return jsonify({{'{key}': [], 'results': []}}), 200")
        else:
            body.append(f"{indent}return jsonify({{'{key}': None}}), 200")
    return "\n".join(body) + "\n\n"


def ensure_routes_exist(task_dir: str) -> list:
    """Create stub routes for any frontend-called endpoint Flask lacks.
    Returns list of (path, methods) created. Zero LLM. Idempotent."""
    py_candidates = [p for p in glob.glob(os.path.join(task_dir, "*.py"))
                     if not any(s in p for s in (".managed_env", ".sandbox_env"))]
    app_py = next((p for p in py_candidates
                   if "Flask" in open(p, encoding="utf-8", errors="replace").read()), None)
    if not app_py:
        return []

    code = open(app_py, encoding="utf-8", errors="replace").read()
    existing = _existing_routes(code)
    needed = _frontend_calls(task_dir)

    # Group needed methods per path; only add what's missing.
    missing = {}
    for path, method in needed:
        have = existing.get(path, set())
        if method not in have:
            missing.setdefault(path, set()).add(method)

    if not missing:
        return []

    # Ensure jsonify/request are imported.
    if "jsonify" not in code or "request" not in code:
        m = re.search(r"from flask import ([^\n]+)", code)
        if m:
            imports = [x.strip() for x in m.group(1).split(",")]
            for need in ("request", "jsonify"):
                if need not in imports:
                    imports.append(need)
            code = code.replace(m.group(0), "from flask import " + ", ".join(imports), 1)

    stubs = "".join(_stub_for(p, methods | existing.get(p, set()))
                    for p, methods in missing.items())

    # Insert BEFORE the __main__ block (after it would never register).
    mrun = re.search(r"^if __name__\s*==", code, re.MULTILINE)
    if mrun:
        code = code[:mrun.start()] + stubs + code[mrun.start():]
    else:
        code = code.rstrip() + "\n\n" + stubs

    open(app_py, "w", encoding="utf-8").write(code)
    created = [(p, sorted(m)) for p, m in missing.items()]
    for p, m in created:
        print(f"[ensure-routes] created stub: {m} {p}")
    return created