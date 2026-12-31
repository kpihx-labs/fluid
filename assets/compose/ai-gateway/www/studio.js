/* AI Gateway Studio - 100% live-discovered dynamic UI, zero hardcoding.
 * Every option is fetched from GET /studio/schema (Admin session or Bearer token).
 * Live meta_config drives slider bounds/defaults and upload size limits.
 * Simple by default + collapsible Advanced Parameters on every capability.
 * Admin-only Meta-Config accordions edit live bounds (GET/PATCH/POST /api/admin/meta-config).
 * Zero-build ES module. Token simulation uses a session-scoped browser store ONLY.
 * Works standalone at /studio (Bearer token) or embedded as the Admin Dashboard Studio tab.
 */

const TOKEN_KEY = 'ai_gw_studio_bearer';
const RAIL_KEY = 'ai_gw_studio_rail_collapsed';
const INSP_KEY = 'ai_gw_studio_inspector_collapsed';

function loadBool(key, fallback = false) {
  try { const v = localStorage.getItem(key); return v === null ? fallback : v === '1'; }
  catch (_) { return fallback; }
}
function saveBool(key, value) {
  try { localStorage.setItem(key, value ? '1' : '0'); } catch (_) { /* storage blocked */ }
}
// Keep fixed drawers and backdrops below the visible top bar(s) so toggles stay usable.
function syncDrawerTop() {
  let bottom = 0;
  for (const bar of document.querySelectorAll('.topbar, .st-topbar')) {
    const r = bar.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) bottom = Math.max(bottom, r.bottom);
  }
  document.documentElement.style.setProperty('--drawer-top', `${Math.round(bottom)}px`);
}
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

// --------------------------------------------------------------------- helpers

// Collect live options from introspected backend payloads (strings or {id,value,name,label}).
function toOptions(items, { empty = '', emptyLabel = 'Auto / default', labelFn = null } = {}) {
  const out = [];
  if (empty !== null) out.push([empty, emptyLabel]);
  const seen = new Set();
  for (const item of Array.isArray(items) ? items : []) {
    const value = typeof item === 'string' ? item
      : String(item?.value ?? item?.id ?? item?.name ?? item?.model_name ?? '').trim();
    if (!value || seen.has(value)) continue;
    seen.add(value);
    const label = labelFn ? labelFn(item, value) : (typeof item === 'string' ? value : String(item?.label || item?.name || value));
    out.push([value, label]);
  }
  return out;
}

function ctxLabel(n) {
  const v = Number(n || 0);
  if (v >= 1000) return `${Math.round(v / 1000)}K ctx`;
  return v ? `${v} ctx` : '';
}

function formatContext(meta) {
  const parts = [];
  if (meta?.context_length) parts.push(`${Number(meta.context_length).toLocaleString()} CTX`);
  if (Array.isArray(meta?.modalities) && meta.modalities.length) parts.push(meta.modalities.join('+').toUpperCase());
  if (meta?.device) parts.push(String(meta.device).toUpperCase());
  return parts;
}

// Simple-by-default accordion: advanced parameters stay collapsed until requested.
function advanced(title = 'Advanced Parameters', hint = '', ...children) {
  const summary = el('summary', { class: 'st-advanced-summary' },
    el('span', { class: 'st-advanced-caret', text: '▸' }),
    el('span', { text: title }),
    hint ? el('span', { class: 'st-advanced-hint', text: hint }) : null
  );
  return el('details', { class: 'st-advanced' }, summary, el('div', { class: 'st-advanced-body' }, ...children));
}

// Self-documenting, collapsed-by-default live guidance accordion.
// Renders ONLY fields present on the live /studio/schema entry; returns null
// (gracefully hidden) when no guidance exists. options: { title, marker, dataPrefix, speedBadge }.
function guidanceAccordion(entry, options = {}) {
  const g = entry && typeof entry === 'object' ? entry : null;
  const description = String(g?.summary || g?.description || '').trim();
  const when = String(g?.when_to_use || '').trim();
  const limitations = String(g?.limitations || '').trim();
  const speed = String(g?.speed_hint || '').trim();
  const tips = Array.isArray(g?.tips) ? g.tips.map((t) => String(t || '').trim()).filter(Boolean) : [];
  if (!description && !when && !limitations && !speed && !tips.length) return null;

  const attrs = { class: 'st-guide' };
  if (options.marker) attrs[options.marker] = '';
  const rowAttrs = (key) => {
    const out = { class: 'st-guide-row', [`data-guide-${key}`]: '' };
    if (options.dataPrefix) out[`data-${options.dataPrefix}-${key}`] = '';
    return out;
  };
  const addRow = (label, text, key) => text
    ? el('div', rowAttrs(key),
        el('span', { class: 'st-guide-label', text: label }),
        el('span', { class: 'st-guide-text', text }))
    : null;

  const title = String(options.title || 'Guide');
  const speedChip = speed && options.speedBadge !== false
    ? el('span', { class: 'st-guide-speed' }, badge(speed, 'accent')) : null;
  const summary = el('summary', { class: 'st-guide-summary' },
    el('span', { class: 'st-guide-caret', text: '▸' }),
    el('span', { class: 'st-guide-icon', text: 'ⓘ' }),
    el('span', { text: `Guide · ${title}` }),
    speedChip
  );
  const rows = [
    addRow('Description', description, 'description'),
    addRow('When to use', when, 'when'),
    addRow('Limitations', limitations, 'limitations'),
    addRow('Speed', speed, 'speed'),
    tips.length ? el('div', rowAttrs('tips'),
      el('span', { class: 'st-guide-label', text: 'Tips' }),
      el('ul', { class: 'st-guide-tips' }, tips.map((t) => el('li', { text: t })))) : null,
  ];
  return el('details', attrs, summary, el('div', { class: 'st-guide-body' }, ...rows));
}

// Merge live guidance objects (e.g. Auto /v1 or a selected mode/backend override).
function mergeGuidance(...entries) {
  const list = entries.filter((g) => g && typeof g === 'object');
  if (!list.length) return null;
  const collect = (key, sep = ' ') => list.map((g) => g[key]).filter(Boolean).join(sep);
  const tips = list.flatMap((g) => Array.isArray(g.tips) ? g.tips : []);
  return {
    summary: collect('summary'),
    when_to_use: collect('when_to_use'),
    limitations: collect('limitations'),
    speed_hint: collect('speed_hint', ' · '),
    tips,
  };
}

// Selected live mode/backend guidance overrides the general guidance fields,
// retaining general tips when the specific entry has none.
function overlayGuidance(base, overlay) {
  if (!base && !overlay) return null;
  const out = { ...(base || {}), ...(overlay || {}) };
  if (overlay && !overlay.tips && base?.tips) out.tips = base.tips;
  return out;
}

// Live-discovered chip group (single selection) with description/latency hints.
function chipGroup(items, initial, onSelect, hintFn = null) {
  const bar = el('div', { class: 'st-chips' });
  let current = initial;
  const buttons = new Map();
  for (const item of items) {
    const value = typeof item === 'string' ? item : String(item?.id ?? item?.value ?? '');
    if (!value) continue;
    const label = typeof item === 'string' ? value : String(item?.label || value);
    const hint = hintFn ? hintFn(item, value) : (typeof item === 'object' ? (item.description || item.notes || '') : '');
    const b = el('button', {
      type: 'button', class: `st-chip ${value === current ? 'active' : ''}`.trim(),
      title: hint || undefined, text: label,
      onclick: () => {
        current = value;
        for (const [k, node] of buttons) node.classList.toggle('active', k === value);
        onSelect(value, item);
      },
    });
    buttons.set(value, b);
    bar.append(b);
  }
  return { node: bar, value: () => current, select: (v) => {
    current = v;
    for (const [k, node] of buttons) node.classList.toggle('active', k === v);
  } };
}

// Auto-first default: with no explicit user selection, prefer a live 'auto'
// option whenever the backend exposes one - never force CPU or an arbitrary pick.
function setSelectOptions(sel, options, preferred = '') {
  const cur = preferred || sel.value || '';
  clear(sel);
  for (const [value, label] of options) sel.append(el('option', { value, text: label }));
  if (cur && options.some(([v]) => v === cur)) sel.value = cur;
  else if (options.some(([v]) => v === 'auto')) sel.value = 'auto';
  else if (options.length) sel.value = options[0][0];
  return sel.value;
}

// ------------------------------------------------------- live meta_config UI

let sliderSeq = 0;
function formatSliderValue(value, step, unit = '') {
  const n = Number(value);
  if (!Number.isFinite(n)) return `-${unit}`;
  const s = String(step ?? '');
  const decimals = s.includes('.') ? Math.min(3, s.split('.')[1].length) : 0;
  const text = decimals ? n.toFixed(decimals) : String(Math.round(n));
  return `${text}${unit}`;
}

// Range slider whose bounds/step/default come from live meta_config parameters.
// Fallbacks are used only before the first schema arrives (zero regression).
function sliderControl(app, scope, paramKeys, opts = {}) {
  const keys = Array.isArray(paramKeys) ? paramKeys : [paramKeys];
  const fb = opts.fallback || {};
  const fbMin = Number(fb.min ?? 0);
  const fbMax = Number(fb.max ?? 100);
  const fbStep = Number(fb.step ?? 1);
  const fbDef = Number(fb.default ?? fb.value ?? fbMin);
  const unit = opts.unit || '';
  const label = opts.label || keys[0];
  const id = `st-slider-${++sliderSeq}`;
  const range = el('input', {
    id, type: 'range', class: 'st-input st-slider',
    min: String(fbMin), max: String(fbMax), step: String(fbStep), value: String(fbDef),
  });
  const valueBadge = el('span', { class: 'st-slider-badge' });
  const scaleMin = el('span', { text: formatSliderValue(fbMin, fbStep, unit) });
  const scaleMax = el('span', { text: formatSliderValue(fbMax, fbStep, unit) });
  const scale = el('div', { class: 'st-slider-scale' }, scaleMin, scaleMax);
  const node = el('div', { class: 'st-field st-slider-field' },
    el('label', { for: id, text: label }),
    el('div', { class: 'st-slider-row' },
      el('div', { class: 'st-slider-head' },
        opts.hint ? el('span', { class: 'st-hint', text: opts.hint }) : el('span'),
        valueBadge
      ),
      range,
      scale
    )
  );
  let userTouched = false;
  let currentDefault = fbDef;
  function paint() {
    const text = formatSliderValue(range.value, range.step || fbStep, unit);
    valueBadge.textContent = text;
    range.setAttribute('aria-valuetext', text);
    range.title = `${label}: ${text} · ${range.min}–${range.max} · default ${formatSliderValue(currentDefault, range.step || fbStep, unit)}`;
  }
  function applyBounds() {
    const meta = app.metaParam(scope, ...keys) || {};
    const read = (k, fallback) => {
      const v = Number(meta[k]);
      return Number.isFinite(v) ? v : fallback;
    };
    let min = read('min', fbMin);
    let max = read('max', fbMax);
    let step = read('step', fbStep);
    let def = read('default', fbDef);
    if (!(max > min)) { max = min + (fbMax > fbMin ? fbMax - fbMin : 1); }
    if (!(step > 0)) step = Math.max(0.01, (max - min) / 100);
    def = Math.min(max, Math.max(min, def));
    const prev = Number(range.value);
    range.min = String(min);
    range.max = String(max);
    range.step = String(step);
    currentDefault = def;
    range.value = String(userTouched ? Math.min(max, Math.max(min, Number.isFinite(prev) ? prev : def)) : def);
    scaleMin.textContent = formatSliderValue(min, step, unit);
    scaleMax.textContent = formatSliderValue(max, step, unit);
    paint();
  }
  range.addEventListener('input', () => { userTouched = true; paint(); });
  range.addEventListener('change', () => { userTouched = true; paint(); });
  applyBounds();
  return {
    node, range,
    value: () => Number(range.value),
    set: (v) => {
      const n = Number(v);
      if (!Number.isFinite(n)) return;
      userTouched = true;
      range.value = String(Math.min(Number(range.max), Math.max(Number(range.min), n)));
      paint();
    },
    refresh: applyBounds,
  };
}

function formatLimit(n) {
  const v = Number(n);
  return Number.isInteger(v) ? String(v) : v.toFixed(1).replace(/\.0$/, '');
}

function uploadLimitBadge(app, scope, kind = 'file') {
  const b = badge('', 'accent');
  const update = () => {
    const mb = app.uploadLimit(scope, kind);
    b.textContent = mb != null ? `MAX ${formatLimit(mb)} MB` : 'LIVE UPLOAD LIMIT';
    b.className = mb != null ? 'st-badge accent' : 'st-badge';
    b.title = `Live configured upload limit · ${scope}${kind !== 'file' ? ` / ${kind}` : ''}`;
  };
  update();
  app.liveUpdaters.push(update);
  return b;
}

// Admin-only per-capability Meta-Config editor (PATCH + POST reset, live refresh).
const META_PARAMS = {
  chat: ['temperature', 'max_tokens'],
  vision: ['image_steps', 'image_cfg'],
  'audio-id': ['record_duration_sec', 'offset_sec', 'duration_sec'],
  voice: ['stt_record_duration_sec'],
  qmd: ['limit', 'min_score'],
  research: ['search_pages', 'search_limit'],
  documents: [],
  global: [],
};
const CAP_META_SCOPES = {
  chat: ['chat', 'global'],
  systemone: ['systemone', 'global'],
  'audio-id': ['audio-id', 'global'],
  voice: ['voice', 'global'],
  vision: ['vision', 'global'],
  documents: ['documents', 'global'],
  detectors: ['detectors', 'global'],
  research: ['research', 'global'],
  qmd: ['qmd', 'global'],
};

function metaConfigSection(app) {
  if (app.mode !== 'admin') return null;
  const scopes = CAP_META_SCOPES[app.state.capability] || ['global'];
  const details = scopes.map((scope) => {
    const sc = app.metaScope(scope);
    const directKeys = ['max_upload_mb', 'timeout_sec', 'max_concurrency'];
    const direct = {};
    const directGrid = el('div', { class: 'st-metacfg-grid' }, directKeys.map((k) => {
      const inp = input({ type: 'number', step: '1', min: '1', value: sc.limits?.[k] != null ? String(sc.limits[k]) : (sc[k] != null ? String(sc[k]) : '') });
      direct[k] = inp;
      return field(k, inp);
    }));
    const liveParams = sc.parameters && typeof sc.parameters === 'object' ? sc.parameters : {};
    const paramKeys = [...new Set([...(META_PARAMS[scope] || []), ...Object.keys(liveParams)])];
    const paramDefaults = {};
    const paramList = el('div', { class: 'st-param-list' }, paramKeys.map((key) => {
      const p = liveParams[key] || {};
      const bounds = ['min', 'max', 'step'].filter((b) => p[b] != null).map((b) => `${b} ${p[b]}`).join(' · ');
      const inp = input({
        type: 'number', step: p.step != null ? String(p.step) : 'any',
        min: p.min != null ? String(p.min) : undefined,
        max: p.max != null ? String(p.max) : undefined,
        value: p.default != null ? String(p.default) : (sc[key] != null ? String(sc[key]) : ''),
      });
      paramDefaults[key] = inp;
      return el('div', { class: 'st-param-row' },
        el('div', { class: 'st-inline', style: { 'justify-content': 'space-between' } },
          el('span', { class: 'st-param-title', style: { margin: '0' }, text: key }),
          bounds ? el('span', { class: 'st-hint', text: bounds }) : null
        ),
        el('div', { class: 'st-param-inputs', style: { 'grid-template-columns': 'minmax(0, 1fr)' } },
          field('Default / value', inp)
        )
      );
    }));
    const status = el('div', { class: 'st-status' });
    const saveBtn = button('Save scope', async () => {
      const payload = {};
      for (const [k, inp] of Object.entries(direct)) {
        if (inp.value.trim() === '') continue;
        const n = Number(inp.value);
        if (Number.isFinite(n)) payload[k] = n;
      }
      const parameters = {};
      for (const [key, inp] of Object.entries(paramDefaults)) {
        if (inp.value.trim() === '') continue;
        const n = Number(inp.value);
        if (Number.isFinite(n)) parameters[key] = n;
      }
      if (Object.keys(parameters).length) payload.parameters = parameters;
      saveBtn.disabled = true;
      status.textContent = `Saving ${scope}…`;
      try {
        await app.apiAdmin(`/api/admin/meta-config/${encodeURIComponent(scope)}`, 'PATCH', payload);
        await app.loadSchema(true);
        app.refreshMetaConfig();
        window.dispatchEvent(new CustomEvent('ai-gw-meta-config-changed'));
        toast(`Meta-config "${scope}" saved & applied live`, 'ok');
      } catch (err) {
        status.textContent = err.message;
        toast(err.message, 'err');
      } finally {
        saveBtn.disabled = false;
      }
    }, 'sm primary');
    const resetBtn = button('Reset scope', async () => {
      resetBtn.disabled = true;
      status.textContent = `Resetting ${scope}…`;
      try {
        await app.apiAdmin(`/api/admin/meta-config/${encodeURIComponent(scope)}/reset`, 'POST');
        await app.loadSchema(true);
        app.refreshMetaConfig();
        window.dispatchEvent(new CustomEvent('ai-gw-meta-config-changed'));
        toast(`Meta-config "${scope}" reset to defaults`, 'ok');
      } catch (err) {
        status.textContent = err.message;
        toast(err.message, 'err');
      } finally {
        resetBtn.disabled = false;
      }
    }, 'sm danger');
    const limits = [
      sc.max_upload_mb != null ? badge(`MAX ${formatLimit(sc.max_upload_mb)} MB`, 'accent') : null,
      sc.timeout_sec != null ? badge(`${sc.timeout_sec}s`) : null,
      sc.max_concurrency != null ? badge(`${sc.max_concurrency} CONC`) : null,
    ].filter(Boolean);
    const summary = el('summary', { class: 'st-metacfg-summary' },
      el('span', { class: 'st-metacfg-caret', text: '▸' }),
      el('span', { text: `Meta-Config · ${scope}` }),
      ...limits,
      badge('ADMIN', 'violet')
    );
    return el('details', {
      class: 'st-metacfg',
      dataset: { scope },
    }, summary, el('div', { class: 'st-metacfg-body' },
      el('div', { class: 'st-card-title', text: 'Direct limits' }),
      directGrid,
      paramKeys.length ? el('div', { class: 'st-card-title', text: 'Parameter bounds & defaults' }) : null,
      paramKeys.length ? paramList : null,
      el('div', { class: 'st-btn-row' }, saveBtn, resetBtn),
      status
    ));
  });
  return el('section', { class: 'st-card st-metacfg-card' },
    el('div', { class: 'st-card-head' },
      el('span', { class: 'st-card-title', text: 'Meta-Config · Live limits & bounds' }),
      el('div', { class: 'st-btn-row' }, badge('ADMIN ONLY', 'accent'), badge('LIVE SCHEMA', 'violet'))
    ),
    el('div', { class: 'st-hint', style: { 'margin-bottom': '10px' }, text: 'Changes apply immediately to sliders, upload limits and timeouts. Saved in admin meta-config overrides.' }),
    ...details
  );
}


const STUDIO_LOGO_SVG = '<svg viewBox="0 0 64 64" fill="none" aria-hidden="true">' +
  '<g stroke="var(--logo-ink, currentColor)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">' +
  '<rect x="17" y="17" width="30" height="30" rx="5"/>' +
  '<path d="M24 9v8M32 9v8M40 9v8M24 47v8M32 47v8M40 47v8"/>' +
  '<path d="M9 24h8M9 32h8M9 40h8M47 24h8M47 32h8M47 40h8"/>' +
  '</g>' +
  '<polygon points="32,22 42,32 32,42 22,32" stroke="var(--logo-accent, #d4a15e)" stroke-width="2.2" stroke-linejoin="round"/>' +
  '<circle cx="32" cy="32" r="3.2" fill="var(--logo-accent, #d4a15e)"/>' +
  '</svg>';
const STUDIO_ICON_SUN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"/></svg>';
const STUDIO_ICON_MOON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.5 14.2A8.5 8.5 0 1 1 9.8 3.5a6.6 6.6 0 0 0 10.7 10.7Z"/></svg>';
const STUDIO_THEME_KEY = 'pi-ui-theme';
const STUDIO_COLOR_MQ = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;

function studioSvgNode(markup) {
  if (typeof document.createRange === 'function') {
    return document.createRange().createContextualFragment(markup);
  }
  return el('span', { 'aria-hidden': 'true' });
}
function readStudioSavedTheme() {
  try {
    const s = localStorage.getItem(STUDIO_THEME_KEY);
    return s === 'light' || s === 'dark' ? s : null;
  } catch (_) { return null; }
}
function studioOsTheme() { return STUDIO_COLOR_MQ && !STUDIO_COLOR_MQ.matches ? 'light' : 'dark'; }
function studioTheme() { return readStudioSavedTheme() || studioOsTheme(); }
function syncStudioThemeToggle() {
  const top = document.querySelector('.st-topbar');
  if (top) {
    const old = top.querySelector('.k-icon-btn');
    if (old) old.replaceWith(studioThemeToggle());
  }
}
function applyStudioTheme() {
  if (typeof document !== 'undefined' && document.documentElement &&
      typeof document.documentElement.setAttribute === 'function') {
    document.documentElement.setAttribute('data-theme', studioTheme());
  }
  syncStudioThemeToggle();
}
function studioThemeToggle() {
  const next = studioTheme() === 'dark' ? 'light' : 'dark';
  const label = next === 'light' ? 'Switch to light theme' : 'Switch to dark theme';
  const icon = studioSvgNode(next === 'light' ? STUDIO_ICON_SUN : STUDIO_ICON_MOON);
  return el('button', {
    class: 'k-icon-btn', type: 'button', 'aria-label': label, title: label,
    onclick: () => {
      const manualNext = studioTheme() === 'dark' ? 'light' : 'dark';
      try { localStorage.setItem(STUDIO_THEME_KEY, manualNext); } catch (_) {}
      applyStudioTheme();
    },
  }, icon);
}
applyStudioTheme();
if (STUDIO_COLOR_MQ) {
  const onStudioOsChange = () => { if (!readStudioSavedTheme()) applyStudioTheme(); };
  if (STUDIO_COLOR_MQ.addEventListener) STUDIO_COLOR_MQ.addEventListener('change', onStudioOsChange);
  else if (STUDIO_COLOR_MQ.addListener) STUDIO_COLOR_MQ.addListener(onStudioOsChange);
}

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
    } else if (key === 'dataset') {
      Object.assign(node.dataset, val);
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
  const url = typeof URL.createObjectURL === 'function' ? URL.createObjectURL(blob) : '';
  const a = el('a', { href: url, download: filename });
  if (document.body) document.body.append(a);
  a.click();
  a.remove();
  if (url) setTimeout(() => { if (typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url); }, 30000);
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
  // Support both button(label, fn, 'cls') and button(label, { class, onClick }).
  if (onclick && typeof onclick === 'object') {
    const opts = onclick;
    return el('button', {
      type: 'button', class: `st-btn ${opts.class || ''}`.trim(),
      onclick: opts.onClick || opts.onclick,
    }, label);
  }
  return el('button', { type: 'button', class: `st-btn ${cls}`.trim(), onclick }, label);
}

function copyButton(getText, label = 'Copy', cls = 'sm') {
  return button(label, async (ev) => {
    // Keep summary-embedded copy buttons from toggling their parent <details>.
    if (ev && ev.stopPropagation) ev.stopPropagation();
    if (ev && ev.preventDefault) ev.preventDefault();
    const ok = await copyText(typeof getText === 'function' ? getText() : getText);
    toast(ok ? 'Copied to clipboard' : 'Clipboard unavailable', ok ? 'ok' : 'err');
  }, cls);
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

function dropzoneWidget(accept, hint, onFile, app = null, scope = '', kind = 'file') {
  let current = null;
  const hidden = input({ type: 'file', accept, style: { display: 'none' }, onchange: (e) => {
    if (e.target.files && e.target.files[0]) set(e.target.files[0]);
  } });
  const content = el('div', { class: 'st-dropzone-content' });
  const limitBadge = app && scope ? uploadLimitBadge(app, scope, kind) : null;
  const limitRow = () => limitBadge
    ? el('div', { class: 'st-dropzone-limit' }, limitBadge)
    : null;
  const defaultContent = () => [
    el('div', { class: 'st-dropzone-title', text: 'Drop a file here, click to browse, or paste' }),
    el('div', { class: 'st-dropzone-sub', text: hint }),
    limitRow(),
  ];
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
    const mb = app && scope ? app.uploadLimit(scope, kind) : null;
    const over = mb != null && file.size > mb * 1024 * 1024;
    clear(content);
    content.append(
      el('div', { class: 'st-dropzone-title', text: file.name || 'Pasted file' }),
      el('div', { class: 'st-dropzone-sub', text: `${formatBytes(file.size)} · click or drop to replace` }),
      el('div', { class: 'st-dropzone-limit' },
        limitRow(),
        over ? badge(`EXCEEDS MAX ${formatLimit(mb)} MB`, 'warn') : null
      )
    );
    onFile && onFile(file);
  }
  clear(content);
  content.append(...defaultContent());
  return {
    node: zone, file: () => current, set,
    reset: () => { current = null; hidden.value = ''; clear(content); content.append(...defaultContent()); },
  };
}

function recorderWidget(app, capId, onFile) {
  const scope = capId === 'voice' ? 'voice' : 'audio-id';
  const paramKey = capId === 'voice' ? 'stt_record_duration_sec' : 'record_duration_sec';
  let mode = 'mic';
  let file = null;
  let recording = false;
  let mediaRecorder = null;
  let mediaStream = null;
  let audioCtx = null;
  let analyser = null;
  let timerId = null;
  let rafId = null;
  let chunks = [];
  let countdown = 8;

  const canvas = el('canvas', { class: 'st-wave', width: 640, height: 96 });
  const countdownEl = el('div', { class: 'st-countdown', text: '' });
  const recBtn = el('button', { type: 'button', class: 'st-rec-btn', text: '●', title: 'Start / stop capture' });
  const statusEl = el('div', { class: 'st-hint', text: 'Ready - choose a capture mode and press record.' });
  const durationSlider = sliderControl(app, scope, paramKey, {
    label: capId === 'voice' ? 'STT record duration' : 'Shazam record duration',
    unit: 's',
    fallback: { min: 1, max: 30, step: 1, default: 8 },
  });
  durationSlider.node.style.flex = '1 1 140px';
  durationSlider.node.style.maxWidth = '260px';
  durationSlider.range.addEventListener('input', () => { if (!recording) countdownEl.textContent = ''; });
  app.liveUpdaters.push(durationSlider.refresh);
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
  }, app, scope, 'audio');
  const stage = el('div', { class: 'st-rec-stage' });

  const uploadLimit = uploadLimitBadge(app, scope, 'audio');
  function renderChip() {
    clear(fileChip);
    const mb = app.uploadLimit(scope, 'audio');
    fileChip.append(el('div', { class: 'st-inline' },
      uploadLimit,
      mb != null && file && file.size > mb * 1024 * 1024 ? badge(`EXCEEDS MAX ${formatLimit(mb)} MB`, 'warn') : null
    ));
    if (file) fileChip.append(el('div', { class: 'st-file-chip' }, `♫ ${file.name || 'capture'} · ${formatBytes(file.size)}`, badge('READY', 'ok')));
  }
  renderChip();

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
          toast('No audio shared - enable "Share tab audio" in the picker', 'err');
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
        statusEl.textContent = `Captured ${formatBytes(file.size)} - ready to identify/transcribe.`;
        countdownEl.textContent = '';
        renderStage();
      };
      mediaRecorder.start(250);
      recording = true;
      countdown = durationSlider.value();
      countdownEl.textContent = `${countdown}s`;
      statusEl.textContent = mode === 'tab' ? 'Capturing tab/system audio…' : 'Listening on live microphone…';
      recBtn.classList.add('recording');
      recBtn.textContent = '■';
      renderStage();
      drawWave();
      const started = Date.now();
      const captureDuration = durationSlider.value();
      timerId = setInterval(() => {
        const left = Math.max(0, captureDuration - (Date.now() - started) / 1000);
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
        el('div', { class: 'st-inline' }, recBtn, durationSlider.node),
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
  const providerSel = select([], { onchange: () => { refreshModels(); app.refreshInspector(); } });
  const modelSel = select([['', 'auto / first live model']], { onchange: () => { renderModelBadges(); app.refreshInspector(); } });
  const modelBadges = el('div', { class: 'st-badge-row' });
  const guideHost = el('div', { class: 'st-guide-host' });
  const promptIn = textarea({ rows: '3', placeholder: 'Ask anything…' });
  promptIn.value = 'Explain in three short bullets why streaming responses feel faster.';
  const systemIn = textarea({ rows: '2', placeholder: 'Optional system prompt…' });
  const tempIn = sliderControl(app, 'chat', 'temperature', {
    label: 'Temperature', fallback: { min: 0, max: 2, step: 0.1, default: 0.7 },
  });
  const maxTokensIn = sliderControl(app, 'chat', 'max_tokens', {
    label: 'Max tokens', fallback: { min: 1, max: 32768, step: 1, default: 512 },
  });
  app.liveUpdaters.push(() => { tempIn.refresh(); maxTokensIn.refresh(); });
  const streamIn = el('input', { type: 'checkbox', checked: true });

  const PROVIDERS = ['openvino', 'colibri'];
  function providerOptions() {
    const live = [];
    for (const name of PROVIDERS) {
      const b = app.backend(name);
      const models = app.modelsFor(name);
      if (b.enabled !== false && models.length) live.push([name, `${name} · ${models.length} live models`]);
    }
    if (live.length === 1) return live;
    return [['v1', 'Auto (/v1) · route by live model'], ...live];
  }
  function refreshModels() {
    const cur = modelSel.value;
    const b = providerSel.value || 'v1';
    const opts = b === 'v1'
      ? toOptions(PROVIDERS.flatMap((p) => app.modelsFor(p).map((m) => ({
          id: m.id, label: `${m.id} · ${p}${m.context_length ? ' · ' + ctxLabel(m.context_length) : ''}`,
        }))))
      : toOptions(app.modelsFor(b), { empty: '', emptyLabel: 'auto / first live model',
          labelFn: (m) => `${m.id}${m.context_length ? ' · ' + ctxLabel(m.context_length) : ''}` });
    setSelectOptions(modelSel, opts, cur);
    renderModelBadges();
    renderGuide();
  }
  function renderGuide() {
    clear(guideHost);
    const b = providerSel.value || 'v1';
    const entry = b === 'v1'
      ? mergeGuidance(...PROVIDERS.map((p) => app.backend(p).guidance))
      : app.backend(b).guidance;
    guideHost.append(guidanceAccordion(entry, { title: b === 'v1' ? 'Auto (/v1)' : b }));
  }
  function refreshAll() {
    setSelectOptions(providerSel, providerOptions(), providerSel.value);
    refreshModels();
    app.refreshInspector();
  }
  function renderModelBadges() {
    clear(modelBadges);
    const meta = app.modelMeta(providerSel.value, modelSel.value);
    for (const text of formatContext(meta)) modelBadges.append(badge(text, 'violet'));
    if (meta?.description) modelBadges.append(el('span', { class: 'st-hint st-truncate', text: meta.description, title: meta.description }));
  }
  refreshAll();
  app.onSchemaRefresh = refreshAll;

  const node = el('div', { class: 'st-form-stack' },
    el('div', { class: 'st-form-grid' },
      field('Provider', providerSel),
      field('Model', modelSel)
    ),
    modelBadges,
    guideHost,
    field('Your prompt', promptIn),
    advanced('Advanced Parameters', 'system prompt · sampling · streaming',
      field('System prompt', systemIn),
      el('div', { class: 'st-form-grid' },
        tempIn.node,
        maxTokensIn.node
      ),
      el('label', { class: 'st-check' }, streamIn, 'Stream SSE chunks (zero buffering)')
    )
  );

  const preview = () => {
    const b = providerSel.value || 'v1';
    const path = b === 'v1' ? '/v1/chat/completions' : `/${b}/v1/chat/completions`;
    const body = {
      messages: [
        ...(systemIn.value.trim() ? [{ role: 'system', content: systemIn.value.trim() }] : []),
        { role: 'user', content: promptIn.value },
      ],
      temperature: tempIn.value(),
      max_tokens: maxTokensIn.value(),
      stream: streamIn.checked,
    };
    const model = modelSel.value || (app.modelsFor(b)[0]?.id || '');
    if (model) body.model = model;
    const headers = (b === 'v1' && !modelSel.value) ? { 'X-Gateway-Auto-Model': '1' } : undefined;
    return { method: 'POST', path, body, headers, stream: streamIn.checked };
  };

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
    let reasoning = '';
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
    if (reasoning.trim()) {
      thinkBox.style.display = '';
      thinkPre.textContent = reasoning.trim();
    }
    clear(answerBox);
    answerBox.append(markdown(content), el('span', { class: 'st-cursor' }));
  }

  function renderResult(host, res, meta) {
    const events = parseSSE(res.text || '');
    let content = '';
    let rtext = '';
    let usage = null;
    let model = '';
    let metrics = null;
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
    const fbFrom = res.headers && (typeof res.headers.get === 'function'
      ? res.headers.get('x-gateway-fallback-from') : res.headers['x-gateway-fallback-from']);
    const fbModel = res.headers && (typeof res.headers.get === 'function'
      ? res.headers.get('x-gateway-fallback-model') : res.headers['x-gateway-fallback-model']);
    if (fbFrom) badges.push(badge(`FALLBACK ${fbFrom} → ${fbModel || 'healthy backend'}`, 'warn'));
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

  return { node, preview, renderResult, requiresFile: () => false, ensureFile: () => true, onStreamChunk, applyRaw: (p) => {
    if (Array.isArray(p.messages)) {
      const sys = p.messages.find((m) => m.role === 'system');
      const usr = [...p.messages].reverse().find((m) => m.role === 'user');
      if (sys) systemIn.value = sys.content || '';
      if (usr) promptIn.value = usr.content || '';
    }
    if (p.model) {
      const owner = PROVIDERS.find((name) => app.modelsFor(name).some((m) => m.id === p.model));
      if (owner && providerSel.value !== owner) { providerSel.value = owner; refreshModels(); }
      if (owner || providerSel.value === 'v1') modelSel.value = p.model;
    }
    if (p.temperature !== undefined) tempIn.set(p.temperature);
    if (p.max_tokens !== undefined) maxTokensIn.set(p.max_tokens);
    if (p.stream !== undefined) streamIn.checked = !!p.stream;
  } };
}

function buildSystemOne(app) {
  const PROVIDERS = ['ollaya', 'colibri'];
  const backendSel = select([], { onchange: () => { refreshModels(); app.refreshInspector(); } });
  const modelSel = select([['', 'auto / first live model']]);
  const modelHint = el('div', { class: 'st-hint' });
  const guideHost = el('div', { class: 'st-guide-host' });
  const stateIn = textarea({ rows: '3', placeholder: 'Describe the state to evaluate…' });
  stateIn.value = 'Customer says: I was charged twice and want a refund.';
  const questionsHost = el('div', { class: 'st-form-stack' });
  let rows = [];

  function providerOptions() {
    return PROVIDERS
      .filter((name) => app.backend(name).enabled !== false && app.modelsFor(name).length)
      .map((name) => [name, `${name} · typed decisions (${app.modelsFor(name).length} live models)`]);
  }
  function refreshModels() {
    const cur = modelSel.value;
    const b = backendSel.value || 'ollaya';
    const models = app.modelsFor(b);
    setSelectOptions(modelSel, toOptions(models, { empty: '', emptyLabel: 'auto / first live model',
      labelFn: (m) => `${m.id}${m.description ? ' · ' + m.description.slice(0, 72) : ''}` }), cur);
    const sel = modelSel.selectedOptions[0];
    modelHint.textContent = models.length
      ? (models.find((m) => m.id === modelSel.value)?.description || `${models.length} live decision models discovered`)
      : 'No live decision models discovered for this provider.';
    if (sel) sel.title = modelHint.textContent;
    renderGuide();
  }
  function renderGuide() {
    clear(guideHost);
    guideHost.append(guidanceAccordion(app.backend('ollaya').guidance, { title: 'System-1 · ollaya' }));
  }
  function refreshAll() {
    setSelectOptions(backendSel, providerOptions(), backendSel.value || 'ollaya');
    refreshModels();
    app.refreshInspector();
  }

  function addRow(data = {}) {
    const name = input({ value: data.name || `q${rows.length + 1}`, placeholder: 'question key' });
    const type = select([
      ['noul', 'noul (yes/no probability)'],
      ['score', 'score (numeric score)'],
      ['choice', 'choice (criteria)'],
    ], {});
    if (data.type) type.value = data.type;
    const instructions = input({ value: data.instructions || '', placeholder: 'Short literal instruction…' });
    const initialOptions = Array.isArray(data.options)
      ? data.options
      : String(data.options || 'approve, reject, escalate').split(',').map((s) => s.trim()).filter(Boolean);
    const options = input({ value: initialOptions.join(', '), placeholder: 'comma-separated options' });
    const row = el('div', { class: 'st-card', style: { padding: '10px' } });
    const optWrap = field('Options (choice only)', options);
    const syncOpts = () => { optWrap.style.display = type.value === 'choice' ? '' : 'none'; };
    type.addEventListener('change', syncOpts);
    const remove = button('×', () => { rows = rows.filter((r) => r !== row); row.remove(); app.refreshInspector(); }, 'sm danger');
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

  // 1-click intent presets: generic prompt templates, zero backend/credential hardcoding.
  const presets = [
    { label: 'Refund Triage', state: 'Customer says: I was charged twice and want a refund.', questions: [
      { name: 'wants_refund', type: 'noul', instructions: 'Does the customer ask for their money back?' },
      { name: 'duplicate_charge', type: 'noul', instructions: 'Does the customer report being charged more than once?' },
      { name: 'route', type: 'choice', instructions: 'Which handling route fits best?', options: ['refund', 'review', 'escalate'] },
    ] },
    { label: 'Urgency / Spam', state: 'Inbound message awaiting prioritization.', questions: [
      { name: 'urgent', type: 'noul', instructions: 'Does this require immediate attention?' },
      { name: 'spam', type: 'noul', instructions: 'Is this unsolicited promotional content?' },
    ] },
    { label: 'Intent', state: 'Classify the primary intent of this message.', questions: [
      { name: 'intent', type: 'choice', instructions: 'What is the primary intent?', options: ['question', 'complaint', 'purchase', 'other'] },
    ] },
  ];
  const presetBar = el('div', { class: 'st-btn-row' },
    el('span', { class: 'st-label', text: 'QUICK INTENTS' }),
    ...presets.map((p) => button(p.label, () => {
      stateIn.value = p.state;
      clear(questionsHost);
      rows = [];
      for (const q of p.questions) addRow(q);
      app.refreshInspector();
    }, 'sm'))
  );

  addRow({ name: 'wants_refund', type: 'noul', instructions: 'Does the customer ask for their money back?' });
  refreshAll();
  app.onSchemaRefresh = refreshAll;

  const node = el('div', { class: 'st-form-stack' },
    el('div', { class: 'st-form-grid' }, field('Provider', backendSel), field('Live model', modelSel)),
    modelHint,
    guideHost,
    presetBar,
    field('State / context', stateIn),
    el('div', { class: 'st-card-head' },
      el('span', { class: 'st-card-title', text: 'Visual question builder' }),
      button('+ Add question', () => { addRow(); app.refreshInspector(); }, 'sm')
    ),
    questionsHost,
    advanced('Advanced Parameters', 'decision gates',
      el('div', { class: 'st-hint', text: 'All questions are submitted in a single typed request.' })
    )
  );

  const preview = () => {
    const questions = {};
    for (const row of rows) {
      const q = row._get();
      // Ollaya /v1/systemone accepts only noul, score and choice (never bool).
      const type = ['noul', 'score', 'choice'].includes(q.type) ? q.type : 'noul';
      if (type === 'choice') {
        const opts = q.options.length ? q.options : ['approve', 'review', 'reject'];
        const criteria = {};
        for (const opt of opts) {
          criteria[opt] = q.instructions ? `${q.instructions} (${opt})` : `Select when ${opt} applies`;
        }
        questions[q.key] = { type: 'choice', criteria };
      } else {
        questions[q.key] = { type, instructions: q.instructions };
      }
    }
    const b = backendSel.value || 'ollaya';
    const model = modelSel.value || app.backend(b).default_model || (app.modelsFor(b)[0]?.id || '');
    return { method: 'POST', path: `/${b}/v1/systemone`, body: { model, state: stateIn.value, questions } };
  };

  function renderResult(host, res, meta) {
    let answers = {};
    let model = '';
    try {
      const parsed = JSON.parse(res.text || '{}');
      answers = parsed.answers || {};
      model = parsed.model || '';
    } catch (_) {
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
      const verdict = p >= 0.8 ? 'ACT (high confidence)' : p <= 0.2 ? 'DECLINE (high confidence)' : 'ESCALATE (ambiguous)';
      return gauge(key, p, `${a.type || 'noul'} · ${verdict}`, p >= 0.6 && p < 0.8);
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
  return { node, preview, renderResult, requiresFile: () => false, ensureFile: () => true, applyRaw: (p) => {
    if (p.state !== undefined) stateIn.value = p.state;
    if (p.model) {
      const owner = PROVIDERS.find((name) => app.modelsFor(name).some((m) => m.id === p.model));
      if (owner && backendSel.value !== owner) { backendSel.value = owner; refreshModels(); }
      modelSel.value = p.model;
    }
    if (p.questions && typeof p.questions === 'object') {
      clear(questionsHost);
      rows = [];
      for (const [key, q] of Object.entries(p.questions)) {
        const opts = Array.isArray(q.options) ? q.options : (q.criteria && typeof q.criteria === 'object' ? Object.keys(q.criteria) : []);
        const instr = typeof q.instructions === 'string' ? q.instructions : (typeof q.criteria === 'string' ? q.criteria : '');
        addRow({ name: key, type: q.type === 'enum' ? 'choice' : q.type, instructions: instr, options: opts });
      }
    }
  } };
}

function buildAudioId(app) {
  const rec = recorderWidget(app, 'audio-id', () => app.refreshInspector());
  const modeSel = select([], { onchange: () => { renderModeHint(); app.refreshInspector(); } });
  const modeHint = el('div', { class: 'st-hint' });
  const guideHost = el('div', { class: 'st-guide-host' });
  const defaults = () => app.optionsFor('web', 'audio').defaults || {};
  const offsetIn = sliderControl(app, 'audio-id', 'offset_sec', {
    label: 'Offset (s)', unit: 's',
    fallback: { min: 0, max: 120, step: 0.1, default: Number(defaults().offset ?? 0) },
  });
  const durationIn = sliderControl(app, 'audio-id', 'duration_sec', {
    label: 'Duration (s)', unit: 's',
    fallback: { min: 1, max: 120, step: 1, default: Number(defaults().duration ?? 12) },
  });
  app.liveUpdaters.push(() => { offsetIn.refresh(); durationIn.refresh(); });

  function renderModeHint() {
    const modes = app.optionsFor('web', 'audio').modes || [];
    const hit = modes.find((m) => (m.value ?? m.id) === modeSel.value);
    modeHint.textContent = hit?.description || '';
    renderGuide();
  }
  function renderGuide() {
    clear(guideHost);
    const audio = app.optionsFor('web', 'audio');
    const hit = (audio.modes || []).find((m) => (m.value ?? m.id) === modeSel.value);
    const tips = [...(Array.isArray(audio.guidance?.tips) ? audio.guidance.tips : [])];
    if (hit?.description && !tips.includes(hit.description)) tips.push(hit.description);
    const entry = audio.guidance ? { ...audio.guidance, tips } : null;
    guideHost.append(guidanceAccordion(entry, { title: `Shazam Audio ID · ${modeSel.value || 'mode'}` }));
  }
  function refreshAll() {
    const modes = app.optionsFor('web', 'audio').modes || [];
    setSelectOptions(modeSel, toOptions(modes, { empty: null }), modeSel.value);
    renderModeHint();
    app.refreshInspector();
  }
  refreshAll();
  app.onSchemaRefresh = refreshAll;

  const node = el('div', { class: 'st-form-stack' },
    rec.node,
    field('Recognition mode', modeSel),
    modeHint,
    guideHost,
    advanced('Advanced Parameters', 'clip window',
      el('div', { class: 'st-form-grid' },
        offsetIn.node,
        durationIn.node
      )
    )
  );

  const preview = () => ({
    method: 'POST', path: '/web/audio',
    formData: { mode: modeSel.value, offset: String(offsetIn.value()), duration: String(durationIn.value()) },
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
  return { node, preview, renderResult, requiresFile: () => true,
    ensureFile: () => rec.getFile(), fileError: 'Record or upload an audio clip first.',
    applyRaw: (p) => {
      if (p.mode) modeSel.value = String(p.mode);
      if (p.offset !== undefined) offsetIn.set(p.offset);
      if (p.duration !== undefined) durationIn.set(p.duration);
    } };
}

function buildVoice(app) {
  let subtab = 'tts';
  const host = el('div');
  const guideHost = el('div', { class: 'st-guide-host' });
  const ttsText = textarea({ rows: '4', placeholder: 'Text to synthesize…' });
  ttsText.value = 'Hello from the agnostic AI Gateway Studio.';
  const langSel = select([['', 'All languages']]);
  const voiceSearch = input({ placeholder: 'Search live voices…' });
  const voiceSel = select([]);
  const voiceCount = el('span', { class: 'st-hint' });
  const rateIn = input({ placeholder: '+0%' });
  const pitchIn = input({ placeholder: '+0Hz' });
  const ttsBackend = select([['auto', 'Auto / live default']]);
  const rec = recorderWidget(app, 'voice', () => app.refreshInspector());
  const sttBackend = select([]);
  const sttModel = select([]);
  const sttLang = select([]);

  const ttsSchema = () => app.schemaFor('k-ais', 'tts');
  const sttSchema = () => app.schemaFor('k-ais', 'stt');

  function popularLocales() {
    const pop = ttsSchema().popular_voices || [];
    const locales = ttsSchema().locales || [];
    const preferred = pop.filter((v) => typeof v === 'string' && /^(fr|en)-/.test(v))
      .map((v) => String(v).split('-').slice(0, 2).join('-'));
    return [...new Set([...preferred, ...locales])];
  }

  function refreshLanguages() {
    const cur = langSel.value;
    setSelectOptions(langSel, toOptions(popularLocales(), { empty: '', emptyLabel: 'All languages' }), cur);
  }

  function refreshVoices(forceDefault = false) {
    const schema = ttsSchema();
    const voices = Array.isArray(schema.voices) ? schema.voices : [];
    const pop = new Set(Array.isArray(schema.popular_voices) ? schema.popular_voices : []);
    const q = voiceSearch.value.trim().toLowerCase();
    const lang = langSel.value;
    const cur = forceDefault ? '' : voiceSel.value;
    const filtered = voices.filter((v) => {
      const id = String(v?.id ?? v?.value ?? '');
      const loc = String(v?.locale || '');
      if (lang && loc !== lang && !id.toLowerCase().startsWith(lang.toLowerCase())) return false;
      if (q && !`${id} ${v?.label || ''} ${loc} ${v?.gender || ''}`.toLowerCase().includes(q)) return false;
      return !!id;
    });
    clear(voiceSel);
    voiceSel.append(el('option', { value: '', text: 'Auto / live default voice' }));
    const groups = new Map();
    const group = (name) => {
      if (!groups.has(name)) {
        const og = el('optgroup', { label: name });
        groups.set(name, og);
        voiceSel.append(og);
      }
      return groups.get(name);
    };
    const optFor = (v) => {
      const id = String(v.id ?? v.value);
      return el('option', { value: id, text: String(v.label || id) });
    };
    // Curated popular FR/EN first, then other popular, then all live locales.
    const popFrEn = filtered.filter((v) => pop.has(String(v.id ?? v.value)) && /^(fr|en)-/.test(String(v.id ?? v.value)));
    const popOther = filtered.filter((v) => pop.has(String(v.id ?? v.value)) && !/^(fr|en)-/.test(String(v.id ?? v.value)));
    if (popFrEn.length) for (const v of popFrEn) group('★ Popular · FR / EN').append(optFor(v));
    if (popOther.length) for (const v of popOther) group('Popular · other').append(optFor(v));
    for (const v of filtered) {
      const id = String(v.id ?? v.value);
      if (pop.has(id)) continue;
      const loc = String(v.locale || id.split('-').slice(0, 2).join('-'));
      group(`Locale · ${loc}`).append(optFor(v));
    }
    if (!filtered.length) voiceCount.textContent = `0 / ${voices.length} live voices`;
    else voiceCount.textContent = `${filtered.length} / ${voices.length} live voices`;
    // Auto-first: omit the voice field until the user explicitly picks one.
    const wanted = cur;
    voiceSel.value = wanted && filtered.some((v) => String(v.id ?? v.value) === wanted) ? wanted : '';
  }

  function refreshBackends() {
    const available = (app.backend('k-ais').tools?.tts) || {};
    const keys = Object.keys(available).filter((k) => available[k]?.available !== false);
    setSelectOptions(ttsBackend, toOptions(['auto', ...keys], { empty: null }), ttsBackend.value || 'auto');
  }

  function refreshStt() {
    const s = sttSchema();
    const engines = s.engines || [];
    setSelectOptions(sttBackend, toOptions(engines.includes('auto') ? engines : ['auto', ...engines], { empty: null }), sttBackend.value || 'auto');
    setSelectOptions(sttModel, toOptions(s.models || [], { empty: '', emptyLabel: 'auto / live default model',
      labelFn: (m) => `${m.label || m.id}${m.installed ? '' : ' (not installed)'}` }), sttModel.value || '');
    const langs = s.languages || [];
    const langItems = langs.includes('auto') ? langs : ['auto', ...langs];
    setSelectOptions(sttLang, toOptions(langItems, { empty: null,
      labelFn: (l) => l === 'auto' ? 'auto (detect)' : l }), sttLang.value || 'auto');
  }

  function refreshAll() {
    const s = ttsSchema();
    refreshLanguages();
    refreshVoices();
    refreshBackends();
    refreshStt();
    if (s.rate?.format && !rateIn.placeholder.includes('min')) {
      rateIn.placeholder = `${s.rate.default || '+0%'} · ${s.rate.format} (${s.rate.min}..${s.rate.max})`;
      pitchIn.placeholder = `${s.pitch?.default || '+0Hz'} · ${s.pitch?.format || ''} (${s.pitch?.min ?? -100}..${s.pitch?.max ?? 100})`;
    }
    renderGuide();
    app.refreshInspector();
  }
  function renderGuide() {
    clear(guideHost);
    guideHost.append(guidanceAccordion(
      subtab === 'tts' ? ttsSchema().guidance : sttSchema().guidance,
      { title: subtab === 'tts' ? 'TTS · Text → Speech' : 'STT · Speech → Text' }
    ));
  }

  langSel.addEventListener('change', () => { refreshVoices(); app.refreshInspector(); });
  voiceSearch.addEventListener('input', () => { refreshVoices(); app.refreshInspector(); });

  function renderSub() {
    clear(host);
    if (subtab === 'tts') {
      host.append(el('div', { class: 'st-form-stack' },
        guideHost,
        field('Text', ttsText),
        field('Language', langSel),
        el('div', { class: 'st-field' },
          el('label', { text: 'Voice' }),
          voiceSearch,
          voiceSel,
          voiceCount
        ),
        advanced('Advanced Parameters', 'rate · pitch · engine',
          el('div', { class: 'st-form-grid' },
            field('Rate', rateIn),
            field('Pitch', pitchIn)
          ),
          field('Engine', ttsBackend)
        )
      ));
    } else {
      host.append(el('div', { class: 'st-form-stack' },
        guideHost,
        rec.node,
        el('div', { class: 'st-form-grid' },
          field('Engine', sttBackend),
          field('Model', sttModel)
        ),
        field('Language', sttLang)
      ));
    }
    renderGuide();
    app.refreshInspector();
  }
  const tabs = subtabs([['tts', 'TTS · Text → Speech'], ['stt', 'STT · Speech → Text']], subtab, (id) => { subtab = id; renderSub(); });
  refreshAll();
  app.onSchemaRefresh = refreshAll;
  renderSub();
  const node = el('div', { class: 'st-form-stack' }, tabs, host);

  const preview = () => subtab === 'tts'
    ? { method: 'POST', path: '/k-ais/tts', body: {
        text: ttsText.value, backend: ttsBackend.value,
        ...(voiceSel.value ? { voice: voiceSel.value } : {}),
        ...(rateIn.value.trim() ? { rate: rateIn.value.trim() } : {}),
        ...(pitchIn.value.trim() ? { pitch: pitchIn.value.trim() } : {}),
      } }
    : { method: 'POST', path: '/k-ais/stt', formData: { backend: sttBackend.value,
        ...(sttModel.value ? { model: sttModel.value } : {}),
        ...(sttLang.value && sttLang.value !== 'auto' ? { language: sttLang.value } : {}),
      }, file: rec.getFile(), fileField: 'file' };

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
  return { node, preview, renderResult, requiresFile: () => subtab === 'stt',
    ensureFile: () => subtab === 'tts' ? true : rec.getFile(),
    fileError: 'Record or upload an audio clip first.' };
}

function buildVision(app) {
  let subtab = 'generate';
  const container = el('div');
  const gallery = [];
  const galleryHost = el('div', { class: 'st-gallery' });

  const promptIn = textarea({ rows: '3', placeholder: 'Describe the image…' });
  promptIn.value = 'A minimalist glass sculpture of a prism on a dark studio backdrop, soft cyan rim light';
  const negativeIn = input({ placeholder: 'Things to avoid (optional)' });
  const modelSel = select([]);
  const sizeSel = select([]);
  const stepsIn = sliderControl(app, 'vision', 'image_steps', {
    label: 'Steps', fallback: { min: 1, max: 100, step: 1, default: 20 },
  });
  const cfgIn = sliderControl(app, 'vision', 'image_cfg', {
    label: 'CFG scale', fallback: { min: 1, max: 30, step: 0.5, default: 7 },
  });
  app.liveUpdaters.push(() => { stepsIn.refresh(); cfgIn.refresh(); });
  const seedIn = input({ type: 'number', placeholder: 'random' });

  const nobgDrop = dropzoneWidget('image/*', 'PNG, JPG, WebP · drag, drop or paste', () => app.refreshInspector(), app, 'vision', 'image');
  const nobgBackend = select([], { onchange: () => {
    renderNobgGuide();
    renderNobgControls();
    app.refreshInspector();
  } });
  const nobgDevice = select([]);
  const nobgBgColor = input({ placeholder: 'auto / hex, e.g. ffffff' });
  const nobgFgColor = input({ placeholder: 'optional hex, e.g. 1e1e1e or auto' });
  const nobgBgThreshold = input({ placeholder: '0.0 – 1.0 (optional)' });
  const nobgFgThreshold = input({ placeholder: '0.0 – 1.0 (optional)' });
  const nobgStrict = el('input', { type: 'checkbox' });
  const nobgTrim = el('input', { type: 'checkbox' });
  const guideHost = el('div', { class: 'st-guide-host' });
  const nobgAdvancedHost = el('div');
  const ocrDrop = dropzoneWidget('image/*', 'PNG, JPG, WebP · drag, drop or paste', () => app.refreshInspector(), app, 'vision', 'image');
  const ocrBackend = select([]);
  const ocrLang = select([]);

  const imgSchema = () => app.schemaFor('k-ais', 'image');
  const nobgSchema = () => app.schemaFor('k-ais', 'nobg');
  const ocrSchema = () => app.schemaFor('k-ais', 'ocr');

  // Backend catalog comes exclusively from k-ais's live schema.nobg.backends.
  function nobgBackends() {
    const list = (nobgSchema().backends || []).filter((b) => b && b.id && b.available !== false);
    if (list.length) return list;
    const tools = (app.backend('k-ais').tools?.nobg) || {};
    return Object.keys(tools)
      .filter((id) => tools[id]?.available !== false)
      .map((id) => ({ id, label: id }));
  }

  function nobgMeta() {
    return nobgBackends().find((b) => b.id === nobgBackend.value) || {};
  }

  function renderNobgGuide() {
    renderGuide();
  }
  function renderGuide() {
    clear(guideHost);
    if (subtab === 'nobg') {
      const meta = nobgMeta();
      const id = meta.id || nobgBackend.value || 'auto';
      const tips = Array.isArray(nobgSchema().guidance?.tips) ? nobgSchema().guidance.tips : [];
      guideHost.append(guidanceAccordion({ ...meta, tips }, {
        title: `Remove Background · ${meta.label || id}`,
        marker: 'data-nobg-guide',
        dataPrefix: 'nobg',
      }));
    } else if (subtab === 'generate') {
      guideHost.append(guidanceAccordion(imgSchema().guidance, { title: 'Generate' }));
    } else {
      guideHost.append(guidanceAccordion(ocrSchema().guidance, { title: 'OCR' }));
    }
  }

  function renderNobgControls() {
    const supports = nobgMeta().supports || {};
    const wasOpen = !!(nobgAdvancedHost.querySelector && nobgAdvancedHost.querySelector('details')?.open);
    const children = [];
    if (supports.device) {
      children.push(field('Device', nobgDevice, 'Semantic matting compute device (ignored by color-unmixing backends).'));
    }
    const colors = [];
    if (supports.bg_color) colors.push(field('Background color (optional)', nobgBgColor));
    if (supports.fg_color) colors.push(field('Foreground color (optional)', nobgFgColor));
    if (supports.bg_threshold) colors.push(field('BG snap threshold (0–1)', nobgBgThreshold));
    if (supports.fg_threshold) colors.push(field('FG similarity threshold (0–1)', nobgFgThreshold));
    if (colors.length) children.push(el('div', { class: 'st-form-grid' }, ...colors));
    const flags = [];
    if (supports.strict) flags.push(el('label', { class: 'st-check' }, nobgStrict, el('span', { text: 'Strict (require FG colors)' })));
    if (supports.trim) flags.push(el('label', { class: 'st-check' }, nobgTrim, el('span', { text: 'Trim transparent edges' })));
    if (flags.length) children.push(el('div', { class: 'st-inline', style: { 'flex-wrap': 'wrap' } }, ...flags));
    if (!children.length) children.push(el('div', { class: 'st-hint', text: 'No extra parameters for this backend.' }));
    const hint = ['device', 'bg_color', 'fg_color', 'bg_threshold', 'fg_threshold', 'strict', 'trim']
      .filter((k) => supports[k]).join(' · ');
    clear(nobgAdvancedHost);
    const details = advanced('Advanced Parameters', hint, ...children);
    details.open = wasOpen;
    nobgAdvancedHost.append(details);
  }

  function nobgFormData() {
    const fd = {};
    if (nobgBackend.value) fd.backend = nobgBackend.value;
    const supports = nobgMeta().supports || {};
    if (supports.device && nobgDevice.value) fd.device = nobgDevice.value;
    const addText = (key, node) => {
      if (!supports[key]) return;
      const v = String(node.value || '').trim();
      if (v) fd[key] = v;
    };
    addText('bg_color', nobgBgColor);
    addText('fg_color', nobgFgColor);
    addText('bg_threshold', nobgBgThreshold);
    addText('fg_threshold', nobgFgThreshold);
    if (supports.strict && nobgStrict.checked) fd.strict = 'true';
    if (supports.trim && nobgTrim.checked) fd.trim = 'true';
    return fd;
  }

  function refreshLiveOptions() {
    const is = imgSchema();
    setSelectOptions(modelSel, toOptions(is.models || [], { empty: '', emptyLabel: 'Auto / live default' }), modelSel.value || '');
    const sizes = (is.sizes || []).map((s) => ({
      value: `${s.width}x${s.height}`,
      label: s.label || `${s.width}x${s.height}`,
    }));
    setSelectOptions(sizeSel, toOptions(sizes, { empty: null }), sizeSel.value);
    const ns = nobgSchema();
    const nsDevices = ns.devices || [];
    // Auto-first hardware acceleration: let the live backend pick the best
    // available device (XPU/CUDA when present). Never force CPU by default.
    const nsDefault = nsDevices.includes('auto') ? 'auto' : (ns.default_device || nsDevices[0] || '');
    setSelectOptions(nobgDevice, toOptions(nsDevices, { empty: null }), nobgDevice.value || nsDefault);
    const availableBackends = nobgBackends();
    const defaultBackend = availableBackends.some((b) => b.id === 'auto')
      ? 'auto'
      : (availableBackends.some((b) => b.id === ns.default_backend)
        ? ns.default_backend : (availableBackends[0]?.id || 'auto'));
    setSelectOptions(nobgBackend, toOptions(availableBackends, {
      empty: null,
      labelFn: (b) => `${b.label || b.id}${b.speed_hint ? ` · ${b.speed_hint}` : ''}`,
    }), nobgBackend.value || defaultBackend);
    renderGuide();
    renderNobgControls();
    const os = ocrSchema();
    const ocrLangs = [...(os.languages || []), ...(os.combos || [])];
    setSelectOptions(ocrLang, toOptions(ocrLangs, { empty: null }), ocrLang.value || (ocrLangs.includes('auto') ? 'auto' : os.default_lang || ''));
    const ocrTools = (app.backend('k-ais').tools?.ocr) || {};
    const available = Object.keys(ocrTools).filter((k) => ocrTools[k]?.available !== false);
    setSelectOptions(ocrBackend, toOptions(['auto', ...available], { empty: null }), ocrBackend.value || 'auto');
    app.refreshInspector();
  }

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
        guideHost,
        field('Prompt', promptIn),
        el('div', { class: 'st-form-grid' },
          field('Model / Checkpoint', modelSel),
          field('Size', sizeSel)
        ),
        galleryHost,
        advanced('Advanced Parameters', 'steps · CFG · seed · negative',
          el('div', { class: 'st-form-grid' },
            stepsIn.node,
            cfgIn.node
          ),
          field('Seed (optional)', seedIn),
          field('Negative prompt', negativeIn)
        )
      ));
      renderGallery();
    } else if (subtab === 'nobg') {
      container.append(el('div', { class: 'st-form-stack' },
        guideHost,
        field('Source image', nobgDrop.node),
        field('Backend', nobgBackend),
        nobgAdvancedHost,
        el('div', { class: 'st-notice', text: 'After removal, drag the divider to compare original vs transparent PNG.' })
      ));
    } else {
      container.append(el('div', { class: 'st-form-stack' },
        guideHost,
        field('Image', ocrDrop.node),
        el('div', { class: 'st-form-grid' },
          field('Language', ocrLang),
          field('Backend', ocrBackend)
        )
      ));
    }
    renderGuide();
    app.refreshInspector();
  }
  const tabs = subtabs([['generate', 'Generate'], ['nobg', 'Remove Background'], ['ocr', 'OCR']], subtab, (id) => { subtab = id; renderSub(); });
  refreshLiveOptions();
  app.onSchemaRefresh = refreshLiveOptions;
  renderSub();
  const node = el('div', { class: 'st-form-stack' }, tabs, container);

  const preview = () => {
    if (subtab === 'generate') {
      const firstSize = (imgSchema().sizes || [])[0];
      const size = sizeSel.value || (firstSize ? `${firstSize.width}x${firstSize.height}` : '');
      const [width, height] = size.split('x').map(Number);
      const body = { prompt: promptIn.value };
      if (width && height) { body.width = width; body.height = height; }
      body.steps = stepsIn.value();
      body.cfg = cfgIn.value();
      if (modelSel.value) body.model = modelSel.value;
      if (negativeIn.value.trim()) body.negative = negativeIn.value.trim();
      if (seedIn.value.trim()) body.seed = Number(seedIn.value);
      return { method: 'POST', path: '/k-ais/image/generate', body };
    }
    if (subtab === 'nobg') return { method: 'POST', path: '/k-ais/nobg', file: nobgDrop.file(), fileField: 'file', formData: nobgFormData() };
    return { method: 'POST', path: '/k-ais/ocr', file: ocrDrop.file(), fileField: 'file', formData: { backend: ocrBackend.value, lang: ocrLang.value } };
  };

  function renderResult(resHost, res, meta) {
    clear(resHost);
    const xBackend = subtab === 'nobg'
      ? ((res.headers || {})['x-backend'] || (res.meta?.headers || {})['x-backend'] || '')
      : '';
    const bar = el('div', { class: 'st-result-bar' },
      badge(`HTTP ${res.status}`, res.ok ? 'ok' : 'err'),
      badge(`${meta.latencyMs} ms`, 'accent'),
      xBackend ? badge(`BACKEND ${xBackend}`, 'violet') : null
    );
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
  return { node, preview, renderResult, requiresFile: () => subtab !== 'generate',
    ensureFile: () => subtab === 'generate' ? true : (subtab === 'nobg' ? nobgDrop.file() : ocrDrop.file()),
    fileError: 'Upload an image first.' };
}

function buildDocuments(app) {
  let subtab = 'extract';
  const container = el('div');
  const guideHost = el('div', { class: 'st-guide-host' });
  const pdfExtractDrop = dropzoneWidget('application/pdf,.pdf', 'PDF document · fast, OCR or rich mode', null, app, 'documents', 'pdf');
  const pdfAuditDrop = dropzoneWidget('application/pdf,.pdf', 'PDF document · metadata, fonts and scan detection', null, app, 'documents', 'pdf');
  const videoDrop = dropzoneWidget('video/*,.mp4,.mkv,.mov,.webm', 'Video file · async 202 job with live polling', null, app, 'documents', 'video');
  const modeChips = chipGroup([], '', () => app.refreshInspector(), (m) => typeof m === 'object' ? `${m.id || m} extraction` : `${m} extraction`);
  const modeHint = el('div', { class: 'st-hint' });
  const pagesIn = input({ placeholder: 'optional, e.g. 1-4' });
  const samplingSel = select([]);
  const ocrKeyframes = el('input', { type: 'checkbox', checked: true });
  const asrSel = select([]);
  const asrEngineSel = select([], { onchange: () => { renderAsrEngineHint(); renderGuide(); app.refreshInspector(); } });
  const asrEngineHint = el('div', { class: 'st-hint' });
  const asrEngineField = field('ASR engine', asrEngineSel);
  const progressHost = el('div');
  let activeJobId = null;
  let cancelJobFn = null;
  let pollCancelled = false;
  let pollTimer = null;
  let wakePoll = null;

  function stopPolling() {
    pollCancelled = true;
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    if (wakePoll) { const wake = wakePoll; wakePoll = null; wake(); }
  }
  app.onCapabilityChange = () => { stopPolling(); app.revokeKeyframeUrls?.(); };

  const pdfSchema = () => app.schemaFor('k-ais', 'pdf');
  const videoSchema = () => app.schemaFor('k-ais', 'video');

  function keyframePathFor(jobId, kf) {
    const url = kf && kf.url ? String(kf.url) : '';
    if (url.startsWith('/k-ais/')) return url;
    const base = `/k-ais/jobs/${encodeURIComponent(jobId)}/keyframes/`;
    if (!url) return base + encodeURIComponent((kf && kf.filename) || '');
    if (!url.includes('/')) return base + encodeURIComponent(url);
    return `/k-ais${url.startsWith('/') ? url : '/' + url}`;
  }

  function createKeyframeUrl(blob) {
    if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function' || !blob) return null;
    try {
      const url = URL.createObjectURL(blob);
      (app.keyframeObjectUrls ||= []).push(url);
      return url;
    } catch (_) { return null; }
  }

  function openKeyframeLightbox(view, index) {
    if (app.keyframeLightboxClose) {
      try { app.keyframeLightboxClose(); } catch (_) { /* ignore */ }
    }
    let i = Math.max(0, Math.min(view.frames.length - 1, index));
    let zoom = 1;
    const overlay = el('div', { class: 'st-kf-lightbox', role: 'dialog', 'aria-modal': 'true' });
    const counter = el('span', { class: 'st-kf-lb-counter st-mono' });
    const img = el('img', { class: 'st-kf-lb-img', alt: '' });
    const placeholder = el('div', { class: 'st-kf-lb-placeholder', text: '◫ Keyframe image unavailable' });
    const stage = el('div', { class: 'st-kf-lb-stage' }, img, placeholder);
    const caption = el('div', { class: 'st-kf-lb-caption' });
    const ocrText = el('div', { class: 'st-kf-lb-ocr' });
    const zoomBtn = button('1x', () => {
      zoom = zoom === 1 ? 2 : 1;
      img.className = `st-kf-lb-img${zoom === 2 ? ' zoom-2' : ''}`;
      stage.className = `st-kf-lb-stage${zoom === 2 ? ' zoomed' : ''}`;
      zoomBtn.textContent = `${zoom}x`;
    }, 'sm');
    const downloadBtn = button('↓ Download PNG', () => {
      const frame = view.frames[i];
      if (frame && frame.blob) downloadBlob(frame.blob, frame.kf.filename || `keyframe_${String(frame.index).padStart(4, '0')}.png`);
      else toast('Keyframe image unavailable', 'err');
    }, 'sm primary');
    const closeBtn = button('✕ Close', () => close(), 'sm');

    const onKey = (ev) => {
      const k = ev && ev.key;
      if (k === 'Escape') close();
      else if (k === 'ArrowLeft') show(i - 1);
      else if (k === 'ArrowRight') show(i + 1);
    };
    function close() {
      if (app.keyframeLightboxClose === close) app.keyframeLightboxClose = null;
      if (document.removeEventListener) document.removeEventListener('keydown', onKey);
      overlay.remove();
    }
    function show(next) {
      i = Math.max(0, Math.min(view.frames.length - 1, next));
      const frame = view.frames[i];
      if (!frame) return;
      view.index = i;
      zoom = 1;
      counter.textContent = `${i + 1} / ${view.frames.length}`;
      caption.textContent = `#${frame.index} · ${frame.kf.filename || `keyframe_${String(frame.index).padStart(4, '0')}.png`}`;
      ocrText.textContent = String(frame.kf.ocr_text || '').trim() || 'No text detected in this frame';
      img.className = 'st-kf-lb-img';
      stage.className = 'st-kf-lb-stage';
      zoomBtn.textContent = '1x';
      img.style.display = frame.url ? '' : 'none';
      placeholder.style.display = frame.url ? 'none' : '';
      img.alt = `Keyframe #${frame.index}`;
      if (frame.url) { img.setAttribute('src', frame.url); img.src = frame.url; }
      else img.removeAttribute?.('src');
    }

    overlay.append(
      el('div', { class: 'st-kf-lb-bar' },
        el('div', { class: 'st-kf-lb-nav' }, counter, button('← Prev', () => show(i - 1), 'sm'), button('Next →', () => show(i + 1), 'sm'), zoomBtn),
        el('div', { class: 'st-btn-row' }, downloadBtn, closeBtn)
      ),
      stage,
      el('div', { class: 'st-kf-lb-foot' }, caption, ocrText)
    );
    overlay.addEventListener('click', (ev) => { if (ev && ev.target === overlay) close(); });
    app.keyframeLightboxClose = close;
    if (document.addEventListener) document.addEventListener('keydown', onKey);
    if (document.body) document.body.append(overlay);
    show(i);
  }

  async function renderKeyframeDigest(resHost, jobId, job, result, md, zipBlob, meta) {
    const kfs = (Array.isArray(result.keyframes) ? result.keyframes : []).filter((k) => k && typeof k === 'object');
    const asrEngine = result.asr_engine || job.asr_engine || asrEngineSel.value || 'auto';
    const loading = el('div', { class: 'st-card st-kf-loading' },
      el('div', { class: 'st-inline' }, badge('LOADING', 'accent'), el('span', { class: 'st-hint', text: `Rendering ${kfs.length} keyframes…` }))
    );
    resHost.append(
      el('div', { class: 'st-result-bar st-kf-bar' },
        badge('COMPLETED', 'ok'),
        badge(`${kfs.length} KEYFRAMES`, 'violet'),
        badge(`ASR ${asrEngine}`, 'accent'),
        badge(`${meta.latencyMs} ms submit`, 'accent'),
        button('↓ Download keyframes ZIP', () => downloadBlob(zipBlob, `${jobId}-keyframes.zip`), 'sm primary')
      ),
      loading
    );

    const fetched = await Promise.allSettled(kfs.map(async (kf) => {
      const r = await app.rawFetch({ method: 'GET', path: keyframePathFor(jobId, kf), expectBinary: true });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const ct = r.contentType || (r.headers && r.headers['content-type']) || '';
      const type = /^image\//i.test(ct) ? ct : 'image/png';
      const blob = r.blob && /^image\//i.test(r.blob.type || '') ? r.blob : new Blob([r.blob || r.buffer], { type });
      return { blob, url: createKeyframeUrl(blob) };
    }));
    if (pollCancelled) return;
    if (loading.parentNode) loading.parentNode.removeChild(loading);
    else loading.remove?.();

    const frames = [];
    const blobs = [];
    const urls = [];
    kfs.forEach((kf, i) => {
      const got = fetched[i].status === 'fulfilled' ? fetched[i].value : {};
      if (got.url) urls.push(got.url);
      blobs.push(got.blob || null);
      frames.push({ kf, blob: got.blob || null, url: got.url || null, index: i + 1 });
    });
    const view = { frames, blobs, urls, index: 0 };
    const strip = el('div', { class: 'st-kf-strip' });
    const cardsHost = el('div', { class: 'st-kf-cards' });
    const thumbs = [];
    const cards = [];
    const setActive = (idx) => {
      view.index = idx;
      thumbs.forEach((t, i) => { t.className = `st-kf-thumb${i === idx ? ' active' : ''}`; });
      cards.forEach((c, i) => { c.className = `st-kf-card${i === idx ? ' active' : ''}`; });
      cards[idx]?.scrollIntoView?.({ behavior: 'smooth', block: 'center' });
    };

    frames.forEach((frame, idx) => {
      const n = frame.index;
      const filename = frame.kf.filename || `keyframe_${String(n).padStart(4, '0')}.png`;
      const thumbImg = el('img', { class: 'st-kf-thumb-img', alt: `Frame #${n}` });
      if (frame.url) { thumbImg.setAttribute('src', frame.url); thumbImg.src = frame.url; }
      const thumb = el('button', { type: 'button', class: `st-kf-thumb${idx === 0 ? ' active' : ''}`, onclick: () => setActive(idx) },
        frame.url ? thumbImg : el('span', { class: 'st-kf-placeholder', text: '◫' }),
        el('span', { class: 'st-kf-thumb-label st-mono', text: `#${n}` })
      );
      thumbs.push(thumb);
      strip.append(thumb);

      const img = el('img', { class: 'st-kf-img', alt: `Keyframe #${n}`, loading: 'lazy' });
      if (frame.url) { img.setAttribute('src', frame.url); img.src = frame.url; }
      const mediaBtn = el('button', { type: 'button', class: 'st-kf-media', 'aria-label': `Open keyframe #${n} fullscreen`, onclick: () => openKeyframeLightbox(view, idx) },
        frame.url ? img : el('span', { class: 'st-kf-placeholder', text: '◫ Keyframe image unavailable' }),
        frame.url ? el('span', { class: 'st-kf-expand', text: '⤢' }) : null
      );
      const size = frame.kf.size_bytes != null ? formatBytes(frame.kf.size_bytes) : (frame.blob ? formatBytes(frame.blob.size) : '');
      const metaText = `#${n} · ${filename}${size ? ` · ${size}` : ''}`;
      const ocr = String(frame.kf.ocr_text || '').trim();
      const card = el('article', { class: `st-kf-card${idx === 0 ? ' active' : ''}` },
        el('div', { class: 'st-kf-card-media' },
          mediaBtn,
          el('div', { class: 'st-kf-meta' },
            el('span', { class: 'st-kf-meta-text', text: metaText }),
            button('↓ PNG', () => {
              if (frame.blob) downloadBlob(frame.blob, filename);
              else toast('Keyframe image unavailable', 'err');
            }, 'sm')
          )
        ),
        el('div', { class: 'st-kf-card-ocr' },
          el('div', { class: 'st-kf-ocr-title', text: `OCR · FRAME #${n}` }),
          ocr ? el('div', { class: 'st-kf-ocr-text', text: ocr }) : el('div', { class: 'st-hint', text: 'No text detected in this frame' })
        )
      );
      cards.push(card);
      cardsHost.append(card);
    });

    resHost.append(
      strip, cardsHost,
      el('div', { class: 'st-card st-kf-transcript' },
        el('div', { class: 'st-card-head' },
          el('span', { class: 'st-card-title', text: 'ASR transcript' }),
          copyButton(() => result.transcript || md, 'Copy transcript')
        ),
        result.transcript ? el('div', { class: 'st-kf-transcript-text', text: result.transcript }) : el('div', { class: 'st-hint', text: 'No transcript returned.' })
      ),
      md ? el('details', { class: 'st-kf-raw-md' },
          el('summary', {},
            el('span', { class: 'st-kf-raw-md-label', text: 'Raw Digest Markdown' }),
            copyButton(() => md, 'Copy Markdown', 'sm ghost st-kf-raw-md-copy')
          ),
          el('div', { class: 'st-kf-raw-md-body' }, markdown(md))
        ) : null
    );
  }

  function renderGuide() {
    clear(guideHost);
    if (subtab === 'extract') {
      const pdf = pdfSchema();
      const mode = modeChips.value();
      guideHost.append(guidanceAccordion(
        overlayGuidance(pdf.guidance, pdf.mode_metadata?.[mode]),
        { title: `PDF Extract · ${mode || 'mode'}` }
      ));
    } else if (subtab === 'audit') {
      guideHost.append(guidanceAccordion(pdfSchema().guidance, { title: 'PDF Audit' }));
    } else {
      const vs = videoSchema();
      const engineMeta = asrEngineMeta();
      guideHost.append(guidanceAccordion(
        overlayGuidance(overlayGuidance(vs.guidance, vs.sampling_mode_metadata?.[samplingSel.value]), engineMeta),
        { title: `Video Digest · ${samplingSel.value || 'sampling'} · ASR ${asrEngineSel.value || 'auto'}` }
      ));
    }
  }
  function asrEngineMeta() {
    const vs = videoSchema();
    const sources = [vs.asr_engine_metadata, vs.asr_engine, vs.asr_engine?.metadata, vs.asr_engine?.guidance];
    for (const src of sources) {
      if (!src || typeof src !== 'object' || Array.isArray(src)) continue;
      const byEngine = src[asrEngineSel.value] || (src.engines && src.engines[asrEngineSel.value]);
      if (byEngine && typeof byEngine === 'object') return byEngine;
      if (typeof byEngine === 'string') return { summary: byEngine };
      if (src.summary || src.description || src.when_to_use || src.limitations || src.tips) return src;
    }
    return null;
  }
  function renderAsrEngineHint() {
    const meta = asrEngineMeta() || {};
    const text = [meta.description || meta.summary || meta.notes, meta.limitations ? `Limitations: ${meta.limitations}` : '', meta.speed_hint]
      .filter(Boolean).join(' · ');
    asrEngineHint.textContent = text || 'ASR engine from live k-ais capabilities · auto chooses the best available engine.';
  }
  samplingSel.addEventListener('change', () => { renderGuide(); app.refreshInspector(); });

  function refreshLiveOptions() {
    const modes = pdfSchema().extract_modes || [];
    const rebuilt = chipGroup(modes, modeChips.value() || modes[0] || '', () => { renderGuide(); app.refreshInspector(); },
      (m) => typeof m === 'object' ? `${m.id || m} extraction` : `${m} extraction`);
    modeChips.node.replaceWith(rebuilt.node);
    Object.assign(modeChips, { node: rebuilt.node, value: rebuilt.value, select: rebuilt.select });
    if (!modes.includes(modeChips.value())) modeChips.select(modes[0] || '');
    modeHint.textContent = pdfSchema().pages_pattern ? `Pages pattern: ${pdfSchema().pages_pattern}` : '';
    const vs = videoSchema();
    const asrModels = vs.asr_models || [];
    setSelectOptions(asrSel, toOptions(asrModels, { empty: null }),
      asrSel.value || (asrModels.includes('auto') ? 'auto' : vs.default_asr_model || ''));
    const engines = Array.isArray(vs.asr_engines) && vs.asr_engines.length
      ? vs.asr_engines
      : (Array.isArray(vs.asr_engine?.options) && vs.asr_engine.options.length
        ? vs.asr_engine.options : ['auto', 'hex', 'docling_whisper']);
    const engineDefault = String(vs.asr_engine?.default || 'auto');
    const meta = vs.asr_engine_metadata && typeof vs.asr_engine_metadata === 'object'
      ? vs.asr_engine_metadata
      : (vs.asr_engine?.metadata || vs.asr_engine?.engines || vs.asr_engine || {});
    setSelectOptions(asrEngineSel, toOptions(engines, {
      empty: null,
      labelFn: (_item, e) => {
        const m = meta[e];
        const label = (m && typeof m === 'object' && (m.label || m.name)) || e;
        const desc = m && typeof m === 'object' ? (m.description || m.summary || '') : (typeof m === 'string' ? m : '');
        return desc ? `${label} · ${String(desc).slice(0, 72)}` : label;
      },
    }), asrEngineSel.value || (engines.includes(engineDefault) ? engineDefault : (engines.includes('auto') ? 'auto' : engines[0])));
    setSelectOptions(samplingSel, toOptions(vs.sampling_modes || [], { empty: null }), samplingSel.value);
    ocrKeyframes.checked = vs.ocr_keyframes !== false;
    renderAsrEngineHint();
    renderGuide();
    app.refreshInspector();
  }

  function renderSub() {
    clear(container);
    if (subtab === 'extract') {
      container.append(el('div', { class: 'st-form-stack' },
        guideHost,
        field('PDF file', pdfExtractDrop.node),
        el('div', { class: 'st-field' },
          el('label', { text: 'Extract mode' }),
          modeChips.node
        ),
        advanced('Advanced Parameters', 'pages',
          field('Pages (optional)', pagesIn, modeHint.textContent || undefined)
        )
      ));
    } else if (subtab === 'audit') {
      container.append(el('div', { class: 'st-form-stack' },
        guideHost,
        field('PDF file', pdfAuditDrop.node)
      ));
    } else {
      container.append(el('div', { class: 'st-form-stack' },
        guideHost,
        field('Video file', videoDrop.node),
        el('div', { class: 'st-form-grid' },
          field('Sampling mode', samplingSel),
          field('Whisper ASR model', asrSel)
        ),
        (asrEngineField.append(asrEngineHint), asrEngineField),
        advanced('Advanced Parameters', 'keyframe OCR',
          el('label', { class: 'st-check' }, ocrKeyframes, 'OCR keyframes')
        ),
        progressHost
      ));
    }
    renderGuide();
    app.refreshInspector();
  }
  const tabs = subtabs([['extract', 'PDF Extract'], ['audit', 'PDF Audit'], ['video', 'Video Digest']], subtab, (id) => { subtab = id; renderSub(); });
  refreshLiveOptions();
  app.onSchemaRefresh = () => { refreshLiveOptions(); renderSub(); };
  renderSub();
  const node = el('div', { class: 'st-form-stack' }, tabs, container);

  const preview = () => {
    if (subtab === 'extract') {
      const fd = { mode: modeChips.value() || (pdfSchema().extract_modes || [])[0] || '' };
      if (pagesIn.value.trim()) fd.pages = pagesIn.value.trim();
      return { method: 'POST', path: '/k-ais/pdf/extract', file: pdfExtractDrop.file(), fileField: 'file', formData: fd };
    }
    if (subtab === 'audit') return { method: 'POST', path: '/k-ais/pdf/audit', file: pdfAuditDrop.file(), fileField: 'file' };
    return { method: 'POST', path: '/k-ais/video/digest', file: videoDrop.file(), fileField: 'file', formData: {
      sampling_mode: samplingSel.value, ocr_keyframes: String(ocrKeyframes.checked),
      asr_model: asrSel.value, asr_engine: asrEngineSel.value || 'auto',
    } };
  };

  async function pollJob(jobId, resHost, meta) {
    const started = Date.now();
    pollCancelled = false;
    activeJobId = jobId;
    clear(progressHost);
    const statusEl = el('div', { class: 'st-inline', style: { 'margin-bottom': '8px' } }, badge('QUEUED', 'accent'), el('span', { class: 'st-mono st-muted', text: jobId }));
    const bar = el('div', { class: 'st-progress' }, el('div', { style: { width: '5%' } }));
    const cancelBtn = button('⏹ Cancel Job', () => { cancelJob(); }, 'sm danger st-stop-job');
    progressHost.append(el('div', { class: 'st-card' },
      el('div', { class: 'st-card-head' },
        el('div', { class: 'st-card-title', text: 'Async job progress' }),
        cancelBtn
      ),
      statusEl, bar));

    // Works in BOTH Admin Execute (CSRF envelope) and Bearer Token modes via rawFetch.
    async function cancelJob() {
      if (pollCancelled || !activeJobId) return;
      stopPolling();
      cancelBtn.disabled = true;
      statusEl.replaceChildren(badge('CANCELLING…', 'warn'), el('span', { class: 'st-mono st-muted', text: jobId }));
      try {
        await app.rawFetch({ method: 'POST', path: `/k-ais/jobs/${encodeURIComponent(jobId)}/cancel` });
      } catch (_) { /* job may already be gone; always stop cleanly */ }
      activeJobId = null;
      cancelJobFn = null;
      app.clearActiveJob();
      bar.firstChild.style.width = '0%';
      statusEl.replaceChildren(badge('CANCELLED', 'warn'), el('span', { class: 'st-hint', text: `Job ${jobId} cancelled.` }));
      if (app.renderCancelled) app.renderCancelled();
    }
    cancelJobFn = cancelJob;
    app.registerActiveJob(jobId, cancelJob);

    const wait = (ms) => new Promise((resolve) => {
      wakePoll = resolve;
      pollTimer = setTimeout(() => { pollTimer = null; wakePoll = null; resolve(); }, ms);
    });
    const finish = () => {
      activeJobId = null;
      cancelJobFn = null;
      if (app.clearActiveJob) app.clearActiveJob();
      cancelBtn.disabled = true;
      cancelBtn.textContent = 'CLOSED';
    };

    let consecutiveErrors = 0;
    while (Date.now() - started < 600000 && !pollCancelled) {
      await wait(1500);
      if (pollCancelled) return;
      let job;
      try {
        const r = await app.rawFetch({ method: 'GET', path: `/k-ais/jobs/${encodeURIComponent(jobId)}` });
        if (!r.ok) {
          const detail = (r.json && (r.json.detail || r.json.error)) || r.text || `HTTP ${r.status}`;
          throw new Error(`HTTP ${r.status}: ${String(detail).slice(0, 160)}`);
        }
        job = r.json || {};
        consecutiveErrors = 0;
      } catch (err) {
        if (pollCancelled) return;
        consecutiveErrors += 1;
        statusEl.replaceChildren(badge('POLL ERROR', 'err'), el('span', { class: 'st-muted', text: `${err.message} (${consecutiveErrors}/3)` }));
        if (consecutiveErrors >= 3) {
          finish();
          return;
        }
        continue;
      }
      if (pollCancelled) return;
      const status = String(job.status || 'running');
      if (status === 'cancelled') {
        finish();
        bar.firstChild.style.width = '0%';
        statusEl.replaceChildren(badge('CANCELLED', 'warn'), el('span', { class: 'st-hint', text: `Job ${jobId} cancelled.` }));
        return;
      }
      const pct = status === 'completed' ? 100 : status === 'failed' ? 100 : 25 + Math.min(65, Math.round(Number(job.elapsed_s || 0) * 2));
      bar.firstChild.style.width = `${pct}%`;
      statusEl.replaceChildren(
        badge(status.toUpperCase(), status === 'completed' ? 'ok' : status === 'failed' ? 'err' : 'accent'),
        el('span', { class: 'st-mono st-muted', text: `${job.progress || status} · ${Number(job.elapsed_s || 0).toFixed(1)}s` })
      );
      if (status === 'completed' || status === 'failed') {
        finish();
        const result = job.result || {};
        if (result.error || status === 'failed') {
          clear(resHost);
          resHost.append(el('pre', { class: 'st-pre st-pre-wrap st-err', text: result.error || 'Job failed' }));
          return;
        }
        const md = result.markdown || result.transcript || '';
        const rawZip = result.archive_url || `/jobs/${jobId}/archive`;
        const zipPath = rawZip.startsWith('/k-ais/') ? rawZip : `/k-ais${rawZip.startsWith('/') ? rawZip : '/' + rawZip}`;
        const zipRes = await app.rawFetch({ method: 'GET', path: zipPath, expectBinary: true });
        if (pollCancelled) return;
        const zipBlob = zipRes.blob || new Blob([zipRes.buffer]);
        app.revokeKeyframeUrls?.();
        clear(resHost);
        if (Array.isArray(result.keyframes) && result.keyframes.length) {
          await renderKeyframeDigest(resHost, jobId, job, result, md, zipBlob, meta);
          return;
        }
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
    if (pollCancelled) return;
    finish();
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
      data.archive_url ? button('↓ Download archive', () => {
        const aPath = data.archive_url.startsWith('/k-ais/') ? data.archive_url : `/k-ais${data.archive_url.startsWith('/') ? data.archive_url : '/' + data.archive_url}`;
        return app.rawFetch({ method: 'GET', path: aPath, expectBinary: true }).then((r) => downloadBlob(r.blob || new Blob([r.buffer]), 'document-archive.zip'));
      }, 'sm') : null,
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
  return { node, preview, renderResult, requiresFile: () => true,
    ensureFile: () => subtab === 'extract' ? pdfExtractDrop.file() : subtab === 'audit' ? pdfAuditDrop.file() : videoDrop.file(),
    fileError: 'Upload a file first.' };
}

function buildDetectors(app) {
  const textIn = textarea({ rows: '5', placeholder: 'Paste text to analyze…' });
  textIn.value = 'The cat sat on the mat. It was a quiet afternoon and the light moved slowly across the floor.';
  const hint = el('div', { class: 'st-hint' });
  const guideHost = el('div', { class: 'st-guide-host' });
  const chips = chipGroup([], '', () => { renderHint(); app.refreshInspector(); });

  function liveBackends() {
    return app.schemaFor('k-ais', 'detect').backends || [];
  }
  function renderHint() {
    const hit = liveBackends().find((b) => (b.id ?? b) === chips.value());
    hint.textContent = hit && typeof hit === 'object'
      ? [hit.description, hit.latency_ms != null ? `~${hit.latency_ms} ms` : ''].filter(Boolean).join(' · ')
      : '';
    clear(guideHost);
    guideHost.append(guidanceAccordion(
      overlayGuidance(app.schemaFor('k-ais', 'detect').guidance, hit && typeof hit === 'object' ? hit : null),
      { title: `Detector · ${chips.value() || 'live'}` }
    ));
  }
  function refreshAll() {
    const items = liveBackends();
    const current = chips.value();
    const ids = items.map((b) => (b.id ?? b));
    const preferred = current || (ids.includes('auto') ? 'auto'
      : (app.schemaFor('k-ais', 'detect').default_backend || items[0]?.id || ''));
    const rebuilt = chipGroup(items, preferred, () => { renderHint(); app.refreshInspector(); },
      (b) => typeof b === 'object' ? [b.description, b.latency_ms != null ? `~${b.latency_ms} ms` : ''].filter(Boolean).join(' · ') : '');
    chips.node.replaceWith(rebuilt.node);
    Object.assign(chips, { node: rebuilt.node, value: rebuilt.value, select: rebuilt.select });
    renderHint();
    app.refreshInspector();
  }
  refreshAll();
  app.onSchemaRefresh = refreshAll;

  const node = el('div', { class: 'st-form-stack' },
    field('Text to analyze', textIn),
    el('div', { class: 'st-field' }, el('label', { text: 'Detector backend' }), chips.node),
    hint,
    guideHost,
    advanced('Advanced Parameters', 'detector diagnostics',
      el('div', { class: 'st-hint', text: 'Scores are produced by the selected live detector; analyzer breakdowns appear in the response.' })
    )
  );
  const preview = () => ({ method: 'POST', path: '/k-ais/detect',
    body: { text: textIn.value, backend: chips.value() || app.schemaFor('k-ais', 'detect').default_backend || '' } });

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
  return { node, preview, renderResult, requiresFile: () => false, ensureFile: () => true, applyRaw: (p) => {
    if (p.text !== undefined) textIn.value = p.text;
    if (p.backend) { chips.select(p.backend); renderHint(); }
  } };
}

function buildResearch(app) {
  let subtab = 'search';
  const container = el('div');
  const guideHost = el('div', { class: 'st-guide-host' });
  const qIn = input({ placeholder: 'Search query…' });
  qIn.value = 'open source local inference server';
  const catSel = select([]);
  const langSel = select([]);
  const timeSel = select([]);
  const limitIn = sliderControl(app, 'research', 'search_limit', {
    label: 'Limit', fallback: { min: 1, max: 50, step: 1, default: 10 },
  });
  const pagesIn = sliderControl(app, 'research', 'search_pages', {
    label: 'Pages', fallback: { min: 1, max: 5, step: 1, default: 1 },
  });
  app.liveUpdaters.push(() => { limitIn.refresh(); pagesIn.refresh(); });
  const enginesIn = input({ placeholder: 'optional engine list' });
  const engineHint = el('div', { class: 'st-hint' });
  const urlIn = input({ placeholder: 'https://example.org/article' });
  const selectorIn = input({ placeholder: 'optional CSS selector, e.g. article h2' });
  const mapAction = select([]);
  const mapHost = el('div', { class: 'st-form-stack' });
  const mapHint = el('div', { class: 'st-hint' });
  const mapFields = {};
  const archiveUrl = input({ placeholder: 'https://example.org/report' });

  const searchOpts = () => app.optionsFor('web', 'search');
  const mapOpts = () => app.optionsFor('web', 'map');

  function renderGuide() {
    clear(guideHost);
    if (subtab === 'map') {
      const m = mapOpts().guidance || {};
      guideHost.append(guidanceAccordion(
        overlayGuidance(m, m.actions?.[mapAction.value]),
        { title: `Map · ${mapAction.value || 'action'}` }
      ));
    } else {
      guideHost.append(guidanceAccordion(
        app.optionsFor('web', subtab).guidance,
        { title: subtab.charAt(0).toUpperCase() + subtab.slice(1) }
      ));
    }
  }

  function refreshSearch() {
    const o = searchOpts();
    setSelectOptions(catSel, toOptions(o.categories || [], { empty: '', emptyLabel: 'All categories' }), catSel.value);
    setSelectOptions(langSel, toOptions(o.languages || [], { empty: '', emptyLabel: 'All languages (auto)' }), langSel.value);
    const timeRanges = (o.time_ranges || []).filter((t) => t !== '');
    setSelectOptions(timeSel, [['', 'Any time (auto)'], ...timeRanges.map((t) => [t, t])], timeSel.value || '');
    const top = o.top_engines || [];
    engineHint.textContent = `${o.active_engines_count ?? '?'} active / ${o.total_engines_count ?? '?'} total engines · sample: ${top.slice(0, 6).join(', ')}`;
    renderGuide();
  }

  function renderMapFields() {
    clear(mapHost);
    for (const key of Object.keys(mapFields)) delete mapFields[key];
    const action = mapOpts().actions?.[mapAction.value] || {};
    const fields = Array.isArray(action.fields) ? action.fields : [];
    for (const name of fields) {
      if (name === 'query') {
        const control = mapAction.value === 'query'
          ? textarea({ rows: '3', placeholder: 'Overpass QL…' })
          : input({ placeholder: 'Place or text query…' });
        mapFields.query = control;
        mapHost.append(field(mapAction.value === 'query' ? 'Overpass QL' : 'Query', control));
      } else if (name === 'limit') {
        const control = input({ type: 'number', value: '10', min: '1', max: '50' });
        mapFields.limit = control;
        mapHost.append(field('Limit', control));
      } else if (name === 'vertices') {
        const origin = input({ placeholder: 'origin: place or [lon, lat]' });
        const destination = input({ placeholder: 'destination: place or [lon, lat]' });
        mapFields.vertices = [origin, destination];
        mapHost.append(el('div', { class: 'st-form-grid' }, field('Origin', origin), field('Destination', destination)));
      } else if (name === 'profile') {
        const control = input({ placeholder: 'route profile (optional)' });
        mapFields.profile = control;
        mapHost.append(field('Profile', control));
      } else if (name === 'params') {
        const control = textarea({ rows: '2', placeholder: 'Extra params JSON (optional)' });
        mapFields.params = control;
        mapHost.append(field('Extra params (JSON)', control));
      }
    }
    mapHint.textContent = action.notes || mapOpts().attribution || '';
    renderGuide();
    app.refreshInspector();
  }

  function refreshMap() {
    const actions = Object.keys(mapOpts().actions || {});
    setSelectOptions(mapAction, toOptions(actions, { empty: null }), mapAction.value);
    renderMapFields();
  }

  function renderSub() {
    clear(container);
    if (subtab === 'search') {
      container.append(el('div', { class: 'st-form-stack' },
        guideHost,
        field('Query', qIn),
        el('div', { class: 'st-form-grid' }, field('Category', catSel), field('Language', langSel)),
        field('Time range', timeSel),
        advanced('Advanced Parameters', 'pages · limit · engines',
          el('div', { class: 'st-form-grid' }, limitIn.node, pagesIn.node),
          field('Engines (optional)', enginesIn, engineHint.textContent || undefined)
        )
      ));
    } else if (subtab === 'fetch') {
      container.append(el('div', { class: 'st-form-stack' },
        guideHost,
        field('Public URL', urlIn),
        field('CSS selector (optional)', selectorIn),
        el('div', { class: 'st-notice warn', text: 'SSRF guard: private, loopback, link-local and credential-bearing URLs are refused by the upstream service.' })
      ));
    } else if (subtab === 'map') {
      container.append(el('div', { class: 'st-form-stack' },
        guideHost,
        field('Action', mapAction),
        mapHint,
        mapHost,
        advanced('Advanced Parameters', 'live action schema',
          el('div', { class: 'st-hint', text: mapOpts().attribution || '' })
        )
      ));
    } else {
      container.append(el('div', { class: 'st-form-stack' },
        guideHost,
        field('URL to check in Wayback Machine', archiveUrl)
      ));
    }
    renderGuide();
    app.refreshInspector();
  }
  mapAction.addEventListener('change', renderMapFields);
  const tabs = subtabs([['search', 'Search'], ['fetch', 'Fetch'], ['map', 'Map'], ['archive', 'Archive']], subtab, (id) => { subtab = id; renderSub(); });
  refreshSearch();
  refreshMap();
  app.onSchemaRefresh = () => { refreshSearch(); refreshMap(); renderSub(); };
  renderSub();
  const node = el('div', { class: 'st-form-stack' }, tabs, container);

  const preview = () => {
    if (subtab === 'search') {
      const body = { query: qIn.value, limit: limitIn.value(), pages: pagesIn.value() };
      if (catSel.value) body.categories = catSel.value;
      if (langSel.value) body.lang = langSel.value;
      if (timeSel.value) body.time_range = timeSel.value;
      if (enginesIn.value.trim()) body.engines = enginesIn.value.trim();
      return { method: 'POST', path: '/web/search', body };
    }
    if (subtab === 'fetch') return { method: 'POST', path: '/web/fetch', body: { url: urlIn.value.trim(), ...(selectorIn.value.trim() ? { selector: selectorIn.value.trim() } : {}) } };
    if (subtab === 'map') {
      const params = {};
      if (mapFields.query && mapFields.query.value.trim()) params.query = mapFields.query.value.trim();
      if (mapFields.limit && mapFields.limit.value.trim()) params.limit = Number(mapFields.limit.value);
      if (Array.isArray(mapFields.vertices)) {
        const vertices = mapFields.vertices.map((v) => v.value.trim()).filter(Boolean);
        if (vertices.length) params.vertices = vertices;
      }
      if (mapFields.profile && mapFields.profile.value.trim()) params.profile = mapFields.profile.value.trim();
      if (mapFields.params && mapFields.params.value.trim()) {
        try { Object.assign(params, JSON.parse(mapFields.params.value)); } catch (_) { /* let upstream validate */ }
      }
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
  return { node, preview, renderResult, requiresFile: () => false, ensureFile: () => true, applyRaw: (p) => {
    if (p.query !== undefined) qIn.value = p.query;
    if (p.url !== undefined) { urlIn.value = p.url; archiveUrl.value = p.url; }
    if (p.categories) catSel.value = p.categories;
    if (p.lang) langSel.value = p.lang;
    if (p.time_range !== undefined) timeSel.value = p.time_range;
    if (p.limit !== undefined) limitIn.set(p.limit);
    if (p.pages !== undefined) pagesIn.set(p.pages);
    if (p.action && mapOpts().actions?.[p.action]) { mapAction.value = p.action; renderMapFields(); }
    if (p.params && typeof p.params === 'object') {
      if (mapFields.query && p.params.query !== undefined) mapFields.query.value = String(p.params.query);
      if (mapFields.limit && p.params.limit !== undefined) mapFields.limit.value = String(p.params.limit);
      if (Array.isArray(mapFields.vertices) && Array.isArray(p.params.vertices)) {
        mapFields.vertices.forEach((v, i) => { v.value = String(p.params.vertices[i] ?? ''); });
      }
      if (mapFields.profile && p.params.profile !== undefined) mapFields.profile.value = String(p.params.profile);
    }
  } };
}

function buildQmd(app) {
  let subtab = 'query';
  const selectedCols = new Set();
  const qmdBackend = () => app.backend('qmd') || {};

  // Search / Query controls (covers query hybrid, search lex/BM25, vsearch vec, hyde)
  const searchMode = select([
    ['hybrid', 'Hybrid (query · BM25 + Vector + Rerank)'],
    ['lex', 'Lexical BM25 (search · exact keywords)'],
    ['vec', 'Vector Semantic (vsearch · embeddings)'],
    ['hyde', 'HyDE Expansion (hypothetical answer)'],
  ]);
  const queryInput = input({ placeholder: 'Search your knowledge base…', value: 'tailscale serve ports' });
  const limitInput = sliderControl(app, 'qmd', 'limit', {
    label: 'Limit', fallback: { min: 1, max: 50, step: 1, default: 5 },
  });
  const minScoreInput = sliderControl(app, 'qmd', 'min_score', {
    label: 'Min score (0–1)', fallback: { min: 0, max: 1, step: 0.05, default: 0 },
  });
  app.liveUpdaters.push(() => { limitInput.refresh(); minScoreInput.refresh(); });
  const intentInput = input({ placeholder: 'Optional disambiguation intent…' });
  const rerankCheck = el('input', { type: 'checkbox', checked: true });

  // Get / Multi-get / Metadata controls
  const fileInput = input({ placeholder: 'qmd://collection/path/to/file.md' });
  const fromLineInput = input({ type: 'number', placeholder: '1', min: '1' });
  const maxLinesInput = input({ type: 'number', value: '120', min: '1', max: '2000' });
  const lineNumsCheck = el('input', { type: 'checkbox', checked: true });
  const patternInput = input({ placeholder: '**/*.md', value: '*.md' });
  const metaMatchInput = input({ placeholder: 'Optional metadata key pattern…' });
  const handshake = el('input', { type: 'checkbox', checked: true });

  const colChipHost = el('div', { class: 'st-inline', style: { 'flex-wrap': 'wrap', gap: '6px' } });
  const guideHost = el('div', { class: 'st-guide-host' });
  const bodyHost = el('div', { class: 'st-form-stack' });

  function renderCollectionChips() {
    clear(colChipHost);
    const cols = Array.isArray(qmdBackend().collections) ? qmdBackend().collections : [];
    const total = Number(qmdBackend().totalDocuments || 0);
    const allBtn = button(`All collections${total ? ` (${total})` : ''}`, {
      class: `st-btn sm ${selectedCols.size === 0 ? 'primary' : ''}`,
      onClick: () => { selectedCols.clear(); renderCollectionChips(); app.refreshInspector(); },
    });
    colChipHost.append(allBtn);
    for (const c of cols) {
      const name = typeof c === 'string' ? c : c.name;
      const docs = typeof c === 'object' && c.documents ? ` (${c.documents})` : '';
      const active = selectedCols.has(name);
      colChipHost.append(button(`${name}${docs}`, {
        class: `st-btn sm ${active ? 'primary' : ''}`,
        onClick: () => {
          if (selectedCols.has(name)) selectedCols.delete(name);
          else selectedCols.add(name);
          renderCollectionChips();
          app.refreshInspector();
        },
      }));
    }
    if (!cols.length) {
      colChipHost.append(el('span', { class: 'st-hint', text: 'Click Refresh Catalog to discover live QMD collections.' }));
    }
  }

  function renderGuide() {
    clear(guideHost);
    const g = qmdBackend().guidance;
    guideHost.append(guidanceAccordion(
      subtab === 'query' ? overlayGuidance(g, g?.mode_guidance?.[searchMode.value]) : g,
      { title: subtab === 'query' ? `QMD · ${searchMode.value || 'mode'}` : `QMD · ${subtab}` }
    ));
  }
  searchMode.addEventListener('change', () => { renderGuide(); app.refreshInspector(); });

  function renderSub() {
    clear(bodyHost);
    renderCollectionChips();
    if (subtab === 'query') {
      bodyHost.append(
        guideHost,
        field('Search query', queryInput),
        field('Search mode (QMD CLI parity)', searchMode),
        field('Collections (live-discovered · multi-select)', colChipHost),
        advanced('Advanced Parameters', 'limit · minScore · rerank · intent',
          el('div', { class: 'st-grid-2' }, limitInput.node, minScoreInput.node),
          field('Intent (optional)', intentInput),
          el('label', { class: 'st-check' }, rerankCheck, 'Enable LLM reranking (hybrid mode)'),
          el('label', { class: 'st-check' }, handshake, 'Send MCP initialize handshake first')
        )
      );
    } else if (subtab === 'get') {
      bodyHost.append(
        guideHost,
        field('Document URI / path', fileInput, 'Example: qmd://agents/AGENTS.md (or click "Read" on any search hit)'),
        advanced('Advanced Parameters', 'line range · line numbers',
          el('div', { class: 'st-grid-2' }, field('From line', fromLineInput), field('Max lines', maxLinesInput)),
          el('label', { class: 'st-check' }, lineNumsCheck, 'Include line numbers')
        )
      );
    } else if (subtab === 'multi_get') {
      bodyHost.append(
        guideHost,
        field('Glob / pattern', patternInput, 'Fetch multiple documents matching a pattern'),
        advanced('Advanced Parameters', 'maxLines · line numbers',
          field('Max lines per file', maxLinesInput),
          el('label', { class: 'st-check' }, lineNumsCheck, 'Include line numbers')
        )
      );
    } else if (subtab === 'metadata') {
      bodyHost.append(
        guideHost,
        field('Collections (live-discovered)', colChipHost),
        field('Key filter (optional)', metaMatchInput)
      );
    } else {
      bodyHost.append(
        guideHost,
        el('div', { class: 'st-notice', text: 'Queries live QMD index health, document count, vector index state, and all indexed collections.' })
      );
    }
    renderGuide();
    app.refreshInspector();
  }

  const tabs = subtabs([
    ['query', 'Search / Query'],
    ['get', 'Get Doc'],
    ['multi_get', 'Multi-Get'],
    ['status', 'Index Status'],
    ['metadata', 'Metadata'],
  ], subtab, (id) => { subtab = id; renderSub(); });

  function refreshAll() {
    const modes = qmdBackend().searchModes;
    if (Array.isArray(modes) && modes.length) {
      setSelectOptions(searchMode, modes.map((m) => [m.value, m.label]), searchMode.value || 'hybrid');
    }
    renderCollectionChips();
    renderGuide();
  }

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
    const cols = Array.from(selectedCols);
    let args = {};
    if (subtab === 'query') {
      const q = queryInput.value.trim();
      const mode = searchMode.value || 'hybrid';
      if (mode === 'hybrid') {
        args.query = q;
        args.rerank = !!rerankCheck.checked;
      } else {
        args.searches = [{ type: mode, query: q }];
      }
      if (cols.length) args.collections = cols;
      if (limitInput.range.value) args.limit = limitInput.value();
      if (minScoreInput.value() > 0) args.minScore = minScoreInput.value();
      if (intentInput.value.trim()) args.intent = intentInput.value.trim();
    } else if (subtab === 'get') {
      args.file = fileInput.value.trim();
      if (fromLineInput.value) args.fromLine = Number(fromLineInput.value);
      if (maxLinesInput.value) args.maxLines = Number(maxLinesInput.value);
      args.lineNumbers = !!lineNumsCheck.checked;
    } else if (subtab === 'multi_get') {
      args.pattern = patternInput.value.trim();
      if (maxLinesInput.value) args.maxLines = Number(maxLinesInput.value);
      args.lineNumbers = !!lineNumsCheck.checked;
    } else if (subtab === 'metadata') {
      if (cols.length) args.collections = cols;
      if (metaMatchInput.value.trim()) args.match = metaMatchInput.value.trim();
    }
    return { method: 'POST', path: '/qmd/mcp', body: rpc(1, 'tools/call', { name: subtab, arguments: args }), headers: { Accept: 'application/json, text/event-stream' } };
  };

  function extractHits(messages) {
    const hits = [];
    for (const msg of messages) {
      if (!msg || typeof msg !== 'object') continue;
      const result = msg.result;
      if (!result) continue;
      if (result.structuredContent) {
        const sc = result.structuredContent;
        if (Array.isArray(sc.results)) return sc.results;
        if (Array.isArray(sc.hits)) return sc.hits;
        if (Array.isArray(sc.collections)) return sc.collections.map((c) => ({ title: c.name, file: c.pattern || '', snippet: `${c.documents || 0} documents · updated ${c.lastUpdated || '-'}` }));
      }
      const texts = [];
      if (Array.isArray(result.content)) {
        for (const c of result.content) if (c && typeof c.text === 'string') texts.push(c.text);
      }
      for (const t of texts) {
        try {
          const p = JSON.parse(t);
          if (Array.isArray(p)) return p;
          if (p && Array.isArray(p.hits)) return p.hits;
          if (p && Array.isArray(p.results)) return p.results;
        } catch (_) { /* plain text */ }
        hits.push({ snippet: t });
      }
    }
    return hits;
  }

  async function onBeforeExecute(_preview, _app) {
    if (!handshake.checked) return;
    try {
      await mcpCall(rpc(0, 'initialize', { protocolVersion: '2025-03-26', capabilities: {}, clientInfo: { name: 'ai-gateway-studio', version: '4.1' } }));
    } catch (_) { /* handshake is best-effort */ }
  }

  function renderResult(host, res, meta) {
    let messages = parseSSE(res.text || '').map((e) => e.data);
    if (!messages.length) { try { messages = [JSON.parse(res.text || 'null')]; } catch (_) { messages = [res.text]; } }
    const hits = extractHits(messages);
    clear(host);
    host.append(el('div', { class: 'st-result-bar' },
      badge(`HTTP ${res.status}`, res.ok ? 'ok' : 'err'), badge(`${meta.latencyMs} ms`, 'accent'),
      badge(`${Array.isArray(hits) ? hits.length : 0} ${subtab === 'status' ? 'COLLECTIONS' : 'HITS'}`, 'violet'),
      copyButton(() => res.text)));
    if (!res.ok) { host.append(el('pre', { class: 'st-pre st-pre-wrap st-err', text: res.text || `HTTP ${res.status}` })); return; }
    if (Array.isArray(hits) && hits.length) {
      host.append(el('div', { class: 'st-links' }, hits.map((h, idx) => {
        const score = Number(h.score ?? 0);
        const pct = score > 1 ? Math.min(100, Math.round(score)) : Math.round(score * 100);
        const uri = h.file || h.uri || '';
        return el('div', { class: 'st-link-card' },
          el('div', { class: 'st-inline', style: { 'justify-content': 'space-between', 'margin-bottom': '5px' } },
            el('span', { class: 'st-link-title', text: `#${idx + 1} ${h.title || h.docid || uri || 'Result'}` }),
            el('div', { class: 'st-inline', style: { gap: '6px' } },
              pct ? badge(`${pct}% MATCH`, 'ok') : null,
              (uri && subtab === 'query') ? button('Read', { class: 'st-btn sm', onClick: () => {
                fileInput.value = uri;
                subtab = 'get';
                tabs.querySelectorAll('button').forEach((b) => b.classList.toggle('active', b.textContent === 'Get Doc'));
                renderSub();
              } }) : null
            )
          ),
          uri ? el('div', { class: 'st-link-url', text: `${uri}${h.line ? `:${h.line}` : ''}` }) : null,
          (h.context || h.snippet) ? el('div', { class: 'st-link-snippet', text: String(h.context || h.snippet).slice(0, 600) }) : null
        );
      })));
    } else {
      host.append(el('pre', { class: 'st-pre st-pre-wrap', text: formatJSON(messages) }));
    }
  }

  refreshAll();
  renderSub();
  app.onSchemaRefresh = () => { refreshAll(); renderCollectionChips(); };
  const node = el('div', { class: 'st-form-stack' }, tabs, bodyHost);
  return { node, preview, renderResult, requiresFile: () => false, ensureFile: () => true, onBeforeExecute, applyRaw: (p) => {
    const args = (p.params && p.params.arguments) || {};
    if (args.query) queryInput.value = String(args.query);
    if (args.limit !== undefined) limitInput.set(args.limit);
    if (args.minScore !== undefined) minScoreInput.set(args.minScore);
    if (Array.isArray(args.collections)) { selectedCols.clear(); args.collections.forEach((c) => selectedCols.add(String(c))); renderCollectionChips(); }
    if (args.file) fileInput.value = String(args.file);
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
      inspectorCollapsed: loadBool(INSP_KEY, false),
      railCollapsed: loadBool(RAIL_KEY, false),
      railOpen: false,
      simulation: options.mode === 'standalone' || false,
      schema: { backends: {} },
      catalog: { backends: [] },
      services: [],
    };
    this.cleanups = [];
    this.liveUpdaters = [];
    this.onSchemaRefresh = null;
    this.onMetaSchemaRefresh = null;
    this.onCapabilityChange = null;
    this.metaHost = null;
    this.instances = {};
    this.abort = null;
    this.cancelled = false;
    this.activeJobId = null;
    this.cancelActiveJob = null;
    this.stopBtn = null;
    this.topStopBtn = null;
    this.raw = { method: 'POST', path: '/v1/chat/completions', body: '{}' };
    this.rawEditing = false;
    this.lastResponse = null;
    this.resultHost = null;
    this.keyframeObjectUrls = [];
    this.keyframeLightboxClose = null;
    this.el = el;
  }

  revokeKeyframeUrls() {
    if (this.keyframeLightboxClose) {
      try { this.keyframeLightboxClose(); } catch (_) { /* ignore */ }
      this.keyframeLightboxClose = null;
    }
    for (const url of this.keyframeObjectUrls || []) {
      if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        try { URL.revokeObjectURL(url); } catch (_) { /* ignore */ }
      }
    }
    this.keyframeObjectUrls = [];
  }

  backend(name) {
    return this.state.schema?.backends?.[name] || {};
  }

  schemaFor(name, section) {
    const b = this.backend(name);
    const schema = b.schema && b.schema[section];
    const options = b.options && b.options[section];
    if (schema && options) return { ...schema, ...options };
    return schema || options || {};
  }

  optionsFor(name, section) {
    return this.schemaFor(name, section);
  }

  modelsFor(backend) {
    if (backend === 'v1') {
      const out = [];
      const seen = new Set();
      for (const name of ['openvino', 'colibri']) {
        for (const m of this.modelsFor(name)) {
          if (seen.has(m.id)) continue;
          seen.add(m.id);
          out.push({ ...m, owned_by: name });
        }
      }
      return out;
    }
    const b = this.backend(backend);
    return (Array.isArray(b.models) ? b.models : [])
      .map((m) => typeof m === 'string' ? { id: m } : m)
      .filter((m) => m && m.id);
  }

  modelMeta(backend, id) {
    if (!id) return {};
    if (backend === 'v1') {
      for (const name of ['openvino', 'colibri']) {
        const hit = this.modelsFor(name).find((m) => m.id === id);
        if (hit) return hit;
      }
    }
    return this.modelsFor(backend).find((m) => m.id === id) || {};
  }

  backendList(allowed) {
    const backends = this.state.schema?.backends || {};
    const names = Object.keys(backends).filter((n) => backends[n].enabled !== false);
    const picked = names.filter((n) => !allowed || allowed.includes(n));
    return picked.map((n) => [n, `${n}${backends[n].status ? ` · ${backends[n].status}` : ''}`]);
  }

  backendStatus(name) {
    const b = this.backend(name);
    return !b.enabled ? 'dis' : b.status === 'up' ? 'on' : 'off';
  }

  // ----------------------------------------------------- live meta_config API

  metaConfig() {
    const raw = this.state.schema && this.state.schema.meta_config;
    if (!raw || typeof raw !== 'object') return {};
    if (raw.meta_config && typeof raw.meta_config === 'object') return raw.meta_config;
    if (raw.scopes && typeof raw.scopes === 'object') return raw.scopes;
    return raw;
  }

  metaScope(scope) {
    const mc = this.metaConfig();
    return (mc && typeof mc[scope] === 'object' && mc[scope]) || {};
  }

  metaParam(scope, ...keys) {
    const params = this.metaScope(scope).parameters || {};
    for (const key of keys) {
      if (params[key] && typeof params[key] === 'object') return params[key];
    }
    return {};
  }

  metaNumber(scope, key, fallback) {
    const v = this.metaScope(scope)[key];
    const n = Number(v);
    return v !== undefined && v !== null && Number.isFinite(n) ? n : fallback;
  }

  uploadLimit(scope, kind = 'file') {
    const sc = this.metaScope(scope);
    const global = this.metaScope('global');
    let value;
    if (scope === 'documents') {
      if (kind === 'video') value = sc.video_max_upload_mb ?? sc.max_upload_mb ?? global.max_upload_mb;
      else if (kind === 'pdf') value = sc.pdf_max_upload_mb ?? sc.max_upload_mb ?? global.max_upload_mb;
      else value = sc.max_upload_mb ?? global.max_upload_mb;
    } else {
      value = sc.max_upload_mb ?? global.max_upload_mb;
    }
    const n = Number(value);
    return Number.isFinite(n) && n > 0 ? n : null;
  }

  // Admin cookie + CSRF mutation helper (only invoked from admin-only UI).
  async apiAdmin(path, method = 'GET', body = undefined) {
    const headers = {};
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (!['GET', 'HEAD'].includes(method) && this.csrf) headers['X-CSRF-Token'] = this.csrf;
    const resp = await fetch(path, {
      method, headers, credentials: 'same-origin',
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    let data = {};
    try { data = await resp.json(); } catch (_) { /* empty body */ }
    if (!resp.ok) throw new Error(data.detail || `HTTP ${resp.status}`);
    return data;
  }

  async loadSchema(refresh = false) {
    const headers = {};
    if (this.state.simulation && this.token) headers.Authorization = `Bearer ${this.token}`;
    try {
      const r = await fetch(`/studio/schema${refresh ? '?refresh=true' : ''}`, {
        credentials: 'same-origin', headers,
      });
      if (r.ok) {
        const schema = await r.json();
        this.state.schema = schema;
        this.state.services = Object.keys(schema.backends || {});
        this.state.catalog.backends = this.state.services.map((name) => ({ name, ...(schema.backends[name] || {}) }));
        const visible = this.visibleCapabilities();
        const capChanged = visible.length > 0 && !visible.some((c) => c.id === this.state.capability);
        if (capChanged) this.state.capability = visible[0].id;
        for (const fn of this.liveUpdaters) { try { fn(); } catch (_) { /* ignore */ } }
        if (this.onSchemaRefresh) this.onSchemaRefresh();
        if (this.onMetaSchemaRefresh) this.onMetaSchemaRefresh();
        this.renderRail();
        if (capChanged || this.isScopedView()) this.renderHuman();
        else this.refreshInspector();
        return schema;
      }
      if (r.status === 401 || r.status === 403) {
        if (this.state.simulation) {
          this.state.schema = null;
          this.state.services = [];
          this.state.catalog.backends = [];
          this.renderRail();
          this.renderHuman();
        }
        toast(this.state.simulation ? 'Bearer token rejected - check scopes / status' : 'Admin session expired', 'err');
      }
    } catch (err) {
      if (refresh) toast(`Catalog refresh failed: ${err.message}`, 'err');
    }
    return null;
  }

  loadCatalog(refresh = false) {
    return this.loadSchema(refresh);
  }

  railDrawerActive() { return window.innerWidth <= 920; }
  inspectorDrawerActive() { return window.innerWidth <= 1240; }

  mount() {
    clear(this.container);
    if (this.mode === 'admin') this.container.classList.add('admin-studio-embed');
    this.shell = el('div', { class: 'st-shell' });
    this.backdrop = el('div', {
      class: 'st-backdrop', 'aria-hidden': 'true',
      onclick: () => this.closeDrawers(),
    });
    this.container.append(this.shell, this.backdrop);
    this.renderTopbar();
    this.renderRail();
    this.renderHuman();
    this.renderInspector();
    this.syncShellClasses();
    this.loadSchema();
    this.onResize = () => this.syncShellClasses();
    this.onKeyDown = (e) => {
      if (e.key === 'Escape' && !document.querySelector('.modal-backdrop')) this.closeDrawers();
    };
    // Clicking the exposed top bar while a drawer is open dismisses it (toggles excluded).
    this.onTopbarClick = (e) => {
      if (!e.target.closest('.st-topbar, .topbar')) return;
      if (e.target.closest('.st-toggle, .topbar-toggle')) return;
      if (this.state.railOpen || this.state.inspectorOpen) this.closeDrawers();
    };
    window.addEventListener('resize', this.onResize);
    document.addEventListener('keydown', this.onKeyDown);
    document.addEventListener('click', this.onTopbarClick);
    this.cleanups.push(() => window.removeEventListener('resize', this.onResize));
    this.cleanups.push(() => document.removeEventListener('keydown', this.onKeyDown));
    this.cleanups.push(() => document.removeEventListener('click', this.onTopbarClick));
  }

  destroy() {
    this.abortActive();
    for (const fn of this.cleanups) { try { fn(); } catch (_) { /* ignore */ } }
    this.cleanups = [];
    this.liveUpdaters = [];
  }

  syncShellClasses() {
    syncDrawerTop();
    const railDrawer = this.railDrawerActive();
    const inspDrawer = this.inspectorDrawerActive();
    this.shell.classList.toggle('rail-open', railDrawer && this.state.railOpen);
    this.shell.classList.toggle('inspector-open', inspDrawer && this.state.inspectorOpen);
    this.shell.classList.toggle('rail-collapsed', !railDrawer && this.state.railCollapsed);
    this.shell.classList.toggle('inspector-closed', !inspDrawer && this.state.inspectorCollapsed);
    this.backdrop.classList.toggle('show', (railDrawer && this.state.railOpen) || (inspDrawer && this.state.inspectorOpen));
    if (this.railToggle) {
      const expanded = railDrawer ? this.state.railOpen : !this.state.railCollapsed;
      this.railToggle.setAttribute('aria-expanded', String(expanded));
      this.railToggle.setAttribute('aria-label', expanded ? 'Hide Studio capability rail' : 'Show Studio capability rail');
      this.railToggle.title = expanded ? 'Hide capability rail' : 'Show capability rail';
    }
    if (this.inspToggle) {
      const expanded = inspDrawer ? this.state.inspectorOpen : !this.state.inspectorCollapsed;
      this.inspToggle.setAttribute('aria-expanded', String(expanded));
      this.inspToggle.setAttribute('aria-label', expanded ? 'Hide Dev Inspector' : 'Show Dev Inspector');
      this.inspToggle.title = expanded ? 'Hide Dev Inspector' : 'Show Dev Inspector';
    }
    const railEl = this.shell.querySelector('.st-rail');
    if (railEl) railEl.setAttribute('aria-hidden', String(railDrawer && !this.state.railOpen));
    const inspEl = this.shell.querySelector('.st-inspector');
    if (inspEl) inspEl.setAttribute('aria-hidden', String(inspDrawer && !this.state.inspectorOpen));
  }

  closeDrawers() {
    const wasOpen = this.state.railOpen || this.state.inspectorOpen;
    this.state.railOpen = false;
    this.state.inspectorOpen = false;
    this.syncShellClasses();
    if (wasOpen && this.inspectorDrawerActive()) this.inspToggle && this.inspToggle.focus();
    else if (wasOpen && this.railDrawerActive()) this.railToggle && this.railToggle.focus();
  }

  toggleRail() {
    if (this.railDrawerActive()) {
      this.state.railOpen = !this.state.railOpen;
      this.state.inspectorOpen = false;
    } else {
      this.state.railCollapsed = !this.state.railCollapsed;
      saveBool(RAIL_KEY, this.state.railCollapsed);
    }
    this.syncShellClasses();
    if (this.railToggle) this.railToggle.focus();
  }

  toggleInspector() {
    if (this.inspectorDrawerActive()) {
      this.state.inspectorOpen = !this.state.inspectorOpen;
      this.state.railOpen = false;
    } else {
      this.state.inspectorCollapsed = !this.state.inspectorCollapsed;
      saveBool(INSP_KEY, this.state.inspectorCollapsed);
    }
    this.syncShellClasses();
    if (this.inspToggle) this.inspToggle.focus();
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
        if (this.token) this.loadSchema();
      },
    });
    this.tokenInput = tokenInput;
    this.modePill = el('span', { class: 'st-mode-pill' });
    this.updateModePill();

    this.railToggle = el('button', {
      type: 'button', class: 'st-toggle st-drawer-toggle rail',
      'aria-controls': 'studio-rail', 'aria-expanded': 'true',
      'aria-label': 'Hide Studio capability rail',
      onclick: () => this.toggleRail(),
    }, '☰', el('span', { class: 'label', text: 'Capabilities' }));

    this.inspToggle = el('button', {
      type: 'button', class: 'st-toggle st-drawer-toggle insp',
      'aria-controls': 'studio-inspector', 'aria-expanded': 'true',
      'aria-label': 'Hide Dev Inspector',
      onclick: () => this.toggleInspector(),
    }, '⌘', el('span', { class: 'label', text: 'Inspector' }));

    this.topStopBtn = el('button', {
      type: 'button', class: 'st-btn sm danger st-stop-btn', text: '⏹ Stop',
      onclick: () => this.stop(),
    });
    this.topStopBtn.style.display = 'none';

    const top = el('header', { class: 'st-topbar' },
      this.railToggle,
      el('div', { class: 'st-brand' },
        el('span', { class: 'st-brand-mark' },
          studioSvgNode(STUDIO_LOGO_SVG),
          el('img', { src: '/static/logo.png', alt: '', hidden: true })
        ),
        el('div', {},
          el('div', { class: 'st-brand-title', text: 'Studio' }),
          el('div', { class: 'st-brand-sub', text: 'Live discovery' })
        )
      ),
      el('div', { class: 'st-topbar-spacer' }),
      el('div', { class: 'st-top-actions' },
        studioThemeToggle(),
        this.topStopBtn,
        this.modePill,
        el('div', { class: 'st-token-wrap' },
          el('span', { class: 'st-hint', text: 'Bearer' }),
          tokenInput
        ),
        button('↻ Refresh Catalog', () => this.loadSchema(true).then((s) => {
          if (s) toast(`Catalog refreshed · ${Object.keys(s.backends || {}).length} live backends`, 'ok');
        }), 'sm'),
        this.inspToggle
      )
    );
    if (this.shell.firstChild) this.shell.replaceChild(top, this.shell.firstChild);
    else this.shell.append(top);
    syncDrawerTop();
    this.updateStopUI();
  }

  updateModePill() {
    const sim = this.state.simulation;
    this.modePill.className = `st-mode-pill ${sim ? 'sim' : 'admin'}`.trim();
    this.modePill.textContent = sim
      ? (this.mode === 'standalone' ? 'BEARER · SESSION ONLY' : 'TOKEN SIMULATION')
      : 'ADMIN SESSION';
    document.title = sim ? 'Studio · Token Simulation' : 'Studio · AI Gateway';
  }

  isScopedView() {
    return this.mode === 'standalone' || this.state.simulation || this.state.schema?.auth_mode === 'bearer';
  }

  scopedBackendSet() {
    return new Set(Object.keys(this.state.schema?.backends || {}));
  }

  capBackends(cap) {
    if (!this.isScopedView()) return cap.backends;
    const allowed = this.scopedBackendSet();
    const real = cap.backends.filter((b) => b !== 'v1' && allowed.has(b));
    if (!real.length) return [];
    return cap.backends.includes('v1') ? [...real, 'v1'] : real;
  }

  capPrimaryBackend(cap) {
    const list = this.capBackends(cap).filter((b) => b !== 'v1');
    return list[0] || cap.backends[0];
  }

  capDisplayPath(cap) {
    if (!this.isScopedView()) return cap.path;
    const primary = this.capPrimaryBackend(cap);
    if (!primary) return cap.path;
    const parts = cap.path.split('/');
    if (parts.length >= 3 && cap.backends.includes(parts[1])) {
      parts[1] = primary;
      return parts.join('/');
    }
    return cap.path;
  }

  visibleCapabilities() {
    if (!this.isScopedView()) return CAP_META;
    if (!this.state.schema) return [];
    const allowed = this.scopedBackendSet();
    return CAP_META.filter((c) => c.backends.some((b) => b !== 'v1' && allowed.has(b)));
  }

  renderRail() {
    const rail = this.shell.querySelector('.st-rail');
    const search = input({ class: 'st-input', placeholder: 'Filter capabilities…', oninput: (e) => renderList(e.target.value.trim().toLowerCase()) });
    const scroll = el('div', { class: 'st-rail-scroll' });
    const count = el('span', {}, '');
    const visibleCaps = this.visibleCapabilities();

    const renderList = (filter = '') => {
      clear(scroll);
      if (!visibleCaps.length) {
        scroll.append(el('div', {
          class: 'st-hint',
          style: { padding: '14px 12px', 'line-height': '1.5' },
          text: this.mode === 'standalone' && !this.token
            ? 'Enter a valid Bearer token to view your authorized capabilities.'
            : 'No authorized capabilities for this token.',
        }));
        return;
      }
      for (const group of GROUPS) {
        const caps = visibleCaps.filter((c) => {
          if (c.group !== group.id) return false;
          const bList = this.capBackends(c);
          const dPath = this.capDisplayPath(c);
          return !filter || `${c.title} ${dPath} ${bList.join(' ')}`.toLowerCase().includes(filter);
        });
        if (!caps.length) continue;
        scroll.append(el('div', { class: 'st-group-label', text: group.label }));
        for (const cap of caps) {
          const active = cap.id === this.state.capability;
          const primary = this.capPrimaryBackend(cap);
          scroll.append(el('button', {
            type: 'button', class: `st-cap ${active ? 'active' : ''}`.trim(),
            onclick: () => {
              this.abortActive();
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
              el('span', { class: 'st-cap-path', text: this.capDisplayPath(cap) })
            ),
            el('span', { class: `st-dot ${this.backendStatus(primary)}` })
          ));
        }
      }
    };
    const node = el('aside', { class: 'st-rail', id: 'studio-rail', 'aria-label': 'Studio capabilities' },
      el('div', { class: 'st-rail-head' },
        el('div', { class: 'st-inline', style: { 'justify-content': 'space-between' } },
          el('div', { class: 'st-rail-title', style: { margin: '0' }, text: 'CAPABILITIES' }),
          button('×', () => { this.state.railOpen = false; this.syncShellClasses(); this.railToggle && this.railToggle.focus(); }, 'sm ghost st-rail-close')
        ),
        search
      ),
      scroll,
      el('div', { class: 'st-rail-foot' },
        el('span', { text: `${Object.keys(this.state.schema?.backends || {}).length} LIVE BACKENDS · ${visibleCaps.length} CAPABILITIES` }),
        count
      )
    );
    if (rail) this.shell.replaceChild(node, rail);
    else this.shell.append(node);
    renderList();
    const liveModels = Object.values(this.state.schema?.backends || {}).reduce(
      (n, b) => n + (Array.isArray(b.models) ? b.models.length : 0), 0);
    count.textContent = liveModels ? `${liveModels} MODELS` : '';
  }

  currentMeta() {
    const visible = this.visibleCapabilities();
    const pool = visible.length ? visible : CAP_META;
    return pool.find((c) => c.id === this.state.capability) || pool[0];
  }

  currentPreview() {
    const inst = this.instances[this.state.capability];
    if (!inst) return { method: 'POST', path: this.currentMeta().path, body: {} };
    return inst.preview();
  }

  renderHuman() {
    if (this.onCapabilityChange) {
      try { this.onCapabilityChange(); } catch (_) { /* ignore */ }
    }
    this.onCapabilityChange = null;
    this.revokeKeyframeUrls();
    const old = this.shell.querySelector('.st-human');
    const meta = this.currentMeta();
    this.resultHost = el('div', { class: 'st-result' });
    this.onSchemaRefresh = null;
    this.onMetaSchemaRefresh = null;
    this.liveUpdaters = [];

    const runBtn = el('button', { type: 'button', class: 'st-btn primary', text: '▶ Execute' });
    runBtn.onclick = () => this.run();
    this.runBtn = runBtn;

    this.stopBtn = el('button', {
      type: 'button', class: 'st-btn danger st-stop-btn', text: '⏹ Stop',
      onclick: () => this.stop(),
    });
    this.stopBtn.style.display = 'none';

    const visibleCaps = this.visibleCapabilities();
    if (this.isScopedView() && (!this.state.schema || !visibleCaps.length)) {
      const gateCard = el('div', { class: 'st-gate' },
        el('div', { style: { fontSize: '32px' }, text: '◈' }),
        el('h2', { text: !this.token ? 'Enter a Bearer token' : 'No authorized capabilities' }),
        el('p', {
          text: !this.token
            ? 'Paste an sk-ai-… token in the top bar. It is kept only in sessionStorage and unlocks only your authorized backends and models.'
            : 'This token is either invalid, revoked, or has no active backend in its scopes.',
        }),
        button('Focus token field', () => this.tokenInput && this.tokenInput.focus(), 'primary')
      );
      const pane = el('main', { class: 'st-human' }, el('div', { class: 'st-human-inner' }, gateCard));
      if (old) this.shell.replaceChild(pane, old);
      else this.shell.append(pane);
      this.refreshInspector();
      return;
    }

    const hero = el('div', { class: 'st-hero' },
      el('div', {},
        el('div', { class: 'st-btn-row', style: { 'margin-bottom': '6px' } },
          badge(`CAPABILITY ${meta.icon}`, 'accent'),
          badge(this.capBackends(meta).join(' · '), 'violet')
        ),
        el('h1', { text: meta.title }),
        el('p', { text: this.describe(meta.id) })
      ),
      el('div', { class: 'st-hero-actions' }, runBtn, this.stopBtn)
    );

    const gate = null;

    const instance = (BUILDERS[meta.id] || buildChat)(this);
    this.instances[meta.id] = instance;
    // Real-time Human → Dev Inspector sync for every input/select/checkbox in every capability.
    const syncInspector = () => this.refreshInspector();
    instance.node.addEventListener('input', syncInspector);
    instance.node.addEventListener('change', syncInspector);
    this.metaHost = el('div');
    this.onMetaSchemaRefresh = () => this.refreshMetaConfig();
    if (this.mode === 'admin') this.metaHost.append(metaConfigSection(this));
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
        ),
        this.metaHost
      )
    );
    if (old) this.shell.replaceChild(pane, old);
    else this.shell.append(pane);
    this.updateStopUI();
    this.refreshInspector();
  }

  refreshMetaConfig() {
    if (!this.metaHost || this.mode !== 'admin') return;
    const open = new Set(Array.from(this.metaHost.querySelectorAll('.st-metacfg[open]')).map((d) => d.dataset.scope));
    clear(this.metaHost);
    const section = metaConfigSection(this);
    if (section) {
      this.metaHost.append(section);
      for (const d of this.metaHost.querySelectorAll('.st-metacfg')) {
        if (open.has(d.dataset.scope)) d.open = true;
      }
    }
  }

  describe(id) {
    const d = {
      chat: 'Streaming chat with reasoning.',
      systemone: 'Typed one-shot decisions.',
      'audio-id': 'Music identification.',
      voice: 'Speech synthesis and transcription.',
      vision: 'Image generation, cutout and OCR.',
      documents: 'PDF extraction and video digest.',
      detectors: 'Text scoring.',
      research: 'Web search and fetch.',
      qmd: 'Knowledge base search.',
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
      headers['Content-Type'] = 'application/json';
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
    headers['Content-Type'] = 'application/json';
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
    const isEventStream = !preview.expectBinary && ct.includes('text/event-stream');
    const isBinary = !!preview.expectBinary || /^image\/|^audio\/|^application\/(zip|octet-stream|pdf)/i.test(ct);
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

  // ---------------------------------------------------------- stop / cancel UX

  updateStopUI() {
    const active = !!(this.abort || this.activeJobId);
    for (const btn of [this.stopBtn, this.topStopBtn]) {
      if (!btn) continue;
      btn.style.display = active ? '' : 'none';
    }
    if (this.runBtn) this.runBtn.disabled = !!this.abort;
  }

  renderCancelled() {
    this.revokeKeyframeUrls();
    const host = this.resultHost;
    if (host) {
      clear(host);
      host.append(el('div', { class: 'st-card' },
        el('div', { class: 'st-inline' },
          badge('CANCELLED', 'warn'),
          el('span', { class: 'st-hint', text: 'Cancelled by user.' })
        )
      ));
    }
  }

  registerActiveJob(jobId, cancelFn) {
    this.activeJobId = jobId;
    this.cancelActiveJob = cancelFn;
    this.updateStopUI();
  }

  clearActiveJob() {
    this.activeJobId = null;
    this.cancelActiveJob = null;
    this.updateStopUI();
  }

  stop() {
    if (this.abort) {
      this.cancelled = true;
      try { this.abort.abort(); } catch (_) { /* ignore */ }
      this.abort = null;
      this.renderCancelled();
      this.updateStopUI();
      return;
    }
    if (this.cancelActiveJob) {
      this.cancelled = true;
      const cancel = this.cancelActiveJob;
      try { cancel(); } catch (_) { /* ignore */ }
      this.renderCancelled();
    }
  }

  abortActive() {
    if (this.abort) {
      this.cancelled = true;
      try { this.abort.abort(); } catch (_) { /* ignore */ }
      this.abort = null;
    }
    if (this.cancelActiveJob) {
      try { this.cancelActiveJob(); } catch (_) { /* ignore */ }
    }
    this.updateStopUI();
  }

  async run(previewOverride = null) {
    this.revokeKeyframeUrls?.();
    const inst = this.instances[this.state.capability];
    const preview = previewOverride || this.currentPreview();
    // Raw Editor executions carry their own preview and must never be blocked by
    // an unrelated Human-pane dropzone. Only Human-pane runs enforce file gates.
    if (!previewOverride && inst && inst.requiresFile && inst.requiresFile()) {
      const attached = inst.ensureFile ? inst.ensureFile() : preview.file;
      if (!attached || attached === true) {
        toast(inst.fileError || 'Attach a file first', 'err');
        return;
      }
    }
    if (this.abort) this.abort.abort();
    const ctrl = new AbortController();
    this.abort = ctrl;
    this.cancelled = false;
    if (this.runBtn) this.runBtn.disabled = true;
    this.updateStopUI();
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
        : null, ctrl.signal);
      this.lastResponse = res;
      if (inst && inst.renderResult) await inst.renderResult(host, res, res.meta);
      else if (host) clear(host).append(el('pre', { class: 'st-pre st-pre-wrap', text: res.text || formatJSON(res.json) }));
      this.renderResponseInspector(res);
    } catch (err) {
      if (err.name === 'AbortError' || this.cancelled) {
        this.renderCancelled();
        return;
      }
      if (host) {
        clear(host);
        host.append(el('pre', { class: 'st-pre st-pre-wrap st-err', text: `Network error: ${err.message}` }));
      }
      toast(err.message, 'err');
    } finally {
      if (this.abort === ctrl) this.abort = null;
      this.updateStopUI();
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
    const node = el('aside', { class: 'st-inspector', id: 'studio-inspector', 'aria-label': 'Synced Dev Inspector' },
      el('div', { class: 'st-insp-head' },
        el('div', { class: 'st-insp-title' },
          el('span', { text: 'SYNCED DEV INSPECTOR' }),
          button('×', {
            class: 'st-btn sm ghost st-insp-close',
            'aria-label': 'Close Dev Inspector',
            onClick: () => {
              if (this.inspectorDrawerActive()) this.state.inspectorOpen = false;
              else { this.state.inspectorCollapsed = true; saveBool(INSP_KEY, true); }
              this.syncShellClasses();
              if (this.inspToggle) this.inspToggle.focus();
            },
          })
        ),
        tabBar
      ),
      body
    );
    if (old) this.shell.replaceChild(node, old);
    else this.shell.append(node);
    this.inspectorBody = body;
    this.syncShellClasses();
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
      ...(preview.file ? [el('div', { class: 'st-file-chip' }, `FILE ${preview.file.name} · ${formatBytes(preview.file.size)}`)] : []),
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
    this.inspectorBody.append(el('div', { class: 'st-hint', text: 'Snippets use $K_AI_API_KEY via env - no literal tokens are embedded.' }));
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
if (document.getElementById('pi-canvas')) {
  import('/static/pi-field.js').then(({ initPiField }) => initPiField(document.getElementById('pi-canvas'))).catch(() => {});
}
