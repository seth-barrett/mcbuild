"""The 3D shape of a block as boxes inside its unit cell, for rendering."""

from typing import Mapping

from mcbuild.blocks import block_path, parse_block

Box = tuple[float, float, float, float, float, float]  # x0, y0, z0, x1, y1, z1

FULL: Box = (0.0, 0.0, 0.0, 1.0, 1.0, 1.0)
DIRECTIONS: Mapping[str, tuple[int, int, int]] = {
    "north": (0, 0, -1), "south": (0, 0, 1), "east": (1, 0, 0), "west": (-1, 0, 0),
}
CROSS_PLANTS = (
    "roots", "fungus", "sapling", "short_grass", "tall_grass", "fern", "dead_bush", "sprouts",
    "dandelion", "poppy", "tulip", "orchid", "allium", "azure_bluet", "daisy", "cornflower",
    "lily_of_the_valley", "torchflower", "wither_rose", "sugar_cane", "berry_bush", "cobweb",
)
SEE_THROUGH = ("glass", "leaves", "ice", "slime", "honey_block", "spawner", "barrier")
# name fragment -> (half-width of the post, half-width of the arms, arm bottom, arm top)
CONNECTING: Mapping[str, tuple[float, float, float, float]] = {
    "fence": (0.125, 0.0625, 0.375, 0.9375),
    "wall": (0.25, 0.1875, 0.0, 0.875),
    "pane": (0.0625, 0.0625, 0.0, 1.0),
    "bars": (0.0625, 0.0625, 0.0, 1.0),
}
DOOR_THICKNESS = 0.1875
THIN_LAYERS: Mapping[str, float] = {"carpet": 0.0625, "pressure_plate": 0.0625, "rail": 0.0625}
SMALL_BOXES: Mapping[str, Box] = {
    "lantern": (0.3125, 0.0, 0.3125, 0.6875, 0.5625, 0.6875),
    "torch": (0.4375, 0.0, 0.4375, 0.5625, 0.625, 0.5625),
    "chain": (0.4375, 0.0, 0.4375, 0.5625, 1.0, 0.5625),
    "end_rod": (0.4375, 0.0, 0.4375, 0.5625, 1.0, 0.5625),
    "candle": (0.4375, 0.0, 0.4375, 0.5625, 0.375, 0.5625),
    "flower_pot": (0.3125, 0.0, 0.3125, 0.6875, 0.375, 0.6875),
}


def is_cross_plant(block: str) -> bool:
    name = block_path(block)
    if name.endswith("_block") or name.endswith("_stem") or "nylium" in name:
        return False
    return any(kind in name for kind in CROSS_PLANTS) or name.endswith("_mushroom")


def connecting_kind(block: str) -> str | None:
    """'fence', 'wall', 'pane' or 'bars' for blocks that join their neighbours."""
    name = block_path(block)
    if name.endswith("_fence_gate"):
        return None
    return next((kind for kind in CONNECTING if name.endswith(kind)), None)


def _stairs(props: Mapping[str, str]) -> tuple[Box, ...]:
    upside_down = props.get("half") == "top"
    base: Box = (0.0, 0.5, 0.0, 1.0, 1.0, 1.0) if upside_down else (0.0, 0.0, 0.0, 1.0, 0.5, 1.0)
    low, high = (0.0, 0.5) if upside_down else (0.5, 1.0)
    risers: Mapping[str, Box] = {
        "north": (0.0, low, 0.0, 1.0, high, 0.5),
        "south": (0.0, low, 0.5, 1.0, high, 1.0),
        "east": (0.5, low, 0.0, 1.0, high, 1.0),
        "west": (0.0, low, 0.0, 0.5, high, 1.0),
    }
    return (base, risers.get(props.get("facing", "north"), risers["north"]))


def _slab(props: Mapping[str, str]) -> tuple[Box, ...]:
    kind = props.get("type", "bottom")
    if kind == "double":
        return (FULL,)
    return ((0.0, 0.5, 0.0, 1.0, 1.0, 1.0),) if kind == "top" else ((0.0, 0.0, 0.0, 1.0, 0.5, 1.0),)


def _door(props: Mapping[str, str]) -> tuple[Box, ...]:
    t = DOOR_THICKNESS
    slabs: Mapping[str, Box] = {
        "north": (0.0, 0.0, 1.0 - t, 1.0, 1.0, 1.0),
        "south": (0.0, 0.0, 0.0, 1.0, 1.0, t),
        "east": (0.0, 0.0, 0.0, t, 1.0, 1.0),
        "west": (1.0 - t, 0.0, 0.0, 1.0, 1.0, 1.0),
    }
    return (slabs.get(props.get("facing", "north"), slabs["north"]),)


def _connecting(kind: str, connects: Mapping[str, bool]) -> tuple[Box, ...]:
    post, arm, bottom, top = CONNECTING[kind]
    lo, hi = 0.5 - arm, 0.5 + arm
    arms: Mapping[str, Box] = {
        "north": (lo, bottom, 0.0, hi, top, 0.5),
        "south": (lo, bottom, 0.5, hi, top, 1.0),
        "west": (0.0, bottom, lo, 0.5, top, hi),
        "east": (0.5, bottom, lo, 1.0, top, hi),
    }
    centre: Box = (0.5 - post, 0.0, 0.5 - post, 0.5 + post, 1.0, 0.5 + post)
    return (centre, *(arms[side] for side in DIRECTIONS if connects.get(side)))


def block_boxes(block: str, connects: Mapping[str, bool] | None = None) -> tuple[Box, ...]:
    """Boxes making up the block. ``connects`` says which sides a fence/wall/pane joins."""
    block_id, props = parse_block(block)
    name = block_id.split(":", 1)[1]
    kind = connecting_kind(block)
    if kind is not None:
        return _connecting(kind, connects or {})
    if name.endswith("_stairs"):
        return _stairs(props)
    if name.endswith("_slab"):
        return _slab(props)
    if name.endswith("_door"):
        return _door(props)
    if name.endswith("_trapdoor"):
        return ((0.0, 0.8125, 0.0, 1.0, 1.0, 1.0),) if props.get("half") == "top" else (
            (0.0, 0.0, 0.0, 1.0, 0.1875, 1.0),)
    if name == "snow":
        return ((0.0, 0.0, 0.0, 1.0, 0.125, 1.0),)
    for fragment, height in THIN_LAYERS.items():
        if name.endswith(fragment):
            return ((0.0, 0.0, 0.0, 1.0, height, 1.0),)
    small = _small_kind(name)
    return (SMALL_BOXES[small],) if small else (FULL,)


def _small_kind(name: str) -> str | None:
    """Which small-box shape a block uses, matched on whole names (so sea_lantern is a full block)."""
    if name in ("lantern", "soul_lantern"):
        return "lantern"
    if name.endswith("torch"):
        return "torch"
    if name in ("chain", "end_rod"):
        return name
    if name == "candle" or name.endswith("_candle"):
        return "candle"
    if name == "flower_pot" or name.startswith("potted_"):
        return "flower_pot"
    return None


def occludes(block: str) -> bool:
    """Whether the block is a full opaque cube that hides whatever is behind it."""
    name = block_path(block)
    if is_cross_plant(block) or any(kind in name for kind in SEE_THROUGH):
        return False
    return block_boxes(block) == (FULL,)
