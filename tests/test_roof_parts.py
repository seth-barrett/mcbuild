"""Tile roofs, rafter eaves, hip ridges and patterned walls: the shapes tutorial pagodas are made of."""

import pytest

from mcbuild.blocks import block_path, parse_block
from mcbuild.check import roof_gaps
from mcbuild.parts import PartError, expand_hip_roof, expand_walls
from mcbuild.roofparts import expand_rafters, expand_tile_roof


def props(block):
    return parse_block(block)[1]


TILE = {"type": "tile_roof", "from": [0, 10, 0], "to": [12, 10, 12], "rows": 4, "depth": 2,
        "block": "dark_oak_slab", "backing": "dark_oak_planks", "lift": 2,
        "lip": "dark_oak_trapdoor", "lip_under": "oak_slab[type=double]",
        "lip_alt": "spruce_trapdoor", "lip_alt_under": "spruce_slab[type=top]", "tip": "oak_slab"}


def test_tile_roof_climbs_a_block_every_depth_rings_with_ribs_on_alternate_columns():
    cells = expand_tile_roof(TILE)
    # south side, middle of the row (x=6): ring 1 at z=11, ring 2 at z=10, ring 3 at z=9, ring 4 at z=8
    assert block_path(cells[(6, 10, 11)]) == "dark_oak_slab" and props(cells[(6, 10, 11)])["type"] == "bottom"
    assert props(cells[(7, 10, 11)])["type"] == "double", "odd columns are raised ribs"
    assert (6, 10, 10) in cells and (6, 11, 9) in cells and (6, 11, 8) in cells
    assert cells[(6, 10, 9)] == "minecraft:dark_oak_planks", "solid wood behind every step up"
    assert (6, 12, 7) not in cells, "the roof stops after its rows"


def test_tile_roof_lip_alternates_and_the_corners_turn_up_with_a_lantern():
    cells = expand_tile_roof(TILE)
    assert block_path(cells[(7, 10, 12)]) == "dark_oak_trapdoor"
    assert cells[(7, 9, 12)] == "minecraft:oak_slab[type=double]"
    assert block_path(cells[(6, 10, 12)]) == "spruce_trapdoor" and props(cells[(6, 9, 12)])["type"] == "top"
    assert props(cells[(6, 10, 12)])["facing"] == "south"
    assert block_path(cells[(0, 12, 12)]) == "oak_slab", "the corner tip is two blocks up"
    assert block_path(cells[(0, 10, 12)]) == "lantern" and props(cells[(0, 10, 12)])["hanging"] == "true"
    assert (1, 11, 12) in cells, "the lip rises toward the tip"


def test_tile_roof_has_no_see_through_gaps_and_refuses_bad_specs():
    cells = expand_tile_roof(TILE)
    assert [issue for issue in roof_gaps(cells) if issue.severity == "error"] == []
    with pytest.raises(PartError, match="slab"):
        expand_tile_roof({**TILE, "block": "dark_oak_planks"})
    with pytest.raises(PartError, match="rows"):
        expand_tile_roof({**TILE, "rows": 7})
    flat = expand_tile_roof({**TILE, "flat_last": True})
    assert props(flat[(6, 11, 8)])["type"] == "double", "the last row is level for a railing to stand on"
    ridged = expand_tile_roof({**TILE, "ridge": "stripped_dark_oak_log"})
    assert block_path(ridged[(2, 11, 2)]) == "stripped_dark_oak_log", "hip ridges run up the diagonals"


RAFTERS = {"type": "rafters", "from": [4, 9, 4], "to": [12, 9, 12], "reach": 4, "block": "spruce_planks",
           "dentil": "spruce_slab[type=top]", "beam": "stripped_spruce_log", "posts": [0, 4, 8],
           "boards": "oak_slab[type=top]", "pack": "spruce_planks", "pack_height": 3}


def test_rafters_step_out_in_two_tiers_with_lamps_between():
    cells = expand_rafters(RAFTERS)
    # south wall at z=12: offsets 1..4 outward are z=13..16
    assert all(cells[(5, 10, z)] == "minecraft:spruce_planks" for z in (13, 14, 15)), "lower tier, odd columns"
    assert (5, 10, 16) not in cells
    assert all(cells[(6, 11, z)] == "minecraft:spruce_planks" for z in (14, 15, 16)), "upper tier, even columns"
    assert block_path(cells[(6, 10, 13)]) == "redstone_lamp" and block_path(cells[(6, 11, 13)]) == "redstone_wire"
    assert props(cells[(7, 9, 13)])["type"] == "top", "a dentil slab on the wall top"
    phased = expand_rafters({**RAFTERS, "phase": 0})
    assert phased[(6, 10, 15)] == "minecraft:spruce_planks", "phase 0 puts the lower tier on even columns"


def test_rafters_carry_beams_past_the_corners_with_lanterns_and_tails_over_posts():
    cells = expand_rafters(RAFTERS)
    assert all(block_path(cells[(x, 9, 12)]) == "stripped_spruce_log" for x in range(1, 16))
    assert props(cells[(1, 9, 12)])["axis"] == "x" and props(cells[(12, 9, 1)])["axis"] == "z"
    assert block_path(cells[(1, 8, 12)]) == "lantern", "lanterns hang under the beam ends"
    assert block_path(cells[(8, 9, 13)]) == "stripped_spruce_log" and props(cells[(8, 9, 13)])["axis"] == "z"
    assert block_path(cells[(8, 8, 13)]) == "lantern", "and under each post's beam tail"
    assert cells[(6, 11, 16)] == "minecraft:spruce_planks" and block_path(cells[(5, 11, 16)]) == "oak_slab"
    assert cells[(5, 11, 15)] == "minecraft:spruce_planks", "a board over a lower rafter is a full block"
    assert cells[(6, 12, 13)] == "minecraft:spruce_planks", "packing above the lamps"
    with pytest.raises(PartError, match="reach"):
        expand_rafters({**RAFTERS, "reach": 1})


def test_hip_roof_ridges_and_caps():
    cells = expand_hip_roof({"from": [0, 0, 0], "to": [6, 0, 6], "block": "dark_oak_stairs",
                             "ridge": "oak_planks", "ridge_cap": "oak_slab", "max_layers": 3})
    assert cells[(1, 1, 1)] == "minecraft:oak_planks" and cells[(1, 2, 1)] == "minecraft:oak_slab"
    assert block_path(cells[(3, 1, 1)]) == "dark_oak_stairs"


def test_walls_take_stripes_outward_facing_corner_blocks_and_logs_along_each_side():
    gates = expand_walls({"from": [0, 0, 0], "to": [4, 0, 4], "block": "spruce_fence",
                          "stripes": ["spruce_fence_gate", "spruce_fence"], "facing": "out",
                          "corners": "spruce_fence"})
    assert block_path(gates[(2, 0, 4)]) == "spruce_fence_gate" and props(gates[(2, 0, 4)])["facing"] == "south"
    assert gates[(1, 0, 4)] == "minecraft:spruce_fence" and gates[(0, 0, 0)] == "minecraft:spruce_fence"
    assert props(gates[(4, 0, 2)])["facing"] == "east" and props(gates[(0, 0, 2)])["facing"] == "west"
    beams = expand_walls({"from": [0, 0, 0], "to": [4, 0, 4], "block": "stripped_spruce_log", "axis": "along"})
    assert props(beams[(2, 0, 0)])["axis"] == "x" and props(beams[(0, 0, 2)])["axis"] == "z"
    with pytest.raises(PartError, match="facing"):
        expand_walls({"from": [0, 0, 0], "to": [4, 0, 4], "block": "stone", "facing": "up"})
