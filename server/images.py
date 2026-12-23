"""Upload validation and derivative generation.

Output matches the images already in optimized/ so new uploads are
indistinguishable from the originals that shipped with the site:

    optimized/full   max edge 1920, progressive JPEG, quality 82
    optimized/thumb  max edge  640, progressive JPEG, quality 70

(Measured off the existing files — every one of the 106 `full` images
matches Pillow's quality-82 quantization tables exactly, and 77 of the 82
roster thumbnails match quality 70.)

Everything here works on one image at a time and leans on libjpeg's DCT
scaling, so peak memory stays well under what a 32 MP source would
otherwise need.
"""

import io
import secrets
from pathlib import Path

from PIL import Image, ImageOps

# --------------------------------------------------------------------------- #
# Limits
# --------------------------------------------------------------------------- #
MAX_UPLOAD_BYTES = 40 * 1024 * 1024      # per file

# The largest original in this repo is 32.7 MP, so this leaves headroom
# while still refusing a decompression bomb. Worst-case RGB decode is
# ~150 MB, and JPEGs never get near that thanks to draft() below.
MAX_PIXELS = 50_000_000
MAX_EDGE = 15_000

# Refuse to even attempt a decode past this. Pillow's own bomb guard.
Image.MAX_IMAGE_PIXELS = MAX_PIXELS

FULL_EDGE = 1920
FULL_QUALITY = 82
THUMB_EDGE = 640
THUMB_QUALITY = 70

LOGO_EDGE = 512

# Magic numbers, checked against the actual bytes. The browser-supplied
# filename and Content-Type are never trusted.
SIGNATURES = (
    ("jpeg", lambda h: h[:3] == b"\xff\xd8\xff"),
    ("png", lambda h: h[:8] == b"\x89PNG\r\n\x1a\n"),
    ("webp", lambda h: h[:4] == b"RIFF" and h[8:12] == b"WEBP"),
)
ALLOWED = {"jpeg", "png", "webp"}


class UploadError(Exception):
    """Rejected upload. The message is shown to the operator verbatim."""


def sniff(head):
    for name, test in SIGNATURES:
        try:
            if test(head):
                return name
        except IndexError:
            continue
    return None


def _describe_rejection(head):
    """A specific reason beats 'unsupported file'."""
    stripped = head.lstrip()[:200].lower()
    if stripped.startswith(b"<?xml") or b"<svg" in stripped:
        return "SVG files are not accepted. Use a PNG or WebP logo instead."
    if head[:4] == b"%PDF":
        return "That is a PDF, not an image."
    if head[:2] == b"PK":
        return "That looks like a zip or document, not an image."
    if head[:4] in (b"\x00\x00\x00\x18", b"\x00\x00\x00\x20") and head[4:8] == b"ftyp":
        return "Video files are not accepted."
    if head[:2] == b"BM":
        return "BMP is not supported. Use JPEG, PNG or WebP."
    if head[:4] == b"II*\x00" or head[:4] == b"MM\x00*":
        return "TIFF is not supported. Use JPEG, PNG or WebP."
    if head[:4] == b"GIF8":
        return "GIF is not supported. Use JPEG, PNG or WebP."
    return "Unsupported file type. Use JPEG, PNG or WebP."


def read_upload(stream):
    """Pull the upload into memory, enforcing the size cap as we go.

    Returns the bytes. Reading in chunks means an oversized file is
    rejected without first buffering all of it.
    """
    buf = io.BytesIO()
    remaining = MAX_UPLOAD_BYTES + 1
    while remaining > 0:
        chunk = stream.read(min(1024 * 1024, remaining))
        if not chunk:
            break
        buf.write(chunk)
        remaining -= len(chunk)
    data = buf.getvalue()
    if not data:
        raise UploadError("The file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadError(
            f"File is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."
        )
    return data


def _open_verified(data):
    """Decode-check the bytes, then hand back a fresh, usable image."""
    kind = sniff(data[:32])
    if kind not in ALLOWED:
        raise UploadError(_describe_rejection(data[:256]))

    # verify() consumes the file object, so it gets its own handle.
    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
    except UploadError:
        raise
    except Exception:
        raise UploadError("That file is not a readable image, or it is damaged.")

    try:
        im = Image.open(io.BytesIO(data))
    except Exception:
        raise UploadError("That file is not a readable image, or it is damaged.")

    if im.format and im.format.lower() not in ALLOWED:
        im.close()
        raise UploadError(_describe_rejection(data[:256]))

    width, height = im.size
    if width <= 0 or height <= 0:
        im.close()
        raise UploadError("That image has no dimensions.")
    if max(width, height) > MAX_EDGE:
        im.close()
        raise UploadError(
            f"Image is {width}x{height}px. The longest side must be "
            f"{MAX_EDGE}px or less."
        )
    if width * height > MAX_PIXELS:
        im.close()
        raise UploadError(
            f"Image is {width * height / 1_000_000:.1f} megapixels. "
            f"The limit is {MAX_PIXELS // 1_000_000} MP."
        )
    return im, kind


def _scaled(im, max_edge):
    """Resize so the longest side is max_edge. Never upscales."""
    longest = max(im.size)
    if longest <= max_edge:
        return im.copy()
    ratio = max_edge / float(longest)
    size = (max(1, round(im.width * ratio)), max(1, round(im.height * ratio)))
    return im.resize(size, Image.LANCZOS)


def _strip(im):
    """Drop EXIF, GPS, ICC and anything else riding along in .info.

    Pillow copies these from info into the saved file, so clearing the
    dict is what actually keeps location data out of the output.
    """
    im.info = {}
    return im


def _save_jpeg(im, path, quality):
    _strip(im).save(
        path,
        "JPEG",
        quality=quality,
        progressive=True,
        optimize=True,
        subsampling="4:2:0",
    )


def random_name(suffix):
    return secrets.token_hex(16) + suffix


def process_photo(data, full_dir, thumb_dir):
    """Write the full and thumb derivatives. Returns the shared filename."""
    im, kind = _open_verified(data)
    try:
        # Let libjpeg downscale during decode — an 8-bit 32 MP JPEG never
        # has to exist in memory at full size just to produce a 1920px copy.
        if kind == "jpeg":
            im.draft("RGB", (FULL_EDGE, FULL_EDGE))

        im = ImageOps.exif_transpose(im) or im      # honour camera rotation
        if im.mode != "RGB":
            # Flatten transparency onto white rather than letting it go black.
            if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
                rgba = im.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.split()[-1])
                im = canvas
            else:
                im = im.convert("RGB")

        filename = random_name(".jpg")
        full = _scaled(im, FULL_EDGE)
        try:
            _save_jpeg(full, Path(full_dir) / filename, FULL_QUALITY)
            # Derive the thumbnail from the full copy: it is already small,
            # so this avoids decoding the source a second time.
            thumb = _scaled(full, THUMB_EDGE)
            try:
                _save_jpeg(thumb, Path(thumb_dir) / filename, THUMB_QUALITY)
            finally:
                thumb.close()
        finally:
            full.close()
        return filename
    finally:
        im.close()


def process_logo(data, logo_dir):
    """Logos keep their alpha channel, so they stay PNG.

    Flattening a logo onto white would put a white box behind it on the
    site's dark background.
    """
    im, _ = _open_verified(data)
    try:
        im = ImageOps.exif_transpose(im) or im
        im = im.convert("RGBA")
        filename = random_name(".png")
        small = _scaled(im, LOGO_EDGE)
        try:
            _strip(small).save(Path(logo_dir) / filename, "PNG", optimize=True)
        finally:
            small.close()
        return filename
    finally:
        im.close()
