'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { checkWrites, failReadAfterWrite, textIssues } = require('../skill/scripts/probes.cjs');

test('two acknowledged writes must survive together, even with a shared in-memory object', async () => {
  for (const serialize of [false, true]) {
    const rows = [0];
    const start = [];
    const writer = id => async () => {
      const old = [...rows];
      start.push(id);
      await Promise.resolve();
      assert.equal(start.length, 2);
      if (serialize) rows.push(id);
      else rows.splice(0, rows.length, ...old, id);
      return id;
    };
    const run = checkWrites(() => rows, [writer(1), writer(2)], (base, ids) => [...base, ...ids]);
    if (serialize) assert.deepEqual(await run, [0, 1, 2]);
    else await assert.rejects(run, /Persisted state/);
  }
});

test('reject stale destructive actions, even if count and identity are unchanged', async () => {
  const read = () => ({ id: 7, rev: 1, value: 'original' });
  for (const stale of [false, true]) {
    let now = read();
    const saved = { id: 7, rev: 2, value: 'updated' };
    const update = () => { now = saved; return 'updated'; };
    const discard = () => { if (stale) now = { ...saved, value: '' }; return 'conflict'; };
    const outcome = checkWrites(() => now, [update, discard], async (before, replies) => {
      assert.deepEqual(before, read());
      assert.deepEqual(replies, ['updated', 'conflict']);
      return saved;
    });
    if (stale) await assert.rejects(outcome, /Persisted state/);
    else assert.deepEqual(await outcome, saved);
  }
});

test('unexpected writer failure drains peers once without replay', async () => {
  let completed = 0;
  const fail = () => { throw new Error('first writer'); };
  const slow = async () => { await new Promise(resolve => setImmediate(resolve)); completed++; };
  await assert.rejects(checkWrites(() => [], [fail, slow], () => []), /first writer/);
  assert.equal(completed, 1);
});

test('a reload cannot retroactively change the predicted outcome', async () => {
  let loads = 0;
  const shared = { id: 1, count: 1 };
  await assert.rejects(checkWrites(() => {
    if (++loads === 2) shared.count = 2;
    return shared;
  }, [() => shared], (_, [reply]) => reply), /Persisted state/);
  assert.equal(loads, 2);
});

test('ambiguous IDs and corrupt totals cannot silently change unrelated records', async () => {
  for (const defect of ['duplicate', 'invalid total']) {
    for (const preserves of [true, false]) {
      let stored = [
        { id: 1, units: 2, price: 3, total: defect === 'duplicate' ? 6 : 1 },
        { id: defect === 'duplicate' ? 1 : 2, units: 1, price: 2, total: 2 },
        { id: 3, units: 1, price: 5, total: 5 },
      ];
      const cancel = () => {
        if (!preserves) stored = stored.filter(row => row.id !== 1);
        return 'rejected';
      };
      const result = checkWrites(() => stored, [cancel], (baseline, [reply]) => {
        const targets = baseline.filter(row => row.id === 1);
        assert.ok(targets.length !== 1 || targets[0].total !== targets[0].price * targets[0].units);
        assert.equal(reply, 'rejected');
        return baseline;
      });
      if (preserves) assert.equal((await result).length, 3);
      else await assert.rejects(result, /Persisted state/);
    }
  }
});

test('missing baseline, actions or expected state cannot produce an empty pass', async () => {
  let calls = 0;
  const action = () => ++calls;
  await assert.rejects(checkWrites(() => [], [], () => []), TypeError);
  await assert.rejects(checkWrites(() => [], [action, null], () => []), TypeError);
  await assert.rejects(checkWrites(() => undefined, [action], () => []), /baseline/);
  assert.equal(calls, 0);
  await assert.rejects(checkWrites(() => null, [action], () => undefined), /expected state/);
  assert.equal(calls, 1);
});

// Exercise the injected function in an isolated realm without a browser dependency.
function fakePage() {
  const vm = require('node:vm');
  const context = vm.createContext({ DOMException });
  vm.runInContext(`
    class Storage {
      getItem(k) { return this[k] ?? null; }
      setItem(k, v) { if (v === 'denied') throw Error('write denied'); this[k] = v; }
      removeItem(k) { delete this[k]; }
    }
    window = { localStorage: new Storage(), sessionStorage: new Storage() };
  `, context);
  return {
    ...context.window,
    async evaluateHandle(fn, args) {
      const restore = vm.runInContext('(' + fn.toString() + ')', context)(args);
      return { evaluate: call => call(restore), dispose: async () => {} };
    },
  };
}

test('the requested late read fails once, for one key in one storage only', async () => {
  const page = fakePage();
  const { localStorage: s, sessionStorage: other } = page;
  const original = s.getItem;
  const result = await failReadAfterWrite(page, 'target', 2, async () => {
    assert.equal(s.getItem('target'), null);
    other.setItem('target', 'session');
    s.setItem('other', 'unrelated');
    assert.equal(s.getItem('target'), null);
    assert.throws(() => s.setItem('target', 'denied'), /write denied/);
    assert.equal(s.getItem('target'), null);
    s.setItem('target', 'saved');
    assert.equal(other.getItem('target'), 'session');
    assert.equal(s.getItem('other'), 'unrelated');
    assert.equal(s.getItem('target'), 'saved');
    assert.throws(() => s.getItem('target'), { name: 'SecurityError' });
    assert.equal(s.getItem('target'), 'saved');
    return 'resolved';
  });
  assert.equal(result, 'resolved');
  assert.equal(s.getItem, original);
});

test('skip, early failures, nested probes and deletes restore storage methods', async () => {
  const page = fakePage(), s = page.localStorage;
  const methods = () => [s.getItem, s.setItem, s.removeItem];
  const originals = methods();
  await assert.rejects(failReadAfterWrite(page, 'x', 0, () => {}), TypeError);
  await assert.rejects(failReadAfterWrite(page, 'x', 1, () => {}), /never reached/);
  assert.deepEqual(methods(), originals);
  await assert.rejects(failReadAfterWrite(page, 'x', 1, () => { throw Error('interrupted'); }), /interrupted/);
  assert.deepEqual(methods(), originals);
  await failReadAfterWrite(page, 'x', 1, async () => {
    await assert.rejects(failReadAfterWrite(page, 'x', 1, () => {}), /already active/);
    s.removeItem('x');
    assert.throws(() => s.getItem('x'), { name: 'SecurityError' });
  });
  assert.deepEqual(methods(), originals);
});

test('navigation during an action cannot hide the original error', async () => {
  const original = Error('action'), lost = Error('navigation');
  let disposed = 0;
  const page = { evaluateHandle: async () => ({
    evaluate: async () => { throw lost; }, dispose: async () => { disposed++; },
  }) };
  await assert.rejects(failReadAfterWrite(page, 'key', 1, () => { throw original; }),
    e => e instanceof AggregateError && e.cause === original && e.errors[1] === lost);
  await assert.rejects(failReadAfterWrite(page, 'key', 1, () => {}), e => e === lost);
  assert.equal(disposed, 2);
});

test('failure feedback must agree with the durable effect', async () => {
  let count = 3;
  const exercise = async (committed, reply) => {
    await checkWrites(() => count, [() => { if (committed) count++; return reply; }],
      (before, [ack]) => ack === 'success' ? before + 1 : before);
  };
  await exercise(true, 'success');
  await exercise(false, 'failure');
  await assert.rejects(exercise(true, 'failure'), /Persisted state/);
  await assert.rejects(exercise(false, 'success'), /Persisted state/);
});

// Deterministic Range fixtures complement the actual browser checks.
test('measure multiline fragments, clipped ancestors and hidden labels without exposing text', () => {
  const vm = require('node:vm');
  const measure = vm.runInNewContext('(' + textIssues.toString() + ')', {
    NodeFilter: { SHOW_TEXT: 4 },
    getComputedStyle: el => ({ visibility: 'visible', overflowX: 'visible', overflowY: 'visible', ...el.css }),
  });
  const rect = (left, top, width = 10, height = 20) => ({
    left, top, width, height, right: left + width, bottom: top + height,
  });
  const label = (rects, css, parentElement) => ({
    css, parentElement,
    getClientRects: () => [rect(0, 0, 22)],
    getBoundingClientRect: () => rect(0, 0, 22),
    ownerDocument: {
      createRange: () => ({ selectNodeContents() {}, getClientRects: () => rects }),
      createTreeWalker(el) {
        let node = { data: 'private value', parentElement: el };
        return { nextNode() { const t = node; node = null; return t; } };
      },
    },
  });
  const clip = { css: { overflowX: 'hidden' }, getBoundingClientRect: () => rect(0, 0, 14) };
  const border = { css: { overflowX: 'hidden', overflowY: 'hidden', borderRightWidth: '3px',
    borderBottomWidth: '2px' }, offsetWidth: 12, offsetHeight: 10, getBoundingClientRect: () => rect(0, 0, 24) };
  const nodes = [
    label([rect(0, 0), rect(10, 0)]),
    label([rect(0, 0), rect(0, 16)]),
    label([rect(0, 0, 22.25)]),
    label([rect(0, 0, 23)]),
    label([rect(0, 0, 16)], {}, clip),
    label([rect(0, 0, 30)], { opacity: '0' }),
    label([rect(0, 0, 30)], { visibility: 'hidden' }),
    label([rect(0, 0, 10, 24)], { overflowY: 'hidden' }),
    label([rect(0, 0, 18, 16)], {}, border),
    label([rect(0, 0, 21, 16)], {}, border),
    label([rect(0, 0, 18, 18)], {}, border),
  ];
  const result = measure(nodes);
  assert.deepEqual(Array.from(result, r => [r.index, r.split, r.overflow]),
    [[1, true, 0], [3, false, 1], [4, false, 2], [7, false, 4],
      [9, false, 3], [10, false, 2]]);
  assert.doesNotMatch(JSON.stringify(result), /private/);
  assert.throws(() => measure([]), /No visible text/);
  assert.throws(() => measure([nodes[5], nodes[6]]), /No visible text/);
});
