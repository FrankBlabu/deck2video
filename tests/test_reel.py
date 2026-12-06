"""Reels: check errors, projection and the (ffmpeg-free) loading rules."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from deck2video.cli import main
from deck2video.reel import load_reel, mixed_commits_note, project, provenance_text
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
    root = make_reel(tmp_path, clip(narration="word " * 1100))
    assert "at most 5000 in one request" in problems(root)[0]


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
