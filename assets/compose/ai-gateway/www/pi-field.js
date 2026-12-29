/**
 * k-ui - M1 Flux Fluide: persistent π particle field engine (fluid ES module port).
 * Centered sculptural pi.svg silhouette or short text; same π travel along organic
 * Bézier arcs (band spatial pairing, soft mitosis / fusion, no blink).
 * Locked geometry: 13.5px π glyphs on a 15px grid, prefers-reduced-motion aware.
 */
const PI_SVG_PATH = "M 8 18 C 12 10 20 8 30 8 L 92 8 L 92 22 L 74 22 L 72 64 C 72 72 75 76 80 76 C 84 76 87 74 89 71 L 92 81 C 87 86 81 88 73 88 C 61 88 55 80 56 64 L 58 22 L 38 22 L 34 68 C 33 78 29 85 21 88 L 12 80 C 18 76 20 70 21 61 L 24 22 L 19 22 C 14 22 11 25 9 29 L 4 24 Z";
const PI_VIEWBOX = { w: 100, h: 90 };

const FRAME_SELECTOR = ".k-card, .card, .k-btn, .btn-primary, .btn-ghost, [data-pi-frame], .btn, .nav-item, .st-btn, .st-cap, .device-row";
const MOUSE_RADIUS = 120;
const MOUSE_PULL = 7.5;
const FRAME_PAD = 9;
const FRAME_MAX = 24;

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

function easeInOutCubic(t) {
  return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
}

function spatialSort(pts, cellPx) {
  const bandH = cellPx * 3;
  return pts.slice().sort((a, b) => {
    const ba = Math.floor(a.y / bandH);
    const bb = Math.floor(b.y / bandH);
    return ba !== bb ? ba - bb : a.x - b.x;
  });
}

function perimeterPoints(rect, count, pad = FRAME_PAD) {
  const x0 = rect.left - pad;
  const y0 = rect.top - pad;
  const w = rect.width + pad * 2;
  const h = rect.height + pad * 2;
  const perim = 2 * (w + h);
  const pts = [];
  for (let i = 0; i < count; i++) {
    const d = (i / count) * perim;
    if (d < w) pts.push({ x: x0 + d, y: y0 });
    else if (d < w + h) pts.push({ x: x0 + w, y: y0 + (d - w) });
    else if (d < 2 * w + h) pts.push({ x: x0 + w - (d - w - h), y: y0 + h });
    else pts.push({ x: x0, y: y0 + h - (d - 2 * w - h) });
  }
  return pts;
}

function makeParticle(sx, sy, tx, ty, sa, ta, curl, delay, phase, weight, role) {
  return {
    sx, sy, tx, ty,
    x: sx, y: sy,
    sa, ta, alpha: sa,
    curl, delay, phase, weight, role,
    detached: false, returning: false,
    fx: tx, fy: ty,
    fsx: sx, fsy: sy,
    ft: 0,
  };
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
  let particles = [];
  let morphStart = 0;
  let morphDur = 1350;
  let mouseX = -9999, mouseY = -9999;
  let activeFrame = null;
  let destroyed = false;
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

  function samplePoints(spec) {
    const data = renderMask(spec);
    const ox = cellPx * 0.5;
    const oy = cellPx * 0.5;
    const pts = [];
    for (let r = 0; r < ROWS; r++) {
      for (let c = 0; c < COLS; c++) {
        const idx = r * COLS + c;
        if (data[idx * 4 + 3] > 90 && hash2d(c + 13, r + 7) <= 0.93) {
          pts.push({ x: c * cellPx + ox, y: r * cellPx + oy, w: 0.72 + hash2d(c, r) * 0.30 });
        }
      }
    }
    return pts;
  }

  function morphTo(spec) {
    if (COLS <= 0 || ROWS <= 0) return;
    const targets = spatialSort(samplePoints(spec), cellPx);
    const now = performance.now();
    const alive = particles.filter((p) => p.role !== "retire");

    if (alive.length === 0 || reducedMotion) {
      particles = targets.map((t, i) =>
        makeParticle(
          t.x, t.y, t.x, t.y,
          reducedMotion ? t.w : 0,
          t.w,
          0,
          reducedMotion ? 0 : (i / Math.max(1, targets.length)) * 220,
          (i * 0.37) % (Math.PI * 2),
          t.w,
          "keep"
        )
      );
      morphStart = now;
      morphDur = 900;
      if (reducedMotion) drawFrame(0);
      return;
    }

    const sources = spatialSort(
      alive.map((p) => ({ x: p.x, y: p.y, alpha: p.alpha, weight: p.weight })),
      cellPx
    );
    const N = sources.length;
    const M = targets.length;
    if (M === 0) return;

    const next = [];
    for (let i = 0; i < M; i++) {
      const t = targets[i];
      const sIdx = Math.min(N - 1, Math.floor((i * N) / M));
      const s = sources[sIdx];
      const dist = Math.hypot(t.x - s.x, t.y - s.y);
      const curl = (i % 2 === 0 ? 1 : -1) * Math.min(72, dist * 0.22);
      const delay = Math.min(260, (dist / Math.max(W, 1)) * 240 + (i % 7) * 14);
      next.push(makeParticle(
        s.x, s.y, t.x, t.y,
        s.alpha, t.w,
        curl, delay,
        (i * 0.41) % (Math.PI * 2),
        t.w,
        "keep"
      ));
    }

    if (N > M) {
      const step = N / (N - M);
      for (let k = 0; k < N - M; k++) {
        const sIdx = Math.min(N - 1, Math.floor(k * step));
        const s = sources[sIdx];
        const t = targets[Math.min(M - 1, Math.floor((sIdx * M) / N))];
        next.push(makeParticle(
          s.x, s.y, t.x, t.y,
          s.alpha, 0,
          (k % 2 === 0 ? 1 : -1) * 32,
          (k % 9) * 18,
          k * 0.5,
          s.weight,
          "retire"
        ));
      }
    }

    particles = next;
    morphStart = now;
    morphDur = 1350;
    if (activeFrame) attachFrame(activeFrame);
  }

  function setSpec(spec) {
    if (spec.type === currentSpec.type && spec.value === currentSpec.value) return;
    currentSpec = spec;
    morphTo(spec);
  }

  function attachFrame(el) {
    if (reducedMotion || !el.isConnected) return;
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return;
    activeFrame = el;

    const keep = particles.filter((p) => p.role !== "retire");
    if (keep.length === 0) return;
    const rcx = rect.left + rect.width / 2;
    const rcy = rect.top + rect.height / 2;
    const count = Math.min(
      FRAME_MAX,
      Math.max(22, Math.floor((rect.width + rect.height) / 18)),
      Math.floor(keep.length * 0.28)
    );
    if (count < 1) return;

    const angleOf = (x, y) => Math.atan2(y - rcy, x - rcx);
    const chosen = keep
      .slice()
      .sort((a, b) => Math.hypot(a.tx - rcx, a.ty - rcy) - Math.hypot(b.tx - rcx, b.ty - rcy))
      .slice(0, count)
      .sort((a, b) => angleOf(a.x, a.y) - angleOf(b.x, b.y));
    const slots = perimeterPoints(rect, chosen.length)
      .sort((a, b) => angleOf(a.y, a.x) - angleOf(b.y, b.x));

    chosen.forEach((p, idx) => {
      p.detached = true;
      p.returning = false;
      p.fsx = p.x;
      p.fsy = p.y;
      p.fx = slots[idx].x;
      p.fy = slots[idx].y;
      p.ft = 0;
    });
  }

  function releaseFrame() {
    activeFrame = null;
    for (const p of particles) {
      if (p.detached) {
        p.detached = false;
        p.returning = true;
        p.fsx = p.x;
        p.fsy = p.y;
        p.ft = 0;
      }
    }
  }

  function drawFrame(now) {
    ctx.clearRect(0, 0, W, H);
    ctx.font = `500 ${fontPx}px "JetBrains Mono", monospace`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";

    for (let i = 0; i < particles.length; i++) {
      const p = particles[i];
      let bx, by, rawT = 1;

      if (reducedMotion) {
        bx = p.tx;
        by = p.ty;
        p.alpha = p.ta;
      } else {
        rawT = Math.max(0, Math.min(1, (now - morphStart - p.delay) / morphDur));
        const t = easeInOutCubic(rawT);
        if (rawT < 1) {
          const mx = (p.sx + p.tx) / 2;
          const my = (p.sy + p.ty) / 2;
          const dx = p.tx - p.sx;
          const dy = p.ty - p.sy;
          const len = Math.hypot(dx, dy) || 1;
          const cpx = mx + (-dy / len) * p.curl;
          const cpy = my + (dx / len) * p.curl;
          const inv = 1 - t;
          bx = inv * inv * p.sx + 2 * inv * t * cpx + t * t * p.tx;
          by = inv * inv * p.sy + 2 * inv * t * cpy + t * t * p.ty;
          p.alpha = p.sa + (p.ta - p.sa) * t;
        } else {
          bx = p.tx;
          by = p.ty;
          p.alpha = p.ta;
        }
      }

      if (p.detached && activeFrame) {
        p.ft = Math.min(1, (p.ft || 0) + 0.055);
        const et = easeInOutCubic(p.ft);
        p.x = p.fsx + (p.fx - p.fsx) * et;
        p.y = p.fsy + (p.fy - p.fsy) * et;
        // Strictly background color and opacity: no accent, no foreground highlight.
        const a = Math.min(0.65, piAlpha * p.weight * (0.88 + 0.12 * et));
        ctx.fillStyle = `rgba(${piRgb}, ${a.toFixed(3)})`;
        ctx.fillText("π", p.x, p.y);
        continue;
      } else if (p.returning) {
        p.ft = Math.min(1, (p.ft || 0) + 0.05);
        const et = easeInOutCubic(p.ft);
        p.x = p.fsx + (bx - p.fsx) * et;
        p.y = p.fsy + (by - p.fsy) * et;
        if (p.ft >= 1) p.returning = false;
      } else {
        p.x = bx;
        p.y = by;
      }

      if (p.alpha <= 0.01) continue;
      let drawX = p.x;
      let drawY = p.y;
      if (!p.detached && !p.returning && rawT >= 1 && mouseX > -1000) {
        const mdx = mouseX - p.x;
        const mdy = mouseY - p.y;
        const md = Math.hypot(mdx, mdy);
        if (md > 1 && md < MOUSE_RADIUS) {
          const pull = (1 - md / MOUSE_RADIUS) * MOUSE_PULL;
          drawX += (mdx / md) * pull;
          drawY += (mdy / md) * pull;
        }
      }
      const breath = reducedMotion || rawT < 1 ? 1 : 0.86 + 0.14 * Math.sin(now * 0.0016 + p.phase);
      const a = Math.min(0.65, p.alpha * piAlpha * p.weight * breath * 0.72);
      ctx.fillStyle = `rgba(${piRgb}, ${a.toFixed(3)})`;
      ctx.fillText("π", drawX, drawY);
    }
  }

  function loop(now) {
    if (destroyed) return;
    drawFrame(now);
    rafId = window.requestAnimationFrame(loop);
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
    morphTo(currentSpec);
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

  const frameTarget = (node) => node instanceof Element ? node.closest(FRAME_SELECTOR) : null;
  const onPointerOver = (e) => {
    if (reducedMotion) return;
    const el = frameTarget(e.target);
    if (el) {
      if (el !== activeFrame) attachFrame(el);
    } else if (activeFrame) {
      releaseFrame();
    }
  };
  const onPointerOut = (e) => {
    if (reducedMotion || !activeFrame) return;
    const next = e.relatedTarget;
    if (next && activeFrame.contains(next)) return;
    releaseFrame();
  };
  const onFocusIn = (e) => {
    if (reducedMotion) return;
    const el = frameTarget(e.target);
    if (el) attachFrame(el);
  };
  const onFocusOut = (e) => {
    if (reducedMotion || !activeFrame) return;
    const next = e.relatedTarget;
    if (next && activeFrame.contains(next)) return;
    releaseFrame();
  };
  const onMouseMove = (e) => {
    mouseX = e.clientX;
    mouseY = e.clientY;
  };
  const onWindowLeave = () => {
    mouseX = -9999;
    mouseY = -9999;
    releaseFrame();
  };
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
  const onHoverFocus = (e) => onOver(e);

  document.addEventListener("mouseover", onPointerOver, { passive: true });
  document.addEventListener("mouseout", onPointerOut, { passive: true });
  document.addEventListener("focusin", onFocusIn, { passive: true });
  document.addEventListener("focusout", onFocusOut, { passive: true });
  document.addEventListener("mouseover", onOver, { passive: true });
  document.addEventListener("focusin", onHoverFocus, { passive: true });
  window.addEventListener("mousemove", onMouseMove, { passive: true });
  window.addEventListener("mouseleave", onWindowLeave);

  if (!reducedMotion && cycleList.length > 1) {
    timerId = window.setInterval(() => {
      if (hoverSpec) return;
      seqIdx = (seqIdx + 1) % cycleList.length;
      setSpec(cycleList[seqIdx]);
    }, cycleMs);
  }

  window.addEventListener("resize", resize);
  refreshPalette();
  resize();
  if (!reducedMotion) rafId = window.requestAnimationFrame(loop);

  return () => {
    destroyed = true;
    window.removeEventListener("resize", resize);
    window.removeEventListener("mousemove", onMouseMove);
    window.removeEventListener("mouseleave", onWindowLeave);
    document.removeEventListener("mouseover", onPointerOver);
    document.removeEventListener("mouseout", onPointerOut);
    document.removeEventListener("focusin", onFocusIn);
    document.removeEventListener("focusout", onFocusOut);
    document.removeEventListener("mouseover", onOver);
    document.removeEventListener("focusin", onHoverFocus);
    if (rafId) window.cancelAnimationFrame(rafId);
    if (timerId) window.clearInterval(timerId);
    if (hoverTimer) window.clearTimeout(hoverTimer);
    if (themeObserver) themeObserver.disconnect();
  };
}
