import pytest

from mcbuild.cli import main
from mcbuild.states import resolve_states


def resolve(grid):
    return resolve_states({pos: f"minecraft:{block}" for pos, block in grid.items()})


@pytest.mark.parametrize("cover, above, becomes", [
    ("crimson_nylium", "stone", "minecraft:netherrack"),
    ("crimson_nylium", "oak_stairs[facing=east]", "minecraft:netherrack"),
    ("grass_block", "stone_slab", "minecraft:dirt"),
    ("grass_block", "white_carpet", "minecraft:grass_block"),
    ("crimson_nylium", "glass", "minecraft:crimson_nylium"),
    ("crimson_nylium", "crimson_roots", "minecraft:crimson_nylium"),
    ("grass_block", "packed_ice", "minecraft:dirt"),
    ("grass_block", "tinted_glass", "minecraft:dirt"),
    ("grass_block", "ice", "minecraft:grass_block"),
])
def test_buried_ground_cover_becomes_what_the_game_turns_it_into(cover, above, becomes):
    grid = resolve({(0, 0, 0): cover, (0, 1, 0): above})
    assert grid[(0, 0, 0)] == becomes


def test_stairs_meeting_at_an_outside_corner_bend():
    # A roof edge: a south-facing run meets an east-facing run at the north-west corner.
    grid = resolve({(0, 0, 0): "oak_stairs[facing=south]", (0, 0, 1): "oak_stairs[facing=east]",
                    (1, 0, 0): "oak_stairs[facing=south]"})
    assert grid[(0, 0, 0)] == "minecraft:oak_stairs[facing=south,shape=outer_left]"
    assert grid[(1, 0, 0)] == "minecraft:oak_stairs[facing=south]"


def test_stairs_meeting_at_an_inside_corner_bend_the_other_way():
    grid = resolve({(1, 0, 1): "oak_stairs[facing=north]", (1, 0, 2): "oak_stairs[facing=east]"})
    assert grid[(1, 0, 1)] == "minecraft:oak_stairs[facing=north,shape=inner_right]"


@pytest.mark.parametrize("other", [
    "oak_stairs[facing=east,half=top]",  # different half
    "oak_stairs[facing=south]",          # same axis
    "stone",
])
def test_stairs_stay_straight_without_a_perpendicular_partner(other):
    grid = resolve({(0, 0, 0): "oak_stairs[facing=south]", (0, 0, 1): other})
    assert grid[(0, 0, 0)] == "minecraft:oak_stairs[facing=south]"


def test_explicit_shape_is_never_overridden():
    grid = resolve({(0, 0, 0): "oak_stairs[facing=south,shape=straight]", (0, 0, 1): "oak_stairs[facing=east]"})
    assert grid[(0, 0, 0)] == "minecraft:oak_stairs[facing=south,shape=straight]"


def test_fences_join_fences_gates_and_solid_blocks_but_not_leaves():
    grid = resolve({
        (1, 0, 1): "oak_fence", (2, 0, 1): "spruce_fence", (0, 0, 1): "stone",
        (1, 0, 0): "oak_leaves", (1, 0, 2): "oak_fence_gate[facing=east]",
    })
    assert grid[(1, 0, 1)] == "minecraft:oak_fence[east=true,south=true,west=true]"
    assert grid[(2, 0, 1)] == "minecraft:spruce_fence[west=true]"


def test_nether_brick_fences_only_join_each_other():
    grid = resolve({(0, 0, 0): "nether_brick_fence", (1, 0, 0): "oak_fence", (0, 0, 1): "nether_brick_fence"})
    assert grid[(0, 0, 0)] == "minecraft:nether_brick_fence[south=true]"


def test_fences_join_the_full_back_of_a_stair_only():
    grid = resolve({(0, 0, 0): "oak_fence", (1, 0, 0): "oak_stairs[facing=west]",
                    (0, 0, 1): "oak_stairs[facing=east]", (0, 0, -1): "stone_slab[type=double]"})
    assert grid[(0, 0, 0)] == "minecraft:oak_fence[east=true,north=true]"


def test_panes_join_panes_bars_walls_and_glass():
    grid = resolve({(1, 0, 0): "glass_pane", (0, 0, 0): "glass", (2, 0, 0): "iron_bars",
                    (1, 0, 1): "cobblestone_wall", (1, 0, -1): "oak_slab"})
    assert grid[(1, 0, 0)] == "minecraft:glass_pane[east=true,south=true,west=true]"


def test_walls_are_low_tall_under_blocks_and_drop_the_post_in_straight_runs():
    grid = resolve({(0, 0, 0): "cobblestone_wall", (1, 0, 0): "cobblestone_wall", (2, 0, 0): "cobblestone_wall",
                    (1, 1, 0): "stone"})
    assert grid[(0, 0, 0)] == "minecraft:cobblestone_wall[east=low]"
    assert grid[(1, 0, 0)] == "minecraft:cobblestone_wall[east=tall,up=false,west=tall]"
    assert grid[(2, 0, 0)] == "minecraft:cobblestone_wall[west=low]"


def test_wall_keeps_its_post_under_a_lantern_and_at_corners():
    grid = resolve({(0, 0, 0): "cobblestone_wall", (1, 0, 0): "cobblestone_wall", (2, 0, 0): "cobblestone_wall",
                    (1, 1, 0): "lantern", (0, 0, 1): "cobblestone_wall"})
    assert grid[(1, 0, 0)] == "minecraft:cobblestone_wall[east=low,west=low]"
    assert grid[(0, 0, 0)] == "minecraft:cobblestone_wall[east=low,south=low]"


def test_straight_wall_runs_drop_the_post_when_nothing_is_above():
    grid = resolve({(-1, 0, 0): "cobblestone_wall", (0, 0, 0): "cobblestone_wall", (1, 0, 0): "cobblestone_wall"})
    assert grid[(0, 0, 0)] == "minecraft:cobblestone_wall[east=low,up=false,west=low]"


def test_stacked_walls_follow_the_post_of_the_wall_above():
    grid = resolve({(0, 1, 0): "cobblestone_wall", (0, 0, 0): "cobblestone_wall",
                    (-1, 0, 0): "cobblestone_wall", (1, 0, 0): "cobblestone_wall"})
    assert grid[(0, 0, 0)] == "minecraft:cobblestone_wall[east=low,west=low]"


@pytest.mark.parametrize("neighbour", [
    "chest", "hopper", "ladder", "oak_button", "white_bed", "campfire", "water_cauldron",
    "flower_pot", "potted_poppy", "lever", "oak_sign", "rail", "honey_block",
])
def test_nothing_joins_blocks_without_full_solid_sides(neighbour):
    grid = resolve({(0, 0, 0): "glass_pane", (0, 0, -1): neighbour, (1, 0, 0): "oak_fence", (1, 0, -1): neighbour})
    assert grid[(0, 0, 0)] == "minecraft:glass_pane", "panes join neither the block nor the fence"
    assert grid[(1, 0, 0)] == "minecraft:oak_fence"


@pytest.mark.parametrize("neighbour", ["sea_lantern", "bedrock", "soul_sand", "snow_block", "bamboo_block"])
def test_full_blocks_with_misleading_names_are_still_joined(neighbour):
    grid = resolve({(0, 0, 0): "oak_fence", (0, 0, -1): neighbour})
    assert grid[(0, 0, 0)] == "minecraft:oak_fence[north=true]"


def test_modded_stairs_fences_and_walls_are_left_for_the_game():
    grid = {(0, 0, 0): "create:copper_fence", (1, 0, 0): "minecraft:oak_fence",
            (0, 0, 1): "mod:fancy_stairs[facing=south]", (0, 0, 2): "mod:fancy_stairs[facing=east]"}
    resolved = resolve_states(grid)
    assert resolved[(0, 0, 0)] == "create:copper_fence"
    assert resolved[(0, 0, 1)] == "mod:fancy_stairs[facing=south]"
    assert resolved[(1, 0, 0)] == "minecraft:oak_fence[west=true]"


def test_air_and_other_blocks_are_left_alone():
    grid = {(0, 0, 0): "minecraft:air", (1, 0, 0): "stone", (2, 0, 0): "oak_door[half=lower]"}
    assert resolve_states(grid) == grid


def test_dry_run_sends_resolved_states(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "corner.json").write_text(
        '{"parts": [{"type": "hip_roof", "from": [0,0,0], "to": [2,0,2], "block": "oak_stairs", "max_layers": 1},'
        ' {"type": "box", "from": [4,0,0], "to": [6,0,0], "block": "oak_fence"}]}', encoding="utf-8")
    assert main(["place", "corner.json", "--origin", "0", "64", "0", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "minecraft:oak_stairs[facing=south,shape=outer_left]" in out
    assert "setblock 5 64 0 minecraft:oak_fence[east=true,west=true]" in out
