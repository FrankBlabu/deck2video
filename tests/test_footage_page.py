"""The footage page draws the idle-cut chip and the time-lapse marker (no ffmpeg needed)."""

from __future__ import annotations

from pathlib import Path

import pytest

from deck2video.footage import FootageRenderer
from tests.helpers import png

pytestmark = [pytest.mark.render]


def test_idle_chip_and_chapter_are_drawn(tmp_path: Path) -> None:
    (tmp_path / "000001.png").write_bytes(png(48, 27))
    with FootageRenderer() as renderer:
        page = renderer.open({}, chapter="Import")
        try:
            page.show(tmp_path, "000001.png")
            page.marks(
                {
                    "camera": {"scale": 1, "tx": 0, "ty": 0},
                    "items": [],
                    "cursor": None,
                    "timelapse": "4×",
                    "idle": "⏭ 81 s",
                    "black": 0.5,
                }
            )
            text = page.evaluate("() => document.body.innerText")
            assert "⏭ 81 s" in text
            assert "4×" in text
            assert "Import" in text
            assert page.evaluate("() => document.getElementById('d2v-fade').style.opacity") == "0.5"
            assert page.blocked == []
        finally:
            page.close()


def test_a_later_run_with_the_same_file_names_shows_its_own_frames(tmp_path: Path) -> None:
    first, second = tmp_path / "one", tmp_path / "two"
    for folder, colour in ((first, (200, 30, 30)), (second, (30, 30, 200))):
        folder.mkdir()
        (folder / "000001.png").write_bytes(png(48, 27, colour))
    with FootageRenderer() as renderer:
        page = renderer.open({})
        try:
            page.show(first, "000001.png")
            a = page.screenshot()
            page.show(second, "000001.png")
            b = page.screenshot()
        finally:
            page.close()
    assert a != b
