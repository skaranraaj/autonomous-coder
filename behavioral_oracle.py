"""
behavioral_oracle.py — verify fixes by RE-RUNNING THE TEST, not by syntax-checking.

THE GENERAL BUG THIS FIXES (the one that made every behavioral fix escalate):
  The diagnostician's author loop accepts a fix only when `_sandbox_ok` passes —
  and for JSX that's an esbuild PARSE check (syntax only). But the recurring bugs
  (App returns an empty fragment, imports a component but never renders it, button
  with an empty onClick, wrong state shape) are ALL SYNTACTICALLY VALID. So the
  syntax oracle says "ok" for both the broken and the fixed version, the author
  can never confirm its fix worked, all rounds "fail" verification, and it escalates.

  The fix is not a per-symptom patcher. It's making VERIFICATION as general as
  DETECTION: the behavioral test already catches the whole class; re-running it is
  the correct oracle for the whole class. Write candidate fix → re-run the exact
  failing test → accept iff it goes green. One oracle, entire behavioral class.

This module provides:
  • is_test_failure(diag)  — is this routed FROM a test failure? (pick the oracle)
  • behavioral_ok(...)     — write candidate, re-run the failing test, accept iff green,
                             ALWAYS restore the original file if it didn't pass (so the
                             author's next round starts from a clean baseline).

Targeted + bounded: re-runs only the relevant layer's suite (vitest for frontend,
pytest for backend), not the whole world. Costs seconds, fires ONLY for test-failure
signatures — never on syntax/import/crash fixes (those keep the fast syntax oracle).
"""
import os
import re
from typing import Optional


def is_test_failure(diag) -> bool:
    """True if this diagnosis was routed from a failing test (so we should verify by
    re-running the test, not by syntax-checking). Detect from the signature/header/raw
    that test_runner.failures_to_error_strings produced: 'TestFailure (vitest|pytest)'."""
    blob = " ".join(str(getattr(diag, a, "")) for a in ("signature", "header", "raw", "message")).lower()
    return ("testfailure" in blob or "test_failure" in blob
            or "assertionerror" in blob and ("vitest" in blob or "pytest" in blob)
            or "(vitest)" in blob or "(pytest)" in blob)


def _layer_for(diag) -> str:
    """Which test layer does this failure belong to — 'frontend' (vitest) or 'backend'
    (pytest)? Derived from the failure text, defaulting by the fix target's extension."""
    blob = " ".join(str(getattr(diag, a, "")) for a in ("signature", "raw", "message")).lower()
    if "vitest" in blob:
        return "frontend"
    if "pytest" in blob:
        return "backend"
    f = (getattr(diag, "file", "") or "").lower()
    if f.endswith((".jsx", ".tsx", ".js")):
        return "frontend"
    return "backend"


def behavioral_ok(fixed_content: str, diag, task_dir: str, fix_target: str) -> bool:
    """
    Verify a candidate behavioral fix by RE-RUNNING the failing test layer.

      1. snapshot the current fix_target file,
      2. write `fixed_content` to it,
      3. re-run the relevant suite (vitest for frontend, pytest for backend),
      4. return True iff it now PASSES,
      5. if it did NOT pass, restore the original file (clean baseline for next round).

    fix_target: absolute path of the file the fix is being written to (usually App.jsx
    for the unrendered-component class, or app.py for a backend behavioral failure).
    """
    if not fix_target or not fixed_content:
        return False

    layer = _layer_for(diag)

    # Snapshot original so a failed attempt leaves no trace.
    original = None
    if os.path.exists(fix_target):
        try:
            with open(fix_target, "r", encoding="utf-8", errors="replace") as f:
                original = f.read()
        except Exception:
            original = None

    try:
        # Sanitize on write (same as every other writer) so unicode can't reintroduce
        # the cp1252/parse failures we just eliminated.
        try:
            from code_sanitizer import sanitize_code
            to_write = sanitize_code(fixed_content)
        except Exception:
            to_write = fixed_content
        os.makedirs(os.path.dirname(os.path.abspath(fix_target)), exist_ok=True)
        with open(fix_target, "w", encoding="utf-8") as f:
            f.write(to_write)

        # Re-run the relevant suite and read the result through the SAME parser the
        # test stage uses — so "ran but collected nothing" / "suite failed to load"
        # correctly count as NOT-ok (never a false green).
        try:
            from test_runner import run_vitest, run_pytest
        except Exception:
            return False

        if layer == "frontend":
            result = run_vitest(task_dir)
        else:
            result = run_pytest(task_dir)

        passed = bool(result.ok)   # ok == ran AND passed>0 AND failed==0 (the hardened rule)

        if passed:
            print(f"[behavioral-oracle] fix VERIFIED — {layer} suite green after writing "
                  f"{os.path.basename(fix_target)}")
            return True

        # Not green → restore original, report why.
        print(f"[behavioral-oracle] fix REJECTED — {layer} suite still failing "
              f"({result.passed} passed, {result.failed} failed)")
        if original is not None:
            with open(fix_target, "w", encoding="utf-8") as f:
                f.write(original)
        return False

    except Exception as e:
        print(f"[behavioral-oracle] error, restoring original: {e}")
        if original is not None:
            try:
                with open(fix_target, "w", encoding="utf-8") as f:
                    f.write(original)
            except Exception:
                pass
        return False


def choose_fix_target(diag, task_dir: str) -> str:
    """
    For a behavioral failure, the error is reported in the TEST file, but the fix
    belongs in the SOURCE (usually App.jsx for the unrendered-component class). Pick
    the right target:
      • frontend behavioral failure → src/App.jsx (the composition root the test renders)
      • backend behavioral failure  → app.py
    The diagnostician's root-cause stage may override this, but this is the right
    DEFAULT so the author edits the file that actually needs changing — not the test.
    """
    layer = _layer_for(diag)
    if layer == "frontend":
        for cand in ("src/App.jsx", "src/App.tsx"):
            p = os.path.join(task_dir, cand)
            if os.path.exists(p):
                return p
    # backend
    for cand in ("app.py", "main.py", "server.py"):
        p = os.path.join(task_dir, cand)
        if os.path.exists(p):
            return p
    # fall back to whatever diag located
    f = getattr(diag, "file", "") or ""
    return f if os.path.isabs(f) else os.path.join(task_dir, f)


def app_context_for_author(task_dir: str, layer: str = "frontend") -> str:
    """
    The author loop normally only sees the code window around the ERROR — which for a
    test failure is in the TEST file, not the source that needs fixing. Give the author
    the ACTUAL composition root (App.jsx) plus the component files it imports, so it can
    see that a component is imported-but-not-rendered. This is the other half of why
    behavioral fixes failed: the author couldn't see the file it needed to change.
    """
    if layer != "frontend":
        p = os.path.join(task_dir, "app.py")
        if os.path.exists(p):
            return f"### app.py (the file to fix)\n```python\n" + \
                   open(p, encoding='utf-8', errors='replace').read()[:2500] + "\n```"
        return ""

    parts = []
    app_p = None
    for cand in ("src/App.jsx", "src/App.tsx"):
        if os.path.exists(os.path.join(task_dir, cand)):
            app_p = os.path.join(task_dir, cand); break
    if app_p:
        code = open(app_p, encoding="utf-8", errors="replace").read()
        parts.append(f"### src/App.jsx — the COMPOSITION ROOT the test renders. "
                     f"It MUST render the imported components and wire the primary "
                     f"interaction:\n```jsx\n{code[:2000]}\n```")
        # Also surface the components App imports, so the author knows what to render.
        comp_dir = os.path.join(task_dir, "src", "components")
        if os.path.isdir(comp_dir):
            for fn in sorted(os.listdir(comp_dir))[:4]:
                if fn.endswith((".jsx", ".tsx")):
                    cp = os.path.join(comp_dir, fn)
                    ccode = open(cp, encoding="utf-8", errors="replace").read()
                    # just the export + first lines so the author knows the component name/shape
                    head = "\n".join(ccode.splitlines()[:6])
                    parts.append(f"### src/components/{fn} (available to render)\n```jsx\n{head}\n```")
    return "\n\n".join(parts)