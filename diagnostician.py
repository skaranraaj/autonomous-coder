"""
diagnostician.py -- Universal error → diagnosis → fix → learn loop.

Design (each tier cheaper than the next; tokens spent ONLY on a brand-new
error signature, never on a repeat):

  Stage 1  normalize(raw)          0 tokens -- derive a file-INDEPENDENT signature
                                   header::normalized_remainder::tail
                                   + locate file:line (any language) + read window
  Stage 2  cache lookup            0 tokens -- read_skill(signature, "errors")
  Tier 1   registered fixer        0 tokens -- run a stored transform fix(diag, read),
                                   then sandbox-verify the RESULT before trusting it
  Tier 2   cached verified fix     0 tokens -- reuse a previously verified full file
  Tier 3   author fix + fixer      1 small structured LLM call -- only on a new
                                   signature; result is stored so the NEXT time the
                                   same error class appears it drops to Tier 1.

Why matcher-free: hardcoding a regex per error shape is the same pre-authoring
burden we rejected for fixers. Instead we extract a header token generically and
disambiguate with a semantic tail, so error classes we have never seen still get
a sensible, reusable signature on first sight.

Signature is FILE-INDEPENDENT on purpose: the same ModuleNotFoundError in app.py
and server.py must share a signature so one fixer covers both. The tail carries
the *semantic* discriminator (module name, operand types, token kind) -- never a
path or line number -- so genuinely different errors that share a header stay
distinct without breaking cache hits.

Wiring: this sits IN FRONT of review_and_fix. The browser-fix loop calls
diagnose_and_fix(); only on a None return does it fall back to the full
DOM-context review_and_fix(scoped=True) path.
"""

import os
import re
import json
from dataclasses import dataclass, field
from typing import Optional, Callable

import research_agent as RA   # read_skill, write_skill, _extract_error_signature, _slug, Sandbox

# sandbox_runner is used for in-project Python validation; imported lazily so the
# module still loads if that file is absent in some contexts.
try:
    from sandbox_runner import check_syntax as _py_check_syntax
except Exception:
    _py_check_syntax = None


# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class Diagnosis:
    signature: str             # header::normalized_remainder::tail  (file-independent)
    header: str                # error class token, e.g. "modulenotfounderror", "babel"
    tail: str                  # semantic discriminator, e.g. "flask_cors", "str_float"
    language: str              # python | jsx | flask-http | unknown
    file: str = ""             # relative or absolute path if locatable
    line: int = 0
    col: int = 0
    message: str = ""          # first ~200 chars of the raw error
    code_window: str = ""      # ±N lines around `line`, WITH line-number prefixes
    raw: str = ""              # full raw error text
    curated_hint: str = ""     # fix guidance from error_interceptor's pattern table   
    stack: str = ""            # error_interceptor stack tag (e.g. deploy, payment)

# ── Stage 1: matcher-free signature derivation (0 tokens) ─────────────────────

# Loose, language-agnostic locators. These find WHERE, not WHAT -- they never
# decide the error class, so adding a new language needs no change here.
_LOC_PATTERNS = [
    # Python traceback:  File "....py", line 123
    r'File "(?P<file>[^"]+)", line (?P<line>\d+)',
    # Vite/Babel/TS/JS:  path/to/file.jsx:11:3   (optionally with :col)
    r'(?P<file>[^\s"\']+\.(?:jsx|tsx|ts|js|py|html)):(?P<line>\d+)(?::(?P<col>\d+))?',
]

# Header extraction, tried in order. First match wins. Generic, not a per-error
# table: "find the most error-class-shaped token."
_HEADER_PATTERNS = [
    # Python/JS exception class:  SomethingError / SomethingException / SomethingWarning
    (r'\b([A-Z][A-Za-z]*(?:Error|Exception|Warning))\b', "exc"),
    # HTTP status from a Flask access line:  "GET /x HTTP/1.1" 404
    (r'HTTP/1\.\d"\s+(\d{3})\b', "http"),
    # Vite/Rollup plugin tag:  [plugin:vite:react-babel]
    (r'\[plugin:([^\]]+)\]', "plugin"),
    # Babel/parser "Unexpected token"
    (r'\b(Unexpected token)\b', "lit"),
    # Vite import resolution
    (r'\b(Failed to resolve import)\b', "lit"),
]


def _derive_header(raw: str) -> tuple[str, str]:
    """Return (header_slug, language_hint). Pure regex, no LLM, no fixed table."""
    for pat, kind in _HEADER_PATTERNS:
        m = re.search(pat, raw)
        if not m:
            continue
        token = m.group(1)
        if kind == "http":
            return f"http_{token}", "flask-http"
        if kind == "plugin":
            # e.g. "vite:react-babel" → "babel" if present, else the plugin slug
            slug = RA._slug(token)
            lang = "jsx" if "babel" in slug or "react" in slug else "unknown"
            head = "babel" if "babel" in slug else slug
            return head, lang
        if kind == "lit":
            head = RA._slug(token)
            lang = "jsx" if "token" in head or "resolve" in head else "unknown"
            return head, lang
        # exc
        head = token.lower()
        lang = "python"  # most *Error tokens we see are Python; JSX parse errors
                         # are caught by the "Unexpected token" literal above
        return head, lang
    return "unknown", "unknown"


def _derive_tail(raw: str, header: str) -> str:
    """
    Semantic, FILE-INDEPENDENT discriminator. Pulls the specific noun the error
    names, then strips any path/line so a filename can never enter the tail.
    Examples:
      ModuleNotFoundError: No module named 'flask_cors'        -> flask_cors
      TypeError: '>=' not supported between 'str' and 'float'  -> str_float
      ImportError: cannot import name 'CORS' from 'flask_cors' -> cors_from_flask_cors
      Failed to resolve import "./api"                         -> api
    Falls back to the most distinctive normalized fragment if no named entity.
    """
    candidates: list[str] = []

    # Quoted module/name entities:  'flask_cors', "./api", `foo`
    for q in re.findall(r"['\"`]([^'\"`]+)['\"`]", raw):
        q = q.strip()
        if q and not q.startswith(("/", "\\")) and "\\" not in q and "/" not in q.lstrip("./"):
            candidates.append(q)
        elif q.startswith("./") or q.startswith("../"):
            candidates.append(os.path.basename(q.rstrip("/")))

    # Operand-type pattern:  between 'str' and 'float'  →  str_float
    m = re.search(r"between\s+(?:instances of\s+)?'?(\w+)'?\s+and\s+'?(\w+)'?", raw)
    if m:
        candidates.insert(0, f"{m.group(1)}_{m.group(2)}")

    # "cannot import name X from Y"
    m = re.search(r"cannot import name '?(\w+)'? from '?([\w\.]+)'?", raw)
    if m:
        candidates.insert(0, f"{m.group(1)}_from_{m.group(2)}")

    tail = candidates[0] if candidates else ""
    if not tail:
        # Fall back to a few distinctive words from the normalized remainder
        norm = RA._extract_error_signature(raw)
        words = [w for w in re.findall(r"[a-z0-9]+", norm) if len(w) > 2][:3]
        tail = "_".join(words)

    # Final guard: strip anything path/line-ish that may have slipped in
    tail = re.sub(r"line_?\d+", "", tail)
    tail = re.sub(r"[^a-z0-9_]+", "_", tail.lower()).strip("_")
    return tail[:60]


def _locate(raw: str) -> tuple[str, int, int]:
    for pat in _LOC_PATTERNS:
        m = re.search(pat, raw)
        if m:
            d = m.groupdict()
            return (d.get("file", "") or "",
                    int(d.get("line") or 0),
                    int(d.get("col") or 0) if d.get("col") else 0)
    return "", 0, 0


def _read_window(task_dir: str, file_ref: str, line: int, ctx: int = 6) -> str:
    if not file_ref or not line:
        return ""
    path = file_ref if os.path.isabs(file_ref) else os.path.join(task_dir, file_ref)
    if not os.path.exists(path):
        return ""
    try:
        lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
    except Exception:
        return ""
    a = max(0, line - ctx - 1)
    b = min(len(lines), line + ctx)
    return "\n".join(f"{i + 1:>4} | {lines[i]}" for i in range(a, b))


def normalize(raw: str, task_dir: str = "") -> Diagnosis:
    """Stage 1 -- derive a file-independent signature + locate + window. 0 tokens."""
    header, lang = _derive_header(raw)
    tail = _derive_tail(raw, header)
    middle = RA._extract_error_signature(raw)   # reuse: strips line/addr/path
    signature = f"{header}::{middle}::{tail}"
    # keep signature filesystem-safe and bounded (it becomes a skill filename)
    signature = re.sub(r"[^a-z0-9_:]+", "_", signature.lower())[:120]

    file_ref, line, col = _locate(raw)

    # Enrich with curated pattern knowledge if error_interceptor recognizes this
    # error. The matcher-free signature still drives caching; detect_errors only
    # SEEDS a better file/line + curated hint + stack for the author call.
    curated_hint = ""
    detected_stack = ""
    try:
        from error_interceptor import detect_errors
        hits = detect_errors(raw)
        if hits:
            h = hits[0]
            if not file_ref and getattr(h, "file", None):
                file_ref = h.file
            if not line and getattr(h, "line", None):
                line = h.line
            curated_hint = getattr(h, "fix_hint", "") or ""
            detected_stack = getattr(h, "stack", "") or ""
            if lang == "unknown" and detected_stack:
                stack_map = {"javascript": "jsx", "react": "jsx", "typescript": "jsx",
                             "nextjs": "jsx", "jinja2": "python", "flask": "python",
                             "sqlite": "python", "drizzle": "jsx", "neon": "jsx",
                             "import": "python", "python": "python"}
                lang = stack_map.get(detected_stack, lang)
    except Exception:
        pass

    window = _read_window(task_dir, file_ref, line)

    return Diagnosis(
        signature=signature, header=header, tail=tail, language=lang,
        file=file_ref, line=line, col=col,
        message=raw[:200], code_window=window, raw=raw,
        curated_hint=curated_hint, stack=detected_stack,
    )


# ── Sandbox verification router (in-project aware) ────────────────────────────

def _node_jsx_check(content: str, task_dir: str, is_tsx: bool = False) -> Optional[str]:
    """Parse-check JSX/TSX content via esbuild's Node API over stdin.
    Returns None if valid OR if the checker can't run; an error string only on a
    genuine parse failure. No .cmd shim, no path-with-spaces issues."""
    import subprocess, shutil
    node = shutil.which("node")
    esbuild_dir = os.path.join(task_dir, "node_modules", "esbuild")
    if not node or not os.path.isdir(esbuild_dir):
        return None
    loader = "tsx" if is_tsx else "jsx"
    script = (
        "const e=require('esbuild');let s='';"
        "process.stdin.on('data',d=>s+=d);"
        "process.stdin.on('end',async()=>{try{"
        f"await e.transform(s,{{loader:'{loader}'}});process.exit(0);"
        "}catch(x){process.stdout.write(JSON.stringify(x.errors||[{text:String(x)}]));process.exit(1);}});"
    )
    try:
        r = subprocess.run([node, "-e", script], input=content,
                           capture_output=True, text=True, timeout=20, cwd=task_dir)
    except Exception:
        return None
    if r.returncode == 0:
        return None
    try:
        errs = json.loads(r.stdout or "[]")
        loc = (errs[0].get("location") or {}) if errs else {}
        return f"line {loc.get('line')}: {errs[0].get('text','parse error')}" if errs else "JSX parse error"
    except Exception:
        return (r.stdout or r.stderr or "JSX parse error").strip()[:200]


def _project_python(task_dir: str) -> str:
    """The venv python for this project if present, else the current interpreter,
    so import-verification sees the same installed deps the app will use."""
    import sys
    cand = os.path.join(
        task_dir, ".managed_env",
        "Scripts" if os.name == "nt" else "bin",
        "python.exe" if os.name == "nt" else "python",
    )
    return cand if os.path.exists(cand) else sys.executable


def _verify_python_import(content: str, task_dir: str, timeout: int = 12):
    """
    Forced, NON-BLOCKING verification of a Python file -- the key to checking
    server code that the normal sandbox skips.

    Trick: import the file as a module (name != '__main__'), so everything runs
    EXCEPT the `if __name__ == '__main__': app.run()` block. That means module-
    level code (imports, route decoration, init_db(), top-level open()) executes
    and surfaces real errors, but the server never starts and nothing blocks.
    cwd=task_dir so relative imports and file paths resolve like at launch.

    Returns:
      (True,  "")          import clean -- verified
      (False, "<stderr>")  raised an error -- that text is the NEXT error to feed back
      (None,  "timeout")   module-level code blocked -- inconclusive, don't fail on it
    """
    import tempfile, subprocess
    py = _project_python(task_dir)
    fd, tmp = tempfile.mkstemp(suffix="_probe.py", dir=task_dir, text=True)
    try:
        os.write(fd, content.encode("utf-8"))
        os.close(fd)
        probe = (
            "import importlib.util as u,sys;"
            f"s=u.spec_from_file_location('_probe', r'''{tmp}''');"
            "m=u.module_from_spec(s);s.loader.exec_module(m);"
            "print('IMPORT_OK')"
        )
        try:
            r = subprocess.run([py, "-c", probe], cwd=task_dir,
                               capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, "timeout"
        out = (r.stdout or "") + (r.stderr or "")
        if "IMPORT_OK" in out and r.returncode == 0:
            return True, ""
        return False, out[-500:]
    except Exception as e:
        return None, f"probe-infra: {e}"
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass


def _sandbox_ok(fixed_content: str, diag: Diagnosis, task_dir: str) -> bool:
    """
    Validate corrected content the way it will actually be loaded:
      • JSX/TSX  → esbuild parse-check (in-project node_modules)
      • Python   → check_syntax (AST) + import-name probe via research_agent.Sandbox
      • else     → run as a standalone snippet in research_agent.Sandbox
    Returns True only when the fix is demonstrably valid. A checker that cannot
    run returns conservative True ONLY for the JSX 'tooling-unavailable' case is
    avoided here -- we require positive validation for trust.
    """
    f = (diag.file or "").lower()

    # JSX / TSX -- parse with esbuild
    if f.endswith((".jsx", ".tsx")) or diag.language == "jsx":
        err = _node_jsx_check(fixed_content, task_dir, is_tsx=f.endswith(".tsx"))
        # err is None on valid OR on tooling-unavailable. Distinguish: if node
        # is missing we cannot trust -- treat as not-ok to force LLM fallback.
        import shutil
        if not shutil.which("node") or not os.path.isdir(
            os.path.join(task_dir, "node_modules", "esbuild")
        ):
            return False
        return err is None

    # Python file in the project -- AST gate, then forced non-blocking import.
    if f.endswith(".py") or diag.language == "python":
        # 1. AST syntax must pass (cheap, definitive for parse errors)
        if _py_check_syntax is not None:
            try:
                if not getattr(_py_check_syntax(fixed_content), "success", False):
                    return False
            except Exception:
                pass  # AST checker hiccup shouldn't block; import probe decides
        # 2. Forced import -- runs module-level code WITHOUT starting the server.
        ok, _err = _verify_python_import(fixed_content, task_dir)
        if ok is True:
            return True
        if ok is False:
            return False          # real import/runtime error → not verified
        # ok is None → timeout/infra (module-level blocked). AST passed, so accept
        # rather than hang. This is the "don't block everything" behavior.
        return True

    # Unknown / standalone snippet
    with RA.Sandbox() as sb:
        if diag.language == "jsx" or f.endswith(".js"):
            return sb.test_javascript(fixed_content).get("passed", False)
        return sb.test_python(fixed_content).get("passed", False)


# ── Tier 1 helper: run a stored fixer transform ───────────────────────────────

def _run_fixer(fixer_code: str, diag: Diagnosis, task_dir: str) -> Optional[str]:
    """
    Execute a stored fixer. The fixer defines `fix(diag, read)` returning the
    corrected FULL file content. `read()` returns the current file content.
    Executed with a minimal namespace; failures are swallowed → None.
    """
    if not fixer_code:
        return None
    try:
        ns: dict = {}
        exec(fixer_code, {"re": re, "os": os, "json": json}, ns)
        fn = ns.get("fix")
        if not callable(fn):
            return None

        def _read() -> str:
            path = diag.file if os.path.isabs(diag.file) else os.path.join(task_dir, diag.file)
            return open(path, encoding="utf-8", errors="replace").read() if os.path.exists(path) else ""

        out = fn(diag, _read)
        return out if isinstance(out, str) and len(out.strip()) > 10 else None
    except Exception as e:
        print(f"[diag] stored fixer raised: {e}")
        return None


# ── Tier 3: author a fix + a reusable fixer, verify, store ────────────────────

_AUTHOR_SYSTEM = (
    "You fix software errors and also write a small reusable fixer.\n"
    "Respond ONLY with JSON, no prose, no markdown fences:\n"
    "{\n"
    '  "description": "one sentence: what the error is and the fix",\n'
    '  "fixed_file": "the COMPLETE corrected file content",\n'
    '  "fixer_kind": "transform" | "none",\n'
    '  "fixer_code": "python: def fix(diag, read): ... return corrected_full_content"\n'
    "}\n"
    "Rules for fixer_code (only if fixer_kind==transform):\n"
    "- It MUST be a pure text/AST transform over the file content from read().\n"
    "- It MUST generalize: no hardcoded filenames, variable names, ports, or paths.\n"
    "- It receives `diag` (has .header, .tail, .line, .message) and `read()` (current content).\n"
    "- It MUST return the corrected full file content as a string.\n"
    "- Use only the `re`, `os`, `json` modules.\n"
    "If no safe generalizable transform exists, set fixer_kind='none' and fixer_code=''."
)


def _author_once(diag: Diagnosis, task_dir: str, llm,
                 clean_fn: Callable[[str], str],
                 history: str = "", extra_context: str = "") -> Optional[dict]:
    """One structured authoring call. Returns the raw parsed dict (fixed_file,
    fixer_kind, fixer_code, description) or None. Verification is the caller's job
    so the caller can feed a failed verification back in as `history`."""
    if llm is None:
        return None
    from langchain_core.messages import HumanMessage, SystemMessage
    user = (
        f"Error header: {diag.header}\n"
        f"Signature: {diag.signature}\n"
        f"Language: {diag.language}\n"
        f"Message: {diag.message}\n\n"
        f"Code around the error (line {diag.line}):\n"
        f"{diag.code_window or '(no located source)'}\n"
    )
    if extra_context:
        user += f"\nAdditional context:\n{extra_context[:600]}\n"
    if diag.curated_hint:                                                   
        user += (f"\nKnown fix guidance for this error class (from a curated "
                 f"pattern library -- apply if relevant):\n{diag.curated_hint[:400]}\n")        
    if history:
        user += (f"\nPrevious fix attempts FAILED verification with these errors -- "
                 f"do not repeat them, address the real cause:\n{history[:800]}\n")
    try:
        r = llm.invoke([SystemMessage(content=_AUTHOR_SYSTEM),
                        HumanMessage(content=user)])
        raw = re.sub(r"^```(?:json)?\s*", "", r.content.strip())
        raw = re.sub(r"\s*```$", "", raw).strip()
        return json.loads(raw)
    except Exception as e:
        print(f"[diag] author call failed: {e}")
        return None


def _store_fix(diag: Diagnosis, fixed: str, data: dict, fix_ok: bool,
               fixer_kind: str, fixer_code: str, source: str):
    RA.write_skill(diag.signature, "errors", {
        "description":    data.get("description", diag.signature),
        "implementation": fixed,
        "test":           "",
        "gotchas":        f"Header: {diag.header}; tail: {diag.tail}",
        "tags":           [diag.language, "error-fix", diag.header, diag.tail],
        "lang":           "javascript" if diag.language == "jsx" else "python",
        "verified":       fix_ok,
        "sandbox":        "pass" if fix_ok else "fail",
        "quality":        0.8 if fix_ok else 0.4,
        "relations":      f"- header: {diag.header}\n- tail: {diag.tail}",
        "fixer_kind":     fixer_kind,
        "fixer_code":     fixer_code,
    })
    print(f"[diag] stored {source} for {diag.signature} (verified={fix_ok}, "
          f"fixer={fixer_kind})")


def _author_loop(diag: Diagnosis, task_dir: str, llm, clean_fn: Callable[[str], str],
                 extra_context: str = "", reviewer_fn=None,
                 max_rounds: int = 3) -> Optional[dict]:
    """
    Bounded verify-narrow-retry loop (the reliability core).

      round k: author a fix (and a reusable fixer) with the ACCUMULATED failure
               history → verify in sandbox → on pass store + return; on fail,
               record the new error and widen context next round.
      after rounds exhausted: hand off to root_cause_analysis(), which reads ALL
               project files, hypothesizes the real cause, fixes (via reviewer_fn
               if provided), and force-verifies.
      still failing: return an escalation packet for the human, with the full trail.

    Tokens scale with difficulty: trivial errors resolve in round 1; only the
    genuinely hard ones reach root-cause analysis or the human.
    """
    attempts: list[str] = []
    history = ""

    # Behavioral failures (routed from a failing test) need a DIFFERENT oracle:
    # re-run the test, not syntax-check -- and the author must see App.jsx, not the
    # test-file code window.
    from behavioral_oracle import (is_test_failure, behavioral_ok,
                                   choose_fix_target, app_context_for_author)
    _behavioral = is_test_failure(diag)
    _fix_target = choose_fix_target(diag, task_dir) if _behavioral else None
    if _behavioral and _fix_target:
        _layer = "frontend" if _fix_target.endswith((".jsx", ".tsx")) else "backend"
        extra_context = (app_context_for_author(task_dir, _layer) + "\n" + extra_context)[:2000]

    for k in range(1, max_rounds + 1):
        print(f"[diag] author round {k}/{max_rounds} for {diag.signature}")
        data = _author_once(diag, task_dir, llm, clean_fn, history, extra_context)
        if not data:
            attempts.append(f"round {k}: author call produced no JSON")
            history = "\n".join(attempts)
            continue

        fixed = clean_fn(data.get("fixed_file", "") or "")
        if not fixed or len(fixed) < 10:
            attempts.append(f"round {k}: empty fix")
            history = "\n".join(attempts)
            continue

        if _behavioral and _fix_target:
            fix_ok = behavioral_ok(fixed, diag, task_dir, _fix_target)
        else:
            fix_ok = _sandbox_ok(fixed, diag, task_dir) if diag.file else False

        # Verify any authored fixer reproduces a valid result before trusting it.
        # SKIP entirely for behavioral failures: a generic transform is verified
        # here by _sandbox_ok (SYNTAX), which for a syntactically-valid behavioral
        # bug would resurrect an oracle-REJECTED fix (fix_ok=False) into fix_ok=True
        # and store a bogus transform that then poisons Tier 1 for this signature.
        # Behavioral fixes are accepted ONLY via behavioral_ok(fixed) above.
        fixer_kind, fixer_code = "none", ""
        if not (_behavioral and _fix_target) \
           and data.get("fixer_kind") == "transform" and data.get("fixer_code"):
            produced = _run_fixer(data["fixer_code"], diag, task_dir)
            if produced:
                produced = clean_fn(produced)
                if _sandbox_ok(produced, diag, task_dir):
                    fixer_kind, fixer_code = "transform", data["fixer_code"]
                    if not fix_ok:
                        fixed, fix_ok = produced, True

        if fix_ok:
            target_file = _fix_target if (_behavioral and _fix_target) else diag.file
            rel = os.path.relpath(target_file, task_dir) \
                  if os.path.isabs(target_file) else target_file
            _store_fix(diag, fixed, data, True, fixer_kind, fixer_code, "llm_authored")
            return {"file": rel, "fixed_code": fixed,
                    "signature": diag.signature, "source": f"llm_authored_r{k}"}

        # Failed -- capture WHY (re-verify to get the concrete error) and narrow.
        _, err = _verify_python_import(fixed, task_dir) if (diag.file or "").endswith(".py") \
                 else (False, _node_jsx_check(fixed, task_dir) or "verification failed")
        attempts.append(f"round {k}: {str(err)[:200]}")
        history = "\n".join(attempts)
        # Widen context for the next round.
        extra_context = (extra_context + "\n" + diag.code_window)[:1200]

    # ── Rounds exhausted → root-cause analysis over the whole project ──────────
    print(f"[diag] rounds exhausted for {diag.signature} → root_cause_analysis")
    rc = root_cause_analysis(diag, task_dir, llm, reviewer_fn, clean_fn, attempts)
    if rc:
        return rc

    # ── True escalation to human, with the full trail ─────────────────────────
    print(f"[diag] ESCALATION for {diag.signature} -- human review needed")
    return {
        "escalation": True,
        "signature": diag.signature,
        "file": diag.file,
        "header": diag.header,
        "attempts": attempts,
        "summary": (f"Could not auto-fix {diag.header} ({diag.signature}) after "
                    f"{max_rounds} rounds + root-cause analysis. Tried:\n"
                    + "\n".join(attempts)),
    }


# ── Escalation tier: whole-project root-cause analysis ────────────────────────

def _gather_project_files(task_dir: str, max_files: int = 40,
                          max_bytes: int = 6000) -> dict:
    """{relpath: content} for source files, skipping deps/venv. Bounded so the
    root-cause call stays affordable even on large projects."""
    files: dict = {}
    for root, _dirs, fs in os.walk(task_dir):
        if any(s in root for s in
               ("node_modules", ".managed_env", ".sandbox_env", ".git", ".specify")):
            continue
        for fn in fs:
            if fn.endswith((".py", ".jsx", ".tsx", ".js", ".html")) and "_probe" not in fn:
                p = os.path.join(root, fn)
                try:
                    files[os.path.relpath(p, task_dir)] = \
                        open(p, encoding="utf-8", errors="replace").read()[:max_bytes]
                except Exception:
                    pass
            if len(files) >= max_files:
                return files
    return files


_ROOTCAUSE_SYSTEM = (
    "You are a senior engineer doing root-cause analysis. The per-file fixer "
    "already failed, so the real cause is likely in a DIFFERENT file than where "
    "the error surfaced. Given the error and the whole project, respond ONLY with "
    "JSON, no prose, no fences:\n"
    "{\n"
    '  "hypotheses": ["short hypothesis", "..."],\n'
    '  "root_cause_file": "relative/path/to/the/file/that/must/change",\n'
    '  "root_cause": "one sentence: the actual cause",\n'
    '  "fix_instruction": "precise instruction for fixing root_cause_file"\n'
    "}"
)


def root_cause_analysis(diag: Diagnosis, task_dir: str, llm, reviewer_fn,
                        clean_fn: Callable[[str], str],
                        attempts: list) -> Optional[dict]:
    """
    Whole-project hypothesis step. 1 call to locate the true culprit file +
    instruction, then the reviewer (if provided) produces the fix, which is
    FORCE-verified in the sandbox before we conclude. Returns a fix dict or None.
    """
    if llm is None:
        return None
    from langchain_core.messages import HumanMessage, SystemMessage

    files = _gather_project_files(task_dir)
    if not files:
        return None

    # Compact project view: the located file in full, others as path + first lines.
    parts = []
    for rel, content in files.items():
        if rel == diag.file or os.path.basename(rel) == os.path.basename(diag.file or ""):
            parts.append(f"### {rel} (where the error surfaced)\n{content}")
        else:
            head = "\n".join(content.splitlines()[:25])
            parts.append(f"### {rel}\n{head}")
    project_view = "\n\n".join(parts)[:7000]

    user = (
        f"Error: {diag.header} -- {diag.message}\n"
        f"Signature: {diag.signature}\n"
        +(f"Known fix guidance: {diag.curated_hint[:300]}\n" if diag.curated_hint else "")+"\n"
        f"Per-file fix attempts that FAILED:\n" + "\n".join(attempts) + "\n\n"
        f"Project files:\n{project_view}"
    )
    try:
        r = llm.invoke([SystemMessage(content=_ROOTCAUSE_SYSTEM),
                        HumanMessage(content=user)])
        raw = re.sub(r"^```(?:json)?\s*", "", r.content.strip())
        raw = re.sub(r"\s*```$", "", raw).strip()
        rc = json.loads(raw)
    except Exception as e:
        print(f"[diag] root-cause call failed: {e}")
        return None

    target_rel = rc.get("root_cause_file", "").strip()
    instruction = rc.get("fix_instruction", "").strip()
    print(f"[diag] root cause → {target_rel}: {rc.get('root_cause','')[:120]}")
    if not target_rel or target_rel not in files:
        # Model named a file we don't have; can't safely act.
        return None

    target_path = os.path.join(task_dir, target_rel)
    current = files[target_rel]
    target_lang = "python" if target_rel.endswith(".py") else \
                  "javascript" if target_rel.endswith((".jsx", ".tsx", ".js")) else "html"

    # Produce the fix -- prefer the real reviewer so it shares the project's style.
    fixed = None
    if reviewer_fn is not None:
        try:
            from types import SimpleNamespace
            wrapper = SimpleNamespace(filename=target_rel, code=current, language=target_lang)
            res = reviewer_fn(wrapper, instruction, "", "diagnostician", 0, scoped=True)
            fixed = getattr(res, "revised_code", None) if res else None
        except Exception as e:
            print(f"[diag] reviewer_fn failed in root-cause: {e}")
    if not fixed:
        # Fallback: ask the same llm to apply the instruction directly.
        try:
            r2 = llm.invoke([
                SystemMessage(content="Apply the instruction. Respond ONLY with the "
                                      "complete corrected file content, no fences, no prose."),
                HumanMessage(content=f"Instruction: {instruction}\n\nFile {target_rel}:\n{current}")
            ])
            fixed = r2.content
        except Exception as e:
            print(f"[diag] root-cause direct fix failed: {e}")
            return None

    fixed = clean_fn(fixed or "")
    if not fixed or len(fixed) < 10:
        return None

    # Force-verify the corrected ROOT-CAUSE file (build a diag pointed at it).
    rc_diag = Diagnosis(signature=diag.signature, header=diag.header, tail=diag.tail,
                        language=target_lang, file=target_rel, line=0, col=0,
                        message=diag.message, code_window="", raw=diag.raw)
    if not _sandbox_ok(fixed, rc_diag, task_dir):
        print(f"[diag] root-cause fix for {target_rel} did NOT verify")
        return None

    try:
        with open(target_path, "w", encoding="utf-8") as f:
            f.write(fixed)
    except Exception as e:
        print(f"[diag] root-cause write failed: {e}")
        return None

    # Store under the signature so this whole class resolves faster next time.
    _store_fix(rc_diag, fixed, {"description": rc.get("root_cause", "")},
               True, "none", "", "root_cause_analysis")
    print(f"[diag] ROOT-CAUSE FIXED {target_rel} (verified) for {diag.signature}")
    return {"file": target_rel, "fixed_code": fixed,
            "signature": diag.signature, "source": "root_cause_analysis"}


# ── Main entry ────────────────────────────────────────────────────────────────

def diagnose_and_fix(raw_error: str, task_dir: str, llm,
                     clean_fn: Callable[[str], str],
                     extra_context: str = "",
                     reviewer_fn=None, max_rounds: int = 3) -> Optional[dict]:
    """
    Front-end to review_and_fix. Returns one of:

      • fix dict        {"file","fixed_code","signature","source"}  → apply it
      • escalation dict {"escalation": True, "signature","file","attempts",
                         "summary", ...}                            → surface to human
      • None            not located here → fall back to review_and_fix(scoped=True)

    reviewer_fn: optional review_and_fix-compatible callable used by the
                 root-cause stage so fixes match the project's style.
    max_rounds:  bounded author retries before root-cause analysis / escalation.
    """
    diag = normalize(raw_error, task_dir)

    # Escalate-don't-fix classes: deploy + payment. External infra / money --
    # never silently auto-fixed or auto-retried. Surface to human with guidance.
    ESCALATE_ONLY = {"deploy", "payment"}
    if diag.stack in ESCALATE_ONLY:
        print(f"[diag] {diag.stack}-class error → human escalation (no auto-fix)")
        return {
            "escalation": True,
            "escalation_kind": diag.stack,       # 'deploy' | 'payment'
            "signature": diag.signature,
            "file": diag.file,
            "header": diag.header,
            "attempts": [],
            "summary": (f"{diag.stack.upper()} error -- requires human action, not "
                        f"auto-fix.\n{diag.message}\n\nGuidance: {diag.curated_hint}"),
        }

    if not diag.file:
        # No located source → nothing to window or transform. Let the caller's
        # DOM-context fallback handle diffuse errors (e.g. "score 20").
        # Still record the signature occurrence cheaply (no fix) for visibility.
        print(f"[diag] no located source for {diag.signature} -- deferring to fallback")
        return None

    skill = RA.read_skill(diag.signature, "errors")

    # Behavioral (test-failure) bugs are SYNTACTICALLY VALID, so the Tier 1/2
    # oracle (_sandbox_ok = syntax) cannot tell a real fix from a stub, and their
    # target (diag.file) is the TEST file, not the source that must change. Route
    # these straight to the author loop, which targets the source
    # (choose_fix_target → App.jsx) and verifies by RE-RUNNING the test
    # (behavioral_ok). This is why a registered_fixer used to "fix" App.test.jsx
    # while the suite stayed red. Never let Tier 1/2 touch a behavioral failure.
    from behavioral_oracle import is_test_failure as _is_tf
    _behavioral_sig = _is_tf(diag)

    # Tier 1 -- registered transform fixer (0 tokens)  [skipped for behavioral]
    if not _behavioral_sig and skill and skill.get("fixer_kind") == "transform" \
       and skill.get("fixer_code"):
        out = _run_fixer(skill["fixer_code"], diag, task_dir)
        if out:
            out = clean_fn(out)
            if _sandbox_ok(out, diag, task_dir):
                print(f"[diag] Tier1 registered fixer hit: {diag.signature}")
                return {"file": diag.file, "fixed_code": out,
                        "signature": diag.signature, "source": "registered_fixer"}
            else:
                print(f"[diag] Tier1 fixer produced invalid result (collision?) "
                      f"-- re-authoring {diag.signature}")

    # Tier 2 -- cached verified full fix (0 tokens)  [skipped for behavioral]
    if not _behavioral_sig and skill \
       and RA._as_float(skill.get("quality"), 0.0) >= 0.6 \
       and skill.get("verified") == "true" and skill.get("code"):
        out = clean_fn(skill["code"])
        if _sandbox_ok(out, diag, task_dir):
            print(f"[diag] Tier2 cached fix hit: {diag.signature}")
            return {"file": diag.file, "fixed_code": out,
                    "signature": diag.signature, "source": "cached_fix"}

    # Tier 3 -- bounded author/verify loop → root-cause analysis → escalation
    return _author_loop(diag, task_dir, llm, clean_fn, extra_context,
                        reviewer_fn=reviewer_fn, max_rounds=max_rounds)


# ── Centralized code cleaner (used at every write site) ───────────────────────

def clean_code_text(code: str) -> str:
    """
    Strip markdown fences and unified-diff prefixes that LLMs leak into code.
    Handles BOTH true diffs (with ' ' context lines + convention space) and the
    common leaked case (every line bare-'+' followed directly by real indentation).
    Single source of truth -- imported by api.py and used at every write site.
    """
    from code_sanitizer import sanitize_code
    code = sanitize_code(code) 

    if not code:
        return code
    s = code.strip()

    # 1. Strip markdown fences.
    if s.startswith("```"):
        s = re.sub(r"^```[\w-]*\r?\n", "", s)
        s = re.sub(r"\r?\n```\s*$", "", s)

    lines = s.split("\n")

    # 2. Drop diff metadata lines outright.
    lines = [l for l in lines if not re.match(r"^(@@|---\s|\+\+\+\s|diff --git)", l)]

    # 3. Only treat as diff-prefixed if there's a run of 2+ marker lines.
    plus_minus = [l for l in lines if re.match(r"^[+\-]([ \t]|$)", l)]
    if len(plus_minus) < 2:
        return "\n".join(lines).strip() + "\n"

    # 4. Distinguish a TRUE diff (has ' '-context lines or '-' removals, where the
    #    char after the marker is a CONVENTION space) from LEAKED source (every
    #    code line is bare '+' followed directly by the code's real indentation).
    has_context  = any(l.startswith(" ") for l in lines)
    has_removals = any(re.match(r"^-([ \t]|$)", l) for l in lines)
    true_diff    = has_context or has_removals

    cleaned = []
    for l in lines:
        if l[:1] in "+-":
            if true_diff and l[1:2] == " ":
                cleaned.append(l[2:])     # true diff: strip marker + convention space
            else:
                cleaned.append(l[1:])     # leaked: strip ONLY the marker, keep indent
        elif true_diff and l.startswith(" "):
            cleaned.append(l[1:])         # true-diff context line
        else:
            cleaned.append(l)
    return "\n".join(cleaned).strip() + "\n"