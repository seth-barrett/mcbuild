import json
from pathlib import Path

import pytest

from fake_rcon import FakeRconServer
from mcbuild.cli import main

PARTS = [
    {"type": "walls", "from": [0, 0, 0], "to": [3, 2, 3], "block": "oak_planks"},
    {"type": "clear", "from": [1, 0, 0], "to": [1, 1, 0]},
    {"type": "door", "pos": [1, 0, 0], "block": "oak_door"},
]


def respond(command):
    if command.startswith("execute if block"):
        return "Unknown block type 'mod:nope'" if "mod:nope" in command else "Test failed"
    if " if block " in command:  # reading a placed block back
        return "Test passed"
    if command.endswith(" Pos"):
        return "Steve has the following entity data: [10.5d, 64.0d, -3.2d]"
    if command.endswith(" Dimension"):
        return 'Steve has the following entity data: "minecraft:the_nether"'
    if command == "list":
        return "There are 1 of a max of 20 players online: Steve"
    if "forceload add" in command:
        return "Marked 1 chunks in minecraft:the_nether to be force loaded"
    if "forceload remove" in command:
        return "Unmarked 1 chunks in minecraft:the_nether for force loading"
    if " 500 " in command:
        return "That position is out of this world!"
    return "Successfully filled 1 block(s)"


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def blueprint(workdir):
    path = workdir / "hut.json"
    path.write_text(json.dumps({"name": "hut", "parts": PARTS}), encoding="utf-8")
    return path


@pytest.fixture
def server(monkeypatch):
    with FakeRconServer("secret", respond) as fake:
        monkeypatch.setenv("MC_RCON_HOST", "127.0.0.1")
        monkeypatch.setenv("MC_RCON_PORT", str(fake.port))
        monkeypatch.setenv("MC_RCON_PASSWORD", "secret")
        yield fake


def test_preview_writes_an_image_and_describes_the_build(blueprint, workdir, capsys):
    assert main(["preview", str(blueprint)]) == 0
    assert (workdir / "previews" / "hut.png").stat().st_size > 0
    out = capsys.readouterr().out
    assert "hut: 4 wide (x) x 3 tall (y) x 4 deep (z)" in out
    assert "minecraft:oak_planks" in out


def test_preview_single_view_to_a_chosen_path(blueprint, workdir):
    assert main(["preview", str(blueprint), "--view", "nw", "--out", "shots/a.png"]) == 0
    assert (workdir / "shots" / "a.png").exists()


def test_dry_run_prints_commands_without_a_server(blueprint, capsys):
    assert main(["place", str(blueprint), "--origin", "100", "64", "-20", "--dry-run", "--clear-first"]) == 0
    lines = capsys.readouterr().out.splitlines()
    commands = [line for line in lines if line.startswith("execute in minecraft:overworld run ")]
    assert commands[0].endswith("fill 100 64 -20 103 66 -17 minecraft:air")
    assert any("oak_door" in command for command in commands)


def test_dry_run_at_player_is_refused(blueprint, capsys):
    assert main(["place", str(blueprint), "--at-player", "Steve", "--dry-run"]) == 1
    assert "--dry-run needs --origin" in capsys.readouterr().err


def test_place_at_player_builds_in_their_dimension_and_logs_it(blueprint, workdir, server, capsys):
    assert main(["place", str(blueprint), "--at-player", "Steve", "--forceload"]) == 0
    build = [c for c in server.received if c.startswith("execute in minecraft:the_nether run ")]
    assert build[0] == "execute in minecraft:the_nether run forceload add 12 -2 15 1"
    assert build[-1] == "execute in minecraft:the_nether run forceload remove 12 -2 15 1"
    assert any("fill 12 64 -2" in command for command in build)
    probes = [i for i, c in enumerate(server.received) if c.startswith("execute in minecraft:the_nether if block")]
    release = server.received.index(build[-1])
    assert probes and max(probes) < release, "the build is read back while its chunks are still loaded"
    log = json.loads(next((workdir / "builds").glob("*.json")).read_text(encoding="utf-8"))
    assert log["origin"] == [12, 64, -2] and log["max"] == [15, 66, 1]
    assert log["dimension"] == "minecraft:the_nether" and log["undone"] is False
    assert "0 failed" in capsys.readouterr().out


def test_place_reports_failure_when_the_server_rejects_commands(blueprint, workdir, server, capsys):
    assert main(["place", str(blueprint), "--origin", "0", "500", "0"]) == 1
    out = capsys.readouterr().out
    assert "out of this world" in out and "0 failed" not in out
    assert list((workdir / "builds").glob("*.json")), "a partial build must still be undoable"


def test_dimension_cannot_be_combined_with_at_player(blueprint, server, capsys):
    assert main(["place", str(blueprint), "--at-player", "Steve", "--dimension", "minecraft:the_end"]) == 1
    assert "cannot be combined" in capsys.readouterr().err


def test_place_stops_before_building_when_a_block_is_unknown(workdir, server, capsys):
    path = workdir / "bad.json"
    path.write_text(json.dumps({"parts": [{"type": "box", "from": [0, 0, 0], "to": [1, 0, 0],
                                           "block": "mod:nope"}]}), encoding="utf-8")
    assert main(["place", str(path), "--origin", "0", "64", "0"]) == 1
    assert all(command.startswith("execute if block") for command in server.received)
    assert not (workdir / "builds").exists()
    assert "nothing was placed" in capsys.readouterr().out


def test_undo_clears_the_last_build_and_marks_it(blueprint, workdir, server):
    assert main(["place", str(blueprint), "--origin", "0", "64", "0"]) == 0
    assert main(["undo"]) == 0
    assert server.received[-1] == "execute in minecraft:overworld run fill 0 64 0 3 66 3 minecraft:air"
    log = json.loads(next((workdir / "builds").glob("*.json")).read_text(encoding="utf-8"))
    assert log["undone"] is True
    assert main(["undo"]) == 1


def test_undo_placed_only_removes_just_the_build_where_it_still_stands(blueprint, workdir, monkeypatch, capsys):
    assert main(["place", str(blueprint), "--dry-run", "--origin", "0", "64", "0"]) == 0
    gone = {"1 64 0", "1 65 0"}  # the door: the world no longer holds it there

    def answer(command):
        if " if block " in command and " run setblock " in command:
            spot = command.split(" if block ", 1)[1].split(" minecraft:", 1)[0]
            return "" if spot in gone else f"Changed the block at {spot.replace(' ', ', ')}"
        return respond(command)

    with FakeRconServer("secret", answer) as fake:
        monkeypatch.setenv("MC_RCON_HOST", "127.0.0.1")
        monkeypatch.setenv("MC_RCON_PORT", str(fake.port))
        monkeypatch.setenv("MC_RCON_PASSWORD", "secret")
        assert main(["place", str(blueprint), "--origin", "0", "64", "0", "--no-verify"]) == 0
        capsys.readouterr()
        assert main(["undo", "--placed-only"]) == 0
        removals = [c for c in fake.received if " if block " in c and " run setblock " in c]
    out = capsys.readouterr().out
    assert len(removals) == 4 * 4 * 3 - 2 * 2 * 3 - 2 + 2  # the walls, the doorway's door halves
    assert not any(" fill " in c for c in removals)
    assert removals[0].startswith("execute in minecraft:overworld if block 1 65 0 minecraft:oak_door run")
    assert "removed 34; left 2 cells" in out
    log = json.loads(next((workdir / "builds").glob("*.json")).read_text(encoding="utf-8"))
    assert log["undone"] is True


def test_ping_and_whereami_report_server_state(workdir, server, capsys):
    assert main(["ping"]) == 0
    assert main(["whereami", "Steve"]) == 0
    out = capsys.readouterr().out
    assert "players online" in out
    assert "Steve is at 10 64 -4 in minecraft:the_nether" in out


def test_errors_are_reported_without_a_traceback(workdir, monkeypatch, capsys):
    assert main(["preview", "missing.json"]) == 1
    for name in ("MC_RCON_HOST", "MC_RCON_PORT", "MC_RCON_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    assert main(["ping"]) == 1
    err = capsys.readouterr().err
    assert "cannot read blueprint" in err and "MC_RCON_HOST" in err


def test_example_blueprint_is_valid():
    example = Path(__file__).resolve().parent.parent / "blueprints" / "example-cottage.json"
    from mcbuild.blueprint import load_blueprint
    assert load_blueprint(example).size == (9, 10, 11)
