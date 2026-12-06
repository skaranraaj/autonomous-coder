# feedback.py
from langchain_core.messages import HumanMessage, SystemMessage
from schemas import ErrorClassification, EnvironmentResult
from typing import cast
from pydantic import ValidationError
import json, re

CLASSIFIER_PROMPT = """You are an error triage agent. Given execution output from
running Python code, classify whether the error is fixable autonomously or needs
user escalation.

Fixable errors (return fixable=true):
- SyntaxError, NameError, TypeError, AttributeError, IndexError, KeyError
- ImportError / ModuleNotFoundError
- FileNotFoundError (fixture not created correctly)
- Logic errors visible from the traceback
- Wrong variable name, missing return, off-by-one

Out-of-scope errors (return fixable=false):
- Requires real credentials (API keys, database passwords)
- Needs hardware (GPU, camera, microphone)
- External service permanently down
- Fundamental design flaw requiring full rewrite beyond the reviewer's scope
- Infinite loop with no clear fix

Return ONLY valid JSON matching:
{
  "fixable": bool,
  "error_type": "syntax|runtime|logic|dependency|out_of_scope",
  "description": "one sentence",
  "suggested_fix": "concrete fix if fixable, else empty string",
  "escalate_reason": "why user must intervene if not fixable, else empty string"
}
"""


def classify_error(llm, result: EnvironmentResult) -> ErrorClassification:
    prompt = (
        f"Execution environment: {result.env_type}\n"
        f"Exit success: {result.success}\n"
        f"stdout:\n{result.stdout or '(none)'}\n"
        f"stderr:\n{result.stderr or '(none)'}\n\n"
        f"Classify this error."
    )
    response = llm.invoke([
        SystemMessage(content=CLASSIFIER_PROMPT),
        HumanMessage(content=prompt)
    ])
    raw = response.content.strip()
    try:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        data  = json.loads(match.group()) if match else {}
        return ErrorClassification.model_validate(data)
    except Exception:
        return ErrorClassification(
            fixable=False,
            error_type="out_of_scope",
            description="Could not parse error classification",
            escalate_reason="Classifier failed — manual review needed"
        )


def build_fix_prompt(original_request: str, current_code: str,
                     error_class: ErrorClassification,
                     result: EnvironmentResult,
                     iteration: int) -> str:
    return (
        f"Iteration {iteration} — fix this code.\n\n"
        f"Original task: {original_request}\n\n"
        f"Current code:\n```python\n{current_code}\n```\n\n"
        f"Error type: {error_class.error_type}\n"
        f"Description: {error_class.description}\n"
        f"Suggested fix: {error_class.suggested_fix}\n\n"
        f"Actual stderr:\n{result.stderr or '(none)'}\n\n"
        f"Rewrite the COMPLETE file to fix this. "
        f"revised_filename must stay the same. "
        f"revision_notes must explain exactly what you changed and why."
    )