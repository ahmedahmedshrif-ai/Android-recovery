import datetime as datetime_module
import logging
import re
import shlex
from pathlib import PurePosixPath
from typing import Any, Dict, List, Sequence, Tuple

from .adb import AdbClient
from .config import RecoveryConfig
from .media_store import query
from .errors import SafetyError
from .models import CaseLayout
from .paths import canonical_path, device_path, normalize_shared_path, safe_component, stable_id
from .storage import atomic_json, atomic_text, remote_destination, sha256_file, utc_now, write_csv
from .settings import DEFAULT_TRASH_DIRECTORY_NAMES


TRASH_NAME_PATTERN = re.compile(r"^\.trashed-(\d+)-(.+)$", re.DOTALL)
CONTROL_FILE_PATTERN = re.compile(
    r"(?:^\.nomedia$|^(?:trash_bin\.db|tran_bin_db)(?:-(?:wal|shm|journal))?$|^\.DS_Store$)",
    re.IGNORECASE,
)


def media_item_uri(collection_uri: str, media_id: str) -> str:
    base, separator, query = collection_uri.partition("?")
    uri = base.rstrip("/") + "/" + media_id
    return uri + separator + query if separator else uri


def parse_trash_name(path: str) -> Dict[str, Any]:
    match = TRASH_NAME_PATTERN.match(PurePosixPath(path).name)
    if not match:
        return {}
    expires = int(match.group(1))
    try:
        expires_utc = datetime_module.datetime.fromtimestamp(
            expires, datetime_module.timezone.utc
        ).replace(microsecond=0).isoformat()
    except (ValueError, OSError, OverflowError):
        expires_utc = ""
    return {
        "original_name": match.group(2),
        "expires_epoch": expires,
        "expires_utc": expires_utc,
        "expiry_state": "expired_but_present" if expires < int(datetime_module.datetime.now().timestamp()) else "active",
    }


def is_trash_component(value: str, trash_directory_names: Sequence[str] = DEFAULT_TRASH_DIRECTORY_NAMES) -> bool:
    lowered = value.casefold()
    if lowered in {name.casefold() for name in trash_directory_names}:
        return True
    compact = re.sub(r"[\s._-]+", "", lowered)
    if compact in {"trash", "trashbin", "recycle", "recyclebin", "recentlydeleted", "filemanagerrecycler"}:
        return True
    return bool(re.search(r"(?:^|[\s._-])(trash|recycle)(?:[\s._-]*bin)?(?:$|[\s._-])", lowered))


def is_trash_path(path: str, trash_directory_names: Sequence[str] = DEFAULT_TRASH_DIRECTORY_NAMES) -> bool:
    pure_path = PurePosixPath(path)
    return bool(TRASH_NAME_PATTERN.match(pure_path.name)) or any(
        is_trash_component(part, trash_directory_names) for part in pure_path.parts[:-1]
    )


def classify_source(path: str) -> str:
    parts = set(PurePosixPath(path).parts)
    if ".trashBin" in parts:
        return "gallery_trash"
    if ".trashBin_File" in parts:
        return "file_manager_trash"
    if ".FileManagerRecycler" in parts:
        return "file_manager_recycler"
    if parts.intersection({".RecycleBin", "RecycleBin", "Recycle Bin"}):
        return "recycle_bin"
    if TRASH_NAME_PATTERN.match(PurePosixPath(path).name):
        return "mediastore_trash"
    return "trash_directory"


def is_control_file(path: str) -> bool:
    return bool(CONTROL_FILE_PATTERN.search(PurePosixPath(path).name))


def find_paths(adb: AdbClient, root: str, config: RecoveryConfig) -> Tuple[List[str], List[str]]:
    traversal_root = device_path(root)
    terms = ["-name '.trashed-*'"]
    terms.extend(
        "-ipath {}".format(shlex.quote("*/{}/*".format(name)))
        for name in config.trash_directory_names
    )
    terms.extend(("-ipath '*/*trash*/*'", "-ipath '*/*recycle*/*'", "-ipath '*/*recently*deleted*/*'"))
    command = "find {} -type f \\( {} \\) -print0 2>/dev/null".format(
        shlex.quote(traversal_root), " -o ".join(terms)
    )
    result = adb.exec_out(["sh", "-c", command], timeout=config.scan_timeout)
    paths: List[str] = []
    diagnostics: List[str] = []
    for chunk in result.stdout.split(b"\x00"):
        if not chunk:
            continue
        value = chunk.decode("utf-8", "surrogateescape")
        if not value.startswith("/"):
            diagnostics.append(value.strip())
            continue
        canonical = canonical_path(value)
        try:
            normalized = normalize_shared_path(canonical, [root])
        except SafetyError as error:
            diagnostics.append(str(error))
            continue
        if is_trash_path(normalized, config.trash_directory_names):
            paths.append(normalized)
    if result.returncode != 0:
        diagnostics.append(result.error_text().strip() or "Filesystem scan returned {}".format(result.returncode))
    return sorted(set(paths)), [value for value in diagnostics if value]


def scan(adb: AdbClient, roots: Sequence[str], config: RecoveryConfig) -> Dict[str, Any]:
    if config.mediastore_trash:
        media_rows, media_raw, media_error = query(adb, config, trashed_only=True)
    else:
        media_rows, media_raw, media_error = [], "", ""
    candidates: Dict[str, Dict[str, Any]] = {}
    for row in media_rows:
        media_id = row.get("_id", "")
        path = row.get("_data", "")
        key = path if path not in ("", "null", "NULL") else "mediastore:" + media_id
        candidate = {
            "id": stable_id(key),
            "path": path if path not in ("null", "NULL") else "",
            "content_uri": media_item_uri(config.mediastore_uri, media_id) if media_id.isdigit() else "",
            "media_id": media_id,
            "display_name": row.get("_display_name", ""),
            "mime_type": row.get("mime_type", ""),
            "reported_size": int(row["_size"]) if row.get("_size", "").isdigit() else None,
            "date_expires": int(row["date_expires"]) if row.get("date_expires", "").isdigit() else None,
            "trash_source": "mediastore_trash",
            "sources": ["mediastore"],
            "role": "payload",
        }
        if candidate["path"]:
            candidate.update(parse_trash_name(candidate["path"]))
        candidates[key] = candidate
    errors: List[Dict[str, str]] = []
    if media_error:
        errors.append({"source": "mediastore", "error": media_error})
    if config.filesystem_trash:
        filesystem_roots = roots
    else:
        filesystem_roots = ()
    for root in filesystem_roots:
        paths, diagnostics = find_paths(adb, root, config)
        for diagnostic in diagnostics:
            errors.append({"source": root, "error": diagnostic})
        for path in paths:
            existing = candidates.get(path)
            if existing:
                if "filesystem" not in existing["sources"]:
                    existing["sources"].append("filesystem")
                continue
            candidate = {
                "id": stable_id(path),
                "path": path,
                "content_uri": "",
                "media_id": "",
                "display_name": PurePosixPath(path).name,
                "mime_type": "",
                "reported_size": adb.stat_size(path),
                "date_expires": None,
                "trash_source": classify_source(path),
                "sources": ["filesystem"],
                "role": "artifact" if is_control_file(path) else "payload",
            }
            candidate.update(parse_trash_name(path))
            candidates[path] = candidate
    ordered = sorted(
        candidates.values(),
        key=lambda item: (item["role"] != "payload", item["path"], item["id"]),
    )
    discovered_count = len(ordered)
    if config.max_trash_candidates:
        ordered = ordered[: config.max_trash_candidates]
    return {
        "captured_at_utc": utc_now(),
        "shared_roots": list(roots),
        "candidate_count": len(ordered),
        "discovered_candidate_count": discovered_count,
        "truncated": len(ordered) < discovered_count,
        "payload_count": sum(item["role"] == "payload" for item in ordered),
        "artifact_count": sum(item["role"] == "artifact" for item in ordered),
        "candidates": ordered,
        "errors": errors,
        "mediastore_raw": media_raw,
    }


def acquire(
    adb: AdbClient,
    layout: CaseLayout,
    roots: Sequence[str],
    scan_report: Dict[str, Any],
    logger: logging.Logger,
    config: RecoveryConfig,
) -> Dict[str, Any]:
    records: List[Dict[str, Any]] = []
    for candidate in scan_report["candidates"]:
        path = candidate.get("path", "")
        uri = candidate.get("content_uri", "")
        role = candidate["role"]
        if role == "artifact" and not config.trash_artifacts:
            continue
        if path:
            destination = remote_destination(
                layout.trash_artifacts if role == "artifact" else layout.trash_files,
                path,
                roots,
            )
        else:
            fallback_name = candidate["display_name"] or candidate["id"] + ".bin"
            destination = layout.trash_files / "mediastore" / safe_component(fallback_name)
        ok = False
        detail = ""
        method = ""
        if path:
            ok, detail = adb.stream_file(path, destination, config.transfer_timeout)
            method = "adb_exec_out"
        if not ok and uri:
            ok, uri_detail = adb.stream_content(
                uri, destination, config.transfer_timeout, config.user_id
            )
            detail = uri_detail if ok else "; ".join(value for value in (detail, uri_detail) if value)
            method = "mediastore_content_read"
        record = {
            "id": candidate["id"],
            "role": role,
            "remote_path": path,
            "content_uri": uri,
            "local_path": str(destination.relative_to(layout.root)),
            "method": method,
            "status": "captured" if ok else "failed",
            "detail": detail,
            "captured_at_utc": utc_now(),
        }
        if ok:
            digest, size = sha256_file(destination)
            record.update({"sha256": digest, "size": size})
            logger.info("Trash item captured: %s", path or uri)
        else:
            logger.warning("Trash item failed: %s", path or uri)
        records.append(record)
    report = {
        "captured_at_utc": utc_now(),
        "record_count": len(records),
        "captured_count": sum(item["status"] == "captured" for item in records),
        "failed_count": sum(item["status"] == "failed" for item in records),
        "records": records,
    }
    serializable_scan = dict(scan_report)
    media_raw = serializable_scan.pop("mediastore_raw")
    atomic_json(layout.trash_metadata / "candidates.json", serializable_scan)
    atomic_text(layout.trash_metadata / "mediastore-trash.txt", media_raw)
    csv_rows = []
    for item in scan_report["candidates"]:
        row = dict(item)
        row["sources"] = ";".join(item["sources"])
        csv_rows.append(row)
    write_csv(
        layout.trash_metadata / "candidates.csv",
        csv_rows,
        ("id", "role", "path", "media_id", "display_name", "reported_size", "trash_source", "sources"),
    )
    atomic_json(layout.trash_metadata / "acquisition.json", report)
    return report
