"""Protected areas: parts of the world no build may touch (the user's house, a base, a farm).

They are listed in ``protected-areas.json`` in the project folder:

    {"areas": [{"name": "main house", "dimension": "minecraft:overworld",
                "x": [100, 163], "z": [200, 264]}]}

``x`` and ``z`` are inclusive block ranges; ``y`` is optional and defaults to the whole height of
the world. ``place`` refuses any build whose box reaches into an area, and ``undo`` refuses to fill
a box that does (``undo --placed-only`` still works). There is no switch to override this: change
the file, with the user's say-so.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from mcbuild.commands import validate_dimension

Pos = tuple[int, int, int]

AREAS_FILE = Path("protected-areas.json")
DEFAULT_DIMENSION = "minecraft:overworld"
WORLD_BOTTOM, WORLD_TOP = -2048, 2048  # past any world's build limits: no y given means every height


class ProtectedAreaError(ValueError):
    """Raised when the protected areas file cannot be read, or a build would reach into an area."""


@dataclass(frozen=True)
class Area:
    name: str
    dimension: str
    lo: Pos
    hi: Pos

    def overlap(self, lo: Pos, hi: Pos, dimension: str) -> tuple[Pos, Pos] | None:
        """The part of the box lo..hi (inclusive) inside this area, or None."""
        if dimension != self.dimension:
            return None
        start = tuple(max(lo[i], self.lo[i]) for i in range(3))
        end = tuple(min(hi[i], self.hi[i]) for i in range(3))
        if any(start[i] > end[i] for i in range(3)):
            return None
        return start, end  # type: ignore[return-value]

    def describe(self) -> str:
        heights = "" if (self.lo[1], self.hi[1]) == (WORLD_BOTTOM, WORLD_TOP) else f", y {self.lo[1]}..{self.hi[1]}"
        return f"'{self.name}' (x {self.lo[0]}..{self.hi[0]}, z {self.lo[2]}..{self.hi[2]}{heights} in {self.dimension})"


def _range(entry: dict, key: str, index: int, default: tuple[int, int] | None = None) -> tuple[int, int]:
    value = entry.get(key, default)
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in value)):
        raise ProtectedAreaError(f"protected area {index + 1}: '{key}' must be two whole numbers, like [100, 163]")
    return min(value), max(value)


def load_areas(path: Path = AREAS_FILE) -> list[Area]:
    """The protected areas listed in the file; none when it does not exist."""
    path = Path(path)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ProtectedAreaError(f"cannot read {path}: {error}; fix it before placing anything") from error
    entries = data.get("areas") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ProtectedAreaError(f"{path} must hold {{\"areas\": [...]}}")
    areas = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ProtectedAreaError(f"protected area {index + 1} in {path} must be an object")
        x, z = _range(entry, "x", index), _range(entry, "z", index)
        y = _range(entry, "y", index, (WORLD_BOTTOM, WORLD_TOP))
        name = str(entry.get("name") or f"area {index + 1}")
        dimension = validate_dimension(str(entry.get("dimension", DEFAULT_DIMENSION)))
        areas.append(Area(name, dimension, (x[0], y[0], z[0]), (x[1], y[1], z[1])))
    return areas


def refuse_protected(lo: Pos, hi: Pos, dimension: str, areas: list[Area] | None = None, action: str = "build") -> None:
    """Raise when the box lo..hi reaches into any protected area."""
    for area in load_areas() if areas is None else areas:
        part = area.overlap(lo, hi, dimension)
        if part is not None:
            (x0, y0, z0), (x1, y1, z1) = part
            raise ProtectedAreaError(
                f"not touching protected area {area.describe()}: this {action} spans "
                f"{lo[0]} {lo[1]} {lo[2]} to {hi[0]} {hi[1]} {hi[2]} and reaches into it at x {x0}..{x1}, "
                f"y {y0}..{y1}, z {z0}..{z1}" + (". Choose an origin outside it" if action == "build" else "")
                + " (protected-areas.json lists the areas)")
