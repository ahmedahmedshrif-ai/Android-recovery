import re
from typing import Any, Dict, List

from .adb import AdbClient
from .config import RecoveryConfig
from .errors import RecoveryError
from .paths import STORAGE_UUID_PATTERN
from .storage import utc_now


def parse_properties(text: str) -> Dict[str, str]:
    properties: Dict[str, str] = {}
    for line in text.splitlines():
        match = re.match(r"^\[([^]]+)\]: \[(.*)\]$", line)
        if match:
            properties[match.group(1)] = match.group(2)
    return properties


def parse_data_mount(text: str) -> Dict[str, Any]:
    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[1] == "/data":
            return {
                "device": fields[0],
                "mountpoint": fields[1],
                "filesystem": fields[2],
                "options": fields[3].split(","),
                "raw": line,
            }
    return {}


def discover_shared_roots(adb: AdbClient, config: RecoveryConfig) -> List[str]:
    if config.storage_roots:
        roots = [root for root in config.storage_roots if adb.test("-d", root) and adb.test("-r", root)]
        missing = sorted(set(config.storage_roots).difference(roots))
        if missing:
            raise RecoveryError("Configured storage roots are not readable: {}".format(", ".join(missing)))
        return roots
    roots: List[str] = []
    if adb.test("-d", "/sdcard") and adb.test("-r", "/sdcard"):
        roots.append("/sdcard")
    listing = adb.shell(["ls", "-1", "/storage"])
    if config.include_removable_storage and listing.returncode == 0:
        for value in listing.text().splitlines():
            name = value.strip()
            if not STORAGE_UUID_PATTERN.fullmatch(name):
                continue
            path = "/storage/" + name
            if adb.test("-d", path) and adb.test("-r", path):
                roots.append(path)
    if not roots:
        raise RecoveryError("No readable shared-storage volume was found")
    return roots


def audit_device(adb: AdbClient, connected_devices: List[Dict[str, str]], config: RecoveryConfig) -> Dict[str, Any]:
    properties = parse_properties(adb.shell(["getprop"], check=True, timeout=60).text())
    mounts = adb.shell(["cat", "/proc/mounts"], check=True, timeout=60).text()
    data_mount = parse_data_mount(mounts)
    identity = adb.shell(["id"], check=True).text().strip()
    volumes = adb.shell(["sm", "list-volumes", "all"]).text().strip()
    disk_usage = adb.shell(["df", "-k", "/data", "/sdcard"]).text().strip()
    roots = discover_shared_roots(adb, config)
    capabilities = {
        "shared_storage_readable": True,
        "app_private_directory_readable": adb.test("-r", "/data/data"),
        "raw_userdata_readable": adb.test("-r", "/dev/block/by-name/userdata"),
        "run_as_available": adb.test("-x", "/system/bin/run-as"),
    }
    encryption = {
        "state": properties.get("ro.crypto.state", ""),
        "type": properties.get("ro.crypto.type", ""),
        "metadata_enabled": properties.get("ro.crypto.metadata.enabled", ""),
        "metadata_encrypted": properties.get("ro.crypto.metadata.encrypted", ""),
        "metadata_method": properties.get("ro.crypto.volume.metadata.method", ""),
    }
    constraints: List[str] = []
    if not capabilities["raw_userdata_readable"]:
        constraints.append("The shell account cannot read the userdata block device")
    if encryption["type"] == "file":
        constraints.append("Userdata uses file-based encryption")
    if encryption["metadata_enabled"] == "true" or encryption["metadata_encrypted"] == "1":
        constraints.append("Metadata encryption is enabled")
    options = set(data_mount.get("options", []))
    if "discard" in options:
        constraints.append("The data filesystem is mounted with discard")
    if data_mount.get("filesystem") == "f2fs":
        constraints.append("F2FS background garbage collection may reclaim deleted blocks")
    return {
        "captured_at_utc": utc_now(),
        "strict_non_root": True,
        "device_write": False,
        "ui_automation": False,
        "connected_devices": connected_devices,
        "device": {
            "serial": adb.serial,
            "identity": identity,
            "manufacturer": properties.get("ro.product.manufacturer", ""),
            "model": properties.get("ro.product.model", ""),
            "device": properties.get("ro.product.device", ""),
            "android_release": properties.get("ro.build.version.release", ""),
            "sdk": properties.get("ro.build.version.sdk", ""),
            "security_patch": properties.get("ro.build.version.security_patch", ""),
            "build_fingerprint": properties.get("ro.build.fingerprint", ""),
            "build_type": properties.get("ro.build.type", ""),
            "verified_boot_state": properties.get("ro.boot.verifiedbootstate", ""),
        },
        "encryption": encryption,
        "data_mount": data_mount,
        "capabilities": capabilities,
        "shared_roots": roots,
        "volumes": volumes,
        "disk_usage": disk_usage,
        "raw_recovery_constraints": constraints,
        "mounts": mounts,
    }
