import json

import pytest
from PIL import Image, ImageDraw

from mcbuild.blueprint import build_grid
from mcbuild.cli import main
from mcbuild.compare import comparison_sheet, fit_camera, overlap_image, report_lines, score_camera
from mcbuild.render3d import Camera, fit_view, render_scene
from mcbuild.silhouette import (
    NORM_HEIGHT, normalise, overlap, parse_colour, reference_mask, render_mask, solid_cells, tops, widths,
)

SKY = (60, 120, 140)
STONE = (90, 90, 90)


def cells_of(parts):
    return solid_cells(dict(build_grid(parts)))


def box(lo, hi, block="stone"):
    return {"type": "box", "from": lo, "to": hi, "block": block}


# An L-shaped house with a tower at one end and a low wing: looks different from every side.
HOUSE = [box([0, 0, 0], [9, 3, 3]), box([0, 4, 0], [2, 11, 2]), box([7, 0, 4], [9, 1, 8])]


def picture_of(cells, camera, size=(320, 300)):
    """A fake screenshot: the build's outline in grey on a sky-coloured backdrop."""
    mask, _ = render_mask(cells, camera, size=200)
    image = Image.new("RGB", size, SKY)
    image.paste(STONE, ((size[0] - mask.width) // 2, (size[1] - mask.height) // 2), mask)
    return image


def test_colours_parse_and_bad_ones_are_refused():
    assert parse_colour("#7fb2d9") == (127, 178, 217) and parse_colour("00ff10") == (0, 255, 16)
    with pytest.raises(ValueError):
        parse_colour("#12345")


def test_cut_out_keeps_the_build_fills_holes_and_drops_specks_and_logos():
    image = Image.new("RGB", (120, 100))
    draw = ImageDraw.Draw(image)
    for y in range(100):  # a sky gradient, lighter toward the bottom
        draw.line([(0, y), (119, y)], fill=(40 + y // 5, 90 + y // 4, 110 + y // 4))
    draw.rectangle([40, 30, 80, 90], fill=STONE)
    draw.rectangle([55, 50, 65, 60], fill=(50, 100, 120))  # sky seen through a window
    draw.point((10, 60), fill=STONE)                         # a speck
    draw.rectangle([0, 0, 14, 14], fill=(150, 40, 140))       # a logo in the corner
    mask = reference_mask(image, ignore=[(0, 0, 0.15, 0.15)])
    assert mask.getbbox() == (40, 30, 81, 91)
    assert mask.getpixel((60, 55)) == 255, "an enclosed opening counts as part of the outline"
    assert mask.getpixel((10, 60)) == 0 and mask.getpixel((5, 5)) == 0


def test_backdrop_colour_can_be_given_when_the_build_reaches_the_edges():
    image = Image.new("RGB", (100, 100), SKY)
    ImageDraw.Draw(image).rectangle([0, 50, 99, 99], fill=STONE)  # ground across the whole bottom
    ImageDraw.Draw(image).rectangle([0, 20, 99, 49], fill=STONE)
    with pytest.raises(ValueError, match="no build"):
        reference_mask(image)
    assert reference_mask(image, background=[SKY]).getbbox() == (0, 20, 100, 100)
    with pytest.raises(ValueError, match="fractions"):
        reference_mask(image, ignore=[(0.5, 0, 0.2, 1)])


def test_outlines_follow_the_camera_and_hidden_blocks_change_nothing():
    tower = cells_of([box([0, 0, 0], [2, 9, 2])])
    mask, block_pixels = render_mask(tower, Camera(45, 20))
    left, top, right, bottom = mask.getbbox()
    assert bottom - top > 2 * (right - left) and block_pixels > 0
    hollow = cells_of([{"type": "walls", "from": [0, 0, 0], "to": [2, 9, 2], "block": "stone"}])
    assert overlap(normalise(mask), normalise(render_mask(hollow, Camera(45, 20))[0])) > 0.99
    assert widths(normalise(mask), 4)[0] == pytest.approx(widths(normalise(mask), 4)[3], abs=0.05)
    mine, theirs = tops(normalise(mask), normalise(mask), 4)
    assert mine == theirs and all(t > 0.9 for t in mine)


def test_top_edges_are_compared_only_where_both_outlines_are():
    tower = normalise(*render_mask(cells_of([box([0, 0, 0], [2, 9, 2])]), Camera(0, 10)))
    gabled = normalise(*render_mask(cells_of([box([0, 0, 0], [8, 5, 2]), box([3, 6, 0], [5, 9, 2])]),
                                    Camera(0, 10)))
    picture, ours = tops(gabled, tower, 3)
    assert min(picture) > 0.9 and min(ours) > 0.9, "the tower lines up with the gable's peak"
    hut = normalise(*render_mask(cells_of([box([0, 0, 0], [8, 5, 2])]), Camera(0, 10)))
    picture, ours = tops(gabled, hut, 4)
    # Scaled to the same height, the flat hut's top meets the gable's peak, so the gable's
    # lower shoulders at either side are where the top edges part.
    assert picture[0] < ours[0] - 0.3 and picture[3] < ours[3] - 0.3, (picture, ours)


def test_fit_finds_the_camera_a_picture_was_taken_from():
    cells = cells_of(HOUSE)
    reference = normalise(reference_mask(picture_of(cells, Camera(120, 30))))
    fit = fit_camera(cells, reference, perspective=False)
    assert fit.score > 0.95, fit
    assert min(abs(fit.camera.yaw - 120), 360 - abs(fit.camera.yaw - 120)) <= 6
    assert abs(fit.camera.pitch - 30) <= 6
    wrong = score_camera(cells, reference, Camera(300, 30))
    assert wrong.score < fit.score - 0.05


def test_fit_tries_perspective_and_keeps_it_only_when_it_helps():
    cells = cells_of(HOUSE)
    reference = normalise(reference_mask(picture_of(cells, Camera(200, 25, distance=12))))
    flat = fit_camera(cells, reference, yaw=200, pitch=25, perspective=False)
    deep = fit_camera(cells, reference, yaw=200, pitch=25)
    assert deep.score >= flat.score and deep.camera.distance is not None


def test_report_points_at_the_height_where_the_widths_differ():
    plain = cells_of([box([0, 0, 0], [4, 19, 4])])
    ledged = cells_of([box([0, 0, 0], [4, 19, 4]), box([-3, 10, -3], [7, 10, 7])])
    picture = normalise(*render_mask(ledged, Camera(0, 10)))
    ours = normalise(*render_mask(plain, Camera(0, 10)))
    lines = report_lines(picture, ours)
    marked = [line for line in lines if line.endswith("<<") and "%" in line]
    assert marked and all("-" in line.split()[3] for line in marked[:1]), marked
    assert any(line.strip().startswith(("45-50%", "50-55%", "55-60%")) for line in marked), marked
    assert "narrower" in lines[0]
    assert "largest differences: width at" in lines[-1]
    same = report_lines(ours, ours)
    assert same[-1].endswith("none above the marking threshold")


def test_overlap_picture_and_sheet():
    plain = normalise(*render_mask(cells_of([box([0, 0, 0], [4, 9, 4])]), Camera(0, 10)))
    wide = normalise(*render_mask(cells_of([box([0, 0, 0], [8, 9, 4])]), Camera(0, 10)))
    image = overlap_image(wide, plain)
    assert image.height == NORM_HEIGHT
    assert image.getpixel((2, NORM_HEIGHT // 2)) == (225, 60, 50), "only in the picture shows red"
    assert image.getpixel((image.width // 2, NORM_HEIGHT // 2)) == (70, 70, 70)
    sheet = comparison_sheet(Image.new("RGB", (80, 120), SKY), Image.new("L", (40, 60), 255),
                             Image.new("RGB", (50, 50)), wide, plain)
    assert sheet.height == 724 and sheet.width > 700


def test_perspective_makes_near_things_bigger_and_needs_room():
    near = fit_view(Camera(0, 10, distance=30), (10, 10, 10))
    far_corner = near.screen((10.0, 0.0, 0.0))[0] - near.screen((0.0, 0.0, 0.0))[0]
    near_corner = near.screen((10.0, 0.0, 10.0))[0] - near.screen((0.0, 0.0, 10.0))[0]
    assert near_corner > far_corner > 0
    with pytest.raises(ValueError, match="distance must be more than"):
        fit_view(Camera(0, 10, distance=5), (10, 10, 10))
    image = render_scene({(0, 0, 0): "minecraft:stone", (0, 1, 0): "minecraft:oak_stairs[facing=east]"},
                         Camera(30, 30, distance=6))
    assert 50 < image.width < 2000 and image.getbbox() is not None


def test_compare_command_writes_the_sheet_and_reports(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    blueprint = tmp_path / "house.json"
    blueprint.write_text(json.dumps({"name": "house", "parts": HOUSE}), encoding="utf-8")
    picture = tmp_path / "ref.png"
    picture_of(cells_of(HOUSE), Camera(120, 30)).save(picture)
    out = tmp_path / "sheet.png"
    assert main(["compare", str(blueprint), str(picture), "--flat", "--yaw", "110", "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "outline overlap" in text and "--yaw" in text and out.exists()
    assert main(["compare", str(blueprint), str(picture), "--no-fit", "--yaw", "120", "--pitch", "30",
                 "--background", "#3c788c"]) == 0
    assert (tmp_path / "previews" / "house-compare.png").exists()
    assert "(1 views drawn)" in capsys.readouterr().out
    assert main(["compare", str(blueprint), str(picture), "--background", "nope"]) == 1
    assert main(["render", str(blueprint), "--distance", "40", "--out", str(tmp_path / "r.png")]) == 0


def test_wide_pictures_are_reduced_to_a_pixel_budget():
    from mcbuild.silhouette import MAX_WORK_PIXELS
    image = Image.new("RGB", (8000, 300), SKY)
    ImageDraw.Draw(image).rectangle([3000, 100, 5000, 250], fill=STONE)
    mask = reference_mask(image)
    assert mask.width * mask.height <= MAX_WORK_PIXELS * 1.01 and mask.getbbox() is not None


def test_transparent_backdrops_and_ignore_areas_inside_the_build():
    image = Image.new("RGBA", (100, 100), (0, 0, 0, 0))  # see-through black, as cut-outs often are
    ImageDraw.Draw(image).rectangle([30, 20, 70, 90], fill=(*STONE, 255))
    mask = reference_mask(image)
    assert mask.getbbox() == (30, 20, 71, 91)
    opaque = Image.new("RGB", (100, 100), SKY)
    ImageDraw.Draw(opaque).rectangle([30, 20, 70, 90], fill=STONE)
    inside = reference_mask(opaque, ignore=[(0.4, 0.4, 0.6, 0.6)])
    assert inside.getpixel((50, 50)) == 255, "an ignore area wholly inside the build leaves no hole"


def test_suspicious_cut_outs_are_reported():
    from mcbuild.silhouette import cut_out_warnings
    clean = Image.new("L", (100, 100), 0)
    ImageDraw.Draw(clean).rectangle([30, 20, 70, 90], fill=255)
    assert cut_out_warnings(clean) == []
    tiny = Image.new("L", (100, 100), 0)
    tiny.putpixel((50, 50), 255)
    assert "only" in cut_out_warnings(tiny)[0]
    everything = Image.new("L", (100, 100), 255)
    warnings = cut_out_warnings(everything)
    assert any("covers 100%" in w for w in warnings) and any("4 sides" in w for w in warnings)
    assert cut_out_warnings(Image.new("L", (10, 10), 0)) == ["the cut-out is empty"]


def test_top_edges_stay_inside_a_shared_span_narrower_than_the_columns():
    from mcbuild.silhouette import Outline
    thin = Image.new("L", (3, NORM_HEIGHT), 255)
    wide = Image.new("L", (40, NORM_HEIGHT), 255)
    picture, ours = tops(Outline(thin, 1.0), Outline(wide, 1.0), 16)
    assert picture == ours and min(picture) == 1.0


def test_heights_in_blocks_allow_for_the_camera_looking_down():
    flat = normalise(*render_mask(cells_of([box([0, 0, 0], [8, 5, 2])]), Camera(0, 10)))
    gabled = normalise(*render_mask(cells_of([box([0, 0, 0], [8, 5, 2]), box([3, 6, 0], [5, 9, 2])]),
                                    Camera(0, 10)))

    def first_top_blocks(pitch):
        tables = report_lines(gabled, flat, pitch)
        start = next(i for i, line in enumerate(tables) if line.startswith("height of the top edge"))
        return float(tables[start + 3].split("~")[1].split()[0])

    assert first_top_blocks(0) >= 2  # counts are printed whole, so allow one block of rounding
    assert first_top_blocks(60) == pytest.approx(2 * first_top_blocks(0), abs=1)


def test_compare_command_refuses_bad_input_and_turns_rotated_photos_upright(tmp_path, monkeypatch, capsys):
    from mcbuild.cli import _open_picture
    monkeypatch.chdir(tmp_path)
    blueprint = tmp_path / "house.json"
    blueprint.write_text(json.dumps({"name": "house", "parts": HOUSE}), encoding="utf-8")
    assert main(["compare", str(blueprint), str(tmp_path / "missing.png")]) == 1
    picture = tmp_path / "ref.png"
    picture_of(cells_of(HOUSE), Camera(120, 30)).save(picture)
    assert main(["compare", str(blueprint), str(picture), "--ignore", "0.5", "0", "0.2", "1"]) == 1
    assert main(["compare", str(blueprint), str(picture), "--no-fit", "--distance", "2"]) == 1
    assert "distance must be more than" in capsys.readouterr().err
    tiny = Image.new("RGB", (400, 400), SKY)
    ImageDraw.Draw(tiny).rectangle([195, 195, 200, 205], fill=STONE)
    tiny.save(tmp_path / "tiny.png")
    assert main(["compare", str(blueprint), str(tmp_path / "tiny.png"), "--no-fit"]) == 0
    assert "warning: the cut-out covers only" in capsys.readouterr().out
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways: turn 90 degrees to show
    Image.new("RGB", (300, 100), SKY).save(tmp_path / "turned.jpg", exif=exif)
    assert _open_picture(tmp_path / "turned.jpg").size == (100, 300)


def test_band_levels_name_the_blueprint_heights_in_each_band():
    from mcbuild.silhouette import band_levels
    tower = cells_of([box([0, 0, 0], [3, 19, 3])])
    levels = band_levels(tower, Camera(0, 10), 10)
    assert levels[0][0] == 0 and levels[-1][1] == 19
    lows = [level[0] for level in levels if level]
    assert lows == sorted(lows) and len(lows) >= 8
    lines = report_lines(normalise(*render_mask(tower, Camera(0, 10))),
                         normalise(*render_mask(tower, Camera(0, 10))), 10, levels)
    assert any(" y0-" in line for line in lines)
