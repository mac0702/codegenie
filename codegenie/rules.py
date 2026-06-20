import json
import re
from pathlib import Path
from typing import Optional

from .models import ProjectMap, WishResult

try:
    from packaging.specifiers import SpecifierSet
    from packaging.version import Version, InvalidVersion
    HAS_PACKAGING = True
except ImportError:
    HAS_PACKAGING = False


def _resolve_rules_path() -> Path:
    """Locate known_issues.json.

    Prefers a copy bundled inside the installed package (codegenie/data/),
    falling back to the repo-root data/ directory used during development.
    """
    packaged = Path(__file__).resolve().parent / "data" / "known_issues.json"
    if packaged.exists():
        return packaged
    return Path(__file__).resolve().parent.parent / "data" / "known_issues.json"


RULES_PATH = _resolve_rules_path()


def load_rules() -> list[dict]:
    return json.loads(RULES_PATH.read_text())


def _clean_version(raw: str) -> Optional[str]:
    """Strip leading range operators (^, ~, >=, etc.) but KEEP prerelease suffixes
    like '-beta.4', since several known issues are specifically about beta versions."""
    if not raw:
        return None
    match = re.search(r"\d+(\.\d+){0,2}([-.]?[A-Za-z0-9]+)*", raw.lstrip("^~>=< "))
    return match.group(0) if match else None


def _version_in_range(version_str: str, range_str: str) -> bool:
    if not HAS_PACKAGING:
        return False
    cleaned = _clean_version(version_str)
    if not cleaned:
        return False
    try:
        return Version(cleaned) in SpecifierSet(range_str, prereleases=True)
    except (InvalidVersion, Exception):
        return False


def _dependency_check_matches(rule: dict, project_map: ProjectMap) -> bool:
    check = rule.get("dependency_check")
    if not check:
        return True  # no dependency precondition — log pattern match alone is enough

    all_deps = {**project_map.dependencies, **project_map.dev_dependencies}
    pkg = check["package"]
    if pkg not in all_deps:
        return False
    if not _version_in_range(all_deps[pkg], check["version_range"]):
        return False

    if "with" in check:
        other_pkg = check["with"]
        if other_pkg not in all_deps:
            return False
        if not _version_in_range(all_deps[other_pkg], check["with_range"]):
            return False
    return True


def match_known_issues(log_text: str, project_map: ProjectMap) -> list[WishResult]:
    """
    Pure rule-based matching. Zero cost, zero external calls.
    Returns ALL matching issues (a project can have more than one root cause).
    """
    rules = load_rules()
    results = []
    log_text = log_text or ""

    for rule in rules:
        if rule["tech"] != "any" and rule["tech"] not in project_map.tech_stack:
            continue

        pattern_hit = any(re.search(p, log_text, re.IGNORECASE) for p in rule["log_patterns"])
        if not pattern_hit:
            continue

        if not _dependency_check_matches(rule, project_map):
            # Pattern matched but dependency precondition didn't confirm it —
            # lower confidence rather than discard, since the log signal is still real.
            confidence = max(rule["confidence"] - 25, 40)
        else:
            confidence = rule["confidence"]

        results.append(WishResult(
            matched_rule_id=rule["id"],
            root_cause=rule["root_cause"],
            confidence=confidence,
            affected_component=rule["name"],
            fix_commands=rule["fix_commands"],
            prevention_tip=rule["prevention_tip"],
            source="rule_engine",
        ))

    return results
