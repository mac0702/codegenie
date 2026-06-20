"""
Code Genie — the "3 wishes" monetization gate.

A genie grants three free wishes. Each *successful feature build* (a turn in
which the agent actually wrote a file or ran a command you approved) consumes
one wish. After the third, Code Genie asks you to upgrade.

Design decisions (confirmed with the product owner):
- Scope: per OS login user (``getpass.getuser()``), persisted to
  ``~/.codegenie/wishes.json``. Survives restarts — a real gate — but is scoped
  to whoever is logged in, so no full account system is needed.
- A wish is consumed ONLY on a successful feature build (an approved,
  non-errored ``write_file`` / ``run_command``). Read-only Q&A turns are free.
- After 3 wishes: show an upgrade message + link and refuse further requests.
- ``CODEGENIE_PRO=1`` unlocks unlimited wishes (the paid tier, simulated).

This module is pure logic + a small JSON ledger, so it is fully unit-testable
without an LLM or network (see test_wishes.py).
"""

from __future__ import annotations

import getpass
import json
import os
from pathlib import Path
from typing import Iterable

# Number of free wishes a brand-new login user gets.
FREE_WISHES = 3

# Placeholder upgrade destination (no real payment system yet).
UPGRADE_URL = "https://codegenie.dev/pro"

# Mutating tools whose success means real work happened this turn.
_BUILD_TOOLS = {"write_file", "run_command"}

# Markers that indicate a tool result was NOT a successful build.
_FAILURE_MARKERS = ("ERROR:", "User declined")


def default_ledger_path() -> Path:
    """Where wish usage is stored for the current login user's machine."""
    return Path.home() / ".codegenie" / "wishes.json"


def current_user() -> str:
    """The OS login user; the key wishes are tracked against."""
    try:
        return getpass.getuser() or "default"
    except Exception:  # pragma: no cover - extremely rare
        return "default"


def is_pro() -> bool:
    """Whether the Pro tier (unlimited wishes) is unlocked via env."""
    return os.environ.get("CODEGENIE_PRO", "").strip().lower() in ("1", "true", "yes")


class WishLedger:
    """A tiny JSON-backed counter of wishes used, keyed by login user."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else default_ledger_path()

    # --- persistence -------------------------------------------------------- #
    def _load(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {}

    def _save(self, data: dict) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except OSError:
            # If we can't persist, fail open rather than crashing the agent.
            pass

    # --- queries ------------------------------------------------------------ #
    def used(self, user: str) -> int:
        data = self._load()
        try:
            return max(0, int(data.get(user, 0)))
        except (TypeError, ValueError):
            return 0

    def remaining(self, user: str) -> int:
        return max(0, FREE_WISHES - self.used(user))

    def can_grant(self, user: str) -> bool:
        """True if this user may make another wish (Pro is always allowed)."""
        if is_pro():
            return True
        return self.remaining(user) > 0

    # --- mutation ----------------------------------------------------------- #
    def consume(self, user: str) -> int:
        """Record one used wish; returns the new remaining count.

        Never decrements below zero of remaining (used never exceeds the free
        count for gating purposes, though Pro users may go past it harmlessly).
        """
        data = self._load()
        current = self.used(user)
        if current < FREE_WISHES:
            data[user] = current + 1
            self._save(data)
        return self.remaining(user)


def turn_did_build(events: Iterable) -> bool:
    """Decide whether a completed turn counts as a successful feature build.

    A build happened iff at least one ``tool_result`` for a mutating tool
    (write_file / run_command) succeeded — i.e. it was not an error and was not
    declined by the user. Read-only turns (read_file / list_dir / pure answers)
    return False, so they never consume a wish.
    """
    for ev in events:
        if getattr(ev, "kind", "") != "tool_result":
            continue
        if getattr(ev, "tool_name", "") not in _BUILD_TOOLS:
            continue
        text = getattr(ev, "text", "") or ""
        if any(marker in text for marker in _FAILURE_MARKERS):
            continue
        return True
    return False


# --- user-facing messaging -------------------------------------------------- #
def granted_message(remaining: int) -> str:
    """Shown after a wish is consumed."""
    if is_pro():
        return "✨ Wish granted! (Code Genie Pro — unlimited wishes)"
    if remaining <= 0:
        return "✨ Wish granted! That was your final free wish. " + _upgrade_tail()
    plural = "wish" if remaining == 1 else "wishes"
    return f"✨ Wish granted! You have {remaining} {plural} remaining."


def gate_message() -> str:
    """Shown when a user out of wishes tries to make another request."""
    return (
        "🧞 You've used all 3 free wishes. "
        "Upgrade to Code Genie Pro for unlimited wishes:\n"
        f"   {UPGRADE_URL}\n"
        "   (Already subscribed? Set CODEGENIE_PRO=1 to unlock.)"
    )


def status_message(user: str, ledger: WishLedger) -> str:
    """Shown for the hidden /wishes command."""
    if is_pro():
        return "🧞 Code Genie Pro — unlimited wishes (CODEGENIE_PRO=1)."
    used = ledger.used(user)
    remaining = ledger.remaining(user)
    bar = "🟢" * remaining + "⚪" * used
    line = f"🧞 Wishes for '{user}': {remaining}/{FREE_WISHES} remaining  {bar}"
    if remaining == 0:
        line += "\n" + _upgrade_tail()
    return line


def _upgrade_tail() -> str:
    return f"Upgrade for unlimited wishes: {UPGRADE_URL}"
