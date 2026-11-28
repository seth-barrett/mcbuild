"""Block states the game works out from neighbouring blocks.

Stairs turn into corner pieces where they meet, and fences, panes, bars and
walls join whatever they touch. The game recomputes these whenever a neighbour
changes, so a grid is resolved the same way before it is drawn or placed: what
is rendered is what the game ends up holding. Only values that differ from the
game's defaults are added, and properties already given are never changed.
"""

from typing import Mapping

from mcbuild.blocks import format_block, is_air, parse_block
from mcbuild.shapes import FULL, block_boxes, connecting_kind, is_cross_plant

Pos = tuple[int, int, int]
Entry = tuple[str, Mapping[str, str]]  # (block id, properties)

OFFSETS: Mapping[str, Pos] = {"north": (0, 0, -1), "east": (1, 0, 0), "south": (0, 0, 1), "west": (-1, 0, 0)}
CLOCKWISE = {"north": "east", "east": "south", "south": "west", "west": "north"}
COUNTER_CLOCKWISE = {after: before for before, after in CLOCKWISE.items()}
OPPOSITE = {"north": "south", "south": "north", "east": "west", "west": "east"}
AXIS = {"north": "z", "south": "z", "east": "x", "west": "x"}
# Blocks that fences, panes and walls never join, even though they are solid.
NO_CONNECT = ("leaves", "barrier", "pumpkin", "jack_o_lantern", "melon", "shulker_box")
# Block-sized blocks whose sides are not full solid squares in the game, so nothing joins them.
NOT_STURDY = frozenset((
    "chest", "trapped_chest", "ender_chest", "hopper", "composter", "ladder", "cactus", "farmland",
    "dirt_path", "scaffolding", "end_portal_frame", "stonecutter", "lectern", "enchanting_table",
    "bell", "brewing_stand", "daylight_detector", "conduit", "cake", "sea_pickle", "turtle_egg",
    "lever", "flower_pot", "decorated_pot", "grindstone", "dragon_egg", "bamboo", "pointed_dripstone",
    "amethyst_cluster", "big_dripleaf", "small_dripleaf", "azalea", "flowering_azalea", "snow",
    "frogspawn", "sniffer_egg", "calibrated_sculk_sensor", "sculk_sensor", "sculk_shrieker",
    "piston_head", "moving_piston", "honey_block",
))
NOT_STURDY_ENDINGS = (
    "_bed", "_button", "_sign", "_banner", "_head", "_skull", "_carpet", "_pressure_plate", "rail",
    "torch", "candle", "_trapdoor", "_door", "cauldron", "campfire", "anvil", "_amethyst_bud",
    "_fence_gate", "shulker_box", "_cake",
)
# Ground cover the game turns back to its base block when something opaque sits on it.
DECAYS_TO = {
    "crimson_nylium": "minecraft:netherrack", "warped_nylium": "minecraft:netherrack",
    "grass_block": "minecraft:dirt", "mycelium": "minecraft:dirt", "podzol": "minecraft:dirt",
}
SEE_THROUGH = ("glass", "leaves", "ice", "slime", "honey", "spawner", "barrier")
OPAQUE_LOOKALIKES = ("tinted_glass", "packed_ice", "blue_ice", "honeycomb_block")  # match a word above, block light
# Blocks resting on a wall that make it show its centre post.
POST_OVERRIDE = ("torch", "sign", "banner", "tripwire", "lantern", "chain", "end_rod", "candle")


def _step(pos: Pos, direction: str, up: int = 0) -> Pos:
    dx, _, dz = OFFSETS[direction]
    return (pos[0] + dx, pos[1] + up, pos[2] + dz)


def _name(entry: Entry) -> str:
    return entry[0].split(":", 1)[1]


def _is_full(entry: Entry) -> bool:
    """Whether every side of the block is a full solid square that fences and panes attach to."""
    name = _name(entry)
    if name in NOT_STURDY or name.endswith(NOT_STURDY_ENDINGS) or name.startswith("potted_"):
        return False
    return not is_cross_plant(entry[0]) and block_boxes(format_block(*entry)) == (FULL,)


def _sturdy_side(entry: Entry, side: str) -> bool:
    """Whether the block's side facing ``side`` is a full solid square."""
    name, props = _name(entry), entry[1]
    if name.endswith("_stairs"):
        return props.get("facing", "north") == side
    if name.endswith("_slab"):
        return props.get("type", "bottom") == "double"
    return _is_full(entry)


def _bottom_full(entry: Entry) -> bool:
    name, props = _name(entry), entry[1]
    if name.endswith("_stairs"):
        return props.get("half", "bottom") == "bottom"
    if name.endswith("_slab"):
        return props.get("type", "bottom") in ("bottom", "double")
    return _is_full(entry)


def _solid_join(entry: Entry, direction: str) -> bool:
    return not any(word in _name(entry) for word in NO_CONNECT) and _sturdy_side(entry, OPPOSITE[direction])


def _gate_joins(entry: Entry, direction: str) -> bool:
    return AXIS.get(entry[1].get("facing", "north")) == AXIS[CLOCKWISE[direction]]


def _fence_joins(fence: str, entry: Entry, direction: str) -> bool:
    name = _name(entry)
    if name.endswith("_fence_gate"):
        return _gate_joins(entry, direction)
    if name.endswith("_fence"):
        return (name == "nether_brick_fence") == (fence == "nether_brick_fence")
    return _solid_join(entry, direction)


def _pane_joins(entry: Entry, direction: str) -> bool:
    return connecting_kind(entry[0]) in ("pane", "bars", "wall") or _solid_join(entry, direction)


def _wall_joins(entry: Entry, direction: str) -> bool:
    if connecting_kind(entry[0]) in ("wall", "pane", "bars"):
        return True
    if _name(entry).endswith("_fence_gate"):
        return _gate_joins(entry, direction)
    return _solid_join(entry, direction)


def _stair_shape(parsed: Mapping[Pos, Entry], pos: Pos, props: Mapping[str, str]) -> str:
    """The game's corner rule: a stair bends to meet a perpendicular stair in front or behind."""
    facing, half = props.get("facing", "north"), props.get("half", "bottom")
    if facing not in OFFSETS:
        return "straight"

    def stair_at(direction: str) -> tuple[str, str] | None:
        entry = parsed.get(_step(pos, direction))
        if entry is None or not entry[0].endswith("_stairs"):
            return None
        return entry[1].get("facing", "north"), entry[1].get("half", "bottom")

    def turns(other: tuple[str, str] | None) -> bool:
        return other is not None and other[1] == half and other[0] in AXIS and AXIS[other[0]] != AXIS[facing]

    front = stair_at(facing)
    if turns(front) and stair_at(OPPOSITE[front[0]]) != (facing, half):  # type: ignore[index]
        return "outer_left" if front[0] == COUNTER_CLOCKWISE[facing] else "outer_right"  # type: ignore[index]
    back = stair_at(OPPOSITE[facing])
    if turns(back) and stair_at(back[0]) != (facing, half):  # type: ignore[index]
        return "inner_left" if back[0] == COUNTER_CLOCKWISE[facing] else "inner_right"  # type: ignore[index]
    return "straight"


def _covers_side(parsed: Mapping[Pos, Entry], above_pos: Pos, direction: str) -> bool:
    above = parsed.get(above_pos)
    if above is None:
        return False
    if _bottom_full(above):
        return True
    if connecting_kind(above[0]) == "wall":
        beside = parsed.get(_step(above_pos, direction))
        return beside is not None and _wall_joins(beside, direction)
    return False


def _wall_post(above: Entry | None, above_has_post: bool, sides: Mapping[str, str]) -> bool:
    """The game's rule for when a wall shows its taller centre post."""
    if above is not None and connecting_kind(above[0]) == "wall" and above_has_post:
        return True
    empty = {d: value == "none" for d, value in sides.items()}
    if all(empty.values()) or empty["north"] != empty["south"] or empty["east"] != empty["west"]:
        return True
    if (sides["north"] == "tall" and sides["south"] == "tall") or (sides["east"] == "tall" and sides["west"] == "tall"):
        return False
    return above is not None and (_bottom_full(above) or any(word in above[0] for word in POST_OVERRIDE))


def _wall_state(parsed: Mapping[Pos, Entry], pos: Pos, props: Mapping[str, str],
                posts: dict[Pos, bool]) -> dict[str, str]:
    above_pos = (pos[0], pos[1] + 1, pos[2])
    sides: dict[str, str] = {}
    for direction in OFFSETS:
        entry = parsed.get(_step(pos, direction))
        if direction in props:
            sides[direction] = props[direction]
        elif entry is None or not _wall_joins(entry, direction):
            sides[direction] = "none"
        else:
            sides[direction] = "tall" if _covers_side(parsed, above_pos, direction) else "low"
    above_has_post = posts.get(above_pos, True)
    up = props.get("up") or ("true" if _wall_post(parsed.get(above_pos), above_has_post, sides) else "false")
    posts[pos] = up == "true"
    computed = {d: value for d, value in sides.items() if value != "none"}
    if up == "false":
        computed["up"] = "false"
    return computed


def _joins(parsed: Mapping[Pos, Entry], pos: Pos, kind: str, name: str) -> dict[str, str]:
    """Fence, pane or bar connections: 'true' toward each neighbour it joins."""
    computed = {}
    for direction in OFFSETS:
        entry = parsed.get(_step(pos, direction))
        if entry is None:
            continue
        joined = _fence_joins(name, entry, direction) if kind == "fence" else _pane_joins(entry, direction)
        if joined:
            computed[direction] = "true"
    return computed


def _computed(parsed: Mapping[Pos, Entry], pos: Pos, posts: dict[Pos, bool]) -> dict[str, str]:
    block_id, props = parsed[pos]
    name = block_id.split(":", 1)[1]
    if name.endswith("_stairs"):
        shape = _stair_shape(parsed, pos, props)
        return {} if shape == "straight" else {"shape": shape}
    kind = connecting_kind(block_id)
    if kind is None:
        return {}
    if kind == "wall":
        return _wall_state(parsed, pos, props, posts)
    return _joins(parsed, pos, kind, name)


def _decayed(parsed: Mapping[Pos, Entry], pos: Pos, block_id: str) -> str | None:
    """What buried ground cover becomes: covered nylium turns to netherrack, grass to dirt."""
    base = DECAYS_TO.get(block_id.split(":", 1)[1])
    above = parsed.get((pos[0], pos[1] + 1, pos[2]))
    if base is None or above is None:
        return None
    # Light is blocked by any opaque block whose bottom face is solid: full cubes, slabs, stairs.
    name = _name(above)
    see_through = name not in OPAQUE_LOOKALIKES and any(word in name for word in SEE_THROUGH)
    blocks_light = _bottom_full(above) and not see_through
    return base if blocks_light else None


def resolve_states(grid: Mapping[Pos, str]) -> dict[Pos, str]:
    """The grid as the game will hold it: stair corners, fence/pane/bar/wall joins, buried
    ground cover turned to its base block."""
    parsed = {pos: parse_block(block) for pos, block in grid.items() if not is_air(block)}
    resolved = dict(grid)
    posts: dict[Pos, bool] = {}
    for pos in sorted(parsed, key=lambda p: -p[1]):  # top down, so each wall knows the one above
        block_id, props = parsed[pos]
        if not block_id.startswith("minecraft:"):
            continue  # a modded block may not have these properties; the game sets them itself
        decayed = _decayed(parsed, pos, block_id)
        if decayed is not None:
            resolved[pos] = decayed
            continue
        added = {key: value for key, value in _computed(parsed, pos, posts).items() if key not in props}
        if added:
            resolved[pos] = format_block(block_id, {**props, **added})
    return resolved
