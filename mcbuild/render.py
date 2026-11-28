"""Isometric preview images of a block grid, so a build can be checked before placing."""

from dataclasses import dataclass
from typing import Mapping

from PIL import Image, ImageDraw

from mcbuild.blocks import block_path, is_air, parse_block
from mcbuild.colors import Rgb, block_colour

Pos = tuple[int, int, int]
Grid = Mapping[Pos, str]

# view name -> (quarter turns, world direction of the left face, of the right face)
VIEWS: Mapping[str, tuple[int, str, str]] = {
    "se": (0, "south", "east"),
    "ne": (1, "east", "north"),
    "nw": (2, "north", "west"),
    "sw": (3, "west", "south"),
}

TARGET_WIDTH = 900
MIN_TILE, MAX_TILE = 4, 16
MARGIN = 12
LABEL_HEIGHT = 16
BACKGROUND = (236, 240, 244, 255)
LABEL_COLOUR = (40, 40, 40, 255)
SHADE_TOP, SHADE_LEFT, SHADE_RIGHT, SHADE_EDGE = 1.0, 0.8, 0.62, 0.5
THIN_KINDS = ("fence", "wall", "pane", "bars", "door", "torch", "lantern", "chain", "ladder", "sign")
ALPHA_GLASS, ALPHA_THIN, ALPHA_SOLID = 110, 170, 255


@dataclass(frozen=True)
class Shape:
    """How one block is drawn: its vertical extent (0..1) and opacity."""

    bottom: float
    top: float
    alpha: int

    @property
    def is_opaque_cube(self) -> bool:
        return self.alpha == ALPHA_SOLID and self.bottom == 0.0 and self.top == 1.0


def block_shape(block: str) -> Shape:
    name = block_path(block)
    props = parse_block(block)[1]
    if name.endswith("_slab"):
        kind = props.get("type", "bottom")
        if kind == "top":
            return Shape(0.5, 1.0, ALPHA_SOLID)
        if kind == "bottom":
            return Shape(0.0, 0.5, ALPHA_SOLID)
    if name.endswith("carpet") or name == "snow":
        return Shape(0.0, 0.15, ALPHA_SOLID)
    if "glass" in name:
        return Shape(0.0, 1.0, ALPHA_GLASS)
    if any(kind in name for kind in THIN_KINDS):
        return Shape(0.0, 1.0, ALPHA_THIN)
    return Shape(0.0, 1.0, ALPHA_SOLID)


def rotate_grid(grid: Grid, turns: int) -> dict[Pos, str]:
    """Rotate the grid a number of quarter turns about the vertical axis."""
    rotated = dict(grid)
    for _ in range(turns % 4):
        depth = max(z for _, _, z in rotated) + 1
        rotated = {(depth - 1 - z, y, x): block for (x, y, z), block in rotated.items()}
    return rotated


def _solid_cells(grid: Grid) -> dict[Pos, str]:
    solids = {pos: block for pos, block in grid.items() if not is_air(block)}
    if not solids:
        raise ValueError("nothing to render: the grid has no solid blocks")
    lo = [min(pos[i] for pos in solids) for i in range(3)]
    return {(x - lo[0], y - lo[1], z - lo[2]): block for (x, y, z), block in solids.items()}


def _tile_for(size_x: int, size_z: int) -> int:
    tile = max(MIN_TILE, min(MAX_TILE, TARGET_WIDTH // (size_x + size_z)))
    return tile - tile % 2


def _shade(colour: Rgb, factor: float, alpha: int) -> tuple[int, int, int, int]:
    return (int(colour[0] * factor), int(colour[1] * factor), int(colour[2] * factor), alpha)


def _draw_cube(draw: ImageDraw.ImageDraw, px: float, py: float, tile: int, block: str,
               faces: tuple[bool, bool, bool]) -> None:
    """Draw the visible faces of one block whose full-cube top corner is (px, py)."""
    shape = block_shape(block)
    colour = block_colour(block)
    half = tile / 2
    top_y = py + (1 - shape.top) * tile
    side = (shape.top - shape.bottom) * tile
    north, east = (px, top_y), (px + tile, top_y + half)
    south, west = (px, top_y + tile), (px - tile, top_y + half)
    edge = _shade(colour, SHADE_EDGE, shape.alpha) if tile >= 8 else None
    show_top, show_left, show_right = faces
    if show_left:
        quad = [west, south, (south[0], south[1] + side), (west[0], west[1] + side)]
        draw.polygon(quad, fill=_shade(colour, SHADE_LEFT, shape.alpha), outline=edge)
    if show_right:
        quad = [south, east, (east[0], east[1] + side), (south[0], south[1] + side)]
        draw.polygon(quad, fill=_shade(colour, SHADE_RIGHT, shape.alpha), outline=edge)
    if show_top:
        draw.polygon([north, east, south, west],
                     fill=_shade(colour, SHADE_TOP, shape.alpha), outline=edge)


def _visible_faces(cells: Mapping[Pos, str], opaque: frozenset[Pos], pos: Pos) -> tuple[bool, bool, bool]:
    x, y, z = pos
    covered = block_shape(cells[pos]).is_opaque_cube
    top = not (covered and (x, y + 1, z) in opaque)
    return (top, (x, y, z + 1) not in opaque, (x + 1, y, z) not in opaque)


def render_view(grid: Grid, view: str = "se") -> Image.Image:
    """Render one isometric view; ``view`` names the corner the camera sits at."""
    if view not in VIEWS:
        raise ValueError(f"unknown view '{view}' (choose from {', '.join(VIEWS)})")
    cells = _solid_cells(rotate_grid(grid, VIEWS[view][0]))
    size = [max(pos[i] for pos in cells) + 1 for i in range(3)]
    tile = _tile_for(size[0], size[2])
    half = tile / 2
    width = (size[0] + size[2]) * tile + 2 * MARGIN
    height = int((size[0] + size[2]) * half + (size[1] + 1) * tile) + 2 * MARGIN
    image = Image.new("RGBA", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(image, "RGBA")
    opaque = frozenset(pos for pos, block in cells.items() if block_shape(block).is_opaque_cube)
    origin_x, origin_y = MARGIN + size[2] * tile, MARGIN + size[1] * tile
    for pos in sorted(cells, key=lambda p: (p[0] + p[1] + p[2], p[1])):
        faces = _visible_faces(cells, opaque, pos)
        if not any(faces):
            continue
        x, y, z = pos
        px = origin_x + (x - z) * tile
        py = origin_y + (x + z) * half - (y + 1) * tile
        _draw_cube(draw, px, py, tile, cells[pos], faces)
    return image


def view_label(view: str) -> str:
    _, left, right = VIEWS[view]
    return f"{view.upper()} view: left face = {left}, right face = {right}"


def render_sheet(grid: Grid) -> Image.Image:
    """All four corner views in one labelled 2x2 image."""
    images = {view: render_view(grid, view) for view in VIEWS}
    cell_w = max(image.width for image in images.values())
    cell_h = max(image.height for image in images.values()) + LABEL_HEIGHT
    sheet = Image.new("RGBA", (cell_w * 2, cell_h * 2), BACKGROUND)
    draw = ImageDraw.Draw(sheet)
    for index, (view, image) in enumerate(images.items()):
        left, top = (index % 2) * cell_w, (index // 2) * cell_h
        draw.text((left + 6, top + 3), view_label(view), fill=LABEL_COLOUR)
        sheet.paste(image, (left + (cell_w - image.width) // 2, top + LABEL_HEIGHT))
    return sheet
