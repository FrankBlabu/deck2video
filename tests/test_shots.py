"""Shots: the plan is exact; a rendered two-shot clip shows the source frames of each shot."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from deck2video.clock import FPS
from deck2video.media import tool
from deck2video.reel import ReelOptions, build_reel
from deck2video.retime import Chunk, Params, ShotSpec, plan_clip
from deck2video.tts import FakeAdapter
from tests.bundles import make_bundle

A = ShotSpec(start_ms=1000, length_ms=1500)
B = ShotSpec(start_ms=5500, length_ms=1000, speed=0.5, hold_ms=500)


def plan(join: str = "dip", **kw: object):  # type: ignore[no-untyped-def]
    params = Params(shots=[A, B], join=join, lead=0.0, tail=0.0, **kw)  # type: ignore[arg-type]
    return plan_clip(1000, 7000, [], [], params)


def test_each_shot_plays_its_own_source_frames() -> None:
    src = plan().frame_src()
    a = [t for t, mode, _ in src[:45]]
    assert a[0] == 1000
    assert all(abs(t - (1000 + i * 1000 / FPS)) < 0.01 for i, t in enumerate(a))
    assert len(src) == 45 + 60 + 15
    assert src[45][0] == 5500  # the next shot starts on its first source frame


def test_slow_motion_doubles_the_frames_and_a_hold_repeats_the_last_frame() -> None:
    src = plan().frame_src()
    slow = src[45:105]
    assert all(mode == "play" and speed == 0.5 for _, mode, speed in slow)
    assert len(slow) == 2 * round(1.0 * FPS)
    held = src[105:]
    assert {t for t, _, _ in held} == {slow[-1][0]}
    assert all(mode == "hold" for _, mode, _ in held)


def test_the_join_is_a_dip_or_a_dissolve() -> None:
    dip = plan(
        "dip",
    )
    assert dip.joins == [45]
    assert dip.black(45) == 1.0
    assert dip.black(0) == 0.0
    cross = plan("cross")
    assert [s.mix for s in cross.spans] == [9, 0, 0]
    assert cross.spans[0].mix_src_ms == 5500
    assert all(cross.black(i) == 0.0 for i in range(cross.total))
    assert cross.total == dip.total  # a transition never changes the length


def test_a_chunk_starts_where_its_event_plays_and_never_overlaps_the_last() -> None:
    chunks = [Chunk(anchor_ms=1000, frames=20), Chunk(anchor_ms=1200, frames=20)]
    p = plan_clip(1000, 7000, chunks, [], Params(shots=[A, B], lead=0.0, tail=0.0))
    assert [x.start for x in p.pieces] == [0, 20]
    long = [Chunk(anchor_ms=1000, frames=400)]
    p = plan_clip(1000, 7000, long, [], Params(shots=[A, B], lead=0.0, tail=0.0))
    assert p.total == 400  # the words outlast the shots: the last frame is held


# ------------------------------------------------------------------------------------ render

pytestmark_render = [pytest.mark.slow, pytest.mark.render]

NARRATION = "Open the menu. [[dialog:method@opened]] Then the method."
SHOTS = """    shots:
      - {at: 'gesture:menu', length: 1500}
      - {at: 'dialog:method@opened', length: 1500, hold_last: 300}
"""


def ramp_values(video: Path) -> list[float]:
    """The source time (s) each output frame shows, read from the fixture's grey ramp."""
    out = subprocess.run(
        [tool("ffmpeg"), "-v", "error", "-i", str(video), "-vf",
         "crop=192:192:1728:888,scale=1:1:flags=area,format=gray", "-f", "rawvideo", "-"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    return [b * 12 / 255 for b in out]


def build(tmp: Path, header: str, name: str) -> tuple[Path, Path]:
    make_bundle(tmp / "bundles" / "a", video=True)
    root = tmp / name
    root.mkdir()
    (root / "reel.yaml").write_text(
        f"""{header}items:
  - bundle: ../bundles/a
    from: open-menu
    to: set-method
    narration: '{NARRATION}'
{SHOTS}""",
        encoding="utf-8",
    )
    out = tmp / f"{name}.mp4"
    build_reel(
        ReelOptions(reel=root, output=out, build_dir=tmp / f"{name}-build", cache_root=tmp / "c"),
        log=lambda _: None,
        adapter=FakeAdapter(lead=0.0, gap=0.2, per_char=0.0),
    )
    return out, tmp / f"{name}-build"


@pytest.mark.slow
@pytest.mark.render
def test_a_rendered_cross_cut_shows_each_shots_frames_and_a_dissolve(tmp_path: Path) -> None:
    out, work = build(tmp_path, "fade_mode: cross\noverlays: none\nfade: 0.3\n", "cross")
    data = json.loads((work / "01-clip" / "timeline.json").read_text())
    frames = data["timeline"]
    assert all(f["cursor"] is None and not f["overlays"] for f in frames)
    values = ramp_values(out)
    assert len(values) == data["frames"]
    jump = next(
        i for i in range(1, len(frames)) if frames[i]["src_ms"] - frames[i - 1]["src_ms"] > 1000
    )
    # the shots play their own source time: the ramp rises inside the first shot, and the
    # second shot (recorded 4 s later) starts well above where the first ended
    assert values[12] < values[jump - 12] < values[jump + 2] - 2
    # the end of the first shot dissolves toward the second, rather than cutting
    assert values[jump - 1] > values[jump - 10] + 1.5


@pytest.mark.slow
@pytest.mark.render
def test_overlays_none_is_bare_footage_and_the_default_keeps_the_overlays(tmp_path: Path) -> None:
    _, bare = build(tmp_path, "overlays: none\nfade_mode: cross\n", "bare")
    _, full = build(tmp_path, "fade_mode: cross\n", "full")
    t_bare = json.loads((bare / "01-clip" / "timeline.json").read_text())["timeline"]
    t_full = json.loads((full / "01-clip" / "timeline.json").read_text())["timeline"]
    assert [f["src_ms"] for f in t_bare] == [f["src_ms"] for f in t_full]  # same frames chosen
    assert all(f["cursor"] is None and not f["overlays"] for f in t_bare)
    assert any(f["cursor"] is not None for f in t_full)
