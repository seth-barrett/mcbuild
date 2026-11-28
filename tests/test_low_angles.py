"""Looking up at a build from below, and limiting palette matches to a video's materials list."""

import pytest
from PIL import Image

from mcbuild.compare import _refine
from mcbuild.palette import Swatch, expand_allowed, restrict_library
from mcbuild.render3d import Camera, render_scene


def test_a_negative_pitch_looks_up_from_below():
    right, up, toward = Camera(0.0, -30.0).axes()
    assert toward[1] < 0, "the eye sits below the build, looking up"
    assert up[1] > 0, "the picture stays upright"
    with pytest.raises(ValueError, match="pitch"):
        Camera(0.0, -90.0).axes()


def test_from_below_the_underside_of_an_overhang_is_drawn():
    grid = {(x, 3, z): "minecraft:stone" for x in range(4) for z in range(4)}  # a floating ceiling
    above = render_scene(grid, Camera(30.0, 40.0, scale=10))
    below = render_scene(grid, Camera(30.0, -40.0, scale=10))
    assert above.size == below.size

    # The game shades bottom faces at half brightness and top faces at full, so the middle of the
    # picture is darker when the underside is what the camera sees.
    def middle(image: Image.Image) -> float:
        w, h = image.size
        pixel = image.convert("RGB").getpixel((w // 2, h // 2))
        return sum(pixel) / 3

    assert middle(below) < middle(above) * 0.75


def test_render_above_leaves_out_the_floor_so_an_eave_can_be_seen_from_below(tmp_path, capsys):
    import json
    from mcbuild.cli import main
    blueprint = tmp_path / "eave.json"
    blueprint.write_text(json.dumps({"name": "eave", "parts": [
        {"type": "box", "from": [0, 0, 0], "to": [6, 0, 6], "block": "stone"},
        {"type": "box", "from": [0, 5, 0], "to": [6, 5, 6], "block": "oak_planks"}]}), encoding="utf-8")
    out = tmp_path / "up.png"
    assert main(["render", str(blueprint), "--pitch", "-40", "--above", "3", "--out", str(out)]) == 0
    assert out.exists()
    assert main(["render", str(blueprint), "--above", "9"]) == 1
    assert "--above" in capsys.readouterr().err
    assert main(["render", str(blueprint), "--above", "4", "--cut", "2"]) == 1


def test_the_angle_search_stays_on_the_side_of_the_horizon_it_starts_on():
    def prefers_minus_fifty(camera: Camera) -> float:
        return -abs(camera.pitch + 50)
    from_above = _refine(prefers_minus_fifty, Camera(0.0, 20.0), (10.0, 5.0, 1.0))
    assert from_above.pitch >= 5, "a fit that starts above never flips to a view from below"
    from_below = _refine(prefers_minus_fifty, Camera(0.0, -20.0), (10.0, 5.0, 1.0))
    assert from_below.pitch == -50


def test_a_materials_list_becomes_the_full_blocks_to_match():
    known = {"dark_oak_planks", "spruce_planks", "stripped_spruce_log", "smooth_stone", "stone_bricks",
             "dead_bubble_coral_block", "oak_planks",
             "dark_oak_slab", "spruce_stairs", "smooth_stone_slab", "stone_brick_stairs", "oak_fence_gate"}
    allowed, unknown = expand_allowed(
        ["dark_oak_slab", "spruce_stairs", "minecraft:stripped_spruce_log", "smooth_stone_slab",
         "stone_brick_stairs", "lantern", "dead_bubble_coral_block", "oak_fence_gate"], known)
    assert allowed == {"minecraft:dark_oak_planks", "minecraft:spruce_planks", "minecraft:stripped_spruce_log",
                       "minecraft:smooth_stone", "minecraft:stone_bricks", "minecraft:dead_bubble_coral_block",
                       "minecraft:oak_planks"}
    assert unknown == ["lantern"], "blocks with no full-block look-alike are reported, not guessed"


def test_the_library_keeps_only_allowed_blocks():
    def swatch(block):
        return Swatch(block, "side", block, None, ())
    library = [swatch("minecraft:oak_planks"), swatch("minecraft:dark_oak_planks"), swatch("minecraft:stone")]
    kept = restrict_library(library, {"minecraft:oak_planks", "minecraft:stone"})
    assert [s.block for s in kept] == ["minecraft:oak_planks", "minecraft:stone"]
    with pytest.raises(ValueError, match="none of"):
        restrict_library(library, {"minecraft:glass"})
