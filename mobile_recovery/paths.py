import hashlib
import posixpath
import re
from pathlib import PurePosixPath
from typing import Sequence

from .errors import SafetyError


STORAGE_UUID_PATTERN = re.compile(r"^[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}$")


def canonical_path(path: str) -> str:
    for prefix in ("/storage/emulated/0", "/storage/self/primary"):
        if path == prefix:
            return "/sdcard"
        if path.startswith(prefix + "/"):
            return "/sdcard/" + path[len(prefix) + 1 :]
    return path


def device_path(path: str) -> str:
    if path == "/sdcard":
        return "/storage/emulated/0"
    if path.startswith("/sdcard/"):
        return "/storage/emulated/0/" + path[len("/sdcard/") :]
    return path


def normalize_shared_path(path: str, roots: Sequence[str]) -> str:
    if not path.startswith("/") or "\x00" in path:
        raise SafetyError("Invalid remote path: {!r}".format(path))
    normalized = posixpath.normpath(canonical_path(path))
    for root in sorted(roots, key=len, reverse=True):
        normalized_root = posixpath.normpath(root)
        if normalized == normalized_root or normalized.startswith(normalized_root + "/"):
            return normalized
    raise SafetyError("Remote path is outside shared storage: {}".format(path))


def safe_component(value: str) -> str:
    cleaned = "".join("_" if ord(character) < 32 else character for character in value)
    if cleaned in ("", ".", ".."):
        cleaned = "_"
    if len(cleaned.encode("utf-8", "replace")) > 180:
        suffix = hashlib.sha256(cleaned.encode("utf-8", "replace")).hexdigest()[:12]
        cleaned = cleaned[:120] + "_" + suffix
    return cleaned


def relative_remote_path(path: str, roots: Sequence[str]) -> str:
    normalized = normalize_shared_path(path, roots)
    matches = [root for root in roots if normalized == root or normalized.startswith(root + "/")]
    root = max(matches, key=len)
    label = safe_component(root.strip("/").replace("/", "_"))
    relative = normalized[len(root) :].lstrip("/")
    components = [safe_component(part) for part in PurePosixPath(relative).parts]
    if not components:
        raise SafetyError("A shared-storage root cannot be captured as a file")
    return str(PurePosixPath(label, *components))


def stable_id(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()[:16]
