import struct
import zlib
from typing import Any, List, Optional

from .models import ImageSpan


JPEG_SOF_MARKERS = {
    0xC0,
    0xC1,
    0xC2,
    0xC3,
    0xC5,
    0xC6,
    0xC7,
    0xC9,
    0xCA,
    0xCB,
    0xCD,
    0xCE,
    0xCF,
}


def unsigned_24_le(data: bytes, offset: int) -> int:
    return data[offset] | data[offset + 1] << 8 | data[offset + 2] << 16


def find_pngs(data: Any) -> List[ImageSpan]:
    signature = b"\x89PNG\r\n\x1a\n"
    images: List[ImageSpan] = []
    cursor = 0
    while True:
        start = data.find(signature, cursor)
        if start < 0:
            break
        cursor = start + 1
        position = start + len(signature)
        width: Optional[int] = None
        height: Optional[int] = None
        chunk_count = 0
        valid = True
        end: Optional[int] = None
        while position + 12 <= len(data):
            length = struct.unpack_from(">I", data, position)[0]
            chunk_type = data[position + 4 : position + 8]
            chunk_end = position + 12 + length
            if length > 128 * 1024 * 1024 or chunk_end > len(data):
                valid = False
                break
            payload = data[position + 8 : position + 8 + length]
            expected_crc = struct.unpack_from(">I", data, position + 8 + length)[0]
            actual_crc = zlib.crc32(payload, zlib.crc32(chunk_type)) & 0xFFFFFFFF
            if expected_crc != actual_crc:
                valid = False
                break
            if chunk_count == 0:
                if chunk_type != b"IHDR" or length != 13:
                    valid = False
                    break
                width, height = struct.unpack_from(">II", payload, 0)
                if not width or not height:
                    valid = False
                    break
            chunk_count += 1
            position = chunk_end
            if chunk_type == b"IEND":
                if length == 0:
                    end = chunk_end
                else:
                    valid = False
                break
        if valid and end is not None:
            images.append(ImageSpan("png", ".png", start, end, width, height, "png_chunks_crc"))
            cursor = end
    return images


def find_jpegs(data: Any) -> List[ImageSpan]:
    images: List[ImageSpan] = []
    cursor = 0
    while True:
        start = data.find(b"\xff\xd8\xff", cursor)
        if start < 0:
            break
        cursor = start + 1
        position = start + 2
        width: Optional[int] = None
        height: Optional[int] = None
        valid = True
        while position < len(data):
            if data[position] != 0xFF:
                valid = False
                break
            while position < len(data) and data[position] == 0xFF:
                position += 1
            if position >= len(data):
                valid = False
                break
            marker = data[position]
            position += 1
            if marker in (0xD9, 0xDA):
                break
            if marker == 0x00 or 0xD0 <= marker <= 0xD8 or marker == 0x01:
                continue
            if position + 2 > len(data):
                valid = False
                break
            segment_length = struct.unpack_from(">H", data, position)[0]
            if segment_length < 2 or position + segment_length > len(data):
                valid = False
                break
            if marker in JPEG_SOF_MARKERS and segment_length >= 7:
                height = struct.unpack_from(">H", data, position + 3)[0]
                width = struct.unpack_from(">H", data, position + 5)[0]
            position += segment_length
        end_marker = data.find(b"\xff\xd9", max(position, start + 3))
        if valid and end_marker >= 0 and width and height:
            end = end_marker + 2
            images.append(ImageSpan("jpeg", ".jpg", start, end, width, height, "jpeg_sof_eoi"))
            cursor = end
    return images


def find_webps(data: Any) -> List[ImageSpan]:
    images: List[ImageSpan] = []
    cursor = 0
    while True:
        start = data.find(b"RIFF", cursor)
        if start < 0:
            break
        cursor = start + 1
        if start + 20 > len(data) or data[start + 8 : start + 12] != b"WEBP":
            continue
        end = start + 8 + struct.unpack_from("<I", data, start + 4)[0]
        if end > len(data) or end <= start + 20:
            continue
        kind = data[start + 12 : start + 16]
        payload = start + 20
        width: Optional[int] = None
        height: Optional[int] = None
        if kind == b"VP8X" and payload + 10 <= end:
            width = unsigned_24_le(data, payload + 4) + 1
            height = unsigned_24_le(data, payload + 7) + 1
        elif kind == b"VP8L" and payload + 5 <= end and data[payload] == 0x2F:
            byte_1, byte_2, byte_3, byte_4 = data[payload + 1 : payload + 5]
            width = 1 + byte_1 + ((byte_2 & 0x3F) << 8)
            height = 1 + (byte_2 >> 6) + (byte_3 << 2) + ((byte_4 & 0x0F) << 10)
        elif kind == b"VP8 " and payload + 10 <= end and data[payload + 3 : payload + 6] == b"\x9d\x01\x2a":
            width = struct.unpack_from("<H", data, payload + 6)[0] & 0x3FFF
            height = struct.unpack_from("<H", data, payload + 8)[0] & 0x3FFF
        if width and height:
            images.append(ImageSpan("webp", ".webp", start, end, width, height, "webp_riff_dimensions"))
            cursor = end
    return images


def find_images(data: Any) -> List[ImageSpan]:
    images = find_pngs(data)
    images.extend(find_jpegs(data))
    images.extend(find_webps(data))
    return sorted(images, key=lambda image: (image.offset, image.end, image.format))
