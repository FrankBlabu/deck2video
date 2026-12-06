# deck2video

Narrated talk videos from a slide deck (and from recorded demos, see [Narrated demo recordings](#narrated-demo-recordings-bundles) and [Reels](#reels)). Every input is text: the slides, their speaker notes
and a few lines of cues per slide. The tool narrates the notes, renders each slide in its real
CSS in headless Chromium, plays effects (zoom, pan, spotlight, outline, pulse, reveal) on the
words being spoken, and assembles an MP4 with subtitles.

It is a deterministic pipeline: an agent may *write* the cues, but `deck2video` validates them,
renders them and is the judge. Two builds from the same inputs produce the same frames.

```text
deck/ ──check──▶ notes ──ElevenLabs──▶ audio + word timestamps
                  cues ──────────────▶ effect timing (anchor word → frame)
               slides ──Chromium, virtual clock──▶ frames ──ffmpeg──▶ talk.mp4 + .srt + .vtt
                                                                   └─▶ build/<id>/timeline.json
```

A six-slide introduction to the principles is in [docs/intro](docs/intro): the
[PDF](docs/intro/deck2video-intro.pdf), its [narration](docs/intro/narration.md), and the deck itself
(in this tool's own input format, so `deck2video build docs/intro` turns it into a video).
`python3 docs/intro/make_pdf.py` rebuilds the PDF and the narration text from the slides.

## Install

Requirements: Python ≥ 3.12, [uv](https://docs.astral.sh/uv/), ffmpeg, and an
[ElevenLabs](https://elevenlabs.io) API key for narration.

```bash
git clone https://github.com/FrankBlabu/deck2video && cd deck2video
uv sync
uv run playwright install --with-deps chromium   # headless Chromium for rendering
sudo apt-get install -y ffmpeg                    # or: brew install ffmpeg
export ELEVENLABS_API_KEY=…                       # never put the key in a file in the deck
```

## Quick start

```bash
uv run deck2video check path/to/deck                       # validate, no rendering
uv run deck2video build path/to/deck --slides scale -o scale.mp4   # prototype one slide
uv run deck2video build path/to/deck -o talk.mp4 --best    # full talk, final quality
uv run deck2video build tests/fixtures/deck --voice-adapter fake -o demo.mp4  # offline demo
```

`build` always runs `check` first and stops on any problem. It writes `talk.mp4`, `talk.srt`,
`talk.vtt`, and `build/<slide>/timeline.json` for every slide.

## Input format

A deck folder as exported from the Slides artifact:

```text
deck/
├── project/
│   ├── deck.json            # "order": slide ids; "faces": Google Fonts families
│   ├── deck.css             # shared styles
│   └── slides/<id>.html     # one <section id="<id>"> per slide, 1920×1080
├── assets.json              # {"<asset id>": "assets/picture.png"} for /_blob/<id> references
└── cues/<id>.yaml           # optional, one per slide
```

- **Narration** is the slide's last child, `<aside>`. Its text is read exactly as written.
- **Hidden slides** (`<section hidden>`) are skipped.
- **Images** are referenced as `/_blob/<id>` and resolved through `assets.json` (paths
  relative to it; `project/assets.json` also works).
- **Fonts**: each `faces` entry (`{"family": …, "href": "https://fonts.googleapis.com/css2?…"}`,
  or a plain family name) is downloaded once into `~/.cache/deck2video/fonts` and served
  locally. Every other network request during rendering is blocked and fails the build — a
  fallback font would shift line breaks.
- **Slides elements**: `<x-shape>` and `<x-connector>` are drawn at render time.
- **The deck is never modified.** If a cue cannot target something, `check` says so; fix the
  cue, not the slide.

## Cues

A cue file is a list. Every cue has:

| key      | meaning                                                                 | default |
|----------|-------------------------------------------------------------------------|---------|
| `at`     | anchor phrase from the note; must occur **exactly once**                | –       |
| `effect` | one of `zoom`, `pan`, `spotlight`, `outline`, `pulse`, `reveal`         | –       |
| `target` | CSS selector; must match **exactly one** element of the slide           | –       |
| `hold`   | seconds the effect stays fully on (`2.5s`, `500ms` or a number)         | `2s`    |
| `ease`   | seconds to ease in, and again to ease out                               | `0.4s`  |

The cue starts on the first word of its anchor, at that word's timestamp in the narration,
within one frame. Anchors are matched word by word, ignoring case, surrounding punctuation and
typographic quotes. Selectors are evaluated like the browser does (`tbody` is implied in
tables; `svg circle:nth-of-type(4)` works); the narration `<aside>` is never a target.

### `zoom` — the camera moves in on the target

```yaml
- at: "nearly two thirds at a thousand"
  effect: zoom
  target: "svg circle:nth-of-type(4)"
  scale: 1.8          # 1 < scale ≤ 6, default 1.6
  hold: 2.5s
```

The target's box grows by exactly `scale`; the slide always fills the frame.

### `pan` — the camera glides across the target

```yaml
- at: "from left to right"
  effect: pan
  target: ".timeline"
  scale: 1.4                 # default 1.4
  direction: horizontal      # or vertical
  hold: 3s                   # duration of the glide, default 3s
```

### `spotlight` — everything else is dimmed

```yaml
- at: "The dashed blue line"
  effect: spotlight
  target: "svg polyline:nth-of-type(1)"
  dim: 0.65        # opacity of the darkening, default 0.65
  padding: 16      # px around the target, default 16
```

### `outline` — a frame is drawn around the target

```yaml
- at: "the formula"
  effect: outline
  target: "p.code"
  color: "#E07B28"   # default
  width: 6           # px, default 6
  padding: 12        # px, default 12
```

### `pulse` — a ring pulses around the target

```yaml
- at: "the orange ring"
  effect: pulse
  target: "svg rect:nth-of-type(1)"
  count: 2           # 1–6 pulses, never faster than two per second
  color: "#E07B28"
```

### `reveal` — children appear one after another

```yaml
- at: "There are three steps"
  effect: reveal
  target: "ul.list"    # its child elements are hidden until the cue
  step: 0.8s           # time between two children, default 0.6s
```

`reveal` controls the opacity of the target's children from the start of the slide.

Highlights (`spotlight`, `outline`, `pulse`) stack. The camera effects (`zoom`, `pan`) share
one camera: when two overlap, the later one takes over.

## Narrated demo recordings (bundles)

`deck2video check|build <bundle-dir>` narrates and retimes a recorded demo. A **narration
bundle** is what the recorder exports: one recording per app session plus `timeline.json`
(waypoints, UI events with on-screen boxes, narration segments anchored to events). The only
contract is [`schemas/narration-bundle.v2.schema.json`](schemas/narration-bundle.v2.schema.json):
version 2 is read, any other `schema_version` is a `check` error. The bundle is never modified.

```text
bundle/
├── timeline.json         # schema_version 2
├── session-0.webm        # 16:9 recording, times in ms from its first frame, no audio
└── cues/<segment id>.yaml  # optional (or --cues DIR): effects, see below
```

```bash
uv run deck2video check bundle                       # schema, boxes in frame, anchors exist
uv run deck2video build bundle --voice-adapter fake -o demo.mp4
```

The recording is footage, the timeline is the script: deck2video retimes footage to the script,
deterministically, and never invents what the timeline does not contain.

**Narration.** Each narration segment (a waypoint's words, or one beat) is narrated on its own
through the usual adapters, cache and word timestamps. Segment id = the waypoint id, or
`<waypoint id>#<n>` for its n-th further segment; it names the cue file.

**Retiming** (`deck2video.retime`, a pure function, tested for its properties):

- *Anchor, then hold.* The footage is cut into pieces at the narration anchors; piece *k* starts on
  the first word of segment *k* (within one frame), plays its action at recorded pace and holds
  its last frame until the words end. The action is on screen while its sentence is spoken.
- *Speed-up.* When a piece's footage is longer than its words it plays faster, up to
  `--speed-cap` (default 4×, 1–16); if still longer, silence follows the words until the piece
  ends. Footage is never cut and never plays backwards. Footage before the first anchor plays at
  `footage / 2 s` clamped to 1..cap, so a 200 ms dialog fill stays readable and a 20 s recompute
  is a short wait.
- *Time-lapse marker.* A "4×" chip is drawn while the speed is above 1.5×.
- *Dwell.* In a single-bundle build every event is held 0.7 s, narrated or not (reels hold only
  the events their beats name, see *Hold policy*); consecutive field commits of one dialog
  are one hold (0.3 s longer per further field) before the next event.
- *Lead and tail* are holds of the first and last frame (`--lead`, `--tail`); segments are
  separated by 0.25 s; app-session boundaries dip through black (0.3 s).

**Overlays.** A synthetic cursor travels to every `pointer` and is there on the event's frame; a
committed dialog field gets an outline and a chip (`Method: Gauss`) until its group's hold ends; an
event without pointer or commit shows its caption as a chip. Everything comes from the timeline.

**Decisions.** Decoding vs. an ffmpeg graph: each run of frames is its own ffmpeg call with an
accurately seeked input (`-ss` before `-i`, no whole-recording buffering). Runs with nothing drawn
on them are encoded by ffmpeg alone; runs with a cursor, chip, camera, effect or fade are decoded
to PNG, composed in Chromium on the slide page structure and encoded from the screenshots.
Determinism is checked on the text twin and on an md5 of the decoded output video. Chips use
the system sans-serif font, so frames are reproducible per machine, not across font sets.

**Text twin.** `build/session-<n>/timeline.json`: per output frame the source time in the
recording, mode (`play`/`hold`), speed, cursor, overlays with their boxes, camera and effects.

### Cues on footage

The effect set is the same as for slides (`zoom`, `pan`, `spotlight`, `outline`, `pulse`; `reveal`
is a `check` error: footage has no child elements). Only the target differs; the cue's `at` is
an anchor phrase of the segment's narration:

| target | resolves to |
|--------|-------------|
| `event:<event id>` or `event:<event id>@<action>` | the event's `box`; must name exactly one event (an ambiguous one lists the actions); a `null` box is an error; the event must lie in the cue's own segment |
| `element:<display name>@<waypoint id>` | the on-screen box of a 3D element at the waypoint's end (the last `@` separates the waypoint); exactly one entry |

```yaml
# cues/set-method.yaml
- at: "collects the settings"
  effect: zoom
  target: "event:dialog:method@opened"
  scale: 2
```

The camera crops and scales recorded frames and never shows anything outside the recording. **Limit:**
the box is taken at the event's time (an element's at its waypoint's end) and is static for the
cue; a target that moves during the cue (dragged dialog, camera move) is out of scope.

### Smoke test against a real bundle

Real bundles (about 200 MB per ten minutes) are never committed. After a Horizon export:
`deck2video check <bundle>`, then `deck2video build <bundle> --voice-adapter fake -o /tmp/d.mp4`
and read `build/session-0/timeline.json` (anchors, speeds, `max_speed`) before spending
ElevenLabs characters.

## Reels

A reel is a cut list over stamped footage: it authors words and selections, never pixels.
`deck2video check|build <reel-dir>` where the folder holds `reel.yaml`:

```yaml
deck: ../cards              # slide deck folder, relative to the reel
speed_cap: 4                # 1–16, every clip
fade: 0.3                   # seconds a transition lasts
items:
  - slide: title            # a slide id of `deck`
  - bundle: ../bundles/plan-driven-inspection
    from: import-mbd        # first waypoint, inclusive
    to: iso-review          # last waypoint, inclusive, same session
    chapter: Import         # optional chip, identical on slides and clips
    narration: >
      One import brings the part and its plan.
      [[dialog:mutation-dialog@opened]] Where the file is incomplete, Horizon says so.
  - slide: closing
```

- A clip is narrated with **one request** for its whole text (the bundle's own narration is not
  used). A beat `[[<event id>]]` or `[[<event id>@<action>]]` makes the words after it start on that
  event; it must resolve to exactly one event inside `[from.start, to.end]`, beats in time order
  (an ambiguous one lists the actions). Without beats the clip is one piece.
- `check` validates every reference and prints, per item and in total, the footage length and the
  **projected range** with no render: narration at 2.6 words/s plus pads, against the footage at the
  cap (low) and at recorded pace (high). It fails a narration over the model's request limit
  (`eleven_v4`: 100,000 characters; `eleven_v3`: 5,000). Mixed commits among the clips are reported, not rejected.
- `build` cuts each clip at its waypoint boundaries, retimes it as above, renders slides as
  before (same cache) and joins everything in **one voice**: each request carries the text of its
  neighbours (items n−1 and n+1, up to 400 characters) as ElevenLabs `previous_text` /
  `next_text`. *eleven_v3 is deliberately sent nothing*: the API rejects the fields for it (400
  `unsupported_model`); models that take them (`eleven_v4`, `eleven_multilingual_v2`,
  `eleven_turbo_v2_5`, `eleven_flash_v2_5`) get them. No other model is
  substituted silently. Context is part of the narration cache key.
- `chapter` is a small chip drawn over every frame, never part of the footage (ffmpeg overlays it
  on plain runs, Chromium draws it elsewhere).
- Output: `reel.mp4`, `.srt`, `.vtt`, `build/<nn>-<id>/timeline.json` per item and
  `build/reel-index.json` (per clip: bundle `demo`, waypoint range, `commit_sha`, `captured_at`,
  maximum speed; plus `mixed_commits`).
- **Provenance on the closing slide.** Put `<span data-d2v-provenance></span>` in the slide; at
  render time (the slide file is not changed) it becomes *recorded from build 0123abc (captured
  2026-01-02)* (several builds are listed). No hash is ever typed by hand.
- **Idle cuts.** Recorded walks wait on computation; a speed-up hides that badly, so a reel
  removes such waits openly:

  ```yaml
  skip_idle: 5      # reel default (s); a clip may set its own, or `false`
  keep_idle: 1.0    # seconds kept on each side of a cut
  ```

  *Idle* is a stretch of a clip's footage with no bundle event for longer than `skip_idle`
  (the clip's start and end bound a stretch); it is computed from the timeline, so it survives a
  re-recording. A cut keeps `keep_idle` seconds at each end of the stretch. The join is visible: a
  0.25 s dip through black and a chip "⏭ 81 s" (the time removed) for about 1.5 s; nothing is cut
  without the chip. A cut never removes an event, so every beat still resolves; the retime runs on
  the footage after the cuts. `check` lists every cut (from, to, seconds removed) and the
  projection includes them; `reel-index.json` records them per clip.
- **Hold policy.** A hold is something the narration asks for. In a reel only the events a beat
  names (`[[<event id>@<action>]]`) freeze the picture; every other event is still drawn (cursor,
  outline, chip, shown for `dwell` seconds) but plays at the clip's retimed speed, so a 1,000-event
  act no longer holds for minutes:

  ```yaml
  hold: beats       # reel default: beats | all (every event, as a single bundle) | none
  dwell: 0.7        # seconds a hold lasts, and an unheld event's chip stays
  ```

  A clip may set its own `hold` and `dwell`. The single-bundle build keeps `all`. `check` projects
  with the same policy, and idle cuts work unchanged: the gaps between unheld events count as
  footage. Bundles are never modified.
- A clip may start at a waypoint that began before the recording (`start_ms < 0`, e.g.
  `cold-start`): its start is clamped to the first frame.
- **Shots: a clip as cut footage.** A clip may list `shots` instead of being retimed. *A clip is a
  list of shots over stamped footage: it cuts, it does not speed up.*

  ```yaml
  fade: 0.4
  fade_mode: cross        # dip (through black, the default) | cross (a dissolve)
  overlays: none          # all (default) | none | a list of cursor, fields, captions, speed, idle, chapter
  items:
    - bundle: ../bundles/plan-driven-inspection
      from: import-mbd
      to: iso-review
      narration: >
        One import brings the part and its plan.
        [[dialog:mutation-dialog@opened]] Where the file is incomplete, Horizon says so.
      shots:
        - at: gesture:import-button     # an event id (id or id@action) or a waypoint id
          offset: -300                  # ms from the anchor to the shot's first frame
          length: 2500                  # ms of footage
        - at: dialog:mutation-dialog@opened
          length: 3000
          slow: 0.5                     # at most 1: half speed doubles the frames
          hold_last: 600                # ms the last frame is held
      overlays: [cursor]                # an item overrides the reel setting
  ```

  Shots play in order and are joined by the reel's transition. Without `shots` a clip behaves as
  before. `check` fails an unknown anchor, an ambiguous event, a shot outside the clip's waypoint
  range (so also outside the footage), a shot that starts before the previous one ends, and a beat
  that falls in footage the shots cut; the projection is the shots' length (no speed range, no
  idle cuts). The narration starts on the first shot; a beat starts its words on the frame where
  its event plays, never before the previous words have ended. If the words outlast the shots the
  last frame is held; if they end sooner, silence follows.
- **Transitions.** `fade_mode: dip` fades every clip through black at its ends (and each join of
  its shots). `cross` dissolves between shots, between clips and between slides: the last frames
  of an item blend into the next item's first frame, so no length changes and the audio stays in
  step (only the reel's first and last item still fade from and to black). The cached segments are
  not touched.
- **Overlays.** `overlays: none` gives voice-only video: no cursor, field outlines, caption chips,
  speed marker, idle chip or chapter chip, while events still anchor beats and shots (`hold: none`
  does not do this: unheld events keep their cursor and chip). A list keeps only those kinds.
  A clip may override the reel's setting.
- Not covered yet: a slow zoom over a shot, and cues inside reel clips.

## Narration adapters

| adapter      | use                                                         |
|--------------|-------------------------------------------------------------|
| `elevenlabs` | default. Text-to-speech **with timestamps** (model `eleven_v4`); each note is read in one request, and the character alignment is turned into word timestamps. |
| `local`      | [Piper](https://github.com/OHF-Voice/piper1-gpl) neural TTS, offline after a one-time voice download; word timestamps by forced alignment. `pip install 'deck2video[local]'` |
| `recorded`   | your own recording per slide; word timestamps by forced alignment. `pip install 'deck2video[recorded]'` |
| `fake`       | offline tones with computed timestamps, for tests, CI and layout work. |

Choose one with `--voice-adapter`.

Narration is cached under `~/.cache/deck2video/tts` by a hash of the text, voice, model and
settings, so a rebuild never pays for the same sentence twice. The API key is read only from
`ELEVENLABS_API_KEY`, sent only in the request header, and never logged or cached.

### Adding or changing a voice

1. Pick a voice in the ElevenLabs voice library and copy its **voice id**.
2. Use it for one build with `--voice <id>`, or for all builds with
   `export ELEVENLABS_VOICE_ID=<id>`. The model is `eleven_v4` unless
   `--model` / `ELEVENLABS_MODEL_ID` say otherwise (`eleven_multilingual_v2` is the older,
   less expressive alternative). `eleven_v3` still works, but cannot do context stitching and
   reads at most 5,000 characters.
3. Prototype on one or two slides (`--slides a,b`) before the whole deck: a changed voice
   re-narrates every slide, which costs ElevenLabs characters.

Without `--voice` the built-in default is the premade voice "George"
(`JBFqnCBsd6RMkjVDRZzb`).

### The `local` voice (Piper)

```bash
uv sync --extra local
uv run deck2video build deck --voice-adapter local -o talk.mp4                  # en_US-lessac-medium
uv run deck2video build deck --voice-adapter local --voice en_GB-alan-medium -o talk.mp4
```

`--voice` takes a [Piper voice name](https://huggingface.co/rhasspy/piper-voices). The voice
(about 60 MB) and the alignment model are downloaded once from Hugging Face into
`~/.cache/deck2video/`; after that everything runs offline on the CPU.

Licensing: `piper-tts` is GPL-3.0-or-later and each Piper voice has its own licence (see the
voice's model card). It is an optional extra; deck2video itself stays Apache-2.0 and does not
bundle Piper.

### The `recorded` voice (your own recordings)

Record each slide's note as written and save it as `recordings/<slide id>.wav` in the deck
(`.mp3`, `.m4a`, `.flac` and `.ogg` work too; `--recordings DIR` points elsewhere):

```text
deck/recordings/scale.wav
deck/recordings/horizon-forge.m4a
```

```bash
uv sync --extra recorded
uv run deck2video build deck --voice-adapter recorded -o talk.mp4
```

A missing or doubled recording stops the build before anything is rendered. Re-recording a
slide re-aligns only that slide.

### Forced alignment

`local` and `recorded` get word timestamps the same way: Whisper (faster-whisper, CPU)
transcribes the audio with word timings, and the transcript is matched to the note word by
word. Words heard as written take Whisper's times; a differently written run ("1,000" for "a
thousand") shares the time of what was heard; words Whisper missed are spread over the gap
between their neighbours; words it invented are ignored. The model is `base.en` by default;
`--align-model small.en` (or `DECK2VIDEO_ALIGN_MODEL`) is more accurate and slower.

### Writing an adapter

A new adapter implements `deck2video.tts.TTSAdapter`: `identity()`, everything that changes the
audio (hashed into the cache key, never a secret), and `synthesize(text, slide_id)`, which
returns audio plus one `Word(text, start, end)` per whitespace-separated word of the text.
Register it in `deck2video.tts.get_adapter`.

## Output, timing and determinism

- **Video**: 1920×1080, 30 fps, H.264 (yuv420p) + AAC. `-preset veryfast` by default;
  `--best` for the final render.
- **Slide length** = narration + pad: `--lead` (0.3 s) of silence before the note and
  `--tail` (0.9 s) after it, rounded to the frame grid.
- **Fades**: a slide with `data-transition` fades to black at its end; the next one fades in.
- **Subtitles**: `.srt` and `.vtt` from the same word timestamps (≤ 2 lines × 42 characters,
  ≤ 6 s, split at sentence ends).
- **Virtual clock**: nothing runs in real time. Every CSS animation, transition, Web Animation
  and SVG animation is paused and set to the frame's time; `performance.now`, `Date`,
  `requestAnimationFrame` and timers follow the same clock. The slide's own arrival animations
  (`.rise`) play on that clock.
- **Incremental builds**: each slide's segment is cached under `build/cache/segments/` by a
  hash of its HTML, CSS, assets, fonts, note, cues, voice, timing, quality and the tool
  version. Editing one note rebuilds one slide.

## The text twin: `timeline.json`

Every build writes `build/<id>/timeline.json` (and `frames.sha256`, one hash per frame).
For each frame it records the camera and every active effect with its phase, progress and the
target's bounding box on the 1920×1080 frame. Tests and agents read this instead of pixels:

```json
{"i": 1396, "t": 46.5333, "camera": {"scale": 1.8, "tx": -1536.0, "ty": -355.12},
 "effects": [{"cue": 3, "effect": "zoom", "target": "svg circle:nth-of-type(4)",
              "phase": "hold", "progress": 1.0, "box": [1189.54, 522.21, 32.4, 32.4]}]}
```

## Writing cues with an agent

1. `deck2video check deck` — learn the slide ids.
2. Read a slide's `<aside>` and markup; write `cues/<id>.yaml` with anchors copied from the
   note and selectors for single elements.
3. `deck2video check deck --slides <id>` until it prints `ok`; every error names the file, the
   cue number and what to change.
4. `deck2video build deck --slides <id> --voice-adapter fake` and read
   `build/<id>/timeline.json` to confirm timing and boxes, then build with the real voice.

## Rules and where they are enforced

| rule | enforced by |
|------|-------------|
| deck layout, one `<section>` per slide, `<aside>` last and non-empty, assets resolve | `check` (`tests/test_deck.py`) |
| anchor occurs exactly once; selector matches exactly one element; closed effect set; valid values | `check` (`tests/test_cues.py`) |
| cue starts within one frame of its anchor word | `tests/test_effects.py`, `tests/test_integration.py` |
| zoom target's box scales by `scale` | `tests/test_effects.py`, `tests/test_integration.py` |
| slide length = audio + pad; H.264 + AAC, 1920×1080, 30 fps | `tests/test_assemble.py`, `tests/test_integration.py` |
| no network while rendering; fonts are local | build error (`tests/test_fonts_render.py`) |
| the deck is never modified | `tests/test_deck.py`, `tests/test_fonts_render.py`, `tests/test_integration.py` |
| animations follow the virtual clock | `tests/test_clock.py` |
| two builds produce identical timelines and frames | `tests/test_integration.py` |
| editing one note rebuilds one slide | `tests/test_build.py` |
| bundle schema version 2 only; anchors, boxes and recordings are valid | `check` (`tests/test_bundle.py`) |
| retime is monotone, anchors land on their frame, holds cover narration deficits, speed cap holds | `tests/test_retime.py` |
| every event is visible; cursor at the click on the event's frame; outline box = event box | `tests/test_clip.py` |
| cue targets `event:` / `element:`; `reveal` on footage, unknown or out-of-segment target rejected | `check` (`tests/test_footage_cues.py`) |
| zoom scales the event box by `scale`; cue starts within one frame of its anchor word; camera stays inside the recording | `tests/test_clip.py`, `tests/test_screencast.py` |
| a bundle builds to MP4; footage shown = footage in the text twin; two builds identical | `tests/test_screencast.py` |
| reel references, beats, request limit; projection; unknown bundle/waypoint, `to` before `from` | `check` (`tests/test_reel.py`) |
| shots: exact source frames, slow motion, held frame, dip and dissolve joins; `overlays: none`; shot anchor, range and order errors | `tests/test_shots.py`, `tests/test_reel.py` |
| neighbour text in every request; clip cut at waypoint boundaries; projection contains built durations | `tests/test_reel_build.py` |

## Development

```bash
uv sync
scripts/check                  # ruff, format, mypy, all tests: run before every PR
scripts/check --fast           # the same without the browser tests
scripts/install-hooks          # once per clone: a pre-push hook runs scripts/check
uv run pytest -m live          # also calls the real ElevenLabs API (needs the key)
DECK2VIDEO_TEST_LOCAL_MODELS=1 uv run pytest -m live   # real Piper + Whisper (downloads models)
```

All checks run **locally** (`scripts/check`) before a pull request; pull requests are not built
in CI. CI only runs on pushes to `main` as a safety net: lint, format, types and the tests that
need no browser (the Chromium-based tests run locally).

## License

Apache-2.0
