"""
error_interceptor.py — Universal error detection and diagnosis across all stacks.

Catches and diagnoses errors from:
- Python / Flask / FastAPI / Django / Streamlit
- JavaScript / TypeScript / React / Vue
- SQLite / database errors
- Import / dependency errors
- Port / network errors
- Jinja2 template errors
"""

import re
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class DetectedError:
    stack:       str            # "python", "javascript", "jinja2", "sqlite", "port", "import"
    severity:    str            # "fatal", "warning", "info"
    message:     str            # human-readable description
    file:        Optional[str]  # which file caused it
    line:        Optional[int]  # line number if known
    fix_hint:    str            # what to tell the LLM to fix
    raw:         str            # original error text


# ── Pattern registry ──────────────────────────────────────────────────────────

PATTERNS = [

    # ── Python / Flask ────────────────────────────────────────────────────────
    {
        "stack": "python",
        "severity": "fatal",
        "regex": r'SyntaxError: (.+)\n.*line (\d+)',
        "message": "Python syntax error at line {2}: {1}",
        "file_regex": r'File "([^"]+\.py)"',
        "fix_hint": "Fix the Python syntax error at line {2} in {file}. Check for missing colons, unmatched brackets, or invalid indentation.",
    },
    {
        "stack": "python",
        "severity": "fatal",
        "regex": r"NameError: name '(.+)' is not defined",
        "message": "Python NameError: '{1}' is not defined",
        "file_regex": r'File "([^"]+\.py)"',
        "fix_hint": "'{1}' is used but never defined in {file}. Add the missing variable, import, or function definition.",
    },
    {
        "stack": "python",
        "severity": "fatal",
        "regex": r"ImportError: cannot import name '(.+)' from '(.+)'",
        "message": "Python ImportError: cannot import '{1}' from '{2}'",
        "file_regex": r'File "([^"]+\.py)"',
        "fix_hint": "'{1}' does not exist in '{2}'. Check the correct name or use a different import.",
    },
    {
        "stack": "import",
        "severity": "fatal",
        "regex": r"ModuleNotFoundError: No module named '(.+)'",
        "message": "Missing Python package: '{1}'",
        "file_regex": r'File "([^"]+\.py)"',
        "fix_hint": "Add '{1}' to requirements.txt and install it. If it's a local module, check the file exists.",
    },
    {
        "stack": "python",
        "severity": "fatal",
        "regex": r"AttributeError: '(.+)' object has no attribute '(.+)'",
        "message": "AttributeError: {1} has no attribute '{2}'",
        "file_regex": r'File "([^"]+\.py)"',
        "fix_hint": "'{1}' object does not have '{2}'. Check the correct attribute name or object type.",
    },
    {
        "stack": "python",
        "severity": "fatal",
        "regex": r"TypeError: (.+)\(\) (takes|missing) (.+)",
        "message": "Python TypeError: {1}() {2} {3}",
        "file_regex": r'File "([^"]+\.py)"',
        "fix_hint": "Function call signature mismatch in {file}. Check the number and type of arguments.",
    },
    {
        "stack": "python",
        "severity": "warning",
        "regex": r"SyntaxWarning: invalid escape sequence '(.+)'",
        "message": "Python SyntaxWarning: invalid escape sequence '{1}'",
        "file_regex": r'([^"]+\.py)',
        "fix_hint": "Use raw strings r'...' or double-escape '\\{1}' in {file}. This often happens when JS regex is embedded in Python strings.",
    },

    # ── Jinja2 / Flask templates ──────────────────────────────────────────────
    {
        "stack": "jinja2",
        "severity": "fatal",
        "regex": r"jinja2\.exceptions\.UndefinedError: '(.+)' is undefined",
        "message": "Jinja2 UndefinedError: '{1}' is not defined in template context",
        "file_regex": r'File "([^"]+\.html)"',
        "fix_hint": "'{1}' is used in the template but not passed from Flask. Either pass it: render_template('index.html', {1}=value) or remove it from the template. Never use {{ now() }} — hardcode the year instead.",
    },
    {
        "stack": "jinja2",
        "severity": "fatal",
        "regex": r"jinja2\.exceptions\.TemplateSyntaxError: (.+)",
        "message": "Jinja2 template syntax error: {1}",
        "file_regex": r'File "([^"]+\.html)"',
        "fix_hint": "Fix the Jinja2 syntax in {file}: {1}. Check for unclosed blocks, missing endif/endfor, or invalid expressions.",
    },
    {
        "stack": "jinja2",
        "severity": "fatal",
        "regex": r"TemplateNotFound: (.+)",
        "message": "Flask template not found: '{1}'",
        "file_regex": None,
        "fix_hint": "Flask cannot find template '{1}'. Make sure it exists at templates/{1} and the templates/ folder is in the task directory.",
    },

    # ── Flask routing ─────────────────────────────────────────────────────────
    {
        "stack": "flask",
        "severity": "fatal",
        "regex": r"werkzeug\.routing\.BuildError: Could not build url for endpoint '(.+)'",
        "message": "Flask URL build error: endpoint '{1}' not found",
        "file_regex": r'File "([^"]+\.py)"',
        "fix_hint": "url_for('{1}') is called but no route with that name exists. Add @app.route() with function name '{1}' or fix the url_for call.",
    },
    {
        "stack": "flask",
        "severity": "fatal",
        "regex": r"AssertionError: View function mapping is overwriting an existing endpoint function: (.+)",
        "message": "Flask duplicate route function: '{1}'",
        "file_regex": r'File "([^"]+\.py)"',
        "fix_hint": "Two Flask routes share the same function name '{1}'. Rename one of them.",
    },

    # ── SQLite / database ─────────────────────────────────────────────────────
    {
        "stack": "sqlite",
        "severity": "fatal",
        "regex": r"sqlite3\.OperationalError: (.+)",
        "message": "SQLite error: {1}",
        "file_regex": r'File "([^"]+\.py)"',
        "fix_hint": "SQLite error in {file}: {1}. Common causes: table doesn't exist (run CREATE TABLE IF NOT EXISTS), wrong column name, or syntax error in SQL query.",
    },
    {
        "stack": "sqlite",
        "severity": "fatal",
        "regex": r"sqlite3\.IntegrityError: (.+)",
        "message": "SQLite integrity error: {1}",
        "file_regex": r'File "([^"]+\.py)"',
        "fix_hint": "SQLite constraint violation: {1}. Check for UNIQUE constraint, NOT NULL constraint, or FOREIGN KEY constraint failures.",
    },

    # ── JavaScript / TypeScript ───────────────────────────────────────────────
    {
        "stack": "javascript",
        "severity": "fatal",
        "regex": r"\[pageerror\] (.+)",
        "message": "JS runtime error: {1}",
        "file_regex": r'([^"]+\.js)',
        "fix_hint": "JavaScript runtime error: {1}. Check for null references, undefined variables, or incorrect function calls in {file}.",
    },
    {
        "stack": "javascript",
        "severity": "fatal",
        "regex": r"Cannot read propert(?:y|ies) of (null|undefined)",
        "message": "JS null reference error: trying to read property of {1}",
        "file_regex": None,
        "fix_hint": "A DOM element or variable is null/undefined when accessed. Add null checks: const el = document.getElementById('x'); if (!el) return;",
    },
    {
        "stack": "javascript",
        "severity": "fatal",
        "regex": r"Identifier '(.+)' has already been declared",
        "message": "JS duplicate declaration: '{1}' declared twice",
        "file_regex": None,
        "fix_hint": "'{1}' is declared with const/let twice. Wrap all code in DOMContentLoaded to avoid top-level re-declaration, or rename one variable.",
    },
    {
        "stack": "javascript",
        "severity": "fatal",
        "regex": r"ReferenceError: (.+) is not defined",
        "message": "JS ReferenceError: '{1}' is not defined",
        "file_regex": None,
        "fix_hint": "'{1}' is used but not defined. If it's a function, define it before calling it. If it's a DOM element, wrap access in DOMContentLoaded.",
    },
    {
        "stack": "javascript",
        "severity": "warning",
        "regex": r"onclick event is empty",
        "message": "Empty onclick handlers on buttons",
        "file_regex": None,
        "fix_hint": "Buttons have onclick='' (empty). Remove inline onclick and use addEventListener in JS instead: document.querySelectorAll('.btn').forEach(btn => btn.addEventListener('click', handler))",
    },

    # ── React ─────────────────────────────────────────────────────────────────
    {
        "stack": "react",
        "severity": "fatal",
        "regex": r"Each child in a list should have a unique \"key\" prop",
        "message": "React missing key prop in list",
        "file_regex": r'([^"]+\.jsx?)',
        "fix_hint": "Add unique key prop to each list item: items.map((item, i) => <div key={item.id || i}>)",
    },
    {
        "stack": "react",
        "severity": "fatal",
        "regex": r"Too many re-renders",
        "message": "React infinite re-render loop",
        "file_regex": r'([^"]+\.jsx?)',
        "fix_hint": "A useState setter is being called during render. Move it inside useEffect or an event handler.",
    },
    {
        "stack": "react",
        "severity": "fatal",
        "regex": r"Cannot update a component \(`(.+)`\) while rendering a different component",
        "message": "React illegal state update during render: {1}",
        "file_regex": None,
        "fix_hint": "Don't call setState of parent component '{1}' during child render. Move the state update to useEffect.",
    },

    # ── TypeScript ────────────────────────────────────────────────────────────
    {
        "stack": "typescript",
        "severity": "fatal",
        "regex": r"TS(\d+): (.+)",
        "message": "TypeScript error TS{1}: {2}",
        "file_regex": r'([^"]+\.tsx?)',
        "fix_hint": "TypeScript compilation error in {file}: {2}. Fix the type mismatch or add proper type annotations.",
    },

    # ── Port / network ────────────────────────────────────────────────────────
    {
        "stack": "port",
        "severity": "fatal",
        "regex": r"OSError: \[Errno 98\] Address already in use",
        "message": "Port already in use",
        "file_regex": None,
        "fix_hint": "The port is already occupied by another process. Kill the old process or use a different port.",
    },
    {
        "stack": "port",
        "severity": "fatal",
        "regex": r"net::ERR_CONNECTION_REFUSED",
        "message": "App not reachable — connection refused",
        "file_regex": None,
        "fix_hint": "The app is not running or crashed before binding to the port. Check for Python errors that prevented startup.",
    },

    # ── Dependency / pip ──────────────────────────────────────────────────────
    {
        "stack": "import",
        "severity": "fatal",
        "regex": r"ERROR: Could not find a version that satisfies the requirement (.+)",
        "message": "pip: package not found: {1}",
        "file_regex": None,
        "fix_hint": "Package '{1}' does not exist on PyPI. Check the spelling or find the correct package name.",
    },
]

BASE_PATTERNS = PATTERNS   # snapshot of the base set for mode-keyed composition

def detect_errors(text: str, source: str = "unknown") -> list[DetectedError]:
    """
    Scan any text (Flask logs, browser console, pip output, etc.)
    and return a list of detected errors with fix hints.
    """
    errors = []
    seen   = set()

    for pattern in PATTERNS:
        regex = pattern["regex"]
        matches = re.finditer(regex, text, re.IGNORECASE | re.MULTILINE)

        for match in matches:
            groups = match.groups()
            raw    = match.group(0)

            if raw in seen:
                continue
            seen.add(raw)

            # Format message and fix_hint with captured groups
            def fmt(template: str) -> str:
                result = template
                for i, g in enumerate(groups, 1):
                    result = result.replace(f"{{{i}}}", g or "")
                return result

            # Try to extract file name
            file_found = None
            if pattern.get("file_regex"):
                fm = re.search(pattern["file_regex"], text)
                if fm:
                    import os
                    file_found = os.path.basename(fm.group(1))

            fix_hint = fmt(pattern["fix_hint"]).replace("{file}", file_found or "the file")

            errors.append(DetectedError(
                stack    = pattern["stack"],
                severity = pattern["severity"],
                message  = fmt(pattern["message"]),
                file     = file_found,
                line     = int(groups[1]) if len(groups) > 1 and groups[1] and groups[1].isdigit() else None,
                fix_hint = fix_hint,
                raw      = raw,
            ))

    return errors


def format_for_llm(errors: list[DetectedError]) -> str:
    """
    Format detected errors into a clear instruction for the LLM to fix.
    """
    if not errors:
        return ""

    fatal   = [e for e in errors if e.severity == "fatal"]
    warnings = [e for e in errors if e.severity == "warning"]

    lines = ["ERRORS DETECTED — fix all of these:\n"]

    if fatal:
        lines.append("FATAL ERRORS (must fix before app can run):")
        for e in fatal:
            loc = f" in {e.file}" if e.file else ""
            loc += f" line {e.line}" if e.line else ""
            lines.append(f"  [{e.stack.upper()}]{loc}: {e.message}")
            lines.append(f"    → FIX: {e.fix_hint}")
            lines.append("")

    if warnings:
        lines.append("WARNINGS (fix to improve quality):")
        for e in warnings:
            lines.append(f"  [{e.stack.upper()}]: {e.message}")
            lines.append(f"    → FIX: {e.fix_hint}")
            lines.append("")

    return "\n".join(lines)

# error_interceptor.py — add this function:

def route_error_to_fix(
    error_text: str,
    file_map: dict,   # {filename: code_string}
    llm
) -> list[dict]:
    """
    Agent that reads errors, locates the exact file+lines responsible,
    and returns surgical fix instructions per file.

    Returns:
        [
          {
            "filename": "static/js/main.js",
            "lines": [45, 46, 47],
            "error": "Cannot read properties of null",
            "current_code": "..those lines...",
            "fix_instruction": "Add null check before line 45: if (!el) return;"
          },
          ...
        ]
    """
    from langchain_core.messages import HumanMessage, SystemMessage

    # First run pattern detection to get structured errors
    detected = detect_errors(error_text)
    if not detected:
        return []

    # Build file context — include line numbers so LLM can pinpoint
    files_context = ""
    for filename, code in file_map.items():
        numbered = "\n".join(f"{i+1:4}: {l}" for i, l in enumerate(code.splitlines()))
        files_context += f"\n\n--- {filename} ---\n{numbered[:3000]}"

    errors_summary = "\n".join(
        f"[{e.stack.upper()}] {e.message} (file: {e.file or 'unknown'}, line: {e.line or 'unknown'})"
        for e in detected
    )

    prompt = f"""You are an error routing agent. Given these errors and the project files, 
identify EXACTLY which file and which line numbers caused each error.

ERRORS DETECTED:
{errors_summary}

RAW ERROR OUTPUT:
{error_text[:2000]}

PROJECT FILES (with line numbers):
{files_context}

For each error, respond with JSON:
{{
  "fixes": [
    {{
      "filename": "exact/file/path.py",
      "lines": [line_number],
      "error": "short error description",
      "fix_instruction": "specific instruction to fix just those lines"
    }}
  ]
}}

Rules:
- Only include files that actually have the error
- Be surgical — reference exact line numbers from the numbered code above
- fix_instruction must be specific enough for a developer to act on immediately
- If error is in a template caused by missing Flask variable, point to the Python route file
"""

    try:
        import json, re
        response = llm.invoke([
            SystemMessage(content="You are a precise error routing agent. Output only valid JSON."),
            HumanMessage(content=prompt)
        ])
        raw = re.search(r"\{.*\}", response.content, re.DOTALL)
        if raw:
            data = json.loads(raw.group())
            return data.get("fixes", [])
    except Exception as e:
        print(f"[error-router] {e}")

    # Fallback — return pattern-matched errors without line pinpointing
    return [
        {
            "filename": e.file or "",
            "lines": [e.line] if e.line else [],
            "error": e.message,
            "fix_instruction": e.fix_hint,
        }
        for e in detected
    ]