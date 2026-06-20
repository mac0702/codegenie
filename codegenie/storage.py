import os
import shutil
import time
import uuid
import zipfile
from pathlib import Path

# ---- Configurable limits (env-overridable) ----
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", 25 * 1024 * 1024))       # 25 MB compressed
MAX_UNCOMPRESSED_BYTES = int(os.getenv("MAX_UNCOMPRESSED_BYTES", 200 * 1024 * 1024))  # 200 MB extracted
MAX_COMPRESSION_RATIO = int(os.getenv("MAX_COMPRESSION_RATIO", 100))         # zip-bomb heuristic
MAX_FILES = int(os.getenv("MAX_FILES", 5000))
SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_SECONDS", 30 * 60))         # 30 min

ALLOWED_LOG_EXT = {".log", ".txt"}
ALLOWED_IMG_EXT = {".png", ".jpg", ".jpeg"}

BASE_DIR = Path(os.getenv("CODEGENIE_DATA_DIR", "/tmp/codegenie_sessions"))
BASE_DIR.mkdir(parents=True, exist_ok=True)

# In-memory session registry. Swap for Redis/Postgres before real multi-instance deployment.
_SESSIONS: dict[str, dict] = {}


class UploadRejected(Exception):
    pass


def new_session() -> str:
    session_id = uuid.uuid4().hex
    session_dir = BASE_DIR / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    _SESSIONS[session_id] = {
        "dir": str(session_dir),
        "created_at": time.time(),
    }
    return session_id


def get_session_dir(session_id: str) -> Path:
    if session_id not in _SESSIONS:
        raise UploadRejected("Unknown or expired session.")
    info = _SESSIONS[session_id]
    if time.time() - info["created_at"] > SESSION_TTL_SECONDS:
        cleanup_session(session_id)
        raise UploadRejected("Session expired. Please upload again.")
    return Path(info["dir"])


def save_zip_safely(session_id: str, zip_bytes: bytes) -> Path:
    """
    Validates and extracts an uploaded ZIP with zip-bomb and size protections.
    Raises UploadRejected on any violation.
    """
    if len(zip_bytes) == 0:
        raise UploadRejected("Empty file — no project content found.")
    if len(zip_bytes) > MAX_UPLOAD_BYTES:
        raise UploadRejected(
            f"ZIP exceeds the {MAX_UPLOAD_BYTES // (1024*1024)}MB limit. "
            "Try removing node_modules/.git before zipping, or split the project."
        )

    session_dir = get_session_dir(session_id)
    raw_zip_path = session_dir / "upload.zip"
    raw_zip_path.write_bytes(zip_bytes)

    try:
        zf = zipfile.ZipFile(raw_zip_path)
    except zipfile.BadZipFile:
        raise UploadRejected("File is not a valid ZIP archive.")

    infolist = zf.infolist()
    if len(infolist) == 0:
        raise UploadRejected("ZIP is empty — no project files found.")
    if len(infolist) > MAX_FILES:
        raise UploadRejected(f"ZIP contains too many files (> {MAX_FILES}). Likely not a normal project.")

    total_uncompressed = sum(i.file_size for i in infolist)
    total_compressed = sum(max(i.compress_size, 1) for i in infolist)
    ratio = total_uncompressed / max(total_compressed, 1)

    if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
        raise UploadRejected("Extracted project would exceed the maximum allowed size. Rejected before extraction.")
    if ratio > MAX_COMPRESSION_RATIO:
        raise UploadRejected("ZIP failed safety check (abnormal compression ratio — possible zip bomb).")

    # Reject path traversal entries before extracting anything
    extract_dir = session_dir / "project"
    extract_dir.mkdir(exist_ok=True)
    for info in infolist:
        target = (extract_dir / info.filename).resolve()
        if not str(target).startswith(str(extract_dir.resolve())):
            raise UploadRejected("ZIP contains unsafe path entries (path traversal attempt). Rejected.")

    zf.extractall(extract_dir)
    zf.close()
    raw_zip_path.unlink(missing_ok=True)
    return extract_dir


def save_aux_file(session_id: str, filename: str, content: bytes, kind: str) -> Path:
    """kind: 'log' or 'screenshot'"""
    session_dir = get_session_dir(session_id)
    ext = Path(filename).suffix.lower()
    if kind == "log" and ext not in ALLOWED_LOG_EXT:
        raise UploadRejected(f"Unsupported log format '{ext}'. Supported: {sorted(ALLOWED_LOG_EXT)}")
    if kind == "screenshot" and ext not in ALLOWED_IMG_EXT:
        raise UploadRejected(f"Unsupported image format '{ext}'. Supported: {sorted(ALLOWED_IMG_EXT)}")
    if len(content) > 10 * 1024 * 1024:
        raise UploadRejected(f"{kind} file exceeds 10MB limit.")

    out_path = session_dir / f"{kind}{ext}"
    out_path.write_bytes(content)
    return out_path


def cleanup_session(session_id: str):
    info = _SESSIONS.pop(session_id, None)
    if info and os.path.isdir(info["dir"]):
        shutil.rmtree(info["dir"], ignore_errors=True)


def cleanup_expired_sessions():
    now = time.time()
    expired = [sid for sid, info in _SESSIONS.items() if now - info["created_at"] > SESSION_TTL_SECONDS]
    for sid in expired:
        cleanup_session(sid)
