/* The only network destination of this extension is the local desktop app. */
'use strict';
importScripts('identity.js');
const Identity = globalThis.LessonScribeWebIdentity;
const BRIDGE = 'http://127.0.0.1:53271';
const PAIR_KEY = 'lessonscribe_pairing_v1';
const BIND_KEY = 'lessonscribe_bindings_v1';
const RESUME_KEY = 'lessonscribe_bound_route_digests_v2';
const SEEN_KEY = 'lessonscribe_claims_v1';
const ALARM = 'lessonscribe-poll';
const MAX_BINDINGS = 6;
const MAX_TEXT_BYTES = 128 * 1024;
const MAX_RESPONSE_BYTES = 800 * 1024;
// Comparable across the Edge worker and content-script contexts, even if
// Windows adjusts its wall clock while a request is in flight.
const clockMs = () => performance.timeOrigin + performance.now();
let storageLock = Promise.resolve();
let inFlight = null;
let pollQueued = false;
let lastContact = 0;
let lastError = '';
const readiness = new Map();

class LocalBridgeError extends Error {
  constructor(code) { super(code); this.code = code; }
}

function serialize(action) {
  const result = storageLock.then(action, action);
  storageLock = result.catch(() => {});
  return result;
}

function pairingValid(value) {
  return value && typeof value.token === 'string' && /^[a-f0-9]{64}$/.test(value.token)
    && Identity.idValid(value.clientId);
}

function bindingValid(value) {
  return value && Identity.idValid(value.id) && Number.isInteger(value.tabId) && value.tabId >= 0
    && Identity.matches(value.url, value.provider, value.url) && typeof value.title === 'string';
}

async function ensureAlarm() {
  if (!(await chrome.alarms.get(ALARM))) {
    // Current Edge supports a 30-second minimum; active tab heartbeats are faster.
    await chrome.alarms.create(ALARM, { periodInMinutes: 0.5 });
  }
}

const initialized = (async () => {
  // The bearer is available only to extension-origin pages, never content scripts.
  // Do not silently store it in a less restrictive area on an older browser.
  if (typeof chrome.storage.local.setAccessLevel !== 'function' || !chrome.storage.session) {
    throw new LocalBridgeError('unsupported-browser');
  }
  await chrome.storage.local.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' });
  if (typeof chrome.storage.session.setAccessLevel === 'function') {
    await chrome.storage.session.setAccessLevel({ accessLevel: 'TRUSTED_CONTEXTS' });
  }
  await ensureAlarm();
})();
initialized.catch(() => { lastError = 'unsupported-browser'; });

async function getPairing() {
  await initialized;
  const state = (await chrome.storage.local.get(PAIR_KEY))[PAIR_KEY];
  return pairingValid(state) ? state : null;
}

async function routeDigest(pairing, provider, url) {
  const expected = Identity.identify(url);
  if (!pairing || expected?.provider !== provider) return null;
  // Never persist the URL, chat title or classroom text outside this browser
  // session. A token-bound digest allows only the explicitly authorized
  // exact route in the original tab to recover after an extension reload.
  const bytes = new TextEncoder().encode(pairing.token + '\0' + provider + '\0' + expected.url);
  const buffer = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(buffer), byte => byte.toString(16).padStart(2, '0')).join('');
}

function resumeValid(value) {
  return value && Identity.idValid(value.id) && Number.isInteger(value.tabId) && value.tabId >= 0
    && Object.hasOwn(Identity.LABELS, value.provider) && typeof value.routeDigest === 'string'
    && /^[a-f0-9]{64}$/.test(value.routeDigest);
}

async function getBindings() {
  await initialized;
  const pairing = await getPairing();
  if (!pairing) return [];
  const saved = (await chrome.storage.session.get(BIND_KEY))[BIND_KEY];
  const resume = (await chrome.storage.local.get(RESUME_KEY))[RESUME_KEY];
  const session = Array.isArray(saved) ? saved.filter(bindingValid).slice(0, MAX_BINDINGS)
    .map(binding => ({ ...binding, url: Identity.identify(binding.url).url })) : [];
  // Legacy session-only bindings are valid for the running browser session.
  // New bindings commit to the restricted local digest store as well.
  if (resume === undefined) return session;
  if (!Array.isArray(resume)) return [];
  return Promise.all(resume.filter(resumeValid).slice(0, MAX_BINDINGS).map(async record => {
    const cached = session.find(value => value.id === record.id && value.tabId === record.tabId
      && value.provider === record.provider);
    if (cached && await routeDigest(pairing, record.provider, cached.url) === record.routeDigest) {
      return { ...cached, routeDigest: record.routeDigest };
    }
    // Do not search other tabs or transfer a binding by title. A reopened
    // original tab must establish the same canonical URL before activation.
    try {
      const tab = await chrome.tabs.get(record.tabId);
      const identity = Identity.identify(tab?.url);
      if (identity?.provider === record.provider &&
          await routeDigest(pairing, record.provider, identity.url) === record.routeDigest) {
        return { ...record, url: identity.url, title: Identity.safeTitle(tab.title, record.provider) };
      }
    } catch (_) { /* loading or temporarily unavailable; keep the inert record */ }
    return { ...record, url: null, title: Identity.LABELS[record.provider] };
  }));
}

async function saveBindings(next) {
  const pairing = await getPairing();
  if (!pairing) throw new LocalBridgeError('pair-first');
  const durable = [];
  const session = [];
  for (const binding of next) {
    const digest = binding.url ? await routeDigest(pairing, binding.provider, binding.url) : binding.routeDigest;
    const record = { id: binding.id, tabId: binding.tabId, provider: binding.provider, routeDigest: digest };
    if (!resumeValid(record)) throw new LocalBridgeError('invalid');
    durable.push(record);
    if (bindingValid(binding)) session.push({ ...binding, routeDigest: digest });
  }
  // The local digest list is authoritative. Readers cannot resurrect an
  // explicitly revoked binding from an old/missing session cache.
  await chrome.storage.local.set({ [RESUME_KEY]: durable });
  await chrome.storage.session.set({ [BIND_KEY]: session });
}

async function updateBindings(change) {
  return serialize(async () => {
    const bindings = await getBindings();
    const next = change(bindings);
    await saveBindings(next);
    return next;
  });
}

async function reserveJob(id) {
  return serialize(async () => {
    const raw = (await chrome.storage.session.get(SEEN_KEY))[SEEN_KEY];
    const seen = Array.isArray(raw) ? raw.filter(Identity.idValid) : [];
    if (seen.includes(id)) return false;
    // Record the claim before interacting with the site. A crashed extension
    // must not later repeat a send whose outcome was not acknowledged.
    await chrome.storage.session.set({ [SEEN_KEY]: [...seen.slice(-255), id] });
    return true;
  });
}

async function readBoundedJSON(response) {
  if (!response.body) throw new LocalBridgeError('bad-response');
  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let count = 0;
  let value = '';
  try {
    while (true) {
      const { value: chunk, done } = await reader.read();
      if (done) break;
      count += chunk.byteLength;
      if (count > MAX_RESPONSE_BYTES) throw new LocalBridgeError('bad-response');
      value += decoder.decode(chunk, { stream: true });
    }
    value += decoder.decode();
    return JSON.parse(value);
  } catch (_) {
    try { await reader.cancel(); } catch (_) { /* already closed */ }
    throw new LocalBridgeError('bad-response');
  } finally {
    reader.releaseLock();
  }
}

async function post(path, body, token = null) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 6000);
  const headers = { 'Content-Type': 'application/json' };
  if (token) headers.Authorization = `Bearer ${token}`;
  try {
    const response = await fetch(BRIDGE + path, {
      method: 'POST', headers, body: JSON.stringify(body), signal: controller.signal,
      credentials: 'omit', cache: 'no-store', redirect: 'error', referrerPolicy: 'no-referrer',
    });
    if (!response.ok) {
      const code = response.status === 404 && path === '/v2/poll' ? 'desktop-update'
        : response.status === 401 ? 'auth' : response.status === 403
        ? (path === '/v1/pair-auto' ? 'auto-not-armed' : 'bad-code')
        : response.status === 429 ? 'rate-limit' : response.status === 409 ? 'stale' : 'bridge-error';
      throw new LocalBridgeError(code);
    }
    return await readBoundedJSON(response);
  } catch (error) {
    if (error instanceof LocalBridgeError) throw error;
    throw new LocalBridgeError('offline');
  } finally { clearTimeout(timeout); }
}

async function sendTab(binding, type, fields = {}) {
  const limit = type === 'ls-send' ? 25_000 : 4000;
  let timer;
  try {
    return await Promise.race([
      chrome.tabs.sendMessage(binding.tabId, {
        type, bindingId: binding.id, provider: binding.provider, expectedUrl: binding.url, ...fields,
      }, { frameId: 0 }),
      new Promise((_, reject) => { timer = setTimeout(() => reject(new LocalBridgeError('tab-timeout')), limit); }),
    ]);
  } finally { clearTimeout(timer); }
}

async function detach(binding) {
  readiness.delete(binding.id);
  try { await sendTab(binding, 'ls-deactivate'); } catch (_) { /* navigation/closed */ }
}

async function removeBinding(id) {
  let removed = [];
  await updateBindings(bindings => {
    removed = bindings.filter(binding => binding.id === id);
    return bindings.filter(binding => binding.id !== id);
  });
  for (const binding of removed) await detach(binding);
}

function concreteUrl(value) {
  if (typeof value !== 'string' || !value.trim()) return false;
  try {
    const url = new URL(value);
    // Chromium may temporarily publish these during reloads, error pages or
    // when a discarded tab is recreated. They are not evidence of navigation
    // to another destination, and also never qualify for a send.
    return !(url.href === 'about:blank' || url.href === 'about:srcdoc' || url.protocol === 'chrome-error:');
  } catch (_) { return false; }
}

async function invalidateTab(tabId, candidateUrl, removed = false) {
  if (!removed && !concreteUrl(candidateUrl)) return false;
  let stale = [];
  await updateBindings(bindings => {
    stale = bindings.filter(binding => binding.tabId === tabId
      && (removed || !Identity.matches(candidateUrl, binding.provider, binding.url)));
    return bindings.filter(binding => !stale.includes(binding));
  });
  for (const binding of stale) await detach(binding);
  return stale.length > 0;
}

// A temporary tab lookup failure, reload or discard is not an unbind. Only a
// concrete different destination may revoke the user's selected conversation.
async function checkTab(binding) {
  try {
    const tab = await chrome.tabs.get(binding.tabId);
    if (!tab || tab.discarded || tab.frozen || !concreteUrl(tab.url)) {
      return { kind: 'unavailable', reason: 'tab-unavailable' };
    }
    if ((tab.status && tab.status !== 'complete') || tab.pendingUrl) {
      return { kind: 'unavailable', reason: 'loading' };
    }
    if (!binding.url) {
      // After full extension reload there may only be a route digest. A
      // completed different destination is revocable; an exact match is
      // rehydrated on the next getBindings(), never submitted while inert.
      const digest = await routeDigest(await getPairing(), binding.provider, tab.url);
      return digest && digest === binding.routeDigest
        ? { kind: 'unavailable', reason: 'checking' } : { kind: 'different' };
    }
    if (!Identity.matches(tab.url, binding.provider, binding.url)) return { kind: 'different' };
    return { kind: 'same' };
  } catch (_) { return { kind: 'unavailable', reason: 'tab-unavailable' }; }
}

function safeReason(reason) {
  return typeof reason === 'string' && /^[a-z0-9-]{1,64}$/.test(reason) ? reason : 'adapter-error';
}

async function probe(binding, activate) {
  const tab = await checkTab(binding);
  if (tab.kind === 'different') return null;
  if (tab.kind !== 'same') return { ready: false, reason: tab.reason };
  try {
    if (activate) {
      const activation = await sendTab(binding, 'ls-activate');
      if (!activation || activation.ok !== true) return { ready: false, reason: 'adapter-error' };
    }
    const result = await sendTab(binding, 'ls-probe');
    return { ready: result?.ready === true, reason: safeReason(result?.reason) };
  } catch (_) { return { ready: false, reason: 'refresh-page' }; }
}

function validJob(job) {
  return job && Object.keys(job).length === 5 && Identity.idValid(job.id) && Identity.idValid(job.target)
    && Number.isSafeInteger(job.remainingMs) && job.remainingMs > 0
    && Object.hasOwn(Identity.LABELS, job.provider) && typeof job.text === 'string' && job.text.trim()
    && !job.text.includes('\0') && new TextEncoder().encode(job.text).byteLength <= MAX_TEXT_BYTES;
}

async function pollBody() {
  const pairing = await getPairing();
  if (!pairing) return;
  const bindings = await getBindings();
  const probes = await Promise.all(bindings.map(async binding => ({ binding, state: await probe(binding, true) })));
  for (const { binding, state } of probes) {
    if (!state) await removeBinding(binding.id);
    else readiness.set(binding.id, state);
  }
  // Re-read after probing: a popup may have unbound or re-paired meanwhile.
  const currentPairing = await getPairing();
  if (!currentPairing || currentPairing.token !== pairing.token) return;
  const active = await getBindings();
  // Preserve unavailable bindings on the wire with ready=false, including
  // a newly bound conversation that appeared during this asynchronous poll.
  // A missing probe is not an implicit unbind or authorisation to send.
  const wire = active.map(binding => ({ id: binding.id, provider: binding.provider, title: binding.title,
    ready: probes.find(item => item.binding.id === binding.id)?.state?.ready === true }));
  const pollStarted = clockMs();
  const result = await post('/v2/poll', { bindings: wire }, pairing.token);
  lastContact = Date.now();
  lastError = '';
  if (!result || !Object.hasOwn(result, 'job')) throw new LocalBridgeError('bad-response');
  const job = result.job;
  if (job === null) return;
  if (!validJob(job)) throw new LocalBridgeError('bad-response');
  // Start the desktop's remaining budget BEFORE the poll reached the server.
  // Time spent in transit or rechecking tab identity must not renew it.
  const deadline = pollStarted + Math.min(18_000, job.remainingMs - 3500);
  let ok = false;
  let skipped = false;
  try {
    // The server claims a job once; the extension also reserves it once.
    // Recheck authorization just before the one allowed UI submission.
    const first = await reserveJob(job.id);
    const latest = await getPairing();
    const binding = (await getBindings()).find(item => item.id === job.target && item.provider === job.provider);
    if (first && latest?.token === pairing.token && binding) {
      const state = await probe(binding, true);
      const tab = await checkTab(binding);
      const stillBound = (await getBindings()).some(item => item.id === binding.id);
      const stillPaired = (await getPairing())?.token === pairing.token;
      if (stillBound && stillPaired && state && tab.kind !== 'different') {
        // No ls-send has reached the page yet. A transient reload, tab sleep
        // or an occupied composer can skip this segment without stopping class.
        // The adapter can need up to 1.6s for the Send control to enable.
        if (tab.kind !== 'same' || !state.ready || clockMs() + 2000 >= deadline) skipped = true;
        else {
          const answer = await sendTab(binding, 'ls-send', { jobId: job.id, text: job.text, deadline });
          ok = answer?.ok === true;
          // The adapter returns these reasons only before its one Send click.
          skipped = !ok && ['busy', 'deadline-expired', 'draft-present'].includes(answer?.reason);
          readiness.set(binding.id, { ready: false, reason: ok ? 'busy' : safeReason(answer?.reason) });
        }
      }
    }
  } catch (_) { ok = false; }
  // Never retry an uncertain browser click or an acknowledgment.
  await post('/v1/ack', skipped ? { id: job.id, skipped: true } : { id: job.id, ok }, pairing.token);
}

function pollOnce() {
  if (inFlight) { pollQueued = true; return inFlight; }
  inFlight = pollBody().catch(error => {
    lastError = error instanceof LocalBridgeError ? error.code : 'bridge-error';
  }).finally(() => {
    inFlight = null;
    // A binding or close event arriving during an earlier poll must have a
    // follow-up snapshot even if the popup closes before another heartbeat.
    if (pollQueued) { pollQueued = false; void pollOnce(); }
  });
  return inFlight;
}

async function getActiveTab() {
  try {
    const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
    if (tabs.length !== 1 || !Number.isInteger(tabs[0].id)) return null;
    const target = Identity.identify(tabs[0].url);
    return target ? { tabId: tabs[0].id, provider: target.provider, url: target.url,
      title: Identity.safeTitle(tabs[0].title, target.provider) } : null;
  } catch (_) {
    // Losing browser focus (e.g. saving in the desktop app) is not a
    // pairing/binding failure; only the current-tab selector is unavailable.
    return null;
  }
}

async function pair(code, automatic = false) {
  await initialized;
  if (!automatic && (typeof code !== 'string' || !/^\d{8}$/.test(code))) return { ok: false, code: 'invalid-code' };
  const clientId = (await getPairing())?.clientId || crypto.randomUUID();
  // No background or automatic request opens a pairing window. This branch is
  // invoked only by the user's explicit extension popup button.
  const response = automatic ? await post('/v1/pair-auto', { client_id: clientId })
    : await post('/v1/pair', { code, client_id: clientId });
  const next = { token: response?.token, clientId };
  if (!pairingValid(next)) throw new LocalBridgeError('bad-response');
  // Changing the paired desktop app does not carry over chat authorization.
  let oldBindings = [];
  await serialize(async () => {
    oldBindings = await getBindings();
    await chrome.storage.session.remove([BIND_KEY, SEEN_KEY]);
    await chrome.storage.local.set({ [PAIR_KEY]: next, [RESUME_KEY]: [] });
  });
  for (const item of oldBindings) await detach(item);
  lastContact = Date.now();
  lastError = '';
  void pollOnce();
  return { ok: true };
}

async function bind() {
  const pairing = await getPairing();
  if (!pairing) return { ok: false, code: 'pair-first' };
  const tab = await getActiveTab();
  if (!tab) return { ok: false, code: 'not-existing-chat' };
  const existing = (await getBindings()).find(item => item.tabId === tab.tabId && item.url === tab.url);
  const entry = existing || { ...tab, id: crypto.randomUUID() };
  const state = await probe(entry, false);
  if (!state?.ready) return { ok: false, code: state?.reason || 'not-existing-chat' };
  if ((await checkTab(entry)).kind !== 'same') return { ok: false, code: 'tab-unavailable' };
  let replaced = [];
  await serialize(async () => {
    if ((await getPairing())?.token !== pairing.token) throw new LocalBridgeError('pair-first');
    const bindings = await getBindings();
    replaced = bindings.filter(item => item.tabId === entry.tabId && item.id !== entry.id);
    const rest = bindings.filter(item => item.tabId !== entry.tabId);
    if (rest.length >= MAX_BINDINGS) throw new LocalBridgeError('too-many-bindings');
    await saveBindings([...rest, entry]);
  });
  for (const item of replaced) await detach(item);
  const confirmed = await probe(entry, true);
  if (!confirmed) {
    await removeBinding(entry.id);
    return { ok: false, code: 'not-existing-chat' };
  }
  // The user has just explicitly bound a verified chat. A temporary failure
  // between the first probe and content-script activation must not erase it.
  readiness.set(entry.id, confirmed);
  void pollOnce();
  return { ok: true, id: entry.id };
}

async function unpair() {
  const pairing = await getPairing();
  let bindings = [];
  await serialize(async () => {
    bindings = await getBindings();
    await chrome.storage.session.remove([BIND_KEY, SEEN_KEY]);
    await chrome.storage.local.remove([PAIR_KEY, RESUME_KEY]);
  });
  for (const item of bindings) await detach(item);
  if (pairing) {
    try { await post('/v1/poll', { bindings: [] }, pairing.token); } catch (_) { /* app offline */ }
  }
  lastContact = 0;
  lastError = '';
  return { ok: true };
}

async function popupState() {
  const pairing = await getPairing();
  const bindings = await getBindings();
  const active = await getActiveTab();
  const connected = !!pairing && Date.now() - lastContact <= 45_000 && !lastError;
  if (pairing) void pollOnce();
  return {
    ok: true, paired: !!pairing, connected, error: lastError,
    current: active ? { provider: active.provider, title: active.title } : null,
    bindings: bindings.map(item => ({
      id: item.id, provider: item.provider, title: item.title,
      ready: readiness.get(item.id)?.ready === true, reason: readiness.get(item.id)?.reason || 'checking',
      current: !!active && active.tabId === item.tabId && active.url === item.url,
    })),
  };
}

function fromPopup(sender) {
  return sender?.id === chrome.runtime.id && !sender.tab && sender.url === chrome.runtime.getURL('popup.html');
}

async function fromBoundTab(sender) {
  if (sender?.id !== chrome.runtime.id || sender.frameId !== 0 || !Number.isInteger(sender.tab?.id)) return null;
  const binding = (await getBindings()).find(item => item.tabId === sender.tab.id);
  if (!binding) return null;
  const tab = await checkTab(binding);
  if (tab.kind === 'different') {
    await removeBinding(binding.id);
    void pollOnce();
    return null;
  }
  // Old documents may still deliver a heartbeat during reload/SPA navigation.
  // A stale sender is not authority to invalidate a currently bound tab.
  // If its URL still matches but lookup is temporarily unavailable, keep the
  // heartbeat alive; probe/checkTab will keep all sends blocked meanwhile.
  if (!Identity.matches(sender.url, binding.provider, binding.url)) return null;
  return binding;
}

async function handle(message, sender) {
  await initialized;
  if (!message || typeof message !== 'object' || typeof message.type !== 'string') return { ok: false, code: 'invalid' };
  if (fromPopup(sender)) {
    switch (message.type) {
      case 'ls-popup-state': return popupState();
      case 'ls-pair-auto': return pair(null, true);
      case 'ls-pair': return pair(message.code);
      case 'ls-bind': return bind();
      case 'ls-unbind':
        if (!Identity.idValid(message.id)) return { ok: false, code: 'invalid' };
        await removeBinding(message.id);
        void pollOnce();
        return { ok: true };
      case 'ls-unpair': return unpair();
      default: return { ok: false, code: 'invalid' };
    }
  }
  // No arbitrary requests from a site content script; only its own bound-tab heartbeat.
  if (message.type !== 'ls-hello' && message.type !== 'ls-heartbeat') return { ok: false, code: 'unauthorized' };
  const binding = await fromBoundTab(sender);
  if (!binding) return { ok: true, bound: false };
  void pollOnce();
  return { ok: true, bound: true, bindingId: binding.id, provider: binding.provider, expectedUrl: binding.url };
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  handle(message, sender).then(respond).catch(error => respond({
    ok: false, code: error instanceof LocalBridgeError ? error.code : 'bridge-error',
  }));
  return true;
});
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === ALARM) void pollOnce(); });
chrome.runtime.onInstalled.addListener(() => { void initialized.then(ensureAlarm).then(pollOnce).catch(() => {}); });
chrome.runtime.onStartup.addListener(() => { void initialized.then(ensureAlarm).then(pollOnce).catch(() => {}); });
chrome.tabs.onUpdated.addListener((_tabId, change) => {
  if (change.url !== undefined || change.status === 'complete' || change.status === 'loading' ||
      change.discarded !== undefined || change.frozen !== undefined) {
    // An update may report an intermediate URL while reloading or may reach
    // this worker after another navigation. Re-read the actual current tab;
    // a completed different destination revokes, temporary loading does not.
    void pollOnce();
  }
});
chrome.tabs.onRemoved.addListener(tabId => {
  void invalidateTab(tabId, undefined, true).then(changed => { if (changed) void pollOnce(); }).catch(() => {});
});
