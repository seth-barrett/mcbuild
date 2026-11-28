import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from mcbuild.assets import BlockModels, _model_stem, extract_mod_assets, split_reference
from mcbuild.cli import main
from mcbuild.palette import build_library
from mcbuild.render3d import Camera, render_scene
from mcbuild.textures import TextureSet

DIRECTIONS = ("down", "up", "north", "south", "west", "east")
RED = (200, 30, 30, 255)


def png(colour=RED):
    buffer = io.BytesIO()
    Image.new("RGBA", (16, 16), colour).save(buffer, format="PNG")
    return buffer.getvalue()


def mod_jar(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as jar:
        jar.writestr("assets/testmod/blockstates/thing.json",
                     json.dumps({"variants": {"": {"model": "testmod:block/thing"}}}))
        jar.writestr("assets/testmod/models/block/thing.json",
                     json.dumps({"parent": "minecraft:block/cube_all", "textures": {"all": "testmod:block/thing"}}))
        jar.writestr("assets/testmod/textures/block/thing.png", png())
        jar.writestr("assets/testmod/textures/block/sub/other.png", png((20, 20, 200, 255)))
        jar.writestr("assets/testmod/textures/block/../../../../evil.png", png())   # tries to escape
        jar.writestr("assets/minecraft/textures/block/stone.png", png())            # overrides vanilla
        jar.writestr("assets/testmod/models/block/bad.json", "not json")
        jar.writestr("assets/testmod/textures/block/fake.png", b"not a png")
        jar.writestr("assets/testmod/blockstates/list.json", "[1, 2]")
        jar.writestr("data/testmod/recipes/r.json", "{}")                           # not block art
    return path


def vanilla_cache(root: Path) -> None:
    """The little of the vanilla cache a mod model needs: a block state and the cube_all model."""
    (root / "blockstates").mkdir(parents=True)
    (root / "blockstates" / "stone.json").write_text(json.dumps({"variants": {"": {"model": "block/cube_all"}}}))
    (root / "models" / "block").mkdir(parents=True)
    faces = {d: {"texture": "#all", "cullface": d} for d in DIRECTIONS}
    (root / "models" / "block" / "cube_all.json").write_text(
        json.dumps({"elements": [{"from": [0, 0, 0], "to": [16, 16, 16], "faces": faces}]}))
    (root / "textures").mkdir()


def test_references_are_namespaced_and_unsafe_ones_refused():
    assert split_reference("create:block/casing") == ("create", "block/casing")
    assert split_reference("block/stone") == ("minecraft", "block/stone")
    for bad in ("", "../x", "ns:block/../x", "Bad:block/x", "ns:block//x", None, 5):
        assert split_reference(bad) is None, bad
    assert _model_stem("minecraft:block/oak_stairs") == "oak_stairs"
    assert _model_stem("create:block/casing") == "create:block/casing"
    assert _model_stem("minecraft:item/apple") is None


def test_mod_block_art_is_copied_safely(tmp_path):
    root = tmp_path / "cache" / "mods"
    (tmp_path / "broken.jar").write_bytes(b"not a zip")
    found = extract_mod_assets([mod_jar(tmp_path / "testmod.jar"), tmp_path / "broken.jar"], root)
    assert (found.states, found.models, found.textures, found.namespaces, found.skipped_jars) == (1, 1, 2, 1, 1)
    written = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    assert written == ["testmod/blockstates/thing.json", "testmod/models/block/thing.json",
                       "testmod/textures/block/sub/other.png", "testmod/textures/block/thing.png"]
    assert not any(tmp_path.rglob("evil.png")) and not (root / "minecraft").exists()


def test_mod_blocks_resolve_through_vanilla_parents_and_render(tmp_path):
    root = tmp_path / "cache"
    vanilla_cache(root)
    extract_mod_assets([mod_jar(tmp_path / "testmod.jar")], root / "mods")
    models, textures = BlockModels(root), TextureSet(root / "textures", root / "mods")
    assert models.modded_block_names() == ["testmod:thing"]
    parts = models.parts("testmod:thing")
    face = parts[0].elements[0].faces[0]
    assert face.texture == "testmod:block/thing"
    key, image = textures.get(face.texture, "testmod:thing")
    assert key == "testmod:block/thing" and image.getpixel((3, 3)) == RED and textures.is_opaque(key)
    assert textures.get("testmod:block/sub/other", "testmod:thing")[1].getpixel((0, 0))[2] == 200
    assert textures.get("testmod:block/missing", "testmod:thing")[0].startswith("flat:")
    assert models.parts("othermod:thing") is None
    picture = render_scene({(0, 0, 0): "testmod:thing"}, Camera(30, 30, scale=16), textures, models)
    colours = {colour[:3] for _, colour in picture.getcolors(1_000_000) if colour[3] == 255}
    assert any(r > 150 and g < 60 and b < 60 for r, g, b in colours), "drawn with the mod's red texture"
    names = {swatch.name for swatch in build_library(models, textures, ["testmod"])}
    assert "testmod:thing" in names
    assert "testmod:thing" not in {swatch.name for swatch in build_library(models, textures)}


def test_textures_command_copies_mod_art_and_explains_mistakes(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    mods = tmp_path / "mods"
    mods.mkdir()
    mod_jar(mods / "testmod.jar")
    assert main(["textures", "--mods", str(mods), "--skip-vanilla"]) == 0
    assert "from 1 mods" in capsys.readouterr().out
    assert (tmp_path / ".cache" / "mods" / "testmod" / "blockstates" / "thing.json").exists()
    assert main(["textures", "--skip-vanilla"]) == 1
    assert main(["textures", "--mods", str(mods), "--instance", "x", "--skip-vanilla"]) == 1
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main(["textures", "--mods", str(empty), "--skip-vanilla"]) == 1
    capsys.readouterr()
    instances = tmp_path / "home" / "curseforge" / "minecraft" / "Instances"
    (instances / "All the Mons - ATMons" / "mods").mkdir(parents=True)
    (instances / "All the Mods 10").mkdir(parents=True)
    mod_jar(instances / "All the Mons - ATMons" / "mods" / "testmod.jar")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    assert main(["textures", "--instance", "mons", "--skip-vanilla"]) == 0
    assert main(["textures", "--instance", "all the", "--skip-vanilla"]) == 1
    assert "matches 2 CurseForge instances" in capsys.readouterr().err


def test_broken_or_animated_mod_textures_do_not_stop_anything(tmp_path):
    textures_dir = tmp_path / "mods" / "testmod" / "textures" / "block"
    textures_dir.mkdir(parents=True)
    (textures_dir / "broken.png").write_bytes(png()[:8] + b"garbage after a PNG header")
    strip = Image.new("RGBA", (16, 16 * 400), (0, 0, 0, 255))
    strip.paste((10, 200, 10, 255), (0, 0, 16, 16))  # first frame green
    strip.save(textures_dir / "strip.png")
    textures = TextureSet(tmp_path / "vanilla", tmp_path / "mods")
    key, image = textures.get("testmod:block/broken", "testmod:broken")
    assert key.startswith("flat:") and textures.is_opaque("testmod:block/broken")
    assert textures.get("testmod:block/broken", "testmod:broken")[0].startswith("flat:"), "remembered"
    key, image = textures.get("testmod:block/strip", "testmod:strip")
    assert key == "testmod:block/strip" and image.size == (16, 16) and image.getpixel((5, 5))[1] == 200


def test_extraction_refuses_trailing_dots_and_corrupt_pngs_and_survives_write_errors(tmp_path, monkeypatch):
    jar = tmp_path / "odd.jar"
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr("assets/testmod/textures/block/foo./x.png", png())
        archive.writestr("assets/testmod/textures/block/foo/x.png", png())
        archive.writestr("assets/testmod/textures/block/corrupt.png", png()[:8] + b"junk")
        archive.writestr("assets/testmod/textures/block/a/b/c/d/e/f/g/h/i/deep.png", png())
        archive.writestr("assets/testmod/textures/block/fails.png", png())
    real_write = Path.write_bytes

    def flaky(self, data):
        if self.name == "fails.png":
            raise OSError("disk full")
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", flaky)
    found = extract_mod_assets([jar], tmp_path / "mods")
    written = sorted(p.relative_to(tmp_path / "mods").as_posix() for p in (tmp_path / "mods").rglob("*.png"))
    assert written == ["testmod/textures/block/foo/x.png"]
    assert found.textures == 1 and found.failed_writes == 1
    assert split_reference("testmod:block/foo.") is None and split_reference("testmod:block/.hidden") is None


def test_the_shortlist_keeps_the_best_match(monkeypatch):
    import random
    import mcbuild.palette as palette
    rng = random.Random(4)
    library = []
    for index in range(300):
        base = tuple(rng.randrange(40, 200) for _ in range(3))
        image = Image.new("RGB", (16, 16), base)
        for _ in range(40):
            image.putpixel((rng.randrange(16), rng.randrange(16)), tuple(min(255, c + 40) for c in base))
        library.append(palette.make_swatch(f"testmod:block_{index}", "side", f"t{index}", image))
    patches = [palette.look_of(palette._linear_pixels(Image.new("RGB", (16, 16), tuple(rng.randrange(30, 220)
                                                                                         for _ in range(3)))))
               for _ in range(25)]
    full = [palette.match_look(patch, library)[0].block for patch in patches]
    monkeypatch.setattr(palette, "SHORTLIST_ABOVE", 50)
    monkeypatch.setattr(palette, "SHORTLIST", 40)
    short = [palette.match_look(patch, library)[0].block for patch in patches]
    assert short == full
