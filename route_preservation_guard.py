# ─────────────────────────────────────────────────────────────────────────────
# Route-preservation guard — paste these helpers into api.py (top-level, near the
# other helper functions). They stop a feature-fix (or any fix) from DESTROYING
# working routes by overwriting app.py with a minimal stub — the exact failure
# that turned a working 80-score app.py into a unittest-only shell.
# ─────────────────────────────────────────────────────────────────────────────
import re as _re_guard


def _extract_routes(code: str) -> set:
    """All Flask/FastAPI route paths declared in `code`. Order-independent set so
    we can detect when a fix DELETES a route that previously existed."""
    routes = set()
    # Flask: @app.route('/api/x', methods=[...])
    for m in _re_guard.finditer(r"@app\.route\(\s*['\"]([^'\"]+)['\"]", code):
        routes.add(m.group(1))
    # FastAPI / Flask 2.x: @app.get('/x'), @app.post('/x'), etc.
    for m in _re_guard.finditer(r"@app\.(?:get|post|put|patch|delete)\(\s*['\"]([^'\"]+)['\"]", code):
        routes.add(m.group(1))
    return routes


def _extract_defs(code: str) -> set:
    """Top-level function/route handler names — a second destruction signal."""
    return set(_re_guard.findall(r"^\s*def\s+(\w+)\s*\(", code, _re_guard.MULTILINE))


def fix_is_safe(old_code: str, new_code: str, *, min_ratio: float = 0.5) -> tuple[bool, str]:
    """
    Decide whether a proposed fix may be written. REJECT if it:
      • removes a route that previously existed (the app-cannibalization bug), or
      • drops below `min_ratio` of the original's size (whole-file gutting), or
      • removes more than one previously-defined function.
    Returns (ok, reason).
    """
    if not old_code:
        return True, "no prior content"
    old_routes, new_routes = _extract_routes(old_code), _extract_routes(new_code)
    lost_routes = old_routes - new_routes
    if lost_routes:
        return False, f"fix would DELETE existing routes: {sorted(lost_routes)}"

    old_defs, new_defs = _extract_defs(old_code), _extract_defs(new_code)
    lost_defs = old_defs - new_defs
    if len(lost_defs) > 1:
        return False, f"fix would DELETE functions: {sorted(lost_defs)}"

    if len(new_code.strip()) < len(old_code.strip()) * min_ratio:
        return False, (f"fix shrinks file from {len(old_code)} to {len(new_code)} "
                       f"chars (<{int(min_ratio*100)}%) — likely gutted the app")
    return True, "ok"