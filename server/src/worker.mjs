/**
 * Lecside competition read-only Zhihu search relay.
 * Official documented APIs, credentials only via the Worker Secret binding.
 * No request/response text is written to persistent storage.
 */
import { isContestPath, handleContestRequest } from "./contest-ai.mjs";
export { ContestAIQuota } from "./contest-ai.mjs";

const SEARCH_URL = "https://developer.zhihu.com/api/v1/content/zhihu_search";
const QUOTA_URL = "https://developer.zhihu.com/api/v1/quota";
const PUBLIC_PATH = "/v1/zhihu-search";
const INTERNAL_PATH = "/request";
const MAX_QUERY_CHARS = 120;
const MAX_BODY_BYTES = 4096;
const MAX_SEARCH_RESPONSE_BYTES = 1024 * 1024;
const MAX_QUOTA_RESPONSE_BYTES = 64 * 1024;
const MAX_RESULTS = 5;
const MAX_PENDING = 3;
// Keep the Workers runtime global fetch receiver intact (also inside Durable Objects).
const runtimeFetch = (...args) => globalThis.fetch(...args);
const DEFAULTS = Object.freeze({
  clientDay: 20, clientMinute: 3, globalDay: 300, globalTotal: 3000,
  quotaBuffer: 5, timeout: 6000,
});
const HARD = Object.freeze({
  clientDay: 30, clientMinute: 5, globalDay: 1000, globalTotal: 10000,
  quotaBuffer: 100, timeout: 9000,
});
const STATUSES = Object.freeze({
  bad_request: 400,
  not_found: 404,
  method_not_allowed: 405,
  service_disabled: 503,
  service_expired: 503,
  rate_limit: 429,
  quota_exhausted: 429,
  client_daily_quota: 429,
  daily_quota: 429,
  upstream_unavailable: 502,
  upstream_auth: 503,
  upstream_timeout: 504,
});

export class ServiceError extends Error {
  constructor(code, diagnostic) {
    super(code);
    this.name = "ServiceError";
    this.code = code;
    this.diagnostic = diagnostic;
  }
}
function fail(code, diagnostic) { throw new ServiceError(code, diagnostic); }
// Expose only these bounded, predetermined diagnostics. Never expose provider
// messages, response fields, request parameters, or exception objects.
function validDiagnostic(value) {
  return typeof value === "string" && (
    /^(?:quota|search)_(?:fetch_failed|shape_invalid|timeout|http_failed_[1-5][0-9]{2}|provider_error_(?:10001|20001|30001|30002|30003|90001|unknown))$/.test(value) ||
    /^(?:quota_item_missing|quota_item_duplicate|quota_value_invalid|internal_store_failed|worker_binding_failed)$/.test(value)
  );
}
function reply(body, status = 200) {
  return Response.json(body, {
    status,
    headers: {
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
    },
  });
}
function errorReply(error) {
  const code = error instanceof ServiceError && Object.hasOwn(STATUSES, error.code)
    ? error.code : "upstream_unavailable";
  // Never return raw messages, query text, upstream responses, or credentials.
  const diagnostic = error instanceof ServiceError && validDiagnostic(error.diagnostic) ? error.diagnostic : undefined;
  return reply({ ok: false, error: code, ...(diagnostic ? { diagnostic } : {}) }, STATUSES[code]);
}

function readLimit(env, name, fallback, ceiling, minimum = 1) {
  const raw = env[name];
  if (raw === undefined || raw === "") return fallback;
  if (!/^\d+$/.test(String(raw))) fail("service_disabled");
  const value = Number(raw);
  if (!Number.isSafeInteger(value) || value < minimum || value > ceiling) fail("service_disabled");
  return value;
}

function parseExpiry(value) {
  // Require an absolute ISO timestamp carrying a timezone, never local/ambiguous time.
  if (typeof value !== "string" ||
      !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})$/.test(value)) {
    fail("service_disabled");
  }
  const millis = Date.parse(value);
  if (!Number.isFinite(millis)) fail("service_disabled");
  return millis;
}

export function readConfig(env, now = Date.now()) {
  if (String(env.SEARCH_ENABLED).toLowerCase() !== "true") fail("service_disabled");
  const secret = env.ZHIHU_ACCESS_SECRET;
  // The server Secret is the only accepted credential source.
  if (typeof secret !== "string" || !secret.trim() || /[\s\x00-\x1f\x7f]/.test(secret)) fail("service_disabled");
  const expiresAt = parseExpiry(env.SEARCH_EXPIRES_AT);
  if (now >= expiresAt) fail("service_expired");
  return {
    secret, expiresAt,
    clientDay: readLimit(env, "CLIENT_DAILY_LIMIT", DEFAULTS.clientDay, HARD.clientDay),
    clientMinute: readLimit(env, "CLIENT_MINUTE_LIMIT", DEFAULTS.clientMinute, HARD.clientMinute),
    globalDay: readLimit(env, "GLOBAL_DAILY_LIMIT", DEFAULTS.globalDay, HARD.globalDay),
    globalTotal: readLimit(env, "GLOBAL_TOTAL_LIMIT", DEFAULTS.globalTotal, HARD.globalTotal),
    quotaBuffer: readLimit(env, "FREE_QUOTA_BUFFER", DEFAULTS.quotaBuffer, HARD.quotaBuffer, 1),
    timeout: readLimit(env, "UPSTREAM_TIMEOUT_MS", DEFAULTS.timeout, HARD.timeout, 1000),
  };
}

async function readBoundedJson(source, maxBytes, errorCode, diagnostic) {
  const length = source.headers.get("content-length");
  if (length !== null && (!/^\d+$/.test(length) || Number(length) > maxBytes)) fail(errorCode, diagnostic);
  if (!source.body) fail(errorCode, diagnostic);
  const reader = source.body.getReader();
  const chunks = [];
  let lengthRead = 0;
  try {
    while (true) {
      const part = await reader.read();
      if (part.done) break;
      lengthRead += part.value.byteLength;
      if (lengthRead > maxBytes) {
        // Cancel without waiting for a remote peer's cooperation.
        void reader.cancel().catch(() => {});
        fail(errorCode, diagnostic);
      }
      chunks.push(part.value);
    }
  } catch (error) {
    if (error instanceof ServiceError) throw error;
    fail(errorCode, diagnostic);
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(lengthRead);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  try {
    return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  } catch {
    fail(errorCode, diagnostic);
  }
}

function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
export function validateInput(value) {
  if (!isRecord(value) ||
      Object.keys(value).length !== 2 ||
      !Object.hasOwn(value, "query") || !Object.hasOwn(value, "client_id")) fail("bad_request");
  if (typeof value.query !== "string" || typeof value.client_id !== "string") fail("bad_request");
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value.client_id)) {
    fail("bad_request");
  }
  // Accept only one deliberately entered short text query; reject multiline/control characters.
  if (/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/.test(value.query) ||
      /[\uD800-\uDFFF]/u.test(value.query)) fail("bad_request");
  const query = value.query.normalize("NFC").trim().replace(/ +/g, " ");
  if (!query || [...query].length > MAX_QUERY_CHARS) fail("bad_request");
  return { query, client_id: value.client_id.toLowerCase() };
}

async function decodeRequest(request) {
  const type = request.headers.get("content-type") || "";
  if (!/^application\/json(?:\s*;|$)/i.test(type)) fail("bad_request");
  return validateInput(await readBoundedJson(request, MAX_BODY_BYTES, "bad_request"));
}

export function chinaDay(now) {
  return new Date(now + 8 * 60 * 60 * 1000).toISOString().slice(0, 10);
}

async function hashClientId(clientId) {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(clientId));
  return Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, "0")).join("");
}

/**
 * A single named object owns all counts. SQLite's synchronous transaction makes
 * per-installation, per-minute, China-day and event lifetime reservations atomic.
 * Count attempted provider calls (including ambiguous network failures), never retry them.
 */
export class QuotaStore {
  constructor(storage) {
    this.storage = storage;
    this.sql = storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS quota_state (id INTEGER PRIMARY KEY CHECK (id = 1), day TEXT NOT NULL, daily_used INTEGER NOT NULL, total_used INTEGER NOT NULL)");
    this.sql.exec("INSERT OR IGNORE INTO quota_state (id, day, daily_used, total_used) VALUES (1, '', 0, 0)");
    this.sql.exec("CREATE TABLE IF NOT EXISTS installation_usage (client_hash TEXT PRIMARY KEY, used INTEGER NOT NULL, minute INTEGER NOT NULL, minute_used INTEGER NOT NULL)");
  }

  reserve(clientHash, limits, now) {
    const day = chinaDay(now);
    const minute = Math.floor(now / 60_000);
    return this.storage.transactionSync(() => {
      let state = this.sql.exec("SELECT day, daily_used, total_used FROM quota_state WHERE id = 1").one();
      if (state.day !== day) {
        this.sql.exec("DELETE FROM installation_usage");
        this.sql.exec("UPDATE quota_state SET day = ?, daily_used = 0 WHERE id = 1", day);
        state = { ...state, day, daily_used: 0 };
      }
      if (state.total_used >= limits.globalTotal) return "quota_exhausted";
      if (state.daily_used >= limits.globalDay) return "daily_quota";
      const row = this.sql.exec("SELECT used, minute, minute_used FROM installation_usage WHERE client_hash = ?", clientHash).toArray()[0];
      const used = row?.used ?? 0;
      const minuteUsed = row?.minute === minute ? row.minute_used : 0;
      if (used >= limits.clientDay) return "client_daily_quota";
      if (minuteUsed >= limits.clientMinute) return "rate_limit";
      this.sql.exec(
        "INSERT INTO installation_usage (client_hash, used, minute, minute_used) VALUES (?, ?, ?, ?) ON CONFLICT(client_hash) DO UPDATE SET used = excluded.used, minute = excluded.minute, minute_used = excluded.minute_used",
        clientHash, used + 1, minute, minuteUsed + 1,
      );
      this.sql.exec("UPDATE quota_state SET daily_used = daily_used + 1, total_used = total_used + 1 WHERE id = 1");
      return null;
    });
  }
}

const NAMED_ENTITIES = Object.freeze({
  amp: "&", lt: "<", gt: ">", quot: "\"", apos: "'", nbsp: " ",
  lsquo: "‘", rsquo: "’", ldquo: "“", rdquo: "”", hellip: "…",
});
function decodeEntities(text) {
  return text.replace(/&(#x[\da-f]+|#\d+|[a-z]+);/gi, (match, name) => {
    if (name[0] !== "#") return NAMED_ENTITIES[name.toLowerCase()] ?? match;
    const value = /^#x/i.test(name) ? Number.parseInt(name.slice(2), 16) : Number.parseInt(name.slice(1), 10);
    if (!Number.isSafeInteger(value) || value <= 0 || value > 0x10ffff || (value >= 0xd800 && value <= 0xdfff)) return "";
    return String.fromCodePoint(value);
  });
}
function cleanPlain(value, maxChars) {
  if (typeof value !== "string") return "";
  // Bound processing, strip HTML and invisible display controls, then use plain text.
  // No rendering of HTML, images, scripts, or raw upstream markup in the client.
  let text = value.slice(0, 16_384);
  for (let i = 0; i < 2; i++) text = decodeEntities(text).replace(/<[^>]{0,2048}>/g, " ");
  text = text.replace(/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]/g, " ")
    .replace(/\s+/gu, " ").trim();
  const chars = [...text];
  return chars.length > maxChars ? chars.slice(0, maxChars - 1).join("") + "…" : text;
}

export function sanitizeResultUrl(raw) {
  if (typeof raw !== "string" || raw.length > 2048) return null;
  try {
    const url = new URL(raw);
    if (url.protocol !== "https:" || url.username || url.password || url.port) return null;
    const main = url.hostname === "www.zhihu.com" &&
      /^\/(question\/\d+(?:\/answer\/\d+)?|answer\/\d+)\/?$/.test(url.pathname);
    const column = url.hostname === "zhuanlan.zhihu.com" && /^\/p\/\d+\/?$/.test(url.pathname);
    if (!main && !column) return null;
    const result = new URL(url.origin + url.pathname);
    // The official docs explicitly supply these attribution parameters.
    for (const key of ["utm_medium", "utm_source"]) {
      const values = url.searchParams.getAll(key);
      if (values.length === 1 && /^[a-z0-9_.-]{1,80}$/i.test(values[0])) result.searchParams.set(key, values[0]);
    }
    return result.href;
  } catch {
    return null;
  }
}

export function sanitizeResults(items) {
  if (!Array.isArray(items)) fail("upstream_unavailable", "search_shape_invalid");
  const output = [];
  const seen = new Set();
  for (const item of items.slice(0, 10)) {
    if (!isRecord(item)) continue;
    const title = cleanPlain(item.Title, 140);
    const url = sanitizeResultUrl(item.Url);
    if (!title || !url) continue;
    const canonical = url.split("?")[0].replace(/\/$/, "");
    if (seen.has(canonical)) continue;
    seen.add(canonical);
    output.push({
      title,
      author: cleanPlain(item.AuthorName, 60),
      summary: cleanPlain(item.ContentText, 240),
      url,
    });
    if (output.length === MAX_RESULTS) break;
  }
  return output;
}

function checkProviderCode(body, stage) {
  if (!isRecord(body) || !Number.isInteger(body.Code)) fail("upstream_unavailable", `${stage}_shape_invalid`);
  if (body.Code === 0) return body.Data;
  const knownCode = [10001, 20001, 30001, 30002, 30003, 90001].includes(body.Code) ? body.Code : "unknown";
  const diagnostic = `${stage}_provider_error_${knownCode}`;
  if (body.Code === 20001) fail("upstream_auth", diagnostic);
  if (body.Code === 30001) fail("rate_limit", diagnostic);
  if (body.Code === 10001) fail("bad_request", diagnostic);
  fail("upstream_unavailable", diagnostic);
}

async function officialJson(endpoint, params, config, signal, fetchImpl, clock, maxBytes) {
  const stage = endpoint === QUOTA_URL ? "quota" : "search";
  if (signal.aborted) fail("upstream_timeout", `${stage}_timeout`);
  const url = new URL(endpoint);
  for (const [key, value] of Object.entries(params)) url.searchParams.set(key, value);
  try {
    const response = await fetchImpl(url.href, {
      method: "GET",
      redirect: "manual",
      headers: {
        authorization: "Bearer " + config.secret,
        "x-request-timestamp": String(Math.floor(clock() / 1000)),
        "content-type": "application/json",
      },
      signal,
    });
    const httpDiagnostic = Number.isInteger(response.status) && response.status >= 100 && response.status <= 599
      ? `${stage}_http_failed_${response.status}` : `${stage}_fetch_failed`;
    if (response.status === 401 || response.status === 403) fail("upstream_auth", httpDiagnostic);
    if (response.status === 429) fail("rate_limit", httpDiagnostic);
    if (!response.ok) fail("upstream_unavailable", httpDiagnostic);
    return checkProviderCode(await readBoundedJson(response, maxBytes, "upstream_unavailable", `${stage}_shape_invalid`), stage);
  } catch (error) {
    if (signal.aborted) fail("upstream_timeout", `${stage}_timeout`);
    if (error instanceof ServiceError) throw error;
    fail("upstream_unavailable", `${stage}_fetch_failed`);
  }
}

export async function performSearch(query, config, fetchImpl = runtimeFetch, clock = Date.now, timeoutMs = config.timeout) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    if (clock() >= config.expiresAt) fail("service_expired");
    // Official quota reads do not consume business quota. If authorization is
    // missing, the free quota is unknown, or insufficient, do NOT call search.
    const quotaData = await officialJson(QUOTA_URL, { APIIDs: "zhihu_search" }, config, controller.signal, fetchImpl, clock, MAX_QUOTA_RESPONSE_BYTES);
    if (!Array.isArray(quotaData)) fail("upstream_unavailable", "quota_shape_invalid");
    const entries = quotaData.filter(item => isRecord(item) && item.APIID === "zhihu_search");
    if (entries.length !== 1) fail("upstream_unavailable", entries.length === 0 ? "quota_item_missing" : "quota_item_duplicate");
    const { TotalQuota, TotalUsed, RemainingQuota } = entries[0];
    if (![TotalQuota, TotalUsed, RemainingQuota].every(v => Number.isSafeInteger(v) && v >= 0)) fail("upstream_unavailable", "quota_value_invalid");
    const safeRemaining = Math.min(RemainingQuota, Math.max(0, TotalQuota - TotalUsed));
    if (safeRemaining <= config.quotaBuffer) fail("quota_exhausted");
    if (clock() >= config.expiresAt) fail("service_expired");
    const data = await officialJson(SEARCH_URL, { Query: query, Count: String(MAX_RESULTS) }, config, controller.signal, fetchImpl, clock, MAX_SEARCH_RESPONSE_BYTES);
    if (!isRecord(data)) fail("upstream_unavailable", "search_shape_invalid");
    return sanitizeResults(data.Items);
  } finally {
    clearTimeout(timeout);
  }
}

export class SearchQuota {
  constructor(ctx, env, testing = {}) {
    this.env = env;
    try { this.store = new QuotaStore(ctx.storage); } catch { this.store = null; }
    this.fetchImpl = testing.fetchImpl || runtimeFetch;
    this.clock = testing.clock || Date.now;
    this.tail = Promise.resolve();
    this.pending = 0;
  }

  async fetch(request) {
    try {
      if (new URL(request.url).pathname !== INTERNAL_PATH || request.method !== "POST") fail("not_found");
      if (!this.store) fail("upstream_unavailable", "internal_store_failed");
      const arrival = this.clock();
      const config = readConfig(this.env, arrival);
      const input = await decodeRequest(request);
      const clientHash = await hashClientId(input.client_id);

      // Serialize quota-read -> search on this service account, preventing races
      // among concurrent clients of this worker. Reject an overloaded queue.
      if (this.pending >= MAX_PENDING) fail("rate_limit");
      this.pending += 1;
      const previous = this.tail;
      let release;
      this.tail = new Promise(resolve => { release = resolve; });
      try {
        await previous;
        const now = this.clock();
        const remaining = config.timeout - Math.max(0, now - arrival);
        if (remaining < 500) fail("rate_limit");
        if (now >= config.expiresAt) fail("service_expired");
        let quotaError;
        try { quotaError = this.store.reserve(clientHash, config, now); }
        catch { fail("upstream_unavailable", "internal_store_failed"); }
        if (quotaError) fail(quotaError);
        const results = await performSearch(input.query, config, this.fetchImpl, this.clock, remaining);
        return reply({ ok: true, results });
      } finally {
        release();
        this.pending -= 1;
      }
    } catch (error) {
      return errorReply(error);
    }
  }
}

export async function handleWorkerRequest(request, env) {
  try {
    const url = new URL(request.url);
    if (isContestPath(url.pathname)) return handleContestRequest(request, env);
    if (url.pathname !== PUBLIC_PATH || url.search) fail("not_found");
    if (request.method !== "POST") fail("method_not_allowed");
    // Non-browser desktop client posts explicit, user-confirmed JSON. No CORS.
    const input = await decodeRequest(request);
    readConfig(env);
    if (!env.QUOTA_COUNTER) fail("service_disabled");
    try {
      const id = env.QUOTA_COUNTER.idFromName("zhihu-search-budget-v1");
      const stub = env.QUOTA_COUNTER.get(id);
      return await stub.fetch("https://internal.invalid/request", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(input),
      });
    } catch { fail("upstream_unavailable", "worker_binding_failed"); }
  } catch (error) {
    return errorReply(error);
  }
}

export default { fetch: handleWorkerRequest };



