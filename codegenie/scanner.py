import json
from pathlib import Path
from .models import ProjectMap

MAX_SCAN_DEPTH = 15  # protects against pathological deeply-nested trees


def _safe_read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(errors="ignore"))
    except Exception:
        return {}


def _find_files(root: Path, names: set[str], max_depth: int = MAX_SCAN_DEPTH) -> list[Path]:
    found = []
    root_depth = len(root.parts)
    for p in root.rglob("*"):
        if p.is_dir():
            continue
        depth = len(p.parts) - root_depth
        if depth > max_depth:
            continue
        # Skip noisy/irrelevant directories early
        parts = set(p.parts)
        if "node_modules" in parts or ".git" in parts or "__pycache__" in parts:
            continue
        if p.name in names:
            found.append(p)
    return found


def scan_project(project_dir: Path) -> ProjectMap:
    warnings = []
    tech_stack = []

    package_jsons = _find_files(project_dir, {"package.json"})
    requirements_txts = _find_files(project_dir, {"requirements.txt"})
    dockerfiles = _find_files(project_dir, {"Dockerfile"})
    workflow_dirs = list(project_dir.rglob(".github/workflows/*"))
    readmes = _find_files(project_dir, {"README.md", "readme.md", "README.txt"})

    dependencies, dev_dependencies = {}, {}
    has_package_json = len(package_jsons) > 0
    has_requirements_txt = len(requirements_txts) > 0
    has_dockerfile = len(dockerfiles) > 0
    has_ci_workflow = len(workflow_dirs) > 0

    # Monorepo detection: more than one package.json away from the root
    if len(package_jsons) > 1:
        warnings.append(f"Monorepo structure detected: {len(package_jsons)} package.json files found.")

    if has_package_json:
        tech_stack.append("node")
        # Prefer the root-most package.json for top-level dependency summary
        primary = min(package_jsons, key=lambda p: len(p.parts))
        pkg = _safe_read_json(primary)
        dependencies.update(pkg.get("dependencies", {}))
        dev_dependencies.update(pkg.get("devDependencies", {}))
        if "next" in dependencies or "next" in dev_dependencies:
            tech_stack.append("nextjs")

    if has_requirements_txt:
        tech_stack.append("python")
        primary = min(requirements_txts, key=lambda p: len(p.parts))
        try:
            lines = primary.read_text(errors="ignore").splitlines()
            for line in lines:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                dependencies[line] = "requirements.txt"
        except Exception:
            warnings.append("Could not parse requirements.txt.")

    if has_dockerfile:
        tech_stack.append("docker")

    readme_excerpt = None
    if readmes:
        try:
            readme_excerpt = readmes[0].read_text(errors="ignore")[:1000]
        except Exception:
            pass

    if not tech_stack:
        warnings.append(
            "No package.json, requirements.txt, or Dockerfile found. "
            "Producing a partial project map — diagnosis confidence will be lower."
        )

    return ProjectMap(
        tech_stack=tech_stack or ["unknown"],
        has_package_json=has_package_json,
        has_requirements_txt=has_requirements_txt,
        has_dockerfile=has_dockerfile,
        has_ci_workflow=has_ci_workflow,
        dependencies=dependencies,
        dev_dependencies=dev_dependencies,
        readme_excerpt=readme_excerpt,
        warnings=warnings,
    )
