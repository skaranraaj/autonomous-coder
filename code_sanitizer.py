"""
code_sanitizer.py — strip the "smart" unicode punctuation LLMs emit into code.

The problem (seen breaking THREE runs): LLMs emit typographic unicode — non-breaking
hyphen (U+2011), curly quotes (U+2018/2019/201C/201D), em/en dashes, ellipsis, and
invisible characters (zero-width space U+200B, BOM U+FEFF, non-breaking space U+00A0).
On Windows these blow up cp1252 file ops ('charmap' codec can't encode '\\u2011') and
break Python/JS parsers ('invalid character U+2011'). They've broken the JSX syntax
check AND the diagnostician's fixer.

The fix: normalize these to ASCII equivalents at the WRITE step, so every file on disk
is clean before anything reads, checks, parses, or fixes it. One pass, runs once per
write, deterministic, zero LLM.

Nuance — DON'T corrupt legitimate content: we only replace the specific typographic
characters that (a) have safe ASCII equivalents AND (b) cause tooling failures. We do
NOT strip arbitrary non-ASCII (emoji, accented names in UI text, CJK) — those are
valid and may be intentional in user-facing strings. The map is deliberately narrow:
punctuation-that-should-have-been-ASCII, plus invisibles that are never intentional.
"""

# Narrow, safe map: typographic punctuation → ASCII, and invisibles → removed.
# Each entry is something an LLM emitted where a plain ASCII char was meant.
_REPLACEMENTS = {
    # Dashes / hyphens that look like '-' but aren't
    "\u2010": "-",   # hyphen
    "\u2011": "-",   # non-breaking hyphen  ← the one that broke 3 runs
    "\u2012": "-",   # figure dash
    "\u2013": "-",   # en dash
    "\u2014": "--",  # em dash
    "\u2015": "--",  # horizontal bar
    "\u2212": "-",   # minus sign (math, not hyphen)
    # Single quotes / apostrophes
    "\u2018": "'",   # left single quote
    "\u2019": "'",   # right single quote (apostrophe)
    "\u201A": "'",   # single low-9 quote
    "\u201B": "'",   # single high-reversed-9 quote
    "\u2032": "'",   # prime
    # Double quotes
    "\u201C": '"',   # left double quote
    "\u201D": '"',   # right double quote
    "\u201E": '"',   # double low-9 quote
    "\u2033": '"',   # double prime
    # Other punctuation
    "\u2026": "...", # horizontal ellipsis
    # Invisible / space characters — never intentional in code, always harmful
    "\u00A0": " ",   # non-breaking space (breaks indentation)
    "\u200B": "",    # zero-width space
    "\u200C": "",    # zero-width non-joiner
    "\u200D": "",    # zero-width joiner
    "\uFEFF": "",    # BOM / zero-width no-break space
}

# Precompute a translation table for fast str.translate.
_TRANS = {ord(k): v for k, v in _REPLACEMENTS.items()}


def sanitize_code(text: str) -> str:
    """
    Replace LLM-emitted typographic/invisible unicode with ASCII equivalents.
    Safe to call on any source file (.py, .jsx, .js, .ts, .json, .css, .md, .txt).
    Leaves legitimate unicode (emoji, accented letters, CJK) untouched — only the
    specific punctuation-that-should've-been-ASCII and invisibles are changed.
    """
    if not text:
        return text
    return text.translate(_TRANS)


def sanitize_file(path: str) -> bool:
    """
    Read a file, sanitize it, and rewrite ONLY if something changed. Uses utf-8 read
    with errors='replace' so a partially-corrupt file still loads. Returns True if the
    file was modified. Writes back as utf-8. Safe no-op on clean files.
    """
    import os
    if not os.path.isfile(path):
        return False
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            original = f.read()
    except Exception:
        return False
    cleaned = sanitize_code(original)
    if cleaned == original:
        return False
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(cleaned)
        return True
    except Exception:
        return False


def find_offenders(text: str) -> list:
    """Debug helper: list (char, codepoint, count) of sanitizable chars present."""
    out = []
    for ch in _REPLACEMENTS:
        n = text.count(ch)
        if n:
            out.append((ch, f"U+{ord(ch):04X}", n))
    return out