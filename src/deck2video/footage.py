"""Recorded footage: ffmpeg spans and the browser page that composes the overlays.

A *span* is a run of output frames drawn from one recording: ``play`` (the footage at a constant
speed from a source time) or ``hold`` (one frozen frame). A plain span is encoded by ffmpeg
alone, from an accurately seeked input (``-ss`` before ``-i``). A span with something drawn on
it (cursor, outline, chip, camera, effect, fade) is decoded to PNG frames, composed in
Chromium on the same page structure a slide uses, and encoded from the screenshots.

Both paths normalise the recording to the output grid (30 fps, 1920x1080) and produce exactly
the requested number of frames.
"""

from __future__ import annotations

import html
import os
import shutil
from importlib.resources import files
from pathlib import Path
from types import TracebackType
from typing import Any, Literal

from playwright.sync_api import Browser, Page, Playwright, Route, sync_playwright
from pydantic import BaseModel

from deck2video.assemble import BITEXACT, HEIGHT, WIDTH, Quality
from deck2video.clock import FPS
from deck2video.media import MediaError, probe, run, tool
from deck2video.render import CHROMIUM_ARGS

ORIGIN = "http://deck2video.invalid"
FOOTAGE_JS = "\n".join(
    files("deck2video").joinpath(f"js/{name}.js").read_text(encoding="utf-8")
    for name in ("effects", "footage", "chip")
)

PAGE_CSS = """
html, body { margin: 0; padding: 0; width: 1920px; height: 1080px; overflow: hidden; background: #000; }
#d2v-stage { position: relative; width: 1920px; height: 1080px; overflow: hidden; }
#d2v-camera { position: absolute; left: 0; top: 0; width: 1920px; height: 1080px; }
#d2v-camera > section { position: relative; width: 1920px; height: 1080px; overflow: hidden; }
#d2v-frame { position: absolute; left: 0; top: 0; width: 1920px; height: 1080px; }
[data-d2v-target] { position: absolute; visibility: hidden; pointer-events: none; }
#d2v-overlay, #d2v-marks { position: absolute; left: 0; top: 0; width: 1920px; height: 1080px;
  pointer-events: none; overflow: hidden; }
#d2v-fade { position: absolute; left: 0; top: 0; width: 1920px; height: 1080px; background: #000;
  opacity: 0; pointer-events: none; }
"""


def recording_duration(path: Path) -> float | None:
    """Length of a recording in seconds, ``None`` when the container does not say."""
    try:
        value = probe(path)["format"].get("duration")
    except MediaError:
        return None
    return float(value) if value not in (None, "N/A") else None


def _chain(kind: Literal["play", "hold"], speed: float, frames: int) -> str:
    """Filter chain: ``frames`` output frames on the 30 fps grid, scaled to 1920x1080."""
    if kind == "play":
        head = f"setpts=(PTS-STARTPTS)/{speed:.9f},fps={FPS},tpad=stop={frames}:stop_mode=clone"
    else:
        head = f"trim=end_frame=1,tpad=stop={frames}:stop_mode=clone,setpts=N/({FPS}*TB)"
    return f"{head},scale={WIDTH}:{HEIGHT}:flags=bicubic"


SEEK_MARGIN_MS = 20
"""Seek this far before the wanted time: a seek past the last frame decodes nothing, and the
first frame at or after the seek is then still the frame shown at the wanted time."""


def _input(recording: Path, src_ms: float) -> list[str]:
    seek = max(0.0, src_ms - SEEK_MARGIN_MS)
    return ["-ss", f"{seek / 1000:.3f}", "-i", str(recording)]


class Mix(BaseModel):
    """A dissolve inside a span: its frames blend into the frame at ``src_ms`` (a cross join)."""

    src_ms: float
    n: int
    """Frames of the whole dissolve."""
    offset: int
    """Frames of the dissolve already played before this span's first frame."""


def _mixed(chain: str, frames: int, mix: Mix) -> str:
    """The span's chain with ``mix`` blended on top, from input 1 (a held frame)."""
    w = f"(N+{mix.offset + 1})/{mix.n + 1}"
    return (
        f"[0:v]{chain}[a];[1:v]{_chain('hold', 1.0, frames)}[b];"
        f"[a][b]blend=all_expr='A*(1-{w})+B*{w}'"
    )


def encode_span(
    recording: Path,
    out: Path,
    *,
    kind: Literal["play", "hold"],
    src_ms: float,
    speed: float,
    frames: int,
    quality: Quality,
    overlay: Path | None = None,
    mix: Mix | None = None,
) -> None:
    """A plain span: video-only H.264 segment of exactly ``frames`` frames.

    ``overlay`` is a full-frame transparent PNG laid over every frame (the chapter chip).
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part.mp4")
    chain = _chain(kind, speed, frames)
    inputs = _input(recording, src_ms)
    if mix is not None:
        inputs += _input(recording, mix.src_ms)
    if overlay is None and mix is None:
        graph = ["-vf", f"{chain},format=yuv420p"]
    else:
        base = _mixed(chain, frames, mix) if mix is not None else f"[0:v]{chain}"
        if overlay is None:
            graph = ["-filter_complex", f"{base},format=yuv420p[o]", "-map", "[o]"]
        else:
            n = 2 if mix is not None else 1
            graph = [
                "-i", str(overlay), "-filter_complex",
                f"{base}[v];[v][{n}:v]overlay=0:0:eof_action=repeat,format=yuv420p[o]",
                "-map", "[o]",
            ]  # fmt: skip
    run(
        [
            tool("ffmpeg"), "-v", "error", "-y", *inputs,
            *graph,
            "-frames:v", str(frames), "-r", str(FPS), "-fps_mode", "cfr",
            "-c:v", "libx264", "-preset", quality.preset, "-crf", str(quality.crf),
            "-g", str(FPS * 2), "-threads", "1", "-flags:v", "+bitexact",
            "-an", *BITEXACT, "-movflags", "+faststart", str(tmp),
        ]
    )  # fmt: skip
    tmp.replace(out)


def decode_span(
    recording: Path,
    folder: Path,
    *,
    kind: Literal["play", "hold"],
    src_ms: float,
    speed: float,
    frames: int,
    mix: Mix | None = None,
) -> list[Path]:
    """The span's frames as PNG files ``folder/000001.png`` ... (for the browser)."""
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    chain = _chain(kind, speed, frames)
    if mix is None:
        inputs, graph = _input(recording, src_ms), ["-vf", chain]
    else:
        inputs = [*_input(recording, src_ms), *_input(recording, mix.src_ms)]
        graph = ["-filter_complex", f"{_mixed(chain, frames, mix)}[o]", "-map", "[o]"]
    run(
        [
            tool("ffmpeg"), "-v", "error", "-y", *inputs,
            *graph,
            "-frames:v", str(frames), "-r", str(FPS), "-fps_mode", "cfr",
            "-compression_level", "1", "-threads", "1", "-an", str(folder / "%06d.png"),
        ]
    )  # fmt: skip
    found = sorted(folder.glob("*.png"))
    if len(found) != frames:
        raise MediaError(
            f"{recording.name}: expected {frames} frames from {src_ms} ms, got {len(found)}"
        )
    return found


class FootageRenderer:
    """One browser for a whole build; :meth:`open` makes a page for one clip."""

    def __init__(self) -> None:
        self._pw: Playwright | None = None
        self._browser: Browser | None = None

    def __enter__(self) -> FootageRenderer:
        self._pw = sync_playwright().start()
        exe = os.environ.get("DECK2VIDEO_CHROMIUM")
        self._browser = self._pw.chromium.launch(args=CHROMIUM_ARGS, executable_path=exe or None)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._browser is not None:
            self._browser.close()
        if self._pw is not None:
            self._pw.stop()

    @property
    def browser(self) -> Browser:
        assert self._browser is not None, "use FootageRenderer as a context manager"
        return self._browser

    def chapter_png(self, text: str, out: Path) -> Path:
        """A full-frame transparent PNG with only the chapter chip (for ffmpeg to overlay)."""
        page = self.open({}, chapter=text)
        try:
            page.evaluate(
                """() => {
                    for (const e of [document.documentElement, document.body])
                        e.style.background = 'transparent';
                }"""
            )
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(
                page.page.screenshot(type="png", omit_background=True, animations="allow")
            )
        finally:
            page.close()
        return out

    def open(
        self, targets: dict[str, tuple[float, float, float, float]], chapter: str | None = None
    ) -> FootagePage:
        """A page whose cue targets (``event:...`` / ``element:...``) are boxes on the frame."""
        assert self._browser is not None, "use FootageRenderer as a context manager"
        context = self._browser.new_context(
            viewport={"width": WIDTH, "height": HEIGHT},
            device_scale_factor=1,
            reduced_motion="reduce",
            color_scheme="light",
            locale="en-US",
            timezone_id="UTC",
        )
        return FootagePage(context.new_page(), targets, chapter)


class FootagePage:
    def __init__(
        self,
        page: Page,
        targets: dict[str, tuple[float, float, float, float]],
        chapter: str | None = None,
    ) -> None:
        self.page = page
        self.folder: Path | None = None
        self._shown = 0
        self.blocked: list[str] = []
        boxes = "".join(
            f"<div data-d2v-target='{html.escape(name, quote=True)}' style='left:{x}px;top:{y}px;"
            f"width:{w}px;height:{h}px'></div>"
            for name, (x, y, w, h) in sorted(targets.items())
        )
        document = (
            "<!doctype html><html><head><meta charset='utf-8'>"
            f"<style>{PAGE_CSS}</style><script>{FOOTAGE_JS}</script></head><body>"
            "<div id='d2v-stage'><div id='d2v-camera'><section id='footage'>"
            f"<img id='d2v-frame' alt=''>{boxes}</section></div>"
            "<div id='d2v-overlay'></div><div id='d2v-marks'></div><div id='d2v-fade'></div>"
            "</div></body></html>"
        )

        def handle(route: Route) -> None:
            url = route.request.url
            if url == f"{ORIGIN}/":
                route.fulfill(status=200, content_type="text/html", body=document)
            elif url.startswith(f"{ORIGIN}/f/") and self.folder is not None:
                path = self.folder / url.rsplit("/", 1)[1].split("?", 1)[0]
                if path.is_file():
                    route.fulfill(status=200, content_type="image/png", body=path.read_bytes())
                    return
                route.abort("failed")
            else:
                self.blocked.append(url)
                route.abort("blockedbyclient")

        page.route("**/*", handle)
        page.goto(f"{ORIGIN}/", wait_until="load")
        if chapter:
            page.evaluate("t => window.__d2vDecorate({chapter: t})", chapter)

    def evaluate(self, script: str, arg: Any = None) -> Any:
        return self.page.evaluate(script, arg)

    def show(self, folder: Path, name: str) -> None:
        self.folder = folder
        # a fresh URL every time: the browser would otherwise serve an earlier run's frame
        self._shown += 1
        url = f"{ORIGIN}/f/{name}?n={self._shown}"
        self.page.evaluate("url => window.__d2vfootage.load(url)", url)

    def marks(self, state: dict[str, Any]) -> None:
        self.page.evaluate("s => window.__d2vfootage.marks(s)", state)

    def screenshot(self) -> bytes:
        return self.page.screenshot(type="png", animations="allow", caret="hide")

    def close(self) -> None:
        self.page.context.close()


class LazyRenderer:
    """A :class:`FootageRenderer` that only starts a browser when a frame needs one."""

    def __init__(self) -> None:
        self._renderer: FootageRenderer | None = None

    def get(self) -> FootageRenderer:
        if self._renderer is None:
            self._renderer = FootageRenderer().__enter__()
        return self._renderer

    def close(self) -> None:
        if self._renderer is not None:
            self._renderer.__exit__(None, None, None)
            self._renderer = None
