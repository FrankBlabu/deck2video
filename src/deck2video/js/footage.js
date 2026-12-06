// deck2video footage layer. A recorded frame is shown in the same page structure as a slide
// (#d2v-camera > section), so the effects engine (effects.js) drives the camera and the
// highlights unchanged. This file loads frames and draws what only footage has: the synthetic
// cursor, outlines and chips of events, the time-lapse marker and the dip to black.
(() => {
  "use strict";
  const W = 1920;
  const H = 1080;
  const r2 = (v) => Math.round(v * 100) / 100;

  function el(tag, css, text) {
    const e = document.createElement(tag);
    Object.assign(e.style, css);
    if (text !== undefined) e.textContent = text;
    return e;
  }

  const CHIP = {
    position: "absolute",
    padding: "6px 14px",
    borderRadius: "999px",
    background: "rgba(20, 24, 32, 0.92)",
    color: "#fff",
    font: "600 26px/1.2 system-ui, 'DejaVu Sans', 'Liberation Sans', sans-serif",
    whiteSpace: "nowrap",
    boxShadow: "0 2px 8px rgba(0,0,0,0.45)",
  };

  function chip(text, x, y) {
    const c = el("div", { ...CHIP, left: "0px", top: "0px", visibility: "hidden" }, text);
    document.getElementById("d2v-marks").appendChild(c);
    const w = c.offsetWidth;
    const h = c.offsetHeight;
    c.style.left = `${Math.min(Math.max(8, x), W - w - 8)}px`;
    c.style.top = `${Math.min(Math.max(8, y), H - h - 8)}px`;
    c.style.visibility = "visible";
    return c;
  }

  window.__d2vfootage = {
    async load(url) {
      const img = document.getElementById("d2v-frame");
      img.src = url;
      await img.decode();
      return true;
    },
    // state: {camera: {scale, tx, ty}, items, cursor, timelapse, black}. Marks are drawn in
    // screen space after the camera, so they keep their size while the footage zooms.
    marks(state) {
      const layer = document.getElementById("d2v-marks");
      layer.replaceChildren();
      const { scale, tx, ty } = state.camera;
      const sx = (x) => x * scale + tx;
      const sy = (y) => y * scale + ty;
      for (const item of state.items) {
        const [x, y, w, h] = item.box;
        if (item.kind === "outline") {
          layer.appendChild(
            el("div", {
              position: "absolute",
              left: `${sx(x) - 8}px`,
              top: `${sy(y) - 8}px`,
              width: `${w * scale + 16}px`,
              height: `${h * scale + 16}px`,
              boxSizing: "border-box",
              border: "5px solid #E07B28",
              borderRadius: "10px",
            }),
          );
        } else if (item.place === "bottom") {
          const c = chip(item.text, 0, H - 96);
          c.style.left = `${(W - c.offsetWidth) / 2}px`;
        } else {
          const above = sy(y) > 64;
          chip(item.text, sx(x) - 8, above ? sy(y) - 60 : sy(y) + h * scale + 14);
        }
      }
      if (state.cursor) {
        const c = state.cursor;
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.setAttribute("width", "34");
        svg.setAttribute("height", "34");
        svg.setAttribute("viewBox", "0 0 34 34");
        svg.style.cssText = `position:absolute;left:${sx(c.x)}px;top:${sy(c.y)}px;opacity:${c.alpha};filter:drop-shadow(0 2px 3px rgba(0,0,0,.5))`;
        svg.innerHTML =
          '<path d="M1 1 L1 25 L7.5 19 L12 30 L17 28 L12.5 17.5 L21 17.5 Z" fill="#fff" stroke="#111" stroke-width="2" stroke-linejoin="round"/>';
        layer.appendChild(svg);
      }
      if (state.timelapse) {
        const c = chip(state.timelapse, 0, 36);
        c.style.left = `${W - c.offsetWidth - 40}px`;
      }
      if (state.idle) {
        const c = chip(state.idle, 0, 36);
        c.style.left = `${(W - c.offsetWidth) / 2}px`;
      }
      document.getElementById("d2v-fade").style.opacity = String(state.black);
      return true;
    },
  };
})();
