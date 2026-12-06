"""Retiming: footage is the recording, the timeline is the script.

A pure, deterministic function from (footage range, narration chunks, events) to a *plan*:
a list of spans, each either ``play`` (source footage at a constant speed) or ``hold`` (one
frozen source frame). Nothing here touches a file, a clock or a browser.

Rules (the decisions the issue left open, recorded in the README):

* **Anchor, then hold.** The footage is cut into *pieces* at the narration anchors. Piece *k*
  starts on the first word of chunk *k* and plays its action at recorded pace; if the chunk is
  longer, the last frame is held until the chunk ends.
* **Speed-up.** If the footage is longer than the chunk it plays faster, up to ``cap`` (default
  4×). If it is still longer, silence follows the chunk until the piece ends. Footage is never
  cut and never plays backwards.
* **Unnarrated footage** (before the first anchor, or in a clip without words) plays at
  ``footage / 2 s`` clamped to ``1..cap``: a 200 ms dialog fill stays readable, a 20 s
  recompute becomes a short wait.
* **Dwell.** Under ``hold="all"`` every event is held for ``dwell`` seconds (consecutive field
  commits of one dialog share one hold, before the next event), so each action is visible however
  fast the footage runs. Under ``hold="beats"`` only the events in ``hold_events`` (the ones the
  narration names) are held; ``"none"`` holds no event. An unheld event keeps its cursor and chip,
  shown for ``dwell`` seconds while the footage plays on.
* **Time-lapse marker** above ``timelapse_above`` (1.5×).
* **Lead and tail** are holds of the first and last frame (``Pad``).

Frame arithmetic is integer: boundaries are rounded cumulatively, so no frame is gained or lost
and an anchor lands exactly on its frame.
"""

from __future__ import annotations

import itertools
from typing import Literal

from pydantic import BaseModel, Field

from deck2video.bundle import Event
from deck2video.clock import FPS

SOURCE_FRAME_MS = 40
"""One frame of a 25 fps recording: the last holdable frame lies this far before the end."""
SETTLE_MS = 150
"""A dwell hold freezes the footage this long after the event, so its effect is on screen."""
UNNARRATED_TARGET = 2.0
GROUP_EXTRA = 0.3
"""Extra dwell (s) for each further field commit in a grouped hold."""


class ShotSpec(BaseModel):
    """One shot of a cut clip: a stretch of the recording at constant speed, at most 1x."""

    start_ms: int
    length_ms: int
    """Footage the shot covers."""
    speed: float = Field(default=1.0, gt=0, le=1)
    hold_ms: int = Field(default=0, ge=0)
    """Milliseconds the shot's last frame is held after it."""

    @property
    def frames(self) -> int:
        return max(1, round(self.length_ms * FPS / 1000 / self.speed))


class Params(BaseModel):
    cap: float = Field(default=4.0, ge=1, le=16)
    timelapse_above: float = 1.5
    dwell: float = 0.7
    hold: Literal["all", "beats", "none"] = "all"
    """Which events freeze the picture: every one, only ``hold_events``, or none."""
    hold_events: list[int] = []
    """Event indices the narration names (the holds under ``hold="beats"``)."""
    lead: float = 0.3
    tail: float = 0.9
    fade_in: float = 0.0
    fade_out: float = 0.0
    """Dips to black at the start and end of the clip, in seconds (0 = none)."""
    skip_idle: float | None = None
    """Cut stretches without an event longer than this many seconds (``None`` = keep all)."""
    keep_idle: float = 1.0
    """Seconds kept on each side of an idle cut."""
    shots: list[ShotSpec] = []
    """Cut shots (a reel clip's ``shots``): when set, they replace the retime. The footage is
    cut, never sped up, and ``cap``, ``skip_idle`` and ``hold`` do not apply."""
    join: Literal["dip", "cross"] = "dip"
    """How shots are joined: a dip through black or a dissolve."""
    join_fade: float = 0.3
    """Seconds a join lasts."""


CUT_DIP = 0.25
"""Length (s) of the dip through black at an idle cut."""
CUT_CHIP = 1.5
"""How long (s) the "removed" chip stays."""


class IdleCut(BaseModel):
    """A stretch of footage with no event, removed openly (a dip and a chip show the join)."""

    from_ms: int
    """First removed source time (after the kept margin)."""
    to_ms: int
    """First source time played again (before the kept margin)."""
    frame: int = -1
    """Output frame of the join (the first frame after the cut); -1 in :func:`idle_cuts`."""

    @property
    def removed_ms(self) -> int:
        return self.to_ms - self.from_ms

    @property
    def label(self) -> str:
        return f"⏭ {self.removed_ms / 1000:.0f} s"


class Chunk(BaseModel):
    """One narrated stretch: its anchor on the footage and its length in frames."""

    anchor_ms: int
    frames: int


class HoldPoint(BaseModel):
    """A dwell hold for one event, or for a group of consecutive field commits."""

    members: list[int]
    """Indices into the session's events."""
    trigger_ms: int
    """Time of the last member."""
    frames: int


class Span(BaseModel):
    role: Literal["lead", "piece", "tail"]
    kind: Literal["play", "hold"]
    frames: int
    src_ms: float
    """First frame's time on the recording."""
    speed: float = 1.0
    piece: int = -1
    """Index of the chunk's piece (-1 for lead/tail and unnarrated footage)."""
    start: int = 0
    """Output frame of the span's first frame."""
    mix: int = 0
    """The span's last ``mix`` frames dissolve into the frame at ``mix_src_ms`` (a cross join)."""
    mix_src_ms: float = 0.0

    def src_at(self, offset: int) -> float:
        if self.kind == "hold":
            return self.src_ms
        return self.src_ms + offset * self.speed * 1000 / FPS


class PieceInfo(BaseModel):
    start: int
    frames: int
    speed: float
    src_start_ms: int
    src_end_ms: int
    chunk_frames: int | None
    """Narration length, ``None`` for unnarrated footage."""
    held_frames: int
    """Frames of dwell holds and of the trailing hold."""

    @property
    def silence_frames(self) -> int:
        return max(0, self.frames - self.chunk_frames) if self.chunk_frames is not None else 0


class Plan(BaseModel):
    fps: int = FPS
    total: int
    spans: list[Span]
    pieces: list[PieceInfo]
    event_frames: dict[int, int]
    """Output frame at which each event (by index) plays."""
    hold_ends: dict[int, int]
    """Output frame after the dwell hold of each event's group."""
    params: Params
    cuts: list[IdleCut] = []
    joins: list[int] = []
    """Output frame of each join between shots."""

    def frame_src(self) -> list[tuple[float, Literal["play", "hold"], float]]:
        """Per output frame: source time (ms), mode and speed."""
        out: list[tuple[float, Literal["play", "hold"], float]] = []
        for s in self.spans:
            for j in range(s.frames):
                out.append((round(s.src_at(j), 3), s.kind, s.speed if s.kind == "play" else 0.0))
        return out

    def black(self, i: int) -> float:
        """Share of black at frame ``i`` (the dip at the clip's ends)."""
        a = round(self.params.fade_in * self.fps)
        b = round(self.params.fade_out * self.fps)
        black = 0.0
        if a and i < a:
            black = max(black, 1 - i / a)
        if b and i >= self.total - b:
            black = max(black, (i - (self.total - b) + 1) / b)
        half = max(1, round(CUT_DIP * self.fps / 2))
        for cut in self.cuts:
            if abs(i - cut.frame) < half:
                black = max(black, 1 - abs(i - cut.frame) / half)
        if self.params.join == "dip" and self.params.join_fade > 0:
            half = max(1, round(self.params.join_fade * self.fps / 2))
            for join in self.joins:
                if abs(i - join) < half:
                    black = max(black, 1 - abs(i - join) / half)
        return round(min(1.0, black), 4)

    def idle_label(self, i: int) -> str | None:
        """The "⏭ 81 s" chip text while the join of a cut is on screen."""
        half = max(1, round(CUT_DIP * self.fps / 2))
        for cut in self.cuts:
            if cut.frame - half <= i < cut.frame - half + round(CUT_CHIP * self.fps):
                return cut.label
        return None

    @property
    def max_speed(self) -> float:
        speeds = [s.speed for s in self.spans if s.kind == "play"]
        return max(speeds, default=1.0)


def hold_points(events: list[Event], indices: list[int], params: Params) -> list[HoldPoint]:
    """Dwell holds for ``indices`` (event indices in time order); commits of one dialog group."""
    out: list[HoldPoint] = []
    group: list[int] = []

    def flush() -> None:
        if not group:
            return
        extra = GROUP_EXTRA * (len(group) - 1)
        out.append(
            HoldPoint(
                members=list(group),
                trigger_ms=events[group[-1]].time_ms,
                frames=max(1, round((params.dwell + extra) * FPS)),
            )
        )
        group.clear()

    for i in indices:
        e = events[i]
        committed = e.kind == "dialog" and e.action == "committed"
        if group and not (committed and events[group[0]].id == e.id):
            flush()
        group.append(i)
        if not committed:
            flush()
    flush()
    return out


class _Piece(BaseModel):
    a: int
    b: int
    chunk: int | None
    holds: list[HoldPoint]
    events: list[int]
    """Every event of the piece, held or not."""


def _hold_src(point: HoldPoint, a: int, b: int) -> int:
    last = max(a, b - SOURCE_FRAME_MS)
    return min(point.trigger_ms + SETTLE_MS, last)


def idle_cuts(
    events: list[Event], start_ms: int, end_ms: int, skip_s: float, keep_s: float
) -> list[IdleCut]:
    """Stretches of ``[start_ms, end_ms]`` with no event for longer than ``skip_s``.

    The clip's start and end bound a stretch. Each is reduced to ``keep_s`` at its start plus
    ``keep_s`` at its end; an event is never inside a cut, so every anchor still resolves.
    """
    keep = round(keep_s * 1000)
    times = sorted(e.time_ms for e in events if start_ms <= e.time_ms <= end_ms)
    marks = [start_ms, *times, end_ms]
    cuts: list[IdleCut] = []
    for a, b in itertools.pairwise(marks):
        if (b - a) / 1000 > skip_s and b - a - 2 * keep > 0:
            cuts.append(IdleCut(from_ms=a + keep, to_ms=b - keep))
    return cuts


def plan_clip(
    start_ms: int,
    end_ms: int,
    chunks: list[Chunk],
    events: list[Event],
    params: Params | None = None,
) -> Plan:
    """Plan the output for footage ``[start_ms, end_ms]``; ``events`` are the session's events.

    Idle cuts (``params.skip_idle``) are a filter on the footage before the retime: the plan is
    made on the footage with the cuts closed up, then each play span is split at its cut and
    mapped back to recording time.
    """
    params = params or Params()
    if params.shots:
        return plan_shots(chunks, events, params)
    if params.skip_idle is None:
        return _plan(start_ms, end_ms, chunks, events, params)
    cuts = idle_cuts(events, start_ms, end_ms, params.skip_idle, params.keep_idle)
    if not cuts:
        return _plan(start_ms, end_ms, chunks, events, params)

    def closed(x: int) -> int:
        return x - sum(min(c.removed_ms, max(0, x - c.from_ms)) for c in cuts)

    virtual = _plan(
        closed(start_ms),
        closed(end_ms),
        [Chunk(anchor_ms=closed(c.anchor_ms), frames=c.frames) for c in chunks],
        [e.model_copy(update={"time_ms": closed(e.time_ms)}) for e in events],
        params,
    )
    joins = [closed(c.from_ms) for c in cuts]  # virtual time of each join
    vsrc = [s for s, _, _ in virtual.frame_src()]
    frames = []
    for c, j in zip(cuts, joins, strict=True):
        frame = next((i for i, v in enumerate(vsrc) if v >= j), None)
        if frame is not None and frame > 0:
            frames.append((frame, c))

    def shift(frame: int) -> float:
        return float(sum(c.removed_ms for f, c in frames if f <= frame))

    spans: list[Span] = []
    for sp in virtual.spans:
        cut_at = [f for f, _ in frames if sp.start < f < sp.start + sp.frames]
        bounds = [sp.start, *cut_at, sp.start + sp.frames]
        for a, b in itertools.pairwise(bounds):
            spans.append(
                sp.model_copy(
                    update={
                        "start": a,
                        "frames": b - a,
                        "src_ms": round(sp.src_at(a - sp.start) + shift(a), 3),
                    }
                )
            )
    pieces = [
        p.model_copy(
            update={
                "src_start_ms": round(p.src_start_ms + shift(p.start)),
                "src_end_ms": round(p.src_end_ms + shift(p.start + p.frames - 1)),
            }
        )
        for p in virtual.pieces
    ]
    return virtual.model_copy(
        update={
            "spans": spans,
            "pieces": pieces,
            "cuts": [c.model_copy(update={"frame": f}) for f, c in frames],
        }
    )


def plan_shots(chunks: list[Chunk], events: list[Event], params: Params) -> Plan:
    """Plan a clip of cut shots: they play in order, joined by the clip's transition.

    Footage is never sped up. A narration chunk starts on the frame where its anchor event plays
    (or on the next shot's first frame when the anchor lies in a cut), but never before the
    previous chunk has ended; if the words outlast the shots the last frame is held.
    """
    shots = params.shots
    chunks = sorted(chunks, key=lambda c: c.anchor_ms)
    spans: list[Span] = []
    cursor = 0

    def emit(span: Span) -> Span:
        nonlocal cursor
        span.start = cursor
        spans.append(span)
        cursor += span.frames
        return span

    lead = round(params.lead * FPS)
    if lead > 0:
        emit(Span(role="lead", kind="hold", frames=lead, src_ms=shots[0].start_ms))
    windows: list[tuple[ShotSpec, Span]] = []
    joins: list[int] = []
    mix = round(params.join_fade * FPS) if params.join == "cross" else 0
    for k, shot in enumerate(shots):
        if k:
            joins.append(cursor)
        play = emit(
            Span(
                role="piece",
                kind="play",
                frames=shot.frames,
                src_ms=shot.start_ms,
                speed=shot.speed,
            )
        )
        windows.append((shot, play))
        last = play
        if shot.hold_ms:
            last = emit(
                Span(
                    role="piece",
                    kind="hold",
                    frames=max(1, round(shot.hold_ms * FPS / 1000)),
                    src_ms=_last_src([play], 0),
                )
            )
        if mix and k + 1 < len(shots):
            last.mix = min(mix, last.frames)
            last.mix_src_ms = shots[k + 1].start_ms

    def frame_of(t: int) -> int | None:
        for shot, play in windows:
            if shot.start_ms <= t < shot.start_ms + shot.length_ms:
                return play.start + int((t - shot.start_ms) * FPS / (1000 * shot.speed))
        return None

    def first_frame_after(t: int) -> int | None:
        return next((p.start for s, p in windows if s.start_ms >= t), None)

    pieces: list[PieceInfo] = []
    ends = 0
    for c in chunks:
        at = frame_of(c.anchor_ms)
        if at is None:
            at = first_frame_after(c.anchor_ms)
        start = max(lead if at is None else at, ends)
        ends = start + c.frames
        pieces.append(
            PieceInfo(
                start=start,
                frames=c.frames,
                speed=1.0,
                src_start_ms=c.anchor_ms,
                src_end_ms=c.anchor_ms,
                chunk_frames=c.frames,
                held_frames=0,
            )
        )
    last_src = _last_src(spans, shots[0].start_ms)
    if ends > cursor:
        emit(Span(role="piece", kind="hold", frames=ends - cursor, src_ms=last_src))
    emit(Span(role="tail", kind="hold", frames=round(params.tail * FPS), src_ms=last_src))

    event_frames: dict[int, int] = {}
    hold_ends: dict[int, int] = {}
    shown = max(1, round(params.dwell * FPS))
    for i, e in enumerate(events):
        f = frame_of(e.time_ms)
        if f is not None:
            event_frames[i] = f
            hold_ends[i] = f + shown
    return Plan(
        total=cursor,
        spans=[s for s in spans if s.frames > 0],
        pieces=pieces,
        event_frames=event_frames,
        hold_ends=hold_ends,
        params=params,
        joins=joins,
    )


def _plan(
    start_ms: int,
    end_ms: int,
    chunks: list[Chunk],
    events: list[Event],
    params: Params,
) -> Plan:
    if end_ms < start_ms:
        raise ValueError("the footage ends before it starts")
    order = sorted(range(len(chunks)), key=lambda k: (chunks[k].anchor_ms, k))
    chunks = [chunks[k] for k in order]
    anchors = [min(max(c.anchor_ms, start_ms), end_ms) for c in chunks]
    bounds: list[tuple[int, int, int | None]] = []
    if not chunks:
        bounds.append((start_ms, end_ms, None))
    else:
        if anchors[0] > start_ms:
            bounds.append((start_ms, anchors[0], None))
        for k, a in enumerate(anchors):
            b = anchors[k + 1] if k + 1 < len(anchors) else end_ms
            bounds.append((a, b, k))
    in_range = [i for i, e in enumerate(events) if start_ms <= e.time_ms <= end_ms]
    pieces: list[_Piece] = []
    for n, (a, b, chunk) in enumerate(bounds):
        last = n == len(bounds) - 1
        mine = [
            i for i in in_range if a <= events[i].time_ms < b or (last and events[i].time_ms == b)
        ]
        held = {
            "all": mine,
            "beats": [i for i in mine if i in set(params.hold_events)],
            "none": [],
        }[params.hold]
        pieces.append(
            _Piece(a=a, b=b, chunk=chunk, holds=hold_points(events, held, params), events=mine)
        )

    spans: list[Span] = []
    infos: list[PieceInfo] = []
    event_frames: dict[int, int] = {}
    hold_ends: dict[int, int] = {}
    cursor = 0

    def emit(span: Span) -> None:
        nonlocal cursor
        if span.frames <= 0:
            return
        span.start = cursor
        spans.append(span)
        cursor += span.frames

    last_src = max(start_ms, end_ms - SOURCE_FRAME_MS)
    emit(
        Span(
            role="lead",
            kind="hold",
            frames=round(params.lead * FPS),
            src_ms=min(start_ms, last_src),
        )
    )
    for n, p in enumerate(pieces):
        target = chunks[p.chunk].frames if p.chunk is not None else None
        first = cursor
        info, piece_spans, pairs = _plan_piece(
            p, target, params, cursor, n if p.chunk is not None else -1
        )
        for s in piece_spans:
            emit(s)
        assert cursor - first == info.frames
        info.start = first
        infos.append(info)
        _record_events(p, piece_spans, pairs, events, event_frames, hold_ends, params)
    emit(
        Span(
            role="tail",
            kind="hold",
            frames=round(params.tail * FPS),
            src_ms=_last_src(spans, last_src),
        )
    )
    return Plan(
        total=cursor,
        spans=spans,
        pieces=infos,
        event_frames=event_frames,
        hold_ends=hold_ends,
        params=params,
    )


def _last_src(spans: list[Span], default: float) -> float:
    """Source time of the last planned frame (what a trailing hold freezes)."""
    if not spans:
        return default
    last = spans[-1]
    return last.src_at(last.frames - 1) if last.kind == "play" else last.src_ms


def _plan_piece(
    p: _Piece, target: int | None, params: Params, start: int, index: int
) -> tuple[PieceInfo, list[Span], list[tuple[HoldPoint, Span]]]:
    fps_ms = FPS / 1000
    footage = p.b - p.a
    dwell = sum(h.frames for h in p.holds)
    natural = footage * fps_ms
    if target is None:
        speed = min(params.cap, max(1.0, footage / 1000 / UNNARRATED_TARGET))
    else:
        room = target - dwell
        if round(natural) <= room:
            speed = 1.0
        elif room > 0 and natural / params.cap <= room:
            speed = natural / room
        else:
            speed = params.cap
    marks = [(_hold_src(h, p.a, p.b) - p.a, h) for h in p.holds]

    def boundary(x: float) -> int:
        return round(x * fps_ms / speed)

    spans: list[Span] = []
    pairs: list[tuple[HoldPoint, Span]] = []
    prev_x = 0
    for x, h in [*marks, (footage, None)]:
        frames = boundary(x) - boundary(prev_x)
        if frames > 0:
            spans.append(
                Span(
                    role="piece",
                    kind="play",
                    frames=frames,
                    src_ms=p.a + prev_x,
                    speed=speed,
                    piece=index,
                )
            )
        if h is not None:
            hold = Span(role="piece", kind="hold", frames=h.frames, src_ms=p.a + x, piece=index)
            spans.append(hold)
            pairs.append((h, hold))
        prev_x = x
    used = sum(s.frames for s in spans)
    trailing = 0
    if target is not None and used < target:
        trailing = target - used
        spans.append(
            Span(
                role="piece",
                kind="hold",
                frames=trailing,
                src_ms=_last_src(spans, p.a),
                piece=index,
            )
        )
    frames = used + trailing
    held = dwell + trailing
    return (
        PieceInfo(
            start=start,
            frames=frames,
            speed=round(speed, 6),
            src_start_ms=p.a,
            src_end_ms=p.b,
            chunk_frames=target,
            held_frames=held,
        ),
        spans,
        pairs,
    )


def _record_events(
    p: _Piece,
    spans: list[Span],
    hold_spans: list[tuple[HoldPoint, Span]],
    events: list[Event],
    event_frames: dict[int, int],
    hold_ends: dict[int, int],
    params: Params,
) -> None:
    """Output frame at which each event of the piece plays, and where its hold ends.

    An unheld event is shown for ``dwell`` seconds from its frame, while the footage plays on."""
    plays = [s for s in spans if s.kind == "play"]
    for point, span in hold_spans:
        for i in point.members:
            hold_ends[i] = span.start + span.frames
    owner = {i: point for point in p.holds for i in point.members}
    shown = max(1, round(params.dwell * FPS))
    for i in p.events:
        own = owner.get(i)
        event_frames[i] = _frame_of(events[i].time_ms, plays, hold_spans, own)
        if own is None:
            hold_ends[i] = event_frames[i] + shown


def _frame_of(
    t: int,
    plays: list[Span],
    hold_spans: list[tuple[HoldPoint, Span]],
    own: HoldPoint | None,
) -> int:
    # the play frame whose source time reaches t, else the start of the hold that covers it
    for s in plays:
        end = s.src_ms + s.frames * s.speed * 1000 / FPS
        if s.src_ms <= t < end:
            return s.start + int((t - s.src_ms) * FPS / (1000 * s.speed))
    for point, span in hold_spans:
        if point is own:
            return span.start
    if plays:
        return plays[-1].start + plays[-1].frames
    return hold_spans[0][1].start if hold_spans else 0
