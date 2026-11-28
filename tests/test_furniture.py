import json

import pytest

from mcbuild.blocks import normalize_block
from mcbuild.blueprint import BlueprintError, build_grid
from mcbuild.cli import main
from mcbuild.furniture import THEMES, expand_furnish, expand_hanging_lantern, expand_staircase

ROOM = {"from": [0, 1, 0], "to": [10, 6, 10]}


def test_staircase_climbs_its_facing_and_clears_headroom():
    cells = expand_staircase({"from": [2, 1, 5], "facing": "north", "rise": 4, "width": 2, "block": "oak_stairs"})
    assert cells[(2, 1, 5)] == "minecraft:oak_stairs[facing=north]"
    assert cells[(3, 4, 2)] == "minecraft:oak_stairs[facing=north]", "width grows clockwise, to the east"
    assert cells[(2, 4, 4)] == "minecraft:air" and cells[(2, 7, 2)] == "minecraft:air"
    assert sum(1 for block in cells.values() if "stairs" in block) == 8


def test_staircase_needs_stairs_and_sane_sizes():
    with pytest.raises(Exception, match="stairs"):
        expand_staircase({"from": [0, 0, 0], "rise": 3, "block": "stone"})
    with pytest.raises(Exception):
        expand_staircase({"from": [0, 0, 0], "rise": 0, "block": "oak_stairs"})


def test_hanging_lantern_hangs_below_its_chain():
    cells = expand_hanging_lantern({"pos": [1, 9, 1], "chain": 2})
    assert cells == {(1, 9, 1): "minecraft:chain[axis=y]", (1, 8, 1): "minecraft:chain[axis=y]",
                     (1, 7, 1): "minecraft:lantern[hanging=true]"}


@pytest.mark.parametrize("theme", sorted(THEMES))
def test_every_theme_furnishes_a_room_with_valid_blocks(theme):
    cells = expand_furnish({**ROOM, "theme": theme, "seed": 3})
    assert len(cells) > 10
    assert all(normalize_block(block) == block for block in cells.values())
    assert all(0 <= x <= 10 and 1 <= y <= 6 and 0 <= z <= 10 for x, y, z in cells)
    assert any("lantern[hanging=true]" in block for block in cells.values())


def test_furnish_is_repeatable_and_respects_keep_clear():
    spec = {**ROOM, "theme": "hall", "keep_clear": [[[0, 1, 0], [10, 1, 3]], [[4, 1, 4], [6, 1, 6]]]}
    first, second = expand_furnish(spec), expand_furnish(spec)
    assert first == second
    floor_pieces = [pos for pos, block in first.items() if "_log" not in block]  # beams span the ceiling
    assert not any(z <= 3 or (4 <= x <= 6 and 4 <= z <= 6) for x, _, z in floor_pieces)
    assert any("stripped_spruce_log[axis=x]" in block for block in first.values())


def test_hall_has_a_hearth_and_shrine_has_floor_candles():
    hall = expand_furnish({**ROOM, "theme": "hall"})
    assert hall[(5, 1, 5)] == "minecraft:campfire[lit=true]"
    assert hall[(5, 1, 3)] == "minecraft:spruce_stairs[facing=north]"
    shrine = expand_furnish({**ROOM, "theme": "shrine", "beams": False})
    assert shrine[(3, 1, 3)] == "minecraft:candle[candles=3,lit=true]"
    assert not any("_log" in block for block in shrine.values())
    assert shrine[(2, 6, 2)] == "minecraft:chain[axis=y]", "without beams lanterns hang on a chain"


def test_beds_take_two_cells_and_face_the_wall():
    cells = expand_furnish({**ROOM, "theme": "bedroom", "lanterns": False})
    heads = [pos for pos, block in cells.items() if "part=head" in block]
    feet = [pos for pos, block in cells.items() if "part=foot" in block]
    assert len(heads) == len(feet) == 3
    assert "facing=north" in cells[heads[0]] and heads[0][2] == 0


def test_tea_room_has_a_low_table_with_cushions_and_study_a_lectern():
    tea = expand_furnish({**ROOM, "theme": "tea_room", "colour": "green"})
    assert tea[(5, 1, 5)] == "minecraft:spruce_slab" and tea[(4, 1, 5)] == "minecraft:green_carpet"
    study = expand_furnish({**ROOM, "theme": "study", "wood": "dark_oak"})
    assert study[(5, 1, 5)] == "minecraft:lectern[facing=south]"
    assert any(block.startswith("minecraft:dark_oak_stairs") and "half=top" in block for block in study.values())


@pytest.mark.parametrize("bad", [
    {"theme": "dungeon"}, {"wood": "Oak"}, {"wood": "oak; say hi"}, {"colour": 3}, {"seed": "x"},
    {"keep_clear": "everywhere"}, {"keep_clear": [[1, 2, 3]]}, {"to": [2, 6, 2]}, {"skip_corners": 9},
])
def test_bad_furnish_specs_are_rejected(bad):
    with pytest.raises(BlueprintError):
        build_grid([{"type": "furnish", **ROOM, **bad}])


def test_render_cut_hides_upper_floors(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "two.json"
    path.write_text(json.dumps({"parts": [
        {"type": "box", "from": [0, 0, 0], "to": [4, 0, 4], "block": "stone"},
        {"type": "box", "from": [0, 5, 0], "to": [4, 5, 4], "block": "oak_planks"}]}), encoding="utf-8")
    assert main(["render", str(path), "--cut", "2", "--out", "cut.png"]) == 0
    assert main(["render", str(path), "--cut", "-5"]) == 1
    assert "removes every block" in capsys.readouterr().err
