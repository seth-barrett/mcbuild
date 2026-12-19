"""Which blocks a picture's build is made of, found by comparing it with the game's textures.

The build is cut out of the picture (as for ``compare``) and split into patches
about one block across. Each patch is matched to the full-block texture whose
average colour and graininess are closest in a perceptual colour space (Lab),
allowing the patch to be darker or lighter than the texture within the range
that face shading and lighting produce. Results are shares of the build's area,
overall and by height, plus a picture repainted with the matched textures so
wrong matches are easy to spot.
"""

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Iterable, Sequence

from PIL import Image, ImageChops, ImageDraw

from mcbuild.assets import BlockModels
from mcbuild.textures import TextureSet, tint_for

RGB = tuple[int, int, int]
Lab = tuple[float, float, float]
Box = tuple[int, int, int, int]

SAMPLE = 8                      # patches and textures are compared at this many pixels across
TONES = 3                       # darkest, middle and lightest thirds of each patch are compared
# Brightness a patch may have relative to its texture, as a factor on the picture's (gamma-encoded)
# values, the way the game shades faces: 0.5 to 1.2, covering its 0.6 / 0.8 / 1.0 face shading.
SHADES = tuple(round(0.5 + 0.05 * i, 2) for i in range(15))
USUAL_SHADE = 0.85              # the middle of the game's face shading (0.6 to 1.0)
GAMMA = 2.2                     # a factor on gamma-encoded values is this power of it in linear light
SHADE_REACH = 2                 # shade levels tried either side of the one that matches brightness
MAX_PATCHES = 6000              # more patches than this would take minutes; the patch is enlarged
SHORTLIST_ABOVE = 2000          # libraries bigger than this (modded) are first cut down...
SHORTLIST = 400                 # ...to this many, scored at one shade only, before full matching
SHADE_PENALTY = 4.0             # colour distance added per unit of log-brightness away from usual
CONTRAST_WEIGHT = 0.5           # how much a difference in graininess counts against a match
MIN_COVER = 0.6                 # a patch must be at least this much build to be matched
AUTO_BLOCKS = 70                # automatic patch size: the build's height in pixels over this
MIN_PATCH, MAX_PATCH = 6, 48
TOP_BLOCKS = 12
ZONES = ("top", "upper", "middle", "lower", "bottom")
FULL = (0.0, 0.0, 0.0)
UNIT = (16.0, 16.0, 16.0)
# Blocks that are full cubes but are machines, technical blocks or ores, not building material.
EXCLUDED = (
    "_ore", "command_block", "structure_block", "jigsaw", "barrier", "spawner", "infested_", "furnace",
    "dispenser", "dropper", "observer", "crafter", "crafting_table", "smithing_table", "fletching_table",
    "cartography_table", "loom", "barrel", "beehive", "bee_nest", "piston", "sculk", "target", "tnt",
    "note_block", "jukebox", "respawn_anchor", "vault", "test_", "budding_", "suspicious_", "bookshelf",
    "coral", "ancient_debris", "smoker", "sponge", "lodestone", "reinforced_deepslate", "dried_kelp",
    "honeycomb_block", "slime_block", "frogspawn", "conduit", "bedrock", "end_portal_frame",
)
WHITE_BALANCE_ROUNDS = 2        # times the picture's colour cast is re-estimated from the matches
GOOD_FIT = 15.0                 # only matches closer than this are used to estimate the colour cast
MAX_GAIN = 1.6                  # the largest colour cast (per channel) that is corrected
GREY_CHROMA = 16.0              # picture patches this colourless are assumed to be grey stone, for the cast
NEUTRAL_CHROMA = 6.0            # textures this colourless are trusted for refining the cast
GREY_LIGHTNESS = (12.0, 88.0)   # ...as long as they are neither near black nor near white


def _to_linear(value: int) -> float:
    c = value / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


LINEAR = tuple(_to_linear(v) for v in range(256))


def _f(t: float) -> float:
    return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116


def lab_of(linear: Sequence[float]) -> Lab:
    """CIE Lab (D65) of a linear-light RGB colour with channels 0..1."""
    r, g, b = linear
    x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
    fy = _f(y)
    return 116 * fy - 16, 500 * (_f(x) - fy), 200 * (fy - _f(z))


def _lightness(linear: Sequence[float]) -> float:
    return 116 * _f(0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]) - 16


@dataclass(frozen=True)
class Look:
    """How a patch or texture looks: average colour (linear light), as Lab, graininess, and the
    average colour of its darkest, middle and lightest third of pixels (so a grey block with gold
    flecks or a teal fringe differs from plain grey of the same average)."""

    linear: tuple[float, float, float]
    lab: Lab
    contrast: float  # spread of lightness across the pixels
    tones: tuple[Lab, ...] = ()

    @property
    def luminance(self) -> float:
        r, g, b = self.linear
        return 0.2126 * r + 0.7152 * g + 0.0722 * b


def look_of(pixels: Sequence[Sequence[float]], shade: float = 1.0) -> Look:
    """The look of linear-light pixels, optionally darkened or lightened by ``shade`` (a factor on
    gamma-encoded values, as the game shades faces)."""
    count = len(pixels)
    factor = shade ** GAMMA
    shaded = [(p[0] * factor, p[1] * factor, p[2] * factor) for p in pixels]
    mean = tuple(sum(p[i] for p in shaded) / count for i in range(3))
    lightness = [_lightness(p) for p in shaded]
    average = sum(lightness) / count
    spread = math.sqrt(sum((v - average) ** 2 for v in lightness) / count)
    ordered = [p for _, p in sorted(zip(lightness, shaded), key=lambda pair: pair[0])]
    tones = []
    for part in range(TONES):
        group = ordered[part * count // TONES:(part + 1) * count // TONES] or ordered
        tones.append(lab_of(tuple(sum(p[i] for p in group) / len(group) for i in range(3))))
    return Look(mean, lab_of(mean), spread, tuple(tones))  # type: ignore[arg-type]


def _linear_pixels(image: Image.Image, mask: Image.Image | None = None) -> list[tuple[float, float, float]]:
    data = image.convert("RGB").resize((SAMPLE, SAMPLE), Image.BOX).tobytes()
    keep = mask.convert("L").resize((SAMPLE, SAMPLE), Image.BOX).tobytes() if mask is not None else None
    pixels = []
    for index in range(SAMPLE * SAMPLE):
        if keep is None or keep[index] >= 128:
            r, g, b = data[3 * index:3 * index + 3]
            pixels.append((LINEAR[r], LINEAR[g], LINEAR[b]))
    return pixels


@dataclass(frozen=True)
class Swatch:
    """One face texture of one block, seen at every allowed brightness."""

    block: str            # e.g. "minecraft:deepslate_tiles"
    face: str             # "top" or "side"
    texture: str          # texture name in the cache
    tint: RGB | None
    looks: tuple[Look, ...]  # one per entry of SHADES

    @property
    def name(self) -> str:
        """Vanilla blocks by plain name, modded ones with their mod id so the source is clear."""
        return self.block.removeprefix("minecraft:")


def _tinted(image: Image.Image, tint: RGB | None) -> Image.Image:
    if tint is None:
        return image
    return ImageChops.multiply(image.convert("RGB"), Image.new("RGB", image.size, tint))


def _full_faces(models: BlockModels, block: str) -> dict:
    """The six faces of the block's full-cube element, by direction, or {} if it is not a full cube."""
    faces: dict = {}
    for part in models.parts(block) or ():
        if part.x or part.y:
            return {}
        for element in part.elements:
            if element.rotation is None and element.start == FULL and element.end == UNIT and len(element.faces) == 6:
                faces.update({face.direction: face for face in element.faces})
    return faces if len(faces) == 6 else {}


SHAPED_ENDINGS = ("_fence_gate", "_hanging_sign", "_pressure_plate", "_trapdoor", "_stairs", "_slab", "_wall",
                  "_fence", "_door", "_button", "_sign")
FULL_FORMS = ("{}", "{}s", "{}_planks", "{}_block")  # the full block a shaped block is cut from


def expand_allowed(names: Iterable[str], known: set[str]) -> tuple[set[str], list[str]]:
    """The full blocks to match for a build's materials list: shaped blocks (slabs, stairs, fences,
    trapdoors...) count as the full block they are made from, since matching is by texture. ``known``
    holds the game's block names (plain for vanilla, 'namespace:name' for mods). Returns the allowed
    block ids and the names with no full-block look-alike."""
    allowed: set[str] = set()
    unknown: list[str] = []
    for raw in names:
        text = raw.strip().split("[", 1)[0]
        if not text:
            continue
        namespace, _, name = text.rpartition(":")
        namespace = namespace or "minecraft"
        shaped = [name[:-len(ending)] for ending in SHAPED_ENDINGS if name.endswith(ending)]
        stems = shaped[:1] if shaped else [name]  # a slab is matched as the block it is cut from
        found = None
        for stem in stems:
            for form in FULL_FORMS:
                candidate = form.format(stem)
                key = candidate if namespace == "minecraft" else f"{namespace}:{candidate}"
                if key in known:
                    found = f"{namespace}:{candidate}"
                    break
            if found:
                break
        if found:
            allowed.add(found)
        else:
            unknown.append(raw.strip())
    return allowed, unknown


def restrict_library(library: Sequence["Swatch"], allowed: set[str]) -> list["Swatch"]:
    """Only the swatches of the allowed blocks."""
    kept = [swatch for swatch in library if swatch.block in allowed]
    if not kept:
        raise ValueError("none of the allowed blocks is a full block with a texture to match")
    return kept


def build_library(models: BlockModels, textures: TextureSet, mods: Sequence[str] = (),
                  only: set[str] | None = None) -> list[Swatch]:
    """A swatch for the top and side of every opaque full-cube building block in the game data,
    plus the blocks of the named mods (namespaces, or 'all') when their art has been copied.
    ``only`` limits it to those block ids (a build's materials list), including ones normally left out."""
    swatches: list[Swatch] = []
    seen: set[tuple[str, bool]] = set()
    wanted = set(mods)
    modded = [name for name in models.modded_block_names()
              if "all" in wanted or name.split(":", 1)[0] in wanted]
    blocks = [f"minecraft:{name}" for name in sorted(models.block_names(), key=lambda n: (len(n), n))]
    blocks += sorted(modded, key=lambda n: (len(n), n))  # plain names before variants
    if only is not None:
        blocks = sorted(only, key=lambda n: (len(n), n))
    for block in blocks:
        name = block.split(":", 1)[1]
        if only is None and any(word in name for word in EXCLUDED):
            continue
        faces = _full_faces(models, block)
        for label, direction in (("top", "up"), ("side", "north")):
            face = faces.get(direction)
            if face is None or not face.texture or (face.texture, face.tinted) in seen:
                continue
            key, image = textures.get(face.texture, block)
            if key.startswith("flat:") or not textures.is_opaque(key):
                continue
            seen.add((face.texture, face.tinted))
            swatches.append(make_swatch(block, label, key, image, tint_for(block) if face.tinted else None))
    return swatches


def make_swatch(block: str, face: str, texture: str, image: Image.Image, tint: RGB | None = None) -> Swatch:
    """A swatch for one texture image, seen at every allowed brightness."""
    pixels = _linear_pixels(_tinted(image, tint))
    return Swatch(block, face, texture, tint, tuple(look_of(pixels, shade) for shade in SHADES))


@dataclass(frozen=True)
class Match:
    box: Box          # the patch, in picture pixels
    swatch: Swatch
    shade: float
    distance: float   # how far the best match is (Lab units, roughly: under 10 is close)
    runner_up: str    # the next best different block

    @property
    def area(self) -> int:
        return (self.box[2] - self.box[0]) * (self.box[3] - self.box[1])


def _distance(patch: Look, look: Look, shade: float) -> float:
    colour = math.dist(patch.lab, look.lab)
    tones = sum(math.dist(a, b) for a, b in zip(patch.tones, look.tones)) / max(1, len(look.tones))
    return (colour + tones) / 2 + CONTRAST_WEIGHT * abs(patch.contrast - look.contrast) + \
        SHADE_PENALTY * abs(math.log(shade / USUAL_SHADE))


def _nearest_shade(patch: Look, swatch: Swatch) -> int:
    """The shade level at which the swatch is as bright as the patch."""
    base = swatch.looks[SHADES.index(1.0)].luminance
    wanted = (patch.luminance / base) ** (1 / GAMMA) if base > 1e-6 and patch.luminance > 0 else 1.0
    step = SHADES[1] - SHADES[0]
    return max(0, min(len(SHADES) - 1, round((wanted - SHADES[0]) / step)))


def _best_shades(patch: Look, swatch: Swatch) -> Iterable[int]:
    """The shade levels worth trying: the one that matches brightness and its neighbours."""
    nearest = _nearest_shade(patch, swatch)
    return range(max(0, nearest - SHADE_REACH), min(len(SHADES), nearest + SHADE_REACH + 1))


def match_look(patch: Look, library: Sequence[Swatch]) -> tuple[Swatch, float, float, str]:
    """The closest swatch, its shade, the distance, and the next best different block's name.
    Big libraries (modded blocks) are first narrowed to the closest by average colour alone."""
    if len(library) > SHORTLIST_ABOVE:
        def rough(swatch: Swatch) -> float:  # the full score, but only at the brightness-matching shade
            index = _nearest_shade(patch, swatch)
            return _distance(patch, swatch.looks[index], SHADES[index])
        library = sorted(library, key=rough)[:SHORTLIST]
    scored = []
    for swatch in library:
        best = min(((_distance(patch, swatch.looks[i], SHADES[i]), SHADES[i]) for i in _best_shades(patch, swatch)))
        scored.append((best[0], best[1], swatch))
    scored.sort(key=lambda item: item[0])
    distance, shade, swatch = scored[0]
    runner_up = next((s.name for _, _, s in scored[1:] if s.block != swatch.block), "")
    return swatch, shade, distance, runner_up


def patch_size(mask: Image.Image) -> int:
    """A patch about one block across, guessed from the build's height in the picture."""
    box = mask.getbbox()
    height = (box[3] - box[1]) if box else mask.height
    return max(MIN_PATCH, min(MAX_PATCH, round(height / AUTO_BLOCKS)))


Gains = tuple[float, float, float]


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[len(ordered) // 2] if ordered else 1.0


def _chroma(lab: Lab) -> float:
    return math.hypot(lab[1], lab[2])


def _balanced(ratios: list[list[float]]) -> Gains:
    medians = [_median(values) for values in ratios]
    brightness = 0.2126 * medians[0] + 0.7152 * medians[1] + 0.0722 * medians[2]
    if brightness <= 0:
        return 1.0, 1.0, 1.0
    return tuple(min(MAX_GAIN, max(1 / MAX_GAIN, m / brightness)) for m in medians)  # type: ignore[return-value]


def grey_cast(looks: Sequence[Look]) -> Gains:
    """The light's colour, read from the build's nearly colourless patches (assumed to be grey stone,
    the most common building colour). Returns no correction when there are too few of them."""
    greys = [look for look in looks if _chroma(look.lab) < GREY_CHROMA
             and GREY_LIGHTNESS[0] < look.lab[0] < GREY_LIGHTNESS[1]]
    if len(greys) < max(5, len(looks) // 20):
        return 1.0, 1.0, 1.0
    ratios: list[list[float]] = [[], [], []]
    for look in greys:
        if look.luminance > 1e-4:
            for channel in range(3):
                ratios[channel].append(look.linear[channel] / look.luminance)
    return _balanced(ratios)


def colour_cast(looks: Sequence[Look], found: Sequence[tuple[Swatch, float, float, str]]) -> Gains:
    """How much each colour channel of the picture is stronger than its matched textures would be,
    judged only where a patch matched a colourless texture (so a teal block cannot 'explain' teal
    light). Brightness is left to the shade."""
    ratios: list[list[float]] = [[], [], []]
    for look, (swatch, shade, distance, _) in zip(looks, found):
        neutral = _chroma(swatch.looks[SHADES.index(1.0)].lab) < NEUTRAL_CHROMA
        if distance >= GOOD_FIT or not neutral:
            continue
        expected = swatch.looks[SHADES.index(shade)].linear
        for channel in range(3):
            if expected[channel] > 0.005:
                ratios[channel].append(look.linear[channel] / expected[channel])
    if min(len(values) for values in ratios) < 5:
        return 1.0, 1.0, 1.0
    return _balanced(ratios)


def _corrected(pixels: Sequence[tuple[float, float, float]], gains: Gains) -> list[tuple[float, float, float]]:
    return [(p[0] / gains[0], p[1] / gains[1], p[2] / gains[2]) for p in pixels]


def match_picture(picture: Image.Image, mask: Image.Image, library: Sequence[Swatch],
                  size: int | None = None) -> tuple[list[Match], Gains]:
    """Match every block-sized patch of the build (where ``mask`` is white) to a swatch, after
    correcting the picture's colour cast. Returns the matches and the cast that was taken out."""
    if not library:
        raise ValueError("no block textures to compare with; run 'mcbuild textures' first")
    mask = mask.convert("L").resize(picture.size, Image.NEAREST).point(lambda v: 255 if v >= 128 else 0)
    box = mask.getbbox()
    if box is None:
        raise ValueError("the cut-out is empty")
    if size is not None and size < 2:
        raise ValueError("--patch must be at least 2 pixels")
    step = patch_size(mask) if size is None else size
    area = (box[2] - box[0]) * (box[3] - box[1])
    if area / (step * step) > MAX_PATCHES:
        raise ValueError(f"--patch {step} would make about {area // (step * step)} patches; use "
                         f"--patch {math.ceil(math.sqrt(area / MAX_PATCHES))} or more")
    cells, samples = [], []
    for top in range(box[1], box[3], step):
        for left in range(box[0], box[2], step):
            cell = (left, top, min(left + step, box[2]), min(top + step, box[3]))
            cover = mask.crop(cell)
            if cover.histogram()[255] < MIN_COVER * cover.width * cover.height:
                continue
            pixels = _linear_pixels(picture.crop(cell), cover)
            if pixels:
                cells.append(cell)
                samples.append(pixels)
    if not cells:
        raise ValueError("no patch of the picture is mostly build; try a smaller --patch")
    found, gains = match_samples(samples, library)
    matches = [Match(cell, *result) for cell, result in zip(cells, found)]
    return matches, gains


def match_samples(samples: Sequence[Sequence[tuple[float, float, float]]], library: Sequence[Swatch],
                  gains: Gains | None = None) -> tuple[list[tuple[Swatch, float, float, str]], Gains]:
    """Match groups of linear-light colour samples (a patch's pixels, or the colours read off one
    block of a 3D model) to swatches, after taking out their shared colour cast. ``gains`` gives the
    cast instead of estimating it (to match again against a smaller library)."""
    if not library:
        raise ValueError("no block textures to compare with; run 'mcbuild textures' first")
    if gains is not None:
        return _match_all([look_of(_corrected(pixels, gains)) for pixels in samples], library), gains
    gains = grey_cast([look_of(pixels) for pixels in samples])
    for round_number in range(WHITE_BALANCE_ROUNDS + 1):
        looks = [look_of(_corrected(pixels, gains)) for pixels in samples]
        found = _match_all(looks, library)
        if round_number < WHITE_BALANCE_ROUNDS:
            cast = colour_cast(looks, found)
            gains = tuple(gains[i] * cast[i] for i in range(3))  # type: ignore[assignment]
            gains = tuple(min(MAX_GAIN, max(1 / MAX_GAIN, g)) for g in gains)  # type: ignore[assignment]
    return found, gains


def _match_all(looks: Sequence[Look], library: Sequence[Swatch]) -> list[tuple[Swatch, float, float, str]]:
    """Match each look, reusing the answer for looks that round to the same values."""
    cache: dict[tuple, tuple[Swatch, float, float, str]] = {}
    found = []
    for look in looks:
        key = (*(round(value / 2) for tone in look.tones for value in tone), round(look.contrast))
        if key not in cache:
            cache[key] = match_look(look, library)
        found.append(cache[key])
    return found


def _shares(matches: Sequence[Match]) -> list[tuple[str, float]]:
    """Each block's share of the matched area."""
    areas: Counter = Counter()
    for match in matches:
        areas[match.swatch.name] += match.area
    total = sum(areas.values()) or 1
    return [(name, area / total) for name, area in areas.most_common()]


def summary_lines(matches: Sequence[Match]) -> list[str]:
    """Overall shares with look-alikes, then the main blocks in each height zone."""
    alternatives: dict[str, Counter] = defaultdict(Counter)
    distances: dict[str, list[float]] = defaultdict(list)
    for match in matches:
        alternatives[match.swatch.name][match.runner_up] += 1
        distances[match.swatch.name].append(match.distance)
    lines = [f"blocks that best match the picture, by share of the build's area ({len(matches)} patches; "
             "'fit' under 10 is close, over 20 is a guess):"]
    for name, share in _shares(matches)[:TOP_BLOCKS]:
        fit = sorted(distances[name])[len(distances[name]) // 2]
        alike = ", ".join(other for other, _ in alternatives[name].most_common(2) if other)
        lines.append(f"  {share:6.1%}  {name:<30} fit {fit:4.1f}" + (f"   or: {alike}" if alike else ""))
    top = min(m.box[1] for m in matches)
    bottom = max(m.box[3] for m in matches)
    zones: dict[int, list[Match]] = defaultdict(list)
    for match in matches:
        middle = (match.box[1] + match.box[3]) / 2
        zones[min(len(ZONES) - 1, int((middle - top) / max(bottom - top, 1) * len(ZONES)))].append(match)
    lines += ["", "by height in the picture:"]
    for index, label in enumerate(ZONES):
        found = zones.get(index, [])
        if found:
            parts = ", ".join(f"{name} {share:.0%}" for name, share in _shares(found)[:3])
            lines.append(f"  {label:<7} {parts}")
    lines += ["", "blocks with the same texture (stairs, slabs, look-alike variants) are listed under the",
              "shortest name; fences, panes, lanterns and other small blocks are too thin to match."]
    return lines


def repaint(picture: Image.Image, matches: Sequence[Match], textures: TextureSet) -> Image.Image:
    """The picture with every matched patch replaced by its block's texture at the matched shade."""
    canvas = Image.blend(picture.convert("RGB"), Image.new("RGB", picture.size, (255, 255, 255)), 0.7)
    tiles: dict[tuple, Image.Image] = {}
    for match in matches:
        left, top, right, bottom = match.box
        key = (match.swatch.texture, match.swatch.tint, match.shade, right - left, bottom - top)
        if key not in tiles:
            image = _tinted(textures.get(match.swatch.texture, match.swatch.block)[1], match.swatch.tint)
            shade = match.shade
            tile = image.convert("RGB").point(lambda v: min(255, round(v * shade)))
            tiles[key] = tile.resize((right - left, bottom - top), Image.NEAREST)
        canvas.paste(tiles[key], (left, top))
    return canvas


def palette_sheet(picture: Image.Image, painted: Image.Image, matches: Sequence[Match],
                  textures: TextureSet, height: int = 700) -> Image.Image:
    """The picture, the repainted picture, and a legend of the main blocks with their textures."""
    def fitted(image: Image.Image) -> Image.Image:
        return image.convert("RGB").resize((max(1, round(image.width * height / image.height)), height),
                                           Image.LANCZOS)

    left, right = fitted(picture), fitted(painted)
    legend_width, row = 300, 40
    sheet = Image.new("RGB", (left.width + right.width + legend_width, height), (255, 255, 255))
    sheet.paste(left, (0, 0))
    sheet.paste(right, (left.width, 0))
    draw = ImageDraw.Draw(sheet)
    first = {m.swatch.name: m.swatch for m in matches}
    for index, (name, share) in enumerate(_shares(matches)[:height // row]):
        swatch = first[name]
        tile = _tinted(textures.get(swatch.texture, swatch.block)[1], swatch.tint).convert("RGB")
        x, y = left.width + right.width + 8, 8 + index * row
        sheet.paste(tile.resize((row - 8, row - 8), Image.NEAREST), (x, y))
        draw.text((x + row, y + 10), f"{share:.0%} {name}", fill=(20, 20, 20))
    return sheet
