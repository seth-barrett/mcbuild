from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageDraw

from mcbuild.assets import BlockModels
from mcbuild.cli import main
from mcbuild.palette import (
    SHADES, build_library, grey_cast, lab_of, look_of, make_swatch, match_look, match_picture,
    palette_sheet, repaint, summary_lines, _linear_pixels,
)
from mcbuild.textures import TextureSet

REAL_ASSETS = Path(__file__).resolve().parent.parent / ".cache"
HAS_ASSETS = (REAL_ASSETS / "blockstates" / "stone.json").exists() and (REAL_ASSETS / "textures").is_dir()


def speckled(base, fleck=None, size=16):
    """A texture: a base colour with a lighter checker grain, and optional flecks of another colour."""
    image = Image.new("RGB", (size, size), base)
    draw = ImageDraw.Draw(image)
    lighter = tuple(min(255, c + 25) for c in base)
    for y in range(size):
        for x in range(size):
            if (x * 7 + y * 3) % 5 == 0:
                draw.point((x, y), fill=lighter)
            if fleck and (x * 5 + y * 11) % 9 == 0:
                draw.point((x, y), fill=fleck)
    return image


STONE = speckled((110, 110, 112))
GILDED = speckled((100, 98, 96), fleck=(230, 180, 40))
TEAL = speckled((60, 130, 125))
BRICK = speckled((140, 50, 40))
LIBRARY = [make_swatch(f"minecraft:{name}", "side", name, image)
           for name, image in (("stone", STONE), ("gilded", GILDED), ("teal", TEAL), ("brick", BRICK))]


def test_lab_of_black_white_and_grey():
    assert lab_of((0, 0, 0))[0] == pytest.approx(0, abs=0.1)
    white = lab_of((1, 1, 1))
    assert white[0] == pytest.approx(100, abs=0.1) and abs(white[1]) < 0.5 and abs(white[2]) < 0.5
    grey = lab_of((0.2, 0.2, 0.2))
    assert 40 < grey[0] < 60 and abs(grey[1]) < 0.5


def test_tones_tell_flecked_stone_from_plain_stone_of_similar_colour():
    plain, flecked = look_of(_linear_pixels(STONE)), look_of(_linear_pixels(GILDED))
    assert abs(plain.lab[0] - flecked.lab[0]) < 10
    assert flecked.tones[-1][2] > plain.tones[-1][2] + 10, "the lightest third of the flecked one is yellow"


def test_a_darker_patch_still_matches_its_block_at_a_lower_shade():
    dark = ImageChops.multiply(BRICK, Image.new("RGB", BRICK.size, (150, 150, 150)))  # a 0.6-shaded side face
    swatch, shade, distance, runner_up = match_look(look_of(_linear_pixels(dark)), LIBRARY)
    assert swatch.name == "brick" and 0.55 <= shade <= 0.65 and distance < 10 and runner_up
    swatch, *_ = match_look(look_of(_linear_pixels(GILDED)), LIBRARY)
    assert swatch.name == "gilded"


def tiled(left_texture, right_texture, cast=(255, 255, 255)):
    picture = Image.new("RGB", (160, 160), (200, 220, 240))
    for y in range(20, 140, 16):
        for x in range(20, 140, 16):
            picture.paste(left_texture if x < 80 else right_texture, (x, y))
    picture = ImageChops.multiply(picture, Image.new("RGB", picture.size, cast))
    mask = Image.new("L", picture.size, 0)
    ImageDraw.Draw(mask).rectangle([20, 20, 147, 147], fill=255)
    return picture, mask


def test_picture_patches_are_matched_and_summarised_by_share_and_height():
    picture, mask = tiled(STONE, BRICK)
    matches, gains = match_picture(picture, mask, LIBRARY, size=16)
    counts = {name: sum(1 for m in matches if m.swatch.name == name) for name in ("stone", "brick")}
    assert counts["stone"] == counts["brick"] == 32 and len(matches) == 64
    assert all(abs(g - 1) < 0.1 for g in gains)
    lines = summary_lines(matches)
    assert "50.0%" in lines[1] and any(line.strip().startswith("top") for line in lines)
    painted = repaint(picture, matches, TextureSet(None))
    assert painted.size == picture.size
    sheet = palette_sheet(picture, painted, matches, TextureSet(None))
    assert sheet.height == 700 and sheet.width > 1400


def test_a_coloured_light_is_taken_out_before_matching():
    picture, mask = tiled(STONE, STONE, cast=(200, 245, 255))  # teal-ish light over grey stone
    looks = [look_of(_linear_pixels(picture.crop((x, y, x + 16, y + 16)))) for x in (20, 100) for y in (20, 100)]
    gains = grey_cast(looks * 3)
    assert gains[0] < 0.95 < gains[2]
    matches, gains = match_picture(picture, mask, LIBRARY, size=16)
    assert all(m.swatch.name == "stone" for m in matches)


def test_bad_inputs_are_refused():
    picture, mask = tiled(STONE, BRICK)
    with pytest.raises(ValueError, match="no block textures"):
        match_picture(picture, mask, [])
    with pytest.raises(ValueError, match="empty"):
        match_picture(picture, Image.new("L", picture.size, 0), LIBRARY)
    with pytest.raises(ValueError, match="at least 2"):
        match_picture(picture, mask, LIBRARY, size=1)
    assert len(SHADES) == 15 and 1.0 in SHADES and min(SHADES) <= 0.6


def test_palette_command_needs_the_texture_cache(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    picture, _ = tiled(STONE, BRICK)
    picture.save(tmp_path / "ref.png")
    assert main(["palette", str(tmp_path / "ref.png")]) == 1
    assert "mcbuild textures" in capsys.readouterr().err


@pytest.mark.skipif(not HAS_ASSETS, reason="needs the block textures copied by 'mcbuild textures'")
def test_library_and_command_with_the_game_textures(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(REAL_ASSETS.parent)
    library = build_library(BlockModels(), TextureSet())
    names = {swatch.name for swatch in library}
    assert {"stone", "deepslate_tiles", "oak_planks", "crimson_nylium"} <= names
    assert not any("_ore" in name or "command_block" in name for name in names)
    textures = TextureSet()
    stone = textures.get("stone", "minecraft:stone")[1].convert("RGB")
    swatch, *_ = match_look(look_of(_linear_pixels(stone)), library)
    assert swatch.name in ("stone", "andesite", "infested_stone"), swatch.name
    picture, _ = tiled(stone, textures.get("bricks", "minecraft:bricks")[1].convert("RGB"))
    picture.save(tmp_path / "ref.png")
    out = tmp_path / "sheet.png"
    assert main(["palette", str(tmp_path / "ref.png"), "--patch", "16", "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "colour cast" in text and "bricks" in text and out.exists()


def test_edge_patches_count_by_area_and_soft_masks_work():
    picture = Image.new("RGB", (40, 16), (0, 0, 0))
    picture.paste(STONE, (0, 0))
    picture.paste(STONE, (16, 0))
    picture.paste(BRICK.crop((0, 0, 8, 16)), (32, 0))  # an 8-pixel strip at the edge
    soft = Image.new("L", picture.size, 200)
    matches, _ = match_picture(picture, soft, LIBRARY, size=16)
    assert [m.area for m in matches] == [256, 256, 128]
    shares = dict(line.split()[1::-1] for line in summary_lines(matches)[1:3])
    assert shares["stone"] == "80.0%" and shares["brick"] == "20.0%"


def test_tiny_or_zero_patches_are_refused_before_they_take_minutes():
    picture, mask = tiled(STONE, BRICK)
    big = picture.resize((1600, 1600))
    with pytest.raises(ValueError, match="would make about"):
        match_picture(big, mask, LIBRARY, size=2)
    with pytest.raises(ValueError, match="at least 2"):
        match_picture(picture, mask, LIBRARY, size=0)


def test_repaint_shades_textures_like_the_match_did(tmp_path):
    STONE.save(tmp_path / "stone.png")
    textures = TextureSet(tmp_path)
    swatch = make_swatch("minecraft:stone", "side", "stone", STONE)
    from mcbuild.palette import Match
    dark = Match((0, 0, 16, 16), swatch, 0.5, 1.0, "")
    light = Match((16, 0, 32, 16), swatch, 1.2, 1.0, "")
    painted = repaint(Image.new("RGB", (32, 16)), [dark, light], textures)
    base = STONE.getpixel((1, 1))[0]
    assert painted.getpixel((1, 1))[0] == round(base * 0.5)
    assert painted.getpixel((17, 1))[0] == min(255, round(base * 1.2))
    lines = summary_lines([dark])
    assert "or:" not in lines[1] and "shortest name" in lines[-1]


def test_colour_cast_needs_enough_samples_in_every_channel():
    from mcbuild.palette import colour_cast
    look = look_of(_linear_pixels(STONE))
    neutral = LIBRARY[0]
    assert colour_cast([look] * 3, [(neutral, 1.0, 1.0, "")] * 3) == (1.0, 1.0, 1.0)
    assert grey_cast([look_of(_linear_pixels(BRICK))] * 10) == (1.0, 1.0, 1.0), "no greys, no correction"
    cast = colour_cast([look] * 6, [(neutral, 1.0, 1.0, "")] * 6)
    assert all(abs(g - 1) < 0.02 for g in cast)


def test_palette_command_reports_bad_patch_sizes(tmp_path, monkeypatch, capsys):
    if not HAS_ASSETS:
        pytest.skip("needs the block textures copied by 'mcbuild textures'")
    monkeypatch.chdir(REAL_ASSETS.parent)
    picture, _ = tiled(STONE, BRICK)
    picture.save(tmp_path / "ref.png")
    assert main(["palette", str(tmp_path / "ref.png"), "--patch", "0", "--out", str(tmp_path / "s.png")]) == 1
    assert "at least 2" in capsys.readouterr().err
