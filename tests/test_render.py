import pytest

from mcbuild.colors import DYES, MATERIALS, block_colour
from mcbuild.render import (
    ALPHA_GLASS, ALPHA_THIN, VIEWS, block_shape, render_sheet, render_view, rotate_grid, view_label,
)

HOUSE = {
    **{(x, y, z): "minecraft:oak_planks" for x in range(4) for y in range(3) for z in range(5)},
    (1, 1, 4): "minecraft:glass_pane",
    (2, 3, 2): "minecraft:stone_slab",
    (0, 3, 0): "minecraft:red_carpet",
    (3, 3, 4): "minecraft:lantern",
    (9, 0, 9): "minecraft:air",
}


def test_render_view_draws_something_for_every_corner():
    for view in VIEWS:
        image = render_view(HOUSE, view)
        assert image.width > 0 and image.height > 0
        assert len(image.getcolors(maxcolors=1_000_000)) > 3


def test_views_of_an_asymmetric_build_differ():
    assert render_view(HOUSE, "se").tobytes() != render_view(HOUSE, "nw").tobytes()


def test_sheet_holds_all_four_views():
    single = render_view(HOUSE, "se")
    sheet = render_sheet(HOUSE)
    assert sheet.width >= single.width * 2 and sheet.height >= single.height * 2


def test_large_builds_still_render_with_a_small_tile():
    big = {(x, 0, z): "minecraft:stone" for x in range(150) for z in range(150)}
    assert render_view(big).width < 1400


def test_unknown_view_and_empty_grid_are_rejected():
    with pytest.raises(ValueError, match="unknown view"):
        render_view(HOUSE, "up")
    with pytest.raises(ValueError, match="nothing to render"):
        render_view({(0, 0, 0): "minecraft:air"})


def test_four_quarter_turns_return_the_original_grid():
    assert rotate_grid(HOUSE, 4) == HOUSE
    assert rotate_grid(HOUSE, 1) != HOUSE


def test_view_label_names_the_visible_faces():
    assert view_label("se") == "SE view: left face = south, right face = east"


def test_block_shapes_for_partial_and_transparent_blocks():
    assert (block_shape("oak_slab").bottom, block_shape("oak_slab").top) == (0.0, 0.5)
    assert (block_shape("oak_slab[type=top]").bottom, block_shape("oak_slab[type=top]").top) == (0.5, 1.0)
    assert block_shape("oak_slab[type=double]").is_opaque_cube
    assert block_shape("glass").alpha == ALPHA_GLASS
    assert block_shape("oak_fence").alpha == ALPHA_THIN
    assert block_shape("white_carpet").top < 0.5
    assert block_shape("stone").is_opaque_cube


def test_colour_lookup_prefers_the_most_specific_material():
    assert block_colour("dark_oak_planks") == MATERIALS["dark_oak"]
    assert block_colour("oak_planks") == MATERIALS["oak"]
    assert block_colour("sandstone_stairs[facing=east]") == MATERIALS["sandstone"]
    assert block_colour("oak_leaves") == MATERIALS["leaves"]


def test_dyed_blocks_use_the_dye_colour():
    assert block_colour("light_blue_wool") == DYES["light_blue"]
    assert block_colour("red_concrete") == DYES["red"]
    assert block_colour("red_sandstone") == MATERIALS["red_sandstone"]


def test_unknown_blocks_get_a_stable_fallback_colour():
    first = block_colour("somemod:mystery_widget")
    assert first == block_colour("somemod:mystery_widget")
    assert all(90 <= channel < 180 for channel in first)
