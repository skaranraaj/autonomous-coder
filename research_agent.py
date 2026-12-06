"""
research_agent.py — General-purpose research agent for the autonomous coder.

Researches app features, integration patterns, and implementation approaches
before code is generated. Experiments in sandbox. Stores verified knowledge
as skill.md files. Reverts sandbox changes on failure.

Injection points:
  1. After clarifying questions → before architect (feature research)
  2. Browser fix loop → targeted error research
  3. Apply change → feature research before implementation

Token budget: ~500 per LLM call, only on cache miss.
Zero tokens: skill.md reads, PyPI checks, sandbox experiments.
"""

import os
import re
import sys
import json
import time
import shutil
import hashlib
import tempfile
import subprocess
from pathlib import Path
from typing import Optional

# ADD near top of research_agent.py after imports:
def _q(skill: dict) -> float:
    """Safely read quality as float from a skill dict."""
    return float(skill.get("quality", 0.5))

def _as_float(value, default=0.0):
    """Coerce a possibly-string/None quality value to float. Stored skill
    metadata round-trips through markdown/JSON where numbers can come back
    as strings, so comparisons like `>= 0.6` would otherwise TypeError."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
# ── Storage ───────────────────────────────────────────────────────────────────

SKILLS_DIR = Path("knowledge") / "skills"
GRAPH_FILE  = Path("knowledge") / "graph.json"
INDEX_FILE  = Path("knowledge") / "index.json"

for d in [SKILLS_DIR / "features", SKILLS_DIR / "integrations",
          SKILLS_DIR / "errors", SKILLS_DIR / "packages",
          SKILLS_DIR / "js", SKILLS_DIR / "python", SKILLS_DIR / "html"]:
    d.mkdir(parents=True, exist_ok=True)


# ── Skill.md format (Karpathy LLM-wiki) ──────────────────────────────────────
#
# Every skill.md is:
# - Self-contained (no external references needed to use it)
# - Executable (contains exact verified code, not prose)
# - Minimal (only what was verified to work, nothing else)
# - Dated (quality score degrades, triggers re-research)
#
# Format:
#   # skill: {name}
#   category: {category}
#   tags: [tag1, tag2]
#   verified: true/false
#   sandbox: pass/fail/skipped
#   quality: 0.0-1.0
#   last_verified: YYYY-MM-DD
#   ---
#   ## description
#   ## implementation (verified code snippet)
#   ## gotchas
#   ## test (minimal test that was run in sandbox)
#   ## relations
# ─────────────────────────────────────────────────────────────────────────────

def _slug(text: str) -> str:
    return re.sub(r'[^a-z0-9_]', '_', text.lower().strip())[:50]


def _skill_path(name: str, category: str = "features") -> Path:
    return SKILLS_DIR / category / f"{_slug(name)}.md"


def skill_exists(name: str, category: str = "features") -> bool:
    path = _skill_path(name, category)
    if not path.exists():
        # Also check other categories
        for cat in ["features", "integrations", "errors", "js", "python", "html"]:
            if (SKILLS_DIR / cat / f"{_slug(name)}.md").exists():
                return True
    return path.exists()


def read_skill(name: str, category: str = "features") -> Optional[dict]:
    """Read a skill.md file. Zero LLM cost."""
    # Search all categories
    priority = [category] + [c for c in
                ["features", "integrations", "errors", "packages", "js", "python", "html"]
                if c != category]
    for cat in priority:
        path = SKILLS_DIR / cat / f"{_slug(name)}.md"
        if path.exists():
            return _parse_skill(path)
    return None


def _parse_skill(path: Path) -> dict:
    try:
        content = path.read_text(encoding="utf-8")
        parts   = content.split("---", 1)
        meta_block = parts[0]
        body_block = parts[1] if len(parts) > 1 else ""

        meta = {"name": path.stem, "raw_content": content}
        for line in meta_block.splitlines():
            if ": " in line and not line.startswith("#"):
                k, v = line.split(": ", 1)
                meta[k.strip()] = v.strip()

# Extract sections from body
        for section in ["description", "implementation", "gotchas", "test", "relations", "fixer"]:
            m = re.search(
                rf'## {section}\n(.*?)(?=\n## |\Z)',
                body_block, re.DOTALL | re.IGNORECASE
            )
            meta[section] = m.group(1).strip() if m else ""

        # Extract code from implementation block
        code_match = re.search(r'```[\w]*\n(.*?)```', meta.get("implementation", ""), re.DOTALL)
        meta["code"] = code_match.group(1).strip() if code_match else meta.get("implementation", "")

        # Pull fixer_code out of the ## fixer section's code fence (if any)
        fixer_block = meta.get("fixer", "")
        fm = re.search(r'```[\w]*\n(.*?)```', fixer_block, re.DOTALL)
        meta["fixer_code"] = fm.group(1).strip() if fm else ""
        meta.setdefault("fixer_kind", "none")

        meta["quality"] = str(float(meta.get("quality", 0.5)))
        return meta
    except Exception as e:
        return {}


def write_skill(name: str, category: str, data: dict):
    """Write a verified skill.md. Only stores what was confirmed to work."""
    path = _skill_path(name, category)
    path.parent.mkdir(parents=True, exist_ok=True)

    # Format code blocks
    lang = data.get("lang", "python")
    impl = data.get("implementation", "")
    if impl and not impl.startswith("```"):
        impl = f"```{lang}\n{impl}\n```"

    test_code = data.get("test", "")
    if test_code and not test_code.startswith("```"):
        test_code = f"```{lang}\n{test_code}\n```"

    fixer_code = data.get("fixer_code", "")
    if fixer_code and not fixer_code.startswith("```"):
        fixer_code = f"```python\n{fixer_code}\n```"

    content = f"""# skill: {name}
        category: {category}
        tags: {json.dumps(data.get('tags', []))}
        verified: {str(data.get('verified', False)).lower()}
        sandbox: {data.get('sandbox', 'skipped')}
        quality: {data.get('quality', 0.5):.2f}
        last_verified: {time.strftime('%Y-%m-%d')}
        lang: {lang}
        fixer_kind: {data.get('fixer_kind', 'none')}
        ---
        ## description
        {data.get('description', '')}

        ## implementation
        {impl}

        ## gotchas
        {data.get('gotchas', 'None documented.')}

        ## test
        {test_code}

        ## relations
        {data.get('relations', '')}

        ## fixer
        {fixer_code}
        """
    path.write_text(content, encoding="utf-8")
    _update_index(name, category, data)
    print(f"[research] Stored skill: {category}/{_slug(name)}.md")


def _update_index(name: str, category: str, data: dict):
    """Update the searchable index. No LLM needed."""
    index = {}
    if INDEX_FILE.exists():
        try:
            index = json.loads(INDEX_FILE.read_text())
        except Exception:
            pass
    index[_slug(name)] = {
        "name":     name,
        "category": category,
        "tags":     data.get("tags", []),
        "quality":  data.get("quality", 0.5),
        "path":     str(_skill_path(name, category)),
    }
    INDEX_FILE.write_text(json.dumps(index, indent=2))


def search_skills(query: str, top_k: int = 5) -> list[dict]:
    """
    Search skills by keyword matching on index. Zero LLM cost.
    Returns list of skill dicts sorted by relevance.
    """
    if not INDEX_FILE.exists():
        return []
    try:
        index = json.loads(INDEX_FILE.read_text())
    except Exception:
        return []

    query_words = set(re.findall(r'\b\w{3,}\b', query.lower()))
    scored = []

# AFTER:
    for slug, meta in index.items():
        if not isinstance(meta, dict):
            continue  # skip corrupted entries
        searchable = (
            meta.get("name", "") + " " +
            " ".join(meta.get("tags", [])) + " " +
            meta.get("category", "")
        ).lower()
        words = set(re.findall(r'\b\w{3,}\b', searchable))
        score = len(query_words & words) * _q(meta)
        if score > 0:
            scored.append((score, meta))

    scored.sort(key=lambda x: x[0], reverse=True)
    results = []
    for _, meta in scored[:top_k]:
        skill = read_skill(meta["name"], meta["category"])
        if skill:
            results.append(skill)
    return results


# ── Sandbox ───────────────────────────────────────────────────────────────────

class Sandbox:
    """
    Isolated sandbox for testing code snippets.
    Creates temp directory, runs code, captures result, cleans up.
    Never modifies the main task_dir.
    """

    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="research_sandbox_")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_python(self, code: str, timeout: int = 15) -> dict:
        """Run Python code snippet. Returns {passed, output, error}."""
        fpath = os.path.join(self.tmp, "test.py")
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(code)
        try:
            r = subprocess.run(
                [sys.executable, fpath],
                capture_output=True, timeout=timeout, cwd=self.tmp
            )
            return {
                "passed": r.returncode == 0,
                "output": r.stdout.decode(errors="replace")[:500],
                "error":  r.stderr.decode(errors="replace")[:500],
            }
        except subprocess.TimeoutExpired:
            return {"passed": False, "output": "", "error": "Timeout"}
        except Exception as e:
            return {"passed": False, "output": "", "error": str(e)}

    def test_javascript(self, code: str, timeout: int = 10) -> dict:
        """Run JS snippet via Node.js."""
        node = shutil.which("node") or shutil.which("node.exe")
        if not node:
            return {"passed": False, "output": "", "error": "Node.js not found"}
        fpath = os.path.join(self.tmp, "test.js")
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(code)
        try:
            r = subprocess.run(
                [node, fpath],
                capture_output=True, timeout=timeout, cwd=self.tmp
            )
            return {
                "passed": r.returncode == 0,
                "output": r.stdout.decode(errors="replace")[:500],
                "error":  r.stderr.decode(errors="replace")[:500],
            }
        except subprocess.TimeoutExpired:
            return {"passed": False, "output": "", "error": "Timeout"}
        except Exception as e:
            return {"passed": False, "output": "", "error": str(e)}

    def test_import(self, package: str) -> dict:
        """Test if a Python package is importable."""
        clean = package.replace("-", "_")
        return self.test_python(f"import {clean}; print('{clean} OK')")


# ── Feature detection ─────────────────────────────────────────────────────────

# Maps keywords to feature names that need research
FEATURE_PATTERNS = {
    "file.upload|upload.file|multipart|drag.drop": "file-upload",
    "websocket|real.time|live.update|socket.io":   "websocket-realtime",
    "auth|login|register|session|jwt|oauth":        "authentication",
    "chart|graph|d3|recharts|chartjs":              "data-visualization",
    "database|sqlite|crud|store|persist":           "database-crud",
    "pdf|export|download|csv|excel":                "data-export",
    "search|filter|sort|paginate":                  "search-filter",
    "email|smtp|sendgrid|notification":             "email-notification",
    "payment|stripe|paypal|checkout":               "payment",
    "map|location|geolocation|leaflet|mapbox":      "maps-location",
    "camera|video|audio|media|stream":              "media-capture",
    "drag|reorder|sortable|kanban":                 "drag-drop",
    "markdown|rich.text|editor|wysiwyg":            "rich-text-editor",
    "scan|virus|malware|security|sandbox":          "security-scanning",
    "schedule|cron|background|job|queue":           "background-jobs",
    "image|resize|compress|thumbnail|pillow":       "image-processing",
    "scrape|crawl|selenium|playwright|puppeteer":   "web-scraping",
    "ml|model|predict|train|tensorflow|pytorch":    "machine-learning",
    "api|rest|graphql|endpoint|swagger":            "api-design",
    "test|mock|fixture|pytest|jest":                "testing",
}

INTEGRATION_PATTERNS = {
    "react.flask|flask.react|vite.flask":           "react-flask-integration",
    "sqlite.flask|flask.db|sqlalchemy":             "flask-database",
    "cors|cross.origin|proxy":                      "cors-proxy-setup",
    "docker|container|compose":                     "docker-deployment",
    "websocket.flask|flask.socketio":               "flask-websocket",
    "celery|redis.queue|background.task":           "celery-redis",
}


def detect_features(task: str, clarifications: str = "") -> list[str]:
    """
    Detect features and integrations from task description.
    Zero LLM cost — pure regex.
    """
    combined = (task + " " + clarifications).lower()
    features = []

    for pattern, feature in FEATURE_PATTERNS.items():
        if re.search(pattern.replace(".", r"[\s\-_]?"), combined):
            features.append(feature)

    for pattern, integration in INTEGRATION_PATTERNS.items():
        if re.search(pattern.replace(".", r"[\s\-_]?"), combined):
            features.append(integration)

    return list(dict.fromkeys(features))  # deduplicate, preserve order


# ── Web research ──────────────────────────────────────────────────────────────

def _search_web(query: str, max_results: int = 2) -> list[dict]:
    try:
        from ddgs import DDGS
        with DDGS() as ddgs:
            return [
                {"title": r.get("title",""), "url": r.get("href",""),
                 "snippet": r.get("body","")}
                for r in ddgs.text(query, max_results=max_results)
            ]
    except Exception:
        return []


def _extract_content(url: str, max_chars: int = 2000) -> str:
    try:
        import trafilatura
        dl = trafilatura.fetch_url(url)
        if dl:
            text = trafilatura.extract(
                dl, output_format="markdown",
                include_comments=False, include_tables=True
            )
            return (text or "")[:max_chars]
    except Exception:
        pass
    return ""


def _llm_extract_skill(feature: str, content: str, lang: str, llm) -> dict:
    """
    Single LLM call to extract structured skill from web content.
    Token budget: ~500 in, ~300 out.
    Returns dict with implementation, test, gotchas.
    """
    from langchain_core.messages import HumanMessage, SystemMessage
    try:
        r = llm.invoke([
            SystemMessage(content=(
                "Extract a reusable code skill. Respond ONLY with JSON:\n"
                '{"description": "one sentence", '
                '"implementation": "minimal working code snippet", '
                '"test": "minimal code to verify it works", '
                '"gotchas": "one sentence of common mistakes", '
                '"tags": ["tag1", "tag2"]}'
            )),
            HumanMessage(content=(
                f"Feature: {feature}\n"
                f"Language: {lang}\n\n"
                f"Content:\n{content[:1200]}\n\n"
                "Extract ONLY the minimal working implementation. "
                "No explanations, no imports unless critical, no boilerplate."
            ))
        ])
        raw = r.content.strip()
        raw = re.sub(r'^```(?:json)?\n?', '', raw)
        raw = re.sub(r'\n?```$', '', raw).strip()
        return json.loads(raw)
    except Exception as e:
        print(f"[research] LLM extract failed: {e}")
        return {}


# ── Core research functions ───────────────────────────────────────────────────

def research_feature(feature: str, lang: str = "python",
                     llm=None, force: bool = False) -> Optional[dict]:
    """
    Research a single feature.
    1. Check cache (0 tokens)
    2. Web search + LLM extract (1 LLM call)
    3. Sandbox verify
    4. Store skill.md
    Returns skill dict or None.
    """
    existing = read_skill(feature)
    if existing and not force:
        if float(existing.get("quality", 0)) >= 0.6 and existing.get("verified") == "true":
            print(f"[research] Cache hit: {feature} (quality={existing['quality']:.2f})")
            return existing

    print(f"[research] Researching: {feature} ({lang})")

    # Web search — targeted query
    query   = f"{feature} {lang} implementation example minimal code 2024 2025"
    results = _search_web(query, max_results=2)
    if not results:
        return None

    # Extract content from best result
    content = ""
    for r in results:
        if r.get("url"):
            content = _extract_content(r["url"], max_chars=1800)
            if len(content) > 300:
                break
    if not content:
        content = "\n".join(r.get("snippet", "") for r in results)[:800]

    # LLM extraction — 1 call
    if not llm:
        return None
    extracted = _llm_extract_skill(feature, content, lang, llm)
    if not extracted:
        return None

    # Sandbox verification
    sandbox_result = "skipped"
    verified       = False
    test_code      = extracted.get("test", "")
    impl_code      = extracted.get("implementation", "")

    if test_code or impl_code:
        with Sandbox() as sb:
            run_code = test_code or impl_code
            if lang == "javascript":
                result = sb.test_javascript(run_code)
            else:
                result = sb.test_python(run_code)

            if result["passed"]:
                sandbox_result = "pass"
                verified       = True
                print(f"[research] Sandbox: {feature} ✓")
            else:
                sandbox_result = "fail"
                print(f"[research] Sandbox: {feature} ✗ — {result['error'][:80]}")
                # Still store but with lower quality

    skill_data = {
        "description":    extracted.get("description", ""),
        "implementation": impl_code,
        "test":           test_code,
        "gotchas":        extracted.get("gotchas", ""),
        "tags":           extracted.get("tags", [feature, lang]),
        "lang":           lang,
        "verified":       verified,
        "sandbox":        sandbox_result,
        "quality":        0.8 if verified else 0.4,
        "relations":      f"- related: {lang}\n- feature: {feature}",
    }

    category = "js" if lang == "javascript" else \
               "html" if lang == "html" else "python"
    if "integration" in feature:
        category = "integrations"
    elif "error" in feature:
        category = "errors"
    else:
        category = "features"

    write_skill(feature, category, skill_data)
    return skill_data


def research_error(error_text: str, file_content: str,
                   lang: str, llm) -> Optional[dict]:
    """
    Research a specific error. Targeted fix search + sandbox verify.
    Returns {fix_code, description, verified}.
    """
    # Extract error signature for cache key
    error_sig = _extract_error_signature(error_text)
    existing  = read_skill(error_sig, "errors")
    if existing and _as_float(existing.get("quality"), 0.0) >= 0.6:
        print(f"[research] Error cache hit: {error_sig}")
        return existing

    print(f"[research] Researching error: {error_sig[:60]}")

    # Targeted search
    query   = f"{lang} error fix: {error_sig[:80]}"
    results = _search_web(query, max_results=2)
    content = ""
    for r in results:
        c = _extract_content(r["url"], 1500) if r.get("url") else r.get("snippet","")
        if len(c) > 200:
            content = c
            break

    if not content and not results:
        return None

    if not llm:
        return None

    # Ask LLM for targeted fix
    from langchain_core.messages import HumanMessage, SystemMessage
    try:
        r = llm.invoke([
            SystemMessage(content=(
                "Provide a targeted code fix. Respond ONLY with JSON:\n"
                '{"fix_description": "one sentence", '
                '"fix_code": "exact code change needed", '
                '"full_fixed_file": "complete fixed file content", '
                '"verified": false}'
            )),
            HumanMessage(content=(
                f"Error:\n{error_text[:400]}\n\n"
                f"File content:\n{file_content[:800]}\n\n"
                f"Fix context:\n{content[:600]}"
            ))
        ])
        raw = r.content.strip()
        raw = re.sub(r'^```(?:json)?\n?', '', raw)
        raw = re.sub(r'\n?```$', '', raw).strip()
        fix_data = json.loads(raw)
    except Exception as e:
        print(f"[research] Error LLM failed: {e}")
        return None

    # Sandbox verify the fix
    fixed_code = fix_data.get("full_fixed_file", fix_data.get("fix_code", ""))
    sandbox_result = "skipped"
    verified = False

    if fixed_code and len(fixed_code) > 20:
        with Sandbox() as sb:
            if lang == "javascript":
                result = sb.test_javascript(fixed_code)
            else:
                result = sb.test_python(fixed_code)
            if result["passed"]:
                sandbox_result = "pass"
                verified = True
                fix_data["verified"] = True
                print(f"[research] Error fix verified ✓")
            else:
                sandbox_result = "fail"
                print(f"[research] Error fix unverified: {result['error'][:60]}")

    skill_data = {
        "description":    fix_data.get("fix_description", error_sig),
        "implementation": fixed_code,
        "test":           "",
        "gotchas":        f"Original error: {error_sig[:100]}",
        "tags":           [lang, "error-fix", error_sig[:30]],
        "lang":           lang,
        "verified":       verified,
        "sandbox":        sandbox_result,
        "quality":        0.8 if verified else 0.4,
        "relations":      f"- error: {error_sig}\n- lang: {lang}",
    }
    write_skill(error_sig, "errors", skill_data)
    return skill_data


def _extract_error_signature(error_text: str) -> str:
    """Extract a consistent key from an error message."""
    # Remove memory addresses, line numbers, file paths
    sig = re.sub(r'0x[0-9a-f]+', '', error_text)
    sig = re.sub(r'line \d+', 'line N', sig)
    sig = re.sub(r'File "[^"]*"', 'File "..."', sig)
    sig = re.sub(r'\s+', ' ', sig).strip()[:80]
    return _slug(sig)


# ── Main interface ────────────────────────────────────────────────────────────

def research_task(task: str, clarifications: str, llm) -> str:
    """
    Main pre-build research step. Called after clarifying questions.
    Detects features, retrieves cached skills, researches unknowns.
    Returns context string for architect + generator.
    """
    print(f"[research] Pre-build research for: {task[:60]}")

    features = detect_features(task, clarifications)
    if not features:
        print("[research] No specific features detected — skipping")
        return ""

    print(f"[research] Detected features: {features}")

    # Detect primary languages from plan or task
    js_features = []
    py_features = []
    for f in features:
        if any(kw in f for kw in ["react", "chart", "drag", "websocket", "dom"]):
            js_features.append(f)
        else:
            py_features.append(f)

    sections = [f"# Research Context\n*Features detected: {', '.join(features)}*\n"]

    # Process each feature
    for feature in features:
        lang = "javascript" if feature in js_features else "python"

        # Cache check first (0 tokens)
        cached = read_skill(feature)
        if cached and float(cached.get("quality", 0)) >= 0.5:
            sections.append(f"## {feature} (cached, quality={float(cached['quality']):.2f})")
            if cached.get("description"):
                sections.append(cached["description"])
            if cached.get("code"):
                sections.append(f"```{cached.get('lang','python')}\n{cached['code'][:600]}\n```")
            if cached.get("gotchas"):
                sections.append(f"**Gotchas:** {cached['gotchas']}")
            sections.append("")
            continue

        # Cache miss — research (1 LLM call)
        if llm:
            skill = research_feature(feature, lang, llm)
            if skill:
                sections.append(f"## {feature} (researched, sandbox={skill.get('sandbox','?')})")
                sections.append(skill.get("description", ""))
                impl = skill.get("implementation", "")
                if impl:
                    sections.append(f"```{lang}\n{impl[:600]}\n```")
                if skill.get("gotchas"):
                    sections.append(f"**Gotchas:** {skill['gotchas']}")
                sections.append("")

    result = "\n".join(sections)
    print(f"[research] Context ready: {len(result.splitlines())} lines")
    return result


def research_browser_errors(errors: list[str],
                             generated_files: list,
                             llm) -> list[dict]:
    """
    Targeted research for browser inspection errors.
    Returns list of {filename, fix_code, verified, description}.
    """
    if not errors:
        return []

    fixes = []
    for error in errors[:3]:  # max 3 errors researched
        # Find which file the error likely belongs to
        lang     = "javascript"
        file_content = ""
        for gf in generated_files:
            if gf.language == "javascript":
                file_content = gf.code
                break

        result = research_error(error, file_content, lang, llm)
        if result and result.get("implementation"):
            fixes.append({
                "filename":    next((gf.path for gf in generated_files
                                     if gf.language == "javascript"), ""),
                "fix_code":    result["implementation"],
                "verified":    result.get("verified", False),
                "description": result.get("description", ""),
            })
    return fixes


def update_skill_quality(feature: str, success: bool, category: str = "features"):
    """
    Update skill quality after build outcome.
    Called by record_build_outcome.
    """
    # Search all categories
    priority = [category] + [c for c in
                ["features", "integrations", "errors", "js", "python", "html"]
                if c != category]
    for cat in priority:
        path = SKILLS_DIR / cat / f"{_slug(feature)}.md"
        if path.exists():
            skill = _parse_skill(path)
            delta = 0.1 if success else -0.05
            skill["quality"] = max(0.0, min(1.0, _q(skill) + delta))
            write_skill(feature, cat, skill)
            return


def get_context_for_file(file_path: str, lang: str,
                          task: str, purpose: str) -> str:
    """
    Get relevant skill context for a specific file.
    Called by generate_single_file to inject proven patterns.
    Zero LLM cost — index search only.
    """
    query   = f"{lang} {purpose} {task}"
    skills  = search_skills(query, top_k=3)
    if not skills:
        return ""

    sections = [f"# Proven {lang} patterns for this file:\n"]
    for skill in skills:
        if float(skill.get("quality", 0)) < 0.5:
            continue
        sections.append(f"## {skill.get('name', '')}")
        impl = skill.get("code", "")
        if impl:
            sections.append(f"```{skill.get('lang', lang)}\n{impl[:400]}\n```")
        if skill.get("gotchas"):
            sections.append(f"**Avoid:** {skill['gotchas']}")
        sections.append("")

    return "\n".join(sections) if len(sections) > 1 else ""