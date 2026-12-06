"""``deck2video check|build <bundle>``: narrate and retime a recorded demo.

The recording is footage, ``timeline.json`` is the script: each narration segment (a waypoint's
words or one beat) is narrated on its own, and the footage is retimed so that every segment
starts on its anchor event (see :mod:`deck2video.retime`). Each app session becomes one clip;
clips are joined with a dip through black.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel

from deck2video.assemble import Pad, Quality, concat
from deck2video.bundle import Bundle, Session, load_bundle
from deck2video.clip import ClipChunk, ClipInput, ClipResult, render_clip_cached
from deck2video.clock import FPS
from deck2video.cues import ResolvedCue, check_bundle_cues
from deck2video.fonts import default_cache_root
from deck2video.footage import LazyRenderer
from deck2video.problems import DeckError, Problem
from deck2video.retime import Params
from deck2video.subtitles import captions, write_srt, write_vtt
from deck2video.tts import NarrationCache, TTSAdapter, Word, get_adapter

Log = Callable[[str], None]

CHUNK_PAUSE = 0.25
"""Silence (s) between two narration segments of a session."""
SESSION_FADE = 0.3
"""Dip through black between two app sessions (s)."""


class BundleOptions(BaseModel):
    bundle: Path
    output: Path = Path("demo.mp4")
    build_dir: Path = Path("build")
    cues: Path | None = None
    """Folder with ``<segment id>.yaml`` cue files (default ``<bundle>/cues``)."""
    adapter: str = "elevenlabs"
    voice: str | None = None
    model: str | None = None
    recordings: Path | None = None
    align_model: str | None = None
    best: bool = False
    pad: Pad = Pad()
    speed_cap: float = 4.0
    cache_root: Path | None = None


class ClipReport(BaseModel):
    id: str
    status: str
    frames: int
    duration: float
    max_speed: float
    renders: int
    seconds: float


class BundleReport(BaseModel):
    output: Path
    srt: Path
    vtt: Path
    duration: float
    clips: list[ClipReport]


def checked_bundle(
    root: Path, cues_dir: Path | None
) -> tuple[Bundle | None, dict[str, list[ResolvedCue]], list[Problem]]:
    bundle, problems = load_bundle(root)
    if bundle is None:
        return None, {}, problems
    cues, cue_problems = check_bundle_cues(bundle, cues_dir or root / "cues")
    return bundle, cues, problems + cue_problems


def make_chunks(
    session: Session,
    narrate: Callable[[str, str], tuple[ClipChunk, bool]],
) -> list[ClipChunk]:
    """One chunk per narration segment of the session (each narrated on its own)."""
    segments = session.segments()
    chunks: list[ClipChunk] = []
    for n, seg in enumerate(segments):
        chunk, _ = narrate(seg.id, seg.text)
        chunk.anchor_ms = seg.entry.at_ms
        chunk.pause = CHUNK_PAUSE if n + 1 < len(segments) else 0.0
        chunks.append(chunk)
    return chunks


def recording_id(bundle: Bundle, session: Session) -> str:
    size = bundle.recording(session).stat().st_size
    return f"{bundle.inputs_digest}:{session.recording}:{size}"


def params_for(opts: BundleOptions, index: int, count: int) -> Params:
    return Params(
        cap=opts.speed_cap,
        lead=opts.pad.lead,
        tail=opts.pad.tail,
        fade_in=SESSION_FADE if index > 0 else 0.0,
        fade_out=SESSION_FADE if index < count - 1 else 0.0,
    )


def build_bundle(opts: BundleOptions, log: Log = print) -> BundleReport:
    bundle, cues, problems = checked_bundle(opts.bundle, opts.cues)
    if bundle is None or problems:
        raise DeckError(problems)
    cache_root = opts.cache_root or default_cache_root()
    adapter: TTSAdapter = get_adapter(
        opts.adapter,
        opts.voice,
        opts.model,
        recordings=opts.recordings or bundle.root / "recordings",
        cache_root=cache_root,
        align_model=opts.align_model,
    )
    check_voice = getattr(adapter, "problems", None)
    if check_voice is not None:
        ids = [seg.id for s in bundle.sessions for seg in s.segments()]
        voice_problems = check_voice(ids)
        if voice_problems:
            raise DeckError(voice_problems)
    narrations = NarrationCache(cache_root / "tts")
    quality = Quality.best() if opts.best else Quality()
    renderer = LazyRenderer()
    clip_cache = opts.build_dir / "cache" / "clips"

    results: list[ClipResult] = []
    reports: list[ClipReport] = []
    try:
        for session in bundle.sessions:
            started = time.monotonic()

            def narrate(seg_id: str, text: str) -> tuple[ClipChunk, bool]:
                narration, cached = narrations.narrate(adapter, text, seg_id)
                words = narration.words
                chunk = ClipChunk(
                    id=seg_id,
                    anchor_ms=0,
                    audio=narration.audio,
                    a0=words[0].start if words else 0.0,
                    a1=narration.duration,
                    words=words,
                    cues=cues.get(seg_id, []),
                )
                return chunk, cached

            chunks = make_chunks(session, narrate)
            clip = ClipInput(
                id=f"session-{session.index}",
                recording=bundle.recording(session),
                recording_id=recording_id(bundle, session),
                session=session,
                start_ms=session.start_ms,
                end_ms=session.end_ms,
                chunks=chunks,
                params=params_for(opts, session.index, len(bundle.sessions)),
            )
            result, hit = render_clip_cached(clip, renderer, clip_cache, quality)
            results.append(result)
            publish_clip(result, opts.build_dir / clip.id)
            report = ClipReport(
                id=clip.id,
                status="cached" if hit else "rendered",
                frames=result.plan.total,
                duration=result.duration,
                max_speed=result.plan.max_speed,
                renders=result.renders,
                seconds=round(time.monotonic() - started, 2),
            )
            reports.append(report)
            log(
                f"{clip.id}: {report.status}, {report.duration:.1f}s, "
                f"max speed {report.max_speed:g}x, {report.seconds:.1f}s elapsed"
            )
    finally:
        renderer.close()

    segments = [s for r in results for s in r.segments]
    audio = [r.audio for r in results]
    concat(segments, audio, opts.output, opts.build_dir / "cache" / "concat")
    words: list[Word] = []
    offset = 0.0
    for r in results:
        words += [Word(text=w.text, start=w.start + offset, end=w.end + offset) for w in r.words]
        offset += r.plan.total / FPS
    srt = opts.output.with_suffix(".srt")
    vtt = opts.output.with_suffix(".vtt")
    caps = captions(words)
    write_srt(caps, srt)
    write_vtt(caps, vtt)
    log(f"wrote {opts.output} ({offset:.1f}s), {srt.name}, {vtt.name}")
    report_all = BundleReport(output=opts.output, srt=srt, vtt=vtt, duration=offset, clips=reports)
    (opts.build_dir / "report.json").write_text(
        report_all.model_dump_json(indent=1), encoding="utf-8"
    )
    return report_all


def publish_clip(result: ClipResult, dest: Path) -> None:
    """Expose the clip's text twin at ``<dest>/timeline.json``."""
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "timeline.json").write_text(
        json.dumps(result.timeline.model_dump(mode="json"), indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
    )
