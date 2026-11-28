"""Pull the burned-in captions out of a tutorial video, so its steps can be read like a transcript.

ffmpeg samples the video (one frame a second by default), crops the strip where captions sit and
streams the strips into Python. A strip is kept when its white caption text differs from the last
kept one; strips with no text reset that, so a caption shown again later counts again. The kept
strips are stacked into tall sheets with their times, plus a markdown index that becomes the start
of the build's step log.
"""

import subprocess
import time as clock_time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Sequence

from PIL import Image, ImageChops, ImageDraw

from mcbuild.video import VideoError, VideoInfo, _tool, _video_path, _window, clock

DEFAULT_BOX = (0.08, 0.80, 0.92, 0.97)  # left, top, right, bottom of the caption strip (fractions)
STRIP_WIDTH = 1100              # strips are scaled to this width
WHITE = 225                     # every channel above this counts as caption text
MIN_LIT_SHARE = 0.0015          # a strip with less text than this share of its area has no caption
CHANGE_SHARE = 0.35             # text that moved by less than this share of itself is the same caption
PER_SHEET = 28                  # strips per sheet
MARGIN = 90                     # left margin for the time label
CAPTION_TIMEOUT = 3600          # seconds for reading a whole video
MAX_RATE = 10.0
EXAMPLE_TIMES = 6               # caption times shown in the index's example frames command


@dataclass(frozen=True)
class CaptionStrip:
    time: float           # seconds from the start of the video
    image: Image.Image    # the cropped caption strip


def text_mask(image: Image.Image) -> Image.Image:
    """White caption text: 255 where every channel is very bright, else 0."""
    channels = [band.point(lambda value: 255 if value > WHITE else 0) for band in image.convert("RGB").split()]
    return ImageChops.darker(ImageChops.darker(channels[0], channels[1]), channels[2])


def _lit(mask: Image.Image) -> int:
    return mask.histogram()[255]


def keep_changes(strips: Iterable[CaptionStrip]) -> list[CaptionStrip]:
    """The first strip of every caption shown; a strip with no text ends the caption before it."""
    kept: list[CaptionStrip] = []
    last_mask = None
    for strip in strips:
        mask = text_mask(strip.image)
        lit = _lit(mask)
        if lit < MIN_LIT_SHARE * mask.width * mask.height:
            last_mask = None
            continue
        if last_mask is not None and _lit(ImageChops.difference(mask, last_mask)) < CHANGE_SHARE * lit:
            continue
        last_mask = mask
        kept.append(strip)
    return kept


def check_box(box: Sequence[float]) -> tuple[float, float, float, float]:
    left, top, right, bottom = (float(value) for value in box)
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise VideoError("--box is LEFT TOP RIGHT BOTTOM as fractions of the picture, left < right and top < bottom")
    return left, top, right, bottom


def sample_strips(path: Path, info: VideoInfo, box: Sequence[float] = DEFAULT_BOX, rate: float = 1.0,
                  start: float | None = None, end: float | None = None) -> Iterator[CaptionStrip]:
    """Caption strips ``rate`` times a second over the time range, streamed one at a time."""
    if not 0 < rate <= MAX_RATE:
        raise VideoError(f"--rate must be above 0 and at most {MAX_RATE:g} samples a second")
    left, top, right, bottom = check_box(box)
    first, last = _window(info, start, end)
    crop_w = max(2, round((right - left) * info.width))
    crop_h = max(2, round((bottom - top) * info.height))
    strip_h = max(2, round(crop_h * STRIP_WIDTH / crop_w))
    filters = (f"fps={rate:g},scale={info.width}:{info.height},setsar=1,"
               f"crop={crop_w}:{crop_h}:{round(left * info.width)}:{round(top * info.height)},"
               f"scale={STRIP_WIDTH}:{strip_h}")
    command = [_tool("ffmpeg"), "-v", "error", "-ss", f"{first:.3f}", "-t", f"{last - first:.3f}",
               "-i", str(_video_path(path)), "-vf", filters, "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
    size = STRIP_WIDTH * strip_h * 3
    began = clock_time.monotonic()
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    count = 0
    try:
        while True:
            data = process.stdout.read(size)
            if len(data) < size:
                break
            if clock_time.monotonic() - began > CAPTION_TIMEOUT:
                raise VideoError(f"reading captions took over {CAPTION_TIMEOUT} s; try a shorter --start/--end range")
            yield CaptionStrip(round(first + (count + 0.5) / rate, 3),
                               Image.frombytes("RGB", (STRIP_WIDTH, strip_h), data))
            count += 1
    finally:
        process.kill()
        process.wait()
    if count == 0:
        raise VideoError(f"ffmpeg returned no frames from {path} between {first:g} and {last:g} s")


def caption_sheets(captions: Sequence[CaptionStrip], per_sheet: int = PER_SHEET) -> list[Image.Image]:
    """Strips stacked ``per_sheet`` to a sheet, each with its time in the left margin."""
    if per_sheet < 1:
        raise VideoError("--per-sheet must be at least 1")
    sheets = []
    for start in range(0, len(captions), per_sheet):
        chunk = captions[start:start + per_sheet]
        width = max(strip.image.width for strip in chunk) + MARGIN
        height = sum(strip.image.height for strip in chunk)
        sheet = Image.new("RGB", (width, height), (0, 0, 0))
        draw = ImageDraw.Draw(sheet)
        y = 0
        for strip in chunk:
            sheet.paste(strip.image, (MARGIN, y))
            draw.text((6, y + strip.image.height // 2 - 6), clock(strip.time), fill=(255, 255, 0))
            y += strip.image.height
        sheets.append(sheet)
    return sheets


def captions_markdown(captions: Sequence[CaptionStrip], sheet_names: Sequence[str], per_sheet: int,
                      video: str) -> str:
    """An index of the captions that starts the build's step log: fill in each caption's words and
    what it builds while reading the sheets."""
    times = " ".join(clock(strip.time) for strip in captions[:EXAMPLE_TIMES])
    source = f'"{video}"' if " " in video else video
    lines = [
        f"# Captions in {video}",
        "",
        f"{len(captions)} captions. Read each sheet, write the caption's words and the step it describes",
        "(bright white blocks in the picture can show up as rows with no words: drop those), then pull",
        "full-size frames of each step's moments, for example:",
        "",
        "```powershell",
        f".\\.venv\\Scripts\\python.exe -m mcbuild frames {source} --at {times}",
        "```",
        "",
        "| time | sheet | caption | what it builds (blocks, counts) |",
        "|---|---|---|---|",
    ]
    for index, strip in enumerate(captions):
        sheet = sheet_names[index // per_sheet] if index // per_sheet < len(sheet_names) else "?"
        lines.append(f"| {clock(strip.time)} | {sheet} row {index % per_sheet + 1} |  |  |")
    return "\n".join(lines) + "\n"
