const $ = (id) => document.getElementById(id);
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
const colors = {fresh: '#54e0aa', stale: '#f0bf6a', old: '#8b9db6'};
let csrf, fleet = [], selected, poll, noticeTimer, refreshing = false, sessionVersion = 0;
let map, markers, trail, tiles, mapAttempt, tileCount = 0;
let history = [], pointIndex = 0, selectionVersion = 0;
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
  const result = response.status === 204 ? null : await response.json();
  if (!response.ok) {
    if (response.status === 401 && path !== 'login') signedOut();
    const retry = response.headers.get('Retry-After');
    throw new Error(retry ? `${result.detail} (${retry}s)` : result.detail || 'Request failed');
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
  map?.remove();
  map = markers = trail = tiles = undefined;
  $('offline').replaceChildren();
  $('workspace').hidden = true;
  $('login').hidden = false;
  $('login-form').elements.password.value = '';
  $('login-form').elements.username.focus();
}

async function signedIn(session) {
  csrf = session.csrf;
  sessionVersion++;
  $('login').hidden = true;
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

function durationLabel(seconds) {
  const units = [[3600, 'h'], [60, 'm'], [1, 's']];
  return units.flatMap(([size, unit]) => {
    const count = Math.floor(seconds / size);
    seconds %= size;
    return count ? [`${count}${unit}`] : [];
  }).join(' ');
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
  renderTrail();
  fitDevices();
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
  if ($('map').hidden) renderTrail();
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
    else field.textContent = value ?? '—';
    return [element('dt', label), field];
  }));
}

function renderTelemetry() {
  const device = fleet.find(({id}) => id === selected);
  if (!device || !$('telemetry')) return;
  $('device-name').textContent = device.name;
  const battery = element('span', device.battery_pct == null ? '—' :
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
  selectionVersion++;
  selected = undefined;
  history = [];
  trail?.clearLayers();
  $('offline').querySelector('.trail-point')?.remove();
  $('offline').querySelector('canvas')?.remove();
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
  historyControls.append(button('History Trail', () => loadHistory(id, Number(range.value))), range);
  range.addEventListener('change', () => loadHistory(id, Number(range.value)));
  const playback = element('div');
  playback.id = 'playback';
  detail.append(header, telemetry, notes, directions, actions, commands, historyControls, playback);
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

async function loadHistory(id, hours) {
  const version = ++selectionVersion;
  try {
    const result = await api(`devices/${id}/history?hours=${hours}`);
    if (selected !== id || version !== selectionVersion) return;
    history = result;
    pointIndex = Math.max(0, history.length - 1);
    const playback = $('playback');
    playback.replaceChildren();
    if (!history.length) playback.append(element('p', 'No fixes in this range.', 'muted'));
    else {
      const input = element('input');
      input.type = 'range';
      input.setAttribute('aria-label', 'History playback');
      input.min = 0;
      input.max = history.length - 1;
      input.value = pointIndex;
      const stamp = element('p');
      stamp.id = 'history-position';
      playback.append(input, stamp);
      input.addEventListener('input', () => {
        pointIndex = Number(input.value);
        renderTrail();
      });
    }
    renderTrail(true);
  } catch (error) { notify(error.message); }
}

function renderTrail(fit = false) {
  trail?.clearLayers();
  $('offline').querySelector('.trail-point')?.remove();
  $('offline').querySelector('canvas')?.remove();
  if (!history.length) return;
  const point = history[pointIndex];
  $('history-position').textContent = `${date(point.ts)} · ${sources[point.source]} · ${point.lat.toFixed(5)}, ${point.lon.toFixed(5)}`;
  if (!map || $('map').hidden) {
    const canvas = element('canvas', '', 'offline-trail');
    canvas.setAttribute('aria-hidden', 'true');
    canvas.width = $('offline').clientWidth;
    canvas.height = $('offline').clientHeight;
    const context = canvas.getContext('2d');
    context.strokeStyle = '#a5bcec';
    context.lineWidth = 2;
    context.beginPath();
    for (let index = 0; index < history.length; index++) {
      const {lat, lon} = history[index];
      const x = (lon + 180) * canvas.width / 360;
      const y = (90 - lat) * canvas.height / 180;
      if (index && Math.abs(history[index - 1].lon - lon) < 180) context.lineTo(x, y);
      else context.moveTo(x, y);
    }
    context.stroke();
    const marker = element('span', '◆', 'offline-marker trail-point');
    position(marker, point.lat, point.lon);
    $('offline').prepend(canvas);
    $('offline').append(marker);
    return;
  }
  const coords = [];
  for (const item of history) {
    const previousLon = coords.at(-1)?.[1] ?? item.lon;
    const lon = item.lon + 360 * Math.round((previousLon - item.lon) / 360);
    coords.push([item.lat, lon]);
  }
  const poly = L.polyline(coords, {color: '#a5bcec', weight: 3, opacity: .8}).addTo(trail);
  L.circleMarker(coords[pointIndex], {radius: 7, color: '#edf4ff', fillOpacity: .8}).addTo(trail);
  if (fit) map.fitBounds(poly.getBounds(), {padding: [60, 60], maxZoom: 15});
}

function toggleFleet(open = $('fleet').hidden) {
  $('fleet').hidden = !open;
  $('fleet-toggle').setAttribute('aria-expanded', String(open));
  if (open && matchMedia('(max-width: 700px)').matches) closeDetail();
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
        notify('Known location saved — matching devices will resolve here on next check-in');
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
  $('login-error').textContent = '';
  try { await signedIn(await api('login', 'POST', Object.fromEntries(new FormData(event.currentTarget)))); }
  catch (error) { $('login-error').textContent = error.message; }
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
window.addEventListener('resize', () => { if ($('map').hidden && history.length) renderTrail(); });
api('session').then(signedIn).catch(() => { $('login').hidden = false; });
