import re
import subprocess
from io import BytesIO

from PIL import Image, ImageChops, ImageFilter


def scan_rotation(image: bytes, executable: str | None, previous: int) -> int:
    if not executable:
        return previous
    try:
        output = subprocess.run(
            [executable, "stdin", "stdout", "--psm", "0"],
            input=image, capture_output=True, timeout=4, check=True,
        ).stdout.decode("ascii", errors="ignore")
    except (OSError, subprocess.SubprocessError):
        return previous
    orientation = re.search(r"^Rotate: (0|90|180|270)$", output, re.MULTILINE)
    confidence = re.search(r"^Orientation confidence: (\d+(?:\.\d+)?)$", output, re.MULTILINE)
    if orientation and confidence and float(confidence[1]) >= 3:
        return int(orientation[1])
    return previous


def png(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format="PNG", compress_level=1)
    return buffer.getvalue()


def rotate_scan(image: bytes, rotation: int) -> bytes:
    if not rotation:
        return image
    with Image.open(BytesIO(image)) as page, page.rotate(-rotation, expand=True) as oriented:
        return png(oriented)


def compact_numeric_grid(page: Image.Image) -> bool:
    """Recognize short-width ruled tables that can stay in a single OCR image."""
    ink = page.convert("L").point([255] * 165 + [0] * 91).filter(ImageFilter.MaxFilter(5))
    vertical = ink
    for shift in (5, 11, 23, 41, 67):
        vertical = ImageChops.darker(vertical, ImageChops.offset(ink, 0, shift))
    profile = vertical.resize((page.width, 1), Image.Resampling.BOX).get_flattened_data()
    rules = [match for match in re.finditer(r"1+", "".join("1" if ink >= 60 else "0" for ink in profile))
             if page.width * 0.012 < match.start() < page.width * 0.988 and 1 <= len(match[0]) < 28]
    return len(rules) == 9 and rules[-1].start() - rules[0].start() > page.width * 0.55


def table_strips(image: bytes) -> list[bytes]:
    """Split dense scans on printed horizontal rules to preserve complete OCR rows."""
    with Image.open(BytesIO(image)) as page:
        width, height = page.size
        if width < 650 or height < 500:
            return [image]
        with page.crop((width // 12, 0, width * 11 // 12, height)) as body:
            profile = body.convert("L").point([255] * 155 + [0] * 101).resize((1, height), Image.Resampling.BOX)
        rules = []
        for row, ink in enumerate(profile.get_flattened_data()):
            if ink >= 145 and (not rules or row - rules[-1] > max(5, width // 170)):
                rules.append(row)
        if len(rules) < 26 or (len(rules) <= 45 and compact_numeric_grid(page)):
            return [image]
        parts = min(3, (len(rules) + 17) // 18)
        bounds = [0, *(rules[len(rules) * part // parts] for part in range(1, parts)), height]
        return [png(page.crop((0, top, width, bottom))) for top, bottom in zip(bounds, bounds[1:])]
