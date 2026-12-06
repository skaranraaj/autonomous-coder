"""
senior_dev.py — Senior Developer agent with chain-of-thought loops.

Reviews generated files, identifies issues, proposes improvements,
rewrites with better quality. Runs BEFORE the reviewer and sandbox.
"""

import os, re, json, time
from typing import Optional
from langchain_core.messages import HumanMessage, SystemMessage

SENIOR_DEV_SYSTEM = """You are a principal software engineer with 15 years experience.
You are reviewing code that was just generated for a web app task.

Your job is a 3-step chain of thought:

STEP 1 — CRITIQUE: List every problem you see:
  - Missing features the user asked for
  - Poor UX (bad layout, confusing UI, missing feedback)
  - Broken logic or incomplete routes
  - Missing error handling
  - Code smell or anti-patterns

STEP 2 — PLAN: For each problem, write a concrete fix.
  State exactly what lines/functions need to change.

STEP 3 — REWRITE: Output the complete improved file.
  Mark your output clearly:
  ---FILE: <filename>---
  <complete file contents>
  ---END---

Rules:
- Never truncate. Always output the FULL file.
- Add real data/content, never "TODO" or "lorem ipsum"
- If it's a Flask app: ensure all routes work, templates exist,
  static files are linked correctly
- If it's HTML/JS: ensure the UI is polished and functional
- Focus on making the app actually WORK and look GOOD

CRITICAL RULES — NEVER violate these:
- NEVER output a stub, placeholder, or skeleton with less content than the input
- NEVER output "Hello World", empty body tags, or minimal boilerplate
- NEVER output fewer lines than the input file
- If you cannot improve the file, output it EXACTLY as given — do not simplify it
- The rewrite MUST be a COMPLETE, FULLY FUNCTIONAL file with ALL original features preserved
"""

def senior_dev_review(
    files: list,       # list of (filename, code, language)
    task: str,
    session_id: str,
    iteration: int,
    llm,
    send_progress=None,  # async callback: send_progress(msg)
) -> list:             # returns list of (filename, improved_code)
    """
    Run the senior developer chain-of-thought review.
    Returns improved files. Falls back to originals on any error.
    """
    results = []

    for filename, code, language in files:
        try:
            if send_progress:
                # Note: this is called from a thread executor, can't await
                pass

            prompt = (
                f"Task the user wants: {task}\n\n"
                f"File: {filename} ({language})\n\n"
                f"```{language}\n{code}\n```\n\n"
                f"Run your 3-step chain of thought and output the improved file."
            )

            response = llm.invoke([
                SystemMessage(content=SENIOR_DEV_SYSTEM),
                HumanMessage(content=prompt),
            ])

            improved = _extract_file(response.content, filename, code)
            results.append((filename, improved, language))

            import store
            store.log_message(
                session_id, "senior_dev", "assistant",
                f"Reviewed {filename} — improvements applied",
                iteration
            )

        except Exception as e:
            print(f"[senior_dev] Failed on {filename}: {e}")
            results.append((filename, code, language))  # fallback to original

    return results


def _strip_fences(code: str) -> str:
    code = code.strip()
    code = re.sub(r"^```[\w]*\r?\n?", "", code)
    code = re.sub(r"\n?```\s*$", "", code)
    if "```" in code:
        blocks = re.findall(r"```[\w]*\n(.*?)```", code, re.DOTALL)
        if blocks:
            code = max(blocks, key=len)
    return code.strip()


# BEFORE — had multiple return paths, no fence stripping

# AFTER
def _extract_file(response: str, filename: str, fallback: str) -> str:
    """Extract the rewritten file from the senior dev's response."""

    # Try ---FILE: filename--- ... ---END--- pattern
    pattern = r"---FILE:.*?---\n(.*?)---END---"
    match = re.search(pattern, response, re.DOTALL | re.IGNORECASE)
    if match:
        return _strip_fences(match.group(1))

    # Try code blocks — take the largest one
    blocks = re.findall(r"```(?:\w+)?\n(.*?)```", response, re.DOTALL)
    if blocks:
        return max(blocks, key=len).strip()

    # If response is long enough, strip fences and use directly
    if len(response.strip()) > 200:
        return _strip_fences(response)

    return fallback