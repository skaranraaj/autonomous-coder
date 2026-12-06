"""
architect.py — Project planning agent.

Designs the full project structure before any code is written:
stack decision, file tree, database schema, ports, run commands.
"""

import os, json, re, socket, time
from dataclasses import dataclass, field, asdict
from typing import Optional
from langchain_core.messages import HumanMessage, SystemMessage


def find_free_port(start: int = 5000, end: int = 5100) -> int:
    for port in range(start, end):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


@dataclass
class ProjectPlan:
    project_name: str
    description: str
    frontend_framework: str    # streamlit | react | html | none
    backend_framework: str     # flask | fastapi | streamlit | none
    language_primary: str      # python | javascript | typescript
    language_secondary: str    # javascript | none
    port: int
    run_command: str
    install_command: str
    files: list = field(default_factory=list)
    database: dict = field(default_factory=dict)
    python_deps: list = field(default_factory=list)
    node_deps: list = field(default_factory=list)
    architecture_notes: str = ""
    api_contract: list = field(default_factory=list) 
    _react_port: int = 0

    def to_dict(self) -> dict:
        return asdict(self)
    
    @classmethod
    def from_dict(cls, d: dict) -> "ProjectPlan":
        return cls(
            project_name=d.get("project_name", "project"),
            description=d.get("description", ""),
            frontend_framework=d.get("frontend_framework", "html"),
            backend_framework=d.get("backend_framework", "flask"),
            language_primary=d.get("language_primary", "python"),
            language_secondary=d.get("language_secondary", "javascript"),
            port=d.get("port", 5001),
            run_command=d.get("run_command", "python app.py"),
            install_command=d.get("install_command", "pip install -r requirements.txt"),
            files=d.get("files", []),
            database=d.get("database", {}),
            python_deps=d.get("python_deps", []),
            node_deps=d.get("node_deps", []),
            architecture_notes=d.get("architecture_notes", ""),
            api_contract=d.get("api_contract", []),
            _react_port=d.get("_react_port", 0)
        )
    
def save_spec_docs(task_dir: str, task: str, clarifications: str,
                   plan: ProjectPlan):
        """
        Write spec-kit style markdown docs to task_dir/.specify/
        These give the generator richer per-file context.
        """
        spec_dir = os.path.join(task_dir, ".specify")
        os.makedirs(spec_dir, exist_ok=True)

        # spec.md — what to build (from user input + clarifications)
        spec_md = f"""# Specification

    ## What to Build
    {task}

    ## Clarifications & Requirements
    {clarifications or 'No additional clarifications provided.'}

    ## Acceptance Criteria
    - App must be fully functional with no placeholder code
    - All UI interactions must work correctly
    - No console errors in the browser
    """
        with open(os.path.join(spec_dir, "spec.md"), "w", encoding="utf-8") as f:
            f.write(spec_md)

        # plan.md — tech stack + architecture (from architect agent)
        plan_md = f"""# Technical Plan

    ## Stack
    - Frontend: {plan.frontend_framework}
    - Backend: {plan.backend_framework}
    - Primary language: {plan.language_primary}
    - Port: {plan.port}

    ## Architecture
    {plan.architecture_notes or 'Standard Flask + HTML architecture.'}

    ## Run Command
    {plan.run_command}

    ## Dependencies
    Python: {', '.join(plan.python_deps) or 'none'}
    Node: {', '.join(plan.node_deps) or 'none'}

    ## Full Plan Context
    {plan.description}
    """
        with open(os.path.join(spec_dir, "plan.md"), "w", encoding="utf-8") as f:
            f.write(plan_md)

        # tasks.md — per-file task list (from architect file_specs)
        tasks_lines = ["# Implementation Tasks\n"]
        for i, f in enumerate(plan.files, 1):
            tasks_lines.append(f"## Task {i}: `{f['path']}`")
            tasks_lines.append(f"**Language:** {f.get('language', 'unknown')}")
            tasks_lines.append(f"**Purpose:** {f.get('purpose', 'implement this file')}")
            tasks_lines.append(f"**Entrypoint:** {'yes' if f.get('is_entrypoint') else 'no'}")
            tasks_lines.append("")
        tasks_md = "\n".join(tasks_lines)
        with open(os.path.join(spec_dir, "tasks.md"), "w", encoding="utf-8") as f:
            f.write(tasks_md)

        print(f"[spec-kit] Wrote spec.md, plan.md, tasks.md to {spec_dir}")

        # In save_spec_docs, add a new api_contract.md file:

    # ── api_contract.md — exact API between Flask and JS ─────────────────────
        api_lines = ["# API Contract\n"]
        api_lines.append("This contract MUST be followed exactly by both app.py and main.js.\n")

        if plan.backend_framework == "flask":
            api_lines.append("## Routes\n")
            for f in plan.files:
                if f.get("language") == "python" and f.get("is_entrypoint"):
                    api_lines.append("### GET /")
                    api_lines.append("- Returns: `render_template('index.html')`")
                    api_lines.append("- JS usage: page load only, never fetch this\n")

# AFTER — use the architect's REAL endpoint list:
            if getattr(plan, "api_contract", None):
                # Use the architect's actual planned endpoints — the single
                # source of truth that both Flask and React generate from.
                for ep in plan.api_contract:
                    method = ep.get("method", "GET").upper()
                    path   = ep.get("path", "/")
                    api_lines.append(f"### {method} {path}")
                    if ep.get("purpose"):
                        api_lines.append(f"- Purpose: {ep['purpose']}")
                    if ep.get("request"):
                        api_lines.append(f"- Request body: `{ep['request']}`")
                    api_lines.append(f"- Response: `{ep.get('response', {})}`")
                    # Give React the exact call pattern
                    if method == "GET":
                        api_lines.append(f"- React: `axios.get('{path}')` — relative path, Vite proxies to Flask")
                    else:
                        api_lines.append(f"- React: `axios.{method.lower()}('{path}', body)` — relative path")
                    api_lines.append("")
            else:
                # Fallback: no architect contract — generic CRUD
                api_lines.append("### POST /api/action")
                api_lines.append("- Request: `{\"data\": ...}`")
                api_lines.append("- Response: `{\"result\": ..., \"error\": null}`\n")

        api_lines.append("## JS Rules")
        api_lines.append("- NEVER use GET for data-changing operations")
        api_lines.append("- ALWAYS parse response as JSON: `await res.json()`")
        api_lines.append("- NEVER display raw response text in the UI")
        api_lines.append("- ALWAYS check `data.error` before displaying `data.result`")
        api_lines.append("- ALWAYS set Content-Type: application/json on POST requests")
        api_lines.append("- React: use RELATIVE paths (`/api/...`), NEVER `http://localhost:5000/...`")
        api_lines.append("  — Vite proxies `/api` to Flask; full URLs break the proxy and cause 405s")
        api_lines.append("- Method (GET/POST) for each route MUST match the contract above exactly\n")

        api_contract = "\n".join(api_lines)
        with open(os.path.join(spec_dir, "api_contract.md"), "w", encoding="utf-8") as f:
            f.write(api_contract)
        return spec_dir


ARCHITECT_PROMPT = """You are a senior software architect. Plan the complete technical
structure of a web application BEFORE any code is written.

STACK DECISION GUIDE:
- Data apps / analytics / ML / internal dashboards → Streamlit (Python only, fastest)
- Simple CRUD / content sites → Flask + HTML/Tailwind + vanilla JS
- Rich interactive UI, real-time, complex state → Flask (API) + React (frontend)
- The user saying "production", "impressive", "modern" → React + Flask
- Simple calculator, todo, form → Flask + HTML or Streamlit

REACT + FLASK ARCHITECTURE (when chosen):
- Flask runs on port 5000 (backend API, serves JSON)
- React/Vite runs on port 5173 (frontend dev server)
- React fetches from http://localhost:5000/api/...
- Flask must have CORS enabled: flask_cors
- Files: app.py, src/App.jsx, src/components/*.jsx, src/index.css
- For React apps ALWAYS include these files in addition to components:
  * package.json (npm dependencies)
  * vite.config.js (Vite configuration with /api proxy to Flask)
  * index.html (HTML entry point)
  * src/main.jsx (React DOM render entry)
  These are REQUIRED for the React app to run — never omit them
-For any Flask route that allows GET, the GET path must READ and return data without requiring a request body. 
 A GET with no body must never raise. Pattern: if request.method == 'GET' and not <identifier>: return jsonify(<list of all rows>). 
 Only POST (or a GET that explicitly carries an identifier) performs writes/mutations. 
 Never call a helper that raises on a missing JSON field inside a GET handler.

FLASK-ONLY ARCHITECTURE:
- Single port (e.g. 5000)
- app.py serves HTML via Jinja2 templates
- templates/index.html with Tailwind via CDN
- static/js/main.js for interactivity — MUST be VANILLA JavaScript only
- NEVER use React, JSX, import/export, or any framework in static/js/main.js
- static/js/main.js uses only: document.getElementById, addEventListener, fetch, DOM manipulation
- templates/index.html MUST reference JS using Flask url_for:
    <script src="{{ url_for('static', filename='js/main.js') }}" defer></script>
  NEVER use bare paths like /main.js or /static/js/main.js
- Flask app.py MUST end with:
  if __name__ == '__main__':
      app.run(host='0.0.0.0', port=ACTUAL_PORT, debug=False)

STREAMLIT ARCHITECTURE:
- Single file app.py (or multi-page in pages/)
- Port 8501 by default
- No separate frontend

DATABASE:
- Always SQLite for prototypes (no setup needed)
- Design real schema with proper columns and types
- Include 5-10 realistic seed rows

FILE NAMING:
- React components: src/components/ComponentName.jsx
- React entry: src/App.jsx (is_entrypoint: false), app.py is_entrypoint: true
- Flask: app.py (is_entrypoint: true), templates/index.html, static/js/main.js

Reply with ONLY valid JSON:
{
  "project_name": "snake_case_name",
  "description": "what this does and why it's built this way",
  "frontend_framework": "streamlit|react|html|none",
  "backend_framework": "flask|fastapi|streamlit|none",
  "language_primary": "python|javascript|typescript",
  "language_secondary": "javascript|none",
  "port": 0,
  "run_command": "exact command",
  "install_command": "pip install -r requirements.txt",
  "files": [
    {
      "path": "app.py",
      "purpose": "Flask API with routes for /api/data, /api/create etc. Ends with app.run(host='127.0.0.1', port=5000, debug=False)",
      "language": "python",
      "is_entrypoint": true
    }
  ],
  "database": {
    "engine": "sqlite|none",
    "tables": [{"name": "...", "columns": [{"name": "...", "type": "..."}]}],
    "notes": "..."
  },
  "python_deps": ["flask", "flask-cors"],
  "node_deps": ["react", "react-dom"],
  "architecture_notes": "Why this stack, what makes it good for this task",

  "api_contract": [
    {
      "path": "/api/analysis",
      "method": "GET",
      "request": null,
      "response": {"results": [{"filename": "str", "date": "str", "result": "str"}]},
      "purpose": "Fetch all analysis results for the dashboard"
    },
    {
      "path": "/api/scan",
      "method": "POST",
      "request": {"filename": "str"},
      "response": {"result": "str", "error": "str|null"},
      "purpose": "Scan a file and return result"
    }
  ]
}

-  Define EVERY API endpoint the app needs in api_contract. Each frontend data
   fetch and each backend route MUST correspond to exactly one contract entry.
   Use GET for reading data, POST for creating/changing. Frontend and backend
   will both be generated from this contract — they must match it exactly.
"""


def create_project_plan(task: str, clarifications: str, llm) -> Optional[ProjectPlan]:
    prompt = (
        f"Design the architecture for:\n\n"
        f"Task: {task}\n\n"
        + (f"Requirements: {clarifications}\n\n" if clarifications else "")
        + "Reply with ONLY the JSON plan."
    )

    for attempt in range(3):
        try:
            response = llm.invoke([
                SystemMessage(content=ARCHITECT_PROMPT),
                HumanMessage(content=prompt)
            ])
            raw = response.content.strip()
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if not match:
                raise ValueError("No JSON in response")

            data = json.loads(match.group())

            # Assign real free ports
            fw = data.get("frontend_framework", "streamlit")
            bw = data.get("backend_framework", "flask")

            if fw == "react":
                # Flask backend on 5000, React on 5173
                flask_port = find_free_port(5000, 5100)
                data["port"] = flask_port   # primary port = Flask API
                data["_react_port"] = find_free_port(5173, 5200)
            elif fw == "streamlit" or bw == "streamlit":
                data["port"] = find_free_port(8501, 8600)
            else:
                data["port"] = find_free_port(5000, 5100)

            # Fix run_command with actual port
            port = data["port"]
            if fw == "streamlit" or bw == "streamlit":
                entry = next(
                    (f["path"] for f in data.get("files", []) if f.get("is_entrypoint")),
                    "app.py"
                )
                data["run_command"] = (
                    f"streamlit run {entry} "
                    f"--server.port {port} --server.headless true"
                )
            elif fw == "react":
                data["run_command"] = f"python app.py  # Flask on :{port}, React on :5173"
            else:
                data["run_command"] = f"python app.py"

            # Ensure flask-cors is in deps if React+Flask
            if fw == "react" and bw == "flask":
                if "flask-cors" not in data.get("python_deps", []):
                    data["python_deps"] = data.get("python_deps", []) + ["flask-cors", "flask"]
                if "flask" not in data["python_deps"]:
                    data["python_deps"].append("flask")

            # Build ProjectPlan
            plan = ProjectPlan(**{
                k: v for k, v in data.items()
                if k in ProjectPlan.__dataclass_fields__
            })

            print(f"[architect] Plan: {plan.frontend_framework}+{plan.backend_framework} "
                  f"| {len(plan.files)} files | port {plan.port}")
            return plan

        except Exception as e:
            print(f"[architect] Attempt {attempt+1} failed: {e}")
            if attempt == 2:
                return None
            time.sleep(2)

    return None


def plan_to_prompt(plan: ProjectPlan) -> str:
    files_list = "\n".join(
        f"  - {f['path']}: {f['purpose']}"
        for f in plan.files
    )

    db_section = ""
    if plan.database and plan.database.get("engine") not in ("none", None, ""):
        tables = plan.database.get("tables", [])
        db_section = f"\nDatabase ({plan.database['engine']}):\n" + "\n".join(
            f"  - {t['name']}: " + ", ".join(
                f"{c['name']} ({c['type']})" for c in t.get("columns", [])
            )
            for t in tables
        )

    react_note = ""
    if plan.frontend_framework == "react":
        react_note = (
            f"\nReact dev server runs on port 5173, fetches from http://localhost:{plan.port}/api/..."
            f"\nFlask backend runs on port {plan.port}, must have CORS enabled for http://localhost:5173"
        )

    return (
        f"Project: {plan.project_name}\n"
        f"Stack: {plan.frontend_framework} + {plan.backend_framework}\n"
        f"Primary language: {plan.language_primary}\n"
        f"Backend port: {plan.port}\n"
        f"{react_note}\n"
        f"Architecture: {plan.architecture_notes}\n\n"
        f"Files:\n{files_list}"
        f"{db_section}\n\n"
        f"Python deps: {', '.join(plan.python_deps)}\n"
        f"Node deps: {', '.join(plan.node_deps)}"
    )

def derive_plan_feature_requirements(plan, features: list, llm) -> dict:
    """
    Emit feature-verification requirements grounded in THIS plan's actual files.
    Returns {feature: [{layer, signals, desc}, ...]} suitable for passing to
    feature_check via derive_feature_requirements(..., provided=<this>).

    One small call. The architect already knows the file layout, so signals can
    reference real filenames/routes instead of generic guesses. Cached downstream
    by feature_check, so this authors once per (feature-set, plan shape).
    """
    if not features or llm is None:
        return {}
    import json, re
    from langchain_core.messages import HumanMessage, SystemMessage

    file_list = "\n".join(f"- {f['path']} ({f.get('purpose','')})" for f in plan.files)
    sys = (
        "You define how to VERIFY each feature is implemented IN THIS PROJECT.\n"
        "Given the planned files and the features, output checkable signals per "
        "feature. Respond ONLY with JSON, no prose, no fences:\n"
        '{ "<feature>": [ {"layer":"backend"|"frontend",'
        ' "signals":["concrete code substring or a|b that must appear"],'
        ' "desc":"short phrase"} ] }\n'
        "Rules: 1-3 requirements per feature, 1-3 concrete signals each "
        "(e.g. 'request.files', '@app.route(\"/api/scan\"', 'type=\"file\"'). "
        "backend=Python/Flask files; frontend=JSX/JS/HTML. High precision: a "
        "signal must be present when the feature works and absent when missing."
    )
    user = (f"Features: {', '.join(features)}\n\n"
            f"Planned files:\n{file_list}\n\n"
            f"Stack: {plan.frontend_framework}+{plan.backend_framework}")
    try:
        r = llm.invoke([SystemMessage(content=sys), HumanMessage(content=user)])
        raw = re.sub(r"^```(?:json)?\s*", "", r.content.strip())
        raw = re.sub(r"\s*```$", "", raw).strip()
        data = json.loads(raw)
        # validate shape; keep only well-formed entries
        out = {}
        for feat, reqs in data.items():
            clean = []
            for req in reqs if isinstance(reqs, list) else []:
                if isinstance(req, dict) and req.get("layer") in ("backend", "frontend") \
                   and isinstance(req.get("signals"), list) and req["signals"]:
                    clean.append({"layer": req["layer"],
                                  "signals": [str(s) for s in req["signals"]][:3],
                                  "desc": str(req.get("desc", feat))})
            if clean:
                out[feat] = clean[:3]
        return out
    except Exception as e:
        print(f"[architect] feature-requirements failed: {e}")
        return {}