'use strict';

const assert = require('node:assert/strict');
const {
  parseIcsEvents,
  parseEventLabels,
  buildLabelTree,
  filterEvents,
  buildIcsEvent,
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
}

console.log('ALL CALENDAR_LABELS UNIT TESTS PASSED');
