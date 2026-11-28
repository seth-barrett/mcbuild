"""Load a blueprint file and expand its parts into one block grid."""

import json
import zlib
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from mcbuild.blocks import BlockError, format_block, is_air, parse_block
from mcbuild.furniture import INTERIOR_EXPANDERS
from mcbuild.parts import EXPANDERS as SHAPE_EXPANDERS
from mcbuild.parts import PartError, Pos
from mcbuild.roofparts import ROOF_EXPANDERS

EXPANDERS = {**SHAPE_EXPANDERS, **INTERIOR_EXPANDERS, **ROOF_EXPANDERS}
from mcbuild.transform import TransformError, apply_symmetry, repeat_cells, translate_cells

MAX_DIMENSION = 256
MAX_CELLS = 500_000
MAX_GROUP_DEPTH = 6
MAX_REPEAT = 64
MAX_MIX_WEIGHT = 1000
GROUP = "group"

Grid = Mapping[Pos, str]


class BlueprintError(ValueError):
    """Raised when a blueprint cannot be loaded or expanded."""


@dataclass(frozen=True)
class Blueprint:
    name: str
    grid: Grid

    @property
    def size(self) -> Pos:
        return grid_size(self.grid)


def grid_bounds(grid: Grid) -> tuple[Pos, Pos]:
    if not grid:
        raise BlueprintError("blueprint produced no blocks")
    lo = tuple(min(pos[i] for pos in grid) for i in range(3))
    hi = tuple(max(pos[i] for pos in grid) for i in range(3))
    return lo, hi  # type: ignore[return-value]


def grid_size(grid: Grid) -> Pos:
    lo, hi = grid_bounds(grid)
    return (hi[0] - lo[0] + 1, hi[1] - lo[1] + 1, hi[2] - lo[2] + 1)


def block_counts(grid: Grid) -> dict[str, int]:
    """How many of each non-air block the grid holds, most common first."""
    counts: dict[str, int] = {}
    for block in grid.values():
        if not is_air(block):
            counts[block] = counts.get(block, 0) + 1
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def _weights(mix: object) -> list[tuple[str, int]]:
    if not isinstance(mix, dict) or not mix:
        raise PartError("'mix' must map block ids to whole-number weights")
    choices = []
    for name, weight in mix.items():
        if isinstance(weight, bool) or not isinstance(weight, int) or not 1 <= weight <= MAX_MIX_WEIGHT:
            raise PartError(f"'mix' weight for '{name}' must be a whole number from 1 to {MAX_MIX_WEIGHT}")
        block_id, props = parse_block(name)
        if props:
            raise PartError("'mix' blocks must be plain ids; shape and facing come from 'block'")
        choices.append((block_id, weight))
    return choices


def _apply_mix(cells: dict[Pos, str], spec: dict) -> dict[Pos, str]:
    """Swap the part's main block for a weighted, repeatable scatter of similar blocks.

    Each cell keeps its state (facing, slab half), so mix stairs with stairs and
    slabs with slabs. List the main block in ``mix`` to keep it in the scatter.
    """
    choices = _weights(spec["mix"])
    if spec.get("block") is None:
        raise PartError("'mix' needs the part to have a 'block'")
    main_id = parse_block(spec["block"])[0]
    seed = spec.get("seed", 0)
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise PartError("'seed' must be a whole number")
    total = sum(weight for _, weight in choices)

    def pick(pos: Pos) -> str:
        roll = zlib.crc32(f"{pos[0]},{pos[1]},{pos[2]},{seed}".encode()) % total
        for block_id, weight in choices:
            if roll < weight:
                return block_id
            roll -= weight
        return choices[-1][0]

    mixed = {}
    for pos, block in cells.items():
        block_id, props = parse_block(block)
        mixed[pos] = format_block(pick(pos), props) if block_id == main_id else block
    return mixed


def _triple(value: object, name: str) -> Pos:
    if not (isinstance(value, list) and len(value) == 3
            and all(isinstance(v, int) and not isinstance(v, bool) for v in value)):
        raise PartError(f"'{name}' must be a list of three whole numbers")
    return (value[0], value[1], value[2])


def _center(spec: dict) -> tuple[float, float]:
    value = spec.get("center")
    if not (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) <= MAX_DIMENSION * 4
                    for v in value)):
        raise PartError("'center' must be [x, z] for a group with 'symmetry'")
    return (float(value[0]), float(value[1]))


def _repeat(value: object) -> tuple[int, Pos]:
    if not isinstance(value, dict):
        raise PartError("'repeat' must be an object with 'count' and 'offset'")
    count = value.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_REPEAT:
        raise PartError(f"'repeat.count' must be a whole number from 1 to {MAX_REPEAT}")
    return count, _triple(value.get("offset"), "repeat.offset")


def _expand_group(label: str, spec: dict, depth: int) -> dict[Pos, str]:
    """Child parts built together, then copied by symmetry, repeated and shifted."""
    if depth >= MAX_GROUP_DEPTH:
        raise PartError(f"groups are nested more than {MAX_GROUP_DEPTH} deep")
    if "mix" in spec:
        raise PartError("'mix' goes on the parts inside a group, not on the group")
    cells = _merge_parts(spec.get("parts"), f"{label}.", depth + 1)
    if "symmetry" in spec:
        cells = apply_symmetry(cells, spec["symmetry"], _center(spec))
    if "repeat" in spec:
        count, offset = _repeat(spec["repeat"])
        if len(cells) * count > MAX_CELLS:
            raise PartError(f"repeating would exceed {MAX_CELLS} blocks")
        cells = repeat_cells(cells, count, offset)
    if "offset" in spec:
        cells = translate_cells(cells, _triple(spec["offset"], "offset"))
    return cells


def _expand_part(label: str, spec: object, depth: int) -> dict[Pos, str]:
    if not isinstance(spec, dict):
        raise BlueprintError(f"part {label}: must be an object")
    part_type = spec.get("type")
    expander = EXPANDERS.get(part_type) if isinstance(part_type, str) else None
    if expander is None and part_type != GROUP:
        known = ", ".join(sorted([*EXPANDERS, GROUP]))
        raise BlueprintError(f"part {label}: unknown type '{part_type}' (known: {known})")
    try:
        if expander is None:
            return _expand_group(label, spec, depth)
        cells = expander(spec)
        return _apply_mix(cells, spec) if "mix" in spec else cells
    except (PartError, BlockError, TransformError) as error:
        raise BlueprintError(f"part {label} ({part_type}): {error}") from error


def _merge_parts(parts: object, prefix: str, depth: int) -> dict[Pos, str]:
    """Expand parts in order into one set of cells (later parts overwrite earlier ones)."""
    if not isinstance(parts, list) or not parts:
        raise BlueprintError(f"'{prefix}parts' must be a non-empty list")
    cells: dict[Pos, str] = {}
    for index, spec in enumerate(parts):
        cells.update(_expand_part(f"{prefix}{index}", spec, depth))
        if len(cells) > MAX_CELLS:
            raise BlueprintError(f"blueprint exceeds {MAX_CELLS} blocks at part {prefix}{index}")
    return cells


def _normalize(grid: Grid) -> Grid:
    """Shift the grid so its minimum corner sits at (0, 0, 0)."""
    lo, _ = grid_bounds(grid)
    return {(x - lo[0], y - lo[1], z - lo[2]): block for (x, y, z), block in grid.items()}


def build_grid(parts: object) -> Grid:
    """Apply parts in order (later parts overwrite earlier ones)."""
    grid = _merge_parts(parts, "", 0)
    size = grid_size(grid)
    if max(size) > MAX_DIMENSION:
        raise BlueprintError(f"blueprint is {size}, larger than {MAX_DIMENSION} on one side")
    return MappingProxyType(_normalize(grid))


def parse_blueprint(data: object, fallback_name: str = "build") -> Blueprint:
    if not isinstance(data, dict):
        raise BlueprintError("blueprint must be a JSON object with a 'parts' list")
    name = data.get("name", fallback_name)
    if not isinstance(name, str) or not name.strip():
        raise BlueprintError("'name' must be a non-empty string")
    return Blueprint(name=name.strip(), grid=build_grid(data.get("parts")))


def load_blueprint(path: Path) -> Blueprint:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as error:
        raise BlueprintError(f"cannot read blueprint {path}: {error}") from error
    except json.JSONDecodeError as error:
        raise BlueprintError(f"{path} is not valid JSON: {error}") from error
    return parse_blueprint(data, fallback_name=Path(path).stem)
