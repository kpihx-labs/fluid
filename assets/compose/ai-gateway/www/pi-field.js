/**
 * k-ui - Scale-invariant orthogonal π field engine (vanilla JS port of pi/pi-field.ts).
 * Centered sculptural pi.svg silhouette or short text, subtle morph on hover / idle.
 * Locked geometry: 13.5px π glyphs on a 15px grid, prefers-reduced-motion aware.
 */
const PI_SVG_PATH = "M 8 18 C 12 10 20 8 30 8 L 92 8 L 92 22 L 74 22 L 72 64 C 72 72 75 76 80 76 C 84 76 87 74 89 71 L 92 81 C 87 86 81 88 73 88 C 61 88 55 80 56 64 L 58 22 L 38 22 L 34 68 C 33 78 29 85 21 88 L 12 80 C 18 76 20 70 21 61 L 24 22 L 19 22 C 14 22 11 25 9 29 L 4 24 Z";
const PI_VIEWBOX = { w: 100, h: 90 };

function parseSpec(raw) {
  const t = String(raw || "").trim();
  if (t.startsWith("shape:")) return { type: "shape", value: t.slice(6).trim().toLowerCase() };
  if (t.startsWith("text:")) return { type: "text", value: t.slice(5).trim() };
  return { type: "text", value: t };
}

function hash2d(x, y) {
  const n = Math.sin(x * 127.1 + y * 311.7) * 43758.5453123;
  return n - Math.floor(n);
}

export function initPiField(canvas, options = {}) {
  if (!canvas) return () => {};
  const ctx = canvas.getContext("2d");
  if (!ctx) return () => {};
  const off = document.createElement("canvas");
  const octx = off.getContext("2d", { willReadFrequently: true });
  if (!octx) return () => {};

  const {
    cellPx = 15,
    fontPx = 13.5,
    coverageW = 0.46,
    coverageH = 0.58,
    cycleMs = 12000,
  } = options;

  const html = document.documentElement;
  const reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const defaultSpec = parseSpec(canvas.dataset.piDefault || "shape:pi");
  const cycleAttr = canvas.dataset.piCycle || "shape:pi,text:KπX";
  const cycleList = cycleAttr.split(",").map(parseSpec).filter((s) => s.value);

  let W = 0, H = 0, COLS = 0, ROWS = 0;
  let targetField = new Float32Array(0);
  let curField = new Float32Array(0);
  let tileWeight = new Float32Array(0);
  let currentSpec = defaultSpec;
  let hoverSpec = null;
  let hoverTimer = 0;
  let seqIdx = 0;
  let rafId = 0;
  let timerId = 0;
  let piRgb = "224, 224, 228";
  let piAlpha = 0.25;

  function refreshPalette() {
    const style = getComputedStyle(html);
    piRgb = style.getPropertyValue("--k-pi-rgb").trim() || "224, 224, 228";
    piAlpha = parseFloat(style.getPropertyValue("--k-pi-alpha")) || 0.25;
  }
  const themeObserver = typeof MutationObserver === "function"
    ? new MutationObserver(() => { refreshPalette(); if (reducedMotion) drawFrame(0); })
    : null;
  if (themeObserver) themeObserver.observe(html, { attributes: true, attributeFilter: ["data-theme"] });

  function renderMask(spec) {
    off.width = COLS;
    off.height = ROWS;
    octx.clearRect(0, 0, COLS, ROWS);
    octx.fillStyle = "#fff";

    const narrow = W < 680;
    const effW = narrow ? Math.min(0.72, coverageW + 0.26) : coverageW;
    const effH = narrow ? Math.min(0.46, coverageH - 0.12) : coverageH;
    const boxW = Math.max(10, Math.floor(COLS * effW));
    const boxH = Math.max(8, Math.floor(ROWS * effH));
    const bx = Math.floor((COLS - boxW) * 0.5);
    const by = Math.floor((ROWS - boxH) * 0.48);

    if (spec.type === "shape" && spec.value === "pi") {
      const scale = Math.min(boxW / PI_VIEWBOX.w, boxH / PI_VIEWBOX.h);
      const drawW = PI_VIEWBOX.w * scale;
      const drawH = PI_VIEWBOX.h * scale;
      octx.save();
      octx.translate(bx + (boxW - drawW) / 2, by + (boxH - drawH) / 2);
      octx.scale(scale, scale);
      octx.fill(new Path2D(PI_SVG_PATH), "evenodd");
      octx.restore();
    } else {
      const label = spec.value || "π";
      let fs = Math.max(6, Math.floor(boxH * 0.68));
      octx.font = `700 ${fs}px "Inter", "JetBrains Mono", sans-serif`;
      const measured = octx.measureText(label).width || 1;
      if (measured > boxW * 0.94) {
        fs = Math.max(5, Math.floor(fs * ((boxW * 0.94) / measured)));
        octx.font = `700 ${fs}px "Inter", "JetBrains Mono", sans-serif`;
      }
      octx.textAlign = "center";
      octx.textBaseline = "middle";
      octx.fillText(label, bx + boxW / 2, by + boxH / 2 + 0.5);
    }
    return octx.getImageData(0, 0, COLS, ROWS).data;
  }

  function rebuildField(snap = false) {
    if (COLS <= 0 || ROWS <= 0) return;
    const total = COLS * ROWS;
    if (targetField.length !== total) {
      targetField = new Float32Array(total);
      curField = new Float32Array(total);
      tileWeight = new Float32Array(total);
      for (let r = 0; r < ROWS; r++) {
        for (let c = 0; c < COLS; c++) {
          tileWeight[r * COLS + c] = 0.72 + hash2d(c, r) * 0.30;
        }
      }
    }
    const data = renderMask(currentSpec);
    for (let r = 0; r < ROWS; r++) {
      for (let c = 0; c < COLS; c++) {
        const idx = r * COLS + c;
        const hit = data[idx * 4 + 3] > 90 && hash2d(c + 13, r + 7) <= 0.93;
        targetField[idx] = hit ? 1 : 0;
        if (snap) curField[idx] = targetField[idx];
      }
    }
    if (reducedMotion) drawFrame(0);
  }

  function setSpec(spec) {
    if (spec.type === currentSpec.type && spec.value === currentSpec.value) return;
    currentSpec = spec;
    void rebuildField(false);
  }

  function drawFrame(now = 0) {
    ctx.clearRect(0, 0, W, H);
    ctx.font = `500 ${fontPx}px "JetBrains Mono", monospace`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const ox = cellPx * 0.5;
    const oy = cellPx * 0.5;

    for (let r = 0; r < ROWS; r++) {
      const y = r * cellPx + oy;
      for (let c = 0; c < COLS; c++) {
        const idx = r * COLS + c;
        if (!reducedMotion) {
          const t = targetField[idx];
          curField[idx] += (t - curField[idx]) * (t < curField[idx] ? 0.16 : 0.10);
        }
        const v = curField[idx];
        if (v > 0.02) {
          const shimmer = reducedMotion ? 1 : 0.88 + 0.12 * Math.sin(now * 0.0007 + c * 0.32 + r * 0.24);
          const alpha = Math.min(0.55, v * piAlpha * tileWeight[idx] * shimmer * 0.72);
          ctx.fillStyle = `rgba(${piRgb}, ${alpha.toFixed(3)})`;
          ctx.fillText("π", Math.round(c * cellPx + ox), Math.round(y));
        }
      }
    }
  }

  function resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = window.innerWidth;
    H = window.innerHeight;
    canvas.width = W * dpr;
    canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    COLS = Math.ceil(W / cellPx);
    ROWS = Math.ceil(H / cellPx);
    void rebuildField(true);
  }

  function resolveHoverSpec(target) {
    const el = target && target.closest ? target.closest("[data-pi]") : null;
    const raw = el ? el.getAttribute("data-pi") : "";
    if (raw) return parseSpec(raw);
    const interactive = target && target.closest
      ? target.closest(".btn, .k-btn, .nav-item, .st-btn, .st-cap, .k-card, .device-row, button")
      : null;
    if (!interactive) return null;
    const word = (interactive.textContent || "").trim().split(/\s+/)[0] || "";
    if (!word || word.length > 12) return null;
    return { type: "text", value: word };
  }

  const onOver = (e) => {
    if (reducedMotion) return;
    const spec = resolveHoverSpec(e.target);
    if (!spec) return;
    hoverSpec = spec;
    window.clearTimeout(hoverTimer);
    hoverTimer = window.setTimeout(() => {
      hoverSpec = null;
      setSpec(defaultSpec);
    }, 1400);
    setSpec(spec);
  };
  const onFocus = (e) => onOver(e);

  document.addEventListener("mouseover", onOver, { passive: true });
  document.addEventListener("focusin", onFocus, { passive: true });

  if (!reducedMotion && cycleList.length > 1) {
    timerId = window.setInterval(() => {
      if (hoverSpec) return;
      seqIdx = (seqIdx + 1) % cycleList.length;
      setSpec(cycleList[seqIdx]);
    }, cycleMs);
  }

  function loop(now) {
    drawFrame(now);
    rafId = window.requestAnimationFrame(loop);
  }

  window.addEventListener("resize", resize);
  refreshPalette();
  resize();
  if (!reducedMotion) rafId = window.requestAnimationFrame(loop);

  return () => {
    window.removeEventListener("resize", resize);
    document.removeEventListener("mouseover", onOver);
    document.removeEventListener("focusin", onFocus);
    if (rafId) window.cancelAnimationFrame(rafId);
    if (timerId) window.clearInterval(timerId);
    if (hoverTimer) window.clearTimeout(hoverTimer);
    if (themeObserver) themeObserver.disconnect();
  };
}
