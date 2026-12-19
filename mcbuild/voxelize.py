"""Turn a 3D model (a triangle mesh) into a blueprint.

1. **Upright and square.** ``up`` says which of the model's own axes points up. A model of a
   Minecraft build is mostly flat faces looking along three square directions, so the model is then
   turned about the up axis (and tipped a few degrees if it leans) until those faces look along the
   grid. Curved models (statues, terrain) have too few flat faces and are left as they are.
2. **Block size.** One size is given: the height, width or depth in blocks, or model units per
   block. For a blocky model it is then fine-tuned, with where the block edges fall, until the flat
   faces sit on block edges: every face votes for an edge spacing and position (a comb fit).
3. **Inside or outside**, at half-block resolution. The centre of every half-block cell is tested by
   rays along x, y and z that count surface crossings with their direction (winding), so parts that
   overlap still count as solid. A ray that enters more often than it leaves went through a hole or
   a one-sided face (a flag, a leaf): counted from both ends it then disagrees, and it abstains only
   along the stretch where the two counts disagree. Upward rays may start inside, since scans and
   AI models have no underside (the ground closes them). A cell is solid when most voting rays say
   so.
4. **Shapes.** A block's eight half-block cells give its shape: all of them a full block, the four
   lower or upper ones a slab, six in a step a stair facing its raised side. Anything smaller than
   half a block (fences, lanterns, trapdoors, panes) cannot be told apart and becomes air or a block.
5. **Shell and clean-up.** A slab that would leave a half-block slot against a full face, open to
   the side (a see-through line in game), becomes a full block. Small floating bits are dropped;
   blocks buried inside the build are removed (a block stays when one of its 26 neighbours is air),
   keeping the bottom layer as a floor.
6. **Blocks.** The surface is sampled for colour (texture, vertex colours or material colour), kept
   apart by the way each face looks, since faces looking different ways are lit differently. A
   block is matched to the game's textures (as ``palette`` compares them) by how well one block
   explains all its faces at once, each at its own brightness: a dim ceiling of light wood then
   cannot pass for dark wood. Logs and other blocks with an end texture show it only on the two
   faces along their axis, and showing it at all costs a little (log ends look like planks), so a
   plank wall is not read as log ends; the axis that fits best goes into the block state. The
   build's most used blocks are found from a sample of its blocks, and every block is then matched
   among those, so it is not speckled with look-alikes. Last, each block leans toward the blocks
   beside it: a block whose own faces barely prefer another block (a dim face of spruce that could
   pass for dark oak) takes its neighbours' block, while a clear odd one out (a lamp in a wall) stays.
"""

import math
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Sequence

from mcbuild.meshes import Mesh, MeshError, SurfaceColour
from mcbuild.palette import (SHADES, SHADE_PENALTY, USUAL_SHADE, Look, Swatch, _best_shades, _corrected, _distance,
                             _nearest_shade, look_of, match_samples)

Vec = tuple[float, float, float]
Matrix = tuple[Vec, Vec, Vec]  # rows
Pos = tuple[int, int, int]

IDENTITY: Matrix = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
# The turn that stands the model up: which of its own axes points up, mapped onto +y.
UP_TURNS: Mapping[str, Matrix] = {
    "+y": IDENTITY,
    "-y": ((1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, -1.0)),
    "+z": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0)),
    "-z": ((1.0, 0.0, 0.0), (0.0, 0.0, -1.0), (0.0, 1.0, 0.0)),
    "+x": ((0.0, 1.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "-x": ((0.0, -1.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
}
SIZE_KINDS = ("height", "width", "depth", "block")  # height: y, width: x, depth: z, block: units per block
SHAPE_MODES = ("stairs", "slabs", "full")
FLAT_ANGLE = 12.0        # degrees: a face this close to a grid direction counts as flat
SNAP_ANGLE = 25.0        # degrees: faces this close to a grid direction pull the model square
SQUARING_ROUNDS = 6
MAX_TILT = 20.0          # degrees: a model leaning more than this is not tipped (pass the right --up)
MIN_FLAT_SHARE = 0.3     # models with fewer flat faces than this are curved, not blocky
SIZE_SEARCH = 0.10       # the given size is fine-tuned within this share either way
COMB_BINS = 64           # face positions are binned this finely per block for the comb fit
EDGE_TOLERANCE = 0.1     # blocks: a flat face this close to a block edge sits on it
FIT_SLACK = 0.05         # blocks: the model may poke this far past a block edge without another layer
JITTER = (0.0123, 0.0217, 0.0311)  # half-cells: rays run just off the centres, never along model edges
OUT, IN, ABSTAIN = 0, 1, 2
COLOUR_STEP = 0.125      # blocks between colour samples on the surface (8 across a face)
COLOUR_INWARD = 0.05     # blocks: colour samples are taken this far inside the surface
MAX_SAMPLES = 64         # colour samples kept per block face direction
MIN_FACE_SAMPLES = 6     # a face direction with fewer samples than this is not used for matching
MAX_FACES = 3            # a block is matched on at most its three best-seen face directions
PALETTE_SAMPLE = 1500    # the build's main blocks are chosen from this many of its blocks
SHORTLIST = 16           # blocks scored in full per block, picked first by average colour alone
END_GRAIN = 2.0          # added (Lab units, per face) for explaining a face with a block's end texture
AGREE = 0.75             # added (Lab units) per face-touching neighbour made of another block
AGREE_ROUNDS = 3
# Blocks that turn to any axis; other blocks with a distinct top (grass, pumpkins) only stand upright.
TURNING_ENDS = ("_log", "_stem", "_pillar")
TURNING = ("basalt", "polished_basalt", "hay_block", "bone_block", "deepslate", "muddy_mangrove_roots",
           "bamboo_block", "stripped_bamboo_block", "ochre_froglight", "verdant_froglight", "pearlescent_froglight")
AXES = "xyz"
MAX_CELLS = 60_000_000   # half-block cells
MAX_SIDE = 256           # blocks per side (the blueprint limit)
SIX = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
TWENTY_SIX = tuple((dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1) if dx or dy or dz)
FULL, BOTTOM, TOP = "full", "bottom", "top"  # stairs are ("stairs", facing, half)
# Top-layer (or bottom-layer) cells of a step, as (dx, dz) pairs, and the side they raise.
STEP_SIDES = {frozenset({(0, 0), (1, 0)}): "north", frozenset({(0, 1), (1, 1)}): "south",
              frozenset({(0, 0), (0, 1)}): "west", frozenset({(1, 0), (1, 1)}): "east"}
DEFAULT_BLOCK = "minecraft:stone"


class VoxelizeError(ValueError):
    """Raised when a model cannot be turned into blocks with the settings given."""


# --- small vector helpers --------------------------------------------------------------------------


def _sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _apply(m: Matrix, v: Vec) -> Vec:
    return (_dot(m[0], v), _dot(m[1], v), _dot(m[2], v))


def _times(a: Matrix, b: Matrix) -> Matrix:
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)) for i in range(3))  # type: ignore[return-value]


def turn_about_up(degrees: float) -> Matrix:
    """Turns directions ``degrees`` clockwise seen from above (east toward south)."""
    t = math.radians(degrees)
    c, s = math.cos(t), math.sin(t)
    return ((c, 0.0, -s), (0.0, 1.0, 0.0), (s, 0.0, c))


def _rodrigues(w: Vec) -> Matrix:
    """The rotation by |w| radians about w."""
    angle = math.sqrt(_dot(w, w))
    if angle < 1e-15:
        return IDENTITY
    x, y, z = (c / angle for c in w)
    c, s, t = math.cos(angle), math.sin(angle), 1 - math.cos(angle)
    return ((t * x * x + c, t * x * y - s * z, t * x * z + s * y),
            (t * x * y + s * z, t * y * y + c, t * y * z - s * x),
            (t * x * z - s * y, t * y * z + s * x, t * z * z + c))


def _solve(a: list[list[float]], b: Vec) -> Vec:
    """Solve a 3x3 linear system (Cramer's rule); the matrix is kept well conditioned by the caller."""
    def det(m: Sequence[Sequence[float]]) -> float:
        return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
                + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    whole = det(a)
    if abs(whole) < 1e-18:
        return (0.0, 0.0, 0.0)
    out = []
    for column in range(3):
        m = [row[:] for row in a]
        for row in range(3):
            m[row][column] = b[row]
        out.append(det(m) / whole)
    return (out[0], out[1], out[2])


# --- settings and results --------------------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    size: tuple[str, float]        # ("height", 24): 24 blocks tall; ("block", 0.5): 0.5 model units per block
    up: str = "+y"
    align: bool = True             # square the model to the grid and fine-tune the size
    keep_size: bool = False        # use the size exactly as given (still square it and snap the edges)
    turn: float = 0.0              # extra turn about up, degrees clockwise seen from above
    shapes: str = "stairs"         # stairs, slabs or full
    solid: bool = False            # keep the inside filled instead of a one-block shell
    shell: int = 1                 # shell thickness in blocks
    min_island: int = 8            # floating pieces with fewer blocks than this are dropped
    max_blocks: int = 10           # the most different blocks the build may use
    block: str | None = None       # one block for everything (no colour matching)
    colour_cast: bool = False      # estimate and take out a colour cast in the model's colours


@dataclass(frozen=True)
class Placement:
    """How the model was laid on the grid: grid point = (rotation · model point - origin) / block_size."""

    rotation: Matrix
    block_size: float              # model units per block
    origin: Vec
    size: Pos                      # blocks along x, y, z
    asked_block_size: float        # what the size option asked for, before fine-tuning
    flat_share: float              # share of the surface facing along the grid
    grid_fit: float | None         # share of flat faces sitting on block edges (None: not lined up)
    tilt: float                    # degrees the model was tipped upright
    squared: float                 # degrees it was turned about up to square it
    aligned: bool


@dataclass
class Result:
    grid: dict[Pos, str]
    placement: Placement
    shape_counts: Counter = field(default_factory=Counter)  # full, slab, stairs
    inside_removed: int = 0
    islands_dropped: tuple[int, int] = (0, 0)               # pieces, blocks
    palette: list[tuple[str, int]] = field(default_factory=list)
    gains: tuple[float, float, float] = (1.0, 1.0, 1.0)
    coloured: bool = False
    notes: list[str] = field(default_factory=list)


# --- 1. upright and square -------------------------------------------------------------------------


def _faces(mesh: Mesh) -> list[tuple[Vec, float, Vec]]:
    """Each triangle's unit normal, area and centre, in model coordinates."""
    out = []
    for index in range(len(mesh.triangles)):
        a, b, c = mesh.corners(index)
        n = _cross(_sub(b, a), _sub(c, a))
        length = math.sqrt(_dot(n, n))
        if length > 1e-18:
            centre = ((a[0] + b[0] + c[0]) / 3, (a[1] + b[1] + c[1]) / 3, (a[2] + b[2] + c[2]) / 3)
            out.append(((n[0] / length, n[1] / length, n[2] / length), length / 2, centre))
    if not out:
        raise MeshError("the mesh has no triangles with any area")
    return out


def outward(mesh: Mesh) -> bool:
    """Whether the triangles wind so their normals point out (a positive enclosed volume)."""
    volume = 0.0
    for index in range(len(mesh.triangles)):
        a, b, c = mesh.corners(index)
        volume += _dot(a, _cross(b, c))
    return volume >= 0


def flipped(mesh: Mesh) -> Mesh:
    """The mesh with every triangle wound the other way."""
    return Mesh(mesh.positions, [(a, c, b) for a, b, c in mesh.triangles], mesh.uvs,
                [(t[0], t[2], t[1]) if t else None for t in mesh.triangle_uvs], mesh.colours,
                mesh.triangle_materials, mesh.materials)


def _flat_share(normals: Iterable[tuple[Vec, float]], rotation: Matrix) -> float:
    limit = math.cos(math.radians(FLAT_ANGLE))
    flat = total = 0.0
    for n, area in normals:
        m = _apply(rotation, n)
        total += area
        if max(abs(m[0]), abs(m[1]), abs(m[2])) >= limit:
            flat += area
    return flat / total if total else 0.0


def _wall_angle(normals: Sequence[tuple[Vec, float]]) -> float:
    """The angle (radians, -45..45 degrees) of the walls' directions about up, from the area-weighted
    average of four times each sideways normal's angle (so walls at right angles agree)."""
    c = s = 0.0
    for n, area in normals:
        side = n[0] * n[0] + n[2] * n[2]
        if side > 0.25:  # less than 60 degrees from level
            angle = 4 * math.atan2(n[2], n[0])
            c += area * side * math.cos(angle)
            s += area * side * math.sin(angle)
    return math.atan2(s, c) / 4 if (c or s) else 0.0


def square_up(normals: Sequence[tuple[Vec, float]], up: str = "+y", align: bool = True,
              turn: float = 0.0) -> tuple[Matrix, float, float, float, bool]:
    """The rotation standing the model up and squaring it to the grid. Returns the rotation, the
    share of flat faces, the tilt and squaring turn (degrees) and whether it was squared."""
    if up not in UP_TURNS:
        raise VoxelizeError(f"--up must be one of {', '.join(UP_TURNS)}")
    standing = UP_TURNS[up]
    extra = turn_about_up(turn)
    if not align:
        rotation = _times(extra, standing)
        return rotation, _flat_share(normals, rotation), 0.0, 0.0, False
    upright = [(_apply(standing, n), area) for n, area in normals]
    angle = _wall_angle(upright)
    turned = turn_about_up(-math.degrees(angle))  # brings the walls' angle to 0
    refine = IDENTITY
    snap = math.cos(math.radians(SNAP_ANGLE))
    total = sum(area for _, area in upright)
    for _ in range(SQUARING_ROUNDS):
        # Least squares for the small turn w that takes each nearly square normal onto its axis:
        # sum of area * (I - n n^T) w = sum of area * (n x axis).
        current = _times(refine, turned)
        a = [[1e-3 * total if i == j else 0.0 for j in range(3)] for i in range(3)]
        b = [0.0, 0.0, 0.0]
        for n0, area in upright:
            n = _apply(current, n0)
            k = max(range(3), key=lambda i: abs(n[i]))
            if abs(n[k]) < snap:
                continue
            axis = [0.0, 0.0, 0.0]
            axis[k] = 1.0 if n[k] > 0 else -1.0
            pull = _cross(n, (axis[0], axis[1], axis[2]))
            for i in range(3):
                b[i] += area * pull[i]
                for j in range(3):
                    a[i][j] += area * ((1.0 if i == j else 0.0) - n[i] * n[j])
        w = _solve(a, (b[0], b[1], b[2]))
        refine = _times(_rodrigues(w), refine)
        if math.sqrt(_dot(w, w)) < 1e-7:
            break
    tilt = math.degrees(math.acos(max(-1.0, min(1.0, refine[1][1]))))
    if tilt > MAX_TILT:
        refine, tilt = IDENTITY, 0.0
    squared_rotation = _times(refine, turned)
    flat = _flat_share(upright, squared_rotation)
    if flat < MIN_FLAT_SHARE:
        rotation = _times(extra, standing)
        return rotation, _flat_share(normals, rotation), 0.0, 0.0, False
    # The squaring turn as the angle the model's east direction moved about up.
    east = _apply(squared_rotation, (1.0, 0.0, 0.0))
    squared = math.degrees(math.atan2(east[2], east[0]))
    return _times(extra, _times(squared_rotation, standing)), flat, tilt, squared, True


# --- 2. block size and where the edges fall --------------------------------------------------------


def _comb(planes: Sequence[Mapping[int, float]], width: float, size: float) -> tuple[float, list[float]]:
    """How well face positions (binned ``width`` apart, by axis) line up with edges ``size`` apart:
    the area-weighted length of their average direction on a circle of circumference ``size``
    (1 = every face on an edge). Also returns each axis's edge position (0..size)."""
    score = total = 0.0
    phases = []
    for bins in planes:
        c = s = weight = 0.0
        for index, area in bins.items():
            angle = 2 * math.pi * index * width / size
            c += area * math.cos(angle)
            s += area * math.sin(angle)
            weight += area
        score += math.hypot(c, s)
        total += weight
        phases.append((math.atan2(s, c) / (2 * math.pi) * size) % size if weight else 0.0)
    return (score / total if total else 0.0), phases


def _face_planes(faces: Sequence[tuple[Vec, float, Vec]], rotation: Matrix, width: float) -> list[dict[int, float]]:
    """Flat faces' positions along their own axis, binned ``width`` apart, weighted by area."""
    limit = math.cos(math.radians(FLAT_ANGLE))
    planes: list[dict[int, float]] = [{}, {}, {}]
    for n, area, centre in faces:
        m = _apply(rotation, n)
        k = max(range(3), key=lambda i: abs(m[i]))
        if abs(m[k]) >= limit:
            index = round(_apply(rotation, centre)[k] / width)
            planes[k][index] = planes[k].get(index, 0.0) + area
    return planes


def best_block_size(planes: Sequence[Mapping[int, float]], width: float, guess: float, extent: float) -> float:
    """The block size near ``guess`` at which the flat faces best sit on block edges."""
    if extent <= 0:
        return guess
    step = guess * guess / (8 * extent)  # far faces move an eighth of a block per step
    low, high = guess * (1 - SIZE_SEARCH), guess * (1 + SIZE_SEARCH)
    count = min(4000, int((high - low) / step) + 1)
    sizes = [low + (high - low) * i / max(1, count - 1) for i in range(count)]
    scores = [_comb(planes, width, size)[0] for size in sizes]
    peaks = [i for i in range(len(sizes)) if (i == 0 or scores[i] >= scores[i - 1])
             and (i == len(sizes) - 1 or scores[i] >= scores[i + 1])]
    peaks = sorted(peaks, key=lambda i: -scores[i])[:3]
    best, best_score = guess, -1.0
    spacing = (high - low) / max(1, count - 1)
    for peak in peaks:
        for j in range(-8, 9):
            size = sizes[peak] + spacing * j / 8
            score = _comb(planes, width, size)[0]
            if score > best_score:
                best, best_score = size, score
    return best


def _on_edges(planes: Sequence[Mapping[int, float]], width: float, size: float, phases: Sequence[float]) -> float:
    near = total = 0.0
    for bins, phase in zip(planes, phases):
        for index, area in bins.items():
            offset = (index * width - phase) / size
            total += area
            if abs(offset - round(offset)) <= EDGE_TOLERANCE:
                near += area
    return near / total if total else 0.0


def place(mesh: Mesh, settings: Settings, faces: Sequence[tuple[Vec, float, Vec]] | None = None) -> Placement:
    """Stand the model up, square it and size it on the block grid."""
    kind, value = settings.size
    if kind not in SIZE_KINDS:
        raise VoxelizeError(f"the size must be one of {', '.join(SIZE_KINDS)}")
    if not (isinstance(value, (int, float)) and math.isfinite(value) and value > 0):
        raise VoxelizeError("the size must be a positive number")
    faces = faces if faces is not None else _faces(mesh)
    normals = [(n, area) for n, area, _ in faces]
    rotation, flat, tilt, squared, aligned = square_up(normals, settings.up, settings.align, settings.turn)
    used = sorted({i for triangle in mesh.triangles for i in triangle})
    points = [_apply(rotation, mesh.positions[i]) for i in used]
    lo = tuple(min(p[k] for p in points) for k in range(3))
    hi = tuple(max(p[k] for p in points) for k in range(3))
    if kind == "block":
        guess = float(value)
    else:
        axis = {"width": 0, "height": 1, "depth": 2}[kind]
        span = hi[axis] - lo[axis]
        if span <= 0:
            raise VoxelizeError(f"the model has no {kind}; give another size")
        guess = span / value
    size, grid_fit = guess, None
    phases = [lo[0], lo[1], lo[2]]
    if aligned:
        width = guess / COMB_BINS
        planes = _face_planes(faces, rotation, width)
        if not settings.keep_size:
            size = best_block_size(planes, width, guess, max(hi[k] - lo[k] for k in range(3)))
        _, phases = _comb(planes, width, size)
        grid_fit = _on_edges(planes, width, size, phases)
    origin = tuple(phases[k] + size * math.floor((lo[k] - phases[k]) / size + FIT_SLACK) for k in range(3))
    blocks = tuple(max(1, math.ceil((hi[k] - origin[k]) / size - FIT_SLACK)) for k in range(3))
    if max(blocks) > MAX_SIDE:
        raise VoxelizeError(f"at this size the build would be {blocks[0]}x{blocks[1]}x{blocks[2]} blocks; "
                            f"blueprints are limited to {MAX_SIDE} per side, so give a smaller size")
    return Placement(rotation, size, origin, blocks, guess, flat, grid_fit, tilt, squared, aligned)  # type: ignore[arg-type]


def to_grid(placement: Placement, point: Vec, scale: float = 1.0) -> Vec:
    """A model point in grid units (blocks, or half-blocks with ``scale`` 2)."""
    p = _apply(placement.rotation, point)
    f = scale / placement.block_size
    o = placement.origin
    return ((p[0] - o[0]) * f, (p[1] - o[1]) * f, (p[2] - o[2]) * f)


# --- 3. inside or outside --------------------------------------------------------------------------


def solid_cells(mesh: Mesh, placement: Placement) -> tuple[bytearray, tuple[int, int, int]]:
    """Which half-block cells are inside the model (1) or not (0), indexed (x * ny + y) * nz + z."""
    dims = (placement.size[0] * 2, placement.size[1] * 2, placement.size[2] * 2)
    nx, ny, nz = dims
    count = nx * ny * nz
    if count > MAX_CELLS:
        raise VoxelizeError(f"the build would need {count} cells; give a smaller size")
    half = [to_grid(placement, p, 2.0) for p in mesh.positions]
    strides = (ny * nz, nz, 1)
    votes = []
    for axis in range(3):
        u, v = [k for k in range(3) if k != axis]
        votes.append(_cast(mesh, half, axis, u, v, dims, strides))
    # Majority of the voting rays: each axis's state is 0 out, 1 in, 2 abstain; packed as a base-3
    # digit per cell (no carries: at most 26 per byte) and looked up in one table.
    packed = (int.from_bytes(votes[0], "little") + 3 * int.from_bytes(votes[1], "little")
              + 9 * int.from_bytes(votes[2], "little")).to_bytes(count, "little")
    table = bytearray(256)
    for code in range(27):
        states = (code % 3, code // 3 % 3, code // 9)
        table[code] = 1 if states.count(IN) > states.count(OUT) else 0
    return bytearray(packed.translate(bytes(table))), dims


def _cast(mesh: Mesh, half: Sequence[Vec], axis: int, u: int, v: int, dims: tuple[int, int, int],
          strides: tuple[int, int, int]) -> bytearray:
    """Rays along ``axis`` through every cell column; returns each cell's vote."""
    nu, nv, na = dims[u], dims[v], dims[axis]
    ju, jv = JITTER[u], JITTER[v]
    # (u, v, axis) is (y, z, x), (x, z, y) or (x, y, z): only the middle one is not a cyclic order,
    # so there the projected area's sign is the opposite of the normal's component along the axis.
    handed = -1 if axis == 1 else 1
    hits: dict[int, list[tuple[float, int]]] = {}
    for i, j, k in mesh.triangles:
        a, b, c = half[i], half[j], half[k]
        au, av, bu, bv, cu, cv = a[u], a[v], b[u], b[v], c[u], c[v]
        d = (bu - au) * (cv - av) - (cu - au) * (bv - av)  # twice the projected area, signed
        if abs(d) < 1e-12:
            continue  # seen edge-on along this axis
        # Moving along +axis, the ray enters where the outward normal points against it.
        sign = -1 if d * handed > 0 else 1
        u0 = max(0, math.ceil(min(au, bu, cu) - 0.5 - ju))
        u1 = min(nu - 1, math.floor(max(au, bu, cu) - 0.5 - ju))
        v0 = max(0, math.ceil(min(av, bv, cv) - 0.5 - jv))
        v1 = min(nv - 1, math.floor(max(av, bv, cv) - 0.5 - jv))
        if u0 > u1 or v0 > v1:
            continue
        aa, ba, ca = a[axis], b[axis], c[axis]
        for iu in range(u0, u1 + 1):
            pu = iu + 0.5 + ju - au
            for iv in range(v0, v1 + 1):
                pv = iv + 0.5 + jv - av
                l1 = (pu * (cv - av) - (cu - au) * pv) / d
                l2 = ((bu - au) * pv - pu * (bv - av)) / d
                if l1 >= 0 and l2 >= 0 and l1 + l2 <= 1:
                    hits.setdefault(iu * nv + iv, []).append((aa + l1 * (ba - aa) + l2 * (ca - aa), sign))
    state = bytearray(dims[0] * dims[1] * dims[2])
    step = strides[axis]
    for key, crossings in hits.items():
        iu, iv = divmod(key, nv)
        base = iu * strides[u] + iv * strides[v]
        total = sum(s for _, s in crossings)
        crossings.sort()
        # An upward ray whose first crossing leaves the model started inside: a scan with no
        # underside, closed by the ground.
        if axis == 1 and total < 0 and crossings[0][1] < 0:
            winding, start = -total, 0.0
            for position, sign in crossings:
                winding += sign
                if winding <= 0 and start is not None:
                    _fill(state, base, step, na, start, position, IN)
                    start = None
                elif winding > 0 and start is None:
                    start = position
            if start is not None:
                _fill(state, base, step, na, start, float(na), IN)
            continue
        # Counted from the start (forward) and from the end (backward = forward - total), the two
        # agree everywhere on a closed surface; where they disagree a hole or one-sided face lies
        # somewhere along the ray, and the ray abstains there.
        forward, previous = 0, 0.0
        for position, sign in [*crossings, (float(na), 0)]:
            backward = forward - total
            if forward > 0 and backward > 0:
                _fill(state, base, step, na, previous, position, IN)
            elif (forward > 0) != (backward > 0):
                _fill(state, base, step, na, previous, position, ABSTAIN)
            forward += sign
            previous = position
    return state


def _fill(state: bytearray, base: int, step: int, count: int, start: float, end: float, value: int) -> None:
    """Set the cells whose centres (i + 0.5) lie between ``start`` and ``end`` along one ray."""
    first = 0 if start <= 0.0 else max(0, math.floor(start - 0.5) + 1)
    last = min(count - 1, math.ceil(end - 0.5) - 1)
    if first <= last:
        state[base + first * step:base + (last + 1) * step:step] = bytes([value]) * (last - first + 1)


# --- 4. shapes -------------------------------------------------------------------------------------


def classify(cells: bytearray, dims: tuple[int, int, int], mode: str = "stairs") -> dict[Pos, object]:
    """Each block's shape from its eight half-block cells: FULL, BOTTOM or TOP (slabs), or
    ("stairs", facing, half). Blocks that are mostly empty are left out."""
    if mode not in SHAPE_MODES:
        raise VoxelizeError(f"--shapes must be one of {', '.join(SHAPE_MODES)}")
    nx, ny, nz = dims
    shapes: dict[Pos, object] = {}
    for bx in range(nx // 2):
        for by in range(ny // 2):
            for bz in range(nz // 2):
                lower, upper = set(), set()
                for dx in (0, 1):
                    for dz in (0, 1):
                        x, z = 2 * bx + dx, 2 * bz + dz
                        if cells[(x * ny + 2 * by) * nz + z]:
                            lower.add((dx, dz))
                        if cells[(x * ny + 2 * by + 1) * nz + z]:
                            upper.add((dx, dz))
                shape = block_shape(lower, upper, mode)
                if shape is not None:
                    shapes[(bx, by, bz)] = shape
    return shapes


def block_shape(lower: set, upper: set, mode: str = "stairs") -> object:
    """The shape for a block whose lower and upper half-block layers have these (dx, dz) cells."""
    b, t = len(lower), len(upper)
    if b + t == 0:
        return None
    if mode == "full":
        return FULL if b + t >= 4 else None
    if b >= 3 and t >= 3:
        return FULL
    if b >= 3 and t <= 1:
        return BOTTOM
    if t >= 3 and b <= 1:
        return TOP
    if b >= 3 and t == 2:  # a step up
        side = STEP_SIDES.get(frozenset(upper))
        return ("stairs", side, "bottom") if side and mode == "stairs" else FULL
    if t >= 3 and b == 2:  # an upside-down step
        side = STEP_SIDES.get(frozenset(lower))
        return ("stairs", side, "top") if side and mode == "stairs" else FULL
    return FULL if b + t >= 4 else None  # half-thick walls (a surface with no inside) count as blocks


# --- 5. clean-up and shell -------------------------------------------------------------------------


def _full_top(shape: object) -> bool:
    return shape in (FULL, TOP) or (isinstance(shape, tuple) and shape[2] == "top")


def _full_bottom(shape: object) -> bool:
    return shape in (FULL, BOTTOM) or (isinstance(shape, tuple) and shape[2] == "bottom")


def close_slots(shapes: dict[Pos, object]) -> int:
    """Turn slabs that leave a half-block slot against a full face (a top slab on a full top, a bottom
    slab under a full bottom) into full blocks when the slot is open to a side, as ``check`` asks.
    Returns how many changed."""
    changed = 0
    pending = [pos for pos, shape in shapes.items() if shape in (TOP, BOTTOM)]
    while pending:
        again = []
        for pos in pending:
            shape = shapes.get(pos)
            if shape not in (TOP, BOTTOM):
                continue
            x, y, z = pos
            other = shapes.get((x, y - 1, z) if shape == TOP else (x, y + 1, z))
            if other is None or not (_full_top(other) if shape == TOP else _full_bottom(other)):
                continue
            # The slot is open where a side neighbour leaves the same half empty: air, or a slab of this kind.
            if any(shapes.get((x + dx, y, z + dz)) in (None, shape) for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))):
                shapes[pos] = FULL
                changed += 1
                again += [(x, y + 1, z), (x, y - 1, z), (x + 1, y, z), (x - 1, y, z), (x, y, z + 1), (x, y, z - 1)]
        pending = again
    return changed


def drop_islands(shapes: dict[Pos, object], min_blocks: int) -> tuple[dict[Pos, object], int, int]:
    """Without the floating pieces (joined by any face, edge or corner) smaller than ``min_blocks``;
    the biggest piece always stays. Returns the shapes, pieces dropped and blocks dropped."""
    seen: set[Pos] = set()
    pieces: list[list[Pos]] = []
    for start in shapes:
        if start in seen:
            continue
        seen.add(start)
        piece, queue = [], deque([start])
        while queue:
            pos = queue.popleft()
            piece.append(pos)
            for dx, dy, dz in TWENTY_SIX:
                near = (pos[0] + dx, pos[1] + dy, pos[2] + dz)
                if near in shapes and near not in seen:
                    seen.add(near)
                    queue.append(near)
        pieces.append(piece)
    if len(pieces) <= 1:
        return shapes, 0, 0
    biggest = max(len(piece) for piece in pieces)
    dropped = [piece for piece in pieces if len(piece) < min_blocks and len(piece) < biggest]
    gone = {pos for piece in dropped for pos in piece}
    return {pos: s for pos, s in shapes.items() if pos not in gone}, len(dropped), len(gone)


def shell(shapes: dict[Pos, object], thickness: int = 1) -> dict[Pos, object]:
    """Only the blocks within ``thickness`` blocks of air (counting edges and corners), shaped blocks,
    and the bottom layer (a floor). Below the build is ground, not air."""
    if thickness < 1:
        raise VoxelizeError("--shell must be at least 1")

    def solid(pos: Pos) -> bool:
        return pos[1] < 0 or pos in shapes

    near = {pos for pos in shapes if any(not solid((pos[0] + dx, pos[1] + dy, pos[2] + dz))
                                         for dx, dy, dz in TWENTY_SIX)}
    frontier = set(near)
    for _ in range(thickness - 1):
        frontier = {(p[0] + dx, p[1] + dy, p[2] + dz) for p in frontier for dx, dy, dz in TWENTY_SIX} & shapes.keys()
        frontier -= near
        near |= frontier
    return {pos: s for pos, s in shapes.items() if pos in near or s != FULL or pos[1] == 0}


# --- 6. colours and blocks -------------------------------------------------------------------------


def colour_samples(mesh: Mesh, placement: Placement, keep: Iterable[Pos]) -> dict[Pos, list[tuple[int, list[Vec]]]]:
    """Linear colours read off the surface, by the block they lie in (just inside the surface) and
    by the direction the face looks (0..5: -x, +x, -y, +y, -z, +z), best-seen directions first: faces
    looking different ways are lit differently, and mixing their brightness would read as a grainier
    texture than the block has."""
    wanted = set(keep)
    reader = SurfaceColour(mesh)
    if not reader.has_colour:
        return {}
    points = [to_grid(placement, p) for p in mesh.positions]
    samples: dict[tuple[Pos, int], list[Vec]] = {}
    seen: Counter = Counter()
    carry = 0.0
    per_area = 2 / (COLOUR_STEP * COLOUR_STEP)  # k*k samples cover about half of k*k squares of side step

    def add(index: int, u: float, v: float, a: Vec, e1: Vec, e2: Vec, n: Vec, facing: int, level: int) -> None:
        p = (a[0] + u * e1[0] + v * e2[0] - n[0], a[1] + u * e1[1] + v * e2[1] - n[1],
             a[2] + u * e1[2] + v * e2[2] - n[2])
        pos = (math.floor(p[0]), math.floor(p[1]), math.floor(p[2]))
        if pos not in wanted:
            return
        colour = reader.at(index, u, v, level)
        if colour is None:
            return
        key = (pos, facing)
        seen[key] += 1
        bucket = samples.setdefault(key, [])
        if len(bucket) < MAX_SAMPLES:
            bucket.append(colour)
        else:  # keep an even spread of everything seen (reservoir sampling, repeatable)
            slot = (seen[key] * 2654435761) % 4294967296 % seen[key]
            if slot < MAX_SAMPLES:
                bucket[slot] = colour

    for index, (i, j, k) in enumerate(mesh.triangles):
        a, b, c = points[i], points[j], points[k]
        e1, e2 = _sub(b, a), _sub(c, a)
        n = _cross(e1, e2)
        length = math.sqrt(_dot(n, n))
        if length < 1e-12:
            continue
        inward = (n[0] / length * COLOUR_INWARD, n[1] / length * COLOUR_INWARD, n[2] / length * COLOUR_INWARD)
        axis = max(range(3), key=lambda i: abs(n[i]))
        facing = 2 * axis + (n[axis] > 0)  # which of the six directions the face looks
        level = reader.level(index, length / 2, COLOUR_STEP)
        longest = max(math.sqrt(_dot(e1, e1)), math.sqrt(_dot(e2, e2)), math.sqrt(_dot(_sub(c, b), _sub(c, b))))
        steps = max(1, math.ceil(longest / COLOUR_STEP))
        if steps == 1:  # a small triangle: sampled in turn with others so tiny ones are not over-counted
            carry += length / 2 * per_area
            if carry < 1:
                continue
            carry -= 1
        for row in range(steps):
            for col in range(steps - row):
                add(index, (row + 1 / 3) / steps, (col + 1 / 3) / steps, a, e1, e2, inward, facing, level)
                if row + col < steps - 1:
                    add(index, (row + 2 / 3) / steps, (col + 2 / 3) / steps, a, e1, e2, inward, facing, level)
    faces: dict[Pos, list[tuple[int, int]]] = {}
    for (pos, facing), count in seen.items():
        faces.setdefault(pos, []).append((count, facing))
    out: dict[Pos, list[tuple[int, list[Vec]]]] = {}
    for pos, counted in faces.items():
        counted.sort(reverse=True)
        kept = [(facing, samples[(pos, facing)]) for count, facing in counted[:MAX_FACES] if count >= MIN_FACE_SAMPLES]
        out[pos] = kept or [(counted[0][1], samples[(pos, counted[0][1])])]
    return out


def shaped_id(block: str, kind: str, known: set[str] | None) -> str | None:
    """The stairs or slab cut from a full block ('stone_bricks' -> 'stone_brick_stairs'), or None
    when the game has none. ``known`` holds the game's block names (plain for vanilla); without it
    the most likely name is assumed to exist."""
    namespace, _, name = block.rpartition(":")
    namespace = namespace or "minecraft"
    stems = [name] + [name[:-len(end)] for end in ("_planks", "_block", "s") if name.endswith(end) and len(name) > len(end)]
    if known is None:
        return f"{namespace}:{stems[-1]}_{kind}"
    for stem in stems:
        candidate = f"{stem}_{kind}"
        if (candidate if namespace == "minecraft" else f"{namespace}:{candidate}") in known:
            return f"{namespace}:{candidate}"
    return None


def _state(block: str, shape: object, known: set[str] | None) -> str | None:
    if shape == FULL:
        return block
    if shape in (BOTTOM, TOP):
        slab = shaped_id(block, "slab", known)
        return f"{slab}[type={shape}]" if slab else None
    _, facing, half = shape  # type: ignore[misc]
    stairs = shaped_id(block, "stairs", known)
    return f"{stairs}[facing={facing},half={half}]" if stairs else None


def _kind(shape: object) -> str:
    return "full" if shape == FULL else "slab" if shape in (BOTTOM, TOP) else "stairs"


def _short(block: str) -> str:
    return block.removeprefix("minecraft:")


@dataclass(frozen=True)
class Candidate:
    """A block's swatches for matching: its end (top) and side textures, and whether it turns."""

    block: str
    tops: tuple[Swatch, ...]
    sides: tuple[Swatch, ...]
    turns: bool

    @property
    def directional(self) -> bool:
        return bool(self.tops) and bool(self.sides) and {s.texture for s in self.tops} != {s.texture for s in self.sides}


def turns(block: str) -> bool:
    """Whether the block can lie along any axis (logs, pillars, basalt...)."""
    name = block.rpartition(":")[2]
    return name.endswith(TURNING_ENDS) or name in TURNING


def candidates_of(library: Sequence[Swatch]) -> dict[str, Candidate]:
    grouped: dict[str, list[Swatch]] = {}
    for swatch in library:
        grouped.setdefault(swatch.block, []).append(swatch)
    return {block: Candidate(block, tuple(s for s in swatches if s.face == "top"),
                             tuple(s for s in swatches if s.face != "top"), turns(block))
            for block, swatches in grouped.items()}


def _face_distance(look: Look, swatches: Sequence[Swatch]) -> float:
    return min(_distance(look, swatch.looks[i], SHADES[i]) for swatch in swatches for i in _best_shades(look, swatch))


def _rough_distance(look: Look, swatches: Sequence[Swatch]) -> float:
    """Average colour only, at the brightness that matches best: a cheap first cut."""
    best = math.inf
    for swatch in swatches:
        i = _nearest_shade(look, swatch)
        lab = swatch.looks[i].lab
        best = min(best, math.dist(look.lab, lab) + SHADE_PENALTY * abs(math.log(SHADES[i] / USUAL_SHADE)))
    return best


Face = tuple[int, Look, float]  # the axis the face looks along (0 x, 1 y, 2 z), its look, its weight


def score_block(faces: Sequence[Face], candidate: Candidate) -> tuple[float, int | None]:
    """How badly the candidate explains the faces (lower is better), and the axis it lies along
    (None for blocks without one). An end texture shows only on the faces along the block's axis."""
    total = sum(weight for _, _, weight in faces)
    if not candidate.directional:
        swatches = candidate.tops + candidate.sides
        return sum(w * _face_distance(look, swatches) for _, look, w in faces) / total, None
    best, best_axis = math.inf, 1
    for axis in ((0, 1, 2) if candidate.turns else (1,)):
        score = 0.0
        for face_axis, look, weight in faces:
            if face_axis == axis:
                score += weight * (_face_distance(look, candidate.tops) + END_GRAIN)
            else:
                score += weight * _face_distance(look, candidate.sides)
        if score < best:
            best, best_axis = score, axis
    return best / total, (best_axis if candidate.turns else None)


def block_scores(faces: Sequence[Face], candidates: Mapping[str, Candidate],
                 shortlist: int = SHORTLIST) -> dict[str, tuple[float, int | None]]:
    """How badly each candidate (the ``shortlist`` closest by average colour, when there are more)
    explains every face at once, each face at its own brightness, and the axis it would lie along."""
    names = list(candidates)
    if len(names) > shortlist:
        def rough(name: str) -> float:
            swatches = candidates[name].tops + candidates[name].sides
            return sum(w * _rough_distance(look, swatches) for _, look, w in faces)
        names = sorted(names, key=rough)[:shortlist]
    return {name: score_block(faces, candidates[name]) for name in names}


def match_block(faces: Sequence[Face], candidates: Mapping[str, Candidate],
                shortlist: int = SHORTLIST) -> tuple[str, int | None]:
    """The block (and its axis) whose textures best explain every face at once."""
    scores = block_scores(faces, candidates, shortlist)
    name = min(scores, key=lambda n: scores[n][0])
    return name, scores[name][1]


def agree(scores: Mapping[Pos, Mapping[str, tuple[float, int | None]]], rounds: int = AGREE_ROUNDS,
          weight: float = AGREE) -> dict[Pos, str]:
    """Each block's choice when it also pays ``weight`` for every face-touching neighbour made of a
    different block (a few rounds of iterated conditional modes)."""
    chosen = {pos: min(options, key=lambda n: options[n][0]) for pos, options in scores.items()}
    for _ in range(rounds):
        changed = 0
        for pos, options in scores.items():
            around = [chosen[n] for n in ((pos[0] + dx, pos[1] + dy, pos[2] + dz) for dx, dy, dz in SIX) if n in chosen]
            best = min(options, key=lambda n: options[n][0] + weight * sum(1 for other in around if other != n))
            if best != chosen[pos]:
                chosen[pos] = best
                changed += 1
        if not changed:
            break
    return chosen


def choose_blocks(shapes: Mapping[Pos, object], samples: Mapping[Pos, Sequence[tuple[int, Sequence[Vec]]]],
                  library: Sequence[Swatch], max_blocks: int, known: set[str] | None,
                  colour_cast: bool = False) -> tuple[dict[Pos, str], list[tuple[str, int]],
                                                      tuple[float, float, float], list[str]]:
    """A block for every shape. The build's ``max_blocks`` most used blocks are found by matching a
    sample of its blocks against the whole library; then every block is matched among those, slabs
    and stairs among the blocks that come in that shape. Blocks with no colour samples (hidden ones)
    take the most common block around them. ``colour_cast`` estimates and takes out a colour cast
    first (as ``palette`` does for screenshots); for models it is off, since it assumes grey stone."""
    if max_blocks < 1:
        raise VoxelizeError("--max-blocks must be at least 1")
    notes: list[str] = []
    seen = [pos for pos in shapes if samples.get(pos)]
    if not seen:
        raise VoxelizeError("no colour could be read off the model's surface")
    gains = (1.0, 1.0, 1.0)
    if colour_cast:
        _, gains = match_samples([samples[pos][0][1] for pos in seen], library)
    faces = {pos: [(facing // 2, look_of(_corrected(colours, gains)), float(len(colours)))
                   for facing, colours in samples[pos]] for pos in seen}
    everything = candidates_of(library)
    step = max(1, len(seen) // PALETTE_SAMPLE)
    usage = Counter(match_block(faces[pos], everything)[0] for pos in seen[::step])
    palette = [block for block, _ in usage.most_common(max_blocks)]
    pools: dict[str, dict[str, Candidate]] = {"full": {block: everything[block] for block in palette}}
    for kind in ("slab", "stairs"):
        able = {block: everything[block] for block in palette if shaped_id(block, kind, known)}
        if not able and any(_kind(shape) == kind for shape in shapes.values()):
            able = {block: c for block, c in everything.items() if shaped_id(block, kind, known)}
            notes.append(f"none of the main blocks comes as {kind}s; the closest that does is used"
                         if able else f"no block to match comes as {kind}; those are full blocks")
        pools[kind] = able
    full_scores = {pos: block_scores(faces[pos], pools["full"]) for pos in seen}
    material = agree(full_scores)
    shaped_scores = {pos: block_scores(faces[pos], pools[_kind(shapes[pos])]) for pos in seen
                     if _kind(shapes[pos]) != "full" and pools[_kind(shapes[pos])]}
    shaped = agree(shaped_scores) if shaped_scores else {}
    grid: dict[Pos, str] = {}
    for pos in seen:
        block = shaped.get(pos, material[pos])
        axis = (shaped_scores[pos] if pos in shaped else full_scores[pos])[block][1]
        state = _state(block, shapes[pos], known) or material[pos]
        if axis is not None and state == block:
            state = f"{block}[axis={AXES[axis]}]"
        grid[pos] = state
    _fill_hidden(shapes, grid, material, known)
    counts = Counter(_short(material[pos]) for pos in shapes if pos in material)
    return grid, counts.most_common(), gains, notes


def _fill_hidden(shapes: Mapping[Pos, object], grid: dict[Pos, str], material: dict[Pos, str],
                 known: set[str] | None) -> None:
    """Blocks with no colour of their own take the most common block of their neighbours, spreading
    inward from the coloured surface."""
    frontier = [pos for pos in shapes if pos not in grid]
    while frontier:
        assigned: dict[Pos, str] = {}
        for pos in frontier:
            around = Counter(material[n] for n in ((pos[0] + dx, pos[1] + dy, pos[2] + dz) for dx, dy, dz in TWENTY_SIX)
                             if n in material)
            if around:
                assigned[pos] = around.most_common(1)[0][0]
        if not assigned:  # pieces with no coloured block at all
            fallback = Counter(material.values()).most_common(1)[0][0] if material else DEFAULT_BLOCK
            assigned = {pos: fallback for pos in frontier}
        for pos, block in assigned.items():
            material[pos] = block
            grid[pos] = _state(block, shapes[pos], known) or block
        frontier = [pos for pos in frontier if pos not in assigned]


def one_block(shapes: Mapping[Pos, object], block: str, known: set[str] | None) -> tuple[dict[Pos, str], list[str]]:
    """Every shape in one block (and its slabs and stairs where it has them)."""
    grid, missing = {}, set()
    for pos, shape in shapes.items():
        state = _state(block, shape, known)
        if state is None:
            missing.add(_kind(shape))
        grid[pos] = state or block
    notes = [f"{_short(block)} has no {kind}, so those are full blocks" for kind in sorted(missing)]
    return grid, notes


# --- the whole job ---------------------------------------------------------------------------------


def voxelize(mesh: Mesh, settings: Settings, library: Sequence[Swatch] | None = None,
             known: set[str] | None = None) -> Result:
    """Turn the mesh into blocks. ``library`` is the palette to match colours against (needed unless
    ``settings.block`` is given); ``known`` holds the game's block names, to find slab and stair ids."""
    notes: list[str] = []
    if not outward(mesh):
        mesh = flipped(mesh)
        notes.append("the model's faces were wound inside out; they were turned the right way")
    placement = place(mesh, settings)
    cells, dims = solid_cells(mesh, placement)
    shapes = classify(cells, dims, settings.shapes)
    if not shapes:
        raise VoxelizeError("no block came out solid; the size may be too small or the model has no inside "
                            "(an open sheet)")
    closed = close_slots(shapes)
    if closed:
        notes.append(f"{closed} slab(s) that would leave a see-through half-block slot are full blocks")
    shapes, pieces, dropped = drop_islands(shapes, settings.min_island)
    before = len(shapes)
    if not settings.solid:
        shapes = shell(shapes, settings.shell)
    result = Result({}, placement, Counter(_kind(s) for s in shapes.values()), before - len(shapes),
                    (pieces, dropped), notes=notes)
    reader = SurfaceColour(mesh)
    if settings.block is not None or not reader.has_colour:
        block = settings.block or DEFAULT_BLOCK
        if settings.block is None:
            notes.append(f"the model has no colours, so every block is {_short(block)} (choose one with --block)")
        result.grid, more = one_block(shapes, block, known)
        notes.extend(more)
        result.palette = [(_short(block), len(shapes))]
        result.shape_counts = shape_counts(result.grid)
        return result
    if not library:
        raise VoxelizeError("no block textures to match colours against; run 'mcbuild textures' once, "
                            "or give one block with --block")
    samples = colour_samples(mesh, placement, shapes)
    result.grid, result.palette, result.gains, more = choose_blocks(shapes, samples, library, settings.max_blocks,
                                                                    known, settings.colour_cast)
    result.coloured = True
    notes.extend(more)
    result.shape_counts = shape_counts(result.grid)
    return result


def shape_counts(grid: Mapping[Pos, str]) -> Counter:
    """How many full blocks, slabs and stairs a grid holds."""
    counts: Counter = Counter()
    for block in grid.values():
        name = block.split("[", 1)[0]
        counts["stairs" if name.endswith("_stairs") else "slab" if name.endswith("_slab") else "full"] += 1
    return counts
