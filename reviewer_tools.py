# reviewer_tools.py — replace entirely

import subprocess, sys, tempfile, os, json
from langchain_core.tools import tool
from schemas import ToolResult

TIMEOUT = 10

# ── Shared helper ──────────────────────────────────────────────────────────────

def _read_code(filepath: str) -> tuple[str | None, str | None]:
    """Read code from a temp file written by the graph. Returns (code, error)."""
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return f.read(), None
    except Exception as e:
        return None, str(e)


# ── 1. Lint ────────────────────────────────────────────────────────────────────

@tool
def lint_code(filepath: str) -> str:
    """Run ruff linter on a Python file at the given path.
    Always call this with the filepath returned by the graph, not raw code."""
    code, err = _read_code(filepath)
    if err:
        return ToolResult(success=False, error=err).model_dump_json()
    try:
        result = subprocess.run(
            [sys.executable, "-m", "ruff", "check",
             "--output-format=json", filepath],
            capture_output=True, text=True, timeout=TIMEOUT
        )
        if result.returncode >= 2:
            return _syntax_check_fallback(filepath)

        violations = json.loads(result.stdout) if result.stdout.strip() else []
        if not violations:
            return ToolResult(success=True, data="No lint violations found.").model_dump_json()

        lines = [
            f"Line {v['location']['row']}: [{v['code']}] {v['message']}"
            for v in violations
        ]
        return ToolResult(success=True, data="\n".join(lines)).model_dump_json()
    except Exception as e:
        return _syntax_check_fallback(filepath)


def _syntax_check_fallback(filepath: str) -> str:
    import py_compile
    try:
        py_compile.compile(filepath, doraise=True)
        return ToolResult(
            success=True,
            data="ruff unavailable — syntax check only: no syntax errors found."
        ).model_dump_json()
    except py_compile.PyCompileError as e:
        return ToolResult(success=True, data=f"Syntax error: {e}").model_dump_json()


# ── 2. Run safely ──────────────────────────────────────────────────────────────

@tool
def run_code_safely(filepath: str) -> str:
    """Execute a Python file in a sandboxed subprocess with a timeout.
    Use this to catch runtime errors. Pass the filepath, not raw code."""
    code, err = _read_code(filepath)
    if err:
        return ToolResult(success=False, error=err).model_dump_json()

    blocked_patterns = {
        "open(":     "file I/O — sandbox limitation, NOT a code bug",
        "requests.": "network calls — sandbox limitation, NOT a code bug",
        "urllib":    "network calls — sandbox limitation, NOT a code bug",
        "socket.":   "socket calls — sandbox limitation, NOT a code bug",
        "os.remove": "filesystem mutation — blocked for safety",
        "shutil.":   "filesystem mutation — blocked for safety",
        "subprocess":"subprocess calls — blocked for safety",
    }
    for pattern, reason in blocked_patterns.items():
        if pattern in code:
            return ToolResult(
                success=True,
                data=f"SANDBOX_SKIP: '{pattern}' detected ({reason}). "
                     f"Do NOT flag this as a code issue."
            ).model_dump_json()

    try:
        result = subprocess.run(
            [sys.executable, filepath],
            capture_output=True, text=True, timeout=TIMEOUT
        )
        if result.returncode == 0:
            return ToolResult(
                success=True,
                data=result.stdout[:1000] or "(no output)"
            ).model_dump_json()
        else:
            return ToolResult(
                success=False,
                error=result.stderr[:1000]
            ).model_dump_json()
    except subprocess.TimeoutExpired:
        return ToolResult(
            success=False,
            error=f"Timed out after {TIMEOUT}s"
        ).model_dump_json()
    except Exception as e:
        return ToolResult(success=False, error=str(e)).model_dump_json()


# ── 3. Check imports ───────────────────────────────────────────────────────────

@tool
def check_imports(filepath: str) -> str:
    """Check which imports in a Python file are installed or missing.
    Pass the filepath, not raw code."""
    code, err = _read_code(filepath)
    if err:
        return ToolResult(success=False, error=err).model_dump_json()
    try:
        import ast, importlib
        tree = ast.parse(code)
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    modules.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    modules.add(node.module.split(".")[0])

        stdlib = sys.stdlib_module_names
        third_party = modules - stdlib - {"__future__"}

        missing, available = [], []
        for mod in sorted(third_party):
            try:
                importlib.import_module(mod)
                available.append(mod)
            except ImportError:
                missing.append(mod)

        parts = []
        if available:
            parts.append(f"Available: {', '.join(available)}")
        if missing:
            parts.append(f"MISSING (needs pip install): {', '.join(missing)}")
        if not third_party:
            parts.append("stdlib only — no third-party packages needed.")

        return ToolResult(success=True, data="\n".join(parts)).model_dump_json()
    except Exception as e:
        return ToolResult(success=False, error=str(e)).model_dump_json()


# ── 4. Complexity ──────────────────────────────────────────────────────────────

@tool
def analyze_complexity(filepath: str) -> str:
    """Analyze cyclomatic complexity of functions in a Python file.
    Pass the filepath, not raw code."""
    code, err = _read_code(filepath)
    if err:
        return ToolResult(success=False, error=err).model_dump_json()
    try:
        from radon.complexity import cc_visit, cc_rank
        from radon.metrics import mi_visit

        blocks = cc_visit(code)
        mi_score = mi_visit(code, multi=True)

        if not blocks:
            return ToolResult(
                success=True, data="No functions found."
            ).model_dump_json()

        lines = []
        for block in sorted(blocks, key=lambda b: b.complexity, reverse=True):
            rank = cc_rank(block.complexity)
            flag = " ⚠️ REFACTOR" if block.complexity > 10 else ""
            lines.append(
                f"{block.name}() — complexity: {block.complexity} (grade {rank}){flag}"
            )
        lines.append(
            f"\nMaintainability index: {mi_score:.1f}/100"
            f"{' ⚠️ LOW' if mi_score < 20 else ''}"
        )
        return ToolResult(success=True, data="\n".join(lines)).model_dump_json()
    except Exception as e:
        return ToolResult(success=False, error=str(e)).model_dump_json()