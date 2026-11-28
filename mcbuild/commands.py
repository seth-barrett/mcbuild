"""Turn a block grid into the fewest /fill and /setblock commands."""

import re
from typing import Iterable, Mapping

from mcbuild.blocks import AIR, block_path, is_air, normalize_block

Pos = tuple[int, int, int]
Grid = Mapping[Pos, str]
Box = tuple[Pos, Pos]

MAX_FILL_VOLUME = 32768  # vanilla commandModificationBlockLimit default
CLEAR_CHUNK = 32  # 32^3 == MAX_FILL_VOLUME
MAX_FORCELOAD_CHUNKS = 256

PHASE_AIR, PHASE_SOLID, PHASE_ATTACHED = 0, 1, 2
# Blocks that need a neighbour to hold on to, so they are placed last.
ATTACHED_KINDS = (
    "door", "torch", "lantern", "ladder", "vine", "carpet", "button", "lever", "sign",
    "pressure_plate", "rail", "banner", "bed", "sapling", "candle", "flower_pot", "chain",
    "bell", "redstone_wire", "repeater", "comparator", "tripwire", "painting",
)

_DIMENSION_RE = re.compile(r"^[a-z0-9_.-]+:[a-z0-9_/.-]+$")


class CommandError(ValueError):
    """Raised when commands cannot be generated safely."""


def _volume(lo: Pos, hi: Pos) -> int:
    return (hi[0] - lo[0] + 1) * (hi[1] - lo[1] + 1) * (hi[2] - lo[2] + 1)


def _step(pos: Pos, axis: int) -> Pos:
    return (pos[0] + (axis == 0), pos[1] + (axis == 1), pos[2] + (axis == 2))


def _can_grow(remaining: set[Pos], lo: Pos, hi: Pos, axis: int) -> bool:
    """Whether the box can extend one layer along ``axis`` and stay within limits."""
    grown = _step(hi, axis)
    if _volume(lo, grown) > MAX_FILL_VOLUME:
        return False
    layer_lo = tuple(grown[i] if i == axis else lo[i] for i in range(3))
    return all(
        (x, y, z) in remaining
        for x in range(layer_lo[0], grown[0] + 1)
        for y in range(layer_lo[1], grown[1] + 1)
        for z in range(layer_lo[2], grown[2] + 1)
    )


def mesh_boxes(positions: Iterable[Pos]) -> list[Box]:
    """Greedily merge positions into axis-aligned boxes that cover each exactly once."""
    remaining = set(positions)
    boxes: list[Box] = []
    for start in sorted(remaining, key=lambda p: (p[1], p[2], p[0])):
        if start not in remaining:
            continue
        hi = start
        for axis in (0, 2, 1):
            while _can_grow(remaining, start, hi, axis):
                hi = _step(hi, axis)
        remaining.difference_update(
            (x, y, z)
            for x in range(start[0], hi[0] + 1)
            for y in range(start[1], hi[1] + 1)
            for z in range(start[2], hi[2] + 1)
        )
        boxes.append((start, hi))
    return boxes


def _phase(block: str) -> int:
    if is_air(block):
        return PHASE_AIR
    name = block_path(block)
    return PHASE_ATTACHED if any(kind in name for kind in ATTACHED_KINDS) else PHASE_SOLID


def _box_command(lo: Pos, hi: Pos, origin: Pos, block: str) -> str:
    a = tuple(lo[i] + origin[i] for i in range(3))
    b = tuple(hi[i] + origin[i] for i in range(3))
    if lo == hi:
        return f"setblock {a[0]} {a[1]} {a[2]} {block}"
    return f"fill {a[0]} {a[1]} {a[2]} {b[0]} {b[1]} {b[2]} {block}"


def grid_to_commands(grid: Grid, origin: Pos) -> list[str]:
    """Commands that reproduce ``grid`` with its (0,0,0) corner at ``origin``.

    Order: carved air first, then solid blocks bottom-up, then attached blocks.
    """
    by_block: dict[str, list[Pos]] = {}
    for pos, block in grid.items():
        by_block.setdefault(normalize_block(block), []).append(pos)
    ordered = sorted(
        ((_phase(block), lo[1], block, lo, hi)
         for block, positions in by_block.items()
         for lo, hi in mesh_boxes(positions)),
        key=lambda item: (item[0], item[1], item[2], item[3]),
    )
    return [_box_command(lo, hi, origin, block) for _, _, block, lo, hi in ordered]


def clear_commands(lo: Pos, hi: Pos) -> list[str]:
    """Fill a world-space box with air, split to stay under the fill limit."""
    return [
        f"fill {x} {y} {z} {min(x + CLEAR_CHUNK - 1, hi[0])} {min(y + CLEAR_CHUNK - 1, hi[1])} "
        f"{min(z + CLEAR_CHUNK - 1, hi[2])} {AIR}"
        for y in range(lo[1], hi[1] + 1, CLEAR_CHUNK)
        for x in range(lo[0], hi[0] + 1, CLEAR_CHUNK)
        for z in range(lo[2], hi[2] + 1, CLEAR_CHUNK)
    ]


def forceload_command(action: str, lo: Pos, hi: Pos) -> str:
    """``forceload add|remove`` covering the box's chunks."""
    if action not in ("add", "remove"):
        raise CommandError("forceload action must be 'add' or 'remove'")
    chunks = ((hi[0] >> 4) - (lo[0] >> 4) + 1) * ((hi[2] >> 4) - (lo[2] >> 4) + 1)
    if chunks > MAX_FORCELOAD_CHUNKS:
        raise CommandError(f"build spans {chunks} chunks; forceload allows {MAX_FORCELOAD_CHUNKS}")
    return f"forceload {action} {lo[0]} {lo[2]} {hi[0]} {hi[2]}"


def validate_dimension(dimension: str) -> str:
    if not isinstance(dimension, str) or not _DIMENSION_RE.fullmatch(dimension):
        raise CommandError(f"invalid dimension '{dimension}' (expected e.g. minecraft:overworld)")
    return dimension


def in_dimension(commands: Iterable[str], dimension: str) -> list[str]:
    """Prefix commands so they run in the given dimension (RCON defaults to the overworld)."""
    prefix = f"execute in {validate_dimension(dimension)} run "
    return [prefix + command for command in commands]
