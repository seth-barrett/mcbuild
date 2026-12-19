"""Runs inside Blender, not in mcbuild's Python:

    blender -b --factory-startup --python blender_export.py -- MODEL OUT_DIR

Opens a 3D model in any format Blender reads and writes everything in it, as the scene shows it
(modifiers applied, instances expanded), to OUT_DIR/model.obj with an MTL file and a PNG for each
base colour texture. The OBJ keeps the axes the file itself uses (glTF, FBX and OBJ are Y up; PLY
and STL are written with their raw axes, whatever they are), so ``voxelize --up`` refers to the
model file's own axes. Vertex colours are written as sRGB, Kd as linear, as Blender does.
Prints one line 'MCBUILD {json}' with what was written.
"""

import json
import os
import struct
import sys
import zlib

import bpy
import numpy as np

MAX_TEXTURE_SIDE = 2048
GEOMETRY = {"MESH", "CURVE", "SURFACE", "FONT", "META"}


def _import(path: str) -> None:
    ext = os.path.splitext(path)[1].lower()
    raw_axes = {"forward_axis": "NEGATIVE_Z", "up_axis": "Y"}  # file axes kept as they are, through to the OBJ
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=path)
        return
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path, **raw_axes)
    elif ext == ".ply":
        bpy.ops.wm.ply_import(filepath=path, **raw_axes)
    elif ext == ".stl":
        bpy.ops.wm.stl_import(filepath=path, **raw_axes)
    elif ext in (".usd", ".usda", ".usdc", ".usdz"):
        bpy.ops.wm.usd_import(filepath=path)
    elif ext == ".abc":
        bpy.ops.wm.alembic_import(filepath=path)
    else:
        raise SystemExit(f"Blender cannot open {ext} files")


def _png(path: str, rgba: np.ndarray) -> None:
    """A minimal PNG writer (Blender's own image saving applies colour management)."""
    height, width = rgba.shape[:2]
    rows = np.zeros((height, width * 4 + 1), dtype=np.uint8)
    rows[:, 1:] = rgba.reshape(height, width * 4)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    with open(path, "wb") as out:
        out.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows.tobytes(), 6))
                  + chunk(b"IEND", b""))


def _to_srgb(linear: np.ndarray) -> np.ndarray:
    linear = np.clip(linear, 0.0, 1.0)
    return np.where(linear <= 0.0031308, linear * 12.92, 1.055 * np.power(linear, 1 / 2.4) - 0.055)


def _save_image(image, path: str) -> bool:
    width, height = image.size
    if width * height == 0:
        return False
    pixels = np.empty(width * height * 4, dtype=np.float32)
    try:
        image.pixels.foreach_get(pixels)
    except (RuntimeError, ValueError):
        return False
    pixels = pixels.reshape(height, width, 4)[::-1]  # Blender stores rows bottom to top
    step = max(1, -(-max(width, height) // MAX_TEXTURE_SIDE))
    pixels = pixels[::step, ::step]
    space = image.colorspace_settings.name.lower()
    if image.is_float or "linear" in space:
        pixels[..., :3] = _to_srgb(pixels[..., :3])
    _png(path, (np.clip(pixels, 0.0, 1.0) * 255 + 0.5).astype(np.uint8))
    return True


def _upstream_image(socket, seen: set) -> object:
    """The first image texture feeding a node socket, following links back through other nodes."""
    for link in socket.links:
        node = link.from_node
        if node in seen:
            continue
        seen.add(node)
        if node.type == "TEX_IMAGE" and node.image is not None:
            return node.image
        for upstream in node.inputs:
            found = _upstream_image(upstream, seen)
            if found is not None:
                return found
    return None


def _material_look(material) -> tuple[tuple[float, float, float], object]:
    """A material's base colour (linear) and its base colour texture, if any."""
    if material is None:
        return (0.8, 0.8, 0.8), None
    colour = tuple(material.diffuse_color[:3])
    image = None
    if material.use_nodes and material.node_tree is not None:
        nodes = material.node_tree.nodes
        for node in nodes:
            if node.type == "BSDF_PRINCIPLED" or node.type.startswith("BSDF_"):
                base = node.inputs.get("Base Color") or node.inputs.get("Color")
                if base is None:
                    continue
                if not base.is_linked:
                    colour = tuple(base.default_value[:3])
                image = _upstream_image(base, set())
                break
        if image is None:
            image = next((n.image for n in nodes if n.type == "TEX_IMAGE" and n.image is not None), None)
    return colour, image


def _colours(mesh) -> np.ndarray | None:
    """Per-vertex sRGB colours of the mesh's active colour attribute (corner colours averaged)."""
    attribute = mesh.color_attributes.active_color
    if attribute is None:
        return None
    count = len(attribute.data)
    values = np.empty(count * 4, dtype=np.float32)
    attribute.data.foreach_get("color_srgb", values)
    values = values.reshape(count, 4)[:, :3]
    if attribute.domain == "POINT":
        return values
    if attribute.domain != "CORNER":
        return None
    vertex_of_loop = np.empty(len(mesh.loops), dtype=np.int64)
    mesh.loops.foreach_get("vertex_index", vertex_of_loop)
    sums = np.zeros((len(mesh.vertices), 3))
    counts = np.zeros(len(mesh.vertices))
    np.add.at(sums, vertex_of_loop, values)
    np.add.at(counts, vertex_of_loop, 1)
    return sums / np.maximum(counts, 1)[:, None]


def main() -> None:
    source, out_dir = sys.argv[sys.argv.index("--") + 1:][:2]
    os.makedirs(out_dir, exist_ok=True)
    _import(source)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    obj_lines = ["# written by mcbuild's Blender export", "mtllib model.mtl"]
    materials: dict[str, int] = {}
    material_lines: list[str] = []
    saved_images: dict[str, str] = {}
    vertex_base = uv_base = 1
    objects = triangles = 0
    any_colours = any_uvs = False
    for instance in depsgraph.object_instances:
        obj = instance.object
        if obj.type not in GEOMETRY:
            continue
        mesh = obj.to_mesh()
        if mesh is None:
            continue
        try:
            mesh.calc_loop_triangles()
            count = len(mesh.loop_triangles)
            if count == 0:
                continue
            objects += 1
            triangles += count
            matrix = np.array(instance.matrix_world, dtype=np.float64)
            co = np.empty(len(mesh.vertices) * 3, dtype=np.float64)
            mesh.vertices.foreach_get("co", co)
            world = co.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
            out = np.column_stack([world[:, 0], world[:, 2], -world[:, 1]])  # Blender Z up -> file Y up
            colours = _colours(mesh)
            if colours is not None:
                any_colours = True
                obj_lines.extend(f"v {x:.6g} {y:.6g} {z:.6g} {r:.4f} {g:.4f} {b:.4f}"
                                 for (x, y, z), (r, g, b) in zip(out.tolist(), colours.tolist()))
            else:
                obj_lines.extend(f"v {x:.6g} {y:.6g} {z:.6g}" for x, y, z in out.tolist())
            tri_vertices = np.empty(count * 3, dtype=np.int64)
            mesh.loop_triangles.foreach_get("vertices", tri_vertices)
            tri_vertices = tri_vertices.reshape(count, 3) + vertex_base
            tri_loops = np.empty(count * 3, dtype=np.int64)
            mesh.loop_triangles.foreach_get("loops", tri_loops)
            tri_loops = tri_loops.reshape(count, 3)
            if np.linalg.det(matrix[:3, :3]) < 0:  # a mirrored object: keep faces pointing outward
                tri_vertices = tri_vertices[:, ::-1]
                tri_loops = tri_loops[:, ::-1]
            tri_materials = np.empty(count, dtype=np.int64)
            mesh.loop_triangles.foreach_get("material_index", tri_materials)
            uv_layer = mesh.uv_layers.active
            if uv_layer is not None:
                any_uvs = True
                uvs = np.empty(len(mesh.loops) * 2, dtype=np.float64)
                uv_layer.data.foreach_get("uv", uvs)
                obj_lines.extend(f"vt {u:.6g} {v:.6g}" for u, v in uvs.reshape(-1, 2).tolist())
            slots = [slot.material for slot in obj.material_slots] or [None]
            names = []
            for material in slots:
                name = material.name if material is not None else "none"
                if name not in materials:
                    materials[name] = len(materials)
                    colour, image = _material_look(material)
                    material_lines += [f"newmtl m{materials[name]}", "Kd {:.6g} {:.6g} {:.6g}".format(*colour)]
                    if image is not None:
                        if image.name not in saved_images:
                            file_name = f"texture{len(saved_images)}.png"
                            saved_images[image.name] = file_name if _save_image(image, os.path.join(out_dir, file_name)) else ""
                        if saved_images[image.name]:
                            material_lines.append(f"map_Kd {saved_images[image.name]}")
                    material_lines.append("")
                names.append(f"m{materials[name]}")
            current = None
            for index in np.argsort(tri_materials, kind="stable").tolist():
                slot = min(max(int(tri_materials[index]), 0), len(names) - 1)
                if names[slot] != current:
                    current = names[slot]
                    obj_lines.append(f"usemtl {current}")
                a, b, c = tri_vertices[index].tolist()
                if uv_layer is not None:
                    la, lb, lc = (tri_loops[index] + uv_base).tolist()
                    obj_lines.append(f"f {a}/{la} {b}/{lb} {c}/{lc}")
                else:
                    obj_lines.append(f"f {a} {b} {c}")
            vertex_base += len(mesh.vertices)
            if uv_layer is not None:
                uv_base += len(mesh.loops)
        finally:
            obj.to_mesh_clear()
    with open(os.path.join(out_dir, "model.obj"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(obj_lines) + "\n")
    with open(os.path.join(out_dir, "model.mtl"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(material_lines) + "\n")
    summary = {"objects": objects, "triangles": triangles, "materials": len(materials),
               "textures": sum(1 for name in saved_images.values() if name), "vertex_colours": any_colours,
               "uvs": any_uvs, "blender": bpy.app.version_string}
    print("MCBUILD " + json.dumps(summary), flush=True)


main()
