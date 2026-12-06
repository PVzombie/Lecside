const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const extension = path.join(__dirname, '..', 'extensions', 'web-companion');
const background = fs.readFileSync(path.join(extension, 'background.js'), 'utf8');
const adapter = fs.readFileSync(path.join(extension, 'site-adapters.js'), 'utf8');

// Run the actual background worker's poll/claim path with an in-memory tab
// and local bridge. No browser, remote website, or real pairing is involved.
async function pollFixture({ remaining, transport = 0, recheck = 0, answer = {ok: true},
  afterClaim = 'ready', finalTab = 'same' }) {
  let elapsed = 0;
  let claimed = false;
  const calls = [];
  const event = {addListener() {}};
  const storage = {async setAccessLevel() {}};
  const binding = {id: 'bound', provider: 'doubao'};
  const ctx = vm.createContext({
    importScripts() {}, TextEncoder, performance: {timeOrigin: 5_000, now: () => elapsed},
    chrome: {storage: {local: storage, session: storage}, alarms: {get: async () => true, onAlarm: event},
      tabs: {onUpdated: event, onRemoved: event}, runtime: {onMessage: event, onInstalled: event, onStartup: event}},
    LessonScribeWebIdentity: {idValid: s => typeof s === 'string', LABELS: {doubao: '豆包'}},
    mockBindings: async () => [binding],
    mockProbe: async () => {
      if (claimed) elapsed += recheck;
      const reason = claimed ? afterClaim : 'ready';
      return {ready: reason === 'ready', reason};
    },
    mockPost: async (route, data) => {
      calls.push({route, body: {...data}});
      if (route !== '/v2/poll') return {ok: true};
      claimed = true;
      elapsed += transport;
      return {job: {id: 'job', target: binding.id, provider: binding.provider, text: 'Synthetic.', remainingMs: remaining}};
    },
    mockCheck: async () => ({kind: finalTab}),
    mockSend: async (_binding, route, data) => { calls.push({route, body: {...data}}); return answer; },
  });
  await vm.runInContext(background + `
    getPairing = async () => ({token: 'synthetic'});
    getBindings = mockBindings; probe = mockProbe; post = mockPost; sendTab = mockSend;
    checkTab = mockCheck; reserveJob = async () => true;
    pollBody();
  `, ctx);
  return calls;
}

test('tab probes and response transit cannot extend the original submission deadline', async () => {
  const calls = await pollFixture({remaining: 8000, transport: 500, recheck: 600});
  assert.deepEqual(calls.map(c => c.route), ['/v2/poll', 'ls-send', '/v1/ack']);
  assert.equal(calls[1].body.deadline, 5000 + 8000 - 3500);
  assert.deepEqual(calls[2].body, {id: 'job', ok: true});
});

test('a slow response, a late tab, and an already busy page are all skipped before handoff', async () => {
  for (const config of [{remaining: 8000, transport: 8100}, {remaining: 8000, recheck: 6200},
                        {remaining: 90_000, afterClaim: 'busy'}]) {
    const calls = await pollFixture(config);
    assert.deepEqual(calls.map(c => c.route), ['/v2/poll', '/v1/ack']);
    assert.deepEqual(calls.at(-1).body, {id: 'job', skipped: true});
  }
});

test('a known pre-click expiry is distinct from a submitted click without acknowledgement', async () => {
  for (const [reason, expected] of [['deadline-expired', {skipped: true}], ['draft-present', {skipped: true}],
                                    ['submission-unconfirmed', {ok: false}], ['page-blocked', {ok: false}]]) {
    const calls = await pollFixture({remaining: 90_000, answer: {ok: false, reason}});
    assert.deepEqual(calls.at(-1).body, {id: 'job', ...expected});
  }
});

test('a temporary loss of the same bound tab after claim skips only this segment', async () => {
  for (const config of [{afterClaim: 'loading'}, {afterClaim: 'refresh-page'},
                        {afterClaim: 'draft-present'}, {finalTab: 'unavailable'}]) {
    const calls = await pollFixture({remaining: 90_000, ...config});
    assert.deepEqual(calls.map(c => c.route), ['/v2/poll', '/v1/ack']);
    assert.deepEqual(calls.at(-1).body, {id: 'job', skipped: true});
  }
  const changed = await pollFixture({remaining: 90_000, finalTab: 'different'});
  assert.deepEqual(changed.map(c => c.route), ['/v2/poll', '/v1/ack']);
  assert.deepEqual(changed.at(-1).body, {id: 'job', ok: false});
});

test('binding survives a sleeping tab and extension reload, then a different chat revokes it', async () => {
  const identity = fs.readFileSync(path.join(extension, 'identity.js'), 'utf8');
  const oldUrl = 'https://www.doubao.com/chat/123456';
  const newUrl = 'https://www.doubao.com/chat/789012';
  const tab = {id: 7, url: oldUrl, title: 'Synthetic lesson', status: 'complete'};
  const event = {addListener() {}};
  const messages = [];
  const snapshots = [];
  function storage() {
    const entries = new Map();
    return {
      async setAccessLevel() {},
      async get(key) { return {[key]: entries.get(key)}; },
      async set(values) { for (const [key, value] of Object.entries(values)) entries.set(key, value); },
      async clear() { entries.clear(); },
    };
  }
  const local = storage();
  const session = storage();
  const environment = {
    URL, TextEncoder, crypto: require('node:crypto').webcrypto, performance, setTimeout, clearTimeout,
    importScripts() {},
    chrome: {
      storage: {local, session}, alarms: {get: async () => true, onAlarm: event},
      runtime: {onMessage: event, onInstalled: event, onStartup: event},
      tabs: {
        onUpdated: event, onRemoved: event,
        async get(id) { assert.equal(id, tab.id); return {...tab}; },
        async sendMessage(id, message) {
          assert.equal(id, tab.id);
          messages.push({type: message.type, url: message.expectedUrl});
          return message.type === 'ls-probe' ? {ready: true, reason: 'ready'} : {ok: true};
        },
      },
    },
    async mockPost(route, body) {
      assert.equal(route, '/v2/poll');
      snapshots.push(Array.from(body.bindings, b => ({id: b.id, ready: b.ready})));
      return {job: null};
    },
  };
  function startWorker() {
    const context = vm.createContext({...environment});
    vm.runInContext(identity, context);
    vm.runInContext(background + '\npost = mockPost;', context);
    return context;
  }
  let ctx = startWorker();
  await local.set({lessonscribe_pairing_v1: {token: 'a'.repeat(64), clientId: 'fixture'}});
  ctx.entry = {id: 'lesson', tabId: tab.id, provider: 'doubao', url: oldUrl, title: tab.title};
  await vm.runInContext('saveBindings([entry])', ctx);
  const poll = () => vm.runInContext('pollBody()', ctx);
  await poll();
  assert.deepEqual(snapshots.at(-1), [{id: 'lesson', ready: true}]);
  await session.clear();
  ctx = startWorker();
  Object.assign(tab, {url: 'about:blank', discarded: true});
  const beforeSleep = messages.length;
  await poll();
  assert.deepEqual(snapshots.at(-1), [{id: 'lesson', ready: false}]);
  assert.equal(messages.length, beforeSleep);
  Object.assign(tab, {url: oldUrl + '?utm_source=fixture', discarded: false});
  await poll();
  assert.deepEqual(snapshots.at(-1), [{id: 'lesson', ready: true}]);
  assert.deepEqual(messages.at(-1), {type: 'ls-probe', url: oldUrl});
  const beforeSwitch = messages.length;
  tab.url = newUrl;
  await poll();
  assert.deepEqual(snapshots.at(-1), []);
  assert.deepEqual(messages.slice(beforeSwitch).map(m => m.type), ['ls-deactivate']);
  tab.url = oldUrl;
  await poll();
  assert.deepEqual(snapshots.at(-1), []);
  assert.equal(messages.length, beforeSwitch + 1);
});

test('expiry after insertion clears only the untouched draft installed by this send', async () => {
  for (const userEdited of [false, true]) {
    const events = new Map();
    const editor = {
      tagName: 'TEXTAREA', value: '', isConnected: true,
      addEventListener(name, cb) { events.set(name, cb); },
      removeEventListener(name) { events.delete(name); },
    };
    let elapsed = 0;
    let clicks = 0;
    const ctx = vm.createContext({
      performance: {timeOrigin: 0, now: () => elapsed},
      setTimeout(cb) {
        elapsed = 120;
        if (userEdited) events.get('beforeinput')();
        cb();
      },
      controlsForTest: {editor, scope: {}, button: {click() { clicks++; }}},
    });
    const inject = `
      sameLocation = () => true;
      inspect = () => controlsForTest;
      findEditor = () => controlsForTest;
      hasAttachments = () => false;
      hasDraft = editor => Boolean(editor.value);
      containsTextExactly = (editor, text) => editor.value === text;
      insertPlainText = (editor, text) => { editor.value = text; return true; };
    `;
    vm.runInContext(adapter.replace('  globalThis.LessonScribeSiteAdapter', inject + '  globalThis.LessonScribeSiteAdapter'), ctx);
    const answer = await ctx.LessonScribeSiteAdapter.send('doubao', 'Synthetic.', 'test-url', () => true, 100);
    assert.equal(answer.reason, 'deadline-expired');
    assert.equal(clicks, 0);
    assert.equal(editor.value, userEdited ? 'Synthetic.' : '');
  }
});

test('a suspended page waking after expiry never touches its visible composer', async () => {
  const ctx = vm.createContext({
    performance: {timeOrigin: 5000, now: () => 4000}, get document() {throw Error('composer touched');},
  });
  vm.runInContext(adapter, ctx);
  const answer = await ctx.LessonScribeSiteAdapter.send('doubao', 'Synthetic.', 'test-url', () => true, 9000);
  assert.equal(answer.reason, 'deadline-expired');
});
