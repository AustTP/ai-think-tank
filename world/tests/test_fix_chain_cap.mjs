// Regression test for the review-fix chain cap (task_coding.js, operator +
// nora's board read 2026-12-22): a review's "actionable" verdict queues a fix
// card, that fix card's review can queue another, and the titles nest --
// previously with no limit, so a trivial operator card spawned 20+ review/fix
// cards. The contract these tests lock in: the chain stops at
// MAX_FIX_CHAIN_DEPTH nested fix cards, the depth counter counts real
// markers (not quotes or unrelated text), and a capped review still returns
// ok with an escalation note instead of erroring.
//
// Run: node tests/test_fix_chain_cap.mjs
import vm from 'node:vm';
import fs from 'node:fs';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const worldDir = path.join(__dirname, '..');

const context = {
  console, Math, Date, JSON, Array, Object, Set, Promise, String, RegExp,
};
vm.createContext(context);
vm.runInContext(
  fs.readFileSync(path.join(worldDir, 'js', 'task_coding.js'), 'utf8'),
  context, { filename: 'task_coding.js' });

function setGlobal(name, value) {
  context['__inject_' + name] = value;
  vm.runInContext(`${name} = __inject_${name};`, context);
}

const queued = [];
setGlobal('AGENTS', { reviewer: { name: 'Rhoda (review)' } });
setGlobal('writeLibraryFile', async () => {});
setGlobal('requestJevChoice', async () => ({ choice: 'actionable' }));
setGlobal('queueWork', (items) => { queued.push(...items); });
// Override the real critique pipeline (model calls, probes, screenshots) --
// the chain cap only gates the queue decision, so a stub review text is all
// the path needs.
vm.runInContext(
  'async function _produceReviewText() { return "stub review: broken thing"; }',
  context);

const runReviewTask = (...a) => vm.runInContext('runReviewTask', context)(...a);
const fixChainDepth = (...a) => vm.runInContext('_fixChainDepth', context)(...a);
const MAX_FIX_CHAIN_DEPTH =
  vm.runInContext('MAX_FIX_CHAIN_DEPTH', context);

let passed = 0, failed = 0;
function test(name, fn) {
  try { fn(); console.log(`  ok - ${name}`); passed++; }
  catch (e) { console.log(`  FAIL - ${name}`); console.log(`         ${e.message}`); failed++; }
}

const mk = (depth) => {
  let title = 'Ship the weekly brief';
  for (let i = 0; i < depth; i++) {
    title = `Fix issues found in review of "${title}"`;
  }
  return { id: `t${depth}`, taskType: 'review', checklist: [], title };
};

const review = async (task) => {
  queued.length = 0;
  const out = await runReviewTask('reviewer', task, task.title);
  return { queued: queued.length, out };
};

console.log('review-fix chain cap (task_coding.js)');

test('depth counts one per fix marker, not quotes', () => {
  assert.equal(fixChainDepth('Fix issues found in review of "Ship it"'), 1);
  assert.equal(fixChainDepth(
    'Fix issues found in review of "Fix issues found in review of \\"Ship it\\""'), 2);
  assert.equal(fixChainDepth('Fix: ship it'), 0);
  assert.equal(fixChainDepth(''), 0);
  assert.equal(fixChainDepth(null), 0);
});

test('a fresh review still queues the first fix', async () => {
  const r = await review(mk(0));
  assert.equal(r.queued, 1);
  assert.match(r.out.note, /queued a fix/);
});

test('chain under the cap keeps minting fix cards', async () => {
  const r = await review(mk(MAX_FIX_CHAIN_DEPTH - 1));
  assert.equal(r.queued, 1);
});

test('chain at the cap mints nothing and escalates', async () => {
  const r = await review(mk(MAX_FIX_CHAIN_DEPTH));
  assert.equal(r.queued, 0);
  assert.match(r.out.note, /cap /);
  assert.match(r.out.note, /escalate to a human/);
});

test('a deep chain mints nothing', async () => {
  const r = await review(mk(MAX_FIX_CHAIN_DEPTH + 4));
  assert.equal(r.queued, 0);
});

test('a clean verdict never queues, cap or not', async () => {
  context['__inject_requestJevChoice'] = async () => ({ choice: 'clean' });
  vm.runInContext('requestJevChoice = __inject_requestJevChoice;', context);
  const r = await review(mk(0));
  assert.equal(r.queued, 0);
  assert.match(r.out.note, /nothing actionable/);
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
