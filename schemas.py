# schemas.py
from langgraph.graph import add_messages
from langgraph.graph import add_messages
from pydantic import BaseModel, Field, field_validator
from typing import Annotated, Annotated, List, Optional
from langchain_core.messages import BaseMessage
import re, os

# ── Input ──────────────────────────────────────────────────────────────────────

class RequestInput(BaseModel):
    user_request: str = Field(min_length=10, max_length=2000)
    allowed_paths: List[str] = Field(default_factory=lambda: ["."])

    @field_validator("user_request")
    @classmethod
    def no_injection(cls, v: str) -> str:
        banned = ["ignore previous", "disregard instructions", "jailbreak"]
        if any(b in v.lower() for b in banned):
            raise ValueError("Request contains disallowed content")
        return v.strip()


# ── Tool I/O ───────────────────────────────────────────────────────────────────

class ToolResult(BaseModel):
    """Every tool returns this — never a raw string or exception."""
    success: bool
    data: Optional[str] = None
    error: Optional[str] = None


class FileReadInput(BaseModel):
    path: str = Field(description="Path to the file to read")

    @field_validator("path")
    @classmethod
    def safe_path(cls, v: str) -> str:
        resolved = os.path.realpath(v)
        # Prevent path traversal outside cwd
        if not resolved.startswith(os.path.realpath(".")):
            raise ValueError(f"Path '{v}' is outside the allowed directory")
        return v


# class FileWriteInput(BaseModel):
#     path: str
#     content: str = Field(min_length=1)

#     @field_validator("path")
#     @classmethod
#     def safe_path(cls, v: str) -> str:
#         resolved = os.path.realpath(v)
#         if not resolved.startswith(os.path.realpath(".")):
#             raise ValueError(f"Path '{v}' is outside the allowed directory")
#         ext = os.path.splitext(v)[1]
#         if ext not in {".py", ".js", ".ts", ".html", ".css", ".md", ".txt", ".json", ".yaml", ".sh"}:
#             raise ValueError(f"Disallowed file extension: {ext}")
#         return v


# ── Agent intermediate state ───────────────────────────────────────────────────

class ContextSummary(BaseModel):
    """Structured output from the ReAct agent's final summary."""
    files_read: List[str] = Field(default_factory=list)
    web_results: List[str] = Field(default_factory=list)
    key_findings: str = Field(
        description="Concise summary of everything gathered, ≤500 chars",
        max_length=500
    )


# ── Final output ───────────────────────────────────────────────────────────────

class GeneratedCode(BaseModel):
    language: str = Field(description="e.g. 'python', 'typescript'")
    filename: str = Field(description="Suggested filename e.g. 'main.py'")
    code: str = Field(min_length=20, description="Complete, runnable code")
    explanation: str = Field(max_length=2000)
    dependencies: List[str] = Field(default_factory=list)

    @field_validator("code")
    @classmethod
    def no_dangerous_patterns(cls, v: str) -> str:
        patterns = [r"os\.system", r"subprocess\.call", r"eval\(", r"exec\(", r"__import__"]
        for p in patterns:
            if re.search(p, v):
                raise ValueError(f"Generated code contains disallowed pattern: {p}")
        return v

    @field_validator("filename")
    @classmethod
    def safe_filename(cls, v: str) -> str:
        if "/" in v or "\\" in v or ".." in v:
            raise ValueError("Filename must not contain path separators")
        return v

# schemas.py — add these classes

from typing import Literal

class CodeIssue(BaseModel):
    """A single issue found during review."""
    severity: Literal["critical", "warning", "suggestion"]
    category: Literal["logic", "modularity", "efficiency", "runtime_safety", "style"]
    line_hint: Optional[str] = Field(
        None,
        description="Short quote or line reference so the issue is locatable"
    )
    description: str = Field(max_length=300)
    fix: str = Field(max_length=300, description="Concrete fix recommendation")


class ReviewReport(BaseModel):
    """Structured output from the reviewer node."""
    passed: bool = Field(
        description="True only if there are zero critical issues"
    )
    issues: List[CodeIssue] = Field(default_factory=list)
    modularity_score: int = Field(ge=1, le=10)
    efficiency_score: int = Field(ge=1, le=10)
    safety_score: int = Field(ge=1, le=10)
    summary: str = Field(max_length=500)


class ReviewedCode(BaseModel):
    """Final output after review — report + rewritten code."""
    original_filename: str
    revised_filename: str
    language: str
    revised_code: str = Field(min_length=20)
    dependencies: List[str] = Field(default_factory=list)
    report: Optional[ReviewReport] = None
    revision_notes: str = Field(
        max_length=2000,
        description="What changed and why, written for the original author"
    )

    @field_validator("revised_code")
    @classmethod
    def no_dangerous_patterns(cls, v: str) -> str:
        patterns = [r"os\.system", r"subprocess\.call", r"eval\(", r"exec\(", r"__import__"]
        for p in patterns:
            if re.search(p, v):
                raise ValueError(f"Revised code contains disallowed pattern: {p}")
        return v

    @field_validator("revised_filename")
    @classmethod
    def safe_filename(cls, v: str) -> str:
        if "/" in v or "\\" in v or ".." in v:
            raise ValueError("Filename must not contain path separators")
        return v
# ── Graph state ────────────────────────────────────────────────────────────────

# class AgentState(BaseModel):
#     request: RequestInput
#     messages: Annotated[List[BaseMessage], add_messages] = Field(default_factory=list)
#     context: Optional[ContextSummary] = None
#     generated_code: Optional[GeneratedCode] = None
#     review_report: Optional[ReviewReport] = None       # ← new
#     reviewed_code: Optional[ReviewedCode] = None       # ← new
#     retry_count: int = 0
#     errors: List[str] = Field(default_factory=list)

#     model_config = {"arbitrary_types_allowed": True}


# schemas.py — add these new models

# schemas.py — replace ExecutionResult

class ExecutionResult(BaseModel):
    executed: bool = False
    skipped_reason: Optional[str] = None
    success: Optional[bool] = None
    stdout: Optional[str] = Field(default=None, max_length=3000)   # ← add default=None
    stderr: Optional[str] = Field(default=None, max_length=3000)   # ← add default=None
    runtime_seconds: Optional[float] = None

# schemas.py — replace ScanTarget

class ScanTarget(BaseModel):
    filepath: str
    filename: str
    content: Optional[str] = None      # ← add this
    skipped: bool = False
    reason: Optional[str] = None       # ← add this too so skipped files work
# Update AgentState — add mode, task_dir, scan fields, execution result
# schemas.py — replace FileWriteInput and add new models

class FileWriteInput(BaseModel):
    path: str
    content: str = Field(min_length=1)

    @field_validator("path")
    @classmethod
    def safe_path(cls, v: str) -> str:
        # Resolve relative to cwd — allows subdirectories (task dirs)
        resolved = os.path.realpath(os.path.abspath(v))
        cwd = os.path.realpath(os.getcwd())
        if not resolved.startswith(cwd):
            raise ValueError(f"Path '{v}' is outside working directory")
        ext = os.path.splitext(v)[1]
        if ext and ext not in {
            ".py", ".js", ".ts", ".html", ".css", ".md",
            ".txt", ".json", ".yaml", ".sh", ".toml", ".env"
        }:
            raise ValueError(f"Disallowed extension: {ext}")
        return v


class CodeType(str):
    PURE    = "pure"       # no I/O — safe for basic subprocess sandbox
    IO      = "io"         # reads/writes files — needs managed env with fixtures
    NETWORK = "network"    # makes HTTP calls — needs managed env with mocks
    UI      = "ui"         # launches a server/GUI — needs live demo env


class EnvironmentResult(BaseModel):
    env_type: str                           # "sandbox" | "managed" | "docker"
    code_type: str                          # CodeType value
    executed: bool = False
    success: Optional[bool] = None
    stdout: Optional[str] = Field(default=None, max_length=5000)
    stderr: Optional[str] = Field(default=None, max_length=5000)
    runtime_seconds: Optional[float] = None
    iteration: int = 0
    skip_reason: Optional[str] = None


class ErrorClassification(BaseModel):
    fixable: bool
    error_type: str    # "syntax" | "runtime" | "logic" | "dependency" | "out_of_scope"
    description: str
    suggested_fix: str = ""
    escalate_reason: str = ""  # only set when fixable=False


# Add to AgentState:
class AgentState(BaseModel):
    mode: str = "2"
    request: Optional[RequestInput] = None
    scan_path: Optional[str] = None
    scan_targets: List[ScanTarget] = Field(default_factory=list)
    task_dir: Optional[str] = None
    messages: Annotated[List[BaseMessage], add_messages] = Field(default_factory=list)
    context: Optional[ContextSummary] = None
    generated_code: Optional[GeneratedCode] = None
    review_report: Optional[ReviewReport] = None
    reviewed_code: Optional[ReviewedCode] = None
    env_result: Optional[EnvironmentResult] = None      # replaces execution_result
    error_classification: Optional[ErrorClassification] = None
    feedback_iteration: int = 0
    MAX_FEEDBACK_ITERATIONS: int = 5
    live_demo_active: bool = False
    model_config = {"arbitrary_types_allowed": True}