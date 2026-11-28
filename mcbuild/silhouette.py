"""Outlines of a build, cut out of a reference picture or drawn from a blueprint.

Outlines compare shape and proportion while ignoring palette, so a build in
other blocks than the picture's can still be measured against it. Both outlines
are filled (openings that show the sky through the build count as build), cropped
to the build and scaled to the same height before they are compared.
"""

import math
from collections import deque
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from PIL import Image, ImageChops, ImageDraw

from mcbuild.blocks import is_air
from mcbuild.render3d import Camera, View, fit_view
from mcbuild.shapes import FULL, block_boxes, is_cross_plant

Pos = tuple[int, int, int]
RGB = tuple[int, int, int]
Box = tuple[float, float, float, float, float, float]
Fraction = tuple[float, float, float, float]  # left, top, right, bottom as shares of the picture

WORK_HEIGHT = 360           # the reference is reduced to this height before it is cut out...
MAX_WORK_PIXELS = 400_000   # ...and to at most this many pixels, however wide it is
ALPHA_SOLID = 128           # pixels less opaque than this are backdrop in a transparent picture
MIN_BUILD_SHARE = 0.03      # a cut-out smaller than this share of the picture is suspect
MAX_BUILD_SHARE = 0.85      # ...and so is one larger than this
EDGE_SIDES = 3              # a cut-out touching this many picture sides is suspect
NORM_HEIGHT = 200           # outlines are compared at this height
MASK_SIZE = 220             # pixels a blueprint outline is drawn across
# Colours are compared as brightness (Y) and colour (Cb, Cr) separately: a dark teal sky and dark
# grey stone can be equally bright, but their colour differs clearly.
LUMA_TOLERANCE = 45         # brightness a pixel may differ from a backdrop colour
CHROMA_TOLERANCE = 7        # colour a pixel may differ from a backdrop colour
GRADIENT_LUMA = 6           # brightness change allowed between neighbours while following a gradient
GRADIENT_CHROMA = 3         # colour change allowed between neighbours while following a gradient
BORDER_BUCKET = (32, 6, 6)  # Y, Cb, Cr quantisation when finding the edge's backdrop colours
BORDER_SHARE = 0.04         # an edge colour covering at least this share of the edge is background
MIN_PIECE_SHARE = 0.02      # cut-out pieces smaller than this share of the biggest are dropped as specks
PLANT_BOX: Box = (0.2, 0.0, 0.2, 0.8, 0.8, 0.8)


def parse_colour(text: str) -> RGB:
    """'#7fb2d9' or '7fb2d9' to an RGB triple."""
    value = text.strip().lstrip("#")
    if len(value) != 6 or any(c not in "0123456789abcdefABCDEF" for c in value):
        raise ValueError(f"colour must look like #7fb2d9, got {text!r}")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _edge(width: int, height: int) -> Iterable[tuple[int, int]]:
    for x in range(width):
        yield x, 0
        yield x, height - 1
    for y in range(1, height - 1):
        yield 0, y
        yield width - 1, y


def to_ycc(colour: RGB) -> RGB:
    """An RGB colour as brightness and two colour channels, the way Pillow's YCbCr mode holds it."""
    r, g, b = colour
    y = 0.299 * r + 0.587 * g + 0.114 * b
    return round(y), round(128 - 0.168736 * r - 0.331264 * g + 0.5 * b), round(128 + 0.5 * r - 0.418688 * g - 0.081312 * b)


def border_colours(image: Image.Image, skip: set[tuple[int, int]] = frozenset()) -> list[RGB]:
    """The colours (as Y, Cb, Cr) that make up most of a YCbCr picture's edge: the sky or backdrop.
    ``skip`` pixels (transparent ones) are left out."""
    pixels = image.load()
    buckets: dict[RGB, list[RGB]] = {}
    edge = [pos for pos in _edge(*image.size) if pos not in skip]
    for x, y in edge:
        colour = pixels[x, y][:3]
        key = tuple(c // size for c, size in zip(colour, BORDER_BUCKET))
        buckets.setdefault(key, []).append(colour)
    found = []
    for members in sorted(buckets.values(), key=len, reverse=True):
        if len(members) < BORDER_SHARE * len(edge):
            break
        found.append(tuple(round(sum(c[i] for c in members) / len(members)) for i in range(3)))
    return found


def _close(a: Sequence[int], b: Sequence[int], luma: int, chroma: int) -> bool:
    return abs(a[0] - b[0]) <= luma and abs(a[1] - b[1]) <= chroma and abs(a[2] - b[2]) <= chroma


def _neighbours(x: int, y: int, width: int, height: int) -> Iterable[tuple[int, int]]:
    if x > 0:
        yield x - 1, y
    if x < width - 1:
        yield x + 1, y
    if y > 0:
        yield x, y - 1
    if y < height - 1:
        yield x, y + 1


def _ignored(size: tuple[int, int], ignore: Sequence[Fraction]) -> set[tuple[int, int]]:
    width, height = size
    cells = set()
    for left, top, right, bottom in ignore:
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            raise ValueError("ignore areas are fractions of the picture: 0 <= left < right <= 1, 0 <= top < bottom <= 1")
        for y in range(math.floor(top * height), math.ceil(bottom * height)):
            for x in range(math.floor(left * width), math.ceil(right * width)):
                cells.add((x, y))
    return cells


def _background(image: Image.Image, colours: Sequence[RGB], ignore: set[tuple[int, int]]) -> set[tuple[int, int]]:
    """Pixels reached from the edge through background-coloured pixels (or gentle gradients)."""
    width, height = image.size
    pixels = image.load()

    def backdrop(colour: Sequence[int]) -> bool:
        return any(_close(colour, known, LUMA_TOLERANCE, CHROMA_TOLERANCE) for known in colours)

    seen = {pos for pos in _edge(width, height) if pos in ignore or backdrop(pixels[pos])}
    queue = deque(seen)
    while queue:
        x, y = queue.popleft()
        here = pixels[x, y]
        follows = (x, y) not in ignore  # ignored and transparent pixels have no colour worth following
        for pos in _neighbours(x, y, width, height):
            if pos in seen:
                continue
            colour = pixels[pos]
            if pos in ignore or backdrop(colour) or (follows and _close(colour, here, GRADIENT_LUMA, GRADIENT_CHROMA)):
                seen.add(pos)
                queue.append(pos)
    # Ignored areas only become backdrop where the backdrop reaches them: one drawn wholly
    # inside the build stays part of the (filled) outline instead of punching a hole.
    return seen


def _transparent(image: Image.Image) -> set[tuple[int, int]]:
    """Pixels of an RGBA picture that are mostly see-through: a cut-out's empty backdrop."""
    alpha = image.getchannel("A")
    if alpha.getextrema()[0] >= ALPHA_SOLID:
        return set()
    pixels = alpha.load()
    return {(x, y) for y in range(image.height) for x in range(image.width) if pixels[x, y] < ALPHA_SOLID}


def cut_out_warnings(mask: Image.Image) -> list[str]:
    """Signs that the build was not cut out of the picture cleanly."""
    box = mask.getbbox()
    if box is None:
        return ["the cut-out is empty"]
    share = mask.histogram()[255] / (mask.width * mask.height)
    warnings = []
    if share < MIN_BUILD_SHARE:
        warnings.append(f"the cut-out covers only {share:.0%} of the picture; much of the build may have "
                        "been taken for backdrop")
    if share > MAX_BUILD_SHARE:
        warnings.append(f"the cut-out covers {share:.0%} of the picture; backdrop may have been kept as build")
    touching = sum((box[0] == 0, box[1] == 0, box[2] == mask.width, box[3] == mask.height))
    if touching >= EDGE_SIDES:
        warnings.append(f"the cut-out touches {touching} sides of the picture; ground or backdrop may be "
                        "included")
    return warnings


def _pieces(mask: Image.Image) -> list[list[tuple[int, int]]]:
    """Connected foreground pieces of a mask."""
    width, height = mask.size
    pixels = mask.load()
    seen: set[tuple[int, int]] = set()
    pieces = []
    for y in range(height):
        for x in range(width):
            if not pixels[x, y] or (x, y) in seen:
                continue
            piece, queue = [], deque([(x, y)])
            seen.add((x, y))
            while queue:
                pos = queue.popleft()
                piece.append(pos)
                for near in _neighbours(*pos, width, height):
                    if near not in seen and pixels[near]:
                        seen.add(near)
                        queue.append(near)
            pieces.append(piece)
    return pieces


def reference_mask(image: Image.Image, background: Sequence[RGB] = (),
                   ignore: Sequence[Fraction] = ()) -> Image.Image:
    """The build cut out of a picture: white where the build is, black elsewhere.

    The backdrop is whatever touches the picture's edge in the edge's own colours
    (or the given ``background`` colours). ``ignore`` areas (logos, captions) and
    transparent pixels count as backdrop where the backdrop reaches them. Small
    specks are dropped.
    """
    rgba = image.convert("RGBA")
    factor = min(1.0, WORK_HEIGHT / rgba.height, math.sqrt(MAX_WORK_PIXELS / (rgba.width * rgba.height)))
    if factor < 1.0:
        rgba = rgba.resize((max(1, round(rgba.width * factor)), max(1, round(rgba.height * factor))), Image.BOX)
    ycc = rgba.convert("RGB").convert("YCbCr")
    clear = _transparent(rgba)
    colours = [to_ycc(colour) for colour in background] or border_colours(ycc, clear)
    if not colours and not clear:
        raise ValueError("could not tell the backdrop from the build; pass --background with its colour")
    backdrop = _background(ycc, colours, _ignored(ycc.size, ignore) | clear)
    mask = Image.new("L", ycc.size, 255)
    pixels = mask.load()
    for pos in backdrop:
        pixels[pos] = 0
    pieces = _pieces(mask)
    if not pieces:
        raise ValueError("found no build in the picture: everything matched the backdrop colours")
    biggest = max(len(piece) for piece in pieces)
    for piece in pieces:
        if len(piece) < MIN_PIECE_SHARE * biggest:
            for pos in piece:
                pixels[pos] = 0
    return mask


def solid_cells(grid: Mapping[Pos, str]) -> dict[Pos, str]:
    """The grid's blocks moved so the lowest corner is 0, 0, 0."""
    solids = {pos: block for pos, block in grid.items() if not is_air(block)}
    if not solids:
        raise ValueError("the blueprint has no blocks to outline")
    low = [min(pos[i] for pos in solids) for i in range(3)]
    return {(x - low[0], y - low[1], z - low[2]): block for (x, y, z), block in solids.items()}


def _boxes(block: str) -> tuple[Box, ...]:
    return (PLANT_BOX,) if is_cross_plant(block) else block_boxes(block)


def _sign(value: float) -> int:
    return 1 if value > 1e-9 else -1 if value < -1e-9 else 0


def _faces(box: Box, signs: tuple[int, int, int]) -> Iterable[tuple[tuple[float, float, float], ...]]:
    """The (up to three) faces of a box that look toward the viewer."""
    x0, y0, z0, x1, y1, z1 = box
    sx, sy, sz = signs
    if sx:
        x = x1 if sx > 0 else x0
        yield (x, y0, z0), (x, y1, z0), (x, y1, z1), (x, y0, z1)
    if sy:
        y = y1 if sy > 0 else y0
        yield (x0, y, z0), (x1, y, z0), (x1, y, z1), (x0, y, z1)
    if sz:
        z = z1 if sz > 0 else z0
        yield (x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)


def _hidden(pos: Pos, signs: tuple[int, int, int], full: set[Pos]) -> bool:
    """A cell whose viewer-facing neighbours are all full blocks adds nothing to the outline."""
    x, y, z = pos
    sx, sy, sz = signs
    return ((not sx or (x + sx, y, z) in full) and (not sy or (x, y + sy, z) in full)
            and (not sz or (x, y, z + sz) in full))


@dataclass(frozen=True)
class Outline:
    """A filled outline cropped to the build and scaled to ``NORM_HEIGHT``."""

    mask: Image.Image
    block_pixels: float  # roughly how many pixels a block spans in ``mask``

    @property
    def width(self) -> int:
        return self.mask.width


@dataclass(frozen=True)
class _Frame:
    view: View
    extent: tuple[int, int, int]
    left: float
    top: float
    width: int
    height: int


def _frame(cells: Mapping[Pos, str], camera: Camera, size: int) -> _Frame:
    """The projection and canvas an outline is drawn on."""
    extent = tuple(max(pos[i] for pos in cells) + 1 for i in range(3))
    view: View = fit_view(camera, extent, target=size, limits=(0.01, 1e6))  # type: ignore[arg-type]
    points = [view.screen((float(x), float(y), float(z))) for x in (0, extent[0])
              for y in (0, extent[1]) for z in (0, extent[2])]
    left, top = min(p[0] for p in points) - 2, min(p[1] for p in points) - 2
    width = math.ceil(max(p[0] for p in points) - left + 2)
    height = math.ceil(max(p[1] for p in points) - top + 2)
    return _Frame(view, extent, left, top, width, height)  # type: ignore[arg-type]


def band_levels(cells: Mapping[Pos, str], camera: Camera, bands: int,
                size: int = MASK_SIZE) -> list[tuple[int, int] | None]:
    """Which block heights (0 = the build's lowest layer) fall in each height band of the outline,
    bottom band first, measured along the build's vertical centre line. Parts far in front of or
    behind the centre line shift a little when the camera looks down."""
    mask, _ = render_mask(cells, camera, size)
    box = mask.getbbox()
    frame = _frame(cells, camera, size)
    if box is None:
        return [None] * bands
    bottom, top = box[3], box[1]
    centre_x, centre_z = frame.extent[0] / 2, frame.extent[2] / 2
    levels: list[list[int]] = [[] for _ in range(bands)]
    for y in range(frame.extent[1]):
        row = frame.view.screen((centre_x, y + 0.5, centre_z))[1] - frame.top
        share = (bottom - row) / max(bottom - top, 1)
        band = min(bands - 1, max(0, int(share * bands)))
        levels[band].append(y)
    return [(min(found), max(found)) if found else None for found in levels]


def render_mask(cells: Mapping[Pos, str], camera: Camera, size: int = MASK_SIZE) -> tuple[Image.Image, float]:
    """The blueprint's outline from a camera, and the pixels one block spans in it."""
    frame = _frame(cells, camera, size)
    view, left, top = frame.view, frame.left, frame.top
    mask = Image.new("L", (frame.width, frame.height), 0)
    draw = ImageDraw.Draw(mask)
    full = {pos for pos, block in cells.items() if _boxes(block) == (FULL,)}
    boxes: dict[str, tuple[Box, ...]] = {}
    for pos, block in cells.items():
        # Under perspective the facing sides are judged from the cell's centre. Drawing a face that
        # turns slightly away cannot change the outline (it lies inside the box's own projection),
        # it only costs time, and a face that turns toward the viewer is never left out.
        facing = view.facing((pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5))
        signs = (_sign(facing[0]), _sign(facing[1]), _sign(facing[2]))
        if _hidden(pos, signs, full):
            continue
        if block not in boxes:
            boxes[block] = _boxes(block)
        for box in boxes[block]:
            for face in _faces(box, signs):
                corners = [view.screen((pos[0] + c[0], pos[1] + c[1], pos[2] + c[2])) for c in face]
                draw.polygon([(cx - left, cy - top) for cx, cy in corners], fill=255)
    return mask, view.block_pixels


def normalise(mask: Image.Image, block_pixels: float = 0.0) -> Outline:
    """Crop a mask to its build and scale it to the common comparison height."""
    box = mask.getbbox()
    if box is None:
        raise ValueError("the outline is empty")
    cropped = mask.crop(box)
    factor = NORM_HEIGHT / cropped.height
    resized = cropped.resize((max(1, round(cropped.width * factor)), NORM_HEIGHT), Image.BILINEAR)
    return Outline(resized.point(lambda v: 255 if v >= 128 else 0), block_pixels * factor)


def side_by_side_masks(a: Outline, b: Outline) -> tuple[Image.Image, Image.Image]:
    """Both outlines on one canvas size, centred on the same vertical line."""
    width = max(a.width, b.width)
    placed = []
    for outline in (a, b):
        canvas = Image.new("L", (width, NORM_HEIGHT), 0)
        canvas.paste(outline.mask, ((width - outline.width) // 2, 0))
        placed.append(canvas)
    return placed[0], placed[1]


def _count(mask: Image.Image) -> int:
    return mask.histogram()[255]


def overlap(a: Outline, b: Outline) -> float:
    """Shared area over combined area (1.0 is the same outline)."""
    first, second = side_by_side_masks(a, b)
    union = _count(ImageChops.lighter(first, second))
    return _count(ImageChops.darker(first, second)) / union if union else 0.0


def widths(outline: Outline, bands: int) -> list[float]:
    """Width of the outline in each horizontal band, bottom band first, as a share of its height."""
    result = []
    for band in range(bands):
        bottom = NORM_HEIGHT - round(band * NORM_HEIGHT / bands)
        top = NORM_HEIGHT - round((band + 1) * NORM_HEIGHT / bands)
        box = outline.mask.crop((0, top, outline.width, bottom)).getbbox()
        result.append(0.0 if box is None else (box[2] - box[0]) / NORM_HEIGHT)
    return result


def tops(a: Outline, b: Outline, columns: int) -> tuple[list[float], list[float]]:
    """Height of each outline's top edge, left column first, as a share of the height. Measured with
    both outlines centred on one line and only where both have width, so a difference in width
    (reported by ``widths``) is not counted again here."""
    first, second = side_by_side_masks(a, b)
    boxes = [first.getbbox(), second.getbbox()]
    if boxes[0] is None or boxes[1] is None:
        return [0.0] * columns, [0.0] * columns
    start, end = max(boxes[0][0], boxes[1][0]), min(boxes[0][2], boxes[1][2])
    if end <= start:
        return [0.0] * columns, [0.0] * columns
    result: tuple[list[float], list[float]] = ([], [])
    for column in range(columns):
        left = start + round(column * (end - start) / columns)
        left = min(left, end - 1)  # a span narrower than the column count repeats its last pixel
        right = min(end, max(left + 1, start + round((column + 1) * (end - start) / columns)))
        for mask, heights in zip((first, second), result):
            box = mask.crop((left, 0, right, NORM_HEIGHT)).getbbox()
            heights.append(0.0 if box is None else (NORM_HEIGHT - box[1]) / NORM_HEIGHT)
    return result
