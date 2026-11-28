import zipfile

import pytest
from PIL import Image

from mcbuild.cli import main
from mcbuild.render3d import BACKGROUND, Camera, render_scene, side_by_side, zoom_tiles
from mcbuild.shapes import FULL, block_boxes, connecting_kind, is_cross_plant, occludes
from mcbuild.textures import JAR_PREFIX, TextureError, TextureSet, extract_textures, find_client_jar

SCENE = {
    **{(x, 0, z): "minecraft:stone" for x in range(4) for z in range(4)},
    (0, 1, 0): "minecraft:oak_stairs[facing=east]",
    (1, 1, 0): "minecraft:stone_slab[type=top]",
    (2, 1, 0): "minecraft:oak_fence",
    (3, 1, 0): "minecraft:oak_fence",
    (0, 1, 2): "minecraft:glass",
    (1, 1, 2): "minecraft:poppy",
    (2, 1, 2): "minecraft:oak_door[facing=north,half=lower]",
    (3, 1, 3): "minecraft:lantern",
    (9, 0, 9): "minecraft:air",
}
RED, BLUE = (200, 30, 30, 255), (30, 30, 200, 255)


def png_bytes(colour, size=(16, 16)):
    import io
    buffer = io.BytesIO()
    Image.new("RGBA", size, colour).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def texture_dir(tmp_path):
    folder = tmp_path / "textures"
    folder.mkdir()
    (folder / "stone.png").write_bytes(png_bytes(RED))
    (folder / "oak_planks.png").write_bytes(png_bytes(BLUE))
    (folder / "oak_log_top.png").write_bytes(png_bytes(BLUE))
    (folder / "oak_log.png").write_bytes(png_bytes(RED))
    (folder / "lava_still.png").write_bytes(png_bytes(RED, (16, 64)))
    (folder / "oak_door_bottom.png").write_bytes(png_bytes(BLUE))
    return folder


def colours(image):
    return {colour for _, colour in image.getcolors(maxcolors=1_000_000)}


def test_stairs_slabs_and_doors_have_partial_shapes():
    assert block_boxes("stone") == (FULL,)
    assert block_boxes("stone_slab")[0][4] == 0.5
    assert block_boxes("stone_slab[type=top]")[0][1] == 0.5
    assert block_boxes("stone_slab[type=double]") == (FULL,)
    base, riser = block_boxes("oak_stairs[facing=east]")
    assert base == (0.0, 0.0, 0.0, 1.0, 0.5, 1.0) and riser == (0.5, 0.5, 0.0, 1.0, 1.0, 1.0)
    assert block_boxes("oak_stairs[facing=west,half=top]")[1] == (0.0, 0.0, 0.0, 0.5, 0.5, 1.0)
    assert block_boxes("oak_door[facing=south]")[0][5] < 0.25
    assert block_boxes("oak_trapdoor[half=top]")[0][1] > 0.75
    assert block_boxes("white_carpet")[0][4] < 0.1 and block_boxes("snow")[0][4] < 0.2
    assert block_boxes("lantern")[0][4] < 1.0
    assert block_boxes("sea_lantern") == (FULL,)
    assert block_boxes("potted_poppy")[0][4] < 0.5
    assert block_boxes("chain")[0][3] - block_boxes("chain")[0][0] < 0.2


def test_fences_grow_an_arm_toward_each_connected_side():
    assert connecting_kind("oak_fence") == "fence" and connecting_kind("oak_fence_gate") is None
    assert connecting_kind("glass_pane") == "pane" and connecting_kind("stone") is None
    assert len(block_boxes("oak_fence")) == 1
    joined = block_boxes("cobblestone_wall", {"east": True, "south": True, "north": False})
    assert len(joined) == 3


def test_only_full_opaque_cubes_hide_their_neighbours():
    assert occludes("stone") and occludes("oak_planks")
    assert not any(occludes(b) for b in ("glass", "oak_leaves", "stone_slab", "oak_stairs", "oak_fence", "poppy"))
    assert is_cross_plant("crimson_roots") and is_cross_plant("red_mushroom")
    assert not is_cross_plant("crimson_nylium") and not is_cross_plant("red_mushroom_block")


def test_scene_renders_from_every_side_and_differs_between_angles():
    views = [render_scene(SCENE, Camera(yaw, 30)) for yaw in (45, 135, 225, 315, 0, 90)]
    assert all(len(colours(view)) > 5 for view in views)
    assert views[0].tobytes() != views[2].tobytes()


def test_camera_pitch_changes_the_image_height_and_is_bounded():
    low = render_scene(SCENE, Camera(45, 15, scale=16))
    high = render_scene(SCENE, Camera(45, 70, scale=16))
    assert low.height != high.height
    with pytest.raises(ValueError, match="pitch"):
        render_scene(SCENE, Camera(45, 90))
    with pytest.raises(ValueError, match="pitch"):
        render_scene(SCENE, Camera(45, -90))
    assert render_scene(SCENE, Camera(45, 0)).height > 0, "a level view is allowed"
    with pytest.raises(ValueError, match="nothing to render"):
        render_scene({(0, 0, 0): "minecraft:air"})


def test_auto_scale_keeps_large_builds_a_sensible_size():
    big = {(x, 0, z): "minecraft:stone" for x in range(120) for z in range(120)}
    image = render_scene(big)
    assert 600 < image.width < 1400


def test_a_solid_cube_leaves_no_background_gaps_between_faces(texture_dir):
    cube = {(x, y, z): "minecraft:stone" for x in range(3) for y in range(3) for z in range(3)}
    image = render_scene(cube, Camera(45, 30, scale=20), TextureSet(texture_dir))
    centre = image.crop((image.width // 2 - 12, image.height // 2 - 12, image.width // 2 + 12, image.height // 2 + 12))
    assert BACKGROUND not in colours(centre)


def test_textures_are_used_per_face_with_shading(texture_dir):
    textures = TextureSet(texture_dir)
    assert textures.available
    assert textures.face("stone_stairs[facing=east]", "side")[0] == "stone"
    assert textures.face("oak_slab", "top")[0] == "oak_planks"
    assert textures.face("oak_fence", "side")[0] == "oak_planks"
    assert textures.face("oak_log", "top")[0] == "oak_log_top"
    assert textures.face("oak_wood", "side")[0] == "oak_log"
    assert textures.face("oak_door[half=lower]", "side")[0] == "oak_door_bottom"
    assert textures.face("lava", "top")[1].size == (16, 16)
    image = render_scene({(0, 0, 0): "minecraft:stone"}, Camera(45, 30, scale=24), textures)
    reds = {colour[0] for colour in colours(image) if colour != BACKGROUND and colour[2] < 60}
    assert len(reds) >= 3, "top and the two side faces should be shaded differently"


@pytest.mark.parametrize("yaw", [0, 90, 180, 270])
def test_side_textures_are_never_mirrored(tmp_path, yaw):
    half = Image.new("RGBA", (16, 16), RED)
    half.paste(BLUE, (8, 0, 16, 16))
    half.save(tmp_path / "stone.png")
    image = render_scene({(0, 0, 0): "minecraft:stone"}, Camera(yaw, 10, scale=40), TextureSet(tmp_path))
    row = [image.getpixel((x, image.height // 2 + 8)) for x in range(image.width)]
    painted = [pixel for pixel in row if pixel != BACKGROUND]
    assert painted[2][0] > painted[2][2], "left edge of the face should show the texture's red left half"
    assert painted[-3][2] > painted[-3][0], "right edge should show the blue right half"


def test_scale_and_oversized_inputs_are_refused_cleanly(tmp_path, monkeypatch, capsys):
    with pytest.raises(ValueError, match="scale must be between"):
        render_scene(SCENE, Camera(45, 30, scale=100000))
    Image.new("RGBA", (5000, 16), RED).save(tmp_path / "stone.png")
    with pytest.raises(TextureError, match="larger than expected"):
        TextureSet(tmp_path).face("stone", "side")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    Image.new("RGB", (200, 200)).save(tmp_path / "big.png")
    assert main(["zoom", "big.png"]) == 1
    assert "error:" in capsys.readouterr().err


def test_missing_textures_and_modded_blocks_fall_back_to_flat_colour(texture_dir, tmp_path):
    textures = TextureSet(texture_dir)
    assert textures.face("create:andesite_casing", "side")[0].startswith("flat:")
    assert textures.face("diamond_block", "top")[0].startswith("flat:")
    assert textures.face("glass", "side")[1].getpixel((0, 0))[3] < 255
    assert not TextureSet(tmp_path / "absent").available
    assert not TextureSet(None).available


def build_jar(path, entries):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


def test_extract_takes_only_flat_png_block_textures(tmp_path):
    jar = build_jar(tmp_path / "client.jar", {
        JAR_PREFIX + "stone.png": png_bytes(RED),
        JAR_PREFIX + "dirt.png": png_bytes(BLUE),
        JAR_PREFIX + "../../../evil.png": png_bytes(RED),
        JAR_PREFIX + "sub/nested.png": png_bytes(RED),
        JAR_PREFIX + "notes.png": b"not a png at all",
        JAR_PREFIX + "script.py": b"print('x')",
        "assets/minecraft/textures/item/stick.png": png_bytes(RED),
    })
    dest = tmp_path / "out"
    assert extract_textures(jar, dest) == 2
    assert sorted(p.name for p in dest.iterdir()) == ["dirt.png", "stone.png"]
    assert not (tmp_path / "evil.png").exists()


def test_extract_reports_bad_or_empty_archives(tmp_path):
    with pytest.raises(TextureError, match="cannot open"):
        extract_textures(tmp_path / "missing.jar", tmp_path / "out")
    not_zip = tmp_path / "broken.jar"
    not_zip.write_bytes(b"nope")
    with pytest.raises(TextureError, match="cannot open"):
        extract_textures(not_zip, tmp_path / "out")
    with pytest.raises(TextureError, match="no block textures"):
        extract_textures(build_jar(tmp_path / "empty.jar", {"readme.txt": b"hi"}), tmp_path / "out")


def test_find_client_jar_prefers_the_newest_version(tmp_path):
    for version in ("1.20.4", "1.21.1", "1.9"):
        (tmp_path / version).mkdir()
        (tmp_path / version / f"{version}.jar").write_bytes(b"")
    (tmp_path / "1.21.1-OptiFine").mkdir()
    (tmp_path / "1.21.1-OptiFine" / "1.21.1-OptiFine.jar").write_bytes(b"")
    assert find_client_jar([tmp_path / "nowhere", tmp_path]).stem == "1.21.1"
    with pytest.raises(TextureError, match="no Minecraft client jar"):
        find_client_jar([tmp_path / "nowhere"])


def test_side_by_side_and_zoom_tiles():
    reference, render = Image.new("RGB", (200, 400), "navy"), Image.new("RGBA", (300, 300), "white")
    sheet = side_by_side(reference, render, height=200)
    assert sheet.size == (100 + 200, 200)
    tiles = zoom_tiles(Image.new("RGB", (100, 60)), rows=2, cols=3, factor=2.0, overlap=0.0)
    assert [label for label, _ in tiles] == ["r1c1", "r1c2", "r1c3", "r2c1", "r2c2", "r2c3"]
    assert tiles[0][1].size == (66, 60)
    with pytest.raises(ValueError):
        zoom_tiles(Image.new("RGB", (10, 10)), rows=0, cols=1)


def test_render_textures_and_zoom_commands(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "hut.json").write_text(
        '{"parts": [{"type": "box", "from": [0,0,0], "to": [2,2,2], "block": "stone"}]}', encoding="utf-8")
    Image.new("RGB", (120, 160), "teal").save(tmp_path / "ref.png")

    assert main(["render", "hut.json", "--yaw", "135", "--pitch", "20", "--compare", "ref.png"]) == 0
    assert "flat colours" in capsys.readouterr().out
    assert (tmp_path / "previews" / "hut-render.png").stat().st_size > 0

    jar = build_jar(tmp_path / "client.jar", {JAR_PREFIX + "stone.png": png_bytes(RED)})
    assert main(["textures", "--jar", str(jar)]) == 0
    assert (tmp_path / ".cache" / "textures" / "stone.png").exists()
    assert main(["render", "hut.json", "--out", "shots/a.png"]) == 0
    assert "flat colours" not in capsys.readouterr().out

    assert main(["zoom", "ref.png", "--rows", "1", "--cols", "2"]) == 0
    assert len(list((tmp_path / "previews" / "zoom").glob("ref-*.png"))) == 2
    assert main(["textures", "--jar", "missing.jar"]) == 1
