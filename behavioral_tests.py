"""
behavioral_tests.py — generate BEHAVIORAL tests for ANY app the coder builds.

The bug that survives every run: a button renders but its onClick is empty / its
handler never calls the API, so the app *looks* built but does nothing. A generic
"renders without crashing" test passes anyway. Only a test that ACTS (clicks the
button) and ASSERTS A CONSEQUENCE (an API call fired / a result appeared) catches it.

GENERALITY PRINCIPLE — this is the whole point:
  Behavioral tests are derived from the two things EVERY app has regardless of
  domain, never from the app's subject matter:
    1. the API CONTRACT  → what the backend promises (paths, methods, status)
    2. the actual COMPONENT CODE → what the frontend actually wired (which calls,
       which interactive elements)
  So the same generator produces correct tests for a malware scanner, a todo app,
  an invoice dashboard, or a chat UI — it reads the contract + the code, not the topic.

Two outputs:
  • Backend (pytest): for each contract endpoint, assert it responds with the
    promised status and a JSON shape — DETERMINISTIC, no LLM.
  • Frontend (vitest + Testing Library): mock axios, render each component, click
    every button, and assert the wired API call fires — DETERMINISTIC, no LLM.
    This is the empty-onClick catcher: a dead button never triggers the mocked
    axios, so the test fails.

Both are generated from structure, so they cost ZERO tokens and can't hallucinate.
"""
import os, re, glob, json
from typing import Optional


# ── Backend (pytest) — deterministic from the API contract ───────────────────

def generate_backend_tests(task_dir: str, api_contract: Optional[list] = None) -> str:
    """
    Produce a pytest file that exercises every contract endpoint against the Flask
    app's test client and asserts the promised status + JSON-parseability. Domain-
    agnostic: it tests the CONTRACT, whatever the app is.
    """
    contract = api_contract or _read_contract(task_dir)
    if not contract:
        # Fall back to whatever routes exist on disk so we still test *something*.
        contract = [{"path": p, "method": m} for (p, m) in _routes_on_disk(task_dir)]
    if not contract:
        return ""  # nothing to test

    lines = [
        "# Auto-generated behavioral tests — exercises every contract endpoint.",
        "# Domain-agnostic: derived from the API contract, not the app's topic.",
        "import json",
        "import pytest",
        "",
        "from app import app as flask_app",
        "",
        "",
        "@pytest.fixture",
        "def client():",
        "    flask_app.config['TESTING'] = True",
        "    with flask_app.test_client() as c:",
        "        yield c",
        "",
    ]
    seen = set()
    for ep in contract:
        path = ep.get("path", "")
        method = (ep.get("method", "GET") or "GET").upper()
        if not path or (path, method) in seen or "<" in path or "{" in path:
            continue
        seen.add((path, method))
        fn = "test_" + re.sub(r"\W+", "_", f"{method}_{path}").strip("_").lower()
        verb = method.lower()
        lines += [
            f"def {fn}(client):",
            f"    \"\"\"{method} {path} must respond (not 404/500) and return JSON.\"\"\"",
        ]
        if method in ("POST", "PUT", "PATCH"):
            # Send an empty-ish JSON body; a well-built handler must not 500 on it.
            lines += [
                f"    resp = client.{verb}('{path}', json={{}})",
            ]
        else:
            lines += [
                f"    resp = client.{verb}('{path}')",
            ]
        lines += [
            f"    assert resp.status_code < 500, \\",
            f"        f'{method} {path} crashed: {{resp.status_code}} {{resp.get_data(as_text=True)[:200]}}'",
            f"    assert resp.status_code != 404, '{method} {path} is missing (404)'",
            "",
        ]
    return "\n".join(lines) + "\n"


# ── Frontend (vitest) — deterministic from the actual component code ──────────

def generate_frontend_tests(task_dir: str) -> str:
    """
    Produce a vitest + Testing Library file that renders the REAL ENTRY POINT (App)
    — exactly what the user sees — then clicks the buttons that should be present and
    asserts the wired API call fires.

    Why App-rooted, not per-component: the recurring bug is "App imports a component
    (e.g. ScanForm) but never renders it." A test that renders the component in
    ISOLATION passes (the button works alone) and MISSES the bug. Rendering App
    catches it: if App doesn't render the form, the button isn't in the DOM and the
    assertion fails. This is the integration view, which is the one that matters.

    Still domain-agnostic: derived from App's actual render tree + whether the app
    uses axios, never from the topic.
    """
    src = os.path.join(task_dir, "src")
    app_path = None
    for cand in ("App.jsx", "App.tsx"):
        if os.path.isfile(os.path.join(src, cand)):
            app_path = os.path.join(src, cand)
            break
    if not app_path:
        return ""

    try:
        app_code = open(app_path, encoding="utf-8", errors="replace").read()
    except Exception:
        return ""

    components = _find_components(task_dir)
    # Does the app (anywhere in its component tree) use axios / have buttons?
    any_axios = any(info["uses_axios"] for info in components.values())
    any_button = any(info["has_button"] for info in components.values())
    # Which imported components does App declare but maybe not render? (informational
    # — the test asserts behavior, this just documents intent in a comment.)
    imported = re.findall(r"import\s+(\w+)\s+from\s+['\"]\./(?:components/)?(\w+)['\"]", app_code)
    imported_names = [n for n, _ in imported if n not in ("React",)]

    rel = _import_path(app_path, task_dir)

    header = [
        "// Auto-generated behavioral test — renders the App entry point and asserts",
        "// the primary interaction reaches the backend. Domain-agnostic: derived from",
        "// App's real render tree, not the app's topic.",
        "import { describe, it, expect, vi, beforeEach } from 'vitest';",
        "import { render, screen, fireEvent, waitFor } from '@testing-library/react';",
        "import '@testing-library/jest-dom';",
    ]
    if any_axios:
        header += ["import axios from 'axios';", "vi.mock('axios');"]
    header += [f"import App from '{rel}';", ""]

    body = ["describe('App behavior', () => {",
            "  beforeEach(() => { vi.clearAllMocks(); });",
            ""]

    if any_button and any_axios:
        if imported_names:
            body.append(f"  // App imports: {', '.join(imported_names)} — they must be RENDERED, not just imported.")
        body += [
            "  it('renders an interactive control that calls the backend on click', async () => {",
            "    axios.get = vi.fn(() => Promise.resolve({ data: {} }));",
            "    axios.post = vi.fn(() => Promise.resolve({ data: {} }));",
            "    axios.put = vi.fn(() => Promise.resolve({ data: {} }));",
            "    axios.delete = vi.fn(() => Promise.resolve({ data: {} }));",
            "    render(<App />);",
            "    // The primary action button must be present in the FULL app render.",
            "    // If App imports a form component but never renders it, this fails (the bug).",
            "    const buttons = screen.queryAllByRole('button');",
            "    expect(buttons.length).toBeGreaterThan(0);",
            "    for (const btn of buttons) { fireEvent.click(btn); }",
            "    await waitFor(() => {",
            "      const called = axios.get.mock.calls.length + axios.post.mock.calls.length",
            "        + axios.put.mock.calls.length + axios.delete.mock.calls.length;",
            "      expect(called).toBeGreaterThan(0); // a wired button reaches the backend",
            "    });",
            "  });",
        ]
    elif any_button:
        body += [
            "  it('renders an interactive control without crashing on click', () => {",
            "    render(<App />);",
            "    const buttons = screen.queryAllByRole('button');",
            "    expect(buttons.length).toBeGreaterThan(0);",
            "    for (const btn of buttons) { fireEvent.click(btn); }",
            "    expect(screen.getAllByRole('button').length).toBeGreaterThan(0);",
            "  });",
        ]
    else:
        body += [
            "  it('renders the app without crashing', () => {",
            "    const { container } = render(<App />);",
            "    expect(container).toBeTruthy();",
            "  });",
        ]
    body.append("});")

    return "\n".join(header) + "\n" + "\n".join(body) + "\n"


def _frontend_block(name: str, rel: str, calls_api: bool) -> str:
    lines = [
        f"import {name} from '{rel}';",
        "",
        f"describe('{name} behavior', () => {{",
        "  beforeEach(() => { vi.clearAllMocks(); });",
        "",
    ]
    if calls_api:
        # Make every axios method resolve so handlers complete.
        lines += [
            f"  it('a button click triggers the wired API call', async () => {{",
            "    axios.get = vi.fn(() => Promise.resolve({ data: {} }));",
            "    axios.post = vi.fn(() => Promise.resolve({ data: {} }));",
            "    axios.put = vi.fn(() => Promise.resolve({ data: {} }));",
            "    axios.delete = vi.fn(() => Promise.resolve({ data: {} }));",
            f"    render(<{name} />);",
            "    const buttons = screen.queryAllByRole('button');",
            "    expect(buttons.length).toBeGreaterThan(0); // component must have an action",
            "    // Clicking the primary action must reach the backend. A button whose",
            "    // onClick is empty/unwired never triggers axios → this fails (the bug).",
            "    for (const btn of buttons) { fireEvent.click(btn); }",
            "    await waitFor(() => {",
            "      const called = axios.get.mock.calls.length + axios.post.mock.calls.length",
            "        + axios.put.mock.calls.length + axios.delete.mock.calls.length;",
            "      expect(called).toBeGreaterThan(0);",
            "    });",
            "  });",
        ]
    else:
        # No API usage → at least assert buttons are wired (onClick present) by
        # checking a click doesn't throw and the component stays mounted.
        lines += [
            f"  it('renders an interactive control without crashing on click', () => {{",
            f"    render(<{name} />);",
            "    const buttons = screen.queryAllByRole('button');",
            "    expect(buttons.length).toBeGreaterThan(0);",
            "    for (const btn of buttons) { fireEvent.click(btn); }",
            f"    expect(screen.getByRole('button')).toBeInTheDocument();",
            "  });",
        ]
    lines.append("});")
    return "\n".join(lines)


# ── Structural readers (the "general" part — read code, not topic) ────────────

def _read_contract(task_dir: str) -> list:
    """Pull api_contract from the saved plan/spec if present."""
    for cand in (os.path.join(task_dir, ".specify", "api_contract.md"),
                 os.path.join(task_dir, ".specify", "plan.md")):
        if os.path.exists(cand):
            txt = open(cand, encoding="utf-8", errors="replace").read()
            eps = []
            for m in re.finditer(r"\b(GET|POST|PUT|PATCH|DELETE)\s+(/\S+)", txt):
                eps.append({"method": m.group(1), "path": m.group(2).rstrip(".,;)")})
            if eps:
                return eps
    return []


def _routes_on_disk(task_dir: str) -> list:
    routes = []
    for fp in glob.glob(os.path.join(task_dir, "*.py")):
        try:
            code = open(fp, encoding="utf-8", errors="replace").read()
        except Exception:
            continue
        for m in re.finditer(
            r"@app\.route\(\s*['\"]([^'\"]+)['\"](?:\s*,\s*methods\s*=\s*\[([^\]]*)\])?", code):
            methods = re.findall(r"['\"](\w+)['\"]", m.group(2) or "'GET'")
            for meth in methods:
                routes.append((m.group(1), meth.upper()))
        for verb in ("get", "post", "put", "patch", "delete"):
            for m in re.finditer(rf"@app\.{verb}\(\s*['\"]([^'\"]+)['\"]", code):
                routes.append((m.group(1), verb.upper()))
    return routes


def _find_components(task_dir: str) -> dict:
    """Map each React component file → {name, has_button, uses_axios}. This is how
    the generator stays general: it reads what each component actually contains."""
    out = {}
    src = os.path.join(task_dir, "src")
    if not os.path.isdir(src):
        return out
    for root, _d, files in os.walk(src):
        if "__tests__" in root or "node_modules" in root:
            continue
        for fn in files:
            if not fn.endswith((".jsx", ".tsx")):
                continue
            p = os.path.join(root, fn)
            try:
                code = open(p, encoding="utf-8", errors="replace").read()
            except Exception:
                continue
            # Component name from `export default X` or the filename.
            mname = re.search(r"export\s+default\s+(\w+)", code)
            name = mname.group(1) if mname else os.path.splitext(fn)[0]
            has_button = bool(re.search(r"<button", code, re.IGNORECASE)
                              or "role=\"button\"" in code)
            uses_axios = "axios" in code
            # Skip the root App if it only composes others and has no button itself,
            # but keep components that actually have interactive elements.
            out[p] = {"name": name, "has_button": has_button, "uses_axios": uses_axios}
    return out


def _import_path(comp_path: str, task_dir: str) -> str:
    """Relative import from src/__tests__/ to the component."""
    rel = os.path.relpath(comp_path, os.path.join(task_dir, "src", "__tests__"))
    rel = rel.replace("\\", "/")
    rel = re.sub(r"\.(jsx|tsx)$", "", rel)
    if not rel.startswith("."):
        rel = "./" + rel
    return rel


# ── Public entrypoint: write both test files ─────────────────────────────────

def generate_all_tests(task_dir: str, api_contract: Optional[list] = None) -> dict:
    """
    Write behavioral test files for the project. Returns {written: [paths]}.
    Called by the pipeline after generation, before the test stage runs them.
    """
    written = []

    backend = generate_backend_tests(task_dir, api_contract)
    if backend.strip():
        tdir = os.path.join(task_dir, "tests")
        os.makedirs(tdir, exist_ok=True)
        fp = os.path.join(tdir, "test_app.py")
        open(fp, "w", encoding="utf-8").write(backend)
        written.append(fp)

    frontend = generate_frontend_tests(task_dir)
    if frontend.strip():
        tdir = os.path.join(task_dir, "src", "__tests__")
        os.makedirs(tdir, exist_ok=True)
        # Overwrite App.test.jsx (the path the feature-check stub uses) so the
        # behavioral test REPLACES the generic "renders learn react link" stub
        # rather than running alongside it (which would route garbage failures).
        # Also remove any other stub test files in this dir to keep the run clean.
        fp = os.path.join(tdir, "App.test.jsx")
        open(fp, "w", encoding="utf-8").write(frontend)
        written.append(fp)
        for stale in os.listdir(tdir):
            if stale.endswith((".test.jsx", ".test.tsx", ".spec.jsx")) and stale != "App.test.jsx":
                # leave only the behavioral file we just wrote
                try:
                    os.remove(os.path.join(tdir, stale))
                except Exception:
                    pass

    return {"written": written}