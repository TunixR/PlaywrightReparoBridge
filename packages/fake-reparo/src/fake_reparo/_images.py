"""The size of an image, read from its header."""

from __future__ import annotations

type Size = tuple[int, int]
"""Width and height, in pixels."""


def size_of_image(media_type: str, data: bytes) -> Size | None:
    """The size of a `media_type` image, or None when `data` isn't one."""
    match media_type:
        case "image/jpeg":
            return _jpeg_size(data)
        case "image/png":
            return _png_size(data)
        case _:
            return None


def _jpeg_size(data: bytes) -> Size | None:
    """The size in a JPEG's start-of-frame header."""
    if data[:3] != b"\xff\xd8\xff":
        return None
    i = 2
    while i + 9 <= len(data) and data[i] == 0xFF:
        marker, length = data[i + 1], int.from_bytes(data[i + 2 : i + 4])
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height = int.from_bytes(data[i + 5 : i + 7])
            width = int.from_bytes(data[i + 7 : i + 9])
            return width, height
        i += 2 + length
    return None


def _png_size(data: bytes) -> Size | None:
    """The size in a PNG's IHDR, which is always its first chunk."""
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR" or len(data) < 24:
        return None
    return int.from_bytes(data[16:20]), int.from_bytes(data[20:24])
