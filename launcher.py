"""
launcher.py — Framework-aware launcher with proper React+Flask dual-process support.

React+Flask architecture:
  - Flask runs on port 5000 (API backend)
  - Vite dev server runs on port 5173 (React frontend)
  - Preview points at Vite (port 5173) since that's what users see
  - Vite proxies /api/* to Flask internally via vite.config.js

Responsibilities:
  - Find npm/node on Windows PATH (subprocesses don't inherit shell PATH)
  - Scaffold Vite project structure BEFORE write_project_files (so files land in right dirs)
  - Guarantee Flask app.run(host='0.0.0.0') exists
  - Launch both processes, track both PIDs
  - Return the URL the user should see (Vite for React, Flask for everything else)
"""

import os, sys, subprocess, time, socket, shutil, json, re, threading
from typing import Optional

import pip
from architect import ProjectPlan, find_free_port

from pathlib import Path
from error_capture import StreamCapturer
from error_capture import capture
# ── Windows PATH fix ──────────────────────────────────────────────────────────

def _get_windows_path() -> str:
    current = os.environ.get("PATH", "")
    extras = [
        r"C:\Program Files\nodejs",
        r"C:\Program Files (x86)\nodejs",
        os.path.expanduser(r"~\AppData\Roaming\npm"),
        os.path.expanduser(r"~\AppData\Local\Programs\nodejs"),
        os.path.expanduser(r"~\scoop\shims"),
        r"C:\ProgramData\chocolatey\bin",
    ]
    node_path = shutil.which("node") or shutil.which("node.exe")
    if node_path:
        extras.append(os.path.dirname(node_path))

    seen, deduped = set(), []
    for p in current.split(os.pathsep) + extras:
        if p and p not in seen and os.path.isdir(p):
            seen.add(p)
            deduped.append(p)
    return os.pathsep.join(deduped)


def _get_env() -> dict:
    env = os.environ.copy()
    if sys.platform == "win32":
        env["PATH"] = _get_windows_path()
    return env


def _find_npm() -> Optional[str]:
    env = _get_env()
    found = shutil.which("npm", path=env.get("PATH"))
    if found:
        return found
    if sys.platform == "win32":
        for c in [
            r"C:\Program Files\nodejs\npm.cmd",
            r"C:\Program Files (x86)\nodejs\npm.cmd",
            os.path.expanduser(r"~\AppData\Roaming\npm\npm.cmd"),
            os.path.expanduser(r"~\AppData\Local\Programs\nodejs\npm.cmd"),
            os.path.expanduser(r"~\scoop\shims\npm.cmd"),
        ]:
            if os.path.exists(c):
                return c
    return None


def npm_available() -> bool:
    return _find_npm() is not None


# ── Port utilities ────────────────────────────────────────────────────────────

def is_port_open(port: int, host: str = "127.0.0.1", timeout: float = 1.0) -> bool:
    for h in [host, "localhost", "0.0.0.0"]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            try:
                s.connect((h, port))
                return True
            except (socket.timeout, ConnectionRefusedError, OSError):
                continue
    return False


def wait_for_port(port: int, timeout: float = 40.0, interval: float = 0.5) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if is_port_open(port):
            return True
        time.sleep(interval)
    return False


def kill_port(port: int):
    try:
        if sys.platform == "win32":
            result = subprocess.run(["netstat", "-ano"], capture_output=True, text=True)
            for line in result.stdout.splitlines():
                if f":{port}" in line and "LISTENING" in line:
                    parts = line.strip().split()
                    if parts:
                        subprocess.run(["taskkill", "/F", "/PID", parts[-1]], capture_output=True)
        else:
            subprocess.run(["fuser", "-k", f"{port}/tcp"], capture_output=True)
    except Exception as e:
        print(f"[launcher] kill_port {port}: {e}")


def get_python_executable(task_dir: str) -> str:
    venv_py = os.path.join(
        task_dir, ".managed_env",
        "Scripts" if sys.platform == "win32" else "bin",
        "python.exe" if sys.platform == "win32" else "python"
    )
    return venv_py if os.path.exists(venv_py) else sys.executable


# ── Flask patcher ─────────────────────────────────────────────────────────────

def ensure_flask_runnable(code: str, port: int) -> str:
    """Replace/add app.run() with host='0.0.0.0' so browser iframe can reach it."""
    if "app.run(" in code:
        code = re.sub(
            r"app\.run\s*\([^)]*\)",
            f"app.run(host='0.0.0.0', port={port}, debug=False)",
            code
        )
    else:
        code = code.rstrip() + (
            f"\n\n\nif __name__ == '__main__':\n"
            f"    app.run(host='0.0.0.0', port={port}, debug=False)\n"
        )
    return code


def patch_flask_files(generated_files: list, task_dir: str, port: int):
    """Patch all Python Flask files in memory + on disk."""
    for gf in generated_files:
        if gf.language != "python":
            continue
        code = gf.code or ""
        if not ("from flask import" in code or "Flask(" in code):
            continue
        fixed = ensure_flask_runnable(code, port)
        gf.code = fixed
        full_path = os.path.join(task_dir, gf.path)
        try:
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(fixed)
            print(f"[launcher] Patched {gf.path} → app.run(host='0.0.0.0', port={port})")
        except Exception as e:
            print(f"[launcher] Patch failed {gf.path}: {e}")


# ── React/Vite project scaffolding ────────────────────────────────────────────

def scaffold_react_project(plan: ProjectPlan, task_dir: str) -> bool:
    """
    Create the Vite project scaffold BEFORE code files are written.
    This ensures src/ exists and vite.config.js proxies /api to Flask.
    
    Call this from api.py BEFORE write_project_files.
    Returns False if npm not available.
    """
    npm = _find_npm()
    if not npm:
        print("[launcher] npm not found — React unavailable")
        print("[launcher] Install Node.js: https://nodejs.org/en/download")
        return False

    flask_port  = plan.port          # Flask API port
    react_port  = find_free_port(6100, 6200)  # Vite dev server port
    plan._react_port = react_port    # store for later use

    print(f"[launcher] Scaffolding React+Vite (Flask:{flask_port}, React:{react_port})")

    # ── package.json ──────────────────────────────────────────────────────────
    pkg = {
        "name": plan.project_name.replace("_", "-"),
        "version": "1.0.0",
        "type": "module",
        "scripts": {
            "dev": "vite --host 0.0.0.0",
            "build": "vite build",
            "preview": "vite preview"
        },
        "dependencies": {
            "react": "^18.3.1",
            "react-dom": "^18.3.1",
            **{dep: "latest" for dep in plan.node_deps
               if dep not in ("react", "react-dom", "vite", "@vitejs/plugin-react")}
        },
        "devDependencies": {
            "@vitejs/plugin-react": "^4.3.1",
            "vite": "^5.4.0",
            "vitest": "^2.0.0",
            "@testing-library/react": "^16.0.0",
            "@testing-library/jest-dom": "^6.4.0",
            "jsdom": "^25.0.0"

        }
    }
    with open(os.path.join(task_dir, "package.json"), "w") as f:
        json.dump(pkg, f, indent=2)

    # ── vite.config.js — proxies /api/* to Flask ──────────────────────────────
    vite_cfg = (
        'import { defineConfig } from "vite";\n'
        'import react from "@vitejs/plugin-react";\n\n'
        'export default defineConfig({\n'
        '  plugins: [react()],\n'
        '  server: {\n'
        f'    port: {react_port},\n'
        '    strictPort: true,\n'
        '    host: "0.0.0.0",\n'
        '    proxy: {\n'
        f'      "/api": {{\n'
        f'        target: "http://localhost:{flask_port}",\n'
        '        changeOrigin: true,\n'
        '      },\n'
        '    },\n'
        '  },\n'
        '  test: {\n'
        '   environment: "jsdom",\n'
        '   globals: true,\n'
        '  },\n'
        '});\n'
    )
    with open(os.path.join(task_dir, "vite.config.js"), "w") as f:
        f.write(vite_cfg)

    # ── index.html ────────────────────────────────────────────────────────────
    index_html = os.path.join(task_dir, "index.html")
    if not os.path.exists(index_html):
        with open(index_html, "w") as f:
            f.write(
                '<!doctype html>\n<html lang="en">\n  <head>\n'
                '    <meta charset="UTF-8" />\n'
                '    <meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
                f'    <title>{plan.project_name.replace("_", " ").title()}</title>\n'
                '  </head>\n  <body>\n'
                '    <div id="root"></div>\n'
                '    <script type="module" src="/src/main.jsx"></script>\n'
                '  </body>\n</html>\n'
            )

    # ── src/ directory structure ───────────────────────────────────────────────
    os.makedirs(os.path.join(task_dir, "src"), exist_ok=True)
    os.makedirs(os.path.join(task_dir, "src", "components"), exist_ok=True)
    os.makedirs(os.path.join(task_dir, "public"), exist_ok=True)

    # ── src/main.jsx — find the App component from the plan ───────────────────
    app_file = next(
        (f["path"] for f in plan.files
         if f["path"].endswith("App.jsx") or f["path"].endswith("App.tsx")),
        "src/App.jsx"
    )
    app_import = os.path.basename(app_file).replace(".jsx", "").replace(".tsx", "")
# AFTER:
    main_jsx = os.path.join(task_dir, "src", "main.jsx")
    if not os.path.exists(main_jsx):
        with open(main_jsx, "w") as f:
            f.write(
                'import { StrictMode, Component } from "react";\n'
                'import { createRoot } from "react-dom/client";\n'
                'import "./index.css";\n'
                f'import {app_import} from "./{app_import}";\n\n'
                '// Error boundary — shows the error instead of a blank white screen\n'
                'class ErrorBoundary extends Component {\n'
                '  constructor(props) { super(props); this.state = { error: null }; }\n'
                '  static getDerivedStateFromError(error) { return { error }; }\n'
                '  componentDidCatch(error, info) { console.error("App crashed:", error, info); }\n'
                '  render() {\n'
                '    if (this.state.error) {\n'
                '      return (\n'
                '        <div style={{ padding: 24, fontFamily: "monospace", color: "#b91c1c" }}>\n'
                '          <h2>App Error</h2>\n'
                '          <pre style={{ whiteSpace: "pre-wrap" }}>{String(this.state.error?.stack || this.state.error)}</pre>\n'
                '        </div>\n'
                '      );\n'
                '    }\n'
                '    return this.props.children;\n'
                '  }\n'
                '}\n\n'
                'createRoot(document.getElementById("root")).render(\n'
                f'  <StrictMode><ErrorBoundary><{app_import} /></ErrorBoundary></StrictMode>\n'
                ');\n'
            )
    # ── src/index.css — Tailwind base ─────────────────────────────────────────
    css_path = os.path.join(task_dir, "src", "index.css")
    if not os.path.exists(css_path):
        with open(css_path, "w") as f:
            f.write(
                '@tailwind base;\n'
                '@tailwind components;\n'
                '@tailwind utilities;\n\n'
                '* { box-sizing: border-box; }\n'
                'body { margin: 0; font-family: system-ui, sans-serif; }\n'
            )

    # ── tailwind.config.js ────────────────────────────────────────────────────
    tw_cfg = os.path.join(task_dir, "tailwind.config.js")
    if not os.path.exists(tw_cfg):
        with open(tw_cfg, "w") as f:
            f.write(
                'export default {\n'
                '  content: ["./index.html", "./src/**/*.{js,jsx,ts,tsx}"],\n'
                '  theme: { extend: {} },\n'
                '  plugins: [],\n'
                '};\n'
            )

    # ── postcss.config.js ─────────────────────────────────────────────────────
    pc_cfg = os.path.join(task_dir, "postcss.config.js")
    if not os.path.exists(pc_cfg):
        with open(pc_cfg, "w") as f:
            f.write(
                'export default {\n'
                '  plugins: { tailwindcss: {}, autoprefixer: {} },\n'
                '};\n'
            )

    # Add tailwind to devDependencies
    pkg["devDependencies"]["tailwindcss"] = "^3.4.0"
    pkg["devDependencies"]["autoprefixer"] = "^10.4.0"
    pkg["devDependencies"]["postcss"]      = "^8.4.0"
    with open(os.path.join(task_dir, "package.json"), "w") as f:
        json.dump(pkg, f, indent=2)

    print(f"[launcher] React scaffold complete at {task_dir}")
    return True

# Known imports → npm package names
IMPORT_TO_PACKAGE = {
    "react-router-dom":      ("react-router-dom", "^6.26.0"),
    "react-router":          ("react-router-dom", "^6.26.0"),
    "axios":                 ("axios", "^1.7.0"),
    "framer-motion":         ("framer-motion", "^11.0.0"),
    "recharts":              ("recharts", "^2.12.0"),
    "chart.js":              ("chart.js", "^4.4.0"),
    "react-chartjs-2":       ("react-chartjs-2", "^5.2.0"),
    "date-fns":              ("date-fns", "^3.6.0"),
    "lodash":                ("lodash", "^4.17.21"),
    "uuid":                  ("uuid", "^10.0.0"),
    "zustand":               ("zustand", "^4.5.0"),
    "@tanstack/react-query": ("@tanstack/react-query", "^5.51.0"),
    "react-hook-form":       ("react-hook-form", "^7.52.0"),
    "zod":                   ("zod", "^3.23.0"),
    "clsx":                  ("clsx", "^2.1.0"),
    "react-dropzone":        ("react-dropzone", "^14.2.0"),
    "react-icons":           ("react-icons", "^5.2.0"),
    "react-toastify":        ("react-toastify", "^10.0.0"),
    "react-markdown":        ("react-markdown", "^9.0.0"),
    "socket.io-client":      ("socket.io-client", "^4.7.0"),
    "d3":                    ("d3", "^7.9.0"),
    "three":                 ("three", "^0.167.0"),
}


def patch_package_json_from_jsx(task_dir: str):
    """
    Scan all JSX/TSX files for imports and add missing packages to package.json.
    Call this AFTER write_project_files so generated files are on disk.
    """
    jsx_files = []
    for root, _, files in os.walk(os.path.join(task_dir, "src")):
        for f in files:
            if f.endswith((".jsx", ".tsx", ".js", ".ts")):
                jsx_files.append(os.path.join(root, f))

    if not jsx_files:
        return

    missing = {}
    for fpath in jsx_files:
        try:
            with open(fpath, encoding="utf-8", errors="replace") as f:
                content = f.read()
            for m in re.finditer(r'from\s+[\'"]([^\'"./][^\'"]*)[\'"]', content):
                raw = m.group(1)
                # Normalize scoped packages
                key = raw if not raw.startswith("@") else "/".join(raw.split("/")[:2])
                if key in IMPORT_TO_PACKAGE:
                    pkg_name, version = IMPORT_TO_PACKAGE[key]
                    missing[pkg_name] = version
        except Exception:
            pass

    if not missing:
        return

    pkg_path = os.path.join(task_dir, "package.json")
    try:
        with open(pkg_path, "r") as f:
            pkg = json.load(f)
        existing_deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
        added = {}
        for name, version in missing.items():
            if name not in existing_deps:
                pkg.setdefault("dependencies", {})[name] = version
                added[name] = version
        if added:
            with open(pkg_path, "w") as f:
                json.dump(pkg, f, indent=2)
            print(f"[launcher] Added missing packages to package.json: {list(added.keys())}")
    except Exception as e:
        print(f"[launcher] patch_package_json error: {e}")

def patch_missing_local_imports(task_dir: str):
    """
    Scan JSX/JS for relative imports (./x, ../x) that don't resolve to a
    file on disk, and create minimal stub modules so Vite can bundle.
    This prevents 'Failed to resolve import' build failures when the LLM
    references a helper file it never generated.
    """
    src_dir = os.path.join(task_dir, "src")
    if not os.path.isdir(src_dir):
        return

    jsx_files = []
    for root, _, files in os.walk(src_dir):
        for f in files:
            if f.endswith((".jsx", ".tsx", ".js", ".ts")):
                jsx_files.append(os.path.join(root, f))

    created = []
    for fpath in jsx_files:
        with open(fpath, encoding="utf-8", errors="replace") as fh:
            content = fh.read()

        file_dir = os.path.dirname(fpath)
        # Find relative imports: from './api', from '../utils/helpers', etc.
        for m in re.finditer(r'(?:import|from)\s+[\'"](\.[^\'"]+)[\'"]', content):
            rel = m.group(1)
            if rel.endswith((".css", ".scss", ".sass", ".less",
                             ".png", ".jpg", ".jpeg", ".svg", ".gif",
                             ".json", ".webp", ".ico")):
                continue
            # Capture what names are imported so the stub exports them
            named = re.search(
                rf'import\s+\{{([^}}]+)\}}\s+from\s+[\'"]{re.escape(rel)}[\'"]',
                content
            )
            default = re.search(
                rf'import\s+(\w+)\s+from\s+[\'"]{re.escape(rel)}[\'"]',
                content
            )

            # Resolve the target path — try common extensions
            base = os.path.normpath(os.path.join(file_dir, rel))
            candidates = [
                base + ext for ext in (".js", ".jsx", ".ts", ".tsx")
            ] + [
                os.path.join(base, "index" + ext)
                for ext in (".js", ".jsx", ".ts", ".tsx")
            ]
            if base.endswith((".js", ".jsx", ".ts", ".tsx")):
                candidates.insert(0, base)

            if any(os.path.exists(c) for c in candidates):
                continue  # import resolves — nothing to do

            # Doesn't exist — create a stub
            stub_path = base + ".js"
            os.makedirs(os.path.dirname(stub_path), exist_ok=True)

            lines = ["// Auto-generated stub — original module was not generated\n"]
            if named:
                for name in [n.strip() for n in named.group(1).split(",") if n.strip()]:
                    # Export async no-op functions (most common: API helpers)
                    lines.append(
                        f"export const {name} = async (...args) => {{\n"
                        f"  console.warn('stub {name} called');\n"
                        f"  return null;\n"
                        f"}};\n"
                    )
            if default:
                lines.append(f"export default {{}};\n")
            if not named and not default:
                lines.append("export default {};\n")

            with open(stub_path, "w", encoding="utf-8") as sf:
                sf.write("".join(lines))
            created.append(os.path.relpath(stub_path, task_dir))

    if created:
        print(f"[launcher] Created stub modules for missing imports: {created}")
# ── Dependency installation ───────────────────────────────────────────────────

# STDLIB_MODULES = {
#     "sqlite3", "os", "sys", "json", "re", "math", "time", "datetime",
#     "pathlib", "hashlib", "random", "string", "collections", "itertools",
#     "functools", "typing", "dataclasses", "abc", "io", "csv", "xml",
#     "html", "http", "urllib", "email", "logging", "threading", "subprocess",
#     "multiprocessing", "socket", "ssl", "uuid", "base64", "hmac",
#     "struct", "copy", "pprint", "traceback", "warnings", "inspect",
# }

# SYSTEM_PACKAGES = {
#     "clamav", "clamd", "yara", "libmagic", "magic",
#     "ffmpeg", "imagemagick", "tesseract", "ghostscript",
# }

# def _filter_requirements(deps: list[str]) -> tuple[list[str], list[str]]:
#     """Split deps into pip-installable and system/stdlib (skip these)."""
#     installable = []
#     skipped     = []
#     for dep in deps:
#         name = dep.split("==")[0].split(">=")[0].split("<=")[0].strip().lower()
#         if name in STDLIB_MODULES or name in SYSTEM_PACKAGES:
#             skipped.append(dep)
#         else:
#             installable.append(dep)
#     return installable, skipped


def install_dependencies(plan: ProjectPlan, task_dir: str) -> bool:
    import venv as venv_mod
    env   = _get_env()
    success = True
    task_dir = os.path.abspath(task_dir)  # ← ADD THIS as first line — normalizes any relative path
    print(f"[deps] task_dir={task_dir!r}")
    # Python deps
    if plan.python_deps:
        env_dir = os.path.abspath(os.path.join(task_dir, ".managed_env"))
        if not os.path.exists(env_dir):
            venv_mod.create(env_dir, with_pip=True)
        pip = os.path.abspath(os.path.join(env_dir, "Scripts" if sys.platform == "win32" else "bin", (
            "pip.exe" if sys.platform == "win32" else "pip"
        )))

        # Create or recreate venv if pip is missing
        if not os.path.exists(pip):
            print(f"[deps] Creating venv at {env_dir}...")
            if os.path.exists(env_dir):
                import shutil
                shutil.rmtree(env_dir, ignore_errors=True)
            venv_mod.create(env_dir, with_pip=True)
            python_exe = os.path.join(
                env_dir,
                "Scripts" if sys.platform == "win32" else "bin",
                "python.exe" if sys.platform == "win32" else "python"
            )
            subprocess.run(
                [python_exe, "-m", "pip", "install", "--upgrade", "pip", "-q"],
                capture_output=True, timeout=120, env=env
            )

        req_path = os.path.abspath(os.path.join(task_dir, "requirements.txt"))

        # Resolve packages — substitute, mock, pip, or system install
        if os.path.exists(req_path):
            with open(req_path, encoding="utf-8") as f:
                raw_deps = [
                    l.strip() for l in f.read().splitlines()
                    if l.strip() and not l.strip().startswith("#")
                ]
            try:
                from package_resolver import resolve_all, record_resolutions
                resolutions = resolve_all(raw_deps, task_dir)
                record_resolutions(resolutions)
            except Exception as e:
                print(f"[deps] Resolver error: {e} — using raw deps")
                resolutions = {"pip": raw_deps, "skip": [], "system": [],
                               "mocked": [], "substitutions": {}}

            if resolutions["skip"]:
                print(f"[deps] Skipping stdlib: {resolutions['skip']}")
            if resolutions["substitutions"]:
                print(f"[deps] Substituted: {resolutions['substitutions']}")
            if resolutions["mocked"]:
                print(f"[deps] Mocked in task_dir: {resolutions['mocked']}")

            pip_deps = resolutions["pip"]
            with open(req_path, "w", encoding="utf-8") as f:
                f.write("\n".join(pip_deps) + "\n")
            plan.python_deps = pip_deps

        if os.path.exists(pip) and os.path.exists(req_path):
            result = subprocess.run(
                [pip, "install", "-r", req_path, "-q"],
                capture_output=True, timeout=300, cwd=task_dir, env=env
            )
            if result.returncode != 0:
                err = result.stderr.decode(errors='replace')
                print(f"[deps] pip error:\n{err[:600]}")
                capture("pip", err, task_dir)
                # Fallback: install each package individually
                # plan.python_deps already cleaned by resolve_all above
                for pkg in plan.python_deps:
                    r = subprocess.run(
                        [pip, "install", pkg, "-q"],
                        capture_output=True, timeout=120, env=env
                    )
                    if r.returncode == 0:
                        print(f"[deps] Installed {pkg} ✓")
                    else:
                        print(f"[deps] Failed {pkg}: {r.stderr.decode(errors='replace')[:200]}")
                success = False
            else:
                print(f"[deps] Python deps installed ✓: {', '.join(plan.python_deps)}")
        elif not os.path.exists(pip):
            print(f"[deps] pip not found at {pip} — install failed")
            success = False
        elif not os.path.exists(req_path):
            print(f"[deps] requirements.txt not found at {req_path}")
            success = False
    # Node deps — only if package.json exists (scaffold already created it)
    if plan.frontend_framework == "react":
        pkg_path = os.path.abspath(os.path.join(task_dir, "package.json"))
        npm = _find_npm()
        if not npm:
            print("[deps] npm not found — skipping Node install")
            return False
        if not os.path.exists(pkg_path):
            print("[deps] No package.json — scaffold must run first")
            return False

        print(f"[deps] npm install ({npm})...")
        result = subprocess.run(
            [npm, "install"],
            capture_output=True, timeout=300, cwd=task_dir, env=env
        )
        if result.returncode != 0:
            err = result.stderr.decode(errors="replace")
            print(f"[deps] npm error:\n{err[:600]}")
            capture("npm", err, task_dir)            
            success = False
        else:
            print("[deps] Node deps installed ✓")

    return success


# ── Process helpers ───────────────────────────────────────────────────────────

def _log_proc(proc: subprocess.Popen, label: str, task_dir: str = None):
    """Background thread: print process stdout+stderr AND capture error blocks."""
    def _reader(stream, tag):
        cap = StreamCapturer(tag, task_dir) if task_dir else None
        try:
            for line in iter(stream.readline, b""):
                decoded = line.decode(errors="replace").rstrip()
                if decoded:
                    print(f"[{tag}] {decoded}")
                    if cap: cap.feed(decoded)
        except Exception:
            pass
        finally:
            if cap: cap.flush()

    threading.Thread(target=_reader, args=(proc.stdout, label), daemon=True).start()
    threading.Thread(target=_reader, args=(proc.stderr, label), daemon=True).start()

def _popen_vite(cmd: list, cwd: str, env: dict, intended_port: int = 6100) -> tuple:
    """
    Launch Vite WITHOUT blocking. Returns (proc, intended_port) immediately.

    Port handling: vite.config.js sets `strictPort: true` with the port we
    assigned, and launch_app already cleared/reassigned that port before
    calling here, so Vite binds exactly `intended_port` (or exits loudly if it
    can't). We return the known port instead of scraping it from stdout.

    Why non-blocking matters: the old version read proc.stdout.readline() in a
    loop to discover the port. readline() blocks until Vite writes a line, and
    the time-based deadline was only re-checked BETWEEN reads — so once Vite
    printed its banner and went idle, readline() blocked forever and launch_app
    never returned. That left _active[sid]["url"] unset, so /live always
    returned null and the preview spun on "App launching..." indefinitely.
    """
    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except Exception as e:
        print(f"[launcher] Failed to start Vite: {e}", flush=True)
        return None, intended_port

    _ansi = re.compile(r"\x1b\[[0-9;]*m")

    def _stream(stream):
        cap = StreamCapturer("vite", cwd)
        try:
            for raw in iter(stream.readline, b""):
                decoded = _ansi.sub("", raw.decode(errors="replace")).rstrip()
                if decoded:
                    print(f"[vite] {decoded}")
                    cap.feed(decoded)
        except Exception:
            pass
        finally:
            cap.flush()

    threading.Thread(target=_stream, args=(proc.stdout,), daemon=True).start()
    return proc, intended_port


def _popen(cmd: list, cwd: str, env: dict, label: str) -> Optional[subprocess.Popen]:
    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        _log_proc(proc, label, task_dir=cwd)
        return proc
    except FileNotFoundError as e:
        print(f"[launcher] Command not found: {e} | cmd={cmd[:3]}")
        return None
    except Exception as e:
        print(f"[launcher] Failed to start {label}: {e}")
        return None


# ── Main launch function ──────────────────────────────────────────────────────

# Store secondary processes (Vite dev server when React+Flask)
_secondary_procs: dict = {}   # task_dir → proc

def _detect_vite_port(proc: subprocess.Popen, timeout: int = 15) -> int:
    """Read Vite stdout to detect actual port — Vite may switch if preferred port is busy."""
    if proc is None:
        return 5173
    deadline = time.time() + timeout
    # Read lines already buffered by _log_proc background thread
    # Use a separate direct read before thread takes over
    while time.time() < deadline:
        try:
            line = proc.stdout.readline()
            if not line:
                time.sleep(0.1)
                continue
            decoded = line.decode(errors="replace").strip()
            if decoded:
                print(f"[vite] {decoded}")
            # Vite outputs: "Local:   http://localhost:5174/"
            m = re.search(r'localhost:(\d+)', decoded)
            if m:
                return int(m.group(1))
            if proc.poll() is not None:
                break
        except Exception:
            break
    return getattr(proc, '_expected_port', 5173)

def launch_app(plan: ProjectPlan, task_dir: str) -> tuple[Optional[subprocess.Popen], int]:
    """
    Launch the application. Returns (primary_proc, port_for_preview).
    
    For React+Flask: launches BOTH Flask and Vite, returns Vite port
    so the preview shows the React frontend.
    """
    env = _get_env()
    fw  = plan.frontend_framework
    bw  = plan.backend_framework

    # ── Kill any existing processes on our ports ──────────────────────────────
    ports_to_clear = [plan.port]
    react_port = getattr(plan, "_react_port", None)
    if react_port:
        ports_to_clear.append(react_port)

    for p in ports_to_clear:
        if is_port_open(p):
            kill_port(p)
            time.sleep(0.5)

    # Reassign if still busy
    if is_port_open(plan.port):
        plan.port = find_free_port(plan.port + 1, plan.port + 100)
        print(f"[launcher] Flask port conflict → {plan.port}")

    env["PORT"] = str(plan.port)

    # ── React + Flask: two processes ──────────────────────────────────────────
    if fw == "react" and bw in ("flask", "fastapi"):
        npm = _find_npm()
        if not npm:
            print("[launcher] npm not found — serving Flask only")
            fw = "html"  # fall through to Flask only
        else:
            # 1. Launch Flask backend
            python    = get_python_executable(task_dir)
            entrypoint = next(
                (f["path"] for f in plan.files if f.get("is_entrypoint")),
                "app.py"
            )
            full_entry = os.path.join(task_dir, entrypoint)
            flask_env = {**env, "FLASK_ENV": "development", "FLASK_DEBUG": "0"}

            print(f"[launcher] Starting Flask on port {plan.port}...")
            flask_proc = _popen([python, entrypoint], task_dir, flask_env, "flask")

            # 2. Launch Vite dev server — detect actual port from stdout
            react_port = react_port or find_free_port(6100, 6200)
            plan._react_port = react_port
            print(f"[launcher] Starting Vite on port {react_port}...")
  # AFTER:
            vite_proc, actual_vite_port = _popen_vite([npm, "run", "dev"], task_dir, env, intended_port=react_port)

            if actual_vite_port != react_port:
                print(f"[launcher] Vite switched port: {react_port} → {actual_vite_port}")
            react_port       = actual_vite_port
            plan._react_port = actual_vite_port


            # Store vite proc so caller can terminate it too
            _secondary_procs[task_dir] = vite_proc

            # Preview URL = Vite (what the user sees)
            # Return flask_proc as primary (managed by pipeline), Vite port as display port
            # But we need to return the REACT port since that's the preview
            # Store flask_proc inside vite info so api.py can terminate both
            if vite_proc:
                vite_proc._flask_proc = flask_proc  # attach for cleanup
            
            print(f"[launcher] React app: http://localhost:{react_port}")
            print(f"[launcher] Flask API: http://localhost:{plan.port}")
            return vite_proc, react_port

    # ── Streamlit ─────────────────────────────────────────────────────────────
    if fw == "streamlit" or bw == "streamlit":
        python    = get_python_executable(task_dir)
        entrypoint = next((f["path"] for f in plan.files if f.get("is_entrypoint")), "app.py")
        cmd = [
            python, "-m", "streamlit", "run",
            entrypoint,
            "--server.port", str(plan.port),
            "--server.headless", "true",
            "--server.address", "0.0.0.0",
            "--server.enableCORS", "false",
            "--server.enableXsrfProtection", "false",
            "--browser.gatherUsageStats", "false",
        ]
        proc = _popen(cmd, task_dir, env, "streamlit")
        return proc, plan.port

    # ── Flask / FastAPI / HTML ────────────────────────────────────────────────
    python    = get_python_executable(task_dir)
    entrypoint = next((f["path"] for f in plan.files if f.get("is_entrypoint")), "app.py")
    full_entry = os.path.join(task_dir, entrypoint)

    flask_env = {**env, "FLASK_ENV": "development", "FLASK_DEBUG": "0",
                 "FLASK_APP": entrypoint}
    proc = _popen([python, entrypoint], task_dir, flask_env, "flask")
    return proc, plan.port


def get_app_url(plan: ProjectPlan) -> str:
    react_port = getattr(plan, "_react_port", None)
    if plan.frontend_framework == "react" and react_port:
        return f"http://localhost:{react_port}"
    return f"http://localhost:{plan.port}"