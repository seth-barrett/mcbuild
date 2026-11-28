"""Put a player where a render's camera would stand, so the game shows the same view.

Uses the same angles as ``mcbuild render``: yaw is where the camera stands in
degrees clockwise from south, pitch is degrees above the horizon. The player is
placed on the line from the build's centre toward that point, looking back at it.
"""

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from mcbuild.buildlog import BuildRecord
from mcbuild.commands import validate_dimension
from mcbuild.placer import validate_player

Pos = tuple[int, int, int]
VERTICAL_FOV = 70.0      # Minecraft's default field of view
FRAME_MARGIN = 1.25      # leave room around the build
EYE_HEIGHT = 1.62
RETURN_FILE = Path("builds") / ".camera-return.json"


@dataclass(frozen=True)
class Shot:
    x: float
    y: float
    z: float
    yaw: float    # Minecraft yaw: 0 faces south, 90 west, 180 north
    pitch: float  # Minecraft pitch: positive looks down


def frame(record: BuildRecord, yaw: float, pitch: float, distance: float | None = None) -> Shot:
    """Where to stand and how to look to see the whole build from this angle."""
    centre = [(record.min[i] + record.max[i] + 1) / 2 for i in range(3)]
    size = [record.max[i] - record.min[i] + 1 for i in range(3)]
    if distance is None:
        reach = max(size[1], math.hypot(size[0], size[2])) * FRAME_MARGIN / 2
        distance = reach / math.tan(math.radians(VERTICAL_FOV / 2))
    t, p = math.radians(yaw), math.radians(pitch)
    offset = (math.sin(t) * math.cos(p), math.sin(p), math.cos(t) * math.cos(p))
    eye = [centre[i] + offset[i] * distance for i in range(3)]
    return Shot(round(eye[0], 2), round(eye[1] - EYE_HEIGHT, 2), round(eye[2], 2),
                round((180.0 - yaw) % 360.0, 2), round(pitch, 2))


OUTSIDE_YAWS = (45.0, 135.0, 225.0, 315.0)
OUTSIDE_PITCH = 20.0
MIN_FLOOR_CELLS = 8      # a level needs this much floor to count as a storey
FLOOR_SHARE = 0.5        # ...and at least this share of the biggest floor's area
STAND_HEIGHT = 3         # how far above the floor the camera's feet go, room height allowing


def _storeys(room: set[Pos], solid: set[Pos]) -> list[set[Pos]]:
    """Split a space that spans several floors (joined by stairwells) into one part per floor."""
    floor_counts: dict[int, int] = {}
    for x, y, z in room:
        if (x, y - 1, z) in solid:
            floor_counts[y] = floor_counts.get(y, 0) + 1
    # Real floors have far more standing room than furniture tops or stair steps.
    biggest = max(floor_counts.values(), default=0)
    needed = max(MIN_FLOOR_CELLS, biggest * FLOOR_SHARE)
    levels = sorted(y for y, count in floor_counts.items() if count >= needed)
    parts = []
    for index, level in enumerate(levels):
        ceiling = levels[index + 1] if index + 1 < len(levels) else math.inf
        part = {pos for pos in room if level <= pos[1] < ceiling}
        if part:
            parts.append(part)
    return parts


def _room_shot(part: set[Pos], origin: Pos) -> Shot:
    """Stand in the room's far corner above the floor, looking at the middle of the floor."""
    floor = min(y for _, y, _ in part)
    top = max(y for _, y, _ in part)
    feet = floor + max(0, min(STAND_HEIGHT, top - floor - 2))
    spots = [p for p in part if p[1] == feet and (p[0], p[1] + 1, p[2]) in part] or \
            [p for p in part if p[1] == floor]
    corner = max(spots, key=lambda p: (p[0] + p[2], p[0]))
    floor_cells = [p for p in part if p[1] == floor]
    tx = sum(p[0] for p in floor_cells) / len(floor_cells) + 0.5
    tz = sum(p[2] for p in floor_cells) / len(floor_cells) + 0.5
    cx, cz = corner[0] + 0.5, corner[2] + 0.5
    dx, dz = tx - cx, tz - cz
    yaw = math.degrees(math.atan2(-dx, dz)) % 360.0
    pitch = math.degrees(math.atan2(feet + EYE_HEIGHT - (floor + 0.5), max(math.hypot(dx, dz), 0.1)))
    return Shot(round(origin[0] + cx, 2), float(origin[1] + feet), round(origin[2] + cz, 2),
                round(yaw, 2), round(pitch, 2))


def viewpoints(record: BuildRecord, grid: Mapping[Pos, str], rooms: Sequence[set[Pos]],
               reference_yaw: float | None = None) -> list[tuple[str, Shot]]:
    """Where to look from: the reference angle, four outside corners, then every floor of every room."""
    views = []
    if reference_yaw is not None:
        views.append((f"outside, reference angle {reference_yaw:g}", frame(record, reference_yaw, OUTSIDE_PITCH)))
    names = {45.0: "south-east", 135.0: "north-east", 225.0: "north-west", 315.0: "south-west"}
    views += [(f"outside, {names[yaw]}", frame(record, yaw, OUTSIDE_PITCH)) for yaw in OUTSIDE_YAWS]
    solid = {pos for pos, block in grid.items() if not block.endswith(":air")}
    parts = [part for room in rooms for part in _storeys(room, solid)]
    for part in sorted(parts, key=lambda p: min(y for _, y, _ in p)):
        floor = min(y for _, y, _ in part)
        views.append((f"inside, floor at y={record.origin[1] + floor}", _room_shot(part, record.origin)))
    return views


def teleport_command(player: str, shot: Shot, dimension: str) -> str:
    return (f"execute in {validate_dimension(dimension)} run tp {validate_player(player)} "
            f"{shot.x} {shot.y} {shot.z} {shot.yaw} {shot.pitch}")


Spot = tuple[float, float, float]


def remember(player: str, pos: Spot, dimension: str, path: Path = RETURN_FILE) -> None:
    """Keep the player's exact spot so they can be sent back after the screenshots."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"player": validate_player(player), "pos": [float(v) for v in pos],
                                "dimension": validate_dimension(dimension)}), encoding="utf-8")


def recall(path: Path = RETURN_FILE) -> tuple[str, Spot, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pos = (float(data["pos"][0]), float(data["pos"][1]), float(data["pos"][2]))
        if not all(math.isfinite(v) for v in pos):
            raise ValueError("position is not a number")
        return validate_player(str(data["player"])), pos, validate_dimension(str(data["dimension"]))
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        raise ValueError(f"no saved spot to return to ({error})") from error


def return_command(player: str, pos: Spot, dimension: str) -> str:
    x, y, z = (round(v, 3) for v in pos)
    return f"execute in {validate_dimension(dimension)} run tp {validate_player(player)} {x} {y} {z}"
