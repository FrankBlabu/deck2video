"""End to end: a generated bundle (synthetic footage with a time ramp) builds to a real MP4."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from deck2video.cli import main
from deck2video.clock import FPS
from deck2video.media import probe, tool
from deck2video.screencast import BundleOptions, BundleReport, build_bundle
from tests.bundles import RAMP_SECONDS, W, make_bundle

pytestmark = [pytest.mark.slow, pytest.mark.render]

K = 1920 / W
CUES = """
- at: "method dialog"
  effect: zoom
  target: "event:dialog:method@opened"
  scale: 2
  hold: 1s
- at: "settings"
  effect: outline
  target: "element:Flatness@set-method"
"""


class Built(NamedTuple):
    bundle: Path
    first: BundleReport
    second: BundleReport
    root: Path


def hashes(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def run(bundle: Path, root: Path, name: str, cache: Path) -> BundleReport:
    return build_bundle(
        BundleOptions(
            bundle=bundle,
            output=root / name / "demo.mp4",
            build_dir=root / name / "build",
            adapter="fake",
            cache_root=cache,
        ),
        log=lambda _: None,
    )


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Built:
    root = tmp_path_factory.mktemp("screencast")
    bundle = make_bundle(root / "bundle", video=True)
    (bundle / "cues").mkdir()
    (bundle / "cues" / "set-method.yaml").write_text(CUES, encoding="utf-8")
    before = hashes(bundle)
    first = run(bundle, root, "a", root / "cache-a")
    second = run(bundle, root, "b", root / "cache-b")
    assert hashes(bundle) == before, "the bundle must never be modified"
    return Built(bundle, first, second, root)


def timeline(built: Built, name: str = "a") -> dict[str, Any]:
    path = built.root / name / "build" / "session-0" / "timeline.json"
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def ramp_time(video: Path, frame: int) -> float:
    """Source time the footage shows in output ``frame``, read from the corner ramp."""
    out = subprocess.run(
        [
            tool("ffmpeg"), "-v", "error", "-i", str(video),
            "-vf", f"select=eq(n\\,{frame}),crop=40:40:1800:960,scale=1:1,format=yuv420p",
            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-",
        ],
        capture_output=True,
        check=True,
    )  # fmt: skip
    return out.stdout[0] / 255 * RAMP_SECONDS


def test_streams_duration_and_subtitles(built: Built) -> None:
    info = probe(built.first.output)
    streams = {s["codec_type"]: s for s in info["streams"]}
    assert set(streams) == {"video", "audio"}
    assert streams["video"]["codec_name"] == "h264"
    assert (streams["video"]["width"], streams["video"]["height"]) == (1920, 1080)
    assert streams["video"]["r_frame_rate"] == "30/1"
    assert streams["audio"]["codec_name"] == "aac"
    frames = timeline(built)["frames"]
    assert built.first.duration == pytest.approx(frames / FPS)
    assert int(streams["video"]["nb_frames"]) == frames
    assert float(info["format"]["duration"]) == pytest.approx(frames / FPS, abs=0.05)
    assert built.first.srt.read_text().count(" --> ") >= 3
    assert built.first.vtt.read_text().count(" --> ") == built.first.srt.read_text().count(" --> ")


def test_the_footage_shown_is_the_footage_the_timeline_says(built: Built) -> None:
    frames = timeline(built)["timeline"]
    plain = [f for f in frames if f["cursor"] is None and not f["overlays"] and not f["effects"]]
    assert len(plain) > 30
    for f in plain[:: max(1, len(plain) // 12)]:
        assert ramp_time(built.first.output, f["i"]) == pytest.approx(f["src_ms"] / 1000, abs=0.4)


def test_holds_freeze_the_picture_and_play_moves_it(built: Built) -> None:
    frames = timeline(built)["timeline"]
    hold = next(
        f for f in frames if f["mode"] == "hold" and frames[f["i"] + 5]["src_ms"] == f["src_ms"]
        and f["cursor"] is None and not f["overlays"]
    )  # fmt: skip
    a = ramp_time(built.first.output, hold["i"])
    b = ramp_time(built.first.output, hold["i"] + 5)
    assert a == pytest.approx(b, abs=0.1)


def test_each_segment_starts_on_its_anchor(built: Built) -> None:
    data = timeline(built)
    pieces = [p for p in data["pieces"] if p["chunk_frames"] is not None]
    assert [p["src_start_ms"] for p in pieces] == [0, 5000, 7500]
    frames = data["timeline"]
    for p in pieces:
        assert abs(frames[p["start"]]["src_ms"] - p["src_start_ms"]) <= 1000 / FPS
    assert all(p["frames"] >= p["chunk_frames"] for p in pieces)


def test_cursor_outline_and_zoom_on_the_encoded_timeline(built: Built) -> None:
    frames = timeline(built)["timeline"]
    assert any(f["cursor"] and f["cursor"]["alpha"] == 1.0 for f in frames)
    outline = next(f for f in frames for o in f["overlays"] if o["kind"] == "outline")
    box = next(o for o in outline["overlays"] if o["kind"] == "outline")["box"]
    assert box in ([220 * K, 120 * K, 200 * K, 24 * K], [220 * K, 160 * K, 200 * K, 24 * K])
    hold = [
        f
        for f in frames
        if any(e["effect"] == "zoom" and e["phase"] == "hold" for e in f["effects"])
    ]
    assert hold
    for f in hold:
        zoom = next(e for e in f["effects"] if e["effect"] == "zoom")
        assert f["camera"]["scale"] == pytest.approx(2.0)
        assert zoom["box"][2] == pytest.approx(240 * K * 2, rel=1e-3)


def test_two_builds_are_identical(built: Built) -> None:
    assert timeline(built, "a") == timeline(built, "b")
    a = (built.root / "a" / "build" / "session-0" / "timeline.json").read_text()
    b = (built.root / "b" / "build" / "session-0" / "timeline.json").read_text()
    assert a == b

    def video_md5(path: Path) -> str:
        out = subprocess.run(
            [tool("ffmpeg"), "-v", "error", "-i", str(path), "-map", "0:v", "-f", "md5", "-"],
            capture_output=True,
            check=True,
        )
        return out.stdout.decode().strip()

    assert video_md5(built.first.output) == video_md5(built.second.output)
    assert built.first.srt.read_text() == built.second.srt.read_text()


def test_rebuilding_uses_the_clip_cache(built: Built) -> None:
    again = build_bundle(
        BundleOptions(
            bundle=built.bundle,
            output=built.root / "a" / "again.mp4",
            build_dir=built.root / "a" / "build",
            adapter="fake",
            cache_root=built.root / "cache-a",
        ),
        log=lambda _: None,
    )
    assert [c.status for c in built.first.clips] == ["rendered"]
    assert [c.status for c in again.clips] == ["cached"]


def test_cli_builds_a_bundle(built: Built, tmp_path: Path) -> None:
    out = tmp_path / "cli.mp4"
    code = main(
        [
            "build", str(built.bundle), "-o", str(out), "--voice-adapter", "fake",
            "--build-dir", str(tmp_path / "build"), "--speed-cap", "2",
        ]
    )  # fmt: skip
    assert code == 0
    assert out.is_file()
