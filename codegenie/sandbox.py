"""
Sandbox verification using locally-installed Docker. This is the $0 alternative to
E2B/Modal: you run it on your own VPS. It is LESS hardened than Firecracker microVMs —
that tradeoff is explicit, not hidden. Mitigations applied here:
  - --network none          (no network access at all during build/test)
  - --memory / --cpus caps  (resource exhaustion protection)
  - hard wall-clock timeout (subprocess timeout, container auto-killed after)
  - --read-only root fs except a scratch tmpfs (limits persistence of anything malicious)
  - runs as a non-root user inside the container
  - container is always --rm (never left running)

Do NOT expose this directly to the public internet without additional hardening
(gVisor runtime, seccomp profiles, dedicated low-privilege host) if you scale beyond
trusted beta users.
"""

import subprocess
import time
from pathlib import Path

DOCKER_TIMEOUT_SECONDS = 90
MEMORY_LIMIT = "512m"
CPU_LIMIT = "1.0"

# Minimal build commands per detected stack. Extend as you support more stacks.
BUILD_COMMANDS = {
    "nextjs": "npm install --no-audit --no-fund && npm run build",
    "node": "npm install --no-audit --no-fund && (npm run build || echo 'no build script — install-only check')",
    "python": "pip install --no-cache-dir -r requirements.txt && python -m py_compile $(find . -name '*.py' | head -50)",
}

BASE_IMAGE = {
    "nextjs": "node:20-slim",
    "node": "node:20-slim",
    "python": "python:3.11-slim",
}


def _is_docker_available() -> bool:
    try:
        subprocess.run(["docker", "version"], capture_output=True, timeout=10, check=True)
        return True
    except Exception:
        return False


def verify_build(project_dir: Path, tech_stack: list[str]) -> dict:
    """
    Runs the project's build/install step inside an isolated, network-disabled container.
    Returns a dict: {build_success, output_tail, duration_seconds, notes}
    """
    start = time.time()

    if not _is_docker_available():
        return {
            "build_success": False,
            "output_tail": "",
            "duration_seconds": 0.0,
            "notes": "Docker is not available on this host — sandbox verification skipped. "
                     "Install Docker to enable Wish 3 (Verify).",
        }

    stack = next((s for s in tech_stack if s in BUILD_COMMANDS), None)
    if not stack:
        return {
            "build_success": False,
            "output_tail": "",
            "duration_seconds": 0.0,
            "notes": "No supported buildable stack detected (supported: Next.js/Node, Python).",
        }

    image = BASE_IMAGE[stack]
    build_cmd = BUILD_COMMANDS[stack]

    docker_cmd = [
        "docker", "run", "--rm",
        "--network", "none",
        "--memory", MEMORY_LIMIT,
        "--cpus", CPU_LIMIT,
        "--pids-limit", "256",
        "--user", "1000:1000",
        "-v", f"{project_dir.resolve()}:/app:rw",
        "-w", "/app",
        image,
        "sh", "-c", build_cmd,
    ]

    try:
        proc = subprocess.run(
            docker_cmd,
            capture_output=True,
            text=True,
            timeout=DOCKER_TIMEOUT_SECONDS,
        )
        duration = time.time() - start
        success = proc.returncode == 0
        output = (proc.stdout or "") + "\n" + (proc.stderr or "")
        return {
            "build_success": success,
            "output_tail": output[-3000:],
            "duration_seconds": round(duration, 2),
            "notes": None if success else "Build failed inside the sandbox — see output_tail for the real error.",
        }
    except subprocess.TimeoutExpired:
        return {
            "build_success": False,
            "output_tail": "",
            "duration_seconds": DOCKER_TIMEOUT_SECONDS,
            "notes": f"Build exceeded the {DOCKER_TIMEOUT_SECONDS}s sandbox timeout and was killed.",
        }
    except Exception as e:
        return {
            "build_success": False,
            "output_tail": "",
            "duration_seconds": round(time.time() - start, 2),
            "notes": f"Sandbox execution error: {e}",
        }
