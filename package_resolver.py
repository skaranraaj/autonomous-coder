"""
package_resolver.py — Automated package resolution for the autonomous coder.

Three-layer strategy (in order):
  1. Substitute  — replace system packages with pip-native equivalents
  2. Mock        — generate a Python mock module with the same API
  3. System install — choco/apt/brew for packages that truly need it

This ensures generated apps always run, even when system daemons aren't available.
"""

import os
import sys
import re
import json
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from knowledge_agent import _load_pkg_cache, _save_pkg_cache

# ── Substitution map ──────────────────────────────────────────────────────────
# system_package → (pip_package, import_name, notes)
# The generated code is patched to use the pip alternative instead

SUBSTITUTIONS = {
    # Antivirus / security
    "clamav":       ("clamd",             "clamd",          "ClamAV Python client — needs daemon"),
    "yara":         ("yara-python",        "yara",           "YARA pattern matching — pure pip"),

    # Media processing
    "ffmpeg":       ("ffmpeg-python",      "ffmpeg",         "FFmpeg Python bindings"),
    "imagemagick":  ("Pillow",             "PIL",            "Pure Python image processing"),

    # OCR
    "tesseract":    ("pytesseract",        "pytesseract",    "Tesseract Python wrapper"),
    "easyocr":      ("easyocr",            "easyocr",        "Pure Python OCR — no system dep"),

    # File type detection
    "libmagic":     ("python-magic-bin",   "magic",          "Includes binary on Windows/Mac"),
    "magic":        ("python-magic-bin",   "magic",          "Includes binary on Windows/Mac"),

    # PDF
    "ghostscript":  ("pypdf",             "pypdf",          "Pure Python PDF processing"),
    "poppler":      ("pdf2image",          "pdf2image",      "PDF to image — needs poppler binary"),

    # Database
    "postgresql":   ("psycopg2-binary",    "psycopg2",       "PostgreSQL adapter with binary"),
    "mysql":        ("mysql-connector-python", "mysql.connector", "MySQL connector"),
    "libpq":        ("psycopg2-binary",    "psycopg2",       "PostgreSQL binary"),

    # Compression
    "unrar":        ("rarfile",            "rarfile",        "RAR file support"),
    "p7zip":        ("py7zr",             "py7zr",          "7-zip pure Python"),
}

# ── Mock templates ─────────────────────────────────────────────────────────────
# For packages where even the pip alternative needs a system daemon/binary
# We generate a mock module in the task directory

MOCK_TEMPLATES = {
    "clamd": '''"""
Mock ClamAV scanner — returns simulated scan results when ClamAV daemon is unavailable.
Replace with real clamd when ClamAV is installed and running.
"""
import os
import hashlib
import random

# Known malware signatures (hashes) for demo purposes
KNOWN_MALWARE_HASHES = set()

class ClamdUnixSocket:
    """Mock ClamAV client."""

    def __init__(self, path="/var/run/clamav/clamd.ctl"):
        self.available = False
        try:
            import clamd as _clamd
            self._real = _clamd.ClamdUnixSocket(path)
            self.available = True
        except Exception:
            self._real = None

    def ping(self):
        if self.available:
            return self._real.ping()
        return "PONG"

    def scan(self, path):
        if self.available:
            return self._real.scan(path)
        # Mock scan — check file hash against known list
        result = {}
        if os.path.isfile(path):
            with open(path, "rb") as f:
                file_hash = hashlib.md5(f.read()).hexdigest()
            if file_hash in KNOWN_MALWARE_HASHES:
                result[path] = ("FOUND", "Mock.Malware.Test")
            else:
                result[path] = ("OK", None)
        return result

    def scan_stream(self, data: bytes):
        if self.available:
            return self._real.scan_stream(data)
        file_hash = hashlib.md5(data).hexdigest()
        if file_hash in KNOWN_MALWARE_HASHES:
            return {"stream": ("FOUND", "Mock.Malware.Test")}
        return {"stream": ("OK", None)}


class ClamdNetworkSocket(ClamdUnixSocket):
    def __init__(self, host="127.0.0.1", port=3310):
        self.available = False
        try:
            import clamd as _clamd
            self._real = _clamd.ClamdNetworkSocket(host, port)
            self.available = True
        except Exception:
            self._real = None
''',

    "pytesseract": '''"""
Mock pytesseract — returns placeholder text when Tesseract binary is unavailable.
"""
import os

def get_tesseract_version():
    try:
        import pytesseract as _pt
        return _pt.get_tesseract_version()
    except Exception:
        return "mock-5.0.0"

def image_to_string(image, lang="eng", config=""):
    try:
        import pytesseract as _pt
        return _pt.image_to_string(image, lang=lang, config=config)
    except Exception:
        return "[OCR not available — install Tesseract: choco install tesseract]"

def image_to_data(image, **kwargs):
    try:
        import pytesseract as _pt
        return _pt.image_to_data(image, **kwargs)
    except Exception:
        return {}
''',

    "magic": '''"""
Mock python-magic — uses mimetypes stdlib when libmagic is unavailable.
"""
import mimetypes
import os

class Magic:
    def __init__(self, mime=False, magic_file=None):
        self.mime = mime
        try:
            import magic as _magic
            self._real = _magic.Magic(mime=mime, magic_file=magic_file)
        except Exception:
            self._real = None

    def from_file(self, path):
        if self._real:
            return self._real.from_file(path)
        if self.mime:
            mime, _ = mimetypes.guess_type(path)
            return mime or "application/octet-stream"
        ext = os.path.splitext(path)[1].lower()
        return f"{ext[1:].upper()} file" if ext else "Unknown file"

    def from_buffer(self, data):
        if self._real:
            return self._real.from_buffer(data)
        return "application/octet-stream"

def from_file(path, mime=False):
    return Magic(mime=mime).from_file(path)

def from_buffer(data, mime=False):
    return Magic(mime=mime).from_buffer(data)
''',

    "ffmpeg": '''"""
Mock ffmpeg — uses subprocess to call system ffmpeg if available,
otherwise returns error messages.
"""
import subprocess
import shutil

def _ffmpeg_available():
    return shutil.which("ffmpeg") is not None

class FFmpegError(Exception):
    pass

def input(filename, **kwargs):
    return _Stream(filename, kwargs)

class _Stream:
    def __init__(self, filename, options):
        self.filename = filename
        self.options  = options

    def output(self, filename, **kwargs):
        return _Output(self.filename, filename, {**self.options, **kwargs})

class _Output:
    def __init__(self, inp, out, options):
        self.inp     = inp
        self.out     = out
        self.options = options

    def run(self, overwrite_output=False, quiet=False):
        if not _ffmpeg_available():
            raise FFmpegError(
                "ffmpeg not found. Install: choco install ffmpeg"
            )
        cmd = ["ffmpeg", "-i", self.inp, self.out]
        if overwrite_output:
            cmd.insert(1, "-y")
        result = subprocess.run(cmd, capture_output=True)
        if result.returncode != 0:
            raise FFmpegError(result.stderr.decode())
        return result.stdout, result.stderr
''',
}


# ── Core resolver ──────────────────────────────────────────────────────────────

def resolve_package(
    package_name: str,
    task_dir: str,
    generated_files: list = None,
    llm=None,
) -> dict:
    """
    Resolve a single package. Returns action dict:
    {
        "action":   "pip" | "mock" | "system" | "skip" | "substitute",
        "original": "clamav",
        "resolved": "clamd",          # what to actually install
        "mock_path": "clamd_mock.py", # if action == "mock"
        "notes":    "...",
    }
    """
    name = _normalize(package_name)

    # 1. Stdlib check — import it
    if _is_stdlib(name):
        return {"action": "skip", "original": name, "resolved": None,
                "notes": "Python stdlib — already available"}

    # 2. Substitution check — known system package with pip alternative
    if name in SUBSTITUTIONS:
        pip_pkg, import_name, notes = SUBSTITUTIONS[name]
        return {"action": "substitute", "original": name,
                "resolved": pip_pkg, "notes": notes}

    # 3. PyPI check — does it exist on PyPI?
    if _exists_on_pypi(name):
        # Check if it needs a system binary to work
        if _needs_system_binary(name):
            # Generate mock as fallback alongside real install
            mock_path = _write_mock(name, task_dir)
            return {"action": "pip", "original": name, "resolved": name,
                    "mock_path": mock_path,
                    "notes": f"pip install attempted; mock at {mock_path} as fallback"}
        return {"action": "pip", "original": name, "resolved": name,
                "notes": "Found on PyPI"}

    # 4. Not on PyPI and not in substitution map
    # Use research agent — web search + sandbox experiment + skill storage
    try:
        from package_research_agent import get_skill_for_resolver
        result = get_skill_for_resolver(name, task_dir, llm)
        # Cache the result
        cache = _load_pkg_cache()
        cache[name] = result.get("action", "pip")
        _save_pkg_cache(cache)
        return result
    except Exception as e:
        print(f"[resolver] Research agent failed for {name}: {e}")

    # 5. Final fallback — try pip anyway, let it fail naturally
    return {"action": "pip", "original": name, "resolved": name,
            "notes": "Unknown — attempting pip install"}


def resolve_all(
    requirements: list,
    task_dir: str,
    generated_files: list = None,
    llm=None,
) -> dict:
    """
    Resolve all requirements. Returns:
    {
        "pip":      ["flask", "clamd"],   # install via pip
        "skip":     ["sqlite3"],          # stdlib, skip
        "system":   ["tesseract-ocr"],    # need system installer
        "mocked":   ["clamd"],            # mocked in task_dir
        "substitutions": {"clamav": "clamd"},
    }
    """
    result = {
        "pip": [], "skip": [], "system": [], "mocked": [],
        "substitutions": {},
    }

    for dep in requirements:
        name    = _normalize(dep)
        version = dep[len(name):]  # preserve ==x.y.z if present

        resolution = resolve_package(name, task_dir, generated_files, llm)
        action     = resolution["action"]

        if action == "skip":
            result["skip"].append(name)

        elif action == "substitute":
            pip_pkg = resolution["resolved"]
            result["pip"].append(pip_pkg + version)
            result["substitutions"][name] = pip_pkg
            # Patch generated code to use substitute import
            if generated_files:
                _patch_imports(generated_files, task_dir, name,
                               resolution.get("notes", "").split("—")[0].strip())

        elif action == "pip":
            result["pip"].append(name + version)
            if resolution.get("mock_path"):
                result["mocked"].append(name)

        elif action == "mock":
            result["mocked"].append(name)
            # Don't add to pip list

        elif action == "system":
            result["system"].append(name)
            _attempt_system_install(name)

    return result


# ── Helpers ───────────────────────────────────────────────────────────────────

def _normalize(dep: str) -> str:
    return re.split(r'[=><!;\s\[]', dep)[0].strip().lower()


def _is_stdlib(name: str) -> bool:
    import sys
    # Try importing with common name variants
    for variant in [name, name.replace("-", "_"), name.replace("_", "-")]:
        try:
            __import__(variant)
            if variant in sys.stdlib_module_names if hasattr(sys, 'stdlib_module_names') \
                    else variant not in ("flask", "requests", "numpy", "pandas"):
                return True
        except ImportError:
            pass
    # Explicit stdlib list for common false positives
    STDLIB = {
        "sqlite3", "os", "sys", "json", "re", "math", "time", "datetime",
        "pathlib", "hashlib", "random", "string", "collections", "itertools",
        "functools", "typing", "dataclasses", "abc", "io", "csv", "xml",
        "html", "http", "urllib", "email", "logging", "threading", "subprocess",
        "multiprocessing", "socket", "ssl", "uuid", "base64", "hmac",
        "struct", "copy", "traceback", "warnings", "inspect", "contextlib",
        "operator", "weakref", "gc", "platform", "shutil", "glob",
    }
    return name in STDLIB


def _exists_on_pypi(name: str) -> bool:
    try:
        import urllib.request
        url = f"https://pypi.org/pypi/{name}/json"
        req = urllib.request.Request(
            url, headers={"User-Agent": "autonomous-coder/1.0"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


# Packages on PyPI that also need a system binary to function
NEEDS_BINARY = {
    "pytesseract",    # needs tesseract binary
    "pdf2image",      # needs poppler binary
    "python-magic",   # needs libmagic
    "rarfile",        # needs unrar for extraction
}

def _needs_system_binary(name: str) -> bool:
    return name.lower() in NEEDS_BINARY


def _write_mock(name: str, task_dir: str) -> Optional[str]:
    """Write a mock module to task_dir if template exists."""
    clean = name.replace("-", "_").lower()
    template = MOCK_TEMPLATES.get(clean)
    if not template:
        return None
    mock_filename = f"{clean}_mock.py"
    mock_path     = os.path.join(task_dir, mock_filename)
    with open(mock_path, "w", encoding="utf-8") as f:
        f.write(template)
    print(f"[resolver] Mock written: {mock_filename}")
    return mock_filename


def _patch_imports(generated_files: list, task_dir: str,
                   original: str, substitute: str):
    """
    Patch import statements in generated files to use substitute.
    e.g. 'import clamav' → 'import clamd'
         'from clamav import' → 'from clamd import'
    """
    if not substitute:
        return

    orig_variants = [
        original,
        original.replace("-", "_"),
        original.replace("_", "-"),
    ]
    sub_clean = substitute.replace("-", "_")

    for gf in generated_files:
        code = gf.code if hasattr(gf, "code") else ""
        if not code:
            continue
        changed = False
        for orig in orig_variants:
            if orig in code:
                code    = re.sub(rf'\bimport {re.escape(orig)}\b',
                                 f'import {sub_clean}', code)
                code    = re.sub(rf'\bfrom {re.escape(orig)}\b',
                                 f'from {sub_clean}', code)
                changed = True
        if changed:
            if hasattr(gf, "code"):
                gf.code = code
            fp = os.path.join(task_dir, gf.path if hasattr(gf, "path") else "")
            if os.path.exists(fp):
                with open(fp, "w", encoding="utf-8") as f:
                    f.write(code)
            print(f"[resolver] Patched imports: {original} → {sub_clean}")

    # Also patch on-disk files not in generated_files
    import glob
    for fpath in glob.glob(os.path.join(task_dir, "*.py")):
        try:
            content = open(fpath, encoding="utf-8", errors="replace").read()
            changed = False
            for orig in orig_variants:
                if orig in content:
                    content = re.sub(rf'\bimport {re.escape(orig)}\b',
                                     f'import {sub_clean}', content)
                    content = re.sub(rf'\bfrom {re.escape(orig)}\b',
                                     f'from {sub_clean}', content)
                    changed = True
            if changed:
                open(fpath, "w", encoding="utf-8").write(content)
        except Exception:
            pass


def _attempt_system_install(name: str):
    """Attempt system install using available package manager."""
    if sys.platform == "win32":
        choco = shutil.which("choco") or shutil.which("choco.exe")
        if choco:
            print(f"[resolver] Attempting: choco install {name} -y ...")
            try:
                r = subprocess.run(
                    [choco, "install", name, "-y", "--no-progress"],
                    capture_output=True, timeout=120,
                )
                if r.returncode == 0:
                    print(f"[resolver] System installed {name} ✓")
                else:
                    print(f"[resolver] choco failed for {name} — run as admin: choco install {name} -y")
            except Exception as e:
                print(f"[resolver] choco error: {e}")
        else:
            print(f"[resolver] Chocolatey not found — install manually: {name}")
            print(f"[resolver] Get Chocolatey: https://chocolatey.org/install")

    elif sys.platform == "darwin":
        brew = shutil.which("brew")
        if brew:
            print(f"[resolver] Attempting: brew install {name} ...")
            try:
                r = subprocess.run([brew, "install", name],
                                   capture_output=True, timeout=120)
                if r.returncode == 0:
                    print(f"[resolver] System installed {name} ✓")
                else:
                    print(f"[resolver] brew failed — run: brew install {name}")
            except Exception as e:
                print(f"[resolver] brew error: {e}")
        else:
            print(f"[resolver] Homebrew not found — install manually: {name}")

    else:
        apt = shutil.which("apt-get")
        if apt:
            print(f"[resolver] Attempting: apt-get install {name} ...")
            try:
                r = subprocess.run(
                    ["sudo", apt, "install", "-y", name],
                    capture_output=True, timeout=120,
                )
                if r.returncode == 0:
                    print(f"[resolver] System installed {name} ✓")
                else:
                    print(f"[resolver] apt failed — run: sudo apt-get install {name}")
            except Exception as e:
                print(f"[resolver] apt error: {e}")
        else:
            print(f"[resolver] No package manager found — install {name} manually")


# ── Update knowledge cache with resolution results ────────────────────────────

def record_resolutions(resolutions: dict):
    """Store resolution results in knowledge agent cache for future builds."""
    try:
        from knowledge_agent import _load_pkg_cache, _save_pkg_cache
        cache = _load_pkg_cache()
        for pkg in resolutions.get("skip", []):
            cache[pkg] = "stdlib"
        for pkg in resolutions.get("system", []):
            cache[pkg] = "system"
        for pkg in resolutions.get("pip", []):
            cache[_normalize(pkg)] = "pip"
        for orig, sub in resolutions.get("substitutions", {}).items():
            cache[orig] = "system"  # mark original as system
            cache[_normalize(sub)] = "pip"  # mark substitute as pip
        _save_pkg_cache(cache)
    except Exception as e:
        print(f"[resolver] Cache update failed: {e}")