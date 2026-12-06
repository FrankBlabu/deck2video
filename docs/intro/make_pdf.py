#!/usr/bin/env python3
"""Build ``deck2video-intro.pdf`` and ``narration.md`` from ``project/`` (stdlib + Chrome only).

    python3 docs/intro/make_pdf.py            # needs google-chrome / chromium on PATH

The slides are the deck2video input (``project/``): ``deck2video build docs/intro`` makes the
narrated video from the same files. This script only prints the slides and extracts the notes.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
PROJECT = HERE / "project"
ASIDE = re.compile(r"\s*<aside>(.*?)</aside>", re.S)


def main() -> int:
    deck = json.loads((PROJECT / "deck.json").read_text(encoding="utf-8"))
    css = (PROJECT / "deck.css").read_text(encoding="utf-8")
    slides, notes = [], []
    for slide_id in deck["order"]:
        source = (PROJECT / "slides" / f"{slide_id}.html").read_text(encoding="utf-8")
        match = ASIDE.search(source)
        notes.append((slide_id, html.unescape(match.group(1)).strip() if match else ""))
        slides.append(ASIDE.sub("", source))
    page = (
        "<!doctype html><meta charset=utf-8><style>"
        "@page{size:1920px 1080px;margin:0}html,body{margin:0}"
        "section{width:1920px;height:1080px;box-sizing:border-box;position:relative;"
        "overflow:hidden;break-after:page}"
        f"{css}</style>" + "\n".join(slides)
    )
    out = HERE / "deck2video-intro.pdf"
    chrome = next(
        (p for n in ("google-chrome", "chromium", "chromium-browser") if (p := shutil.which(n))),
        None,
    )
    if chrome is None:
        print("no Chrome or Chromium on PATH", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "print.html"
        src.write_text(page, encoding="utf-8")
        subprocess.run(
            [chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--no-pdf-header-footer",
             f"--print-to-pdf={out}", src.as_uri()],
            check=True,
            capture_output=True,
        )
    lines = [f"# {deck['title']}: narration", ""]
    for n, (slide_id, text) in enumerate(notes, 1):
        lines += [f"## {n}. {slide_id}", "", text, ""]
    (HERE / "narration.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {out.relative_to(HERE.parent.parent)} and narration.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
