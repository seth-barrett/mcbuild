"""Interior parts: furnished rooms, staircases and hanging lanterns.

Everything is built from vanilla blocks. ``furnish`` lines a room's walls with
pieces chosen by a theme, puts a centre piece in the middle and hangs lanterns
from the ceiling, keeping clear of doorways and stairs it is told about.
"""

import zlib
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from mcbuild.blocks import AIR, normalize_block, with_props
from mcbuild.parts import FACINGS, Cells, PartError, Pos, _block, _choice, _int, _span, _vec

STEP: Mapping[str, tuple[int, int]] = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}
CLOCKWISE = {"north": "east", "east": "south", "south": "west", "west": "north"}
OPPOSITE = {"north": "south", "south": "north", "east": "west", "west": "east"}
PLANTS = ("potted_bamboo", "potted_fern", "potted_azalea_bush", "potted_cherry_sapling", "potted_red_tulip")
MAX_SKIP = 6


def _blocks(*names: str) -> tuple[str, ...]:
    return tuple(normalize_block(name) for name in names)


def expand_staircase(spec: Mapping) -> Cells:
    """A straight flight: ``from`` is the bottom step, climbing ``facing`` for ``rise`` steps.

    Headroom above every step is cleared, cutting the hole in the floor above.
    """
    x, y, z = _vec(spec, "from")
    facing = _choice(spec, "facing", FACINGS, "north")
    rise = _int(spec, "rise", minimum=1, maximum=64)
    width = _int(spec, "width", default=1, minimum=1, maximum=5)
    headroom = _int(spec, "headroom", default=3, minimum=2, maximum=6)
    stairs = with_props(_block(spec), facing=facing)
    if not stairs.split("[")[0].endswith("_stairs"):
        raise PartError("'block' must be a stairs block")
    (dx, dz), (sx, sz) = STEP[facing], STEP[CLOCKWISE[facing]]
    cells: Cells = {}
    for k in range(rise):
        for w in range(width):
            px, pz = x + dx * k + sx * w, z + dz * k + sz * w
            cells.update({(px, y + k + h, pz): AIR for h in range(1, headroom + 1)})
            cells[(px, y + k, pz)] = stairs
    return cells


def expand_hanging_lantern(spec: Mapping) -> Cells:
    """A lantern hanging on a chain; ``pos`` is the air cell just under the ceiling."""
    x, y, z = _vec(spec, "pos")
    chain = _int(spec, "chain", default=1, minimum=0, maximum=8)
    lantern = with_props(_block(spec, default="lantern"), hanging="true")
    cells: Cells = {(x, y - i, z): normalize_block("chain[axis=y]") for i in range(chain)}
    cells[(x, y - chain, z)] = lantern
    return cells


# ---- furnished rooms -------------------------------------------------------------------------

@dataclass(frozen=True)
class Slot:
    """A run of floor cells along one wall, and the direction from that wall into the room."""
    cells: tuple[Pos, ...]
    inward: str


@dataclass(frozen=True)
class Style:
    wood: str
    colour: str
    seed: int


Builder = Callable[[Slot, Style], Cells]


def _toward_wall(slot: Slot) -> str:
    return OPPOSITE[slot.inward]


def _bench(slot: Slot, style: Style) -> Cells:
    """Seats with their backs to the wall and a banner hung above the middle one."""
    seat = normalize_block(f"{style.wood}_stairs[facing={_toward_wall(slot)}]")
    cells = {pos: seat for pos in slot.cells}
    x, y, z = slot.cells[len(slot.cells) // 2]
    cells[(x, y + 2, z)] = normalize_block(f"{style.colour}_wall_banner[facing={slot.inward}]")
    return cells


def _shelf(slot: Slot, style: Style) -> Cells:
    shelf, = _blocks("bookshelf")
    return {(x, y + h, z): shelf for x, y, z in slot.cells for h in (0, 1)}


def _storage(slot: Slot, style: Style) -> Cells:
    barrel, = _blocks("barrel[facing=up]")
    cells = {pos: barrel for pos in slot.cells}
    x, y, z = slot.cells[0]
    cells[(x, y + 1, z)] = barrel
    return cells


def _plant(slot: Slot, style: Style) -> Cells:
    x, y, z = slot.cells[0]
    choice = PLANTS[zlib.crc32(f"{x},{y},{z},{style.seed}".encode()) % len(PLANTS)]
    return {(x, y, z): normalize_block(choice)}


def _lamp(slot: Slot, style: Style) -> Cells:
    x, y, z = slot.cells[0]
    post, lantern = _blocks(f"{style.wood}_fence", "lantern")
    return {(x, y, z): post, (x, y + 1, z): lantern}


def _desk(slot: Slot, style: Style) -> Cells:
    """A lectern and a writing desk of upside-down stairs, with candles on the end."""
    top, candle, lectern = _blocks(f"{style.wood}_stairs[facing={_toward_wall(slot)},half=top]",
                                   "candle[candles=3,lit=true]", f"lectern[facing={slot.inward}]")
    cells = {pos: top for pos in slot.cells[1:]}
    cells[slot.cells[0]] = lectern
    x, y, z = slot.cells[-1]
    cells[(x, y + 1, z)] = candle
    return cells


def _chest(slot: Slot, style: Style) -> Cells:
    return {slot.cells[0]: normalize_block(f"chest[facing={slot.inward}]")}


def _bed(slot: Slot, style: Style) -> Cells:
    """A bed with its head against the wall; uses the cell in front as the foot."""
    (x, y, z), (dx, dz) = slot.cells[0], STEP[slot.inward]
    facing = _toward_wall(slot)
    return {
        (x, y, z): normalize_block(f"{style.colour}_bed[facing={facing},part=head]"),
        (x + dx, y, z + dz): normalize_block(f"{style.colour}_bed[facing={facing},part=foot]"),
    }


def _shrine(slot: Slot, style: Style) -> Cells:
    left, middle, right = slot.cells
    pedestal, lantern, candles = _blocks("chiseled_quartz_block", "lantern", "candle[candles=4,lit=true]")
    x, y, z = middle
    return {left: candles, right: candles, middle: pedestal, (x, y + 1, z): lantern}


WALL_PIECES: Mapping[str, tuple[int, int, Builder]] = {  # name -> (length, depth, builder)
    "bench": (3, 1, _bench), "shelf": (2, 1, _shelf), "wide_shelf": (3, 1, _shelf),
    "storage": (2, 1, _storage), "plant": (1, 1, _plant), "lamp": (1, 1, _lamp),
    "desk": (3, 1, _desk), "chest": (1, 1, _chest), "bed": (1, 2, _bed), "shrine": (3, 1, _shrine),
}


def _rug(centre: Pos, style: Style) -> Cells:
    x, y, z = centre
    carpet = normalize_block(f"{style.colour}_carpet")
    return {(x + dx, y, z + dz): carpet for dx in (-1, 0, 1) for dz in (-1, 0, 1)}


def _tea_table(centre: Pos, style: Style) -> Cells:
    x, y, z = centre
    table = normalize_block(f"{style.wood}_slab")
    cushion = normalize_block(f"{style.colour}_carpet")
    cells = {(x + dx, y, z + dz): cushion for dx in (-1, 0, 1, 2) for dz in (-1, 0, 1, 2)}
    cells.update({(x + dx, y, z + dz): table for dx in (0, 1) for dz in (0, 1)})
    for cx, cz in ((-1, -1), (2, -1), (-1, 2), (2, 2)):
        del cells[(x + cx, y, z + cz)]
    return cells


def _hearth(centre: Pos, style: Style) -> Cells:
    """A sunken-hearth sitting area: a fire on a rug, benches either side facing it."""
    x, y, z = centre
    cells = _rug(centre, style)
    cells[centre] = normalize_block("campfire[lit=true]")
    for dz, back in ((-2, "north"), (2, "south")):
        seat = normalize_block(f"{style.wood}_stairs[facing={back}]")
        cells.update({(x + dx, y, z + dz): seat for dx in (-1, 0, 1)})
    return cells


def _altar(centre: Pos, style: Style) -> Cells:
    """A rug with candles standing on the floor at its corners."""
    x, y, z = centre
    cells = _rug(centre, style)
    candle = normalize_block("candle[candles=3,lit=true]")
    cells.update({(x + dx, y, z + dz): candle for dx in (-2, 2) for dz in (-2, 2)})
    return cells


def _reading_table(centre: Pos, style: Style) -> Cells:
    cells = _rug(centre, Style(style.wood, "brown", style.seed))
    cells[centre] = normalize_block("lectern[facing=south]")
    return cells


CENTRE_PIECES: Mapping[str, Callable[[Pos, Style], Cells]] = {
    "rug": _rug, "tea_table": _tea_table, "reading_table": _reading_table, "hearth": _hearth, "altar": _altar,
}

# The single piece set in each corner of the room, for themes that have one.
CORNER_PIECES: Mapping[str, str] = {
    "hall": "plant", "tea_room": "plant", "study": "lamp", "bedroom": "plant", "shrine": "lamp", "lookout": "plant",
}

THEMES: Mapping[str, tuple[tuple[str, ...], str | None]] = {
    "hall": (("bench", "plant", "lamp", "storage", "plant", "bench", "chest", "lamp"), "hearth"),
    "tea_room": (("shelf", "plant", "lamp", "shelf", "plant", "storage", "lamp"), "tea_table"),
    "study": (("wide_shelf", "desk", "wide_shelf", "lamp", "wide_shelf", "plant", "shelf"), "reading_table"),
    "bedroom": (("bed", "bed", "chest", "lamp", "plant", "storage", "bed", "lamp"), "rug"),
    "shrine": (("shrine", "plant", "lamp", "bench", "plant", "lamp", "bench"), "altar"),
    "lookout": (("bench", "bench", "bench", "bench", "lamp", "lamp"), None),
}


def _keep_clear(spec: Mapping) -> list[tuple[Pos, Pos]]:
    raw = spec.get("keep_clear", [])
    if not isinstance(raw, list):
        raise PartError("'keep_clear' must be a list of [from, to] pairs")
    boxes = []
    for item in raw:
        if not (isinstance(item, list) and len(item) == 2):
            raise PartError("each 'keep_clear' entry must be [[x,y,z], [x,y,z]]")
        boxes.append(_span({"from": item[0], "to": item[1]}))
    return boxes


def _blocked(pos: Pos, boxes: Sequence[tuple[Pos, Pos]]) -> bool:
    x, _, z = pos  # keep-clear zones apply through the room's full height
    return any(lo[0] <= x <= hi[0] and lo[2] <= z <= hi[2] for lo, hi in boxes)


def _sides(lo: Pos, hi: Pos, skip: int) -> list[tuple[str, list[Pos]]]:
    """Floor cells along each wall, named by the direction into the room, corners skipped."""
    y = lo[1]
    xs, zs = range(lo[0] + skip, hi[0] - skip + 1), range(lo[2] + skip, hi[2] - skip + 1)
    return [
        ("south", [(x, y, lo[2]) for x in xs]),
        ("west", [(hi[0], y, z) for z in zs]),
        ("north", [(x, y, hi[2]) for x in reversed(xs)]),
        ("east", [(lo[0], y, z) for z in reversed(zs)]),
    ]


def _free_run(line: list[Pos], length: int, depth: int, inward: str, used: set[Pos],
              boxes: Sequence[tuple[Pos, Pos]]) -> list[Pos] | None:
    dx, dz = STEP[inward]
    for start in range(len(line) - length + 1):
        run = line[start:start + length]
        cells = [(x + dx * d, y, z + dz * d) for x, y, z in run for d in range(depth)]
        if not any(c in used or _blocked(c, boxes) for c in cells):
            return run
    return None


def _place_wall_pieces(names: Sequence[str], sides: list[tuple[str, list[Pos]]],
                       boxes: Sequence[tuple[Pos, Pos]], style: Style) -> Cells:
    """Put each piece on the next wall round the room that has space, with a gap after it."""
    used: set[Pos] = set()
    cells: Cells = {}
    side_index = 0
    for name in names:
        length, depth, builder = WALL_PIECES[name]
        for attempt in range(len(sides)):
            inward, line = sides[(side_index + attempt) % len(sides)]
            run = _free_run(line, length, depth, inward, used, boxes)
            if run is None:
                continue
            cells.update(builder(Slot(tuple(run), inward), style))
            dx, dz = STEP[inward]
            used.update((x + dx * d, y, z + dz * d) for x, y, z in run for d in range(depth))
            after = line.index(run[-1]) + 1
            if after < len(line):
                used.add(line[after])
            side_index += attempt + 1
            break
    return cells


def _choice_word(spec: Mapping, key: str, default: str) -> str:
    value = spec.get(key, default)
    if not isinstance(value, str) or not value.replace("_", "").isalpha() or not value.islower():
        raise PartError(f"'{key}' must be a lowercase block-name word like '{default}'")
    return value


def expand_furnish(spec: Mapping) -> Cells:
    """Furnish a room. ``from``/``to`` bound its air; the lower y is the floor-level layer."""
    lo, hi = _span(spec)
    if hi[0] - lo[0] < 4 or hi[2] - lo[2] < 4 or hi[1] - lo[1] < 2:
        raise PartError("a room must be at least 5x5 and 3 high")
    theme = _choice(spec, "theme", tuple(THEMES), "hall")
    skip = _int(spec, "skip_corners", default=1, minimum=0, maximum=MAX_SKIP)
    seed = spec.get("seed", 0)
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise PartError("'seed' must be a whole number")
    style = Style(_choice_word(spec, "wood", "spruce"), _choice_word(spec, "colour", "red"), seed)
    boxes = _keep_clear(spec)
    wall_names, centre_name = THEMES[theme]
    cells = _place_wall_pieces(wall_names, _sides(lo, hi, skip), boxes, style)
    if skip >= 2:  # the skipped corners still have room for one piece each, set in from the walls
        corner_builder = WALL_PIECES[CORNER_PIECES[theme]][2]
        for x, z, inward in ((lo[0] + 1, lo[2] + 1, "south"), (hi[0] - 1, lo[2] + 1, "west"),
                             (hi[0] - 1, hi[2] - 1, "north"), (lo[0] + 1, hi[2] - 1, "east")):
            spot = (x, lo[1], z)
            if not _blocked(spot, boxes) and spot not in cells:
                cells.update(corner_builder(Slot((spot,), inward), style))
    centre = ((lo[0] + hi[0]) // 2, lo[1], (lo[2] + hi[2]) // 2)
    if centre_name is not None:
        piece = CENTRE_PIECES[centre_name](centre, style)
        if not any(_blocked(pos, boxes) or pos in cells for pos in piece):
            cells.update(piece)
    quarter_x, quarter_z = (hi[0] - lo[0]) // 4, (hi[2] - lo[2]) // 4
    beams = spec.get("beams", True) is not False
    if beams:  # two log beams across the ceiling; the lanterns hang from them
        beam = normalize_block(f"stripped_{style.wood}_log[axis=x]")
        for z in (lo[2] + quarter_z, hi[2] - quarter_z):
            cells.update({(x, hi[1], z): beam for x in range(lo[0], hi[0] + 1)})
    if spec.get("lanterns", True) is not False:
        top = hi[1] - 1 if beams else hi[1]
        for x in (lo[0] + quarter_x, hi[0] - quarter_x):
            for z in (lo[2] + quarter_z, hi[2] - quarter_z):
                column_used = any(cx == x and cz == z and cy < top for cx, cy, cz in cells)
                if not _blocked((x, top, z), boxes) and not column_used:
                    cells.update(expand_hanging_lantern({"pos": [x, top, z], "chain": 0 if beams else 1}))
    return cells


INTERIOR_EXPANDERS: Mapping[str, Callable[[Mapping], Cells]] = {
    "staircase": expand_staircase,
    "hanging_lantern": expand_hanging_lantern,
    "furnish": expand_furnish,
}
