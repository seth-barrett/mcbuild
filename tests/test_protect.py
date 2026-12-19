"""Protected areas and the empty-site check: builds never reach into the user's house."""

import json

import pytest

from fake_rcon import FakeRconServer
from mcbuild.cli import main
from mcbuild.protect import Area, ProtectedAreaError, load_areas, refuse_protected
from test_cli import PARTS, respond

HOUSE = {"name": "main house", "dimension": "minecraft:overworld", "x": [100, 163], "z": [200, 264]}


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "hut.json").write_text(json.dumps({"name": "hut", "parts": PARTS}), encoding="utf-8")
    (tmp_path / "protected-areas.json").write_text(json.dumps({"areas": [HOUSE]}), encoding="utf-8")
    return tmp_path


def _serve(monkeypatch, answer):
    fake = FakeRconServer("secret", answer)
    monkeypatch.setenv("MC_RCON_HOST", "127.0.0.1")
    monkeypatch.setenv("MC_RCON_PORT", str(fake.port))
    monkeypatch.setenv("MC_RCON_PASSWORD", "secret")
    return fake


def _built(fake):
    return [c for c in fake.received if " run setblock " in c and " if block " not in c or " run fill " in c]


def test_areas_are_read_with_every_height_by_default(workdir):
    (house,) = load_areas()
    assert house.name == "main house" and house.lo[0] == 100 and house.hi[2] == 264
    assert house.lo[1] < -64 and house.hi[1] > 320
    assert load_areas(workdir / "missing.json") == []


@pytest.mark.parametrize("content, message", [
    ("{not json", "cannot read"),
    ('{"zones": []}', "must hold"),
    ('{"areas": [5]}', "must be an object"),
    ('{"areas": [{"x": [1], "z": [0, 1]}]}', "two whole numbers"),
    ('{"areas": [{"x": [0, 1], "z": [0, 1.5]}]}', "two whole numbers"),
    ('{"areas": [{"x": [0, 1], "z": [0, 1], "dimension": "bad dim"}]}', "dimension"),
])
def test_bad_area_files_stop_everything(workdir, content, message):
    (workdir / "protected-areas.json").write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_areas()


def test_boxes_touching_an_area_are_refused():
    house = Area("house", "minecraft:overworld", (100, -2048, 200), (163, 2048, 264))
    # A build that went in at 81 69 226: 6 columns of it were inside the house.
    with pytest.raises(ProtectedAreaError, match=r"reaches into it at x 100..105, y 69..131, z 226..250"):
        refuse_protected((81, 69, 226), (105, 131, 250), "minecraft:overworld", [house])
    refuse_protected((66, 69, 226), (99, 131, 250), "minecraft:overworld", [house])  # one block clear
    refuse_protected((116, 69, 226), (136, 90, 249), "minecraft:the_nether", [house])  # another dimension
    floating = Area("sky", "minecraft:overworld", (0, 200, 0), (10, 220, 10))
    refuse_protected((0, 64, 0), (10, 100, 10), "minecraft:overworld", [floating])  # under a y-limited area


def test_place_refuses_a_protected_origin_even_in_a_dry_run(workdir, monkeypatch, capsys):
    assert main(["place", "hut.json", "--dry-run", "--origin", "116", "69", "239"]) == 1
    assert "protected area 'main house'" in capsys.readouterr().err
    assert main(["place", "hut.json", "--dry-run", "--origin", "46", "69", "239"]) == 0
    with _serve(monkeypatch, respond) as fake:
        assert main(["place", "hut.json", "--origin", "99", "69", "239"]) == 1  # 4 wide: reaches 102
        assert not _built(fake)
    assert "protected area" in capsys.readouterr().err
    assert not (workdir / "builds").exists()


def test_place_refuses_a_site_that_already_holds_blocks(workdir, monkeypatch, capsys):
    taken = {" 0 65 0 ", " 1 65 1 "}  # a wall cell of the hut, and a cell inside it

    def answer(command):
        if command.endswith("#minecraft:replaceable"):
            return "Test failed" if any(spot in command for spot in taken) else "Test passed"
        return respond(command)

    with _serve(monkeypatch, answer) as fake:
        assert main(["place", "hut.json", "--origin", "0", "64", "0"]) == 1
        assert not _built(fake) and not (workdir / "builds").exists()
        assert "not placing: 1 of the build's cells already hold blocks" in capsys.readouterr().out
        # --clear-first empties the whole box, so the cell inside the hut counts too.
        assert main(["place", "hut.json", "--origin", "0", "64", "0", "--clear-first"]) == 1
        assert "2 of the build's cells" in capsys.readouterr().out
        assert main(["place", "hut.json", "--origin", "0", "64", "0", "--allow-occupied", "--no-verify"]) == 0
        assert _built(fake)


def test_unloaded_cells_count_as_not_checked(workdir, monkeypatch, capsys):
    def answer(command):
        if command.endswith("#minecraft:replaceable"):
            return "That position is not loaded"
        return respond(command)

    with _serve(monkeypatch, answer) as fake:
        assert main(["place", "hut.json", "--origin", "0", "64", "0"]) == 1
        assert not _built(fake)
    assert "could not be checked" in capsys.readouterr().out


def test_undo_will_not_fill_a_box_reaching_into_a_protected_area(workdir, monkeypatch, capsys):
    builds = workdir / "builds"
    builds.mkdir()
    (builds / "20261129T001053-hut.json").write_text(json.dumps({
        "name": "hut", "placed_at": "2026-11-29T00:10:53", "dimension": "minecraft:overworld",
        "origin": [111, 69, 226], "min": [111, 69, 226], "max": [114, 71, 229], "commands": 1,
        "undone": False, "blueprint": str(workdir / "hut.json"), "digest": ""}), encoding="utf-8")
    def answer(command):
        if " if block " in command and " run setblock " in command:
            return "Changed the block"
        return respond(command)

    with _serve(monkeypatch, answer) as fake:
        assert main(["undo"]) == 1
        assert not any(" fill " in c for c in fake.received)
        assert "--placed-only" in capsys.readouterr().err
        assert main(["undo", "--placed-only"]) == 0  # removing only the build's own blocks is allowed
