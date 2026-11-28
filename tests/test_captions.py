import shutil
import subprocess

import pytest
from PIL import Image, ImageDraw

from mcbuild.captions import (
    CaptionStrip, caption_sheets, captions_markdown, keep_changes, text_mask,
)
from mcbuild.cli import main
from mcbuild.video import VideoError, parse_time, step_sheet

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
STRIP = (200, 40)


def strip_with(words, noise=0):
    """A caption strip: dark background with white 'letters' (blocks) at word positions."""
    image = Image.new("RGB", STRIP, (60, 45, 30))
    draw = ImageDraw.Draw(image)
    for word in words:
        draw.rectangle([word * 20 + 10 + noise, 12, word * 20 + 24 + noise, 28], fill=(250, 250, 250))
    return image


def test_text_mask_keeps_only_near_white_pixels():
    image = Image.new("RGB", (4, 1))
    for x, colour in enumerate([(255, 255, 255), (240, 238, 236), (255, 200, 200), (200, 200, 200)]):
        image.putpixel((x, 0), colour)
    mask = text_mask(image)
    assert [mask.getpixel((x, 0)) for x in range(4)] == [255, 255, 0, 0]


def test_keeps_each_caption_once_even_without_a_gap_between_them():
    blank = strip_with([])
    first, second = strip_with([0, 1, 2]), strip_with([4, 5, 6, 7])
    strips = [blank, first, strip_with([0, 1, 2], noise=1), first, blank, second, second, first]
    kept = keep_changes([CaptionStrip(float(t), image) for t, image in enumerate(strips)])
    assert [c.time for c in kept] == [1.0, 5.0, 7.0], "a caption shown again later counts again"
    assert keep_changes([CaptionStrip(0.0, blank)]) == []


def test_sheets_hold_a_fixed_number_of_labelled_strips():
    captions = [CaptionStrip(65.0 * t, strip_with([t % 5])) for t in range(7)]
    sheets = caption_sheets(captions, per_sheet=3)
    assert len(sheets) == 3
    assert sheets[0].height == 3 * STRIP[1] and sheets[2].height == STRIP[1]
    assert sheets[0].width > STRIP[0], "a margin on the left holds the time"
    assert sheets[0].getpixel((5, 5)) == (0, 0, 0)


def test_markdown_lists_every_caption_with_its_time_and_sheet_row():
    captions = [CaptionStrip(t, strip_with([1])) for t in (15.0, 75.5, 3725.0)]
    text = captions_markdown(captions, ["c-01.png", "c-02.png"], per_sheet=2, video="clip.mp4")
    assert "clip.mp4" in text and "| 0:15 | c-01.png row 1 |" in text
    assert "| 1:15 | c-01.png row 2 |" in text and "| 1:02:05 | c-02.png row 1 |" in text
    assert "frames clip.mp4 --at 0:15 1:15 1:02:05" in text


def test_times_can_be_written_as_seconds_or_clock_times():
    assert parse_time("4:46") == 286 and parse_time("75.5") == 75.5 and parse_time("1:02:03") == 3723
    assert parse_time("0:07.5") == 7.5
    for bad in ("", "a:10", "1:75", "-3", "1:2:3:4"):
        with pytest.raises(VideoError, match="time"):
            parse_time(bad)


def test_step_sheet_tiles_frames_two_across_with_labels():
    frames = [(f"0:0{t}", Image.new("RGB", (320, 180), (40 * t, 90, 90))) for t in range(5)]
    sheet = step_sheet(frames, tile_width=160)
    assert sheet.size == (320, 3 * 90)
    assert sheet.getpixel((2, 2)) == (0, 0, 0), "each tile has a dark label box in its corner"
    assert sheet.getpixel((250, 60))[0] == 40, "the second frame sits to the right"
    with pytest.raises(VideoError, match="no frames"):
        step_sheet([], tile_width=160)


def _caption_clip(path):
    """Six one-second frames: nothing, caption A twice, nothing, caption B twice."""
    frames = path.parent / "src"
    frames.mkdir()
    for index, words in enumerate([[], [0, 1, 2], [0, 1, 2], [], [4, 5, 6, 7], [4, 5, 6, 7]]):
        image = Image.new("RGB", (320, 180), (70, 120, 60))
        draw = ImageDraw.Draw(image)
        for word in words:
            draw.rectangle([40 + word * 30, 150, 60 + word * 30, 165], fill=(255, 255, 255))
        image.save(frames / f"f{index:02d}.png")
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-y", "-framerate", "1", "-i", str(frames / "f%02d.png"),
                    "-r", "10", "-pix_fmt", "yuv420p", str(path)], check=True, timeout=120)


@pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg and ffprobe")
def test_captions_and_timed_frames_commands_on_a_real_video(tmp_path, capsys):
    clip = tmp_path / "tutorial.mp4"
    _caption_clip(clip)
    out = tmp_path / "captions"
    assert main(["captions", str(clip), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "2 captions" in text
    assert (out / "tutorial-captions-01.png").exists()
    index = (out / "tutorial-captions.md").read_text(encoding="utf-8")
    assert "| 0:01 |" in index and "| 0:04 |" in index

    steps = tmp_path / "steps"
    assert main(["frames", str(clip), "--at", "0:01", "4.5", "--name", "porch", "--out", str(steps)]) == 0
    text = capsys.readouterr().out
    assert "saved 2 frames" in text
    assert len(list(steps.glob("tutorial-*m*s.png"))) == 2 and (steps / "tutorial-porch.png").exists()
    full = Image.open(next(steps.glob("tutorial-00m01*.png")))
    assert full.size == (320, 180), "timed frames are kept at full size"

    assert main(["frames", str(clip), str(clip), "--at", "0:01"]) == 1
    assert "--part" in capsys.readouterr().err
    assert main(["frames", str(clip), "--at", "0:01", "--pick", "3"]) == 1
    assert main(["captions", str(clip), "--box", "0.5", "0.2", "0.4", "0.9"]) == 1
    assert "--box" in capsys.readouterr().err
