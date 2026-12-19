"""Working out where a picture was taken from, given a few marked points.

Each mark says "this point of the build (blueprint coordinates; block (x, y, z) fills x..x+1,
y..y+1, z..z+1) is at this pixel". From five or more marks the camera's eye, rotation and focal
length are solved with Levenberg-Marquardt, so a video frame lines up with the blueprint even when
its outline is cropped, low or hidden behind trees. Angles follow the game: yaw 0 faces south, 90
west; positive pitch looks down; roll tilts the picture clockwise.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .render3d import View

Vec = tuple[float, float, float]
Mark = tuple[Vec, tuple[float, float]]

MIN_POINTS = 5
MAX_POINTS = 60            # keeps flatness() (every triple of marks) quick
BEHIND = 1e4               # residual for a point behind the camera
NEAR = 0.05                # nearest depth that still counts as in front
START_YAWS = range(0, 360, 45)
START_PITCHES = (-40.0, -15.0, 0.0, 15.0, 40.0)
START_REACH = (1.5, 3.0, 6.0)   # start distances, in multiples of the marks' spread
SCOUT_STEPS = 25
FINAL_STEPS = 300
FINALISTS = 5
LOG_FOCAL_RANGE = (0.0, 14.0)   # focal lengths of 1 to about a million pixels


@dataclass(frozen=True)
class Pose:
    eye: Vec
    yaw: float
    pitch: float
    roll: float
    focal: float           # pixels; the principal point is the picture's centre

    def fov(self, size: tuple[int, int]) -> float:
        """The vertical field of view in degrees (what the game's FOV setting means)."""
        return math.degrees(2 * math.atan((size[1] / 2) / self.focal))

    def axes(self) -> tuple[Vec, Vec, Vec]:
        """Right, up and forward unit vectors of the picture."""
        t, p, r = math.radians(self.yaw), math.radians(self.pitch), math.radians(self.roll)
        forward = (-math.sin(t) * math.cos(p), -math.sin(p), math.cos(t) * math.cos(p))
        right = (-math.cos(t), 0.0, -math.sin(t))
        up = _cross(right, forward)
        c, s = math.cos(r), math.sin(r)
        rolled_right = (right[0] * c + up[0] * s, right[1] * c + up[1] * s, right[2] * c + up[2] * s)
        rolled_up = (up[0] * c - right[0] * s, up[1] * c - right[1] * s, up[2] * c - right[2] * s)
        return rolled_right, rolled_up, forward


@dataclass(frozen=True)
class PoseFit:
    pose: Pose
    error: float                  # root mean square distance between marks and projections, px
    misses: tuple[float, ...]     # each mark's distance from its projection, px


def _cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def project(pose: Pose, point: Vec, size: tuple[int, int]) -> tuple[float, float]:
    """Where ``point`` lands in a picture of ``size`` pixels taken from ``pose``."""
    right, up, forward = pose.axes()
    offset = (point[0] - pose.eye[0], point[1] - pose.eye[1], point[2] - pose.eye[2])
    depth = _dot(offset, forward)
    if depth <= NEAR:
        raise ValueError("the point is behind the camera")
    return (size[0] / 2 + pose.focal * _dot(offset, right) / depth,
            size[1] / 2 - pose.focal * _dot(offset, up) / depth)


def pose_view(pose: Pose, size: tuple[int, int]) -> tuple[View, tuple[float, float]]:
    """A render ``View`` and canvas offset that draw blueprint cells as the posed camera saw them."""
    right, up, forward = pose.axes()
    toward = (-forward[0], -forward[1], -forward[2])
    return View(right, up, toward, pose.focal, pose.eye, 1.0), (size[0] / 2, size[1] / 2)


def _pose(params: Sequence[float]) -> Pose:
    return Pose((params[0], params[1], params[2]), params[3], params[4], params[5], math.exp(params[6]))


def _residuals(params: Sequence[float], marks: Sequence[Mark], size: tuple[int, int]) -> list[float]:
    if not all(math.isfinite(p) for p in params) or not LOG_FOCAL_RANGE[0] < params[6] < LOG_FOCAL_RANGE[1]:
        return [BEHIND] * (2 * len(marks))  # a step that ran off to nonsense counts as a terrible fit
    pose = _pose(params)
    out: list[float] = []
    for point, (u, v) in marks:
        try:
            x, y = project(pose, point, size)
        except ValueError:
            out += [BEHIND, BEHIND]
            continue
        out += [x - u, y - v]
    return out


def _solve_linear(matrix: list[list[float]], vector: list[float]) -> list[float] | None:
    """Gaussian elimination with partial pivoting; None when the system is singular."""
    n = len(vector)
    rows = [matrix[i][:] + [vector[i]] for i in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(rows[r][col]))
        if abs(rows[pivot][col]) < 1e-15:
            return None
        rows[col], rows[pivot] = rows[pivot], rows[col]
        for r in range(col + 1, n):
            factor = rows[r][col] / rows[col][col]
            for c in range(col, n + 1):
                rows[r][c] -= factor * rows[col][c]
    solution = [0.0] * n
    for r in range(n - 1, -1, -1):
        solution[r] = (rows[r][n] - sum(rows[r][c] * solution[c] for c in range(r + 1, n))) / rows[r][r]
    return solution


def _jacobian(params: list[float], residual: list[float], marks: Sequence[Mark],
              size: tuple[int, int]) -> list[list[float]]:
    columns = []
    for i in range(len(params)):
        h = 1e-6 * max(1.0, abs(params[i]))
        nudged = params[:]
        nudged[i] += h
        columns.append([(a - b) / h for a, b in zip(_residuals(nudged, marks, size), residual)])
    return columns


def _levenberg_marquardt(params: list[float], marks: Sequence[Mark], size: tuple[int, int],
                         steps: int) -> tuple[list[float], float]:
    residual = _residuals(params, marks, size)
    cost = _dot(residual, residual)
    damping = 1e-3
    n = len(params)
    for _ in range(steps):
        columns = _jacobian(params, residual, marks, size)
        normal = [[_dot(columns[i], columns[j]) for j in range(n)] for i in range(n)]
        gradient = [-_dot(columns[i], residual) for i in range(n)]
        accepted = False
        while not accepted:
            damped = [[normal[i][j] + (damping * (normal[i][i] + 1e-9) if i == j else 0.0) for j in range(n)]
                      for i in range(n)]
            delta = _solve_linear(damped, gradient)
            if delta is not None:
                candidate = [p + d for p, d in zip(params, delta)]
                candidate_residual = _residuals(candidate, marks, size)
                candidate_cost = _dot(candidate_residual, candidate_residual)
                if candidate_cost < cost:
                    gain = cost - candidate_cost
                    params, residual, cost = candidate, candidate_residual, candidate_cost
                    damping = max(damping / 3, 1e-12)
                    accepted = True
                    continue
            damping *= 4
            if damping > 1e12:
                return params, cost
        if gain <= 1e-12 * max(cost, 1e-12):
            break
    return params, cost


def _starts(marks: Sequence[Mark], size: tuple[int, int]) -> list[list[float]]:
    """Cameras looking at the marks' middle from every side, with a focal length that spreads the
    marks as widely as the picture does."""
    count = len(marks)
    centre = tuple(sum(point[i] for point, _ in marks) / count for i in range(3))
    reach = max(math.dist(point, centre) for point, _ in marks) or 1.0
    seen_mid = (sum(u for _, (u, _) in marks) / count, sum(v for _, (_, v) in marks) / count)
    seen_spread = math.sqrt(sum((u - seen_mid[0]) ** 2 + (v - seen_mid[1]) ** 2 for _, (u, v) in marks) / count)
    starts = []
    for yaw in START_YAWS:
        for pitch in START_PITCHES:
            forward = Pose((0.0, 0.0, 0.0), float(yaw), pitch, 0.0, 1.0).axes()[2]
            for multiple in START_REACH:
                eye = tuple(centre[i] - forward[i] * reach * multiple for i in range(3))
                unit = Pose(eye, float(yaw), pitch, 0.0, 1.0)
                try:
                    projected = [project(unit, point, (0, 0)) for point, _ in marks]
                except ValueError:
                    continue
                mid = (sum(x for x, _ in projected) / count, sum(y for _, y in projected) / count)
                spread = math.sqrt(sum((x - mid[0]) ** 2 + (y - mid[1]) ** 2 for x, y in projected) / count)
                focal = seen_spread / spread if spread > 1e-9 and seen_spread > 0 else float(size[1])
                starts.append([eye[0], eye[1], eye[2], float(yaw), pitch, 0.0, math.log(focal)])
    return starts


def solve_pose(marks: Sequence[Mark], size: tuple[int, int]) -> PoseFit:
    """The camera that best puts each marked point on its pixel."""
    if len(marks) < MIN_POINTS:
        raise ValueError(f"at least {MIN_POINTS} marked points are needed to work out the camera "
                         f"(got {len(marks)}); mark corners spread over the whole build, not all in one plane")
    scouted = sorted((_levenberg_marquardt(start, marks, size, SCOUT_STEPS) for start in _starts(marks, size)),
                     key=lambda result: result[1])
    finals = [_levenberg_marquardt(params, marks, size, FINAL_STEPS) for params, _ in scouted[:FINALISTS]]
    params, _ = min(finals, key=lambda result: result[1])
    residual = _residuals(params, marks, size)
    misses = tuple(math.hypot(residual[i], residual[i + 1]) for i in range(0, len(residual), 2))
    return PoseFit(_tidy(_pose(params)), math.sqrt(sum(m * m for m in misses) / len(misses)), misses)


def _tidy(pose: Pose) -> Pose:
    """The same camera with angles in the game's ranges: pitch -90..90, yaw and roll -180..180."""
    yaw, pitch, roll = pose.yaw, (pose.pitch + 180) % 360 - 180, pose.roll
    if abs(pitch) > 90:  # looking past straight up or down is turning round and turning over
        pitch, yaw, roll = math.copysign(180, pitch) - pitch, yaw + 180, roll + 180
    return Pose(pose.eye, (yaw + 180) % 360 - 180, pitch, (roll + 180) % 360 - 180, pose.focal)


def flatness(points: Sequence[Vec]) -> float:
    """How far (blocks) the points stand out of the plane that fits them best: near 0 when they all
    lie in one plane (one face, or two upright lines), where several cameras fit equally well."""
    if len(points) < 4:
        return 0.0
    best = math.inf
    for i, a in enumerate(points):
        for j in range(i + 1, len(points)):
            for k in range(j + 1, len(points)):
                b, c = points[j], points[k]
                normal = _cross(tuple(b[n] - a[n] for n in range(3)), tuple(c[n] - a[n] for n in range(3)))
                length = math.sqrt(_dot(normal, normal))
                if length < 1e-9:
                    continue
                apart = max(abs(_dot(normal, tuple(p[n] - a[n] for n in range(3)))) / length for p in points)
                best = min(best, apart)
    return 0.0 if best == math.inf else best


def _numbers(entry: object, key: str, count: int, index: int) -> tuple[float, ...]:
    value = entry.get(key) if isinstance(entry, dict) else None
    if (not isinstance(value, list) or len(value) != count
            or not all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
                       for n in value)):
        raise ValueError(f"point {index + 1}: '{key}' must be a list of {count} finite numbers")
    return tuple(float(n) for n in value)


def load_points(path: str | Path) -> list[Mark]:
    """Read ``{"points": [{"at": [x, y, z], "pixel": [u, v]}, ...]}``; pixels are in the picture
    as saved (full size), measured from its top-left corner."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot read the points file {path}: {error}") from error
    entries = data.get("points") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError("the points file needs a 'points' list")
    if len(entries) > MAX_POINTS:
        raise ValueError(f"the points file has {len(entries)} points; {MAX_POINTS} at most (8-15 well spread "
                         "marks are plenty)")
    marks = [(_numbers(entry, "at", 3, i), _numbers(entry, "pixel", 2, i)) for i, entry in enumerate(entries)]
    seen: dict[tuple[float, ...], int] = {}
    for i, (at, _) in enumerate(marks):
        if at in seen:
            raise ValueError(f"points {seen[at] + 1} and {i + 1} mark the same blueprint point")
        seen[at] = i
    return marks
