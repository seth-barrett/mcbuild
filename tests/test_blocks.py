import pytest

from mcbuild.blocks import BlockError, block_path, is_air, normalize_block, with_props


def test_adds_default_namespace_and_sorts_properties():
    assert normalize_block("oak_stairs[half=top,facing=east]") == "minecraft:oak_stairs[facing=east,half=top]"


def test_keeps_modded_namespace():
    assert normalize_block("create:andesite_casing") == "create:andesite_casing"


@pytest.mark.parametrize("text", [
    "stone\nsay hacked",
    "stone run op someone",
    "stone[facing=east] destroy",
    "stone;stop",
    "Stone",
    "",
    "stone[facing]",
])
def test_rejects_text_that_is_not_a_single_block_state(text):
    with pytest.raises(BlockError):
        normalize_block(text)


def test_rejects_non_string_block():
    with pytest.raises(BlockError):
        normalize_block(5)  # type: ignore[arg-type]


def test_with_props_overrides_existing_property():
    assert with_props("oak_stairs[facing=east]", facing="north") == "minecraft:oak_stairs[facing=north]"


def test_block_path_drops_namespace_and_state():
    assert block_path("minecraft:oak_stairs[facing=east]") == "oak_stairs"


def test_is_air_recognises_air_only():
    assert is_air("air") and is_air("minecraft:cave_air")
    assert not is_air("stone")
