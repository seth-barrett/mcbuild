"""Pull the useful frames out of a build video, so a video can be read like screenshots.

ffmpeg (which must be installed) samples small frames evenly across the video and
streams them straight into Python. Each frame is scored for sharpness (motion
blur and fades score low) and given a tiny signature for telling views apart.
The picked frames are the sharpest one plus those least like the frames already
picked, so an orbit around a build gives several different angles rather than
the same view many times. They are saved at full size beside a contact sheet of
every sampled frame, which shows the whole video at a glance.
"""

import json
import math
import shutil
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Sequence

from PIL import Image, ImageDraw, ImageFilter, ImageStat

ANALYSIS_HEIGHT = 180           # sampled frames are scaled to this height for scoring...
ANALYSIS_WIDTH = 640            # ...and no wider than this, so very wide videos stay small in memory
SIGNATURE_SIZE = (16, 9)        # tiny greyscale thumbnail used to compare views
CUT_DIFFERENCE = 38.0           # mean signature change between neighbouring samples that marks a cut
SHARP_SHARE = 0.6               # frames below this share of the median sharpness are not picked
MAX_SAMPLES = 400
FALLBACK_SECONDS = 1.0          # a window too short for one sample looks back this far for a frame
FALLBACK_FRAMES = 240           # ...reading at most this many frames (one second at 240 fps)
MAX_PICKS = 40
THUMB_HEIGHT = 120
SHEET_COLUMNS = 6
PROBE_TIMEOUT = 60              # seconds
SAMPLE_TIMEOUT = 600
FRAME_TIMEOUT = 120
STEP_TILE_WIDTH = 960           # each frame's width on a step sheet (two across)
STEP_PER_SHEET = 4              # frames per step sheet
STEP_LABEL_BOX = (60, 16)       # dark box behind each frame's time label
INSTALL_HINT ="install ffmpeg (for example: winget install Gyan.FFmpeg) and try again"


class VideoError(Exception):
    """Raised when a video cannot be read."""


@dataclass(frozen=True)
class VideoInfo:
    duration: float  # seconds
    width: int
    height: int


@dataclass(frozen=True)
class Frame:
    time: float               # seconds from the start of the video
    image: Image.Image        # the small sampled frame
    sharpness: float
    signature: tuple[int, ...]
    shot: int = 0             # which continuous shot (between cuts) it belongs to
    part: int = 0             # which video of a build shown in several parts (0 = the first)


def _tool(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise VideoError(f"{name} was not found; {INSTALL_HINT}")
    return found


def _video_path(path: Path) -> Path:
    if not path.is_file():
        raise VideoError(f"no video file at {path}")
    return path.resolve()


def _seconds(text: object) -> float | None:
    """'12.5' or a '00:01:02.500000000' tag as seconds; None when missing or unreadable."""
    if text is None:
        return None
    try:
        parts = [float(part) for part in str(text).split(":")]
    except ValueError:
        return None
    value = 0.0
    for part in parts:
        value = value * 60 + part
    return value if math.isfinite(value) and value > 0 else None


def _duration(data: dict, stream: dict) -> float:
    for found in (data.get("format", {}).get("duration"), stream.get("duration"),
                  stream.get("tags", {}).get("DURATION")):
        seconds = _seconds(found)
        if seconds is not None:
            return seconds
    raise VideoError("the video does not say how long it is (no duration in its container or stream)")


def _display_size(stream: dict) -> tuple[int, int]:
    """The size the video is shown at: stretched by its pixel shape and turned by its rotation tag,
    which is how ffmpeg hands frames back."""
    width, height = int(stream["width"]), int(stream["height"])
    aspect = str(stream.get("sample_aspect_ratio", "1:1"))
    try:
        across, down = (float(part) for part in aspect.split(":"))
        if across > 0 and down > 0:
            width = max(1, round(width * across / down))
    except ValueError:
        pass
    rotations = [stream.get("tags", {}).get("rotate")]
    rotations += [entry.get("rotation") for entry in stream.get("side_data_list", []) if isinstance(entry, dict)]
    for rotation in rotations:
        try:
            if rotation is not None and abs(round(float(rotation))) % 180 == 90:
                return height, width
        except (TypeError, ValueError):
            continue
    return width, height


def probe(path: Path) -> VideoInfo:
    """The video's length and the size it is shown at, from ffprobe."""
    command = [_tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=width,height,duration,sample_aspect_ratio:stream_tags=DURATION,rotate:"
               "stream_side_data=rotation:format=duration", "-of", "json", str(_video_path(path))]
    try:
        result = subprocess.run(command, capture_output=True, timeout=PROBE_TIMEOUT, check=False)
    except subprocess.TimeoutExpired as error:
        raise VideoError(f"ffprobe took over {PROBE_TIMEOUT} s on {path}") from error
    detail = result.stderr.decode("utf-8", "replace").strip()[:200]
    if result.returncode != 0:
        raise VideoError(f"{path} does not look like a video ({detail or 'ffprobe could not read it'})")
    try:
        data = json.loads(result.stdout or b"{}")
        streams = data.get("streams") or []
    except ValueError as error:
        raise VideoError(f"{path} does not look like a video ({detail or error})") from error
    if not streams:
        raise VideoError(f"{path} has no video picture in it ({detail or 'no video stream found'})")
    try:
        width, height = _display_size(streams[0])
    except (KeyError, TypeError, ValueError) as error:
        raise VideoError(f"{path} does not say its picture size ({detail or error})") from error
    info = VideoInfo(_duration(data, streams[0]), width, height)
    if info.width <= 0 or info.height <= 0:
        raise VideoError(f"{path} has no playable video ({info})")
    return info


def sharpness(image: Image.Image) -> float:
    """How much crisp edge detail a frame has; blurred or faded frames score low."""
    return ImageStat.Stat(image.convert("L").filter(ImageFilter.FIND_EDGES)).mean[0]


def signature(image: Image.Image) -> tuple[int, ...]:
    return tuple(image.convert("L").resize(SIGNATURE_SIZE, Image.BOX).tobytes())


def difference(a: Sequence[int], b: Sequence[int]) -> float:
    """Mean change between two signatures (0 = same view, around 40+ = a different shot)."""
    return sum(abs(x - y) for x, y in zip(a, b)) / max(1, len(a))


def _window(info: VideoInfo, start: float | None, end: float | None) -> tuple[float, float]:
    first = 0.0 if start is None else start
    last = info.duration if end is None else min(end, info.duration)
    if not (0 <= first < last):
        raise VideoError(f"the time range {first:g}-{last:g} s is empty (the video is {info.duration:.1f} s)")
    return first, last


def sample_frames(path: Path, info: VideoInfo, count: int, start: float | None = None,
                  end: float | None = None) -> list[Frame]:
    """``count`` small frames spread evenly over the time range, scored and split into shots."""
    if not 1 <= count <= MAX_SAMPLES:
        raise VideoError(f"--count must be 1 to {MAX_SAMPLES}")
    first, last = _window(info, start, end)
    span = last - first
    rate = count / span
    width, height = analysis_size(info)
    scale = f"scale={width}:{height},setsar=1"
    source = str(_video_path(path))
    frames = _raw_frames([_tool("ffmpeg"), "-v", "error", "-ss", f"{first:.3f}", "-t", f"{span:.3f}", "-i", source,
                          "-vf", f"fps={rate:.6f},{scale}", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                         (width, height), count, lambda index: first + (index + 0.5) / rate)
    if not frames:  # a window shorter than one frame: take the last frame shown before it ends
        back = max(0.0, first - FALLBACK_SECONDS)
        decoded = _raw_frames([_tool("ffmpeg"), "-v", "error", "-ss", f"{back:.3f}", "-t", f"{last - back:.3f}",
                               "-i", source, "-vf", scale, "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                              (width, height), FALLBACK_FRAMES, lambda index: first)
        frames = decoded[-1:]
    if not frames:
        raise VideoError(f"ffmpeg returned no frames from {path} between {first:g} and {last:g} s")
    return split_shots(frames)


def analysis_size(info: VideoInfo) -> tuple[int, int]:
    """The small size frames are scored at: ``ANALYSIS_HEIGHT`` tall, no wider than ``ANALYSIS_WIDTH``,
    keeping the shape the video is shown at (even numbers, as ffmpeg's scaler likes)."""
    height = ANALYSIS_HEIGHT
    width = info.width * height / info.height
    if width > ANALYSIS_WIDTH:
        width, height = ANALYSIS_WIDTH, info.height * ANALYSIS_WIDTH / info.width
    return max(2, round(width / 2) * 2), max(2, round(height / 2) * 2)


def _raw_frames(command: list[str], size: tuple[int, int], count: int, time_of) -> list[Frame]:
    try:
        result = subprocess.run(command, capture_output=True, timeout=SAMPLE_TIMEOUT, check=False)
    except subprocess.TimeoutExpired as error:
        raise VideoError(f"reading frames took over {SAMPLE_TIMEOUT} s; try a shorter --start/--end range") from error
    length = size[0] * size[1] * 3
    frames = []
    for index in range(min(count, len(result.stdout) // length)):
        image = Image.frombytes("RGB", size, result.stdout[index * length:(index + 1) * length])
        frames.append(Frame(round(time_of(index), 3), image, sharpness(image), signature(image)))
    return frames


def split_shots(frames: Sequence[Frame]) -> list[Frame]:
    """Number the continuous shots: a big jump between neighbouring samples is a cut, and so is the
    start of the next part."""
    shot, result = 0, []
    for index, frame in enumerate(frames):
        if index:
            previous = frames[index - 1]
            if frame.part != previous.part or difference(previous.signature, frame.signature) > CUT_DIFFERENCE:
                shot += 1
        result.append(replace(frame, shot=shot))
    return result


def allocate(count: int, durations: Sequence[float]) -> list[int]:
    """Split ``count`` samples over videos in proportion to their length, at least one each."""
    if count < len(durations):
        raise VideoError(f"--count must be at least the number of videos ({len(durations)})")
    total = sum(durations)
    shares = [count * duration / total for duration in durations]
    counts = [max(1, math.floor(share)) for share in shares]
    by_remainder = sorted(range(len(durations)), key=lambda i: shares[i] - math.floor(shares[i]), reverse=True)
    for index in by_remainder:
        if sum(counts) >= count:
            break
        counts[index] += 1
    while sum(counts) > count:  # the minimum of one each overshot: take back from the largest
        counts[counts.index(max(counts))] -= 1
    return counts


def sample_parts(videos: Sequence[tuple[Path, VideoInfo]], count: int, start: float | None = None,
                 end: float | None = None) -> list[Frame]:
    """Sample several videos of one build as if they were one, in the order given. ``start``/``end``
    are only allowed with a single video, where times are unambiguous."""
    if len(videos) > 1 and (start is not None or end is not None):
        raise VideoError("--start/--end need a single video; pick one part with --part")
    if not 1 <= count <= MAX_SAMPLES:
        raise VideoError(f"--count must be 1 to {MAX_SAMPLES}")
    counts = allocate(count, [info.duration for _, info in videos])
    frames: list[Frame] = []
    for part, ((path, info), share) in enumerate(zip(videos, counts)):
        frames += [replace(frame, part=part) for frame in sample_frames(path, info, share, start, end)]
    return split_shots(frames)


def pick_views(frames: Sequence[Frame], count: int) -> list[Frame]:
    """The sharpest frame, then repeatedly the sharp frame least like any already picked, in time order."""
    if not 1 <= count <= MAX_PICKS:
        raise VideoError(f"--pick must be 1 to {MAX_PICKS}")
    if not frames:
        raise VideoError("there are no frames to pick from")
    ordered = sorted(frame.sharpness for frame in frames)
    floor = ordered[len(ordered) // 2] * SHARP_SHARE
    usable = [frame for frame in frames if frame.sharpness >= floor]
    if len(usable) < count:  # too few sharp frames: make up the number with the least blurred of the rest
        rest = sorted((frame for frame in frames if frame.sharpness < floor), key=lambda f: -f.sharpness)
        usable += rest[:count - len(usable)]
    best = max(frame.sharpness for frame in usable) or 1.0
    chosen = [max(range(len(usable)), key=lambda i: usable[i].sharpness)]
    while len(chosen) < min(count, len(usable)):
        def novelty(index: int) -> float:
            frame = usable[index]
            nearest = min(difference(frame.signature, usable[other].signature) for other in chosen)
            return nearest * (0.5 + 0.5 * frame.sharpness / best)
        chosen.append(max((i for i in range(len(usable)) if i not in chosen), key=novelty))
    return sorted((usable[i] for i in chosen), key=lambda frame: (frame.part, frame.time))


def save_frame(path: Path, time: float, out: Path) -> Path:
    """One frame at full resolution as a PNG."""
    out = out.resolve()  # an absolute path can never be read as an ffmpeg option
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)  # so a file left by an earlier run cannot pass for this one
    source = str(_video_path(path))
    attempts = [
        [_tool("ffmpeg"), "-v", "error", "-y", "-ss", f"{time:.3f}", "-i", source, "-frames:v", "1", str(out)],
        # Past the last frame's start (the very end of a video): keep the last frame of the second before.
        [_tool("ffmpeg"), "-v", "error", "-y", "-ss", f"{max(0.0, time - FALLBACK_SECONDS):.3f}",
         "-t", f"{min(time, FALLBACK_SECONDS) + 0.001:.3f}", "-i", source, "-update", "1", str(out)],
    ]
    for command in attempts:
        try:
            result = subprocess.run(command, capture_output=True, timeout=FRAME_TIMEOUT, check=False)
        except subprocess.TimeoutExpired as error:
            raise VideoError(f"saving the frame at {time:g} s took over {FRAME_TIMEOUT} s") from error
        if result.returncode == 0 and out.is_file():
            break
    if result.returncode != 0 or not out.is_file():
        detail = result.stderr.decode("utf-8", "replace").strip()[:200]
        raise VideoError(f"could not save the frame at {time:g} s ({detail or 'no error given'})")
    return out


def parse_time(text: str) -> float:
    """A time in a video: seconds ('75.5') or clock time ('4:46', '1:02:03', '0:07.5')."""
    parts = str(text).strip().split(":")
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        numbers = []
    leading_ok = bool(numbers) and all(math.isfinite(n) and n >= 0 for n in numbers)
    if not leading_ok or len(numbers) > 3 or any(n >= 60 for n in numbers[1:]):
        raise VideoError(f"'{text}' is not a time; write seconds (75.5) or m:ss (1:15) or h:mm:ss")
    value = 0.0
    for number in numbers:
        value = value * 60 + number
    return value


def clock(time: float) -> str:
    """Seconds as m:ss, or h:mm:ss from an hour on (whole seconds, rounded down)."""
    whole = int(time)
    hours, rest = divmod(whole, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def step_sheet(frames: Sequence[tuple[str, Image.Image]], tile_width: int = STEP_TILE_WIDTH,
               columns: int = 2) -> Image.Image:
    """Frames tiled ``columns`` across at ``tile_width`` pixels each, every tile labelled in its corner."""
    if not frames:
        raise VideoError("there are no frames for a step sheet")
    first = frames[0][1]
    tile_height = max(1, round(tile_width * first.height / first.width))
    rows = math.ceil(len(frames) / columns)
    sheet = Image.new("RGB", (tile_width * min(columns, len(frames)), tile_height * rows), (0, 0, 0))
    draw = ImageDraw.Draw(sheet)
    for index, (label, image) in enumerate(frames):
        x, y = (index % columns) * tile_width, (index // columns) * tile_height
        sheet.paste(image.convert("RGB").resize((tile_width, tile_height), Image.LANCZOS), (x, y))
        draw.rectangle([x, y, x + STEP_LABEL_BOX[0], y + STEP_LABEL_BOX[1]], fill=(0, 0, 0))
        draw.text((x + 4, y + 2), label, fill=(255, 255, 0))
    return sheet


def frame_name(stem: str, time: float) -> str:
    minutes, seconds = divmod(time, 60)
    return f"{stem}-{int(minutes):02d}m{seconds:06.3f}s.png"


def contact_sheet(frames: Sequence[Frame], picked: Sequence[Frame]) -> Image.Image:
    """Every sampled frame in time order with its time and shot; picked frames have a red border."""
    if not frames:
        raise VideoError("there are no frames for a contact sheet")
    chosen = {id(frame) for frame in picked}
    several = any(frame.part for frame in frames)
    width = max(1, round(frames[0].image.width * THUMB_HEIGHT / frames[0].image.height))
    cell_w, cell_h = width + 8, THUMB_HEIGHT + 22
    rows = math.ceil(len(frames) / SHEET_COLUMNS)
    sheet = Image.new("RGB", (SHEET_COLUMNS * cell_w, rows * cell_h), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    for index, frame in enumerate(frames):
        x, y = (index % SHEET_COLUMNS) * cell_w + 4, (index // SHEET_COLUMNS) * cell_h + 4
        sheet.paste(frame.image.resize((width, THUMB_HEIGHT), Image.BOX), (x, y))
        if id(frame) in chosen:
            draw.rectangle([x - 3, y - 3, x + width + 2, y + THUMB_HEIGHT + 2], outline=(220, 30, 30), width=3)
        minutes, seconds = divmod(frame.time, 60)
        part = f"part {frame.part + 1}  " if several else ""
        draw.text((x, y + THUMB_HEIGHT + 4), f"{part}{int(minutes)}:{seconds:05.2f}  shot {frame.shot + 1}",
                  fill=(20, 20, 20))
    return sheet
