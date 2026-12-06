"""
capability_registry.py — Typed registry of executable capabilities, built on the
SAME knowledge store as skills/fixers (research_agent skill.md files). This is not
a parallel storage system: a capability is persisted as a skill.md under the
"capabilities" category, and a registered error-fixer is just a capability with
kind="transform". One source of truth, one dedup path, one quality-decay.

Lifecycle of a self-built capability:

  1. PROPOSE   — orchestrator hits a task with no matching capability.
  2. GENERATE  — the existing coder pipeline authors a handler (function body or
                 an ordered step sequence). NOT executed for real yet.
  3. OBSERVE   — handler runs in an evidence-capturing dry/observed mode:
                 screenshots and/or a step log (and optionally a video) are
                 recorded via browser_agent's Playwright.
  4. APPROVE   — the human reviews the evidence. Only on explicit approval does
                 verified=True and the capability become invocable autonomously.
  5. INVOKE    — thereafter it is a deterministic call. Zero generation tokens.
                 If it has external side-effects, it STILL routes through a human
                 confirm at invocation time (per requires_confirmation).

Safety model (do not weaken):
  • side_effects classify what the capability touches. Anything in
    SENSITIVE_EFFECTS forces requires_confirmation=True permanently, regardless
    of how the capability was generated or what it claims.
  • verified gates AUTONOMOUS use. An unverified capability can only run in
    OBSERVE mode to produce evidence — never as a real action.
  • Generation can be automatic for workspace-only effects (e.g. make a pptx in
    the outputs dir). It must NEVER auto-register-and-run a capability with a
    sensitive effect without human approval of the evidence first.
"""

import os
import re
import json
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional, Callable

import research_agent as RA   # write_skill, read_skill, search_skills, _slug

# Effects that ALWAYS require a human confirm at invocation, and always require
# evidence-approval before the capability is trusted at all.
SENSITIVE_EFFECTS = {
    "network",                 # sends data off-machine
    "credentials",             # reads/uses secrets, tokens, passwords
    "fs_write_outside_workspace",
    "send_message",            # email / chat / DM / SMS
    "publish",                 # posts public content
    "install_software",        # downloads/executes installers
    "financial",               # any money/asset movement
    "delete",                  # destructive
    "system_settings",
}

# Effects considered safe to generate-and-run end-to-end (still logged).
WORKSPACE_EFFECTS = {"fs_write", "compute", "read_workspace", "transform"}

# The ASSIST-ONLY tier — strictly above sensitive. A capability touching any of   ← NEW BLOCK
# these can be PREPARED (scaffold the official, audited path) but can NEVER be
# auto-verified for autonomous use. It always hands off to a human with a
# "review before going live" flag. The agent does not certify it as safe.
#   payment  — money movement / card data (Stripe Checkout glue only, never PAN)
#   auth     — session/identity security (use audited libs, human-review)
#   pii      — handling real customer personal data
CERTIFY_REQUIRED_EFFECTS = {"payment", "auth", "pii"}

CAP_CATEGORY = "capabilities"
EVIDENCE_DIR = Path("knowledge") / "evidence"
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)


# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class Capability:
    name: str
    description: str                      # ONE line — all the orchestrator LLM sees
    spec_schema: dict = field(default_factory=dict)   # JSON schema for the input
    handler_code: str = ""                # python: def run(spec: dict) -> dict
    kind: str = "function"                # function | step_sequence | transform
    steps: list = field(default_factory=list)          # for step_sequence
    side_effects: list = field(default_factory=list)
    requires_confirmation: bool = True
    certify_required: bool = False        # assist-only: can prepare, NEVER auto-verify      
    verified: bool = False                # True ONLY after human approves evidence
    evidence: list = field(default_factory=list)        # screenshot/video/log paths
    quality: float = 0.5
    created_at: float = field(default_factory=time.time)

    def is_sensitive(self) -> bool:
        return any(e in SENSITIVE_EFFECTS for e in self.side_effects)

    def is_certify_required(self) -> bool:                                       # ← NEW METHOD
        return any(e in CERTIFY_REQUIRED_EFFECTS for e in self.side_effects)

    def enforce_safety(self):
        """Re-assert all safety invariants. Idempotent. Called on every load/save.
        Sensitive → must confirm at invoke. Assist-only → must confirm AND can
        never be auto-verified (the agent prepares but does not certify)."""
        if self.is_sensitive():
            self.requires_confirmation = True
        if self.is_certify_required():                                           # ← NEW BRANCH
            self.certify_required = True
            self.requires_confirmation = True
            # Assist-only can never be marked verified-for-autonomous-use. Human
            # review is mandatory; the flag means "prepared, not certified safe".
            self.verified = False


# ── Persistence (reuses research_agent skill.md storage) ──────────────────────

def _cap_to_skill_data(cap: Capability) -> dict:
    """Serialize a Capability into the skill.md schema. handler_code/steps/schema
    live in JSON inside the implementation block so they round-trip intact."""
    payload = {
        "kind": cap.kind,
        "spec_schema": cap.spec_schema,
        "handler_code": cap.handler_code,
        "steps": cap.steps,
        "side_effects": cap.side_effects,
        "requires_confirmation": cap.requires_confirmation,
        "certify_required": cap.certify_required,        
        "verified": cap.verified,
        "evidence": cap.evidence,
    }
    return {
        "description":    cap.description,
        "implementation": json.dumps(payload, indent=2),
        "test":           "",
        "gotchas":        f"side_effects={cap.side_effects}; sensitive={cap.is_sensitive()}",
        "tags":           ["capability", cap.kind] + cap.side_effects,
        "lang":           "json",
        "verified":       cap.verified,
        "sandbox":        "pass" if cap.verified else "skipped",
        "quality":        cap.quality,
        "relations":      f"- kind: {cap.kind}",
        "fixer_kind":     "transform" if cap.kind == "transform" else "none",
        "fixer_code":     cap.handler_code if cap.kind == "transform" else "",
    }


def _skill_to_cap(skill: dict) -> Optional[Capability]:
    try:
        impl = skill.get("implementation", "") or skill.get("code", "")
        # implementation may be fenced; strip a leading ```json
        impl = re.sub(r"^```[\w]*\n", "", impl.strip())
        impl = re.sub(r"\n```$", "", impl).strip()
        payload = json.loads(impl) if impl.startswith("{") else {}
    except Exception:
        payload = {}
    cap = Capability(
        name=skill.get("name", ""),
        description=skill.get("description", ""),
        spec_schema=payload.get("spec_schema", {}),
        handler_code=payload.get("handler_code", ""),
        kind=payload.get("kind", "function"),
        steps=payload.get("steps", []),
        side_effects=payload.get("side_effects", []),
        requires_confirmation=payload.get("requires_confirmation", True),
        certify_required=payload.get("certify_required", False),          
        verified=(str(payload.get("verified", skill.get("verified"))).lower() == "true"),
        evidence=payload.get("evidence", []),
        quality=RA._as_float(skill.get("quality"), 0.5),
    )
    cap.enforce_safety()
    return cap


def save_capability(cap: Capability):
    cap.enforce_safety()
    RA.write_skill(cap.name, CAP_CATEGORY, _cap_to_skill_data(cap))
    print(f"[capability] saved {cap.name} (verified={cap.verified}, "
          f"sensitive={cap.is_sensitive()})")


def get_capability(name: str) -> Optional[Capability]:
    skill = RA.read_skill(name, CAP_CATEGORY)
    return _skill_to_cap(skill) if skill else None


def list_capabilities(verified_only: bool = False) -> list[Capability]:
    """Lightweight listing for the orchestrator — descriptions only at call sites."""
    caps = []
    for skill in RA.search_skills("capability", top_k=50):
        cap = _skill_to_cap(skill)
        if cap and (not verified_only or cap.verified):
            caps.append(cap)
    return caps


def registry_digest(verified_only: bool = True) -> str:
    """The ONLY thing the orchestrator LLM sees to route: name + one-line desc.
    Keeps routing context tiny no matter how many capabilities exist."""
    lines = []
    for cap in list_capabilities(verified_only=verified_only):
        flag = " [confirm]" if cap.requires_confirmation else ""
        lines.append(f"- {cap.name}: {cap.description}{flag}")
    return "\n".join(lines) if lines else "(no capabilities registered)"


# ── Selection (cheap: name + 1-line desc only) ────────────────────────────────

def find_capability(task: str, top_k: int = 3) -> list[Capability]:
    """Zero-LLM candidate lookup via the existing TF-IDF/keyword skill index."""
    out = []
    for skill in RA.search_skills(task, top_k=top_k * 2):
        cap = _skill_to_cap(skill)
        if cap and "capability" in str(skill.get("tags", "")):
            out.append(cap)
        if len(out) >= top_k:
            break
    return out


# ── Execution ─────────────────────────────────────────────────────────────────

def _exec_function(cap: Capability, spec: dict, observe: bool) -> dict:
    """Run a function-kind capability. handler_code defines run(spec)->dict."""
    ns: dict = {}
    g = {"re": re, "os": os, "json": json, "time": time, "OBSERVE": observe}
    try:
        exec(cap.handler_code, g, ns)
        fn = ns.get("run")
        if not callable(fn):
            return {"ok": False, "error": "handler defines no run(spec)"}
        result = fn(spec)
        return {"ok": True, "result": result}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def invoke(cap_name: str, spec: dict,
           confirm_cb: Optional[Callable[[Capability, dict], bool]] = None,
           observe: bool = False) -> dict:
    """
    Invoke a registered capability.

      • Unverified capability → refused for real use; only OBSERVE mode allowed
        (which is how evidence is produced in the promotion flow).
      • requires_confirmation → confirm_cb(cap, spec) must return True first.
        With no confirm_cb provided, a confirmation-required capability is
        refused (fail-closed).
    """
    cap = get_capability(cap_name)
    if not cap:
        return {"ok": False, "error": f"no capability '{cap_name}'"}

    cap.enforce_safety()

    if not cap.verified and not observe:
        return {"ok": False, "error": "capability not verified — run OBSERVE first, "
                                      "then get human approval"}

    if cap.requires_confirmation and not observe:
        if confirm_cb is None or not confirm_cb(cap, spec):
            return {"ok": False, "error": "confirmation required and not granted"}

    if cap.kind in ("function", "transform"):
        return _exec_function(cap, spec, observe)
    if cap.kind == "step_sequence":
        # Steps are descriptive; a real executor would map each to a sub-capability.
        return {"ok": True, "result": {"steps": cap.steps, "observe": observe}}
    return {"ok": False, "error": f"unknown kind {cap.kind}"}


# ── Evidence capture (reuses browser_agent's Playwright when relevant) ─────────

def capture_evidence(cap: Capability, spec: dict,
                     screenshot_urls: Optional[list] = None) -> list[str]:
    """
    Run the capability in OBSERVE mode and collect evidence for human review.
    Returns a list of artifact paths (screenshots, a step log, optional video).

    For UI-producing capabilities, pass screenshot_urls to grab page shots via
    Playwright (same dependency browser_agent already uses). For headless/file
    capabilities, the step log + produced-file paths are the evidence.
    """
    stamp = time.strftime("%Y%m%d_%H%M%S")
    run_dir = EVIDENCE_DIR / f"{RA._slug(cap.name)}_{stamp}_{uuid.uuid4().hex[:6]}"
    run_dir.mkdir(parents=True, exist_ok=True)
    artifacts: list[str] = []

    # 1. Observed execution → step log
    result = invoke(cap.name, spec, observe=True)
    log_path = run_dir / "run_log.json"
    log_path.write_text(json.dumps({"spec": spec, "result": result}, indent=2,
                                   default=str), encoding="utf-8")
    artifacts.append(str(log_path))

    # 2. Optional UI screenshots
    if screenshot_urls:
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                br = p.chromium.launch(headless=True)
                page = br.new_page()
                for i, url in enumerate(screenshot_urls):
                    try:
                        page.goto(url, timeout=15000, wait_until="networkidle")
                        shot = run_dir / f"shot_{i}.png"
                        page.screenshot(path=str(shot), full_page=True)
                        artifacts.append(str(shot))
                    except Exception as e:
                        print(f"[capability] screenshot {url} failed: {e}")
                br.close()
        except Exception as e:
            print(f"[capability] evidence screenshots unavailable: {e}")

    return artifacts


# ── Promotion flow ────────────────────────────────────────────────────────────

def propose_capability(name: str, description: str, handler_code: str,
                       spec_schema: dict, side_effects: list,
                       kind: str = "function", steps: Optional[list] = None) -> Capability:
    """Register an UNVERIFIED capability. Safe to call after pipeline-generation.
    It cannot be invoked for real until approve_capability() runs."""
    cap = Capability(
        name=name, description=description, handler_code=handler_code,
        spec_schema=spec_schema, side_effects=side_effects or [],
        kind=kind, steps=steps or [], verified=False,
    )
    cap.enforce_safety()
    save_capability(cap)
    return cap


def request_approval(cap: Capability, spec: dict,
                     screenshot_urls: Optional[list] = None) -> dict:
    """
    Produce evidence and return a review packet for the human. Does NOT verify.
    The caller surfaces evidence to the user (the chat UI can render the
    screenshots/log) and then calls approve_capability() on a yes.
    """
    artifacts = capture_evidence(cap, spec, screenshot_urls)
    cap.evidence = artifacts
    save_capability(cap)   # persist evidence paths; still unverified
    return {
        "capability": cap.name,
        "description": cap.description,
        "side_effects": cap.side_effects,
        "sensitive": cap.is_sensitive(),
        "evidence": artifacts,
        "prompt": (f"Capability '{cap.name}' ran in observe mode. "
                   f"Review the evidence and approve to register it for "
                   f"{'confirmed' if cap.requires_confirmation else 'autonomous'} use."),
    }


def approve_capability(name: str, approved: bool) -> Optional[Capability]:
    """Human decision. On approval, verified=True (autonomous use unlocked, still
    gated by requires_confirmation for sensitive effects). On rejection, the
    capability stays unverified and unusable for real actions.now notes the ASSIST-ONLY EXCEPTION..."""
    cap = get_capability(name)
    if not cap:
        return None
    cap.enforce_safety()                                                         # ← NEW (re-assert first)
    if approved and cap.is_certify_required():                                   # ← NEW BRANCH
        # Approval here only acknowledges review of the scaffold. The capability
        # remains assist-only: not auto-verified, always human-confirmed at invoke.
        cap.verified = False
        cap.requires_confirmation = True
        cap.quality = max(cap.quality, 0.6)
        save_capability(cap)
        print(f"[capability] {name} is ASSIST-ONLY (...) — scaffold acknowledged, "
              f"NOT certified for autonomous use")
        return cap
    if approved:                                                                 # ← existing path, unchanged
        cap.verified = True
        cap.quality = max(cap.quality, 0.7)
        cap.enforce_safety()
        save_capability(cap)
        print(f"[capability] APPROVED {name} ...")
    else:
        cap.verified = False
        save_capability(cap)
        print(f"[capability] REJECTED {name} — remains observe-only")
    return cap


