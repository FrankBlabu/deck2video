"""Narration bundles: a recording per app session plus ``timeline.json`` (schema version 2).

The bundle is the contract with the recorder: ``schemas/narration-bundle.v2.schema.json`` is
the only description of it. It is only ever read, never written. All times are integer
milliseconds on the session's recording (0 = its first frame); boxes and pointers are pixels of
that recording, origin top-left.

``check`` here validates the schema first and then the things a schema cannot say: the recording
exists and is 16:9, every box lies inside the frame, every narration segment is anchored to a
waypoint and event that exist.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict

from deck2video.problems import Problem

SCHEMA_VERSION = 2
TIMELINE = "timeline.json"
FRAME_W, FRAME_H = 1920, 1080


class Box(BaseModel):
    model_config = ConfigDict(frozen=True)

    x: int
    y: int
    width: int
    height: int

    def inside(self, width: int, height: int) -> bool:
        return (
            self.x >= 0
            and self.y >= 0
            and self.x + self.width <= width
            and self.y + self.height <= height
        )


class Pointer(BaseModel):
    model_config = ConfigDict(frozen=True)

    x: int
    y: int


class Element(BaseModel):
    name: str
    role: str
    box: Box


class Waypoint(BaseModel):
    id: str
    title: str
    caption: str
    start_ms: int
    end_ms: int
    elements: list[Element] = []


class Event(BaseModel):
    kind: Literal["dialog", "gesture", "command"]
    id: str
    action: str
    waypoint_id: str | None
    time_ms: int
    box: Box | None
    caption: str
    label: str | None = None
    value: str | None = None
    title: str | None = None
    field_id: str | None = None
    panel_id: str | None = None
    target: str | None = None
    pointer: Pointer | None = None

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.action}"


class NarrationEntry(BaseModel):
    waypoint_id: str
    kind: Literal["waypoint", "beat"]
    at_ms: int
    text: str
    anchor: str | None = None
    event_id: str | None = None


class Segment(BaseModel):
    """One narrated piece of a session: a waypoint's own words or one beat."""

    id: str
    """``<waypoint id>`` or ``<waypoint id>#<n>``; names its cue file and its narration."""
    entry: NarrationEntry
    start_ms: int
    end_ms: int
    """The footage it covers: from its anchor to the next segment's anchor (or the end)."""

    @property
    def text(self) -> str:
        return self.entry.text


class Session(BaseModel):
    index: int
    recording: str
    width: int
    height: int
    origin: Literal["first-frame", "session-start"]
    waypoints: list[Waypoint]
    events: list[Event]
    narration: list[NarrationEntry]

    @property
    def raw_start_ms(self) -> int:
        """Start of the first waypoint as recorded; it may be negative (a waypoint that began
        before the recording did, e.g. ``cold-start``)."""
        return min(w.start_ms for w in self.waypoints)

    @property
    def start_ms(self) -> int:
        """Where footage can start: never before the recording's first frame."""
        return max(0, self.raw_start_ms)

    @property
    def end_ms(self) -> int:
        return max(w.end_ms for w in self.waypoints)

    def waypoint(self, waypoint_id: str) -> Waypoint | None:
        return next((w for w in self.waypoints if w.id == waypoint_id), None)

    def segments(self) -> list[Segment]:
        """The session's narration as segments, in time order (stable for equal times)."""
        order = sorted(range(len(self.narration)), key=lambda i: (self.narration[i].at_ms, i))
        seen: dict[str, int] = {}
        out: list[Segment] = []
        for n, i in enumerate(order):
            entry = self.narration[i]
            count = seen.get(entry.waypoint_id, 0)
            seen[entry.waypoint_id] = count + 1
            seg_id = entry.waypoint_id if count == 0 else f"{entry.waypoint_id}#{count}"
            end = self.narration[order[n + 1]].at_ms if n + 1 < len(order) else self.end_ms
            out.append(Segment(id=seg_id, entry=entry, start_ms=max(0, entry.at_ms), end_ms=end))
        return out


class Provenance(BaseModel):
    commit_sha: str
    dirty: bool
    branch: str
    run_kind: str
    captured_at: str


class Bundle(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    root: Path
    demo: str
    name: str
    provenance: Provenance
    inputs_digest: str
    sessions: list[Session]

    def recording(self, session: Session) -> Path:
        return self.root / session.recording


@cache
def _validator() -> Draft202012Validator:
    resource = files("deck2video").joinpath("schemas/narration-bundle.v2.schema.json")
    if resource.is_file():
        text = resource.read_text(encoding="utf-8")
    else:  # a source checkout: the schema lives at the repository root
        text = (
            Path(__file__).resolve().parents[2] / "schemas" / "narration-bundle.v2.schema.json"
        ).read_text(encoding="utf-8")
    return Draft202012Validator(json.loads(text))


def is_bundle(path: Path) -> bool:
    return (path / TIMELINE).is_file()


def _loc(error_path: Any) -> str:
    return "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in error_path) or "(root)"


def load_bundle(root: Path, *, check_files: bool = True) -> tuple[Bundle | None, list[Problem]]:
    """Read and validate a bundle folder; ``None`` plus every problem found if it is invalid."""
    where = f"{root.name}/{TIMELINE}"
    path = root / TIMELINE
    if not path.is_file():
        return None, [Problem(where=str(root), message=f"no {TIMELINE}: not a narration bundle")]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, [Problem(where=where, message=f"unreadable: {exc}")]
    version = raw.get("schema_version") if isinstance(raw, dict) else None
    if version != SCHEMA_VERSION:
        return None, [
            Problem(
                where=where,
                message=(
                    f"schema_version {version!r} is not supported; "
                    f"this deck2video reads version {SCHEMA_VERSION} only"
                ),
            )
        ]
    schema_problems = [
        Problem(where=where, message=f"{_loc(e.absolute_path)}: {e.message[:200]}")
        for e in sorted(_validator().iter_errors(raw), key=lambda e: list(map(str, e.path)))
    ]
    if schema_problems:
        return None, schema_problems
    bundle = Bundle(
        root=root,
        demo=raw["demo"],
        name=raw["name"],
        provenance=Provenance.model_validate(raw["provenance"]),
        inputs_digest=raw["inputs_digest"],
        sessions=[Session.model_validate(s) for s in raw["sessions"]],
    )
    problems = check_bundle(bundle, check_files=check_files)
    return (None if problems else bundle), problems


def check_bundle(bundle: Bundle, *, check_files: bool = True) -> list[Problem]:
    problems: list[Problem] = []
    name = bundle.root.name
    for s in bundle.sessions:
        here = f"{name}/{TIMELINE} session {s.index}"

        def bad(where: str, message: str, here: str = here) -> None:
            problems.append(Problem(where=f"{here} {where}".rstrip(), message=message))

        if s.origin != "first-frame":
            bad("", f"origin {s.origin!r} is not supported; times must start at the first frame")
        if s.width * 9 != s.height * 16:
            bad("", f"recording is {s.width}x{s.height}; only 16:9 recordings are supported")
        if check_files and not bundle.recording(s).is_file():
            bad("", f"recording {s.recording} is missing")
        if not s.waypoints:
            bad("", "no waypoints")
            continue
        ids = [w.id for w in s.waypoints]
        for w in s.waypoints:
            if w.end_ms < w.start_ms:
                bad(f"waypoint {w.id}", "ends before it starts")
            if ids.count(w.id) > 1:
                bad(f"waypoint {w.id}", "id occurs more than once")
            for el in w.elements:
                if not el.box.inside(s.width, s.height):
                    bad(f"waypoint {w.id} element {el.name!r}", "box is outside the frame")
        events_by_id: dict[str, list[Event]] = {}
        last = -1
        for e in s.events:
            events_by_id.setdefault(e.id, []).append(e)
            if e.time_ms < last:
                bad(f"event {e.ref}", "events are not in time order")
            last = e.time_ms
            if e.box is not None and not e.box.inside(s.width, s.height):
                bad(
                    f"event {e.ref}",
                    f"box {_fmt_box(e.box)} is outside the {s.width}x{s.height} frame",
                )
            if e.pointer is not None and not (
                0 <= e.pointer.x <= s.width and 0 <= e.pointer.y <= s.height
            ):
                bad(f"event {e.ref}", "pointer is outside the frame")
            if e.waypoint_id is not None and e.waypoint_id not in ids:
                bad(f"event {e.ref}", f"waypoint {e.waypoint_id!r} is not in the timeline")
            if not s.raw_start_ms <= e.time_ms <= s.end_ms:
                bad(f"event {e.ref}", "time is outside the session's waypoints")
        for n in s.narration:
            tag = f"narration {n.kind} {n.waypoint_id!r} at {n.at_ms} ms"
            if n.waypoint_id not in ids:
                bad(tag, f"anchor waypoint {n.waypoint_id!r} is not in the timeline")
            if n.kind == "beat":
                if n.event_id is None:
                    bad(tag, "a beat needs an event_id")
                elif n.event_id not in events_by_id:
                    bad(tag, f"anchor event {n.event_id!r} is not in the timeline")
            if not s.raw_start_ms <= n.at_ms <= s.end_ms:
                bad(tag, "anchored outside the session's waypoints")
    return problems


def _fmt_box(b: Box) -> str:
    return f"({b.x}, {b.y}, {b.width}x{b.height})"


# ---------------------------------------------------------------------------------- targets


class TargetError(ValueError):
    pass


def split_event_ref(ref: str) -> tuple[str, str | None]:
    """``dialog:x@opened`` -> (``dialog:x``, ``opened``); no ``@`` -> (ref, None)."""
    if "@" in ref:
        event_id, _, action = ref.rpartition("@")
        return event_id, action
    return ref, None


def find_events(session: Session, ref: str) -> list[Event]:
    event_id, action = split_event_ref(ref)
    return [
        e for e in session.events if e.id == event_id and (action is None or e.action == action)
    ]


def resolve_event(session: Session, ref: str) -> Event:
    """The one event ``ref`` names (``<id>`` or ``<id>@<action>``), else a :class:`TargetError`."""
    hits = find_events(session, ref)
    if not hits:
        raise TargetError(f"event {ref!r} is not in the timeline")
    if len(hits) > 1:
        actions = sorted({e.action for e in hits})
        if len(actions) > 1 or split_event_ref(ref)[1] is None:
            raise TargetError(
                f"event {ref!r} is ambiguous ({len(hits)} events); choose one action: "
                + ", ".join(f"{split_event_ref(ref)[0]}@{a}" for a in actions)
            )
        raise TargetError(f"event {ref!r} is ambiguous: {len(hits)} events have this id and action")
    return hits[0]


def resolve_element(session: Session, target: str) -> tuple[Waypoint, Element]:
    """``<display name>@<waypoint id>``: the last ``@`` separates the waypoint."""
    if "@" not in target:
        raise TargetError(f"element target {target!r} must be <display name>@<waypoint id>")
    name, _, waypoint_id = target.rpartition("@")
    wp = session.waypoint(waypoint_id)
    if wp is None:
        raise TargetError(f"waypoint {waypoint_id!r} is not in the timeline")
    hits = [e for e in wp.elements if e.name == name]
    if not hits:
        raise TargetError(f"waypoint {waypoint_id!r} has no element {name!r}")
    if len(hits) > 1:
        raise TargetError(f"waypoint {waypoint_id!r} has {len(hits)} elements named {name!r}")
    return wp, hits[0]


def resolve_target(session: Session, target: str) -> tuple[Box, Event | None]:
    """The static box a cue target names, in recording pixels (and its event, if any)."""
    if target.startswith("event:"):
        event = resolve_event(session, target[len("event:") :])
        if event.box is None:
            raise TargetError(f"event {event.ref!r} has no box (null in the timeline)")
        return event.box, event
    if target.startswith("element:"):
        _, element = resolve_element(session, target[len("element:") :])
        return element.box, None
    raise TargetError(f"target {target!r} must be event:<event id> or element:<name>@<waypoint id>")


def iter_events(session: Session, start_ms: int, end_ms: int) -> Iterator[Event]:
    """Events with ``start_ms <= time < end_ms`` (the end itself belongs to the next piece)."""
    for e in session.events:
        if start_ms <= e.time_ms < end_ms:
            yield e
