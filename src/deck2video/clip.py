"""Render one clip: a range of one recording, retimed to its narration, with overlays.

Used by ``build <bundle>`` (one clip per session) and by reels (one clip per ``bundle:`` item).
The output is a list of video-only H.264 segments (to be joined by stream copy), the audio
track as one WAV, the narration's words on the output clock, and the text twin.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import wave
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from deck2video import __version__
from deck2video.assemble import Quality, encode_segment
from deck2video.bundle import FRAME_W, Session, resolve_target
from deck2video.clock import FPS
from deck2video.cues import ResolvedCue
from deck2video.effects import (
    CameraFrame,
    EffectFrame,
    EffectsRunner,
    ScheduledCue,
    TimelineCue,
    schedule,
)
from deck2video.footage import (
    FootagePage,
    LazyRenderer,
    Mix,
    decode_span,
    encode_span,
    recording_duration,
)
from deck2video.media import SAMPLE_RATE, MediaError
from deck2video.overlays import OVERLAY_KINDS, FrameOverlays, Item, OverlayTrack
from deck2video.retime import Chunk, IdleCut, Params, PieceInfo, Plan, plan_clip
from deck2video.tts import Word


class ClipChunk(BaseModel):
    """One narrated stretch of a clip: a stretch of an audio file anchored on the footage."""

    id: str
    anchor_ms: int
    audio: Path
    a0: float
    """Seconds into ``audio`` where the stretch starts (its first word)."""
    a1: float
    """Seconds into ``audio`` where it ends."""
    pause: float = 0.0
    """Silence (s) kept after the stretch."""
    words: list[Word]
    """The stretch's words, timestamps in ``audio``."""
    cues: list[ResolvedCue] = []

    @property
    def frames(self) -> int:
        return max(1, round((self.a1 - self.a0 + self.pause) * FPS))


class ClipInput(BaseModel):
    id: str
    recording: Path
    recording_id: str
    """Identity of the recording's content for the cache (the bundle's digest and file size)."""
    session: Session
    start_ms: int
    end_ms: int
    chunks: list[ClipChunk]
    params: Params = Params()
    chapter: str | None = None
    """A small chip drawn over every frame (never part of the footage)."""
    overlays: list[str] = list(OVERLAY_KINDS)
    """Which overlays are drawn (the chapter chip is switched off by leaving ``chapter`` out)."""


class ClipFrame(BaseModel):
    i: int
    t: float
    src_ms: float
    """Time on the recording this frame shows."""
    mode: Literal["play", "hold"]
    speed: float
    black: float
    cursor: dict[str, float] | None
    overlays: list[Item]
    timelapse: str | None
    idle: str | None = None
    camera: CameraFrame
    effects: list[EffectFrame]


class ClipTimeline(BaseModel):
    """The text twin of a clip: per output frame, what is shown and why."""

    clip: str
    recording: str
    chapter: str | None = None
    fps: int
    frames: int
    duration: float
    max_speed: float
    cuts: list[IdleCut] = []
    pieces: list[PieceInfo]
    cues: list[TimelineCue]
    timeline: list[ClipFrame]


class ClipResult(BaseModel):
    plan: Plan
    segments: list[Path]
    audio: Path
    words: list[Word]
    """Narration words on the clip's own output clock."""
    timeline: ClipTimeline
    renders: int
    """Spans that went through the browser (the rest was ffmpeg alone)."""

    @property
    def duration(self) -> float:
        return self.plan.total / FPS


def compose_audio(plan: Plan, chunks: list[ClipChunk], out: Path) -> None:
    """The clip's audio: each chunk starts on its piece's first frame; silence elsewhere."""
    total = round(plan.total * SAMPLE_RATE / FPS)
    track = bytearray(total * 2)
    pieces = [p for p in plan.pieces if p.chunk_frames is not None]
    cache: dict[Path, bytes] = {}
    for chunk, piece in zip(chunks, pieces, strict=True):
        if chunk.audio not in cache:
            with wave.open(str(chunk.audio), "rb") as src:
                if (src.getframerate(), src.getnchannels(), src.getsampwidth()) != (
                    SAMPLE_RATE,
                    1,
                    2,
                ):
                    raise MediaError(f"{chunk.audio}: expected 48 kHz mono 16-bit PCM")
                cache[chunk.audio] = src.readframes(src.getnframes())
        pcm = cache[chunk.audio]
        lo = round(chunk.a0 * SAMPLE_RATE) * 2
        hi = round(chunk.a1 * SAMPLE_RATE) * 2
        data = pcm[lo:hi]
        at = round(piece.start * SAMPLE_RATE / FPS) * 2
        data = data[: max(0, len(track) - at)]
        track[at : at + len(data)] = data
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as dst:
        dst.setnchannels(1)
        dst.setsampwidth(2)
        dst.setframerate(SAMPLE_RATE)
        dst.writeframes(bytes(track))


def _cursor(ov: FrameOverlays) -> dict[str, float] | None:
    c = ov.cursor
    return None if c is None else {k: round(v, 2) for k, v in c.model_dump().items()}


def _scheduled(plan: Plan, chunks: list[ClipChunk]) -> list[ScheduledCue]:
    """Cues on the output clock; cue numbers run on across the chunks so each is unique."""
    out: list[ScheduledCue] = []
    pieces = [p for p in plan.pieces if p.chunk_frames is not None]
    base = 0
    for chunk, piece in zip(chunks, pieces, strict=True):
        offset = piece.start / FPS - chunk.a0
        cues = [r.model_copy(update={"index": base + r.index}) for r in chunk.cues]
        out += schedule(cues, chunk.words, FPS, offset)
        base += max((r.index for r in chunk.cues), default=-1) + 1
    return out


def _targets(
    session: Session, chunks: list[ClipChunk]
) -> dict[str, tuple[float, float, float, float]]:
    k = FRAME_W / session.width
    out: dict[str, tuple[float, float, float, float]] = {}
    for chunk in chunks:
        for r in chunk.cues:
            box, _ = resolve_target(session, r.cue.target)
            out[r.cue.target] = (
                round(box.x * k, 2),
                round(box.y * k, 2),
                round(box.width * k, 2),
                round(box.height * k, 2),
            )
    return out


class _Run(BaseModel):
    kind: Literal["play", "hold"]
    src_ms: float
    speed: float
    first: int
    frames: int
    fx: bool
    mix: Mix | None = None


def _runs(plan: Plan, fx: list[bool]) -> list[_Run]:
    """Split the plan's spans into runs of frames that need the browser or do not."""
    out: list[_Run] = []
    for s in plan.spans:
        edge = s.frames - s.mix if s.mix else s.frames  # the dissolve starts here
        j = 0
        while j < s.frames:
            k = j
            while (
                k < s.frames and fx[s.start + k] == fx[s.start + j] and (k >= edge) == (j >= edge)
            ):
                k += 1
            out.append(
                _Run(
                    kind=s.kind,
                    src_ms=round(s.src_at(j), 3),
                    speed=s.speed,
                    first=s.start + j,
                    frames=k - j,
                    fx=fx[s.start + j],
                    mix=Mix(src_ms=s.mix_src_ms, n=s.mix, offset=j - edge) if j >= edge else None,
                )
            )
            j = k
    return out


def render_clip(
    clip: ClipInput,
    renderer: LazyRenderer,
    workdir: Path,
    quality: Quality,
) -> ClipResult:
    """Plan, then draw; the browser starts only if some frame needs it."""
    chunks = sorted(clip.chunks, key=lambda c: c.anchor_ms)
    session = clip.session
    plan = plan_clip(
        clip.start_ms,
        clip.end_ms,
        [Chunk(anchor_ms=c.anchor_ms, frames=c.frames) for c in chunks],
        session.events,
        clip.params,
    )
    track = OverlayTrack(plan, session.events, session.width, clip.overlays)
    runner = EffectsRunner(None, _scheduled(plan, chunks))
    src = plan.frame_src()
    overlays: list[FrameOverlays] = []
    effect_frames: list[list[EffectFrame]] = []
    fx: list[bool] = []
    for i in range(plan.total):
        speed = src[i][2]
        ov = track.at(i, speed)
        _, active = runner.state(i / FPS)
        overlays.append(ov)
        effect_frames.append(active)
        fx.append(not ov.empty or bool(active) or plan.black(i) > 0)

    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True)
    duration = recording_duration(clip.recording)
    if duration is not None and clip.end_ms / 1000 > duration + 1.0:
        raise MediaError(
            f"{clip.recording.name} is {duration:.1f}s long but the timeline needs "
            f"{clip.end_ms / 1000:.1f}s"
        )

    chapter_png: Path | None = None
    if clip.chapter and not all(fx):
        chapter_png = renderer.get().chapter_png(clip.chapter, workdir / "chapter.png")
    camera: dict[int, CameraFrame] = {}
    boxes: dict[int, list[EffectFrame]] = {}
    segments: list[Path] = []
    renders = 0
    page: FootagePage | None = None
    try:
        for n, run in enumerate(_runs(plan, fx)):
            seg = workdir / f"run-{n:05d}.mp4"
            if not run.fx:
                encode_span(
                    clip.recording,
                    seg,
                    kind=run.kind,
                    src_ms=run.src_ms,
                    speed=run.speed,
                    frames=run.frames,
                    quality=quality,
                    overlay=chapter_png,
                    mix=run.mix,
                )
            else:
                if page is None:
                    page = renderer.get().open(_targets(session, chunks), clip.chapter)
                    runner.page = page
                renders += 1
                folder = workdir / "frames"
                decode_span(
                    clip.recording,
                    folder,
                    kind=run.kind,
                    src_ms=run.src_ms,
                    speed=run.speed,
                    frames=run.frames,
                    mix=run.mix,
                )
                encode_segment(
                    _compose(page, runner, plan, overlays, run, folder, camera, boxes),
                    seg,
                    run.frames,
                    quality=quality,
                )
                shutil.rmtree(folder)
            segments.append(seg)
    finally:
        if page is not None:
            page.close()

    audio = workdir / "audio.wav"
    compose_audio(plan, chunks, audio)
    frames = [
        ClipFrame(
            i=i,
            t=round(i / FPS, 4),
            src_ms=src[i][0],
            mode=src[i][1],
            speed=round(src[i][2], 6),
            black=plan.black(i),
            cursor=_cursor(overlays[i]),
            overlays=overlays[i].items,
            timelapse=overlays[i].timelapse,
            idle=overlays[i].idle,
            camera=camera.get(i, CameraFrame()),
            effects=boxes.get(i, effect_frames[i]),
        )
        for i in range(plan.total)
    ]
    pieces = [p for p in plan.pieces if p.chunk_frames is not None]
    shifted: list[Word] = []
    for chunk, piece in zip(chunks, pieces, strict=True):
        shift = piece.start / FPS - chunk.a0
        shifted += [
            Word(text=w.text, start=round(w.start + shift, 4), end=round(w.end + shift, 4))
            for w in chunk.words
        ]
    timeline = ClipTimeline(
        clip=clip.id,
        recording=clip.recording.name,
        chapter=clip.chapter,
        fps=FPS,
        frames=plan.total,
        duration=round(plan.total / FPS, 4),
        max_speed=round(plan.max_speed, 6),
        cuts=plan.cuts,
        pieces=plan.pieces,
        cues=[
            TimelineCue(
                cue=sc.resolved.index,
                effect=sc.resolved.cue.effect,
                target=sc.resolved.cue.target,
                at=sc.resolved.cue.at,
                anchor_time=round(sc.anchor_time, 4),
                start_frame=sc.start_frame,
                start=round(sc.start, 4),
                end=round(sc.end, 4),
            )
            for sc in runner.cues
        ],
        timeline=frames,
    )
    return ClipResult(
        plan=plan, segments=segments, audio=audio, words=shifted, timeline=timeline, renders=renders
    )


def _compose(
    page: FootagePage,
    runner: EffectsRunner,
    plan: Plan,
    overlays: list[FrameOverlays],
    run: _Run,
    folder: Path,
    camera: dict[int, CameraFrame],
    boxes: dict[int, list[EffectFrame]],
) -> Iterator[bytes]:
    for j in range(run.frames):
        i = run.first + j
        page.show(folder, f"{j + 1:06d}.png")
        runner(i, i * 1000 / FPS)
        frame = runner.frames[-1]
        camera[i] = frame.camera
        boxes[i] = frame.effects
        ov = overlays[i]
        page.marks(
            {
                "camera": frame.camera.model_dump(),
                "items": [it.model_dump(mode="json") for it in ov.items],
                "cursor": ov.cursor.model_dump() if ov.cursor else None,
                "timelapse": ov.timelapse,
                "idle": ov.idle,
                "black": plan.black(i),
            }
        )
        yield page.screenshot()


def clip_key(clip: ClipInput, quality: Quality) -> str:
    """Hash of everything that can change the clip's output."""
    chunks = []
    for c in clip.chunks:
        d = c.model_dump(mode="json", exclude={"audio"})
        d["audio"] = hashlib.sha256(c.audio.read_bytes()).hexdigest()
        chunks.append(d)
    payload = {
        "tool": __version__,
        "recording": clip.recording_id,
        "session": hashlib.sha256(clip.session.model_dump_json().encode()).hexdigest(),
        "range": [clip.start_ms, clip.end_ms],
        "chunks": chunks,
        "params": clip.params.model_dump(),
        "chapter": clip.chapter,
        "overlays": clip.overlays,
        "quality": quality.model_dump(),
        "fps": FPS,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]


def render_clip_cached(
    clip: ClipInput, renderer: LazyRenderer, cache: Path, quality: Quality
) -> tuple[ClipResult, bool]:
    """:func:`render_clip` stored under ``cache/<key>``; returns the result and whether it hit."""
    key = clip_key(clip, quality)
    folder = cache / key
    meta = folder / "result.json"
    if meta.is_file():
        result = ClipResult.model_validate_json(meta.read_text(encoding="utf-8"))
        return result.model_copy(update=_relocate(result, folder)), True
    tmp = folder.with_name(folder.name + ".tmp")
    result = render_clip(clip, renderer, tmp, quality)
    (tmp / "result.json").write_text(result.model_dump_json(), encoding="utf-8")
    if folder.exists():
        shutil.rmtree(folder)
    tmp.replace(folder)
    return result.model_copy(update=_relocate(result, folder)), False


def _relocate(result: ClipResult, folder: Path) -> dict[str, object]:
    return {
        "segments": [folder / s.name for s in result.segments],
        "audio": folder / result.audio.name,
    }
