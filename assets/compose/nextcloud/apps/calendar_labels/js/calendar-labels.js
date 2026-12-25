(function (root) {
  'use strict';

  /* =========================================================================
   * 1. Pure Core Logic (exported for unit tests, 100% browser/Node agnostic)
   * ========================================================================= */

  const DEFAULT_SETTINGS = {
    defaultStartTime: '07:00',
    defaultEndTime: '10:00',
    defaultReminders: ['-P7D', '-P1D', '-PT1H'],
    timezone: 'Europe/Paris',
    crossCuttingTags: ['Deadline'],
    syncCategoriesFromBrackets: true,
    filterMode: 'OR', // 'OR' | 'AND'
  };

  /**
   * Unfold RFC 5545 folded lines (CRLF/LF followed by space or tab).
   */
  function unfoldIcs(icsText) {
    return String(icsText || '').replace(/\r?\n[ \t]/g, '');
  }

  /**
   * Unescape RFC 5545 TEXT values.
   */
  function unescapeIcsText(val) {
    return String(val || '')
      .replace(/\\n/gi, '\n')
      .replace(/\\,/g, ',')
      .replace(/\\;/g, ';')
      .replace(/\\\\/g, '\\');
  }

  /**
   * Escape RFC 5545 TEXT values.
   */
  function escapeIcsText(val) {
    return String(val || '')
      .replace(/\\/g, '\\\\')
      .replace(/;/g, '\\;')
      .replace(/,/g, '\\,')
      .replace(/\r?\n/g, '\\n');
  }

  /**
   * Parse an ICS date/datetime string into a JS Date + metadata.
   */
  function parseIcsDate(raw) {
    if (!raw) return null;
    const clean = raw.trim();
    const mDate = /^(\d{4})(\d{2})(\d{2})$/.exec(clean);
    if (mDate) {
      return {
        date: new Date(Number(mDate[1]), Number(mDate[2]) - 1, Number(mDate[3]), 0, 0, 0),
        allDay: true,
        isoDate: `${mDate[1]}-${mDate[2]}-${mDate[3]}`,
      };
    }
    const mDT = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z?)$/.exec(clean);
    if (mDT) {
      const y = Number(mDT[1]);
      const mo = Number(mDT[2]) - 1;
      const d = Number(mDT[3]);
      const h = Number(mDT[4]);
      const mi = Number(mDT[5]);
      const s = Number(mDT[6]);
      const dt = mDT[7] === 'Z' ? new Date(Date.UTC(y, mo, d, h, mi, s)) : new Date(y, mo, d, h, mi, s);
      return {
        date: dt,
        allDay: false,
        isoDate: `${mDT[1]}-${mDT[2]}-${mDT[3]}`,
      };
    }
    return null;
  }

  /**
   * Extract VEVENT objects from raw ICS text.
   */
  function parseIcsEvents(icsText, calendarMeta) {
    const unfolded = unfoldIcs(icsText);
    const events = [];
    const blocks = unfolded.match(/BEGIN:VEVENT[\s\S]*?END:VEVENT/g) || [];
    for (const block of blocks) {
      const lines = block.split(/\r?\n/);
      let uid = '';
      let summary = '';
      let description = '';
      let dtstartRaw = '';
      let dtendRaw = '';
      const categories = [];
      let inAlarm = false;

      for (const line of lines) {
        if (line === 'BEGIN:VALARM') {
          inAlarm = true;
          continue;
        }
        if (line === 'END:VALARM') {
          inAlarm = false;
          continue;
        }
        if (inAlarm) continue;

        const colonIdx = line.indexOf(':');
        if (colonIdx === -1) continue;
        const propPart = line.slice(0, colonIdx);
        const value = line.slice(colonIdx + 1);
        const propName = propPart.split(';')[0].toUpperCase();

        if (propName === 'UID') uid = value.trim();
        else if (propName === 'SUMMARY') summary = unescapeIcsText(value);
        else if (propName === 'DESCRIPTION') description = unescapeIcsText(value);
        else if (propName === 'DTSTART') dtstartRaw = value.trim();
        else if (propName === 'DTEND') dtendRaw = value.trim();
        else if (propName === 'CATEGORIES') {
          for (const c of value.split(',')) {
            const trimmed = unescapeIcsText(c).trim();
            if (trimmed) categories.push(trimmed);
          }
        }
      }

      const start = parseIcsDate(dtstartRaw);
      const end = parseIcsDate(dtendRaw);
      events.push({
        uid: uid || `${summary}-${dtstartRaw}`,
        summary,
        description,
        start: start ? start.date : null,
        end: end ? end.date : null,
        allDay: start ? start.allDay : false,
        isoDate: start ? start.isoDate : '',
        categories,
        calendarId: calendarMeta ? calendarMeta.id : '',
        calendarName: calendarMeta ? calendarMeta.name : '',
        calendarColor: calendarMeta ? calendarMeta.color : '#0082c9',
        href: calendarMeta ? calendarMeta.href || '' : '',
      });
    }
    return events;
  }

  /**
   * Parse labels from an event's SUMMARY and CATEGORIES into:
   * - paths: array of hierarchical paths (e.g. [['Academic', 'X', '3A']])
   * - crossTags: cross-cutting tags (e.g. ['Deadline'])
   * - flatTags: set of all leaf/segment tokens
   * - cleanTitle: summary without leading [Bracket] prefixes
   */
  function parseEventLabels(event, crossCuttingTags) {
    const crossSet = new Set((crossCuttingTags || DEFAULT_SETTINGS.crossCuttingTags).map((t) => t.toLowerCase()));
    const summary = String((event && event.summary) || '');
    const categories = Array.isArray(event && event.categories) ? event.categories : [];

    // 1. Extract leading consecutive [Bracket] prefixes from SUMMARY
    const bracketTokens = [];
    const leadingMatch = /^(\s*\[[^\]]+\])+/.exec(summary);
    let cleanTitle = summary;
    if (leadingMatch) {
      const prefix = leadingMatch[0];
      cleanTitle = summary.slice(prefix.length).trim();
      const re = /\[([^\]]+)\]/g;
      let m;
      while ((m = re.exec(prefix)) !== null) {
        const tok = m[1].trim();
        if (tok) bracketTokens.push(tok);
      }
    }

    const crossTags = [];
    const hierarchyTokens = [];
    for (const tok of bracketTokens) {
      if (crossSet.has(tok.toLowerCase())) {
        if (!crossTags.includes(tok)) crossTags.push(tok);
      } else {
        hierarchyTokens.push(tok);
      }
    }

    const paths = [];
    if (hierarchyTokens.length > 0) {
      paths.push(hierarchyTokens);
    }

    // 2. Also inspect CATEGORIES for slash-separated paths (e.g., "Academic/X/3A") or standalone tags
    const seenPathKeys = new Set(paths.map((p) => p.join('/').toLowerCase()));
    const flatInBrackets = new Set(bracketTokens.map((t) => t.toLowerCase()));

    for (const rawCat of categories) {
      const cat = String(rawCat || '').trim();
      if (!cat) continue;
      if (cat.includes('/')) {
        const segs = cat.split('/').map((s) => s.trim()).filter(Boolean);
        const key = segs.join('/').toLowerCase();
        if (segs.length > 0 && !seenPathKeys.has(key)) {
          paths.push(segs);
          seenPathKeys.add(key);
        }
      } else if (crossSet.has(cat.toLowerCase())) {
        if (!crossTags.some((t) => t.toLowerCase() === cat.toLowerCase())) {
          crossTags.push(cat);
        }
      } else if (!flatInBrackets.has(cat.toLowerCase())) {
        const key = cat.toLowerCase();
        if (!seenPathKeys.has(key)) {
          paths.push([cat]);
          seenPathKeys.add(key);
        }
      }
    }

    // Build all ancestor path keys for fast matching (e.g. "Academic", "Academic/X", "Academic/X/3A")
    const matchKeys = new Set();
    for (const p of paths) {
      let acc = '';
      for (const seg of p) {
        acc = acc ? `${acc}/${seg}` : seg;
        matchKeys.add(acc.toLowerCase());
      }
    }
    for (const ct of crossTags) {
      matchKeys.add(`@tag:${ct.toLowerCase()}`);
    }

    const untagged = paths.length === 0 && crossTags.length === 0;
    return {
      paths,
      crossTags,
      matchKeys,
      cleanTitle: cleanTitle || summary,
      untagged,
    };
  }

  /**
   * Build a Vaultwarden-style nested tree + cross-cutting tags list from parsed events.
   */
  function buildLabelTree(events, crossCuttingTags) {
    const rootChildren = new Map();
    const crossCounts = new Map();
    let untaggedCount = 0;

    for (const ev of events) {
      const parsed = ev._labels || parseEventLabels(ev, crossCuttingTags);
      ev._labels = parsed;

      if (parsed.untagged) {
        untaggedCount += 1;
        continue;
      }

      // Deduplicate event contribution per node
      const touchedNodes = new Set();
      for (const path of parsed.paths) {
        let levelMap = rootChildren;
        let fullPath = '';
        for (let i = 0; i < path.length; i++) {
          const seg = path[i];
          fullPath = fullPath ? `${fullPath}/${seg}` : seg;
          const lowerKey = seg.toLowerCase();
          if (!levelMap.has(lowerKey)) {
            levelMap.set(lowerKey, {
              name: seg,
              path: fullPath,
              key: fullPath.toLowerCase(),
              directCount: 0,
              totalCount: 0,
              childrenMap: new Map(),
            });
          }
          const node = levelMap.get(lowerKey);
          if (!touchedNodes.has(node.key)) {
            node.totalCount += 1;
            touchedNodes.add(node.key);
          }
          if (i === path.length - 1) {
            node.directCount += 1;
          }
          levelMap = node.childrenMap;
        }
      }

      for (const ct of parsed.crossTags) {
        const k = ct.toLowerCase();
        if (!crossCounts.has(k)) {
          crossCounts.set(k, { name: ct, key: `@tag:${k}`, count: 0 });
        }
        crossCounts.get(k).count += 1;
      }
    }

    function finalize(map) {
      return Array.from(map.values())
        .sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }))
        .map((n) => ({
          name: n.name,
          path: n.path,
          key: n.key,
          directCount: n.directCount,
          totalCount: n.totalCount,
          children: finalize(n.childrenMap),
        }));
    }

    return {
      nodes: finalize(rootChildren),
      crossTags: Array.from(crossCounts.values()).sort((a, b) => a.name.localeCompare(b.name)),
      untaggedCount,
      totalEvents: events.length,
    };
  }

  /**
   * Filter events by selected keys (supporting OR / AND modes and '@untagged').
   */
  function filterEvents(events, selectedKeys, mode) {
    if (!selectedKeys || selectedKeys.length === 0) return events;
    const keys = selectedKeys.map((k) => k.toLowerCase());
    const useAnd = mode === 'AND';

    return events.filter((ev) => {
      const parsed = ev._labels || parseEventLabels(ev);
      const matchesOne = (k) => {
        if (k === '@untagged') return parsed.untagged;
        return parsed.matchKeys.has(k);
      };
      return useAnd ? keys.every(matchesOne) : keys.some(matchesOne);
    });
  }

  /**
   * Build a standard RFC 5545 VEVENT ICS payload from structured inputs.
   */
  function buildIcsEvent(opts) {
    const labels = Array.isArray(opts.labels) ? opts.labels.filter(Boolean) : [];
    const isDeadline = Boolean(opts.isDeadline);
    const allTokens = isDeadline ? ['Deadline', ...labels.filter((l) => l.toLowerCase() !== 'deadline')] : labels;
    const prefix = allTokens.map((t) => `[${t}]`).join('');
    const rawTitle = String(opts.title || '').trim();
    const summary = prefix ? `${prefix} ${rawTitle}`.trim() : rawTitle;

    const dateStr = String(opts.date || '').replace(/-/g, '');
    const startTime = String(opts.startTime || DEFAULT_SETTINGS.defaultStartTime).replace(/:/g, '');
    const endTime = String(opts.endTime || DEFAULT_SETTINGS.defaultEndTime).replace(/:/g, '');
    const tz = opts.timezone || DEFAULT_SETTINGS.timezone;

    const slug = (allTokens.join('-') + '-' + rawTitle)
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 48) || 'event';

    const host = opts.uidDomain || 'calendar.local';
    const uid = opts.uid || `${slug}-${dateStr}@${host}`;
    const now = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    const dtstamp = `${now.getUTCFullYear()}${pad(now.getUTCMonth() + 1)}${pad(now.getUTCDate())}T${pad(now.getUTCHours())}${pad(now.getUTCMinutes())}${pad(now.getUTCSeconds())}Z`;

    let dtstartLine;
    let dtendLine;
    if (opts.allDay) {
      const d = new Date(Number(dateStr.slice(0, 4)), Number(dateStr.slice(4, 6)) - 1, Number(dateStr.slice(6, 8)) + 1);
      const nextDate = `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}`;
      dtstartLine = `DTSTART;VALUE=DATE:${dateStr}`;
      dtendLine = `DTEND;VALUE=DATE:${nextDate}`;
    } else {
      dtstartLine = `DTSTART;TZID=${tz}:${dateStr}T${startTime}00`;
      dtendLine = `DTEND;TZID=${tz}:${dateStr}T${endTime}00`;
    }

    const categories = opts.syncCategories !== false ? allTokens : [];
    const reminders = Array.isArray(opts.reminders) ? opts.reminders.filter(Boolean) : DEFAULT_SETTINGS.defaultReminders;

    const lines = [
      'BEGIN:VCALENDAR',
      'VERSION:2.0',
      'PRODID:-//CalendarLabels//Nextcloud CalDAV//EN',
      'BEGIN:VEVENT',
      `UID:${uid}`,
      `DTSTAMP:${dtstamp}`,
      dtstartLine,
      dtendLine,
      `SUMMARY:${escapeIcsText(summary)}`,
    ];

    if (opts.description && String(opts.description).trim()) {
      lines.push(`DESCRIPTION:${escapeIcsText(String(opts.description).trim())}`);
    }
    if (categories.length > 0) {
      lines.push(`CATEGORIES:${categories.map(escapeIcsText).join(',')}`);
    }
    lines.push('STATUS:CONFIRMED');

    for (const trig of reminders) {
      lines.push(
        'BEGIN:VALARM',
        'ACTION:DISPLAY',
        'DESCRIPTION:Reminder',
        `TRIGGER:${trig}`,
        'END:VALARM'
      );
    }

    lines.push('END:VEVENT', 'END:VCALENDAR');
    return {
      uid,
      filename: `${slug}-${dateStr}.ics`,
      summary,
      ics: lines.join('\r\n') + '\r\n',
    };
  }

  /**
   * Deterministic pleasant color from a label name.
   */
  function colorForLabel(name) {
    if (String(name).toLowerCase() === 'deadline') return '#d93025';
    const palette = [
      '#0082c9', '#2e7d32', '#6a1b9a', '#ef6c00', '#00838f',
      '#ad1457', '#283593', '#558b2f', '#c62828', '#0277bd',
    ];
    let h = 0;
    const s = String(name || '');
    for (let i = 0; i < s.length; i++) {
      h = (h * 31 + s.charCodeAt(i)) >>> 0;
    }
    return palette[h % palette.length];
  }

  // Export pure helpers for unit testing in Node/Bun
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
      DEFAULT_SETTINGS,
      parseIcsEvents,
      parseEventLabels,
      buildLabelTree,
      filterEvents,
      buildIcsEvent,
      colorForLabel,
    };
  }

  // Stop here when loaded in a non-browser test environment
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return;
  }

  /* =========================================================================
   * 2. Browser State & Settings Persistence
   * ========================================================================= */

  const STORAGE_KEYS = {
    settings: 'cl_settings_v1',
    expanded: 'cl_expanded_v1',
    selected: 'cl_selected_v1',
  };

  function loadJson(key, fallback) {
    try {
      const raw = window.localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch (_) {
      return fallback;
    }
  }

  function saveJson(key, val) {
    try {
      window.localStorage.setItem(key, JSON.stringify(val));
    } catch (_) {
      // ignore storage quota errors
    }
  }

  const state = {
    settings: Object.assign({}, DEFAULT_SETTINGS, loadJson(STORAGE_KEYS.settings, {})),
    expanded: new Set(loadJson(STORAGE_KEYS.expanded, [])),
    selected: loadJson(STORAGE_KEYS.selected, []),
    searchQuery: '',
    calendars: [],
    events: [],
    tree: { nodes: [], crossTags: [], untaggedCount: 0, totalEvents: 0 },
    loading: false,
    drawerOpen: false,
    drawerTab: 'upcoming', // 'upcoming' | 'all' | 'past'
    sectionCollapsed: false,
  };

  function persistExpanded() {
    saveJson(STORAGE_KEYS.expanded, Array.from(state.expanded));
  }

  function persistSelected() {
    saveJson(STORAGE_KEYS.selected, state.selected);
  }

  function persistSettings() {
    saveJson(STORAGE_KEYS.settings, state.settings);
  }

  function showToast(msg) {
    const existing = document.querySelector('.cl-toast');
    if (existing) existing.remove();
    const el = document.createElement('div');
    el.className = 'cl-toast';
    el.textContent = msg;
    document.body.appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  /* =========================================================================
   * 3. Authenticated CalDAV Client (uses browser Nextcloud session)
   * ========================================================================= */

  function getCurrentUser() {
    if (window.OC && window.OC.currentUser) return window.OC.currentUser;
    const head = document.querySelector('head[data-user]');
    return head ? head.getAttribute('data-user') : '';
  }

  function getRequestToken() {
    if (window.OC && window.OC.requestToken) return window.OC.requestToken;
    const head = document.querySelector('head[data-requesttoken]');
    return head ? head.getAttribute('data-requesttoken') : '';
  }

  function getDavRoot() {
    const user = getCurrentUser();
    if (!user) return '';
    const webroot = (window.OC && window.OC.webroot) || '';
    return `${webroot}/remote.php/dav/calendars/${encodeURIComponent(user)}/`;
  }

  async function davFetch(url, options) {
    const headers = Object.assign(
      {
        requesttoken: getRequestToken(),
      },
      (options && options.headers) || {}
    );
    return window.fetch(url, Object.assign({ credentials: 'same-origin' }, options, { headers }));
  }

  async function discoverCalendars() {
    const rootUrl = getDavRoot();
    if (!rootUrl) return [];

    const body = `<?xml version="1.0" encoding="utf-8" ?>
      <d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:a="http://apple.com/ns/ical/">
        <d:prop>
          <d:displayname/>
          <d:resourcetype/>
          <c:supported-calendar-component-set/>
          <a:calendar-color/>
        </d:prop>
      </d:propfind>`;

    const res = await davFetch(rootUrl, {
      method: 'PROPFIND',
      headers: { Depth: '1', 'Content-Type': 'application/xml; charset=utf-8' },
      body,
    });
    if (!res.ok) return [];

    const xmlText = await res.text();
    const doc = new DOMParser().parseFromString(xmlText, 'application/xml');
    const responses = Array.from(doc.getElementsByTagNameNS('DAV:', 'response'));
    const calendars = [];

    for (const r of responses) {
      const hrefEl = r.getElementsByTagNameNS('DAV:', 'href')[0];
      if (!hrefEl) continue;
      const href = hrefEl.textContent.trim();
      // Skip root, inbox, outbox, trashbin
      if (href.endsWith(`/calendars/${encodeURIComponent(getCurrentUser())}/`)) continue;
      if (/\/(inbox|outbox|trashbin)\/?$/i.test(href)) continue;

      const compEls = Array.from(r.getElementsByTagNameNS('urn:ietf:params:xml:ns:caldav', 'comp'));
      const supportsVevent = compEls.some((el) => (el.getAttribute('name') || '').toUpperCase() === 'VEVENT');
      if (!supportsVevent) continue;

      const nameEl = r.getElementsByTagNameNS('DAV:', 'displayname')[0];
      const colorEl = r.getElementsByTagNameNS('http://apple.com/ns/ical/', 'calendar-color')[0];
      const slug = href.replace(/\/+$/, '').split('/').pop() || href;
      calendars.push({
        id: slug,
        href,
        name: (nameEl && nameEl.textContent.trim()) || slug,
        color: (colorEl && colorEl.textContent.trim().slice(0, 7)) || '#0082c9',
      });
    }
    return calendars;
  }

  async function fetchCalendarEvents(cal) {
    const body = `<?xml version="1.0" encoding="utf-8" ?>
      <c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
        <d:prop>
          <d:getetag/>
          <c:calendar-data/>
        </d:prop>
        <c:filter>
          <c:comp-filter name="VCALENDAR">
            <c:comp-filter name="VEVENT"/>
          </c:comp-filter>
        </c:filter>
      </c:calendar-query>`;

    const res = await davFetch(cal.href, {
      method: 'REPORT',
      headers: { Depth: '1', 'Content-Type': 'application/xml; charset=utf-8' },
      body,
    });
    if (!res.ok) return [];

    const xmlText = await res.text();
    const doc = new DOMParser().parseFromString(xmlText, 'application/xml');
    const responses = Array.from(doc.getElementsByTagNameNS('DAV:', 'response'));
    const all = [];

    for (const r of responses) {
      const hrefEl = r.getElementsByTagNameNS('DAV:', 'href')[0];
      const dataEl = r.getElementsByTagNameNS('urn:ietf:params:xml:ns:caldav', 'calendar-data')[0];
      if (!dataEl || !dataEl.textContent) continue;
      const meta = Object.assign({}, cal, { href: hrefEl ? hrefEl.textContent.trim() : cal.href });
      const parsed = parseIcsEvents(dataEl.textContent, meta);
      for (const ev of parsed) {
        ev._labels = parseEventLabels(ev, state.settings.crossCuttingTags);
        all.push(ev);
      }
    }
    return all;
  }

  async function syncAllEvents() {
    if (state.loading) return;
    state.loading = true;
    renderSidebar();
    try {
      const calendars = await discoverCalendars();
      state.calendars = calendars;
      const chunks = await Promise.all(calendars.map((c) => fetchCalendarEvents(c).catch(() => [])));
      const merged = [];
      for (const arr of chunks) merged.push(...arr);
      merged.sort((a, b) => {
        const ta = a.start ? a.start.getTime() : 0;
        const tb = b.start ? b.start.getTime() : 0;
        return ta - tb;
      });
      state.events = merged;
      state.tree = buildLabelTree(merged, state.settings.crossCuttingTags);
    } catch (err) {
      console.error('[calendar_labels] CalDAV sync failed:', err);
    } finally {
      state.loading = false;
      renderSidebar();
      applyCalendarFilter();
      if (state.drawerOpen) renderAgendaDrawer();
    }
  }

  async function createEventViaCalDav(calendarHref, payload) {
    const base = calendarHref.endsWith('/') ? calendarHref : `${calendarHref}/`;
    const url = `${base}${payload.filename}`;
    const res = await davFetch(url, {
      method: 'PUT',
      headers: { 'Content-Type': 'text/calendar; charset=utf-8' },
      body: payload.ics,
    });
    if (!res.ok) {
      throw new Error(`CalDAV PUT failed (${res.status})`);
    }
    return url;
  }

  /* =========================================================================
   * 4. FullCalendar Live DOM Filter & Navigation
   * ========================================================================= */

  function getFilteredEvents() {
    return filterEvents(state.events, state.selected, state.settings.filterMode);
  }

  function applyCalendarFilter() {
    const fcEvents = document.querySelectorAll('.fc-event, .fc-list-event');
    if (state.selected.length === 0) {
      fcEvents.forEach((el) => el.classList.remove('cl-fc-hidden'));
      renderFilterBanner();
      return;
    }

    const matching = getFilteredEvents();
    const matchingTitles = new Set(matching.map((e) => (e.summary || '').trim().toLowerCase()));

    fcEvents.forEach((el) => {
      const titleEl = el.querySelector('.fc-event-title, .fc-list-event-title, .fc-title');
      const txt = ((titleEl ? titleEl.textContent : el.textContent) || '').trim().toLowerCase();
      // Match either exact summary or substring match against known filtered summaries
      let matched = matchingTitles.has(txt);
      if (!matched && txt) {
        for (const mt of matchingTitles) {
          if (mt && (mt.includes(txt) || txt.includes(mt))) {
            matched = true;
            break;
          }
        }
      }
      el.classList.toggle('cl-fc-hidden', !matched);
    });

    renderFilterBanner();
  }

  function jumpToCalendarDate(isoDate) {
    if (!isoDate) return;
    const webroot = (window.OC && window.OC.webroot) || '';
    // Nextcloud Calendar uses hash/path routes like /apps/calendar/dayGridMonth/2027-02-02
    const currentPath = window.location.pathname;
    const m = /^(\/[^/]*\/apps\/calendar|\/apps\/calendar)\/([^/]+)/.exec(currentPath);
    const view = (m && m[2] && !/^\d{4}-/.test(m[2])) ? m[2] : 'dayGridMonth';
    const targetUrl = `${webroot}/apps/calendar/${view}/${isoDate}`;
    if (window.location.pathname !== targetUrl) {
      window.location.href = targetUrl;
    }
  }

  /* =========================================================================
   * 5. Sidebar Tree Renderer (Vaultwarden-style inside .app-navigation-list)
   * ========================================================================= */

  function collectAllPaths(nodes, out) {
    for (const n of nodes) {
      out.push(n.path);
      collectAllPaths(n.children, out);
    }
    return out;
  }

  function nodeMatchesSearch(node, q) {
    if (!q) return true;
    if (node.name.toLowerCase().includes(q) || node.path.toLowerCase().includes(q)) return true;
    return node.children.some((c) => nodeMatchesSearch(c, q));
  }

  function toggleLabelSelection(key, multiSelect) {
    const idx = state.selected.indexOf(key);
    if (multiSelect) {
      if (idx >= 0) state.selected.splice(idx, 1);
      else state.selected.push(key);
    } else {
      if (idx >= 0 && state.selected.length === 1) state.selected = [];
      else state.selected = [key];
    }
    persistSelected();
    renderSidebar();
    applyCalendarFilter();
    if (state.drawerOpen) renderAgendaDrawer();
  }

  function renderTreeNodes(nodes, container) {
    const q = state.searchQuery.trim().toLowerCase();
    for (const node of nodes) {
      if (!nodeMatchesSearch(node, q)) continue;
      const li = document.createElement('li');
      li.className = 'cl-tree-node';

      const hasChildren = node.children.length > 0;
      const isExpanded = q ? true : state.expanded.has(node.key);
      const isSelected = state.selected.includes(node.key);

      const row = document.createElement('div');
      row.className = 'cl-node-row' + (isSelected ? ' cl-selected' : '');
      row.title = `${node.path} (${node.totalCount}) — Click to filter, Ctrl+Click for multi-select`;

      const chev = document.createElement('span');
      chev.className = 'cl-chevron' + (hasChildren ? (isExpanded ? ' cl-expanded' : '') : ' cl-leaf');
      chev.innerHTML = '&#9656;';
      chev.addEventListener('click', (e) => {
        e.stopPropagation();
        if (!hasChildren) return;
        if (state.expanded.has(node.key)) state.expanded.delete(node.key);
        else state.expanded.add(node.key);
        persistExpanded();
        renderSidebar();
      });

      const dot = document.createElement('span');
      dot.className = 'cl-node-dot';
      dot.style.backgroundColor = colorForLabel(node.name);

      const name = document.createElement('span');
      name.className = 'cl-node-name';
      name.textContent = node.name;

      const count = document.createElement('span');
      count.className = 'cl-node-count';
      count.textContent = String(node.totalCount);

      const quickAdd = document.createElement('button');
      quickAdd.type = 'button';
      quickAdd.className = 'cl-node-quickadd';
      quickAdd.textContent = '+';
      quickAdd.title = `New event in [${node.path.split('/').join('][')}]`;
      quickAdd.addEventListener('click', (e) => {
        e.stopPropagation();
        openCreateModal({ labels: node.path.split('/') });
      });

      row.append(chev, dot, name, count, quickAdd);
      row.addEventListener('click', (e) => {
        toggleLabelSelection(node.key, e.ctrlKey || e.metaKey || e.shiftKey);
      });

      li.appendChild(row);

      if (hasChildren && isExpanded) {
        const subUl = document.createElement('ul');
        subUl.className = 'cl-tree-children';
        renderTreeNodes(node.children, subUl);
        li.appendChild(subUl);
      }

      container.appendChild(li);
    }
  }

  function renderSidebar() {
    const navList =
      document.querySelector('#app-navigation .app-navigation-list') ||
      document.querySelector('.app-navigation__list') ||
      document.querySelector('#app-navigation ul');
    if (!navList) return;

    let section = document.getElementById('cl-sidebar-section');
    if (!section) {
      section = document.createElement('div');
      section.id = 'cl-sidebar-section';
      section.className = 'cl-section';
      navList.parentNode.insertBefore(section, navList.nextSibling);
    }

    section.innerHTML = '';

    // Header
    const header = document.createElement('div');
    header.className = 'cl-header';

    const title = document.createElement('div');
    title.className = 'cl-header-title';
    title.innerHTML = `<span>${state.sectionCollapsed ? '▸' : '▾'}</span><span>Labels</span>`;
    title.addEventListener('click', () => {
      state.sectionCollapsed = !state.sectionCollapsed;
      renderSidebar();
    });

    const actions = document.createElement('div');
    actions.className = 'cl-header-actions';

    const btnAdd = document.createElement('button');
    btnAdd.type = 'button';
    btnAdd.className = 'cl-icon-btn';
    btnAdd.title = 'New labeled event';
    btnAdd.textContent = '+';
    btnAdd.addEventListener('click', () => openCreateModal({}));

    const btnAgenda = document.createElement('button');
    btnAgenda.type = 'button';
    btnAgenda.className = 'cl-icon-btn' + (state.drawerOpen ? ' cl-active' : '');
    btnAgenda.title = 'Open chronological agenda';
    btnAgenda.textContent = '☰';
    btnAgenda.addEventListener('click', () => {
      state.drawerOpen = !state.drawerOpen;
      renderSidebar();
      renderAgendaDrawer();
    });

    const btnRefresh = document.createElement('button');
    btnRefresh.type = 'button';
    btnRefresh.className = 'cl-icon-btn';
    btnRefresh.title = 'Refresh labels from CalDAV';
    btnRefresh.textContent = state.loading ? '…' : '↻';
    btnRefresh.addEventListener('click', () => syncAllEvents());

    const btnSettings = document.createElement('button');
    btnSettings.type = 'button';
    btnSettings.className = 'cl-icon-btn';
    btnSettings.title = 'Calendar Labels defaults';
    btnSettings.textContent = '⚙';
    btnSettings.addEventListener('click', () => openSettingsModal());

    actions.append(btnAdd, btnAgenda, btnRefresh, btnSettings);
    header.append(title, actions);
    section.appendChild(header);

    if (state.sectionCollapsed) return;

    // Search box
    const searchWrap = document.createElement('div');
    searchWrap.className = 'cl-search-wrap';
    const searchInput = document.createElement('input');
    searchInput.type = 'text';
    searchInput.className = 'cl-search-input';
    searchInput.placeholder = 'Filter labels...';
    searchInput.value = state.searchQuery;
    const clearBtn = document.createElement('button');
    clearBtn.type = 'button';
    clearBtn.className = 'cl-search-clear' + (state.searchQuery ? ' cl-visible' : '');
    clearBtn.textContent = '×';
    clearBtn.addEventListener('click', () => {
      state.searchQuery = '';
      renderSidebar();
    });
    searchInput.addEventListener('input', (e) => {
      state.searchQuery = e.target.value;
      clearBtn.classList.toggle('cl-visible', Boolean(state.searchQuery));
      // Re-render only tree list to keep input focus
      const oldTree = section.querySelector('.cl-tree');
      if (oldTree) {
        oldTree.innerHTML = '';
        renderTreeNodes(state.tree.nodes, oldTree);
      }
    });
    searchWrap.append(searchInput, clearBtn);
    section.appendChild(searchWrap);

    // Main nested tree
    const treeUl = document.createElement('ul');
    treeUl.className = 'cl-tree';
    renderTreeNodes(state.tree.nodes, treeUl);
    section.appendChild(treeUl);

    // Cross-cutting tags (e.g., Deadline) & Untagged
    if (state.tree.crossTags.length > 0 || state.tree.untaggedCount > 0) {
      const div = document.createElement('div');
      div.className = 'cl-divider';
      section.appendChild(div);

      const extraUl = document.createElement('ul');
      extraUl.className = 'cl-tree';

      for (const ct of state.tree.crossTags) {
        const li = document.createElement('li');
        li.className = 'cl-tree-node';
        const row = document.createElement('div');
        row.className = 'cl-node-row' + (state.selected.includes(ct.key) ? ' cl-selected' : '');
        row.innerHTML = `<span class="cl-chevron cl-leaf">▸</span><span class="cl-node-dot" style="background:${colorForLabel(ct.name)}"></span><span class="cl-node-name">${ct.name}</span><span class="cl-node-count">${ct.count}</span>`;
        row.addEventListener('click', (e) => toggleLabelSelection(ct.key, e.ctrlKey || e.metaKey || e.shiftKey));
        li.appendChild(row);
        extraUl.appendChild(li);
      }

      if (state.tree.untaggedCount > 0) {
        const li = document.createElement('li');
        li.className = 'cl-tree-node';
        const row = document.createElement('div');
        row.className = 'cl-node-row' + (state.selected.includes('@untagged') ? ' cl-selected' : '');
        row.innerHTML = `<span class="cl-chevron cl-leaf">▸</span><span class="cl-node-dot" style="background:#888"></span><span class="cl-node-name">Untagged</span><span class="cl-node-count">${state.tree.untaggedCount}</span>`;
        row.addEventListener('click', (e) => toggleLabelSelection('@untagged', e.ctrlKey || e.metaKey || e.shiftKey));
        li.appendChild(row);
        extraUl.appendChild(li);
      }

      section.appendChild(extraUl);
    }

    // Footer meta row
    const meta = document.createElement('div');
    meta.className = 'cl-meta-row';
    const countLabel = document.createElement('span');
    countLabel.textContent = `${state.tree.totalEvents} events`;
    const modeBtn = document.createElement('button');
    modeBtn.type = 'button';
    modeBtn.className = 'cl-mode-toggle';
    modeBtn.textContent = `Match: ${state.settings.filterMode}`;
    modeBtn.title = 'Toggle multi-label match mode (OR / AND)';
    modeBtn.addEventListener('click', () => {
      state.settings.filterMode = state.settings.filterMode === 'OR' ? 'AND' : 'OR';
      persistSettings();
      renderSidebar();
      applyCalendarFilter();
      if (state.drawerOpen) renderAgendaDrawer();
    });
    meta.append(countLabel, modeBtn);
    section.appendChild(meta);
  }

  /* =========================================================================
   * 6. Floating Active Filter Banner
   * ========================================================================= */

  function renderFilterBanner() {
    let banner = document.getElementById('cl-filter-banner');
    if (state.selected.length === 0) {
      if (banner) banner.remove();
      return;
    }

    if (!banner) {
      banner = document.createElement('div');
      banner.id = 'cl-filter-banner';
      banner.className = 'cl-filter-banner';
      document.body.appendChild(banner);
    }

    const matching = getFilteredEvents();
    banner.innerHTML = '';

    const label = document.createElement('span');
    label.textContent = 'Filter:';
    label.style.fontWeight = '600';
    banner.appendChild(label);

    for (const key of state.selected) {
      const chip = document.createElement('span');
      chip.className = 'cl-filter-chip';
      const display = key === '@untagged' ? 'Untagged' : key.replace(/^@tag:/, '');
      const text = document.createElement('span');
      text.textContent = display;
      const rm = document.createElement('button');
      rm.type = 'button';
      rm.textContent = '×';
      rm.addEventListener('click', () => toggleLabelSelection(key, true));
      chip.append(text, rm);
      banner.appendChild(chip);
    }

    const agendaBtn = document.createElement('button');
    agendaBtn.type = 'button';
    agendaBtn.className = 'cl-banner-btn cl-primary';
    agendaBtn.textContent = `Agenda (${matching.length})`;
    agendaBtn.addEventListener('click', () => {
      state.drawerOpen = true;
      renderSidebar();
      renderAgendaDrawer();
    });

    const clearBtn = document.createElement('button');
    clearBtn.type = 'button';
    clearBtn.className = 'cl-banner-btn';
    clearBtn.textContent = 'Clear';
    clearBtn.addEventListener('click', () => {
      state.selected = [];
      persistSelected();
      renderSidebar();
      applyCalendarFilter();
      if (state.drawerOpen) renderAgendaDrawer();
    });

    banner.append(agendaBtn, clearBtn);
  }

  /* =========================================================================
   * 7. Chronological Agenda Drawer
   * ========================================================================= */

  function renderAgendaDrawer() {
    const existing = document.getElementById('cl-drawer-backdrop');
    if (!state.drawerOpen) {
      if (existing) existing.remove();
      return;
    }

    const backdrop = existing || document.createElement('div');
    backdrop.id = 'cl-drawer-backdrop';
    backdrop.className = 'cl-drawer-backdrop';
    backdrop.innerHTML = '';
    backdrop.onclick = (e) => {
      if (e.target === backdrop) {
        state.drawerOpen = false;
        renderSidebar();
        renderAgendaDrawer();
      }
    };

    const drawer = document.createElement('div');
    drawer.className = 'cl-drawer';

    const head = document.createElement('div');
    head.className = 'cl-drawer-head';
    const title = document.createElement('h3');
    title.textContent = state.selected.length > 0 ? 'Filtered Agenda' : 'All Labeled Events';
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'cl-icon-btn';
    closeBtn.textContent = '×';
    closeBtn.style.fontSize = '18px';
    closeBtn.addEventListener('click', () => {
      state.drawerOpen = false;
      renderSidebar();
      renderAgendaDrawer();
    });
    head.append(title, closeBtn);

    const tabs = document.createElement('div');
    tabs.className = 'cl-drawer-tabs';
    for (const [id, lbl] of [['upcoming', 'Upcoming'], ['all', 'All'], ['past', 'Past']]) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'cl-tab-btn' + (state.drawerTab === id ? ' cl-active' : '');
      b.textContent = lbl;
      b.addEventListener('click', () => {
        state.drawerTab = id;
        renderAgendaDrawer();
      });
      tabs.appendChild(b);
    }

    const body = document.createElement('div');
    body.className = 'cl-drawer-body';

    const now = new Date();
    const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const filtered = getFilteredEvents().filter((ev) => {
      if (!ev.start) return state.drawerTab === 'all';
      const ts = ev.start.getTime();
      if (state.drawerTab === 'upcoming') return ts >= startOfToday;
      if (state.drawerTab === 'past') return ts < startOfToday;
      return true;
    });

    if (filtered.length === 0) {
      const empty = document.createElement('p');
      empty.style.color = 'var(--color-text-maxcontrast, #777)';
      empty.textContent = 'No matching events in this range.';
      body.appendChild(empty);
    } else {
      const byMonth = new Map();
      for (const ev of filtered) {
        const key = ev.start
          ? ev.start.toLocaleDateString(undefined, { year: 'numeric', month: 'long' })
          : 'Undated';
        if (!byMonth.has(key)) byMonth.set(key, []);
        byMonth.get(key).push(ev);
      }

      for (const [monthLabel, items] of byMonth.entries()) {
        const group = document.createElement('div');
        group.className = 'cl-month-group';
        const h = document.createElement('div');
        h.className = 'cl-month-label';
        h.textContent = `${monthLabel} (${items.length})`;
        group.appendChild(h);

        for (const ev of items) {
          const card = document.createElement('div');
          card.className = 'cl-event-card';
          card.addEventListener('click', () => jumpToCalendarDate(ev.isoDate));

          const top = document.createElement('div');
          top.className = 'cl-event-card-top';
          const dateFmt = ev.start
            ? ev.allDay
              ? ev.start.toLocaleDateString(undefined, { weekday: 'short', day: '2-digit', month: 'short', year: 'numeric' })
              : ev.start.toLocaleString(undefined, { weekday: 'short', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })
            : '';
          top.innerHTML = `<span>${dateFmt}</span><span style="display:inline-flex;align-items:center;gap:4px;"><span style="width:8px;height:8px;border-radius:50%;background:${ev.calendarColor}"></span>${ev.calendarName}</span>`;

          const cardTitle = document.createElement('div');
          cardTitle.className = 'cl-event-card-title';
          cardTitle.textContent = ev._labels ? ev._labels.cleanTitle : ev.summary;

          const badges = document.createElement('div');
          badges.className = 'cl-event-card-badges';
          if (ev._labels) {
            for (const ct of ev._labels.crossTags) {
              const b = document.createElement('span');
              b.className = 'cl-badge' + (ct.toLowerCase() === 'deadline' ? ' cl-badge-deadline' : '');
              b.textContent = ct;
              badges.appendChild(b);
            }
            for (const p of ev._labels.paths) {
              const b = document.createElement('span');
              b.className = 'cl-badge';
              b.textContent = p.join(' ▸ ');
              badges.appendChild(b);
            }
          }

          card.append(top, cardTitle, badges);
          group.appendChild(card);
        }
        body.appendChild(group);
      }
    }

    drawer.append(head, tabs, body);
    backdrop.appendChild(drawer);
    if (!existing) document.body.appendChild(backdrop);
  }

  /* =========================================================================
   * 8. Smart Event Creator Modal (Label Builder + Configurable Defaults)
   * ========================================================================= */

  function openCreateModal(prefill) {
    const existing = document.getElementById('cl-modal-backdrop');
    if (existing) existing.remove();

    const backdrop = document.createElement('div');
    backdrop.id = 'cl-modal-backdrop';
    backdrop.className = 'cl-modal-backdrop';
    backdrop.onclick = (e) => {
      if (e.target === backdrop) backdrop.remove();
    };

    const modal = document.createElement('div');
    modal.className = 'cl-modal';

    const selectedLabels = Array.isArray(prefill.labels) ? [...prefill.labels] : [];
    let isDeadline = Boolean(prefill.isDeadline);
    const allExistingPaths = collectAllPaths(state.tree.nodes, []);

    const today = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    const defaultDate = `${today.getFullYear()}-${pad(today.getMonth() + 1)}-${pad(today.getDate())}`;

    modal.innerHTML = `
      <div class="cl-modal-head">
        <h3>New Labeled Event</h3>
        <button type="button" class="cl-icon-btn" id="cl-m-close" style="font-size:18px;">×</button>
      </div>
      <div class="cl-form-group">
        <label>Labels (hierarchical brackets — press Enter to add a level)</label>
        <div class="cl-label-builder" id="cl-m-builder"></div>
        <div class="cl-suggestions" id="cl-m-suggestions"></div>
      </div>
      <div class="cl-form-group">
        <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;">
          <input type="checkbox" id="cl-m-deadline" ${isDeadline ? 'checked' : ''} />
          Prefix with [Deadline]
        </label>
      </div>
      <div class="cl-form-group">
        <label for="cl-m-title">Title</label>
        <input type="text" id="cl-m-title" class="cl-input" placeholder="Short clear title..." />
      </div>
      <div class="cl-form-group">
        <div class="cl-row-3">
          <div>
            <label for="cl-m-date">Date</label>
            <input type="date" id="cl-m-date" class="cl-input" value="${defaultDate}" />
          </div>
          <div>
            <label for="cl-m-start">Start</label>
            <input type="time" id="cl-m-start" class="cl-input" value="${state.settings.defaultStartTime}" />
          </div>
          <div>
            <label for="cl-m-end">End</label>
            <input type="time" id="cl-m-end" class="cl-input" value="${state.settings.defaultEndTime}" />
          </div>
        </div>
      </div>
      <div class="cl-form-group">
        <div class="cl-row-2">
          <div>
            <label for="cl-m-cal">Calendar</label>
            <select id="cl-m-cal" class="cl-select"></select>
          </div>
          <div>
            <label for="cl-m-rem">Reminders (comma-separated RFC 5545)</label>
            <input type="text" id="cl-m-rem" class="cl-input" value="${state.settings.defaultReminders.join(', ')}" />
          </div>
        </div>
      </div>
      <div class="cl-form-group">
        <label for="cl-m-desc">Description</label>
        <textarea id="cl-m-desc" class="cl-textarea" rows="2" placeholder="Optional context or reference..."></textarea>
      </div>
      <div class="cl-form-group">
        <label>Live Preview (SUMMARY + CATEGORIES)</label>
        <div class="cl-preview-box" id="cl-m-preview"></div>
      </div>
      <div class="cl-modal-footer">
        <button type="button" class="cl-btn" id="cl-m-cancel">Cancel</button>
        <button type="button" class="cl-btn cl-btn-primary" id="cl-m-save">Create Event</button>
      </div>
    `;

    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);

    const calSelect = modal.querySelector('#cl-m-cal');
    for (const c of state.calendars) {
      const opt = document.createElement('option');
      opt.value = c.href;
      opt.textContent = c.name;
      if (c.id === 'personal') opt.selected = true;
      calSelect.appendChild(opt);
    }

    const builderEl = modal.querySelector('#cl-m-builder');
    const sugEl = modal.querySelector('#cl-m-suggestions');
    const deadlineCb = modal.querySelector('#cl-m-deadline');
    const titleEl = modal.querySelector('#cl-m-title');
    const previewEl = modal.querySelector('#cl-m-preview');

    function updatePreview() {
      const allTokens = isDeadline ? ['Deadline', ...selectedLabels] : [...selectedLabels];
      const prefix = allTokens.map((t) => `[${t}]`).join('');
      const t = titleEl.value.trim() || '<Title>';
      const summary = prefix ? `${prefix} ${t}` : t;
      previewEl.textContent = `SUMMARY: ${summary}\nCATEGORIES: ${allTokens.join(',') || '(none)'}`;
    }

    function renderBuilder() {
      builderEl.innerHTML = '';
      if (isDeadline) {
        const dc = document.createElement('span');
        dc.className = 'cl-builder-chip cl-deadline-chip';
        dc.textContent = 'Deadline';
        builderEl.appendChild(dc);
      }
      selectedLabels.forEach((lbl, idx) => {
        const chip = document.createElement('span');
        chip.className = 'cl-builder-chip';
        chip.textContent = lbl;
        const rm = document.createElement('button');
        rm.type = 'button';
        rm.textContent = '×';
        rm.addEventListener('click', () => {
          selectedLabels.splice(idx, 1);
          renderBuilder();
        });
        chip.appendChild(rm);
        builderEl.appendChild(chip);
      });

      const inp = document.createElement('input');
      inp.type = 'text';
      inp.className = 'cl-builder-input';
      inp.placeholder = 'Add label segment...';
      inp.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ',') {
          e.preventDefault();
          const v = inp.value.trim().replace(/^\[|\]$/g, '');
          if (v) {
            if (v.toLowerCase() === 'deadline') {
              isDeadline = true;
              deadlineCb.checked = true;
            } else {
              selectedLabels.push(v);
            }
            renderBuilder();
          }
        } else if (e.key === 'Backspace' && !inp.value && selectedLabels.length > 0) {
          selectedLabels.pop();
          renderBuilder();
        }
      });
      builderEl.appendChild(inp);

      // Suggestions from existing tree paths
      sugEl.innerHTML = '';
      for (const p of allExistingPaths.slice(0, 12)) {
        const pill = document.createElement('button');
        pill.type = 'button';
        pill.className = 'cl-suggestion-pill';
        pill.textContent = p.split('/').join(' ▸ ');
        pill.addEventListener('click', () => {
          selectedLabels.length = 0;
          selectedLabels.push(...p.split('/'));
          renderBuilder();
        });
        sugEl.appendChild(pill);
      }

      updatePreview();
    }

    deadlineCb.addEventListener('change', () => {
      isDeadline = deadlineCb.checked;
      renderBuilder();
    });
    titleEl.addEventListener('input', updatePreview);

    modal.querySelector('#cl-m-close').onclick = () => backdrop.remove();
    modal.querySelector('#cl-m-cancel').onclick = () => backdrop.remove();

    const saveBtn = modal.querySelector('#cl-m-save');
    saveBtn.addEventListener('click', async () => {
      const title = titleEl.value.trim();
      const date = modal.querySelector('#cl-m-date').value;
      const startTime = modal.querySelector('#cl-m-start').value;
      const endTime = modal.querySelector('#cl-m-end').value;
      const calHref = calSelect.value;
      const desc = modal.querySelector('#cl-m-desc').value;
      const reminders = modal
        .querySelector('#cl-m-rem')
        .value.split(',')
        .map((s) => s.trim())
        .filter(Boolean);

      if (!title || !date || !calHref) {
        showToast('Please enter a title, date, and calendar.');
        return;
      }

      saveBtn.disabled = true;
      saveBtn.textContent = 'Creating...';
      try {
        const payload = buildIcsEvent({
          labels: selectedLabels,
          isDeadline,
          title,
          date,
          startTime,
          endTime,
          timezone: state.settings.timezone,
          reminders,
          description: desc,
          syncCategories: state.settings.syncCategoriesFromBrackets,
          uidDomain: window.location.hostname || 'calendar.local',
        });
        await createEventViaCalDav(calHref, payload);
        backdrop.remove();
        showToast(`Created: ${payload.summary}`);
        await syncAllEvents();
      } catch (err) {
        console.error('[calendar_labels] create failed:', err);
        showToast(`Failed to create event: ${err.message}`);
        saveBtn.disabled = false;
        saveBtn.textContent = 'Create Event';
      }
    });

    renderBuilder();
    titleEl.focus();
  }

  /* =========================================================================
   * 9. Settings Modal
   * ========================================================================= */

  function openSettingsModal() {
    const existing = document.getElementById('cl-modal-backdrop');
    if (existing) existing.remove();

    const backdrop = document.createElement('div');
    backdrop.id = 'cl-modal-backdrop';
    backdrop.className = 'cl-modal-backdrop';
    backdrop.onclick = (e) => {
      if (e.target === backdrop) backdrop.remove();
    };

    const modal = document.createElement('div');
    modal.className = 'cl-modal';
    modal.innerHTML = `
      <div class="cl-modal-head">
        <h3>Calendar Labels — Defaults</h3>
        <button type="button" class="cl-icon-btn" id="cl-s-close" style="font-size:18px;">×</button>
      </div>
      <div class="cl-form-group">
        <div class="cl-row-2">
          <div>
            <label for="cl-s-start">Default start time</label>
            <input type="time" id="cl-s-start" class="cl-input" value="${state.settings.defaultStartTime}" />
          </div>
          <div>
            <label for="cl-s-end">Default end time</label>
            <input type="time" id="cl-s-end" class="cl-input" value="${state.settings.defaultEndTime}" />
          </div>
        </div>
      </div>
      <div class="cl-form-group">
        <label for="cl-s-rem">Default reminders (comma-separated RFC 5545 triggers)</label>
        <input type="text" id="cl-s-rem" class="cl-input" value="${state.settings.defaultReminders.join(', ')}" />
      </div>
      <div class="cl-form-group">
        <label for="cl-s-tz">Timezone (IANA)</label>
        <input type="text" id="cl-s-tz" class="cl-input" value="${state.settings.timezone}" />
      </div>
      <div class="cl-form-group">
        <label for="cl-s-cross">Cross-cutting tags (comma-separated)</label>
        <input type="text" id="cl-s-cross" class="cl-input" value="${state.settings.crossCuttingTags.join(', ')}" />
      </div>
      <div class="cl-modal-footer">
        <button type="button" class="cl-btn" id="cl-s-cancel">Cancel</button>
        <button type="button" class="cl-btn cl-btn-primary" id="cl-s-save">Save</button>
      </div>
    `;

    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);

    modal.querySelector('#cl-s-close').onclick = () => backdrop.remove();
    modal.querySelector('#cl-s-cancel').onclick = () => backdrop.remove();
    modal.querySelector('#cl-s-save').onclick = () => {
      state.settings.defaultStartTime = modal.querySelector('#cl-s-start').value || '07:00';
      state.settings.defaultEndTime = modal.querySelector('#cl-s-end').value || '10:00';
      state.settings.defaultReminders = modal
        .querySelector('#cl-s-rem')
        .value.split(',')
        .map((s) => s.trim())
        .filter(Boolean);
      state.settings.timezone = modal.querySelector('#cl-s-tz').value.trim() || 'Europe/Paris';
      state.settings.crossCuttingTags = modal
        .querySelector('#cl-s-cross')
        .value.split(',')
        .map((s) => s.trim())
        .filter(Boolean);
      persistSettings();
      backdrop.remove();
      showToast('Defaults saved.');
      syncAllEvents();
    };
  }

  /* =========================================================================
   * 10. Native Event Editor Enhancer (1-click [Label] prefix insertion)
   * ========================================================================= */

  function enhanceNativeEventEditor() {
    const titleInput =
      document.querySelector('.event-popover input[type="text"]') ||
      document.querySelector('.app-sidebar-header input[type="text"]');
    if (!titleInput || titleInput.dataset.clEnhanced) return;
    titleInput.dataset.clEnhanced = '1';

    const paths = collectAllPaths(state.tree.nodes, []).slice(0, 8);
    if (paths.length === 0) return;

    const bar = document.createElement('div');
    bar.className = 'cl-native-helper';
    const lbl = document.createElement('span');
    lbl.className = 'cl-native-helper-label';
    lbl.textContent = 'Labels:';
    bar.appendChild(lbl);

    const insertPrefix = (prefixStr) => {
      const cur = titleInput.value || '';
      const stripped = cur.replace(/^(\s*\[[^\]]+\])+\s*/, '');
      const next = `${prefixStr} ${stripped}`.trim();
      const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      nativeSetter.call(titleInput, next);
      titleInput.dispatchEvent(new Event('input', { bubbles: true }));
      titleInput.focus();
    };

    for (const p of paths) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cl-suggestion-pill';
      btn.textContent = p.split('/').join('▸');
      btn.addEventListener('click', () => {
        const bracketed = p.split('/').map((s) => `[${s}]`).join('');
        insertPrefix(bracketed);
      });
      bar.appendChild(btn);
    }

    titleInput.parentNode.insertBefore(bar, titleInput.nextSibling);
  }

  /* =========================================================================
   * 11. Bootstrap & Resilient MutationObserver
   * ========================================================================= */

  let filterTimer = null;
  function scheduleFilterApply() {
    if (filterTimer) clearTimeout(filterTimer);
    filterTimer = setTimeout(() => {
      if (!document.getElementById('cl-sidebar-section')) {
        renderSidebar();
      }
      applyCalendarFilter();
      enhanceNativeEventEditor();
    }, 120);
  }

  function init() {
    if (!getCurrentUser()) return;
    renderSidebar();
    syncAllEvents();

    const observer = new MutationObserver(() => scheduleFilterApply());
    observer.observe(document.body, { childList: true, subtree: true });

    // Re-sync periodically when tab regains focus
    window.addEventListener('focus', () => {
      syncAllEvents();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);
