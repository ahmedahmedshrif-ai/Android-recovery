import re
from typing import Dict, List, Sequence, Tuple

from .adb import AdbClient
from .config import RecoveryConfig
from .errors import RecoveryError
from .models import MediaIndex
from .paths import canonical_path
from .settings import DEFAULT_MEDIA_COLUMNS


ROW_PREFIX_PATTERN = re.compile(r"^Row:\s+\d+\s+")
def parse_rows(text: str, columns: Sequence[str] = DEFAULT_MEDIA_COLUMNS) -> List[Dict[str, str]]:
    field_pattern = re.compile(
        r"(?:^|,\s)(" + "|".join(re.escape(value) for value in columns) + r")="
    )
    rows: List[Dict[str, str]] = []
    for line in text.splitlines():
        payload = ROW_PREFIX_PATTERN.sub("", line, count=1)
        if payload == line:
            continue
        matches = list(field_pattern.finditer(payload))
        row: Dict[str, str] = {}
        for index, match in enumerate(matches):
            start = match.end()
            end = matches[index + 1].start() if index + 1 < len(matches) else len(payload)
            row[match.group(1)] = payload[start:end]
        if row:
            rows.append(row)
    return rows


def query(adb: AdbClient, config: RecoveryConfig, trashed_only: bool = False) -> Tuple[List[Dict[str, str]], str, str]:
    arguments = [
        "content",
        "query",
        "--user",
        str(config.user_id),
        "--uri",
        config.mediastore_uri,
        "--projection",
        ":".join(config.media_columns),
    ]
    if trashed_only:
        arguments.extend(["--where", "is_trashed=1"])
    result = adb.shell(arguments, timeout=config.query_timeout)
    rows = parse_rows(result.text(), config.media_columns) if result.returncode == 0 else []
    for row in rows:
        value = row.get("_data", "")
        if value not in ("", "null", "NULL"):
            row["_data"] = canonical_path(value)
    error = result.error_text().strip()
    if result.returncode != 0 and not error:
        error = result.text().strip() or "MediaStore query returned {}".format(result.returncode)
    return rows, result.text(), error


def build_index(adb: AdbClient, config: RecoveryConfig) -> MediaIndex:
    rows, raw, error = query(adb, config)
    if error and not rows:
        raise RecoveryError("MediaStore query failed: {}".format(error))
    by_id = {
        row["_id"]: row
        for row in rows
        if row.get("_id", "").isdigit()
    }
    paths = {
        row["_data"]
        for row in rows
        if row.get("_data", "") not in ("", "null", "NULL")
    }
    return MediaIndex(rows=rows, by_id=by_id, paths=paths, raw=raw)
