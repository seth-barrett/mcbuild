"""Structural checks on a block grid, run before anything is placed.

Errors are mistakes that show in the world, such as a slab that leaves a
half-block slot against a solid block (a see-through line across a wall).
Warnings are probably unintended: blocks floating free of the rest, rooms with
no way in, open shafts with no floor, and rooms with nothing in them.
"""

from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from itertools import product
from typing import Iterable, Mapping

from mcbuild.blocks import block_path, is_air, parse_block
from mcbuild.shapes import FULL, block_boxes, is_cross_plant

Pos = tuple[int, int, int]
Grid = Mapping[Pos, str]

HORIZONTAL = ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1))
SIX = HORIZONTAL + ((0, 1, 0), (0, -1, 0))
# Blocks touching along an edge (a stepped eave, a diagonal roof tip) read as joined.
EDGES = tuple((dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)
              if 1 <= abs(dx) + abs(dy) + abs(dz) <= 2)
MIN_ROOM = 20            # enclosed air pockets smaller than this are ignored
MAX_OPEN_HEIGHT = 12     # one storey plus a stairwell; anything taller is a missing floor
PASSAGE_ENDINGS = ("_door", "_trapdoor", "_fence_gate")
MAX_ROOM_CHECK_CELLS = 4_000_000  # bigger bounding boxes skip the room checks (they would take minutes)
# Blocks that make a room furnished; walls, doors, windows and floors do not count.
FURNISHINGS = (
    "chest", "barrel", "_bed", "lectern", "bookshelf", "lantern", "candle", "carpet", "banner", "potted_",
    "flower_pot", "crafting_table", "furnace", "smoker", "anvil", "enchanting_table", "cauldron", "_sign",
    "decorated_pot", "bell", "chain", "torch", "campfire", "loom", "stonecutter", "grindstone", "composter",
    "jukebox", "brewing_stand", "cartography_table", "fletching_table", "smithing_table", "end_rod",
    "lightning_rod", "skull", "_head", "armor_stand", "beehive", "shulker_box",
)
MAX_LISTED = 5
AIR = "minecraft:air"


@dataclass(frozen=True)
class Issue:
    severity: str  # "error" or "warning"
    kind: str
    message: str
    positions: tuple[Pos, ...]


def _full_faces(block: str) -> tuple[bool, bool]:
    """Whether the block's top and bottom faces are complete squares."""
    if is_air(block) or is_cross_plant(block):
        return False, False
    spans = [b for b in block_boxes(block) if b[0] == 0 and b[2] == 0 and b[3] == 1 and b[5] == 1]
    return any(b[4] == 1 for b in spans), any(b[1] == 0 for b in spans)


def _half_open(block: str | None, kind: str) -> bool:
    """Whether the same half (lower for 'top' slabs, upper for 'bottom') of a neighbour is open."""
    if block is None or is_air(block) or is_cross_plant(block):
        return True
    name = block_path(block)
    if name.endswith("_slab"):
        return parse_block(block)[1].get("type", "bottom") == kind
    if name.endswith("_stairs"):
        return False
    return block_boxes(block) != (FULL,)


def _sample(positions: Iterable[Pos]) -> str:
    return ", ".join(f"{x} {y} {z}" for x, y, z in sorted(positions)[:MAX_LISTED])


def half_block_gaps(grid: Grid) -> list[Issue]:
    """Slabs that leave a half-block slot against a full face, open to the side."""
    by_level: dict[tuple[int, str], list[Pos]] = {}
    for pos, block in grid.items():
        if not block_path(block).endswith("_slab"):
            continue
        kind = parse_block(block)[1].get("type", "bottom")
        if kind == "double":
            continue
        x, y, z = pos
        other = grid.get((x, y - 1, z) if kind == "top" else (x, y + 1, z))
        if other is None:
            continue
        full_top, full_bottom = _full_faces(other)
        if not (full_top if kind == "top" else full_bottom):
            continue
        if any(_half_open(grid.get((x + dx, y, z + dz)), kind) for dx, _, dz in HORIZONTAL):
            by_level.setdefault((y, "below" if kind == "top" else "above"), []).append(pos)
    return [
        Issue("error", "half-block gap",
              f"y={y}: {len(cells)} slab(s) leave a half-block slot against the block {side} "
              f"(e.g. {_sample(cells)}); use a full block there or move the slab", tuple(sorted(cells)))
        for (y, side), cells in sorted(by_level.items())
    ]


ROOF_SKIN = 4   # half-blocks: a top layer at most two blocks thick is a roof skin with air under it
GAP_REACH = 2   # half-blocks looked at just under a skin and just above its neighbour's surface
MIN_SLIT = 3    # gap spots in one run before it counts as an open roof row rather than a notch
# Gap spots at one height up to two blocks apart belong to one slit (ribbed rows open every other column).
SLIT_STEPS = tuple((dx, 0, dz) for dx in range(-2, 3) for dz in range(-2, 3) if (dx, dz) != (0, 0))


@lru_cache(maxsize=4096)
def _solid_halves(block: str) -> tuple[tuple[int, int, int], ...]:
    """The block's half-block cells (each axis 0 or 1) that it fills edge to edge across x and z.
    Thin floor-like parts (trapdoors, slabs) count; posts, panes and doors do not."""
    if is_air(block) or is_cross_plant(block):
        return ()
    cells = []
    for i, j, k in product((0, 1), repeat=3):
        x0, y0, z0 = i / 2, j / 2, k / 2
        for bx0, by0, bz0, bx1, by1, bz1 in block_boxes(block):
            if bx0 <= x0 and bx1 >= x0 + 0.5 and bz0 <= z0 and bz1 >= z0 + 0.5 and by0 < y0 + 0.5 and by1 > y0:
                cells.append((i, j, k))
                break
    return tuple(cells)


def _slit_runs_on(columns: Mapping[tuple[int, int], set[int]], tops: Mapping[tuple[int, int], int],
                  next_column: tuple[int, int], after: tuple[int, int], level: int) -> bool:
    """Whether an opening under a roof row is a slit through the roof rather than a pocket or a fin:
    it stays open for the next half-block and runs on under cover beyond the row, so light gets in.
    A notch closed at once (a slab on a stair), a pocket closed by the next block (a decorative tier
    against a core) or an overhang with open sky beyond is not a gap in a roof."""
    if level in columns.get(next_column, ()) or level in columns.get(after, ()):
        return False
    return tops.get(after, level) > level


def roof_gaps(grid: Grid) -> list[Issue]:
    """See-through slits between roof rows: a thin roof layer whose underside meets open air that lies
    just above the neighbouring surface, so sky shows between the two (a row stepped up a block with
    nothing behind it). Worked out on a half-block grid, so stairs and slabs count by their shape."""
    columns: dict[tuple[int, int], set[int]] = {}
    for (x, y, z), block in grid.items():
        for i, j, k in _solid_halves(block):
            columns.setdefault((2 * x + i, 2 * z + k), set()).add(2 * y + j)
    tops = {column: max(levels) for column, levels in columns.items()}
    found: set[Pos] = set()
    for (sx, sz), levels in columns.items():
        bottom = tops[(sx, sz)]
        while bottom - 1 in levels:
            bottom -= 1
        if tops[(sx, sz)] - bottom + 1 > ROOF_SKIN:
            continue
        under = {bottom - step for step in range(1, GAP_REACH + 1)} - levels
        for dx, _, dz in HORIZONTAL:
            beside = (sx + dx, sz + dz)
            if beside not in tops:
                continue
            above = {tops[beside] + step for step in range(1, GAP_REACH + 1)}
            for level in sorted(under & above):
                if _slit_runs_on(columns, tops, (sx - dx, sz - dz), (sx - 2 * dx, sz - 2 * dz), level):
                    found.add((sx // 2, level // 2, sz // 2))
                    break
    slits = _components(found, SLIT_STEPS)
    long = {pos for slit in slits if len(slit) >= MIN_SLIT for pos in slit}
    short = found - long
    issues = []
    if long:
        issues.append(Issue(
            "error", "roof gap",
            f"{len(long)} see-through gap(s) along roof rows: a row sits a step above the surface beside it with "
            f"open air under it (e.g. {_sample(long)}); fill under the higher row so the rows overlap",
            tuple(sorted(long))))
    if short:
        issues.append(Issue(
            "warning", "roof notch",
            f"{len(short)} short see-through notch(es) under a roof edge or ornament (e.g. {_sample(short)}); "
            f"fill under the upper block if the sky should not show there", tuple(sorted(short))))
    return issues


DIRT = ("grass_block", "dirt", "coarse_dirt", "podzol", "mycelium", "rooted_dirt", "moss_block",
        "farmland", "mud", "muddy_mangrove_roots")
NETHER_SOIL = ("crimson_nylium", "warped_nylium", "soul_soil") + DIRT
SANDY = ("sand", "red_sand", "suspicious_sand")
NOT_PLANTS = ("cobweb", "mangrove_roots", "muddy_mangrove_roots")  # drawn as crosses or named like plants
NETHER_PLANTS = ("crimson_roots", "warped_roots", "crimson_fungus", "warped_fungus", "nether_sprouts")
OFFSETS = {"north": (0, 0, -1), "south": (0, 0, 1), "east": (1, 0, 0), "west": (-1, 0, 0)}
OPPOSITE = {"north": "south", "south": "north", "east": "west", "west": "east"}
SIDEWAYS = {"north": ("east", "west"), "south": ("east", "west"), "east": ("north", "south"),
            "west": ("north", "south")}
CENTRE = (0.4375, 0.5625)  # the game's centre-support square: pixels 7 to 9
LEGACY_SOLID_SIZE = 0.7291666  # the game's average-size cut-off for a "solid" block


def _name_of(block: str | None) -> str:
    return "" if block is None else block_path(block)


def _empty(block: str | None) -> bool:
    return block is None or is_air(block)


def _carries_centre(block: str | None, top: bool) -> bool:
    """Whether the block's top (or bottom) face covers the centre square that torches, candles and
    lanterns stand on (or hang from). Fence and wall posts and vertical chains do; carpets do not."""
    if _empty(block) or is_cross_plant(block):
        return False
    if _name_of(block) == "chain" and parse_block(block)[1].get("axis", "y") != "y":
        return False  # a sideways chain has no end at the top or bottom face
    low, high = CENTRE
    for x0, y0, z0, x1, y1, z1 in block_boxes(block):
        covers = x0 <= low and x1 >= high and z0 <= low and z1 >= high
        if covers and (y1 == 1 if top else y0 == 0):
            return True
    return False


def _legacy_solid(block: str | None) -> bool:
    """The game's old 'is solid' test that standing signs and banners use: a block whose shape is
    full height or large on average (slabs, stairs, fences count; carpets, torches do not)."""
    if _empty(block) or is_cross_plant(block):
        return False
    boxes = block_boxes(block)
    if not boxes:
        return False
    size = [max(b[i + 3] for b in boxes) - min(b[i] for b in boxes) for i in range(3)]
    return size[1] >= 1 or sum(size) / 3 >= LEGACY_SOLID_SIZE


def _plant_problem(name: str, props: Mapping[str, str], below: str | None, above: str | None) -> str | None:
    """Why the game would drop this plant, or None."""
    below_name = _name_of(below)
    if name in NOT_PLANTS:
        return None
    if name == "hanging_roots":
        return None if not _empty(above) and _full_faces(above)[1] else "hanging_roots needs a solid block above"
    if props.get("half") == "upper":
        return None if below_name == name else f"the top half of {name} needs its bottom half under it"
    if name == "sugar_cane":
        # The game also needs water next to the bottom cane; that is not checked here.
        ok = below_name == name or below_name in SANDY + DIRT
        return None if ok else "sugar_cane needs sand, dirt or more sugar cane under it"
    if name.endswith("_mushroom"):
        # Survives on any full-topped block in the dark; light is not modelled, so accept those.
        ok = below_name in ("mycelium", "podzol") or (not _empty(below) and _full_faces(below)[0])
        return None if ok else f"{name} needs a solid block under it"
    if name in NETHER_PLANTS:
        soil = NETHER_SOIL
    elif name == "dead_bush":
        soil = SANDY + DIRT + (below_name,) * ("terracotta" in below_name and "glazed" not in below_name)
    elif name == "wither_rose":
        soil = DIRT + ("netherrack", "soul_sand", "soul_soil")
    else:
        soil = DIRT
    return None if below_name in soil else f"{name} needs {soil[0]}-type ground under it"


def _support_problem(grid: Grid, pos: Pos, block: str, ground: int) -> str | None:
    """Why the game would drop this block, or None if it is held.

    Blocks on the build's lowest layer stand on the terrain, which is not in the
    grid, so nothing is assumed missing under them.
    """
    name, props = block_path(block), parse_block(block)[1]
    x, y, z = pos
    below, above = grid.get((x, y - 1, z)), grid.get((x, y + 1, z))
    if y == ground:
        below = ("minecraft:crimson_nylium" if name in NETHER_PLANTS
                 else "minecraft:sand" if name == "dead_bush" else "minecraft:grass_block")
    if name.startswith("potted_"):
        return None
    if is_cross_plant(block) or name in NOT_PLANTS:
        return _plant_problem(name, props, below, above)
    if name.endswith("_wall_hanging_sign"):
        sides = [grid.get(_beside(pos, side)) for side in SIDEWAYS.get(props.get("facing", ""), ())]
        return None if any(not _empty(b) for b in sides) else f"{name} needs a block at one side"
    if name.endswith("_hanging_sign"):
        return None if _carries_centre(above, top=False) else f"{name} needs a block or chain above"
    if name.endswith(("_banner", "_sign")) and "wall" not in name:
        return None if _legacy_solid(below) else f"{name} needs a solid block under it"
    if (name in ("candle", "lantern", "soul_lantern", "torch", "soul_torch", "redstone_torch")
            or name.endswith(("_candle", "_pressure_plate"))):
        if name.endswith("lantern") and props.get("hanging") == "true":
            return None if _carries_centre(above, top=False) else "a hanging lantern needs a block or chain above"
        return None if _carries_centre(below, top=True) else f"{name} needs a solid centre under it"
    if name.endswith("_carpet") or name == "snow":
        return None if not _empty(below) else f"{name} needs a block under it"
    wall_mounted = "wall_" in name or name == "ladder" or (props.get("face") == "wall")
    if wall_mounted and props.get("facing") in OFFSETS:
        behind = grid.get(_beside(pos, OPPOSITE[props["facing"]]))
        return None if not _empty(behind) else f"{name} needs a wall behind it"
    if name.endswith("_door") and props.get("half", "lower") == "lower":
        return None if not _empty(below) and _full_faces(below)[0] else "a door needs a solid block under it"
    return None


def _beside(pos: Pos, direction: str) -> Pos:
    dx, _, dz = OFFSETS[direction]
    return (pos[0] + dx, pos[1], pos[2] + dz)


def unsupported(grid: Grid) -> list[Issue]:
    """Blocks the game would drop as items because nothing holds them up."""
    by_reason: dict[str, list[Pos]] = {}
    solids = [pos for pos, block in grid.items() if not is_air(block)]
    ground = min((pos[1] for pos in solids), default=0)
    for pos in solids:
        block = grid[pos]
        reason = _support_problem(grid, pos, block, ground)
        if reason is not None:
            by_reason.setdefault(reason, []).append(pos)
    return [Issue("error", "unsupported", f"{len(cells)} block(s): {reason} (e.g. {_sample(cells)})",
                  tuple(sorted(cells)))
            for reason, cells in sorted(by_reason.items())]


def _components(cells: set[Pos], steps: tuple[Pos, ...] = SIX) -> list[set[Pos]]:
    remaining, groups = set(cells), []
    while remaining:
        start = remaining.pop()
        group, queue = {start}, deque([start])
        while queue:
            x, y, z = queue.popleft()
            for dx, dy, dz in steps:
                nxt = (x + dx, y + dy, z + dz)
                if nxt in remaining:
                    remaining.discard(nxt)
                    group.add(nxt)
                    queue.append(nxt)
        groups.append(group)
    return groups


def floating_blocks(grid: Grid) -> list[Issue]:
    """Groups of blocks with no face-to-face path down to the bottom layer."""
    solids = {pos for pos, block in grid.items() if not is_air(block)}
    if not solids:
        return []
    ground = min(y for _, y, _ in solids)
    loose = [group for group in _components(solids, EDGES) if all(y > ground for _, y, _ in group)]
    if not loose:
        return []
    cells = set().union(*loose)
    return [Issue("warning", "floating",
                  f"{len(loose)} group(s), {len(cells)} block(s) in all, touch nothing that leads to "
                  f"the ground (e.g. {_sample(cells)})", tuple(sorted(cells)))]


def _reachable(lo: Pos, hi: Pos, walls: frozenset[Pos]) -> set[Pos]:
    """Cells inside the padded box that can be reached from outside without crossing ``walls``."""
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    seen, queue = {lo}, deque([lo])
    while queue:
        x, y, z = queue.popleft()
        for dx, dy, dz in SIX:
            nx, ny, nz = x + dx, y + dy, z + dz
            nxt = (nx, ny, nz)
            if (x0 <= nx <= x1 and y0 <= ny <= y1 and z0 <= nz <= z1
                    and nxt not in seen and nxt not in walls):
                seen.add(nxt)
                queue.append(nxt)
    return seen


def _tallest_column(room: set[Pos]) -> tuple[int, Pos]:
    columns: dict[tuple[int, int], list[int]] = {}
    for x, y, z in room:
        columns.setdefault((x, z), []).append(y)
    best, where = 0, (0, 0, 0)
    for (x, z), ys in columns.items():
        ys.sort()
        run = 0
        for index, y in enumerate(ys):
            run = run + 1 if index and y == ys[index - 1] + 1 else 1
            if run > best:
                best, where = run, (x, y, z)
    return best, where


def _standable(grid: Grid, room: set[Pos]) -> bool:
    """Whether a player could stand somewhere in the space (two air blocks over any block)."""
    for x, y, z in room:
        if (x, y + 1, z) in room:
            below = grid.get((x, y - 1, z))
            if below is not None and not is_air(below) and not is_cross_plant(below):
                return True
    return False


def _has_contents(grid: Grid, room: set[Pos]) -> bool:
    """Whether any furnishing (a bed, chest, lantern, carpet...) touches the room's air."""
    for x, y, z in room:
        for dx, dy, dz in SIX:
            block = grid.get((x + dx, y + dy, z + dz))
            if block is not None and any(word in block_path(block) for word in FURNISHINGS):
                return True
    return False


def _spaces(grid: Grid) -> tuple[list[set[Pos]], set[Pos], int] | None:
    """Standable enclosed spaces, the cells reachable through doors, and the box volume.

    Returns None with no blocks; an empty list when the box is too big to search.
    """
    solids = [pos for pos, block in grid.items() if not is_air(block)]
    if not solids:
        return None
    lo = (min(p[0] for p in solids) - 1, min(p[1] for p in solids) - 1, min(p[2] for p in solids) - 1)
    hi = (max(p[0] for p in solids) + 1, max(p[1] for p in solids) + 1, max(p[2] for p in solids) + 1)
    volume = (hi[0] - lo[0] + 1) * (hi[1] - lo[1] + 1) * (hi[2] - lo[2] + 1)
    if volume > MAX_ROOM_CHECK_CELLS:
        return [], set(), volume
    walls = frozenset(solids)
    passages = frozenset(pos for pos in solids if block_path(grid[pos]).endswith(PASSAGE_ENDINGS))
    outside = _reachable(lo, hi, walls)
    with_doors = _reachable(lo, hi, walls - passages)
    enclosed = {
        (x, y, z)
        for x in range(lo[0], hi[0] + 1) for y in range(lo[1], hi[1] + 1) for z in range(lo[2], hi[2] + 1)
        if (x, y, z) not in outside and (x, y, z) not in walls
    }
    spaces = [room for room in _components(enclosed) if len(room) >= MIN_ROOM and _standable(grid, room)]
    return spaces, with_doors, volume


def entered_rooms(grid: Grid) -> list[set[Pos]]:
    """Enclosed spaces someone can stand in and get into through a door, largest first."""
    found = _spaces(grid)
    if not found:
        return []
    spaces, with_doors, _ = found
    return sorted((room for room in spaces if room & with_doors), key=len, reverse=True)


def rooms(grid: Grid) -> list[Issue]:
    """Enclosed spaces: sealed ones, open shafts and empty rooms."""
    found = _spaces(grid)
    if found is None:
        return []
    spaces, with_doors, volume = found
    if volume > MAX_ROOM_CHECK_CELLS:
        return [Issue("warning", "rooms not checked",
                      f"the build's box is {volume} cells, too big to check rooms in reasonable time", ())]
    issues = []
    sealed = sorted((room for room in spaces if not room & with_doors), key=len, reverse=True)
    if sealed:
        issues.append(Issue("warning", "sealed room",
                            f"{len(sealed)} enclosed space(s) have no door or opening (roof cavities are "
                            f"normal); the largest is {len(sealed[0])} blocks (e.g. {_sample(sealed[0])})", ()))
    for room in sorted(spaces, key=len, reverse=True):
        height, spot = _tallest_column(room)
        if height > MAX_OPEN_HEIGHT:
            issues.append(Issue("warning", "missing floor",
                                f"a room is open {height} blocks top to bottom with no floor "
                                f"(e.g. {spot[0]} {spot[1]} {spot[2]})", ()))
        if room & with_doors and not _has_contents(grid, room):  # sealed spaces are reported above
            issues.append(Issue("warning", "empty room",
                                f"a {len(room)}-block room has nothing in it (e.g. {_sample(room)})", ()))
    return issues


def check_grid(grid: Grid) -> list[Issue]:
    """Every check, errors first."""
    issues = half_block_gaps(grid) + roof_gaps(grid) + unsupported(grid) + floating_blocks(grid) + rooms(grid)
    return sorted(issues, key=lambda issue: issue.severity != "error")
