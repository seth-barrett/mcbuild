import pytest

from mcbuild.blueprint import BlueprintError, build_grid
from mcbuild.transform import (
    TransformError, apply_symmetry, mirror_block, mirror_cells, repeat_cells, rotate_block, rotate_cells,
)

STONE = "minecraft:stone"


def test_rotating_a_block_turns_its_facing_and_axis():
    assert rotate_block("oak_stairs[facing=north]", 1) == "minecraft:oak_stairs[facing=east]"
    assert rotate_block("oak_stairs[facing=north]", 3) == "minecraft:oak_stairs[facing=west]"
    assert rotate_block("oak_log[axis=x]", 1) == "minecraft:oak_log[axis=z]"
    assert rotate_block("oak_log[axis=y]", 1) == "minecraft:oak_log[axis=y]"
    assert rotate_block("stone", 2) == STONE


def test_mirroring_a_block_flips_only_the_matching_direction():
    assert mirror_block("oak_stairs[facing=east]", "x") == "minecraft:oak_stairs[facing=west]"
    assert mirror_block("oak_stairs[facing=north]", "x") == "minecraft:oak_stairs[facing=north]"
    assert mirror_block("oak_door[facing=north,hinge=left]", "z") == "minecraft:oak_door[facing=south,hinge=right]"


def test_quarter_turn_moves_north_to_east_about_a_block_centre():
    cells = rotate_cells({(5, 0, 2): "minecraft:oak_stairs[facing=south]"}, 1, (5.0, 5.0))
    assert cells == {(8, 0, 5): "minecraft:oak_stairs[facing=west]"}


def test_rotation_about_a_corner_between_blocks_is_allowed():
    assert rotate_cells({(0, 0, 0): STONE}, 1, (0.5, 0.5)) == {(1, 0, 0): STONE}
    with pytest.raises(TransformError, match="rotation centre"):
        rotate_cells({(0, 0, 0): STONE}, 1, (0.5, 0.0))


def test_four_quarter_turns_restore_the_original():
    cells = {(1, 2, 3): "minecraft:oak_stairs[facing=east]", (4, 0, 0): STONE}
    assert rotate_cells(cells, 4, (2.0, 2.0)) == cells


def test_mirror_reflects_positions_across_the_centre():
    assert mirror_cells({(1, 0, 4): STONE}, "x", (5.0, 0.0)) == {(9, 0, 4): STONE}
    assert mirror_cells({(1, 0, 4): STONE}, "z", (0.0, 4.5)) == {(1, 0, 5): STONE}
    with pytest.raises(TransformError):
        mirror_cells({(0, 0, 0): STONE}, "y", (0.0, 0.0))
    with pytest.raises(TransformError):
        mirror_cells({(0, 0, 0): STONE}, "x", (0.25, 0.0))


def test_symmetry_kinds_produce_the_expected_copies():
    one = {(2, 0, 0): STONE}
    assert set(apply_symmetry(one, "rotate4", (0.0, 0.0))) == {(2, 0, 0), (0, 0, 2), (-2, 0, 0), (0, 0, -2)}
    assert set(apply_symmetry(one, "rotate2", (0.0, 0.0))) == {(2, 0, 0), (-2, 0, 0)}
    corner = {(2, 0, 3): STONE}
    assert set(apply_symmetry(corner, "mirror_both", (0.0, 0.0))) == {(2, 0, 3), (-2, 0, 3), (2, 0, -3), (-2, 0, -3)}
    assert set(apply_symmetry(corner, "mirror_z", (0.0, 0.0))) == {(2, 0, 3), (2, 0, -3)}
    with pytest.raises(TransformError, match="symmetry must be"):
        apply_symmetry(one, "spiral", (0.0, 0.0))


def test_repeat_stacks_shifted_copies():
    assert set(repeat_cells({(0, 0, 0): STONE}, 3, (0, 7, 0))) == {(0, 0, 0), (0, 7, 0), (0, 14, 0)}


def test_group_builds_once_and_copies_to_four_sides_and_four_floors():
    grid = build_grid([{
        "type": "group",
        "center": [5, 5],
        "symmetry": "rotate4",
        "repeat": {"count": 4, "offset": [0, 3, 0]},
        "offset": [0, 1, 0],
        "parts": [{"type": "box", "from": [4, 0, 0], "to": [6, 0, 0], "block": "oak_stairs[facing=south]"}],
    }])
    assert len(grid) == 3 * 4 * 4
    assert grid[(5, 0, 0)] == "minecraft:oak_stairs[facing=south]"
    assert grid[(10, 9, 5)] == "minecraft:oak_stairs[facing=west]"


def test_groups_can_nest_and_errors_name_the_inner_part():
    grid = build_grid([{"type": "group", "parts": [
        {"type": "group", "repeat": {"count": 2, "offset": [2, 0, 0]},
         "parts": [{"type": "blocks", "block": "stone", "at": [[0, 0, 0]]}]},
    ]}])
    assert set(grid) == {(0, 0, 0), (2, 0, 0)}
    with pytest.raises(BlueprintError, match=r"part 0\.1: unknown type 'dome'"):
        build_grid([{"type": "group", "parts": [
            {"type": "blocks", "block": "stone", "at": [[0, 0, 0]]}, {"type": "dome"}]}])


@pytest.mark.parametrize("extra", [
    {"symmetry": "rotate4"},
    {"symmetry": "rotate4", "center": [0.5, 0]},
    {"symmetry": "rotate4", "center": [float("inf"), 0]},
    {"mix": {"stone": 1}},
    {"repeat": {"count": 0, "offset": [0, 1, 0]}},
    {"repeat": {"count": 2}},
    {"repeat": 3},
    {"offset": [1, 2]},
    {"parts": []},
])
def test_malformed_groups_are_rejected(extra):
    spec = {"type": "group", "parts": [{"type": "blocks", "block": "stone", "at": [[0, 0, 0]]}], **extra}
    with pytest.raises(BlueprintError):
        build_grid([spec])


def test_groups_cannot_nest_without_limit():
    spec: dict = {"type": "blocks", "block": "stone", "at": [[0, 0, 0]]}
    for _ in range(10):
        spec = {"type": "group", "parts": [spec]}
    with pytest.raises(BlueprintError, match="nested more than"):
        build_grid([spec])


def test_mix_scatters_blocks_repeatably_and_keeps_block_state():
    part = {"type": "box", "from": [0, 0, 0], "to": [19, 0, 19], "block": "stone_slab[type=top]",
            "mix": {"stone_slab": 3, "andesite_slab": 1}}
    grid = build_grid([part])
    assert grid == build_grid([part])
    counts = {block: list(grid.values()).count(block) for block in set(grid.values())}
    assert set(counts) == {"minecraft:stone_slab[type=top]", "minecraft:andesite_slab[type=top]"}
    assert counts["minecraft:stone_slab[type=top]"] > counts["minecraft:andesite_slab[type=top]"] > 20
    assert grid != build_grid([{**part, "seed": 7}])


def test_mix_leaves_other_blocks_in_the_part_alone():
    grid = build_grid([{"type": "gable_roof", "from": [0, 0, 0], "to": [5, 0, 2], "axis": "x",
                        "block": "oak_stairs", "ridge": "oak_planks", "mix": {"spruce_stairs": 1}}])
    assert {b.split("[")[0] for b in grid.values()} == {"minecraft:spruce_stairs", "minecraft:oak_planks"}
    assert "minecraft:spruce_stairs[facing=south]" in grid.values()


@pytest.mark.parametrize("mix, seed", [
    ({}, 0), ({"stone": 0}, 0), ({"stone": 1.5}, 0), ({"stone[type=top]": 1}, 0),
    ({"Not A Block": 1}, 0), ({"stone": 1}, "x"), ("stone", 0),
])
def test_malformed_mix_is_rejected(mix, seed):
    with pytest.raises(BlueprintError):
        build_grid([{"type": "box", "from": [0, 0, 0], "to": [1, 0, 0], "block": "stone", "mix": mix, "seed": seed}])


def test_mix_without_a_block_is_rejected():
    with pytest.raises(BlueprintError, match="needs the part to have a 'block'"):
        build_grid([{"type": "clear", "from": [0, 0, 0], "to": [1, 0, 0], "mix": {"stone": 1}}])
