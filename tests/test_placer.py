import pytest

from mcbuild.placer import (
    PlacementError, invalid_blocks, is_failure, player_location, run_commands,
)


class StubRunner:
    def __init__(self, responder):
        self.responder = responder
        self.sent = []

    def command(self, text):
        self.sent.append(text)
        return self.responder(text)


@pytest.mark.parametrize("response, failed", [
    ("Successfully filled 12 block(s)", False),
    ("Changed the block at 1, 2, 3", False),
    ("No blocks were filled", False),
    ("Could not set the block", False),
    ("That position is not loaded", True),
    ("Unknown block type 'minecraft:nope'", True),
    ("Too many blocks in the specified area (maximum 32768, specified 40000)", True),
    ("That position is out of this world!", True),
    ("Some reply a mod added that nobody anticipated", True),
    ("", True),
])
def test_is_failure_classifies_server_responses(response, failed):
    assert is_failure(response) is failed


def test_run_commands_sends_in_order_and_collects_failures():
    runner = StubRunner(lambda text: "That position is not loaded" if "bad" in text else "Successfully filled 1")
    progress = []
    result = run_commands(runner, ["a", "bad one", "c"], on_progress=lambda done, total: progress.append((done, total)))
    assert runner.sent == ["a", "bad one", "c"]
    assert result.sent == 3 and not result.ok
    assert [(f.command, f.response) for f in result.failures] == [("bad one", "That position is not loaded")]
    assert progress == [(1, 3), (2, 3), (3, 3)]


def test_run_commands_with_no_failures_is_ok():
    assert run_commands(StubRunner(lambda text: "Changed the block"), ["a"], delay=0.001).ok


def test_invalid_blocks_reports_only_what_the_server_cannot_parse():
    def responder(text):
        return "Unknown block type 'mod:nope'" if "mod:nope" in text else "Test failed"

    runner = StubRunner(responder)
    bad = invalid_blocks(runner, ["minecraft:stone", "mod:nope", "minecraft:stone"])
    assert [failure.command for failure in bad] == ["mod:nope"]
    assert runner.sent == ["execute if block 0 0 0 minecraft:stone", "execute if block 0 0 0 mod:nope"]


def test_invalid_blocks_accepts_blocks_when_the_probe_position_is_unloaded():
    runner = StubRunner(lambda text: "That position is not loaded")
    assert invalid_blocks(runner, ["minecraft:stone"]) == ()


def test_player_location_reads_exponent_notation():
    def responder(text):
        if text.endswith("Pos"):
            return "Steve has the following entity data: [1.0E-4d, 70.0d, -2.5E2d]"
        return 'Steve has the following entity data: "minecraft:overworld"'

    assert player_location(StubRunner(responder), "Steve")[0] == (0, 70, -250)


def test_player_location_floors_position_and_reads_dimension():
    def responder(text):
        if text.endswith("Pos"):
            return "Steve has the following entity data: [10.7d, 64.0d, -3.2d]"
        return 'Steve has the following entity data: "minecraft:the_nether"'

    assert player_location(StubRunner(responder), "Steve") == ((10, 64, -4), "minecraft:the_nether")


def test_player_location_fails_clearly_when_player_is_offline():
    with pytest.raises(PlacementError, match="position"):
        player_location(StubRunner(lambda text: "No entity was found"), "Steve")


def test_player_location_fails_when_dimension_is_unreadable():
    def responder(text):
        return "x: [1.0d, 2.0d, 3.0d]" if text.endswith("Pos") else "garbled"

    with pytest.raises(PlacementError, match="dimension"):
        player_location(StubRunner(responder), "Steve")


@pytest.mark.parametrize("name", ["", "Steve run op x", "@a", "a" * 17])
def test_player_names_are_validated_before_use(name):
    runner = StubRunner(lambda text: "")
    with pytest.raises(PlacementError, match="invalid player name"):
        player_location(runner, name)
    assert runner.sent == []
