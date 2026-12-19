"""Read a placed build back from the server and report every block that differs.

RCON cannot return a block's id, but ``execute if block`` can test one, so each
cell is tested against the blueprint's block state. Failures are then tested
against air to tell blocks that are missing (broken, popped off, never placed)
from blocks that are there but different (another block, or another state).
"""

import random
from dataclasses import dataclass
from typing import Mapping, Sequence

from mcbuild.blocks import is_air
from mcbuild.commands import validate_dimension
from mcbuild.placer import CommandRunner, ask_all, ask_tests
from mcbuild.shapes import FULL, block_boxes, is_cross_plant

Pos = tuple[int, int, int]
Grid = Mapping[Pos, str]

MISSING = "missing (air)"
DIFFERENT = "a different block or state"
UNEXPECTED = "a block where the blueprint has air"
NOT_LOADED = "not loaded"
PROBE_ERROR = "could not be tested"


@dataclass(frozen=True)
class Mismatch:
    pos: Pos       # world position
    expected: str
    found: str
    reply: str = ""  # the server's answer, kept when a probe could not be run


@dataclass(frozen=True)
class VerifyResult:
    checked: int
    mismatches: tuple[Mismatch, ...]

    @property
    def ok(self) -> bool:
        return not self.mismatches


def fragile(block: str) -> bool:
    """Blocks most likely to go wrong in the world: anything that is not a plain full cube."""
    return not is_air(block) and (is_cross_plant(block) or block_boxes(block) != (FULL,))


def plan_cells(grid: Grid, sample: int | None = None, seed: int = 0) -> list[Pos]:
    """Every cell, or every fragile cell plus a repeatable random sample of the rest."""
    cells = sorted(grid)
    if sample is None or sample >= len(cells):
        return cells
    delicate = [pos for pos in cells if fragile(grid[pos])]
    others = [pos for pos in cells if not fragile(grid[pos])]
    picked = random.Random(seed).sample(others, min(len(others), max(0, sample - len(delicate))))
    return sorted(delicate + picked)


def verify(runner: CommandRunner, grid: Grid, origin: Pos, dimension: str,
           cells: Sequence[Pos]) -> VerifyResult:
    """Test each cell in the world against the blueprint."""
    dim = validate_dimension(dimension)

    def world(pos: Pos) -> Pos:
        return (origin[0] + pos[0], origin[1] + pos[1], origin[2] + pos[2])

    def probe(pos: Pos, block: str) -> str:
        x, y, z = world(pos)
        return f"execute in {dim} if block {x} {y} {z} {block}"

    def ask(commands: list[str]) -> list[str]:
        replies = ask_tests(runner, commands)
        if len(replies) != len(commands):
            raise ValueError(f"the server answered {len(replies)} of {len(commands)} block tests")
        return replies

    def odd(pos: Pos, reply: str) -> Mismatch | None:
        """A reply that is neither a pass nor a fail: the cell was not tested."""
        if "not loaded" in reply:
            return Mismatch(world(pos), grid[pos], NOT_LOADED)
        if not reply.startswith(("Test passed", "Test failed")):
            return Mismatch(world(pos), grid[pos], PROBE_ERROR, reply.strip()[:200])
        return None

    mismatches: list[Mismatch] = []
    to_classify: list[Pos] = []
    for pos, reply in zip(cells, ask([probe(pos, grid[pos]) for pos in cells])):
        if reply.startswith("Test passed"):
            continue
        problem = odd(pos, reply)
        if problem is not None:
            mismatches.append(problem)
        elif is_air(grid[pos]):
            mismatches.append(Mismatch(world(pos), grid[pos], UNEXPECTED))
        else:
            to_classify.append(pos)
    for pos, reply in zip(to_classify, ask([probe(pos, "minecraft:air") for pos in to_classify])):
        problem = odd(pos, reply)
        found = MISSING if reply.startswith("Test passed") else DIFFERENT
        mismatches.append(problem or Mismatch(world(pos), grid[pos], found))
    return VerifyResult(len(cells), tuple(sorted(mismatches, key=lambda m: (m.found, m.pos))))
