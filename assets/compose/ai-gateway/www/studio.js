/* AI Gateway Studio — flagship 100% agnostic interactive Studio.
 * Zero-build ES module. Token simulation uses a session-scoped browser store ONLY.
 * Works standalone at /studio (Bearer token) or embedded as the Admin Dashboard Studio tab.
 */

const TOKEN_KEY = 'ai_gw_studio_bearer';
const GROUPS = [
  { id: 'reasoning', label: 'A · Reasoning & Decisions' },
  { id: 'media', label: 'B · Audio & Voice' },
  { id: 'vision', label: 'C · Images & Vision' },
  { id: 'documents', label: 'D · Documents & Video' },
  { id: 'intelligence', label: 'E · Detectors & Research' },
  { id: 'knowledge', label: 'F · Knowledge Base' },
];

// Reserved keys stripped from Admin Execute multipart payloads before injecting
// the control envelope expected by /api/admin/studio/execute (app/studio.py).
const ADMIN_CONTROL_FIELDS = new Set(['method', 'path', 'backend', 'body', 'form_data', 'query', 'headers']);
const ADMIN_ENVELOPE_FIELDS = new Set(['method', 'path', 'headers']);

const CAP_META = [
  { id: 'chat', group: 'reasoning', title: 'Chat & Reasoning', icon: '◈', path: '/openvino/v1/chat/completions', backends: ['openvino', 'colibri', 'v1'] },
  { id: 'systemone', group: 'reasoning', title: 'System-1 Decisions', icon: '◉', path: '/ollaya/v1/systemone', backends: ['ollaya', 'colibri'] },
  { id: 'audio-id', group: 'media', title: 'Shazam Audio ID', icon: '♫', path: '/web/audio', backends: ['web'] },
  { id: 'voice', group: 'media', title: 'Voice TTS & STT', icon: '◐', path: '/k-ais/tts', backends: ['k-ais'] },
  { id: 'vision', group: 'vision', title: 'Images & Vision', icon: '▣', path: '/k-ais/image/generate', backends: ['k-ais'] },
  { id: 'documents', group: 'documents', title: 'PDF & Video', icon: '▤', path: '/k-ais/pdf/extract', backends: ['k-ais'] },
  { id: 'detectors', group: 'intelligence', title: 'AI Detectors', icon: '◎', path: '/k-ais/detect', backends: ['k-ais'] },
  { id: 'research', group: 'intelligence', title: 'Web Research', icon: '⌕', path: '/web/search', backends: ['web'] },
  { id: 'qmd', group: 'knowledge', title: 'Knowledge Base QMD', icon: '☰', path: '/qmd/mcp', backends: ['qmd'] },
];

const VOICES = [
  ['', 'Auto / provider default'],
  ['en-US-EmmaMultilingualNeural', 'en-US-EmmaMultilingualNeural'],
  ['en-US-AriaNeural', 'en-US-AriaNeural'],
  ['en-US-GuyNeural', 'en-US-GuyNeural'],
  ['fr-FR-VivienneMultilingualNeural', 'fr-FR-VivienneMultilingualNeural'],
  ['de-DE-KatjaNeural', 'de-DE-KatjaNeural'],
  ['es-ES-ElviraNeural', 'es-ES-ElviraNeural'],
  ['ja-JP-NanamiNeural', 'ja-JP-NanamiNeural'],
];

// --------------------------------------------------------------------- helpers

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, val] of Object.entries(attrs || {})) {
    if (val === null || val === undefined || val === false) continue;
    if (key.startsWith('on') && typeof val === 'function') {
      node.addEventListener(key.slice(2).toLowerCase(), val);
    } else if (key === 'class') {
      node.className = String(val);
    } else if (key === 'text') {
      node.textContent = String(val);
    } else if (key === 'style' && typeof val === 'object') {
      for (const [k, v] of Object.entries(val)) {
        if (k.startsWith('--')) node.style.setProperty(k, String(v));
        else node.style[k] = v;
      }
    } else if (val === true) {
      node.setAttribute(key, '');
    } else {
      node.setAttribute(key, String(val));
    }
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  // Set the live value property AFTER children exist (<select> needs its <option>s first).
  if (attrs && 'value' in attrs && attrs.value !== null && attrs.value !== undefined &&
      (node instanceof HTMLInputElement || node instanceof HTMLSelectElement || node instanceof HTMLTextAreaElement)) {
    node.value = String(attrs.value);
  }
  return node;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
}

function safeGetToken() {
  try { return sessionStorage.getItem(TOKEN_KEY) || ''; } catch (_) { return ''; }
}

function safeSetToken(value) {
  try {
    if (value) sessionStorage.setItem(TOKEN_KEY, value);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch (_) { /* storage blocked */ }
}

function qs(text) {
  return String(text ?? '').replace(/'/g, "'\\''");
}

function formatBytes(n) {
  const v = Number(n || 0);
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  return `${(v / (1024 * 1024)).toFixed(2)} MB`;
}

function formatJSON(value) {
  try { return JSON.stringify(value, null, 2); } catch (_) { return String(value); }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_) {
    const ta = el('textarea', { style: { position: 'fixed', left: '-9999px' } });
    ta.value = text;
    document.body.append(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (_) { /* ignore */ }
    ta.remove();
    return ok;
  }
}

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = el('a', { href: url, download: filename });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

function badge(text, kind = '') {
  return el('span', { class: `st-badge ${kind}`.trim(), text: String(text) });
}

function toast(msg, kind = '') {
  const host = document.getElementById('studio-toast');
  if (!host) return;
  const item = el('div', { class: `st-toast ${kind}`.trim(), text: String(msg) });
  host.append(item);
  setTimeout(() => item.remove(), 4200);
}

function field(labelText, control, hint) {
  return el('div', { class: 'st-field' },
    el('label', { text: labelText }),
    control,
    hint ? el('div', { class: 'st-hint', text: hint }) : null
  );
}

function input(attrs = {}) {
  return el('input', { type: 'text', ...attrs });
}

function select(options, attrs = {}) {
  return el('select', { class: 'st-select', ...attrs },
    options.map(([value, label]) => el('option', { value, text: label }))
  );
}

function textarea(attrs = {}) {
  return el('textarea', { class: 'st-textarea', ...attrs });
}

function button(label, onclick, cls = '') {
  return el('button', { type: 'button', class: `st-btn ${cls}`.trim(), onclick }, label);
}

function copyButton(getText, label = 'Copy') {
  return button(label, async () => {
    const ok = await copyText(typeof getText === 'function' ? getText() : getText);
    toast(ok ? 'Copied to clipboard' : 'Clipboard unavailable', ok ? 'ok' : 'err');
  }, 'sm');
}

function subtabs(items, initial, onChange) {
  const bar = el('div', { class: 'st-subtabs' });
  let current = initial;
  const buttons = {};
  for (const [id, label] of items) {
    const b = el('button', {
      type: 'button', class: `st-subtab ${id === initial ? 'active' : ''}`.trim(),
      text: label,
      onclick: () => {
        current = id;
        for (const [k, node] of Object.entries(buttons)) node.className = `st-subtab ${k === current ? 'active' : ''}`.trim();
        onChange(id);
      },
    });
    buttons[id] = b;
    bar.append(b);
  }
  return bar;
}

function parseSSE(text) {
  const out = [];
  let event = 'message';
  let data = [];
  for (const line of String(text || '').split(/\r?\n/)) {
    if (line.startsWith('event:')) event = line.slice(6).trim();
    else if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
    else if (!line && data.length) {
      const raw = data.join('\n');
      data = [];
      if (raw && raw !== '[DONE]') {
        try { out.push({ event, data: JSON.parse(raw), raw }); }
        catch (_) { out.push({ event, data: raw, raw }); }
      }
    }
  }
  if (data.length) {
    const raw = data.join('\n');
    if (raw && raw !== '[DONE]') {
      try { out.push({ event, data: JSON.parse(raw), raw }); }
      catch (_) { out.push({ event, data: raw, raw }); }
    }
  }
  return out;
}

// Safe minimal Markdown -> DOM (no innerHTML, no untrusted HTML execution)
function markdown(text) {
  const box = el('div', { class: 'st-md' });
  const lines = String(text || '').replace(/\r\n/g, '\n').split('\n');
  const inline = (parent, str) => {
    const re = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*|\[[^\]]+\]\((https?:\/\/[^\s)]+)\))/g;
    let last = 0;
    let m;
    while ((m = re.exec(str)) !== null) {
      if (m.index > last) parent.append(document.createTextNode(str.slice(last, m.index)));
      const token = m[0];
      if (token.startsWith('**')) parent.append(el('strong', { text: token.slice(2, -2) }));
      else if (token.startsWith('`')) parent.append(el('code', { text: token.slice(1, -1) }));
      else if (token.startsWith('*')) parent.append(el('em', { text: token.slice(1, -1) }));
      else if (token.startsWith('[')) {
        const cut = token.indexOf('](');
        parent.append(el('a', { href: token.slice(cut + 2, -1), target: '_blank', rel: 'noopener noreferrer', text: token.slice(1, cut) }));
      }
      last = re.lastIndex;
    }
    if (last < str.length) parent.append(document.createTextNode(str.slice(last)));
  };
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.startsWith('```')) {
      const fence = line.slice(3).trim();
      const code = [];
      i++;
      while (i < lines.length && !lines[i].startsWith('```')) code.push(lines[i++]);
      i++;
      box.append(el('pre', {}, el('code', { text: code.join('\n') }), fence ? el('span', { class: 'st-faint st-mono', text: ` · ${fence}` }) : null));
      continue;
    }
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) { box.append(el(`h${Math.min(h[1].length + 1, 4)}`, {}, ...inlineNodes(h[2], inline))); i++; continue; }
    if (/^\s*[-*]\s+/.test(line)) {
      const ul = el('ul');
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        ul.append(el('li', {}, ...inlineNodes(lines[i].replace(/^\s*[-*]\s+/, ''), inline)));
        i++;
      }
      box.append(ul);
      continue;
    }
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const ol = el('ol');
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        ol.append(el('li', {}, ...inlineNodes(lines[i].replace(/^\s*\d+[.)]\s+/, ''), inline)));
        i++;
      }
      box.append(ol);
      continue;
    }
    if (line.startsWith('> ')) {
      const q = el('blockquote');
      while (i < lines.length && lines[i].startsWith('> ')) { inline(q, lines[i].slice(2)); i++; }
      box.append(q);
      continue;
    }
    if (!line.trim()) { i++; continue; }
    const p = el('p');
    inline(p, line);
    box.append(p);
    i++;
  }
  return box;
}

function inlineNodes(text, inline) {
  const wrap = el('span');
  inline(wrap, text);
  return Array.from(wrap.childNodes);
}

function kvTable(pairs) {
  const rows = Object.entries(pairs || {}).filter(([, v]) => v !== undefined && v !== null && v !== '');
  if (!rows.length) return el('div', { class: 'st-hint', text: 'No metadata available.' });
  return el('table', { class: 'st-kv' }, el('tbody', {},
    rows.map(([k, v]) => el('tr', {},
      el('th', { text: k }),
      el('td', { text: typeof v === 'object' ? formatJSON(v) : String(v) })
    ))
  ));
}

function gauge(name, value, sub = '', warn = false, err = false) {
  const pct = Math.max(0, Math.min(100, Math.round(Number(value || 0) * 100)));
  return el('div', { class: 'st-gauge-row' },
    el('div', { class: 'st-gauge-top' },
      el('span', { class: 'st-gauge-name', text: name }),
      el('span', { class: `st-gauge-val ${err ? 'st-err' : warn ? 'st-warn' : 'st-accent'}`, text: `${pct}%` })
    ),
    el('div', { class: 'st-gauge-track' },
      el('div', { class: `st-gauge-fill ${err ? 'err' : warn ? 'warn' : ''}`, style: { width: `${pct}%` } }),
      el('div', { class: 'st-gauge-tick', style: { left: '20%' } }),
      el('div', { class: 'st-gauge-tick', style: { left: '60%' } }),
      el('div', { class: 'st-gauge-tick', style: { left: '80%' } })
    ),
    sub ? el('div', { class: 'st-gauge-sub', text: sub }) : null
  );
}

// ------------------------------------------------------------------ widgets

function dropzoneWidget(accept, hint, onFile) {
  let current = null;
  const hidden = input({ type: 'file', accept, style: { display: 'none' }, onchange: (e) => {
    if (e.target.files && e.target.files[0]) set(e.target.files[0]);
  } });
  const content = el('div', { class: 'st-dropzone-content' });
  const zone = el('div', {
    class: 'st-dropzone', tabindex: '0', role: 'button',
    onclick: () => hidden.click(),
    onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); hidden.click(); } },
    ondragover: (e) => { e.preventDefault(); zone.classList.add('drag'); },
    ondragleave: () => zone.classList.remove('drag'),
    ondrop: (e) => {
      e.preventDefault(); zone.classList.remove('drag');
      const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (f) set(f);
    },
    onpaste: (e) => {
      const items = e.clipboardData && e.clipboardData.items;
      if (!items) return;
      for (const it of items) {
        if (it.kind === 'file') {
          const f = it.getAsFile();
          if (f) { e.preventDefault(); set(f); return; }
        }
      }
    },
  }, hidden, content);

  function set(file) {
    current = file;
    clear(content);
    content.append(
      el('div', { class: 'st-dropzone-title', text: file.name || 'Pasted file' }),
      el('div', { class: 'st-dropzone-sub', text: `${formatBytes(file.size)} · click or drop to replace` })
    );
    onFile && onFile(file);
  }
  clear(content);
  content.append(
    el('div', { class: 'st-dropzone-title', text: 'Drop a file here, click to browse, or paste' }),
    el('div', { class: 'st-dropzone-sub', text: hint })
  );
  return { node: zone, file: () => current, set, reset: () => { current = null; hidden.value = ''; clear(content); content.append(el('div', { class: 'st-dropzone-title', text: 'Drop a file here, click to browse, or paste' }), el('div', { class: 'st-dropzone-sub', text: hint })); } };
}

function recorderWidget(app, capId, onFile) {
  let mode = 'mic';
  let duration = 8;
  let file = null;
  let recording = false;
  let mediaRecorder = null;
  let mediaStream = null;
  let audioCtx = null;
  let analyser = null;
  let timerId = null;
  let rafId = null;
  let chunks = [];
  let countdown = duration;

  const canvas = el('canvas', { class: 'st-wave', width: 640, height: 96 });
  const countdownEl = el('div', { class: 'st-countdown', text: '' });
  const recBtn = el('button', { type: 'button', class: 'st-rec-btn', text: '●', title: 'Start / stop capture' });
  const statusEl = el('div', { class: 'st-hint', text: 'Ready — choose a capture mode and press record.' });
  const durationSel = select([['8', '8 seconds'], ['12', '12 seconds']], {
    class: 'st-select', onchange: (e) => { duration = Number(e.target.value); if (!recording) countdownEl.textContent = ''; },
  });
  durationSel.style.width = '130px';
  const fileChip = el('div');

  const modeBar = el('div', { class: 'st-rec-modes' });
  const modeBtns = {};
  for (const [id, label] of [['mic', '🎙 Live Mic'], ['tab', '🖥 Tab / System Audio'], ['upload', '⇪ Upload / Drop / Paste']]) {
    const b = el('button', {
      type: 'button', class: `st-btn sm ${id === mode ? 'primary' : ''}`.trim(), text: label,
      onclick: () => {
        if (recording) stop();
        mode = id;
        for (const [k, n] of Object.entries(modeBtns)) n.className = `st-btn sm ${k === mode ? 'primary' : ''}`.trim();
        renderStage();
      },
    });
    modeBtns[id] = b;
    modeBar.append(b);
  }

  const upload = dropzoneWidget('audio/*,.webm,.wav,.mp3,.m4a,.ogg,.flac', 'WAV, WebM, MP3, M4A, OGG · paste supported', (f) => {
    file = f;
    onFile && onFile(f);
    renderChip();
  });
  const stage = el('div', { class: 'st-rec-stage' });

  function renderChip() {
    clear(fileChip);
    if (file) fileChip.append(el('div', { class: 'st-file-chip' }, `♫ ${file.name || 'capture'} · ${formatBytes(file.size)}`, badge('READY', 'ok')));
  }

  function drawWave() {
    const ctx = canvas.getContext('2d');
    const w = canvas.width, h = canvas.height;
    ctx.clearRect(0, 0, w, h);
    ctx.strokeStyle = '#333842';
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(0, h / 2); ctx.lineTo(w, h / 2); ctx.stroke();
    if (analyser) {
      const data = new Uint8Array(analyser.fftSize);
      analyser.getByteTimeDomainData(data);
      ctx.strokeStyle = '#4fb3c8';
      ctx.lineWidth = 2;
      ctx.beginPath();
      const step = w / data.length;
      for (let i = 0; i < data.length; i++) {
        const y = (data[i] / 128.0) * (h / 2);
        if (i === 0) ctx.moveTo(0, y); else ctx.lineTo(i * step, y);
      }
      ctx.stroke();
    } else {
      ctx.strokeStyle = '#4fb3c8';
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      for (let x = 0; x < w; x += 4) {
        const y = h / 2 + Math.sin(x / 24) * 2 * Math.sin(x / 97);
        if (x === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }
    if (recording) rafId = requestAnimationFrame(drawWave);
  }

  async function start() {
    if (recording) return;
    if (mode === 'upload') { upload.node.click(); return; }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === 'undefined') {
      toast('MediaRecorder / getUserMedia unavailable in this browser', 'err');
      return;
    }
    try {
      if (mode === 'tab') {
        if (!navigator.mediaDevices.getDisplayMedia) {
          toast('Tab/System Audio capture is not supported in this browser', 'err');
          return;
        }
        mediaStream = await navigator.mediaDevices.getDisplayMedia({ audio: true, video: true });
        for (const track of mediaStream.getVideoTracks()) track.stop();
        if (!mediaStream.getAudioTracks().length) {
          mediaStream.getTracks().forEach((t) => t.stop());
          mediaStream = null;
          toast('No audio shared — enable "Share tab audio" in the picker', 'err');
          return;
        }
      } else {
        mediaStream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
        });
      }
      audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 1024;
      audioCtx.createMediaStreamSource(mediaStream).connect(analyser);
      const mime = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus']
        .find((m) => MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(m)) || '';
      chunks = [];
      mediaRecorder = mime ? new MediaRecorder(mediaStream, { mimeType: mime }) : new MediaRecorder(mediaStream);
      mediaRecorder.ondataavailable = (e) => { if (e.data && e.data.size) chunks.push(e.data); };
      mediaRecorder.onstop = () => {
        const blob = new Blob(chunks, { type: mediaRecorder.mimeType || 'audio/webm' });
        const ext = (blob.type.includes('mp4') ? 'm4a' : blob.type.includes('ogg') ? 'ogg' : 'webm');
        file = new File([blob], `capture.${ext}`, { type: blob.type || 'audio/webm' });
        onFile && onFile(file);
        renderChip();
        statusEl.textContent = `Captured ${formatBytes(file.size)} — ready to identify/transcribe.`;
        countdownEl.textContent = '';
        renderStage();
      };
      mediaRecorder.start(250);
      recording = true;
      countdown = duration;
      countdownEl.textContent = `${countdown}s`;
      statusEl.textContent = mode === 'tab' ? 'Capturing tab/system audio…' : 'Listening on live microphone…';
      recBtn.classList.add('recording');
      recBtn.textContent = '■';
      renderStage();
      drawWave();
      const started = Date.now();
      timerId = setInterval(() => {
        const left = Math.max(0, duration - (Date.now() - started) / 1000);
        countdownEl.textContent = `${Math.ceil(left)}s`;
        if (left <= 0) stop();
      }, 100);
    } catch (err) {
      cleanup();
      toast(`Capture failed: ${err.message}`, 'err');
    }
  }

  function cleanup() {
    if (timerId) { clearInterval(timerId); timerId = null; }
    if (rafId) { cancelAnimationFrame(rafId); rafId = null; }
    if (mediaStream) { mediaStream.getTracks().forEach((t) => t.stop()); mediaStream = null; }
    if (audioCtx) { try { audioCtx.close(); } catch (_) { /* ignore */ } audioCtx = null; }
    analyser = null;
    recording = false;
    recBtn.classList.remove('recording');
    recBtn.textContent = '●';
  }

  function stop() {
    if (mediaRecorder && mediaRecorder.state !== 'inactive') mediaRecorder.stop();
    cleanup();
  }

  recBtn.onclick = () => { if (recording) stop(); else start(); };

  function renderStage() {
    clear(stage);
    if (mode === 'upload') {
      stage.append(upload.node);
    } else {
      stage.append(
        canvas,
        countdownEl,
        el('div', { class: 'st-inline' }, recBtn, durationSel),
        el('div', { class: 'st-hint', text: mode === 'tab'
          ? 'Desktop Chromium / Firefox: choose a tab or screen and tick "Share tab audio". Video is discarded immediately.'
          : 'Live microphone capture with real-time waveform; auto-stops at the countdown.' })
      );
      drawWave();
    }
  }
  renderStage();
  drawWave();

  const node = el('div', { class: 'st-recorder' },
    modeBar, stage, statusEl, fileChip
  );

  // Global paste support when upload mode is active on this capability
  const onPaste = (e) => {
    if (app.state.capability !== capId || mode !== 'upload') return;
    const items = e.clipboardData && e.clipboardData.items;
    if (!items) return;
    for (const it of items) {
      if (it.kind === 'file') {
        const f = it.getAsFile();
        if (f && (f.type.startsWith('audio/') || /\.(wav|webm|mp3|m4a|ogg|flac)$/i.test(f.name || ''))) {
          e.preventDefault();
          upload.set(f);
          return;
        }
      }
    }
  };
  document.addEventListener('paste', onPaste);
  app.cleanups.push(() => { document.removeEventListener('paste', onPaste); cleanup(); });

  return { node, getFile: () => file, setFile: (f) => { file = f; renderChip(); }, reset: () => { file = null; upload.reset(); renderChip(); } };
}

// ------------------------------------------------------------ capability builds

function buildChat(app) {
  const backendSel = select([], { onchange: () => refreshModels() });
  const modelSel = select([['', 'auto / first available']]);
  const systemIn = textarea({ rows: '2', placeholder: 'Optional system prompt…' });
  const promptIn = textarea({ rows: '4', placeholder: 'Ask anything…' });
  promptIn.value = 'Explain in three short bullets why streaming responses feel faster.';
  const tempIn = input({ type: 'number', step: '0.1', min: '0', max: '2', value: '0.7' });
  const maxTokensIn = input({ type: 'number', min: '1', max: '32768', value: '512' });
  const streamIn = el('input', { type: 'checkbox', checked: true });

  function options() {
    const enabled = app.backendList(['openvino', 'colibri', 'v1']);
    return enabled.length ? enabled : [['openvino', 'openvino'], ['colibri', 'colibri'], ['v1', 'v1 · unified']];
  }
  function refreshModels() {
    const current = modelSel.value;
    clear(modelSel);
    const b = backendSel.value;
    const items = app.modelsFor(b);
    modelSel.append(el('option', { value: '', text: items.length ? 'auto (first model)' : 'no model / omit' }));
    for (const m of items) modelSel.append(el('option', { value: m, text: m }));
    if (current && items.includes(current)) modelSel.value = current;
  }
  function refreshBackends() {
    const cur = backendSel.value;
    clear(backendSel);
    for (const [val, label] of options()) backendSel.append(el('option', { value: val, text: label }));
    if (cur && options().some(([v]) => v === cur)) backendSel.value = cur;
    refreshModels();
  }
  refreshBackends();
  app.onCatalogRefresh = refreshBackends;

  const node = el('div', { class: 'st-form-stack' },
    el('div', { class: 'st-form-grid' },
      field('Backend', backendSel),
      field('Model', modelSel)
    ),
    field('System prompt', systemIn),
    field('User prompt', promptIn),
    el('div', { class: 'st-form-grid' },
      field('Temperature', tempIn),
      field('Max tokens', maxTokensIn)
    ),
    el('label', { class: 'st-check' }, streamIn, 'Stream SSE chunks (zero buffering)')
  );

  const preview = () => {
    const b = backendSel.value || 'openvino';
    const path = b === 'v1' ? '/v1/chat/completions' : `/${b}/v1/chat/completions`;
    const body = {
      messages: [
        ...(systemIn.value.trim() ? [{ role: 'system', content: systemIn.value.trim() }] : []),
        { role: 'user', content: promptIn.value },
      ],
      temperature: Number(tempIn.value || 0),
      max_tokens: Number(maxTokensIn.value || 512),
      stream: streamIn.checked,
    };
    const model = modelSel.value || (app.modelsFor(b)[0] || '');
    if (model) body.model = model;
    return { method: 'POST', path, body, stream: streamIn.checked };
  };

  let reasoning = '';
  let answer = '';
  let thinkBox = null;
  let thinkPre = null;
  let answerBox = null;
  let statsBar = null;

  function onStreamChunk(chunk, acc, host, _app, meta) {
    if (!thinkBox) {
      clear(host);
      const log = el('div', { class: 'st-chat-log' });
      thinkBox = el('details', { class: 'st-think', style: { display: 'none' } });
      thinkPre = el('pre', { text: '' });
      thinkBox.append(el('summary', { text: '◌ Reasoning / <think> block' }), thinkPre);
      const answerHead = el('div', { class: 'st-msg-head', text: 'ASSISTANT' });
      answerBox = el('div', { class: 'st-msg-body' });
      log.append(thinkBox, el('div', { class: 'st-msg' }, answerHead, answerBox));
      statsBar = el('div', { class: 'st-result-bar' }, badge('STREAMING…', 'accent'), badge(`${meta.latencyMs} ms`));
      host.append(statsBar, log);
    }
    const events = parseSSE(acc);
    let content = '';
    reasoning = '';
    for (const ev of events) {
      const d = ev.data;
      if (!d || typeof d !== 'object') continue;
      const delta = (d.choices && d.choices[0] && (d.choices[0].delta || d.choices[0].message)) || {};
      content += delta.content || delta.text || '';
      reasoning += delta.reasoning_content || delta.reasoning || delta.thinking || '';
    }
    const thinkMatch = content.match(/<think>([\s\S]*?)<\/think>/);
    if (thinkMatch) {
      reasoning = (reasoning ? reasoning + '\n' : '') + thinkMatch[1].trim();
      content = content.replace(/<think>[\s\S]*?<\/think>/g, '').trimStart();
    }
    answer = content;
    if (reasoning.trim()) {
      thinkBox.style.display = '';
      thinkPre.textContent = reasoning.trim();
    }
    clear(answerBox);
    answerBox.append(markdown(answer), el('span', { class: 'st-cursor' }));
  }

  function renderResult(host, res, meta) {
    const events = parseSSE(res.text || '');
    let content = '';
    let rtext = '';
    let usage = null;
    let model = '';
    let metrics = null;
    // Non-streaming JSON chat.completion fallback.
    if (!events.length && res.json && Array.isArray(res.json.choices)) {
      const msg = (res.json.choices[0] || {}).message || {};
      content = msg.content || msg.text || '';
      rtext = msg.reasoning_content || msg.reasoning || '';
      usage = res.json.usage || null;
      metrics = res.json.metrics || null;
      model = res.json.model || '';
    }
    for (const ev of events) {
      const d = ev.data;
      if (!d || typeof d !== 'object') continue;
      if (d.usage) usage = d.usage;
      if (d.metrics) metrics = d.metrics;
      if (d.model) model = d.model;
      const ch = d.choices && d.choices[0];
      if (!ch) continue;
      const delta = ch.delta || ch.message || {};
      content += delta.content || delta.text || '';
      rtext += delta.reasoning_content || delta.reasoning || delta.thinking || '';
    }
    const thinkMatch = content.match(/<think>([\s\S]*?)<\/think>/);
    if (thinkMatch) {
      rtext = (rtext ? rtext + '\n' : '') + thinkMatch[1].trim();
      content = content.replace(/<think>[\s\S]*?<\/think>/g, '').trimStart();
    }
    const outTokens = (usage && (usage.completion_tokens ?? usage.output_tokens)) ||
      (metrics && (metrics.completion_tokens ?? metrics.generate_tokens)) || 0;
    const tokPerSec = (metrics && metrics.tokens_per_s) ||
      (outTokens && meta.latencyMs > 0 ? (outTokens / (meta.latencyMs / 1000)).toFixed(1) : null);
    const badges = [];
    if (model) badges.push(badge(`MODEL ${model}`, 'violet'));
    badges.push(badge(`${meta.latencyMs} ms`, meta.ok ? 'accent' : 'err'));
    if (tokPerSec) badges.push(badge(`${tokPerSec} tok/s`, 'ok'));
    if (outTokens) badges.push(badge(`${outTokens} tokens`));
    if (metrics && metrics.device) badges.push(badge(`DEVICE ${metrics.device}`, 'accent'));
    const bar = el('div', { class: 'st-result-bar' }, badges, copyButton(() => content, 'Copy answer'));
    const log = el('div', { class: 'st-chat-log' });
    if (rtext.trim()) {
      log.append(el('details', { class: 'st-think', open: false },
        el('summary', { text: '◌ Reasoning / <think> block' }),
        el('pre', { text: rtext.trim() })
      ));
    }
    log.append(el('div', { class: 'st-msg' },
      el('div', { class: 'st-msg-head', text: 'ASSISTANT' }),
      content.trim() ? markdown(content.trim()) : el('div', { class: 'st-pre st-muted', text: res.text || '(empty response)' })
    ));
    if (!res.ok && !content) {
      log.append(el('pre', { class: 'st-pre st-pre-wrap st-err', text: res.text || `HTTP ${res.status}` }));
    }
    clear(host);
    host.append(bar, log);
  }

  return { node, preview, renderResult, onStreamChunk, applyRaw: (p) => {
    if (Array.isArray(p.messages)) {
      const sys = p.messages.find((m) => m.role === 'system');
      const usr = [...p.messages].reverse().find((m) => m.role === 'user');
      if (sys) systemIn.value = sys.content || '';
      if (usr) promptIn.value = usr.content || '';
    }
    if (p.model) { const b = backendSel.value; if (app.modelsFor(b).includes(p.model)) modelSel.value = p.model; }
    if (p.temperature !== undefined) tempIn.value = String(p.temperature);
    if (p.max_tokens !== undefined) maxTokensIn.value = String(p.max_tokens);
    if (p.stream !== undefined) streamIn.checked = !!p.stream;
  } };
}

function buildSystemOne(app) {
  const backendSel = select([['ollaya', 'ollaya · typed decisions'], ['colibri', 'colibri · systemone']]);
  const modelIn = input({ value: 'largha', placeholder: 'model id' });
  const stateIn = textarea({ rows: '3', placeholder: 'Describe the state to evaluate…' });
  stateIn.value = 'Customer says: I was charged twice and want a refund.';
  const questionsHost = el('div', { class: 'st-form-stack' });
  let rows = [];

  function addRow(data = {}) {
    const name = input({ value: data.name || `q${rows.length + 1}`, placeholder: 'question key' });
    const type = select([['noul', 'noul (yes/no probability)'], ['bool', 'bool (true/false)'], ['enum', 'enum (choice)']], {});
    if (data.type) type.value = data.type;
    const instructions = input({ value: data.instructions || '', placeholder: 'Short literal instruction…' });
    const initialOptions = Array.isArray(data.options)
      ? data.options
      : String(data.options || 'approve, reject, escalate').split(',').map((s) => s.trim()).filter(Boolean);
    const options = input({ value: initialOptions.join(', '), placeholder: 'comma-separated options' });
    const row = el('div', { class: 'st-card', style: { padding: '10px' } });
    const optWrap = field('Options (enum only)', options);
    const syncOpts = () => { optWrap.style.display = type.value === 'enum' ? '' : 'none'; };
    type.addEventListener('change', syncOpts);
    const remove = button('×', () => { rows = rows.filter((r) => r !== row); row.remove(); }, 'sm danger');
    row.append(
      el('div', { class: 'st-inline', style: { 'margin-bottom': '8px' } },
        el('span', { class: 'st-label', text: 'QUESTION' }), el('div', { style: { flex: '1' } }), remove),
      el('div', { class: 'st-form-grid' }, field('Key', name), field('Type', type)),
      el('div', { style: { 'margin-top': '8px' } }, field('Instruction', instructions), optWrap)
    );
    row._get = () => ({
      key: name.value.trim() || `q${rows.indexOf(row) + 1}`,
      type: type.value,
      instructions: instructions.value.trim(),
      options: options.value.split(',').map((s) => s.trim()).filter(Boolean),
    });
    rows.push(row);
    questionsHost.append(row);
    syncOpts();
  }
  addRow({ name: 'wants_refund', type: 'noul', instructions: 'Does the customer ask for their money back?' });

  const node = el('div', { class: 'st-form-stack' },
    el('div', { class: 'st-form-grid' }, field('Backend', backendSel), field('Model', modelIn)),
    field('State / context', stateIn),
    el('div', { class: 'st-card-head' },
      el('span', { class: 'st-card-title', text: 'Visual question builder' }),
      button('+ Add question', () => addRow(), 'sm')
    ),
    questionsHost,
    el('div', { class: 'st-notice', text: 'Gates: noul ≥ 0.8 / ≤ 0.2 to act, enum/choice ≥ 0.6. Ambiguous scores should escalate.' })
  );

  const preview = () => {
    const questions = {};
    for (const row of rows) {
      const q = row._get();
      const entry = { type: q.type === 'enum' ? 'choice' : q.type, instructions: q.instructions };
      if (q.type === 'enum' && q.options.length) entry.options = q.options;
      questions[q.key] = entry;
    }
    return { method: 'POST', path: `/${backendSel.value}/v1/systemone`, body: { model: modelIn.value.trim(), state: stateIn.value, questions } };
  };

  function renderResult(host, res, meta) {
    let answers = {};
    let model = '';
    try {
      const parsed = JSON.parse(res.text || '{}');
      answers = parsed.answers || {};
      model = parsed.model || '';
    } catch (_) {
      // Ollaya returns YAML-style text/plain: answers.<key>: {type, noul|bool|choice...}
      const text = res.text || '';
      for (const m of text.matchAll(/^\s{2,}([A-Za-z0-9_-]+):\s*\{([^}]*)\}/gm)) {
        const key = m[1];
        const body = {};
        for (const pair of m[2].split(',')) {
          const kv = pair.split(':');
          if (kv.length >= 2) body[kv[0].trim()] = kv.slice(1).join(':').trim().replace(/^"|"$/g, '');
        }
        answers[key] = body;
      }
      const mm = text.match(/^model:\s*"?([^"\n]+)"?/m);
      if (mm) model = mm[1].trim();
    }
    const keys = Object.keys(answers);
    const gauges = keys.map((key) => {
      const a = answers[key] || {};
      const num = Number(a.noul ?? a.bool ?? a.probability ?? a.score ?? a.confidence ?? a.value ?? 0);
      const p = Number.isFinite(num) ? (num > 1 ? num / 100 : num) : 0;
      const isEnum = a.choice || a.options || a.type === 'choice' || a.type === 'enum';
      const verdict = p >= 0.8 ? 'ACT (high confidence)' : p <= 0.2 ? 'DECLINE (high confidence)' : 'ESCALATE (ambiguous)';
      return gauge(key, p, `${a.type || 'noul'} · ${verdict}`, p >= 0.6 && p < 0.8, p < 0.2 || p >= 0.8 ? false : false);
    });
    const bars = keys.length
      ? el('div', { class: 'st-gauges' }, gauges)
      : el('pre', { class: 'st-pre st-pre-wrap', text: res.text || '(empty response)' });
    clear(host);
    host.append(
      el('div', { class: 'st-result-bar' },
        badge(`HTTP ${res.status}`, res.ok ? 'ok' : 'err'),
        badge(`${meta.latencyMs} ms`, 'accent'),
        model ? badge(`MODEL ${model}`, 'violet') : null,
        copyButton(() => res.text || '')
      ),
      bars,
      el('details', { class: 'st-think' }, el('summary', { text: 'Raw upstream response' }), el('pre', { text: res.text }))
    );
  }
  return { node, preview, renderResult, applyRaw: (p) => {
    if (p.state !== undefined) stateIn.value = p.state;
    if (p.model) modelIn.value = p.model;
    if (p.questions && typeof p.questions === 'object') {
      questionsHost.replaceChildren();
      rows = [];
      for (const [key, q] of Object.entries(p.questions)) {
        addRow({ name: key, type: q.type === 'choice' ? 'enum' : q.type, instructions: q.instructions, options: q.options });
      }
    }
  } };
}

function buildAudioId(app) {
  const rec = recorderWidget(app, 'audio-id', () => app.refreshInspector());
  const modeSel = select([['recording', 'recording'], ['hum', 'hum']]);
  const offsetIn = input({ type: 'number', step: '0.1', min: '0', value: '0' });
  const durationIn = input({ type: 'number', step: '1', min: '1', value: '12' });

  const node = el('div', { class: 'st-form-stack' },
    rec.node,
    el('div', { class: 'st-form-grid' },
      field('Recognition mode', modeSel),
      el('div', { class: 'st-form-grid' }, field('Offset (s)', offsetIn), field('Duration (s)', durationIn))
    )
  );

  const preview = () => ({
    method: 'POST', path: '/web/audio',
    formData: { mode: modeSel.value, offset: offsetIn.value, duration: durationIn.value },
    file: rec.getFile(), fileField: 'file',
  });

  function renderResult(host, res, meta) {
    let data = {};
    try { data = JSON.parse(res.text || '{}'); } catch (_) { /* ignore */ }
    const cover = data.cover || '';
    const coverNode = /^https?:\/\/|^data:image\//i.test(String(cover))
      ? el('img', { class: 'st-track-cover', src: cover, alt: 'Cover art', onerror: (e) => { e.target.replaceWith(el('div', { class: 'st-track-cover', text: '♫' })); } })
      : el('div', { class: 'st-track-cover', text: '♫' });
    const title = data.title || (data.match ? 'Track identified' : 'No match');
    const card = el('div', { class: 'st-track' },
      coverNode,
      el('div', { style: { minWidth: '0' } },
        el('h2', { class: 'st-track-title', text: String(title) }),
        el('div', { class: 'st-track-artist', text: data.artist ? String(data.artist) : 'Unknown artist' }),
        el('div', { class: 'st-track-album', text: data.album ? `Album · ${data.album}` : 'No album metadata' }),
        el('div', { class: 'st-btn-row', style: { 'margin-top': '10px' } },
          badge(data.match ? 'MATCH' : 'NO MATCH', data.match ? 'ok' : 'warn'),
          data.provider ? badge(`PROVIDER ${data.provider}`, 'accent') : null,
          data.partial ? badge('PARTIAL', 'warn') : null
        )
      )
    );
    clear(host);
    host.append(
      el('div', { class: 'st-result-bar' }, badge(`HTTP ${res.status}`, res.ok ? 'ok' : 'err'), badge(`${meta.latencyMs} ms`, 'accent'), copyButton(() => res.text)),
      res.ok ? card : el('pre', { class: 'st-pre st-pre-wrap st-err', text: res.text || `HTTP ${res.status}` }),
      el('details', { class: 'st-think' }, el('summary', { text: 'Full identification payload' }), el('pre', { text: formatJSON(data) }))
    );
  }
  return { node, preview, renderResult, ensureFile: () => rec.getFile(), fileError: 'Record or upload an audio clip first.' };
}

function buildVoice(app) {
  let subtab = 'tts';
  const ttsText = textarea({ rows: '4', placeholder: 'Text to synthesize…' });
  ttsText.value = 'Hello from the agnostic AI Gateway Studio.';
  const voiceSel = select(VOICES);
  const ttsBackend = select([['auto', 'auto'], ['edge-tts', 'edge-tts'], ['piper', 'piper']]);
  const rec = recorderWidget(app, 'voice', () => app.refreshInspector());
  const sttBackend = select([['auto', 'auto'], ['hex', 'hex'], ['whisper', 'whisper']]);
  const sttLang = input({ placeholder: 'language code (optional, e.g. en)' });
  const host = el('div');

  function renderSub() {
    clear(host);
    if (subtab === 'tts') {
      host.append(el('div', { class: 'st-form-stack' },
        field('Text', ttsText),
        el('div', { class: 'st-form-grid' }, field('Voice', voiceSel), field('Backend', ttsBackend))
      ));
    } else {
      host.append(el('div', { class: 'st-form-stack' },
        rec.node,
        el('div', { class: 'st-form-grid' }, field('Backend', sttBackend), field('Language (optional)', sttLang))
      ));
    }
    app.refreshInspector();
  }
  const tabs = subtabs([['tts', 'TTS · Text → Speech'], ['stt', 'STT · Speech → Text']], subtab, (id) => { subtab = id; renderSub(); });
  renderSub();
  const node = el('div', { class: 'st-form-stack' }, tabs, host);

  const preview = () => subtab === 'tts'
    ? { method: 'POST', path: '/k-ais/tts', body: {
        text: ttsText.value, backend: ttsBackend.value,
        ...(voiceSel.value ? { voice: voiceSel.value } : {}),
      } }
    : { method: 'POST', path: '/k-ais/stt', formData: { backend: sttBackend.value, ...(sttLang.value.trim() ? { language: sttLang.value.trim() } : {}) }, file: rec.getFile(), fileField: 'file' };

  function renderResult(resHost, res, meta) {
    clear(resHost);
    const bar = el('div', { class: 'st-result-bar' }, badge(`HTTP ${res.status}`, res.ok ? 'ok' : 'err'), badge(`${meta.latencyMs} ms`, 'accent'));
    resHost.append(bar);
    if (!res.ok) { resHost.append(el('pre', { class: 'st-pre st-pre-wrap st-err', text: res.text || `HTTP ${res.status}` })); return; }
    if (subtab === 'tts') {
      const ct = res.headers['content-type'] || 'audio/mpeg';
      const ext = ct.includes('wav') ? 'wav' : ct.includes('ogg') ? 'ogg' : 'mp3';
      const blob = res.blob || new Blob([res.buffer], { type: ct });
      const url = URL.createObjectURL(blob);
      resHost.append(
        el('div', { class: 'st-card' },
          el('div', { class: 'st-inline', style: { 'margin-bottom': '8px' } }, badge(ct, 'ok'), badge(formatBytes(blob.size))),
          el('audio', { class: 'st-audio-player', controls: true, src: url }),
          el('div', { class: 'st-btn-row', style: { 'margin-top': '10px' } },
            button(`↓ Download ${ext.toUpperCase()}`, () => downloadBlob(blob, `speech.${ext}`), 'sm primary'),
            copyButton(() => `curl -X POST '${location.origin}/k-ais/tts' -H 'Authorization: Bearer $K_AI_API_KEY' -H 'Content-Type: application/json' -d '${qs(formatJSON(preview().body))}' -o speech.${ext}`, 'Copy curl')
          )
        )
      );
      app.cleanups.push(() => URL.revokeObjectURL(url));
    } else {
      let data = {};
      try { data = JSON.parse(res.text || '{}'); } catch (_) { /* ignore */ }
      const transcript = data.text || res.text || '';
      resHost.append(el('div', { class: 'st-card' },
        el('div', { class: 'st-card-head' }, el('span', { class: 'st-card-title', text: 'Transcript' }), copyButton(() => transcript)),
        data.backend ? badge(`BACKEND ${data.backend}`, 'violet') : null,
        el('div', { class: 'st-msg-body', style: { 'margin-top': '10px' }, text: transcript })
      ));
    }
  }
  return { node, preview, renderResult, ensureFile: () => subtab === 'tts' ? null : rec.getFile(), fileError: 'Record or upload an audio clip first.' };
}

function buildVision(app) {
  let subtab = 'generate';
  const container = el('div');
  const gallery = [];
  const galleryHost = el('div', { class: 'st-gallery' });

  const promptIn = textarea({ rows: '3', placeholder: 'Describe the image…' });
  promptIn.value = 'A minimalist glass sculpture of a prism on a dark studio backdrop, soft cyan rim light';
  const negativeIn = input({ placeholder: 'Things to avoid (optional)' });
  const widthSel = select([['512', '512'], ['768', '768'], ['1024', '1024']]);
  const heightSel = select([['512', '512'], ['768', '768'], ['1024', '1024']]);
  const stepsIn = input({ type: 'number', value: '20', min: '1', max: '100' });
  const cfgIn = input({ type: 'number', step: '0.5', value: '7', min: '1', max: '30' });
  const seedIn = input({ type: 'number', placeholder: 'random' });
  const modelIn = input({ placeholder: 'optional model name' });

  const nobgDrop = dropzoneWidget('image/*', 'PNG, JPG, WebP · drag, drop or paste', () => app.refreshInspector());
  const ocrDrop = dropzoneWidget('image/*', 'PNG, JPG, WebP · drag, drop or paste', () => app.refreshInspector());
  const ocrBackend = select([['auto', 'auto'], ['tesseract', 'tesseract'], ['docling', 'docling']]);
  const ocrLang = select([['eng', 'eng'], ['fra', 'fra'], ['eng+fra', 'eng+fra']]);

  function renderGallery() {
    clear(galleryHost);
    for (const [idx, blob] of gallery.entries()) {
      const url = URL.createObjectURL(blob);
      galleryHost.append(el('div', { class: 'st-gallery-item' },
        el('img', { src: url, alt: `Generated ${idx + 1}`, onclick: () => window.open(url, '_blank', 'noopener') }),
        el('div', { class: 'st-gallery-foot' },
          el('span', { text: `#${gallery.length - idx} · ${formatBytes(blob.size)}` }),
          button('↓ PNG', () => downloadBlob(blob, `generated-${Date.now()}.png`), 'sm')
        )
      ));
    }
  }

  function renderSub() {
    clear(container);
    if (subtab === 'generate') {
      container.append(el('div', { class: 'st-form-stack' },
        field('Prompt', promptIn),
        el('div', { class: 'st-form-grid' }, field('Negative prompt', negativeIn), field('Model (optional)', modelIn)),
        el('div', { class: 'st-form-grid' }, field('Width', widthSel), field('Height', heightSel)),
        el('div', { class: 'st-form-grid' }, field('Steps', stepsIn), field('CFG scale', cfgIn)),
        field('Seed (optional)', seedIn),
        galleryHost
      ));
      renderGallery();
    } else if (subtab === 'nobg') {
      container.append(el('div', { class: 'st-form-stack' },
        field('Source image', nobgDrop.node),
        el('div', { class: 'st-notice', text: 'After removal, drag the divider to compare original vs transparent PNG.' })
      ));
    } else {
      container.append(el('div', { class: 'st-form-stack' },
        field('Image', ocrDrop.node),
        el('div', { class: 'st-form-grid' }, field('Backend', ocrBackend), field('Language', ocrLang))
      ));
    }
    app.refreshInspector();
  }
  const tabs = subtabs([['generate', 'Generate'], ['nobg', 'Remove Background'], ['ocr', 'OCR']], subtab, (id) => { subtab = id; renderSub(); });
  renderSub();
  const node = el('div', { class: 'st-form-stack' }, tabs, container);

  const preview = () => {
    if (subtab === 'generate') {
      const body = {
        prompt: promptIn.value, width: Number(widthSel.value), height: Number(heightSel.value),
        steps: Number(stepsIn.value || 20), cfg: Number(cfgIn.value || 7),
      };
      if (negativeIn.value.trim()) body.negative = negativeIn.value.trim();
      if (seedIn.value.trim()) body.seed = Number(seedIn.value);
      if (modelIn.value.trim()) body.model = modelIn.value.trim();
      return { method: 'POST', path: '/k-ais/image/generate', body };
    }
    if (subtab === 'nobg') return { method: 'POST', path: '/k-ais/nobg', file: nobgDrop.file(), fileField: 'file' };
    return { method: 'POST', path: '/k-ais/ocr', file: ocrDrop.file(), fileField: 'file', formData: { backend: ocrBackend.value, lang: ocrLang.value } };
  };

  function renderResult(resHost, res, meta) {
    clear(resHost);
    const bar = el('div', { class: 'st-result-bar' }, badge(`HTTP ${res.status}`, res.ok ? 'ok' : 'err'), badge(`${meta.latencyMs} ms`, 'accent'));
    resHost.append(bar);
    if (!res.ok) { resHost.append(el('pre', { class: 'st-pre st-pre-wrap st-err', text: res.text || `HTTP ${res.status}` })); return; }
    if (subtab === 'generate') {
      const blob = res.blob || new Blob([res.buffer], { type: 'image/png' });
      gallery.unshift(blob);
      if (gallery.length > 12) gallery.pop();
      renderGallery();
      resHost.append(el('div', { class: 'st-card' },
        el('div', { class: 'st-card-head' }, el('span', { class: 'st-card-title', text: 'Latest generation' }), button('↓ Download PNG', () => downloadBlob(blob, 'generated.png'), 'sm primary')),
        el('img', { src: URL.createObjectURL(blob), alt: 'Generated image', style: { width: '100%', borderRadius: '6px', display: 'block' } })
      ));
    } else if (subtab === 'nobg') {
      const srcUrl = URL.createObjectURL(nobgDrop.file());
      const outBlob = res.blob || new Blob([res.buffer], { type: 'image/png' });
      const outUrl = URL.createObjectURL(outBlob);
      const comp = el('div', { class: 'st-ba', style: { '--split': '50%' } },
        el('img', { src: outUrl, alt: 'Transparent result' }),
        el('img', { class: 'st-ba-after', src: srcUrl, alt: 'Original' }),
        el('div', { class: 'st-ba-line' }),
        el('input', { type: 'range', min: '0', max: '100', value: '50', title: 'Drag to compare', oninput: (e) => {
          comp.style.setProperty('--split', `${e.target.value}%`);
        } }),
        el('div', { class: 'st-ba-labels' }, badge('AFTER · NO BG', 'ok'), badge('BEFORE'))
      );
      resHost.append(comp, el('div', { class: 'st-btn-row' }, button('↓ Download transparent PNG', () => downloadBlob(outBlob, 'no-background.png'), 'sm primary')));
    } else {
      let data = {};
      try { data = JSON.parse(res.text || '{}'); } catch (_) { /* ignore */ }
      const text = data.text || res.text || '';
      resHost.append(el('div', { class: 'st-card' },
        el('div', { class: 'st-card-head' }, el('span', { class: 'st-card-title', text: 'Extracted text' }),
          el('div', { class: 'st-btn-row' }, data.backend ? badge(`BACKEND ${data.backend}`, 'violet') : null, copyButton(() => text))),
        el('pre', { class: 'st-pre st-pre-wrap', text })
      ));
    }
  }
  return { node, preview, renderResult,
    ensureFile: () => subtab === 'generate' ? null : (subtab === 'nobg' ? nobgDrop.file() : ocrDrop.file()),
    fileError: 'Upload an image first.' };
}

function buildDocuments(app) {
  let subtab = 'extract';
  const container = el('div');
  const pdfExtractDrop = dropzoneWidget('application/pdf,.pdf', 'PDF document · fast, OCR or rich Docling mode');
  const pdfAuditDrop = dropzoneWidget('application/pdf,.pdf', 'PDF document · metadata, fonts and scan detection');
  const videoDrop = dropzoneWidget('video/*,.mp4,.mkv,.mov,.webm', 'Video file · async 202 job with live polling');
  const modeSel = select([['fast', 'fast · pdftotext'], ['ocr', 'ocr · tesseract'], ['rich', 'rich · docling Markdown']]);
  const pagesIn = input({ placeholder: 'optional, e.g. 1-4' });
  const samplingSel = select([['scene', 'scene'], ['fixed', 'fixed']]);
  const ocrKeyframes = el('input', { type: 'checkbox', checked: true });
  const asrSel = select([['whisper_turbo', 'whisper_turbo']]);
  const progressHost = el('div');

  function renderSub() {
    clear(container);
    if (subtab === 'extract') {
      container.append(el('div', { class: 'st-form-stack' },
        field('PDF file', pdfExtractDrop.node),
        el('div', { class: 'st-form-grid' }, field('Extract mode', modeSel), field('Pages (optional)', pagesIn))
      ));
    } else if (subtab === 'audit') {
      container.append(field('PDF file', pdfAuditDrop.node));
    } else {
      container.append(el('div', { class: 'st-form-stack' },
        field('Video file', videoDrop.node),
        el('div', { class: 'st-form-grid' }, field('Sampling mode', samplingSel), field('ASR model', asrSel)),
        el('label', { class: 'st-check' }, ocrKeyframes, 'OCR keyframes'),
        progressHost
      ));
    }
    app.refreshInspector();
  }
  const tabs = subtabs([['extract', 'PDF Extract'], ['audit', 'PDF Audit'], ['video', 'Video Digest']], subtab, (id) => { subtab = id; renderSub(); });
  renderSub();
  const node = el('div', { class: 'st-form-stack' }, tabs, container);

  const preview = () => {
    if (subtab === 'extract') {
      const fd = { mode: modeSel.value };
      if (pagesIn.value.trim()) fd.pages = pagesIn.value.trim();
      return { method: 'POST', path: '/k-ais/pdf/extract', file: pdfExtractDrop.file(), fileField: 'file', formData: fd };
    }
    if (subtab === 'audit') return { method: 'POST', path: '/k-ais/pdf/audit', file: pdfAuditDrop.file(), fileField: 'file' };
    return { method: 'POST', path: '/k-ais/video/digest', file: videoDrop.file(), fileField: 'file', formData: {
      sampling_mode: samplingSel.value, ocr_keyframes: String(ocrKeyframes.checked), asr_model: asrSel.value,
    } };
  };

  async function pollJob(jobId, resHost, meta) {
    const started = Date.now();
    clear(progressHost);
    const statusEl = el('div', { class: 'st-inline', style: { 'margin-bottom': '8px' } }, badge('QUEUED', 'accent'), el('span', { class: 'st-mono st-muted', text: jobId }));
    const bar = el('div', { class: 'st-progress' }, el('div', { style: { width: '5%' } }));
    progressHost.append(el('div', { class: 'st-card' }, el('div', { class: 'st-card-title', text: 'Async job progress' }), statusEl, bar));
    while (Date.now() - started < 600000) {
      await new Promise((r) => setTimeout(r, 1500));
      let job;
      try {
        const r = await app.rawFetch({ method: 'GET', path: `/k-ais/jobs/${encodeURIComponent(jobId)}` });
        job = r.json || {};
      } catch (err) {
        statusEl.replaceChildren(badge('POLL ERROR', 'err'), el('span', { class: 'st-muted', text: err.message }));
        continue;
      }
      const status = String(job.status || 'running');
      const pct = status === 'completed' ? 100 : status === 'failed' ? 100 : 25 + Math.min(65, Math.round(Number(job.elapsed_s || 0) * 2));
      bar.firstChild.style.width = `${pct}%`;
      statusEl.replaceChildren(
        badge(status.toUpperCase(), status === 'completed' ? 'ok' : status === 'failed' ? 'err' : 'accent'),
        el('span', { class: 'st-mono st-muted', text: `${job.progress || status} · ${Number(job.elapsed_s || 0).toFixed(1)}s` })
      );
      if (status === 'completed' || status === 'failed') {
        const result = job.result || {};
        if (result.error || status === 'failed') {
          clear(resHost);
          resHost.append(el('pre', { class: 'st-pre st-pre-wrap st-err', text: result.error || 'Job failed' }));
          return;
        }
        const md = result.markdown || result.transcript || '';
        const zipPath = result.archive_url || `/k-ais/jobs/${jobId}/archive`;
        const zipRes = await app.rawFetch({ method: 'GET', path: zipPath, expectBinary: true });
        const zipBlob = zipRes.blob || new Blob([zipRes.buffer]);
        clear(resHost);
        resHost.append(
          el('div', { class: 'st-result-bar' },
            badge('COMPLETED', 'ok'), badge(`${meta.latencyMs} ms submit`, 'accent'),
            result.keyframe_count != null ? badge(`${result.keyframe_count} KEYFRAMES`, 'violet') : null,
            button('↓ Download keyframes ZIP', () => downloadBlob(zipBlob, `${jobId}-keyframes.zip`), 'sm primary'),
            copyButton(() => md, 'Copy Markdown')
          ),
          el('div', { class: 'st-card' }, md ? markdown(md) : el('div', { class: 'st-hint', text: 'No markdown digest returned.' })),
          result.transcript ? el('details', { class: 'st-think' }, el('summary', { text: 'ASR transcript' }), el('pre', { text: result.transcript })) : null
        );
        return;
      }
    }
    statusEl.replaceChildren(badge('TIMEOUT', 'warn'), el('span', { class: 'st-muted', text: 'Polling stopped after 10 min' }));
  }

  function renderResult(resHost, res, meta) {
    clear(resHost);
    resHost.append(el('div', { class: 'st-result-bar' }, badge(`HTTP ${res.status}`, res.ok ? 'ok' : 'err'), badge(`${meta.latencyMs} ms`, 'accent')));
    if (!res.ok) { resHost.append(el('pre', { class: 'st-pre st-pre-wrap st-err', text: res.text || `HTTP ${res.status}` })); return; }
    if (subtab === 'video') {
      let data = {};
      try { data = JSON.parse(res.text || '{}'); } catch (_) { /* ignore */ }
      if (res.status === 202 && data.job_id) {
        pollJob(data.job_id, resHost, meta).catch((e) => toast(`Polling error: ${e.message}`, 'err'));
      } else {
        resHost.append(el('pre', { class: 'st-pre st-pre-wrap', text: formatJSON(data) }));
      }
      return;
    }
    let data = {};
    try { data = JSON.parse(res.text || '{}'); } catch (_) { /* ignore */ }
    const content = data.markdown || data.text || '';
    const head = el('div', { class: 'st-result-bar' },
      data.mode ? badge(`MODE ${data.mode}`, 'violet') : null,
      data.page_count != null ? badge(`${data.page_count} PAGES`) : null,
      data.classification ? badge(`CLASS ${data.classification}`, 'accent') : null,
      data.font_count != null ? badge(`${data.font_count} FONTS`) : null,
      data.archive_url ? button('↓ Download archive', () => app.rawFetch({ method: 'GET', path: data.archive_url, expectBinary: true }).then((r) => downloadBlob(r.blob || new Blob([r.buffer]), 'document-archive.zip')), 'sm') : null,
      copyButton(() => content)
    );
    let details = null;
    if (subtab === 'audit' && Array.isArray(data.fonts)) {
      details = el('details', { class: 'st-think' },
        el('summary', { text: `Font table (${data.fonts.length})` }),
        el('pre', { text: formatJSON(data.fonts) })
      );
    } else if (data.json_summary) {
      details = el('details', { class: 'st-think' }, el('summary', { text: 'Document summary JSON' }), el('pre', { text: formatJSON(data.json_summary) }));
    }
    resHost.append(
      head,
      el('div', { class: 'st-card' }, markdown(content || formatJSON(data))),
      data.metadata ? el('div', { class: 'st-card' }, el('div', { class: 'st-card-title', text: 'Metadata' }), kvTable(data.metadata)) : null,
      details
    );
  }
  return { node, preview, renderResult,
    ensureFile: () => subtab === 'extract' ? pdfExtractDrop.file() : subtab === 'audit' ? pdfAuditDrop.file() : videoDrop.file(),
    fileError: 'Upload a file first.' };
}

function buildDetectors(app) {
  const textIn = textarea({ rows: '5', placeholder: 'Paste text to analyze…' });
  textIn.value = 'The cat sat on the mat. It was a quiet afternoon and the light moved slowly across the floor.';
  const backendSel = select([['auto', 'auto'], ['uncanny', 'uncanny'], ['lynote-ai', 'lynote-ai'], ['houtini-ai', 'houtini-ai']]);

  const node = el('div', { class: 'st-form-stack' },
    field('Text to analyze', textIn),
    field('Detector backend', backendSel)
  );
  const preview = () => ({ method: 'POST', path: '/k-ais/detect', body: { text: textIn.value, backend: backendSel.value } });

  function renderResult(host, res, meta) {
    let data = {};
    try { data = JSON.parse(res.text || '{}'); } catch (_) { /* ignore */ }
    const r = data.result || {};
    const score = Number(r.score ?? r.probability ?? 0);
    const p = Number.isFinite(score) ? (score > 1 ? score / 100 : score) : 0;
    const verdict = p >= 0.65 ? 'AI-LIKELY' : p >= 0.35 ? 'MIXED / UNCERTAIN' : 'HUMAN-LIKE';
    const kind = p >= 0.65 ? 'err' : p >= 0.35 ? 'warn' : 'ok';
    clear(host);
    if (!res.ok) { host.append(el('pre', { class: 'st-pre st-pre-wrap st-err', text: res.text || `HTTP ${res.status}` })); return; }
    const ring = el('div', { class: 'st-score-ring', style: { '--pct': `${Math.round(p * 100)}%` } }, el('span', { text: `${Math.round(p * 100)}%` }));
    const analyzers = r.analyzers && typeof r.analyzers === 'object'
      ? el('div', { class: 'st-gauges' }, Object.entries(r.analyzers).map(([name, val]) =>
          gauge(name, typeof val === 'object' ? Number(val.score || 0) : Number(val || 0), val && val.method ? `method: ${val.method}` : '')))
      : null;
    const sentences = Array.isArray(r.sentences) && r.sentences.length
      ? el('details', { class: 'st-think' }, el('summary', { text: 'Per-sentence scores' }),
          el('pre', { text: r.sentences.map((s) => `${Number(s.score ?? 0).toFixed(2)}  ${s.text || ''}`).join('\n') }))
      : null;
    host.append(
      el('div', { class: 'st-result-bar' },
        badge(`HTTP ${res.status}`, 'ok'), badge(`${meta.latencyMs} ms`, 'accent'),
        data.backend ? badge(`BACKEND ${data.backend}`, 'violet') : null,
        badge(verdict, kind), copyButton(() => res.text)),
      el('div', { class: 'st-card st-score-hero' },
        ring,
        el('div', {},
          el('h2', { style: { margin: '0 0 4px' }, text: verdict }),
          el('div', { class: 'st-muted', text: r.label ? `Upstream label: ${r.label}` : 'Probability score from selected detector' })
        )
      ),
      analyzers, sentences,
      el('details', { class: 'st-think' }, el('summary', { text: 'Raw detector payload' }), el('pre', { text: formatJSON(data) }))
    );
  }
  return { node, preview, renderResult, applyRaw: (p) => {
    if (p.text !== undefined) textIn.value = p.text;
    if (p.backend) backendSel.value = p.backend;
  } };
}

function buildResearch(app) {
  let subtab = 'search';
  const container = el('div');
  const qIn = input({ placeholder: 'Search query…' });
  qIn.value = 'open source local inference server';
  const limitIn = input({ type: 'number', value: '10', min: '1', max: '50' });
  const pagesIn = input({ type: 'number', value: '1', min: '1', max: '5' });
  const langIn = input({ placeholder: 'all / en / fr' });
  const enginesIn = input({ placeholder: 'optional engine list' });

  const urlIn = input({ placeholder: 'https://example.org/article' });
  const selectorIn = input({ placeholder: 'optional CSS selector, e.g. article h2' });
  const mapAction = select([['search', 'search'], ['query', 'query'], ['route', 'route']]);
  const mapParams = textarea({ rows: '3', placeholder: '{"query": "..."} or {"vertices": [[lon,lat], ...]}' });
  mapParams.value = '{"query": "coffee near central station"}';
  const archiveUrl = input({ placeholder: 'https://example.org/report' });

  function renderSub() {
    clear(container);
    if (subtab === 'search') {
      container.append(el('div', { class: 'st-form-stack' },
        field('Query', qIn),
        el('div', { class: 'st-form-grid' }, field('Limit', limitIn), field('Pages', pagesIn)),
        el('div', { class: 'st-form-grid' }, field('Language', langIn), field('Engines', enginesIn))
      ));
    } else if (subtab === 'fetch') {
      container.append(el('div', { class: 'st-form-stack' },
        field('Public URL', urlIn),
        field('CSS selector (optional)', selectorIn),
        el('div', { class: 'st-notice warn', text: 'SSRF guard: private, loopback, link-local and credential-bearing URLs are refused by the upstream service.' })
      ));
    } else if (subtab === 'map') {
      container.append(el('div', { class: 'st-form-stack' },
        field('Action', mapAction),
        field('Params (JSON)', mapParams, 'Attribution: OpenStreetMap contributors / ODbL')
      ));
    } else {
      container.append(field('URL to check in Wayback Machine', archiveUrl));
    }
    app.refreshInspector();
  }
  const tabs = subtabs([['search', 'Search'], ['fetch', 'Fetch'], ['map', 'Map'], ['archive', 'Archive']], subtab, (id) => { subtab = id; renderSub(); });
  renderSub();
  const node = el('div', { class: 'st-form-stack' }, tabs, container);

  const preview = () => {
    if (subtab === 'search') {
      const body = { query: qIn.value, limit: Number(limitIn.value || 10), pages: Number(pagesIn.value || 1) };
      if (langIn.value.trim()) body.lang = langIn.value.trim();
      if (enginesIn.value.trim()) body.engines = enginesIn.value.trim();
      return { method: 'POST', path: '/web/search', body };
    }
    if (subtab === 'fetch') return { method: 'POST', path: '/web/fetch', body: { url: urlIn.value.trim(), ...(selectorIn.value.trim() ? { selector: selectorIn.value.trim() } : {}) } };
    if (subtab === 'map') {
      let params = {};
      try { params = JSON.parse(mapParams.value || '{}'); } catch (_) { /* let upstream validate */ }
      return { method: 'POST', path: '/web/map', body: { action: mapAction.value, params } };
    }
    return { method: 'POST', path: '/web/archive', body: { url: archiveUrl.value.trim() } };
  };

  function renderResult(host, res, meta) {
    let data = null;
    try { data = JSON.parse(res.text || 'null'); } catch (_) { /* ignore */ }
    clear(host);
    const bar = el('div', { class: 'st-result-bar' },
      badge(`HTTP ${res.status}`, res.ok ? 'ok' : 'err'), badge(`${meta.latencyMs} ms`, 'accent'),
      copyButton(() => res.text));
    host.append(bar);
    if (!res.ok) { host.append(el('pre', { class: 'st-pre st-pre-wrap st-err', text: res.text || `HTTP ${res.status}` })); return; }
    if (subtab === 'search' && data) {
      const results = data.results || data.items || (Array.isArray(data) ? data : []);
      if (Array.isArray(results) && results.length) {
        host.append(el('div', { class: 'st-links' }, results.map((r) => {
          const href = String(r.url || r.link || '');
          const title = r.title || href || 'Untitled result';
          const engine = r.engine || r.provider || data.engine;
          return el('a', { class: 'st-link-card', href: /^https?:\/\//.test(href) ? href : '#', target: /^https?:\/\//.test(href) ? '_blank' : undefined, rel: 'noopener noreferrer' },
            el('div', { class: 'st-inline', style: { 'justify-content': 'space-between' } },
              el('span', { class: 'st-link-title', text: String(title) }),
              el('span', {}, engine ? badge(`ENGINE ${engine}`, 'accent') : null, r.score != null ? badge(`SCORE ${r.score}`, 'violet') : null)),
            el('div', { class: 'st-link-url', text: href }),
            r.content || r.snippet ? el('div', { class: 'st-link-snippet', text: String(r.content || r.snippet).slice(0, 500) }) : null
          );
        })));
      } else {
        host.append(el('pre', { class: 'st-pre st-pre-wrap', text: formatJSON(data) }));
      }
    } else if (subtab === 'archive' && data) {
      const snap = data.provider_response && data.provider_response.archived_snapshots && data.provider_response.archived_snapshots.closest;
      host.append(el('div', { class: 'st-card' },
        snap && snap.url
          ? el('div', { class: 'st-btn-row' }, badge('SNAPSHOT FOUND', 'ok'),
              el('a', { class: 'st-btn sm primary', href: snap.url, target: '_blank', rel: 'noopener noreferrer', text: 'Open Wayback snapshot ↗' }),
              el('span', { class: 'st-mono st-muted', text: snap.timestamp || '' }))
          : badge('NO SNAPSHOT', 'warn'),
        data.qualification ? el('div', { class: 'st-hint', style: { 'margin-top': '10px' }, text: data.qualification }) : null
      ));
    } else if (data) {
      const text = data.selected_text || data.text || data.content || '';
      if (text) {
        const chunks = Array.isArray(text) ? text : [text];
        host.append(el('div', { class: 'st-card' },
          el('div', { class: 'st-card-head' }, el('span', { class: 'st-card-title', text: 'Extracted content' }),
            copyButton(() => chunks.join('\n\n'))),
          el('pre', { class: 'st-pre st-pre-wrap', text: chunks.join('\n\n').slice(0, 20000) })
        ));
      }
      host.append(el('details', { class: 'st-think' }, el('summary', { text: 'Raw response JSON' }), el('pre', { text: formatJSON(data) })));
    } else {
      host.append(el('pre', { class: 'st-pre st-pre-wrap', text: res.text }));
    }
  }
  return { node, preview, renderResult, applyRaw: (p) => {
    if (p.query !== undefined) qIn.value = p.query;
    if (p.url !== undefined) { urlIn.value = p.url; archiveUrl.value = p.url; }
  } };
}

function buildQmd(app) {
  const toolSel = select([['search', 'search (hybrid BM25 + vector)'], ['query', 'query (expanded)'], ['get', 'get (document)']]);
  const queryIn = input({ placeholder: 'Semantic search query…' });
  queryIn.value = 'gateway authentication scopes';
  const collectionIn = input({ placeholder: 'optional collection, e.g. agents' });
  const limitIn = input({ type: 'number', value: '10', min: '1', max: '50' });
  const handshake = el('input', { type: 'checkbox', checked: true });

  const node = el('div', { class: 'st-form-stack' },
    el('div', { class: 'st-form-grid' }, field('MCP tool', toolSel), field('Limit', limitIn)),
    field('Query / document URI', queryIn),
    field('Collection (optional)', collectionIn),
    el('label', { class: 'st-check' }, handshake, 'Send MCP initialize handshake first'),
    el('div', { class: 'st-notice', text: 'Sends JSON-RPC 2.0 to POST /qmd/mcp with Accept: application/json, text/event-stream. Enable the qmd backend in Backends & Settings first.' })
  );

  function rpc(id, method, params = undefined) {
    return { jsonrpc: '2.0', id, method, ...(params !== undefined ? { params } : {}) };
  }
  async function mcpCall(body) {
    const r = await app.rawFetch({ method: 'POST', path: '/qmd/mcp', body, headers: { Accept: 'application/json, text/event-stream' } });
    const events = parseSSE(r.text || '');
    if (events.length) return events.map((e) => e.data);
    try { return [JSON.parse(r.text || 'null')]; } catch (_) { return [r.text]; }
  }

  const preview = () => {
    const args = {};
    if (toolSel.value === 'get') args.path = queryIn.value.trim();
    else args.query = queryIn.value.trim();
    if (collectionIn.value.trim()) args.collection = collectionIn.value.trim();
    if (toolSel.value !== 'get') args.limit = Number(limitIn.value || 10);
    return { method: 'POST', path: '/qmd/mcp', body: rpc(1, 'tools/call', { name: toolSel.value, arguments: args }), headers: { Accept: 'application/json, text/event-stream' } };
  };

  function extractHits(messages) {
    const hits = [];
    for (const msg of messages) {
      if (!msg || typeof msg !== 'object') continue;
      const result = msg.result;
      if (!result) continue;
      const texts = [];
      if (Array.isArray(result.content)) {
        for (const c of result.content) if (c && typeof c.text === 'string') texts.push(c.text);
      }
      if (typeof result.hits === 'object') return result.hits;
      for (const t of texts) {
        try {
          const p = JSON.parse(t);
          if (Array.isArray(p)) return p;
          if (p && Array.isArray(p.hits)) return p.hits;
          if (p && Array.isArray(p.results)) return p.results;
        } catch (_) { /* plain text */ }
        hits.push({ snippet: t });
      }
      if (Array.isArray(result)) return result;
    }
    return hits;
  }

  async function onBeforeExecute(_preview, _app) {
    if (!handshake.checked) return;
    try {
      await mcpCall(rpc(0, 'initialize', { protocolVersion: '2025-03-26', capabilities: {}, clientInfo: { name: 'ai-gateway-studio', version: '1.0' } }));
    } catch (_) { /* handshake is best-effort */ }
  }

  function renderResult(host, res, meta) {
    let messages = parseSSE(res.text || '').map((e) => e.data);
    if (!messages.length) { try { messages = [JSON.parse(res.text || 'null')]; } catch (_) { messages = [res.text]; } }
    const hits = extractHits(messages);
    clear(host);
    host.append(el('div', { class: 'st-result-bar' },
      badge(`HTTP ${res.status}`, res.ok ? 'ok' : 'err'), badge(`${meta.latencyMs} ms`, 'accent'),
      badge(`${Array.isArray(hits) ? hits.length : 0} HITS`, 'violet'), copyButton(() => res.text)));
    if (!res.ok) { host.append(el('pre', { class: 'st-pre st-pre-wrap st-err', text: res.text || `HTTP ${res.status}` })); return; }
    if (Array.isArray(hits) && hits.length) {
      host.append(el('div', { class: 'st-links' }, hits.map((h, idx) => {
        const score = Number(h.score ?? 0);
        const pct = score > 1 ? Math.min(100, score) : Math.round(score * 100);
        return el('div', { class: 'st-link-card' },
          el('div', { class: 'st-inline', style: { 'justify-content': 'space-between', 'margin-bottom': '5px' } },
            el('span', { class: 'st-link-title', text: `#${idx + 1} ${h.title || h.docid || h.file || 'Hit'}` }),
            pct ? badge(`${pct}% MATCH`, 'ok') : null),
          h.file ? el('div', { class: 'st-link-url', text: `${h.file}${h.line ? `:${h.line}` : ''}` }) : null,
          (h.context || h.snippet) ? el('div', { class: 'st-link-snippet', text: String(h.context || h.snippet).slice(0, 500) }) : null
        );
      })));
    } else {
      host.append(el('pre', { class: 'st-pre st-pre-wrap', text: formatJSON(messages) }));
    }
  }
  return { node, preview, renderResult, onBeforeExecute, applyRaw: (p) => {
    const args = (p.params && p.params.arguments) || {};
    if (args.query !== undefined) queryIn.value = args.query;
    if (args.path !== undefined) queryIn.value = args.path;
    if (args.collection !== undefined) collectionIn.value = args.collection;
    if (args.limit !== undefined) limitIn.value = String(args.limit);
  } };
}

const BUILDERS = {
  chat: buildChat,
  systemone: buildSystemOne,
  'audio-id': buildAudioId,
  voice: buildVoice,
  vision: buildVision,
  documents: buildDocuments,
  detectors: buildDetectors,
  research: buildResearch,
  qmd: buildQmd,
};

// --------------------------------------------------------------- Studio class

class StudioApp {
  constructor(container, options = {}) {
    this.container = container;
    this.mode = options.mode === 'admin' ? 'admin' : 'standalone';
    this.csrf = options.csrf || '';
    this.token = safeGetToken();
    this.state = {
      capability: 'chat',
      inspectorTab: 'preview',
      inspectorOpen: window.innerWidth > 1240,
      railOpen: false,
      simulation: options.mode === 'standalone' || false,
      catalog: { backends: [] },
      services: [],
    };
    this.cleanups = [];
    this.onCatalogRefresh = null;
    this.instances = {};
    this.abort = null;
    this.raw = { method: 'POST', path: '/openvino/v1/chat/completions', body: '{}' };
    this.rawEditing = false;
    this.lastResponse = null;
    this.resultHost = null;
    this.el = el;
  }

  backendList(allowed) {
    const backends = (this.state.catalog.backends || []).filter((b) => b.enabled !== false);
    const names = backends.length ? backends.map((b) => b.name) : Object.keys(Object.fromEntries(CAP_META.flatMap((c) => c.backends.map((n) => [n, true]))));
    const picked = names.filter((n) => !allowed || allowed.includes(n));
    return picked.map((n) => {
      const b = backends.find((x) => x.name === n);
      return [n, `${n}${b && b.status ? ` · ${b.status}` : ''}`];
    });
  }

  modelsFor(backend) {
    const b = (this.state.catalog.backends || []).find((x) => x.name === backend);
    return (b && (b.items || b.models || [])) || [];
  }

  backendStatus(name) {
    const b = (this.state.catalog.backends || []).find((x) => x.name === name);
    return b ? (b.enabled === false ? 'dis' : b.status === 'up' ? 'on' : 'off') : 'dis';
  }

  async loadCatalog() {
    if (this.mode === 'admin' && !this.state.simulation) {
      try {
        const r = await fetch('/api/admin/catalog', { credentials: 'same-origin' });
        if (r.ok) this.state.catalog = await r.json();
      } catch (_) { /* keep defaults */ }
    } else if (this.token) {
      try {
        const r = await fetch('/services', { headers: { Authorization: `Bearer ${this.token}` }, credentials: 'same-origin' });
        if (r.ok) {
          const d = await r.json();
          this.state.services = d.services || [];
          this.state.catalog.backends = this.state.services.map((name) => ({ name, enabled: true, status: 'up' }));
        } else if (r.status === 401 || r.status === 403) {
          toast('Bearer token rejected — check scopes / status', 'err');
        }
      } catch (_) { /* ignore */ }
    }
    if (this.onCatalogRefresh) this.onCatalogRefresh();
    this.renderRail();
  }

  mount() {
    clear(this.container);
    this.shell = el('div', { class: 'st-shell' });
    this.backdrop = el('div', { class: 'st-backdrop', onclick: () => this.closeDrawers() });
    this.container.append(this.shell, this.backdrop);
    this.renderTopbar();
    this.renderRail();
    this.renderHuman();
    this.renderInspector();
    this.syncShellClasses();
    this.loadCatalog();
    this.onResize = () => this.syncShellClasses();
    window.addEventListener('resize', this.onResize);
    this.cleanups.push(() => window.removeEventListener('resize', this.onResize));
  }

  destroy() {
    if (this.abort) this.abort.abort();
    for (const fn of this.cleanups) { try { fn(); } catch (_) { /* ignore */ } }
    this.cleanups = [];
  }

  syncShellClasses() {
    const mobile = window.innerWidth <= 920;
    const drawer = window.innerWidth <= 1240;
    this.shell.classList.toggle('rail-open', mobile && this.state.railOpen);
    this.shell.classList.toggle('inspector-open', drawer && this.state.inspectorOpen);
    this.shell.classList.toggle('inspector-closed', !drawer && !this.state.inspectorOpen);
    this.backdrop.classList.toggle('show', (mobile && this.state.railOpen) || (drawer && this.state.inspectorOpen));
    if (this.inspToggle) this.inspToggle.title = this.state.inspectorOpen ? 'Hide Dev Inspector' : 'Show Dev Inspector';
  }

  closeDrawers() {
    this.state.railOpen = false;
    this.state.inspectorOpen = false;
    this.syncShellClasses();
  }

  renderTopbar() {
    const tokenInput = input({
      type: 'password', value: this.token, autocomplete: 'off', spellcheck: 'false',
      placeholder: 'sk-ai-… (session only)',
      oninput: (e) => {
        this.token = e.target.value.trim();
        safeSetToken(this.token);
        this.state.simulation = this.mode === 'standalone' || !!this.token;
        this.updateModePill();
        this.refreshInspector();
        if (this.token) this.loadCatalog();
      },
    });
    this.tokenInput = tokenInput;
    this.modePill = el('span', { class: 'st-mode-pill' });
    this.updateModePill();

    this.inspToggle = el('button', {
      type: 'button', class: 'st-btn sm st-drawer-toggle insp',
      onclick: () => {
        this.state.inspectorOpen = !this.state.inspectorOpen;
        this.syncShellClasses();
      },
    }, '⌘ ', el('span', { class: 'label', text: 'Inspector' }));


    const top = el('header', { class: 'st-topbar' },
      button('☰', () => { this.state.railOpen = !this.state.railOpen; this.syncShellClasses(); }, 'sm icon st-drawer-toggle rail'),
      el('div', { class: 'st-brand' },
        el('img', { src: '/static/logo.png', alt: '' }),
        el('div', {},
          el('div', { class: 'st-brand-title', text: 'Studio' }),
          el('div', { class: 'st-brand-sub', text: 'AGNOSTIC · DOC PAR L’EXPÉRIENCE' })
        )
      ),
      el('div', { class: 'st-topbar-spacer' }),
      el('div', { class: 'st-top-actions' },
        this.modePill,
        el('div', { class: 'st-token-wrap' },
          el('span', { class: 'st-hint', text: 'Bearer' }),
          tokenInput
        ),
        button('↻', () => this.loadCatalog().then(() => toast('Catalog refreshed', 'ok')), 'sm icon'),
        this.inspToggle
      )
    );
    if (this.shell.firstChild) this.shell.replaceChild(top, this.shell.firstChild);
    else this.shell.append(top);
  }

  updateModePill() {
    const sim = this.state.simulation;
    this.modePill.className = `st-mode-pill ${sim ? 'sim' : 'admin'}`.trim();
    this.modePill.textContent = sim
      ? (this.mode === 'standalone' ? 'BEARER · SESSION ONLY' : 'TOKEN SIMULATION')
      : 'ADMIN SESSION';
    document.title = sim ? 'Studio · Token Simulation' : 'Studio · AI Gateway';
  }

  renderRail() {
    const rail = this.shell.querySelector('.st-rail');
    const search = input({ class: 'st-input', placeholder: 'Filter capabilities…', oninput: (e) => renderList(e.target.value.trim().toLowerCase()) });
    const scroll = el('div', { class: 'st-rail-scroll' });
    const count = el('span', {}, '');

    const renderList = (filter = '') => {
      clear(scroll);
      for (const group of GROUPS) {
        const caps = CAP_META.filter((c) => c.group === group.id &&
          (!filter || `${c.title} ${c.path} ${c.backends.join(' ')}`.toLowerCase().includes(filter)));
        if (!caps.length) continue;
        scroll.append(el('div', { class: 'st-group-label', text: group.label }));
        for (const cap of caps) {
          const active = cap.id === this.state.capability;
          scroll.append(el('button', {
            type: 'button', class: `st-cap ${active ? 'active' : ''}`.trim(),
            onclick: () => {
              this.state.capability = cap.id;
              this.state.railOpen = false;
              this.syncShellClasses();
              this.renderRail();
              this.renderHuman();
            },
          },
            el('span', { class: 'st-cap-icon', text: cap.icon }),
            el('span', { class: 'st-cap-text' },
              el('span', { class: 'st-cap-name', text: cap.title }),
              el('span', { class: 'st-cap-path', text: cap.path })
            ),
            el('span', { class: `st-dot ${this.backendStatus(cap.backends[0])}` })
          ));
        }
      }
    };
    const node = el('aside', { class: 'st-rail' },
      el('div', { class: 'st-rail-head' },
        el('div', { class: 'st-rail-title', text: 'CAPABILITIES' }),
        search
      ),
      scroll,
      el('div', { class: 'st-rail-foot' }, el('span', { text: '6 BACKENDS · 9 CAPABILITIES' }), count)
    );
    if (rail) this.shell.replaceChild(node, rail);
    else this.shell.append(node);
    renderList();
  }

  currentMeta() {
    return CAP_META.find((c) => c.id === this.state.capability) || CAP_META[0];
  }

  currentPreview() {
    const inst = this.instances[this.state.capability];
    if (!inst) return { method: 'POST', path: this.currentMeta().path, body: {} };
    return inst.preview();
  }

  renderHuman() {
    const old = this.shell.querySelector('.st-human');
    const meta = this.currentMeta();
    this.resultHost = el('div', { class: 'st-result' });
    this.onCatalogRefresh = null;

    const runBtn = el('button', { type: 'button', class: 'st-btn primary', text: '▶ Execute' });
    runBtn.onclick = () => this.run();
    this.runBtn = runBtn;

    const hero = el('div', { class: 'st-hero' },
      el('div', {},
        el('div', { class: 'st-btn-row', style: { 'margin-bottom': '6px' } },
          badge(`CAPABILITY ${meta.icon}`, 'accent'),
          badge(meta.backends.join(' · '), 'violet')
        ),
        el('h1', { text: meta.title }),
        el('p', { text: this.describe(meta.id) })
      ),
      el('div', { class: 'st-hero-actions' }, runBtn)
    );

    const gate = this.mode === 'standalone' && !this.token
      ? el('div', { class: 'st-gate' },
          el('div', { style: { fontSize: '32px' }, text: '◈' }),
          el('h2', { text: 'Enter a Bearer token' }),
          el('p', { text: 'Paste an sk-ai-… token in the top bar. It is kept only in sessionStorage and used to test your real scopes, allowed models and rate limits.' }),
          button('Focus token field', () => this.tokenInput.focus(), 'primary'))
      : null;

    const instance = (BUILDERS[meta.id] || buildChat)(this);
    this.instances[meta.id] = instance;
    // Real-time Human → Dev Inspector sync for every input/select/checkbox in every capability.
    const syncInspector = () => this.refreshInspector();
    instance.node.addEventListener('input', syncInspector);
    instance.node.addEventListener('change', syncInspector);
    const pane = el('main', { class: 'st-human' },
      el('div', { class: 'st-human-inner' },
        hero, gate,
        el('section', { class: 'st-card' },
          el('div', { class: 'st-card-head' },
            el('span', { class: 'st-card-title', text: 'Request Builder' }),
            el('div', { class: 'st-btn-row' },
              badge('HUMAN PANE', 'accent'),
              button('↻ Sync Inspector', () => this.refreshInspector(), 'sm ghost'))
          ),
          instance.node
        ),
        el('section', { class: 'st-card' },
          el('div', { class: 'st-card-head' },
            el('span', { class: 'st-card-title', text: 'Response' }),
            el('span', { class: 'st-hint', text: 'Streams, media and structured results appear here' })
          ),
          this.resultHost
        )
      )
    );
    if (old) this.shell.replaceChild(pane, old);
    else this.shell.append(pane);
    this.refreshInspector();
  }

  describe(id) {
    const d = {
      chat: 'Streaming chat with collapsible reasoning, system prompt and live tok/s telemetry.',
      systemone: 'One-shot typed decisions: author noul, bool and enum questions and read calibrated probability gauges.',
      'audio-id': 'Identify music from a live mic, shared tab audio or an uploaded clip — with a rich track card.',
      voice: 'Text-to-speech with inline playback and voice selection, plus speech-to-text from 3 capture modes.',
      vision: 'Generate images into a gallery, remove backgrounds with an interactive before/after slider, and OCR.',
      documents: 'Fast/OCR/rich PDF extraction, PDF font & metadata audit, and async video digest with live job polling.',
      detectors: 'Score text with pluggable AI detectors and inspect analyzer-level breakdowns.',
      research: 'Web search with engine badges, SSRF-guarded fetch, map actions and Wayback archive checks.',
      qmd: 'Semantic search over the local knowledge base via JSON-RPC MCP, shown as ranked hits.',
    };
    return d[id] || '';
  }

  // ----------------------------------------------------------- execution core

  buildFetch(preview) {
    if (this.mode === 'standalone' && !this.token) throw new Error('Enter a Bearer token to run requests.');
    const sim = this.state.simulation && !!this.token;
    const path = String(preview.path || '').trim();
    if (!path.startsWith('/')) throw new Error('Request path must start with "/".');
    const method = preview.method || (preview.body || preview.formData || preview.file ? 'POST' : 'GET');
    const headers = { ...(preview.headers || {}) };
    if (preview.file) {
      const fd = new FormData();
      const nested = {};
      for (const [k, v] of Object.entries(preview.formData || {})) {
        if (v === undefined || v === null) continue;
        if (!sim && ADMIN_CONTROL_FIELDS.has(k)) {
          // 'backend' is a real k-ais form field but reserved by the Admin
          // envelope; nested form_data JSON is the backend's supported channel.
          if (!ADMIN_ENVELOPE_FIELDS.has(k)) nested[k] = String(v);
          continue;
        }
        fd.append(k, String(v));
      }
      fd.append(preview.fileField || 'file', preview.file, preview.file.name || 'upload');
      // FormData sets the multipart boundary; an explicit Content-Type would break it.
      for (const k of Object.keys(headers)) if (k.toLowerCase() === 'content-type') delete headers[k];
      if (sim) {
        headers.Authorization = `Bearer ${this.token}`;
        return { url: path, init: { method, headers, body: fd, credentials: 'same-origin' }, sim, envelope: false };
      }
      // Admin Execute expects method/path/(optional headers JSON) as control fields
      // inside the multipart body, and always takes POST on /api/admin/studio/execute.
      fd.append('path', path);
      fd.append('method', method);
      if (Object.keys(preview.headers || {}).length) fd.append('headers', JSON.stringify(preview.headers));
      if (Object.keys(nested).length) fd.append('form_data', JSON.stringify(nested));
      headers['X-CSRF-Token'] = this.csrf;
      return { url: '/api/admin/studio/execute', init: { method: 'POST', headers, body: fd, credentials: 'same-origin' }, sim, envelope: true };
    }
    if (preview.body !== undefined) {
      const isString = typeof preview.body === 'string';
      const bodyBytes = isString ? preview.body : JSON.stringify(preview.body);
      if (!headers['Content-Type']) headers['Content-Type'] = isString ? 'text/plain; charset=utf-8' : 'application/json';
      if (sim) {
        headers.Authorization = `Bearer ${this.token}`;
        return { url: path, init: { method, headers, body: bodyBytes, credentials: 'same-origin' }, sim, envelope: false, body: preview.body };
      }
      headers['X-CSRF-Token'] = this.csrf;
      return {
        url: '/api/admin/studio/execute',
        init: { method: 'POST', headers, body: JSON.stringify({ method, path, headers: preview.headers || {}, body: preview.body }), credentials: 'same-origin' },
        sim, envelope: true, body: preview.body,
      };
    }
    if (sim) {
      headers.Authorization = `Bearer ${this.token}`;
      return { url: path, init: { method, headers, credentials: 'same-origin' }, sim, envelope: false };
    }
    headers['X-CSRF-Token'] = this.csrf;
    return {
      url: '/api/admin/studio/execute',
      init: { method: 'POST', headers, body: JSON.stringify({ method, path, headers: preview.headers || {} }), credentials: 'same-origin' },
      sim, envelope: true,
    };
  }

  async rawFetch(preview, onChunk = null, signal = undefined) {
    const { url, init } = this.buildFetch(preview);
    if (signal) init.signal = signal;
    const t0 = performance.now();
    const resp = await fetch(url, init);
    const latencyMs = Math.round((performance.now() - t0) * 10) / 10;
    const headers = {};
    resp.headers.forEach((v, k) => { headers[k.toLowerCase()] = v; });
    const ct = headers['content-type'] || '';
    const isEventStream = ct.includes('text/event-stream');
    const isBinary = /^image\/|^audio\/|^application\/(zip|octet-stream|pdf)/i.test(ct);
    let text = '', blob = null, buffer = null, json = null;

    if (isEventStream || (onChunk && resp.body && !isBinary)) {
      const reader = resp.body.getReader();
      const dec = new TextDecoder();
      let acc = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        acc += dec.decode(value, { stream: true });
        if (onChunk) onChunk(acc, { status: resp.status, ok: resp.ok, headers }, headers);
      }
      acc += dec.decode();
      text = acc;
    } else if (isBinary) {
      buffer = await resp.arrayBuffer();
      blob = new Blob([buffer], { type: ct || 'application/octet-stream' });
    } else {
      text = await resp.text();
    }
    if (text && (ct.includes('json') || !ct)) {
      try { json = JSON.parse(text); } catch (_) { /* plain text */ }
    }
    const meta = {
      status: resp.status, statusText: resp.statusText, ok: resp.ok,
      latencyMs, headers, contentType: ct,
      upstream: headers['x-studio-upstream'] || headers['x-gateway-upstream'] || 'gateway',
      backend: headers['x-studio-backend'] || '',
      mode: this.state.simulation ? 'token-simulation' : 'admin-session',
    };
    return { status: resp.status, statusText: resp.statusText, ok: resp.ok, headers, contentType: ct, text, json, blob, buffer, meta };
  }

  async run(previewOverride = null) {
    const inst = this.instances[this.state.capability];
    const preview = previewOverride || this.currentPreview();
    if (inst && inst.ensureFile && !inst.ensureFile()) {
      toast(inst.fileError || 'Attach a file first', 'err');
      return;
    }
    if (this.abort) this.abort.abort();
    this.abort = new AbortController();
    if (this.runBtn) this.runBtn.disabled = true;
    const t0 = performance.now();
    const host = this.resultHost;
    if (host) {
      clear(host);
      host.append(el('div', { class: 'st-card' },
        el('div', { class: 'st-inline' }, badge('RUNNING', 'accent'), el('span', { class: 'st-mono st-muted', text: `${preview.method || 'POST'} ${preview.path}` })
      )));
    }
    try {
      if (inst && inst.onBeforeExecute) await inst.onBeforeExecute(preview, this);
      const res = await this.rawFetch(preview, inst && inst.onStreamChunk
        ? (acc, _r, _h) => inst.onStreamChunk(acc, acc, host, this, { latencyMs: Math.round(performance.now() - t0) })
        : null, this.abort.signal);
      this.lastResponse = res;
      if (inst && inst.renderResult) await inst.renderResult(host, res, res.meta);
      else if (host) clear(host).append(el('pre', { class: 'st-pre st-pre-wrap', text: res.text || formatJSON(res.json) }));
      this.renderResponseInspector(res);
    } catch (err) {
      if (err.name === 'AbortError') return;
      if (host) {
        clear(host);
        host.append(el('pre', { class: 'st-pre st-pre-wrap st-err', text: `Network error: ${err.message}` }));
      }
      toast(err.message, 'err');
    } finally {
      if (this.runBtn) this.runBtn.disabled = false;
      this.abort = null;
      this.refreshInspector();
    }
  }

  // --------------------------------------------------------------- snippets

  snippets(preview) {
    const origin = location.origin;
    const path = String(preview.path || '/');
    const method = preview.method || (preview.body || preview.formData || preview.file ? 'POST' : 'GET');
    const url = `${origin}${path}`;
    const auth = '-H "Authorization: Bearer $K_AI_API_KEY"';
    const custom = Object.entries(preview.headers || {}).map(([k, v]) => `-H '${qs(k)}: ${qs(v)}'`).join(' ');
    if (preview.file) {
      const parts = Object.entries(preview.formData || {}).map(([k, v]) => `-F '${qs(k)}=${qs(v)}'`);
      parts.push(`-F '${qs(preview.fileField || 'file')}=@${preview.file.name || 'file'}'`);
      const wenv = `with-env curls -p k-ai -X ${method} '${url}' ${custom} ${parts.join(' ')}`.replace(/\s+/g, ' ').trim();
      const curl = `curl -X ${method} '${url}' ${auth} ${custom} ${parts.join(' ')}`.replace(/\s+/g, ' ').trim();
      const py = `import os, httpx\n\nwith httpx.Client(timeout=120) as c:\n    r = c.${method.toLowerCase()}(\n        "${url}",\n        headers={"Authorization": "Bearer " + os.environ["K_AI_API_KEY"]},\n        files={"${preview.fileField || 'file'}": ("${preview.file.name || 'file'}", open("${preview.file.name || 'file'}", "rb"))},\n        data=${formatJSON(preview.formData || {})},\n    )\n    print(r.status_code, r.text[:4000])`;
      const js = `const token = process.env.K_AI_API_KEY;\nconst fd = new FormData();\n${Object.entries(preview.formData || {}).map(([k, v]) => `fd.append(${JSON.stringify(k)}, ${JSON.stringify(String(v))});`).join('\n')}\nfd.append("file", fileInput.files[0]);\nconst r = await fetch(${JSON.stringify(url)}, { method: ${JSON.stringify(method)}, headers: { Authorization: "Bearer " + token }, body: fd });\nconsole.log(r.status, await r.text());`;
      return { 'with-env curls': wenv, curl, 'Python (httpx)': py, 'JS (fetch)': js };
    }
    let bodyStr = '';
    if (preview.body !== undefined) bodyStr = typeof preview.body === 'string' ? preview.body : JSON.stringify(preview.body);
    const headerParts = Object.entries(preview.headers || {})
      .filter(([k]) => k.toLowerCase() !== 'authorization')
      .map(([k, v]) => `-H '${qs(k)}: ${qs(v)}'`);
    const bodyArgs = bodyStr ? ` -H 'Content-Type: application/json' -d '${qs(bodyStr)}'` : '';
    const wenv = `with-env curls -p k-ai -X ${method} '${url}' ${headerParts.join(' ')}${bodyArgs}`.replace(/\s+/g, ' ').trim();
    const curl = `curl -X ${method} '${url}' ${auth} ${headerParts.join(' ')}${bodyArgs}`.replace(/\s+/g, ' ').trim();
    const py = `import os, httpx\n\nwith httpx.Client(timeout=120) as c:\n    r = c.${method.toLowerCase()}(\n        "${url}",\n        headers={"Authorization": "Bearer " + os.environ["K_AI_API_KEY"]}${preview.headers ? ', ' + formatJSON(preview.headers) : ''},\n${bodyStr ? `        json=${formatJSON(preview.body)},\n` : ''}    )\n    print(r.status_code, r.text[:4000])`;
    const js = `const token = process.env.K_AI_API_KEY;\nconst r = await fetch(${JSON.stringify(url)}, {\n  method: ${JSON.stringify(method)},\n  headers: { Authorization: "Bearer " + token${preview.headers ? ', ...' + formatJSON(preview.headers) : ''}${bodyStr ? ', "Content-Type": "application/json"' : ''} },\n${bodyStr ? `  body: JSON.stringify(${formatJSON(preview.body)}),\n` : ''}});\nconsole.log(r.status, await r.text());`;
    return { 'with-env curls': wenv, curl, 'Python (httpx)': py, 'JS (fetch)': js };
  }

  // ------------------------------------------------------------- inspector UI

  renderInspector() {
    const old = this.shell.querySelector('.st-inspector');
    const tabs = [['preview', 'Preview'], ['snippets', 'Snippets'], ['raw', 'Raw'], ['response', 'Response']];
    const tabBar = el('div', { class: 'st-insp-tabs' }, tabs.map(([id, label]) =>
      el('button', {
        type: 'button', class: `st-insp-tab ${this.state.inspectorTab === id ? 'active' : ''}`.trim(),
        text: label,
        onclick: () => { this.state.inspectorTab = id; this.renderInspector(); },
      })
    ));
    const body = el('div', { class: 'st-insp-body' });
    const node = el('aside', { class: 'st-inspector' },
      el('div', { class: 'st-insp-head' },
        el('div', { class: 'st-insp-title' },
          el('span', { text: 'SYNCED DEV INSPECTOR' }),
          button('×', () => { this.state.inspectorOpen = false; this.syncShellClasses(); }, 'sm ghost')
        ),
        tabBar
      ),
      body
    );
    if (old) this.shell.replaceChild(node, old);
    else this.shell.append(node);
    this.inspectorBody = body;
    this.refreshInspector();
  }

  refreshInspector() {
    if (!this.inspectorBody) return;
    if (this.rawEditing && this.state.inspectorTab === 'raw') return;
    const tab = this.state.inspectorTab;
    const preview = this.currentPreview();
    if (tab !== 'raw') {
      if (!this.rawEditing) this.raw = { method: preview.method || 'POST', path: preview.path, body: preview.body !== undefined ? formatJSON(preview.body) : '{}' };
    }
    clear(this.inspectorBody);
    if (tab === 'preview') this.renderPreviewTab(preview);
    else if (tab === 'snippets') this.renderSnippetsTab(preview);
    else if (tab === 'raw') this.renderRawTab();
    else this.renderResponseInspector(this.lastResponse);
  }

  renderPreviewTab(preview) {
    const { url } = this.buildFetchSafe(preview);
    this.inspectorBody.append(
      el('div', { class: 'st-card-title', text: 'LIVE REQUEST PREVIEW' }),
      el('div', { class: 'st-req-line' },
        el('span', { class: 'st-method', text: preview.method || 'POST' }),
        el('span', { class: 'st-truncate', text: preview.path })
      ),
      el('div', { class: 'st-inline' },
        badge(this.state.simulation ? 'BEARER SIMULATION' : 'ADMIN EXECUTE', this.state.simulation ? 'warn' : 'accent'),
        badge(url.startsWith('/api/admin') ? 'PROTECTED ENVELOPE' : 'DIRECT BACKEND')
      ),
      preview.file ? el('div', { class: 'st-file-chip' }, `FILE ${preview.file.name} · ${formatBytes(preview.file.size)}`) : null,
      el('div', { class: 'st-card-title', text: 'PAYLOAD' }),
      el('pre', { class: 'st-pre st-pre-wrap', text: preview.formData ? formatJSON({ ...preview.formData, [preview.fileField || 'file']: preview.file ? `<${preview.file.name}>` : '<no file>' }) : (preview.body !== undefined ? formatJSON(preview.body) : '(no body)') }),
      el('div', { class: 'st-hint', text: 'Updates on every form edit. Raw Editor is bidirectional.' })
    );
  }

  buildFetchSafe(preview) {
    try { return this.buildFetch(preview); } catch (_) { return { url: preview.path || '/' }; }
  }

  renderSnippetsTab(preview) {
    const snips = this.snippets(preview);
    for (const [label, code] of Object.entries(snips)) {
      this.inspectorBody.append(el('div', { class: 'st-snippet' },
        el('div', { class: 'st-snippet-head' },
          el('span', { class: 'st-card-title', text: label }),
          copyButton(() => code)
        ),
        el('pre', { text: code })
      ));
    }
    this.inspectorBody.append(el('div', { class: 'st-hint', text: 'Snippets use $K_AI_API_KEY via env — no literal tokens are embedded.' }));
  }

  renderRawTab() {
    const methodSel = select([['GET', 'GET'], ['POST', 'POST'], ['PUT', 'PUT'], ['PATCH', 'PATCH'], ['DELETE', 'DELETE']], { value: this.raw.method });
    const pathIn = input({ class: 'st-mono', value: this.raw.path, placeholder: '/k-ais/detect' });
    const bodyIn = textarea({ class: 'st-mono', rows: '12', value: this.raw.body, placeholder: '{}', onkeydown: (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); this.runRaw(); }
    } });
    const onEdit = () => {
      this.raw = { method: methodSel.value, path: pathIn.value.trim(), body: bodyIn.value };
      this.rawEditing = true;
      try {
        const parsed = bodyIn.value.trim() ? JSON.parse(bodyIn.value) : {};
        const capId = this.inferCapability(this.raw.path);
        if (capId && capId !== this.state.capability) {
          this.state.capability = capId;
          this.renderRail();
          this.renderHuman();
        }
        const inst = this.instances[this.state.capability];
        if (inst && inst.applyRaw && parsed && typeof parsed === 'object') inst.applyRaw(parsed);
      } catch (_) { /* partial JSON while typing */ }
      this.rawEditing = false;
    };
    pathIn.addEventListener('input', onEdit);
    methodSel.addEventListener('change', onEdit);
    bodyIn.addEventListener('input', onEdit);

    this.inspectorBody.append(
      el('div', { class: 'st-card-title', text: 'BIDIRECTIONAL RAW EDITOR' }),
      el('div', { class: 'st-inline' }, methodSel, pathIn),
      el('div', { class: 'st-field' }, el('label', { text: 'JSON body' }), bodyIn),
      el('div', { class: 'st-btn-row' },
        button('▶ Execute Raw (Ctrl+Enter)', () => this.runRaw(), 'sm primary'),
        button('↺ Sync from form', () => {
          const p = this.currentPreview();
          this.raw = { method: p.method || 'POST', path: p.path, body: p.body !== undefined ? formatJSON(p.body) : '{}' };
          this.renderRawTab();
        }, 'sm'),
        button('Copy', () => copyText(this.raw.body), 'sm')
      ),
      el('div', { class: 'st-hint', text: 'Editing here updates the Human pane controls; editing the form updates this editor.' })
    );
  }

  inferCapability(path) {
    const routes = [
      ['/web/audio', 'audio-id'],
      ['/k-ais/tts', 'voice'], ['/k-ais/stt', 'voice'],
      ['/k-ais/image/', 'vision'], ['/k-ais/nobg', 'vision'], ['/k-ais/ocr', 'vision'],
      ['/k-ais/pdf/', 'documents'], ['/k-ais/video/', 'documents'], ['/k-ais/jobs/', 'documents'],
      ['/k-ais/detect', 'detectors'],
      ['/web/', 'research'],
      ['/qmd/', 'qmd'],
      ['/ollaya/v1/systemone', 'systemone'], ['/colibri/v1/systemone', 'systemone'],
      ['/v1/chat/completions', 'chat'], ['/openvino/', 'chat'], ['/colibri/', 'chat'],
    ];
    const hit = routes.find(([prefix]) => path.startsWith(prefix));
    return hit ? hit[1] : null;
  }

  runRaw() {
    let body;
    try { body = this.raw.body.trim() ? JSON.parse(this.raw.body) : undefined; }
    catch (err) { toast(`Raw JSON invalid: ${err.message}`, 'err'); return; }
    this.run({ method: this.raw.method, path: this.raw.path, body });
  }

  renderResponseInspector(res) {
    if (!this.inspectorBody) return;
    if (this.state.inspectorTab !== 'response') return;
    clear(this.inspectorBody);
    if (!res) {
      this.inspectorBody.append(el('div', { class: 'st-hint', text: 'Execute a request to inspect status, latency, upstream node, headers and response body.' }));
      return;
    }
    const m = res.meta || {};
    const code = res.status;
    this.inspectorBody.append(
      el('div', { class: 'st-card-title', text: 'LIVE RESPONSE INSPECTOR' }),
      el('div', { class: 'st-resp-meta' },
        badge(`HTTP ${code || '0'}`, code >= 200 && code < 300 ? 'ok' : code >= 400 ? 'err' : 'warn'),
        badge(`${m.latencyMs ?? 0} ms`, 'accent'),
        m.upstream ? badge(`UPSTREAM ${m.upstream}`, 'violet') : null,
        m.backend ? badge(`BACKEND ${m.backend}`) : null,
        badge(m.mode || '', 'accent')
      ),
      el('div', { class: 'st-card-head', style: { 'margin-top': '6px' } },
        el('span', { class: 'st-card-title', text: 'HEADERS' }),
        copyButton(() => formatJSON(res.headers))
      ),
      el('div', { class: 'st-headers' },
        Object.entries(res.headers || {}).flatMap(([k, v]) => [
          el('span', { class: 'k', title: k, text: k }),
          el('span', { class: 'st-truncate', title: v, text: v }),
        ])
      ),
      el('div', { class: 'st-card-head' },
        el('span', { class: 'st-card-title', text: 'BODY' }),
        copyButton(() => res.json ? formatJSON(res.json) : (res.text || (res.blob ? `<binary ${res.blob.type} ${formatBytes(res.blob.size)}>` : '')))
      ),
      res.blob
        ? el('div', { class: 'st-card' },
            badge(res.blob.type, 'ok'), badge(formatBytes(res.blob.size)),
            res.blob.type.startsWith('image/') ? el('img', { src: URL.createObjectURL(res.blob), alt: 'Response', style: { width: '100%', marginTop: '10px', borderRadius: '6px' } }) : null,
            res.blob.type.startsWith('audio/') ? el('audio', { controls: true, src: URL.createObjectURL(res.blob), style: { width: '100%', marginTop: '10px' } }) : null,
            el('div', { class: 'st-btn-row', style: { 'margin-top': '8px' } }, button('↓ Download', () => downloadBlob(res.blob, `response-${Date.now()}`), 'sm'))
          )
        : el('pre', { class: 'st-pre st-pre-wrap', text: res.json ? formatJSON(res.json) : (res.text || '(empty response)') })
    );
  }
}

// ------------------------------------------------------------------- boot

export function mountStudio(container, options = {}) {
  const app = new StudioApp(container, options);
  app.mount();
  return app;
}

const standaloneRoot = document.getElementById('studio-root');
if (standaloneRoot) {
  mountStudio(standaloneRoot, { mode: 'standalone' });
}
