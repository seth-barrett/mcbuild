"""Reading build files exactly: NBT, vanilla structures (.nbt), Sponge schematics (.schem) and Litematica (.litematic)."""

import gzip
import json

import pytest

from mcbuild import nbt
from mcbuild.blueprint import load_blueprint
from mcbuild.cli import main
from mcbuild.schematic import SchematicError, read_schematic


def test_nbt_round_trips_every_tag_type():
    data = nbt.compound({
        "b": nbt.byte(-3), "s": nbt.short(1234), "i": nbt.int_(-70000), "l": nbt.long(-(2 ** 40)),
        "f": nbt.float_(1.5), "d": nbt.double(-2.25), "ba": nbt.byte_array(b"\x01\xff"),
        "str": nbt.string("héllo"), "ia": nbt.int_array([1, -2]), "la": nbt.long_array([2 ** 62, -1]),
        "list": nbt.list_(nbt.INT, [nbt.int_(1), nbt.int_(2)]), "empty": nbt.list_(nbt.END, []),
        "nested": nbt.compound({"x": nbt.byte(1)}),
    })
    for compressed in (True, False):
        name, value = nbt.loads(nbt.dumps("root", data, compressed=compressed))
        assert name == "root"
        assert value["b"] == -3 and value["s"] == 1234 and value["i"] == -70000 and value["l"] == -(2 ** 40)
        assert value["f"] == 1.5 and value["d"] == -2.25 and value["ba"] == b"\x01\xff"
        assert value["str"] == "héllo" and value["ia"] == [1, -2] and value["la"] == [2 ** 62, -1]
        assert value["list"] == [1, 2] and value["empty"] == [] and value["nested"] == {"x": 1}


def test_nbt_refuses_truncated_and_oversized_data():
    good = nbt.dumps("", nbt.compound({"x": nbt.int_(5)}), compressed=False)
    with pytest.raises(nbt.NbtError, match="ends early"):
        nbt.loads(good[:-3])
    huge = b"\x0a\x00\x00\x07\x00\x01a\x7f\xff\xff\xff"  # a byte array claiming 2 GB
    with pytest.raises(nbt.NbtError, match="too large"):
        nbt.loads(huge)
    with pytest.raises(nbt.NbtError, match="too large"):
        nbt.loads(gzip.compress(b"\x00" * (nbt.MAX_BYTES + 1)))


def _structure() -> bytes:
    palette = nbt.list_(nbt.COMPOUND, [
        nbt.compound({"Name": nbt.string("minecraft:air")}),
        nbt.compound({"Name": nbt.string("minecraft:stone")}),
        nbt.compound({"Name": nbt.string("minecraft:oak_stairs"),
                      "Properties": nbt.compound({"facing": nbt.string("east"), "half": nbt.string("bottom")})}),
    ])
    blocks = nbt.list_(nbt.COMPOUND, [
        nbt.compound({"pos": nbt.list_(nbt.INT, [nbt.int_(x), nbt.int_(0), nbt.int_(0)]), "state": nbt.int_(s)})
        for x, s in ((0, 1), (1, 2), (2, 0))
    ] + [nbt.compound({"pos": nbt.list_(nbt.INT, [nbt.int_(0), nbt.int_(1), nbt.int_(0)]), "state": nbt.int_(1),
                       "nbt": nbt.compound({"id": nbt.string("minecraft:chest")})})])
    return nbt.dumps("", nbt.compound({
        "size": nbt.list_(nbt.INT, [nbt.int_(3), nbt.int_(2), nbt.int_(1)]), "palette": palette, "blocks": blocks,
        "DataVersion": nbt.int_(3953)}))


def test_vanilla_structure_files_are_read_block_for_block(tmp_path):
    path = tmp_path / "hut.nbt"
    path.write_bytes(_structure())
    result = read_schematic(path)
    assert result.grid == {(0, 0, 0): "minecraft:stone", (1, 0, 0): "minecraft:oak_stairs[facing=east,half=bottom]",
                           (0, 1, 0): "minecraft:stone"}
    assert result.block_entities == 1 and result.format == "structure"


def _varints(values):
    out = bytearray()
    for value in values:
        while True:
            byte = value & 0x7F
            value >>= 7
            out.append(byte | (0x80 if value else 0))
            if not value:
                break
    return bytes(out)


def _sponge_palette(count):
    names = ["minecraft:air"] + [f"minecraft:test_block_{i}" for i in range(1, count)]
    return names, nbt.compound({name: nbt.int_(i) for i, name in enumerate(names)})


@pytest.mark.parametrize("version", [2, 3])
def test_sponge_schematics_with_large_palettes(tmp_path, version):
    names, palette = _sponge_palette(140)  # indexes over 127 take two bytes
    width, height, length = 4, 2, 3
    indexes = [(x + z + y * 7) % 140 for y in range(height) for z in range(length) for x in range(width)]
    sizes = {"Width": nbt.short(width), "Height": nbt.short(height), "Length": nbt.short(length),
             "Version": nbt.int_(version)}
    if version == 2:
        root = nbt.compound({**sizes, "Palette": palette, "BlockData": nbt.byte_array(_varints(indexes))})
        data = nbt.dumps("Schematic", root)
    else:
        blocks = nbt.compound({"Palette": palette, "Data": nbt.byte_array(_varints(indexes)),
                               "BlockEntities": nbt.list_(nbt.COMPOUND, [nbt.compound({"Id": nbt.string("sign")})])})
        data = nbt.dumps("", nbt.compound({"Schematic": nbt.compound({**sizes, "Blocks": blocks})}))
    path = tmp_path / "build.schem"
    path.write_bytes(data)
    result = read_schematic(path)
    expected = {}
    for y in range(height):
        for z in range(length):
            for x in range(width):
                name = names[(x + z + y * 7) % 140]
                if name != "minecraft:air":
                    expected[(x, y, z)] = name
    assert result.grid == expected and result.format == f"sponge v{version}"
    assert result.block_entities == (1 if version == 3 else 0)


def _pack(values, bits):
    """Litematica's packing: values laid end to end across 64-bit longs, spanning boundaries."""
    total = (len(values) * bits + 63) // 64
    longs = [0] * total
    for i, value in enumerate(values):
        start = i * bits
        index, offset = start >> 6, start & 63
        longs[index] |= (value << offset) & (2 ** 64 - 1)
        if offset + bits > 64:
            longs[index + 1] |= value >> (64 - offset)
    return [v - 2 ** 64 if v >= 2 ** 63 else v for v in longs]


def test_litematica_regions_with_values_across_long_boundaries_and_negative_sizes(tmp_path):
    palette = ["minecraft:air", "minecraft:stone", "minecraft:spruce_planks", "minecraft:glass", "minecraft:dirt"]
    sx, sy, sz = 5, 3, 4  # 60 cells x 3 bits: values cross long boundaries
    values = [(i * 7) % 5 for i in range(sx * sy * sz)]
    region = nbt.compound({
        "Position": nbt.compound({"x": nbt.int_(10), "y": nbt.int_(0), "z": nbt.int_(3)}),
        "Size": nbt.compound({"x": nbt.int_(sx), "y": nbt.int_(sy), "z": nbt.int_(-sz)}),
        "BlockStatePalette": nbt.list_(nbt.COMPOUND, [
            nbt.compound({"Name": nbt.string(name)}) for name in palette]),
        "BlockStates": nbt.long_array(_pack(values, 3)),
    })
    path = tmp_path / "tower.litematic"
    path.write_bytes(nbt.dumps("", nbt.compound({"Version": nbt.int_(6),
                                                   "Regions": nbt.compound({"main": region})})))
    result = read_schematic(path)
    expected = {}
    for i, value in enumerate(values):
        x, z, y = i % sx, (i // sx) % sz, i // (sx * sz)
        if value:
            expected[(10 + x, y, 3 - sz + 1 + z)] = palette[value]
    assert result.grid == expected and result.format == "litematica"


def test_import_writes_a_blueprint_that_loads_and_refuses_unknown_files(tmp_path, capsys):
    source = tmp_path / "hut.nbt"
    source.write_bytes(_structure())
    out = tmp_path / "hut.json"
    assert main(["import", str(source), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "3 blocks" in text and "1 block entity" in text
    blueprint = load_blueprint(out)
    assert len(blueprint.grid) == 3 and json.loads(out.read_text(encoding="utf-8"))["name"] == "hut"
    other = tmp_path / "notes.txt"
    other.write_text("hello", encoding="utf-8")
    assert main(["import", str(other)]) == 1
    assert "not a schematic" in capsys.readouterr().err
    with pytest.raises(SchematicError, match="not a schematic"):
        read_schematic(other)


def test_export_writes_a_sponge_schematic_that_reads_back_with_placed_states(tmp_path, capsys):
    blueprint = {"name": "exp", "parts": [
        {"type": "clear", "from": [0, 0, 0], "to": [3, 0, 2]},  # an all-air bottom layer keeps the origin
        {"type": "box", "from": [0, 1, 0], "to": [3, 1, 2], "block": "stone"},
        {"type": "blocks", "block": "oak_stairs[facing=north]", "at": [[0, 2, 0], [1, 2, 0]]},
        {"type": "blocks", "block": "oak_stairs[facing=west]", "at": [[0, 2, 1]]},
        {"type": "blocks", "block": "oak_fence", "at": [[3, 2, 2], [2, 2, 2]]},
    ]}
    path = tmp_path / "exp.json"
    path.write_text(json.dumps(blueprint))
    out = tmp_path / "exp.schem"
    assert main(["export", str(path), "--out", str(out)]) == 0
    result = read_schematic(out)
    assert result.format == "sponge v2"
    loaded = load_blueprint(path)
    from mcbuild.states import resolve_states
    expected = {pos: block for pos, block in resolve_states(loaded.grid).items() if "air" != block.split(":")[-1]}
    assert result.grid == expected
    assert all(pos[1] >= 1 for pos in result.grid) and (0, 1, 0) in result.grid
    assert "shape=straight" not in result.grid[(0, 2, 0)]  # the corner place would send, not a straight stair
    assert "east=true" in result.grid[(2, 2, 2)]
    _, root = nbt.loads(out.read_bytes())
    assert (root["Width"], root["Height"], root["Length"]) == (4, 3, 3) and root["DataVersion"] == 3955
    assert main(["export", str(path), "--out", str(out)]) != 0  # never overwrites without --force
