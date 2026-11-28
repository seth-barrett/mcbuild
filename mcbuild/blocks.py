"""Block-state strings: parsing, validation and property helpers.

Every block that reaches a server command passes through ``normalize_block``,
whose strict pattern (no spaces, quotes or newlines) is what keeps blueprint
text from injecting extra commands.
"""

import re
from types import MappingProxyType
from typing import Mapping

AIR = "minecraft:air"
DEFAULT_NAMESPACE = "minecraft"

_BLOCK_RE = re.compile(
    r"^(?:(?P<ns>[a-z0-9_.-]+):)?"
    r"(?P<path>[a-z0-9_/.-]+)"
    r"(?:\[(?P<props>[a-z0-9_]+=[a-z0-9_]+(?:,[a-z0-9_]+=[a-z0-9_]+)*)\])?$"
)


class BlockError(ValueError):
    """Raised when a block string is not a valid block state."""


def parse_block(text: str) -> tuple[str, Mapping[str, str]]:
    """Split a block string into its namespaced id and its properties."""
    if not isinstance(text, str):
        raise BlockError(f"block must be a string, got {type(text).__name__}")
    match = _BLOCK_RE.fullmatch(text.strip())
    if match is None:
        raise BlockError(
            f"invalid block '{text}' (expected e.g. 'oak_planks' or "
            "'minecraft:oak_stairs[facing=east]')"
        )
    namespace = match.group("ns") or DEFAULT_NAMESPACE
    block_id = f"{namespace}:{match.group('path')}"
    raw_props = match.group("props")
    pairs = (item.split("=", 1) for item in raw_props.split(",")) if raw_props else ()
    return block_id, MappingProxyType({key: value for key, value in pairs})


def format_block(block_id: str, props: Mapping[str, str]) -> str:
    if not props:
        return block_id
    joined = ",".join(f"{key}={props[key]}" for key in sorted(props))
    return f"{block_id}[{joined}]"


def normalize_block(text: str) -> str:
    """Return the canonical form: namespaced id with sorted properties."""
    block_id, props = parse_block(text)
    return format_block(block_id, props)


def with_props(block: str, **props: str) -> str:
    """Return ``block`` with the given properties set, overriding existing ones."""
    block_id, existing = parse_block(block)
    return format_block(block_id, {**existing, **props})


def block_id_of(block: str) -> str:
    return parse_block(block)[0]


def block_path(block: str) -> str:
    """The id without namespace or properties, e.g. 'oak_stairs'."""
    return block_id_of(block).split(":", 1)[1]


def is_air(block: str) -> bool:
    return block_path(block) in ("air", "cave_air", "void_air")
