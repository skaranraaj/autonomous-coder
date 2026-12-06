"""
test_runner.py — Run generated test suites and turn failures into errors the
diagnostician already understands.

Two roles, mirroring how everything else in this pipeline works:
  1. A verification SURFACE  — runs pytest (FastAPI backend) and vitest (React
     frontend) and reports pass/fail. A failing test is the highest-signal
     logic check available: it carries an assertion and usually a file:line.
  2. A diagnostician FEEDER  — each failure is formatted as a located error
     string, so it flows through diagnose_and_fix() exactly like a Vite/Flask/
     Neon error: signature → cached fixer → root-cause → verified fix.

Deployment-aware by construction:
  • Backend tests read DATABASE_URL from env. Local runs get a zero-setup
    fallback (sqlite file) so tests pass without a live Neon connection; CI sets
    DATABASE_URL to a real Neon test branch. The SAME tests run both places.
  • Frontend tests read VITE_API_BASE from env (default relative ""), so the
    suite runs against localhost in dev and the deployed backend in CI.

This module RUNS tests; it does not author them. Authoring (cached, per-feature)
lives in derive_test_cases() so test specs are paid-for once and replayed free.
"""

import os
import re
import json
import subprocess
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class TestResult:
    framework: str                 # "pytest" | "vitest"
    ran: bool = False              # did the runner actually execute?
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    failures: list = field(default_factory=list)   # list[ {name, file, line, message} ]
    raw_tail: str = ""             # last chunk of output for context
    note: str = ""                 # why it didn't run, if ran is False

    @property
    def ok(self) -> bool:
        # A pass requires tests actually RAN, at least one PASSED, and none FAILED.
        # "ran with 0 passed / 0 failed" means nothing was collected — NOT a pass.
        return self.ran and self.passed > 0 and self.failed == 0

    @property
    def collected_nothing(self) -> bool:
        return self.ran and (self.passed + self.failed + self.skipped) == 0


def _project_python(task_dir: str) -> str:
    cand = os.path.join(
        task_dir, ".managed_env",
        "Scripts" if os.name == "nt" else "bin",
        "python.exe" if os.name == "nt" else "python",
    )
    return cand if os.path.exists(cand) else __import__("sys").executable


def _find_npm() -> Optional[str]:
    import shutil
    npm = shutil.which("npm")
    if npm:
        return npm
    if os.name == "nt":
        for c in (r"C:\Program Files\nodejs\npm.cmd",
                  os.path.expanduser(r"~\AppData\Roaming\npm\npm.cmd")):
            if os.path.exists(c):
                return c
    return None


# ── pytest (FastAPI backend) ──────────────────────────────────────────────────

def run_pytest(task_dir: str, db_url: Optional[str] = None,
               timeout: int = 120) -> TestResult:
    """
    Run pytest in the project venv. Backend tests read DATABASE_URL; if none is
    provided we set a zero-setup sqlite fallback so the suite runs locally
    without a live Neon connection. CI passes a real Neon test-branch URL.
    """
    res = TestResult(framework="pytest")
    tests_present = any(
        f.startswith("test_") or f.endswith("_test.py")
        for root, _d, files in os.walk(task_dir) for f in files
        if not any(s in root for s in (".managed_env", ".sandbox_env", "node_modules"))
    )
    if not tests_present:
        res.note = "no pytest files found"
        return res

    py = _project_python(task_dir)
    env = os.environ.copy()
    # Deployment-aware: env DB if given, else a local throwaway sqlite file.
    env["DATABASE_URL"] = db_url or env.get("DATABASE_URL") or \
        f"sqlite:///{os.path.join(task_dir, 'test_local.db')}"
    env["TESTING"] = "1"

    try:
        r = subprocess.run(
            [py, "-m", "pytest", "-q", "--tb=short", "--no-header",
             "-p", "no:cacheprovider"],
            cwd=task_dir, env=env, capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        res.ran = True
        res.note = "pytest timed out"
        res.failed = 1
        res.failures = [{"name": "suite", "file": "", "line": 0,
                         "message": "pytest exceeded timeout — possible hang or blocking call"}]
        return res
    except FileNotFoundError:
        res.note = "pytest not installed in venv"
        return res

    res.ran = True
    out = (r.stdout or "") + "\n" + (r.stderr or "")
    res.raw_tail = out[-1500:]
    _parse_pytest(out, res)
    return res


def _parse_pytest(out: str, res: TestResult):
    # Counts: match each keyword independently on the summary tail. Robust
    # against ordering and avoids zero-width matches from all-optional groups.
    tail = out[-400:]
    fm_ = re.search(r"(\d+)\s+failed", tail)
    pm_ = re.search(r"(\d+)\s+passed", tail)
    skm_ = re.search(r"(\d+)\s+skipped", tail)
    if fm_ or pm_ or skm_:
        res.failed = int(fm_.group(1)) if fm_ else 0
        res.passed = int(pm_.group(1)) if pm_ else 0
        res.skipped = int(skm_.group(1)) if skm_ else 0
    
    low = out.lower()
    err_m = re.search(r"(\d+)\s+error", tail)
    collection_problem = (
        "no module named pytest" in low
        or "no tests ran" in low
        or (err_m and int(err_m.group(1)) > 0)
        or re.search(r"^ERROR\s", out, re.MULTILINE)
    )
    if collection_problem and res.passed == 0:
        res.failed = max(res.failed, 1)
        reason = "tests could not be collected/run"
        if "no module named pytest" in low:
            reason = "pytest is not installed in the project venv"
        else:
            em = re.search(r"E\s+(\w+Error: .+)", out) or re.search(r"(ImportError: .+)", out)
            if em:
                reason = em.group(1).strip()[:200]
        if not res.failures:
            res.failures.append({"name": "collection", "file": "", "line": 0,
                                 "message": reason})

    # Per-failure: only lines that START with FAILED (the summary section), so
    # "::test_x PASSED" verbose lines are never miscounted as failures.
    seen = set()
    for fm in re.finditer(r"^FAILED\s+([^\s:]+)::(\S+?)(?:\s+-\s+(.*))?$", out, re.MULTILINE):
        file_, name, msg = fm.group(1), fm.group(2), (fm.group(3) or "").strip()
        if name in seen:
            continue
        seen.add(name)
        line = 0
        lm = re.search(rf"{re.escape(file_)}:(\d+):", out)
        if lm:
            line = int(lm.group(1))
        res.failures.append({"name": name, "file": file_, "line": line,
                             "message": msg or "assertion failed"})
    if res.failed and not res.failures:
        res.failures.append({"name": "suite", "file": "", "line": 0,
                             "message": "pytest reported failures; see output"})
        


# ── vitest (React frontend) ───────────────────────────────────────────────────

def run_vitest(task_dir: str, api_base: Optional[str] = None,
               timeout: int = 120) -> TestResult:
    """
    Run vitest. Frontend tests read VITE_API_BASE so the same suite hits
    localhost in dev and the deployed backend in CI. Uses JSON reporter for
    reliable parsing.
    """
    res = TestResult(framework="vitest")
    src = os.path.join(task_dir, "src")
    has_tests = os.path.isdir(src) and any(
        ".test." in f or ".spec." in f
        for root, _d, files in os.walk(src) for f in files
    )
    if not has_tests:
        res.note = "no vitest files found"
        return res

    npm = _find_npm()
    if not npm:
        res.note = "npm not found"
        return res

    env = os.environ.copy()
    env["VITE_API_BASE"] = api_base if api_base is not None else env.get("VITE_API_BASE", "")
    env["CI"] = "true"

    # IMPORTANT: --outputFile is resolved by vitest RELATIVE TO ITS CWD (task_dir).
    # Passing a joined path here caused task_dir/task_dir/... nesting, so the report
    # was never found and the run read as 0/0. Pass a bare RELATIVE filename so it
    # lands in task_dir, and read it back at the absolute path.
    report_rel = ".vitest_report.json"
    report_abs = os.path.join(task_dir, report_rel)
    if os.path.exists(report_abs):
        try: os.remove(report_abs)
        except Exception: pass

    proc_out = ""
    try:
        r = subprocess.run(
            [npm, "exec", "--", "vitest", "run", "--reporter=json",
             f"--outputFile={report_rel}"],
            cwd=task_dir, env=env, capture_output=True, text=True, timeout=timeout,
        )
        proc_out = (r.stdout or "") + "\n" + (r.stderr or "")
    except subprocess.TimeoutExpired:
        res.ran = True
        res.note = "vitest timed out"
        res.failed = 1
        res.failures = [{"name": "suite", "file": "", "line": 0,
                         "message": "vitest exceeded timeout"}]
        return res
    except FileNotFoundError:
        res.note = "vitest not available"
        return res

    res.ran = True

    # Primary: read the JSON report from the absolute path.
    data = None
    if os.path.exists(report_abs):
        try:
            data = json.loads(open(report_abs, encoding="utf-8").read())
        except Exception:
            data = None
        finally:
            try: os.remove(report_abs)
            except Exception: pass

    # Fallback 1: vitest may have printed JSON to stdout.
    if data is None and proc_out:
        m = re.search(r'\{.*"numTotalTests".*\}', proc_out, re.DOTALL)
        if m:
            try:
                data = json.loads(m.group(0))
            except Exception:
                data = None

    if data is not None:
        _parse_vitest(data, res)
        return res

    # Fallback 2: parse the human summary so we never false-pass.
    fm = re.search(r"Tests\s+(\d+)\s+failed", proc_out)
    pm = re.search(r"(\d+)\s+passed", proc_out)
    if fm:
        res.failed = int(fm.group(1))
        res.passed = int(pm.group(1)) if pm else 0
        res.failures.append({"name": "suite", "file": "", "line": 0,
                             "message": "vitest reported failures (parsed from summary)"})
    elif "no test" in proc_out.lower() or "Failed to load" in proc_out:
        res.failed = 1
        res.failures.append({"name": "suite", "file": "", "line": 0,
                             "message": "vitest collected no tests / suite failed to load"})
    else:
        res.note = "vitest produced no parseable report"
        res.failed = 1   # never silently pass when we can't read the result
        res.failures.append({"name": "suite", "file": "", "line": 0,
                             "message": "vitest ran but no report could be read"})
    return res


def _parse_vitest(data: dict, res: TestResult):
    # vitest JSON: { testResults: [ { name(file), assertionResults: [ {status, title, failureMessages, location} ] } ] }
    for tr in data.get("testResults", []):
        file_ = tr.get("name", "")
        for a in tr.get("assertionResults", []):
            status = a.get("status")
            if status == "passed":
                res.passed += 1
            elif status == "skipped" or status == "pending":
                res.skipped += 1
            elif status == "failed":
                res.failed += 1
                loc = a.get("location") or {}
                msg = " ".join(a.get("failureMessages", []) or [])[:300] or "assertion failed"
                res.failures.append({
                    "name": a.get("title", "test"),
                    "file": file_,
                    "line": loc.get("line", 0) or 0,
                    "message": re.sub(r"\x1b\[[0-9;]*m", "", msg),  # strip ANSI
                })
    # top-level totals if present
    res.failed = data.get("numFailedTests", res.failed)
    res.passed = data.get("numPassedTests", res.passed)

    failed_suites = data.get("numFailedTestSuites", 0)
    if failed_suites and res.failed == 0 and res.passed == 0:
        res.failed = failed_suites
        msg = "test suite failed to load (missing dependency or import error)"
        for tr in data.get("testResults", []):
            m = tr.get("message") or ""
            if m:
                msg = re.sub(r"\x1b\[[0-9;]*m", "", m)[:300]
                break
        res.failures.append({"name": "suite", "file":
                             (data.get("testResults") or [{}])[0].get("name", ""),
                             "line": 0, "message": msg})


# ── Failure → diagnostician error string ──────────────────────────────────────

def failures_to_error_strings(result: TestResult, task_dir: str) -> list:
    """
    Convert each test failure into a located error string shaped so
    diagnostician.normalize() can derive a signature and read a code window.
    A test failure is high-signal: it names the asserted behavior that broke.
    """
    out = []
    for f in result.failures:
        file_ = f.get("file", "")
        line = f.get("line", 0)
        loc = f'  File "{file_}", line {line}' if file_ else ""
        msg = f.get("message", "test failed")
        out.append(
            f"TestFailure ({result.framework}): {f.get('name','test')} — {msg}\n{loc}"
        )
    return out


def summarize(result: TestResult) -> str:
    if not result.ran:
        return f"[{result.framework}] not run ({result.note})"
    return (f"[{result.framework}] {result.passed} passed, {result.failed} failed, "
            f"{result.skipped} skipped")