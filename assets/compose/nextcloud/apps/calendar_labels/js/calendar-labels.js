(function (root) {
  'use strict';

  /* =========================================================================
   * 1. Pure Core Logic (VEVENT + VTODO + RRULE, exported for Node/Bun tests)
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

  const WEEKDAY_CODES = ['SU', 'MO', 'TU', 'WE', 'TH', 'FR', 'SA'];
  const WEEKDAY_LABELS = { SU: 'Sun', MO: 'Mon', TU: 'Tue', WE: 'Wed', TH: 'Thu', FR: 'Fri', SA: 'Sat' };

  function unfoldIcs(icsText) {
    return String(icsText || '').replace(/\r?\n[ \t]/g, '');
  }

  function unescapeIcsText(val) {
    return String(val || '')
      .replace(/\\n/gi, '\n')
      .replace(/\\,/g, ',')
      .replace(/\\;/g, ';')
      .replace(/\\\\/g, '\\');
  }

  function escapeIcsText(val) {
    return String(val || '')
      .replace(/\\/g, '\\\\')
      .replace(/;/g, '\\;')
      .replace(/,/g, '\\,')
      .replace(/\r?\n/g, '\\n');
  }

  function pad2(n) {
    return String(n).padStart(2, '0');
  }

  function toIsoDate(dt) {
    return `${dt.getFullYear()}-${pad2(dt.getMonth() + 1)}-${pad2(dt.getDate())}`;
  }

  function parseIcsDate(raw) {
    if (!raw) return null;
    const clean = raw.trim();
    const mDate = /^(\d{4})(\d{2})(\d{2})$/.exec(clean);
    if (mDate) {
      return {
        date: new Date(Number(mDate[1]), Number(mDate[2]) - 1, Number(mDate[3]), 0, 0, 0),
        allDay: true,
        isoDate: `${mDate[1]}-${mDate[2]}-${mDate[3]}`,
        timeStr: '',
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
        isoDate: toIsoDate(dt),
        timeStr: `${pad2(dt.getHours())}:${pad2(dt.getMinutes())}`,
      };
    }
    return null;
  }

  /**
   * Parse RFC 5545 RRULE string into structured parts.
   */
  function parseRrule(rrule) {
    if (!rrule) return null;
    const parts = {};
    for (const seg of String(rrule).trim().replace(/^RRULE:/i, '').split(';')) {
      const eq = seg.indexOf('=');
      if (eq === -1) continue;
      parts[seg.slice(0, eq).toUpperCase()] = seg.slice(eq + 1).toUpperCase();
    }
    if (!parts.FREQ) return null;
    return {
      raw: String(rrule).trim().replace(/^RRULE:/i, ''),
      freq: parts.FREQ,
      interval: Math.max(1, Number(parts.INTERVAL) || 1),
      byday: parts.BYDAY ? parts.BYDAY.split(',').map((s) => s.replace(/^[-+]?\d+/, '')).filter(Boolean) : [],
      until: parts.UNTIL ? parseIcsDate(parts.UNTIL) : null,
      count: parts.COUNT ? Number(parts.COUNT) : null,
    };
  }

  /**
   * Apply a recurrence end selector to an RRULE base string.
   * endMode: 'NONE' (Never), 'UNTIL' (On date), or 'COUNT' (After N times).
   * For UNTIL, endDate is 'YYYY-MM-DD' and is converted to an inclusive UTC end-of-day stamp.
   */
  function applyRruleEnd(rrule, endMode, endDate, endCount) {
    const raw = String(rrule || '').trim().replace(/^RRULE:/i, '');
    if (!raw) return '';
    const mode = String(endMode || 'NONE').toUpperCase();
    const parts = raw.split(';').filter((seg) => seg && !/^(UNTIL|COUNT)=/i.test(seg));
    if (mode === 'UNTIL' && endDate) {
      const clean = String(endDate).replace(/-/g, '').trim();
      const m = /^(\d{8})/.exec(clean);
      if (m) parts.push(`UNTIL=${m[1]}T235959Z`);
    } else if (mode === 'COUNT' && Number(endCount) > 0) {
      parts.push(`COUNT=${Math.floor(Number(endCount))}`);
    }
    return parts.join(';');
  }

  /**
   * Sort decorated entries by effective date without mutating the input.
   * direction: 'asc' (oldest-first) or 'desc' (newest-first); ties break by summary.
   * Entries without a date always sort last.
   */
  function sortEntries(entries, direction = 'asc') {
    const desc = direction === 'desc';
    return [...(entries || [])].sort((a, b) => {
      const ta = a && a.effDate ? a.effDate.getTime() : null;
      const tb = b && b.effDate ? b.effDate.getTime() : null;
      if (ta !== null && tb !== null && ta !== tb) return desc ? tb - ta : ta - tb;
      if (ta === null && tb !== null) return 1;
      if (ta !== null && tb === null) return -1;
      const sa = String((a && a.item && a.item.summary) || (a && a.summary) || '');
      const sb = String((b && b.item && b.item.summary) || (b && b.summary) || '');
      return desc ? sb.localeCompare(sa) : sa.localeCompare(sb);
    });
  }

  /**
   * Human-friendly label for an RRULE (e.g. "Weekly (Sun)", "Every 2 weeks", "Monthly").
   */
  function formatRruleLabel(rrule) {
    const p = parseRrule(rrule);
    if (!p) return '';
    const map = { DAILY: 'Daily', WEEKLY: 'Weekly', MONTHLY: 'Monthly', YEARLY: 'Yearly' };
    const unitMap = { DAILY: 'days', WEEKLY: 'weeks', MONTHLY: 'months', YEARLY: 'years' };
    const base = p.interval > 1 ? `Every ${p.interval} ${unitMap[p.freq] || p.freq.toLowerCase()}` : (map[p.freq] || p.freq);
    if (p.freq === 'WEEKLY' && p.byday.length > 0) {
      const days = p.byday.map((d) => WEEKDAY_LABELS[d] || d).join(',');
      return `${base} (${days})`;
    }
    return base;
  }

  /**
   * Add an EXDATE for a specific ISO date ('YYYY-MM-DD') to an existing ICS payload.
   */
  function addExdateToIcs(icsText, occIso, item) {
    const cleanDate = String(occIso || '').replace(/-/g, '');
    if (!cleanDate) return icsText;
    let exLine;
    if (item && item.allDay) {
      exLine = `EXDATE;VALUE=DATE:${cleanDate}`;
    } else {
      const startTime = ((item && item.startTimeStr) || DEFAULT_SETTINGS.defaultStartTime).replace(/:/g, '');
      const tz = (item && item.tzid) || DEFAULT_SETTINGS.timezone;
      exLine = `EXDATE;TZID=${tz}:${cleanDate}T${startTime}00`;
    }
    return String(icsText).replace(/END:VEVENT/, `${exLine}\r\nEND:VEVENT`);
  }

  /**
   * Truncate an RRULE in an ICS payload so it ends strictly before occIso ('YYYY-MM-DD').
   */
  function truncateRruleUntil(icsText, occIso) {
    const [y, m, d] = String(occIso || '').split('-').map(Number);
    if (!y || !m || !d) return icsText;
    const prev = new Date(Date.UTC(y, m - 1, d - 1, 23, 59, 59));
    const untilStr = `${prev.getUTCFullYear()}${pad2(prev.getUTCMonth() + 1)}${pad2(prev.getUTCDate())}T235959Z`;
    return String(icsText).replace(/^RRULE:([^\r\n]+)/m, (_, rawRule) => {
      const kept = rawRule
        .split(';')
        .filter((part) => !/^UNTIL=/i.test(part) && !/^COUNT=/i.test(part));
      kept.push(`UNTIL=${untilStr}`);
      return `RRULE:${kept.join(';')}`;
    });
  }

  /**
   * Expand a recurring item into all real occurrence Dates within [windowStart, windowEnd],
   * respecting INTERVAL, BYDAY, UNTIL, COUNT, EXDATE, and a safety cap maxOccurrences.
   */
  function expandOccurrences(item, windowStart, windowEnd, maxOccurrences) {
    if (!item || !item.primaryDate) return [];
    const base = item.primaryDate;
    const exSet = new Set(Array.isArray(item.exdates) ? item.exdates : []);
    if (!item.rrule) {
      if (exSet.has(toIsoDate(base))) return [];
      if (windowStart && base.getTime() < windowStart.getTime()) return [];
      if (windowEnd && base.getTime() > windowEnd.getTime()) return [];
      return [base];
    }

    const p = parseRrule(item.rrule);
    if (!p) return [base];

    const cap = maxOccurrences || (p.freq === 'DAILY' ? 90 : 52);
    const startMs = windowStart ? windowStart.getTime() : -Infinity;
    const endMs = Math.min(
      windowEnd ? windowEnd.getTime() : Infinity,
      p.until && p.until.date ? p.until.date.getTime() : Infinity
    );
    const maxTotalCount = p.count || Infinity;

    const results = [];
    let generatedTotal = 0;

    function maybePush(dt) {
      if (dt.getTime() >= startMs && !exSet.has(toIsoDate(dt))) {
        results.push(new Date(dt.getTime()));
      }
    }

    if (p.freq === 'DAILY') {
      const cur = new Date(base.getTime());
      let safety = 0;
      while (cur.getTime() <= endMs && generatedTotal < maxTotalCount && results.length < cap && safety < 4000) {
        generatedTotal++;
        maybePush(cur);
        cur.setDate(cur.getDate() + p.interval);
        safety++;
      }
    } else if (p.freq === 'WEEKLY') {
      const targetDays = p.byday.length > 0
        ? p.byday.map((d) => WEEKDAY_CODES.indexOf(d)).filter((i) => i >= 0)
        : [base.getDay()];
      const cur = new Date(base.getTime());
      const baseMidnight = new Date(base.getFullYear(), base.getMonth(), base.getDate()).getTime();
      let safety = 0;
      while (cur.getTime() <= endMs && generatedTotal < maxTotalCount && results.length < cap && safety < 4000) {
        const curMidnight = new Date(cur.getFullYear(), cur.getMonth(), cur.getDate()).getTime();
        const weeksDiff = Math.floor((curMidnight - baseMidnight) / (7 * 86400000));
        if (weeksDiff >= 0 && weeksDiff % p.interval === 0 && targetDays.includes(cur.getDay())) {
          generatedTotal++;
          maybePush(cur);
        }
        cur.setDate(cur.getDate() + 1);
        safety++;
      }
    } else if (p.freq === 'MONTHLY') {
      const cur = new Date(base.getTime());
      let safety = 0;
      while (cur.getTime() <= endMs && generatedTotal < maxTotalCount && results.length < cap && safety < 500) {
        generatedTotal++;
        maybePush(cur);
        cur.setMonth(cur.getMonth() + p.interval);
        safety++;
      }
    } else if (p.freq === 'YEARLY') {
      const cur = new Date(base.getTime());
      let safety = 0;
      while (cur.getTime() <= endMs && generatedTotal < maxTotalCount && results.length < cap && safety < 100) {
        generatedTotal++;
        maybePush(cur);
        cur.setFullYear(cur.getFullYear() + p.interval);
        safety++;
      }
    } else {
      if (base.getTime() >= startMs && base.getTime() <= endMs && !exSet.has(toIsoDate(base))) results.push(base);
    }

    return results;
  }

  /**
   * Compute the next occurrence >= refDate for a recurring item (or primaryDate if already >= refDate).
   */
  function getEffectiveDate(item, refDate) {
    if (!item || !item.primaryDate) return null;
    if (!item.rrule) return item.primaryDate;
    const ref = refDate || new Date();
    const refStart = new Date(ref.getFullYear(), ref.getMonth(), ref.getDate());
    const farEnd = new Date(ref.getFullYear() + 3, ref.getMonth(), ref.getDate());
    const occs = expandOccurrences(item, refStart, farEnd, 1);
    return occs.length > 0 ? occs[0] : item.primaryDate;
  }

  /**
   * Parse VEVENT or VTODO blocks from raw ICS text.
   */
  function parseIcsItems(icsText, meta, componentType) {
    const comp = componentType === 'VTODO' ? 'VTODO' : 'VEVENT';
    const unfolded = unfoldIcs(icsText);
    const items = [];
    const blockRe = new RegExp(`BEGIN:${comp}[\\s\\S]*?END:${comp}`, 'g');
    const blocks = unfolded.match(blockRe) || [];

    for (const block of blocks) {
      const lines = block.split(/\r?\n/);
      let uid = '';
      let summary = '';
      let description = '';
      let dtstartRaw = '';
      let dtendRaw = '';
      let dueRaw = '';
      let rrule = '';
      let tzid = '';
      let status = comp === 'VTODO' ? 'NEEDS-ACTION' : 'CONFIRMED';
      let priority = 0;
      const categories = [];
      const reminders = [];
      const exdates = [];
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

        const colonIdx = line.indexOf(':');
        if (colonIdx === -1) continue;
        const propPart = line.slice(0, colonIdx);
        const value = line.slice(colonIdx + 1);
        const propName = propPart.split(';')[0].toUpperCase();

        if (inAlarm) {
          if (propName === 'TRIGGER') reminders.push(value.trim());
          continue;
        }

        if (propName === 'UID') uid = value.trim();
        else if (propName === 'SUMMARY') summary = unescapeIcsText(value);
        else if (propName === 'DESCRIPTION') description = unescapeIcsText(value);
        else if (propName === 'DTSTART') {
          dtstartRaw = value.trim();
          const tzM = /TZID=([^;]+)/i.exec(propPart);
          if (tzM) tzid = tzM[1];
        }
        else if (propName === 'DTEND') dtendRaw = value.trim();
        else if (propName === 'DUE') dueRaw = value.trim();
        else if (propName === 'RRULE') rrule = value.trim();
        else if (propName === 'EXDATE') {
          for (const rawEx of value.split(',')) {
            const pEx = parseIcsDate(rawEx.trim());
            if (pEx && pEx.isoDate) exdates.push(pEx.isoDate);
          }
        }
        else if (propName === 'STATUS') status = value.trim().toUpperCase();
        else if (propName === 'PRIORITY') priority = Number(value.trim()) || 0;
        else if (propName === 'CATEGORIES') {
          for (const c of value.split(',')) {
            const trimmed = unescapeIcsText(c).trim();
            if (trimmed) categories.push(trimmed);
          }
        }
      }

      const start = parseIcsDate(dtstartRaw);
      const end = parseIcsDate(dtendRaw);
      const due = parseIcsDate(dueRaw);
      const primaryDate = comp === 'VTODO' ? (due || start) : start;
      let endIsoDate = end ? end.isoDate : '';
      if (end && start && start.allDay && end.date) {
        // RFC 5545 all-day DTEND is exclusive; subtract 1 day for inclusive end date
        const inc = new Date(end.date.getTime() - 86400000);
        if (inc.getTime() >= start.date.getTime()) endIsoDate = toIsoDate(inc);
      }

      items.push({
        kind: comp,
        uid: uid || `${summary}-${dtstartRaw || dueRaw}`,
        summary,
        description,
        start: start ? start.date : null,
        end: end ? end.date : null,
        due: due ? due.date : null,
        primaryDate: primaryDate ? primaryDate.date : null,
        allDay: primaryDate ? primaryDate.allDay : false,
        isoDate: primaryDate ? primaryDate.isoDate : '',
        endIsoDate,
        startTimeStr: start ? start.timeStr : '',
        endTimeStr: end ? end.timeStr : '',
        dueTimeStr: due ? due.timeStr : '',
        rrule,
        tzid,
        exdates,
        isRecurring: Boolean(rrule),
        rruleLabel: formatRruleLabel(rrule),
        status,
        completed: status === 'COMPLETED',
        priority,
        categories,
        reminders,
        rawIcs: icsText,
        calendarId: meta ? meta.id : '',
        calendarName: meta ? meta.name : '',
        calendarColor: meta ? meta.color : '#0082c9',
        calendarHref: meta ? meta.calendarHref || '' : '',
        href: meta ? meta.href || '' : '',
      });
    }
    return items;
  }

  function parseIcsEvents(icsText, meta) {
    return parseIcsItems(icsText, meta, 'VEVENT');
  }

  function parseEventLabels(item, crossCuttingTags) {
    const crossSet = new Set((crossCuttingTags || DEFAULT_SETTINGS.crossCuttingTags).map((t) => t.toLowerCase()));
    const summary = String((item && item.summary) || '');
    const categories = Array.isArray(item && item.categories) ? item.categories : [];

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
    if (hierarchyTokens.length > 0) paths.push(hierarchyTokens);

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
        if (!crossTags.some((t) => t.toLowerCase() === cat.toLowerCase())) crossTags.push(cat);
      } else if (!flatInBrackets.has(cat.toLowerCase())) {
        const key = cat.toLowerCase();
        if (!seenPathKeys.has(key)) {
          paths.push([cat]);
          seenPathKeys.add(key);
        }
      }
    }

    const matchKeys = new Set();
    for (const p of paths) {
      let acc = '';
      for (const seg of p) {
        acc = acc ? `${acc}/${seg}` : seg;
        matchKeys.add(acc.toLowerCase());
      }
    }
    for (const ct of crossTags) matchKeys.add(`@tag:${ct.toLowerCase()}`);

    const untagged = paths.length === 0 && crossTags.length === 0;
    return { paths, crossTags, matchKeys, cleanTitle: cleanTitle || summary, untagged };
  }

  function buildLabelTree(items, crossCuttingTags) {
    const rootChildren = new Map();
    const crossCounts = new Map();
    let untaggedCount = 0;

    for (const item of items) {
      const parsed = item._labels || parseEventLabels(item, crossCuttingTags);
      item._labels = parsed;
      if (parsed.untagged) {
        untaggedCount += 1;
        continue;
      }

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
          if (i === path.length - 1) node.directCount += 1;
          levelMap = node.childrenMap;
        }
      }

      for (const ct of parsed.crossTags) {
        const k = ct.toLowerCase();
        if (!crossCounts.has(k)) crossCounts.set(k, { name: ct, key: `@tag:${k}`, count: 0 });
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
      totalEvents: items.length,
    };
  }

  /**
   * Filter items by labels AND recurrenceFilter ('all' | 'oneoff' | 'recurring').
   */
  function filterEvents(items, selectedKeys, mode, recurrenceFilter) {
    let out = items;
    if (selectedKeys && selectedKeys.length > 0) {
      const keys = selectedKeys.map((k) => k.toLowerCase());
      const useAnd = mode === 'AND';
      out = out.filter((item) => {
        const parsed = item._labels || parseEventLabels(item);
        const matchesOne = (k) => (k === '@untagged' ? parsed.untagged : parsed.matchKeys.has(k));
        return useAnd ? keys.every(matchesOne) : keys.some(matchesOne);
      });
    }
    if (recurrenceFilter === 'recurring') {
      out = out.filter((item) => Boolean(item.isRecurring || item.rrule));
    } else if (recurrenceFilter === 'oneoff') {
      out = out.filter((item) => !(item.isRecurring || item.rrule));
    }
    return out;
  }

  function makeDtstamp() {
    const now = new Date();
    return `${now.getUTCFullYear()}${pad2(now.getUTCMonth() + 1)}${pad2(now.getUTCDate())}T${pad2(now.getUTCHours())}${pad2(now.getUTCMinutes())}${pad2(now.getUTCSeconds())}Z`;
  }

  function buildIcsEvent(opts) {
    const labels = Array.isArray(opts.labels) ? opts.labels.filter(Boolean) : [];
    const isDeadline = Boolean(opts.isDeadline);
    const allTokens = isDeadline ? ['Deadline', ...labels.filter((l) => l.toLowerCase() !== 'deadline')] : labels;
    const prefix = allTokens.map((t) => `[${t}]`).join('');
    const rawTitle = String(opts.title || '').trim();
    const summary = prefix ? `${prefix} ${rawTitle}`.trim() : rawTitle;

    const dateStr = String(opts.date || '').replace(/-/g, '');
    const endDateStr = String(opts.endDate || opts.date || '').replace(/-/g, '');
    const startTime = String(opts.startTime || DEFAULT_SETTINGS.defaultStartTime).replace(/:/g, '');
    const endTime = String(opts.endTime || DEFAULT_SETTINGS.defaultEndTime).replace(/:/g, '');
    const tz = opts.timezone || DEFAULT_SETTINGS.timezone;
    const rrule = opts.rrule ? String(opts.rrule).trim().replace(/^RRULE:/i, '') : '';
    const exdates = Array.isArray(opts.exdates) ? opts.exdates.filter(Boolean) : [];

    const slug = (allTokens.join('-') + '-' + rawTitle)
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 48) || 'event';

    const host = opts.uidDomain || 'calendar.local';
    const uid = opts.uid || `${slug}-${dateStr}@${host}`;
    const dtstamp = makeDtstamp();

    let dtstartLine;
    let dtendLine;
    if (opts.allDay) {
      const refEnd = endDateStr >= dateStr ? endDateStr : dateStr;
      const d = new Date(Number(refEnd.slice(0, 4)), Number(refEnd.slice(4, 6)) - 1, Number(refEnd.slice(6, 8)) + 1);
      const nextDate = `${d.getFullYear()}${pad2(d.getMonth() + 1)}${pad2(d.getDate())}`;
      dtstartLine = `DTSTART;VALUE=DATE:${dateStr}`;
      dtendLine = `DTEND;VALUE=DATE:${nextDate}`;
    } else {
      const finalEnd = endDateStr >= dateStr ? endDateStr : dateStr;
      dtstartLine = `DTSTART;TZID=${tz}:${dateStr}T${startTime}00`;
      dtendLine = `DTEND;TZID=${tz}:${finalEnd}T${endTime}00`;
    }

    const categories = opts.syncCategories !== false ? allTokens : [];
    // Rule: recurring events have NO default reminders unless explicitly passed
    const reminders = Array.isArray(opts.reminders)
      ? opts.reminders.filter(Boolean)
      : (rrule ? [] : DEFAULT_SETTINGS.defaultReminders);

    const lines = [
      'BEGIN:VCALENDAR',
      'VERSION:2.0',
      'PRODID:-//CalendarLabels//Nextcloud CalDAV//EN',
      'BEGIN:VEVENT',
      `UID:${uid}`,
      `DTSTAMP:${dtstamp}`,
      dtstartLine,
      dtendLine,
    ];
    if (rrule) lines.push(`RRULE:${rrule}`);
    for (const exIso of exdates) {
      const exClean = String(exIso).replace(/-/g, '');
      if (!exClean) continue;
      if (opts.allDay) lines.push(`EXDATE;VALUE=DATE:${exClean}`);
      else lines.push(`EXDATE;TZID=${tz}:${exClean}T${startTime}00`);
    }
    lines.push(`SUMMARY:${escapeIcsText(summary)}`);
    if (opts.description && String(opts.description).trim()) {
      lines.push(`DESCRIPTION:${escapeIcsText(String(opts.description).trim())}`);
    }
    if (categories.length > 0) {
      lines.push(`CATEGORIES:${categories.map(escapeIcsText).join(',')}`);
    }
    lines.push('STATUS:CONFIRMED');

    for (const trig of reminders) {
      lines.push('BEGIN:VALARM', 'ACTION:DISPLAY', 'DESCRIPTION:Reminder', `TRIGGER:${trig}`, 'END:VALARM');
    }

    lines.push('END:VEVENT', 'END:VCALENDAR');
    return {
      uid,
      filename: `${slug}-${dateStr}.ics`,
      summary,
      ics: lines.join('\r\n') + '\r\n',
    };
  }

  function buildIcsTodo(opts) {
    const labels = Array.isArray(opts.labels) ? opts.labels.filter(Boolean) : [];
    const isDeadline = Boolean(opts.isDeadline);
    const allTokens = isDeadline ? ['Deadline', ...labels.filter((l) => l.toLowerCase() !== 'deadline')] : labels;
    const prefix = allTokens.map((t) => `[${t}]`).join('');
    const rawTitle = String(opts.title || '').trim();
    const summary = prefix ? `${prefix} ${rawTitle}`.trim() : rawTitle;

    const dateStr = String(opts.date || '').replace(/-/g, '');
    const dueTime = String(opts.dueTime || opts.startTime || DEFAULT_SETTINGS.defaultStartTime).replace(/:/g, '');
    const tz = opts.timezone || DEFAULT_SETTINGS.timezone;
    const rrule = opts.rrule ? String(opts.rrule).trim().replace(/^RRULE:/i, '') : '';

    const slug = (allTokens.join('-') + '-' + rawTitle)
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 48) || 'task';

    const host = opts.uidDomain || 'calendar.local';
    const dtstamp = makeDtstamp();
    const uid = opts.uid || `${slug}-${dateStr || dtstamp.slice(0, 8)}@${host}`;
    const status = opts.completed ? 'COMPLETED' : (opts.status || 'NEEDS-ACTION');
    const priority = Number(opts.priority) || 0;
    const categories = opts.syncCategories !== false ? allTokens : [];
    const reminders = Array.isArray(opts.reminders) ? opts.reminders.filter(Boolean) : [];

    const lines = [
      'BEGIN:VCALENDAR',
      'VERSION:2.0',
      'PRODID:-//CalendarLabels//Nextcloud CalDAV//EN',
      'BEGIN:VTODO',
      `UID:${uid}`,
      `DTSTAMP:${dtstamp}`,
      `SUMMARY:${escapeIcsText(summary)}`,
      `STATUS:${status}`,
    ];

    if (dateStr) lines.push(`DUE;TZID=${tz}:${dateStr}T${dueTime}00`);
    if (rrule) lines.push(`RRULE:${rrule}`);
    if (status === 'COMPLETED') lines.push(`COMPLETED:${dtstamp}`, 'PERCENT-COMPLETE:100');
    if (priority > 0) lines.push(`PRIORITY:${priority}`);
    if (opts.description && String(opts.description).trim()) {
      lines.push(`DESCRIPTION:${escapeIcsText(String(opts.description).trim())}`);
    }
    if (categories.length > 0) lines.push(`CATEGORIES:${categories.map(escapeIcsText).join(',')}`);
    for (const trig of reminders) {
      lines.push('BEGIN:VALARM', 'ACTION:DISPLAY', 'DESCRIPTION:Reminder', `TRIGGER:${trig}`, 'END:VALARM');
    }

    lines.push('END:VTODO', 'END:VCALENDAR');
    return {
      uid,
      filename: `${slug}-${dateStr || 'todo'}.ics`,
      summary,
      ics: lines.join('\r\n') + '\r\n',
    };
  }

  function colorForLabel(name) {
    if (String(name).toLowerCase() === 'deadline') return '#d93025';
    const palette = [
      '#0082c9', '#2e7d32', '#6a1b9a', '#ef6c00', '#00838f',
      '#ad1457', '#283593', '#558b2f', '#c62828', '#0277bd',
    ];
    let h = 0;
    const s = String(name || '');
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return palette[h % palette.length];
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
      DEFAULT_SETTINGS,
      parseRrule,
      applyRruleEnd,
      sortEntries,
      formatRruleLabel,
      addExdateToIcs,
      truncateRruleUntil,
      expandOccurrences,
      getEffectiveDate,
      parseIcsItems,
      parseIcsEvents,
      parseEventLabels,
      buildLabelTree,
      filterEvents,
      buildIcsEvent,
      buildIcsTodo,
      colorForLabel,
    };
  }

  if (typeof window === 'undefined' || typeof document === 'undefined') return;

  /* =========================================================================
   * 2. App Mode Detection & Persistent State
   * ========================================================================= */

  const IS_TASKS = window.location.pathname.includes('/apps/tasks');
  const COMPONENT_TYPE = IS_TASKS ? 'VTODO' : 'VEVENT';
  const STORAGE_PREFIX = IS_TASKS ? 'cl_tasks_v2_' : 'cl_cal_v2_';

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
    } catch (_) {}
  }

  const state = {
    settings: Object.assign({}, DEFAULT_SETTINGS, loadJson('cl_settings_v1', {})),
    expanded: new Set(loadJson(`${STORAGE_PREFIX}expanded`, [])),
    selected: loadJson(`${STORAGE_PREFIX}selected`, []),
    recurrenceFilter: loadJson(`${STORAGE_PREFIX}recFilter`, 'all'), // 'all' | 'oneoff' | 'recurring'
    listOpen: loadJson(`${STORAGE_PREFIX}listOpen`, false),
    searchQuery: '',
    listSearchQuery: '',
    calendars: [],
    items: [],
    tree: { nodes: [], crossTags: [], untaggedCount: 0, totalEvents: 0 },
    loading: false,
    sectionCollapsed: false,
    listTab: IS_TASKS ? 'open' : 'upcoming',
    activeItemUid: null,
    activeOccIso: null,
    editMode: false,
  };

  function persistExpanded() { saveJson(`${STORAGE_PREFIX}expanded`, Array.from(state.expanded)); }
  function persistSelected() { saveJson(`${STORAGE_PREFIX}selected`, state.selected); }
  function persistRecFilter() { saveJson(`${STORAGE_PREFIX}recFilter`, state.recurrenceFilter); }
  function persistListOpen() { saveJson(`${STORAGE_PREFIX}listOpen`, state.listOpen); }
  function persistSettings() { saveJson('cl_settings_v1', state.settings); }

  function isNativeEventDeepLink() {
    const p = window.location.pathname || '';
    return /\/apps\/calendar\/(?:[^/]+\/[^/]+\/)?edit\//.test(p);
  }

  function isListViewActive() {
    if (isNativeEventDeepLink()) return false;
    return Boolean(state.listOpen || state.selected.length > 0 || state.recurrenceFilter !== 'all');
  }

  function closeListView() {
    state.selected = [];
    state.recurrenceFilter = 'all';
    state.listOpen = false;
    state.activeItemUid = null;
    state.editMode = false;
    persistSelected();
    persistRecFilter();
    persistListOpen();
    renderSidebar();
    renderMainPane();
    window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')));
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
   * 3. Authenticated CalDAV Client (VEVENT & VTODO)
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
    const headers = Object.assign({ requesttoken: getRequestToken() }, (options && options.headers) || {});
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
      if (href.endsWith(`/calendars/${encodeURIComponent(getCurrentUser())}/`)) continue;
      if (/\/(inbox|outbox|trashbin)\/?$/i.test(href)) continue;

      const compEls = Array.from(r.getElementsByTagNameNS('urn:ietf:params:xml:ns:caldav', 'comp'));
      if (!compEls.some((el) => (el.getAttribute('name') || '').toUpperCase() === COMPONENT_TYPE)) continue;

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

  async function fetchCollectionItems(cal) {
    const body = `<?xml version="1.0" encoding="utf-8" ?>
      <c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
        <d:prop>
          <d:getetag/>
          <c:calendar-data/>
        </d:prop>
        <c:filter>
          <c:comp-filter name="VCALENDAR">
            <c:comp-filter name="${COMPONENT_TYPE}"/>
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
      const meta = Object.assign({}, cal, {
        calendarHref: cal.href,
        href: hrefEl ? hrefEl.textContent.trim() : cal.href,
      });
      const parsed = parseIcsItems(dataEl.textContent, meta, COMPONENT_TYPE);
      for (const item of parsed) {
        item._labels = parseEventLabels(item, state.settings.crossCuttingTags);
        all.push(item);
      }
    }
    return all;
  }

  async function syncAllItems() {
    if (state.loading) return;
    state.loading = true;
    renderSidebar();
    try {
      const calendars = await discoverCalendars();
      state.calendars = calendars;
      const chunks = await Promise.all(calendars.map((c) => fetchCollectionItems(c).catch(() => [])));
      const merged = [];
      for (const arr of chunks) merged.push(...arr);
      state.items = merged;
      state.tree = buildLabelTree(merged, state.settings.crossCuttingTags);
    } catch (err) {
      console.error('[calendar_labels] CalDAV sync failed:', err);
    } finally {
      state.loading = false;
      renderSidebar();
      renderMainPane();
    }
  }

  async function putItemCalDav(targetUrl, icsBody) {
    const res = await davFetch(targetUrl, {
      method: 'PUT',
      headers: { 'Content-Type': 'text/calendar; charset=utf-8' },
      body: icsBody,
    });
    if (!res.ok) throw new Error(`CalDAV PUT failed (${res.status})`);
    return targetUrl;
  }

  async function deleteItemCalDav(targetUrl) {
    const res = await davFetch(targetUrl, { method: 'DELETE' });
    if (!res.ok) throw new Error(`CalDAV DELETE failed (${res.status})`);
  }

  async function toggleTaskCompleted(item) {
    if (!item || !item.href) return;
    const labels = item._labels && item._labels.paths[0] ? item._labels.paths[0] : [];
    const isDeadline = item._labels ? item._labels.crossTags.some((t) => t.toLowerCase() === 'deadline') : false;
    const payload = buildIcsTodo({
      uid: item.uid,
      labels,
      isDeadline,
      title: item._labels ? item._labels.cleanTitle : item.summary,
      date: item.isoDate || '',
      dueTime: item.dueTimeStr || state.settings.defaultStartTime,
      timezone: state.settings.timezone,
      rrule: item.rrule,
      completed: !item.completed,
      priority: item.priority,
      description: item.description,
      reminders: item.reminders,
      syncCategories: state.settings.syncCategoriesFromBrackets,
    });
    await putItemCalDav(item.href, payload.ics);
    showToast(!item.completed ? 'Task completed' : 'Task reopened');
    await syncAllItems();
  }

  /* =========================================================================
   * 4. Sidebar Nested Tree (Vaultwarden-style) + Recurrence Quick Pills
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

  function closeMobileSidebarIfNeeded() {
    if (window.innerWidth > 768) return;
    const nav = document.querySelector('#app-navigation, .app-navigation');
    if (nav && !nav.classList.contains('app-navigation--closed')) {
      const toggle = document.querySelector('.app-navigation-toggle');
      if (toggle) toggle.click();
    }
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
    state.listOpen = state.selected.length > 0 || state.recurrenceFilter !== 'all';
    state.activeItemUid = null;
    state.editMode = false;
    persistSelected();
    persistListOpen();
    renderSidebar();
    renderMainPane();
    if (!multiSelect) closeMobileSidebarIfNeeded();
  }

  function setRecurrenceFilter(val, fromSidebar) {
    if (fromSidebar && val === 'all' && state.listOpen && state.recurrenceFilter === 'all' && state.selected.length === 0) {
      closeListView();
      return;
    }
    state.recurrenceFilter = val;
    state.listOpen = true;
    state.activeItemUid = null;
    state.editMode = false;
    persistRecFilter();
    persistListOpen();
    renderSidebar();
    renderMainPane();
    if (fromSidebar) closeMobileSidebarIfNeeded();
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
      quickAdd.title = `New ${IS_TASKS ? 'task' : 'event'} in [${node.path.split('/').join('][')}]`;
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
    btnAdd.title = `New labeled ${IS_TASKS ? 'task' : 'event'}`;
    btnAdd.textContent = '+';
    btnAdd.addEventListener('click', () => openCreateModal({}));

    const btnRefresh = document.createElement('button');
    btnRefresh.type = 'button';
    btnRefresh.className = 'cl-icon-btn';
    btnRefresh.title = 'Refresh from CalDAV';
    btnRefresh.textContent = state.loading ? '…' : '↻';
    btnRefresh.addEventListener('click', () => syncAllItems());

    const btnSettings = document.createElement('button');
    btnSettings.type = 'button';
    btnSettings.className = 'cl-icon-btn';
    btnSettings.title = 'Calendar Labels defaults';
    btnSettings.textContent = '⚙';
    btnSettings.addEventListener('click', () => openSettingsModal());

    actions.append(btnAdd, btnRefresh, btnSettings);
    header.append(title, actions);
    section.appendChild(header);

    if (state.sectionCollapsed) return;

    // Recurrence quick filter bar (works globally or combined with selected labels)
    const recBar = document.createElement('div');
    recBar.className = 'cl-sidebar-rec-bar';
    for (const [val, lbl] of [['all', 'All'], ['oneoff', 'One-off'], ['recurring', '↻ Recur']]) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'cl-rec-pill' + (isListViewActive() && state.recurrenceFilter === val ? ' cl-active' : '');
      b.textContent = lbl;
      b.addEventListener('click', () => setRecurrenceFilter(val, true));
      recBar.appendChild(b);
    }
    section.appendChild(recBar);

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
      const oldTree = section.querySelector('.cl-tree');
      if (oldTree) {
        oldTree.innerHTML = '';
        renderTreeNodes(state.tree.nodes, oldTree);
      }
    });
    searchWrap.append(searchInput, clearBtn);
    section.appendChild(searchWrap);

    const treeUl = document.createElement('ul');
    treeUl.className = 'cl-tree';
    renderTreeNodes(state.tree.nodes, treeUl);
    section.appendChild(treeUl);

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

    const meta = document.createElement('div');
    meta.className = 'cl-meta-row';
    const recCount = state.items.filter((i) => i.isRecurring).length;
    const countLabel = document.createElement('span');
    countLabel.textContent = `${state.tree.totalEvents} ${IS_TASKS ? 'tasks' : 'events'} · ${recCount} ↻`;
    const modeBtn = document.createElement('button');
    modeBtn.type = 'button';
    modeBtn.className = 'cl-mode-toggle';
    modeBtn.textContent = `Match: ${state.settings.filterMode}`;
    modeBtn.title = 'Toggle multi-label match mode (OR / AND)';
    modeBtn.addEventListener('click', () => {
      state.settings.filterMode = state.settings.filterMode === 'OR' ? 'AND' : 'OR';
      persistSettings();
      renderSidebar();
      renderMainPane();
    });
    meta.append(countLabel, modeBtn);
    section.appendChild(meta);
  }

  /* =========================================================================
   * 5. Full-Pane Contiguous Chronological List View + Right Detail Panel
   * ========================================================================= */

  function getAppContentRoot() {
    return document.querySelector('#app-content-vue') || document.querySelector('#app-content') || document.querySelector('main.app-content');
  }

  function jumpToCalendarDate(isoDate) {
    if (!isoDate) return;
    state.selected = [];
    state.recurrenceFilter = 'all';
    state.activeItemUid = null;
    persistSelected();
    persistRecFilter();
    const webroot = (window.OC && window.OC.webroot) || '';
    window.location.href = `${webroot}/apps/calendar/dayGridMonth/${isoDate}`;
  }

  function formatDateHeader(isoDate) {
    if (!isoDate) return { title: 'No Date', sub: '', isPast: false };
    const [y, m, d] = isoDate.split('-').map(Number);
    const dt = new Date(y, m - 1, d);
    const title = dt.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
    const today = new Date();
    const t0 = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
    const diffDays = Math.round((dt.getTime() - t0) / 86400000);
    let sub = '';
    if (diffDays === 0) sub = 'Today';
    else if (diffDays === 1) sub = 'Tomorrow';
    else if (diffDays === -1) sub = 'Yesterday';
    else if (diffDays > 1) sub = `In ${diffDays} days`;
    else sub = `${Math.abs(diffDays)} days ago`;
    return { title: title.charAt(0).toUpperCase() + title.slice(1), sub, isPast: diffDays < 0 };
  }

  function renderMainPane() {
    const contentRoot = getAppContentRoot();
    if (!contentRoot) return;

    let shell = document.getElementById('cl-listview-shell');
    const isActive = isListViewActive();

    for (const child of Array.from(contentRoot.children)) {
      if (child.id === 'cl-listview-shell') continue;
      child.classList.toggle('cl-native-hidden', isActive);
    }

    if (!isActive) {
      if (shell) shell.remove();
      return;
    }

    if (!shell) {
      shell = document.createElement('div');
      shell.id = 'cl-listview-shell';
      shell.className = 'cl-listview-shell';
      contentRoot.appendChild(shell);
    }

    const baseFiltered = filterEvents(state.items, state.selected, state.settings.filterMode, state.recurrenceFilter);
    const now = new Date();
    const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const upcomingEnd = new Date(now.getFullYear() + 1, now.getMonth(), now.getDate());
    const pastStart = new Date(now.getFullYear(), now.getMonth() - 6, now.getDate());
    const q = state.listSearchQuery.trim().toLowerCase();

    let decorated = [];
    for (const item of baseFiltered) {
      if (IS_TASKS) {
        if (state.listTab === 'open' && item.completed) continue;
        if (state.listTab === 'completed' && !item.completed) continue;
      }
      if (q) {
        const hay = `${item.summary} ${item.description} ${item.calendarName} ${item.rruleLabel}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }

      const isPastList = state.listTab === 'past';
      if (!IS_TASKS && item.isRecurring && item.primaryDate) {
        const wStart = state.listTab === 'upcoming' ? startOfToday : pastStart;
        const wEnd = isPastList ? new Date(startOfToday.getTime() - 1) : upcomingEnd;
        const occs = expandOccurrences(item, wStart, wEnd);
        for (const occ of occs) {
          decorated.push({ item, effDate: occ, effIso: toIsoDate(occ) });
        }
      } else {
        const effDate = item.primaryDate;
        const effIso = item.isoDate;
        if (!IS_TASKS) {
          if (effDate) {
            const ts = effDate.getTime();
            if (state.listTab === 'upcoming' && ts < startOfToday.getTime()) continue;
            if (isPastList && ts >= startOfToday.getTime()) continue;
          } else if (state.listTab !== 'all') {
            continue;
          }
        }
        decorated.push({ item, effDate, effIso });
      }
    }

    decorated = sortEntries(decorated, !IS_TASKS && state.listTab === 'past' ? 'desc' : 'asc');

    shell.innerHTML = '';

    const mainCol = document.createElement('div');
    mainCol.className = 'cl-listview-main';

    const toolbar = document.createElement('div');
    toolbar.className = 'cl-listview-toolbar';

    const left = document.createElement('div');
    left.className = 'cl-toolbar-left';

    const h = document.createElement('span');
    h.className = 'cl-toolbar-title';
    h.textContent = IS_TASKS ? 'Tasks' : 'Agenda';
    left.appendChild(h);

    for (const key of state.selected) {
      const chip = document.createElement('span');
      chip.className = 'cl-filter-chip';
      const display = key === '@untagged' ? 'Untagged' : key.replace(/^@tag:/, '').split('/').join(' ▸ ');
      const txt = document.createElement('span');
      txt.textContent = display;
      const rm = document.createElement('button');
      rm.type = 'button';
      rm.textContent = '×';
      rm.addEventListener('click', () => toggleLabelSelection(key, true));
      chip.append(txt, rm);
      left.appendChild(chip);
    }

    const badgeCount = document.createElement('span');
    badgeCount.className = 'cl-badge';
    badgeCount.textContent = `${decorated.length} ${IS_TASKS ? 'task' : 'event'}${decorated.length === 1 ? '' : 's'}`;
    left.appendChild(badgeCount);

    const right = document.createElement('div');
    right.className = 'cl-toolbar-right';

    // Recurrence filter tabs inside toolbar too
    const recTabs = document.createElement('div');
    recTabs.className = 'cl-tabs-group';
    for (const [val, lbl] of [['all', 'All'], ['oneoff', 'One-off'], ['recurring', '↻ Recurring']]) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'cl-tab-btn' + (state.recurrenceFilter === val ? ' cl-active' : '');
      b.textContent = lbl;
      b.addEventListener('click', () => setRecurrenceFilter(val));
      recTabs.appendChild(b);
    }

    // Time/status tabs
    const tabs = document.createElement('div');
    tabs.className = 'cl-tabs-group';
    const tabDefs = IS_TASKS
      ? [['open', 'Open'], ['all', 'All'], ['completed', 'Done']]
      : [['upcoming', 'Upcoming'], ['past', 'Past'], ['all', 'All']];
    for (const [id, lbl] of tabDefs) {
      const tb = document.createElement('button');
      tb.type = 'button';
      tb.className = 'cl-tab-btn' + (state.listTab === id ? ' cl-active' : '');
      tb.textContent = lbl;
      tb.addEventListener('click', () => {
        state.listTab = id;
        renderMainPane();
      });
      tabs.appendChild(tb);
    }

    const search = document.createElement('input');
    search.type = 'text';
    search.className = 'cl-inline-search';
    search.placeholder = 'Search in view...';
    search.value = state.listSearchQuery;
    search.addEventListener('input', (e) => {
      state.listSearchQuery = e.target.value;
      renderMainPane();
    });

    const btnNew = document.createElement('button');
    btnNew.type = 'button';
    btnNew.className = 'cl-btn cl-btn-primary';
    btnNew.textContent = `+ New ${IS_TASKS ? 'Task' : 'Event'}`;
    btnNew.addEventListener('click', () => {
      const firstPath = state.selected.find((k) => !k.startsWith('@'));
      const isDl = state.selected.includes('@tag:deadline');
      openCreateModal({
        labels: firstPath ? firstPath.split('/').map((s) => s.charAt(0).toUpperCase() + s.slice(1)) : [],
        isDeadline: isDl,
        recurring: state.recurrenceFilter === 'recurring',
      });
    });

    const btnBack = document.createElement('button');
    btnBack.type = 'button';
    btnBack.className = 'cl-btn';
    btnBack.textContent = `✕ Back`;
    btnBack.title = `Back to native ${IS_TASKS ? 'Tasks' : 'Calendar'}`;
    btnBack.addEventListener('click', () => closeListView());

    right.append(recTabs, tabs, search, btnNew, btnBack);
    toolbar.append(left, right);
    mainCol.appendChild(toolbar);

    const scroll = document.createElement('div');
    scroll.className = 'cl-listview-scroll';

    if (decorated.length === 0) {
      const empty = document.createElement('div');
      empty.className = 'cl-empty-state';
      empty.innerHTML = `<h4>No matching ${IS_TASKS ? 'tasks' : 'events'}</h4><p>Try switching tabs or adjusting the recurrence/label filter.</p>`;
      scroll.appendChild(empty);
    } else {
      const byDate = new Map();
      for (const entry of decorated) {
        const key = entry.effIso || '';
        if (!byDate.has(key)) byDate.set(key, []);
        byDate.get(key).push(entry);
      }

      for (const [isoDate, groupEntries] of byDate.entries()) {
        const sec = document.createElement('div');
        sec.className = 'cl-date-section';

        const fmt = formatDateHeader(isoDate);
        const hdr = document.createElement('div');
        hdr.className = 'cl-date-header' + (IS_TASKS && fmt.isPast && groupEntries.some((e) => !e.item.completed) ? ' cl-overdue' : '');
        hdr.innerHTML = `<span>${fmt.title}</span><span class="cl-date-header-sub">${fmt.sub}</span>`;
        sec.appendChild(hdr);

        for (const { item, effIso } of groupEntries) {
          const row = document.createElement('div');
          row.className =
            'cl-list-row' +
            (state.activeItemUid === item.uid && (!state.activeOccIso || state.activeOccIso === effIso) ? ' cl-row-active' : '') +
            (item.completed ? ' cl-completed' : '');

          if (IS_TASKS) {
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.className = 'cl-row-check';
            cb.checked = item.completed;
            cb.addEventListener('click', (e) => {
              e.stopPropagation();
              toggleTaskCompleted(item).catch((err) => showToast(err.message));
            });
            row.appendChild(cb);
          } else {
            const timeEl = document.createElement('div');
            timeEl.className = 'cl-row-time';
            if (item.allDay) timeEl.textContent = 'All day';
            else if (item.startTimeStr && item.endTimeStr) timeEl.textContent = `${item.startTimeStr} – ${item.endTimeStr}`;
            else timeEl.textContent = item.startTimeStr || '—';
            row.appendChild(timeEl);
          }

          const dot = document.createElement('span');
          dot.className = 'cl-row-dot';
          dot.style.backgroundColor = item.calendarColor;
          row.appendChild(dot);

          const body = document.createElement('div');
          body.className = 'cl-row-content';
          const titleEl = document.createElement('div');
          titleEl.className = 'cl-row-title';
          titleEl.textContent = item._labels ? item._labels.cleanTitle : item.summary;
          body.appendChild(titleEl);
          if (item.description) {
            const descEl = document.createElement('div');
            descEl.className = 'cl-row-desc';
            descEl.textContent = item.description.replace(/\s+/g, ' ').slice(0, 140);
            body.appendChild(descEl);
          }
          row.appendChild(body);

          const meta = document.createElement('div');
          meta.className = 'cl-row-meta';
          if (item.isRecurring) {
            const rb = document.createElement('span');
            rb.className = 'cl-badge cl-badge-recurring';
            rb.textContent = `↻ ${item.rruleLabel}`;
            meta.appendChild(rb);
          }
          if (item._labels) {
            for (const ct of item._labels.crossTags) {
              const b = document.createElement('span');
              b.className = 'cl-badge' + (ct.toLowerCase() === 'deadline' ? ' cl-badge-deadline' : '');
              b.textContent = ct;
              meta.appendChild(b);
            }
            for (const p of item._labels.paths) {
              const b = document.createElement('span');
              b.className = 'cl-badge';
              b.textContent = p.join(' ▸ ');
              meta.appendChild(b);
            }
          }
          const calPill = document.createElement('span');
          calPill.className = 'cl-badge-cal';
          calPill.textContent = item.calendarName;
          meta.appendChild(calPill);

          row.appendChild(meta);
          row.addEventListener('click', () => {
            state.activeItemUid = item.uid;
            state.activeOccIso = effIso || item.isoDate;
            state.editMode = false;
            renderMainPane();
          });

          sec.appendChild(row);
        }
        scroll.appendChild(sec);
      }
    }

    mainCol.appendChild(scroll);
    shell.appendChild(mainCol);

    const activeItem = state.activeItemUid ? state.items.find((i) => i.uid === state.activeItemUid) : null;
    if (activeItem) shell.appendChild(buildDetailPanel(activeItem));
  }

  /* =========================================================================
   * 6. Recurrence Form Widget (shared by Create Modal & Inline Edit Panel)
   * ========================================================================= */

  function mountRecurrenceWidget(container, initialRrule, remindersInput, defaultRemindersList) {
    const parsed = parseRrule(initialRrule);
    let freq = parsed ? (['DAILY', 'WEEKLY', 'MONTHLY', 'YEARLY'].includes(parsed.freq) && parsed.interval === 1 ? parsed.freq : 'CUSTOM') : 'NONE';
    let selectedDays = new Set(parsed && parsed.byday.length > 0 ? parsed.byday : ['SU']);
    let customVal = parsed ? parsed.raw : '';
    const defaultEndDate = toIsoDate(new Date(Date.now() + 365 * 86400000));
    let endMode = parsed && parsed.count ? 'COUNT' : (parsed && parsed.until ? 'UNTIL' : 'NONE');
    let endDateVal = parsed && parsed.until && parsed.until.isoDate ? parsed.until.isoDate : defaultEndDate;
    let endCountVal = parsed && parsed.count ? String(parsed.count) : '10';

    container.innerHTML = `
      <label>Recurrence</label>
      <select class="cl-select cl-rec-select">
        <option value="NONE">One-off (no recurrence)</option>
        <option value="DAILY">Daily</option>
        <option value="WEEKLY">Weekly</option>
        <option value="MONTHLY">Monthly</option>
        <option value="YEARLY">Yearly</option>
        <option value="CUSTOM">Custom RRULE</option>
      </select>
      <div class="cl-weekdays-bar" style="display:none;"></div>
      <input type="text" class="cl-input cl-rec-custom" style="display:none;margin-top:6px;" placeholder="e.g. FREQ=WEEKLY;INTERVAL=2;BYDAY=SU" />
      <div class="cl-rec-end-row" style="display:none;margin-top:6px;">
        <label style="display:block;margin-bottom:4px;">Recurrence End</label>
        <select class="cl-select cl-rec-end-mode">
          <option value="NONE">Never</option>
          <option value="UNTIL">On date</option>
          <option value="COUNT">After N times</option>
        </select>
        <input type="date" class="cl-input cl-rec-end-date" style="display:none;margin-top:6px;" />
        <input type="number" class="cl-input cl-rec-end-count" min="1" step="1" placeholder="Number of occurrences" style="display:none;margin-top:6px;" />
      </div>
    `;

    const sel = container.querySelector('.cl-rec-select');
    const daysBar = container.querySelector('.cl-weekdays-bar');
    const customInp = container.querySelector('.cl-rec-custom');
    const endRow = container.querySelector('.cl-rec-end-row');
    const endModeSel = container.querySelector('.cl-rec-end-mode');
    const endDateInp = container.querySelector('.cl-rec-end-date');
    const endCountInp = container.querySelector('.cl-rec-end-count');
    sel.value = freq;
    customInp.value = customVal;
    endModeSel.value = endMode;
    endDateInp.value = endDateVal;
    endCountInp.value = endCountVal;

    function syncEndVisibility() {
      endMode = endModeSel.value;
      endDateInp.style.display = endMode === 'UNTIL' ? 'block' : 'none';
      endCountInp.style.display = endMode === 'COUNT' ? 'block' : 'none';
    }

    function renderDays() {
      daysBar.innerHTML = '';
      for (const code of ['MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU']) {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'cl-weekday-btn' + (selectedDays.has(code) ? ' cl-active' : '');
        b.textContent = WEEKDAY_LABELS[code];
        b.onclick = () => {
          if (selectedDays.has(code)) {
            if (selectedDays.size > 1) selectedDays.delete(code);
          } else {
            selectedDays.add(code);
          }
          renderDays();
        };
        daysBar.appendChild(b);
      }
    }

    function syncVisibility(applyReminderRule) {
      freq = sel.value;
      daysBar.style.display = freq === 'WEEKLY' ? 'flex' : 'none';
      customInp.style.display = freq === 'CUSTOM' ? 'block' : 'none';
      endRow.style.display = (freq !== 'NONE' && freq !== 'CUSTOM') ? 'block' : 'none';
      syncEndVisibility();
      if (freq === 'WEEKLY') renderDays();
      if (applyReminderRule && remindersInput) {
        if (freq !== 'NONE') {
          remindersInput.value = '';
        } else if (!remindersInput.value.trim()) {
          remindersInput.value = defaultRemindersList.join(', ');
        }
      }
    }

    sel.addEventListener('change', () => syncVisibility(true));
    endModeSel.addEventListener('change', () => {
      if (endModeSel.value === 'UNTIL' && !endDateInp.value) endDateInp.value = defaultEndDate;
      if (endModeSel.value === 'COUNT' && !endCountInp.value) endCountInp.value = '10';
      syncEndVisibility();
    });
    syncVisibility(false);

    return {
      getRrule() {
        if (sel.value === 'NONE') return '';
        if (sel.value === 'CUSTOM') return customInp.value.trim().replace(/^RRULE:/i, '');
        let base;
        if (sel.value === 'WEEKLY') {
          const days = Array.from(selectedDays).join(',');
          base = days ? `FREQ=WEEKLY;BYDAY=${days}` : 'FREQ=WEEKLY';
        } else {
          base = `FREQ=${sel.value}`;
        }
        return applyRruleEnd(base, endModeSel.value, endDateInp.value, endCountInp.value);
      },
    };
  }

  function buildDetailPanel(item) {
    const panel = document.createElement('aside');
    panel.className = 'cl-detail-panel';

    const head = document.createElement('div');
    head.className = 'cl-detail-head';
    const h = document.createElement('h3');
    h.textContent = state.editMode ? `Edit ${IS_TASKS ? 'Task' : 'Event'}` : (item._labels ? item._labels.cleanTitle : item.summary);
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'cl-icon-btn';
    closeBtn.textContent = '×';
    closeBtn.style.fontSize = '18px';
    closeBtn.addEventListener('click', () => {
      state.activeItemUid = null;
      state.editMode = false;
      renderMainPane();
    });
    head.append(h, closeBtn);
    panel.appendChild(head);

    const body = document.createElement('div');
    body.className = 'cl-detail-body';

    if (state.editMode) {
      renderInlineEditForm(item, body, panel);
      return panel;
    }

    const occIso = state.activeOccIso || item.isoDate;
    const fmtDate = formatDateHeader(occIso);
    const isMultiDay = !IS_TASKS && !item.isRecurring && item.endIsoDate && item.endIsoDate > item.isoDate;
    const fmtEnd = isMultiDay ? formatDateHeader(item.endIsoDate) : null;
    const timeStr = IS_TASKS
      ? (occIso ? `${fmtDate.title}${item.dueTimeStr ? ' at ' + item.dueTimeStr : ''}` : 'No due date')
      : isMultiDay
        ? `${fmtDate.title} → ${fmtEnd.title}${item.allDay ? ' (All day)' : ` · ${item.startTimeStr || ''} – ${item.endTimeStr || ''}`}`
        : (item.allDay ? `${fmtDate.title} (All day)` : `${fmtDate.title} · ${item.startTimeStr || ''} – ${item.endTimeStr || ''}`);

    const fields = [
      ['Full Title', item.summary],
      [IS_TASKS ? 'Due Date' : 'Next Date & Time', timeStr],
      ['Recurrence', item.isRecurring ? `${item.rruleLabel} (${item.rrule})` : 'One-off'],
      [IS_TASKS ? 'Task List' : 'Calendar', item.calendarName],
      ['Reminders', item.reminders && item.reminders.length > 0 ? item.reminders.join(', ') : 'None'],
    ];
    if (IS_TASKS) fields.push(['Status', item.completed ? 'Completed' : item.status]);
    if (item.description) fields.push(['Description', item.description]);

    const lblField = document.createElement('div');
    lblField.className = 'cl-detail-field';
    lblField.innerHTML = `<div class="cl-detail-label">Labels</div>`;
    const badgesWrap = document.createElement('div');
    badgesWrap.style.display = 'flex';
    badgesWrap.style.flexWrap = 'wrap';
    badgesWrap.style.gap = '6px';
    if (item.isRecurring) {
      const rb = document.createElement('span');
      rb.className = 'cl-badge cl-badge-recurring';
      rb.textContent = `↻ ${item.rruleLabel}`;
      badgesWrap.appendChild(rb);
    }
    if (item._labels) {
      for (const ct of item._labels.crossTags) {
        const b = document.createElement('span');
        b.className = 'cl-badge' + (ct.toLowerCase() === 'deadline' ? ' cl-badge-deadline' : '');
        b.textContent = ct;
        badgesWrap.appendChild(b);
      }
      for (const p of item._labels.paths) {
        const b = document.createElement('span');
        b.className = 'cl-badge';
        b.textContent = p.join(' ▸ ');
        badgesWrap.appendChild(b);
      }
      if (item._labels.untagged) {
        const b = document.createElement('span');
        b.className = 'cl-badge';
        b.textContent = 'Untagged';
        badgesWrap.appendChild(b);
      }
    }
    lblField.appendChild(badgesWrap);
    body.appendChild(lblField);

    for (const [k, v] of fields) {
      const f = document.createElement('div');
      f.className = 'cl-detail-field';
      f.innerHTML = `<div class="cl-detail-label">${k}</div>`;
      const val = document.createElement('div');
      val.className = 'cl-detail-value';
      val.textContent = v;
      f.appendChild(val);
      body.appendChild(f);
    }

    panel.appendChild(body);

    const actions = document.createElement('div');
    actions.className = 'cl-detail-actions';

    const btnEdit = document.createElement('button');
    btnEdit.type = 'button';
    btnEdit.className = 'cl-btn cl-btn-primary';
    btnEdit.textContent = 'Edit';
    btnEdit.addEventListener('click', () => {
      state.editMode = true;
      renderMainPane();
    });
    actions.appendChild(btnEdit);

    if (IS_TASKS) {
      const btnDone = document.createElement('button');
      btnDone.type = 'button';
      btnDone.className = 'cl-btn';
      btnDone.textContent = item.completed ? 'Reopen' : 'Mark Done';
      btnDone.addEventListener('click', () => toggleTaskCompleted(item).catch((e) => showToast(e.message)));
      actions.appendChild(btnDone);
    } else if (occIso) {
      const btnJump = document.createElement('button');
      btnJump.type = 'button';
      btnJump.className = 'cl-btn';
      btnJump.textContent = 'Open in Grid';
      btnJump.addEventListener('click', () => jumpToCalendarDate(occIso));
      actions.appendChild(btnJump);
    }

    if (item.href) {
      const btnDel = document.createElement('button');
      btnDel.type = 'button';
      btnDel.className = 'cl-btn cl-btn-danger';
      btnDel.textContent = 'Delete';
      btnDel.addEventListener('click', async () => {
        if (item.isRecurring) {
          openRecurringDeleteModal(item, occIso);
          return;
        }
        if (!window.confirm(`Delete "${item.summary}"?`)) return;
        try {
          await deleteItemCalDav(item.href);
          state.activeItemUid = null;
          state.activeOccIso = null;
          showToast('Deleted.');
          await syncAllItems();
        } catch (err) {
          showToast(`Delete failed: ${err.message}`);
        }
      });
      actions.appendChild(btnDel);
    }

    panel.appendChild(actions);
    return panel;
  }

  function openRecurringDeleteModal(item, occIso) {
    const existing = document.getElementById('cl-modal-backdrop');
    if (existing) existing.remove();

    const backdrop = document.createElement('div');
    backdrop.id = 'cl-modal-backdrop';
    backdrop.className = 'cl-modal-backdrop';
    backdrop.onclick = (e) => { if (e.target === backdrop) backdrop.remove(); };

    const modal = document.createElement('div');
    modal.className = 'cl-modal';
    const fmt = formatDateHeader(occIso);
    modal.innerHTML = `
      <div class="cl-modal-head">
        <h3>Delete Recurring ${IS_TASKS ? 'Task' : 'Event'}</h3>
        <button type="button" class="cl-icon-btn" id="cl-d-close" style="font-size:18px;">×</button>
      </div>
      <p style="margin:0 0 14px;font-size:13px;color:var(--color-text-maxcontrast,#aaa);">
        <strong>${item.summary}</strong><br/>Selected occurrence: <strong>${fmt.title}</strong>
      </p>
      <div style="display:flex;flex-direction:column;gap:8px;">
        <button type="button" class="cl-btn" id="cl-d-one" style="text-align:left;padding:10px 14px;">
          <strong>1. Only this occurrence</strong> (${fmt.title})
        </button>
        <button type="button" class="cl-btn" id="cl-d-future" style="text-align:left;padding:10px 14px;">
          <strong>2. This and all future occurrences</strong> (from ${fmt.title} onward)
        </button>
        <button type="button" class="cl-btn cl-btn-danger" id="cl-d-all" style="text-align:left;padding:10px 14px;">
          <strong>3. Entire series</strong> (all past and future occurrences)
        </button>
      </div>
      <div class="cl-modal-footer">
        <button type="button" class="cl-btn" id="cl-d-cancel">Cancel</button>
      </div>
    `;
    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);

    modal.querySelector('#cl-d-close').onclick = () => backdrop.remove();
    modal.querySelector('#cl-d-cancel').onclick = () => backdrop.remove();

    modal.querySelector('#cl-d-one').onclick = async () => {
      try {
        const updatedIcs = addExdateToIcs(item.rawIcs, occIso, item);
        await putItemCalDav(item.href, updatedIcs);
        backdrop.remove();
        state.activeItemUid = null;
        state.activeOccIso = null;
        showToast(`Deleted occurrence ${occIso}.`);
        await syncAllItems();
      } catch (err) {
        showToast(`Failed: ${err.message}`);
      }
    };

    modal.querySelector('#cl-d-future').onclick = async () => {
      try {
        if (occIso <= item.isoDate) {
          await deleteItemCalDav(item.href);
        } else {
          const updatedIcs = truncateRruleUntil(item.rawIcs, occIso);
          await putItemCalDav(item.href, updatedIcs);
        }
        backdrop.remove();
        state.activeItemUid = null;
        state.activeOccIso = null;
        showToast(`Deleted from ${occIso} onward.`);
        await syncAllItems();
      } catch (err) {
        showToast(`Failed: ${err.message}`);
      }
    };

    modal.querySelector('#cl-d-all').onclick = async () => {
      try {
        await deleteItemCalDav(item.href);
        backdrop.remove();
        state.activeItemUid = null;
        state.activeOccIso = null;
        showToast('Deleted entire series.');
        await syncAllItems();
      } catch (err) {
        showToast(`Failed: ${err.message}`);
      }
    };
  }

  function renderInlineEditForm(item, body, panel) {
    const selectedLabels = item._labels && item._labels.paths[0] ? [...item._labels.paths[0]] : [];
    let isDeadline = item._labels ? item._labels.crossTags.some((t) => t.toLowerCase() === 'deadline') : false;
    const occIso = state.activeOccIso || item.isoDate || '';

    body.innerHTML = `
      <div class="cl-form-group">
        <label>Labels (Enter to add level)</label>
        <div class="cl-label-builder" id="cl-e-builder"></div>
      </div>
      <div class="cl-form-group" style="display:flex;gap:14px;flex-wrap:wrap;">
        <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;">
          <input type="checkbox" id="cl-e-deadline" ${isDeadline ? 'checked' : ''} />
          Prefix with [Deadline]
        </label>
        ${!IS_TASKS ? `<label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;"><input type="checkbox" id="cl-e-allday" ${item.allDay ? 'checked' : ''} /> All day</label>` : ''}
      </div>
      <div class="cl-form-group">
        <label>Title</label>
        <input type="text" id="cl-e-title" class="cl-input" value="" />
      </div>
      ${
        IS_TASKS
          ? `<div class="cl-form-group"><div class="cl-row-2"><div><label>Due Date</label><input type="date" id="cl-e-date" class="cl-input" value="${item.isoDate || ''}" /></div><div><label>Due Time</label><input type="time" id="cl-e-start" class="cl-input" value="${item.dueTimeStr || state.settings.defaultStartTime}" /></div></div></div>`
          : `<div class="cl-form-group"><div class="cl-row-2"><div><label>Start Date</label><input type="date" id="cl-e-date" class="cl-input" value="${item.isoDate || ''}" /></div><div><label>End Date</label><input type="date" id="cl-e-enddate" class="cl-input" value="${item.endIsoDate || item.isoDate || ''}" /></div></div></div>
             <div class="cl-form-group" id="cl-e-times-wrap" style="${item.allDay ? 'display:none;' : ''}"><div class="cl-row-2"><div><label>Start Time</label><input type="time" id="cl-e-start" class="cl-input" value="${item.startTimeStr || state.settings.defaultStartTime}" /></div><div><label>End Time</label><input type="time" id="cl-e-end" class="cl-input" value="${item.endTimeStr || state.settings.defaultEndTime}" /></div></div></div>`
      }
      <div class="cl-form-group" id="cl-e-rec-wrap"></div>
      ${
        item.isRecurring && !IS_TASKS
          ? `<div class="cl-form-group"><label>Edit Scope</label><select id="cl-e-scope" class="cl-select"><option value="series">Entire series (preserves existing EXDATEs)</option><option value="single">Only this occurrence (${occIso})</option></select></div>`
          : ''
      }
      <div class="cl-form-group">
        <label>Reminders (empty for recurring by default)</label>
        <input type="text" id="cl-e-rem" class="cl-input" value="${(item.reminders || []).join(', ')}" />
      </div>
      <div class="cl-form-group">
        <label>Description</label>
        <textarea id="cl-e-desc" class="cl-textarea" rows="3"></textarea>
      </div>
    `;

    body.querySelector('#cl-e-title').value = item._labels ? item._labels.cleanTitle : item.summary;
    body.querySelector('#cl-e-desc').value = item.description || '';

    const alldayCb = body.querySelector('#cl-e-allday');
    const timesWrap = body.querySelector('#cl-e-times-wrap');
    if (alldayCb && timesWrap) {
      alldayCb.addEventListener('change', () => {
        timesWrap.style.display = alldayCb.checked ? 'none' : '';
      });
    }

    const remInput = body.querySelector('#cl-e-rem');
    const recWidget = mountRecurrenceWidget(
      body.querySelector('#cl-e-rec-wrap'),
      item.rrule,
      remInput,
      state.settings.defaultReminders
    );

    const builderEl = body.querySelector('#cl-e-builder');
    const dlCb = body.querySelector('#cl-e-deadline');

    function drawBuilder() {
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
        rm.onclick = () => {
          selectedLabels.splice(idx, 1);
          drawBuilder();
        };
        chip.appendChild(rm);
        builderEl.appendChild(chip);
      });
      const inp = document.createElement('input');
      inp.type = 'text';
      inp.className = 'cl-builder-input';
      inp.placeholder = 'Add segment...';
      inp.onkeydown = (e) => {
        if (e.key === 'Enter' || e.key === ',') {
          e.preventDefault();
          const v = inp.value.trim().replace(/^\[|\]$/g, '');
          if (v) {
            selectedLabels.push(v);
            drawBuilder();
          }
        }
      };
      builderEl.appendChild(inp);
    }

    dlCb.onchange = () => { isDeadline = dlCb.checked; drawBuilder(); };
    drawBuilder();
    panel.appendChild(body);

    const actions = document.createElement('div');
    actions.className = 'cl-detail-actions';

    const btnSave = document.createElement('button');
    btnSave.type = 'button';
    btnSave.className = 'cl-btn cl-btn-primary';
    btnSave.textContent = 'Save Changes';
    btnSave.onclick = async () => {
      const title = body.querySelector('#cl-e-title').value.trim();
      const date = body.querySelector('#cl-e-date').value;
      const endDateEl = body.querySelector('#cl-e-enddate');
      const endDate = endDateEl ? endDateEl.value : date;
      const allDay = alldayCb ? alldayCb.checked : false;
      const startTime = body.querySelector('#cl-e-start').value;
      const endEl = body.querySelector('#cl-e-end');
      const endTime = endEl ? endEl.value : state.settings.defaultEndTime;
      const desc = body.querySelector('#cl-e-desc').value;
      const rrule = recWidget.getRrule();
      const scopeEl = body.querySelector('#cl-e-scope');
      const editScope = scopeEl ? scopeEl.value : 'series';
      const reminders = remInput.value.split(',').map((s) => s.trim()).filter(Boolean);
      if (!title) { showToast('Title is required.'); return; }
      btnSave.disabled = true;
      try {
        if (!IS_TASKS && item.isRecurring && editScope === 'single' && occIso) {
          // 1) Exclude this occurrence from parent series via EXDATE
          const updatedParent = addExdateToIcs(item.rawIcs, occIso, item);
          await putItemCalDav(item.href, updatedParent);
          // 2) Create standalone single-occurrence event on occIso
          const singleBuilt = buildIcsEvent({
            labels: selectedLabels,
            isDeadline,
            title,
            date: occIso,
            endDate: occIso,
            allDay,
            startTime,
            endTime,
            timezone: state.settings.timezone,
            rrule: '',
            description: desc,
            reminders,
            syncCategories: state.settings.syncCategoriesFromBrackets,
            uidDomain: window.location.hostname || 'calendar.local',
          });
          const base = item.calendarHref.endsWith('/') ? item.calendarHref : `${item.calendarHref}/`;
          await putItemCalDav(`${base}${singleBuilt.filename}`, singleBuilt.ics);
          state.activeItemUid = singleBuilt.uid;
          state.editMode = false;
          showToast(`Updated single occurrence (${occIso}).`);
          await syncAllItems();
          return;
        }

        const built = IS_TASKS
          ? buildIcsTodo({
              uid: item.uid,
              labels: selectedLabels,
              isDeadline,
              title,
              date,
              dueTime: startTime,
              timezone: state.settings.timezone,
              rrule,
              completed: item.completed,
              priority: item.priority,
              description: desc,
              reminders,
              syncCategories: state.settings.syncCategoriesFromBrackets,
            })
          : buildIcsEvent({
              uid: item.uid,
              labels: selectedLabels,
              isDeadline,
              title,
              date,
              endDate,
              allDay,
              startTime,
              endTime,
              timezone: state.settings.timezone,
              rrule,
              exdates: item.exdates || [],
              description: desc,
              reminders,
              syncCategories: state.settings.syncCategoriesFromBrackets,
            });
        await putItemCalDav(item.href, built.ics);
        state.editMode = false;
        showToast('Saved.');
        await syncAllItems();
      } catch (err) {
        showToast(`Save failed: ${err.message}`);
        btnSave.disabled = false;
      }
    };

    const btnCancel = document.createElement('button');
    btnCancel.type = 'button';
    btnCancel.className = 'cl-btn';
    btnCancel.textContent = 'Cancel';
    btnCancel.onclick = () => { state.editMode = false; renderMainPane(); };

    actions.append(btnSave, btnCancel);
    panel.appendChild(actions);
  }

  /* =========================================================================
   * 7. Smart Creator Modal (with Recurrence + Auto-Reminder Rule) & Settings
   * ========================================================================= */

  function openCreateModal(prefill) {
    const existing = document.getElementById('cl-modal-backdrop');
    if (existing) existing.remove();

    const backdrop = document.createElement('div');
    backdrop.id = 'cl-modal-backdrop';
    backdrop.className = 'cl-modal-backdrop';
    backdrop.onclick = (e) => { if (e.target === backdrop) backdrop.remove(); };

    const modal = document.createElement('div');
    modal.className = 'cl-modal';

    const selectedLabels = Array.isArray(prefill.labels) ? [...prefill.labels] : [];
    let isDeadline = Boolean(prefill.isDeadline);
    const startRecurring = Boolean(prefill.recurring);
    const allExistingPaths = collectAllPaths(state.tree.nodes, []);

    const today = new Date();
    const defaultDate = toIsoDate(today);
    const initialReminders = startRecurring ? '' : state.settings.defaultReminders.join(', ');

    modal.innerHTML = `
      <div class="cl-modal-head">
        <h3>New Labeled ${IS_TASKS ? 'Task' : 'Event'}</h3>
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
        ${
          IS_TASKS
            ? `<div class="cl-row-2"><div><label for="cl-m-date">Due Date (optional)</label><input type="date" id="cl-m-date" class="cl-input" value="${defaultDate}" /></div><div><label for="cl-m-start">Due Time</label><input type="time" id="cl-m-start" class="cl-input" value="${state.settings.defaultStartTime}" /></div></div>`
            : `<div class="cl-row-3"><div><label for="cl-m-date">Date</label><input type="date" id="cl-m-date" class="cl-input" value="${defaultDate}" /></div><div><label for="cl-m-start">Start</label><input type="time" id="cl-m-start" class="cl-input" value="${state.settings.defaultStartTime}" /></div><div><label for="cl-m-end">End</label><input type="time" id="cl-m-end" class="cl-input" value="${state.settings.defaultEndTime}" /></div></div>`
        }
      </div>
      <div class="cl-form-group" id="cl-m-rec-wrap"></div>
      <div class="cl-form-group">
        <div class="cl-row-2">
          <div>
            <label for="cl-m-cal">${IS_TASKS ? 'Task List' : 'Calendar'}</label>
            <select id="cl-m-cal" class="cl-select"></select>
          </div>
          <div>
            <label for="cl-m-rem">Reminders (auto-cleared if recurring)</label>
            <input type="text" id="cl-m-rem" class="cl-input" value="${initialReminders}" />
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
        <button type="button" class="cl-btn cl-btn-primary" id="cl-m-save">Create ${IS_TASKS ? 'Task' : 'Event'}</button>
      </div>
    `;

    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);

    const calSelect = modal.querySelector('#cl-m-cal');
    for (const c of state.calendars) {
      const opt = document.createElement('option');
      opt.value = c.href;
      opt.textContent = c.name;
      if (c.id === 'personal' || c.id === 'tasks') opt.selected = true;
      calSelect.appendChild(opt);
    }

    const remInput = modal.querySelector('#cl-m-rem');
    const recWidget = mountRecurrenceWidget(
      modal.querySelector('#cl-m-rec-wrap'),
      startRecurring ? 'FREQ=WEEKLY;BYDAY=SU' : '',
      remInput,
      state.settings.defaultReminders
    );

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
      const r = recWidget.getRrule();
      previewEl.textContent = `SUMMARY: ${summary}\nCATEGORIES: ${allTokens.join(',') || '(none)'}${r ? `\nRRULE: ${r}` : ''}`;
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
        rm.addEventListener('click', () => { selectedLabels.splice(idx, 1); renderBuilder(); });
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
            if (v.toLowerCase() === 'deadline') { isDeadline = true; deadlineCb.checked = true; }
            else selectedLabels.push(v);
            renderBuilder();
          }
        } else if (e.key === 'Backspace' && !inp.value && selectedLabels.length > 0) {
          selectedLabels.pop();
          renderBuilder();
        }
      });
      builderEl.appendChild(inp);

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

    deadlineCb.addEventListener('change', () => { isDeadline = deadlineCb.checked; renderBuilder(); });
    titleEl.addEventListener('input', updatePreview);
    modal.querySelector('#cl-m-rec-wrap').addEventListener('change', updatePreview);

    modal.querySelector('#cl-m-close').onclick = () => backdrop.remove();
    modal.querySelector('#cl-m-cancel').onclick = () => backdrop.remove();

    const saveBtn = modal.querySelector('#cl-m-save');
    saveBtn.addEventListener('click', async () => {
      const title = titleEl.value.trim();
      const date = modal.querySelector('#cl-m-date').value;
      const startTime = modal.querySelector('#cl-m-start').value;
      const endEl = modal.querySelector('#cl-m-end');
      const endTime = endEl ? endEl.value : state.settings.defaultEndTime;
      const calHref = calSelect.value;
      const desc = modal.querySelector('#cl-m-desc').value;
      const rrule = recWidget.getRrule();
      const reminders = remInput.value.split(',').map((s) => s.trim()).filter(Boolean);

      if (!title || (!IS_TASKS && !date) || !calHref) {
        showToast('Please enter a title, date, and calendar.');
        return;
      }

      saveBtn.disabled = true;
      saveBtn.textContent = 'Creating...';
      try {
        const payload = IS_TASKS
          ? buildIcsTodo({
              labels: selectedLabels,
              isDeadline,
              title,
              date,
              dueTime: startTime,
              timezone: state.settings.timezone,
              rrule,
              reminders,
              description: desc,
              syncCategories: state.settings.syncCategoriesFromBrackets,
              uidDomain: window.location.hostname || 'calendar.local',
            })
          : buildIcsEvent({
              labels: selectedLabels,
              isDeadline,
              title,
              date,
              startTime,
              endTime,
              timezone: state.settings.timezone,
              rrule,
              reminders,
              description: desc,
              syncCategories: state.settings.syncCategoriesFromBrackets,
              uidDomain: window.location.hostname || 'calendar.local',
            });
        const base = calHref.endsWith('/') ? calHref : `${calHref}/`;
        await putItemCalDav(`${base}${payload.filename}`, payload.ics);
        backdrop.remove();
        showToast(`Created: ${payload.summary}`);
        await syncAllItems();
      } catch (err) {
        console.error('[calendar_labels] create failed:', err);
        showToast(`Failed: ${err.message}`);
        saveBtn.disabled = false;
        saveBtn.textContent = `Create ${IS_TASKS ? 'Task' : 'Event'}`;
      }
    });

    renderBuilder();
    titleEl.focus();
  }

  function openSettingsModal() {
    const existing = document.getElementById('cl-modal-backdrop');
    if (existing) existing.remove();

    const backdrop = document.createElement('div');
    backdrop.id = 'cl-modal-backdrop';
    backdrop.className = 'cl-modal-backdrop';
    backdrop.onclick = (e) => { if (e.target === backdrop) backdrop.remove(); };

    const modal = document.createElement('div');
    modal.className = 'cl-modal';
    modal.innerHTML = `
      <div class="cl-modal-head">
        <h3>Calendar Labels — Defaults</h3>
        <button type="button" class="cl-icon-btn" id="cl-s-close" style="font-size:18px;">×</button>
      </div>
      <div class="cl-form-group">
        <div class="cl-row-2">
          <div><label for="cl-s-start">Default start time</label><input type="time" id="cl-s-start" class="cl-input" value="${state.settings.defaultStartTime}" /></div>
          <div><label for="cl-s-end">Default end time</label><input type="time" id="cl-s-end" class="cl-input" value="${state.settings.defaultEndTime}" /></div>
        </div>
      </div>
      <div class="cl-form-group">
        <label for="cl-s-rem">Default reminders for one-off events (recurring events have none by default)</label>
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
      state.settings.defaultReminders = modal.querySelector('#cl-s-rem').value.split(',').map((s) => s.trim()).filter(Boolean);
      state.settings.timezone = modal.querySelector('#cl-s-tz').value.trim() || 'Europe/Paris';
      state.settings.crossCuttingTags = modal.querySelector('#cl-s-cross').value.split(',').map((s) => s.trim()).filter(Boolean);
      persistSettings();
      backdrop.remove();
      showToast('Defaults saved.');
      syncAllItems();
    };
  }

  /* =========================================================================
   * 8. Native Editor Helper & Resilient Observer
   * ========================================================================= */

  /**
   * Locate a live native editor and a full-width, normal-flow container for
   * the Labels picker.
   *
   * NEVER inject inside NcInputField's `.input-field__main-wrapper`: that
   * wrapper is a fixed-height (`--default-clickable-area`, ~44px) relative box
   * whose child input has `height: 100% !important`. A sibling block inserted
   * there overflows the title box and paints directly over the From/To date,
   * time and timezone rows in the popover content below.
   */
  function findNativeEditorTarget() {
    const isUsable = (el) => el && el.getClientRects().length > 0 && !el.closest('.cl-native-hidden');

    // Nextcloud Calendar simple event popover (NC 28–35 / calendar 4–6.x)
    const popoverContent = Array.from(document.querySelectorAll('.event-popover__content')).find(isUsable);
    if (popoverContent) {
      const popover = popoverContent.closest('.event-popover') || popoverContent;
      const titleInput =
        popover.querySelector('.property-title input[type="text"]') ||
        popover.querySelector('input[type="text"]');
      if (titleInput && isUsable(titleInput)) {
        // Sits after the From/To date/time/timezone picker and the
        // All day / Repeat row, in the scrollable flex-column content flow.
        const anchor =
          popoverContent.querySelector('.event-popover__date-options') ||
          popoverContent.querySelector('.property-title-time-picker');
        return {
          container: popoverContent,
          before: anchor ? anchor.nextSibling : null,
          scope: popover,
        };
      }
    }

    // Nextcloud Calendar full-page / full-screen editor
    const fullEditor = Array.from(document.querySelectorAll('.app-full, .calendar-edit-full')).find(isUsable);
    if (fullEditor) {
      const titleInput =
        fullEditor.querySelector('.app-full__header__top__first .property-title input[type="text"]') ||
        fullEditor.querySelector('.property-title input[type="text"]');
      const header = fullEditor.querySelector('.app-full__header') || fullEditor;
      if (titleInput && isUsable(titleInput)) {
        // `.app-full__header` is a flex column; this lands after the date/time
        // pickers, All day / Repeat and calendar row, before Location/Description.
        const anchor = fullEditor.querySelector('.app-full__header__details');
        return {
          container: header,
          before: anchor && anchor.parentElement === header ? anchor.nextSibling : null,
          scope: fullEditor,
        };
      }
    }

    // Tasks quick-add / other native forms
    const taskInput = Array.from(document.querySelectorAll('.add-task input[type="text"]')).find(isUsable);
    if (taskInput) {
      const scope = taskInput.closest('.add-task') || taskInput.parentElement;
      const field = taskInput.closest('.input-field');
      return {
        container: scope,
        before: field && field.parentElement === scope ? field.nextSibling : null,
        scope,
      };
    }

    return null;
  }

  function insertLabelPrefix(titleInput, prefixStr) {
    if (!titleInput) return;
    const cur = titleInput.value || '';
    const stripped = cur.replace(/^(\s*\[[^\]]+\])+\s*/, '');
    const next = `${prefixStr} ${stripped}`.trim();
    const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
    nativeSetter.call(titleInput, next);
    titleInput.dispatchEvent(new Event('input', { bubbles: true }));
    titleInput.focus();
  }

  // Delegated click handler so the picker always targets the live title input
  // even if Vue re-renders it while our flow block stays mounted.
  document.addEventListener('click', (e) => {
    if (!(e.target instanceof Element)) return;
    const pill = e.target.closest('.cl-native-helper .cl-suggestion-pill[data-cl-prefix]');
    if (!pill) return;
    const scope = pill.closest('.event-popover, .app-full, .calendar-edit-full, .add-task');
    const titleInput = scope && (scope.querySelector('.property-title input[type="text"]') || scope.querySelector('input[type="text"]'));
    insertLabelPrefix(titleInput, pill.dataset.clPrefix);
  });

  function enhanceNativeEventEditor() {
    const target = findNativeEditorTarget();
    if (!target) return;
    const { container, before, scope } = target;
    const paths = collectAllPaths(state.tree.nodes, []).slice(0, 8);
    const signature = paths.join('\u0000');

    let bar = scope.querySelector('.cl-native-helper');
    if (bar && bar.parentElement !== container) {
      bar.remove();
      bar = null;
    }
    if (paths.length === 0) {
      if (bar) bar.remove();
      return;
    }
    if (bar && bar.dataset.clPaths === signature) return;

    if (!bar) {
      bar = document.createElement('div');
      bar.className = 'cl-native-helper';
      container.insertBefore(bar, before);
    }
    bar.dataset.clPaths = signature;
    bar.innerHTML = '';

    const lbl = document.createElement('span');
    lbl.className = 'cl-native-helper-label';
    lbl.textContent = 'Labels:';
    bar.appendChild(lbl);

    for (const p of paths) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'cl-suggestion-pill';
      btn.textContent = p.split('/').join('▸');
      btn.title = `Prefix title with [${p.split('/').join('][')}]`;
      btn.dataset.clPrefix = p.split('/').map((s) => `[${s}]`).join('');
      bar.appendChild(btn);
    }
  }

  let obsTimer = null;
  function scheduleEnsureUi() {
    if (obsTimer) clearTimeout(obsTimer);
    obsTimer = setTimeout(() => {
      if (!document.getElementById('cl-sidebar-section')) renderSidebar();
      if (isListViewActive() && !document.getElementById('cl-listview-shell')) renderMainPane();
      enhanceNativeEventEditor();
    }, 150);
  }

  function init() {
    if (!getCurrentUser()) return;
    renderSidebar();
    syncAllItems();

    const observer = new MutationObserver(() => scheduleEnsureUi());
    observer.observe(document.body, { childList: true, subtree: true });
    window.addEventListener('focus', () => syncAllItems());
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})(typeof globalThis !== 'undefined' ? globalThis : this);
