/**
 * MiniGen — сторож TokenHarbor для DeepSeek Harness (v2: пул провайдеров).
 *
 * Зачем: бесплатный лимит TokenHarbor — на аккаунт, окно 7×24 часа, плюс
 * короткий частотный лимит (например, 2 запроса в минуту). DSH может держать
 * несколько провайдеров одновременно; каждый сеанс выбирает свой провайдер.
 *
 * Сторож смотрит `turn/end` обычных сессий и реагирует только на ошибки ключа:
 *
 *  - недельный лимит исчерпан (`free_tier_limit_reached` + «used this period's
 *    free allowance» / «next rolling 7-day period») — аккаунт помечается
 *    исчерпанным;
 *  - слишком частые запросы (`sending free-model requests too fast`,
 *    `rate_limit_exceeded`, «Rate limit reached») — аккаунт НЕ исчерпан, а
 *    отпускается в пул с отметкой времени: следующие 2 часа его не берём;
 *  - 401/403 — ключ помечается недействительным;
 *  - «Free allowance isn't available for this account» — аккаунт нельзя
 *    использовать на бесплатном тарифе, помечается исчерпанным.
 *
 * По ошибке определяется провайдер, который работал в этом ходе (по
 * `request/header` / `model/selection`), старый ключ докладывается в КАРМАН,
 * из КАРМАНа берётся свободный аккаунт с неисчерпанным лимитом (по
 * возможности не использованный последние 2 часа), ключ кладётся в credential
 * `apiKeyEnv` этого провайдера (DSH перечитывает его на каждый запрос), и
 * только после этого в сессию отправляется «продолжай».
 *
 * Провайдеры не создаются и не удаляются: используется постоянный пул, ключ
 * меняется в том провайдере, чей аккаунт отработал. Если свободного аккаунта
 * нет или ключ не удалось подставить/подтвердить — сессии не продлеваются:
 * лимит всё равно исчерпан.
 *
 * Состояние (без секретов) — в ~/.minigen/dsh-tokenharbor-watch.json.
 * Лог — в ~/.minigen/dsh-tokenharbor-watch.log.
 */

import { createHash, randomUUID } from 'node:crypto';
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  writeFileSync,
} from 'node:fs';
import { dirname } from 'node:path';

export const name = 'minigen-tokenharbor-watch';
export const inject = ['credentials', 'sessionController', 'sessionQuery'];

const DEFAULTS = {
  secretsEnvPath: 'C:/Users/valstan/.brain_matrica/secrets.env',
  karmanUrl: '',
  consumer: 'MiniGen-DSH',
  resumeText: 'продолжай',
  statePath: 'C:/Users/valstan/.minigen/dsh-tokenharbor-watch.json',
  logPath: 'C:/Users/valstan/.minigen/dsh-tokenharbor-watch.log',
  sweepIntervalMs: 120000,
  heartbeatMs: 6 * 60 * 60 * 1000,
  noKeyRetryMs: 60000,
  retryDelayMs: 30000,
  // Аккаунт, который не использовался хотя бы столько минут, предпочтительнее:
  // за это время частотный лимит успевает остыть.
  minIdleMinutes: 120,
  // Если старше 2 часов свободных нет — берём самый старый свободный, чтобы
  // работа не вставала.
  fallbackToAnyFree: true,
  // Частотный лимит free-моделей фактически общий (как минимум по IP):
  // перебор аккаунтов его не обходит и только жжёт пул. По умолчанию ждём
  // retry-after и продолжаем с тем же ключом; true — менять аккаунт.
  rotateOnRateLimit: false,
  rateLimitMarginMs: 5000,
  // Аккаунт с ответом «No active plan» / выключенными free-моделями не
  // помечаем исчерпанным: его нужно активировать в TokenHarbor. Пропускаем
  // его в подборе на это время.
  unavailableSkipMs: 30 * 60 * 1000,
  // Сколько раз подряд пробовать получить другой аккаунт, если вендор/проверка
  // забраковали выданный.
  maxKeyPickAttempts: 4,
  vendorAllowanceUrl: 'https://tokenharbor.ai/api/cli/free-tier',
  vendorCheckTimeoutMs: 10000,
  promptTimeoutMs: 30000,
  existingMaxAgeMs: 7 * 24 * 60 * 60 * 1000,
  resumeExistingOnStart: true,
  maxAttemptsPerSession: 5,
  attemptWindowMs: 30 * 60 * 1000,
  // Запасное сравнение по времени, если в логе сессии нет turn/start.
  swapGraceMs: 2 * 60 * 1000,
  // Один активный контур: free-модели TokenHarbor упираются в общий лимит на IP,
  // поэтому одновременно продолжается только одна сессия.
  singleSession: true,
  // Явный список провайдеров TokenHarbor (если baseURL в конфиге не прочитать).
  providers: [],
};

function nowMs() {
  return Date.now();
}

function iso(ms = nowMs()) {
  return new Date(ms).toISOString();
}

function shortId(id) {
  return String(id).replace(/^session-/, '').slice(0, 8);
}

function sha256(text) {
  return createHash('sha256').update(text).digest('hex');
}

function emptyState() {
  return {
    version: 2,
    providers: {},
    handled: {},
    attempts: {},
    skipped: {},
    nextSweepAt: 0,
    nextKeyRetryAt: 0,
    lastError: null,
  };
}

/**
 * Классификация ошибки хода.
 * Возвращает `exhausted` (недельный лимит), `rate_limited` (частотный),
 * `invalid` (401/403), `unavailable` (аккаунт не может бесплатно) или null.
 */
function classifyError(reason) {
  const e = reason?.error;
  if (!e) return null;
  const message = String(e.message ?? '');
  const status = Number(e.status ?? 0);
  const code = String(e.code ?? '');

  if (status === 401 || status === 403) return 'invalid';

  const isRateError = status === 429 || code === 'RATE_LIMIT';
  if (!isRateError) return null;

  if (/sending free-model requests too fast|rate limit reached|rate_limit_exceeded|too many requests/i.test(message)) {
    return 'rate_limited';
  }
  if (/retry in\s+\d+\s*(s|sec|secs|seconds|m|min|mins|minutes)/i.test(message)) {
    return 'rate_limited';
  }
  if (/used this period'?s free allowance|period'?s free allowance|next rolling 7-day period/i.test(message)) {
    return 'exhausted';
  }
  if (/free allowance isn'?t available for this account/i.test(message)) {
    return 'unavailable';
  }
  if (/free_tier_limit_reached/i.test(message)) {
    // Недельный лимит обычно даёт большой retry-after; частотный — маленький.
    const retryAfter = Number(e.providerRetryAfterMs ?? 0);
    if (retryAfter > 0 && retryAfter <= 5 * 60 * 1000) return 'rate_limited';
    return 'exhausted';
  }
  // Прочие 429 (без признаков free tier) считаем частотными.
  return 'rate_limited';
}

/** Сколько ждать после частотного лимита (из providerRetryAfterMs или текста). */
function rateLimitWaitMs(reason) {
  const e = reason?.error;
  const fromProvider = Number(e?.providerRetryAfterMs ?? 0);
  if (fromProvider > 0) return fromProvider;
  const message = String(e?.message ?? '');
  let m = message.match(/retry in\s+(\d+)\s*(s|sec|secs|seconds|m|min|mins|minutes)/i);
  if (m) return Number(m[1]) * (/^m/i.test(m[2]) ? 60000 : 1000);
  m = message.match(/(\d+)\s*min\s*(\d+)?\s*s/i);
  if (m) return Number(m[1]) * 60000 + Number(m[2] || 0) * 1000;
  m = message.match(/next request in\s+(\d+)\s*(s|sec|secs|seconds|m|min|mins|minutes)/i);
  if (m) return Number(m[1]) * (/^m/i.test(m[2]) ? 60000 : 1000);
  return 60000;
}

/** Последняя граница хода: turn/start (идёт) или turn/end (остановлена). */
function lastTurnBoundary(events) {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (ev.type === 'turn/start' || ev.type === 'turn/end') return ev;
  }
  return null;
}

/** Провайдер, который работал в указанном ходе (по событиям до конца хода). */
function providerOfTurn(events, turn, boundarySeq) {
  let startIndex = -1;
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (ev.type === 'turn/start' && ev.data?.turn === turn && (boundarySeq === undefined || ev.seq <= boundarySeq)) {
      startIndex = i;
      break;
    }
  }
  const from = startIndex >= 0 ? startIndex : 0;
  for (let i = events.length - 1; i >= from; i -= 1) {
    const ev = events[i];
    if (boundarySeq !== undefined && typeof ev.seq === 'number' && ev.seq > boundarySeq) continue;
    if (ev.type === 'request/header' && ev.data?.header?.config?.provider) {
      return ev.data.header.config.provider;
    }
    if (ev.type === 'llm/retry' && ev.data?.provider) return ev.data.provider;
    if (ev.type === 'model/selection' && ev.data?.provider) return ev.data.provider;
  }
  // Резерв: последнее известное назначение провайдера до конца хода.
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (boundarySeq !== undefined && typeof ev.seq === 'number' && ev.seq > boundarySeq) continue;
    if (ev.type === 'model/selection' && ev.data?.provider) return ev.data.provider;
    if (ev.type === 'request/header' && ev.data?.header?.config?.provider) {
      return ev.data.header.config.provider;
    }
  }
  return null;
}

/** Последний выбор модели в сессии до конца хода: провайдер/модель. */
function selectedModelOfSession(events, boundarySeq) {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (boundarySeq !== undefined && typeof ev.seq === 'number' && ev.seq > boundarySeq) continue;
    if (ev.type === 'model/selection' && ev.data?.provider) {
      return { provider: ev.data.provider, model: ev.data.model ?? null };
    }
  }
  return null;
}

function turnStartTime(events, turn, boundarySeq) {
  let fallback = null;
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (boundarySeq !== undefined && typeof ev.seq === 'number' && ev.seq > boundarySeq) continue;
    if (ev.type !== 'turn/start') continue;
    if (turn !== undefined && ev.data?.turn === turn) return ev.time;
    if (fallback === null) fallback = ev.time;
  }
  return fallback;
}

function readSecretsEnv(path) {
  const out = {};
  if (!existsSync(path)) return out;
  let text = '';
  try {
    text = readFileSync(path, 'utf8');
  } catch {
    return out;
  }
  for (const line of text.split(/\r?\n/)) {
    const m = line.match(/^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$/);
    if (!m) continue;
    let value = m[2];
    if (
      (value.startsWith('"') && value.endsWith('"')) ||
      (value.startsWith("'") && value.endsWith("'"))
    ) {
      value = value.slice(1, -1);
    }
    out[m[1]] = value;
  }
  return out;
}

export function apply(ctx, config) {
  const cfg = { ...DEFAULTS, ...(config ?? {}) };
  const startedAt = nowMs();
  const pending = new Map();
  let processing = null;
  let stopped = false;
  let ready = false;
  let sweepTimer = null;
  let heartbeatTimer = null;
  let retryTimer = null;
  let retryTimerAt = null;
  let disposeEvent = null;
  let providerRoutesCache = {};
  const running = new Set();

  mkdirSync(dirname(cfg.statePath), { recursive: true });
  mkdirSync(dirname(cfg.logPath), { recursive: true });

  function log(message) {
    const line = `[${iso()}] ${message}`;
    try {
      appendFileSync(cfg.logPath, line + '\n', 'utf8');
    } catch {
      // Лог не должен ронять сторож.
    }
    try {
      console.log('[minigen-tokenharbor-watch] ' + message);
    } catch {
      // no-op
    }
  }

  function loadState() {
    try {
      if (!existsSync(cfg.statePath)) return emptyState();
      const parsed = JSON.parse(readFileSync(cfg.statePath, 'utf8'));
      const state = { ...emptyState(), ...parsed };
      if (state.version !== 2) {
        // Миграция с v1: один глобальный ключ → пул провайдеров.
        state.version = 2;
        state.providers = state.providers && typeof state.providers === 'object' ? state.providers : {};
        delete state.lease;
        delete state.keyHash;
        delete state.lastSwapAt;
        delete state.nextKeyRetryAt;
      }
      if (!state.providers || typeof state.providers !== 'object') state.providers = {};
      if (!state.handled || typeof state.handled !== 'object') state.handled = {};
      if (!state.attempts || typeof state.attempts !== 'object') state.attempts = {};
      if (!state.skipped || typeof state.skipped !== 'object') state.skipped = {};
      return state;
    } catch (error) {
      log('state: не прочитан (' + String(error?.message ?? error) + '), начинаю с пустого');
      return emptyState();
    }
  }

  const state = loadState();

  function pruneState() {
    const cutoff = nowMs() - 14 * 24 * 60 * 60 * 1000;
    const entries = Object.entries(state.handled);
    const kept = entries.filter(([, v]) => (v?.at ?? 0) >= cutoff).slice(-500);
    state.handled = Object.fromEntries(kept);
    const attemptCutoff = nowMs() - cfg.attemptWindowMs;
    for (const [sid, arr] of Object.entries(state.attempts)) {
      if (!Array.isArray(arr)) {
        delete state.attempts[sid];
        continue;
      }
      const next = arr.filter((t) => typeof t === 'number' && t >= attemptCutoff);
      if (next.length) state.attempts[sid] = next;
      else delete state.attempts[sid];
    }
  }

  function saveState() {
    try {
      pruneState();
      const tmp = cfg.statePath + '.tmp';
      writeFileSync(tmp, JSON.stringify(state, null, 2), 'utf8');
      renameSync(tmp, cfg.statePath);
    } catch (error) {
      log('state: не записан (' + String(error?.message ?? error) + ')');
    }
  }

  /** Прочитать маршруты провайдеров из конфигурации DSH (кэшируем последнее удачное). */
  function refreshProviderRoutes() {
    const editor =
      (typeof ctx.get === 'function' ? ctx.get('configEditor') : undefined) ?? ctx.configEditor;
    if (!editor || typeof editor.configuration !== 'function') return providerRoutesCache;
    let rows;
    try {
      rows = editor.configuration();
    } catch (error) {
      log('configEditor.configuration: ' + String(error?.message ?? error));
      return providerRoutesCache;
    }
    const next = {};
    for (const row of rows || []) {
      const entry = row?.entry;
      const entryName = entry?.options?.name ?? entry?.name;
      const entryId = entry?.options?.id ?? entry?.id;
      const raw = {
        ...(row?.inherited || {}),
        ...(row?.override || {}),
      };
      if (!raw.providers && entry?.options?.config?.providers) {
        raw.providers = entry.options.config.providers;
      }
      if (entryName === '@deepseek-ai/dsh-llm-pi-ai' || entryId === 'llm-pi-ai') {
        const providers = raw.providers;
        if (providers && typeof providers === 'object') {
          for (const [pid, p] of Object.entries(providers)) {
            if (!p || typeof p !== 'object') continue;
            next[pid] = {
              apiKeyEnv: p.apiKeyEnv,
              baseURL: p.baseURL,
              displayName: p.displayName,
              models: Array.isArray(p.models)
                ? p.models.map((m) => (typeof m === 'string' ? m : m?.id)).filter(Boolean)
                : [],
            };
          }
        }
      } else if (
        entryName === '@deepseek-ai/dsh-llm-pi-ai/provider' ||
        (typeof entryId === 'string' && entryId.startsWith('llm-pi-ai-'))
      ) {
        const pid = raw.provider;
        if (typeof pid === 'string' && pid) {
          next[pid] = {
            apiKeyEnv: raw.apiKeyEnv,
            baseURL: raw.baseURL,
            displayName: raw.displayName,
            models: Array.isArray(raw.models)
              ? raw.models.map((m) => (typeof m === 'string' ? m : m?.id)).filter(Boolean)
              : [],
          };
        }
      }
    }
    if (Object.keys(next).length > 0) {
      providerRoutesCache = next;
      // Провайдеры, удалённые из настроек DSH, забываем и в state: иначе
      // они продолжают исключать свои аккаунты из подбора.
      let changed = false;
      for (const pid of Object.keys(state.providers)) {
        if (!next[pid]) {
          delete state.providers[pid];
          changed = true;
          log('провайдер ' + pid + ' больше не настроен — убираю из состояния');
        }
      }
      if (changed) saveState();
    }
    return providerRoutesCache;
  }

  /** Ссылка на credential провайдера: из конфига, иначе по соглашению имени. */
  function credentialRefFor(providerId) {
    const route = refreshProviderRoutes()[providerId];
    if (route?.apiKeyEnv) return route.apiKeyEnv;
    return String(providerId).toUpperCase().replace(/[^A-Z0-9]+/g, '_') + '_API_KEY';
  }

  /** Относится ли провайдер к TokenHarbor (для неоднозначных 401/403). */
  function isTokenHarborProvider(providerId) {
    if (Array.isArray(cfg.providers) && cfg.providers.includes(providerId)) return true;
    const route = refreshProviderRoutes()[providerId];
    if (route?.baseURL && /tokenharbor\.ai/i.test(route.baseURL)) return true;
    if (state.providers[providerId]) return true;
    // Конфиг не прочитан — 401/403 не трогаем: вдруг это чужой провайдер.
    // Ошибки free tier (429) обрабатываются и без этой проверки.
    return false;
  }

  async function resolveCredential(ref) {
    if (typeof ctx.credentials.resolve !== 'function') return null;
    try {
      const hit = await ctx.credentials.resolve(ref);
      return hit?.value ?? null;
    } catch {
      return null;
    }
  }

  async function credentialReady(ref) {
    try {
      if (typeof ctx.credentials.resolve === 'function') {
        const hit = await ctx.credentials.resolve(ref);
        if (hit?.value) return true;
      }
      if (typeof ctx.credentials.describe === 'function') {
        const info = await ctx.credentials.describe(ref);
        return Boolean(info?.configured);
      }
    } catch (error) {
      log('credential check ' + ref + ': ' + String(error?.message ?? error));
      return false;
    }
    // Тестовая/упрощённая реализация credential-сервиса без интроспекции.
    return true;
  }

  function karmanEnv() {
    const env = readSecretsEnv(cfg.secretsEnvPath);
    const base = String(cfg.karmanUrl || env.KARMAN_API_URL || '').replace(/\/+$/, '');
    const token = env.SECRETS_TOKEN;
    return { base, token };
  }

  async function karman(method, path, body) {
    const { base, token } = karmanEnv();
    if (!base || !token) {
      throw new Error('KARMAN_API_URL или SECRETS_TOKEN не найдены в ' + cfg.secretsEnvPath);
    }
    const headers = {
      Authorization: 'Bearer ' + token,
      'X-TokenHarbor-Project': cfg.consumer,
    };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const res = await fetch(base + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(20000),
    });
    let data = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    if (!res.ok) {
      const err = new Error(
        'Karman ' + method + ' ' + path + ' -> ' + res.status + ' ' + String(data?.error ?? ''),
      );
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data ?? {};
  }

  async function requestKey({ minIdleMinutes, exclude, currentAccountId }) {
    const params = new URLSearchParams();
    if (currentAccountId) params.set('current_account_id', String(currentAccountId));
    if (minIdleMinutes > 0) params.set('min_idle_minutes', String(minIdleMinutes));
    if (exclude && exclude.length) params.set('exclude', exclude.join(','));
    const qs = params.toString();
    const data = await karman('GET', '/api/tokenharbor/keys/available' + (qs ? '?' + qs : ''));
    if (!data.key) {
      log(
        'Karman не выдал ключ: ' +
          String(data.reason ?? 'unknown') +
          (data.account ? ' (аккаунт #' + data.account.id + ')' : ''),
      );
    }
    return data;
  }

  /** Доклад по ключу: новый КАРМАН найдёт аккаунт по ключу, старый — по id. */
  async function reportKey(key, outcome, accountId) {
    const body = { outcome };
    if (key) body.key = key;
    if (accountId) body.account_id = accountId;
    try {
      const res = await karman('POST', '/api/tokenharbor/keys/report', body);
      log(
        'отчёт по аккаунту #' +
          (res.account_id ?? accountId ?? '?') +
          ': ' +
          outcome,
      );
      return res;
    } catch (error) {
      log(
        'отчёт по ключу не принят: ' +
          String(error?.message ?? error) +
          (accountId ? ' (аккаунт #' + accountId + ')' : ''),
      );
      return null;
    }
  }

  /** Проверить остаток лимита у самого TokenHarbor по свежему ключу. */
  async function vendorAllowance(key) {
    let res;
    try {
      res = await fetch(cfg.vendorAllowanceUrl, {
        method: 'GET',
        headers: { Authorization: 'Bearer ' + key, Accept: 'application/json' },
        signal: AbortSignal.timeout(cfg.vendorCheckTimeoutMs),
      });
    } catch (error) {
      return { ok: false, kind: 'unknown', error: String(error?.message ?? error) };
    }
    if (res.status === 401 || res.status === 403) return { ok: false, kind: 'invalid' };
    if (res.status === 429) return { ok: false, kind: 'unknown', status: 429 };
    if (!res.ok) return { ok: false, kind: 'unknown', status: res.status };
    let data;
    try {
      data = await res.json();
    } catch {
      return { ok: false, kind: 'unknown' };
    }
    const used = Number(data?.used_pct);
    if (data?.exhausted === true || (Number.isFinite(used) && used >= 100)) {
      return { ok: false, kind: 'exhausted' };
    }
    if (data?.models_enabled === false && !data?.on_plan) {
      return { ok: false, kind: 'unavailable' };
    }
    return { ok: true, usedPct: Number.isFinite(used) ? used : null };
  }

  async function keyUsedElsewhere(providerId, key) {
    const hash = sha256(key);
    const ids = new Set([...Object.keys(providerRoutesCache), ...Object.keys(state.providers)]);
    for (const pid of ids) {
      if (pid === providerId) continue;
      if (state.providers[pid]?.keyHash === hash) return true;
      const ref = credentialRefFor(pid);
      if (!ref) continue;
      const value = await resolveCredential(ref);
      if (value && sha256(value) === hash) return true;
    }
    return false;
  }

  function otherAccountIds(providerId) {
    const out = new Set();
    for (const [pid, st] of Object.entries(state.providers)) {
      if (pid !== providerId && st?.accountId) out.add(st.accountId);
    }
    return [...out];
  }

  /** Каталог пула: все аккаунты с остатком и хэшем ключа (без открытых ключей). */
  async function fetchCatalog() {
    try {
      const data = await karman('GET', '/api/tokenharbor/keys/catalog');
      return Array.isArray(data?.accounts) ? data.accounts : null;
    } catch (error) {
      if (error?.status !== 404) log('catalog: ' + String(error?.message ?? error));
      return null;
    }
  }

  /**
   * Выбрать из каталога аккаунт с неисчерпанным лимитом, не занятый сейчас
   * ни одним провайдером DSH. Занятый аккаунт другого потребителя не трогаем;
   * занятый самим DSH (project = наш consumer) — это осиротевший аккаунт,
   * его можно забрать. Сначала — «холодные» (used_at старше minIdleMinutes).
   */
  async function chooseCatalogCandidates(entries, reportedAccountId) {
    const now = nowMs();
    const usedHashes = new Set();
    const ids = new Set([...Object.keys(refreshProviderRoutes()), ...Object.keys(state.providers)]);
    for (const pid of ids) {
      const st = state.providers[pid];
      if (st?.keyHash) usedHashes.add(st.keyHash);
      const ref = credentialRefFor(pid);
      if (!ref) continue;
      const value = await resolveCredential(ref);
      if (value) usedHashes.add(sha256(value));
    }
    const idleCutoff = now - cfg.minIdleMinutes * 60 * 1000;
    const candidates = [];
    for (const a of entries || []) {
      if (!a || !a.key_hash) continue;
      if (a.id === reportedAccountId) continue;
      if (a.invalid) continue;
      if (a.exhausted) continue;
      if (state.skipped[a.id]?.until > now) continue;
      const resetAt = a.reset_at ? Date.parse(a.reset_at) : 0;
      const resetPassed = resetAt > 0 && resetAt <= now;
      if (typeof a.used_pct === 'number' && a.used_pct >= 100 && !resetPassed) continue;
      if (usedHashes.has(a.key_hash)) continue;
      // Занятость в КАРМАНе (7-суточное окно другого проекта) не мешает
      // использовать аккаунт: важно, что лимит не исчерпан, ключ не стоит
      // в провайдерах DSH и аккаунт давно не использовался (пауза прошла).
      candidates.push(a);
    }
    const idle = candidates.filter((a) => {
      const used = a.used_at ? Date.parse(a.used_at) : 0;
      return !used || used <= idleCutoff;
    });
    const pool = idle.length ? idle : cfg.fallbackToAnyFree ? candidates : [];
    pool.sort((a, b) => {
      const ta = a.used_at ? Date.parse(a.used_at) : 0;
      const tb = b.used_at ? Date.parse(b.used_at) : 0;
      if (ta !== tb) return ta - tb;
      return a.id - b.id;
    });
    return pool;
  }

  /**
   * Подменить ключ провайдера: доложить старый аккаунт, взять свободный,
   * проверить остаток и только потом записать credential.
   */
  async function rotateProvider(providerId, outcome, oldKey) {
    const ref = credentialRefFor(providerId);
    if (!ref) {
      state.lastError = 'Не найдена credential-ссылка для провайдера ' + providerId;
      state.nextKeyRetryAt = nowMs() + cfg.retryDelayMs;
      log(state.lastError);
      return false;
    }
    const prev = state.providers[providerId] ?? {};
    let reportedAccountId = prev.accountId ?? null;
    if (oldKey) {
      const reportOutcome =
        outcome === 'invalid'
          ? 'invalid'
          : outcome === 'rate_limited'
            ? 'rate_limited'
            : 'exhausted';
      const res = await reportKey(oldKey, reportOutcome, prev.accountId);
      reportedAccountId = res?.account_id ?? reportedAccountId;
      if (res?.account_id && !prev.accountId) prev.accountId = res.account_id;
    }
    const excludeIds = otherAccountIds(providerId);
    if (reportedAccountId) excludeIds.push(reportedAccountId);

    let catalogCandidates = null;
    try {
      const entries = await fetchCatalog();
      if (entries) {
        catalogCandidates = await chooseCatalogCandidates(entries, reportedAccountId);
        log(
          'каталог КАРМАНа: подходящих аккаунтов ' +
            catalogCandidates.length +
            (catalogCandidates.length
              ? ' (первый — #' + catalogCandidates[0].id + ', idle=' + catalogCandidates[0].used_at + ')'
              : ''),
        );
      }
    } catch (error) {
      log('catalog: ' + String(error?.message ?? error));
    }

    let lastReason = '';
    for (let attempt = 0; attempt < cfg.maxKeyPickAttempts; attempt += 1) {
      let data;
      try {
        if (catalogCandidates && catalogCandidates.length) {
          const candidate = catalogCandidates.shift();
          data = await requestKey({ currentAccountId: candidate.id });
          if (!data?.key || !data?.account || data.account.id !== candidate.id) {
            log('аккаунт #' + candidate.id + ' не подтвердился при выдаче — беру следующий');
            continue;
          }
        } else {
          data = await requestKey({
            minIdleMinutes: cfg.minIdleMinutes,
            exclude: excludeIds,
          });
          if (
            (!data?.key || !data?.account) &&
            cfg.fallbackToAnyFree &&
            cfg.minIdleMinutes > 0 &&
            (data?.reason === 'all_busy' || data?.reason === 'no_accounts')
          ) {
            const free = await requestKey({ minIdleMinutes: 0, exclude: excludeIds });
            if (free?.key && free?.account) {
              log('нет свободных аккаунтов старше ' + cfg.minIdleMinutes + ' мин — беру самый старый свободный');
              data = free;
            }
          }
        }
      } catch (error) {
        state.lastError = String(error?.message ?? error);
        state.nextKeyRetryAt = nowMs() + cfg.retryDelayMs;
        log('rotateProvider(' + providerId + '): ' + state.lastError);
        saveState();
        return false;
      }
      if (!data?.key || !data?.account) {
        state.nextKeyRetryAt = nowMs() + cfg.noKeyRetryMs;
        state.lastError = data?.key
          ? 'КАРМАН не вернул аккаунт вместе с ключом'
          : 'Нет свободного аккаунта TokenHarbor (' + String(data?.reason ?? 'unknown') + ')';
        log('сессии не продлеваю: ' + state.lastError);
        saveState();
        return false;
      }

      if (await keyUsedElsewhere(providerId, data.key)) {
        log('аккаунт #' + data.account.id + ' уже стоит в другом провайдере — возвращаю в пул');
        await reportKey(data.key, 'released', data.account.id);
        continue;
      }

      const check = await vendorAllowance(data.key);
      if (!check.ok) {
        if (check.kind === 'invalid') {
          await reportKey(data.key, 'invalid', data.account.id);
          lastReason = 'ключ отклонён вендором';
          continue;
        }
        if (check.kind === 'exhausted') {
          await reportKey(data.key, 'exhausted', data.account.id);
          lastReason = 'лимит уже исчерпан';
          continue;
        }
        if (check.kind === 'unavailable') {
          // «No active plan» / free-модели выключены — это не исчерпанный лимит.
          // Аккаунт нужно активировать в TokenHarbor; не сжигаем ему 7 дней.
          await reportKey(data.key, 'released', data.account.id);
          state.skipped[data.account.id] = {
            until: nowMs() + cfg.unavailableSkipMs,
            reason: 'no_active_plan',
          };
          saveState();
          log(
            'аккаунт #' +
              data.account.id +
              ' без активного плана (free models не включены) — пропускаю; включите free models в TokenHarbor',
          );
          lastReason = 'нет активного плана';
          continue;
        }
        // Сеть/429/непонятный ответ: доверяем данным КАРМАНа, но не берём
        // аккаунт, который он сам считает исчерпанным.
        if (
          data.account.exhausted === true ||
          (typeof data.account.used_pct === 'number' && data.account.used_pct >= 100)
        ) {
          await reportKey(data.key, 'exhausted', data.account.id);
          lastReason = 'КАРМАН считает лимит исчерпанным';
          continue;
        }
        log(
          'проверка остатка у вендора недоступна (' +
            String(check.error ?? check.status ?? 'unknown') +
            '), беру аккаунт #' +
            data.account.id +
            ' по данным КАРМАНа',
        );
      }

      try {
        await ctx.credentials.set(ref, data.key);
      } catch (error) {
        state.lastError = 'Ключ не записан в credential ' + ref + ': ' + String(error?.message ?? error);
        state.nextKeyRetryAt = nowMs() + cfg.retryDelayMs;
        log('сессии не продлеваю: ' + state.lastError);
        saveState();
        return false;
      }
      if (!(await credentialReady(ref))) {
        state.lastError = 'Ключ не виден в credential ' + ref + ' после установки';
        state.nextKeyRetryAt = nowMs() + cfg.retryDelayMs;
        log('сессии не продлеваю: ' + state.lastError);
        saveState();
        return false;
      }

      state.providers[providerId] = {
        accountId: data.account.id,
        accountName: data.account.name ?? data.account.title ?? null,
        keyHash: sha256(data.key),
        lastSwapAt: nowMs(),
        lastOutcome: outcome,
        lastError: null,
      };
      state.lastError = null;
      state.nextKeyRetryAt = 0;
      saveState();
      log(
        'провайдер ' +
          providerId +
          ' → аккаунт #' +
          data.account.id +
          ' (' +
          (data.account.name || data.account.title || '?') +
          '), причина: ' +
          outcome +
          (check.ok && check.usedPct !== null ? ', free ' + check.usedPct + '%' : ''),
      );
      return true;
    }

    state.lastError = 'Не удалось подобрать аккаунт: ' + (lastReason || 'пул не дал пригодный ключ');
    state.nextKeyRetryAt = nowMs() + cfg.retryDelayMs;
    log('сессии не продлеваю: ' + state.lastError);
    saveState();
    return false;
  }

  function markHandled(item) {
    state.handled[item.key] = {
      at: nowMs(),
      sessionId: item.sessionId,
      turn: item.turn,
      seq: item.seq,
    };
    pending.delete(item.key);
    saveState();
  }

  /** Прочитать сессию и понять, какой провайдер работал в упавшем ходе. */
  async function prepareItem(item) {
    let snapshot;
    try {
      snapshot = await ctx.sessionQuery.readSession(item.sessionId);
    } catch (error) {
      log('сессия ' + shortId(item.sessionId) + ' не прочитана: ' + String(error?.message ?? error));
      return null;
    }
    const boundary = lastTurnBoundary(snapshot.events);
    if (!boundary || boundary.type !== 'turn/end' || boundary.seq !== item.seq) {
      log('сессия ' + shortId(item.sessionId) + ': ошибка уже не последняя — не трогаю');
      markHandled(item);
      return null;
    }
    const outcome = classifyError(boundary.data?.reason);
    if (!outcome) {
      markHandled(item);
      return null;
    }
    const providerId = providerOfTurn(snapshot.events, item.turn, item.seq);
    if (!providerId) {
      log('сессия ' + shortId(item.sessionId) + ': не понял, какой провайдер работал — нужен человек');
      markHandled(item);
      return null;
    }
    const selected = selectedModelOfSession(snapshot.events, item.seq);
    const configured = refreshProviderRoutes();
    const configuredIds = Object.keys(configured);
    const selectedIsRemoved =
      selected?.provider &&
      configuredIds.length === 1 &&
      !configured[selected.provider] &&
      selected.provider !== configuredIds[0];
    if (selectedIsRemoved) {
      const targetProvider = configuredIds[0];
      const targetModels = configured[targetProvider]?.models ?? [];
      const targetModel = targetModels.includes(selected.model)
        ? selected.model
        : targetModels[0] ?? selected.model ?? 'deepseek-v4.1-flash:free';
      item.rebind = { provider: targetProvider, model: targetModel };
      item.providerId = targetProvider;
      item.failedProviderId = providerId;
      item.modelMismatch = true;
      log(
        'сессия ' +
          shortId(item.sessionId) +
          ': провайдер ' +
          selected.provider +
          ' удалён из настроек — переключаю на ' +
          targetProvider +
          '/' +
          targetModel,
      );
    } else if (outcome === 'invalid' && !isTokenHarborProvider(providerId)) {
      log('сессия ' + shortId(item.sessionId) + ': 401/403 у провайдера ' + providerId + ' не TokenHarbor — не трогаю');
      markHandled(item);
      return null;
    } else if (selected && selected.provider && selected.provider !== providerId) {
      log(
        'сессия ' +
          shortId(item.sessionId) +
          ': в сессии выбрана модель провайдера ' +
          selected.provider +
          ', а ошибка пришла от ' +
          providerId +
          ' — ключ упавшего провайдера не меняю, продолжаю с выбранным',
      );
      item.providerId = selected.provider;
      item.failedProviderId = providerId;
      item.modelMismatch = true;
    } else {
      item.providerId = providerId;
      item.failedProviderId = providerId;
    }
    item.outcome = outcome;
    item.turnStartedAt = turnStartTime(snapshot.events, item.turn, item.seq);
    if (outcome === 'rate_limited' && !cfg.rotateOnRateLimit && !item.notBefore) {
      item.retryAfterMs = rateLimitWaitMs(boundary.data?.reason);
      item.notBefore = nowMs() + item.retryAfterMs + cfg.rateLimitMarginMs;
    }
    return item;
  }

  /** Нужен ли для этой остановки новый ключ, а не повтор текущего. */
  function itemNeedsFreshKey(item) {
    const lastSwapAt = state.providers[item.providerId]?.lastSwapAt ?? 0;
    if (!lastSwapAt) return true;
    if (item.turnStartedAt !== null && item.turnStartedAt !== undefined) {
      return item.turnStartedAt >= lastSwapAt;
    }
    return item.time > lastSwapAt + cfg.swapGraceMs;
  }

  async function resumeSession(item) {
    let snapshot;
    try {
      snapshot = await ctx.sessionQuery.readSession(item.sessionId);
    } catch (error) {
      log('сессия ' + shortId(item.sessionId) + ' не прочитана: ' + String(error?.message ?? error));
      pending.delete(item.key);
      return false;
    }
    const boundary = lastTurnBoundary(snapshot.events);
    if (!boundary || boundary.type !== 'turn/end' || boundary.seq !== item.seq) {
      log('сессия ' + shortId(item.sessionId) + ': ошибка уже не последняя — не трогаю');
      markHandled(item);
      return true;
    }
    const reason = boundary.data?.reason;
    const outcome = classifyError(reason);
    if (!outcome) {
      markHandled(item);
      return true;
    }
    const selected = item.rebind ? null : selectedModelOfSession(snapshot.events, item.seq);
    const providerId = selected?.provider ?? providerOfTurn(snapshot.events, item.turn, item.seq);
    if (!item.rebind && providerId && providerId !== item.providerId) {
      log(
        'сессия ' +
          shortId(item.sessionId) +
          ': провайдер уже сменён (' +
          item.providerId +
          ' → ' +
          providerId +
          ') — не трогаю',
      );
      markHandled(item);
      return true;
    }
    if (item.rebind) {
      try {
        if (typeof ctx.sessionController.selectModel === 'function') {
          await ctx.sessionController.selectModel({
            sessionId: item.sessionId,
            provider: item.rebind.provider,
            model: item.rebind.model,
          });
          log(
            'сессия ' +
              shortId(item.sessionId) +
              ': модель переключена на ' +
              item.rebind.provider +
              '/' +
              item.rebind.model,
          );
        } else {
          log('сессия ' + shortId(item.sessionId) + ': selectModel недоступен — продолжаю как есть');
        }
      } catch (error) {
        log(
          'сессия ' +
            shortId(item.sessionId) +
            ': не удалось переключить модель — ' +
            String(error?.message ?? error),
        );
        pending.set(item.key, item);
        return false;
      }
    }
    pruneState();
    const arr = Array.isArray(state.attempts[item.sessionId]) ? state.attempts[item.sessionId] : [];
    if (arr.length >= cfg.maxAttemptsPerSession && item.outcome !== 'rate_limited') {
      // Не хороним сессию навсегда: после окна попыток ждём ещё раз.
      // Иначе одна серия частых ошибок оставляла нитку висеть до ручного вмешательства.
      item.notBefore = nowMs() + cfg.attemptWindowMs + 1000;
      pending.set(item.key, item);
      log(
        'сессия ' +
          shortId(item.sessionId) +
          ': ' +
          arr.length +
          ' продолжений за окно — пауза до ' +
          iso(item.notBefore),
      );
      saveState();
      return false;
    }
    try {
      await ctx.sessionController.prompt(
        {
          sessionId: item.sessionId,
          requestId: randomUUID(),
          mode: 'queue',
          content: [{ type: 'text', text: cfg.resumeText }],
        },
        AbortSignal.timeout(cfg.promptTimeoutMs),
      );
      arr.push(nowMs());
      state.attempts[item.sessionId] = arr;
      running.add(item.sessionId);
      log(
        'сессия ' +
          shortId(item.sessionId) +
          ': отправлено «' +
          cfg.resumeText +
          '» (ход ' +
          item.turn +
          ', провайдер ' +
          item.providerId +
          ', попытка ' +
          arr.length +
          ')',
      );
      markHandled(item);
      return true;
    } catch (error) {
      log(
        'сессия ' +
          shortId(item.sessionId) +
          ': «' +
          cfg.resumeText +
          '» не принято — ' +
          String(error?.message ?? error),
      );
      pending.set(item.key, item);
      state.nextKeyRetryAt = nowMs() + cfg.retryDelayMs;
      saveState();
      return false;
    }
  }

  async function processPending() {
    if (!ready || stopped || processing) return;
    if (pending.size === 0) return;
    if (cfg.singleSession && running.size > 0) return;
    if (nowMs() < state.nextKeyRetryAt) {
      scheduleWakeAt(state.nextKeyRetryAt);
      return;
    }
    processing = (async () => {
      try {
        pruneState();
        const allItems = [...pending.values()];
        if (allItems.length === 0) return;
        const now = nowMs();
        const items = allItems.filter((item) => !item.notBefore || item.notBefore <= now);
        if (items.length === 0) return;
        const byProvider = new Map();
        let nextWake = null;
        for (const item of items) {
          const prepared = await prepareItem(item);
          if (!prepared) continue;
          if (prepared.notBefore && prepared.notBefore > nowMs()) {
            // Частотный лимит: ждём retry-after, а не шлём «продолжай» сразу.
            if (nextWake === null || prepared.notBefore < nextWake) nextWake = prepared.notBefore;
            continue;
          }
          if (!byProvider.has(prepared.providerId)) byProvider.set(prepared.providerId, []);
          byProvider.get(prepared.providerId).push(prepared);
        }
        if (nextWake !== null) scheduleWakeAt(nextWake);
        for (const [providerId, group] of byProvider) {
          if (stopped) return;
          const rotateGroup = group.filter((item) => !item.modelMismatch);
          let needsFresh = false;
          for (const item of rotateGroup) {
            // Частотный лимит по умолчанию лечим сменой аккаунта на самый
            // старый по использованию с остатком лимита.
            if (item.outcome === 'rate_limited' && !cfg.rotateOnRateLimit) continue;
            if (itemNeedsFreshKey(item)) {
              needsFresh = true;
              break;
            }
          }
          const ref = credentialRefFor(providerId);
          let ok = true;
          let rotated = false;
          if (rotateGroup.length === 0) {
            // Выбор модели в сессии указывает на другого провайдера:
            // ключ упавшего не трогаем, только проверяем, что у выбранного есть ключ.
            ok = await credentialReady(ref);
            if (!ok) {
              const oldKey = await resolveCredential(ref);
              ok = await rotateProvider(providerId, group[0].outcome, oldKey);
              rotated = ok;
            }
          } else if (needsFresh) {
            const oldKey = await resolveCredential(ref);
            ok = await rotateProvider(providerId, group[0].outcome, oldKey);
            rotated = ok;
          } else {
            ok = await credentialReady(ref);
            if (!ok) {
              const oldKey = await resolveCredential(ref);
              ok = await rotateProvider(providerId, group[0].outcome, oldKey);
              rotated = ok;
            }
          }
          if (!ok) continue; // элементы остаются в pending до следующей попытки
          for (const item of group) {
            if (stopped) return;
            // Смена аккаунта — это не повтор той же ошибки: сессии даётся
            // новая попытка, иначе пять смен подряд останавливали работу
            // на полчаса, хотя аккаунты ещё есть.
            if (rotated) delete state.attempts[item.sessionId];
            pending.delete(item.key);
            await resumeSession(item);
            if (cfg.singleSession && running.has(item.sessionId)) return;
          }
        }
      } catch (error) {
        state.lastError = String(error?.message ?? error);
        state.nextKeyRetryAt = nowMs() + cfg.retryDelayMs;
        log('processPending: ' + state.lastError);
        saveState();
      } finally {
        processing = null;
        if (pending.size && ready && !stopped) {
          if (hasReadyPending() && nowMs() >= state.nextKeyRetryAt) {
            queueMicrotask(() => {
              void processPending();
            });
          } else {
            const wake = nextPendingWakeAt();
            const retryAt = state.nextKeyRetryAt > nowMs() ? state.nextKeyRetryAt : 0;
            const target = wake && retryAt ? Math.min(wake, retryAt) : wake || retryAt;
            if (target) {
              scheduleWakeAt(target);
            } else {
              queueMicrotask(() => {
                void processPending();
              });
            }
          }
        }
      }
    })();
    await processing;
  }

  function hasReadyPending() {
    const now = nowMs();
    for (const item of pending.values()) {
      if (!item.notBefore || item.notBefore <= now) return true;
    }
    return false;
  }

  /** При старте подхватить уже идущие ходы, чтобы не запустить вторую сессию. */
  async function hydrateRunning() {
    if (!cfg.singleSession) return;
    try {
      const records = await ctx.sessionQuery.listSessions();
      for (const record of records) {
        if (!record?.live) continue;
        const header = record.header;
        if (!header || header.origin === 'subagent') continue;
        let snapshot;
        try {
          snapshot = await ctx.sessionQuery.readSession(header.id);
        } catch {
          continue;
        }
        const boundary = lastTurnBoundary(snapshot.events);
        if (boundary && boundary.type !== 'turn/end') running.add(header.id);
      }
    } catch (error) {
      log('hydrateRunning: ' + String(error?.message ?? error));
    }
  }

  /** Убрать сессии, у которых ход уже закончился, но событие не дошло. */
  async function reconcileRunning() {
    if (!cfg.singleSession || running.size === 0) return;
    for (const id of [...running]) {
      try {
        const snapshot = await ctx.sessionQuery.readSession(id);
        const boundary = lastTurnBoundary(snapshot.events);
        if (!boundary || boundary.type === 'turn/end') running.delete(id);
      } catch {
        running.delete(id);
      }
    }
  }

  function nextPendingWakeAt() {
    let earliest = null;
    for (const item of pending.values()) {
      if (item.notBefore && item.notBefore > nowMs()) {
        if (earliest === null || item.notBefore < earliest) earliest = item.notBefore;
      }
    }
    return earliest;
  }

  function scheduleWakeAt(timestamp) {
    if (stopped) return;
    if (retryTimer) {
      if (retryTimerAt !== null && retryTimerAt <= timestamp) return;
      clearTimeout(retryTimer);
      retryTimer = null;
    }
    retryTimerAt = timestamp;
    retryTimer = setTimeout(() => {
      retryTimer = null;
      retryTimerAt = null;
      void processPending();
    }, Math.max(0, timestamp - nowMs()));
    retryTimer.unref?.();
  }

  function scheduleRetry() {
    scheduleWakeAt(state.nextKeyRetryAt);
  }

  function enqueue(item) {
    const key = item.sessionId + ':' + item.turn + ':' + item.seq;
    if (state.handled[key] || pending.has(key)) return;
    pending.set(key, { ...item, key });
    void processPending();
  }

  async function sweep() {
    if (!ready || stopped) return;
    if (nowMs() < state.nextSweepAt) return;
    state.nextSweepAt = nowMs() + cfg.sweepIntervalMs;
    saveState();
    await reconcileRunning();
    let records;
    try {
      records = await ctx.sessionQuery.listSessions();
    } catch (error) {
      log('sweep: listSessions — ' + String(error?.message ?? error));
      return;
    }
    for (const record of records) {
      if (stopped) return;
      const header = record?.header;
      if (!header || header.origin === 'subagent') continue;
      let snapshot;
      try {
        snapshot = await ctx.sessionQuery.readSession(header.id);
      } catch {
        continue;
      }
      const boundary = lastTurnBoundary(snapshot.events);
      if (!boundary || boundary.type !== 'turn/end') continue;
      const outcome = classifyError(boundary.data?.reason);
      if (!outcome) continue;
      const key = header.id + ':' + boundary.data.turn + ':' + boundary.seq;
      if (state.handled[key] || pending.has(key)) continue;
      if (!cfg.resumeExistingOnStart && boundary.time < startedAt) continue;
      if (nowMs() - boundary.time > cfg.existingMaxAgeMs) continue;
      log(
        'найдена остановленная по ключу сессия ' +
          shortId(header.id) +
          ' (ход ' +
          boundary.data.turn +
          ', ' +
          outcome +
          ')',
      );
      enqueue({
        sessionId: header.id,
        turn: boundary.data.turn,
        seq: boundary.seq,
        time: boundary.time,
        outcome,
      });
    }
    await processPending();
  }

  async function heartbeat() {
    if (stopped) return;
    // Только обновляем представление о провайдерах; аккаунты не занимаем.
    refreshProviderRoutes();
  }

  ctx.effect(() => {
    (async () => {
      log('сторож запущен (consumer=' + cfg.consumer + ', пул провайдеров' + (cfg.singleSession ? ', одна сессия' : '') + ')');
      refreshProviderRoutes();
      await hydrateRunning();
      ready = true;

      disposeEvent = ctx.on('session/event', (session, event) => {
        try {
          if (event?.type === 'turn/start') {
            running.add(session.id);
            return;
          }
          if (event?.type !== 'turn/end') return;
          running.delete(session.id);
          if (session?.header?.origin === 'subagent') {
            void processPending();
            return;
          }
          const outcome = classifyError(event.data?.reason);
          if (!outcome) {
            void processPending();
            return;
          }
          enqueue({
            sessionId: session.id,
            turn: event.data.turn,
            seq: event.seq,
            time: event.time,
            outcome,
          });
        } catch (error) {
          log('session/event: ' + String(error?.message ?? error));
        }
      });

      await sweep();
      sweepTimer = setInterval(() => {
        void sweep();
      }, cfg.sweepIntervalMs);
      heartbeatTimer = setInterval(() => {
        void heartbeat();
      }, cfg.heartbeatMs);
      sweepTimer.unref?.();
      heartbeatTimer.unref?.();
    })().catch((error) => {
      log('bootstrap: ' + String(error?.stack ?? error));
    });

    return () => {
      stopped = true;
      ready = false;
      if (sweepTimer) clearInterval(sweepTimer);
      if (heartbeatTimer) clearInterval(heartbeatTimer);
      if (retryTimer) clearTimeout(retryTimer);
      try {
        disposeEvent?.();
      } catch {
        // no-op
      }
    };
  }, 'minigen-tokenharbor-watch');
}
