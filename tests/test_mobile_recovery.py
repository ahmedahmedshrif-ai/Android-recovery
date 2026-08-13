import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from mobile_recovery.adb import parse_devices
from mobile_recovery.cli import build_parser, command_line_overrides
from mobile_recovery.config import config_from_mapping, default_config, load_config, template_config, write_config
from mobile_recovery.errors import RecoveryError
from mobile_recovery.gallery_cache import hash_existing_previews, parse_blob_data, parse_index_header, parse_index_offsets, salvage_blob_data
from mobile_recovery.images import find_images
from mobile_recovery.media_store import parse_rows
from mobile_recovery.paths import canonical_path, normalize_shared_path
from mobile_recovery.settings import GALLERY_DATA_MAGIC, GALLERY_INDEX_MAGIC
from mobile_recovery.storage import create_case
from mobile_recovery.trash import classify_source, is_control_file, is_trash_path, media_item_uri, parse_trash_name


def make_png() -> bytes:
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr_payload = struct.pack(">IIBBBBB", 4, 3, 8, 2, 0, 0, 0)
    ihdr = struct.pack(">I", len(ihdr_payload)) + b"IHDR" + ihdr_payload
    ihdr += struct.pack(">I", zlib.crc32(ihdr[4:]) & 0xFFFFFFFF)
    iend = struct.pack(">I", 0) + b"IEND"
    iend += struct.pack(">I", zlib.crc32(iend[4:]) & 0xFFFFFFFF)
    return signature + ihdr + iend


class DeviceParsingTests(unittest.TestCase):
    def test_parses_authorized_and_unauthorized_devices(self):
        devices = parse_devices(
            "List of devices attached\n"
            "ABC device usb:1-1 model:Phone device:alpha\n"
            "DEF unauthorized usb:1-2\n"
        )
        self.assertEqual([item["serial"] for item in devices], ["ABC", "DEF"])
        self.assertEqual(devices[0]["model"], "Phone")


class CaseLayoutTests(unittest.TestCase):
    def test_creates_incrementing_complete_layout(self):
        with tempfile.TemporaryDirectory() as temporary:
            project_root = Path(temporary)
            first = create_case(project_root)
            second = create_case(project_root)
            self.assertEqual(first.root.name, "cases-01")
            self.assertEqual(second.root.name, "cases-02")
            self.assertTrue(first.trash_files.is_dir())
            self.assertTrue(first.trash_artifacts.is_dir())
            self.assertTrue(first.trash_metadata.is_dir())
            self.assertTrue(first.recovery_previews.is_dir())
            self.assertTrue(first.recovery_cache.is_dir())
            self.assertTrue(first.recovery_metadata.is_dir())

    def test_exact_case_name_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            project_root = Path(temporary)
            create_case(project_root, case_name="phone-a")
            with self.assertRaises(RecoveryError):
                create_case(project_root, case_name="phone-a")


class MediaStoreTests(unittest.TestCase):
    def test_preserves_commas_in_path_and_name(self):
        rows = parse_rows(
            "Row: 0 _id=12, _data=/storage/emulated/0/DCIM/a,b.jpg, "
            "_display_name=a,b.jpg, date_expires=1, is_trashed=1, "
            "mime_type=image/jpeg, _size=44\n"
        )
        self.assertEqual(rows[0]["_data"], "/storage/emulated/0/DCIM/a,b.jpg")
        self.assertEqual(rows[0]["_display_name"], "a,b.jpg")


class PathTests(unittest.TestCase):
    def test_canonicalizes_user_zero_storage(self):
        self.assertEqual(canonical_path("/storage/emulated/0/DCIM/a.jpg"), "/sdcard/DCIM/a.jpg")

    def test_rejects_escape_from_shared_root(self):
        with self.assertRaises(Exception):
            normalize_shared_path("/sdcard/../data/data/a", ["/sdcard"])


class TrashTests(unittest.TestCase):
    def test_detects_common_vendor_containers(self):
        paths = (
            "/sdcard/.trashBin/a.jpg",
            "/sdcard/.FileManagerRecycler/a.jpg_temp",
            "/sdcard/Pictures/Recently Deleted/a.jpg",
            "/sdcard/DCIM/.trashed-2000000000-a.jpg",
            "/sdcard/RecycleBin/a.jpg",
        )
        self.assertTrue(all(is_trash_path(path) for path in paths))
        self.assertEqual(classify_source(paths[1]), "file_manager_recycler")

    def test_separates_control_database(self):
        self.assertTrue(is_control_file("/sdcard/.trashBin/trash_bin.db-wal"))
        self.assertTrue(is_control_file("/sdcard/.trashBin_File/tran_bin_db"))
        self.assertTrue(is_control_file("/sdcard/.trashBin_File/tran_bin_db-shm"))
        self.assertFalse(is_control_file("/sdcard/.trashBin/photo.jpg"))

    def test_parses_mediastore_trash_name(self):
        parsed = parse_trash_name("/sdcard/DCIM/.trashed-2000000000-a.jpg")
        self.assertEqual(parsed["original_name"], "a.jpg")
        self.assertEqual(parsed["expires_epoch"], 2000000000)

    def test_builds_item_uri_without_losing_query_parameters(self):
        uri = media_item_uri("content://media/external/file?includeTrashed=1", "42")
        self.assertEqual(uri, "content://media/external/file/42?includeTrashed=1")


class ConfigurationTests(unittest.TestCase):
    def test_applies_mapping_and_resolves_relative_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = config_from_mapping(
                {"output_directory": "evidence", "max_preview_candidates": 12},
                relative_to=Path(temporary),
            )
            self.assertEqual(config.output_directory, (Path(temporary) / "evidence").resolve())
            self.assertEqual(config.max_preview_candidates, 12)

    def test_rejects_unknown_keys_and_unsafe_roots(self):
        with self.assertRaises(RecoveryError):
            config_from_mapping({"unknown": True})
        with self.assertRaises(RecoveryError):
            config_from_mapping({"storage_roots": ["/data"]})
        with self.assertRaises(RecoveryError):
            config_from_mapping({"media_columns": ["_id", "_data", "_display_name", "is_trashed", "_size;bad"]})
        with self.assertRaises(RecoveryError):
            config_from_mapping({"trash_directory_names": ["Trash*" ]})
        with self.assertRaises(RecoveryError):
            config_from_mapping({"acquire_trash": False, "recover_previews": False})

    def test_writes_and_loads_complete_configuration(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.json"
            write_config(path, default_config())
            loaded = load_config(path)
            self.assertEqual(loaded.to_dict(), default_config().to_dict())
            with self.assertRaises(RecoveryError):
                write_config(path, default_config())

    def test_template_keeps_portable_output_directory(self):
        self.assertEqual(template_config().to_dict()["output_directory"], ".")

    def test_cli_overrides_are_explicit(self):
        arguments = build_parser().parse_args(
            ["--trash-only", "--max-trash", "3", "--no-banner", "--serial", "ABC"]
        )
        overrides = command_line_overrides(arguments)
        self.assertEqual(overrides["max_trash_candidates"], 3)
        self.assertEqual(overrides["serial"], "ABC")
        self.assertTrue(overrides["acquire_trash"])
        self.assertFalse(overrides["recover_previews"])
        self.assertFalse(overrides["banner"])


class ImageTests(unittest.TestCase):
    def test_validates_png_dimensions(self):
        image = find_images(b"prefix" + make_png())[0]
        self.assertEqual((image.format, image.width, image.height), ("png", 4, 3))


class GalleryCacheTests(unittest.TestCase):
    def test_hashes_existing_previews(self):
        with tempfile.TemporaryDirectory() as temporary:
            layout = create_case(Path(temporary))
            preview = layout.recovery_previews / "sample.jpg"
            preview.write_bytes(b"sample")
            hashes = hash_existing_previews(layout)
            self.assertEqual(list(hashes.values()), ["recovery/previews/sample.jpg"])

    def test_parses_standard_header_and_offsets(self):
        fields = [GALLERY_INDEX_MAGIC, 2, 4096, 0, 1, 200, 3]
        header = struct.pack("<7I", *fields)
        header += struct.pack("<I", zlib.adler32(header) & 0xFFFFFFFF)
        table = struct.pack("<QI", 1, 4) + struct.pack("<QI", 0, 0)
        table += struct.pack("<QI", 2, 44) + struct.pack("<QI", 0, 0)
        data = header + table
        self.assertTrue(parse_index_header(data)["checksum_valid"])
        self.assertEqual(parse_index_offsets(data), {0: [4], 1: [44]})

    def test_parses_valid_blob_reference(self):
        prefix = "/local/image/item/77+/storage/emulated/0/DCIM/deleted.png+100+1".encode("utf-16le")
        payload = prefix + make_png()
        header = struct.pack("<QIII", 9, zlib.adler32(payload) & 0xFFFFFFFF, 4, len(payload))
        records, statistics = parse_blob_data(struct.pack("<I", GALLERY_DATA_MAGIC) + header + payload)
        self.assertEqual(statistics["checksum_valid_blob_count"], 1)
        self.assertEqual(records[0].media_id, "77")
        self.assertEqual(records[0].original_path, "/sdcard/DCIM/deleted.png")

    def test_salvages_oem_index_offset(self):
        prefix = "/local/image/item/88+1".encode("utf-16le")
        payload = prefix + make_png()
        position = 19
        header = struct.pack("<QIII", 7, zlib.adler32(payload) & 0xFFFFFFFF, position, len(payload))
        data = struct.pack("<I", GALLERY_DATA_MAGIC) + b"x" * (position - 4) + header + payload
        records, statistics = salvage_blob_data(data, [position])
        self.assertEqual(statistics["checksum_valid_blob_count"], 1)
        self.assertEqual(records[0].media_id, "88")


if __name__ == "__main__":
    unittest.main()
