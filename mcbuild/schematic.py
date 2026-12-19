"""Read a build file exactly: vanilla structure files (.nbt, from structure blocks), Sponge
schematics (.schem, from WorldEdit) and Litematica files (.litematic).

These hold every block of a build with its state, so a build imported from one is a true 1:1 copy,
inside and out. The format is recognised from the file's contents, not its name. Block entity data
(chest contents, sign text, banner patterns) is counted but not copied.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

from mcbuild import nbt
from mcbuild.blocks import BlockError, block_path, format_block, normalize_block

Pos = tuple[int, int, int]
SKIPPED = ("air", "cave_air", "void_air", "structure_void")
MAX_CELLS = 64 * 1024 * 1024  # a 400-block cube; anything larger is refused before decoding


class SchematicError(ValueError):
    """Raised when a file is not a build file this reader understands."""


@dataclass(frozen=True)
class Schematic:
    format: str                        # "structure", "sponge v2", "sponge v3" or "litematica"
    grid: dict[Pos, str] = field(default_factory=dict)  # every non-air block, in the file's coordinates
    block_entities: int = 0            # chests, signs and the like whose contents are not copied


def _state(name: object, properties: object = None) -> str:
    if not isinstance(name, str) or not name:
        raise SchematicError("a palette entry has no block name")
    block_id = name if ":" in name else f"minecraft:{name}"
    props = {str(k): str(v) for k, v in properties.items()} if isinstance(properties, Mapping) else {}
    try:
        return normalize_block(format_block(block_id, props))
    except BlockError as error:
        raise SchematicError(f"a palette entry is not a valid block ({error})") from error


def _keep(block: str) -> bool:
    return block_path(block) not in SKIPPED


def _check_cells(count: int) -> None:
    if count > MAX_CELLS:
        raise SchematicError(f"the build has {count} cells; the limit is {MAX_CELLS}")


def _structure(root: Mapping) -> Schematic:
    palettes = root.get("palette") or (root.get("palettes") or [[]])[0]
    if not isinstance(palettes, list):
        raise SchematicError("the structure's palette is not a list")
    states = [_state(entry.get("Name"), entry.get("Properties")) for entry in palettes]
    grid: dict[Pos, str] = {}
    entities = 0
    for entry in root.get("blocks", []):
        pos, index = entry.get("pos"), entry.get("state")
        if not (isinstance(pos, list) and len(pos) == 3 and isinstance(index, int) and 0 <= index < len(states)):
            raise SchematicError("a block in the structure has a bad position or state")
        if "nbt" in entry:
            entities += 1
        if _keep(states[index]):
            grid[(pos[0], pos[1], pos[2])] = states[index]
    return Schematic("structure", grid, entities)


def _varints(data: bytes, count: int) -> list[int]:
    values, value, shift = [], 0, 0
    for byte in data:
        value |= (byte & 0x7F) << shift
        if byte & 0x80:
            shift += 7
            if shift > 35:
                raise SchematicError("the block data has a broken number in it")
            continue
        values.append(value)
        value, shift = 0, 0
    if len(values) != count:
        raise SchematicError(f"the block data holds {len(values)} blocks but the size says {count}")
    return values


def _split_state(text: str) -> tuple[str, dict]:
    name, _, rest = text.partition("[")
    props = dict(pair.split("=", 1) for pair in rest.rstrip("]").split(",") if "=" in pair)
    return name, props


def _sponge(root: Mapping) -> Schematic:
    nested = isinstance(root.get("Schematic"), Mapping)
    body = root["Schematic"] if nested else root
    width, height, length = (int(body.get(key, 0)) & 0xFFFF for key in ("Width", "Height", "Length"))
    _check_cells(width * height * length)
    blocks = body.get("Blocks") if isinstance(body.get("Blocks"), Mapping) else body
    palette, data = blocks.get("Palette"), blocks.get("Data", blocks.get("BlockData"))
    if not isinstance(palette, Mapping) or not isinstance(data, bytes):
        raise SchematicError("the schematic has no block palette or block data")
    states = {index: _state(*_split_state(text)) for text, index in palette.items()}
    entities = blocks.get("BlockEntities", body.get("BlockEntities", []))
    grid: dict[Pos, str] = {}
    for i, index in enumerate(_varints(data, width * height * length)):
        if index not in states:
            raise SchematicError(f"the block data uses palette entry {index}, which does not exist")
        if _keep(states[index]):
            x, z, y = i % width, (i // width) % length, i // (width * length)
            grid[(x, y, z)] = states[index]
    version = 3 if nested or "Blocks" in body else int(body.get("Version", 2))
    return Schematic(f"sponge v{version}", grid, len(entities) if isinstance(entities, list) else 0)


def _unsigned(values: Sequence[int]) -> list[int]:
    return [value & 0xFFFFFFFFFFFFFFFF for value in values]


def _litematic_region(region: Mapping) -> tuple[dict[Pos, str], int]:
    """One region: blocks packed tightly into 64-bit longs, values allowed to span two longs."""
    position, size = region.get("Position", {}), region.get("Size", {})
    px, py, pz = (int(position.get(axis, 0)) for axis in "xyz")
    sx, sy, sz = (int(size.get(axis, 0)) for axis in "xyz")
    ax, ay, az = abs(sx), abs(sy), abs(sz)
    _check_cells(ax * ay * az)
    lo = tuple(p + s + 1 if s < 0 else p for p, s in ((px, sx), (py, sy), (pz, sz)))
    palette = [_state(entry.get("Name"), entry.get("Properties")) for entry in region.get("BlockStatePalette", [])]
    if not palette:
        raise SchematicError("a Litematica region has an empty palette")
    bits = max(2, (len(palette) - 1).bit_length())
    longs = _unsigned(region.get("BlockStates", []))
    if len(longs) * 64 < ax * ay * az * bits:
        raise SchematicError("a Litematica region has less block data than its size needs")
    mask = (1 << bits) - 1
    grid: dict[Pos, str] = {}
    for i in range(ax * ay * az):
        start = i * bits
        index, offset = start >> 6, start & 63
        value = longs[index] >> offset
        if offset + bits > 64:
            value |= longs[index + 1] << (64 - offset)
        value &= mask
        if value >= len(palette):
            raise SchematicError(f"a Litematica region uses palette entry {value}, which does not exist")
        if _keep(palette[value]):
            x, z, y = i % ax, (i // ax) % az, i // (ax * az)
            grid[(lo[0] + x, lo[1] + y, lo[2] + z)] = palette[value]
    entities = region.get("TileEntities", [])
    return grid, len(entities) if isinstance(entities, list) else 0


def _litematica(root: Mapping) -> Schematic:
    regions = root.get("Regions")
    if not isinstance(regions, Mapping) or not regions:
        raise SchematicError("the Litematica file has no regions")
    grid: dict[Pos, str] = {}
    entities = 0
    for region in regions.values():
        cells, count = _litematic_region(region)
        grid.update(cells)
        entities += count
    return Schematic("litematica", grid, entities)


DATA_VERSION_1_21_1 = 3955


def _varint_bytes(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def sponge_bytes(grid: Mapping[Pos, str], data_version: int = DATA_VERSION_1_21_1) -> bytes:
    """A Sponge v2 schematic (.schem) of a grid: the format Baritone's #build and WorldEdit read.

    The grid's minimum corner (air cells included, as `place` counts it) becomes the schematic's
    corner, so `#build <file> X Y Z` at a place origin lands where `place` would. Cells with no
    block are air.
    """
    blocks = {pos: normalize_block(block) for pos, block in grid.items() if _keep(normalize_block(block))}
    if not blocks:
        raise SchematicError("the build has no blocks in it (only air)")
    lo = [min(pos[i] for pos in grid) for i in range(3)]
    width, height, length = (max(pos[i] for pos in grid) - lo[i] + 1 for i in range(3))
    if max(width, height, length) > 0xFFFF:
        raise SchematicError("the build is too large for a schematic")
    palette = {"minecraft:air": 0}
    data = bytearray()
    for y in range(height):
        for z in range(length):
            for x in range(width):
                block = blocks.get((lo[0] + x, lo[1] + y, lo[2] + z), "minecraft:air")
                data += _varint_bytes(palette.setdefault(block, len(palette)))
    root = nbt.compound({
        "Version": nbt.int_(2),
        "DataVersion": nbt.int_(data_version),
        "Width": nbt.short(width - 0x10000 if width > 0x7FFF else width),
        "Height": nbt.short(height - 0x10000 if height > 0x7FFF else height),
        "Length": nbt.short(length - 0x10000 if length > 0x7FFF else length),
        "Offset": nbt.int_array([0, 0, 0]),
        "PaletteMax": nbt.int_(len(palette)),
        "Palette": nbt.compound({name: nbt.int_(index) for name, index in palette.items()}),
        "BlockData": nbt.byte_array(bytes(data)),
        "BlockEntities": nbt.list_(nbt.COMPOUND, []),
    })
    return nbt.dumps("Schematic", root)


def read_schematic(path: Path) -> Schematic:
    """Every block in a structure, Sponge or Litematica file, recognised from its contents."""
    try:
        _, root = nbt.loads(Path(path).read_bytes())
    except nbt.NbtError as error:
        raise SchematicError(f"{path} is not a schematic ({error})") from error
    try:
        if "Regions" in root:
            return _litematica(root)
        if "palette" in root or "palettes" in root:
            return _structure(root)
        if "Schematic" in root or "Palette" in root or "BlockData" in root:
            return _sponge(root)
    except SchematicError:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, IndexError) as error:
        raise SchematicError(f"{path} looks like a schematic but is damaged ({error})") from error
    raise SchematicError(f"{path} is not a schematic this tool reads (structure .nbt, .schem or .litematic)")
