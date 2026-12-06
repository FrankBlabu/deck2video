"""Cues on recorded footage: same effect set, targets are events and elements."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from deck2video.bundle import Bundle, load_bundle
from deck2video.cli import main
from deck2video.cues import check_bundle_cues
from tests.bundles import make_bundle

ZOOM = """
- at: "method dialog"
  effect: zoom
  target: "event:dialog:method@opened"
  scale: 2
"""


@pytest.fixture
def bundle(tmp_path: Path) -> Bundle:
    loaded, problems = load_bundle(make_bundle(tmp_path / "b"))
    assert loaded is not None, problems
    return loaded


def cues_dir(tmp_path: Path, **files: str) -> Path:
    folder = tmp_path / "cues"
    folder.mkdir()
    for name, text in files.items():
        (folder / f"{name.replace('__', '#').replace('_', '-')}.yaml").write_text(
            text, encoding="utf-8"
        )
    return folder


def messages(problems: Sequence[object]) -> list[str]:
    return [str(p) for p in problems]


def test_valid_cues_resolve_to_word_indices(tmp_path: Path, bundle: Bundle) -> None:
    folder = cues_dir(
        tmp_path,
        set_method=ZOOM
        + """
- at: "collects the settings"
  effect: outline
  target: "element:Flatness@set-method"
- at: "Now"
  effect: pulse
  target: "event:dialog:method@opened"
""",
    )
    cues, problems = check_bundle_cues(bundle, folder)
    assert problems == []
    resolved = cues["set-method"]
    assert [(r.cue.effect, r.word_start) for r in resolved] == [
        ("pulse", 0),
        ("zoom", 2),
        ("outline", 4),
    ]
    assert cues["open-menu"] == []


def test_reveal_on_footage_is_an_error(tmp_path: Path, bundle: Bundle) -> None:
    folder = cues_dir(
        tmp_path,
        set_method='- {at: "method dialog", effect: reveal, target: "event:dialog:method@opened"}',
    )
    _, problems = check_bundle_cues(bundle, folder)
    (message,) = messages(problems)
    assert "reveal is not available on recorded footage" in message
    assert "cues/set-method.yaml #1" in message


def test_unknown_event_id(tmp_path: Path, bundle: Bundle) -> None:
    folder = cues_dir(
        tmp_path,
        set_method='- {at: "method dialog", effect: zoom, target: "event:dialog:nope"}',
    )
    _, problems = check_bundle_cues(bundle, folder)
    assert "'dialog:nope' is not in the timeline" in messages(problems)[0]


def test_target_event_outside_the_cues_segment(tmp_path: Path, bundle: Bundle) -> None:
    folder = cues_dir(
        tmp_path,
        set_method='- {at: "method dialog", effect: zoom, target: "event:gesture:menu"}',
    )
    _, problems = check_bundle_cues(bundle, folder)
    (message,) = messages(problems)
    assert "happens at 1000 ms, outside segment 'set-method' (5000-7500 ms)" in message


def test_ambiguous_event_and_null_box_and_css_selector(tmp_path: Path, bundle: Bundle) -> None:
    folder = cues_dir(
        tmp_path,
        set_method="""
- {at: "method dialog", effect: zoom, target: "event:dialog:method"}
- {at: "method dialog", effect: zoom, target: "event:command:recompute"}
- {at: "method dialog", effect: zoom, target: "svg circle"}
""",
    )
    _, problems = check_bundle_cues(bundle, folder)
    found = messages(problems)
    assert any("ambiguous" in m and "dialog:method@opened" in m for m in found)
    assert any("has no box" in m for m in found)
    assert any("must be event:<event id> or element:" in m for m in found)


def test_unknown_or_duplicate_element(tmp_path: Path, bundle: Bundle) -> None:
    folder = cues_dir(
        tmp_path,
        set_method='- {at: "method dialog", effect: spotlight, target: "element:Nope@set-method"}',
    )
    _, problems = check_bundle_cues(bundle, folder)
    assert "has no element 'Nope'" in messages(problems)[0]


def test_anchor_must_occur_exactly_once(tmp_path: Path, bundle: Bundle) -> None:
    folder = cues_dir(
        tmp_path,
        set_method="""
- {at: "no such words", effect: pulse, target: "event:dialog:method@opened"}
""",
        set_method__1="""
- {at: "the", effect: pulse, target: "event:dialog:method@submitted"}
""",
    )
    _, problems = check_bundle_cues(bundle, folder)
    found = messages(problems)
    assert any("does not occur in the narration" in m for m in found)
    assert any("occurs 3 times in the narration" in m for m in found)


def test_stray_cue_file_and_bad_values(tmp_path: Path, bundle: Bundle) -> None:
    folder = cues_dir(
        tmp_path,
        nowhere=ZOOM,
        set_method='- {at: "method dialog", effect: zoom, target: "event:dialog:method@opened", scale: 9}',
    )
    _, problems = check_bundle_cues(bundle, folder)
    found = messages(problems)
    assert any("no narration segment 'nowhere'" in m for m in found)
    assert any("scale" in m for m in found)


def test_cli_check_counts_cues(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = make_bundle(tmp_path / "b")
    (root / "cues").mkdir()
    (root / "cues" / "set-method.yaml").write_text(ZOOM, encoding="utf-8")
    assert main(["check", str(root)]) == 0
    assert "1 cue(s)" in capsys.readouterr().out
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "set-method.yaml").write_text(ZOOM.replace("scale: 2", "scale: 9"), encoding="utf-8")
    assert main(["check", str(root), "--cues", str(other)]) == 1
    assert "scale" in capsys.readouterr().err
