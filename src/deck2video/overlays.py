"""What the viewer is shown for each event, as pure functions of the output frame.

* a **synthetic cursor** travels to every click position (``pointer``) and is at that position
  on the event's output frame; it fades out when nothing happens for a while;
* a **committed dialog field** gets an outline and a label chip (``Method: Gauss``) from its
  commit until the end of its group's hold;
* an event with neither pointer nor commit shows its ``caption`` as a chip;
* the **time-lapse marker** ("4×") is shown while footage plays faster than the threshold.

Coordinates are output pixels (1920x1080); recording pixels are scaled by ``1920 / width``.
Nothing is invented: every shape comes from an event of the timeline.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Literal

from pydantic import BaseModel

from deck2video.bundle import FRAME_W, Event
from deck2video.clock import FPS
from deck2video.retime import Plan

OVERLAY_KINDS = ("cursor", "fields", "captions", "speed", "idle", "chapter")
"""What can be drawn over footage; a clip may switch any of them off."""
TRAVEL = round(0.4 * FPS)
"""Frames the cursor needs to arrive at a click."""
LINGER = round(0.3 * FPS)
"""Frames the cursor stays (fading) after its hold."""


class CursorState(BaseModel):
    x: float
    y: float
    alpha: float


class Item(BaseModel):
    kind: Literal["outline", "chip"]
    event: str
    box: tuple[float, float, float, float]
    """Outline: the event's box. Chip: the box it labels."""
    text: str | None = None
    place: Literal["above", "below", "bottom"] = "above"


class FrameOverlays(BaseModel):
    cursor: CursorState | None = None
    items: list[Item] = []
    timelapse: str | None = None
    idle: str | None = None
    """The "⏭ 81 s" chip at an idle cut."""

    @property
    def empty(self) -> bool:
        return (
            self.cursor is None and not self.items and self.timelapse is None and self.idle is None
        )


class _Stop(BaseModel):
    start: int
    """First frame of the travel (never before the previous stop's arrival)."""
    arrive: int
    leave: int
    x: float
    y: float


def _smooth(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def _ref(e: Event) -> str:
    """``<id>@<action>``, plus ``#<field id>`` for a field commit (a dialog has many)."""
    return f"{e.ref}#{e.field_id}" if e.field_id else e.ref


def speed_label(speed: float) -> str:
    return f"{speed:.0f}×" if abs(speed - round(speed)) < 0.05 else f"{speed:.1f}×"


class OverlayTrack:
    def __init__(
        self,
        plan: Plan,
        events: list[Event],
        width: int,
        kinds: Collection[str] = OVERLAY_KINDS,
    ) -> None:
        self.plan = plan
        self.kinds = frozenset(kinds)
        self.k = FRAME_W / width
        self._spans = plan.spans
        self._items: list[tuple[int, int, Item]] = []
        self._stops: list[_Stop] = []
        for i in sorted(plan.event_frames):
            e = events[i]
            start, end = plan.event_frames[i], plan.hold_ends[i]
            committed = e.kind == "dialog" and e.action == "committed" and e.box is not None
            if committed and "fields" in self.kinds:
                box = self._box(e)
                text = ": ".join(t for t in (e.label, e.value) if t) or e.caption
                self._items.append((start, end, Item(kind="outline", event=_ref(e), box=box)))
                self._items.append(
                    (start, end, Item(kind="chip", event=_ref(e), box=box, text=text))
                )
            elif not committed and "captions" in self.kinds and e.pointer is None and e.caption:
                box = self._box(e) if e.box is not None else (0.0, 0.0, 0.0, 0.0)
                self._items.append(
                    (
                        start,
                        end,
                        Item(kind="chip", event=_ref(e), box=box, text=e.caption, place="bottom"),
                    )
                )
            if "cursor" in self.kinds and e.pointer is not None:
                self._stops.append(
                    _Stop(
                        start=start - TRAVEL,
                        arrive=start,
                        leave=end,
                        x=round(e.pointer.x * self.k, 2),
                        y=round(e.pointer.y * self.k, 2),
                    )
                )
        self._stops.sort(key=lambda s: s.arrive)
        for n, stop in enumerate(self._stops):
            if n:
                stop.start = max(stop.start, self._stops[n - 1].arrive)

    def _box(self, e: Event) -> tuple[float, float, float, float]:
        assert e.box is not None
        k = self.k
        return (
            round(e.box.x * k, 2),
            round(e.box.y * k, 2),
            round(e.box.width * k, 2),
            round(e.box.height * k, 2),
        )

    def cursor_at(self, i: int) -> CursorState | None:
        """Position and opacity of the cursor on output frame ``i`` (``None`` = hidden)."""
        current: int | None = None
        for n, stop in enumerate(self._stops):
            if stop.start <= i:
                current = n
        if current is None:
            return None
        stop = self._stops[current]
        if i > stop.leave + LINGER:
            return None
        alpha = 1.0 if i <= stop.leave else 1 - (i - stop.leave) / LINGER
        if i >= stop.arrive:
            return CursorState(x=stop.x, y=stop.y, alpha=round(alpha, 4))
        prev = self._stops[current - 1] if current > 0 else None
        progress = _smooth((i - stop.start) / max(1, stop.arrive - stop.start))
        if prev is not None and prev.leave + LINGER >= stop.start:
            x = prev.x + (stop.x - prev.x) * progress
            y = prev.y + (stop.y - prev.y) * progress
            return CursorState(x=round(x, 2), y=round(y, 2), alpha=1.0)
        # appearing out of nothing: no travel, fade in
        return CursorState(x=stop.x, y=stop.y, alpha=round(progress, 4))

    def at(self, i: int, speed: float) -> FrameOverlays:
        items = [item for a, b, item in self._items if a <= i < b]
        shown = "speed" in self.kinds and speed > self.plan.params.timelapse_above
        return FrameOverlays(
            cursor=self.cursor_at(i),
            items=items,
            timelapse=speed_label(speed) if shown else None,
            idle=self.plan.idle_label(i) if "idle" in self.kinds else None,
        )
