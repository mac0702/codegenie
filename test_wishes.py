"""
TDD tests for the "3 wishes" monetization gate (codegenie/wishes.py).

Written red-green-refactor style: these define the contract BEFORE the
implementation exists. Run with:  python test_wishes.py
No LLM, no network — pure logic + a temp-dir-backed ledger.
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from codegenie import wishes  # noqa: E402
from codegenie.wishes import WishLedger, FREE_WISHES  # noqa: E402


def _fresh_ledger(tmp: str) -> WishLedger:
    return WishLedger(path=Path(tmp) / "wishes.json")


def test_fresh_user_has_three_wishes():
    with tempfile.TemporaryDirectory() as td:
        ledger = _fresh_ledger(td)
        assert FREE_WISHES == 3
        assert ledger.used("alice") == 0
        assert ledger.remaining("alice") == 3
        assert ledger.can_grant("alice") is True
        print("PASS: a brand-new user starts with 3 wishes")


def test_consume_decrements_and_gates_at_three():
    with tempfile.TemporaryDirectory() as td:
        ledger = _fresh_ledger(td)
        assert ledger.consume("bob") == 2
        assert ledger.consume("bob") == 1
        assert ledger.consume("bob") == 0
        assert ledger.remaining("bob") == 0
        assert ledger.can_grant("bob") is False
        # Consuming past zero never goes negative.
        assert ledger.consume("bob") == 0
        print("PASS: wishes decrement 3->2->1->0 and the gate closes at 0")


def test_persistence_across_instances():
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "wishes.json"
        WishLedger(path=path).consume("carol")
        WishLedger(path=path).consume("carol")
        reloaded = WishLedger(path=path)
        assert reloaded.used("carol") == 2
        assert reloaded.remaining("carol") == 1
        print("PASS: wish usage persists to disk across ledger instances")


def test_per_user_isolation():
    with tempfile.TemporaryDirectory() as td:
        ledger = _fresh_ledger(td)
        ledger.consume("dave")
        ledger.consume("dave")
        assert ledger.used("dave") == 2
        assert ledger.used("erin") == 0  # different login user untouched
        print("PASS: wishes are tracked per login user, isolated from each other")


def test_pro_unlocks_unlimited(monkeypatch_env=os.environ):
    with tempfile.TemporaryDirectory() as td:
        ledger = _fresh_ledger(td)
        os.environ["CODEGENIE_PRO"] = "1"
        try:
            assert wishes.is_pro() is True
            # Even after exhausting the free count, Pro can still build.
            for _ in range(5):
                ledger.consume("frank")
            assert ledger.can_grant("frank") is True
        finally:
            os.environ.pop("CODEGENIE_PRO", None)
        assert wishes.is_pro() is False
        print("PASS: CODEGENIE_PRO=1 unlocks unlimited wishes; unset returns to gated")


# --- turn_did_build: only successful feature builds consume a wish ---------- #
class _Ev:
    """Minimal stand-in for cli_agent.AgentEvent (duck-typed)."""
    def __init__(self, kind, tool_name="", text=""):
        self.kind = kind
        self.tool_name = tool_name
        self.text = text


def test_turn_did_build_true_on_successful_write():
    events = [
        _Ev("tool_call", "write_file"),
        _Ev("tool_result", "write_file", "Created app.py (12 bytes)."),
        _Ev("assistant_text", text="Done."),
    ]
    assert wishes.turn_did_build(events) is True
    print("PASS: a successful write_file counts as a feature build")


def test_turn_did_build_true_on_successful_command():
    events = [
        _Ev("tool_result", "run_command", "(exit code 0)\nok"),
    ]
    assert wishes.turn_did_build(events) is True
    print("PASS: a successful run_command counts as a feature build")


def test_turn_did_build_false_on_readonly():
    events = [
        _Ev("tool_result", "read_file", "   1\tprint('hi')"),
        _Ev("tool_result", "list_dir", "Contents of ."),
        _Ev("assistant_text", text="Here's what it does..."),
    ]
    assert wishes.turn_did_build(events) is False
    print("PASS: read-only / Q&A turns do NOT consume a wish")


def test_turn_did_build_false_on_declined():
    events = [
        _Ev("tool_call", "write_file"),
        _Ev("tool_result", "write_file", "User declined to run this action."),
    ]
    assert wishes.turn_did_build(events) is False
    print("PASS: a declined write does NOT consume a wish")


def test_turn_did_build_false_on_error():
    events = [
        _Ev("tool_result", "write_file", "ERROR: File not found: nope.py"),
    ]
    assert wishes.turn_did_build(events) is False
    print("PASS: an errored mutating tool does NOT consume a wish")


def test_upgrade_and_gate_messages_mention_url():
    assert wishes.UPGRADE_URL in wishes.gate_message()
    assert "wish" in wishes.gate_message().lower()
    print("PASS: the gate message advertises the upgrade URL")


if __name__ == "__main__":
    test_fresh_user_has_three_wishes()
    test_consume_decrements_and_gates_at_three()
    test_persistence_across_instances()
    test_per_user_isolation()
    test_pro_unlocks_unlimited()
    test_turn_did_build_true_on_successful_write()
    test_turn_did_build_true_on_successful_command()
    test_turn_did_build_false_on_readonly()
    test_turn_did_build_false_on_declined()
    test_turn_did_build_false_on_error()
    test_upgrade_and_gate_messages_mention_url()
    print("\nAll wish tests passed.")
