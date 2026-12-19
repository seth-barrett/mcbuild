"""Block-by-block comparison of a blueprint with a picture and with a same-angle in-game screenshot."""

import json

import pytest
from PIL import Image

from mcbuild.assets import BlockModels
from mcbuild.blockdiff import (
    cell_map, fitted_ids, judge_blocks, judge_shot, player_ids, player_view, regions_of, shot_ids, shot_view,
)
from mcbuild.cli import main
from mcbuild.colors import block_colour
from mcbuild.palette import make_swatch
from mcbuild.render3d import BACKGROUND, Camera, render_scene
from mcbuild.silhouette import reference_mask
from mcbuild.textures import TextureSet

WALL = {(x, y, 0): "minecraft:oak_planks" for x in range(5) for y in range(4)}
WALL_STONE_ROW = {**WALL, **{(x, 0, 0): "minecraft:stone" for x in range(5)}}
CAMERA = Camera(0.0, 20.0, scale=24)


def flat_render(grid, camera=CAMERA):
    return render_scene(grid, camera, TextureSet(None, None), BlockModels(None)).convert("RGB")


def flat_library(*blocks):
    swatches = []
    for block in blocks:
        image = Image.new("RGB", (16, 16), block_colour(block)[:3])
        swatches += [make_swatch(block, face, block, image) for face in ("top", "side")]
    return swatches


def test_the_cell_map_keeps_the_nearest_block_and_marks_top_faces():
    cells = {(0, 0, 0): "minecraft:stone", (0, 0, 1): "minecraft:dirt"}
    ids, positions = cell_map(cells, Camera(0.0, 60.0), 200)
    values = {ids.getpixel((x, y)) for x in range(ids.width) for y in range(ids.height)} - {0}
    seen = {positions[(v - 1) // 2] for v in values}
    assert (0, 0, 1) in seen, "the block nearer a camera to the south is drawn"
    assert any((v - 1) % 2 == 1 for v in values), "top faces are marked from above"


def test_a_wrong_block_in_the_picture_is_named_with_what_it_looks_like():
    picture_grid = dict(WALL)
    picture_grid[(2, 1, 0)] = "minecraft:stone"
    picture = flat_render(picture_grid)
    mask = reference_mask(picture.convert("RGBA"), [BACKGROUND[:3]])
    ids, positions = fitted_ids(WALL, CAMERA, mask)
    regions = regions_of(WALL, ids, positions, picture, mask)
    findings = judge_blocks(regions, flat_library("minecraft:oak_planks", "minecraft:stone"))
    assert [(f.pos, f.seen) for f in findings] == [((2, 1, 0), "minecraft:stone")]
    assert findings[0].kind == "block" and findings[0].box[2] > findings[0].box[0]


def test_a_cropped_frame_is_lined_up_by_what_the_blocks_look_like():
    blueprint = {(x, y, 0): "minecraft:oak_planks" for x in range(8) for y in range(6)}
    blueprint.update({(x, 0, 0): "minecraft:stone" for x in range(8)})  # a stone footing row
    picture_grid = dict(blueprint)
    picture_grid[(5, 4, 0)] = "minecraft:stone"
    full = flat_render(picture_grid, Camera(0.0, 15.0, scale=24))
    cropped = full.crop((0, 0, full.width, full.height - 60))  # half the footing row is cut off
    mask = reference_mask(cropped.convert("RGBA"), [BACKGROUND[:3]])
    library = flat_library("minecraft:oak_planks", "minecraft:stone")
    ids, positions = fitted_ids(blueprint, Camera(0.0, 15.0), mask, cropped, library)
    findings = judge_blocks(regions_of(blueprint, ids, positions, cropped, mask), library)
    assert [(f.pos, f.seen) for f in findings if f.kind == "block"] == [((5, 4, 0), "minecraft:stone")]


def test_a_block_the_picture_does_not_have_is_reported_as_extra():
    blueprint = dict(WALL)
    blueprint[(2, 4, 0)] = "minecraft:oak_planks"  # a chimney the picture does not show
    picture = flat_render(WALL)
    mask = reference_mask(picture.convert("RGBA"), [BACKGROUND[:3]])
    ids, positions = fitted_ids(blueprint, CAMERA, mask)
    regions = regions_of(blueprint, ids, positions, picture, mask)
    findings = judge_blocks(regions, flat_library("minecraft:oak_planks"))
    assert any(f.kind == "extra" for f in findings)


def test_a_screenshot_from_the_camera_spot_lines_up_without_fitting():
    view, offset = shot_view(WALL, CAMERA, 30.0, (320, 240))
    centre = view.screen((2.5, 2.0, 0.5))
    assert abs(centre[0] + offset[0] - 160) < 1 and abs(centre[1] + offset[1] - 120) < 1
    ids, positions = shot_ids(WALL, CAMERA, 30.0, (320, 240))
    assert ids.size == (320, 240) and ids.getpixel((160, 120)) > 0


def test_a_player_view_looks_where_the_player_faces():
    view, offset = player_view((2.5, 2.0, -10.0), 0.0, 0.0, 70.0, (320, 240))  # yaw 0 faces south (+z)
    x, y = view.screen((2.5, 2.0, 0.0))
    assert abs(x + offset[0] - 160) < 0.5 and abs(y + offset[1] - 120) < 0.5
    x, _ = view.screen((0.0, 2.0, 0.0))
    assert x + offset[0] > 160, "facing south, west (smaller x) is on the right of the picture"
    _, y = view.screen((2.5, 5.0, 0.0))
    assert y + offset[1] < 120, "higher blocks are higher in the picture"


def test_frame_and_shot_disagreeing_on_a_block_is_reported():
    frame = Image.new("RGB", (60, 20), (150, 110, 60))
    shot = frame.copy()
    shot.paste((120, 120, 120), (20, 0, 40, 20))
    ids = Image.new("I", (60, 20), 0)
    for index in range(3):
        ids.paste(index * 2 + 1, (index * 20, 0, index * 20 + 20, 20))
    cells = {(0, 0, 0): "minecraft:oak_planks", (1, 0, 0): "minecraft:oak_planks", (2, 0, 0): "minecraft:oak_planks"}
    positions = [(0, 0, 0), (1, 0, 0), (2, 0, 0)]
    everything = Image.new("L", (60, 20), 255)
    frame_regions = regions_of(cells, ids, positions, frame, everything)
    shot_regions = regions_of(cells, ids, positions, shot, everything)
    findings = judge_shot(frame_regions, shot_regions)
    assert [f.pos for f in findings] == [(1, 0, 0)] and findings[0].kind == "differs"


def test_diff_command_writes_a_report_and_suggests_the_camera(tmp_path, capsys):
    blueprint = tmp_path / "wall.json"
    blueprint.write_text(json.dumps({"name": "wall", "parts": [
        {"type": "box", "from": [0, 0, 0], "to": [4, 3, 0], "block": "oak_planks"}]}), encoding="utf-8")
    picture_grid = dict(WALL)
    picture_grid[(2, 1, 0)] = "minecraft:stone"
    picture_path = tmp_path / "frame.png"
    render_scene(picture_grid, CAMERA, TextureSet(), BlockModels()).save(picture_path)  # as the command sees blocks
    out = tmp_path / "diff.png"
    code = main(["diff", str(blueprint), str(picture_path), "--yaw", "0", "--pitch", "20", "--no-fit",
                 "--background", "#ECF0F4", "--only", "oak_planks,stone", "--out", str(out)])
    text = capsys.readouterr().out
    assert code == 0 and out.exists()
    assert "2 1 0" in text and "stone" in text
    assert "mcbuild camera" in text, "the same view in game is one command away"
    with pytest.raises(SystemExit):
        main(["diff", str(blueprint)])
