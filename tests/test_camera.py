import math

import pytest

from mcbuild.buildlog import BuildRecord, write_log
from mcbuild.camera import Shot, frame, recall, remember, teleport_command
from mcbuild.cli import main

RECORD = BuildRecord(name="hut", placed_at="2026-11-27T10:00:00", dimension="minecraft:overworld",
                     origin=(0, 64, 0), min=(0, 64, 0), max=(9, 73, 9), commands=5)


def test_camera_south_of_the_build_looks_north_and_down():
    shot = frame(RECORD, yaw=0, pitch=30, distance=20)
    assert shot.yaw == 180.0 and shot.pitch == 30.0
    assert shot.x == 5.0 and shot.z == pytest.approx(5 + 20 * math.cos(math.radians(30)), abs=0.01)
    assert shot.y == pytest.approx(69 + 10 - 1.62, abs=0.01)


def test_camera_east_of_the_build_looks_west():
    shot = frame(RECORD, yaw=90, pitch=10, distance=30)
    assert shot.yaw == 90.0 and shot.x > 30 and shot.z == pytest.approx(5.0, abs=0.01)


def test_default_distance_fits_the_whole_build():
    near, far = frame(RECORD, 45, 20), frame(BuildRecord(**{**RECORD.__dict__, "max": (39, 133, 39)}), 45, 20)
    assert math.dist((near.x, near.z), (5, 5)) < math.dist((far.x, far.z), (20, 20))


def test_teleport_command_validates_player_and_dimension():
    shot = Shot(1.5, 70.0, -3.0, 210.0, 22.0)
    assert teleport_command("Steve", shot, "minecraft:overworld") == \
        "execute in minecraft:overworld run tp Steve 1.5 70.0 -3.0 210.0 22.0"
    with pytest.raises(Exception):
        teleport_command("Steve; op me", shot, "minecraft:overworld")
    with pytest.raises(Exception):
        teleport_command("Steve", shot, "overworld run say hi")


def test_return_spot_round_trips_and_missing_file_is_a_clear_error(tmp_path):
    path = tmp_path / "back.json"
    remember("Steve", (1, 2, 3), "minecraft:the_nether", path)
    assert recall(path) == ("Steve", (1, 2, 3), "minecraft:the_nether")
    with pytest.raises(ValueError, match="no saved spot"):
        recall(tmp_path / "absent.json")


def test_viewpoints_cover_the_outside_and_each_floor():
    from mcbuild.blueprint import build_grid
    from mcbuild.camera import viewpoints
    from mcbuild.check import entered_rooms
    grid = dict(build_grid([
        {"type": "box", "from": [0, 0, 0], "to": [10, 0, 10], "block": "stone"},
        {"type": "walls", "from": [0, 1, 0], "to": [10, 12, 10], "block": "stone"},
        {"type": "box", "from": [0, 6, 0], "to": [10, 6, 10], "block": "stone"},
        {"type": "box", "from": [0, 13, 0], "to": [10, 13, 10], "block": "stone"},
        {"type": "clear", "from": [5, 1, 10], "to": [5, 2, 10]},
        {"type": "door", "pos": [5, 1, 10], "block": "oak_door"},
        {"type": "furnish", "from": [1, 1, 1], "to": [9, 5, 9], "theme": "hall",
         "keep_clear": [[[2, 1, 1], [2, 1, 9]], [[4, 1, 9], [6, 1, 9]]]},
        {"type": "staircase", "from": [2, 1, 8], "facing": "north", "rise": 6, "block": "oak_stairs"},
    ]))
    record = BuildRecord(**{**RECORD.__dict__, "max": (10, 77, 10)})
    views = viewpoints(record, grid, entered_rooms(grid), reference_yaw=330)
    labels = [label for label, _ in views]
    assert labels[0] == "outside, reference angle 330"
    assert labels[5:] == ["inside, floor at y=65", "inside, floor at y=71"], labels
    inside = views[5][1]
    assert 0 < inside.x < 11 and 0 < inside.z < 11 and 65 <= inside.y <= 69, inside
    assert 90 < inside.yaw < 180, "from the far south-east corner the camera looks north-west"


def test_camera_tour_keeps_the_first_spot_and_back_clears_it(tmp_path, monkeypatch):
    from fake_rcon import FakeRconServer
    monkeypatch.chdir(tmp_path)
    (tmp_path / "blueprints").mkdir()
    (tmp_path / "blueprints" / "hut.json").write_text(
        '{"name": "hut", "parts": [{"type": "box", "from": [0,0,0], "to": [9,9,9], "block": "stone"}]}',
        encoding="utf-8")
    write_log(RECORD)
    where = {"pos": "[1.5d, 70.0d, 2.5d]"}
    teleport = {"reply": "Teleported Steve"}

    def respond(command):
        if command.endswith(" Pos"):
            return f"Steve has the following entity data: {where['pos']}"
        if command.endswith(" Dimension"):
            return 'Steve has the following entity data: "minecraft:overworld"'
        return teleport["reply"]

    with FakeRconServer("pw", respond) as server:
        monkeypatch.setenv("MC_RCON_HOST", "127.0.0.1")
        monkeypatch.setenv("MC_RCON_PORT", str(server.port))
        monkeypatch.setenv("MC_RCON_PASSWORD", "pw")
        assert main(["camera", "--player", "Steve", "--view", "1"]) == 0
        where["pos"] = "[99.0d, 99.0d, 99.0d]"
        assert main(["camera", "--player", "Steve", "--view", "2"]) == 0
        assert recall()[1] == (1.5, 70.0, 2.5), "the exact spot from before the tour is kept"
        assert main(["camera", "--player", "Steve", "--view", "99"]) == 1
        assert main(["camera", "--player", "Alex", "--view", "1"]) == 0
        assert recall()[0] == "Alex", "a tour for someone else saves their own spot"
        remember("Steve", (1.5, 70.0, 2.5), "minecraft:overworld")
        teleport["reply"] = "No entity was found"
        assert main(["camera", "--back"]) == 1
        assert recall()[0] == "Steve", "a failed return keeps the saved spot"
        teleport["reply"] = "Teleported Steve"
        assert main(["camera", "--back"]) == 0
        assert server.received[-1] == "execute in minecraft:overworld run tp Steve 1.5 70.0 2.5"
        assert main(["camera", "--back"]) == 1, "the saved spot is used up"
        assert main(["views"]) == 0


def test_camera_command_dry_run_uses_the_latest_build(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    write_log(RECORD)
    assert main(["camera", "--player", "Steve", "--yaw", "0", "--pitch", "30", "--distance", "20",
                 "--dry-run"]) == 0
    assert capsys.readouterr().out.startswith("execute in minecraft:overworld run tp Steve 5.0 ")
    assert main(["camera", "--player", "Steve", "--at", "1.5", "70", "-3.25", "160", "-12", "--dry-run"]) == 0
    assert capsys.readouterr().out.strip() == "execute in minecraft:overworld run tp Steve 1.5 70.0 -3.25 160.0 -12.0"
    assert main(["camera", "--player", "Steve", "--at", "1", "2", "3", "0", "95", "--dry-run"]) == 1
    assert main(["camera", "--back"]) == 1
    assert main(["camera", "--dry-run"]) == 1
