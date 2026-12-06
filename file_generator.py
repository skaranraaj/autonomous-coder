"""
file_generator.py — Generates each file in a ProjectPlan individually.
Each file gets language-specific, production-quality prompts.
"""

import os, re, time
from typing import Optional
from dataclasses import dataclass
from langchain_core.messages import HumanMessage, SystemMessage
from diagnostician import clean_code_text

@dataclass
class GeneratedFile:
    path: str
    language: str
    code: str
    is_entrypoint: bool = False


LANG_PROMPTS = {

    "python": """You are writing Python for a production web application.
Rules:
- Complete, runnable code — zero TODOs, zero placeholders
- Proper imports at the top, type hints on all functions
- Error handling on all I/O, database, and network operations
- If Flask: ALWAYS end with:
    * The index route MUST be: @app.route('/') returning render_template('index.html', ...)
    * NEVER return raw file contents, JS strings, or open() calls from routes
    * NEVER serve static files manually — Flask serves them automatically from /static/
    * NEVER use {{ now() }} or any Python functions in Jinja2 templates
    * Pass date/time as a variable: return render_template('index.html', year=datetime.now().year)
    * Or just hardcode the year in the template as plain text
    if __name__ == '__main__':
        app.run(host='0.0.0.0', port=PORT, debug=False)
  where PORT is the actual port number from the plan
- If Flask: include ALL routes and return proper JSON or render_template
- If SQLite: use context managers, close connections properly
- Seed the database with 5-10 realistic rows on first run
- Never use app.run(debug=True) in production code

""",

# AFTER:
    "javascript": """You are writing VANILLA JavaScript (ES6+) for a Flask web app.
Rules:
- NO React, NO JSX, NO import/export statements, NO npm packages
- Use only browser-native APIs: document.getElementById, querySelector, addEventListener, fetch
- Use const/let, arrow functions, async/await
- CRITICAL — NEVER use getElementById for buttons individually. Instead use querySelectorAll:
    CORRECT: document.querySelectorAll('[data-action]').forEach(btn => btn.addEventListener('click', handler))
    CORRECT: document.querySelectorAll('.calc-btn').forEach(btn => btn.addEventListener('click', handler))
    CORRECT: document.querySelector('#display')  ← only for single unique elements like display/input
    WRONG: document.getElementById('btn-7').addEventListener(...)  ← breaks if ID doesn't exist
- ALWAYS null-check before using an element:
    const el = document.getElementById('display');
    if (!el) return;  ← add this guard
- Wrap ALL code in DOMContentLoaded:
    document.addEventListener('DOMContentLoaded', () => { ... all code here ... })
- Use data attributes to identify button types:
    HTML: <button data-value="7" class="calc-btn">7</button>
    JS:   btn.dataset.value  to read the value
- Handle loading states and errors with DOM manipulation
- Use Tailwind CSS classes (loaded via CDN)
- Script loaded at bottom of body, NO defer
- Make it clean, well-commented, and fully functional
""",

    "javascript_react": """You are writing modern JavaScript/ES6+ for a React web app.
Rules:
- Use const/let, arrow functions, async/await throughout
- React: functional components only, useState/useEffect hooks
- Fetch data from the Flask backend API (not hardcoded)
- Handle loading states and error states in every component
- Use Tailwind CSS classes for all styling (loaded via CDN or config)
- Export default from every component file
- Never use class components, never use var
- Make it visually impressive — proper layouts, colours, animations
""",

    "typescript": """You are writing TypeScript for a production web application.
Rules:
- Proper interfaces/types for ALL data shapes, no 'any'
- Strict null checks, optional chaining where appropriate
- Async functions return typed Promises
- React: functional components with typed props interfaces
""",

    "html": """You are writing production-quality HTML5 for a Flask/Jinja2 template.
Rules:
- Semantic elements: header, main, section, article, nav, footer
- Proper meta tags: charset, viewport, description
- Tailwind CSS via CDN: <script src="https://cdn.tailwindcss.com"></script>
- Mobile-responsive from the start
- CRITICAL — Flask static files MUST use url_for:
    JS: <script src="{{ url_for('static', filename='js/main.js') }}"></script>
  Place at BOTTOM of <body>, NO defer attribute
  NEVER use bare paths like /main.js — they 404
- CRITICAL — Use data attributes on buttons, NOT individual IDs:
    CORRECT: <button data-value="7" class="calc-btn p-4 ...">7</button>
    CORRECT: <button data-action="clear" class="calc-btn p-4 ...">C</button>
    CORRECT: <button data-action="equals" class="calc-btn p-4 ...">=</button>
    WRONG: <button id="btn-7" onclick="...">7</button>
  The JS file selects ALL buttons via querySelectorAll('.calc-btn') and reads data attributes
- Only use id="" for UNIQUE single elements: id="display", id="result", id="history"
- NEVER use inline onclick handlers
- Make it visually impressive with Tailwind — proper grid layout, colors, hover effects
- Include real complete content, not Lorem ipsum
- NEVER use {{ now() }}, {{ datetime }}, or any Python functions in templates
  For copyright year just hardcode it: &copy; 2026
  Flask does not inject Python builtins into Jinja2 context automatically
""",

    "css": """You are writing modern CSS.
Rules:
- CSS custom properties (variables) for colours, spacing, fonts
- Mobile-first with responsive breakpoints
- Smooth transitions on all interactive elements (0.2s ease)
- Flexbox/Grid for layouts, never floats
- Consistent naming: BEM or utility-first
- Import Google Fonts for typography
""",

    "sql": """You are writing SQL schema and seed data.
Rules:
- CREATE TABLE IF NOT EXISTS for all tables
- Proper data types: TEXT, INTEGER, REAL, BLOB, DATETIME
- PRIMARY KEY, NOT NULL, UNIQUE constraints where appropriate
- Indexes on foreign keys and frequently queried columns
- At least 8 realistic INSERT rows per table
- Comments explaining each table's purpose
""",

    "yaml": """You are writing YAML configuration.
Rules:
- 2-space indentation throughout
- Comments explaining each section
- Environment variable references: ${VAR_NAME}
- Never hardcode secrets or passwords
""",

    "jsx": """You are writing React JSX for a production-quality web application.
Rules:
- Functional components with hooks (useState, useEffect, useCallback)
- Fetch data from the Flask API running on the backend port
- Handle: loading skeleton, error state, empty state
- Tailwind CSS for all styling — make it look professional and polished
- Use a consistent colour scheme that fits the app's domain
- Add smooth transitions, hover effects, clean typography
- Components should be self-contained and reusable
- Export default at the bottom of every file
- Never inline event handlers that are longer than one expression

CRITICAL — defensive data handling (prevents blank-screen crashes):
- Initialize array state to [] and object state to null, NEVER undefined.
- Before calling .map/.filter/.length on fetched data, guard it:
  use `(data?.results || []).map(...)` NOT `data.results.map(...)`.
- The API response shape may differ from what you expect. Access nested
  fields with optional chaining: `item?.name`, `response?.data?.results`.
- If the response could be an array OR an object with a results key, handle
  both: `const rows = Array.isArray(data) ? data : (data?.results || []);`
- Never assume a fetch succeeded — render an error state if it throws,
  an empty state if the result is empty, and the data only when present.
- A single undefined access crashes the whole app to a blank screen, so
  every property access on fetched data must be guarded.
""",

    "tsx": """You are writing React TSX with TypeScript.
Rules:
- All props typed with interfaces
- All useState hooks typed
- All API responses typed
- functional components, hooks, no class components
- Tailwind CSS for styling
""",
}

FILE_GENERATOR_SYSTEM = """You are generating a SINGLE FILE that is part of a larger project.

You have:
1. The overall project architecture and plan
2. The specific file to generate with its purpose
3. Context about other files (for imports/references)

CRITICAL RULES:
- Output ONLY the raw file content — no markdown fences, no explanations
- The file must be complete and immediately runnable/importable
- Use the EXACT port number from the plan in any server configuration
- Reference other files by their correct paths as specified in the plan
- Make the code genuinely impressive — production quality, not a demo
"""

def _strip_fences(code: str) -> str:
    """Remove all markdown code fences from LLM output — handles every variant."""
    code = code.strip()
    code = re.sub(r"^```[\w]*\r?\n?", "", code)
    code = re.sub(r"\n?```\s*$", "", code)
    if "```" in code:
        blocks = re.findall(r"```[\w]*\n(.*?)```", code, re.DOTALL)
        if blocks:
            code = max(blocks, key=len)
    return code.strip()

def generate_single_file(file_info: dict, plan_context: str, task: str,
                         all_files: list, llm, clarifications: str = "",
                         spec_context: str = "") -> Optional[object]:
    lang = file_info.get("language", "python")

    # Map jsx/tsx to their prompts
    prompt_key = lang
    if lang in ("jsx", "tsx"):
        prompt_key = lang
    elif lang == "javascript" and file_info.get("path", "").endswith(".jsx"):
        prompt_key = "jsx"
    elif lang == "javascript":
        path = file_info.get("path", "")
        is_react_file = path.startswith("src/") or "components" in path
        prompt_key = "javascript_react" if is_react_file else "javascript"
    lang_rules = LANG_PROMPTS.get(prompt_key, LANG_PROMPTS["python"])

    # ── Knowledge base check — skip LLM if high-quality cached impl exists ──
    try:
        from knowledge_agent import search_skills
        impl_skills = search_skills(
            query    = f"{task} {file_info.get('purpose', '')}",
            language = lang,
            top_k    = 1,
        )
        if impl_skills and impl_skills[0].quality >= 0.8:
            skill = impl_skills[0]
            # Only use cache as full implementation if it's an impl_pattern
            # (complete file), not a skill snippet (partial pattern)
            if "impl_pattern" not in skill.id and "impl_pattern" not in skill.tags:
                impl_skills = []  # use as context only, not full replacement
            else:
                code_match = re.search(rf'```{lang}\n(.*?)```', skill.content, re.DOTALL)
                if code_match:
                    code = code_match.group(1).strip()
                    # Must be substantial — at least 50 lines for a real file
                    if len(code.splitlines()) >= 50:
                        print(f"[generator] Cache hit — using skill '{skill.title}' for {file_info['path']} (quality={skill.quality:.2f})")
                        return GeneratedFile(
                            path         = file_info["path"],
                            language     = lang,
                            code         = code,
                            is_entrypoint= file_info.get("is_entrypoint", False),
                        )
    except Exception as e:
        print(f"[generator] Knowledge check failed: {e}")
    # ── End knowledge base check — fall through to LLM ─────────────────────

    other_files = "\n".join(
        f"  - {f['path']}: {f['purpose']}"
        for f in all_files
        if f["path"] != file_info["path"]
    )

    system = f"{FILE_GENERATOR_SYSTEM}\n\n{lang_rules}"

    user = (
            f"YOUR SPECIFIC JOB: Generate `{file_info['path']}`\n"
            f"Purpose: {file_info.get('purpose', '')}\n"
            f"Language: {lang}\n"
            f"Entrypoint: {file_info.get('is_entrypoint', False)}\n\n"
            + (f"Structured spec and plan:\n{spec_context[:2000]}\n\n" if spec_context else "")
            + f"Task: {task}\n\n"
            + (f"Requirements: {clarifications}\n\n" if clarifications else "")
            + f"Project plan:\n{plan_context}\n\n"
            + f"Other project files:\n{other_files or '  (this is the only file)'}\n\n"
            + "Output ONLY the file content. No markdown, no explanation."
        )

    for attempt in range(3):
        try:
            response = llm.invoke([
                SystemMessage(content=system),
                HumanMessage(content=user)
            ])

            code = response.content.strip()
            code = _strip_fences(code)

            if len(code) < 20:
                raise ValueError(f"Output too short ({len(code)} chars)")

            return GeneratedFile(
                path=file_info["path"],
                language=lang,
                code=code,
                is_entrypoint=file_info.get("is_entrypoint", False)
            )

        except Exception as e:
            print(f"[file_gen] {file_info['path']} attempt {attempt+1}: {e}")
            if attempt == 2:
                return None
            time.sleep(2)

    return None


def write_project_files(generated_files: list, task_dir: str) -> dict:
    results = {}
    for gf in generated_files:
        path = gf.path if hasattr(gf, 'path') else gf.get("path", "")

        # Skip paths that look like directories
        if not path or path.endswith("/") or path.endswith("\\"):
            print(f"[writer] Skipping directory path: {path}")
            continue

        # Skip if path has no filename component
        basename = os.path.basename(path)
        if not basename or "." not in basename:
            print(f"[writer] Skipping invalid path (no filename): {path}")
            continue
        
        full_path = os.path.join(task_dir, gf.path)
        os.makedirs(os.path.dirname(os.path.abspath(full_path)), exist_ok=True)
        try:
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(clean_code_text(gf.code))
            results[gf.path] = True
            print(f"[writer] Wrote {gf.path} ({len(gf.code)} chars)")
        except Exception as e:
            print(f"[writer] Failed {gf.path}: {e}")
            results[gf.path] = False
    return results


def generate_requirements_files(plan, task_dir: str):
    if plan.python_deps:
        req_path = os.path.join(task_dir, "requirements.txt")
        with open(req_path, "w") as f:
            f.write("\n".join(plan.python_deps))
        print(f"[writer] Wrote requirements.txt ({len(plan.python_deps)} deps)")

# ADD this entire function after generate_requirements_files:
def generate_readme(plan, task_dir: str, task: str):
    """
    Generate a README.md with hosting and run instructions for the generated app.
    Deterministic — no LLM. Tailored to the detected stack.
    """
    name      = plan.project_name.replace("_", " ").title()
    is_react  = plan.frontend_framework == "react"
    is_flask  = plan.backend_framework in ("flask", "fastapi")
    flask_port = plan.port
    react_port = getattr(plan, "_react_port", 5173)

    lines = [f"# {name}\n", f"> {task}\n"]

    lines.append("## Stack")
    lines.append(f"- Frontend: {plan.frontend_framework}")
    lines.append(f"- Backend: {plan.backend_framework}")
    if plan.python_deps:
        lines.append(f"- Python deps: {', '.join(plan.python_deps)}")
    if is_react and plan.node_deps:
        lines.append(f"- Node deps: {', '.join(plan.node_deps)}")
    lines.append("")

    lines.append("## Run Locally")
    lines.append("")
    if is_flask:
        lines.append("### Backend (Flask)")
        lines.append("```bash")
        lines.append("python -m venv venv")
        lines.append("# Windows:")
        lines.append("venv\\Scripts\\activate")
        lines.append("# macOS/Linux:")
        lines.append("source venv/bin/activate")
        lines.append("pip install -r requirements.txt")
        entry = next((f["path"] for f in plan.files if f.get("is_entrypoint")), "app.py")
        lines.append(f"python {entry}")
        lines.append("```")
        lines.append(f"Backend runs on http://localhost:{flask_port}")
        lines.append("")
    if is_react:
        lines.append("### Frontend (React + Vite)")
        lines.append("```bash")
        lines.append("npm install")
        lines.append("npm run dev")
        lines.append("```")
        lines.append(f"Frontend runs on http://localhost:{react_port}")
        lines.append(f"The Vite dev server proxies `/api/*` to the Flask backend on port {flask_port}.")
        lines.append("")

    lines.append("## Hosting (Production)")
    lines.append("")
    if is_react:
        lines.append("### Build the frontend")
        lines.append("```bash")
        lines.append("npm run build   # outputs to dist/")
        lines.append("```")
        lines.append("Serve `dist/` with any static host (Netlify, Vercel, Nginx, GitHub Pages).")
        lines.append("")
        lines.append("### Deploy the backend")
        lines.append("Host the Flask API separately (Render, Railway, Fly.io, or a VPS):")
        lines.append("```bash")
        lines.append("pip install gunicorn")
        entry_mod = next((f["path"] for f in plan.files if f.get("is_entrypoint")), "app.py")
        entry_mod = entry_mod.replace(".py", "").replace("/", ".")
        lines.append(f"gunicorn {entry_mod}:app --bind 0.0.0.0:{flask_port}")
        lines.append("```")
        lines.append("")
        lines.append("### Point frontend to the hosted API")
        lines.append("After deploying the backend, set the API base URL in your frontend "
                     "(replace the dev proxy) to your hosted backend URL, then rebuild.")
    elif is_flask:
        lines.append("Use a production WSGI server (don't use the Flask dev server in prod):")
        lines.append("```bash")
        lines.append("pip install gunicorn")
        entry_mod = next((f["path"] for f in plan.files if f.get("is_entrypoint")), "app.py")
        entry_mod = entry_mod.replace(".py", "").replace("/", ".")
        lines.append(f"gunicorn {entry_mod}:app --bind 0.0.0.0:{flask_port} --workers 4")
        lines.append("```")
        lines.append("Deploy to Render, Railway, Fly.io, Heroku, or any VPS with the command above.")
    lines.append("")

    lines.append("## Notes")
    lines.append("- If the app uses system tools (ClamAV, FFmpeg, Tesseract), install them "
                 "separately via your OS package manager (choco/brew/apt).")
    lines.append("- Database (if any) is SQLite — the file is created automatically on first run.")
    lines.append("")

    readme_path = os.path.join(task_dir, "README.md")
    with open(readme_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"[writer] Wrote README.md")
    return readme_path

# In file_generator.py:

# Known npm package names for common imports
IMPORT_TO_PACKAGE = {
    "react-router-dom":      "react-router-dom",
    "react-router":          "react-router-dom",
    "axios":                 "axios",
    "framer-motion":         "framer-motion",
    "recharts":              "recharts",
    "chart.js":              "chart.js",
    "react-chartjs-2":       "react-chartjs-2",
    "date-fns":              "date-fns",
    "lodash":                "lodash",
    "uuid":                  "uuid",
    "zustand":               "zustand",
    "react-query":           "@tanstack/react-query",
    "@tanstack/react-query": "@tanstack/react-query",
    "react-hook-form":       "react-hook-form",
    "zod":                   "zod",
    "clsx":                  "clsx",
    "tailwind-merge":        "tailwind-merge",
}

def _scan_jsx_imports(task_dir: str) -> dict:
    """Scan all JSX/TSX files and return extra npm packages needed."""
    import glob, re
    extras = {}
    jsx_files = glob.glob(os.path.join(task_dir, "src", "**", "*.jsx"), recursive=True)
    jsx_files += glob.glob(os.path.join(task_dir, "src", "**", "*.tsx"), recursive=True)

    for fpath in jsx_files:
        try:
            with open(fpath, encoding="utf-8", errors="replace") as f:
                content = f.read()
            # Find all import statements
            for m in re.finditer(r"from ['\"]([^./'][^'\"]*)['\"]", content):
                pkg = m.group(1).split("/")[0]  # e.g. @tanstack/react-query → @tanstack
                if pkg.startswith("@"):
                    pkg = "/".join(m.group(1).split("/")[:2])  # scoped package

                npm_name = IMPORT_TO_PACKAGE.get(m.group(1)) or \
                           IMPORT_TO_PACKAGE.get(pkg)
                if npm_name and npm_name not in extras:
                    extras[npm_name] = "latest"
        except Exception:
            pass

    return extras


def generate_react_scaffold(plan, task_dir: str, generated_files: list = None):
    import json, os

    # Scan generated JSX for extra dependencies
    extra_deps = _scan_jsx_imports(task_dir)

    pkg = {
        "name": re.sub(r'[^a-z0-9-]', '-', plan.project_name.lower())[:40],
        "private": True,
        "version": "1.0.0",
        "type": "module",
        "scripts": {"dev": "vite", "build": "vite build"},
        "dependencies": {
            "react":     "^18.2.0",
            "react-dom": "^18.2.0",
            **extra_deps,  # dynamically detected packages
        },
        "devDependencies": {
            "@vitejs/plugin-react": "^4.2.0",
            "vite":                 "^5.0.0",
        }
    }

    # Don't overwrite if already generated with more content
    pkg_path = os.path.join(task_dir, "package.json")
    if os.path.exists(pkg_path):
        try:
            with open(pkg_path, encoding="utf-8") as f:
                existing = json.loads(f.read())
            # Merge extra deps into existing
            existing.setdefault("dependencies", {}).update(extra_deps)
            pkg = existing
        except Exception:
            pass

    with open(pkg_path, "w") as f:
        json.dump(pkg, f, indent=2)

    if extra_deps:
        print(f"[scaffold] Detected extra packages: {list(extra_deps.keys())}")
    print(f"[scaffold] Generated React scaffold")