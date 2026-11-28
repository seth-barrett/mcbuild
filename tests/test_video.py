import shutil
import subprocess

import pytest
from PIL import Image, ImageDraw, ImageFilter

import mcbuild.video as video
from mcbuild.cli import main
from mcbuild.video import (
    Frame, VideoError, VideoInfo, contact_sheet, difference, frame_name, pick_views, probe, sample_frames,
    sharpness, signature, split_shots,
)

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def scene(shift, colour=(120, 120, 120), size=(160, 90)):
    """A sharp test picture: a block pattern whose position stands in for the camera angle."""
    image = Image.new("RGB", size, (90, 150, 210))
    draw = ImageDraw.Draw(image)
    for x in range(0, 60, 10):
        for y in range(20, 80, 10):
            draw.rectangle([shift + x, y, shift + x + 8, y + 8], fill=colour)
    return image


def frame(time, image, shot=0):
    return Frame(time, image, sharpness(image), signature(image), shot)


def test_blur_lowers_sharpness_and_signatures_tell_views_apart():
    crisp = scene(20)
    assert sharpness(crisp.filter(ImageFilter.GaussianBlur(4))) < sharpness(crisp) * 0.6
    assert difference(signature(crisp), signature(crisp)) == 0
    assert difference(signature(crisp), signature(scene(90))) > difference(signature(crisp), signature(scene(24)))


def test_cuts_split_shots():
    frames = [frame(t, scene(20 + t)) for t in range(4)] + [frame(4, Image.new("RGB", (160, 90), (250, 20, 20)))]
    shots = [f.shot for f in split_shots(frames)]
    assert shots == [0, 0, 0, 0, 1]


def test_picks_are_sharp_and_different_and_in_time_order():
    sharp = [frame(t, scene(10 + 12 * t)) for t in range(8)]
    blurred = [frame(t + 0.5, scene(10 + 12 * t).filter(ImageFilter.GaussianBlur(5))) for t in range(8)]
    picked = pick_views(sharp + blurred, 3)
    assert all(f.time == int(f.time) for f in picked), "no blurred frame is picked"
    assert [f.time for f in picked] == sorted(f.time for f in picked)
    assert picked[-1].time - picked[0].time >= 5, "the picks spread across the different views"
    assert len(pick_views(sharp[:2], 5)) == 2
    with pytest.raises(VideoError, match="--pick"):
        pick_views(sharp, 0)


def test_contact_sheet_and_frame_names():
    frames = [frame(t * 1.5, scene(10 * t)) for t in range(8)]
    sheet = contact_sheet(frames, frames[:2])
    assert sheet.height == 2 * (120 + 22) and sheet.width > 6 * 200
    assert sheet.getpixel((1, 1))[0] > 200, "picked frames are outlined in red"
    assert frame_name("clip", 75.5) == "clip-01m15.500s.png"


def test_missing_tools_files_and_bad_ranges_are_explained(tmp_path, monkeypatch):
    with pytest.raises(VideoError, match="no video file"):
        video._video_path(tmp_path / "nothing.mp4")
    monkeypatch.setattr(video.shutil, "which", lambda name: None)
    with pytest.raises(VideoError, match="winget install"):
        probe(tmp_path / "nothing.mp4")
    monkeypatch.undo()
    info = VideoInfo(10.0, 160, 90)
    with pytest.raises(VideoError, match="time range"):
        sample_frames(tmp_path / "x.mp4", info, 4, start=12)
    with pytest.raises(VideoError, match="--count"):
        sample_frames(tmp_path / "x.mp4", info, 0)


@pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg and ffprobe")
def test_frames_command_on_a_real_video(tmp_path, capsys):
    clip = tmp_path / "clip.mp4"
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=d=2:s=160x120:r=10",
                    "-f", "lavfi", "-i", "color=c=red:d=1:s=160x120:r=10",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1[out]", "-map", "[out]",
                    "-pix_fmt", "yuv420p", str(clip)], check=True, timeout=120)
    info = probe(clip)
    assert info.width == 160 and info.height == 120 and 2.5 < info.duration < 3.5
    out = tmp_path / "frames"
    assert main(["frames", str(clip), "--count", "12", "--pick", "3", "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "in 2 shot(s)" in text and "saving 3 views" in text
    assert len(list(out.glob("clip-*m*.png"))) == 3 and (out / "clip-sheet.png").exists()
    late = main(["frames", str(clip), "--start", "2.2", "--count", "4", "--pick", "1", "--out", str(out / "late")])
    assert late == 0 and "in 1 shot(s)" in capsys.readouterr().out
    text_file = tmp_path / "notes.txt"
    text_file.write_text("not a video", encoding="utf-8")
    assert main(["frames", str(text_file)]) == 1
    assert "does not look like a video" in capsys.readouterr().err


def test_probe_details_rotation_pixel_shape_and_missing_lengths():
    from mcbuild.video import _display_size, _duration, _seconds, analysis_size
    assert _display_size({"width": 1920, "height": 1080, "side_data_list": [{"rotation": -90}]}) == (1080, 1920)
    assert _display_size({"width": 1920, "height": 1080, "tags": {"rotate": "270"}}) == (1080, 1920)
    assert _display_size({"width": 720, "height": 480, "sample_aspect_ratio": "32:27"}) == (853, 480)
    assert _display_size({"width": 640, "height": 360, "sample_aspect_ratio": "0:1"}) == (640, 360)
    assert _seconds("00:01:02.500000000") == 62.5 and _seconds("N/A") is None and _seconds(None) is None
    assert _duration({}, {"duration": "4.0"}) == 4.0
    assert _duration({"format": {}}, {"tags": {"DURATION": "00:00:03.000"}}) == 3.0
    with pytest.raises(VideoError, match="how long"):
        _duration({}, {})
    assert analysis_size(VideoInfo(10, 1920, 1080)) == (320, 180)
    assert analysis_size(VideoInfo(10, 8000, 100)) == (640, 8), "very wide videos stay small"
    assert analysis_size(VideoInfo(10, 1080, 1920)) == (102, 180)


def test_picks_make_up_the_number_and_refuse_nothing():
    sharp = [frame(t, scene(10 + 20 * t)) for t in range(2)]
    blurred = [frame(t + 0.5, scene(10 + 20 * t).filter(ImageFilter.GaussianBlur(6))) for t in range(4)]
    assert len(pick_views(sharp + blurred, 4)) == 4
    with pytest.raises(VideoError, match="no frames"):
        pick_views([], 2)
    same = [frame(t, Image.new("RGB", (160, 90), (40, 40, 40))) for t in range(3)]
    assert len(pick_views(same, 2)) == 2
    with pytest.raises(VideoError, match="no frames"):
        contact_sheet([], [])


@pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg and ffprobe")
def test_short_windows_odd_output_folders_and_stale_files(tmp_path, monkeypatch, capsys):
    from mcbuild.video import save_frame
    clip = tmp_path / "my clip é.mp4"
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=3:s=160x120:r=10",
                    "-pix_fmt", "yuv420p", str(clip)], check=True, timeout=120)
    monkeypatch.chdir(tmp_path)
    assert main(["frames", str(clip), "--start", "2.95", "--count", "5", "--pick", "1", "--out=-dash"]) == 0
    text = capsys.readouterr().out
    assert "asked for 5" in text and len(list((tmp_path / "-dash").glob("*.png"))) == 2
    stale = tmp_path / "stale.png"
    stale.write_bytes(b"old")
    with pytest.raises(VideoError, match="could not save"):
        save_frame(clip, 500.0, stale)
    assert not stale.exists(), "a file from an earlier run is not taken for a new frame"


def test_samples_are_shared_by_length_with_at_least_one_per_part():
    from mcbuild.video import allocate
    assert allocate(48, [10, 20, 30]) == [8, 16, 24]
    assert allocate(3, [1, 100, 1]) == [1, 1, 1]
    assert allocate(5, [1, 100, 1]) == [1, 3, 1]
    assert sum(allocate(7, [3.3, 3.3, 3.4])) == 7
    with pytest.raises(VideoError, match="at least the number of videos"):
        allocate(2, [1, 1, 1])


def test_a_new_part_always_starts_a_new_shot_and_is_labelled():
    from dataclasses import replace
    same = scene(20)
    frames = [frame(0, same), frame(1, same), replace(frame(0, same), part=1), replace(frame(1, same), part=1)]
    assert [f.shot for f in split_shots(frames)] == [0, 0, 1, 1]
    assert contact_sheet(split_shots(frames), []).width > 0


@pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg and ffprobe")
def test_frames_command_reads_a_build_in_parts(tmp_path, capsys):
    first, second = tmp_path / "build part 1.mp4", tmp_path / "build part 2.mp4"
    for path, source in ((first, "testsrc=d=2:s=160x120:r=10"), (second, "testsrc2=d=4:s=160x120:r=10")):
        subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i", source,
                        "-pix_fmt", "yuv420p", str(path)], check=True, timeout=120)
    out = tmp_path / "frames"
    assert main(["frames", str(first), str(second), "--count", "9", "--pick", "4", "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "part 1:" in text and "part 2:" in text and "sampled 9 frames" in text
    names = sorted(p.name for p in out.glob("build part *.png"))
    assert any(n.startswith("build part 1-") for n in names) and any(n.startswith("build part 2-") for n in names)
    assert (out / "build part 1-sheet.png").exists()
    assert main(["frames", str(first), str(second), "--part", "2", "--start", "1", "--count", "4", "--pick", "1",
                 "--out", str(out / "only2")]) == 0
    assert "part 2:" in capsys.readouterr().out and len(list((out / "only2").glob("build part 2-*m*s.png"))) == 1
    assert main(["frames", str(first), str(second), "--start", "1"]) == 1
    assert "--part" in capsys.readouterr().err
    assert main(["frames", str(first), str(second), "--part", "3"]) == 1


def test_picks_follow_the_order_of_the_parts():
    from dataclasses import replace
    frames = [replace(frame(0.5, scene(10)), part=1), frame(0.5, scene(80)), frame(3.0, scene(40))]
    assert [(f.part, f.time) for f in pick_views(frames, 3)] == [(0, 0.5), (0, 3.0), (1, 0.5)]
