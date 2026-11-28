"""Approximate preview colours for blocks, matched by name."""

import zlib

from mcbuild.blocks import block_path

Rgb = tuple[int, int, int]

DYES: dict[str, Rgb] = {
    "light_gray": (142, 142, 135),
    "light_blue": (58, 175, 217),
    "white": (234, 236, 237),
    "orange": (240, 118, 19),
    "magenta": (189, 68, 179),
    "yellow": (248, 198, 39),
    "lime": (112, 185, 25),
    "pink": (237, 141, 172),
    "gray": (62, 68, 71),
    "cyan": (21, 137, 145),
    "purple": (121, 42, 172),
    "blue": (53, 57, 157),
    "brown": (114, 71, 40),
    "green": (84, 109, 27),
    "red": (160, 39, 34),
    "black": (20, 21, 25),
}
DYED_KINDS = ("wool", "concrete", "terracotta", "stained_glass", "carpet", "bed", "banner", "candle")

# The longest key found inside the block name wins, so 'dark_oak' beats 'oak'.
MATERIALS: dict[str, Rgb] = {
    "oak": (162, 130, 78),
    "oak_log": (109, 85, 50),
    "spruce": (114, 84, 48),
    "spruce_log": (58, 37, 16),
    "birch": (192, 175, 121),
    "birch_log": (216, 215, 210),
    "jungle": (160, 115, 80),
    "acacia": (168, 90, 50),
    "dark_oak": (66, 43, 20),
    "dark_oak_log": (60, 46, 26),
    "mangrove": (117, 54, 48),
    "cherry": (226, 178, 172),
    "bamboo": (193, 173, 80),
    "crimson": (101, 48, 70),
    "crimson_nylium": (130, 31, 31),
    "crimson_roots": (176, 44, 52),
    "ochre_froglight": (245, 225, 140),
    "pearlescent_froglight": (240, 222, 236),
    "verdant_froglight": (210, 240, 200),
    "shroomlight": (240, 150, 70),
    "warped": (43, 104, 99),
    "leaves": (60, 110, 40),
    "stone": (125, 125, 125),
    "cobblestone": (127, 127, 127),
    "mossy": (110, 118, 94),
    "stone_bricks": (122, 121, 122),
    "andesite": (136, 136, 136),
    "diorite": (188, 188, 188),
    "granite": (149, 103, 85),
    "deepslate": (80, 80, 82),
    "tuff": (108, 109, 102),
    "calcite": (223, 224, 220),
    "basalt": (73, 72, 77),
    "blackstone": (42, 36, 41),
    "bricks": (150, 97, 83),
    "mud_bricks": (137, 103, 79),
    "nether_bricks": (44, 21, 26),
    "sand": (219, 207, 163),
    "sandstone": (216, 203, 155),
    "red_sand": (190, 102, 33),
    "red_sandstone": (186, 99, 29),
    "gravel": (131, 127, 126),
    "dirt": (134, 96, 67),
    "grass_block": (95, 159, 53),
    "podzol": (91, 63, 24),
    "clay": (160, 166, 179),
    "snow": (249, 254, 254),
    "ice": (145, 183, 253),
    "obsidian": (15, 10, 24),
    "quartz": (235, 229, 222),
    "prismarine": (99, 156, 151),
    "dark_prismarine": (51, 91, 75),
    "purpur": (169, 125, 169),
    "end_stone": (219, 222, 158),
    "netherrack": (97, 38, 38),
    "glowstone": (171, 131, 84),
    "sea_lantern": (172, 199, 190),
    "lantern": (230, 170, 80),
    "torch": (255, 216, 90),
    "copper": (192, 107, 79),
    "oxidized": (82, 162, 132),
    "iron": (220, 220, 220),
    "gold": (246, 208, 61),
    "diamond": (98, 237, 228),
    "emerald": (42, 203, 87),
    "lapis": (30, 67, 140),
    "redstone": (175, 24, 5),
    "coal": (16, 15, 15),
    "amethyst": (133, 97, 191),
    "glass": (190, 225, 235),
    "water": (63, 118, 228),
    "lava": (207, 92, 15),
    "hay": (166, 139, 12),
    "bookshelf": (117, 94, 59),
    "terracotta": (152, 94, 67),
    "mud": (60, 57, 60),
    "moss": (89, 109, 45),
    "smooth_stone": (158, 158, 158),
}


def _dye_colour(name: str) -> Rgb | None:
    if not any(kind in name for kind in DYED_KINDS):
        return None
    matches = [dye for dye in DYES if name.startswith(dye + "_")]
    return DYES[max(matches, key=len)] if matches else None


def _fallback_colour(name: str) -> Rgb:
    """A stable muted colour for blocks the table does not know (e.g. modded)."""
    seed = zlib.crc32(name.encode("utf-8"))
    return (90 + seed % 90, 90 + (seed >> 8) % 90, 90 + (seed >> 16) % 90)


def block_colour(block: str) -> Rgb:
    name = block_path(block)
    dyed = _dye_colour(name)
    if dyed is not None:
        return dyed
    matches = [key for key in MATERIALS if key in name]
    return MATERIALS[max(matches, key=len)] if matches else _fallback_colour(name)
