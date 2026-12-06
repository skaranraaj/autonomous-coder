# Autonomous Coder

An experimental multi-agent system that turns a natural-language prompt into a
working full-stack web app — and, more interestingly, **catches and fixes its own
bugs** before calling a build done.

Most "AI app builder" demos generate code and hope it runs. The focus of this
project is the opposite problem: *how does an autonomous system know whether the
code it just wrote actually works, and repair it when it doesn't, without a human
in the loop?* The answer here is a closed **generate → test → locate → fix →
re-verify** loop built around deterministic verification rather than LLM
self-assessment.

> **Status: research prototype, actively developed.** The pipeline runs locally and
> builds React + Flask apps end to end. The self-correcting loop works; reliability
> across arbitrary prompts is the current engineering focus. This repo is shared as
> a systems-engineering portfolio project, not a finished product.

---

## Why it's interesting

The hard part of autonomous coding isn't generation — it's **verification**. An LLM
will happily report success on a broken app. This system treats a passing test as
ground truth and an LLM's opinion as just an opinion:

- **Behavioral verification oracle** — generated apps are tested by *rendering the
  real entry point, clicking every control, and asserting a backend call fires*.
  This catches the whole class of "looks fine, does nothing" bugs (a button that
  renders but isn't wired, a component imported but never rendered) that syntax
  checks miss because the broken code is still syntactically valid.
- **Self-correcting fix loop** — when a behavioral test fails, the failure is
  routed to a diagnostician that locates the root cause, authors a fix targeted at
  the *source* file, and **re-runs the test to confirm it actually went green**
  before the fix is accepted. A fix that doesn't make the test pass is rejected,
  not stored.
- **Deterministic-first repair** — known bug classes (missing route, unrendered
  component, malformed request handling) are fixed by mechanical AST/regex
  transforms with **zero LLM calls**; the LLM is the last tier, used only for novel
  errors, and every fix it writes is gated the same way.
- **Verified-only knowledge base** — fixes and build outcomes are stored as reusable
  "skills" **only when they actually passed verification**, so the system's learned
  knowledge can't be poisoned by fixes that didn't work.
- **Cross-platform code hygiene** — generated code is sanitized for the typographic
  Unicode LLMs emit (smart quotes, non-breaking hyphens, zero-width characters)
  that silently break parsers and Windows file encodings.

---

## Architecture

```
          React UI (Vite, :5173)
                 │
        Node/Express proxy (:3001)        ← WebSocket stream of agent activity
                 │
        FastAPI orchestrator (api.py, :8000)
                 │
   ┌─────────────┴───────────────────────────────────────────┐
   │  Multi-agent pipeline (per build)                         │
   │                                                           │
   │   Architect ─ plans files + API contract                 │
   │   Generator ─ writes backend-first, then frontend        │
   │   Reviewer  ─ checks code against the contract            │
   │   Browser   ─ launches the app, inspects the live DOM     │
   │   Test stage ─ behavioral tests (pytest + vitest)         │
   │   Diagnostician ─ locates errors, tiered fix + re-verify  │
   │   Supervisor ─ scores the finished build                  │
   └───────────────────────────────────────────────────────────┘
                 │
      Generated app runs locally: Flask (:5000) + Vite (:6100)
                 │
      SQLite session store · generated apps in tasks/
```

Each generated app targets a conventional deployment (Vercel + Render + Neon
Postgres), so the output is a real, deployable full-stack app rather than a
sandbox toy.

---

## The self-correcting loop (the core idea)

```
behavioral test fails
      │
      ▼
diagnostician locates the root cause  ──►  tiered fix
      │                                      1. deterministic transform (no LLM)
      │                                      2. cached verified skill   (no LLM)
      │                                      3. LLM author              (novel bugs)
      ▼
fix is written to the SOURCE file (not the test)
      │
      ▼
the failing test is RE-RUN  ──►  green? accept + store as verified skill
                                 red?   reject, restore, try next tier / escalate
```

The key property: **detection and verification use the same oracle.** The
behavioral test that *finds* the bug is the same test that *confirms the fix*, so a
fix is only ever accepted if it genuinely resolves the failure.

---

## Tech stack

- **Orchestration:** Python, FastAPI, LangChain / LangGraph, asyncio
- **Frontend (control UI):** React, Vite, WebSocket streaming
- **Proxy:** Node.js / Express
- **Generated apps:** React + Vite frontend, Flask backend, Neon/Postgres
- **Verification:** pytest, vitest + Testing Library, Playwright (live DOM inspection)
- **LLMs:** Anthropic Claude, Groq (configurable providers)
- **Evaluation:** DeepEval metrics (groundedness, hallucination, coverage)
- **Persistence:** SQLite session store

---

## Getting started

> Requires Python 3.10+, Node 18+, and API keys for an LLM provider.

### 1. Python orchestrator

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows  (macOS/Linux: source .venv/bin/activate)

pip install fastapi uvicorn websockets python-dotenv
pip install langchain langchain-anthropic langgraph langchain-community
pip install playwright pillow ruff radon
pip install flask flask-cors requests pytest deepeval
playwright install chromium

cp .env.example .env            # then add your real keys to .env
uvicorn api:app --reload --port 8000
```

### 2. Node proxy

```bash
cd backend
npm install
npm run dev                     # :3001
```

### 3. React control UI

```bash
cd frontend
npm install
npm run dev                     # :5173
```

Open **http://localhost:5173** and give it a prompt.

### Environment variables

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Primary LLM provider |
| `GROQ_API_KEY` | Secondary LLM provider (optional) |
| `PORT` | Node proxy port (default 3001) |
| `PYTHON_API` | FastAPI URL (default http://localhost:8000) |
| `VITE_API_URL` / `VITE_WS_URL` | Frontend → proxy endpoints |

**Never commit `.env`.** Keys belong only in your local `.env` (git-ignored);
`.env.example` holds placeholder names only.

---
## Demo


https://github.com/user-attachments/assets/4914ba05-681e-4d1f-9a4c-89bf93367a32


## Roadmap

- Unified error router across the fix agents (shared memory + verification oracle)
- Deterministic pre-write gate: structurally verify a fix targets the error before testing it
- HTTP-error locator (map a failing route to its handler for targeted fixes)
- Contract-first generation (OpenAPI → typed clients) to prevent whole bug classes at generation time
- Task-level learning: replay verified build plans for repeat tasks

---

## Notes

This is an independent research/portfolio project exploring autonomous software
engineering with deterministic self-verification. It is not affiliated with any
LLM provider.
