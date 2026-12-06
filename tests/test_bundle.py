"""Bundle input: schema version, schema, and the things a schema cannot say."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from deck2video.bundle import (
    TargetError,
    load_bundle,
    resolve_element,
    resolve_event,
    resolve_target,
    split_event_ref,
)
from deck2video.cli import main
from tests.bundles import make_bundle


def problems_of(root: Path) -> list[str]:
    bundle, problems = load_bundle(root)
    assert bundle is None
    return [str(p) for p in problems]


def edited(tmp_path: Path, edit: Callable[[dict[str, Any]], None]) -> Path:
    return make_bundle(tmp_path / "bundle", edit=edit)


def test_fixture_bundle_loads(tmp_path: Path) -> None:
    bundle, problems = load_bundle(make_bundle(tmp_path / "b"))
    assert problems == []
    assert bundle is not None
    assert bundle.demo == "fixture-demo"
    assert bundle.provenance.commit_sha.startswith("0123")
    segments = bundle.sessions[0].segments()
    assert [s.id for s in segments] == ["open-menu", "set-method", "set-method#1"]
    assert [(s.start_ms, s.end_ms) for s in segments] == [(0, 5000), (5000, 7500), (7500, 12000)]


def test_unknown_schema_version_is_an_error(tmp_path: Path) -> None:
    root = edited(tmp_path, lambda d: d.update(schema_version=3))
    (message,) = problems_of(root)
    assert "schema_version 3 is not supported" in message
    assert "version 2 only" in message


def test_missing_schema_version_is_an_error(tmp_path: Path) -> None:
    root = edited(tmp_path, lambda d: d.pop("schema_version"))
    assert "schema_version None is not supported" in problems_of(root)[0]


def test_schema_violations_are_reported_with_their_path(tmp_path: Path) -> None:
    def edit(d: dict[str, Any]) -> None:
        d["sessions"][0]["events"][0]["kind"] = "tap"
        d["sessions"][0]["recording"] = "movie.mp4"

    messages = problems_of(edited(tmp_path, edit))
    assert any("sessions[0].events[0].kind" in m for m in messages)
    assert any("sessions[0].recording" in m for m in messages)


def test_narration_anchor_not_in_the_timeline(tmp_path: Path) -> None:
    def edit(d: dict[str, Any]) -> None:
        d["sessions"][0]["narration"][2]["event_id"] = "dialog:nope"
        d["sessions"][0]["narration"][1]["waypoint_id"] = "nowhere"

    messages = problems_of(edited(tmp_path, edit))
    assert any("anchor event 'dialog:nope' is not in the timeline" in m for m in messages)
    assert any("anchor waypoint 'nowhere' is not in the timeline" in m for m in messages)


def test_event_box_outside_the_frame(tmp_path: Path) -> None:
    def edit(d: dict[str, Any]) -> None:
        d["sessions"][0]["events"][0]["box"] = {"x": 600, "y": 20, "width": 100, "height": 30}

    (message,) = problems_of(edited(tmp_path, edit))
    assert "gesture:menu@clicked" in message
    assert "outside the 640x360 frame" in message


def test_element_box_outside_the_frame(tmp_path: Path) -> None:
    def edit(d: dict[str, Any]) -> None:
        d["sessions"][0]["waypoints"][1]["elements"][0]["box"]["y"] = 400

    (message,) = problems_of(edited(tmp_path, edit))
    assert "element 'Flatness'" in message


def test_missing_recording_and_wrong_aspect(tmp_path: Path) -> None:
    root = make_bundle(tmp_path / "b")
    (root / "session-0.webm").unlink()
    assert any("recording session-0.webm is missing" in m for m in problems_of(root))

    def edit(d: dict[str, Any]) -> None:
        d["sessions"][0]["height"] = 400

    assert any("only 16:9" in m for m in problems_of(edited(tmp_path / "x", edit)))


def test_origin_must_be_first_frame(tmp_path: Path) -> None:
    root = edited(tmp_path, lambda d: d["sessions"][0].update(origin="session-start"))
    assert any("origin 'session-start'" in m for m in problems_of(root))


def test_not_a_bundle_and_invalid_json(tmp_path: Path) -> None:
    assert "not a narration bundle" in problems_of(tmp_path)[0]
    (tmp_path / "timeline.json").write_text("{", encoding="utf-8")
    assert "unreadable" in problems_of(tmp_path)[0]


def test_bundle_is_never_modified(tmp_path: Path) -> None:
    root = make_bundle(tmp_path / "b")
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    load_bundle(root)
    main(["check", str(root)])
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before


def test_cli_check_reports_a_valid_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["check", str(make_bundle(tmp_path / "b"))]) == 0
    assert "ok: 1 session(s), 3 narration segment(s), 0 cue(s)" in capsys.readouterr().out


def test_cli_check_fails_on_an_unknown_version(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = edited(tmp_path, lambda d: d.update(schema_version=1))
    assert main(["check", str(root)]) == 1
    assert "schema_version 1 is not supported" in capsys.readouterr().err


# ---------------------------------------------------------------------------------- targets


def session(tmp_path: Path) -> Any:
    bundle, problems = load_bundle(make_bundle(tmp_path / "b"))
    assert bundle is not None, problems
    return bundle.sessions[0]


def test_split_event_ref() -> None:
    assert split_event_ref("dialog:x@opened") == ("dialog:x", "opened")
    assert split_event_ref("command:recompute") == ("command:recompute", None)


def test_event_target_resolves_to_the_event_box(tmp_path: Path) -> None:
    s = session(tmp_path)
    box, event = resolve_target(s, "event:gesture:menu")
    assert event is not None
    assert (box.x, box.y, box.width, box.height) == (20, 20, 100, 30)
    assert resolve_event(s, "dialog:method@submitted").time_ms == 7500


def test_ambiguous_event_lists_the_actions(tmp_path: Path) -> None:
    with pytest.raises(
        TargetError, match=r"ambiguous.*dialog:method@committed.*dialog:method@opened"
    ):
        resolve_event(session(tmp_path), "dialog:method")
    with pytest.raises(TargetError, match="2 events have this id and action"):
        resolve_event(session(tmp_path), "dialog:method@committed")


def test_unknown_event_and_null_box(tmp_path: Path) -> None:
    s = session(tmp_path)
    with pytest.raises(TargetError, match="'dialog:nope' is not in the timeline"):
        resolve_event(s, "dialog:nope")
    with pytest.raises(TargetError, match="has no box"):
        resolve_target(s, "event:command:recompute")


def test_element_target(tmp_path: Path) -> None:
    s = session(tmp_path)
    box, event = resolve_target(s, "element:Flatness@set-method")
    assert event is None
    assert (box.x, box.width) == (400, 120)
    wp, el = resolve_element(s, "Sector 3@set-method")
    assert wp.id == "set-method"
    assert el.role == "region"
    for bad, message in [
        ("Flatness", "must be <display name>@<waypoint id>"),
        ("Flatness@nowhere", "waypoint 'nowhere' is not in the timeline"),
        ("Nothing@set-method", "has no element 'Nothing'"),
    ]:
        with pytest.raises(TargetError, match=message):
            resolve_element(s, bad)


def test_duplicate_element_is_an_error(tmp_path: Path) -> None:
    root = make_bundle(
        tmp_path / "b",
        edit=lambda d: d["sessions"][0]["waypoints"][1]["elements"].append(
            dict(d["sessions"][0]["waypoints"][1]["elements"][0])
        ),
    )
    bundle, _ = load_bundle(root)
    assert bundle is not None
    with pytest.raises(TargetError, match="2 elements named 'Flatness'"):
        resolve_element(bundle.sessions[0], "Flatness@set-method")


def test_target_must_name_an_event_or_element(tmp_path: Path) -> None:
    with pytest.raises(TargetError, match="must be event:<event id> or element"):
        resolve_target(session(tmp_path), ".css-selector")


def test_timeline_json_is_valid_json_after_edits(tmp_path: Path) -> None:
    root = make_bundle(tmp_path / "b")
    assert json.loads((root / "timeline.json").read_text())["schema_version"] == 2


def test_a_waypoint_that_starts_before_the_recording_is_accepted_and_clamped(
    tmp_path: Path,
) -> None:
    def edit(d: dict[str, Any]) -> None:
        s = d["sessions"][0]
        s["waypoints"][0]["start_ms"] = -2723
        s["narration"][0]["at_ms"] = -2723

    bundle, problems = load_bundle(make_bundle(tmp_path / "b", edit=edit))
    assert problems == []
    assert bundle is not None
    s = bundle.sessions[0]
    assert s.raw_start_ms == -2723
    assert s.start_ms == 0
    assert s.segments()[0].start_ms == 0
