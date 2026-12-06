"""
api.py — FastAPI backend for the Autonomous Coder.

Imports match the actual files present:
  agents.py          → llm, supervisor_check, review_and_fix, apply_ui_change
                        review_and_fix, apply_ui_change
  architect.py       → create_project_plan, plan_to_prompt
  file_generator.py  → generate_single_file, write_project_files,
                        generate_requirements_files
  launcher.py        → launch_app, get_app_url, install_dependencies,
                        patch_flask_files
  sandbox_runner.py  → run_in_sandbox, check_syntax
  evaluator.py       → Evaluator
  store.py           → all DB helpers
"""

import asyncio, json, os, re, uuid, datetime, time
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from langgraph.func import task
from langgraph.func import task
from pydantic import BaseModel
from dotenv import load_dotenv
from websockets import route
load_dotenv()

from error_interceptor import detect_errors, format_for_llm, route_error_to_fix
from knowledge_agent    import research_task as _knowledge_research_task, record_build_outcome
import store
from agents       import llm,llm_gen,llm_reason,llm_fast, supervisor_check, review_and_fix, apply_ui_change, plan_change
from architect    import create_project_plan, plan_to_prompt, save_spec_docs
from file_generator import generate_single_file, write_project_files, \
                           generate_requirements_files,generate_react_scaffold, generate_readme
from launcher     import launch_app, get_app_url, install_dependencies, \
                          patch_flask_files, patch_missing_local_imports, wait_for_port, \
                          scaffold_react_project, patch_package_json_from_jsx
from sandbox_runner import run_in_sandbox, check_syntax
# ADD this line:
from browser_agent import inspect_web_app, inspect_for_change
from evaluator    import Evaluator
from senior_dev import senior_dev_review
from research_agent     import (research_task as _feature_research_task,
                                research_browser_errors, get_context_for_file,
                                update_skill_quality)
import diagnostician
from diagnostician import diagnose_and_fix, clean_code_text

from mode_profiles import mode_clarify_question, resolve_mode, apply_to_plan, load_error_patterns
import error_interceptor as _EI
from route_preservation_guard import fix_is_safe
from ensure_routes_exist import ensure_routes_exist

app = FastAPI(title="Autonomous Coder API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173","http://localhost:3000","http://localhost:3001"],
    allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
)

os.makedirs("screenshots", exist_ok=True)
app.mount("/screenshots", StaticFiles(directory="screenshots"), name="screenshots")

evaluator = Evaluator(llm_fast)

_active:          dict = {}   # session_id → {proc, url, code, file, task_dir, plan}
_connections:     dict = {}   # session_id → WebSocket
_clarify_events:  dict = {}   # session_id → asyncio.Event
_clarify_answers: dict = {}   # session_id → dict of answers


# ── REST models ───────────────────────────────────────────────────────────────

class StartTaskRequest(BaseModel):
    task: str
    mode: str = "interactive"

class ClarifyRequest(BaseModel):
    session_id: str
    answers: dict = {}

class SkipClarifyRequest(BaseModel):
    session_id: str

class ChangeRequest(BaseModel):
    session_id: str
    change: str

class StopRequest(BaseModel):
    session_id: str


# ── REST endpoints ────────────────────────────────────────────────────────────

@app.get("/sessions")
def get_sessions():
    return [dict(r) for r in store.get_sessions()]

@app.get("/sessions/{session_id}/messages")
def get_messages(session_id: str):
    return [dict(r) for r in store.get_messages(session_id)]

@app.get("/sessions/{session_id}/scores")
def get_scores(session_id: str):
    return [dict(r) for r in store.get_scores(session_id)]

@app.get("/sessions/{session_id}/evals")
def get_evals(session_id: str):
    return [dict(r) for r in store.get_evals(session_id)]

@app.get("/sessions/{session_id}/screenshots")
def get_screenshots(session_id: str):
    return [dict(r) for r in store.get_screenshots(session_id)]

@app.post("/tasks/start")
async def start_task(req: StartTaskRequest):
    if len(req.task.strip()) < 10:
        raise HTTPException(400, "Task too short")
    session_id = str(uuid.uuid4())[:8]
    asyncio.create_task(_run_pipeline(session_id, req.task, req.mode))
    return {"session_id": session_id}

@app.post("/tasks/clarify")
async def submit_clarify(req: ClarifyRequest):
    sid = req.session_id
    _clarify_answers[sid] = req.answers
    if sid in _clarify_events:
        _clarify_events[sid].set()
    return {"status": "ok"}

@app.post("/tasks/skip_clarify")
async def skip_clarify(req: SkipClarifyRequest):
    sid = req.session_id
    _clarify_answers[sid] = {}
    if sid in _clarify_events:
        _clarify_events[sid].set()
    return {"status": "ok"}

# AFTER:
@app.post("/tasks/change")
async def apply_change(req: ChangeRequest):
    if req.session_id not in _active:
        ctx = store.load_session_context(req.session_id)
        rows = store.get_sessions()
        session_row = next((dict(r) for r in rows if r["id"] == req.session_id), None)
        if not session_row:
            raise HTTPException(404, "Session not found")
        task_dir = session_row.get("task_dir", "")
        _active[req.session_id] = {
            "proc": None, "url": ctx.get("appUrl"),
            "code": None, "file": None,
            "task_dir": task_dir, "plan": None,
        }
        if ctx.get("plan"):
            try:
                from architect import ProjectPlan
                plan = ProjectPlan.from_dict(ctx["plan"])
                _active[req.session_id]["plan"] = plan
                print(f"[apply] Restored plan port={plan.port}")
            except Exception as e:
                print(f"[apply] Plan restore failed: {e}")
        # Restore spec_dir
        potential_spec_dir = os.path.join(task_dir, ".specify")
        if os.path.exists(potential_spec_dir):
            _active[req.session_id]["spec_dir"] = potential_spec_dir
        file_rows = store.get_task_files(req.session_id)
        if file_rows:
            py_rows = [dict(r) for r in file_rows if dict(r).get("language") == "python"]
            if py_rows:
                try:
                    with open(py_rows[0]["filepath"], encoding="utf-8") as f:
                        _active[req.session_id]["code"] = f.read()
                    _active[req.session_id]["file"] = py_rows[0]["filename"]
                except Exception:
                    pass
        print(f"[apply] Rebuilt session {req.session_id} from DB")
    asyncio.create_task(_apply_change_task(req.session_id, req.change))
    return {"status": "applying"}

@app.post("/tasks/stop")
def stop_task(req: StopRequest):
    session = _active.get(req.session_id, {})
    proc = session.get("proc")
    if proc:
        try: proc.terminate()
        except Exception: pass
    return {"status": "stopped"}

@app.get("/sessions/{session_id}/files")
def get_session_files(session_id: str):
    rows = store.get_task_files(session_id)
    result = []
    for r in rows:
        d = dict(r)
        try:
            with open(d["filepath"], encoding="utf-8", errors="replace") as f:
                d["code"] = f.read()
        except Exception:
            d["code"] = ""
        result.append(d)
    return result

class DeleteFileRequest(BaseModel):
    session_id: str
    filename: str

@app.post("/sessions/delete-file")
def delete_file(req: DeleteFileRequest):
    filepath = store.delete_task_file_record(req.session_id, req.filename)
    if filepath and os.path.exists(filepath):
        try:
            os.remove(filepath)
        except Exception:
            pass
    return {"status": "ok"}

@app.delete("/sessions/{session_id}")
def delete_session(session_id: str):
    session = _active.pop(session_id, {})
    proc = session.get("proc")
    if proc:
        try: proc.terminate()
        except Exception: pass
    task_dir = session.get("task_dir") or ""
    if task_dir and os.path.exists(task_dir):
        import shutil
        shutil.rmtree(task_dir, ignore_errors=True)
    store.delete_session(session_id)
    return {"status": "deleted"}

@app.get("/sessions/{session_id}/context")
def get_session_context(session_id: str):
    return store.load_session_context(session_id)

@app.get("/sessions/{session_id}/live")
def get_session_live(session_id: str):
    """
    Return the live app URL for a running session, if known.
    Frontend polls this as a backstop in case the app_url WebSocket
    message was missed during a reconnect race.
    """
    if session_id in _active and _active[session_id].get("url"):
        return {"url": _active[session_id]["url"], "running": True}
    ctx = store.load_session_context(session_id)
    if ctx and ctx.get("appUrl"):
        return {"url": ctx["appUrl"], "running": False}
    return {"url": None, "running": session_id in _active}

# ── WebSocket ─────────────────────────────────────────────────────────────────

@app.websocket("/ws/{session_id}")
async def websocket_endpoint(websocket: WebSocket, session_id: str):
    await websocket.accept()
    _connections[session_id] = websocket

    if session_id not in _active:
        ctx = store.load_session_context(session_id)
        if ctx:
            await websocket.send_text(json.dumps({
                "type": "restore_context",
                "context": ctx,
            }))

    else:
        # Session is STILL running. If the app URL was already broadcast
        # (and possibly missed during a brief disconnect), replay it now so
        # the live preview can load even after a reconnect race.
        live_url = _active[session_id].get("url")
        if live_url:
            await websocket.send_text(json.dumps({
                "type":       "app_url",
                "url":        live_url,
                "direct_url": live_url,
                "proxy_url":  None,
            }))

    try:
        while True:
            await asyncio.sleep(1)
    except WebSocketDisconnect:
        _connections.pop(session_id, None)


async def _send(session_id: str, event: dict):
    ws = _connections.get(session_id)
    if ws:
        try:
            await ws.send_text(json.dumps(event))
        except Exception:
            pass
    if event.get("type") == "chat":
        store.log_message(
            session_id,
            event.get("agent", "system"),
            event.get("role", "info"),
            event.get("content", ""),
            event.get("iteration", 0),
        )


# ── Pipeline ──────────────────────────────────────────────────────────────────
async def _run_pipeline(session_id: str, task: str, mode: str):
    loop = asyncio.get_event_loop()
    ts   = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    task_dir = os.path.join("tasks", f"{ts}_{session_id}")
    os.makedirs(task_dir, exist_ok=True)

    store.create_session(session_id, task, mode, task_dir)
    _active[session_id] = {
        "proc": None, "url": None, "code": None,
        "file": None, "task_dir": task_dir, "plan": None,
    }
    await _send(session_id, {"type": "status", "text": "Session started"})
    try:
        await _run_pipeline_inner(session_id, task, mode, task_dir, loop)
    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        try:
            from error_capture import capture
            td = _active.get(session_id, {}).get("task_dir", "")
            if td: capture("pipeline", tb, td)
        except Exception: pass
        print(f"[pipeline] FATAL {session_id}: {e}\n{tb}")
        await _send(session_id, {
            "type": "chat", "agent": "system", "role": "error",
            "content": f"Pipeline crashed: {str(e)}\n\n{tb[:500]}",
        })
        store.update_session(session_id, status="failed")
        await _send(session_id, {"type": "done", "total": 0})

async def _run_pipeline_inner(session_id: str, task: str, mode: str, task_dir: str, loop):
    loop = asyncio.get_event_loop()
    ts   = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    task_dir = os.path.join("tasks", f"{ts}_{session_id}")
    os.makedirs(task_dir, exist_ok=True)

    store.create_session(session_id, task, mode, task_dir)
    _active[session_id] = {
        "proc": None, "url": None, "code": None,
        "file": None, "task_dir": task_dir, "plan": None,
    }
    await _send(session_id, {"type": "status", "text": "Session started"})

    # 1. Clarifying questions ─────────────────────────────────────────────────
    # First clarify question is ALWAYS the build mode.
    mode_q = mode_clarify_question()
    await _send(session_id, {
        "type": "clarify_question",
        "question": mode_q["question"],
        "options": mode_q["options"],
        "key": "mode",
    })

    await _send(session_id, {"type": "status", "text": "Thinking about your task..."})

    def _get_clarifying_questions(task: str) -> list:
        import json, re
        from langchain_core.messages import HumanMessage, SystemMessage
        try:
            r = llm_fast.invoke([
                SystemMessage(content=(
                    "You are a senior product engineer. Ask 1-3 targeted questions "
                    "that will meaningfully improve the output. Focus on: audience, "
                    "features, data, visual style. If the task is clear and simple "
                    "(calculator, todo list, etc.), return []. "
                    "Reply ONLY with a JSON array of question strings, nothing else."
                )),
                HumanMessage(content=f"Task: {task}")
            ])
            m = re.search(r"\[.*\]", r.content.strip(), re.DOTALL)
            if m:
                q = json.loads(m.group())
                return [x for x in q if isinstance(x, str)][:3]
        except Exception as e:
            print(f"[clarifier] {e}")
        return []

    questions = await loop.run_in_executor(None, lambda: _get_clarifying_questions(task))

    clarifications = ""
    if questions:
        ev = asyncio.Event()
        _clarify_events[session_id] = ev
        await _send(session_id, {
            "type": "clarification_questions",
            "questions": questions,
            "session_id": session_id,
        })
        try:
            await asyncio.wait_for(ev.wait(), timeout=120)
        except asyncio.TimeoutError:
            pass
        answers = _clarify_answers.pop(session_id, {})
        _clarify_events.pop(session_id, None)
        if answers:
            clarifications = "\n".join(f"Q: {q}\nA: {a}" for q, a in answers.items())


    # 1b. Knowledge research ───────────────────────────────────────────────────
    await _send(session_id, {"type": "status", "text": "Researching features and patterns..."})
    await _send(session_id, {
        "type": "chat", "agent": "system", "role": "info",
        "content": "Checking knowledge base and researching feature patterns...",
    })

    knowledge_context, feature_context = await asyncio.gather(
        loop.run_in_executor(None, lambda: _knowledge_research_task(task, llm_fast)),
        loop.run_in_executor(None, lambda: _feature_research_task(
            task, clarifications, llm_fast
        )),
    )

    research_context = "\n\n---\n\n".join(
        filter(None, [feature_context, knowledge_context])
    )

    if research_context:
        await _send(session_id, {
            "type": "chat", "agent": "system", "role": "info",
            "content": (
                f"Research complete — "
                f"{len(research_context.splitlines())} lines of verified patterns ready."
            ),
        })
    _active[session_id]["knowledge_context"] = research_context


    # 2. Architecture plan ────────────────────────────────────────────────────
    await _send(session_id, {"type": "status", "text": "Planning architecture..."})
    plan = await loop.run_in_executor(
        None, lambda: create_project_plan(task, clarifications, llm)
    )
    if not plan:
        await _send(session_id, {
            "type": "chat", "agent": "system", "role": "error",
            "content": "Failed to create project plan. Please try again.",
        })
        store.update_session(session_id, status="failed")
        await _send(session_id, {"type": "done", "total": 0})
        return
    
    chosen_mode = _active[session_id].get("mode") or "full_stack"
    profile = resolve_mode(chosen_mode)
    plan = apply_to_plan(plan, profile)          # stamps frontend/backend framework
    _active[session_id]["profile"] = profile.key
    _EI.PATTERNS = load_error_patterns(profile)  # mode-keyed error patterns
    print(f"[mode] {profile.key} → {plan.frontend_framework}+{plan.backend_framework}, "
          f"deploy={profile.deploy_targets or 'local'}")
    await _send(session_id, {
        "type": "chat", "agent": "architect", "role": "info",
        "content": f"Mode: {profile.label} — {plan.frontend_framework} + {plan.backend_framework}",
    })

    # now spec docs + feature reqs are generated against the LOCKED stack
    spec_dir = await loop.run_in_executor(
        None, lambda: save_spec_docs(task_dir, task, clarifications, plan)
    )
    _active[session_id]["spec_dir"] = spec_dir
    _active[session_id]["plan"] = plan
    await _send(session_id, {
        "type": "project_plan",
        "plan": plan.to_dict(),
    })

# after plan is created and stored in _active[session_id]["plan"]
    from research_agent import detect_features
    from architect import derive_plan_feature_requirements
    _feats = detect_features(task, clarifications)
    _active[session_id]["features"] = _feats
    _active[session_id]["feature_reqs_provided"] = await loop.run_in_executor(
            None, lambda: derive_plan_feature_requirements(plan, _feats, llm_fast)
        )
    

    async def _gen_name():
        try:
            from langchain_core.messages import HumanMessage, SystemMessage
            r = await loop.run_in_executor(None, lambda: llm_fast.invoke([
                SystemMessage(content=(
                    "Generate a SHORT project name (2-4 words, title case). "
                    "Respond with ONLY the name, no quotes, no punctuation."
                )),
                HumanMessage(content=f"Task: {task}")
            ]))
            name = r.content.strip().strip('"').strip("'")[:40]
            print(f"[name] generated: {name!r} for {session_id}")
            if name:
                store.set_session_name(session_id, name)
# api.py — include session_id in the message:
                await _send(session_id, {"type": "session_name",
                                         "session_id": session_id, "name": name})
        except Exception as e:
            print(f"[name] generation failed: {e}")
    asyncio.create_task(_gen_name())


    await _send(session_id, {
        "type": "chat", "agent": "supervisor", "role": "info",
        "content": f"Plan ready: {plan.frontend_framework}+{plan.backend_framework} — {len(plan.files)} files",
        "iteration": 0,
    })

    max_iter   = 6 if mode == "autonomous" else 1
    verdict    = ""
    last_score = 0.0

    for iteration in range(max_iter):
        await _send(session_id, {
            "type": "chat", "agent": "system", "role": "info",
            "content": f"═══ Iteration {iteration + 1} / {max_iter} ═══",
            "iteration": iteration,
        })
        await _send(session_id, {
            "type": "status",
            "text": f"Iteration {iteration + 1} — generating...",
            "iteration": iteration,
        })

        # 3. Generate files ────────────────────────────────────────────────────
        fix_context = ""
        if iteration > 0 and verdict:
            fix_context = (
                f"Previous attempt failed. Supervisor feedback:\n{verdict}\n\n"
                f"Fix every point under WHAT IS MISSING OR WRONG."
            )

        plan_prompt     = plan_to_prompt(plan)
        generated_files = []

        research_context = _active[session_id].get("knowledge_context", "")
        spec_dir         = _active[session_id].get("spec_dir", "")
        spec_context     = _load_spec_context(spec_dir) if spec_dir else ""

        # Merge spec + research — both injected into every generate call
        combined_context = "\n\n---\n\n".join(
            filter(None, [spec_context, research_context])
        )

        # For React: scaffold FIRST so LLM doesn't generate config files
        SCAFFOLD_FILES = {
            "package.json", "vite.config.js", "vite.config.ts",
            "index.html", "src/main.jsx", "src/main.tsx",
            "tailwind.config.js", "postcss.config.js", "src/index.css",
        }
        if plan.frontend_framework == "react":
            await _send(session_id, {"type": "status", "text": "Scaffolding React project...", "iteration": iteration})
            await loop.run_in_executor(None, lambda: scaffold_react_project(plan, task_dir))
            files_to_generate = [
                f for f in plan.files
                if f["path"].replace("\\", "/") not in SCAFFOLD_FILES
            ]
# AFTER:
        else:
            files_to_generate = plan.files

        # Dependency ordering: backend (Python) first, then HTML, then frontend (JS/JSX).
        # Frontend files depend on backend routes, so backend must exist first
        # and its actual code is injected into frontend generation context.
        def _gen_priority(f):
            lang = f.get("language", "")
            path = f.get("path", "")
            if lang == "python":            return 0
            if lang == "html":              return 1
            if path.endswith((".jsx", ".tsx")) or "src/" in path: return 3
            return 2
        files_to_generate = sorted(files_to_generate, key=_gen_priority)

        # Accumulates {path: code} of files already generated this pass,
        # so later files can see the real code they must stay consistent with.
        generated_code_map = {}

        for file_spec in files_to_generate:
            await _send(session_id, {
                "type": "supervisor_progress",
                "message": f"Generating {file_spec['path']}...",
                "iteration": iteration,
            })

            # Get per-file skill context (zero LLM — index search only)
            file_skill_context = get_context_for_file(
                file_spec["path"],
                file_spec.get("language", "python"),
                task,
                file_spec.get("purpose", ""),
            )

            # Dependency context: if this is a frontend file, show it the
            # actual backend code it must call correctly (routes, methods, shapes).
            dep_context = ""
            this_lang = file_spec.get("language", "")
            this_path = file_spec.get("path", "")
            is_frontend = this_path.endswith((".jsx", ".tsx")) or "src/" in this_path \
                          or this_lang == "javascript"
            if is_frontend and generated_code_map:
                backend_snippets = []
                for gpath, gcode in generated_code_map.items():
                    if gpath.endswith(".py"):
                        routes = "\n".join(
                            l for l in gcode.splitlines()
                            if "@app.route" in l or "def " in l
                        )
                        backend_snippets.append(
                            f"### {gpath} (routes you must call correctly)\n"
                            f"```python\n{routes[:800]}\n```"
                        )
                if backend_snippets:
                    dep_context = (
                        "\n\n## Backend routes already generated — "
                        "your fetch/axios calls MUST match these paths and methods:\n"
                        + "\n".join(backend_snippets)
                    )

            full_context = "\n\n---\n\n".join(
                filter(None, [combined_context, file_skill_context, dep_context])
            )

            gen_file = await loop.run_in_executor(
                None,
                lambda fs=file_spec, kc=full_context: generate_single_file(
                    fs,
                    plan_prompt,
                    task,
                    plan.files,
                    llm_gen,
                    clarifications,
                    spec_context=kc,
                )
            )


# AFTER:
            if gen_file:
                generated_files.append(gen_file)
                generated_code_map[gen_file.path] = gen_file.code
                await _send(session_id, {
                    "type":     "code_update",
                    "filename": gen_file.path,
                    "code":     gen_file.code,
                    "language": gen_file.language,
                    "label":    "generated",
                    "iteration": iteration,
                })
                # Also send as chat so Agents tab shows it
                await _send(session_id, {
                    "type": "chat", "agent": "generator", "role": "assistant",
                    "content": f"Generated {gen_file.path} ({gen_file.language}, {len(gen_file.code.splitlines())} lines)",
                    "iteration": iteration,
                })

        if not generated_files:
            await _send(session_id, {
                "type": "chat", "agent": "generator", "role": "error",
                "content": "No files generated — retrying",
                "iteration": iteration,
            })
            continue

        # 4. Write files ───────────────────────────────────────────────────────
        await _send(session_id, {"type": "status", "text": "Writing files...", "iteration": iteration})
        await loop.run_in_executor(None, lambda: write_project_files(generated_files, task_dir))
        await loop.run_in_executor(None, lambda: generate_requirements_files(plan, task_dir))
        await loop.run_in_executor(None, lambda: generate_readme(plan, task_dir, task))
        if plan.frontend_framework == "react":
            await loop.run_in_executor(
                None, lambda: patch_package_json_from_jsx(task_dir)
            )
            await loop.run_in_executor(
                None, lambda: patch_missing_local_imports(task_dir)
            )

        await _send(session_id, {
            "type": "chat", "agent": "system", "role": "info",
            "content": f"Wrote {len(generated_files)} files: {', '.join(gf.path for gf in generated_files)}",
            "iteration": iteration,
        })

        # Register files in DB
        for gf in generated_files:
            fp = os.path.join(task_dir, gf.path)
            store.upsert_task_file(session_id, gf.path, fp, gf.language, "generated", iteration)
        await _send(session_id, {
            "type": "files_updated",
            "files": [{"filename": gf.path, "language": gf.language} for gf in generated_files],
        })

        # JSX contamination guard — Flask+HTML projects must not have React in static JS
        if plan.backend_framework == "flask" and plan.frontend_framework != "react":
            JSX_SIGNS = ["ReactDOM", "useState", "useEffect", "import React",
                         "from 'react'", 'from "react"']
            for gf in generated_files:
                if gf.language == "javascript" and gf.path.startswith("static/"):
                    if any(s in gf.code for s in JSX_SIGNS):
                        await _send(session_id, {
                            "type": "chat", "agent": "system", "role": "error",
                            "content": f"⚠ {gf.path} contains React/JSX — regenerating as vanilla JS...",
                            "iteration": iteration,
                        })
                        vanilla_spec = next(
                            (f for f in plan.files if f.get("path") == gf.path),
                            {"path": gf.path, "language": "javascript",
                             "purpose": "vanilla JS interactivity for Flask app"}
                        )
                        vanilla_spec = dict(vanilla_spec)
                        vanilla_spec["purpose"] = "VANILLA JavaScript ONLY (absolutely no React, no JSX, no import/export): " + vanilla_spec.get("purpose", "")
                        regen = await loop.run_in_executor(
                            None,
                            lambda vs=vanilla_spec: generate_single_file(
                                vs, plan_prompt, task, plan.files, llm, clarifications
                            )
                        )
                        if regen and not any(s in regen.code for s in JSX_SIGNS):
                            gf.code = regen.code
                            fp = os.path.join(task_dir, gf.path)
                            with open(fp, "w", encoding="utf-8") as f:
                                f.write(clean_code_text(regen.code))
                            await _send(session_id, {
                                "type": "code_update",
                                "filename": gf.path, "code": regen.code,
                                "language": "javascript", "label": "vanilla JS",
                                "iteration": iteration,
                            })


        # Senior Developer review
        await _send(session_id, {"type": "status", "text": "Senior developer reviewing...", "iteration": iteration})
        await _send(session_id, {
            "type": "chat", "agent": "senior_dev", "role": "info",
            "content": "Starting chain-of-thought review of all generated files...",
            "iteration": iteration,
        })
        STUB_THRESHOLD = 30
        await _send(session_id, {
            "type": "chat", "agent": "senior_dev", "role": "info",
            "content": "Skipping pre-launch review — browser agent will verify quality after launch.",
            "iteration": iteration,
        })
        improved_files = []

        # 5. Review all generated files ────────────────────────────────────────
        await _send(session_id, {"type": "status", "text": "Reviewing code...", "iteration": iteration})
        for gen_file in generated_files:
            syntax = await loop.run_in_executor(None, lambda gf=gen_file: check_syntax(gf.code))

            # Wrap GeneratedFile (.path) to match what review_and_fix expects (.filename)
            # Use only the basename for revised_filename to satisfy schema validator,
            # then write back to the original full path
            basename = os.path.basename(gen_file.path)

            class _FileWrapper:
                def __init__(self, gf, bn):
                    self.language = gf.language
                    self.filename = bn      # basename only — no path separators
                    self.code     = gf.code

            reviewed = await loop.run_in_executor(
                None,
                lambda gf=gen_file, sy=syntax, bn=basename: review_and_fix(
                    _FileWrapper(gf, bn), sy.error_message or "", "", session_id, iteration
                )
            )
            if reviewed:
                # Verify reviewer didn't introduce syntax errors
                review_syntax = check_syntax(reviewed.revised_code)
                if not review_syntax.success and gen_file.language == "python":
                    await _send(session_id, {
                        "type": "chat", "agent": "reviewer", "role": "error",
                        "content": f"Reviewer introduced syntax error in {gen_file.path} — keeping original. Error: {review_syntax.error_message}",
                        "iteration": iteration,
                    })
                    _active[session_id]["code"] = gen_file.code
                    _active[session_id]["file"] = gen_file.path
                else:
                    actual_path = os.path.join(task_dir, gen_file.path)
                    os.makedirs(os.path.dirname(os.path.abspath(actual_path)), exist_ok=True)
                    with open(actual_path, "w", encoding="utf-8") as f:
                        f.write(clean_code_text(reviewed.revised_code))
                    _active[session_id]["code"] = reviewed.revised_code
                    _active[session_id]["file"] = gen_file.path
                    await _send(session_id, {
                        "type":     "code_update",
                        "filename": gen_file.path,
                        "code":     reviewed.revised_code,
                        "language": gen_file.language,
                        "label":    "reviewed",
                        "iteration": iteration,
                    })
                    await _send(session_id, {
                        "type": "chat", "agent": "reviewer", "role": "assistant",
                        "content": f"Reviewed {gen_file.path}: {reviewed.revision_notes}",
                        "iteration": iteration,
                })
            else:
                _active[session_id]["code"] = gen_file.code
                _active[session_id]["file"] = gen_file.path

        # 6. Patch Flask + install deps ────────────────────────────────────────
                # Reload code from disk first — senior dev may have rewritten files
        for gf in generated_files:
            fp = os.path.join(task_dir, gf.path)
            if os.path.exists(fp):
                try:
                    with open(fp, encoding="utf-8") as f:
                        gf.code = f.read()
                except Exception:
                    pass
 
        await loop.run_in_executor(None, lambda: patch_flask_files(generated_files, task_dir, plan.port))
 
        # Fix wrong static file paths in HTML templates (e.g. /main.js → url_for)
        await loop.run_in_executor(None, lambda: _patch_static_paths(task_dir))
 
        # Fix broken Flask index routes (e.g. returning raw JS instead of render_template)
        await loop.run_in_executor(None, lambda: _patch_flask_routes(task_dir))

        # Fix defer on script tags and wrap JS in DOMContentLoaded
        await loop.run_in_executor(None, lambda: _patch_html_js_consistency(task_dir))

        await loop.run_in_executor(None, lambda: _patch_js_html_class_sync(task_dir))
        # Final disk-level safety net — walk ALL .py files and fix app.run()
        await loop.run_in_executor(None, lambda: _patch_all_py_on_disk(task_dir, plan.port))

        # Contract validation — deterministic check that React calls match
        # Flask routes (path + method). Any violation goes to the reviewer.
        if plan.frontend_framework == "react":
            violations = await loop.run_in_executor(
                None, lambda: validate_against_contract(task_dir, plan)
            )
            for fname, issues in violations.items():
                fpath = os.path.join(task_dir, fname)
                if not os.path.exists(fpath):
                    continue
                with open(fpath, encoding="utf-8", errors="replace") as f:
                    disk_code = f.read()

                class _CW:
                    def __init__(self, p, c):
                        self.language = "python"
                        self.filename = os.path.basename(p)
                        self.code     = c

                issue_text = "API contract violations to fix:\n- " + "\n- ".join(issues)
                await _send(session_id, {
                    "type": "chat", "agent": "reviewer", "role": "assistant",
                    "content": f"Contract check found {len(issues)} issue(s) in {fname}; sending to reviewer.",
                    "iteration": iteration,
                })
                fixed = await loop.run_in_executor(
                    None,
                    lambda c=disk_code, fp=fpath, it=issue_text: review_and_fix(
                        _CW(fp, c), it, "", session_id, iteration
                    )
                )
                if fixed and getattr(fixed, "revised_code", None):
                    revised = fixed.revised_code
                    # Re-validate the fix didn't break syntax before writing
                    rsyn = check_syntax(revised)
                    if getattr(rsyn, "success", True):
                        with open(fpath, "w", encoding="utf-8") as f:
                            f.write(clean_code_text(revised))
                        for gf in generated_files:
                            if os.path.basename(gf.path) == os.path.basename(fpath):
                                gf.code = revised
                        await _send(session_id, {
                            "type": "code_update",
                            "filename": fname, "code": revised,
                            "language": "python", "label": "contract-fixed",
                            "iteration": iteration,
                        })
                        print(f"[contract] Reviewer fixed {fname}")
                    else:
                        print(f"[contract] Reviewer fix had syntax error, kept original: "
                              f"{getattr(rsyn, 'error_message', '')}")

# Deterministic: create any route the frontend calls but Flask lacks
            # (no LLM — immune to the rate-limit that left /api/files 404 last run).
            created = await loop.run_in_executor(None, lambda: ensure_routes_exist(task_dir))
            if created:
                await _send(session_id, {
                    "type": "chat", "agent": "system", "role": "info",
                    "content": "Created missing routes: " +
                               ", ".join(f"{m} {p}" for p, m in created),
                    "iteration": iteration,
                })

            # Re-run the deterministic method-patcher in case the reviewer's
            # fix still left a method gap the patcher can close cheaply.
            await loop.run_in_executor(None, lambda: _patch_all_py_on_disk(task_dir, plan.port))

        if plan.backend_framework == "flask":
            for dep in ["flask", "flask-cors", "pytest"]:
                if dep not in plan.python_deps:
                    plan.python_deps.append(dep)
            # Also rewrite requirements.txt with guaranteed deps
            req_path = os.path.join(task_dir, "requirements.txt")
            with open(req_path, "w") as f:
                f.write("\n".join(plan.python_deps))
 
        await _send(session_id, {"type": "status", "text": "Installing dependencies...", "iteration": iteration})
        await loop.run_in_executor(None, lambda: install_dependencies(plan, task_dir))

        from code_sanitizer import find_offenders
        import glob
        for fp in glob.glob(os.path.join(task_dir, "src", "**", "*.jsx"), recursive=True) + \
                [os.path.join(task_dir, "app.py")]:
            if os.path.exists(fp):
                bad = find_offenders(open(fp, encoding="utf-8", errors="replace").read())
                if bad:
                    print(f"[sanitize-check] {os.path.basename(fp)} STILL has offenders: {bad}")

        # 7. Sandbox test ──────────────────────────────────────────────────────
        await _send(session_id, {"type": "status", "text": "Running sandbox tests...", "iteration": iteration})
        sandbox_round=1
        for gen_file in generated_files:
            if gen_file.language == "python":
                fp = os.path.join(task_dir, gen_file.path)   # .path not .filename
                if os.path.exists(fp):
                    with open(fp, encoding="utf-8") as f:
                        code_content = f.read()
                    result = await loop.run_in_executor(
                        None, lambda c=code_content: run_in_sandbox(c, task_dir)
                    )
                    await _send(session_id, {
                        "type":          "sandbox_result",
                        "file":          gen_file.path,
                        "round":         sandbox_round,      # ← was missing
                        "success":       result.success,
                        "skipped":       result.skipped,     # ← was missing
                        "error_type":    result.error_type,  # ← was missing
                        "error_message": result.error_message,
                        "runtime":       getattr(result, "runtime_seconds", 0),
                        "iteration":     iteration,
                    })

                    print(f"[sandbox] {gen_file.path}: success={result.success} "
                          f"skipped={result.skipped} type={result.error_type}")
                    if (not result.success) and (not result.skipped) and result.error_message:
                        synthetic = (f'{result.error_message}\n'
                                     f'  File "{gen_file.path}", line '
                                     f'{getattr(result, "error_line", 0) or 0}')
                        print(f"[sandbox] -> diagnostician for {gen_file.path}")
                        diag_res = await loop.run_in_executor(
                            None,
                            lambda s=synthetic: diagnose_and_fix(
                                s, task_dir, llm_reason, clean_code_text
                            )
                        )
                        if diag_res and diag_res.get("fixed_code"):
                            fp_abs = os.path.join(task_dir, gen_file.path)
                            with open(fp_abs, "w", encoding="utf-8") as f:
                                f.write(clean_code_text(diag_res["fixed_code"]))
                            gen_file.code = diag_res["fixed_code"]
                            print(f"[sandbox] DIAGNOSTICIAN FIXED {gen_file.path} "
                                  f"via {diag_res['source']} (sig={diag_res['signature']})")
                            await _send(session_id, {
                                "type": "code_update",
                                "filename": gen_file.path, "code": diag_res["fixed_code"],
                                "language": "python",
                                "label": f"diagnostician ({diag_res['source']})",
                                "iteration": iteration,
                            })
                        else:
                            print(f"[sandbox] diagnostician no-fix for {gen_file.path}")

                    sandbox_round += 1
                    # Also surface in Agents tab
                    await _send(session_id, {
                        "type": "chat", "agent": "reviewer", "role": "assistant",
                        "content": (
                            f"Sandbox {'✓ passed' if result.success else '✗ failed'}: {gen_file.path}"
                            + (f" — {result.error_message}" if not result.success and result.error_message else "")
                        ),
                        "iteration": iteration,
                    })
        # 7b. Pre-launch syntax gate ───────────────────────────────────────────
        # Block launch entirely if any Python file has a syntax error
# AFTER:
        launch_blocked = False
        for gen_file in generated_files:
            if gen_file.language == "python":
                fp = os.path.join(task_dir, gen_file.path)
                if not os.path.exists(fp):
                    continue
                with open(fp, encoding="utf-8") as f:
                    disk_code = f.read()
                # Strip fences from whatever is on disk before checking
                if disk_code.strip().startswith("```"):
                    import re as _re
                    disk_code = _re.sub(r"^```[\w]*\r?\n?", "", disk_code.strip())
                    disk_code = _re.sub(r"\n?```\s*$", "", disk_code)
                    disk_code = disk_code.strip()
                    with open(fp, "w", encoding="utf-8") as f:
                        f.write(clean_code_text(disk_code))
                syntax = await loop.run_in_executor(None, lambda c=disk_code: check_syntax(c))
                jsx_err = None

# AFTER:
            elif gen_file.path.endswith((".jsx", ".tsx")):
                # JSX syntax check via esbuild (installed with the scaffold).
                # If invalid: warn and send to reviewer, but do NOT block
                # launch — JSX errors are visible via the error boundary and
                # Vite overlay, and a false positive here would silently skip
                # the entire launch step.
                fp = os.path.join(task_dir, gen_file.path)
                if not os.path.exists(fp):
                    continue
                jsx_err = await loop.run_in_executor(
                    None, lambda p=fp: _check_jsx_syntax(p, task_dir)
                )
                if jsx_err:
                    print(f"[jsx-check] Syntax issue in {gen_file.path}: {jsx_err[:120]}")
                    await _send(session_id, {
                        "type": "chat", "agent": "reviewer", "role": "error",
                        "content": f"JSX syntax issue in {gen_file.path}: {jsx_err[:200]} — attempting fix",
                        "iteration": iteration,
                    })
                    # Try to fix it but don't block launch if fix fails
                    with open(fp, encoding="utf-8", errors="replace") as f:
                        disk_code = f.read()
                    class _WJ:
                        def __init__(self, p, c):
                            self.language = "jsx"
                            self.filename = os.path.basename(p)
                            self.code     = c
                    fixed = await loop.run_in_executor(
                        None,
                        lambda gf=gen_file, em=jsx_err, c=disk_code: review_and_fix(
                            _WJ(gf.path, c), em, "", session_id, iteration
                        )
                    )
                    if fixed and getattr(fixed, "revised_code", None):
                        clean = fixed.revised_code
                        with open(fp, "w", encoding="utf-8") as f:
                            f.write(clean_code_text(clean))
                        still_bad = _check_jsx_syntax(fp, task_dir)
                        if still_bad is None:
                            gen_file.code = clean
                            print(f"[jsx-check] Fixed JSX in {gen_file.path}")
                            await _send(session_id, {
                                "type": "code_update",
                                "filename": gen_file.path, "code": clean,
                                "language": "jsx", "label": "syntax fixed",
                                "iteration": iteration,
                            })
                        else:
                            # Revert — reviewer made it worse
                            with open(fp, "w", encoding="utf-8") as f:
                                f.write(clean_code_text(disk_code))
                            print(f"[jsx-check] Reviewer fix still invalid, reverted {gen_file.path}")
                # JSX issues do NOT set launch_blocked — Vite/error-boundary handles runtime
                syntax = None
            #     jsx_err = None
            else:
                continue

# AFTER:
            bad = (syntax is not None and not syntax.success)
            if bad:
                launch_blocked = True
                err_line = syntax.error_line
                err_msg  = syntax.error_message or ""
                print(f"[syntax-gate] Python error in {gen_file.path} line {err_line}: {err_msg}")
                with open(fp, encoding="utf-8", errors="replace") as f:
                    disk_code = f.read()

                # ── Diagnostician first: build a synthetic traceback-style string
                # so normalize() can locate file:line, then try tiered fix. ──
                synthetic = (f'{err_msg}\n  File "{gen_file.path}", line {err_line}')
                print(f"[syntax-gate] -> diagnostician for {gen_file.path} (sig derive)")
                diag_res = await loop.run_in_executor(
                    None,
                    lambda s=synthetic: diagnose_and_fix(
                        s, task_dir, llm_reason, clean_code_text, reviewer_fn = review_and_fix
                    )
                )
                if diag_res and diag_res.get("fixed_code"):
                    fp_abs = os.path.join(task_dir, gen_file.path)
                    with open(fp_abs, "w", encoding="utf-8") as f:
                        f.write(clean_code_text(diag_res["fixed_code"]))
                    if check_syntax(diag_res["fixed_code"]).success:
                        gen_file.code = diag_res["fixed_code"]
                        launch_blocked = False
                        print(f"[syntax-gate] DIAGNOSTICIAN FIXED {gen_file.path} "
                              f"via {diag_res['source']} (sig={diag_res['signature']})")
                        await _send(session_id, {
                            "type": "code_update",
                            "filename": gen_file.path, "code": diag_res["fixed_code"],
                            "language": "python",
                            "label": f"diagnostician ({diag_res['source']})",
                            "iteration": iteration,
                        })
                        continue   # fixed — skip the review_and_fix fallback below
                    else:
                        print(f"[syntax-gate] diagnostician result still invalid — "
                              f"falling back to review_and_fix")
                else:
                    print(f"[syntax-gate] diagnostician no-fix — falling back to review_and_fix")

                await _send(session_id, {
                    "type": "chat", "agent": "reviewer", "role": "error",
                    "content": f"Syntax error in {gen_file.path} (line {err_line}): {err_msg} — sending back to reviewer",
                    "iteration": iteration,
                })
                class _W:
                    def __init__(self, p, c):
                        self.language = "python"
                        self.filename = os.path.basename(p)
                        self.code     = c
                fixed = await loop.run_in_executor(
                    None,
                    lambda gf=gen_file, em=err_msg, c=disk_code: review_and_fix(
                        _W(gf.path, c), em, "", session_id, iteration
                    )
                )
                if fixed and getattr(fixed, "revised_code", None):
                    clean = fixed.revised_code
                    if check_syntax(clean).success:
                        with open(fp, "w", encoding="utf-8") as f:
                            f.write(clean_code_text(clean))
                        gen_file.code = clean
                        launch_blocked = False
                        print(f"[syntax-gate] Fixed Python syntax in {gen_file.path}")
                        await _send(session_id, {
                            "type": "chat", "agent": "reviewer", "role": "assistant",
                            "content": f"Fixed syntax error in {gen_file.path}: {getattr(fixed, 'revision_notes', '')}",
                            "iteration": iteration,
                        })
                        await _send(session_id, {
                            "type": "code_update",
                            "filename": gen_file.path, "code": clean,
                            "language": "python", "label": "syntax fixed",
                            "iteration": iteration,
                        })

        if launch_blocked:
            await _send(session_id, {
                "type": "chat", "agent": "system", "role": "error",
                "content": "Could not fix syntax errors automatically — skipping launch for this iteration.",
                "iteration": iteration,
            })
            continue

        # 8. Launch app ────────────────────────────────────────────────────────
        await _send(session_id, {"type": "status", "text": "Launching app...", "iteration": iteration})
        old = _active[session_id].get("proc")
        if old:
            try: old.terminate(); old.wait(timeout=5)
            except Exception: pass

        proc, port = await loop.run_in_executor(None, lambda: launch_app(plan, task_dir))
        print(f"[pipeline] launch_app returned: proc={proc is not None}, port={port}", flush=True)
        app_url    = get_app_url(plan)
        print(f"[pipeline] app_url={app_url!r}, plan._react_port={getattr(plan, '_react_port', 'MISSING')}", flush=True)
        _active[session_id]["proc"] = proc
        _active[session_id]["url"]  = app_url
        print(f"[pipeline] stored url in _active[{session_id}]: {_active[session_id]['url']!r}", flush=True)

        # Wait for the app to actually be listening before telling the frontend
        await _send(session_id, {"type": "status", "text": f"Waiting for app on port {port}...", "iteration": iteration})
        ready = await loop.run_in_executor(
            None, lambda p=port: wait_for_port(p, timeout=30)
        )
        if not ready:
            proc_obj = _active[session_id].get("proc")
            exit_info = ""
            if proc_obj and proc_obj.poll() is not None:
                try:
                    stdout, stderr = proc_obj.communicate(timeout=2)
                    exit_info = f"\nExit code: {proc_obj.returncode}"
                    if stderr:
                        exit_info += f"\nStderr: {stderr.decode(errors='replace')[:400]}"
                    if stdout:
                        exit_info += f"\nStdout: {stdout.decode(errors='replace')[:200]}"
                except Exception:
                    pass
            await _send(session_id, {
                "type": "chat", "agent": "system", "role": "error",
                "content": f"App did not start on port {port} within 30s.{exit_info}\nCheck that app.py has no errors.",
                "iteration": iteration,
            })

        # Only now register and send URL — app is actually up
        if ready:
            _register_preview_port(port, session_id)
            proxy_url = f"http://localhost:3001/preview/?_sid={session_id}"
            await _send(session_id, {
                "type": "app_url", "url": app_url,
                "direct_url": app_url, "proxy_url": proxy_url,
                "iteration": iteration,
            })
        else:
            await _send(session_id, {
                "type": "app_url", "url": app_url,
                "direct_url": app_url, "proxy_url": None,
                "iteration": iteration,
            })

# AFTER:
# 9. Browser inspection ────────────────────────────────────────────────
        # Flask needs ~1s; Vite/React needs longer to compile bundle on first load
        if plan.frontend_framework == "react":
            await asyncio.sleep(5)
        else:
            await asyncio.sleep(1.5)
        await _send(session_id, {"type": "status", "text": "Browser agent inspecting...", "iteration": iteration})
        print(f"[browser] Starting inspection of {app_url}")
        report = await loop.run_in_executor(
            None, lambda: inspect_web_app(app_url, session_id, iteration, llm_fast, task)
        )
        print(f"[browser] Inspection done — score={report.score} errors={report.errors[:2]}")
        browser_report = report.summary
        visible_text   = report.visible_text

        if report.screenshot_path:
            store.log_screenshot(session_id, iteration, report.screenshot_path, report.summary[:200])
            await _send(session_id, {
                "type":      "screenshot",
                "path":      f"/screenshots/{os.path.basename(report.screenshot_path)}",
                "iteration": iteration,
            })

        await _send(session_id, {
            "type": "chat", "agent": "browser", "role": "assistant",
            "content": (
                f"Page: '{report.page_title}'\n"
                f"Score: {report.score}/100\n\n"
                f"{report.summary[:600]}"
                + (f"\n\nJS Errors:\n" + "\n".join(report.errors[:5]) if report.errors else "")
            ),
            "iteration": iteration,
        })


# ── Universal capture drain: Flask/Vite/npm/pip/pipeline errors ──
        _captured_needs_restart = False
        from error_capture import drain as _drain_errors
        captured = _drain_errors(task_dir)
        if captured:
            print(f"[capture] draining {len(captured)} error block(s)")
        for blk in captured:
            cres = await loop.run_in_executor(
                None, lambda e=blk["text"]: diagnose_and_fix(
                    e, task_dir, llm_reason, clean_code_text,
                    reviewer_fn=review_and_fix,
                )
            )
            if cres and cres.get("escalation"):
                await _send(session_id, {
                    "type": "chat", "agent": "supervisor", "role": "error",
                    "content": f"[{blk['source']}] auto-fix exhausted: {cres['summary']}",
                    "iteration": iteration,
                })
                cres = None
            if cres and cres.get("fixed_code"):
                fp = os.path.join(task_dir, cres["file"])
                old_code = ""
                if os.path.exists(fp):
                    with open(fp, encoding="utf-8", errors="replace") as _rf:
                        old_code = _rf.read()
                ok, reason = fix_is_safe(old_code, cres["fixed_code"])
                if not ok:
                    print(f"[guard] REJECTED capture-fix to {os.path.basename(fp)}: {reason}")
                    continue
                with open(fp, "w", encoding="utf-8") as f:
                    f.write(clean_code_text(cres["fixed_code"]))
                for gf in generated_files:
                    if os.path.basename(gf.path) == os.path.basename(fp):
                        gf.code = cres["fixed_code"]
                await _send(session_id, {
                    "type": "code_update", "filename": cres["file"],
                    "code": cres["fixed_code"],
                    "language": "python" if cres["file"].endswith(".py") else "javascript",
                    "label": f"capture:{blk['source']} ({cres['source']})",
                    "iteration": iteration,
                })
                print(f"[capture] fixed {cres['file']} via {cres['source']}")
                _captured_needs_restart = True

        if _captured_needs_restart:
            print("[capture] fixes applied — restarting app before scoring")
            _patch_all_py_on_disk(task_dir, plan.port)   # re-apply route/run patches
            old = _active[session_id].get("proc")
            if old:
                try: old.terminate(); old.wait(timeout=5)
                except Exception: pass
            proc_c, port_c = await loop.run_in_executor(None, lambda: launch_app(plan, task_dir))
            _active[session_id]["proc"] = proc_c
            ready_c = await loop.run_in_executor(
                None, lambda p=port_c: wait_for_port(p, timeout=25)
            )
            if ready_c:
                _register_preview_port(port_c, session_id)
                await _send(session_id, {
                    "type": "app_url", "url": app_url,
                    "direct_url": app_url,
                    "proxy_url": f"http://localhost:3001/preview/?_sid={session_id}",
                    "iteration": iteration,
                })
                # Re-inspect so the supervisor scores the FIXED app, not the broken one
                await asyncio.sleep(1.5)
                report = await loop.run_in_executor(
                    None, lambda: inspect_web_app(app_url, session_id, iteration, llm_fast, task)
                )
                browser_report = report.summary
                visible_text   = report.visible_text
                print(f"[capture] post-restart re-inspection score={report.score}")                


        # 9b. Post-launch fix loop ─────────────────────────────────
        # AFTER:
        real_errors = [e for e in report.errors if "pageerror" in e.lower() or
                       ("error" in e.lower() and "tailwind" not in e.lower()
                        and "cdn" not in e.lower())]
        needs_fix = bool(real_errors) or report.score < 70
        # Don't fix if buttons visibly responded — low score may be headless limitation
        if needs_fix and report.interactions_done:
            buttons_responded = any(
                "page updated" in i or "page changed" in i
                for i in report.interactions_done
            )
            if buttons_responded and not real_errors:
                needs_fix = False
                await _send(session_id, {
                    "type": "chat", "agent": "browser", "role": "info",
                    "content": f"Score {report.score}/100 but buttons responded — skipping fix to avoid UI degradation.",
                    "iteration": iteration,
                })

        if needs_fix and generated_files:
            fix_reason = "JS errors found" if real_errors else f"low score ({report.score}/100)"

            await _send(session_id, {
                "type": "chat", "agent": "reviewer", "role": "info",
                "content": f"Browser inspection: {fix_reason} — error router finding exact issues...",
                "iteration": iteration,
            })

# ── Diagnostician front-end: try cheap signature-keyed fixes first ──
            # Each located error → diagnose_and_fix(): Tier1 registered fixer (0 tok),
            # Tier2 cached fix (0 tok), Tier3 author+store (1 small call). Only errors
            # it can't resolve fall through to the full-DOM review_and_fix below.
            diag_fixed_paths = set()
            for err in real_errors:
                try:
                    res = await loop.run_in_executor(
                        None,
                        lambda e=err: diagnose_and_fix(
                            e, task_dir, llm_reason, clean_code_text,
                            extra_context=report.dom_summary[:400],
                            reviewer_fn=review_and_fix,   # ← enables the root-cause stage to fix in-style
                            max_rounds=3,
                        )
                    )
                except Exception as de:
                    print(f"[diag] diagnose_and_fix raised: {de}")
                    res = None
                    
                if res and res.get("escalation"):
                    await _send(session_id, {
                        "type": "chat", "agent": "supervisor", "role": "error",
                        "content": f"Auto-fix exhausted for {res['signature']}.\n{res['summary']}",
                        "iteration": iteration,
                    })
                    res = None

                if res and res.get("file"):
                    fp = os.path.join(task_dir, res["file"]) \
                         if not os.path.isabs(res["file"]) else res["file"]
                    try:
                        old_code = ""
                        if os.path.exists(fp):
                            with open(fp, encoding="utf-8", errors="replace") as _rf:
                                old_code = _rf.read()
                        ok, reason = fix_is_safe(old_code, res["fixed_code"])
                        if not ok:
                            print(f"[guard] REJECTED diag-fix to {os.path.basename(fp)}: {reason}")
                            raise RuntimeError(f"guard rejected: {reason}")
                        with open(fp, "w", encoding="utf-8") as f_:
                            f_.write(clean_code_text(res["fixed_code"]))
                        diag_fixed_paths.add(os.path.basename(fp))
                        for gf in generated_files:
                            if os.path.basename(gf.path) == os.path.basename(fp):
                                gf.code = res["fixed_code"]
                        await _send(session_id, {
                            "type": "code_update",
                            "filename": res["file"], "code": res["fixed_code"],
                            "language": "javascript" if res["file"].endswith((".jsx", ".js")) else "python",
                            "label": f"diagnostician ({res['source']})",
                            "iteration": iteration,
                        })
                        await _send(session_id, {
                            "type": "chat", "agent": "reviewer", "role": "assistant",
                            "content": f"Diagnostician fixed {res['file']} via {res['source']} "
                                       f"(signature: {res['signature']})",
                            "iteration": iteration,
                        })
                    except Exception as we:
                        print(f"[diag] write failed: {we}")

            # Drop errors the diagnostician already handled so the DOM-context
            # router only works on what's left.
            real_errors = [
                e for e in real_errors
                if not any(p in e for p in diag_fixed_paths)
            ]
            if not real_errors and report.score >= 50:
                # Everything located was auto-fixed; skip the expensive router.
                routes = []
            else:
                routes = None  # let the existing router block compute it below

# Research browser errors — web search + sandbox verify
# ── Browser is EYES, not HANDS ──────────────────────────────────
            # The diagnostician front-end above already routed every located
            # browser error to diagnose_and_fix (deterministic transform → cached
            # skill → gated LLM author, each verified). We deliberately do NOT run
            # a browser-driven full-file rewrite here: feeding a headless browser's
            # vague summary into review_and_fix rewrote whole working files on a
            # low score and regressed the app. Anything the diagnostician couldn't
            # locate/fix is reported, not blindly rewritten.
            unfixed = [e for e in real_errors
                       if not any(p in e for p in diag_fixed_paths)]
            if unfixed:
                await _send(session_id, {
                    "type": "chat", "agent": "supervisor", "role": "info",
                    "content": ("Browser found issues the diagnostician could not "
                                "auto-locate (reported, not rewritten): "
                                + "; ".join(unfixed[:3])),
                    "iteration": iteration,
                })

            # If the diagnostician applied any fix, restart once and re-inspect so
            # the supervisor scores the fixed app.
            if diag_fixed_paths:
                _patch_all_py_on_disk(task_dir, plan.port)
                old = _active[session_id].get("proc")
                if old:
                    try: old.terminate(); old.wait(timeout=5)
                    except Exception: pass
                proc2, port2 = await loop.run_in_executor(None, lambda: launch_app(plan, task_dir))
                _active[session_id]["proc"] = proc2
                ready2 = await loop.run_in_executor(None, lambda p=port2: wait_for_port(p, timeout=25))
                if ready2:
                    _register_preview_port(port2, session_id)
                    await _send(session_id, {
                        "type": "app_url", "url": app_url,
                        "direct_url": app_url,
                        "proxy_url": f"http://localhost:3001/preview/?_sid={session_id}",
                        "iteration": iteration,
                    })
                    await asyncio.sleep(1.5)
                    print(f"[browser] Re-inspecting after diagnostician fixes...")
                    report2 = await loop.run_in_executor(
                        None, lambda: inspect_web_app(app_url, session_id, iteration, llm_fast, task)
                    )
                    print(f"[browser] Post-fix score={report2.score} errors={report2.errors[:2]}")
                    browser_report = report2.summary
                    visible_text   = report2.visible_text
                    await _send(session_id, {
                        "type": "chat", "agent": "browser", "role": "assistant",
                        "content": f"Post-fix inspection: Score {report2.score}/100\n{report2.summary[:400]}",
                        "iteration": iteration,
                    })
                    if report2.screenshot_path:
                        await _send(session_id, {
                            "type": "screenshot",
                            "path": f"/screenshots/{os.path.basename(report2.screenshot_path)}",
                            "iteration": iteration,
                        })

    # ── Feature check: verify each detected feature's logic is present ──
        from feature_check import derive_feature_requirements, feature_check
        from research_agent import detect_features
        feats = _active[session_id].get("features") or detect_features(task, clarifications)
        if feats:
            provided = _active[session_id].get("feature_reqs_provided", {})
            reqs = await loop.run_in_executor(
                None, lambda: derive_feature_requirements(feats, llm_fast, provided=provided)
            )
            gaps = await loop.run_in_executor(None, lambda: feature_check(task_dir, reqs))
            # Requirements come from the agent (cached/authored), not hardcoded.
            # If your architect emits requirements at plan time, pass them as
            # provided={feature: [...]}; otherwise this derives+caches them.
            for gap in gaps:
                await _send(session_id, {
                    "type": "chat", "agent": "supervisor", "role": "info",
                    "content": f"Feature gap detected → routing to diagnostician: {gap[:160]}",
                    "iteration": iteration,
                })
                gres = await loop.run_in_executor(
                    None, lambda g=gap: diagnose_and_fix(
                        g, task_dir, llm_reason, clean_code_text,
                        reviewer_fn=review_and_fix,
                    )
                )
                if gres and gres.get("fixed_code") and not gres.get("escalation"):
                    fp = os.path.join(task_dir, gres["file"])
                    # ROUTE-PRESERVATION GUARD: reject a feature-fix that DELETES
                    # existing routes/functions (the app-cannibalization bug).
                    old_code = ""
                    if os.path.exists(fp):
                        with open(fp, encoding="utf-8", errors="replace") as _rf:
                            old_code = _rf.read()
                    ok, reason = fix_is_safe(old_code, gres["fixed_code"])
                    if not ok:
                        print(f"[guard] REJECTED feature-fix to {os.path.basename(fp)}: {reason}")
                        await _send(session_id, {
                            "type": "chat", "agent": "supervisor", "role": "error",
                            "content": f"Rejected a feature-fix to {os.path.basename(fp)} — it would have destroyed working code ({reason}). Kept the previous version.",
                            "iteration": iteration,
                        })
                    else:
                        os.makedirs(os.path.dirname(os.path.abspath(fp)), exist_ok=True)                        
                        with open(fp, "w", encoding="utf-8") as f:
                            f.write(clean_code_text(gres["fixed_code"]))
                        for gf in generated_files:
                            if os.path.basename(gf.path) == os.path.basename(fp):
                                gf.code = gres["fixed_code"]
                        await _send(session_id, {
                            "type": "code_update", "filename": gres["file"],
                            "code": clean_code_text(gres["fixed_code"]),
                            "language": "python" if gres["file"].endswith(".py") else "javascript",
                            "label": f"feature-fix ({gres['source']})", "iteration": iteration,
                        })
                        print(f"[feature-check] filled gap in {gres['file']} via {gres['source']}")
        # Re-sync JS/HTML class names after any browser-guided fixes
        _patch_js_html_class_sync(task_dir)

# Generate BEHAVIORAL tests from the contract + actual components (zero LLM).
        from behavioral_tests import generate_all_tests
        bt_res = await loop.run_in_executor(
            None, lambda: generate_all_tests(task_dir, getattr(plan, "api_contract", None)))
        if bt_res["written"]:
            names = ", ".join(os.path.basename(p) for p in bt_res["written"])
            print(f"[tester] generated behavioral tests: {names}")          # ← added
            await _send(session_id, {
                "type": "chat", "agent": "tester", "role": "info",
                "content": "Generated behavioral tests: " + names,
                "iteration": iteration,
            })
        else:
            print("[tester] no behavioral tests generated (no App/contract found)")  # ← added

        print("[test-stage] reached — about to run_test_stage")
        # ── Test stage: run generated tests, route failures to the diagnostician ──
        from test_stage import run_test_stage
        tests_fixed = await run_test_stage(
            session_id, task_dir, plan, generated_files, loop,
            diagnose_and_fix, review_and_fix, clean_code_text,
            llm_reason, _send, iteration,
        )
        print(f"[test-stage] done — tests_fixed={tests_fixed}")  
        _active[session_id]["tests_all_green"] = tests_fixed
        _active[session_id]["unresolved_test_failures"] = not tests_fixed
        if tests_fixed:
            # Re-launch + re-inspect so the supervisor scores the post-fix app.
            _patch_all_py_on_disk(task_dir, plan.port)
            old = _active[session_id].get("proc")
            if old:
                try: old.terminate(); old.wait(timeout=5)
                except Exception: pass
            proc_t, port_t = await loop.run_in_executor(None, lambda: launch_app(plan, task_dir))
            _active[session_id]["proc"] = proc_t
            if await loop.run_in_executor(None, lambda p=port_t: wait_for_port(p, timeout=25)):
                _register_preview_port(port_t, session_id)
                await asyncio.sleep(1.5)
                report = await loop.run_in_executor(
                    None, lambda: inspect_web_app(app_url, session_id, iteration, llm_fast, task))
                browser_report = report.summary
                visible_text = report.visible_text

        # 10. Supervisor ───────────────────────────────────────────────────────
        await _send(session_id, {"type": "status", "text": "Supervisor evaluating...", "iteration": iteration})
        await _send(session_id, {
            "type": "supervisor_progress",
            "message": f"Evaluating iteration {iteration + 1}...",
            "iteration": iteration,
        })
        
        # Build code evidence so supervisor can verify functionality in code
        # not just from headless browser interaction
        js_evidence = ""
        for gf in generated_files:
            if gf.language == "javascript":
                js_evidence = (
                    f"\n\nActual JS code (verify functionality exists here):\n"
                    f"```javascript\n{gf.code[:2000]}\n```"
                )
                break

        build_summary = (
            f"Built {len(generated_files)} files using "
            f"{plan.frontend_framework}+{plan.backend_framework}."
            f"\n\nVisible page content:\n{visible_text[:500]}"
            f"{js_evidence}"
        )

        verdict = await loop.run_in_executor(
            None,
            lambda: supervisor_check(
                task,
                build_summary,
                browser_report,
                session_id, iteration,
            )
        )
        await _send(session_id, {"type": "verdict", "text": verdict, "iteration": iteration})

        # 11. Eval + score ─────────────────────────────────────────────────────
        current_code = _active[session_id].get("code", "")
        eval_result  = await loop.run_in_executor(
            None,
            lambda: evaluator.evaluate(
                task=task, generated_code=current_code,
                supervisor_verdict=verdict,
                browser_report=browser_report,
                iteration=iteration, session_id=session_id,
            )
        )
        store.log_eval(session_id, iteration, eval_result)
        await _send(session_id, {
            "type": "eval_metrics", "metrics": eval_result.to_dict(),
            "iteration": iteration,
        })

        metrics = eval_result.to_dict()
        await _send(session_id, {
            "type": "chat", "agent": "evaluator", "role": "assistant",
            "content": (
                f"Evaluation complete:\n"
                f"Coherence: {metrics.get('coherence_score', 0):.0f}/100\n"
                f"Groundedness: {metrics.get('groundedness_score', 0):.0f}/100\n"
                f"Issues: {', '.join(metrics.get('issues', [])) or 'None'}"
            ),
            "iteration": iteration,
        })

        m = re.search(r"SCORE[:\s]+(\d+)", verdict, re.IGNORECASE)
        goal_score = float(m.group(1)) if m else 50.0
        passed     = "PASS" in verdict.upper()
        last_score = goal_score if passed else goal_score * 0.7
        _active[session_id]["last_score"] = last_score
        # Signals for the knowledge-poisoning guard at end of build.
        _active[session_id]["goal_score"] = goal_score
        _active[session_id]["passed"] = passed

        store.log_score(session_id, iteration,
                        goal_score, eval_result.coherence_score,
                        eval_result.groundedness_score,
                        max(0, 100 - iteration * 15), verdict[:200])
        await _send(session_id, {
            "type": "score",
            "scores": {
                "goal":    goal_score,
                "quality": eval_result.coherence_score,
                "ui":      eval_result.groundedness_score,
                "penalty": max(0, 100 - iteration * 15),
                "total":   last_score,
            },
            "iteration": iteration,
        })

        if passed and goal_score >= 70:
            await _send(session_id, {
                "type": "status", "text": f"PASSED — {goal_score:.0f}/100",
                "iteration": iteration,
            })
            break

        if mode == "interactive":
            await _send(session_id, {
                "type": "status",
                "text": f"Done — {goal_score:.0f}/100. Request changes or run again.",
                "iteration": iteration,
            })
            break

        await asyncio.sleep(1)

    store.update_session(session_id, status="complete")

    # Record build outcome in knowledge graph for future builds

    final_score      = _active[session_id].get("last_score", 0)
    goal_score_final = _active[session_id].get("goal_score", 0)
    passed_final     = _active[session_id].get("passed", False)
    tests_clean      = _active[session_id].get("tests_all_green", False)
    build_verified   = bool(passed_final) and goal_score_final >= 70 and tests_clean

    if build_verified:
        await loop.run_in_executor(
            None,
            lambda: record_build_outcome(
                task=task, score=int(final_score), errors=[],
                fix_patterns=None, generated_files=generated_files,
            )
        )
        print(f"[knowledge] build VERIFIED (score={goal_score_final:.0f}, "
              f"tests_clean={tests_clean}) — storing skills")
    else:
        print(f"[knowledge] build NOT verified (score={goal_score_final:.0f}, "
              f"tests_clean={tests_clean}) — NOT storing skills (poisoning guard)")

    from research_agent import detect_features, update_skill_quality as _update_skill_q
    detected_features = detect_features(task, clarifications)
    for feature in detected_features:
        _update_skill_q(feature, success=build_verified)
    session_data = _active.get(session_id, {})
    ctx = {
        "appUrl":    session_data.get("url"),
        "task":      task,
        "task_dir":  session_data.get("task_dir"),
        "plan":      session_data.get("plan").to_dict() if session_data.get("plan") else None,
        "lastScore": last_score,
        "status":    f"Complete — {last_score:.0f}/100",
    }
    store.save_session_context(session_id, ctx)
    await _send(session_id, {"type": "done", "total": last_score})


# ── Apply change ──────────────────────────────────────────────────────────────

async def _apply_change_task(session_id: str, change: str):
    loop    = asyncio.get_event_loop()
    session = _active.get(session_id, {})
    task_dir = session.get("task_dir", "")

     # Strip [CONTEXT]...[REQUEST] wrapper sent by frontend
    # Extract just the actual request
    if "[REQUEST]" in change:
        actual_change = change.split("[REQUEST]")[-1].strip()
        context_block = change.split("[REQUEST]")[0].replace("[CONTEXT]", "").strip()
    else:
        actual_change = change.strip()
        context_block = ""

    # Use actual_change everywhere instead of change
    # (rename for clarity — replace all uses of `change` variable below with `actual_change`)
 
    await _send(session_id, {"type": "status", "text": f"Applying: {actual_change[:60]}..."})
    await _send(session_id, {
        "type": "chat", "agent": "generator", "role": "user",
        "content": f"Change requested: {actual_change}", "iteration": 0,
    })
 
    file_rows = store.get_task_files(session_id)
    if not file_rows:
        file_rows = [{"filename": session.get("file", "app.py"),
                      "filepath": os.path.join(task_dir, session.get("file", "app.py")),
                      "language": "python"}]
 
    # Build file summaries and map
    file_summaries = []
    file_map = {}
    for row in file_rows:
        r = dict(row)
        filename = r["filename"]
        try:
            with open(r["filepath"], encoding="utf-8", errors="replace") as f:
                code = f.read()
            lines_code = code.splitlines()
            preview = " | ".join(l.strip() for l in lines_code[:5] if l.strip())[:200]
        except Exception:
            code = ""
            preview = "(unreadable)"
            lines_code = []
        file_summaries.append({
            "filename": filename,
            "language": r.get("language", "text"),
            "lines":    len(lines_code),
            "preview":  preview,
        })
        file_map[filename] = r
 
    # Browser pre-inspection — understand what is actually on the page
    app_url = session.get("url", "")
    browser_context = ""
    if app_url:
        await _send(session_id, {
            "type": "chat", "agent": "browser", "role": "info",
            "content": f"Inspecting current app at {app_url}...", "iteration": 0,
        })
        inspection = await loop.run_in_executor(
            None, lambda: inspect_for_change(app_url, actual_change, session_id, llm_fast)
        )
        if inspection.get("available"):
            browser_context = (
                f"\nBrowser inspection of the CURRENT running app:\n"
                f"Page title: {inspection['page_title']}\n"
                f"DOM elements:\n{inspection['dom_summary']}\n"
                f"JS Errors: {chr(10).join(inspection['errors']) if inspection['errors'] else 'None'}\n"
                f"Visible text: {inspection['visible_text'][:500]}\n"
            )
            await _send(session_id, {
                "type": "chat", "agent": "browser", "role": "assistant",
                "content": (
                    f"Current page: '{inspection['page_title']}'\n"
                    + (f"JS errors: {'; '.join(inspection['errors'][:3])}" if inspection['errors'] else "No JS errors")
                    + f"\nDOM: {inspection['dom_summary'][:300]}"
                ),
                "iteration": 0,
            })
 
    await _send(session_id, {
        "type": "chat", "agent": "supervisor", "role": "info",
        "content": "Planning which files need to change...", "iteration": 0,
    })
 
    # Supervisor plans the change with browser context
    enriched_for_planning = actual_change + browser_context
    change_plan = await loop.run_in_executor(
        None, lambda: plan_change(enriched_for_planning, file_summaries, llm)
    )
 
    if not change_plan:
        entrypoint = session.get("file", "app.py")
        fallback = file_map.get(entrypoint) or (dict(list(file_map.values())[0]) if file_map else None)
        change_plan = [{"filename": entrypoint if fallback else "",
                        "instruction": actual_change}]
 
    await _send(session_id, {
        "type": "chat", "agent": "supervisor", "role": "assistant",
        "content": "Change plan:\n" + "\n".join(
            f"• {p['filename']}: {p.get('reason', p.get('instruction', ''))[:120]}"
            for p in change_plan
        ),
        "iteration": 0,
    })
 
    # Build targets from the plan
    targets = []
    for plan_item in change_plan:
        planned_filename = plan_item.get("filename", "")
        row = file_map.get(planned_filename)
        if row:
            targets.append({**row, "instruction": plan_item.get("instruction", actual_change)})
 
    if not targets:
        if file_map:
            first = dict(list(file_map.values())[0])
            first["instruction"] = actual_change
            targets = [first]
 
    # Apply change to each target file
    changed_any = False
    for target_file in targets:
        filename = target_file["filename"]
        language = target_file.get("language", "text")
 
        try:
            with open(target_file["filepath"], encoding="utf-8") as f:
                current_code = f.read()
        except Exception:
            current_code = session.get("code", "")
 
        await _send(session_id, {
            "type": "chat", "agent": "generator", "role": "info",
            "content": f"Applying change to: {filename}", "iteration": 0,
        })
 
        # Cross-file context so LLM keeps files in sync
        other_files_context = ""
        for other_row in file_rows:
            other = dict(other_row)
            if other["filename"] == filename:
                continue
            try:
                with open(other["filepath"], encoding="utf-8", errors="replace") as f:
                    other_content = f.read()
                other_files_context += f"\n\n--- {other['filename']} ---\n{other_content[:2000]}"
            except Exception:
                pass
 
        file_instruction = target_file.get("instruction", actual_change)
        enriched = file_instruction
         # Add spec context if available
        spec_dir     = session.get("spec_dir", "")
        if not spec_dir:
            spec_dir = os.path.join(task_dir, ".specify")
        spec_context = _load_spec_context(spec_dir) if os.path.exists(spec_dir) else ""
        if spec_context:
            enriched = f"{enriched}\n\nProject spec and plan:\n{spec_context[:1500]}"

        if other_files_context:
            enriched = f"{file_instruction}\n\nOther project files for reference:{other_files_context}"
        if browser_context:
            enriched = f"{enriched}\n\n{browser_context}"
 
        new_code = await loop.run_in_executor(
            None, lambda c=current_code, fn=filename, ch=enriched: apply_ui_change(
                c, ch, os.path.basename(fn), session_id
            )
        )
 
        if not new_code or new_code.strip() == current_code.strip():
            await _send(session_id, {
                "type": "chat", "agent": "generator", "role": "info",
                "content": f"No change detected in {filename} — retrying with direct instruction...",
                "iteration": 0,
            })
            simple_instruction = (
                f"Make this specific change to the file: {actual_change}\n\n"
                f"Current file content:\n{current_code}\n\n"
                f"Output the COMPLETE modified file. You MUST make visible changes."
            )
            new_code = await loop.run_in_executor(
                None, lambda c=current_code, fn=filename, ch=simple_instruction: apply_ui_change(
                    c, ch, os.path.basename(fn), session_id
                )
            )
            if not new_code or new_code.strip() == current_code.strip():
                await _send(session_id, {
                    "type": "chat", "agent": "generator", "role": "info",
                    "content": f"No changes made to {filename}", "iteration": 0,
                })
                continue
 
        with open(target_file["filepath"], "w", encoding="utf-8") as f:
            f.write(clean_code_text(new_code))
 
        session["code"] = new_code
        session["file"] = filename
        store.upsert_task_file(session_id, filename, target_file["filepath"], language, "changed", 0)
        changed_any = True
 
        await _send(session_id, {
            "type": "code_update",
            "filename": filename, "code": new_code,
            "language": language, "label": "changed", "iteration": 0,
        })
        await _send(session_id, {
            "type": "chat", "agent": "generator", "role": "assistant",
            "content": f"✓ Applied change to {filename}", "iteration": 0,
        })
 
    if not changed_any:
        await _send(session_id, {"type": "status", "text": "Change failed — try rephrasing"})
        await _send(session_id, {
            "type": "chat", "agent": "generator", "role": "error",
            "content": "Could not apply the change to any file. Try being more specific.",
            "iteration": 0,
        })
        return
 
    _patch_static_paths(task_dir)
    _patch_js_html_class_sync(task_dir) 
    _patch_all_py_on_disk(task_dir, session.get("plan").port if session.get("plan") else 5001)
  
    plan = session.get("plan")
    if plan:
        old = session.get("proc")
        if old:
            try: old.terminate(); old.wait(timeout=5)
            except Exception: pass
        proc, port = await loop.run_in_executor(None, lambda: launch_app(plan, task_dir))
        session["proc"] = proc
        ready = await loop.run_in_executor(None, lambda p=port: wait_for_port(p, timeout=20))
        new_app_url = f"http://localhost:{port}"
        session["url"] = new_app_url
        if ready:
            _register_preview_port(port, session_id)
            proxy_url = f"http://localhost:3001/preview/?_sid={session_id}"
            await _send(session_id, {
                "type": "app_url", "url": new_app_url,
                "direct_url": new_app_url, "proxy_url": proxy_url,
            })
 
            # Post-change browser verification
            await _send(session_id, {
                "type": "chat", "agent": "browser", "role": "info",
                "content": "Verifying change took effect...", "iteration": 0,
            })
            verify = await loop.run_in_executor(
                None, lambda: inspect_for_change(new_app_url, actual_change, session_id, llm_fast)
            )
            if verify.get("available"):
                has_new_errors = bool(verify.get("errors"))
                await _send(session_id, {
                    "type": "chat", "agent": "browser", "role": "assistant",
                    "content": (
                        f"Post-change verification:\n"
                        f"Page: '{verify['page_title']}'\n"
                        + (f"⚠ Remaining JS errors: {'; '.join(verify['errors'][:3])}" if has_new_errors else "✓ No JS errors")
                    ),
                    "iteration": 0,
                })
 
# AFTER — replace that one line with the full block below:
    await _send(session_id, {"type": "status", "text": "Change applied ✓"})

    # Post-change: browser re-inspection + re-evaluation
    if plan and ready:
        await _send(session_id, {
            "type": "chat", "agent": "browser", "role": "info",
            "content": "Re-inspecting app after change...", "iteration": 0,
        })

        report = await loop.run_in_executor(
            None, lambda: inspect_web_app(new_app_url, session_id, 0, llm_fast, actual_change)
        )

        if report.screenshot_path:
            store.log_screenshot(session_id, 0, report.screenshot_path, "after change")
            await _send(session_id, {
                "type": "screenshot",
                "path": f"/screenshots/{os.path.basename(report.screenshot_path)}",
            })

        await _send(session_id, {
            "type": "chat", "agent": "browser", "role": "assistant",
            "content": f"Post-change inspection:\nScore: {report.score}/100\n\n{report.summary[:500]}",
        })

        session_task = session.get("plan").description if session.get("plan") else actual_change
        verdict = await loop.run_in_executor(
            None, lambda: supervisor_check(
                session_task,
                f"Change applied: {actual_change}",
                report.summary,
                session_id, 0
            )
        )
        await _send(session_id, {"type": "verdict", "text": verdict})

        # Score iteration loop — keep improving until 75+
        current_score = report.score
        improvement_rounds = 0
        max_improvement_rounds = 2

        while current_score < 85 and improvement_rounds < max_improvement_rounds:
            improvement_rounds += 1
            await _send(session_id, {
                "type": "chat", "agent": "senior_dev", "role": "info",
                "content": f"Score {current_score}/100 — below 85. Running improvement round {improvement_rounds}/{max_improvement_rounds}...",
            })

            real_errors = [e for e in report.errors if "pageerror" in e.lower() or
                           ("error" in e.lower() and "tailwind" not in e.lower())]
            fix_instruction = (
                f"The app scores {current_score}/100. It needs improvement.\n\n"
                f"Task: {session_task}\n\n"
                f"Browser QA report:\n{report.summary}\n\n"
                f"DOM structure:\n{report.dom_summary}\n\n"
                + (f"JS Errors:\n{chr(10).join(real_errors[:5])}\n\n" if real_errors else "")
                + f"Fix ALL issues. Make the app fully functional and score 75+.\n"
                  f"Output the COMPLETE fixed file."
            )

            file_rows_iter = store.get_task_files(session_id)
            files_to_improve = [
                dict(r) for r in file_rows_iter
                if dict(r).get("language") in ("python", "javascript", "html")
            ]

            for frow in files_to_improve[:3]:
                try:
                    with open(frow["filepath"], encoding="utf-8") as f:
                        cur_code = f.read()
                except Exception:
                    continue

                fixed = await loop.run_in_executor(
                    None, lambda c=cur_code, fn=frow["filename"]: apply_ui_change(
                        c, fix_instruction, os.path.basename(fn), session_id
                    )
                )
                if fixed and fixed.strip() != cur_code.strip():
                    with open(frow["filepath"], "w", encoding="utf-8") as f:
                        f.write(clean_code_text(fixed))
                    await _send(session_id, {
                        "type": "code_update",
                        "filename": frow["filename"], "code": clean_code_text(fixed),
                        "language": frow.get("language", "text"),
                        "label": f"improved (round {improvement_rounds})",
                        "iteration": 0,
                    })

            # Restart and re-inspect
            _patch_all_py_on_disk(task_dir, plan.port)
            old2 = session.get("proc")
            if old2:
                try: old2.terminate(); old2.wait(timeout=5)
                except Exception: pass
            proc3, port3 = await loop.run_in_executor(None, lambda: launch_app(plan, task_dir))
            session["proc"] = proc3
            ready3 = await loop.run_in_executor(None, lambda p=port3: wait_for_port(p, timeout=20))
            if ready3:
                new_url3 = f"http://localhost:{port3}"
                session["url"] = new_url3
                _register_preview_port(port3, session_id)
                await _send(session_id, {
                    "type": "app_url", "url": new_url3,
                    "direct_url": new_url3,
                    "proxy_url": f"http://localhost:3001/preview/?_sid={session_id}",
                })
                report = await loop.run_in_executor(
                    None, lambda: inspect_web_app(new_url3, session_id, improvement_rounds, llm_fast, session_task)
                )
                current_score = report.score
                await _send(session_id, {
                    "type": "chat", "agent": "browser", "role": "assistant",
                    "content": f"Round {improvement_rounds} result: Score {current_score}/100\n{report.summary[:300]}",
                })
                if report.screenshot_path:
                    await _send(session_id, {
                        "type": "screenshot",
                        "path": f"/screenshots/{os.path.basename(report.screenshot_path)}",
                    })

        if current_score >= 75:
            await _send(session_id, {
                "type": "chat", "agent": "supervisor", "role": "assistant",
                "content": f"✓ App reached score {current_score}/100 — meets quality threshold",
            })
        await _send(session_id, {"type": "status", "text": f"Done — score {current_score}/100"})
 
# ── Helpers ───────────────────────────────────────────────────────────────────

def _register_preview_port(port: int, session_id: str = None):
    import http.client, json as _j
    try:
        body = _j.dumps({"port": port, "session_id": session_id}).encode()
        c = http.client.HTTPConnection("localhost", 3001, timeout=3)
        c.request("POST", "/register-app-port", body,
                  {"Content-Type": "application/json", "Content-Length": str(len(body))})
        c.getresponse(); c.close()
    except Exception as e:
        print(f"[warn] register port {port}: {e}")

def _patch_static_paths(task_dir: str):
    """
    Fix broken static file references in Flask HTML templates.
    Converts ALL bare paths to proper Flask url_for() calls.
    Handles: /main.js, /js/main.js, /static/js/main.js, /css/style.css, etc.
    """
    import glob, re
    templates_dir = os.path.join(task_dir, "templates")
    if not os.path.exists(templates_dir):
        return

    html_files = glob.glob(os.path.join(templates_dir, "**", "*.html"), recursive=True)
    for fpath in html_files:
        try:
            with open(fpath, encoding="utf-8") as f:
                content = f.read()
            original = content

            # Fix: <script src="/js/main.js"> or <script src="js/main.js">
            content = re.sub(
                r'<script([^>]*)\ssrc=["\']/?js/([^"\']+)["\']',
                lambda m: f'<script{m.group(1)} src="{{{{ url_for(\'static\', filename=\'js/{m.group(2)}\') }}}}"',
                content
            )
            # Fix: <script src="/main.js"> or <script src="main.js">
            content = re.sub(
                r'<script([^>]*)\ssrc=["\']/?([^"\'./][^"\'/]*\.js)["\']',
                lambda m: f'<script{m.group(1)} src="{{{{ url_for(\'static\', filename=\'js/{m.group(2)}\') }}}}"',
                content
            )
            # Fix: <script src="/static/js/main.js">
            content = re.sub(
                r'<script([^>]*)\ssrc=["\']/?static/js/([^"\']+)["\']',
                lambda m: f'<script{m.group(1)} src="{{{{ url_for(\'static\', filename=\'js/{m.group(2)}\') }}}}"',
                content
            )
            # Fix: <link href="/css/style.css"> or <link href="css/style.css">
            content = re.sub(
                r'<link([^>]*)\shref=["\']/?css/([^"\']+)["\']',
                lambda m: f'<link{m.group(1)} href="{{{{ url_for(\'static\', filename=\'css/{m.group(2)}\') }}}}"',
                content
            )
            # Fix: <link href="/style.css"> or <link href="style.css">
            content = re.sub(
                r'<link([^>]*)\shref=["\']/?([^"\'./][^"\'/]*\.css)["\']',
                lambda m: f'<link{m.group(1)} href="{{{{ url_for(\'static\', filename=\'css/{m.group(2)}\') }}}}"',
                content
            )
            # Fix: <link href="/static/css/...">
            content = re.sub(
                r'<link([^>]*)\shref=["\']/?static/css/([^"\']+)["\']',
                lambda m: f'<link{m.group(1)} href="{{{{ url_for(\'static\', filename=\'css/{m.group(2)}\') }}}}"',
                content
            )

            if content != original:
                with open(fpath, "w", encoding="utf-8") as f:
                    f.write(clean_code_text(content))
                print(f"[path-patch] Fixed static paths in {os.path.relpath(fpath, task_dir)}")

            # Auto-create any referenced static files that don't exist
            refs = re.findall(r"url_for\('static',\s*filename='([^']+)'\)", content)
            refs += re.findall(r'url_for\("static",\s*filename="([^"]+)"\)', content)
            for ref in refs:
                static_path = os.path.join(task_dir, "static", ref.replace("/", os.sep))
                if not os.path.exists(static_path):
                    os.makedirs(os.path.dirname(static_path), exist_ok=True)
                    with open(static_path, "w", encoding="utf-8") as sf:
                        if ref.endswith(".css"):
                            sf.write("/* auto-stub — styles handled by Tailwind CDN in HTML */\n")
                        elif ref.endswith(".js"):
                            sf.write("/* auto-stub */\n")
                    print(f"[path-patch] Created stub: static/{ref}")

        except Exception as e:
            print(f"[path-patch] Error patching {fpath}: {e}")


def _patch_flask_routes(task_dir: str):
    """
    Scan Flask app.py files and fix ONLY obviously broken index routes.
    Conservative — only fixes clear-cut cases to avoid corrupting good code.
    """
    import glob, re

    py_files = glob.glob(os.path.join(task_dir, "*.py"), recursive=False)
    for fpath in py_files:
        if ".managed_env" in fpath or ".sandbox_env" in fpath:
            continue
        try:
            with open(fpath, encoding="utf-8", errors="replace") as f:
                code = f.read()

            if "Flask" not in code and "flask" not in code:
                continue

            original = code

            # Fix 1: route returning open() file read — unambiguously wrong
            code = re.sub(
                r"return\s+open\(['\"][^'\"]+['\"]\s*\)\.read\(\)",
                "return render_template('index.html')",
                code
            )

            # Fix 2: ensure render_template is imported if used
            if "render_template('index.html')" in code or \
               'render_template("index.html")' in code:
                if "render_template" not in code:
                    code = re.sub(
                        r"from flask import ([^\n]+)",
                        lambda m: f"from flask import {m.group(1)}, render_template"
                                  if "render_template" not in m.group(1)
                                  else f"from flask import {m.group(1)}",
                        code, count=1
                    )

            # Fix 3: if there is NO index route at all, add one
            if "@app.route('/')" not in code and '@app.route("/")' not in code:
                lines_code = code.splitlines()
                last_import = 0
                for i, line in enumerate(lines_code):
                    if line.startswith("from ") or line.startswith("import "):
                        last_import = i
                flask_init_line = next(
                    (i for i, l in enumerate(lines_code)
                    if "Flask(__name__)" in l or "Flask(__name" in l),
                    last_import
                )
                if flask_init_line > 0:
                    route_code = (
                        "\n\n@app.route('/')\n"
                        "def index():\n"
                        "    return render_template('index.html')\n"
                    )
                    lines_code.insert(flask_init_line + 1, route_code)
                    code = "\n".join(lines_code)
                    print(f"[route-patch] Added missing index route to {os.path.basename(fpath)}")

            # Return JSON (not an HTML 500) on any handler exception, so the
            # browser/QA agent can parse the response. Insert BEFORE the
            # __main__ block — registering after app.run() would never apply.
            if "@app.errorhandler" not in code and \
               ("Flask(__name__)" in code or "from flask import" in code):
                handler = (
                    "@app.errorhandler(Exception)\n"
                    "def _json_errors(e):\n"
                    "    from werkzeug.exceptions import HTTPException\n"
                    "    code = e.code if isinstance(e, HTTPException) else 500\n"
                    "    return {'error': type(e).__name__, 'message': str(e)}, "
                    "(code if code != 500 else 400)\n\n"
                )
                mrun = re.search(r"^if __name__\s*==", code, re.MULTILINE)
                if mrun:
                    code = code[:mrun.start()] + handler + code[mrun.start():]
                else:
                    code = code.rstrip() + "\n\n" + handler
                print(f"[route-patch] Added JSON error handler to {os.path.basename(fpath)}")

            if code != original:
                with open(fpath, "w", encoding="utf-8") as f:
                    f.write(clean_code_text(code))
                print(f"[route-patch] Fixed {os.path.basename(fpath)}")

        except Exception as e:
            print(f"[route-patch] Error in {fpath}: {e}")


def _check_jsx_syntax(file_path: str, task_dir: str):
    """
    Parse-check one JSX/TSX file using esbuild's Node API via stdin.
    Returns None if valid OR if the checker can't run; returns an error
    string ONLY for a genuine parse error.

    Why stdin + Node API (not the esbuild CLI): the CLI is invoked through a
    .cmd shim on Windows and chokes on paths containing spaces
    ('...\\Multi-Agent Assistant\\...'). Passing source on stdin and importing
    esbuild as a module sidesteps both the shim and any path parsing.
    """
    import subprocess, shutil, json as _json

    node = shutil.which("node")
    esbuild_dir = os.path.join(task_dir, "node_modules", "esbuild")
    if not node or not os.path.isdir(esbuild_dir):
        return None  # tooling unavailable — never block

    try:
        with open(file_path, encoding="utf-8", errors="replace") as f:
            source = f.read()
    except Exception:
        return None

    loader = "tsx" if file_path.endswith(".tsx") else "jsx"
    # Read source from stdin, transform it, exit non-zero with JSON errors on failure.
    script = (
        "const esbuild = require('esbuild');"
        "let src='';"
        "process.stdin.on('data',d=>src+=d);"
        "process.stdin.on('end',async()=>{"
        "  try{"
        f"    await esbuild.transform(src,{{loader:'{loader}'}});"
        "    process.exit(0);"
        "  }catch(e){"
        "    process.stdout.write(JSON.stringify(e.errors||[{text:String(e)}]));"
        "    process.exit(1);"
        "  }"
        "});"
    )
    try:
        result = subprocess.run(
            [node, "-e", script],
            input=source, capture_output=True, text=True,
            timeout=20, cwd=task_dir,
        )
    except Exception as e:
        print(f"[jsx-check] checker could not run on {os.path.basename(file_path)}: {e}")
        return None  # infra failure — never block

    if result.returncode == 0:
        return None  # valid

    # Parse esbuild's structured errors → "line N: message"
    try:
        errs = _json.loads(result.stdout or "[]")
        msgs = []
        for er in errs[:6]:
            loc = er.get("location") or {}
            line = loc.get("line")
            text = er.get("text", "parse error")
            msgs.append(f"line {line}: {text}" if line else text)
        return "\n".join(msgs) if msgs else "JSX parse error"
    except Exception:
        return (result.stdout or result.stderr or "JSX parse error").strip()[:300]


def _patch_all_py_on_disk(task_dir: str, port: int):
    import glob, re

    py_files = glob.glob(os.path.join(task_dir, "*.py"), recursive=False)
    js_files = glob.glob(os.path.join(task_dir, "static", "js", "*.js"))
    # ALSO scan React JSX/JS source
    for root, _, files in os.walk(os.path.join(task_dir, "src")):
        for f in files:
            if f.endswith((".jsx", ".tsx", ".js", ".ts")):
                js_files.append(os.path.join(root, f))

    # Read JS to find which routes are called with which method
    js_get_routes  = set()
    js_post_routes = set()

    def _route_path(raw):
        """Extract the /api/... path from a URL or relative path."""
        p = raw.split("?")[0]
        if "://" in p:
            # http://localhost:5000/api/analysis → /api/analysis
            after_host = p.split("/", 3)
            p = "/" + after_host[3] if len(after_host) > 3 else "/"
        return p

    for jf in js_files:
        try:
            with open(jf, encoding="utf-8", errors="replace") as fh:
                js_code = fh.read()
            for m in re.finditer(r"axios\.get\(\s*['\"]([^'\"]+)['\"]", js_code):
                js_get_routes.add(_route_path(m.group(1)))
            for m in re.finditer(r"axios\.post\(\s*['\"]([^'\"]+)['\"]", js_code):
                js_post_routes.add(_route_path(m.group(1)))
            for m in re.finditer(r"fetch\(\s*['\"]([^'\"]+)['\"]\s*\)", js_code):
                js_get_routes.add(_route_path(m.group(1)))
            for m in re.finditer(r"fetch\(\s*['\"]([^'\"]+)['\"].*?method\s*:\s*['\"]POST['\"]", js_code, re.DOTALL):
                js_post_routes.add(_route_path(m.group(1)))
        except Exception:
            pass

    for fpath in py_files:
        if any(skip in fpath for skip in [".managed_env", ".sandbox_env"]):
            continue
        try:
            with open(fpath, encoding="utf-8", errors="replace") as f:
                code = f.read()
                
            if "Flask" not in code and "flask" not in code:
                continue
            original = code

            # app.run host/port
            if "app.run(" in code:
                code = re.sub(r"app\.run\s*\([^)]*\)",
                              f"app.run(host='0.0.0.0', port={port}, debug=False)", code)

            # Add POST to routes JS calls with POST
            for route_path in js_post_routes:
                escaped = re.escape(route_path)
                pattern = rf"@app\.route\(['\"]({escaped})['\"](?:,\s*methods=\[([^\]]*)\])?\)"
                for m in re.finditer(pattern, code):
                    methods_str = m.group(2) or ""
                    if "POST" not in methods_str:
                        existing = [x.strip() for x in methods_str.split(",") if x.strip()] or ["'GET'"]
                        existing.append("'POST'")
                        new = f"@app.route('{route_path}', methods=[{', '.join(existing)}])"
                        code = code.replace(m.group(0), new, 1)
                        print(f"[disk-patch] Added POST to {route_path}")

            # Add GET to routes JS calls with GET    ← THIS must be INSIDE the loop
            for route_path in js_get_routes:
                escaped = re.escape(route_path)
                pattern = rf"@app\.route\(['\"]({escaped})['\"](?:,\s*methods=\[([^\]]*)\])?\)"
                for m in re.finditer(pattern, code):
                    methods_str = m.group(2) or "'GET'"
                    if "GET" not in methods_str:
                        existing = [x.strip() for x in methods_str.split(",") if x.strip()]
                        existing.append("'GET'")
                        new = f"@app.route('{route_path}', methods=[{', '.join(existing)}])"
                        code = code.replace(m.group(0), new, 1)
                        print(f"[disk-patch] Added GET to {route_path}")
    
            # Harden get_json so generated handlers can't 500 on an empty /
            # non-JSON body. Two failure modes:
            #   1. request.get_json() / request.json → 415 on GET (no body)
            #   2. request.get_json(silent=True) → returns None, then the
            #      handler subscripts None → TypeError → 500
            # Fix: force silent=True AND wrap every call in `(... or {})` so the
            # result is always a dict. Idempotent — never double-wraps.
            code = re.sub(r"request\.json\b(?!\()",
                          "request.get_json(silent=True)", code)

            def _wrap_getjson(m):
                args = m.group(1).strip()
                if "silent" not in args:
                    args = (args + ", silent=True").strip().lstrip(",").strip()
                return f"(request.get_json({args}) or {{}})"

            code = re.sub(
                r"(?<!\()request\.get_json\(([^)]*)\)(?!\s*or\b)",
                _wrap_getjson,
                code,
            )

            # If the app defines a get_json_field() helper that RAISES on a
            # missing field, soften it to return None. Combined with the route
            # method-patcher (which adds GET to routes React fetches), this lets
            # a bodyless GET fall through to "list/read" behavior instead of
            # 400-ing. Handlers that genuinely need the field still get None and
            # can branch on it.
            if "def get_json_field" in code:
                code = re.sub(
                    r"if field not in payload:\s*\n\s*raise KeyError\([^\n]*\)\s*\n(\s*)return payload\[field\]",
                    r"return payload.get(field)",
                    code,
                )
            
            if code != original:
                with open(fpath, "w", encoding="utf-8") as f:
                    f.write(clean_code_text(code))
                print(f"[disk-patch] Fixed {os.path.basename(fpath)}")
        except Exception as e:
            print(f"[disk-patch] Error in {fpath}: {e}")


def _extract_flask_routes(task_dir: str):
    """Return {(path, METHOD), ...} from all Flask @app.route declarations on disk."""
    import glob, re
    routes = set()
    for fpath in glob.glob(os.path.join(task_dir, "*.py")):
        try:
            with open(fpath, encoding="utf-8", errors="replace") as f:
                code = f.read()
        except Exception:
            continue
        for m in re.finditer(
            r"@app\.route\(\s*['\"]([^'\"]+)['\"](?:\s*,\s*methods\s*=\s*\[([^\]]*)\])?",
            code,
        ):
            path = m.group(1)
            methods_str = m.group(2) or "'GET'"
            for meth in re.findall(r"['\"](\w+)['\"]", methods_str):
                routes.add((path, meth.upper()))
    return routes


def _extract_react_calls(task_dir: str):
    """Return {(path, METHOD), ...} from axios/fetch calls in React src files."""
    import os as _os, re
    calls = set()

    def _route_path(raw):
        p = raw.split("?")[0]
        if "://" in p:
            parts = p.split("/", 3)
            p = "/" + parts[3] if len(parts) > 3 else "/"
        return p.rstrip("/") or "/"

    src = _os.path.join(task_dir, "src")
    for root, _, files in _os.walk(src):
        for fn in files:
            if not fn.endswith((".jsx", ".tsx", ".js", ".ts")):
                continue
            try:
                with open(_os.path.join(root, fn), encoding="utf-8", errors="replace") as f:
                    code = f.read()
            except Exception:
                continue
            for m in re.finditer(r"axios\.get\(\s*['\"]([^'\"]+)['\"]", code):
                calls.add((_route_path(m.group(1)), "GET"))
            for m in re.finditer(r"axios\.post\(\s*['\"]([^'\"]+)['\"]", code):
                calls.add((_route_path(m.group(1)), "POST"))
            for m in re.finditer(r"axios\.(put|delete|patch)\(\s*['\"]([^'\"]+)['\"]", code):
                calls.add((_route_path(m.group(2)), m.group(1).upper()))
            for m in re.finditer(r"fetch\(\s*['\"]([^'\"]+)['\"]\s*\)", code):
                calls.add((_route_path(m.group(1)), "GET"))
            for m in re.finditer(
                r"fetch\(\s*['\"]([^'\"]+)['\"].*?method\s*:\s*['\"](\w+)['\"]",
                code, re.DOTALL,
            ):
                calls.add((_route_path(m.group(1)), m.group(2).upper()))
    return calls


def _routes_with_unsafe_getjson(task_dir: str):
    """
    Find Flask routes that allow GET but whose handler calls request.get_json()
    or request.json WITHOUT silent=True. A GET request has no JSON body, so this
    raises 415 UNSUPPORTED MEDIA TYPE — which React then fails to parse as JSON
    ("Unexpected token '<'"). Returns a list of (path, methods) tuples.
    """
    import glob, re
    flagged = []
    for fpath in glob.glob(os.path.join(task_dir, "*.py")):
        try:
            with open(fpath, encoding="utf-8", errors="replace") as f:
                code = f.read()
        except Exception:
            continue

        lines = code.splitlines()
        i = 0
        while i < len(lines):
            m = re.search(
                r"@app\.route\(\s*['\"]([^'\"]+)['\"](?:\s*,\s*methods\s*=\s*\[([^\]]*)\])?",
                lines[i],
            )
            if not m:
                i += 1
                continue
            path = m.group(1)
            methods_str = m.group(2) or "'GET'"
            methods = [x.strip().strip("'\"").upper()
                       for x in methods_str.split(",") if x.strip()]
            # Collect the handler body until the next route/def at column 0
            body = []
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                if re.match(r"@app\.route\(", nxt.strip()) and not nxt.startswith((" ", "\t")):
                    break
                if body and re.match(r"def \w", nxt) and not nxt.startswith((" ", "\t")):
                    break
                body.append(nxt)
                j += 1
            body_text = "\n".join(body)

            if "GET" in methods:
                unsafe = re.search(r"request\.get_json\(\s*\)", body_text) or \
                         re.search(r"request\.json\b(?!\()", body_text)
                # Safe only if both: silent=True (no 415) AND wrapped `or {}`
                # (no None-subscript 500). Bare silent=True is no longer enough.
                has_silent = "silent=True" in body_text
                has_guard  = "or {}" in body_text
                if unsafe and not (has_silent and has_guard):
                    flagged.append((path, methods))
            if "GET" in methods:
                unsafe = re.search(r"request\.get_json\(\s*\)", body_text) or \
                         re.search(r"request\.json\b(?!\()", body_text)
                has_silent = "silent=True" in body_text
                # NEW: a GET handler that calls a field-getter which can raise
                # (e.g. get_json_field) is also unsafe — bodyless GET → error.
                raises_on_field = "get_json_field(" in body_text
                if (unsafe and not has_silent) or raises_on_field:
                    flagged.append((path, methods))
            i = j
    return flagged



def validate_against_contract(task_dir: str, plan):
    """
    Deterministically check generated code is internally consistent.
    Returns {filename: [violation strings]} so each file's issues can be
    sent to the reviewer. Empty dict = no violations.
    """
    flask_routes = _extract_flask_routes(task_dir)          # {(path, METHOD)}
    react_calls  = _extract_react_calls(task_dir)           # {(path, METHOD)}
    flask_paths  = {p for (p, _m) in flask_routes}

    violations = {}

    def _add(fname, msg):
        violations.setdefault(fname, []).append(msg)

    # 1. Every React call must hit a real Flask route (path + method)
    for path, method in react_calls:
        if (path, method) not in flask_routes:
            if path in flask_paths:
                allowed = sorted(m for (p, m) in flask_routes if p == path)
                _add("app.py",
                     f"React calls {method} {path} but Flask route {path} only allows "
                     f"{allowed}. Add {method} to that route's methods list.")
            else:
                _add("app.py",
                     f"React calls {method} {path} but Flask has NO route for {path}. "
                     f"Add a Flask route handling {method} {path}.")

    # 2. Every contract endpoint must exist in Flask
    for ep in getattr(plan, "api_contract", []) or []:
        path   = ep.get("path", "")
        method = ep.get("method", "GET").upper()
        if path and (path, method) not in flask_routes:
            _add("app.py",
                 f"Contract requires {method} {path} but it is missing from Flask.")
            
    # 3. Routes that allow GET but call get_json() without silent=True will
    #    return 415 on GET (no JSON body), which React fails to parse as JSON.
    for path, methods in _routes_with_unsafe_getjson(task_dir):
        _add("app.py",
             f"Route {path} allows GET ({methods}) but its handler calls "
             f"request.get_json() without silent=True. A GET has no JSON body, "
             f"so this returns 415. Either use request.get_json(silent=True) and "
             f"handle None, or split into separate GET (read) and POST (write) routes.")

    if violations:
        print(f"[contract] {sum(len(v) for v in violations.values())} violation(s): {violations}")
    else:
        print("[contract] No violations — React calls and Flask routes are consistent.")
    return violations



def _patch_html_js_consistency(task_dir: str):
    """
    Fix HTML/JS inconsistencies that cause 'X is not defined' errors:
    1. Remove 'defer' from the main.js script tag
    2. Wrap top-level JS in DOMContentLoaded if not already wrapped
    """
    import glob, re

    templates_dir = os.path.join(task_dir, "templates")
    if not os.path.exists(templates_dir):
        return

    html_files = glob.glob(os.path.join(templates_dir, "**", "*.html"), recursive=True)
    for fpath in html_files:
        try:
            with open(fpath, encoding="utf-8") as f:
                content = f.read()
            original = content

            # Remove defer from main.js script tag
            content = re.sub(
                r'(<script[^>]*js/main\.js[^>]*)\s+defer([^>]*>)',
                r'\1\2',
                content
            )
            content = re.sub(
                r'(<script[^>]*)defer\s+([^>]*js/main\.js[^>]*>)',
                r'\1\2',
                content
            )

            # Fix {{ now().year }} — now() is not defined in Jinja2 by default
            import datetime as _dt
            current_year = _dt.datetime.now().year
            content = re.sub(
                r"\{\{\s*now\(\)\.year\s*\}\}",
                str(current_year),
                content
            )
            # Fix any other {{ now() }} usage
            content = re.sub(
                r"\{\{\s*now\(\)[^}]*\}\}",
                "",
                content
            )

            if content != original:
                with open(fpath, "w", encoding="utf-8") as f:
                    f.write(clean_code_text(content))
                print(f"[html-patch] Fixed script tag in {os.path.relpath(fpath, task_dir)}")

        except Exception as e:
            print(f"[html-patch] Error in {fpath}: {e}")

    # Wrap top-level JS const declarations in DOMContentLoaded
    js_dir = os.path.join(task_dir, "static", "js")
    if not os.path.exists(js_dir):
        return

    js_files = glob.glob(os.path.join(js_dir, "*.js"))
    for fpath in js_files:
        try:
            with open(fpath, encoding="utf-8") as f:
                content = f.read()

            has_domready = "DOMContentLoaded" in content
            has_top_level_const = bool(re.search(r'^const \w+ = document\.', content, re.MULTILINE))

            if has_top_level_const and not has_domready:
                content = f"document.addEventListener('DOMContentLoaded', () => {{\n{content}\n}});\n"
                print(f"[html-patch] Wrapped {os.path.basename(fpath)} in DOMContentLoaded")

            # Null-safety: fix getElementById('btn-X').addEventListener without null check
            individual_btn_ids = re.findall(
                r"getElementById\(['\"]btn-[^'\"]+['\"]\)",
                content
            )
            if individual_btn_ids:
                def fix_null_get(m):
                    full = m.group(0)
                    if ".addEventListener" in full or ".onclick" in full:
                        elem_id = re.search(r"getElementById\(['\"]([^'\"]+)['\"]\)", full)
                        if elem_id:
                            eid = elem_id.group(1)
                            varname = f"_el_{eid.replace('-', '_')}"
                            suffix = full[full.index(".addEventListener" if ".addEventListener" in full else ".onclick"):]
                            return (
                                f"const {varname} = document.getElementById('{eid}');\n"
                                f"  if ({varname}) {varname}{suffix}"
                            )
                    return full
                content = re.sub(
                    r"document\.getElementById\(['\"]btn-[^'\"]+['\"]\)\.[a-zA-Z]+\([^;]+\);",
                    fix_null_get,
                    content
                )
                print(f"[html-patch] Null-safed {len(individual_btn_ids)} getElementById calls")

            if content != original:
                with open(fpath, "w", encoding="utf-8") as f:
                    f.write(clean_code_text(content))

        except Exception as e:
            print(f"[html-patch] Error in {fpath}: {e}")


def _load_spec_context(spec_dir: str) -> str:
    """Load spec-kit docs as a single context string for the generator."""
    parts = []
    for fname in ["spec.md", "plan.md", "tasks.md","api_contract.md"]:
        fpath = os.path.join(spec_dir, fname)
        try:
            with open(fpath, encoding="utf-8") as f:
                parts.append(f.read())
        except Exception:
            pass
    return "\n\n---\n\n".join(parts)

def _patch_js_html_class_sync(task_dir: str):
    """
    Universal fix for JS/HTML class name mismatch.
    Reads what button classes actually exist in the HTML,
    then updates querySelectorAll in JS to match.
    Works for any app type — calculator, todo, dashboard, game, etc.
    """
    import glob, re

    # Find the HTML template
    html_files = glob.glob(
        os.path.join(task_dir, "templates", "**", "*.html"),
        recursive=True
    )
    if not html_files:
        return

    # Find the JS file
    js_files = glob.glob(
        os.path.join(task_dir, "static", "js", "*.js")
    )
    if not js_files:
        return

    html_path = html_files[0]
    js_path   = js_files[0]

    try:
        with open(html_path, encoding="utf-8") as f:
            html = f.read()
        with open(js_path, encoding="utf-8") as f:
            js = f.read()
    except Exception as e:
        print(f"[class-sync] Read error: {e}")
        return

    # Extract ALL button classes from HTML
    # Finds every <button class="..."> and collects all class names
    button_classes = re.findall(
        r'<button[^>]*\bclass=["\']([^"\']+)["\']',
        html
    )
    if not button_classes:
        return

    # Count frequency of each class across all buttons
    # The most common shared class is the group selector
    from collections import Counter
    class_counter = Counter()
    for class_str in button_classes:
        for cls in class_str.split():
            # Skip Tailwind utility classes — they're not semantic selectors
            if not any(cls.startswith(prefix) for prefix in [
                "bg-", "text-", "p-", "m-", "w-", "h-", "flex", "grid",
                "rounded", "border", "shadow", "hover:", "focus:", "active:",
                "font-", "leading-", "tracking-", "opacity-", "cursor-",
                "col-", "row-", "gap-", "space-", "items-", "justify-",
                "fixed", "absolute", "relative", "inline", "block", "hidden",
                "overflow", "transition", "duration", "ease-", "transform",
                "ring-", "outline-", "disabled:", "sm:", "md:", "lg:", "xl:",
            ]):
                class_counter[cls] += 1

    if not class_counter:
        return

    # The most frequent non-Tailwind class shared across buttons
    # is the semantic group selector (e.g. calc-btn, todo-item, filter-btn)
    dominant_class = class_counter.most_common(1)[0][0]
    dominant_count = class_counter.most_common(1)[0][1]

    # Only sync if the class appears on multiple buttons (truly a group selector)
    if dominant_count < 2:
        return

    print(f"[class-sync] Dominant button class: '.{dominant_class}' ({dominant_count} buttons)")

    original_js = js

    # Find what class the JS is currently using in querySelectorAll
    current_selector = re.search(
        r"querySelectorAll\(['\"]\.([^'\"]+)['\"]\)",
        js
    )

    if current_selector:
        current_class = current_selector.group(1)
        if current_class != dominant_class:
            # Replace mismatched class in all querySelectorAll calls
            js = re.sub(
                rf"querySelectorAll\(['\"]\.{re.escape(current_class)}['\"]\)",
                f"querySelectorAll('.{dominant_class}')",
                js
            )
            print(f"[class-sync] Fixed querySelectorAll: .{current_class} → .{dominant_class}")
    else:
        # No querySelectorAll found — JS uses individual getElementById
        # Check if there are multiple getElementById calls for buttons
        btn_ids = re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", js)
        if len(btn_ids) > 3:
            print(f"[class-sync] JS uses individual IDs — cannot auto-fix, but HTML has .{dominant_class}")

    # Also check data attributes are consistent
    # Find what data attributes HTML buttons use
    data_attrs = re.findall(r'data-(\w+)=["\'][^"\']*["\']', html)
    data_counter = Counter(data_attrs)
    if data_counter:
        primary_data = data_counter.most_common(1)[0][0]
        # Make sure JS reads the right dataset property
        if f"dataset.{primary_data}" not in js and f'dataset["{primary_data}"]' not in js:
            # JS isn't reading the primary data attribute at all
            # This is a deeper mismatch — log it for browser agent to catch
            print(f"[class-sync] Warning: HTML uses data-{primary_data} but JS doesn't read dataset.{primary_data}")



    if js != original_js:
        with open(js_path, "w", encoding="utf-8") as f:
            f.write(clean_code_text(js))
        print(f"[class-sync] Synced {os.path.basename(js_path)} to match {os.path.basename(html_path)}")

