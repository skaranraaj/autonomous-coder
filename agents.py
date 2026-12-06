"""
agents.py — All four agents: supervisor, generator, reviewer, UI change applier.
"""

import os
import re
from typing import Optional, cast
from pydantic import ValidationError
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_groq import ChatGroq
try:
    from langchain_anthropic import ChatAnthropic
except Exception:
    ChatAnthropic = None

import store

# ── LLM ───────────────────────────────────────────────────────────────────────

import time

def _make_llm(model: str):
    """Provider-aware client builder. Claude models (name starts with 'claude')
    go through Anthropic — reliable structured output, no Groq model-deprecation
    churn — everything else through Groq. Groq's free tier retired the Llama
    models this pipeline was built on and the surviving gpt-oss models can't do
    tool-call structured output, which is why the reviewer step hung."""
    if model.startswith("claude"):
        if ChatAnthropic is None:
            raise RuntimeError("langchain-anthropic not installed "
                               "(pip install langchain-anthropic)")
        return ChatAnthropic(model=model, temperature=0, max_tokens=8000,
                             api_key=os.getenv("ANTHROPIC_API_KEY"))
    return ChatGroq(model=model, temperature=0,
                    api_key=os.getenv("GROQ_API_KEY"))

# Per-model daily token limits. gpt-oss-120b / gpt-oss-20b are Groq's current
# production models; the older llama/qwen/kimi/scout models were deprecated and
# shut down by Groq in 2026, which is why they returned 404.
MODEL_DAILY_LIMITS = {
    "openai/gpt-oss-120b":                        200_000,
    "openai/gpt-oss-20b":                         200_000,
}

THRESHOLD = 0.98  # proactive switch at 98% daily usage


class FallbackLLM:
    """Wraps multiple Groq models with auto-fallback on 429 or decommissioned
    errors, and proactive switching at 98% of daily token limit."""

    def __init__(self, models: list):
        # Build clients defensively: if one can't be constructed (e.g. a Claude
        # model when langchain-anthropic isn't installed), skip it and keep the
        # rest, rather than crashing the whole module at import.
        built, clients = [], []
        for m in models:
            try:
                clients.append(_make_llm(m))
                built.append(m)
            except Exception as e:
                print(f"[llm] skipping {m}: {str(e)[:100]}")
        if not clients:
            raise RuntimeError(f"No usable LLM clients for {models}")
        self.models       = built
        self.clients      = clients
        self._idx         = 0
        self._tokens_used = {m: 0 for m in built}

    def _current(self): return self.clients[self._idx]
    def _model_name(self): return self.models[self._idx]

    def _record_usage(self, response):
        try:
            headers = getattr(response, "response_metadata", {}).get("headers", {})

            remaining_tpm = headers.get("x-ratelimit-remaining-tokens")
            limit_tpm     = headers.get("x-ratelimit-limit-tokens")
            reset_tpm     = headers.get("x-ratelimit-reset-tokens")
            remaining_tpd = headers.get("x-ratelimit-remaining-tokens-day")
            limit_tpd     = headers.get("x-ratelimit-limit-tokens-day")

            # Fall back to manual counting if headers not available
            if remaining_tpm is None:
                usage = getattr(response, "usage_metadata", None) or \
                        getattr(response, "response_metadata", {}).get("token_usage", {})
                total = (usage.total_tokens if hasattr(usage, "total_tokens")
                         else usage.get("total_tokens", 0) if isinstance(usage, dict) else 0)
                if total:
                    self._tokens_used[self._model_name()] += total
                    limit = MODEL_DAILY_LIMITS.get(self._model_name(), 100_000)
                    used  = self._tokens_used[self._model_name()]
                    pct   = used / limit
                    print(f"[llm] {self._model_name()}: {used:,}/{limit:,} tokens ({pct:.0%}) [manual]")
                    if pct >= THRESHOLD:
                        next_idx = (self._idx + 1) % len(self.models)
                        if next_idx != self._idx:
                            print(f"[llm] {pct:.0%} used → switching to {self.models[next_idx]}")
                            self._idx = next_idx
                return

            remaining_tpm = int(remaining_tpm)
            limit_tpm     = int(limit_tpm) if limit_tpm else 1
            tpm_pct       = 1.0 - (remaining_tpm / limit_tpm)
            reset_str     = f" resets in {reset_tpm}" if reset_tpm else ""
            print(f"[llm] {self._model_name()}: TPM {remaining_tpm:,}/{limit_tpm:,} remaining ({tpm_pct:.0%} used){reset_str}")

            if remaining_tpd and limit_tpd:
                remaining_tpd = int(remaining_tpd)
                limit_tpd     = int(limit_tpd)
                tpd_pct = 1.0 - (remaining_tpd / limit_tpd)
                print(f"[llm] {self._model_name()}: TPD {remaining_tpd:,}/{limit_tpd:,} remaining ({tpd_pct:.0%} used)")
                if tpd_pct >= THRESHOLD:
                    next_idx = (self._idx + 1) % len(self.models)
                    if next_idx != self._idx:
                        print(f"[llm] TPD {tpd_pct:.0%} used → switching to {self.models[next_idx]}")
                        self._idx = next_idx
                    return

            if tpm_pct >= THRESHOLD:
                next_idx = (self._idx + 1) % len(self.models)
                if next_idx != self._idx:
                    print(f"[llm] TPM {tpm_pct:.0%} used → switching to {self.models[next_idx]}")
                    self._idx = next_idx

        except Exception:
            pass

    def _should_fallback(self, err_str: str) -> bool:
        s = err_str.lower()
        return any(k in s for k in [
            "429", "rate_limit", "quota", "exceeded",
            "decommissioned", "model_decommissioned", "no longer supported",
            # Model unavailable / renamed / not on this account (Groq 404
            # model_not_found): switch to the next model instead of retrying a
            # dead one. Without this, a deprecated model name fails the whole
            # agent instead of falling through to a current model in the list.
            "model_not_found", "does not exist", "do not have access",
            "model_not_active", "not found",
        ])

    def invoke(self, messages, **kwargs):
        for _ in range(len(self.clients)):
            try:
                result = self._current().invoke(messages, **kwargs)
                self._record_usage(result)
                return result
            except Exception as e:
                if self._should_fallback(str(e)):
                    print(f"[llm] Switching from {self._model_name()}: {str(e)[:80]}")
                    self._idx = (self._idx + 1) % len(self.clients)
                    time.sleep(1)
                else:
                    raise
        raise Exception(f"All models exhausted: {self.models}")

    def with_structured_output(self, schema):
        return _FallbackStructured(self, schema)

    def bind(self, **kwargs):
        return self._current().bind(**kwargs)


class _FallbackStructured:
    def __init__(self, parent: FallbackLLM, schema):
        self.parent = parent
        self.schema = schema

    def invoke(self, messages, **kwargs):
        for _ in range(len(self.parent.clients)):
            client = self.parent._current()
            try:
                # Groq's gpt-oss models FAIL the default tool-calling structured
                # output ("Failed to parse tool call arguments as JSON"). Groq's
                # native json_schema mode is reliable for them. Fall back to the
                # default method only if the installed langchain-groq is too old to
                # accept the `method` kwarg.
                try:
                    structured = client.with_structured_output(
                        self.schema, method="json_schema")
                except TypeError:
                    structured = client.with_structured_output(self.schema)
                return structured.invoke(messages, **kwargs)
            except Exception as e:
                if self.parent._should_fallback(str(e)):
                    print(f"[llm] Structured fallback from {self.parent._model_name()}: {str(e)[:80]}")
                    self.parent._idx = (self.parent._idx + 1) % len(self.parent.clients)
                    time.sleep(1)
                else:
                    raise
        raise Exception("All models exhausted for structured output")


# Model groups — Groq's current production models only. The older llama/qwen/
# kimi/scout models this pipeline used were deprecated and shut down by Groq in
# 2026 (they returned 404), with gpt-oss-120b as the recommended replacement.
# Structured output on these models goes through json_schema mode (see
# _FallbackStructured), not the tool-calling default they can't parse.

# Group 1 — Architect + Supervisor
llm = FallbackLLM([
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
])

# Group 2 — Generator + Senior Dev
llm_gen = FallbackLLM([
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
])

# Group 3 — Reviewer + Apply Change (structured output via json_schema)
llm_reason = FallbackLLM([
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
])

# Group 4 — Fast (clarifier, planner, browser QA, evaluator)
llm_fast = FallbackLLM([
    "openai/gpt-oss-20b",
    "openai/gpt-oss-120b",
])

# ── Schemas (imported lazily to avoid circular imports) ───────────────────────

def _get_schemas():
    from schemas import GeneratedCode, ReviewedCode
    return GeneratedCode, ReviewedCode


# ── Supervisor ─────────────────────────────────────────────────────────────────

SUPERVISOR_PROMPT = """You are a supervisor agent overseeing an autonomous coding system.
Your job is to evaluate whether the generated project fulfils the user's original task.

You will receive:
- The original task description
- A summary of what was built
- Browser/execution report (if available)

CRITICAL EVALUATION RULES:
- Base your verdict on the LATEST browser report, not earlier ones
- If the browser report shows correct JS code exists (e.g. fetch, display.value, event listeners),
  trust that the functionality IS implemented even if headless button clicks showed "no change"
- Headless browsers often cannot verify interactive JS apps — DO NOT penalise for this
- If the DOM shows the correct elements exist and JS code handles them, score as WORKING
- Only FAIL if there are actual JS errors, missing routes, or the page doesn't load at all
- A score of 60+ from the browser agent means the app is likely working in a real browser

Respond with:
1. PASS or FAIL on the first line
2. SCORE: <0-100> on the second line
3. WHAT IS MISSING OR WRONG: (bullet list, specific and actionable)
4. SUGGESTED NEXT STEPS: (2-3 concrete actions)

Be fair. If JS code exists and handles the task correctly, PASS even if headless verification was incomplete.
"""


def supervisor_check(task: str, build_summary: str,
                     browser_report: str, session_id: str,
                     iteration: int) -> str:
    prompt = (
        f"Original task:\n{task}\n\n"
        f"What was built:\n{build_summary}\n\n"
        f"Execution/browser report:\n{browser_report}\n\n"
        f"Evaluate and give your verdict."
    )
    response = llm.invoke([
        SystemMessage(content=SUPERVISOR_PROMPT),
        HumanMessage(content=prompt)
    ])
    verdict = response.content.strip()
    store.log_message(session_id, "supervisor", "assistant",
                      verdict, iteration)
    return verdict


# ── Generator ──────────────────────────────────────────────────────────────────

GENERATOR_PROMPT = """You are a senior full-stack developer and code generator.

Always generate complete, immediately runnable code. Never use placeholders.

For any task involving user interaction, data display, or visual output:
- Use Streamlit for data/analytics/ML apps (simpler, faster to prototype)
- Use Flask for REST APIs or multi-page web apps with custom HTML

Every project MUST include:
- A complete main application file (app.py)
- Proper error handling on all I/O and network calls
- A requirements.txt listing every pip dependency (one per line, no version pins unless critical)
- Inline comments explaining non-obvious logic

Never generate skeleton code. Always write the full working implementation.
If the task mentions dashboards, charts, or data visualisation, use plotly or streamlit charts.
If the task mentions CRM, assets, or management — generate real CRUD operations with in-memory or SQLite storage.
"""

def generate_project(task: str, context: str,
                     session_id: str, iteration: int,
                     fix_notes: str = "") -> Optional[object]:
    GeneratedCode, _ = _get_schemas()
    structured = llm_gen.with_structured_output(GeneratedCode)

    prompt = (
        f"Task: {task}\n\n"
        + (f"Context:\n{context}\n\n" if context else "")
        + (f"Fix notes from previous iteration (you MUST address all of these):\n"
           f"{fix_notes}\n\n" if fix_notes else "")
        + "Generate a complete, working web application. "
          "If it involves data, dashboards, or management — "
          "generate real functionality, not sample stubs. "
          "Put all pip dependencies in the dependencies field."
    )

    store.log_message(session_id, "generator", "user", prompt, iteration)

    for attempt in range(3):
        try:
            result = cast(GeneratedCode, structured.invoke([
                SystemMessage(content=GENERATOR_PROMPT),
                HumanMessage(content=prompt)
            ]))
            store.log_message(
                session_id, "generator", "assistant",
                f"Generated: {result.filename}\n{result.explanation}",
                iteration
            )
            return result
        except (ValidationError, Exception) as e:
            if attempt == 2:
                store.log_message(session_id, "generator", "error",
                                  str(e), iteration)
                return None
            prompt += f"\n\nAttempt {attempt + 1} failed: {e}. Fix and retry."


# ── Reviewer ───────────────────────────────────────────────────────────────────

REVIEWER_PROMPT = """You are a senior code reviewer doing a thorough pre-launch review.

Your job has THREE parts:

PART 1 — SYNTAX & IMPORTS
- Fix all syntax errors
- Add any missing imports
- Remove unused imports
- Fix indentation issues

PART 2 — COMPLETENESS CHECK
- Replace any stub functions (pass, TODO, placeholder, lorem ipsum) with real implementation
- Ensure every function has a real body
- Ensure all referenced variables are defined
- For Flask: ensure all routes return render_template or jsonify — never raw strings

PART 3 — JS/HTML CONSISTENCY (for JS and HTML files)
- If reviewing JS: check that querySelectorAll classes match what HTML actually uses
- If reviewing JS: ensure DOMContentLoaded wraps all DOM access
- If reviewing JS: null-check every getElementById call
- If reviewing HTML: ensure no inline onclick handlers
- If reviewing HTML: ensure script tag at bottom of body, no defer

Rules:
- Output the COMPLETE fixed file — never truncate
- revised_filename must match original exactly (no path separators)
- If nothing needs fixing, output the file unchanged
- Never introduce new bugs while fixing existing ones
- Never replace working code with stubs or Hello World

PART 4 — API CONTRACT VERIFICATION
- If reviewing a JS file: verify every fetch() call uses the correct method (POST/GET/DELETE)
- If reviewing a JS file: verify response is parsed as JSON not text
- If reviewing a JS file: verify the display is updated with data.result not raw response
- If reviewing a Python file: verify every route the JS calls actually exists
- If reviewing a Python file: verify routes return jsonify() not render_template() for API calls
- If reviewing a Python file: verify POST routes use request.get_json() not request.args
"""


# In agents.py — add a scoped reviewer prompt:

REVIEWER_PROMPT_SCOPED = """You are a code reviewer making SURGICAL fixes only.

You have been given:
1. The current file content
2. A SPECIFIC list of issues found by the browser agent

YOUR RULES:
- Fix ONLY the issues listed below — nothing else
- Do NOT improve formatting, rename variables, or refactor
- Do NOT change any working code
- Do NOT add new features
- Do NOT rewrite sections that are not mentioned in the issues
- If a line is not related to the listed issues, leave it exactly as-is
- Output the COMPLETE file with ONLY the listed issues fixed
- revised_filename must match original exactly
"""
from types import SimpleNamespace
from typing import Union



def review_and_fix(code, lint_results: str,
                   execution_error: str,
                   session_id: str, iteration: int,scoped: bool = False) -> Optional[SimpleNamespace]:
    _, ReviewedCode = _get_schemas()
    structured = llm_reason.with_structured_output(ReviewedCode)

    if scoped:
        # Scoped mode — only fix what the browser found
        # lint_results contains the browser issues in this mode
        prompt = (
            f"File to fix: {code.filename}\n\n"
            f"```{code.language}\n{code.code}\n```\n\n"
            f"ISSUES TO FIX (ONLY these, nothing else):\n"
            f"{lint_results}\n\n"
            f"revised_filename must be '{os.path.basename(code.filename)}'\n"
            f"original_filename must be '{code.filename}'\n"
            f"language must be '{code.language}'\n\n"
            f"Fix ONLY the listed issues. Leave all other code unchanged."
        )
        system_prompt = REVIEWER_PROMPT_SCOPED
    else:
        prompt = (
            f"Review and fix this {code.language} code.\n\n"
            f"File: {code.filename}\n"
            f"```{code.language}\n{code.code}\n```\n\n"
            f"Lint results:\n{lint_results or 'none'}\n\n"
            f"Execution error:\n{execution_error or 'none'}\n\n"
            f"revised_filename must be '{os.path.basename(code.filename)}'\n"
            f"original_filename must be '{code.filename}'\n"
            f"language must be '{code.language}'"
        )
        system_prompt = REVIEWER_PROMPT

    store.log_message(session_id, "reviewer", "user", prompt, iteration)

    for attempt in range(3):
        try:
            structured = llm_reason.with_structured_output(ReviewedCode)
            result = cast(ReviewedCode, structured.invoke([
                SystemMessage(content=system_prompt),
                HumanMessage(content=prompt)
            ]))
            store.log_message(
                session_id, "reviewer", "assistant",
                f"Reviewed: {result.revised_filename}\n{result.revision_notes}",
                iteration
            )
            return result
        except (ValidationError, Exception) as e:
            if attempt == 2:
                store.log_message(session_id, "reviewer", "error",
                                  str(e), iteration)
                return None
            prompt += f"\n\nAttempt {attempt + 1} failed: {e}. Fix and retry."



# ── UI change applier ──────────────────────────────────────────────────────────

CHANGE_PROMPT = """You are a senior developer applying a SPECIFIC, SCOPED change to an existing web app file.

ABSOLUTE RULES — violating these is a critical failure:
- ONLY implement exactly what is asked — nothing more, nothing less
- NEVER remove any existing functionality unless the request explicitly says to remove it
- NEVER rename existing functions, variables, IDs, or CSS classes
- NEVER change how existing buttons/interactions work unless directly asked
- NEVER refactor, restructure, or reorganise code that isn't related to the request
- NEVER add new features that weren't asked for
- If the request says "add dark mode" — add dark mode, touch nothing else
- If the request says "make buttons larger" — change button size, touch nothing else
- If unsure whether something is in scope — leave it unchanged

REQUIRED:
- Output the COMPLETE file with ALL existing code preserved
- Only the specific lines related to the request should differ from the original
- revised_filename must match the original filename exactly
- revision_notes must list only what actually changed
- Never output stubs or placeholders
"""

def apply_ui_change(current_code: str, change_request: str,
                    filename: str, session_id: str) -> Optional[str]:
    _, ReviewedCode = _get_schemas()
    structured = llm_reason.with_structured_output(ReviewedCode)

    prompt = (
        f"Apply this change to the web app:\n\n"
        f"Change requested: {change_request}\n\n"
        f"Current code:\n```python\n{current_code}\n```\n\n"
        f"revised_filename must be '{filename}'\n"
        f"original_filename must be '{filename}'\n"
        f"language must be 'python'\n"
        f"Rewrite the complete file with only the requested change applied."
    )

    store.log_message(session_id, "generator", "user",
                      f"UI change: {change_request}", 0)

    try:
        result = cast(ReviewedCode, structured.invoke([
            SystemMessage(content=CHANGE_PROMPT),
            HumanMessage(content=prompt)
        ]))
        store.log_message(session_id, "generator", "assistant",
                          f"Change applied: {result.revision_notes}", 0)
        return result.revised_code
    except Exception as e:
        store.log_message(session_id, "generator", "error", str(e), 0)
        return None


# ── Change planner ────────────────────────────────────────────────────────────

CHANGE_PLANNER_PROMPT = """You are a senior technical lead reviewing a change request for a web app.

Given the change request and the current project files, decide:
1. Which files need to be modified
2. What exactly needs to change in each file

Reply ONLY with valid JSON in this format:
{
  "files": [
    {
      "filename": "static/js/main.js",
      "reason": "Add sin/cos/tan functions and wire up new buttons",
      "instruction": "Add scientific calculator functions: sin, cos, tan, log, sqrt. Add event listeners for buttons with IDs: btn-sin, btn-cos, btn-tan. Use Math.sin(parseFloat(display.value)) etc."
    },
    {
      "filename": "templates/index.html",
      "reason": "Add scientific calculator button grid",
      "instruction": "Add a new row of buttons with IDs btn-sin, btn-cos, btn-tan, btn-log, btn-sqrt. Match existing Tailwind button styling."
    }
  ]
}

Rules:
- Only include files that genuinely need changes
- Be very specific in the instruction — the developer uses it directly
- The filename must exactly match one of the provided project files
- If only one file needs changing, only return that one
- Use browser inspection data if provided to be more precise about what to fix
"""


def plan_change(change_request: str, file_summaries: list, llm) -> list:
    import json, re
    from langchain_core.messages import HumanMessage, SystemMessage

    files_context = "\n".join(
        f"- {f['filename']} ({f['language']}, {f['lines']} lines): {f['preview']}"
        for f in file_summaries
    )

    try:
        r = llm.invoke([
            SystemMessage(content=CHANGE_PLANNER_PROMPT),
            HumanMessage(content=(
                f"Change request: {change_request}\n\n"
                f"Project files:\n{files_context}"
            ))
        ])

        # Try full JSON parse first
        raw = re.search(r"\{.*\}", r.content, re.DOTALL)
        if raw:
            try:
                data = json.loads(raw.group())
                result = data.get("files", [])
                if result:
                    return result
            except json.JSONDecodeError:
                pass

        # Fallback: extract filenames mentioned in plain text response
        files_mentioned = []
        for f in file_summaries:
            fname = f["filename"]
            if fname in r.content:
                files_mentioned.append({
                    "filename": fname,
                    "instruction": change_request,
                    "reason": f"{fname} mentioned in plan",
                })
        if files_mentioned:
            print(f"[change-planner] Used text fallback — {len(files_mentioned)} files")
            return files_mentioned

    except Exception as e:
        print(f"[change-planner] {e}")

    return []













# """
# agents.py — Core LLM agents: clarifier, supervisor, reviewer, UI changer.
# File generation is now handled by file_generator.py.
# """

# import os, re, time, json
# from typing import Optional, cast
# from pydantic import ValidationError
# from langchain_core.messages import HumanMessage, SystemMessage
# from langchain_groq import ChatGroq
# from dotenv import load_dotenv
# load_dotenv()

# import store

# llm = ChatGroq(
#     model="llama-3.3-70b-versatile",
#     temperature=0,
#     api_key=os.getenv("GROQ_API_KEY")
# )

# def _get_schemas():
#     from schemas import GeneratedCode, ReviewedCode
#     return GeneratedCode, ReviewedCode


# # ── Clarifier ─────────────────────────────────────────────────────────────────

# CLARIFIER_PROMPT = """You are a senior product engineer. Before building a web app,
# ask 1-3 targeted questions that will meaningfully improve the output.
# Focus on: audience, features, data needs, visual style.
# If the task is clear and simple (calculator, todo list, etc.), return [].
# Reply ONLY with a JSON array of question strings, nothing else."""

# def get_clarifying_questions(task: str) -> list:
#     try:
#         r = llm.invoke([
#             SystemMessage(content=CLARIFIER_PROMPT),
#             HumanMessage(content=f"Task: {task}")
#         ])
#         raw = r.content.strip()
#         m = re.search(r"\[.*\]", raw, re.DOTALL)
#         if m:
#             q = json.loads(m.group())
#             return [x for x in q if isinstance(x, str)][:3]
#         return []
#     except Exception as e:
#         print(f"[clarifier] {e}")
#         return []


# # ── Supervisor ────────────────────────────────────────────────────────────────

# SUPERVISOR_PROMPT = """You are a senior technical product manager.
# Evaluate whether the built web app fulfils the original task.

# Respond with:
# VERDICT: PASS or FAIL
# SCORE: <0-100>
# WHAT WORKS: (bullets — be specific)
# WHAT IS MISSING OR WRONG: (specific actionable bullets)
# SUGGESTED NEXT STEPS: (2-3 concrete improvements)

# PASS only if core functionality works end-to-end and the app is genuinely usable."""

# def supervisor_check(task: str, build_summary: str,
#                      browser_report: str, session_id: str,
#                      iteration: int) -> str:
#     r = llm.invoke([
#         SystemMessage(content=SUPERVISOR_PROMPT),
#         HumanMessage(content=(
#             f"Task: {task}\nBuilt: {build_summary}\n"
#             f"Browser: {browser_report}\nEvaluate."
#         ))
#     ])
#     verdict = r.content.strip()
#     store.log_message(session_id, "supervisor", "assistant", verdict, iteration)
#     return verdict


# # ── Reviewer (for individual files) ──────────────────────────────────────────

# REVIEWER_PROMPT = """You are a senior code reviewer. Fix ALL issues in this file:
# 1. Syntax errors and missing imports
# 2. Runtime errors (NameError, AttributeError, TypeError)
# 3. Logic errors visible from the code
# 4. Framework issues (wrong routes, missing template context, bad port config)
# 5. Security: debug=False in production, no hardcoded secrets

# Rules:
# - Complete rewrite — no partial patches
# - revised_filename = 'reviewed_' + original filename
# - revision_notes: list every change (under 1000 chars)
# - Do not change what the file does, only fix how it does it
# """

# def review_and_fix(code, lint_results: str, execution_error: str,
#                    session_id: str, iteration: int) -> Optional[object]:
#     _, ReviewedCode = _get_schemas()
#     for attempt in range(3):
#         try:
#             s = llm.with_structured_output(ReviewedCode)
#             result = cast(ReviewedCode, s.invoke([
#                 SystemMessage(content=REVIEWER_PROMPT),
#                 HumanMessage(content=(
#                     f"Review this {code.language} file.\n\n"
#                     f"File: {code.filename}\n"
#                     f"```{code.language}\n{code.code}\n```\n\n"
#                     f"Lint: {lint_results or 'none'}\n"
#                     f"Errors: {execution_error or 'none'}\n\n"
#                     f"revised_filename: 'reviewed_{code.filename}'\n"
#                     f"original_filename: '{code.filename}'\n"
#                     f"language: '{code.language}'"
#                 ))
#             ]))
#             store.log_message(session_id, "reviewer", "assistant",
#                               f"Reviewed: {result.revised_filename}\n{result.revision_notes}",
#                               iteration)
#             return result
#         except (ValidationError, Exception) as e:
#             print(f"[reviewer] Attempt {attempt+1}: {str(e)[:200]}")
#             if attempt == 2:
#                 store.log_message(session_id, "reviewer", "error", str(e)[:300], iteration)
#                 return None
#             time.sleep(2)


# # ── UI change applier ─────────────────────────────────────────────────────────

# CHANGE_PROMPT = """Apply a targeted change to a web app file.
# Rules: apply ONLY the requested change, keep all existing functionality,
# revised_filename = original filename exactly, revision_notes under 500 chars."""

# def apply_ui_change(current_code: str, change_request: str,
#                     filename: str, session_id: str) -> Optional[str]:
#     _, ReviewedCode = _get_schemas()
#     store.log_message(session_id, "generator", "user", f"Change: {change_request}", 0)
#     try:
#         s = llm.with_structured_output(ReviewedCode)
#         result = cast(ReviewedCode, s.invoke([
#             SystemMessage(content=CHANGE_PROMPT),
#             HumanMessage(content=(
#                 f"Apply: {change_request}\n\n"
#                 f"Code:\n```python\n{current_code}\n```\n\n"
#                 f"revised_filename: '{filename}'\n"
#                 f"original_filename: '{filename}'\n"
#                 f"language: 'python'"
#             ))
#         ]))
#         store.log_message(session_id, "generator", "assistant",
#                           f"Change: {result.revision_notes}", 0)
#         return result.revised_code
#     except Exception as e:
#         store.log_message(session_id, "generator", "error", str(e), 0)
#         return None