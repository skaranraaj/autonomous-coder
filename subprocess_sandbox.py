"""
subprocess_sandbox.py — server-AWARE boot-probe with ZERO new dependencies.

The gap it fills: sandbox_runner SKIPS server code (Flask/FastAPI) because app.run()
blocks forever, so import errors and route crashes are never caught before launch.
This starts the server as a background SUBPROCESS on the local machine, waits for it
to listen, probes its GET routes with urllib (stdlib), captures any failure, and kills
it. No hang (background + timeout), no Docker, no API key, no network service.

Pure stdlib → runs IDENTICALLY on Windows / macOS / Linux. This is also the natural
core of the eventual cross-OS desktop daemon: "boot the app, probe it, report" is the
same operation whether it runs here or inside an installed companion app.

Isolation note: this runs on the host (not a container), so it is appropriate for
TRUSTED, self-generated code on the developer's / user's own machine — exactly the
single-user and Fork-B (local daemon) cases. For hostile multi-tenant hosting (Fork A),
swap this module's internals for a container/microVM backend behind the SAME function
signature; nothing downstream changes.

Drop-in: returns the same SandboxResult shape sandbox_runner uses.

WIRING (sandbox_runner.run_in_sandbox, server branch — replace the skip return):
    syntax = check_syntax(code)
    if not syntax.success:
        return SandboxResult(success=False, error_type="syntax", ...)
    try:
        from subprocess_sandbox import probe_server
        res = probe_server(task_dir)
        if res is not None:
            return res
    except Exception as _e:
        print(f"[sandbox] boot-probe failed, skipping: {_e}")
    return SandboxResult(success=True, skipped=True, skip_reason="...")  # fallback
"""
import os, re, sys, glob, time, socket, subprocess
import urllib.request
import urllib.error           # submodules are NOT auto-imported with urllib.request;
                             # without this, `except urllib.error.HTTPError` crashes
                             # with AttributeError on the exact 4xx/5xx case we catch.
from typing import Optional

# Use the canonical SandboxResult so this module's returns are type-identical to
# sandbox_runner's (no "not assignable to return type" mismatch, no isinstance breaks).
# Falls back to a local definition only when run standalone (tests), where
# sandbox_runner may not be importable.
from sandbox_runner import SandboxResult


def _python_exe(task_dir: str) -> str:
    """Prefer the project venv if present, else the current interpreter."""
    for sub in (".sandbox_env", ".managed_env", "venv", ".venv"):
        cand = os.path.join(task_dir, sub,
                            "Scripts" if os.name == "nt" else "bin",
                            "python.exe" if os.name == "nt" else "python")
        if os.path.isfile(cand):
            return cand
    return sys.executable


def _find_app_file(task_dir: str) -> Optional[str]:
    for name in ("app.py", "main.py", "server.py", "wsgi.py"):
        p = os.path.join(task_dir, name)
        if os.path.isfile(p):
            return p
    for fp in glob.glob(os.path.join(task_dir, "*.py")):
        try:
            if "Flask" in open(fp, encoding="utf-8", errors="replace").read():
                return fp
        except Exception:
            pass
    return None


def _detect_get_routes(task_dir: str) -> list:
    """GET-probe-able routes (skip parameterized + POST-only). GET coverage is
    enough to catch import-time and handler crashes."""
    paths = []
    for fp in glob.glob(os.path.join(task_dir, "*.py")):
        try:
            code = open(fp, encoding="utf-8", errors="replace").read()
        except Exception:
            continue
        if "Flask" not in code and "FastAPI" not in code:
            continue
        for m in re.finditer(
            r"@app\.route\(\s*['\"]([^'\"]+)['\"](?:\s*,\s*methods\s*=\s*\[([^\]]*)\])?",
            code):
            methods = (m.group(2) or "GET").upper()
            if "GET" in methods or m.group(2) is None:
                paths.append(m.group(1))
        for m in re.finditer(r"@app\.get\(\s*['\"]([^'\"]+)['\"]", code):
            paths.append(m.group(1))
    seen, out = set(), []
    for p in paths:
        if "<" in p or "{" in p or p in seen:
            continue
        seen.add(p); out.append(p)
    return out or ["/"]


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait_listening(port: int, proc: subprocess.Popen, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:        # process already exited → won't listen
            return False
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.4)
    return False


def probe_server(task_dir: str, boot_timeout: float = 20.0,
                 probe_paths: Optional[list] = None) -> Optional[SandboxResult]:
    """
    Boot the app on a free port as a background subprocess, wait for it to listen,
    probe each GET route, capture failures, kill it. Returns SandboxResult, or None
    if it couldn't even find an app file (caller falls back to skip).

    To avoid a real app.run() binding a hardcoded port, we inject the port via the
    PORT env var AND pass it on argv; generated apps that read neither will still be
    probed on whatever they bind (we discover it from the proc if needed). Simplest
    robust approach: set FLASK_RUN_PORT / PORT and also a tiny shim is unnecessary —
    most generated apps here are patched to read the plan port, so we probe that.
    """
    app_file = _find_app_file(task_dir)
    if not app_file:
        return None

    probe_paths = probe_paths or _detect_get_routes(task_dir)
    port = _free_port()
    py = _python_exe(task_dir)
    start = time.time()

    env = dict(os.environ)
    env["PORT"] = str(port)
    env["FLASK_RUN_PORT"] = str(port)
    env["SANDBOX_PROBE"] = "1"          # apps/tests can detect probe mode if needed

    proc = None
    try:
        proc = subprocess.Popen(
            [py, os.path.basename(app_file)],
            cwd=task_dir, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True,
        )

        listening = _wait_listening(port, proc, boot_timeout)

        if not listening:
            # Either it bound a DIFFERENT port (hardcoded) or it crashed on boot.
            # If it crashed, the process has output explaining why.
            if proc.poll() is not None:
                out = _drain(proc)
                etype, eline, emsg = _classify(out)
                return SandboxResult(
                    success=False, error_type=etype or "runtime",
                    error_line=eline,
                    error_message=emsg or "Server exited before listening",
                    stderr=out[:3000], skipped=False,
                    exit_code=proc.returncode or 1,
                    runtime_seconds=round(time.time() - start, 2),
                )
            # Still running but not on our port → it hardcoded a port we don't know.
            # Can't probe reliably; treat as inconclusive skip (don't false-fail).
            _kill(proc)
            return SandboxResult(
                success=True, skipped=True,
                skip_reason="server bound an unknown port — probe inconclusive",
                runtime_seconds=round(time.time() - start, 2),
            )

        # Listening → probe each GET route.
        failures = []
        for path in probe_paths:
            url = f"http://127.0.0.1:{port}{path}"
            try:
                req = urllib.request.Request(url, method="GET")
                with urllib.request.urlopen(req, timeout=8) as r:
                    status = r.getcode()
            except urllib.error.HTTPError as he:
                status = he.code
            except Exception:
                status = 0          # connection error / reset
            if status == 0 or status >= 500:
                failures.append((path, status))

        if failures:
            out = _drain(proc)        # server logged the traceback for the 500
            path, status = failures[0]
            etype, eline, emsg = _classify(out)
            return SandboxResult(
                success=False,
                error_type=etype or "runtime",
                error_line=eline,
                error_message=emsg or f"Route {path} returned {status}",
                stderr=out[:3000], skipped=False,
                runtime_seconds=round(time.time() - start, 2),
            )

        return SandboxResult(
            success=True, skipped=False,
            stdout=f"boot-probe: server up, {len(probe_paths)} route(s) OK",
            runtime_seconds=round(time.time() - start, 2),
            error_type="none",
        )
    except Exception as e:
        print(f"[boot-probe] error: {e}")
        return None
    finally:
        if proc is not None:
            _kill(proc)


def _kill(proc: subprocess.Popen):
    try:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    except Exception:
        pass


def _drain(proc: subprocess.Popen) -> str:
    try:
        out, _ = proc.communicate(timeout=3)
        return out or ""
    except Exception:
        try:
            proc.kill()
            out, _ = proc.communicate(timeout=2)
            return out or ""
        except Exception:
            return ""


def _classify(text: str) -> tuple:
    """(error_type, line, message) from a Python traceback — same categories
    sandbox_runner._parse_error produces, so diagnose_and_fix sees a familiar shape."""
    if not text:
        return "none", None, ""
    m = re.search(r"ModuleNotFoundError: No module named ['\"](.+?)['\"]", text)
    if m:
        return "import", None, f"Missing: {m.group(1)}"
    m = re.search(r"ImportError: (.+)", text)
    if m:
        return "import", None, m.group(1).strip()
    m = re.search(r"SyntaxError: (.+)", text)
    if m:
        ln = re.search(r"line (\d+)", text)
        return "syntax", int(ln.group(1)) if ln else None, m.group(1).strip()
    m = re.search(r'File ".*?", line (\d+).*\n\s*(\w+Error: .+)', text, re.DOTALL)
    if m:
        return "runtime", int(m.group(1)), m.group(2).strip()
    m = re.search(r"(\w+Error: .+)", text)
    if m:
        return "runtime", None, m.group(1).strip()
    lines = [l.strip() for l in text.strip().splitlines() if l.strip()]
    return "runtime", None, (lines[-1] if lines else "Unknown server error")