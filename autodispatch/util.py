"""Small shared helpers: ids, hashing, atomic files, redaction."""
from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path


class AutoDispatchError(Exception):
    """Error with a stable machine-readable code, reported as JSON by the CLI."""

    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def to_dict(self) -> dict:
        out = {"ok": False, "error": self.code, "message": self.message}
        if self.details:
            out["details"] = self.details
        return out


def now() -> float:
    return time.time()


def iso(ts: float | None = None) -> str:
    ts = time.time() if ts is None else ts
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def new_uuid() -> str:
    return str(uuid.uuid4())


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def git_blob_sha1(data: bytes) -> str:
    """Same id `git hash-object` computes for a file's content."""
    h = hashlib.sha1()
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def dumps(obj, indent=None) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=indent, default=str)


@contextmanager
def _staged_bytes(path: Path, data: bytes):
    """Finish and flush a sibling file before publishing its name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        try:
            fh = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        yield tmp
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass  # already renamed, or cleanup must not mask the original error


def atomic_write_bytes(path, data: bytes, *, before_replace: Callable[[], None] | None = None) -> None:
    path = Path(path)
    with _staged_bytes(path, data) as tmp:
        for attempt in range(50):
            try:
                if before_replace is not None:
                    before_replace()
                os.replace(tmp, path)
                return
            except PermissionError:  # a Windows editor may still hold the file
                if attempt == 49:
                    raise
                time.sleep(0.05)


def atomic_write_text(path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_create_new_bytes(path, data: bytes) -> None:
    """Publish only complete files. Neither operation can replace an existing destination."""
    path = Path(path)
    with _staged_bytes(path, data) as tmp:
        if os.name == "nt":
            os.rename(tmp, path)  # Windows rename refuses an existing destination
        else:
            os.link(tmp, path)  # POSIX rename would overwrite the destination


def atomic_create_new_text(path, text: str) -> None:
    atomic_create_new_bytes(path, text.encode("utf-8"))


def atomic_write_json(path, obj) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2, default=str) + "\n")


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def decode_text(raw: bytes) -> str:
    if raw.startswith(codecs.BOM_UTF8):
        return raw[len(codecs.BOM_UTF8):].decode("utf-8")
    if raw.startswith(codecs.BOM_UTF16_LE) or raw.startswith(codecs.BOM_UTF16_BE):
        return raw.decode("utf-16")  # Windows PowerShell 5 redirection
    return raw.decode("utf-8")


def read_text_file(path, max_bytes: int = 4 * 1024 * 1024) -> str:
    with Path(path).open("rb") as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise AutoDispatchError("INPUT_TOO_LARGE", f"{path} exceeds {max_bytes} bytes")
    return decode_text(raw)


def clip(text, limit: int):
    if not isinstance(text, str) or len(text) <= limit:
        return text
    return text[:limit] + f"... [+{len(text) - limit} chars]"


# Keys whose values must never reach logs or the database.  Token *counts*
# ("input_tokens") are deliberately not matched: only a bare "token" suffix is.
_SENSITIVE_KEY = re.compile(
    r"(^|[_-])(access|refresh|id|auth|bearer|session|api)?[_-]?token$"
    r"|secret|password|passwd|authorization|api[_-]?key|apikey|credential|cookie"
    r"|(^|[_-])e?mail$|^signature$|oauth|private[_-]?key",
    re.IGNORECASE,
)

REDACTED = "[REDACTED]"
# Keys that look sensitive by name but only carry a source label (e.g. "none").
_SAFE_KEYS = {"apikeysource"}


def is_sensitive_key(key: str) -> bool:
    if key.lower() in _SAFE_KEYS:
        return False
    return bool(_SENSITIVE_KEY.search(key))


def redact(obj, depth: int = 0):
    """Return a copy with sensitive values replaced; drops oversized thinking signatures."""
    if depth > 40:
        return "[DEPTH]"
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(k, str) and is_sensitive_key(k):
                out[k] = REDACTED
            else:
                out[k] = redact(v, depth + 1)
        return out
    if isinstance(obj, list):
        return [redact(v, depth + 1) for v in obj]
    return obj


_ENV_SECRET_VALUE = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|AIza[0-9A-Za-z_-]{20,}|ya29\.[0-9A-Za-z_-]+)")


def scrub_text(text: str) -> str:
    """Best-effort removal of credential-looking substrings from free text (stderr)."""
    if not isinstance(text, str):
        return text
    return _ENV_SECRET_VALUE.sub(REDACTED, text)


def ensure_dir(path) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p
