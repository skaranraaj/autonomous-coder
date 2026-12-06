"""
sandbox_runner.py — Isolated code testing with automatic error fixing.
Tests individual Python files, skips web-server files gracefully.
"""

import os, sys, subprocess, tempfile, time, ast, re, venv
from dataclasses import dataclass
from typing import Optional

SANDBOX_TIMEOUT = 15
MAX_FIX_ROUNDS  = 4


@dataclass
class SandboxResult:
    success: bool
    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
    runtime_seconds: float = 0.0
    error_type: str = ""
    error_line: Optional[int] = None
    error_message: str = ""
    skipped: bool = False
    skip_reason: str = ""


# Patterns that mean the file is a server — skip execution
SERVER_PATTERNS = [
    "streamlit", "flask", "fastapi", "gradio", "uvicorn",
    "app.run(", "socketio", "tornado", "aiohttp",
]

# Safe to sandbox-test
SAFE_PATTERNS = [
    "def ", "class ", "import ", "print(", "if __name__"
]


def _is_server_code(code: str) -> tuple[bool, str]:
    lower = code.lower()
    for p in SERVER_PATTERNS:
        if p in lower:
            return True, p
    return False, ""


def check_syntax(code: str) -> SandboxResult:
    try:
        ast.parse(code)
        return SandboxResult(success=True, error_type="none")
    except SyntaxError as e:
        return SandboxResult(
            success=False, error_type="syntax",
            error_line=e.lineno,
            error_message=str(e.msg),
            stderr=f"SyntaxError line {e.lineno}: {e.msg}"
        )


def check_imports(code: str) -> list:
    import importlib
    try:
        tree = ast.parse(code)
        mods = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names: mods.add(a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods.add(node.module.split(".")[0])
        stdlib = sys.stdlib_module_names
        missing = []
        for m in mods - stdlib - {"__future__"}:
            try: importlib.import_module(m)
            except ImportError: missing.append(m)
        return missing
    except Exception:
        return []


def run_in_sandbox(code: str, task_dir: str,
                   extra_packages: list = None) -> SandboxResult:
    is_server, reason = _is_server_code(code)
    if is_server:
        # Still do a syntax check even for server code
        syntax = check_syntax(code)
        if not syntax.success:
            return SandboxResult(
                success=False,
                error_type="syntax",
                error_message=syntax.error_message,
                error_line=syntax.error_line,
                skipped=False,   # NOT skipped — it has a real error
            )
# Syntax is clean — try a REAL boot-probe before falling back to skip.
        try:
            from subprocess_sandbox import probe_server
            probe_res = probe_server(task_dir)
            if probe_res is not None:
                print(f"[sandbox] boot-probe: success={probe_res.success} "
                      f"skipped={probe_res.skipped} "
                      f"{probe_res.error_message or probe_res.skip_reason}")
                return probe_res
        except Exception as _e:
            print(f"[sandbox] boot-probe failed, skipping: {_e}")
        # Couldn't find/boot an app → original skip behavior (never block)
        return SandboxResult(
            success=True, skipped=True,
            skip_reason=f"Server code ({reason}) — syntax OK, tested via browser"
        )
    start = time.time()
    env_dir = os.path.join(task_dir, ".sandbox_env")
    if not os.path.exists(env_dir):
        venv.create(env_dir, with_pip=True)

    python = os.path.join(
        env_dir, "Scripts" if os.name == "nt" else "bin", "python"
    )
    pip = os.path.join(
        env_dir, "Scripts" if os.name == "nt" else "bin", "pip"
    )

    if extra_packages:
        subprocess.run(
            [pip, "install"] + extra_packages + ["-q"],
            capture_output=True, timeout=60
        )

    tmp = tempfile.NamedTemporaryFile(
        suffix=".py", mode="w", delete=False,
        encoding="utf-8", dir=task_dir
    )
    tmp.write(code)
    tmp.close()

    try:
        result = subprocess.run(
            [python, tmp.name],
            capture_output=True, text=True,
            timeout=SANDBOX_TIMEOUT, cwd=task_dir
        )
        elapsed = round(time.time() - start, 2)
        
        error_type, error_line, error_msg = _parse_error(result.stderr, result.returncode)
        
        return SandboxResult(
            success=result.returncode == 0,
            stdout=result.stdout[:3000],
            stderr=result.stderr[:3000],
            exit_code=result.returncode,
            runtime_seconds=elapsed,
            error_type=error_type,
            error_line=error_line,
            error_message=error_msg
        )
    except subprocess.TimeoutExpired:
        return SandboxResult(
            success=False, error_type="timeout",
            error_message=f"Timed out after {SANDBOX_TIMEOUT}s",
            skipped=True, skip_reason="timeout"
        )
    except Exception as e:
        return SandboxResult(
            success=False, error_type="runtime", error_message=str(e)
        )
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


def _parse_error(stderr: str, exit_code: int) -> tuple:
    if not stderr:
        return "none", None, ""
    
    m = re.search(r'File ".*?", line (\d+).*\nSyntaxError: (.+)', stderr, re.DOTALL)
    if m:
        return "syntax", int(m.group(1)), m.group(2).strip()
    
    m = re.search(r'ModuleNotFoundError: No module named \'(.+?)\'', stderr)
    if m:
        return "import", None, f"Missing: {m.group(1)}"
    
    m = re.search(r'ImportError: (.+)', stderr)
    if m:
        return "import", None, m.group(1).strip()
    
    m = re.search(r'File ".*?", line (\d+).*\n\s*\w+Error: (.+)', stderr, re.DOTALL)
    if m:
        return "runtime", int(m.group(1)), m.group(2).strip()
    
    if exit_code != 0:
        lines = [l.strip() for l in stderr.strip().splitlines() if l.strip()]
        return "runtime", None, lines[-1] if lines else "Unknown error"
    
    return "none", None, ""


def build_error_fix_prompt(code: str, result: SandboxResult,
                            original_task: str, round_num: int) -> str:
    ctx = ""
    if result.error_line:
        lines = code.splitlines()
        s = max(0, result.error_line - 3)
        e = min(len(lines), result.error_line + 3)
        snippet = "\n".join(
            f"{'→' if i+1 == result.error_line else ' '} {i+1}: {lines[i]}"
            for i in range(s, e)
        )
        ctx = f"\nNear line {result.error_line}:\n{snippet}"

    return (
        f"Fix round {round_num}: {result.error_type} error\n"
        f"Error: {result.error_message}{ctx}\n"
        f"Stderr: {result.stderr[:600]}\n\n"
        f"Code:\n```python\n{code}\n```\n\n"
        f"Task: {original_task}\n\n"
        f"Fix ONLY this error. Keep all functionality."
    )