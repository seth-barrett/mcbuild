"""A record of each placed build, so it can be undone later."""

import hashlib
import json
import sys
import re
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

Pos = tuple[int, int, int]

LOG_DIR = Path("builds")
MAX_SLUG_LENGTH = 40
MAX_LOGGED_SIDE = 256  # matches the blueprint size limit
_SLUG_RE = re.compile(r"[^a-z0-9]+")


class BuildLogError(Exception):
    """Raised when a build log is missing or unreadable."""


@dataclass(frozen=True)
class BuildRecord:
    name: str
    placed_at: str
    dimension: str
    origin: Pos
    min: Pos
    max: Pos
    commands: int
    undone: bool = False
    blueprint: str = ""  # the blueprint file placed, so the build can be verified later
    digest: str = ""     # SHA-256 of that file when it was placed


def _slug(name: str) -> str:
    return _SLUG_RE.sub("-", name.lower()).strip("-")[:MAX_SLUG_LENGTH] or "build"


def _checked_bounds(lo: Pos, hi: Pos) -> tuple[Pos, Pos]:
    """Refuse a log whose box is inverted or too big to have come from a build."""
    if any(not 0 <= hi[i] - lo[i] < MAX_LOGGED_SIDE for i in range(3)):
        raise ValueError(f"build bounds {lo}..{hi} are not a valid build area")
    return lo, hi


def file_digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def new_record(name: str, dimension: str, origin: Pos, size: Pos, commands: int,
               now: datetime | None = None, blueprint: Path | None = None) -> BuildRecord:
    stamp = (now or datetime.now()).replace(microsecond=0).isoformat()
    top = (origin[0] + size[0] - 1, origin[1] + size[1] - 1, origin[2] + size[2] - 1)
    return BuildRecord(name=name, placed_at=stamp, dimension=dimension, origin=origin,
                       min=origin, max=top, commands=commands,
                       blueprint=str(blueprint) if blueprint else "",
                       digest=file_digest(blueprint) if blueprint else "")


def write_log(record: BuildRecord, log_dir: Path = LOG_DIR) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = record.placed_at.replace(":", "").replace("-", "")
    path = log_dir / f"{stamp}-{_slug(record.name)}.json"
    path.write_text(json.dumps(asdict(record), indent=2), encoding="utf-8")
    return path


def _pos(value: object) -> Pos:
    if not (isinstance(value, list) and len(value) == 3):
        raise ValueError("position must be a list of three integers")
    return (int(value[0]), int(value[1]), int(value[2]))


def read_log(path: Path) -> BuildRecord:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        lo, hi = _checked_bounds(_pos(data["min"]), _pos(data["max"]))
        return BuildRecord(
            name=str(data["name"]), placed_at=str(data["placed_at"]),
            dimension=str(data["dimension"]), origin=_pos(data["origin"]),
            min=lo, max=hi,
            commands=int(data["commands"]), undone=bool(data.get("undone", False)),
            blueprint=str(data.get("blueprint", "")), digest=str(data.get("digest", "")),
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise BuildLogError(f"cannot read build log {path}: {error}") from error


def latest_log(log_dir: Path = LOG_DIR) -> Path:
    """The most recent build that has not been undone."""
    for path in sorted(log_dir.glob("*.json"), reverse=True):
        if path.name.startswith("."):
            continue  # tool state kept beside the logs, not a build
        try:
            record = read_log(path)
        except BuildLogError as error:
            sys.stderr.write(f"warning: skipping {error}\n")
            continue
        if not record.undone:
            return path
    raise BuildLogError(f"no build to undo in {log_dir}")


def mark_undone(path: Path) -> BuildRecord:
    record = replace(read_log(path), undone=True)
    Path(path).write_text(json.dumps(asdict(record), indent=2), encoding="utf-8")
    return record
