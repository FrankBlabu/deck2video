"""Generated narration bundles for tests (the schema file is the contract; nothing is copied
from a real recording)."""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

W, H = 640, 360
RAMP_SECONDS = 12.0
RAMP = 64
"""The bottom-right block of the footage is a grey ramp of the source time (0 -> RAMP_SECONDS)."""


def timeline() -> dict[str, Any]:
    def box(x: int, y: int, w: int, h: int) -> dict[str, int]:
        return {"x": x, "y": y, "width": w, "height": h}

    return {
        "schema_version": 2,
        "demo": "fixture-demo",
        "name": "Fixture demo",
        "provenance": {
            "commit_sha": "0123456789abcdef0123456789abcdef01234567",
            "dirty": False,
            "branch": "main",
            "run_kind": "headed",
            "captured_at": "2026-01-02T03:04:05Z",
            "capture": {"width": W, "height": H, "device_scale_factor": 1, "display": "virtual"},
        },
        "capture": {"width": W, "height": H, "device_scale_factor": 1, "display": "virtual"},
        "inputs_digest": "sha256:" + "ab" * 32,
        "sessions": [
            {
                "index": 0,
                "recording": "session-0.webm",
                "width": W,
                "height": H,
                "origin": "first-frame",
                "waypoints": [
                    {
                        "id": "open-menu",
                        "title": "Open the menu",
                        "caption": "Open the menu",
                        "start_ms": 0,
                        "end_ms": 5000,
                        "elements": [],
                    },
                    {
                        "id": "set-method",
                        "title": "Set the method",
                        "caption": "Set the method",
                        "start_ms": 5000,
                        "end_ms": 12000,
                        "elements": [
                            {
                                "name": "Flatness",
                                "role": "characteristic",
                                "box": box(400, 40, 120, 40),
                            },
                            {"name": "Sector 3", "role": "region", "box": box(300, 200, 100, 80)},
                        ],
                    },
                ],
                "events": [
                    {
                        "kind": "gesture",
                        "id": "gesture:menu",
                        "action": "clicked",
                        "waypoint_id": "open-menu",
                        "time_ms": 1000,
                        "box": box(20, 20, 100, 30),
                        "caption": "Click Analysis",
                        "pointer": {"x": 60, "y": 35},
                    },
                    {
                        "kind": "dialog",
                        "id": "dialog:method",
                        "action": "opened",
                        "waypoint_id": "set-method",
                        "time_ms": 5500,
                        "box": box(200, 100, 240, 160),
                        "caption": "Method dialog",
                    },
                    {
                        "kind": "dialog",
                        "id": "dialog:method",
                        "action": "committed",
                        "waypoint_id": "set-method",
                        "time_ms": 6000,
                        "box": box(220, 120, 200, 24),
                        "caption": "Method set",
                        "label": "Method",
                        "value": "Gauss",
                        "field_id": "method",
                        "pointer": {"x": 300, "y": 132},
                    },
                    {
                        "kind": "dialog",
                        "id": "dialog:method",
                        "action": "committed",
                        "waypoint_id": "set-method",
                        "time_ms": 6600,
                        "box": box(220, 160, 200, 24),
                        "caption": "Tolerance set",
                        "label": "Tolerance",
                        "value": "0.01",
                        "field_id": "tolerance",
                        "pointer": {"x": 300, "y": 172},
                    },
                    {
                        "kind": "dialog",
                        "id": "dialog:method",
                        "action": "submitted",
                        "waypoint_id": "set-method",
                        "time_ms": 7500,
                        "box": box(380, 230, 50, 24),
                        "caption": "OK",
                        "pointer": {"x": 405, "y": 242},
                    },
                    {
                        "kind": "command",
                        "id": "command:recompute",
                        "action": "executed",
                        "waypoint_id": "set-method",
                        "time_ms": 8000,
                        "box": None,
                        "caption": "Recompute",
                    },
                ],
                "narration": [
                    {
                        "waypoint_id": "open-menu",
                        "kind": "waypoint",
                        "at_ms": 0,
                        "text": "Open the analysis menu.",
                    },
                    {
                        "waypoint_id": "set-method",
                        "kind": "waypoint",
                        "at_ms": 5000,
                        "text": "Now the method dialog collects the settings.",
                    },
                    {
                        "waypoint_id": "set-method",
                        "kind": "beat",
                        "at_ms": 7500,
                        "text": "Confirming starts the recompute, and the flatness value is the verdict.",
                        "anchor": "Confirm",
                        "event_id": "dialog:method",
                    },
                ],
            }
        ],
    }


def write_recording(path: Path, seconds: float = RAMP_SECONDS) -> None:
    """Synthetic footage: ``testsrc`` with a grey ramp of the time in the bottom-right corner."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError("ffmpeg is needed to generate the fixture recording")
    graph = (
        f"testsrc=size={W}x{H}:rate=25:duration={seconds}[bg];"
        f"color=c=black:s={RAMP}x{RAMP}:r=25:duration={seconds},"
        f"format=yuv420p,geq=lum='255*N/(25*{RAMP_SECONDS})':cb=128:cr=128[ramp];"
        f"[bg][ramp]overlay=W-w:H-h,format=yuv420p"
    )
    subprocess.run(
        [
            ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", graph,
            "-c:v", "libvpx", "-b:v", "3M", "-crf", "4", "-g", "25", "-an", str(path),
        ],
        check=True,
    )  # fmt: skip


def make_bundle(
    root: Path,
    *,
    video: bool = False,
    edit: Any = None,
) -> Path:
    """Write ``root/timeline.json`` (and a recording: real if ``video``, else a placeholder).

    ``edit`` may change the timeline dict before it is written.
    """
    root.mkdir(parents=True, exist_ok=True)
    data = copy.deepcopy(timeline())
    if edit is not None:
        edit(data)
    (root / "timeline.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    for s in data["sessions"]:
        target = root / s["recording"]
        if video:
            write_recording(target)
        else:
            target.write_bytes(b"")
    return root
