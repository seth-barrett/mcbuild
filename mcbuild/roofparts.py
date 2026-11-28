"""Roof and eave parts from tutorial pagodas: ribbed tile roofs and two-tier rafter eaves.

Both work in rings around a rectangle: ring 0 is the rectangle's edge, ring 1 one block in, and so on.
Each side of a ring is a row; ``along`` is a cell's position along its row, counted from the part's
``from`` corner so alternate columns line up between rings, and ``d`` is its distance to the row's
nearer end (0 at a corner).
"""

from typing import Iterator, Mapping

from mcbuild.blocks import block_path, with_props
from mcbuild.parts import Cells, PartError, _block, _int, _optional_block, _span

OUT = {"S": "south", "E": "east", "N": "north", "W": "west"}
ALONG_AXIS = {"S": "x", "N": "x", "E": "z", "W": "z"}
CROSS_AXIS = {"S": "z", "N": "z", "E": "x", "W": "x"}
LOGS = ("_log", "_wood", "_stem", "_hyphae")
MAX_LIFT = 8
MAX_REACH = 32
LOWER_TIER = 3  # the lower rafters reach this many blocks out from the wall

Ring = Iterator[tuple[str, int, int, int, int]]


def ring(x0: int, z0: int, x1: int, z1: int) -> Ring:
    """The edge of a rectangle as (side, x, z, along, d); the four sides share out the corners."""
    if x0 > x1 or z0 > z1:
        return
    if x0 == x1 or z0 == z1:  # a single row or cell
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                along = x if z0 == z1 else z
                yield "S", x, z, along, min(along - (x0 if z0 == z1 else z0), (x1 if z0 == z1 else z1) - along)
        return
    for x in range(x0, x1):
        yield "S", x, z1, x, min(x - x0, x1 - x)
    for z in range(z0 + 1, z1 + 1):
        yield "E", x1, z, z, min(z - z0, z1 - z)
    for x in range(x0 + 1, x1 + 1):
        yield "N", x, z0, x, min(x - x0, x1 - x)
    for z in range(z0, z1):
        yield "W", x0, z, z, min(z - z0, z1 - z)


def _flat(spec: Mapping) -> tuple[int, int, int, int, int]:
    lo, hi = _span(spec)
    if lo[1] != hi[1]:
        raise PartError("'from' and 'to' must be at the same height")
    return lo[0], lo[2], hi[0], hi[2], lo[1]


def _slab(block: str, kind: str) -> str:
    return with_props(block, type=kind) if block_path(block).endswith("_slab") else block


def _upright(block: str) -> str:
    return with_props(block, axis="y") if block_path(block).endswith(LOGS) else block


def _relative(side: str, along: int, x0: int, z0: int) -> int:
    return along - (x0 if ALONG_AXIS[side] == "x" else z0)


def _phase(spec: Mapping) -> int:
    return _int(spec, "phase", default=1, maximum=1)


def _lip_cell(cells: Cells, x: int, base: int, z: int, lift: int, d: int, side: str, rib: bool,
              blocks: Mapping[str, str | None]) -> None:
    """One cell of the eave lip: the upturned corner tip, the lip rising toward it, or the plain lip."""
    tip = blocks["tip"]
    if d == 0 and tip is not None:
        if lift and blocks["lantern"]:
            cells[(x, base, z)] = "minecraft:lantern[hanging=true]"
        for y in range(base + 1, base + lift):
            cells[(x, y, z)] = _slab(tip, "double")
        cells[(x, base + lift, z)] = _slab(tip, "bottom")
        return
    rise = min(lift, max(0, lift + 1 - d))
    if rise and tip is not None:
        cells[(x, base - 1 + rise, z)] = _slab(tip, "double")
        return
    lip = blocks["lip"] if rib or blocks["lip_alt"] is None else blocks["lip_alt"]
    under = blocks["lip_under"] if rib or blocks["lip_alt_under"] is None else blocks["lip_alt_under"]
    if under is not None:
        cells[(x, base - 1 + rise, z)] = under
    if lip is not None:
        cells[(x, base + rise, z)] = with_props(lip, facing=OUT[side], half="bottom")


def expand_tile_roof(spec: Mapping) -> Cells:
    """A ribbed tile roof skirt, as on tutorial pagodas.

    ``from``/``to`` is the outer edge at the eave height; that edge (ring 0) is the lip. ``rows`` rings
    of tiles climb inward one block every ``depth`` rings. Alternate columns (``phase``) are double
    slabs, the rest bottom slabs half a block lower, and every step up has ``backing`` behind it so no
    row leaves a see-through slit. Corners turn up ``lift`` blocks, ending in a ``tip`` with a lantern
    under it. ``ridge`` runs up the diagonals (hip beams); ``flat_last`` levels the last row.
    """
    x0, z0, x1, z1, eave = _flat(spec)
    slab = _block(spec)
    if not block_path(slab).endswith("_slab"):
        raise PartError("'block' must be a slab (the tiles)")
    most = (min(x1 - x0, z1 - z0)) // 2
    rows = _int(spec, "rows", minimum=1, maximum=MAX_REACH)
    if rows > most:
        raise PartError(f"'rows' is {rows} but this roof only has room for {most} rings inside its edge")
    depth = _int(spec, "depth", default=2, minimum=1, maximum=MAX_REACH)
    lift = _int(spec, "lift", default=2, maximum=MAX_LIFT)
    backing = _block(spec, "backing", default=_slab(slab, "double"))
    ridge = _optional_block(spec, "ridge")
    flat_last = bool(spec.get("flat_last", False))
    phase = _phase(spec)
    blocks = {key: _optional_block(spec, key) for key in ("lip", "lip_under", "lip_alt", "lip_alt_under", "tip")}
    blocks["lantern"] = spec.get("lantern", True)
    cells: Cells = {}
    for r in range(rows + 1):
        base = eave + (max(r, 1) - 1) // depth
        for side, x, z, along, d in ring(x0 + r, z0 + r, x1 - r, z1 - r):
            rib = _relative(side, along, x0, z0) % 2 == phase
            if r == 0:
                _lip_cell(cells, x, base, z, lift, d, side, rib, blocks)
                continue
            y = base + max(0, lift - (r - 1) - d)
            for below in range(base, y):
                cells[(x, below, z)] = backing
            if r > depth:
                cells.setdefault((x, base - 1, z), backing)
            if ridge is not None and d == 0 and r >= 2:
                cells[(x, y, z)] = _upright(ridge)
                continue
            cells[(x, y, z)] = _slab(slab, "double" if rib or (flat_last and r == rows) else "bottom")
    return cells


def _posts(spec: Mapping) -> frozenset[int]:
    value = spec.get("posts", [])
    if not isinstance(value, list) or not all(isinstance(v, int) and not isinstance(v, bool) for v in value):
        raise PartError("'posts' must be a list of whole numbers (positions along each wall from its corner)")
    return frozenset(value)


def _beams(cells: Cells, x0: int, z0: int, x1: int, z1: int, y: int, beam: str, reach: int, lanterns: bool) -> None:
    """Beams along the wall tops, crossing at the corners and running ``reach`` past them."""
    for a in range(x0 - reach, x1 + reach + 1):
        cells[(a, y, z0)] = cells[(a, y, z1)] = with_props(beam, axis="x")
    for a in range(z0 - reach, z1 + reach + 1):
        cells[(x0, y, a)] = cells[(x1, y, a)] = with_props(beam, axis="z")
    if lanterns:
        for a, b in ((x0 - reach, z0), (x1 + reach, z0), (x0 - reach, z1), (x1 + reach, z1)):
            cells[(a, y - 1, b)] = "minecraft:lantern[hanging=true]"
        for a, b in ((x0, z0 - reach), (x0, z1 + reach), (x1, z0 - reach), (x1, z1 + reach)):
            cells[(a, y - 1, b)] = "minecraft:lantern[hanging=true]"


def expand_rafters(spec: Mapping) -> Cells:
    """A two-tier rafter eave, as under tutorial pagoda roofs.

    ``from``/``to`` is the wall's outline at the beam height. Beams run along the wall tops and
    ``beam_reach`` past the corners, with lanterns under their ends and under a beam tail over each
    of ``posts`` (positions along each wall from its corner). Lower rafters (``block``) on alternate
    columns (``phase``) reach three blocks out a level up, with redstone lamps lit by dust between them
    on the inner ring; upper rafters on the other columns reach ``reach`` blocks out a level higher.
    ``boards`` close the overhang under the roof and ``pack`` fills in behind the eave
    (``pack_height`` levels) up to the floor above. Put the ``tile_roof`` after this part.
    """
    x0, z0, x1, z1, y = _flat(spec)
    block = _block(spec)
    reach = _int(spec, "reach", minimum=LOWER_TIER, maximum=MAX_REACH)
    phase = _phase(spec)
    posts = _posts(spec)
    dentil, beam = _optional_block(spec, "dentil"), _optional_block(spec, "beam")
    boards, pack = _optional_block(spec, "boards"), _optional_block(spec, "pack")
    pack_height = _int(spec, "pack_height", default=3, maximum=MAX_REACH)
    lanterns, lamps = bool(spec.get("lanterns", True)), bool(spec.get("lamps", True))
    cells: Cells = {}
    if beam is not None:
        _beams(cells, x0, z0, x1, z1, y, beam, _int(spec, "beam_reach", default=3, maximum=MAX_REACH), lanterns)

    def offset(o: int) -> Ring:
        return ring(x0 - o, z0 - o, x1 + o, z1 + o)

    for side, x, z, along, _ in offset(1):
        rel = _relative(side, along, x0, z0)
        if (x, y, z) in cells:
            continue
        if beam is not None and rel in posts:
            cells[(x, y, z)] = with_props(beam, axis=CROSS_AXIS[side])
            if lanterns:
                cells[(x, y - 1, z)] = "minecraft:lantern[hanging=true]"
        elif dentil is not None and rel % 2 == phase:
            cells[(x, y, z)] = dentil
    for o in range(1, LOWER_TIER + 1):
        for side, x, z, along, _ in offset(o):
            if _relative(side, along, x0, z0) % 2 == phase:
                cells[(x, y + 1, z)] = block
            elif o == 1 and lamps:
                cells[(x, y + 1, z)] = "minecraft:redstone_lamp"
                cells[(x, y + 2, z)] = "minecraft:redstone_wire"
    for o in range(2, reach + 1):
        for side, x, z, along, _ in offset(o):
            if _relative(side, along, x0, z0) % 2 != phase:
                cells[(x, y + 2, z)] = block
    if boards is not None:
        for o in range(reach - 1, reach + 1):
            for _, x, z, _, _ in offset(o):
                if (x, y + 2, z) not in cells:
                    cells[(x, y + 2, z)] = block if (x, y + 1, z) in cells else boards
    if pack is not None:
        for o in range(1, reach - 1):
            for _, x, z, _, _ in offset(o):
                for level in range(y + 2, y + 2 + pack_height):
                    cells.setdefault((x, level, z), pack)
    return cells


ROOF_EXPANDERS = {"tile_roof": expand_tile_roof, "rafters": expand_rafters}
