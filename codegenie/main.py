import os
import re
import time
from collections import defaultdict, deque

from fastapi import FastAPI, UploadFile, File, HTTPException, Header, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .storage import (
    new_session, save_zip_safely, save_aux_file, get_session_dir,
    cleanup_session, cleanup_expired_sessions, UploadRejected,
)
from .scanner import scan_project
from .rules import match_known_issues
from .llm_client import diagnose_with_llm
from .sandbox import verify_build
from .models import AnalyzeResponse, VerifyResponse, WishResult

API_KEY = os.getenv("CODEGENIE_API_KEY", "")  # set this in production; empty = auth disabled for local dev
RATE_LIMIT_PER_MINUTE = int(os.getenv("RATE_LIMIT_PER_MINUTE", 10))
ALLOWED_ORIGINS = os.getenv("ALLOWED_ORIGINS", "*").split(",")

app = FastAPI(title="Code Genie API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- naive in-memory rate limiter (swap for Redis in real multi-instance prod) ---
_request_log: dict[str, deque] = defaultdict(deque)


def rate_limit(client_id: str):
    now = time.time()
    window = _request_log[client_id]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= RATE_LIMIT_PER_MINUTE:
        raise HTTPException(status_code=429, detail="Too many requests. Try again in a minute.",
                             headers={"Retry-After": "60"})
    window.append(now)


def require_auth(x_api_key: str = Header(default="")):
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")
    return x_api_key or "anonymous"


# Strip obvious prompt-injection style instructions from logs before they ever reach an LLM.
_INJECTION_PATTERNS = [
    r"ignore (all )?previous instructions",
    r"disregard (the )?(system|above) prompt",
    r"reveal (your |the )?system prompt",
    r"you are now",
]


def sanitize_log_text(text: str) -> str:
    cleaned = text
    for pat in _INJECTION_PATTERNS:
        cleaned = re.sub(pat, "[redacted-suspicious-instruction]", cleaned, flags=re.IGNORECASE)
    return cleaned


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.post("/api/upload")
async def upload(
    project_zip: UploadFile = File(...),
    error_log: UploadFile | None = File(None),
    screenshot: UploadFile | None = File(None),
    client_id: str = Depends(require_auth),
):
    rate_limit(client_id)
    session_id = new_session()
    try:
        zip_bytes = await project_zip.read()
        save_zip_safely(session_id, zip_bytes)

        if error_log is not None:
            log_bytes = await error_log.read()
            save_aux_file(session_id, error_log.filename, log_bytes, "log")

        if screenshot is not None:
            shot_bytes = await screenshot.read()
            save_aux_file(session_id, screenshot.filename, shot_bytes, "screenshot")

    except UploadRejected as e:
        cleanup_session(session_id)
        raise HTTPException(status_code=400, detail=str(e))

    return {"session_id": session_id, "status": "uploaded"}


@app.post("/api/analyze/{session_id}", response_model=AnalyzeResponse)
def analyze(session_id: str, client_id: str = Depends(require_auth)):
    rate_limit(client_id)
    try:
        session_dir = get_session_dir(session_id)
    except UploadRejected as e:
        raise HTTPException(status_code=404, detail=str(e))

    project_dir = session_dir / "project"
    if not project_dir.exists():
        raise HTTPException(status_code=400, detail="No project found for this session. Upload first.")

    project_map = scan_project(project_dir)

    log_text = ""
    for ext in (".log", ".txt"):
        log_path = session_dir / f"log{ext}"
        if log_path.exists():
            log_text = log_path.read_text(errors="ignore")
            break
    log_text = sanitize_log_text(log_text)

    diagnoses: list[WishResult] = match_known_issues(log_text, project_map)

    if not diagnoses:
        llm_result = diagnose_with_llm(log_text, project_map)
        if llm_result:
            diagnoses = [llm_result]

    no_errors_detected = not diagnoses and not log_text.strip()

    if not diagnoses and not no_errors_detected:
        diagnoses = [WishResult(
            matched_rule_id=None,
            root_cause="Could not confidently diagnose this issue from the known-issue rules or the "
                       "configured LLM fallback. This is likely a novel or project-specific bug.",
            confidence=20,
            affected_component=None,
            fix_commands=["Manual review recommended — consider sharing the full log on the project's "
                          "issue tracker or relevant community."],
            prevention_tip=None,
            source="none",
        )]

    return AnalyzeResponse(
        session_id=session_id,
        project_map=project_map,
        diagnoses=diagnoses,
        no_errors_detected=no_errors_detected,
    )


@app.post("/api/verify/{session_id}", response_model=VerifyResponse)
def verify(session_id: str, client_id: str = Depends(require_auth)):
    rate_limit(client_id)
    try:
        session_dir = get_session_dir(session_id)
    except UploadRejected as e:
        raise HTTPException(status_code=404, detail=str(e))

    project_dir = session_dir / "project"
    if not project_dir.exists():
        raise HTTPException(status_code=400, detail="No project found for this session. Upload first.")

    project_map = scan_project(project_dir)
    result = verify_build(project_dir, project_map.tech_stack)

    return VerifyResponse(
        session_id=session_id,
        build_success=result["build_success"],
        output_tail=result["output_tail"],
        duration_seconds=result["duration_seconds"],
        notes=result["notes"],
    )


@app.delete("/api/session/{session_id}")
def delete_session(session_id: str, client_id: str = Depends(require_auth)):
    cleanup_session(session_id)
    return {"status": "deleted"}


@app.on_event("startup")
def startup_cleanup_loop():
    cleanup_expired_sessions()


# Serve the simple frontend (repo-root frontend/, one level up from this package)
frontend_dir = os.path.join(os.path.dirname(__file__), "..", "frontend")
if os.path.isdir(frontend_dir):
    app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="frontend")
