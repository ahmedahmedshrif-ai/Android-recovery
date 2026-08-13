from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set


@dataclass(frozen=True)
class CommandResult:
    argv: List[str]
    returncode: int
    stdout: bytes
    stderr: bytes

    def text(self) -> str:
        return self.stdout.decode("utf-8", "replace")

    def error_text(self) -> str:
        return self.stderr.decode("utf-8", "replace")


@dataclass(frozen=True)
class ImageSpan:
    format: str
    extension: str
    offset: int
    end: int
    width: Optional[int]
    height: Optional[int]
    validation: str


@dataclass(frozen=True)
class CacheImageRecord:
    blob_offset: int
    blob_key: int
    payload_length: int
    reference_text: str
    media_id: str
    original_path: str
    timestamp: Optional[int]
    variant: Optional[int]
    image: ImageSpan


@dataclass
class MediaIndex:
    rows: List[Dict[str, str]]
    by_id: Dict[str, Dict[str, str]]
    paths: Set[str]
    raw: str


@dataclass(frozen=True)
class CaseLayout:
    root: Path
    logs: Path
    metadata: Path
    trash_files: Path
    trash_artifacts: Path
    trash_metadata: Path
    recovery_previews: Path
    recovery_cache: Path
    recovery_metadata: Path


@dataclass(frozen=True)
class CapturedFile:
    remote_path: str
    local_path: str
    size: int
    sha256: str


JsonObject = Dict[str, Any]
