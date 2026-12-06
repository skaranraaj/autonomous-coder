"""
feature_manifest.py — the durable, traceable source of truth for what the app
MUST do and whether each requirement is actually satisfied.

Why this exists: features currently flow through memory (_active[sid]["features"])
and get checked, but the results are ephemeral (log lines, then gone). This turns
three in-memory mechanisms — detect_features, feature_check, derive_test_cases —
into ONE inspectable artifact on disk (.feature_manifest.json) that:

  1. makes the build traceable — at any point you can see which features are
     present / missing / escalated / tested / failing, and WHAT satisfies each;
  2. serves as the contract SOURCE OF TRUTH (intent lives here, NOT in the
     generated backend — the correction from the contract-first simulation);
  3. drives the test stage — each feature row points to its acceptance specs, so
     wiring test_runner becomes "run each feature's tests, update its status".

Status vocabulary per requirement:
  pending   — not yet checked
  present   — feature_check found its signal / file
  missing   — gap detected, not yet fixed
  fixed     — a gap was filled by a fix (deterministic or LLM)
  escalated — auto-fix exhausted, needs human
Test status per feature:
  untested | passing | failing | error
"""
import os, json, time
from dataclasses import dataclass, field, asdict

MANIFEST_NAME = ".feature_manifest.json"


def _path(task_dir: str) -> str:
    return os.path.join(task_dir, MANIFEST_NAME)


@dataclass
class Requirement:
    desc: str
    layer: str = "backend"            # backend | frontend
    signals: list = field(default_factory=list)
    status: str = "pending"           # pending|present|missing|fixed|escalated
    satisfied_by: str = ""            # route/component/file that satisfies it
    note: str = ""


@dataclass
class FeatureEntry:
    name: str
    requirements: list = field(default_factory=list)   # list[Requirement]
    test_specs: list = field(default_factory=list)     # acceptance specs (from derive_test_cases)
    test_status: str = "untested"     # untested|passing|failing|error
    test_detail: str = ""
    updated_at: float = field(default_factory=time.time)

    @property
    def is_complete(self) -> bool:
        reqs_ok = all(r.get("status") in ("present", "fixed")
                      for r in self.requirements) if self.requirements else False
        tests_ok = self.test_status in ("passing", "untested")
        return reqs_ok and tests_ok


def init_manifest(task_dir: str, features: list, requirements: dict,
                  test_specs: dict | None = None) -> dict:
    """Create (or rebuild) the manifest from detected features + their derived
    requirements. `requirements` is {feature: [req_dict,...]} as feature_check
    consumes; `test_specs` is the optional {feature: [spec,...]} from
    derive_test_cases."""
    test_specs = test_specs or {}
    manifest = {"created_at": time.time(), "features": {}}
    for feat in features:
        reqs = []
        for r in requirements.get(feat, []):
            reqs.append(asdict(Requirement(
                desc=r.get("desc", feat),
                layer=r.get("layer", "backend"),
                signals=r.get("signals", []),
            )))
        entry = FeatureEntry(name=feat, requirements=reqs,
                             test_specs=test_specs.get(feat, []))
        manifest["features"][feat] = asdict(entry)
    _write(task_dir, manifest)
    return manifest


def load_manifest(task_dir: str) -> dict:
    try:
        return json.load(open(_path(task_dir), encoding="utf-8"))
    except Exception:
        return {"features": {}}


def _write(task_dir: str, manifest: dict):
    try:
        json.dump(manifest, open(_path(task_dir), "w", encoding="utf-8"), indent=2)
    except Exception as e:
        print(f"[manifest] write failed: {e}")


def mark_requirement(task_dir: str, feature: str, desc_substr: str, status: str,
                     satisfied_by: str = "", note: str = ""):
    """Update the status of a requirement (matched by feature + a substring of
    its desc). Called by feature_check / the fix loop as it resolves gaps."""
    m = load_manifest(task_dir)
    feat = m.get("features", {}).get(feature)
    if not feat:
        return
    for r in feat.get("requirements", []):
        if desc_substr.lower() in r.get("desc", "").lower():
            r["status"] = status
            if satisfied_by:
                r["satisfied_by"] = satisfied_by
            if note:
                r["note"] = note
    feat["updated_at"] = time.time()
    _write(task_dir, m)


def mark_all_present(task_dir: str, feature: str, layer: str | None = None):
    """Mark every (optionally layer-scoped) requirement of a feature present —
    used when feature_check finds no gap for that feature/layer."""
    m = load_manifest(task_dir)
    feat = m.get("features", {}).get(feature)
    if not feat:
        return
    for r in feat.get("requirements", []):
        if layer is None or r.get("layer") == layer:
            if r.get("status") == "pending":
                r["status"] = "present"
    feat["updated_at"] = time.time()
    _write(task_dir, m)


def record_gap(task_dir: str, feature: str, desc_substr: str,
               escalated: bool = False):
    """A gap was detected (or escalated) for a feature requirement."""
    mark_requirement(task_dir, feature, desc_substr,
                     "escalated" if escalated else "missing")


def record_fix(task_dir: str, feature: str, desc_substr: str, satisfied_by: str = ""):
    """A previously-missing requirement was filled by a fix."""
    mark_requirement(task_dir, feature, desc_substr, "fixed", satisfied_by)


def set_test_specs(task_dir: str, feature: str, specs: list):
    m = load_manifest(task_dir)
    feat = m.get("features", {}).get(feature)
    if feat:
        feat["test_specs"] = specs
        _write(task_dir, m)


def record_test_result(task_dir: str, feature: str, status: str, detail: str = ""):
    """status: passing|failing|error. Called after test_runner runs."""
    m = load_manifest(task_dir)
    feat = m.get("features", {}).get(feature)
    if feat:
        feat["test_status"] = status
        feat["test_detail"] = detail[:500]
        feat["updated_at"] = time.time()
        _write(task_dir, m)


def summary(task_dir: str) -> dict:
    """Roll-up for the UI / supervisor: counts + the list of incomplete items."""
    m = load_manifest(task_dir)
    feats = m.get("features", {})
    total = len(feats)
    complete, gaps, escalated, failing = 0, [], [], []
    for name, f in feats.items():
        reqs = f.get("requirements", [])
        statuses = [r.get("status") for r in reqs]
        if any(s == "escalated" for s in statuses):
            escalated.append(name)
        if any(s == "missing" for s in statuses):
            gaps.append(name)
        if f.get("test_status") == "failing":
            failing.append(name)
        reqs_ok = reqs and all(s in ("present", "fixed") for s in statuses)
        tests_ok = f.get("test_status") in ("passing", "untested")
        if reqs_ok and tests_ok:
            complete += 1
    return {
        "total": total, "complete": complete,
        "gaps": gaps, "escalated": escalated, "failing_tests": failing,
        "all_done": (total > 0 and complete == total
                     and not gaps and not escalated and not failing),
    }


def render_markdown(task_dir: str) -> str:
    """Human-readable todo.md-style view of the manifest (for the UI / logs)."""
    m = load_manifest(task_dir)
    icon = {"present": "✓", "fixed": "✓", "missing": "✗",
            "escalated": "⚠", "pending": "·"}
    ticon = {"passing": "✓", "failing": "✗", "error": "⚠", "untested": "·"}
    lines = ["# Feature Manifest", ""]
    for name, f in m.get("features", {}).items():
        lines.append(f"## {name}  (tests: {ticon.get(f.get('test_status'),'·')} "
                     f"{f.get('test_status','untested')})")
        for r in f.get("requirements", []):
            sat = f" → {r['satisfied_by']}" if r.get("satisfied_by") else ""
            lines.append(f"- [{icon.get(r.get('status'),'·')}] "
                         f"({r.get('layer')}) {r.get('desc')}{sat}")
        lines.append("")
    s = summary(task_dir)
    lines.append(f"**{s['complete']}/{s['total']} complete** · "
                 f"gaps: {s['gaps'] or 'none'} · escalated: {s['escalated'] or 'none'}")
    return "\n".join(lines)