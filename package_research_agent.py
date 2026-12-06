"""
package_research_agent.py — Researches packages, experiments in sandbox,
stores verified installation knowledge as skill.md files.

Karpathy LLM-wiki format: every skill.md is self-contained, executable,
and contains ONLY verified information. No prose, no filler.

Token budget: ~500 tokens per LLM call (small model only).
LLM used for: extracting install commands from web content only.
Everything else: subprocess sandbox, PyPI API, regex parsing.
"""

import os
import re
import sys
import json
import time
import shutil
import hashlib
import subprocess
import urllib.request
from pathlib import Path
from typing import Optional

# ── Storage ───────────────────────────────────────────────────────────────────

SKILLS_DIR   = Path("knowledge") / "skills" / "packages"
GRAPH_FILE   = Path("knowledge") / "package_graph.json"
SKILLS_DIR.mkdir(parents=True, exist_ok=True)

# Re-research threshold — if quality drops below this, refresh skill
REFRESH_THRESHOLD = 0.4

# Sandbox timeout for install experiments
SANDBOX_TIMEOUT = 60  # seconds


# ── Skill format (Karpathy LLM-wiki) ─────────────────────────────────────────

SKILL_TEMPLATE = """\
# package: {name}
type: {pkg_type}
pip_name: {pip_name}
install_cmd: {install_cmd}
verify_cmd: {verify_cmd}
deps: {deps}
alternatives: {alternatives}
needs_daemon: {needs_daemon}
last_verified: {last_verified}
quality: {quality}
platform: {platform}
---
{setup_section}
"""

SETUP_SECTION_TEMPLATE = """\
## setup_script
```python
{setup_script}
```

## daemon_start
```
{daemon_start}
```

## notes
{notes}
"""


def _skill_path(name: str) -> Path:
    return SKILLS_DIR / f"{_slug(name)}.md"


def _slug(name: str) -> str:
    return re.sub(r'[^a-z0-9_]', '_', name.lower())


def _parse_skill(path: Path) -> dict:
    """Parse a skill.md file into a dict. Fast — no LLM."""
    try:
        content = path.read_text(encoding="utf-8")
        lines   = content.split("---")[0].strip().splitlines()
        meta    = {}
        for line in lines:
            if ": " in line and not line.startswith("#"):
                k, v = line.split(": ", 1)
                meta[k.strip()] = v.strip()
        # Extract setup_script from code block
        script_match = re.search(r'## setup_script\n```python\n(.*?)```',
                                  content, re.DOTALL)
        meta["setup_script"] = script_match.group(1).strip() if script_match else ""
        daemon_match = re.search(r'## daemon_start\n```\n(.*?)```',
                                  content, re.DOTALL)
        meta["daemon_cmd"] = daemon_match.group(1).strip() if daemon_match else ""
        notes_match = re.search(r'## notes\n(.*?)(?:\n##|\Z)', content, re.DOTALL)
        meta["notes"] = notes_match.group(1).strip() if notes_match else ""
        meta["quality"] = float(meta.get("quality", 0.5))
        return meta
    except Exception:
        return {}


def _write_skill(name: str, data: dict):
    """Write a skill.md file. Only stores verified, actionable information."""
    setup_section = SETUP_SECTION_TEMPLATE.format(
        setup_script = data.get("setup_script", "# No setup script needed"),
        daemon_start = data.get("daemon_start", "# No daemon required"),
        notes        = data.get("notes", ""),
    )
    content = SKILL_TEMPLATE.format(
        name         = name,
        pkg_type     = data.get("pkg_type", "pip"),
        pip_name     = data.get("pip_name", name),
        install_cmd  = data.get("install_cmd", f"pip install {name}"),
        verify_cmd   = data.get("verify_cmd", f"python -c \"import {_slug(name)}\""),
        deps         = data.get("deps", "[]"),
        alternatives = data.get("alternatives", "[]"),
        needs_daemon = data.get("needs_daemon", "false"),
        last_verified= data.get("last_verified", time.strftime("%Y-%m-%d")),
        quality      = data.get("quality", 0.5),
        platform     = data.get("platform", "all"),
        setup_section= setup_section,
    )
    _skill_path(name).write_text(content, encoding="utf-8")
    print(f"[pkg-research] Stored skill: {_slug(name)}.md")


# ── Graph relations ───────────────────────────────────────────────────────────

def _load_graph() -> dict:
    if GRAPH_FILE.exists():
        try:
            return json.loads(GRAPH_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_graph(graph: dict):
    GRAPH_FILE.write_text(json.dumps(graph, indent=2), encoding="utf-8")


def _add_relation(src: str, relation: str, target: str):
    """Add graph edge: src --relation--> target."""
    graph = _load_graph()
    key   = _slug(src)
    if key not in graph:
        graph[key] = []
    entry = {"relation": relation, "target": _slug(target)}
    if entry not in graph[key]:
        graph[key].append(entry)
    _save_graph(graph)


def _get_relations(name: str) -> list:
    graph = _load_graph()
    return graph.get(_slug(name), [])


# ── Sandbox experiments ───────────────────────────────────────────────────────

def _experiment_pip_install(pip_name: str, python_exe: str) -> bool:
    """Try pip installing in a temp venv. Returns True if success."""
    import tempfile, venv as venv_mod
    tmp = tempfile.mkdtemp(prefix="pkg_research_")
    try:
        venv_mod.create(tmp, with_pip=True)
        pip = os.path.join(
            tmp,
            "Scripts" if sys.platform == "win32" else "bin",
            "pip.exe" if sys.platform == "win32" else "pip"
        )
        if not os.path.exists(pip):
            return False
        r = subprocess.run(
            [pip, "install", pip_name, "-q", "--dry-run"],
            capture_output=True, timeout=SANDBOX_TIMEOUT,
        )
        return r.returncode == 0
    except Exception:
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _experiment_import(import_name: str) -> bool:
    """Try importing the package in a subprocess."""
    r = subprocess.run(
        [sys.executable, "-c", f"import {import_name}"],
        capture_output=True, timeout=10,
    )
    return r.returncode == 0


def _experiment_command(cmd: str) -> bool:
    """Run a shell command and check exit code."""
    try:
        r = subprocess.run(
            cmd, shell=True, capture_output=True, timeout=30
        )
        return r.returncode == 0
    except Exception:
        return False


# ── Web research (minimal, targeted) ─────────────────────────────────────────

def _pypi_info(name: str) -> Optional[dict]:
    """Get package info from PyPI API. No LLM needed."""
    try:
        url = f"https://pypi.org/pypi/{name}/json"
        req = urllib.request.Request(
            url, headers={"User-Agent": "autonomous-coder/1.0"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status == 200:
                data = json.loads(resp.read())
                info = data.get("info", {})
                return {
                    "name":    info.get("name", name),
                    "summary": info.get("summary", ""),
                    "requires": info.get("requires_dist", []) or [],
                    "home_page": info.get("home_page", ""),
                }
    except Exception:
        pass
    return None


def _search_install_commands(package_name: str, llm) -> dict:
    """
    Search web for installation instructions.
    Token budget: ~400 tokens.
    Returns: {install_cmd, verify_cmd, needs_daemon, daemon_start, notes}
    """
    try:
        from knowledge_agent import _search_web, _extract_content
        results = _search_web(
            f"{package_name} python install guide daemon setup windows linux",
            max_results=2
        )
        if not results:
            return {}

        # Extract only the first meaningful result
        content = ""
        for r in results:
            extracted = _extract_content(r["url"]) if r.get("url") else r.get("snippet", "")
            if extracted and len(extracted) > 100:
                content = extracted[:1500]  # hard cap — token budget
                break
        if not content:
            content = "\n".join(r.get("snippet", "") for r in results)[:800]

        # Ask LLM for ONLY the structured data we need — very short prompt
        from langchain_core.messages import HumanMessage, SystemMessage
        response = llm.invoke([
            SystemMessage(content=(
                "Extract installation commands. Respond ONLY with JSON, no other text:\n"
                '{"install_cmd": "...", "verify_cmd": "...", '
                '"needs_daemon": true/false, "daemon_start": "...", '
                '"pip_name": "...", "alternatives": ["..."], "notes": "one sentence max"}'
            )),
            HumanMessage(content=(
                f"Package: {package_name}\n"
                f"Platform: {sys.platform}\n\n"
                f"Content:\n{content}"
            ))
        ])

        raw  = response.content.strip()
        # Strip markdown fences if present
        raw  = re.sub(r'^```(?:json)?\n?', '', raw)
        raw  = re.sub(r'\n?```$', '', raw).strip()
        return json.loads(raw)

    except Exception as e:
        print(f"[pkg-research] LLM extraction failed: {e}")
        return {}


# ── Main research function ────────────────────────────────────────────────────

def research_package(name: str, task_dir: str, llm=None) -> dict:
    """
    Research a package and return verified installation instructions.
    Checks skill cache first (zero cost), then experiments, then web research.

    Returns skill dict ready for use by package_resolver.
    """
    clean = _slug(name)
    path  = _skill_path(name)

    # 1. Check skill cache — return immediately if fresh and high quality
    if path.exists():
        skill = _parse_skill(path)
        quality = skill.get("quality", 0.0)
        last    = skill.get("last_verified", "")

        # Refresh if stale (>30 days) or low quality
        days_old = 999
        try:
            ts       = time.strptime(last, "%Y-%m-%d")
            days_old = (time.time() - time.mktime(ts)) / 86400
        except Exception:
            pass

        if quality >= REFRESH_THRESHOLD and days_old < 30:
            print(f"[pkg-research] Cache hit: {clean}.md (quality={quality:.2f})")
            return skill

        print(f"[pkg-research] Refreshing: {clean}.md (quality={quality:.2f}, age={days_old:.0f}d)")

    print(f"[pkg-research] Researching: {name}")

    # 2. Check PyPI first (zero LLM cost)
    pypi = _pypi_info(name)
    if pypi:
        # It's a pip package
        skill_data = {
            "pkg_type":    "pip",
            "pip_name":    pypi["name"],
            "install_cmd": f"pip install {pypi['name']}",
            "verify_cmd":  f"python -c \"import {clean}\"",
            "deps":        str([r.split(";")[0].strip() for r in pypi["requires"][:5]]),
            "alternatives": "[]",
            "needs_daemon": "false",
            "daemon_start": "",
            "setup_script": "",
            "notes":       pypi.get("summary", "")[:100],
            "quality":     0.7,
            "last_verified": time.strftime("%Y-%m-%d"),
            "platform":    "all",
        }

        # Experiment: verify pip install works (dry-run)
        if _experiment_pip_install(pypi["name"], sys.executable):
            skill_data["quality"] = 0.8
            print(f"[pkg-research] {name} → pip (verified via dry-run)")
        else:
            print(f"[pkg-research] {name} → pip (on PyPI but dry-run failed)")

        _write_skill(name, skill_data)
        _add_relation(name, "type", "pip")
        return skill_data

    # 3. Not on PyPI — try stdlib check
    if _experiment_import(clean):
        skill_data = {
            "pkg_type":    "stdlib",
            "pip_name":    "",
            "install_cmd": "# stdlib — no install needed",
            "verify_cmd":  f"python -c \"import {clean}\"",
            "deps":        "[]",
            "alternatives": "[]",
            "needs_daemon": "false",
            "daemon_start": "",
            "setup_script": "",
            "notes":       "Python standard library module",
            "quality":     1.0,
            "last_verified": time.strftime("%Y-%m-%d"),
            "platform":    "all",
        }
        _write_skill(name, skill_data)
        _add_relation(name, "type", "stdlib")
        return skill_data

    # 4. Not pip, not stdlib — web research (1 LLM call)
    web_data = {}
    if llm:
        web_data = _search_install_commands(name, llm)

    # Determine install strategy from web research
    install_cmd  = web_data.get("install_cmd", "")
    needs_daemon = web_data.get("needs_daemon", False)
    pip_alt      = web_data.get("pip_name", "")
    alternatives = web_data.get("alternatives", [])

    # Experiment: try the install command in sandbox
    verified = False
    if install_cmd and install_cmd.startswith("pip install"):
        pip_pkg = install_cmd.replace("pip install", "").strip().split()[0]
        verified = _experiment_pip_install(pip_pkg, sys.executable)

    # Build setup script for daemon packages
    setup_script = ""
    daemon_start = web_data.get("daemon_start", "")
    if needs_daemon:
        setup_script = _generate_daemon_setup(
            name, install_cmd, daemon_start, web_data
        )
        # Write the setup script to task_dir so app can call it
        if setup_script and task_dir:
            script_path = os.path.join(task_dir, f"{clean}_setup.py")
            with open(script_path, "w", encoding="utf-8") as f:
                f.write(setup_script)
            print(f"[pkg-research] Daemon setup script: {clean}_setup.py")

    skill_data = {
        "pkg_type":    "system-daemon" if needs_daemon else "system",
        "pip_name":    pip_alt or "",
        "install_cmd": install_cmd or _guess_system_install(name),
        "verify_cmd":  web_data.get("verify_cmd", f"{name} --version"),
        "deps":        str(alternatives[:3]),
        "alternatives": str(alternatives),
        "needs_daemon": str(needs_daemon).lower(),
        "daemon_start": daemon_start,
        "setup_script": setup_script,
        "notes":       web_data.get("notes", "")[:150],
        "quality":     0.8 if verified else 0.5,
        "last_verified": time.strftime("%Y-%m-%d"),
        "platform":    "win32" if sys.platform == "win32" else sys.platform,
    }

    _write_skill(name, skill_data)

    # Store graph relations
    _add_relation(name, "type", "system-daemon" if needs_daemon else "system")
    for alt in alternatives[:3]:
        _add_relation(name, "alternative", alt)
        _add_relation(alt, "replaces", name)
    if pip_alt:
        _add_relation(name, "pip_client", pip_alt)

    # Attempt actual system install
    _run_system_install(skill_data["install_cmd"], name)

    return skill_data


def _generate_daemon_setup(name: str, install_cmd: str,
                            daemon_start: str, web_data: dict) -> str:
    """
    Generate a Python setup script for daemon packages.
    This script is written to task_dir and called before the app starts.
    """
    clean = _slug(name)
    return f'''\
"""
{name} daemon setup — auto-generated by package_research_agent.
Run this once before starting the main app.
"""
import subprocess
import sys
import shutil
import time

def setup_{clean}():
    """Install and start {name} daemon."""

    # Check if already running
    check = subprocess.run(
        "{daemon_start or f'{name} --version'}",
        shell=True, capture_output=True
    )
    if check.returncode == 0:
        print("[{name}] Already running ✓")
        return True

    # Install
    install_cmd = "{install_cmd}"
    if install_cmd and install_cmd != "# unknown":
        print(f"[{name}] Installing: {{install_cmd}}")
        r = subprocess.run(install_cmd, shell=True, capture_output=True, timeout=120)
        if r.returncode != 0:
            print(f"[{name}] Install failed: {{r.stderr.decode()[:200]}}")
            print(f"[{name}] Run manually: {{install_cmd}}")
            return False

    # Start daemon
    daemon_cmd = "{daemon_start}"
    if daemon_cmd:
        print(f"[{name}] Starting daemon: {{daemon_cmd}}")
        subprocess.Popen(daemon_cmd, shell=True)
        time.sleep(2)

        # Verify
        verify = subprocess.run(
            "{daemon_start or f'{name} --version'}",
            shell=True, capture_output=True
        )
        if verify.returncode == 0:
            print(f"[{name}] Daemon started ✓")
            return True
        else:
            print(f"[{name}] Daemon start failed — continuing with mock")
            return False

    return True

if __name__ == "__main__":
    success = setup_{clean}()
    sys.exit(0 if success else 1)
'''


def _guess_system_install(name: str) -> str:
    """Guess the system install command based on platform."""
    if sys.platform == "win32":
        return f"choco install {name} -y"
    elif sys.platform == "darwin":
        return f"brew install {name}"
    else:
        return f"sudo apt-get install -y {name}"


def _run_system_install(install_cmd: str, name: str):
    """Attempt to run the system install command."""
    if not install_cmd or install_cmd.startswith("#"):
        return
    if install_cmd.startswith("pip install"):
        return  # handled by pip installer

    # Detect package manager availability
    if "choco" in install_cmd and not shutil.which("choco"):
        print(f"[pkg-research] choco not found — skipping system install of {name}")
        print(f"[pkg-research] Install manually: {install_cmd}")
        return
    if "brew" in install_cmd and not shutil.which("brew"):
        print(f"[pkg-research] brew not found — skipping system install of {name}")
        return
    if "apt-get" in install_cmd and not shutil.which("apt-get"):
        print(f"[pkg-research] apt-get not found — skipping system install of {name}")
        return

    print(f"[pkg-research] Running: {install_cmd}")
    try:
        r = subprocess.run(
            install_cmd, shell=True,
            capture_output=True, timeout=120
        )
        if r.returncode == 0:
            print(f"[pkg-research] System installed {name} ✓")
        else:
            err = r.stderr.decode(errors="replace")[:150]
            print(f"[pkg-research] System install failed: {err}")
            print(f"[pkg-research] Run manually as admin: {install_cmd}")
    except subprocess.TimeoutExpired:
        print(f"[pkg-research] System install timed out — run manually: {install_cmd}")
    except Exception as e:
        print(f"[pkg-research] Error: {e}")


# ── Update skill quality after build ─────────────────────────────────────────

def update_package_quality(name: str, success: bool):
    """Called after build — updates skill quality score."""
    path = _skill_path(name)
    if not path.exists():
        return
    skill = _parse_skill(path)
    delta = 0.1 if success else -0.1
    skill["quality"] = max(0.0, min(1.0, skill.get("quality", 0.5) + delta))
    skill["last_verified"] = time.strftime("%Y-%m-%d")
    _write_skill(name, skill)
    print(f"[pkg-research] Updated {name} quality: {skill['quality']:.2f}")


# ── Integration with package_resolver ────────────────────────────────────────

def get_skill_for_resolver(name: str, task_dir: str, llm=None) -> dict:
    """
    Called by package_resolver for unknown packages.
    Returns dict compatible with resolver's action format.
    """
    skill = research_package(name, task_dir, llm)
    pkg_type = skill.get("pkg_type", "pip")

    if pkg_type == "stdlib":
        return {"action": "skip", "original": name, "resolved": None,
                "notes": "stdlib"}

    if pkg_type == "pip":
        return {"action": "pip", "original": name,
                "resolved": skill.get("pip_name", name),
                "notes": skill.get("notes", "")}

    if pkg_type in ("system", "system-daemon"):
        pip_alt = skill.get("pip_name", "")
        setup   = skill.get("setup_script", "")
        if pip_alt:
            return {"action": "substitute", "original": name,
                    "resolved": pip_alt,
                    "setup_script": setup,
                    "notes": f"Using pip client: {pip_alt}"}
        if setup:
            return {"action": "mock", "original": name,
                    "resolved": None,
                    "setup_script": setup,
                    "notes": "Daemon setup script generated"}
        return {"action": "system", "original": name,
                "resolved": skill.get("install_cmd", ""),
                "notes": skill.get("notes", "")}

    return {"action": "pip", "original": name, "resolved": name, "notes": ""}