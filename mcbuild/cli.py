"""Command line: preview, ping, whereami, place, undo."""

import argparse
import json
import os
from dataclasses import replace
import sys
from pathlib import Path, PureWindowsPath
from typing import Sequence

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from mcbuild.blocks import is_air
from mcbuild.blueprint import MAX_DIMENSION, Blueprint, BlueprintError, block_counts, load_blueprint
from mcbuild.schematic import read_schematic, sponge_bytes
from mcbuild.buildlog import (
    BuildLogError, file_digest, latest_log, mark_undone, new_record, read_log, write_log,
)
from mcbuild.commands import (
    CommandError, clear_commands, forceload_command, grid_to_commands, in_dimension,
)
from mcbuild.config import ConfigError, load_config
from mcbuild.placer import (PlacementError, RunResult, ask_all, ask_tests, invalid_blocks, player_location, player_position,
                            run_commands)
from mcbuild.rcon import RconClient, RconError
from mcbuild.render import VIEWS, render_sheet, render_view
from mcbuild.render3d import Camera, render_scene, side_by_side, zoom_tiles
from mcbuild.buildlog import BuildRecord
from mcbuild.camera import (
    RETURN_FILE, Shot, frame, recall, remember, return_command, teleport_command, viewpoints,
)
from mcbuild.check import MAX_ROOM_CHECK_CELLS, Issue, check_grid, entered_rooms
from mcbuild.verify import VerifyResult, fragile, plan_cells, verify
from mcbuild.states import resolve_states
from mcbuild.compare import BANDS, comparison_sheet, fit_camera, report_lines, score_camera
from mcbuild.palette import (
    build_library, expand_allowed, make_swatch, match_picture, palette_sheet, repaint, summary_lines,
)
from mcbuild.blockdiff import (
    EYE_HEIGHT, fitted_ids, game_distance, judge_blocks, judge_shot, marked, player_ids, refine_shot,
    posed_ids, regions_of, shot_ids,
)
from mcbuild.resect import Pose, PoseFit, flatness, load_points, project, solve_pose
from mcbuild.colors import block_colour
from mcbuild.video import (
    STEP_PER_SHEET, STEP_TILE_WIDTH, VideoError, clock, contact_sheet, frame_name, parse_time, pick_views, probe,
    sample_parts, save_frame, step_sheet,
)
from mcbuild.captions import DEFAULT_BOX, PER_SHEET, caption_sheets, captions_markdown, keep_changes, sample_strips
from mcbuild.silhouette import band_levels, cut_out_warnings, normalise, parse_colour, reference_mask, solid_cells
from mcbuild.textures import TextureError, TextureSet, extract_textures, find_client_jar
from mcbuild.assets import AssetError, BlockModels, extract_mod_assets, extract_models
from mcbuild.blender import BlenderError, convert, find_blender
from mcbuild.blocks import BlockError, normalize_block
from mcbuild.meshes import DEFAULT_COLOUR, blueprint_mesh, read_obj, write_obj
from mcbuild.voxelize import SHAPE_MODES, UP_TURNS, Result, Settings, voxelize
from mcbuild.protect import ProtectedAreaError, refuse_protected

Pos = tuple[int, int, int]

DEFAULT_DIMENSION = "minecraft:overworld"
DEFAULT_OFFSET = (2, 0, 2)
PREVIEW_DIR = Path("previews")
PROGRESS_EVERY = 50
MAX_FAILURES_SHOWN = 10
AFTER_PLACE_SAMPLE = 800  # blocks read back after each placement
DEFAULT_SAMPLES = 48      # frames: samples taken evenly over the video
DEFAULT_PICKS = 8         # frames: views saved at full size
LINE_UP_SHARE = 0.3       # diff: when more blocks than this share disagree, the views do not line up
MARK_MISS = 12.0          # diff --points: a mark further than this (full-size px) from the fit is suspect
FLAT_MARKS = 2.0          # diff --points: marks closer than this (blocks) to one plane leave the camera loose
FLYING_FOV = 1.1          # the game widens the view this much while flying
EXIF_ORIENTATION = 0x0112
OUTLINE_COLOUR = (0, 255, 255)
HANDLED_ERRORS = (BlueprintError, BuildLogError, CommandError, ConfigError, PlacementError,
                  RconError, TextureError, AssetError, VideoError, BlenderError, ValueError, OSError,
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


def _diff_library(names: set[str], models: BlockModels, textures: TextureSet) -> list:
    """Swatches for the blocks to tell apart: the game's textures when cached, else flat colours."""
    if textures.available and models.available:
        return build_library(models, textures, (), names)
    library = []
    for block in sorted(names):
        image = Image.new("RGB", (16, 16), block_colour(block)[:3])
        library += [make_swatch(block, face, block, image) for face in ("top", "side")]
    return library


def _diff_names(args: argparse.Namespace, cells: dict, models: BlockModels) -> set[str]:
    """The blueprint's own blocks (as full blocks) plus any materials list given."""
    known = set(models.block_names()) | set(models.modded_block_names()) if models.available else set()
    if not known:  # no game data: take block names at face value
        known = {block.split("[", 1)[0].removeprefix("minecraft:") for block in cells.values()}
        known |= {name.strip() for name in (args.only or "").split(",") if name.strip()}
    names, _ = expand_allowed(set(cells.values()), known)
    if args.only or args.only_file:
        names |= _materials(args, models) if models.available else expand_allowed(
            (args.only or "").split(","), known)[0]
    return names


def cmd_diff(args: argparse.Namespace) -> int:
    """Check a blueprint against a picture block by block, and against a same-angle game screenshot."""
    blueprint = load_blueprint(args.blueprint)
    grid = {pos: block for pos, block in blueprint.grid.items()
            if (args.cut is None or pos[1] <= args.cut) and (args.above is None or pos[1] >= args.above)}
    cells = solid_cells(resolve_states(grid))
    if not cells:
        raise ValueError("--cut/--above leave no blocks to compare")
    picture = _open_picture(args.image)
    colours = [parse_colour(text) for text in args.background or []]
    cut_out = reference_mask(picture, colours, [tuple(area) for area in args.ignore or []])
    for warning in cut_out_warnings(cut_out):
        emit(f"warning: {warning}. --background and --ignore help.")
    cut_out = cut_out.convert("L").resize(picture.size, Image.NEAREST).point(lambda v: 255 if v >= 128 else 0)
    marked_points = _load_marks(args) if args.points is not None else None
    textures, models = TextureSet(), BlockModels()
    library = _diff_library(_diff_names(args, cells, models), models, textures)
    frame = _flatten(picture)
    fit = None
    if marked_points is not None:
        fit, marks = _solve_marks(args, marked_points, picture.size)
        ids, positions = posed_ids(cells, fit.pose, frame.size)
    else:
        camera = _diff_camera(args, cells, cut_out)
        distance = camera.distance or game_distance(cells)
        emit(f"camera: {_camera_text(camera)}")
        emit(f"  same view in game (ask first): mcbuild camera --player <name> --yaw {camera.yaw:g} "
             f"--pitch {camera.pitch:g} --distance {distance:.1f}")
        emit("lining the blocks up with the picture...")
        ids, positions = fitted_ids(cells, camera, cut_out, frame, library)
    regions = regions_of(cells, ids, positions, frame, cut_out)
    findings = judge_blocks(regions, library)
    judged = len({region.pos for region in regions.values()})
    if judged and len(findings) > LINE_UP_SHARE * judged:
        emit()
        emit(f"warning: {len(findings)} of {judged} blocks disagree, so the views probably do not line up. "
             "Check the marked picture; give --yaw/--pitch from 'compare' or mark points (--points), use "
             "--cut/--above to match a construction stage, and --background/--ignore so the cut-out holds "
             "only the build.")
    panels = [marked(frame, findings)]
    if fit is not None:
        _draw_marks(panels[0], marks, fit.pose)
        panels.insert(0, _outline_over(frame, ids))
    _report_findings("blocks the picture shows differently", findings)
    if args.shot is not None:
        shot = _flatten(_open_picture(args.shot))
        if args.shot_pose is not None or fit is not None:
            if args.shot_pose is not None:
                if args.fov is None:
                    raise ValueError("--shot-pose needs --fov: the game's FOV setting (70 is Normal, 110 Quake "
                                     "Pro), times 1.1 if the player was flying (spectator always is) with FOV "
                                     "effects on")
                eye, yaw, pitch = _shot_eye(args)
            else:  # the player was sent to the marked spot
                eye, yaw, pitch = fit.pose.eye, fit.pose.yaw, fit.pose.pitch
            fov = args.fov or fit.pose.fov(frame.size)
            emit(f"screenshot: from the player's eye, field of view {fov:.1f}")
            shot_map, shot_positions = player_ids(cells, eye, yaw, pitch, fov, shot.size)
            shot_map = refine_shot(cells, shot_map, shot_positions, shot, library)
        else:
            shot_map, shot_positions = shot_ids(cells, camera, distance, shot.size, args.fov or 70.0)
        everything = Image.new("L", shot.size, 255)
        differences = judge_shot(regions, regions_of(cells, shot_map, shot_positions, shot, everything))
        _report_findings("blocks where the game looks different from the picture", differences)
        panels += [marked(frame, differences), marked(shot, _moved(differences, shot_map, shot_positions))]
    out = args.out or PREVIEW_DIR / f"{Path(args.blueprint).stem}-diff.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    _side_by_side(panels).save(out)
    emit(f"marked pictures written to {out} (red: another block, blue: not in the picture, orange: differs)")
    return 0


def _diff_camera(args: argparse.Namespace, cells: dict, cut_out: Image.Image) -> Camera:
    """The render camera for diff: exactly as given with --no-fit, else fitted to the outline."""
    if args.no_fit:
        if args.yaw is None or args.pitch is None:
            raise ValueError("--no-fit needs --yaw and --pitch")
        return Camera(args.yaw, args.pitch, distance=args.distance)
    emit("fitting the camera to the picture's outline...")
    return fit_camera(cells, normalise(cut_out), args.yaw, args.pitch, perspective=not args.flat,
                      distance=args.distance, progress=_progress_every(25)).camera


def _picture_size(path: Path) -> tuple[int, int]:
    """The picture's full size, upright, before _open_picture reduces it."""
    with Image.open(path) as source:
        orientation = source.getexif().get(EXIF_ORIENTATION, 1)
        return source.size[::-1] if orientation in (5, 6, 7, 8) else source.size


def _load_marks(args: argparse.Namespace) -> list:
    """The marked points, checked against the full-size picture before anything slow runs."""
    marks = load_points(args.points)
    width, height = _picture_size(args.image)
    for number, (_, (u, v)) in enumerate(marks, 1):
        if not (0 <= u <= width and 0 <= v <= height):
            raise ValueError(f"point {number}: pixel {u:g} {v:g} is outside the {width}x{height} picture "
                             "(pixels are in the full-size picture, from its top-left corner)")
    return marks


def _solve_marks(args: argparse.Namespace, marked_points: list, size: tuple[int, int]) -> tuple[PoseFit, list]:
    """Work out the picture's camera from the marked points, and report how well each fits."""
    scale = size[0] / _picture_size(args.image)[0]
    marks = [(at, (u * scale, v * scale)) for at, (u, v) in marked_points]
    fit = solve_pose(marks, size)
    pose = fit.pose
    emit(f"camera from {len(marks)} marked points: eye {pose.eye[0]:.1f} {pose.eye[1]:.1f} {pose.eye[2]:.1f} "
         f"(blueprint), yaw {pose.yaw:.1f}, pitch {pose.pitch:.1f}, roll {pose.roll:.1f}, "
         f"vertical field of view {pose.fov(size):.1f}")
    emit(f"  marks miss by {fit.error / scale:.1f} px on average (full-size pixels)")
    depth = flatness([at for at, _ in marks])
    if depth < FLAT_MARKS:
        emit(f"  warning: the marks lie nearly in one plane ({depth:.1f} blocks out of it), so other cameras fit "
             "them about as well; add marks on another face or at another depth, and check the outline panel")
    worst = max(range(len(marks)), key=lambda i: fit.misses[i])
    if fit.misses[worst] / scale > MARK_MISS:
        emit(f"  warning: point {worst + 1} ({' '.join(f'{c:g}' for c in marks[worst][0])}) misses by "
             f"{fit.misses[worst] / scale:.0f} px: check its block position and pixel")
    _report_marked_spot(args, pose, size)
    return fit, marks


def _report_marked_spot(args: argparse.Namespace, pose: Pose, size: tuple[int, int]) -> None:
    """The same spot in game: where the player's feet go, and what FOV setting matches."""
    try:
        record = read_log(args.log or latest_log())
    except (BuildLogError, OSError, ValueError):
        emit("  (no build log: place the build to get the same spot in game)")
        return
    origin = record.origin  # where the blueprint's (0, 0, 0) corner was placed
    feet = (pose.eye[0] + origin[0], pose.eye[1] - EYE_HEIGHT + origin[1], pose.eye[2] + origin[2])
    emit(f"  same spot in game (ask first): mcbuild camera --player <name> --at {feet[0]:.2f} {feet[1]:.2f} "
         f"{feet[2]:.2f} {pose.yaw:.1f} {pose.pitch:.1f}")
    fov = pose.fov(size)
    flying = fov / FLYING_FOV
    note = "" if 30 <= flying <= 110 else " (outside the game's 30-110 range: use the nearest and expect a size change)"
    emit(f"  FOV setting for that shot: {flying:.0f} in spectator or flying (x1.1), {fov:.0f} standing{note}"
         + (f"; the picture is tilted {pose.roll:.1f} degrees, which the game cannot do" if abs(pose.roll) > 1 else ""))


def _outline_over(frame: Image.Image, ids: Image.Image) -> Image.Image:
    """The blueprint's outline from the solved camera, drawn over the picture: the quickest check
    that the camera is right (a wrong one can still put every mark on its pixel)."""
    inside = ids.convert("L").point(lambda v: 255 if v else 0)
    edge = inside.filter(ImageFilter.FIND_EDGES).filter(ImageFilter.MaxFilter(3))
    panel = frame.copy()
    panel.paste(OUTLINE_COLOUR, mask=edge)
    return panel


def _draw_marks(image: Image.Image, marks: list, pose: Pose) -> None:
    """Green rings where the points were marked, red dots where the solved camera puts them."""
    draw = ImageDraw.Draw(image)
    radius = max(3, image.width // 250)
    for number, (at, (u, v)) in enumerate(marks, 1):
        draw.ellipse((u - radius * 2, v - radius * 2, u + radius * 2, v + radius * 2), outline=(0, 200, 0), width=2)
        try:
            x, y = project(pose, at, image.size)
        except ValueError:
            continue
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(230, 0, 0))
        draw.text((u + radius * 2 + 2, v - radius * 2), str(number), fill=(0, 160, 0))


def _shot_eye(args: argparse.Namespace) -> tuple[tuple[float, float, float], float, float]:
    """The player's eye for --shot-pose, in blueprint coordinates (the blueprint's whole grid, air
    included, starts at (0, 0, 0), and that corner is placed at the build log's origin; --cut and
    --above do not move it)."""
    x, y, z, yaw, pitch = args.shot_pose
    origin = read_log(args.log or latest_log()).origin
    eye = (x - origin[0], y + EYE_HEIGHT - origin[1], z - origin[2])
    return eye, yaw, pitch


def _moved(findings: list, shot_map: Image.Image, positions: list) -> list:
    """The same findings, boxed where the blocks sit in the screenshot."""
    wanted = {pos: index for index, pos in enumerate(positions)}
    targets = {wanted[finding.pos] for finding in findings if finding.pos in wanted}
    boxes: dict[int, list[int]] = {}
    width = shot_map.width
    flattened = getattr(shot_map, "get_flattened_data", None)
    for i, value in enumerate(flattened() if flattened else shot_map.getdata()):
        if value and (value - 1) // 2 in targets:
            x, y = i % width, i // width
            box = boxes.setdefault((value - 1) // 2, [x, y, x + 1, y + 1])
            box[0], box[1], box[2], box[3] = min(box[0], x), min(box[1], y), max(box[2], x + 1), max(box[3], y + 1)
    return [replace(finding, box=tuple(boxes[wanted[finding.pos]]))
            for finding in findings if wanted.get(finding.pos) in boxes]


def _side_by_side(panels: list) -> Image.Image:
    height = max(panel.height for panel in panels)
    sheet = Image.new("RGB", (sum(panel.width for panel in panels), height), (255, 255, 255))
    left = 0
    for panel in panels:
        sheet.paste(panel, (left, 0))
        left += panel.width
    return sheet


def _report_findings(title: str, findings: list) -> None:
    emit()
    if not findings:
        emit(f"{title}: none")
        return
    emit(f"{title} ({len(findings)}; numbers match the marked picture):")
    for number, finding in enumerate(findings[:40], 1):
        x, y, z = finding.pos
        has = finding.block.removeprefix("minecraft:")
        if finding.kind == "block":
            seen = finding.seen.removeprefix("minecraft:")
            emit(f"  {number:>2}. {x} {y} {z}  blueprint {has}, picture looks like {seen} "
                 f"(fit {finding.seen_fit:.0f} vs {finding.fit:.0f})")
        elif finding.kind == "extra":
            emit(f"  {number:>2}. {x} {y} {z}  blueprint {has}, the picture shows nothing there "
                 f"({finding.fit:.0%} background)")
        else:
            emit(f"  {number:>2}. {x} {y} {z}  {has}: the game and the picture differ (by {finding.fit:.0f})")
    if len(findings) > 40:
        emit(f"  ... and {len(findings) - 40} more")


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


def cmd_import(args: argparse.Namespace) -> int:
    """Turn a structure, Sponge or Litematica file into a blueprint: an exact copy of the build."""
    source = read_schematic(args.file)
    if not source.grid:
        raise ValueError(f"{args.file} has no blocks in it (only air)")
    lo = [min(pos[i] for pos in source.grid) for i in range(3)]
    size = [max(pos[i] for pos in source.grid) - lo[i] + 1 for i in range(3)]
    if max(size) > MAX_DIMENSION:
        raise ValueError(f"the build is {size[0]}x{size[1]}x{size[2]}; blueprints are limited to "
                         f"{MAX_DIMENSION} per side")
    by_block: dict[str, list[list[int]]] = {}
    for (x, y, z), block in sorted(source.grid.items(), key=lambda item: (item[0][1], item[0][2], item[0][0])):
        by_block.setdefault(block, []).append([x - lo[0], y - lo[1], z - lo[2]])
    name = args.name or args.file.stem
    out = _write_block_list(name, by_block, args.out, args.force)
    emit(f"{args.file}: {source.format}, {size[0]} wide (x) x {size[1]} tall (y) x {size[2]} deep (z), "
         f"{len(source.grid)} blocks of {len(by_block)} kinds")
    if source.block_entities:
        plural = "entity" if source.block_entities == 1 else "entities"
        emit(f"note: {source.block_entities} block {plural} (chest contents, sign text, banners) are not copied")
    emit(f"blueprint written to {out}")
    emit("next: check, render and place it as usual; it is an exact copy, so no compare is needed")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    """Write a blueprint as a Sponge schematic (.schem), with the states `place` would send."""
    blueprint = load_blueprint(args.blueprint)
    emit("structure check:")
    errors = _report_issues(check_grid(resolve_states(blueprint.grid)))
    if errors and not args.allow_issues:
        emit(f"not exporting: {errors} error(s) above (fix the blueprint, or pass --allow-issues)")
        return 1
    out = args.out or Path("exports") / f"{args.blueprint.stem}.schem"
    if out.exists() and not args.force:
        raise ValueError(f"{out} already exists; pass --force to replace it")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(sponge_bytes(resolve_states(blueprint.grid)))
    width, height, length = blueprint.size
    emit(f"schematic written to {out}: {width} wide (x) x {height} tall (y) x {length} deep (z)")
    emit("its corner is the blueprint's origin: Baritone '#build <name> X Y Z' at a place origin lands where place would")
    return 0


def _write_block_list(name: str, by_block: dict[str, list[list[int]]], out: Path | None, force: bool,
                      extra: dict | None = None) -> Path:
    """Write a blueprint of one 'blocks' part per block state; returns where it went."""
    out = out or Path("blueprints") / f"{name}.json"
    if out.exists() and not force:
        raise ValueError(f"{out} already exists; pass --force to replace it or --out for another file")
    out.parent.mkdir(parents=True, exist_ok=True)
    parts = [{"type": "blocks", "block": block, "at": at} for block, at in by_block.items()]
    out.write_text(json.dumps({"name": name, **(extra or {}), "parts": parts}, separators=(",", ":")),
                   encoding="utf-8")
    return out


UP_BY_FORMAT = {".stl": "+z", ".ply": "+z"}  # scans and 3D-print files are usually Z up; the rest Y up


def _model_mesh(args: argparse.Namespace):
    """The model as a mesh: OBJ files are read directly, anything else is converted by Blender."""
    model = Path(args.model)
    if not model.is_file():
        raise ValueError(f"no model file at {model}")
    if model.suffix.lower() == ".obj" and args.blender is None:
        mesh = read_obj(model)
        emit(f"{model}: {len(mesh.triangles)} triangles")
        return mesh
    blender = find_blender(args.blender)
    converted = convert(model, blender)
    info = converted.summary
    how = "reused the earlier conversion" if converted.cached else f"converted with Blender {info.get('blender', '')}"
    emit(f"{model}: {how}: {info.get('triangles', 0)} triangles in {info.get('objects', 0)} objects, "
         f"{info.get('textures', 0)} textures")
    return read_obj(converted.obj)


def _colour_source(mesh) -> str:
    if mesh.textured:
        return "textures"
    if mesh.colours:
        return "vertex colours"
    return "material colours" if any(m.colour != DEFAULT_COLOUR for m in mesh.materials) else "none"


def _report_voxels(result: Result, settings: Settings) -> None:
    placement = result.placement
    if placement.aligned:
        tipped = f"tipped {placement.tilt:.1f} degrees upright, " if placement.tilt >= 0.05 else ""
        emit(f"standing: {settings.up} up; {tipped}turned {placement.squared:.1f} degrees to square it with the "
             f"grid; {placement.flat_share:.0%} of the surface faces along the grid")
    else:
        why = "--no-align" if not settings.align else f"only {placement.flat_share:.0%} of its surface is flat"
        emit(f"standing: {settings.up} up; not squared to the grid ({why}), so it is treated as a curved "
             "model and sized from its bounding box")
    kind, value = settings.size
    asked = f"--{kind} {value:g}" if kind != "block" else f"--block-size {value:g}"
    line = f"block size: {placement.block_size:.5g} model units ({asked}"
    tuned = abs(placement.block_size / placement.asked_block_size - 1) > 1e-4
    if tuned:
        line += f" gives {placement.asked_block_size:.5g}; fine-tuned so the flat faces sit on block edges"
    line += ")"
    if placement.grid_fit is not None:
        line += f"; {placement.grid_fit:.0%} of the flat faces sit on block edges"
    emit(line)
    size = placement.size
    emit(f"grid: {size[0]} wide (x) x {size[1]} tall (y) x {size[2]} deep (z)")
    if placement.grid_fit is not None and placement.grid_fit < 0.5:
        emit("warning: most flat faces miss the block edges at this size; check the size (count blocks in a "
             "picture again) or use --keep-size")
    counts = result.shape_counts
    emit(f"blocks: {len(result.grid)} ({counts.get('full', 0)} full, {counts.get('slab', 0)} slabs, "
         f"{counts.get('stairs', 0)} stairs)")
    if result.inside_removed:
        emit(f"hollowed: {result.inside_removed} blocks buried inside were left out "
             f"({settings.shell}-block shell and the bottom layer kept; --solid keeps them all)")
    if result.islands_dropped[0]:
        emit(f"dropped {result.islands_dropped[0]} floating pieces ({result.islands_dropped[1]} blocks) smaller "
             f"than --min-island {settings.min_island}")
    emit("palette: " + ", ".join(f"{block} {count}" for block, count in result.palette[:12]))
    if result.coloured:
        gains = result.gains
        emit(f"colour cast taken out: red x{gains[0]:.2f}, green x{gains[1]:.2f}, blue x{gains[2]:.2f}")
    for note in result.notes:
        emit(f"note: {note}")


def _one_block(text: str, known: set[str] | None) -> str:
    try:
        block = normalize_block(text)
    except BlockError as error:
        raise ValueError(f"--block: {error}") from error
    block_id = block.split("[", 1)[0]
    if known is not None and block_id.removeprefix("minecraft:") not in known and block_id not in known:
        raise ValueError(f"--block {text} is not a block in the copied game data")
    return block


def cmd_voxelize(args: argparse.Namespace) -> int:
    """Turn a 3D model into a blueprint: square it to the block grid, fill it, shape it, colour it."""
    sizes = [(kind, getattr(args, kind)) for kind in ("height", "width", "depth") if getattr(args, kind) is not None]
    if args.block_size is not None:
        sizes.append(("block", args.block_size))
    if len(sizes) != 1:
        raise ValueError("give exactly one size: --height, --width or --depth in blocks (count them along one "
                         "side of the build in a picture), or --block-size in model units")
    model = Path(args.model)
    up = args.up or UP_BY_FORMAT.get(model.suffix.lower(), "+y")
    mesh = _model_mesh(args)
    emit(f"colours: {_colour_source(mesh)}")
    textures, models = TextureSet(), BlockModels()
    known = (set(models.block_names()) | set(models.modded_block_names())) if models.available else None
    block = _one_block(args.block, known) if args.block else None
    library = None
    if block is None and textures.available and models.available:
        mods = [name.strip() for name in (args.mods or "").split(",") if name.strip()]
        only = _materials(args, models) if args.only or args.only_file else None
        library = build_library(models, textures, mods, only)
    settings = Settings(size=sizes[0], up=up, align=not args.no_align, keep_size=args.keep_size,
                        turn=args.turn, shapes=args.shapes, solid=args.solid, shell=args.shell,
                        min_island=args.min_island, max_blocks=args.max_blocks, block=block,
                        colour_cast=args.colour_cast)
    result = voxelize(mesh, settings, library, known)
    _report_voxels(result, settings)
    by_block: dict[str, list[list[int]]] = {}
    for pos, state in sorted(result.grid.items(), key=lambda item: (item[0][1], item[0][2], item[0][0])):
        by_block.setdefault(state.removeprefix("minecraft:"), []).append(list(pos))
    name = args.name or model.stem
    placement = result.placement
    source = {"voxelized": {"model": str(model), "up": up, "block_size": placement.block_size,
                            "rotation": [[round(v, 6) for v in row] for row in placement.rotation],
                            "origin": [round(v, 6) for v in placement.origin]}}
    out = _write_block_list(name, by_block, args.out, args.force, source)
    emit(f"blueprint written to {out}")
    emit(f"next: mcbuild check {out}; render it beside the pictures (mcbuild render {out} --compare <picture>); "
         "add what a model cannot show (doors, floors, furniture, fences, lanterns)")
    return 0


def cmd_mesh(args: argparse.Namespace) -> int:
    """Write a blueprint as a textured OBJ mesh, to open in Blender beside the model it copies."""
    blueprint = load_blueprint(args.blueprint)
    textures, models = TextureSet(), BlockModels()
    mesh = blueprint_mesh(blueprint.grid, textures, models if models.available else None, shade=args.shade)
    out = args.out or PREVIEW_DIR / f"{blueprint.name}.obj"
    files = write_obj(mesh, out)
    emit(f"mesh written to {out} ({len(mesh.triangles)} triangles; {', '.join(f.name for f in files[1:])} beside "
         "it): one block is one unit, +y up, +x east, +z south")
    if not models.available:
        emit("note: the game's block models are not cached, so blocks are approximate boxes; run 'mcbuild textures'")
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
    """Folders holding <version>/<version>.jar client jars: the official launcher (Windows %APPDATA%,
    Linux ~/.minecraft, macOS Application Support) and the CurseForge app."""
    appdata, home = os.environ.get("APPDATA"), Path.home()
    roots = [Path(appdata) / ".minecraft" / "versions"] if appdata else []
    roots += [home / ".minecraft" / "versions",
              home / "Library" / "Application Support" / "minecraft" / "versions",
              home / "curseforge" / "minecraft" / "Install" / "versions"]
    return roots


def _instance_roots() -> list[tuple[Path, tuple[str, ...]]]:
    """Launcher instance folders, each with the subpaths an instance keeps its mods in:
    CurseForge (Windows) and Prism Launcher (Windows, Linux native and Flatpak, macOS)."""
    home, appdata = Path.home(), os.environ.get("APPDATA")
    prism = [home / ".local" / "share" / "PrismLauncher",
             home / ".var" / "app" / "org.prismlauncher.PrismLauncher" / "data" / "PrismLauncher",
             home / "Library" / "Application Support" / "PrismLauncher"]
    if appdata:
        prism.append(Path(appdata) / "PrismLauncher")
    return ([(home / "curseforge" / "minecraft" / "Instances", ("mods",))]
            + [(root / "instances", ("minecraft/mods", ".minecraft/mods")) for root in prism])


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


def _mod_folder(name: str, roots: list[tuple[Path, tuple[str, ...]]] | None = None) -> Path:
    """The mods folder of the one launcher instance (CurseForge or Prism) whose name contains ``name``."""
    instances = [(path, subs) for root, subs in (roots if roots is not None else _instance_roots())
                 if root.is_dir() for path in root.glob("*") if path.is_dir()]
    matches = [(path, subs) for path, subs in instances if name.lower() in path.name.lower()]
    if len(matches) != 1:
        found = ", ".join(sorted(path.name for path, _ in instances)) or "none"
        raise ValueError(f"'{name}' matches {len(matches)} launcher instances (instances: {found}); "
                         "give more of the name or use --mods <folder>")
    path, subs = matches[0]
    for sub in subs:
        if (path / sub).is_dir():
            return path / sub
    raise ValueError(f"{path.name} has no mods folder")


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
    elif args.at is not None:
        x, y, z, yaw, pitch = args.at
        if not -90 <= pitch <= 90:
            raise ValueError("--at: pitch must be between -90 and 90")
        label, shot = "marked spot", Shot(round(x, 2), round(y, 2), round(z, 2), round(yaw, 1), round(pitch, 1))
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


def _logged_blueprint_path(record: BuildRecord) -> Path:
    """Where the blueprint a build was placed from is now. The log keeps the absolute path from the
    machine that placed it (a Windows path, say); when the project has moved to another folder or
    operating system, the file of the same name in ./blueprints is used instead."""
    if not record.blueprint:
        return Path("blueprints") / f"{record.name}.json"
    logged = Path(record.blueprint)
    if logged.is_file():
        return logged
    name = PureWindowsPath(record.blueprint).name if "\\" in record.blueprint else logged.name
    moved = Path("blueprints") / name
    return moved if moved.is_file() else logged


def _blueprint_for(record: BuildRecord) -> tuple[Path, Blueprint]:
    """The blueprint a build was placed from, warning if it has changed since."""
    path = _logged_blueprint_path(record)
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
    refuse_protected(origin, top, dimension)
    commands = in_dimension(_build_commands(blueprint, origin, args.clear_first), dimension)
    loaded_here = args.forceload and _forceload(rcon, "add", origin, top, dimension)
    verified = True
    try:
        if not args.allow_occupied and not _site_is_free(rcon, blueprint, origin, dimension, args.clear_first):
            return 1
        emit(f"placing at {origin[0]} {origin[1]} {origin[2]} in {dimension} ({len(commands)} commands)")
        # Logged before anything is sent, so a build interrupted halfway can still be undone.
        log = write_log(new_record(blueprint.name, dimension, origin, blueprint.size, len(commands),
                                   blueprint=Path(args.blueprint).resolve()))
        emit(f"build log: {log}")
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


FREE_TAG = "#minecraft:replaceable"  # air, water, grass, ferns, snow layers, vines: what building over is fine


def _site_is_free(rcon: RconClient, blueprint: Blueprint, origin: Pos, dimension: str, whole_box: bool) -> bool:
    """Whether every cell the build would set (its whole box with --clear-first) holds only air, water
    or plants in the world. Anything else would be overwritten and cannot be brought back."""
    if whole_box:
        sx, sy, sz = blueprint.size
        cells = [(x, y, z) for y in range(sy) for x in range(sx) for z in range(sz)]
    else:
        cells = sorted(blueprint.grid)
    dim = in_dimension([""], dimension)[0].removesuffix(" run ")
    spots = [(origin[0] + x, origin[1] + y, origin[2] + z) for x, y, z in cells]
    emit(f"checking the site is empty: {len(spots)} cells")
    replies = ask_tests(rcon, [f"{dim} if block {x} {y} {z} {FREE_TAG}" for x, y, z in spots])
    taken = [spot for spot, reply in zip(spots, replies) if reply.startswith("Test failed")]
    unknown = [spot for spot, reply in zip(spots, replies)
               if not reply.startswith(("Test passed", "Test failed"))]
    if not taken and not unknown:
        emit("  the site is clear (only air, water or plants)")
        return True
    if taken:
        levels = sorted({y for _, y, _ in taken})
        sample = ", ".join(f"{x} {y} {z}" for x, y, z in taken[:MAX_FAILURES_SHOWN])
        emit(f"not placing: {len(taken)} of the build's cells already hold blocks (heights {levels[0]}..{levels[-1]}; "
             f"e.g. {sample}). Placing would destroy them for good. Choose an empty origin, or pass "
             "--allow-occupied only if the user says those blocks may go")
    if unknown:
        emit(f"not placing: {len(unknown)} cells could not be checked (chunks not loaded?); "
             "pass --forceload, or stand closer")
    return False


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
        refuse_protected(origin, _top(origin, blueprint.size), dimension)
        for command in in_dimension(_build_commands(blueprint, origin, args.clear_first), dimension):
            emit(command)
        return 0
    with _connect() as rcon:
        return _place(args, blueprint, rcon)


REMOVED_REPLY = "Changed the block"


def removal_commands(grid: dict, origin: Pos, dimension: str) -> list[str]:
    """Commands that set each placed block back to air only where the world still holds that block
    (by id, any state), fragile blocks first so nothing hanging off them drops, then top down."""
    dim = in_dimension([""], dimension)[0].removesuffix(" run ")
    cells = [(pos, block) for pos, block in resolve_states(grid).items() if not is_air(block)]
    cells.sort(key=lambda item: (not fragile(item[1]), -item[0][1], item[0][0], item[0][2]))
    commands = []
    for (x, y, z), block in cells:
        wx, wy, wz = origin[0] + x, origin[1] + y, origin[2] + z
        block_id = block.split("[", 1)[0]
        commands.append(f"{dim} if block {wx} {wy} {wz} {block_id} run setblock {wx} {wy} {wz} minecraft:air")
        written = normalize_block(grid[(x, y, z)]).split("[", 1)[0]
        if written != block_id:  # the game may not have changed it yet (buried grass still grass)
            commands.append(f"{dim} if block {wx} {wy} {wz} {written} run setblock {wx} {wy} {wz} minecraft:air")
    return commands


def _has_line(reply: str, starts: tuple[str, ...]) -> bool:
    return any(line.strip().startswith(starts) for line in reply.splitlines())


def _undo_placed(path: Path, record: BuildRecord) -> int:
    """Remove only the blocks the build placed, leaving everything else in its box as it is."""
    _, blueprint = _blueprint_for(record)
    commands = removal_commands(dict(blueprint.grid), record.origin, record.dimension)
    emit(f"removing the {len(commands)} blocks '{record.name}' placed at {record.origin} in {record.dimension}, "
         "where the world still holds them; nothing else in its box is touched")
    answers = (REMOVED_REPLY, "Test failed")
    with _connect() as rcon:
        replies = ask_all(rcon, commands)
        for _ in range(5):  # a reply lost to another RCON client: asking again is safe, each command tests first
            lost = [i for i, reply in enumerate(replies) if reply.strip() and not _has_line(reply, answers)]
            if not lost:
                break
            for i, reply in zip(lost, ask_all(rcon, [commands[i] for i in lost])):
                if not reply.strip() or _has_line(reply, answers):  # an empty reply: the test failed
                    replies[i] = reply
    # another RCON client's output can arrive in front of a reply, so every line is looked at
    removed = sum(1 for reply in replies if _has_line(reply, (REMOVED_REPLY,)))
    errors = [(command, reply) for command, reply in zip(commands, replies)
              if reply.strip() and not _has_line(reply, (REMOVED_REPLY, "Test failed"))]
    emit(f"removed {removed}; left {len(commands) - removed - len(errors)} cells that no longer hold the placed "
         f"block; {len(errors)} errors")
    for command, reply in errors[:MAX_FAILURES_SHOWN]:
        emit(f"  {command}: {reply.strip()}")
    if errors:
        return 1
    mark_undone(path)
    return 0


def cmd_undo(args: argparse.Namespace) -> int:
    path = args.log or latest_log()
    record = read_log(path)
    if args.placed_only:
        return _undo_placed(path, record)
    try:
        refuse_protected(record.min, record.max, record.dimension, action="undo")
    except ProtectedAreaError as error:
        raise ProtectedAreaError(f"{error}. Filling the box with air would clear it; "
                                 "'mcbuild undo --placed-only' removes only the build's own blocks") from error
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
    place.add_argument("--allow-occupied", action="store_true",
                       help="place even where the site already holds blocks (they are destroyed for good)")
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
    camera.add_argument("--at", type=float, nargs=5, metavar=("X", "Y", "Z", "YAW", "PITCH"),
                        help="an exact spot (feet) and rotation, as 'diff --points' prints it")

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

    diff = sub.add_parser("diff", help="check a blueprint against a picture block by block (and against a "
                                       "same-angle in-game screenshot with --shot)")
    diff.add_argument("blueprint", type=Path)
    diff.add_argument("image", type=Path, help="the reference picture or video frame")
    diff.add_argument("--yaw", type=float, help="starting guess (or, with --no-fit, the exact angle)")
    diff.add_argument("--pitch", type=float, help="starting guess (negative: from below)")
    diff.add_argument("--distance", type=float, help="perspective distance in blocks")
    diff.add_argument("--flat", action="store_true", help="no perspective")
    diff.add_argument("--no-fit", action="store_true", help="use --yaw/--pitch/--distance exactly")
    diff.add_argument("--background", action="append", metavar="#RRGGBB", help="the picture's backdrop colour")
    diff.add_argument("--ignore", action="append", nargs=4, type=float, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
                      help="part of the picture to leave out (fractions)")
    diff.add_argument("--only", metavar="BLOCKS", help="other blocks the build may use (a materials list)")
    diff.add_argument("--only-file", type=Path, metavar="FILE", help="the same, from a text file")
    diff.add_argument("--shot", type=Path, help="an in-game screenshot taken from the 'same view in game' spot "
                                                "(F1 to hide the HUD, default field of view 70)")
    diff.add_argument("--cut", type=int, metavar="Y", help="compare only blocks at or below this height "
                                                            "(a construction stage)")
    diff.add_argument("--above", type=int, metavar="Y", help="compare only blocks at or above this height")
    diff.add_argument("--shot-pose", type=float, nargs=5, metavar=("X", "Y", "Z", "YAW", "PITCH"),
                      help="where the player stood for --shot (feet) and their rotation, as 'data get entity "
                           "<name> Pos' and 'Rotation' report them; use when they were not on the camera spot")
    diff.add_argument("--log", type=Path, help="build log for --shot-pose (default: the latest build)")
    diff.add_argument("--fov", type=float, help="the game's field of view for --shot (default 70): the FOV "
                                                "setting, x1.1 if the player was flying; needed with --shot-pose")
    diff.add_argument("--points", type=Path, metavar="FILE",
                      help="marked points that fix the picture's camera: {\"points\": [{\"at\": [x, y, z], "
                           "\"pixel\": [u, v]}, ...]}, at least 5 blueprint points (block x,y,z fills x..x+1) "
                           "and where they are in the full-size picture; replaces the outline fit")
    diff.add_argument("--out", type=Path)
    diff.set_defaults(handler=cmd_diff)

    importer = sub.add_parser("import", help="turn a structure (.nbt), Sponge (.schem) or Litematica (.litematic) "
                                             "file into a blueprint: an exact copy of the build")
    importer.add_argument("file", type=Path, help="the build file, saved on this computer")
    importer.add_argument("--name", help="blueprint name (default: the file's name)")
    importer.add_argument("--out", type=Path, help="where to write it (default: blueprints/<name>.json)")
    importer.add_argument("--force", action="store_true", help="replace an existing blueprint file")
    importer.set_defaults(handler=cmd_import)

    exporter = sub.add_parser("export", help="write a blueprint as a Sponge schematic (.schem) for Baritone or WorldEdit")
    exporter.add_argument("blueprint", type=Path)
    exporter.add_argument("--out", type=Path, help="where to write it (default: exports/<blueprint>.schem)")
    exporter.add_argument("--force", action="store_true", help="replace an existing file")
    exporter.add_argument("--allow-issues", action="store_true", help="export even when check finds errors")
    exporter.set_defaults(handler=cmd_export)

    _add_model_parsers(sub)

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
                          help="also copy block art from this launcher instance's mods (CurseForge or Prism; part of its name)")
    textures.add_argument("--skip-vanilla", action="store_true", help="only copy the mods' block art")
    textures.set_defaults(handler=cmd_textures)

    zoom = sub.add_parser("zoom", help="split a reference image into enlarged tiles")
    zoom.add_argument("image", type=Path)
    zoom.add_argument("--rows", type=int, default=2)
    zoom.add_argument("--cols", type=int, default=2)
    zoom.add_argument("--factor", type=float, default=2.0)
    zoom.add_argument("--out", type=Path)
    zoom.set_defaults(handler=cmd_zoom)


def _add_model_parsers(sub: argparse._SubParsersAction) -> None:
    voxel = sub.add_parser("voxelize", help="turn a 3D model (glTF, OBJ, FBX, PLY, STL, .blend...) into a blueprint: "
                                            "squared to the grid, with slabs, stairs and matched blocks")
    voxel.add_argument("model", type=Path, help="the model file, saved on this computer (anything but OBJ is "
                                                "opened with Blender)")
    size = voxel.add_argument_group("size (give exactly one)")
    size.add_argument("--height", type=float, help="the build's height in blocks")
    size.add_argument("--width", type=float, help="its width along x (east-west) in blocks, once squared")
    size.add_argument("--depth", type=float, help="its depth along z (north-south) in blocks, once squared")
    size.add_argument("--block-size", type=float, help="model units per block")
    voxel.add_argument("--keep-size", action="store_true",
                       help="use the size exactly as given instead of fine-tuning it to the model's block edges")
    voxel.add_argument("--up", choices=tuple(UP_TURNS),
                       help="which of the model file's axes points up (default +y; +z for STL and PLY)")
    voxel.add_argument("--no-align", action="store_true",
                       help="keep the model's own turn and size (curved models are left as they are anyway)")
    voxel.add_argument("--turn", type=float, default=0.0,
                       help="turn the build this many degrees clockwise seen from above (90 turns east to south)")
    voxel.add_argument("--shapes", choices=SHAPE_MODES, default="stairs",
                       help="stairs: full blocks, slabs and stairs (default); slabs: no stairs; full: blocks only")
    voxel.add_argument("--solid", action="store_true", help="keep the inside filled instead of a hollow shell")
    voxel.add_argument("--shell", type=int, default=1, help="shell thickness in blocks (default 1)")
    voxel.add_argument("--min-island", type=int, default=8,
                       help="drop floating pieces with fewer blocks than this (default 8)")
    voxel.add_argument("--max-blocks", type=int, default=10,
                       help="the most different blocks the build may use (default 10)")
    voxel.add_argument("--colour-cast", action="store_true",
                       help="estimate and take out a colour cast (tinted light in a scan); it assumes grey stone")
    voxel.add_argument("--block", help="build everything from this one block (no colour matching)")
    voxel.add_argument("--only", help="match only these blocks (comma-separated; slabs and stairs count as the "
                                      "block they are cut from)")
    voxel.add_argument("--only-file", type=Path, help="match only the blocks in this materials list")
    voxel.add_argument("--mods", help="also match these mods' full blocks (comma-separated mod ids, or 'all')")
    voxel.add_argument("--blender", type=Path, help="the Blender to use (default: the newest one installed)")
    voxel.add_argument("--name", help="blueprint name (default: the model file's name)")
    voxel.add_argument("--out", type=Path, help="where to write it (default: blueprints/<name>.json)")
    voxel.add_argument("--force", action="store_true", help="replace an existing blueprint file")
    voxel.set_defaults(handler=cmd_voxelize)

    mesh = sub.add_parser("mesh", help="write a blueprint as a textured OBJ mesh (to open in Blender)")
    mesh.add_argument("blueprint", type=Path)
    mesh.add_argument("--shade", action="store_true", help="bake the game's per-face brightness into the texture")
    mesh.add_argument("--out", type=Path, help="the .obj file (default previews/<name>.obj)")
    mesh.set_defaults(handler=cmd_mesh)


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
    undo.add_argument("--placed-only", action="store_true",
                      help="remove only the blocks the build placed (where the world still holds them) instead "
                           "of filling its whole box with air; use this when the build went into something")
    undo.set_defaults(handler=cmd_undo)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.handler(args)
    except HANDLED_ERRORS as error:
        sys.stderr.write(f"error: {error}\n")
        return 1
