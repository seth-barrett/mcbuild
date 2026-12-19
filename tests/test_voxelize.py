"""Voxelizing: laying a 3D model on the block grid and turning it into a blueprint."""

import json
import math
from pathlib import Path

import pytest
from PIL import Image

from mcbuild import blender, voxelize as vx
from mcbuild.blocks import is_air, parse_block
from mcbuild.blueprint import load_blueprint, parse_blueprint
from mcbuild.cli import main
from mcbuild.meshes import Material, Mesh, blueprint_mesh, write_obj
from mcbuild.palette import make_swatch
from mcbuild.textures import TextureSet

NO_ART = TextureSet(None, None)
KNOWN = {"stone", "stone_stairs", "stone_slab", "oak_planks", "oak_stairs", "oak_slab", "stone_bricks",
         "stone_brick_stairs", "stone_brick_slab", "quartz_block", "quartz_slab", "dirt", "red_wool", "blue_wool"}


def box_mesh(lo, hi, skip=(), mesh=None, material=-1):
    """An axis-aligned box with outward faces; ``skip`` leaves faces out ('-y' for an open bottom)."""
    mesh = mesh or Mesh()
    (x0, y0, z0), (x1, y1, z1) = lo, hi
    corners = [(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
    base = len(mesh.positions)
    mesh.positions.extend(corners)
    faces = {  # corner indices (x*4 + y*2 + z), counter-clockwise seen from outside
        "-x": (0, 1, 3, 2), "+x": (4, 6, 7, 5), "-y": (0, 4, 5, 1), "+y": (2, 3, 7, 6),
        "-z": (0, 2, 6, 4), "+z": (1, 5, 7, 3),
    }
    for name, (a, b, c, d) in faces.items():
        if name in skip:
            continue
        mesh.triangles += [(base + a, base + b, base + c), (base + a, base + c, base + d)]
        mesh.triangle_materials += [material, material]
    return mesh


def moved(mesh, rotation, scale, offset):
    out = Mesh(**mesh.__dict__)
    out.positions = [tuple(scale * c + o for c, o in zip(vx._apply(rotation, p), offset)) for p in mesh.positions]
    return out


def shape_of(block):
    block_id, props = parse_block(block)
    name = block_id.split(":")[1]
    if name.endswith("_stairs"):
        return ("stairs", props["facing"], props.get("half", "bottom"))
    if name.endswith("_slab"):
        return ("slab", props.get("type", "bottom"))
    return "full"


def normalised(grid):
    grid = {p: b for p, b in grid.items() if not is_air(b)}
    lo = [min(p[i] for p in grid) for i in range(3)]
    return {(p[0] - lo[0], p[1] - lo[1], p[2] - lo[2]): shape_of(b) for p, b in grid.items()}


PIECES = [f"oak_stairs[facing={f},half={h}]" for f in ("north", "south", "east", "west") for h in ("bottom", "top")]
PIECES += ["oak_slab[type=bottom]", "oak_slab[type=top]", "oak_planks"]


def sampler_blueprint():
    parts = [{"type": "box", "from": [0, 0, 0], "to": [13, 0, 11], "block": "stone"},
             {"type": "box", "from": [10, 1, 8], "to": [12, 4, 10], "block": "stone_bricks"}]
    for i, block in enumerate(PIECES):
        x, z = 1 + (i % 5) * 3, 1 + (i // 5) * 4
        parts.append({"type": "blocks", "block": block, "at": [[x, 1, z]]})
        if block == "oak_slab[type=top]":  # over a hole: on the floor it would leave a half-block slot
            parts.append({"type": "clear", "from": [x, 0, z], "to": [x, 0, z]})
    return parse_blueprint({"name": "sampler", "parts": parts})


def test_a_tilted_turned_scaled_build_comes_back_block_for_block():
    blueprint = sampler_blueprint()
    tilt = vx._times(vx._rodrigues((math.radians(3), 0, 0)), vx.turn_about_up(23))
    mesh = moved(blueprint_mesh(blueprint.grid, NO_ART), tilt, 0.37, (5.0, -2.0, 7.5))
    result = vx.voxelize(mesh, vx.Settings(size=("height", 5.2), block="minecraft:oak_planks", solid=True))
    placement = result.placement
    assert placement.aligned and placement.tilt == pytest.approx(3.0, abs=0.05)
    assert placement.squared == pytest.approx(-23.0, abs=0.05)
    assert placement.block_size == pytest.approx(0.37, rel=2e-3)  # from a height 4% off
    assert placement.size == (14, 5, 12)
    assert normalised(result.grid) == normalised(blueprint.grid)
    assert result.shape_counts == {"full": 204, "stairs": 8, "slab": 2}


def test_keep_size_and_no_align_take_the_model_as_it_is():
    mesh = box_mesh((0, 0, 0), (4.0, 2.0, 2.0))
    kept = vx.place(mesh, vx.Settings(size=("height", 2.2), keep_size=True))
    assert kept.block_size == pytest.approx(2.0 / 2.2)
    loose = vx.place(moved(mesh, vx.turn_about_up(10), 1.0, (0, 0, 0)), vx.Settings(size=("block", 1.0), align=False))
    assert not loose.aligned and loose.grid_fit is None and loose.squared == 0.0
    with pytest.raises(vx.VoxelizeError, match="positive"):
        vx.place(mesh, vx.Settings(size=("height", 0)))
    with pytest.raises(vx.VoxelizeError, match="one of"):
        vx.place(mesh, vx.Settings(size=("girth", 3)))
    with pytest.raises(vx.VoxelizeError, match="limited"):
        vx.place(mesh, vx.Settings(size=("block", 0.001)))


def test_up_axis_and_turn():
    mesh = box_mesh((0, 0, 0), (1.0, 2.0, 3.0))  # 1 wide, 2 along y, 3 along z
    lying = vx.place(mesh, vx.Settings(size=("block", 1.0), up="+z"))
    assert lying.size == (1, 3, 2)  # z now points up
    turned = vx.place(mesh, vx.Settings(size=("block", 1.0), turn=90))
    assert turned.size == (3, 2, 1)  # a quarter turn swaps width and depth
    with pytest.raises(vx.VoxelizeError, match="--up"):
        vx.square_up([((0.0, 1.0, 0.0), 1.0)], up="up")


def test_overlapping_parts_count_once_and_open_bottoms_are_closed_by_the_ground():
    overlapping = box_mesh((0, 0, 0), (3, 3, 3))
    box_mesh((2, 0, 0), (5, 3, 3), mesh=overlapping)
    result = vx.voxelize(overlapping, vx.Settings(size=("block", 1.0), block="minecraft:stone", solid=True))
    assert len(result.grid) == 5 * 3 * 3
    open_bottom = box_mesh((0, 0, 0), (5, 4, 5), skip=("-y",))
    result = vx.voxelize(open_bottom, vx.Settings(size=("block", 1.0), block="minecraft:stone"))
    # all 100 blocks are solid, then hollowed: the 3 x 2 x 3 buried under the roof go, the floor stays
    assert len(result.grid) == 100 - 18 and result.inside_removed == 18


def test_holes_and_one_sided_faces_only_cost_one_vote():
    holed = box_mesh((0, 0, 0), (6, 4, 6))
    holed.triangles = holed.triangles[2:]  # the whole west wall is missing
    holed.triangle_materials = holed.triangle_materials[2:]
    flag = box_mesh((0, 0, 0), (6, 4, 6))
    flag.positions += [(7, 0, 2), (7, 3, 2), (7, 3, 4)]  # a lone triangle beside the box
    flag.triangles.append((len(flag.positions) - 3, len(flag.positions) - 2, len(flag.positions) - 1))
    flag.triangle_materials.append(-1)
    for mesh in (holed, flag):
        result = vx.voxelize(mesh, vx.Settings(size=("block", 1.0), block="minecraft:stone", solid=True,
                                               align=False))
        assert len(result.grid) == 6 * 4 * 6


def test_inside_out_models_are_turned_the_right_way():
    mesh = vx.flipped(box_mesh((0, 0, 0), (3, 3, 3)))
    assert not vx.outward(mesh)
    result = vx.voxelize(mesh, vx.Settings(size=("block", 1.0), block="minecraft:stone", solid=True))
    assert len(result.grid) == 27 and "inside out" in result.notes[0]


def test_curved_models_are_not_squared():
    mesh = Mesh()
    rings, segments, radius = 12, 24, 5.0
    mesh.positions.append((0.0, -radius, 0.0))
    for i in range(1, rings):
        theta = math.pi * i / rings
        for j in range(segments):
            phi = 2 * math.pi * j / segments
            mesh.positions.append((radius * math.sin(theta) * math.cos(phi), -radius * math.cos(theta),
                                   radius * math.sin(theta) * math.sin(phi)))
    mesh.positions.append((0.0, radius, 0.0))
    top = len(mesh.positions) - 1

    def ring(i, j):
        return 1 + (i - 1) * segments + j % segments
    for j in range(segments):
        mesh.triangles.append((0, ring(1, j), ring(1, j + 1)))
        mesh.triangles.append((top, ring(rings - 1, j + 1), ring(rings - 1, j)))
        for i in range(1, rings - 1):
            mesh.triangles += [(ring(i, j), ring(i + 1, j), ring(i + 1, j + 1)),
                               (ring(i, j), ring(i + 1, j + 1), ring(i, j + 1))]
    mesh.triangle_materials = [-1] * len(mesh.triangles)
    if not vx.outward(mesh):
        mesh = vx.flipped(mesh)
    result = vx.voxelize(mesh, vx.Settings(size=("height", 10), block="minecraft:stone", solid=True, shapes="full"))
    assert not result.placement.aligned
    assert 4 / 3 * math.pi * 125 * 0.85 < len(result.grid) < 4 / 3 * math.pi * 125 * 1.15


def test_block_shapes_from_half_block_cells():
    full = {(0, 0), (1, 0), (0, 1), (1, 1)}
    assert vx.block_shape(full, full) == vx.FULL
    assert vx.block_shape(full, set()) == vx.BOTTOM
    assert vx.block_shape(set(), full) == vx.TOP
    assert vx.block_shape(full, {(0, 0), (1, 0)}) == ("stairs", "north", "bottom")
    assert vx.block_shape(full, {(1, 0), (1, 1)}) == ("stairs", "east", "bottom")
    assert vx.block_shape({(0, 1), (1, 1)}, full) == ("stairs", "south", "top")
    assert vx.block_shape(full, {(0, 0), (1, 1)}) == vx.FULL               # a diagonal step: no stair
    assert vx.block_shape({(0, 0), (0, 1)}, {(0, 0), (0, 1)}) == vx.FULL  # half-thick wall
    assert vx.block_shape({(0, 0)}, {(0, 0)}) is None
    assert vx.block_shape(set(), set()) is None
    assert vx.block_shape(full, {(0, 0), (1, 0)}, "slabs") == vx.FULL
    assert vx.block_shape(full, set(), "full") == vx.FULL
    assert vx.block_shape({(0, 0)}, {(0, 0)}, "full") is None
    with pytest.raises(vx.VoxelizeError, match="--shapes"):
        vx.classify(bytearray(8), (2, 2, 2), "round")


def test_shell_keeps_the_surface_the_floor_and_shaped_blocks():
    cube = {(x, y, z): vx.FULL for x in range(5) for y in range(5) for z in range(5)}
    shelled = vx.shell(cube)
    assert len(shelled) == 125 - 27 and (2, 0, 2) in shelled and (2, 2, 2) not in shelled
    cube[(2, 2, 2)] = vx.BOTTOM
    assert (2, 2, 2) in vx.shell(cube)
    # Two thick: only the two blocks three away from any air (the centre and the one under it) go.
    assert len(vx.shell({p: vx.FULL for p in cube}, 2)) == 123
    with pytest.raises(vx.VoxelizeError, match="--shell"):
        vx.shell(cube, 0)


def test_slabs_that_would_leave_a_slot_become_full_blocks():
    # A thin spire: top slabs stacked on a full block leave half-block slots open to the air.
    shapes = {(0, 0, 0): vx.FULL, (0, 1, 0): vx.TOP, (0, 2, 0): vx.TOP, (0, 3, 0): vx.BOTTOM}
    shapes.update({(x, 0, z): vx.FULL for x in (1, 2) for z in (0, 1)})
    shapes[(1, 1, 0)] = vx.BOTTOM   # a bottom slab on a floor is fine
    assert vx.close_slots(shapes) == 2
    assert shapes[(0, 1, 0)] == shapes[(0, 2, 0)] == vx.FULL and shapes[(0, 3, 0)] == vx.BOTTOM
    assert shapes[(1, 1, 0)] == vx.BOTTOM
    # A top slab under a ceiling, walled in on every side, leaves no slot to see through.
    boxed = {(x, y, z): vx.FULL for x in range(3) for y in range(2) for z in range(3)}
    boxed[(1, 1, 1)] = vx.TOP
    assert vx.close_slots(boxed) == 0


def test_small_floating_pieces_are_dropped():
    shapes = {(x, 0, 0): vx.FULL for x in range(10)}
    shapes.update({(0, 5, 0): vx.FULL, (1, 6, 1): vx.FULL})  # two blocks joined at a corner
    kept, pieces, blocks = vx.drop_islands(shapes, 3)
    assert (pieces, blocks) == (1, 2) and len(kept) == 10
    assert vx.drop_islands({(0, 0, 0): vx.FULL}, 5)[1:] == (0, 0)


def test_slabs_and_stairs_are_found_for_full_blocks():
    assert vx.shaped_id("minecraft:stone_bricks", "stairs", KNOWN) == "minecraft:stone_brick_stairs"
    assert vx.shaped_id("minecraft:oak_planks", "slab", KNOWN) == "minecraft:oak_slab"
    assert vx.shaped_id("minecraft:quartz_block", "slab", KNOWN) == "minecraft:quartz_slab"
    assert vx.shaped_id("minecraft:stone", "stairs", KNOWN) == "minecraft:stone_stairs"
    assert vx.shaped_id("minecraft:dirt", "stairs", KNOWN) is None
    assert vx.shaped_id("minecraft:stone_bricks", "stairs", None) == "minecraft:stone_brick_stairs"
    grid, notes = vx.one_block({(0, 0, 0): vx.BOTTOM, (1, 0, 0): ("stairs", "west", "top")}, "minecraft:dirt", KNOWN)
    assert set(grid.values()) == {"minecraft:dirt"} and len(notes) == 2


def _coloured_halves() -> Mesh:
    mesh = box_mesh((0, 0, 0), (3, 3, 3), material=0)
    box_mesh((3, 0, 0), (6, 3, 3), mesh=mesh, material=1)
    mesh.materials = [Material("red", (0.6, 0.02, 0.02)), Material("blue", (0.02, 0.03, 0.6))]
    return mesh


def _swatch(name, colour):
    return make_swatch(f"minecraft:{name}", "side", name, Image.new("RGB", (16, 16), colour))


LIBRARY = [_swatch("red_wool", (200, 30, 30)), _swatch("blue_wool", (30, 40, 200)),
           _swatch("stone", (125, 125, 125))]


def test_colours_are_matched_and_limited_to_the_main_blocks():
    mesh = _coloured_halves()
    result = vx.voxelize(mesh, vx.Settings(size=("block", 1.0), solid=True), LIBRARY, KNOWN)
    assert result.coloured
    reds = {p for p, b in result.grid.items() if b == "minecraft:red_wool"}
    blues = {p for p, b in result.grid.items() if b == "minecraft:blue_wool"}
    assert len(reds) == len(blues) == 27 and all(p[0] < 3 for p in reds)
    assert dict(result.palette) == {"red_wool": 27, "blue_wool": 27}
    one = vx.voxelize(mesh, vx.Settings(size=("block", 1.0), solid=True, max_blocks=1), LIBRARY, KNOWN)
    assert len(set(one.grid.values())) == 1
    with pytest.raises(vx.VoxelizeError, match="mcbuild textures"):
        vx.voxelize(mesh, vx.Settings(size=("block", 1.0)), None, KNOWN)
    with pytest.raises(vx.VoxelizeError, match="max-blocks"):
        vx.voxelize(mesh, vx.Settings(size=("block", 1.0), max_blocks=0), LIBRARY, KNOWN)


def test_a_lone_odd_block_follows_its_neighbours_only_when_it_is_a_close_call():
    scores = {(x, 0, 0): {"a": (1.0, None), "b": (2.0, None)} for x in range(5)}
    scores[(2, 0, 0)] = {"a": (1.4, None), "b": (1.0, None)}   # barely prefers b
    scores[(4, 0, 0)] = {"a": (9.0, None), "b": (1.0, None)}   # clearly b, at the end of the row
    chosen = vx.agree(scores)
    assert chosen[(2, 0, 0)] == "a" and chosen[(4, 0, 0)] == "b"


def test_logs_show_their_end_only_along_their_axis():
    rings = make_swatch("minecraft:oak_log", "top", "oak_log_top", Image.new("RGB", (16, 16), (180, 150, 90)))
    bark = make_swatch("minecraft:oak_log", "side", "oak_log", Image.new("RGB", (16, 16), (90, 70, 40)))
    planks = make_swatch("minecraft:oak_planks", "side", "oak_planks", Image.new("RGB", (16, 16), (178, 148, 88)))
    candidates = vx.candidates_of([rings, bark, planks])
    assert candidates["minecraft:oak_log"].directional and candidates["minecraft:oak_log"].turns
    from mcbuild.palette import look_of
    light = look_of([(0.45, 0.30, 0.10)] * 16)
    dark = look_of([(0.10, 0.06, 0.02)] * 16)
    # One light face: planks win over log ends, which cost a little extra.
    assert vx.match_block([(0, light, 16.0)], candidates)[0] == "minecraft:oak_planks"
    # Light ends along x with bark around: a log lying along x.
    assert vx.match_block([(0, light, 16.0), (1, dark, 16.0), (2, dark, 16.0)], candidates) == ("minecraft:oak_log", 0)


def test_colour_samples_come_from_the_texture_under_each_block(tmp_path):
    image = Image.new("RGBA", (2, 1), (255, 0, 0, 255))
    image.putpixel((1, 0), (0, 0, 255, 255))
    mesh = box_mesh((0, 0, 0), (2, 1, 1), material=0)
    mesh.uvs = [(0.25 + 0.5 * (p[0] >= 1), 0.5) for p in mesh.positions]  # left half red, right half blue
    mesh.triangle_uvs = list(mesh.triangles)
    mesh.materials = [Material("t", image=image)]
    placement = vx.place(mesh, vx.Settings(size=("block", 1.0), align=False))
    samples = vx.colour_samples(mesh, placement, [(0, 0, 0), (1, 0, 0)])
    left = [c for _, face in samples[(0, 0, 0)] for c in face]
    right = [c for _, face in samples[(1, 0, 0)] for c in face]
    assert left and all(c[0] > c[2] for c in left) and right and all(c[2] > c[0] for c in right)


# --- command line and Blender ------------------------------------------------------------------------


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _sampler_obj(path: Path) -> Path:
    mesh = blueprint_mesh(sampler_blueprint().grid, NO_ART)
    mesh = moved(mesh, vx.turn_about_up(15), 0.5, (1.0, 2.0, 3.0))
    write_obj(mesh, path)
    return path


def test_voxelize_command_writes_a_blueprint(workdir, capsys):
    model = _sampler_obj(workdir / "sampler.obj")
    assert main(["voxelize", str(model), "--height", "5", "--block", "stone", "--solid"]) == 0
    out = capsys.readouterr().out
    assert "turned -15.0 degrees" in out and "grid: 14 wide (x) x 5 tall (y) x 12 deep (z)" in out
    data = json.loads((workdir / "blueprints" / "sampler.json").read_text(encoding="utf-8"))
    assert data["voxelized"]["block_size"] == pytest.approx(0.5, rel=1e-3)
    blueprint = load_blueprint(workdir / "blueprints" / "sampler.json")
    assert normalised(blueprint.grid) == normalised(sampler_blueprint().grid)
    assert main(["voxelize", str(model), "--height", "5", "--block", "stone"]) == 1
    assert "already exists" in capsys.readouterr().err


def test_voxelize_command_refuses_bad_sizes_and_missing_textures(workdir, capsys):
    model = _sampler_obj(workdir / "sampler.obj")
    assert main(["voxelize", str(model)]) == 1
    assert "exactly one size" in capsys.readouterr().err
    assert main(["voxelize", str(model), "--height", "5", "--width", "4"]) == 1
    assert main(["voxelize", str(workdir / "nope.obj"), "--height", "5"]) == 1
    assert "no model file" in capsys.readouterr().err
    assert main(["voxelize", str(model), "--height", "5", "--block", "stone[bad"]) == 1
    assert "--block" in capsys.readouterr().err
    # The sampler's texture is flat colours, so it has colour; with no texture cache that is an error.
    assert main(["voxelize", str(model), "--height", "5"]) == 1
    assert "mcbuild textures" in capsys.readouterr().err


def test_models_in_other_formats_need_blender(workdir, monkeypatch, capsys):
    (workdir / "house.glb").write_bytes(b"glTF")
    monkeypatch.setattr(blender, "_installed", list)
    monkeypatch.setattr(blender.shutil, "which", lambda name: None)
    monkeypatch.delenv("BLENDER", raising=False)
    assert main(["voxelize", "house.glb", "--height", "5"]) == 1
    assert "Blender was not found" in capsys.readouterr().err
    with pytest.raises(blender.BlenderError, match="no Blender at"):
        blender.find_blender(workdir / "missing.exe")
    with pytest.raises(blender.BlenderError, match="not a model format"):
        blender.convert(_touch(workdir / "notes.txt"), Path("blender"))


def _touch(path: Path) -> Path:
    path.write_text("x", encoding="utf-8")
    return path


def test_blender_conversions_are_run_once_and_cached(workdir, monkeypatch):
    model = _touch(workdir / "house.glb")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        out_dir = Path(command[-1])
        (out_dir / "model.obj").write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")

        class Done:
            returncode = 0
            stdout = b'noise\nMCBUILD {"triangles": 1, "objects": 1, "blender": "5.3.0"}\n'
            stderr = b""
        return Done()

    monkeypatch.setattr(blender.subprocess, "run", fake_run)
    first = blender.convert(model, Path("blender"), workdir / "cache")
    second = blender.convert(model, Path("blender"), workdir / "cache")
    assert not first.cached and second.cached and len(calls) == 1
    assert first.summary["triangles"] == 1 and first.obj == second.obj

    def failing_run(command, **kwargs):
        class Failed:
            returncode = 1
            stdout = b""
            stderr = b"Error: cannot read file"
        return Failed()

    monkeypatch.setattr(blender.subprocess, "run", failing_run)
    with pytest.raises(blender.BlenderError, match="cannot read file"):
        blender.convert(_touch(workdir / "broken.fbx"), Path("blender"), workdir / "cache")


def _real_blender():
    try:
        return blender.find_blender()
    except blender.BlenderError:
        return None


@pytest.mark.skipif(_real_blender() is None, reason="Blender is not installed")
def test_real_blender_converts_a_model(workdir):
    model = _sampler_obj(workdir / "sampler.obj")
    converted = blender.convert(model, _real_blender(), workdir / "cache")
    assert converted.summary["triangles"] > 0 and converted.summary["textures"] == 1
    from mcbuild.meshes import read_obj
    mesh = read_obj(converted.obj)
    assert mesh.textured
    result = vx.voxelize(mesh, vx.Settings(size=("height", 5), block="minecraft:stone", solid=True))
    assert normalised(result.grid) == normalised(sampler_blueprint().grid)
