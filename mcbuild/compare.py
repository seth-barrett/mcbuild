"""Measure a blueprint against a reference picture.

The camera is found by trying views until the blueprint's outline best covers the
build cut out of the picture: a coarse sweep of angles, then small steps from the
best few, then a few perspective distances. The report then says, band by band,
where the outlines differ, roughly in blocks, so proportions can be fixed by
number instead of by eye.
"""

import math
from dataclasses import dataclass, replace
from typing import Callable, Mapping, Sequence

from PIL import Image, ImageChops, ImageDraw

from mcbuild.render3d import MAX_PITCH, MIN_PITCH, Camera
from mcbuild.silhouette import NORM_HEIGHT, Outline, normalise, overlap, render_mask, side_by_side_masks, tops, widths

Pos = tuple[int, int, int]

COARSE_YAWS = tuple(range(0, 360, 15))
COARSE_PITCHES = (10.0, 25.0, 40.0, 60.0)
STARTS = 3                                   # best coarse views refined further
STEPS = (8.0, 4.0, 2.0, 1.0)                 # degrees, coarse to fine
PERSPECTIVE_FACTORS = (4.0, 2.5, 1.8, 1.4)   # eye distance in multiples of the build's half-diagonal
DEFAULT_PITCH = 25.0
HORIZON_GAP = 5.0  # fits stay this far above (or below) the horizon; start below it with a negative --pitch
HORIZON_GAP = 5.0  # fits stay this far above (or below) the horizon; start below it with a negative --pitch
BANDS = 20
COLUMNS = 16
FLAG = 0.03                                  # differences above this share of the height are marked
MOST_NOTABLE = 4
PANEL_HEIGHT = 700
LABEL_HEIGHT = 24
BOTH, ONLY_PICTURE, ONLY_RENDER = (70, 70, 70), (225, 60, 50), (50, 110, 235)


@dataclass(frozen=True)
class Fit:
    camera: Camera
    score: float      # outline overlap, 1.0 is identical
    outline: Outline  # the blueprint's outline from that camera
    tried: int        # how many views were drawn


class _Scorer:
    """Draws and scores a view once, however often it is asked for."""

    def __init__(self, cells: Mapping[Pos, str], reference: Outline,
                 progress: Callable[[int], None] | None) -> None:
        self._cells, self._reference, self._progress = cells, reference, progress
        self._seen: dict[tuple, tuple[float, Outline]] = {}

    def _key(self, camera: Camera) -> tuple:
        return round(camera.yaw % 360, 3), round(camera.pitch, 3), camera.distance

    def entry(self, camera: Camera) -> tuple[float, Outline]:
        key = self._key(camera)
        if key not in self._seen:
            mask, block_pixels = render_mask(self._cells, camera)
            outline = normalise(mask, block_pixels)
            self._seen[key] = (overlap(self._reference, outline), outline)
            if self._progress is not None:
                self._progress(len(self._seen))
        return self._seen[key]

    def __call__(self, camera: Camera) -> float:
        return self.entry(camera)[0]

    @property
    def tried(self) -> int:
        return len(self._seen)


def _refine(score: _Scorer, start: Camera, steps: Sequence[float]) -> Camera:
    """Step yaw and pitch while the overlap improves, with smaller steps each round."""
    best, best_score = start, score(start)
    # Outlines seen from above and from below can look alike, so the search never crosses the horizon.
    low, high = (MIN_PITCH, -HORIZON_GAP) if start.pitch < 0 else (HORIZON_GAP, MAX_PITCH)
    for step in steps:
        improved = True
        while improved:
            improved = False
            for d_yaw, d_pitch in ((step, 0.0), (-step, 0.0), (0.0, step), (0.0, -step)):
                pitch = best.pitch + d_pitch
                if not low <= pitch <= high:
                    continue
                candidate = replace(best, yaw=(best.yaw + d_yaw) % 360, pitch=pitch)
                candidate_score = score(candidate)
                if candidate_score > best_score + 1e-9:
                    best, best_score, improved = candidate, candidate_score, True
    return best


def half_diagonal(cells: Mapping[Pos, str]) -> float:
    return math.hypot(*(max(pos[i] for pos in cells) + 1 for i in range(3))) / 2


def fit_camera(cells: Mapping[Pos, str], reference: Outline, yaw: float | None = None,
               pitch: float | None = None, perspective: bool = True, distance: float | None = None,
               progress: Callable[[int], None] | None = None) -> Fit:
    """The view whose outline best matches the reference. ``yaw``/``pitch`` are starting
    hints; a fixed ``distance`` skips the perspective search."""
    score = _Scorer(cells, reference, progress)
    if yaw is None:
        pitches = COARSE_PITCHES if pitch is None else (pitch,)
        sweep = [Camera(y, p, distance=distance) for y in COARSE_YAWS for p in pitches]
        starts = sorted(sweep, key=score, reverse=True)[:STARTS]
    else:
        starts = [Camera(yaw, DEFAULT_PITCH if pitch is None else pitch, distance=distance)]
    best = max((_refine(score, start, STEPS) for start in starts), key=score)
    if perspective and distance is None:
        reach = half_diagonal(cells)
        for factor in PERSPECTIVE_FACTORS:
            near = replace(best, distance=round(max(reach * factor, reach + 2), 1))
            candidate = _refine(score, near, STEPS[-2:])
            if score(candidate) > score(best):
                best = candidate
    value, outline = score.entry(best)
    return Fit(best, value, outline, score.tried)


def score_camera(cells: Mapping[Pos, str], reference: Outline, camera: Camera) -> Fit:
    """The overlap for one given view, without searching."""
    score = _Scorer(cells, reference, None)
    value, outline = score.entry(camera)
    return Fit(camera, value, outline, 1)


def _blocks(share: float, block_pixels: float) -> str:
    if block_pixels <= 0:
        return ""
    count = share * NORM_HEIGHT / block_pixels
    return f"~{count:+.0f} blocks" if abs(count) >= 0.5 else "<1 block"  # plain ASCII: Windows consoles


def _rows(reference: Sequence[float], render: Sequence[float], labels: Sequence[str],
          block_pixels: float) -> list[tuple[float, str]]:
    lines = []
    for label, picture, ours in zip(labels, reference, render):
        diff = ours - picture
        mark = "  <<" if abs(diff) > FLAG else ""
        lines.append((abs(diff), f"  {label:>16}  {picture:6.3f}  {ours:6.3f}  {diff:+.3f}  "
                                 f"{_blocks(diff, block_pixels):>13}{mark}"))
    return lines


def _proportions(reference: Outline, render: Outline) -> str:
    picture_ratio, render_ratio = reference.width / NORM_HEIGHT, render.width / NORM_HEIGHT
    change = render_ratio / picture_ratio - 1
    verdict = "the same" if round(abs(change), 2) == 0 else \
        f"{'wider' if change > 0 else 'narrower'} by {abs(change):.0%}"
    return (f"proportions: the picture's build is {picture_ratio:.2f} wide for every 1 tall, the render's "
            f"{render_ratio:.2f} ({verdict})")


def _band_label(index: int, level: tuple[int, int] | None) -> str:
    share = f"{100 * index // BANDS}-{100 * (index + 1) // BANDS}%"
    if level is None:
        return share
    low, high = level
    return f"{share} y{low}" if low == high else f"{share} y{low}-{high}"


def report_lines(reference: Outline, render: Outline, pitch: float = 0.0,
                 levels: Sequence[tuple[int, int] | None] = ()) -> list[str]:
    """Where the blueprint's outline differs from the picture's, as text. ``pitch`` is the camera's,
    so heights can be put in blocks: a block's height looks shorter the more the camera looks down.
    ``levels`` (from ``band_levels``) names the blueprint heights in each band."""
    lines = [_proportions(reference, render), "",
             "width at each height (share of the build's height; outer width, so a gap between two",
             "parts is not seen; blocks are rough, across the picture at this angle;",
             "y is the blueprint height there, 0 = its lowest layer, measured on the centre line):",
             "   % up the build  picture  render    diff  render vs picture"]
    levels = list(levels) + [None] * (BANDS - len(levels))
    band_labels = [_band_label(i, levels[i]) for i in range(BANDS)]
    width_rows = _rows(widths(reference, BANDS), widths(render, BANDS), band_labels, render.block_pixels)
    lines += [text for _, text in width_rows]
    lines += ["", "height of the top edge, left to right across the width both share",
              "(share of the build's height; blocks are rough, upright blocks at this angle):",
              "       % across  picture  render    diff  render vs picture"]
    column_labels = [f"{100 * i // COLUMNS}-{100 * (i + 1) // COLUMNS}%" for i in range(COLUMNS)]
    upright = render.block_pixels * math.cos(math.radians(pitch))
    top_rows = _rows(*tops(reference, render, COLUMNS), column_labels, upright)
    lines += [text for _, text in top_rows]
    notable = sorted(
        [(size, f"width at {label} up") for (size, _), label in zip(width_rows, band_labels)]
        + [(size, f"top edge at {label} across") for (size, _), label in zip(top_rows, column_labels)],
        reverse=True)
    flagged = [f"{name} ({size:.3f})" for size, name in notable[:MOST_NOTABLE] if size > FLAG]
    lines += ["", "largest differences: " + (", ".join(flagged) if flagged else "none above the marking threshold")]
    return lines


def _fit_height(image: Image.Image, resample: int = Image.LANCZOS) -> Image.Image:
    width = max(1, round(image.width * PANEL_HEIGHT / image.height))
    return image.resize((width, PANEL_HEIGHT), resample)


def overlap_image(reference: Outline, render: Outline) -> Image.Image:
    """Grey where both outlines cover, red where only the picture does, blue where only the render does."""
    picture, ours = side_by_side_masks(reference, render)
    image = Image.new("RGB", picture.size, (255, 255, 255))
    image.paste(ONLY_PICTURE, mask=ImageChops.subtract(picture, ours))
    image.paste(ONLY_RENDER, mask=ImageChops.subtract(ours, picture))
    image.paste(BOTH, mask=ImageChops.darker(picture, ours))
    return image


def comparison_sheet(picture: Image.Image, cut_out: Image.Image, render: Image.Image,
                     reference: Outline, outline: Outline) -> Image.Image:
    """The picture with its backdrop greyed (to check the cut-out), the render, and the overlap map."""
    picture = picture.convert("RGB")
    mask = cut_out.resize(picture.size, Image.NEAREST)
    greyed = Image.blend(picture, Image.new("RGB", picture.size, (200, 200, 200)), 0.75)
    panels = [("picture (backdrop greyed)", _fit_height(Image.composite(picture, greyed, mask))),
              ("render at the fitted camera", _fit_height(render.convert("RGB"))),
              ("red: only picture  blue: only render", _fit_height(overlap_image(reference, outline), Image.NEAREST))]
    sheet = Image.new("RGB", (sum(p.width for _, p in panels), PANEL_HEIGHT + LABEL_HEIGHT), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    left = 0
    for label, panel in panels:
        sheet.paste(panel, (left, LABEL_HEIGHT))
        draw.text((left + 6, 6), label, fill=(20, 20, 20))
        left += panel.width
    return sheet
