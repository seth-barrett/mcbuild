"""Find Blender and use it, in the background, to turn any 3D model it can open into an OBJ file
that ``meshes.read_obj`` reads. Nothing is installed into Blender: it runs ``blender_export.py``
once per model with factory settings, and the result is cached under ``.cache/meshes/`` so trying
other voxelize settings does not convert the model again."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

SCRIPT = Path(__file__).with_name("blender_export.py")
CACHE_DIR = Path(".cache") / "meshes"
TIMEOUT = 900  # seconds; a large photogrammetry model can take a while to open
SCRIPT_VERSION = "1"  # bump when blender_export.py changes what it writes
FORMATS = (".glb", ".gltf", ".fbx", ".ply", ".stl", ".blend", ".usd", ".usda", ".usdc", ".usdz", ".abc", ".obj")
INSTALL_HINT = ("install Blender (blender.org, or: winget install BlenderFoundation.Blender) or pass "
                "--blender <path to blender.exe>")
_VERSION = re.compile(r"(\d+)\.(\d+)")


class BlenderError(Exception):
    """Raised when Blender is missing or cannot convert a model."""


@dataclass(frozen=True)
class Converted:
    obj: Path
    summary: dict
    cached: bool


def _version_key(path: Path) -> tuple[int, int]:
    match = _VERSION.search(path.parent.name)
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


def _installed() -> list[Path]:
    """Blender executables in the usual install places, newest first."""
    roots = [Path(os.environ.get(name, "")) / "Blender Foundation" for name in ("ProgramFiles", "ProgramW6432")
             if os.environ.get(name)]
    found = [path for root in roots if root.is_dir() for path in root.glob("Blender*/blender.exe")]
    steam = Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Steam/steamapps/common/Blender"
    found += [path for path in (steam / "blender.exe",) if path.is_file()]
    mac = Path("/Applications/Blender.app/Contents/MacOS/Blender")
    found += [mac] if mac.is_file() else []
    return sorted(set(found), key=_version_key, reverse=True)


def find_blender(explicit: Path | None = None) -> Path:
    """The Blender to run: ``explicit``, else $BLENDER, else 'blender' on the PATH, else the newest
    installed in the usual places."""
    if explicit is not None:
        if not Path(explicit).is_file():
            raise BlenderError(f"no Blender at {explicit}")
        return Path(explicit)
    if os.environ.get("BLENDER") and Path(os.environ["BLENDER"]).is_file():
        return Path(os.environ["BLENDER"])
    on_path = shutil.which("blender")
    if on_path:
        return Path(on_path)
    installed = _installed()
    if not installed:
        raise BlenderError(f"Blender was not found; {INSTALL_HINT}")
    return installed[0]


def _cache_folder(model: Path, root: Path) -> Path:
    stat = model.stat()
    key = f"{model.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{SCRIPT_VERSION}"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", model.stem)[:40] or "model"
    return root / f"{stem}-{digest}"


def convert(model: Path, blender: Path, cache_root: Path = CACHE_DIR) -> Converted:
    """Convert the model with Blender (or reuse an earlier conversion of the same file)."""
    model = Path(model)
    if not model.is_file():
        raise BlenderError(f"no model file at {model}")
    if model.suffix.lower() not in FORMATS:
        raise BlenderError(f"{model.suffix or 'files without an extension'} is not a model format Blender "
                           f"reads here (known: {', '.join(FORMATS)})")
    folder = _cache_folder(model, cache_root)
    done = folder / "done.json"
    if done.is_file() and (folder / "model.obj").is_file():
        return Converted(folder / "model.obj", json.loads(done.read_text(encoding="utf-8")), True)
    folder.mkdir(parents=True, exist_ok=True)
    command = [str(blender), "-b", "--factory-startup", "-noaudio", "--python-exit-code", "1",
               "--python", str(SCRIPT.resolve()), "--", str(model.resolve()), str(folder.resolve())]
    try:
        result = subprocess.run(command, capture_output=True, timeout=TIMEOUT, check=False)
    except subprocess.TimeoutExpired as error:
        raise BlenderError(f"Blender took more than {TIMEOUT} s to convert {model}") from error
    except OSError as error:
        raise BlenderError(f"could not run Blender ({blender}): {error}") from error
    output = result.stdout.decode("utf-8", errors="replace")
    line = next((text for text in output.splitlines() if text.startswith("MCBUILD ")), None)
    if result.returncode != 0 or line is None:
        errors = result.stderr.decode("utf-8", errors="replace").strip().splitlines()
        tail = "; ".join((errors or output.strip().splitlines() or ["no output"])[-4:])
        raise BlenderError(f"Blender could not convert {model}: {tail}")
    summary = json.loads(line[len("MCBUILD "):])
    if not summary.get("triangles"):
        raise BlenderError(f"{model} has no surfaces (meshes) in it")
    done.write_text(json.dumps(summary), encoding="utf-8")
    return Converted(folder / "model.obj", summary, False)
