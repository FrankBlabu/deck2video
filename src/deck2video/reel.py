"""Reels: a narrated overview cut from several demo bundles and slides.

A reel is a cut list over stamped footage: it authors words and selections, never pixels.

    reel/
    └── reel.yaml

    deck: ../cards              # slide deck folder, relative to the reel (needed for slides)
    speed_cap: 4                # 1-16, applies to every clip
    fade: 0.3                   # seconds a transition lasts
    fade_mode: dip              # dip (through black) | cross (a dissolve)
    overlays: all               # all | none | a list of cursor, fields, captions, speed, idle, chapter
    items:
      - slide: title            # a slide id of `deck`
      - bundle: ../bundles/plan-driven-inspection
        from: import-mbd        # first waypoint, inclusive
        to: iso-review          # last waypoint, inclusive, same session
        chapter: Import         # optional chip, on slides and clips alike
        narration: >
          One import brings the part and its plan.
          [[dialog:mutation-dialog@opened]] Where the file is incomplete, Horizon says so.
      - slide: closing

A clip may list ``shots`` (``at`` an event or waypoint, ``offset``/``length`` in ms, ``slow`` <= 1,
``hold_last`` in ms): it then cuts the footage, never speeds it up, and joins the shots with the
reel's transition.

A clip is narrated with one request for its whole text (the bundle's own narration is not
used); a beat marker ``[[<event id>]]`` or ``[[<event id>@<action>]]`` makes the words after it
start on that event. Nothing is rendered by ``check``, which projects every item's length.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from deck2video import __version__
from deck2video.assemble import Pad, Quality, concat, dissolve_tail, first_frame
from deck2video.build import (
    BuildOptions,
    SegmentMeta,
    _fades,
    _publish,
    _render_slide,
    segment_key,
)
from deck2video.bundle import Bundle, Session, find_events, load_bundle, split_event_ref
from deck2video.clip import ClipChunk, ClipInput, ClipResult, render_clip_cached
from deck2video.clock import FPS
from deck2video.cues import ResolvedCue, load_cues
from deck2video.deck import Deck, Slide, parse_deck
from deck2video.fonts import FontCache, default_cache_root
from deck2video.footage import LazyRenderer
from deck2video.overlays import OVERLAY_KINDS
from deck2video.problems import DeckError, Problem
from deck2video.render import Renderer
from deck2video.retime import Chunk, IdleCut, Params, ShotSpec, idle_cuts, plan_clip
from deck2video.subtitles import Caption, captions, write_srt, write_vtt
from deck2video.text import normalize_text, words
from deck2video.tts import Context, NarrationCache, TTSAdapter, Word, get_adapter
from deck2video.tts.elevenlabs import DEFAULT_MODEL, MAX_CHARS

REEL_FILE = "reel.yaml"
WORDS_PER_SECOND = 2.6
"""Speech rate behind the duration projection."""
CONTEXT_CHARS = 400
"""How much of a neighbour's text a request carries."""
BEAT = re.compile(r"\[\[([^\[\]]+)\]\]")

Log = Callable[[str], None]


def _skip_idle(value: Any) -> Any:
    if value is True:
        raise ValueError("a number of seconds, or false to keep every idle stretch")
    return value


SkipIdle = Annotated[float | Literal[False], BeforeValidator(_skip_idle)]
HoldPolicy = Literal["beats", "all", "none"]
OverlayKind = Literal["cursor", "fields", "captions", "speed", "idle", "chapter"]


def _overlay_names(value: Any) -> Any:
    if value == "all":
        return list(OVERLAY_KINDS)
    if value in ("none", None):
        return []
    if isinstance(value, str):
        raise ValueError("`all`, `none` or a list of " + ", ".join(OVERLAY_KINDS))
    return value


Overlays = Annotated[list[OverlayKind], BeforeValidator(_overlay_names)]


class ShotItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    at: str = Field(min_length=1)
    """An event id (``id`` or ``id@action``) or a waypoint id the shot is placed on."""
    offset: int = 0
    """Milliseconds from the anchor to the shot's first frame (negative: before it)."""
    length: int = Field(gt=0)
    """Milliseconds of footage."""
    slow: float = Field(default=1.0, gt=0, le=1)
    """Playback speed, at most 1 (0.5 plays at half speed)."""
    hold_last: int = Field(default=0, ge=0)
    """Milliseconds the shot's last frame is held."""


class ReelItem(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    slide: str | None = None
    bundle: str | None = None
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None
    chapter: str | None = Field(default=None, min_length=1)
    narration: str | None = None
    skip_idle: SkipIdle | None = Field(default=None, ge=0)
    """Override the reel's ``skip_idle`` for this clip (``false`` keeps its idle stretches)."""
    hold: HoldPolicy | None = None
    """Override the reel's ``hold`` for this clip."""
    dwell: float | None = Field(default=None, ge=0)
    """Override the reel's ``dwell`` for this clip."""
    shots: list[ShotItem] | None = Field(default=None, min_length=1)
    """Cut the clip into shots instead of retiming its footage."""
    overlays: Overlays | None = None
    """Override the reel's ``overlays`` for this clip."""


class ReelFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deck: str | None = None
    speed_cap: float = Field(default=4.0, ge=1, le=16)
    fade: float = Field(default=0.3, ge=0, le=2)
    fade_mode: Literal["dip", "cross"] = "dip"
    """``dip`` goes through black; ``cross`` dissolves between shots, clips and slides."""
    overlays: Overlays = cast(list[OverlayKind], list(OVERLAY_KINDS))
    """What is drawn over footage; ``none`` gives bare footage, events still anchor beats."""
    skip_idle: SkipIdle = Field(default=5.0, ge=0)
    """Event-free stretches longer than this (s) are cut openly; ``false`` keeps them."""
    keep_idle: float = Field(default=1.0, ge=0)
    """Seconds kept on each side of a cut."""
    hold: HoldPolicy = "beats"
    """What freezes the picture: ``beats`` (only events the narration names), ``all`` (every
    event) or ``none``. Unheld events still get their cursor and chip."""
    dwell: float = Field(default=0.7, ge=0)
    """Seconds a hold lasts (and an unheld event's chip stays)."""
    items: list[ReelItem] = Field(min_length=1)


class Beat(BaseModel):
    word: int
    """Number of narration words before the marker."""
    event: int
    """Index into the session's events."""


class SlideItem(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    index: int
    slide: Slide
    chapter: str | None


class ClipItem(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    index: int
    bundle: Bundle
    session: Session
    first: str
    last: str
    start_ms: int
    end_ms: int
    chapter: str | None
    text: str
    """The narration with the beat markers taken out."""
    beats: list[Beat]
    skip_idle: float | None = None
    keep_idle: float = 1.0
    hold: HoldPolicy = "beats"
    dwell: float = 0.7
    shots: list[ShotSpec] = []
    overlays: list[str] = list(OVERLAY_KINDS)

    @property
    def id(self) -> str:
        return f"clip-{self.index + 1}"


class Reel(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    root: Path
    file: ReelFile
    deck: Deck | None
    items: list[SlideItem | ClipItem]
    problems: list[Problem] = []

    @property
    def clips(self) -> list[ClipItem]:
        return [i for i in self.items if isinstance(i, ClipItem)]


# ---------------------------------------------------------------------------------- loading


def load_reel(root: Path) -> tuple[Reel | None, list[Problem]]:
    """Parse ``reel.yaml`` and validate every reference; all problems are reported at once."""
    path = root / REEL_FILE
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        file = ReelFile.model_validate(raw)
    except (OSError, yaml.YAMLError) as exc:
        return None, [Problem(where=REEL_FILE, message=f"unreadable: {exc}")]
    except ValidationError as exc:
        return None, [
            Problem(
                where=REEL_FILE,
                message=f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}",
            )
            for e in exc.errors()
        ]
    problems: list[Problem] = []
    deck: Deck | None = None
    if any(i.slide for i in file.items):
        if file.deck is None:
            problems.append(Problem(where=REEL_FILE, message="slides need a `deck:` folder"))
        else:
            deck, deck_problems = parse_deck((root / file.deck).resolve())
            problems += deck_problems
    bundles: dict[str, tuple[Bundle | None, list[Problem]]] = {}
    items: list[SlideItem | ClipItem] = []
    for n, item in enumerate(file.items):
        where = f"{REEL_FILE} item {n + 1}"
        if (item.slide is None) == (item.bundle is None):
            problems.append(Problem(where=where, message="an item is either `slide` or `bundle`"))
            continue
        if item.slide is not None:
            stray = [k for k in ("from_", "to", "narration") if getattr(item, k)]
            if stray:
                problems.append(
                    Problem(where=where, message="a slide takes no " + ", ".join(stray))
                )
            if deck is not None:
                found = next((s for s in deck.slides if s.id == item.slide), None)
                if found is None:
                    problems.append(
                        Problem(
                            where=f"{where} (slide {item.slide})",
                            message="no such slide in the deck",
                        )
                    )
                else:
                    items.append(SlideItem(index=n, slide=found, chapter=item.chapter))
            continue
        clip, clip_problems = _load_clip(root, n, item, file, bundles)
        problems += clip_problems
        if clip is not None:
            items.append(clip)
    reel = Reel(root=root, file=file, deck=deck, items=items, problems=problems)
    return (None if problems else reel), problems


def _load_clip(
    root: Path,
    n: int,
    item: ReelItem,
    file: ReelFile,
    cache: dict[str, tuple[Bundle | None, list[Problem]]],
) -> tuple[ClipItem | None, list[Problem]]:
    assert item.bundle is not None
    where = f"{REEL_FILE} item {n + 1} (bundle {item.bundle})"
    path = (root / item.bundle).resolve()
    if item.bundle not in cache:
        cache[item.bundle] = load_bundle(path)
    bundle, bundle_problems = cache[item.bundle]
    if bundle is None:
        return None, [
            Problem(where=where, message=f"{p.where}: {p.message}") for p in bundle_problems
        ]
    problems: list[Problem] = []

    def bad(message: str) -> None:
        problems.append(Problem(where=where, message=message))

    if not item.from_ or not item.to:
        bad("a clip needs `from` and `to` waypoints")
    if not item.narration or not item.narration.strip():
        bad("a clip needs `narration`")
    if problems:
        return None, problems
    assert item.from_
    assert item.to
    assert item.narration
    first = _find_waypoint(bundle, item.from_)
    last = _find_waypoint(bundle, item.to)
    if first is None:
        bad(f"waypoint {item.from_!r} (from) is not in bundle {bundle.demo!r}")
    if last is None:
        bad(f"waypoint {item.to!r} (to) is not in bundle {bundle.demo!r}")
    if first is None or last is None:
        return None, problems
    if first[0] is not last[0]:
        bad(f"`from` {item.from_!r} and `to` {item.to!r} are in different app sessions")
        return None, problems
    session = first[0]
    ids = [w.id for w in session.waypoints]
    if ids.index(item.to) < ids.index(item.from_):
        bad(f"`to` {item.to!r} comes before `from` {item.from_!r}")
        return None, problems
    start, end = max(0, first[1].start_ms), last[1].end_ms
    text, beats, beat_problems = _beats(item.narration, session, start, end)
    problems += [Problem(where=where, message=m) for m in beat_problems]
    shots: list[ShotSpec] = []
    if item.shots:
        shots, shot_problems = _shots(item.shots, session, start, end)
        problems += [Problem(where=where, message=m) for m in shot_problems]
        if not shot_problems:
            for b in beats:
                t = session.events[b.event].time_ms
                if not any(x.start_ms <= t < x.start_ms + x.length_ms for x in shots):
                    problems.append(
                        Problem(
                            where=where,
                            message=f"beat on event {session.events[b.event].ref!r} lies in "
                            "footage the shots cut; start a shot before it",
                        )
                    )
    if len(text) > MAX_CHARS[DEFAULT_MODEL]:
        bad(
            f"the narration has {len(text)} characters; {DEFAULT_MODEL} reads at most "
            f"{MAX_CHARS[DEFAULT_MODEL]} in one request"
        )
    if problems:
        return None, problems
    setting = file.skip_idle if item.skip_idle is None else item.skip_idle
    skip = None if setting is False else float(setting)
    keep = file.keep_idle
    return (
        ClipItem(
            index=n,
            bundle=bundle,
            session=session,
            first=item.from_,
            last=item.to,
            start_ms=start,
            end_ms=end,
            chapter=item.chapter,
            text=text,
            beats=beats,
            skip_idle=skip,
            keep_idle=keep,
            hold=file.hold if item.hold is None else item.hold,
            dwell=file.dwell if item.dwell is None else item.dwell,
            shots=shots,
            overlays=list[str](file.overlays if item.overlays is None else item.overlays),
        ),
        [],
    )


def _find_waypoint(bundle: Bundle, waypoint_id: str) -> tuple[Session, Any] | None:
    for s in bundle.sessions:
        wp = s.waypoint(waypoint_id)
        if wp is not None:
            return s, wp
    return None


def _shots(
    items: list[ShotItem], session: Session, start: int, end: int
) -> tuple[list[ShotSpec], list[str]]:
    """Resolve each shot's anchor to a time on the recording and check it against the clip."""
    out: list[ShotSpec] = []
    errors: list[str] = []
    previous_end = start
    for n, item in enumerate(items, 1):
        label = f"shot {n} (at {item.at!r})"
        waypoint = session.waypoint(item.at)
        if waypoint is not None:
            anchor = max(0, waypoint.start_ms)
        else:
            hits = find_events(session, item.at)
            inside = [e for e in hits if start <= e.time_ms <= end]
            if not hits:
                errors.append(f"{label}: no such event or waypoint")
                continue
            if not inside:
                errors.append(f"{label}: the event is outside the clip's range ({start}-{end} ms)")
                continue
            if len(inside) > 1:
                errors.append(f"{label}: ambiguous ({len(inside)} events); name one with @action")
                continue
            anchor = inside[0].time_ms
        first = anchor + item.offset
        last = first + item.length
        if first < start or last > end:
            errors.append(
                f"{label}: {first}-{last} ms lies outside the clip's range ({start}-{end} ms)"
            )
            continue
        if first < previous_end:
            errors.append(
                f"{label}: starts at {first} ms, before the previous shot ends ({previous_end} ms)"
                "; shots play in order and do not overlap"
            )
            continue
        previous_end = last
        out.append(
            ShotSpec(start_ms=first, length_ms=item.length, speed=item.slow, hold_ms=item.hold_last)
        )
    return out, errors


def _beats(
    narration: str, session: Session, start: int, end: int
) -> tuple[str, list[Beat], list[str]]:
    """Split the narration at its ``[[event]]`` markers; resolve each to one event in range."""
    parts = BEAT.split(narration)  # text, marker, text, marker, ...
    refs = parts[1::2]
    texts = parts[0::2]
    beats: list[Beat] = []
    errors: list[str] = []
    count = 0
    last_time = -1
    for k, ref in enumerate(refs):
        count += len(words(texts[k]))
        ref = ref.strip()
        event_id, _ = split_event_ref(ref)
        hits = find_events(session, ref)
        inside = [e for e in hits if start <= e.time_ms <= end]
        if not hits:
            errors.append(f"beat [[{ref}]] is not in the timeline")
            continue
        if not inside:
            errors.append(f"beat [[{ref}]] is outside the clip's range ({start}-{end} ms)")
            continue
        if len(inside) > 1:
            actions = sorted({e.action for e in inside})
            errors.append(
                f"beat [[{ref}]] is ambiguous ({len(inside)} events); choose one action: "
                + ", ".join(f"[[{event_id}@{a}]]" for a in actions)
            )
            continue
        event = inside[0]
        if event.time_ms < last_time:
            errors.append(f"beat [[{ref}]] is out of time order")
        last_time = max(last_time, event.time_ms)
        if k + 1 < len(texts) and not words(texts[k + 1]):
            errors.append(f"beat [[{ref}]] has no words after it")
        beats.append(Beat(word=count, event=session.events.index(event)))
    return normalize_text(" ".join(texts)), beats, errors


# ------------------------------------------------------------------------------- projection


class Projection(BaseModel):
    item: int
    label: str
    footage: float | None
    low: float
    high: float


def project(reel: Reel, pad: Pad | None = None) -> list[Projection]:
    """Length of every item without rendering: narration at 2.6 words/s plus pads, against the
    footage at the speed cap (low end) and at recorded pace (high end)."""
    pad = pad or Pad()
    out: list[Projection] = []
    for item in reel.items:
        if isinstance(item, SlideItem):
            seconds = len(item.slide.words) / WORDS_PER_SECOND + pad.total
            out.append(
                Projection(
                    item=item.index,
                    label=f"slide {item.slide.id}",
                    footage=None,
                    low=seconds,
                    high=seconds,
                )
            )
            continue
        ends = []
        for cap in (reel.file.speed_cap, 1.0):
            params = clip_params(item, reel, pad, fades=False).model_copy(update={"cap": cap})
            plan = plan_clip(
                item.start_ms, item.end_ms, _estimate_chunks(item), item.session.events, params
            )
            ends.append(plan.total / FPS)
        out.append(
            Projection(
                item=item.index,
                label=f"clip {item.first} .. {item.last}",
                footage=(
                    sum(x.length_ms for x in item.shots)
                    if item.shots
                    else item.end_ms - item.start_ms
                )
                / 1000,
                low=ends[0],
                high=ends[1],
            )
        )
    return out


def clip_params(item: ClipItem, reel: Reel, pad: Pad, *, fades: bool = True) -> Params:
    """A dip fades every clip in and out; a cross-fade only the reel's first and last item (the
    joins between items are dissolved after rendering)."""
    dip = reel.file.fade_mode == "dip"
    fade_in = fades and (dip or reel.items[0] is item)
    fade_out = fades and (dip or reel.items[-1] is item)
    return Params(
        cap=reel.file.speed_cap,
        lead=pad.lead,
        tail=pad.tail,
        fade_in=reel.file.fade if fade_in else 0.0,
        fade_out=reel.file.fade if fade_out else 0.0,
        shots=item.shots,
        join=reel.file.fade_mode,
        join_fade=reel.file.fade,
        skip_idle=item.skip_idle,
        keep_idle=item.keep_idle,
        hold=item.hold,
        dwell=item.dwell,
        hold_events=[b.event for b in item.beats],
    )


def cuts_of(item: ClipItem) -> list[IdleCut]:
    """The idle cuts the clip will get (from the timeline alone, no render needed)."""
    if item.skip_idle is None or item.shots:
        return []
    return idle_cuts(
        item.session.events, item.start_ms, item.end_ms, item.skip_idle, item.keep_idle
    )


def _estimate_chunks(item: ClipItem) -> list[Chunk]:
    total = len(words(item.text))
    cuts = [0, *(b.word for b in item.beats), total]
    anchors = [item.start_ms, *(item.session.events[b.event].time_ms for b in item.beats)]
    chunks = []
    for k, anchor in enumerate(anchors):
        n = cuts[k + 1] - cuts[k]
        if n > 0:
            chunks.append(Chunk(anchor_ms=anchor, frames=max(1, round(n / WORDS_PER_SECOND * FPS))))
    return chunks


def commits(reel: Reel) -> dict[str, list[str]]:
    """Commit sha -> the demos recorded from it."""
    out: dict[str, list[str]] = {}
    for c in reel.clips:
        out.setdefault(c.bundle.provenance.commit_sha, [])
        if c.bundle.demo not in out[c.bundle.provenance.commit_sha]:
            out[c.bundle.provenance.commit_sha].append(c.bundle.demo)
    return out


def provenance_text(reel: Reel) -> str:
    """ "recorded from build 0123abc (captured 2026-01-02)": never typed by hand."""
    shas = sorted(commits(reel))
    if not shas:
        return ""
    dates = sorted(c.bundle.provenance.captured_at[:10] for c in reel.clips)
    when = dates[-1] if dates[0] == dates[-1] else f"{dates[0]} to {dates[-1]}"
    if len(shas) == 1:
        return f"recorded from build {shas[0][:7]} (captured {when})"
    return f"recorded from builds {', '.join(s[:7] for s in shas)} (captured {when})"


def mixed_commits_note(reel: Reel) -> str | None:
    found = commits(reel)
    if len(found) < 2:
        return None
    detail = "; ".join(f"{sha[:7]}: {', '.join(demos)}" for sha, demos in sorted(found.items()))
    return f"clips come from {len(found)} different commits ({detail}); the author decides"


def format_projection(reel: Reel, rows: list[Projection]) -> list[str]:
    lines = []
    for r in rows:
        footage = f"{r.footage:6.1f}s footage" if r.footage is not None else "      -       "
        lines.append(
            f"  {r.item + 1:>2}. {r.label:<40} {footage}   {r.low:6.1f}s .. {r.high:6.1f}s"
        )
    for item in reel.clips:
        for c in cuts_of(item):
            lines.append(
                f"      idle cut, item {item.index + 1}: {c.from_ms / 1000:.1f}s .. "
                f"{c.to_ms / 1000:.1f}s of the recording ({c.removed_ms / 1000:.1f}s removed)"
            )
    lines.append(
        f"      total{'':<39}{'':<17}{sum(r.low for r in rows):6.1f}s .. {sum(r.high for r in rows):6.1f}s"
    )
    return lines


# ------------------------------------------------------------------------------------ build


class ReelOptions(BaseModel):
    reel: Path
    output: Path = Path("reel.mp4")
    build_dir: Path = Path("build")
    adapter: str = "elevenlabs"
    voice: str | None = None
    model: str | None = None
    recordings: Path | None = None
    align_model: str | None = None
    best: bool = False
    pad: Pad = Pad()
    cache_root: Path | None = None


class ReelItemReport(BaseModel):
    item: int
    id: str
    status: str
    duration: float
    seconds: float


class ReelReport(BaseModel):
    output: Path
    srt: Path
    vtt: Path
    duration: float
    items: list[ReelItemReport]
    index: Path


def _text_of(item: SlideItem | ClipItem) -> str:
    return item.slide.note if isinstance(item, SlideItem) else item.text


def _context(texts: list[str], n: int) -> Context:
    prev = texts[n - 1][-CONTEXT_CHARS:] if n > 0 else None
    nxt = texts[n + 1][:CONTEXT_CHARS] if n + 1 < len(texts) else None
    return Context(previous_text=prev, next_text=nxt)


def build_reel(
    opts: ReelOptions, log: Log = print, adapter: TTSAdapter | None = None
) -> ReelReport:
    """Render the reel. ``adapter`` replaces the configured voice (tests pass a recording fake)."""
    reel, problems = load_reel(opts.reel)
    if reel is None or problems:
        raise DeckError(problems)
    cue_problems: list[Problem] = []
    slide_cues: dict[str, list[ResolvedCue]] = {}
    if reel.deck is not None:
        for item in reel.items:
            if isinstance(item, SlideItem):
                cues, more = load_cues(reel.deck, item.slide)
                slide_cues[item.slide.id] = cues
                cue_problems += more
    if cue_problems:
        raise DeckError(cue_problems)

    cache_root = opts.cache_root or default_cache_root()
    if adapter is None:
        adapter = get_adapter(
            opts.adapter,
            opts.voice,
            opts.model,
            recordings=opts.recordings or opts.reel / "recordings",
            cache_root=cache_root,
            align_model=opts.align_model,
        )
    check_voice = getattr(adapter, "problems", None)
    if check_voice is not None:
        voice_problems = check_voice([_narration_id(i) for i in reel.items])
        if voice_problems:
            raise DeckError(voice_problems)
    note = mixed_commits_note(reel)
    if note:
        log(f"note: {note}")

    narrations = NarrationCache(cache_root / "tts")
    quality = Quality.best() if opts.best else Quality()
    texts = [_text_of(i) for i in reel.items]
    provenance = provenance_text(reel)
    footage = LazyRenderer()
    slides_renderer: Renderer | None = None
    fonts = FontCache(cache_root)
    deck_opts = BuildOptions(deck=opts.reel, pad=opts.pad, best=opts.best)
    font_css = fonts.deck_css(reel.deck) if reel.deck is not None else ""
    clip_cache = opts.build_dir / "cache" / "clips"
    seg_root = opts.build_dir / "cache" / "segments"

    segments: list[Path] = []
    item_segments: list[list[Path]] = []
    audio: list[Path] = []
    caps: list[Caption] = []
    reports: list[ReelItemReport] = []
    index_clips: list[dict[str, Any]] = []
    offset = 0.0
    try:
        for n, item in enumerate(reel.items):
            started = time.monotonic()
            context = _context(texts, n)
            item_id = f"{n + 1:02d}-{item.slide.id if isinstance(item, SlideItem) else 'clip'}"
            if isinstance(item, SlideItem):
                assert reel.deck is not None
                slide = item.slide
                narration, _ = narrations.narrate(adapter, slide.note, slide.id, context)
                deco: dict[str, str] = {}
                if item.chapter:
                    deco["chapter"] = item.chapter
                if provenance and "data-d2v-provenance" in slide.html:
                    deco["provenance"] = provenance
                prev = reel.items[n - 1] if n > 0 else None
                fades = (
                    isinstance(prev, SlideItem) and _fades(prev.slide),
                    _fades(slide),
                )
                if reel.file.fade_mode == "cross":
                    fades = (False, False)  # the joins are dissolved below
                key = segment_key(
                    reel.deck,
                    slide,
                    slide_cues[slide.id],
                    narrations.key(adapter, slide.note, slide.id, context),
                    font_css,
                    fades,
                    deck_opts,
                    deco or None,
                )
                folder = seg_root / key
                if (folder / "meta.json").is_file():
                    meta = SegmentMeta.model_validate_json(
                        (folder / "meta.json").read_text(encoding="utf-8")
                    )
                    status = "cached"
                else:
                    if slides_renderer is None:
                        slides_renderer = Renderer(
                            reel.deck, fonts, browser=footage.get().browser
                        ).__enter__()
                    meta = _render_slide(
                        slides_renderer, slide, slide_cues[slide.id], narration, folder, key,
                        opts.pad, quality, fades, deco or None,
                    )  # fmt: skip
                    status = "rendered"
                _publish(folder, opts.build_dir / item_id)
                item_segments.append([folder / "segment.mp4"])
                audio.append(folder / "audio.wav")
                caps += captions(narration.words, offset + meta.lead)
                duration = meta.duration
            else:
                result, status = _render_clip_item(
                    item, opts, reel, adapter, narrations, context, footage, clip_cache, quality
                )
                _publish_clip(result, opts.build_dir / item_id)
                item_segments.append(list(result.segments))
                audio.append(result.audio)
                caps += captions(
                    [
                        Word(text=w.text, start=w.start + offset, end=w.end + offset)
                        for w in result.words
                    ]
                )
                duration = result.duration
                prov = item.bundle.provenance
                index_clips.append(
                    {
                        "item": n + 1,
                        "bundle": item.bundle.demo,
                        "from": item.first,
                        "to": item.last,
                        "commit_sha": prov.commit_sha,
                        "captured_at": prov.captured_at,
                        "max_speed": result.plan.max_speed,
                        "cuts": [
                            {
                                "from_ms": c.from_ms,
                                "to_ms": c.to_ms,
                                "removed_s": round(c.removed_ms / 1000, 3),
                            }
                            for c in result.plan.cuts
                        ],
                        "start": round(offset, 4),
                        "duration": round(duration, 4),
                    }
                )
            offset += duration
            reports.append(
                ReelItemReport(
                    item=n + 1,
                    id=item_id,
                    status=status,
                    duration=duration,
                    seconds=round(time.monotonic() - started, 2),
                )
            )
            log(f"[{n + 1}/{len(reel.items)}] {item_id}: {status}, {duration:.1f}s")
    finally:
        footage.close()
        if slides_renderer is not None:
            slides_renderer.__exit__(None, None, None)

    if reel.file.fade_mode == "cross" and reel.file.fade > 0:
        _dissolve_joins(
            item_segments, round(reel.file.fade * FPS), opts.build_dir / "cache" / "cross", quality
        )
    segments = [seg for item in item_segments for seg in item]
    concat(segments, audio, opts.output, opts.build_dir / "cache" / "concat")
    srt, vtt = opts.output.with_suffix(".srt"), opts.output.with_suffix(".vtt")
    write_srt(caps, srt)
    write_vtt(caps, vtt)
    index = opts.build_dir / "reel-index.json"
    index.write_text(
        json.dumps(
            {
                "tool": __version__,
                "output": opts.output.name,
                "duration": round(offset, 4),
                "provenance": provenance,
                "mixed_commits": len(commits(reel)) > 1,
                "clips": index_clips,
            },
            indent=1,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    log(f"wrote {opts.output} ({offset:.1f}s), {srt.name}, {vtt.name}")
    return ReelReport(
        output=opts.output, srt=srt, vtt=vtt, duration=offset, items=reports, index=index
    )


def _dissolve_joins(items: list[list[Path]], n: int, work: Path, quality: Quality) -> None:
    """Cross-fade between items: the last frames of each item dissolve into the next item's first
    frame. Lengths do not change; the cached segments are left as they are."""
    for k in range(len(items) - 1):
        last, nxt = items[k][-1], items[k + 1][0]
        key = hashlib.sha256(
            f"{last.resolve()}|{nxt.resolve()}|{n}|{quality}".encode()
        ).hexdigest()[:16]
        out = work / f"{key}.mp4"
        if not out.is_file():
            still = first_frame(nxt, work / f"{key}.png")
            dissolve_tail(last, still, n, out, quality)
        items[k][-1] = out


def _narration_id(item: SlideItem | ClipItem) -> str:
    return item.slide.id if isinstance(item, SlideItem) else item.id


def _render_clip_item(
    item: ClipItem,
    opts: ReelOptions,
    reel: Reel,
    adapter: TTSAdapter,
    narrations: NarrationCache,
    context: Context,
    footage: LazyRenderer,
    clip_cache: Path,
    quality: Quality,
) -> tuple[ClipResult, str]:
    narration, _ = narrations.narrate(adapter, item.text, item.id, context)
    spoken = narration.words
    cuts = [0, *(b.word for b in item.beats), len(spoken)]
    anchors = [item.start_ms, *(item.session.events[b.event].time_ms for b in item.beats)]
    chunks: list[ClipChunk] = []
    for k, anchor in enumerate(anchors):
        mine = spoken[cuts[k] : cuts[k + 1]]
        if not mine:
            continue  # a beat before the first word: the footage before it plays unnarrated
        end = spoken[cuts[k + 1]].start if cuts[k + 1] < len(spoken) else narration.duration
        chunks.append(
            ClipChunk(
                id=f"{item.id}.{k}",
                anchor_ms=anchor,
                audio=narration.audio,
                a0=mine[0].start,
                a1=end,
                words=mine,
            )
        )
    bundle = item.bundle
    size = bundle.recording(item.session).stat().st_size
    clip = ClipInput(
        id=item.id,
        recording=bundle.recording(item.session),
        recording_id=f"{bundle.inputs_digest}:{item.session.recording}:{size}",
        session=item.session,
        start_ms=item.start_ms,
        end_ms=item.end_ms,
        chunks=chunks,
        params=clip_params(item, reel, opts.pad),
        chapter=item.chapter if "chapter" in item.overlays else None,
        overlays=item.overlays,
    )
    result, hit = render_clip_cached(clip, footage, clip_cache, quality)
    return result, "cached" if hit else "rendered"


def _publish_clip(result: ClipResult, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "timeline.json").write_text(
        json.dumps(result.timeline.model_dump(mode="json"), indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
    )
