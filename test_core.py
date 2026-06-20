"""
Run with: python -m pytest test_core.py -v
(or: python test_core.py  — it also runs standalone)
These exercise the actual rule engine and scanner against real fixture data —
no LLM, no Docker, no network. This is the part that should never break.
"""
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from codegenie.scanner import scan_project
from codegenie.rules import match_known_issues


def make_fake_nextjs_project(tmp_path: Path, next_auth_version="5.0.0-beta.4", next_version="16.0.0"):
    proj = tmp_path / "project"
    proj.mkdir()
    pkg = {
        "name": "demo",
        "dependencies": {"next": next_version, "next-auth": next_auth_version, "react": "18.2.0"},
        "devDependencies": {},
    }
    (proj / "package.json").write_text(json.dumps(pkg))
    return proj


def test_scanner_detects_nextjs():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        proj = make_fake_nextjs_project(Path(td))
        pm = scan_project(proj)
        assert "node" in pm.tech_stack
        assert "nextjs" in pm.tech_stack
        assert pm.dependencies["next-auth"] == "5.0.0-beta.4"
        print("PASS: scanner detects Next.js + dependencies")


def test_rule_engine_matches_next_auth_issue():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        proj = make_fake_nextjs_project(Path(td))
        pm = scan_project(proj)
        log = "Error: Module not found: Can't resolve 'next-auth/react'\nat compile time"
        results = match_known_issues(log, pm)
        assert len(results) >= 1
        assert results[0].matched_rule_id == "KI001"
        assert results[0].confidence >= 90
        print(f"PASS: rule engine matched KI001 with {results[0].confidence}% confidence, $0 spent")


def test_rule_engine_lower_confidence_without_dependency_confirmation():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        # Versions that do NOT match the known-bad range
        proj = make_fake_nextjs_project(Path(td), next_auth_version="4.24.0", next_version="14.0.0")
        pm = scan_project(proj)
        log = "Error: Module not found: Can't resolve 'next-auth/react'"
        results = match_known_issues(log, pm)
        assert len(results) >= 1
        assert results[0].confidence < 90  # pattern hit but dependency precondition failed
        print(f"PASS: confidence correctly downgraded to {results[0].confidence}% when versions don't confirm")


def test_no_match_returns_empty():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        proj = make_fake_nextjs_project(Path(td), next_auth_version="4.24.0", next_version="14.0.0")
        pm = scan_project(proj)
        log = "Totally unrelated gibberish error xyz123"
        results = match_known_issues(log, pm)
        assert results == []
        print("PASS: no false positive on unrelated log text")


def test_env_var_rule_matches_any_stack():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        proj = Path(td) / "project"
        proj.mkdir()
        (proj / "requirements.txt").write_text("flask==3.0.0\n")
        pm = scan_project(proj)
        log = "ReferenceError: DATABASE_URL environment variable is undefined"
        results = match_known_issues(log, pm)
        assert any(r.matched_rule_id == "KI002" for r in results)
        print("PASS: env-var rule matches regardless of stack")


if __name__ == "__main__":
    test_scanner_detects_nextjs()
    test_rule_engine_matches_next_auth_issue()
    test_rule_engine_lower_confidence_without_dependency_confirmation()
    test_no_match_returns_empty()
    test_env_var_rule_matches_any_stack()
    print("\nAll core tests passed.")
