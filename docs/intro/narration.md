# How deck2video works: narration

## 1. title

deck2video turns a slide deck into a narrated video. You write the slides, the speaker notes and a few lines of cues. The tool does the rest: it speaks the notes, plays effects on the words being said, and gives you an MP4 with subtitles. This short talk covers the basic principles in five slides.

## 2. text

Every input is text. A slide is a section of HTML. Its narration is the aside at the end of the slide, and the tool reads it exactly as written. Cues are a few lines of YAML. Recorded demos come with a timeline of events. Because it is all text, you can diff it, review it and keep it in version control, and no video editor is involved.

## 3. pipeline

The pipeline has four steps. First, check validates every reference and stops on any problem. Second, the notes are turned into speech, and every word comes back with its own timestamp. Third, headless Chromium draws each slide in its real CSS, on a virtual clock rather than wall time. Fourth, ffmpeg joins frames and audio. You get the video, subtitles, and a timeline file per slide that explains every frame.

## 4. cues

Cues make the picture follow the voice. A cue names an anchor phrase from the note, an effect, and a CSS selector for the target. The effect starts on the frame where that phrase is spoken. The phrase must occur exactly once and the selector must match exactly one element, so a cue can never be ambiguous. There are six effects: zoom, pan, spotlight, outline, pulse and reveal.

## 5. deterministic

The core principle is determinism. A person or an AI agent may write the notes and the cues, but deck2video is the judge: it validates them, renders them and reports. It never modifies your deck. Two builds from the same inputs give the same frames. Network access is blocked during rendering, so a missing font cannot silently shift a line break, and narration audio is cached, so a rebuild costs nothing. A cue that cannot find its target is an error, never a guess.

## 6. demos

The same principles carry over to recorded demos. A demo comes with a timeline of events, such as clicks and dialog entries. The footage is retimed to the narration: it plays faster when the words are short, and holds on the last frame when they are long. A beat marker in the text makes the picture stop exactly on a named event. A reel joins clips and slides in one voice, and long idle waits are cut openly, with a visible chip. That is deck2video: text in, narrated video out.
