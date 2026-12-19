"""Send build commands over RCON and read player state back."""

import math
import re
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Protocol, Sequence

Pos = tuple[int, int, int]

# Anything the server says that is not one of these counts as a failure.
SUCCESS_PREFIXES = (
    "Successfully filled",
    "Changed the block",
    "No blocks were filled",  # the area already matched
    "Could not set the block",  # the block already matched
)
VALIDATION_PROBE = "execute if block 0 0 0 {block}"
# Replies that mean the block parsed: the test ran, or only the probe position was unloaded.
VALIDATION_OK_MARKERS = ("Test passed", "Test failed", "not loaded")

_PLAYER_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
_NUMBER = r"(-?[\d.]+(?:[eE][-+]?\d+)?)d"
_POS_RE = re.compile(rf"\[{_NUMBER}, {_NUMBER}, {_NUMBER}\]")
_DIMENSION_RE = re.compile(r'"([a-z0-9_.-]+:[a-z0-9_/.-]+)"')


class PlacementError(Exception):
    """Raised when the server state needed for a build cannot be read."""


class CommandRunner(Protocol):
    def command(self, text: str) -> str: ...


@dataclass(frozen=True)
class CommandFailure:
    command: str
    response: str


@dataclass(frozen=True)
class RunResult:
    sent: int
    failures: tuple[CommandFailure, ...]

    @property
    def ok(self) -> bool:
        return not self.failures


def is_failure(response: str) -> bool:
    """Whether no line of the reply reports success. Another RCON client's output can arrive in front of
    ours (the server mixes replies between connections), so every line is looked at."""
    return not any(line.strip().startswith(SUCCESS_PREFIXES) for line in response.splitlines())


BATCH = 64


def ask_all(runner: CommandRunner, commands: Sequence[str]) -> list[str]:
    """Replies to every command, in order; batched when the runner supports it."""
    send_many = getattr(runner, "command_many", None)
    if send_many is not None:
        return list(send_many(list(commands)))
    return [runner.command(command) for command in commands]


TEST_REPLIES = ("Test passed", "Test failed")
TEST_ROUNDS = 5


def _test_line(reply: str) -> str | None:
    """The line of a block-test reply that answers it, or None when the reply holds no answer."""
    found = None
    for line in reply.splitlines():
        text = line.strip()
        if text.startswith(TEST_REPLIES) or "not loaded" in text:
            found = text
    return found


def ask_tests(runner: CommandRunner, commands: Sequence[str]) -> list[str]:
    """Replies to ``execute if block`` tests, each cut down to its own answer line.

    When another RCON client is talking to the server at the same time (the bot watcher polls every
    two seconds), the server now and then puts that client's output in front of our reply, or hands
    our reply to the other client. Tests only read the world, so a reply without an answer is asked
    again; a reply that still has none after a few rounds is returned as it came.
    """
    commands = list(commands)
    replies = list(ask_all(runner, commands))
    if len(replies) != len(commands):
        return replies
    for _ in range(TEST_ROUNDS):
        missing = [i for i, reply in enumerate(replies) if _test_line(reply) is None]
        if not missing:
            break
        again = ask_all(runner, [commands[i] for i in missing])
        if len(again) != len(missing):
            break
        for i, reply in zip(missing, again):
            replies[i] = reply
    return [_test_line(reply) or reply for reply in replies]


def run_commands(runner: CommandRunner, commands: Sequence[str],
                 on_progress: Callable[[int, int], None] | None = None,
                 delay: float = 0.0) -> RunResult:
    """Send each command in order, collecting the ones the server rejected.

    Without a delay, commands go in batches so large builds place quickly.
    """
    failures: list[CommandFailure] = []
    step = 1 if delay > 0 else BATCH
    done = 0
    for start in range(0, len(commands), step):
        chunk = commands[start:start + step]
        for command, response in zip(chunk, ask_all(runner, chunk)):
            done += 1
            if is_failure(response):
                failures.append(CommandFailure(command, response.strip()))
            if on_progress is not None:
                on_progress(done, len(commands))
        if delay > 0:
            time.sleep(delay)
    return RunResult(sent=len(commands), failures=tuple(failures))


def invalid_blocks(runner: CommandRunner, blocks: Iterable[str]) -> tuple[CommandFailure, ...]:
    """Ask the server to parse each block without placing anything.

    A block the server knows gets as far as running the test; anything else is
    a parse error such as an unknown id or property.
    """
    failures = []
    unique = sorted(set(blocks))
    replies = ask_all(runner, [VALIDATION_PROBE.format(block=block) for block in unique])
    for block, response in zip(unique, replies):
        if not any(marker in response for marker in VALIDATION_OK_MARKERS):
            failures.append(CommandFailure(block, response.strip()))
    return tuple(failures)


def validate_player(name: str) -> str:
    if not isinstance(name, str) or not _PLAYER_RE.fullmatch(name):
        raise PlacementError(f"invalid player name '{name}'")
    return name


def player_location(runner: CommandRunner, name: str) -> tuple[Pos, str]:
    """The block a player is standing in, and their dimension."""
    (x, y, z), dimension = player_position(runner, name)
    return (math.floor(x), math.floor(y), math.floor(z)), dimension


def player_position(runner: CommandRunner, name: str) -> tuple[tuple[float, float, float], str]:
    """A player's exact position (feet, which may be part-way up a block), and their dimension."""
    player = validate_player(name)
    pos_response = runner.command(f"data get entity {player} Pos")
    pos_match = _POS_RE.search(pos_response)
    if pos_match is None:
        raise PlacementError(f"could not read {player}'s position: {pos_response.strip()}")
    dim_response = runner.command(f"data get entity {player} Dimension")
    dim_match = _DIMENSION_RE.search(dim_response)
    if dim_match is None:
        raise PlacementError(f"could not read {player}'s dimension: {dim_response.strip()}")
    x, y, z = (float(value) for value in pos_match.groups())
    return (x, y, z), dim_match.group(1)
