# scoring.py
import re, subprocess, sys, os
from dataclasses import dataclass
from typing import Optional

@dataclass
class ScoreResult:
    goal_score: float        # 0-100: how well does it match the user's goal
    code_quality: float      # 0-100: lint + complexity
    ui_fidelity: float       # 0-100: visual correctness (if UI exists)
    iteration_penalty: float # 0-100: 100 = 0 iterations, decreases per retry
    total: float
    notes: str


def score_goal(task: str, output: str, supervisor_verdict: str) -> float:
    """
    Supervisor already classified goal completion — extract its 0-100 score.
    Falls back to keyword overlap if parsing fails.
    """
    match = re.search(r"SCORE[:\s]+(\d+)", supervisor_verdict, re.IGNORECASE)
    if match:
        return min(100.0, float(match.group(1)))
    # Simple fallback: word overlap between task and output
    task_words  = set(task.lower().split())
    out_words   = set(output.lower().split())
    overlap     = len(task_words & out_words) / max(len(task_words), 1)
    return round(min(100.0, overlap * 200), 1)


def score_code_quality(filepath: str) -> float:
    """Run ruff and radon, return 0-100 quality score."""
    if not os.path.exists(filepath):
        return 0.0
    score = 100.0
    try:
        result = subprocess.run(
            [sys.executable, "-m", "ruff", "check",
             "--output-format=json", filepath],
            capture_output=True, text=True, timeout=15
        )
        if result.stdout.strip():
            import json
            violations = json.loads(result.stdout)
            # Deduct per violation by severity
            for v in violations:
                code = v.get("code", "")
                if code.startswith("E") or code.startswith("F"):
                    score -= 5
                else:
                    score -= 2
    except Exception:
        pass
    try:
        from radon.complexity import cc_visit, cc_rank
        with open(filepath) as f:
            code = f.read()
        for block in cc_visit(code):
            if block.complexity > 15:   score -= 10
            elif block.complexity > 10: score -= 5
    except Exception:
        pass
    return max(0.0, round(score, 1))


def score_ui_fidelity(screenshot_path: Optional[str],
                      browser_report: str) -> float:
    """
    Score the UI based on the browser agent's report.
    Full Playwright screenshot diffing is optional future work.
    """
    if not screenshot_path or not browser_report:
        return 50.0   # neutral when no UI exists

    score = 100.0
    report_lower = browser_report.lower()
    deductions = {
        "error":       20, "exception":  20, "traceback":  20,
        "not found":   15, "blank":      15, "empty":      15,
        "broken":      10, "failed":     10, "crash":      20,
        "timeout":     10, "unreachable":15,
    }
    for keyword, penalty in deductions.items():
        if keyword in report_lower:
            score -= penalty

    bonuses = {
        "loaded":  10, "visible": 10, "rendered": 10,
        "working": 10, "success": 10,
    }
    for keyword, bonus in bonuses.items():
        if keyword in report_lower:
            score += bonus

    return max(0.0, min(100.0, round(score, 1)))


def score_iterations(iteration: int, max_iter: int = 5) -> float:
    """Fewer iterations = higher score."""
    return max(0.0, round(100.0 - (iteration / max_iter) * 100, 1))


def compute_total(goal: float, quality: float,
                  ui: float, penalty: float) -> float:
    return round(goal * 0.4 + quality * 0.3 + ui * 0.2 + penalty * 0.1, 1)


def run_scoring(task: str, output: str, supervisor_verdict: str,
                reviewed_filepath: Optional[str], screenshot_path: Optional[str],
                browser_report: str, iteration: int) -> ScoreResult:
    goal    = score_goal(task, output, supervisor_verdict)
    quality = score_code_quality(reviewed_filepath) if reviewed_filepath else 50.0
    ui      = score_ui_fidelity(screenshot_path, browser_report)
    penalty = score_iterations(iteration)
    total   = compute_total(goal, quality, ui, penalty)
    notes   = (f"goal={goal} quality={quality} "
               f"ui={ui} iter_penalty={penalty}")
    return ScoreResult(goal, quality, ui, penalty, total, notes)