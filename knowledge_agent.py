"""
knowledge_agent.py — Skill-first knowledge wiki for the autonomous coder.

Architecture:
- Skills are markdown files stored locally — zero LLM cost to retrieve
- Semantic index (TF-IDF) for fast skill lookup without LLM
- Graph tracks skill relationships and co-occurrence
- Web research only runs when skill is missing from index
- KnowledgeGatekeeper decides what's worth storing (rule-based, no LLM)
- LLM only called for: summarising new web content, generating test checklists

Directory layout:
  knowledge/
  ├── skills/js/           — vanilla JS patterns
  ├── skills/python/       — Flask/Python patterns  
  ├── skills/html/         — HTML/Jinja2 patterns
  ├── topics/              — researched domain knowledge
  ├── index.json           — skill metadata + TF-IDF vectors
  └── graph.json           — skill relationships
"""

import os
import re
import json
import math
import time
import hashlib
from pathlib import Path
from dataclasses import dataclass, field, asdict
from typing import Optional


# ── Storage ───────────────────────────────────────────────────────────────────

KNOWLEDGE_DIR = Path("knowledge")
SKILLS_DIR    = KNOWLEDGE_DIR / "skills"
TOPICS_DIR    = KNOWLEDGE_DIR / "topics"
INDEX_FILE    = KNOWLEDGE_DIR / "index.json"
GRAPH_FILE    = KNOWLEDGE_DIR / "graph.json"

for d in [SKILLS_DIR / "js", SKILLS_DIR / "python",
          SKILLS_DIR / "html", TOPICS_DIR]:
    d.mkdir(parents=True, exist_ok=True)


# ── Skill data model ──────────────────────────────────────────────────────────

@dataclass
class Skill:
    id:          str       # slug, e.g. "js/fetch_post_json"
    title:       str       # human name
    language:    str       # js | python | html | general
    tags:        list      # ["fetch", "post", "json", "flask"]
    description: str       # one-line summary
    content:     str       # full markdown with code examples
    quality:     float = 0.5
    uses:        int   = 0
    created_at:  float = field(default_factory=time.time)


# ── Index (TF-IDF for zero-LLM semantic search) ───────────────────────────────

def _tokenize(text: str) -> list[str]:
    return re.findall(r'\b[a-z][a-z0-9_]{2,}\b', text.lower())


def _build_tf(tokens: list[str]) -> dict:
    tf = {}
    for t in tokens:
        tf[t] = tf.get(t, 0) + 1
    total = len(tokens) or 1
    return {t: c / total for t, c in tf.items()}


def _load_index() -> dict:
    if INDEX_FILE.exists():
        try:
            return json.loads(INDEX_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {"skills": {}, "idf": {}, "doc_count": 0}
    return {"skills": {}, "idf": {}, "doc_count": 0}


def _save_index(index: dict):
    INDEX_FILE.write_text(json.dumps(index, indent=2), encoding="utf-8")


def _update_idf(index: dict, skill_id: str, tokens: list[str]):
    """Update inverse document frequency after adding a new skill."""
    index["doc_count"] = index.get("doc_count", 0) + 1
    seen = set(tokens)
    for token in seen:
        index["idf"][token] = index["idf"].get(token, 0) + 1


def _tfidf_score(query_tokens: list[str], skill_tf: dict,
                 idf: dict, doc_count: int) -> float:
    score = 0.0
    for token in query_tokens:
        tf  = skill_tf.get(token, 0)
        df  = idf.get(token, 0)
        idf_val = math.log((doc_count + 1) / (df + 1)) if df > 0 else 0
        score += tf * idf_val
    return score


# ── Skill file I/O ────────────────────────────────────────────────────────────

def _skill_path(skill_id: str) -> Path:
    return SKILLS_DIR / f"{skill_id}.md"


def _topic_path(slug: str) -> Path:
    return TOPICS_DIR / f"{slug}.md"


def _write_skill_file(skill: Skill):
    path = _skill_path(skill.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (
        f"# {skill.title}\n\n"
        f"**Language:** {skill.language}  \n"
        f"**Tags:** {', '.join(skill.tags)}  \n"
        f"**Quality:** {skill.quality:.2f}  \n"
        f"**Uses:** {skill.uses}  \n\n"
        f"## Description\n{skill.description}\n\n"
        f"## Implementation\n{skill.content}\n"
    )
    path.write_text(content, encoding="utf-8")


def _read_skill_file(skill_id: str) -> str:
    path = _skill_path(skill_id)
    if path.exists():
        return path.read_text(encoding="utf-8")
    return ""


# ── Core operations ───────────────────────────────────────────────────────────

def store_skill(skill: Skill) -> bool:
    """
    Store a skill. Returns False if similar skill already exists.
    No LLM call needed — pure file + index operation.
    """
    index = _load_index()

    # Deduplication — check if very similar skill exists
    tokens = _tokenize(skill.title + " " + skill.description + " " + " ".join(skill.tags))
    tf     = _build_tf(tokens)

    if index["doc_count"] > 0:
        existing = search_skills(
            skill.description, language=skill.language, top_k=1
        )
        if existing and existing[0].quality >= 0.6:
            # Check similarity — if top result is >80% token overlap, skip
            existing_tokens = set(_tokenize(existing[0].title + " " + existing[0].description))
            overlap = len(set(tokens) & existing_tokens) / max(len(set(tokens)), 1)
            if overlap > 0.8:
                print(f"[knowledge] Skipping duplicate skill: {skill.title}")
                return False

    # Write markdown file
    _write_skill_file(skill)

    # Update index
    index["skills"][skill.id] = {
        "title":       skill.title,
        "language":    skill.language,
        "tags":        skill.tags,
        "description": skill.description,
        "quality":     skill.quality,
        "uses":        skill.uses,
        "tf":          tf,
        "created_at":  skill.created_at,
    }
    _update_idf(index, skill.id, tokens)
    _save_index(index)

    print(f"[knowledge] Stored: [{skill.language}] {skill.title}")
    return True


def search_skills(query: str, language: str = None,
                  tags: list = None, top_k: int = 5) -> list[Skill]:
    """
    Semantic skill search using TF-IDF. Zero LLM cost.
    Returns list of Skill objects sorted by relevance.
    """
    index = _load_index()
    if not index["skills"]:
        return []

    query_tokens = _tokenize(query)
    doc_count    = index.get("doc_count", 1)
    idf          = index.get("idf", {})

    scored = []
    for skill_id, meta in index["skills"].items():
        # Language filter
        if language and meta["language"] != language:
            if meta["language"] != "general":
                continue

        # Tag filter
        if tags:
            skill_tags = set(t.lower() for t in meta.get("tags", []))
            if not any(t.lower() in skill_tags for t in tags):
                continue

        score = _tfidf_score(query_tokens, meta.get("tf", {}), idf, doc_count)
        # Boost by quality and usage
        score *= (0.5 + meta.get("quality", 0.5))
        score += meta.get("uses", 0) * 0.01

        if score > 0:
            scored.append((score, skill_id, meta))

    scored.sort(key=lambda x: x[0], reverse=True)

    # Build Skill objects for top results (read from files for full content)
    results = []
    for score, skill_id, meta in scored[:top_k]:
        content = _read_skill_file(skill_id)
        skill   = Skill(
            id          = skill_id,
            title       = meta["title"],
            language    = meta["language"],
            tags        = meta.get("tags", []),
            description = meta.get("description", ""),
            content     = content,
            quality     = meta.get("quality", 0.5),
            uses        = meta.get("uses", 0),
        )
        # Increment usage counter
        meta["uses"] = meta.get("uses", 0) + 1
        results.append(skill)

    # Save updated usage counts
    _save_index(index)
    return results


def update_skill_quality(skill_id: str, success: bool):
    """Update skill quality score based on build outcome."""
    index = _load_index()
    if skill_id not in index["skills"]:
        return
    delta = 0.1 if success else -0.05
    index["skills"][skill_id]["quality"] = max(0.0, min(1.0,
        index["skills"][skill_id].get("quality", 0.5) + delta
    ))
    _save_index(index)

    # Update the file too
    skill_data = index["skills"][skill_id]
    path = _skill_path(skill_id)
    if path.exists():
        content = path.read_text(encoding="utf-8")
        content = re.sub(
            r'\*\*Quality:\*\* [\d.]+',
            f'**Quality:** {skill_data["quality"]:.2f}',
            content
        )
        path.write_text(content, encoding="utf-8")


# ── Knowledge Gatekeeper (no LLM) ─────────────────────────────────────────────

# Patterns that indicate a reusable skill worth storing
SKILL_INDICATORS = {
    "javascript": [
        ("dom_ready_wrapper",        ["DOMContentLoaded"], "DOMContentLoaded wrapper"),
        ("fetch_post_json",          ["fetch(", "method: 'POST'", "Content-Type"], "Fetch POST JSON"),
        ("fetch_get_json",           ["fetch(", "await res.json()"], "Fetch GET JSON"),
        ("queryselectorall_dataset", ["querySelectorAll", "dataset."], "querySelectorAll + dataset"),
        ("expression_evaluator",     ["Function(", "use strict"], "Safe expression evaluator"),
        ("localstorage_persistence", ["localStorage.setItem", "localStorage.getItem"], "localStorage"),
        ("dom_null_check",           ["if (!display)", "if (!el)"], "DOM null safety"),
        ("async_error_handler",      ["try {", "await fetch", "catch ("], "Async error handler"),
        ("event_delegation",         ["addEventListener('click'", "e.target"], "Event delegation"),
        ("debounce_pattern",         ["setTimeout", "clearTimeout", "debounce"], "Debounce"),
    ],
    "python": [
        ("flask_json_route",         ["@app.route", "jsonify(", "request.get_json"], "Flask JSON API route"),
        ("flask_template_route",     ["@app.route", "render_template("], "Flask template route"),
        ("flask_sqlite_crud",        ["sqlite3.connect", "CREATE TABLE", "INSERT INTO"], "Flask SQLite CRUD"),
        ("flask_error_handlers",     ["@app.errorhandler(404)", "@app.errorhandler(500)"], "Flask error handlers"),
        ("flask_cors_setup",         ["CORS(app)", "flask_cors"], "Flask CORS setup"),
        ("sqlite_context_manager",   ["with sqlite3.connect", "conn.execute"], "SQLite context manager"),
        ("parameterized_query",      ["execute(", "?"], "Parameterized SQL query"),
        ("flask_request_validation", ["request.get_json()", "if not data"], "Flask request validation"),
        ("seed_data_pattern",        ["INSERT OR IGNORE", "IF NOT EXISTS"], "Database seed pattern"),
    ],
    "html": [
        ("url_for_static",           ["url_for('static'"], "Flask url_for static"),
        ("tailwind_grid",            ["grid grid-cols"], "Tailwind grid layout"),
        ("data_attribute_buttons",   ["data-value=", "data-action="], "Data attribute buttons"),
        ("tailwind_flex_center",     ["flex items-center justify-center"], "Tailwind flex center"),
        ("tailwind_card",            ["rounded-lg shadow", "bg-white p-"], "Tailwind card"),
        ("jinja2_template_extend",   ["{% extends", "{% block"], "Jinja2 template inheritance"),
    ],
}


def extract_skills_from_code(code: str, language: str,
                              file_path: str, app_type: str,
                              build_score: int) -> list[Skill]:
    """
    Rule-based skill extraction — no LLM needed.
    Detects known patterns and creates Skill objects.
    """
    if language not in SKILL_INDICATORS:
        return []

    skills   = []
    patterns = SKILL_INDICATORS[language]

    for skill_slug, indicators, description in patterns:
        # Check if ALL indicators are present in the code
        if not all(ind in code for ind in indicators):
            continue

        # Extract the relevant code block
        snippet = _extract_relevant_block(code, indicators[0])
        if not snippet or len(snippet.splitlines()) < 3:
            continue

        skill_id = f"{language}/{skill_slug}"
        tags     = [app_type, language, skill_slug.replace("_", "-")]

        skill = Skill(
            id          = skill_id,
            title       = f"{description}",
            language    = language,
            tags        = tags,
            description = f"Reusable {description} pattern extracted from {app_type} build",
            content     = (
                f"Extracted from: `{file_path}` (score: {build_score}/100)\n\n"
                f"```{language}\n{snippet}\n```\n\n"
                f"**Usage context:** {app_type} app\n"
                f"**Works with:** Flask + Tailwind + Vanilla JS stack"
            ),
            quality = build_score / 100,
        )
        skills.append(skill)

    return skills


def _extract_relevant_block(code: str, anchor: str,
                             before: int = 2, after: int = 20) -> str:
    lines  = code.splitlines()
    idx    = next((i for i, l in enumerate(lines) if anchor in l), -1)
    if idx == -1:
        return ""
    start  = max(0, idx - before)
    end    = min(len(lines), idx + after)
    return "\n".join(lines[start:end])


# ── Web research (LLM only when skill missing) ────────────────────────────────

def _search_web(query: str, max_results: int = 3) -> list[dict]:
    try:
        try:
            from duckduckgo_search import DDGS
        except ImportError:
            from ddgs import DDGS
        with DDGS() as ddgs:
            return [
                {"title": r.get("title", ""), "url": r.get("href", ""),
                 "snippet": r.get("body", "")}
                for r in ddgs.text(query, max_results=max_results)
            ]
    except Exception as e:
        print(f"[knowledge] Search failed: {e}")
        return []


def _extract_content(url: str) -> str:
    try:
        import trafilatura
        downloaded = trafilatura.fetch_url(url)
        if not downloaded:
            return ""
        return trafilatura.extract(
            downloaded, output_format="markdown",
            include_comments=False, include_tables=True,
        ) or ""
    except Exception:
        return ""


def _summarise_to_skill(content: str, focus: str, llm) -> str:
    from langchain_core.messages import HumanMessage, SystemMessage
    try:
        r = llm.invoke([
            SystemMessage(content=(
                "You are a knowledge curator. Extract a concise, reusable skill "
                "from this content. Output markdown with: Description, "
                "Implementation (code example), When to use."
            )),
            HumanMessage(content=f"Focus: {focus}\n\nContent:\n{content[:3000]}")
        ])
        return r.content.strip()
    except Exception as e:
        return content[:1000]


# ── Topic research ────────────────────────────────────────────────────────────

def research_topic(topic: str, app_type: str, llm) -> str:
    """
    Research a topic online and store as a topic file.
    Only called when topic isn't already in knowledge base.
    Returns markdown content.
    """
    slug = re.sub(r'[^a-z0-9]+', '_', topic.lower())[:40]
    path = _topic_path(slug)

    # Return cached if exists and recent (< 7 days)
    if path.exists():
        age = time.time() - path.stat().st_mtime
        if age < 7 * 86400:
            print(f"[knowledge] Using cached topic: {slug}")
            return path.read_text(encoding="utf-8")

    print(f"[knowledge] Researching topic: {topic}")
    results = _search_web(f"{topic} implementation guide best practices", max_results=3)

    sections = [f"# {topic}\n\n*Researched: {time.strftime('%Y-%m-%d')}*\n"]
    for r in results[:2]:
        content = _extract_content(r["url"]) if r["url"] else r["snippet"]
        if content and len(content) > 200:
            summary = _summarise_to_skill(content, f"{topic} for {app_type}", llm)
            sections.append(f"\n## From: {r['title']}\n{summary}\n")

    full_content = "\n".join(sections)
    path.write_text(full_content, encoding="utf-8")
    print(f"[knowledge] Stored topic: {slug}")
    return full_content


# ── Main interface ────────────────────────────────────────────────────────────

def research_task(task: str, llm) -> str:
    """
    Main entry point. Given a task:
    1. Search skill index (no LLM) for relevant patterns
    2. Generate test checklist (1 LLM call)
    3. Research missing topics online (LLM only if needed)

    Returns combined markdown context — injected into generator.
    """
    print(f"[knowledge] Researching: {task[:60]}")
    app_type  = _detect_app_type(task)
    key_terms = _extract_key_terms(task)

    # Step 1: Search existing skills (zero LLM cost)
    all_skills = []
    for lang in ["javascript", "python", "html"]:
        found = search_skills(
            query    = f"{app_type} {' '.join(key_terms[:3])}",
            language = lang,
            top_k    = 3,
        )
        all_skills.extend(found)

    # Step 2: Generate test checklist (1 LLM call — small model)
    test_checklist = _get_or_generate_test_checklist(task, app_type, llm)

    # Step 3: Format context
    return _format_context(all_skills, test_checklist, app_type, task)


def _get_or_generate_test_checklist(task: str, app_type: str, llm) -> str:
    """Get cached checklist or generate one. 1 LLM call max."""
    slug = f"test_{app_type}"
    existing = search_skills(f"{app_type} test checklist", language="general", top_k=1)
    if existing and existing[0].quality >= 0.5:
        return existing[0].content

    # Generate new checklist
    from langchain_core.messages import HumanMessage, SystemMessage
    try:
        r = llm.invoke([
            SystemMessage(content="Write a concise testing checklist. Be specific and testable."),
            HumanMessage(content=(
                f"Testing checklist for: {task}\n\n"
                f"Format as markdown checkboxes. Max 12 items. "
                f"Be concrete — e.g. 'clicking 2+3= shows 5' not 'calculator works'."
            ))
        ])
        content = r.content.strip()
        skill = Skill(
            id          = f"general/{slug}",
            title       = f"{app_type} test checklist",
            language    = "general",
            tags        = [app_type, "testing", "checklist"],
            description = f"Acceptance test checklist for {app_type} apps",
            content     = content,
            quality     = 0.7,
        )
        store_skill(skill)
        return content
    except Exception:
        return ""


def _format_context(skills: list[Skill], test_checklist: str,
                    app_type: str, task: str) -> str:
    """Format skills into context string for injection into generator."""
    if not skills and not test_checklist:
        return ""

    sections = [f"# Knowledge Base — {app_type}\n"]

    # Group by language
    by_lang = {}
    for s in skills:
        by_lang.setdefault(s.language, []).append(s)

    lang_labels = {
        "javascript": "## Proven JS Patterns (use these exactly)",
        "python":     "## Proven Python/Flask Patterns",
        "html":       "## Proven HTML Patterns",
        "general":    "## General Patterns",
    }

    for lang in ["javascript", "python", "html", "general"]:
        if lang not in by_lang:
            continue
        sections.append(lang_labels[lang])
        for skill in by_lang[lang][:2]:  # max 2 per language
            sections.append(f"\n### {skill.title}")
            sections.append(skill.content[:1200])

    if test_checklist:
        sections.append("\n## Acceptance Tests (verify these pass)")
        sections.append(test_checklist)

    return "\n\n".join(sections)


# ── Post-build learning ────────────────────────────────────────────────────────

def record_build_outcome(task: str, score: int, errors: list = None,
                         fix_patterns: list = None,
                         generated_files: list = None):
    """
    Called after build. Extracts and stores skills from successful builds.
    Rule-based extraction — no LLM needed for skill storage.
    """
    app_type  = _detect_app_type(task)
    key_terms = _extract_key_terms(task)
    success   = score >= 70

    # Update quality of retrieved skills
    index = _load_index()
    for skill_id, meta in index["skills"].items():
        if meta.get("uses", 0) > 0:
            skill_tags = set(t.lower() for t in meta.get("tags", []))
            if app_type in skill_tags or any(k in skill_tags for k in key_terms):
                update_skill_quality(skill_id, success)

    # Extract and store skills from successful builds
    stored_count = 0
    if success and generated_files:
        for gf in generated_files:
            code = gf.code if hasattr(gf, 'code') else gf.get("code", "")
            path = gf.path if hasattr(gf, 'path') else gf.get("path", "")
            lang = gf.language if hasattr(gf, 'language') else gf.get("language", "")

            if not code or len(code.splitlines()) < 10:
                continue

            skills = extract_skills_from_code(code, lang, path, app_type, score)
            for skill in skills:
                if store_skill(skill):
                    stored_count += 1

    if stored_count:
        print(f"[knowledge] Stored {stored_count} skills from successful build")

    print(f"[knowledge] Recorded build outcome: score={score}, app_type={app_type}")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _detect_app_type(task: str) -> str:
    task_lower = task.lower()
    types = {
        "calculator":  ["calculator", "calc", "arithmetic", "math"],
        "todo":        ["todo", "task", "to-do", "checklist"],
        "dashboard":   ["dashboard", "analytics", "chart", "metric"],
        "crud":        ["crud", "manage", "management", "admin"],
        "ecommerce":   ["shop", "store", "cart", "product"],
        "game":        ["game", "quiz", "puzzle", "score"],
        "form":        ["form", "survey", "wizard", "register"],
        "chat":        ["chat", "message", "messaging"],
        "blog":        ["blog", "post", "article", "cms"],
        "finance":     ["finance", "budget", "expense", "invoice"],
        "weather":     ["weather", "forecast", "temperature"],
        "portfolio":   ["portfolio", "showcase", "resume"],
    }
    for app_type, keywords in types.items():
        if any(kw in task_lower for kw in keywords):
            return app_type
    return "webapp"


def _extract_key_terms(task: str) -> list[str]:
    stopwords = {"a", "an", "the", "make", "build", "create", "web", "app",
                 "with", "and", "or", "for", "that", "can", "has", "have",
                 "using", "use", "simple", "basic", "good", "nice", "just"}
    return [w for w in re.findall(r'\b[a-z]{4,}\b', task.lower())
            if w not in stopwords][:8]


# ── Package installation knowledge ────────────────────────────────────────────

# Known package classifications — grows over time as builds encounter new packages
KNOWN_PACKAGE_TYPES = {
    # stdlib — skip entirely, already in Python
    "stdlib": {
        "sqlite3", "os", "sys", "json", "re", "math", "time", "datetime",
        "pathlib", "hashlib", "random", "string", "collections", "itertools",
        "functools", "typing", "dataclasses", "abc", "io", "csv", "xml",
        "html", "http", "urllib", "email", "logging", "threading", "subprocess",
        "multiprocessing", "socket", "ssl", "uuid", "base64", "hmac",
        "struct", "copy", "traceback", "warnings", "inspect", "contextlib",
        "operator", "weakref", "gc", "platform", "shutil", "glob", "fnmatch",
    },
    # system — require OS package manager (choco/apt/brew), not pip
    "system": {
        "clamav", "ffmpeg", "imagemagick", "tesseract", "ghostscript",
        "openssl", "libmagic", "libpq", "libmysqlclient",
    },
    # pip — installable normally
    "pip": {
        "flask", "flask-cors", "requests", "numpy", "pandas", "pillow",
        "sqlalchemy", "celery", "redis", "pymongo", "psycopg2", "boto3",
        "clamd", "python-magic", "yara-python", "pytesseract",
        "moviepy", "ffmpeg-python", "opencv-python",
    },
}

# Cache file for learned package classifications
PKG_CACHE_FILE = KNOWLEDGE_DIR / "package_types.json"


def _load_pkg_cache() -> dict:
    if PKG_CACHE_FILE.exists():
        try:
            return json.loads(PKG_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    # Initialise from KNOWN_PACKAGE_TYPES
    cache = {}
    for pkg_type, packages in KNOWN_PACKAGE_TYPES.items():
        for pkg in packages:
            cache[pkg] = pkg_type
    return cache


def _save_pkg_cache(cache: dict):
    PKG_CACHE_FILE.write_text(json.dumps(cache, indent=2), encoding="utf-8")


def classify_package(package_name: str, llm=None) -> str:
    """
    Classify a package as 'stdlib', 'system', or 'pip'.

    Strategy:
    1. Check local cache (zero LLM cost)
    2. Try importing it — if it imports, it's stdlib or already installed
    3. Check PyPI programmatically (no LLM)
    4. If still unknown and LLM provided, search web and classify
    5. Store result in cache for next time

    Returns: 'stdlib' | 'system' | 'pip'
    """
    name = package_name.lower().split("==")[0].split(">=")[0].split("<=")[0].strip()

    # Step 1: Check cache
    cache = _load_pkg_cache()
    if name in cache:
        return cache[name]

    # Step 2: Try importing — stdlib modules always importable
    try:
        __import__(name.replace("-", "_"))
        cache[name] = "stdlib"
        _save_pkg_cache(cache)
        print(f"[knowledge] {name} → stdlib (importable)")
        return "stdlib"
    except ImportError:
        pass
    except Exception:
        pass

    # Step 3: Check PyPI — if it exists there, it's a pip package
    try:
        import urllib.request
        url = f"https://pypi.org/pypi/{name}/json"
        req = urllib.request.Request(url, headers={"User-Agent": "autonomous-coder/1.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status == 200:
                cache[name] = "pip"
                _save_pkg_cache(cache)
                print(f"[knowledge] {name} → pip (found on PyPI)")
                return "pip"
    except Exception:
        pass

    # Step 4: Web search to classify (only if LLM provided)
    if llm:
        pkg_type = _research_package_type(name, llm)
        cache[name] = pkg_type
        _save_pkg_cache(cache)
        print(f"[knowledge] {name} → {pkg_type} (web research)")
        return pkg_type

    # Step 5: Unknown — assume pip and let it fail naturally
    print(f"[knowledge] {name} → unknown, treating as pip")
    cache[name] = "pip"
    _save_pkg_cache(cache)
    return "pip"


def _research_package_type(name: str, llm) -> str:
    """Use web search + LLM to classify an unknown package."""
    results = _search_web(f"python {name} package pip install OR system daemon", max_results=2)
    snippets = "\n".join(r.get("snippet", "") for r in results)

    from langchain_core.messages import HumanMessage, SystemMessage
    try:
        r = llm.invoke([
            SystemMessage(content=(
                "You classify Python packages. Respond with exactly one word: "
                "stdlib, system, or pip.\n"
                "stdlib = built into Python (no install needed)\n"
                "system = requires OS package manager like apt/choco/brew (not pip)\n"
                "pip = installable via pip install"
            )),
            HumanMessage(content=(
                f"How should '{name}' be installed?\n\nContext:\n{snippets[:500]}"
            ))
        ])
        result = r.content.strip().lower()
        if result in ("stdlib", "system", "pip"):
            return result
    except Exception:
        pass
    return "pip"


def classify_requirements(deps: list, llm=None) -> dict:
    """
    Classify a list of requirements into stdlib/system/pip.
    Returns dict with keys 'pip', 'stdlib', 'system'.
    LLM only called for packages not in cache or PyPI.
    """
    result = {"pip": [], "stdlib": [], "system": []}
    for dep in deps:
        name = dep.lower().split("==")[0].split(">=")[0].strip()
        pkg_type = classify_package(name, llm)
        result[pkg_type].append(dep)
    return result