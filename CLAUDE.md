# Screenshot-to-build

The user pastes a screenshot of a Minecraft build; you recreate it on their
Minecraft server (vanilla or modded, e.g. NeoForge). You do the vision work yourself and
drive the `mcbuild` tool in this folder. Run it with the project venv:

```powershell
.\.venv\Scripts\python.exe -m mcbuild <command>
```

## Workflow

0. **From a video:** the user saves the video file on this computer (do not
   download videos yourself; if they ask you to, ask first for each file).
   `mcbuild frames <video> [--start S --end S] [--count 48] [--pick 8]` samples
   the video with ffmpeg, saves the sharpest, most different views at full size
   to `previews/frames/<video>/`, and a contact sheet of every sample with times
   and shot numbers (picked views outlined in red). Read the sheet first: it
   shows the whole video, so a tutorial's steps can be followed in order; use
   `--start/--end` to sample the final showcase or one step more densely. For a
   build split over several videos, list every part in order (`mcbuild frames
   part1.mp4 part2.mp4 part3.mp4`): samples are shared by length, picks are
   made across all parts, the sheet labels each frame with its part, and
   `--part N` (with `--start/--end`) looks at one part closely. Then
   treat the saved views as screenshots for the steps below (several angles of
   one build make hidden sides knowable).
   **A tutorial is copied step by step, never designed from an overview.**
   `mcbuild captions <video>` reads the burned-in captions (white text in the
   bottom strip; move it with `--box L T R B`) once a second, keeps each
   caption once, and writes sheets of caption strips with their times plus
   `<video>-captions.md`, a table of every caption time. Read every sheet and
   copy that table into `references/<build>/notes.md` as the step log: fill in
   each caption's words and what it builds (blocks, counts, sizes), and the
   materials list if the video shows one. Then `mcbuild frames <video> --at
   0:15 4:46 7:10 --name roof` saves full-size frames at those times and a
   labelled 2×2 step sheet; pull frames for every step, including a few
   seconds after each caption when the result is shown, and close-ups
   (undersides, corners, the top) before deciding shapes. Write down what was
   measured and what is a guess. Times are seconds or m:ss everywhere.
1. **Read the screenshot, then read it again enlarged.** `mcbuild zoom <image>
   --rows 3 --cols 2` writes enlarged tiles to `previews/zoom/`; Read each one.
   Work out footprint, wall height, roof type and palette. Count blocks along
   visible edges (doors are 2 tall; use windows as rulers) and measure
   proportions (tower width vs height, roof width vs tower width) before
   choosing sizes. Say what you inferred and what is a guess; ask for more
   angles if a whole side is unknowable and matters.
   **Read the palette with `mcbuild palette <image>`** (same `--background` /
   `--ignore` options as `compare`). It matches block-sized patches of the
   build to the game's full-block textures after taking out the picture's
   colour cast, and prints the main blocks with look-alikes, overall and by
   height. Read `previews/<image>-palette.png`: the middle panel repaints each
   patch with its match, so wrong guesses stand out. Treat it as candidates,
   not truth: coloured or lamp light shifts colours, slabs/stairs/fences are
   reported as their full block, and decorative blocks (lanterns, fences, panes)
   are too small to match. Check the zoom tiles before deciding, and use the
   user's own palette when they give one. **When the video shows a materials
   list, write it to `references/<build>/materials.txt` and pass
   `--only-file` (or `--only a,b,c`)**: matches then come only from those
   blocks (slabs, stairs, fences and trapdoors count as the full block they
   are cut from), so shader lighting cannot talk you into the wrong wood.
2. **Write a blueprint** to `blueprints/<name>.json` (format below). Use `group`
   with `symmetry`/`repeat` instead of listing each side and floor by hand.
3. **Measure against the reference:** `mcbuild compare blueprints/<name>.json
   <image>` cuts the build out of the picture, searches camera angles (and
   perspective) until the blueprint's outline best covers it, and prints the
   overlap, the width/height ratio, the width at each height band and the top
   edge across the width, with rough block counts and the blueprint height
   (`y`, 0 = lowest layer) each band covers (`<<` marks real
   differences). Read `previews/<name>-compare.png`: **check its left panel
   first** — the cut-out (un-greyed area) must cover the build and nothing
   else; if not, rerun with `--background #rrggbb` (the backdrop colour) and/or
   `--ignore L T R B` (fractions of the picture: logos, captions, ground).
   The right panel is red where only the picture has build and blue where only
   the render has. Fix the blueprint by the numbers (widest bands first), then
   rerun with `--yaw/--pitch` from the last result to skip the full search
   (about 45 s for a large build). Then judge detail and palette from the middle
   panel or `mcbuild render ... --yaw --pitch [--distance] --compare <image>`.
   Yaw is where the camera stands in degrees clockwise from south (45 =
   south-east corner toward you), pitch is degrees above the horizon,
   `--distance` gives perspective from that many blocks. A symmetric build
   gives several equally good yaws. **Shots from below** (eave undersides,
   brackets, ceilings) use a negative pitch: `render ... --pitch -30 --above
   10` looks up with everything below y=10 left out so the floor is not in
   the way; `compare ... --pitch -20` fits a low shot (the search never
   crosses the horizon). Compare every close-up the video shows (undersides,
   corners, the top), not only the overall view. Do not show the user a build
   you have not compared this way.
   `mcbuild preview` (flat four-corner sheet) is still there for checking the
   hidden sides. Run `mcbuild textures` once per machine: it copies block
   textures, block states and block models from the local Minecraft install, so
   renders draw every vanilla block from the game's own model (exact shapes,
   texture areas, tints, stair corners, fence/wall joins). Without the cache,
   renders fall back to approximate shapes and flat colours. For modded blocks,
   run `mcbuild textures --instance "<your modpack>" --skip-vanilla` once (or
   `--mods <folder of jars>`): it copies each mod's block states, models and
   textures into `.cache/mods/<modid>/` (read-only, nothing in the jars is
   run), and renders then draw modded blocks from their own models. Blocks the
   game or a mod draws in code (chests, signs, beds, water, connected-texture
   glass) are approximate boxes. Lighting is flat: no glow from light blocks,
   no shadows.
   `place` sends the same resolved stair corners and fence/pane/wall joins that
   the render shows.
   **Give every enclosed building an interior:** a floor per storey, a
   `staircase` between storeys, a door, and a `furnish` per room. Check rooms
   with `mcbuild render ... --cut <y>` (drops everything above y; use pitch
   ~60 to look down into a floor).
   **Run `mcbuild check blueprints/<name>.json`** and fix every error before
   showing or placing. It finds half-block slots (a slab laid against a full
   block: shows as a see-through line), blocks the game would drop (plants off
   soil, candles/lanterns/torches/banners/signs without a solid centre under
   them, hanging lanterns with nothing above, wall-mounted blocks with no wall
   behind, doors not on a full-top block, carpet on air), see-through gaps
   along roof rows (a row stepped a block above the row below it with open air
   under it: back every step with solid wood; one-block notches under
   ornaments are only warnings), floating blocks, and
   rooms that are sealed, empty or missing a floor. Blocks on the build's
   bottom layer are assumed to stand on terrain. `place` refuses to run while
   errors remain. Decorative bands (ledges, light strips) must sit outside walls: put
   them earlier in the parts list than the walls, or use full blocks.
4. **Ask where it goes** if not already stated, and confirm before placing.
   Never place or undo without the user's go-ahead in chat.
5. **Place:** `mcbuild place blueprints/<name>.json --at-player <name>` (origin is
   the player's block +2 x, +2 z; change with `--offset`) or
   `--origin X Y Z [--dimension ns:id]`. Use `--dry-run --origin ...` to inspect
   commands. Add `--forceload` when no player is near the site; `--clear-first`
   to replace an earlier build in the same spot. After placing, `place` reads
   every fragile block plus a sample of the rest back from the world and reports
   any that differ (`--no-verify` skips it).
6. **Verify.**
   - `mcbuild verify [--sample N]` re-reads the last build from the world
     (default: every block) and lists blocks that are missing, different,
     unexpected or in unloaded chunks. It warns if the blueprint changed since
     placing. The comparison models what the game changes by itself (stair
     corners, fence/pane/wall joins, buried grass/nylium turning to dirt or
     netherrack), so a clean result means the world is the blueprint.
   - `mcbuild views [--yaw <reference yaw>]` lists camera spots: the
     reference angle, four outside corners, and one per storey of every room
     with a door. With the user's OK each time, `mcbuild camera --player <name>
     --view N` teleports them there (the first move saves where they stood);
     `mcbuild camera --back` returns them. Ask for (or take) a screenshot at
     each view, compare with the render, patch the blueprint and re-place
     (same origin, from the build log in `builds/`).

`mcbuild undo` fills the last build's bounding box with air. It does not
restore terrain that was there before, so say so before using it.
`mcbuild ping` checks RCON; `mcbuild whereami <player>` shows a position.

## Blueprint format

```json
{"name": "cottage", "parts": [ {"type": "box", "from": [0,0,0], "to": [6,0,8], "block": "cobblestone"} ]}
```

Axes: **+x east, +y up, +z south**. Parts apply in order; later parts overwrite
earlier ones. The grid is shifted so its minimum corner lands on the origin.
Size limit 256 per side.

| type | fields | result |
|---|---|---|
| `box` | from, to, block | solid cuboid |
| `hollow_box` | from, to, block | all six faces |
| `walls` | from, to, block, [stripes: [blocks]], [corners], [facing: out\|in], [axis: along] | four vertical sides only; `stripes` cycles blocks along each side from `from` (panel stripes, fence/gate railings), `corners` sets the corner columns, `facing` turns stairs/gates/trapdoors/campfires away from or into the box, `axis: along` lays logs along each side (beams); a state written on the block wins |
| `frame` | from, to, block | the twelve edges (timber framing, corner posts) |
| `clear` | from, to | air (doorways, window holes) |
| `gable_roof` | from, to, block, axis `x`\|`z`, [ridge], [gable], [gable_inset] | two slopes; ridge runs along `axis`; footprint includes overhang; rises one block per step from the lower y |
| `hip_roof` | from, to, block, [top], [max_layers], [ridge], [ridge_cap] | four slopes to a peak; `max_layers` stops early for a flat-topped skirt; `ridge` replaces each layer's corners (hip ridges) with `ridge_cap` on top |
| `rafters` | from, to (wall outline at beam height), reach, block, [phase], [posts], [dentil], [beam], [beam_reach], [lanterns], [lamps], [boards], [pack], [pack_height] | two-tier rafter eave: beams along the wall tops running `beam_reach` (3) past the corners with lanterns under the ends and under a beam tail over each of `posts` (positions along each wall from its corner); lower rafters on alternate columns (`phase` 0/1, from `from`) reach 3 out a level up with redstone lamps and dust between them; upper rafters on the other columns reach `reach` out a level higher; `boards` close the overhang, `pack` fills behind it up to the floor above. Put the `tile_roof` after it |
| `tile_roof` | from, to (outer edge at eave height), rows, block (a slab), [depth], [phase], [backing], [lift], [lip], [lip_under], [lip_alt], [lip_alt_under], [tip], [lantern], [ridge], [flat_last] | ribbed tile skirt: ring 0 is the lip (trapdoors on slabs, `lip`/`lip_alt` alternating by column), `rows` rings of tiles climb a block every `depth` (2) rings, ribs on alternate columns are double slabs, `backing` behind every step so no slit opens, corners turn up `lift` (2) to a `tip` with a lantern, `ridge` runs up the diagonals, `flat_last` levels the last row for a railing. A tutorial pagoda storey is `rafters` + `tile_roof`; see `blueprints/example-pagoda.json` |
| `staircase` | from (bottom step), facing (climb direction), rise, block (stairs), [width], [headroom] | straight flight; clears headroom, cutting the hole in the floor above; put it after floors and `furnish` |
| `hanging_lantern` | pos (air cell under the ceiling), [chain], [block] | lantern on a chain |
| `furnish` | from, to (room air; lower y = floor level), theme, [wood], [colour], [skip_corners], [keep_clear: [[from,to],...]], [lanterns], [seed] | themed furniture along the walls, a centre piece, a piece in each corner, hanging lanterns. Themes: hall, tea_room, study, bedroom, shrine, lookout. `keep_clear` boxes (any height) stay empty: doorways, stair runs and landings |
| `swept_roof` | from, to, block (a slab), depth, [lift], [fill], [fill_from], [shingles: stairs block] | Japanese/Chinese eave skirt: rises half a block per block inward for `depth` blocks, corners raised `lift` half-blocks; centre left open for a gable or upper storey; `fill` packs blocks under cells `fill_from`+ in from the eave |
| `cylinder` | center, radius, height, block, [hollow] | round tower; center is the base middle |
| `cone_roof` | center, radius, height, block | tower cap |
| `crenellations` | from, to, block | alternating battlements around a rectangle at the lower y |
| `door` | pos, block, [facing], [hinge] | both door halves; pos is the lower one |
| `blocks` | block, at: [[x,y,z], ...] | one block type at listed positions |
| `layers` | origin, palette, layers | text slices: layers bottom-to-top, rows north-to-south, characters west-to-east; characters not in the palette are skipped |

**Groups** build child parts once and copy them:

```json
{"type": "group", "center": [13, 13], "symmetry": "rotate4",
 "repeat": {"count": 4, "offset": [0, 7, 0]}, "offset": [0, 6, 0],
 "parts": [ ...one face of one floor... ]}
```

`symmetry` is `rotate4`, `rotate2`, `mirror_x`, `mirror_z` or `mirror_both` about
`center` `[x, z]` (whole numbers, or both ending in .5); stairs, doors and logs
are turned to match. Order applied: symmetry, then `repeat`, then `offset`.
Groups can nest.

**Mix** scatters similar blocks for texture. Add to any part with a `block`:
`"mix": {"deepslate_tile_slab": 5, "deepslate_brick_slab": 2}, "seed": 1`.
Weights are whole numbers; each cell keeps its facing/half, so mix slabs with
slabs and stairs with stairs. List the main block to keep it in the scatter.

Blocks are ids with optional state: `oak_planks`, `oak_stairs[facing=east,half=top]`,
`spruce_slab[type=top]`, `oak_log[axis=x]`. `minecraft:` is assumed. Roof parts set
stair `facing` for you. A stair's `facing` is the direction you walk when climbing it.
Fences, panes and walls connect on their own when placed.

## Rules

- Use vanilla blocks unless the user gives a modded id or asks for a mod's
  blocks; `place` checks every block against the server first and aborts if one
  is unknown. `mcbuild palette <image> --mods chipped,rechiseled` also matches
  those mods' full blocks (slower; thousands of near-identical variants make
  its suggestions noisier, so use it when the build is known to use the mod).
  Modded stairs/slabs/fences get outlines from their name; other odd modded
  shapes are treated as full blocks by `check` and `compare`.
- Keep one blueprint file per build and edit it in place when refining.
- RCON settings live in `.env` (see `.env.example`); never print or commit the password.
- RCON commands go one at a time: vanilla RCON drops the connection if requests
  are pipelined, so keep `PIPELINE_WINDOW` at 1 in `mcbuild/rcon.py`.
- Tests: `.\.venv\Scripts\python.exe -m pytest --cov`.
