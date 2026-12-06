"""
mode_profiles.py — Goal-based build modes. The user picks a goal in plain
language at the clarify step; this maps it to a coherent, tested stack profile
that drives the architect (fixed stack), the constitution loader (which sections
apply), the diagnostician (which error-pattern set to enrich with), and the
deploy capabilities (which target, if any).

Two launch modes (others deferred until their verification spine exists):

  full_stack  — React + Vite frontend, FastAPI backend, Neon Postgres.
                Deploys split: Vercel (static React) + Render (FastAPI) + Neon.
                The architect may TRIM this to frontend-only or backend-only
                based on the user's request — same profile, fewer files.

  b2b_saas    — Unified Next.js (App Router) + Neon + Drizzle, deployed on
                Vercel. One artifact, gated deploy, payment assist-only.

Design notes:
  • Goal-based, not stack-based: a resume-builder shouldn't have to choose
    "FastAPI vs Express". They pick what they're doing; we pick the stack.
  • Each profile names which error-pattern set the diagnostician should load,
    so a full_stack (Flask/React) build is never mis-enriched with Next.js
    patterns and vice versa.
  • deploy_targets is empty for purely local use; non-empty targets are all
    gated (SENSITIVE_EFFECTS) and conditioned on tests passing.
"""

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ModeProfile:
    key: str
    label: str                       # shown to the user at clarify step
    description: str                 # one line under the label
    frontend_framework: str          # drives plan.frontend_framework
    backend_framework: str           # drives plan.backend_framework
    database: str                    # "neon-postgres" | "sqlite" | "none"
    orm: str = ""                    # "drizzle" | "sqlalchemy" | ""
    test_frameworks: list = field(default_factory=list)   # ["pytest","vitest"]
    pattern_sets: list = field(default_factory=list)       # error_interceptor sets to load
    constitution_sections: list = field(default_factory=list)  # which mode sections apply
    deploy_targets: list = field(default_factory=list)     # [] = local only; else gated
    allow_trim: bool = False         # architect may reduce to fe-only / be-only
    notes: str = ""


# ── The two launch profiles ───────────────────────────────────────────────────

FULL_STACK = ModeProfile(
    key="full_stack",
    label="Portfolio / Full-Stack project",
    description="A React + FastAPI app you can run locally, put on GitHub, and "
                "optionally host live for free (Vercel + Render + Neon).",
    frontend_framework="react",
    backend_framework="flask",
    database="neon-postgres",
    orm="sqlalchemy",
    test_frameworks=["pytest", "vitest"],
    pattern_sets=["base", "react", "neon"],
    constitution_sections=["shared", "full_stack"],
    deploy_targets=["vercel-static", "render-web", "neon"],   # all gated
    allow_trim=True,    # architect may build frontend-only or backend-only
    notes="Backend reads DATABASE_URL from env (local sqlite fallback for tests, "
          "Neon in CI/deploy). Frontend reads VITE_API_BASE so it points at "
          "localhost in dev and the Render backend in prod. Render free tier "
          "cold-starts — generated frontend must tolerate a slow first request.",
)

B2B_SAAS = ModeProfile(
    key="b2b_saas",
    label="Ship a product / B2B SaaS",
    description="A production Next.js app with Neon + Drizzle, deployable to "
                "Vercel with CI/CD — built to ship to real customers.",
    frontend_framework="nextjs",
    backend_framework="nextjs",       # unified: route handlers + server actions
    database="neon-postgres",
    orm="drizzle",
    test_frameworks=["pytest", "vitest"],   # vitest for components; API tests too
    pattern_sets=["base", "nextstack"],     # Next.js + Neon + Drizzle + Vercel
    constitution_sections=["shared", "b2b_saas"],
    deploy_targets=["vercel"],              # unified, gated
    allow_trim=False,
    notes="Unified Next.js (App Router): server components by default, 'use "
          "client' only where hooks are needed. Drizzle migrations against Neon. "
          "Deploy is gated; payment integration is assist-only (never certified).",
)

PROFILES = {p.key: p for p in (FULL_STACK, B2B_SAAS)}


# ── Clarify-step question (the predetermined options shown to the user) ────────

def mode_clarify_question() -> dict:
    """
    The question the pipeline shows at the clarify step. The UI renders these as
    tappable options; the user's choice maps to a profile key via resolve_mode().
    Phrased by GOAL, not by stack — the user shouldn't need to know the stack.
    """
    return {
        "type": "mode_selection",
        "question": "What are you building?",
        "options": [
            {"key": "full_stack",
             "label": FULL_STACK.label,
             "description": FULL_STACK.description},
            {"key": "b2b_saas",
             "label": B2B_SAAS.label,
             "description": B2B_SAAS.description},
        ],
        "default": "full_stack",
    }


def resolve_mode(choice: Optional[str]) -> ModeProfile:
    """Map the user's clarify choice to a profile. Defaults to full_stack
    (the lower-risk, no-external-deps mode) on anything unrecognized."""
    if choice and choice in PROFILES:
        return PROFILES[choice]
    return FULL_STACK


# ── Helpers the pipeline uses ─────────────────────────────────────────────────

def apply_to_plan(plan, profile: ModeProfile):
    """Stamp the fixed stack onto the plan so the architect cannot drift it.
    Call right after create_project_plan(). Does NOT decide file COUNT — the
    architect still trims to fe-only/be-only for full_stack via allow_trim."""
    plan.frontend_framework = profile.frontend_framework
    plan.backend_framework = profile.backend_framework
    # carry the profile so downstream stages (deploy, tests, patterns) can read it
    setattr(plan, "_mode", profile.key)
    setattr(plan, "_database", profile.database)
    setattr(plan, "_orm", profile.orm)
    setattr(plan, "_deploy_targets", profile.deploy_targets)
    setattr(plan, "_allow_trim", profile.allow_trim)
    return plan


def load_error_patterns(profile: ModeProfile) -> list:
    """
    Return the error_interceptor PATTERNS to use for this mode, so a Flask/React
    build is never enriched with Next.js patterns (which would mis-locate). The
    pipeline assigns this to error_interceptor.PATTERNS at the start of a build.
    """
    import error_interceptor as EI
    patterns = list(getattr(EI, "BASE_PATTERNS", EI.PATTERNS))
    if "nextstack" in profile.pattern_sets:
        try:
            from error_interceptor_nextstack import NEXTSTACK_PATTERNS
            patterns = patterns + NEXTSTACK_PATTERNS
        except Exception as e:
            print(f"[mode] could not load nextstack patterns: {e}")
    # 'react' and 'neon' shapes live in BASE for full_stack; nextstack adds the
    # Next.js/Drizzle/Vercel-specific ones only for b2b_saas.
    return patterns


def deploy_is_gated(profile: ModeProfile) -> bool:
    """Any non-empty deploy target is external → gated + tests-green-required."""
    return bool(profile.deploy_targets)