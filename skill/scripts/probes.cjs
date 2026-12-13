// Optional Node 18+ helpers for isolated test copies. No provider or network calls.
// await checkWrites(readFresh, [preparedAction, ...], (before, replies) => expectedState)
// await failReadAfterWrite(page, key, nthRead, actAndAwaitFeedback)  // localStorage
// await locator.evaluateAll(textIssues)  // one-line labels, returns [{index, split, overflow}]
'use strict';
const { isDeepStrictEqual } = require('node:util');

// read() returns a fresh projection of durable state, not a cached view. Prepare
// each writer first. Resolve actions after acknowledgement, including expected
// conflicts. expected(before, replies) computes the target without seeing after.
async function checkWrites(read, actions, expected) {
  if (typeof read !== 'function' || typeof expected !== 'function' ||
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
  const after = await read();
  if (!isDeepStrictEqual(after, target)) throw new Error('Persisted state differs from expected effects.');
  return after;
}

// Playwright, disposable page only. Fail one localStorage read for this key,
// counted from its first successful write. Await the visible outcome in act().
async function failReadAfterWrite(page, key, nth, act) {
  if (typeof key !== 'string' || !Number.isSafeInteger(nth) || nth < 1 || typeof act !== 'function') {
    throw new TypeError('Provide a storage key, positive read number and action.');
  }
  const reset = await page.evaluateHandle(([name, count]) => {
    const target = window.localStorage;
    const proto = Storage.prototype;
    const { getItem, setItem, removeItem } = proto;
    const marker = Symbol.for('nexus.readProbe');
    if (getItem[marker]) throw new Error('A read probe is already active on this page.');
    let armed = false, fired = false, active = true;
    function restore() {
      active = false;
      if (proto.getItem === read) proto.getItem = getItem;
      if (proto.setItem === set) proto.setItem = setItem;
      if (proto.removeItem === remove) proto.removeItem = removeItem;
      return fired;
    }
    function wrap(original) {
      return function (...args) {
        const result = original.apply(this, args);
        if (this === target && args[0] === name) armed = true;
        return result;
      };
    }
    function read(...args) {
      if (active && armed && this === target && args[0] === name && --count === 0) {
        fired = true;
        restore();
        throw new DOMException('Simulated confirmation read failure', 'SecurityError');
      }
      return getItem.apply(this, args);
    }
    read[marker] = true;
    const set = wrap(setItem), remove = wrap(removeItem);
    try {
      proto.getItem = read;
      proto.setItem = set;
      proto.removeItem = remove;
      if (proto.getItem !== read || proto.setItem !== set || proto.removeItem !== remove) {
        throw new Error('Storage methods unavailable for testing.');
      }
      return restore;
    } catch (error) {
      restore();
      throw error;
    }
  }, [key, nth]);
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
  if (!fired) throw new Error('Target read was never reached.');
  return result;
}

// Playwright locator.evaluateAll(textIssues). Select atomic labels expected on
// one line. Report positions, not user text. Deliberately wrapped prose is out.
function textIssues(nodes) {
  const issues = [];
  const tolerance = 0.5;
  let checked = 0;
  for (const [index, el] of nodes.entries()) {
    if (!el.getClientRects().length) continue;
    const box = el.getBoundingClientRect();
    const range = el.ownerDocument.createRange();
    const walker = el.ownerDocument.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let first, split = false, overflow = 0;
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
      range.selectNodeContents(node);
      for (const r of range.getClientRects()) {
        if (!r.width || !r.height) continue;
        first ??= r;
        overflow = Math.max(overflow, left - r.left, r.right - right, top - r.top, r.bottom - bottom);
        const common = Math.min(first.bottom, r.bottom) - Math.max(first.top, r.top);
        if (common < Math.min(first.height, r.height) / 2) split = true;
      }
    }
    if (!first) continue;
    checked++;
    if (split || overflow > tolerance) issues.push({ index, split, overflow });
  }
  if (!checked) throw new Error('No visible text was measured.');
  return issues;
}

module.exports = { checkWrites, failReadAfterWrite, textIssues };
