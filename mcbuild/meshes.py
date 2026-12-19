"""Triangle meshes: read Wavefront OBJ files (with their MTL colours and textures), write them, and
turn a blueprint into one.

OBJ is the hand-over format between Blender and ``voxelize``: Blender opens whatever the model was
saved as (glTF, FBX, PLY, STL, .blend...) and writes it as OBJ, and this module reads that. A
blueprint can also be written as a mesh (the game's own block models and textures), to open it in
Blender beside the model it was copied from, or to test ``voxelize`` on a build whose blocks are
known.

Colours are kept in linear light, as the palette matcher wants them. OBJ vertex colours and texture
images hold sRGB values; MTL ``Kd`` colours are linear (as Blender reads and writes them).
"""

import math
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping, Sequence

from PIL import Image

from mcbuild.assets import BlockModels
from mcbuild.blocks import is_air
from mcbuild.palette import LINEAR
from mcbuild.quads import NORMALS
from mcbuild.render3d import _Blocks, _Painter
from mcbuild.states import resolve_states
from mcbuild.textures import TextureSet, tint_for

Vec = tuple[float, float, float]
UV = tuple[float, float]
Pos = tuple[int, int, int]

MAX_TRIANGLES = 6_000_000
MAX_TEXTURE_SIDE = 2048     # bigger textures are shrunk on reading; block-sized colour averages do not need more
DEFAULT_COLOUR: Vec = (0.8, 0.8, 0.8)  # Blender's default material colour
OPAQUE_ALPHA = 128          # texture pixels less opaque than this are holes (leaf and glass cut-outs)
ATLAS_TILE = 16
ATLAS_PAD = 1               # pixels of repeated edge around each atlas tile, so filtering never bleeds
# map_Kd options and how many values each takes; whatever follows them is the file name.
MAP_OPTIONS = {"-blendu": 1, "-blendv": 1, "-bm": 1, "-boost": 1, "-cc": 1, "-clamp": 1, "-imfchan": 1,
               "-mm": 2, "-o": 3, "-s": 3, "-t": 3, "-texres": 1}
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")


class MeshError(ValueError):
    """Raised when a model file cannot be read as a mesh."""


@dataclass
class Material:
    name: str
    colour: Vec = DEFAULT_COLOUR          # linear RGB (the MTL's Kd)
    image: Image.Image | None = None      # the base colour texture (map_Kd), RGBA


@dataclass
class Mesh:
    positions: list[Vec] = field(default_factory=list)
    triangles: list[tuple[int, int, int]] = field(default_factory=list)   # indices into positions
    uvs: list[UV] = field(default_factory=list)
    triangle_uvs: list[tuple[int, int, int] | None] = field(default_factory=list)  # per triangle, when any
    colours: list[Vec] = field(default_factory=list)   # per vertex, linear; empty when the file has none
    triangle_materials: list[int] = field(default_factory=list)  # index into materials, -1 for none
    materials: list[Material] = field(default_factory=list)

    @property
    def textured(self) -> bool:
        return any(m.image is not None for m in self.materials) and any(uv is not None for uv in self.triangle_uvs)

    def corners(self, index: int) -> tuple[Vec, Vec, Vec]:
        a, b, c = self.triangles[index]
        return self.positions[a], self.positions[b], self.positions[c]


def srgb_to_linear(value: float) -> float:
    value = min(1.0, max(0.0, value))
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def linear_to_srgb(value: float) -> float:
    value = min(1.0, max(0.0, value))
    return value * 12.92 if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055


class SurfaceColour:
    """Looks up the colour of a mesh at a point on one of its triangles: the texture under it, else
    the vertex colours, else the material colour. ``None`` means a see-through texture pixel.

    Textures are read from a box-filtered copy (a mipmap level) whose pixels are about as wide on
    the model as the spacing between samples, so each sample is an area average, as the palette's
    swatches are, rather than one pixel of fine grain."""

    def __init__(self, mesh: Mesh) -> None:
        self._mesh = mesh
        self._images = [m.image for m in mesh.materials]
        self._levels: dict[tuple[int, int], tuple[object, tuple[int, int]]] = {}
        self.has_colour = bool(mesh.colours) or mesh.textured or any(
            m.colour != DEFAULT_COLOUR for m in mesh.materials)

    def _pixels(self, material: int, level: int) -> tuple[object, tuple[int, int]]:
        key = (material, level)
        if key not in self._levels:
            image = self._images[material]
            assert image is not None
            factor = min(2 ** level, image.width, image.height)
            reduced = image.reduce(factor) if factor > 1 else image
            self._levels[key] = (reduced.load(), reduced.size)
        return self._levels[key]

    def level(self, index: int, area: float, spacing: float) -> int:
        """The mipmap level for sampling triangle ``index`` (``area`` in the units ``spacing`` is in)
        every ``spacing``: the level whose pixels are about ``spacing`` wide on the model."""
        mesh = self._mesh
        material = mesh.triangle_materials[index] if mesh.triangle_materials else -1
        corners = mesh.triangle_uvs[index] if mesh.triangle_uvs else None
        if material < 0 or corners is None or self._images[material] is None or area <= 0:
            return 0
        (ua, va), (ub, vb), (uc, vc) = (mesh.uvs[i] for i in corners)
        width, height = self._images[material].size
        texels = abs((ub - ua) * (vc - va) - (uc - ua) * (vb - va)) / 2 * width * height
        if texels <= 0:
            return 0
        per_step = math.sqrt(texels / area) * spacing  # texture pixels along one sample spacing
        return max(0, min(12, round(math.log2(per_step)))) if per_step > 1 else 0

    def at(self, index: int, u: float, v: float, level: int = 0) -> Vec | None:
        """Colour at barycentric (u, v) on triangle ``index`` (the point a + u(b - a) + v(c - a))."""
        mesh = self._mesh
        material = mesh.triangle_materials[index] if mesh.triangle_materials else -1
        has_image = material >= 0 and self._images[material] is not None
        corners = mesh.triangle_uvs[index] if mesh.triangle_uvs else None
        if has_image and corners is not None:
            pixels, (width, height) = self._pixels(material, level)
            (ua, va), (ub, vb), (uc, vc) = (mesh.uvs[i] for i in corners)
            tu = ua + u * (ub - ua) + v * (uc - ua)
            tv = va + u * (vb - va) + v * (vc - va)
            if not 0.0 <= tu <= 1.0:
                tu %= 1.0  # textures repeat outside 0..1 (1.0 itself is the right edge, not the left)
            if not 0.0 <= tv <= 1.0:
                tv %= 1.0
            x = min(width - 1, int(tu * width))
            y = min(height - 1, int((1.0 - tv) * height))  # OBJ texture v runs bottom to top
            r, g, b, a = pixels[x, y]  # type: ignore[index]
            return None if a < OPAQUE_ALPHA else (LINEAR[r], LINEAR[g], LINEAR[b])
        if mesh.colours:
            i, j, k = mesh.triangles[index]
            ca, cb, cc = mesh.colours[i], mesh.colours[j], mesh.colours[k]
            w = 1.0 - u - v
            return (w * ca[0] + u * cb[0] + v * cc[0], w * ca[1] + u * cb[1] + v * cc[1],
                    w * ca[2] + u * cb[2] + v * cc[2])
        return mesh.materials[material].colour if material >= 0 else DEFAULT_COLOUR


# --- reading ---------------------------------------------------------------------------------------


def _index(token: str, count: int, line_number: int) -> int:
    value = int(token)
    index = value - 1 if value > 0 else count + value
    if not 0 <= index < count:
        raise MeshError(f"line {line_number}: index {value} points past the {count} listed")
    return index


def _floats(parts: Sequence[str], count: int, line_number: int) -> list[float]:
    try:
        values = [float(p) for p in parts[:count]]
    except ValueError as error:
        raise MeshError(f"line {line_number}: {error}") from error
    if len(values) < count or not all(math.isfinite(v) for v in values):
        raise MeshError(f"line {line_number}: expected {count} numbers")
    return values


def _load_texture(path: Path) -> Image.Image | None:
    try:
        with Image.open(path) as source:
            source.draft("RGB", (MAX_TEXTURE_SIDE, MAX_TEXTURE_SIDE))
            image = source.convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    image.thumbnail((MAX_TEXTURE_SIDE, MAX_TEXTURE_SIDE), Image.BOX)
    return image


def _map_file(parts: Sequence[str]) -> str:
    """The file name of a map_Kd line, after any options."""
    index = 0
    while index < len(parts) and parts[index].lower() in MAP_OPTIONS:
        index += 1 + MAP_OPTIONS[parts[index].lower()]
    return " ".join(parts[index:])


def _find_file(name: str, folder: Path) -> Path | None:
    name = name.strip().strip('"')
    if not name:
        return None
    candidate = Path(name)
    for path in (candidate if candidate.is_absolute() else folder / candidate, folder / Path(name.replace("\\", "/")).name):
        if path.is_file():
            return path
    return None


def read_mtl(path: Path) -> dict[str, Material]:
    """Materials of an MTL file by name: diffuse colour (Kd) and diffuse texture (map_Kd)."""
    materials: dict[str, Material] = {}
    current: Material | None = None
    textures: dict[Path, Image.Image | None] = {}
    for line_number, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        parts = raw.split("#", 1)[0].split()
        if not parts:
            continue
        key = parts[0].lower()
        if key == "newmtl":
            current = Material(" ".join(parts[1:]))
            materials[current.name] = current
        elif current is None:
            continue
        elif key == "kd" and len(parts) >= 4:
            current.colour = tuple(_floats(parts[1:], 3, line_number))  # type: ignore[assignment]
        elif key == "map_kd":
            found = _find_file(_map_file(parts[1:]), path.parent)
            if found is not None:
                if found not in textures:
                    textures[found] = _load_texture(found)
                current.image = textures[found]
    return materials


def read_obj(path: Path) -> Mesh:
    """Read an OBJ file: vertices (with optional 'v x y z r g b' colours), texture coordinates,
    faces (polygons are split into triangles) and the materials of its MTL files."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise MeshError(f"cannot read {path}: {error}") from error
    mesh = Mesh()
    colours: list[Vec | None] = []
    library: dict[str, Material] = {}
    material_index: dict[str, int] = {}
    current = -1
    for line_number, raw in enumerate(text.splitlines(), 1):
        parts = raw.split("#", 1)[0].split()
        if not parts:
            continue
        key = parts[0]
        if key == "v":
            values = _floats(parts[1:], 3, line_number)
            mesh.positions.append((values[0], values[1], values[2]))
            if len(parts) >= 7:
                rgb = _floats(parts[4:], 3, line_number)
                scale = 255.0 if max(rgb) > 1.0 else 1.0
                colours.append(tuple(srgb_to_linear(c / scale) for c in rgb))  # type: ignore[arg-type]
            else:
                colours.append(None)
        elif key == "vt":
            values = _floats(parts[1:], 2, line_number)
            mesh.uvs.append((values[0], values[1]))
        elif key == "f":
            _add_face(mesh, parts[1:], current, line_number)
        elif key == "usemtl":
            name = " ".join(parts[1:])
            if name not in material_index:
                material_index[name] = len(mesh.materials)
                mesh.materials.append(library.get(name, Material(name)))
            current = material_index[name]
        elif key == "mtllib":
            whole = _find_file(" ".join(parts[1:]), path.parent)
            files = [whole] if whole is not None else [_find_file(name, path.parent) for name in parts[1:]]
            for found in files:
                if found is not None:
                    library.update(read_mtl(found))
            for name, index in material_index.items():  # a library listed after its first use
                if name in library:
                    mesh.materials[index] = library[name]
    if not mesh.triangles:
        raise MeshError(f"{path} has no faces")
    if colours and all(c is not None for c in colours):
        mesh.colours = colours  # type: ignore[assignment]
    if not any(uv is not None for uv in mesh.triangle_uvs):
        mesh.triangle_uvs = []
    return mesh


def _add_face(mesh: Mesh, corners: Sequence[str], material: int, line_number: int) -> None:
    if len(corners) < 3:
        raise MeshError(f"line {line_number}: a face needs at least three corners")
    vertices, uvs = [], []
    for corner in corners:
        fields = corner.split("/")
        try:
            vertices.append(_index(fields[0], len(mesh.positions), line_number))
            uvs.append(_index(fields[1], len(mesh.uvs), line_number) if len(fields) > 1 and fields[1] else None)
        except MeshError:
            raise
        except ValueError as error:
            raise MeshError(f"line {line_number}: bad face corner '{corner}'") from error
    for k in range(1, len(vertices) - 1):  # a fan; OBJ polygons are convex
        mesh.triangles.append((vertices[0], vertices[k], vertices[k + 1]))
        corner_uvs = (uvs[0], uvs[k], uvs[k + 1])
        mesh.triangle_uvs.append(None if None in corner_uvs else corner_uvs)  # type: ignore[arg-type]
        mesh.triangle_materials.append(material)
    if len(mesh.triangles) > MAX_TRIANGLES:
        raise MeshError(f"the mesh has more than {MAX_TRIANGLES} triangles; simplify it in Blender "
                        "(Decimate modifier) first")


# --- writing ---------------------------------------------------------------------------------------


def _safe(name: str, fallback: str) -> str:
    cleaned = _UNSAFE_NAME.sub("_", name).strip("._")
    return cleaned or fallback


def write_obj(mesh: Mesh, path: Path) -> list[Path]:
    """Write the mesh as OBJ with an MTL file and a PNG per texture beside it. Returns the files."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mtl_path = path.with_suffix(".mtl")
    written = [path, mtl_path]
    lines = ["# written by mcbuild", f"mtllib {mtl_path.name}"]
    for index, (x, y, z) in enumerate(mesh.positions):
        if mesh.colours:
            r, g, b = (linear_to_srgb(c) for c in mesh.colours[index])
            lines.append(f"v {x:.6g} {y:.6g} {z:.6g} {r:.4f} {g:.4f} {b:.4f}")
        else:
            lines.append(f"v {x:.6g} {y:.6g} {z:.6g}")
    lines.extend(f"vt {u:.6g} {v:.6g}" for u, v in mesh.uvs)
    names = [_safe(m.name, f"material{i}") for i, m in enumerate(mesh.materials)]
    current = None
    for index, (a, b, c) in enumerate(mesh.triangles):
        material = mesh.triangle_materials[index] if mesh.triangle_materials else -1
        if material != current and material >= 0:
            lines.append(f"usemtl {names[material]}")
            current = material
        uv = mesh.triangle_uvs[index] if mesh.triangle_uvs else None
        if uv is None:
            lines.append(f"f {a + 1} {b + 1} {c + 1}")
        else:
            lines.append(f"f {a + 1}/{uv[0] + 1} {b + 1}/{uv[1] + 1} {c + 1}/{uv[2] + 1}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    mtl = []
    for name, material in zip(names, mesh.materials):
        r, g, b = material.colour
        mtl += [f"newmtl {name}", f"Kd {r:.6g} {g:.6g} {b:.6g}"]
        if material.image is not None:
            image_path = path.with_name(f"{path.stem}-{name}.png")
            material.image.save(image_path)
            written.append(image_path)
            mtl.append(f"map_Kd {image_path.name}")
        mtl.append("")
    mtl_path.write_text("\n".join(mtl), encoding="utf-8")
    return written


# --- blueprints as meshes --------------------------------------------------------------------------


def _tile_image(texture: Image.Image, quad, tint, shade: bool) -> Image.Image:
    """The texture area a face shows, tinted, and darkened as the game shades it when ``shade``."""
    image = _Painter._shaded(texture, quad if shade else replace(quad, shade=False), tint)
    return image.convert("RGBA").resize((ATLAS_TILE, ATLAS_TILE), Image.NEAREST)


def _atlas(tiles: Sequence[Image.Image]) -> tuple[Image.Image, int]:
    columns = max(1, math.ceil(math.sqrt(len(tiles))))
    rows = max(1, math.ceil(len(tiles) / columns))
    cell = ATLAS_TILE + 2 * ATLAS_PAD
    atlas = Image.new("RGBA", (columns * cell, rows * cell), (0, 0, 0, 0))
    for index, tile in enumerate(tiles):
        left, top = (index % columns) * cell, (index // columns) * cell
        padded = tile.resize((cell, cell), Image.NEAREST)  # the edge pixels repeated around the tile
        padded.paste(tile, (ATLAS_PAD, ATLAS_PAD))
        atlas.paste(padded, (left, top))
    return atlas, columns


def blueprint_mesh(grid: Mapping[Pos, str], textures: TextureSet | None = None,
                   models: BlockModels | None = None, shade: bool = False) -> Mesh:
    """The blueprint's visible faces as a textured mesh in block units (+x east, +y up, +z south;
    one block = one unit), drawn from the game's models when ``models`` has them. ``shade`` bakes the
    game's fixed per-face brightness into the texture, like a lit scan of the build."""
    textures = textures or TextureSet()
    solids = {pos: block for pos, block in grid.items() if not is_air(block)}
    if not solids:
        raise MeshError("the blueprint has no blocks")
    cells = resolve_states(solids)
    blocks = _Blocks(textures, models)
    mesh = Mesh()
    tiles: list[Image.Image] = []
    tile_index: dict[tuple, int] = {}
    quads_out: list[tuple[int, int, int, int, int, Vec]] = []  # four corner vertices, tile, normal
    for pos in sorted(cells):
        block = cells[pos]
        for quad in blocks.baked(block).quads:
            if quad.cullface is not None and blocks.occludes(block):
                # Only faces between two solid cubes are left out, so the surface stays closed
                # (a stair on stone keeps its underside, as the stone keeps its top).
                dx, dy, dz = (int(v) for v in NORMALS[quad.cullface])
                neighbour = cells.get((pos[0] + dx, pos[1] + dy, pos[2] + dz))
                if neighbour is not None and blocks.occludes(neighbour):
                    continue
            tint = tint_for(block) if quad.tinted else None
            key_name, texture = textures.get(quad.texture, block)
            key = (key_name, quad.uv, quad.rotation, tint, quad.normal if shade and quad.shade else None)
            if key not in tile_index:
                tile_index[key] = len(tiles)
                tiles.append(_tile_image(texture, quad, tint, shade))
            c0, c1, c2 = quad.corners
            c3 = (c1[0] + c2[0] - c0[0], c1[1] + c2[1] - c0[1], c1[2] + c2[2] - c0[2])
            start = len(mesh.positions)
            mesh.positions.extend((pos[0] + c[0], pos[1] + c[1], pos[2] + c[2]) for c in (c0, c1, c2, c3))
            quads_out.append((start, start + 1, start + 2, start + 3, tile_index[key], quad.normal))
    atlas, columns = _atlas(tiles)
    cell = ATLAS_TILE + 2 * ATLAS_PAD
    for v0, v1, v2, v3, tile, normal in quads_out:
        left = (tile % columns) * cell + ATLAS_PAD
        top = (tile // columns) * cell + ATLAS_PAD
        u_left, u_right = left / atlas.width, (left + ATLAS_TILE) / atlas.width
        v_top, v_bottom = 1 - top / atlas.height, 1 - (top + ATLAS_TILE) / atlas.height
        base = len(mesh.uvs)
        mesh.uvs.extend([(u_left, v_top), (u_right, v_top), (u_left, v_bottom), (u_right, v_bottom)])
        # Corners are top-left, top-right, bottom-left, bottom-right seen from outside, so these
        # triangles wind counter-clockwise from outside and their normals point out.
        pairs = [((v0, v2, v1), (base, base + 2, base + 1)), ((v1, v2, v3), (base + 1, base + 2, base + 3))]
        if _dot(_normal(mesh, pairs[0][0]), normal) < 0:  # a mirrored texture area turns the corners over
            pairs = [((t[0], t[2], t[1]), (u[0], u[2], u[1])) for t, u in pairs]
        for tri, uv in pairs:
            mesh.triangles.append(tri)
            mesh.triangle_uvs.append(uv)
            mesh.triangle_materials.append(0)
    mesh.materials.append(Material("blocks", (1.0, 1.0, 1.0), atlas))
    return mesh


def _normal(mesh: Mesh, triangle: tuple[int, int, int]) -> Vec:
    a, b, c = (mesh.positions[i] for i in triangle)
    e1 = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    e2 = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
    return (e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0])


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
