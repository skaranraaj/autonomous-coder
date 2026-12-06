"""
feature_check.py — Verify each detected feature's required logic actually exists
in the file class that should own it. Catches the "you asked for file upload but
there's no upload handler" class of LOGIC error that the browser score only sees
as a vague low number.

Two separated concerns:

  1. derive_feature_requirements(features, llm)  — the AGENT side. Requirements
     are NOT hardcoded: a small dedicated requirements agent (or the architect/
     researcher) produces checkable signals per feature. Cached as skills, so
     each feature's requirements are authored ONCE and replayed free thereafter.

  2. feature_check(task_dir, requirements)       — the VERIFIER side. Pure,
     deterministic, zero-LLM. Tests each requirement's signals against the right
     file class and emits synthetic-error strings for gaps. Those strings are
     shaped like errors (header "FeatureGap" + a file hint) so they feed straight
     into diagnose_and_fix() via the same capture path as every other error.

A missing feature is therefore just another error class: it gets a signature, a
root-cause pass (which reads all files to decide WHERE the feature belongs), a
verified fix, and a learned fixer — no parallel system.
"""

import os
import re
import json
from typing import Optional

import research_agent as RA   # read_skill, write_skill, _slug, _as_float


# ── Requirements agent (cached; researcher/architect-sourced) ─────────────────

_REQ_SYSTEM = (
    "You define how to VERIFY that a software feature is actually implemented.\n"
    "For the given feature, output checkable signals per layer. Respond ONLY with "
    "JSON, no prose, no fences:\n"
    "{\n"
    '  "requirements": [\n'
    '    {"layer": "backend"|"frontend",\n'
    '     "signals": ["literal code substring or simple alternation a|b that must appear"],\n'
    '     "desc": "what this proves, one short phrase"}\n'
    "  ]\n"
    "}\n"
    "Rules:\n"
    "- signals are matched case-insensitively against source; prefer concrete code "
    "tokens (e.g. 'request.files', 'INSERT INTO', 'type=\"file\"', '@app.route').\n"
    "- 1-3 requirements per feature, each with 1-3 signals. Keep it minimal and "
    "high-precision: a signal must be something that is genuinely PRESENT when the "
    "feature works and ABSENT when it's missing.\n"
    "- backend = Python/Flask files; frontend = JSX/JS/HTML files."
)


def _req_skill_name(feature: str) -> str:
    return f"feature_req_{RA._slug(feature)}"


def derive_feature_requirements(features: list, llm,
                                provided: Optional[dict] = None) -> dict:
    """
    Return {feature: [ {layer, signals, desc}, ... ]}.

    `provided` lets the architect/researcher inject requirements directly (e.g.
    emitted at plan time); anything not provided is looked up in the knowledge
    base, and only a genuine cache miss costs one small LLM call — then it's
    stored and free forever after.
    """
    provided = provided or {}
    out: dict = {}

    for feature in features:
        # 1. Directly provided by the calling agent (architect/researcher)
        if feature in provided and provided[feature]:
            reqs = provided[feature]
            _store_requirements(feature, reqs)
            out[feature] = reqs
            print(f"[feature-req] {feature}: provided by agent ({len(reqs)} reqs)")
            continue

        # 2. Cache (0 tokens)
        skill = RA.read_skill(_req_skill_name(feature), "features")
        cached = _parse_requirements(skill) if skill else None
        if cached:
            print(f"[feature-req] {feature}: cache hit ({len(cached)} reqs)")
            out[feature] = cached
            continue

        # 3. Author once (1 small LLM call), verify shape, store
        if llm is None:
            continue
        reqs = _author_requirements(feature, llm)
        if reqs:
            _store_requirements(feature, reqs)
            out[feature] = reqs
            print(f"[feature-req] {feature}: authored ({len(reqs)} reqs)")

    return out


def _author_requirements(feature: str, llm) -> list:
    from langchain_core.messages import HumanMessage, SystemMessage
    try:
        r = llm.invoke([SystemMessage(content=_REQ_SYSTEM),
                        HumanMessage(content=f"Feature: {feature}")])
        raw = re.sub(r"^```(?:json)?\s*", "", r.content.strip())
        raw = re.sub(r"\s*```$", "", raw).strip()
        data = json.loads(raw)
        reqs = data.get("requirements", [])
        # validate shape; drop anything malformed
        clean = []
        for req in reqs:
            if isinstance(req, dict) and req.get("layer") in ("backend", "frontend") \
               and isinstance(req.get("signals"), list) and req["signals"]:
                clean.append({"layer": req["layer"],
                              "signals": [str(s) for s in req["signals"]][:3],
                              "desc": str(req.get("desc", feature))})
        return clean[:3]
    except Exception as e:
        print(f"[feature-req] author failed for {feature}: {e}")
        return []


def _store_requirements(feature: str, reqs: list):
    RA.write_skill(_req_skill_name(feature), "features", {
        "description":    f"Verification requirements for feature '{feature}'",
        "implementation": json.dumps({"requirements": reqs}, indent=2),
        "test":           "",
        "gotchas":        "Auto-derived feature verification signals.",
        "tags":           ["feature-req", feature],
        "lang":           "json",
        "verified":       True,
        "sandbox":        "skipped",
        "quality":        0.7,
        "relations":      f"- feature: {feature}",
        "fixer_kind":     "none",
        "fixer_code":     "",
    })


def _parse_requirements(skill: dict) -> list:
    try:
        impl = skill.get("implementation", "") or skill.get("code", "")
        impl = re.sub(r"^```[\w]*\n", "", impl.strip())
        impl = re.sub(r"\n```$", "", impl).strip()
        if not impl.startswith("{"):
            return []
        return json.loads(impl).get("requirements", [])
    except Exception:
        return []


# ── Verifier (deterministic, zero-LLM) ────────────────────────────────────────

def _is_test_file(fn: str) -> bool:
    """A dedicated test file — must NOT count as app code, and its presence is
    how 'testing' features are verified (separate files, never tests inlined
    into app.py)."""
    low = fn.lower()
    return (low.startswith("test_") or low.endswith("_test.py")
            or ".test." in low or ".spec." in low
            or low.endswith("test.jsx") or low.endswith("test.js")
            or low.endswith("test.tsx"))


def _read_layer(task_dir: str, layer: str) -> tuple[str, str]:
    """Concatenate APPLICATION source for a layer (test files EXCLUDED, so a
    unittest class inlined into app.py never satisfies a feature signal)."""
    exts = (".py",) if layer == "backend" else (".jsx", ".tsx", ".js", ".html")
    skip = ("node_modules", ".managed_env", ".sandbox_env", ".git", ".specify")
    blobs, rep = [], ""
    for root, _dirs, files in os.walk(task_dir):
        if any(s in root for s in skip):
            continue
        for fn in files:
            if fn.endswith(exts) and "_probe" not in fn and not _is_test_file(fn):
                p = os.path.join(root, fn)
                try:
                    blobs.append(open(p, encoding="utf-8", errors="replace").read())
                    if not rep:
                        rep = os.path.relpath(p, task_dir)
                except Exception:
                    pass
    return "\n".join(blobs), rep


def _has_test_files(task_dir: str, layer: str) -> bool:
    """True if at least one dedicated test file exists for this layer."""
    exts = (".py",) if layer == "backend" else (".jsx", ".tsx", ".js")
    skip = ("node_modules", ".managed_env", ".sandbox_env", ".git", ".specify")
    for root, _dirs, files in os.walk(task_dir):
        if any(s in root for s in skip):
            continue
        for fn in files:
            if fn.endswith(exts) and _is_test_file(fn):
                return True
    return False


def _signal_present(signal: str, hay: str) -> bool:
    """Match a signal: try as regex (supports 'a|b'); fall back to substring."""
    try:
        if re.search(signal, hay, re.IGNORECASE):
            return True
    except re.error:
        pass
    return signal.lower() in hay.lower()


def feature_check(task_dir: str, requirements: dict) -> list:
    """
    Verify each requirement's signals exist in the right layer. Pure + zero-LLM.
    Returns a list of synthetic-error strings (one per gap), each shaped so
    diagnose_and_fix()/normalize() can route it:

      'FeatureGap: feature <f> requires <desc> in the <layer> but it is missing.
       File: <representative file in that layer>'
    """
    if not requirements:
        return []

    backend_text, backend_rep = _read_layer(task_dir, "backend")
    frontend_text, frontend_rep = _read_layer(task_dir, "frontend")

    gaps = []
    for feature, reqs in requirements.items():
        # Testing features are verified by SEPARATE test-file existence — never
        # by signals inside app code. Stops a fixer from satisfying "tests exist"
        # by jamming a unittest class into app.py (which destroys the app).
        if "test" in feature.lower():
            for req in reqs:
                layer = req.get("layer", "backend")
                if _has_test_files(task_dir, layer):
                    continue
                tf = ("tests/test_app.py" if layer == "backend"
                      else "src/__tests__/App.test.jsx")
                gaps.append(
                    f'FeatureGapTest: feature "{feature}" needs {layer} tests in a '
                    f'SEPARATE new file ({tf}). Create that file ONLY — do NOT modify '
                    f'app.py or any application file. File "{tf}", line 1'
                )
                print(f"[feature-check] TEST GAP: {feature} ({layer}) → needs {tf}")
            continue

        for req in reqs:
            layer = req.get("layer", "backend")
            hay = backend_text if layer == "backend" else frontend_text
            rep = backend_rep if layer == "backend" else frontend_rep
            signals = req.get("signals", [])
            if signals and not any(_signal_present(s, hay) for s in signals):
                desc = req.get("desc", feature)
                hint = rep or ("app.py" if layer == "backend" else "src/App.jsx")
                gap = (f'FeatureGap: feature "{feature}" requires {desc} in the '
                       f'{layer} but it is missing. File "{hint}", line 1')
                gaps.append(gap)
                print(f"[feature-check] GAP: {feature} → {desc} ({layer})")

    if not gaps:
        print(f"[feature-check] all {len(requirements)} feature(s) satisfied")
    return gaps

# ── Test-case authoring (cached, mirrors derive_feature_requirements) ─────────

_TESTCASE_SYSTEM = (
    "You define ACCEPTANCE TESTS for a software feature. Output concrete, "
    "executable test intentions per layer. Respond ONLY with JSON, no prose, no "
    "fences:\n"
    "{\n"
    '  "tests": [\n'
    '    {"layer": "backend"|"frontend",\n'
    '     "name": "snake_case_test_name",\n'
    '     "intent": "one precise sentence: given X, when Y, assert Z",\n'
    '     "framework": "pytest"|"hypothesis"|"vitest"}\n'
    "  ]\n"
    "}\n"
    "Rules:\n"
    "- GROUND every intent in the provided API CONTRACT. Assert the exact status "
    "codes, paths, methods, and response shapes the contract specifies — do NOT "
    "invent values. If the contract says POST /api/items -> 201, assert 201, not 200.\n"
    "- Prefer INVARIANTS over hardcoded expected values where possible, using "
    "framework 'hypothesis' (a pytest plugin). Invariants are behavioral and hard "
    "to author wrongly: e.g. 'any item created then fetched returns unchanged', "
    "'list length increases by exactly 1 after one create', 'no valid input yields "
    "a 5xx'. Use 'hypothesis' for these; use plain 'pytest' for a specific "
    "contract-cited case; use 'vitest' for frontend rendering/behavior.\n"
    "- 1-3 tests per feature, each asserting one observable behavior.\n"
    "- backend tests hit FastAPI via TestClient and read DATABASE_URL from env "
    "(never hardcode a DB). frontend tests read import.meta.env.VITE_API_BASE "
    "(never hardcode localhost).\n"
    "- Tests and the app are authored from DIFFERENT sources (tests from the "
    "contract, app from the plan) so a mismatch surfaces as a failure rather than "
    "a shared blind spot. Assert what the CONTRACT promises, not what you'd guess."
)


def _tc_skill_name(feature: str) -> str:
    return f"feature_tests_{RA._slug(feature)}"

def derive_test_cases(features: list, llm, provided: Optional[dict] = None,
                      api_contract: Optional[list] = None) -> dict:
    """
    Return {feature: [ {layer, name, intent, framework}, ... ]}.

    Same economics as derive_feature_requirements: architect/researcher may inject
    via `provided`; otherwise cache-first, author-once-on-miss, store, replay free.
    These specs drive the generator to PRODUCE test files; test_runner.py RUNS them.

    api_contract (list of {path, method, ...}) grounds the authored intents so
    assertions cite contract values (status codes, shapes) instead of guesses —
    the main defense against the model authoring a wrong test.
    """
    provided = provided or {}
    contract_text = _format_contract(api_contract) if api_contract else ""
    out: dict = {}
    for feature in features:
        if feature in provided and provided[feature]:
            tcs = provided[feature]
            _store_test_cases(feature, tcs)
            out[feature] = tcs
            print(f"[test-cases] {feature}: provided by agent ({len(tcs)})")
            continue

        skill = RA.read_skill(_tc_skill_name(feature), "features")
        cached = _parse_test_cases(skill) if skill else None
        if cached:
            print(f"[test-cases] {feature}: cache hit ({len(cached)})")
            out[feature] = cached
            continue

        if llm is None:
            continue
        tcs = _author_test_cases(feature, llm, contract_text)
        if tcs:
            _store_test_cases(feature, tcs)
            out[feature] = tcs
            print(f"[test-cases] {feature}: authored ({len(tcs)})")
    return out


def _format_contract(api_contract: list) -> str:
    """Compact contract view for the authoring prompt."""
    lines = []
    for ep in api_contract or []:
        if isinstance(ep, dict):
            path = ep.get("path", "")
            method = ep.get("method", "GET")
            status = ep.get("status", ep.get("returns", ""))
            shape = ep.get("response", ep.get("shape", ""))
            lines.append(f"- {method} {path} -> {status} {shape}".rstrip())
    return "\n".join(lines)

def _author_test_cases(feature: str, llm, contract_text: str = "") -> list:
    from langchain_core.messages import HumanMessage, SystemMessage
    user = f"Feature: {feature}"
    if contract_text:
        user += (f"\n\nAPI CONTRACT (assert exactly these — do not invent values):\n"
                 f"{contract_text}")
    try:
        r = llm.invoke([SystemMessage(content=_TESTCASE_SYSTEM),
                        HumanMessage(content=user)])
        raw = re.sub(r"^```(?:json)?\s*", "", r.content.strip())
        raw = re.sub(r"\s*```$", "", raw).strip()
        data = json.loads(raw)
        clean = []
        for t in data.get("tests", []):
            if isinstance(t, dict) and t.get("layer") in ("backend", "frontend") \
               and t.get("intent"):
                fw = t.get("framework")
                if fw not in ("pytest", "hypothesis", "vitest"):
                    fw = "pytest" if t["layer"] == "backend" else "vitest"
                if fw == "hypothesis" and t["layer"] != "backend":
                    fw = "vitest"
                clean.append({
                    "layer": t["layer"],
                    "name": RA._slug(t.get("name", feature)),
                    "intent": str(t["intent"]),
                    "framework": fw,
                })
        return clean[:3]
    except Exception as e:
        print(f"[test-cases] author failed for {feature}: {e}")
        return []
    
def _store_test_cases(feature: str, tcs: list):
    RA.write_skill(_tc_skill_name(feature), "features", {
        "description":    f"Acceptance test cases for feature '{feature}'",
        "implementation": json.dumps({"tests": tcs}, indent=2),
        "test":           "", "gotchas": "Auto-derived acceptance tests.",
        "tags":           ["feature-tests", feature],
        "lang":           "json", "verified": True, "sandbox": "skipped",
        "quality":        0.7, "relations": f"- feature: {feature}",
        "fixer_kind":     "none", "fixer_code": "",
    })


def _parse_test_cases(skill: dict) -> list:
    try:
        impl = skill.get("implementation", "") or skill.get("code", "")
        impl = re.sub(r"^```[\w]*\n", "", impl.strip())
        impl = re.sub(r"\n```$", "", impl).strip()
        return json.loads(impl).get("tests", []) if impl.startswith("{") else []
    except Exception:
        return []