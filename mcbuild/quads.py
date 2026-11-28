"""Block models baked into flat textured quads in block space (0..1), ready to draw.

Each model face becomes one quad: three corners (the texture's top-left,
top-right and bottom-left), the area of the texture it shows, and the direction
it faces, after the element's own tilt and the block state's x/y rotation.
"""

import math
from dataclasses import dataclass
from typing import Mapping, Sequence

from mcbuild.assets import Element, ElementRotation, Face, ModelPart
from mcbuild.blocks import parse_block
from mcbuild.shapes import DIRECTIONS, Box, block_boxes, connecting_kind, is_cross_plant
from mcbuild.textures import TextureSet, legacy_tinted

Vec = tuple[float, float, float]
UNIT = 16.0
NORMALS: Mapping[str, Vec] = {
    "up": (0.0, 1.0, 0.0), "down": (0.0, -1.0, 0.0), "north": (0.0, 0.0, -1.0),
    "south": (0.0, 0.0, 1.0), "west": (-1.0, 0.0, 0.0), "east": (1.0, 0.0, 0.0),
}
FACE_NAMES = tuple(NORMALS)
CONNECTED_VALUES = ("true", "low", "tall")
# For each tilt axis, the two coordinates it turns (right-handed, as the game does).
ROTATION_PLANES: Mapping[str, tuple[int, int]] = {"x": (1, 2), "y": (2, 0), "z": (0, 1)}


@dataclass(frozen=True)
class Quad:
    corners: tuple[Vec, Vec, Vec]  # texture top-left, top-right, bottom-left
    centre: Vec
    texture: str
    uv: tuple[float, float, float, float]  # 0..1; reversed ranges mirror the texture
    rotation: int
    normal: Vec
    cullface: str | None
    shade: bool
    tinted: bool


@dataclass(frozen=True)
class BakedBlock:
    quads: tuple[Quad, ...]
    full_cube: bool = False
    full_textures: tuple[str, ...] = ()


EMPTY = BakedBlock(())


def direction_of(normal: Vec) -> str:
    """The face name closest to a direction vector."""
    axis = max(range(3), key=lambda i: abs(normal[i]))
    positive = normal[axis] >= 0
    return (("east", "west"), ("up", "down"), ("south", "north"))[axis][0 if positive else 1]


def _template(direction: str, lo: Vec, hi: Vec) -> tuple[Vec, Vec, Vec]:
    """Corners of a box face, ordered as the texture is laid on it seen from outside."""
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    return {
        "up": ((x0, y1, z0), (x1, y1, z0), (x0, y1, z1)),
        "down": ((x0, y0, z1), (x1, y0, z1), (x0, y0, z0)),
        "north": ((x1, y1, z0), (x0, y1, z0), (x1, y0, z0)),
        "south": ((x0, y1, z1), (x1, y1, z1), (x0, y0, z1)),
        "west": ((x0, y1, z0), (x0, y1, z1), (x0, y0, z0)),
        "east": ((x1, y1, z1), (x1, y1, z0), (x1, y0, z1)),
    }[direction]


def _default_uv(direction: str, lo: Vec, hi: Vec) -> tuple[float, float, float, float]:
    """The texture area the game uses for a face that does not list one."""
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    return {
        "down": (x0, UNIT - z1, x1, UNIT - z0),
        "up": (x0, z0, x1, z1),
        "north": (UNIT - x1, UNIT - y1, UNIT - x0, UNIT - y0),
        "south": (x0, UNIT - y1, x1, UNIT - y0),
        "west": (z0, UNIT - y1, z1, UNIT - y0),
        "east": (UNIT - z1, UNIT - y1, UNIT - z0, UNIT - y0),
    }[direction]


def _tidy(vector: Sequence[float]) -> Vec:
    return (round(vector[0], 6) + 0.0, round(vector[1], 6) + 0.0, round(vector[2], 6) + 0.0)


def _tilt(vector: Vec, rotation: ElementRotation, is_point: bool) -> Vec:
    """Turn a point (about the tilt origin, stretched as the game does) or a direction."""
    a, b = ROTATION_PLANES[rotation.axis]
    angle = math.radians(rotation.angle)
    cos, sin = math.cos(angle), math.sin(angle)
    origin = rotation.origin if is_point else (0.0, 0.0, 0.0)
    shifted = [vector[i] - origin[i] for i in range(3)]
    pa, pb = shifted[a], shifted[b]
    shifted[a], shifted[b] = pa * cos - pb * sin, pa * sin + pb * cos
    if is_point and rotation.rescale:
        shifted[a], shifted[b] = shifted[a] / cos, shifted[b] / cos
    return (shifted[0] + origin[0], shifted[1] + origin[1], shifted[2] + origin[2])


def _orient(vector: Vec, x_turn: int, y_turn: int, centre: float) -> Vec:
    """Apply a block state's rotation: x first, then y clockwise seen from above."""
    x, y, z = vector[0] - centre, vector[1] - centre, vector[2] - centre
    if x_turn:
        angle = math.radians(x_turn)
        y, z = y * math.cos(angle) + z * math.sin(angle), -y * math.sin(angle) + z * math.cos(angle)
    if y_turn:
        angle = math.radians(y_turn)
        x, z = x * math.cos(angle) - z * math.sin(angle), x * math.sin(angle) + z * math.cos(angle)
    return _tidy((x + centre, y + centre, z + centre))


def _locked(corners: tuple[Vec, Vec, Vec], normal: Vec) -> tuple[tuple[Vec, Vec, Vec], tuple, str]:
    """Rebuild a turned face as if it had been modelled in place, so its texture lines up with the world."""
    top_left, top_right, bottom_left = corners
    far = tuple(top_right[i] + bottom_left[i] - top_left[i] for i in range(3))
    points = (top_left, top_right, bottom_left, far)
    lo = _tidy([min(p[i] for p in points) for i in range(3)])
    hi = _tidy([max(p[i] for p in points) for i in range(3)])
    direction = direction_of(normal)
    return _template(direction, lo, hi), _default_uv(direction, lo, hi), direction


def _bake_face(element: Element, face: Face, part: ModelPart) -> Quad:
    lo, hi = element.start, element.end
    corners = _template(face.direction, lo, hi)
    uv = face.uv if face.uv is not None else _default_uv(face.direction, lo, hi)
    normal = NORMALS[face.direction]
    if element.rotation is not None:
        corners = tuple(_tilt(c, element.rotation, True) for c in corners)  # type: ignore[assignment]
        normal = _tilt(normal, element.rotation, False)
    corners = tuple(_orient(c, part.x, part.y, UNIT / 2) for c in corners)  # type: ignore[assignment]
    normal = _orient(normal, part.x, part.y, 0.0)
    cullface = direction_of(_orient(NORMALS[face.cullface], part.x, part.y, 0.0)) if face.cullface else None
    rotation = face.rotation
    if part.uvlock and element.rotation is None and (part.x or part.y):
        corners, uv, _ = _locked(corners, normal)
        rotation = 0
    scaled = tuple(_tidy([value / UNIT for value in c]) for c in corners)
    centre = _tidy([(scaled[1][i] + scaled[2][i]) / 2 for i in range(3)])
    return Quad(
        corners=scaled,  # type: ignore[arg-type]
        centre=centre,
        texture=face.texture,
        uv=(uv[0] / UNIT, uv[1] / UNIT, uv[2] / UNIT, uv[3] / UNIT),
        rotation=rotation,
        normal=normal,
        cullface=cullface,
        shade=element.shade,
        tinted=face.tinted,
    )


def _fills_cell(element: Element) -> bool:
    return (element.rotation is None and element.start == (0.0, 0.0, 0.0)
            and element.end == (UNIT, UNIT, UNIT) and len({f.direction for f in element.faces}) == 6)


def bake_parts(parts: Sequence[ModelPart]) -> BakedBlock:
    """Every face of every element of the block's model parts."""
    quads: list[Quad] = []
    full_textures: tuple[str, ...] = ()
    for part in parts:
        for element in part.elements:
            if _fills_cell(element):
                full_textures += tuple(face.texture for face in element.faces)
            quads.extend(_bake_face(element, face, part) for face in element.faces)
    return BakedBlock(tuple(quads), bool(full_textures), full_textures)


def _on_cell_edge(direction: str, lo: Vec, hi: Vec) -> bool:
    return {
        "up": hi[1] == UNIT, "down": lo[1] == 0, "north": lo[2] == 0,
        "south": hi[2] == UNIT, "west": lo[0] == 0, "east": hi[0] == UNIT,
    }[direction]


def _box_element(box: Box, top: str, side: str) -> Element:
    lo = (box[0] * UNIT, box[1] * UNIT, box[2] * UNIT)
    hi = (box[3] * UNIT, box[4] * UNIT, box[5] * UNIT)
    faces = []
    for direction in FACE_NAMES:
        key = top if direction in ("up", "down") else side
        cull = direction if _on_cell_edge(direction, lo, hi) else None
        faces.append(Face(direction, key, None, 0, cull, legacy_tinted(key)))
    return Element(lo, hi, tuple(faces), None, True)


def _cross(texture: str) -> tuple[Element, ...]:
    """The game's two crossed planes for flowers and grass."""
    tilt = ElementRotation((8.0, 8.0, 8.0), "y", 45.0, True)
    tinted = legacy_tinted(texture)

    def faces(*directions: str) -> tuple[Face, ...]:
        return tuple(Face(d, texture, (0.0, 0.0, UNIT, UNIT), 0, None, tinted) for d in directions)

    return (
        Element((0.8, 0.0, 8.0), (15.2, UNIT, 8.0), faces("north", "south"), tilt, False),
        Element((8.0, 0.0, 0.8), (8.0, UNIT, 15.2), faces("west", "east"), tilt, False),
    )


def legacy_block(block: str, textures: TextureSet, texture: str = "") -> BakedBlock:
    """Approximate boxes for blocks the game data does not cover (modded blocks, chests...).

    ``texture`` overrides the texture guessed from the block's name.
    """
    side = texture or textures.face(block, "side")[0]
    if is_cross_plant(block):
        return bake_parts([ModelPart(_cross(side), 0, 0, False)])
    top = texture or textures.face(block, "top")[0]
    props = parse_block(block)[1]
    joins = {d: props.get(d) in CONNECTED_VALUES for d in DIRECTIONS} if connecting_kind(block) else None
    elements = tuple(_box_element(box, top, side) for box in block_boxes(block, joins))
    return bake_parts([ModelPart(elements, 0, 0, False)])
