"""Working out a picture's camera from a few marked points: where in the picture known blocks appear."""

import json
import math

import pytest

from mcbuild.resect import Pose, _tidy, flatness, load_points, project, solve_pose

TRUE = Pose(eye=(30.0, 8.0, 55.0), yaw=160.0, pitch=-12.0, roll=2.0, focal=900.0)
SIZE = (1600, 900)
CORNERS = [(0.0, 0.0, 0.0), (25.0, 0.0, 0.0), (0.0, 0.0, 25.0), (25.0, 0.0, 25.0), (0.0, 30.0, 25.0),
           (25.0, 30.0, 25.0), (12.5, 60.0, 12.5), (25.0, 30.0, 0.0), (0.0, 45.0, 0.0)]


def marked(pose=TRUE, noise=0.0):
    points = []
    for index, point in enumerate(CORNERS):
        u, v = project(pose, point, SIZE)
        points.append((point, (u + noise * math.sin(index * 7), v + noise * math.cos(index * 3))))
    return points


def test_projection_puts_the_point_the_eye_looks_at_in_the_middle():
    t, p = math.radians(TRUE.yaw), math.radians(TRUE.pitch)
    ahead = (TRUE.eye[0] - math.sin(t) * math.cos(p) * 40, TRUE.eye[1] - math.sin(p) * 40,
             TRUE.eye[2] + math.cos(t) * math.cos(p) * 40)
    u, v = project(Pose(TRUE.eye, TRUE.yaw, TRUE.pitch, 0.0, TRUE.focal), ahead, SIZE)
    assert abs(u - 800) < 1e-6 and abs(v - 450) < 1e-6


def test_the_camera_is_recovered_from_marked_points():
    result = solve_pose(marked(), SIZE)
    assert result.error < 0.5, "the points are reproduced to within half a pixel"
    assert math.dist(result.pose.eye, TRUE.eye) < 0.5
    assert abs((result.pose.yaw - TRUE.yaw + 180) % 360 - 180) < 0.5 and abs(result.pose.pitch - TRUE.pitch) < 0.5
    assert abs(result.pose.focal - TRUE.focal) / TRUE.focal < 0.02
    assert abs(result.pose.fov(SIZE) - 2 * math.degrees(math.atan(450 / 900))) < 1.0


def test_roughly_marked_points_still_give_a_close_camera():
    result = solve_pose(marked(noise=3.0), SIZE)
    assert result.error < 5.0 and math.dist(result.pose.eye, TRUE.eye) < 3.0


def test_awkward_marks_give_a_fit_not_a_crash():
    # all marks on two upright lines (one plane) far apart in the picture: steps can run wild
    marks = [((0.5, y, 24.5), (930 - y, 1400 - 30 * y)) for y in (12, 21, 30, 39)]
    marks += [((24.5, y, 0.5), (1700 + y, 1450 - 28 * y)) for y in (21, 30, 39)]
    result = solve_pose(marks, (2556, 1440))
    assert math.isfinite(result.error) and -90 <= result.pose.pitch <= 90
    turned = Pose((1.0, 40.0, 3.0), 10.0, 120.0, 5.0, 800.0)  # past straight down
    tidy = _tidy(turned)
    assert -90 <= tidy.pitch <= 90
    right, up, forward = turned.axes()
    for a, b in ((0, 0), (3, -2), (-4, 1)):
        point = tuple(turned.eye[i] + 20 * forward[i] + a * right[i] + b * up[i] for i in range(3))
        assert math.dist(project(tidy, point, SIZE), project(turned, point, SIZE)) < 1e-6, \
            "tidied angles are the same camera"


def test_marks_in_one_plane_are_measured_as_flat():
    on_a_face = [(x, y, 24.5) for x in (0.5, 24.5) for y in (12, 21, 30, 39)]
    assert flatness(on_a_face) < 1e-6
    assert flatness(CORNERS) > 5, "corners of the whole build stand well out of any one plane"


def test_diff_lines_a_picture_up_from_marked_points(tmp_path, capsys):
    from PIL import Image

    from mcbuild.blockdiff import posed_ids
    from mcbuild.cli import main
    from mcbuild.colors import block_colour
    from mcbuild.render3d import BACKGROUND

    blueprint = tmp_path / "block.json"
    blueprint.write_text(json.dumps({"name": "block", "parts": [
        {"type": "box", "from": [0, 0, 0], "to": [5, 4, 3], "block": "oak_planks"}]}), encoding="utf-8")
    cells = {(x, y, z): "minecraft:oak_planks" for x in range(6) for y in range(5) for z in range(4)}
    cells[(2, 2, 3)] = "minecraft:stone"  # the picture has stone in the south face
    pose = Pose(eye=(16.0, 9.0, 18.0), yaw=145.0, pitch=18.0, roll=0.0, focal=1750.0)
    size = (2000, 1500)  # larger than the 1600 the command works at: marks are scaled down to match
    ids, positions = posed_ids(cells, pose, size)
    picture = Image.new("RGB", size, BACKGROUND[:3])
    pixels = picture.load()
    for y in range(size[1]):
        for x in range(size[0]):
            value = ids.getpixel((x, y))
            if value:
                shade = 1.0 if (value - 1) % 2 else 0.8
                pixels[x, y] = tuple(int(c * shade) for c in block_colour(cells[positions[(value - 1) // 2]])[:3])
    picture_path = tmp_path / "frame.png"
    picture.save(picture_path)
    corners = [(x, y, z) for x in (0, 6) for y in (0, 5) for z in (0, 4)]
    points = [{"at": list(c), "pixel": list(project(pose, c, size))} for c in corners
              if 0 <= project(pose, c, size)[0] < size[0] and 0 <= project(pose, c, size)[1] < size[1]]
    points_path = tmp_path / "points.json"
    points_path.write_text(json.dumps({"points": points}), encoding="utf-8")
    out = tmp_path / "diff.png"
    code = main(["diff", str(blueprint), str(picture_path), "--points", str(points_path), "--background",
                 "#ECF0F4", "--only", "oak_planks,stone", "--out", str(out), "--log", str(tmp_path / "none.json")])
    text = capsys.readouterr().out
    assert code == 0 and out.exists()
    assert "marked points" in text and "yaw 145.0" in text
    assert "2 2 3" in text and "stone" in text
    points_path.write_text(json.dumps({"points": points + [{"at": [9, 9, 9], "pixel": [2500, 10]}]}),
                           encoding="utf-8")
    assert main(["diff", str(blueprint), str(picture_path), "--points", str(points_path)]) == 1
    assert "outside the 2000x1500 picture" in capsys.readouterr().err


def test_too_few_points_or_a_bad_file_are_refused(tmp_path):
    with pytest.raises(ValueError, match="at least 5"):
        solve_pose(marked()[:4], SIZE)
    path = tmp_path / "points.json"
    path.write_text(json.dumps({"points": [{"at": [0, 0, 0], "pixel": [10, 20]}]}), encoding="utf-8")
    assert load_points(path) == [((0.0, 0.0, 0.0), (10.0, 20.0))]
    path.write_text(json.dumps({"points": [{"at": [0, 0], "pixel": [10, 20]}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="at"):
        load_points(path)
    path.write_text('{"points": [{"at": [0, NaN, 0], "pixel": [10, 20]}]}', encoding="utf-8")
    with pytest.raises(ValueError, match="finite"):
        load_points(path)
    path.write_text(json.dumps({"points": [{"at": [1, 2, 3], "pixel": [10, 20]},
                                           {"at": [1, 2, 3], "pixel": [30, 40]}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="same blueprint point"):
        load_points(path)
    path.write_text(json.dumps({"points": [{"at": [i, 0, 0], "pixel": [1, 1]} for i in range(61)]}),
                    encoding="utf-8")
    with pytest.raises(ValueError, match="at most"):
        load_points(path)


def test_a_camera_inside_the_build_still_draws_what_is_in_front():
    from mcbuild.blockdiff import posed_ids

    cells = {(x, y, z): "minecraft:stone" for x in range(-3, 4) for y in range(-3, 4) for z in range(-3, 4)}
    ids, positions = posed_ids(cells, Pose((0.5, 0.5, 0.5), 0.0, 0.0, 0.0, 300.0), (200, 150))
    assert ids.getpixel((100, 75)) > 0 and all(pos[2] >= 1 for pos in positions), "only blocks ahead (south)"
    with pytest.raises(ValueError, match="sees none"):
        posed_ids({(0, 0, -5): "minecraft:stone"}, Pose((0.5, 0.5, 0.5), 0.0, 0.0, 0.0, 300.0), (200, 150))
