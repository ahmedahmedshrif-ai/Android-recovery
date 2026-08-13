import argparse
import json
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from . import VERSION
from .banner import print_banner
from .config import RecoveryConfig, config_from_mapping, default_config, load_config, template_config, write_config
from .errors import RecoveryError
from .log_setup import console_logger
from .workflow import execute


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="android-recovery",
        description="Read-only Android Trash acquisition and deleted-preview recovery over ADB.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    parser.add_argument("--config", type=Path, help="load settings from a JSON file")
    parser.add_argument("--init-config", type=Path, metavar="PATH", help="write a complete configuration template and exit")
    parser.add_argument("--show-config", action="store_true", help="print the effective configuration and exit")
    parser.add_argument("--adb", dest="adb_path", metavar="PATH", help="ADB executable path or command name")
    parser.add_argument("--serial", metavar="SERIAL", help="select a device when more than one is connected")
    parser.add_argument("--output", dest="output_directory", type=Path, metavar="DIR", help="parent directory for case folders")
    parser.add_argument("--case-name", metavar="NAME", help="use an exact case directory name")
    parser.add_argument("--case-prefix", metavar="TEXT", help="prefix for automatically numbered cases")
    parser.add_argument("--user-id", type=int, metavar="ID", help="Android user ID used for MediaStore queries")
    parser.add_argument("--command-timeout", type=int, metavar="SECONDS", help="default ADB command timeout")
    parser.add_argument("--query-timeout", type=int, metavar="SECONDS", help="MediaStore query timeout")
    parser.add_argument("--scan-timeout", type=int, metavar="SECONDS", help="filesystem discovery timeout")
    parser.add_argument("--transfer-timeout", type=int, metavar="SECONDS", help="individual file transfer timeout")
    parser.add_argument("--max-trash", dest="max_trash_candidates", type=int, metavar="COUNT", help="maximum Trash candidates; zero is unlimited")
    parser.add_argument("--max-previews", dest="max_preview_candidates", type=int, metavar="COUNT", help="maximum recovered previews; zero is unlimited")
    parser.add_argument("--max-cache-record-mib", dest="max_cache_record_mib", type=int, metavar="MIB", help="largest accepted Gallery cache record")
    parser.add_argument("--storage-root", dest="storage_roots", action="append", metavar="PATH", help="shared-storage root; repeat for multiple volumes")
    parser.add_argument("--trash-only", action="store_true", help="acquire Trash and skip preview recovery")
    parser.add_argument("--previews-only", action="store_true", help="recover deleted previews and skip Trash acquisition")
    parser.add_argument("--no-mediastore-trash", action="store_true", help="skip MediaStore Trash records")
    parser.add_argument("--no-filesystem-trash", action="store_true", help="skip filesystem Trash discovery")
    parser.add_argument("--no-trash-artifacts", action="store_true", help="skip Trash databases and marker files")
    parser.add_argument("--no-gallery-cache", action="store_true", help="skip Gallery BlobCache recovery")
    parser.add_argument("--no-classic-thumbnails", action="store_true", help="skip ID-named thumbnail recovery")
    parser.add_argument("--no-thumbdata", action="store_true", help="skip legacy thumbdata recovery")
    parser.add_argument("--no-removable-storage", action="store_true", help="scan internal shared storage only")
    parser.add_argument("--continue-on-error", action="store_true", help="return success after recoverable stage errors")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), help="console and case log level")
    parser.add_argument("--no-banner", action="store_true", help="hide the startup banner")
    return parser


def command_line_overrides(arguments: argparse.Namespace) -> Dict[str, Any]:
    direct = (
        "adb_path",
        "serial",
        "output_directory",
        "case_name",
        "case_prefix",
        "user_id",
        "command_timeout",
        "query_timeout",
        "scan_timeout",
        "transfer_timeout",
        "max_trash_candidates",
        "max_preview_candidates",
        "max_cache_record_mib",
        "log_level",
    )
    overrides = {
        name: getattr(arguments, name)
        for name in direct
        if getattr(arguments, name) is not None
    }
    if arguments.storage_roots:
        overrides["storage_roots"] = arguments.storage_roots
    flags = {
        "no_mediastore_trash": ("mediastore_trash", False),
        "no_filesystem_trash": ("filesystem_trash", False),
        "no_trash_artifacts": ("trash_artifacts", False),
        "no_gallery_cache": ("gallery_cache", False),
        "no_classic_thumbnails": ("classic_thumbnails", False),
        "no_thumbdata": ("thumbdata", False),
        "no_removable_storage": ("include_removable_storage", False),
        "continue_on_error": ("fail_on_stage_error", False),
        "no_banner": ("banner", False),
    }
    for argument_name, (config_name, value) in flags.items():
        if getattr(arguments, argument_name):
            overrides[config_name] = value
    if arguments.trash_only:
        overrides["acquire_trash"] = True
        overrides["recover_previews"] = False
    if arguments.previews_only:
        overrides["acquire_trash"] = False
        overrides["recover_previews"] = True
    return overrides


def resolve_config(arguments: argparse.Namespace) -> RecoveryConfig:
    config = load_config(arguments.config) if arguments.config else default_config()
    overrides = command_line_overrides(arguments)
    return config_from_mapping(overrides, base=config) if overrides else config


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    if arguments.trash_only and arguments.previews_only:
        parser.error("--trash-only and --previews-only cannot be used together")
    if arguments.init_config and arguments.show_config:
        parser.error("--init-config and --show-config cannot be used together")
    try:
        if arguments.init_config:
            overrides = command_line_overrides(arguments)
            if arguments.config:
                template = resolve_config(arguments)
            elif overrides:
                template = config_from_mapping(
                    overrides,
                    base=template_config(),
                    resolve_output=False,
                )
            else:
                template = template_config()
            destination = write_config(arguments.init_config, template)
            print("Configuration written: {}".format(destination))
            return 0
        config = resolve_config(arguments)
        if arguments.show_config:
            print(json.dumps(config.to_dict(), indent=2, sort_keys=True))
            return 0
        if config.banner:
            print_banner()
        execute(config)
        return 0
    except RecoveryError as error:
        console_logger().error("%s", error)
        return 1
    except KeyboardInterrupt:
        console_logger().error("Interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
