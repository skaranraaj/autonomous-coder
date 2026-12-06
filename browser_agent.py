# browser_agent.py
# browser_agent.py — Enhanced browser inspection agent
import os, time, subprocess, sys
from dataclasses import dataclass, field
from typing import Optional

try:
    from playwright.sync_api import sync_playwright
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False


@dataclass
class BrowserReport:
    url:               str
    screenshot_path:   Optional[str]
    page_title:        str
    visible_text:      str          # body innerText
    errors:            list         # JS console errors
    interactions_done: list         # what was clicked/filled
    dom_summary:       str          # button IDs, form fields, key elements
    summary:           str          # LLM QA summary
    score:             int = 0      # 0-100


def _take_screenshot(page, session_id: str, label: str) -> str:
    os.makedirs("screenshots", exist_ok=True)
    path = f"screenshots/{session_id}_{label}_{int(time.time())}.png"
    page.screenshot(path=path, full_page=True)
    return path


def _extract_dom_summary(page) -> str:
    """Extract key DOM elements: buttons, inputs, IDs, classes."""
    try:
        summary = page.evaluate("""() => {
            const info = [];

            // All buttons with their text and IDs
            document.querySelectorAll('button').forEach(b => {
                const id  = b.id ? `#${b.id}` : '';
                const cls = b.className ? `.${b.className.split(' ')[0]}` : '';
                const txt = b.textContent.trim().slice(0, 30);
                const onclick = b.getAttribute('onclick') || '';
                info.push(`BUTTON ${id}${cls} text="${txt}" onclick="${onclick}"`);
            });

            // All inputs
            document.querySelectorAll('input, textarea, select').forEach(i => {
                const id   = i.id ? `#${i.id}` : '';
                const type = i.type || i.tagName.toLowerCase();
                const name = i.name ? `name="${i.name}"` : '';
                info.push(`INPUT ${type} ${id} ${name}`);
            });

            // Script src references
            document.querySelectorAll('script[src]').forEach(s => {
                info.push(`SCRIPT src="${s.src}"`);
            });

            // Link href references  
            document.querySelectorAll('link[rel=stylesheet]').forEach(l => {
                info.push(`STYLE href="${l.href}"`);
            });

            // Key IDs on the page
            const allIds = [...document.querySelectorAll('[id]')]
                .map(el => `#${el.id}`)
                .slice(0, 20);
            info.push(`IDS: ${allIds.join(', ')}`);

            return info.join('\\n');
        }""")
        return summary[:3000]
    except Exception as e:
        return f"DOM extraction failed: {e}"


def inspect_web_app(url: str, session_id: str, iteration: int,
                    llm, task: str) -> BrowserReport:
    """
    Full browser inspection:
    - Navigate to URL
    - Extract DOM structure (button IDs, inputs, script paths)
    - Capture JS errors
    - Click visible buttons and record what happens
    - Take screenshot
    - Ask LLM for QA summary with specific issues
    """
    if not PLAYWRIGHT_AVAILABLE:
        return BrowserReport(
            url=url, screenshot_path=None, page_title="",
            visible_text="Playwright not installed. Run: pip install playwright && playwright install chromium",
            errors=["playwright not available"], interactions_done=[],
            dom_summary="", summary="Browser agent unavailable — install Playwright.", score=0
        )

    errors       = []
    interactions = []
    screenshot_path = None
    dom_summary  = ""
    visible_text = ""
    page_title   = ""

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page    = browser.new_page()

            # Capture ALL console output
            IGNORE_PATTERNS = [
                "cdn.tailwindcss.com",
                "tailwind",
                "react-devtools",
                "Download the React DevTools",
                "net::ERR_FAILED",
                "chrome-extension",
            ]

            def _is_real_error(msg_text: str) -> bool:
                return not any(p.lower() in msg_text.lower() for p in IGNORE_PATTERNS)

            page.on("console", lambda msg: errors.append(f"[{msg.type}] {msg.text}")
                    if msg.type == "error" and _is_real_error(msg.text) else None)
            page.on("pageerror", lambda err: errors.append(f"[pageerror] {str(err)}")
                    if _is_real_error(str(err)) else None)
        
            # Track network failures
            failed_requests = []
            page.on("requestfailed", lambda req: failed_requests.append(
                f"FAILED: {req.url.split('/')[-1]} ({req.failure})"
            ))

            try:
                page.goto(url, timeout=20000, wait_until="networkidle")
                time.sleep(1)

                page_title   = page.title()
                visible_text = page.inner_text("body")[:3000]
                dom_summary  = _extract_dom_summary(page)

                # Add failed requests to errors
                errors.extend(failed_requests[:10])

                screenshot_path = _take_screenshot(page, session_id, f"iter{iteration}")

                # Try clicking buttons and record results
                buttons = page.query_selector_all("button")
                for btn in buttons[:8]:
                    try:
                        label   = (btn.inner_text().strip()[:30] or
                                   btn.get_attribute("id") or
                                   btn.get_attribute("aria-label") or "unnamed")
                        before  = page.inner_text("body")[:500]
                        btn.click(timeout=2000)
                        time.sleep(0.4)
                        after   = page.inner_text("body")[:500]
                        changed = "→ page updated" if before != after else "→ no visible change"
                        interactions.append(f"Clicked '{label}' {changed}")
                        # DO NOT go_back — stay on the same page
                    except Exception as e:
                        interactions.append(f"Click failed on '{label}': {str(e)[:60]}")

                # Try filling inputs
                inputs = page.query_selector_all("input[type=text], input[type=number], textarea")
                for inp in inputs[:3]:
                    try:
                        inp.fill("42")
                        interactions.append("Filled input with '42'")
                    except Exception:
                        pass

            except Exception as e:
                errors.append(f"Navigation error: {e}")
            finally:
                browser.close()

    except Exception as e:
        errors.append(f"Browser launch failed: {e}")

    # LLM QA summary with full context
    from langchain_core.messages import HumanMessage, SystemMessage

    qa_prompt = f"""You are a QA engineer reviewing a web app.

Task the app should do: {task}

Page title: {page_title}
URL: {url}

DOM structure (what elements actually exist on the page):
{dom_summary}

Visible text on page:
{visible_text[:1500]}

JS/Console errors (real errors only, warnings excluded):
{chr(10).join(errors[:15]) if errors else "None"}

Button interaction results (note: headless browser may behave differently to real browser):
{chr(10).join(interactions) if interactions else "None"}

IMPORTANT: Base your assessment primarily on:
1. DOM structure — do the right elements exist (buttons, inputs, display)?
2. Real JS errors — are there actual syntax/runtime errors?
3. Visible text — does the page show expected content?

Do NOT penalise if buttons didn't visibly change text in headless mode — single-page apps often work fine in real browsers but appear static to headless interactions.

Write a QA report:
1. Does the app load correctly? (yes/no + why)
2. What UI elements are present? (from DOM)
3. What is BROKEN or MISSING based on the task?
4. Any real JS errors that need fixing?

End with: SCORE: <0-100>"""

    try:
        response    = llm.invoke([HumanMessage(content=qa_prompt)])
        summary     = response.content.strip()
        import re
        score_match = re.search(r"SCORE:\s*(\d+)", summary)
        score       = int(score_match.group(1)) if score_match else 0
    except Exception as e:
        summary = f"QA summary failed: {e}"
        score   = 0

    return BrowserReport(
        url=url,
        screenshot_path=screenshot_path,
        page_title=page_title,
        visible_text=visible_text,
        errors=errors[:20],
        interactions_done=interactions,
        dom_summary=dom_summary,
        summary=summary,
        score=score,
    )


def inspect_for_change(url: str, change_request: str,
                       session_id: str, llm) -> dict:
    """
    Lightweight inspection specifically to understand what needs changing.
    Returns a dict with dom_summary, errors, visible_text for the senior dev.
    """
    if not PLAYWRIGHT_AVAILABLE:
        return {"dom_summary": "", "errors": [], "visible_text": "",
                "page_title": "", "available": False}

    errors       = []
    dom_summary  = ""
    visible_text = ""
    page_title   = ""

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page    = browser.new_page()

            page.on("pageerror",  lambda err: errors.append(str(err)))
            page.on("console",    lambda msg: errors.append(msg.text)
                    if msg.type == "error" else None)

            failed = []
            page.on("requestfailed", lambda req: failed.append(
                f"{req.url.split('/')[-1]}: {req.failure}"
            ))

            try:
                page.goto(url, timeout=15000, wait_until="networkidle")
                time.sleep(1)
                page_title   = page.title()
                visible_text = page.inner_text("body")[:2000]
                dom_summary  = _extract_dom_summary(page)
                errors.extend(failed[:5])
            except Exception as e:
                errors.append(f"Navigation: {e}")
            finally:
                browser.close()
    except Exception as e:
        errors.append(f"Launch failed: {e}")

    return {
        "dom_summary":  dom_summary,
        "errors":       errors[:10],
        "visible_text": visible_text,
        "page_title":   page_title,
        "available":    True,
    }


def start_web_app(task_dir: str, filename: str) -> Optional[subprocess.Popen]:
    filepath   = os.path.join(task_dir, filename)
    env_python = os.path.join(
        task_dir, ".managed_env",
        "Scripts" if os.name == "nt" else "bin",
        "python.exe" if os.name == "nt" else "python"
    )
    python = env_python if os.path.exists(env_python) else sys.executable
    with open(filepath, errors="replace") as f:
        code = f.read()
    if "streamlit" in code:
        cmd = [python, "-m", "streamlit", "run", filepath,
               "--server.port=8501", "--server.headless=true"]
    elif "flask" in code or "Flask" in code:
        cmd = [python, filepath]
    elif "fastapi" in code:
        module = os.path.splitext(os.path.basename(filepath))[0]
        cmd = [python, "-m", "uvicorn", f"{module}:app", "--port=8000"]
    else:
        cmd = [python, filepath]
    proc = subprocess.Popen(cmd, cwd=task_dir,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(3)
    return proc


def detect_app_url(code: str) -> str:
    if "streamlit" in code: return "http://localhost:8501"
    if "flask"     in code: return "http://localhost:5000"
    if "gradio"    in code: return "http://localhost:7860"
    if "fastapi"   in code: return "http://localhost:8000"
    return "http://localhost:8000"









# import os, base64, time, subprocess, sys
# from dataclasses import dataclass
# from typing import Optional

# try:
#     from playwright.sync_api import sync_playwright, Page
#     PLAYWRIGHT_AVAILABLE = True
# except ImportError:
#     PLAYWRIGHT_AVAILABLE = False


# @dataclass
# class BrowserReport:
#     url: str
#     screenshot_path: Optional[str]
#     page_title: str
#     visible_text: str           # first 2000 chars of page text
#     errors: list[str]           # console errors
#     interactions_done: list[str]
#     summary: str                # LLM-generated summary of what it found


# def _take_screenshot(page, session_id: str, iteration: int) -> str:
#     os.makedirs("screenshots", exist_ok=True)
#     path = f"screenshots/{session_id}_iter{iteration}_{int(time.time())}.png"
#     page.screenshot(path=path, full_page=True)
#     return path


# def inspect_web_app(url: str, session_id: str, iteration: int,
#                     llm, task: str) -> BrowserReport:
#     """
#     Launch a browser, navigate to the URL, take a screenshot,
#     extract errors, interact with UI elements, and return a report.
#     """
#     if not PLAYWRIGHT_AVAILABLE:
#         return BrowserReport(
#             url=url,
#             screenshot_path=None,
#             page_title="",
#             visible_text="Playwright not installed. Run: pip install playwright && playwright install chromium",
#             errors=["playwright not available"],
#             interactions_done=[],
#             summary="Browser agent unavailable — install Playwright."
#         )

#     errors = []
#     interactions = []
#     screenshot_path = None

#     with sync_playwright() as p:
#         browser = p.chromium.launch(headless=True)
#         page    = browser.new_page()

#         # Capture console errors
#         page.on("console", lambda msg: errors.append(msg.text)
#                 if msg.type == "error" else None)
#         page.on("pageerror", lambda err: errors.append(str(err)))

#         try:
#             page.goto(url, timeout=15000, wait_until="networkidle")
#             time.sleep(2)  # let JS render

#             screenshot_path = _take_screenshot(page, session_id, iteration)
#             page_title      = page.title()
#             visible_text    = page.inner_text("body")[:2000]

#             # Try clicking every visible button/link and report what happens
#             buttons = page.query_selector_all("button, a, input[type=submit]")
#             for btn in buttons[:5]:   # cap at 5 interactions
#                 try:
#                     label = btn.inner_text().strip()[:40] or btn.get_attribute("aria-label") or "unnamed"
#                     btn.click(timeout=3000)
#                     time.sleep(0.5)
#                     interactions.append(f"Clicked '{label}' — page: {page.title()}")
#                     page.go_back(timeout=3000)
#                     time.sleep(0.3)
#                 except Exception as e:
#                     interactions.append(f"Could not click '{label}': {e}")

#             # Fill any visible text inputs with sample data
#             inputs = page.query_selector_all("input[type=text], input[type=email], textarea")
#             for inp in inputs[:3]:
#                 try:
#                     inp.fill("test input")
#                     interactions.append("Filled text input with 'test input'")
#                 except Exception:
#                     pass

#         except Exception as e:
#             errors.append(f"Navigation error: {e}")
#             visible_text = ""
#             page_title   = ""
#         finally:
#             browser.close()

#     # Ask LLM to summarise what it found
#     summary_prompt = (
#         f"You are a QA agent reviewing a web app for this task: {task}\n\n"
#         f"Page title: {page_title}\n"
#         f"Visible text (first 2000 chars):\n{visible_text}\n\n"
#         f"Console errors: {errors[:10]}\n"
#         f"Interactions: {interactions}\n\n"
#         f"In 3-5 sentences: does this app appear to fulfil the task? "
#         f"What works, what's broken, what's missing? "
#         f"End with: SCORE: <0-100>"
#     )
#     from langchain_core.messages import HumanMessage
#     response = llm.invoke([HumanMessage(content=summary_prompt)])
#     summary  = response.content.strip()

#     return BrowserReport(
#         url=url,
#         screenshot_path=screenshot_path,
#         page_title=page_title,
#         visible_text=visible_text,
#         errors=errors[:20],
#         interactions_done=interactions,
#         summary=summary
#     )


# def start_web_app(task_dir: str, filename: str) -> Optional[subprocess.Popen]:
#     """Start the web app and return the process handle."""
#     filepath = os.path.join(task_dir, filename)
#     env_python = os.path.join(
#         task_dir, ".managed_env",
#         "Scripts" if os.name == "nt" else "bin", "python"
#     )
#     python = env_python if os.path.exists(env_python) else sys.executable

#     # Detect framework and pick the right launcher command
#     with open(filepath) as f:
#         code = f.read()

#     if "streamlit" in code:
#         cmd = [python, "-m", "streamlit", "run", filepath,
#                "--server.port=8501", "--server.headless=true"]
#     elif "flask" in code or "Flask" in code:
#         env = os.environ.copy()
#         env["FLASK_APP"] = filepath
#         env["FLASK_ENV"] = "development"
#         cmd = [python, "-m", "flask", "run", "--port=5000"]
#     elif "gradio" in code:
#         cmd = [python, filepath]
#     elif "fastapi" in code or "uvicorn" in code:
#         module = os.path.splitext(os.path.basename(filepath))[0]
#         cmd = [python, "-m", "uvicorn", f"{module}:app", "--port=8000"]
#     else:
#         cmd = [python, filepath]

#     proc = subprocess.Popen(
#         cmd, cwd=task_dir,
#         stdout=subprocess.PIPE, stderr=subprocess.PIPE
#     )
#     time.sleep(3)   # wait for server to boot
#     return proc


# def detect_app_url(code: str) -> str:
#     """Guess the localhost URL from the framework used."""
#     if "streamlit" in code: return "http://localhost:8501"
#     if "flask"     in code: return "http://localhost:5000"
#     if "gradio"    in code: return "http://localhost:7860"
#     if "fastapi"   in code: return "http://localhost:8000"
#     return "http://localhost:8000"