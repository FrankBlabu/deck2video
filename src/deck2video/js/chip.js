// deck2video page decorations that are not part of the slide or the footage: the chapter chip
// (identical on slides and clips) and the provenance text a reel fills in at render time.
window.__d2vDecorate = (opts) => {
  if (opts.provenance) {
    document.querySelectorAll("[data-d2v-provenance]").forEach((el) => {
      el.textContent = opts.provenance;
    });
  }
  if (opts.chapter) {
    const chip = document.createElement("div");
    chip.id = "d2v-chapter";
    chip.textContent = opts.chapter;
    Object.assign(chip.style, {
      position: "absolute",
      left: "40px",
      top: "36px",
      zIndex: "9999",
      padding: "6px 16px",
      borderRadius: "999px",
      background: "rgba(20, 24, 32, 0.88)",
      color: "#fff",
      font: "600 24px/1.2 system-ui, 'DejaVu Sans', 'Liberation Sans', sans-serif",
      letterSpacing: "0.02em",
      pointerEvents: "none",
    });
    document.getElementById("d2v-stage").appendChild(chip);
  }
  return true;
};
