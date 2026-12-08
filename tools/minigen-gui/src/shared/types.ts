/**
 * Типы окна и моста «МиниГена» — **только ядро**.
 *
 * ⚠️ После рефакторинга (заказ владельца 08.12.2026) здесь осталось ровно то,
 * что нужно пяти критериям ядра:
 *
 * 1. запуск/останов демонов — `DaemonStatus`;
 * 2. переключение режима обслуживания (полная ↔ лайт) — `OwnerService`;
 * 3. индикация состояния входа/аккаунта/очков — `Area`, `AccountState`,
 *    `AccountFacts`, `AreaPoints`;
 * 4. журнал обслуживания и разбор ошибок — `JournalLine`, `JournalReport`,
 *    `ErrorRecord`;
 * 5. приём решений владельца по аккаунтам — `OwnerQuestion`, `ReloginResult`.
 *
 * Было здесь 77 КБ типов на 135 команд моста; стало — на 19 команд.
 */

/** Событие моста: он поднялся или упал (шапка окна). */
export interface BridgeEvent {
  kind: string
  message: string
  alive: boolean
}

/** Состояние входа области — по локальным файлам, без сети. */
export interface AccountState {
  email: string
  expires_at: number | string | null
  app_status: string
  has_record: boolean
  has_refresh: boolean
  /** Человеческое состояние: «есть вход», «вышел из аккаунта», … */
  state: string
}

/**
 * Факты об аккаунте — подробнее, чем `AccountState`.
 *
 * Читаются с диска, без запроса вендору (запрос — это сеть и секунды, а окно
 * спрашивает состояние по таймеру).
 */
export interface AccountFacts {
  known: boolean
  has_token: boolean
  expires_at: number
  expires_in_min: number
  app_status: string
  generation: number
  /** Есть ли эпоха входа (вход меняется «на ходу», без перезапуска). */
  epoch: boolean
  email: string
  stub_refresh: boolean
}

/** Область агента: её состояние и вход. */
export interface Area {
  slug: string
  title: string
  folder: string
  karman: string
  /**
   * Автомат аккаунтов области.
   *
   * ⚠️ Промт КАРМАНА #182: ручного режима больше нет — значение **всегда
   * `true`**, и выключить его нечем.
   */
  autoheal: boolean
  dir: string
  running: boolean
  exists: boolean
  account: AccountState
  facts?: AccountFacts
  /** Кто водит сессиями области («Управляющий» / «автомат» / …). */
  driver: string
}

/** Очки и живое состояние входа — по вендору (с кэшем и TTL). */
export interface AccountPoints {
  email?: string
  points_today?: number
  claimed_today?: number
  next_points?: number
  day_no?: number
  app_status?: string
  generation?: number
  expires?: number
  has_refresh?: boolean
  login_epoch_kept?: boolean
  [key: string]: unknown
}

/** Ответ моста `areas.points`. */
export interface AreaPoints {
  points: Record<string, AccountPoints>
  /** области, по которым очки ещё не пришли (запрос идёт) */
  pending: string[]
  at: number
  cache: Record<string, { at: number; value: AccountPoints }>
}

/** Один демон программы. */
export interface DaemonInfo {
  name: string
  role: string
  script: string
  exists: boolean
  alive: boolean
  pids: number[]
}

/** Кто надзирает демонами (ровно один на машину). */
export interface SupervisorInfo {
  pid: number
  path: string
  since?: number
  alive: boolean
  /** Надзиратель — этот самый процесс (окно программы). */
  is_self?: boolean
}

/** Состояние демонов. */
export interface DaemonStatus {
  daemons: DaemonInfo[]
  alive_count: number
  total: number
  checked_at: number
  supervisor?: SupervisorInfo | null
}

/**
 * Кто ведёт обслуживание главного десктопа (заказ владельца 07.12.2026).
 *
 * Маркер — `%LOCALAPPDATA%\mcode-web\minigen-account-owner.json`; его читают
 * и полная версия (`minimax-autheal.py`), и лайт-версия.
 */
export interface OwnerService {
  /** `lite` — ротацию ведёт лайт-версия; `full` — полная версия. */
  owner: string
  /** Процесс-владелец маркера (0 — «живого владельца нет»). */
  pid: number
  /** Жив ли этот процесс. */
  alive: boolean
  since_ms: number
  note: string
  profile: string
  /** Человеческое название: «лайт-версия» / «полная версия». */
  service: string
  /** Лайт-версия поставлена на машину. */
  lite_installed: boolean
  /** Служба лайт-версии (без окна) работает. */
  lite_daemon_running: boolean
  /** Окно лайт-версии открыто. */
  lite_window_running: boolean
  lite_processes?: { pid: number; daemon: boolean; cmd?: string }[]
}

/** Ответ на переключение обслуживания главного десктопа. */
export interface OwnerSwitchResult {
  ok: boolean
  why?: string
  error?: string
  status?: OwnerService
}

/** Строка журнала обслуживания. */
export interface JournalLine {
  ts: string
  text: string
}

/** Одно событие журнала в разборе. */
export interface JournalEvent {
  ts: string
  slug: string
  kind: string
  reason: string
  text: string
}

/** Разбор журнала: что за события и по каким причинам. */
export interface JournalReport {
  at: number
  days: number
  events_total: number
  by_reason: Record<string, number>
  by_kind: Record<string, number>
  events: JournalEvent[]
  tail: JournalLine[]
  path: string
}

/**
 * Своя критическая ошибка программы — то, что чинить.
 *
 * ⚠️ Формат ответа — словарь: состав полей задаёт ядро, а не окно. Поэтому
 * здесь он свободный, а не «жёсткий интерфейс».
 */
export interface ErrorRecord {
  fingerprint?: string
  text?: string
  source?: string
  kind?: string
  level?: string
  at?: number
  [key: string]: unknown
}

/** Вопрос владельца (файл `owner-questions.json` на машине). */
export interface OwnerQuestion {
  id: string
  title: string
  text: string
  options: string[]
  /** `open` — ждёт ответа; `answered` — отвечен. */
  state: string
  answer: string
  answered_at: string
}

/** Снимок вопросов владельца. */
export interface OwnerQuestionsSnapshot {
  questions: OwnerQuestion[]
  /** причина, если файл не прочитан (пусто — всё в порядке) */
  note?: string
}

/** Ответ моста `questions.answer` — записан ли ответ и почему нет. */
export interface OwnerQuestionAnswer {
  ok: boolean
  question?: OwnerQuestion
  error?: string
}

/** Ответ моста `areas.relogin` — смена аккаунта по решению владельца. */
export interface ReloginResult {
  ok: boolean
  code?: number
  why?: string
  log?: string
  error?: string
  area?: string
  slug?: string
  /** Откуда взят аккаунт: «пул КАРМАНА» или «своя ротация». */
  source?: string
  /** Эпоха входа не сменилась ⇒ десктоп подхватит новый вход сам. */
  seamless?: boolean
  restart_needed?: boolean
}

/** Какая версия программы запущена. */
export interface ProgramVersion {
  commit: string
  installed_at: number
  source: string
  installed: boolean
  running_from: string
}

/** Настройки программы. */
export interface Settings {
  /** как часто окно перечитывает состояние, мс */
  refreshMs: number
  /** сколько строк журнала показывать */
  journalTail: number
  /** поднимать ли демонов, если их не жилёт */
  manageDaemons: boolean
  /** модель по умолчанию (пусто = родное значение области) */
  model: string
  /** окно контекста модели (0 = родное значение области) */
  modelContext: number
  /** уровень эффорта модели (пусто = родное значение области) */
  modelEffort: string
  /** область-шаблон авторизации */
  authTemplate: string
  /** где исходники программы (для правок и PR) */
  codeRepo: string
}

/** Снимок состояния — то, что показывает окно. */
export interface Snapshot {
  at: number
  areas: Area[]
  daemons: DaemonStatus
  config_error: string
  journal_path: string
  areas_root: string
  daemon_dir: string
  version?: ProgramVersion
  errors?: ErrorRecord[]
  owner?: OwnerService
}
