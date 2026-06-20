"""
Code Genie — terminal coding agent.

Run an interactive chat in your terminal that can read, edit, and run your
project. Like Codebuff, but $0-by-default on free-tier LLM providers.

Usage (after `pip install codegenie-agent`):
    cd your-project
    codegenie                 # agent works in the current dir
    codegenie --dir /path     # or point it elsewhere

Or run from source:
    python -m codegenie.cli

Configure the LLM provider via environment variables (or a .env file):
    LLM_PROVIDER=groq          # or openrouter
    LLM_API_KEY=...
    LLM_MODEL=llama-3.1-8b-instant   # optional override
"""

import argparse
import sys
from pathlib import Path

# Load a .env file from the current working directory BEFORE the llm_client
# module reads its environment variables. Optional dependency: if python-dotenv
# isn't installed we silently fall back to real env vars.
try:
    from dotenv import load_dotenv
    load_dotenv()  # current working directory
except ImportError:
    pass

from .cli_agent import Agent, AgentEvent
from .llm_client import agent_provider_ready
from . import wishes
from .wishes import WishLedger

# Optional pretty output. Degrade gracefully to plain print() if rich is absent.
try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.markdown import Markdown
    _console = Console()
    HAS_RICH = True
except ImportError:  # pragma: no cover
    _console = None
    HAS_RICH = False


def _print(text: str = "", style: str = ""):
    if HAS_RICH and style:
        _console.print(text, style=style)
    elif HAS_RICH:
        _console.print(text)
    else:
        print(text)


def _print_banner(workdir: Path):
    title = "🧞  CODE GENIE — terminal coding agent"
    sub = f"Working in: {workdir}\nType your request, or /help, /reset, /exit."
    if HAS_RICH:
        _console.print(Panel.fit(f"[bold]{title}[/bold]\n{sub}", border_style="cyan"))
    else:
        print("=" * 60)
        print(title)
        print(sub)
        print("=" * 60)


def _confirm(tool_name: str, args: dict) -> bool:
    """Ask the user before any mutating action."""
    if tool_name == "write_file":
        desc = f"write to file: {args.get('path', '?')}"
    elif tool_name == "run_command":
        desc = f"run command: {args.get('command', '?')}"
    else:
        desc = f"{tool_name} {args}"
    _print(f"\n⚠️  The agent wants to {desc}", style="yellow")
    answer = input("   Allow? [y/N] ").strip().lower()
    return answer in ("y", "yes")


def _render_event(ev: AgentEvent):
    if ev.kind == "assistant_text":
        if HAS_RICH:
            _console.print(Markdown(ev.text))
        else:
            print(ev.text)
    elif ev.kind == "tool_call":
        if ev.tool_name == "run_command":
            detail = ev.tool_args.get("command", "")
        elif ev.tool_name in ("read_file", "write_file", "list_dir"):
            detail = ev.tool_args.get("path", "")
        else:
            detail = str(ev.tool_args)
        _print(f"  → {ev.tool_name}: {detail}", style="dim cyan")
    elif ev.kind == "tool_result":
        # Read tool results can be long; show a trimmed preview.
        preview = ev.text if len(ev.text) <= 800 else ev.text[:800] + "\n  … [trimmed]"
        _print(f"  {preview}", style="dim")
    elif ev.kind == "error":
        _print(f"\n✗ {ev.text}", style="bold red")


HELP_TEXT = """\
Commands:
  /help    show this help
  /wishes  show how many free wishes you have left
  /reset   clear the conversation history (fresh start)
  /exit    quit (also: /quit, Ctrl-D)

Anything else is sent to the agent as a request. The agent will ask before
writing files or running shell commands. Each successful feature build uses
one wish."""


def main():
    parser = argparse.ArgumentParser(description="Code Genie terminal coding agent")
    parser.add_argument("--dir", default=".", help="Project directory to work in (default: current dir)")
    args = parser.parse_args()

    workdir = Path(args.dir).resolve()
    if not workdir.is_dir():
        _print(f"✗ Not a directory: {workdir}", style="bold red")
        sys.exit(1)

    ok, msg = agent_provider_ready()
    _print_banner(workdir)
    _print(msg, style=("green" if ok else "bold red"))
    if not ok:
        _print("Fix your LLM config and re-run. See README.md (CLI agent section).", style="yellow")
        sys.exit(1)

    agent = Agent(workdir, confirm=_confirm)
    ledger = WishLedger()
    user = wishes.current_user()
    _print(wishes.status_message(user, ledger), style="magenta")

    while True:
        try:
            user_input = input("\n\033[1mcodegenie>\033[0m " if not HAS_RICH else "\ncodegenie> ").strip()
        except (EOFError, KeyboardInterrupt):
            _print("\nGoodbye! 🧞", style="cyan")
            break

        if not user_input:
            continue
        if user_input in ("/exit", "/quit"):
            _print("Goodbye! 🧞", style="cyan")
            break
        if user_input == "/help":
            _print(HELP_TEXT)
            continue
        if user_input == "/wishes":
            _print(wishes.status_message(user, ledger), style="magenta")
            continue
        if user_input == "/reset":
            agent = Agent(workdir, confirm=_confirm)
            _print("Conversation reset.", style="cyan")
            continue

        # Monetization gate: out of wishes (and not Pro) -> refuse the request.
        if not ledger.can_grant(user):
            _print(wishes.gate_message(), style="bold magenta")
            continue

        turn_events: list[AgentEvent] = []
        try:
            for event in agent.run_turn(user_input):
                _render_event(event)
                turn_events.append(event)
        except KeyboardInterrupt:
            _print("\n(interrupted — back to prompt)", style="yellow")
            continue

        # Only a successful feature build consumes a wish.
        if wishes.turn_did_build(turn_events) and not wishes.is_pro():
            remaining = ledger.consume(user)
            _print(wishes.granted_message(remaining), style="magenta")


if __name__ == "__main__":
    main()
