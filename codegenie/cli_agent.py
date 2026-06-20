"""
The Code Genie terminal agent loop.

This is the brain of the CLI: it keeps a running conversation with the LLM,
exposes the tools in tools.py, executes tool calls the model requests, and feeds
the observations back until the model produces a final text answer.

The loop is provider-agnostic above the transport layer — it relies on
llm_client.chat_with_tools() to speak whichever OpenAI-compatible provider is
configured (Groq / OpenRouter).
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .llm_client import chat_with_tools, LLMConfigError, LLMError
from .tools import TOOL_SCHEMAS, WRITE_TOOLS, dispatch_tool, ToolError

SYSTEM_PROMPT = """You are Code Genie, an autonomous coding assistant that works \
directly inside the user's project from the terminal.

You can read files, list directories, write/overwrite files, and run shell \
commands using the provided tools. Work step by step:
- Gather context with read_file / list_dir BEFORE editing anything.
- When you change code, make the smallest correct change and follow the \
project's existing conventions.
- Prefer running the project's own tests/build to verify your work.
- When the task is done, reply with a short plain-text summary of what you did. \
Do not call a tool in the same message as your final summary.

Be concise. Never invent file paths — list directories to discover them."""

# Safety valve: stop the loop if the model goes haywire calling tools forever.
MAX_STEPS = 25


@dataclass
class AgentEvent:
    """A single thing that happened during a turn, for the REPL to render."""
    kind: str                      # "assistant_text" | "tool_call" | "tool_result" | "error"
    text: str = ""
    tool_name: str = ""
    tool_args: dict = field(default_factory=dict)


# A confirmer takes (tool_name, tool_args) and returns True to allow the action.
ConfirmFn = Callable[[str, dict], bool]


class Agent:
    def __init__(self, workdir: Path, confirm: Optional[ConfirmFn] = None):
        self.workdir = workdir
        # Default to auto-allowing if no confirmer is supplied (e.g. in tests).
        self.confirm: ConfirmFn = confirm or (lambda name, args: True)
        self.messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]

    def _parse_args(self, raw_args: str) -> tuple[Optional[dict], Optional[str]]:
        """Parse the model's tool-call arguments JSON.

        Returns (args, error). On success error is None. On failure args is None
        and error explains the problem so it can be fed back to the model instead
        of silently running the tool with empty/garbage arguments.
        """
        if not raw_args or not raw_args.strip():
            return {}, None
        try:
            parsed = json.loads(raw_args)
        except json.JSONDecodeError as e:
            return None, f"Your tool arguments were not valid JSON ({e}). Re-issue the call with valid JSON."
        if not isinstance(parsed, dict):
            return None, "Tool arguments must be a JSON object."
        return parsed, None

    def run_turn(self, user_input: str):
        """
        Process one user message. Yields AgentEvent objects as work happens.

        This is a generator so the REPL can stream output live instead of
        waiting for the whole turn to finish.
        """
        self.messages.append({"role": "user", "content": user_input})

        for _ in range(MAX_STEPS):
            try:
                assistant_msg = chat_with_tools(self.messages, TOOL_SCHEMAS)
            except (LLMConfigError, LLMError) as e:
                # On the very first model call of this turn, drop the dangling
                # user message (which has no assistant reply) so history stays
                # clean and the user can simply retype to retry.
                if self.messages and self.messages[-1].get("role") == "user":
                    self.messages.pop()
                yield AgentEvent("error", text=str(e))
                return

            tool_calls = assistant_msg.get("tool_calls") or []
            content = assistant_msg.get("content") or ""

            # Record the assistant message verbatim so tool_call_ids line up.
            self.messages.append({
                "role": "assistant",
                "content": content,
                **({"tool_calls": tool_calls} if tool_calls else {}),
            })

            if content.strip():
                yield AgentEvent("assistant_text", text=content.strip())

            if not tool_calls:
                return  # final answer reached

            for call in tool_calls:
                fn = call.get("function", {})
                name = fn.get("name", "")
                args, parse_error = self._parse_args(fn.get("arguments", "") or "")
                call_id = call.get("id", "")

                yield AgentEvent("tool_call", tool_name=name, tool_args=(args or {}))

                if parse_error is not None:
                    observation = f"ERROR: {parse_error}"
                    yield AgentEvent("tool_result", tool_name=name, text=observation)
                elif name in WRITE_TOOLS and not self.confirm(name, args):
                    # Gate mutating tools behind user confirmation.
                    observation = "User declined to run this action."
                    yield AgentEvent("tool_result", tool_name=name, text=observation)
                else:
                    try:
                        observation = dispatch_tool(name, args, self.workdir)
                    except ToolError as e:
                        observation = f"ERROR: {e}"
                    yield AgentEvent("tool_result", tool_name=name, text=observation)

                self.messages.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": observation,
                })
            # loop again so the model can react to the tool results

        yield AgentEvent("error", text=f"Stopped after {MAX_STEPS} steps without a final answer.")
