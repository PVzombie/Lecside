import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import {
  SearchQuota, QuotaStore, validateInput, readConfig, chinaDay, sanitizeResultUrl,
  sanitizeResults, performSearch, handleWorkerRequest,
} from "../src/worker.mjs";

const NOW = Date.parse("2026-12-06T12:30:00+08:00");
const SECRET = "mock-secret-not-a-real-key";
const UUID = "12345678-1234-4234-8234-123456789abc";
const UUID2 = "12345678-1234-4234-8234-123456789abd";
const UUID3 = "12345678-1234-4234-8234-123456789abe";
const ENV = Object.freeze({
  SEARCH_ENABLED: "true",
  SEARCH_EXPIRES_AT: "2099-12-20T00:00:00+08:00",
  ZHIHU_ACCESS_SECRET: SECRET,
});
function code(error) { return error?.code; }
function expectCode(fn, expected) { assert.throws(fn, error => code(error) === expected); }
function expectRejection(promise, expected) { return assert.rejects(promise, error => code(error) === expected); }
function config(overrides = {}) { return { ...readConfig(ENV, NOW), ...overrides }; }
function providerData(Data, Code = 0) { return Response.json({ Code, Message: "mock provider response", Data }); }
function quota(remaining = 95) {
  return providerData([{ APIID: "zhihu_search", TotalQuota: 100, TotalUsed: 100 - remaining, RemainingQuota: remaining }]);
}
const RESULT = {
  Title: "<em>LayerNorm</em> 与 BatchNorm",
  AuthorName: "示例作者",
  ContentText: "第一句。<b>第二句</b>。",
  Url: "https://www.zhihu.com/question/123/answer/456?utm_medium=openapi_platform&utm_source=xyz",
};
function searchResult(items = [RESULT]) { return providerData({ Items: items }); }
function request(input, options = {}) {
  return new Request("https://service.example/v1/zhihu-search", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(input),
    ...options,
  });
}
function internalRequest(input) {
  return new Request("https://internal.invalid/request", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(input),
  });
}
async function assertError(response, expected, status, diagnostic) {
  assert.deepEqual(await response.json(), { ok: false, error: expected, ...(diagnostic ? { diagnostic } : {}) });
  if (status) assert.equal(response.status, status);
  assert.equal(response.headers.get("cache-control"), "no-store");
}
function createStorage() {
  const db = new DatabaseSync(":memory:");
  const sql = {
    exec(statement, ...params) {
      const rows = db.prepare(statement).all(...params);
      return {
        one() { assert.equal(rows.length, 1); return rows[0]; },
        toArray() { return rows; },
      };
    },
  };
  return {
    db,
    sql,
    transactionSync(fn) {
      db.exec("BEGIN IMMEDIATE");
      try {
        const result = fn();
        db.exec("COMMIT");
        return result;
      } catch (error) {
        db.exec("ROLLBACK");
        throw error;
      }
    },
  };
}
function makeObject(storage, env = ENV, fetchImpl = async url => new URL(url).pathname.endsWith("/quota") ? quota() : searchResult(), clock = () => NOW) {
  return new SearchQuota({ storage }, env, { fetchImpl, clock });
}

test("disabled, unconfigured, expired and oversized configuration fail closed; approved defaults", () => {
  expectCode(() => readConfig({}, NOW), "service_disabled");
  expectCode(() => readConfig({ ...ENV, ZHIHU_ACCESS_SECRET: "" }, NOW), "service_disabled");
  expectCode(() => readConfig({ ...ENV, ZHIHU_ACCESS_SECRET: "a b" }, NOW), "service_disabled");
  expectCode(() => readConfig({ ...ENV, SEARCH_EXPIRES_AT: "" }, NOW), "service_disabled");
  expectCode(() => readConfig({ ...ENV, SEARCH_EXPIRES_AT: "2099-12-20T00:00:00" }, NOW), "service_disabled");
  expectCode(() => readConfig({ ...ENV, SEARCH_EXPIRES_AT: "2026-12-06T12:30:00+08:00" }, NOW), "service_expired");
  expectCode(() => readConfig({ ...ENV, CLIENT_DAILY_LIMIT: "31" }, NOW), "service_disabled");
  expectCode(() => readConfig({ ...ENV, GLOBAL_DAILY_LIMIT: "1001" }, NOW), "service_disabled");
  expectCode(() => readConfig({ ...ENV, GLOBAL_TOTAL_LIMIT: "10001" }, NOW), "service_disabled");
  const c = config();
  assert.deepEqual([c.clientDay, c.globalDay, c.globalTotal, c.clientMinute].map(Number), [20, 300, 3000, 3]);
});

test("query accepts only one explicit short line, canonical UUID and exactly two input fields", () => {
  assert.deepEqual(validateInput({ query: "  Transformer  的 LayerNorm ", client_id: UUID.toUpperCase() }), {
    query: "Transformer 的 LayerNorm", client_id: UUID,
  });
  assert.equal(validateInput({ query: "🌱".repeat(120), client_id: UUID }).query.length, 240);
  for (const value of [
    { query: "", client_id: UUID }, { query: "   ", client_id: UUID },
    { query: "控制\n回车", client_id: UUID }, { query: "bad\u0000", client_id: UUID },
    { query: "\ud800", client_id: UUID },
    { query: "字".repeat(121), client_id: UUID }, { query: "a", client_id: "invalid" },
    { query: "a", client_id: UUID, recording: "anything" },
    { query: "a", client_id: UUID.replace("-4", "-3") }, { query: 42, client_id: UUID },
  ]) expectCode(() => validateInput(value), "bad_request");
});

test("return only official Zhihu HTTPS content links and compact plain-text fields", () => {
  const hostileItems = [
    RESULT,
    { ...RESULT, Url: "http://www.zhihu.com/question/1" },
    { ...RESULT, Url: "https://www.zhihu.com.evil.example/question/1" },
    { ...RESULT, Url: "https://www.zhihu.com:444/question/1" },
    { ...RESULT, Url: "https://other.example/question/1" },
    { ...RESULT, Url: "https://www.zhihu.com/redirect?to=https://other.example" },
    { ...RESULT, Url: "https://user@www.zhihu.com/question/1" },
    { ...RESULT, Url: "https://zhuanlan.zhihu.com/p/567?utm_medium=openapi_platform&url=https://other.example" },
    { ...RESULT, Url: "https://www.zhihu.com/question/123/answer/456?utm_medium=duplicate" },
    { ...RESULT, Url: "https://www.zhihu.com/question/99", ContentText: "&lt;b&gt;文本&lt;/b&gt; &amp; " + "植".repeat(500), Title: "Title\u202e" },
  ];
  const out = sanitizeResults(hostileItems);
  assert.equal(out.length, 3);
  assert.equal(out[0].title, "LayerNorm 与 BatchNorm");
  assert.equal(out[0].summary, "第一句。 第二句 。");
  assert.equal(out[0].author, "示例作者");
  assert.match(out[1].url, /^https:\/\/zhuanlan\.zhihu\.com\/p\/567\?utm_medium=openapi_platform$/);
  assert.equal(out[2].title, "Title");
  assert.equal([...out[2].summary].length, 240);
  assert(!out[2].summary.includes("<b>"));
  assert.equal(sanitizeResultUrl("https://www.zhihu.com/answer/789#secret"), "https://www.zhihu.com/answer/789");
  assert.equal(sanitizeResultUrl("https://www.zhihu.com/question/89"), "https://www.zhihu.com/question/89");
  assert.equal(sanitizeResultUrl("https://www.zhihu.com/question/89?utm_medium=a&utm_medium=b&utm_source=ok"), "https://www.zhihu.com/question/89?utm_source=ok");
  assert.equal(sanitizeResults(Array.from({ length: 10 }, (_, i) => ({ ...RESULT, Url: "https://www.zhihu.com/question/" + (i + 1) }))).length, 5);
});

test("fixed official quota and search endpoint, correct query/headers, one request each, sanitized result", async () => {
  const calls = [];
  const query = "LayerNorm 与 BatchNorm & 中文";
  const actual = await performSearch(query, config(), async (url, opts) => {
    calls.push({ url: new URL(url), opts });
    return calls.length === 1 ? quota() : searchResult();
  }, () => NOW);
  assert.equal(calls.length, 2);
  assert.equal(calls[0].url.origin, "https://developer.zhihu.com");
  assert.equal(calls[0].url.pathname, "/api/v1/quota");
  assert.equal(calls[0].url.searchParams.get("APIIDs"), "zhihu_search");
  assert.equal(calls[1].url.pathname, "/api/v1/content/zhihu_search");
  assert.equal(calls[1].url.searchParams.get("Query"), query);
  assert.equal(calls[1].url.searchParams.get("Count"), "5");
  for (const call of calls) {
    assert.equal(call.opts.method, "GET");
    assert.equal(call.opts.redirect, "manual");
    assert.equal(call.opts.headers.authorization, "Bearer " + SECRET);
    assert.equal(call.opts.headers["x-request-timestamp"], String(Math.floor(NOW / 1000)));
  }
  assert.deepEqual(actual, sanitizeResults([RESULT]));
});

test("unknown, depleted, inconsistent or near-exhausted official free quota never triggers a paid search attempt", async () => {
  for (const [response, expected] of [
    [quota(0), "quota_exhausted"],
    [quota(5), "quota_exhausted"],
    [providerData([{ APIID: "zhihu_search", TotalQuota: 100, TotalUsed: 100, RemainingQuota: 99 }]), "quota_exhausted"],
    [providerData([]), "upstream_unavailable"],
    [providerData([{ APIID: "zhihu_search", TotalQuota: 100, TotalUsed: 1, RemainingQuota: "99" }]), "upstream_unavailable"],
    [providerData([{ APIID: "global_search", TotalQuota: 100, TotalUsed: 0, RemainingQuota: 100 }]), "upstream_unavailable"],
    [providerData([{ APIID: "zhihu_search", TotalQuota: 100, TotalUsed: 0, RemainingQuota: 100 }, { APIID: "zhihu_search", TotalQuota: 100, TotalUsed: 0, RemainingQuota: 100 }]), "upstream_unavailable"],
  ]) {
    let attempts = 0;
    await expectRejection(performSearch("a", config(), async () => { attempts++; return response; }, () => NOW), expected);
    assert.equal(attempts, 1);
  }
});

test("provider errors are normalized, no retries, no private messages returned", async () => {
  const codes = [
    [new Response("private details", { status: 401 }), "upstream_auth"],
    [new Response("private details", { status: 429 }), "rate_limit"],
    [providerData(null, 20001), "upstream_auth"],
    [providerData(null, 30001), "rate_limit"],
    [providerData(null, 90001), "upstream_unavailable"],
    [providerData({ Items: [] }, "0"), "upstream_unavailable"],
    [new Response("malformed"), "upstream_unavailable"],
    [new Response("x".repeat(64 * 1024 + 1)), "upstream_unavailable"],
  ];
  for (const [response, expected] of codes) {
    let attempts = 0;
    await expectRejection(performSearch("a", config(), async () => { attempts++; return response; }, () => NOW), expected);
    assert.equal(attempts, 1);
  }
  let calls = 0;
  await expectRejection(performSearch("a", config(), async () => {
    calls++;
    return calls === 1 ? quota() : providerData(null, 90001);
  }, () => NOW), "upstream_unavailable");
  assert.equal(calls, 2);
});

test("single combined upstream timeout aborts and normalizes the failure", async () => {
  const promise = performSearch("a", config(), async (_url, options) => {
    return new Promise((_resolve, reject) => options.signal.addEventListener("abort", () => reject(new Error("sensitive mock request")), { once: true }));
  }, () => NOW, 15);
  await expectRejection(promise, "upstream_timeout");
});

test("date is China time, not UTC", () => {
  assert.equal(chinaDay(Date.parse("2026-12-06T15:59:59Z")), "2026-12-06");
  assert.equal(chinaDay(Date.parse("2026-12-06T16:00:00Z")), "2026-12-07");
});

test("SQLite atomic reservations enforce minute, client day, global day and event lifetime caps", () => {
  const storage = createStorage();
  const store = new QuotaStore(storage);
  const limits = config({ clientMinute: 1, clientDay: 2, globalDay: 3, globalTotal: 4 });
  const lastMinute = Date.parse("2026-12-06T23:58:00+08:00");
  assert.equal(store.reserve("a", limits, lastMinute), null);
  assert.equal(store.reserve("a", limits, lastMinute), "rate_limit");
  assert.equal(store.reserve("a", limits, lastMinute + 60_000), null);
  assert.equal(store.reserve("a", limits, lastMinute + 60_000), "client_daily_quota");
  assert.equal(store.reserve("b", limits, lastMinute + 60_000), null);
  assert.equal(store.reserve("c", limits, lastMinute + 60_000), "daily_quota");
  // Reconstructing the object does not reset persisted event counts.
  const restarted = new QuotaStore(storage);
  assert.equal(restarted.reserve("a", limits, lastMinute + 120_000), null);
  assert.equal(restarted.reserve("b", limits, lastMinute + 120_000), "quota_exhausted");
  const state = storage.sql.exec("SELECT day, daily_used, total_used FROM quota_state").one();
  assert.deepEqual({ ...state }, { day: "2026-12-07", daily_used: 1, total_used: 4 });
  assert.deepEqual(storage.sql.exec("SELECT client_hash FROM installation_usage").toArray().map(x => x.client_hash), ["a"]);
});

test("public worker rejects unexpected routes/methods, content types, fields and oversized JSON without provider requests", async () => {
  let forwarded = 0;
  const env = { ...ENV, QUOTA_COUNTER: { idFromName() { return 1; }, get() { return { fetch() { forwarded++; } }; } } };
  await assertError(await handleWorkerRequest(new Request("https://service.example/anything"), env), "not_found", 404);
  await assertError(await handleWorkerRequest(new Request("https://service.example/v1/zhihu-search"), env), "method_not_allowed", 405);
  await assertError(await handleWorkerRequest(new Request("https://service.example/v1/zhihu-search?query=a", { method: "POST" }), env), "not_found", 404);
  await assertError(await handleWorkerRequest(request({ query: "a", client_id: UUID }, { headers: { "content-type": "text/plain" } }), env), "bad_request", 400);
  await assertError(await handleWorkerRequest(request({ query: "a", client_id: UUID, upstream: "https://other.example" }), env), "bad_request", 400);
  await assertError(await handleWorkerRequest(request({ query: "a", client_id: UUID }, { body: "x".repeat(4097) }), env), "bad_request", 400);
  await assertError(await handleWorkerRequest(request({ query: "a", client_id: UUID }), { ...env, SEARCH_ENABLED: "false" }), "service_disabled", 503);
  assert.equal(forwarded, 0);
});

test("end-to-end Worker + Durable Object, capped results, counts only hashed UUID, no stored query/secret", async () => {
  const storage = createStorage();
  let providerCalls = 0;
  const env = { ...ENV, CLIENT_DAILY_LIMIT: "1" };
  const object = makeObject(storage, env, async url => { providerCalls++; return new URL(url).pathname.endsWith("/quota") ? quota() : searchResult(); });
  const workerEnv = {
    ...env,
    QUOTA_COUNTER: {
      idFromName(name) { assert.equal(name, "zhihu-search-budget-v1"); return 1; },
      get(id) { assert.equal(id, 1); return { fetch: (url, opts) => object.fetch(new Request(url, opts)) }; },
    },
  };
  const query = "用户只确认的公开知识关键词";
  const response = await handleWorkerRequest(request({ query, client_id: UUID }), workerEnv);
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { ok: true, results: sanitizeResults([RESULT]) });
  assert.equal(response.headers.get("cache-control"), "no-store");
  assert.equal(response.headers.get("access-control-allow-origin"), null);
  await assertError(await handleWorkerRequest(request({ query, client_id: UUID }), workerEnv), "client_daily_quota", 429);
  assert.equal(providerCalls, 2);
  const dump = JSON.stringify({
    counters: storage.sql.exec("SELECT * FROM quota_state").toArray(),
    clients: storage.sql.exec("SELECT * FROM installation_usage").toArray(),
  });
  assert(!dump.includes(query));
  assert(!dump.includes(UUID));
  assert(!dump.includes(SECRET));
  assert.match(storage.sql.exec("SELECT client_hash FROM installation_usage").one().client_hash, /^[0-9a-f]{64}$/);
});

test("concurrent client requests serialize actual upstream quota reads and searches", async () => {
  const storage = createStorage();
  const calls = [];
  let pending = 0;
  const object = makeObject(storage, ENV, async url => {
    pending++;
    assert.equal(pending, 1);
    const route = new URL(url).pathname;
    calls.push(route);
    await new Promise(resolve => setTimeout(resolve, 10));
    pending--;
    return route.endsWith("/quota") ? quota() : searchResult();
  });
  const responses = await Promise.all([UUID, UUID2, UUID3].map(client_id => object.fetch(internalRequest({ query: "a", client_id }))));
  assert(responses.every(r => r.status === 200));
  assert.deepEqual(calls, Array.from({ length: 3 }, () => ["/api/v1/quota", "/api/v1/content/zhihu_search"]).flat());
});

test("ambiguous provider failure still spends one reservation; no retry or leakage", async () => {
  const storage = createStorage();
  const env = { ...ENV, CLIENT_DAILY_LIMIT: "1" };
  let calls = 0;
  const object = makeObject(storage, env, async url => {
    calls++;
    if (new URL(url).pathname.endsWith("/quota")) return quota();
    throw new Error("unexpected private " + SECRET + " and query");
  });
  await assertError(await object.fetch(internalRequest({ query: "a", client_id: UUID })), "upstream_unavailable", 502, "search_fetch_failed");
  await assertError(await object.fetch(internalRequest({ query: "a", client_id: UUID })), "client_daily_quota", 429);
  assert.equal(calls, 2);
});

test("sanitized diagnostics distinguish quota, search and internal failures without private response data", async () => {
  const cases = [
    [() => { throw Error(SECRET); }, null, "upstream_unavailable", 502, "quota_fetch_failed"],
    [() => new Response(SECRET, {status: 502}), null, "upstream_unavailable", 502, "quota_http_failed_502"],
    [() => providerData(null, 90001), null, "upstream_unavailable", 502, "quota_provider_error_90001"],
    [() => providerData(null, 123456), null, "upstream_unavailable", 502, "quota_provider_error_unknown"],
    [() => providerData(null, 20001), null, "upstream_auth", 503, "quota_provider_error_20001"],
    [() => providerData({ Items: [] }), null, "upstream_unavailable", 502, "quota_shape_invalid"],
    [() => new Response(SECRET), null, "upstream_unavailable", 502, "quota_shape_invalid"],
    [() => providerData([]), null, "upstream_unavailable", 502, "quota_item_missing"],
    [() => providerData([{APIID:"zhihu_search", TotalQuota:100, TotalUsed:1, RemainingQuota:SECRET}]), null, "upstream_unavailable", 502, "quota_value_invalid"],
    [() => quota(), () => { throw Error(SECRET); }, "upstream_unavailable", 502, "search_fetch_failed"],
    [() => quota(), () => new Response(SECRET, {status: 500}), "upstream_unavailable", 502, "search_http_failed_500"],
    [() => quota(), () => providerData(null, 90001), "upstream_unavailable", 502, "search_provider_error_90001"],
    [() => quota(), () => providerData({ Items: SECRET }), "upstream_unavailable", 502, "search_shape_invalid"],
  ];
  for (const [quotaResponse, searchResponse, code, status, diagnostic] of cases) {
    let requests = 0;
    const storage = createStorage();
    const obj = makeObject(storage, ENV, async () => (++requests === 1 ? quotaResponse() : searchResponse()));
    await assertError(await obj.fetch(internalRequest({query: "private test", client_id: UUID})), code, status, diagnostic);
    assert.equal(requests, searchResponse ? 2 : 1);
    storage.db.close();
  }
  const badStore = makeObject({ sql: { exec() { throw Error(SECRET); } } });
  await assertError(await badStore.fetch(internalRequest({query: "private test", client_id: UUID})), "upstream_unavailable", 502, "internal_store_failed");
  const storage = createStorage();
  const badTransaction = makeObject({ ...storage, transactionSync() { throw Error(SECRET); } });
  await assertError(await badTransaction.fetch(internalRequest({query: "private test", client_id: UUID})), "upstream_unavailable", 502, "internal_store_failed");
  storage.db.close();
  await assertError(await handleWorkerRequest(request({query: "private test", client_id: UUID}), {
    ...ENV, QUOTA_COUNTER: { idFromName() { throw Error(SECRET); } },
  }), "upstream_unavailable", 502, "worker_binding_failed");
});



