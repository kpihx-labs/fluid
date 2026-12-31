/* AI Gateway Control Plane - zero-build ES module, DOM-only rendering (XSS-safe). */

const SIDEBAR_KEY = 'ai_gw_sidebar_collapsed';
function loadBool(key, fallback = false) {
  try { const v = localStorage.getItem(key); return v === null ? fallback : v === '1'; }
  catch (_) { return fallback; }
}
function saveBool(key, value) {
  try { localStorage.setItem(key, value ? '1' : '0'); } catch (_) { /* storage blocked */ }
}

const LOGO_SVG = '<svg viewBox="0 0 64 64" fill="none" aria-hidden="true">' +
  '<g stroke="var(--logo-ink, currentColor)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">' +
  '<rect x="17" y="17" width="30" height="30" rx="5"/>' +
  '<path d="M24 9v8M32 9v8M40 9v8M24 47v8M32 47v8M40 47v8"/>' +
  '<path d="M9 24h8M9 32h8M9 40h8M47 24h8M47 32h8M47 40h8"/>' +
  '</g>' +
  '<polygon points="32,22 42,32 32,42 22,32" stroke="var(--logo-accent, #d4a15e)" stroke-width="2.2" stroke-linejoin="round"/>' +
  '<circle cx="32" cy="32" r="3.2" fill="var(--logo-accent, #d4a15e)"/>' +
  '</svg>';
const ICON_SUN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"/></svg>';
const ICON_MOON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.5 14.2A8.5 8.5 0 1 1 9.8 3.5a6.6 6.6 0 0 0 10.7 10.7Z"/></svg>';
const THEME_KEY = 'pi-ui-theme';
const COLOR_MQ = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;

function svgNode(markup) {
  if (typeof document.createRange === 'function') {
    return document.createRange().createContextualFragment(markup);
  }
  return el('span', { 'aria-hidden': 'true' });
}
function logoNode() {
  return svgNode(LOGO_SVG);
}
function readSavedTheme() {
  try {
    const s = localStorage.getItem(THEME_KEY);
    return s === 'light' || s === 'dark' ? s : null;
  } catch (_) { return null; }
}
function osTheme() { return COLOR_MQ && !COLOR_MQ.matches ? 'light' : 'dark'; }
function currentTheme() { return readSavedTheme() || osTheme(); }
function applyTheme() {
  if (typeof document !== 'undefined' && document.documentElement &&
      typeof document.documentElement.setAttribute === 'function') {
    document.documentElement.setAttribute('data-theme', currentTheme());
  }
  if (typeof syncLoginThemeBtn === 'function') {
    syncLoginThemeBtn(document.getElementById('theme-toggle'));
  }
  const top = document.querySelector('.topbar .topbar-right .k-icon-btn');
  if (top && typeof themeToggle === 'function') top.replaceWith(themeToggle());
}
function themeToggle(after) {
  const next = currentTheme() === 'dark' ? 'light' : 'dark';
  const label = next === 'light' ? 'Switch to light theme' : 'Switch to dark theme';
  const icon = svgNode(next === 'light' ? ICON_SUN : ICON_MOON);
  return el('button', {
    class: 'k-icon-btn', type: 'button',
    'aria-label': label, title: label,
    onclick: () => {
      const manualNext = currentTheme() === 'dark' ? 'light' : 'dark';
      try { localStorage.setItem(THEME_KEY, manualNext); } catch (_) {}
      applyTheme();
      if (after) after(); else renderShell();
    },
  }, icon);
}
// Canonical pi-ui login theme toggle (sun in Obsidienne, moon in Brume).
const LOGIN_SUN = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"/></svg>';
const LOGIN_MOON = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.5 14.2A8.5 8.5 0 0 1 9.8 3.5a8.5 8.5 0 1 0 10.7 10.7Z"/></svg>';
function syncLoginThemeBtn(btn) {
  if (!btn) return;
  btn.innerHTML = currentTheme() === 'dark' ? LOGIN_SUN : LOGIN_MOON;
}
applyTheme();
if (COLOR_MQ) {
  const onOsChange = () => { if (!readSavedTheme()) applyTheme(); };
  if (COLOR_MQ.addEventListener) COLOR_MQ.addEventListener('change', onOsChange);
  else if (COLOR_MQ.addListener) COLOR_MQ.addListener(onOsChange);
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

const TABS = [
  { id: 'overview', label: 'Overview' },
  { id: 'studio', label: 'Studio' },
  { id: 'access', label: 'Users & Tokens' },
  { id: 'backends', label: 'Backends & Settings' },
  { id: 'logs', label: 'Audit Logs' },
];

const state = {
  authenticated: false,
  csrf: '',
  tab: 'overview',
  metrics: { requests: 0, errors: 0, avg_latency_ms: 0, total_users: 0, active_users: 0, total_tokens: 0, active_tokens: 0 },
  inflight: [],
  backends: [],
  users: [],
  tokens: [],
  settings: {},
  logs: { items: [], total: 0, limit: 100, offset: 0 },
  logFilters: { user: '', tokenPrefix: '', backend: '', status: '', search: '' },
  catalog: null,
  feed: [],
  stream: null,
  streamConnected: false,
  sidebarCollapsed: loadBool(SIDEBAR_KEY, false),
  sidebarOpen: false,
  sidebarToggle: null,
  sidebarBackdrop: null,
  metaConfig: null,
};

const root = () => document.getElementById('root');
const modalRoot = () => document.getElementById('modal-root');
const toastRoot = () => document.getElementById('toast-root');

// Strict DOM construction: untrusted values always land via textContent.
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
    } else if (val === true) {
      node.setAttribute(key, '');
    } else {
      node.setAttribute(key, String(val));
    }
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(
      child instanceof Node ? child : document.createTextNode(String(child))
    );
  }
  return node;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function toast(message, kind = '') {
  const item = el('div', { class: `toast ${kind}`.trim(), text: message });
  toastRoot().append(item);
  setTimeout(() => item.remove(), 4500);
}

function num(value) {
  return Number(value || 0).toLocaleString('en-US');
}

function shortTime(iso) {
  if (!iso) return '-';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso).slice(0, 19) : d.toLocaleTimeString('en-GB', { hour12: false });
}

function shortDateTime(iso) {
  if (!iso) return 'never';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso).slice(0, 19) : d.toLocaleString('en-GB', { hour12: false });
}

function shortPath(path) {
  const s = String(path || '');
  return s.length > 64 ? s.slice(0, 61) + '…' : s;
}

function statusGlyph(code) {
  const c = Number(code || 0);
  if (!c) return st('-', 'muted');
  if (c < 300) return st(String(c), 'ok');
  if (c < 400) return st(String(c), 'accent');
  if (c < 500) return st(String(c), 'warn');
  return st(String(c), 'err');
}

function st(text, kind = 'muted') {
  const glyph = { ok: '●', accent: '◆', warn: '▲', err: '■', muted: '○' }[kind] || '○';
  return el('span', { class: `st st-${kind}` }, glyph + ' ' + String(text));
}

function badge(text, kind = 'muted') {
  return el('span', { class: `badge badge-${kind}`, text: String(text) });
}

function statusBadge(status) {
  if (status === 'up') return badge('UP', 'ok');
  if (status === 'down') return badge('DOWN', 'err');
  return badge('DISABLED', 'muted');
}

async function api(path, { method = 'GET', body, timeoutMs = 20000 } = {}) {
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (!['GET', 'HEAD'].includes(method) && state.csrf) headers['X-CSRF-Token'] = state.csrf;
  const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
  const timer = ctrl && timeoutMs > 0 ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
  let resp;
  try {
    resp = await fetch(path, {
      method, headers, credentials: 'same-origin',
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: ctrl ? ctrl.signal : undefined,
    });
  } catch (err) {
    throw new Error(err && err.name === 'AbortError'
      ? `Request timed out (${Math.round(timeoutMs / 1000)}s): ${path}`
      : 'Network error: ' + err.message);
  } finally {
    if (timer) clearTimeout(timer);
  }
  let data = {};
  try { data = await resp.json(); } catch (_) { /* empty body */ }
  if (!resp.ok) {
    if (resp.status === 401 && state.authenticated && path !== '/api/admin/login') {
      disconnectStream();
      state.authenticated = false;
      renderLogin('Session expired - sign in again.');
    }
    throw new Error(data.detail || `HTTP ${resp.status}`);
  }
  return data;
}

function modal(title, buildBody, buildFoot, wide = false) {
  const close = () => { modalRoot().replaceChildren(); document.removeEventListener('keydown', onKey); };
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  document.addEventListener('keydown', onKey);
  const box = el('div', { class: wide ? 'modal modal-wide' : 'modal' },
    el('div', { class: 'modal-head' },
      el('span', { text: title }),
      el('button', { class: 'btn btn-xs', type: 'button', onclick: close, text: 'ESC ×' })
    ),
    el('div', { class: 'modal-body' }, buildBody(close)),
    buildFoot ? el('div', { class: 'modal-foot' }, buildFoot(close)) : null
  );
  const backdrop = el('div', {
    class: 'modal-backdrop',
    onclick: (e) => { if (e.target === backdrop) close(); },
  }, box);
  modalRoot().replaceChildren(backdrop);
  return close;
}

function field(labelText, input, hint) {
  return el('div', { class: 'field' },
    el('label', { text: labelText }),
    input,
    hint ? el('div', { class: 'field-hint', text: hint }) : null
  );
}

function input(attrs = {}) {
  return el('input', { type: 'text', ...attrs });
}

function submitForm(handler) {
  return (event) => {
    event.preventDefault();
    Promise.resolve(handler(event)).catch((err) => toast(err.message, 'err'));
  };
}

async function loadCatalog(refresh = false) {
  const data = await api('/api/admin/catalog' + (refresh ? '?refresh=1' : ''));
  state.catalog = data;
  return data;
}

// -------------------------------------------------------------------- login

function renderLogin(message = '') {
  state.authenticated = false;
  document.body.classList.add('k-login-active');
  const user = input({ id: 'username', type: 'text', name: 'username', value: 'admin', autocomplete: 'username', required: true });
  const pass = input({ id: 'password', type: 'password', name: 'password', autocomplete: 'current-password', autofocus: true, required: true });
  const errBox = el('div', { class: message ? 'k-login-error show' : 'k-login-error', role: 'alert', text: message || '' });
  const submit = el('button', { class: 'k-login-submit', type: 'submit', text: 'Sign in' });
  const form = el('form', {
    id: 'login-form',
    method: 'post',
    action: '/api/admin/login',
    onsubmit: submitForm(async () => {
      submit.disabled = true;
      errBox.className = 'k-login-error';
      errBox.textContent = '';
      try {
        const res = await api('/api/admin/login', { method: 'POST', body: { username: user.value, password: pass.value } });
        state.csrf = res.csrf;
        state.authenticated = true;
        pass.value = '';
        await renderShell();
      } catch (err) {
        errBox.className = 'k-login-error show';
        errBox.textContent = err.message;
      } finally {
        submit.disabled = false;
      }
    }),
  },
    el('div', { class: 'k-login-field' },
      el('label', { for: 'username', text: 'Username' }),
      user
    ),
    el('div', { class: 'k-login-field' },
      el('label', { for: 'password', text: 'Password' }),
      pass
    ),
    errBox,
    submit
  );
  const themeBtn = el('button', {
    type: 'button', class: 'k-login-theme-btn', id: 'theme-toggle',
    'aria-label': 'Switch theme', title: 'Obsidienne / Brume',
    onclick: () => {
      const next = currentTheme() === 'dark' ? 'light' : 'dark';
      try { localStorage.setItem(THEME_KEY, next); } catch (_) {}
      applyTheme();
      syncLoginThemeBtn(themeBtn);
    },
  });
  syncLoginThemeBtn(themeBtn);
  clear(root());
  root().append(
    themeBtn,
    el('main', { class: 'k-login-card' },
      el('div', { class: 'k-login-head' },
        el('h1', { class: 'k-login-title', text: 'AI Gateway' })
      ),
      el('p', { class: 'k-login-sub', text: 'Control Plane & Studio' }),
      form
    ),
    el('footer', { class: 'k-login-footer', text: 'KπX' })
  );
  setTimeout(() => pass.focus(), 30);
}

// ------------------------------------------------------------------- shell

function syncSidebar() {
  syncDrawerTop();
  const shell = document.querySelector('.shell');
  if (!shell) return;
  const drawer = window.innerWidth <= 1024;
  shell.classList.toggle('sidebar-collapsed', !drawer && state.sidebarCollapsed);
  shell.classList.toggle('sidebar-open', drawer && state.sidebarOpen);
  if (state.sidebarBackdrop) state.sidebarBackdrop.classList.toggle('show', drawer && state.sidebarOpen);
  if (state.sidebarToggle) {
    const expanded = drawer ? state.sidebarOpen : !state.sidebarCollapsed;
    state.sidebarToggle.setAttribute('aria-expanded', String(expanded));
    state.sidebarToggle.setAttribute('aria-label', expanded ? 'Collapse navigation sidebar' : 'Expand navigation sidebar');
    state.sidebarToggle.title = expanded ? 'Hide sidebar' : 'Show sidebar';
  }
  const nav = document.getElementById('admin-sidebar');
  if (nav) nav.setAttribute('aria-hidden', String(drawer && !state.sidebarOpen));
}

function toggleSidebar() {
  if (window.innerWidth <= 1024) state.sidebarOpen = !state.sidebarOpen;
  else {
    state.sidebarCollapsed = !state.sidebarCollapsed;
    saveBool(SIDEBAR_KEY, state.sidebarCollapsed);
  }
  syncSidebar();
  if (state.sidebarToggle) state.sidebarToggle.focus();
}

function closeSidebarDrawer() {
  if (!state.sidebarOpen) return;
  state.sidebarOpen = false;
  syncSidebar();
  if (state.sidebarToggle) state.sidebarToggle.focus();
}

function renderShell() {
  document.body.classList.remove('k-login-active');
  clear(root());
  const nav = el('div', {}, el('div', { class: 'nav-section', text: 'Navigation' }));
  for (const tab of TABS) {
    nav.append(el('button', {
      class: `nav-item ${state.tab === tab.id ? 'active' : ''}`.trim(),
      type: 'button',
      dataset: { tab: tab.id },
      onclick: () => {
        state.tab = tab.id;
        state.sidebarOpen = false;
        renderShell();
        renderTab();
      },
    }, tab.label, el('span', { class: 'nav-count', text: tab.id === 'overview' ? 'LIVE' : '' })));
  }

  const sidebarToggle = el('button', {
    class: 'topbar-toggle', type: 'button',
    'aria-controls': 'admin-sidebar', 'aria-expanded': 'true',
    'aria-label': 'Collapse navigation sidebar',
    onclick: toggleSidebar,
  }, '☰', el('span', { text: 'Nav' }));
  state.sidebarToggle = sidebarToggle;

  const sidebarBackdrop = el('div', {
    class: 'sidebar-backdrop', 'aria-hidden': 'true',
    onclick: closeSidebarDrawer,
  });
  state.sidebarBackdrop = sidebarBackdrop;

  const liveGlyph = el('span', { class: 'st st-muted', text: '○ CONNECTING' });
  const clock = el('span', { class: 'muted', text: '' });
  if (state.clockTimer) clearInterval(state.clockTimer);
  state.clockTimer = setInterval(() => {
    clock.textContent = new Date().toLocaleTimeString('en-GB', { hour12: false }) + ' UTC';
  }, 1000);
  clock.textContent = new Date().toLocaleTimeString('en-GB', { hour12: false }) + ' UTC';

  root().append(
    el('div', { class: 'shell' },
      el('div', { class: 'topbar' },
        el('div', { class: 'topbar-left' },
          sidebarToggle,
          el('div', { class: 'brand' },
            el('span', { class: 'brand-mark' }, logoNode(),
              el('img', { src: '/static/logo.png', alt: '', hidden: true })
            ),
            el('div', { class: 'brand-name', text: 'AI Gateway' }),
          )
        ),
        el('div', { class: 'topbar-right' },
          themeToggle(),
          liveGlyph,
          clock,
          el('button', {
            class: 'btn btn-xs btn-accent', type: 'button', text: '⚡ Quick Test',
            onclick: () => quickTestModal().catch((e) => toast(e.message, 'err')),
          }),
          el('button', {
            class: 'btn btn-xs', type: 'button', text: 'Sign out',
            onclick: async () => {
              try { await api('/api/admin/logout', { method: 'POST' }); } catch (_) { /* ignore */ }
              disconnectStream();
              state.streamConnected = false;
              renderLogin('');
            },
          })
        )
      ),
      el('nav', { class: 'sidebar', id: 'admin-sidebar' },
        nav,
      ),
      el('main', { class: 'main', id: 'main-content' }),
      sidebarBackdrop
    )
  );
  state.liveGlyph = liveGlyph;
  syncSidebar();
  renderTab();
}

function setLive(connected) {
  state.streamConnected = connected;
  if (state.liveGlyph) {
    state.liveGlyph.className = `st ${connected ? 'st-ok' : 'st-warn'}`;
    state.liveGlyph.textContent = connected ? '● LIVE' : '▲ RECONNECTING';
  }
}

function main() {
  return document.getElementById('main-content');
}

function pageHead(title, ...actions) {
  return el('div', { class: 'page-head' },
    el('div', {}, el('h1', { class: 'page-title', text: title })),
    el('div', { class: 'btn-row' }, actions)
  );
}

function panel(title, body, ...headActions) {
  return el('section', { class: 'panel' },
    el('div', { class: 'panel-head' },
      el('div', { class: 'panel-title', text: title }),
      el('div', { class: 'btn-row' }, headActions)
    ),
    body
  );
}

function makeTable(headers, rows, emptyText = 'NO DATA', stack = true) {
  const head = el('tr', {}, headers.map((h) => el('th', { text: h })));
  for (const row of rows) {
    if (row instanceof HTMLElement) {
      let i = 0;
      for (const cell of row.children) {
        if (cell instanceof HTMLTableCellElement && !cell.hasAttribute('colspan')) {
          if (!cell.dataset.label && headers[i]) cell.dataset.label = headers[i];
          i += 1;
        }
      }
    }
  }
  const body = el('tbody', {}, rows.length
    ? rows
    : el('tr', { class: 'empty-row' }, el('td', { colspan: headers.length, text: emptyText })));
  return el('div', { class: `table-wrap${stack ? ' stack-mobile' : ''}` }, el('table', {}, el('thead', {}, head), body));
}

// ---------------------------------------------------------------- overview

function renderTab() {
  if (!state.authenticated) return;
  if (state.studioApp && state.tab !== 'studio') {
    state.studioApp.destroy();
    state.studioApp = null;
  }
  const m = main();
  if (m) m.style.padding = state.tab === 'studio' ? '0' : '';
  if (state.tab === 'overview') renderOverview();
  else if (state.tab === 'studio') renderStudio();
  else if (state.tab === 'access') renderAccess();
  else if (state.tab === 'backends') renderBackends();
  else if (state.tab === 'logs') renderLogs();
}

// ------------------------------------------------------------------- studio tab

async function renderStudio() {
  const m = main();
  clear(m);
  const host = el('div', { id: 'admin-studio-mount' },
    el('div', { class: 'mono muted', style: 'padding:24px', text: 'Loading Studio…' }));
  m.append(host);
  try {
    const mod = await import('/static/studio.js');
    if (state.tab !== 'studio') return;
    const target = document.getElementById('admin-studio-mount');
    if (!target) return;
    clear(target);
    state.studioApp = mod.mountStudio(target, { mode: 'admin', csrf: state.csrf });
  } catch (err) {
    toast('Studio failed to load: ' + err.message, 'err');
  }
}

function kpiGrid(m = state.metrics) {
  const items = [
    ['Requests · 24h', num(m.requests), 'ALL PROXY CALLS'],
    ['Errors · 24h', num(m.errors), 'STATUS ≥ 400'],
    ['Avg latency', `${Number(m.avg_latency_ms || 0).toFixed(1)} ms`, '24H WINDOW'],
    ['In-flight', num(state.inflight.length), 'ACTIVE STREAMS'],
    ['Active tokens', num(m.active_tokens), `OF ${num(m.total_tokens)} TOTAL`],
    ['Active users', num(m.active_users), `OF ${num(m.total_users)} TOTAL`],
  ];
  return el('div', { class: 'kpi-grid' }, items.map(([label, value, sub]) =>
    el('div', { class: 'kpi' },
      el('div', { class: 'kpi-label', text: label }),
      el('div', { class: 'kpi-value', text: value }),
      el('div', { class: 'kpi-sub', text: sub })
    )
  ));
}

function renderOverview() {
  const m = main();
  clear(m);
  m.append(
    pageHead('Overview',
      el('button', { class: 'btn btn-xs', type: 'button', text: '↻ Refresh', onclick: () => refreshOverview().catch((e) => toast(e.message, 'err')) })
    ),
    el('div', { id: 'overview-kpis' }, kpiGrid())
  );

  const inflightBody = el('div', { class: 'panel-body flush', id: 'inflight-body' });
  const healthBody = el('div', { class: 'panel-body', id: 'health-body' });
  const feedBody = el('div', { class: 'panel-body flush', id: 'feed-body' });
  m.append(
    panel('In-Flight Requests', inflightBody),
    panel('Backend Health', healthBody),
    panel('Live Request Feed', feedBody)
  );
  renderInflight();
  renderHealth();
  renderFeed();
  refreshOverview().catch((e) => toast(e.message, 'err'));
}

function renderInflight() {
  const host = document.getElementById('inflight-body');
  if (!host) return;
  const rows = state.inflight.map((r) => el('tr', {},
    el('td', { class: 'mono faint', text: shortTime(r.started_ts) }),
    el('td', { class: 'mono', text: r.user_name || '-' }),
    el('td', { class: 'mono muted', text: r.token_prefix || '-' }),
    el('td', { class: 'mono', text: r.backend || '-' }),
    el('td', { class: 'mono muted truncate', text: r.model || '-' }),
    el('td', { class: 'mono truncate', text: `${r.method || ''} ${shortPath(r.path)}` })
  ));
  clear(host);
  host.append(makeTable(['Started', 'User', 'Token', 'Backend', 'Model', 'Request'], rows, 'NO IN-FLIGHT REQUESTS'));
}

function renderHealth() {
  const host = document.getElementById('health-body');
  if (!host) return;
  clear(host);
  if (!state.backends.length) {
    host.append(el('div', { class: 'mono faint', text: 'No backends configured.' }));
    return;
  }
  host.append(el('div', { class: 'health-grid' }, state.backends.map((b) => {
    const ups = Array.isArray(b.upstreams) ? b.upstreams : [];
    const total = b.upstreams_count || ups.length;
    const healthy = b.healthy_upstreams || 0;
    const scope = b.scope || b.name;
    const head = el('div', { class: 'health-head' },
      el('div', { class: 'health-name', text: b.name }),
      scope !== b.name ? badge(`SCOPE: ${scope}`, 'accent') : null,
      total > 1
        ? badge(`${healthy}/${total} UP`, b.degraded ? 'warn' : b.status === 'up' ? 'ok' : 'err')
        : statusBadge(b.status)
    );
    const rows = ups.length
      ? el('div', { class: 'upstream-list' }, ups.map((u) =>
          el('div', { class: 'upstream-row', title: u.url || '' },
            el('span', { class: `dot dot-${u.status || 'unknown'}` }),
            el('span', { class: 'mono truncate', text: u.url || 'upstream' }),
            el('span', { class: 'mono faint', text: u.latency_ms != null ? `${u.latency_ms} ms` : (u.error || '-') })
          )
        ))
      : el('div', { class: 'health-meta', text: 'no upstream configured' });
    return el('div', { class: `health-card ${b.degraded ? 'health-degraded' : ''}` },
      head,
      el('div', { class: 'health-row' },
        b.status === 'up' ? st('UP', 'ok') : b.status === 'down' ? st('DOWN', 'err') : st('DISABLED', 'muted'),
        b.latency_ms != null
          ? el('span', { class: 'mono faint', text: `${b.latency_ms} ms · ${b.health_path || '/health'}` })
          : el('span', { class: 'mono faint', text: `probe: ${b.health_path || '/health'}` })
      ),
      rows
    );
  })));
}

function renderFeed() {
  const host = document.getElementById('feed-body');
  if (!host) return;
  const rows = state.feed.slice(0, 50).map((r) => el('tr', {},
    el('td', { class: 'mono faint', text: shortTime(r.ts) }),
    el('td', {}, statusGlyph(r.status)),
    el('td', { class: 'mono', text: r.method || '-' }),
    el('td', { class: 'mono', text: r.backend || '-' }),
    el('td', { class: 'mono muted truncate', text: r.model || '-' }),
    el('td', { class: 'mono', text: r.user_name || '-' }),
    el('td', { class: 'mono', text: `${Number(r.latency_ms || 0).toFixed(1)} ms` }),
    el('td', { class: 'mono truncate', text: r.error || shortPath(r.path) })
  ));
  clear(host);
  host.append(makeTable(['Time', 'Status', 'Method', 'Backend', 'Model', 'User', 'Latency', 'Detail'], rows, 'WAITING FOR REQUESTS…'));
}

async function refreshOverview() {
  const data = await api('/api/admin/overview');
  state.metrics = data.metrics || state.metrics;
  state.inflight = data.inflight || [];
  state.backends = data.backends || [];
  if (!state.feed.length && Array.isArray(data.recent)) state.feed = data.recent;
  const k = document.getElementById('overview-kpis');
  if (k) k.replaceChildren(kpiGrid());
  renderInflight();
  renderHealth();
  renderFeed();
}

// ---------------------------------------------------------- users & tokens

function renderAccess() {
  const m = main();
  clear(m);
  m.append(
    pageHead('Users & Tokens',
      el('button', { class: 'btn btn-xs', type: 'button', text: '+ New User', onclick: () => userModal() }),
      el('button', { class: 'btn btn-primary btn-xs', type: 'button', text: '+ New Token', onclick: () => tokenModal() })
    ),
    el('div', { id: 'users-panel' }),
    el('div', { id: 'tokens-panel' })
  );
  loadAccess().catch((e) => toast(e.message, 'err'));
}

async function loadAccess() {
  const [u, t] = await Promise.all([api('/api/admin/users'), api('/api/admin/tokens')]);
  state.users = u.items || [];
  state.tokens = t.items || [];
  renderUsers();
  renderTokens();
}

function openLogsFor({ user = '', tokenPrefix = '' } = {}) {
  state.logFilters = { user, tokenPrefix, backend: '', status: '', search: '' };
  setTab('logs');
}

function toLocalDatetimeInput(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

function renderUsers() {
  const host = document.getElementById('users-panel');
  if (!host) return;
  const rows = state.users.map((u) => el('tr', {},
    el('td', { class: 'mono faint', text: String(u.id) }),
    el('td', { class: 'mono', text: u.name }),
    el('td', { class: 'mono muted truncate', text: u.note || '-' }),
    el('td', {}, u.status === 'active' ? st('ACTIVE', 'ok') : st('BLOCKED', 'err')),
    el('td', { class: 'mono muted', text: [u.rpm_limit ? `rpm:${u.rpm_limit}` : '', u.burst_limit ? `burst:${u.burst_limit}` : '', u.concurrency_limit ? `conc:${u.concurrency_limit}` : ''].filter(Boolean).join(' ') || 'default' }),
    el('td', { class: 'mono', text: `${u.active_token_count || 0} / ${u.token_count || 0}` }),
    el('td', { class: 'mono faint', text: shortDateTime(u.created_at) }),
    el('td', { class: 'btn-row' },
      el('button', {
        class: 'btn btn-primary btn-xs', type: 'button', text: '+ Token',
        onclick: () => tokenModal({ userId: u.id }),
      }),
      el('button', {
        class: 'btn btn-xs', type: 'button', text: 'Edit',
        onclick: () => userModal(u),
      }),
      el('button', {
        class: 'btn btn-xs', type: 'button', text: 'Logs',
        onclick: () => openLogsFor({ user: u.name }),
      }),
      el('button', {
        class: `btn btn-xs ${u.status === 'active' ? 'btn-warn' : ''}`.trim(), type: 'button',
        text: u.status === 'active' ? 'Block' : 'Unblock',
        onclick: async () => {
          try {
            await api(`/api/admin/users/${u.id}/status`, { method: 'POST', body: { status: u.status === 'active' ? 'blocked' : 'active' } });
            toast('User status updated'); await loadAccess();
          } catch (e) { toast(e.message, 'err'); }
        },
      }),
      el('button', {
        class: 'btn btn-xs btn-danger', type: 'button', text: 'Delete',
        onclick: () => confirmDelete(`Delete user "${u.name}" and all their tokens?`, `/api/admin/users/${u.id}`, loadAccess),
      })
    )
  ));
  clear(host);
  host.append(panel(`Users (${state.users.length})`, el('div', { class: 'panel-body flush' },
    makeTable(['ID', 'Name', 'Note', 'Status', 'Limits', 'Tokens', 'Created', 'Actions'], rows, 'NO USERS - CREATE ONE TO ISSUE TOKENS')
  )));
}

function renderTokens() {
  const host = document.getElementById('tokens-panel');
  if (!host) return;
  const rows = state.tokens.map((t) => el('tr', {},
    el('td', { class: 'mono faint', text: String(t.id) }),
    el('td', { class: 'mono', text: t.label }),
    el('td', { class: 'mono', text: t.user_name || `#${t.user_id}` }),
    el('td', { class: 'mono muted', text: t.prefix + '…' }),
    el('td', { class: 'mono truncate', text: (t.scopes || []).join(', ') }),
    el('td', { class: 'mono muted truncate', text: (t.allowed_models || []).join(', ') || '*' }),
    el('td', { class: 'mono', text: `${t.rpm_override || 'default'} / ${t.burst_override || 'default'}` }),
    el('td', { class: 'mono', text: num(t.request_count) }),
    el('td', { class: 'mono faint', text: shortDateTime(t.last_used_at) }),
    el('td', { class: 'mono faint', text: shortDateTime(t.expires_at) }),
    el('td', {}, t.status === 'active' ? st('ACTIVE', 'ok') : t.status === 'blocked' ? st('BLOCKED', 'warn') : st('REVOKED', 'err')),
    el('td', { class: 'btn-row' },
      el('button', {
        class: 'btn btn-xs', type: 'button', text: 'Edit',
        onclick: () => tokenModal({ editToken: t }),
      }),
      el('button', {
        class: 'btn btn-xs', type: 'button', text: 'Logs',
        onclick: () => openLogsFor({ tokenPrefix: t.prefix }),
      }),
      t.status !== 'revoked' ? el('button', {
        class: 'btn btn-xs', type: 'button', text: 'Rotate',
        onclick: () => confirmRotate(t),
      }) : null,
      t.status !== 'blocked' ? el('button', {
        class: 'btn btn-xs btn-warn', type: 'button', text: 'Block',
        onclick: async () => {
          try { await api(`/api/admin/tokens/${t.id}/status`, { method: 'POST', body: { status: 'blocked' } }); toast('Token blocked'); await loadAccess(); }
          catch (e) { toast(e.message, 'err'); }
        },
      }) : el('button', {
        class: 'btn btn-xs', type: 'button', text: 'Unblock',
        onclick: async () => {
          try { await api(`/api/admin/tokens/${t.id}/status`, { method: 'POST', body: { status: 'active' } }); toast('Token unblocked'); await loadAccess(); }
          catch (e) { toast(e.message, 'err'); }
        },
      }),
      t.status !== 'revoked' ? el('button', {
        class: 'btn btn-xs btn-warn', type: 'button', text: 'Revoke',
        onclick: async () => {
          try { await api(`/api/admin/tokens/${t.id}/status`, { method: 'POST', body: { status: 'revoked' } }); toast('Token revoked'); await loadAccess(); }
          catch (e) { toast(e.message, 'err'); }
        },
      }) : null,
      el('button', {
        class: 'btn btn-xs btn-danger', type: 'button', text: 'Delete',
        onclick: () => confirmDelete(`Delete token "${t.label}" permanently?`, `/api/admin/tokens/${t.id}`, loadAccess),
      })
    )
  ));
  clear(host);
  host.append(panel(`Tokens (${state.tokens.length})`, el('div', { class: 'panel-body flush' },
    makeTable(['ID', 'Label', 'User', 'Prefix', 'Scopes', 'Models', 'RPM/Burst', 'Reqs', 'Last used', 'Expires', 'Status', 'Actions'], rows, 'NO TOKENS - PLAINTEXT IS SHOWN ONLY ONCE AT CREATION')
  )));
}

function confirmRotate(t) {
  modal('Rotate access token', () => el('div', {
    class: 'alert alert-warn',
    text: `Revoke "${t.label}" (${t.prefix}…) and issue a brand-new token with the exact same scopes, allowed models, limits and expiry?`,
  }), (close) => el('div', { class: 'btn-row' },
    el('button', { class: 'btn btn-xs', type: 'button', text: 'Cancel', onclick: close }),
    el('button', {
      class: 'btn btn-primary btn-xs', type: 'button', text: 'Rotate now',
      onclick: async () => {
        try {
          const res = await api(`/api/admin/tokens/${t.id}/rotate`, { method: 'POST' });
          close();
          await loadAccess();
          revealToken(res.token, res.label);
        } catch (e) { toast(e.message, 'err'); }
      },
    })
  ));
}

function confirmDelete(message, path, onDone) {
  modal('Confirm deletion', () => el('div', { class: 'alert alert-warn', text: message }),
    (close) => el('div', { class: 'btn-row' },
      el('button', { class: 'btn btn-xs', type: 'button', text: 'Cancel', onclick: close }),
      el('button', {
        class: 'btn btn-xs btn-danger', type: 'button', text: 'Delete',
        onclick: async () => {
          try { await api(path, { method: 'DELETE' }); toast('Deleted'); close(); await onDone(); }
          catch (e) { toast(e.message, 'err'); }
        },
      })
    )
  );
}

function userModal(existing = null) {
  const isEdit = Boolean(existing);
  const name = input({ placeholder: 'service-name', required: true, value: existing ? existing.name : '' });
  if (isEdit) name.disabled = true;
  const note = input({ placeholder: 'optional description', value: existing ? (existing.note || '') : '' });
  const rpm = input({ type: 'number', min: '0', placeholder: 'default', value: existing && existing.rpm_limit != null ? String(existing.rpm_limit) : '' });
  const burst = input({ type: 'number', min: '0', placeholder: 'default', value: existing && existing.burst_limit != null ? String(existing.burst_limit) : '' });
  const conc = input({ type: 'number', min: '0', placeholder: 'default', value: existing && existing.concurrency_limit != null ? String(existing.concurrency_limit) : '' });
  const submit = el('button', { class: 'btn btn-primary btn-xs', type: 'submit', form: 'user-form', text: isEdit ? 'Save changes' : 'Create user' });
  const close = modal(isEdit ? `Edit user · ${existing.name}` : 'New user', () => el('form', {
    id: 'user-form',
    onsubmit: submitForm(async () => {
      submit.disabled = true;
      try {
        if (isEdit) {
          await api(`/api/admin/users/${existing.id}`, {
            method: 'PUT',
            body: {
              note: note.value.trim(),
              rpm_limit: rpm.value || null,
              burst_limit: burst.value || null,
              concurrency_limit: conc.value || null,
            },
          });
          toast('User updated');
        } else {
          await api('/api/admin/users', {
            method: 'POST',
            body: {
              name: name.value.trim(), note: note.value.trim(),
              rpm_limit: rpm.value || null, burst_limit: burst.value || null,
              concurrency_limit: conc.value || null,
            },
          });
          toast('User created');
        }
        close(); await loadAccess();
      } finally { submit.disabled = false; }
    }),
  },
    field('Name', name),
    field('Note', note),
    el('div', { class: 'form-grid' },
      field('User RPM limit', rpm),
      field('User burst limit', burst),
      field('User concurrency limit', conc)
    ),
    el('div', { class: 'field-hint', text: 'Leave limits empty to inherit gateway defaults.' })
  ), (dismiss) => el('div', { class: 'btn-row' },
    el('button', { class: 'btn btn-xs', type: 'button', text: 'Cancel', onclick: dismiss }),
    submit
  ));
}

function tokenModal({ userId = null, editToken = null } = {}) {
  const isEdit = Boolean(editToken);
  if (!isEdit && !state.users.length) {
    toast('Create a user before issuing tokens', 'warn');
    return;
  }

  const userSel = el('select', {}, state.users.map((u) =>
    el('option', {
      value: String(u.id),
      selected: (isEdit ? editToken.user_id : userId) === u.id,
      text: `${u.name} (#${u.id})${u.status !== 'active' ? ' - ' + u.status : ''}`,
    })
  ));
  if (isEdit) userSel.disabled = true;
  const label = input({ placeholder: 'e.g. local-agent', required: true, value: isEdit ? editToken.label : '' });
  const rpm = input({ type: 'number', min: '0', placeholder: 'default', value: isEdit && editToken.rpm_override != null ? String(editToken.rpm_override) : '' });
  const burst = input({ type: 'number', min: '0', placeholder: 'default', value: isEdit && editToken.burst_override != null ? String(editToken.burst_override) : '' });
  const expires = input({ type: 'datetime-local', value: isEdit ? toLocalDatetimeInput(editToken.expires_at) : '' });

  const existingScopes = isEdit ? (editToken.scopes || []) : [];
  let allScopes = !isEdit || existingScopes.includes('*') || !existingScopes.length;
  const selectedScopes = new Set(allScopes ? [] : existingScopes);
  const existingModels = isEdit ? (editToken.allowed_models || []) : [];
  let anyModel = !isEdit || !existingModels.length || existingModels.includes('*');
  const selectedModels = new Set(anyModel ? [] : existingModels);

  const search = input({ placeholder: 'Filter backends or models…' });
  const scopeHost = el('div', { class: 'chip-groups' });
  const modelHost = el('div', { class: 'chip-groups' });
  const catalogMeta = el('div', { class: 'field-hint' });

  function chip(text, cb, extraClass = '') {
    return el('label', { class: `chip ${cb.checked ? 'is-selected' : ''} ${extraClass}`.trim() },
      cb, el('span', { class: 'mono truncate', text: String(text) })
    );
  }

  function backends() {
    return (state.catalog && state.catalog.backends) || [];
  }

  function renderScopes() {
    clear(scopeHost);
    const q = search.value.trim().toLowerCase();
    const allCb = el('input', { type: 'checkbox', checked: allScopes, onchange: () => {
      allScopes = allCb.checked;
      if (allScopes) selectedScopes.clear();
      renderScopes();
    }});
    scopeHost.append(el('div', { class: 'chip-all' }, chip('All (*)', allCb)));

    const list = backends().filter((b) => !q || b.name.toLowerCase().includes(q));
    if (!list.length) {
      scopeHost.append(el('div', { class: 'chip-empty', text: q ? 'No matching backends.' : 'No backends in catalog.' }));
      return;
    }
    scopeHost.append(el('div', { class: 'chip-group-list' }, list.map((b) => {
      const checked = selectedScopes.has(b.name);
      const cb = el('input', { type: 'checkbox', checked, onchange: () => {
        if (cb.checked) { selectedScopes.add(b.name); allScopes = false; }
        else selectedScopes.delete(b.name);
        if (!selectedScopes.size) allScopes = true;
        renderScopes();
      }});
      return el('div', { class: 'chip-group' },
        el('div', { class: 'chip-group-head' },
          chip(b.name, cb),
          statusBadge(b.status),
          (b.upstreams && b.upstreams.length > 1) ? badge(`${b.upstreams.length} NODES`, 'accent') : null
        )
      );
    })));
  }

  function renderModels() {
    clear(modelHost);
    const q = search.value.trim().toLowerCase();
    const anyCb = el('input', { type: 'checkbox', checked: anyModel, onchange: () => {
      anyModel = anyCb.checked;
      if (anyModel) selectedModels.clear();
      renderModels();
    }});
    modelHost.append(el('div', { class: 'chip-all' }, chip('Any model (*)', anyCb)));

    let shown = 0;
    for (const b of backends()) {
      const items = (b.items || []).filter((it) =>
        !q || String(it).toLowerCase().includes(q) || b.name.toLowerCase().includes(q)
      );
      if (!items.length) continue;
      shown += items.length;
      modelHost.append(el('div', { class: 'chip-group' },
        el('div', { class: 'chip-group-head' },
          el('span', { class: 'mono', text: b.name }),
          badge(`${b.kind === 'capabilities' ? 'CAPABILITIES' : 'MODELS'} · ${items.length}`, 'muted'),
          b.catalog_error ? badge('DISCOVERY ERROR', 'warn') : null
        ),
        el('div', { class: 'chip-list' }, items.map((it) => {
          const cb = el('input', { type: 'checkbox', checked: selectedModels.has(it), onchange: () => {
            if (cb.checked) { selectedModels.add(it); anyModel = false; }
            else selectedModels.delete(it);
            if (!selectedModels.size) anyModel = true;
            renderModels();
          }});
          return chip(it, cb);
        }))
      ));
    }
    if (!shown) {
      modelHost.append(el('div', { class: 'chip-empty',
        text: q ? 'No matching models or capabilities.' : 'No models discovered - click Refresh catalog.'
      }));
    }
  }

  function updateMeta() {
    const b = backends();
    const nItems = b.reduce((acc, x) => acc + (x.items || []).length, 0);
    catalogMeta.textContent = `${b.length} backends · ${nItems} discovered models/capabilities · cached=${state.catalog ? state.catalog.cached : false}`;
  }

  const refreshBtn = el('button', {
    class: 'btn btn-xs', type: 'button', text: '↻ Refresh catalog',
    onclick: async () => {
      refreshBtn.disabled = true;
      try {
        await loadCatalog(true);
        renderScopes(); renderModels(); updateMeta();
        toast('Catalog refreshed');
      } catch (e) { toast(e.message, 'err'); }
      finally { refreshBtn.disabled = false; }
    },
  });
  search.addEventListener('input', () => { renderScopes(); renderModels(); });
  renderScopes();
  renderModels();
  updateMeta();

  // Open modal immediately (0 ms) using cached catalog, refresh asynchronously in background.
  const catalogAge = state.catalogFetchedAt ? (Date.now() - state.catalogFetchedAt) : Infinity;
  if (!state.catalog || catalogAge > 30000) {
    loadCatalog().then(() => {
      state.catalogFetchedAt = Date.now();
      renderScopes();
      renderModels();
      updateMeta();
    }).catch((e) => {
      catalogMeta.textContent = 'Catalog refresh warning: ' + e.message;
    });
  }

  const formId = 'token-form';
  const submitBtn = el('button', {
    class: 'btn btn-primary btn-xs', type: 'submit', form: formId, text: isEdit ? 'Save changes' : 'Generate token',
  });

  modal(isEdit ? `Edit token · ${editToken.label}` : 'New access token', (close) => el('form', {
    id: formId,
    onsubmit: submitForm(async () => {
      submitBtn.disabled = true;
      const expVal = expires.value ? new Date(expires.value).toISOString() : null;
      try {
        if (isEdit) {
          await api(`/api/admin/tokens/${editToken.id}`, {
            method: 'PUT',
            body: {
              label: label.value.trim(),
              scopes: allScopes ? ['*'] : Array.from(selectedScopes),
              allowed_models: anyModel ? [] : Array.from(selectedModels),
              rpm_override: rpm.value || null,
              burst_override: burst.value || null,
              expires_at: expVal,
            },
          });
          toast('Token updated');
          close();
          await loadAccess();
        } else {
          const res = await api('/api/admin/tokens', {
            method: 'POST',
            body: {
              user_id: Number(userSel.value),
              label: label.value.trim(),
              scopes: allScopes ? ['*'] : Array.from(selectedScopes),
              allowed_models: anyModel ? [] : Array.from(selectedModels),
              rpm_override: rpm.value || null,
              burst_override: burst.value || null,
              expires_at: expVal,
            },
          });
          close();
          await loadAccess();
          revealToken(res.token, res.label);
        }
      } finally { submitBtn.disabled = false; }
    }),
  },
    el('div', { class: 'form-grid' }, field('User', userSel), field('Label', label)),
    el('div', { class: 'catalog-toolbar' },
      el('div', { class: 'catalog-search' }, search),
      refreshBtn
    ),
    catalogMeta,
    field('Backend scopes', scopeHost, 'Pick backends from the live catalog, or toggle All (*).'),
    field('Allowed models / capabilities', modelHost, 'Pick discovered model IDs or capabilities, or toggle Any model (*).'),
    el('div', { class: 'form-grid' },
      field('RPM override', rpm), field('Burst override', burst), field('Expires at (local)', expires)
    )
  ), () => el('div', { class: 'btn-row' }, submitBtn), true);
}

function revealToken(token, label) {
  const studioUrl = `${location.origin}/studio`;
  const shareKit = [
    `AI Gateway Studio: ${studioUrl}`,
    `Bearer token (${label}): ${token}`,
    `Example API call:`,
    `curl -s "${location.origin}/services" -H "Authorization: Bearer ${token}"`,
  ].join('\n');
  const code = el('pre', { class: 'term', text: token });
  const copy = el('button', { class: 'btn btn-primary btn-xs', type: 'button', text: 'Copy token',
    onclick: async () => {
      try { await navigator.clipboard.writeText(token); toast('Token copied to clipboard'); }
      catch (_) { toast('Clipboard unavailable - select and copy manually', 'warn'); }
    },
  });
  const copyKit = el('button', { class: 'btn btn-xs', type: 'button', text: 'Copy Studio + API kit',
    onclick: async () => {
      try { await navigator.clipboard.writeText(shareKit); toast('Studio link + token kit copied'); }
      catch (_) { toast('Clipboard unavailable', 'warn'); }
    },
  });
  modal('One-time token reveal', () => el('div', {},
    el('div', { class: 'alert alert-warn', text: `Shown ONCE for "${label}". Store it in your vault now - it cannot be retrieved later.` }),
    code,
    el('div', { class: 'field-hint', style: 'margin-top:8px' },
      el('span', { text: 'Standalone Studio URL for this user: ' }),
      el('a', { href: studioUrl, target: '_blank', rel: 'noopener noreferrer', class: 'mono', text: studioUrl })
    ),
    el('div', { class: 'field-hint', text: 'Only the SHA-256 hash and a short prefix are persisted.' })
  ), (close) => el('div', { class: 'btn-row' }, copy, copyKit,
    el('button', { class: 'btn btn-xs', type: 'button', text: 'Done', onclick: close })
  ));
}

// ------------------------------------------------------------- quick test

function renderQuickResult(code, latency, preview, upstreamIndex = null, failovers = null) {
  const host = document.getElementById('quick-result');
  if (!host) return;
  clear(host);
  const meta = el('div', { class: 'quick-meta' },
    statusGlyph(code || 0),
    el('span', { class: 'mono muted', text: `${latency} ms` }),
    upstreamIndex != null ? badge(`UPSTREAM #${upstreamIndex}`, 'accent') : null,
    failovers != null ? badge(`FAILOVER ${failovers}`, 'warn') : null
  );
  host.append(meta, el('pre', { class: 'term quick-pre', text: preview || '(empty response)' }));
}

async function quickTestModal() {
  try { await loadCatalog(); } catch (e) { toast('Catalog unavailable: ' + e.message, 'warn'); }
  let backends = (state.catalog && state.catalog.backends) || [];
  const backendSel = el('select', {}, backends.map((b) =>
    el('option', { value: b.name, text: `${b.name} · ${String(b.status).toUpperCase()}` })
  ));
  const modelSel = el('select', {});
  const tokenIn = input({ type: 'password', placeholder: 'sk-ai-… (paste token)', autocomplete: 'off' });
  const promptIn = el('textarea', { rows: '3' });
  promptIn.value = 'Reply with the single word: pong';
  const runBtn = el('button', { class: 'btn btn-primary btn-xs', type: 'submit', text: '▶ Send test request' });
  const refreshBtn = el('button', {
    class: 'btn btn-xs', type: 'button', text: '↻ Refresh catalog',
    onclick: async () => {
      refreshBtn.disabled = true;
      try {
        await loadCatalog(true);
        const current = backendSel.value;
        backends = (state.catalog && state.catalog.backends) || [];
        clear(backendSel);
        for (const b of backends) {
          backendSel.append(el('option', { value: b.name, text: `${b.name} · ${String(b.status).toUpperCase()}` }));
        }
        if (current && backends.some((b) => b.name === current)) backendSel.value = current;
        renderModels();
        toast('Catalog refreshed');
      } catch (e) { toast(e.message, 'err'); }
      finally { refreshBtn.disabled = false; }
    },
  });

  function selectedBackend() {
    return backends.find((b) => b.name === backendSel.value) || null;
  }

  const targetHint = el('div', { class: 'field-hint' });

  function renderModels() {
    const b = selectedBackend();
    const items = (b && b.items) || [];
    clear(modelSel);
    modelSel.append(el('option', { value: '', text: items.length ? 'auto (first available)' : 'no model / omit' }));
    for (const it of items) modelSel.append(el('option', { value: it, text: it }));
    targetHint.textContent = b
      ? `POST /${b.name}${b.test_path || '/v1/chat/completions'} · health: ${b.health_path || '/health'} · scope: ${b.scope || b.name}${b.rate_limit_rpm ? ` · limit: ${b.rate_limit_rpm} rpm` : ''}`
      : '';
  }
  backendSel.addEventListener('change', renderModels);
  renderModels();

  const form = el('form', {
    onsubmit: submitForm(async () => {
      const b = selectedBackend();
      if (!b) throw new Error('Select a backend');
      const raw = tokenIn.value.trim();
      if (!raw) throw new Error('Paste an API token to test');
      const items = b.items || [];
      const model = modelSel.value || (items[0] || '');
      const path = '/' + b.name + (b.test_path || '/v1/chat/completions');
      const body = {
        messages: [{ role: 'user', content: promptIn.value.trim() || 'ping' }],
        stream: false,
      };
      if (model) body.model = model;
      runBtn.disabled = true;
      const host = document.getElementById('quick-result');
      if (host) {
        clear(host);
        host.append(el('div', { class: 'mono faint', text: `POST ${path} …` }));
      }
      const t0 = performance.now();
      try {
        const resp = await fetch(path, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + raw },
          credentials: 'same-origin',
          body: JSON.stringify(body),
        });
        const latency = (performance.now() - t0).toFixed(1);
        const preview = (await resp.text()).slice(0, 4000);
        renderQuickResult(resp.status, latency, preview,
          resp.headers.get('x-gateway-upstream'), resp.headers.get('x-gateway-failover'));
      } catch (err) {
        renderQuickResult(0, (performance.now() - t0).toFixed(1), 'Network error: ' + err.message);
      } finally { runBtn.disabled = false; }
    }),
  },
    el('div', { class: 'form-grid' }, field('Backend', backendSel), field('Model / capability', modelSel)),
    targetHint,
    field('API token', tokenIn, 'Paste a token created in Users & Tokens; it is used only for this request.'),
    field('Test prompt', promptIn),
    el('div', { class: 'btn-row' }, runBtn),
    el('div', { id: 'quick-result', class: 'quick-result' })
  );

  modal('Quick Test', () => el('div', {},
    el('div', { class: 'alert', text: 'Sends a live authenticated request through the gateway to verify scopes, model IDs and upstream failover.' }),
    el('div', { class: 'catalog-toolbar' }, refreshBtn),
    form
  ), null, true);
}

// ------------------------------------------------------ backends & settings

function renderBackends() {
  const m = main();
  clear(m);
  m.append(
    pageHead('Backends & Settings',
      el('button', { class: 'btn btn-xs', type: 'button', text: '↻ Reload', onclick: () => loadSettings().catch((e) => toast(e.message, 'err')) })
    ),
    el('div', { id: 'backend-toggles' }),
    el('div', { id: 'meta-config-overview' }),
    el('div', { id: 'settings-form' })
  );
  loadSettings().catch((e) => toast(e.message, 'err'));
  loadMetaOverview().catch((e) => toast(e.message, 'err'));
}

async function loadSettings() {
  const data = await api('/api/admin/settings');
  state.settings = data.settings || {};
  state.backends = data.backends || [];
  renderBackendToggles();
  renderSettingsForm();
}

function metaScopeOverridden(overrides, scope) {
  const o = overrides && overrides[scope];
  if (!o || typeof o !== 'object') return false;
  if (o.parameters && typeof o.parameters === 'object' && Object.keys(o.parameters).length) return true;
  return Object.keys(o).some((k) => k !== 'parameters');
}

function renderMetaOverview() {
  const host = document.getElementById('meta-config-overview');
  if (!host) return;
  const d = state.metaConfig || {};
  const cfg = d.meta_config || {};
  const overrides = d.overrides || {};
  const scopes = Object.keys(cfg).sort();
  const overrideCount = scopes.filter((s) => metaScopeOverridden(overrides, s)).length;
  const rows = scopes.map((scope) => {
    const sc = cfg[scope] || {};
    const isOver = metaScopeOverridden(overrides, scope);
    const limits = [
      sc.max_upload_mb != null ? badge(`MAX ${sc.max_upload_mb} MB`, 'accent') : null,
      sc.timeout_sec != null ? badge(`${sc.timeout_sec}s`, 'accent') : null,
      sc.max_concurrency != null ? badge(`${sc.max_concurrency} CONC`) : null,
      scope === 'documents'
        ? badge(`PDF ${sc.pdf_max_upload_mb ?? '-'} MB · VIDEO ${sc.video_max_upload_mb ?? '-'} MB`)
        : null,
      isOver ? badge('OVERRIDDEN', 'warn') : badge('DEFAULT', 'ok'),
    ].filter(Boolean);
    return el('tr', {},
      el('td', { class: 'mono nowrap', text: scope }),
      el('td', {}, el('div', { class: 'btn-row' }, limits)),
      el('td', {}, el('button', {
        class: 'btn btn-xs btn-warn', type: 'button', text: 'Reset',
        disabled: !isOver,
        onclick: () => resetMetaScope(scope).catch((e) => toast(e.message, 'err')),
      }))
    );
  });
  clear(host);
  host.append(panel('Studio Meta-Config · Overview',
    el('div', { class: 'panel-body' },
      el('div', { class: 'alert', text: `Live Studio limits and parameter bounds · ${scopes.length} scopes · ${overrideCount} overridden. Edit bounds per capability in the Studio tab (Admin only).` }),
      makeTable(['Scope', 'Live limits', 'Action'], rows, 'NO META-CONFIG LOADED'),
      el('div', { class: 'btn-row', style: { 'margin-top': '10px' } },
        el('button', { class: 'btn btn-xs', type: 'button', text: '↻ Refresh Meta-Config', onclick: () => loadMetaOverview().catch((e) => toast(e.message, 'err')) }),
        el('button', {
          class: 'btn btn-xs btn-accent', type: 'button', text: 'Open Studio Meta-Config →',
          onclick: () => { state.tab = 'studio'; state.sidebarOpen = false; renderShell(); renderTab(); },
        })
      )
    )
  ));
}

async function loadMetaOverview() {
  if (!state.authenticated) return;
  state.metaConfig = await api('/api/admin/meta-config');
  renderMetaOverview();
}

async function resetMetaScope(scope) {
  await api(`/api/admin/meta-config/${encodeURIComponent(scope)}/reset`, { method: 'POST' });
  toast(`Meta-config "${scope}" reset to defaults`);
  await loadMetaOverview();
  window.dispatchEvent(new CustomEvent('ai-gw-meta-config-changed'));
}

function renderBackendToggles() {
  const host = document.getElementById('backend-toggles');
  if (!host) return;
  const checks = {};
  const rows = state.backends.map((b) => {
    const cb = el('input', { type: 'checkbox', checked: !!b.enabled });
    checks[b.name] = cb;
    return el('div', { class: 'toggle-row' },
      el('div', { class: 'btn-row' },
        el('span', { class: 'mono', text: b.name }),
        b.upstream_url ? st('CONFIGURED', 'ok') : st('NO UPSTREAM', 'muted'),
        (b.upstreams && b.upstreams.length > 1)
          ? badge(`${b.upstreams.length} UPSTREAMS`, 'accent')
          : null
      ),
      cb
    );
  });
  clear(host);
  host.append(panel('Backend Toggles', el('div', { class: 'panel-body' },
    el('div', {}, rows),
    el('div', { class: 'btn-row', style: 'margin-top:12px' },
      el('button', {
        class: 'btn btn-primary btn-xs', type: 'button', text: 'Save toggles',
        onclick: async () => {
          const overrides = {};
          for (const [name, cb] of Object.entries(checks)) overrides[name] = cb.checked;
          try {
            await api('/api/admin/settings', { method: 'PUT', body: { backends_enabled: overrides } });
            toast('Backend toggles saved'); await loadSettings();
          } catch (e) { toast(e.message, 'err'); }
        },
      })
    )
  )));
}

function renderSettingsForm() {
  const host = document.getElementById('settings-form');
  if (!host) return;
  const s = state.settings;
  const fields = [
    ['ip_rpm', 'Global IP RPM', 'Requests/min allowed per client IP'],
    ['ip_burst', 'Global IP burst', 'Token-bucket burst per client IP'],
    ['default_token_rpm', 'Default token RPM', 'Used when a token has no override'],
    ['default_token_burst', 'Default token burst', 'Used when a token has no override'],
    ['max_body_bytes', 'Max body bytes', 'Maximum request payload size'],
    ['max_concurrency_per_backend', 'Max concurrency / backend', 'In-flight streams per backend'],
    ['stream_timeout_sec', 'Stream timeout (sec)', 'Upstream read timeout for SSE'],
  ];
  const inputs = {};
  const body = el('form', {
    onsubmit: submitForm(async () => {
      const payload = {};
      for (const [key, node] of Object.entries(inputs)) payload[key] = Number(node.value);
      try {
        await api('/api/admin/settings', { method: 'PUT', body: payload });
        toast('Settings saved & applied live'); await loadSettings();
      } catch (e) { toast(e.message, 'err'); }
    }),
  },
    el('div', { class: 'form-grid' }, fields.map(([key, label, hint]) => {
      const inp = input({ type: 'number', min: '1', value: String(s[key] ?? ''), required: true });
      inputs[key] = inp;
      return field(label, inp, hint);
    })),
    el('div', { class: 'btn-row' }, el('button', { class: 'btn btn-primary btn-xs', type: 'submit', text: 'Save settings' }))
  );
  clear(host);
  host.append(panel('Global Limits', el('div', { class: 'panel-body' }, body)));
}

// ------------------------------------------------------------- audit logs

function renderLogs() {
  const m = main();
  clear(m);
  const f = state.logFilters;
  const user = input({ value: f.user, placeholder: 'user or id' });
  const tokenPrefix = input({ value: f.tokenPrefix || '', placeholder: 'sk-ai-…' });
  const backend = el('select', {},
    el('option', { value: '', text: 'all backends' }),
    state.backends.map((b) => el('option', { value: b.name, selected: f.backend === b.name, text: b.name }))
  );
  const status = el('select', {},
    el('option', { value: '', text: 'all status' }),
    el('option', { value: '0', selected: f.status === '0', text: 'errors (4xx/5xx)' }),
    ['200', '401', '403', '404', '413', '429', '502', '504'].map((c) =>
      el('option', { value: c, selected: f.status === c, text: c })
    )
  );
  const search = input({ value: f.search, placeholder: 'path / model / error / ip' });
  const apply = () => {
    state.logFilters = {
      user: user.value.trim(), tokenPrefix: tokenPrefix.value.trim(),
      backend: backend.value, status: status.value, search: search.value.trim(),
    };
    loadLogs().catch((e) => toast(e.message, 'err'));
  };
  const form = el('form', {
    class: 'filter-bar',
    onsubmit: (e) => { e.preventDefault(); apply(); },
  },
    field('User', user), field('Token prefix', tokenPrefix), field('Backend', backend), field('Status', status), field('Search', search),
    el('button', { class: 'btn btn-primary btn-xs', type: 'submit', text: 'Apply filters' }),
    el('button', { class: 'btn btn-xs', type: 'button', text: 'Clear', onclick: () => {
      user.value = ''; tokenPrefix.value = ''; backend.value = ''; status.value = ''; search.value = ''; apply();
    } })
  );
  m.append(
    pageHead('Audit Logs',
      el('button', { class: 'btn btn-xs', type: 'button', text: '↻ Refresh', onclick: () => loadLogs().catch((e) => toast(e.message, 'err')) })
    ),
    panel('Filters', el('div', { class: 'panel-body' }, form)),
    el('div', { id: 'logs-table' })
  );
  loadLogs().catch((e) => toast(e.message, 'err'));
}

function logsRow(r) {
  return el('tr', {},
    el('td', { class: 'mono faint nowrap', text: shortDateTime(r.ts) }),
    statusGlyph(r.status),
    el('td', { class: 'mono muted', text: r.client_ip || '-' }),
    el('td', { class: 'mono', text: r.user_name || '-' }),
    el('td', { class: 'mono muted', text: r.token_prefix || '-' }),
    el('td', { class: 'mono', text: r.backend || '-' }),
    el('td', { class: 'mono muted truncate', text: r.model || '-' }),
    el('td', { class: 'mono', text: r.method || '-' }),
    el('td', { class: 'mono truncate', text: shortPath(r.path) }),
    el('td', { class: 'mono nowrap', text: `${Number(r.latency_ms || 0).toFixed(1)} ms` }),
    el('td', { class: 'mono truncate', text: r.error || '' })
  );
}

function renderLogsTable() {
  const host = document.getElementById('logs-table');
  if (!host) return;
  const rows = state.logs.items.map(logsRow);
  clear(host);
  host.append(panel(`Results (${num(state.logs.total)})`, el('div', { class: 'panel-body flush' },
    makeTable(['Time', 'Status', 'Client IP', 'User', 'Token', 'Backend', 'Model', 'Method', 'Path', 'Latency', 'Error'], rows, 'NO MATCHING LOG ENTRIES')
  )));
  if (state.logs.items.length < state.logs.total) {
    host.append(el('div', { class: 'panel-body' },
      el('button', {
        class: 'btn btn-xs', type: 'button', text: 'Load more',
        onclick: () => loadLogs(true).catch((e) => toast(e.message, 'err')),
      })
    ));
  }
}

async function loadLogs(append = false) {
  const f = state.logFilters;
  const params = new URLSearchParams({ limit: '100', offset: append ? String(state.logs.items.length) : '0' });
  if (f.user) params.set('user', f.user);
  if (f.tokenPrefix) params.set('token_prefix', f.tokenPrefix);
  if (f.backend) params.set('backend', f.backend);
  if (f.status) params.set('status', f.status);
  if (f.search) params.set('search', f.search);
  const data = await api('/api/admin/logs?' + params.toString());
  state.logs = {
    items: append ? [...state.logs.items, ...(data.items || [])] : (data.items || []),
    total: data.total || 0, limit: data.limit || 100, offset: data.offset || 0,
  };
  renderLogsTable();
}

// --------------------------------------------------------------- live SSE

function connectStream() {
  disconnectStream();
  const es = new EventSource('/api/admin/stream');
  state.stream = es;
  es.onopen = () => setLive(true);
  es.onerror = () => setLive(false);
  es.addEventListener('snapshot', (evt) => {
    setLive(true);
    try {
      const d = JSON.parse(evt.data);
      if (d.metrics) state.metrics = d.metrics;
      if (Array.isArray(d.inflight)) state.inflight = d.inflight;
      if (Array.isArray(d.backends)) state.backends = d.backends;
      if (state.tab === 'overview') { renderInflight(); renderHealth(); }
    } catch (_) { /* ignore malformed */ }
  });
  es.addEventListener('metrics', (evt) => {
    try {
      const d = JSON.parse(evt.data);
      if (d.metrics) state.metrics = d.metrics;
      const k = document.getElementById('overview-kpis');
      if (k) k.replaceChildren(kpiGrid());
    } catch (_) { /* ignore */ }
  });
  es.addEventListener('inflight', (evt) => {
    try {
      const d = JSON.parse(evt.data);
      if (Array.isArray(d.inflight)) state.inflight = d.inflight;
      const k = document.getElementById('overview-kpis');
      if (k) k.replaceChildren(kpiGrid());
      renderInflight();
    } catch (_) { /* ignore */ }
  });
  es.addEventListener('request', (evt) => {
    let rec;
    try { rec = JSON.parse(evt.data); } catch (_) { return; }
    state.feed.unshift(rec);
    if (state.feed.length > 100) state.feed.length = 100;
    if (state.tab === 'overview') renderFeed();
    if (state.tab === 'logs' && noLogFilters()) {
      state.logs.items.unshift(rec);
      state.logs.total += 1;
      renderLogsTable();
    }
  });
}

function noLogFilters() {
  const f = state.logFilters;
  return !f.user && !f.backend && !f.status && !f.search;
}

function disconnectStream() {
  if (state.stream) {
    state.stream.close();
    state.stream = null;
  }
  setLive(false);
}

// ------------------------------------------------------------------- boot

async function boot() {
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !modalRoot().childNodes.length) closeSidebarDrawer();
  });
  document.addEventListener('click', (e) => {
    if (!e.target.closest('.topbar')) return;
    if (e.target.closest('.topbar-toggle')) return;
    if (state.sidebarOpen) closeSidebarDrawer();
  });
  window.addEventListener('resize', syncSidebar);
  window.addEventListener('beforeunload', disconnectStream);
  window.addEventListener('pagehide', disconnectStream);
  window.addEventListener('ai-gw-meta-config-changed', () => {
    if (state.tab === 'backends') loadMetaOverview().catch((e) => toast(e.message, 'err'));
  });
  try {
    const me = await api('/api/admin/me', { timeoutMs: 12000 });
    state.csrf = me.csrf || '';
    state.authenticated = true;
    await renderShell();
    connectStream();
  } catch (_) {
    renderLogin('');
  }
}

if (document.getElementById('pi-canvas')) {
  import('/static/pi-field.js').then(({ initPiField }) => initPiField(document.getElementById('pi-canvas'))).catch(() => {});
}

boot();
