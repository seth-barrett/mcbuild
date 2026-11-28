"""Block textures: copied out of a local Minecraft client jar, then looked up per block face."""

import re
import zipfile
from pathlib import Path
from typing import Iterator

from PIL import Image

from mcbuild.assets import MOD_DIR, mod_file
from mcbuild.blocks import parse_block
from mcbuild.colors import block_colour

TEXTURE_DIR = Path(".cache") / "textures"
JAR_PREFIX = "assets/minecraft/textures/block/"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_TEXTURE_BYTES = 2_000_000
MAX_TEXTURES = 5000
MAX_TEXTURE_SIDE = 4096  # widest texture accepted...
MAX_FRAMES = 512         # ...and animated textures (tall strips of square frames) up to this many frames
TEXTURE_SIZE = 16
GLASS_ALPHA = 110

_SAFE_NAME = re.compile(r"[a-z0-9_]+\.png")
_VERSION = re.compile(r"\d+(\.\d+)+")

SHAPE_SUFFIXES = (
    "_stairs", "_slab", "_wall", "_fence_gate", "_fence", "_pane", "_trapdoor", "_carpet",
    "_pressure_plate", "_button",
)
RENAMES = {
    "smooth_quartz": "quartz_block_bottom",
    "quartz": "quartz_block_side",
    "smooth_sandstone": "sandstone_top",
    "smooth_red_sandstone": "red_sandstone_top",
    "snow_block": "snow",
    "magma_block": "magma",
    "water": "water_still",
    "lava": "lava_still",
    "moss": "moss_block",
}
# Greyscale textures the game colours by biome; plains colours are used.
GRASS_TINT = (145, 189, 89)
FOLIAGE_TINT = (119, 171, 47)
BLOCK_TINTS = {
    "water": (63, 118, 228), "bubble_column": (63, 118, 228), "birch_leaves": (128, 167, 85),
    "spruce_leaves": (97, 153, 97), "lily_pad": (32, 128, 48), "redstone_wire": (200, 30, 20),
    "vine": FOLIAGE_TINT,
}
TINTED = ("grass_block_top", "short_grass", "tall_grass_top", "tall_grass_bottom", "fern", "vine",
          "water_still", "water_flow")
UNTINTED_LEAVES = ("cherry_leaves", "azalea_leaves", "flowering_azalea_leaves")


def tint_for(block: str) -> tuple[int, int, int]:
    """The colour the game multiplies into a block's tinted faces."""
    name = parse_block(block)[0].split(":", 1)[1]
    if name in BLOCK_TINTS:
        return BLOCK_TINTS[name]
    return FOLIAGE_TINT if name.endswith("_leaves") else GRASS_TINT


def legacy_tinted(key: str) -> bool:
    """Whether a texture looked up by block name needs the biome tint applied."""
    return key in TINTED or (key.endswith("_leaves") and key not in UNTINTED_LEAVES)


class TextureError(Exception):
    """Raised when textures cannot be found or extracted."""


def find_client_jar(roots: list[Path]) -> Path:
    """The newest ``<version>/<version>.jar`` under any launcher versions folder."""
    found = [
        jar for root in roots if root.is_dir()
        for jar in root.glob("*/*.jar") if jar.stem == jar.parent.name and _VERSION.fullmatch(jar.stem)
    ]
    if not found:
        raise TextureError("no Minecraft client jar found; pass --jar PATH")
    return max(found, key=lambda jar: tuple(int(part) for part in jar.stem.split(".")))


def extract_textures(jar: Path, dest: Path = TEXTURE_DIR) -> int:
    """Copy vanilla block textures out of a client jar. Returns how many were written.

    Only flat ``<name>.png`` entries under the block-texture folder are taken,
    so a crafted archive cannot write outside ``dest``.
    """
    try:
        archive = zipfile.ZipFile(jar)
    except (OSError, zipfile.BadZipFile) as error:
        raise TextureError(f"cannot open {jar}: {error}") from error
    written = 0
    with archive:
        dest.mkdir(parents=True, exist_ok=True)
        for info in archive.infolist():
            name = info.filename[len(JAR_PREFIX):] if info.filename.startswith(JAR_PREFIX) else ""
            if not _SAFE_NAME.fullmatch(name) or info.file_size > MAX_TEXTURE_BYTES:
                continue
            data = archive.read(info)
            if not data.startswith(PNG_SIGNATURE):
                continue
            (dest / name).write_bytes(data)
            written += 1
            if written >= MAX_TEXTURES:
                break
    if written == 0:
        raise TextureError(f"{jar} holds no block textures")
    return written


def _base_names(name: str) -> Iterator[str]:
    """Texture stems to try for a block name, most specific first."""
    yield name
    if name.endswith("_wood"):
        yield name[: -len("_wood")] + "_log"
    if name.endswith("_hyphae"):
        yield name[: -len("_hyphae")] + "_stem"
    for suffix in SHAPE_SUFFIXES:
        if name.endswith(suffix):
            base = name[: -len(suffix)]
            yield from (base, base + "s", base + "_planks", base + "_block", base + "_wool")
            return


def _face_names(name: str, face: str, props: dict[str, str]) -> Iterator[str]:
    if name.endswith("_door"):
        yield name + ("_top" if props.get("half") == "upper" else "_bottom")
    for base in _base_names(name):
        stem = RENAMES.get(base, base)
        if face == "top":
            yield stem + "_top"
            if "nylium" in stem or stem == "podzol" or stem == "mycelium":
                yield stem
        else:
            yield stem + "_side"
        yield stem


class TextureSet:
    """Looks up a 16x16 RGBA texture for a block face, falling back to a flat colour."""

    def __init__(self, directory: Path | None = TEXTURE_DIR, mods: Path | None = MOD_DIR) -> None:
        self._directory = directory if directory is not None and directory.is_dir() else None
        self._mods = mods if mods is not None and mods.is_dir() else None
        self._stems = (
            frozenset(path.stem for path in self._directory.glob("*.png")) if self._directory else frozenset()
        )
        self._cache: dict[str, Image.Image] = {}
        self._opaque: dict[str, bool] = {}
        self._broken: set[str] = set()

    @property
    def available(self) -> bool:
        return bool(self._stems)

    def face(self, block: str, face: str) -> tuple[str, Image.Image]:
        """Return ``(cache key, image)`` for the block's ``'top'`` or ``'side'`` face."""
        block_id, props = parse_block(block)
        name = block_id.split(":", 1)[1]
        if block_id.startswith("minecraft:"):
            for stem in _face_names(name, face, dict(props)):
                if stem in self._stems:
                    return stem, self._load(stem)
        return self._flat(block_id, name)

    def _file(self, key: str) -> Path | None:
        """The PNG behind a texture key: a vanilla stem, or a mod's 'namespace:block/path'."""
        if ":" in key:
            path = mod_file(self._mods, key, "textures/block", "png") if self._mods is not None else None
            return path if path is not None and path.is_file() else None
        return self._directory / f"{key}.png" if self._directory is not None and key in self._stems else None

    def _load(self, stem: str) -> Image.Image:
        if stem not in self._cache:
            path = self._file(stem)
            assert path is not None
            with Image.open(path) as source:
                if source.width > MAX_TEXTURE_SIDE or source.height > MAX_TEXTURE_SIDE * MAX_FRAMES:
                    raise TextureError(f"texture {stem}.png is {source.size}, larger than expected")
                side = min(source.width, source.height)  # animated textures stack frames vertically
                image = source.crop((0, 0, side, side)).convert("RGBA")
            self._cache[stem] = image.resize((TEXTURE_SIZE, TEXTURE_SIZE), Image.NEAREST)
        return self._cache[stem]

    def _readable(self, key: str) -> bool:
        """Whether the texture exists and decodes; a broken file (seen in some mods) is remembered
        and drawn as the block's flat colour instead of stopping the whole render."""
        if key in self._broken or self._file(key) is None:
            return False
        try:
            self._load(key)
        except (OSError, SyntaxError, ValueError, TextureError, Image.DecompressionBombError):
            self._broken.add(key)
            return False
        return True

    def get(self, key: str, block: str) -> tuple[str, Image.Image]:
        """A texture by name (or a key from ``face``), else the block's flat colour."""
        if key.startswith("flat:"):
            block_id = key[len("flat:"):]
            return self._flat(block_id, block_id.split(":", 1)[-1])
        if self._readable(key):
            return key, self._load(key)
        block_id = parse_block(block)[0]
        return self._flat(block_id, block_id.split(":", 1)[1])

    def is_opaque(self, key: str) -> bool:
        """Whether a texture has no see-through pixels; unknown names count as opaque."""
        if key not in self._opaque:
            if key.startswith("flat:") or self._readable(key):
                alpha = self.get(key, "minecraft:stone")[1].getextrema()[3]
                self._opaque[key] = alpha[0] == 255
            else:
                self._opaque[key] = True
        return self._opaque[key]

    def _flat(self, block_id: str, name: str) -> tuple[str, Image.Image]:
        key = f"flat:{block_id}"
        if key not in self._cache:
            alpha = GLASS_ALPHA if "glass" in name else 255
            self._cache[key] = Image.new("RGBA", (TEXTURE_SIZE, TEXTURE_SIZE), (*block_colour(block_id), alpha))
        return key, self._cache[key]
