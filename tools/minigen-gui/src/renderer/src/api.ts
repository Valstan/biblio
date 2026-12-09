import type {
  AccountFacts,
  Area,
  AreaPoints,
  DaemonStatus,
  ErrorRecord,
  JournalLine,
  JournalReport,
  OwnerQuestionAnswer,
  OwnerQuestionsSnapshot,
  OwnerService,
  OwnerSwitchResult,
  ProgramVersion,
  ReloginResult,
  Settings,
  Snapshot
} from '@shared/types'

declare global {
  interface Window {
    minigen: {
      call(cmd: string, args?: Record<string, unknown>): Promise<unknown>
      openExternal(path: string): Promise<boolean>
      relaunch(): Promise<boolean>
      buildInfo(): Promise<{ commit: string }>
      bridgeStatus(): Promise<{ alive: boolean; message: string }>
      onEvent(handler: (event: { kind: string; message: string; alive: boolean }) => void): () => void
    }
  }
}

/**
 * Тонкая обёртка над мостом: типизированные вызовы и понятные ошибки.
 *
 * ⚠️ После рефакторинга (заказ владельца 08.12.2026) здесь **19 вызовов** на
 * 19 команд моста. Было — больше сотни на 135 команд, большинство из которых
 * окну было не нужно (их звала встроенная нейросеть, а она вырезана).
 */
async function call<T>(cmd: string, args: Record<string, unknown> = {}): Promise<T> {
  const data = await window.minigen.call(cmd, args)
  return data as T
}

export const api = {
  // ── состояние ────────────────────────────────────────────────────────
  /** Снимок: области и их вход, демоны, версия, ошибки, режим обслуживания. */
  snapshot: () => call<Snapshot>('state.snapshot'),
  /** Версия программы. */
  programVersion: () => call<ProgramVersion>('program.version'),

  // ── демоны ────────────────────────────────────────────────────────────
  /** Кто из демонов жив и кто надзирает. */
  daemonsStatus: () => call<DaemonStatus>('daemons.status'),
  /** Поднять демона (или всех). */
  daemonsStart: (name?: string) => call<unknown>('daemons.start', name ? { name } : {}),
  /** Остановить демона (или всех). */
  daemonsStop: (name?: string) => call<unknown>('daemons.stop', name ? { name } : {}),
  /** Перезапустить демона (или всех). */
  daemonsRestart: (name?: string) => call<unknown>('daemons.restart', name ? { name } : {}),

  // ── области и аккаунты ───────────────────────────────────────────────
  /** Области: их вход, состояние и живой ли десктоп. */
  areas: () => call<{ areas: Area[] }>('areas.list'),
  /** Факты об аккаунте области — по локальным файлам. */
  areaFacts: (slug: string) =>
    call<{ areas: { slug: string; facts: AccountFacts }[] }>('areas.list'),
  /** Очки и живое состояние входа — по вендору (медленно: с кэшем). */
  points: (slugs?: string[], force = false) =>
    call<AreaPoints>('areas.points', {
      ...(slugs ? { slugs } : {}),
      ...(force ? { force: true } : {})
    }),

  // ── решения владельца по аккаунтам ────────────────────────────────────
  /**
   * Сменить аккаунт области — **решение владельца**.
   *
   * ⚠️ Автоматической ротацией занимается лайт-версия; здесь владелец
   * говорит «дай этой области другой вход» — и мост зовёт единственную
   * реализацию входа (`minimax-switch.py pull --apply`).
   */
  relogin: (slug: string) => call<ReloginResult>('areas.relogin', { slug }),
  /** Открытые и решённые вопросы владельца (файл на машине). */
  questionsList: () => call<OwnerQuestionsSnapshot>('questions.list'),
  /**
   * Ответить на вопрос: ответ — **ровно один** из вариантов, иначе мост
   * откажет с причиной, а файл не тронет.
   */
  questionsAnswer: (id: string, answer: string) =>
    call<OwnerQuestionAnswer>('questions.answer', { id, answer }),

  // ── режим обслуживания: полная ↔ лайт ────────────────────────────────
  /** Кто ведёт ротацию главного десктопа: полная версия или лайт-версия. */
  ownerStatus: () => call<OwnerService>('owner.status'),
  /** Переключить обслуживание главного десктопа. */
  ownerSwitch: (owner: 'lite' | 'full') =>
    call<OwnerSwitchResult>('owner.switch', { owner }),

  // ── журнал обслуживания и разбор ошибок ──────────────────────────────
  /** Хвост журнала. */
  journal: (params: { limit?: number; contains?: string; tag?: string } = {}) =>
    call<{ lines: JournalLine[]; path: string }>('journal.read', params),
  /** Разбор журнала: что за события и по каким причинам. */
  journalReport: (days = 1, limit = 200) =>
    call<JournalReport>('journal.report', { days, limit }),
  /** Свои критические ошибки программы — что чинить. */
  errors: () => call<{ errors: ErrorRecord[] }>('errors.list'),

  // ── служебное ─────────────────────────────────────────────────────────
  /** Настройки программы. */
  settings: () => call<Settings>('settings.get'),
  /** Записать настройки (только известные ключи). */
  saveSettings: (patch: Partial<Settings>) => call<Settings>('settings.set', patch),
  /** Открыть папку в проводнике. */
  openFolder: (path: string) => call<{ ok: boolean; error?: string }>('app.open_folder', { path })
}
