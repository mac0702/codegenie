"""
Tools available to the Code Genie terminal agent.

Each tool is a plain Python function that returns a string (the observation the
LLM sees). All filesystem tools are sandboxed to the agent's working directory
so the model can't read or clobber files elsewhere on the machine.

The TOOL_SCHEMAS list is the OpenAI-compatible "tools" payload sent to the LLM.
dispatch_tool() maps a tool name + parsed arguments to the right function.
"""

import os
import subprocess
from pathlib import Path
from typing import Callable

# Commands we refuse to run outright. This is a guardrail, not a security
# boundary — the agent always asks the user before running shell commands.
_DANGEROUS_COMMAND_FRAGMENTS = (
    "rm -rf /",
    "rm -rf /*",
    ":(){:|:&};:",      # fork bomb
    "mkfs",
    "dd if=",
    "> /dev/sda",
)

MAX_READ_BYTES = 200_000          # don't blow up context with huge files
MAX_COMMAND_OUTPUT = 10_000       # truncate noisy command output
COMMAND_TIMEOUT_SECONDS = 120


class ToolError(Exception):
    """Raised when a tool can't complete; surfaced back to the LLM as an observation."""


def _resolve_in_workdir(workdir: Path, rel_path: str) -> Path:
    """Resolve rel_path against workdir and refuse anything that escapes it."""
    target = (workdir / rel_path).resolve()
    workdir_resolved = workdir.resolve()
    if target != workdir_resolved and workdir_resolved not in target.parents:
        raise ToolError(
            f"Refused: '{rel_path}' resolves outside the working directory. "
            "The agent may only touch files inside the project."
        )
    return target


# --------------------------------------------------------------------------- #
# Tool implementations
# --------------------------------------------------------------------------- #
def read_file(workdir: Path, path: str) -> str:
    target = _resolve_in_workdir(workdir, path)
    if not target.exists():
        raise ToolError(f"File not found: {path}")
    if target.is_dir():
        raise ToolError(f"'{path}' is a directory, not a file. Use list_dir instead.")
    raw = target.read_bytes()
    text = raw[:MAX_READ_BYTES].decode("utf-8", errors="replace")
    suffix = "" if len(raw) <= MAX_READ_BYTES else "\n... [truncated]"
    # Add line numbers so the model can reason about edits precisely.
    numbered = "\n".join(f"{i+1:>4}\t{line}" for i, line in enumerate(text.splitlines()))
    return numbered + suffix


def write_file(workdir: Path, path: str, content: str) -> str:
    target = _resolve_in_workdir(workdir, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    existed = target.exists()
    target.write_text(content, encoding="utf-8")
    verb = "Overwrote" if existed else "Created"
    return f"{verb} {path} ({len(content)} bytes)."


def list_dir(workdir: Path, path: str = ".") -> str:
    target = _resolve_in_workdir(workdir, path)
    if not target.exists():
        raise ToolError(f"Directory not found: {path}")
    if not target.is_dir():
        raise ToolError(f"'{path}' is a file, not a directory.")
    ignored = {"node_modules", ".git", "__pycache__", ".venv", "venv", "dist", ".next"}
    entries = []
    for child in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
        if child.name in ignored:
            entries.append(f"  {child.name}/  [skipped]")
            continue
        entries.append(f"  {child.name}/" if child.is_dir() else f"  {child.name}")
    if not entries:
        return f"{path} is empty."
    return f"Contents of {path}:\n" + "\n".join(entries)


def run_command(workdir: Path, command: str) -> str:
    lowered = command.lower()
    for frag in _DANGEROUS_COMMAND_FRAGMENTS:
        if frag in lowered:
            raise ToolError(f"Refused to run a command containing dangerous fragment: '{frag}'")
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise ToolError(f"Command timed out after {COMMAND_TIMEOUT_SECONDS}s: {command}")

    out = (proc.stdout or "") + (proc.stderr or "")
    if len(out) > MAX_COMMAND_OUTPUT:
        out = out[-MAX_COMMAND_OUTPUT:]
        out = "... [output truncated to last %d chars]\n%s" % (MAX_COMMAND_OUTPUT, out)
    return f"(exit code {proc.returncode})\n{out.strip() or '[no output]'}"


# --------------------------------------------------------------------------- #
# Registry + LLM-facing schemas
# --------------------------------------------------------------------------- #
# Tools that mutate the system require explicit user confirmation before running.
WRITE_TOOLS = {"write_file", "run_command"}

_HANDLERS: dict[str, Callable] = {
    "read_file": read_file,
    "write_file": write_file,
    "list_dir": list_dir,
    "run_command": run_command,
}

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read the contents of a text file in the project. Returns the file with line numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the file, relative to the project root."}
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List the files and subdirectories in a directory of the project.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Directory path relative to the project root. Defaults to '.' (the project root).",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create a new file or overwrite an existing one with the given content. "
                           "Always read a file first before overwriting it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to the file, relative to the project root."},
                    "content": {"type": "string", "description": "The full new content of the file."},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a shell command in the project's working directory and return its output. "
                           "Use for building, running tests, installing packages, git status, etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The shell command to execute."}
                },
                "required": ["command"],
            },
        },
    },
]


def dispatch_tool(name: str, args: dict, workdir: Path) -> str:
    handler = _HANDLERS.get(name)
    if handler is None:
        raise ToolError(f"Unknown tool: {name}")
    try:
        return handler(workdir, **args)
    except ToolError:
        raise
    except TypeError as e:
        raise ToolError(f"Bad arguments for tool '{name}': {e}")
    except Exception as e:
        raise ToolError(f"Tool '{name}' failed: {e}")
