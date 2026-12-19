# mcbuild

Recreate Minecraft builds from a screenshot, a build-tutorial video, a schematic or a 3D model, block for block, on your own server.

`mcbuild` is a command-line toolkit made to be driven by an AI coding agent (it ships with a
`CLAUDE.md` for [Claude Code](https://claude.com/claude-code)), but every command works by hand too.
You describe a build as a small JSON blueprint; the tool renders it with the game's own textures,
measures it against the reference picture, checks it for mistakes that would show in the world, and
places it over RCON, then reads every block back to prove it landed.

![An example pagoda built from the roof and eave parts](docs/example-pagoda.png)

## What it does

| Stage | Commands |
|---|---|
| Read a video | `frames` picks the clearest, most different views and makes a contact sheet; `frames --at 4:46 7:10` saves exact moments; `captions` pulls a tutorial's on-screen captions into sheets and a step index |
| Read a picture | `zoom` (enlarged tiles), `palette` (which blocks the build is made of, optionally limited to a materials list with `--only`) |
| Start from a file | `import` turns a structure (`.nbt`), Sponge/WorldEdit schematic (`.schem`) or Litematica file (`.litematic`) into a blueprint, an exact copy; `voxelize` turns a 3D model (glTF/GLB, OBJ, FBX, PLY, STL, USD, .blend) into one, with slabs, stairs and matched blocks (anything but OBJ needs [Blender](https://www.blender.org/)) |
| Design | JSON blueprints with boxes, walls, roofs (gable, hip, swept, ribbed tile roofs, rafter eaves), groups with symmetry and repeats, furniture themes |
| Measure | `render` (textured, any angle, including from below), `compare` (fits the camera to a reference picture and reports where the outlines differ), `diff` (checks a blueprint against a picture block by block; marked points fix the camera on hard frames) |
| Check | `check` finds half-block gaps, see-through roof slits, blocks the game would drop, floating blocks and empty or sealed rooms; `place` refuses to run while errors remain |
| Build | `place` (over RCON, one command at a time), `verify` (reads every block back), `views` and `camera` (viewpoints for in-game screenshots), `undo` (`--placed-only` removes only the blocks the build placed) |
| Share | `export` writes a blueprint as a Sponge schematic (`.schem`) for WorldEdit or Baritone; `mesh` writes it as a textured OBJ |

## Requirements

- Python 3.12+
- A Minecraft Java server you control, with RCON enabled
- Minecraft Java installed on the same computer (`mcbuild textures` copies textures and block models
  from your own install; no game files are included in this repository, only the rendered example
  picture above)
- [ffmpeg](https://ffmpeg.org/) for the video commands (on Windows: `winget install Gyan.FFmpeg`)

## Setup

```bash
git clone https://github.com/seth-barrett/mcbuild.git
cd mcbuild
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then fill in your server's RCON host, port and password
python -m mcbuild textures  # once per machine: copies the game's textures and models
python -m mcbuild ping      # checks the RCON connection
```

For modded servers, `python -m mcbuild textures --instance "<your modpack>" --skip-vanilla` copies each
mod's block art from a CurseForge instance (read only; nothing in the jars is run).

## Quick start

```bash
python -m mcbuild render blueprints/example-pagoda.json --yaw 35 --pitch 25
python -m mcbuild check blueprints/example-pagoda.json
python -m mcbuild place blueprints/example-pagoda.json --origin 100 64 200 --dry-run   # inspect the commands
python -m mcbuild place blueprints/example-pagoda.json --origin 100 64 200             # build it
python -m mcbuild verify
```

A blueprint is a list of parts applied in order:

```json
{"name": "cottage", "parts": [
  {"type": "box", "from": [0, 0, 0], "to": [6, 0, 8], "block": "cobblestone"},
  {"type": "walls", "from": [0, 1, 0], "to": [6, 4, 8], "block": "oak_planks"},
  {"type": "gable_roof", "from": [-1, 5, -1], "to": [7, 5, 9], "block": "spruce_stairs", "axis": "z"}
]}
```

Every part type and option is listed in [CLAUDE.md](CLAUDE.md), along with the full
picture-to-world workflow the agent follows.

## Working from a tutorial video

Save the video on your computer (the tool never downloads anything), then:

```bash
python -m mcbuild captions tutorial.mp4                    # every caption, with its time
python -m mcbuild frames tutorial.mp4 --at 0:15 4:46 7:10  # full-size frames of each step
python -m mcbuild palette frame.png --only-file materials.txt
```

Copy builds step by step from the frames rather than from an overview shot, and compare close-ups
(undersides, corners, the top) as well as the whole build: `render --pitch -30 --above 10` looks up at
eaves from below.

## Tests

```bash
python -m pytest --cov
```

## Safety

- Your RCON password stays in `.env`, which is git-ignored. Never commit it.
- `place` refuses to build where blocks already stand (anything but air, water and plants) unless you pass
  `--allow-occupied`, and never builds into an area listed in `protected-areas.json` (your house, a base;
  the format is at the top of `mcbuild/protect.py`). That file is git-ignored.
- `place` and `undo` change your world. `undo` fills the build's box with air and does not restore the
  terrain that was there before. Try `--dry-run` first.

## License

MIT, see [LICENSE](LICENSE). Not affiliated with or endorsed by Mojang or Microsoft. Minecraft is a
trademark of Mojang Synergies AB.
