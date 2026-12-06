"""End to end: a reel of two slides and a clip builds to one MP4, in one voice."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest

from deck2video.cli import main
from deck2video.clock import FPS
from deck2video.media import probe, tool
from deck2video.reel import ReelOptions, ReelReport, build_reel, load_reel, project
from deck2video.tts import FakeAdapter
from tests.bundles import make_bundle

pytestmark = [pytest.mark.slow, pytest.mark.render]

DECK = Path(__file__).parent / "fixtures" / "deck"
NARRATION = (
    "Open the analysis menu. [[dialog:method@opened]] The method dialog collects the settings."
)


def paced() -> FakeAdapter:
    """Speaks 2.6 words a second, like the duration projection assumes."""
    return FakeAdapter(lead=0.0, gap=1 / 2.6 - 0.12, per_char=0.0)


class Built(NamedTuple):
    root: Path
    report: ReelReport
    again: ReelReport
    adapter: FakeAdapter


def run(root: Path, out: Path, cache: Path, adapter: FakeAdapter) -> ReelReport:
    return build_reel(
        ReelOptions(reel=root, output=out / "reel.mp4", build_dir=out / "build", cache_root=cache),
        log=lambda _: None,
        adapter=adapter,
    )


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Built:
    tmp = tmp_path_factory.mktemp("reel")
    make_bundle(tmp / "bundles" / "a", video=True)
    root = tmp / "reel"
    root.mkdir()
    deck = os.path.relpath(DECK, root)
    (root / "reel.yaml").write_text(
        f"""deck: {deck}
speed_cap: 4
fade: 0.3
items:
  - slide: steps
    chapter: Intro
  - bundle: ../bundles/a
    from: open-menu
    to: set-method
    chapter: Import
    narration: '{NARRATION}'
  - slide: chart
""",
        encoding="utf-8",
    )
    adapter = paced()
    first = run(root, tmp / "a", tmp / "cache-a", adapter)
    second = run(root, tmp / "b", tmp / "cache-b", paced())
    return Built(root, first, second, adapter)


def test_each_request_carries_its_neighbours_text(built: Built) -> None:
    reel, _ = load_reel(built.root)
    assert reel is not None
    texts = [
        reel.items[0].slide.note,  # type: ignore[union-attr]
        reel.clips[0].text,
        reel.items[2].slide.note,  # type: ignore[union-attr]
    ]
    requests = built.adapter.requests
    assert [r["text"] for r in requests] == texts
    for n, r in enumerate(requests):
        assert r["previous_text"] == (texts[n - 1] if n else None)
        assert r["next_text"] == (texts[n + 1] if n + 1 < len(texts) else None)


def test_the_clip_is_cut_at_its_waypoint_boundaries(built: Built) -> None:
    data = json.loads((built.root.parent / "a" / "build" / "02-clip" / "timeline.json").read_text())
    frames = data["timeline"]
    assert abs(frames[0]["src_ms"] - 0) <= 1000 / FPS
    last = frames[-1]["src_ms"]
    assert 12000 - last <= 1000 * data["max_speed"] / FPS + 40
    assert data["chapter"] == "Import"


def test_projected_bounds_contain_every_built_duration(built: Built) -> None:
    reel, _ = load_reel(built.root)
    assert reel is not None
    for row, item in zip(project(reel), built.report.items, strict=True):
        assert row.low - 0.15 <= item.duration <= row.high + 0.15, row.label


def test_output_streams_and_index(built: Built) -> None:
    info = probe(built.report.output)
    streams = {s["codec_type"]: s for s in info["streams"]}
    assert (streams["video"]["width"], streams["video"]["height"]) == (1920, 1080)
    assert streams["video"]["codec_name"] == "h264"
    assert streams["audio"]["codec_name"] == "aac"
    assert float(info["format"]["duration"]) == pytest.approx(built.report.duration, abs=0.1)
    assert built.report.srt.read_text().count(" --> ") >= 3
    index = json.loads(built.report.index.read_text())
    (clip,) = index["clips"]
    assert clip["bundle"] == "fixture-demo"
    assert (clip["from"], clip["to"]) == ("open-menu", "set-method")
    assert clip["commit_sha"].startswith("0123456")
    assert clip["captured_at"] == "2026-01-02T03:04:05Z"
    assert 1.0 <= clip["max_speed"] <= 4.0
    assert index["mixed_commits"] is False


def test_two_builds_are_identical(built: Built) -> None:
    a, b = built.report, built.again
    for item in ("01-steps", "02-clip", "03-chart"):
        ta = (a.output.parent / "build" / item / "timeline.json").read_text()
        tb = (b.output.parent / "build" / item / "timeline.json").read_text()
        assert ta == tb, item

    def md5(path: Path) -> str:
        out = subprocess.run(
            [tool("ffmpeg"), "-v", "error", "-i", str(path), "-map", "0:v", "-f", "md5", "-"],
            capture_output=True,
            check=True,
        )
        return out.stdout.decode().strip()

    assert md5(a.output) == md5(b.output)


def test_cli_checks_and_builds_a_reel(
    built: Built, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["check", str(built.root)]) == 0
    assert "3 item(s), 1 clip(s)" in capsys.readouterr().out
    out = tmp_path / "cli.mp4"
    code = main(
        ["build", str(built.root), "-o", str(out), "--voice-adapter", "fake",
         "--build-dir", str(tmp_path / "build")]
    )  # fmt: skip
    assert code == 0
    assert out.is_file()
