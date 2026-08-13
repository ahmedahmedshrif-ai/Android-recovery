import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import VERSION
from .adb import connect_device
from .config import RecoveryConfig
from .device import audit_device
from .errors import RecoveryError
from .gallery_cache import recover
from .log_setup import case_logger, console_logger
from .media_store import build_index
from .models import CaseLayout
from .settings import APPLICATION_NAME, SHELL_UID
from .storage import atomic_json, atomic_text, create_case, sha256_file, utc_now
from .trash import acquire, scan


def source_manifest(source_root: Path) -> List[Dict[str, Any]]:
    paths = [source_root / "run.py"]
    paths.extend(sorted((source_root / "mobile_recovery").glob("*.py")))
    records: List[Dict[str, Any]] = []
    for path in paths:
        if not path.is_file():
            continue
        digest, size = sha256_file(path)
        records.append({
            "path": str(path.relative_to(source_root)),
            "size": size,
            "sha256": digest,
        })
    return records


def base_case_record(
    layout: CaseLayout,
    serial: str,
    config: RecoveryConfig,
    source_root: Path,
) -> Dict[str, Any]:
    return {
        "application": APPLICATION_NAME,
        "version": VERSION,
        "case_id": layout.root.name,
        "case_path": str(layout.root),
        "device_serial": serial,
        "started_at_utc": utc_now(),
        "strict_non_root": True,
        "adb_shell_uid": SHELL_UID,
        "device_write": False,
        "ui_automation": False,
        "status": "running",
        "configuration": config.to_dict(),
        "source_files": source_manifest(source_root),
    }


def record_stage_error(
    errors: List[Dict[str, str]],
    stage: str,
    error: Exception,
    logger: logging.Logger,
) -> None:
    message = str(error) or error.__class__.__name__
    errors.append({"stage": stage, "error": message})
    logger.error("%s failed: %s", stage, message)


def build_summary(
    layout: CaseLayout,
    case_record: Dict[str, Any],
    serial: str,
    status: str,
    completed_at: str,
    trash_scan: Dict[str, Any],
    trash_acquisition: Dict[str, Any],
    recovery_report: Dict[str, Any],
    errors: List[Dict[str, str]],
) -> Dict[str, Any]:
    return {
        "application": APPLICATION_NAME,
        "version": VERSION,
        "case_id": layout.root.name,
        "device_serial": serial,
        "started_at_utc": case_record["started_at_utc"],
        "completed_at_utc": completed_at,
        "strict_non_root": True,
        "adb_shell_uid": SHELL_UID,
        "device_write": False,
        "ui_automation": False,
        "status": status,
        "trash_candidate_count": trash_scan.get("candidate_count", 0),
        "trash_captured_count": trash_acquisition.get("captured_count", 0),
        "trash_failed_count": trash_acquisition.get("failed_count", 0),
        "deleted_preview_candidate_count": recovery_report.get("candidate_record_count", 0),
        "unique_recovered_preview_count": recovery_report.get("unique_recovered_preview_count", 0),
        "errors": errors,
    }


def write_case_status(
    layout: CaseLayout,
    case_record: Dict[str, Any],
    summary: Dict[str, Any],
    errors: List[Dict[str, str]],
) -> None:
    case_record.update({
        "completed_at_utc": summary["completed_at_utc"],
        "status": summary["status"],
    })
    atomic_json(layout.metadata / "case.json", case_record)
    atomic_json(layout.metadata / "summary.json", summary)
    atomic_json(layout.metadata / "errors.json", errors)


def execute(config: RecoveryConfig, source_root: Optional[Path] = None) -> Path:
    config = config.validate()
    source_directory = source_root or Path(__file__).resolve().parent.parent
    bootstrap_logger = console_logger(config.log_level)
    bootstrap_logger.info("Searching for an authorized ADB device")
    adb, connected_devices = connect_device(config.adb_path, config.serial, config.command_timeout)
    layout = create_case(
        config.output_directory,
        config.case_prefix,
        config.case_width,
        config.case_name,
    )
    logger = case_logger(layout.logs / "recovery.log", config.log_level)
    case_record = base_case_record(layout, adb.serial, config, source_directory)
    atomic_json(layout.metadata / "case.json", case_record)
    logger.info("Case created: %s", layout.root.name)
    logger.info("Device connected: %s", adb.serial)
    errors: List[Dict[str, str]] = []
    trash_scan: Dict[str, Any] = {}
    trash_acquisition: Dict[str, Any] = {}
    recovery_report: Dict[str, Any] = {}
    try:
        audit = audit_device(adb, connected_devices, config)
        roots = audit["shared_roots"]
        mounts = audit.pop("mounts")
        atomic_json(layout.metadata / "device.json", audit)
        atomic_text(layout.metadata / "mounts.txt", mounts)
        device = audit["device"]
        logger.info(
            "Device profile: %s %s, Android %s",
            device["manufacturer"],
            device["model"],
            device["android_release"],
        )
    except Exception as error:
        record_stage_error(errors, "Device audit", error, logger)
        completed_at = utc_now()
        summary = build_summary(
            layout,
            case_record,
            adb.serial,
            "failed",
            completed_at,
            trash_scan,
            trash_acquisition,
            recovery_report,
            errors,
        )
        write_case_status(layout, case_record, summary, errors)
        raise RecoveryError("Device audit failed; acquisition was not started") from error
    media_index = None
    if config.recover_previews:
        try:
            logger.info("Building MediaStore index")
            media_index = build_index(adb, config)
            atomic_text(layout.metadata / "mediastore-index.txt", media_index.raw)
            logger.info("MediaStore rows indexed: %d", len(media_index.rows))
        except Exception as error:
            record_stage_error(errors, "MediaStore index", error, logger)
    if config.acquire_trash:
        try:
            logger.info("Scanning Trash sources")
            trash_scan = scan(adb, roots, config)
            logger.info("Trash candidates found: %d", trash_scan["candidate_count"])
            trash_acquisition = acquire(adb, layout, roots, trash_scan, logger, config)
            logger.info("Trash items captured: %d", trash_acquisition["captured_count"])
        except Exception as error:
            record_stage_error(errors, "Trash acquisition", error, logger)
    if config.recover_previews and media_index is not None:
        try:
            logger.info("Scanning deleted preview residue")
            recovery_report = recover(adb, layout, roots, media_index, logger, config)
        except Exception as error:
            record_stage_error(errors, "Deleted preview recovery", error, logger)
    completed_at = utc_now()
    status = "completed" if not errors else "completed_with_errors"
    summary = build_summary(
        layout,
        case_record,
        adb.serial,
        status,
        completed_at,
        trash_scan,
        trash_acquisition,
        recovery_report,
        errors,
    )
    write_case_status(layout, case_record, summary, errors)
    logger.info("Case status: %s", status)
    logger.info("Case path: %s", layout.root)
    if errors and config.fail_on_stage_error:
        raise RecoveryError("Case completed with stage errors: {}".format(layout.root))
    return layout.root
