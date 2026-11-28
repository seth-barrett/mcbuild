"""Rotate, mirror, repeat and shift block cells, keeping block directions correct."""

from typing import Mapping

from mcbuild.blocks import format_block, parse_block

Pos = tuple[int, int, int]
Cells = dict[Pos, str]
Center = tuple[float, float]

CLOCKWISE = {"north": "east", "east": "south", "south": "west", "west": "north"}
MIRROR_PAIRS = {"x": ("east", "west"), "z": ("north", "south")}
SWAPPED_AXIS = {"x": "z", "z": "x"}
SWAPPED_HINGE = {"left": "right", "right": "left"}
SYMMETRIES = ("rotate2", "rotate4", "mirror_x", "mirror_z", "mirror_both")


class TransformError(ValueError):
    """Raised when a transform cannot land blocks on whole-block positions."""


def rotate_block(block: str, turns: int) -> str:
    """Turn a block's ``facing``/``axis`` a number of quarter turns clockwise (seen from above)."""
    block_id, props = parse_block(block)
    updated = dict(props)
    for _ in range(turns % 4):
        if updated.get("facing") in CLOCKWISE:
            updated["facing"] = CLOCKWISE[updated["facing"]]
        if updated.get("axis") in SWAPPED_AXIS:
            updated["axis"] = SWAPPED_AXIS[updated["axis"]]
    return format_block(block_id, updated)


def mirror_block(block: str, axis: str) -> str:
    """Flip a block's ``facing`` (and door hinge) for a mirror along ``axis``."""
    first, second = MIRROR_PAIRS[axis]
    block_id, props = parse_block(block)
    updated = dict(props)
    if updated.get("facing") == first:
        updated["facing"] = second
    elif updated.get("facing") == second:
        updated["facing"] = first
    if updated.get("hinge") in SWAPPED_HINGE:
        updated["hinge"] = SWAPPED_HINGE[updated["hinge"]]
    return format_block(block_id, updated)


def _is_whole(value: float) -> bool:
    return abs(value - round(value)) < 1e-9


def rotate_cells(cells: Mapping[Pos, str], turns: int, center: Center) -> Cells:
    """Rotate cells clockwise about a vertical axis through ``center`` (x, z).

    The centre may sit on a block or on a corner between blocks, but not
    halfway along an edge, or rotated blocks would land between positions.
    """
    cx, cz = center
    if not (_is_whole(cx + cz) and _is_whole(cx - cz)):
        raise TransformError("rotation centre must be whole numbers or both end in .5")
    rotated = dict(cells)
    for _ in range(turns % 4):
        rotated = {
            (round(cx - (z - cz)), y, round(cz + (x - cx))): rotate_block(block, 1)
            for (x, y, z), block in rotated.items()
        }
    return rotated


def mirror_cells(cells: Mapping[Pos, str], axis: str, center: Center) -> Cells:
    """Reflect cells across the plane through ``center`` perpendicular to ``axis``."""
    if axis not in MIRROR_PAIRS:
        raise TransformError("mirror axis must be 'x' or 'z'")
    doubled = 2 * center[0 if axis == "x" else 1]
    if not _is_whole(doubled):
        raise TransformError("mirror centre must be a whole or half block")
    pivot = round(doubled)
    if axis == "x":
        return {(pivot - x, y, z): mirror_block(block, "x") for (x, y, z), block in cells.items()}
    return {(x, y, pivot - z): mirror_block(block, "z") for (x, y, z), block in cells.items()}


def apply_symmetry(cells: Mapping[Pos, str], kind: str, center: Center) -> Cells:
    """Add rotated or mirrored copies so a part drawn once appears on every side."""
    if kind not in SYMMETRIES:
        raise TransformError(f"symmetry must be one of {', '.join(SYMMETRIES)}")
    if kind == "rotate4":
        copies = [rotate_cells(cells, turns, center) for turns in (1, 2, 3)]
    elif kind == "rotate2":
        copies = [rotate_cells(cells, 2, center)]
    elif kind == "mirror_both":
        across_x = mirror_cells(cells, "x", center)
        copies = [across_x, mirror_cells(cells, "z", center), mirror_cells(across_x, "z", center)]
    else:
        copies = [mirror_cells(cells, kind[-1], center)]
    merged = dict(cells)
    for copy in copies:
        merged.update(copy)
    return merged


def translate_cells(cells: Mapping[Pos, str], offset: Pos) -> Cells:
    dx, dy, dz = offset
    return {(x + dx, y + dy, z + dz): block for (x, y, z), block in cells.items()}


def repeat_cells(cells: Mapping[Pos, str], count: int, offset: Pos) -> Cells:
    """Stack ``count`` copies, each shifted by ``offset`` from the one before."""
    merged: Cells = {}
    for step in range(count):
        merged.update(translate_cells(cells, (offset[0] * step, offset[1] * step, offset[2] * step)))
    return merged
