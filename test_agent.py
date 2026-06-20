"""
Offline tests for the terminal agent's tools and wiring — no LLM key, no network.
Run with:  python test_agent.py
Verifies the sandboxed file tools, the dispatcher, and that the agent/REPL
modules import cleanly and report a not-ready state when no provider is configured.
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from codegenie.tools import (  # noqa: E402
    read_file, write_file, list_dir, run_command,
    dispatch_tool, ToolError, TOOL_SCHEMAS, WRITE_TOOLS,
)


def test_write_then_read():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        msg = write_file(d, "hello.txt", "hi there")
        assert "Created" in msg
        out = read_file(d, "hello.txt")
        assert "hi there" in out
        assert out.startswith("   1\t")  # line-numbered
        print("PASS: write_file + read_file (line-numbered)")


def test_list_dir_skips_noise():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "src").mkdir()
        (d / "node_modules").mkdir()
        (d / "a.py").write_text("x = 1")
        listing = list_dir(d, ".")
        assert "src/" in listing
        assert "a.py" in listing
        assert "[skipped]" in listing  # node_modules skipped
        print("PASS: list_dir lists entries and skips node_modules")


def test_sandbox_blocks_traversal():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        for bad in ("../escape.txt", "../../etc/passwd"):
            try:
                write_file(d, bad, "nope")
                raise AssertionError(f"sandbox failed to block: {bad}")
            except ToolError:
                pass
        print("PASS: sandbox blocks path traversal on write")


def test_run_command_and_dangerous_block():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        out = run_command(d, "echo agent-test")
        assert "agent-test" in out
        assert "exit code 0" in out
        try:
            run_command(d, "rm -rf /")
            raise AssertionError("dangerous command was not blocked")
        except ToolError:
            pass
        print("PASS: run_command works and blocks obviously dangerous commands")


def test_dispatch_and_schemas():
    names = {t["function"]["name"] for t in TOOL_SCHEMAS}
    assert names == {"read_file", "list_dir", "write_file", "run_command"}
    assert WRITE_TOOLS == {"write_file", "run_command"}
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        out = dispatch_tool("list_dir", {"path": "."}, d)
        assert "empty" in out or "Contents" in out
    try:
        dispatch_tool("nonexistent", {}, Path("."))
        raise AssertionError("unknown tool should raise")
    except ToolError:
        pass
    print("PASS: dispatch_tool + TOOL_SCHEMAS wiring")


def test_modules_import_and_provider_not_ready():
    os.environ["LLM_PROVIDER"] = "none"
    os.environ.pop("LLM_API_KEY", None)
    # Import here so the env vars above take effect at module load.
    import importlib
    from codegenie import llm_client
    importlib.reload(llm_client)
    ok, msg = llm_client.agent_provider_ready()
    assert ok is False and "none" in msg.lower()
    from codegenie import cli_agent  # noqa: F401
    from codegenie import cli        # noqa: F401  (REPL entrypoint imports cleanly)
    print("PASS: agent/REPL modules import; 'none' provider correctly not-ready")


def test_malformed_tool_args_reported():
    """The agent must tell the model when its tool-call JSON is invalid, not
    silently run the tool with empty args."""
    from pathlib import Path as _P
    from codegenie.cli_agent import Agent
    agent = Agent(_P("."))
    ok_args, err = agent._parse_args('{"path": "a.txt"}')
    assert ok_args == {"path": "a.txt"} and err is None
    none_args, err = agent._parse_args("")
    assert none_args == {} and err is None
    bad_args, err = agent._parse_args('{"path": ')
    assert bad_args is None and err and "valid JSON" in err
    nonobj_args, err = agent._parse_args("[1, 2, 3]")
    assert nonobj_args is None and "object" in err
    print("PASS: malformed tool arguments are detected and reported, not swallowed")


def test_friendly_errors_never_leak_key():
    """HTTP error messages must be human-readable and contain no secret."""
    import importlib
    from codegenie import llm_client
    importlib.reload(llm_client)
    for status in (401, 429, 400, 500):
        msg = llm_client._friendly_http_error(status, "some provider body")
        assert isinstance(msg, str) and msg
        assert "Authorization" not in msg and "Bearer" not in msg
    assert llm_client._backoff_seconds(0) == 1.0
    assert llm_client._backoff_seconds(10) == 30.0  # capped
    assert llm_client._parse_retry_after("2") == 2.0
    assert llm_client._parse_retry_after(None) is None
    assert llm_client._parse_retry_after("not-a-number") is None
    print("PASS: friendly HTTP errors + backoff/Retry-After parsing, no key leakage")


if __name__ == "__main__":
    test_write_then_read()
    test_list_dir_skips_noise()
    test_sandbox_blocks_traversal()
    test_run_command_and_dangerous_block()
    test_dispatch_and_schemas()
    test_modules_import_and_provider_not_ready()
    test_malformed_tool_args_reported()
    test_friendly_errors_never_leak_key()
    print("\nAll agent tests passed.")
