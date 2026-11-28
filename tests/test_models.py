import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from mcbuild.assets import JAR_MODELS, JAR_STATES, AssetError, BlockModels, extract_models
from mcbuild.quads import bake_parts, direction_of, legacy_block
from mcbuild.render3d import BACKGROUND, Camera, render_scene
from mcbuild.textures import TextureSet, tint_for

DIRS = ("down", "up", "north", "south", "west", "east")
RED, BLUE = (200, 30, 30, 255), (30, 30, 200, 255)


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def png(colour, size=(16, 16)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGBA", size, colour).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def assets(tmp_path):
    root = tmp_path / "cache"
    states, models = root / "blockstates", root / "models" / "block"
    write_json(states / "oak_stairs.json", {"variants": {
        "facing=east,half=bottom,shape=straight": {"model": "minecraft:block/oak_stairs"},
        "facing=south,half=bottom,shape=straight": {"model": "minecraft:block/oak_stairs", "y": 90, "uvlock": True},
        "facing=east,half=top,shape=straight": {"model": "minecraft:block/oak_stairs", "x": 180, "uvlock": True},
        "facing=east,half=bottom,shape=outer_left": [{"model": "minecraft:block/oak_stairs_outer", "y": 270}],
    }})
    write_json(models / "stairs.json", {"textures": {"particle": "#side"}, "elements": [
        {"from": [0, 0, 0], "to": [16, 8, 16], "faces": {
            d: {"texture": "#bottom" if d == "down" else "#top" if d == "up" else "#side", "cullface": d}
            for d in DIRS}},
        {"from": [8, 8, 0], "to": [16, 16, 16], "faces": {
            "up": {"texture": "#top", "cullface": "up"}, "east": {"texture": "#side", "cullface": "east"},
            "west": {"texture": "#side"}, "north": {"texture": "#side", "cullface": "north"},
            "south": {"texture": "#side", "cullface": "south"}}},
    ]})
    for name in ("oak_stairs", "oak_stairs_outer"):
        write_json(models / f"{name}.json", {"parent": "minecraft:block/stairs", "textures": {
            "bottom": "minecraft:block/oak_planks", "top": "#bottom", "side": "block/oak_planks"}})
    write_json(states / "oak_fence.json", {"multipart": [
        {"apply": {"model": "minecraft:block/oak_fence_post"}},
        {"when": {"north": "true"}, "apply": {"model": "minecraft:block/oak_fence_side", "uvlock": True}},
        {"when": {"east": "true"}, "apply": {"model": "minecraft:block/oak_fence_side", "y": 90}},
        {"when": {"OR": [{"south": "true"}, {"west": "true"}]},
         "apply": [{"model": "minecraft:block/oak_fence_side", "y": 180}]},
    ]})
    write_json(models / "oak_fence_post.json", {"textures": {"texture": "block/oak_planks"}, "elements": [
        {"from": [6, 0, 6], "to": [10, 16, 10], "faces": {d: {"texture": "#texture"} for d in DIRS}}]})
    write_json(models / "oak_fence_side.json", {"textures": {"texture": "block/oak_planks"}, "elements": [
        {"from": [7, 12, 0], "to": [9, 15, 9], "faces": {d: {"texture": "#texture"} for d in DIRS}}]})
    write_json(states / "stone.json", {"variants": {"": {"model": "minecraft:block/stone"}}})
    write_json(models / "stone.json", {"parent": "block/cube_all", "textures": {"all": "minecraft:block/stone"}})
    write_json(models / "cube_all.json", {"parent": "block/cube", "textures": {d: "#all" for d in DIRS}})
    write_json(models / "cube.json", {"elements": [
        {"from": [0, 0, 0], "to": [16, 16, 16], "faces": {d: {"texture": "#" + d, "cullface": d} for d in DIRS}}]})
    write_json(states / "glass.json", {"variants": {"": {"model": "minecraft:block/glass"}}})
    write_json(models / "glass.json", {"parent": "block/cube_all", "textures": {"all": "block/glass"}})
    write_json(states / "grass_block.json", {"variants": {"": {"model": "minecraft:block/grass_block"}}})
    write_json(models / "grass_block.json", {"elements": [{"from": [0, 0, 0], "to": [16, 16, 16], "faces": {
        "up": {"texture": "block/grass_block_top", "tintindex": 0, "cullface": "up"},
        **{d: {"texture": "block/stone", "cullface": d} for d in DIRS if d != "up"}}}]})
    write_json(states / "poppy.json", {"variants": {"": {"model": "minecraft:block/poppy"}}})
    write_json(models / "poppy.json", {"parent": "minecraft:block/cross", "textures": {"cross": "block/poppy"}})
    tilt = {"origin": [8, 8, 8], "axis": "y", "angle": 45, "rescale": True}
    write_json(models / "cross.json", {"elements": [
        {"from": [0.8, 0, 8], "to": [15.2, 16, 8], "rotation": tilt, "shade": False,
         "faces": {"north": {"uv": [0, 0, 16, 16], "texture": "#cross"},
                   "south": {"uv": [0, 0, 16, 16], "texture": "#cross"}}},
        {"from": [8, 0, 0.8], "to": [8, 16, 15.2], "rotation": tilt, "shade": False,
         "faces": {"west": {"uv": [0, 0, 16, 16], "texture": "#cross"},
                   "east": {"uv": [0, 0, 16, 16], "texture": "#cross"}}}]})
    write_json(states / "chest.json", {"variants": {"facing=north": {"model": "minecraft:block/chest"}}})
    write_json(models / "chest.json", {"textures": {"particle": "block/oak_planks"}})
    write_json(states / "light.json", {"variants": {"level=0": {"model": "minecraft:block/light_00"}}})
    write_json(models / "light_00.json", {"parent": "minecraft:item/generated", "textures": {"layer0": "x"}})
    write_json(states / "loop.json", {"variants": {"": {"model": "minecraft:block/loop_a"}}})
    write_json(models / "loop_a.json", {"parent": "block/loop_b"})
    write_json(models / "loop_b.json", {"parent": "block/loop_a"})
    write_json(states / "odd.json", {"something": []})
    (states / "broken.json").write_text("{not json", encoding="utf-8")

    textures = root / "textures"
    textures.mkdir()
    (textures / "stone.png").write_bytes(png(RED))
    (textures / "oak_planks.png").write_bytes(png(BLUE))
    (textures / "glass.png").write_bytes(png((200, 220, 255, 90)))
    (textures / "grass_block_top.png").write_bytes(png((200, 200, 200, 255)))
    poppy = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    poppy.paste((220, 20, 20, 255), (6, 4, 10, 12))
    buffer = io.BytesIO()
    poppy.save(buffer, format="PNG")
    (textures / "poppy.png").write_bytes(buffer.getvalue())
    return root


def models_and_textures(root):
    return BlockModels(root), TextureSet(root / "textures")


def test_variants_resolve_with_game_defaults_and_rotation(assets):
    models = BlockModels(assets)
    assert models.available
    east = models.parts("oak_stairs[facing=east]")
    assert len(east) == 1 and (east[0].x, east[0].y) == (0, 0)
    assert {face.texture for element in east[0].elements for face in element.faces} == {"oak_planks"}
    south = models.parts("minecraft:oak_stairs[facing=south]")
    assert (south[0].y, south[0].uvlock) == (90, True)
    assert models.parts("oak_stairs[facing=east,half=top]")[0].x == 180
    assert models.parts("oak_stairs[facing=east,shape=outer_left]")[0].y == 270
    assert models.parts("oak_stairs[facing=west]") == ()


def test_multipart_adds_a_piece_per_matching_condition(assets):
    models = BlockModels(assets)
    assert len(models.parts("oak_fence")) == 1
    assert len(models.parts("oak_fence[north=true]")) == 2
    pieces = models.parts("oak_fence[north=true,east=true,west=true]")
    assert [piece.y for piece in pieces] == [0, 0, 90, 180]


def test_blocks_outside_the_game_data_return_none(assets):
    models = BlockModels(assets)
    for block in ("create:andesite_casing", "minecraft:../stone", "minecraft:sub/stone",
                  "not_a_block", "odd", "broken"):
        assert models.parts(block) is None
    assert models.parts("loop")[0].elements == ()
    assert models.parts("light")[0].elements == ()
    assert models.parts("chest")[0].particle == "oak_planks"
    assert not BlockModels(None).available and BlockModels(None).parts("stone") is None
    assert not BlockModels(assets / "missing").available


def test_baked_stairs_turn_with_their_facing(assets):
    models = BlockModels(assets)
    east = bake_parts(models.parts("oak_stairs[facing=east]"))
    south = bake_parts(models.parts("oak_stairs[facing=south]"))

    def step_top(baked):
        return next(q for q in baked.quads if direction_of(q.normal) == "up" and q.corners[0][1] == 1.0)

    assert min(c[0] for c in step_top(east).corners) == 0.5, "east-facing step sits on the east half"
    assert min(c[2] for c in step_top(south).corners) == 0.5, "south-facing step sits on the south half"
    assert step_top(south).uv == (0.0, 0.5, 1.0, 1.0), "uvlock keeps the texture lined up with the world"
    assert {q.cullface for q in south.quads if direction_of(q.normal) == "south"} == {"south"}
    upside_down = bake_parts(models.parts("oak_stairs[facing=east,half=top]"))
    assert max(c[1] for q in upside_down.quads if direction_of(q.normal) == "down" for c in q.corners) == 0.5


def test_full_cubes_are_detected_and_crosses_are_diagonal(assets):
    models = BlockModels(assets)
    stone = bake_parts(models.parts("stone"))
    assert stone.full_cube and stone.full_textures == ("stone",) * 6
    assert not bake_parts(models.parts("oak_stairs[facing=east]")).full_cube
    cross = bake_parts(models.parts("poppy"))
    assert len(cross.quads) == 4
    assert all(abs(abs(q.normal[0]) - abs(q.normal[2])) < 1e-6 for q in cross.quads)
    assert all(not q.shade for q in cross.quads)
    spans = [max(c[0] for c in q.corners) - min(c[0] for c in q.corners) for q in cross.quads]
    assert all(abs(span - 0.9) < 1e-6 for span in spans), "rescale stretches the planes (0.64 without it)"


def test_legacy_boxes_cover_blocks_without_models(assets):
    textures = TextureSet(assets / "textures")
    cube = legacy_block("create:casing", textures)
    assert cube.full_cube and len(cube.quads) == 6
    assert legacy_block("chest", textures, "oak_planks").quads[0].texture == "oak_planks"
    fence = legacy_block("oak_fence[north=true,east=true]", textures)
    assert len(fence.quads) == 18
    assert len(legacy_block("poppy", textures).quads) == 4


def colours(image):
    return {colour for _, colour in image.getcolors(maxcolors=1_000_000)}


def test_render_uses_model_textures_tint_and_falls_back_cleanly(assets):
    models, textures = models_and_textures(assets)
    scene = {
        (0, 0, 0): "minecraft:grass_block", (1, 0, 0): "minecraft:stone", (2, 0, 0): "minecraft:glass",
        (0, 1, 0): "minecraft:poppy", (1, 1, 0): "minecraft:chest", (2, 1, 0): "minecraft:light",
        (3, 0, 0): "create:casing", (0, 0, 1): "minecraft:oak_stairs[facing=south]",
        (1, 0, 1): "minecraft:oak_fence", (2, 0, 1): "minecraft:oak_fence",
    }
    image = render_scene(scene, Camera(30, 35, scale=32), textures, models)
    found = colours(image)
    tinted = tuple(round(200 * channel / 255) for channel in tint_for("grass_block"))
    assert any(all(abs(c[i] - tinted[i]) <= 1 for i in range(3)) for c in found), "grass top is tinted green"
    assert any(c[0] > 150 and c[1] < 40 and c[2] < 40 for c in found), "poppy petals are drawn"
    assert any(c[2] > 150 and c[0] < 40 for c in found), "oak planks texture is used"


def test_faces_between_solid_blocks_and_between_glass_are_hidden(assets):
    models, textures = models_and_textures(assets)
    one = render_scene({(0, 0, 0): "minecraft:stone"}, Camera(0, 30, scale=32), textures, models)
    two = render_scene({(0, 0, 0): "minecraft:stone", (1, 0, 0): "minecraft:stone"},
                       Camera(0, 30, scale=32), textures, models)
    assert colours(two) == colours(one), "the hidden shared side adds no new shade"
    glass = render_scene({(0, 0, 0): "minecraft:glass", (1, 0, 0): "minecraft:glass"},
                         Camera(90, 20, scale=32), textures, models)
    alone = render_scene({(0, 0, 0): "minecraft:glass"}, Camera(90, 20, scale=32), textures, models)
    centre = lambda image: image.getpixel((image.width // 2, image.height // 2 + 8))
    assert centre(glass) == centre(alone), "the glass face behind is not drawn through the front one"
    assert BACKGROUND in colours(glass)


def build_jar(path, entries):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


def test_extract_models_copies_only_flat_json_objects(tmp_path):
    jar = build_jar(tmp_path / "client.jar", {
        JAR_STATES + "stone.json": json.dumps({"variants": {}}),
        JAR_MODELS + "cube.json": json.dumps({"elements": []}),
        JAR_MODELS + "../../evil.json": "{}",
        JAR_MODELS + "sub/nested.json": "{}",
        JAR_MODELS + "list.json": "[1, 2]",
        JAR_MODELS + "bad.json": "{oops",
        JAR_MODELS + "big.json": "{" + " " * 300_000 + "}",
        JAR_MODELS + "notes.txt": "hi",
        "assets/minecraft/models/item/stick.json": "{}",
    })
    root = tmp_path / "cache"
    assert extract_models(jar, root) == (1, 1)
    assert sorted(p.name for p in (root / "models" / "block").iterdir()) == ["cube.json"]
    assert not (tmp_path / "evil.json").exists()
    with pytest.raises(AssetError, match="cannot open"):
        extract_models(tmp_path / "missing.jar", root)


def test_malformed_model_content_is_skipped(tmp_path):
    root = tmp_path / "cache"
    write_json(root / "blockstates" / "weird.json", {"variants": {"": {"model": "minecraft:block/weird", "x": 45}}})
    write_json(root / "models" / "block" / "weird.json", {"textures": {"a": "#b", "b": "#a"}, "elements": [
        {"from": [0, 0, 0], "to": [16, 16], "faces": {"up": {"texture": "#a"}}},
        {"from": [0, 0, 0], "to": [16, 1e9, 16], "faces": {"up": {"texture": "#a"}}},
        {"from": [0, 0, 0], "to": [16, 16, 16], "rotation": {"origin": [8, 8, 8], "axis": "q", "angle": 45},
         "faces": {"up": {"texture": "#a", "uv": [0, 0, "x", 16], "rotation": 45, "cullface": "sideways"},
                   "inside": {"texture": "#a"}, "down": "nope"}},
        "not an element",
    ]})
    part = BlockModels(root).parts("weird")[0]
    assert part.x == 0 and len(part.elements) == 1
    face = part.elements[0].faces[0]
    assert (face.texture, face.uv, face.rotation, face.cullface) == ("", None, 0, None)
    assert part.elements[0].rotation is None
    assert len(part.elements[0].faces) == 1


def test_deeply_nested_json_is_skipped_not_fatal(tmp_path):
    nested = "[" * 100_000 + "]" * 100_000
    jar = build_jar(tmp_path / "client.jar", {JAR_MODELS + "deep.json": nested,
                                              JAR_STATES + "stone.json": "{}"})
    assert extract_models(jar, tmp_path / "cache") == (1, 0)
    (tmp_path / "cache" / "blockstates" / "deep.json").write_text(nested, encoding="utf-8")
    assert BlockModels(tmp_path / "cache").parts("deep") is None


def test_game_defaults_differ_from_the_first_listed_value(tmp_path):
    root = tmp_path / "cache"
    write_json(root / "models" / "block" / "m.json", {"elements": []})
    write_json(root / "blockstates" / "hopper.json", {"variants": {
        "facing=north": {"model": "minecraft:block/m", "y": 0},
        "facing=down": {"model": "minecraft:block/m", "y": 90}}})
    write_json(root / "blockstates" / "stone_button.json", {"variants": {
        "face=ceiling,facing=north,powered=false": {"model": "minecraft:block/m", "x": 180},
        "face=floor,facing=north,powered=false": {"model": "minecraft:block/m"},
        "face=wall,facing=north,powered=false": {"model": "minecraft:block/m", "x": 90}}})
    write_json(root / "blockstates" / "redstone_wire.json", {"multipart": [
        {"apply": {"model": "minecraft:block/m"}, "when": {"OR": [
            {"east": "none", "north": "none", "south": "none", "west": "none"},
            {"north": "side|up"}]}}]})
    models = BlockModels(root)
    assert models.parts("hopper")[0].y == 90
    assert models.parts("hopper[facing=north]")[0].y == 0
    assert models.parts("stone_button")[0].x == 90
    assert len(models.parts("redstone_wire")) == 1


REAL_ASSETS = Path(__file__).resolve().parent.parent / ".cache"


@pytest.mark.skipif(not (REAL_ASSETS / "blockstates" / "oak_stairs.json").exists(),
                    reason="run 'mcbuild textures' to cache the game's models")
def test_the_games_own_models_resolve_and_render():
    models = BlockModels(REAL_ASSETS)
    for block in ("oak_stairs[facing=north,shape=outer_left]", "oak_fence[north=true]",
                  "cobblestone_wall[north=low]", "glass_pane[east=true]", "lantern", "poppy",
                  "spruce_door[facing=south,half=upper]", "oak_log[axis=x]", "grass_block"):
        assert bake_parts(models.parts(block)).quads, block
    scene = {(0, 0, 0): "minecraft:oak_stairs[facing=east]", (0, 0, 1): "minecraft:oak_stairs[facing=south]",
             (1, 0, 1): "minecraft:lantern"}
    render_scene(scene, Camera(45, 30, scale=24), TextureSet(REAL_ASSETS / "textures"), models)
