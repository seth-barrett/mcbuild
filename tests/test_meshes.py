"""Meshes: reading and writing OBJ files with their colours, and blueprints as textured meshes."""

from pathlib import Path

import pytest
from PIL import Image

from mcbuild.blueprint import parse_blueprint
from mcbuild.meshes import (
    Material, Mesh, MeshError, SurfaceColour, blueprint_mesh, linear_to_srgb, read_obj, srgb_to_linear, write_obj,
)
from mcbuild.textures import TextureSet


def _volume(mesh: Mesh) -> float:
    total = 0.0
    for a, b, c in mesh.triangles:
        pa, pb, pc = mesh.positions[a], mesh.positions[b], mesh.positions[c]
        total += (pa[0] * (pb[1] * pc[2] - pb[2] * pc[1]) - pa[1] * (pb[0] * pc[2] - pb[2] * pc[0])
                  + pa[2] * (pb[0] * pc[1] - pb[1] * pc[0]))
    return total / 6


def test_obj_polygons_negative_indices_vertex_colours_and_materials(tmp_path):
    (tmp_path / "red.mtl").write_text("newmtl red\nKd 0.5 0.1 0.1\n", encoding="utf-8")
    (tmp_path / "quad.obj").write_text(
        "# a square and a triangle\n"
        "mtllib red.mtl\n"
        "v 0 0 0 1 0 0\nv 1 0 0 1 0 0\nv 1 1 0 1 0 0\nv 0 1 0 1 0 0\n"
        "vt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\n"
        "usemtl red\n"
        "f 1/1 2/2 3/3 4/4\n"
        "f -4 -3 -2\n", encoding="utf-8")
    mesh = read_obj(tmp_path / "quad.obj")
    assert mesh.triangles == [(0, 1, 2), (0, 2, 3), (0, 1, 2)]
    assert mesh.triangle_uvs[:2] == [(0, 1, 2), (0, 2, 3)] and mesh.triangle_uvs[2] is None
    assert mesh.materials[0].name == "red" and mesh.materials[0].colour == (0.5, 0.1, 0.1)
    assert mesh.colours[0] == (1.0, 0.0, 0.0)
    assert not mesh.textured
    assert SurfaceColour(mesh).at(0, 0.2, 0.2) == pytest.approx((1.0, 0.0, 0.0))


def test_obj_textures_are_found_after_map_options_and_sampled(tmp_path):
    image = Image.new("RGBA", (2, 2), (255, 0, 0, 255))
    image.putpixel((1, 0), (0, 0, 255, 255))  # top right is blue
    image.putpixel((0, 1), (0, 0, 0, 0))      # bottom left is see-through
    image.save(tmp_path / "my tex.png")
    (tmp_path / "m.mtl").write_text("newmtl skin\nKd 0.8 0.8 0.8\nmap_Kd -s 1 1 1 -bm 1 my tex.png\n",
                                    encoding="utf-8")
    (tmp_path / "m.obj").write_text("mtllib m.mtl\nv 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 0 1\n"
                                    "vt 1 1\nusemtl skin\nf 1/4 2/4 3/4\nf 1/1 2/1 3/1\n", encoding="utf-8")
    mesh = read_obj(tmp_path / "m.obj")
    assert mesh.textured
    colour = SurfaceColour(mesh)
    assert colour.at(0, 0.3, 0.3) == pytest.approx((0.0, 0.0, 1.0))  # uv (1, 1): the top right pixel
    assert colour.at(1, 0.3, 0.3) is None                             # uv (0, 0): the see-through pixel


def test_texture_mipmaps_average_fine_grain(tmp_path):
    image = Image.new("RGBA", (16, 16), (0, 0, 0, 255))
    for x in range(0, 16, 2):
        for y in range(16):
            image.putpixel((x, y), (255, 255, 255, 255))  # one-pixel stripes
    mesh = Mesh(positions=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], triangles=[(0, 1, 2)], uvs=[(0, 0), (1, 0), (0, 1)],
                triangle_uvs=[(0, 1, 2)], triangle_materials=[0], materials=[Material("m", image=image)])
    colour = SurfaceColour(mesh)
    # 16 pixels across a 1-unit triangle sampled every 1/8: two pixels per step, so level 1.
    assert colour.level(0, 0.5, 0.125) == 1
    assert colour.level(0, 0.5, 1 / 32) == 0
    grey = colour.at(0, 0.3, 0.3, 1)
    assert grey is not None and 0.1 < grey[0] < 0.9  # the stripes average to grey


def test_bad_obj_files_are_refused(tmp_path):
    (tmp_path / "empty.obj").write_text("v 0 0 0\n", encoding="utf-8")
    with pytest.raises(MeshError, match="no faces"):
        read_obj(tmp_path / "empty.obj")
    (tmp_path / "bad.obj").write_text("v 0 0 0\nf 1 2 3\n", encoding="utf-8")
    with pytest.raises(MeshError, match="points past"):
        read_obj(tmp_path / "bad.obj")
    (tmp_path / "nan.obj").write_text("v 0 nan 0\n", encoding="utf-8")
    with pytest.raises(MeshError, match="expected 3 numbers"):
        read_obj(tmp_path / "nan.obj")
    with pytest.raises(MeshError, match="cannot read"):
        read_obj(tmp_path / "missing.obj")


def test_srgb_conversions_round_trip():
    for value in (0.0, 0.002, 0.2, 0.5, 1.0):
        assert linear_to_srgb(srgb_to_linear(value)) == pytest.approx(value, abs=1e-9)


def test_a_blueprint_becomes_a_closed_textured_mesh_and_round_trips(tmp_path):
    blueprint = parse_blueprint({"name": "t", "parts": [
        {"type": "box", "from": [0, 0, 0], "to": [2, 1, 1], "block": "stone"},
        {"type": "blocks", "block": "oak_stairs[facing=east]", "at": [[0, 2, 0]]},
    ]})
    mesh = blueprint_mesh(blueprint.grid, TextureSet(None, None), None, shade=True)
    assert mesh.textured
    # Faces between two full blocks are left out; the stairs' faces toward the stone are kept, so
    # the surface stays closed: 12 blocks of stone and three quarters of a block of stairs.
    assert _volume(mesh) == pytest.approx(12.75)
    files = write_obj(mesh, tmp_path / "t.obj")
    assert [f.name for f in files] == ["t.obj", "t.mtl", "t-blocks.png"]
    again = read_obj(tmp_path / "t.obj")
    assert len(again.triangles) == len(mesh.triangles) and again.textured
    assert _volume(again) == pytest.approx(12.75, abs=1e-3)
    with pytest.raises(MeshError, match="no blocks"):
        blueprint_mesh({(0, 0, 0): "minecraft:air"})


def test_mesh_command_writes_an_obj(tmp_path, monkeypatch, capsys):
    from mcbuild.cli import main
    monkeypatch.chdir(tmp_path)
    Path("hut.json").write_text('{"name": "hut", "parts": [{"type": "box", "from": [0,0,0], "to": [2,2,2], '
                                '"block": "stone"}]}', encoding="utf-8")
    assert main(["mesh", "hut.json"]) == 0
    assert Path("previews/hut.obj").is_file() and Path("previews/hut-blocks.png").is_file()
    assert "mesh written to" in capsys.readouterr().out
