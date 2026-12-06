"""Reels: check errors, projection and the (ffmpeg-free) loading rules."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from deck2video.assemble import Pad
from deck2video.cli import main
from deck2video.reel import (
    clip_params,
    cuts_of,
    load_reel,
    mixed_commits_note,
    project,
    provenance_text,
)
from tests.bundles import make_bundle

DECK = Path(__file__).parent / "fixtures" / "deck"

NARRATION = (
    "Open the analysis menu. [[dialog:method@opened]] The method dialog collects the settings."
)


def make_reel(tmp_path: Path, items: str, header: str = "") -> Path:
    root = tmp_path / "reel"
    root.mkdir(exist_ok=True)
    if (tmp_path / "bundles" / "a").exists() is False:
        make_bundle(tmp_path / "bundles" / "a")
        make_bundle(tmp_path / "bundles" / "b", edit=_other_commit)
    deck = os.path.relpath(DECK, root)
    bundles = os.path.relpath(tmp_path / "bundles", root)
    text = f"deck: {deck}\n{header}items:\n" + items.replace("@BUNDLES@", bundles)
    (root / "reel.yaml").write_text(text, encoding="utf-8")
    return root


def _other_commit(data: dict[str, object]) -> None:
    data["demo"] = "other-demo"
    prov = data["provenance"]
    assert isinstance(prov, dict)
    prov["commit_sha"] = "fedcba9876543210fedcba9876543210fedcba98"


def clip(bundle: str = "a", first: str = "open-menu", last: str = "set-method", **kw: str) -> str:
    fields = {"narration": NARRATION, **kw}
    body = "".join(f"    {k}: {v!r}\n" for k, v in fields.items() if k != "narration")
    narr = fields["narration"].replace("'", "''")
    return (
        f"  - bundle: @BUNDLES@/{bundle}\n    from: {first}\n    to: {last}\n{body}"
        f"    narration: '{narr}'\n"
    )


def problems(root: Path) -> list[str]:
    reel, found = load_reel(root)
    assert reel is None
    return [str(p) for p in found]


def test_valid_reel_loads_and_projects(tmp_path: Path) -> None:
    root = make_reel(tmp_path, "  - slide: steps\n" + clip(chapter="Import") + "  - slide: chart\n")
    reel, found = load_reel(root)
    assert found == []
    assert reel is not None
    assert [type(i).__name__ for i in reel.items] == ["SlideItem", "ClipItem", "SlideItem"]
    (clip_item,) = reel.clips
    assert (clip_item.start_ms, clip_item.end_ms) == (0, 12000)
    assert clip_item.text == "Open the analysis menu. The method dialog collects the settings."
    assert [(b.word, reel.clips[0].session.events[b.event].ref) for b in clip_item.beats] == [
        (4, "dialog:method@opened")
    ]
    rows = project(reel)
    assert rows[1].footage == pytest.approx(12.0)
    for r in rows:
        assert 0 < r.low <= r.high
    assert rows[1].low < rows[1].high  # the footage is longer than the words
    assert rows[0].low == rows[0].high


def test_check_prints_the_projection(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = make_reel(tmp_path, clip() + clip("b"))
    assert main(["check", str(root)]) == 0
    out = capsys.readouterr().out
    assert "ok: 2 item(s), 2 clip(s)" in out
    assert "12.0s footage" in out
    assert "total" in out
    assert "2 different commits" in out


def test_mixed_commits_are_reported_not_rejected(tmp_path: Path) -> None:
    reel, found = load_reel(make_reel(tmp_path, clip() + clip("b")))
    assert reel is not None
    assert found == []
    note = mixed_commits_note(reel)
    assert note is not None
    assert "0123456" in note
    assert "fedcba9" in note
    text = provenance_text(reel)
    assert text.startswith("recorded from builds ")
    same, _ = load_reel(make_reel(tmp_path, clip() + clip()))
    assert same is not None
    assert mixed_commits_note(same) is None
    assert provenance_text(same) == "recorded from build 0123456 (captured 2026-01-02)"


def test_unknown_bundle(tmp_path: Path) -> None:
    root = make_reel(tmp_path, clip("nowhere"))
    assert "no timeline.json: not a narration bundle" in problems(root)[0]


def test_unknown_waypoint_and_order(tmp_path: Path) -> None:
    root = make_reel(tmp_path, clip(first="nope"))
    assert "waypoint 'nope' (from) is not in bundle" in problems(root)[0]
    root = make_reel(tmp_path, clip(last="nope"))
    assert "waypoint 'nope' (to) is not in bundle" in problems(root)[0]
    root = make_reel(tmp_path, clip(first="set-method", last="open-menu"))
    assert "`to` 'open-menu' comes before `from` 'set-method'" in problems(root)[0]


def test_beat_outside_the_clips_range(tmp_path: Path) -> None:
    root = make_reel(tmp_path, clip(last="open-menu"))
    (message,) = problems(root)
    assert "beat [[dialog:method@opened]] is outside the clip's range (0-5000 ms)" in message


def test_beat_not_in_the_timeline_ambiguous_or_out_of_order(tmp_path: Path) -> None:
    root = make_reel(tmp_path, clip(narration="One. [[dialog:nope]] Two."))
    assert "beat [[dialog:nope]] is not in the timeline" in problems(root)[0]
    root = make_reel(tmp_path, clip(narration="One. [[dialog:method]] Two."))
    message = problems(root)[0]
    assert "ambiguous" in message
    assert "[[dialog:method@committed]]" in message
    assert "[[dialog:method@opened]]" in message
    root = make_reel(
        tmp_path,
        clip(narration="One. [[dialog:method@submitted]] Two. [[dialog:method@opened]] Three."),
    )
    assert "out of time order" in problems(root)[0]
    root = make_reel(tmp_path, clip(narration="One. [[dialog:method@opened]]"))
    assert "has no words after it" in problems(root)[0]


def test_clip_without_narration_and_too_long_narration(tmp_path: Path) -> None:
    root = make_reel(tmp_path, "  - bundle: @BUNDLES@/a\n    from: open-menu\n    to: set-method\n")
    assert "a clip needs `narration`" in problems(root)[0]
    root = make_reel(tmp_path, clip(narration="word " * 20100))
    assert "at most 100000 in one request" in problems(root)[0]


def test_slide_problems(tmp_path: Path) -> None:
    root = make_reel(tmp_path, "  - slide: nope\n")
    assert "no such slide in the deck" in problems(root)[0]
    root = make_reel(tmp_path, "  - slide: steps\n    bundle: x\n")
    assert "either `slide` or `bundle`" in problems(root)[0]
    root = make_reel(tmp_path, "  - slide: steps\n    narration: hi\n")
    assert "a slide takes no narration" in problems(root)[0]


def test_bad_header_values(tmp_path: Path) -> None:
    root = make_reel(tmp_path, "  - slide: steps\n", header="speed_cap: 40\n")
    assert "speed_cap" in problems(root)[0]
    root = make_reel(tmp_path, "  - slide: steps\n", header="fade: -1\nextra: 1\n")
    found = problems(root)
    assert any("fade" in m for m in found)
    assert any("extra" in m for m in found)


def test_reel_is_never_modified_and_bundles_neither(tmp_path: Path) -> None:
    root = make_reel(tmp_path, clip())
    before = {str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    main(["check", str(root)])
    assert {str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


def long_gap(d: dict[str, Any]) -> None:
    s = d["sessions"][0]
    s["waypoints"][1]["end_ms"] = 35000
    s["events"][-1]["time_ms"] = 8000
    s["events"].append(
        {
            "kind": "gesture",
            "id": "gesture:late",
            "action": "clicked",
            "waypoint_id": "set-method",
            "time_ms": 30000,
            "box": {"x": 10, "y": 10, "width": 20, "height": 20},
            "caption": "Late click",
            "pointer": {"x": 20, "y": 20},
        }
    )


def gap_reel(tmp_path: Path, header: str = "") -> Path:
    make_bundle(tmp_path / "bundles" / "gap", edit=long_gap)
    narration = "Open the menu. [[gesture:late]] A late click."
    return make_reel(tmp_path, clip("gap", narration=narration), header=header)


def test_idle_cuts_are_listed_by_check_and_recorded_in_the_projection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = gap_reel(tmp_path)
    reel, found = load_reel(root)
    assert found == []
    assert reel is not None
    (item,) = reel.clips
    assert item.skip_idle == 5.0
    cuts = cuts_of(item)
    assert [(c.from_ms, c.to_ms) for c in cuts] == [(9000, 29000)]
    assert main(["check", str(root)]) == 0
    out = capsys.readouterr().out
    assert "idle cut, item 1: 9.0s .. 29.0s of the recording (20.0s removed)" in out


def test_skip_idle_false_keeps_the_gap_and_a_clip_can_override(tmp_path: Path) -> None:
    reel, _ = load_reel(gap_reel(tmp_path, header="skip_idle: false\n"))
    assert reel is not None
    assert cuts_of(reel.clips[0]) == []
    cut_low = project(reel)[0].low
    reel, _ = load_reel(gap_reel(tmp_path, header="skip_idle: 5\n"))
    assert reel is not None
    assert project(reel)[0].low < cut_low, "the projection includes the cuts"
    reel, _ = load_reel(gap_reel(tmp_path, header="skip_idle: 5\nkeep_idle: 2\n"))
    assert reel is not None
    assert [(c.from_ms, c.to_ms) for c in cuts_of(reel.clips[0])] == [(10000, 28000)]


def test_clip_level_skip_idle_overrides_the_reel(tmp_path: Path) -> None:
    make_bundle(tmp_path / "bundles" / "gap", edit=long_gap)
    items = (
        "  - bundle: @BUNDLES@/gap\n    from: open-menu\n    to: set-method\n    skip_idle: false\n"
        "    narration: 'Open the menu.'\n"
        "  - bundle: @BUNDLES@/gap\n    from: open-menu\n    to: set-method\n"
        "    narration: 'Open the menu.'\n"
    )
    reel, found = load_reel(make_reel(tmp_path, items))
    assert found == []
    assert reel is not None
    assert [len(cuts_of(c)) for c in reel.clips] == [0, 1]


def test_skip_idle_true_is_rejected(tmp_path: Path) -> None:
    root = make_reel(tmp_path, clip(), header="skip_idle: true\n")
    assert "skip_idle" in problems(root)[0]


def test_a_reel_clip_may_start_at_a_waypoint_that_began_before_the_recording(
    tmp_path: Path,
) -> None:
    def edit(d: dict[str, Any]) -> None:
        d["sessions"][0]["waypoints"][0]["start_ms"] = -2723

    make_bundle(tmp_path / "bundles" / "cold", edit=edit)
    root = make_reel(tmp_path, clip("cold"))
    reel, found = load_reel(root)
    assert found == []
    assert reel is not None
    assert reel.clips[0].start_ms == 0


def test_hold_policy_defaults_to_beats_and_a_clip_overrides_the_reel(tmp_path: Path) -> None:
    reel, found = load_reel(make_reel(tmp_path, clip() + clip(hold="all", dwell="1.5")))
    assert found == []
    assert reel is not None
    first, second = reel.clips
    assert (first.hold, first.dwell) == ("beats", 0.7)
    assert (second.hold, second.dwell) == ("all", 1.5)
    reel, _ = load_reel(make_reel(tmp_path, clip(), header="hold: none\ndwell: 0.4\n"))
    assert reel is not None
    assert (reel.clips[0].hold, reel.clips[0].dwell) == ("none", 0.4)


def test_beat_policy_projects_shorter_than_hold_all(tmp_path: Path) -> None:
    beats, _ = load_reel(make_reel(tmp_path, clip()))
    every, _ = load_reel(make_reel(tmp_path, clip(hold="all")))
    assert beats is not None
    assert every is not None
    assert project(beats)[0].low <= project(every)[0].low
    params = clip_params(beats.clips[0], beats, Pad())
    assert params.hold == "beats"
    assert params.hold_events == [b.event for b in beats.clips[0].beats]


def test_unknown_hold_policy_is_rejected(tmp_path: Path) -> None:
    root = make_reel(tmp_path, clip(hold="sometimes"))
    assert problems(root)


# --------------------------------------------------------------------------- shots and overlays


def shots_clip(shots: str, **kw: str) -> str:
    return clip(**kw) + "    shots:\n" + shots


GOOD_SHOTS = (
    "      - {at: 'gesture:menu', length: 1500}\n"
    "      - {at: 'dialog:method@opened', offset: -200, length: 1500, slow: 0.5, hold_last: 400}\n"
)


def test_shots_load_and_project_from_the_shots(tmp_path: Path) -> None:
    root = make_reel(tmp_path, shots_clip(GOOD_SHOTS))
    reel, found = load_reel(root)
    assert reel is not None, found
    (item,) = reel.clips
    assert [(s.start_ms, s.length_ms, s.speed, s.hold_ms) for s in item.shots] == [
        (1000, 1500, 1.0, 0),
        (5300, 1500, 0.5, 400),
    ]
    (row,) = project(reel)
    assert row.footage == 3.0
    assert row.low == row.high  # shots never speed up: no cap, no range
    assert cuts_of(item) == []


def test_a_reel_without_shots_has_none(tmp_path: Path) -> None:
    reel, _ = load_reel(make_reel(tmp_path, clip()))
    assert reel is not None
    assert reel.clips[0].shots == []
    assert reel.clips[0].overlays == ["cursor", "fields", "captions", "speed", "idle", "chapter"]


@pytest.mark.parametrize(
    ("shots", "message"),
    [
        ("      - {at: 'gesture:nope', length: 500}\n", "no such event or waypoint"),
        ("      - {at: 'gesture:menu', offset: -1500, length: 500}\n", "outside the clip's range"),
        ("      - {at: 'gesture:menu', length: 20000}\n", "outside the clip's range"),
        (
            "      - {at: 'dialog:method@opened', length: 500}\n"
            "      - {at: 'gesture:menu', length: 500}\n",
            "before the previous shot ends",
        ),
        ("      - {at: 'gesture:menu', length: 500, slow: 2}\n", "slow"),
    ],
)
def test_shot_errors(tmp_path: Path, shots: str, message: str) -> None:
    found = problems(make_reel(tmp_path, shots_clip(shots)))
    assert any(message in p for p in found), found


def test_a_beat_must_lie_inside_a_shot(tmp_path: Path) -> None:
    shots = "      - {at: 'gesture:menu', length: 1500}\n"
    found = problems(make_reel(tmp_path, shots_clip(shots)))
    assert any("footage the shots cut" in p for p in found), found


def test_overlays_setting_and_item_override(tmp_path: Path) -> None:
    root = make_reel(
        tmp_path,
        clip()
        + clip(overlays="none")
        + "    overlays: [cursor, chapter]\n".replace("    ov", "    ov"),
        header="overlays: none\nfade_mode: cross\n",
    )
    reel, found = load_reel(root)
    assert reel is not None, found
    first, second = reel.clips
    assert first.overlays == []
    assert second.overlays == ["cursor", "chapter"]
    assert reel.file.fade_mode == "cross"


def test_unknown_overlay_is_rejected(tmp_path: Path) -> None:
    found = problems(make_reel(tmp_path, clip(), header="overlays: [sparkles]\n"))
    assert any("overlays" in p for p in found), found
