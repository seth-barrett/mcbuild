import json

import pytest

from mcbuild.blueprint import build_grid
from mcbuild.check import check_grid, floating_blocks, half_block_gaps, rooms, unsupported
from mcbuild.cli import main


def grid(parts):
    return dict(build_grid(parts))


def box(lo, hi, block):
    return {"type": "box", "from": lo, "to": hi, "block": block}


def kinds(issues):
    return [issue.kind for issue in issues]


def test_a_slab_laid_over_a_wall_top_leaves_a_slot():
    cells = grid([box([0, 0, 0], [4, 2, 4], "stone"), box([0, 3, 0], [4, 3, 4], "smooth_quartz_slab[type=top]")])
    issues = half_block_gaps(cells)
    assert len(issues) == 1 and issues[0].severity == "error"
    assert "y=3" in issues[0].message and "below" in issues[0].message


def test_a_bottom_slab_under_a_full_block_leaves_a_slot_above():
    cells = grid([box([0, 0, 0], [2, 0, 2], "stone_slab"), box([0, 1, 0], [2, 1, 2], "stone")])
    assert "above" in half_block_gaps(cells)[0].message


def test_slabs_resting_normally_or_hidden_inside_are_fine():
    cells = grid([box([0, 0, 0], [2, 0, 2], "stone"), box([0, 1, 0], [2, 1, 2], "stone_slab")])
    assert half_block_gaps(cells) == []
    buried = grid([box([0, 0, 0], [2, 2, 2], "stone"), {"type": "blocks", "block": "stone_slab[type=top]",
                                                        "at": [[1, 1, 1]]}])
    assert half_block_gaps(buried) == []
    double = grid([box([0, 0, 0], [2, 0, 2], "stone"), box([0, 1, 0], [2, 1, 2], "stone_slab[type=double]")])
    assert half_block_gaps(double) == []


def raised(blocks):
    """Blocks set on a stone pad, so nothing sits on the build's bottom (terrain) layer."""
    cells = {(x, 0, z): "minecraft:stone" for x in range(-2, 3) for z in range(-2, 3)}
    cells.update({pos: f"minecraft:{block}" for pos, block in blocks.items()})
    return cells


@pytest.mark.parametrize("blocks", [
    {(0, 1, 0): "stone", (0, 2, 0): "crimson_roots"},
    {(0, 1, 0): "crimson_nylium", (0, 2, 0): "poppy"},
    {(0, 1, 0): "white_carpet", (0, 2, 0): "candle"},
    {(0, 2, 0): "lantern[hanging=true]"},
    {(0, 1, 0): "red_wall_banner[facing=south]"},
    {(0, 1, 0): "stone_slab", (0, 2, 0): "oak_door[half=lower]"},
    {(0, 2, 0): "white_carpet"},
    {(0, 1, 0): "stone", (0, 2, 0): "tall_grass[half=upper]"},
    {(0, 1, 0): "stone", (0, 2, 0): "sugar_cane"},
    {(0, 2, 0): "hanging_roots"},
    {(0, 1, 0): "white_carpet", (0, 2, 0): "oak_sign"},
    {(0, 3, 0): "chain[axis=x]", (0, 2, 0): "lantern[hanging=true]"},
    {(0, 1, 0): "oak_wall_hanging_sign[facing=north]"},
    {(0, 2, 0): "oak_hanging_sign"},
])
def test_blocks_the_game_would_drop_are_errors(blocks):
    issues = unsupported(raised(blocks))
    assert len(issues) == 1 and issues[0].severity == "error", issues


@pytest.mark.parametrize("blocks", [
    {(0, 1, 0): "crimson_nylium", (0, 2, 0): "crimson_roots"},
    {(0, 1, 0): "grass_block", (0, 2, 0): "poppy"},
    {(0, 1, 0): "oak_stairs[half=top]", (0, 2, 0): "candle"},
    {(0, 1, 0): "oak_fence", (0, 2, 0): "lantern"},
    {(0, 3, 0): "stone", (0, 2, 0): "chain[axis=y]", (0, 1, 0): "lantern[hanging=true]"},
    {(0, 1, -1): "stone", (0, 1, 0): "red_wall_banner[facing=south]"},
    {(0, 1, 0): "potted_bamboo"},
    {(0, 1, 0): "grass_block", (0, 2, 0): "tall_grass[half=lower]", (0, 3, 0): "tall_grass[half=upper]"},
    {(0, 1, 0): "sand", (0, 2, 0): "sugar_cane", (0, 3, 0): "sugar_cane"},
    {(0, 1, 0): "red_terracotta", (0, 2, 0): "dead_bush"},
    {(0, 1, 0): "stone", (0, 2, 0): "brown_mushroom"},
    {(0, 3, 0): "stone", (0, 2, 0): "hanging_roots"},
    {(0, 2, 0): "cobweb"},
    {(0, 1, 0): "stone_slab", (0, 2, 0): "oak_sign"},
    {(0, 1, 0): "oak_stairs[facing=east]", (0, 2, 0): "red_banner"},
    {(1, 1, 0): "stone", (0, 1, 0): "oak_wall_hanging_sign[facing=north]"},
    {(0, 3, 0): "oak_fence", (0, 2, 0): "oak_hanging_sign"},
])
def test_supported_blocks_pass(blocks):
    assert unsupported(raised(blocks)) == []


def test_blocks_on_the_bottom_layer_stand_on_the_terrain():
    assert unsupported({(0, 0, 0): "minecraft:oak_door[half=lower]", (1, 0, 0): "minecraft:poppy"}) == []


def test_floating_blocks_are_found_but_edge_contact_counts_as_joined():
    cells = grid([box([0, 0, 0], [2, 0, 2], "stone"), {"type": "blocks", "block": "stone", "at": [[1, 5, 1]]},
                  {"type": "blocks", "block": "stone_slab", "at": [[3, 1, 2]]}])  # touches along an edge
    issues = floating_blocks(cells)
    assert len(issues) == 1 and issues[0].positions == ((1, 5, 1),)
    assert floating_blocks(grid([box([0, 0, 0], [1, 0, 1], "stone")])) == []


def hut(extra=()):
    return [box([0, 0, 0], [6, 0, 6], "stone"), {"type": "walls", "from": [0, 1, 0], "to": [6, 4, 6], "block": "stone"},
            box([0, 5, 0], [6, 5, 6], "stone"), *extra]


def test_a_closed_room_is_reported_as_sealed_only():
    assert kinds(rooms(grid(hut()))) == ["sealed room"]


def test_a_door_alone_does_not_furnish_a_room_but_a_bed_does():
    with_door = hut([{"type": "clear", "from": [3, 1, 6], "to": [3, 2, 6]},
                     {"type": "door", "pos": [3, 1, 6], "block": "oak_door"}])
    assert kinds(rooms(grid(with_door))) == ["empty room"]
    bed = {"type": "blocks", "block": "red_bed[facing=north,part=head]", "at": [[2, 1, 2]]}
    assert kinds(rooms(grid(hut([bed])))) == ["sealed room"]


def test_rooms_with_carpet_or_slab_floors_are_still_checked():
    carpeted = hut([box([1, 1, 1], [5, 1, 5], "white_carpet")])
    assert "sealed room" in kinds(rooms(grid(carpeted)))


def test_room_checks_are_skipped_for_huge_builds(monkeypatch):
    import mcbuild.check as check
    monkeypatch.setattr(check, "MAX_ROOM_CHECK_CELLS", 10)
    assert kinds(check.rooms(grid(hut()))) == ["rooms not checked"]


def test_a_door_and_furniture_satisfy_the_room_checks():
    parts = hut([{"type": "clear", "from": [3, 1, 6], "to": [3, 2, 6]},
                 {"type": "door", "pos": [3, 1, 6], "block": "oak_door"},
                 {"type": "furnish", "from": [1, 1, 1], "to": [5, 4, 5], "theme": "lookout"}])
    assert rooms(grid(parts)) == []


def test_a_tall_shaft_without_floors_is_reported():
    tower = [box([0, 0, 0], [4, 0, 4], "stone"), {"type": "walls", "from": [0, 1, 0], "to": [4, 20, 4], "block": "stone"},
             box([0, 21, 0], [4, 21, 4], "stone"), {"type": "door", "pos": [2, 1, 4], "block": "oak_door"},
             {"type": "blocks", "block": "lantern", "at": [[2, 1, 2]]}]
    issues = rooms(grid(tower))
    assert kinds(issues) == ["missing floor"] and "20 blocks" in issues[0].message


def test_check_grid_puts_errors_first_and_empty_grids_pass():
    cells = grid(hut([box([0, 6, 0], [6, 6, 6], "stone_slab[type=top]")]))
    assert check_grid(cells)[0].severity == "error"
    assert kinds(check_grid(cells))[-1] == "sealed room"
    assert check_grid({}) == []


def write(tmp_path, parts):
    path = tmp_path / "b.json"
    path.write_text(json.dumps({"parts": parts}), encoding="utf-8")
    return path


def test_check_command_and_place_refuse_builds_with_errors(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    bad = write(tmp_path, [box([0, 0, 0], [2, 0, 2], "stone"), box([0, 1, 0], [2, 1, 2], "stone_slab[type=top]")])
    assert main(["check", str(bad)]) == 1
    assert main(["place", str(bad), "--origin", "0", "64", "0"]) == 1
    out = capsys.readouterr().out
    assert "half-block gap" in out and "not placing" in out
    assert main(["place", str(bad), "--origin", "0", "64", "0", "--dry-run"]) == 0
    good = write(tmp_path, [box([0, 0, 0], [2, 0, 2], "stone")])
    assert main(["check", str(good)]) == 0
    assert "no problems found" in capsys.readouterr().out
