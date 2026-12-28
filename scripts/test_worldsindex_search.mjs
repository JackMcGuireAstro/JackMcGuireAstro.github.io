#!/usr/bin/env node
// The WorldsIndex name search (worldsindex/assets/search.js) on a small made-up catalog and, when the release
// is in this checkout, on the real one. Run: node --test scripts/test_worldsindex_search.mjs
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import test from 'node:test';
import { gunzipSync } from 'node:zlib';
import { archiveSpelling, exactMatch, findMatches, searchEntries } from '../worldsindex/assets/search.js';

const world = (objectId, name, hostName, identityState = 'CANONICAL', aliases = []) => ({ objectId, name, hostName, identityState, aliases, sourceObjectIds: [objectId], sourceIds: ['nasa-ps'] });
const objects = [
  world('object-wasp-12-b', 'WASP-12 b', 'WASP-12'), world('object-k2-18-b', 'K2-18 b', 'K2-18'), world('object-kepler-22-b', 'Kepler-22 b', 'Kepler-22'), world('object-kepler-2-2b', 'Kepler-227 b', 'Kepler-227'),
  world('object-trappist-1-e', 'TRAPPIST-1 e', 'TRAPPIST-1'), world('candidate-k2pandc-trappist-1-e', 'TRAPPIST-1 e', 'EPIC 246199087', 'UNREVIEWED'),
  world('candidate-epic-211638401-01', 'EPIC 211638401.01', 'EPIC 211638401', 'UNREVIEWED', ['K2-18b candidate']),
  world('object-51-peg-b', '51 Peg b', '51 Peg'), world('object-55-cnc-e', '55 Cnc e', '55 Cnc'), world('object-bet-pic-b', 'bet Pic b', 'bet Pic'), world('object-proxima-cen-b', 'Proxima Cen b', 'Proxima Cen'), world('object-ups-and-b', 'ups And b', 'ups And'), world('object-47-uma-c', '47 UMa c', '47 UMa'),
];
const entries = searchEntries(objects);
const opens = (raw) => exactMatch(raw, findMatches(entries, raw))?.objectId ?? null;

test('a name opens its planet however the visitor spaces it', () => {
  for (const raw of ['WASP-12 b', 'WASP-12b', 'wasp12b', 'Wasp 12b', 'WASP12 b']) assert.equal(opens(raw), 'object-wasp-12-b', raw);
  assert.equal(opens('K2-18b'), 'object-k2-18-b');
  assert.equal(opens('Kepler-22b'), 'object-kepler-22-b');
});
test('constellations and Greek letters may be written out', () => {
  for (const [raw, id] of [['51 Pegasi b', 'object-51-peg-b'], ['55 Cancri e', 'object-55-cnc-e'], ['beta Pictoris b', 'object-bet-pic-b'], ['β Pic b', 'object-bet-pic-b'], ['Beta Pic b', 'object-bet-pic-b'], ['Proxima Centauri b', 'object-proxima-cen-b'], ['Upsilon Andromedae b', 'object-ups-and-b'], ['47 Ursae Majoris c', 'object-47-uma-c']]) assert.equal(opens(raw), id, raw);
  assert.equal(archiveSpelling('υ And b'), 'ups and b');
});
test('a resolved world wins over an unreviewed record of the same name; real ties stay a choice', () => {
  assert.equal(opens('TRAPPIST-1 e'), 'object-trappist-1-e');
  assert.equal(opens('candidate-k2pandc-trappist-1-e'), 'candidate-k2pandc-trappist-1-e', 'an identifier still opens its own record');
  const twins = searchEntries([world('a', 'Same b', 'Same', 'UNREVIEWED'), world('b', 'Same b', 'Same', 'UNREVIEWED')]);
  assert.equal(exactMatch('Same b', findMatches(twins, 'Same b')), null);
});
test('unknown and too short names stay unknown', () => {
  assert.deepEqual(findMatches(entries, 'zzzz'), []);
  assert.deepEqual(findMatches(entries, '  '), []);
  assert.equal(opens('b'), null);
});
const CATALOG = new URL('../worldsindex/data/catalog-index.json.gz', import.meta.url);
test('the release: planets typed without the space before the letter are found first', { skip: !existsSync(CATALOG) }, () => {
  const all = JSON.parse(gunzipSync(readFileSync(CATALOG))).objects, index = searchEntries(all);
  const sample = all.filter((d) => d.identityState === 'CANONICAL' && / [b-z]$/.test(d.name)).filter((_, i) => i % 40 === 0);
  const wrong = sample.filter((d) => findMatches(index, d.name.replace(/ ([b-z])$/, '$1'))[0] !== d);
  assert.ok(sample.length > 100 && wrong.length <= sample.length * 0.01, `${wrong.length} of ${sample.length}: ${wrong.slice(0, 5).map((d) => d.name)}`);
});

test('a resolved page comes before an unreviewed record that is spelled exactly as typed', () => {
  const page = { objectId: 'object-hd-115404-a-c', sourceObjectIds: ['object-hd-115404-a-c'], name: 'HD 115404 A c', hostName: 'HD 115404 A', identityState: 'CANONICAL', sourceIds: ['nasa-ps', 'exoplanet-eu'] };
  const record = { objectId: 'object-eu-1', sourceObjectIds: ['object-eu-1'], name: 'HD 115404 Ac', hostName: 'HD 115404', identityState: 'UNREVIEWED', sourceIds: ['exoplanet-eu'] };
  const index = searchEntries([record, page]);
  assert.equal(findMatches(index, 'HD 115404 Ac')[0], page);
  assert.equal(findMatches(index, 'HD 115404 A c')[0], page);
  assert.equal(findMatches(index, 'hd115404ac')[0], page);
});
