"""See-through gaps between roof rows: the check that would have caught the pagoda's open roof."""

from pathlib import Path

import pytest

from mcbuild.blueprint import load_blueprint
from mcbuild.check import check_grid, roof_gaps

SLAB = "minecraft:dark_oak_slab[type=bottom]"
DOUBLE = "minecraft:dark_oak_slab[type=double]"
PLANKS = "minecraft:dark_oak_planks"


def stepped_roof(backed: bool, rows: int = 4, width: int = 8) -> dict:
    """A roof climbing a block per row toward +z, on posts so nothing floats. Row k sits at y=k+2.
    Without backing, each row hangs a full block above the row before it: a slot opens between them."""
    grid = {}
    for k in range(rows):
        for x in range(width):
            grid[(x, k + 2, k)] = DOUBLE if x % 2 else SLAB
            if backed and k:
                grid[(x, k + 1, k)] = PLANKS
    for k in range(rows):
        for y in range(0, k + 2):
            grid[(0, y, k)] = grid.get((0, y, k), PLANKS)
    grid.update({(x, y, rows): PLANKS for x in range(width) for y in range(rows + 3)})  # the wall at the top
    return grid


def test_a_notch_under_a_slab_on_a_stair_and_a_decorative_tier_are_not_gaps():
    notch = {(1, 0, 0): "minecraft:stone_stairs[facing=east]", (1, 1, 0): "minecraft:stone_slab[type=top]",
             (0, 0, 0): PLANKS, (2, 0, 0): PLANKS}
    assert roof_gaps(notch) == []
    tiers = {(0, 0, 0): "minecraft:hopper", (2, 0, 0): "minecraft:hopper",
             (1, 0, 0): "minecraft:smooth_stone", (1, 1, 0): "minecraft:smooth_stone",
             (1, 2, 0): "minecraft:smooth_stone", (1, 2, 1): "minecraft:smooth_stone_slab[type=bottom]",
             (1, 0, 1): "minecraft:smooth_stone_slab[type=bottom]", (0, 0, 1): PLANKS, (2, 0, 1): PLANKS,
             (0, 0, 2): PLANKS, (1, 0, 2): PLANKS, (2, 0, 2): PLANKS}
    assert roof_gaps(tiers) == []


def test_rows_hanging_a_block_above_the_row_below_leave_gaps():
    issues = roof_gaps(stepped_roof(backed=False))
    assert issues and issues[0].severity == "error" and issues[0].kind == "roof gap"
    assert "see-through" in issues[0].message
    assert {pos[2] for pos in issues[0].positions} == {1, 2}, \
        "every row with roof above and beyond it lets light in; the top row's slit is closed by the wall"


def test_rows_backed_with_solid_wood_are_closed():
    assert roof_gaps(stepped_roof(backed=True)) == []


def test_a_stair_roof_is_closed():
    grid = {}
    for k in range(4):
        for x in range(5):
            grid[(x, k, k)] = "minecraft:spruce_stairs[facing=south]"
    assert roof_gaps(grid) == []


def test_an_overhang_far_above_the_ground_is_not_a_gap():
    grid = {(x, 0, z): PLANKS for x in range(8) for z in range(8)}  # a deck
    grid.update({(x, y, 3): PLANKS for x in range(8) for y in range(1, 5)})  # a wall
    grid.update({(x, 5, z): SLAB for x in range(8) for z in range(0, 8)})  # a roof overhanging the deck
    assert roof_gaps(grid) == []


def test_the_full_check_reports_roof_gaps_as_errors():
    issues = check_grid(stepped_roof(backed=False))
    assert any(issue.kind == "roof gap" and issue.severity == "error" for issue in issues)


@pytest.mark.parametrize("name", ["example-cottage", "example-pagoda"])
def test_finished_blueprints_have_no_roof_gaps(name):
    path = Path(__file__).resolve().parents[1] / "blueprints" / f"{name}.json"
    if not path.exists():
        pytest.skip(f"{path.name} is not in this checkout")
    assert [issue for issue in roof_gaps(load_blueprint(path).grid) if issue.severity == "error"] == []


def test_a_one_block_notch_is_a_warning_not_an_error():
    roof = stepped_roof(backed=True)
    roof.pop((2, 2, 1))  # one tile of the backing missing
    roof[(2, 3, 1)] = SLAB
    issues = roof_gaps(roof)
    assert [issue.severity for issue in issues] == ["warning"] and issues[0].kind == "roof notch"
