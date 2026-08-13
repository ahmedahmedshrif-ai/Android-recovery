from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from .errors import RecoveryError
from .settings import (
    DEFAULT_CASE_PREFIX,
    DEFAULT_CASE_WIDTH,
    DEFAULT_COMMAND_TIMEOUT,
    DEFAULT_GALLERY_CACHE_BASES,
    DEFAULT_MAX_CACHE_RECORD_MIB,
    DEFAULT_MEDIASTORE_URI,
    DEFAULT_MEDIA_COLUMNS,
    DEFAULT_QUERY_TIMEOUT,
    DEFAULT_SCAN_TIMEOUT,
    DEFAULT_THUMBDATA_HEADER_TOLERANCE,
    DEFAULT_THUMBDATA_SLOT_COUNT,
    DEFAULT_THUMBDATA_SLOT_SIZE,
    DEFAULT_THUMBNAIL_BATCH_SIZE,
    DEFAULT_TRANSFER_TIMEOUT,
    DEFAULT_TRASH_DIRECTORY_NAMES,
)


SHARED_ROOT_PATTERN = re.compile(r"^/storage/[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}$")


@dataclass(frozen=True)
class RecoveryConfig:
    adb_path: str = "adb"
    serial: Optional[str] = None
    output_directory: Path = Path.cwd()
    case_prefix: str = DEFAULT_CASE_PREFIX
    case_width: int = DEFAULT_CASE_WIDTH
    case_name: Optional[str] = None
    user_id: int = 0
    command_timeout: int = DEFAULT_COMMAND_TIMEOUT
    query_timeout: int = DEFAULT_QUERY_TIMEOUT
    scan_timeout: int = DEFAULT_SCAN_TIMEOUT
    transfer_timeout: int = DEFAULT_TRANSFER_TIMEOUT
    max_cache_record_mib: int = DEFAULT_MAX_CACHE_RECORD_MIB
    max_trash_candidates: int = 0
    max_preview_candidates: int = 0
    thumbnail_batch_size: int = DEFAULT_THUMBNAIL_BATCH_SIZE
    thumbdata_slot_size: int = DEFAULT_THUMBDATA_SLOT_SIZE
    thumbdata_slot_count: int = DEFAULT_THUMBDATA_SLOT_COUNT
    thumbdata_header_tolerance: int = DEFAULT_THUMBDATA_HEADER_TOLERANCE
    include_removable_storage: bool = True
    storage_roots: Tuple[str, ...] = ()
    acquire_trash: bool = True
    mediastore_trash: bool = True
    filesystem_trash: bool = True
    trash_artifacts: bool = True
    recover_previews: bool = True
    gallery_cache: bool = True
    classic_thumbnails: bool = True
    thumbdata: bool = True
    fail_on_stage_error: bool = True
    log_level: str = "INFO"
    banner: bool = True
    mediastore_uri: str = DEFAULT_MEDIASTORE_URI
    media_columns: Tuple[str, ...] = DEFAULT_MEDIA_COLUMNS
    gallery_cache_bases: Tuple[str, ...] = DEFAULT_GALLERY_CACHE_BASES
    trash_directory_names: Tuple[str, ...] = DEFAULT_TRASH_DIRECTORY_NAMES

    @property
    def max_cache_record_bytes(self) -> int:
        return self.max_cache_record_mib * 1024 * 1024

    def validate(self, resolve_output: bool = True) -> "RecoveryConfig":
        if not isinstance(self.output_directory, Path):
            raise RecoveryError("output_directory must be a filesystem path")
        if not isinstance(self.adb_path, str):
            raise RecoveryError("adb_path must be a string")
        if not self.adb_path.strip():
            raise RecoveryError("adb_path cannot be empty")
        if self.serial is not None:
            if not isinstance(self.serial, str):
                raise RecoveryError("serial must be a string or null")
            if not self.serial.strip() or any(character.isspace() for character in self.serial):
                raise RecoveryError("serial contains invalid characters")
        if not isinstance(self.case_prefix, str):
            raise RecoveryError("case_prefix must be a string")
        validate_case_component(self.case_prefix, "case_prefix")
        if self.case_name is not None:
            if not isinstance(self.case_name, str):
                raise RecoveryError("case_name must be a string or null")
            validate_case_component(self.case_name, "case_name")
        validate_integer(self.case_width, "case_width", 1, 12)
        validate_integer(self.user_id, "user_id", 0, 999999)
        validate_integer(self.command_timeout, "command_timeout", 1, 86400)
        validate_integer(self.query_timeout, "query_timeout", 1, 86400)
        validate_integer(self.scan_timeout, "scan_timeout", 1, 86400)
        validate_integer(self.transfer_timeout, "transfer_timeout", 1, 86400)
        validate_integer(self.max_cache_record_mib, "max_cache_record_mib", 1, 4096)
        validate_integer(self.max_trash_candidates, "max_trash_candidates", 0, 10000000)
        validate_integer(self.max_preview_candidates, "max_preview_candidates", 0, 10000000)
        validate_integer(self.thumbnail_batch_size, "thumbnail_batch_size", 1, 1000)
        validate_integer(self.thumbdata_slot_size, "thumbdata_slot_size", 1, 1048576)
        validate_integer(self.thumbdata_slot_count, "thumbdata_slot_count", 1, 10000000)
        validate_integer(self.thumbdata_header_tolerance, "thumbdata_header_tolerance", 0, 4096)
        boolean_fields = (
            "include_removable_storage",
            "acquire_trash",
            "mediastore_trash",
            "filesystem_trash",
            "trash_artifacts",
            "recover_previews",
            "gallery_cache",
            "classic_thumbnails",
            "thumbdata",
            "fail_on_stage_error",
            "banner",
        )
        for name in boolean_fields:
            if not isinstance(getattr(self, name), bool):
                raise RecoveryError("{} must be true or false".format(name))
        if not isinstance(self.log_level, str):
            raise RecoveryError("log_level must be a string")
        normalized_log_level = self.log_level.upper()
        if normalized_log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise RecoveryError("log_level must be DEBUG, INFO, WARNING, or ERROR")
        if not isinstance(self.mediastore_uri, str):
            raise RecoveryError("mediastore_uri must be a string")
        if not re.fullmatch(r"content://media/[A-Za-z0-9_./?=&%+-]+", self.mediastore_uri):
            raise RecoveryError("mediastore_uri must use the content://media authority")
        if not isinstance(self.media_columns, tuple) or not all(isinstance(value, str) for value in self.media_columns):
            raise RecoveryError("media_columns must be a list of strings")
        if not self.media_columns:
            raise RecoveryError("media_columns cannot be empty")
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value) for value in self.media_columns):
            raise RecoveryError("media_columns contains an invalid field name")
        required_columns = {"_id", "_data", "_display_name", "is_trashed", "_size"}
        if not required_columns.issubset(self.media_columns):
            missing = ", ".join(sorted(required_columns.difference(self.media_columns)))
            raise RecoveryError("media_columns is missing required fields: {}".format(missing))
        if not isinstance(self.storage_roots, tuple) or not all(isinstance(value, str) for value in self.storage_roots):
            raise RecoveryError("storage_roots must be a list of strings")
        for root in self.storage_roots:
            validate_shared_root(root)
        if not isinstance(self.gallery_cache_bases, tuple) or not all(isinstance(value, str) for value in self.gallery_cache_bases):
            raise RecoveryError("gallery_cache_bases must be a list of strings")
        for path in self.gallery_cache_bases:
            validate_shared_path(path, "gallery_cache_bases")
        if not isinstance(self.trash_directory_names, tuple) or not all(isinstance(value, str) for value in self.trash_directory_names):
            raise RecoveryError("trash_directory_names must be a list of strings")
        for name in self.trash_directory_names:
            if not name or "/" in name or "\x00" in name or any(character in "*?[]" for character in name):
                raise RecoveryError("trash_directory_names contains an invalid name")
        if not self.acquire_trash and not self.recover_previews:
            raise RecoveryError("At least one recovery stage must be enabled")
        if self.acquire_trash and not self.mediastore_trash and not self.filesystem_trash:
            raise RecoveryError("Trash acquisition requires MediaStore or filesystem discovery")
        if (
            self.recover_previews
            and not self.gallery_cache
            and not self.classic_thumbnails
            and not self.thumbdata
        ):
            raise RecoveryError("Preview recovery requires at least one cache source")
        output_directory = self.output_directory.expanduser()
        if resolve_output:
            output_directory = output_directory.resolve()
        return replace(self, output_directory=output_directory, log_level=normalized_log_level)

    def to_dict(self) -> Dict[str, Any]:
        value = asdict(self)
        value["output_directory"] = str(self.output_directory)
        for key in ("storage_roots", "media_columns", "gallery_cache_bases", "trash_directory_names"):
            value[key] = list(value[key])
        return value


def validate_integer(value: Any, name: str, minimum: int, maximum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RecoveryError("{} must be an integer".format(name))
    if value < minimum or value > maximum:
        raise RecoveryError("{} must be between {} and {}".format(name, minimum, maximum))


def validate_case_component(value: str, name: str) -> None:
    if (
        not value
        or value in {".", ".."}
        or "/" in value
        or "\\" in value
        or "\x00" in value
        or any(ord(character) < 32 for character in value)
        or len(value.encode("utf-8")) > 120
    ):
        raise RecoveryError("{} must be a single directory name".format(name))


def validate_shared_root(path: str) -> None:
    if path != "/sdcard" and not SHARED_ROOT_PATTERN.fullmatch(path):
        raise RecoveryError("storage_roots only accepts /sdcard or /storage/XXXX-XXXX")


def validate_shared_path(path: str, name: str) -> None:
    if not path.startswith("/") or "\x00" in path:
        raise RecoveryError("{} contains an invalid path".format(name))
    if path != "/sdcard" and not path.startswith("/sdcard/") and not re.match(
        r"^/storage/[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}/", path
    ):
        raise RecoveryError("{} must stay within shared storage".format(name))


def default_config() -> RecoveryConfig:
    return RecoveryConfig(output_directory=Path.cwd()).validate()


def template_config() -> RecoveryConfig:
    return RecoveryConfig(output_directory=Path(".")).validate(resolve_output=False)


def config_from_mapping(
    mapping: Mapping[str, Any],
    base: Optional[RecoveryConfig] = None,
    relative_to: Optional[Path] = None,
    resolve_output: bool = True,
) -> RecoveryConfig:
    current = (base or default_config()).to_dict()
    known = {field.name for field in fields(RecoveryConfig)}
    unknown = sorted(set(mapping).difference(known))
    if unknown:
        raise RecoveryError("Unknown configuration keys: {}".format(", ".join(unknown)))
    current.update(mapping)
    output_directory = Path(str(current["output_directory"])).expanduser()
    if not output_directory.is_absolute() and resolve_output:
        output_directory = (relative_to or Path.cwd()) / output_directory
    current["output_directory"] = output_directory
    for key in ("storage_roots", "media_columns", "gallery_cache_bases", "trash_directory_names"):
        value = current[key]
        if not isinstance(value, (list, tuple)) or not all(isinstance(item, str) for item in value):
            raise RecoveryError("{} must be a list of strings".format(key))
        current[key] = tuple(value)
    boolean_fields = (
        "include_removable_storage",
        "acquire_trash",
        "mediastore_trash",
        "filesystem_trash",
        "trash_artifacts",
        "recover_previews",
        "gallery_cache",
        "classic_thumbnails",
        "thumbdata",
        "fail_on_stage_error",
        "banner",
    )
    for key in boolean_fields:
        if not isinstance(current[key], bool):
            raise RecoveryError("{} must be true or false".format(key))
    for key in ("adb_path", "case_prefix", "log_level", "mediastore_uri"):
        if not isinstance(current[key], str):
            raise RecoveryError("{} must be a string".format(key))
    for key in ("serial", "case_name"):
        if current[key] is not None and not isinstance(current[key], str):
            raise RecoveryError("{} must be a string or null".format(key))
    integer_fields = (
        "case_width",
        "user_id",
        "command_timeout",
        "query_timeout",
        "scan_timeout",
        "transfer_timeout",
        "max_cache_record_mib",
        "max_trash_candidates",
        "max_preview_candidates",
        "thumbnail_batch_size",
        "thumbdata_slot_size",
        "thumbdata_slot_count",
        "thumbdata_header_tolerance",
    )
    for key in integer_fields:
        if isinstance(current[key], bool) or not isinstance(current[key], int):
            raise RecoveryError("{} must be an integer".format(key))
    return RecoveryConfig(**current).validate(resolve_output=resolve_output)


def load_config(path: Path) -> RecoveryConfig:
    resolved = path.expanduser().resolve()
    try:
        with resolved.open("r", encoding="utf-8") as handle:
            value = json.load(handle)
    except OSError as error:
        raise RecoveryError("Cannot read configuration file: {}".format(error)) from error
    except json.JSONDecodeError as error:
        raise RecoveryError("Invalid JSON configuration: {}".format(error)) from error
    if not isinstance(value, dict):
        raise RecoveryError("Configuration root must be a JSON object")
    return config_from_mapping(value, relative_to=resolved.parent)


def write_config(path: Path, config: RecoveryConfig) -> Path:
    destination = path.expanduser().resolve()
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(str(destination), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError as error:
        raise RecoveryError("Configuration file already exists: {}".format(destination)) from error
    except OSError as error:
        raise RecoveryError("Cannot create configuration file: {}".format(error)) from error
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(config.to_dict(), handle, indent=2, sort_keys=True)
        handle.write("\n")
    return destination
