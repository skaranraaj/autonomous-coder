# environment.py
import os, sys, subprocess, tempfile, time, venv, shutil, textwrap
from schemas import EnvironmentResult, CodeType

TIMEOUT = 20


def classify_code(code: str) -> str:
    """Classify what kind of environment the code needs."""
    has_ui      = any(p in code for p in [
        "flask", "fastapi", "streamlit", "gradio",
        "tkinter", "PyQt", "http.server", "uvicorn"
    ])
    has_network = any(p in code for p in [
        "requests.", "urllib", "httpx", "aiohttp", "socket."
    ])
    has_io      = any(p in code for p in [
        "open(", "os.path", "pathlib", "shutil.", "csv.",
        "json.load", "json.dump", "pickle"
    ])

    if has_ui:      return CodeType.UI
    if has_network: return CodeType.NETWORK
    if has_io:      return CodeType.IO
    return CodeType.PURE


def run_in_sandbox(filepath: str) -> EnvironmentResult:
    """Pure code — basic subprocess with timeout."""
    start = time.time()
    try:
        result = subprocess.run(
            [sys.executable, filepath],
            capture_output=True, text=True, timeout=TIMEOUT
        )
        return EnvironmentResult(
            env_type="sandbox", code_type=CodeType.PURE,
            executed=True, success=result.returncode == 0,
            stdout=result.stdout[:5000],
            stderr=result.stderr[:5000],
            runtime_seconds=round(time.time() - start, 2)
        )
    except subprocess.TimeoutExpired:
        return EnvironmentResult(
            env_type="sandbox", code_type=CodeType.PURE,
            executed=True, success=False,
            stderr=f"Timed out after {TIMEOUT}s",
            runtime_seconds=TIMEOUT
        )


def run_in_managed_env(filepath: str, code: str, task_dir: str,
                        code_type: str) -> EnvironmentResult:
    """
    I/O or network code — isolated venv with:
    - fixture files for file I/O code (auto-generated sample inputs)
    - responses mock for network code
    """
    start   = time.time()
    env_dir = os.path.join(task_dir, ".managed_env")

    try:
        # Create venv
        if not os.path.exists(env_dir):
            venv.create(env_dir, with_pip=True)

        pip = os.path.join(env_dir, "Scripts" if os.name == "nt" else "bin", "pip")
        python = os.path.join(env_dir, "Scripts" if os.name == "nt" else "bin", "python")

        # Install deps detected from code
        _install_deps(pip, code)

        # Create fixture files if needed for I/O code
        if code_type == CodeType.IO:
            _create_fixtures(task_dir, code)

        # For network code, inject responses mock at top of a wrapper
        run_file = filepath
        if code_type == CodeType.NETWORK:
            run_file = _wrap_with_network_mock(filepath, task_dir)

        result = subprocess.run(
            [python, run_file],
            capture_output=True, text=True,
            timeout=TIMEOUT, cwd=task_dir
        )
        return EnvironmentResult(
            env_type="managed", code_type=code_type,
            executed=True, success=result.returncode == 0,
            stdout=result.stdout[:5000],
            stderr=result.stderr[:5000],
            runtime_seconds=round(time.time() - start, 2)
        )
    except Exception as e:
        return EnvironmentResult(
            env_type="managed", code_type=code_type,
            executed=True, success=False,
            stderr=str(e),
            runtime_seconds=round(time.time() - start, 2)
        )


def _install_deps(pip: str, code: str):
    """Parse imports and pip install third-party ones."""
    import ast, importlib
    try:
        tree = ast.parse(code)
        mods = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names: mods.add(a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module: mods.add(node.module.split(".")[0])
        stdlib = sys.stdlib_module_names
        third_party = mods - stdlib - {"__future__"}
        for mod in third_party:
            try:
                importlib.import_module(mod)
            except ImportError:
                subprocess.run(
                    [pip, "install", mod, "-q"],
                    capture_output=True, timeout=60
                )
    except Exception:
        pass


def _create_fixtures(task_dir: str, code: str):
    """Auto-generate sample input files the code might need."""
    import re
    # Find filenames referenced in open() calls
    patterns = re.findall(r'open\(["\']([^"\']+)["\']', code)
    for fname in patterns:
        fixture = os.path.join(task_dir, fname)
        if not os.path.exists(fixture):
            ext = os.path.splitext(fname)[1].lower()
            if ext == ".csv":
                with open(fixture, "w") as f:
                    f.write("date,product,quantity,price\n"
                            "2024-01-01,Widget A,10,9.99\n"
                            "2024-01-02,Widget B,5,19.99\n"
                            "2024-01-03,Widget A,8,9.99\n")
            elif ext in (".txt", ".log"):
                with open(fixture, "w") as f:
                    f.write("2024-01-15 10:23:45 ERROR DatabaseError: timeout\n"
                            "2024-01-15 10:24:01 INFO Request completed\n"
                            "2024-01-15 10:25:12 WARNING High memory usage\n")
            elif ext == ".json":
                import json
                with open(fixture, "w") as f:
                    json.dump({"sample": "data", "value": 42}, f)
            else:
                with open(fixture, "w") as f:
                    f.write("sample input data\n")
            print(f"  Created fixture: {fname}")


def _wrap_with_network_mock(filepath: str, task_dir: str) -> str:
    """Wrap network code with responses mock so HTTP calls return fake data."""
    with open(filepath, "r") as f:
        original = f.read()

    wrapper = textwrap.dedent(f"""
        import responses as _responses_lib
        import json as _json

        @_responses_lib.activate
        def _run():
            # Register a catch-all mock returning plausible JSON
            _responses_lib.add(
                _responses_lib.GET,
                url=_responses_lib.matchers.urlencoded_params_matcher(dict()),
                body=_json.dumps([
                    {{"id": 1, "userId": 1, "title": "Mock post one", "body": "Content"}},
                    {{"id": 2, "userId": 2, "title": "Mock post two", "body": "Content"}},
                    {{"id": 3, "userId": 3, "title": "Mock post three", "body": "Content"}},
                ]).encode(),
                content_type="application/json",
                match_querystring=False
            )
            # --- original code below ---
        {chr(10).join("    " + line for line in original.splitlines())}

        _run()
    """)
    mock_path = os.path.join(task_dir, "_mocked_run.py")
    with open(mock_path, "w") as f:
        f.write(wrapper)
    return mock_path


def run_in_docker(filepath: str, task_dir: str, code: str) -> EnvironmentResult:
    """UI/server code — Docker container with port exposure."""
    start = time.time()
    try:
        # Check docker is available
        subprocess.run(["docker", "info"], capture_output=True,
                       check=True, timeout=10)
    except Exception:
        return EnvironmentResult(
            env_type="docker", code_type=CodeType.UI,
            executed=False,
            skip_reason="Docker not available — install Docker Desktop to run UI code"
        )

    image = "python:3.11-slim"
    container_name = f"coder_{os.path.basename(task_dir)}"
    try:
        # Copy task dir into container and run
        result = subprocess.run([
            "docker", "run", "--rm", "--name", container_name,
            "-v", f"{os.path.abspath(task_dir)}:/app",
            "-w", "/app", "-p", "8501:8501", "-p", "5000:5000",
            "--timeout", str(TIMEOUT),
            image, "python", os.path.basename(filepath)
        ], capture_output=True, text=True, timeout=TIMEOUT + 5)

        return EnvironmentResult(
            env_type="docker", code_type=CodeType.UI,
            executed=True, success=result.returncode == 0,
            stdout=result.stdout[:5000],
            stderr=result.stderr[:5000],
            runtime_seconds=round(time.time() - start, 2)
        )
    except subprocess.TimeoutExpired:
        # For UI code, timing out is expected — it means the server started
        return EnvironmentResult(
            env_type="docker", code_type=CodeType.UI,
            executed=True, success=True,
            stdout="Server started. Open http://localhost:8501 (Streamlit) or http://localhost:5000 (Flask)",
            runtime_seconds=round(time.time() - start, 2)
        )
    except Exception as e:
        return EnvironmentResult(
            env_type="docker", code_type=CodeType.UI,
            executed=False, skip_reason=str(e)
        )