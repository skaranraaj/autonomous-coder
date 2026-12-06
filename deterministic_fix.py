"""
deterministic_fix.py — Tier 0 of the fix pipeline.

Runs BEFORE diagnose_and_fix. Mechanical errors (unused imports, formatting,
import order, simple lint) are fixed by Rust-powered linters at ZERO LLM tokens,
in milliseconds. Only the residue — real logic the linter can't resolve — falls
through to the diagnostician's LLM tiers.

This is the rate-limit reliever: the dominant token drain is trivial errors going
through author rounds. Lint-first, LLM-last (the Aider pattern).

CONTRACT WITH THE CALLER:
  • Run AFTER clean_code_text — a linter cannot parse a '+'-corrupted file.
  • Returns DeterministicResult(changed, resolved, residual_errors, tool).
      - changed: file was rewritten on disk by the fixer
      - resolved: the file is now clean per the linter (no remaining diagnostics)
      - residual_errors: human-readable strings for whatever is left → feed these
        to diagnose_and_fix instead of the raw error, OR skip the LLM entirely if
        resolved is True and there was a prior error.
  • NEVER raises on tool-missing or tool-failure — degrades to a no-op so the
    pipeline is never blocked by absent tooling. SAFE fixes only (never
    --unsafe-fixes in the autonomous path).
"""
import os, json, shutil, subprocess
from dataclasses import dataclass, field


@dataclass
class DeterministicResult:
    changed: bool = False           # fixer rewrote the file
    resolved: bool = True           # no diagnostics remain
    residual_errors: list = field(default_factory=list)
    tool: str = ""                  # "ruff" | "biome" | "" (skipped)

    @property
    def needs_llm(self) -> bool:
        """True if there are errors the deterministic layer could not fix."""
        return not self.resolved and bool(self.residual_errors)


_PY_EXT  = (".py",)
_JS_EXT  = (".jsx", ".tsx", ".js", ".ts")


def _run(cmd, cwd=None, stdin=None, timeout=60):
    try:
        return subprocess.run(cmd, cwd=cwd, input=stdin, capture_output=True,
                              text=True, timeout=timeout)
    except Exception as e:
        print(f"[tier0] tool run failed ({cmd[0]}): {e}")
        return None


# ── Python: Ruff ────────────────────────────────────────────────────────────

def _ruff_bin():
    return shutil.which("ruff")


def _fix_python(path: str) -> DeterministicResult:
    ruff = _ruff_bin()
    if not ruff:
        return DeterministicResult(tool="")          # no-op, never block

    # 0. SYNTAX GATE (ast, built-in): if the file doesn't parse, Ruff's --fix and
    #    --format silently no-op and `check` can return empty → a broken file
    #    would wrongly look "resolved". Catch it here and escalate to the LLM.
    import ast as _ast
    before = _read(path)
    try:
        _ast.parse(before)
    except SyntaxError as e:
        return DeterministicResult(
            changed=False, resolved=False, tool="ruff",
            residual_errors=[f"SyntaxError: {e.msg} (line {e.lineno}) "
                             f"in {os.path.basename(path)}"],
        )

    # 1. Auto-fix SAFE lint issues (unused imports, etc.) + organize imports.
    _run([ruff, "check", "--fix", "--quiet", path])
    # 2. Format.
    _run([ruff, "format", "--quiet", path])
    after = _read(path)
    changed = (before != after)

    # 3. What remains? ruff check in JSON → residual diagnostics.
    res = _run([ruff, "check", "--output-format", "json", path])
    residual = []
    resolved = True
    if res and res.stdout.strip():
        try:
            diags = json.loads(res.stdout)
            for d in diags:
                code = d.get("code", "") or ""
                # Only ESCALATE app-breaking classes to the LLM. Style/nitpick
                # codes (unused local, line length, etc.) are NOT worth an LLM
                # call — report them as info but don't set needs_llm.
                breaking = _is_breaking_py(code)
                loc = d.get("location") or {}
                msg = (f"{code}: {d.get('message','')} "
                       f"(line {loc.get('row','?')}) in {os.path.basename(path)}")
                if breaking:
                    residual.append(msg)
            resolved = len(residual) == 0
        except Exception:
            # Non-JSON output usually means a SYNTAX error ruff couldn't parse.
            txt = (res.stdout or res.stderr or "").strip()
            if txt:
                residual.append(f"ruff could not parse {os.path.basename(path)}: {txt[:200]}")
                resolved = False
    return DeterministicResult(changed=changed, resolved=resolved,
                               residual_errors=residual, tool="ruff")


# Ruff codes that actually BREAK the app at runtime/import — these are worth an
# LLM call if Ruff can't auto-fix them. Everything else (style, unused locals,
# complexity, naming) is a nitpick the diagnostician should NOT spend tokens on.
_PY_BREAKING_PREFIXES = ("F821",  # undefined name
                         "F822",  # undefined name in __all__
                         "F811",  # redefinition of unused name
                         "F706",  # return outside function
                         "F704",  # yield outside function
                         "E999",  # syntax error
                         "F823",  # local var referenced before assignment
                         )

def _is_breaking_py(code: str) -> bool:
    return any(code.startswith(p) for p in _PY_BREAKING_PREFIXES)


# ── Frontend: Biome ─────────────────────────────────────────────────────────

def _biome_cmd(task_dir: str):
    """Prefer a project-local biome (installed with the scaffold); fall back to
    npx. Returns a command list prefix or None."""
    local = os.path.join(task_dir, "node_modules", ".bin",
                         "biome.cmd" if os.name == "nt" else "biome")
    if os.path.isfile(local):
        return [local]
    npx = shutil.which("npx")
    if npx:
        return [npx, "--yes", "@biomejs/biome"]
    return None


def _fix_frontend(path: str, task_dir: str) -> DeterministicResult:
    cmd = _biome_cmd(task_dir)
    if not cmd:
        return DeterministicResult(tool="")          # no-op, never block

    before = _read(path)
    # check --write applies safe fixes + formatting in one pass.
    _run(cmd + ["check", "--write", path], cwd=task_dir)
    after = _read(path)
    changed = (before != after)

    # Residual diagnostics as JSON (reporter=json).
    res = _run(cmd + ["check", "--reporter=json", path], cwd=task_dir)
    residual, resolved = [], True
    if res and res.stdout.strip():
        try:
            data = json.loads(res.stdout)
            for d in data.get("diagnostics", []):
                if d.get("severity") in ("error", "warning"):
                    loc = d.get("location", {})
                    span = loc.get("span") or [None]
                    residual.append(
                        f"{d.get('category','')}: {d.get('description','')} "
                        f"in {os.path.basename(path)}"
                    )
            resolved = len(residual) == 0
        except Exception:
            # Biome returns non-zero with text on parse errors.
            if res.returncode not in (0, None):
                txt = (res.stdout or res.stderr or "").strip()
                if txt:
                    residual.append(f"biome issue in {os.path.basename(path)}: {txt[:200]}")
                    resolved = False
    return DeterministicResult(changed=changed, resolved=resolved,
                               residual_errors=residual, tool="biome")


# ── Public entrypoint ───────────────────────────────────────────────────────

def deterministic_fix(path: str, task_dir: str = "") -> DeterministicResult:
    """
    Tier-0 fix for a single file. Dispatches by extension. Safe to call on every
    file before diagnose_and_fix. task_dir is needed for the frontend (Biome runs
    in the project so it can resolve node_modules / config).
    """
    if not os.path.isfile(path):
        return DeterministicResult(tool="")
    ext = os.path.splitext(path)[1].lower()
    if ext in _PY_EXT:
        return _fix_python(path)
    if ext in _JS_EXT:
        return _fix_frontend(path, task_dir or os.path.dirname(path))
    return DeterministicResult(tool="")              # unsupported type → no-op


def _read(path: str) -> str:
    try:
        return open(path, encoding="utf-8", errors="replace").read()
    except Exception:
        return ""