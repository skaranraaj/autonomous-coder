"""
error_capture.py — Single sink for errors from ALL streams.

Any subsystem (Flask log thread, Vite log thread, npm/pip install, the pipeline's
own except block, the browser agent, future tools) calls capture(source, text,
task_dir). The pipeline drains the buffer at checkpoints and routes each block to
diagnose_and_fix(), which CLASSIFIES it via its matcher-free signature.

Capture does NOT classify — that's the diagnostician's job. Capture only:
  • detects   — is this line/block actually an error vs normal output?
  • groups    — keep a multi-line traceback/error block whole
  • buffers   — keyed by task_dir, drained by the pipeline

Adding a new tool later needs ZERO new routing: point its output at capture().
"""

import re
import threading

_buffers: dict = {}          # task_dir -> list[{"source": str, "text": str}]
_lock = threading.Lock()

# Generic, tool/language-agnostic error signals. DETECTION, not classification.
_ERROR_SIGNALS = (
    "error", "exception", "traceback", "failed", "cannot find", "not found",
    "unexpected token", "could not", "refused", "fatal", "unresolved",
    "no module named", "is not defined", "modulenotfound", "importerror",
    "syntaxerror", "typeerror", "valueerror", "keyerror", "attributeerror",
    "failed to resolve", "pre-transform", "internal server error",
)
# HTTP 4xx/5xx in a Flask/dev-server access line: "GET /x HTTP/1.1" 404
_HTTP_ERR = re.compile(r'HTTP/1\.\d"\s+[45]\d{2}\b')
# Lines that contain an error-ish word but are NORMAL output — never capture.
_IGNORE = (
    "favicon", "react-devtools", "download the react", "debug mode: off",
    "warning: this is a development server", "press h + enter",
    "do not use it in a production", "use a production wsgi",
)


def _looks_like_error(line: str) -> bool:
    low = line.lower()
    if any(n in low for n in _IGNORE):
        return False
    if _HTTP_ERR.search(line):
        return True
    return any(sig in low for sig in _ERROR_SIGNALS)


def capture(source: str, text: str, task_dir: str):
    """Call from anywhere. `text` may be a single line or a multi-line block.
    Non-error text is dropped cheaply so callers can pipe everything in."""
    if not text or not task_dir:
        return
    if not any(_looks_like_error(l) for l in text.splitlines()):
        return
    with _lock:
        _buffers.setdefault(task_dir, []).append(
            {"source": source, "text": text[:4000]}
        )


def drain(task_dir: str) -> list:
    """Pipeline pulls captured error blocks at a checkpoint, emptying the buffer.
    Returns [{"source","text"}, ...]."""
    with _lock:
        return _buffers.pop(task_dir, [])


def peek(task_dir: str) -> int:
    """Number of buffered error blocks without draining (for logging)."""
    with _lock:
        return len(_buffers.get(task_dir, []))


class StreamCapturer:
    """
    Wraps a subprocess log thread so it PRINTS as before AND captures error
    blocks. Consecutive error-ish lines are grouped into one block so a traceback
    stays whole instead of fragmenting into useless single lines.

    Usage in a reader thread:
        cap = StreamCapturer("flask", task_dir)
        for line in stream:
            print(line); cap.feed(line)
        cap.flush()
    """

    def __init__(self, source: str, task_dir: str, max_block: int = 18):
        self.source = source
        self.task_dir = task_dir
        self.max_block = max_block
        self._block: list = []
        self._capturing = False

    def feed(self, line: str):
        starts = _looks_like_error(line)
        if starts or self._capturing:
            self._capturing = True
            self._block.append(line)
            # End a block at a stack-frame line ("at ..."/"  File ...") tail-off,
            # or when it grows too long. Tracebacks end with the frame list; an
            # HTTP error line is a one-liner so it flushes immediately next non-err.
            ended = (
                line.strip().startswith("at ")
                or len(self._block) >= self.max_block
                or _HTTP_ERR.search(line) is not None
            )
            if ended:
                self.flush()
        # A clean non-error line after an open block closes it.
        elif self._block:
            self.flush()

    def flush(self):
        if self._block:
            capture(self.source, "\n".join(self._block), self.task_dir)
            self._block = []
            self._capturing = False