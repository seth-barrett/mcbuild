"""Minecraft's own block states and block models, read from a local client jar.

A block state such as ``oak_stairs[facing=south]`` resolves, the way the game
resolves it, to one or more model parts: each is a model's elements (boxes
measured in 1/16ths of a block, with a texture and UV area per face) plus the
whole-model x/y rotation the block-state file asks for.
"""

import io
import json
import math
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Mapping

from PIL import Image

from mcbuild.blocks import parse_block

ASSET_DIR = Path(".cache")
MOD_DIR = ASSET_DIR / "mods"            # modded block assets, one folder per mod namespace
JAR_STATES = "assets/minecraft/blockstates/"
JAR_MODELS = "assets/minecraft/models/block/"
MAX_JSON_BYTES = 256_000
MAX_JSON_FILES = 8000
MAX_PARENT_DEPTH = 12
MAX_TEXTURE_HOPS = 8
MAX_ELEMENTS = 256
MAX_PARTS = 64
COORD_LIMIT = 48.0
FACE_NAMES = ("down", "up", "north", "south", "west", "east")
RIGHT_ANGLES = (0, 90, 180, 270)
# Values the game uses when a property is not written out; tried in order.
PREFERRED_DEFAULTS: Mapping[str, tuple[str, ...]] = {
    "half": ("bottom", "lower"),
    "type": ("bottom", "single"),
    "shape": ("straight", "north_south"),
    "axis": ("y",),
    "hinge": ("left",),
    "face": ("floor", "wall"),
    "facing": ("north", "down"),
    "part": ("foot", "lower"),
    "attachment": ("floor",),
}

# Blocks whose game default differs from the first value listed in their file.
BLOCK_DEFAULTS: Mapping[str, Mapping[str, str]] = {
    "hopper": {"facing": "down"},
    "end_rod": {"facing": "up"},
    "lightning_rod": {"facing": "up"},
    "amethyst_cluster": {"facing": "up"},
    "lever": {"face": "wall"},
    "grindstone": {"face": "wall"},
    "observer": {"facing": "south"},
    "campfire": {"lit": "true"},
    "soul_campfire": {"lit": "true"},
    "redstone_torch": {"lit": "true"},
    "redstone_wall_torch": {"lit": "true"},
}
BLOCK_DEFAULT_ENDINGS: Mapping[str, Mapping[str, str]] = {
    "_amethyst_bud": {"facing": "up"},
    "_button": {"face": "wall"},
}

_SAFE_STEM = re.compile(r"[a-z0-9_]+")
_SAFE_JSON = re.compile(r"[a-z0-9_]+\.json")
_SAFE_NAMESPACE = re.compile(r"[a-z0-9_.-]+")
_SAFE_SEGMENT = re.compile(r"[a-z0-9_.-]+")
# Files taken from mod jars: assets/<namespace>/<kind>/<path>.<extension>
_MOD_ENTRY = re.compile(
    r"assets/(?P<ns>[a-z0-9_.-]+)/(?P<kind>blockstates|models/block|textures/block)/"
    r"(?P<path>(?:[a-z0-9_.-]+/)*[a-z0-9_.-]+)\.(?P<ext>json|png)")
MOD_KIND_EXTENSION = {"blockstates": "json", "models/block": "json", "textures/block": "png"}
MAX_PNG_BYTES = 2_000_000
MAX_MOD_FILES = 200_000
MAX_MOD_BYTES = 1_500_000_000
MAX_SEGMENTS = 8                 # folders deep a mod asset may be
MAX_PATH_LENGTH = 240            # longest cache path written (Windows without long paths stops at 260)
PNG_START = b"\x89PNG\r\n\x1a\n"


class AssetError(Exception):
    """Raised when block models cannot be read from a jar."""


@dataclass(frozen=True)
class Face:
    direction: str
    texture: str  # a texture name, or '' when the model's texture cannot be found
    uv: tuple[float, float, float, float] | None  # in 1/16ths; None means work it out from the box
    rotation: int
    cullface: str | None
    tinted: bool


@dataclass(frozen=True)
class ElementRotation:
    origin: tuple[float, float, float]
    axis: str
    angle: float
    rescale: bool


@dataclass(frozen=True)
class Element:
    start: tuple[float, float, float]
    end: tuple[float, float, float]
    faces: tuple[Face, ...]
    rotation: ElementRotation | None
    shade: bool


@dataclass(frozen=True)
class ModelPart:
    elements: tuple[Element, ...]
    x: int
    y: int
    uvlock: bool
    particle: str = ""  # the model's representative texture, used for blocks drawn in code


def _copy_json(archive: zipfile.ZipFile, prefix: str, dest: Path) -> int:
    """Copy flat ``<name>.json`` entries under ``prefix`` that hold a JSON object."""
    dest.mkdir(parents=True, exist_ok=True)
    written = 0
    for info in archive.infolist():
        name = info.filename[len(prefix):] if info.filename.startswith(prefix) else ""
        if not _SAFE_JSON.fullmatch(name) or info.file_size > MAX_JSON_BYTES:
            continue
        try:
            data = archive.read(info)
            parsed = json.loads(data.decode("utf-8"))
        except (zipfile.BadZipFile, OSError, UnicodeDecodeError, ValueError, RecursionError):
            continue
        if not isinstance(parsed, dict):
            continue
        (dest / name).write_bytes(data)
        written += 1
        if written >= MAX_JSON_FILES:
            break
    return written


def extract_models(jar: Path, root: Path = ASSET_DIR) -> tuple[int, int]:
    """Copy vanilla block-state and block-model files out of a client jar.

    Returns ``(block states, models)`` copied. Only flat JSON names are taken,
    so a crafted archive cannot write outside ``root``.
    """
    try:
        archive = zipfile.ZipFile(jar)
    except (OSError, zipfile.BadZipFile) as error:
        raise AssetError(f"cannot open {jar}: {error}") from error
    with archive:
        states = _copy_json(archive, JAR_STATES, root / "blockstates")
        models = _copy_json(archive, JAR_MODELS, root / "models" / "block")
    return states, models


def _read_json(path: Path) -> dict | None:
    try:
        if path.stat().st_size > MAX_JSON_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and abs(number) <= COORD_LIMIT else None


def _vector(value: object) -> tuple[float, float, float] | None:
    if not isinstance(value, list) or len(value) != 3:
        return None
    numbers = [_number(item) for item in value]
    if any(number is None for number in numbers):
        return None
    return (numbers[0], numbers[1], numbers[2])  # type: ignore[return-value]


def split_reference(reference: object) -> tuple[str, str] | None:
    """'create:block/casing' -> ('create', 'block/casing'); no namespace means 'minecraft', as in
    the game. None for anything that is not a plain, safe resource path."""
    if not isinstance(reference, str) or not reference:
        return None
    namespace, _, path = reference.rpartition(":")
    namespace = namespace or "minecraft"
    if not _safe_segment(namespace) or not all(_safe_segment(segment) for segment in path.split("/")):
        return None
    return namespace, path


def _safe_segment(segment: str) -> bool:
    """A plain name: allowed characters only, and no leading or trailing dot (Windows drops trailing
    dots, so 'foo.' would land on 'foo'), which also rules out '.' and '..'."""
    return bool(_SAFE_SEGMENT.fullmatch(segment)) and not segment.startswith(".") and not segment.endswith(".")


def _model_stem(reference: object) -> str | None:
    """A model or texture reference as a lookup key: vanilla 'block/oak_stairs' (with or without
    'minecraft:') -> 'oak_stairs'; a mod's 'create:block/casing' -> 'create:block/casing'."""
    found = split_reference(reference)
    if found is None:
        return None
    namespace, path = found
    if namespace != "minecraft":
        return f"{namespace}:{path}"
    if not path.startswith("block/"):
        return None
    stem = path[len("block/"):]
    return stem if _SAFE_STEM.fullmatch(stem) else None


def mod_file(root: Path, key: str, kind: str, extension: str) -> Path | None:
    """Where a mod's asset is cached: <root>/<namespace>/<kind>/<path>.<extension>."""
    found = split_reference(key)
    if found is None or found[0] == "minecraft":
        return None
    namespace, path = found
    if kind != "blockstates":  # models and textures are referenced with their 'block/' folder
        if not path.startswith("block/"):
            return None
        path = path[len("block/"):]
    return root / namespace / kind / f"{path}.{extension}"


@dataclass(frozen=True)
class ModAssets:
    states: int
    models: int
    textures: int
    namespaces: int
    skipped_jars: int
    failed_writes: int = 0


def extract_mod_assets(jars: Iterable[Path], root: Path = MOD_DIR) -> ModAssets:
    """Copy block states, block models and block textures out of mod jars into ``root``.

    Only names made of safe path segments are taken (so a crafted archive cannot write outside
    ``root``), vanilla files a mod overrides are skipped, JSON must parse as an object and PNGs
    must look like PNGs, and sizes are capped. Nothing in the jars is run.
    """
    counts = {"blockstates": 0, "models/block": 0, "textures/block": 0}
    namespaces: set[str] = set()
    skipped, failed, total_files, total_bytes = 0, 0, 0, 0
    base = root.resolve()
    for jar in sorted(jars):
        try:
            archive = zipfile.ZipFile(jar)
        except (OSError, zipfile.BadZipFile):
            skipped += 1
            continue
        with archive:
            for info in archive.infolist():
                match = _MOD_ENTRY.fullmatch(info.filename)
                if match is None or match["ns"] == "minecraft" or MOD_KIND_EXTENSION[match["kind"]] != match["ext"]:
                    continue
                segments = match["path"].split("/")
                if len(segments) > MAX_SEGMENTS or not all(_safe_segment(s) for s in [match["ns"], *segments]):
                    continue
                limit = MAX_PNG_BYTES if match["ext"] == "png" else MAX_JSON_BYTES
                if info.file_size > limit or total_files >= MAX_MOD_FILES or total_bytes + info.file_size > MAX_MOD_BYTES:
                    continue
                try:
                    data = archive.read(info)
                except (zipfile.BadZipFile, OSError, NotImplementedError):
                    continue
                if len(data) > limit or not _valid_asset(data, match["ext"]):
                    continue
                dest = (root / match["ns"] / match["kind"] / f"{match['path']}.{match['ext']}").resolve()
                if not dest.is_relative_to(base) or len(str(dest)) > MAX_PATH_LENGTH:
                    continue
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data)
                except OSError:
                    failed += 1
                    continue
                counts[match["kind"]] += 1
                namespaces.add(match["ns"])
                total_files += 1
                total_bytes += len(data)
    return ModAssets(counts["blockstates"], counts["models/block"], counts["textures/block"], len(namespaces),
                     skipped, failed)


def _valid_asset(data: bytes, extension: str) -> bool:
    if extension == "png":
        if not data.startswith(PNG_START):
            return False
        try:  # some mods ship files with a PNG header that do not decode
            with Image.open(io.BytesIO(data)) as image:
                image.verify()
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            return False
        return True
    try:
        return isinstance(json.loads(data.decode("utf-8")), dict)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False


def _texture_stem(reference: object, textures: Mapping[str, object]) -> str:
    """Follow '#name' links through the model's texture map to a block texture name."""
    for _ in range(MAX_TEXTURE_HOPS):
        if not isinstance(reference, str):
            return ""
        if not reference.startswith("#"):
            return _model_stem(reference) or ""
        reference = textures.get(reference[1:])
    return ""


def _parse_face(direction: str, raw: object, textures: Mapping[str, object]) -> Face | None:
    if not isinstance(raw, dict):
        return None
    uv_raw = raw.get("uv")
    uv_numbers = [_number(v) for v in uv_raw] if isinstance(uv_raw, list) and len(uv_raw) == 4 else []
    uv = tuple(uv_numbers) if uv_numbers and all(n is not None for n in uv_numbers) else None
    rotation = raw.get("rotation", 0)
    cullface = raw.get("cullface")
    cullface = "down" if cullface == "bottom" else cullface
    return Face(
        direction=direction,
        texture=_texture_stem(raw.get("texture"), textures),
        uv=uv,  # type: ignore[arg-type]
        rotation=rotation if rotation in RIGHT_ANGLES else 0,
        cullface=cullface if cullface in FACE_NAMES else None,
        tinted="tintindex" in raw,
    )


def _parse_rotation(raw: object) -> ElementRotation | None:
    if not isinstance(raw, dict):
        return None
    origin, angle = _vector(raw.get("origin")), _number(raw.get("angle"))
    axis = raw.get("axis")
    if origin is None or angle is None or angle == 0 or abs(angle) > 45 or axis not in ("x", "y", "z"):
        return None
    return ElementRotation(origin, axis, angle, raw.get("rescale") is True)


def _parse_element(raw: object, textures: Mapping[str, object]) -> Element | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("faces"), dict):
        return None
    start, end = _vector(raw.get("from")), _vector(raw.get("to"))
    if start is None or end is None:
        return None
    faces = []
    for direction, face_raw in raw["faces"].items():
        face = _parse_face(direction, face_raw, textures) if direction in FACE_NAMES else None
        if face is not None:
            faces.append(face)
    return Element(start, end, tuple(faces), _parse_rotation(raw.get("rotation")), raw.get("shade", True) is not False)


def _prop_pairs(text: str) -> dict[str, str]:
    pairs = (item.split("=", 1) for item in text.split(",") if "=" in item)
    return {key.strip(): value.strip() for key, value in pairs}


def _condition_values(when: object) -> Iterator[tuple[str, str]]:
    """Every (property, value) a multipart condition mentions."""
    if not isinstance(when, dict):
        return
    for key, value in when.items():
        if key in ("OR", "AND") and isinstance(value, list):
            for inner in value:
                yield from _condition_values(inner)
        else:
            for option in str(value).lower().split("|"):
                yield key, option


def _condition_holds(when: object, state: Mapping[str, str]) -> bool:
    if when is None:
        return True
    if not isinstance(when, dict):
        return False
    if isinstance(when.get("OR"), list):
        return any(_condition_holds(inner, state) for inner in when["OR"])
    if isinstance(when.get("AND"), list):
        return all(_condition_holds(inner, state) for inner in when["AND"])
    return all(state.get(key) in str(value).lower().split("|") for key, value in when.items())


def _default(prop: str, values: list[str], block_id: str) -> str:
    if prop in ("north", "south", "east", "west"):
        return "none" if any(value in ("none", "low", "tall") for value in values) else "false"
    if prop == "up":
        return "true" if block_id.endswith("_wall") else "false"
    for candidate in PREFERRED_DEFAULTS.get(prop, ()):
        if candidate in values:
            return candidate
    return "false" if "false" in values else values[0]


def _full_state(props: Mapping[str, str], seen: Mapping[str, list[str]], block_id: str) -> dict[str, str]:
    """The block's properties with the game's defaults filled in for those not given."""
    name = block_id.split(":", 1)[1]
    overrides = dict(BLOCK_DEFAULTS.get(name, {}))
    for ending, values in BLOCK_DEFAULT_ENDINGS.items():
        if name.endswith(ending):
            overrides.update(values)
    state = {**overrides, **props}
    for prop, values in seen.items():
        if prop not in state and values:
            state[prop] = _default(prop, values, block_id)
    return state


def _remember(seen: dict[str, list[str]], prop: str, value: str) -> None:
    values = seen.setdefault(prop, [])
    if value not in values:
        values.append(value)


def _applies(entry: object) -> list[dict]:
    """A variant or multipart 'apply' is one model or a weighted list; the first choice is used."""
    choice = entry[0] if isinstance(entry, list) and entry else entry
    return [choice] if isinstance(choice, dict) and isinstance(choice.get("model"), str) else []


class BlockModels:
    """Resolves block states to model parts from files copied by ``extract_models``."""

    def __init__(self, root: Path | None = ASSET_DIR) -> None:
        states = root / "blockstates" if root is not None else None
        models = root / "models" / "block" if root is not None else None
        usable = states is not None and models is not None and states.is_dir() and models.is_dir()
        self._states_dir = states if usable else None
        self._models_dir = models if usable else None
        mods = root / "mods" if root is not None else None
        self._mods_dir = mods if usable and mods is not None and mods.is_dir() else None
        self._state_cache: dict[str, tuple[ModelPart, ...] | None] = {}
        self._model_cache: dict[str, tuple[tuple[Element, ...], str]] = {}

    @property
    def available(self) -> bool:
        return self._states_dir is not None and any(self._states_dir.glob("*.json"))

    def block_names(self) -> list[str]:
        """Every vanilla block the copied game data has a block state for, as plain names."""
        if self._states_dir is None:
            return []
        return sorted(path.stem for path in self._states_dir.glob("*.json") if _SAFE_STEM.fullmatch(path.stem))

    def modded_block_names(self) -> list[str]:
        """Every modded block with a cached block state, as 'namespace:name'."""
        if self._mods_dir is None:
            return []
        names = []
        for path in self._mods_dir.glob("*/blockstates/*.json"):
            namespace = path.parent.parent.name
            if _SAFE_NAMESPACE.fullmatch(namespace) and _SAFE_STEM.fullmatch(path.stem):
                names.append(f"{namespace}:{path.stem}")
        return sorted(names)

    def parts(self, block: str) -> tuple[ModelPart, ...] | None:
        """Model parts for a block state; None when the game data does not cover the block."""
        if block not in self._state_cache:
            self._state_cache[block] = self._resolve(block)
        return self._state_cache[block]

    def _resolve(self, block: str) -> tuple[ModelPart, ...] | None:
        block_id, props = parse_block(block)
        namespace, name = block_id.split(":", 1)
        if self._states_dir is None or not _SAFE_STEM.fullmatch(name):
            return None
        if namespace == "minecraft":
            state_file: Path | None = self._states_dir / f"{name}.json"
        elif self._mods_dir is not None and _SAFE_NAMESPACE.fullmatch(namespace):
            state_file = self._mods_dir / namespace / "blockstates" / f"{name}.json"
        else:
            state_file = None
        data = _read_json(state_file) if state_file is not None else None
        if data is None:
            return None
        if isinstance(data.get("variants"), dict):
            chosen = self._variant(data["variants"], props, block_id)
        elif isinstance(data.get("multipart"), list):
            chosen = self._multipart(data["multipart"], props, block_id)
        else:
            return None
        return tuple(self._part(entry) for entry in chosen[:MAX_PARTS])

    @staticmethod
    def _variant(variants: dict, props: Mapping[str, str], block_id: str) -> list[dict]:
        keys = {key: _prop_pairs(key) for key in variants if isinstance(key, str)}
        seen: dict[str, list[str]] = {}
        for pairs in keys.values():
            for prop, value in pairs.items():
                _remember(seen, prop, value)
        state = _full_state(props, seen, block_id)
        for key, pairs in keys.items():
            if all(state.get(prop) == value for prop, value in pairs.items()):
                return _applies(variants[key])
        return []

    @staticmethod
    def _multipart(cases: list, props: Mapping[str, str], block_id: str) -> list[dict]:
        seen: dict[str, list[str]] = {}
        for case in cases:
            if isinstance(case, dict):
                for prop, value in _condition_values(case.get("when")):
                    _remember(seen, prop, value)
        state = _full_state(props, seen, block_id)
        chosen: list[dict] = []
        for case in cases:
            if isinstance(case, dict) and _condition_holds(case.get("when"), state):
                chosen.extend(_applies(case.get("apply")))
        return chosen

    def _part(self, entry: dict) -> ModelPart:
        x, y = entry.get("x", 0), entry.get("y", 0)
        elements, particle = self._model(_model_stem(entry["model"]))
        return ModelPart(
            elements=elements,
            x=x if x in RIGHT_ANGLES else 0,
            y=y if y in RIGHT_ANGLES else 0,
            uvlock=entry.get("uvlock") is True,
            particle=particle,
        )

    def _model_file(self, key: str) -> dict | None:
        """A model's JSON by lookup key: a vanilla stem, or 'namespace:block/path' from a mod."""
        if ":" not in key:
            return _read_json(self._models_dir / f"{key}.json") if self._models_dir is not None else None
        if self._mods_dir is None:
            return None
        path = mod_file(self._mods_dir, key, "models/block", "json")
        return _read_json(path) if path is not None else None

    def _model(self, stem: str | None) -> tuple[tuple[Element, ...], str]:
        """A model's elements and particle texture, resolved through its parent models."""
        if stem is None or self._models_dir is None:
            return (), ""
        if stem not in self._model_cache:
            chain: list[dict] = []
            visited: set[str] = set()
            current: str | None = stem
            while current is not None and current not in visited and len(chain) < MAX_PARENT_DEPTH:
                visited.add(current)
                data = self._model_file(current)
                if data is None:
                    break
                chain.append(data)
                current = _model_stem(data.get("parent"))
            textures: dict[str, object] = {}
            for data in reversed(chain):
                if isinstance(data.get("textures"), dict):
                    textures.update(data["textures"])
            raw_elements = next((d["elements"] for d in chain if isinstance(d.get("elements"), list)), [])
            parsed = (_parse_element(raw, textures) for raw in raw_elements[:MAX_ELEMENTS])
            elements = tuple(element for element in parsed if element is not None)
            self._model_cache[stem] = (elements, _texture_stem("#particle", textures))
        return self._model_cache[stem]
