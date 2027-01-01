import { mkdtempSync, writeFileSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import assert from 'node:assert/strict';
import { apply } from './index.js';

const dir = mkdtempSync(join(tmpdir(), 'minigen-th2-'));
const envPath = join(dir, 'secrets.env');
writeFileSync(envPath, 'KARMAN_API_URL=http://fake.local\nSECRETS_TOKEN=skm_test\n');
const statePath = join(dir, 'state.json');
const logPath = join(dir, 'watch.log');

let availableQueue = [];
let availableUrls = [];
let catalogQueue = [];
let catalogCalls = 0;
let reportCalls = [];
let setCalls = [];
let prompts = [];
let eventHandler = null;
let sessions = new Map();
let vendorMode = () => ({ used_pct: 0, exhausted: false, activated: true, models_enabled: true, on_plan: false });

globalThis.fetch = async (url, init = {}) => {
  const u = String(url);
  const method = init.method || 'GET';
  if (u.includes('/api/tokenharbor/keys/catalog') && method === 'GET') {
    catalogCalls += 1;
    const accounts = catalogQueue.shift() || [];
    return new Response(JSON.stringify({ accounts }), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }
  if (u.includes('/api/tokenharbor/keys/available') && method === 'GET') {
    availableUrls.push(u);
    const next = availableQueue.shift() || { key: null, reason: 'all_busy' };
    return new Response(JSON.stringify(next), { status: 200, headers: { 'Content-Type': 'application/json' } });
  }
  if (u.includes('/api/tokenharbor/keys/report') && method === 'POST') {
    const body = JSON.parse(init.body);
    reportCalls.push(body);
    return new Response(JSON.stringify({ account_id: body.account_id ?? 99, outcome: body.outcome, state: 'active' }), { status: 200 });
  }
  if (u.includes('tokenharbor.ai/api/cli/free-tier') && method === 'GET') {
    const auth = String(init.headers?.Authorization ?? '');
    const key = auth.replace(/^Bearer\s+/i, '');
    return new Response(JSON.stringify(vendorMode(key)), { status: 200 });
  }
  throw new Error('unexpected fetch ' + method + ' ' + u);
};

const credentials = new Map([
  ['P1_API_KEY', 'thk_old_p1'],
  ['P2_API_KEY', 'thk_old_p2'],
]);

function makeContext() {
  const ctx = {
    credentials: {
      async set(ref, key) {
        setCalls.push({ ref, key });
        credentials.set(ref, key);
      },
      async resolve(ref) {
        const value = credentials.get(ref);
        return value ? { value, source: 'stored' } : undefined;
      },
      async describe(ref) {
        return { configured: credentials.has(ref), writable: true };
      },
    },
    sessionController: {
      async prompt(req) {
        prompts.push(req);
        return { accepted: true };
      },
    },
    sessionQuery: {
      async listSessions() {
        return [...sessions.values()].map((s) => ({ header: s.header, live: true, persisted: true }));
      },
      async readSession(id) {
        const s = sessions.get(id);
        if (!s) throw new Error('no session');
        return { session: s.header, inheritedEventCount: 0, events: s.events };
      },
    },
    get(name) {
      if (name !== 'configEditor') return undefined;
      return {
        configuration() {
          return [
            {
              entry: { options: { id: 'llm-pi-ai', name: '@deepseek-ai/dsh-llm-pi-ai' } },
              inherited: {},
              override: {
                providers: {
                  p1: {
                    apiKeyEnv: 'P1_API_KEY',
                    api: 'openai-completions',
                    baseURL: 'https://tokenharbor.ai/v1',
                    displayName: '1',
                  },
                  p2: {
                    apiKeyEnv: 'P2_API_KEY',
                    api: 'openai-completions',
                    baseURL: 'https://tokenharbor.ai/v1',
                    displayName: '2',
                  },
                },
              },
            },
          ];
        },
      };
    },
    effect(fn) {
      this._cleanup = fn();
      return this._cleanup;
    },
    on(type, handler) {
      if (type === 'session/event') eventHandler = handler;
      return () => {
        eventHandler = null;
      };
    },
    logger: { info() {} },
  };
  return ctx;
}

const ctx = makeContext();
apply(ctx, {
  statePath,
  logPath,
  secretsEnvPath: envPath,
  consumer: 'Test',
  singleSession: false,
  sweepIntervalMs: 100000,
  heartbeatMs: 100000,
  resumeExistingOnStart: true,
  existingMaxAgeMs: 100000000,
  minIdleMinutes: 120,
  swapGraceMs: 50,
  noKeyRetryMs: 80,
  retryDelayMs: 80,
  rotateOnRateLimit: true,
});
await new Promise((r) => setTimeout(r, 80));
assert.ok(eventHandler, 'event handler registered');
assert.equal(setCalls.length, 0, 'startup must not claim/rotate any account');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const t0 = Date.now();

function turnStart(seq, time, turn) {
  return { type: 'turn/start', seq, time, data: { turn } };
}
function requestHeader(seq, provider, turn) {
  return { type: 'request/header', seq, time: t0, data: { header: { config: { provider, model: 'm' } }, reason: 'initial' } };
}
function errorEnd(seq, time, turn, message, code = 'RATE_LIMIT', status = 429) {
  return {
    type: 'turn/end',
    seq,
    time,
    data: { turn, reason: { kind: 'error', error: { message, code, status } } },
  };
}
function completed(seq, time, turn) {
  return { type: 'turn/end', seq, time, data: { turn, reason: { kind: 'completed' } } };
}
function addSession(id, events, origin) {
  sessions.set(id, { header: { id, origin, cwd: 'D:/x' }, events });
}

const WEEKLY = '429: {"message":"You\'ve used this period\'s free allowance. Your next rolling 7-day period starts on 3 Jan 2027 at 05:45 UTC.","type":"free_tier_limit_reached","code":"free_tier_limit_reached"}';
const TOO_FAST = '429: {"message":"You\'re sending free-model requests too fast (max 2/min). Retry in 40s.","type":"free_tier_limit_reached","code":"free_tier_limit_reached"}';

function offer(id, name, key) {
  return {
    key,
    account: { id, name, title: name, used_pct: 0, exhausted: false, invalid: false },
    lease: { consumer: 'Test', leased_until: '2099-01-01T00:00:00Z' },
    reason: null,
  };
}

// 1. Completed turn -> no action.
addSession('session-done', [turnStart(0, t0 - 1000, 1), completed(1, t0 - 500, 1)]);
eventHandler({ id: 'session-done', header: { id: 'session-done' } }, completed(1, t0 - 500, 1));
await sleep(50);
assert.equal(prompts.length, 0, 'completed must not be resumed');

// 2. Weekly limit on p1 -> report old key exhausted, take new account, set P1, resume.
availableQueue.push(offer(12, 'new-p1', 'thk_new_p1'));
const err1 = errorEnd(3, t0, 1, WEEKLY);
addSession('session-a', [turnStart(0, t0 - 10, 1), requestHeader(1, 'p1', 1), err1]);
const beforeReport = reportCalls.length;
eventHandler({ id: 'session-a', header: { id: 'session-a' } }, err1);
await sleep(150);
assert.equal(reportCalls.length, beforeReport + 1, 'old key reported once');
assert.equal(reportCalls[beforeReport].key, 'thk_old_p1', 'report identifies account by key');
assert.equal(reportCalls[beforeReport].outcome, 'exhausted');
assert.ok(availableUrls.some((u) => u.includes('min_idle_minutes=120')), 'asks for idle account');
assert.equal(setCalls.length, 1, 'new key set once');
assert.equal(setCalls[0].ref, 'P1_API_KEY');
assert.equal(setCalls[0].key, 'thk_new_p1');
assert.equal(prompts.length, 1, 'resumed once');
assert.equal(prompts[0].sessionId, 'session-a');
assert.equal(prompts[0].content[0].text, 'продолжай');

// 3. Same event again -> handled, no extra.
eventHandler({ id: 'session-a', header: { id: 'session-a' } }, err1);
await sleep(200);
assert.equal(prompts.length, 1);

// 4. Two sessions fail on the same provider -> one rotation, both resumed.
availableQueue.push(offer(13, 'new-p2', 'thk_new_p2'));
const t2 = Date.now();
const errB = errorEnd(3, t2, 1, WEEKLY);
const errC = errorEnd(3, t2 + 1, 1, WEEKLY);
addSession('session-b', [turnStart(0, t2 - 10, 1), requestHeader(1, 'p2', 1), errB]);
addSession('session-c', [turnStart(0, t2 - 10, 1), requestHeader(1, 'p2', 1), errC]);
const setBefore = setCalls.length;
const reportBefore = reportCalls.length;
eventHandler({ id: 'session-b', header: { id: 'session-b' } }, errB);
eventHandler({ id: 'session-c', header: { id: 'session-c' } }, errC);
await sleep(200);
assert.equal(setCalls.length, setBefore + 1, 'one swap for two simultaneous errors');
assert.equal(reportCalls.length, reportBefore + 1, 'one report for two simultaneous errors');
assert.equal(prompts.length, 3, 'both sessions resumed');
assert.ok(prompts.some((p) => p.sessionId === 'session-b'));
assert.ok(prompts.some((p) => p.sessionId === 'session-c'));

// 5. Too-fast limit -> report rate_limited (not exhausted), rotate.
availableQueue.push(offer(14, 'new-p1-2', 'thk_new_p1_2'));
const t3 = Date.now();
const errD = errorEnd(3, t3, 1, TOO_FAST);
addSession('session-d', [turnStart(0, t3 - 10, 1), requestHeader(1, 'p1', 1), errD]);
const reportBeforeD = reportCalls.length;
eventHandler({ id: 'session-d', header: { id: 'session-d' } }, errD);
await sleep(150);
assert.equal(reportCalls[reportBeforeD].outcome, 'rate_limited');
assert.equal(setCalls[setCalls.length - 1].key, 'thk_new_p1_2');

// 6. Delayed error from the old key within grace -> no new rotation, still resumes.
const t4 = Date.now();
const errE = errorEnd(5, t4, 2, WEEKLY);
addSession('session-e', [turnStart(0, t4 - 2000, 2), requestHeader(1, 'p1', 2), errE]);
// Simulate that the turn started before the last swap for p1.
const setBeforeE = setCalls.length;
const reportBeforeE = reportCalls.length;
eventHandler({ id: 'session-e', header: { id: 'session-e' } }, errE);
await sleep(150);
// The turn starts at t4-2000, last swap was t3 (just now) -> old key, no rotation.
assert.equal(setCalls.length, setBeforeE, 'delayed error must not rotate again');
assert.equal(reportCalls.length, reportBeforeE, 'delayed error must not report again');
assert.ok(prompts.some((p) => p.sessionId === 'session-e'), 'delayed error still resumed');

// 7. No free account -> no prompt.
const t5 = Date.now();
const errF = errorEnd(3, t5, 1, WEEKLY);
addSession('session-f', [turnStart(0, t5 - 10, 1), requestHeader(1, 'p2', 1), errF]);
const beforeF = prompts.length;
eventHandler({ id: 'session-f', header: { id: 'session-f' } }, errF);
await sleep(150);
assert.equal(prompts.length, beforeF, 'no free account -> no resume');
// Даём пулу аккаунт — pending-сессия должна сама подхватить его на повторе.
availableQueue.push(offer(20, 'retry-f', 'thk_retry_f'));
for (let i = 0; i < 240 && !prompts.some((p) => p.sessionId === 'session-f'); i += 1) await sleep(25);
assert.ok(prompts.some((p) => p.sessionId === 'session-f'), 'pending session resumed after key appears');

// 8. Credential cannot be confirmed -> no resume.
const t6 = Date.now();
availableQueue.push(offer(15, 'badcred', 'thk_badcred'));
const errG = errorEnd(3, t6, 1, WEEKLY);
addSession('session-g', [turnStart(0, t6 - 10, 1), requestHeader(1, 'p1', 1), errG]);
const describeOriginal = ctx.credentials.describe;
ctx.credentials.describe = async () => ({ configured: false });
ctx.credentials.resolve = async () => undefined;
const beforeG = prompts.length;
eventHandler({ id: 'session-g', header: { id: 'session-g' } }, errG);
await sleep(150);
assert.equal(prompts.length, beforeG, 'no credential -> no resume');
ctx.credentials.describe = describeOriginal;
ctx.credentials.resolve = async (ref) => {
  const value = credentials.get(ref);
  return value ? { value, source: 'stored' } : undefined;
};
availableQueue.push(offer(21, 'retry-g', 'thk_retry_g'));
for (let i = 0; i < 240 && !prompts.some((p) => p.sessionId === 'session-g'); i += 1) await sleep(25);
assert.ok(prompts.some((p) => p.sessionId === 'session-g'), 'pending session resumed after credential restored');

// 9. Duplicate key already used by another provider -> released, next account taken.
const t7 = Date.now() + 500;
availableQueue.push(offer(16, 'dup', 'thk_retry_f'), offer(17, 'unique', 'thk_unique_p1'));
const errH = errorEnd(3, t7, 1, WEEKLY);
addSession('session-h', [turnStart(0, t7 - 10, 1), requestHeader(1, 'p1', 1), errH]);
const reportBeforeH = reportCalls.length;
eventHandler({ id: 'session-h', header: { id: 'session-h' } }, errH);
await sleep(200);
assert.ok(
  reportCalls.slice(reportBeforeH).some((r) => r.outcome === 'released' && r.key === 'thk_retry_f'),
  'duplicate key returned to pool',
);
assert.equal(credentials.get('P1_API_KEY'), 'thk_unique_p1', 'unique key installed');

// 10. Vendor says the offered key is exhausted -> reported exhausted, next taken.
const t8 = Date.now() + 500;
availableQueue.push(offer(18, 'stale', 'thk_stale'), offer(19, 'good', 'thk_good'));
vendorMode = (key) =>
  key === 'thk_stale'
    ? { used_pct: 100, exhausted: true, activated: true, models_enabled: true, on_plan: false }
    : { used_pct: 0, exhausted: false, activated: true, models_enabled: true, on_plan: false };
const errI = errorEnd(3, t8, 1, WEEKLY);
addSession('session-i', [turnStart(0, t8 - 10, 1), requestHeader(1, 'p1', 1), errI]);
const reportBeforeI = reportCalls.length;
eventHandler({ id: 'session-i', header: { id: 'session-i' } }, errI);
await sleep(250);
assert.ok(
  reportCalls.slice(reportBeforeI).some((r) => r.outcome === 'exhausted' && r.key === 'thk_stale'),
  'stale key reported exhausted',
);
assert.equal(credentials.get('P1_API_KEY'), 'thk_good', 'next key installed');

// 11. Каталог: аккаунт занят, но не в DSH (осиротевший) — забираем его,
// хотя available без current_account_id вернул бы all_busy.
const t9 = Date.now() + 500;
catalogQueue.push([
  {
    id: 30,
    name: 'orphan',
    project: 'Test',
    used_at: new Date(Date.now() - 3 * 60 * 60 * 1000).toISOString(),
    available_at: new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString(),
    used_pct: 10,
    exhausted: false,
    reset_at: null,
    invalid: false,
    checked_at: null,
    key_hash: 'hash-orphan',
  },
]);
availableQueue.push(offer(30, 'orphan', 'thk_orphan'));
const errJ = errorEnd(3, t9, 1, WEEKLY);
addSession('session-j', [turnStart(0, t9 - 10, 1), requestHeader(1, 'p1', 1), errJ]);
const setBeforeJ = setCalls.length;
eventHandler({ id: 'session-j', header: { id: 'session-j' } }, errJ);
await sleep(250);
assert.equal(credentials.get('P1_API_KEY'), 'thk_orphan', 'orphan account claimed from catalog');
assert.ok(
  availableUrls.some((u) => u.includes('current_account_id=30')),
  'catalog candidate claimed by id',
);
assert.ok(catalogCalls > 0, 'catalog was requested');
assert.ok(setCalls.length > setBeforeJ, 'credential set');

// 12. Частотный лимит: берём самый старый по использованию аккаунт с остатком
// лимита, а не ждём и не крутим тот же ключ.
const dirWait = mkdtempSync(join(tmpdir(), 'minigen-th-rate-'));
const ctxWait = makeContext();
await sleep(600);
credentials.set('P1_API_KEY', 'thk_rate_old');
credentials.set('P2_API_KEY', 'thk_rate_other');
const tWait = Date.now() + 1000;
const errWait = {
  type: 'turn/end',
  seq: 3,
  time: tWait,
  data: {
    turn: 1,
    reason: {
      kind: 'error',
      error: {
        message: '429: {"message":"Rate limit reached. You can send your next request in 30 s.","type":"rate_limit_exceeded","code":"rate_limit_exceeded"}',
        code: 'RATE_LIMIT',
        status: 429,
        providerRetryAfterMs: 30000,
      },
    },
  },
};
addSession('session-wait', [turnStart(0, tWait - 10, 1), requestHeader(1, 'p1', 1), errWait]);
const setBeforeWait = setCalls.length;
const reportBeforeWait = reportCalls.length;
catalogQueue.push([
  {
    id: 41,
    name: 'recent',
    project: 'Test',
    used_at: new Date(Date.now() - 60 * 60 * 1000).toISOString(),
    available_at: null,
    used_pct: 10,
    exhausted: false,
    reset_at: null,
    invalid: false,
    checked_at: null,
    key_hash: 'hash-recent',
  },
  {
    id: 40,
    name: 'oldest',
    project: 'Test',
    used_at: new Date(Date.now() - 6 * 60 * 60 * 1000).toISOString(),
    available_at: null,
    used_pct: 10,
    exhausted: false,
    reset_at: null,
    invalid: false,
    checked_at: null,
    key_hash: 'hash-oldest',
  },
]);
availableQueue.push(offer(40, 'oldest', 'thk_rate_new'));
apply(ctxWait, {
  statePath: join(dirWait, 'state.json'),
  logPath: join(dirWait, 'watch.log'),
  secretsEnvPath: envPath,
  consumer: 'Test',
  singleSession: false,
  sweepIntervalMs: 100000,
  heartbeatMs: 100000,
  resumeExistingOnStart: false,
  existingMaxAgeMs: 100000000,
  minIdleMinutes: 120,
  noKeyRetryMs: 80,
  retryDelayMs: 80,
  rateLimitMarginMs: 50,
  rotateOnRateLimit: true,
});
await sleep(200);
eventHandler({ id: 'session-wait', header: { id: 'session-wait' } }, errWait);
for (let i = 0; i < 240 && !prompts.some((p) => p.sessionId === 'session-wait'); i += 1) await sleep(25);
assert.equal(setCalls.length, setBeforeWait + 1, 'rate limit rotates account by default');
assert.equal(reportCalls.length, reportBeforeWait + 1, 'rate limit reports old key');
assert.equal(reportCalls[reportBeforeWait].outcome, 'rate_limited');
assert.equal(reportCalls[reportBeforeWait].key, 'thk_rate_old');
assert.equal(credentials.get('P1_API_KEY'), 'thk_rate_new', 'oldest idle account installed');
assert.ok(prompts.some((p) => p.sessionId === 'session-wait'), 'session resumed after rotation');
ctxWait._cleanup?.();

// 13. По умолчанию частотный лимит пережидаем, аккаунт не меняем.
const dirWaitDefault = mkdtempSync(join(tmpdir(), 'minigen-th-wait-default-'));
const ctxWaitDefault = makeContext();
const tWaitDefault = Date.now() + 1000;
const errWaitDefault = {
  type: 'turn/end',
  seq: 3,
  time: tWaitDefault,
  data: {
    turn: 1,
    reason: {
      kind: 'error',
      error: {
        message: '429: {"message":"Rate limit reached. You can send your next request in 1 s.","type":"rate_limit_exceeded","code":"rate_limit_exceeded"}',
        code: 'RATE_LIMIT',
        status: 429,
        providerRetryAfterMs: 100,
      },
    },
  },
};
sessions.clear();
addSession('session-wait-default', [
  turnStart(0, tWaitDefault - 10, 1),
  requestHeader(1, 'p1', 1),
  errWaitDefault,
]);
const setBeforeWaitDefault = setCalls.length;
const reportBeforeWaitDefault = reportCalls.length;
apply(ctxWaitDefault, {
  statePath: join(dirWaitDefault, 'state.json'),
  logPath: join(dirWaitDefault, 'watch.log'),
  secretsEnvPath: envPath,
  consumer: 'Test',
  singleSession: false,
  sweepIntervalMs: 100000,
  heartbeatMs: 100000,
  resumeExistingOnStart: false,
  existingMaxAgeMs: 100000000,
  minIdleMinutes: 120,
  noKeyRetryMs: 80,
  retryDelayMs: 80,
  rateLimitMarginMs: 50,
});
await sleep(200);
eventHandler({ id: 'session-wait-default', header: { id: 'session-wait-default' } }, errWaitDefault);
for (let i = 0; i < 240 && !prompts.some((p) => p.sessionId === 'session-wait-default'); i += 1) await sleep(25);
assert.equal(setCalls.length, setBeforeWaitDefault, 'rate limit must not rotate by default');
assert.equal(reportCalls.length, reportBeforeWaitDefault, 'rate limit must not report key by default');
assert.ok(
  prompts.some((p) => p.sessionId === 'session-wait-default'),
  'session resumed after retry-after by default',
);
ctxWaitDefault._cleanup?.();

// 14. Одна активная сессия: вторая ждёт завершения первой.
sessions.clear();
const dirSingle = mkdtempSync(join(tmpdir(), 'minigen-th-single-'));
const ctxSingle = makeContext();
const tS = Date.now() - 2000;
const errS1 = errorEnd(3, tS, 1, WEEKLY);
const errS2 = errorEnd(3, tS + 1, 1, WEEKLY);
addSession('session-single-1', [turnStart(0, tS - 10, 1), requestHeader(1, 'p1', 1), errS1]);
addSession('session-single-2', [turnStart(0, tS - 10, 1), requestHeader(1, 'p1', 1), errS2]);
availableQueue.push(offer(70, 'single', 'thk_single'));
apply(ctxSingle, {
  statePath: join(dirSingle, 'state.json'),
  logPath: join(dirSingle, 'watch.log'),
  secretsEnvPath: envPath,
  consumer: 'Test',
  singleSession: true,
  sweepIntervalMs: 100000,
  heartbeatMs: 100000,
  resumeExistingOnStart: false,
  existingMaxAgeMs: 100000000,
  minIdleMinutes: 120,
  noKeyRetryMs: 80,
  retryDelayMs: 80,
});
await sleep(200);
eventHandler({ id: 'session-single-1', header: { id: 'session-single-1' } }, errS1);
for (let i = 0; i < 240 && !prompts.some((p) => p.sessionId === 'session-single-1'); i += 1) await sleep(25);
assert.ok(prompts.some((p) => p.sessionId === 'session-single-1'), 'first session resumed');
eventHandler({ id: 'session-single-2', header: { id: 'session-single-2' } }, errS2);
await sleep(150);
assert.ok(
  !prompts.some((p) => p.sessionId === 'session-single-2'),
  'second session must wait for the first',
);
eventHandler(
  { id: 'session-single-1', header: { id: 'session-single-1' } },
  completed(4, Date.now(), 1),
);
for (let i = 0; i < 240 && !prompts.some((p) => p.sessionId === 'session-single-2'); i += 1) await sleep(25);
assert.ok(
  prompts.some((p) => p.sessionId === 'session-single-2'),
  'second session resumed after the first completed',
);
ctxSingle._cleanup?.();

// State must not contain raw keys.
const st = JSON.parse(readFileSync(statePath, 'utf8'));
assert.ok(!JSON.stringify(st).includes('thk_'), 'state must not contain keys');

ctx._cleanup?.();
console.log('ALL TESTS PASSED', {
  sets: setCalls.length,
  prompts: prompts.length,
  reports: reportCalls.length,
});
