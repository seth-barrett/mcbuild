"""Compare a blueprint with a picture block by block, instead of only by outline.

A cell map records which blueprint block (and whether its top or a side) is drawn at each pixel of a
view. Laid over a video frame (lined up by the outlines, as ``compare`` does) it says which patch of
the frame shows each block, so each block can be checked against what the frame shows: a different
block, or nothing at all. Laid over an in-game screenshot taken from the ``camera`` spot (lined up
exactly, from the game's field of view) it says which patch of the screenshot shows the same block,
so the video frame and the game can be compared block by block under the same lighting.
"""

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Mapping, Sequence

from PIL import Image, ImageDraw

from mcbuild.camera import FRAME_MARGIN, VERTICAL_FOV
from mcbuild.palette import (
    LINEAR, SHADES, USUAL_SHADE, Look, Swatch, _balanced, _best_shades, _distance, expand_allowed, look_of,
    match_look,
)
from mcbuild.render3d import Camera, View
from mcbuild.resect import Pose, pose_view
from mcbuild.silhouette import FULL, _boxes, _faces, _frame, _hidden, _sign

Pos = tuple[int, int, int]
Box = tuple[int, int, int, int]
MAP_SIZE = 1000          # pixels the build spans in a fitted cell map
MIN_AREA = 30            # pixels a face must cover before it is judged
MAX_SAMPLE = 600         # pixels of a face used to judge it
EXTRA_SHARE = 0.6        # a block whose patch is mostly background is not in the picture
MARGIN = 6.0             # how much closer another block must match before a block is called wrong
DIFFERS = 12.0           # how far apart the frame and the game may look before a block is flagged
ALIGN_SIZE = 200         # outlines are lined up at this size


@dataclass(frozen=True)
class Region:
    """What one picture shows where one face of one block is drawn."""

    pos: Pos
    block: str
    top: bool
    pixels: tuple[tuple[float, float, float], ...]  # linear light, build pixels only
    area: int            # every pixel of the face in the picture
    background: int      # of those, pixels where the picture has no build
    box: Box


@dataclass(frozen=True)
class Finding:
    pos: Pos
    block: str           # what the blueprint has there
    kind: str            # "block" (looks like another block), "extra" (not in the picture), "differs"
    seen: str            # the block the picture looks like ("" when not known)
    fit: float           # how well the blueprint's block matches (lower is closer)
    seen_fit: float      # how well the seen block matches
    box: Box

    @property
    def strength(self) -> float:
        return self.fit - self.seen_fit if self.kind == "block" else self.fit


def _draw_cells(cells: Mapping[Pos, str], view: View, offset: tuple[float, float],
                size: tuple[int, int]) -> tuple[Image.Image, list[Pos]]:
    """Each pixel's value is 0 (nothing) or index * 2 + 1 + (1 for a top or bottom face)."""
    canvas = Image.new("I", size, 0)
    draw = ImageDraw.Draw(canvas)
    full = {pos for pos, block in cells.items() if _boxes(block) == (FULL,)}
    positions = sorted(cells, key=lambda p: view.depth((p[0] + 0.5, p[1] + 0.5, p[2] + 0.5)))
    for index, pos in enumerate(positions):
        facing = view.facing((pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5))
        signs = (_sign(facing[0]), _sign(facing[1]), _sign(facing[2]))
        if _hidden(pos, signs, full):
            continue
        for box in _boxes(cells[pos]):
            for face in _faces(box, signs):
                flat = len({corner[1] for corner in face}) == 1
                points = [view.screen((pos[0] + c[0], pos[1] + c[1], pos[2] + c[2])) for c in face]
                draw.polygon([(x + offset[0], y + offset[1]) for x, y in points], fill=index * 2 + 1 + int(flat))
    return canvas, positions


def cell_map(cells: Mapping[Pos, str], camera: Camera, size: int = MAP_SIZE) -> tuple[Image.Image, list[Pos]]:
    """The cell map of a view, on a canvas just big enough for the build."""
    frame = _frame(cells, camera, size)
    return _draw_cells(cells, frame.view, (-frame.left, -frame.top), (frame.width, frame.height))


def _values(image: Image.Image) -> Sequence:
    """Every pixel value in order (``getdata`` is deprecated in newer Pillow)."""
    flattened = getattr(image, "get_flattened_data", None)
    return flattened() if flattened is not None else image.getdata()


def _overlap(a: Image.Image, b: Image.Image) -> float:
    pairs = list(zip(_values(a), _values(b)))
    both = sum(1 for x, y in pairs if x and y)
    either = sum(1 for x, y in pairs if x or y)
    return both / either if either else 0.0


def _placements(rbox: Box, pbox: Box) -> list[tuple[float, float, float]]:
    """Ways to lay the render's outline over the picture's: (scale, x shift, y shift) taking render
    pixels to picture pixels, sized by height or by width and pinned at the top or the bottom, so a
    part the picture lacks (a chimney, a wing) does not throw the rest out."""
    rw, rh = rbox[2] - rbox[0], rbox[3] - rbox[1]
    pw, ph = pbox[2] - pbox[0], pbox[3] - pbox[1]
    found = []
    for scale in (ph / rh, pw / rw):
        for pin in ("top", "bottom"):
            dx = (pbox[0] + pbox[2]) / 2 - scale * (rbox[0] + rbox[2]) / 2
            dy = pbox[1] - scale * rbox[1] if pin == "top" else pbox[3] - scale * rbox[3]
            found.append((scale, dx, dy))
    return found


def _placed(ids: Image.Image, size: tuple[int, int], scale: float, dx: float, dy: float) -> Image.Image:
    return ids.transform(size, Image.AFFINE, (1 / scale, 0, -dx / scale, 0, 1 / scale, -dy / scale), Image.NEAREST)


def fitted_ids(cells: Mapping[Pos, str], camera: Camera, mask: Image.Image, picture: Image.Image | None = None,
               library: Sequence[Swatch] = ()) -> tuple[Image.Image, list[Pos]]:
    """The cell map laid over a picture of the build (``mask`` is the picture's cut-out). With the
    picture and a swatch library, the placement found from the outlines is then refined by content:
    shifted and scaled until the blocks look most like the blueprint says, which also lines up
    frames that crop the build."""
    ids, positions = cell_map(cells, camera)
    rbox, pbox = ids.getbbox(), mask.getbbox()
    if rbox is None or pbox is None:
        raise ValueError("the build is not visible in the picture or the render")
    small = (ALIGN_SIZE, max(1, round(ALIGN_SIZE * mask.height / mask.width)))
    factor = small[0] / mask.width
    target = mask.convert("L").resize(small, Image.NEAREST).point(lambda v: 255 if v >= 128 else 0)

    def score(placement: tuple[float, float, float]) -> float:
        scale, dx, dy = placement
        drawn = _placed(ids, small, scale * factor, dx * factor, dy * factor)
        return _overlap(drawn, target)

    placement = max(_placements(rbox, pbox), key=score)
    if picture is not None and library:
        placement = _refine_by_content(cells, ids, positions, picture, mask, library, placement)
    return _placed(ids, mask.size, *placement), positions


SEARCH_WIDTH = 360       # pixels across the picture is shrunk to while refining by content
SEARCH_STEPS = (0.06, 0.03, 0.015, 0.0075)  # shares of the picture width (shifts) and of the scale
SEARCH_CAP = 40.0        # a face that matches nothing costs this much
SHOT_DRIFT = 0.03        # a screenshot's map may be rescaled this much at most (the field of view is known)


def _refine_by_content(cells: Mapping[Pos, str], ids: Image.Image, positions: Sequence[Pos],
                       picture: Image.Image, mask: Image.Image, library: Sequence[Swatch],
                       placement: tuple[float, float, float],
                       max_drift: float | None = None) -> tuple[float, float, float]:
    """Coordinate descent on (scale, x shift, y shift), each step kept only if the blueprint's blocks
    then match the picture better on average."""
    factor = SEARCH_WIDTH / picture.width
    size = (SEARCH_WIDTH, max(1, round(picture.height * factor)))
    small_picture = picture.convert("RGB").resize(size, Image.BOX)
    small_mask = mask.convert("L").resize(size, Image.NEAREST)
    known = {s.block.removeprefix("minecraft:") for s in library} | {s.block for s in library}
    wanted: dict[tuple[str, bool], list[Swatch]] = {}

    def cost(candidate: tuple[float, float, float]) -> float:
        scale, dx, dy = candidate
        placed = _placed(ids, size, scale * factor, dx * factor, dy * factor)
        total = weight = 0.0
        for region in regions_of(cells, placed, positions, small_picture, small_mask).values():
            key = (region.block, region.top)
            if key not in wanted:
                wanted[key] = _expected(region.block, region.top, library, known)
            weight += region.area
            total += region.background * SEARCH_CAP  # a block hanging over the background is a bad fit
            build = region.area - region.background
            if region.pixels and wanted[key]:
                total += build * min(SEARCH_CAP, _fit(look_of(region.pixels), wanted[key]))
        return total / weight if weight else SEARCH_CAP

    best, best_cost = placement, cost(placement)
    for step in SEARCH_STEPS:
        improved = True
        while improved:
            improved = False
            scale, dx, dy = best
            shift = step * picture.width
            for candidate in ((scale * (1 + step), dx, dy), (scale * (1 - step), dx, dy),
                              (scale, dx + shift, dy), (scale, dx - shift, dy),
                              (scale, dx, dy + shift), (scale, dx, dy - shift)):
                if max_drift is not None and abs(candidate[0] / placement[0] - 1) > max_drift:
                    continue
                value = cost(candidate)
                if value < best_cost - 1e-6:
                    best, best_cost, improved = candidate, value, True
    return best


def shot_view(cells: Mapping[Pos, str], camera: Camera, distance: float, size: tuple[int, int],
              fov: float = VERTICAL_FOV) -> tuple[View, tuple[float, float]]:
    """The game's own projection for a screenshot taken from ``mcbuild camera``'s spot: the eye
    ``distance`` blocks from the build's centre along the camera's angle, vertical field of view
    ``fov`` (the game's FOV setting; 70 is "Normal")."""
    extent = [max(pos[i] for pos in cells) + 1 for i in range(3)]
    centre = (extent[0] / 2, extent[1] / 2, extent[2] / 2)
    right, up, toward = camera.axes()
    eye = (centre[0] + toward[0] * distance, centre[1] + toward[1] * distance, centre[2] + toward[2] * distance)
    if not 30 <= fov <= 110:
        raise ValueError("--fov must be between 30 and 110 (the game's field of view setting)")
    focal = (size[1] / 2) / math.tan(math.radians(fov / 2))
    return View(right, up, toward, focal, eye, distance), (size[0] / 2, size[1] / 2)


def game_distance(cells: Mapping[Pos, str]) -> float:
    """How far ``mcbuild camera`` stands from the build's centre when no distance is given."""
    extent = [max(pos[i] for pos in cells) + 1 for i in range(3)]
    reach = max(extent[1], math.hypot(extent[0], extent[2])) * FRAME_MARGIN / 2
    return reach / math.tan(math.radians(VERTICAL_FOV / 2))


def shot_ids(cells: Mapping[Pos, str], camera: Camera, distance: float, size: tuple[int, int],
             fov: float = VERTICAL_FOV) -> tuple[Image.Image, list[Pos]]:
    """The cell map of an in-game screenshot of ``size`` pixels taken from the camera spot."""
    view, offset = shot_view(cells, camera, distance, size, fov)
    return _draw_cells(cells, view, offset, size)


EYE_HEIGHT = 1.62        # a player's eyes above their feet
NEAR_DEPTH = 0.05        # blocks closer to the eye than this (or behind it) are not drawn


def player_view(eye: tuple[float, float, float], yaw: float, pitch: float, fov: float,
                size: tuple[int, int]) -> tuple[View, tuple[float, float]]:
    """The game's projection from a player's eye (in blueprint coordinates) and their rotation, as the
    game reports it (yaw 0 faces south, 90 west; positive pitch looks down)."""
    if not 30 <= fov <= 170:
        raise ValueError("the field of view must be between 30 and 170 degrees")
    t, p = math.radians(yaw), math.radians(pitch)
    forward = (-math.sin(t) * math.cos(p), -math.sin(p), math.cos(t) * math.cos(p))
    right = (-math.cos(t), 0.0, -math.sin(t))
    up = (right[1] * forward[2] - right[2] * forward[1], right[2] * forward[0] - right[0] * forward[2],
          right[0] * forward[1] - right[1] * forward[0])
    toward = (-forward[0], -forward[1], -forward[2])
    focal = (size[1] / 2) / math.tan(math.radians(fov / 2))
    return View(right, up, toward, focal, eye, 1.0), (size[0] / 2, size[1] / 2)


def player_ids(cells: Mapping[Pos, str], eye: tuple[float, float, float], yaw: float, pitch: float, fov: float,
               size: tuple[int, int]) -> tuple[Image.Image, list[Pos]]:
    """The cell map of a screenshot taken from a player's eye."""
    view, offset = player_view(eye, yaw, pitch, fov, size)
    return _draw_cells(cells, view, offset, size)


def posed_ids(cells: Mapping[Pos, str], pose: Pose, size: tuple[int, int]) -> tuple[Image.Image, list[Pos]]:
    """The cell map of a picture whose camera was worked out from marked points. Blocks behind or
    touching the camera are left out (an eye inside or right next to the build sees past them)."""
    view, offset = pose_view(pose, size)
    in_front = {pos: block for pos, block in cells.items() if _in_front(view, pos)}
    if not in_front:
        raise ValueError("the solved camera sees none of the build: check the marked points")
    return _draw_cells(in_front, view, offset, size)


def _in_front(view: View, pos: Pos) -> bool:
    """Whether every corner of the block is in front of the eye."""
    eye, toward = view.eye, view.toward
    return all(-((pos[0] + dx - eye[0]) * toward[0] + (pos[1] + dy - eye[1]) * toward[1]
                 + (pos[2] + dz - eye[2]) * toward[2]) > NEAR_DEPTH
               for dx in (0, 1) for dy in (0, 1) for dz in (0, 1))


def content_cost(cells: Mapping[Pos, str], ids: Image.Image, positions: Sequence[Pos], picture: Image.Image,
                 mask: Image.Image, library: Sequence[Swatch], wanted: dict | None = None) -> float:
    """How badly the picture's patches match the blueprint's blocks on average (lower is better); a
    block over the picture's background counts as a bad match."""
    known = {s.block.removeprefix("minecraft:") for s in library} | {s.block for s in library}
    wanted = {} if wanted is None else wanted
    total = weight = 0.0
    for region in regions_of(cells, ids, positions, picture, mask).values():
        key = (region.block, region.top)
        if key not in wanted:
            wanted[key] = _expected(region.block, region.top, library, known)
        weight += region.area
        total += region.background * SEARCH_CAP
        if region.pixels and wanted[key]:
            total += (region.area - region.background) * min(SEARCH_CAP, _fit(look_of(region.pixels), wanted[key]))
    return total / weight if weight else SEARCH_CAP


def refine_shot(cells: Mapping[Pos, str], ids: Image.Image, positions: Sequence[Pos], shot: Image.Image,
                library: Sequence[Swatch]) -> Image.Image:
    """Nudge a screenshot's cell map (scale and shift) until the blocks match best: makes up for a
    player position known only to the nearest block and a field of view a little off."""
    everything = Image.new("L", shot.size, 255)
    placement = _refine_by_content(cells, ids, positions, shot, everything, library, (1.0, 0.0, 0.0),
                                   max_drift=SHOT_DRIFT)
    return _placed(ids, shot.size, *placement)


def regions_of(cells: Mapping[Pos, str], ids: Image.Image, positions: Sequence[Pos], picture: Image.Image,
               mask: Image.Image) -> dict[tuple[int, bool], Region]:
    """What the picture shows on each face the cell map draws."""
    if not ids.size == mask.size == picture.size:
        raise ValueError(f"the cell map ({ids.size}), cut-out ({mask.size}) and picture ({picture.size}) "
                         "must be the same size")
    pixels: dict[tuple[int, bool], list[tuple[float, float, float]]] = defaultdict(list)
    area: dict[tuple[int, bool], int] = defaultdict(int)
    background: dict[tuple[int, bool], int] = defaultdict(int)
    boxes: dict[tuple[int, bool], list[int]] = {}
    width = picture.width
    for i, (value, keep, rgb) in enumerate(zip(_values(ids), _values(mask.convert("L")),
                                                _values(picture.convert("RGB")))):
        if not value:
            continue
        key = ((value - 1) // 2, (value - 1) % 2 == 1)
        area[key] += 1
        x, y = i % width, i // width
        box = boxes.setdefault(key, [x, y, x + 1, y + 1])
        box[0], box[1], box[2], box[3] = min(box[0], x), min(box[1], y), max(box[2], x + 1), max(box[3], y + 1)
        if keep < 128:
            background[key] += 1
        else:
            pixels[key].append((LINEAR[rgb[0]], LINEAR[rgb[1]], LINEAR[rgb[2]]))
    result = {}
    for key, count in area.items():
        sample = pixels[key]
        step = max(1, len(sample) // MAX_SAMPLE)
        pos = positions[key[0]]
        result[key] = Region(pos, cells[pos], key[1], tuple(sample[::step]), count, background[key],
                             tuple(boxes[key]))  # type: ignore[arg-type]
    return result


def _expected(block: str, top: bool, library: Sequence[Swatch], known: set[str]) -> list[Swatch]:
    allowed, _ = expand_allowed([block], known)
    if not allowed:
        return []
    full = next(iter(allowed))
    same_face = [s for s in library if s.block == full and s.face == ("top" if top else "side")]
    return same_face or [s for s in library if s.block == full]


def _fit(look: Look, swatches: Sequence[Swatch]) -> float:
    return min(_distance(look, s.looks[i], SHADES[i]) for s in swatches for i in _best_shades(look, s))


def _cast(regions: Mapping, expected: Mapping) -> tuple[float, float, float]:
    """The picture's colour cast, from blocks whose blueprint block is known: most are right, so the
    median ratio of what the picture shows to what the texture is says how the light tints it."""
    ratios: list[list[float]] = [[], [], []]
    for key, region in regions.items():
        swatches = expected.get(key)
        if not swatches or len(region.pixels) < MIN_AREA:
            continue
        mean = [sum(p[c] for p in region.pixels) / len(region.pixels) for c in range(3)]
        texture = swatches[0].looks[SHADES.index(1.0)].linear
        for channel in range(3):
            if texture[channel] > 0.005:
                ratios[channel].append(mean[channel] / texture[channel])
    return _balanced(ratios) if min(len(values) for values in ratios) >= 5 else (1.0, 1.0, 1.0)


def _union(faces: Sequence[tuple[tuple[int, bool], Region]]) -> Box:
    boxes = [region.box for _, region in faces]
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _wrong_block(faces: Sequence[tuple[tuple[int, bool], Region]], expected: Mapping, library: Sequence[Swatch],
                 gains: tuple[float, float, float]) -> Finding | None:
    best = None
    for key, region in faces:
        swatches = expected[key]
        if not swatches or len(region.pixels) < MIN_AREA:
            continue
        look = look_of([(p[0] / gains[0], p[1] / gains[1], p[2] / gains[2]) for p in region.pixels])
        seen, _, seen_fit, _ = match_look(look, library)
        fit = _fit(look, swatches)
        if seen.block != swatches[0].block and fit - seen_fit >= MARGIN:
            finding = Finding(region.pos, region.block, "block", seen.block, fit, seen_fit, region.box)
            if best is None or finding.strength > best.strength:
                best = finding
    return best


def judge_blocks(regions: Mapping[tuple[int, bool], Region], library: Sequence[Swatch]) -> list[Finding]:
    """Blocks the picture shows differently from the blueprint, strongest first: a block whose patch
    is mostly background is extra; one whose patch matches another block clearly better is wrong."""
    known = {s.block.removeprefix("minecraft:") for s in library} | {s.block for s in library}
    expected = {key: _expected(region.block, region.top, library, known) for key, region in regions.items()}
    gains = _cast(regions, expected)
    by_cell: dict[int, list[tuple[tuple[int, bool], Region]]] = defaultdict(list)
    for key, region in regions.items():
        by_cell[key[0]].append((key, region))
    findings = []
    for faces in by_cell.values():
        area = sum(region.area for _, region in faces)
        empty = sum(region.background for _, region in faces)
        first = faces[0][1]
        if area >= MIN_AREA and empty / area >= EXTRA_SHARE:
            findings.append(Finding(first.pos, first.block, "extra", "", empty / area, 0.0, _union(faces)))
            continue
        wrong = _wrong_block(faces, expected, library, gains)
        if wrong is not None:
            findings.append(wrong)
    return sorted(findings, key=lambda f: -f.strength)


def _levelled(pixels: Sequence[tuple[float, float, float]], luminance: float) -> Look:
    look = look_of(pixels)
    factor = luminance / look.luminance if look.luminance > 1e-6 else 1.0
    return look_of([(p[0] * factor, p[1] * factor, p[2] * factor) for p in pixels])


def judge_shot(frame: Mapping[tuple[int, bool], Region], shot: Mapping[tuple[int, bool], Region]) -> list[Finding]:
    """Blocks where the video frame and the in-game screenshot clearly disagree, strongest first.
    Brightness is evened out first, so a cloud or the time of day does not count as a difference."""
    findings: dict[Pos, Finding] = {}
    for key, region in frame.items():
        other = shot.get(key)
        if other is None or len(region.pixels) < MIN_AREA or len(other.pixels) < MIN_AREA:
            continue
        target = look_of(region.pixels).luminance
        distance = _distance(_levelled(region.pixels, target), _levelled(other.pixels, target), USUAL_SHADE)
        if distance >= DIFFERS and (region.pos not in findings or distance > findings[region.pos].fit):
            findings[region.pos] = Finding(region.pos, region.block, "differs", "", distance, 0.0, region.box)
    return sorted(findings.values(), key=lambda f: -f.fit)


COLOURS = {"block": (230, 40, 40), "extra": (40, 110, 240), "differs": (250, 160, 20)}


def marked(picture: Image.Image, findings: Sequence[Finding], limit: int = 40) -> Image.Image:
    """The picture with each finding's patch outlined and numbered (red: wrong block, blue: not in the
    picture, orange: the game differs from the video)."""
    out = picture.convert("RGB").copy()
    draw = ImageDraw.Draw(out)
    for number, finding in enumerate(findings[:limit], 1):
        colour = COLOURS[finding.kind]
        draw.rectangle(finding.box, outline=colour, width=2)
        draw.text((finding.box[0] + 2, finding.box[1] + 1), str(number), fill=colour)
    return out
