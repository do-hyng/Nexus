'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const {
  checkWrites, checkRetry, checkUpdates, checkKeys, checkRecords, failReadAfterWrite, blockReads,
  checkFocus, checkReturn, checkBreakpoints, textIssues, widthIssues, withPreview,
} = require('../skill/scripts/probes.cjs');

function request(url, options = {}) {
  return new Promise((resolve, reject) => {
    require('node:http').get(url, { agent: false, ...options }, res => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', data => { body += data; });
      res.on('end', () => resolve([res.statusCode, body, res.headers['content-type']]));
      res.on('error', reject);
    }).on('error', reject);
  });
}

test('parallel previews bind separate loopback ports and only serve declared bytes', async () => {
  let outer, inner;
  const assets = { 'index.html': 'first', 'js/한 글.js': Buffer.from('export const value = 7;') };
  const actual = await withPreview(assets, async a => {
    outer = a;
    assert.equal(new URL(a).hostname, '127.0.0.1');
    assert.deepEqual(await request(a + 'js/한 글.js?v=1'), [200, 'export const value = 7;', 'text/javascript']);
    assert.equal((await request(a + 'index.html', { method: 'HEAD' }))[1], '');
    assert.equal((await request(a + 'index.html', { method: 'POST' }))[0], 404);
    assert.equal((await request(a + 'missing'))[0], 404);
    assert.equal((await request(a + '%zz'))[0], 400);
    assert.equal((await request(a, { headers: { host: 'other.test' } }))[0], 404);
    await withPreview({ 'index.html': 'second' }, async b => {
      inner = b;
      assert.notEqual(a, b);
      assert.equal((await request(b))[1], 'second');
      assert.equal((await request(a))[1], 'first');
    });
    await assert.rejects(request(inner), { code: 'ECONNREFUSED' });
    return (await request(a))[1];
  });
  assert.equal(actual, 'first');
  await assert.rejects(request(outer), { code: 'ECONNREFUSED' });
});

test('preview closes unfinished connections and preserves a failing check', { timeout: 8000 }, async () => {
  const { once } = require('node:events');
  let endpoint, open, closed;
  const failure = new Error('test interrupted');
  try {
    await assert.rejects(withPreview({ 'index.html': 'test' }, async url => {
      endpoint = url;
      open = require('node:net').connect(Number(new URL(url).port), '127.0.0.1');
      await once(open, 'connect');
      closed = once(open, 'close');
      throw failure;
    }), error => error === failure);
    await closed;
    await assert.rejects(request(endpoint), { code: 'ECONNREFUSED' });
  } finally { open?.destroy(); }
});

test('preview rejects missing, invalid and non-local inputs before calling back', async () => {
  let calls = 0;
  for (const files of [{}, { 'index.html': '' }, { 'index.html': true },
    { 'index.html': 'html', '../other': 'file' }, { 'index.html': 'html', 'C:/asset': 'file' }]) {
    await assert.rejects(withPreview(files, () => calls++), TypeError);
  }
  assert.equal(calls, 0);
});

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

test('independent reload reveals a lost write hidden by matching local views', async () => {
  const cache = [];
  const submit = id => async () => { cache.push(id); return id; };
  const both = (base, ids) => [...base, ...ids];
  await assert.rejects(checkWrites(() => cache, [submit(1), submit(2)], both, () => [2]), /Reloaded state/);
  assert.deepEqual(cache, [1, 2]);
  const result = await checkWrites(() => cache, [submit(3), submit(4)], both, () => [...cache]);
  assert.deepEqual(result, [1, 2, 3, 4]);
  await assert.rejects(checkWrites(() => cache, [submit(5)], both, true), TypeError);
  assert.deepEqual(cache, result);
});

test('a good first render cannot mask a write that clears storage during reload', async () => {
  let durable = [];
  const read = () => durable;
  const reload = () => {
    const snapshot = durable;
    durable = [];
    return snapshot;
  };
  await assert.rejects(checkWrites(read, [() => durable.push(1), () => durable.push(2)],
    () => [1, 2], reload), /changed during reload/);
  durable = [1];
  await assert.rejects(checkRetry(read, () => durable.push(2), () => {}, reload), /changed during reload/);
});

test('a retry after a confirmed change must preserve the latest revision, even after a deletion', async () => {
  for (const updates of [[], [{ id: 1, rev: 2 }], [{ id: 2, rev: 1 }]]) {
    for (const defect of ['none', 'revive', 'late']) {
      const initial = [{ id: 1, rev: 1 }];
      const current = [...initial];
      const read = () => current;
      const change = () => current.splice(0, current.length, ...updates);
      const retry = () => { if (defect === 'revive') current.splice(0, current.length, ...initial); };
      const probe = checkRetry(read, change, retry, () => defect === 'late' ? initial : read());
      if (defect === 'none') assert.deepEqual(await probe, updates);
      else await assert.rejects(probe, defect === 'late' ? /Reloaded state/ : /Persisted state/);
    }
  }
  let retries = 0;
  const retry = () => retries++;
  await assert.rejects(checkRetry(() => [], () => {}, retry, () => []), /No intervening/);
  await assert.rejects(checkRetry(() => undefined, () => {}, retry, () => []), /Missing committed/);
  await assert.rejects(checkRetry(() => [], () => {}, retry), TypeError);
  assert.equal(retries, 0);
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

test('keyboard coverage measures the active target in place, including an active descendant', async () => {
  const vm = require('node:vm');
  const document = { body: {}, activeElement: null };
  const context = {
    document, getComputedStyle: node => ({ visibility: 'visible', ...node.css }),
    setTimeout, clearTimeout,
  };
  const probe = vm.runInNewContext('(' + checkFocus.toString() + ')', context);
  const child = {}, overlay = {};
  const target = {
    getRootNode: () => document,
    getAttribute: () => null,
    contains: v => v === target || v === child,
    getBoundingClientRect: () => ({ left: 5, top: 10, width: 30, height: 30 }),
    scrollIntoView() { assert.fail('never move focus for a measurement'); },
  };
  await assert.rejects(probe(), /No focused/);
  document.activeElement = document.body;
  await assert.rejects(probe(), /No focused/);
  document.activeElement = target;
  document.elementFromPoint = () => child;
  const unsupported = await probe(target);
  assert.equal(unsupported.hits, 9);
  assert.equal(unsupported.visible, null);
  assert.equal(unsupported.needsReview, true);
  await assert.rejects(probe(child), /Unexpected focus/);
  let visibility = true, disconnects = 0;
  context.IntersectionObserver = class {
    get trackVisibility() { return true; }
    constructor(callback) { this.callback = callback; }
    observe() { queueMicrotask(() => this.callback([{ isVisible: visibility }])); }
    disconnect() { disconnects++; }
  };
  assert.equal((await probe()).needsReview, false);
  visibility = false;
  const covered = await probe();
  assert.equal(covered.hits, 9);
  assert.equal(covered.needsReview, true);
  visibility = true;
  document.elementFromPoint = (x, y) => y < 26 ? target : overlay;
  assert.equal((await probe()).hits, 6);
  document.elementFromPoint = () => overlay;
  const blocked = await probe();
  assert.equal(blocked.visible, true);
  assert.equal(blocked.hits, 0);
  assert.equal(blocked.needsReview, true);
  document.elementFromPoint = () => null;
  assert.equal((await probe()).needsReview, true);
  assert.equal(disconnects, 5);
  document.elementFromPoint = () => target;
  document.activeElement = { ...target, getAttribute: () => 'active' };
  document.getElementById = id => id === 'active' ? target : null;
  assert.equal((await probe(target)).hits, 9);
  target.parentElement = { css: { opacity: '0' } };
  await assert.rejects(probe(), /Hidden focus/);
  document.getElementById = () => null;
  await assert.rejects(probe(), /Unexpected focus/);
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

test('an export sees a sustained read failure for just the requested key and tab', async () => {
  const page = fakePage(), s = page.localStorage, other = fakePage().localStorage;
  const methods = [s.getItem, s.setItem, s.removeItem];
  s.setItem('items', 'saved');
  s.setItem('else', 'valid');
  other.setItem('items', 'other tab');
  const refused = await blockReads(page, 'items', async () => {
    assert.throws(() => s.getItem('items'), { name: 'SecurityError' });
    assert.equal(s.getItem('else'), 'valid');
    assert.equal(other.getItem('items'), 'other tab');
    assert.equal(page.sessionStorage.getItem('items'), null);
    assert.equal(s.setItem, methods[1]);
    assert.equal(s.removeItem, methods[2]);
    await assert.rejects(failReadAfterWrite(page, 'items', 1, () => {}), /already active/);
    assert.throws(() => s.getItem('items'), { name: 'SecurityError' });
    return true;
  });
  assert.equal(refused, true);
  await assert.rejects(blockReads(page, 'items', () => {}), /never reached/);
  await assert.rejects(blockReads(page, 'items', () => s.getItem('items')), { name: 'SecurityError' });
  assert.equal(s.getItem('items'), 'saved');
  assert.deepEqual(methods, [s.getItem, s.setItem, s.removeItem]);
});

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
  const wrapped = measure(nodes, { allowWrap: true });
  assert.deepEqual(Array.from(wrapped, r => r.index), [3, 4, 7, 9, 10]);
  assert.deepEqual(Array.from(result, r => [r.index, r.split, r.overflow]),
    [[1, true, 0], [3, false, 1], [4, false, 2], [7, false, 4],
      [9, false, 3], [10, false, 2]]);
  assert.doesNotMatch(JSON.stringify(result), /private/);
  assert.throws(() => measure([]), /No visible text/);
  assert.throws(() => measure([nodes[5], nodes[6]]), /No visible text/);
});

test('a single missed confirmation differs from a persistent failure after a successful write', async () => {
  for (const nth of [1, 'all']) {
    const page = fakePage(), s = page.localStorage;
    const original = s.getItem;
    s.setItem('item', 'old');
    await failReadAfterWrite(page, 'item', nth, async () => {
      assert.equal(s.getItem('item'), 'old');
      assert.throws(() => s.setItem('item', 'denied'));
      assert.equal(s.getItem('item'), 'old');
      s.setItem('item', 'new');
      assert.throws(() => s.getItem('item'), { name: 'SecurityError' });
      assert.equal(s.getItem('other'), null);
      if (nth === 1) assert.equal(s.getItem('item'), 'new');
      else assert.throws(() => s.getItem('item'), { name: 'SecurityError' });
    });
    assert.equal(s.getItem, original);
    assert.equal(s.getItem('item'), 'new');
  }
});

test('settled feedback must match the saved value before reload can clear it', async () => {
  for (const message of ['saved', 'unknown', 'conflict']) {
    const page = fakePage(), s = page.localStorage;
    const read = () => s.getItem('row');
    let feedback, writes = 0;
    const submit = () => failReadAfterWrite(page, 'row', 1, () => {
      writes++;
      s.setItem('row', 'updated');
      assert.throws(read, { name: 'SecurityError' });
      feedback = 'unknown';
      queueMicrotask(() => { feedback = message; });
    });
    const result = checkWrites(read, [submit], () => 'updated', () => {
      feedback = '';
      return read();
    }, (saved, phase) => saved === 'updated' && (phase === 'reload' || feedback !== 'conflict'));
    if (message === 'conflict') await assert.rejects(result, /settled view/);
    else assert.equal(await result, 'updated');
    assert.equal(writes, 1);
    assert.equal(read(), 'updated');
  }
});

test('an invalid view check fails before writing and an empty verdict never passes', async () => {
  let writes = 0;
  const run = view => checkWrites(() => 1, [() => writes++], () => 1, undefined, view);
  await assert.rejects(run(3), TypeError);
  assert.equal(writes, 0);
  await assert.rejects(run(() => {}), /settled view/);
  assert.equal(writes, 1);
});

test('hidden or duplicate items cannot reappear after a successful delete or a stale retry', async () => {
  for (const defect of ['none', 'wrong id', 'duplicate id', 'invalid total', 'late']) {
    let rows = [{ id: 4, count: 2, sum: 6 }, { id: 5, count: 1, sum: 3 }];
    let view;
    const read = () => rows;
    const remove = () => { rows = rows.slice(1); view = structuredClone(rows); };
    const reload = () => {
      if (defect === 'wrong id') view[0].id = 4;
      if (defect === 'duplicate id') view.push({ ...view[0] });
      if (defect === 'invalid total') view[0].sum++;
      return rows;
    };
    const matches = (saved, phase) => {
      const ok = view.length === saved.length && view[0].id === saved[0].id && view[0].sum === saved[0].count * 3;
      if (defect === 'late' && phase === 'reload') rows.push({ id: 4 });
      return ok;
    };
    for (const mode of ['delete', 'retry']) {
      rows = [{ id: 4, count: 2, sum: 6 }, { id: 5, count: 1, sum: 3 }];
      const probe = mode === 'delete'
        ? checkWrites(read, [remove], before => before.slice(1), reload, matches)
        : checkRetry(read, remove, () => {}, reload, matches);
      if (defect === 'none') assert.deepEqual(await probe, [{ id: 5, count: 1, sum: 3 }]);
      else await assert.rejects(probe, defect === 'late' ? /changed during reload/ : /reload view/);
    }
  }
});

test('a view probe cannot change the expected state or hide a write while settling', async () => {
  const rows = [1];
  await assert.rejects(checkWrites(() => rows, [() => {}], () => [1], undefined, saved => {
    saved.push(2);
    rows.push(2);
    return true;
  }), /changed/);
  let attempts = 0;
  await assert.rejects(checkRetry(() => [1], () => attempts++, () => {}, () => [1], 7), TypeError);
  assert.equal(attempts, 0);
});

test('a thin viewport or ancestor clip matters even when all nine focus samples hit', async () => {
  const vm = require('node:vm');
  let top = 90, crop = 0;
  const document = { documentElement: { clientWidth: 200, clientHeight: 128 } };
  const button = {
    getRootNode: () => document, getAttribute: () => null, contains: el => el === button,
    getBoundingClientRect: () => ({ left: 10, top, width: 80, height: 40 }),
  };
  document.activeElement = button;
  document.elementFromPoint = () => button;
  const probe = vm.runInNewContext('(' + checkFocus.toString() + ')', {
    document, getComputedStyle: () => ({ visibility: 'visible' }), setTimeout, clearTimeout,
    IntersectionObserver: class {
      get trackVisibility() { return true; }
      constructor(callback) { this.callback = callback; }
      observe() { queueMicrotask(() => this.callback([{ isVisible: true,
        boundingClientRect: { width: 80, height: 40 }, intersectionRect: { width: 80, height: 40 - crop } }])); }
      disconnect() {}
    },
  });
  const cut = await probe();
  assert.equal(cut.hits, 9);
  assert.equal(cut.needsReview, true);
  assert.equal(cut.clipped, true);
  top = 88;
  assert.equal((await probe()).needsReview, false);
  crop = 0.4;
  assert.equal((await probe()).needsReview, false);
  crop = 1.5;
  assert.equal((await probe()).clipped, true);
});

test('width checks catch non-text art and either edge without reporting hidden elements', () => {
  const vm = require('node:vm');
  const measure = vm.runInNewContext('(' + widthIssues.toString() + ')', {
    document: { documentElement: { clientWidth: 320 } },
    getComputedStyle: el => ({ visibility: 'visible', ...el.css }),
  });
  const box = (left, right, css = {}) => ({
    css, getBoundingClientRect: () => ({ left, right, width: right - left, height: 50 }),
  });
  const boxes = [box(32, 336), box(0, 320.2), box(-2, 110), box(0, 340, { visibility: 'hidden' }),
    box(0, 340, { opacity: '0' }), box(22, 22)];
  assert.deepEqual(Array.from(measure(boxes), v => [v.index, v.overflow]), [[0, 16], [2, 2]]);
  assert.throws(() => measure(boxes.slice(3)), /No visible/);
});

test('keyboard steps measure before the next key and keep fast re-entry uninterrupted', async () => {
  const trace = [], captures = [];
  const page = {
    keyboard: { async press(key) { trace.push(key); } },
    async evaluate(fn) {
      if (fn !== checkFocus) { trace.push('paint'); return; }
      trace.push('inspect');
      return { hits: 9, total: 9, visible: true, clipped: false, needsReview: false };
    },
  };
  const notes = await checkKeys(page, ['Tab', 'ArrowDown', ['Enter', 'Escape', 'Enter']], (index, focus) => {
    captures.push([index, focus.hits]); return true;
  });
  assert.deepEqual(trace, ['Tab', 'inspect', 'ArrowDown', 'inspect', 'Enter', 'Escape', 'Enter', 'paint', 'inspect']);
  assert.deepEqual(captures, [[0, 9], [1, 9], [2, 9]]);
  assert.deepEqual(notes, []);
  trace.length = 0;
  for (const bad of [[], ['Tab', []], ['Tab', undefined], [['Tab', 1]], [''], Array(2)]) {
    await assert.rejects(checkKeys(page, bad, () => true), TypeError);
  }
  await assert.rejects(checkKeys(page, ['a']), TypeError);
  assert.deepEqual(trace, []);
});

test('a covered control or wrong effect stops the sequence before the next action', async () => {
  const keys = [];
  const page = {
    keyboard: { async press(key) { keys.push(key); } },
    async evaluate() { return { hits: 0, total: 9, visible: false, needsReview: true }; },
  };
  await assert.rejects(checkKeys(page, ['ArrowRight', 'Space'], () => true), /covered.*1/i);
  assert.deepEqual(keys, ['ArrowRight']);
  for (const visible of [false, null, true]) {
    page.evaluate = async () => ({ hits: 0, visible, pointerTransparent: true, clipped: false, needsReview: true });
    if (visible === true) {
      const notes = await checkKeys(page, ['Tab'], () => true);
      assert.equal(notes.length, 1);
      await assert.rejects(checkKeys(page, ['Tab'], () => false), /key effect/);
    } else {
      await assert.rejects(checkKeys(page, ['Tab'], () => true), /covered/);
    }
  }
  page.evaluate = async () => ({ hits: 0, visible: true, pointerTransparent: true, clipped: true, needsReview: true });
  await assert.rejects(checkKeys(page, ['Tab'], () => true), /covered/);
  page.evaluate = async () => ({ hits: 6, total: 9, visible: null, needsReview: true });
  const flags = await checkKeys(page, ['Tab'], async () => true);
  assert.equal(flags.length, 1);
  assert.equal(flags[0].index, 0);
  assert.equal(flags[0].hits, 6);
  for (const verdict of [undefined, false, {}, 1]) {
    await assert.rejects(checkKeys(page, [['Enter', 'Escape', 'Enter']], () => verdict), /step 1/);
  }
});

test('retry in one tab checks who acted as well as the saved outcome', async () => {
  const read = () => ({ revision: 7, records: [] });
  const phases = [];
  let tries = 0;
  const retry = () => { tries++; };
  const check = (state, phase) => { phases.push(phase); return state.revision === 7; };
  await assert.rejects(checkRetry(read, null, retry, read), TypeError);
  await assert.rejects(checkRetry(read, undefined, retry, read, check), TypeError);
  assert.equal(tries, 0);
  await assert.rejects(checkRetry(read, null, retry, read, () => false), /settled/);
  assert.deepEqual(await checkRetry(read, null, retry, read, check), read());
  assert.deepEqual(phases, ['settled', 'reload']);
  assert.equal(tries, 2);
  let value = 0;
  await assert.rejects(checkRetry(() => value, null, () => ++value, read, check), /Persisted state/);
});

test('record checks enforce independent history rules and uniqueness across related keys', () => {
  const keys = row => ['id/' + row.id, ...row.tags.map(tag => 'tag/' + tag)];
  const valid = row => row.history.every(point => point.amount === point.units * 2);
  const first = { id: 'X', tags: [2, 3], history: [{ units: 1, amount: 2 }, { units: 4, amount: 8 }] };
  const second = { ...first, id: 'Y', tags: [1] };
  assert.equal(checkRecords([first, second], keys, valid), 2);
  assert.equal(checkRecords([], keys, valid), 0);
  assert.throws(() => checkRecords([first, { ...second, tags: [3] }], keys, valid), /Duplicate/);
  assert.throws(() => checkRecords([first, { ...second, id: 'X' }], keys, valid), /Duplicate/);
  assert.throws(() => checkRecords([{ ...first, tags: [1, 1] }], keys, valid), /Duplicate/);
  const stale = structuredClone(first);
  stale.history[0].amount++;
  assert.throws(() => checkRecords([stale], keys, valid), /Invalid record/);
  for (const bad of [null, true, {}, [], [''], [undefined], [NaN], Array(1), [' ']]) {
    assert.throws(() => checkRecords([first], () => bad, valid), TypeError);
  }
  for (const verdict of [null, false, undefined, 1, Promise.resolve(true)]) {
    assert.throws(() => checkRecords([first], keys, () => verdict), /Invalid record/);
  }
  assert.throws(() => checkRecords(null, keys, valid), TypeError);
});

test('ordinary changes check stale feedback after each update, before another change or reload', async () => {
  let durable = { rev: 0 }, visible = 0, writes = 0, resets = 0;
  const steps = [1, 2, 3].map(rev => [() => { durable.rev = rev; writes++; if (rev !== 2) visible = rev; }, { rev }]);
  const read = () => durable;
  const reload = () => { resets++; visible = durable.rev; return read(); };
  await assert.rejects(checkUpdates(read, steps, state => state.rev === visible, reload), /settled/);
  assert.deepEqual([writes, resets, visible], [2, 0, 1]);
  const phases = [];
  const expected = { rev: 4 };
  const target = await checkUpdates(read, [[() => { durable.rev = 4; expected.rev = 5; }, expected],
    [() => { durable = null; }, null]], (state, index, phase) => {
      phases.push([state, index, phase]); return true;
    }, () => null);
  assert.equal(target, null);
  assert.deepEqual(phases, [[{ rev: 4 }, 0, 'settled'], [null, 1, 'settled'], [null, 1, 'reload']]);
});

test('update probes validate the full plan before side effects and reject disappearing writes', async () => {
  let n = 0;
  const read = () => n, write = () => ++n;
  for (const bad of [[], Array(2), [[write, 1], []], [[write, 1], [write]], [[42, 1]]]) {
    await assert.rejects(checkUpdates(read, bad, () => true, read), TypeError);
  }
  await assert.rejects(checkUpdates(read, [[write, 1]], null, read), TypeError);
  assert.equal(n, 0);
  await assert.rejects(checkUpdates(read, [[write, 2]], () => true, read), /Persisted/);
  await assert.rejects(checkUpdates(read, [[write, 2]], () => true, () => 1), /Reloaded/);
  await assert.rejects(checkUpdates(read, [[write, 3]], () => { ++n; return true; }, read), /settling/);
});

test('breakpoints measure expanded text at each distinct neighbor and restore the viewport', async () => {
  const seen = [], opened = [];
  const original = { width: 900, height: 477 };
  let current = original;
  const page = { viewportSize: () => current, setViewportSize(size) {
    assert.equal(size.height, original.height);
    seen.push(size.width);
    current = size;
  } };
  const issues = await checkBreakpoints(page, [600, 601, 600], width => {
    assert.equal(width, current.width);
    opened.push(width);
    return { evaluateAll(measure, options) {
      assert.equal(measure, textIssues);
      assert.equal(options.allowWrap, true);
      return width === 601 ? [{ index: 4, split: true, overflow: 2 }] : [];
    } };
  });
  assert.deepEqual(issues, [{ width: 601, index: 4, split: true, overflow: 2 }]);
  assert.deepEqual(opened, [599, 600, 601, 602]);
  assert.deepEqual(seen, [...opened, original.width]);
  assert.deepEqual(current, original);
  for (const invalid of [[], [0], [500, 3.5], [,], [Number.MAX_SAFE_INTEGER], [true]]) {
    await assert.rejects(checkBreakpoints(page, invalid, () => {}), /width/);
  }
  assert.equal(seen.length, 5);
  await assert.rejects(checkBreakpoints(page, [640], () => {
    throw new Error('failed expansion');
  }), /failed expansion/);
  assert.deepEqual(current, original);
  await assert.rejects(checkBreakpoints(page, [640], () => null), /locator/);
  await assert.rejects(checkBreakpoints(page, [640], () => ({ page: () => ({}), evaluateAll() { return []; } })),
    /locator/);
  assert.deepEqual(current, original);
});

test('focus return resolves the replacement by identity after dismissal and paint', async () => {
  const seq = [];
  const page = { evaluate() { seq.push('paint'); } };
  const expected = { hits: 9, needsReview: false };
  const locator = { evaluate(fn) {
    assert.equal(fn, checkFocus);
    seq.push('locate');
    return expected;
  } };
  const close = () => { seq.push('close'); };
  for (const bad of [null, {}, 0, page, { ...locator, page: () => ({}) }]) {
    await assert.rejects(checkReturn(page, close, bad), TypeError);
  }
  assert.deepEqual(seq, []);
  assert.equal(await checkReturn(page, close, locator), expected);
  assert.deepEqual(seq, ['close', 'paint', 'locate']);
  await assert.rejects(checkReturn(page, close, { evaluate() { throw Error('Unexpected focus target.'); } }),
    /Unexpected focus target/);
  expected.hits = 0;
  await assert.rejects(checkReturn(page, close, locator), /covered/);
  Object.assign(expected, { pointerTransparent: true, visible: true, clipped: false, needsReview: true });
  assert.ok((await checkReturn(page, close, locator)).needsReview);
});
