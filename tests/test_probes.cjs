'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const {
  checked, checkCommit, checkIsolation, withTestPage, checkWrites, checkRace, queueWrites, checkRetry, checkUpdates, checkKeys, checkRecords, failReadAfterWrite, blockReads,
  checkFocus, checkReturn, checkBreakpoints, checkStale, checkHistory, textIssues, widthIssues, withPreview,
} = require('../skill/scripts/probes.cjs');

test('pending changes cannot redefine expectations or write during feedback and reload', async () => {
  for (const phase of ['peer', 'settled', 'reload', 'confirm-error', 'reload-view', 'no-read']) {
    const target = { seq: 2, items: ['other'] };
    let state = phase === 'no-read' ? undefined : { seq: 1, items: ['first'] };
    let submissions = 0;
    const verify = checkStale(() => state, {
      begin() {},
      peer() {
        if (phase === 'peer') target.items.length = 0;
        state = target;
      },
      async confirm() {
        ++submissions;
        if (phase === 'confirm-error') throw Error('unavailable');
      },
      target,
    }, () => structuredClone(state), (expected, when) => {
      expected.items.length = 0;
      if (when === phase) state.items.length = 0;
      return !(when === 'reload' && phase === 'reload-view');
    });
    await assert.rejects(verify, /baseline|did not settle|unavailable|Persisted state changed|Unexpected reload/);
    assert.equal(submissions, ['peer', 'no-read'].includes(phase) ? 0 : 1);
  }
});

test('a pending confirmation sees each revision, including a return to the original value', async () => {
  for (const outcome of ['safe', 'noop', 'overwrite', 'restore', 'misreport']) {
    let doc = { name: 'a', rev: 1 }, attempts = 0;
    const change = () => { if (outcome !== 'noop') doc = { name: 'b', rev: 2 }; };
    const revert = () => { doc = { name: 'a', rev: 3 }; };
    const run = () => checkStale(() => doc, {
      begin() {},
      peer: [[change, { name: 'b', rev: 2 }], [revert, { name: 'a', rev: 3 }]],
      confirm() {
        attempts++;
        if (outcome === 'overwrite') doc = null;
        if (outcome === 'restore') doc.rev = 1;
      },
    }, () => doc, () => outcome !== 'misreport');
    if (outcome === 'safe') assert.deepEqual(await run(), { name: 'a', rev: 3 });
    else await assert.rejects(run, /Peer change|Persisted|settled/);
    assert.equal(attempts, outcome === 'noop' ? 0 : 1);
  }
});

test('an old reset cannot erase a document repaired and repopulated elsewhere', async () => {
  const read = () => state;
  let state = 'broken';
  const peer = [[() => { state = []; }, []], [() => { state = ['new']; }, ['new']]];
  const run = confirm => checkStale(read, { begin() {}, peer, confirm }, read, () => true);
  assert.deepEqual(await run(() => {}), ['new']);
  state = 'broken';
  await assert.rejects(run(() => { state = []; }), /Persisted/);
});

test('stale plans reject ambiguous or unobserved steps before any gesture', async () => {
  let starts = 0;
  const act = () => { starts++; };
  for (const peer of [[], [[act, 2], [act]], [[act, 2], [act, 2]], [[act, 1]], [[null, 2]],
                      [[act, 2, 3]], new Array(1)]) {
    await assert.rejects(checkStale(() => 1, { begin: act, peer, confirm: act }, act, act));
  }
  await assert.rejects(checkStale(() => 1, {
    begin: act, peer: [[act, 2]], target: 3, confirm: act,
  }, act, act));
  assert.equal(starts, 0);
});

test('a blocked action may keep a deleted record absent', async () => {
  let state = { seq: 1 };
  const steps = [];
  const result = await checkStale(() => state, {
    begin: () => steps.push('begin'),
    peer() { state = null; },
    confirm: () => steps.push('blocked'),
    target: null,
  }, () => state, (target, phase) => {
    steps.push(phase);
    return target === null;
  });
  assert.equal(result, null);
  assert.deepEqual(steps, ['begin', 'blocked', 'settled', 'reload']);
});


test('a stale confirmation cannot silently shrink or replace the reviewed operation', async () => {
  for (const result of ['reject', 'partial', 'stale', 'erase', 'reloaded', 'fake-success']) {
    let saved = { rev: 1, rows: ['a', 'b'] }, notice = 'open';
    const target = { rev: 2, rows: ['a'] }, seen = [];
    const run = () => checkStale(() => saved, {
      begin() { seen.push('begin'); },
      peer() { seen.push('peer'); saved = structuredClone(target); },
      confirm() {
        seen.push('confirm');
        notice = result === 'fake-success' ? 'success' : 'conflict';
        if (result === 'partial') saved.rows.push('b');
        if (result === 'stale') saved.rev++;
        if (result === 'erase') saved.rows.length = 0;
      },
      target,
    }, () => result === 'reloaded' ? {} : saved, (_, stage) => {
      seen.push(stage);
      return notice === 'conflict';
    });
    if (result === 'reject') {
      assert.deepEqual(await run(), target);
      assert.deepEqual(seen, ['begin', 'peer', 'confirm', 'settled', 'reload']);
    } else {
      await assert.rejects(run, /Persisted|settled|Reloaded/);
    }
  }
});

test('pending checks preflight all callbacks and stop on unsafe or ineffective setup', async () => {
  let n = 0, calls = 0;
  const read = () => n;
  const plan = { begin: () => ++calls, peer: () => { n = 2; }, confirm: () => assert.fail('must not submit'), target: 2 };
  for (const key of Object.keys(plan)) {
    await assert.rejects(checkStale(read, { ...plan, [key]: undefined }, read, () => true), TypeError);
  }
  await assert.rejects(checkStale(read, plan, read), TypeError);
  await assert.rejects(checkStale(read, plan, null, () => true), TypeError);
  assert.equal(calls, 0);
  await assert.rejects(checkStale(read, { ...plan, peer() {} }, read, () => true), /peer/i);
  await assert.rejects(checkStale(read, { ...plan, target: 0 }, read, () => true), /peer/i);
  await assert.rejects(checkStale(read, { ...plan, begin() { n++; } }, read, () => true), /pending/i);
  await assert.rejects(checkStale(read, { ...plan, peer() { throw new Error('setup failed'); } }, read, () => true), /setup failed/);
});

test('a successful first layout cannot clear a completion-only overflow or hide a failed action', async () => {
  let size = { width: 800, height: 600 }, calls = 0;
  const p = { viewportSize: () => size, setViewportSize: s => { size = s; } };
  const clean = { evaluateAll: () => [], page: () => p };
  const after = w => {
    ++calls;
    return { ...clean, evaluateAll: () => w === 390 ? [{ index: 1, overflow: 43 }] : [] };
  };
  assert.deepEqual(await checkBreakpoints(p, [390], () => clean, { after }),
    [{ width: 390, phase: 'after', index: 1, overflow: 43 }]);
  assert.equal(calls, 3);
  assert.equal(size.width, 800);
  await assert.rejects(checkBreakpoints(p, [390], () => clean, { after: false }), TypeError);
  await assert.rejects(checkBreakpoints(p, [390], () => clean, { after: () => null }), /locator/);
  await assert.rejects(checkBreakpoints(p, [390], () => clean, { after: () => { throw Error('action failed'); } }), /action failed/);
  assert.equal(size.width, 800);
});

test('short action waits are local to the disposable page and opt in only', async () => {
  const { EventEmitter } = require('node:events');
  const events = [];
  const ctx = { newPage: () => Object.assign(new EventEmitter(), {
    setDefaultTimeout: ms => events.push(ms), close: () => events.push('close'),
  }) };
  const run = () => events.push('body');
  for (const actionTimeout of [undefined, 1200]) await withTestPage(ctx, run, { actionTimeout });
  assert.deepEqual(events, ['body', 'close', 1200, 'body', 'close']);
  for (const actionTimeout of [-1, 0, '1', 1.2, Infinity, 2 ** 31]) {
    await assert.rejects(withTestPage(ctx, run, { actionTimeout }), TypeError);
  }
  assert.equal(events.length, 5);
});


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
test('Web Lock probe orders prepared writers, checks the queue and drains after a failed action', async () => {
  const pending = [], trace = [], name = 'shared';
  let held = false, disposed = 0, now = 0;
  const locks = {
    async request(key, options, run) {
      assert.equal(key, name);
      if (options.ifAvailable) {
        if (held) return run(null);
        held = true;
        try { return await run({ name }); } finally { held = false; }
      }
      assert.equal(held, false);
      trace.push(...pending.splice(0).map(x => x.op));
      return run();
    },
    async query() { return { pending: [{ name: 'other' }, ...pending] }; },
  };
  const page = { async evaluateHandle(fn, arg) {
    const guard = await require('node:vm').runInNewContext('(' + fn.toString() + ')', {
      navigator: { locks }, performance: { now: () => now += 3000 }, setTimeout, clearTimeout, AbortSignal,
    })(arg);
    return { evaluate: (call, arg) => call(guard, arg), dispose() { disposed++; } };
  } };
  const add = op => () => {
    assert.ok(held);
    pending.push({ name, op, mode: 'exclusive' });
  };
  const edit = add('edit'), remove = add('remove');
  for (const actions of [[], [edit], [edit, null], Array(3)]) {
    await assert.rejects(queueWrites(page, name, actions), TypeError);
  }
  held = true;
  await assert.rejects(queueWrites(page, name, [edit, remove]), /idle/);
  held = false;
  await queueWrites(page, name, [edit, remove]);
  await queueWrites(page, name, [remove, edit]);
  const error = Error('incomplete action');
  await assert.rejects(queueWrites(page, name, [edit, () => { throw error; }]), e => e === error);
  await assert.rejects(queueWrites(page, name, [() => {}, edit]), /did not queue/);
  await assert.rejects(queueWrites(page, name, [() => { edit(); edit(); }, remove]), /Unexpected/);
  assert.deepEqual(trace, ['edit', 'remove', 'remove', 'edit', 'edit', 'edit', 'edit']);
  assert.deepEqual([disposed, held, pending.length], [5, false, 0]);

  // A user may dismiss a dialog or leave the view before a single write settles.
  trace.length = 0;
  for (const bad of [null, {}, 1]) await assert.rejects(queueWrites(page, name, [edit], bad), TypeError);
  await assert.rejects(queueWrites(page, name, [], () => {}), TypeError);
  await assert.rejects(queueWrites(page, name, [() => {}], () => assert.fail()), /did not queue/);
  await queueWrites(page, name, [edit], async () => {
    assert.equal(held, true);
    assert.equal(pending.length, 1);
    await Promise.resolve();
    trace.push('leave');
  });
  await assert.rejects(queueWrites(page, name, [remove], () => { throw error; }), e => e === error);
  assert.deepEqual(trace, ['leave', 'edit', 'remove']);
  assert.deepEqual([disposed, held, pending.length], [8, false, 0]);

  // Retrying an acknowledged-late edit must not report fresh success when
  // another tab queued removal first. The stored data alone looks correct.
  for (const stale of [true, false]) {
    trace.length = 0;
    const phases = [];
    const read = () => trace.includes('remove') ? [] : [2];
    const probe = checkRetry(read, remove, edit, read, (state, phase) => {
      phases.push(phase);
      assert.deepEqual(state, read());
      return !(stale && phase === 'settled');
    }, { queue: [page, name], expected: [] });
    if (stale) await assert.rejects(probe, /settled view/);
    else assert.deepEqual(await probe, []);
    assert.deepEqual(phases, stale ? ['pending', 'settled'] : ['pending', 'settled', 'reload']);
    assert.deepEqual(trace, ['remove', 'edit']);
    assert.equal(held, false);
  }

  // Only an actual beforeunload dialog on a queued writer counts. A sibling
  // frame navigation, an ordinary confirm and the final reload are distinct.
  const { EventEmitter } = require('node:events');
  const context = new EventEmitter(), writer = new EventEmitter(), main = {};
  const url = 'http://127.0.0.1:8380/';
  page.context = () => context;
  page.url = () => url;
  writer.context = () => context;
  writer.mainFrame = () => main;
  writer.url = () => url + 'write';
  let response = 'beforeunload', active = true, dismissed = 0;
  writer.evaluate = async (fn, origin) => {
    assert.equal(held, true);
    assert.equal(pending.length, 1);
    writer.emit('framenavigated', {});
    const reload = () => {
      if (response === 'cancelled') pending.length = 0;
      if (response === 'navigate') return writer.emit('framenavigated', main);
      writer.emit('dialog', {
        type: () => response === 'cancelled' ? 'beforeunload' : response,
        async dismiss() {
          if (response === 'broken') throw error;
          dismissed++;
        },
      });
    };
    return require('node:vm').runInNewContext('(' + fn.toString() + ')', {
      location: { origin: new URL(writer.url()).origin, reload },
      navigator: { userActivation: { hasBeenActive: active } },
      setTimeout: fn => fn(),
    })(origin);
  };
  const reload = () => queueWrites(page, name, [edit], { reload: writer });
  trace.length = 0;
  await reload();
  assert.equal(dismissed, 1);
  assert.equal(held, false);
  for (const [kind, reason] of [['navigate', /unprotected/i], ['confirm', /beforeunload/], ['broken', e => e === error]]) {
    response = kind;
    await assert.rejects(reload(), reason);
    assert.equal(held, false);
    assert.equal(pending.length, 0);
    assert.deepEqual(writer.eventNames(), []);
  }
  response = 'cancelled';
  await assert.rejects(reload(), /did not queue/);
  assert.equal(held, false);
  active = false;
  await assert.rejects(reload(), /activation/);
  assert.deepEqual(writer.eventNames(), []);
  assert.deepEqual(trace, Array(5).fill('edit'));
});

test('pending reload validates both tabs before queuing a save', async () => {
  const { EventEmitter } = require('node:events');
  const shared = new EventEmitter();
  const tab = (url, context = shared) => Object.assign(new EventEmitter(), {
    url: () => url, context: () => context, mainFrame() {},
    evaluate: assert.fail, evaluateHandle: assert.fail,
  });
  const here = 'http://127.0.0.1:8000/', other = 'http://127.0.0.1:8001/';
  const idle = tab(here);
  for (const reload of [idle, null, tab(other), tab(here, new EventEmitter())]) {
    await assert.rejects(queueWrites(idle, 'write', [assert.fail], { reload }), TypeError);
  }
  for (const url of ['https://example.org/', 'file:///demo', 'http://localhost.example.org/']) {
    await assert.rejects(queueWrites(tab(url), 'write', [assert.fail], { reload: tab(url) }), /loopback/);
  }
  const writer = tab(here);
  for (const steps of [[], [assert.fail, assert.fail]]) {
    await assert.rejects(queueWrites(idle, 'write', steps, { reload: writer }), TypeError);
  }
  for (const obj of [shared, writer]) {
    obj.on('dialog', assert.fail);
    await assert.rejects(queueWrites(idle, 'write', [assert.fail], { reload: writer }), /dialog/);
    obj.off('dialog', assert.fail);
  }
});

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

test('a confirmation burst fails consecutive reads only and rejects incomplete coverage', async () => {
  const page = fakePage(), s = page.localStorage;
  const original = s.getItem;
  const run = count => failReadAfterWrite(page, 'k', { first: 2 }, () => {
    assert.equal(s.getItem('k'), null);
    s.setItem('k', 'new');
    for (let i = 0; i < count; i++) {
      assert.equal(s.getItem('other'), null);
      assert.equal(page.sessionStorage.getItem('k'), null);
      assert.throws(() => s.getItem('k'), { name: 'SecurityError' });
    }
    if (count === 2) assert.equal(s.getItem('k'), 'new');
  });
  let attempts = 0;
  for (const bad of [{}, { first: -1 }, { first: 0 }, { first: 'all' }, { first: 1.5 }, { first: 1, extra: 2 }]) {
    await assert.rejects(failReadAfterWrite(page, 'k', bad, () => ++attempts), TypeError);
  }
  assert.equal(attempts, 0);
  await assert.rejects(run(1), /never reached/);
  assert.equal(s.getItem, original);
  s.removeItem('k');
  await run(2);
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
  const label = (rects, css, parentElement, text = 'private value') => ({
    css, parentElement,
    getClientRects: () => [rect(0, 0, 22)],
    getBoundingClientRect: () => rect(0, 0, 22),
    ownerDocument: {
      createRange: () => ({ selectNodeContents() {}, getClientRects: () => rects }),
      createTreeWalker(el) {
        let node = { data: text, parentElement: el };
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
  const split = [rect(2, 0), rect(2, 18)];
  const mixed = ['10', '1,200', '１２', 'a sentence', 'row 1', '1 2'].map(t => label(split, {}, null, t));
  assert.deepEqual(Array.from(measure(mixed, { allowWrap: true, keepNumbers: true }), r => r.index), [0, 1, 2]);
  assert.equal(measure(mixed, { allowWrap: true }).length, 0);
  const small = [label(split, {}, null, '１１'), label([rect(0, -2)]), label([rect(0, 0, 10, 24)]),
    label([rect(0, 0, 10, 20.5)]), label([rect(0, 0, 10, 22)], { overflowY: 'hidden' })];
  const fit = measure(small, { allowWrap: true, fit: true });
  assert.deepEqual(Array.from(fit, i => [i.index, i.split, i.overflow, i.review, i.count]), [
    [0, true, 0, undefined, undefined], [4, false, 2, undefined, undefined], [2, undefined, 4, 'vertical', 2],
  ]);
  assert.deepEqual(Array.from(measure(small, { allowWrap: true }), i => i.index), [4]);
  const amounts = ['₩1,000', '10%', '−$5.00', '1\u202f000 €', 'row 3', '4 8'].map(t => label(split, {}, null, t));
  const flags = measure(amounts, { fit: true, allowWrap: true });
  assert.deepEqual(Array.from(flags.filter(i => !i.review), i => i.index), [0, 1, 2, 3]);
  assert.equal(flags.find(i => i.review).count, 2);
  assert.equal(measure(amounts, { allowWrap: true, keepNumbers: true }).length, 0);
  const compact = ['A1', '1차', 'B-123', '10:00', 'a word', 'word 2', '1 2', 'a-b'].map(t => label(split, {}, null, t));
  assert.deepEqual(Array.from(measure(compact, { allowWrap: true, keepNumbers: true }), r => r.index), [0, 1, 2, 3]);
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

test('unconfirmed feedback is compared before retry, even if later views would be correct', async () => {
  const durable = { status: 'removed' };
  let attempts = 0;
  const read = () => durable, retry = () => ++attempts;
  const options = { pending: true };
  await assert.rejects(checkRetry(read, null, retry, read,
    (saved, phase) => phase !== 'pending' || saved.status === 'active', options), /pending view/);
  await assert.rejects(checkRetry(read, null, retry, read, snapshot => {
    durable.status = snapshot.status = 'restored'; return true;
  }, options), /changed before retry/);
  for (const bad of [{ pending: 1 }, { queue: [] }, { queue: [{}, 'k'] }, { expected: 1 }]) {
    await assert.rejects(checkRetry(read, retry, retry, read, () => true, bad), TypeError);
  }
  await assert.rejects(checkRetry(read, retry, retry, read, undefined, options), TypeError);
  assert.equal(attempts, 0);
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
      assert.equal(options.keepNumbers, true);
      assert.equal(options.fit, false);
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

test('compact controls use one measurement per width and keep review samples distinct from defects', async () => {
  let size = { width: 640, height: 480 }, calls = 0;
  const page = { viewportSize: () => size, setViewportSize: next => { size = next; } };
  const expand = () => ({ evaluateAll(measure, opts) {
    assert.equal(measure, textIssues);
    assert.deepEqual(opts, { fit: true, viewport: true, allowWrap: true, keepNumbers: true, checkTargets: true });
    calls++;
    return [{ index: 0, target: 'blocked' }, { review: 'vertical', index: 1, count: 2, overflow: 3 }];
  } });
  await assert.rejects(checkBreakpoints(page, [320], expand, { fit: 'yes' }), TypeError);
  await assert.rejects(checkBreakpoints(page, [320], expand, { viewport: 0 }), TypeError);
  const issues = await checkBreakpoints(page, [320, 320], expand, { fit: true });
  assert.equal(calls, 3);
  assert.deepEqual(issues.filter(i => !i.review).map(i => i.width), [319, 320, 321]);
  assert.deepEqual(issues.filter(i => i.review).map(i => i.count), [2, 2, 2]);
  assert.equal(size.width, 640);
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

test('review lines reflect completed assertions only, never private values or ignored findings', async () => {
  const lines = [], print = s => lines.push(s);
  await checked('sync', async () => true, print);
  for (const value of [false, null, undefined, [], { ok: true }, 'secret']) {
    await assert.rejects(checked('focus', () => value, print), /explicit true/);
  }
  const actual = Error('private');
  await assert.rejects(checked('scale', () => { throw actual; }, print), err => err === actual);
  for (const k of ['unknown', 'scale\ninjected', 'constructor']) {
    await assert.rejects(checked(k, () => true, print), TypeError);
  }
  assert.deepEqual(lines, ['nexus-check sync 1 passed', ...Array(6).fill('nexus-check focus 1 failed'),
    'nexus-check scale 1 failed']);
});

test('an invalid later entry cannot erase intact peers or mutate the independent expectation', async () => {
  const sibling = { key: 3, amount: 6 }, damaged = { key: 5, items: [{ amount: 2 }, null] };
  const sample = [damaged, sibling];
  const valid = rows => rows.filter(r => !r.items?.includes(null));
  await checkIsolation(sample, [sibling], valid);
  await assert.rejects(checkIsolation(sample, [sibling], () => []), /unaffected/);
  await assert.rejects(checkIsolation(sample, [sibling], rows => rows), /unaffected/);
  await assert.rejects(checkIsolation(sample, [sibling], rows => {
    rows[1].amount = 0;
    return [rows[1]];
  }), /unaffected/);
  assert.equal(sibling.amount, 6);
  for (const [bad, good] of [[[], []], [[damaged], []], [sample, sample], [sample, [null]]]) {
    await assert.rejects(checkIsolation(bad, good, valid), TypeError);
  }
});

test('damaged history beside a valid peer checks rendered, durable and reloaded projections independently', async () => {
  const peers = [{ id: 'good' }];
  const mixed = [{ id: 'bad', history: [{ to: [{ toString: 'invalid' }] }] }, ...peers];
  const clean = { visible: peers, stored: peers, reloaded: peers };
  assert.equal(await checkIsolation(mixed, peers, () => clean), true);
  for (const phase of Object.keys(clean)) {
    for (const broken of [[], mixed, undefined, [{ id: 'other' }]]) {
      await assert.rejects(checkIsolation(mixed, peers, () => ({ ...clean, [phase]: broken })),
        e => e.message.includes(phase) && !e.message.includes('invalid'));
    }
  }
});
test('first page error interrupts a stalled selector and closes only its disposable page', async () => {
  const { EventEmitter } = require('node:events');
  let closes = 0, rejectWait;
  class Page extends EventEmitter {
    async close() { closes++; rejectWait?.(new Error('closed')); }
  }
  const made = [];
  const context = { newPage: async () => { const p = new Page(); made.push(p); return p; } };
  const error = Error('first error');
  await assert.rejects(withTestPage(context, async p => {
    p.emit('pageerror', error);
    return new Promise((_, reject) => { rejectWait = reject; });
  }), e => e === error);
  assert.equal(closes, 1);
  assert.equal(made[0].listenerCount('pageerror'), 0);
  await assert.rejects(withTestPage(context, p => { p.emit('pageerror', error); return 3; }), e => e === error);
  await assert.rejects(withTestPage(context, () => { throw error; }), e => e === error);
  assert.equal(await withTestPage(context, () => 123), 123);
  assert.equal(closes, 4);
  assert.ok(made.every(p => p.listenerCount('pageerror') === 0));
  await assert.rejects(withTestPage(context, null), TypeError);
  assert.equal(made.length, 4);
});

test('breakpoint labels distinguish real intercepts from off-screen risks without clicking', () => {
  const measure = require('node:vm').runInNewContext('(' + textIssues.toString() + ')', {
    NodeFilter: { SHOW_TEXT: 4 },
    getComputedStyle: el => ({ visibility: 'visible', overflowX: 'visible', overflowY: 'visible', ...el.css }),
  });
  const box = (left, top) => ({ left, top, width: 20, height: 20, right: left + 20, bottom: top + 20 });
  const doc = {
    defaultView: { innerWidth: 500, innerHeight: 300 },
    createRange() {
      let r;
      return { selectNodeContents(n) { r = n.parentElement.getBoundingClientRect(); }, getClientRects() { return [r]; } };
    },
    createTreeWalker(el) {
      let node = { data: el.label ?? 'do not disclose', parentElement: el };
      return { nextNode() { const result = node; node = null; return result; } };
    },
    elementFromPoint(x, y) {
      assert.ok(y < 300 && x < 500);
      return x < 60 ? b : x < 100 ? child : null;
    },
  };
  const control = (x, y, disabled = false) => ({
    ownerDocument: doc, getBoundingClientRect: () => box(x, y), getClientRects: () => [box(x, y)],
    matches: () => disabled, closest(selector) { return selector.includes('button') ? this : disabled ? this : null; },
    contains(node) { return node === this || node?.parentElement === this; }, getRootNode() { return doc; },
  });
  const a = control(30, 0), b = control(31, 0), c = control(80, 0);
  const child = { ...c, parentElement: c, closest: selector => c.closest(selector) };
  const d = control(40, 900), e = control(45, 900), disabled = control(40, 900, true);
  const hidden = control(95, 900);
  hidden.css = { opacity: '0' };
  const many = [a, b, c, child, d, e, disabled, hidden, control(95, 900), control(115, 900)];
  const issues = measure(many);
  assert.deepEqual(Array.from(issues, i => [i.index, i.target]).sort(),
    [[0, 'intercepted'], [4, 'overlap'], [5, 'overlap']]);
  assert.doesNotMatch(JSON.stringify(issues), /disclose/);
  assert.equal(measure(many, { checkTargets: false }).length, 0);
  assert.equal(measure([c, child, child]).length, 0);
  // A non-interactive sibling can intercept one side of a text field while the centre passes.
  const field = Object.assign(control(150, 10), { localName: 'input', type: 'search' });
  const label = { closest: () => null, textContent: 'do not disclose' };
  for (const left of [true, false]) {
    doc.elementFromPoint = x => (left ? x < 155 : x > 165) ? label : field;
    const result = measure([field], { fit: true });
    assert.deepEqual(Array.from(result, i => [i.review, i.index]), [['edge', 0]]);
    assert.doesNotMatch(JSON.stringify(result), /disclose/);
    assert.equal(measure([field], { fit: true, checkTargets: false }).length, 0);
    assert.equal(measure([field]).length, 0);
  }
  const caption = { control: field };
  const labelChild = { closest: selector => selector === 'label' ? caption : null };
  doc.elementFromPoint = x => x < 155 ? labelChild : field;
  assert.equal(measure([field], { fit: true }).length, 0);
  caption.control = null;
  assert.equal(measure([field], { fit: true })[0].review, 'edge');
  doc.elementFromPoint = () => field;
  assert.equal(measure([field], { fit: true }).length, 0);
  // Both centres receive the right click, but a neighbour takes part of each edge.
  const left = control(120, 20), middle = control(134, 20), right = control(148, 20);
  const stack = [left, middle, right];
  let hitCount = 0;
  doc.elementFromPoint = x => { hitCount++; return x < 134 ? left : x < 148 ? middle : right; };
  const flags = measure(stack, { fit: true });
  assert.deepEqual(Array.from(flags, i => [i.review, i.index, i.peer, i.count]), [['edge', 0, 1, 2]]);
  assert.equal(hitCount, 5);
  assert.equal(measure(stack).length, 0);
  assert.equal(measure(stack, { fit: true, checkTargets: false }).length, 0);
  assert.equal(measure([left, control(134, 20, true)], { fit: true }).length, 0);
  const border = control(139, 20);
  doc.elementFromPoint = x => x < 139 ? left : border;
  assert.equal(measure([left, border], { fit: true }).length, 0);
  doc.elementFromPoint = x => x === 137 ? null : x < 134 ? left : middle;
  assert.equal(measure([left, middle], { fit: true }).length, 0);
  // DOM order need not match stacking order. Handle a vertical intersection too.
  const lower = control(120, 34);
  doc.elementFromPoint = (_, y) => y <= 40 ? left : lower;
  const vertical = measure([left, lower], { fit: true });
  assert.deepEqual(Array.from(vertical, i => [i.review, i.index, i.peer]), [['edge', 1, 0]]);
  assert.doesNotMatch(JSON.stringify(flags), /disclose/);
  // An overflowing page on mobile can expand innerWidth past the layout
  // viewport. The number and its click target may still fit each other.
  doc.documentElement = { clientWidth: 390 };
  const digit = control(390, 0);
  digit.label = '10';
  const oldHit = doc.elementFromPoint;
  doc.elementFromPoint = () => digit;
  const edge = measure([digit], { fit: true });
  assert.deepEqual(Array.from(edge, i => [i.index, i.viewport, i.overflow]), [[0, 20, 20]]);
  assert.equal(measure([digit], { fit: true, viewport: false }).length, 0);
  assert.equal(measure([digit]).length, 0);
  assert.equal(measure([control(370.5, 0)], { fit: true, checkTargets: false }).length, 0);
  assert.equal(measure([control(-2, 0)], { fit: true, checkTargets: false })[0].viewport, 2);
  // The measured button can fit even when an unselected sibling widens the page.
  doc.documentElement.scrollWidth = 551;
  const local = control(56, 0);
  const fit = { fit: true, checkTargets: false };
  const pageOnly = measure([local], fit);
  assert.deepEqual(Array.from(pageOnly, i => [i.page, i.index, i.viewport]), [[true, null, 161]]);
  assert.equal(measure([digit], fit).length, 1);
  // A scrollable control and a page-wide overflow can coexist. Keep one
  // independent page measurement without duplicating every control issue.
  const combined = measure([digit, control(-2, 0)], fit);
  assert.deepEqual(Array.from(combined, i => [i.index, i.viewport, i.pageOverflow]),
    [[0, 20, 161], [1, 2, undefined]]);
  assert.equal(measure([digit], { ...fit, viewport: false }).length, 0);
  assert.equal(measure([local], { ...fit, viewport: false }).length, 0);
  doc.documentElement.scrollWidth = 390;
  assert.equal(measure([local], fit).length, 0);
  doc.elementFromPoint = oldHit;
  const masked = control(110, 0);
  const overlay = { closest: () => null };
  doc.elementFromPoint = () => overlay;
  assert.equal(measure([masked]).length, 0);
  assert.equal(measure([masked], { fit: true })[0].target, 'blocked');
  assert.equal(measure([masked], { fit: true, checkTargets: false }).length, 0);
  doc.createTreeWalker = () => ({ nextNode: () => null });
  masked.checkVisibility = () => true;
  assert.equal(measure([masked], { fit: true })[0].target, 'blocked');
  masked.checkVisibility = () => false;
  assert.throws(() => measure([masked], { fit: true }), /No visible/);
});

test('peer projections check notices, dialogs and unrelated state separately before and after reload', async () => {
  const view = { list: [1], notice: null, dialog: false, peer: 'keep' };
  let stored = 0, reloaded = false;
  const run = (observe, after = view, act = () => { stored = 1; }) =>
    checkUpdates(() => stored, [[act, 1, view, after]], observe, () => { reloaded = true; return 1; });
  for (const change of [{ notice: 'private stale value' }, { dialog: true }, { peer: null }, { list: [] }]) {
    await assert.rejects(run(() => ({ ...view, ...change })), error =>
      /settled/.test(error.message) && !/private/.test(error.message));
    assert.equal(reloaded, false);
  }
  await assert.rejects(run((s, i, phase) => phase === 'settled' ? view : { ...view, dialog: true }), /reload/);
  const reset = { ...view, peer: 'reloaded' };
  assert.equal(await run((s, i, phase) => phase === 'settled' ? view : reset, reset), 1);
  await assert.rejects(run(() => true), /settled/);
  const frozen = structuredClone(view);
  const plan = [[() => { stored = 2; frozen.list.push(2); }, 2, frozen],
    [() => { stored = 3; }, 3, { ...view, list: [3] }]];
  assert.equal(await checkUpdates(() => stored, plan, (s, i) => i ? { ...view, list: [3] } : view, () => 3), 3);
  assert.equal(await checkUpdates(() => stored, [[() => {}, 3, view]], () => view, () => 3), 3);
});

test('peer projection plans never accept invalid expectations or postpone validation until after a write', async () => {
  let writes = 0;
  const change = () => ++writes;
  for (const bad of [null, [], {}, true, undefined, { notice: undefined }, { dialog: () => false }]) {
    for (const plan of [[[change, 1], [change, 2, bad]], [[change, 1, { list: [] }, bad]]]) {
      await assert.rejects(checkUpdates(() => 0, plan, () => true, () => 0));
    }
  }
  await assert.rejects(checkUpdates(() => 0, [[change, 1, { ok: 1 }, { ok: 2 }], [change, 2]],
    () => true, () => 0), TypeError);
  assert.equal(writes, 0);
});

test('a retry with a changed payload must not report success for the old result', async () => {
  const original = { id: 'a', data: 2 };
  const read = () => [original];
  for (const [data, reply, pass] of [[2, 'replayed', true], [3, 'conflict', true], [3, 'replayed', false]]) {
    const run = checkWrites(read, [() => reply], (before, [status]) => {
      assert.equal(status, before[0].data === data ? 'replayed' : 'conflict');
      return before;
    }, read);
    if (pass) assert.deepEqual(await run, read());
    else await assert.rejects(run, assert.AssertionError);
  }
});

test('a missing key after confirmation requires conflict feedback and no implicit restore', async () => {
  for (const response of ['conflict', 'success', 'restore', 'exception']) {
    let stored = { value: 7 }, notice;
    const read = () => stored;
    const run = checkStale(read, {
      begin() {}, peer() { stored = null; }, target: null,
      confirm() {
        if (response === 'exception') throw new Error('empty store');
        if (response === 'restore') stored = { value: 7 };
        notice = response;
      },
    }, read, () => notice === 'conflict');
    if (response === 'conflict') assert.equal(await run, null);
    else await assert.rejects(run, /empty store|Persisted state|settled/);
  }
});

test('history compares a known first revision and never mutates evidence during validation', () => {
  const initial = { units: 2 }, current = { units: 4 };
  const steps = [{ at: 10, from: { ...initial }, to: { ...current } }];
  const check = (events, first, valid = () => true) =>
    checkHistory(events, current, valid, { initial: first });
  assert.equal(check(steps, initial), true);
  assert.equal(check([], current), true);
  assert.throws(() => check([], initial));
  assert.throws(() => check(steps, current));
  assert.throws(() => check([,], initial));
  const normalize = row => { row.units = 4; return true; };
  assert.equal(check(steps, initial, normalize), true);
  assert.deepEqual(steps[0].from, initial);
  assert.throws(() => check([{ at: 10, from: initial, to: initial }], initial, normalize));
  assert.deepEqual(initial, { units: 2 });
});

test('history validates both sides of every link, boundaries and recomputed values', () => {
  const price = { a: 10, b: 15, c: 15 };
  const a = { keys: ['a'], amount: 10 }, b = { keys: ['b'], amount: 15 }, c = { keys: ['c'], amount: 15 };
  const valid = s => new Set(s.keys).size === s.keys.length &&
    s.amount === s.keys.reduce((sum, key) => sum + price[key], 0);
  const good = [{ from: a, to: b, at: 2 }, { from: b, to: c, at: 3 }];
  const check = (history, current = c, start = 1, end = 4) =>
    checkHistory(history, current, valid, { start, end });
  assert.equal(check(good), true);
  assert.equal(check([], c, 1, 1), true);
  assert.equal(check([{ ...good[0], at: 3 }, good[1]], c, 3, 3), true);
  for (const broken of [
    [{ ...good[0], from: { keys: ['a'], amount: 12 } }, good[1]],
    [{ ...good[0], from: { keys: ['a', 'a'], amount: 20 } }, good[1]],
    [good[0], { ...good[1], from: c }],
    [{ ...good[0], at: 4 }, good[1]],
    [{ ...good[0], at: NaN }, good[1]],
    [good[0], { ...good[1], at: '3' }],
  ]) assert.throws(() => check(broken));
  assert.throws(() => check(good, b));
  assert.throws(() => check(good, c, 3));
  assert.throws(() => check(good, c, 0, 2));
  assert.throws(() => check([], c, 4, 3));
  assert.throws(() => check([], { keys: ['a'], amount: 0 }));
  assert.throws(() => checkHistory(good, c, async () => true));
  assert.throws(() => checkHistory([{}], c, () => true));
});

test('history rules see each predecessor and catch invalid prior claims, order, no-ops and disconnected links', () => {
  const log = [{ id: 1, at: 3, from: 'u', to: 'v' }, { id: 2, at: 4, from: 'v', to: 'w' }];
  const check = rows => checkRecords(rows, r => [r.id], (r, i, previous) =>
    r.from !== 'blocked' && r.from !== r.to && (i === 0 ? previous === undefined
      : previous?.to === r.from && previous.at <= r.at));
  assert.equal(check(log), 2);
  for (const change of [{ from: 'blocked' }, { at: 5 }, { to: 'u' }, { to: 'z' }]) {
    assert.throws(() => check([{ ...log[0], ...change }, log[1]]), /Invalid record/);
  }
});


test('commit faults distinguish rejection from lost confirmation for each change and deletion', async () => {
  for (const fail of ['write', 1, { first: 2 }, 'all']) {
    for (const target of ['new', null]) {
      for (const wrong of [false, true]) {
        const page = fakePage(), s = page.localStorage, phases = [];
        const old = [s.getItem, s.setItem, s.removeItem];
        s.setItem('doc', 'old');
        let calls = 0, failures = 0;
        const read = () => s.getItem('doc');
        const run = () => checkCommit(page, 'doc', {
          fail, read, reload: read, ...(fail === 'write' ? {} : { target }),
          act() {
            calls++;
            assert.equal(read(), 'old');
            s.setItem('other', 'ok');
            page.sessionStorage.setItem('doc', 'ok');
            try {
              if (target === null) s.removeItem('doc');
              else s.setItem('doc', target);
              assert.notEqual(fail, 'write');
            } catch (error) {
              assert.equal(fail, 'write');
              assert.equal(error.name, 'QuotaExceededError');
              assert.equal(read(), 'old');
              return;
            }
            for (let i = 0; i < 3; i++) {
              try { assert.equal(read(), target); }
              catch (err) { assert.equal(err.name, 'SecurityError'); failures++; }
            }
          },
          view(value, phase) {
            phases.push(phase);
            assert.equal(value, fail === 'write' ? 'old' : target);
            return !wrong || phase !== 'settled';
          },
        });
        if (wrong) await assert.rejects(run(), /settled view/);
        else assert.equal(await run(), fail === 'write' ? 'old' : target);
        assert.deepEqual(phases, wrong ? ['settled'] : ['settled', 'reload']);
        assert.deepEqual([s.getItem, s.setItem, s.removeItem], old);
        assert.equal(calls, 1);
        assert.equal(failures, fail === 'write' ? 0 : fail === 'all' ? 3 : fail === 1 ? 1 : 2);
        assert.equal(s.getItem('other'), 'ok');
        assert.equal(page.sessionStorage.getItem('doc'), 'ok');
      }
    }
  }
});

test('commit comparisons freeze expectations and reject missing coverage without a second action', async () => {
  const page = fakePage(), s = page.localStorage, read = () => s.getItem('key');
  let calls = 0;
  const plan = { read, act: () => { calls++; }, view: () => true, reload: read, target: 'new' };
  for (const bad of [{ view: null }, { act: undefined }, { reload: null }, { target: undefined },
                     { fail: 'write' }, { fail: 0 }, { fail: 'other' }, { read: () => undefined }]) {
    await assert.rejects(checkCommit(page, 'key', { ...plan, ...bad }));
  }
  assert.equal(calls, 0);
  await assert.rejects(checkCommit(page, 'key', plan), /read was never reached/);
  await assert.rejects(checkCommit(page, 'key', { ...plan, fail: 'write', target: undefined }), /write was never reached/);
  assert.equal(calls, 2);
  const original = s.setItem;
  await assert.rejects(checkCommit(page, 'key', { ...plan, fail: 'write', target: undefined, act() {
    assert.throws(() => s.setItem('key', 'x'));
    throw new Error('early error');
  } }), /early error/);
  assert.equal(s.setItem, original);
  const target = { key: 'new' };
  await assert.rejects(checkCommit(page, 'key', { ...plan, target, read: () => ({ key: read() }), act() {
    target.key = 'wrong';
    s.setItem('key', 'wrong');
    assert.throws(read);
  } }), /Persisted state/);
});

test('isolated assertions all run once, keep independent errors and never log test data', async () => {
  const logs = [], trace = [], put = s => logs.push(s);
  const action = x => () => { trace.push(x); return x; };
  for (const invalid of [[], [action(1), null], new Array(1)]) {
    await assert.rejects(checked('sync', invalid, put), TypeError);
  }
  assert.deepEqual(trace, []);
  const error = new Error('private reply');
  await assert.rejects(checked('sync', [action(false), action(true), () => { throw error; }, action(true)], put),
    e => e instanceof AggregateError && e.errors.length === 2 && e.errors[1] === error);
  assert.deepEqual(trace, [false, true, true]);
  assert.deepEqual(logs, ['nexus-check sync 2 passed', 'nexus-check sync 2 failed']);
  await checked('history', [() => true, async () => true], put);
  assert.equal(logs.at(-1), 'nexus-check history 2 passed');
});

test('history can disallow no-op revisions and isolate same-length corruption with an identical prefix', async () => {
  const state = { ids: ['a'], cost: 7 };
  const change = [{ at: 1, from: state, to: structuredClone(state) }];
  assert.equal(checkHistory(change, state, () => true), true);
  assert.throws(() => checkHistory(change, state, () => true, { distinct: true }), /history/);
  assert.throws(() => checkHistory([], state, () => true, { distinct: 1 }), TypeError);
  const next = { ...state, ids: ['b'] };
  assert.equal(checkHistory([{ ...change[0], to: next }], next, () => true, { distinct: true }), true);
  const peers = [state], mixed = [{ history: [null] }, state];
  const original = 'same'.repeat(40) + 'a', replaced = original.slice(0, -1) + 'b';
  const result = { visible: peers, stored: peers, reloaded: peers, retained: original };
  assert.equal(await checkIsolation(mixed, peers, () => result, { retained: original }), true);
  for (const wrong of [peers, { ...result, retained: replaced }, { ...result, retained: undefined }]) {
    await assert.rejects(checkIsolation(mixed, peers, () => wrong, { retained: original }),
      e => /retained/.test(e.message) && !e.message.includes('same'));
  }
  const expected = { text: original };
  await assert.rejects(checkIsolation(mixed, peers, () => {
    expected.text = replaced;
    return { ...result, retained: expected };
  }, { retained: expected }), /retained/);
});


test('sample explicit viewports once alongside CSS neighbors and restore the original on an extra failure', async () => {
  const original = { width: 910, height: 700 };
  let current = original;
  const page = {
    viewportSize: () => current, setViewportSize(size) { current = size; },
    evaluate: async () => [640],
  };
  const measured = [];
  const read = width => {
    measured.push(width);
    assert.equal(current.width, width);
    return { evaluateAll: () => width === 350 ? [{ index: 0, split: true }] : [] };
  };
  const found = await checkBreakpoints(page, 'auto', read, { fit: true, extraWidths: [350, 639, 350, 910] });
  assert.deepEqual(found, [{ width: 350, index: 0, split: true }]);
  assert.deepEqual(measured, [639, 640, 641, 350, 910]);
  assert.deepEqual(current, original);
  for (const extraWidths of [[0], [640, -1], ['320'], [3.5], [Infinity], null, true, Array(1)]) {
    await assert.rejects(checkBreakpoints(page, [640], read, { extraWidths }), /width/i);
  }
  assert.equal(measured.length, 5);
  const boom = width => {
    if (width === 350) throw new Error('explicit viewport failed');
    return read(width);
  };
  await assert.rejects(checkBreakpoints(page, [640], boom, { extraWidths: [350] }), /viewport failed/);
  assert.deepEqual(current, original);
});


test('auto breakpoints use screen widths from loaded styles and measure both states at each neighbor', async () => {
  const media = mediaText => ({ type: 4, media: { mediaText }, cssRules: [] });
  const shared = { cssRules: [media('(width >= 600px)'), media('(max-width: 40em)')] };
  const sheets = [{ cssRules: [
    media('print and (max-width: 730px)'), media('(max-height: 333px)'),
    media('(min-device-width: 1200px)'), media('(prefers-reduced-motion: reduce)'),
    { cssRules: [media('screen and (601px < width <= 641px) and (height < 800px)')] },
    { type: 3, styleSheet: shared }, { type: 3, styleSheet: shared },
  ] }, { disabled: true, cssRules: [media('(width > 300px)')] }];
  const adopted = [{ cssRules: [media('(max-width: 20rem)'), media('(min-width: 321.5px)')] }];
  const trace = [], original = { width: 900, height: 680 };
  let current = original, scans = 0;
  const page = {
    viewportSize: () => current, setViewportSize(size) { current = size; },
    evaluate(fn) {
      scans++;
      return require('node:vm').runInNewContext('(' + fn.toString() + ')()', {
        document: { styleSheets: sheets, adoptedStyleSheets: adopted },
        innerWidth: original.width,
        matchMedia(q) { return { matches: parseFloat(q.split(':')[1]) * 18 <= original.width }; },
      });
    },
  };
  const get = phase => width => {
    assert.equal(width, current.width);
    trace.push([width, phase]);
    return { evaluateAll: () => width === 601 && phase === 'after' ? [{ index: 1, split: true }] : [] };
  };
  const issues = await checkBreakpoints(page, 'auto', get('before'), { fit: true, after: get('after') });
  assert.deepEqual(issues, [{ width: 601, phase: 'after', index: 1, split: true }]);
  // Browser's initial 18px font controls media queries, not the enlarged document text.
  const widths = [320,321,322,323,359,360,361,599,600,601,602,640,641,642,719,720,721];
  assert.deepEqual(trace, widths.flatMap(w => [[w, 'before'], [w, 'after']]));
  assert.equal(scans, 1);
  assert.equal(current.width, original.width);
  sheets.length = adopted.length = trace.length = 0;
  await assert.rejects(checkBreakpoints(page, 'auto', get('before')), /width/i);
  sheets.push({ cssRules: Array.from({ length: 20 }, (_, i) => media('(max-width: ' + (300 + 15*i) + 'px)')) });
  await assert.rejects(checkBreakpoints(page, 'auto', get('before')), /width/i);
  sheets.splice(0, 1, { cssRules: [media('(min-width: 90000px)')] });
  await assert.rejects(checkBreakpoints(page, 'auto', get('before')), /width/i);
  sheets.splice(0, 1, { get cssRules() { throw Error('unreadable'); } });
  await assert.rejects(checkBreakpoints(page, 'auto', get('before')), /readable|width/i);
  assert.deepEqual(trace, []);
  await checkBreakpoints(page, [600], get('before'));
  assert.equal(trace.length, 3);
});

test('fit flags generated labels over text for inspection without exposing text or treating decorations as defects', () => {
  const vm = require('node:vm');
  const measure = vm.runInNewContext('(' + textIssues.toString() + ')', {
    NodeFilter: { SHOW_TEXT: 4 },
    getComputedStyle(node, which) {
      return { visibility: 'visible', opacity: '1', display: 'block', transform: 'none', overflowX: 'visible',
        overflowY: 'visible', position: 'static', ...(!which ? node.css : which === '::after' ? node.after : {}) };
    },
  });
  const box = (left, top, width, height) => ({ left, top, width, height, right:left+width, bottom:top+height });
  const doc = {
    createRange: () => ({ selectNodeContents() {}, getClientRects: () => [box(6, 7, 15, 17)] }),
    createTreeWalker(el) {
      let node = { data: '10', parentElement: el };
      return { nextNode() { const next = node; node = null; return next; } };
    },
  };
  const make = (extra = {}) => {
    const node = { ownerDocument: doc, matches: () => true, closest: () => null, children: [],
      getBoundingClientRect: () => box(0, 0, 30, 30), getClientRects: () => [box(0, 0, 30, 30)],
      css: { position: 'relative', borderLeftWidth: '2px', borderTopWidth: '2px' } };
    node.children.push({ offsetParent: node, parentElement: node,
      after: { position: 'absolute', left: '5px', top: '1px', width: '17px', height: '17px', content: '"private"', ...extra } });
    return node;
  };
  const sample = [make(), make({ content: 'none' }), make({ content: '""' }), make({ left: '21px' }),
    make({ top: '26px' }), make({ opacity: '0' }), make({ display: 'none' }), make({ visibility: 'hidden' }),
    make({ position: 'static' }), make({ content: 'url("icon")' }), make({ width: '0px' })];
  const issues = measure(sample, { fit: true, checkTargets: false });
  assert.deepEqual(Array.from(issues, i => [i.index, i.review]), [[0,'overlay']]);
  assert.doesNotMatch(JSON.stringify(issues), /private/);
  assert.equal(measure(sample, { checkTargets: false }).length, 0);
});

test('fit notices click-through status over any line of a control without claiming a blocked click', () => {
  const measure = require('node:vm').runInNewContext('(' + textIssues.toString() + ')', {
    NodeFilter: { SHOW_TEXT: 4 },
    getComputedStyle: (n, pseudo) => ({ visibility: 'visible', opacity: '1', display: 'block',
      transform: 'none', overflowX: 'visible', overflowY: 'visible', position: 'static', ...(!pseudo && n.css) }),
  });
  const box = top => ({ top, left: 5, bottom: top + 10, right: 45, width: 40, height: 10 });
  let queries = 0, current;
  const doc = {
    createRange: () => ({ selectNodeContents() {}, getClientRects: () => [box(0), box(12)] }),
    createTreeWalker(el) {
      let node = { data: 'private label', parentElement: el };
      return { nextNode() { const n = node; node = null; return n; } };
    },
    querySelectorAll(q) { queries++; assert.match(q, /status/); return current; },
    defaultView: { innerWidth: 120, innerHeight: 200 },
  };
  const link = { children: [], ownerDocument: doc, getRootNode: () => doc,
    getClientRects: () => [box(0)], getBoundingClientRect: () => ({ ...box(0), height: 22, bottom: 22 }),
    matches: () => true, closest: q => q.includes('a[href]') ? link : null, contains: el => el === link };
  doc.elementFromPoint = () => link;
  const notice = { textContent: 'private alert', css: { position: 'fixed', pointerEvents: 'none' },
    getBoundingClientRect: () => box(12), checkVisibility: () => true, contains: () => false, closest: () => null };
  current = [notice, notice];
  const probe = (fit = true) => JSON.parse(JSON.stringify(measure([link], { fit, allowWrap: true })));
  assert.deepEqual(probe(false), []);
  assert.equal(queries, 0);
  assert.deepEqual(probe(), [{ index: 0, review: 'overlay' }]);
  assert.equal(queries, 1);
  for (const extra of [{ checkVisibility: () => false }, { textContent: ' ' }, { contains: () => true },
    { getBoundingClientRect: () => box(23) }, ...[{ visibility: 'hidden' }, { opacity: '0' }, { display: 'none' },
      { position: 'static' }, { zIndex: '-1' }, { pointerEvents: 'auto' }].map(css => ({ css: { ...notice.css, ...css } }))]) {
    current = [{ ...notice, ...extra }];
    assert.deepEqual(probe(), []);
  }
  current = [notice];
  const closest = link.closest;
  link.closest = q => q.includes(':modal') ? {} : closest(q);
  assert.deepEqual(probe(), []);
});

test('history keys catch reused revisions with different effects without confusing entity IDs', () => {
  const rows = [
    { id: 'entity', operation: 'v1', at: 1, from: { value: 2 }, to: { value: 3 } },
    { id: 'entity', operation: 'v2', at: 1, from: { value: 3 }, to: { value: 4 } },
  ];
  const keyOf = step => step.operation;
  const check = (events, opts) => checkHistory(events, { value: 4 }, row => row.value > 0, opts);
  assert.equal(check(rows, { keyOf }), true);
  const same = [rows[0], { ...rows[1], operation: 'v1' }];
  assert.equal(check(same, {}), true);
  assert.throws(() => check(same, { keyOf }), e => /index 1/.test(e.message) && !e.message.includes('v1'));
  for (const invalid of [null, undefined, ' ', {}, 1.2]) {
    assert.throws(() => check([{ ...rows[0], operation: invalid }, rows[1]], { keyOf }));
  }
  assert.throws(() => check(rows, { keyOf: 'operation' }), TypeError);
  const saved = structuredClone(rows);
  assert.equal(check(rows, { keyOf(step) { step.from.value = -1; return step.operation; } }), true);
  assert.deepEqual(rows, saved);
});

test('retry distinguishes a saved change from a later peer change or removal in feedback', async () => {
  for (const peer of [{ value: 'next' }, null]) {
    for (const wrong of [false, true]) {
      const first = { value: 'own' };
      let state = first;
      const phases = [];
      const view = (current, phase, committed) => {
        assert.deepEqual(committed, first);
        assert.deepEqual(current, phase === 'pending' ? first : peer);
        assert.notEqual(committed, current);
        // Neither a broken UI check nor a later revision may alter the independent reference.
        committed.value = 'mutated';
        phases.push(phase);
        const notice = wrong ? peer?.value : first.value;
        return phase !== 'settled' || notice === first.value;
      };
      const check = checkRetry(() => state, () => { state = peer; }, () => {}, () => state, view, { pending: true });
      if (wrong) await assert.rejects(check, /settled/);
      else assert.deepEqual(await check, peer);
      assert.deepEqual(phases, wrong ? ['pending', 'settled'] : ['pending', 'settled', 'reload']);
      assert.equal(first.value, 'own');
    }
  }
});

function preparedPair(times = [9, 9]) {
  const rows = [], clean = [], pressed = [], focused = [];
  const controls = times.map((time, i) => {
    const page = { keyboard: { async press(key) {
      assert.equal(key, 'Enter');
      assert.equal(focused.length, 2);
      pressed.push(i);
      await Promise.resolve();
      assert.equal(pressed.length, 2);
      rows.push(i);
    } } };
    return {
      page: () => page,
      async focus() { focused.push(i); },
      async evaluateHandle() {
        return {
          async evaluate(fn) { return fn({ ready: () => true, stop: () => time }); },
          async dispose() { clean.push(i); },
        };
      },
    };
  });
  const config = { read: () => [...rows], target: [0, 1], settle: () => true, reload: () => [...rows] };
  return { controls, config, clean, pressed, rows };
}

test('checkRace pairs actual submissions and checks durable state after both settle and reload', async () => {
  const { controls, config, clean } = preparedPair();
  const lines = [];
  await checked('sync', () => checkRace(controls, config), line => lines.push(line));
  assert.deepEqual(lines, ['nexus-check sync 1 passed']);
  assert.deepEqual(clean.sort(), [0, 1]);

  for (const times of [[10, 150], [9, null], [null, null], [NaN, NaN]]) {
    const x = preparedPair(times);
    const log = [];
    await assert.rejects(checked('sync', () => checkRace(x.controls, x.config), line => log.push(line)), /timing|dispatch|race/i);
    assert.deepEqual(log, ['nexus-check sync 1 failed']);
    assert.deepEqual(x.clean.sort(), [0, 1]);
  }
  const close = preparedPair([11, 9]);
  assert.equal(await checkRace(close.controls, { ...close.config, maxGap: 2 }), true);
});

test('checkRace fails on lost writes, missing acknowledgement, or a stale restart', async () => {
  for (const fail of ['loss', 'view', 'reload', 'drift']) {
    const { controls, config, clean, rows } = preparedPair();
    if (fail === 'loss') config.settle = () => { rows.pop(); return true; };
    if (fail === 'view') config.settle = () => undefined;
    if (fail === 'reload') config.reload = () => [1];
    if (fail === 'drift') config.reload = () => { rows.pop(); return [0, 1]; };
    await assert.rejects(checkRace(controls, config), /state|acknowledg|settle/i);
    assert.deepEqual(clean.sort(), [0, 1]);
  }
});

test('checkRace never submits after failed setup or retries an ambiguous press', async () => {
  const x = preparedPair();
  for (const patch of [{ target: undefined }, { maxGap: -1 }, { maxGap: Infinity }, { settle: null }, { reload: false }]) {
    await assert.rejects(checkRace(x.controls, { ...x.config, ...patch }), TypeError);
  }
  await assert.rejects(checkRace([x.controls[0], x.controls[0]], x.config), TypeError);
  await assert.rejects(checkRace(x.controls.slice(0, 1), x.config), TypeError);
  assert.deepEqual(x.pressed, []);
  x.controls[1].evaluateHandle = () => { throw Error('not prepared'); };
  await assert.rejects(checkRace(x.controls, x.config), /not prepared/);
  assert.deepEqual(x.pressed, []);
  assert.deepEqual(x.clean, [0]);
  const y = preparedPair();
  y.controls[1].page().keyboard.press = async () => { y.pressed.push(1); throw Error('closed tab'); };
  await assert.rejects(checkRace(y.controls, y.config), /closed tab/);
  assert.deepEqual(y.pressed, [0, 1]);
  assert.deepEqual(y.clean.sort(), [0, 1]);
});

test('checkRace rejects an identical baseline, a changed form or a missing effect before it can submit', async () => {
  const { controls, config, pressed, clean } = preparedPair();
  await assert.rejects(checkRace(controls, { ...config, target: [] }), /changed target/);
  await assert.rejects(checkRace(controls, { ...config, read: () => undefined }), /changed target/);
  assert.deepEqual(clean, []);
  let reads = 0;
  await assert.rejects(checkRace(controls, { ...config, read: () => ++reads === 1 ? [] : [2] }), /preparing/);
  assert.deepEqual(pressed, []);
  assert.deepEqual(clean.sort(), [0, 1]);
});

test('a missed dispatch is inconclusive, not a reported lost write', async () => {
  const { controls, config, clean, pressed } = preparedPair([10, null]);
  let reloads = 0;
  await assert.rejects(checkRace(controls, { ...config, settle: () => false,
    reload: () => { ++reloads; return []; } }), /timing|dispatch/i);
  assert.deepEqual(pressed, [0, 1]);
  assert.deepEqual(clean.sort(), [0, 1]);
  assert.equal(reloads, 0);
});

test('checkRace stops before pressing a control if either page loses focus while arming', async () => {
  const { controls, config, pressed, clean } = preparedPair();
  let stale = false;
  controls[1].evaluateHandle = async () => {
    stale = true;
    return {
      evaluate: fn => fn({ ready: () => false, stop: () => null }),
      dispose: () => clean.push(1),
    };
  };
  await assert.rejects(checkRace(controls, config), /not ready|focus/i);
  assert.equal(stale, true);
  assert.deepEqual(pressed, []);
  assert.deepEqual(clean.sort(), [0, 1]);
});

test('checkRace uses trusted click timestamps across page time origins', async () => {
  async function race(stamps) {
    const pair = preparedPair(), observed = [], released = [];
    pair.controls.forEach((control, i) => {
      const [timeOrigin, timeStamp] = stamps[i];
      let listener;
      const button = {
        isConnected: true, matches: selector => selector === ':focus',
        ownerDocument: { defaultView: { performance: { timeOrigin } } },
        addEventListener(type, fn) { assert.equal(type, 'click'); listener = fn; },
        removeEventListener(type, fn) {
          assert.equal(type, 'click');
          assert.equal(listener, fn);
          released.push(i);
        },
      };
      control.evaluateHandle = async attach => {
        const observer = attach(button);
        return { evaluate: fn => fn(observer), dispose: async () => {} };
      };
      const keyboard = control.page().keyboard;
      const press = keyboard.press;
      keyboard.press = async key => {
        await press(key);
        listener({ isTrusted: false, timeStamp: 1 });
        listener({ isTrusted: true, timeStamp });
        observed.push(i);
      };
    });
    try {
      return await checkRace(pair.controls, pair.config);
    } finally {
      assert.deepEqual(observed.sort(), [0, 1]);
      assert.deepEqual(released.sort(), [0, 1]);
    }
  }
  assert.equal(await race([[1000.25, 30.5], [1020.25, 10.5]]), true);
  await assert.rejects(race([[1000, 30], [1020, 30]]), /gap was 20 ms/);
  await assert.rejects(race([[1000, 30], [1000, NaN]]), /timing unconfirmed/);
  await assert.rejects(race([[1000, 30], [NaN, 30]]), /timing unconfirmed/);
});
