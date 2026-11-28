"""Command line: preview, ping, whereami, place, undo."""

import argparse
import os
import sys
from pathlib import Path
from typing import Sequence

from PIL import Image, ImageOps

from mcbuild.blocks import is_air
from mcbuild.blueprint import Blueprint, BlueprintError, block_counts, load_blueprint
from mcbuild.buildlog import (
    BuildLogError, file_digest, latest_log, mark_undone, new_record, read_log, write_log,
)
from mcbuild.commands import (
    CommandError, clear_commands, forceload_command, grid_to_commands, in_dimension,
)
from mcbuild.config import ConfigError, load_config
from mcbuild.placer import (PlacementError, RunResult, invalid_blocks, player_location, player_position,
                            run_commands)
from mcbuild.rcon import RconClient, RconError
from mcbuild.render import VIEWS, render_sheet, render_view
from mcbuild.render3d import Camera, render_scene, side_by_side, zoom_tiles
from mcbuild.buildlog import BuildRecord
from mcbuild.camera import RETURN_FILE, frame, recall, remember, return_command, teleport_command, viewpoints
from mcbuild.check import MAX_ROOM_CHECK_CELLS, Issue, check_grid, entered_rooms
from mcbuild.verify import VerifyResult, plan_cells, verify
from mcbuild.states import resolve_states
from mcbuild.compare import BANDS, comparison_sheet, fit_camera, report_lines, score_camera
from mcbuild.palette import build_library, expand_allowed, match_picture, palette_sheet, repaint, summary_lines
from mcbuild.video import (
    STEP_PER_SHEET, STEP_TILE_WIDTH, VideoError, clock, contact_sheet, frame_name, parse_time, pick_views, probe,
    sample_parts, save_frame, step_sheet,
)
from mcbuild.captions import DEFAULT_BOX, PER_SHEET, caption_sheets, captions_markdown, keep_changes, sample_strips
from mcbuild.silhouette import band_levels, cut_out_warnings, normalise, parse_colour, reference_mask, solid_cells
from mcbuild.textures import TextureError, TextureSet, extract_textures, find_client_jar
from mcbuild.assets import AssetError, BlockModels, extract_mod_assets, extract_models

Pos = tuple[int, int, int]

DEFAULT_DIMENSION = "minecraft:overworld"
DEFAULT_OFFSET = (2, 0, 2)
PREVIEW_DIR = Path("previews")
PROGRESS_EVERY = 50
MAX_FAILURES_SHOWN = 10
AFTER_PLACE_SAMPLE = 800  # blocks read back after each placement
DEFAULT_SAMPLES = 48      # frames: samples taken evenly over the video
DEFAULT_PICKS = 8         # frames: views saved at full size
HANDLED_ERRORS = (BlueprintError, BuildLogError, CommandError, ConfigError, PlacementError,
                  RconError, TextureError, AssetError, VideoError, ValueError, OSError,
                  Image.DecompressionBombError)


def emit(message: str = "") -> None:
    sys.stdout.write(message + "\n")


def _connect() -> RconClient:
    config = load_config()
    return RconClient(config.host, config.port, config.password)


def _top(origin: Pos, size: Pos) -> Pos:
    return (origin[0] + size[0] - 1, origin[1] + size[1] - 1, origin[2] + size[2] - 1)


def _describe(blueprint: Blueprint) -> None:
    size = blueprint.size
    counts = block_counts(blueprint.grid)
    emit(f"{blueprint.name}: {size[0]} wide (x) x {size[1]} tall (y) x {size[2]} deep (z), "
         f"{sum(counts.values())} blocks")
    for block, count in counts.items():
        emit(f"  {count:>6}  {block}")


def cmd_preview(args: argparse.Namespace) -> int:
    blueprint = load_blueprint(args.blueprint)
    _describe(blueprint)
    image = render_sheet(blueprint.grid) if args.view == "all" else render_view(blueprint.grid, args.view)
    out = args.out or PREVIEW_DIR / f"{Path(args.blueprint).stem}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(out)
    emit(f"preview written to {out}")
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    """Textured view from a chosen angle, optionally beside a reference image."""
    blueprint = load_blueprint(args.blueprint)
    _describe(blueprint)
    textures, models = TextureSet(), BlockModels()
    if not textures.available:
        emit("no textures cached, using flat colours (run 'mcbuild textures' once)")
    if not models.available:
        emit("no block models cached, so block shapes are approximate (run 'mcbuild textures' once)")
    grid = blueprint.grid
    if args.cut is not None:
        grid = {pos: block for pos, block in grid.items() if pos[1] <= args.cut}
        if not grid:
            raise ValueError(f"--cut {args.cut} removes every block")
    if args.above is not None:
        grid = {pos: block for pos, block in grid.items() if pos[1] >= args.above}
        if not any(not is_air(block) for block in grid.values()):
            raise ValueError(f"--above {args.above} removes every block")
    image = render_scene(grid, Camera(args.yaw, args.pitch, args.scale, args.distance), textures, models)
    if args.compare is not None:
        with Image.open(args.compare) as reference:
            image = side_by_side(reference, image)
    out = args.out or PREVIEW_DIR / f"{Path(args.blueprint).stem}-render.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(out)
    emit(f"render written to {out}")
    return 0


def _camera_text(camera: Camera) -> str:
    view = "flat" if camera.distance is None else f"perspective from {camera.distance:g} blocks"
    return f"yaw {camera.yaw:g}, pitch {camera.pitch:g}, {view}"


def _render_flags(camera: Camera) -> str:
    extra = "" if camera.distance is None else f" --distance {camera.distance:g}"
    return f"--yaw {camera.yaw:g} --pitch {camera.pitch:g}{extra}"


def cmd_compare(args: argparse.Namespace) -> int:
    """Fit the camera to a reference picture's outline and report where the blueprint differs."""
    blueprint = load_blueprint(args.blueprint)
    cells = solid_cells(resolve_states(blueprint.grid))
    picture = _open_picture(args.image)
    colours = [parse_colour(text) for text in args.background or []]
    cut_out = reference_mask(picture, colours, [tuple(area) for area in args.ignore or []])
    for warning in cut_out_warnings(cut_out):
        emit(f"warning: {warning}. Check the left panel of the sheet; --background and --ignore help.")
    reference = normalise(cut_out)
    picture = _flatten(picture)
    if args.no_fit:
        camera = Camera(45.0 if args.yaw is None else args.yaw, 30.0 if args.pitch is None else args.pitch,
                        distance=args.distance)
        fit = score_camera(cells, reference, camera)
    else:
        emit("fitting the camera to the picture's outline...")
        fit = fit_camera(cells, reference, args.yaw, args.pitch, perspective=not args.flat,
                         distance=args.distance, progress=_progress_every(25))
    emit(f"camera: {_camera_text(fit.camera)}; outline overlap {fit.score:.1%} ({fit.tried} views drawn)")
    emit(f"  same view: mcbuild render {args.blueprint} {_render_flags(fit.camera)}")
    emit()
    levels = band_levels(cells, fit.camera, BANDS)
    for line in report_lines(reference, fit.outline, fit.camera.pitch, levels):
        emit(line)
    render = render_scene(blueprint.grid, fit.camera, TextureSet(), BlockModels())
    out = args.out or PREVIEW_DIR / f"{Path(args.blueprint).stem}-compare.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    comparison_sheet(picture, cut_out, render, reference, fit.outline).save(out)
    emit()
    emit(f"comparison written to {out}: check the left panel first (the cut-out must cover only the build; "
         "use --background or --ignore if it does not)")
    return 0


def _time_arg(text: str) -> float:
    try:
        return parse_time(text)
    except VideoError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _frames_at(args: argparse.Namespace, path: Path, info, out_dir: Path) -> int:
    """Save the frames at the given times at full size and tile them on labelled step sheets."""
    if args.count is not None or args.pick is not None or args.start is not None or args.end is not None:
        raise ValueError("--count, --pick, --start and --end are for sampling; leave them out with --at")
    if args.tile < 16:
        raise ValueError("--tile must be at least 16 pixels")
    times = [parse_time(text) for text in args.at]
    late = [clock(time) for time in times if time > info.duration]
    if late:
        raise ValueError(f"{', '.join(late)} is past the end of the video ({clock(info.duration)})")
    frames = []
    for time in times:
        saved = save_frame(path, time, out_dir / frame_name(path.stem, time))
        emit(f"  {clock(time):>8}  {saved}")
        with Image.open(saved) as image:
            frames.append((clock(time), image.convert("RGB")))
    emit(f"saved {len(frames)} frames at full size")
    chunks = [frames[i:i + STEP_PER_SHEET] for i in range(0, len(frames), STEP_PER_SHEET)]
    for number, chunk in enumerate(chunks, 1):
        suffix = f"-{number}" if len(chunks) > 1 else ""
        sheet_path = out_dir / f"{path.stem}-{args.name}{suffix}.png"
        step_sheet(chunk, args.tile).save(sheet_path)
        emit(f"step sheet: {sheet_path}")
    return 0


def cmd_captions(args: argparse.Namespace) -> int:
    """Sample a tutorial's caption strip, keep each caption once and stack them into sheets with an index."""
    info = probe(args.video)
    emit(f"{args.video}: {info.duration:.1f} s, {info.width}x{info.height}")
    captions = keep_changes(sample_strips(args.video, info, args.box, args.rate, args.start, args.end))
    if not captions:
        emit("no captions found; check --box against a frame (white text in that strip is what is read)")
        return 0
    out_dir = args.out or PREVIEW_DIR / "frames" / args.video.stem / "captions"
    out_dir.mkdir(parents=True, exist_ok=True)
    names = []
    for number, sheet in enumerate(caption_sheets(captions, args.per_sheet), 1):
        name = f"{args.video.stem}-captions-{number:02d}.png"
        sheet.save(out_dir / name)
        names.append(name)
    index = out_dir / f"{args.video.stem}-captions.md"
    index.write_text(captions_markdown(captions, names, args.per_sheet, args.video.name), encoding="utf-8")
    emit(f"{len(captions)} captions on {len(names)} sheet(s) in {out_dir}")
    emit(f"index (start of the step log): {index}")
    emit("next: read every sheet, fill in the index, then pull frames with: frames <video> --at <times>")
    return 0


def cmd_frames(args: argparse.Namespace) -> int:
    """Sample a video (or a build's videos in parts, in order), save the clearest and most different
    views, and a contact sheet of all samples. With --at, save the frames at those times instead."""
    videos = list(args.video)
    numbers = list(range(1, len(videos) + 1))
    if args.part is not None:
        if not 1 <= args.part <= len(videos):
            raise ValueError(f"--part must be 1 to {len(videos)}")
        videos, numbers = [videos[args.part - 1]], [args.part]
    if args.at and len(videos) > 1:
        raise ValueError("--at needs a single video; pick one part with --part")
    infos = [(path, probe(path)) for path in videos]
    for number, (path, info) in zip(numbers, infos):
        label = f"part {number}: " if len(args.video) > 1 else ""
        emit(f"{label}{path}: {info.duration:.1f} s, {info.width}x{info.height}")
    first = Path(videos[0]).stem
    out_dir = args.out or PREVIEW_DIR / "frames" / (first if len(args.video) == 1 else f"{first}-parts")
    if args.at:
        return _frames_at(args, Path(videos[0]), infos[0][1], out_dir)
    count = DEFAULT_SAMPLES if args.count is None else args.count
    sampled = sample_parts(infos, count, args.start, args.end)
    picked = pick_views(sampled, DEFAULT_PICKS if args.pick is None else args.pick)
    shortfall = f" (asked for {count}; the video or time range gave fewer)" if len(sampled) < count else ""
    emit(f"sampled {len(sampled)} frames{shortfall} in {sampled[-1].shot + 1} shot(s); saving {len(picked)} views:")
    for frame in picked:
        path = videos[frame.part]
        part = f"part {numbers[frame.part]}  " if len(args.video) > 1 else ""
        saved = save_frame(path, frame.time, out_dir / frame_name(Path(path).stem, frame.time))
        emit(f"  {part}{frame.time:8.2f} s  shot {frame.shot + 1:<3} sharpness {frame.sharpness:5.1f}  {saved}")
    sheet_path = out_dir / f"{first}-sheet.png"
    contact_sheet(sampled, picked).save(sheet_path)
    emit(f"contact sheet of every sample (picked views outlined in red): {sheet_path}")
    emit("next: read the sheet, then use the saved views with zoom, palette and compare")
    return 0


def cmd_palette(args: argparse.Namespace) -> int:
    """Match the picture's build, patch by patch, to the game's block textures."""
    textures, models = TextureSet(), BlockModels()
    if not textures.available or not models.available:
        raise ValueError("block textures and models are not cached; run 'mcbuild textures' once first")
    picture = _open_picture(args.image)
    colours = [parse_colour(text) for text in args.background or []]
    cut_out = reference_mask(picture, colours, [tuple(area) for area in args.ignore or []])
    for warning in cut_out_warnings(cut_out):
        emit(f"warning: {warning}. Check the sheet; --background and --ignore help.")
    picture = _flatten(picture)
    mods = [name.strip() for name in (args.mods or "").split(",") if name.strip()]
    only = _materials(args, models) if args.only or args.only_file else None
    library = build_library(models, textures, mods, only)
    if only is not None:
        matched = {swatch.block for swatch in library}
        emit(f"matching only the materials list: {', '.join(sorted(n.removeprefix('minecraft:') for n in matched))}")
        missing = sorted(n.removeprefix("minecraft:") for n in only - matched)
        if missing:
            emit(f"note: not full blocks, so not matched: {', '.join(missing)}")
        if not library:
            raise ValueError("none of the listed blocks is a full block with a texture to match")
    if mods and len(library) > LARGE_LIBRARY:
        emit(f"note: matching against {len(library)} block faces; this can take a few minutes")
    matches, gains = match_picture(picture, cut_out, library, args.patch)
    emit(f"colour cast taken out of the picture: red x{gains[0]:.2f}, green x{gains[1]:.2f}, blue x{gains[2]:.2f}")
    for line in summary_lines(matches):
        emit(line)
    out = args.out or PREVIEW_DIR / f"{Path(args.image).stem}-palette.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    palette_sheet(picture, repaint(picture, matches, textures), matches, textures).save(out)
    emit()
    emit(f"palette written to {out}: the middle panel repaints each patch with its matched block; "
         f"compared against {len(library)} block faces. Colours under coloured or shader lighting shift, "
         "so treat close look-alikes as equal candidates.")
    return 0


def _materials(args: argparse.Namespace, models: BlockModels) -> set[str]:
    """The full blocks named by --only and --only-file (a video's materials list, one per line or
    comma-separated; '#' starts a comment)."""
    names = [name for name in (args.only or "").split(",")]
    if args.only_file:
        for line in Path(args.only_file).read_text(encoding="utf-8").splitlines():
            names += line.split("#", 1)[0].split(",")
    known = set(models.block_names()) | set(models.modded_block_names())
    allowed, unknown = expand_allowed(names, known)
    if unknown:
        emit(f"note: no full block to match for {', '.join(unknown)} (small or see-through blocks are left out)")
    if not allowed:
        raise ValueError("--only/--only-file named no block that palette can match")
    return allowed


PICTURE_LIMIT = 1600  # longest side a reference picture is reduced to before anything else
LARGE_LIBRARY = 2000  # palette libraries bigger than this get a note that matching will be slow


def _open_picture(path: Path) -> Image.Image:
    """A reference picture turned upright (camera rotation tags) and reduced to a workable size,
    keeping any transparency."""
    with Image.open(path) as source:
        source.draft("RGB", (PICTURE_LIMIT, PICTURE_LIMIT))  # JPEGs decode straight at a smaller size
        picture = ImageOps.exif_transpose(source).convert("RGBA")
    picture.thumbnail((PICTURE_LIMIT, PICTURE_LIMIT), Image.LANCZOS)
    return picture


def _flatten(picture: Image.Image) -> Image.Image:
    """Transparent parts on white, for showing."""
    flat = Image.new("RGB", picture.size, (255, 255, 255))
    flat.paste(picture, mask=picture.getchannel("A"))
    return flat


def _progress_every(step: int):
    def report(count: int) -> None:
        if count % step == 0:
            sys.stdout.write(f"  {count} views\n")
            sys.stdout.flush()
    return report


def _launcher_roots() -> list[Path]:
    appdata, home = os.environ.get("APPDATA"), Path.home()
    roots = [home / "curseforge" / "minecraft" / "Install" / "versions"]
    return ([Path(appdata) / ".minecraft" / "versions"] if appdata else []) + roots


def cmd_textures(args: argparse.Namespace) -> int:
    if args.mods is not None and args.instance is not None:
        raise ValueError("give --mods or --instance, not both")
    if not args.skip_vanilla:
        jar = args.jar or find_client_jar(_launcher_roots())
        count = extract_textures(jar)
        states, models = extract_models(jar)
        emit(f"copied {count} block textures, {states} block states and {models} block models from {jar}")
        if not states or not models:
            emit("no block models in that jar, so renders will use approximate shapes")
    folder = args.mods if args.mods is not None else _mod_folder(args.instance) if args.instance else None
    if folder is not None:
        jars = sorted(folder.glob("*.jar"))
        if not jars:
            raise ValueError(f"no mod jars in {folder}")
        emit(f"reading block art from {len(jars)} mod jars in {folder} (nothing in them is run)...")
        found = extract_mod_assets(jars)
        emit(f"copied {found.states} block states, {found.models} block models and {found.textures} block "
             f"textures from {found.namespaces} mods" + (f"; {found.skipped_jars} jars could not be opened"
                                                          if found.skipped_jars else "")
             + (f"; {found.failed_writes} files could not be written" if found.failed_writes else ""))
    elif args.skip_vanilla:
        raise ValueError("--skip-vanilla needs --mods or --instance")
    return 0


def _mod_folder(name: str) -> Path:
    """The mods folder of the one CurseForge instance whose name contains ``name``."""
    instances = Path.home() / "curseforge" / "minecraft" / "Instances"
    matches = [path for path in instances.glob("*") if path.is_dir() and name.lower() in path.name.lower()]
    if len(matches) != 1:
        found = ", ".join(sorted(path.name for path in instances.glob("*") if path.is_dir())) or "none"
        raise ValueError(f"'{name}' matches {len(matches)} CurseForge instances (instances: {found}); "
                         "give more of the name or use --mods <folder>")
    mods = matches[0] / "mods"
    if not mods.is_dir():
        raise ValueError(f"{matches[0].name} has no mods folder")
    return mods


def cmd_zoom(args: argparse.Namespace) -> int:
    """Cut a reference image into enlarged tiles so small details can be read."""
    with Image.open(args.image) as source:
        tiles = zoom_tiles(source.convert("RGB"), args.rows, args.cols, args.factor)
    out_dir = args.out or PREVIEW_DIR / "zoom"
    out_dir.mkdir(parents=True, exist_ok=True)
    for label, tile in tiles:
        path = out_dir / f"{Path(args.image).stem}-{label}.png"
        tile.save(path)
        emit(str(path))
    return 0


def _report_issues(issues: list[Issue]) -> int:
    """Print check results; returns the number of errors."""
    errors = [issue for issue in issues if issue.severity == "error"]
    for issue in issues:
        emit(f"  {issue.severity.upper():7} {issue.kind}: {issue.message}")
    if not issues:
        emit("  no problems found")
    return len(errors)


def cmd_check(args: argparse.Namespace) -> int:
    blueprint = load_blueprint(args.blueprint)
    _describe(blueprint)
    emit("structure check:")
    return 1 if _report_issues(check_grid(resolve_states(blueprint.grid))) else 0


def cmd_camera(args: argparse.Namespace) -> int:
    """Teleport a player to a render's camera spot, or back to where they were."""
    if args.back:
        player, pos, dimension = recall()
        with _connect() as rcon:
            reply = rcon.command(return_command(player, pos, dimension)).strip()
        emit(reply)
        if not reply.startswith("Teleported"):
            emit(f"{player} was not moved; the saved spot is kept for another 'mcbuild camera --back'")
            return 1
        RETURN_FILE.unlink(missing_ok=True)
        return 0
    record = read_log(args.log or latest_log())
    if args.view is not None:
        views = _views(record, args.yaw)
        if not 1 <= args.view <= len(views):
            raise ValueError(f"--view must be 1 to {len(views)} (see 'mcbuild views')")
        label, shot = views[args.view - 1]
    else:
        label, shot = "outside", frame(record, args.yaw, args.pitch, args.distance)
    command = teleport_command(args.player, shot, record.dimension)
    if args.dry_run:
        emit(command)
        return 0
    with _connect() as rcon:
        if not _touring(args.player):  # keep the spot from before the first move of a tour
            pos, dimension = player_position(rcon, args.player)
            remember(args.player, pos, dimension)
        reply = rcon.command(command).strip()
    emit(reply)
    if not reply.startswith("Teleported"):
        emit(f"{args.player} was not moved")
        return 1
    _, saved, _ = recall()
    emit(f"{args.player} moved to view '{record.name}' ({label}); 'mcbuild camera --back' returns them "
         f"to {saved[0]:.2f} {saved[1]:.2f} {saved[2]:.2f}")
    return 0


def _touring(player: str) -> bool:
    """Whether this player's spot from before the tour is already saved."""
    try:
        return recall()[0] == player
    except ValueError:
        return False  # no file, or one from someone else / unreadable: save a fresh spot


def _blueprint_for(record: BuildRecord) -> tuple[Path, Blueprint]:
    """The blueprint a build was placed from, warning if it has changed since."""
    path = Path(record.blueprint) if record.blueprint else Path("blueprints") / f"{record.name}.json"
    blueprint = load_blueprint(path)
    if record.digest and file_digest(path) != record.digest:
        emit(f"note: {path} has changed since '{record.name}' was placed; using the current file")
    return path, blueprint


def _views(record: BuildRecord, reference_yaw: float) -> list:
    grid = resolve_states(_blueprint_for(record)[1].grid)
    volume = 1
    for low, high in zip(record.min, record.max):
        volume *= high - low + 1
    if volume > MAX_ROOM_CHECK_CELLS:
        emit(f"note: the build's box is over {MAX_ROOM_CHECK_CELLS:,} blocks, so rooms are not searched "
             "and only outside views are listed")
    return viewpoints(record, grid, entered_rooms(grid), reference_yaw)


def cmd_views(args: argparse.Namespace) -> int:
    """List the camera views of the latest build: outside corners and every floor inside."""
    record = read_log(args.log or latest_log())
    for number, (label, shot) in enumerate(_views(record, args.yaw), start=1):
        emit(f"  {number:>2}. {label}: {shot.x} {shot.y} {shot.z} facing {shot.yaw} {shot.pitch}")
    return 0


def cmd_ping(_: argparse.Namespace) -> int:
    with _connect() as rcon:
        emit(rcon.command("list").strip())
    return 0


def cmd_whereami(args: argparse.Namespace) -> int:
    with _connect() as rcon:
        pos, dimension = player_location(rcon, args.player)
    emit(f"{args.player} is at {pos[0]} {pos[1]} {pos[2]} in {dimension}")
    return 0


def _report(result: RunResult) -> None:
    emit(f"sent {result.sent} commands, {len(result.failures)} failed")
    for failure in result.failures[:MAX_FAILURES_SHOWN]:
        emit(f"  FAILED {failure.command}\n         -> {failure.response}")
    if len(result.failures) > MAX_FAILURES_SHOWN:
        emit(f"  ... and {len(result.failures) - MAX_FAILURES_SHOWN} more")


def _progress(done: int, total: int) -> None:
    if done % PROGRESS_EVERY == 0 or done == total:
        emit(f"  {done}/{total}")


def _resolve_target(args: argparse.Namespace, rcon: RconClient | None) -> tuple[Pos, str]:
    if args.origin is not None:
        return (args.origin[0], args.origin[1], args.origin[2]), args.dimension or DEFAULT_DIMENSION
    if args.dimension is not None:
        raise ValueError("--dimension cannot be combined with --at-player (the player's is used)")
    if rcon is None:
        raise ValueError("--dry-run needs --origin (it does not contact the server)")
    pos, dimension = player_location(rcon, args.at_player)
    offset = args.offset
    return (pos[0] + offset[0], pos[1] + offset[1], pos[2] + offset[2]), dimension


def _build_commands(blueprint: Blueprint, origin: Pos, clear_first: bool) -> list[str]:
    """Commands for the build, with stair corners and fence/wall joins set as the game would."""
    clearing = clear_commands(origin, _top(origin, blueprint.size)) if clear_first else []
    return clearing + grid_to_commands(resolve_states(blueprint.grid), origin)


def _place(args: argparse.Namespace, blueprint: Blueprint, rcon: RconClient) -> int:
    bad = invalid_blocks(rcon, resolve_states(blueprint.grid).values())
    if bad:
        emit("the server does not accept these blocks; nothing was placed:")
        for failure in bad:
            emit(f"  {failure.command} -> {failure.response}")
        return 1
    origin, dimension = _resolve_target(args, rcon)
    top = _top(origin, blueprint.size)
    commands = in_dimension(_build_commands(blueprint, origin, args.clear_first), dimension)
    emit(f"placing at {origin[0]} {origin[1]} {origin[2]} in {dimension} ({len(commands)} commands)")
    # Logged before anything is sent, so a build interrupted halfway can still be undone.
    log = write_log(new_record(blueprint.name, dimension, origin, blueprint.size, len(commands),
                               blueprint=Path(args.blueprint).resolve()))
    emit(f"build log: {log}")
    loaded_here = args.forceload and _forceload(rcon, "add", origin, top, dimension)
    verified = True
    try:
        result = run_commands(rcon, commands, on_progress=_progress, delay=args.delay)
        _report(result)
        if not args.no_verify:  # while any forceloaded chunks are still held
            grid = resolve_states(blueprint.grid)
            cells = plan_cells(grid, AFTER_PLACE_SAMPLE)
            emit(f"verifying {len(cells)} blocks in the world (every fragile block and a sample of the rest)")
            verified = _report_verify(verify(rcon, grid, origin, dimension, cells))
    finally:
        if loaded_here:
            _release_forceload(rcon, origin, top, dimension)
    return 0 if result.ok and verified else 1


def _report_verify(result: VerifyResult) -> bool:
    """Print what verify found; True when everything matched."""
    if result.ok:
        emit(f"  all {result.checked} checked blocks match the blueprint")
        return True
    emit(f"  {len(result.mismatches)} of {result.checked} checked blocks differ from the blueprint:")
    by_kind: dict[str, list] = {}
    for mismatch in result.mismatches:
        by_kind.setdefault(mismatch.found, []).append(mismatch)
    for kind, items in by_kind.items():
        emit(f"    {len(items)} {kind}")
        for item in items[:MAX_FAILURES_SHOWN]:
            x, y, z = item.pos
            note = f" (server said: {item.reply})" if item.reply else ""
            emit(f"      {x} {y} {z}: expected {item.expected}{note}")
        if len(items) > MAX_FAILURES_SHOWN:
            emit(f"      ... and {len(items) - MAX_FAILURES_SHOWN} more")
    return False


def cmd_verify(args: argparse.Namespace) -> int:
    """Compare a placed build with its blueprint, block by block."""
    record = read_log(args.log or latest_log())
    grid = resolve_states(_blueprint_for(record)[1].grid)
    cells = plan_cells(grid, args.sample, args.seed)
    emit(f"verifying '{record.name}' at {record.origin} in {record.dimension}: {len(cells)} blocks")
    with _connect() as rcon:
        ok = _report_verify(verify(rcon, grid, record.origin, record.dimension, cells))
    return 0 if ok else 1


def _forceload(rcon: RconClient, action: str, lo: Pos, hi: Pos, dimension: str) -> bool:
    """Run a forceload command; True when the server marked or unmarked chunks."""
    command = in_dimension([forceload_command(action, lo, hi)], dimension)[0]
    reply = rcon.command(command).strip()
    changed = reply.startswith(("Marked", "Unmarked"))
    if not changed:
        emit(f"forceload {action}: {reply or 'no reply'}")
        if action == "add" and reply.startswith("No chunks"):
            # Already force-loaded (by hand, or by a placement that was stopped part-way). Leave them,
            # since they may be wanted, but say how to let them go.
            release = command.replace("forceload add", "forceload remove")
            emit(f"  these chunks were already force-loaded and stay that way after this build; if a stopped "
                 f"placement left them, release them over RCON with: {release}")
    return changed


def _release_forceload(rcon: RconClient, lo: Pos, hi: Pos, dimension: str) -> None:
    try:
        _forceload(rcon, "remove", lo, hi, dimension)
    except RconError as error:
        emit(f"could not release forceloaded chunks ({error}); run 'forceload remove' by hand")


def cmd_place(args: argparse.Namespace) -> int:
    blueprint = load_blueprint(args.blueprint)
    _describe(blueprint)
    emit("structure check:")
    errors = _report_issues(check_grid(resolve_states(blueprint.grid)))
    if errors and not args.dry_run and not args.allow_issues:
        emit(f"not placing: {errors} error(s) above would show in the world "
             "(fix the blueprint, or pass --allow-issues to place anyway)")
        return 1
    if args.dry_run:
        origin, dimension = _resolve_target(args, None)
        for command in in_dimension(_build_commands(blueprint, origin, args.clear_first), dimension):
            emit(command)
        return 0
    with _connect() as rcon:
        return _place(args, blueprint, rcon)


def cmd_undo(args: argparse.Namespace) -> int:
    path = args.log or latest_log()
    record = read_log(path)
    commands = in_dimension(clear_commands(record.min, record.max), record.dimension)
    emit(f"clearing '{record.name}' from {record.min} to {record.max} in {record.dimension}")
    with _connect() as rcon:
        result = run_commands(rcon, commands)
    _report(result)
    if result.ok:
        mark_undone(path)
    return 0 if result.ok else 1


def _add_place_parser(sub: argparse._SubParsersAction) -> None:
    place = sub.add_parser("place", help="place a blueprint in the world")
    place.add_argument("blueprint", type=Path)
    target = place.add_mutually_exclusive_group(required=True)
    target.add_argument("--origin", type=int, nargs=3, metavar=("X", "Y", "Z"))
    target.add_argument("--at-player", metavar="NAME")
    place.add_argument("--offset", type=int, nargs=3, default=DEFAULT_OFFSET, metavar=("DX", "DY", "DZ"),
                       help="shift from the player's block when using --at-player")
    place.add_argument("--dimension", help=f"with --origin; default {DEFAULT_DIMENSION}")
    place.add_argument("--clear-first", action="store_true", help="fill the build's box with air first")
    place.add_argument("--forceload", action="store_true", help="load the chunks while placing")
    place.add_argument("--delay", type=float, default=0.0, help="seconds to wait between commands")
    place.add_argument("--dry-run", action="store_true", help="print the commands instead of sending them")
    place.add_argument("--allow-issues", action="store_true", help="place even if the structure check finds errors")
    place.add_argument("--no-verify", action="store_true", help="skip reading blocks back after placing")
    place.set_defaults(handler=cmd_place)

    verify_cmd = sub.add_parser("verify", help="compare a placed build with its blueprint, block by block")
    verify_cmd.add_argument("--log", type=Path, help="build log to verify (default: the latest build)")
    verify_cmd.add_argument("--sample", type=int, help="check every fragile block plus this many in all")
    verify_cmd.add_argument("--seed", type=int, default=0)
    verify_cmd.set_defaults(handler=cmd_verify)

    camera = sub.add_parser("camera", help="teleport a player to view the last build from a render angle")
    camera.add_argument("--player", help="who to move (not needed with --back)")
    camera.add_argument("--yaw", type=float, default=330.0)
    camera.add_argument("--pitch", type=float, default=22.0)
    camera.add_argument("--distance", type=float, help="blocks from the build's centre (default: fit)")
    camera.add_argument("--log", type=Path, help="build log to frame (default: the latest build)")
    camera.add_argument("--back", action="store_true", help="return the player to where they were")
    camera.add_argument("--dry-run", action="store_true", help="print the teleport instead of sending it")
    camera.add_argument("--view", type=int, help="go to a numbered view from 'mcbuild views'")

    views = sub.add_parser("views", help="list camera views of the latest build, outside and every floor")
    views.add_argument("--log", type=Path, help="build log (default: the latest build)")
    views.add_argument("--yaw", type=float, default=330.0, help="reference angle to list first")
    views.set_defaults(handler=cmd_views)
    camera.set_defaults(handler=cmd_camera)

    check = sub.add_parser("check", help="look for gaps, floating blocks and empty or sealed rooms")
    check.add_argument("blueprint", type=Path)
    check.set_defaults(handler=cmd_check)


def _add_visual_parsers(sub: argparse._SubParsersAction) -> None:
    render = sub.add_parser("render", help="textured view of a blueprint from any angle")
    render.add_argument("blueprint", type=Path)
    render.add_argument("--yaw", type=float, default=45.0,
                        help="where the camera stands, degrees clockwise from south (45 = south-east)")
    render.add_argument("--pitch", type=float, default=30.0,
                        help="degrees above the horizon; negative looks up from below (-85 to 85)")
    render.add_argument("--scale", type=float, help="pixels per block (default: fit)")
    render.add_argument("--distance", type=float,
                        help="perspective: eye this many blocks from the build's centre (default: flat view)")
    render.add_argument("--compare", type=Path, help="reference image to place beside the render")
    render.add_argument("--cut", type=int, metavar="Y",
                        help="leave out everything above this height, to look inside a floor")
    render.add_argument("--above", type=int, metavar="Y",
                        help="leave out everything below this height, so a negative --pitch can look up at "
                             "eaves without the floor in the way")
    render.add_argument("--out", type=Path)
    render.set_defaults(handler=cmd_render)

    compare = sub.add_parser("compare", help="fit the camera to a reference picture and measure the differences")
    compare.add_argument("blueprint", type=Path)
    compare.add_argument("image", type=Path, help="the reference picture")
    compare.add_argument("--yaw", type=float, help="starting guess for the camera angle (default: search all)")
    compare.add_argument("--pitch", type=float,
                         help="starting guess for the height angle; give a negative one for a picture taken "
                              "from below (the search stays on the side of the horizon it starts on)")
    compare.add_argument("--distance", type=float, help="fixed perspective distance in blocks")
    compare.add_argument("--flat", action="store_true", help="only try flat (orthographic) views")
    compare.add_argument("--no-fit", action="store_true", help="use --yaw/--pitch/--distance exactly")
    compare.add_argument("--background", action="append", metavar="#RRGGBB",
                         help="a backdrop colour in the picture (repeatable; default: the edge's colours)")
    compare.add_argument("--ignore", action="append", nargs=4, type=float, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
                         help="an area to treat as backdrop (logo, caption), as fractions 0-1 of the picture")
    compare.add_argument("--out", type=Path)
    compare.set_defaults(handler=cmd_compare)

    palette = sub.add_parser("palette", help="find which blocks a reference picture's build is made of")
    palette.add_argument("image", type=Path, help="the reference picture")
    palette.add_argument("--patch", type=int, help="pixels per patch, about one block (default: guessed)")
    palette.add_argument("--mods", metavar="NAMES",
                         help="also match these mods' blocks: comma-separated mod ids (e.g. chipped,create) or 'all' "
                              "(needs 'mcbuild textures --instance ...' first; 'all' is slow)")
    palette.add_argument("--background", action="append", metavar="#RRGGBB",
                         help="a backdrop colour in the picture (repeatable; default: the edge's colours)")
    palette.add_argument("--ignore", action="append", nargs=4, type=float, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
                         help="an area to leave out (logo, caption), as fractions 0-1 of the picture")
    palette.add_argument("--only", metavar="BLOCKS",
                         help="match only these blocks, comma-separated (a video's materials list; slabs, stairs, "
                              "fences and trapdoors count as the full block they are cut from)")
    palette.add_argument("--only-file", type=Path, metavar="FILE",
                         help="the same, read from a text file (one or more per line, '#' starts a comment)")
    palette.add_argument("--out", type=Path)
    palette.set_defaults(handler=cmd_palette)

    frames = sub.add_parser("frames", help="pick the clearest, most different views out of a build video")
    frames.add_argument("video", type=Path, nargs="+",
                        help="a video file saved on this computer; for a build in parts, every part in order")
    frames.add_argument("--part", type=int, help="with several videos, only look at this one (1 = the first)")
    frames.add_argument("--count", type=int,
                        help=f"frames to sample evenly (default {DEFAULT_SAMPLES}; shared across parts by length)")
    frames.add_argument("--pick", type=int, help=f"views to save at full size (default {DEFAULT_PICKS})")
    frames.add_argument("--at", nargs="+", metavar="TIME",
                        help="instead of sampling: save the frames at these times (75.5, 1:15 or 1:02:03) at "
                             "full size and tile them on a labelled step sheet")
    frames.add_argument("--name", default="steps", help="with --at: name for the step sheet (default steps)")
    frames.add_argument("--tile", type=int, default=STEP_TILE_WIDTH,
                        help=f"with --at: width of each frame on the step sheet (default {STEP_TILE_WIDTH})")
    frames.add_argument("--start", type=_time_arg, help="time to start from (seconds or m:ss)")
    frames.add_argument("--end", type=_time_arg, help="time to stop at (seconds or m:ss)")
    frames.add_argument("--out", type=Path, help="folder for the frames (default previews/frames/<video>)")
    frames.set_defaults(handler=cmd_frames)

    captions = sub.add_parser("captions", help="pull a tutorial's on-screen captions into sheets and a step index")
    captions.add_argument("video", type=Path, help="a video file saved on this computer")
    captions.add_argument("--box", type=float, nargs=4, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
                          default=list(DEFAULT_BOX),
                          help="where the captions sit, as fractions of the picture (default 0.08 0.80 0.92 0.97)")
    captions.add_argument("--rate", type=float, default=1.0, help="samples a second (default 1)")
    captions.add_argument("--per-sheet", type=int, default=PER_SHEET,
                          help=f"caption strips per sheet (default {PER_SHEET})")
    captions.add_argument("--start", type=_time_arg, help="time to start from (seconds or m:ss)")
    captions.add_argument("--end", type=_time_arg, help="time to stop at (seconds or m:ss)")
    captions.add_argument("--out", type=Path, help="folder (default previews/frames/<video>/captions)")
    captions.set_defaults(handler=cmd_captions)

    textures = sub.add_parser("textures", help="copy block textures from a local Minecraft jar")
    textures.add_argument("--jar", type=Path, help="client jar (default: newest installed)")
    textures.add_argument("--mods", type=Path, help="also copy block art from every mod jar in this folder")
    textures.add_argument("--instance", metavar="NAME",
                          help="also copy block art from this CurseForge instance's mods (part of its name)")
    textures.add_argument("--skip-vanilla", action="store_true", help="only copy the mods' block art")
    textures.set_defaults(handler=cmd_textures)

    zoom = sub.add_parser("zoom", help="split a reference image into enlarged tiles")
    zoom.add_argument("image", type=Path)
    zoom.add_argument("--rows", type=int, default=2)
    zoom.add_argument("--cols", type=int, default=2)
    zoom.add_argument("--factor", type=float, default=2.0)
    zoom.add_argument("--out", type=Path)
    zoom.set_defaults(handler=cmd_zoom)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mcbuild", description="Place blueprint builds over RCON.")
    sub = parser.add_subparsers(dest="action", required=True)

    preview = sub.add_parser("preview", help="render a blueprint to an image")
    preview.add_argument("blueprint", type=Path)
    preview.add_argument("--view", choices=("all", *VIEWS), default="all")
    preview.add_argument("--out", type=Path)
    preview.set_defaults(handler=cmd_preview)

    sub.add_parser("ping", help="check the RCON connection").set_defaults(handler=cmd_ping)

    where = sub.add_parser("whereami", help="show a player's position")
    where.add_argument("player")
    where.set_defaults(handler=cmd_whereami)

    _add_place_parser(sub)
    _add_visual_parsers(sub)

    undo = sub.add_parser("undo", help="clear the most recent build to air")
    undo.add_argument("--log", type=Path)
    undo.set_defaults(handler=cmd_undo)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.handler(args)
    except HANDLED_ERRORS as error:
        sys.stderr.write(f"error: {error}\n")
        return 1
