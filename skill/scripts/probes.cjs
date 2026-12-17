// checked(scope,assertions) requires true per case.
// checkRace([btnA,btnB],{read,target,settle,reload,maxGap:0}) Playwright, trusted Enter clicks within ms. settle checks both replies for true.
// checkWrites(read,[a,b],expected,reload,view). queueWrites(tab,lock,[dispatch],leave). Optional leave={reload:writer} on disposable loopback tabs.
// checkCommit(page,key,{act,read,view,reload,target,fail}). failReadAfterWrite(page,key,n,act) nth, {first:2} or 'all'. blockReads(page,key,act).
// checkRetry(read,peerOrNull,retry,reload,view,{pending:true}) or {queue:[tab,lock],expected:afterPeer}. view(now,phase,prior)
// checkUpdates(read,[[act,target,{list,notice}]],snapshot,reload). checkStale(read,{begin,peer:[[edit,a],[revert,b]],confirm},reload,view).
// checkKeys(page,steps,matches). checkReturn(page,dismiss,locator). page.evaluate(checkFocus).
// checkRecords(rows,keys,valid). checkHistory(steps,current,valid,{initial,start,end,distinct,keyOf}). checkIsolation(mixed,peers,roundTrip,{retained}).
// checkBreakpoints(page,'auto',expand,{fit:true,after,extraWidths}). Return locator. Review overlay/vertical/edge.
// locator.evaluateAll(textIssues) for labels, widthIssues for boxes. Outer controls.
// withTestPage(ctx,run,{actionTimeout:3000}). withPreview(files,runTests)
'use strict';
const { isDeepStrictEqual } = require('node:util');

// Optional, log to the existing verification stream. Don't infer success from
// a function returning normally: probes can return nonempty findings.
async function checked(name, assertion, report = console.log) {
  const cases = Array.isArray(assertion) ? Array.from(assertion) : [assertion];
  if (!['reopen', 'sync', 'focus', 'scale', 'history'].includes(name)
      || !cases.length || cases.some(fn => typeof fn !== 'function') || typeof report !== 'function') {
    throw new TypeError('Provide a review key, assertion and log sink.');
  }
  // Each callback owns a separate fixture. Never retry or reuse another case's state.
  const errors = [];
  for (const run of cases) {
    try {
      if (await run() !== true) throw new Error('Expected explicit true for ' + name + '.');
    } catch (error) { errors.push(error); }
  }
  const passed = cases.length - errors.length;
  if (passed) report('nexus-check ' + name + ' ' + passed + ' passed');
  if (errors.length) report('nexus-check ' + name + ' ' + errors.length + ' failed');
  if (errors.length === 1) throw errors[0];
  if (errors.length) throw new AggregateError(errors, 'Independent checks failed.');
}

// read() returns a fresh projection of durable state, not a cached view. Prepare
// each writer first. Resolve actions after acknowledgement, including expected
// conflicts. expected(before, replies) computes the target without seeing after.
// Optional matchesView(state, 'settled' | 'reload') waits for the actual view
// and returns true only for consistent feedback, identity and computed values.
async function checkWrites(read, actions, expected, reload, matchesView) {
  if (typeof read !== 'function' || typeof expected !== 'function' ||
      (reload !== undefined && typeof reload !== 'function') ||
      (matchesView !== undefined && typeof matchesView !== 'function') ||
      !Array.isArray(actions) || !actions.length || !Array.from(actions).every(fn => typeof fn === 'function')) {
    throw new TypeError('Provide a reader, prepared writers and an expected state.');
  }
  const before = structuredClone(await read());
  if (before === undefined) throw new Error('Missing baseline.');
  const results = await Promise.allSettled(actions.map(fn => Promise.resolve().then(fn)));
  const failed = results.find(r => r.status === 'rejected');
  if (failed) throw failed.reason;
  const target = structuredClone(await expected(before, results.map(r => r.value)));
  if (target === undefined) throw new Error('Missing expected state.');
  return verifyEffects(read, target, reload, matchesView);
}

// In a disposable browser test, arm two final submit controls before racing
// them. A pair of successful sequential saves doesn't exercise this risk.
// The click gap measures dispatch, not the duration of an internal transaction.
async function checkRace(controls, { read, target, settle, reload, maxGap = 0 } = {}) {
  if (!Array.isArray(controls) || controls.length !== 2 ||
      ![read, settle, reload].every(fn => typeof fn === 'function') ||
      !Number.isFinite(maxGap) || maxGap < 0 || target === undefined) {
    throw new TypeError('Provide two submit controls, a target, read, settle, reload and a nonnegative gap.');
  }
  const pages = Array.from(controls, button => button?.page?.());
  if (pages[0] === pages[1] || pages.some(p => typeof p?.keyboard?.press !== 'function')) {
    throw new TypeError('Use controls on two distinct pages.');
  }
  const wanted = structuredClone(target);
  const before = structuredClone(await read());
  if (before === undefined || isDeepStrictEqual(before, wanted)) throw new Error('Expected a changed target.');
  const observers = [];
  let times;
  async function both(action) {
    const results = await Promise.allSettled(pages.map((page, i) => Promise.resolve().then(() => action(page, i))));
    const error = results.find(r => r.status === 'rejected');
    if (error) throw error.reason;
    return results.map(r => r.value);
  }
  try {
    await both(async (_, i) => {
      await controls[i].focus();
      observers[i] = await controls[i].evaluateHandle(el => {
        const ready = () => el.isConnected && el.matches(':focus') && !el.matches(':disabled');
        if (!ready()) throw Error('Submit control not ready.');
        let time = null;
        // A busy listener or a mocked wall clock must not change click timing.
        const origin = el.ownerDocument.defaultView.performance.timeOrigin;
        const stamp = event => {
          if (!event.isTrusted || time !== null) return;
          const t = event.timeStamp;
          time = Number.isFinite(origin) && origin > 0 && Number.isFinite(t) && t > 0
            ? Math.floor(origin + t) : NaN;
        };
        el.addEventListener('click', stamp, true);
        return { ready, stop() { el.removeEventListener('click', stamp, true); return time; } };
      });
    });
    if (!isDeepStrictEqual(await read(), before)) throw Error('State changed while preparing the race.');
    const armed = await both((_, i) => observers[i].evaluate(observer => observer.ready()));
    if (!armed.every(Boolean)) throw Error('Submit control lost focus or is not ready.');
    await both(page => page.keyboard.press('Enter'));
    times = await both((_, i) => observers[i].evaluate(observer => observer.stop()));
  } finally {
    await Promise.allSettled(observers.map(async handle => {
      try {
        if (!times) await handle.evaluate(observer => observer.stop());
      } finally {
        await handle.dispose();
      }
    }));
  }
  if (!times.every(Number.isFinite)) throw Error('Race timing unconfirmed. Missing trusted click.');
  if (await settle() !== true) throw Error('Both actions must settle with checked feedback.');
  await verifyEffects(read, wanted, reload);
  const gap = Math.abs(times[0] - times[1]);
  if (gap > maxGap) throw Error(`Race timing unconfirmed. Dispatch gap was ${gap} ms.`);
  return true;
}

async function verifyEffects(read, target, reload, matchesView) {
  async function checkView(phase) {
    if (await matchesView(structuredClone(target), phase) !== true) {
      throw new Error('Unexpected ' + phase + ' view for the durable state.');
    }
  }
  const after = await read();
  if (!isDeepStrictEqual(after, target)) throw new Error('Persisted state differs from expected effects.');
  if (matchesView) {
    await checkView('settled');
    if (!isDeepStrictEqual(await read(), target)) throw new Error('Persisted state changed while settling.');
  }
  if (reload) {
    if (!isDeepStrictEqual(await reload(), target)) {
      throw new Error('Reloaded state differs from expected effects.');
    }
    if (matchesView) await checkView('reload');
    // Startup can render a good snapshot and then overwrite storage.
    if (!isDeepStrictEqual(await read(), target)) {
      throw new Error('Persisted state changed during reload.');
    }
  }
  return reload || matchesView ? target : after;
}

// After ordinary remote edits/deletion check each settled view (including old
// success notices) before the next edit or reload can hide a mismatch. Use
// independent expected values. view(expected, index, phase) waits for the UI.
// [act, target] requires true. With [act, target, settled, optionalReload]
// it returns one snapshot (list, notice, dialog, unaffected peers, ...).
// Only the final step reloads. By default its settled projection must persist.
async function checkUpdates(read, steps, view, reload) {
  if (![read, view, reload].every(fn => typeof fn === 'function') ||
      !Array.isArray(steps) || !steps.length) {
    throw new TypeError('Provide a reader, updates, view assertion and reload.');
  }
  const plan = Array.from(steps, (step, i) => {
    if (!Array.isArray(step) || step.length < 2 || step.length > (i === steps.length - 1 ? 4 : 3)
        || typeof step[0] !== 'function' || step[1] === undefined) {
      throw new TypeError('Expected an action and target for each update.');
    }
    const [target, ...views] = structuredClone(step.slice(1));
    for (const snapshot of views) {
      if (!snapshot || Object.getPrototypeOf(snapshot) !== Object.prototype ||
          !Object.keys(snapshot).length || Object.values(snapshot).includes(undefined)) {
        throw new TypeError('Provide a nonempty expected view for each projection.');
      }
    }
    return [step[0], target, views];
  });
  if (await read() === undefined) throw new Error('Missing baseline.');
  for (const [i, [act, target, views]] of plan.entries()) {
    await act();
    await verifyEffects(read, target, i === plan.length - 1 ? reload : undefined,
      async (state, phase) => {
        const observed = await view(state, i, phase);
        if (!views.length) return observed;
        return isDeepStrictEqual(observed, phase === 'reload' ? views.at(-1) : views[0]);
      });
  }
  return plan.at(-1)[1];
}

// A conflicting peer commits while a gesture or confirmation is pending.
// In a disposable fixture, the stale submit must preserve the peer's entire
// target. Assert visible rejection/reconfirmation separately from persistence.
async function checkStale(read, { begin, peer, confirm, target }, reload, matchesView) {
  const steps = Array.isArray(peer) ? peer : [[peer, target]];
  if (!steps.length || (Array.isArray(peer) && target !== undefined) ||
      ![read, begin, confirm, reload, matchesView].every(f => typeof f === 'function')) {
    throw new TypeError('Provide a pending action, conflicting peer, expected state and view checks.');
  }
  const plan = Array.from(steps, step => {
    if (!Array.isArray(step) || step.length !== 2 || typeof step[0] !== 'function' || step[1] === undefined) {
      throw new TypeError('Provide a peer action and expected state for each step.');
    }
    return [step[0], structuredClone(step[1])];
  });
  const before = structuredClone(await read());
  if (before === undefined || plan.some(([, expected], i) =>
    isDeepStrictEqual(i ? plan[i - 1][1] : before, expected))) {
    throw new Error('Expected a distinct peer change from a known baseline.');
  }
  await begin();
  if (!isDeepStrictEqual(await read(), before)) throw new Error('Pending action already changed storage.');
  for (const [act, expected] of plan) {
    await act();
    if (!isDeepStrictEqual(await read(), expected)) throw new Error('Peer change did not settle as expected.');
  }
  await confirm();
  return verifyEffects(read, plan.at(-1)[1], reload, matchesView);
}

// After a committed request lost its acknowledgement, pass null for a
// single-client retry, or change the state in another client. Optional 'pending'
// checks the first feedback before it can disappear. In queue mode the second
// dispatch cannot wait for the first to finish, so supply an independent target.
async function checkRetry(read, intervene, retry, reload, matchesView, {
  queue, expected, pending = queue !== undefined,
} = {}) {
  if (![read, retry, reload].every(fn => typeof fn === 'function') ||
      (intervene !== null && typeof intervene !== 'function') ||
      typeof pending !== 'boolean' ||
      ((pending || intervene === null || matchesView !== undefined) && typeof matchesView !== 'function')) {
    throw new TypeError('Provide a reader, intervention or null, retry, reload and a view check for solo or pending retries.');
  }
  if (queue === undefined ? expected !== undefined :
      (!pending || !intervene || !Array.isArray(queue) || queue.length !== 2 || expected === undefined)) {
    throw new TypeError('Queued retries require a peer, [page, lock name], expected state and feedback checks.');
  }
  const target = queue && structuredClone(expected);
  const committed = structuredClone(await read());
  if (committed === undefined) throw new Error('Missing committed state.');
  // A later peer write can be durable while a success message credits it to this retry.
  const view = matchesView?.length >= 3
    ? (current, phase) => matchesView(current, phase, structuredClone(committed))
    : matchesView;
  if (pending) {
    if (await view(structuredClone(committed), 'pending') !== true) throw new Error('Unexpected pending view.');
    if (!isDeepStrictEqual(await read(), committed)) throw new Error('Persisted state changed before retry.');
  }
  if (queue) {
    if (isDeepStrictEqual(target, committed)) throw new Error('Expected an intervening change.');
    await queueWrites(queue[0], queue[1], [intervene, retry]);
    return verifyEffects(read, target, reload, view);
  }
  let latest = committed;
  if (intervene) {
    await intervene();
    latest = structuredClone(await read());
    if (latest === undefined || isDeepStrictEqual(committed, latest)) {
      throw new Error('No intervening change observed.');
    }
  }
  await retry();
  return verifyEffects(read, latest, reload, view);
}

// Disposable, idle same-origin page. Each click must queue one exclusive Web
// Opt in only on disposable pages. Without a guard this really reloads the writer.
function pendingReload(holder, writer) {
  const context = holder?.context?.();
  const check = () => {
    if (!context || holder === writer || writer?.context?.() !== context ||
        !['evaluate', 'mainFrame', 'on', 'off', 'listenerCount'].every(key => typeof writer[key] === 'function')) {
      throw new TypeError('Provide a distinct writer in the same disposable context.');
    }
    const url = new URL(holder.url());
    if (!['http:', 'https:'].includes(url.protocol) || !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname) ||
        new URL(writer.url()).origin !== url.origin) throw new TypeError('Use the same loopback origin.');
    if (writer.listenerCount('dialog') || context.listenerCount('dialog')) {
      throw new TypeError('Use an isolated writer without dialog handlers.');
    }
    return url.origin;
  };
  const origin = check();
  return async () => {
    if (check() !== origin) throw new Error('Writer origin changed during dispatch.');
    let dialog, navigation, timer;
    const guarded = new Promise((resolve, reject) => {
      dialog = prompt => prompt.dismiss().then(() => {
        if (prompt.type() !== 'beforeunload') throw new Error('Expected a beforeunload dialog.');
        resolve();
      }).catch(reject);
      navigation = frame => {
        if (frame === writer.mainFrame()) reject(new Error('Unprotected reload during a queued save.'));
      };
      writer.on('dialog', dialog);
      writer.on('framenavigated', navigation);
      timer = setTimeout(() => reject(new Error('Could not verify pending reload.')), 2500);
    });
    try {
      await Promise.all([guarded, writer.evaluate(expected => {
        if (location.origin !== expected || !navigator.userActivation?.hasBeenActive) {
          throw new Error('Check the origin and trigger save with user activation.');
        }
        setTimeout(() => location.reload(), 0);
      }, origin)]);
    } finally {
      clearTimeout(timer);
      writer.off('dialog', dialog);
      writer.off('framenavigated', navigation);
    }
  };
}

// Lock request without waiting for its result. No writes here, no lock stealing.
// Optionally switch views while a write is pending. Wait for feedback after release.
async function queueWrites(page, lockName, actions, whileQueued) {
  const writers = Array.isArray(actions) ? Array.from(actions) : [];
  const guard = writers.length === 1 && whileQueued !== null && typeof whileQueued === 'object' &&
    Object.hasOwn(whileQueued, 'reload') && Object.keys(whileQueued).length === 1;
  if (guard) whileQueued = pendingReload(page, whileQueued.reload);
  if (typeof page?.evaluateHandle !== 'function' || typeof lockName !== 'string' || !lockName.trim() ||
      (whileQueued !== undefined && typeof whileQueued !== 'function') ||
      writers.length < (whileQueued ? 1 : 2) || !writers.every(fn => typeof fn === 'function')) {
    throw new TypeError('Provide a disposable page, lock name and multiple dispatches or a pending action.');
  }
  const gate = await page.evaluateHandle(name => new Promise((resolve, reject) => {
    const locks = navigator.locks;
    if (!locks?.query) throw new Error('Web Locks unavailable.');
    const held = locks.request(name, { ifAvailable: true }, lock => {
      if (!lock) throw new Error('Expected an idle Web Lock.');
      return new Promise(release => {
        // Also release if a dispatch mistakenly waits for acknowledgement.
        let expired = false;
        const timer = setTimeout(() => { expired = true; release(); }, 10000);
        resolve(async count => {
          if (!count) {
            clearTimeout(timer);
            release();
            await held;
            // Join the tail, so even on a failed dispatch earlier writes drain.
            await locks.request(name, { signal: AbortSignal.timeout(5000) }, () => {});
            if (expired) throw new Error('Web Lock hold expired.');
            return true;
          }
          const end = performance.now() + 2000;
          do {
            const queue = (await locks.query()).pending.filter(item => item.name === name);
            if (expired || queue.length < count - 1 || queue.length > count ||
                queue.some(item => item.mode !== 'exclusive')) throw new Error('Unexpected Web Lock queue.');
            if (queue.length === count) return;
            await new Promise(done => setTimeout(done, 20));
          } while (performance.now() < end);
          throw new Error('Writer did not queue.');
        });
      });
    });
    held.catch(reject);
  }), lockName);
  return withReset(gate, async () => {
    for (const [i, dispatch] of writers.entries()) {
      await dispatch();
      await gate.evaluate((wait, count) => wait(count), i + 1);
    }
    if (whileQueued) await whileQueued();
    // Dismissing the warning must not cancel the queued save.
    if (guard) await gate.evaluate(wait => wait(1));
  });
}

// Playwright, disposable page only. Fail the nth localStorage read for this key,
// the first N consecutive reads, or 'all', starting at its first successful write.
// Await the visible outcome in act(). Never submit a second time here.
async function failReadAfterWrite(page, key, nth, act) {
  const burst = nth !== null && typeof nth === 'object' && !Array.isArray(nth)
    && Object.keys(nth).length === 1 && Object.hasOwn(nth, 'first');
  const count = burst ? nth.first : nth;
  if (nth !== 'all' && (!Number.isSafeInteger(count) || count < 1)) {
    throw new TypeError('Provide a storage key, positive read number, {first:N} or all, and action.');
  }
  return readFault(page, key, count, act, burst);
}

// Hold a single key unreadable throughout an export. Inspect the actual
// artifact or assert a clear refusal. Check durable state from a clean tab.
async function blockReads(page, key, act) {
  return readFault(page, key, null, act);
}

// One prepared mutation on a disposable page. A rejected write must keep the
// baseline. For lost confirmation supply the independent expected projection.
async function checkCommit(page, key, { act, read, target, reload, view, fail = 1 }) {
  const reject = fail === 'write';
  if (![act, read, reload, view].every(fn => typeof fn === 'function') || reject !== (target === undefined)) {
    throw new TypeError('Provide action, reader, reload, view and a target only for post-write faults.');
  }
  const expected = structuredClone(target);
  const attempt = () => reject ? readFault(page, key, 'write', act) : failReadAfterWrite(page, key, fail, act);
  return checkWrites(read, [attempt], before => reject ? before : expected, reload, view);
}

async function readFault(page, key, nth, act, burst = false) {
  if (typeof key !== 'string' || typeof act !== 'function') {
    throw new TypeError('Provide a storage key and action.');
  }
  const reset = await page.evaluateHandle(([name, count, consecutive]) => {
    const target = window.localStorage;
    const proto = Storage.prototype;
    const { getItem, setItem, removeItem } = proto;
    const marker = Symbol.for('nexus.readProbe');
    if (getItem[marker]) throw new Error('A read probe is already active on this page.');
    const blocked = count === null, reject = count === 'write';
    let armed = blocked, fired = false, active = true;
    function restore() {
      active = false;
      if (proto.getItem === read) proto.getItem = getItem;
      if (proto.setItem === set) proto.setItem = setItem;
      if (proto.removeItem === remove) proto.removeItem = removeItem;
      return fired;
    }
    function wrap(original) {
      return function (...args) {
        if (active && reject && this === target && args[0] === name) {
          fired = true;
          throw new DOMException('Simulated storage write failure', 'QuotaExceededError');
        }
        const result = original.apply(this, args);
        if (this === target && args[0] === name) armed = true;
        return result;
      };
    }
    function read(...args) {
      if (active && armed && this === target && args[0] === name && (blocked || count === 'all' || --count === 0 || consecutive)) {
        fired = !consecutive || count === 0;
        if (count === 0) restore();
        throw new DOMException('Simulated confirmation read failure', 'SecurityError');
      }
      return getItem.apply(this, args);
    }
    read[marker] = true;
    const set = wrap(setItem), remove = wrap(removeItem);
    try {
      proto.getItem = read;
      if (!blocked) {
        proto.setItem = set;
        proto.removeItem = remove;
      }
      if (proto.getItem !== read || (!blocked && (proto.setItem !== set || proto.removeItem !== remove))) {
        throw new Error('Storage methods unavailable for testing.');
      }
      return restore;
    } catch (error) {
      restore();
      throw error;
    }
  }, [key, nth, burst]);
  return withReset(reset, act, nth === 'write' ? 'write' : 'read');
}

async function withReset(reset, act, operation = 'lock') {
  let result, fired;
  const errors = [];
  try {
    result = await act();
  } catch (error) { errors.push(error); }
  // Navigation can destroy the handle while act() is reporting a real failure.
  try { fired = await reset.evaluate(restore => restore()); }
  catch (error) { errors.push(error); }
  try { await reset.dispose(); }
  catch (error) { errors.push(error); }
  if (errors.length > 1) throw new AggregateError(errors, 'Probe and cleanup failed.', { cause: errors[0] });
  if (errors.length) throw errors[0];
  if (!fired) throw new Error('Target ' + operation + ' was never reached.');
  return result;
}

// Caller selects the records to check and supplies independent invariants.
// Namespace keys across identities and exclusive claims. For histories compare
// prior claims, order, continuity and forbidden no-ops. Errors omit row data.
function checkRecords(rows, keysOf, valid) {
  if (!Array.isArray(rows) || typeof keysOf !== 'function' || typeof valid !== 'function') {
    throw new TypeError('Provide records, a key projection and a validator.');
  }
  const seen = new Set();
  for (const [index, row] of rows.entries()) {
    if (valid(row, index, index ? rows[index - 1] : undefined) !== true) throw new Error('Invalid record at index ' + index + '.');
    const keys = keysOf(row);
    if (!Array.isArray(keys) || !keys.length) throw new TypeError('Expected nonempty record keys.');
    for (const key of keys) claimKey(seen, key, index);
  }
  return rows.length;
}

function claimKey(seen, key, index) {
  if (!(typeof key === 'string' && key.trim()) && !Number.isSafeInteger(key)) {
    throw new TypeError('Use nonempty strings or safe integers for keys.');
  }
  if (seen.has(key)) throw new Error('Duplicate record key at index ' + index + '.');
  seen.add(key);
}

// Project the fields that must agree across adjacent revisions. Derive values
// independently in validState. Equal timestamps are possible within a clock tick.
function checkHistory(steps, current, validState, { initial, start, end, distinct = false, keyOf } = {}) {
  if (!Array.isArray(steps) || typeof validState !== 'function' || current === undefined || typeof distinct !== 'boolean' ||
      (keyOf !== undefined && typeof keyOf !== 'function') ||
      (start !== undefined && !Number.isFinite(start)) || (end !== undefined && !Number.isFinite(end))) {
    throw new TypeError('Expected changes, current state, a validator and optional numeric bounds.');
  }
  const revisions = keyOf && new Set();
  let last = start ?? -Infinity, previous = initial;
  for (const [i, step] of steps.entries()) {
    if (!Number.isFinite(step?.at) || step.at < last || step.from === undefined || step.to === undefined ||
        (previous !== undefined && !isDeepStrictEqual(previous, step.from)) ||
        (distinct && isDeepStrictEqual(step.from, step.to)) ||
        validState(structuredClone(step.from)) !== true) {
      throw new Error('Invalid history at index ' + i + '.');
    }
    if (keyOf) claimKey(revisions, keyOf(structuredClone(step)), i);
    last = step.at;
    previous = step.to;
  }
  // Each destination must equal the next validated source or the current state.
  if ((end !== undefined && end < last) || (previous !== undefined && !isDeepStrictEqual(previous, current)) ||
      validState(structuredClone(current)) !== true) throw new Error('Invalid final state or history boundary.');
  return true;
}

// Caller owns a disposable store. Compare the projection of usable records
// after loading one or more malformed rows alongside known-good peers. Optional
// projections catch an empty screen even when all peers remain on disk.
async function checkIsolation(damaged, peers, roundTrip, { retained } = {}) {
  if (!Array.isArray(damaged) || !Array.isArray(peers) || !peers.length || damaged.length <= peers.length
      || Array.from(peers).some(row => row == null) || typeof roundTrip !== 'function') {
    throw new TypeError('Provide a mixed sample, intact peers and a disposable round trip.');
  }
  const expected = structuredClone(peers);
  const original = structuredClone(retained);
  const actual = await roundTrip(structuredClone(damaged));
  if (original !== undefined && !isDeepStrictEqual(actual?.retained, original)) {
    throw new Error('Unexpected retained data after recovery.');
  }
  if (Array.isArray(actual)) {
    if (!isDeepStrictEqual(actual, expected)) throw new Error('Expected exactly the unaffected records.');
  } else {
    for (const phase of ['visible', 'stored', 'reloaded']) {
      if (!isDeepStrictEqual(actual?.[phase], expected)) {
        throw new Error('Expected exactly the unaffected records in ' + phase + '.');
      }
    }
  }
  return true;
}

// Press each step without moving the target. A nested array is a burst with
// no intermediate observation. Inspect after queued close and paint handlers.
async function checkKeys(page, steps, matches) {
  if (!page || typeof page.keyboard?.press !== 'function' || typeof page.evaluate !== 'function' ||
      !Array.isArray(steps) || !steps.length || typeof matches !== 'function') {
    throw new TypeError('Provide a page, nonempty key steps and a view check.');
  }
  const sequence = Array.from(steps, step => {
    const keys = Array.isArray(step) ? Array.from(step) : [step];
    if (!keys.length || keys.some(key => !key || typeof key !== 'string')) throw new TypeError('Invalid key step.');
    return keys;
  });
  const review = [];
  for (const [index, keys] of sequence.entries()) {
    for (const key of keys) await page.keyboard.press(key);
    if (keys.length > 1) await afterPaint(page);
    const state = await page.evaluate(checkFocus);
    requireFocus(state, 'at step ' + (index + 1));
    if (state.needsReview) review.push({ index, ...state });
    if (await matches(index, state) !== true) throw new Error('Unexpected key effect at step ' + (index + 1) + '.');
  }
  return review;
}

function afterPaint(page) {
  return page.evaluate(() => new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('No paint after action.')), 2000);
    requestAnimationFrame(() => requestAnimationFrame(() => { clearTimeout(timer); resolve(); }));
  }));
}

function requireFocus(state, where) {
  // A keyboard control may ignore pointer events. Still flag it for visual review.
  const transparent = state.pointerTransparent && state.visible === true && !state.clipped;
  if (!state.hits && !transparent) throw new Error('Focus covered ' + where + '.');
}

// Use a lazy locator keyed to the original item, or an explicit fallback
// such as a heading when it was removed. Wait for async dismissal in dismiss.
async function checkReturn(page, dismiss, expected) {
  if (typeof page?.evaluate !== 'function' || typeof dismiss !== 'function' ||
      expected === page || typeof expected?.evaluate !== 'function' ||
      (typeof expected.page === 'function' && expected.page() !== page)) {
    throw new TypeError('Provide a page, dismissal action and expected focus locator.');
  }
  await dismiss();
  await afterPaint(page);
  const state = await expected.evaluate(checkFocus);
  requireFocus(state, 'after dismissal');
  return state;
}

// Never move the target. Pointer hit testing and browser visibility are distinct
// signals. For a review flag inspect the screen and actual key effect.
async function checkFocus(expected) {
  function activeTarget() {
    let el = document.activeElement;
    while (el?.shadowRoot?.activeElement) el = el.shadowRoot.activeElement;
    if (!el || el === document.body || el === document.documentElement) throw new Error('No focused control.');
    const id = el.getAttribute('aria-activedescendant');
    return id ? el.getRootNode().getElementById(id) : el;
  }
  const target = activeTarget();
  if (!target || (expected && expected !== target)) throw new Error('Unexpected focus target.');
  let visible = null, crop = 0;
  if (typeof IntersectionObserver !== 'undefined' && 'trackVisibility' in IntersectionObserver.prototype) {
    visible = await new Promise(resolve => {
      const observer = new IntersectionObserver(([entry]) => {
        const box = entry.boundingClientRect, seen = entry.intersectionRect;
        if (box && seen) crop = Math.max(box.width - seen.width, box.height - seen.height);
        finish(entry.isVisible ?? null);
      }, { trackVisibility: true, delay: 100 });
      const timer = setTimeout(() => finish(null), 500);
      function finish(value) {
        clearTimeout(timer);
        observer.disconnect();
        resolve(value);
      }
      observer.observe(target);
    });
    if (target !== activeTarget()) throw new Error('Focus changed during measurement.');
  }
  const rect = target.getBoundingClientRect();
  for (let node = target; node; node = node.parentElement || node.getRootNode().host) {
    const css = getComputedStyle(node);
    if (css.opacity === '0' || css.contentVisibility === 'hidden') throw new Error('Hidden focus target.');
  }
  const root = target.getRootNode();
  let hits = 0;
  const style = getComputedStyle(target);
  if (rect.width && rect.height && style.visibility === 'visible') {
    for (const x of [0.2, 0.5, 0.8]) for (const y of [0.2, 0.5, 0.8]) {
      const px = rect.left + rect.width * x, py = rect.top + rect.height * y;
      if (target.contains(root.elementFromPoint(px, py))) hits++;
    }
  }
  // A narrow strip outside the viewport can miss all nine samples.
  const viewport = globalThis.visualViewport;
  const x = rect.left - (viewport?.offsetLeft ?? 0), y = rect.top - (viewport?.offsetTop ?? 0);
  const width = viewport?.width ?? document.documentElement?.clientWidth;
  const height = viewport?.height ?? document.documentElement?.clientHeight;
  const clipped = crop > 0.5 || x < -0.5 || y < -0.5 ||
    x + rect.width > width + 0.5 || y + rect.height > height + 0.5;
  return { hits, total: 9, visible, clipped, pointerTransparent: style.pointerEvents === 'none',
    needsReview: clipped || hits !== 9 || visible !== true };
}

// Select elements that must fit horizontally, including SVG and images.
// Measure before scrolling. Exclude intentional scroll areas from the selector.
function widthIssues(nodes) {
  const width = document.documentElement.clientWidth;
  const issues = [];
  let checked = 0;
  outer: for (const [index, el] of nodes.entries()) {
    const rect = el.getBoundingClientRect();
    if (!rect.width || !rect.height || getComputedStyle(el).visibility !== 'visible') continue;
    for (let p = el; p; p = p.parentElement) {
      const css = getComputedStyle(p);
      if (css.opacity === '0' || css.contentVisibility === 'hidden') continue outer;
    }
    checked++;
    const overflow = Math.max(-rect.left, rect.right - width);
    if (overflow > 0.5) issues.push({ index, overflow });
  }
  if (!checked) throw new Error('No visible boxes were measured.');
  return issues;
}

// Read only loaded CSSOM. Bound automatic resizing, never sample an arbitrary
// prefix of a large or inaccessible stylesheet and call it complete.
function screenWidths() {
  const widths = new Set(), seen = new Set(), units = { px: 1 };
  function unitSize(unit) {
    // Media queries use the browser's initial font, not a page's zoomed root.
    if (!units[unit]) {
      let lo = 0, hi = 256;
      for (let i = 0; i < 20; i++) {
        const mid = (lo + hi) / 2;
        if (matchMedia('(min-width: ' + innerWidth / mid + unit + ')').matches) hi = mid;
        else lo = mid;
      }
      units[unit] = Math.round(hi * 100) / 100;
    }
    return units[unit];
  }
  function visit(item) {
    if (!item || seen.has(item) || item.disabled) return;
    seen.add(item);
    const list = (item.media?.mediaText || '').toLowerCase().split(',');
    const screen = list.filter(q => !/^\s*(?:only\s+)?(?:print|speech)\b/.test(q));
    if (!screen.length) return;
    for (const query of screen) {
      for (const [part] of query.matchAll(/\([^()]*\)/g)) {
        if (!/(?:^|[\s(<>])(?:min-|max-)?width\b/.test(part)) continue;
        for (const [, value, unit] of part.matchAll(/(\d*\.?\d+)(px|rem|em)\b/g)) {
          const w = Number(value) * unitSize(unit);
          widths.add(Math.floor(w)).add(Math.ceil(w));
          if (w < 2 || w > 8192 || widths.size > 12) throw new Error('Specify a smaller set of widths.');
        }
      }
    }
    if (item.styleSheet) visit(item.styleSheet);
    for (const rule of item.cssRules || []) visit(rule);
  }
  for (const sheet of [...document.styleSheets, ...(document.adoptedStyleSheets || [])]) visit(sheet);
  if (!widths.size) throw new Error('No screen width found. Provide explicit widths.');
  return [...widths].sort((a, b) => a - b);
}

// On a disposable page, expand by keyboard or pointer and return the affected
// locator after layout settles. Measure actual text, including clipped lines.
// Paragraphs may wrap. Keep numeric labels intact by default, or pass
// {allowWrap:false} for identifiers and other single-line controls.
async function checkBreakpoints(page, widths, expand, {
  allowWrap = true, keepNumbers = true, checkTargets = true, fit = false, viewport = fit, after, extraWidths = [],
} = {}) {
  const original = page?.viewportSize?.();
  if (![allowWrap, keepNumbers, checkTargets, fit, viewport].every(v => typeof v === 'boolean')) throw new TypeError('Invalid measurement mode.');
  if (after !== undefined && typeof after !== 'function') throw new TypeError('Expected an after-action locator callback.');
  if (widths === 'auto') widths = await page.evaluate(screenWidths);
  if (!original || typeof page.setViewportSize !== 'function' || typeof expand !== 'function' ||
      !Array.isArray(widths) || !widths.length || !Array.isArray(extraWidths) ||
      [...widths, ...extraWidths].some(w => !Number.isInteger(w) || w < 2 || w >= 2147483647)) {
    throw new TypeError('Provide a resizable page, integer widths with valid neighbors and an expansion callback.');
  }
  // Sample requested devices even when their sizes are far from a CSS
  // transition. Only breakpoints need both neighbors. Never repeat actions.
  const sizes = new Set(widths.flatMap(w => [w - 1, w, w + 1]));
  for (const width of extraWidths) sizes.add(width);
  const issues = [];
  try {
    for (const width of sizes) {
      await page.setViewportSize({ ...original, width });
      for (const phase of after ? ['before', 'after'] : ['before']) {
        const locator = await (phase === 'after' ? after : expand)(width);
        if (typeof locator?.evaluateAll !== 'function' ||
            (typeof locator.page === 'function' && locator.page() !== page)) {
          throw new TypeError('Return an expanded text locator on the resized page.');
        }
        for (const issue of await locator.evaluateAll(textIssues, { allowWrap, keepNumbers, checkTargets, fit, viewport })) {
          issues.push(phase === 'after' ? { width, phase, ...issue } : { width, ...issue });
        }
      }
    }
    return issues;
  } finally {
    await page.setViewportSize(original);
  }
}

// Playwright locator.evaluateAll(textIssues). Report positions, not user text.
function textIssues(nodes, { allowWrap = false, fit = false, keepNumbers = fit, checkTargets = true, viewport = fit } = {}) {
  if (typeof fit !== 'boolean' || typeof viewport !== 'boolean') throw new TypeError('Invalid measurement mode.');
  // A label can fit inside its button while another button receives the click.
  // Observe only. Off-screen centers are geometry risks, never observed clicks.
  const controls = new Map();
  const selector = 'button,a[href],input,select,textarea,summary,[role=button],[role=link],[role=tab],[role=option],[role=checkbox],[role=radio]';
  const inactive = ':disabled,[aria-disabled=true],[inert],[aria-hidden=true]';
  // The root width stays reliable even if horizontal spill inflates innerWidth.
  const root = viewport && nodes[0]?.ownerDocument?.documentElement;
  const width = root?.clientWidth;
  const issues = [];
  const tolerance = 0.5;
  // elementFromPoint ignores click-through notices. A geometric overlap is
  // advisory only. Inspect each document once, without changing hit testing.
  const notices = new Map();
  function coversLabel(control, text) {
    if (!control || control.closest(inactive)) return false;
    const doc = control.ownerDocument;
    if (!notices.has(doc)) {
      const boxes = [];
      for (const n of doc.querySelectorAll?.('[role=status],[role=alert],[aria-live=polite],[aria-live=assertive]') || []) {
        const s = getComputedStyle(n);
        if (s.position !== 'fixed' || s.pointerEvents !== 'none' || s.visibility !== 'visible' ||
            s.display === 'none' || s.opacity === '0' || Number(s.zIndex) < 0 || !n.textContent.trim() ||
            n.checkVisibility?.({ checkOpacity: true, checkVisibilityCSS: true }) === false) continue;
        boxes.push([n, n.getBoundingClientRect()]);
      }
      notices.set(doc, boxes);
    }
    return notices.get(doc).some(([n, b]) =>
      Math.min(b.right, text.right) - Math.max(b.left, text.left) > tolerance &&
      Math.min(b.bottom, text.bottom) - Math.max(b.top, text.top) > tolerance &&
      !n.contains(control) && !control.contains(n) && n.closest(':modal') === control.closest(':modal'));
  }
  // A generated corner label has no text node. Its computed box is a cue for
  // visual inspection only. Skip in-flow decorations and transformed geometry.
  function overlay(el, box, text) {
    if (!el.matches?.(selector) || el.closest(inactive)) return false;
    const parent = getComputedStyle(el);
    if (parent.position === 'static' || parent.transform !== 'none') return false;
    for (const label of [el, ...el.children]) {
      const style = getComputedStyle(label);
      if (style.visibility !== 'visible' || style.opacity === '0' ||
          (label !== el && (label.offsetParent !== el || style.position !== 'static'))) continue;
      for (const pseudo of ['::before', '::after']) {
        const s = getComputedStyle(label, pseudo);
        if (s.position !== 'absolute' || !/^"\S.*"$/.test(s.content) || s.content === '""' ||
            s.display === 'none' || s.visibility !== 'visible' || s.opacity === '0' || s.transform !== 'none') continue;
        const x = box.left + parseFloat(parent.borderLeftWidth) + parseFloat(s.left);
        const y = box.top + parseFloat(parent.borderTopWidth) + parseFloat(s.top);
        if (Math.min(x + parseFloat(s.width), text.right) - Math.max(x, text.left) > tolerance &&
            Math.min(y + parseFloat(s.height), text.bottom) - Math.max(y, text.top) > tolerance) return true;
      }
    }
    return false;
  }
  let checked = 0, overhang;
  for (const [index, el] of nodes.entries()) {
    if (!el.getClientRects().length) continue;
    const box = el.getBoundingClientRect();
    const range = el.ownerDocument.createRange();
    const walker = el.ownerDocument.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const target = (fit || checkTargets) && el.closest?.(selector);
    let first, covered = false, split = false, overflow = 0, vertical = 0, label = '';
    for (let node; (node = walker.nextNode());) {
      if (!node.data.trim() || getComputedStyle(node.parentElement).visibility !== 'visible') continue;
      let left = box.left, right = box.right, top = -Infinity, bottom = Infinity, hidden = false;
      for (let p = node.parentElement; p; p = p.parentElement) {
        const css = getComputedStyle(p);
        if (css.opacity === '0' || css.contentVisibility === 'hidden') { hidden = true; break; }
        if (css.overflowX === 'visible' && css.overflowY === 'visible') continue;
        // Overflow clips at the padding edge. Account for scaled borders
        // without rounding fractional text positions to integer client sizes.
        const bounds = p.getBoundingClientRect();
        if (css.overflowX !== 'visible') {
          const scale = p.offsetWidth ? bounds.width / p.offsetWidth : 1;
          left = Math.max(left, bounds.left + (parseFloat(css.borderLeftWidth) || 0) * scale);
          right = Math.min(right, bounds.right - (parseFloat(css.borderRightWidth) || 0) * scale);
        }
        if (css.overflowY !== 'visible') {
          const scale = p.offsetHeight ? bounds.height / p.offsetHeight : 1;
          top = Math.max(top, bounds.top + (parseFloat(css.borderTopWidth) || 0) * scale);
          bottom = Math.min(bottom, bounds.bottom - (parseFloat(css.borderBottomWidth) || 0) * scale);
        }
      }
      if (hidden) continue;
      if (keepNumbers && label.length < 65) label += node.data.slice(0, 65);
      range.selectNodeContents(node);
      for (const r of range.getClientRects()) {
        if (!r.width || !r.height) continue;
        first ??= r;
        if (fit && !covered) covered = coversLabel(target, r);
        overflow = Math.max(overflow, left - r.left, r.right - right, top - r.top, r.bottom - bottom);
        if (fit) vertical = Math.max(vertical, box.top - r.top, r.bottom - box.bottom);
        const common = Math.min(first.bottom, r.bottom) - Math.max(first.top, r.top);
        if (common < Math.min(first.height, r.height) / 2) split = true;
      }
    }
    if (!first) {
      // Include visible icon-only targets without reporting hidden elements.
      if (!fit || !checkTargets || el.closest?.(selector) !== el || getComputedStyle(el).visibility !== 'visible' ||
          !el.checkVisibility?.({ checkOpacity: true }) || el.closest(inactive)) continue;
    }
    checked++;
    if (covered || (fit && first && overlay(el, box, first))) issues.push({ index, review: 'overlay' });
    const spill = width ? Math.max(-box.left, box.right - width) : 0;
    const value = label.trim();
    const numeric = split && keepNumbers && label.length <= 64 && /\p{Nd}/u.test(value)
      && (/^[+\-−]?[\p{L}\p{Nd}]+(?:[:.,/–\-][\p{L}\p{Nd}]+)*$/u.test(value)
        || (fit && /^[+\-−]?\p{Sc}?\s*\p{Nd}+(?:[.,\u202f]\p{Nd}+)*(?:\s*[%‰\p{Sc}])?$/u.test(value)));
    if (spill > tolerance) issues.push({ index, split, overflow: Math.max(overflow, spill), viewport: spill });
    else if ((split && (!allowWrap || numeric)) || overflow > tolerance) issues.push({ index, split, overflow });
    else if (vertical > tolerance) {
      // Range boxes can exceed visible ink. Sample once rather than treating
      // vertical overshoot without a clipping boundary as a failed control.
      overhang ??= { review: 'vertical', count: 0, index, overflow: 0 };
      overhang.count++;
      if (vertical > overhang.overflow) { overhang.index = index; overhang.overflow = vertical; }
    }
    const control = checkTargets && target;
    if (!control || controls.has(control) || control.closest(inactive)) continue;
    const rect = control.getBoundingClientRect();
    if (!rect.width || !rect.height || (!fit && getComputedStyle(control).pointerEvents === 'none')) continue;
    const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
    const { innerWidth, innerHeight } = control.ownerDocument.defaultView;
    const visible = x >= 0 && x < innerWidth && y >= 0 && y < innerHeight;
    const item = { control, index, rect, x, y, visible };
    controls.set(control, item);
    if (visible) {
      const hit = control.getRootNode().elementFromPoint?.(x, y);
      const other = hit?.closest(selector);
      if (fit && hit && control.contains(hit)) {
        item.reachable = true;
        // A label or counter can cover just one side of an editable field.
        if (['input', 'textarea', 'select'].includes(control.localName) &&
            !['checkbox', 'radio', 'range', 'color', 'image'].includes(control.type)) {
          for (const px of [x - rect.width * .35, x + rect.width * .35]) {
            if (px < 0 || px >= innerWidth) continue;
            const side = control.getRootNode().elementFromPoint?.(px, y);
            if (side && !control.contains(side) && !side.closest?.(selector) &&
                side.closest?.('label')?.control !== control) {
              issues.push({ index, review: 'edge' });
              break;
            }
          }
        }
      }
      if (other && !control.contains(other) && !other.contains(control)
          && other.closest('dialog[open]') === control.closest('dialog[open]')) {
        issues.push({ index, target: 'intercepted' });
      } else if (fit && !control.contains(hit)) {
        issues.push({ index, target: 'blocked' });
      }
    }
  }
  // A dense row can pass every centre check yet route taps on one edge to
  // the adjacent action. Sample only substantial shared areas of live peers.
  let edge;
  function sharedEdge(a, b) {
    if (!a.reachable || !b.reachable) return;
    const l = Math.max(a.rect.left, b.rect.left), r = Math.min(a.rect.right, b.rect.right);
    if (r - l <= 2) return;
    const t = Math.max(a.rect.top, b.rect.top), d = Math.min(a.rect.bottom, b.rect.bottom);
    if (d - t <= 2 || (r - l) * (d - t) * 8 < Math.min(a.rect.width * a.rect.height, b.rect.width * b.rect.height)) return;
    if (a.control.contains(b.control) || b.control.contains(a.control)) return;
    const root = a.control.getRootNode();
    if (root !== b.control.getRootNode()) return;
    const hit = root.elementFromPoint?.((l + r) / 2, (t + d) / 2);
    if (!hit) return;
    if (a.control.contains(hit)) [a, b] = [b, a];
    if (!b.control.contains(hit)) return;
    edge ??= { review: 'edge', index: a.index, peer: b.index, count: 0 };
    edge.count++;
  }
  const active = new Set(), overlaps = new Set();
  function compare(a, { rect }) {
    if (!a.visible && a.x > rect.left && a.x < rect.right && a.y > rect.top && a.y < rect.bottom) {
      overlaps.add(a.index);
    }
  }
  for (const a of [...controls.values()].sort((a, b) => a.rect.top - b.rect.top)) {
    for (const b of active) {
      if (b.rect.bottom <= a.rect.top) { active.delete(b); continue; }
      compare(a, b);
      compare(b, a);
      if (fit) sharedEdge(a, b);
    }
    active.add(a);
  }
  for (const index of overlaps) issues.push({ index, target: 'overlap' });
  if (edge) issues.push(edge);
  if (overhang) issues.push(overhang);
  if (!checked) throw new Error('No visible text was measured.');
  // The selected controls can fit while a sibling forces the whole page wider.
  // Keep the page result distinct from a defect attributed to a control.
  const extra = width && root.scrollWidth - width;
  if (extra > tolerance) {
    const spill = issues.find(issue => issue.viewport);
    if (spill) spill.pageOverflow = extra;
    else issues.push({ page: true, index: null, overflow: extra, viewport: extra });
  }
  return issues;
}

// Own one disposable page. Fail on the first uncaught exception instead of
// waiting out a missing selector. Closing cancels outstanding browser waits.
async function withTestPage(context, run, { actionTimeout } = {}) {
  if (actionTimeout !== undefined && (!Number.isInteger(actionTimeout) || actionTimeout < 1 || actionTimeout > 2147483647)) {
    throw new TypeError('Use a positive page timeout in milliseconds.');
  }
  if (typeof context?.newPage !== 'function' || typeof run !== 'function') {
    throw new TypeError('Provide a browser context and a test callback.');
  }
  const page = await context.newPage();
  let fail, failed = false;
  const uncaught = new Promise((_, reject) => { fail = reject; });
  page.on('pageerror', fail);
  try {
    if (actionTimeout !== undefined) page.setDefaultTimeout(actionTimeout);
    return await Promise.race([uncaught, Promise.resolve().then(() => run(page))]);
  } catch (error) {
    failed = true;
    throw error;
  } finally {
    page.off('pageerror', fail);
    try { await page.close(); } catch (error) { if (!failed) throw error; }
  }
}

// A disposable static preview of supplied text or buffers only. No child
// process, fixed port, workspace browsing or reads from request paths.
async function withPreview(files, run) {
  const http = require('node:http');
  const { once } = require('node:events');
  const types = new Map(Object.entries({
    html: 'text/html; charset=utf-8', js: 'text/javascript', mjs: 'text/javascript',
    css: 'text/css', json: 'application/json', svg: 'image/svg+xml', png: 'image/png',
    jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp', woff2: 'font/woff2',
  }));
  const assets = new Map();
  for (const [name, body] of Object.entries(files)) {
    if (/[\\?#:\x00-\x1f]/.test(name) || name.split('/').some(x => !x || x === '.' || x === '..') ||
        !(typeof body === 'string' || Buffer.isBuffer(body))) {
      throw new TypeError('Expected relative preview names and file contents.');
    }
    assets.set('/' + name, {
      data: Buffer.from(body), type: types.get(name.split('.').pop().toLowerCase()) || 'application/octet-stream',
    });
  }
  const index = assets.get('/index.html');
  if (!index?.data.length || typeof run !== 'function') throw new TypeError('Provide index.html and a test callback.');
  let origin;
  const server = http.createServer((req, res) => {
    let path;
    try { path = decodeURIComponent(req.url.split('?')[0]); }
    catch { res.writeHead(400).end(); return; }
    const file = assets.get(path === '/' ? '/index.html' : path);
    if (!file || !['GET', 'HEAD'].includes(req.method) || 'http://' + req.headers.host !== origin) {
      res.writeHead(404).end();
      return;
    }
    res.writeHead(200, { 'Content-Type': file.type, 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' });
    res.end(file.data);
  });
  const sockets = new Set();
  server.on('connection', socket => {
    sockets.add(socket);
    socket.once('close', () => sockets.delete(socket));
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  try {
    origin = 'http://127.0.0.1:' + server.address().port;
    const url = origin + '/';
    await new Promise((resolve, reject) => {
      const request = http.get(url, { agent: false }, res => {
        const chunks = [];
        res.on('data', chunk => chunks.push(chunk));
        res.once('error', reject);
        res.once('end', () => {
          if (res.statusCode === 200 && Buffer.concat(chunks).equals(index.data)) resolve();
          else reject(new Error('Unexpected preview response.'));
        });
      });
      request.once('error', reject);
      request.setTimeout(5000, () => request.destroy(new Error('Preview did not respond.')));
    });
    return await run(url);
  } finally {
    const closed = once(server, 'close');
    server.close();
    for (const socket of sockets) socket.destroy();
    await closed;
  }
}

module.exports = { checked, checkIsolation, withTestPage, checkWrites, checkRace, checkCommit, queueWrites, checkRetry, checkUpdates, checkStale, checkKeys, checkReturn, checkRecords, checkHistory, failReadAfterWrite, blockReads, checkFocus, textIssues, widthIssues, checkBreakpoints, withPreview };
