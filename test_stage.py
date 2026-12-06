"""
test_stage.py — the verification stage that finally catches BEHAVIORAL bugs
(like the empty-onClick upload button that survived four runs).

Flow:
  1. Run the generated test suites: pytest (backend) + vitest (frontend) via test_runner.
  2. Each failure → a located error string → diagnose_and_fix (Tier 0/1/2/3).
  3. Every fix write is GUARDED (route-preservation) so a test-fix can't gut the app,
     and is cleaned (clean_code_text) so no diff-leak reaches disk.
  4. Results are recorded into the feature manifest — which is also the LEARNING
     record: a build is only "learned" (safe to replay later) if its tests passed.

This is the keystone: the boot-probe proves the app RUNS; the test stage proves it
BEHAVES. A Vitest test that fireEvent.click()s the upload button and asserts a POST
fails on an empty onClick → routes to a fix → the bug is caught automatically.

WIRING (in _run_pipeline_inner, AFTER the feature-check block, BEFORE the supervisor):

    from test_stage import run_test_stage
    await run_test_stage(
        session_id, task_dir, plan, generated_files, loop,
        diagnose_and_fix, review_and_fix, clean_code_text,
        llm_reason, _send, iteration,
    )

Then re-launch + re-inspect so the supervisor scores the POST-fix app (the block
already does this after browser fixes — reuse that restart path).
"""
import os
from unittest import result


async def run_test_stage(
    session_id, task_dir, plan, generated_files, loop,
    diagnose_and_fix, review_and_fix, clean_code_text,
    llm_reason, _send, iteration,
    *, max_fix_rounds: int = 2,
):
    """Run generated tests, route failures to the diagnostician, guard the fixes,
    update the manifest. Returns True if any fix was applied (caller may restart)."""
    from test_runner import run_pytest, run_vitest, failures_to_error_strings, summarize

    from route_preservation_guard import fix_is_safe
    from feature_manifest import record_test_result

    any_fix = False
    any_verified_green = False   # a layer actually PASSED after fixing (the real signal)
    any_unresolved = False       # a layer FAILED and stayed failing after fix attempts

    # ── 1. Backend tests (pytest) — only if a test file exists ──
    has_py_tests = any(
        f.startswith("test_") or f.endswith("_test.py")
        for root, _d, files in os.walk(task_dir) for f in files
        if not any(s in root for s in (".sandbox_env", ".managed_env", "node_modules"))
    )
    # ── 1b. Frontend tests (vitest) — only if a .test.jsx exists ──
    has_js_tests = any(
        ".test." in f or ".spec." in f
        for root, _d, files in os.walk(os.path.join(task_dir, "src"))
        for f in files
    ) if os.path.isdir(os.path.join(task_dir, "src")) else False

    if not (has_py_tests or has_js_tests):
        print("[tester] no test files found — skipping test stage")     
        await _send(session_id, {
            "type": "chat", "agent": "tester", "role": "info",
            "content": "No test files generated — skipping test stage.",
            "iteration": iteration,
        })
        return False

    suites = []
    if has_py_tests:
        suites.append(("backend", run_pytest))
    if has_js_tests:
        suites.append(("frontend", run_vitest))

    for layer, runner in suites:
        print(f"[tester] running {layer} tests...")           
        await _send(session_id, {
            "type": "status",
            "text": f"Running {layer} tests...", "iteration": iteration,
        })
        result = await loop.run_in_executor(None, lambda r=runner: r(task_dir))
        print(f"[tester] {layer}: {summarize(result)} (ran={result.ran})")
        await _send(session_id, {
            "type": "chat", "agent": "tester", "role": "assistant",
            "content": f"{layer} tests: {summarize(result)}",
            "iteration": iteration,
        })

        # Record into manifest (learning record): which feature's tests passed/failed.
        # We can't always map a test → feature precisely, so record at layer level;
        # the manifest's per-feature test_status is refined by feature_check elsewhere.
        if not result.ran:
            continue

        if result.ok:
            any_verified_green = True   # passed on first run — this layer is clean
            record_test_result(task_dir, layer, "passing", summarize(result))
            await _send(session_id, {
                "type": "chat", "agent": "tester", "role": "assistant",
                "content": f"✓ {layer} tests passed ({result.passed}).",
                "iteration": iteration,
            })
            continue

        # ── 2. Failures → diagnostician, with guarded writes ──
        error_strings = failures_to_error_strings(result, task_dir)
        print(f"[tester] ✗ {layer}: {result.failed} failing — routing {len(error_strings)} to diagnostician")        
        await _send(session_id, {
            "type": "chat", "agent": "tester", "role": "error",
            "content": f"✗ {layer}: {result.failed} failing — routing to diagnostician.",
            "iteration": iteration,
        })

        for err in error_strings[:max_fix_rounds]:
            try:
                res = await loop.run_in_executor(
                    None,
                    lambda e=err: diagnose_and_fix(
                        e, task_dir, llm_reason, clean_code_text,
                        reviewer_fn=review_and_fix, max_rounds=3,
                    ),
                )
            except Exception as de:
                print(f"[test-stage] diagnose raised: {de}")
                res = None

            if res and res.get("escalation"):
                await _send(session_id, {
                    "type": "chat", "agent": "supervisor", "role": "error",
                    "content": f"Test-failure auto-fix exhausted: {res.get('summary','')[:200]}",
                    "iteration": iteration,
                })
                continue

            if res and res.get("fixed_code") and res.get("file"):
                fp = os.path.join(task_dir, res["file"]) \
                    if not os.path.isabs(res["file"]) else res["file"]
                old_code = ""
                if os.path.exists(fp):
                    old_code = open(fp, encoding="utf-8", errors="replace").read()
                ok, reason = fix_is_safe(old_code, res["fixed_code"])
                if not ok:
                    print(f"[test-stage] guard REJECTED fix to {os.path.basename(fp)}: {reason}")
                    await _send(session_id, {
                        "type": "chat", "agent": "supervisor", "role": "error",
                        "content": f"Rejected a test-fix to {os.path.basename(fp)} — "
                                   f"would have destroyed working code ({reason}).",
                        "iteration": iteration,
                    })
                    continue
                os.makedirs(os.path.dirname(os.path.abspath(fp)), exist_ok=True)
                with open(fp, "w", encoding="utf-8") as f:
                    f.write(clean_code_text(res["fixed_code"]))
                for gf in generated_files:
                    if os.path.basename(gf.path) == os.path.basename(fp):
                        gf.code = res["fixed_code"]
                any_fix = True
                await _send(session_id, {
                    "type": "code_update", "filename": res["file"],
                    "code": clean_code_text(res["fixed_code"]),
                    "language": "python" if res["file"].endswith(".py") else "javascript",
                    "label": f"test-fix ({res['source']})", "iteration": iteration,
                })
                print(f"[test-stage] fixed {res['file']} via {res['source']} "
                      f"(test failure: {res.get('signature','')})")

# ── 3. Re-run THIS suite once to see if the fix ACTUALLY worked ──
        # The fix is only real if the re-run goes GREEN. A fix that was written
        # but leaves the suite red is NOT a fix — the diagnostician may return a
        # candidate its own oracle rejected, so test_stage trusts ONLY this re-run.
        if any_fix:
            recheck = await loop.run_in_executor(None, lambda r=runner: r(task_dir))
            print(f"[tester] after fix — {layer}: {summarize(recheck)}")
            if recheck.ok:
                any_verified_green = True
                status = "passing"
                print(f"[tester] ✓ {layer} VERIFIED green after fix")
            else:
                any_unresolved = True
                status = "failing"
                print(f"[tester] ✗ {layer} STILL FAILING after fix — not a real fix")
            record_test_result(task_dir, layer, status, summarize(recheck))
            await _send(session_id, {
                "type": "chat", "agent": "tester", "role": "assistant",
                "content": f"After fix — {layer} tests: {summarize(recheck)}"
                           + ("" if recheck.ok else " (STILL FAILING — fix did not resolve it)"),
                "iteration": iteration,
            })
        else:
            # Failures existed but no fix was applied (guard-rejected, escalated,
            # or diagnostician produced nothing) → unresolved.
            any_unresolved = True
            record_test_result(task_dir, layer, "failing", summarize(result))

    # A build's tests are "clean" only if a suite went green AND nothing is left
    # failing. Returning any_fix (fix ATTEMPTED) was the false-green bug: it
    # reported success when the suite was still red, which then marked the build
    # verified and poisoned the knowledge base. Return REAL verification.
    tests_all_green = any_verified_green and not any_unresolved
    print(f"[test-stage] verified_green={any_verified_green} unresolved={any_unresolved} "
          f"→ tests_all_green={tests_all_green}")
    return tests_all_green