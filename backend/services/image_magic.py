"""Image magic-byte validation, shared by routers and worker jobs."""

from pathlib import Path

# Magic byte signatures for image file validation
IMAGE_MAGIC = {
    b"\xff\xd8\xff": {".jpg", ".jpeg"},  # JPEG
    b"\x89PNG\r\n\x1a\n": {".png"},  # PNG
    b"GIF87a": {".gif"},  # GIF87a
    b"GIF89a": {".gif"},  # GIF89a
    # AVIF/HEIC: ftyp box at bytes 4-7, handled by the special-case check below
}

# JPEG XL has two on-disk forms: a bare codestream and an ISO-BMFF container.
JXL_CODESTREAM_SIGNATURE = b"\xff\x0a"
JXL_CONTAINER_SIGNATURE = b"\x00\x00\x00\x0cJXL \r\n\x87\n"


def _is_jxl_header(header: bytes) -> bool:
    return header.startswith(JXL_CODESTREAM_SIGNATURE) or header.startswith(JXL_CONTAINER_SIGNATURE)


def is_jxl_file(path: Path) -> bool:
    """Return True if the file content is JPEG XL, whatever its extension says."""
    try:
        with open(path, "rb") as f:
            header = f.read(12)
    except OSError:
        return False
    return _is_jxl_header(header)


def sniff_raster_media_type(data: bytes) -> str | None:
    """Return the media type of a browser-displayable raster image, or None.

    Decided from content only, so an upstream cannot make a proxy serve HTML or SVG.
    """
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:12] in (b"ftypavif", b"ftypavis"):
        return "image/avif"
    return None


def validate_image_magic(file_path: Path) -> bool:
    """Validate that a file's content matches expected image magic bytes.

    Returns True if the file appears to be a valid image based on its
    magic bytes matching its file extension. Returns False for mismatches.
    """
    try:
        with open(file_path, "rb") as f:
            header = f.read(12)
    except OSError:
        return False

    if len(header) < 3:
        return False

    ext = file_path.suffix.lower()

    for magic, valid_exts in IMAGE_MAGIC.items():
        if header.startswith(magic):
            return ext in valid_exts

    # Special case: WebP needs RIFF + WEBP check
    if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return ext == ".webp"

    # Special case: AVIF/HEIC ftyp box (offset 4 = 'ftyp')
    if len(header) >= 8 and header[4:8] == b"ftyp":
        return ext in {".avif", ".heic"}

    # JPEG XL (checked after the others: the 2-byte codestream marker is weak)
    if _is_jxl_header(header):
        return ext == ".jxl"

    # Unknown magic — reject
    return False
