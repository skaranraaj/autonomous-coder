# callbacks.py
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_core.outputs import LLMResult
from typing import Any, Dict, List, Union
import json, time

CYAN   = "\033[96m"
YELLOW = "\033[93m"
GREEN  = "\033[92m"
RED    = "\033[91m"
GRAY   = "\033[90m"
BOLD   = "\033[1m"
RESET  = "\033[0m"

class StepStreamingCallback(BaseCallbackHandler):
    """Prints every meaningful agent step to stdout as it happens."""

    def __init__(self):
        self._step = 0
        self._start_time = time.time()

    def _elapsed(self) -> str:
        return f"{GRAY}+{time.time() - self._start_time:.1f}s{RESET}"

    # ── LLM thinking ──────────────────────────────────────────────────────────

    def on_llm_start(self, serialized: Dict, prompts: List[str], **kwargs):
        self._step += 1
        print(f"\n{CYAN}{BOLD}[Step {self._step}] 🤔 LLM thinking...{RESET} {self._elapsed()}")

    def on_llm_end(self, response: LLMResult, **kwargs):
        # Print a short preview of the LLM's response text
        try:
            text = response.generations[0][0].text.strip()
            preview = text[:120] + ("..." if len(text) > 120 else "")
            print(f"  {GRAY}↳ {preview}{RESET}")
        except Exception:
            pass

    # ── Tool calls ────────────────────────────────────────────────────────────

    def on_tool_start(self, serialized: Dict, input_str: str, **kwargs):
        tool_name = serialized.get("name", "unknown_tool")
        # Trim long inputs for display
        display_input = input_str[:80] + ("..." if len(input_str) > 80 else "")
        print(f"\n{YELLOW}{BOLD}  → Tool: {tool_name}{RESET}  {GRAY}input: {display_input}{RESET}")

    def on_tool_end(self, output: str, **kwargs):
        try:
            parsed = json.loads(output)
            if parsed.get("success"):
                data_preview = str(parsed.get("data", ""))[:100]
                print(f"  {GREEN}✓ success:{RESET} {GRAY}{data_preview}...{RESET}")
            else:
                print(f"  {RED}✗ error:{RESET} {parsed.get('error', 'unknown')}")
        except Exception:
            print(f"  {GREEN}✓{RESET} {GRAY}{str(output)[:100]}{RESET}")

    def on_tool_error(self, error: Union[Exception, KeyboardInterrupt], **kwargs):
        print(f"  {RED}✗ Tool error: {error}{RESET}")

    # ── Agent decisions ───────────────────────────────────────────────────────

    def on_agent_action(self, action, **kwargs):
        print(f"  {CYAN}↪ Decided to call: {BOLD}{action.tool}{RESET}")

    def on_agent_finish(self, finish, **kwargs):
        print(f"\n{GREEN}{BOLD}  ✔ Agent finished{RESET} {self._elapsed()}")

    # ── Chain/node transitions ─────────────────────────────────────────────────

    def on_chain_start(self, serialized: Dict, inputs: Dict, **kwargs):
        if not serialized:
            return
        name = serialized.get("name") or serialized.get("id", ["?"])[-1]
        # Only print top-level graph node transitions, skip internal noise
        interesting = {"validate_input", "gather_context", "generate_code", "write_output"}
        if name in interesting:
            bar = "─" * 40
            print(f"\n{BOLD}{bar}{RESET}")
            print(f"{BOLD}▶ Node: {name}{RESET}  {self._elapsed()}")

    def on_chain_error(self, error: Union[Exception, KeyboardInterrupt], **kwargs):
        print(f"\n{RED}{BOLD}✗ Chain error: {error}{RESET}")