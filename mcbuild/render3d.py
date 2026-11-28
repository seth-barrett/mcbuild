"""Textured render of a block grid from any compass angle and elevation, flat (orthographic)
or with perspective from a chosen distance.

Used to compare a blueprint against a reference image before anything is placed.
When Minecraft's own block models are available (``mcbuild textures`` copies them
from the local client jar) every block is drawn from its real model: the game's
geometry, the texture area on each face, the biome tint and the game's per-face
shading, with stair corners and fence/wall joins worked out as the game does.
Blocks the game data does not cover (modded blocks, chests and other blocks the
game draws in code) fall back to approximate boxes. Lighting is flat: the glow of
light sources and shadows are not simulated.
"""

import math
from dataclasses import dataclass
from typing import Iterator, Mapping

from PIL import Image, ImageChops

from mcbuild.assets import BlockModels
from mcbuild.blocks import is_air, parse_block
from mcbuild.quads import EMPTY, NORMALS, BakedBlock, Quad, bake_parts, direction_of, legacy_block
from mcbuild.states import resolve_states
from mcbuild.textures import TextureSet, tint_for

Pos = tuple[int, int, int]
Vec = tuple[float, float, float]
Grid = Mapping[Pos, str]

BACKGROUND = (236, 240, 244, 255)
TARGET_SIZE = 1000
MIN_SCALE, MAX_SCALE = 5.0, 28.0
MAX_EXPLICIT_SCALE = 64.0
MAX_CANVAS_PIXELS = 40_000_000
MIN_PITCH, MAX_PITCH = -85.0, 85.0  # negative pitch looks up at the build from below (eave undersides)
# The game's fixed brightness per face direction.
SHADES = {"up": 1.0, "down": 0.5, "north": 0.8, "south": 0.8, "east": 0.6, "west": 0.6}
SEAM_COVER = 1.2  # pixels each face is widened by, so rounding leaves no gaps
EPSILON = 1e-6
SEE_THROUGH = ("leaves", "glass", "ice", "slime", "honey", "spawner", "barrier")
SELF_CULLING = ("glass", "ice", "slime_block", "honey_block")  # hide faces against the same block
INVISIBLE = ("light", "barrier", "structure_void", "moving_piston")


@dataclass(frozen=True)
class Camera:
    """Where the viewer stands: ``yaw`` degrees clockwise from south (0 = south of the
    build looking north, 90 = east, 180 = north, 270 = west), ``pitch`` degrees above
    the horizon (negative: below it, looking up), ``scale`` pixels per block (None picks one to fit). ``distance`` is how far
    the eye is from the build's centre in blocks, for perspective like a screenshot; None
    draws a flat (orthographic) view, as if from very far away."""

    yaw: float = 45.0
    pitch: float = 30.0
    scale: float | None = None
    distance: float | None = None

    def axes(self) -> tuple[Vec, Vec, Vec]:
        """Unit vectors for screen-right, screen-up and toward-the-viewer."""
        if not MIN_PITCH <= self.pitch <= MAX_PITCH:
            raise ValueError(f"pitch must be between {MIN_PITCH:g} and {MAX_PITCH:g} degrees")
        t, p = math.radians(self.yaw), math.radians(self.pitch)
        right = (math.cos(t), 0.0, -math.sin(t))
        up = (-math.sin(t) * math.sin(p), math.cos(p), -math.cos(t) * math.sin(p))
        toward = (math.sin(t) * math.cos(p), math.sin(p), math.cos(t) * math.cos(p))
        return right, up, toward


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


@dataclass(frozen=True)
class View:
    """Projects grid points to canvas pixels for one camera."""

    right: Vec
    up: Vec
    toward: Vec
    scale: float
    eye: Vec | None = None  # None: orthographic
    distance: float = 1.0   # eye to build centre, for perspective

    @property
    def block_pixels(self) -> float:
        """About how many pixels one block spans at the build's centre."""
        return self.scale if self.eye is None else self.scale / self.distance

    def screen(self, point: Vec) -> tuple[float, float]:
        if self.eye is None:
            return _dot(point, self.right) * self.scale, -_dot(point, self.up) * self.scale
        offset = (point[0] - self.eye[0], point[1] - self.eye[1], point[2] - self.eye[2])
        depth = -_dot(offset, self.toward)
        if depth <= EPSILON:
            raise ValueError("part of the build is behind the camera; use a larger distance")
        return _dot(offset, self.right) * self.scale / depth, -_dot(offset, self.up) * self.scale / depth

    def facing(self, point: Vec) -> Vec:
        """The direction from a point toward the viewer."""
        if self.eye is None:
            return self.toward
        return (self.eye[0] - point[0], self.eye[1] - point[1], self.eye[2] - point[2])

    def depth(self, point: Vec) -> float:
        """Larger is nearer the viewer, for drawing far things first."""
        if self.eye is None:
            return _dot(point, self.toward)
        return -math.dist(point, self.eye)


def _solid_cells(grid: Grid) -> dict[Pos, str]:
    solids = {pos: block for pos, block in grid.items() if not is_air(block)}
    if not solids:
        raise ValueError("nothing to render: the grid has no solid blocks")
    lo = [min(pos[i] for pos in solids) for i in range(3)]
    return {(x - lo[0], y - lo[1], z - lo[2]): block for (x, y, z), block in solids.items()}


def _corners(size: Pos) -> Iterator[Vec]:
    for x in (0, size[0]):
        for y in (0, size[1]):
            for z in (0, size[2]):
                yield (float(x), float(y), float(z))


def eye_for(camera: Camera, size: Pos, toward: Vec) -> Vec | None:
    """Where a perspective camera's eye sits, in grid coordinates (None when orthographic)."""
    if camera.distance is None:
        return None
    reach = math.hypot(*size) / 2
    if not math.isfinite(camera.distance) or camera.distance <= reach + 1:
        raise ValueError(f"distance must be more than {reach + 1:.1f} blocks so the whole build is in front "
                         "of the camera")
    centre = (size[0] / 2, size[1] / 2, size[2] / 2)
    return (centre[0] + toward[0] * camera.distance, centre[1] + toward[1] * camera.distance,
            centre[2] + toward[2] * camera.distance)


def fit_view(camera: Camera, size: Pos, target: float = TARGET_SIZE,
             limits: tuple[float, float] = (MIN_SCALE, MAX_SCALE)) -> View:
    """The projection for this camera, scaled so the build spans about ``target`` pixels."""
    right, up, toward = camera.axes()
    eye = eye_for(camera, size, toward)
    # Perspective divides by depth, so pixels per block at the centre are scale / distance.
    per_block = camera.distance if eye is not None and camera.distance is not None else 1.0
    if camera.scale is not None:
        if not 1.0 <= camera.scale <= MAX_EXPLICIT_SCALE:
            raise ValueError(f"scale must be between 1 and {MAX_EXPLICIT_SCALE:g} pixels per block")
        return View(right, up, toward, float(camera.scale) * per_block, eye, per_block)
    unit = View(right, up, toward, 1.0, eye, per_block)
    points = [unit.screen(corner) for corner in _corners(size)]
    extent = max(max(p[0] for p in points) - min(p[0] for p in points),
                 max(p[1] for p in points) - min(p[1] for p in points))
    low, high = limits
    scale = max(low * per_block, min(high * per_block, target / extent))
    return View(right, up, toward, scale, eye, per_block)


def _source(texture: Image.Image, uv: tuple[float, float, float, float], rotation: int) -> Image.Image:
    """The texture area a face shows, mirrored and turned as the model asks."""
    width, height = texture.size
    u0, v0, u1, v1 = (min(max(value, 0.0), 1.0) for value in uv)
    left = min(round(min(u0, u1) * width), width - 1)
    top = min(round(min(v0, v1) * height), height - 1)
    right = max(left + 1, round(max(u0, u1) * width))
    bottom = max(top + 1, round(max(v0, v1) * height))
    image = texture.crop((left, top, right, bottom))
    if u0 > u1:
        image = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if v0 > v1:
        image = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    return image.rotate(-rotation, expand=True) if rotation else image


def _warp(source: Image.Image, a: tuple[float, float],
          b: tuple[float, float]) -> tuple[Image.Image, tuple[float, float]] | None:
    """Warp an image onto the parallelogram spanned by screen vectors ``a`` and ``b``.

    Returns the sprite and where its top-left sits relative to the face's first corner.
    """
    grow_a = 1 + SEAM_COVER / max(math.hypot(*a), EPSILON)
    grow_b = 1 + SEAM_COVER / max(math.hypot(*b), EPSILON)
    shift = (-(a[0] * (grow_a - 1) + b[0] * (grow_b - 1)) / 2, -(a[1] * (grow_a - 1) + b[1] * (grow_b - 1)) / 2)
    a, b = (a[0] * grow_a, a[1] * grow_a), (b[0] * grow_b, b[1] * grow_b)
    det = a[0] * b[1] - a[1] * b[0]
    if abs(det) < EPSILON:
        return None
    xs, ys = (0.0, a[0], b[0], a[0] + b[0]), (0.0, a[1], b[1], a[1] + b[1])
    ox, oy = -min(xs), -min(ys)
    size = (math.ceil(max(xs) + ox) + 1, math.ceil(max(ys) + oy) + 1)
    tw, th = source.size
    coefficients = (
        tw * b[1] / det, -tw * b[0] / det, tw * (-b[1] * ox + b[0] * oy) / det,
        -th * a[1] / det, th * a[0] / det, th * (a[1] * ox - a[0] * oy) / det,
    )
    sprite = source.transform(size, Image.AFFINE, coefficients, resample=Image.NEAREST)
    return sprite, (shift[0] - ox, shift[1] - oy)


def _multiply(image: Image.Image, colour: tuple[int, int, int]) -> Image.Image:
    return ImageChops.multiply(image, Image.new("RGBA", image.size, (*colour, 255)))


class _Blocks:
    """Baked geometry and occlusion for each block state in the scene."""

    def __init__(self, textures: TextureSet, models: BlockModels | None) -> None:
        self.textures = textures
        self._models = models
        self._baked: dict[str, BakedBlock] = {}
        self._occludes: dict[str, bool] = {}
        self._ids: dict[str, str] = {}

    def block_id(self, block: str) -> str:
        if block not in self._ids:
            self._ids[block] = parse_block(block)[0]
        return self._ids[block]

    def baked(self, block: str) -> BakedBlock:
        if block not in self._baked:
            self._baked[block] = self._bake(block)
        return self._baked[block]

    def _bake(self, block: str) -> BakedBlock:
        parts = self._models.parts(block) if self._models is not None else None
        if parts is None:
            return legacy_block(block, self.textures)
        baked = bake_parts(parts)
        if baked.quads:
            return baked
        name = self.block_id(block).split(":", 1)[1]
        if name in INVISIBLE:
            return EMPTY
        particle = next((part.particle for part in parts if part.particle), "")  # chests, water, signs...
        return legacy_block(block, self.textures, particle)

    def occludes(self, block: str) -> bool:
        """Whether the block is an opaque full cube that hides the faces touching it."""
        if block not in self._occludes:
            baked, name = self.baked(block), self.block_id(block)
            self._occludes[block] = (
                baked.full_cube and not any(word in name for word in SEE_THROUGH)
                and all(self.textures.is_opaque(texture) for texture in baked.full_textures)
            )
        return self._occludes[block]

    def hides(self, block: str, neighbour: str) -> bool:
        if self.occludes(neighbour):
            return True
        name = self.block_id(block)
        return (self.block_id(neighbour) == name and self.baked(block).full_cube
                and any(word in name for word in SELF_CULLING) and "pane" not in name)


class _Painter:
    """Draws quads onto the canvas, reusing warped sprites between identical faces."""

    def __init__(self, canvas: Image.Image, view: View, origin: tuple[float, float], textures: TextureSet) -> None:
        self._canvas = canvas
        self._view = view
        self._origin = origin
        self._textures = textures
        self._sprites: dict[tuple, tuple[Image.Image, tuple[float, float]] | None] = {}
        self._sources: dict[tuple, Image.Image] = {}

    def _paste(self, sprite: Image.Image, at: tuple[float, float]) -> None:
        x, y = round(self._origin[0] + at[0]), round(self._origin[1] + at[1])
        if x >= 0 and y >= 0:
            self._canvas.alpha_composite(sprite, dest=(x, y))

    def quad(self, cell: Pos, block: str, quad: Quad, tint: tuple[int, int, int] | None) -> None:
        texture_key, texture = self._textures.get(quad.texture, block)
        if self._view.eye is not None:
            self._perspective_quad(cell, quad, tint, texture_key, texture)
            return
        key = (texture_key, quad.corners, quad.uv, quad.rotation, quad.normal, quad.shade, tint)
        if key not in self._sprites:
            self._sprites[key] = self._sprite(texture, quad, tint)
        cached = self._sprites[key]
        if cached is not None:
            base = self._view.screen((float(cell[0]), float(cell[1]), float(cell[2])))
            self._paste(cached[0], (base[0] + cached[1][0], base[1] + cached[1][1]))

    def _perspective_quad(self, cell: Pos, quad: Quad, tint: tuple[int, int, int] | None,
                          texture_key: object, texture: Image.Image) -> None:
        """Each face is drawn as the parallelogram through three of its projected corners; faces
        are one block or smaller, so the error against true perspective is a pixel or two."""
        key = (texture_key, quad.uv, quad.rotation, quad.normal, quad.shade, tint)
        if key not in self._sources:
            self._sources[key] = self._shaded(texture, quad, tint)
        p0, p1, p3 = (self._view.screen((cell[0] + c[0], cell[1] + c[1], cell[2] + c[2])) for c in quad.corners)
        warped = _warp(self._sources[key], (p1[0] - p0[0], p1[1] - p0[1]), (p3[0] - p0[0], p3[1] - p0[1]))
        if warped is not None:
            self._paste(warped[0], (p0[0] + warped[1][0], p0[1] + warped[1][1]))

    @staticmethod
    def _shaded(texture: Image.Image, quad: Quad, tint: tuple[int, int, int] | None) -> Image.Image:
        source = _source(texture, quad.uv, quad.rotation)
        if tint is not None:
            source = _multiply(source, tint)
        shade = SHADES[direction_of(quad.normal)] if quad.shade else 1.0
        if shade < 1.0:
            level = round(255 * shade)
            source = _multiply(source, (level, level, level))
        return source

    def _sprite(self, texture: Image.Image, quad: Quad,
                tint: tuple[int, int, int] | None) -> tuple[Image.Image, tuple[float, float]] | None:
        source = self._shaded(texture, quad, tint)
        p0, p1, p3 = (self._view.screen(corner) for corner in quad.corners)
        warped = _warp(source, (p1[0] - p0[0], p1[1] - p0[1]), (p3[0] - p0[0], p3[1] - p0[1]))
        return None if warped is None else (warped[0], (p0[0] + warped[1][0], p0[1] + warped[1][1]))


def _neighbour(cells: Mapping[Pos, str], pos: Pos, direction: str) -> str | None:
    dx, dy, dz = NORMALS[direction]
    return cells.get((pos[0] + int(dx), pos[1] + int(dy), pos[2] + int(dz)))


def _draw_cell(painter: _Painter, blocks: _Blocks, cells: Mapping[Pos, str], pos: Pos, view: View) -> None:
    block = cells[pos]
    baked = blocks.baked(block)
    toward = view.facing((pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5))
    for quad in sorted(baked.quads, key=lambda q: _dot(q.centre, toward)):
        centre = (pos[0] + quad.centre[0], pos[1] + quad.centre[1], pos[2] + quad.centre[2])
        if _dot(quad.normal, view.facing(centre)) <= EPSILON:
            continue
        if quad.cullface is not None:
            neighbour = _neighbour(cells, pos, quad.cullface)
            if neighbour is not None and blocks.hides(block, neighbour):
                continue
        painter.quad(pos, block, quad, tint_for(block) if quad.tinted else None)


def render_scene(grid: Grid, camera: Camera = Camera(), textures: TextureSet | None = None,
                 models: BlockModels | None = None) -> Image.Image:
    """Render the grid as seen by ``camera``, from the game's models when ``models`` has them."""
    cells = resolve_states(_solid_cells(grid))
    size = (max(p[0] for p in cells) + 1, max(p[1] for p in cells) + 1, max(p[2] for p in cells) + 1)
    view = fit_view(camera, size)
    points = [view.screen(corner) for corner in _corners(size)]
    margin = 2 * view.block_pixels
    min_x, min_y = min(p[0] for p in points) - margin, min(p[1] for p in points) - margin
    width = math.ceil(max(p[0] for p in points) - min_x + margin)
    height = math.ceil(max(p[1] for p in points) - min_y + margin)
    if width * height > MAX_CANVAS_PIXELS:
        raise ValueError(f"render would be {width}x{height} pixels; use a smaller --scale")
    canvas = Image.new("RGBA", (width, height), BACKGROUND)
    blocks = _Blocks(textures or TextureSet(), models)
    painter = _Painter(canvas, view, (-min_x, -min_y), blocks.textures)
    for pos in sorted(cells, key=lambda pos: view.depth((pos[0] + 0.5, pos[1] + 0.5, pos[2] + 0.5))):
        _draw_cell(painter, blocks, cells, pos, view)
    return canvas


def side_by_side(reference: Image.Image, render: Image.Image, height: int = 1000) -> Image.Image:
    """The reference image and the render at the same height, for direct comparison."""
    def fitted(image: Image.Image) -> Image.Image:
        return image.convert("RGBA").resize((max(1, round(image.width * height / image.height)), height), Image.LANCZOS)

    left, right = fitted(reference), fitted(render)
    sheet = Image.new("RGBA", (left.width + right.width, height), BACKGROUND)
    sheet.paste(left, (0, 0))
    sheet.paste(right, (left.width, 0))
    return sheet


def zoom_tiles(image: Image.Image, rows: int, cols: int, factor: float = 2.0,
               overlap: float = 0.1) -> list[tuple[str, Image.Image]]:
    """Cut an image into an enlarged grid of overlapping tiles, to read fine detail."""
    if not (1 <= rows <= 8 and 1 <= cols <= 8 and 1.0 <= factor <= 6.0):
        raise ValueError("rows and cols must be 1-8 and factor 1-6")
    tile_w, tile_h = image.width / cols, image.height / rows
    pad_w, pad_h = tile_w * overlap, tile_h * overlap
    tiles = []
    for row in range(rows):
        for col in range(cols):
            box = (max(0, round(col * tile_w - pad_w)), max(0, round(row * tile_h - pad_h)),
                   min(image.width, round((col + 1) * tile_w + pad_w)),
                   min(image.height, round((row + 1) * tile_h + pad_h)))
            tile = image.crop(box)
            enlarged = tile.resize((round(tile.width * factor), round(tile.height * factor)), Image.LANCZOS)
            tiles.append((f"r{row + 1}c{col + 1}", enlarged))
    return tiles
