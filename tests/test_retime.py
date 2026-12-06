"""The retiming function: monotone, anchored, holds cover deficits, the speed cap holds."""

from __future__ import annotations

import itertools

import pytest

from deck2video.bundle import Box, Event, Pointer
from deck2video.clock import FPS
from deck2video.retime import Chunk, Params, Plan, hold_points, idle_cuts, plan_clip


def event(
    t: int, action: str = "clicked", *, id: str = "gesture:g", kind: str = "gesture"
) -> Event:
    return Event(
        kind=kind,  # type: ignore[arg-type]
        id=id,
        action=action,
        waypoint_id="wp",
        time_ms=t,
        box=Box(x=10, y=10, width=50, height=20),
        caption="c",
        pointer=Pointer(x=20, y=20),
    )


def frames(seconds: float) -> int:
    return round(seconds * FPS)


def check_invariants(plan: Plan, cap: float) -> None:
    src = [s for s, _, _ in plan.frame_src()]
    assert len(src) == plan.total
    assert all(b >= a for a, b in itertools.pairwise(src)), "footage plays backwards"
    for s in plan.spans:
        assert s.frames > 0
        if s.kind == "play":
            assert 1.0 <= s.speed <= cap + 1e-9
    assert plan.spans[0].start == 0
    for a, b in itertools.pairwise(plan.spans):
        assert b.start == a.start + a.frames


def test_narration_longer_than_footage_holds_the_last_frame() -> None:
    plan = plan_clip(0, 2000, [Chunk(anchor_ms=0, frames=frames(5))], [], Params())
    check_invariants(plan, 4)
    piece = plan.pieces[0]
    assert piece.speed == 1.0
    assert piece.frames == frames(5)
    assert piece.held_frames == frames(5) - frames(2)
    assert plan.total == frames(0.3) + frames(5) + frames(0.9)


def test_footage_longer_than_narration_speeds_up_to_fit() -> None:
    plan = plan_clip(0, 20000, [Chunk(anchor_ms=0, frames=frames(10))], [], Params())
    check_invariants(plan, 4)
    piece = plan.pieces[0]
    assert piece.speed == pytest.approx(2.0, rel=1e-3)
    assert piece.frames == frames(10)
    assert piece.silence_frames == 0


def test_speed_cap_is_never_exceeded_and_silence_follows() -> None:
    plan = plan_clip(0, 40000, [Chunk(anchor_ms=0, frames=frames(2))], [], Params(cap=4))
    check_invariants(plan, 4)
    piece = plan.pieces[0]
    assert piece.speed == 4.0
    assert piece.frames == frames(10)
    assert piece.silence_frames == frames(8)  # the footage outlasts the words, never cut


@pytest.mark.parametrize("footage_s", [0.0, 0.2, 1.0, 3.0, 9.0, 30.0, 120.0])
@pytest.mark.parametrize("narration_s", [0.5, 3.0, 12.0])
def test_holds_cover_every_narration_deficit(footage_s: float, narration_s: float) -> None:
    plan = plan_clip(
        1000,
        1000 + round(footage_s * 1000),
        [Chunk(anchor_ms=1000, frames=frames(narration_s))],
        [],
    )
    check_invariants(plan, 4)
    assert plan.pieces[0].frames >= frames(narration_s)


def test_pieces_start_on_their_anchor_within_a_frame() -> None:
    chunks = [Chunk(anchor_ms=0, frames=frames(3)), Chunk(anchor_ms=5000, frames=frames(2))]
    plan = plan_clip(0, 9000, chunks, [])
    check_invariants(plan, 4)
    src = plan.frame_src()
    for info, chunk in zip(plan.pieces, chunks, strict=True):
        assert abs(src[info.start][0] - chunk.anchor_ms) <= 1000 / FPS
    assert plan.pieces[1].start == plan.pieces[0].start + plan.pieces[0].frames


def test_unnarrated_lead_in_is_a_piece_of_its_own() -> None:
    plan = plan_clip(0, 10000, [Chunk(anchor_ms=4000, frames=frames(2))], [])
    check_invariants(plan, 4)
    assert len(plan.pieces) == 2
    assert plan.pieces[0].chunk_frames is None
    assert plan.pieces[0].speed == 2.0  # 4 s of footage in 2 s
    assert plan.pieces[1].src_start_ms == 4000


def test_short_unnarrated_footage_plays_at_recorded_pace() -> None:
    plan = plan_clip(0, 1500, [], [])
    assert plan.pieces[0].speed == 1.0
    assert plan.pieces[0].frames == frames(1.5)


def test_long_unnarrated_footage_is_capped_not_cut() -> None:
    plan = plan_clip(0, 20000, [], [], Params(cap=4))
    assert plan.pieces[0].speed == 4.0
    assert plan.pieces[0].frames == frames(5)
    assert plan.max_speed == 4.0


def test_every_event_gets_its_dwell_even_when_sped_up() -> None:
    events = [event(1000), event(1200), event(15000)]
    plan = plan_clip(0, 20000, [Chunk(anchor_ms=0, frames=frames(4))], events, Params(dwell=0.7))
    check_invariants(plan, 4)
    holds = [s for s in plan.spans if s.role == "piece" and s.kind == "hold" and s.frames > 5]
    assert len([h for h in holds if h.frames == frames(0.7)]) == 3
    for i in range(3):
        assert plan.hold_ends[i] - plan.event_frames[i] >= frames(0.7)
    assert [plan.event_frames[i] for i in range(3)] == sorted(plan.event_frames.values())


def test_event_frame_plays_the_event_time() -> None:
    events = [event(2000), event(6000)]
    plan = plan_clip(0, 8000, [Chunk(anchor_ms=0, frames=frames(20))], events)
    src = plan.frame_src()
    for i, e in enumerate(events):
        assert abs(src[plan.event_frames[i]][0] - e.time_ms) <= 1000 / FPS


def test_beat_event_is_on_screen_at_its_chunk_start() -> None:
    events = [event(3000)]
    chunks = [Chunk(anchor_ms=0, frames=frames(3)), Chunk(anchor_ms=3000, frames=frames(3))]
    plan = plan_clip(0, 6000, chunks, events)
    assert plan.event_frames[0] == plan.pieces[1].start


def test_commits_of_one_dialog_share_one_hold_before_submit() -> None:
    events = [
        event(1000, "opened", id="dialog:d", kind="dialog"),
        event(2000, "committed", id="dialog:d", kind="dialog"),
        event(2500, "committed", id="dialog:d", kind="dialog"),
        event(3000, "committed", id="dialog:d", kind="dialog"),
        event(3500, "submitted", id="dialog:d", kind="dialog"),
    ]
    points = hold_points(events, [0, 1, 2, 3, 4], Params(dwell=0.7))
    assert [p.members for p in points] == [[0], [1, 2, 3], [4]]
    assert points[1].frames > points[0].frames  # a group is held longer than one event
    plan = plan_clip(0, 6000, [Chunk(anchor_ms=0, frames=frames(2))], events, Params(dwell=0.7))
    assert plan.hold_ends[1] == plan.hold_ends[2] == plan.hold_ends[3]
    assert plan.event_frames[1] < plan.event_frames[2] < plan.event_frames[3] < plan.hold_ends[3]


def test_fade_dips_through_black_at_the_clip_ends() -> None:
    plan = plan_clip(0, 1000, [], [], Params(fade_in=0.3, fade_out=0.3))
    assert plan.black(0) == 1.0
    assert plan.black(plan.total - 1) == 1.0
    assert plan.black(plan.total // 2) == 0.0


def test_event_at_the_very_end_is_planned() -> None:
    plan = plan_clip(0, 2000, [Chunk(anchor_ms=0, frames=frames(1))], [event(2000)])
    check_invariants(plan, 4)
    assert 0 in plan.event_frames


def test_plan_is_deterministic() -> None:
    args = (0, 30000, [Chunk(anchor_ms=0, frames=frames(3))], [event(100), event(9000)])
    assert plan_clip(*args).model_dump() == plan_clip(*args).model_dump()


# ----------------------------------------------------------------------------- idle cuts


def gap_events() -> list[Event]:
    return [event(1000), event(25000), event(27000)]


def test_a_long_event_free_gap_is_cut_once_with_both_margins() -> None:
    cuts = idle_cuts(gap_events(), 0, 30000, skip_s=5, keep_s=1.0)
    assert [(c.from_ms, c.to_ms) for c in cuts] == [(2000, 24000)]
    assert cuts[0].removed_ms == 22000
    assert cuts[0].label == "⏭ 22 s"


def test_idle_stretches_at_the_ends_are_bounded_by_start_and_end() -> None:
    cuts = idle_cuts([event(15000)], 0, 40000, skip_s=5, keep_s=1.0)
    assert [(c.from_ms, c.to_ms) for c in cuts] == [(1000, 14000), (16000, 39000)]


def test_short_gaps_and_a_disabled_skip_cut_nothing() -> None:
    assert idle_cuts([event(1000), event(5000)], 0, 9000, skip_s=5, keep_s=1.0) == []
    plan = plan_clip(0, 30000, [], gap_events(), Params(skip_idle=None))
    assert plan.cuts == []
    assert plan.frame_src()[-1][0] > 25000


def test_the_cut_removes_footage_openly_and_keeps_every_event() -> None:
    events = gap_events()
    chunks = [Chunk(anchor_ms=0, frames=frames(3)), Chunk(anchor_ms=25000, frames=frames(3))]
    plan = plan_clip(0, 30000, chunks, events, Params(skip_idle=5, keep_idle=1.0))
    check_invariants(plan, 4)
    (cut,) = plan.cuts
    src = [s for s, _, _ in plan.frame_src()]
    assert src[cut.frame - 1] < 2000 + 1000 * 4 / FPS
    assert src[cut.frame] >= 24000 - 1000 * 4 / FPS
    assert not any(2300 < s < 23700 for s in src), "the removed stretch is never shown"
    for i, e in enumerate(events):
        assert abs(src[plan.event_frames[i]] - e.time_ms) <= 1000 * 4 / FPS
    # the join is visible: a dip through black and a chip with the time removed
    assert plan.black(cut.frame) == 1.0
    assert plan.black(cut.frame - 10) < 1.0
    assert plan.idle_label(cut.frame) == "⏭ 22 s"
    assert plan.idle_label(cut.frame + 60) is None
    assert plan.idle_label(cut.frame - 60) is None


def test_a_beat_right_after_the_gap_still_lands_on_its_word() -> None:
    events = gap_events()
    chunks = [Chunk(anchor_ms=0, frames=frames(3)), Chunk(anchor_ms=25000, frames=frames(3))]
    plan = plan_clip(0, 30000, chunks, events, Params(skip_idle=5))
    second = plan.pieces[1]
    assert second.src_start_ms == 25000
    src = [s for s, _, _ in plan.frame_src()]
    assert abs(src[second.start] - 25000) <= 1000 / FPS
    assert plan.event_frames[1] == second.start


def test_a_shorter_clip_than_the_uncut_one() -> None:
    chunks = [Chunk(anchor_ms=0, frames=frames(3))]
    kept = plan_clip(0, 30000, chunks, gap_events(), Params(skip_idle=None))
    cut = plan_clip(0, 30000, chunks, gap_events(), Params(skip_idle=5))
    assert cut.total < kept.total


def test_a_clip_starting_before_the_recording_clamps() -> None:
    plan = plan_clip(0, 5000, [Chunk(anchor_ms=-2723, frames=frames(2))], [])
    src = [s for s, _, _ in plan.frame_src()]
    assert min(src) >= 0
    assert plan.pieces[0].src_start_ms == 0


# ------------------------------------------------------------------------------ hold policy


def many_events() -> list[Event]:
    return [event(1000 * k) for k in range(1, 11)]


def test_hold_beats_freezes_only_the_named_events_but_every_event_is_drawn() -> None:
    events = many_events()
    chunks = [Chunk(anchor_ms=0, frames=frames(5))]
    every = plan_clip(0, 11000, chunks, events, Params(hold="all"))
    beats = plan_clip(0, 11000, chunks, events, Params(hold="beats", hold_events=[2, 6]))
    check_invariants(beats, 4)
    holds = [s for s in beats.spans if s.role == "piece" and s.kind == "hold" and s.frames > 5]
    assert [s.frames for s in holds] == [frames(0.7)] * 2
    assert beats.total < every.total
    assert sorted(beats.event_frames) == list(range(10)) == sorted(beats.hold_ends)
    for i in range(10):
        assert beats.hold_ends[i] > beats.event_frames[i]
    # an unheld event keeps its chip for `dwell` seconds while the footage plays on
    assert beats.hold_ends[0] - beats.event_frames[0] == frames(0.7)


def test_hold_all_is_the_default_and_hold_none_holds_nothing() -> None:
    events = many_events()
    chunks = [Chunk(anchor_ms=0, frames=frames(20))]
    default = plan_clip(0, 11000, chunks, events, Params())
    assert default == plan_clip(0, 11000, chunks, events, Params(hold="all"))
    none = plan_clip(0, 11000, chunks, events, Params(hold="none"))
    check_invariants(none, 4)
    assert none.pieces[0].held_frames == none.pieces[0].frames - round(11000 * FPS / 1000)
    assert sorted(none.event_frames) == list(range(10))


def test_hold_beats_shortens_footage_with_many_unnarrated_events() -> None:
    events = [event(100 * k) for k in range(1, 400)]
    every = plan_clip(0, 40000, [], events, Params(hold="all"))
    beats = plan_clip(0, 40000, [], events, Params(hold="beats", hold_events=[5]))
    assert beats.total < every.total / 3


def test_hold_beats_works_with_idle_cuts() -> None:
    events = [event(1000), event(2000), event(40000)]
    params = Params(hold="beats", hold_events=[2], skip_idle=5)
    plan = plan_clip(0, 41000, [Chunk(anchor_ms=0, frames=frames(6))], events, params)
    check_invariants(plan, 4)
    assert len(plan.cuts) == 1
    assert sorted(plan.event_frames) == [0, 1, 2]
