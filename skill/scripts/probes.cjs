// Optional Node 18+ helpers for isolated tests. Project preparation stays with the caller.
// await checkWrites(readFresh, [submitA, submitB], (before, replies) => expectedState, reloadAndRead, matchesView)
// await failReadAfterWrite(page, key, 1 /* or 'all' */, actAndAwaitFeedback)  // localStorage
// await checkRetry(read, interveneOrNull, retry, reload, matchesView)  // null for same client
// await blockReads(page, key, exportAndCheckFeedback)
// await checkKeys(page, ['Tab', 'ArrowDown', ['Enter','Escape','Enter']], matchesStep)  // review returned flags
// await page.evaluate(checkFocus) before scrolling. checkRecords(rows, row => [row.id], validHistory)
// await locator.evaluateAll(textIssues) for one-line labels, or widthIssues for boxes and art
// await withPreview({ 'index.html': html, 'js/main.js': js }, url => runTests(url))
'use strict';
const { isDeepStrictEqual } = require('node:util');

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

// After a committed request lost its acknowledgement, pass null for a
// single-client retry (feedback required), or change the state in another client.
async function checkRetry(read, intervene, retry, reload, matchesView) {
  if (![read, retry, reload].every(fn => typeof fn === 'function') ||
      (intervene !== null && typeof intervene !== 'function') ||
      ((intervene === null || matchesView !== undefined) && typeof matchesView !== 'function')) {
    throw new TypeError('Provide a reader, intervention or null, retry, reload and a view check for solo retries.');
  }
  const committed = structuredClone(await read());
  if (committed === undefined) throw new Error('Missing committed state.');
  let latest = committed;
  if (intervene) {
    await intervene();
    latest = structuredClone(await read());
    if (latest === undefined || isDeepStrictEqual(committed, latest)) {
      throw new Error('No intervening change observed.');
    }
  }
  await retry();
  return verifyEffects(read, latest, reload, matchesView);
}

// Playwright, disposable page only. Fail one localStorage read for this key,
// counted from its first successful write, or 'all' reads after that write.
// Await the visible outcome in act(). Never submit a second time here.
async function failReadAfterWrite(page, key, nth, act) {
  if (nth !== 'all' && (!Number.isSafeInteger(nth) || nth < 1)) {
    throw new TypeError('Provide a storage key, positive read number or all, and action.');
  }
  return readFault(page, key, nth, act);
}

// Hold a single key unreadable throughout an export. Inspect the actual
// artifact or assert a clear refusal. Check durable state from a clean tab.
async function blockReads(page, key, act) {
  return readFault(page, key, null, act);
}

async function readFault(page, key, nth, act) {
  if (typeof key !== 'string' || typeof act !== 'function') {
    throw new TypeError('Provide a storage key and action.');
  }
  const reset = await page.evaluateHandle(([name, count]) => {
    const target = window.localStorage;
    const proto = Storage.prototype;
    const { getItem, setItem, removeItem } = proto;
    const marker = Symbol.for('nexus.readProbe');
    if (getItem[marker]) throw new Error('A read probe is already active on this page.');
    const blocked = count === null;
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
        const result = original.apply(this, args);
        if (this === target && args[0] === name) armed = true;
        return result;
      };
    }
    function read(...args) {
      if (active && armed && this === target && args[0] === name && (blocked || count === 'all' || --count === 0)) {
        fired = true;
        if (!blocked && count !== 'all') restore();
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

// Caller selects the records to check and supplies independent invariants.
// Namespace keys across identities and exclusive claims. No values appear in errors.
function checkRecords(rows, keysOf, valid) {
  if (!Array.isArray(rows) || typeof keysOf !== 'function' || typeof valid !== 'function') {
    throw new TypeError('Provide records, a key projection and a validator.');
  }
  const seen = new Set();
  for (const [index, row] of rows.entries()) {
    if (valid(row, index) !== true) throw new Error('Invalid record at index ' + index + '.');
    const keys = keysOf(row);
    if (!Array.isArray(keys) || !keys.length) throw new TypeError('Expected nonempty record keys.');
    for (const key of keys) {
      if (!(typeof key === 'string' && key.trim()) && !Number.isSafeInteger(key)) {
        throw new TypeError('Use nonempty strings or safe integers for keys.');
      }
      if (seen.has(key)) throw new Error('Duplicate record key at index ' + index + '.');
      seen.add(key);
    }
  }
  return rows.length;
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
    if (keys.length > 1) {
      await page.evaluate(() => new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error('No paint after key sequence.')), 2000);
        requestAnimationFrame(() => requestAnimationFrame(() => { clearTimeout(timer); resolve(); }));
      }));
    }
    const state = await page.evaluate(checkFocus);
    // A keyboard control can intentionally ignore pointer events. Require independent
    // visibility evidence and the caller's key-effect check, and still flag it.
    const transparent = state.pointerTransparent && state.visible === true && !state.clipped;
    if (!state.hits && !transparent) throw new Error('Focus covered at step ' + (index + 1) + '.');
    if (state.needsReview) review.push({ index, ...state });
    if (await matches(index, state) !== true) throw new Error('Unexpected key effect at step ' + (index + 1) + '.');
  }
  return review;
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

module.exports = { checkWrites, checkRetry, checkKeys, checkRecords, failReadAfterWrite, blockReads, checkFocus, textIssues, widthIssues, withPreview };
