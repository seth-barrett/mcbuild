"""Blueprint parts. Each expander turns one part spec into ``{(x, y, z): block}``.

Axes follow Minecraft: +x east, +y up, +z south.
"""

from itertools import product
from typing import Callable, Iterator, Mapping

from mcbuild.blocks import block_id_of, block_path, normalize_block, parse_block, with_props

Pos = tuple[int, int, int]
Cells = dict[Pos, str]

MAX_PART_SIDE = 256
MAX_PART_VOLUME = 2_000_000
AXES = ("x", "z")
FACINGS = ("north", "south", "east", "west")


class PartError(ValueError):
    """Raised when a part spec is malformed."""


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _to_vec(value: object, label: str) -> Pos:
    if not (isinstance(value, list) and len(value) == 3 and all(_is_int(v) for v in value)):
        raise PartError(f"'{label}' must be a list of three integers")
    return (value[0], value[1], value[2])


def _vec(spec: Mapping, key: str) -> Pos:
    return _to_vec(spec.get(key), key)


def _block(spec: Mapping, key: str = "block", default: str | None = None) -> str:
    value = spec.get(key, default)
    if value is None:
        raise PartError(f"'{key}' is required")
    return normalize_block(value)


def _optional_block(spec: Mapping, key: str) -> str | None:
    return normalize_block(spec[key]) if spec.get(key) is not None else None


def _int(spec: Mapping, key: str, default: int | None = None, minimum: int = 0,
         maximum: int = MAX_PART_SIDE) -> int:
    value = spec.get(key, default)
    if not _is_int(value) or not minimum <= value <= maximum:
        raise PartError(f"'{key}' must be an integer from {minimum} to {maximum}")
    return value


def _choice(spec: Mapping, key: str, options: tuple[str, ...], default: str) -> str:
    value = spec.get(key, default)
    if value not in options:
        raise PartError(f"'{key}' must be one of {', '.join(options)}")
    return value


def _span(spec: Mapping) -> tuple[Pos, Pos]:
    """The part's corners, refused up front if expanding it would be huge."""
    a, b = _vec(spec, "from"), _vec(spec, "to")
    lo = (min(a[0], b[0]), min(a[1], b[1]), min(a[2], b[2]))
    hi = (max(a[0], b[0]), max(a[1], b[1]), max(a[2], b[2]))
    dims = [hi[i] - lo[i] + 1 for i in range(3)]
    if max(dims) > MAX_PART_SIDE or dims[0] * dims[1] * dims[2] > MAX_PART_VOLUME:
        raise PartError(
            f"part spans {dims[0]}x{dims[1]}x{dims[2]}; the limit is {MAX_PART_SIDE} per side "
            f"and {MAX_PART_VOLUME} blocks of volume"
        )
    return lo, hi


def _cells(lo: Pos, hi: Pos) -> Iterator[Pos]:
    return product(*(range(lo[i], hi[i] + 1) for i in range(3)))


def _boundary_count(pos: Pos, lo: Pos, hi: Pos, axes: tuple[int, ...]) -> int:
    return sum(1 for i in axes if pos[i] in (lo[i], hi[i]))


def _faced(block: str, facing: str) -> str:
    """Point stairs in a direction; other blocks have no facing to set."""
    return with_props(block, facing=facing) if block_path(block).endswith("_stairs") else block


def _slab_for(block: str) -> str:
    block_id = block_id_of(block)
    return block_id[: -len("_stairs")] + "_slab" if block_id.endswith("_stairs") else block


def expand_box(spec: Mapping) -> Cells:
    lo, hi = _span(spec)
    block = _block(spec)
    return {pos: block for pos in _cells(lo, hi)}


def expand_hollow_box(spec: Mapping) -> Cells:
    """All six faces of a box."""
    lo, hi = _span(spec)
    block = _block(spec)
    return {p: block for p in _cells(lo, hi) if _boundary_count(p, lo, hi, (0, 1, 2)) >= 1}


FACEABLE = ("_stairs", "_fence_gate", "_trapdoor", "_door", "campfire", "ladder", "_wall_banner", "_wall_sign")
OUTWARD = {"south": "south", "north": "north", "east": "east", "west": "west"}
INWARD = {"south": "north", "north": "south", "east": "west", "west": "east"}
LOG_ENDINGS = ("_log", "_wood", "_stem", "_hyphae")


def _side(pos: Pos, lo: Pos, hi: Pos) -> str:
    x, _, z = pos
    if z == hi[2]:
        return "south"
    if z == lo[2]:
        return "north"
    return "east" if x == hi[0] else "west"


def _wall_block(chosen: str, side: str, facing: str | None, along_axis: bool) -> str:
    given = parse_block(chosen)[1]  # a state written on the block itself wins
    if facing is not None and "facing" not in given and block_path(chosen).endswith(FACEABLE):
        chosen = with_props(chosen, facing=(OUTWARD if facing == "out" else INWARD)[side])
    if along_axis and "axis" not in given and block_path(chosen).endswith(LOG_ENDINGS):
        chosen = with_props(chosen, axis="x" if side in ("south", "north") else "z")
    return chosen


def expand_walls(spec: Mapping) -> Cells:
    """The four vertical sides of a box, no floor or ceiling.

    ``stripes`` cycles blocks along each side (counted from ``from``); ``corners`` sets the four
    corner columns; ``facing`` "out" or "in" turns stairs, gates, trapdoors and the like to face away
    from or into the box; ``axis`` "along" lays logs along each side (beams).
    """
    lo, hi = _span(spec)
    block = _block(spec)
    stripes = spec.get("stripes")
    if stripes is not None and (not isinstance(stripes, list) or not stripes):
        raise PartError("'stripes' must be a non-empty list of blocks")
    pattern = [normalize_block(b) for b in stripes] if stripes else [block]
    corners = _optional_block(spec, "corners")
    facing = spec.get("facing")
    if facing not in (None, "out", "in"):
        raise PartError("'facing' on walls must be 'out' or 'in'")
    if spec.get("axis") not in (None, "along"):
        raise PartError("'axis' on walls must be 'along'")
    cells: Cells = {}
    for pos in _cells(lo, hi):
        edges = _boundary_count(pos, lo, hi, (0, 2))
        if edges == 0:
            continue
        side = _side(pos, lo, hi)
        along = pos[0] - lo[0] if side in ("south", "north") else pos[2] - lo[2]
        chosen = corners if edges == 2 and corners is not None else pattern[along % len(pattern)]
        cells[pos] = _wall_block(chosen, side, facing, spec.get("axis") == "along")
    return cells


def expand_frame(spec: Mapping) -> Cells:
    """The twelve edges of a box, e.g. timber framing."""
    lo, hi = _span(spec)
    block = _block(spec)
    return {p: block for p in _cells(lo, hi) if _boundary_count(p, lo, hi, (0, 1, 2)) >= 2}


def expand_clear(spec: Mapping) -> Cells:
    """Carve a box out to air (doorways, window holes, hollow interiors)."""
    return expand_box({**spec, "block": "air"})


def _roof_pos(along: int, a: int, y: int, cross: int, c: int) -> Pos:
    coords = {along: a, 1: y, cross: c}
    return (coords[0], coords[1], coords[2])


def expand_gable_roof(spec: Mapping) -> Cells:
    """Two slopes meeting at a ridge that runs along ``axis``.

    ``from``/``to`` give the footprint (include any overhang); the roof starts
    at the lower y. ``gable`` optionally fills the triangular end walls.
    """
    lo, hi = _span(spec)
    block = _block(spec)
    ridge = _block(spec, "ridge", default=_slab_for(block))
    gable = _optional_block(spec, "gable")
    inset = _int(spec, "gable_inset", default=0)
    axis = _choice(spec, "axis", AXES, "x")
    along, cross = (0, 2) if axis == "x" else (2, 0)
    low_facing, high_facing = ("south", "north") if axis == "x" else ("east", "west")
    if inset * 2 >= hi[along] - lo[along] + 1:
        raise PartError("'gable_inset' must be less than half the roof's length")

    cells: Cells = {}
    width = hi[cross] - lo[cross] + 1
    for layer in range((width + 1) // 2):
        c_lo, c_hi, y = lo[cross] + layer, hi[cross] - layer, lo[1] + layer
        if gable is not None:
            for a in (lo[along] + inset, hi[along] - inset):
                for c in range(c_lo + 1, c_hi):
                    cells[_roof_pos(along, a, y, cross, c)] = gable
        for a in range(lo[along], hi[along] + 1):
            if c_lo == c_hi:
                cells[_roof_pos(along, a, y, cross, c_lo)] = ridge
            else:
                cells[_roof_pos(along, a, y, cross, c_lo)] = _faced(block, low_facing)
                cells[_roof_pos(along, a, y, cross, c_hi)] = _faced(block, high_facing)
    return cells


def expand_hip_roof(spec: Mapping) -> Cells:
    """Four slopes stepping inward on every side; ``top`` caps the peak.

    ``max_layers`` stops the roof early, leaving a flat-topped skirt. ``ridge`` replaces the corner
    of every layer (hip ridges up the diagonals) and ``ridge_cap`` sits on top of each ridge block.
    """
    lo, hi = _span(spec)
    block = _block(spec)
    top = _block(spec, "top", default=_slab_for(block))
    ridge, cap = _optional_block(spec, "ridge"), _optional_block(spec, "ridge_cap")

    cells: Cells = {}
    full_height = (min(hi[0] - lo[0], hi[2] - lo[2]) + 2) // 2
    layers = min(full_height, _int(spec, "max_layers", default=full_height, minimum=1))
    for layer in range(layers):
        x0, x1, z0, z1, y = lo[0] + layer, hi[0] - layer, lo[2] + layer, hi[2] - layer, lo[1] + layer
        if x0 == x1 or z0 == z1:
            cells.update({(x, y, z): top for x in range(x0, x1 + 1) for z in range(z0, z1 + 1)})
            break
        for x in range(x0, x1 + 1):
            cells[(x, y, z0)] = _faced(block, "south")
            cells[(x, y, z1)] = _faced(block, "north")
        for z in range(z0 + 1, z1):
            cells[(x0, y, z)] = _faced(block, "east")
            cells[(x1, y, z)] = _faced(block, "west")
        for x, z in ((x0, z0), (x0, z1), (x1, z0), (x1, z1)):
            if ridge is not None:
                cells[(x, y, z)] = ridge
            if cap is not None:
                cells[(x, y + 1, z)] = cap
    return cells


def _fill_under(spec: Mapping) -> tuple[str | None, int]:
    return _optional_block(spec, "fill"), _int(spec, "fill_from", default=0)


def _toward_centre(x: int, z: int, lo: Pos, hi: Pos) -> str:
    """Which way is inward from the nearest edge of a rectangle."""
    from_west, from_east, from_north, from_south = x - lo[0], hi[0] - x, z - lo[2], hi[2] - z
    if min(from_west, from_east) <= min(from_north, from_south):
        return "east" if from_west <= from_east else "west"
    return "south" if from_north <= from_south else "north"


def expand_swept_roof(spec: Mapping) -> Cells:
    """A shallow hipped skirt whose eaves sweep up at the corners (East Asian roofs).

    The surface climbs half a block per block inward for ``depth`` blocks, built
    from bottom and top slabs. Each corner is raised ``lift`` half-blocks, fading
    along the eave. ``fill`` packs solid blocks under the surface for cells at
    least ``fill_from`` blocks in from the eave. The centre is left open.
    """
    lo, hi = _span(spec)
    slab = _block(spec)
    if not block_path(slab).endswith("_slab"):
        raise PartError("'block' must be a slab")
    depth = _int(spec, "depth", minimum=1)
    lift = _int(spec, "lift", default=4, maximum=16)
    fill, fill_from = _fill_under(spec)
    shingle = _optional_block(spec, "shingles")
    if shingle is not None and not block_path(shingle).endswith("_stairs"):
        raise PartError("'shingles' must be a stairs block")

    cells: Cells = {}
    for x, z in product(range(lo[0], hi[0] + 1), range(lo[2], hi[2] + 1)):
        across = sorted((min(x - lo[0], hi[0] - x), min(z - lo[2], hi[2] - z)))
        inward, along = across[0], across[1]
        if inward >= depth:
            continue
        half_steps = inward + max(0, lift - along - inward)
        y = lo[1] + half_steps // 2
        filled = fill is not None and inward >= fill_from
        if half_steps % 2 and filled:
            cells[(x, y, z)] = fill  # a top slab on the fill would leave a half-block slot
        elif shingle is not None and not half_steps % 2 and (x + z) % 2 == 0:
            cells[(x, y, z)] = with_props(shingle, facing=_toward_centre(x, z, lo, hi))
        else:
            cells[(x, y, z)] = with_props(slab, type="top" if half_steps % 2 else "bottom")
        if filled:
            cells.update({(x, below, z): fill for below in range(lo[1], y)})
    return cells


def _disk(radius: float) -> frozenset[tuple[int, int]]:
    reach = int(radius) + 1
    limit = radius * radius + radius
    return frozenset(
        (dx, dz)
        for dx in range(-reach, reach + 1)
        for dz in range(-reach, reach + 1)
        if dx * dx + dz * dz <= limit
    )


def _ring(disk: frozenset[tuple[int, int]]) -> frozenset[tuple[int, int]]:
    neighbours = ((1, 0), (-1, 0), (0, 1), (0, -1))
    return frozenset(
        (dx, dz) for dx, dz in disk if any((dx + nx, dz + nz) not in disk for nx, nz in neighbours)
    )


def _radius(spec: Mapping) -> float:
    value = spec.get("radius")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 64:
        raise PartError("'radius' must be a number between 0 and 64")
    return float(value)


def expand_cylinder(spec: Mapping) -> Cells:
    """Vertical cylinder; ``center`` is the middle of its base. ``hollow`` keeps only the wall."""
    cx, cy, cz = _vec(spec, "center")
    block = _block(spec)
    height = _int(spec, "height", minimum=1)
    disk = _disk(_radius(spec))
    footprint = _ring(disk) if spec.get("hollow", False) else disk
    return {(cx + dx, cy + dy, cz + dz): block for dx, dz in footprint for dy in range(height)}


def expand_cone_roof(spec: Mapping) -> Cells:
    """Cone tapering from ``radius`` at the base to a point, e.g. a tower cap."""
    cx, cy, cz = _vec(spec, "center")
    block = _block(spec)
    height = _int(spec, "height", minimum=1)
    radius = _radius(spec)
    cells: Cells = {}
    for layer in range(height):
        layer_radius = radius * (1 - layer / height)
        cells.update({(cx + dx, cy + layer, cz + dz): block for dx, dz in _disk(layer_radius)})
    return cells


def expand_crenellations(spec: Mapping) -> Cells:
    """Alternating battlement blocks around the perimeter of a rectangle."""
    lo, hi = _span(spec)
    block = _block(spec)
    y = lo[1]
    return {
        (x, y, z): block
        for x in range(lo[0], hi[0] + 1)
        for z in range(lo[2], hi[2] + 1)
        if (x in (lo[0], hi[0]) or z in (lo[2], hi[2])) and (x - lo[0] + z - lo[2]) % 2 == 0
    }


def expand_door(spec: Mapping) -> Cells:
    """Both halves of a door; ``pos`` is the lower half."""
    x, y, z = _vec(spec, "pos")
    block = _block(spec)
    facing = _choice(spec, "facing", FACINGS, "south")
    hinge = _choice(spec, "hinge", ("left", "right"), "left")
    return {
        (x, y, z): with_props(block, facing=facing, hinge=hinge, half="lower"),
        (x, y + 1, z): with_props(block, facing=facing, hinge=hinge, half="upper"),
    }


def expand_blocks(spec: Mapping) -> Cells:
    """One block type at a list of positions."""
    block = _block(spec)
    positions = spec.get("at")
    if not isinstance(positions, list) or not positions:
        raise PartError("'at' must be a non-empty list of [x, y, z] positions")
    return {_to_vec(value, "at[]"): block for value in positions}


def expand_layers(spec: Mapping) -> Cells:
    """Text slices for irregular detail.

    ``layers`` runs bottom to top; each layer is a list of rows running north to
    south; each character is one block running west to east. Characters missing
    from ``palette`` (use space or '.') are left untouched.
    """
    ox, oy, oz = _vec(spec, "origin")
    palette = spec.get("palette")
    layers = spec.get("layers")
    if not isinstance(palette, dict) or not palette:
        raise PartError("'palette' must map single characters to blocks")
    if any(not isinstance(key, str) or len(key) != 1 for key in palette):
        raise PartError("'palette' keys must be single characters")
    if not isinstance(layers, list) or not all(
        isinstance(layer, list) and all(isinstance(row, str) for row in layer) for layer in layers
    ):
        raise PartError("'layers' must be a list of layers, each a list of row strings")
    blocks = {key: normalize_block(value) for key, value in palette.items()}
    return {
        (ox + dx, oy + dy, oz + dz): blocks[char]
        for dy, layer in enumerate(layers)
        for dz, row in enumerate(layer)
        for dx, char in enumerate(row)
        if char in blocks
    }


EXPANDERS: Mapping[str, Callable[[Mapping], Cells]] = {
    "box": expand_box,
    "hollow_box": expand_hollow_box,
    "walls": expand_walls,
    "frame": expand_frame,
    "clear": expand_clear,
    "gable_roof": expand_gable_roof,
    "hip_roof": expand_hip_roof,
    "swept_roof": expand_swept_roof,
    "cylinder": expand_cylinder,
    "cone_roof": expand_cone_roof,
    "crenellations": expand_crenellations,
    "door": expand_door,
    "blocks": expand_blocks,
    "layers": expand_layers,
}
