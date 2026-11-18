import assert from 'node:assert/strict';
import { createServer as createHttpServer } from 'node:http';
import test from 'node:test';
import { createServer } from 'vite';

const server = await createServer({
  configFile: false,
  server: { middlewareMode: true, hmr: { server: createHttpServer() } },
});
let withSlideRetention;
let slideRetentionKind;
try {
  ({ withSlideRetention, slideRetentionKind } = await server.ssrLoadModule('/src/slideRetention.ts'));
} finally {
  await server.close();
}

const decision = (title, index, keep, section = null, extra = {}) => ({
  update_title: title,
  slide_indices: [index],
  keep,
  section,
  relevance: 'LOW',
  matched_types: [],
  carried_over: false,
  ...extra,
});

for (const section of [
  'Azure Retirements', 'AI + machine learning', 'Analytics', 'Compute',
  'Containers', 'Databases', 'Developer Tools', 'DevOps', 'Identity',
  'Integration', 'IoT', 'Management and Governance', 'Networking',
  'Security', 'Storage', 'Web',
]) {
  test(`${section} follows its final topics without changing their choices or relevance`, () => {
    const input = [
      decision('Technical Update Briefing - Azure', 1, false),
      decision(section, 2, false, section, { carried_over: true }),
      decision('Removed topic', 3, false, section),
      decision('Kept topic', 4, true, section, { relevance: 'MEDIUM' }),
      decision('Thank You!', 5, false),
    ];
    const snapshot = structuredClone(input);
    input.forEach(Object.freeze);
    Object.freeze(input);

    const result = withSlideRetention(input);

    assert.deepEqual(result.map(d => d.keep), [true, true, false, true, true]);
    assert.equal(result[1].relevance, 'LOW');
    assert.equal(result[2], input[2]);
    assert.equal(result[3], input[3]);
    assert.deepEqual(input, snapshot);

    const removed = withSlideRetention(result.map(d =>
      d.update_title === 'Kept topic' ? { ...d, keep: false } : d));
    assert.deepEqual(removed.map(d => d.keep), [true, false, false, false, true]);
  });
}

test('bulk actions retain mandatory selections and do not self-select an empty section', () => {
  const input = [
    decision('Technical Update Briefing - Azure', 1, false),
    decision('Compute', 2, false, 'Compute'),
    decision('Compute topic', 3, false, 'Compute'),
    decision('Q&A', 4, true, 'End'),
    decision('Thank You!', 5, false, 'End'),
  ];

  const all = withSlideRetention(input.map(d => ({ ...d, keep: true })));
  assert.deepEqual(all.map(d => d.keep), [true, true, true, true, true]);
  const none = withSlideRetention(all.map(d => ({ ...d, keep: false })));
  assert.deepEqual(none.map(d => d.keep), [true, false, false, false, true]);
});

test('Q&A is an ordinary slide that can be kept or removed independently', () => {
  const qa = decision('Q&A', 4, false, 'End');
  assert.equal(slideRetentionKind('Q&A'), null);
  assert.equal(withSlideRetention([qa])[0], qa);
  const keptQa = decision('Q&A', 4, true, 'End');
  assert.equal(withSlideRetention([keptQa])[0], keptQa);
});

test('remembered LOW keeps and HIGH removals are unchanged for ordinary topics', () => {
  const kept = decision('Remembered LOW topic', 3, true, 'Compute', {
    carried_over: true,
    matched_types: ['microsoft.compute/virtualmachines'],
  });
  const removed = decision('Remembered HIGH topic', 4, false, 'Compute', {
    carried_over: true,
    relevance: 'HIGH',
  });

  const result = withSlideRetention([
    decision('Technical Update Briefing - Azure', 1, false),
    decision('Compute', 2, false, 'Compute'),
    kept, removed,
    decision('Thank You!', 5, false),
  ]);

  assert.deepEqual(result.map(d => d.keep), [true, true, true, false, true]);
  assert.equal(result[2], kept);
  assert.equal(result[3], removed);
});

test('review order does not change section membership or reorder the decisions', () => {
  const input = [
    decision('Kept topic', 4, true),
    decision('Thank You!', 5, false),
    decision('Compute', 2, false),
    decision('Removed topic', 3, false),
    decision('Technical Update Briefing - Azure', 1, false),
  ];

  const result = withSlideRetention(input);

  assert.deepEqual(result.map(d => d.keep), [true, true, true, false, true]);
  assert.deepEqual(result.map(d => d.slide_indices), input.map(d => d.slide_indices));
});

test('every slide of a multi-slide topic keeps the title of its containing section', () => {
  const topic = decision('Shared topic', 2, true, null, { slide_indices: [2, 4] });
  const result = withSlideRetention([
    decision('Compute', 1, false),
    topic,
    decision('Security', 3, false),
    decision('Thank You!', 5, false),
  ]);

  assert.deepEqual(result.map(d => d.keep), [true, true, true, true]);
  assert.equal(result[1], topic);
});

test('unrelated native sections and a closing/footer cannot keep an empty section title', () => {
  const result = withSlideRetention([
    decision(' Compute\n', 1, true, 'Compute'),
    decision('Removed topic', 2, false, 'Compute'),
    decision('Other topic', 3, true, 'Other'),
    decision('Q&A', 4, true, 'End'),
    decision('Thank You!', 5, false, 'End'),
    decision('Copyright', 6, true, 'End'),
  ]);

  assert.deepEqual(result.map(d => d.keep), [false, false, true, true, true, true]);
});

test('repeated section titles are resolved independently and are not duplicated', () => {
  const result = withSlideRetention([
    decision('Compute', 1, true, 'Compute'),
    decision('First topic', 2, false, 'Compute'),
    decision('Compute', 3, false, 'Compute'),
    decision('Second topic', 4, true, 'Compute'),
    decision('Thank You!', 5, false),
  ]);

  assert.deepEqual(result.map(d => d.keep), [false, false, true, true, true]);
  assert.equal(result.length, 5);
});

test('a topic with no slides cannot select a header and non-title names stay editable', () => {
  const input = [
    decision('Technical Update Briefing - Azure preview', 1, false),
    decision('Compute', 2, true),
    decision('Unresolved topic', 3, true, null, { slide_indices: [] }),
    decision('Thank You! preview', 4, false),
  ];

  assert.deepEqual(withSlideRetention(input).map(d => d.keep), [false, false, true, false]);
});
