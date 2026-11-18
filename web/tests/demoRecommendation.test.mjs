import assert from 'node:assert/strict';
import { createServer as createHttpServer } from 'node:http';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

const server = await createServer({
  configFile: false,
  server: { middlewareMode: true, hmr: { server: createHttpServer() } },
});
let helpers;
let panel;
try {
  helpers = await server.ssrLoadModule('/src/demoRecommendation.ts');
  panel = await server.ssrLoadModule('/src/pages/DemoRecommendationPanel.tsx');
} finally {
  await server.close();
}

const item = (title, status, extra = {}, rec = {}) => ({
  update_title: title,
  slide_indices: [1],
  cached: false, changed: false, previous_status: null, notice: null,
  recommendation: {
    update_title: title,
    demo_recommendation_status: status,
    demo_recommendation_reason: `Reason for ${title}.`,
    demo_confidence: 'High',
    demo_scenario: `Follow the Microsoft documented scenario: ${title} quickstart`,
    demo_complexity: 'Low',
    supporting_resources: [{
      url: `https://learn.microsoft.com/en-us/azure/${title}`, title: `${title} quickstart`,
      source_type: 'quickstart', last_updated: '2026-11-01', relevance: 1, validated: true,
      signals: [], flags: [],
    }],
    missing_information: [], analysis_state: 'complete',
    ...rec,
  },
  ...extra,
});

const render = props => renderToStaticMarkup(React.createElement(panel.DemoRecommendationResults, {
  items: [], total: 0, running: false, onRerun() {}, onTryDemo() {}, requestedTitles: new Set(),
  ...props,
}));

test('only fully guided updates are recommended; everything else is not recommended yet', () => {
  const items = [
    item('a', 'recommended'), item('b', 'possible_with_work'), item('c', 'not_recommended'),
  ];
  assert.deepEqual(helpers.rankRecommendations(items).map(i => i.update_title), ['a']);
  assert.deepEqual(helpers.notRecommended(items).map(i => i.update_title), ['b', 'c']);
});

test('candidates are ranked by confidence, then complexity, then gaps, then evidence', () => {
  const ranked = helpers.rankRecommendations([
    item('medium-low', 'recommended', {}, { demo_confidence: 'Medium' }),
    item('high-high', 'recommended', {}, { demo_complexity: 'High' }),
    item('high-low-gaps', 'recommended', {}, { missing_information: ['x', 'y'] }),
    item('high-low', 'recommended'),
  ]);
  assert.deepEqual(
    ranked.map(i => i.update_title),
    ['high-low', 'high-low-gaps', 'high-high', 'medium-low'],
  );
});

test('section and title slides are not researched', () => {
  const decision = title => ({ update_title: title, slide_indices: [1], keep: true });
  assert.equal(helpers.needsRecommendation(decision('Compute')), false);
  assert.equal(helpers.needsRecommendation(decision('Azure Widget Sync')), true);
});

test('chunk splits updates into request batches', () => {
  assert.deepEqual(helpers.chunk([1, 2, 3, 4, 5], 2), [[1, 2], [3, 4], [5]]);
  assert.deepEqual(helpers.chunk([], 4), []);
});

test('progress is shown while research is running', () => {
  const markup = render({ items: [item('a', 'recommended')], total: 8, running: true });
  assert.match(markup, /Researching Microsoft documentation/);
  assert.match(markup, /1 of 8 updates analyzed/);
  assert.match(markup, /<progress/);
  assert.doesNotMatch(markup, /Re-run research/);
});

test('a recommended update shows the concise required details and Try This Demo', () => {
  const markup = render({ items: [item('widget', 'recommended')], total: 1 });
  assert.match(markup, /Recommended for Demo/);
  assert.match(markup, />widget</);
  assert.match(markup, /Reason for widget\./);
  assert.match(markup, /Confidence: High/);
  assert.match(markup, /Suggested scenario:/);
  assert.match(markup, /href="https:\/\/learn\.microsoft\.com\/en-us\/azure\/widget"/);
  assert.match(markup, /rel="noopener noreferrer"/);
  assert.match(markup, /Try This Demo/);
});

test('Try This Demo reflects an update already handed to the existing Demo workflow', () => {
  const markup = render({
    items: [item('widget', 'recommended')], total: 1, requestedTitles: new Set(['widget']),
  });
  assert.match(markup, /Demo requested/);
  assert.doesNotMatch(markup, /Try This Demo/);
});

test('updates without enough guidance only show Not Recommended for Demo Yet and a reason', () => {
  const markup = render({ items: [item('gadget', 'not_recommended')], total: 1 });
  assert.match(markup, /Not Recommended for Demo Yet \(1\)/);
  assert.match(markup, /Reason for gadget\./);
  assert.match(markup, /No update has enough Microsoft guidance/);
  assert.doesNotMatch(markup, /Try This Demo/);
});

test('the review page never starts research on its own', () => {
  const source = readFileSync(new URL('../src/pages/ReviewPage.tsx', import.meta.url), 'utf8');
  assert.match(source, /useState<'standard' \| 'recommendation'>\('standard'\)/);
  // The only callers are the explicit radio choice, the error retry, and the re-run button.
  const calls = source.match(/runRecommendation\(/g) ?? [];
  assert.equal(calls.length, 3);
  assert.doesNotMatch(source, /useEffect\([^)]*runRecommendation/s);
  assert.match(source, /type="radio" name="demo-assist" value="recommendation"/);
});
