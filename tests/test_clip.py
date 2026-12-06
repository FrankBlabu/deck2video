"""Rendering one clip with ffmpeg replaced by stand-ins: the planning, the overlays, the
camera and the text twin, in a real browser but without a video encoder."""

from __future__ import annotations

import wave
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

import pytest

import deck2video.clip as clip_module
from deck2video.assemble import Quality
from deck2video.bundle import load_bundle
from deck2video.clip import ClipChunk, ClipInput, ClipResult, render_clip
from deck2video.clock import FPS
from deck2video.cues import check_bundle_cues
from deck2video.footage import LazyRenderer
from deck2video.media import SAMPLE_RATE
from deck2video.overlays import speed_label
from deck2video.retime import Params
from deck2video.tts import Word
from tests.bundles import make_bundle
from tests.helpers import png

pytestmark = [pytest.mark.slow, pytest.mark.render]

K = 1920 / 640

ZOOM = """
- at: "method dialog"
  effect: zoom
  target: "event:dialog:method@opened"
  scale: 2
  hold: 1s
- at: "collects"
  effect: spotlight
  target: "element:Flatness@set-method"
- at: "settings"
  effect: outline
  target: "event:dialog:method@opened"
"""


class Calls:
    def __init__(self) -> None:
        self.plain: list[dict[str, Any]] = []
        self.browser: list[int] = []


def install_fakes(mp: pytest.MonkeyPatch) -> Calls:
    calls = Calls()

    def encode_span(recording: Path, out: Path, **kw: Any) -> None:
        calls.plain.append(kw)
        out.write_bytes(b"plain")

    def decode_span(recording: Path, folder: Path, *, frames: int, **kw: Any) -> list[Path]:
        folder.mkdir(parents=True)
        out = []
        for j in range(frames):
            path = folder / f"{j + 1:06d}.png"
            path.write_bytes(png(48, 27, (30, 90, 160)))
            out.append(path)
        return out

    def encode_segment(frames: Iterator[bytes], out: Path, n: int, **kw: Any) -> None:
        got = sum(1 for _ in frames)
        assert got == n
        calls.browser.append(n)
        out.write_bytes(b"browser")

    mp.setattr(clip_module, "encode_span", encode_span)
    mp.setattr(clip_module, "decode_span", decode_span)
    mp.setattr(clip_module, "encode_segment", encode_segment)
    mp.setattr(clip_module, "recording_duration", lambda _: None)
    return calls


def wav(path: Path, seconds: float) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(b"\x01\x00" * round(seconds * SAMPLE_RATE))


def make_clip(tmp_path: Path, cues_text: str = ZOOM, params: Params | None = None) -> ClipInput:
    root = make_bundle(tmp_path / "bundle")
    bundle, problems = load_bundle(root)
    assert bundle is not None, problems
    (tmp_path / "cues").mkdir(exist_ok=True)
    (tmp_path / "cues" / "set-method.yaml").write_text(cues_text, encoding="utf-8")
    cues, problems = check_bundle_cues(bundle, tmp_path / "cues")
    assert problems == [], problems
    session = bundle.sessions[0]
    chunks: list[ClipChunk] = []
    for seg, seconds in zip(session.segments(), [3.0, 2.5, 4.0], strict=True):
        audio = tmp_path / f"{seg.id.replace('#', '-')}.wav"
        wav(audio, seconds)
        tokens = seg.text.split()
        step = (seconds - 0.4) / len(tokens)
        words = [
            Word(text=t, start=round(0.2 + k * step, 3), end=round(0.2 + (k + 0.8) * step, 3))
            for k, t in enumerate(tokens)
        ]
        chunks.append(
            ClipChunk(
                id=seg.id,
                anchor_ms=seg.entry.at_ms,
                audio=audio,
                a0=words[0].start,
                a1=seconds,
                pause=0.25,
                words=words,
                cues=cues[seg.id],
            )
        )
    return ClipInput(
        id="session-0",
        recording=tmp_path / "session-0.webm",
        recording_id="test",
        session=session,
        start_ms=session.start_ms,
        end_ms=session.end_ms,
        chunks=chunks,
        params=params or Params(),
    )


def render(clip: ClipInput, tmp_path: Path, name: str = "work") -> ClipResult:
    renderer = LazyRenderer()
    try:
        return render_clip(clip, renderer, tmp_path / name, Quality())
    finally:
        renderer.close()


class Rendered(NamedTuple):
    clip: ClipInput
    result: ClipResult
    calls: Calls
    tmp: Path


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> Rendered:
    tmp = tmp_path_factory.mktemp("clip")
    with pytest.MonkeyPatch.context() as mp:
        calls = install_fakes(mp)
        clip = make_clip(tmp)
        return Rendered(clip, render(clip, tmp), calls, tmp)


def test_segments_cover_the_plan_exactly(rendered: Rendered) -> None:
    _, result, calls, _ = rendered
    assert len(result.segments) == len(calls.plain) + len(calls.browser)
    assert sum(kw["frames"] for kw in calls.plain) + sum(calls.browser) == result.plan.total
    assert calls.browser, "events and cues are drawn in the browser"
    assert calls.plain, "plain footage never goes through the browser"
    assert result.timeline.frames == len(result.timeline.timeline) == result.plan.total
    assert [f.i for f in result.timeline.timeline] == list(range(result.plan.total))


def test_plain_frames_have_nothing_drawn(rendered: Rendered) -> None:
    _, result, calls, _ = rendered
    plain = [
        f
        for f in result.timeline.timeline
        if f.cursor is None
        and not f.overlays
        and f.timelapse is None
        and not f.effects
        and f.black == 0
    ]
    assert plain
    assert sum(kw["frames"] for kw in calls.plain) == len(plain)


def test_cursor_is_at_the_click_position_at_the_events_frame(rendered: Rendered) -> None:
    clip, result, _, _ = rendered
    for index, event in enumerate(clip.session.events):
        if event.pointer is None:
            continue
        frame = result.timeline.timeline[result.plan.event_frames[index]]
        assert frame.cursor is not None, event.ref
        assert frame.cursor["x"] == pytest.approx(event.pointer.x * K, abs=0.01)
        assert frame.cursor["y"] == pytest.approx(event.pointer.y * K, abs=0.01)
        assert frame.cursor["alpha"] == 1.0


def test_committed_fields_get_outline_and_chip_until_their_group_ends(rendered: Rendered) -> None:
    clip, result, _, _ = rendered
    events = clip.session.events
    commits = [i for i, e in enumerate(events) if e.action == "committed"]
    assert len(commits) == 2
    for i in commits:
        e = events[i]
        assert e.box is not None
        start = result.plan.event_frames[i]
        end = result.plan.hold_ends[i]
        for n in (start, end - 1):
            items = result.timeline.timeline[n].overlays
            outline = next(
                it for it in items if it.kind == "outline" and it.event == f"{e.ref}#{e.field_id}"
            )
            assert outline.box == pytest.approx(
                (e.box.x * K, e.box.y * K, e.box.width * K, e.box.height * K)
            )
        assert not any(it.kind == "outline" for it in result.timeline.timeline[end].overlays)
    chips = {
        it.text
        for f in result.timeline.timeline
        for it in f.overlays
        if it.kind == "chip"
        and f.i in range(result.plan.event_frames[commits[0]], result.plan.hold_ends[commits[1]])
    }
    assert {"Method: Gauss", "Tolerance: 0.01"} <= chips
    # one hold for the group, before the submit
    assert result.plan.hold_ends[commits[0]] == result.plan.hold_ends[commits[1]]
    assert result.plan.hold_ends[commits[1]] <= result.plan.event_frames[commits[1] + 1] + 1


def test_every_event_is_visible_even_the_ones_without_a_pointer(rendered: Rendered) -> None:
    clip, result, _, _ = rendered
    for index, event in enumerate(clip.session.events):
        frames = result.timeline.timeline[
            result.plan.event_frames[index] : result.plan.hold_ends[index]
        ]
        assert len(frames) >= round(Params().dwell * FPS), event.ref
        shown = any(f.cursor is not None or f.overlays for f in frames)
        assert shown, f"{event.ref} is not drawn"
    recompute = next(i for i, e in enumerate(clip.session.events) if e.id == "command:recompute")
    frame = result.timeline.timeline[result.plan.event_frames[recompute]]
    assert [(it.kind, it.text) for it in frame.overlays] == [("chip", "Recompute")]


def test_zoom_scales_the_event_box_by_exactly_scale(rendered: Rendered) -> None:
    clip, result, _, _ = rendered
    event = next(e for e in clip.session.events if e.ref == "dialog:method@opened")
    assert event.box is not None
    frames = result.timeline.timeline
    hold = [f for f in frames if any(e.effect == "zoom" and e.phase == "hold" for e in f.effects)]
    assert hold
    for f in hold:
        zoom = next(e for e in f.effects if e.effect == "zoom")
        assert f.camera.scale == pytest.approx(2.0)
        assert zoom.box is not None
        assert zoom.box[2] == pytest.approx(event.box.width * K * 2, rel=1e-3)
        assert zoom.box[3] == pytest.approx(event.box.height * K * 2, rel=1e-3)
    # the camera never shows anything outside the recording
    for f in frames:
        s = f.camera.scale
        assert 1920 * (1 - s) - 0.01 <= f.camera.tx <= 0.01
        assert 1080 * (1 - s) - 0.01 <= f.camera.ty <= 0.01


def test_cues_start_within_one_frame_of_their_anchor_word(rendered: Rendered) -> None:
    result = rendered.result
    assert {c.effect for c in result.timeline.cues} == {"zoom", "spotlight", "outline"}
    by_text = {w.text: w for w in result.words}
    # chunk "set-method": "Now the method dialog collects the settings."
    spoken = {"zoom": "method", "spotlight": "collects", "outline": "settings."}
    for cue in result.timeline.cues:
        word = by_text[spoken[cue.effect]]
        assert abs(cue.start - word.start) <= 1 / FPS
        assert abs(cue.anchor_time - word.start) <= 1e-3
        first = next(
            f for f in result.timeline.timeline if any(e.cue == cue.cue for e in f.effects)
        )
        assert abs(first.i - cue.start_frame) <= 1


def test_narration_words_are_on_the_output_clock(rendered: Rendered) -> None:
    result = rendered.result
    starts = [p.start for p in result.plan.pieces if p.chunk_frames is not None]
    first_words = [w for w in result.words if w.text in ("Open", "Now", "Confirming")]
    for piece_start, word in zip(starts, first_words, strict=True):
        assert word.start == pytest.approx(piece_start / FPS, abs=1e-3)


def test_time_lapse_marker_above_the_threshold(rendered: Rendered) -> None:
    clip, result, _, _ = rendered
    speeds = [f.speed for f in result.timeline.timeline if f.mode == "play"]
    assert max(speeds) <= clip.params.cap
    assert max(speeds) > 1.5, "the fixture's last segment outlasts its words"
    for f in result.timeline.timeline:
        if f.mode == "play" and f.speed > 1.5:
            assert f.timelapse == speed_label(f.speed)
        else:
            assert f.timelapse is None


def test_source_time_never_runs_backwards(rendered: Rendered) -> None:
    result = rendered.result
    src = [f.src_ms for f in result.timeline.timeline]
    assert src == sorted(src)
    assert src[0] == 0
    assert src[-1] <= 12000


def test_the_audio_has_each_segment_on_its_piece(rendered: Rendered) -> None:
    result = rendered.result
    with wave.open(str(result.audio), "rb") as w:
        assert w.getnframes() == round(result.plan.total * SAMPLE_RATE / FPS)
        pcm = w.readframes(w.getnframes())
    loud = [i for i in range(0, len(pcm), 2) if pcm[i] or pcm[i + 1]]
    assert loud, "narration is in the track"
    first_piece = next(p for p in result.plan.pieces if p.chunk_frames is not None)
    assert loud[0] // 2 == pytest.approx(first_piece.start * SAMPLE_RATE / FPS, abs=2)
    assert (loud[0] + 1) // 2 >= round(first_piece.start * SAMPLE_RATE / FPS)


def test_rendering_twice_gives_the_same_text_twin(rendered: Rendered) -> None:
    clip, first, _, tmp = rendered
    with pytest.MonkeyPatch.context() as mp:
        install_fakes(mp)
        again = render(clip, tmp, "again")
    assert first.timeline.model_dump_json() == again.timeline.model_dump_json()
    assert first.plan == again.plan
