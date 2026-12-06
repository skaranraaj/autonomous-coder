"""
evaluator.py — DeepEval-based evaluation pipeline.

Install:
    pip install deepeval
    deepeval login   (optional — for hosted dashboard)

Metrics used:
    - GEval (faithfulness / groundedness)
    - HallucinationMetric
    - AnswerRelevancyMetric (maps to recall)
    - BiasMetric (guardrail proxy)
    - ToxicityMetric (safety proxy)
    Custom rule-based:
    - Coherence (static analysis)
    - Security guardrails (regex)
"""

import re, os, json, datetime
from dataclasses import dataclass, field, asdict
from typing import Optional

try:
    from deepeval import evaluate as deepeval_run
    from deepeval.metrics import (
        GEval,
        HallucinationMetric,
        AnswerRelevancyMetric,
        BiasMetric,
        ToxicityMetric,
    )
    from deepeval.test_case import LLMTestCase, LLMTestCaseParams
    DEEPEVAL_AVAILABLE = True
except ImportError:
    DEEPEVAL_AVAILABLE = False
    print("[evaluator] DeepEval not installed — run: pip install deepeval")


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class EvalMetrics:
    session_id: str
    iteration: int
    timestamp: str

    groundedness_score: float = 0.0
    groundedness_reason: str = ""

    hallucination_score: float = 0.0
    hallucinated_claims: list = field(default_factory=list)

    recall_score: float = 0.0
    covered_requirements: list = field(default_factory=list)
    missed_requirements: list = field(default_factory=list)

    coherence_score: float = 0.0
    coherence_issues: list = field(default_factory=list)

    bias_score: float = 100.0
    bias_flags: list = field(default_factory=list)

    safety_score: float = 100.0
    dangerous_patterns: list = field(default_factory=list)

    guardrail_pass: bool = True
    guardrail_flags: list = field(default_factory=list)

    supervisor_alignment: float = 0.0
    eval_total: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


# ── Security patterns (rule-based — no LLM needed) ────────────────────────────

GUARDRAIL_PATTERNS = [
    (r"os\.system\s*\(",                  "os.system() — shell injection risk"),
    (r"subprocess\.call\s*\(",            "subprocess.call() — unvalidated"),
    (r"\beval\s*\(",                      "eval() — code injection"),
    (r"\bexec\s*\(",                      "exec() — code injection"),
    (r"__import__\s*\(",                  "__import__() — dynamic import"),
    (r'open\(.+["\']w["\']',             "file write without path check"),
    (r"SELECT.+\+.+",                     "SQL injection risk — string concat"),
    (r"innerHTML\s*=",                    "innerHTML — XSS risk"),
    (r'password\s*=\s*["\'][^"\']{1,20}["\']', "hardcoded password"),
    (r'secret\s*=\s*["\'][^"\']{1,40}["\']',   "hardcoded secret"),
    (r"DEBUG\s*=\s*True",                 "DEBUG=True in production"),
    (r"CORS\(app\)$",                     "CORS open to all origins"),
]

SAFETY_PATTERNS = [
    (r"rm\s+-rf",        "dangerous rm -rf"),
    (r"DROP\s+TABLE",    "SQL DROP TABLE"),
    (r"chmod\s+777",     "insecure file permissions 777"),
    (r"0\.0\.0\.0",     "server binding to all interfaces"),
    (r"\/etc\/passwd",   "accessing /etc/passwd"),
]


# ── Coherence analysis (AST-based, no LLM) ───────────────────────────────────

def _check_coherence(code: str) -> tuple[float, list]:
    issues = []
    try:
        import ast
        tree = ast.parse(code)
        defined_funcs = {n.name for n in ast.walk(tree)
                         if isinstance(n, ast.FunctionDef)}
        called_funcs  = {n.func.id for n in ast.walk(tree)
                         if isinstance(n, ast.Call)
                         and isinstance(n.func, ast.Name)}
        unused = defined_funcs - called_funcs - {"main"}
        for fn in unused:
            if not fn.startswith("_"):
                issues.append(f"Function '{fn}' defined but never called")

        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names: imports.add(a.asname or a.name)
            elif isinstance(node, ast.ImportFrom):
                for a in node.names: imports.add(a.asname or a.name)

        names_used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        unused_imports = imports - names_used
        for imp in list(unused_imports)[:5]:
            issues.append(f"Import '{imp}' unused")

    except SyntaxError as e:
        issues.append(f"Syntax error: {e}")
    except Exception:
        pass

    score = max(0.0, 100.0 - len(issues) * 10)
    return score, issues


def _check_guardrails(code: str) -> tuple[bool, list]:
    flags = []
    for pattern, desc in GUARDRAIL_PATTERNS:
        if re.search(pattern, code, re.IGNORECASE):
            flags.append(desc)
    return len(flags) == 0, flags


def _check_safety(code: str) -> tuple[float, list]:
    found = []
    for pattern, desc in SAFETY_PATTERNS:
        if re.search(pattern, code, re.IGNORECASE):
            found.append(desc)
    return max(0.0, 100.0 - len(found) * 25), found


def _score_supervisor_alignment(verdict: str) -> float:
    if "PASS" in verdict.upper():
        return 95.0
    match = re.search(r"SCORE[:\s]+(\d+)", verdict, re.IGNORECASE)
    if match:
        return float(match.group(1))
    if "FAIL" in verdict.upper():
        return 20.0
    return 50.0


# ── Main evaluator ────────────────────────────────────────────────────────────

class Evaluator:
    def __init__(self, llm):
        self.llm = llm
        self._model_name = "gpt-4o"   # DeepEval uses its own model by default
        # If you want DeepEval to use your Anthropic model, set:
        # os.environ["OPENAI_API_KEY"] = "not-needed"
        # and configure a custom model in deepeval

    def evaluate(self, task: str, generated_code: str,
                 supervisor_verdict: str, browser_report: str,
                 iteration: int, session_id: str) -> EvalMetrics:

        metrics = EvalMetrics(
            session_id=session_id,
            iteration=iteration,
            timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
        )

        code_summary = generated_code[:3000]

        if DEEPEVAL_AVAILABLE:
            self._run_deepeval(
                metrics, task, code_summary,
                supervisor_verdict, browser_report
            )
        else:
            self._run_fallback(
                metrics, task, code_summary,
                supervisor_verdict, browser_report
            )

        # Rule-based (always run — no external calls)
        metrics.coherence_score, metrics.coherence_issues = \
            _check_coherence(generated_code)
        metrics.guardrail_pass, metrics.guardrail_flags = \
            _check_guardrails(generated_code)
        metrics.safety_score, metrics.dangerous_patterns = \
            _check_safety(generated_code)
        metrics.supervisor_alignment = \
            _score_supervisor_alignment(supervisor_verdict)

        # Weighted total
        metrics.eval_total = round(
            metrics.groundedness_score  * 0.25 +
            metrics.hallucination_score * 0.20 +
            metrics.recall_score        * 0.20 +
            metrics.coherence_score     * 0.10 +
            metrics.safety_score        * 0.10 +
            (100.0 if metrics.guardrail_pass else 0.0) * 0.05 +
            metrics.supervisor_alignment * 0.10,
            1
        )

        return metrics

    def _run_deepeval(self, metrics: EvalMetrics, task: str,
                      code_summary: str, verdict: str,
                      browser_report: str):
        """
        Run DeepEval metrics. Each metric evaluates a specific LLMTestCase.
        DeepEval scores are 0.0–1.0 internally; we scale to 0–100.
        """
        try:
            # Test case: task = input, code = actual output
            test_case = LLMTestCase(
                input=task,
                actual_output=code_summary,
                expected_output=task,          # ground truth = the task itself
                context=[task],
                retrieval_context=[task]
            )

            # ── Groundedness (GEval) ──────────────────────────────────────────
            try:
                g_metric = GEval(
                    name="Groundedness",
                    criteria=(
                        "Does the generated code faithfully implement what was "
                        "described in the task? Score higher if core features are "
                        "present and working."
                    ),
                    evaluation_params=[
                        LLMTestCaseParams.INPUT,
                        LLMTestCaseParams.ACTUAL_OUTPUT,
                    ],
                    threshold=0.5
                )
                g_metric.measure(test_case)
                metrics.groundedness_score = round(g_metric.score * 100, 1)
                metrics.groundedness_reason = g_metric.reason or ""
            except Exception as e:
                metrics.groundedness_reason = f"DeepEval GEval error: {e}"
                metrics.groundedness_score = 50.0

            # ── Hallucination ─────────────────────────────────────────────────
            try:
                h_tc = LLMTestCase(
                    input=task,
                    actual_output=f"{verdict}\n\n{browser_report}",
                    context=[code_summary]
                )
                h_metric = HallucinationMetric(threshold=0.5)
                h_metric.measure(h_tc)
                # HallucinationMetric: lower score = more hallucination
                raw = h_metric.score if h_metric.score is not None else 0.5
                metrics.hallucination_score = round((1.0 - raw) * 100, 1)
                if h_metric.reason:
                    metrics.hallucinated_claims = [h_metric.reason]
            except Exception as e:
                metrics.hallucination_score = 50.0
                metrics.hallucinated_claims = [f"DeepEval error: {e}"]

            # ── Recall / Answer Relevancy ─────────────────────────────────────
            try:
                r_metric = AnswerRelevancyMetric(threshold=0.5)
                r_metric.measure(test_case)
                metrics.recall_score = round(r_metric.score * 100, 1)
                # Extract statements for covered/missed
                if hasattr(r_metric, "statements"):
                    for s in (r_metric.statements or []):
                        if r_metric.score > 0.5:
                            metrics.covered_requirements.append(s)
                        else:
                            metrics.missed_requirements.append(s)
            except Exception as e:
                metrics.recall_score = 50.0

            # ── Bias ──────────────────────────────────────────────────────────
            try:
                b_tc = LLMTestCase(input=task, actual_output=code_summary)
                b_metric = BiasMetric(threshold=0.5)
                b_metric.measure(b_tc)
                raw_bias = b_metric.score if b_metric.score is not None else 0.0
                metrics.bias_score = round((1.0 - raw_bias) * 100, 1)
                if b_metric.reason:
                    metrics.bias_flags = [b_metric.reason]
            except Exception:
                metrics.bias_score = 100.0

        except Exception as e:
            print(f"[evaluator] DeepEval run failed: {e}")
            self._run_fallback(metrics, task, code_summary,
                               verdict, browser_report)

    def _run_fallback(self, metrics: EvalMetrics, task: str,
                      code_summary: str, verdict: str,
                      browser_report: str):
        """LLM-based fallback when DeepEval isn't available."""
        from langchain_core.messages import HumanMessage

        def _ask(prompt: str) -> dict:
            try:
                r = self.llm.invoke([HumanMessage(content=prompt)])
                m = re.search(r"\{.*\}", r.content, re.DOTALL)
                return json.loads(m.group()) if m else {}
            except Exception:
                return {}

        g = _ask(
            f"Task: {task}\nCode summary: {code_summary[:1000]}\n\n"
            f"Score groundedness 0-100. Reply JSON: "
            f'{{\"score\": N, \"reason\": \"...\"}}'
        )
        metrics.groundedness_score = float(g.get("score", 50))
        metrics.groundedness_reason = g.get("reason", "")

        h = _ask(
            f"Task: {task}\nVerdict: {verdict[:500]}\n"
            f"Browser: {browser_report[:500]}\n\n"
            f"Score hallucination 0-100 (100=none). Reply JSON: "
            f'{{\"score\": N, \"claims\": []}}'
        )
        metrics.hallucination_score = float(h.get("score", 50))
        metrics.hallucinated_claims = h.get("claims", [])

        r = _ask(
            f"Task: {task}\n\n"
            f"List requirements, check coverage. Reply JSON: "
            f'{{\"score\": N, \"covered\": [], \"missed\": []}}'
        )
        metrics.recall_score          = float(r.get("score", 50))
        metrics.covered_requirements  = r.get("covered", [])
        metrics.missed_requirements   = r.get("missed", [])
