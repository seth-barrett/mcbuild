import json

from fake_rcon import FakeRconServer
from mcbuild.cli import main
from mcbuild.rcon import RconClient
from mcbuild.verify import DIFFERENT, MISSING, NOT_LOADED, PROBE_ERROR, UNEXPECTED, fragile, plan_cells, verify

GRID = {
    (0, 0, 0): "minecraft:stone", (1, 0, 0): "minecraft:stone", (2, 0, 0): "minecraft:oak_stairs[facing=east]",
    (0, 1, 0): "minecraft:lantern", (1, 1, 0): "minecraft:air", (2, 1, 0): "minecraft:stone",
}


class World:
    """Answers 'execute ... if block' probes from a dictionary of world blocks."""

    def __init__(self, blocks, unloaded=()):
        self.blocks, self.unloaded, self.sent = blocks, set(unloaded), []

    def command(self, text):
        self.sent.append(text)
        parts = text.split()
        pos = tuple(int(v) for v in parts[5:8])
        if pos in self.unloaded:
            return "That position is not loaded"
        return "Test passed" if self.blocks.get(pos, "minecraft:air") == parts[8] else "Test failed"


def world_from(grid, origin, changes=None):
    blocks = {(origin[0] + x, origin[1] + y, origin[2] + z): b for (x, y, z), b in grid.items()}
    blocks.update(changes or {})
    return blocks


def test_a_matching_world_passes():
    world = World(world_from(GRID, (10, 64, 10)))
    result = verify(world, GRID, (10, 64, 10), "minecraft:overworld", sorted(GRID))
    assert result.ok and result.checked == 6
    assert "execute in minecraft:overworld if block 10 64 10 minecraft:stone" in world.sent


def test_mismatches_are_classified():
    origin = (0, 64, 0)
    world = World(world_from(GRID, origin, {
        (0, 65, 0): "minecraft:air",                      # lantern popped off
        (2, 64, 0): "minecraft:oak_stairs[facing=west]",  # wrong state
        (1, 65, 0): "minecraft:dirt",                     # something where air should be
    }), unloaded={(2, 65, 0)})
    found = {m.pos: m.found for m in verify(world, GRID, origin, "minecraft:overworld", sorted(GRID)).mismatches}
    assert found == {(0, 65, 0): MISSING, (2, 64, 0): DIFFERENT, (1, 65, 0): UNEXPECTED, (2, 65, 0): NOT_LOADED}


def test_replies_that_are_not_a_test_result_are_reported_as_untested():
    class Broken(World):
        def command(self, text):
            return "Unknown or incomplete command, see below for error"
    result = verify(Broken({}), GRID, (0, 64, 0), "minecraft:overworld", sorted(GRID))
    assert {m.found for m in result.mismatches} == {PROBE_ERROR}
    assert all("Unknown" in m.reply for m in result.mismatches)


def test_sampling_keeps_every_fragile_block():
    big = {(x, 0, 0): "minecraft:stone" for x in range(100)}
    big.update({(x, 1, 0): "minecraft:lantern" for x in range(5)})
    cells = plan_cells(big, sample=20, seed=1)
    assert len(cells) == 20 and all((x, 1, 0) in cells for x in range(5))
    assert cells == plan_cells(big, sample=20, seed=1)
    assert sorted(plan_cells(big)) == sorted(big)
    assert fragile("minecraft:lantern") and fragile("minecraft:poppy") and not fragile("minecraft:stone")


def test_batched_commands_come_back_in_order():
    with FakeRconServer("pw", lambda command: f"echo {command}") as server:
        with RconClient("127.0.0.1", server.port, "pw") as rcon:
            assert rcon.command_many(["a", "b", "c", "d"], window=3) == ["echo a", "echo b", "echo c", "echo d"]


def test_place_then_verify_reads_the_build_back(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "blueprints").mkdir()
    path = tmp_path / "blueprints" / "pad.json"
    path.write_text(json.dumps({"name": "pad", "parts": [
        {"type": "box", "from": [0, 0, 0], "to": [2, 0, 2], "block": "stone"},
        {"type": "blocks", "block": "lantern", "at": [[1, 1, 1]]}]}), encoding="utf-8")
    popped = {"value": False}

    def respond(command):
        if command.startswith("execute if block"):
            return "Test failed"
        if " if block " in command:
            return "Test failed" if popped["value"] and "1 65 1 minecraft:lantern" in command else "Test passed"
        return "Successfully filled 1 block(s)"

    with FakeRconServer("pw", respond) as server:
        monkeypatch.setenv("MC_RCON_HOST", "127.0.0.1")
        monkeypatch.setenv("MC_RCON_PORT", str(server.port))
        monkeypatch.setenv("MC_RCON_PASSWORD", "pw")
        assert main(["place", str(path), "--origin", "0", "64", "0"]) == 0
        out = capsys.readouterr().out
        log = json.loads(next((tmp_path / "builds").glob("*.json")).read_text(encoding="utf-8"))
        assert log["blueprint"].endswith("pad.json") and len(log["digest"]) == 64
        popped["value"] = True
        assert main(["verify"]) == 1
        failed = capsys.readouterr().out
        path.write_text(path.read_text(encoding="utf-8").replace("stone", "dirt"), encoding="utf-8")
        main(["verify", "--sample", "3"])
        changed = capsys.readouterr().out
    assert "match" in out, out
    assert "1 65 1" in failed and "lantern" in failed, failed
    assert "changed" in changed, changed


def test_place_says_how_to_release_chunks_that_were_already_force_loaded(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "blueprints").mkdir()
    path = tmp_path / "blueprints" / "pad.json"
    path.write_text(json.dumps({"name": "pad", "parts": [
        {"type": "box", "from": [0, 0, 0], "to": [2, 0, 2], "block": "stone"}]}), encoding="utf-8")

    def respond(command):
        if command.startswith("execute if block"):
            return "Test failed"
        if " if block " in command:
            return "Test passed"
        if "forceload add" in command:
            return "No chunks were marked for force loading"
        return "Successfully filled 1 block(s)"

    with FakeRconServer("pw", respond) as server:
        monkeypatch.setenv("MC_RCON_HOST", "127.0.0.1")
        monkeypatch.setenv("MC_RCON_PORT", str(server.port))
        monkeypatch.setenv("MC_RCON_PASSWORD", "pw")
        assert main(["place", str(path), "--origin", "0", "64", "0", "--forceload"]) == 0
        sent = list(server.received)
    out = capsys.readouterr().out
    assert "release them over RCON with: execute in minecraft:overworld run forceload remove 0 0 2 2" in out
    assert not any("forceload remove" in command for command in sent), "chunks it did not mark are left alone"
