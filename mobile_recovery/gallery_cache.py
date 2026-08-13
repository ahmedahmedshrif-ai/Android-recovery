import hashlib
import logging
import mmap
import os
import re
import struct
import zlib
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .adb import AdbClient
from .config import RecoveryConfig
from .errors import RecoveryError, SafetyError
from .images import find_images
from .models import CacheImageRecord, CaseLayout, ImageSpan, MediaIndex
from .paths import canonical_path, normalize_shared_path, safe_component, stable_id
from .settings import (
    GALLERY_BLOB_HEADER_SIZE,
    GALLERY_DATA_MAGIC,
    GALLERY_INDEX_HEADER_SIZE,
    GALLERY_INDEX_MAGIC,
)
from .storage import atomic_json, sha256_file, utc_now, write_csv


CLASSIC_THUMBNAIL_PATTERN = re.compile(
    r"^(?:thumb[-_.]?)?(\d{1,19})\.(?:jpe?g|png|webp)$", re.IGNORECASE
)
THUMBDATA_PATTERN = re.compile(r"^\.thumbdata", re.IGNORECASE)


def parse_index_header(data: bytes) -> Dict[str, Any]:
    if len(data) < GALLERY_INDEX_HEADER_SIZE:
        raise RecoveryError("Gallery cache index header is incomplete")
    fields = struct.unpack_from("<8I", data, 0)
    checksum = zlib.adler32(data[:28]) & 0xFFFFFFFF
    header = {
        "magic": fields[0],
        "max_entries": fields[1],
        "max_bytes": fields[2],
        "active_region": fields[3],
        "active_entries": fields[4],
        "active_bytes": fields[5],
        "version": fields[6],
        "checksum": fields[7],
        "checksum_valid": fields[7] == checksum,
    }
    if header["magic"] != GALLERY_INDEX_MAGIC:
        raise RecoveryError("Gallery cache index magic does not match")
    if not header["checksum_valid"]:
        raise RecoveryError("Gallery cache index checksum is invalid")
    if header["active_region"] not in (0, 1):
        raise RecoveryError("Gallery cache active region is invalid")
    return header


def parse_index_offsets(data: bytes) -> Dict[int, List[int]]:
    payload_size = len(data) - GALLERY_INDEX_HEADER_SIZE
    if payload_size <= 0 or payload_size % 24:
        raise RecoveryError("Gallery cache hash table has an invalid size")
    entries_per_region = payload_size // 24
    if entries_per_region < 1 or entries_per_region > 10_000_000:
        raise RecoveryError("Gallery cache slot count is outside the supported range")
    result: Dict[int, List[int]] = {}
    for region in (0, 1):
        start = GALLERY_INDEX_HEADER_SIZE + region * entries_per_region * 12
        offsets = set()
        for slot in range(entries_per_region):
            _, offset = struct.unpack_from("<QI", data, start + slot * 12)
            if offset >= 4:
                offsets.add(offset)
        result[region] = sorted(offsets)
    return result


def parse_reference(prefix: bytes) -> Tuple[str, Dict[str, Any]]:
    if len(prefix) % 2:
        return "", {}
    try:
        text = prefix.decode("utf-16le").rstrip("\x00")
    except UnicodeDecodeError:
        return "", {}
    parts = text.rsplit("+", 2)
    if len(parts) == 3:
        head, timestamp, variant = parts
    elif len(parts) == 2:
        head, variant = parts
        timestamp = ""
    else:
        return text, {"raw": text}
    if "+" in head:
        model_key, source_path = head.split("+", 1)
        if not source_path.startswith("/"):
            return text, {"raw": text}
    else:
        model_key, source_path = head, ""
    media_match = re.search(r"/(?:image|video)/item/(\d+)$", model_key)
    return text, {
        "model_key": model_key,
        "source_path": canonical_path(source_path) if source_path else "",
        "timestamp": int(timestamp) if timestamp.isdigit() else None,
        "variant": int(variant) if variant.isdigit() else None,
        "media_id": media_match.group(1) if media_match else "",
    }


def make_cache_records(
    position: int,
    key: int,
    length: int,
    payload: Any,
) -> List[CacheImageRecord]:
    records: List[CacheImageRecord] = []
    for image in find_images(payload):
        reference_text, reference = parse_reference(bytes(payload[: image.offset]))
        records.append(
            CacheImageRecord(
                blob_offset=position,
                blob_key=key,
                payload_length=length,
                reference_text=reference_text,
                media_id=str(reference.get("media_id", "")),
                original_path=str(reference.get("source_path", "")),
                timestamp=reference.get("timestamp"),
                variant=reference.get("variant"),
                image=image,
            )
        )
    return records


def parse_blob_data(
    data: Any,
    expected_bytes: Optional[int] = None,
    max_record_bytes: int = 128 * 1024 * 1024,
) -> Tuple[List[CacheImageRecord], Dict[str, Any]]:
    if len(data) < 4 or struct.unpack_from("<I", data, 0)[0] != GALLERY_DATA_MAGIC:
        raise RecoveryError("Gallery cache data magic does not match")
    scan_end = len(data)
    if expected_bytes is not None:
        if expected_bytes < 4 or expected_bytes > len(data):
            raise RecoveryError("Gallery cache active size is invalid")
        scan_end = expected_bytes
    records: List[CacheImageRecord] = []
    position = 4
    blob_count = 0
    checksum_count = 0
    image_blob_count = 0
    stop_reason = "end_of_region"
    while position < scan_end:
        if position + GALLERY_BLOB_HEADER_SIZE > scan_end:
            stop_reason = "incomplete_blob_header"
            break
        key, checksum, stored_offset, length = struct.unpack_from("<QIII", data, position)
        payload_start = position + GALLERY_BLOB_HEADER_SIZE
        payload_end = payload_start + length
        if stored_offset != position:
            stop_reason = "stored_offset_mismatch"
            break
        if length < 1 or length > max_record_bytes or payload_end > scan_end:
            stop_reason = "invalid_blob_length"
            break
        blob_count += 1
        payload = data[payload_start:payload_end]
        if zlib.adler32(payload) & 0xFFFFFFFF != checksum:
            stop_reason = "payload_checksum_mismatch"
            break
        checksum_count += 1
        images = make_cache_records(position, key, length, payload)
        if images:
            image_blob_count += 1
            records.extend(images)
        position = payload_end
    return records, {
        "data_bytes": len(data),
        "scan_bytes": scan_end,
        "parsed_end": position,
        "blob_count": blob_count,
        "checksum_valid_blob_count": checksum_count,
        "image_blob_count": image_blob_count,
        "image_count": len(records),
        "complete": position == scan_end,
        "stop_reason": stop_reason,
        "mode": "sequential",
    }


def salvage_blob_data(
    data: Any,
    candidate_offsets: Sequence[int],
    max_record_bytes: int = 128 * 1024 * 1024,
) -> Tuple[List[CacheImageRecord], Dict[str, Any]]:
    if len(data) < 4 or struct.unpack_from("<I", data, 0)[0] != GALLERY_DATA_MAGIC:
        raise RecoveryError("Gallery cache data magic does not match")
    records: List[CacheImageRecord] = []
    tested_count = 0
    header_count = 0
    checksum_count = 0
    for position in sorted(set(candidate_offsets)):
        if position < 4 or position + GALLERY_BLOB_HEADER_SIZE > len(data):
            continue
        tested_count += 1
        key, checksum, stored_offset, length = struct.unpack_from("<QIII", data, position)
        payload_start = position + GALLERY_BLOB_HEADER_SIZE
        payload_end = payload_start + length
        if stored_offset != position or length < 1 or length > max_record_bytes or payload_end > len(data):
            continue
        header_count += 1
        payload = data[payload_start:payload_end]
        if zlib.adler32(payload) & 0xFFFFFFFF != checksum:
            continue
        checksum_count += 1
        records.extend(make_cache_records(position, key, length, payload))
    return records, {
        "data_bytes": len(data),
        "tested_offset_count": tested_count,
        "header_match_count": header_count,
        "checksum_valid_blob_count": checksum_count,
        "image_count": len(records),
        "mode": "validated_index_offset_salvage",
    }


def discover_cache_bases(adb: AdbClient, config: RecoveryConfig) -> Tuple[List[str], str]:
    command = (
        "find /storage/emulated/0 -type f "
        "\\( -name 'imgcache*.idx' -o -name 'micro.idx' -o -name 'mini.idx' -o -name 'nano.idx' \\) "
        "-print0 2>/dev/null"
    )
    result = adb.exec_out(["sh", "-c", command], timeout=config.scan_timeout)
    bases: List[str] = []
    for raw in result.stdout.split(b"\x00"):
        if not raw:
            continue
        value = raw.decode("utf-8", "surrogateescape")
        name = PurePosixPath(value).name
        if value.startswith("/storage/emulated/0/") and re.fullmatch(
            r"(?:imgcache[^/]*|micro|mini|nano)\.idx", name, re.IGNORECASE
        ):
            bases.append(canonical_path(value[:-4]))
    for base in config.gallery_cache_bases:
        if adb.test("-r", base + ".idx"):
            bases.append(base)
    error = result.error_text().strip()
    if result.returncode != 0 and not error:
        error = "Gallery cache discovery returned {}".format(result.returncode)
    return sorted(set(bases)), error


def discover_thumbnail_paths(adb: AdbClient, config: RecoveryConfig) -> Tuple[List[Tuple[str, str]], List[str], str]:
    command = (
        "find /storage/emulated/0 -type f "
        "\\( -ipath '*/.thumbnails/*' -o -ipath '*/.thumbnail/*' \\) "
        "-print0 2>/dev/null"
    )
    result = adb.exec_out(["sh", "-c", command], timeout=config.scan_timeout)
    classic: Dict[str, str] = {}
    thumbdata: List[str] = []
    for raw in result.stdout.split(b"\x00"):
        if not raw:
            continue
        value = raw.decode("utf-8", "surrogateescape")
        if not value.startswith("/storage/emulated/0/"):
            continue
        path = canonical_path(value)
        name = PurePosixPath(path).name
        match = CLASSIC_THUMBNAIL_PATTERN.fullmatch(name)
        if match:
            classic[path] = match.group(1)
        elif THUMBDATA_PATTERN.match(name):
            thumbdata.append(path)
    error = result.error_text().strip()
    if result.returncode != 0 and not error:
        error = "Thumbnail discovery returned {}".format(result.returncode)
    return sorted(classic.items()), sorted(set(thumbdata)), error


def capture_remote_source(
    adb: AdbClient,
    layout: CaseLayout,
    remote_path: str,
    config: RecoveryConfig,
) -> Tuple[Optional[Path], Dict[str, Any]]:
    directory = layout.recovery_cache / stable_id(str(PurePosixPath(remote_path).parent))
    directory.mkdir(parents=True, exist_ok=True)
    staging = directory / (safe_component(PurePosixPath(remote_path).name) + ".capture")
    ok, error = adb.stream_file(remote_path, staging, config.transfer_timeout)
    if not ok:
        return None, {"remote_path": remote_path, "status": "failed", "error": error}
    digest, size = sha256_file(staging)
    destination = directory / (safe_component(PurePosixPath(remote_path).name) + "." + digest[:16])
    if destination.exists():
        existing_digest, existing_size = sha256_file(destination)
        if existing_digest != digest or existing_size != size:
            raise RecoveryError("Cache capture name collision: {}".format(destination))
        staging.unlink()
    else:
        os.replace(str(staging), str(destination))
    return destination, {
        "remote_path": remote_path,
        "local_path": str(destination.relative_to(layout.root)),
        "status": "captured",
        "size": size,
        "sha256": digest,
    }


def store_preview(
    layout: CaseLayout,
    encoded: bytes,
    image: ImageSpan,
    known_hashes: Dict[str, str],
) -> Tuple[str, str]:
    digest = hashlib.sha256(encoded).hexdigest()
    if digest in known_hashes:
        return digest, known_hashes[digest]
    destination = layout.recovery_previews / (digest[:24] + image.extension)
    temporary = destination.with_name(destination.name + ".partial")
    with temporary.open("wb") as handle:
        handle.write(encoded)
    os.replace(str(temporary), str(destination))
    relative = str(destination.relative_to(layout.root))
    known_hashes[digest] = relative
    return digest, relative


def hash_existing_previews(layout: CaseLayout) -> Dict[str, str]:
    hashes: Dict[str, str] = {}
    for path in sorted(layout.recovery_previews.iterdir()):
        if not path.is_file() or path.name.endswith(".partial"):
            continue
        digest, _ = sha256_file(path)
        hashes[digest] = str(path.relative_to(layout.root))
    return hashes


def current_path_state(
    adb: AdbClient,
    roots: Sequence[str],
    path: str,
    cache: Dict[str, Optional[bool]],
) -> Optional[bool]:
    if not path:
        return None
    try:
        normalized = normalize_shared_path(path, roots)
    except SafetyError:
        return None
    if normalized not in cache:
        cache[normalized] = adb.test("-f", normalized)
    return cache[normalized]


def classify_record(
    adb: AdbClient,
    roots: Sequence[str],
    media_index: MediaIndex,
    record: CacheImageRecord,
    path_states: Dict[str, Optional[bool]],
) -> Tuple[bool, str, str, Optional[bool], bool, bool]:
    media_present = bool(record.media_id and record.media_id in media_index.by_id)
    indexed_path = bool(record.original_path and record.original_path in media_index.paths)
    path_present = current_path_state(adb, roots, record.original_path, path_states)
    if path_present is True or media_present:
        return False, "current_reference", "excluded", path_present, media_present, indexed_path
    if path_present is False:
        confidence = "high" if record.media_id and not media_present else "medium"
        return True, "source_missing", confidence, path_present, media_present, indexed_path
    if record.media_id and not media_present:
        return True, "orphan_mediastore_id", "medium", path_present, media_present, indexed_path
    return False, "uncorrelated_cache_residue", "unclassified", path_present, media_present, indexed_path


def recover_blob_caches(
    adb: AdbClient,
    layout: CaseLayout,
    roots: Sequence[str],
    media_index: MediaIndex,
    logger: logging.Logger,
    known_hashes: Dict[str, str],
    config: RecoveryConfig,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, str]], Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    observations: List[Dict[str, Any]] = []
    source_files: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    path_states: Dict[str, Optional[bool]] = {}
    truncated = False
    bases, discovery_error = discover_cache_bases(adb, config)
    source_counts = {"gallery_cache_base_count": len(bases)}
    if discovery_error:
        errors.append({"source": "gallery_cache_discovery", "error": discovery_error})
    logger.info("Gallery cache bases found: %d", len(bases))
    for base in bases:
        index_path, index_capture = capture_remote_source(adb, layout, base + ".idx", config)
        source_files.append(index_capture)
        if index_path is None:
            errors.append({"source": base + ".idx", "error": index_capture.get("error", "Capture failed")})
            continue
        index_data = index_path.read_bytes()
        try:
            index_header = parse_index_header(index_data)
        except RecoveryError as error:
            index_header = None
            errors.append({"source": base + ".idx", "error": str(error)})
        try:
            index_offsets = parse_index_offsets(index_data)
        except RecoveryError as error:
            index_offsets = {0: [], 1: []}
            errors.append({"source": base + ".idx", "error": str(error)})
        for region in (0, 1):
            remote_data = base + ".{}".format(region)
            if not adb.test("-r", remote_data):
                continue
            local_data, source_capture = capture_remote_source(adb, layout, remote_data, config)
            source_files.append(source_capture)
            if local_data is None:
                errors.append({"source": remote_data, "error": source_capture.get("error", "Capture failed")})
                continue
            if local_data.stat().st_size == 0:
                errors.append({"source": remote_data, "error": "Cache data file is empty"})
                continue
            try:
                with local_data.open("rb") as source:
                    with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
                        if index_header is None:
                            cache_records, statistics = salvage_blob_data(
                                mapped, index_offsets.get(region, []), config.max_cache_record_bytes
                            )
                        else:
                            expected = index_header["active_bytes"] if region == index_header["active_region"] else None
                            cache_records, statistics = parse_blob_data(
                                mapped, expected, config.max_cache_record_bytes
                            )
                        source_capture["statistics"] = statistics
                        for cache_record in cache_records:
                            selected, classification, confidence, path_present, media_present, indexed_path = classify_record(
                                adb, roots, media_index, cache_record, path_states
                            )
                            image = cache_record.image
                            observation = {
                                "source": "gallery_blob_cache",
                                "cache_path": remote_data,
                                "cache_region": region,
                                "active_region": bool(index_header is not None and region == index_header["active_region"]),
                                "blob_offset": cache_record.blob_offset,
                                "blob_key": "{:016x}".format(cache_record.blob_key),
                                "payload_length": cache_record.payload_length,
                                "reference_text": cache_record.reference_text,
                                "media_id": cache_record.media_id,
                                "original_path": cache_record.original_path,
                                "media_row_present": media_present,
                                "original_path_in_mediastore": indexed_path,
                                "original_path_present": path_present,
                                "classification": classification,
                                "confidence": confidence,
                                "format": image.format,
                                "width": image.width,
                                "height": image.height,
                                "encoded_size": image.end - image.offset,
                                "image_validation": image.validation,
                                "selected": selected,
                            }
                            observations.append(observation)
                            if not selected:
                                continue
                            if config.max_preview_candidates and len(records) >= config.max_preview_candidates:
                                truncated = True
                                continue
                            encoded_start = cache_record.blob_offset + GALLERY_BLOB_HEADER_SIZE + image.offset
                            encoded = bytes(mapped[encoded_start : encoded_start + image.end - image.offset])
                            digest, local_path = store_preview(layout, encoded, image, known_hashes)
                            recovered = dict(observation)
                            recovered.update({
                                "candidate_id": stable_id("{}:{}:{}".format(remote_data, cache_record.blob_offset, digest)),
                                "sha256": digest,
                                "local_path": local_path,
                            })
                            records.append(recovered)
            except (RecoveryError, OSError, ValueError) as error:
                errors.append({"source": remote_data, "error": str(error)})
    source_counts["gallery_cache_truncated"] = truncated
    return records, observations, source_files, errors, source_counts


def recover_classic_thumbnails(
    adb: AdbClient,
    layout: CaseLayout,
    media_index: MediaIndex,
    known_hashes: Dict[str, str],
    config: RecoveryConfig,
    remaining_candidates: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, str]], Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    source_files: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    truncated = False
    if config.classic_thumbnails or config.thumbdata:
        classic, thumbdata, discovery_error = discover_thumbnail_paths(adb, config)
        if not config.classic_thumbnails:
            classic = []
        if not config.thumbdata:
            thumbdata = []
    else:
        classic, thumbdata, discovery_error = [], [], ""
    source_counts = {
        "classic_thumbnail_count": len(classic),
        "orphan_classic_thumbnail_count": 0,
        "thumbdata_file_count": len(thumbdata),
    }
    if discovery_error:
        errors.append({"source": "thumbnail_discovery", "error": discovery_error})
    orphan_paths = [(path, media_id) for path, media_id in classic if media_id not in media_index.by_id]
    source_counts["orphan_classic_thumbnail_count"] = len(orphan_paths)
    if remaining_candidates == 0 and (orphan_paths or thumbdata):
        truncated = True
    for start in range(0, len(orphan_paths), config.thumbnail_batch_size):
        if remaining_candidates is not None and len(records) >= remaining_candidates:
            truncated = bool(orphan_paths[start:] or thumbdata)
            break
        batch = orphan_paths[start : start + config.thumbnail_batch_size]
        captured, error = adb.read_tar([path for path, _ in batch], config.transfer_timeout)
        if error:
            errors.append({
                "source": "classic_thumbnail_batch_{}".format(start // config.thumbnail_batch_size),
                "error": error,
            })
        for cache_path, media_id in batch:
            data = captured.get(cache_path)
            if data is None:
                continue
            if remaining_candidates is not None and len(records) >= remaining_candidates:
                truncated = True
                break
            images = [image for image in find_images(data) if image.offset == 0 and image.end <= len(data)]
            if not images:
                continue
            image = max(images, key=lambda value: value.end - value.offset)
            encoded = data[image.offset : image.end]
            digest, local_path = store_preview(layout, encoded, image, known_hashes)
            records.append({
                "candidate_id": stable_id(cache_path + ":" + digest),
                "source": "classic_thumbnail",
                "classification": "orphan_mediastore_id",
                "confidence": "medium",
                "media_id": media_id,
                "original_path": "",
                "cache_path": cache_path,
                "format": image.format,
                "width": image.width,
                "height": image.height,
                "encoded_size": len(encoded),
                "image_validation": image.validation,
                "sha256": digest,
                "local_path": local_path,
            })
    active_slots = {
        int(media_id) % config.thumbdata_slot_count
        for media_id in media_index.by_id
        if media_id.isdigit()
    }
    for remote_path in thumbdata:
        if remaining_candidates is not None and len(records) >= remaining_candidates:
            truncated = True
            break
        local_path, source_capture = capture_remote_source(adb, layout, remote_path, config)
        source_files.append(source_capture)
        if local_path is None or local_path.stat().st_size == 0:
            if local_path is None:
                errors.append({"source": remote_path, "error": source_capture.get("error", "Capture failed")})
            continue
        try:
            with local_path.open("rb") as source:
                with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
                    for image in find_images(mapped):
                        slot = image.offset // config.thumbdata_slot_size
                        record_offset = image.offset % config.thumbdata_slot_size
                        if (
                            slot >= config.thumbdata_slot_count
                            or record_offset > config.thumbdata_header_tolerance
                            or slot in active_slots
                        ):
                            continue
                        if remaining_candidates is not None and len(records) >= remaining_candidates:
                            truncated = True
                            break
                        encoded = bytes(mapped[image.offset : image.end])
                        digest, preview_path = store_preview(layout, encoded, image, known_hashes)
                        records.append({
                            "candidate_id": stable_id("{}:{}:{}".format(remote_path, image.offset, digest)),
                            "source": "mediastore_thumbdata",
                            "classification": "unmatched_thumbdata_slot",
                            "confidence": "low",
                            "media_id": "",
                            "original_path": "",
                            "cache_path": remote_path,
                            "cache_offset": image.offset,
                            "thumbdata_slot": slot,
                            "format": image.format,
                            "width": image.width,
                            "height": image.height,
                            "encoded_size": len(encoded),
                            "image_validation": image.validation,
                            "sha256": digest,
                            "local_path": preview_path,
                        })
        except (OSError, ValueError) as error:
            errors.append({"source": remote_path, "error": str(error)})
    source_counts["thumbnail_recovery_truncated"] = truncated
    return records, source_files, errors, source_counts


def recover(
    adb: AdbClient,
    layout: CaseLayout,
    roots: Sequence[str],
    media_index: MediaIndex,
    logger: logging.Logger,
    config: RecoveryConfig,
) -> Dict[str, Any]:
    known_hashes = hash_existing_previews(layout)
    if config.gallery_cache:
        blob_records, observations, blob_sources, blob_errors, blob_counts = recover_blob_caches(
            adb, layout, roots, media_index, logger, known_hashes, config
        )
    else:
        blob_records, observations, blob_sources, blob_errors = [], [], [], []
        blob_counts = {"gallery_cache_base_count": 0, "gallery_cache_truncated": False}
    if config.max_preview_candidates:
        remaining_candidates = max(0, config.max_preview_candidates - len(blob_records))
    else:
        remaining_candidates = None
    classic_records, classic_sources, classic_errors, classic_counts = recover_classic_thumbnails(
        adb, layout, media_index, known_hashes, config, remaining_candidates
    )
    records = blob_records + classic_records
    report = {
        "captured_at_utc": utc_now(),
        "strict_non_root": True,
        "device_write": False,
        "ui_automation": False,
        "mediastore_row_count": len(media_index.rows),
        **blob_counts,
        **classic_counts,
        "candidate_record_count": len(records),
        "truncated": bool(
            blob_counts["gallery_cache_truncated"]
            or classic_counts["thumbnail_recovery_truncated"]
        ),
        "unique_recovered_preview_count": len({record["local_path"] for record in records}),
        "records": records,
        "blob_observations": observations,
        "source_files": blob_sources + classic_sources,
        "source_errors": blob_errors + classic_errors,
        "interpretation": "Recovered files are readable previews from active cache files. A missing MediaStore ID or source path supports deletion status but does not constitute raw unallocated-block recovery.",
    }
    atomic_json(layout.recovery_metadata / "recovery.json", report)
    write_csv(
        layout.recovery_metadata / "recovery.csv",
        records,
        (
            "candidate_id",
            "source",
            "classification",
            "confidence",
            "media_id",
            "original_path",
            "cache_path",
            "format",
            "width",
            "height",
            "encoded_size",
            "sha256",
            "local_path",
        ),
    )
    logger.info("Deleted preview candidates recovered: %d", len(records))
    return report
