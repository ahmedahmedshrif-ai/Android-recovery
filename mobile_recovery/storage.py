import csv
import datetime as datetime_module
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Sequence, Tuple

from .errors import RecoveryError
from .models import CaseLayout
from .paths import relative_remote_path


def utc_now() -> str:
    return datetime_module.datetime.now(datetime_module.timezone.utc).replace(microsecond=0).isoformat()


def create_case(
    output_directory: Path,
    case_prefix: str = "cases-",
    case_width: int = 2,
    case_name: Optional[str] = None,
) -> CaseLayout:
    try:
        output_directory.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise RecoveryError("Cannot create output directory: {}".format(error)) from error
    pattern = re.compile(r"^{}(\d+)$".format(re.escape(case_prefix)))
    numbers = []
    for entry in output_directory.iterdir():
        match = pattern.fullmatch(entry.name)
        if entry.is_dir() and match:
            numbers.append(int(match.group(1)))
    if case_name is None:
        number = max(numbers, default=0) + 1
        root = output_directory / (case_prefix + str(number).zfill(case_width))
    else:
        root = output_directory / case_name
        if root.exists():
            raise RecoveryError("Case directory already exists: {}".format(root))
    layout = CaseLayout(
        root=root,
        logs=root / "logs",
        metadata=root / "metadata",
        trash_files=root / "trash" / "files",
        trash_artifacts=root / "trash" / "artifacts",
        trash_metadata=root / "trash" / "metadata",
        recovery_previews=root / "recovery" / "previews",
        recovery_cache=root / "recovery" / "cache",
        recovery_metadata=root / "recovery" / "metadata",
    )
    try:
        for directory in (
            layout.logs,
            layout.metadata,
            layout.trash_files,
            layout.trash_artifacts,
            layout.trash_metadata,
            layout.recovery_previews,
            layout.recovery_cache,
            layout.recovery_metadata,
        ):
            directory.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        raise RecoveryError("Cannot create case directory: {}".format(error)) from error
    return layout


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(str(temporary), str(path))


def atomic_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(value)
    os.replace(str(temporary), str(path))


def write_csv(path: Path, rows: Iterable[Dict[str, Any]], fields: Sequence[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fields), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(str(temporary), str(path))


def sha256_file(path: Path) -> Tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            block = handle.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def remote_destination(base: Path, remote_path: str, roots: Sequence[str]) -> Path:
    return base / Path(relative_remote_path(remote_path, roots))
