const $ = (id) => document.getElementById(id);
const ICON_SUN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"/></svg>';
const ICON_MOON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.5 14.2A8.5 8.5 0 1 1 9.8 3.5a6.6 6.6 0 0 0 10.7 10.7Z"/></svg>';
const THEME_KEY = 'pi-ui-theme';
const COLOR_MQ = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
const LOGIN_SUN = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"/></svg>';
const LOGIN_MOON = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.5 14.2A8.5 8.5 0 0 1 9.8 3.5a8.5 8.5 0 1 0 10.7 10.7Z"/></svg>';
function readSavedTheme() {
  try {
    const s = localStorage.getItem(THEME_KEY);
    return s === 'light' || s === 'dark' ? s : null;
  } catch (_) { return null; }
}
function osTheme() { return COLOR_MQ && !COLOR_MQ.matches ? 'light' : 'dark'; }
function currentTheme() { return readSavedTheme() || osTheme(); }
function applyTheme() {
  const theme = currentTheme();
  document.documentElement.setAttribute('data-theme', theme);
  const next = theme === 'dark' ? 'light' : 'dark';
  const label = next === 'light' ? 'Switch to light theme' : 'Switch to dark theme';
  document.querySelectorAll('.theme-toggle').forEach((btn) => {
    btn.setAttribute('aria-label', label);
    btn.title = label;
    btn.innerHTML = next === 'light' ? ICON_SUN : ICON_MOON;
  });
  const loginThemeBtn = document.getElementById('k-login-theme-toggle');
  if (loginThemeBtn) loginThemeBtn.innerHTML = theme === 'dark' ? LOGIN_SUN : LOGIN_MOON;
}
function toggleTheme() {
  try { localStorage.setItem(THEME_KEY, currentTheme() === 'dark' ? 'light' : 'dark'); } catch (_) {}
  applyTheme();
}
document.querySelectorAll('.theme-toggle').forEach((btn) => btn.addEventListener('click', toggleTheme));
document.getElementById('k-login-theme-toggle')?.addEventListener('click', toggleTheme);
applyTheme();
if (COLOR_MQ) {
  const onOsChange = () => { if (!readSavedTheme()) applyTheme(); };
  if (COLOR_MQ.addEventListener) COLOR_MQ.addEventListener('change', onOsChange);
  else if (COLOR_MQ.addListener) COLOR_MQ.addListener(onOsChange);
}
function setLoginChrome(visible) {
  document.body.classList.toggle('k-login-active', visible);
  $('k-login-theme-toggle').hidden = !visible;
  $('k-login-footer').hidden = !visible;
}
const categories = {
  phone: ['Phone', '▯'], laptop: ['Laptop', '▱'], tablet: ['Tablet', '▭'],
  desktop: ['Desktop', '▣'], workstation: ['Workstation', '▣'],
  server: ['Server', '▤'], ble_tag: ['BLE tag', '◇'], fmdn_tag: ['Find Hub tag', '◈'],
  router: ['Router', '▤'], iot: ['IoT device', '▤'], tracker: ['Tracker', '◇'], tag: ['Tag', '◇'],
  vehicle: ['Vehicle', '▰'], other: ['Other', '＋'],
};
const sources = {
  gps: 'GPS / network', anchor: 'Known location', beacondb: 'BeaconDB', 'phone-witness': 'Phone witness',
  'ble-witness': 'BLE witness', ip: 'IP estimate', derp: 'Coarse region', fmdn: 'Find Hub', fmd: 'FMD',
};
const protocolNames = {owntracks: 'OwnTracks', osmand: 'Traccar OsmAnd', fmdn: 'Google Find Hub', fmd: 'FindMyDevice'};
const labels = {ring: 'Ring', locate_now: 'Locate now', lost_mode: 'Lost mode', lock_notice: 'Lock notice', cancel: 'Cancel'};
const colors = {fresh: 'var(--fresh)', stale: 'var(--stale)', old: 'var(--old)'};
const trailColors = [
  'var(--k-accent)', '#d4a15e', '#e0b87c', '#b8844c', '#8fa87a', '#6b9e86',
  '#c0785e', '#a69b6c', '#7c8c96', '#d99b53', '#9b7653', '#5f8a78',
];
// [visible label, seconds] - seconds stay in data-only config, never in button text.
const rangePresets = [
  ['1h', 3600], ['6h', 21600], ['24h', 86400], ['7d', 604800],
  ['30d', 2592000], ['90d', 7776000], ['All', null],
];
const rangeHints = {
  '1h': 'Last 1 hour', '6h': 'Last 6 hours', '24h': 'Last 24 hours',
  '7d': 'Last 7 days', '30d': 'Last 30 days', '90d': 'Last 90 days',
  All: 'All recorded history', custom: 'Custom range',
};
const sourceShortNames = {
  gps: 'GPS', anchor: 'Known location', beacondb: 'BeaconDB',
  'phone-witness': 'Phone witness', 'ble-witness': 'BLE witness',
  ip: 'IP estimate', derp: 'Coarse region', fmdn: 'Find Hub', fmd: 'FMD',
  owntracks: 'OwnTracks', osmand: 'OsmAnd',
};
const sourceName = (key) => sourceShortNames[key] || (key ? String(key) : 'Unknown source');
const historySourceChips = [
  ['gps', sourceShortNames.gps], ['owntracks', sourceShortNames.owntracks],
  ['osmand', sourceShortNames.osmand], ['fmdn', sourceShortNames.fmdn],
  ['fmd', sourceShortNames.fmd], ['beacondb', sourceShortNames.beacondb],
  ['anchor', sourceShortNames.anchor], ['phone-witness,ble-witness', 'Witness'],
  ['ip', sourceShortNames.ip], ['derp', sourceShortNames.derp],
];
let csrf, fleet = [], selected, poll, noticeTimer, refreshing = false, sessionVersion = 0;
let map, markers, trail, tiles, mapAttempt, tileCount = 0;
const explorer = {
  open: false, preset: '24h', devices: new Set(), sources: new Set(),
  points: [], index: 0, playing: false, timer: null, loadVersion: 0,
  map: null, tiles: null, trails: null, playbackLayer: null, offline: false,
};
let managementTab = 'devices', managementVersion = 0;
let freshnessThresholds;

function element(tag, value = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = value;
  node.className = className;
  return node;
}

function button(label, action, className = '') {
  const node = element('button', label, className);
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}

function options(select, choices) {
  select.replaceChildren(...choices.map(([value, name]) => {
    const option = element('option', name);
    option.value = value;
    return option;
  }));
}

function notify(message) {
  clearTimeout(noticeTimer);
  $('notice').textContent = message;
  $('notice').hidden = false;
  noticeTimer = setTimeout(() => { $('notice').hidden = true; }, 5500);
}

async function api(path, method = 'GET', body) {
  const headers = {};
  if (method !== 'GET' && csrf) headers['X-CSRF-Token'] = csrf;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch('/api/admin/' + path, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store', signal: AbortSignal.timeout(12000),
  });
  let result = null;
  if (response.status !== 204) {
    const raw = await response.text();
    try {
      result = raw ? JSON.parse(raw) : null;
    } catch {
      result = null;
    }
  }
  if (!response.ok) {
    if (response.status === 401 && path !== 'login') signedOut();
    const retry = response.headers.get('Retry-After');
    const detail = (result && result.detail) || `Service unavailable (HTTP ${response.status})`;
    throw new Error(retry ? `${detail} (${retry}s)` : detail);
  }
  return result;
}

function signedOut() {
  sessionVersion++;
  csrf = undefined;
  clearInterval(poll);
  clearTimeout(noticeTimer);
  $('notice').hidden = true;
  fleet = [];
  freshnessThresholds = undefined;
  $('carrier-host').textContent = '';
  if ($('manage').open) $('manage').close();
  $('management').replaceChildren();
  $('device-list').replaceChildren();
  closeDetail();
  resetExplorer();
  $('history-panel').hidden = true;
  explorer.open = false;
  map?.remove();
  map = markers = trail = tiles = undefined;
  $('offline').replaceChildren();
  $('workspace').hidden = true;
  $('login').hidden = false;
  setLoginChrome(true);
  $('login-form').elements.password.value = '';
  $('login-form').elements.username.focus();
}

async function signedIn(session) {
  csrf = session.csrf;
  sessionVersion++;
  $('login').hidden = true;
  setLoginChrome(false);
  $('workspace').hidden = false;
  $('login-form').reset();
  applyLayer();
  await refresh();
  fitDevices();
  clearInterval(poll);
  if (csrf) poll = setInterval(refresh, 15000);
}

function age(ts) {
  if (ts == null) return 'Never';
  const minutes = Math.max(0, Math.floor((Date.now() / 1000 - ts) / 60));
  if (minutes < 1) return 'Just now';
  if (minutes < 60) return `${minutes}m ago`;
  if (minutes < 1440) return `${Math.floor(minutes / 60)}h ${minutes % 60}m ago`;
  return `${Math.floor(minutes / 1440)}d ago`;
}

function date(ts) {
  return new Date(ts * 1000).toLocaleString();
}

function exactDate(ts) {
  return new Date(ts * 1000).toLocaleString(undefined, {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  });
}

function localInputValue(ts) {
  const value = new Date(ts * 1000);
  const pad = (number) => String(number).padStart(2, '0');
  return `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}` +
    `T${pad(value.getHours())}:${pad(value.getMinutes())}:${pad(value.getSeconds())}`;
}

function inputEpoch(text) {
  if (!text) return null;
  const parsed = new Date(text);
  return Number.isFinite(parsed.getTime()) ? parsed.getTime() / 1000 : null;
}

function durationLabel(seconds) {
  let left = Math.max(0, Math.round(seconds));
  const units = [[86400, 'd'], [3600, 'h'], [60, 'm'], [1, 's']];
  const parts = units.flatMap(([size, unit]) => {
    const count = Math.floor(left / size);
    left %= size;
    return count ? [`${count}${unit}`] : [];
  });
  return parts.join(' ') || '0s';
}

function visibleDevices() {
  const term = $('search').value.toLowerCase().trim();
  return fleet.filter((device) =>
    [device.name, device.notes, device.category].some((value) => value.toLowerCase().includes(term)) &&
    (!$('category').value || $('category').value === device.category) &&
    (!$('source').value || $('source').value === (device.source || 'none'))
  );
}

function icon(device, pin = false) {
  return element('span', categories[device.category][1],
    `${pin ? 'pin' : 'device-icon'} ${pin ? device.fix_freshness : device.freshness}`);
}

function renderFleet() {
  $('fleet-count').textContent = fleet.length;
  const fresh = durationLabel(freshnessThresholds?.fresh_max_seconds ?? 0);
  const stale = durationLabel(freshnessThresholds?.stale_max_seconds ?? 0);
  const titles = {
    fresh: `Fresh: < ${fresh}`, stale: `Stale: ${fresh} to < ${stale}`,
    old: `Old: ≥ ${stale}`, unknown: 'Unseen: No report received',
  };
  $('summary').replaceChildren(...[
    ['fresh', 'Fresh'], ['stale', 'Stale'], ['old', 'Old'], ['unknown', 'Unseen'],
  ].map(([value, label]) => {
    const counter = element('span', `${fleet.filter((device) => device.freshness === value).length} ${label}`, value);
    if (freshnessThresholds || value === 'unknown') counter.title = titles[value];
    return counter;
  }));
  const list = $('device-list');
  const focused = document.activeElement?.dataset.device;
  const rows = visibleDevices().map((device) => {
    const row = element('li');
    const control = button('', () => selectDevice(device.id), 'device-row');
    control.dataset.device = device.id;
    control.setAttribute('aria-current', String(device.id === selected));
    const identity = element('span');
    identity.append(element('strong', device.name), element('small',
      `${categories[device.category][0]} · ${sources[device.source] || 'No fix'}`));
    control.append(icon(device), identity, element('small', age(device.last_seen), device.freshness));
    row.append(control);
    return row;
  });
  list.replaceChildren(...rows);
  if (!rows.length) list.append(element('li', fleet.length ? 'No matching devices.' : 'Add a device in Manage.', 'muted'));
  if (focused) [...list.querySelectorAll('button')].find((item) => item.dataset.device === focused)?.focus();
  renderMarkers();
}

async function refresh() {
  if (!csrf || refreshing) return;
  refreshing = true;
  const version = sessionVersion;
  try {
    const [result, meta] = await Promise.all([api('devices'), api('meta')]);
    if (!csrf || version !== sessionVersion) return;
    fleet = result;
    freshnessThresholds = meta.freshness_thresholds;
    $('carrier-host').textContent = `Carrier: ${meta.carrier_host}`;
    renderFleet();
    if (explorer.open) renderExplorerDevices();
    if (selected && !fleet.some((device) => device.id === selected)) closeDetail();
    if (selected) {
      renderTelemetry();
      await refreshCommands();
    }
  } catch (error) {
    if (csrf) {
      renderFleet();
      renderTelemetry();
      notify(error.message);
    }
  } finally {
    refreshing = false;
  }
}

const tileLayers = {
  dark: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'],
  street: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'],
  satellite: ['https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    'Tiles © Esri, Maxar, Earthstar Geographics and the GIS User Community'],
};

function useOffline(reason) {
  clearTimeout(mapAttempt);
  $('map').hidden = true;
  $('offline').hidden = false;
  $('map-status').textContent = reason;
  $('map-status').hidden = false;
  renderMarkers();
  if (explorer.open) {
    explorer.offline = true;
    $('history-map').hidden = true;
    $('history-offline').hidden = false;
    renderHistoryMap(false);
  }
}

function applyLayer() {
  clearTimeout(mapAttempt);
  const layer = $('layer').value;
  if (layer === 'offline') {
    if (map && tiles) map.removeLayer(tiles);
    return useOffline('Offline world grid');
  }
  if (!window.L) {
    useOffline('Map library unavailable · offline grid');
    const start = Date.now();
    const timer = setInterval(() => {
      if (!csrf || $('layer').value !== layer || Date.now() - start > 10000 || window.L) {
        clearInterval(timer);
        if (window.L && csrf && $('layer').value === layer) applyLayer();
      }
    }, 350);
    return;
  }
  $('offline').hidden = true;
  $('map').hidden = false;
  $('map').classList.toggle('map-dark-tiles', layer === 'dark');
  $('map-status').hidden = true;
  if (!map) {
    map = L.map('map', {zoomControl: false, worldCopyJump: true}).setView([25, 0], 2);
    L.control.zoom({position: 'topright'}).addTo(map);
    markers = L.layerGroup().addTo(map);
    trail = L.layerGroup().addTo(map);
  }
  if (tiles) map.removeLayer(tiles);
  const [url, attribution] = tileLayers[layer];
  tiles = L.tileLayer(url, {attribution, maxZoom: layer === 'satellite' ? 18 : 19, subdomains: 'abcd'});
  tileCount = 0;
  let errors = 0;
  tiles.on('tileload', () => { tileCount++; clearTimeout(mapAttempt); });
  tiles.on('tileerror', () => {
    if (++errors >= 3 && !tileCount && !$('map').hidden) useOffline('Map tiles unavailable · offline grid');
  });
  mapAttempt = setTimeout(() => {
    if (!tileCount) useOffline('Map tiles unavailable · offline grid');
  }, 8000);
  tiles.addTo(map);
  map.invalidateSize();
  renderMarkers();
  fitDevices();
  if (explorer.open) setupExplorerMap();
}

function position(node, lat, lon) {
  Object.assign(node.style, {left: `${(lon + 180) / 3.6}%`, top: `${(90 - lat) / 1.8}%`});
}

function renderMarkers() {
  $('offline').replaceChildren();
  markers?.clearLayers();
  for (const device of visibleDevices()) {
    if (device.lat == null) continue;
    if ($('map').hidden || !map) {
      const pin = button(categories[device.category][1], () => selectDevice(device.id),
        `pin offline-marker ${device.fix_freshness}`);
      pin.title = device.name;
      pin.setAttribute('aria-label', device.name);
      position(pin, device.lat, device.lon);
      $('offline').append(pin);
      continue;
    }
    const coords = [device.lat, device.lon];
    const color = colors[device.fix_freshness] || colors.old;
    if (device.accuracy_m > 0) {
      L.circle(coords, {radius: device.accuracy_m, color, weight: 1, fillOpacity: .10, interactive: false}).addTo(markers);
    }
    const pin = L.divIcon({html: icon(device, true), className: '', iconSize: [33, 33], iconAnchor: [16, 16]});
    L.marker(coords, {icon: pin, title: device.name, alt: device.name, zIndexOffset: device.id === selected ? 1000 : 0})
      .bindTooltip(element('span', device.name))
      .on('click', () => selectDevice(device.id)).addTo(markers);
  }
}

function fitDevices() {
  if (!map || $('map').hidden) return;
  const bounds = visibleDevices().filter(({lat}) => lat != null).map(({lat, lon}) => [lat, lon]);
  if (bounds.length) map.fitBounds(bounds, {padding: [45, 50], maxZoom: 14});
}

function facts(container, pairs) {
  container.replaceChildren(...pairs.flatMap(([label, value]) => {
    const field = element('dd');
    if (value instanceof Node) field.append(value);
    else field.textContent = value ?? '-';
    return [element('dt', label), field];
  }));
}

function renderTelemetry() {
  const device = fleet.find(({id}) => id === selected);
  if (!device || !$('telemetry')) return;
  $('device-name').textContent = device.name;
  const battery = element('span', device.battery_pct == null ? '-' :
    `${Math.round(device.battery_pct)}%${device.telemetry?.charging ? ' · charging' : ''}`);
  if (device.battery_pct != null) {
    const meter = element('meter');
    meter.setAttribute('aria-label', 'Battery level');
    meter.max = 100;
    meter.value = device.battery_pct;
    battery.append(meter);
  }
  const fixAge = element('span', age(device.fix_ts), `status ${device.fix_freshness}`);
  const attribution = device.attribution;
  let witness = attribution?.anchor_name || attribution?.device_name;
  if (witness && attribution.anchor_name) {
    witness += ` · ${attribution.matched_by}${attribution.auto_learned ? ' (auto-learned)' : ''}`;
  } else if (witness && attribution.distance_hint_m != null) {
    witness += ` · ${sources[attribution.observer_source]} · ~${attribution.distance_hint_m} m from observer`;
  } else if (witness && attribution.matched_by) {
    witness += ` · ${attribution.matched_by} · ${date(attribution.ts)}`;
  }
  if (attribution?.region) witness = attribution.region.toUpperCase();
  const values = [
    ['Last report', element('span', age(device.last_seen), `status ${device.freshness}`)],
    ['Battery', battery], ['Source', element('span', sources[device.source] || 'No fix', 'badge')],
    ['Location age', fixAge],
    ['Accuracy', device.accuracy_m == null ? null : `± ${Math.round(device.accuracy_m).toLocaleString()} m`],
    ['Wi-Fi', device.telemetry?.ssid],
    ['Coordinates', device.lat == null ? null : `${device.lat.toFixed(5)}, ${device.lon.toFixed(5)}`],
  ];
  if (witness) values.push(['Attribution', witness]);
  facts($('telemetry'), values);
  $('device-notes').textContent = device.notes;
  renderDeviceActions(device);
  const links = $('directions');
  links.replaceChildren();
  if (device.lat != null) {
    const pairs = [
      ['Directions in OSM', `https://www.openstreetmap.org/directions?to=${device.lat},${device.lon}`],
      ['Google Maps', `https://www.google.com/maps/dir/?api=1&destination=${device.lat},${device.lon}`],
    ];
    for (const [label, href] of pairs) {
      const link = element('a', label, 'link-button');
      link.href = href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      links.append(link);
    }
  }
}

function renderDeviceActions(device) {
  const has = (capability) => device.capabilities.includes(capability);
  const nativeRing = has('ring_native');
  const canRing = nativeRing || has('ring_fmd');
  $('live-sse').hidden = !device.live_connected;
  $('ring-device').hidden = !canRing;
  $('ring-duration').hidden = !nativeRing;
  $('locate-device').hidden = !has('locate') && !has('locate_fmd');
  $('locate-device').classList.toggle('primary', !canRing);
  $('lost-mode').hidden = !has('lost_mode');
  $('lost-mode').textContent = device.lost_mode ? 'End lost mode' : 'Lost mode';
  $('lost-mode').setAttribute('aria-pressed', String(Boolean(device.lost_mode)));
  $('lock-notice').hidden = !has('lock_notice');
  $('recovery-message').hidden = !has('lost_mode') && !has('lock_notice');
  $('cancel-pending').hidden = !device.pending_commands;
}

async function queue(type, payload = {}) {
  const id = selected;
  if (!id) return;
  try {
    await api(`devices/${id}/command`, 'POST', {type, payload});
    notify(`${labels[type]} queued`);
    await refresh();
    if (selected === id) await refreshCommands();
  } catch (error) { notify(error.message); }
}

async function refreshCommands() {
  const id = selected;
  if (!id) return;
  const commands = await api(`devices/${id}/commands`);
  if (selected !== id || !$('commands')) return;
  $('commands').replaceChildren(...commands.slice(0, 6).map((cmd) => element('li',
    `${labels[cmd.type]} · ${cmd.status}${cmd.status === 'pending' && cmd.delivered_at ? ' (delivered)' : ''}${cmd.detail ? ' · ' + cmd.detail : ''}`)));
  if (!commands.length) $('commands').append(element('li', 'No commands queued.', 'muted'));
}

function closeDetail() {
  selected = undefined;
  trail?.clearLayers();
  $('detail').hidden = true;
  $('detail').replaceChildren();
  if (csrf) renderFleet();
}

function selectDevice(id) {
  closeDetail();
  selected = id;
  const device = fleet.find((item) => item.id === id);
  if (!device) return;
  const detail = $('detail');
  const title = element('h2', device.name);
  title.id = 'device-name';
  const close = button('×', closeDetail);
  close.setAttribute('aria-label', 'Close device details');
  const header = element('div', '', 'heading');
  const live = element('small', 'Live SSE', 'badge status fresh');
  live.id = 'live-sse';
  const headerControls = element('div', '', 'actions');
  headerControls.append(live, close);
  header.append(title, headerControls);
  const telemetry = element('dl');
  telemetry.id = 'telemetry';
  const notes = element('p', '', 'notes muted');
  notes.id = 'device-notes';
  const directions = element('div', '', 'actions');
  directions.id = 'directions';
  const actions = element('div', '', 'actions');
  const duration = element('select');
  duration.id = 'ring-duration';
  duration.setAttribute('aria-label', 'Ring duration');
  options(duration, [10, 20, 30, 60, 120].map((value) => [value, `${value}s`]));
  const message = element('input');
  message.id = 'recovery-message';
  message.placeholder = 'Recovery message';
  message.maxLength = 500;
  message.setAttribute('aria-label', 'Recovery message');
  const lost = button('Lost mode', () => {
    const current = fleet.find((item) => item.id === selected);
    if (current) queue('lost_mode', {enabled: !current.lost_mode, message: message.value});
  });
  lost.id = 'lost-mode';
  const openFmd = () => openBridge('FMD · Ring & Locate', '/fmd/');
  const currentCapabilities = () => fleet.find((item) => item.id === selected)?.capabilities || [];
  const ring = button('Ring Device', () => {
    if (currentCapabilities().includes('ring_native')) queue('ring', {duration_s: Number(duration.value)});
    else if (currentCapabilities().includes('ring_fmd')) openFmd();
  }, 'primary');
  ring.id = 'ring-device';
  const locate = button('Locate Now', () => {
    if (currentCapabilities().includes('locate_fmd')) openFmd();
    else if (currentCapabilities().includes('locate')) queue('locate_now');
  });
  locate.id = 'locate-device';
  const lock = button('Lock notice', () => queue('lock_notice', {message: message.value}));
  lock.id = 'lock-notice';
  const cancel = button('Cancel pending', () => queue('cancel'));
  cancel.id = 'cancel-pending';
  actions.append(ring, duration, locate, lost, message, lock, cancel);
  const commands = element('ul', '', 'command-list');
  commands.id = 'commands';
  const historyControls = element('div', '', 'actions');
  const range = element('select');
  range.setAttribute('aria-label', 'History time range');
  options(range, [[24, '24 hours'], [168, '7 days'], [720, '30 days']]);
  historyControls.append(
    button('History Trail', () => openHistory({deviceIds: [id], hours: Number(range.value)})),
    range,
  );
  detail.append(header, telemetry, notes, directions, actions, commands, historyControls);
  detail.hidden = false;
  renderFleet();
  renderTelemetry();
  if (matchMedia('(max-width: 700px)').matches) toggleFleet(false);
  if (map && !$('map').hidden && device.lat != null) {
    const zoom = device.accuracy_m ? Math.max(3, Math.min(16, 19 - Math.log2(Math.max(1, device.accuracy_m / 20)))) : 14;
    map.flyTo([device.lat, device.lon], zoom, {duration: .6});
  }
  close.focus();
  refreshCommands().catch((error) => notify(error.message));
}

function explorerColor(deviceId) {
  const index = fleet.findIndex((device) => device.id === deviceId);
  return trailColors[(index < 0 ? 0 : index) % trailColors.length];
}

function applyPreset(label) {
  explorer.preset = label;
  const preset = rangePresets.find(([name]) => name === label);
  if (preset && preset[1] != null) {
    const now = Math.floor(Date.now() / 1000);
    $('history-to').value = localInputValue(now);
    $('history-from').value = localInputValue(now - preset[1]);
  } else {
    $('history-from').value = '';
    $('history-to').value = '';
  }
  renderPresetChips();
}

function renderPresetChips() {
  for (const chip of $('range-presets').querySelectorAll('button')) {
    chip.setAttribute('aria-pressed', String(chip.dataset.preset === explorer.preset));
  }
  $('history-range-hint').textContent = rangeHints[explorer.preset] || rangeHints.custom;
}

function renderSourceChips() {
  for (const chip of $('history-sources').querySelectorAll('button')) {
    chip.setAttribute('aria-pressed', String(explorer.sources.has(chip.dataset.source)));
  }
}

function setCustomRange() {
  explorer.preset = 'custom';
  renderPresetChips();
}

function initExplorerControls() {
  $('range-presets').replaceChildren(...rangePresets.map(([label, seconds]) => {
    const chip = button(label, () => applyPreset(label), 'chip-button');
    chip.dataset.preset = label;
    if (seconds != null) chip.dataset.seconds = String(seconds);
    return chip;
  }));
  $('history-sources').replaceChildren(...historySourceChips.map(([value, label]) => {
    const chip = button(label, () => {
      if (explorer.sources.has(value)) explorer.sources.delete(value);
      else explorer.sources.add(value);
      renderSourceChips();
    }, 'chip-button');
    chip.dataset.source = value;
    return chip;
  }));
  $('history-exports').replaceChildren(...['gpx', 'geojson', 'csv', 'json'].map((format) =>
    button(format.toUpperCase(), () => exportHistory(format), 'chip-button')));
  $('history-from').addEventListener('change', setCustomRange);
  $('history-to').addEventListener('change', setCustomRange);
  $('history-load').addEventListener('click', loadExplorerHistory);
  $('history-clear').addEventListener('click', clearHistoryTrail);
  $('history-all').addEventListener('click', () => {
    explorer.devices = new Set(fleet.map((device) => device.id));
    renderExplorerDevices();
  });
  $('history-none').addEventListener('click', () => {
    explorer.devices.clear();
    renderExplorerDevices();
  });
  $('history-play').addEventListener('click', togglePlayback);
  $('history-scrubber').addEventListener('input', () => {
    stopPlayback();
    explorer.index = Number($('history-scrubber').value);
    renderPlaybackHead();
  });
  $('history-speed').addEventListener('change', () => { if (explorer.playing) schedulePlayback(); });
  $('history-open').addEventListener('click', () => openHistory());
  $('history-close').addEventListener('click', closeHistory);
  applyPreset('24h');
}

function renderExplorerDevices() {
  const known = new Set(fleet.map((device) => device.id));
  explorer.devices = new Set([...explorer.devices].filter((id) => known.has(id)));
  const list = $('history-devices');
  list.replaceChildren(...fleet.map((device) => {
    const option = element('label', '', 'history-device-option');
    const input = element('input');
    input.type = 'checkbox';
    input.value = device.id;
    input.checked = explorer.devices.has(device.id);
    input.addEventListener('change', () => {
      if (input.checked) explorer.devices.add(device.id);
      else explorer.devices.delete(device.id);
    });
    const swatch = element('span', '', 'trail-swatch');
    swatch.style.background = explorerColor(device.id);
    option.append(input, swatch, element('span', device.name));
    return option;
  }));
  if (!fleet.length) list.append(element('p', 'No devices enrolled yet.', 'muted'));
}

function historyParams(forExport = false, format = null) {
  const params = new URLSearchParams();
  const from = inputEpoch($('history-from').value);
  const to = inputEpoch($('history-to').value);
  if (from != null) params.set('from_ts', String(from));
  if (to != null) params.set('to_ts', String(to));
  if (explorer.devices.size) params.set('device_ids', [...explorer.devices].join(','));
  const selectedSources = [...explorer.sources].flatMap((item) => item.split(','));
  if (selectedSources.length) params.set('sources', selectedSources.join(','));
  const accuracy = $('history-accuracy').value.trim();
  if (accuracy !== '') params.set('max_accuracy_m', accuracy);
  if ($('history-no-fix').checked) params.set('include_no_fix', 'true');
  if (forExport) {
    params.set('format', format);
    params.set('raw', 'true');
  } else params.set('max_points', '5000');
  return params;
}

async function openHistory(options = {}) {
  closeDetail();
  $('history-panel').hidden = false;
  explorer.open = true;
  if (!explorer.initialized) {
    explorer.initialized = true;
    explorer.devices = new Set(fleet.map((device) => device.id));
  }
  if (options.deviceIds) explorer.devices = new Set(options.deviceIds);
  if (options.hours) {
    const label = rangePresets.find(([, seconds]) => seconds === options.hours * 3600)?.[0];
    applyPreset(label || '24h');
  } else if (!$('history-from').value) applyPreset('24h');
  renderExplorerDevices();
  renderSourceChips();
  setupExplorerMap();
  if (matchMedia('(max-width: 700px)').matches) toggleFleet(false);
  if (options.autoload !== false) await loadExplorerHistory();
}

function closeHistory() {
  explorer.open = false;
  stopPlayback();
  $('history-panel').hidden = true;
}

function resetExplorer() {
  stopPlayback();
  clearHistoryTrail();
  explorer.devices.clear();
  explorer.sources.clear();
  explorer.initialized = false;
}

function clearHistoryTrail() {
  stopPlayback();
  explorer.points = [];
  explorer.index = 0;
  explorer.trails?.clearLayers();
  explorer.playbackLayer?.clearLayers();
  $('history-offline').replaceChildren();
  $('history-stats').replaceChildren();
  const scrubber = $('history-scrubber');
  scrubber.max = '0';
  scrubber.value = '0';
  scrubber.disabled = true;
  $('history-play').disabled = true;
  $('history-readout').textContent = '';
}

function setupExplorerMap() {
  const offline = $('layer').value === 'offline' || !window.L;
  explorer.offline = offline;
  $('history-map').hidden = offline;
  $('history-offline').hidden = !offline;
  if (offline) { renderHistoryMap(false); return; }
  $('history-map').classList.toggle('map-dark-tiles', $('layer').value === 'dark');
  if (!explorer.map) {
    explorer.map = L.map('history-map', {zoomControl: false, worldCopyJump: true}).setView([25, 0], 2);
    L.control.zoom({position: 'topright'}).addTo(explorer.map);
    explorer.trails = L.layerGroup().addTo(explorer.map);
    explorer.playbackLayer = L.layerGroup().addTo(explorer.map);
  }
  if (explorer.tiles && explorer.tileLayerKey === $('layer').value) {
    explorer.map.invalidateSize();
    renderHistoryMap(false);
    return;
  }
  const [url, attribution] = tileLayers[$('layer').value];
  if (explorer.tiles) explorer.map.removeLayer(explorer.tiles);
  explorer.tiles = L.tileLayer(url, {
    attribution, maxZoom: $('layer').value === 'satellite' ? 18 : 19,
  });
  explorer.tileLayerKey = $('layer').value;
  explorer.tiles.addTo(explorer.map);
  explorer.map.invalidateSize();
  renderHistoryMap(false);
}

async function loadExplorerHistory() {
  const version = ++explorer.loadVersion;
  stopPlayback();
  try {
    const payload = await api('history?' + historyParams());
    if (!csrf || version !== explorer.loadVersion || !explorer.open) return;
    const points = [];
    for (const device of payload.devices) {
      const color = explorerColor(device.id);
      for (const point of device.points) {
        if (point.lat == null || point.lon == null) continue;
        points.push({...point, device_id: device.id, device_name: device.name, color});
      }
    }
    points.sort((first, second) => first.ts - second.ts);
    explorer.points = points;
    explorer.index = Math.max(0, points.length - 1);
    renderHistoryStats(payload);
    setupExplorerMap();
    renderHistoryMap(true);
    renderPlaybackControls();
  } catch (error) { notify(error.message); }
}

function fixLabel(count) {
  return `${count} ${count === 1 ? 'fix' : 'fixes'}`;
}

function renderHistoryStats(payload) {
  const bar = $('history-stats');
  const first = payload.from_ts ?? payload.devices.find((device) => device.first_ts != null)?.first_ts;
  const last = payload.to_ts ?? [...payload.devices].reverse().find((device) => device.last_ts != null)?.last_ts;
  const distance = payload.devices.reduce((sum, device) => sum + device.distance_km, 0);
  const span = first != null && last != null
    ? `${exactDate(first)} → ${exactDate(last)} (${durationLabel(last - first)})`
    : 'No time span';
  const summary = element('div', '', 'stats-summary');
  summary.append(
    element('span', fixLabel(payload.total_points)),
    element('span', `${distance.toFixed(2)} km`),
    element('span', span),
  );
  const breakdown = element('div', '', 'stats-devices');
  for (const device of payload.devices) {
    const item = element('span', '', 'stats-device');
    const swatch = element('span', '', 'trail-swatch');
    swatch.style.background = explorerColor(device.id);
    const sourceSummary = Object.entries(device.sources)
      .map(([name, count]) => `${sourceName(name)}: ${count}`).join(', ');
    const fixes = device.raw_count !== device.count
      ? `${device.count} of ${device.raw_count} fixes`
      : fixLabel(device.count);
    item.append(swatch, element('strong', device.name), element('small',
      `${fixes} · ${device.distance_km.toFixed(2)} km · ${sourceSummary}`));
    breakdown.append(item);
  }
  bar.replaceChildren(summary, breakdown);
  if (!payload.total_points) bar.append(element('p', 'No fixes match the active filters.', 'muted'));
}

function groupHistoryByDevice() {
  const groups = new Map();
  for (const point of explorer.points) {
    if (!groups.has(point.device_id)) groups.set(point.device_id, {color: point.color, points: []});
    groups.get(point.device_id).points.push(point);
  }
  return [...groups.values()];
}

function pointPopup(point) {
  const box = element('div', '', 'point-popup');
  box.append(element('strong', point.device_name));
  const details = element('dl');
  for (const [label, value] of [
    ['Time', exactDate(point.ts)],
    ['Source', sourceName(point.source)],
    ['Accuracy', point.accuracy_m == null ? '-' : `±${point.accuracy_m} m`],
    ['Battery', point.battery == null ? '-' : `${point.battery}%`],
    ['Coordinates', `${point.lat.toFixed(6)}, ${point.lon.toFixed(6)}`],
  ]) details.append(element('dt', label), element('dd', value));
  box.append(details);
  const links = element('div', '', 'actions');
  for (const [label, href] of [
    ['OSM', `https://www.openstreetmap.org/?mlat=${point.lat}&mlon=${point.lon}#map=15/${point.lat}/${point.lon}`],
    ['Google Maps', `https://www.google.com/maps?q=${point.lat},${point.lon}`],
  ]) {
    const link = element('a', label, 'link-button');
    link.href = href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    links.append(link);
  }
  box.append(links);
  return box;
}

function renderHistoryMap(fit = false) {
  explorer.trails?.clearLayers();
  $('history-offline').replaceChildren();
  if (!explorer.points.length) return;
  if (explorer.offline || !explorer.map) {
    const canvas = element('canvas', '', 'offline-trail');
    canvas.setAttribute('aria-hidden', 'true');
    canvas.width = $('history-offline').clientWidth || 600;
    canvas.height = $('history-offline').clientHeight || 400;
    const context = canvas.getContext('2d');
    context.lineWidth = 2;
    for (const group of groupHistoryByDevice()) {
      context.strokeStyle = group.color;
      context.beginPath();
      group.points.forEach((point, index) => {
        const x = (point.lon + 180) * canvas.width / 360;
        const y = (90 - point.lat) * canvas.height / 180;
        if (index && Math.abs(group.points[index - 1].lon - point.lon) < 180) context.lineTo(x, y);
        else context.moveTo(x, y);
      });
      context.stroke();
    }
    $('history-offline').append(canvas);
    renderPlaybackHead();
    return;
  }
  const bounds = [];
  for (const group of groupHistoryByDevice()) {
    const coords = [];
    for (const point of group.points) {
      const previousLon = coords.at(-1)?.[1] ?? point.lon;
      const lon = point.lon + 360 * Math.round((previousLon - point.lon) / 360);
      coords.push([point.lat, lon, point]);
    }
    if (coords.length >= 2) {
      L.polyline(coords.map(([lat, lon]) => [lat, lon]), {
        color: group.color, weight: 3, opacity: .85,
      }).addTo(explorer.trails);
    }
    coords.forEach(([lat, lon, point], index) => {
      const endpoint = index === 0 || index === coords.length - 1;
      const marker = L.circleMarker([lat, lon], {
        radius: endpoint ? 6 : 3.5, color: group.color,
        fillColor: endpoint ? 'var(--k-text-primary)' : group.color,
        fillOpacity: endpoint ? 1 : .75, weight: 2,
      }).addTo(explorer.trails);
      marker.bindPopup(pointPopup(point));
      marker.bindTooltip(`${point.device_name} · ${exactDate(point.ts)}`);
    });
    bounds.push(...coords.map(([lat, lon]) => [lat, lon]));
  }
  if (fit && bounds.length) explorer.map.fitBounds(bounds, {padding: [45, 45], maxZoom: 16});
  renderPlaybackHead();
}

function renderPlaybackControls() {
  const scrubber = $('history-scrubber');
  scrubber.min = '0';
  scrubber.max = String(Math.max(0, explorer.points.length - 1));
  scrubber.disabled = !explorer.points.length;
  $('history-play').disabled = !explorer.points.length;
  renderPlaybackHead();
}

function renderPlaybackHead() {
  const point = explorer.points[explorer.index];
  $('history-scrubber').value = String(explorer.index);
  explorer.playbackLayer?.clearLayers();
  $('history-offline').querySelector('.trail-point')?.remove();
  if (!point) { $('history-readout').textContent = ''; return; }
  $('history-readout').textContent =
    `${exactDate(point.ts)} · ${point.device_name} · ${point.lat.toFixed(5)}, ${point.lon.toFixed(5)}`;
  if (explorer.offline || !explorer.map) {
    const marker = element('span', '◆', 'offline-marker trail-point');
    marker.style.color = point.color;
    position(marker, point.lat, point.lon);
    $('history-offline').append(marker);
    return;
  }
  const coords = [point.lat, point.lon];
  if (point.accuracy_m > 0) {
    L.circle(coords, {
      radius: Math.min(point.accuracy_m, 2000000), color: point.color,
      weight: 1, fillOpacity: .12, interactive: false,
    }).addTo(explorer.playbackLayer);
  }
  L.circleMarker(coords, {
    radius: 8, color: 'var(--k-text-primary)', fillColor: point.color, fillOpacity: 1, weight: 2,
  }).addTo(explorer.playbackLayer);
}

function togglePlayback() {
  if (!explorer.points.length) return;
  if (explorer.playing) { stopPlayback(); return; }
  if (explorer.index >= explorer.points.length - 1) explorer.index = 0;
  explorer.playing = true;
  $('history-play').textContent = '❚❚ Pause';
  schedulePlayback();
}

function schedulePlayback() {
  clearTimeout(explorer.timer);
  const speed = Number($('history-speed').value) || 1;
  explorer.timer = setTimeout(() => {
    if (!explorer.playing || !explorer.open || !explorer.points.length) return;
    explorer.index = (explorer.index + 1) % explorer.points.length;
    renderPlaybackHead();
    schedulePlayback();
  }, Math.max(20, 500 / speed));
}

function stopPlayback() {
  explorer.playing = false;
  clearTimeout(explorer.timer);
  explorer.timer = null;
  $('history-play').textContent = '▶ Play';
}

async function exportHistory(format) {
  try {
    const response = await fetch('/api/admin/history/export?' + historyParams(true, format), {
      cache: 'no-store', credentials: 'same-origin', signal: AbortSignal.timeout(60000),
    });
    if (!response.ok) {
      const detail = await response.json().catch(() => ({}));
      if (response.status === 401) signedOut();
      throw new Error(detail.detail || 'Export failed');
    }
    const blob = await response.blob();
    const named = /filename="?([^";]+)"?/.exec(response.headers.get('Content-Disposition') || '');
    const url = URL.createObjectURL(blob);
    const link = element('a');
    link.href = url;
    link.download = named ? named[1] : `find-history.${format}`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    notify(`Exported ${format.toUpperCase()}`);
  } catch (error) { notify(error.message); }
}

function toggleFleet(open = $('fleet').hidden) {
  $('fleet').hidden = !open;
  $('fleet-toggle').setAttribute('aria-expanded', String(open));
  if (open && matchMedia('(max-width: 700px)').matches) {
    closeDetail();
    closeHistory();
  }
}

function field(label, name, config = {}) {
  const wrapper = element('label', label);
  const input = element(config.options ? 'select' : config.multiline ? 'textarea' : 'input');
  input.setAttribute('aria-label', label);
  input.name = name;
  if (config.options) options(input, config.options);
  else if (!config.multiline) input.type = config.type || 'text';
  if (config.required) input.required = true;
  if (config.max) input.maxLength = config.max;
  if (config.type === 'number') {
    input.min = 15;
    input.max = 604800;
  }
  input.value = config.value ?? '';
  if (config.type === 'checkbox') input.checked = Boolean(config.value);
  wrapper.append(input);
  return wrapper;
}

function form(fields, label, action) {
  const node = element('form', '', 'form-grid');
  node.append(...fields);
  const submit = element('button', label, 'primary');
  submit.type = 'submit';
  node.append(submit);
  node.addEventListener('submit', async (event) => {
    event.preventDefault();
    submit.disabled = true;
    try { await action(new FormData(node)); }
    catch (error) { notify(error.message); }
    finally { submit.disabled = false; }
  });
  return node;
}

function deviceForm(device = {}) {
  const fields = [
    field('Name', 'name', {required: true, max: 100, value: device.name}),
    field('Category', 'category', {options: Object.entries(categories).map(([id, [label]]) => [id, label]),
      value: device.category || 'other'}),
    field('Expected interval (seconds)', 'expected_interval_s',
      {type: 'number', required: true, value: device.expected_interval_s ?? 900}),
    field('BLE beacon ID', 'beacon_id', {max: 128, value: device.beacon_id}),
    field('Notes', 'notes', {multiline: true, max: 2000, value: device.notes}),
  ];
  const category = fields[1].querySelector('select');
  const beaconField = fields[3];
  function toggle() {
    beaconField.hidden = category.value !== 'ble_tag';
    beaconField.querySelector('input').disabled = beaconField.hidden;
  }
  category.addEventListener('change', toggle);
  toggle();
  return form(fields, device.id ? 'Save device' : 'Add device', async (data) => {
    const record = Object.fromEntries(data);
    record.beacon_id = record.beacon_id || null;
    record.expected_interval_s = Number(record.expected_interval_s);
    await api(device.id ? `devices/${device.id}` : 'devices', device.id ? 'PUT' : 'POST', record);
    await showManagement('devices');
    await refresh();
  });
}

function connectorForm(devices, connector = {}) {
  const fields = [
    field('Name', 'name', {required: true, max: 100, value: connector.name}),
    field('Protocol', 'protocol', {options: Object.entries(protocolNames), value: connector.protocol || 'owntracks'}),
    field('Target device', 'device_id', {options: devices.map(({id, name}) => [id, name]),
      value: connector.device_id || devices[0]?.id, required: true}),
    field('External ID (optional)', 'external_id', {max: 256, value: connector.external_id}),
    field('Enabled', 'enabled', {type: 'checkbox', value: connector.enabled ?? true}),
  ];
  return form(fields, connector.id ? 'Save connector' : 'Add connector', async (data) => {
    const record = Object.fromEntries(data);
    record.external_id = record.external_id || null;
    record.enabled = data.has('enabled');
    await api(connector.id ? `connectors/${connector.id}` : 'connectors', connector.id ? 'PUT' : 'POST', record);
    await showManagement('connectors');
  });
}

function managementItem(label, subtitle, controls = []) {
  const row = element('div', '', 'management-row');
  const identity = element('div', '', 'identity');
  identity.append(element('strong', label), element('div', subtitle, 'muted'));
  row.append(identity, ...controls);
  return row;
}

function disclosure(label, content) {
  const box = element('details');
  box.append(element('summary', label), content);
  return box;
}

function removeButton(label, tab, id, question) {
  return button(label, async () => {
    if (!confirm(question)) return;
    try {
      await api(`${tab}/${id}`, 'DELETE');
      await showManagement(tab);
      if (tab === 'devices') await refresh();
    } catch (error) { notify(error.message); }
  }, 'danger');
}

function copyButton(value, label = 'Copy') {
  return button(label, async () => {
    try { await navigator.clipboard.writeText(value); notify('Copied'); }
    catch { notify('Clipboard unavailable. Select and copy the text.'); }
  });
}

function setupSnippets() {
  const origin = window.location.origin;
  const command = (endpoint, json) => `curl --fail-with-body '${origin}${endpoint}' \\\n  -H "Authorization: Bearer \$FIND_TOKEN" -H 'Content-Type: application/json' \\\n  --data '${json}'`;
  const snippets = {
    'Sovereign HTTP': command('/api/v1/checkin', '{"lat":10.25,"lon":20.5,"accuracy_m":15}'),
    'Linux collector': `FIND_URL='${origin}' ./linux-checkin.sh\n# Load FIND_TOKEN from a mode-600 environment file before running.`,
    'Android / Termux': `FIND_URL='${origin}' ./termux-checkin.sh\n# Set FIND_TOKEN in ~/.config/find/client.env for scheduled jobs.\ntermux-job-scheduler --script "$HOME/bin/termux-checkin.sh" --period-ms 900000 --persisted true --battery-not-low false`,
    'OwnTracks HTTP': `URL: ${origin}/ingest/owntracks\nHTTP authentication: username find, password = device or OwnTracks connector token.\n${command('/ingest/owntracks', '{"_type":"location","lat":10.25,"lon":20.5}')}`,
    'Traccar OsmAnd': `curl --fail-with-body -H "Authorization: Bearer \$FIND_TOKEN" \\\n  '${origin}/ingest/osmand?id=tracker-1&lat=10.25&lon=20.5&batt=90'\nConfigure the same header in your client or a trusted forwarding proxy.`,
    'GoogleFindMyToolsWebUi': `Custom HTTP forwarder: POST ${origin}/ingest/fmdn\nAuthorization: Bearer <FMDN connector token>\nContent-Type: application/json\n{"device_id":"{{tracker_id}}","lat":{{latitude}},"lon":{{longitude}},"timestamp":{{google_timestamp}},"battery":"{{battery_pct}}","status":"{{status}}"}`,
    'FMD Server bridge': `Forward a decoded report from your trusted FMD client:\n${command('/ingest/fmd', '{"device_id":"tracker-1","latitude":10.25,"longitude":20.5,"accuracy":15,"battery":90}')}`,
  };
  return disclosure('Setup snippets', Object.entries(snippets).reduce((section, [title, code]) => {
    const content = element('div');
    content.append(element('pre', code), copyButton(code));
    section.append(disclosure(title, content));
    return section;
  }, element('div')));
}

async function showManagement(tab, reveal = null) {
  if (!$('manage').open) return;
  const version = ++managementVersion;
  managementTab = tab;
  const root = $('management');
  root.replaceChildren(element('p', 'Loading…', 'muted'));
  for (const control of $('tabs').querySelectorAll('button')) {
    control.setAttribute('aria-pressed', String(control.dataset.tab === tab));
  }
  try {
    let records, devices, connectors, bridges;
    if (tab === 'tokens') [records, devices, connectors] = await Promise.all(['tokens', 'devices', 'connectors'].map((path) => api(path)));
    if (tab === 'connectors') [records, devices, bridges] = await Promise.all(['connectors', 'devices', 'bridges'].map((path) => api(path)));
    if (tab === 'anchors') [records, devices] = await Promise.all(['anchors', 'devices'].map((path) => api(path)));
    if (tab === 'devices' || tab === 'activity') records = await api(tab === 'activity' ? 'events' : 'devices');
    if (version !== managementVersion || !$('manage').open) return;
    root.replaceChildren();
    if (tab === 'devices') {
      root.append(deviceForm());
      for (const device of records) {
        root.append(managementItem(device.name, `${categories[device.category][0]} · ${device.expected_interval_s}s`, [
          disclosure('Edit', deviceForm(device)),
          removeButton('Delete', tab, device.id, `Delete ${device.name} and its history, tokens and commands?`),
        ]));
      }
    } else if (tab === 'tokens') {
      if (reveal) {
        const panel = element('section');
        panel.append(element('h3', 'Copy this token now'), element('pre', reveal),
          copyButton(reveal, 'Copy token'), button('Dismiss', () => panel.remove()));
        root.append(panel);
      }
      const scopes = [
        ...devices.map((d) => [`device_id:${d.id}`, `Device · ${d.name}`]),
        ...connectors.map((c) => [`connector_id:${c.id}`, `Connector · ${c.name}`]),
      ];
      if (scopes.length) root.append(form([
        field('Label', 'label', {required: true, max: 100}),
        field('Scope', 'scope', {options: scopes, value: scopes[0][0], required: true}),
      ], 'Create token', async (data) => {
        const [kind, id] = data.get('scope').split(':');
        const result = await api('tokens', 'POST', {label: data.get('label'), [kind]: id});
        await showManagement('tokens', result.token);
      }));
      else root.append(element('p', 'Add a device before creating a token.', 'muted'));
      for (const token of records) {
        const scope = devices.find((d) => d.id === token.device_id)?.name ||
          connectors.find((c) => c.id === token.connector_id)?.name || 'Unknown';
        const controls = [];
        if (!token.revoked_at) {
          controls.push(disclosure('Rename', form([
            field('Label', 'label', {required: true, max: 100, value: token.label}),
          ], 'Save label', async (data) => {
            await api(`tokens/${token.id}`, 'PATCH', {label: data.get('label')});
            await showManagement('tokens');
          })), removeButton('Revoke', tab, token.id, `Revoke ${token.label}?`));
        }
        root.append(managementItem(token.label, `${token.prefix}… · ${scope}${token.revoked_at ? ' · Revoked' : ''}`, controls));
      }
    } else if (tab === 'anchors') {
      const gpsDev = devices.find((d) => d.source === 'gps' && d.lat != null);
      const anchorFields = [
        field('Location name', 'name', {required: true, max: 100}),
        field('Latitude', 'lat', {required: true, value: gpsDev ? String(gpsDev.lat) : ''}),
        field('Longitude', 'lon', {required: true, value: gpsDev ? String(gpsDev.lon) : ''}),
        field('Accuracy (m)', 'accuracy_m', {value: '30'}),
        field('Capture network from device', 'from_device_id', {
          options: [['', 'None (manual)'], ...devices.map(({id, name}) => [id, name])],
          value: devices.find((d) => d.category === 'laptop' || d.category === 'server')?.id || '',
        }),
      ];
      root.append(form(anchorFields, 'Save known location', async (data) => {
        const body = {
          name: data.get('name'),
          lat: Number(data.get('lat')),
          lon: Number(data.get('lon')),
          accuracy_m: Number(data.get('accuracy_m') || 30),
          from_device_id: data.get('from_device_id') || null,
        };
        await api('anchors', 'POST', body);
        await showManagement('anchors');
        notify('Known location saved.');
      }));
      for (const a of records) {
        const stats = `${a.lat.toFixed(5)}, ${a.lon.toFixed(5)} · ±${Math.round(a.accuracy_m)} m · ` +
          `${a.bssids.length} BSSIDs · ${a.gateway_macs.length} GW · ${a.public_ips.length} IPs` +
          (a.auto_learned ? ' · Auto-learned' : '');
        root.append(managementItem(a.name, stats, [
          removeButton('Delete', 'anchors', a.id, `Delete known location "${a.name}"?`),
        ]));
      }
      if (!records.length) root.append(element('p', 'No known locations yet. Phone GPS fixes auto-learn nearby networks, or add a site above.', 'muted'));
    } else if (tab === 'connectors') {
      if (bridges) {
        const origin = window.location.origin;
        const fmdInfo = bridges.fmd?.up ? `Online · Android FMD Server URL: ${origin}/fmd` : 'Internal bridge offline';
        const fmdLink = element('a', 'Open FMD (/fmd/)', 'link-button');
        fmdLink.href = '/fmd/'; fmdLink.target = '_blank'; fmdLink.rel = 'noopener';
        root.append(managementItem('Unified FMD Server', fmdInfo, bridges.fmd?.configured ? [fmdLink] : []));
        const fmdnInfo = bridges.fmdn?.up ? `Online · Forwarder target: http://find:8080/ingest/fmdn` : 'Internal bridge offline';
        const fmdnLink = element('a', 'Open Find Hub Bridge', 'link-button');
        fmdnLink.href = '/api/admin/bridges/fmdn/'; fmdnLink.target = '_blank'; fmdnLink.rel = 'noopener';
        root.append(managementItem('Unified Google Find Hub Bridge', fmdnInfo, bridges.fmdn?.configured ? [fmdnLink] : []));
      }
      root.append(setupSnippets());
      if (devices.length) root.append(connectorForm(devices));
      else root.append(element('p', 'Add a target device before creating a connector.', 'muted'));
      for (const connector of records) {
        const name = devices.find((device) => device.id === connector.device_id)?.name;
        root.append(managementItem(connector.name,
          `${protocolNames[connector.protocol]} · ${name} · ${connector.enabled ? 'Enabled' : 'Disabled'}`, [
            disclosure('Edit', connectorForm(devices, connector)),
            removeButton('Delete', tab, connector.id, `Delete ${connector.name} and its tokens?`),
          ]));
      }
    } else {
      for (const item of records) root.append(managementItem(item.action.replaceAll('_', ' '),
        [date(item.ts), item.target, item.detail].filter(Boolean).join(' · ')));
      if (!records.length) root.append(element('p', 'No activity yet.', 'muted'));
    }
  } catch (error) {
    if (version === managementVersion && $('manage').open) root.replaceChildren(element('p', error.message, 'error'));
  }
}

$('login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const submit = event.submitter;
  submit.disabled = true;
  const err = $('login-error');
  err.className = 'k-login-error';
  err.textContent = '';
  try { await signedIn(await api('login', 'POST', Object.fromEntries(new FormData(event.currentTarget)))); }
  catch (error) { err.className = 'k-login-error show'; err.textContent = error.message; }
  finally { submit.disabled = false; }
});
$('logout').addEventListener('click', async () => {
  try { await api('logout', 'POST'); signedOut(); }
  catch (error) { if (csrf) notify(error.message); }
});
$('fleet-toggle').addEventListener('click', () => toggleFleet());
$('fit').addEventListener('click', fitDevices);
$('layer').addEventListener('change', applyLayer);
function openBridge(title, url) {
  $('bridge-title').textContent = title;
  $('bridge-frame').src = url;
  $('bridge-modal').showModal();
}

$('bridge-close').addEventListener('click', () => {
  $('bridge-frame').src = 'about:blank';
  $('bridge-modal').close();
});
$('bridge-modal').addEventListener('close', () => { $('bridge-frame').src = 'about:blank'; });
$('manage-open').addEventListener('click', () => { $('manage').showModal(); showManagement(managementTab); });
$('manage-close').addEventListener('click', () => $('manage').close());
$('manage').addEventListener('close', () => { managementVersion++; $('management').replaceChildren(); });
$('tabs').addEventListener('click', (event) => {
  const target = event.target.closest('button[data-tab]');
  if (target) showManagement(target.dataset.tab);
});
options($('category'), [['', 'All categories'], ...Object.entries(categories).map(([id, [label]]) => [id, label])]);
options($('source'), [['', 'All sources'], ...Object.entries(sources), ['none', 'No fix']]);
for (const id of ['search', 'category', 'source']) $(id).addEventListener('input', renderFleet);
const leafletCss = $('leaflet-css');
leafletCss.media = 'all';
window.addEventListener('resize', () => { if (explorer.open) renderHistoryMap(false); });
initExplorerControls();
api('session').then(signedIn).catch(() => { $('login').hidden = false; setLoginChrome(true); });

/**
/**
 * k-ui - M1 Flux Fluide / V2 Coins Degrades: persistent π particle field (fluid ES module port).
 * Centered sculptural pi.svg silhouette or short text; same π travel along organic
 * Bézier arcs (band spatial pairing, soft mitosis / fusion, no blink).
 * Settled background π are 100% grid-aligned, immutable and uniformly opaque.
 * Locked geometry: 13.5px π glyphs on a 15px grid, prefers-reduced-motion aware.
 */
const PI_SVG_PATH = "M 8 18 C 12 10 20 8 30 8 L 92 8 L 92 22 L 74 22 L 72 64 C 72 72 75 76 80 76 C 84 76 87 74 89 71 L 92 81 C 87 86 81 88 73 88 C 61 88 55 80 56 64 L 58 22 L 38 22 L 34 68 C 33 78 29 85 21 88 L 12 80 C 18 76 20 70 21 61 L 24 22 L 19 22 C 14 22 11 25 9 29 L 4 24 Z";
const PI_VIEWBOX = { w: 100, h: 90 };

const FRAME_SELECTOR = ".k-card, .card, .k-btn, .btn-primary, .btn-ghost, [data-pi-frame], .btn, .nav-item, .st-btn, .st-cap, .device-row";
const FRAME_PAD = 9;
const FRAME_MAX = 24;
const FRAME_EDGE_FADE = 0.35;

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

function frameSlots(rect, count, pad = FRAME_PAD) {
  const x0 = rect.left - pad;
  const y0 = rect.top - pad;
  const w = rect.width + pad * 2;
  const h = rect.height + pad * 2;
  const slots = [
    { x: Math.round(x0), y: Math.round(y0), fade: 1 },
    { x: Math.round(x0 + w), y: Math.round(y0), fade: 1 },
    { x: Math.round(x0 + w), y: Math.round(y0 + h), fade: 1 },
    { x: Math.round(x0), y: Math.round(y0 + h), fade: 1 },
  ];
  const rest = Math.max(0, count - 4);
  const perim = 2 * (w + h);
  for (let i = 0; i < rest; i++) {
    const d = ((i + 0.5) / rest) * perim;
    let x, y, u;
    if (d < w) { x = x0 + d; y = y0; u = d / w; }
    else if (d < w + h) { x = x0 + w; y = y0 + (d - w); u = (d - w) / h; }
    else if (d < 2 * w + h) { x = x0 + w - (d - w - h); y = y0 + h; u = (d - w - h) / w; }
    else { x = x0; y = y0 + h - (d - 2 * w - h); u = (d - 2 * w - h) / h; }
    const edgeDist = 1 - Math.abs(2 * u - 1);
    slots.push({ x: Math.round(x), y: Math.round(y), fade: 1 - FRAME_EDGE_FADE * edgeDist });
  }
  return slots;
}

function makeParticle(sx, sy, tx, ty, sa, ta, curl, delay, role) {
  return {
    sx, sy, tx, ty,
    x: sx, y: sy,
    sa, ta, alpha: sa,
    curl, delay, role,
    detached: false, returning: false,
    fx: tx, fy: ty, ffade: 1,
    fsx: sx, fsy: sy,
    ft: 0,
  };
}

function initPiField(canvas, options = {}) {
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
    piAlpha = Math.min(0.65, parseFloat(style.getPropertyValue("--k-pi-alpha")) || 0.25);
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
        // Binary mask hit: w = 1.0 for every π, zero anti-aliasing opacity variation.
        if (data[idx * 4 + 3] > 90 && hash2d(c + 13, r + 7) <= 0.93) {
          pts.push({ x: Math.round(c * cellPx + ox), y: Math.round(r * cellPx + oy) });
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
      particles = targets.map((t) => makeParticle(t.x, t.y, t.x, t.y, 1, 1, 0, 0, "keep"));
      morphStart = now;
      morphDur = 1350;
      if (reducedMotion) drawFrame(0);
      return;
    }

    const sources = spatialSort(
      alive.map((p) => ({ x: p.x, y: p.y, alpha: p.alpha })),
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
      next.push(makeParticle(s.x, s.y, t.x, t.y, s.alpha, 1, curl, delay, "keep"));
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
    const slots = frameSlots(rect, chosen.length)
      .sort((a, b) => angleOf(a.y, a.x) - angleOf(b.y, b.x));

    chosen.forEach((p, idx) => {
      p.detached = true;
      p.returning = false;
      p.fsx = p.x;
      p.fsy = p.y;
      p.fx = slots[idx].x;
      p.fy = slots[idx].y;
      p.ffade = slots[idx].fade;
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
      let bx, by;

      if (reducedMotion) {
        bx = p.tx;
        by = p.ty;
        p.alpha = p.ta;
      } else {
        const rawT = Math.max(0, Math.min(1, (now - morphStart - p.delay) / morphDur));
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
        // Same background color, gentle corner-to-edge-center fade, never above baseAlpha.
        const a = piAlpha * (1 + (p.ffade - 1) * et);
        ctx.fillStyle = `rgba(${piRgb}, ${a.toFixed(3)})`;
        ctx.fillText("π", Math.round(p.x), Math.round(p.y));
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
      // 100% uniform opacity on every settled motif π (w = 1.0, zero shimmer).
      const a = piAlpha * p.alpha;
      ctx.fillStyle = `rgba(${piRgb}, ${a.toFixed(3)})`;
      ctx.fillText("π", Math.round(p.x), Math.round(p.y));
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
  const onWindowLeave = () => releaseFrame();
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
if (document.getElementById("pi-canvas")) initPiField(document.getElementById("pi-canvas"));
