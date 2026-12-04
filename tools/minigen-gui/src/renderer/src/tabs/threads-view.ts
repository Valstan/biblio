/**
 * Единый перечень ниток — **чистая логика**, без React и без сети.
 *
 * Заказ владельца (01.12.2026, промт КАРМАНА #477): «вкладки с агентами и с
 * кругом флота в окне программы надо свести в одну, ниток не делить на „таких и
 * не таких“ — это одно и то же».
 *
 * Что здесь:
 * - **одна модель нитки** (`ThreadRow`): название, область, что делает, режим,
 *   состояние словами, pid, репозиторий, рабочее дерево и ветка;
 * - **сборка списка** из трёх источников: чаты программы (`agents.chats`),
 *   живые сессии машины (`fleet.status.sessions`) и круг флота
 *   (`fleet.status.circle`) — **без деления на группы**: режим запуска это
 *   столбец, а не разные списки;
 * - **правила закрытия**: закрытие = остановить нитку и убрать переписку из
 *   списка, но ожидающий вопрос агента теряться не должен;
 * - **куда брать историю**: у чата внутри программы — из хранилища чатов, у
 *   нитки вне программы — из сессии области (`sessions.read`).
 *
 * ⚠️ Никаких выдуманных данных: чего нет — показываем «—», а не догадку.
 * Пустой снимок — пустой список и честное «флот не спросили», а не ошибка.
 *
 * Проверяется тестом (`tests/threads-view.test.ts`) — правило владельца:
 * приёмка правилом, а не «на глаз».
 */

import type { AgentChat, DesktopSnapshot, FleetSnapshot } from '@shared/types'
import { stateTone, type Tone } from './fleet-view'
import { launchLabel } from './launch-view'

/** Значок «нет данных» — тот же, что в остальном окне. */
const DASH = '—'

/**
 * Источник нитки — **столбец**, а не группировка.
 *
 * ⚠️ Владелец прямо просил не делить нитки на «таких и не таких». Поэтому
 * источник показывается в строке (словом), а список остаётся один.
 *
 * ⚠️ `desktop` — сессия **живого десктопа владельца** (промт КАРМАНА #511):
 * это не «вне программы» и не «вкладка», а сессия, открытая у него в окне
 * MiniMax Code. Отдельный источник нужен, чтобы отличать: ею можно
 * управлять (послать команду, сменить аккаунт).
 */
export type ThreadSource = 'program' | 'fleet' | 'desktop'

/** Откуда брать историю переписки нитки. */
export type ThreadHistory = 'chat' | 'session' | 'desktop' | 'none'

/** Строка единого списка ниток. */
export interface ThreadRow {
  /** Ключ строки (уникален в списке). */
  key: string
  /** Название нитки. */
  title: string
  /** Слаг агента (по нему мост останавливает нитку программы). */
  slug: string
  /** Область (вход агента). */
  area: string
  /** Что нитка делает (задание или промт). */
  task: string
  /** Режим запуска — машинное значение (`desktop` / `tab` / `headless`). */
  mode: string
  /** Режим запуска словами (столбец «Режим»). */
  modeTitle: string
  /** Состояние словами (как в таблице флота). */
  state: string
  /** Тон подписи состояния. */
  tone: Tone
  /** pid процесса нитки (0 — нет). */
  pid: number
  /** Репозиторий нитки. */
  repo: string
  /** Рабочее дерево нитки (папка, в которой идёт работа). */
  worktree: string
  /** Ветка нитки в этом дереве. */
  branch: string
  /** Ключ чата программы (пусто — нитка вне программы). */
  chatKey: string
  /** Чужая нитка (круг флота)? */
  foreign: boolean
  /** Ждёт ли нитка ответа владельца. */
  pending: boolean
  /** Сколько реплик в переписке программы. */
  messages: number
  /** Откуда брать историю. */
  history: ThreadHistory
  /** id сессии рантайма (если есть). */
  sessionId: string
  /** Источник нитки (столбец). */
  source: ThreadSource
  /**
   * Где нитка **физически исполняется** (заказ владельца 01.12: «не вижу,
   * где они выполняются»): папка и область.
   */
  where: string
  /** Сколько памяти ест нитка (МБ; 0 — не измерено). */
  memoryMb: number
  /** Можно ли из окна послать команду этой нитке. */
  canSend: boolean
  /** Ключ области живого десктопа (`p-brain2`) — для команд десктопа. */
  desktopKey: string
  /**
   * Идёт ли сейчас ход агента (мост знает — он его ведёт).
   *
   * ⚠️ Заказ владельца 04.12: работающая и отработавшая нитки выглядели
   * одинаково («всё молчит») — теперь видно, кто работает.
   */
  busy: boolean
  /**
   * Итог последнего хода (`done` / `limit` / `stopped` / …).
   *
   * ⚠️ `limit` ⇒ работа **не закончена** (ход уперся в лимит шагов).
   */
  lastStatus: string
}

/** Вход сборки списка. */
export interface ThreadInput {
  /** Чаты агентов программы и круга флота (`agents.chats`). */
  chats: AgentChat[]
  /** Снимок флота (`fleet.status`) — живые сессии и круг. */
  fleet: FleetSnapshot | null
  /**
   * Снимок живого десктопа (`desktop.discover`) — сессии, открытые у
   * владельца в его MiniMax Code.
   */
  desktop?: DesktopSnapshot | null
}

// ── состояния ниток (словами — как в таблице флота) ──────────────────────────

/** Идёт работа: живая сессия нитки. */
export const STATE_WORKING = 'работает'
/** Процесс на месте, а сессия закрыта (словарь флота). */
export const STATE_IDLE_WORKER = 'воркер жив, сессия закрыта'
/** Ждёт очереди. */
export const STATE_WAITING = 'ждёт'
/** Готов взять работу. */
export const STATE_READY = 'готов'
/** Место забронировано. */
export const STATE_RESERVED = 'место забронировано'
/** Начинает. */
export const STATE_STARTING = 'начинает'
/** Процесс упал. */
export const STATE_DEAD = 'воркер упал'
/** Нитка ждёт ответа владельца. */
export const STATE_QUESTION = 'есть вопрос'
/** Нитка не запущена. */
export const STATE_IDLE = 'не запущена'
/**
 * Ход уперся в лимит шагов — работа **не закончена**.
 *
 * ⚠️ Живой случай 04.12: ответ заканчивался «достигнут лимит шагов», а нитка
 * выглядела сделанной: работа висела на полпути, и владелец не знал, что её
 * надо продолжать.
 */
export const STATE_UNFINISHED = 'не закончено'
/** Нитка вне программы (её ведёт круг). */
export const MODE_OUTSIDE = 'вне программы'

/** Ключ строки нитки круга (по области). */
export function fleetKey(area: string): string {
  return `fleet:${(area || '').trim()}`
}

/**
 * Режим запуска словами — **столбец**, а не разные списки.
 *
 * ⚠️ Пустой режим — «вне программы»: нитка живёт вне окна (её ведёт круг) —
 * а не «свой десктоп» по умолчанию: выдумывать режим нельзя.
 */
export function modeTitleOf(mode: string | undefined, foreign: boolean): string {
  const value = (mode || '').trim()
  if (value) return launchLabel(value)
  if (foreign) return MODE_OUTSIDE
  return DASH
}

/** Тон состояния нитки (словарь флота + «есть вопрос» + «не закончено»). */
export function threadTone(state: string): Tone {
  if (state === STATE_QUESTION) return 'warn'
  // ⚠️ «Не закончено» — работа брошена на полпути: это **предупреждение**,
  // а не спокойное «молчит» (живой случай 04.12).
  if (state === STATE_UNFINISHED) return 'warn'
  return stateTone(state)
}

/**
 * Собрать единый список ниток.
 *
 * ⚠️ **Порядок источников не виден**: строки сортируются по названию, чтобы
 * список не выглядел «сначала программа, потом круг» (владелец просил один
 * список без деления на группы).
 */
export function threadRows(input: ThreadInput): ThreadRow[] {
  const chats = input.chats ?? []
  const fleet = input.fleet ?? null
  const rows: ThreadRow[] = []
  const byKey = new Map<string, ThreadRow>()
  /** Нитки по id сессии — чтобы узнать, чья это сессия. */
  const bySession = new Map<string, ThreadRow>()
  /** Нитки по области — к какому списку относится живая сессия. */
  const byArea = new Map<string, ThreadRow[]>()

  const make = (key: string, seed: Partial<ThreadRow>): ThreadRow => {
    const row: ThreadRow = {
      key,
      title: DASH,
      slug: '',
      area: '',
      task: '',
      mode: '',
      modeTitle: DASH,
      state: STATE_IDLE,
      tone: threadTone(STATE_IDLE),
      pid: 0,
      repo: '',
      worktree: '',
      branch: '',
      chatKey: '',
      foreign: false,
      pending: false,
      messages: 0,
      history: 'none',
      sessionId: '',
      source: 'program',
      where: '',
      memoryMb: 0,
      canSend: false,
      desktopKey: '',
      busy: false,
      lastStatus: '',
      ...seed
    }
    rows.push(row)
    byKey.set(key, row)
    return row
  }

  const touch = (row: ThreadRow, patch: Partial<ThreadRow>): void => {
    for (const [name, value] of Object.entries(patch)) {
      if (value === undefined || value === null || value === '') continue
      ;(row as unknown as Record<string, unknown>)[name] = value
    }
  }

  const remember = (row: ThreadRow): void => {
    const area = (row.area || '').trim()
    if (!area) return
    const list = byArea.get(area) ?? []
    list.push(row)
    byArea.set(area, list)
  }

  // ── (1) Свои агенты программы: нитки, у которых есть переписка ────────────
  for (const chat of chats) {
    if (!chat || chat.foreign) continue
    const key = (chat.key || '').trim()
    if (!key) continue
    const row = make(key, {
      title: (chat.title || chat.slug || key).trim(),
      slug: (chat.slug || '').trim(),
      area: (chat.area || '').trim(),
      mode: (chat.mode || '').trim(),
      modeTitle: modeTitleOf(chat.mode, false),
      pid: Number(chat.pid || 0),
      memoryMb: Number(chat.ram_mb || 0),
      worktree: (chat.worktree || '').trim(),
      branch: (chat.branch || '').trim(),
      chatKey: key,
      pending: Boolean(chat.pending),
      messages: Number(chat.messages || 0),
      sessionId: (chat.session_id || '').trim(),
      source: 'program',
      history: 'chat',
      busy: Boolean(chat.busy),
      lastStatus: (chat.last_status || '').trim()
    })
    if (row.sessionId) bySession.set(row.sessionId, row)
    remember(row)
  }

  // ── (2) Круг флота: состав проектов и их состояние ───────────────────────
  for (const project of fleet?.circle ?? []) {
    const area = (project.area || project.section || '').trim()
    if (!area) continue
    const key = fleetKey(area)
    let row = byKey.get(key) ?? null
    if (!row) {
      row = make(key, {
        title: (project.section || area).trim(),
        area,
        source: 'fleet',
        foreign: true,
        modeTitle: MODE_OUTSIDE
      })
      remember(row)
    }
    const prompts = (project.prompts_titles ?? []).filter(Boolean).join(' · ')
    touch(row, {
      title: row.title === DASH ? (project.section || area).trim() : row.title,
      repo: (project.repo || '').trim(),
      worktree: (project.clone || '').trim() || row.worktree,
      branch: (project.base_branch || '').trim() || row.branch,
      task: row.task || prompts
    })
    if (project.worker_pid) row.pid = Number(project.worker_pid)
    // ⚠️ Состояние проекта — **словами круга**: он знает про бронь, очередь и
    // упавшего воркера лучше окна.
    if (!row.pending) {
      row.state = (project.state || STATE_READY).trim()
      row.tone = threadTone(row.state)
    }
  }

  // ── (3) Нитки круга: записи `agent:fleet-<область>` ───────────────────────
  for (const chat of chats) {
    if (!chat || !chat.foreign) continue
    const area = (chat.area || chat.slug.replace(/^fleet-/, '') || '').trim()
    if (!area) continue
    const key = fleetKey(area)
    let row = byKey.get(key) ?? null
    if (!row) {
      row = make(key, {
        title: (chat.title || area).trim(),
        area,
        source: 'fleet',
        foreign: true,
        modeTitle: MODE_OUTSIDE
      })
      remember(row)
    }
    touch(row, {
      title: (chat.title || area).trim(),
      mode: (chat.mode || '').trim(),
      modeTitle: modeTitleOf(chat.mode, true),
      worktree: (chat.worktree || '').trim() || row.worktree,
      branch: (chat.branch || '').trim() || row.branch,
      chatKey: (chat.key || '').trim(),
      pending: Boolean(chat.pending),
      messages: Number(chat.messages || 0),
      sessionId: (chat.session_id || '').trim() || row.sessionId,
      busy: Boolean(chat.busy),
      lastStatus: (chat.last_status || '').trim() || row.lastStatus
    })
    // ⚠️ Нитка круга, поднятая **внутри программы** (вкладкой), — её
    // переписка в хранилище чатов; нитка вне программы — в сессии области.
    //
    // ⚠️ Решает **не** сам факт записи в реестре, а где лежит переписка:
    // в хранилище чатов (реплики уже есть или чат открыт в окне) — значит
    // нитка внутри программы; иначе — в сессии области.
    const sessionId = (chat.session_id || '').trim()
    const hasLetters = Number(chat.messages || 0) > 0 || Boolean(chat.open)
    if (hasLetters) row.history = 'chat'
    else if (sessionId) row.history = 'session'
    else row.history = 'none'
    if (row.sessionId) bySession.set(row.sessionId, row)
  }

  // ── (4) Живые сессии машины: нитки, которые сейчас работают ─────────────
  for (const session of fleet?.sessions ?? []) {
    const sessionId = (session.session_id || '').trim()
    const area = (session.area || '').trim()
    if (!sessionId) continue
    const worktree = (session.worktree || '').trim()
    let row = bySession.get(sessionId) ?? null
    if (!row) {
      const candidates = (byArea.get(area) ?? []).filter(
        (item) => !item.sessionId || item.sessionId === sessionId
      )
      // ⚠️ Один и тот же проект могут вести двое: агент программы в своём
      // дереве и воркер круга в worktree. Различаем по **рабочему дереву**:
      // чужое дерево — чужая нитка (ADR-0011: один писатель — одно дерево).
      row =
        candidates.find(
          (item) => !item.foreign && worktree && item.worktree === worktree
        ) ??
        candidates.find((item) => item.foreign) ??
        candidates.find((item) => !item.foreign) ??
        null
    }
    if (!row) {
      row = make(`session:${sessionId}`, {
        title: (session.title || area || DASH).trim(),
        area,
        source: 'fleet',
        foreign: true,
        modeTitle: MODE_OUTSIDE
      })
      remember(row)
    }
    touch(row, {
      sessionId,
      task: (session.title || '').trim() || row.task,
      worktree: worktree || row.worktree,
      branch: (session.branch || '').trim() || row.branch
    })
    bySession.set(sessionId, row)
    if (row.pending) {
      row.state = STATE_QUESTION
      row.tone = threadTone(row.state)
    } else {
      row.state = STATE_WORKING
      row.tone = threadTone(row.state)
    }
    // ⚠️ Нитка вне программы: переписка лежит в сессии области, а не в
    // хранилище чатов программы.
    //
    // ⚠️ Но если переписка **уже в окне** (реплики есть или чат открыт) —
    // она в хранилище чатов: тогда показываем её оттуда, а не из сессии.
    if (row.history !== 'chat') row.history = 'session'
  }

  // ── (5) Живой десктоп владельца: сессии, открытые у него в окне ──────────
  //
  // ⚠️ Промт КАРМАНА #511: заказ владельца — «не вижу, где они выполняются».
  // Поэтому строка десктопа говорит **где** (папка и область) и **сколько
  // памяти ест**, а режим — «свой десктоп»: это не «вне программы» и не
  // «вкладка», а сессия, которой можно управлять из окна.
  const desktop = input.desktop ?? null
  for (const area of desktop?.desktops ?? []) {
    for (const session of area.sessions ?? []) {
      const sessionId = (session.session_id || '').trim()
      if (!sessionId) continue
      const key = `desktop:${sessionId}`
      let row = bySession.get(sessionId) ?? null
      if (!row) {
        row = make(key, {
          title: (session.title || area.title || DASH).trim(),
          area: area.slug || area.key,
          source: 'desktop',
          mode: 'desktop',
          modeTitle: launchLabel('desktop'),
          desktopKey: area.key
        })
        remember(row)
      }
      touch(row, {
        title: (session.title || row.title).trim(),
        sessionId,
        task: (session.title || '').trim() || row.task,
        where: area.workspace || area.folder || area.dir,
        memoryMb: Number(area.ram_mb || 0),
        canSend: true
      })
      row.history = 'desktop'
      bySession.set(sessionId, row)
      // Состояние — по вердикту сторожа («работает», «готова», …).
      const verdict = (session.verdict || '').trim()
      if (verdict) {
        row.state = verdict
        row.tone = threadTone(row.state)
      }
    }
  }

  // ── (6) Честное состояние ниток программы ─────────────────────────────────
  for (const row of rows) {
    if (row.foreign) continue
    // ⚠️ **Идёт ход** — нитка работает (заказ владельца 04.12: работающая и
    // отработавшая выглядели одинаково).
    if (row.busy) {
      row.state = STATE_WORKING
      row.tone = threadTone(row.state)
      continue
    }
    if (row.sessionId && row.state === STATE_IDLE) {
      row.state = STATE_IDLE_WORKER
      row.tone = threadTone(row.state)
    }
    if (row.pending) {
      row.state = STATE_QUESTION
      row.tone = threadTone(row.state)
      continue
    }
    // ⚠️ Ход упился в лимит шагов — работа **не закончена**: показываем это
    // и предлагаем продолжить (живой случай 04.12).
    if (row.lastStatus === 'limit') {
      row.state = STATE_UNFINISHED
      row.tone = threadTone(row.state)
    }
  }

  return sortThreads(rows)
}

/**
 * Порядок списка: по названию — **один список**, без деления на группы.
 *
 * ⚠️ Работающие нитки — сверху: их владелец ищет в первую очередь. Порядок
 * внутри — по названию (и по ключу, чтобы порядок был устойчивым).
 */
export function sortThreads(rows: ThreadRow[]): ThreadRow[] {
  const rank = (state: string): number => {
    if (state === STATE_WORKING) return 0
    if (state === STATE_QUESTION) return 1
    // ⚠️ «Не закончено» — рядом с теми, кто ждёт: это работа, которую надо
    // довести (живой случай 04.12).
    if (state === STATE_UNFINISHED) return 2
    if (state === STATE_WAITING || state === STATE_STARTING) return 3
    return 4
  }
  return [...rows].sort((a, b) => {
    const diff = rank(a.state) - rank(b.state)
    if (diff !== 0) return diff
    const byTitle = a.title.localeCompare(b.title, 'ru')
    if (byTitle !== 0) return byTitle
    return a.key.localeCompare(b.key)
  })
}

/**
 * Можно ли закрывать нитку — и если нет, то **почему**.
 *
 * ⚠️ Закрытие = остановить нитку и убрать переписку из списка. Но ожидающий
 * вопрос агента («подтвердите действие») теряться не должен: закрытие
 * **отказывается с причиной**, а строка остаётся в списке с пометкой
 * «есть вопрос» (вопрос лежит на диске и виден в списке).
 */
export interface CloseDecision {
  /** Можно закрывать? */
  ok: boolean
  /** Почему нельзя (пусто — можно). */
  reason: string
}

/** Решение по закрытию нитки. */
export function closeDecision(row: ThreadRow | null | undefined): CloseDecision {
  if (!row) return { ok: false, reason: 'нитка не найдена' }
  if (row.pending) {
    return {
      ok: false,
      reason: `«${row.title}» ждёт вашего ответа — сначала ответьте ему, потом закрывайте`
    }
  }
  if (!row.chatKey && !row.sessionId) {
    return {
      ok: false,
      reason: `у нитки «${row.title}» нет ни сессии, ни переписки — закрывать нечего`
    }
  }
  return { ok: true, reason: '' }
}

/**
 * Что именно делает кнопка «Закрыть нитку».
 *
 * - `stop-agent` — своя нитка программы: останавливаем агента (по его
 *   режиму) и убираем чат из списка чатов окна;
 * - `close-session` — нитка круга: закрываем **сессию** (беседа закрывается
 *   вместе с ней), а чат убираем из списка чатов окна;
 * - `refuse` — закрывать нельзя, и сказано **почему**.
 */
export type CloseAction = 'stop-agent' | 'close-session' | 'refuse'

/** План закрытия нитки. */
export interface ClosePlan {
  /** Что делаем. */
  action: CloseAction
  /** Почему отказ (пусто — отказа нет). */
  reason: string
  /** Ключ чата, который уходит из списка чатов окна (пусто — нечего). */
  chatKey: string
  /** Слаг агента (для остановки). */
  slug: string
  /** Область (для закрытия сессии). */
  area: string
  /** id сессии (для закрытия сессии). */
  sessionId: string
}

/**
 * План закрытия нитки — **чистое решение**, без сети и без окна.
 *
 * ⚠️ Промт КАРМАНА #477, п. 4: «закрытие = остановить нитку и убрать
 * переписку из списка», но **ожидающий вопрос теряться не должен** — с
 * ожидающим вопросом закрытие **отказывается с причиной**, а строка остаётся
 * в списке с пометкой «есть вопрос».
 *
 * ⚠️ Нитку круга программа не останавливает: ею управляет круг (мост
 * отказывает в `agents.chat.stop` для чужих ключей) — такую нитку можно
 * только **закрыть вместе с сессией**.
 */
export function closePlan(row: ThreadRow | null | undefined): ClosePlan {
  const decision = closeDecision(row)
  if (!row || !decision.ok) {
    return {
      action: 'refuse',
      reason: decision.reason,
      chatKey: row?.chatKey ?? '',
      slug: '',
      area: '',
      sessionId: ''
    }
  }
  const chatKey = row.chatKey
  const slug = (row.slug || row.key.replace(/^agent:/, '')).trim()
  if (!row.foreign) {
    return { action: 'stop-agent', reason: '', chatKey, slug, area: row.area, sessionId: row.sessionId }
  }
  if (row.sessionId) {
    return { action: 'close-session', reason: '', chatKey, slug, area: row.area, sessionId: row.sessionId }
  }
  return {
    action: 'refuse',
    reason:
      `нитку круга «${row.title}» останавливает круг, а не программа — ` +
      'живой сессии у неё нет',
    chatKey,
    slug,
    area: row.area,
    sessionId: ''
  }
}

/**
 * Что сказать владельцу перед закрытием нитки.
 *
 * ⚠️ В подтверждении обязано быть сказано, что **закрывается вместе с
 * сессией** и что переписка остаётся на диске: иначе владелец не понимает,
 * что происходит с его ниткой.
 */
export function closeConfirmText(row: ThreadRow): string {
  const lines = [
    `Завершить сессию «${row.title}»?`,
    ''
  ]
  if (row.chatKey) {
    lines.push('Агент остановится и перестанет жечь очки, а нитка уйдёт из списка.')
  } else {
    lines.push('Сессия нитки закроется, а нитка уйдёт из списка.')
  }
  if (row.worktree || row.branch) {
    lines.push(`Рабочее дерево: ${row.worktree || DASH}${row.branch ? ` (ветка ${row.branch})` : ''}`)
  }
  lines.push('')
  lines.push('Переписка останется на диске — её можно открыть снова.')
  return lines.join('\n')
}

/** Откуда брать историю переписки нитки. */
export interface HistoryTarget {
  /** Вид истории. */
  kind: ThreadHistory
  /** Ключ чата программы (для `chat.history`). */
  chatKey: string
  /** Область (для `sessions.read`). */
  slug: string
  /** id сессии (для `sessions.read`). */
  sessionId: string
  /** Ключ области живого десктопа (для `desktop.read`). */
  desktopKey?: string
}

/**
 * Куда идти за историей нитки.
 *
 * ⚠️ У нитки **внутри программы** история лежит в хранилище чатов, у нитки
 * **вне программы** — в базе области (`sessions.read`). Переоткрытие нитки
 * показывает ту же историю: у чата программы она в файле на диске, у сессии —
 * в базе области.
 *
 * ⚠️ У нитки **живого десктопа** — свой путь (`desktop.read`): область
 * задана **ключом каталога**, а не слагом реестра ⇒ так видна и переписка
 * области, которой в реестре нет.
 */
export function historyTarget(row: ThreadRow | null | undefined): HistoryTarget {
  if (!row) return { kind: 'none', chatKey: '', slug: '', sessionId: '', desktopKey: '' }
  if (row.history === 'chat' && row.chatKey) {
    return { kind: 'chat', chatKey: row.chatKey, slug: row.area, sessionId: row.sessionId, desktopKey: '' }
  }
  if (row.history === 'desktop' && row.sessionId) {
    return { kind: 'desktop', chatKey: '', slug: row.area, sessionId: row.sessionId, desktopKey: row.desktopKey }
  }
  if (row.history === 'session' && row.sessionId) {
    return { kind: 'session', chatKey: '', slug: row.area, sessionId: row.sessionId, desktopKey: '' }
  }
  return { kind: 'none', chatKey: row.chatKey, slug: row.area, sessionId: row.sessionId, desktopKey: '' }
}

/**
 * Подсказка пустой ленты: истории нет — сказать честно, а не молчать.
 *
 * ⚠️ Пустой чат без объяснения выглядит как «переписка потерялась» — а она
 * просто ещё не началась.
 */
export function emptyHistoryNote(row: ThreadRow | null | undefined): string {
  if (!row) return 'Выберите нитку слева — здесь появится её переписка.'
  if (row.history === 'desktop') {
    return (
      `Переписка сессии «${row.title}» читается из рантайма области ` +
      `${row.area || DASH}. Сессии ещё не было — лента пуста.`
    )
  }
  if (row.history === 'session') {
    return (
      `Переписка нитки «${row.title}» читается из сессии области ${row.area || DASH}. ` +
      'Сессии ещё не было — лента пуста.'
    )
  }
  if (row.chatKey) {
    return `Переписка с «${row.title}» пока пуста — сообщений ещё не было.`
  }
  return `У нитки «${row.title}» нет ни переписки, ни живой сессии — показать нечего.`
}
