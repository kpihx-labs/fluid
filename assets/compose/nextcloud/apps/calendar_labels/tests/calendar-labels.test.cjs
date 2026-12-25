'use strict';

const assert = require('node:assert/strict');
const {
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
} = require('../js/calendar-labels.js');

// 1. parseEventLabels — hierarchical brackets + cross-cutting [Deadline]
{
  const parsed = parseEventLabels({
    summary: '[Deadline][Academic][School][Y3] Thesis Submission',
    categories: ['Deadline', 'Academic', 'School', 'Y3'],
  });
  assert.deepEqual(parsed.paths, [['Academic', 'School', 'Y3']]);
  assert.deepEqual(parsed.crossTags, ['Deadline']);
  assert.equal(parsed.cleanTitle, 'Thesis Submission');
  assert.equal(parsed.untagged, false);
  assert.ok(parsed.matchKeys.has('academic'));
  assert.ok(parsed.matchKeys.has('academic/school'));
  assert.ok(parsed.matchKeys.has('academic/school/y3'));
  assert.ok(parsed.matchKeys.has('@tag:deadline'));
}

// 2. parseEventLabels — Vaultwarden slash notation in CATEGORIES
{
  const parsed = parseEventLabels({
    summary: 'Dentist Appointment',
    categories: ['Personal/Health'],
  });
  assert.deepEqual(parsed.paths, [['Personal', 'Health']]);
  assert.equal(parsed.cleanTitle, 'Dentist Appointment');
  assert.ok(parsed.matchKeys.has('personal'));
  assert.ok(parsed.matchKeys.has('personal/health'));
}

// 3. buildLabelTree — recursive counts, deduplication, cross-cutting, untagged
{
  const events = [
    { uid: '1', summary: '[Deadline][Academic][School][Y3] Final Exam', categories: ['Deadline', 'Academic', 'School', 'Y3'] },
    { uid: '2', summary: '[Academic][School][Y3] Project Kickoff', categories: ['Academic', 'School', 'Y3'] },
    { uid: '3', summary: '[Academic][School][Y4] Application', categories: ['Academic', 'School', 'Y4'] },
    { uid: '4', summary: '[Personal][Health] Checkup', categories: ['Personal', 'Health'] },
    { uid: '5', summary: 'Untagged Coffee', categories: [] },
  ];
  const tree = buildLabelTree(events);
  assert.equal(tree.totalEvents, 5);
  assert.equal(tree.untaggedCount, 1);
  assert.equal(tree.crossTags.length, 1);
  assert.equal(tree.crossTags[0].name, 'Deadline');
  assert.equal(tree.crossTags[0].count, 1);

  const academic = tree.nodes.find((n) => n.name === 'Academic');
  assert.equal(academic.totalCount, 3);
  assert.equal(academic.children[0].name, 'School');
  assert.equal(academic.children[0].totalCount, 3);
  assert.equal(academic.children[0].children.length, 2);

  // Filter OR vs AND
  assert.equal(filterEvents(events, ['academic/school/y3'], 'OR').length, 2);
  assert.equal(filterEvents(events, ['academic/school/y3', '@tag:deadline'], 'AND').length, 1);
  assert.equal(filterEvents(events, ['academic/school/y3', 'personal/health'], 'OR').length, 3);
  assert.equal(filterEvents(events, ['@untagged'], 'OR').length, 1);
}

// 4. buildIcsEvent & parseIcsEvents round-trip
{
  const built = buildIcsEvent({
    labels: ['Academic', 'School', 'Y3'],
    isDeadline: true,
    title: 'Final Report',
    date: '2027-02-02',
    startTime: '07:00',
    endTime: '10:00',
    timezone: 'Europe/Paris',
    reminders: ['-P7D', '-P1D', '-PT1H'],
    description: 'Submit online',
    uidDomain: 'example.org',
  });
  assert.equal(built.summary, '[Deadline][Academic][School][Y3] Final Report');
  assert.match(built.ics, /CATEGORIES:Deadline,Academic,School,Y3/);
  assert.match(built.ics, /DTSTART;TZID=Europe\/Paris:20270202T070000/);
  assert.match(built.ics, /DTEND;TZID=Europe\/Paris:20270202T100000/);
  assert.equal((built.ics.match(/BEGIN:VALARM/g) || []).length, 3);

  const parsed = parseIcsEvents(built.ics, { id: 'personal', name: 'Personal', color: '#0082c9' });
  assert.equal(parsed.length, 1);
  assert.equal(parsed[0].summary, '[Deadline][Academic][School][Y3] Final Report');
  assert.deepEqual(parsed[0].categories, ['Deadline', 'Academic', 'School', 'Y3']);
  assert.equal(parsed[0].isoDate, '2027-02-02');
  assert.deepEqual(parsed[0].reminders, ['-P7D', '-P1D', '-PT1H']);
}

// 5. buildIcsTodo & parseIcsItems('VTODO') round-trip
{
  const todo = buildIcsTodo({
    labels: ['Projects', 'my-app'],
    isDeadline: true,
    title: 'Ship v2',
    date: '2027-03-10',
    dueTime: '09:30',
    timezone: 'Europe/Paris',
    completed: true,
    priority: 1,
    reminders: ['-P1D'],
    description: 'Release checklist',
    uidDomain: 'example.org',
  });
  assert.equal(todo.summary, '[Deadline][Projects][my-app] Ship v2');
  assert.match(todo.ics, /BEGIN:VTODO/);
  assert.match(todo.ics, /STATUS:COMPLETED/);
  assert.match(todo.ics, /CATEGORIES:Deadline,Projects,my-app/);

  const parsed = parseIcsItems(todo.ics, { id: 'tasks', name: 'Tasks', color: '#2e7d32' }, 'VTODO');
  assert.equal(parsed.length, 1);
  assert.equal(parsed[0].kind, 'VTODO');
  assert.equal(parsed[0].completed, true);
  assert.equal(parsed[0].priority, 1);
  assert.equal(parsed[0].isoDate, '2027-03-10');
  assert.deepEqual(parsed[0].reminders, ['-P1D']);
}

// 6. RRULE parsing, human labels, next-occurrence calculation, auto-no-reminders & recurrence filter
{
  const parsedRule = parseRrule('FREQ=WEEKLY;BYDAY=SU');
  assert.equal(parsedRule.freq, 'WEEKLY');
  assert.deepEqual(parsedRule.byday, ['SU']);
  assert.equal(formatRruleLabel('FREQ=WEEKLY;BYDAY=SU'), 'Weekly (Sun)');
  assert.equal(formatRruleLabel('FREQ=MONTHLY'), 'Monthly');

  // Recurring event defaults to NO reminders (VALARM)
  const recBuilt = buildIcsEvent({
    labels: ['Ops'],
    title: 'Weekly Sync',
    date: '2026-12-27',
    rrule: 'FREQ=WEEKLY;BYDAY=SU',
    uidDomain: 'example.org',
  });
  assert.match(recBuilt.ics, /RRULE:FREQ=WEEKLY;BYDAY=SU/);
  assert.equal((recBuilt.ics.match(/BEGIN:VALARM/g) || []).length, 0);

  const recParsed = parseIcsEvents(recBuilt.ics, { id: 'personal', name: 'Personal', color: '#0082c9' })[0];
  assert.equal(recParsed.isRecurring, true);
  assert.equal(recParsed.rruleLabel, 'Weekly (Sun)');

  // Next occurrence when DTSTART is in the past (ref = Wed 2027-01-06 -> next Sunday = 2027-01-10)
  const nextOcc = getEffectiveDate(recParsed, new Date(2027, 0, 6));
  assert.equal(nextOcc.getFullYear(), 2027);
  assert.equal(nextOcc.getMonth(), 0);
  assert.equal(nextOcc.getDate(), 10);

  // Full multi-occurrence expansion: 4 Sundays between 2026-12-27 and 2027-01-18
  const occs = expandOccurrences(recParsed, new Date(2026, 11, 25), new Date(2027, 0, 18));
  assert.equal(occs.length, 4);
  assert.deepEqual(
    occs.map((d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`),
    ['2026-12-27', '2027-01-03', '2027-01-10', '2027-01-17']
  );

  // Delete ONLY one occurrence via EXDATE (2027-01-03) -> 3 Sundays remain
  const withExdate = addExdateToIcs(recBuilt.ics, '2027-01-03', recParsed);
  const parsedEx = parseIcsEvents(withExdate, { id: 'personal', name: 'Personal', color: '#0082c9' })[0];
  const occsEx = expandOccurrences(parsedEx, new Date(2026, 11, 25), new Date(2027, 0, 18));
  assert.deepEqual(
    occsEx.map((d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`),
    ['2026-12-27', '2027-01-10', '2027-01-17']
  );

  // Delete THIS AND FUTURE occurrences from 2027-01-10 via UNTIL -> 2 Sundays remain
  const truncated = truncateRruleUntil(recBuilt.ics, '2027-01-10');
  const parsedTrunc = parseIcsEvents(truncated, { id: 'personal', name: 'Personal', color: '#0082c9' })[0];
  const occsTrunc = expandOccurrences(parsedTrunc, new Date(2026, 11, 25), new Date(2027, 0, 18));
  assert.deepEqual(
    occsTrunc.map((d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`),
    ['2026-12-27', '2027-01-03']
  );

  // Recurrence filter: all vs oneoff vs recurring
  const oneOff = { uid: 'u1', summary: '[Ops] One-time deploy', categories: ['Ops'], isRecurring: false, rrule: '' };
  assert.equal(filterEvents([recParsed, oneOff], [], 'OR', 'recurring').length, 1);
  assert.equal(filterEvents([recParsed, oneOff], [], 'OR', 'oneoff').length, 1);
  assert.equal(filterEvents([recParsed, oneOff], ['ops'], 'OR', 'recurring').length, 1);
}

// 7. EXDATE preservation on series edit + multi-day & all-day round-trip
{
  const preserved = buildIcsEvent({
    labels: ['Ops'],
    title: 'Weekly Sync',
    date: '2026-12-27',
    rrule: 'FREQ=WEEKLY;BYDAY=SU',
    exdates: ['2027-01-03'],
    uidDomain: 'example.org',
  });
  assert.match(preserved.ics, /EXDATE;TZID=Europe\/Paris:20270103T070000/);

  const multiAllDay = buildIcsEvent({
    labels: ['Academic', 'X', '3A'],
    title: 'P2 Exams',
    date: '2027-03-15',
    endDate: '2027-03-17',
    allDay: true,
    uidDomain: 'example.org',
  });
  assert.match(multiAllDay.ics, /DTSTART;VALUE=DATE:20270315/);
  assert.match(multiAllDay.ics, /DTEND;VALUE=DATE:20270318/);
  const parsedMulti = parseIcsEvents(multiAllDay.ics, { id: 'personal', name: 'Personal', color: '#0082c9' })[0];
  assert.equal(parsedMulti.allDay, true);
  assert.equal(parsedMulti.isoDate, '2027-03-15');
  assert.equal(parsedMulti.endIsoDate, '2027-03-17');
}

// 8. Recurrence End selector helpers (Never / On date UNTIL / After N times COUNT)
{
  // Never (default): no UNTIL/COUNT, strips stale ones if switching back
  assert.equal(applyRruleEnd('FREQ=WEEKLY;BYDAY=SU', 'NONE'), 'FREQ=WEEKLY;BYDAY=SU');
  assert.equal(applyRruleEnd('FREQ=WEEKLY;BYDAY=SU;UNTIL=20270301T235959Z', 'NONE'), 'FREQ=WEEKLY;BYDAY=SU');
  assert.equal(applyRruleEnd('FREQ=DAILY;COUNT=5', 'NONE'), 'FREQ=DAILY');

  // On date -> UNTIL end-of-day UTC
  const withUntil = applyRruleEnd('FREQ=WEEKLY;BYDAY=SU', 'UNTIL', '2027-03-01');
  assert.equal(withUntil, 'FREQ=WEEKLY;BYDAY=SU;UNTIL=20270301T235959Z');
  const parsedUntil = parseRrule(withUntil);
  assert.equal(parsedUntil.until.date.getTime(), Date.UTC(2027, 2, 1, 23, 59, 59));

  // After N times -> COUNT
  const withCount = applyRruleEnd('FREQ=MONTHLY', 'COUNT', null, 4);
  assert.equal(withCount, 'FREQ=MONTHLY;COUNT=4');
  assert.equal(parseRrule(withCount).count, 4);
  // Switching end mode replaces previous UNTIL/COUNT rather than duplicating
  assert.equal(applyRruleEnd(withUntil, 'COUNT', null, '3'), 'FREQ=WEEKLY;BYDAY=SU;COUNT=3');
  // Invalid count/date falls back to open-ended rule
  assert.equal(applyRruleEnd('FREQ=DAILY', 'COUNT', null, 0), 'FREQ=DAILY');
  assert.equal(applyRruleEnd('FREQ=DAILY', 'UNTIL', ''), 'FREQ=DAILY');

  // COUNT limits expanded occurrences (Sundays from 2026-12-27, COUNT=2 -> only 2)
  const recItem = {
    uid: 'counted',
    summary: '[Ops] Counted Sync',
    categories: ['Ops'],
    primaryDate: new Date(2026, 11, 27, 7, 0, 0),
    rrule: applyRruleEnd('FREQ=WEEKLY;BYDAY=SU', 'COUNT', null, 2),
    exdates: [],
  };
  const countedOccs = expandOccurrences(recItem, new Date(2026, 11, 20), new Date(2027, 1, 1));
  assert.equal(countedOccs.length, 2);
}

// 9. Past tab sorting — newest-first descending, no cap, ties by summary, no mutation
{
  const mk = (iso, title) => ({
    item: { summary: title },
    effDate: new Date(Number(iso.slice(0, 4)), Number(iso.slice(5, 7)) - 1, Number(iso.slice(8, 10))),
    effIso: iso,
  });
  const entries = [
    mk('2026-12-20', 'A'),
    mk('2026-12-25', 'B'),
    mk('2026-12-01', 'C'),
    mk('2026-12-15', 'D'),
    mk('2026-12-24', 'E'),
    mk('2026-12-10', 'F'),
    mk('2026-12-02', 'G'),
    mk('2026-12-03', 'H'),
    mk('2026-12-04', 'I'),
    mk('2026-12-05', 'J'),
    mk('2026-12-06', 'K'),
    mk('2026-12-07', 'L'),
  ];
  const snapshot = entries.map((e) => e.effIso);

  // No 10-item cap: all 12 entries returned in descending order
  const past = sortEntries(entries, 'desc');
  assert.equal(past.length, 12);
  assert.equal(past[0].effIso, '2026-12-25');
  assert.equal(past[1].effIso, '2026-12-24');
  assert.equal(past[2].effIso, '2026-12-20');
  assert.equal(past[11].effIso, '2026-12-01');
  for (let i = 1; i < past.length; i++) {
    assert.ok(past[i - 1].effDate.getTime() >= past[i].effDate.getTime());
  }

  // Input array is not mutated
  assert.deepEqual(entries.map((e) => e.effIso), snapshot);

  // Same-date ties break by summary (desc: Z -> A; asc: A -> Z)
  const ties = [mk('2026-12-12', 'Alpha'), mk('2026-12-12', 'Zeta'), mk('2026-12-12', 'Mid')];
  assert.deepEqual(sortEntries(ties, 'desc').map((e) => e.item.summary), ['Zeta', 'Mid', 'Alpha']);
  assert.deepEqual(sortEntries(ties, 'asc').map((e) => e.item.summary), ['Alpha', 'Mid', 'Zeta']);

  // Upcoming / All stay ascending oldest-first
  const upcoming = sortEntries(entries, 'asc');
  assert.deepEqual(upcoming.map((e) => e.effIso), [...snapshot].sort());

  // Undated entries always sort last
  const withUndated = [...entries, { item: { summary: 'No date' }, effDate: null, effIso: '' }];
  assert.equal(sortEntries(withUndated, 'desc')[12].item.summary, 'No date');
  assert.equal(sortEntries(withUndated, 'asc')[12].item.summary, 'No date');
}

console.log('ALL CALENDAR_LABELS UNIT TESTS PASSED');
