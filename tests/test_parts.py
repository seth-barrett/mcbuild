import pytest

from mcbuild.parts import (
    PartError, expand_blocks, expand_box, expand_clear, expand_cone_roof, expand_crenellations,
    expand_cylinder, expand_door, expand_frame, expand_gable_roof, expand_hip_roof,
    expand_hollow_box, expand_layers, expand_walls,
)

CUBE = {"from": [0, 0, 0], "to": [2, 2, 2], "block": "stone"}


def test_box_fills_every_cell_regardless_of_corner_order():
    cells = expand_box({"from": [2, 1, 0], "to": [0, 0, 0], "block": "stone"})
    assert len(cells) == 6
    assert set(cells.values()) == {"minecraft:stone"}


def test_hollow_box_leaves_only_the_centre_empty():
    assert len(expand_hollow_box(CUBE)) == 26


def test_walls_leave_floor_and_ceiling_centres_open():
    cells = expand_walls(CUBE)
    assert len(cells) == 24
    assert (1, 0, 1) not in cells and (1, 2, 1) not in cells


def test_frame_keeps_only_the_twelve_edges():
    cells = expand_frame(CUBE)
    assert len(cells) == 20
    assert (1, 0, 0) in cells and (1, 1, 0) not in cells


def test_clear_produces_air():
    assert set(expand_clear({"from": [0, 0, 0], "to": [0, 1, 0]}).values()) == {"minecraft:air"}


def test_gable_roof_with_odd_width_has_facing_slopes_and_slab_ridge():
    cells = expand_gable_roof({"from": [0, 5, 0], "to": [3, 5, 4], "axis": "x", "block": "oak_stairs"})
    assert cells[(0, 5, 0)] == "minecraft:oak_stairs[facing=south]"
    assert cells[(0, 5, 4)] == "minecraft:oak_stairs[facing=north]"
    assert cells[(0, 7, 2)] == "minecraft:oak_slab"
    assert max(y for _, y, _ in cells) == 7


def test_gable_roof_with_even_width_has_no_ridge_row():
    cells = expand_gable_roof({"from": [0, 0, 0], "to": [3, 0, 2], "axis": "z", "block": "oak_stairs"})
    assert cells[(0, 0, 0)] == "minecraft:oak_stairs[facing=east]"
    assert cells[(3, 0, 0)] == "minecraft:oak_stairs[facing=west]"
    assert all("slab" not in block for block in cells.values())
    assert max(y for _, y, _ in cells) == 1


def test_gable_roof_fills_end_walls_at_the_inset():
    cells = expand_gable_roof({"from": [0, 0, 0], "to": [6, 0, 4], "axis": "x", "block": "oak_stairs",
                               "gable": "oak_planks", "gable_inset": 1})
    assert cells[(1, 0, 2)] == "minecraft:oak_planks"
    assert cells[(5, 1, 2)] == "minecraft:oak_planks"
    assert (3, 0, 2) not in cells


def test_gable_roof_leaves_non_stair_blocks_unfaced():
    cells = expand_gable_roof({"from": [0, 0, 0], "to": [0, 0, 1], "block": "stone"})
    assert set(cells.values()) == {"minecraft:stone"}


def test_hip_roof_steps_in_on_all_sides_to_a_capped_peak():
    cells = expand_hip_roof({"from": [0, 0, 0], "to": [4, 0, 4], "block": "brick_stairs"})
    assert len(cells) == 16 + 8 + 1
    assert cells[(2, 2, 2)] == "minecraft:brick_slab"
    assert cells[(0, 0, 2)] == "minecraft:brick_stairs[facing=east]"
    assert cells[(2, 0, 4)] == "minecraft:brick_stairs[facing=north]"


def test_hip_roof_can_stop_early_as_a_skirt():
    cells = expand_hip_roof({"from": [0, 0, 0], "to": [8, 0, 8], "block": "brick_stairs", "max_layers": 2})
    assert max(y for _, y, _ in cells) == 1
    assert len(cells) == 32 + 24


def test_swept_roof_rises_inward_and_lifts_the_corners():
    from mcbuild.parts import expand_swept_roof

    cells = expand_swept_roof({"from": [0, 10, 0], "to": [8, 10, 8], "block": "stone_slab",
                               "depth": 2, "lift": 2, "fill": "stone", "fill_from": 1})
    assert cells[(4, 10, 0)] == "minecraft:stone_slab[type=bottom]"
    assert cells[(4, 10, 1)] == "minecraft:stone", "a top slab over the fill becomes a full block"
    assert cells[(1, 10, 0)] == "minecraft:stone_slab[type=top]"
    assert cells[(0, 11, 0)] == "minecraft:stone_slab[type=bottom]"
    assert (4, 10, 4) not in cells and (4, 11, 4) not in cells
    assert len({(x, z) for x, _, z in cells}) == 81 - 25, "every cell of the ring has a surface"


def test_swept_roof_fills_beneath_and_requires_a_slab():
    from mcbuild.parts import expand_swept_roof

    spec = {"from": [0, 0, 0], "to": [12, 0, 12], "block": "stone_slab", "depth": 5, "lift": 0,
            "fill": "stone", "fill_from": 2}
    cells = expand_swept_roof(spec)
    assert cells[(6, 2, 4)] == "minecraft:stone_slab[type=bottom]"
    assert cells[(6, 0, 4)] == cells[(6, 1, 4)] == "minecraft:stone"
    assert (6, 0, 0) in cells and cells[(6, 0, 0)].startswith("minecraft:stone_slab")
    with pytest.raises(PartError, match="must be a slab"):
        expand_swept_roof({**spec, "block": "stone"})


def test_cylinder_is_round_and_hollow_drops_the_inside():
    spec = {"center": [0, 0, 0], "radius": 2, "height": 3, "block": "stone_bricks"}
    solid = expand_cylinder(spec)
    hollow = expand_cylinder({**spec, "hollow": True})
    assert len(solid) == 21 * 3
    assert (2, 0, 2) not in solid
    assert (0, 0, 0) not in hollow and (2, 0, 0) in hollow


def test_cone_roof_tapers_to_a_smaller_top():
    cells = expand_cone_roof({"center": [0, 0, 0], "radius": 3, "height": 4, "block": "deepslate_tiles"})
    per_layer = [sum(1 for _, y, _ in cells if y == layer) for layer in range(4)]
    assert per_layer == sorted(per_layer, reverse=True)
    assert per_layer[0] > per_layer[-1] >= 1


def test_crenellations_alternate_around_the_perimeter():
    cells = expand_crenellations({"from": [0, 9, 0], "to": [4, 9, 4], "block": "stone_bricks"})
    assert len(cells) == 8
    assert (0, 9, 0) in cells and (1, 9, 0) not in cells and (2, 9, 2) not in cells


def test_door_places_both_halves():
    cells = expand_door({"pos": [1, 1, 1], "block": "oak_door", "facing": "east"})
    assert cells[(1, 1, 1)] == "minecraft:oak_door[facing=east,half=lower,hinge=left]"
    assert cells[(1, 2, 1)] == "minecraft:oak_door[facing=east,half=upper,hinge=left]"


def test_blocks_places_one_type_at_each_position():
    cells = expand_blocks({"block": "lantern", "at": [[0, 0, 0], [2, 3, 4]]})
    assert cells == {(0, 0, 0): "minecraft:lantern", (2, 3, 4): "minecraft:lantern"}


def test_layers_maps_characters_and_skips_unknown_ones():
    cells = expand_layers({
        "origin": [10, 0, 0],
        "palette": {"#": "stone", "G": "glass"},
        "layers": [["#.#", "###"], ["G"]],
    })
    assert cells[(10, 0, 0)] == "minecraft:stone"
    assert (11, 0, 0) not in cells
    assert cells[(11, 0, 1)] == "minecraft:stone"
    assert cells[(10, 1, 0)] == "minecraft:glass"


@pytest.mark.parametrize("expander, spec", [
    (expand_box, {"from": [0, 0, 0], "to": [1, 1, 1]}),
    (expand_box, {"from": [0, 0], "to": [1, 1, 1], "block": "stone"}),
    (expand_box, {"from": [0, 0, True], "to": [1, 1, 1], "block": "stone"}),
    (expand_gable_roof, {"from": [0, 0, 0], "to": [1, 0, 1], "block": "oak_stairs", "axis": "y"}),
    (expand_cylinder, {"center": [0, 0, 0], "radius": 0, "height": 1, "block": "stone"}),
    (expand_cylinder, {"center": [0, 0, 0], "radius": 2, "height": 0, "block": "stone"}),
    (expand_door, {"pos": [0, 0, 0], "block": "oak_door", "facing": "up"}),
    (expand_blocks, {"block": "stone", "at": []}),
    (expand_box, {"from": [0, 0, 0], "to": [100000, 100000, 100000], "block": "stone"}),
    (expand_walls, {"from": [0, 0, 0], "to": [255, 255, 255], "block": "stone"}),
    (expand_cylinder, {"center": [0, 0, 0], "radius": 64, "height": 100000, "block": "stone"}),
    (expand_cone_roof, {"center": [0, 0, 0], "radius": 3, "height": 100000, "block": "stone"}),
    (expand_gable_roof, {"from": [0, 0, 0], "to": [3, 0, 4], "block": "oak_stairs",
                         "gable": "oak_planks", "gable_inset": 2}),
    (expand_layers, {"origin": [0, 0, 0], "palette": {"##": "stone"}, "layers": [["#"]]}),
    (expand_layers, {"origin": [0, 0, 0], "palette": {"#": "stone"}, "layers": ["#"]}),
])
def test_malformed_specs_are_rejected(expander, spec):
    with pytest.raises(PartError):
        expander(spec)
