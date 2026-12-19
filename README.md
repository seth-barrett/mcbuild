# mcbuild

Turn a screenshot, a video, a schematic file or a 3D model into a Minecraft build on your own
server, and prove it landed block for block.

`mcbuild` is a command-line toolkit for Minecraft Java Edition. Every build goes through the same
four steps, whatever it starts from:

1. **Get a blueprint**: a small JSON file that lists the build's parts.
2. **Check it** for mistakes that would show in the world (gaps, floating blocks, blocks the game
   would drop).
3. **Place it** over RCON, only where nothing is in the way.
4. **Verify it** by reading every block back from the world.

It is made to be driven by an AI coding agent, which does the looking and writes the blueprint, but
every command works by hand too.

![A blueprint rendered with the game's own textures](docs/example-pagoda.png)

*`blueprints/example-pagoda.json`, drawn by `mcbuild render`.*

## Requirements

- Python 3.12 or newer, on Windows, macOS or Linux
- A Minecraft Java Edition server you control, vanilla or modded, with RCON enabled
- Minecraft Java Edition installed on the same computer. `mcbuild textures` copies textures and
  block models from your own install, so pictures look like the game. No game files are included
  in this repository.

Only needed for some sources:

- [ffmpeg](https://ffmpeg.org/) for videos (on Windows: `winget install Gyan.FFmpeg`)
- [Blender](https://www.blender.org/) for 3D models other than OBJ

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

`.env.example` shows the three lines to set in the server's `server.properties` to turn RCON on.

For a modded server, also run `python -m mcbuild textures --instance "<your modpack>" --skip-vanilla`.
It finds the modpack among your CurseForge and Prism Launcher instances and copies each mod's block
art (read only; nothing in the mod files is run). Modded blocks go in a blueprint by their full id,
such as `modname:block_name`.

## Quick start

Two example blueprints are included. Look at one, check it, and see what placing it would do:

```bash
python -m mcbuild render blueprints/example-cottage.json --yaw 35 --pitch 25   # picture in previews/
python -m mcbuild check blueprints/example-cottage.json                        # finds two lanterns with nothing under them
python -m mcbuild place blueprints/example-pagoda.json --origin 100 64 200 --dry-run   # prints the commands, sends nothing
```

Then build one for real. Pick a spot that is empty; `place` stops if it is not.

```bash
python -m mcbuild place blueprints/example-pagoda.json --origin 100 64 200   # or: --at-player <your name>
python -m mcbuild verify                                                      # reads every block back
python -m mcbuild undo --placed-only                                          # takes it out again
```

## Getting a blueprint

### From a build file

If the build's creator shares a schematic or structure file, use it. The result is an exact copy,
inside and out.

```bash
python -m mcbuild import house.litematic --name house   # also .schem (Sponge/WorldEdit) and .nbt (structure blocks)
```

### From a 3D model

A scan, an AI-generated model or one made in a 3D program. Give the height you want in blocks.

```bash
python -m mcbuild voxelize model.glb --height 40        # glTF/GLB, OBJ, FBX, PLY, STL, USD, .blend
```

It squares the model to the block grid, uses slabs and stairs for slopes, and picks blocks that
match the model's colours. Read its report, then add the details by hand.

### From a screenshot

```bash
python -m mcbuild zoom picture.png                           # enlarged tiles, for counting blocks
python -m mcbuild palette picture.png                        # which blocks the build is made of
python -m mcbuild compare blueprints/mine.json picture.png   # fits the camera and measures the differences
python -m mcbuild diff blueprints/mine.json picture.png      # the same, block by block
```

You, or your agent, write the blueprint from what the picture shows; `compare` and `diff` say where
it is off. One picture shows one side. The hidden sides are guesses unless you have more angles.

### From a video

Save the video on your computer first (the tool never downloads anything).

```bash
python -m mcbuild frames video.mp4                       # the clearest, most different views, and a contact sheet
python -m mcbuild frames video.mp4 --at 0:15 2:30        # full-size frames at exact times
python -m mcbuild captions video.mp4                     # a tutorial's on-screen captions, with their times
```

Then treat the saved frames as screenshots. For a tutorial, copy it step by step in the order the
video builds it, and compare each step with its frame, rather than designing from the final shot.

### By hand

A blueprint is a list of parts, applied in order. Later parts overwrite earlier ones.

```json
{"name": "cottage", "parts": [
  {"type": "box", "from": [0, 0, 0], "to": [6, 0, 8], "block": "cobblestone"},
  {"type": "walls", "from": [0, 1, 0], "to": [6, 4, 8], "block": "oak_planks"},
  {"type": "gable_roof", "from": [-1, 5, -1], "to": [7, 5, 9], "block": "spruce_stairs", "axis": "z"}
]}
```

There are parts for boxes, walls, frames, several kinds of roof, towers, doors, staircases,
furniture and single blocks, plus groups that mirror, rotate and repeat their contents. Every part
and option is listed in [CLAUDE.md](CLAUDE.md).

## Commands

| Step | Commands |
|---|---|
| Set up | `textures` (copy the game's block art), `ping` (test RCON), `whereami` (a player's position) |
| Read a source | `import`, `voxelize`, `zoom`, `palette`, `frames`, `captions` |
| Look at a blueprint | `render` (any angle, also from below or with the top cut off), `preview` (all four corners on one sheet), `mesh` (a textured OBJ) |
| Measure it against a picture | `compare` (outline), `diff` (block by block) |
| Check | `check` |
| Build | `place`, `verify`, `undo` |
| See it in game | `views` (camera spots around the build), `camera` (teleport a player to one, and back) |
| Share | `export` (a Sponge `.schem` for WorldEdit or Baritone) |

`python -m mcbuild <command> --help` lists each command's options.

## Using it with an AI agent

[CLAUDE.md](CLAUDE.md) is the agent's manual: the full workflow from picture to world, every
blueprint part, and the rules for placing safely. [Claude Code](https://claude.com/claude-code)
reads it by itself when started in this folder. For another agent, give it that file as its
instructions.

## Safety

- Your RCON password stays in `.env`, which is git-ignored. Never commit it.
- `place` and `undo` change your world, and there is no way back. A block that a build replaces
  is gone. Try `--dry-run` first.
- `place` stops when the site already holds blocks (anything but air, water and plants), unless
  you pass `--allow-occupied`.
- List places that must never be touched (your house, a base) in `protected-areas.json`. `place`
  will not build into them. The format is at the top of `mcbuild/protect.py`, and the file is
  git-ignored.
- `undo` fills the build's whole box with air. `undo --placed-only` removes only the blocks the
  build placed. Neither puts back the terrain that was there before.

## Limits

- Java Edition only, on a server with RCON. Not Bedrock, and not single-player worlds.
- A blueprint can be up to 256 blocks on each side.
- `import` copies blocks, not chest contents, sign text or banners.
- `voxelize` leaves out anything thinner than half a block (fences, lanterns, panes) and the rooms
  inside.
- Pictures are drawn with flat lighting. Blocks the game draws in code (chests, signs, beds, water)
  are shown as simple boxes.

## Tests

```bash
python -m pytest --cov
```

## License

MIT, see [LICENSE](LICENSE). Not affiliated with or endorsed by Mojang or Microsoft. Minecraft is a
trademark of Mojang Synergies AB.
