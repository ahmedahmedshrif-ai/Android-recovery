from __future__ import annotations

import io
import os
import re
import shlex
import subprocess
import tarfile
import threading
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .errors import RecoveryError, SafetyError
from .models import CommandResult
from .paths import canonical_path, device_path
from .settings import DEFAULT_COMMAND_TIMEOUT, SHELL_UID


class AdbClient:
    def __init__(self, executable: str, serial: str, timeout: int = DEFAULT_COMMAND_TIMEOUT):
        self.executable = executable
        self.serial = serial
        self.timeout = timeout

    @property
    def prefix(self) -> List[str]:
        return [self.executable, "-s", self.serial]

    def run(
        self,
        arguments: Sequence[str],
        check: bool = False,
        timeout: Optional[int] = None,
    ) -> CommandResult:
        argv = self.prefix + list(arguments)
        try:
            process = subprocess.run(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout or self.timeout,
                check=False,
            )
        except FileNotFoundError as error:
            raise RecoveryError("ADB executable was not found: {}".format(self.executable)) from error
        except OSError as error:
            raise RecoveryError("ADB could not be started: {}".format(error)) from error
        except subprocess.TimeoutExpired as error:
            raise RecoveryError("ADB command timed out: {}".format(" ".join(argv))) from error
        result = CommandResult(argv, process.returncode, process.stdout, process.stderr)
        if check and result.returncode != 0:
            detail = result.error_text().strip() or result.text().strip()
            raise RecoveryError("ADB command failed: {}".format(detail or result.returncode))
        return result

    def shell(
        self,
        arguments: Sequence[str],
        check: bool = False,
        timeout: Optional[int] = None,
    ) -> CommandResult:
        return self.run(["shell"] + list(arguments), check=check, timeout=timeout)

    def exec_out(
        self,
        arguments: Sequence[str],
        check: bool = False,
        timeout: Optional[int] = None,
    ) -> CommandResult:
        return self.run(["exec-out"] + list(arguments), check=check, timeout=timeout)

    def test(self, *arguments: str) -> bool:
        return self.shell(["test"] + list(arguments)).returncode == 0

    def require_shell_uid(self) -> int:
        result = self.shell(["id", "-u"], check=True)
        value = result.text().strip()
        if not value.isdigit():
            identity = self.shell(["id"], check=True).text()
            match = re.search(r"uid=(\d+)", identity)
            value = match.group(1) if match else ""
        if value != str(SHELL_UID):
            raise SafetyError("ADB shell UID must be 2000; received {}".format(value or "unknown"))
        return int(value)

    def stream_file(self, remote_path: str, destination: Path, timeout: int) -> Tuple[bool, str]:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".partial")
        if temporary.exists():
            temporary.unlink()
        command = "cat {}".format(shlex.quote(device_path(remote_path)))
        try:
            process = subprocess.Popen(
                self.prefix + ["exec-out", "sh", "-c", command],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as error:
            return False, "Transfer could not start: {}".format(error)
        assert process.stdout is not None
        assert process.stderr is not None
        error_blocks: List[bytes] = []

        def drain_stderr() -> None:
            while True:
                block = process.stderr.read(64 * 1024)
                if not block:
                    break
                error_blocks.append(block)

        error_reader = threading.Thread(target=drain_stderr, daemon=True)
        error_reader.start()
        try:
            with temporary.open("wb") as handle:
                while True:
                    block = process.stdout.read(1024 * 1024)
                    if not block:
                        break
                    handle.write(block)
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            error_reader.join()
            if temporary.exists():
                temporary.unlink()
            return False, "Transfer timed out"
        error_reader.join()
        stderr = b"".join(error_blocks)
        if process.returncode != 0:
            if temporary.exists():
                temporary.unlink()
            return False, stderr.decode("utf-8", "replace").strip() or "Transfer failed"
        os.replace(str(temporary), str(destination))
        return True, ""

    def stream_content(self, uri: str, destination: Path, timeout: int, user_id: int = 0) -> Tuple[bool, str]:
        if not re.fullmatch(r"content://media/[A-Za-z0-9_./?=&%+-]+", uri):
            return False, "Content URI failed validation"
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".partial")
        if temporary.exists():
            temporary.unlink()
        try:
            process = subprocess.Popen(
                self.prefix + ["exec-out", "content", "read", "--user", str(user_id), "--uri", uri],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as error:
            return False, "Content transfer could not start: {}".format(error)
        assert process.stdout is not None
        assert process.stderr is not None
        error_blocks: List[bytes] = []

        def drain_stderr() -> None:
            while True:
                block = process.stderr.read(64 * 1024)
                if not block:
                    break
                error_blocks.append(block)

        error_reader = threading.Thread(target=drain_stderr, daemon=True)
        error_reader.start()
        try:
            with temporary.open("wb") as handle:
                while True:
                    block = process.stdout.read(1024 * 1024)
                    if not block:
                        break
                    handle.write(block)
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            error_reader.join()
            if temporary.exists():
                temporary.unlink()
            return False, "Content transfer timed out"
        error_reader.join()
        stderr = b"".join(error_blocks)
        if process.returncode != 0:
            if temporary.exists():
                temporary.unlink()
            return False, stderr.decode("utf-8", "replace").strip() or "Content transfer failed"
        os.replace(str(temporary), str(destination))
        return True, ""

    def read_tar(self, remote_paths: Sequence[str], timeout: int) -> Tuple[Dict[str, bytes], str]:
        if not remote_paths:
            return {}, ""
        command = "tar -cf - {} 2>/dev/null".format(
            " ".join(shlex.quote(device_path(path)) for path in remote_paths)
        )
        result = self.exec_out(["sh", "-c", command], timeout=timeout)
        files: Dict[str, bytes] = {}
        try:
            with tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r:*") as archive:
                for member in archive:
                    if not member.isfile():
                        continue
                    source = archive.extractfile(member)
                    if source is None:
                        continue
                    archive_path = "/" + member.name.lstrip("/")
                    files[canonical_path(archive_path)] = source.read()
        except tarfile.TarError as error:
            return files, str(error)
        detail = result.error_text().strip()
        if result.returncode != 0 and not detail:
            detail = "Remote tar returned {}".format(result.returncode)
        return files, detail

    def stat_size(self, remote_path: str) -> Optional[int]:
        result = self.shell(["stat", "-c", "%s", device_path(remote_path)])
        value = result.text().strip()
        return int(value) if result.returncode == 0 and value.isdigit() else None


def parse_devices(output: str) -> List[Dict[str, str]]:
    devices: List[Dict[str, str]] = []
    for line in output.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 2:
            continue
        device = {"serial": fields[0], "state": fields[1], "description": line.strip()}
        for field in fields[2:]:
            if ":" in field:
                key, value = field.split(":", 1)
                device[key] = value
        devices.append(device)
    return devices


def connect_device(
    executable: str = "adb",
    serial: Optional[str] = None,
    timeout: int = DEFAULT_COMMAND_TIMEOUT,
) -> Tuple[AdbClient, List[Dict[str, str]]]:
    try:
        process = subprocess.run(
            [executable, "devices", "-l"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as error:
        raise RecoveryError("ADB executable was not found: {}".format(executable)) from error
    except OSError as error:
        raise RecoveryError("ADB could not be started: {}".format(error)) from error
    except subprocess.TimeoutExpired as error:
        raise RecoveryError("ADB device query timed out") from error
    if process.returncode != 0:
        raise RecoveryError(process.stderr.decode("utf-8", "replace").strip() or "ADB device query failed")
    devices = parse_devices(process.stdout.decode("utf-8", "replace"))
    ready = [device for device in devices if device["state"] == "device"]
    if serial is not None:
        selected = [device for device in ready if device["serial"] == serial]
        if not selected:
            states = ", ".join("{} ({})".format(item["serial"], item["state"]) for item in devices)
            raise RecoveryError("Requested device is not authorized: {}{}".format(serial, ": " + states if states else ""))
        ready = selected
    if not ready:
        states = ", ".join("{} ({})".format(item["serial"], item["state"]) for item in devices)
        raise RecoveryError("No authorized ADB device is available{}".format(": " + states if states else ""))
    if len(ready) > 1:
        raise RecoveryError("Multiple authorized ADB devices are connected: {}".format(", ".join(item["serial"] for item in ready)))
    client = AdbClient(executable, ready[0]["serial"], timeout=timeout)
    client.require_shell_uid()
    return client, devices
